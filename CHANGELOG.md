# Changelog

Notable changes to Frontline Suite. Versions follow [Semantic Versioning](https://semver.org/).

## [Unreleased]

- Docs now say which version to test on Arma servers (`main`) and which is the original (`release/0.9.0`).
- Test report form for dedicated server and player testing.

## [0.9.1] - 2026-12-23

Pre-release. Verified on a local Arma Reforger 1.9 server; not yet tested with real players or on a dedicated server.

This release makes the Arma Reforger side work inside the real game. If you use Reforger, update **both** the backend and the addon.

### Arma Reforger addon

- Compiles in the Arma Reforger 1.9 Workbench. Version 0.9 stopped with `Formula too complex`, which kept every game script from loading.
- The server token no longer appears in the server log when the backend is unreachable. **If you ran 0.9 and shared any log lines, replace your token.**
- Events are kept through a backend outage (the newest 400) and sent when it returns.
- Destroyed vehicles are no longer counted as casualties.
- Gunfire is also tracked for soldiers who were already in the world at mission start.
- Map size is read from the terrain itself, so it no longer depends on the in-game map screen.
- Faction keys missing from the config are named in the log once instead of being ignored silently.

### Backend

- Accepts the requests Reforger sends over plain `http://`. The previous HTTP parser discarded their contents, so no map was ever drawn.
- Holds connections open longer than the addon's 5-second posting interval. Reforger could otherwise repeat a request with nothing in it.
- An empty request is now answered with "send it again" (503) instead of "bad data" (422).

### Tools and docs

- New [multiplayer test plan](docs/MULTIPLAYER-TEST-PLAN.md) and [example server config](game-plugins/reforger-enfusion/server-config.example.json).
- `run-local.cmd` skips Python builds that cannot create a Windows environment, such as the one in MSYS2.
- `docker compose exec backend pytest -q` and `verify.cmd` can now run the tests; inside the image they stopped before starting.
- New automated test that speaks to the backend exactly as the game does.

### Project

- Automatic checks on every push: tests on three Python versions, the web map build and the full Docker stack.
- Contribution guide, security policy, bug report form and pull request template.
- Removed empty placeholder files and an old planning note.
- The backend and web map now report the project's version. They previously said 1.0.0.

## [0.9.0] - 2026-12-08

First public version: backend, spatial engine, web map, Discord bot, and the Arma 3 and Arma Reforger plugins. The Reforger addon in this version does not compile; use 0.9.1.

[Unreleased]: https://github.com/LuiyTheNinja/frontline-suite/compare/v0.9.1...main
[0.9.1]: https://github.com/LuiyTheNinja/frontline-suite/compare/v0.9.0...v0.9.1
[0.9.0]: https://github.com/LuiyTheNinja/frontline-suite/tree/v0.9.0
