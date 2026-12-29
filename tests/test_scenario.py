"""同一份情景既可在没有网页时直接计算，也可从账户已确认的余额读取。"""

from datetime import datetime, timedelta, timezone
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from engine.scenario import compare
from journal.practice import seed
from journal.store import Invalid, Journal


STOCK = dict(asset_id="wind", price="20", quantity=200, available=100, sell="100")
FUND = dict(asset_id="sea", price="2.000", quantity=1000, available=1000, sell="500")


class ScenarioTests(unittest.TestCase):
    def test_joint_move_and_single_fee(self):
        result = compare([STOCK, FUND], "10", "3")
        self.assertEqual(result["value"], "600000")
        self.assertEqual(result["proceeds"], "299700")
        self.assertEqual(result["down"], dict(hold="-60000", reduce="-30300", difference="29700"))
        self.assertEqual(result["flat"], dict(hold="0", reduce="-300", difference="-300"))
        self.assertEqual(result["up"], dict(hold="60000", reduce="29700", difference="-30300"))
        self.assertFalse(result["uncertain"])

    def test_held_rows_count_and_unknown_available_is_conditional(self):
        keep = dict(FUND, sell="0", available=None)
        result = compare([STOCK, keep], "100", "0")
        self.assertEqual(result["down"], dict(hold="-600000", reduce="-400000", difference="200000"))
        self.assertFalse(result["uncertain"])
        self.assertTrue(compare([dict(STOCK, available=None)], "3.75", "2.33")["uncertain"])

    def test_round_once_after_fees_including_negative_half_cent(self):
        tiny = dict(STOCK, quantity=1, available=1, sell="1", price="0.025")
        one = compare([tiny], "20", "0")
        self.assertEqual(one["down"]["hold"], "-1")
        self.assertEqual(one["up"]["hold"], "1")
        two = compare([tiny, dict(tiny, asset_id="b")], "20", "0")
        self.assertEqual(two["down"]["hold"], "-1")
        self.assertEqual(two["value"], "5")
        self.assertEqual(compare([dict(tiny, quantity=2)], "20", "0.01")["up"]["reduce"], "-1")
        huge = dict(STOCK, price="999999999.999999", quantity=999999999999)
        self.assertEqual(compare([huge], "10", "0")["value"], "99999999999899900000000")

    def test_invalid_rows_and_assumptions(self):
        for field, values in {
            "price": ["", "0", "1e6", "0.0000001", -2], "quantity": [2.1, False, 0],
            "available": [-1, 201, True], "sell": ["101", "0", "-2", "0.1", None], "asset_id": [""]
        }.items():
            for value in values:
                with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                    compare([{**STOCK, field: value}], "10", "0")
        for rows in ([], [STOCK, STOCK], [dict(STOCK, available=None, sell="201")]):
            with self.assertRaises(ValueError):
                compare(rows, "10", "0")
        for move in ("", "0", "100.01", "4.111", "-2", "Infinity"):
            with self.assertRaises(ValueError):
                compare([STOCK], move, "1")
        for fee in ("", "-1", "0.001", "2000.01"):
            with self.assertRaises(ValueError):
                compare([STOCK], "5", fee)


class AccountScenarioTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = Journal(temp.name)
        lesson = seed(self.store)
        self.now = datetime.fromisoformat(lesson["at"])
        self.payload = dict(account_id=lesson["account"], version=1, quote_at=lesson["at"], percent="10", fees="3",
                            rows=[dict(asset_id=key, **fields) for key, fields in lesson["presets"].items()])

    def call(self, action, **values):
        return self.store.module("portfolio", action, values)

    def estimate(self, **changes):
        return self.call("compare", **{**self.payload, **changes})

    def test_no_browser_no_writes_and_no_original_cash_in_result(self):
        before = self.call("state"), self.store.entries()
        result = self.estimate()
        self.assertEqual(result["cents"], compare([STOCK, FUND], "10", "3"))
        self.assertNotIn("cash", result)
        self.assertEqual(result["rows"][0]["available"], 200)
        self.assertEqual(before, (self.call("state"), self.store.entries()))
        self.assertEqual(len(self.call("history", account_id=self.payload["account_id"])["history"]), 1)

    def test_version_and_quantities_must_come_from_the_account(self):
        row = self.payload["rows"][0]
        for changes in (dict(version=0), dict(version=True), dict(rows=[dict(row, available=400)]),
                        dict(rows=[dict(row, quantity=300)]), dict(rows=[dict(row, sell="201")]),
                        dict(rows=[dict(row, asset_id="a" * 32)]), dict(rows=[row, row])):
            with self.assertRaises(Invalid):
                self.estimate(**changes)

    def test_mixed_times_and_replacement_balance(self):
        at = lambda days: (self.now - timedelta(days=days)).isoformat()
        self.assertIn("晚于", self.estimate()["warning"])
        self.assertEqual(self.estimate(quote_at=at(2))["warning"], "")
        self.assertIn("早于", self.estimate(quote_at=at(3))["warning"])
        first = self.payload["rows"][0]["asset_id"]
        update = dict(account_id=self.payload["account_id"], version=1, source="补页", as_of=at(0),
                      positions=[dict(asset_id=first, quantity=150)])
        preview = self.call("preview", **update)
        self.assertEqual(self.estimate()["cents"]["value"], "600000")
        self.call("confirm", **update, token=preview["token"], confirm="确认")
        with self.assertRaises(Invalid):
            self.estimate()
        result = self.estimate(version=2, quote_at=at(1))
        self.assertIn("介于", result["warning"])
        self.assertEqual(result["cents"]["value"], "500000")
        self.assertTrue(result["cents"]["uncertain"])

    def test_exclude_closed_asset_even_when_quote_was_in_range(self):
        with self.assertRaises(Invalid):
            self.estimate(quote_at=(self.now - timedelta(days=367)).isoformat())
        with self.assertRaises(Invalid):
            self.estimate(quote_at=(self.now + timedelta(days=1)).isoformat())
        first = self.payload["rows"][0]["asset_id"]
        east = timezone(timedelta(hours=8))
        end = (self.now.astimezone(east).date() + timedelta(days=1)).isoformat()
        self.call("close", id=first, valid_to=end, confirm="结束")
        midnight = datetime.fromisoformat(end + "T16:00:00+00:00")

        class Clock(datetime):
            @classmethod
            def now(cls, tz):
                return cls.value.astimezone(tz)

        with patch("journal.portfolio.datetime", Clock):
            Clock.value = midnight - timedelta(seconds=1)
            self.assertEqual(self.estimate()["version"], 1)
            Clock.value = midnight
            with self.assertRaises(Invalid):
                self.estimate()
            self.assertEqual(self.estimate(rows=self.payload["rows"][1:])["cents"]["value"], "200000")
