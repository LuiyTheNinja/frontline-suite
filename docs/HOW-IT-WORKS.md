# Frontline Suite, explained like you're five

No maths degree needed. Every piece of the system gets a plain-language
explanation here, and the last section gets the whole thing running on your
computer in five steps.

## The whole thing in one breath

Scouts in the game whisper "something happened roughly over there" into a
walkie-talkie. A mailroom writes each whisper in a notebook. A sandbox table
turns the notebook into circles and lines. A painter draws the sandbox as a
picture. A messenger carries that picture into Discord, and a big screen
shows it in your browser.

Nobody in that chain ever learns exactly where a player is standing. That is
the point.

## Follow one bullet

A player on the OPFOR side fires a rifle at position `4820.5, 6190.2`.

1. **The game notices.** The plugin hears "a shot was fired" and writes a
   sticky note: _OPFOR, gunfire_.
2. **The position is blurred on purpose.** Before the note goes anywhere, the
   position is snapped to the nearest 25 metres: `4825, 6200`. The player's
   name is never written down. Think of saying "somewhere on that football
   pitch" instead of "the left penalty spot".
3. **Notes wait in a tray.** Notes are not sent one by one. Every 5 seconds
   the whole tray is sent at once, so the game server never stops to make a
   phone call in the middle of a firefight.
4. **The mailroom checks the badge.** The backend only accepts trays that
   carry the right secret password (`X-Server-Token`). Wrong password, the
   tray goes in the bin.
5. **Into the notebook.** The note is saved with the time it happened.
6. **Someone asks "what's going on?"** The web map (every 5 seconds) or a
   Discord user (`/sitrep`) asks the backend for the picture.
7. **The sandbox does its thinking.** Old notes count for less. Notes close
   together become one circle ("suspected area"). Flags and circles decide
   where the front line runs.
8. **The painter draws it.** Hills, grid, circles, front line, clock.
9. **It lands in Discord** as a picture with a short written report.

## The pieces

### 1. Game plugins: scouts with walkie-talkies

_Files: `game-plugins/arma3-sqf/fn_init.sqf`, `rpt_forwarder.py`,
`game-plugins/reforger-enfusion/FrontlineSuite/` (a ready-to-open Workbench addon)_

**What:** A small script that lives inside the game server and reports three
kinds of news: _someone fired_, _someone went down_, _a sector changed hands_.

**The map trick:** When the mission starts, the scout walks the whole map in
100-metre steps and writes down how high the ground is at each step, like
poking a ruler into a sandbox on a grid. That list of heights is all the
backend needs to draw hills and valleys for any map, including modded ones.
Nobody has to make a map file by hand, and a game update cannot break it.

**Why batches every 5 seconds:** A waiter who runs to the kitchen after every
single order is slow. A waiter who collects the table's orders and goes once
is fast. The game server is the waiter.

**Arma 3's missing telephone:** Arma 3 scripts cannot make web calls at all.
So the Arma 3 scout writes its notes in the server's diary (the `.rpt` log
file), and a small helper program sitting next to the server
(`rpt_forwarder.py`) reads the diary and makes the phone call. Arma Reforger
has a built-in telephone, so its plugin calls directly.

**Who hears the shot:** In Arma 3 a gunshot is only reliably noticed by the
computer that controls the shooter (your PC for your own soldier). So every
player's game quietly tells the server "one of mine just fired", nothing
more. The server already knows where that soldier is and which side he is
on, so a tampered game client cannot invent fights elsewhere on the map.

### 2. FastAPI backend: the mailroom

_Files: `backend/app/main.py`, `database.py`, `models/schemas.py`_

**What:** A program that waits at an address and answers four kinds of
visitor:

| Visitor says                                  | Mailroom does                                   |
| --------------------------------------------- | ----------------------------------------------- |
| "Here is my map" (`POST /theater/init`)       | Stores the height list                          |
| "Here is the news" (`POST /telemetry/events`) | Checks the badge, stores the notes              |
| "What's happening?" (`GET /state`)            | Hands back circles, lines and hot spots as data |
| "Show me" (`GET /map.png`)                    | Hands back a finished picture                   |

**The badge check (middleware):** A doorman who looks at every incoming
delivery before it reaches a desk. Each game server has its own password, and
one server's password cannot write into another server's notebook.

**The form checker (Pydantic):** Every note must be filled in exactly right.
A note that says `wieght` instead of `weight` is handed back with the mistake
circled, instead of being quietly accepted and causing confusion later.

**The notebook (SQLite in WAL mode):** One file on disk. "WAL" means the
librarian can keep writing new notes at the back while other people are still
reading the front, so nobody queues.

**Forgetting on purpose:** Notes that have faded to nothing are torn out. The
notebook never becomes a long-term record of where people were.

### 3. Spatial engine: the sandbox table

_Files: `backend/app/engine/flot.py`, `mgrs.py`_

This is the thinking part. Four ideas:

**Footprints in snow (time decay).** A fresh footprint is sharp. An hour
later it is soft. Tomorrow it is gone. Each kind of news fades at its own
speed. The "half-life" is how long it takes to become half as loud:

| News            | Half as loud after |
| --------------- | ------------------ |
| Gunfire         | 10 minutes         |
| Casualty        | 25 minutes         |
| Sector captured | 4 hours            |

**Drawing a loop around pebbles (DBSCAN clustering).** Drop pebbles on the
sandbox where each note points. Pebbles within 400 metres of each other belong
to the same pile. Stretch a rubber band around each pile (the "convex hull"),
then puff it out a little. That puffed loop is a **Suspected Area of
Operations**. More fresh pebbles make a bigger, bolder loop. As pebbles fade,
the loop shrinks and goes pale, then disappears.

**"Which flag are you closest to?" (Voronoi).** Plant a blue or red flag at
every held sector and every active firefight. For any spot on the map, ask
which flag is nearest. Colour the spot that colour. Wherever blue territory
touches red territory, that seam is the front line (the **FLOT**).

**The ruler (Douglas-Peucker).** The raw seam is zig-zaggy. Lay a ruler along
it and remove every small wiggle under 250 metres. What remains is a few
long, straight strokes, the way a staff officer draws with a grease pencil.

**Pockets, and why a few stray shots don't make one.** If a red flag is
completely surrounded by blue ground, the seam closes into a ring: an
**encirclement pocket**. But four shots from a recon team deep behind enemy
lines are not a surrounded army. So the engine checks whether a cut-off group
can "walk home" to its main body without crossing enemy ground. If it cannot,
and it holds no sector and is not fighting hard, it is treated as a raid and
ignored when the line is drawn.

**Grid references (MGRS).** A way of naming a square on the map with digits,
like a seat number in a stadium. `0482 0619` means: go right to column 0482,
then up to row 0619. Eight digits name a 10-metre square. "Right, then up."

### 4. Headless map painter: the picture maker

_File: `backend/app/renderer/map_painter.py`_

**"Headless"** means it paints with no screen attached, like an artist
working in a dark room who still hands you a perfect picture.

**How it stays fast:** Drawing hills and contour lines is slow, but the hills
never move during a mission. So the painter prints that background **once**,
like a colouring-book page, and keeps it. Each time someone asks for a map it
only adds the stickers that change (loops, front line, hot spots, clock).
Measured: about 40 milliseconds on a quiet machine and up to about 130 on a busy one, against a budget of 150.

**Contour lines** are the thin brown lines. Walk along one and you neither
climb nor descend. Lines packed close together mean a steep slope.

**The DTG in the corner** is the military clock: `042200ZDEC26` reads
day 04, time 22:00, Z for world standard time, December 2026.

### 5. Discord bot: the messenger

_File: `discord-bot/bot.py`_

**What:** A helper that sits in your Discord server. It knows nothing by
itself. When asked, it phones the mailroom and repeats the answer.

| You type          | It answers                                                                                                                          |
| ----------------- | ----------------------------------------------------------------------------------------------------------------------------------- |
| `/sitrep`         | The map picture plus a short report: hot spots, suspected areas, pockets                                                            |
| `/grid 0482 0619` | What is known about that one square                                                                                                 |
| _(nothing)_       | Every 15 minutes it posts a fresh report in one channel. If all is quiet it says so once, then stays silent until something happens |

### 6. Web TOC dashboard: the big table

_File: `frontend/src/App.jsx`_

**What:** A web page with a live map. "TOC" is the Tactical Operations
Center, the tent where the commander's map lives.

**Leaflet with `CRS.Simple`:** Leaflet is a library that lets you drag and
zoom a map. Normal maps wrap around a globe. A game map is a flat sheet, so
we tell Leaflet "no globe, just a flat sheet where one step equals one
metre".

**Layer toggles:** Each kind of drawing is on its own clear plastic sheet
laid over the map. The buttons lift a sheet off or put it back.

**Timeline slider:** Drag it left to see what the picture looked like up to
two hours ago, the same way you would flip back pages in the notebook.

**Click anywhere:** The page asks the mailroom "what do we know about this
square?" and shows the answer.

## Words you'll hear

| Word                   | Plain meaning                                                                                         |
| ---------------------- | ----------------------------------------------------------------------------------------------------- |
| FLOT                   | Forward Line of Own Troops: the front line                                                            |
| AO                     | Area of Operations: a region where a force is believed to be                                          |
| S-2 / G-2              | The intelligence staff: the people who turn reports into a picture                                    |
| SITREP                 | Situation report                                                                                      |
| BLUFOR / OPFOR / INDEP | Blue side, red side, independent side                                                                 |
| Telemetry              | Automatic reports sent from a machine                                                                 |
| Endpoint               | One address the backend answers at                                                                    |
| GeoJSON                | A standard way to write shapes (points, lines, areas) as text                                         |
| Docker                 | A sealed lunchbox that carries a program and everything it needs, so it runs the same on any computer |

## Launch and test on your computer right now

There are two ways. Pick the one that matches what is installed.

### Way 1: plain Python (nothing else to install)

Needs Python 3.11, 3.12 or 3.13. No Docker, no Node.

**Step 1.** Open the project folder in File Explorer.

**Step 2.** Double-click **`run-local.cmd`**. A black window shows six
numbered steps. The first run takes a few minutes while it downloads the
libraries into its own private folder (`backend\.venv`).

**Step 3.** When it finishes it prints a SUMMARY. Every line should say
`PASS` (or `http 200`).

**Step 4.** Your browser opens the live map at <http://localhost:8000>, with a
finished 90-minute pretend battle on it. Drag the **Timeline** slider to
rewind it.

**Step 5.** To stop, close the minimized window called "Frontline Suite
backend". Everything the script did is saved in `verify-report.txt`.

In this mode one program does everything: the backend also hands out the web
page. (The page itself was pre-built into `frontend\dist`. If that folder is
ever missing, rebuild it with Node: `npm install` then `npm run build` in the
`frontend` folder.)

### Way 2: Docker (how you would run it on a server)

Needs **Docker Desktop** installed and running
(<https://www.docker.com/products/docker-desktop/>).

**Step 1.** Open the project folder.

**Step 2.** Double-click **`verify.cmd`**. It builds the three containers,
starts them, replays the battle, runs the automatic tests and checks the web
map. The first run can take 5 to 10 minutes.

**Step 3.** Read the SUMMARY it prints. Details are in `verify-report.txt`.

**Step 4.** Open <http://localhost:8080> (web map) or
<http://localhost:8000/api/v1/theater/us-east-01/map.png> (the picture the
bot would post).

**Step 5.** Stop it with `docker compose down` (add `-v` to also erase the
notebook).

Prefer typing the commands yourself?

```powershell
cd frontline-suite
docker compose up --build -d
docker compose exec backend python tests/replay_simulator.py
docker compose exec backend pytest -q
```

### Things to try once it is running

- Leave the page open for 20 minutes and watch the loops shrink and fade.
- Watch a battle unfold live instead of all at once. Python way:
  `backend\.venv\Scripts\python backend\tests\replay_simulator.py --mode live`.
  Docker way:
  `docker compose exec backend python tests/replay_simulator.py --mode live`.
- Click anywhere on the map to ask the S-2 about that grid square.

### Adding the Discord bot (optional)

1. Create a bot at <https://discord.com/developers/applications>, copy its
   token, and invite it to your server with the `bot` and
   `applications.commands` scopes.
2. Copy `.env.example` to `.env` and fill in `DISCORD_TOKEN`,
   `DISCORD_GUILD_ID` and `SITREP_CHANNEL_ID`.
3. `docker compose --profile discord up --build -d`
4. Type `/sitrep` in Discord.

Without Docker: `pip install -r discord-bot\requirements.txt`, set the same
variables plus `FLS_API_URL=http://localhost:8000`, then
`python discord-bot\bot.py`.

## Before a real game server connects

- **Change the token.** `dev-token-change-me` is for your own computer only.
  Put a long random one in `.env` (the file explains how to make one).
- **The game server must be able to reach the backend.** A rented game
  server lives in a data centre, so `localhost` on your PC means nothing to
  it. Run the backend somewhere with a public address (a small Linux VPS is
  enough; allow about 1 GB of memory), set `FLS_BIND=0.0.0.0` in `.env`, and
  put that address in the plugin's config.
- **Use HTTPS across the internet.** Over plain `http://` the token travels
  in the clear. The usual fix is a reverse proxy in front of port 8000 that
  adds HTTPS (Caddy, nginx or Cloudflare all do this). That part is not
  included or tested here.
- **Read access is open by design.** Anyone who can reach the address can
  see the blurred picture (that is what a shared intel map is for). If you
  want it private, keep it behind your own login or VPN.
- **Built-in limits.** Uploads are size-capped, heavy work is limited to
  three jobs at a time, and repeat questions are answered from memory. There
  is no per-visitor rate limit; if the address is public, let the reverse
  proxy do that.

## What has been tested, and what has not

Tested (December 2026, on Linux):

| Piece                              | How it was tested                                                                                                                                                                                                                                                 |
| ---------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Backend                            | 54 automatic tests (45 through the API, 9 on the maths), passing on Python 3.11, 3.12 and 3.13: every auth combination, 23 kinds of malformed or hostile input, 25 m rounding checked in the database itself, sliced uploads, rewind, 300 rounds of random events |
| Spatial engine                     | 6,000 random and deliberately awkward battles (stacked reports, straight-line layouts, three sides, 500 m to 82 km maps) with zero errors; 20,000 reports processed in about 0.2 s                                                                                |
| Whole pipeline                     | Replay simulator: 12 of 12 checks, on Everon-size and Altis-size maps                                                                                                                                                                                             |
| Clean install                      | Fresh environment from `requirements.txt` only, run as a non-admin user, the way the container does                                                                                                                                                               |
| Load                               | 40 viewers polling plus a game server posting: typical answer in about 5 ms, map picture in about 75 ms. Saturation test with 24 non-stop clients: slower (about 1 s) but zero errors. No memory growth over 240 fresh renders                                    |
| Restart                            | Backend stopped and started: battle and map still there                                                                                                                                                                                                           |
| Web dashboard                      | Production build driven in a real browser, both behind a proxy and served straight from the backend: layers, timeline, grid click, backend outage and automatic recovery, no script errors                                                                        |
| Windows installability             | The pinned libraries all have ready-made Windows packages for Python 3.11 and 3.13                                                                                                                                                                                |
| Discord bot                        | The real `/sitrep`, `/grid` and 15-minute handlers run against the live backend with a stand-in for Discord, including error paths                                                                                                                                |
| Arma 3 log forwarder               | Emulated server log through a backend outage, a wiped database and a server restart with a new map                                                                                                                                                                |
| `docker-compose.yml`, `nginx.conf` | Validated with `docker compose config` and an nginx syntax checker                                                                                                                                                                                                |

Not yet verified:

| Piece | Status | How to verify |
| --- | --- | --- |
| `run-local.cmd` and `verify.cmd` | The steps inside them are tested on Linux; the scripts themselves have not been run on Windows yet | Double-click `run-local.cmd`; it writes `verify-report.txt` |
| Docker images | The compose file and nginx config are validated; the images have not been built yet | Double-click `verify.cmd` (needs Docker Desktop) |
| `fn_init.sqf` inside Arma 3 | Passes a static analyzer, and all 61 commands and both event handlers match the Arma 3 v2.22 command reference; not yet run in the game | "Quick test without a dedicated server" in `game-plugins/arma3-sqf/README.md` |
| The Reforger addon inside Reforger | Every engine call matches the Arma Reforger 1.7 script sources, and the JSON it builds is accepted by the backend; not yet compiled in Workbench | "First test on your own PC" in `game-plugins/reforger-enfusion/README.md`. The console prints five `[FrontlineSuite]` lines when it works |
| Bot logged in to Discord | Command handlers are tested against the backend; not yet run with a real bot token | Start the bot and type `/sitrep` |
| HTTPS and a public address | Not part of this repository | See "Before a real game server connects" |

## Tuning knobs

All in `backend/app/engine/flot.py`, at the top of the file.

| Name                  | Now                   | Turn it up to...                                                  |
| --------------------- | --------------------- | ----------------------------------------------------------------- |
| `HALF_LIFE_S`         | 10 min / 25 min / 4 h | make news stay on the map longer                                  |
| `AO_EPS_M`            | 400 m                 | merge nearby fights into one bigger area                          |
| `AO_GROWTH_M`         | 100                   | make busy areas swell more                                        |
| `FLOT_SIMPLIFY_M`     | 250 m                 | make the front line even straighter                               |
| `ANCHOR_MAX_STALE_S`  | 10 min                | let a finished firefight hold the line longer                     |
| `POCKET_MIN_STRENGTH` | 6.0                   | demand heavier fighting before a cut-off group counts as a pocket |
