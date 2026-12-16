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
.venv/bin/python -m pip install 'tox>=4.19'
.venv/bin/python -m tox
```

The default run uses the Python interpreter running tox. To test a different installed interpreter, run `.venv/bin/python -m tox -e py311`, for example. Tox builds and installs a wheel before it runs the tests. For a direct check of an editable install, use `.venv/bin/python -m unittest discover -s tests`. The suite uses fixtures and mocked ESI responses. For ESI documentation and examples, check the `../esi-docs` checkout if present.
