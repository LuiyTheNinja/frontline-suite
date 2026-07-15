# game-plugins/mock_server.py
import urllib.request
import json
import time
import random

BACKEND_URL = "http://127.0.0.1:8000/api"

def send_post(endpoint, payload):
    req = urllib.request.Request(
        f"{BACKEND_URL}{endpoint}",
        data=json.dumps(payload).encode('utf-8'),
        headers={'Content-Type': 'application/json'}
    )
    try:
        with urllib.request.urlopen(req) as response:
            return json.loads(response.read().decode('utf-8'))
    except Exception as e:
        print(f"Failed to transmit data to game suite: {e}")

if __name__ == "__main__":
    print("🚀 Game Server Plugin Simulator started...")
    print("Injecting sample combat events to your Frontline Suite backend...")
    
    sectors = ["Sector_Alpha", "Sector_Bravo", "Sector_Charlie"]
    sides = ["BLUFOR", "OPFOR", "NEUTRAL"]
    
    while True:
        # Simulate a sector capture event
        sec = random.choice(sectors)
        side = random.choice(sides)
        print(f"Game: Sector {sec} has been secured by {side}")
        send_post("/sector", {"sector_id": sec, "controlled_by": side})
        
        # Simulate a dynamic fire engagement
        x_coord = random.uniform(2000, 8000)
        y_coord = random.uniform(3000, 7000)
        print(f"Game: High-intensity engagement logged at coordinate [{int(x_coord)}, {int(y_coord)}]")
        send_post("/contact", {"x": x_coord, "y": y_coord, "side": "BLUFOR", "intensity": random.randint(3, 8)})
        
        time.sleep(5) # Wait 5 seconds between ticks