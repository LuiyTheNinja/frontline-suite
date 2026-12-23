"""Frontline Suite API.

    POST /api/v1/theater/init                  game server: "here is my map"
    POST /api/v1/telemetry/events              game server: "here is what happened"
    GET  /api/v1/theater/{server_id}/state     intelligence picture as GeoJSON
    GET  /api/v1/theater/{server_id}/map.png   the same picture as a NATO-style PNG

Helpers used by the web map and the bot:

    GET  /api/v1/theaters
    GET  /api/v1/theater/{server_id}/basemap.png
    GET  /api/v1/theater/{server_id}/grid/{grid_ref}
    GET  /healthz

If a built copy of the web map is found (frontend/dist, or the folder named in
FLS_WEB_DIR) it is served at "/", so the whole thing can run from this one
program with no Node and no Docker.
"""
from __future__ import annotations

import asyncio
import hmac
import logging
import os
import time
from collections import OrderedDict
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional, TypeVar

import numpy as np
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import AwareDatetime, BaseModel, ValidationError

from .config import load_settings
from .database import Database, TheaterRow
from .engine import mgrs
from .engine.flot import EventRow, HALF_LIFE_S, assess_point, compute_state, max_useful_age_s
from .models.schemas import (
    GridAssessment,
    IngestResult,
    InitResult,
    TelemetryBatch,
    TheaterInit,
    TheaterState,
    TheaterSummary,
)
from .renderer.map_painter import MapPainter, dtg

log = logging.getLogger("frontline")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

settings = load_settings()
db = Database(settings.db_path)
painter = MapPainter()

_versions: dict[str, int] = {}                       # bumped on every write per server
_state_cache: dict[str, "OrderedDict[Any, tuple[dict, float]]"] = {}
_png_cache: dict[str, "OrderedDict[Any, bytes]"] = {}
_compute_locks: dict[str, asyncio.Lock] = {}
_paint_locks: dict[str, asyncio.Lock] = {}
_last_prune = 0.0
_background: set[asyncio.Task] = set()

M = TypeVar("M", bound=BaseModel)
MAX_AGE_S = max(max_useful_age_s(t) for t in HALF_LIFE_S)
REWIND_WINDOW_S = 2 * 3600.0     # how far back the timeline can be rewound
REWIND_STEP_S = 30.0             # rewinds snap to this, so they can be cached
CACHE_ENTRIES = 24               # remembered pictures per server
UNSIGNED_BODY_LIMIT = 256 * 1024  # body cap when no X-Server-Token header came first
# At most this many heavy jobs (clustering, painting) run at once. A burst of
# map requests queues up instead of eating every CPU core.
_heavy = asyncio.Semaphore(3)


async def _run_heavy(fn, *args):
    async with _heavy:
        return await asyncio.to_thread(fn, *args)


@asynccontextmanager
async def lifespan(_: FastAPI):
    await db.connect()
    if not settings.server_tokens:
        log.warning("FLS_SERVER_TOKENS is empty: every POST will be refused with 503.")
    log.info("Frontline Suite ready. Database: %s", settings.db_path)
    yield
    await db.close()


app = FastAPI(
    title="Frontline Suite",
    version="0.9.1",
    summary="Doctrine-accurate tactical intelligence and FLOT engine for milsim servers.",
    lifespan=lifespan,
)


# ------------------------------- middleware --------------------------------
def _token_scope(presented: str) -> set[str]:
    """Server ids this token may write to. Compares every configured token in
    constant time so response timing does not reveal how close a guess was."""
    scope: set[str] = set()
    for server_id, token in settings.server_tokens.items():
        if hmac.compare_digest(presented.encode(), token.encode()):
            scope.add(server_id)
    return scope


@app.middleware("http")
async def server_token_auth(request: Request, call_next):
    """Gatekeeper for writes. Reads (GET) are open by design: they only ever
    expose the blurred intelligence picture, never raw positions."""
    request.state.token_scope = None
    if request.method == "POST" and request.url.path.startswith("/api/v1/"):
        if not settings.server_tokens:
            return JSONResponse(
                {"detail": "No server tokens configured. Set FLS_SERVER_TOKENS."}, status_code=503
            )
        length = request.headers.get("content-length")
        if length and length.isdigit() and int(length) > settings.max_body_bytes:
            return JSONResponse({"detail": "Request body too large."}, status_code=413)
        presented = request.headers.get("x-server-token")
        if presented is not None:
            scope = _token_scope(presented)
            if not scope:
                return JSONResponse({"detail": "Invalid X-Server-Token."}, status_code=401)
            request.state.token_scope = scope
    return await call_next(request)


app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["Content-Type", "X-Server-Token"],
    expose_headers=["X-Render-Ms"],
)


def _authorize(request: Request, server_id: str, body_token: Optional[str]) -> None:
    scope = request.state.token_scope
    if scope is None and body_token:
        # Fallback for engines whose HTTP client cannot send custom headers.
        scope = _token_scope(body_token)
    if not scope:
        raise HTTPException(401, "Missing or invalid X-Server-Token.")
    if server_id not in scope and "*" not in scope:
        raise HTTPException(403, f"This token may not write to server_id '{server_id}'.")


async def _parse(request: Request, model: type[M]) -> M:
    """Validate the raw body ourselves so game engines that post JSON with an
    odd Content-Type (or none) are still understood."""
    # A caller that already proved itself with the header may send a big body
    # (a whole elevation grid). Anyone else gets a small allowance, and we stop
    # reading the moment it is used up, so a stranger cannot fill our memory.
    limit = settings.max_body_bytes if request.state.token_scope else UNSIGNED_BODY_LIMIT
    chunks, size = [], 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > limit:
            raise HTTPException(413, "Request body too large.")
        chunks.append(chunk)
    raw = b"".join(chunks)
    if not raw:
        # Not the sender's mistake, so answer "try again" (503), never "bad data" (422).
        # Arma Reforger's HTTP client re-sends an EMPTY body when a kept-alive connection
        # is closed under it, and uvicorn's httptools parser discards every body that
        # Reforger sends over plain http://. See the start command in backend/Dockerfile.
        log.warning("%s arrived with an empty body; asked the sender to repeat it. If this "
                    "happens every time, start uvicorn with: --http h11", request.url.path)
        raise HTTPException(503, "The request body arrived empty. Send it again.")
    try:
        return model.model_validate_json(raw)
    except ValidationError as exc:
        raise HTTPException(
            422, exc.errors(include_url=False, include_input=False, include_context=False)
        ) from exc


def _touch(server_id: str) -> None:
    _versions[server_id] = _versions.get(server_id, 0) + 1
    _state_cache.pop(server_id, None)
    _png_cache.pop(server_id, None)


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


async def _theater_or_404(server_id: str) -> TheaterRow:
    theater = await db.get_theater(server_id)
    if theater is None:
        raise HTTPException(404, f"Unknown server_id '{server_id}'. Has it sent /theater/init?")
    return theater


def _static_layers(theater: TheaterRow):
    return painter.static_for(
        server_id=theater.server_id, theater=theater.theater,
        world_size=theater.world_size_m, grid_format=theater.grid_format,
        resolution_m=theater.resolution_m, heights=theater.heights, revision=theater.revision,
    )


# ------------------------------- write side --------------------------------
_BODY_DOC = "JSON body. Schema: docs/telemetry-schema-v1.json (generated from app/models/schemas.py)."


@app.post("/api/v1/theater/init", response_model=InitResult, tags=["ingest"],
          description="Sent once at mission start. " + _BODY_DOC)
async def theater_init(request: Request) -> InitResult:
    payload = await _parse(request, TheaterInit)
    _authorize(request, payload.server_id, payload.server_token)

    grid = payload.elevation_sample_grid
    heights = np.asarray(grid.heights, dtype=np.float32)
    total_rows = grid.total_rows or (grid.row_offset + heights.shape[0])
    if grid.row_offset + heights.shape[0] > total_rows:
        raise HTTPException(422, "row_offset + rows sent exceeds total_rows.")

    theater = await db.save_theater_slice(
        server_id=payload.server_id, theater=payload.theater,
        world_size_m=payload.world_size_meters, grid_format=payload.grid_format,
        resolution_m=grid.resolution_m, row_offset=grid.row_offset,
        total_rows=total_rows, slice_heights=heights,
    )
    _touch(payload.server_id)
    if theater.terrain_ready:
        # Paint the slow terrain layer now, off the event loop, so the first
        # map request is already fast.
        task = asyncio.create_task(asyncio.to_thread(_static_layers, theater))
        _background.add(task)
        task.add_done_callback(_background.discard)
    log.info("theater init %s (%s) rows %d/%d", theater.server_id, theater.theater,
             theater.rows_received, theater.grid_rows)
    return InitResult(
        server_id=theater.server_id, theater=theater.theater, grid_rows=theater.grid_rows,
        grid_cols=theater.grid_cols, rows_received=theater.rows_received,
        terrain_ready=theater.terrain_ready,
    )


@app.post("/api/v1/telemetry/events", response_model=IngestResult, status_code=202,
          tags=["ingest"], description="Batched every 5 seconds. " + _BODY_DOC)
async def telemetry_events(request: Request) -> IngestResult:
    global _last_prune
    payload = await _parse(request, TelemetryBatch)
    _authorize(request, payload.server_id, payload.server_token)

    theater = await db.get_theater(payload.server_id)
    if theater is None:
        raise HTTPException(409, "Theater not initialised. POST /api/v1/theater/init first.")

    now = time.time()
    # Never trust a game clock that claims to be in the future.
    ts = min(payload.timestamp_utc.timestamp(), now) if payload.timestamp_utc else now
    q, world = settings.quantize_m, theater.world_size_m

    rows, dropped = [], 0
    for e in payload.events:
        x, y = e.pos
        too_old = (now - ts) > max_useful_age_s(e.type) + REWIND_WINDOW_S
        off_map = not (-500 <= x <= world + 500 and -500 <= y <= world + 500)
        if e.weight <= 0 or too_old or off_map:
            dropped += 1
            continue
        # Defence in depth: snap to the 25 m lattice again even though the
        # plugin already did. Exact positions never reach the disk.
        qx = min(max(round(x / q) * q, 0.0), world)
        qy = min(max(round(y / q) * q, 0.0), world)
        rows.append((ts, e.type, e.faction, qx, qy, e.weight))

    await db.insert_events(payload.server_id, rows)
    if rows:
        _touch(payload.server_id)
    if now - _last_prune > 600:
        _last_prune = now
        removed = await db.prune(
            {t: now - max_useful_age_s(t) - REWIND_WINDOW_S for t in HALF_LIFE_S}
        )
        if removed:
            log.info("pruned %d faded reports", removed)
    return IngestResult(accepted=len(rows), dropped=dropped, server_time_utc=_iso(now))


# ------------------------------- read side ---------------------------------
def _cache_get(store: dict, server_id: str, key: Any):
    entries = store.get(server_id)
    if entries is not None and key in entries:
        entries.move_to_end(key)
        return entries[key]
    return None


def _cache_put(store: dict, server_id: str, key: Any, value: Any) -> None:
    entries = store.setdefault(server_id, OrderedDict())
    entries[key] = value
    entries.move_to_end(key)
    while len(entries) > CACHE_ENTRIES:
        entries.popitem(last=False)


async def _state_for(
    server_id: str, at: Optional[datetime]
) -> tuple[TheaterRow, dict[str, Any], float, Any]:
    theater = await _theater_or_404(server_id)
    now = time.time()
    if at is None:
        moment = now
        slot = ("live", int(now // 2))        # live viewers share one answer for 2 s
    else:
        # Rewinds snap to 30 s steps inside the rewind window. That keeps the
        # number of different questions small, so answers can be remembered.
        moment = min(max(at.timestamp(), now - REWIND_WINDOW_S), now)
        moment = (moment // REWIND_STEP_S) * REWIND_STEP_S
        slot = ("at", moment)
    key = (_versions.get(server_id, 0), theater.revision, slot)

    cached = _cache_get(_state_cache, server_id, key)
    if cached is not None:
        return theater, cached[0], cached[1], key

    # One computation per server at a time: ten browsers asking the same
    # question at once get one piece of work, not ten.
    async with _compute_locks.setdefault(server_id, asyncio.Lock()):
        cached = _cache_get(_state_cache, server_id, key)
        if cached is not None:
            return theater, cached[0], cached[1], key
        rows = await db.fetch_events(server_id, moment - MAX_AGE_S, moment)
        events = [EventRow(*r) for r in rows]
        digits = mgrs.digits_for(theater.grid_format)
        state = await _run_heavy(compute_state, events, theater.world_size_m, moment, digits)
        _cache_put(_state_cache, server_id, key, (state, moment))
    return theater, state, moment, key


@app.get("/api/v1/theater/{server_id}/state", response_model=TheaterState, tags=["intel"])
async def theater_state(
    server_id: str,
    at: Optional[AwareDatetime] = Query(
        None, description="Rewind: evaluate the picture as of this UTC time (ISO 8601)."),
) -> dict[str, Any]:
    theater, state, moment, _ = await _state_for(server_id, at)
    when = datetime.fromtimestamp(moment, timezone.utc)
    return {
        "server_id": theater.server_id,
        "theater": theater.theater,
        "world_size_meters": theater.world_size_m,
        "grid_format": theater.grid_format,
        "generated_at_utc": _iso(moment),
        "dtg": dtg(when),
        **state,
    }


@app.get("/api/v1/theater/{server_id}/map.png", tags=["intel"],
         responses={200: {"content": {"image/png": {}}}}, response_class=Response)
async def theater_map(
    server_id: str,
    at: Optional[AwareDatetime] = Query(None, description="Rewind to this UTC time."),
) -> Response:
    theater, state, moment, key = await _state_for(server_id, at)
    png = _cache_get(_png_cache, server_id, key)
    elapsed_ms = 0.0
    if png is None:
        # Same idea as for the state: many viewers, one painting.
        async with _paint_locks.setdefault(server_id, asyncio.Lock()):
            png = _cache_get(_png_cache, server_id, key)
            if png is None:
                static = await _run_heavy(_static_layers, theater)
                when = datetime.fromtimestamp(moment, timezone.utc)

                def paint() -> tuple[bytes, float]:
                    started = time.perf_counter()   # time only the per-request paint
                    data = painter.render_png(static, state, theater.world_size_m, when)
                    return data, (time.perf_counter() - started) * 1000.0

                png, elapsed_ms = await _run_heavy(paint)
                _cache_put(_png_cache, server_id, key, png)
    return Response(png, media_type="image/png", headers={
        "Cache-Control": "no-store", "X-Render-Ms": f"{elapsed_ms:.1f}",
    })


@app.get("/api/v1/theater/{server_id}/basemap.png", tags=["intel"],
         responses={200: {"content": {"image/png": {}}}}, response_class=Response)
async def theater_basemap(server_id: str) -> Response:
    """Terrain only. The web map lays its own live overlays on top of this."""
    theater = await _theater_or_404(server_id)
    static = await _run_heavy(_static_layers, theater)
    png = await _run_heavy(painter.basemap_png, static)
    return Response(png, media_type="image/png", headers={
        "Cache-Control": "public, max-age=300", "ETag": f'"{theater.server_id}-{theater.revision}"',
    })


@app.get("/api/v1/theater/{server_id}/grid/{grid_ref}", response_model=GridAssessment,
         tags=["intel"])
async def theater_grid(server_id: str, grid_ref: str) -> dict[str, Any]:
    """What does the S-2 know about one grid square?"""
    try:
        x, y, box_m = mgrs.parse_grid(grid_ref)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    theater, state, _, _ = await _state_for(server_id, None)
    if not (0 <= x <= theater.world_size_m and 0 <= y <= theater.world_size_m):
        raise HTTPException(422, "That grid is outside this theater.")

    elevation = None
    col, row = round(x / theater.resolution_m), round(y / theater.resolution_m)
    if 0 <= row < theater.grid_rows and 0 <= col < theater.grid_cols:
        h = float(theater.heights[row, col])
        elevation = None if np.isnan(h) else round(h, 1)

    digits = len("".join(ch for ch in grid_ref if ch.isdigit()))
    grid = mgrs.to_grid(x, y, digits)
    return {
        "grid": grid, "formatted": mgrs.format_grid(grid), "precision_m": box_m,
        "center": (x, y), "elevation_m": elevation, **assess_point(state, x, y, box_m),
    }


@app.get("/api/v1/theaters", response_model=list[TheaterSummary], tags=["intel"])
async def theaters() -> list[dict[str, Any]]:
    return [
        {
            "server_id": r[0], "theater": r[1], "world_size_meters": r[2], "grid_format": r[3],
            "terrain_ready": r[5] >= r[4], "initialized_at_utc": _iso(r[6]),
        }
        for r in await db.list_theaters()
    ]


@app.get("/healthz", tags=["ops"])
async def healthz() -> dict[str, Any]:
    return {"status": "ok", "time_utc": _iso(time.time())}


# ------------------------------- web map (optional) ------------------------
# Mounted last, so every /api route above wins. In the Docker setup this
# folder does not exist inside the backend image and nginx serves the page.
_web_dir = os.getenv("FLS_WEB_DIR") or str(Path(__file__).resolve().parents[2] / "frontend" / "dist")
if os.path.isfile(os.path.join(_web_dir, "index.html")):
    app.mount("/", StaticFiles(directory=_web_dir, html=True), name="web")
    log.info("serving the web map from %s", _web_dir)
