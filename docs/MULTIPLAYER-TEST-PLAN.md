# Multiplayer test plan (Arma Reforger)

**Test the `main` branch (version 0.9.1).** Do not use `release/0.9.0`: it is the
original, kept for reference, and its addon does not compile.

Stages 1 and 2 already pass on a local server. **Stages 5 to 8, a dedicated
server with real players, are what needs testing.** Post your results as a
[test report](https://github.com/LuiyTheNinja/frontline-suite/issues/new?template=test_report.yml),
including when everything worked.

The commands use example folders. Change `P:\frontline-suite\frontline-suite` to
where you put this project, and the `SteamLibrary` paths to your own.

Work through the stages in order. Each one adds a single new thing, so when
something fails you know what caused it. Every line the addon prints starts
with `[FrontlineSuite]`.

Tested against Arma Reforger **1.9.0.42**. Bohemia released 1.9.0.47 on
10 December 2026 and rolled it back the same day because it broke modded
content. Repeat stage 1 after every game update.

## Stage 1: does it compile? (1 minute)

Run this again after any change to the script and after any game update.

```powershell
& "D:\SteamLibrary\steamapps\common\Arma Reforger Tools\Workbench\ArmaReforgerWorkbenchSteamDiag.exe" -gproj "P:\frontline-suite\frontline-suite\game-plugins\reforger-enfusion\FrontlineSuite\addon.gproj" -addonsDir "P:\SteamLibrary\steamapps\common\Arma Reforger\addons" -wbModule=ScriptEditor -validate -wbSilent -exitAfterInit
```

Then open the newest `console.log` under
`Documents\My Games\ArmaReforgerWorkbench\logs`.

**Pass:** it contains `Script validation successful.`
**Fail:** any `SCRIPT (E)` line that names `FS_TelemetryComponent.c`. Do not
publish: one script error stops *all* game scripts from loading on the server.

## Stage 2: local server, no Workshop (10 minutes)

This runs the unpublished addon on a server on your own PC.

1. Double-click `run-local.cmd` and leave the backend window open.
2. Create `C:\fls-test\profile\FrontlineSuite\config.json` with the contents of
   `game-plugins\reforger-enfusion\config.example.json`.
3. Go to the game folder. The game only finds its own data when started from there:

   ```powershell
   Set-Location "P:\SteamLibrary\steamapps\common\Arma Reforger"
   ```

   Then start the server:

   ```powershell
   .\ArmaReforgerSteamDiag.exe -server "worlds/MP/CTI_Campaign_Arland.ent" -addonsDir "P:\frontline-suite\frontline-suite\game-plugins\reforger-enfusion" -addons 514D99B59617DFD0 -profile "C:\fls-test" -maxFPS 60
   ```

4. Read the newest `console.log` under `C:\fls-test\logs`.

**Pass:** these appear in order, and <http://localhost:8000> shows Arland:

```text
[FrontlineSuite] Active. server_id=us-east-01 backend=http://127.0.0.1:8000/
[FrontlineSuite] World size: terrain says 4096.0 m, ... using 4096.0 m.
[FrontlineSuite] Terrain uploaded. The backend can now draw CTI_Campaign_Arland.
[FrontlineSuite] First telemetry batch accepted by the backend. Everything is working.
```

## Stage 3: put the backend where the server can reach it

Skip this if the game server runs on the same machine as the backend.

1. Host the backend (README, "Host the backend") with a new random token.
2. Put HTTPS in front of it. Over plain `http://` the token can be read in transit.
3. From the **game server machine**, open `https://YOUR-BACKEND/healthz`.

**Pass:** it answers `{"status":"ok",...}`.

## Stage 4: publish as Unlisted

In Workbench use **Workbench > Publish Project** and choose **Unlisted**. That
hides the mod from Workshop search while dedicated servers and joining players
can still download it. You need a Bohemia account and a JPG or PNG preview
image of at most 2 MB. Never put the token in the addon: every player downloads it.

## Stage 5: dedicated server, Frontline Suite only

Install the free server (Steam app `1874900`):

```powershell
steamcmd +login anonymous +app_update 1874900 validate +quit
```

Start from `game-plugins/reforger-enfusion/server-config.example.json`. Leave
your other mods out for now. Put `FrontlineSuite/config.json` in the server's
profile folder, then start it:

```powershell
.\ArmaReforgerServer.exe -config "C:\server\server.json" -profile "C:\server\profile" -maxFPS 60 -logStats 10000
```

**Pass:** the four lines from stage 2 appear.

## Stage 6: two real players

This is the part that cannot be tested on one PC. Use one player per side and
keep the web map open.

| # | Do this | Expect on the map |
|---|---|---|
| 1 | Player A (US) fires a rifle for 15 s | A BLUFOR area around A within about 15 s |
| 2 | Player B (Soviet) does the same elsewhere | An OPFOR area around B |
| 3 | B kills A | The BLUFOR area strengthens. No name or exact position anywhere |
| 4 | A fires a mounted gun, then a tank or helicopter weapon | Note which ones register |
| 5 | Destroy an empty vehicle | Nothing. Vehicles are not casualties |
| 6 | Capture a base | Its flag changes side, and the FLOT moves |
| 7 | A third player joins late and fires | Counted like everyone else |
| 8 | A leaves and rejoins, then fires | Still counted |
| 9 | Stop the backend for 30 s while fighting, then start it | Log: `Backend not answering`, then `Backend is answering again`. The fighting still shows up |
| 10 | Restart the scenario | The map clears and the terrain is uploaded again |

**Row 1 matters most.** It proves that shots fired on a player's own PC are
reported by the server. The game's own shot statistics use the same event, but
so far only AI shots, which are fired on the server itself, have been tested here.

## Stage 7: add your real mod list

Add mods in small groups and repeat rows 1, 3 and 6. Modded factions (RHS and
similar) use their own keys. Watch for this line:

```text
[FrontlineSuite] Faction 'SOME_KEY' is not in any *_faction_keys setting, so its events are ignored.
```

Add each key to the correct side in `FrontlineSuite/config.json` and restart.

## Stage 8: full session

Run a normal session and compare the `FPS:` lines from `-logStats` with a
session without the mod. Set `"debug": false` first.

**Pass:** no `VM Exception` that names `FS_TelemetryComponent.c`, server FPS
about the same, and no repeated `Backend not answering`.

An exception in `SCR_AISuppressionVolume.c` (division by zero) is a bug in the
base game. It appears during AI firefights and is harmless to Frontline Suite.
