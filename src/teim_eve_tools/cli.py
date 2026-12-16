from __future__ import annotations

import argparse
import csv
import io
import json
import sys
from contextlib import closing
from pathlib import Path
from typing import TextIO

from . import __version__
from .assets import fetch_assets
from .auth import login
from .config import list_characters, load_tokens, remove_character, resolve_client_id, use_character
from .enrich import ESIResolver, build_summary, write_csv
from .errors import EveToolsError
from .market import orders as market_orders
from .market import refresh as market_refresh
from .market import sell as market_sell
from .migrations import migrate_document
from .output import atomic_text_writer


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="eve-tools", description="Read-only EVE Online ESI tools")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    commands = parser.add_subparsers(dest="command", required=True)
    auth = commands.add_parser("auth", help="manage EVE SSO authentication")
    auth_commands = auth.add_subparsers(dest="auth_command", required=True)
    auth_login = auth_commands.add_parser("login", help="authorize one character using PKCE")
    auth_login.add_argument("--client-id", help="application client ID (defaults to EVE_CLIENT_ID or .env)")
    auth_login.add_argument("--port", type=int, default=8765)
    auth_login.add_argument("--no-browser", action="store_true")
    auth_login.add_argument("--trading", action="store_true", help="sign in for read-only market and wallet access")
    auth_commands.add_parser("list", help="list saved characters without showing tokens")
    auth_use = auth_commands.add_parser("use", help="set the default saved character")
    auth_use.add_argument("character", help="saved character name or ID")
    auth_status = auth_commands.add_parser("status", help="show a saved character")
    auth_logout = auth_commands.add_parser("logout", help="remove one local character login")
    for command in (auth_status, auth_logout):
        command.add_argument("--character", help="saved character name or ID (default: current character)")
    assets = commands.add_parser("assets", help="character asset operations")
    asset_commands = assets.add_subparsers(dest="asset_command", required=True)
    export = asset_commands.add_parser("export", help="export all character assets")
    export.add_argument("--format", choices=("json", "jsonl", "csv"), default="json")
    export.add_argument("--output", "-o", type=Path, help="output file (default: stdout)")
    enrich = asset_commands.add_parser("enrich", help="add human-readable metadata to an asset export")
    enrich.add_argument("input", type=Path, help="raw asset export JSON")
    enrich.add_argument("--output", "-o", type=Path, help="enriched JSON file (default: stdout)")
    enrich.add_argument("--csv", type=Path, help="also write a flattened CSV file")
    enrich.add_argument("--summary", action="store_true", help="include summaries grouped by root location")
    migrate = asset_commands.add_parser("migrate", help="upgrade an older export to the current schema")
    migrate.add_argument("input", type=Path, help="raw or enriched asset export JSON")
    migrate_output = migrate.add_mutually_exclusive_group()
    migrate_output.add_argument("--output", "-o", type=Path, help="migrated JSON file (default: stdout)")
    migrate_output.add_argument("--in-place", action="store_true", help="replace the input JSON after migration")
    migrate.add_argument("--csv", type=Path, help="also write a flattened CSV file")
    migrate.add_argument("--summary", action="store_true", help="include summaries grouped by root location")
    for command in (export, enrich, migrate):
        command.add_argument("--character", help="saved character name or ID (default: current character)")
    market = commands.add_parser("market", help="price inventory and inspect market orders")
    market_commands = market.add_subparsers(dest="market_command", required=True)
    market_sell.add_parser(market_commands)
    market_orders.add_parser(market_commands)
    market_refresh.add_parser(market_commands)
    return parser


def _write_export(stream: TextIO, format_name: str, assets: list[dict[str, object]], metadata: dict[str, object]) -> None:
    if format_name == "json":
        json.dump({"metadata": metadata, "assets": assets}, stream, indent=2)
        stream.write("\n")
    elif format_name == "jsonl":
        for asset in assets:
            stream.write(json.dumps(asset, separators=(",", ":")) + "\n")
    else:
        fields = sorted({key for asset in assets for key in asset})
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows(assets)


def run(args: argparse.Namespace) -> int:
    if args.command == "market":
        if args.market_command == "sell":
            return market_sell.main(args)
        if args.market_command == "order":
            return market_orders.main(args)
        return market_refresh.main(args)
    if args.command == "auth" and args.auth_command == "login":
        client_id = resolve_client_id(args.client_id)
        if not client_id:
            raise EveToolsError("Pass --client-id or set EVE_CLIENT_ID in the environment or local .env.")
        tokens = login(client_id, args.port, open_browser=not args.no_browser, trading=args.trading)
        print(f"Authenticated as {tokens.get('character_name') or tokens['character_id']}.")
    elif args.command == "auth" and args.auth_command == "list":
        print(json.dumps(list_characters(), indent=2))
    elif args.command == "auth" and args.auth_command == "use":
        selected = use_character(args.character)
        print(f"Default character is {selected.get('character_name') or selected['character_id']}.")
    elif args.command == "auth" and args.auth_command == "status":
        tokens = load_tokens(args.character)
        print(json.dumps({key: tokens.get(key) for key in ("character_id", "character_name", "scope", "expires_at")}, indent=2))
    elif args.command == "auth" and args.auth_command == "logout":
        removed = remove_character(args.character)
        if removed:
            print(f"Logged out {removed.get('character_name') or removed.get('character_id', 'locally')}.")
        else:
            print("Already logged out.")
    elif args.command == "assets" and args.asset_command == "export":
        assets, metadata = fetch_assets(args.character)
        if args.output:
            with atomic_text_writer(args.output.resolve()) as stream:
                _write_export(stream, args.format, assets, metadata)
            print(f"Exported {len(assets)} assets to {args.output}.", file=sys.stderr)
        else:
            if args.format == "csv" and isinstance(sys.stdout, io.TextIOWrapper):
                sys.stdout.reconfigure(newline="")
            _write_export(sys.stdout, args.format, assets, metadata)
    elif args.command == "assets" and args.asset_command in ("enrich", "migrate"):
        source = args.input.resolve()
        in_place = getattr(args, "in_place", False)
        output = source if in_place else args.output.resolve() if args.output else None
        csv_output = args.csv.resolve() if args.csv else None
        if not in_place and output == source:
            raise EveToolsError("Use assets migrate --in-place to replace the input export.")
        if csv_output is not None and csv_output in (source, output):
            raise EveToolsError("The CSV path must differ from the input and JSON output paths.")
        try:
            document = json.loads(args.input.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise EveToolsError(f"Could not read {args.input}: {exc}") from exc
        with closing(ESIResolver(character=args.character)) as resolver:
            enriched = migrate_document(document, resolver)
        if args.summary:
            enriched["summary"] = build_summary(enriched["assets"])
        if csv_output is not None:
            write_csv(csv_output, enriched["assets"])
            print(f"Wrote CSV to {args.csv}.", file=sys.stderr)
        if output:
            with atomic_text_writer(output) as stream:
                json.dump(enriched, stream, indent=2)
                stream.write("\n")
            action = "Migrated" if args.asset_command == "migrate" else "Enriched"
            print(f"{action} {len(enriched['assets'])} assets to {output}.", file=sys.stderr)
        else:
            json.dump(enriched, sys.stdout, indent=2)
            sys.stdout.write("\n")
    return 0


def main() -> None:
    try:
        raise SystemExit(run(_parser().parse_args()))
    except (EveToolsError, OSError, KeyError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    main()
