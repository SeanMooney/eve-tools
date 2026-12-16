# Repository overview

`teim-eve-tools` provides the `eve-tools` CLI for EVE Online. It exports and enriches assets, recommends prices for new listings, and checks active orders. Players carry out the market actions in EVE.

## Where to look

| Task | Document |
|---|---|
| Install the tool | [README setup](../README.md#install-and-use) |
| Use a command | [Command guide](commands.md) |
| Set scopes, characters, fees, or price limits | [Configuration](configuration.md) |
| Understand a price recommendation | [Market model](market-model.md) |
| Change a command or check coding conventions | [CLI design](design.md) |
| Trace requests, calculations, or storage | [Architecture](architecture.md) |

## Files and directories

| Path | Contents |
|---|---|
| [pyproject.toml](../pyproject.toml) | Package metadata, supported Python version, CLI entry point, and Hatchling and tox settings. |
| [src/teim_eve_tools/](../src/teim_eve_tools/) | CLI, authentication, settings, and asset tools. Market commands live in [market/](../src/teim_eve_tools/market/). |
| [tests/](../tests/) | Tests for the CLI, asset enrichment and migration, pricing, active orders, and cache refresh. |
| [docs/](./) | User guides and developer references for current behavior. |
| [tests/fixtures/amarr-v2/](../tests/fixtures/amarr-v2/) | Historical v2 pricing regression, with its source and assumptions. |
| [AGENTS.md](../AGENTS.md) | Reading map for coding agents. |

Check [cli.py](../src/teim_eve_tools/cli.py) and the market handlers for the current command paths. Asset exports, reports, and snapshots can contain private data. The [configuration guide](configuration.md#files-and-directories) lists the separate paths for settings, tokens, and caches.

## Local checks

With the virtual environment from the README, install tox and run the test suite.

```bash
.venv/bin/python -m pip install 'tox>=4.22'
.venv/bin/python -m tox
```

The default run uses the Python interpreter running tox. Tox installs the test dependencies and tests the built wheel. On Windows, use `.venv\Scripts\python.exe` for the Python commands in this guide.

To run the tests against an editable install, use pip 25.1 or later.

```bash
.venv/bin/python -m pip install --group test
.venv/bin/python -m unittest discover -s tests
```

The suite uses test fixtures and mocked ESI responses. For ESI documentation and examples, check the `../esi-docs` checkout if present.

## Launcher builds

The [test workflow](../.github/workflows/test.yml) runs tox and builds and checks a native launcher on Linux x86-64 and Windows x86-64. It builds uvbox from a pinned source revision with Go 1.27.

With that builder on your PATH, run the following from the repository root to verify a local Linux launcher.

```bash
python -m pip install build
python -m build --wheel --outdir dist/wheel
uvbox wheel --linux --amd --output dist/launcher dist/wheel/teim_eve_tools-0.0.1-py3-none-any.whl
python scripts/check_launcher.py dist/launcher/eve-tools-x86_64-unknown-linux-gnu.tar.gz
```

Use the wheel filename produced by your build. A cold launch downloads uv and managed Python 3.15. An embedded wheel build also resolves runtime dependencies through the package index. For successive embedded builds of different versions, set `package.version.static` to the wheel version in the uvbox config so each release gets its own installation.

For distribution after the wheel is on PyPI, build with `uvbox pypi --linux --darwin --windows --amd --arm`. Validate each target on its own OS before distributing it. The launcher installs `teim-eve-tools` on first run. Run `eve-tools self update` to update the Python package. Replace the downloaded launcher for changes to uvbox or its configured uv version.
