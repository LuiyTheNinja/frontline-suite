# Frontline Suite - Arma 3 plugin

Two small pieces, because Arma 3 scripts cannot make web requests:

| File | Runs where | Job |
|---|---|---|
| `fn_init.sqf` | inside the mission, on every machine | server: sweeps elevation, batches combat events, writes `FLS` marker lines to the server log. Clients: tell the server when one of their own soldiers fires |
| `rpt_forwarder.py` | next to the server, as a normal program | reads those lines and POSTs them to the backend |

**Status.** `rpt_forwarder.py` is tested against an emulated server log (backend
outage, wiped database, server restart with a new map). `fn_init.sqf` passes a
static SQF analyzer, and all 61 commands and both event handlers it uses were
checked against the Arma 3 v2.22 command reference. It has **not been run
inside Arma 3**; the 10-minute test below settles it.

## Quick test without a dedicated server

1. Start the backend (`run-local.cmd` in the project root).
2. In the Eden Editor make a tiny mission: two opposing groups near each other.
   Save it, copy `fn_init.sqf` into the mission folder and create `init.sqf`
   next to it containing `[] execVM "fn_init.sqf";`
3. Choose **Play > Play in Multiplayer**. Your game is now the server.
4. In a terminal on the same PC:

   ```powershell
   python game-plugins\arma3-sqf\rpt_forwarder.py --rpt-dir "$env:LOCALAPPDATA\Arma 3" --api http://127.0.0.1:8000 --token dev-token-change-me
   ```

   It should print `map sent: <terrain> N x N elevation samples`, then
   `sent N events` as the two groups fight.
5. Open <http://localhost:8000>: your terrain, with loops where the fight is.

If the forwarder stays silent, open the newest `.rpt` in that folder and search
for `FLS|`. `FLS|HELLO` proves the script ran; `FLS|I` and `FLS|D` bracket the
terrain sweep; `FLS|E` lines are events. A script error in the `.rpt` that
mentions `fn_init.sqf` is the place to start.

## Install

1. Copy `fn_init.sqf` into your mission folder and add to **`init.sqf`** (it
   must run on every machine, so not `initServer.sqf`):

   ```sqf
   FLS_serverId = "us-east-01";      // optional, this is the default
   [] execVM "fn_init.sqf";
   ```

   (Or register it through `CfgFunctions` with `postInit = 1`; see the header
   of the file.)

   Why every machine? The engine only reports a shot reliably on the machine
   that owns the shooter. Each client therefore tells the server "this unit
   fired" (no position, no side; the server works those out itself and applies
   its own rate limit). If your mission uses a `CfgRemoteExec` whitelist, allow
   `FLS_fnc_srvFire` with `allowedTargets = 2`.

2. On the server machine, start the forwarder (Python 3.9+, no packages needed):

   ```powershell
   python rpt_forwarder.py --rpt-dir "C:\path\to\server\profile" --api http://127.0.0.1:8000 --token YOUR_TOKEN
   ```

   `--rpt-dir` is the folder where your server writes its `.rpt` files (the
   `-profiles=` folder, or `%LOCALAPPDATA%\Arma 3` by default). On Linux, where
   the server logs to the console:

   ```bash
   ./arma3server_x64 -config=server.cfg 2>&1 | tee server.log | python3 rpt_forwarder.py --stdin --api http://127.0.0.1:8000 --token YOUR_TOKEN
   ```

3. Start the mission. Within a few seconds the forwarder prints
   `map sent: Altis 308 x 308 elevation samples`.

## Notes

* Do not launch the server with `-noLogs` (no log, nothing to forward).
* Sector captures are picked up automatically from vanilla *Sector* modules.
  From any other framework call `[getPos _flag, west] call FLS_fnc_reportSector;`.
* Restarting only the forwarder mid-mission is safe: it sees the map is already
  on the backend and keeps the running battle.
* Prefer a direct HTTP extension? Replace the `diag_log` lines with your
  extension's `callExtension` call; the JSON contract is in `docs/telemetry-schema-v1.json`.
