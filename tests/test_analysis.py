"""仅用合成资料，连同真实余额版本、执行与报价筛选一起验证。"""

from datetime import datetime, timedelta, timezone
import json
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from backend import analysis, execution, market
from engine.history import backtest
from journal import portfolio
from journal.store import Invalid, Journal


START = datetime(2025, 3, 3, 7, tzinfo=timezone.utc)
DAY = timedelta(days=1)
END = START + 2 * DAY


class Fixture(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.journal = Journal(temp.name)
        self.db = self.journal.connect()
        self.addCleanup(self.db.close)
        self.db.execute("BEGIN IMMEDIATE")
        for module in (execution, market, analysis):
            module.setup(self.db)
        self.account = portfolio.handle(self.db, "account", dict(name="练习", kind="paper", currency="CNY"), START)["id"]
        self.stock = self.asset("stock")
        self.etf = self.asset("etf")
        self.index = self.asset("index")

    def asset(self, kind, **changes):
        item = dict(market="SH", kind=kind, code="DEMO" + kind, name="合成" + kind,
                    valid_from="2025-01-01", currency="CNY")
        return portfolio.handle(self.db, "asset", {**item, **changes}, START)["id"]

    def balance(self, cash="100.00", stock=100, etf=0, at=START):
        positions = [dict(asset_id=key, quantity=qty, available=qty)
                     for key, qty in ((self.stock, stock), (self.etf, etf)) if qty]
        data = dict(account_id=self.account, as_of=at.isoformat(), positions=positions,
                    version=portfolio._account(self.db, self.account)["version"], source="合成余额")
        if cash is not None:
            data["cash"] = cash
        preview = portfolio.handle(self.db, "preview", data, at)
        portfolio.handle(self.db, "confirm", dict(data, token=preview["token"], confirm="确认"), at)

    def quote(self, key, price, at=START, *, visible=None, recorded=None, session="close"):
        row = dict(kind="quote", asset_id=key, source="合成行情", price=price, as_of=at.isoformat(),
                   available_at=(visible or at).isoformat(), session=session)
        market.ingest(self.db, [row], recorded or visible or at)

    def call(self, action, at=START, **data):
        result = analysis.handle(self.db, action, data, at)
        json.dumps(result, allow_nan=False)
        return result

    def valuation(self, at=START, **kwargs):
        return self.call("valuation", at, account_id=self.account, **kwargs)

    def execute(self, action, when, **item):
        data = dict(item, account_id=self.account, source="合成回报", at=when.isoformat())
        return execution.handle(self.db, action, data, when)


class ValuationTests(Fixture):
    def test_current_risk_and_read_only_weight_projection(self):
        self.balance(cash="4000", stock=200, etf=1000)
        self.quote(self.stock, "20")
        self.quote(self.etf, "2.0000")
        self.db.execute("PRAGMA query_only=ON")
        result = self.valuation()
        self.assertTrue(result["complete"])
        self.assertFalse(result["conditional"])
        self.assertEqual(result["market_value"], "6000.00")
        self.assertEqual(result["net_value"], "10000.00")
        self.assertEqual(result["risk"], dict(largest_percent="40.00", stock_percent="40.00", etf_percent="20.00",
                                              stress_pct="10.00", stress_loss="600.00", stressed_value="9400.00"))
        self.assertEqual(self.valuation(stress_pct="100")["risk"]["stressed_value"], "4000.00")
        projection = analysis.weights(self.db, self.account, START)
        self.assertEqual(projection["cash_percent"], "40.00")
        self.assertEqual(projection["version"], 1)
        self.assertEqual(projection["quote_as_of"], START.isoformat())
        self.assertEqual(set(projection["weights"][0]), {"asset_id", "kind", "percent"})
        self.assertNotIn("合成", json.dumps(projection, ensure_ascii=False))

    def test_unknown_balance_missing_price_and_partially_refreshed_rows(self):
        self.assertFalse(self.valuation()["complete"])
        self.assertIsNone(analysis.weights(self.db, self.account, START))
        self.balance(cash=None, etf=100)
        self.quote(self.stock, "10")
        self.assertIsNone(self.valuation()["market_value"])
        self.quote(self.etf, "1.5")
        self.assertEqual(self.valuation()["market_value"], "1150.00")
        self.assertIsNone(self.valuation()["net_value"])
        self.assertIsNone(analysis.weights(self.db, self.account, START))
        self.balance(stock=0, etf=100, at=START + DAY)
        self.quote(self.stock, "9", START + DAY)
        self.quote(self.etf, "1.5", START + DAY)
        later = self.valuation(START + DAY)
        self.assertTrue(later["complete"] and later["conditional"])
        self.assertEqual(later["positions_as_of"], START.isoformat())
        self.assertEqual(later["quote_as_of"], (START + DAY).isoformat())
        self.assertEqual(later["net_value"], "1150.00")

    def test_cash_only_and_zero_total(self):
        self.balance(stock=0, cash="0")
        self.assertEqual(self.valuation()["net_value"], "0.00")
        self.assertIsNone(analysis.weights(self.db, self.account, START))
        self.balance(stock=0, cash="5.35", at=START + DAY)
        result = analysis.weights(self.db, self.account, START + DAY)
        self.assertEqual(result["cash_percent"], "100.00")
        self.assertIsNone(result["quote_as_of"])
        self.assertEqual(result["weights"], [])

    def test_rounding_after_aggregation_and_remainders(self):
        self.balance(cash="0", stock=1, etf=1)
        self.quote(self.stock, "0.005")
        self.quote(self.etf, "0.005")
        self.assertEqual(self.valuation()["net_value"], "0.01")
        self.balance(cash="1", stock=1, etf=1, at=END)
        self.quote(self.stock, "1", END)
        self.quote(self.etf, "1", END)
        view = analysis.weights(self.db, self.account, END)
        parts = [row["percent"] for row in view["weights"]] + [view["cash_percent"]]
        self.assertCountEqual(parts, ["33.33", "33.33", "33.34"])
        ordered = {row["kind"]: row["percent"] for row in view["weights"]}
        self.assertEqual(ordered, {"stock": "33.34", "etf": "33.33"})

    def test_unsupported_market_and_invalid_arguments(self):
        self.stock = self.asset("stock", market="HK")
        self.balance()
        self.assertFalse(self.valuation()["complete"])
        for value in (True, 25, "0", "100.01", "2.200", "NaN", "-1"):
            with self.subTest(value=value), self.assertRaises(Invalid):
                self.valuation(stress_pct=value)
        with self.assertRaises(Invalid):
            self.valuation(quantity=3)
        with self.assertRaises(Invalid):
            self.call("wrong")

    def test_snapshot_latest_per_east_day_and_pagination(self):
        self.balance()
        self.assertEqual(analysis.snapshot_all(self.db, START), dict(count=1, missing=1))
        self.quote(self.stock, "10")
        later = START + timedelta(hours=1)
        self.assertEqual(analysis.snapshot_all(self.db, later), dict(count=1, missing=0))
        self.assertEqual(analysis.snapshot_all(self.db, START)["count"], 0)
        analysis.snapshot_all(self.db, START + timedelta(hours=9))
        rows = self.call("snapshots", END, account_id=self.account)["snapshots"]
        self.assertEqual([r["day"] for r in rows], ["2025-03-04", "2025-03-03"])
        self.assertEqual(rows[1]["as_of"], later.isoformat())
        page = self.call("snapshots", END, account_id=self.account, limit=1, before="2025-03-04")
        self.assertEqual(page["snapshots"], rows[1:])
        with self.assertRaises(Invalid):
            self.call("snapshots", END, account_id=self.account, limit=True)


class ObservationTests(Fixture):
    def setUp(self):
        super().setUp()
        self.balance()
        hold = execution.handle(self.db, "hold", dict(account_id=self.account, name="独立持有"), START)
        self.hold = hold["hold_id"]
        self.lock = dict(hold_id=self.hold, end_at=END.isoformat(), alternative="持有不动", price_rule="收盘估值")

    def lock_id(self, **changes):
        return self.call("lock", **{**self.lock, **changes})["window_id"]

    def sell(self, fee="1"):
        self.execute("order", START + DAY, order_id="委托", asset_id=self.stock, side="sell", quantity=100)
        self.execute("fill", START + DAY, order_id="委托", event_id="回报", quantity=100,
                     price="10", fee=fee, reference_price="10.10")

    def test_common_flow_dividend_and_fixed_cutoff(self):
        self.quote(self.stock, "10")
        key = self.lock_id()
        self.assertFalse(self.call("comparison", START + DAY, window_id=key)["comparable"])
        self.sell()
        self.execute("flow", START + DAY, event_id="入金", amount="500")
        self.quote(self.stock, "8", START + DAY)
        self.execute("corporate", END, asset_id=self.stock, event_id="分红", dividend_per_share="0.50")
        self.quote(self.stock, "12", END)
        self.quote(self.stock, "99", END + DAY)
        self.execute("flow", END + DAY, event_id="期后入金", amount="700")
        self.db.execute("PRAGMA query_only=ON")
        result = self.call("comparison", END + DAY, window_id=key)
        self.assertTrue(result["comparable"], result["reasons"])
        self.assertEqual(result["actual"]["net_value"], "1599.00")
        self.assertEqual(result["hold"]["net_value"], "1850.00")
        self.assertEqual(result["actual_gain"], "-1.00")
        self.assertEqual(result["hold_gain"], "250.00")
        self.assertEqual(result["difference"], "-251.00")
        self.assertEqual(result["drawdown"]["actual_bps"], 9)
        self.assertEqual(result["drawdown"]["hold_bps"], 1818)
        self.assertEqual(len(result["flows"]), 1)
        self.assertFalse(self.call("comparison", END, hold_id=self.hold)["comparable"])

    def test_no_opening_quote_and_missing_terms_remain_qualitative(self):
        key = self.lock_id(alternative=None, price_rule=None)
        self.quote(self.stock, "10", recorded=END)
        self.quote(self.stock, "12", END)
        result = self.call("comparison", END, window_id=key)
        self.assertFalse(result["comparable"])
        self.assertIsNone(result["difference"])
        self.assertGreaterEqual(len(result["reasons"]), 3)
        self.assertIsNone(result["window"]["opening"]["actual"]["net_value"])

    def test_mismatch_after_sale_refuses_lock(self):
        self.sell()
        with self.assertRaises(Invalid):
            self.call("lock", START + DAY, **self.lock)

    def test_impossible_mirror(self):
        self.quote(self.stock, "10")
        key = self.lock_id()
        self.sell()
        self.execute("flow", END, event_id="出金", amount="-300")
        self.quote(self.stock, "13", END)
        result = self.call("comparison", END, window_id=key)
        self.assertFalse(result["comparable"])
        self.assertIsNone(result["difference"])
        self.assertIsNone(analysis.weights(self.db, self.hold, END))

    def test_pending_balance_blocks_account_total(self):
        self.quote(self.stock, "10")
        key = self.lock_id()
        self.sell(fee=None)
        self.quote(self.stock, "13", END)
        self.assertFalse(self.valuation(END)["complete"])
        self.assertIsNone(self.valuation(END)["net_value"])
        self.assertFalse(self.call("comparison", END, window_id=key)["comparable"])

    def test_missing_intermediate_quote_blocks_only_drawdown(self):
        self.quote(self.stock, "10")
        key = self.lock_id()
        self.execute("flow", START + DAY, event_id="小额", amount="-25.00")
        self.quote(self.stock, "11", END)
        result = self.call("comparison", END, window_id=key)
        self.assertEqual(result["difference"], "0.00")
        self.assertEqual(result["actual_gain"], "100.00")
        self.assertFalse(result["drawdown"]["complete"])
        self.assertIsNone(result["drawdown"]["hold_bps"])

    def test_window_once_and_journal_delete_guard(self):
        decision = self.journal.change_in(self.db, "choice", dict(
            asset_ids=[self.stock], words="继续观察", stage="hold"), now=START)["id"]
        self.quote(self.stock, "10")
        with self.assertRaises(Invalid):
            self.lock_id(end_at=START.isoformat())
        with self.assertRaises(Invalid):
            self.lock_id(price_rule="事后最高价")
        key = self.lock_id(decision_id=decision)
        with self.assertRaises(Invalid):
            self.lock_id()
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("DELETE FROM events WHERE entry=?", (decision,))
        row, = self.call("windows", END, account_id=self.account)["windows"]
        self.assertEqual(row["window_id"], key)
        self.assertTrue(row["due"])
        self.assertEqual(row["decision_version"], 1)
        self.assertNotIn("opening", row)
        with self.assertRaises(Invalid):
            self.call("comparison", END, window_id=key, hold_id=self.hold)

    def test_no_intraday_fallback_for_close(self):
        self.quote(self.stock, "10")
        key = self.lock_id()
        self.quote(self.stock, "8", END, session="intraday")
        self.assertFalse(self.call("comparison", END, window_id=key)["comparable"])

    def test_explicit_intraday_rule_and_manual_reconciliation(self):
        self.quote(self.stock, "10")
        key = self.lock_id(price_rule="最新可见价")
        self.quote(self.stock, "8", END, session="intraday")
        result = self.call("comparison", END, window_id=key)
        self.assertEqual(result["actual_gain"], "-200.00")
        self.balance(cash="120", at=END)
        self.assertFalse(self.call("comparison", END, window_id=key)["comparable"])

    def test_late_journal_entry_cannot_become_prior_evidence(self):
        decision = self.journal.change_in(self.db, "choice", dict(
            asset_ids=[self.stock], words="事后补记", stage="intent", occurred_at=(START - DAY).isoformat()),
            now=START)["id"]
        self.quote(self.stock, "10")
        key = self.lock_id(decision_id=decision)
        self.quote(self.stock, "8", END)
        result = self.call("comparison", END, window_id=key)
        self.assertFalse(result["comparable"])
        self.assertIn("补记", "".join(result["reasons"]))

    def test_locked_start_cannot_change_via_late_record(self):
        self.quote(self.stock, "10")
        key = self.call("lock", START + timedelta(hours=2), **self.lock)["window_id"]
        self.execute("flow", START + timedelta(hours=1), event_id="迟报", amount="20")
        self.quote(self.stock, "10", END)
        result = self.call("comparison", END, window_id=key)
        self.assertFalse(result["comparable"])
        self.assertIn("起点版本", "".join(result["reasons"]))

    def test_withdrawal_does_not_create_drawdown(self):
        for at in (START, START + DAY, END):
            self.quote(self.stock, "10", at)
        key = self.lock_id()
        self.execute("flow", START + DAY, event_id="提现", amount="-75.50")
        result = self.call("comparison", END, window_id=key)
        self.assertEqual(result["actual_gain"], "0.00")
        self.assertEqual(result["drawdown"]["actual_bps"], 0)
        self.assertEqual(result["drawdown"]["hold_bps"], 0)

    def test_fixed_visibility_for_late_close_and_later_revision(self):
        self.quote(self.stock, "10")
        strict = self.lock_id(recorded=True)
        second = execution.handle(self.db, "hold", dict(account_id=self.account, name="另一对照"), START)
        ordinary = self.lock_id(hold_id=second["hold_id"])
        self.quote(self.stock, "11", END, recorded=END + DAY)
        self.quote(self.stock, "99", END, visible=END + DAY)
        self.assertFalse(self.call("comparison", END + DAY, window_id=strict)["comparable"])
        result = self.call("comparison", END + DAY, window_id=ordinary)
        self.assertEqual(result["actual_gain"], "100.00")
        self.assertIn("入库", "".join(result["actual"]["reasons"]))

    def test_late_only_intermediate_close_counts_as_missing(self):
        self.quote(self.stock, "10")
        key = self.lock_id(recorded=True)
        self.quote(self.stock, "8", START + DAY, recorded=END)
        self.quote(self.stock, "11", END)
        result = self.call("comparison", END, window_id=key)
        self.assertEqual(result["actual_gain"], "100.00")
        self.assertFalse(result["drawdown"]["complete"])
        self.assertIsNone(result["drawdown"]["actual_bps"])


class HistoricalTests(Fixture):
    def setUp(self):
        super().setUp()
        self.params = dict(asset_id=self.stock, benchmark_id=self.index, rule="buy_hold",
                           start_at="2025-03-03T15:00:00+08:00", end_at=END.isoformat(),
                           capital="10000", lot=100, fee_bps=10, slippage_bps=100)

    def prices(self, stock=(9, 10, 11), index=(95, 100, 105), recorded=None):
        for key, series in ((self.stock, stock), (self.index, index)):
            for i, price in enumerate(series):
                self.quote(key, str(price), START + i * DAY, recorded=recorded)

    def run_test(self, **changes):
        return self.call("backtest", END + 5 * DAY, **{**self.params, **changes})

    def test_hand_calculation_filtered_close_and_replay(self):
        self.prices()
        self.quote(self.stock, "99", START, visible=START + DAY)
        self.quote(self.stock, "77", START + timedelta(hours=1), session="intraday")
        self.db.execute("PRAGMA query_only=ON")
        result = self.run_test(source="合成行情")
        self.assertTrue(result["comparable"], result["reasons"])
        self.assertEqual(result["strategy"], dict(cash="900.91", quantity=900, value="10800.91", fees="9.09",
                                                  slippage="90.00", return_bps=801, max_drawdown_bps=99))
        self.assertEqual(result["benchmark"], dict(value="10500.00", start_date="2025-03-04",
                                                   return_bps=500, max_drawdown_bps=0))
        self.assertEqual(result["difference"], "300.91")
        trade, = result["trades"]
        self.assertEqual((trade["price"], trade["amount"], trade["signal_date"]),
                         ("10.10000000", "9090.00", "2025-03-03"))
        self.assertEqual([p["asset"]["price"] for p in result["path"]], ["9", "10", "11"])
        self.assertEqual(result, self.call("backtest", END, **result["params"]))
        replay = backtest([p["asset"] for p in result["path"]], [p["benchmark"] for p in result["path"]],
                          result["params"])
        for field in ("strategy", "benchmark", "difference", "trades", "path"):
            self.assertEqual(replay[field], result[field])

    def test_ma_signal_next_sample_and_last_signal_open(self):
        self.prices((10, 11, 12, 11, 10, 11), (95, 100, 110, 99, 100, 105))
        result = self.run_test(rule="ma", lookback=1, capital="1000", lot=10, end_at=(START + 5 * DAY).isoformat())
        self.assertEqual([row["signal"] for row in result["path"]], [None, "buy", None, "sell", None, "buy"])
        self.assertEqual([row["quantity"] for row in result["path"]], [0, 0, 80, 80, 0, 0])
        self.assertEqual([(t["date"], t["price"], t["fee"], t["cash"]) for t in result["trades"]], [
            ("2025-03-05", "12.12000000", "0.97", "29.43"),
            ("2025-03-07", "9.90000000", "0.79", "820.64"),
        ])
        self.assertEqual(result["strategy"], dict(cash="820.64", quantity=0, value="820.64", fees="1.76",
                                                  slippage="17.60", return_bps=-1794, max_drawdown_bps=1794))
        self.assertEqual(result["benchmark"]["value"], "1050.00")
        self.assertEqual(result["benchmark"]["max_drawdown_bps"], 1000)
        self.assertEqual(result["difference"], "-229.36")

    def test_equal_keeps_state_and_appending_future_preserves_prior_path(self):
        self.prices((12, 8, 10, 10, 10), (1, 1, 1, 1, 1))
        opts = dict(rule="ma", lookback=2)
        first = self.run_test(end_at=(START + 4 * DAY).isoformat(), **opts)
        self.quote(self.stock, "2", START + 5 * DAY)
        self.quote(self.index, "250", START + 5 * DAY)
        later = self.run_test(end_at=(START + 5 * DAY).isoformat(), **opts)
        self.assertEqual(first["path"], later["path"][:5])
        self.assertEqual(first["trades"], later["trades"])
        self.assertEqual([d["signal"] for d in first["path"]], [None, None, None, "buy", None])
        self.assertEqual(first["trades"][0]["date"], "2025-03-07")

    def test_missing_and_malformed_inputs(self):
        self.prices()
        for key in self.params:
            data = self.params.copy()
            del data[key]
            with self.subTest(missing=key):
                result = self.call("backtest", END, **data)
                self.assertFalse(result["comparable"])
                self.assertTrue(result["reasons"])
        for bad in (dict(rule="ma"), dict(benchmark_id=self.etf), dict(asset_id=self.index),
                    dict(rule="ma", lookback=2), dict(source="其他")):
            with self.subTest(bad=bad):
                self.assertFalse(self.run_test(**bad)["comparable"])
        for invalid in (dict(rule="other"), dict(lot=True), dict(lot=0), dict(lookback=1), dict(recorded=1),
                        dict(capital=100), dict(capital="1e2"), dict(capital="0.00"), dict(capital="1.001"),
                        dict(fee_bps=0.5), dict(fee_bps=10000), dict(slippage_bps=-1), dict(slippage_bps=True),
                        dict(rule="ma", lookback=0), dict(rule="ma", lookback=True),
                        dict(start_at="2025-01-01"), dict(end_at="2025-01-01T00:00:00Z")):
            with self.subTest(invalid=invalid), self.assertRaises(Invalid):
                self.run_test(**invalid)

    def test_late_record_and_late_availability_are_distinct(self):
        self.prices(recorded=END + DAY)
        self.assertTrue(self.run_test()["comparable"])
        self.assertFalse(self.run_test(recorded=True)["comparable"])
        for key in (self.stock, self.index):
            self.quote(key, "1", START - DAY, visible=START)
        result = self.run_test(start_at=(START - DAY).isoformat())
        self.assertFalse(result["comparable"])
        self.assertIn("按期可见", result["reasons"][0])

    def test_misaligned_days_do_not_silently_shrink_sample(self):
        self.prices(index=(95, 100))
        result = self.run_test()
        self.assertFalse(result["comparable"])
        self.assertIn("错位", result["reasons"][0])

    def test_lot_cost_and_sizing_near_half_cent(self):
        self.prices()
        reason = self.run_test(capital="1011.00")["reasons"][0]
        for detail in ("2025-03-03", "2025-03-04", "1011.00", "1011.01", "不足一手"):
            self.assertIn(detail, reason)
        self.assertEqual(self.run_test(capital="1011.01")["trades"][0]["cash"], "0.00")
        opts = dict(capital="0.01", lot=1, fee_bps=0, slippage_bps=0)
        self.quote(self.stock, "0.0101", START + DAY, visible=START + DAY + timedelta(minutes=1))
        self.assertEqual(self.run_test(**opts)["strategy"]["quantity"], 1)
        self.quote(self.stock, "0.0150", START + DAY, visible=START + DAY + timedelta(minutes=2))
        self.assertFalse(self.run_test(**opts)["comparable"])


class WindowConfirmationTests(unittest.TestCase):
    def test_preview_cannot_cross_cutoff_or_price_change(self):
        from backend.service import Service

        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        app = Service(temp.name, create=True)

        def confirm(draft, at=START):
            return app.call("confirm", {"ticket": draft["ticket"]}, now=at)

        def preview(action, **data):
            return app.call("preview", {"action": action, "data": data}, now=START)

        stock = confirm(preview("portfolio.asset", market="SH", kind="stock", code="DEMO",
                                name="合成样例", currency="CNY", valid_from="2025-01-01"))["id"]
        account = confirm(preview("portfolio.account", name="练习", kind="paper", currency="CNY"))["id"]
        confirm(preview("portfolio.reconcile", account_id=account, version=0, source="合成余额",
                        as_of=START.isoformat(), cash="50", positions=[dict(asset_id=stock, quantity=100)]))
        quote = dict(kind="quote", asset_id=stock, source="样例", as_of=(START - timedelta(seconds=1)).isoformat())
        confirm(preview("market.ingest", rows=[dict(quote, available_at=quote["as_of"], price="10")]))
        hold = confirm(preview("execution.hold", account_id=account, name="持有"))["hold_id"]
        payload = dict(hold_id=hold, alternative="继续持有", price_rule="收盘估值",
                       end_at=(START + timedelta(minutes=1)).isoformat())
        draft = preview("analysis.lock", **payload)
        self.assertEqual(draft["effect"]["opening"]["actual"]["net_value"], "1050.00")
        confirm(preview("market.ingest", rows=[dict(quote, available_at=START.isoformat(), price="11")]))
        with self.assertRaises(Invalid):
            confirm(draft)
        with self.assertRaises(Invalid):
            confirm(preview("analysis.lock", **payload), START + timedelta(minutes=1))
        rows = app.call("read", {"action": "analysis.windows", "data": {}}, now=START)
        self.assertEqual(rows["windows"], [])
        window = confirm(preview("analysis.lock", **payload), START + timedelta(seconds=30))
        self.assertEqual(window["opening"]["actual"]["net_value"], "1150.00")
        self.assertEqual(window["start_at"], (START + timedelta(seconds=30)).isoformat())
