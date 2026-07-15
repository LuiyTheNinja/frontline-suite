from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
import numpy as np
from typing import List, Dict, Optional

app = FastAPI(title="Frontline Suite API", version="0.1.0-MVP")

# Enable CORS so your local HTML frontend can talk to the API
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# --- IN-MEMORY DATABASE (State) ---
# Simple coordinate system: 0 to 10,000 meters (typical Arma map size)
game_state = {
    "sectors": {
        "Sector_Alpha": {"x": 2000, "y": 5000, "controlled_by": "BLUFOR"},
        "Sector_Bravo": {"x": 5000, "y": 5000, "controlled_by": "NEUTRAL"},
        "Sector_Charlie": {"x": 8000, "y": 5000, "controlled_by": "OPFOR"},
    },
    "contacts": []  # List of dicts: {"x", "y", "side", "intensity", "timestamp"}
}

# --- DATA MODELS ---
class SectorUpdate(BaseModel):
    sector_id: str
    controlled_by: str  # "BLUFOR", "OPFOR", "NEUTRAL"

class ContactReport(BaseModel):
    x: float
    y: float
    side: str  # Side that reported the enemy (e.g. "BLUFOR" reports seeing "OPFOR")
    intensity: int  # 1 to 10 (based on casualties/firefight duration)

# --- API ROUTES ---

@app.get("/api/state")
def get_state():
    """Returns raw sectors and contacts (fuzzed) for rendering."""
    # We fuzz contacts slightly so exact coordinates are never leaked to players
    fuzzed_contacts = []
    for c in game_state["contacts"]:
        # Add a random offset between -250m and +250m to prevent exact pinpointing
        offset_x = np.random.uniform(-250, 250)
        offset_y = np.random.uniform(-250, 250)
        fuzzed_contacts.append({
            "x": max(0, c["x"] + offset_x),
            "y": max(0, c["y"] + offset_y),
            "intensity": c["intensity"]
        })
    
    return {
        "sectors": game_state["sectors"],
        "suspected_contacts": fuzzed_contacts,
        "frontline": calculate_flot()
    }

@app.post("/api/sector")
def update_sector(data: SectorUpdate):
    """Called by game server when a sector changes hands."""
    if data.sector_id in game_state["sectors"]:
        game_state["sectors"][data.sector_id]["controlled_by"] = data.controlled_by
        return {"status": "success", "message": f"{data.sector_id} updated to {data.controlled_by}"}
    return {"status": "error", "message": "Sector not found"}

@app.post("/api/contact")
def report_contact(data: ContactReport):
    """Called by game server when AI or players spot enemies or die."""
    # Keep only the last 20 reports to avoid cluttering the MVP map
    if len(game_state["contacts"]) >= 20:
        game_state["contacts"].pop(0)
    
    game_state["contacts"].append(data.model_dump())
    return {"status": "success", "message": "Contact reported successfully"}

# --- TACTICAL ENGINE MATH ---
def calculate_flot() -> List[Dict[str, float]]:
    """
    Computes a straight-line FLOT (Forward Line of Own Troops)
    bisecting BLUFOR and OPFOR space, skewed by active combat contacts.
    """
    blufor_points = []
    opfor_points = []

    # Gather sector coordinates
    for sector in game_state["sectors"].values():
        if sector["controlled_by"] == "BLUFOR":
            blufor_points.append([sector["x"], sector["y"]])
        elif sector["controlled_by"] == "OPFOR":
            opfor_points.append([sector["x"], sector["y"]])

    # If a side has no sectors, fallback to map edges (0, 10000)
    if not blufor_points:
        blufor_points = [[1000, 5000]]
    if not opfor_points:
        opfor_points = [[9000, 5000]]

    # Compute geometric averages (center of mass)
    blu_center = np.mean(blufor_points, axis=0)
    opf_center = np.mean(opfor_points, axis=0)

    # Base dividing line midpoint
    midpoint = (blu_center + opf_center) / 2

    # Shift midpoint slightly if there is intense combat (bending the line dynamically)
    if game_state["contacts"]:
        avg_contact_x = np.mean([c["x"] for c in game_state["contacts"]])
        avg_contact_y = np.mean([c["y"] for c in game_state["contacts"]])
        # Pull the frontline midpoint 15% closer to the average contact hot zone
        midpoint[0] = (midpoint[0] * 0.85) + (avg_contact_x * 0.15)
        midpoint[1] = (midpoint[1] * 0.85) + (avg_contact_y * 0.15)

    # Find perpendicular vector to draw straight across the theater of operations
    dx = opf_center[0] - blu_center[0]
    dy = opf_center[1] - blu_center[1]
    
    # Avoid division by zero
    if dx == 0 and dy == 0:
        dx, dy = 1, 0

    # Perpendicular vector [-dy, dx]
    perp_dx, perp_dy = -dy, dx
    length = np.hypot(perp_dx, perp_dy)
    
    # Normalize and scale to cross a 10,000m map
    scale_factor = 10000
    perp_dx = (perp_dx / length) * scale_factor
    perp_dy = (perp_dy / length) * scale_factor

    # Two points defining our straight frontline segment
    p1 = {"x": float(midpoint[0] - perp_dx), "y": float(midpoint[1] - perp_dy)}
    p2 = {"x": float(midpoint[0] + perp_dx), "y": float(midpoint[1] + perp_dy)}

    return [p1, p2]

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="127.0.0.1", port=8000, reload=True)