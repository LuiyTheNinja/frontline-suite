#!/usr/bin/env python3
"""Frontline Suite replay simulator: a whole battle, no Arma required.

It pretends to be a game server. It invents an island, sweeps its elevation,
then replays a scripted 90-minute battle through the real HTTP API and checks
that the intelligence picture comes out the way doctrine says it should.

Only the Python standard library is used, so it runs anywhere:

    python replay_simulator.py                 # 90-minute battle in a few seconds
    python replay_simulator.py --mode live     # same battle, streamed in real time
    python replay_simulator.py --help

Same seed -> same island -> same battle, every time.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import random
import struct
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

QUANT_M = 25.0
BATTLE_MIN = 90.0

# name: (x, y, first owner)
SECTORS = {
    "Camp West":  (2600, 6400, "BLUFOR"),
    "Harbor":     (3000, 3600, "BLUFOR"),
    "Ridge":      (4300, 8600, "BLUFOR"),
    "Crossroads": (4900, 5200, "BLUFOR"),
    "Hill 322":   (3700, 6000, "OPFOR"),    # cut off behind BLUFOR lines -> a pocket
    "Factory":    (7400, 5800, "OPFOR"),    # falls to BLUFOR at minute 70
    "Quarry":     (8800, 4000, "OPFOR"),
    "Airfield":   (9400, 7000, "OPFOR"),
    "North Town": (8000, 9600, "OPFOR"),
}

# name, centre, start minute, end minute, shots per 30 s per side, casualty chance,
# BLUFOR offset from the centre (OPFOR is mirrored)
ENGAGEMENTS = [
    ("Old skirmish (should fade)", (5600, 2400),  2, 14, 2.0, 0.00, (-140, 0)),
    ("Central push",               (6200, 5500), 30, 70, 2.4, 0.10, (-160, -40)),
    ("Factory counterattack",      (8050, 5650), 70, 90, 2.0, 0.10, (-170, 20)),
    ("Northern probe",             (6100, 8900), 50, 90, 1.4, 0.06, (-150, 30)),
    ("Hill 322 pocket",            (3700, 6000), 60, 90, 1.2, 0.07, (0, -230)),
]
FACTORY_FALLS_MIN = 70
RAID = ((10200, 8800), 86)      # a BLUFOR recon team fires 4 shots deep in the rear
OLD_FIGHT_XY = ENGAGEMENTS[0][1]


# ----------------------------- tiny HTTP client ----------------------------
class Api:
    def __init__(self, base: str, token: str) -> None:
        self.base, self.token = base.rstrip("/"), token

    def _call(self, method: str, path: str, body=None, token=None):
        data = None if body is None else json.dumps(body, separators=(",", ":")).encode()
        req = urllib.request.Request(self.base + path, data=data, method=method)
        if data is not None:
            req.add_header("Content-Type", "application/json")
            req.add_header("X-Server-Token", self.token if token is None else token)
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                return resp.status, dict(resp.headers), resp.read()
        except urllib.error.HTTPError as err:
            return err.code, dict(err.headers), err.read()
        except (urllib.error.URLError, ConnectionError, TimeoutError) as err:
            sys.exit(f"\nCould not reach the backend at {self.base} ({err}).\n"
                     "Is it running?  ->  docker compose up --build")

    def post(self, path, body, token=None):
        status, _, raw = self._call("POST", path, body, token)
        try:
            return status, json.loads(raw or b"{}")
        except json.JSONDecodeError:
            return status, {"raw": raw[:200].decode("utf-8", "replace")}

    def get_json(self, path):
        status, _, raw = self._call("GET", path)
        return status, json.loads(raw or b"{}")

    def get_raw(self, path):
        return self._call("GET", path)


# ----------------------------- synthetic island ----------------------------
def build_island(world: float, res: float, seed: int) -> list[list[float]]:
    """Rolling hills on an island; negative heights are sea. Deterministic."""
    rng = random.Random(seed)
    waves = [
        (rng.uniform(0.7, 2.6) * 2 * math.pi / world, rng.uniform(0.7, 2.6) * 2 * math.pi / world,
         rng.uniform(0, 6.28), rng.uniform(0, 6.28), amp)
        for amp in (70, 55, 38, 24, 14, 9)
    ] + [
        (rng.uniform(5, 13) * 2 * math.pi / world, rng.uniform(5, 13) * 2 * math.pi / world,
         rng.uniform(0, 6.28), rng.uniform(0, 6.28), amp)
        for amp in (11, 9, 7, 6, 5, 4, 3)       # small ridges and gullies
    ]
    n = int(world // res) + 1
    c = world / 2.0
    rows = []
    for iy in range(n):
        y = iy * res
        row = []
        for ix in range(n):
            x = ix * res
            hills = 95.0 + sum(a * math.sin(fx * x + px) * math.cos(fy * y + py)
                               for fx, fy, px, py, a in waves)
            d = math.hypot((x - c) / (c * 1.02), (y - c) / (c * 0.98))
            shore = max(0.0, 1.0 - d ** 3.2)
            row.append(round(hills * shore - 14.0, 1))
        rows.append(row)
    return rows


# ----------------------------- scripted battle -----------------------------
def quantize(v: float, world: float) -> float:
    return min(max(round(v / QUANT_M) * QUANT_M, 0.0), world)


def build_battle(world: float, seed: int) -> list[tuple[float, dict]]:
    """Returns [(minute, event), ...] sorted by time."""
    rng = random.Random(seed * 7919 + 13)
    out: list[tuple[float, dict]] = []

    def add(minute, kind, faction, x, y, weight):
        out.append((minute, {
            "type": kind, "faction": faction,
            "pos": [quantize(x, world), quantize(y, world)], "weight": round(weight, 2),
        }))

    for x, y, owner in SECTORS.values():
        add(0.0, "SECTOR_CAPTURE", owner, x, y, 1.0)

    for _name, (cx, cy), start, end, rate, cas_p, (ox, oy) in ENGAGEMENTS:
        minute = float(start)
        while minute < end:
            for faction, sign in (("BLUFOR", 1), ("OPFOR", -1)):
                shots = int(rate) + (1 if rng.random() < rate - int(rate) else 0)
                for _ in range(shots):
                    add(minute + rng.random() * 0.5, "CONTACT_FIRE", faction,
                        cx + sign * ox + rng.gauss(0, 110), cy + sign * oy + rng.gauss(0, 110),
                        rng.uniform(0.4, 0.8))
                if rng.random() < cas_p:
                    add(minute + rng.random() * 0.5, "CASUALTY", faction,
                        cx + sign * ox * 0.5 + rng.gauss(0, 80),
                        cy + sign * oy * 0.5 + rng.gauss(0, 80), 0.9)
            minute += 0.5

    fx, fy, _ = SECTORS["Factory"]
    add(FACTORY_FALLS_MIN, "SECTOR_CAPTURE", "BLUFOR", fx, fy, 1.0)

    (rx, ry), raid_min = RAID
    for i in range(4):
        add(raid_min + i * 0.2, "CONTACT_FIRE", "BLUFOR",
            rx + rng.gauss(0, 40), ry + rng.gauss(0, 40), 0.6)

    out.sort(key=lambda item: item[0])
    return out


def iso(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


# ----------------------------- run modes -----------------------------------
def send_init(api: Api, args, heights) -> None:
    status, body = api.post("/api/v1/theater/init", {
        "server_id": args.server_id, "theater": args.theater,
        "world_size_meters": args.world_size, "grid_format": "MGRS_8",
        "elevation_sample_grid": {"resolution_m": args.resolution, "heights": heights},
    })
    if status != 200:
        sys.exit(f"theater/init failed: HTTP {status} {body}")
    print(f"  map sent: {body['grid_rows']} x {body['grid_cols']} elevation samples, "
          f"terrain_ready={body['terrain_ready']}")


def post_batch(api: Api, args, stamp: datetime, events: list[dict]) -> tuple[int, int]:
    accepted = dropped = 0
    for i in range(0, len(events), 400):
        status, body = api.post("/api/v1/telemetry/events", {
            "server_id": args.server_id, "timestamp_utc": iso(stamp), "events": events[i:i + 400],
        })
        if status != 202:
            sys.exit(f"telemetry/events failed: HTTP {status} {body}")
        accepted += body["accepted"]
        dropped += body["dropped"]
    return accepted, dropped


def run_fast(api: Api, args, battle) -> None:
    """Replay the whole battle with back-dated timestamps so it 'ended just now'."""
    t0 = datetime.now(timezone.utc) - timedelta(minutes=BATTLE_MIN)
    window, sent, accepted, dropped, batches = 0.5, 0, 0, 0, 0
    i, minute = 0, 0.0
    while i < len(battle):
        chunk = []
        while i < len(battle) and battle[i][0] < minute + window:
            chunk.append(battle[i][1])
            i += 1
        if chunk:
            a, d = post_batch(api, args, t0 + timedelta(minutes=minute + window), chunk)
            accepted, dropped, sent, batches = accepted + a, dropped + d, sent + len(chunk), batches + 1
        minute += window
    print(f"  battle replayed: {sent} events in {batches} batches "
          f"({accepted} accepted, {dropped} dropped)")


def run_live(api: Api, args, battle) -> None:
    """Stream the battle in real time, one batch every 5 seconds (like a plugin)."""
    speed = args.speed
    print(f"  live mode: {BATTLE_MIN:.0f} battle-minutes at {speed:g}x "
          f"(~{BATTLE_MIN / speed:.1f} real minutes). Ctrl+C to stop.")
    started, i = time.time(), 0
    try:
        while i < len(battle):
            time.sleep(5)
            minute = (time.time() - started) / 60.0 * speed
            chunk = []
            while i < len(battle) and battle[i][0] <= minute:
                chunk.append(battle[i][1])
                i += 1
            if chunk:
                a, _ = post_batch(api, args, datetime.now(timezone.utc), chunk)
                print(f"    battle minute {minute:5.1f}: sent {len(chunk):3d} events ({a} accepted)")
    except KeyboardInterrupt:
        print("  stopped.")


# ----------------------------- verification --------------------------------
def png_size(raw: bytes) -> tuple[int, int]:
    if raw[:8] != b"\x89PNG\r\n\x1a\n":
        return (0, 0)
    return struct.unpack(">II", raw[16:24])


def verify(api: Api, args) -> bool:
    results: list[tuple[str, bool, str]] = []

    def check(name: str, ok: bool, detail: str = "") -> None:
        results.append((name, bool(ok), detail))

    status, state = api.get_json(f"/api/v1/theater/{args.server_id}/state")
    if status != 200:
        sys.exit(f"state failed: HTTP {status} {state}")
    aos = state["suspected_aos"]["features"]
    flot = state["flot_vectors"]["features"]
    hot = state["hot_zones"]["features"]

    print(f"\n  SITREP  {state['theater']}  DTG {state['dtg']}")
    print(f"  {'AO':<14}{'FACTION':<9}{'CONFIDENCE':<12}{'GRID':<12}{'RADIUS':>7}  LAST REPORT")
    for f in sorted(aos, key=lambda f: -f["properties"]["intensity"]):
        p = f["properties"]
        print(f"  {f['id']:<14}{p['faction']:<9}{p['confidence_label']:<12}{p['mgrs']:<12}"
              f"{p['radius_m']:>6.0f}m  {p['freshest_report_min']:.0f} min ago")
    for f in flot:
        p = f["properties"]
        kind = f"POCKET ({p.get('enclosed_faction')} encircled)" if p["encirclement"] else "FLOT"
        print(f"  {f['id']:<14}{kind}: {p['length_m'] / 1000:.1f} km, {p['vertices']} vertices, "
              f"{p['start_mgrs']} -> {p['end_mgrs']}")
    for f in hot:
        p = f["properties"]
        print(f"  {f['id']:<14}{p['level']:<9}grid {p['mgrs']}  intensity {p['intensity']:.1f}")
    print()

    factions = {f["properties"]["faction"] for f in aos}
    check("Suspected AOs exist for both sides", {"BLUFOR", "OPFOR"} <= factions,
          f"{len(aos)} AOs")

    def near(feature, xy, dist):
        cx, cy = feature["properties"]["centroid"]
        return math.hypot(cx - xy[0], cy - xy[1]) < dist

    check("Old skirmish has faded away (time decay)",
          not any(near(f, OLD_FIGHT_XY, 700) for f in aos),
          "no AO left where shooting stopped 76 minutes ago")

    lines = [f for f in flot if not f["properties"]["encirclement"]]
    pockets = [f for f in flot if f["properties"]["encirclement"]]
    check("FLOT drawn between the two forces", len(lines) >= 1, f"{len(lines)} line(s)")
    straight = all(f["properties"]["vertices"] <= 2 + f["properties"]["length_m"] / 600
                   for f in lines)
    check("FLOT is straight-line (Douglas-Peucker)", bool(lines) and straight,
          ", ".join(f"{f['properties']['vertices']} pts/{f['properties']['length_m'] / 1000:.1f} km"
                    for f in lines))
    check("Hill 322 shows as an OPFOR encirclement pocket",
          any(f["properties"].get("enclosed_faction") == "OPFOR" for f in pockets),
          f"{len(pockets)} pocket(s)")

    def distance_to_line(feature, xy):
        best = float("inf")
        pts = feature["geometry"]["coordinates"]
        for (x0, y0), (x1, y1) in zip(pts[:-1], pts[1:]):
            dx, dy = x1 - x0, y1 - y0
            t = 0.0 if dx == dy == 0 else max(0.0, min(1.0, ((xy[0] - x0) * dx + (xy[1] - y0) * dy) / (dx * dx + dy * dy)))
            best = min(best, math.hypot(xy[0] - (x0 + t * dx), xy[1] - (y0 + t * dy)))
        return best

    raid_gap = min((distance_to_line(f, RAID[0]) for f in flot), default=float("inf"))
    check("Recon raid did NOT redraw the front or fake a pocket", raid_gap > 1200,
          f"4 stray shots deep in the rear; nearest FLOT is {raid_gap / 1000:.1f} km away")

    fx, fy, _ = SECTORS["Factory"]
    factory = [f for f in state["sectors"]["features"]
               if math.hypot(f["geometry"]["coordinates"][0] - fx,
                             f["geometry"]["coordinates"][1] - fy) < 60]
    check("Factory changed hands to BLUFOR",
          len(factory) == 1 and factory[0]["properties"]["faction"] == "BLUFOR")

    grids_ok = all(len(f["properties"]["grid"]) == 8 and f["properties"]["grid"].isdigit()
                   for f in hot)
    check("Hot zones reported as 8-digit MGRS", bool(hot) and grids_ok,
          ", ".join(f["properties"]["mgrs"] for f in hot))

    blob = json.dumps(state)
    check("No raw event list leaks out of /state", '"events"' not in blob and '"pos"' not in blob)

    status, _ = api.post("/api/v1/telemetry/events",
                         {"server_id": args.server_id, "events": []}, token="wrong-token")
    check("Wrong X-Server-Token is refused", status == 401, f"HTTP {status}")

    # Render timing. Each call asks for a slightly different moment so the
    # server cannot answer from its cache.
    api.get_raw(f"/api/v1/theater/{args.server_id}/map.png")      # warms the terrain layer
    times, raw = [], b""
    for k in range(1, 6):
        at = iso(datetime.now(timezone.utc) - timedelta(seconds=30 * k))
        status, headers, raw = api.get_raw(f"/api/v1/theater/{args.server_id}/map.png?at={at}")
        times.append(float(headers.get("X-Render-Ms", headers.get("x-render-ms", "nan"))))
    times.sort()
    median = times[len(times) // 2]
    w, h = png_size(raw)
    check("map.png is a 1200 x 1200 PNG", (w, h) == (1200, 1200), f"{w} x {h}, {len(raw) // 1024} KB")
    check("map.png paints in under 150 ms", median < 150, f"median {median:.0f} ms over 5 renders")

    status, _, raw = api.get_raw(f"/api/v1/theater/{args.server_id}/map.png")
    saved = os.path.abspath(args.out)
    try:
        with open(saved, "wb") as fh:
            fh.write(raw)
    except OSError:                      # e.g. read-only folder inside a container
        import tempfile
        saved = os.path.join(tempfile.gettempdir(), os.path.basename(args.out))
        with open(saved, "wb") as fh:
            fh.write(raw)

    width = max(len(n) for n, _, _ in results)
    for name, ok, detail in results:
        print(f"  [{'PASS' if ok else 'FAIL'}] {name:<{width}}  {detail}")
    passed = sum(1 for _, ok, _ in results if ok)
    print(f"\n  {passed}/{len(results)} checks passed.")
    print(f"  Map picture saved to {saved}")
    print(f"  Or open it in a browser: {args.api}/api/v1/theater/{args.server_id}/map.png")
    return passed == len(results)


def main() -> int:
    ap = argparse.ArgumentParser(description="Replay a scripted battle through Frontline Suite.")
    ap.add_argument("--api", default=os.getenv("FLS_API_URL", "http://localhost:8000"))
    ap.add_argument("--token", default=os.getenv("FLS_TOKEN", "dev-token-change-me"))
    ap.add_argument("--server-id", default=os.getenv("FLS_SERVER_ID", "us-east-01"))
    ap.add_argument("--theater", default="Everon")
    ap.add_argument("--world-size", type=float, default=12800.0)
    ap.add_argument("--resolution", type=float, default=100.0)
    ap.add_argument("--seed", type=int, default=1944)
    ap.add_argument("--mode", choices=("fast", "live"), default="fast")
    ap.add_argument("--speed", type=float, default=12.0, help="live mode: battle minutes per real minute")
    ap.add_argument("--out", default="sitrep_map.png", help="where to save the rendered map")
    ap.add_argument("--no-verify", action="store_true")
    args = ap.parse_args()
    if args.world_size < 11000:
        ap.error("the scripted battle is laid out on an 11 km+ map; use --world-size 11000 or more")

    api = Api(args.api, args.token)
    print(f"Frontline Suite replay simulator -> {args.api} (server_id {args.server_id}, seed {args.seed})")
    print("Step 1/3  Sweeping the island's elevation, like a game server at mission start")
    send_init(api, args, build_island(args.world_size, args.resolution, args.seed))

    battle = build_battle(args.world_size, args.seed)
    print("Step 2/3  Sending combat reports")
    if args.mode == "fast":
        run_fast(api, args, battle)
    else:
        run_live(api, args, battle)

    if args.no_verify:
        return 0
    print("Step 3/3  Reading the intelligence picture back and checking it")
    return 0 if verify(api, args) else 1


if __name__ == "__main__":
    raise SystemExit(main())
