import json
from collections import Counter
from datetime import datetime
from decimal import Decimal
from uuid import uuid4

from ..auth import valid_access
from ..config import load_tokens
from ..errors import EveToolsError
from ..http import EveHTTPError


def epoch(value):
    return int(datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp())


def order_matches_sale(observations, sold, unit_price):
    # A reprice changes the issue time and renews the order's duration.
    applicable = ((issued, order) for issued, order in observations if issued <= sold)
    latest = max(applicable, key=lambda version: version[0], default=None)
    if latest is None:
        return False
    issued, order = latest
    duration = order.get("duration")
    return duration is not None and sold < issued + duration * 86400 and Decimal(order["price"]) == unit_price


class Ownership:
    def __init__(self, market, characters=()):
        self.market = market
        self.accounts = {}
        self.corporations = {}
        for character in characters or (None,):
            saved = load_tokens(character)
            scopes = set(saved.get("scope", "").split())
            wanted = {"esi-markets.read_character_orders.v1", "esi-markets.read_corporation_orders.v1"}
            if not wanted <= scopes:
                label = saved.get("character_name") or saved.get("character_id")
                raise EveToolsError(f"Trading scopes missing for {label}. Run eve-tools auth login --trading.")
            ident = int(saved["character_id"])
            if ident in self.accounts:
                continue
            tokens = valid_access(ident)
            public = market.get(f"/characters/{ident}/", static=True)
            self.accounts[ident] = tokens
            self.corporations.setdefault(int(public["corporation_id"]), []).append(ident)

    def get(self, route, **kwargs):
        _, kind, ident, _ = route.split("/", 3)
        ident = int(ident)
        characters = [ident] if kind == "characters" else self.corporations[ident]
        denied = None
        for character in characters:
            tokens = self.accounts[character]
            partition = [character, sorted(tokens.get("scope", "").split())]
            try:
                return self.market.get(route, partition=partition, token=tokens["access_token"], **kwargs)
            except EveHTTPError as exc:
                if exc.status not in (401, 403):
                    raise
                denied = exc
        raise denied

    def owners(self):
        for character in self.accounts:
            yield "character", character, f"/characters/{character}"
        for corporation in self.corporations:
            yield "corporation", corporation, f"/corporations/{corporation}"

    def active(self):
        return {f"{kind}:{owner}": self.get(path + "/orders/", paginated=True)
                for kind, owner, path in self.owners()}


class History:
    def __init__(self, db, now):
        self.db = db
        self.now = now
        self.cutoff = now - 90 * 86400
        db.executescript("""
            CREATE TABLE IF NOT EXISTS runs (
                id TEXT PRIMARY KEY, recorded INTEGER, valued INTEGER, mode TEXT,
                payload TEXT, output_status TEXT
            );
            CREATE INDEX IF NOT EXISTS runs_recorded ON runs(recorded);
            CREATE TABLE IF NOT EXISTS recommendations (
                run_id TEXT REFERENCES runs(id) ON DELETE CASCADE,
                type_id INTEGER, payload TEXT, PRIMARY KEY(run_id, type_id)
            );
            CREATE TABLE IF NOT EXISTS order_observations (
                owner TEXT, order_id INTEGER, observed INTEGER, payload TEXT,
                PRIMARY KEY(owner, order_id, observed)
            );
            CREATE TABLE IF NOT EXISTS wallet_sales (
                owner TEXT, transaction_id INTEGER, sold INTEGER, payload TEXT,
                PRIMARY KEY(owner, transaction_id)
            );
            CREATE TABLE IF NOT EXISTS sync_state (
                feed TEXT PRIMARY KEY, last_success INTEGER, earliest INTEGER
            );
            CREATE TABLE IF NOT EXISTS attributions (
                owner TEXT, transaction_id INTEGER, order_id INTEGER, run_id TEXT,
                type_id INTEGER, status TEXT, units INTEGER,
                PRIMARY KEY(owner, transaction_id),
                FOREIGN KEY(run_id, type_id) REFERENCES recommendations(run_id, type_id) ON DELETE CASCADE
            );
            PRAGMA user_version=1;
        """)
        with db:
            db.execute("DELETE FROM runs WHERE recorded < ?", (self.cutoff,))
            db.execute("DELETE FROM wallet_sales WHERE sold < ?", (self.cutoff,))
            db.execute("DELETE FROM order_observations WHERE observed < ?", (self.cutoff,))

    def record(self, report, rows):
        run_id = uuid4().hex
        with self.db:
            self.db.execute("INSERT INTO runs VALUES (?, ?, ?, ?, ?, 'pending')",
                            (run_id, self.now, report["valued"], report["mode"], json.dumps(report, default=str)))
            self.db.executemany("INSERT INTO recommendations VALUES (?, ?, ?)",
                                ((run_id, r["type_id"], json.dumps(r, default=str)) for r in rows))
        return run_id

    def status(self, run_id, status):
        with self.db:
            self.db.execute("UPDATE runs SET output_status=? WHERE id=?", (status, run_id))

    def finish(self, run_id, status, report):
        with self.db:
            self.db.execute("UPDATE runs SET output_status=?, payload=? WHERE id=?",
                            (status, json.dumps(report, default=str), run_id))
            self.db.executemany("UPDATE recommendations SET payload=? WHERE run_id=? AND type_id=?",
                                ((json.dumps(row, default=str), run_id, row["type_id"]) for row in report["items"]))

    def _orders(self, owner, rows):
        with self.db:
            self.db.executemany("INSERT OR REPLACE INTO order_observations VALUES (?, ?, ?, ?)",
                                ((owner, r["order_id"], self.now, json.dumps(r)) for r in rows
                                 if not r.get("is_buy_order", False)))

    def _wallet(self, ownership, path, owner, cutoff):
        cursor = None
        sales = []
        earliest = None
        while True:
            params = {"from_id": cursor} if cursor is not None else {}
            batch = ownership.get(path, params=params)
            if not batch:
                break
            earliest = min(epoch(row["date"]) for row in batch)
            sales.extend(row for row in batch
                         if not row["is_buy"] and epoch(row["date"]) >= cutoff
                         and (not owner.startswith("character:") or row.get("is_personal", True)))
            next_cursor = min(row["transaction_id"] for row in batch)
            if earliest < cutoff:
                break
            if cursor is not None and next_cursor >= cursor:
                raise EveToolsError("Wallet cursor did not advance")
            cursor = next_cursor
        with self.db:
            self.db.executemany("INSERT OR IGNORE INTO wallet_sales VALUES (?, ?, ?, ?)",
                                ((owner, row["transaction_id"], epoch(row["date"]), json.dumps(row)) for row in sales))
            self.db.execute("INSERT OR REPLACE INTO sync_state VALUES (?, ?, ?)", (path, self.now, earliest))
        return dict(feed=path, earliest=earliest, sales=len(sales))

    def sync(self, ownership, active, divisions):
        coverage, warnings = [], []
        synced_feeds = 0
        first_run = self.db.execute("""SELECT min(valued) FROM runs
            WHERE mode='live' AND output_status='written'""").fetchone()[0]
        if first_run is None:
            return dict(coverage=coverage, warnings=warnings, attributions=[], synced_feeds=0)
        for kind, ident, route in ownership.owners():
            owner = f"{kind}:{ident}"
            if owner in active:
                self._orders(owner, active[owner])
            try:
                self._orders(owner, ownership.get(route + "/orders/history/", paginated=True))
                synced_feeds += 1
            except EveToolsError as exc:
                warnings.append(f"ORDER_HISTORY_UNAVAILABLE {owner}: {exc}")
            routes = ([route + "/wallet/transactions/"] if kind == "character" else
                      [route + f"/wallets/{division}/transactions/" for division in divisions])
            for path in routes:
                try:
                    checkpoint = self.db.execute("SELECT last_success FROM sync_state WHERE feed=?", (path,)).fetchone()
                    cutoff = max(first_run, checkpoint[0] - 86400) if checkpoint else first_run
                    coverage.append(self._wallet(ownership, path, owner, cutoff))
                    synced_feeds += 1
                except EveToolsError as exc:
                    warnings.append(f"WALLET_UNAVAILABLE {path}: {exc}")
        return dict(coverage=coverage, warnings=warnings, attributions=self.reconcile(), synced_feeds=synced_feeds)

    def reconcile(self):
        listing_candidates = {}
        for run, valued, report, item in self.db.execute("""
                SELECT runs.id, valued, runs.payload, recommendations.payload
                FROM runs JOIN recommendations ON runs.id=recommendations.run_id
                WHERE mode='live' AND output_status='written'"""):
            row, metadata = json.loads(item), json.loads(report)
            if not row.get("included"):
                continue
            for owner in metadata.get("owners", []):
                key = owner, metadata["station_id"], row["type_id"]
                listing_candidates.setdefault(key, []).append((run, valued, row))

        orders = {}
        for owner, order_id, data in self.db.execute(
                "SELECT owner, order_id, payload FROM order_observations ORDER BY observed"):
            row = json.loads(data)
            orders.setdefault((owner, order_id), []).append(row)
        links = {}
        for identity, observations in orders.items():
            first = observations[0]
            key = identity[0], first["location_id"], first["type_id"]
            compatible = [(run, row) for run, valued, row in listing_candidates.get(key, [])
                          if epoch(first["issued"]) >= valued and first["volume_total"] == row["quantity"]
                          and any(Decimal(o["price"]) == Decimal(row["price"]) for o in observations)]
            if len(compatible) == 1:
                links[identity] = compatible[0]

        # Multiple compatible listings could belong to different characters or sales batches.
        link_counts = Counter((run, row["type_id"]) for run, row in links.values())
        links = {order: (run, row) for order, (run, row) in links.items()
                 if link_counts[run, row["type_id"]] == 1}
        versions = {identity: [(epoch(order["issued"]), order) for order in reversed(observations)]
                    for identity, observations in orders.items()}

        counted = {}
        attributed = []
        gross = {}
        fills = {}
        for owner, transaction_id, sold, data in self.db.execute(
                "SELECT owner, transaction_id, sold, payload FROM wallet_sales ORDER BY sold, transaction_id"):
            sale = json.loads(data)
            unit_price = Decimal(sale["unit_price"])
            possible = []
            for identity, observations in orders.items():
                first = observations[0]
                if (identity[0] == owner and first["location_id"] == sale["location_id"]
                    and first["type_id"] == sale["type_id"]
                    and (not sale.get("order_id") or identity[1] == sale["order_id"])
                    and order_matches_sale(versions[identity], sold, unit_price)):
                    possible.append(identity)
            if len(possible) != 1 or possible[0] not in links:
                continue
            identity = possible[0]
            run, row = links[identity]
            used = counted.get(identity, 0) + sale["quantity"]
            if used > orders[identity][0]["volume_total"]:
                continue
            counted[identity] = used
            key = run, row["type_id"]
            gross[key] = gross.get(key, Decimal(0)) + sale["quantity"] * unit_price
            fills.setdefault(key, []).append(sold)
            attributed.append((owner, transaction_id, identity[1], run, row["type_id"],
                               "confirmed" if sale.get("order_id") else "inferred", sale["quantity"]))
        with self.db:
            self.db.execute("DELETE FROM attributions")
            self.db.executemany("INSERT INTO attributions VALUES (?, ?, ?, ?, ?, ?, ?)", attributed)
        summary = {}
        for owner, transaction, order, run, type_id, status, units in attributed:
            key = run, type_id
            value = summary.setdefault(key, dict(run=run, type_id=type_id, confirmed=0, inferred=0,
                                                  gross=gross[key], first_fill=min(fills[key]), latest_fill=max(fills[key])))
            value[status] += units
        return list(summary.values())
