# CLI design and coding conventions

The CLI groups commands by what the user works with. `auth` manages saved characters, `assets` works with asset exports, and `market` handles pricing and orders. Register new commands under the appropriate parser in [cli.py](../src/teim_eve_tools/cli.py). Command help must work without configuration, credentials, or network access.

## Command contracts

| Commands | Contract |
|---|---|
| `auth login`, `auth list`, `auth use`, `auth status`, `auth logout` | Manage local logins. Only login opens a browser. List and status show identity and scopes without exposing tokens. |
| `assets export`, `assets enrich`, `assets migrate` | Export, annotate, or upgrade asset data. Enrichment preserves raw fields. Migration upgrades older exports through the version registry. |
| `market sell` | Price an inventory batch. The default format is EVE Multisell import text. Analysis formats and reports include the reasons for each recommendation. |
| `market sell sync` | Read order and wallet observations without an inventory batch. |
| `market order list`, `market order check` | Show active orders. The check estimates clearance and compares actions for an existing sell order. |
| `market refresh` | Revalidate cached market data. `--force` contacts ESI even when a local entry is fresh and uses existing cache validators. |

## Output and exit status

Write the requested result to stdout. In Multisell import mode, write the canonical item name, one space, and the plain decimal unit price on each line. Send warnings, progress, and explanations to stderr. Keep these rules for pipes, explicit `-` streams, and named output files.

Validate the sell batch before writing. Replace a named output atomically after validation so a blocked run can preserve an existing file. Keep the pricing recommendation separate from the decision to export it. Buyback and Jita sale recommendations belong in reports or diagnostics.

| Sell exit status | Meaning |
|---|---|
| `0` | Full result. Warnings can still be present. |
| `1` | System or required data failure. |
| `2` | Invalid input or configuration, or pricing restrictions blocked the batch. |
| `3` | Partial result. Apply the documented Amarr exception for missing alternatives as well as `--allow-partial`. |

For `market order check` and `market refresh`, status 3 can mean partial data or access. See the [command guide](commands.md) for user workflows.

## Settings and permissions

Use the existing settings resolver. Profiles select the hub and saved characters. Shared settings control prices, fees, and freight. Apply explicit command-line options last. Keep fractional rates distinct from percentage points. For example, `sales_tax = 0.021` and `--min-relist-gain 2` mean 2.1% and 2% respectively.

Request the read scopes needed for the task. Asset and trading logins use separate scope sets. Scope private market requests and cache entries to the authorized character. Keep credentials out of logs, reports, fixtures, and snapshots. Users carry out order recommendations in EVE.

## Coding conventions

- Reuse the repository's config, HTTP, cache, and output helpers when they fit. Keep terminal formatting and network access outside the pricing calculations.
- Use `Decimal` for ISK, fee rates, thresholds, and rounding. Label whether a value applies per unit, per shipment, or per batch. Add separators and display rounding only in human-readable output.
- Pass valuation time into calculations that depend on dates or expiry. Use complete UTC dates for historical windows.
- Preserve the difference between zero, unknown, and incomplete. For example, missing ownership data does not establish that the user has zero outstanding orders. Compare proceeds for matching quantities.
- Report which input failed. Stale Jita data can remove a comparison while fresh local data still supports a Keep recommendation.
- Test observable changes where they enter the CLI. Keep the v2 regression cases. Use a fixed clock and mocked ESI responses to test expiry, pagination, and ownership.
- Read expected text fixtures with UTF-8 and universal newlines so checkout settings can use LF or CRLF. For byte-level tests, construct the expected bytes explicitly or pin the fixture's line endings in `.gitattributes`.
- Register cleanup when you acquire a resource. Use context managers for scoped resources, `fixtures.TempDir` for test directories, and `self.enterContext()` or `self.addCleanup()` for resources owned by the test case.

Use the [architecture guide](architecture.md) to trace an implementation. Update [commands](commands.md), [configuration](configuration.md), or the [market model](market-model.md) when the corresponding behavior changes.
