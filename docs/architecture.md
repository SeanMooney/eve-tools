# Architecture and implementation

The `teim-eve-tools` distribution uses the `teim_eve_tools` Python namespace and requires Python 3.15 or newer. The `eve-tools` command calls `teim_eve_tools.cli.main`. [Packaging configuration](../pyproject.toml)

```mermaid
flowchart LR
	CLI["CLI handlers"] --> Auth["Character selection and SSO"]
	CLI --> Assets["Assets and enrichment"]
	CLI --> Market["Market data and order ownership"]
	CLI --> Pricing["Pricing and order checks"]
	CLI --> Reports["Import and analysis output"]
	Assets --> ESI["ESI HTTP transport"]
	Market --> ESI
	Market --> Cache["SQLite market cache"]
	Market --> Pricing
	CLI --> History["SQLite recommendations and observations"]
```

## Module boundaries

| Area | Modules |
|---|---|
| CLI | [cli.py](../src/teim_eve_tools/cli.py) builds the parser and dispatches to handlers. |
| Authentication | [auth.py](../src/teim_eve_tools/auth.py) handles PKCE and token exchange. [config.py](../src/teim_eve_tools/config.py) stores character logins. |
| Storage locations | [paths.py](../src/teim_eve_tools/paths.py) selects configuration, state, and cache directories for each platform. |
| Assets | [assets.py](../src/teim_eve_tools/assets.py) reads asset pages. [enrich.py](../src/teim_eve_tools/enrich.py) resolves names, locations, and price context. [migrations.py](../src/teim_eve_tools/migrations.py) upgrades saved exports. |
| Transport and caching | [http.py](../src/teim_eve_tools/http.py) handles HTTP and JSON. [data.py](../src/teim_eve_tools/market/data.py) adds market request keys, expiry, revalidation, and pagination. |
| New listings | [sell.py](../src/teim_eve_tools/market/sell.py) assembles market inputs and writes the result. [pricing.py](../src/teim_eve_tools/market/pricing.py) selects protected price candidates and supplies shared fee and demand calculations. [execution.py](../src/teim_eve_tools/market/execution.py) models queue priority, ranged bids, and immediate sale submissions. |
| Orders and refresh | [orders.py](../src/teim_eve_tools/market/orders.py) lists and evaluates active orders. [refresh.py](../src/teim_eve_tools/market/refresh.py) selects resources to revalidate. |
| Ownership and tracking | [tracking.py](../src/teim_eve_tools/market/tracking.py) resolves personal and corporate ownership, records runs, and reconciles order and wallet observations. |

`market.sell` contains shared settings, freight, order normalization, and output helpers. The pricing functions take prepared data and can run without ESI or the CLI.

## Authentication and ownership

The browser login uses a loopback callback, PKCE verifier, and state check. The token registry stores logins by character with an explicit default. A `fasteners` lock on `tokens.lock` serializes reads and updates. A refresh checks expiry inside the lock and holds it through the EVE exchange and atomic replacement of `tokens.json`.

`Ownership` reads each selected character's orders and one feed per selected corporation. If it receives an authorization error for a shared corporation, it can try another selected member. The sell workflow matches known orders by ID before excluding them from public competition. On incomplete ownership, it warns and uses the public book. Existing-order checks withhold sell advice when required ownership data is incomplete.

## New listings and existing orders

For a new listing, `market sell` groups inventory by type, reads regional order books and regional history, and values alternatives after fees and freight. The pricing functions generate candidates, apply price limits, and estimate clearance. The handler then decides which rows qualify for import. It records pricing results separately from whether the import was written.

The calculation uses `Decimal`. Market responses normalize decimal prices consistently on cache reads and network fetches. Reports can carry exact decimal strings. A saved snapshot preserves the market inputs, configuration, and valuation time. Replay checks schema and strategy versions before using those inputs.

For an existing order, `market order check` matches the authenticated order to the public station book. The queue includes cheaper asks and equal-priced asks with earlier or uncertain priority. A reprice queues behind existing asks at the same price. Issuance time and duration determine expiry. Repricing uses the shared price limits and an estimated modification fee. Keeping an order treats the original broker fee as already spent. The check compares net proceeds and clearance against the target and expiry.

Freshness checks follow the data each order uses. An expired local book or history can block that order. Stale Jita data can remove the Jita sale and buyback estimates while fresh local data still supports a Keep recommendation. If the shared ownership feed expires, the checker attempts a refresh before it advises on the orders.

## Storage and freshness

| Store | Data and lifecycle |
|---|---|
| `tokens.json` | Saved grants and default character in the private state directory. |
| `metadata-cache.json` | Asset enrichment metadata with per-entry lifetimes. Private lookups use character-specific keys. |
| `esi.sqlite3` | Market responses keyed by endpoint, parameters, API compatibility date, and credential partition. |
| `history.sqlite3` | Runs, recommendations, order and wallet observations, and attributions. History cleanup uses a rolling 90-day cutoff and runs separately from cache eviction. |
| User-saved snapshots and reports | Replay inputs and analysis. Saved files may contain private order data. |

The market cache reuses a complete response until expiry and sends validators on revalidation. If an expired entry receives a `304 Not Modified` without a usable expiry, the tool retries once without the validator. A forced request can retain the original expiry if ESI returns an unchanged response with no new expiry while the entry is still fresh.

The sell handler rechecks the expiry of required inputs immediately before writing an import to stdout or replacing a named import file. If the check fails, the history entry records that the import was withheld.

A short-lived refresh lease coordinates writers. Before publishing a paginated response, the cache checks page counts, generation timestamps, and duplicate order IDs. The earliest page expiry governs the full response. See [ESI caching guidance](https://developers.eveonline.com/docs/services/esi/best-practices/) for the protocol details.

## Sales observations

Live sell runs and manual sync can collect active orders, order history, and wallet transactions. Transaction identities prevent the same fill from being counted twice. The tracker distinguishes direct from inferred links to a recommendation. For each wallet sale, it checks the observed order version in effect at the sale time for a matching price and known duration. It leaves ambiguous observations unassigned. An order can disappear without a sale, so disappearance alone does not count as a fill.

See the [market model](market-model.md) for the reasoning behind pricing and [CLI design](design.md) for the command contracts.
