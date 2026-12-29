"""合成回报与内存账本。每次写都交给外层事务提交或回滚。"""

from datetime import datetime, timedelta, timezone
import json
import sqlite3
import unittest

from backend import execution
from engine import ledger
from journal import portfolio
from journal.store import Invalid


START = datetime(2024, 3, 1, 2, tzinfo=timezone.utc)


def when(minutes):
    return START + timedelta(minutes=minutes)


def stamp(minutes):
    return when(minutes).isoformat()


class ExecutionTests(unittest.TestCase):
    def setUp(self):
        db = self.db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.execute("PRAGMA foreign_keys=ON")
        with db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("CREATE TABLE events(seq INTEGER PRIMARY KEY,entry TEXT NOT NULL,body TEXT NOT NULL)")
            portfolio.setup(db)
            execution.setup(db)
            execution.setup(db)
            self.assertTrue(db.in_transaction)
            self.asset = portfolio.handle(db, "asset", dict(name="虚构设备", code="DEMO", market="SZ", kind="stock",
                                                             currency="CNY", valid_from="2024-01-01"))["id"]
            self.key = portfolio.handle(db, "account", dict(name="试算", currency="CNY", kind="paper"))["id"]
            self.decision = "a" * 32
            body = dict(kind="choice", occurred_at=stamp(0), recorded_at=stamp(0), instruments=[{"id": self.asset}])
            db.execute("INSERT INTO events(entry,body) VALUES(?,?)", (self.decision, json.dumps(body)))
        self.verify(0, cash="1000.00", positions=[dict(asset_id=self.asset, quantity=300, available=250)])

    def verify(self, at, **changes):
        data = dict(account_id=self.key, version=self.account()["version"], as_of=stamp(at), source="合成对账单", **changes)
        with self.db:
            result = portfolio.handle(self.db, "preview", data)
            return portfolio.handle(self.db, "confirm", dict(data, token=result["token"], confirm="确认"))

    def account(self, key=None):
        return portfolio._account(self.db, key or self.key)

    def call(self, action, minute=5, **values):
        data = {"account_id": self.key}
        if action in ("order", "fill", "reject", "cancel"):
            data["order_id"] = "单1"
        if action in ("order", "corporate"):
            data["asset_id"] = self.asset
        if action in ("order", "fill", "reject", "cancel", "flow", "corporate"):
            data.update(at=stamp(minute), source="虚构交割单")
        data.update(values)
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            result = execution.handle(self.db, action, data, when(minute))
            self.assertTrue(self.db.in_transaction)
            self.assertEqual(result, json.loads(json.dumps(result)))
            return result

    def order(self, **patch):
        data = dict(side="sell", quantity=200, limit_price="10", decision_id=self.decision)
        return self.call("order", 2, **(data | patch))

    def fill(self, number="报1", minute=5, **patch):
        data = dict(event_id=number, quantity=100, price="10.20", fee="1.00", reference_price="10.25")
        return self.call("fill", minute, **(data | patch))

    def test_two_identical_fills_and_one_decision(self):
        self.assertEqual(self.order()["order"]["status"], "open")
        self.assertTrue(self.order(limit_price="10.0")["duplicate"])
        first = self.fill()
        self.assertEqual(first["order"]["status"], "partial")
        self.assertEqual(self.account()["cash"], "2019.00")
        self.assertTrue(self.fill(price="10.2", quantity="100")["duplicate"])
        self.assertEqual(self.account()["version"], 2)
        second = self.fill("报2")
        order = second["order"]
        self.assertEqual((order["filled"], order["notional"], order["cash_change"]), (200, "2040.00", "2038.00"))
        self.assertEqual((order["status"], order["fee"], order["slippage"]), ("filled", "2.00", "10.00"))
        self.assertEqual(order["average_price"], "10.200000")
        account = self.account()
        pos, = account["positions"]
        self.assertEqual((pos["available"], pos["quantity"], account["cash"]), (50, 100, "3038.00"))
        self.order(order_id="单2")
        result = execution.by_decision(self.db, self.decision)
        self.assertEqual((len(result["orders"]), len(result["events"]), result["decision_count"]), (2, 2, 1))
        self.assertEqual(result["orders"], self.call("history")["orders"])
        self.assertEqual(execution.by_decision(self.db, "b" * 32)["events"], [])
        self.assertEqual(portfolio.dump(self.db)["accounts"][0], account)
        with self.assertRaises(Invalid):
            self.fill("报3")
        with self.assertRaises(Invalid):
            self.call("cancel", event_id="撤1")
        self.verify(9, cash="3050")
        self.assertEqual(self.account()["positions"], [pos])
        self.assertEqual(self.account()["version"], 4)

    def test_decision_groups_orders_per_direction(self):
        self.order(quantity=10)
        self.order(order_id="第二次", quantity=20)
        self.order(order_id="反向", side="buy", quantity=5)
        self.fill(quantity=10, price="11")
        self.fill("第二次", 6, order_id="第二次", quantity=20, price="10")
        self.fill("反向", 7, order_id="反向", quantity=5, price="9")
        result = execution.by_decision(self.db, self.decision)
        self.assertEqual(result["decision_count"], 1)
        sales, buys = result["decision_totals"]
        self.assertEqual((sales["side"], sales["filled"], sales["average_price"]), ("sell", 30, "10.333333"))
        self.assertEqual((buys["side"], buys["filled"], buys["fee"]), ("buy", 5, "1.00"))

    def test_partial_cancel_reject_and_conflicting_ids(self):
        self.order()
        with self.assertRaises(Invalid):
            self.order(quantity=1)
        self.fill()
        for action, values in [("reject", dict(event_id="拒1")), ("cancel", dict(event_id="撤1", at=stamp(4))),
                               ("flow", dict(event_id="报1", amount="1"))]:
            with self.assertRaises(Invalid):
                self.call(action, **values)
        for values in (dict(price="10.1"), dict(fee="2"), dict(source="另一来源")):
            with self.assertRaises(Invalid):
                self.fill(**values)
        result = self.call("cancel", event_id="撤1", reason="余量撤销")
        self.assertEqual((result["order"]["status"], result["order"]["unfilled"]), ("cancelled", 100))
        self.assertTrue(self.fill()["duplicate"])
        with self.assertRaises(Invalid):
            self.fill("报2")
        self.order(order_id="单2")
        result = self.call("reject", order_id="单2", event_id="拒2", reason="条件不符")
        self.assertEqual(result["order"]["status"], "rejected")
        with self.assertRaises(Invalid):
            self.fill("报2", order_id="单2")
        self.assertEqual(self.account()["version"], 2)

    def test_simultaneous_orders_cannot_sell_the_same_position_twice(self):
        self.verify(1, positions=[dict(asset_id=self.asset, quantity=100, available=100)])
        self.order(quantity=100)
        self.order(quantity=100, order_id="重复卖出")
        self.order(quantity=100, order_id="新买入", side="buy", limit_price="11")
        self.fill()
        with self.assertRaises(Invalid):
            self.fill("报2", order_id="重复卖出")
        self.assertEqual(self.account()["cash"], "2019.00")
        self.fill("报3", order_id="新买入")
        self.assertEqual(self.account()["cash"], "998.00")
        self.assertEqual(self.account()["positions"][0]["quantity"], 100)

    def test_late_fill_after_manual_reconciliation_and_clear(self):
        self.verify(9, cash="4059", positions=[dict(asset_id=self.asset, quantity=0)])
        self.verify(10, cash="4030")
        before = self.account()
        self.order(quantity=300)
        item = self.fill(minute=11, at=stamp(7), quantity=300)["event"]
        self.assertEqual(item["balance"]["changes"], {})
        self.assertEqual(set(item["balance"]["covered"]), {"cash", self.asset})
        self.assertEqual(item["balance"]["verified_at"]["cash"], stamp(9))
        self.assertTrue(execution.snapshot(self.db, self.key, when(8))["problems"])
        self.assertFalse(execution.snapshot(self.db, self.key, when(9))["problems"])
        self.assertEqual((item["at"], item["recorded_at"]), (stamp(7), stamp(11)))
        self.assertEqual(self.account(), before)
        self.assertEqual(self.call("history", 12)["problems"], [])

    def test_late_fill_can_only_explain_part_before_cancel(self):
        self.order()
        self.call("cancel", 7, event_id="撤1")
        self.verify(10, cash="2019", positions=[dict(asset_id=self.asset, quantity=200)])
        result = self.fill(minute=11, at=stamp(5))
        self.assertEqual((result["order"]["filled"], result["order"]["status"]), (100, "cancelled"))
        self.assertEqual(self.account()["version"], 2)
        with self.assertRaises(Invalid):
            self.fill("同刻", minute=12, at=stamp(7), quantity=10)
        with self.assertRaises(Invalid):
            self.fill("无余量", minute=12, at=stamp(6), quantity=100)
        self.assertEqual(self.call("history", 12)["orders"][0]["unfilled"], 100)

    def test_partial_page_updates_only_uncovered_component(self):
        self.verify(8, positions=[dict(asset_id=self.asset, quantity=200, available=150)])
        self.order()
        balance = self.fill(minute=9, at=stamp(4))["event"]["balance"]
        self.assertEqual(balance["changes"], {"cash": "2019.00"})
        self.assertEqual(balance["applied_at"], stamp(8))
        self.assertTrue(execution.snapshot(self.db, self.key, when(5))["problems"])
        self.assertFalse(execution.snapshot(self.db, self.key, when(8))["problems"])
        self.assertEqual(self.account()["cash_as_of"], stamp(4))
        self.assertEqual(self.account()["as_of"], stamp(8))
        self.verify(13, cash="3038")
        second = self.fill("报2", minute=15, at=stamp(10))["event"]
        self.assertEqual(second["balance"]["covered"], ["cash"])
        self.assertEqual(self.account()["cash"], "3038.00")
        row, = self.account()["positions"]
        self.assertEqual((row["quantity"], row["available"], row["as_of"]), (100, 50, stamp(10)))

    def test_missing_historical_holding_requires_explicit_zero_or_quantity(self):
        with self.db:
            asset = portfolio.handle(self.db, "asset", dict(name="旧持有", code="OLD", market="SH", kind="etf",
                                                             currency="CNY", valid_from="2024-01-01"))["id"]
        zero = dict(asset_id=asset, quantity=0, available=0)
        with self.assertRaises(Invalid):
            self.verify(1, positions=[zero])
        self.order(decision_id=None, asset_id=asset)
        self.verify(7, cash="2019")
        self.fill(minute=8, at=stamp(6))
        current = self.account()
        self.assertEqual((current["cash"], len(current["positions"])), ("2019.00", 1))
        self.assertTrue(execution.needs_position(self.db, self.key, asset, when(8)))
        self.assertTrue(self.call("history", 8)["problems"])
        self.verify(9, positions=[zero])
        self.assertFalse(execution.needs_position(self.db, self.key, asset, when(9)))
        self.assertEqual(self.call("history", 10)["problems"], [])
        with self.assertRaises(Invalid):
            self.verify(10, positions=[zero])

    def test_unknown_fee_and_missing_reference_do_not_become_zero(self):
        self.order()
        result = self.fill(fee=None, reference_price=None)
        for field in ("fee", "cash_change", "slippage"):
            self.assertIsNone(result["order"][field])
        self.assertEqual(self.account()["cash"], "1000.00")
        self.assertEqual(self.account()["positions"][0]["quantity"], 200)
        self.assertIn("现金", self.call("history")["problems"][0])
        with self.assertRaises(Invalid):
            self.call("hold", name="缺费用")
        self.fill("报2", 6)
        self.assertEqual(self.account()["cash"], "1000.00")
        self.verify(7, cash="3038")
        self.assertEqual(execution.snapshot(self.db, self.key, when(7))["problems"], [])
        self.assertTrue(execution.snapshot(self.db, self.key, when(6))["problems"])

    def test_unordered_fill_flags_unverified_components(self):
        self.order()
        self.fill(minute=7)
        state = self.account()
        late = self.fill("迟到", minute=8, at=stamp(5))["event"]
        self.assertEqual(set(late["balance"]["pending"]), {self.asset, "cash"})
        self.assertEqual(self.account(), state)
        self.verify(9, cash="3038", positions=[dict(asset_id=self.asset, quantity=100)])
        self.assertFalse(self.call("history", 9)["problems"])

    def test_buy_rounding_and_limits(self):
        self.order(side="buy", quantity=100)
        with self.assertRaises(Invalid):
            self.fill(price="10")
        with self.assertRaises(Invalid):
            self.fill(price="10.01", quantity=1)
        result = self.fill(quantity=2, price="1.0025", fee="0.01", reference_price="1.005")
        self.assertEqual(result["order"]["slippage"], "-0.01")
        self.assertEqual(self.account()["cash"], "997.98")
        self.assertEqual(self.account()["positions"][0]["available"], 250)
        self.assertEqual(ledger.proceeds("999999999.999999", 999999999999), 99_999_999_999_899_900_000_000)

    def test_validation_and_insufficient_available(self):
        for patch in (dict(decision_id="b" * 32), dict(side=[]), dict(quantity=False), dict(quantity=0),
                      dict(quantity="１"), dict(quantity="1.1"), dict(at=stamp(-1)), dict(at=stamp(3)),
                      dict(at="2024-03-01T10:00:00"), dict(source=""), dict(limit_price="1e3"), dict(more=True)):
            with self.subTest(patch=patch), self.assertRaises(Invalid):
                self.order(**patch)
        self.order(quantity=300)
        for patch in (dict(quantity=251), dict(quantity=301), dict(price="9.99"), dict(event_id=" "),
                      dict(order_id="无此单"), dict(price=1.2), dict(fee="0.001"), dict(price="0"),
                      dict(at=stamp(1)), dict(fee="-1"), dict(reference_price="NaN")):
            with self.subTest(patch=patch), self.assertRaises(Invalid):
                self.fill(**patch)
        for value in ("-1000.01", "0", "-0.00", 1.0, True, "0.001", "999999999999.99"):
            with self.subTest(value=value), self.assertRaises(Invalid):
                self.call("flow", event_id="转账", amount=value)
        self.assertEqual(self.account()["version"], 1)
        self.assertEqual(self.call("history")["events"], [])

    def test_market_and_currency_boundaries(self):
        for market, kind in (("SH", "index"), ("HK", "stock"), ("US", "etf")):
            asset = portfolio.handle(self.db, "asset", dict(name="试算", market=market, kind=kind, currency="CNY",
                                                           code="DEMO", valid_from="2020-01-01"))["id"]
            self.db.commit()
            with self.assertRaises(Invalid):
                self.order(asset_id=asset, decision_id=None)
        key = portfolio.handle(self.db, "account", dict(name="外币", kind="real", currency="USD"))["id"]
        self.db.commit()
        with self.assertRaises(Invalid):
            self.call("flow", account_id=key, amount="5", event_id="转账")

    def test_hold_cash_flows_dividend_split_and_sale(self):
        hold = self.call("hold", 1, name="持有起点")["hold_id"]
        self.assertEqual(self.account(hold)["positions"], self.account()["positions"])
        self.order(quantity=250)
        self.fill(quantity=250)
        self.call("flow", 6, event_id="入", amount="400")
        dividend = self.call("corporate", 7, event_id="派", dividend_per_share="0.10")["event"]
        self.assertEqual(dividend["balance"]["cash_change"], "5.00")
        self.assertEqual(dividend["mirrors"][hold]["cash_change"], "30.00")
        self.call("flow", 8, event_id="出", amount="-100")
        self.call("corporate", 9, event_id="拆", split_numerator=2, split_denominator=1)
        self.assertTrue(self.call("corporate", 9, event_id="拆", split_numerator=2, split_denominator=1)["duplicate"])
        self.assertEqual((self.account()["cash"], self.account(hold)["cash"]), ("3854.00", "1330.00"))
        self.assertEqual(self.account()["positions"][0]["quantity"], 100)
        self.assertEqual(self.account(hold)["positions"][0]["quantity"], 600)
        comparison = execution.control(self.db, hold, when(9))
        self.assertEqual(comparison["problems"], [])
        self.assertEqual([item["amount"] for item in comparison["flows"]], ["400.00", "-100.00"])
        self.assertEqual(execution.snapshot(self.db, hold, when(0))["version"], 0)
        self.assertEqual(execution.snapshot(self.db, hold, when(7))["cash"], "1430.00")
        self.assertEqual(execution.snapshot(self.db, hold, when(9))["cash"], "1330.00")
        with self.assertRaises(Invalid):
            self.call("flow", 10, event_id="转", amount="1", account_id=hold)
        with self.assertRaises(Invalid):
            self.order(account_id=hold)
        with self.assertRaises(sqlite3.IntegrityError), self.db:
            self.db.execute("INSERT INTO portfolio_history VALUES(?,99,'{}')", (hold,))

    def test_hold_keeps_position_after_liquidation_and_failed_mirror(self):
        self.verify(1, positions=[dict(asset_id=self.asset, quantity=300, available=300)])
        hold = self.call("hold", 2, name="持有")["hold_id"]
        self.order(quantity=300)
        self.fill(quantity=300)
        self.call("corporate", 6, event_id="分红", dividend_per_share="0.10")
        self.assertEqual(self.account()["positions"], [])
        self.assertEqual(self.account()["cash"], "4059.00")
        self.assertEqual(self.account(hold)["cash"], "1030.00")
        self.call("flow", 7, event_id="大额出金", amount="-2000")
        self.assertEqual(self.account()["cash"], "2059.00")
        self.assertEqual(self.account(hold)["cash"], "1030.00")
        self.assertTrue(execution.control(self.db, hold, when(7))["problems"])
        self.assertTrue(execution.snapshot(self.db, hold, when(7))["problems"])
        self.assertFalse(execution.control(self.db, hold, when(6))["problems"])
        self.verify(8, cash="2050")
        self.assertIn("校准", execution.control(self.db, hold, when(8))["problems"][-1])

    def test_distribution_uses_record_date_position_and_each_account(self):
        hold = self.call("hold", 1, name="按登记日")["hold_id"]
        self.order()
        self.fill()
        payment = dict(event_id="派息", dividend_per_share="0.10")
        with self.assertRaises(Invalid):
            self.call("corporate", 9, record_at=stamp(10), **payment)
        event = self.call("corporate", 9, record_at=stamp(4), **payment)["event"]
        self.assertEqual(event["balance"]["eligible_quantity"], 300)
        self.assertEqual(self.account()["cash"], "2049.00")
        self.assertEqual(self.account(hold)["cash"], "1030.00")
        with self.assertRaises(Invalid):
            self.call("corporate", 9, record_at=stamp(8), **payment)
        result = self.call("corporate", 10, event_id="第二次", dividend_per_share="0.10", record_at=stamp(8))
        self.assertEqual(result["event"]["balance"]["cash_change"], "20.00")
        self.assertEqual(result["event"]["mirrors"][hold]["cash_change"], "30.00")

    def test_invalid_actions_order_foreign_keys_and_atomic_failure(self):
        hold = self.call("hold", 1, name="对照")["hold_id"]
        self.order()
        for bad in (dict(split_numerator=1, split_denominator=7), dict(split_numerator=0, split_denominator=1),
                    dict(dividend_per_share="0"), dict(dividend_per_share="1", split_numerator=2)):
            with self.assertRaises(Invalid):
                self.call("corporate", event_id="公司行动", **bad)
        with self.assertRaises(sqlite3.IntegrityError), self.db:
            self.db.execute("DELETE FROM events WHERE entry=?", (self.decision,))
        with self.assertRaises(sqlite3.IntegrityError), self.db:
            self.db.execute("DELETE FROM portfolio_accounts WHERE id=?", (self.key,))
        self.db.execute("""CREATE TEMP TRIGGER fault BEFORE INSERT ON execution_events
                           BEGIN SELECT RAISE(ABORT,'合成写入故障'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.call("flow", event_id="入金", amount="1")
        self.assertEqual(self.account()["version"], 1)
        self.assertEqual(self.account(hold)["version"], 1)
        self.db.execute("DROP TRIGGER fault")
        self.call("flow", event_id="入金", amount="1")
        self.assertEqual(self.account(hold)["cash"], "1001.00")
        self.db.execute("PRAGMA query_only=ON")
        self.assertEqual(len(execution.handle(self.db, "history", {"account_id": self.key}, when(5))["events"]), 1)


if __name__ == "__main__":
    unittest.main()
