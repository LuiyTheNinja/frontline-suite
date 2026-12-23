"""HTTP-level checks: auth, validation, anti-meta rounding, robustness.

Runs the real FastAPI app in-process against a throwaway database.
    pytest -q
"""
import json
import os
import random
import struct
import tempfile
from datetime import datetime, timedelta, timezone

import pytest

_TMP = tempfile.mkdtemp(prefix="fls-test-")
os.environ["FLS_DB_PATH"] = os.path.join(_TMP, "test.db")
os.environ["FLS_SERVER_TOKENS"] = "alpha:token-alpha,bravo:token-bravo,*:token-admin"
os.environ["FLS_WEB_DIR"] = os.path.join(_TMP, "web")
os.makedirs(os.environ["FLS_WEB_DIR"])
with open(os.path.join(os.environ["FLS_WEB_DIR"], "index.html"), "w") as _f:
    _f.write("<!doctype html><title>stand-in web map</title>")

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app, db  # noqa: E402

ALPHA = {"X-Server-Token": "token-alpha"}
GRID = [[float((r * 7 + c * 3) % 40) for c in range(21)] for r in range(21)]   # 2 km at 100 m


def init_body(server_id="alpha", **grid_extra):
    return {
        "server_id": server_id, "theater": "Testland", "world_size_meters": 2000,
        "grid_format": "MGRS_8",
        "elevation_sample_grid": {"resolution_m": 100, "heights": GRID, **grid_extra},
    }


def batch(events, server_id="alpha", **extra):
    return {"server_id": server_id, "events": events, **extra}


def ev(kind="CONTACT_FIRE", faction="OPFOR", pos=(1012.4, 987.6), weight=0.6):
    return {"type": kind, "faction": faction, "pos": list(pos), "weight": weight}


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        assert c.post("/api/v1/theater/init", json=init_body(), headers=ALPHA).status_code == 200
        yield c


# ------------------------------ auth ---------------------------------------
def test_writes_need_a_token(client):
    assert client.post("/api/v1/telemetry/events", json=batch([])).status_code == 401
    assert client.post("/api/v1/theater/init", json=init_body()).status_code == 401


def test_wrong_token_is_refused(client):
    r = client.post("/api/v1/telemetry/events", json=batch([]), headers={"X-Server-Token": "nope"})
    assert r.status_code == 401


def test_token_cannot_write_to_another_server(client):
    r = client.post("/api/v1/telemetry/events", json=batch([], server_id="bravo"), headers=ALPHA)
    assert r.status_code == 403


def test_bad_header_is_not_rescued_by_a_good_body_token(client):
    r = client.post("/api/v1/telemetry/events", json=batch([], server_token="token-alpha"),
                    headers={"X-Server-Token": "nope"})
    assert r.status_code == 401


def test_body_token_works_when_the_engine_cannot_send_headers(client):
    r = client.post("/api/v1/telemetry/events", content=json.dumps(batch([ev()], server_token="token-alpha")),
                    headers={"Content-Type": "application/octet-stream"})
    assert r.status_code == 202 and r.json()["accepted"] == 1


def test_wildcard_token_reaches_any_server(client):
    r = client.post("/api/v1/theater/init", json=init_body("charlie"), headers={"X-Server-Token": "token-admin"})
    assert r.status_code == 200


def test_reads_are_open_and_unknown_servers_404(client):
    assert client.get("/api/v1/theater/alpha/state").status_code == 200
    assert client.get("/api/v1/theater/nobody/state").status_code == 404
    assert client.get("/api/v1/theater/nobody/map.png").status_code == 404


def test_events_before_init_get_409(client):
    r = client.post("/api/v1/telemetry/events", json=batch([ev()], server_id="bravo"),
                    headers={"X-Server-Token": "token-bravo"})
    assert r.status_code == 409


# ------------------------------ validation ---------------------------------
@pytest.mark.parametrize("bad", [
    {"type": "NUKE", "faction": "OPFOR", "pos": [1, 1], "weight": 0.5},
    {"type": "CASUALTY", "faction": "ALIENS", "pos": [1, 1], "weight": 0.5},
    {"type": "CASUALTY", "faction": "OPFOR", "pos": [1], "weight": 0.5},
    {"type": "CASUALTY", "faction": "OPFOR", "pos": [1, 1, 1], "weight": 0.5},
    {"type": "CASUALTY", "faction": "OPFOR", "pos": [1, 1], "weight": 1.5},
    {"type": "CASUALTY", "faction": "OPFOR", "pos": [1, 1], "weight": -0.1},
    {"type": "CASUALTY", "faction": "OPFOR", "pos": [1e12, 1], "weight": 0.5},
    {"type": "CASUALTY", "faction": "OPFOR", "pos": ["a", 1], "weight": 0.5},
    {"type": "CASUALTY", "faction": "OPFOR", "pos": [1, 1], "wieght": 0.5},
    {"type": "CASUALTY", "faction": "OPFOR", "pos": [1, 1], "weight": 0.5, "player": "Bob"},
])
def test_malformed_events_are_rejected_not_stored(client, bad):
    r = client.post("/api/v1/telemetry/events", json=batch([bad]), headers=ALPHA)
    assert r.status_code == 422


@pytest.mark.parametrize("raw", [
    b"not json", b"[]", b"null", b"{", b'{"server_id": "alpha"}',
    b'{"server_id": "../etc", "events": []}', b'{"server_id": "alpha", "events": "x"}',
    b'{"server_id": "alpha", "events": [], "timestamp_utc": "yesterday"}',
    b'{"server_id": "alpha", "events": [], "timestamp_utc": "2026-12-04T22:00:00"}',
    b'{"server_id": "alpha", "events": [{"type":"CASUALTY","faction":"OPFOR","pos":[NaN,1],"weight":1}]}',
    b"\xff\xfe\x00garbage",
    b'{"server_id": "alpha", "events": ' + b"[" * 5000 + b"]" * 5000 + b"}",
])
def test_garbage_bodies_never_crash_the_server(client, raw):
    for path in ("/api/v1/telemetry/events", "/api/v1/theater/init"):
        r = client.post(path, content=raw, headers=ALPHA)
        assert r.status_code == 422, (path, raw[:40], r.status_code)


def test_an_empty_body_is_asked_for_again_not_refused(client):
    """Reforger repeats a request with an empty body when its connection drops. The plugin
    keeps the batch on a 503 and throws it away on a 422."""
    for path in ("/api/v1/telemetry/events", "/api/v1/theater/init"):
        assert client.post(path, content=b"", headers=ALPHA).status_code == 503


def test_too_many_events_in_one_batch(client):
    r = client.post("/api/v1/telemetry/events", json=batch([ev()] * 501), headers=ALPHA)
    assert r.status_code == 422


def test_unsigned_bodies_are_cut_off_early(client):
    big = json.dumps(batch([], server_token="token-alpha", )).encode() + b" " * 400_000
    assert client.post("/api/v1/telemetry/events", content=big).status_code == 413


def test_ragged_or_non_finite_elevation_is_rejected(client):
    body = init_body()
    body["elevation_sample_grid"]["heights"] = [[1, 2, 3], [1, 2]]
    assert client.post("/api/v1/theater/init", json=body, headers=ALPHA).status_code == 422
    raw = json.dumps(init_body()).replace("0.0", "1e999", 1)
    assert client.post("/api/v1/theater/init", content=raw, headers=ALPHA).status_code == 422


# ------------------------------ behaviour ----------------------------------
def test_positions_are_rounded_to_25_m_before_they_touch_the_disk(client):
    r = client.post("/api/v1/telemetry/events",
                    json=batch([ev(pos=(1012.4, 987.6)), ev("CASUALTY", pos=(1513.0, 411.0), weight=0.9)]),
                    headers=ALPHA)
    assert r.status_code == 202

    async def stored():
        async with db.db.execute("SELECT x, y FROM events WHERE server_id = 'alpha'") as cur:
            return await cur.fetchall()

    rows = client.portal.call(stored)
    assert rows and all(x % 25 == 0 and y % 25 == 0 for x, y in rows)
    assert (1012.4, 987.6) not in rows and (1000.0, 1000.0) in rows


def test_off_map_zero_weight_and_ancient_events_are_dropped(client):
    old = (datetime.now(timezone.utc) - timedelta(days=3)).strftime("%Y-%m-%dT%H:%M:%SZ")
    r = client.post("/api/v1/telemetry/events", headers=ALPHA,
                    json=batch([ev(pos=(9000, 9000)), ev(weight=0.0)]))
    assert r.json() == {**r.json(), "accepted": 0, "dropped": 2}
    r = client.post("/api/v1/telemetry/events", headers=ALPHA, json=batch([ev()], timestamp_utc=old))
    assert r.json()["accepted"] == 0 and r.json()["dropped"] == 1


def test_a_clock_in_the_future_is_pulled_back_to_now(client):
    future = (datetime.now(timezone.utc) + timedelta(hours=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    r = client.post("/api/v1/telemetry/events", headers=ALPHA,
                    json=batch([ev(pos=(400, 1600), weight=1.0)] * 3, timestamp_utc=future))
    assert r.json()["accepted"] == 3
    aos = client.get("/api/v1/theater/alpha/state").json()["suspected_aos"]["features"]
    assert any(abs(f["properties"]["centroid"][0] - 400) < 30 for f in aos)   # visible right now


def test_state_is_valid_geojson_and_holds_no_raw_reports(client):
    state = client.get("/api/v1/theater/alpha/state").json()
    for key in ("suspected_aos", "flot_vectors", "hot_zones", "sectors"):
        assert state[key]["type"] == "FeatureCollection"
    text = json.dumps(state)
    assert '"events"' not in text and '"pos"' not in text and "1012.4" not in text


def test_map_png_is_a_1200_square_png(client):
    r = client.get("/api/v1/theater/alpha/map.png")
    assert r.status_code == 200 and r.headers["content-type"] == "image/png"
    assert r.content[:8] == b"\x89PNG\r\n\x1a\n"
    assert struct.unpack(">II", r.content[16:24]) == (1200, 1200)
    assert client.get("/api/v1/theater/alpha/basemap.png").content[:4] == b"\x89PNG"


def test_rewind_snaps_and_never_looks_into_the_future(client):
    past = (datetime.now(timezone.utc) - timedelta(minutes=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
    ahead = (datetime.now(timezone.utc) + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    then = client.get("/api/v1/theater/alpha/state", params={"at": past}).json()
    assert then["stats"]["reports_still_credible"] == 0          # nothing had happened yet
    later = client.get("/api/v1/theater/alpha/state", params={"at": ahead})
    assert later.status_code == 200
    assert client.get("/api/v1/theater/alpha/state", params={"at": "garbage"}).status_code == 422


def test_grid_lookup(client):
    ok = client.get("/api/v1/theater/alpha/grid/0100-0100").json()
    assert ok["formatted"] == "0100 0100" and ok["precision_m"] == 10 and ok["elevation_m"] is not None
    assert client.get("/api/v1/theater/alpha/grid/abcd").status_code == 422
    assert client.get("/api/v1/theater/alpha/grid/12345").status_code == 422
    assert client.get("/api/v1/theater/alpha/grid/99999999").status_code == 422   # outside a 2 km map


def test_sliced_terrain_upload(client):
    admin = {"X-Server-Token": "token-admin"}
    first = client.post("/api/v1/theater/init", headers=admin,
                        json=init_body("delta", row_offset=0, total_rows=42) | {})
    assert first.json()["terrain_ready"] is False and first.json()["rows_received"] == 21
    second = client.post("/api/v1/theater/init", headers=admin, json=init_body("delta", row_offset=21, total_rows=42))
    assert second.json()["terrain_ready"] is True
    overflow = client.post("/api/v1/theater/init", headers=admin, json=init_body("delta", row_offset=30, total_rows=42))
    assert overflow.status_code == 422
    assert client.get("/api/v1/theater/delta/map.png").status_code == 200


def test_new_mission_wipes_the_old_battle(client):
    admin = {"X-Server-Token": "token-admin"}
    client.post("/api/v1/theater/init", json=init_body("echo"), headers=admin)
    client.post("/api/v1/telemetry/events", json=batch([ev()] * 4, server_id="echo"), headers=admin)
    assert client.get("/api/v1/theater/echo/state").json()["stats"]["reports_on_file"] == 4
    client.post("/api/v1/theater/init", json=init_body("echo"), headers=admin)
    assert client.get("/api/v1/theater/echo/state").json()["stats"]["reports_on_file"] == 0


def test_random_battles_never_break_the_picture(client):
    """300 rounds of random (seeded) events, including three-way fights and
    reports stacked on one spot. Every answer must be a clean 200."""
    admin = {"X-Server-Token": "token-admin"}
    client.post("/api/v1/theater/init", json=init_body("fuzz"), headers=admin)
    rng = random.Random(42)
    for round_no in range(300):
        events = [
            ev(rng.choice(["CONTACT_FIRE", "CASUALTY", "SECTOR_CAPTURE"]),
               rng.choice(["BLUFOR", "OPFOR", "INDEP"]),
               (rng.choice([0, 500, 1000, 2000, rng.uniform(-400, 2400)]),
                rng.choice([0, 500, 1000, 2000, rng.uniform(-400, 2400)])),
               rng.choice([0.01, 0.3, 0.6, 1.0]))
            for _ in range(rng.randint(0, 12))
        ]
        assert client.post("/api/v1/telemetry/events", json=batch(events, server_id="fuzz"),
                           headers=admin).status_code == 202
        if round_no % 10 == 0:
            assert client.get("/api/v1/theater/fuzz/state").status_code == 200
        if round_no % 60 == 0:
            assert client.get("/api/v1/theater/fuzz/map.png").status_code == 200
    assert client.get("/api/v1/theater/fuzz/state").status_code == 200
    assert client.get("/api/v1/theater/fuzz/map.png").status_code == 200


def test_backend_can_serve_the_web_map_itself(client):
    page = client.get("/")
    assert page.status_code == 200 and "stand-in web map" in page.text
    assert client.get("/healthz").json()["status"] == "ok"            # API routes still win
    assert client.get("/api/v1/theaters").status_code == 200
    assert client.get("/no-such-file.js").status_code == 404
    assert client.get("/../app/main.py").status_code in (404, 400)   # cannot climb out of the folder
