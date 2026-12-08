"""Headless NATO-style tactical map painter (Matplotlib + Pillow).

Speed trick: the slow part (shading hills, tracing contour lines) depends
only on the terrain, which never changes during a mission. So we split the
picture into two layers:

    STATIC   terrain + contours + 1 km grid + frame + legend
             painted once per mission with Matplotlib, then kept in memory
    DYNAMIC  suspected AOs, FLOT, hot zones, sectors, DTG clock
             painted on a copy of the static layer with Pillow, per request

The static layer is stored at double size. Drawing the dynamic shapes on it
and then shrinking by two gives smooth (anti-aliased) edges for free.
"""
from __future__ import annotations

import io
import math
import os
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from functools import lru_cache
from typing import Any, Optional, Sequence

import matplotlib

matplotlib.use("Agg")  # never try to open a window: we are a server

import numpy as np
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.colors import LightSource, LinearSegmentedColormap, Normalize
from matplotlib.figure import Figure
from PIL import Image, ImageDraw, ImageFont
from scipy import ndimage
from shapely.geometry import LineString

CANVAS = 1200                 # final PNG is CANVAS x CANVAS
MAP_PX = 1040                 # side of the square map window
MAP_X0 = 80
MAP_Y0 = 98
SS = 2                        # supersampling factor for the map window
HEADER_H = 72

FACTION_RGB = {
    "BLUFOR": (31, 111, 214),
    "OPFOR": (214, 42, 42),
    "INDEP": (46, 155, 71),
}
INK = (17, 21, 15)
PAPER = (236, 232, 219)
NODATA = (200, 203, 192)
HOT = (255, 176, 0)

_LAND = LinearSegmentedColormap.from_list(
    "fls_land", ["#b7cf97", "#d2dca6", "#e8dca5", "#dcc18d", "#c7a277", "#b38f70"]
)
_SEA = LinearSegmentedColormap.from_list("fls_sea", ["#5b8db8", "#8fb9d8", "#b3d3e8"])

_FONT_DIR = os.path.join(matplotlib.get_data_path(), "fonts", "ttf")


@lru_cache(maxsize=64)
def _font(name: str, size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(os.path.join(_FONT_DIR, name), size)


def _sans(size: int) -> ImageFont.FreeTypeFont:
    return _font("DejaVuSans.ttf", size)


def _bold(size: int) -> ImageFont.FreeTypeFont:
    return _font("DejaVuSans-Bold.ttf", size)


def _mono(size: int) -> ImageFont.FreeTypeFont:
    return _font("DejaVuSansMono-Bold.ttf", size)


def dtg(moment: datetime) -> str:
    """Military Date-Time Group, e.g. 042200ZDEC26 (day, hour, minute, Zulu)."""
    m = moment.astimezone(timezone.utc)
    return f"{m:%d%H%M}Z{m:%b}".upper() + f"{m:%y}"


def _contour_interval(relief_m: float) -> float:
    for step in (2, 5, 10, 20, 25, 50, 100, 200, 500):
        if relief_m / step <= 22:
            return float(step)
    return 1000.0


# --------------------------------------------------------------------------
# Static layer: terrain
# --------------------------------------------------------------------------
def render_terrain(
    heights: np.ndarray, resolution_m: float, world_size: float, px: int
) -> tuple[Image.Image, float]:
    """Elevation grid -> shaded, contoured square image. Returns (image, contour_interval)."""
    h = np.asarray(heights, dtype=np.float64)
    valid = np.isfinite(h)
    dpi = 200
    fig = Figure(figsize=(px / dpi, px / dpi), dpi=dpi)
    canvas = FigureCanvasAgg(fig)
    fig.patch.set_facecolor(tuple(c / 255 for c in NODATA))
    ax = fig.add_axes([0, 0, 1, 1])
    ax.set_axis_off()
    ax.set_xlim(0, world_size)
    ax.set_ylim(0, world_size)

    interval = 0.0
    if valid.any():
        rows, cols = h.shape
        fill = float(np.nanmin(h))
        z = np.where(valid, h, fill)
        factor = max(1, min(8, round(520 / max(rows, cols))))
        if factor > 1 and min(rows, cols) >= 2:
            order = 3 if min(rows, cols) >= 4 else 1
            z = ndimage.zoom(z, factor, order=order, mode="nearest")
            mask = ndimage.zoom(valid.astype(float), factor, order=0, mode="nearest") > 0.5
        else:
            mask = valid
        zr, zc = z.shape
        x_max = (cols - 1) * resolution_m if cols > 1 else resolution_m
        y_max = (rows - 1) * resolution_m if rows > 1 else resolution_m
        dx = x_max / max(zc - 1, 1)
        dy = y_max / max(zr - 1, 1)

        top = max(float(z.max()), 30.0)
        low = min(float(z.min()), -1.0)
        land = _LAND(Normalize(0.0, top)(np.clip(z, 0.0, None)))[..., :3]
        sea = _SEA(Normalize(low, 0.0)(np.clip(z, None, 0.0)))[..., :3]
        rgb = np.where((z < 0)[..., None], sea, land)

        relief = top - max(float(z.min()), 0.0)
        # Flat maps get their bumps exaggerated so the shading still reads.
        exaggeration = float(np.clip(1400.0 / max(relief, 1.0), 2.0, 14.0))
        shade_z = np.where(z < 0, z * 0.15, z)          # keep the sea floor calm
        shaded = LightSource(azdeg=315, altdeg=45).shade_rgb(
            rgb, shade_z, vert_exag=exaggeration, dx=dx, dy=dy, blend_mode="overlay",
            fraction=0.9,
        )
        shaded = np.clip(shaded, 0, 1)
        shaded[~mask] = np.array(NODATA) / 255.0
        ax.imshow(
            shaded, extent=(0, x_max, 0, y_max), origin="lower",
            interpolation="bilinear", aspect="auto", zorder=1,
        )

        if zr >= 2 and zc >= 2 and relief > 1.0:
            interval = _contour_interval(relief)
            xs = np.linspace(0, x_max, zc)
            ys = np.linspace(0, y_max, zr)
            zc_masked = np.ma.array(z, mask=~mask)
            first = math.ceil(max(float(z.min()), 0.0) / interval) * interval
            levels = np.arange(max(first, interval), float(z.max()), interval)
            if len(levels):
                index = [lv for lv in levels if round(lv / interval) % 5 == 0]
                minor = [lv for lv in levels if round(lv / interval) % 5 != 0]
                if minor:
                    ax.contour(xs, ys, zc_masked, levels=minor, colors="#8a5a2b",
                               linewidths=0.35, alpha=0.55, zorder=2)
                if index:
                    ax.contour(xs, ys, zc_masked, levels=index, colors="#6e431b",
                               linewidths=0.8, alpha=0.75, zorder=3)
            if float(z.min()) < 0.0 < float(z.max()):
                ax.contour(xs, ys, zc_masked, levels=[0.0], colors="#2b5c88",
                           linewidths=0.9, alpha=0.9, zorder=4)

    canvas.draw()
    rgba = np.asarray(canvas.buffer_rgba())
    return Image.fromarray(rgba[..., :3].copy(), "RGB"), interval


def _grid_steps(world_size: float, px: int) -> tuple[int, int]:
    """(line every N km, label every N km) so the grid never turns to mush."""
    px_per_km = px / (world_size / 1000.0)
    line_step = next((s for s in (1, 5, 10) if px_per_km * s >= 8), 10)
    label_step = next(
        (s for s in (1, 2, 5, 10, 20, 50) if s % line_step == 0 and px_per_km * s >= 26), 50
    )
    return line_step, label_step


def _draw_grid(img: Image.Image, world_size: float) -> None:
    """1 km MGRS grid lines, baked into the supersampled terrain."""
    draw = ImageDraw.Draw(img, "RGBA")
    size = img.width
    line_step, _ = _grid_steps(world_size, size // SS)
    km = 0
    while km * 1000.0 <= world_size + 0.5:
        if km % line_step == 0:
            p = km * 1000.0 / world_size * size
            major = km % (line_step * 5) == 0
            fill = (20, 28, 20, 150 if major else 80)
            width = SS + 1 if major else SS
            draw.line([(p, 0), (p, size)], fill=fill, width=width)
            draw.line([(0, size - p), (size, size - p)], fill=fill, width=width)
        km += 1


# --------------------------------------------------------------------------
# Static layer: frame (header, labels, legend)
# --------------------------------------------------------------------------
def _legend_swatch(draw: ImageDraw.ImageDraw, x: int, y: int, rgb, label: str) -> int:
    draw.rectangle([x, y, x + 22, y + 14], fill=rgb + (120,), outline=rgb + (255,), width=2)
    draw.text((x + 30, y - 2), label, font=_sans(13), fill=INK)
    return x + 30 + int(draw.textlength(label, font=_sans(13))) + 22


def build_frame(
    theater: str, server_id: str, world_size: float, grid_format: str, interval: float
) -> Image.Image:
    img = Image.new("RGB", (CANVAS, CANVAS), PAPER)
    draw = ImageDraw.Draw(img, "RGBA")

    # header bar
    draw.rectangle([0, 0, CANVAS, HEADER_H], fill=INK)
    draw.rectangle([0, HEADER_H, CANVAS, HEADER_H + 4], fill=(122, 138, 74))
    draw.text((24, 10), "FRONTLINE SUITE", font=_bold(27), fill=(236, 232, 219))
    sub = f"S-2 INTELLIGENCE SUMMARY  //  {theater.upper()}  //  {server_id}"
    draw.text((26, 45), sub, font=_sans(14), fill=(170, 180, 150))

    # grid labels
    _, label_step = _grid_steps(world_size, MAP_PX)
    km = 0
    f = _mono(12)
    while km * 1000.0 <= world_size + 0.5:
        if km % label_step == 0:
            p = km * 1000.0 / world_size * MAP_PX
            text = f"{km % 100:02d}"
            tw = draw.textlength(text, font=f)
            draw.text((MAP_X0 + p - tw / 2, MAP_Y0 - 17), text, font=f, fill=INK)
            draw.text((MAP_X0 - 8 - tw, MAP_Y0 + MAP_PX - p - 7), text, font=f, fill=INK)
            draw.text((MAP_X0 + MAP_PX + 8, MAP_Y0 + MAP_PX - p - 7), text, font=f, fill=INK)
        km += 1

    # map window border
    draw.rectangle(
        [MAP_X0 - 2, MAP_Y0 - 2, MAP_X0 + MAP_PX + 1, MAP_Y0 + MAP_PX + 1], outline=INK, width=2
    )

    # legend
    y = MAP_Y0 + MAP_PX + 16
    x = MAP_X0
    for faction in ("BLUFOR", "OPFOR", "INDEP"):
        x = _legend_swatch(draw, x, y, FACTION_RGB[faction], f"{faction} suspected AO")
    draw.line([(x, y + 7), (x + 34, y + 7)], fill=(255, 255, 255), width=7)
    draw.line([(x, y + 7), (x + 34, y + 7)], fill=INK, width=4)
    draw.text((x + 42, y - 2), "FLOT", font=_sans(13), fill=INK)
    x += 42 + int(draw.textlength("FLOT", font=_sans(13))) + 22
    draw.ellipse([x, y - 2, x + 18, y + 16], outline=HOT, width=3)
    draw.ellipse([x + 6, y + 4, x + 12, y + 10], fill=(214, 42, 42))
    draw.text((x + 26, y - 2), "Hot zone", font=_sans(13), fill=INK)

    # footnote + scale bar
    px_per_km = MAP_PX / (world_size / 1000.0)
    bar_km = 1.0
    for cand in (0.5, 1, 2, 5, 10, 20):
        if 70 <= px_per_km * cand <= 190:
            bar_km = cand
            break
    bar_px = int(px_per_km * bar_km)
    bx1 = MAP_X0 + MAP_PX
    bx0 = bx1 - bar_px
    draw.line([(bx0, y + 12), (bx1, y + 12)], fill=INK, width=3)
    draw.line([(bx0, y + 6), (bx0, y + 14)], fill=INK, width=2)
    draw.line([(bx1 - 1, y + 6), (bx1 - 1, y + 14)], fill=INK, width=2)
    label = f"{bar_km:g} km"
    draw.text((bx0 + bar_px / 2 - draw.textlength(label, font=_sans(12)) / 2, y - 8),
              label, font=_sans(12), fill=INK)

    digits = grid_format.rsplit("_", 1)[-1]
    note = (
        f"Grid lines 1 km  ·  {digits}-digit MGRS  ·  "
        + (f"contour interval {interval:g} m  ·  " if interval else "")
        + "reports quantized to 25 m  ·  no live unit positions shown  ·  SIMULATION DATA"
    )
    draw.text((MAP_X0, y + 24), note, font=_sans(11), fill=(88, 92, 78))
    return img


@dataclass
class StaticLayers:
    revision: int
    terrain_plain: Image.Image    # supersampled, no grid (for the web basemap)
    terrain_grid: Image.Image     # supersampled, with 1 km grid (for map.png)
    frame: Image.Image
    contour_interval: float
    web_png: Optional[bytes] = None


# --------------------------------------------------------------------------
# Dynamic layer
# --------------------------------------------------------------------------
def _dashed(draw: ImageDraw.ImageDraw, pts: Sequence[tuple[float, float]], fill, width: int,
            dash: float, gap: float) -> None:
    carry, on = 0.0, True
    for (x0, y0), (x1, y1) in zip(pts[:-1], pts[1:]):
        seg = math.hypot(x1 - x0, y1 - y0)
        if seg <= 0:
            continue
        ux, uy = (x1 - x0) / seg, (y1 - y0) / seg
        pos = 0.0
        while pos < seg:
            span = (dash if on else gap) - carry
            step = min(span, seg - pos)
            if on:
                draw.line([(x0 + ux * pos, y0 + uy * pos),
                           (x0 + ux * (pos + step), y0 + uy * (pos + step))],
                          fill=fill, width=width)
            pos += step
            if step >= span - 1e-9:
                on, carry = not on, 0.0
            else:
                carry += step


def _label(draw: ImageDraw.ImageDraw, xy: tuple[float, float], text: str, font, fill,
           anchor: str = "mm") -> None:
    draw.text(xy, text, font=font, fill=fill, anchor=anchor,
              stroke_width=3, stroke_fill=(255, 255, 255, 235))


def compose(static: StaticLayers, state: dict[str, Any], world_size: float,
            moment: datetime) -> Image.Image:
    size = MAP_PX * SS
    k = size / world_size

    def to_px(pt: Sequence[float]) -> tuple[float, float]:
        return (pt[0] * k, size - pt[1] * k)

    layer = static.terrain_grid.copy()
    draw = ImageDraw.Draw(layer, "RGBA")

    # --- suspected AOs (faintest first so confident ones sit on top)
    aos = sorted(state["suspected_aos"]["features"], key=lambda f: f["properties"]["confidence"])
    for f in aos:
        p = f["properties"]
        rgb = FACTION_RGB.get(p["faction"], (90, 90, 90))
        ring = [to_px(c) for c in f["geometry"]["coordinates"][0]]
        conf = float(p["confidence"])
        draw.polygon(ring, fill=rgb + (int(34 + 92 * conf),))
        edge = rgb + (int(150 + 105 * conf),)
        if p["confidence_label"] == "CONFIRMED":
            draw.line(ring, fill=edge, width=3 * SS, joint="curve")
        else:
            _dashed(draw, ring, edge, 2 * SS, 9 * SS, 6 * SS)

    # --- FLOT: white casing, black core, faction-coloured stripe on each side
    stripe_m = 5.5 * SS / k
    for f in state["flot_vectors"]["features"]:
        coords = f["geometry"]["coordinates"]
        p = f["properties"]
        pts = [to_px(c) for c in coords]
        line = LineString(coords)
        for side, faction in ((1, p.get("left_faction")), (-1, p.get("right_faction"))):
            rgb = FACTION_RGB.get(faction or "")
            if rgb is None:
                continue
            off = line.offset_curve(side * stripe_m, join_style=2)
            parts = [off] if off.geom_type == "LineString" else list(getattr(off, "geoms", []))
            for part in parts:
                if not part.is_empty and len(part.coords) >= 2:
                    draw.line([to_px(c) for c in part.coords], fill=rgb + (235,),
                              width=4 * SS, joint="curve")
        draw.line(pts, fill=(255, 255, 255, 255), width=5 * SS, joint="curve")
        draw.line(pts, fill=INK + (255,), width=3 * SS, joint="curve")
        for x, y in (pts[0], pts[-1]) if not p["encirclement"] else ():
            r = 3 * SS
            draw.ellipse([x - r, y - r, x + r, y + r], fill=INK + (255,))

    # --- sectors
    for f in state["sectors"]["features"]:
        x, y = to_px(f["geometry"]["coordinates"])
        rgb = FACTION_RGB.get(f["properties"]["faction"], (90, 90, 90))
        r = 6 * SS
        draw.rectangle([x - r - SS, y - r - SS, x + r + SS, y + r + SS], fill=INK + (255,))
        draw.rectangle([x - r, y - r, x + r, y + r], fill=rgb + (255,),
                       outline=(255, 255, 255, 255), width=SS)

    # --- hot zones
    for f in state["hot_zones"]["features"]:
        x, y = to_px(f["geometry"]["coordinates"])
        level = f["properties"]["level"]
        r = (20 if level == "CRITICAL" else 16 if level == "HIGH" else 13) * SS
        draw.ellipse([x - r, y - r, x + r, y + r], fill=HOT + (46,), outline=INK + (255,),
                     width=3 * SS)
        draw.ellipse([x - r + SS, y - r + SS, x + r - SS, y + r - SS], outline=HOT + (255,),
                     width=2 * SS)
        c = 4 * SS
        draw.ellipse([x - c, y - c, x + c, y + c], fill=(214, 42, 42, 255),
                     outline=(255, 255, 255, 255), width=SS)

    window = layer.reduce(SS)
    out = static.frame.copy()
    out.paste(window, (MAP_X0, MAP_Y0))
    draw = ImageDraw.Draw(out, "RGBA")
    k1 = MAP_PX / world_size

    def to_canvas(pt: Sequence[float]) -> tuple[float, float]:
        return (MAP_X0 + pt[0] * k1, MAP_Y0 + MAP_PX - pt[1] * k1)

    def clamp(x: float, y: float, margin: int = 60) -> tuple[float, float]:
        return (min(max(x, MAP_X0 + margin), MAP_X0 + MAP_PX - margin),
                min(max(y, MAP_Y0 + 14), MAP_Y0 + MAP_PX - 14))

    # --- labels (drawn at final size so text stays crisp)
    placed: list[tuple[float, float, float, float]] = []

    def place(x: float, y: float, w: float, h: float) -> tuple[float, float]:
        """Nudge a label down until it stops sitting on an earlier one."""
        x, y = clamp(x, y, margin=int(w / 2) + 6)
        for _ in range(6):
            box_ = (x - w / 2, y - h / 2, x + w / 2, y + h / 2)
            if not any(box_[0] < b[2] and box_[2] > b[0] and box_[1] < b[3] and box_[3] > b[1]
                       for b in placed):
                break
            y += h + 2
        placed.append((x - w / 2, y - h / 2, x + w / 2, y + h / 2))
        return x, y

    for f in state["hot_zones"]["features"]:
        p = f["properties"]
        text = f"{f['id']}  {p['mgrs']}"
        w = draw.textlength(text, font=_mono(11))
        x, y = to_canvas(f["geometry"]["coordinates"])
        x, y = place(x + 26 + w / 2, y, w, 14)
        _label(draw, (x, y), text, _mono(11), (120, 60, 0))
    for f in sorted(aos, key=lambda f: -f["properties"]["confidence"]):
        p = f["properties"]
        mix = p["report_mix"]
        if mix["CONTACT_FIRE"] + mix["CASUALTY"] == 0:
            continue            # a quietly held sector: its marker says enough
        rgb = tuple(int(c * 0.62) for c in FACTION_RGB.get(p["faction"], (90, 90, 90)))
        ys = [c[1] for c in f["geometry"]["coordinates"][0]]
        # BLUFOR labels hang under their AO, everyone else sits on top, so
        # two sides of the same firefight do not print over each other.
        below = p["faction"] == "BLUFOR"
        ax_, ay_ = to_canvas((p["centroid"][0], min(ys) if below else max(ys)))
        line1 = f["id"]
        line2 = f"{p['confidence_label']} · {p['freshest_report_min']:.0f} min"
        w = max(draw.textlength(line1, font=_bold(12)), draw.textlength(line2, font=_sans(10)))
        x, y = place(ax_, ay_ + (18 if below else -18), w, 28)
        _label(draw, (x, y - 7), line1, _bold(12), rgb)
        _label(draw, (x, y + 7), line2, _sans(10), rgb)
    for f in state["flot_vectors"]["features"]:
        p = f["properties"]
        if p["encirclement"]:
            ring = LineString(f["geometry"]["coordinates"])
            text = f"POCKET · {p.get('enclosed_faction', '?')} ENCIRCLED"
            w = draw.textlength(text, font=_bold(11))
            x, y = to_canvas((ring.centroid.x, ring.bounds[3]))
            x, y = place(x, y - 14, w, 14)
            _label(draw, (x, y), text, _bold(11), INK)

    # --- header clock + footer tally
    stamp = f"DTG {dtg(moment)}"
    draw.text((CANVAS - 24, 11), stamp, font=_mono(26), fill=(236, 232, 219), anchor="ra")
    s = state["stats"]
    tally = (f"AOs {s['suspected_aos']}   FLOT {s['flot_segments']}   "
             f"POCKETS {s['encirclements']}   HOT ZONES {s['hot_zones']}")
    draw.text((CANVAS - 24, 46), tally, font=_sans(13), fill=(170, 180, 150), anchor="ra")
    return out


# --------------------------------------------------------------------------
# Public painter with per-theater cache
# --------------------------------------------------------------------------
class MapPainter:
    def __init__(self) -> None:
        self._cache: dict[str, StaticLayers] = {}
        self._locks: dict[str, threading.Lock] = {}
        self._guard = threading.Lock()

    def _lock_for(self, server_id: str) -> threading.Lock:
        with self._guard:
            return self._locks.setdefault(server_id, threading.Lock())

    def static_for(self, *, server_id: str, theater: str, world_size: float, grid_format: str,
                   resolution_m: float, heights: np.ndarray, revision: int) -> StaticLayers:
        """Build (or reuse) the slow terrain layer. Safe to call from threads."""
        cached = self._cache.get(server_id)
        if cached is not None and cached.revision == revision:
            return cached
        with self._lock_for(server_id):
            cached = self._cache.get(server_id)
            if cached is not None and cached.revision == revision:
                return cached
            plain, interval = render_terrain(heights, resolution_m, world_size, MAP_PX * SS)
            gridded = plain.copy()
            _draw_grid(gridded, world_size)
            layers = StaticLayers(
                revision=revision,
                terrain_plain=plain,
                terrain_grid=gridded,
                frame=build_frame(theater, server_id, world_size, grid_format, interval),
                contour_interval=interval,
            )
            self._cache[server_id] = layers
            return layers

    def render_png(self, static: StaticLayers, state: dict[str, Any], world_size: float,
                   moment: datetime) -> bytes:
        """The fast path: dynamic overlay + PNG encode."""
        image = compose(static, state, world_size, moment)
        buf = io.BytesIO()
        image.save(buf, format="PNG", compress_level=1)
        return buf.getvalue()

    def basemap_png(self, static: StaticLayers) -> bytes:
        """Terrain only (no grid, no overlays) for the web map's image layer."""
        if static.web_png is None:
            buf = io.BytesIO()
            static.terrain_plain.save(buf, format="PNG", compress_level=6)
            static.web_png = buf.getvalue()
        return static.web_png
