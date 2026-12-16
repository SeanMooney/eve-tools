# teim-eve-tools

A deliberately small, read-only Python CLI for EVE Online's ESI API. It saves
logins for multiple characters and can export all of a selected character’s assets
as JSON, JSON Lines, or CSV.

## User guides

- [Commands](docs/commands.md) covers assets, character login, Multisell, order checks and cache refresh.
- [Configuration](docs/configuration.md) covers EVE permissions, saved characters, fees, hauling and price protections.
- [Market model](docs/market-model.md) explains how the tool turns your stock and market data into recommendations.

## Developer guides

- [Repository overview](docs/repo-overview.md) maps the checkout and shows how to run the tests.
- [CLI design and conventions](docs/design.md) covers the command structure and development conventions.
- [Architecture](docs/architecture.md) describes the module boundaries, data flow and storage.

## Requirements and EVE application setup

- Python 3.15 or newer for a Python installation on Linux, macOS, or Windows
- An application in the [EVE developers portal](https://developers.eveonline.com/applications)

Create an application that supports the **Authorization Code with PKCE** flow,
register this exact callback URL:

```text
http://127.0.0.1:8765/callback
```

and enable these read-only scopes:

```text
esi-assets.read_assets.v1
esi-universe.read_structures.v1
```

The CLI is a native/public client and does not use or need a client secret.

## Install and use

The Python distribution is `teim-eve-tools`. Run it with the `eve-tools` command.
The [launcher build guide](docs/repo-overview.md#launcher-builds) covers uvbox packaging for Linux, macOS, and Windows.

Install from this checkout on Linux or macOS.

```bash
python3.15 -m venv .venv
. .venv/bin/activate
python -m pip install -e .
export EVE_CLIENT_ID='your application client ID'
eve-tools auth login
eve-tools auth status
eve-tools assets export --format json --output assets.json
```

In PowerShell on Windows, run the commands from the virtual environment directly.

```powershell
py -3.15 -m venv .venv
& .\.venv\Scripts\python.exe -m pip install -e .
$env:EVE_CLIENT_ID = 'your application client ID'
& .\.venv\Scripts\eve-tools.exe auth login
& .\.venv\Scripts\eve-tools.exe assets export --format json --output assets.json
```

Other machine-readable forms:

```bash
eve-tools assets export --format jsonl > assets.jsonl
eve-tools assets export --format csv --output assets.csv
```

JSON output is an object containing export metadata and an `assets` array.
JSONL and CSV contain asset records only, making them convenient for streaming
tools. Records are the ESI asset fields, including `item_id`, `type_id`,
`location_id`, `location_type`, `location_flag`, `quantity`, `is_singleton`, and
optional `is_blueprint_copy`.

For login, the client ID is read from `--client-id`, then the environment,
then `EVE_CLIENT_ID=...` in the current directory’s `.env` file.

The per-user state directory holds `tokens.json`. Keep this file private because it contains refresh tokens. Use `eve-tools auth logout --character "Character Name"` to remove a saved login. [Storage locations](docs/configuration.md#files-and-directories)

## Current scope

The tool only requests read-only access and only calls non-mutating endpoints. It does
not expose skills, character sheets, or the training queue. Those are natural
follow-on commands, each with the narrowest necessary SSO scope.

## Enrich an asset export

Enrichment preserves the raw fields and adds type, group/category, volume,
location hierarchy, container relationships, ship/blueprint classification, and
ESI average-price estimates:

```bash
eve-tools assets enrich assets.json -o enriched-assets.json
eve-tools assets enrich assets.json -o enriched-assets.json \
  --csv enriched-assets.csv --summary
```

`--summary` adds a top-level `summary` object grouped by root location. `--csv`
writes a second, flattened file while JSON remains the canonical output. Without
`-o`, enriched JSON is written to stdout.

The tool reads type and universe metadata from ESI and stores it in the platform cache directory as `metadata-cache.json`. It caches static records for 30 days and market prices, asset names, and structures for one day. Failed lookups are cached
briefly and reported in `metadata.lookup_warnings`; assets are never discarded.
Price fields use ESI's `average_price`, so they are estimates rather than live
buy/sell quotes.

Assets nested in a type `60` Asset Safety wrapper are rooted at the wrapper's
physical NPC station. Enriched JSON and CSV identify these rows with
`is_in_asset_safety` and `asset_safety_container_id`, including modules, cargo,
and drones nested inside ships in the package.

Player-owned structures require `esi-universe.read_structures.v1`. If you logged
in before adding that scope to the application, run `eve-tools auth login` again.

## Upgrade older exports

Exports carry `metadata.schema_version`. The reusable migration registry upgrades
raw and previously enriched exports through each missing schema version and records
the steps in `metadata.migration_history`:

```bash
eve-tools assets migrate old-enriched.json -o current.json --csv current.csv --summary
eve-tools assets migrate enriched-assets.json --in-place --csv enriched-assets.csv --summary
```

Migration is idempotent: running it again on a current export makes no data
changes. Future format repairs can be added as one forward migration in
`src/teim_eve_tools/migrations.py`; callers can also use `migrate_document()` directly.

## Price a Multisell batch

Copy the selected inventory stacks as tab-separated names and quantities. Plain
quantities and English thousands grouping such as `15,360` are accepted. The
Multisell POC reads stdin and writes import-ready prices to stdout by default.

```bash
wl-paste | eve-tools market sell --profile amarr --public-only | wl-copy
eve-tools market sell --profile amarr --input inventory.tsv --output prices.txt \
  --report report.json --save-snapshot market.json 2> multisell.log
eve-tools market sell --snapshot market.json --format table
```

Open Multisell in EVE, import the prices and review the orders before submitting.
Exit status 3 means the output contains only the eligible items. In Bash, use
`set -o pipefail` when a pipeline needs to propagate the Multisell exit status.

For ownership and sales tracking, enable the character and corporation market
order and wallet read scopes on your EVE application, then run the following.

```bash
eve-tools auth login --trading
eve-tools market sell sync
```

The trading login requests only the four market and wallet scopes. The basic asset login requests the asset and structure scopes. Corporation data depends on your EVE roles. If ownership lookup fails, the
tool uses the public order book and warns about possible self-competition.
Pricing uses station-local bids. Set your broker fee and tax via
`--broker-fee` and `--sales-tax`, or configure them in
`$XDG_CONFIG_HOME/eve-tools/multisell.toml`. Price and freight estimates
are advisory. See the [market model](docs/market-model.md) for pricing and
the [configuration guide](docs/configuration.md) for settings.

### Use a trading alt

Run login separately for your main and your trading alt. Select the trading alt
on the EVE authorization page when using `--trading`. Both logins are saved.
Use `auth list` to see the saved accounts and `auth use` to set the default for
commands without a character selection.

```bash
eve-tools auth login
eve-tools auth login --trading
eve-tools auth list
eve-tools auth use "Main Pilot"
eve-tools assets export --character "Main Pilot" --output assets.json
wl-paste | eve-tools market sell --profile amarr --character "Trading Alt" | wl-copy
eve-tools market sell sync --character "Trading Alt"
```

To remember the selection, add the following to `multisell.toml`.

```toml
[profiles.amarr]
characters = ["Trading Alt"]
```

Names are matched case-insensitively. Character IDs also work. A profile uses
the selected characters and their corporations, so selecting only the trading
alt excludes your main and your main’s corporation. To combine several trading
characters, list them in the profile or repeat `--character`. Command-line
selection replaces the profile’s list. Each shared corporation is counted once.
The existing single-character token file is recognized automatically.

Selling profiles select the hub and characters. Set global Multisell policy in
`multisell.toml`. Price guardrails default to enabled. Use `false` to skip
a specific guardrail. The buy-order crossing check stays enabled.

```toml
[multisell.guardrails]
arbitrage = true
historical = true
local_depth = true
economic_floor = true
undervaluation = true

[multisell.arbitrage]
allowable_profit_pct = 3.5

[multisell.hauling_cost_by_hub]
# Optional example override in ISK per shipment
# hek = 40000000
```

The default hauling estimate is 52,000,000 ISK per 62,500 m³ DST trip
between Jita and another hub. The Jita sale comparison rounds the selected
shipment up to whole trips. The importer ceiling assumes a full DST, so
each item pays 832 ISK per packaged m³ by default. Other goods fill the
unused capacity. Set `importer_hauling_cost` under `[multisell.arbitrage]`
for a separate full-DST cost, or `importer_hauling_cost_per_m3` for a direct
rate override.

The allowable profit percentage is the upper return at low stock pressure and
tapers toward the minimum as pressure rises.


## List and check market orders

```bash
eve-tools market order list --character "Trading Alt"
eve-tools market order check --character "Trading Alt" --target-days 5 --min-relist-gain 2
eve-tools market order check --hub amarr --explain
eve-tools market order check --hub amarr --format json
```

These commands use the saved trading logins for your character and corporation
orders. Use `--profile` to select saved characters or `--hub` to filter by
selling station. The list includes buy and sell orders. Checks monitor buy
orders and recommend actions for sell orders at supported NPC trade hubs.

The check shows remaining quantity, time to expiry, and estimated clearance
using the current order book, including competing orders posted since yours. Use
`--explain` for one queue and proceeds comparison table, plus notes for orders
that need attention. The explanation goes to stderr. JSON output includes the
full per-order evidence.
Use `--target-days` to set the desired turnover independently of the order’s
expiry. It defaults to the pricing horizon, normally seven days. Repricing can
meet a missed target, improve estimated net proceeds by more than 2%, or
address an expiry risk caused by newer competing stock. The revised price must
be projected to clear within the renewed order duration. A missed-target
recommendation can trade net proceeds for a quicker sale. The calculation
uses your sales tax, broker rate and modification charge. Set your effective
discount with `--relist-discount 0.6` for a 60% discount. Without a configured
discount, the estimate assumes zero.

The Jita alternative requires enough current bid depth and charges whole DST
trips for this order, without assuming that other orders go along. Corporation
buyback uses the configured fraction of the highest Jita bid and has no
hauling charge from supported trade hubs. Estimates are advisory and all
actions remain manual in EVE.

## Refresh market data

Sell and order checks refresh expired ESI data as needed. For a manual retry,
`market refresh` checks the cached public order books and market history.

```bash
eve-tools market refresh
eve-tools market refresh --hub amarr --type-id 9832
eve-tools market refresh --hub amarr --force
eve-tools market refresh --include-own-orders --character "Trading Alt"
```

With a type ID, the command also works on an empty cache. By default it
contacts ESI only for entries that are expired or missing. Use `--force`
to revalidate fresh local entries too. ESI can return `304 Not Modified`,
so a forced request does not guarantee newer data at the server.
