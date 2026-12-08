#!/usr/bin/env python3
"""Frontline Suite - Arma 3 log forwarder.

Arma 3 scripts cannot make web requests. fn_init.sqf therefore writes short
"FLS|..." lines into the server log (.rpt); this program reads them as they
appear and POSTs them to the Frontline Suite backend.

It runs NEXT TO the game server (same machine), never inside it. If it
crashes or the backend is down, the game does not notice.

    python rpt_forwarder.py --rpt-dir "C:\\Users\\you\\AppData\\Local\\Arma 3" \\
        --api http://127.0.0.1:8000 --token YOUR_TOKEN

    Linux (server logs to the console):
    ./arma3server_x64 ... 2>&1 | python3 rpt_forwarder.py --stdin --api ... --token ...

Standard library only. Python 3.9+.
"""
from __future__ import annotations

import argparse
import collections
import glob
import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

MARK = "FLS|"
EVENT_TYPES = {"CONTACT_FIRE", "CASUALTY", "SECTOR_CAPTURE"}
FACTIONS = {"BLUFOR", "OPFOR", "INDEP"}


def log(msg: str) -> None:
    print(f"[{datetime.now():%H:%M:%S}] {msg}", flush=True)


class Forwarder:
    def __init__(self, api: str, token: str, server_id: str | None) -> None:
        self.api = api.rstrip("/")
        self.token = token
        self.server_id_override = server_id
        self.server_id = server_id
        self.init_meta: dict | None = None     # header of the sweep being received
        self.rows: dict[int, dict[int, list[float]]] = {}
        self.last_init_payload: dict | None = None
        self.events: list[dict] = []
        self.pending: collections.deque = collections.deque(maxlen=60)  # unsent batches

    # ----------------------------- HTTP -----------------------------------
    def _post(self, path: str, payload: dict) -> int:
        req = urllib.request.Request(
            self.api + path,
            data=json.dumps(payload, separators=(",", ":")).encode(),
            headers={"Content-Type": "application/json", "X-Server-Token": self.token},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                return resp.status
        except urllib.error.HTTPError as err:
            log(f"backend refused {path}: HTTP {err.code} {err.read()[:200].decode('utf-8', 'replace')}")
            return err.code
        except (urllib.error.URLError, OSError) as err:
            log(f"backend unreachable ({err}); will retry")
            return 0

    def _theater_known(self, meta: dict) -> bool:
        """Does the backend already hold this exact map? (Avoids wiping a
        running battle when only the forwarder was restarted.)"""
        try:
            with urllib.request.urlopen(self.api + "/api/v1/theaters", timeout=10) as resp:
                for t in json.load(resp):
                    if (t["server_id"] == meta["server_id"] and t["terrain_ready"]
                            and t["theater"] == meta["theater"]
                            and abs(t["world_size_meters"] - meta["world_size"]) < 1):
                        return True
        except (urllib.error.URLError, OSError, ValueError, KeyError):
            pass
        return False

    # ----------------------------- line handling ---------------------------
    def feed(self, line: str, backlog: bool) -> None:
        """backlog=True: line was already in the log when we started."""
        at = line.find(MARK)
        if at < 0:
            return
        parts = line[at + len(MARK):].strip().split("|")
        kind = parts[0]
        try:
            if kind == "I" and len(parts) >= 6:
                self.init_meta = {
                    "server_id": self.server_id_override or parts[1], "theater": parts[2],
                    "world_size": float(parts[3]), "resolution": float(parts[4]),
                    "n": int(parts[5]), "backlog": backlog,
                }
                self.server_id = self.init_meta["server_id"]
                self.rows = {}
                self.events.clear()
                self.pending.clear()
            elif kind == "R" and len(parts) >= 4 and self.init_meta:
                row, col = int(parts[1]), int(parts[2])
                self.rows.setdefault(row, {})[col] = [float(v) for v in parts[3].split(",") if v]
            elif kind == "D" and self.init_meta:
                self._finish_init()
            elif kind == "E" and len(parts) >= 6 and not backlog:
                if parts[1] in EVENT_TYPES and parts[2] in FACTIONS:
                    self.events.append({
                        "type": parts[1], "faction": parts[2],
                        "pos": [float(parts[3]), float(parts[4])],
                        "weight": max(0.0, min(1.0, float(parts[5]))),
                    })
            elif kind == "F" and not backlog:
                self._flush()
        except ValueError:
            log(f"skipped a malformed line: {line.strip()[:120]}")

    def _finish_init(self) -> None:
        meta, n = self.init_meta, self.init_meta["n"]
        heights = []
        for r in range(n):
            chunks = self.rows.get(r, {})
            row = [v for c in sorted(chunks) for v in chunks[c]]
            if len(row) != n:
                log(f"elevation row {r} is incomplete ({len(row)}/{n}); waiting for a fresh sweep")
                return
            heights.append(row)
        self.rows = {}
        payload = {
            "server_id": meta["server_id"], "theater": meta["theater"],
            "world_size_meters": meta["world_size"], "grid_format": "MGRS_8",
            "elevation_sample_grid": {"resolution_m": meta["resolution"], "heights": heights},
        }
        self.last_init_payload = payload
        if meta["backlog"] and self._theater_known(meta):
            log(f"map '{meta['theater']}' already on the backend; keeping the running battle")
            return
        if self._post("/api/v1/theater/init", payload) == 200:
            log(f"map sent: {meta['theater']} {n} x {n} elevation samples")

    def _flush(self) -> None:
        if self.events and self.server_id:
            self.pending.append({
                "server_id": self.server_id,
                "timestamp_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "events": self.events[:500],
            })
        elif self.events:
            log("events seen but no server id yet (no 'FLS|I' line read); pass --server-id")
        self.events = []
        self.retry()

    def retry(self) -> None:
        while self.pending:
            status = self._post("/api/v1/telemetry/events", self.pending[0])
            if status == 202:
                sent = self.pending.popleft()
                log(f"sent {len(sent['events'])} events")
            elif status == 409 and self.last_init_payload:
                # Backend lost the map (fresh database): give it back, then retry.
                if self._post("/api/v1/theater/init", self.last_init_payload) != 200:
                    return
            elif status in (401, 403, 413, 422):
                self.pending.popleft()      # will never succeed; do not block the queue
            else:
                return                       # network trouble: keep it, try again later


# ----------------------------- log sources ---------------------------------
def newest_rpt(folder: str) -> str | None:
    files = glob.glob(os.path.join(folder, "*.rpt")) + glob.glob(os.path.join(folder, "*.RPT"))
    return max(files, key=os.path.getmtime) if files else None


def follow_file(fwd: Forwarder, folder: str | None, path: str | None) -> None:
    current, handle, partial = None, None, ""
    last_scan = last_retry = 0.0
    while True:
        now = time.time()
        if now - last_scan > 3:
            last_scan = now
            target = path or newest_rpt(folder)
            if target and target != current:
                if handle:
                    handle.close()
                handle = open(target, "r", encoding="utf-8", errors="replace")
                first_file = current is None
                current, partial = target, ""
                log(f"reading {target}")
                # Catch up on what is already in the file. Old events are
                # ignored (they have expired); the map sweep is kept.
                for line in handle:
                    fwd.feed(line, backlog=first_file)
        if handle is None:
            time.sleep(1)
            continue
        chunk = handle.readline()
        if chunk:
            partial += chunk
            if partial.endswith("\n"):
                fwd.feed(partial, backlog=False)
                partial = ""
            continue
        if now - last_retry > 5:
            last_retry = now
            fwd.retry()
        time.sleep(0.25)


def follow_stdin(fwd: Forwarder) -> None:
    for line in sys.stdin:
        fwd.feed(line, backlog=False)


def main() -> int:
    ap = argparse.ArgumentParser(description="Forward Frontline Suite lines from an Arma 3 .rpt log.")
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--rpt-dir", help="folder holding the server's .rpt files (newest is followed)")
    src.add_argument("--file", help="follow one specific log file")
    src.add_argument("--stdin", action="store_true", help="read log lines from standard input")
    ap.add_argument("--api", default=os.getenv("FLS_API_URL", "http://127.0.0.1:8000"))
    ap.add_argument("--token", default=os.getenv("FLS_TOKEN", ""))
    ap.add_argument("--server-id", default=os.getenv("FLS_SERVER_ID"),
                    help="override the server id written by the mission")
    args = ap.parse_args()
    if not args.token:
        ap.error("a token is required: --token or the FLS_TOKEN environment variable")

    fwd = Forwarder(args.api, args.token, args.server_id)
    log(f"forwarding to {args.api}")
    try:
        if args.stdin:
            follow_stdin(fwd)
        else:
            follow_file(fwd, args.rpt_dir, args.file)
    except KeyboardInterrupt:
        log("stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
