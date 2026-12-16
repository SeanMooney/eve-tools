import json
import sqlite3
import unittest
from decimal import Decimal as D
from email.message import Message
from email.utils import formatdate
from pathlib import Path

from fixtures import TempDir
from local_storage import storage_environment

from teim_eve_tools.errors import EveToolsError
from teim_eve_tools.http import EveHTTPError
from teim_eve_tools.market.data import Market
from teim_eve_tools.market.pricing import history_summary, importer_model, previous_tick, recommend
from teim_eve_tools.market.sell import (
    DEFAULTS, dst_trips, evaluate_items, formatted, freight_for, importer_positions, inventory, route_hauling_cost,
)
from teim_eve_tools.market.tracking import History
from teim_eve_tools.paths import state_dir


AMARR_V2 = Path(__file__).parent / "fixtures" / "amarr-v2"


class ProceedsTests(unittest.TestCase):
    def test_batch_compares_only_matching_quantities_with_full_depth(self):
        from teim_eve_tools.market.sell import proceeds_summary

        rows = [
            dict(included=True, gross=D(120), net=D(110), immediate_net=D(100), vs_immediate_pct=D(10)),
            dict(included=True, gross=D(450), net=D(420), immediate_net=D(350), vs_immediate_pct=D(20)),
            dict(included=True, gross=D(600), net=D(570), immediate_net=None, vs_immediate_pct=None),
            dict(included=False, immediate_net=D(9999)),
        ]
        summary = proceeds_summary(rows)
        self.assertEqual((summary["listing_count"], summary["comparable_count"]), (3, 2))
        self.assertEqual((summary["gross"], summary["net"]), (D(1170), D(1100)))
        self.assertEqual((summary["comparable_net"], summary["immediate_net"]), (D(530), D(450)))
        self.assertEqual(summary["vs_immediate_pct"].quantize(D(".01")), D("17.78"))
        rows[0].update(jita_sale_net=D(100), vs_jita_pct=D(10))
        rows[1].update(buyback_total=D(400), vs_buyback_pct=D(5))
        comparisons = proceeds_summary(rows)["comparisons"]
        self.assertEqual(comparisons["jita_sale_net"]["gain_pct"], D(10))
        self.assertEqual(comparisons["jita_sale_net"]["net"], D(110))
        self.assertEqual(comparisons["buyback_total"]["gain_pct"], D(5))
        self.assertEqual(comparisons["buyback_total"]["net"], D(420))


class PricingTests(unittest.TestCase):
    def test_hardened_reference_batch(self):
        quantities = inventory((AMARR_V2 / "inventory.tsv").read_text(encoding="utf-8"))
        market = json.loads((AMARR_V2 / "market.json").read_text(encoding="utf-8"))
        robust = {}
        settings = {**DEFAULTS, "undervalue_threshold": None}
        for name, quantity in quantities.items():
            row = market[name]
            hist = {**row["history"], "recent_count": 7, "long_count": 30}
            for key in ("recent", "long", "mad"):
                hist[key] = D(hist[key])
            asks = [(D(price), units) for price, units in row["asks"]]
            unlisted_volume = row["external_sell_volume"] - sum(units for _, units in asks)
            asks.append((asks[-1][0] * 2, unlisted_volume))
            count = quantity + row["outstanding"]
            bid = D(row["best_bid"])
            v2 = recommend(asks, bid, hist, count, {**settings, "allow_optimistic": True})
            robust[name] = v2["price"]
            if name == "PPD Fullerene Fibers":
                strict = recommend(asks, bid, hist, count, settings)
                self.assertEqual((strict["decision"], strict["reason"]), ("REVIEW", "SLOW_SALE"))
        expected = (AMARR_V2 / "expected-hardening.txt").read_text(encoding="utf-8")
        result = formatted({"items": [{"name": n, "price": p, "included": True} for n, p in robust.items()]}, "import")
        self.assertEqual(result, expected)
        self.assertEqual(sum(quantities[n] * p for n, p in robust.items()), 412441500)

    def test_history_keeps_outliers_but_uses_robust_price_and_spread(self):
        from datetime import date, timedelta

        today = date(2026, 12, 14)
        prices = (90, 95, 100, 105, 200, 105, 95)
        rows = [dict(date=str(today - timedelta(days=day)), average=price, volume=10)
                for day, price in enumerate(prices, 1)]
        rows.append(dict(date=str(today), average=50000, volume=100000))
        result = history_summary(rows, today, 7, 30)
        self.assertEqual(result["recent"], D(100))
        self.assertEqual(result["mad"], D(5))
        self.assertEqual(result["volume"], 70)
        self.assertEqual(result["anomalies"], ["2026-12-09"])
        self.assertEqual(result["regional_vwap"], D(790) / 7)

    def test_independent_price_guardrails(self):
        history = dict(recent=D(100), long=D(100), mad=0, volume=5000, recent_count=7, long_count=30)
        asks = [(D(105), 100), (D(130), 100)]
        for changes, net_floor, cap, expected_ceiling in (
            ({"local_depth": False}, None, None, D(110)),
            ({"local_depth": False, "historical": False}, None, None, None),
            ({"arbitrage": False}, None, D(1), D("104.9")),
            ({"economic_floor": False}, D(1000), None, D("104.9")),
            ({"undervaluation": False}, None, D(80), D(80)),
        ):
            with self.subTest(changes=changes):
                settings = {**DEFAULTS, "guardrails": DEFAULTS["guardrails"] | changes}
                row = recommend(asks, D(50), history, 10, settings, net_floor=net_floor, arbitrage_cap=cap)
                self.assertEqual(row["ceiling"], expected_ceiling)
                self.assertEqual(row["decision"], "LIST")
        settings = {**DEFAULTS, "guardrails": dict.fromkeys(DEFAULTS["guardrails"], False)}
        self.assertEqual(recommend(asks, D(140), history, 10, settings)["reason"], "WOULD_CROSS_BID")

    def test_inventory_accepts_english_thousands_grouping(self):
        clipboard = ("Chiral Structures\t15,360\nElectrolytes\t15,360\n"
                     "Reactive Metals\t15,360\nToxic Metals\t30,720\nWater\t15,360\n")
        self.assertEqual(inventory(clipboard), {
            "Chiral Structures": 15360, "Electrolytes": 15360, "Reactive Metals": 15360,
            "Toxic Metals": 30720, "Water": 15360,
        })
        self.assertEqual(inventory("Water\t1,000,000\nWater\t25"), {"Water": 1000025})
        for quantity in ("15,36", "1,23,456", "0,001", "0", "15.360", "15 360", "-1,000"):
            with self.subTest(quantity=quantity), self.assertRaisesRegex(ValueError, "line 1"):
                inventory(f"Water\t{quantity}")

    def test_tick_and_protection(self):
        self.assertEqual(previous_tick(D(1000000)), D(999900))
        self.assertEqual(inventory("\ufeffCoolant\t2\r\nCoolant\t3"), {"Coolant": 5})
        with self.assertRaisesRegex(ValueError, "line 1"):
            inventory("Coolant 2")
        history = dict(recent=D(10000), long=D(10000), mad=0, volume=5600, recent_count=7, long_count=20)
        settings = {**DEFAULTS, "allow_optimistic": True}
        result = recommend([(D(10000), 50000)], D(9800), history, 1500, settings, net_floor=D(9830))
        self.assertEqual(result["reason"], "FLOOR_CONFLICT")
        self.assertNotIn("price", result)


class FreightTests(unittest.TestCase):
    def test_importer_pays_for_used_space_while_jita_sale_requires_whole_trips(self):
        def item(ident, quantity, volume):
            order = dict(order_id=ident, type_id=ident, price="100", is_buy_order=False,
                         volume_remain=100000, location_id=60003760)
            return dict(type_id=ident, quantity=quantity, info=dict(packaged_volume=volume),
                        books={"jita": [order], "amarr": [dict(order, location_id=60008494)]})

        first = item(1, 20000, "2")
        second = item(2, 22500, "1")
        ownership = {1: ({}, [], False), 2: ({}, [], False)}
        _, shipment = importer_positions([first, second], ownership, DEFAULTS)
        self.assertEqual(shipment["importer_shipment_m3"], D(62500))
        self.assertEqual(shipment["importer_remaining_m3"], D(0))
        self.assertEqual(shipment["importer_shipment_freight"], D(52000000))
        self.assertEqual(shipment["importer_freight_per_m3"], D(832))
        self.assertEqual(freight_for([first, second], DEFAULTS), (D(52000000), D(62500)))

        second["quantity"] += 1
        _, shipment = importer_positions([first, second], ownership, DEFAULTS)
        self.assertEqual(shipment["importer_shipment_m3"], D(62501))
        self.assertEqual(shipment["importer_dst_loads"], 2)
        self.assertEqual(shipment["importer_remaining_m3"], D(62499))
        self.assertEqual(shipment["importer_shipment_freight"], D(52000832))
        self.assertEqual(freight_for([first, second], DEFAULTS), (D(104000000), D(62501)))
        self.assertEqual(dst_trips(D(0), DEFAULTS), 0)

        second["books"]["jita"] = []
        _, shipment = importer_positions([first, second], ownership, DEFAULTS)
        self.assertEqual(shipment["importer_shipment_m3"], D(40000))
        self.assertEqual(shipment["importer_shipment_freight"], D(33280000))
        self.assertEqual(shipment["importer_freight_per_m3"], D(832))
        first["info"]["packaged_volume"] = ".19"
        _, small_lot = importer_positions([first], ownership, DEFAULTS)
        self.assertEqual(small_lot["importer_freight_per_m3"] * D(".19"), D("158.08"))


class OwnershipTests(unittest.TestCase):
    def test_cross_hub_requires_depth_and_rejects_cap_below_floor(self):
        from datetime import datetime, timedelta, timezone

        now = datetime.now(timezone.utc)
        history = [dict(date=(now.date() - timedelta(days=i)).isoformat(), average="10000", volume=5000)
                   for i in range(1, 31)]
        local = dict(order_id=1, type_id=9832, location_id=60008494, price="10500",
                     is_buy_order=False, volume_remain=5000)
        reference = dict(local, order_id=2, location_id=60003760, price="9400")
        item = dict(type_id=9832, quantity=100, info=dict(name="Coolant", packaged_volume="1"),
                    books={"amarr": [local]}, history=history)
        floors = {"9832": {"buyback_net": "8000"}}
        settings = {**DEFAULTS, "importer_hauling_cost": D(0),
                    "importer_sales_tax": D(".021"), "importer_broker_fee": D(".009")}
        unavailable, = evaluate_items([item], {}, settings, now.timestamp(), floors=floors)
        self.assertEqual(unavailable["reason"], "ARBITRAGE_DATA_UNAVAILABLE")
        self.assertFalse(unavailable["included"])
        item["books"]["jita"] = [dict(reference, volume_remain=99)]
        insufficient, = evaluate_items([item], {}, settings, now.timestamp(), floors=floors)
        self.assertFalse(insufficient["included"])
        item["books"]["jita"] = [reference]
        default, = evaluate_items([item], {}, DEFAULTS, now.timestamp(), floors=floors)
        self.assertEqual(default["importer_haul_total"], D(83200))
        self.assertEqual(default["importer_haul_per_unit"], D(832))
        turned_off = {**DEFAULTS, "guardrails": DEFAULTS["guardrails"] | {"arbitrage": False}}
        without_jita = {**item, "books": {"amarr": [local]}}
        skipped, = evaluate_items([without_jita], {}, turned_off, now.timestamp(), floors=floors)
        self.assertTrue(skipped["included"])
        self.assertNotIn("arbitrage_cap", skipped)
        priced, = evaluate_items([item], {}, settings, now.timestamp(), floors=floors)
        self.assertTrue(priced["included"])
        self.assertLessEqual(priced["price"], priced["arbitrage_cap"])
        self.assertIn("ARBITRAGE_CAP_BINDING", priced["warnings"])
        floors["9832"]["buyback_net"] = "10100"
        conflict, = evaluate_items([item], {}, settings, now.timestamp(), floors=floors)
        self.assertEqual(conflict["reason"], "FLOOR_CONFLICT")
        self.assertFalse(conflict["included"])
        self.assertEqual(conflict["alternative"], {
            "action": "BUYBACK", "net_per_unit": D(10100), "net_total": D(1010000), "estimated": False,
        })
        floors["9832"]["unit_cost"] = "11000"
        too_low, = evaluate_items([item], {}, settings, now.timestamp(), floors=floors)
        self.assertNotIn("alternative", too_low)

    def test_duplicate_shared_order_and_raw_book_on_conflict(self):
        from datetime import datetime, timedelta, timezone

        now = int(datetime.now(timezone.utc).timestamp())
        today = datetime.fromtimestamp(now, timezone.utc).date()
        own = dict(order_id=10, type_id=9832, location_id=60008494, price="10000",
                   is_buy_order=False, volume_remain=500)
        ask = dict(own, order_id=11, price="10100", volume_remain=5000)
        buy = dict(own, order_id=12, price="9000", is_buy_order=True)
        item = dict(type_id=9832, quantity=100, info=dict(name="Coolant", packaged_volume="1"),
                    books={"amarr": [own, ask, buy],
                           "jita": [dict(ask, order_id=20, location_id=60003760)]},
                    history=[dict(date=(today - timedelta(days=i)).isoformat(), average="10000", volume=5000)
                             for i in range(1, 31)])
        settings = dict(DEFAULTS)
        row, = evaluate_items([item], {"character:1": [buy], "corporation:2": [own, own]},
                              settings, now, floors={"9832": {"buyback_net": "8000"}})
        self.assertEqual(row["outstanding"], 500)
        self.assertEqual(row["best_ask"], D(10100))
        self.assertIsNone(row["best_bid"])
        conflicted = dict(own, volume_remain=501)
        raw, = evaluate_items([item], {"character:1": [buy], "corporation:2": [conflicted]},
                              settings, now, floors={"9832": {"buyback_net": "8000"}})
        self.assertIsNone(raw["outstanding"])
        self.assertEqual(raw["best_ask"], D(10000))
        self.assertEqual(raw["best_bid"], D(9000))
        self.assertIn("OWNERSHIP_INCOMPLETE", raw["warnings"])


class CacheTests(unittest.TestCase):
    def test_304_without_new_expiry_retries_without_validator(self):
        now = [1000]
        requests = []

        def request(url, headers, **options):
            requests.append(dict(headers))
            response = Message()
            if len(requests) == 2:
                raise EveHTTPError(304, response, "unchanged")
            response["Expires"] = formatdate(now[0] + 30, usegmt=True)
            response["ETag"] = '"a"'
            return [{"price": D(len(requests))}], response

        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        market = Market(db, clock=lambda: now[0], request=request)
        self.assertEqual(market.get("/book"), [{"price": "1"}])
        now[0] = 1030
        self.assertEqual(market.get("/book"), [{"price": "3"}])
        self.assertIn("If-None-Match", requests[1])
        self.assertNotIn("If-None-Match", requests[2])


    def test_expiry_and_304(self):
        now = [1000]
        calls = []

        def request(url, headers, **options):
            calls.append(headers)
            response = Message()
            response["Expires"] = formatdate(now[0] + 30, usegmt=True)
            response["ETag"] = '"a"'
            if len(calls) > 2:
                raise EveToolsError("network unavailable")
            if len(calls) == 2:
                raise EveHTTPError(304, response, "unchanged")
            return [{"price": D("1.23")}], response

        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        market = Market(db, clock=lambda: now[0], request=request)
        expected = [{"price": "1.23"}]
        self.assertEqual(market.get("/book"), expected)
        now[0] = 1029
        self.assertEqual(market.get("/book"), expected)
        self.assertEqual(len(calls), 1)
        now[0] = 1030
        self.assertEqual(market.get("/book"), expected)
        self.assertEqual(calls[-1]["If-None-Match"], '"a"')
        now[0] = 1060
        with self.assertRaises(EveToolsError):
            market.get("/book")
        offline = Market(db, offline=True, clock=lambda: now[0], request=request)
        self.assertEqual(offline.get("/book"), expected)
        self.assertTrue(next(iter(offline.sources.values()))["stale"])

    def test_rejects_mixed_pages(self):
        def request(url, **options):
            response = Message()
            response["Expires"] = formatdate(2000, usegmt=True)
            response["X-Pages"] = "2"
            response["Last-Modified"] = formatdate(1000 if "page=1" in url else 1001, usegmt=True)
            return [], response

        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        market = Market(db, clock=lambda: 1200, request=request)
        with self.assertRaisesRegex(EveToolsError, "pagination"):
            market.get("/book", paginated=True)
        self.assertEqual(db.execute("SELECT COUNT(*) FROM generations").fetchone()[0], 0)


class TrackingTests(unittest.TestCase):
    def test_partial_fills_idempotent(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.execute("PRAGMA foreign_keys=ON")
        history = History(db, 1000000000)
        run_id = history.record(dict(mode="live", valued=1000000000, station_id=2, owners=["corporation:3"]),
                                [dict(type_id=1, price=D(100), quantity=10, included=True)])
        history.status(run_id, "written")
        history._orders("corporation:3", [dict(order_id=5, type_id=1, location_id=2, price=100, volume_total=10,
                                              issued="2001-09-09T01:46:41Z", duration=1)])
        with db:
            for id_, quantity in ((1, 3), (2, 4)):
                sale = dict(location_id=2, type_id=1, unit_price=100, quantity=quantity)
                db.execute("INSERT INTO wallet_sales VALUES (?, ?, ?, ?)",
                           ("corporation:3", id_, 1000000010 + id_, json.dumps(sale)))
        first = history.reconcile()
        self.assertEqual(first, history.reconcile())
        self.assertEqual((first[0]["inferred"], first[0]["gross"]), (7, 700))
        History(db, 1000000000 + 90 * 86400 + 1)
        self.assertEqual(db.execute("SELECT COUNT(*) FROM runs").fetchone()[0], 0)
        self.assertEqual(db.execute("SELECT COUNT(*) FROM attributions").fetchone()[0], 0)

    def test_sales_match_price_and_duration_in_effect_at_sale_time(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        issued = 1000000000
        history = History(db, issued)
        owner = "character:3"
        order = dict(order_id=5, type_id=1, location_id=2, price=100, volume_total=10,
                     issued="2001-09-09T01:46:40Z", duration=1)
        run_id = history.record(dict(mode="live", valued=issued, station_id=2, owners=[owner]),
                                [dict(type_id=1, price=D(100), quantity=10, included=True)])
        history.status(run_id, "written")
        history._orders(owner, [order])
        history.now = issued + 3600
        history._orders(owner, [dict(order, price=110, issued="2001-09-09T02:46:40Z",
                                     state="expired")])

        cases = (
            (100, 3599, None),       # Original price during the first issue.
            (100, 3601, None),       # Old price after modification.
            (110, 3599, None),       # New price before modification.
            (110, 86401, 5),         # Still active after its original expiry.
            (110, 90000, None),      # At the renewed expiry.
            (110, 90001, 5),         # After expiry even with the order ID.
        )
        with db:
            for transaction, (price, elapsed, order_id) in enumerate(cases, 1):
                sale = dict(location_id=2, type_id=1, unit_price=price, quantity=1, order_id=order_id)
                db.execute("INSERT INTO wallet_sales VALUES (?, ?, ?, ?)",
                           (owner, transaction, issued + elapsed, json.dumps(sale)))
        result, = history.reconcile()
        self.assertEqual((result["inferred"], result["confirmed"], result["gross"]), (1, 1, 210))
        self.assertEqual(result["latest_fill"], issued + 86401)


class CommandTests(unittest.TestCase):
    def test_sync_reports_total_and_partial_feed_failures(self):
        import contextlib
        import io
        import os
        from unittest.mock import patch

        from teim_eve_tools.cli import _parser, run

        args = _parser().parse_args(["market", "sell", "sync"])
        with TempDir() as temporary:
            directory = temporary.path
            env = storage_environment(directory)
            for active, completed, status in (({}, 0, 1), ({"character:1": []}, 0, 3), ({}, 1, 3)):
                with (self.subTest(status=status, completed=completed),
                      patch.dict(os.environ, env),
                      patch("teim_eve_tools.market.sell.get_ownership",
                            return_value=(object(), active, ["OWNERSHIP_INCOMPLETE"] if not active else [])),
                      patch.object(History, "sync", return_value={"warnings": ["WALLET_UNAVAILABLE"], "synced_feeds": completed}),
                      contextlib.redirect_stdout(self.enterContext(io.StringIO())) as result,
                      contextlib.redirect_stderr(self.enterContext(io.StringIO()))):
                    self.assertEqual(run(args), status)
                    self.assertEqual(json.loads(result.getvalue())["exit_status"], status)

    def test_expired_optional_market_is_dropped_without_removing_required_quotes(self):
        from teim_eve_tools.market.sell import omit_expired_comparisons
        from teim_eve_tools.market.data import HUBS, market_key

        item = {"type_id": 1, "books": {"amarr": [], "jita": [], "hek": []}}
        sources = {market_key(f"/markets/{HUBS[hub][0]}/orders/", {"type_id": 1, "order_type": "all"}):
                   {"expires": 1000} for hub in item["books"]}
        dropped = omit_expired_comparisons([item], sources, DEFAULTS, 1000)
        self.assertEqual(set(item["books"]), {"amarr", "jita"})
        self.assertEqual(len(dropped), 1)
        self.assertIn("Comparison quote expired", item["errors"]["hek"])

    def test_import_rechecks_freshness_at_publication(self):
        import contextlib
        import io
        import os
        import tempfile
        from datetime import date, timedelta
        from unittest.mock import patch

        from teim_eve_tools.cli import _parser, run
        from teim_eve_tools.market.data import HUBS, market_key

        evaluated_at = 1767225600  # 2026-01-01 UTC
        record = History.record
        open_temporary = tempfile.NamedTemporaryFile

        for case in ("pipe", "file", "optional"):
            with self.subTest(case=case), TempDir() as temporary:
                directory = temporary.path
                root = Path(directory)
                config = storage_environment(directory)
                report_path = root / "report.json"
                output_path = root / "prices.txt"
                output_path.write_text("existing output\n", encoding="utf-8")
                now = evaluated_at

                def get(market, route, **kwargs):
                    if route.startswith("/universe/types/"):
                        return dict(name="Coolant", market_group_id=1335, packaged_volume="1")
                    if route.endswith("/history/"):
                        return [dict(date=str(date(2026, 1, 1) - timedelta(days=day)), average="100", volume=5000)
                                for day in range(1, 31)]
                    is_jita = str(HUBS["jita"][0]) in route
                    expires_soon = is_jita != (case == "optional")
                    key = market_key(route, kwargs["params"])
                    market.sources[key] = {"expires": evaluated_at + (1 if expires_soon else 10)}
                    station = HUBS["jita" if is_jita else "amarr"][1]
                    return [dict(order_id=1, location_id=station, price="100", volume_remain=500),
                            dict(order_id=2, location_id=station, price="55", volume_remain=500, is_buy_order=True)]

                def record_run(history, report, rows):
                    nonlocal now
                    result = record(history, report, rows)
                    if case != "file":
                        now += 2
                    return result

                def temporary_file(*args, **kwargs):
                    stream = open_temporary(*args, **kwargs)
                    if kwargs["prefix"] == ".prices.txt.":
                        close = stream.close

                        def close_after_expiry():
                            nonlocal now
                            close()
                            now = evaluated_at + 2

                        stream.close = close_after_expiry
                    return stream

                options = ["market", "sell", "--public-only", "--hub", "jita", "--report", str(report_path)]
                if case == "file":
                    options += ["--output", str(output_path)]
                if case == "optional":
                    options += ["--compare-hub", "amarr"]

                with (patch.dict(os.environ, config), patch.object(Market, "get", get),
                      patch.object(Market, "resolve", return_value={"coolant": 9832}),
                      patch.object(History, "record", record_run),
                      patch("teim_eve_tools.market.sell.time.time", side_effect=lambda: now),
                      patch("teim_eve_tools.output.tempfile.NamedTemporaryFile", side_effect=temporary_file),
                      patch("sys.stdin", self.enterContext(io.StringIO("Coolant\t3\n"))),
                      contextlib.redirect_stdout(self.enterContext(io.StringIO())) as output,
                      contextlib.redirect_stderr(self.enterContext(io.StringIO())) as diagnostics):
                    self.assertEqual(run(_parser().parse_args(options)), 0 if case == "optional" else 1)

                report = json.loads(report_path.read_text(encoding="utf-8"))
                self.assertEqual(output_path.read_text(encoding="utf-8"), "existing output\n")
                self.assertTrue(report["items"][0]["included"])
                with (patch.dict(os.environ, config),
                      contextlib.closing(sqlite3.connect(state_dir() / "history.sqlite3")) as db):
                    output_status, saved = db.execute("SELECT output_status, payload FROM runs").fetchone()
                self.assertEqual(json.loads(saved), report)
                if case == "optional":
                    self.assertRegex(output.getvalue(), r"^Coolant [\d.]+\n$")
                    self.assertTrue(report["items"][0]["exported"])
                    self.assertNotIn("comparison_bid_vwap", report["items"][0])
                    self.assertIn("STALE_COMPARISON_DATA", diagnostics.getvalue())
                    self.assertEqual(output_status, "written")
                else:
                    self.assertEqual(output.getvalue(), "")
                    self.assertFalse(report["items"][0]["exported"])
                    self.assertTrue(report["import_withheld"])
                    self.assertIn("STALE_MARKET_DATA", diagnostics.getvalue())
                    self.assertEqual(output_status, "withheld")

    def test_removed_strategy_is_rejected(self):
        from teim_eve_tools.cli import _parser
        from teim_eve_tools.market.sell import settings_for

        args = _parser().parse_args(["market", "sell"])
        with self.assertRaisesRegex(ValueError, "Only robust v2 pricing is supported"):
            settings_for(args, {"settings": {"strategy": "baseline"}})


    def test_partial_import_pipe_and_snapshot(self):
        import contextlib
        import io
        import os
        from datetime import datetime, timedelta, timezone
        from unittest.mock import patch

        from teim_eve_tools.cli import _parser, run

        def order(id_, type_id, station, price, buy):
            return dict(order_id=id_, type_id=type_id, location_id=station, price=str(price),
                        is_buy_order=buy, volume_remain=10000, min_volume=1)

        today = datetime.now(timezone.utc).date()
        trade_history = [dict(date=(today - timedelta(days=days)).isoformat(), average="10000", volume=5000)
                         for days in range(1, 31)]

        jita_fallback = False

        def get(market, route, **kwargs):
            if route.startswith("/universe/types/"):
                is_coolant = route.endswith("/9832/")
                return dict(name="Coolant" if is_coolant else "Viral Agent", market_group_id=1335,
                            packaged_volume="0.75")
            if route.endswith("/history/"):
                return trade_history
            ident = kwargs["params"]["type_id"]
            if "10000043" in route:
                return [order(10, ident, 60008494, 10300, False), order(11, ident, 60008494, 8500, True)]
            if jita_fallback and ident == 3775:
                return [order(12, ident, 60003760, 11000, True),
                        order(13, ident, 60003760, 11200, False)]
            reference_ask = order(13, ident, 60003760, 9500, False)
            return [order(12, ident, 60003760, 9500, True), reference_ask] if ident == 9832 else [reference_ask]

        with TempDir() as temporary:
            directory = temporary.path
            env = storage_environment(directory)
            snapshot = str(Path(directory) / "snapshot.json")
            with (patch.dict(os.environ, env), patch.object(Market, "get", get),
                  patch.object(Market, "resolve", return_value={"coolant": 9832, "viral agent": 3775}),
                  patch("sys.stdin", self.enterContext(io.StringIO("Coolant\t3\nViral Agent\t2\n"))),
                  contextlib.redirect_stdout(self.enterContext(io.StringIO())) as output,
                  contextlib.redirect_stderr(self.enterContext(io.StringIO())) as diagnostics):
                args = _parser().parse_args(["market", "sell", "--public-only", "--explain", "--save-snapshot", snapshot])
                self.assertEqual(run(args), 3)
                self.assertRegex(output.getvalue(), r"^Coolant [\d.]+\n$")
                self.assertIn("NO_VERIFIED_ALTERNATIVE", diagnostics.getvalue())
                self.assertIn("Estimated listing proceeds (ISK)", diagnostics.getvalue())
                self.assertIn("23,587.50", diagnostics.getvalue())
                self.assertIn("Net gain", diagnostics.getvalue())
                self.assertIn("vs Jita", diagnostics.getvalue())
                self.assertIn("vs buyback", diagnostics.getvalue())
                self.assertIn("Price limits (ISK per unit)", diagnostics.getvalue())
                self.assertIn("Importer freight", diagnostics.getvalue())
                self.assertIn("Freight/unit", diagnostics.getvalue())
                self.assertIn("available for other cargo across 1 DST load", diagnostics.getvalue())
                self.assertIn("Glossary", diagnostics.getvalue())
                self.assertIn("Lowest enabled ceiling", diagnostics.getvalue())
                self.assertIn("52,000,000 ISK per 62,500 m³", diagnostics.getvalue())
                self.assertNotIn("Price limits", output.getvalue())

            failed_report = Path(directory) / "failed-report.json"
            missing_output = Path(directory) / "missing-dir" / "prices.txt"
            with (patch.dict(os.environ, env), patch.object(Market, "get", get),
                  patch.object(Market, "resolve", return_value={"coolant": 9832}),
                  patch("sys.stdin", self.enterContext(io.StringIO("Coolant\t3\n"))),
                  contextlib.redirect_stderr(self.enterContext(io.StringIO())) as diagnostics):
                args = _parser().parse_args(["market", "sell", "--public-only", "--output",
                                             str(missing_output), "--report", str(failed_report)])
                self.assertEqual(run(args), 1)
                result = json.loads(failed_report.read_text(encoding="utf-8"))
                self.assertEqual(result["exit_status"], 1)
                self.assertTrue(result["items"][0]["included"])
                self.assertFalse(result["items"][0]["exported"])
                self.assertIn("OUTPUT_FAILED", diagnostics.getvalue())

            floor_path = Path(directory) / "floor.json"
            floor_path.write_text('{"3775": {"buyback_net": "20000"}}', encoding="utf-8")
            with (patch.dict(os.environ, env), patch.object(Market, "get", get),
                  patch.object(Market, "resolve", return_value={"coolant": 9832, "viral agent": 3775}),
                  patch("sys.stdin", self.enterContext(io.StringIO("Coolant\t3\nViral Agent\t2\n"))),
                  contextlib.redirect_stdout(self.enterContext(io.StringIO())) as output,
                  contextlib.redirect_stderr(self.enterContext(io.StringIO())) as diagnostics):
                args = _parser().parse_args(["market", "sell", "--public-only", "--explain", "--floor-file", str(floor_path)])
                self.assertEqual(run(args), 2)
                self.assertEqual(output.getvalue(), "")
                self.assertIn("Withheld", diagnostics.getvalue())
                self.assertIn("exported=0 exit=2", diagnostics.getvalue())
                self.assertIn("Use --allow-partial", diagnostics.getvalue())
                self.assertIn("source='Corporation buyback'", diagnostics.getvalue())
                self.assertIn("Buyback", diagnostics.getvalue())
                self.assertIn("ADVICE BUYBACK item='Viral Agent' quoted net 20,000.00 ISK/unit", diagnostics.getvalue())

            jita_fallback = True
            config_path = Path(directory) / "jita-fallback.toml"
            config_path.write_text("[multisell]\ndefault_hauling_cost = 14\n", encoding="utf-8")
            report_path = Path(directory) / "jita-fallback.json"
            with (patch.dict(os.environ, env), patch.object(Market, "get", get),
                  patch.object(Market, "resolve", return_value={"coolant": 9832, "viral agent": 3775}),
                  patch("sys.stdin", self.enterContext(io.StringIO("Coolant\t3\nViral Agent\t2\n"))),
                  contextlib.redirect_stdout(self.enterContext(io.StringIO())) as output,
                  contextlib.redirect_stderr(self.enterContext(io.StringIO())) as diagnostics):
                args = _parser().parse_args(["market", "sell", "--public-only", "--explain",
                                             "--allow-partial", "--config", str(config_path),
                                             "--report", str(report_path)])
                self.assertEqual(run(args), 3)
                self.assertRegex(output.getvalue(), r"^Coolant [\d.]+\n$")
                self.assertIn("Sell in Jita", diagnostics.getvalue())
                self.assertIn("ADVICE SELL_IN_JITA item='Viral Agent' estimated net 10,172.20 ISK/unit",
                              diagnostics.getvalue())
                self.assertIn("14 ISK freight for the full 3.75 m³ batch", diagnostics.getvalue())
                listing = json.loads(report_path.read_text(encoding="utf-8"))["items"][0]
                self.assertEqual(D(listing["jita_sale_net"]), D("26354.10"))
                self.assertEqual(D(listing["buyback_total"]), D("25650"))
                self.assertEqual(D(listing["vs_jita_pct"]),
                                 (D(listing["net"]) - D("26354.10")) / D("26354.10") * 100)
                self.assertEqual(D(listing["vs_buyback_pct"]),
                                 (D(listing["net"]) - D("25650")) / D("25650") * 100)

            with (patch.dict(os.environ, env), patch.object(Market, "get", side_effect=AssertionError("network")),
                  contextlib.redirect_stdout(self.enterContext(io.StringIO())) as output,
                  contextlib.redirect_stderr(self.enterContext(io.StringIO()))):
                args = _parser().parse_args(["market", "sell", "--snapshot", snapshot, "--format", "json"])
                self.assertEqual(run(args), 3)
                data = json.loads(output.getvalue())
                self.assertTrue(data["items"][0]["included"])
                coolant = data["items"][0]
                self.assertEqual(D(coolant["immediate_net"]), D(8500) * 3 * D(".925"))
                expected_gain = (D(coolant["net"]) - D(coolant["immediate_net"])) / D(coolant["immediate_net"]) * 100
                self.assertEqual(D(coolant["vs_immediate_pct"]), expected_gain)
                self.assertFalse(data["items"][1]["included"])

            captured = json.loads(Path(snapshot).read_text(encoding="utf-8"))
            captured["strategy_version"] = 3
            captured["settings"].pop("recent_days")
            captured["settings"].pop("configured_rates")
            captured["settings"].pop("rate_and_share_overrides")
            captured["settings"]["sales_tax"] = "0.021"
            legacy = Path(directory) / "strategy-3.json"
            legacy.write_text(json.dumps(captured), encoding="utf-8")
            with (patch.dict(os.environ, env), patch.object(Market, "get", side_effect=AssertionError("network")),
                  contextlib.redirect_stdout(self.enterContext(io.StringIO())) as output,
                  contextlib.redirect_stderr(self.enterContext(io.StringIO())) as diagnostics):
                args = _parser().parse_args(["market", "sell", "--snapshot", str(legacy), "--format", "json"])
                self.assertEqual(run(args), 3)
                replay = json.loads(output.getvalue())
                self.assertEqual(replay["captured_strategy_version"], 3)
                self.assertEqual(replay["items"][0]["fees"]["sales_tax"], "0.021")
                self.assertIn("SNAPSHOT_STRATEGY_CHANGED", diagnostics.getvalue())


class AccountSelectionTests(unittest.TestCase):
    def test_profile_queries_only_trading_alt_and_its_corporation(self):
        from unittest.mock import Mock, patch

        from teim_eve_tools.cli import _parser
        from teim_eve_tools.market.sell import settings_for
        from teim_eve_tools.market.tracking import Ownership

        with patch.object(Path, "exists", return_value=True), patch.object(
            Path, "read_text", return_value='[profiles.trade]\ncharacters = ["Trading Alt"]\n'
        ):
            settings = settings_for(_parser().parse_args(["market", "sell", "--profile", "trade"]))
        market = Mock()
        market.get.side_effect = [{"corporation_id": 25}, [], []]
        tokens = dict(character_id=2, access_token="alt-token",
                      scope="esi-markets.read_character_orders.v1 esi-markets.read_corporation_orders.v1")
        with patch("teim_eve_tools.market.tracking.load_tokens", return_value=tokens) as load, patch(
            "teim_eve_tools.market.tracking.valid_access", return_value=tokens
        ):
            owned = Ownership(market, settings["characters"]).active()
        load.assert_called_once_with("Trading Alt")
        self.assertEqual(set(owned), {"character:2", "corporation:25"})
        self.assertEqual([call.args[0] for call in market.get.call_args_list],
                         ["/characters/2/", "/characters/2/orders/", "/corporations/25/orders/"])

    def test_shared_corporation_uses_second_character_if_first_is_denied(self):
        from unittest.mock import Mock, patch

        from teim_eve_tools.market.tracking import Ownership

        def token(ident):
            return dict(character_id=ident, access_token=str(ident),
                        scope="esi-markets.read_character_orders.v1 esi-markets.read_corporation_orders.v1")

        market = Mock()

        def request(route, **kwargs):
            if route.endswith("/orders/"):
                if route.startswith("/corporations/") and kwargs["token"] == "1":
                    raise EveHTTPError(403, Message(), "missing corporation role")
                return []
            return {"corporation_id": 25}

        market.get.side_effect = request
        with patch("teim_eve_tools.market.tracking.load_tokens", side_effect=token), patch(
            "teim_eve_tools.market.tracking.valid_access", side_effect=token
        ):
            ownership = Ownership(market, [1, 2, 1])
            owned = ownership.active()
        self.assertEqual(set(owned), {"character:1", "character:2", "corporation:25"})
        corporate = [call for call in market.get.call_args_list if call.args[0] == "/corporations/25/orders/"]
        self.assertEqual([call.kwargs["token"] for call in corporate], ["1", "2"])


class SellingProfileTests(unittest.TestCase):
    def settings(self, config, *args):
        from teim_eve_tools.cli import _parser
        from teim_eve_tools.market.sell import settings_for

        with TempDir() as temporary:
            directory = temporary.path
            path = Path(directory) / "multisell.toml"
            path.write_text(config, encoding="utf-8")
            return settings_for(_parser().parse_args(["market", "sell", "--config", str(path), *args]))

    def test_selling_hub_does_not_change_policy(self):
        config = """[profiles.warehouse]
hub = "jita"
characters = ["Trading Alt"]
[multisell.arbitrage]
mode = "hard"
"""
        amarr = self.settings(config)
        jita = self.settings(config, "--profile", "warehouse")
        self.assertEqual((amarr.pop("hub"), jita.pop("hub")), ("amarr", "jita"))
        self.assertEqual((amarr.pop("characters"), jita.pop("characters")), ([], ["Trading Alt"]))
        self.assertEqual(amarr, jita)
        self.assertEqual(jita["arbitrage_mode"], "hard")
        with self.assertRaisesRegex(ValueError, "Unknown profile"):
            self.settings("", "--profile", "pi")

    def test_legacy_modes_require_explicit_guardrail_configuration(self):
        for config in (
            '[multisell.arbitrage]\nmode = "advisory"\n',
            '[multisell.arbitrage]\nmode = "off"\n',
            '[multisell.arbitrage.category_overrides]\nrefined_planetary_materials = "advisory"\n',
        ):
            with self.subTest(config=config), self.assertRaisesRegex(ValueError, "guardrails"):
                self.settings(config)

    def test_default_importer_profit_percent(self):
        settings = self.settings("")
        self.assertEqual(settings["maximum_importer_margin"], D(".035"))
        self.assertEqual(importer_model(D(97), D(".01"), settings, D(0))["arbitrage_cap"], D(97) / D(".895") * D("1.035"))

    def test_global_hauling_and_guardrail_configuration(self):
        config = """[multisell.guardrails]
arbitrage = false
historical = false

[multisell.arbitrage]
allowable_profit_pct = 4

[multisell.hauling_cost_by_hub]
hek = 40000000
"""
        settings = self.settings(config)
        self.assertEqual(settings["maximum_importer_margin"], D(".04"))
        self.assertEqual(route_hauling_cost("amarr", settings), D(52000000))
        self.assertEqual(route_hauling_cost("rens", settings), D(52000000))
        self.assertEqual(route_hauling_cost("hek", settings), D(40000000))
        self.assertEqual(route_hauling_cost("jita", settings), D(0))
        self.assertFalse(settings["guardrails"]["arbitrage"])
        self.assertFalse(settings["guardrails"]["historical"])
        self.assertTrue(settings["guardrails"]["economic_floor"])
        self.assertEqual(importer_model(D(100), D(".01"), settings, D(10))["arbitrage_cap"], D(110) / D(".895") * D("1.04"))
        self.assertEqual(importer_model(D(100), D(".25"), settings, D(10))["arbitrage_cap"], D(110) / D(".895"))

    def test_rejects_unknown_fee_keys_and_misplaced_settings(self):
        with self.assertRaisesRegex(ValueError, "sales_txa"):
            self.settings('[multisell]\nsales_txa = 0.1\n')
        with self.assertRaisesRegex(ValueError, "sales_tax"):
            self.settings('[multisell.arbitrage]\nsales_tax = 0.1\n')

    def test_rejects_policy_in_selling_profile(self):
        with self.assertRaisesRegex(ValueError, "Configure pricing under"):
            self.settings('[profiles.amarr]\narbitrage_mode = "hard"\n')
