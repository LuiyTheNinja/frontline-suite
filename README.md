<div align="center">

# FRONTLINE SUITE

### Doctrine-Accurate Tactical Intelligence & FLOT Engine for MilSim

[![Version](https://img.shields.io/badge/Version-0.9.1-8250df?style=for-the-badge)](CHANGELOG.md)
[![CI](https://img.shields.io/github/actions/workflow/status/LuiyTheNinja/frontline-suite/ci.yml?branch=main&style=for-the-badge&label=CI)](https://github.com/LuiyTheNinja/frontline-suite/actions/workflows/ci.yml)
[![Status](https://img.shields.io/badge/Status-Local_server_verified,_players_pending-d29922?style=for-the-badge)](#current-status)
[![Supported Titles](https://img.shields.io/badge/Engines-Arma_3_%7C_Arma_Reforger-1f2328?style=for-the-badge)](#3-connect-your-game-server)
[![Stack](https://img.shields.io/badge/Stack-Python_%7C_FastAPI_%7C_Shapely_%7C_React-0969da?style=for-the-badge)](#project-structure)

**Turning gunfire, casualties and sector captures into realistic, zero-cheat theater intelligence.**

<img src="docs/screenshots/flot-campaign-map-demo.png" alt="Tactical map rendered by Frontline Suite: terrain contours, suspected AOs, a straight-line FLOT and an encirclement pocket" width="720">

<sub>Rendered by the backend from the bundled replay simulator (a scripted 90-minute battle).</sub>

</div>

---

## Contents

- [Which version should I use?](#which-version-should-i-use)
- [Current status](#current-status)
- [Overview](#overview)
- [Core tactical philosophy](#core-tactical-philosophy)
- [How it works](#how-it-works)
- [Install it for your community](#install-it-for-your-community)
- [Configuration reference](#configuration-reference)
- [API reference](#api-reference)
- [Telemetry contract](#telemetry-contract)
- [Project structure](#project-structure)
- [Testing](#testing)
- [Project status](#project-status)
- [Contributing](#contributing)
- [License and terms of use](#license-and-terms-of-use)
- [Acknowledgements](#acknowledgements)

---

## Which version should I use?

| | Version to test | Original version |
| --- | --- | --- |
| **Branch** | [`main`](https://github.com/LuiyTheNinja/frontline-suite/tree/main) | [`release/0.9.0`](https://github.com/LuiyTheNinja/frontline-suite/tree/release/0.9.0) |
| **Version** | **0.9.1** | 0.9.0 |
| **Put it on an Arma server?** | **Yes, this is the one to test** | **No, reference only** |
| **Why** | Runs on a local Arma Reforger 1.9 server | Its Reforger addon does not compile, which stops the server's game scripts from loading |

`git clone` and GitHub's **Download ZIP** button give you `main`, so you get the right version by default.

---

## Current status

> [!IMPORTANT]
> **Testers wanted.** 0.9.1 is a pre-release. It works on a local server, and now needs testing on dedicated servers with real players.

| Stage | Result on 0.9.1 |
| --- | --- |
| Reforger addon compiles in the 1.9 Workbench | Verified |
| Local Reforger server to backend: terrain, base owners, casualties, AI gunfire | Verified |
| Events survive a backend outage | Verified |
| **Reforger dedicated server** | **Needs testers** |
| **Reforger with real players** | **Needs testers** |
| **Arma 3 plugin in the game** | **Needs testers** |

### Help test it

1. Get the `main` branch.
2. Follow the [multiplayer test plan](docs/MULTIPLAYER-TEST-PLAN.md) for Arma Reforger, or the [Arma 3 plugin guide](game-plugins/arma3-sqf/README.md). Use a test server before a busy public one.
3. Post what happened as a [test report](https://github.com/LuiyTheNinja/frontline-suite/issues/new?template=test_report.yml), including when everything worked.

Testing is open to any community the [license terms](#license-and-terms-of-use) cover. Communities with 200 or more members, and commercial ones, need to ask first. Every change is listed in the [changelog](CHANGELOG.md).

---

## Overview

**Frontline Suite** is a real-time spatial intelligence engine and tactical campaign map for military simulation communities. It works in both **PvP** and **PvE** on **Arma 3** and **Arma Reforger**, and its engine-agnostic telemetry contract is designed to extend to titles like **Squad**.

Traditional "live map" trackers act as an out-of-game radar: they expose exact player icons, invite stream-sniping and make reconnaissance pointless. Frontline Suite takes the opposite approach and models the battlefield the way a real intelligence staff (**G-2 / S-2**) would. Raw combat events, terrain elevation and sector control become:

- **Suspected Areas of Operations (AOs)** that grow with fighting and fade as reports go stale
- A doctrinal, straight-line **FLOT** (Forward Line of Own Troops)
- **Encirclement pockets**, drawn only when a force is genuinely cut off
- **Hot zones** reported as MGRS grid references

Your community sees it on a web Tactical Operations Center (TOC) map and inside Discord.

---

## Core tactical philosophy

| Principle | What it means in practice |
| --- | --- |
| **Zero live player tracking** | Exact coordinates never leave the game server. Every position is rounded to the nearest **25 m** and stripped to `BLUFOR`, `OPFOR` or `INDEP` before it is sent. No names, no unit icons, ever. |
| **Probabilistic suspected AOs** | Gunfire, casualties and sector captures are clustered into generalized threat zones. A zone expands with combat intensity and decays exponentially as the intelligence ages. |
| **US-doctrine frontlines** | The FLOT is a set of clean, straight military vectors separating opposing control points, not an organic blob. A few stray shots behind the lines do not move it. |
| **Conflict intensity** | Sustained heavy fighting is highlighted as a hot zone with an 8-digit MGRS grid, without pinpointing individual positions. |
| **Update-proof ingest** | No memory offsets, no hardcoded map files. See [below](#update-proof-by-design). |
| **Non-blocking footprint** | Plugins queue events in memory and flush one asynchronous batch every 5 seconds, so server FPS and tick rate are untouched. |

### Update-proof by design

Frontline Suite avoids the things that usually break when the game or the server updates: memory pointers, undocumented engine structures, hardcoded map class names, external `.wrp` / `.png` map files and heavy scripted loops.

Instead, at mission start the game server sweeps the terrain height every 100 metres across the whole world (`getTerrainHeightASL` in Arma 3, `GetSurfaceY` in Reforger) and posts that grid once to `/api/v1/theater/init`. The backend turns it into a topographic contour and hillshade map automatically. Whether your community runs Altis, Everon or a 40 GB Workshop terrain, the whole map is drawn on day one with zero configuration.

Anti-cheat happens at the source. Before anything leaves the game server, coordinates are rounded (`round(x / 25) * 25`) and identities are reduced to a side. Even someone sniffing the traffic finds no exact player position, because by that point it no longer exists.

---

## How it works

```mermaid
flowchart TD
    G["<b>Game server</b> (Arma 3 / Arma Reforger)<br/>terrain sweep at mission start<br/>combat and sector events, rounded to 25 m"]
    B["<b>FastAPI spatial and FLOT engine</b><br/>schema validation, time decay<br/>DBSCAN suspected AOs, Voronoi FLOT<br/>headless map renderer"]
    W["<b>Web TOC dashboard</b><br/>React + Leaflet<br/>layers, timeline rewind, grid lookup"]
    D["<b>Discord bot</b><br/>/sitrep, /grid<br/>scheduled SITREP with map image"]
    G -- "asynchronous JSON POST, every 5 s" --> B
    B -- "GeoJSON state" --> W
    B -- "state + map.png" --> D
```

1. **Game plugin.** A lightweight server-side plugin sweeps terrain elevation at mission start, then reports three kinds of event: `CONTACT_FIRE`, `CASUALTY` and `SECTOR_CAPTURE`.
2. **Spatial engine.** The backend applies time decay (half-lives of 10 minutes for gunfire, 25 minutes for casualties, 4 hours for captures), clusters reports into suspected AOs, derives the FLOT from Voronoi boundaries between opposing control points and straightens it with Douglas-Peucker simplification.
3. **Web TOC dashboard.** An interactive map with toggleable layers, a two-hour timeline rewind and click-anywhere grid assessment.
4. **Discord bot.** `/sitrep` posts the rendered map with a written summary, `/grid` reports on a single grid square, and an optional scheduled SITREP posts every 15 minutes.

A plain-language walkthrough of every component is in [`docs/HOW-IT-WORKS.md`](docs/HOW-IT-WORKS.md).

---

## Install it for your community

You need three things: the **backend** running somewhere your game server can reach, the **game plugin** on your server, and optionally the **Discord bot**.

> Please read the [terms of use](#license-and-terms-of-use) first. Running Frontline Suite for your own non-commercial community is permitted; redistributing it is not. Communities with 200 or more members, and commercial communities, must ask permission first, and a small one-time fee applies.

### 1. Try it on your own machine (5 minutes)

This replays a scripted battle through the real API so you can see the result before touching a game server.

**With Docker** (Windows, macOS or Linux):

```bash
git clone https://github.com/LuiyTheNinja/frontline-suite.git
cd frontline-suite
docker compose up --build -d
docker compose exec backend python tests/replay_simulator.py
```

Open <http://localhost:8080> for the web map, or <http://localhost:8000/api/v1/theater/us-east-01/map.png> for the picture the bot would post. On Windows, double-clicking `verify.cmd` runs the same steps and writes a report.

<details>
<summary><b>Without Docker</b> (Python 3.11 to 3.13)</summary>

On Windows, double-click `run-local.cmd`. On any system:

```bash
cd frontline-suite/backend
python -m venv .venv
source .venv/bin/activate            # Windows: .venv\Scripts\activate
pip install -r requirements.txt
export FLS_SERVER_TOKENS="us-east-01:dev-token-change-me"   # PowerShell: $env:FLS_SERVER_TOKENS = "..."
uvicorn app.main:app --port 8000 --http h11 --timeout-keep-alive 120   # both matter for Arma Reforger
# in a second terminal, same environment:
python tests/replay_simulator.py
```

To have the backend serve the web map itself at <http://localhost:8000>, build it once with Node 20 or newer: `cd frontend && npm install && npm run build`.

</details>

### 2. Host the backend

Any machine works as long as your game server can reach it over the network. A small Linux VPS with Docker and about 1 GB of memory is enough.

```bash
git clone https://github.com/LuiyTheNinja/frontline-suite.git
cd frontline-suite
cp .env.example .env
```

Edit `.env`:

```ini
# one entry per game server: server_id:token (comma separated for several)
FLS_SERVER_TOKENS=my-server-01:PASTE-A-LONG-RANDOM-TOKEN-HERE
# let other machines (your game server, your players' browsers) reach it
FLS_BIND=0.0.0.0
```

Generate a token with `python -c "import secrets; print(secrets.token_urlsafe(32))"`, then start it:

```bash
docker compose up --build -d
```

| Port | What | Who needs to reach it |
| --- | --- | --- |
| `8000` | API (ingest and read) | your game server, the Discord bot |
| `8080` | Web TOC dashboard | your community's browsers |

**Before you expose it to the internet:**

- Never keep the default `dev-token-change-me`.
- Put an HTTPS reverse proxy (Caddy, nginx, Cloudflare) in front. Over plain `http://` the token travels unencrypted.
- Read endpoints are open by design: anyone who can reach the address sees the blurred intelligence picture. Keep it behind your own login or VPN if you want it private.
- There is no per-visitor rate limit built in; let the reverse proxy handle that.
- If you start `uvicorn` yourself instead of using Docker, keep `--http h11 --timeout-keep-alive 120`. Arma Reforger needs both.

### 3. Connect your game server

<details open>
<summary><b>Arma Reforger</b></summary>

The plugin is a Workbench addon in [`game-plugins/reforger-enfusion/FrontlineSuite`](game-plugins/reforger-enfusion). It starts itself on every scenario, so there is nothing to place in the world, and it does nothing on clients. BattlEye can stay enabled.

1. Install **Arma Reforger Tools** from Steam (Library, *Tools*).
2. In the Tools choose **Add Existing**, open `FrontlineSuite/addon.gproj`, and publish it with **Workbench > Publish Project**. Choose **Unlisted** to keep it out of Workshop search; servers and joining players can still download it.
3. Add the published mod to your server's mod list ([example server config](game-plugins/reforger-enfusion/server-config.example.json)).
4. On the server, create `<profile folder>/FrontlineSuite/config.json`:

   ```json
   {
     "api_url": "https://your-backend.example.com/",
     "server_id": "my-server-01",
     "server_token": "THE-TOKEN-FROM-YOUR-.env",
     "blufor_faction_keys": "US",
     "opfor_faction_keys": "USSR",
     "indep_faction_keys": "FIA"
   }
   ```

5. Restart the server. A healthy start prints these lines in the server console:

   ```text
   [FrontlineSuite] Active. server_id=my-server-01 backend=https://your-backend.example.com/
   [FrontlineSuite] World size: terrain says 12800.0 m, map says 12800.0 m, bounding box says ..., using 12800.0 m.
   [FrontlineSuite] Sweeping terrain: <world>, 12800.0 m, 129 x 129 samples.
   [FrontlineSuite] Terrain uploaded. The backend can now draw <world>.
   [FrontlineSuite] First telemetry batch accepted by the backend. Everything is working.
   ```

The token lives only in the server's profile folder, never inside the published mod. To test step by step, from your own PC up to a full server, follow the [multiplayer test plan](docs/MULTIPLAYER-TEST-PLAN.md). Full walkthrough and troubleshooting: [`game-plugins/reforger-enfusion/README.md`](game-plugins/reforger-enfusion/README.md).

</details>

<details>
<summary><b>Arma 3</b></summary>

Arma 3 scripts cannot make web requests, so the plugin has two parts: a mission script that writes marker lines to the server log, and a small forwarder that runs next to the server and posts them. No extension DLL is involved.

1. Copy [`game-plugins/arma3-sqf/fn_init.sqf`](game-plugins/arma3-sqf/fn_init.sqf) into your mission folder and add to `init.sqf`:

   ```sqf
   FLS_serverId = "my-server-01";
   [] execVM "fn_init.sqf";
   ```

2. On the server machine, start the forwarder (Python 3.9 or newer, no packages needed):

   ```bash
   python rpt_forwarder.py --rpt-dir "C:\path\to\server\profile" --api https://your-backend.example.com --token THE-TOKEN-FROM-YOUR-.env
   ```

3. Start the mission. The forwarder prints `map sent: <terrain> N x N elevation samples`, then `sent N events` as fighting happens.

Sector captures are picked up automatically from vanilla *Sector* modules. From any other framework call `[getPos _flag, west] call FLS_fnc_reportSector;`. Details, Linux usage and a quick local test: [`game-plugins/arma3-sqf/README.md`](game-plugins/arma3-sqf/README.md).

</details>

### 4. Add the Discord bot (optional)

1. Create an application and bot at <https://discord.com/developers/applications>, copy its token, and invite it to your server with the `bot` and `applications.commands` scopes.
2. Add to `.env`:

   ```ini
   DISCORD_TOKEN=your-bot-token
   DISCORD_GUILD_ID=your-discord-server-id
   SITREP_CHANNEL_ID=channel-for-the-automatic-sitrep
   FLS_SERVER_ID=my-server-01
   ```

3. Start it with `docker compose --profile discord up --build -d`, then type `/sitrep`.

| Command | Result |
| --- | --- |
| `/sitrep` | Rendered tactical map plus hot zones, suspected AOs, FLOT length and pockets |
| `/grid 0482 0619` | What is known about one grid square: activity, elevation, distance to the FLOT |
| *(automatic)* | A SITREP every `SITREP_INTERVAL_MIN` minutes. When all is quiet it says so once, then stays silent |

### 5. Check that it is working

- <http://your-backend:8000/api/v1/theaters> lists your `server_id` with `"terrain_ready": true` shortly after mission start.
- The web map shows your terrain with contour lines. After the first firefight, loops appear around it.
- With two opposing sides holding sectors or fighting, a FLOT is drawn between them.

---

## Configuration reference

Backend and bot settings are environment variables, normally set in `.env`.

| Variable | Default | Purpose |
| --- | --- | --- |
| `FLS_SERVER_TOKENS` | *(none: all writes refused)* | `server_id:token` pairs, comma separated. Use `*` as the server id for a token that may write to any server |
| `FLS_BIND` | `127.0.0.1` | Interface the Docker ports listen on. `0.0.0.0` for other machines |
| `FLS_CORS_ORIGINS` | `*` | Browser origins allowed to call the API directly |
| `FLS_DB_PATH` | `/data/frontline.db` in Docker | SQLite database file |
| `FLS_WEB_DIR` | `frontend/dist` | Built web map for the backend to serve itself (non-Docker runs) |
| `DISCORD_TOKEN` | | Bot token |
| `DISCORD_GUILD_ID` | | Register slash commands instantly in one Discord server |
| `SITREP_CHANNEL_ID` | | Channel for the automatic SITREP. Empty disables it |
| `SITREP_INTERVAL_MIN` | `15` | Minutes between automatic SITREPs |
| `FLS_SERVER_ID` | `us-east-01` | Which game server the bot reports on |

Engine tuning (half-lives, cluster radius, FLOT straightness, pocket threshold) lives at the top of [`backend/app/engine/flot.py`](backend/app/engine/flot.py).

---

## API reference

Interactive documentation is served at `/docs` on the backend.

| Method | Endpoint | Auth | Purpose |
| --- | --- | --- | --- |
| `POST` | `/api/v1/theater/init` | `X-Server-Token` | Terrain grid and world metadata, once per mission. Starts a fresh battle |
| `POST` | `/api/v1/telemetry/events` | `X-Server-Token` | Batched combat events |
| `GET` | `/api/v1/theater/{server_id}/state` | open | GeoJSON: `suspected_aos`, `flot_vectors`, `hot_zones`, `sectors`. Optional `?at=` rewind |
| `GET` | `/api/v1/theater/{server_id}/map.png` | open | 1200 x 1200 tactical map with contours, 1 km grid, AOs, FLOT and DTG header |
| `GET` | `/api/v1/theater/{server_id}/basemap.png` | open | Terrain only, for the web map |
| `GET` | `/api/v1/theater/{server_id}/grid/{grid}` | open | Assessment of one MGRS grid square |
| `GET` | `/api/v1/theaters` | open | Known game servers |
| `GET` | `/healthz` | open | Liveness check |

---

## Telemetry contract

Plugins emit normalized, engine-agnostic JSON, so the spatial engine is independent of the simulator. The full schema is in [`docs/telemetry-schema-v1.json`](docs/telemetry-schema-v1.json).

**Theater initialization**, sent once at mission start:

```json
{
  "server_id": "us-east-01",
  "theater": "Everon",
  "world_size_meters": 12800,
  "grid_format": "MGRS_8",
  "elevation_sample_grid": {
    "resolution_m": 100,
    "heights": [[12.4, 15.1, 18.0], [14.2, 22.8, 31.5]]
  }
}
```

Large terrains can be uploaded in slices with the optional `row_offset` and `total_rows` fields.

**Combat telemetry**, batched every 5 seconds with quantized coordinates:

```json
{
  "server_id": "us-east-01",
  "timestamp_utc": "2026-12-04T22:00:00Z",
  "events": [
    { "type": "CONTACT_FIRE", "faction": "OPFOR", "pos": [4825, 6200], "weight": 0.6 },
    { "type": "CASUALTY", "faction": "BLUFOR", "pos": [4900, 6150], "weight": 0.9 },
    { "type": "SECTOR_CAPTURE", "faction": "BLUFOR", "pos": [5100, 5900], "weight": 1.0 }
  ]
}
```

Unknown fields are rejected, positions are snapped to the 25 m lattice again on arrival, and faded reports are deleted, so the database never becomes a long-term record of where players were.

---

## Project structure

```text
frontline-suite/
├── docker-compose.yml           # backend + web map (+ Discord bot with --profile discord)
├── .env.example                 # every setting, with comments
├── run-local.cmd / verify.cmd   # one-click Windows launchers (plain Python / Docker)
├── backend/
│   ├── app/
│   │   ├── main.py              # FastAPI app, token auth, all endpoints
│   │   ├── database.py          # async SQLite (WAL) persistence
│   │   ├── models/schemas.py    # strict Pydantic v2 telemetry and GeoJSON models
│   │   ├── engine/flot.py       # time decay, DBSCAN AOs, Voronoi + Douglas-Peucker FLOT
│   │   ├── engine/mgrs.py       # world coordinates to MGRS grid references
│   │   └── renderer/map_painter.py   # headless Matplotlib/Pillow tactical map
│   └── tests/                   # replay simulator and automated tests
├── discord-bot/bot.py           # /sitrep, /grid and the scheduled SITREP
├── frontend/src/App.jsx         # React + Leaflet TOC dashboard
├── game-plugins/
│   ├── arma3-sqf/               # fn_init.sqf + rpt_forwarder.py
│   └── reforger-enfusion/       # FrontlineSuite Workbench addon
└── docs/                        # HOW-IT-WORKS.md, MULTIPLAYER-TEST-PLAN.md, telemetry schema, screenshots
```

---

## Testing

```bash
# automated tests: API, validation, auth, spatial maths
docker compose exec backend pytest -q

# a whole scripted battle through the real HTTP API, with 12 doctrine checks
docker compose exec backend python tests/replay_simulator.py

# the same battle streamed in real time, to watch the map evolve
docker compose exec backend python tests/replay_simulator.py --mode live
```

The simulator is deterministic: the same seed produces the same island and the same battle every time, which makes it useful for tuning FLOT geometry and decay timers without a live server.

---

## Project status

| Component | Status |
| --- | --- |
| Backend, spatial engine, map renderer | 55 automated tests on Python 3.11, 3.12 and 3.13, randomized fuzzing of the engine, load tested with 40 concurrent viewers |
| Web TOC dashboard | Verified in a browser, including backend outage and recovery |
| Discord bot | Command handlers verified against the backend |
| Arma 3 log forwarder | Verified against emulated server logs, including outages and restarts |
| Docker images | Built, started and tested automatically on every push |
| Arma Reforger plugin | Compiles in the 1.9 Workbench and runs on a local 1.9 server: terrain, base owners, casualties and AI gunfire verified. Dedicated server with real players pending ([test plan](docs/MULTIPLAYER-TEST-PLAN.md)) |
| Arma 3 plugin | Passes static analysis against the v2.22 command reference; in-engine verification pending |
| Squad | Planned |

If you install it and something does not match this README, please open an issue with the console lines that start with `[FrontlineSuite]` (Reforger) or `FLS|` (Arma 3).

---

## Contributing

Bug reports and test results are welcome. See [CONTRIBUTING.md](CONTRIBUTING.md) for the branch and release process, and [SECURITY.md](SECURITY.md) to report a security problem privately.

---

## License and terms of use

**Copyright © 2026 James Cooper. All rights reserved.**

Frontline Suite is **source-available, not open source**. The code, documentation, assets and system architecture remain the sole intellectual property of the author. The full terms are in [`LICENSE`](LICENSE); in short:

**You may**

- Download, install and run Frontline Suite on game servers and infrastructure that you operate for a **non-commercial gaming community of fewer than 200 members**.
- Change its configuration and make private modifications needed for your own deployment.
- Build the game plugins from this repository for your own servers. Where a platform requires it (for example the Arma Reforger Workshop), you may upload the unmodified plugin solely so your own servers can load it, keeping the original name and credit.
- View and fork the repository on GitHub as its Terms of Service provide.

**Larger and commercial communities**

Communities with **200 or more members**, and communities of any size that operate commercially (for example monetized servers, paid memberships or perks, or sponsored and partnered servers), **must request permission before deploying Frontline Suite**. Permission comes with a **one-time license fee** based on community size:

| Community size | One-time fee |
| --- | --- |
| Fewer than 200 members | Free |
| 200 to 500 members | $5 USD |
| More than 500 members | $10 USD |

Community size is the total member count of the community's Discord server at the time of the request (or of its main community platform, if it does not use Discord).

**How to request permission.** Open a [permission request](https://github.com/LuiyTheNinja/frontline-suite/issues/new/choose) on this repository before you install it. Include your community's name, its Discord member count, and a way to reach you: your Discord username, an email address and/or a phone number (United States only). Issues are public, so only post contact details you are comfortable sharing; a Discord username is enough to start.

**You may not, without prior written permission**

- **Redistribute it:** republish, mirror, re-host or re-upload this codebase or any substantial part of it, modified or not, other than as allowed above.
- **Use it commercially:** sell it, offer it as a paid or hosted service, integrate it into a commercial product, or run it for a community of 200 or more members or a commercial community without the permission described above.
- **Misrepresent it:** remove copyright notices, or present the project, its logic or its design as your own work, including for academic, professional or interview purposes.

The software is provided **"as is"**, without warranty of any kind. For any use not covered here, open an issue on this repository to ask.

---

## Acknowledgements

Built and owned by LuiyTheNinja. Claude, an AI assistant made by Anthropic, helped with debugging, testing and documentation for version 0.9.1.
