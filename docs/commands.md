# Command guide

`eve-tools` reads assets and orders and recommends market prices. Place orders and arrange buyback in EVE.

Run `eve-tools --help` for the command groups. Add `--help` to any subcommand to see its options.

## Command map

| Command | What it does |
|---|---|
| `auth login` | Authorize a character for asset reads. Use `--trading` for market and wallet reads. |
| `auth list` | List saved characters and show which one is the default. |
| `auth use CHARACTER` | Set the default character by saved name or ID. |
| `auth status` | Show the selected character, saved scopes and token expiry. |
| `auth logout` | Remove the selected saved login from this machine. |
| `assets export` | Export a character's asset inventory as JSON, JSON Lines or CSV. |
| `assets enrich` | Add names, location and container relationships, volume and price estimates to an asset export. |
| `assets migrate` | Upgrade an older asset export to the current format. |
| `market sell` | Price an inventory batch and produce EVE Multisell import text or an analysis report. |
| `market sell sync` | Sync order history and wallet transactions without an inventory batch. |
| `market order list` | List active personal and corporation market orders. |
| `market order check` | Check sell orders against the current market, your clearance target, and expiry. |
| `market refresh` | Refresh cached market data manually, with an option to revalidate fresh entries. |

## Sign in and select characters

```bash
eve-tools auth login
eve-tools auth login --trading
eve-tools auth list
eve-tools auth use "Main Pilot"
eve-tools auth status --character "Trading Alt"
```

Choose your character in the browser. The tool saves one login per character and makes the last successful login the default. Use `auth use` to change the default. Signing in again for the same character replaces that character's saved grant. See [application setup and scopes](configuration.md#application-setup).

Asset commands accept one `--character`. For market commands, repeat `--character` or select a profile. If the profile lists only your trading alt, the tool uses that alt and its corporation. It counts shared corporation orders once. Corporation access depends on your EVE roles.

## Export and enrich assets

```bash
eve-tools assets export --character "Main Pilot" --output assets.json
eve-tools assets export --format jsonl > assets.jsonl
eve-tools assets enrich assets.json -o enriched-assets.json --csv enriched-assets.csv --summary
eve-tools assets migrate old-enriched.json -o current.json
```

The default JSON export contains metadata and asset records. JSON Lines and CSV contain asset records alone. Enrichment adds names, locations, and ESI average-price estimates. Use `--summary` to group assets by root location. Use `--csv` to write a flat copy alongside the JSON export. If you want migration to replace the input file, use `--in-place`. A second migration of an up-to-date export leaves its schema unchanged.

## Price an inventory batch

Copy selected stacks from your inventory. The input is one item name and quantity per line, separated by a tab. Use plain integers or English thousands grouping such as `15,360`. The tool combines stacks of the same item type.

```bash
wl-paste | eve-tools market sell --profile amarr --explain
wl-paste | eve-tools market sell --profile amarr --allow-partial | wl-copy
eve-tools market sell --input inventory.tsv --output prices.txt --report report.json 2> multisell.log
```

On macOS, use `pbpaste | eve-tools market sell --explain`. In PowerShell, use `Get-Clipboard -Raw | eve-tools market sell --explain`.

Open Multisell in EVE, import the prices and review them before submitting. When you omit file paths, the tool reads stdin and writes only the import lines to stdout. `--input -` and `--output -` explicitly select those streams. Warnings and `--explain` go to stderr. `--public-only` skips character and corporation lookup. If an attempted ownership lookup fails, the tool warns and uses the public book.

A blocked listing normally withholds the batch. Use `--allow-partial` to export eligible rows while leaving the others for review. In Amarr, the tool can omit items with neither a usable Jita sale nor a buyback estimate and still export eligible rows. Buyback and Jita recommendations appear in diagnostics. The import contains standing sell prices only.

| Sell exit code | Meaning |
|---|---|
| `0` | All items were priced. Warnings can still be present. |
| `1` | Required data could not be obtained or a system error blocked the run. |
| `2` | Invalid input or configuration, or pricing restrictions blocked the batch. |
| `3` | Partial result. Only eligible rows were written in import mode. |

If a run fails, `--output` preserves an existing price file. Shell redirection with `>` can truncate it before the tool runs. In Bash, set `pipefail` to propagate a failed sell command through a pipeline. If you want to preserve the clipboard on failure, inspect or save the results before piping them to a clipboard command.

### Save, replay or inspect a recommendation

```bash
eve-tools market sell --input inventory.tsv --format table --save-snapshot market.json
eve-tools market sell --snapshot market.json --format json
eve-tools market sell --offline --format table --input inventory.tsv
eve-tools market sell sync --character "Trading Alt"
```

The sell command also supports `--format csv` for analysis. A snapshot records the market inputs, inventory, and settings. Replay uses that data and requires a compatible snapshot version. Strategy 3 snapshots replay under the current model and print a warning that recommendations can change. Offline mode uses locally cached data, which can be expired. Select an analysis format for either mode. Use a live run to produce import text. If snapshots contain private order or inventory data, keep them private. A sync reports exit status 3 if some required feeds fail and status 1 if it cannot complete any work.

A protected sell price can be exported with a slow-sale warning. Add `--withhold-slow` to omit that price. The ordinary partial-result rules then govern the remaining rows.

## Inspect existing orders

```bash
eve-tools market order list --character "Trading Alt"
eve-tools market order check --character "Trading Alt" --target-days 5 --explain
eve-tools market order check --hub amarr --format json
```

`list` shows active buys and sells from the selected logins. `check` recommends **Keep**, **Relist** at a new price, **Sell in Jita**, **Buyback**, or **Review** when it needs more information. The check prices sell orders at supported NPC trade hubs and shows buy orders for monitoring. Omit `--hub` to see orders across locations.

`--target-days` sets your desired clearance time. The order's actual expiry is a separate constraint. `--min-relist-gain 2` requires a gain above 2% for repricing based on proceeds alone. A timing reason can qualify a lower-net reprice. Use `--floor-file PATH` to apply your minimum net price or cost-plus margin to reprices and cancellation sales. Use `--explain` to see estimated proceeds, queue position, and notes for orders that need attention. The explanation stays on stderr, even when the result is JSON.

## Refresh public or private market data

```bash
eve-tools market refresh
eve-tools market refresh --hub amarr --type-id 9832
eve-tools market refresh --hub amarr --force
eve-tools market refresh --include-own-orders --character "Trading Alt"
```

Sell and order checks refresh expired data as needed. Run `market refresh` to check the market books and history already in the cache. Pass a type ID to fetch data for an uncached item. Use `--force` to contact ESI even when a local entry is fresh. ESI can reply that the resource has not changed.

See [the market model](market-model.md) for what the calculations mean and [configuration](configuration.md) for the available settings.
