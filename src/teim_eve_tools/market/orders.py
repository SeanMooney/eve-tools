from __future__ import annotations

import sqlite3
import sys
import time
from collections import Counter
from decimal import Decimal as D, DecimalException
from pathlib import Path

from ..errors import EveToolsError
from ..paths import cache_dir
from .data import HUBS, Market, database, market_key
from .execution import liquidation, market_bids, order_market_quantity, resolve_bid_ranges
from .pricing import BASE_RELIST_DISCOUNT, clearance, demand_scenarios, repricing_fee
from .sell import (
    asks, bids, demand_for, display, dst_trips, evaluate_items, fees_for, fetch_orders, item_floor, item_volume,
    jita_tax_for, json_text, net_lift_pct, read_floors, route_hauling_cost,
    settings_for, table_text, visible, write_output,
)
from .tracking import Ownership, epoch


STATIONS = {station: hub for hub, (_, station) in HUBS.items()}


def add_parser(commands):
    root = commands.add_parser("order", help="inspect current personal and corporation orders")
    actions = root.add_subparsers(dest="order_command", required=True)
    for action, help_text in (("list", "list active orders"), ("check", "evaluate active sell orders")):
        parser = actions.add_parser(action, help=help_text)
        parser.add_argument("--profile", help="select saved characters through a profile")
        parser.add_argument("--character", dest="characters", action="append", help="saved character name or ID")
        parser.add_argument("--config", type=Path)
        parser.add_argument("--hub", choices=HUBS, help="limit results to this hub")
        parser.add_argument("--format", choices=("table", "json"), default="table")
        parser.add_argument("--output", type=Path)
        if action == "check":
            parser.add_argument("--explain", action="store_true", help="show the evidence behind each decision on stderr")
            parser.add_argument("--target-days", dest="order_target_days", type=D,
                                help="desired clearance in days (default: pricing horizon, normally 7)")
            parser.add_argument("--min-relist-gain", dest="relist_minimum_gain_pct", type=D,
                                help="required net gain in percent (default: 2)")
            parser.add_argument("--relist-discount", type=D, help="effective relist discount as a fraction")
            parser.add_argument("--sales-tax", type=D)
            parser.add_argument("--broker-fee", type=D)
            parser.add_argument("--floor-file", type=Path)
            parser.add_argument("--min-margin", type=D)


def active_orders(ownership):
    orders, warnings, feeds = {}, [], 0
    for kind, owner, path in ownership.owners():
        try:
            active = ownership.get(path + "/orders/", paginated=True)
        except EveToolsError as exc:
            warnings.append(f"ORDER_ACCESS_INCOMPLETE {kind}:{owner} {exc}")
            continue
        feeds += 1
        for order in active:
            if order["volume_remain"] > 0:
                orders.setdefault(order["order_id"], dict(order, owner=f"{kind}:{owner}"))
    return list(orders.values()), warnings, feeds


def order_details(order, info, now):
    issued = epoch(order["issued"])
    expires = issued + order["duration"] * 86400
    location = order["location_id"]
    return dict(order_id=order["order_id"], owner=order["owner"], type_id=order["type_id"],
                item=info["name"], side="buy" if order.get("is_buy_order", False) else "sell",
                location_id=location, hub=STATIONS.get(location), price=D(order["price"]),
                quantity=order["volume_remain"], original_quantity=order["volume_total"],
                expires=expires, remaining_days=max(D(0), D(expires - now) / 86400))


def evaluate_order(order, row, item, owned_ids, settings, *, fresh_ownership=True):
    hub = row["hub"]
    if row["side"] == "buy":
        return dict(row, action="MONITOR", reason="BUY_ORDER")
    if row["remaining_days"] <= 0:
        return dict(row, action="REVIEW", reason="EXPIRED")
    if not hub:
        return dict(row, action="REVIEW", reason="UNSUPPORTED_STATION")
    if not fresh_ownership:
        return dict(row, action="REVIEW", reason="ORDER_ACCESS_INCOMPLETE")

    rates, fee_sources = fees_for(settings, hub)
    alternative_tax = rates["sales_tax"] if hub == "jita" else jita_tax_for(settings)
    share, _ = demand_for(settings, hub, row["type_id"])
    settings = settings | rates | {"demand_share": share}
    explicit, floor_source, floor_quote = item_floor(settings.get("order_floors"), row["type_id"], row["item"],
                                           settings["min_margin"])
    quantity, price, deadline = row["quantity"], row["price"], row["remaining_days"]
    keep_unit_net = price * (1 - rates["sales_tax"])
    keep_net = keep_unit_net * quantity
    row.update(fees=rates, fee_sources=fee_sources, explicit_net_floor=explicit, explicit_floor_source=floor_source,
               keep_unit_net=keep_unit_net,
               keep_below_explicit_floor=explicit is not None and keep_unit_net < explicit)
    station = row["location_id"]
    local = visible(item["books"][hub], station, set())
    current = next((offer for offer in local if offer["order_id"] == row["order_id"]), None)
    if current is None or D(current["price"]) != row["price"] or current["volume_remain"] != row["quantity"]:
        return dict(row, action="REVIEW", reason="ORDER_BOOK_CHANGED")

    target_days = settings["order_target_days"] or D(settings["horizon"])
    other_owned = [offer for offer in local if offer["order_id"] in owned_ids and offer["order_id"] != row["order_id"]]
    public_item = dict(item, relist_from=row["price"], existing_levels=asks(other_owned),
                       books={place: [offer for offer in book if offer["order_id"] not in owned_ids]
                              for place, book in item["books"].items()})
    policy = dict(settings, hub=hub, horizon=target_days, guardrails=settings["guardrails"] | {"economic_floor": False})
    pricing, = evaluate_items([public_item], {}, policy, item["valued"], floors=settings.get("order_floors"))
    history = pricing.get("history")
    if not history or not history["volume"] or history["recent_count"] < 3 or history["long_count"] < 7:
        return dict(row, action="REVIEW", reason="INSUFFICIENT_MARKET_HISTORY")

    issued = epoch(order["issued"])
    scenarios = demand_scenarios(history, settings)
    demand = scenarios["balanced"]
    ahead, newer = order_market_quantity(local, price, exclude_id=row["order_id"], issued_at=issued)
    keep_days = (quantity + ahead) / demand
    expiry_risk = keep_days > deadline
    target_missed = keep_days > target_days
    newer_caused_risk = expiry_risk and newer > 0 and (quantity + ahead - newer) / demand <= deadline
    row.update(keep_days=keep_days, clearance=clearance(quantity + ahead, scenarios),
               demand_evidence=pricing["demand_evidence"],
               share_needed_for_target=keep_days * share / target_days, ownership_verified=True,
               ahead=ahead, newer_ahead=newer, expiry_risk=expiry_risk,
               target_days=target_days, target_missed=target_missed,
               newer_caused_expiry_risk=newer_caused_risk, keep_net=keep_net, daily_demand=demand,
               original_duration=order["duration"], days_without_newer=(quantity + ahead - newer) / demand)
    choices = []
    rejected = Counter()
    if not expiry_risk:
        reason = "TARGET_MISSED" if target_missed else "WITHIN_TARGET"
        choices.append(dict(action="KEEP", net=keep_net, reason=reason, days=keep_days))

    if not settings["guardrails"]["arbitrage"] or hub == settings["reference_hub"] or "arbitrage_cap" in pricing:
        for option in pricing.get("candidates", ()):
            candidate = option["price"]
            if option["rejection"]:
                rejected[option["rejection"]] += 1
                continue
            if candidate == price:
                rejected["UNCHANGED_PRICE"] += 1
                continue
            candidate_ahead, _ = order_market_quantity(local, candidate, exclude_id=row["order_id"])
            days = (quantity + candidate_ahead) / demand
            if days > order["duration"]:
                rejected["MISSES_RENEWED_EXPIRY"] += 1
                continue
            fee = repricing_fee(price, candidate, quantity, settings)
            net = candidate * quantity * (1 - settings["sales_tax"]) - fee
            if explicit is not None and net < explicit * quantity:
                rejected["EXPLICIT_NET_FLOOR"] += 1
                continue
            gain = net_lift_pct(net, keep_net)
            meets_target = target_missed and days <= target_days
            if net > 0 and (gain > settings["relist_minimum_gain_pct"] or newer_caused_risk or meets_target):
                reason = "NEWER_ORDERS_THREATEN_EXPIRY" if newer_caused_risk else (
                    "CLEARANCE_TARGET" if meets_target else "NET_GAIN_ABOVE_THRESHOLD")
                choices.append(dict(action="RELIST", reason=reason, price=candidate, days=days, net=net,
                                    gain_pct=gain, relist_fee=fee, clearance=clearance(quantity + candidate_ahead, scenarios)))
            else:
                rejected["NO_NET_PROCEEDS" if net <= 0 else "NO_GAIN_OR_TIMING_TRIGGER"] += 1

    jita, unresolved = market_bids(item, "jita", owned_ids)
    jita_station_bids = bids(visible(item["books"].get("jita", []), HUBS["jita"][1], owned_ids))
    buyback_status = "NO_FRESH_JITA_QUOTE"
    configured_buyback = floor_quote.get("buyback_net")
    if configured_buyback is not None or jita_station_bids:
        unit_buyback = D(configured_buyback) if configured_buyback is not None else (
            jita_station_bids[0][0] * settings["buyback_rate"])
        buyback = unit_buyback * quantity
        buyback_status = "NO_NET_PROCEEDS"
        if buyback > 0:
            buyback_status = "EXPLICIT_NET_FLOOR"
            if explicit is None or buyback >= explicit * quantity:
                buyback_status = "AVAILABLE"
                choices.append(dict(action="CANCEL_BUYBACK", reason="CORPORATION_BUYBACK", net=buyback,
                                    freight=D(0), estimated=configured_buyback is None))
    jita_quote = liquidation(jita, quantity)
    unit_volume = item_volume(item)
    volume = unit_volume * quantity
    jita_status = "INSUFFICIENT_BID_DEPTH" if "jita" in item["books"] else "NO_FRESH_JITA_BOOK"
    gross = jita_quote["gross"]
    if gross is not None:
        trips = 0 if hub == "jita" else dst_trips(volume, settings)
        can_haul = (0 < unit_volume <= settings["max_volume_m3"]
                    and gross <= trips * settings["standard_collateral"])
        jita_status = "FREIGHT_UNAVAILABLE"
        if hub == "jita" or can_haul:
            jita_status = "NO_NET_PROCEEDS"
            freight = route_hauling_cost(hub, settings) * trips
            net = gross * (1 - alternative_tax) - freight
            if net > 0:
                jita_status = "EXPLICIT_NET_FLOOR"
                if explicit is None or net >= explicit * quantity:
                    jita_status = "AVAILABLE"
                    choices.append(dict(action="CANCEL_JITA", reason="JITA_IMMEDIATE_SALE", net=net,
                                        freight=freight, shipment_m3=volume, freight_trips=trips, estimated=True))
    row.update(unresolved_bid_ranges=pricing["unresolved_bid_ranges"], jita_covered=jita_quote["covered"], jita_status=jita_status, alternatives=choices,
               jita_execution=jita_quote, buyback_status=buyback_status, unresolved_jita_bids=sorted(unresolved),
               relist_guard=pricing["reason"], relist_rejections=dict(rejected), relist_ceiling=pricing.get("ceiling"),
               relist_floor=pricing.get("minimum"), relist_scenario_prices=pricing.get("scenario_prices"),
               market_sources=item.get("sources", {}))
    if not choices:
        return dict(row, action="REVIEW", reason="NO_VIABLE_ALTERNATIVE")
    timely_relists = [choice for choice in choices if choice["action"] == "RELIST"
                      and choice["days"] <= target_days]
    if target_missed and timely_relists:
        # Keep remains visible as a comparison, but misses the requested turnaround.
        choices_for_target = timely_relists + [choice for choice in choices if choice["action"].startswith("CANCEL_")]
        best = max(choices_for_target, key=lambda candidate: candidate["net"])
    else:
        best = max(choices, key=lambda candidate: candidate["net"])
    return dict(row, action=best["action"], reason=best["reason"], recommendation=best)


def load_order_item(market, order, row, info, settings, now, distances=None):
    hub = row["hub"]
    places = [hub, "jita"]
    if settings["guardrails"]["arbitrage"]:
        places.append(settings["reference_hub"])
    books, errors, sources, ranges = {}, {}, {}, {}
    if distances is None:
        distances = {}
    type_id = order["type_id"]
    for place in dict.fromkeys(places):
        try:
            books[place] = fetch_orders(market, place, type_id)
        except EveToolsError as exc:
            errors[place] = str(exc)
        else:
            key = market_key(f"/markets/{HUBS[place][0]}/orders/", {"type_id": type_id, "order_type": "all"})
            sources[place] = market.sources.get(key)
            if place in (hub, "jita"):
                ranges[place] = resolve_bid_ranges(market, place, books[place], distances)
    if hub not in books:
        raise EveToolsError(errors[hub])
    route = f"/markets/{HUBS[hub][0]}/history/"
    params = {"type_id": type_id}
    history = market.get(route, params=params)
    sources["history"] = market.sources.get(market_key(route, params))
    return dict(type_id=type_id, quantity=row["quantity"], info=info, books=books,
                history=history, errors=errors, valued=now, sources=sources, bid_ranges=ranges)


def expired_market_inputs(item, now):
    return {key for key, meta in item["sources"].items() if meta and meta["expires"] <= now}


def evaluate_fresh_item(order, row, item, owned_ids, settings, now):
    expired = expired_market_inputs(item, now)
    if expired & {row["hub"], "history"}:
        return dict(row, action="REVIEW", reason="STALE_MARKET_DATA",
                    market_errors={place: "expired during order check" for place in expired})
    if expired:
        item = dict(item, books={place: book for place, book in item["books"].items() if place not in expired},
                    errors=item["errors"] | {place: "expired during order check" for place in expired})
    reviewed = evaluate_order(order, row, item, owned_ids, settings)
    if item["errors"]:
        reviewed["market_errors"] = item["errors"]
    return reviewed


def load_order_inputs(market, orders, args, settings, can_check):
    inputs = []
    warnings = []
    distances = {}
    for order in orders:
        if args.hub and STATIONS.get(order["location_id"]) != args.hub:
            continue
        try:
            info = market.get(f'/universe/types/{order["type_id"]}/', static=True)
        except EveToolsError as exc:
            info = {"name": str(order["type_id"])}
            warnings.append(f'TYPE_NAME_UNAVAILABLE {order["type_id"]} {exc}')
        now = int(time.time())
        row = order_details(order, info, now)
        item = None
        if can_check and row["hub"] and row["side"] == "sell" and row["remaining_days"] > 0:
            try:
                item = load_order_item(market, order, row, info, settings, now, distances)
            except EveToolsError as exc:
                row.update(action="REVIEW", reason="MARKET_DATA_UNAVAILABLE", detail=str(exc))
        inputs.append((order, row, info, item))
    return inputs, warnings


def check_orders(market, orders, inputs, settings, ownership_sources, access_warnings):
    owned_ids = {order["order_id"] for order in orders}
    refreshed = []
    distances = {}
    # Revalidate once if a quote expired while processing another order.
    for order, row, info, item in inputs:
        now = int(time.time())
        if item and expired_market_inputs(item, time.time()):
            try:
                item = load_order_item(market, order, row, info, settings, now, distances)
            except EveToolsError as exc:
                item = None
                row.update(action="REVIEW", reason="MARKET_DATA_UNAVAILABLE", detail=str(exc))
        refreshed.append((order, row, info, item))
    now = time.time()
    ownership_stale = any(meta["expires"] <= now for meta in ownership_sources.values())
    rows, warnings = [], []
    if ownership_stale:
        warnings.append("OWNERSHIP_STALE Active-order data expired during this check.")
    for order, previous_row, info, item in refreshed:
        row = order_details(order, info, int(now))
        if row["side"] == "sell" and ownership_stale:
            reviewed = dict(row, action="REVIEW", reason="OWNERSHIP_STALE")
        elif item is not None and row["remaining_days"] > 0:
            reviewed = evaluate_fresh_item(order, row, item, owned_ids, settings, now)
        elif previous_row.get("reason") == "MARKET_DATA_UNAVAILABLE":
            reviewed = dict(row, action="REVIEW", reason="MARKET_DATA_UNAVAILABLE", detail=previous_row["detail"])
        else:
            reviewed = evaluate_order(order, row, {}, owned_ids, settings, fresh_ownership=not access_warnings)
        warnings.extend(f'ORDER_MARKET_UNAVAILABLE {row["order_id"]} {place} {error}'
                        for place, error in reviewed.get("market_errors", {}).items())
        if reviewed.get("keep_below_explicit_floor"):
            warnings.append(f'KEEP_BELOW_EXPLICIT_FLOOR {row["order_id"]} {row["item"]} '
                            f'net={display(reviewed["keep_unit_net"])} ISK/unit '
                            f'floor={display(reviewed["explicit_net_floor"])} ISK/unit')
        if reviewed.get("unresolved_bid_ranges"):
            warnings.append(f'BID_RANGE_UNVERIFIED {row["order_id"]} immediate quotes exclude unresolved bids')
        rows.append(reviewed)
    return rows, warnings


ACTION_LABELS = {"KEEP": "Keep", "RELIST": "Relist", "CANCEL_JITA": "Sell in Jita",
                 "CANCEL_BUYBACK": "Buyback", "REVIEW": "Review", "MONITOR": "Monitor"}


def action_label(row):
    label = ACTION_LABELS[row["action"]]
    if row["reason"] == "TARGET_MISSED":
        return "Keep (slow)"
    if row["action"] == "RELIST":
        return f'{label} @ {display(row["recommendation"]["price"])}'
    return label


def table(report, check):
    rows = report["orders"]
    if not rows:
        return "No active orders.\n"
    if not check:
        return table_text(("Order ID", "Owner", "Item", "Hub / station", "Side", "Units", "Price", "Days left"), [
            (str(r["order_id"]), r["owner"], r["item"], r["hub"] or str(r["location_id"]),
             r["side"], display(r["quantity"]), display(r["price"]), display(r["remaining_days"]))
            for r in rows
        ], text_columns=(1, 2, 3, 4))
    return f'Order check · {report["target_days"]:g}-day clearance target\n\n' + table_text(
        ("Item", "Order ID", "Hub", "Units", "Price", "ETA (d)", "Expiry (d)", "Action"), [
            (r["item"], str(r["order_id"]), r["hub"] or str(r["location_id"]), display(r["quantity"]),
             display(r["price"]), display(r.get("keep_days")), display(r["remaining_days"]), action_label(r))
            for r in rows
        ], text_columns=(0, 2, 7))


def explain(report):
    rows = report["orders"]
    checks = [r for r in rows if "keep_days" in r]
    if checks:
        print("\nQueue and estimated net proceeds", file=sys.stderr)
        comparisons = []
        for row in checks:
            best = {}
            for choice in row["alternatives"]:
                action = choice["action"]
                best[action] = max(best.get(action, choice["net"]), choice["net"])
            if row["action"] == "RELIST":
                best["RELIST"] = row["recommendation"]["net"]
            comparisons.append((row["item"], str(row["order_id"]), display(row["ahead"]),
                                display(row["newer_ahead"]), display(best.get("KEEP"), 0),
                                display(best.get("RELIST"), 0), display(best.get("CANCEL_JITA"), 0),
                                display(best.get("CANCEL_BUYBACK"), 0)))
        headers = ("Item", "Order ID", "Ahead", "Newer", "Keep ISK", "Relist ISK", "Jita ISK", "Buyback ISK")
        sys.stderr.write(table_text(headers, comparisons, text_columns=(0,)))

    attention = [row for row in rows if row["action"] not in ("KEEP", "MONITOR") or row["reason"] == "TARGET_MISSED"]
    if attention:
        print("\nOrders to look at", file=sys.stderr)
    reasons = {
        "TARGET_MISSED": "No qualifying reprice reached the clearance target.",
        "CLEARANCE_TARGET": "The proposed price meets the clearance target.",
        "NET_GAIN_ABOVE_THRESHOLD": "Repricing clears the net-gain threshold after fees.",
        "ORDER_BOOK_CHANGED": "The public book disagrees with the active order feed.",
        "UNSUPPORTED_STATION": "Pricing advice is available at supported NPC trade hubs.",
        "MARKET_DATA_UNAVAILABLE": "Required market data could not be loaded.",
        "NO_VIABLE_ALTERNATIVE": "No priced alternative passed the checks.",
        "JITA_IMMEDIATE_SALE": "Jita has the highest net proceeds among the qualifying options.",
        "CORPORATION_BUYBACK": "Buyback has the highest net proceeds among the qualifying options.",
    }
    for row in attention:
        print(f'  {row["item"]} ({row["order_id"]}) · {action_label(row)}', file=sys.stderr)
        reason = row["reason"]
        if reason == "NEWER_ORDERS_THREATEN_EXPIRY":
            print(f'    Newer orders push clearance from {display(row["days_without_newer"])} '
                  f'to {display(row["keep_days"])} days, past expiry.', file=sys.stderr)
        else:
            print(f'    {reasons.get(reason, reason.replace("_", " ").capitalize() + ".")}', file=sys.stderr)
        rec = row.get("recommendation", {})
        if row["action"] == "RELIST":
            print(f'    Clears in {display(rec["days"])} days · {display(rec["relist_fee"])} ISK fee · '
                  f'{rec["gain_pct"]:+.2f}% net vs keep', file=sys.stderr)
        elif row["action"] == "CANCEL_JITA":
            print(f'    {rec["freight_trips"]} DST trips · {display(rec["freight"], 0)} ISK freight', file=sys.stderr)
            steps = row["jita_execution"]["submissions"]
            if len(steps) > 1:
                parts = (f'{display(step["quantity"])} at {display(step["limit"])} ISK' for step in steps)
                print(f'    Separate sales in this order · {" then ".join(parts)}', file=sys.stderr)
        elif row["action"] == "CANCEL_BUYBACK":
            print("    Estimated corporation buyback with no freight charge.", file=sys.stderr)
        elif row.get("relist_floor") is not None and row.get("relist_ceiling") is not None:
            print(f'    Relist limits {display(row["relist_floor"])}–{display(row["relist_ceiling"])} ISK/unit.',
                  file=sys.stderr)
        if "detail" in row:
            print(f'    {row["detail"]}', file=sys.stderr)

    if checks:
        print("\nGlossary", file=sys.stderr)
        entries = (
            ("ETA (d)", "Estimated days for the current order to sell at its current price."),
            ("Expiry (d)", "Days remaining before the current order expires."),
            ("Ahead", "Cheaper units and equal-priced units with earlier or uncertain priority."),
            ("Newer", "Units in that queue added since your order was issued."),
            ("Keep ISK", "Estimated proceeds after tax if the current order clears before expiry."),
            ("Relist ISK", "Estimated proceeds after tax and the order modification fee."),
            ("Jita ISK", "Estimated proceeds from Jita buy orders after tax and freight."),
            ("Buyback ISK", "Estimated net corporation buyback proceeds with no freight charge."),
            ("—", "No qualifying option or insufficient data."),
        )
        for term, definition in entries:
            print(f"  {term:<11}  {definition}", file=sys.stderr)


def main(args):
    try:
        settings = settings_for(args)
        check = args.order_command == "check"
        warnings = []
        if check and settings["relist_discount"] is None:
            warnings.append(f"RELIST_DISCOUNT_DEFAULT using the {BASE_RELIST_DISCOUNT:.0%} base discount. "
                            "Set [multisell] relist_discount or pass --relist-discount for your character.")
        if check:
            floor_path = settings["floor_file"]
            if floor_path and args.output and Path(floor_path).resolve() == args.output.resolve():
                raise ValueError("Floor input and order output paths must be distinct")
            settings["order_floors"] = read_floors(floor_path)
        with database(cache_dir(), "esi.sqlite3") as db:
            market = Market(db)
            ownership = Ownership(market, settings["characters"])
            identity_sources = market.sources.copy()
            for attempt in range(2 if check else 1):
                market.sources.clear()
                orders, access_warnings, feeds = active_orders(ownership)
                ownership_sources = market.sources.copy()
                inputs, input_warnings = load_order_inputs(market, orders, args, settings,
                                                          can_check=check and not access_warnings)
                if check:
                    rows, check_warnings = check_orders(market, orders, inputs, settings,
                                                        ownership_sources, access_warnings)
                    if attempt == 0 and any(row["reason"] == "OWNERSHIP_STALE" for row in rows):
                        continue
                else:
                    rows = [row for _, row, _, _ in inputs if row["remaining_days"] > 0]
                    check_warnings = []
                break
            warnings.extend(access_warnings + input_warnings + check_warnings)
            defaults = {row["hub"]: {name: row["fees"][name] for name, source in row["fee_sources"].items()
                                     if source == "npc_default"}
                        for row in rows if "npc_default" in row.get("fee_sources", {}).values()}
            for hub, rates in sorted(defaults.items()):
                applied = ", ".join(f"{name.replace('_', ' ')} {rate:.2%}" for name, rate in rates.items())
                warnings.append(f"NPC_FEE_DEFAULTS {hub} uses {applied}. Set [multisell.fees_by_hub.{hub}].")
            unavailable = sum(row.get("reason") in ("STALE_MARKET_DATA", "OWNERSHIP_STALE", "MARKET_DATA_UNAVAILABLE")
                              for row in rows)
            report = dict(orders=rows, warnings=warnings, sources=identity_sources | market.sources,
                          relist_minimum_gain_pct=settings["relist_minimum_gain_pct"],
                          target_days=settings["order_target_days"] or settings["horizon"])
        for warning in warnings:
            print(f"WARNING {warning}", file=sys.stderr)
        write_output(args.output, json_text(report) if args.format == "json" else table(report, check))
        if check and args.explain:
            explain(report)
        return 1 if not feeds or unavailable and unavailable == len(rows) else 3 if unavailable or access_warnings else 0
    except (ValueError, DecimalException, TypeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except (EveToolsError, OSError, sqlite3.Error, KeyError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
