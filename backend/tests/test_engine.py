"""Fast, offline checks of the spatial maths.  Run:  pytest -q"""
import math
import time

from app.engine import mgrs
from app.engine.flot import EventRow, HALF_LIFE_S, compute_state, decayed_weight

NOW = 1_800_000_000.0
WORLD = 12_800.0


def ev(kind, faction, x, y, age_min=0.0, weight=1.0):
    return EventRow(NOW - age_min * 60, kind, faction, x, y, weight)


def test_half_life_halves():
    for kind, half_life in HALF_LIFE_S.items():
        assert math.isclose(decayed_weight(1.0, half_life, kind), 0.5)
        assert math.isclose(decayed_weight(1.0, 2 * half_life, kind), 0.25)


def test_mgrs_round_trip():
    assert mgrs.to_grid(4820.5, 6190.2, 8) == "04820619"
    assert mgrs.format_grid("04820619") == "0482 0619"
    x, y, box = mgrs.parse_grid("0482 0619")
    assert (x, y, box) == (4825.0, 6195.0, 10.0)
    assert mgrs.to_grid(x, y, 8) == "04820619"
    assert mgrs.to_grid(4820.5, 6190.2, 6) == "048061"


def test_two_sectors_give_one_straight_line():
    state = compute_state(
        [ev("SECTOR_CAPTURE", "BLUFOR", 3000, 6400), ev("SECTOR_CAPTURE", "OPFOR", 9000, 6400)],
        WORLD, NOW,
    )
    flot = state["flot_vectors"]["features"]
    assert len(flot) == 1
    coords = flot[0]["geometry"]["coordinates"]
    assert len(coords) == 2                               # perfectly straight
    assert all(abs(x - 6000) < 1 for x, _ in coords)      # halfway between the two
    assert not flot[0]["properties"]["encirclement"]


def test_surrounded_sector_becomes_a_pocket():
    ring = [(4000, 4000), (4000, 8000), (8000, 8000), (8000, 4000), (6000, 3000), (6000, 9000)]
    events = [ev("SECTOR_CAPTURE", "BLUFOR", x, y) for x, y in ring]
    events.append(ev("SECTOR_CAPTURE", "OPFOR", 6000, 6000))
    flot = compute_state(events, WORLD, NOW)["flot_vectors"]["features"]
    pockets = [f for f in flot if f["properties"]["encirclement"]]
    assert len(pockets) == 1
    assert pockets[0]["properties"]["enclosed_faction"] == "OPFOR"
    first, last = pockets[0]["geometry"]["coordinates"][0], pockets[0]["geometry"]["coordinates"][-1]
    assert first == last                                  # a closed ring


def test_stray_shots_do_not_move_the_front():
    base = [ev("SECTOR_CAPTURE", "BLUFOR", 3000, 6400), ev("SECTOR_CAPTURE", "OPFOR", 9000, 6400)]
    raid = [ev("CONTACT_FIRE", "BLUFOR", 11000 + i * 25, 9000, age_min=1, weight=0.6) for i in range(4)]
    before = compute_state(base, WORLD, NOW)["flot_vectors"]["features"]
    after = compute_state(base + raid, WORLD, NOW)["flot_vectors"]["features"]
    assert [f["geometry"] for f in before] == [f["geometry"] for f in after]


def test_ao_fades_with_time():
    shots = lambda age: [ev("CONTACT_FIRE", "OPFOR", 5000 + i * 25, 5000, age, 0.6) for i in range(6)]
    fresh = compute_state(shots(0), WORLD, NOW)["suspected_aos"]["features"]
    older = compute_state(shots(20), WORLD, NOW)["suspected_aos"]["features"]
    gone = compute_state(shots(60), WORLD, NOW)["suspected_aos"]["features"]
    assert len(fresh) == 1 and len(older) == 1 and gone == []
    assert older[0]["properties"]["radius_m"] < fresh[0]["properties"]["radius_m"]
    assert older[0]["properties"]["confidence"] < fresh[0]["properties"]["confidence"]


def test_latest_capture_owns_the_sector():
    events = [
        ev("SECTOR_CAPTURE", "OPFOR", 7400, 5800, age_min=60),
        ev("SECTOR_CAPTURE", "BLUFOR", 7400, 5800, age_min=5),
    ]
    sectors = compute_state(events, WORLD, NOW)["sectors"]["features"]
    assert [s["properties"]["faction"] for s in sectors] == ["BLUFOR"]


def test_output_never_contains_raw_report_positions():
    events = [ev("CONTACT_FIRE", "OPFOR", 5025, 5075, 0, 0.6), ev("CASUALTY", "OPFOR", 5150, 5025, 0, 0.9)]
    state = compute_state(events, WORLD, NOW)
    flat = str(state)
    assert "5025.0, 5075.0" not in flat and "5150.0, 5025.0" not in flat


def test_same_input_same_output_and_fast():
    events = [ev("CONTACT_FIRE", "BLUFOR" if i % 2 else "OPFOR", 3000 + (i * 37) % 7000,
                 3000 + (i * 91) % 7000, i % 30, 0.6) for i in range(2000)]
    started = time.perf_counter()
    a = compute_state(events, WORLD, NOW)
    elapsed = time.perf_counter() - started
    assert a == compute_state(events, WORLD, NOW)
    assert elapsed < 2.0
