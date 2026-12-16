import io
import json
import os
import unittest
from contextlib import redirect_stdout, redirect_stderr
from datetime import datetime, timedelta, timezone
from decimal import Decimal as D
from unittest.mock import patch

from fixtures import TempDir
from local_storage import storage_environment

from teim_eve_tools.cli import _parser, run
from teim_eve_tools.market.data import HUBS, Market
from teim_eve_tools.market.orders import (
    evaluate_fresh_item, evaluate_order, order_details, order_market_quantity, repricing_fee,
)
from teim_eve_tools.market.sell import DEFAULTS


NOW = datetime(2026, 12, 15, 14, tzinfo=timezone.utc)
AMARR = HUBS["amarr"][1]
JITA = HUBS["jita"][1]


def offer(ident, price, quantity, *, station=AMARR, buy=False, age=0, duration=4):
    return dict(order_id=ident, type_id=9832, price=str(price), volume_remain=quantity,
                volume_total=quantity, location_id=station, is_buy_order=buy,
                issued=(NOW - timedelta(days=age)).isoformat(), duration=duration)


def advice(offers, jita=(), *, duration=4, expires=None, **override):
    order = dict(offer(1, 100, 100, age=3, duration=duration), owner="character:5")
    info = dict(name="Coolant", packaged_volume="1")
    rows = [dict(date=str(NOW.date() - timedelta(days=day)), average="100", volume=1000)
            for day in range(1, 31)]
    item = dict(type_id=9832, quantity=100, info=info, books={"amarr": [order, *offers], "jita": jita},
                history=rows, valued=NOW.timestamp())
    settings = {**DEFAULTS, "guardrails": DEFAULTS["guardrails"] | {"arbitrage": False}, **override}
    row = order_details(order, info, NOW.timestamp())
    if expires is not None:
        item.update(sources={key: {"expires": stamp} for key, stamp in expires.items()}, errors={})
        return evaluate_fresh_item(order, row, item, {1}, settings, NOW.timestamp())
    return evaluate_order(order, row, item, {1}, settings)


class MarketOrderTests(unittest.TestCase):
    def test_keep_or_reprice_based_on_net_gain_after_fee(self):
        keep = advice([offer(2, 102, 200)])
        self.assertEqual(keep["action"], "KEEP")
        self.assertEqual(keep["keep_days"], D(".4"))
        reprice = advice([offer(2, 120, 200)])
        self.assertEqual(reprice["action"], "RELIST")
        self.assertGreater(reprice["recommendation"]["gain_pct"], 2)
        self.assertEqual(reprice["recommendation"]["relist_fee"], D(195))
        self.assertEqual(repricing_fee(D(100), D(120), 10, {**DEFAULTS, "relist_discount": D(".6")}), D(100))
        same_gain = advice([offer(2, 120, 200)],
                           relist_minimum_gain_pct=reprice["recommendation"]["gain_pct"])
        self.assertEqual(same_gain["action"], "KEEP")

    def test_new_competition_that_causes_expiry_can_justify_lower_price(self):
        newer = advice([offer(2, 95, 300, age=2)])
        self.assertEqual(newer["newer_ahead"], 300)
        self.assertTrue(newer["newer_caused_expiry_risk"])
        self.assertEqual(newer["action"], "RELIST")
        self.assertEqual(newer["reason"], "NEWER_ORDERS_THREATEN_EXPIRY")
        self.assertLess(newer["recommendation"]["gain_pct"], 0)
        older = advice([offer(2, 95, 300, age=4)])
        self.assertFalse(older["newer_caused_expiry_risk"])
        self.assertEqual(older["action"], "REVIEW")

    def test_equal_asks_keep_time_priority_until_repriced(self):
        equal_new = offer(2, 100, 300, age=2)
        keep = advice([equal_new])
        self.assertEqual((keep["ahead"], keep["newer_ahead"], keep["keep_days"]), (0, 0, D(".4")))
        self.assertEqual(keep["action"], "KEEP")

        mixed = advice([equal_new, offer(3, 100, 50, age=4), offer(4, 99, 50, age=1)])
        self.assertEqual((mixed["ahead"], mixed["newer_ahead"]), (100, 50))

        # A reprice joins the queue behind offers already at its candidate price.
        self.assertEqual(order_market_quantity([equal_new], D(100), exclude_id=1), (300, 0))

    def test_clearance_target_can_trigger_repricing_before_expiry(self):
        competing = [offer(2, 95, 1400, age=2)]
        usual = advice(competing, duration=30)
        self.assertEqual(usual["keep_days"], D(6))
        self.assertEqual(usual["remaining_days"], D(27))
        self.assertEqual(usual["action"], "KEEP")

        expedited = advice(competing, duration=30, order_target_days=D(5))
        self.assertFalse(expedited["expiry_risk"])
        self.assertTrue(expedited["target_missed"])
        self.assertEqual(expedited["action"], "RELIST")
        self.assertEqual(expedited["reason"], "CLEARANCE_TARGET")
        self.assertLessEqual(expedited["recommendation"]["days"], D(5))
        self.assertLess(expedited["recommendation"]["gain_pct"], 0)

        impossible = advice(competing, duration=30, order_target_days=D(".25"))
        self.assertEqual(impossible["action"], "KEEP")
        self.assertEqual(impossible["reason"], "TARGET_MISSED")

    def test_expired_optional_market_does_not_invalidate_local_recommendation(self):
        local = [offer(2, 102, 200)]
        jita = [offer(3, 160, 100, station=JITA, buy=True)]
        now = NOW.timestamp()
        keep = advice(local, jita, expires={"jita": now, "amarr": now + 60, "history": now + 60})
        self.assertEqual(keep["action"], "KEEP")
        self.assertEqual(keep["market_errors"], {"jita": "expired during order check"})
        self.assertEqual([choice["action"] for choice in keep["alternatives"]], ["KEEP"])
        unrelated = advice(local, expires={"amarr": now + 60, "history": now + 60})
        self.assertEqual(unrelated["action"], "KEEP")
        stale = advice(local, jita, expires={"amarr": now, "jita": now + 60})
        self.assertEqual(stale["reason"], "STALE_MARKET_DATA")
        self.assertNotIn("recommendation", stale)

    def test_explanation_shows_queue_and_compares_keep_to_reprice(self):
        from teim_eve_tools.market.orders import explain

        row = advice([offer(2, 95, 1400, age=2)], duration=30, order_target_days=D(5))
        with redirect_stderr(self.enterContext(io.StringIO())) as stream:
            explain({"orders": [row]})
        text = stream.getvalue()
        self.assertIn("Queue and estimated net proceeds", text)
        self.assertRegex(text, r"(?m)^Coolant\s+1\s+1,400")
        self.assertIn("Glossary", text)
        self.assertIn("Days remaining before the current order expires.", text)
        self.assertIn("1,400", text)
        self.assertIn("Orders to look at", text)
        self.assertIn("Coolant (1) · Relist", text)
        self.assertIn("Clears in 0.40 days", text)
        self.assertIn("ISK fee", text)
        self.assertNotIn("Relist candidates rejected", text)

    def test_sell_in_jita_accounts_for_whole_trips_and_buyback_has_no_freight(self):
        local = [offer(2, 102, 200)]
        jita = [offer(3, 160, 100, station=JITA, buy=True)]
        buyback = advice(local, jita)
        self.assertEqual(buyback["action"], "CANCEL_BUYBACK")
        self.assertEqual(buyback["recommendation"]["net"], D(14400))
        self.assertEqual(buyback["recommendation"]["freight"], 0)
        sale = advice(local, jita, default_hauling_cost=D(100))
        self.assertEqual(sale["action"], "CANCEL_JITA")
        self.assertEqual(sale["recommendation"]["net"], D("14700"))
        self.assertEqual(sale["recommendation"]["freight_trips"], 1)
        thin = advice(local, [offer(3, 160, 99, station=JITA, buy=True)], default_hauling_cost=D(100))
        self.assertEqual(thin["action"], "CANCEL_BUYBACK")

    def test_cli_list_and_check_share_saved_character_selection(self):
        order = offer(1, 100, 100)
        details = {"name": "Coolant", "packaged_volume": "1"}

        def get(market, route, **kwargs):
            if route.startswith("/universe/types/"):
                return details
            if "/history/" in route:
                return [dict(date=str(datetime.now(timezone.utc).date() - timedelta(days=day)),
                             average="100", volume=1000) for day in range(1, 31)]
            return [order, offer(2, 102, 100), offer(3, 110, 100, station=JITA)]

        with (TempDir() as temporary,
              patch.dict(os.environ, storage_environment(temporary.path)),
              patch("teim_eve_tools.market.orders.Ownership") as owner,
              patch.object(Market, "get", autospec=True, side_effect=get) as request,
              patch("teim_eve_tools.market.orders.time.time", return_value=NOW.timestamp()),
              redirect_stdout(self.enterContext(io.StringIO())) as output,
              redirect_stderr(self.enterContext(io.StringIO())) as diagnostics):
            owner.return_value.owners.return_value = [("character", 5, "/characters/5"),
                                                       ("corporation", 6, "/corporations/6")]
            owner.return_value.get.side_effect = [[order], [dict(order, order_id=20, is_buy_order=True)]]
            args = _parser().parse_args(["market", "order", "list", "--format", "json", "--character", "Alt"])
            self.assertEqual(run(args), 0)
            self.assertEqual(owner.call_args.args[1], ["Alt"])
            self.assertEqual([row["owner"] for row in json.loads(output.getvalue())["orders"]],
                             ["character:5", "corporation:6"])
            self.assertTrue(all(call.args[1].startswith("/universe/types/") for call in request.call_args_list))

            output.seek(0)
            output.truncate()
            owner.return_value.get.side_effect = [[order], []]
            args = _parser().parse_args(["market", "order", "check", "--format", "json", "--target-days", "5", "--explain"])
            self.assertEqual(run(args), 0)
            report = json.loads(output.getvalue())
            self.assertEqual(D(report["target_days"]), D(5))
            self.assertEqual(report["orders"][0]["action"], "KEEP")
            self.assertIn("Queue and estimated net proceeds", diagnostics.getvalue())
            self.assertNotIn("Orders to look at", diagnostics.getvalue())
            self.assertIn("Glossary", diagnostics.getvalue())
            self.assertIn("RELIST_DISCOUNT_DEFAULT using the 50% base discount", diagnostics.getvalue())
            self.assertIn("amarr uses sales tax 7.50%, broker fee 3.00%", diagnostics.getvalue())

            output.seek(0)
            output.truncate()
            diagnostics.seek(0)
            diagnostics.truncate()
            owner.return_value.get.side_effect = [[order], []]
            args = _parser().parse_args(["market", "order", "check", "--format", "json", "--sales-tax", ".04",
                                         "--broker-fee", ".02", "--relist-discount", ".74"])
            self.assertEqual(run(args), 0)
            self.assertEqual(json.loads(output.getvalue())["orders"][0]["fees"],
                             {"sales_tax": "0.04", "broker_fee": "0.02"})
            self.assertNotIn("RELIST_DISCOUNT_DEFAULT", diagnostics.getvalue())
            self.assertNotIn("NPC_FEE_DEFAULTS", diagnostics.getvalue())
