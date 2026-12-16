# Configuration

## Application setup

Register an application that supports Authorization Code with PKCE. Set the callback to `http://127.0.0.1:8765/callback`. If you pass a different `--port`, register the callback for that port. The client uses a client ID without a client secret. [EVE Developers portal](https://developers.eveonline.com/applications)

The client ID lookup checks `--client-id` first, then the exported `EVE_CLIENT_ID` variable, then `.env` in the current directory. Set `EVE_CLIENT_ID=...` in that file. Use `--no-browser` to print the sign-in link without launching a browser.

| Login mode | Read-only scopes to enable |
|---|---|
| `eve-tools auth login` | `esi-assets.read_assets.v1`, `esi-universe.read_structures.v1` |
| `eve-tools auth login --trading` | `esi-markets.read_character_orders.v1`, `esi-markets.read_corporation_orders.v1`, `esi-wallet.read_character_wallet.v1`, `esi-wallet.read_corporation_wallets.v1` |

If you change scopes in the portal, authorize the affected character again. Each login replaces that character's grant. If your main handles assets and an alt handles trade, authorize each with the matching command. Check a saved grant with `eve-tools auth status --character "Trading Alt"`. Corporation data access also depends on the character's roles.

## Files and directories

| Platform | Configuration | State | Cache |
|---|---|---|---|
| Linux | `~/.config/eve-tools` | `~/.local/state/eve-tools` | `~/.cache/eve-tools` |
| macOS | `~/Library/Application Support/eve-tools` | `~/Library/Application Support/eve-tools` | `~/Library/Caches/eve-tools` |
| Windows | `%APPDATA%\eve-tools` | `%LOCALAPPDATA%\eve-tools\State` | `%LOCALAPPDATA%\eve-tools\Cache` |

On Linux, use absolute paths in `XDG_CONFIG_HOME`, `XDG_STATE_HOME`, and `XDG_CACHE_HOME` to change the base directories. On any platform, `EVE_TOOLS_CONFIG_DIR` overrides the settings directory for `multisell.toml`.

The state directory holds saved logins in `tokens.json` and recommendations and sales observations in `history.sqlite3`. Keep saved tokens private because they grant access to EVE data. Recommendation history retains 90 days. The cache directory holds `metadata-cache.json` and `esi.sqlite3`. Reports, snapshots, and exports use the paths you specify.

## Selling profiles

The tool applies built-in defaults, shared settings, the selected profile, and explicit command-line options in that order. Use `--config PATH` to read a different TOML file. Snapshot replay starts with the recorded settings. The tool rejects unknown settings in the pricing tables so a misspelled fee cannot silently leave the default in effect.

A profile selects the hub and, optionally, characters. Amarr is the default hub. Built-in hub names are `amarr`, `jita`, `dodixie`, `rens` and `hek`. Without a character selection, commands that need one use the default saved login. An explicit `--character` list replaces the profile list.

```toml
[profiles.amarr]
hub = "amarr"
characters = ["Trading Alt"]

[profiles.hek]
hub = "hek"
characters = ["Trading Alt", "Second Trader"]
```

For order commands, `--profile` selects the saved logins. Use an explicit `--hub` to filter the displayed orders to one trade hub.

## Shared pricing settings

Put these keys directly under `[multisell]`. Fee rates and shares are fractions, so `0.021` represents 2.1%. Settings ending in `_pct` are percentage points, so `2` represents 2%.

| Setting | Default | What it affects |
|---|---:|---|
| `horizon_days` | 7 | Turnover target for new listings. |
| `recent_days` | 7 | Calendar days for recent price and volume, independent of the clearance target. Set at least three. |
| `history_days` | 30 | Longer window for historical price variability and anomaly checks. |
| `demand_share` | 0.25 | Share of regional volume used for the balanced clearance estimate. The supported range is 0.10 to 0.50. |
| `sales_tax` | 0.075 | Estimated sales tax for the selling hub. |
| `broker_fee` | 0.03 | Estimated new-listing broker rate and base rate for order modifications. |
| `jita_sales_tax` | 0.075 | Optional dedicated sales tax for comparison sales in Jita. This overrides the Jita station rate for those comparisons. |
| `buyback_rate` | 0.90 | Estimated corporation buyback as a fraction of the highest eligible Jita bid. |
| `undervalue_threshold` | 0.10 | Discount allowed below the lower of the recent median and the local depth anchor. |
| `min_margin` | 0 | Required return on any unit cost supplied in a floor file. |
| `allow_slow_sale` | true | Export protected prices above the clearance target with a warning. Set false or use `--withhold-slow` to omit them. |
| `allow_partial` | false | Allow eligible import rows when other rows fail pricing. |
| `allow_optimistic` | false | Allow the separately labelled optimistic demand fallback for new listings. |
| `order_target_days` | Pricing horizon | Clearance target for checking existing orders, independent of actual expiry. |
| `relist_minimum_gain_pct` | 2 | Net gain a reprice must exceed when pursuing higher proceeds alone. |
| `relist_discount` | Unset | Effective discount for order modifications. The check uses the 50% base discount if unset and reports the assumption. |
| `wallet_divisions` | 1 through 7 | Corporation wallet divisions checked during sales tracking, subject to access. |

With your trading character, read sales tax and broker fee in the sell order window at the station. For the relist discount, start at 50% and add six percentage points per trained level of Advanced Broker Relations. For example, level IV gives 74%, so put `relist_discount = 0.74` under `[multisell]`. [CCP’s Advanced Broker Relations update](https://www.eveonline.com/news/view/the-grand-heist-now-live).

Use the effective rates shown in EVE. The default assumes an unskilled seller at an NPC station. Set a station rate under `[multisell.fees_by_hub.amarr]` or the table for another supported hub. A station rate overrides the corresponding shared rate. A CLI fee option overrides the seller's rate for that run. Use `market order check --target-days 5 --min-relist-gain 2 --relist-discount 0.60` to adjust the timing and modification assumptions for one check.

To set the balanced share by hub, put entries such as `amarr = 0.20` under `[multisell.demand_share_by_hub]`. Use numeric type IDs as keys under `[multisell.demand_share_by_item]` to override the hub share for specific items. A one-run `market sell --demand-share` takes precedence. The estimates use the same seven-day history by default. Change it with `--recent-days`.

### Guardrails and importer assumptions

All five price guards default to enabled. Set a guard to `false` to disable it. The bid-crossing check and explicit net or cost-plus limits remain active.

```toml
[multisell.guardrails]
local_depth = true
historical = true
arbitrage = true
economic_floor = true
undervaluation = true

[multisell.arbitrage]
reference_hub = "jita"
allowable_profit_pct = 3.5
importer_sales_tax = 0.075
importer_broker_fee = 0.03
importer_horizon_days = 7
importer_min_profit_isk = 10000000
fast_pressure = 0.02
slow_pressure = 0.25
minimum_importer_margin = 0
```

`allowable_profit_pct` describes the maximum modeled importer return at low stock pressure. The allowance tapers between `fast_pressure` and `slow_pressure`. `minimum_importer_margin` is a fraction. The importer's fees are separate from yours. Optional keys include `importer_acquisition_fee_rate` and `max_reference_premium`, both fractions. The latter adds an upper limit relative to the reference acquisition price.

A smaller importer lot must meet the percentage return and earn at least `importer_min_profit_isk` in total after acquisition, freight, and selling fees. It must also clear within `importer_horizon_days`, which sets the demand window for stock pressure.

To disable the importer ceiling, set `arbitrage = false` under `[multisell.guardrails]`. Legacy `advisory` and `off` mode values are rejected. `market sell --arbitrage-mode hard` re-enables it for one run.

### Freight

```toml
[multisell]
default_hauling_cost = 52000000
max_volume_m3 = 62500
standard_collateral = 1500000000

[multisell.hauling_cost_by_hub]
# Optional example override in ISK per trip
# hek = 40000000
```

The default charges 52 million ISK per 62,500 m³ DST trip. A seller hauling to Jita pays for whole trips. Stock already at Jita needs no trip. The importer model assumes full loads and charges for the space each item uses. To override that assumption, set either `importer_hauling_cost` for a full load or `importer_hauling_cost_per_m3` for a direct rate in `[multisell.arbitrage]`. If you configured `[multisell.jumps_to_jita]`, the tool still uses per-warp estimates for those hubs. A flat per-hub override takes precedence.

### Supply your own prices or orders

Set `floor_file` under `[multisell]` or pass `--floor-file PATH` to `market sell` or `market order check`. Key the JSON object by exact item name or type ID. Enter amounts in ISK per unit. A bare amount is an explicit net floor. An object can contain `net_floor`, `unit_cost` and a quoted `buyback_net`. Use strings to preserve exact decimals.

```json
{
  "Coolant": {"unit_cost": "8300", "net_floor": "8500"},
  "Water": {"buyback_net": "421.83"}
}
```

If you prefer supplying known orders instead of live authentication for a sell run, use `--own-orders-file PATH`. The file accepts a JSON array of records with `order_id`. Include `type_id`, `location_id`, `is_buy_order` and `volume_remain` when available so the tool can cross-check them. To specify freshness, wrap the array in a JSON object under `orders`. Add ISO 8601 timestamps in `observed` and `expires`. Order listing and checking use the saved EVE logins.

See [commands](commands.md) for examples and the [market model](market-model.md) for how these settings affect recommendations.
