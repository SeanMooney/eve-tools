import sqlite3
import unittest
from contextlib import closing
from datetime import timedelta
from decimal import Decimal as D
from email.message import Message
from unittest.mock import Mock

from test_market_orders import JITA, NOW, advice, offer

from teim_eve_tools.market.data import Market
from teim_eve_tools.market.execution import liquidation, market_bids, resolve_bid_ranges
from teim_eve_tools.market.pricing import history_summary, listing_fee, previous_tick, recommend
from teim_eve_tools.market.sell import DEFAULTS, evaluate_items, fees_for


def history_rows(price=100, volume=1000):
    return [dict(date=str(NOW.date() - timedelta(days=day)), average=price, volume=volume, order_count=15)
            for day in range(1, 31)]


def inventory_item(book, *, quantity=100, jita=(), price=100, volume=1000):
    return dict(type_id=9832, quantity=quantity, info=dict(name="Coolant", packaged_volume="1"),
                books={"amarr": book, "jita": jita}, history=history_rows(price, volume))


class HardeningTests(unittest.TestCase):
    def test_exact_tick_survives_floor_and_bid_checks(self):
        history = history_summary(history_rows(volume=100000), NOW.date(), 7, 30)
        settings = DEFAULTS | {"sales_tax": D(0), "broker_fee": D(0)}
        feasible = recommend([(D(100), 20000)], D("99.95"), history, 10000, settings, explicit_floor=D("99.97"))
        self.assertEqual(feasible["price"], D("99.99"))
        self.assertEqual(previous_tick(D(1000)), D("999.9"))
        self.assertEqual(previous_tick(D(1)), D(".99"))
        impossible = recommend([(D(100), 20000)], None, history, 10000, settings, explicit_floor=D("100"))
        self.assertEqual(impossible["reason"], "FLOOR_CONFLICT")

    def test_own_orders_count_once_at_their_actual_price_and_age(self):
        first = offer(1, 100, 30, age=2)
        second = offer(2, 102, 80, age=1)
        later = offer(3, 100, 25, age=1)
        book = [first, second, later, offer(4, 105, 3000)]
        item = inventory_item(book, quantity=200)
        settings = DEFAULTS | {"guardrails": DEFAULTS["guardrails"] | {"arbitrage": False, "economic_floor": False}}
        row, = evaluate_items([item], {"character:1": [first], "corporation:2": [second]}, settings, NOW.timestamp())
        by_id = {order["order_id"]: order for order in row["own_orders"]}
        self.assertEqual(row["outstanding"], 110)
        self.assertEqual(by_id[1]["ahead"], 0)
        self.assertEqual(by_id[2]["ahead"], 55)
        self.assertEqual(row["ahead"], 135)
        self.assertEqual(row["new_stock_clearance"]["balanced_days"], D(335) / 250)
        self.assertEqual(row["position_clearance"]["balanced_days"], D(335) / 250)
        unknown, = evaluate_items([item], {}, settings, NOW.timestamp())
        self.assertFalse(unknown["ownership_verified"])
        self.assertNotIn("position_clearance", unknown)

    def test_depth_value_differs_from_one_submission_and_split_can_help(self):
        quote = liquidation([(D(120), 40, 1), (D(100), 60, 1)], 100)
        self.assertEqual(quote["depth_vwap"], D(108))
        self.assertEqual(quote["single_gross"], D(10000))
        self.assertEqual(quote["gross"], D(10800))
        self.assertEqual(quote["submissions"], [{"quantity": 40, "limit": D(120)}, {"quantity": 60, "limit": D(100)}])
        partial = liquidation([(D(120), 20, 1), (D(100), 110, 110)], 100)
        self.assertEqual(partial["depth_covered"], 100)
        self.assertEqual(partial["covered"], 20)
        self.assertIsNone(partial["gross"])

    def test_ranged_bids_require_coverage_and_route_result_is_cached(self):
        request = Mock(return_value=({"route": [3, 2, 1]}, Message()))
        with closing(sqlite3.connect(":memory:")) as connection:
            market = Market(connection, request=request)
            self.assertEqual(market.route_distance(3, 1), 2)
            self.assertEqual(market.route_distance(3, 1), 2)
        request.assert_called_once()
        self.assertEqual(request.call_args.kwargs["method"], "POST")

        market = Mock()
        market.get.return_value = {"system_id": 1}
        market.route_distance.return_value = 2
        book = [offer(1, 100, 10, station=JITA, buy=True)]
        for ident, range_, system in ((2, "region", 4), (3, "solarsystem", 1), (4, "1", 3),
                                      (5, "2", 3), (6, "station", 1), (7, "3", None)):
            row = dict(offer(ident, 110, 10, station=JITA + 1, buy=True), range=range_)
            if system:
                row["system_id"] = system
            book.append(row)
        ranges = resolve_bid_ranges(market, "jita", book, {})
        market.route_distance.assert_called_once_with(3, 1)
        bids, unresolved = market_bids({"books": {"jita": book}, "bid_ranges": {"jita": ranges}}, "jita", {5})
        self.assertCountEqual(ranges["eligible"], [2, 3, 5])
        self.assertEqual(unresolved, {7})
        self.assertEqual(len(bids), 3)

    def test_same_candidates_for_all_scenarios_and_slow_policy(self):
        history = history_summary(history_rows(), NOW.date(), 7, 30)
        book = [(D(90), 300), (D(100), 10000)]
        base = DEFAULTS | {"horizon": 2, "undervalue_threshold": D(".15")}
        balanced = recommend(book, None, history, 400, base)
        self.assertEqual(balanced["price"], D("89.8"))
        self.assertEqual(balanced["scenario_prices"], {"conservative": None, "balanced": D("89.8"),
                                                      "optimistic": D("99.5")})
        strict = recommend(book, None, history, 400, base | {"horizon": 1})
        self.assertEqual(strict["reason"], "SLOW_SALE")
        optimistic = recommend(book, None, history, 400, base | {"horizon": 1, "allow_optimistic": True})
        self.assertEqual(optimistic["reason"], "OPTIMISTIC_FALLBACK")
        item = inventory_item([offer(1, 100, 10000)], quantity=600)
        policy = base | {"guardrails": DEFAULTS["guardrails"] | {"arbitrage": False, "economic_floor": False}}
        default, = evaluate_items([item], {}, policy, NOW.timestamp())
        withheld, = evaluate_items([item], {}, policy | {"allow_slow_sale": False}, NOW.timestamp())
        self.assertTrue(default["included"])
        self.assertFalse(withheld["included"])
        self.assertEqual(default["price"], withheld["price"])

    def test_fee_sources_and_broker_minimum(self):
        rates, sources = fees_for(DEFAULTS, "amarr")
        self.assertEqual(rates, {"sales_tax": D(".075"), "broker_fee": D(".03")})
        self.assertEqual(set(sources.values()), {"npc_default"})
        policy = DEFAULTS | {"fees_by_hub": {"amarr": {"sales_tax": D(".05")}},
                             "rate_and_share_overrides": {"broker_fee": D(".02")}}
        rates, sources = fees_for(policy, "amarr")
        self.assertEqual(rates, {"sales_tax": D(".05"), "broker_fee": D(".02")})
        self.assertEqual(sources, {"sales_tax": "station", "broker_fee": "command_line"})
        self.assertEqual(listing_fee(D(500), rates["broker_fee"]), 100)

    def test_explicit_floor_applies_with_economic_guard_disabled(self):
        current = advice([offer(2, 102, 200)], [offer(3, 118, 100, station=JITA, buy=True)],
                         order_floors={"9832": {"unit_cost": "100"}}, min_margin=D(".1"),
                         default_hauling_cost=D(0))
        self.assertTrue(current["keep_below_explicit_floor"])
        self.assertEqual(current["action"], "KEEP")
        self.assertEqual(current["jita_status"], "EXPLICIT_NET_FLOOR")
        self.assertEqual(current["buyback_status"], "EXPLICIT_NET_FLOOR")
        self.assertEqual([x["action"] for x in current["alternatives"]], ["KEEP"])

    def test_demand_evidence_and_extreme_asks(self):
        item = inventory_item([offer(1, 103, 1), offer(2, 106, 19), offer(3, 5000, 1000000)])
        rules = DEFAULTS["guardrails"] | {"arbitrage": False, "economic_floor": False}
        policy = DEFAULTS | {"guardrails": rules, "horizon": 1, "demand_share_by_hub": {"amarr": D(".2")},
                             "demand_share_by_item": {"9832": D(".3")}}
        row, = evaluate_items([item], {}, policy, NOW.timestamp())
        self.assertEqual(row["excluded_depth"], 1000000)
        self.assertEqual(row["anchor"], D(103))
        self.assertEqual(row["history"]["recent_count"], 7)
        evidence = row["demand_evidence"]
        self.assertEqual(evidence["reported_order_count"], 105)
        self.assertEqual(evidence["share_source"], "item")
        self.assertEqual(evidence["scenario_units_per_day"]["balanced"], D(300))
        self.assertEqual(evidence["trade_direction"], "unobserved")

    def test_smaller_import_lot_requires_depth_profit_and_clearance(self):
        item = inventory_item([offer(1, 1200000, 3000)], quantity=5000, price=1200000, volume=2000000,
                              jita=[offer(2, 950000, 2000, station=JITA)])
        settings = DEFAULTS | {"importer_hauling_cost": D(0),
                               "guardrails": DEFAULTS["guardrails"] | {"economic_floor": False}}
        row, = evaluate_items([item], {}, settings, NOW.timestamp())
        self.assertTrue(row["included"])
        self.assertEqual(row["importer_binding_quantity"], 2000)
        binding = next(lot for lot in row["importer_lots"] if lot["credible"])
        self.assertEqual(binding["required_profit_isk"], D(10000000))
        self.assertGreaterEqual(binding["profit_isk"], binding["required_profit_isk"])
        for override in ({"importer_min_profit_isk": D(75000000)}, {"demand_share": D(".10"), "importer_horizon_days": 1}):
            with self.subTest(override=override):
                if "demand_share" in override:
                    item["history"] = history_rows(1200000, 1000)
                unavailable, = evaluate_items([item], {}, settings | override, NOW.timestamp())
                self.assertEqual(unavailable["reason"], "ARBITRAGE_DATA_UNAVAILABLE")
