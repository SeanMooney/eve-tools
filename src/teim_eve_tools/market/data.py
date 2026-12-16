import json
import os
import sqlite3
import time
from collections.abc import Iterator
from contextlib import closing, contextmanager
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import urlencode
from uuid import uuid4

from ..errors import EveToolsError
from ..http import EveHTTPError, request_json
from ..paths import private_directory


ROOT = "https://esi.evetech.net/latest"
COMPATIBILITY_DATE = "2025-12-16"
HUBS = {"amarr": (10000043, 60008494), "jita": (10000002, 60003760),
        "dodixie": (10000032, 60011866), "rens": (10000030, 60004588),
        "hek": (10000042, 60005686)}


@contextmanager
def database(directory: Path, name: str) -> Iterator[sqlite3.Connection]:
    private_directory(directory)
    path = directory / name
    fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    os.close(fd)
    if os.name == "posix":
        path.chmod(0o600)
    with closing(sqlite3.connect(path)) as connection:
        connection.execute("PRAGMA foreign_keys=ON")
        yield connection


def timestamp(value):
    try:
        return int(parsedate_to_datetime(value).timestamp()) if value else None
    except (ValueError, TypeError, OverflowError):
        return None


def market_key(route, params=None, partition=None):
    return json.dumps([ROOT, COMPATIBILITY_DATE, route, sorted((params or {}).items()), partition])


class Market:
    def __init__(self, connection, *, offline=False, clock=time.time, request=request_json):
        self.db = connection
        self.clock = clock
        self.request = request
        self.offline = offline
        self.sources = {}
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS generations (
                key TEXT PRIMARY KEY, expires INTEGER NOT NULL, pages TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS leases (
                key TEXT PRIMARY KEY, holder TEXT NOT NULL, until INTEGER NOT NULL
            );
            PRAGMA user_version=1;
        """)
        if not offline:
            with self.db:
                self.db.execute("DELETE FROM generations WHERE expires < ?", (clock() - 7 * 86400,))

    def _fetch(self, url, headers, **options):
        for attempt in range(3):
            try:
                payload, response = self.request(url, headers=headers, exact_prices=True, timeout=15, **options)
                return payload, response, False
            except EveHTTPError as exc:
                if exc.status == 304:
                    return None, exc.headers, True
                if exc.status not in (420, 429, 500, 502, 503, 504) or attempt == 2:
                    raise
                delay = exc.headers.get("Retry-After")
                if delay and delay.isdigit():
                    seconds = int(delay)
                elif delay and timestamp(delay) is not None:
                    seconds = max(0, timestamp(delay) - self.clock())
                elif exc.status in (420, 429):
                    raise
                else:
                    seconds = 2 ** attempt
                if seconds > 5:
                    raise
                time.sleep(seconds)

    def route_distance(self, origin, destination):
        route = f"/route/{origin}/{destination}"
        options = {"preference": "Shorter", "security_penalty": 50}
        result = self.get(route, params=options, static=True, route_post=True)
        systems = result.get("route") if isinstance(result, dict) else result
        if not isinstance(systems, list) or not systems or systems[0] != origin or systems[-1] != destination:
            raise EveToolsError("Could not verify the endpoints of the ESI route")
        return len(systems) - 1

    def get(self, route, *, params=None, paginated=False, partition=None, token=None, static=False, force=False,
            route_post=False):
        params = dict(params or {})
        key = market_key(route, params, "route_post" if route_post else partition)
        holder = uuid4().hex
        for attempt in range(11):
            with self.db:
                cached = self.db.execute("SELECT expires, pages FROM generations WHERE key=?", (key,)).fetchone()
                if cached and (self.offline or not force and self.clock() < cached[0]):
                    return self._result(key, json.loads(cached[1]), "cache")
                if self.offline:
                    raise EveToolsError(f"No cached data for {route}")
                self.db.execute("DELETE FROM leases WHERE key=? AND until<=?", (key, self.clock()))
                lock = self.db.execute("INSERT OR IGNORE INTO leases VALUES (?, ?, ?)",
                                       (key, holder, self.clock() + 180))
            if lock.rowcount:
                break
            if attempt == 10:
                raise EveToolsError(f"Cache refresh still in progress for {route}")
            time.sleep(.2)

        try:
            old = json.loads(cached[1]) if cached else []
            pages = []
            number = count = 1
            while number <= count:
                headers = {"X-Compatibility-Date": COMPATIBILITY_DATE}
                if token:
                    headers["Authorization"] = "Bearer " + token
                prior = old[number - 1] if number <= len(old) else {}
                if prior.get("etag"):
                    headers["If-None-Match"] = prior["etag"]
                query = {**params, "page": number} if paginated else params
                url = ROOT + route + ("?" + urlencode(query) if query else "")
                options = {}
                if route_post:
                    url = ROOT.removesuffix("/latest") + route
                    headers["Content-Type"] = "application/json"
                    options = {"method": "POST", "data": json.dumps(params).encode()}
                    headers.pop("If-None-Match", None)
                payload, response, unchanged = self._fetch(url, headers, **options)
                if unchanged and not prior:
                    raise EveToolsError(f"ESI returned 304 without a cached page for {route}")
                now = int(self.clock())
                expiry = timestamp(response.get("Expires"))
                if unchanged and expiry is None and prior["expires"] > self.clock():
                    # A forced 304 can retain the original expiry if ESI supplies no new one.
                    expiry = prior["expires"]
                if unchanged and (expiry is None or expiry <= self.clock()) and prior["expires"] <= self.clock():
                    # The cache entry already expired. Ask for the full body once if
                    # the conditional response did not establish a new expiry.
                    headers.pop("If-None-Match", None)
                    payload, response, unchanged = self._fetch(url, headers, **options)
                    expiry = timestamp(response.get("Expires"))
                    now = int(self.clock())
                    if unchanged:
                        raise EveToolsError(f"ESI revalidation did not supply a fresh response for {route}")
                if expiry is None and static:
                    expiry = now + 86400
                if expiry is None or expiry <= self.clock():
                    raise EveToolsError(f"ESI freshness could not be established for {route}")
                page_count = int(response.get("X-Pages", prior["count"] if unchanged else 1)) if paginated else 1
                modified = timestamp(response.get("Last-Modified")) or (prior.get("modified") if unchanged else None)
                if number == 1:
                    count = page_count
                if not 1 <= count <= 10000 or count != page_count or (
                    count > 1 and (modified is None or pages and modified != pages[0]["modified"])
                ):
                    raise EveToolsError(f"Inconsistent ESI pagination for {route}")
                pages.append(dict(payload=prior["payload"] if unchanged else payload, expires=expiry,
                                  etag=response.get("ETag") or (prior.get("etag") if unchanged else None),
                                  modified=modified, count=count, validated=now,
                                  retrieved=prior["retrieved"] if unchanged else now,
                                  server_date=timestamp(response.get("Date")), unchanged=unchanged))
                number += 1
            expiry = min(page["expires"] for page in pages)
            if expiry <= self.clock():
                raise EveToolsError(f"ESI data expired during pagination for {route}")
            result = self._result(key, pages, "revalidated" if all(p["unchanged"] for p in pages) else "fetched")
            with self.db:
                if not self.db.execute("SELECT 1 FROM leases WHERE key=? AND holder=? AND until>?",
                                       (key, holder, self.clock())).fetchone():
                    raise EveToolsError(f"Cache refresh lease expired for {route}")
                self.db.execute("INSERT OR REPLACE INTO generations VALUES (?, ?, ?)",
                                (key, expiry, json.dumps(pages, default=str)))
            return result
        finally:
            with self.db:
                self.db.execute("DELETE FROM leases WHERE key=? AND holder=?", (key, holder))

    def _result(self, key, pages, source):
        bodies = [page["payload"] for page in pages]
        if len(pages) == 1:
            result = bodies[0]
        else:
            result = [row for body in bodies for row in body]
        if isinstance(result, list) and result and isinstance(result[0], dict) and "order_id" in result[0]:
            orders = {}
            for row in result:
                prior = orders.setdefault(row["order_id"], row)
                if prior != row:
                    raise EveToolsError("Conflicting ESI order IDs")
            result = list(orders.values())
        expires = min(p["expires"] for p in pages)
        self.sources[key] = dict(source=source, expires=expires,
                                 stale=self.clock() >= expires,
                                 validated=min(p["validated"] for p in pages),
                                 modified=min((p["modified"] for p in pages if p["modified"] is not None), default=None))
        # Normalize Decimal values to strings identically on cache hits and misses.
        return json.loads(json.dumps(result, default=str))

    def resolve(self, names):
        # The public search POST has no market freshness requirement.
        resolved = self.type_index()
        missing = [name for name in names if name.casefold() not in resolved]
        if missing and not self.offline:
            for start in range(0, len(missing), 500):
                response, _ = self.request(ROOT + "/universe/ids/", method="POST",
                                           headers={"Content-Type": "application/json",
                                                    "X-Compatibility-Date": COMPATIBILITY_DATE},
                                           data=json.dumps(missing[start:start + 500]).encode())
                for record in response.get("inventory_types", []):
                    resolved[record["name"].casefold()] = record["id"]
            with self.db:
                self.db.execute("CREATE TABLE IF NOT EXISTS type_names (name TEXT PRIMARY KEY, id INTEGER)")
                self.db.executemany("INSERT OR REPLACE INTO type_names VALUES (?, ?)", resolved.items())
        return resolved

    def type_index(self):
        if not self.db.execute("SELECT 1 FROM sqlite_master WHERE name='type_names'").fetchone():
            return {}
        return dict(self.db.execute("SELECT name, id FROM type_names"))
