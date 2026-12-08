"""Strict Pydantic v2 models for Frontline Suite.

Two families live here:

* Telemetry contracts  - what a game server is allowed to send us.
* GeoJSON contracts    - what we promise to hand back to maps and bots.

Every model forbids unknown fields. A typo in a plugin ("wieght") is rejected
loudly instead of being silently ignored.
"""
from __future__ import annotations

import math
from typing import Annotated, Any, Literal, Optional, Union

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
)

Faction = Literal["BLUFOR", "OPFOR", "INDEP"]
EventType = Literal["CONTACT_FIRE", "CASUALTY", "SECTOR_CAPTURE"]
GridFormat = Literal["MGRS_6", "MGRS_8", "MGRS_10"]

ServerId = Annotated[
    str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
]

MAX_GRID_SIDE = 1100          # 110 km world at 100 m, far beyond any Arma terrain
MAX_EVENTS_PER_BATCH = 500
MAX_WORLD_SIZE_M = 110_000.0


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


# --------------------------------------------------------------------------
# Telemetry (game server -> backend)
# --------------------------------------------------------------------------
class ElevationSampleGrid(StrictModel):
    """Terrain heights sampled on a square lattice.

    ``heights[row][col]``: ``row`` walks south -> north (the Y axis), ``col``
    walks west -> east (the X axis). The sample for ``heights[r][c]`` was taken
    at world position ``(c * resolution_m, (row_offset + r) * resolution_m)``.

    ``row_offset`` / ``total_rows`` are an optional extension that lets an
    engine with a small HTTP body limit (Arma Reforger: 1 MB) upload the grid
    in several slices. Leave them out to send the whole grid at once.
    """

    resolution_m: float = Field(gt=0, le=1000)
    heights: list[list[float]] = Field(min_length=1, max_length=MAX_GRID_SIDE)
    row_offset: int = Field(default=0, ge=0, lt=MAX_GRID_SIDE)
    total_rows: Optional[int] = Field(default=None, ge=1, le=MAX_GRID_SIDE)

    @field_validator("heights")
    @classmethod
    def _rectangular_and_finite(cls, rows: list[list[float]]) -> list[list[float]]:
        width = len(rows[0])
        if width < 1 or width > MAX_GRID_SIDE:
            raise ValueError(f"each row must hold 1..{MAX_GRID_SIDE} samples")
        for row in rows:
            if len(row) != width:
                raise ValueError("elevation grid must be rectangular")
            for h in row:
                if not math.isfinite(h) or abs(h) > 20_000:
                    raise ValueError("heights must be finite and within +/-20000 m")
        return rows


class TheaterInit(StrictModel):
    server_id: ServerId
    theater: Annotated[str, StringConstraints(min_length=1, max_length=64)]
    world_size_meters: float = Field(gt=0, le=MAX_WORLD_SIZE_M)
    grid_format: GridFormat = "MGRS_8"
    elevation_sample_grid: ElevationSampleGrid
    # Fallback for engines whose HTTP client cannot set custom headers.
    server_token: Optional[str] = Field(default=None, max_length=256)


class TelemetryEvent(StrictModel):
    type: EventType
    faction: Faction
    pos: tuple[float, float]
    weight: float = Field(ge=0.0, le=1.0)

    @field_validator("pos")
    @classmethod
    def _finite_pos(cls, pos: tuple[float, float]) -> tuple[float, float]:
        for v in pos:
            if not math.isfinite(v) or v < -5_000 or v > MAX_WORLD_SIZE_M + 5_000:
                raise ValueError("pos must be finite world metres")
        return pos


class TelemetryBatch(StrictModel):
    server_id: ServerId
    # Optional: if a game clock cannot produce UTC we stamp on arrival.
    timestamp_utc: Optional[AwareDatetime] = None
    events: list[TelemetryEvent] = Field(max_length=MAX_EVENTS_PER_BATCH)
    server_token: Optional[str] = Field(default=None, max_length=256)


# --------------------------------------------------------------------------
# GeoJSON (backend -> map / bot). Coordinates are game-world metres [x, y].
# --------------------------------------------------------------------------
Position = tuple[float, float]


class PointGeometry(StrictModel):
    type: Literal["Point"] = "Point"
    coordinates: Position


class LineStringGeometry(StrictModel):
    type: Literal["LineString"] = "LineString"
    coordinates: list[Position] = Field(min_length=2)


class PolygonGeometry(StrictModel):
    type: Literal["Polygon"] = "Polygon"
    coordinates: list[list[Position]] = Field(min_length=1)


Geometry = Union[PointGeometry, LineStringGeometry, PolygonGeometry]


class Feature(StrictModel):
    type: Literal["Feature"] = "Feature"
    id: str
    geometry: Geometry = Field(discriminator="type")
    properties: dict[str, Any]


class FeatureCollection(StrictModel):
    type: Literal["FeatureCollection"] = "FeatureCollection"
    features: list[Feature]


class TheaterSummary(StrictModel):
    server_id: str
    theater: str
    world_size_meters: float
    grid_format: str
    terrain_ready: bool
    initialized_at_utc: str


class TheaterState(StrictModel):
    server_id: str
    theater: str
    world_size_meters: float
    grid_format: str
    crs: str = "game-world-metres"
    generated_at_utc: str
    dtg: str
    suspected_aos: FeatureCollection
    flot_vectors: FeatureCollection
    hot_zones: FeatureCollection
    sectors: FeatureCollection
    stats: dict[str, Any]


class IngestResult(StrictModel):
    accepted: int
    dropped: int
    server_time_utc: str


class InitResult(StrictModel):
    server_id: str
    theater: str
    grid_rows: int
    grid_cols: int
    rows_received: int
    terrain_ready: bool


class GridAssessment(StrictModel):
    grid: str
    formatted: str
    precision_m: float
    center: Position
    elevation_m: Optional[float]
    inside_aos: list[dict[str, Any]]
    nearest_flot_m: Optional[float]
    nearest_hot_zone: Optional[dict[str, Any]]
    assessment: str
