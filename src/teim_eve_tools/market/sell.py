import csv
import io
import json
import re
import sqlite3
import sys
import time
import tomllib
from datetime import datetime, timezone
from decimal import Decimal as D, DecimalException, ROUND_CEILING
from pathlib import Path

from ..errors import EveToolsError
from ..output import atomic_text_writer
from ..paths import cache_dir, config_dir, state_dir
from .data import HUBS, Market, database, market_key
from .execution import liquidation, market_bids, order_market_quantity, resolve_bid_ranges
from .pricing import (
    DEFAULT_GUARDRAILS, NPC_BROKER_FEE, NPC_SALES_TAX, clearance, demand_scenarios, executable,
    history_summary, demand_evidence, importer_model, listing_fee, recommend, repricing_fee,
)
from .tracking import History, Ownership, epoch


DEFAULTS = dict(hub="amarr", horizon=7, recent_days=7, history_days=30, demand_share=D(".25"),
                sales_tax=NPC_SALES_TAX, broker_fee=NPC_BROKER_FEE, jita_sales_tax=NPC_SALES_TAX,
                fees_by_hub={}, demand_share_by_hub={}, demand_share_by_item={},
                undervalue_threshold=D(".10"), buyback_rate=D(".90"), arbitrage_mode="hard",
                allow_optimistic=False, allow_slow_sale=True, allow_partial=False, isk_per_warp=1500000, minimum_charge=4500000,
                max_volume_m3=62500, standard_collateral=1500000000, jumps_to_jita={},
                default_hauling_cost=D(52000000), hauling_cost_by_hub={}, importer_hauling_cost=None,
                guardrails=DEFAULT_GUARDRAILS,
                wallet_divisions=list(range(1, 8)), fast_pressure=D(".02"), slow_pressure=D(".25"),
                minimum_importer_margin=D(0), maximum_importer_margin=D(".035"),
                importer_acquisition_fee_rate=D(0), importer_hauling_cost_per_m3=None,
                importer_sales_tax=NPC_SALES_TAX, importer_broker_fee=NPC_BROKER_FEE, max_reference_premium=None,
                importer_horizon_days=7, importer_min_profit_isk=D(10000000),
                floor_file=None, min_margin=D(0), compare_hub=None, reference_hub="jita",
                relist_discount=None, relist_minimum_gain_pct=D(2), order_target_days=None, characters=[])
STRATEGY_VERSION = 4
ARBITRAGE_SETTINGS = {
    "mode", "allowable_profit_pct", "reference_hub", "reference_price", "category_overrides",
    "fast_pressure", "slow_pressure", "minimum_importer_margin", "maximum_importer_margin",
    "importer_acquisition_fee_rate", "importer_hauling_cost", "importer_hauling_cost_per_m3",
    "importer_sales_tax", "importer_broker_fee", "max_reference_premium",
    "importer_horizon_days", "importer_min_profit_isk",
}


def add_parser(commands):
    parser = commands.add_parser("sell", help="recommend read-only EVE Multisell prices")
    parser.add_argument("action", choices=("sync",), nargs="?")
    for option in ("input", "output", "report", "save-snapshot", "snapshot", "own-orders-file", "config",
                   "floor-file"):
        parser.add_argument("--" + option, type=Path)
    parser.add_argument("--profile", help="selling hub and saved characters (default profile: amarr)")
    parser.add_argument("--character", dest="characters", action="append",
                        help="include this saved character by name or ID (repeat for multiple characters)")
    parser.add_argument("--format", choices=("import", "table", "json", "csv"), default="import")
    for field in ("hub", "compare-hub", "reference-hub"):
        parser.add_argument("--" + field, choices=HUBS)
    parser.add_argument("--arbitrage-mode", choices=("hard",), help="enable the cross-hub ceiling for this run")
    for option in ("horizon", "recent-days", "history-days"):
        parser.add_argument("--" + option, type=int)
    for option in ("demand-share", "sales-tax", "broker-fee", "min-margin"):
        parser.add_argument("--" + option, type=D)
    for option in ("allow-optimistic", "allow-partial", "public-only", "offline", "explain"):
        parser.add_argument("--" + option, action="store_true", default=None)
    parser.add_argument("--withhold-slow", dest="allow_slow_sale", action="store_false", default=None)


def settings_for(args, snapshot=None):
    if snapshot:
        settings = {**DEFAULTS, **snapshot["settings"]}
        if "recent_days" not in snapshot["settings"]:
            settings["recent_days"] = min(settings["history_days"], max(3, settings["horizon"]))
        settings.setdefault("configured_rates", sorted(snapshot["settings"].keys() & {
            "sales_tax", "broker_fee", "jita_sales_tax", "importer_sales_tax", "importer_broker_fee",
        }))
    else:
        path = args.config or config_dir() / "multisell.toml"
        config = tomllib.loads(path.read_text(encoding="utf-8"), parse_float=D) if args.config or path.exists() else {}
        profiles = config.get("profiles", {})
        name = args.profile or "amarr"
        if name not in HUBS and name not in profiles:
            raise ValueError(f"Unknown profile {name!r}")
        profile = dict(profiles.get(name, {}))
        unexpected = sorted(profile.keys() - {"hub", "character", "characters"})
        if unexpected:
            fields = ", ".join(unexpected)
            raise ValueError(f"Profile {name!r} contains unsupported settings: {fields}. "
                             "Configure pricing under [multisell] or [multisell.arbitrage].")
        policy = dict(config.get("multisell", {}))
        arbitrage = dict(policy.pop("arbitrage", {}))
        for table, supplied, supported in (
            ("multisell", policy, DEFAULTS.keys() | {"horizon_days", "strategy", "character", "category_overrides"}),
            ("multisell.arbitrage", arbitrage, ARBITRAGE_SETTINGS),
        ):
            unknown = supplied.keys() - supported
            if unknown:
                raise ValueError(f"Unknown settings in [{table}]: {', '.join(sorted(unknown))}")
        if "allowable_profit_pct" in arbitrage:
            if "maximum_importer_margin" in arbitrage or "maximum_importer_margin" in policy:
                raise ValueError("Configure only one importer profit limit")
            arbitrage["maximum_importer_margin"] = D(arbitrage.pop("allowable_profit_pct")) / 100
        if "mode" in arbitrage:
            arbitrage["arbitrage_mode"] = arbitrage.pop("mode")
        if arbitrage.pop("reference_price", "depth_weighted_sell") != "depth_weighted_sell":
            raise ValueError("Arbitrage reference_price must be depth_weighted_sell")
        settings = {**DEFAULTS, **policy, **arbitrage}
        settings["configured_rates"] = sorted((policy.keys() | arbitrage.keys()) & {
            "sales_tax", "broker_fee", "jita_sales_tax", "importer_sales_tax", "importer_broker_fee",
        })
        if "horizon_days" in policy:
            settings["horizon"] = settings.pop("horizon_days")
        if args.profile is not None and name in HUBS:
            settings["hub"] = name
        settings.update(profile)
        if "character" in settings:
            character = settings.pop("character")
            if "characters" not in profile:
                settings["characters"] = character
        if isinstance(settings["characters"], (str, int)):
            settings["characters"] = [settings["characters"]]

    overrides = dict(settings.get("rate_and_share_overrides", {}))
    for key in DEFAULTS:
        value = getattr(args, key, None)
        if value is not None:
            settings[key] = value
            if key in {"sales_tax", "broker_fee", "demand_share"}:
                overrides[key] = value
        if isinstance(DEFAULTS[key], D) or key in ("undervalue_threshold", "max_reference_premium", "relist_discount",
                                                     "importer_hauling_cost", "importer_hauling_cost_per_m3", "order_target_days"):
            if settings[key] is not None:
                settings[key] = D(settings[key])
                if not settings[key].is_finite() or settings[key] < 0:
                    raise ValueError(f"Invalid {key}")
    if settings["order_target_days"] is not None and settings["order_target_days"] <= 0:
        raise ValueError("Order clearance target must be greater than zero days")
    settings["rate_and_share_overrides"] = {key: D(value) for key, value in overrides.items()}
    legacy = snapshot and snapshot.get("strategy_version") == 3
    recent_minimum, history_minimum = (1, 1) if legacy else (3, 7)
    if (not recent_minimum <= settings["recent_days"] <= settings["history_days"]
            or settings["history_days"] < history_minimum or settings["horizon"] < 1):
        raise ValueError("Require a positive target, at least three recent days, and at least seven historical days")
    if not isinstance(settings["importer_horizon_days"], int) or settings["importer_horizon_days"] < 1:
        raise ValueError("Importer clearance horizon must be a positive number of days")
    if type(settings["allow_slow_sale"]) is not bool:
        raise ValueError("allow_slow_sale must be true or false")
    if not D(".10") <= settings["demand_share"] <= D(".50"):
        raise ValueError("Invalid demand share (expected 0.10–0.50)")
    fees = {}
    if not isinstance(settings["fees_by_hub"], dict):
        raise ValueError("fees_by_hub must be a table of hub rates")
    for hub, configured in settings["fees_by_hub"].items():
        if hub not in HUBS or not isinstance(configured, dict) or configured.keys() - {"sales_tax", "broker_fee"}:
            raise ValueError(f"Unknown station or fee in fees_by_hub.{hub}")
        rates = {name: D(value) for name, value in configured.items()}
        if any(not rate.is_finite() or not 0 <= rate < 1 for rate in rates.values()):
            raise ValueError(f"Invalid rates in fees_by_hub.{hub}")
        fees[hub] = rates
    settings["fees_by_hub"] = fees
    for key in ("demand_share_by_hub", "demand_share_by_item"):
        if not isinstance(settings[key], dict):
            raise ValueError(f"{key} must be a table of demand shares")
        mapping = {name: D(value) for name, value in settings[key].items()}
        if any((name not in HUBS if key.endswith("hub") else not name.isascii() or not name.isdecimal() or int(name) < 1)
               or not value.is_finite() or not D(".10") <= value <= D(".50") for name, value in mapping.items()):
            raise ValueError(f"Invalid entry in {key}")
        settings[key] = mapping
    for tax, broker in (("sales_tax", "broker_fee"), ("importer_sales_tax", "importer_broker_fee")):
        if settings[tax] + settings[broker] >= 1:
            raise ValueError("Combined fees must be below 100%")
    for hub in fees:
        rates, _ = fees_for(settings, hub)
        if rates["sales_tax"] + rates["broker_fee"] >= 1:
            raise ValueError(f"Combined fees at {hub} must be below 100%")
    if (settings["jita_sales_tax"] >= 1 or settings["buyback_rate"] > 1
        or settings["undervalue_threshold"] is None or settings["undervalue_threshold"] >= 1
        or settings["relist_discount"] is not None and settings["relist_discount"] > 1
        or settings["fast_pressure"] >= settings["slow_pressure"]
        or settings["maximum_importer_margin"] < settings["minimum_importer_margin"]):
        raise ValueError("Invalid buyback, undervaluation or importer parameters")
    if not isinstance(settings["characters"], list) or not all(
        type(character) is int and character > 0 or isinstance(character, str) and character.strip()
        for character in settings["characters"]
    ):
        raise ValueError("characters must be a list of saved character names or IDs")
    if settings.pop("strategy", "robust") != "robust":
        raise ValueError("Only robust v2 pricing is supported")
    if settings["hub"] not in HUBS or settings["reference_hub"] not in HUBS:
        raise ValueError("Invalid selling or reference hub")
    configured_guards = settings["guardrails"]
    if not isinstance(configured_guards, dict) or any(
        name not in DEFAULT_GUARDRAILS or type(enabled) is not bool for name, enabled in configured_guards.items()
    ):
        raise ValueError("Guardrail switches must use known names and true or false")
    settings["guardrails"] = {**DEFAULT_GUARDRAILS, **configured_guards}
    if getattr(args, "arbitrage_mode", None) == "hard":
        settings["guardrails"]["arbitrage"] = True
    capacity = D(settings["max_volume_m3"])
    if not capacity.is_finite() or capacity <= 0:
        raise ValueError("DST capacity must be positive")
    settings["max_volume_m3"] = capacity
    for hub, amount in settings["hauling_cost_by_hub"].items():
        amount = D(amount)
        if hub not in HUBS or not amount.is_finite() or amount < 0:
            raise ValueError(f"Invalid hauling cost for {hub!r}")
    if settings["importer_hauling_cost"] is not None and settings["importer_hauling_cost_per_m3"] is not None:
        raise ValueError("Configure either a flat importer hauling cost or a rate per cubic metre")
    if settings["arbitrage_mode"] != "hard" or any(
        mode != "hard" for mode in settings.pop("category_overrides", {}).values()
    ):
        raise ValueError("Use [multisell.guardrails] arbitrage = false to disable the ceiling. Remove advisory or off modes.")
    if settings["guardrails"]["arbitrage"] and settings["hub"] == settings["reference_hub"] != "jita":
        raise ValueError("Choose a reference hub distinct from the selling hub")
    return settings


def fees_for(settings, hub):
    station = settings["fees_by_hub"].get(hub, {})
    overrides = settings.get("rate_and_share_overrides", {})
    configured = settings.get("configured_rates", ())
    rates, sources = {}, {}
    for name in ("sales_tax", "broker_fee"):
        precedence = ((overrides, "command_line"), (station, "station"), (settings, "configured_global"))
        rates[name], sources[name] = next((values[name], source) for values, source in precedence if name in values)
        if sources[name] == "configured_global" and name not in configured:
            sources[name] = "npc_default"
    return rates, sources


def jita_tax_for(settings):
    if "jita_sales_tax" in settings.get("configured_rates", ()):
        return settings["jita_sales_tax"]
    station = settings["fees_by_hub"].get("jita", {})
    if "sales_tax" in station:
        return station["sales_tax"]
    return settings["jita_sales_tax"]


def demand_for(settings, hub, ident):
    for mapping, key, source in (
        (settings.get("rate_and_share_overrides", {}), "demand_share", "command_line"),
        (settings["demand_share_by_item"], str(ident), "item"),
        (settings["demand_share_by_hub"], hub, "hub"),
    ):
        if key in mapping:
            return mapping[key], source
    return settings["demand_share"], "global"


def item_floor(floors, ident, name, margin):
    quote = (floors or {}).get(str(ident), (floors or {}).get(name, {}))
    if not isinstance(quote, dict):
        quote = {"net_floor": quote}
    limits = {}
    for key, label, factor in (
        ("net_floor", "Configured net floor", D(1)), ("unit_cost", "Cost and minimum margin", 1 + margin),
    ):
        if quote.get(key) is not None:
            amount = D(quote[key])
            if not amount.is_finite() or amount < 0:
                raise ValueError(f"Invalid {key} for {name}")
            limits[label] = amount * factor
    source = max(limits, key=limits.get, default=None)
    return limits.get(source), source, quote


def read_floors(path):
    floors = json.loads(Path(path).read_text(encoding="utf-8"), parse_float=D) if path else {}
    if not isinstance(floors, dict):
        raise ValueError("Floor file must map item names or type IDs to their limits")
    return floors


def inventory(text):
    rows = {}
    for number, line in enumerate(text.removeprefix("\ufeff").splitlines(), 1):
        if not line.strip():
            continue
        parts = line.split("\t")
        if len(parts) != 2 or not parts[0].strip():
            raise ValueError(f"Inventory line {number}: expected item name, tab and positive integer quantity")
        name, amount = (part.strip() for part in parts)
        if not re.fullmatch(r"(?:[0-9]+|[1-9][0-9]{0,2}(?:,[0-9]{3})+)", amount):
            raise ValueError(f"Inventory line {number}: expected a positive integer such as 15360 or 15,360")
        quantity = int(amount.replace(",", ""))
        if not quantity:
            raise ValueError(f"Inventory line {number}: quantity must be positive")
        rows[name] = rows.get(name, 0) + quantity
    if not rows:
        raise ValueError("Inventory is empty")
    return rows


def fetch_orders(market, hub, type_id):
    return market.get(f"/markets/{HUBS[hub][0]}/orders/", params={"type_id": type_id, "order_type": "all"},
                      paginated=True)


def optional_order_books(items, settings):
    hub = settings["hub"]
    required = {hub}
    if settings["guardrails"]["arbitrage"]:
        required.add(settings["reference_hub"])
    if hub == "amarr" and settings["guardrails"]["economic_floor"]:
        required.add("jita")
    for item in items:
        for comparison in item["books"].keys() - required:
            route = f"/markets/{HUBS[comparison][0]}/orders/"
            params = {"type_id": item["type_id"], "order_type": "all"}
            yield item, comparison, market_key(route, params)


def omit_expired_comparisons(items, sources, settings, now):
    skipped = set()
    for item, comparison, key in optional_order_books(items, settings):
        source = sources.get(key)
        if source and source["expires"] <= now:
            skipped.add(key)
            source["stale"] = True
            item["books"].pop(comparison)
            item.setdefault("errors", {})[comparison] = "Comparison quote expired before export"
    return skipped


def own_file(path, now):
    data = json.loads(path.read_text(encoding="utf-8"))
    rows = data.get("orders") if isinstance(data, dict) else data
    if isinstance(data, dict) and (epoch(data["expires"]) <= now or epoch(data["observed"]) > now):
        raise ValueError("Supplied order file is expired or dated in the future")
    if not isinstance(rows, list) or not all(isinstance(row, dict) and "order_id" in row for row in rows):
        raise ValueError("Expected a JSON array of order records with order_id")
    return {"file": rows}


def collect(market, rows, settings):
    types = market.resolve(rows)
    grouped = {}
    for name, quantity in rows.items():
        ident = types.get(name.casefold())
        if ident is None:
            raise ValueError(f"Unknown inventory type {name!r}")
        grouped[ident] = grouped.get(ident, 0) + quantity
    hub, reference = settings["hub"], settings["reference_hub"]
    region = HUBS[hub][0]
    items = []
    distances = {}
    for ident, quantity in grouped.items():
        info = market.get(f"/universe/types/{ident}/", static=True)
        if "market_group_id" not in info:
            raise ValueError(f"Type {info['name']} is not marketable")
        item = dict(type_id=ident, quantity=quantity, info=info, books={}, bid_ranges={})
        for place in dict.fromkeys(filter(None, (hub, "jita" if hub != "jita" else None,
                            reference if hub != reference and settings["guardrails"]["arbitrage"] else None,
                            settings["compare_hub"]))):
            try:
                item["books"][place] = fetch_orders(market, place, ident)
                if place in (hub, "jita", settings["compare_hub"]):
                    item["bid_ranges"][place] = resolve_bid_ranges(market, place, item["books"][place], distances)
            except EveToolsError as exc:
                item.setdefault("errors", {})[place] = str(exc)
        try:
            item["history"] = market.get(f"/markets/{region}/history/", params={"type_id": ident})
        except EveToolsError as exc:
            item.setdefault("errors", {})["history"] = str(exc)
        items.append(item)
    return items


def visible(rows, station, own):
    return [r for r in rows if r["location_id"] == station and r["order_id"] not in own
            and r["volume_remain"] > 0 and D(r["price"]) > 0]


def bids(rows):
    return sorted(((D(r["price"]), r["volume_remain"], r.get("min_volume", 1))
                   for r in rows if r.get("is_buy_order", False)), reverse=True)


def asks(rows):
    grouped = {}
    for row in rows:
        if not row.get("is_buy_order", False):
            price = D(row["price"])
            grouped[price] = grouped.get(price, 0) + row["volume_remain"]
    return sorted(grouped.items())


def item_volume(item):
    return D(item["info"].get("packaged_volume") or 0)


def route_hauling_cost(hub, settings):
    if hub in settings["hauling_cost_by_hub"]:
        return D(settings["hauling_cost_by_hub"][hub])
    if hub == "jita":
        return D(0)
    jumps = settings["jumps_to_jita"].get(hub)
    if jumps is not None:
        return D(max(settings["minimum_charge"], (jumps + 1) * settings["isk_per_warp"]))
    return settings["default_hauling_cost"]


def dst_trips(volume, settings):
    return int((D(volume) / settings["max_volume_m3"]).to_integral_value(rounding=ROUND_CEILING))


def freight_for(items, settings):
    volume = sum(item_volume(item) * item["quantity"] for item in items)
    if settings["hub"] == "jita":
        return D(0), volume
    if any(not 0 < item_volume(item) <= settings["max_volume_m3"] for item in items):
        return None, volume
    collateral = D(0)
    for item in items:
        book = item["books"].get(settings["hub"], [])
        levels = asks(visible(book, HUBS[settings["hub"]][1], set()))
        replacement, _ = executable([(p, q, 1) for p, q in levels], item["quantity"])
        if replacement is None:
            return None, volume
        collateral += replacement * item["quantity"]
    trips = dst_trips(volume, settings)
    if collateral > settings["standard_collateral"] * trips:
        return None, volume
    return trips * route_hauling_cost(settings["hub"], settings), volume


def order_advice(orders, book, history, target, new_quantity, valued, settings, explicit_floor):
    if not history or not history["volume"]:
        return
    demand = demand_scenarios(history, settings)
    for order in orders:
        price, quantity = D(order["price"]), order["quantity"]
        ahead, newer = order_market_quantity(book, price, exclude_id=order["order_id"], issued_at=order["issued"])
        current = clearance(quantity + ahead, demand)
        position = clearance(quantity + ahead + (new_quantity if target is not None and target < price else 0), demand)
        remaining = max(D(0), D(order["expires"] - valued) / 86400) if order["expires"] else None
        deadline = min(settings["horizon"], remaining) if remaining is not None else settings["horizon"]
        days = current["balanced_days"]
        keep_net = price * quantity * (1 - settings["sales_tax"])
        order.update(estimated_days=days, remaining_days=remaining, ahead=ahead, newer_ahead=newer,
                     clearance=current, position_clearance=position,
                     expiry_risk=remaining is not None and position["balanced_days"] > remaining,
                     below_explicit_floor=explicit_floor is not None and keep_net < explicit_floor * quantity)
        if days <= deadline:
            order.update(action="KEEP", reason="WITHIN_HORIZON")
            continue
        if target is None or settings["relist_discount"] is None or target == price or remaining is None:
            order["reason"] = "RELIST_INPUT_UNAVAILABLE"
            continue
        target_ahead, _ = order_market_quantity(book, target, exclude_id=order["order_id"])
        target_days = (quantity + target_ahead + new_quantity) / demand["balanced"]
        charge = repricing_fee(price, target, quantity, settings)
        net = quantity * target * (1 - settings["sales_tax"]) - charge
        order.update(target_price=target, target_days=target_days, estimated_relist_charge=charge,
                     net_change_if_both_fill=net - keep_net)
        if explicit_floor is not None and net < explicit_floor * quantity:
            order["reason"] = "EXPLICIT_NET_FLOOR"
        elif target_days <= deadline and net > keep_net:
            order.update(action="REPRICE", reason="RELIST_IMPROVES_NET_AND_TIME")
        else:
            order["reason"] = "RELIST_TRADEOFF"


def order_ownership(item, owned, station, file_owned):
    ident = item["type_id"]
    public_orders = {r["order_id"]: r for book in item["books"].values() for r in book}
    relevant = {i: order for i, order in owned.items() if order.get("type_id") in (ident, None)}
    mismatch = any(
        key in public_orders and any(order.get(field, public_orders[key].get(field, False)) != public_orders[key].get(field, False)
            for field in ("type_id", "location_id", "is_buy_order", "volume_remain"))
        or not file_owned and key not in public_orders and order.get("location_id") == station
        for key, order in relevant.items()
    )
    if mismatch:
        relevant = {}
    verified = {key: public_orders[key] for key in relevant if key in public_orders}
    outstanding = [order for order in verified.values()
                   if order["location_id"] == station and not order.get("is_buy_order", False)]
    return verified, outstanding, mismatch


def importer_positions(items, ownership, settings):
    reference_station = HUBS[settings["reference_hub"]][1]
    quotes = {}
    volume = D(0)
    for item in items:
        ident = item["type_id"]
        verified, outstanding, _ = ownership[ident]
        own_levels = item["existing_levels"] if "existing_levels" in item else asks(outstanding)
        quantity = item["quantity"] + sum(units for _, units in own_levels)
        reference = asks(visible(item["books"].get(settings["reference_hub"], []), reference_station, verified))
        acquisition, covered = executable([(p, q, 1) for p, q in reference], quantity)
        quotes[ident] = (acquisition, covered)
        if 0 < item_volume(item) <= settings["max_volume_m3"]:
            volume += item_volume(item) * covered
    full_load_cost = settings["importer_hauling_cost"]
    if full_load_cost is None:
        full_load_cost = route_hauling_cost(settings["hub"], settings)
    capacity = settings["max_volume_m3"]
    rate = settings["importer_hauling_cost_per_m3"]
    if rate is None:
        rate = full_load_cost / capacity
    loads = dst_trips(volume, settings)
    return quotes, dict(importer_shipment_m3=volume, importer_shipment_freight=rate * volume,
                        importer_freight_per_m3=rate, importer_full_load_cost=rate * capacity,
                        importer_dst_loads=loads, importer_remaining_m3=loads * capacity - volume)


PROCEEDS_COMPARISONS = (
    ("Local bids", "immediate_net", "vs_immediate_pct"),
    ("Jita", "jita_sale_net", "vs_jita_pct"),
    ("Buyback", "buyback_total", "vs_buyback_pct"),
)


def importer_lots(item, verified, total, book, daily, settings, per_unit, covered):
    reference_hub = settings["reference_hub"]
    reference = asks(visible(item["books"].get(reference_hub, []), HUBS[reference_hub][1], verified))
    source = [(price, quantity, 1) for price, quantity in reference]
    load = int(settings["max_volume_m3"] / item_volume(item))
    sizes = {total, min(total, covered), min(total, load), total // 2, total // 4}
    lots = []
    for quantity in sorted(sizes - {0}, reverse=True):
        acquisition, depth = executable(source, quantity)
        lot = dict(quantity=quantity, source_covered=depth, acquisition=acquisition, credible=False)
        lots.append(lot)
        if acquisition is None:
            continue
        full = quantity == total
        profit = D(0) if full else settings["importer_min_profit_isk"]
        exposure = D(quantity) / (daily * settings["importer_horizon_days"])
        model = importer_model(acquisition, exposure, settings, per_unit,
                               quantity=quantity)
        cap = model["arbitrage_cap"]
        ahead = sum(q for price, q in book if price <= cap)
        days = (quantity + ahead) / daily
        gross = cap * quantity
        net = gross * (1 - settings["importer_sales_tax"]) - listing_fee(gross, settings["importer_broker_fee"])
        profit_at_cap = net - model["importer_landed"] * quantity
        required_pct = model["importer_margin_pct"] / 100
        enough_return = (profit_at_cap + D(".0001") >=
                         max(profit, model["importer_landed"] * quantity * required_pct))
        lot.update(model, days=days, profit_isk=profit_at_cap, required_profit_isk=profit,
                   credible=full or (days <= settings["importer_horizon_days"] and enough_return))
    return lots


def net_lift_pct(listing_net, alternative_net):
    if alternative_net is None or alternative_net <= 0:
        return None
    return (listing_net - alternative_net) / alternative_net * 100


def proceeds_summary(rows):
    listings = [row for row in rows if row["included"]]
    comparisons = {}
    for label, amount, gain in PROCEEDS_COMPARISONS:
        matched = [row for row in listings if row.get(gain) is not None]
        baseline = sum(row[amount] for row in matched) if matched else None
        listing_net = sum(row["net"] for row in matched)
        comparisons[amount] = dict(count=len(matched), alternative_net=baseline,
                                   gross=sum(row["gross"] for row in matched), net=listing_net,
                                   gain_pct=net_lift_pct(listing_net, baseline))
    local = comparisons["immediate_net"]
    return dict(listing_count=len(listings), comparable_count=local["count"],
                gross=sum(row["gross"] for row in listings), net=sum(row["net"] for row in listings),
                comparable_gross=local["gross"], comparable_net=local["net"],
                immediate_net=local["alternative_net"], vs_immediate_pct=local["gain_pct"],
                comparisons=comparisons)


def evaluate_items(items, active, settings, valued, *, file_owned=False, floors=None):
    hub, reference = settings["hub"], settings["reference_hub"]
    station = HUBS[hub][1]
    today = datetime.fromtimestamp(valued, timezone.utc).date()
    rates, fee_sources = fees_for(settings, hub)
    guards = settings["guardrails"]
    freight, shipment_volume = freight_for(items, settings)
    owned = {r["order_id"]: r for order_rows in active.values() for r in order_rows}
    ownership = {item["type_id"]: order_ownership(item, owned, station, file_owned) for item in items}
    quotes, shipment = ({}, {})
    if guards["arbitrage"] and hub != reference:
        quotes, shipment = importer_positions(items, ownership, settings)
    for item in items:
        ident, quantity = item["type_id"], item["quantity"]
        row = dict(type_id=ident, name=item["info"]["name"], quantity=quantity, included=False,
                   warnings=[], fees=rates, fee_sources=fee_sources, errors=item.get("errors", {}))
        local = item["books"].get(hub)
        if local is None or "history" not in item:
            yield dict(**row, reason="MARKET_DATA_UNAVAILABLE", decision="REVIEW")
            continue
        verified, outstanding, mismatch = ownership[ident]
        if mismatch:
            row["warnings"].append("OWNERSHIP_INCOMPLETE")
        row["own_orders"] = [dict(order_id=order["order_id"], price=order["price"],
                                  quantity=order["volume_remain"], action="REVIEW",
                                  issued=epoch(order["issued"]) if order.get("issued") else None,
                                  expires=epoch(order["issued"]) + order["duration"] * 86400
                                  if order.get("issued") and order.get("duration") else None)
                             for order in outstanding]
        row["outstanding"] = sum(order["volume_remain"] for order in outstanding) if active and not mismatch else None
        row["ownership_quantities"] = {owner: sum(o["volume_remain"] for o in outstanding
                                             if o["order_id"] in {r["order_id"] for r in orders})
                                       for owner, orders in active.items()} if not mismatch else {}
        own_levels = item["existing_levels"] if "existing_levels" in item else asks(outstanding)
        total = quantity + sum(units for _, units in own_levels)
        external = visible(local, station, verified)
        sell = asks(external)
        buy, local_unresolved = market_bids(item, hub, verified)
        local_quote = liquidation(buy, quantity)
        local_gross = local_quote["gross"]
        local_net = local_gross * (1 - rates["sales_tax"]) / quantity if local_gross is not None else None
        row.update(immediate_net=local_net * quantity if local_net is not None else None,
                   immediate_buy_covered=local_quote["covered"], immediate_execution=local_quote)
        alternatives = {}
        if local_net is not None:
            alternatives["Local immediate sale"] = local_net
        explicit, explicit_source, floor = item_floor(floors, ident, row["name"], settings["min_margin"])
        jita, jita_unresolved = market_bids(item, "jita", verified)
        jita_station_bids = bids(visible(item["books"].get("jita", []), HUBS["jita"][1], verified))
        buyback = D(floor["buyback_net"]) if floor.get("buyback_net") is not None else (
            jita_station_bids[0][0] * settings["buyback_rate"] if jita_station_bids else None)
        if buyback is not None and (not buyback.is_finite() or buyback < 0):
            raise ValueError(f"Invalid buyback_net for {row['name']}")
        jita_quote = liquidation(jita, quantity)
        jita_gross = jita_quote["gross"]
        jita_net = None
        if hub != "jita" and jita_gross is not None and freight is not None:
            jita_net = jita_gross / quantity * (1 - jita_tax_for(settings)) - freight * item_volume(item) / shipment_volume
        row.update(buyback_net=buyback, buyback_total=buyback * quantity if buyback is not None else None,
                   jita_net=jita_net, jita_sale_net=jita_net * quantity if jita_net is not None else None,
                   jita_covered=jita_quote["covered"], jita_execution=jita_quote,
                   unresolved_bid_ranges={place: sorted(ids) for place, ids in
                                          ((hub, local_unresolved), ("jita", jita_unresolved)) if ids},
                   explicit_net_floor=explicit, explicit_floor_source=explicit_source)
        if local_unresolved or jita_unresolved:
            row["warnings"].append("BID_RANGE_UNVERIFIED")
        if hub == "amarr" and guards["economic_floor"]:
            for label, warning, alternative in (
                ("Corporation buyback", "BUYBACK_UNAVAILABLE", buyback),
                ("Jita immediate sale", "JITA_ALTERNATIVE_UNAVAILABLE", jita_net),
            ):
                if alternative is None:
                    row["warnings"].append(warning)
                else:
                    alternatives[label] = alternative
        history = history_summary(item["history"], today, settings["recent_days"], settings["history_days"])
        share, share_source = demand_for(settings, hub, ident)
        policy = settings | rates | {"demand_share": share}
        derived_source = max(alternatives, key=alternatives.get, default=None) if guards["economic_floor"] else None
        derived = alternatives.get(derived_source)
        floor_source = explicit_source if explicit is not None and (derived is None or explicit >= derived) else derived_source
        potential_bids = [D(offer["price"]) for offer in local if offer["order_id"] in local_unresolved
                          and min(offer.get("min_volume", 1), offer["volume_remain"]) <= quantity]
        best_bid = buy[0][0] if buy else None
        matching_bid = next((p for p, size, minimum in buy if min(size, minimum) <= quantity), None)
        crossing_bid = max([p for p in (matching_bid, *potential_bids) if p is not None], default=None)
        regional_supply = sum(o["volume_remain"] for o in local if not o.get("is_buy_order")
                              and o["order_id"] not in verified)
        demand = demand_evidence(history, policy, share_source)
        if demand is not None:
            demand.update(visible_hub_ask_units=sum(q for _, q in sell), visible_regional_ask_units=regional_supply)
        row.update(history=history, best_bid=best_bid, crossing_bid=crossing_bid,
                   best_ask=sell[0][0] if sell else None,
                   net_floor=explicit if floor_source == explicit_source else derived, floor_source=floor_source,
                   demand_evidence=demand, ownership_verified=bool(active) and not mismatch)
        if history and (history["anomalies"] or history["flags"]):
            row["warnings"].append("HISTORY_ANOMALY")
        blocker = None
        if hub == "amarr" and guards["economic_floor"] and buyback is None and jita_net is None:
            blocker = "NO_VERIFIED_ALTERNATIVE"
        cap = None
        if blocker is None and guards["arbitrage"] and hub != reference and history and sell:
            acquisition, covered = quotes[ident]
            row.update(reference_vwap=acquisition, reference_covered=covered, arbitrage_mode="hard", **shipment)
            unit_volume = item_volume(item)
            binding = None
            if 0 < unit_volume <= settings["max_volume_m3"]:
                daily = history["recent_adv"] * share
                per_unit = unit_volume * shipment["importer_freight_per_m3"]
                lots = importer_lots(item, verified, total, [*sell, *own_levels], daily, policy, per_unit, covered)
                row["importer_lots"] = lots
                binding = min((lot for lot in lots if lot["credible"]), key=lambda lot: lot["arbitrage_cap"],
                              default=None)
            if binding is None:
                blocker = "ARBITRAGE_DATA_UNAVAILABLE"
            else:
                cap = binding["arbitrage_cap"]
                row.update(arbitrage_cap=cap, importer_margin_pct=binding["importer_margin_pct"],
                           importer_break_even=binding["importer_break_even"], importer_binding_quantity=binding["quantity"],
                           importer_acquisition=binding["acquisition"], exposure=D(total) / (daily * settings["horizon"]),
                           stock_only_days=D(total) / daily, importer_haul_per_unit=per_unit,
                           importer_haul_total=per_unit * total)
        result = dict(decision="REVIEW", reason=blocker) if blocker else recommend(
            sell, row["crossing_bid"], history, quantity, policy, net_floor=derived, explicit_floor=explicit,
            arbitrage_cap=cap, own_levels=own_levels, relist_from=item.get("relist_from"))
        row.update(result)
        if result.get("market_minimum", 0) > result.get("economic_minimum", 0):
            row["floor_source"] = "Market value"
        if result.get("excluded_depth"):
            row["warnings"].append("DISTANT_ASK_DEPTH_EXCLUDED")
        if result.get("local_ceiling") is None and guards["local_depth"] and "ceiling" in result:
            row["warnings"].append("LOCAL_DEPTH_UNVERIFIED")
        if "ceiling" in result:
            row["arbitrage_cap_binds"] = cap is not None and result["ceiling"] == cap
            if row["arbitrage_cap_binds"]:
                row["warnings"].append("ARBITRAGE_CAP_BINDING")
            if guards["historical"] and result["ceiling"] == result["historical_ceiling"]:
                row["warnings"].append("HISTORICAL_CAP_BINDING")
        if settings["compare_hub"] in item["books"]:
            comparison, unresolved = market_bids(item, settings["compare_hub"], verified)
            quote = liquidation(comparison, quantity)
            row.update(comparison_bid_vwap=quote["depth_vwap"], comparison_bid_covered=quote["depth_covered"],
                       comparison_execution=quote)
            if unresolved:
                row["unresolved_bid_ranges"][settings["compare_hub"]] = sorted(unresolved)
                row["warnings"].append("BID_RANGE_UNVERIFIED")
        if row["decision"] == "LIST" or row["reason"] == "SLOW_SALE" and settings["allow_slow_sale"]:
            row["included"] = True
            row["gross"] = quantity * row["price"]
            row["estimated_sales_tax"] = row["gross"] * rates["sales_tax"]
            row["estimated_broker_fee"] = listing_fee(row["gross"], rates["broker_fee"])
            row["net"] = row["gross"] - row["estimated_sales_tax"] - row["estimated_broker_fee"]
            for _, amount, gain in PROCEEDS_COMPARISONS:
                row[gain] = net_lift_pct(row["net"], row[amount])
            if row["reason"] in ("SLOW_SALE", "OPTIMISTIC_FALLBACK"):
                row["warnings"].append(row["reason"])
        elif row["reason"] == "FLOOR_CONFLICT" and row["floor_source"] == "Corporation buyback":
            row["alternative"] = dict(action="BUYBACK", net_per_unit=row["buyback_net"],
                                      net_total=row["buyback_net"] * quantity,
                                      estimated=floor.get("buyback_net") is None)
        elif row["reason"] == "FLOOR_CONFLICT" and row["floor_source"] == "Jita immediate sale":
            row["alternative"] = dict(action="SELL_IN_JITA", net_per_unit=row["jita_net"],
                                      net_total=row["jita_net"] * quantity, estimated=True,
                                      shipment_freight=freight, shipment_volume=shipment_volume)
        target = row.get("price") if row["included"] else None
        order_advice(row["own_orders"], visible(local, station, set()), history, target, quantity,
                     valued, policy, explicit)
        if "balanced_days" in row:
            row["new_stock_clearance"] = {key: row[key] for key in
                                          ("conservative_days", "balanced_days", "optimistic_days")}
            if row["ownership_verified"] and row["included"]:
                row["position_clearance"] = {
                    key: max([days] + [order["position_clearance"][key] for order in row["own_orders"]
                                       if "position_clearance" in order])
                    for key, days in row["new_stock_clearance"].items()
                }
        if any(order.get("expiry_risk") for order in row["own_orders"]):
            row["warnings"].append("EXISTING_ORDER_EXPIRY_RISK")
        if any(order.get("below_explicit_floor") for order in row["own_orders"]):
            row["warnings"].append("EXISTING_ORDER_BELOW_EXPLICIT_FLOOR")
        yield row


def write_output(path, text, *, before_publish=None):
    if path is None or path == Path("-"):
        if before_publish is not None:
            before_publish()
        sys.stdout.write(text)
        sys.stdout.flush()
        return
    with atomic_text_writer(path, before_publish=before_publish) as stream:
        stream.write(text)


def json_text(value):
    return json.dumps(value, default=str, indent=2) + "\n"


def formatted(report, kind):
    items = report["items"]
    if kind == "import":
        return "".join(f'{r["name"]} {r["price"]:f}\n' for r in items if r["included"])
    if kind == "json":
        return json_text(report)
    fields = ("name", "quantity", "outstanding", "price", "balanced_days", "decision", "reason", "included")
    if kind == "csv":
        with io.StringIO(newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=fields, extrasaction="ignore", lineterminator="\n")
            writer.writeheader()
            writer.writerows(items)
            return stream.getvalue()
    return "\n".join(["\t".join(fields)] +
                     ["\t".join(str(row.get(field, "")) for field in fields) for row in items]) + "\n"


def display(value, places=2):
    if value is None:
        return "—"
    if isinstance(value, int):
        return f"{value:,}"
    if isinstance(value, D):
        return f"{value:,.{places}f}"
    return str(value)


def table_text(headers, rows, *, text_columns=()):
    if not rows:
        return ""
    widths = [max(len(label), *(len(row[index]) for row in rows)) for index, label in enumerate(headers)]

    def line(values):
        return "  ".join(value.ljust(widths[index]) if index in text_columns else value.rjust(widths[index])
                         for index, value in enumerate(values)).rstrip()

    lines = [line(headers), line(tuple("─" * width for width in widths)), *(line(row) for row in rows)]
    return "\n".join(lines) + "\n"


def print_table(headers, rows, *, text_columns=()):
    sys.stderr.write(table_text(headers, rows, text_columns=text_columns))


def explain_tables(report):
    rows = report["items"]
    if not rows:
        return
    print(f'\n{report["hub"].title()} pricing · {report["settings"]["horizon"]}-day target', file=sys.stderr)
    alternative_labels = {"BUYBACK": "Buyback", "SELL_IN_JITA": "Sell in Jita"}
    print_table(("Item", "New", "Listed", "Price (ISK)", "Days", "Decision"), [
        (r["name"], display(r["quantity"]), display(r.get("outstanding")), display(r.get("price")),
         display(r.get("balanced_days")), ("Withheld" if report["import_withheld"] else "List")
         if r["included"] else alternative_labels.get(r.get("alternative", {}).get("action"), "Review"))
        for r in rows
    ], text_columns=(0, 5))
    proceeds = report["listing_proceeds"]
    if proceeds["listing_count"]:
        def proceeds_row(label, gross, net, immediate, gains):
            return (label, display(gross), display(net), display(immediate),
                    *("—" if gain is None else f"{gain:+.2f}%" for gain in gains))

        values = [proceeds_row(r["name"], r["gross"], r["net"], r["immediate_net"],
                               [r[gain] for _, _, gain in PROCEEDS_COMPARISONS])
                  for r in rows if r["included"]]
        comparisons = proceeds["comparisons"]
        size = proceeds["listing_count"]
        values.append(proceeds_row("Total eligible", proceeds["gross"], proceeds["net"],
                                  proceeds["immediate_net"] if proceeds["comparable_count"] == size else None,
                                  [comparisons[amount]["gain_pct"] if comparisons[amount]["count"] == size
                                   else None for _, amount, _ in PROCEEDS_COMPARISONS]))
        for index, (label, amount, _) in enumerate(PROCEEDS_COMPARISONS):
            comparison = comparisons[amount]
            if 0 < comparison["count"] < size:
                values.append(proceeds_row(
                    f'{label} ({comparison["count"]}/{size})', comparison["gross"], comparison["net"],
                    comparison["alternative_net"] if index == 0 else None,
                    [comparison["gain_pct"] if i == index else None for i in range(len(PROCEEDS_COMPARISONS))]))
        print("\nEstimated listing proceeds (ISK)", file=sys.stderr)
        print_table(("Item", "Gross", "Listing net", "Sell now net", "vs local", "vs Jita", "vs buyback"),
                    values, text_columns=(0,))
        print("Net gain compares listing after fees with local bids after tax, Jita bids after tax and batch freight, "
              "or estimated net buyback.", file=sys.stderr)
    scenario_rows = [
        (r["name"], *(display(r.get("scenario_prices", {}).get(name)) for name in
                      ("conservative", "balanced", "optimistic")),
         display(r.get("position_clearance", {}).get("balanced_days")))
        for r in rows if r.get("scenario_prices")
    ]
    if scenario_rows:
        print("\nClearance scenarios · highest prices meeting the target", file=sys.stderr)
        print_table(("Item", "Conservative", "Balanced", "Optimistic", "Position (d)"), scenario_rows,
                    text_columns=(0,))
    execution_rows = [
        (r["name"], label, display(quote["depth_vwap"]), display(quote["covered"]),
         display(quote["single_gross"]), str(len(quote["submissions"])))
        for r in rows
        for label, quote in (("Local", r.get("immediate_execution")), ("Jita", r.get("jita_execution")))
        if quote and (len(quote["submissions"]) > 1 or 0 < quote["depth_covered"] and quote["gross"] is None)
    ]
    if execution_rows:
        print("\nImmediate sale coverage", file=sys.stderr)
        print_table(("Item", "Hub", "Depth ISK/unit", "Covered", "One sale gross", "Sales"), execution_rows,
                    text_columns=(0, 1))
    print("\nPrice limits (ISK per unit)", file=sys.stderr)
    guards = report["settings"]["guardrails"]
    print_table(("Item", "Floor", "Local cap", "History cap", "Import cap", "Binding cap"), [
        (r["name"], display(r.get("minimum")),
         display(r.get("local_ceiling")) if guards["local_depth"] else "off",
         display(r.get("historical_ceiling")) if guards["historical"] else "off",
         display(r.get("arbitrage_cap")) if guards["arbitrage"] else "off",
         ", ".join(label for key, label, enabled in (
             ("local_ceiling", "Local", guards["local_depth"]),
             ("historical_ceiling", "History", guards["historical"]),
             ("arbitrage_cap", "Import", guards["arbitrage"]),
         ) if enabled and r.get(key) is not None and r[key] == r.get("ceiling")) or "—")
        for r in rows
    ], text_columns=(0, 5))
    freight = next((r for r in rows if r.get("importer_shipment_m3")), None)
    if freight:
        volume = display(freight["importer_shipment_m3"])
        total = display(freight["importer_shipment_freight"], 0)
        rate = display(freight["importer_freight_per_m3"])
        full_cost = display(freight["importer_full_load_cost"], 0)
        capacity = display(D(report["settings"]["max_volume_m3"]), 0)
        print(f"\nImporter freight · full DST rate of {rate} ISK/m³", file=sys.stderr)
        print(f"{full_cost} ISK per {capacity} m³ · {total} ISK allocated to {volume} m³", file=sys.stderr)
        remaining = display(freight["importer_remaining_m3"])
        loads = freight["importer_dst_loads"]
        print(f"{remaining} m³ available for other cargo across {loads} DST "
              f'{"load" if loads == 1 else "loads"}', file=sys.stderr)
        print_table(("Item", "Lot", "Acquisition", "Freight/unit", "Break-even", "Profit %", "Import cap"), [
            (r["name"], display(r.get("importer_binding_quantity")), display(r.get("importer_acquisition")),
             display(r.get("importer_haul_per_unit")),
             display(r.get("importer_break_even")), f'{r["importer_margin_pct"]:.2f}%',
             display(r.get("arbitrage_cap")))
            for r in rows if r.get("arbitrage_cap") is not None
        ], text_columns=(0,))
    print("\nGlossary", file=sys.stderr)
    print("  Floor        Lowest price allowed by your net limit and enabled economic and market-value checks.", file=sys.stderr)
    print("  Local cap    One market tick below the local ask that covers the depth probe.", file=sys.stderr)
    print("               The probe uses 5% of credible listed volume, capped at new units and expected target demand.", file=sys.stderr)
    print("  History cap  Higher of 110% of the recent median or the upper historical band.", file=sys.stderr)
    print("  Import cap   Reference-hub acquisition and freight, plus selling fees and allowed profit.", file=sys.stderr)
    print("  Binding cap  Lowest enabled ceiling. Rounding can put the final price below it.", file=sys.stderr)
    print("  Days         Balanced estimate for the new units and all units ahead of them.", file=sys.stderr)
    print("  Position     Time to clear the new units and verified existing listings.", file=sys.stderr)
    print(file=sys.stderr)


def explain(report, detailed):
    for warning in report["warnings"]:
        print(f"WARNING {warning}", file=sys.stderr)
    for row in report["items"]:
        action = ("withheld" if report["import_withheld"] else "included") if row["included"] else "omitted"
        for code in dict.fromkeys(row["warnings"] + ([] if row["included"] else [row["reason"]])):
            detail = (f' target_days={report["settings"]["horizon"]} estimated_days={row["balanced_days"]:.2f}'
                      if code == "SLOW_SALE" else "")
            if code == "FLOOR_CONFLICT" and row.get("floor_source"):
                detail = (f' floor={display(row["minimum"])} ceiling={display(row["ceiling"])}'
                          f' source={row["floor_source"]!r}')
            print(f'WARNING {code} hub={report["hub"]} item={row["name"]!r} action={action}{detail}',
                  file=sys.stderr)
        if alternative := row.get("alternative"):
            estimate = "estimated net" if alternative["estimated"] else "quoted net"
            freight_note = ""
            if alternative["action"] == "SELL_IN_JITA":
                freight_note = (f' · based on {display(alternative["shipment_freight"], 0)} ISK freight '
                                f'for the full {display(alternative["shipment_volume"])} m³ batch')
            print(f'ADVICE {alternative["action"]} item={row["name"]!r} {estimate} '
                  f'{display(alternative["net_per_unit"])} ISK/unit · '
                  f'{display(alternative["net_total"])} ISK total{freight_note}', file=sys.stderr)
    if report["import_withheld"]:
        print("No import prices written.", file=sys.stderr)
        if report["partial_possible"]:
            print("Use --allow-partial to export only eligible rows.", file=sys.stderr)
    if detailed:
        explain_tables(report)
    count = sum(r["included"] for r in report["items"])
    exported_count = sum(r["exported"] for r in report["items"])
    print(f'SUMMARY eligible={count} omitted={len(report["items"]) - count} '
          f'exported={exported_count} exit={report["exit_status"]}',
          file=sys.stderr)


def get_ownership(args, market, now, characters):
    if args.own_orders_file:
        return None, own_file(args.own_orders_file, now), []
    if args.public_only or args.offline:
        return None, {}, ["OWNERSHIP_INCOMPLETE public orders only"]
    owner = None
    try:
        owner = Ownership(market, characters)
        return owner, owner.active(), []
    except EveToolsError as exc:
        return owner, {}, [f"OWNERSHIP_INCOMPLETE {exc}"]


class StaleImport(Exception):
    pass


def run(args):
    replay = args.snapshot is not None
    if (args.offline or replay) and (args.format == "import" or args.action):
        raise ValueError("Offline and replay modes require an analysis format and cannot sync")
    if replay and (args.input or args.own_orders_file or args.offline or args.characters):
        raise ValueError("Snapshot replay uses the stored inventory and ownership")
    if args.action and (args.public_only or args.own_orders_file):
        raise ValueError("Sync requires authenticated order and wallet access")
    outputs = [p.resolve() for p in (args.output, args.report, args.save_snapshot) if p not in (None, Path("-"))]
    if len(set(outputs)) != len(outputs) or any(
        p is not None and p != Path("-") and p.resolve() in outputs
        for p in (args.input, args.snapshot, args.own_orders_file, args.config, args.floor_file)
    ):
        raise ValueError("Input and output paths must be distinct")
    if args.report == Path("-") or args.save_snapshot == Path("-"):
        raise ValueError("Report and snapshot require file paths")
    snapshot = json.loads(args.snapshot.read_text(encoding="utf-8")) if replay else None
    if replay and (snapshot.get("schema_version") != 1 or snapshot.get("strategy_version") not in (3, STRATEGY_VERSION)):
        raise ValueError("Unsupported snapshot version")
    settings = settings_for(args, snapshot)
    floor_path = settings["floor_file"]
    if not replay:
        config_path = (args.config or config_dir() / "multisell.toml").resolve()
        if config_path in outputs or (floor_path and Path(floor_path).resolve() in outputs):
            raise ValueError("Configuration and floor inputs must be distinct from output paths")
    floors = snapshot["floors"] if replay else read_floors(floor_path)
    mode = "replay" if replay else "offline" if args.offline else "live"
    now = int(time.time())
    with database(state_dir(), "history.sqlite3") as history_db:
        history = History(history_db, now)
        active = {}
        warnings = []
        _, fee_sources = fees_for(settings, settings["hub"])
        defaults = [name for name, source in fee_sources.items() if source == "npc_default"]
        if defaults:
            warnings.append(f"NPC_FEE_DEFAULTS {', '.join(defaults)}")
        warnings.extend(f"GUARDRAIL_DISABLED {name}" for name, enabled in settings["guardrails"].items() if not enabled)
        tracking = {}
        if replay:
            if snapshot["strategy_version"] != STRATEGY_VERSION:
                warnings.append(f'SNAPSHOT_STRATEGY_CHANGED recalculated strategy {snapshot["strategy_version"]} with {STRATEGY_VERSION}')
            items, sources, valued = snapshot["items"], snapshot["sources"], snapshot["valued"]
            active = snapshot["active"]
            file_owned = snapshot.get("file_owned", False)
            warnings.extend(snapshot.get("ownership_warnings", []))
            if settings["hub"] != snapshot["settings"]["hub"]:
                raise ValueError("Snapshot replay requires the original hub")
            if not active and not snapshot.get("ownership_warnings"):
                warnings.append("OWNERSHIP_INCOMPLETE snapshot has no verified ownership")
        else:
            with database(cache_dir(), "esi.sqlite3") as cache_db:
                market = Market(cache_db, offline=args.offline)
                owner, active, ownership_warnings = get_ownership(args, market, now, settings["characters"])
                warnings.extend(ownership_warnings)
                if owner is not None:
                    try:
                        tracking = history.sync(owner, active, settings["wallet_divisions"])
                    except (sqlite3.Error, EveToolsError, ValueError, KeyError) as exc:
                        warnings.append(f"TRACKING_UNAVAILABLE {exc}")
                    warnings.extend(tracking.get("warnings", []))
                if args.action:
                    if owner is None or not tracking:
                        status = 1
                    elif ownership_warnings or tracking["warnings"]:
                        status = 3 if active or tracking["synced_feeds"] else 1
                    else:
                        status = 0
                    write_output(args.output, json_text(dict(tracking=tracking, warnings=warnings,
                                                            exit_status=status)))
                    for warning in warnings:
                        print(f"WARNING {warning}", file=sys.stderr)
                    return status
                source = (args.input.read_text(encoding="utf-8") if args.input not in (None, Path("-"))
                          else sys.stdin.read())
                rows = inventory(source)
                market.sources.clear()
                items = collect(market, rows, settings)
                if not args.offline and any(data["expires"] <= time.time() for data in market.sources.values()):
                    market.sources.clear()
                    items = collect(market, rows, settings)
                if not args.offline and owner is not None:
                    try:
                        active = owner.active()
                    except EveToolsError as exc:
                        active = {}
                        warnings.append(f"OWNERSHIP_INCOMPLETE {exc}")
                sources, valued = market.sources, int(time.time())
                file_owned = args.own_orders_file is not None
        if mode != "live" and any(v["expires"] <= now for v in sources.values()):
            warnings.append("STALE_MARKET_DATA historical data used for analysis")
        rows = list(evaluate_items(items, active, settings, valued, file_owned=file_owned, floors=floors))
        # Optional comparisons can be dropped without changing the pricing inputs.
        import_deadline = float("inf")
        if mode == "live":
            optional_keys = {key for _, _, key in optional_order_books(items, settings)}
            import_deadline = min((meta["expires"] for key, meta in sources.items() if key not in optional_keys),
                                  default=import_deadline)
            checked_at = time.time()
            if omit_expired_comparisons(items, sources, settings, checked_at):
                warnings.append("STALE_COMPARISON_DATA expired optional quotes were omitted")
                rows = list(evaluate_items(items, active, settings, valued, file_owned=file_owned, floors=floors))
        expired = mode == "live" and import_deadline <= time.time()
        if expired:
            warnings.append("STALE_MARKET_DATA cache expired before export")
        included_count = sum(r["included"] for r in rows)
        omitted = [r for r in rows if not r["included"]]
        blocked = expired or not included_count or (omitted and not settings["allow_partial"]
                    and any(r["reason"] != "NO_VERIFIED_ALTERNATIVE" for r in omitted))
        system_failure = expired or any(r["reason"] in ("MARKET_DATA_UNAVAILABLE", "ARBITRAGE_DATA_UNAVAILABLE")
                                       for r in omitted)
        status = (1 if system_failure else 2) if blocked else 3 if omitted else 0
        if status == 3:
            warnings.append("PARTIAL_RESULT")
        emit = args.format != "import" or not blocked
        for row in rows:
            row["exported"] = False
            if row.get("price") is not None and not isinstance(row["price"], D):
                row["price"] = D(row["price"])
        freight, shipment_volume = freight_for(items, settings)
        report = dict(mode=mode, hub=settings["hub"], station_id=HUBS[settings["hub"]][1], valued=valued,
                      strategy_version=STRATEGY_VERSION, settings=settings, sources=sources,
                      captured_strategy_version=snapshot["strategy_version"] if replay else None,
                      warnings=warnings, items=rows, exit_status=status, freight=freight,
                      listing_proceeds=proceeds_summary(rows),
                      import_withheld=not emit and bool(included_count),
                      partial_possible=not expired and bool(included_count and omitted),
                      shipment_volume=shipment_volume,
                      shipment_trips=0 if settings["hub"] == "jita" else dst_trips(shipment_volume, settings),
                      owners=[k for k in active if k != "file"],
                      tracking=tracking, gross=sum(r.get("gross", 0) for r in rows),
                      estimated_sales_tax=sum(r.get("estimated_sales_tax", 0) for r in rows),
                      estimated_broker_fee=sum(r.get("estimated_broker_fee", 0) for r in rows),
                      net=sum(r.get("net", 0) for r in rows))
        run_id = None
        try:
            run_id = history.record(report, rows)
            report["run_id"] = run_id
        except sqlite3.Error as exc:
            warnings.append(f"HISTORY_UNAVAILABLE {exc}")
        output_status = "withheld"

        def verify_import_freshness():
            if import_deadline <= time.time():
                raise StaleImport()

        try:
            if args.save_snapshot:
                content = dict(schema_version=1, strategy_version=STRATEGY_VERSION, valued=valued, settings=settings,
                               items=items, sources=sources, active=active, file_owned=file_owned,
                               floors=floors, ownership_warnings=[w for w in warnings if w.startswith("OWNERSHIP")])
                write_output(args.save_snapshot, json_text(content))
            if emit and args.format == "import":
                write_output(args.output, formatted(report, args.format), before_publish=verify_import_freshness)
                output_status = "written"
                for row in rows:
                    row["exported"] = row["included"]
            elif emit:
                write_output(args.output, formatted(report, args.format))
        except StaleImport:
            report.update(exit_status=1, import_withheld=True, partial_possible=False)
            if "PARTIAL_RESULT" in warnings:
                warnings.remove("PARTIAL_RESULT")
            warnings.append("STALE_MARKET_DATA cache expired before export")
        except OSError as exc:
            output_status = "failed"
            report.update(exit_status=1, import_withheld=False, partial_possible=False)
            warnings.append(f"OUTPUT_FAILED {exc}")
        if mode == "live" and args.format == "import" and omit_expired_comparisons(items, sources, settings, time.time()):
            warning = "STALE_COMPARISON_DATA expired optional quotes were omitted"
            if warning not in warnings:
                warnings.append(warning)
            rows = list(evaluate_items(items, active, settings, valued, file_owned=file_owned, floors=floors))
            for row in rows:
                row["exported"] = output_status == "written" and row["included"]
            report.update(items=rows, listing_proceeds=proceeds_summary(rows))
        if run_id:
            try:
                history.finish(run_id, output_status, report)
            except sqlite3.Error as exc:
                warnings.append(f"HISTORY_STATUS_UNAVAILABLE {exc}")
        if args.report:
            write_output(args.report, json_text(report))
        explain(report, args.explain)
        return report["exit_status"]


def main(args):
    try:
        return run(args)
    except (ValueError, DecimalException, TypeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except (EveToolsError, OSError, sqlite3.Error, KeyError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
