# Frontline Suite - Arma Reforger plugin

`FrontlineSuite/` is a complete Workbench addon. It needs nothing placed in the
world: it starts itself on every scenario, runs on the server only, sweeps the
terrain once, then posts blurred combat events every 5 seconds.

**Version.** Test the copy on the `main` branch (0.9.1). The one on
`release/0.9.0` is the original, kept for reference, and does not compile.

**Status.** Compiles without errors in the Arma Reforger 1.9 Workbench, and has
been run on a local 1.9.0.42 server against the real backend: terrain upload,
base owners, AI gunfire and casualties. It has **not been tested with real
players on a dedicated server yet**; follow
[`docs/MULTIPLAYER-TEST-PLAN.md`](../../docs/MULTIPLAYER-TEST-PLAN.md).

## What you need

**Arma Reforger Tools** (the Workbench): Steam > Library > switch the filter to
*Tools* > Arma Reforger Tools. Free for owners of the game.

## First test on your own PC (no dedicated server needed)

1. **Start the backend.** Double-click `run-local.cmd` in the project root and
   leave its window running. The web map is at <http://localhost:8000>.
2. **Open the addon.** Start Arma Reforger Tools, choose **Add Existing**, pick
   `game-plugins\reforger-enfusion\FrontlineSuite\addon.gproj`, then open the
   *Frontline Suite Telemetry* project. Workbench compiles the scripts while it
   loads.
   * If a red "Can't compile Game script module" message appears, the line
     under it names the file and line number of the problem.
3. **Play once.** Open the World Editor, open any playable world (for example
   a Conflict or Game Master world from the *ArmaReforger* > *worlds* folder
   in the Resource Browser) and press **Play**. In the Log Console you should
   see:

   ```
   [FrontlineSuite] No config found. A template was written to $profile:FrontlineSuite/config.json ...
   ```

4. **Fill in the config.** Stop playing. Open
   `Documents\My Games\ArmaReforgerWorkbench\profile\FrontlineSuite\config.json`
   and set these three (or copy `config.example.json` over it):

   ```json
   "api_url": "http://127.0.0.1:8000/",
   "server_id": "us-east-01",
   "server_token": "dev-token-change-me",
   ```

5. **Play again** and watch the Log Console. A healthy run prints, in order (numbers depend on the world):

   ```
   [FrontlineSuite] Active. server_id=us-east-01 backend=http://127.0.0.1:8000/
   [FrontlineSuite] World size: terrain says 12800.0 m, map says 12800.0 m, bounding box says ..., using 12800.0 m.
   [FrontlineSuite] Sweeping terrain: <world name>, 12800.0 m, 129 x 129 samples.
   [FrontlineSuite] Terrain uploaded. The backend can now draw <world name>.
   [FrontlineSuite] First telemetry batch accepted by the backend. Everything is working.
   ```

   The last line appears after the first shot, death or base capture.
6. **Look at the map.** Refresh <http://localhost:8000>. The real terrain of the
   world you are playing is there. Fire a few shots: within about 15 seconds a
   suspected-AO loop appears around you. In Conflict the bases show up as
   sector flags and the FLOT is drawn between the two sides.

## If something is off

| Console says | Meaning | Fix |
|---|---|---|
| nothing starting with `[FrontlineSuite]` | The script did not compile, or the project is not the one being played | Check for a compile error on load; make sure the Frontline Suite project is open |
| `No config found` | First run | Step 4 |
| `api_url and server_token must be set` | Config still empty | Step 4 |
| `Terrain upload failed ... HTTP 401` or `403` | Token or server id does not match the backend | Compare with `FLS_SERVER_TOKENS` (default `us-east-01:dev-token-change-me`) |
| `Terrain upload failed ... HTTP 0` (repeats, slower each time) | Backend not reachable at `api_url` | Is `run-local.cmd` still running? Is the address right, ending in `/`? |
| `Terrain upload failed ... HTTP 422` | Backend rejected the data | Copy the whole line; it includes the backend's reason |
| `The request body arrived empty` now and then | A connection closed just as the game reused it. The addon sends the data again | Nothing. If it happens *every* time, the backend was not started with `--http h11` |
| `Backend not answering` | Backend down or restarting. Up to 400 recent events are kept and sent when it returns | Check the backend if `Backend is answering again` does not follow |
| `That world size is not usable` | The world did not report a sensible terrain size | Set `world_size_meters` in the config (Everon is 12800) |
| Terrain on the web map looks stretched or cut off | The detected size is wrong for this world | Same: set `world_size_meters` |
| `Faction '...' is not in any *_faction_keys setting`, or the map appears but no AOs when you shoot | A modded faction the config does not know | Add its key to `blufor_faction_keys` / `opfor_faction_keys` / `indep_faction_keys` |

Set `"debug": true` in the config to also log every batch that is sent.

## Putting it on your dedicated server

1. In Workbench: **Workbench > Publish Project** to upload it to the Workshop,
   then add the mod to your server's mod list like any other.
2. On the server, create `<server profile folder>/FrontlineSuite/config.json`
   (same keys as above). `api_url` must be an address the *server* can reach:
   a hosted game server cannot see `localhost` on your PC. Use a new, long
   `server_token` and the matching entry in the backend's `FLS_SERVER_TOKENS`.
3. Restart the server and check its console log for the same lines.

## Things worth knowing

* **The token never ships in the mod.** Reforger mods are downloaded by every
  client, so the secret lives only in the server's profile folder.
* **BattlEye stays on.** This is an ordinary script addon that uses the engine's
  own REST API. Nothing here needs BattlEye disabled.
* **Clients do nothing.** The exporter exits immediately unless
  `Replication.IsServer()` is true.
* **Only soldiers count as casualties.** The engine raises the same event for
  destroyed vehicles; the addon ignores those.
* **Timestamps** are stamped by the backend on arrival (at most 5 s late), so
  the plugin does not depend on the game machine's clock.

## Config keys

| Key | Meaning |
|---|---|
| `api_url` | Backend address the game server can reach, ending in `/` |
| `server_id` | Must match an entry in the backend's `FLS_SERVER_TOKENS` |
| `server_token` | The secret paired with that server id |
| `theater` | Map name to show. Empty = taken from the world file name |
| `world_size_meters` | 0 = auto-detect from the terrain |
| `*_faction_keys` | Comma-separated faction keys per side (`US`, `USSR`, `FIA`, or your modded factions) |
| `grid_resolution_m` | Metres between elevation samples (100) |
| `flush_seconds` | Seconds between telemetry batches (5) |
| `fire_cooldown_seconds` | Seconds between fire reports per soldier (10) |
| `rows_per_slice` | Elevation rows per upload request (8) |
| `debug` | `true` logs every batch |

## Engine calls this relies on (compiled against 1.9)

| Call | Used for |
|---|---|
| `modded class SCR_BaseGameMode` + `protected override void OnGameStart()` | starting without a prefab |
| `GetOnControllableSpawned()`, `GetOnControllableDeleted()` (entity) and `GetOnControllableDestroyed()` (`SCR_InstigatorContextData`) | soldiers appearing, dying |
| `EventHandlerManagerComponent` event `"OnProjectileShot"` `(int, BaseWeaponComponent, IEntity)` | gunfire, the same hook the game's own shot counter uses |
| `SCR_MilitaryBaseSystem.GetOnBaseFactionChanged()` `(SCR_MilitaryBaseComponent, Faction)` | base captures |
| `RestCallback.SetOnSuccess / SetOnError`, `RestContext.POST` | sending |
| `RestContext.SetHeaders("k1,v1,k2,v2")` | confirmed on the wire with 1.9. The token is also sent in the JSON body, so auth works either way |
