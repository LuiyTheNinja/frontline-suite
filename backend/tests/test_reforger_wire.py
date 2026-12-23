"""Speaks to a real uvicorn exactly the way Arma Reforger 1.9 does.

The bytes below were captured from the game. The in-process TestClient used by
the other tests never touches uvicorn's HTTP parser, so it cannot notice when
that parser discards the body of a request that offers "Upgrade: h2c".
"""
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]


def _reforger_post(port: int, path: str, payload: dict) -> tuple[int, dict]:
    body = json.dumps(payload).encode()
    head = (
        f"POST {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nAccept: */*\r\n"
        "Transfer-Encoding: chunked\r\nConnection: Upgrade, HTTP2-Settings\r\n"
        "Upgrade: h2c\r\nHTTP2-Settings: AAMAAABkAAQAAQAAAAIAAAAA\r\n"
        "User-Agent: Arma Reforger/1.9.0.42 (Client; Windows)\r\n"
        "Content-Type: application/json\r\nX-Server-Token: wire-token\r\n\r\n"
    ).encode()
    with socket.create_connection(("127.0.0.1", port), timeout=10) as s:
        s.sendall(head + b"%x\r\n" % len(body) + body + b"\r\n0\r\n\r\n")
        raw = b""
        while True:
            top, sep, rest = raw.partition(b"\r\n\r\n")
            if sep:
                length = next(int(line.split(b":")[1]) for line in top.split(b"\r\n")
                              if line.lower().startswith(b"content-length:"))
                if len(rest) >= length:
                    return int(top.split()[1]), json.loads(rest[:length])
            part = s.recv(65536)
            if not part:
                raise AssertionError(f"connection closed early: {raw[:200]!r}")
            raw += part


@pytest.fixture
def port(tmp_path):
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        number = probe.getsockname()[1]
    env = {**os.environ, "FLS_DB_PATH": str(tmp_path / "wire.db"), "FLS_SERVER_TOKENS": "wire:wire-token"}
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(number), "--http", "h11"],
        cwd=BACKEND, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(150):
            try:
                socket.create_connection(("127.0.0.1", number), timeout=1).close()
                break
            except OSError:
                assert proc.poll() is None, "uvicorn did not start"
                time.sleep(0.2)
        yield number
    finally:
        proc.terminate()
        proc.wait(timeout=10)


def test_a_reforger_server_can_upload_terrain_and_events(port):
    status, answer = _reforger_post(port, "/api/v1/theater/init", {
        "server_id": "wire", "theater": "Testland", "world_size_meters": 200,
        "elevation_sample_grid": {"resolution_m": 100, "heights": [[1, 2, 3]] * 3}})
    assert (status, answer.get("terrain_ready")) == (200, True), answer
    status, answer = _reforger_post(port, "/api/v1/telemetry/events", {
        "server_id": "wire",
        "events": [{"type": "CASUALTY", "faction": "BLUFOR", "pos": [100, 100], "weight": 0.9}]})
    assert (status, answer.get("accepted")) == (202, 1), answer
