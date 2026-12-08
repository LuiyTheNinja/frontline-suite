"""The S-2 brain: turns a pile of combat reports into intelligence.

Pipeline (all pure functions, no I/O, fully deterministic):

    raw events
      -> time decay            old reports lose weight (exponential half-life)
      -> sector resolution     the latest capture of a sector decides its owner
      -> suspected AOs         DBSCAN clusters -> buffered convex hulls
      -> control anchors       sectors + sustained AOs = "who holds what"
      -> FLOT                  Voronoi ridges between opposing anchors,
                               merged and straightened with Douglas-Peucker
      -> hot zones             strongest recent fighting, as MGRS grids

Nothing here ever returns a raw event position. Only hulls, lines and
cluster centroids leave this module.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Iterable, Optional, Sequence

import numpy as np
from scipy.spatial import QhullError, Voronoi
from shapely.geometry import LineString, MultiPoint, Point, Polygon, box, shape
from shapely import line_merge
from shapely.ops import unary_union
from sklearn.cluster import DBSCAN

from . import mgrs

# ----------------------------- tunables ------------------------------------
HALF_LIFE_S: dict[str, float] = {
    "CONTACT_FIRE": 10 * 60.0,       # gunfire goes stale fast
    "CASUALTY": 25 * 60.0,           # a body is firmer evidence
    "SECTOR_CAPTURE": 4 * 3600.0,    # holding ground matters for hours
}
MIN_EVENT_WEIGHT = 0.03      # below this a report is forgotten
MIN_CLUSTER_WEIGHT = 0.25    # total weight needed before we draw an AO at all

AO_EPS_M = 400.0             # DBSCAN neighbourhood radius
AO_BASE_RADIUS_M = 120.0     # an AO is never drawn tighter than this
AO_GROWTH_M = 100.0          # extra radius per ln(1 + intensity)
AO_MAX_RADIUS_M = 700.0

ANCHOR_MIN_INTENSITY = 1.0   # an AO this strong counts as "held ground" ...
ANCHOR_MAX_STALE_S = 600.0   # ... but only while reports are still coming in
SECTOR_ANCHOR_STRENGTH = 3.0
ANCHOR_MERGE_M = 25.0
POCKET_MIN_STRENGTH = 6.0    # weaker cut-off groups are raids, not pockets

FLOT_SIMPLIFY_M = 250.0      # Douglas-Peucker tolerance
FLOT_MIN_LENGTH_M = 200.0

HOT_EPS_M = 300.0
HOT_MIN_INTENSITY = 1.5
HOT_MAX_ZONES = 6

SECTOR_SNAP_M = 50.0         # captures within 50 m are "the same sector"

FACTIONS = ("BLUFOR", "OPFOR", "INDEP")


@dataclass(frozen=True)
class EventRow:
    ts: float          # unix seconds, UTC
    type: str
    faction: str
    x: float
    y: float
    weight: float


@dataclass(frozen=True)
class _Live:
    """An event after decay."""
    x: float
    y: float
    w: float
    type: str
    faction: str
    age_s: float


@dataclass(frozen=True)
class _Cell:
    """Every live report of one faction that landed on the same lattice point.

    Positions arrive rounded to 25 m, so a long firefight produces thousands of
    reports but only a few hundred distinct points. Clustering the points
    (with their weights added up) gives the same answer as clustering every
    report, at a fraction of the work."""
    x: float
    y: float
    w: float
    faction: str
    evidence: float        # like w, but sector captures count triple
    freshest_s: float
    oldest_s: float
    n_fire: int
    n_casualty: int
    n_sector: int


@dataclass(frozen=True)
class Anchor:
    x: float
    y: float
    faction: str
    strength: float
    kind: str          # "SECTOR" | "AO"


# ----------------------------- time decay ----------------------------------
def decayed_weight(weight: float, age_s: float, event_type: str) -> float:
    """weight * 0.5 ^ (age / half_life). After one half-life: half as loud."""
    half_life = HALF_LIFE_S[event_type]
    return weight * 0.5 ** (max(age_s, 0.0) / half_life)


def max_useful_age_s(event_type: str) -> float:
    """Age after which even a weight-1.0 event has faded below the floor."""
    return HALF_LIFE_S[event_type] * math.log2(1.0 / MIN_EVENT_WEIGHT)


def _decay(events: Iterable[EventRow], now: float) -> list[_Live]:
    live: list[_Live] = []
    for e in events:
        age = now - e.ts
        if age < 0:           # "future" relative to the requested moment
            continue
        w = decayed_weight(e.weight, age, e.type)
        if w >= MIN_EVENT_WEIGHT:
            live.append(_Live(e.x, e.y, w, e.type, e.faction, age))
    return live


def _resolve_sectors(events: Iterable[EventRow], now: float) -> list[_Live]:
    """Keep only the newest capture per sector location."""
    latest: dict[tuple[int, int], EventRow] = {}
    for e in events:
        if e.type != "SECTOR_CAPTURE" or e.ts > now:
            continue
        key = (round(e.x / SECTOR_SNAP_M), round(e.y / SECTOR_SNAP_M))
        if key not in latest or e.ts >= latest[key].ts:
            latest[key] = e
    out: list[_Live] = []
    for e in latest.values():
        age = now - e.ts
        w = decayed_weight(e.weight, age, e.type)
        if w >= MIN_EVENT_WEIGHT:
            out.append(_Live(e.x, e.y, w, e.type, e.faction, age))
    out.sort(key=lambda s: (s.x, s.y))
    return out


def _aggregate(points: Iterable[_Live]) -> list[_Cell]:
    acc: dict[tuple[float, float, str], list] = {}
    for p in points:
        slot = acc.get((p.x, p.y, p.faction))
        if slot is None:
            slot = acc[(p.x, p.y, p.faction)] = [0.0, 0.0, p.age_s, p.age_s, 0, 0, 0]
        slot[0] += p.w
        slot[1] += p.w * (3.0 if p.type == "SECTOR_CAPTURE" else 1.0)
        slot[2] = min(slot[2], p.age_s)
        slot[3] = max(slot[3], p.age_s)
        slot[4 + ("CONTACT_FIRE", "CASUALTY", "SECTOR_CAPTURE").index(p.type)] += 1
    return [
        _Cell(x, y, v[0], faction, v[1], v[2], v[3], v[4], v[5], v[6])
        for (x, y, faction), v in sorted(acc.items())
    ]


# ----------------------------- helpers -------------------------------------
def _round_coords(coords: Iterable[Sequence[float]]) -> list[tuple[float, float]]:
    return [(round(float(c[0]), 1), round(float(c[1]), 1)) for c in coords]


def _confidence_label(conf: float) -> str:
    if conf >= 0.75:
        return "CONFIRMED"
    if conf >= 0.40:
        return "PROBABLE"
    return "SUSPECTED"


def _cluster(coords: np.ndarray, weights: np.ndarray, eps: float) -> np.ndarray:
    """Weighted DBSCAN. A point is a cluster seed only if the reports within
    ``eps`` metres of it add up to at least MIN_CLUSTER_WEIGHT."""
    if len(coords) == 0:
        return np.empty(0, dtype=int)
    model = DBSCAN(eps=eps, min_samples=1)
    return model.fit(coords, sample_weight=weights / MIN_CLUSTER_WEIGHT).labels_


# ----------------------------- suspected AOs -------------------------------
def _build_aos(
    live: list[_Live], world_box: Polygon, digits: int
) -> list[dict[str, Any]]:
    features: list[dict[str, Any]] = []
    used_ids: set[str] = set()
    for faction in FACTIONS:
        pts = _aggregate(p for p in live if p.faction == faction)
        if not pts:
            continue
        coords = np.array([(p.x, p.y) for p in pts], dtype=float)
        weights = np.array([p.w for p in pts], dtype=float)
        labels = _cluster(coords, weights, AO_EPS_M)
        clusters = []
        for label in sorted(set(labels.tolist())):
            if label < 0:
                continue  # noise: too faint to report
            idx = np.where(labels == label)[0]
            intensity = float(weights[idx].sum())
            if intensity < MIN_CLUSTER_WEIGHT:
                continue
            clusters.append((intensity, idx))
        clusters.sort(key=lambda c: (-c[0], int(c[1][0])))

        for intensity, idx in clusters:
            c = coords[idx]
            w = weights[idx]
            cx = float(np.average(c[:, 0], weights=w))
            cy = float(np.average(c[:, 1], weights=w))
            radius = min(AO_MAX_RADIUS_M, AO_BASE_RADIUS_M + AO_GROWTH_M * math.log1p(intensity))
            hull = MultiPoint([tuple(p) for p in c]).convex_hull
            poly = hull.buffer(radius, quad_segs=6).simplify(12.0).intersection(world_box)
            if poly.is_empty:
                continue
            if poly.geom_type == "MultiPolygon":
                poly = max(poly.geoms, key=lambda g: g.area)
            if poly.geom_type != "Polygon":
                continue

            members = [pts[i] for i in idx]
            # A captured sector is a hard fact, a burst of gunfire is a rumour:
            # sector reports count triple towards confidence.
            evidence = sum(m.evidence for m in members)
            confidence = 1.0 - math.exp(-evidence / 3.0)
            counts = {
                "CONTACT_FIRE": sum(m.n_fire for m in members),
                "CASUALTY": sum(m.n_casualty for m in members),
                "SECTOR_CAPTURE": sum(m.n_sector for m in members),
            }
            base_id = f"AO-{faction[0]}-{mgrs.to_grid(cx, cy, 4)}"
            ao_id, n = base_id, 2
            while ao_id in used_ids:
                ao_id, n = f"{base_id}-{n}", n + 1
            used_ids.add(ao_id)

            features.append({
                "type": "Feature",
                "id": ao_id,
                "geometry": {
                    "type": "Polygon",
                    "coordinates": [_round_coords(poly.exterior.coords)],
                },
                "properties": {
                    "kind": "SUSPECTED_AO",
                    "faction": faction,
                    "intensity": round(intensity, 3),
                    "confidence": round(confidence, 3),
                    "confidence_label": _confidence_label(confidence),
                    "radius_m": round(radius, 1),
                    "area_km2": round(poly.area / 1e6, 3),
                    "centroid": (round(cx, 1), round(cy, 1)),
                    "mgrs": mgrs.to_grid_formatted(cx, cy, digits),
                    "reports": int(sum(counts.values())),
                    "report_mix": counts,
                    "freshest_report_min": round(min(m.freshest_s for m in members) / 60.0, 1),
                    "oldest_report_min": round(max(m.oldest_s for m in members) / 60.0, 1),
                },
            })
    return features


# ----------------------------- control anchors -----------------------------
def _build_anchors(sectors: list[_Live], aos: list[dict[str, Any]]) -> list[Anchor]:
    anchors: list[Anchor] = [
        Anchor(s.x, s.y, s.faction, SECTOR_ANCHOR_STRENGTH * s.w, "SECTOR") for s in sectors
    ]
    for ao in aos:
        p = ao["properties"]
        if p["intensity"] < ANCHOR_MIN_INTENSITY:
            continue
        if p["freshest_report_min"] * 60.0 > ANCHOR_MAX_STALE_S:
            continue  # still drawn as a fading AO, but no longer proof of control
        cx, cy = p["centroid"]
        near_own_sector = any(
            a.kind == "SECTOR" and a.faction == p["faction"]
            and math.hypot(a.x - cx, a.y - cy) < AO_EPS_M
            for a in anchors
        )
        if not near_own_sector:
            anchors.append(Anchor(cx, cy, p["faction"], p["intensity"], "AO"))

    # Two anchors on (almost) the same spot would break the Voronoi maths:
    # keep the stronger one.
    merged: list[Anchor] = []
    for a in sorted(anchors, key=lambda a: -a.strength):
        if all(math.hypot(a.x - m.x, a.y - m.y) >= ANCHOR_MERGE_M for m in merged):
            merged.append(a)
    merged.sort(key=lambda a: (a.x, a.y, a.faction))
    return merged


# ----------------------------- FLOT ----------------------------------------
def _voronoi_ridges(
    anchors: list[Anchor], world_size: float, world_box: Polygon
) -> list[tuple[int, int, LineString]]:
    """Every pair of anchors whose Voronoi cells touch inside the map, with
    the shared edge (the "ridge") clipped to the map: [(i, j, segment), ...]."""
    if len(anchors) < 2:
        return []
    real = np.array([(a.x, a.y) for a in anchors], dtype=float)
    # Eight far-away "ghost" points fence the map in, so every real anchor
    # gets a closed Voronoi cell and no ridge runs off to infinity.
    c, r = world_size / 2.0, world_size * 20.0
    ghosts = np.array(
        [(c + r * math.cos(k * math.pi / 4), c + r * math.sin(k * math.pi / 4)) for k in range(8)]
    )
    try:
        vor = Voronoi(np.vstack([real, ghosts]))
    except (QhullError, ValueError):
        return []

    n_real = len(anchors)
    ridges: list[tuple[int, int, LineString]] = []
    for (p, q), verts in zip(vor.ridge_points, vor.ridge_vertices):
        if p >= n_real or q >= n_real or -1 in verts:
            continue
        seg = LineString([vor.vertices[verts[0]], vor.vertices[verts[1]]]).intersection(world_box)
        if seg.is_empty or seg.geom_type != "LineString" or seg.length < 1.0:
            continue
        ridges.append((int(p), int(q), seg))
    return ridges


def _cut_off_groups(
    anchors: list[Anchor], ridges: list[tuple[int, int, LineString]]
) -> list[list[int]]:
    """Groups of same-faction anchors that are NOT connected to their side's
    main body (the strongest connected group). These are the pockets, the
    exclaves and the raids.

    Two friendly anchors are connected when their Voronoi cells touch AND the
    straight road between them never crosses enemy-held ground."""
    parent = list(range(len(anchors)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    xy = np.array([(a.x, a.y) for a in anchors], dtype=float)
    steps = np.linspace(0.1, 0.9, 9)[:, None]

    def road_is_open(i: int, j: int) -> bool:
        """Walk the straight road from anchor i to anchor j. It is open only
        if every step of the way is closer to a friend than to an enemy."""
        samples = xy[i] + steps * (xy[j] - xy[i])
        nearest = np.argmin(((samples[:, None, :] - xy[None, :, :]) ** 2).sum(axis=2), axis=1)
        return all(anchors[k].faction == anchors[i].faction for k in nearest)

    for i, j, _seg in ridges:
        if anchors[i].faction == anchors[j].faction and road_is_open(i, j):
            parent[find(i)] = find(j)

    groups: dict[int, list[int]] = {}
    for i in range(len(anchors)):
        groups.setdefault(find(i), []).append(i)

    def strength(group: list[int]) -> float:
        return sum(anchors[i].strength for i in group)

    cut_off: list[list[int]] = []
    for faction in FACTIONS:
        mine = [g for g in groups.values() if anchors[g[0]].faction == faction]
        if len(mine) > 1:
            main = max(mine, key=lambda g: (strength(g), -min(g)))
            cut_off.extend(g for g in mine if g is not main)
    return cut_off


def _ridge_lines(
    anchors: list[Anchor], ridges: list[tuple[int, int, LineString]]
) -> list[tuple[tuple[str, str], LineString]]:
    """Ridges between anchors of *different* factions, merged into continuous
    lines. Returns [((faction_a, faction_b), line), ...]."""
    by_pair: dict[tuple[str, str], list[LineString]] = {}
    for i, j, seg in ridges:
        fa, fb = anchors[i].faction, anchors[j].faction
        if fa != fb:
            by_pair.setdefault(tuple(sorted((fa, fb))), []).append(seg)

    out: list[tuple[tuple[str, str], LineString]] = []
    for pair in sorted(by_pair):
        merged = line_merge(unary_union(by_pair[pair]))
        parts = [merged] if merged.geom_type == "LineString" else list(getattr(merged, "geoms", []))
        for line in parts:
            if line.geom_type == "LineString" and not line.is_empty:
                out.append((pair, line))
    return out


def _nearest_faction(anchors: list[Anchor], x: float, y: float) -> Optional[str]:
    if not anchors:
        return None
    return min(anchors, key=lambda a: (a.x - x) ** 2 + (a.y - y) ** 2).faction


def _sides(line: LineString, anchors: list[Anchor]) -> tuple[Optional[str], Optional[str]]:
    """Which faction sits to the left / right of the line's direction."""
    coords = list(line.coords)
    best, best_len = None, -1.0
    for a, b in zip(coords[:-1], coords[1:]):
        length = math.hypot(b[0] - a[0], b[1] - a[1])
        if length > best_len:
            best, best_len = (a, b), length
    if best is None or best_len <= 0:
        return None, None
    (ax, ay), (bx, by) = best
    mx, my = (ax + bx) / 2.0, (ay + by) / 2.0
    nx, ny = -(by - ay) / best_len, (bx - ax) / best_len   # left-hand normal
    probe = 60.0
    return (
        _nearest_faction(anchors, mx + nx * probe, my + ny * probe),
        _nearest_faction(anchors, mx - nx * probe, my - ny * probe),
    )


def _build_flot(
    anchors: list[Anchor], world_size: float, world_box: Polygon, digits: int
) -> tuple[list[dict[str, Any]], list[Anchor]]:
    anchors = list(anchors)
    ridges: list[tuple[int, int, LineString]] = []
    # A few stray shots deep in enemy ground (a recon team's firefight) would
    # carve out a tiny island of "control". Doctrine says a pocket is a
    # *surrounded force*, so a cut-off group only survives if it holds a
    # sector or is fighting hard. Weak ones are dropped and the line redrawn.
    for _ in range(6):
        ridges = _voronoi_ridges(anchors, world_size, world_box)
        weak: set[int] = set()
        for group in _cut_off_groups(anchors, ridges):
            holds_sector = any(anchors[i].kind == "SECTOR" for i in group)
            if not holds_sector and sum(anchors[i].strength for i in group) < POCKET_MIN_STRENGTH:
                weak.update(group)
        if not weak:
            break
        anchors = [a for i, a in enumerate(anchors) if i not in weak]
    lines = _ridge_lines(anchors, ridges) if len({a.faction for a in anchors}) >= 2 else []

    features: list[dict[str, Any]] = []
    for pair, raw in lines:
        is_ring = raw.is_closed and len(raw.coords) >= 4
        line = raw.simplify(FLOT_SIMPLIFY_M, preserve_topology=False)
        if is_ring and (line.is_empty or len(line.coords) < 4):
            line = raw.simplify(FLOT_SIMPLIFY_M / 4.0, preserve_topology=True)
        if line.is_empty or len(line.coords) < 2:
            continue
        if not is_ring and line.length < FLOT_MIN_LENGTH_M:
            continue

        left, right = _sides(line, anchors)
        props: dict[str, Any] = {
            "kind": "FLOT",
            "between": list(pair),
            "length_m": round(line.length, 1),
            "vertices": len(line.coords),
            "encirclement": bool(is_ring),
            "left_faction": left,
            "right_faction": right,
            "start_mgrs": mgrs.to_grid_formatted(*line.coords[0], digits),
            "end_mgrs": mgrs.to_grid_formatted(*line.coords[-1], digits),
        }
        if is_ring:
            pocket = Polygon(raw)
            rp = pocket.representative_point()
            inside = [a for a in anchors if pocket.contains(Point(a.x, a.y))]
            props["enclosed_faction"] = (
                max(inside, key=lambda a: a.strength).faction
                if inside else _nearest_faction(anchors, rp.x, rp.y)
            )
            props["pocket_area_km2"] = round(pocket.area / 1e6, 3)
            props["pocket_mgrs"] = mgrs.to_grid_formatted(rp.x, rp.y, digits)
        features.append({
            "type": "Feature",
            "id": f"FLOT-{len(features) + 1}",
            "geometry": {"type": "LineString", "coordinates": _round_coords(line.coords)},
            "properties": props,
        })
    return features, anchors


# ----------------------------- hot zones -----------------------------------
def _build_hot_zones(live: list[_Live], digits: int) -> list[dict[str, Any]]:
    pts = _aggregate(p for p in live if p.type in ("CONTACT_FIRE", "CASUALTY"))
    if not pts:
        return []
    coords = np.array([(p.x, p.y) for p in pts], dtype=float)
    weights = np.array([p.w for p in pts], dtype=float)
    labels = _cluster(coords, weights, HOT_EPS_M)
    zones = []
    for label in sorted(set(labels.tolist())):
        if label < 0:
            continue
        idx = np.where(labels == label)[0]
        intensity = float(weights[idx].sum())
        if intensity < HOT_MIN_INTENSITY:
            continue
        cx = float(np.average(coords[idx, 0], weights=weights[idx]))
        cy = float(np.average(coords[idx, 1], weights=weights[idx]))
        members = [pts[i] for i in idx]
        per_faction = {
            f: round(sum(m.w for m in members if m.faction == f), 3)
            for f in FACTIONS if any(m.faction == f for m in members)
        }
        zones.append((intensity, cx, cy, members, per_faction))
    zones.sort(key=lambda z: (-z[0], z[1], z[2]))

    features = []
    for rank, (intensity, cx, cy, members, per_faction) in enumerate(zones[:HOT_MAX_ZONES], 1):
        level = "CRITICAL" if intensity >= 20 else "HIGH" if intensity >= 6 else "ELEVATED"
        features.append({
            "type": "Feature",
            "id": f"HZ-{rank}",
            "geometry": {"type": "Point", "coordinates": (round(cx, 1), round(cy, 1))},
            "properties": {
                "kind": "HOT_ZONE",
                "rank": rank,
                "level": level,
                "intensity": round(intensity, 3),
                "mgrs": mgrs.to_grid_formatted(cx, cy, digits),
                "grid": mgrs.to_grid(cx, cy, digits),
                "factions_engaged": per_faction,
                "contested": len(per_faction) >= 2,
                "casualty_reports": sum(m.n_casualty for m in members),
                "freshest_report_min": round(min(m.freshest_s for m in members) / 60.0, 1),
            },
        })
    return features


def _sector_features(sectors: list[_Live], digits: int) -> list[dict[str, Any]]:
    return [
        {
            "type": "Feature",
            "id": f"SEC-{mgrs.to_grid(s.x, s.y, 6)}",
            "geometry": {"type": "Point", "coordinates": (round(s.x, 1), round(s.y, 1))},
            "properties": {
                "kind": "SECTOR",
                "faction": s.faction,
                "held_min": round(s.age_s / 60.0, 1),
                "mgrs": mgrs.to_grid_formatted(s.x, s.y, digits),
            },
        }
        for s in sectors
    ]


# ----------------------------- public API ----------------------------------
def compute_state(
    events: Sequence[EventRow], world_size: float, now: float, grid_digits: int = 8
) -> dict[str, Any]:
    """Events in, intelligence picture out (plain GeoJSON-shaped dicts)."""
    world_box = box(0.0, 0.0, world_size, world_size)
    sectors = _resolve_sectors(events, now)
    combat = [p for p in _decay(events, now) if p.type != "SECTOR_CAPTURE"]
    live = combat + sectors

    aos = _build_aos(live, world_box, grid_digits)
    anchors = _build_anchors(sectors, aos)
    flot, used_anchors = _build_flot(anchors, world_size, world_box, grid_digits)
    hot = _build_hot_zones(combat, grid_digits)

    def fc(features: list[dict[str, Any]]) -> dict[str, Any]:
        return {"type": "FeatureCollection", "features": features}

    return {
        "suspected_aos": fc(aos),
        "flot_vectors": fc(flot),
        "hot_zones": fc(hot),
        "sectors": fc(_sector_features(sectors, grid_digits)),
        "stats": {
            "reports_on_file": len(events),
            "reports_still_credible": len(live),
            "control_anchors": len(used_anchors),
            "suspected_aos": len(aos),
            "flot_segments": len(flot),
            "encirclements": sum(1 for f in flot if f["properties"]["encirclement"]),
            "hot_zones": len(hot),
            "sectors_held": {
                f: sum(1 for s in sectors if s.faction == f)
                for f in FACTIONS if any(s.faction == f for s in sectors)
            },
        },
    }


def assess_point(state: dict[str, Any], x: float, y: float, box_m: float) -> dict[str, Any]:
    """What do we know about one grid square? Used by /grid and the bot."""
    cell = box(x - box_m / 2, y - box_m / 2, x + box_m / 2, y + box_m / 2)
    centre = Point(x, y)

    inside = []
    for f in state["suspected_aos"]["features"]:
        if shape(f["geometry"]).intersects(cell):
            p = f["properties"]
            inside.append({
                "id": f["id"], "faction": p["faction"],
                "confidence_label": p["confidence_label"], "confidence": p["confidence"],
                "freshest_report_min": p["freshest_report_min"],
            })

    flot_d = None
    for f in state["flot_vectors"]["features"]:
        d = shape(f["geometry"]).distance(centre)
        flot_d = d if flot_d is None else min(flot_d, d)

    nearest_hz = None
    for f in state["hot_zones"]["features"]:
        d = shape(f["geometry"]).distance(centre)
        if nearest_hz is None or d < nearest_hz["distance_m"]:
            p = f["properties"]
            nearest_hz = {"id": f["id"], "mgrs": p["mgrs"], "level": p["level"],
                          "distance_m": round(d, 1)}

    if inside:
        worst = max(inside, key=lambda a: a["confidence"])
        text = (f"{worst['confidence_label']} {worst['faction']} activity "
                f"(last report {worst['freshest_report_min']:.0f} min ago).")
    elif flot_d is not None and flot_d < 500:
        text = f"No reported contact, but the FLOT is only {flot_d:.0f} m away."
    else:
        text = "No credible reporting for this grid."

    return {
        "inside_aos": inside,
        "nearest_flot_m": None if flot_d is None else round(flot_d, 1),
        "nearest_hot_zone": nearest_hz,
        "assessment": text,
    }
