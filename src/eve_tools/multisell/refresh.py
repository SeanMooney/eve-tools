import json
import sqlite3
import sys
from contextlib import closing
from decimal import DecimalException
from pathlib import Path

from ..errors import EveToolsError
from ..http import EveHTTPError
from .command import json_text, settings_for, table_text, write_output
from .market import COMPATIBILITY_DATE, HUBS, ROOT, Market, database, market_key
from .tracking import Ownership


def add_parser(commands):
    parser = commands.add_parser("refresh", help="refresh cached market data and optionally your active orders")
    parser.add_argument("--hub", choices=HUBS, help="refresh public market data for this hub")
    parser.add_argument("--type-id", action="append", type=int, help="market type ID to fetch (repeatable)")
    parser.add_argument("--include-own-orders", action="store_true", help="also refresh personal and corporation orders")
    parser.add_argument("--profile", help="choose the selling hub and saved characters for targeted refresh")
    parser.add_argument("--character", dest="characters", action="append", help="saved character name or ID")
    parser.add_argument("--config", type=Path)
    parser.add_argument("--force", action="store_true", help="contact ESI even for fresh entries, using cache validators")
    parser.add_argument("--format", choices=("table", "json"), default="table")
    parser.add_argument("--output", type=Path)


def market_targets(market, hub, type_ids):
    if type_ids:
        region = HUBS[hub][0]
        return sorted({(name, region, ident) for ident in type_ids for name in ("orders", "history")})
    regions = {HUBS[hub][0]} if hub else {region for region, _ in HUBS.values()}
    routes = {f"/markets/{region}/{name}/": (name, region) for region in regions for name in ("orders", "history")}
    targets = set()
    for (key,) in market.db.execute("SELECT key FROM generations"):
        root, version, path, pairs, partition = json.loads(key)
        if (root, version) != (ROOT, COMPATIBILITY_DATE) or partition is not None or path not in routes:
            continue
        name, region = routes[path]
        params = dict(pairs)
        ident = params.get("type_id")
        if type(ident) is not int or ident <= 0:
            continue
        expected = {"type_id": ident, "order_type": "all"} if name == "orders" else {"type_id": ident}
        if params == expected:
            targets.add((name, region, ident))
    return sorted(targets)


def public_results(market, targets, force):
    for name, region, ident in targets:
        route = f"/markets/{region}/{name}/"
        params = {"type_id": ident}
        if name == "orders":
            params["order_type"] = "all"
        try:
            market.get(route, params=params, paginated=name == "orders", force=force)
        except EveToolsError as exc:
            rate_limited = isinstance(exc, EveHTTPError) and exc.status in (420, 429)
            yield dict(resource=route, type_id=ident, source="failed", error=str(exc), rate_limited=rate_limited)
            if rate_limited:
                return
        else:
            yield dict(resource=route, type_id=ident, **market.sources[market_key(route, params)])


def private_results(market, characters, force):
    try:
        ownership = Ownership(market, characters)
    except EveToolsError as exc:
        yield dict(resource="own orders", source="failed", error=str(exc))
        return
    for _, _, path in ownership.owners():
        route = path + "/orders/"
        try:
            ownership.get(route, paginated=True, force=force)
        except EveToolsError as exc:
            yield dict(resource=route, source="failed", error=str(exc))
            if isinstance(exc, EveHTTPError) and exc.status in (420, 429):
                return
        else:
            source = next(meta for key, meta in market.sources.items() if json.loads(key)[2] == route)
            yield dict(resource=route, **source)


def main(args):
    try:
        if args.type_id and any(ident <= 0 for ident in args.type_id):
            raise ValueError("Type IDs must be positive integers")
        include_own = args.include_own_orders or bool(args.characters)
        settings = settings_for(args) if args.type_id or args.profile or include_own else None
        hub = args.hub or (settings["hub"] if args.type_id or args.profile else None)
        with closing(database("CACHE", "esi.sqlite3")) as db:
            market = Market(db)
            targets = market_targets(market, hub, args.type_id)
            results = list(public_results(market, targets, args.force))
            skipped = len(targets) - len(results)
            # If ESI stopped the public refresh, leave private requests for a later run.
            own_orders_skipped = include_own and any(row.get("rate_limited") for row in results)
            if include_own and not own_orders_skipped:
                results.extend(private_results(market, settings["characters"], args.force))
        if args.format == "json":
            output = json_text(dict(results=results, public_skipped=skipped,
                                    own_orders_skipped=own_orders_skipped))
        elif results:
            lines = [(row["resource"], str(row.get("type_id", "—")), row["source"], row.get("error", ""))
                     for row in results]
            output = table_text(("Resource", "Type ID", "Result", "Detail"), lines, text_columns=(0, 2, 3))
            if skipped:
                output += f"Skipped {skipped} public resources after ESI rate limited the refresh.\n"
            if own_orders_skipped:
                output += "Skipped personal and corporation orders after ESI rate limited the refresh.\n"
        else:
            output = "No matching cached market data. Use --hub and --type-id to fetch a specific market.\n"
        write_output(args.output, output)
        failed = sum(row["source"] == "failed" for row in results)
        return 1 if failed and failed == len(results) else 3 if failed or skipped else 0
    except (ValueError, KeyError, TypeError, DecimalException) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except (OSError, sqlite3.Error) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
