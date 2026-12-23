# Contributing

Bug reports, test results and suggestions are welcome. The most useful help right now is testing **`main` (0.9.1)** on a dedicated server with real players: follow the [multiplayer test plan](docs/MULTIPLAYER-TEST-PLAN.md), then post a [test report](https://github.com/LuiyTheNinja/frontline-suite/issues/new?template=test_report.yml).

Frontline Suite is source-available, not open source. Read the [license](LICENSE) first, and open an issue before writing code so the change can be agreed on.

## Branches

| Branch | Purpose |
| --- | --- |
| `main` | The current version, and the one to test on Arma servers |
| `release/0.9.0` | The original version, for reference only. Its code is frozen; do not run it on a server |
| `fix/...`, `feature/...`, `docs/...` | Short-lived work branches, deleted after merging |

## Making a change

1. Branch from `main`, for example `fix/reforger-faction-keys`.
2. Make one focused change, with a test where possible.
3. Run the tests: `python -m pytest -q` in `backend/`, or `verify.cmd` for the whole Docker stack.
4. Add a line under **Unreleased** in [CHANGELOG.md](CHANGELOG.md).
5. Open a pull request into `main` and wait for the checks to pass.

The automatic checks cannot run the games. For a plugin change, say which game version you tested and how.

## Releasing

Versions follow [Semantic Versioning](https://semver.org/). Version 1.0.0 is reserved for the first release tested with real players on a dedicated server.

1. Set the version in `backend/app/main.py`, `frontend/package.json`, `frontend/package-lock.json` and the README badge.
2. Move the **Unreleased** notes in `CHANGELOG.md` under the new version and date.
3. Merge into `main`, then tag that commit, for example `v0.9.2`.
