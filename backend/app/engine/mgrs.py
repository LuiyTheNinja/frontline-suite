"""World [x, y] metres  <->  MGRS-style numeric grid references.

Game terrains are not on planet Earth, so there is no real grid-zone or
100 km square letter pair. What milsim players actually read off the map is
the numeric part, and that works exactly like real MGRS:

    digits   example      each half is ...        box size
    6        048 061      hundreds of metres      100 m
    8        0482 0619    tens of metres           10 m
    10       04820 06190  metres                    1 m

Easting (x) always comes first, then northing (y): "read right, then up".
Origin is the south-west corner of the terrain.
"""
from __future__ import annotations

import re

_SQUARE_M = 100_000  # a real MGRS square is 100 km; numbers wrap after that
_ALLOWED_DIGITS = (2, 4, 6, 8, 10)


def precision_m(digits: int) -> float:
    """Side length, in metres, of the box a grid of ``digits`` digits names."""
    if digits not in _ALLOWED_DIGITS:
        raise ValueError(f"grid must have one of {_ALLOWED_DIGITS} digits")
    return float(10 ** (5 - digits // 2))


def digits_for(grid_format: str) -> int:
    """'MGRS_8' -> 8."""
    try:
        digits = int(grid_format.rsplit("_", 1)[1])
    except (IndexError, ValueError):
        return 8
    return digits if digits in _ALLOWED_DIGITS else 8


def to_grid(x: float, y: float, digits: int = 8) -> str:
    """World metres -> compact grid string, e.g. (4820.5, 6190.2) -> '04820619'."""
    half = digits // 2
    box = precision_m(digits)
    e = int((max(x, 0.0) % _SQUARE_M) // box)
    n = int((max(y, 0.0) % _SQUARE_M) // box)
    return f"{e:0{half}d}{n:0{half}d}"


def format_grid(grid: str) -> str:
    """'04820619' -> '0482 0619' (how it is spoken over the radio)."""
    half = len(grid) // 2
    return f"{grid[:half]} {grid[half:]}"


def to_grid_formatted(x: float, y: float, digits: int = 8) -> str:
    return format_grid(to_grid(x, y, digits))


def parse_grid(text: str) -> tuple[float, float, float]:
    """Grid string -> (x_center, y_center, precision_m).

    Accepts '04820619', '0482 0619', '0482-0619', '048061' and so on. The
    returned point is the *centre* of the named box.
    """
    cleaned = re.sub(r"[\s\-_/.,]", "", text or "")
    if not cleaned.isdigit():
        raise ValueError("grid reference must contain digits only")
    if len(cleaned) not in _ALLOWED_DIGITS:
        raise ValueError("grid reference must have 2, 4, 6, 8 or 10 digits")
    half = len(cleaned) // 2
    box = precision_m(len(cleaned))
    x = int(cleaned[:half]) * box + box / 2.0
    y = int(cleaned[half:]) * box + box / 2.0
    return x, y, box
