"""Async SQLite persistence (WAL mode).

Two tables, nothing clever:

    theaters   one row per game server: map name, size, elevation grid (blob)
    events     the rolling notebook of combat reports

WAL ("write-ahead log") lets the map and the bot keep reading while a game
server is writing its 5-second batch, so nobody waits on anybody.

Positions are already rounded to 25 m before they are stored, and every row
is deleted once it has faded past usefulness, so this file never becomes a
long-term record of where players were.
"""
from __future__ import annotations

import asyncio
import os
import time
from dataclasses import dataclass
from typing import Optional, Sequence

import aiosqlite
import numpy as np

SCHEMA = """
CREATE TABLE IF NOT EXISTS theaters (
    server_id      TEXT PRIMARY KEY,
    theater        TEXT    NOT NULL,
    world_size_m   REAL    NOT NULL,
    grid_format    TEXT    NOT NULL,
    resolution_m   REAL    NOT NULL,
    grid_rows      INTEGER NOT NULL,
    grid_cols      INTEGER NOT NULL,
    rows_received  INTEGER NOT NULL,
    heights        BLOB    NOT NULL,
    initialized_at REAL    NOT NULL,
    revision       INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS events (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    server_id TEXT NOT NULL,
    ts        REAL NOT NULL,
    type      TEXT NOT NULL,
    faction   TEXT NOT NULL,
    x         REAL NOT NULL,
    y         REAL NOT NULL,
    weight    REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_events_server_ts ON events (server_id, ts);
"""


@dataclass
class TheaterRow:
    server_id: str
    theater: str
    world_size_m: float
    grid_format: str
    resolution_m: float
    grid_rows: int
    grid_cols: int
    rows_received: int
    heights: np.ndarray        # float32, shape (rows, cols), NaN = not yet uploaded
    initialized_at: float
    revision: int

    @property
    def terrain_ready(self) -> bool:
        return self.rows_received >= self.grid_rows


class Database:
    def __init__(self, path: str) -> None:
        self.path = path
        self._db: Optional[aiosqlite.Connection] = None
        self._write_lock = asyncio.Lock()

    async def connect(self) -> None:
        folder = os.path.dirname(os.path.abspath(self.path))
        os.makedirs(folder, exist_ok=True)
        self._db = await aiosqlite.connect(self.path)
        await self._db.execute("PRAGMA journal_mode=WAL")
        await self._db.execute("PRAGMA synchronous=NORMAL")
        await self._db.execute("PRAGMA busy_timeout=5000")
        await self._db.executescript(SCHEMA)
        await self._db.commit()

    async def close(self) -> None:
        if self._db is not None:
            await self._db.close()
            self._db = None

    @property
    def db(self) -> aiosqlite.Connection:
        if self._db is None:
            raise RuntimeError("database is not connected")
        return self._db

    # ------------------------------ theaters -------------------------------
    @staticmethod
    def _row_to_theater(row: Sequence) -> TheaterRow:
        rows, cols = int(row[5]), int(row[6])
        heights = np.frombuffer(row[8], dtype=np.float32).reshape(rows, cols).copy()
        return TheaterRow(
            server_id=row[0], theater=row[1], world_size_m=float(row[2]),
            grid_format=row[3], resolution_m=float(row[4]), grid_rows=rows,
            grid_cols=cols, rows_received=int(row[7]), heights=heights,
            initialized_at=float(row[9]), revision=int(row[10]),
        )

    async def get_theater(self, server_id: str) -> Optional[TheaterRow]:
        async with self.db.execute(
            "SELECT server_id, theater, world_size_m, grid_format, resolution_m, grid_rows,"
            " grid_cols, rows_received, heights, initialized_at, revision"
            " FROM theaters WHERE server_id = ?",
            (server_id,),
        ) as cur:
            row = await cur.fetchone()
        return self._row_to_theater(row) if row else None

    async def list_theaters(self) -> list[tuple]:
        async with self.db.execute(
            "SELECT server_id, theater, world_size_m, grid_format, grid_rows, rows_received,"
            " initialized_at FROM theaters ORDER BY server_id"
        ) as cur:
            return list(await cur.fetchall())

    async def save_theater_slice(
        self,
        *,
        server_id: str,
        theater: str,
        world_size_m: float,
        grid_format: str,
        resolution_m: float,
        row_offset: int,
        total_rows: int,
        slice_heights: np.ndarray,
    ) -> TheaterRow:
        """Store a whole elevation grid, or one slice of it.

        A slice starting at row 0 means "new mission": the old grid and the
        old battle are wiped so yesterday's war never bleeds into today's.
        """
        cols = int(slice_heights.shape[1])
        async with self._write_lock:
            existing = await self.get_theater(server_id)
            fresh = (
                row_offset == 0
                or existing is None
                or existing.grid_rows != total_rows
                or existing.grid_cols != cols
            )
            if fresh:
                grid = np.full((total_rows, cols), np.nan, dtype=np.float32)
                received = 0
                initialized_at = time.time()
                revision = (existing.revision + 1) if existing else 1
                await self.db.execute("DELETE FROM events WHERE server_id = ?", (server_id,))
            else:
                grid = existing.heights
                received = existing.rows_received
                initialized_at = existing.initialized_at
                revision = existing.revision + 1

            end = row_offset + slice_heights.shape[0]
            newly = int(np.isnan(grid[row_offset:end, 0]).sum())
            grid[row_offset:end, :] = slice_heights
            received = min(total_rows, received + newly)

            await self.db.execute(
                "INSERT INTO theaters (server_id, theater, world_size_m, grid_format,"
                " resolution_m, grid_rows, grid_cols, rows_received, heights, initialized_at,"
                " revision) VALUES (?,?,?,?,?,?,?,?,?,?,?)"
                " ON CONFLICT(server_id) DO UPDATE SET theater=excluded.theater,"
                " world_size_m=excluded.world_size_m, grid_format=excluded.grid_format,"
                " resolution_m=excluded.resolution_m, grid_rows=excluded.grid_rows,"
                " grid_cols=excluded.grid_cols, rows_received=excluded.rows_received,"
                " heights=excluded.heights, initialized_at=excluded.initialized_at,"
                " revision=excluded.revision",
                (server_id, theater, world_size_m, grid_format, resolution_m, total_rows,
                 cols, received, grid.astype(np.float32).tobytes(), initialized_at, revision),
            )
            await self.db.commit()
            return TheaterRow(server_id, theater, world_size_m, grid_format, resolution_m,
                              total_rows, cols, received, grid, initialized_at, revision)

    # ------------------------------ events ---------------------------------
    async def insert_events(
        self, server_id: str, rows: Sequence[tuple[float, str, str, float, float, float]]
    ) -> None:
        """rows: (ts, type, faction, x, y, weight)"""
        if not rows:
            return
        async with self._write_lock:
            await self.db.executemany(
                "INSERT INTO events (server_id, ts, type, faction, x, y, weight)"
                " VALUES (?,?,?,?,?,?,?)",
                [(server_id, *r) for r in rows],
            )
            await self.db.commit()

    async def fetch_events(
        self, server_id: str, since_ts: float, until_ts: float
    ) -> list[tuple[float, str, str, float, float, float]]:
        async with self.db.execute(
            "SELECT ts, type, faction, x, y, weight FROM events"
            " WHERE server_id = ? AND ts >= ? AND ts <= ? ORDER BY ts, id",
            (server_id, since_ts, until_ts),
        ) as cur:
            return list(await cur.fetchall())

    async def prune(self, cutoffs: dict[str, float]) -> int:
        """Delete reports that have faded to nothing. cutoffs: type -> oldest ts kept."""
        removed = 0
        async with self._write_lock:
            for event_type, cutoff in cutoffs.items():
                cur = await self.db.execute(
                    "DELETE FROM events WHERE type = ? AND ts < ?", (event_type, cutoff)
                )
                removed += cur.rowcount or 0
            await self.db.commit()
        return removed
