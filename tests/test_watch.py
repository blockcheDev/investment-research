"""仅用合成标的与独立临时手记测试观察、复查和送达回执。"""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import sqlite3
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest

from backend import market, study, watch
from journal import portfolio, research
from journal.store import Invalid, Journal


NOW = datetime(2030, 5, 1, 16, tzinfo=timezone.utc)  # 东八区 5 月 2 日零点
DAY = timedelta(days=1)
TICK = timedelta(microseconds=1)
EMPTY = {"triggered": 0, "queued": 0}
ASSET = dict(name="虚构标的", kind="stock", currency="CNY", code="DEMO", market="SH", valid_from="2028-01-01")


class WatchTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store = Journal(directory.name)
        self.db = self.store.connect()
        self.addCleanup(self.db.close)
        self.db.execute("BEGIN IMMEDIATE")
        market.setup(self.db)
        watch.setup(self.db)
        self.asset = portfolio.handle(self.db, "asset", ASSET, NOW)["id"]
        self.rule = dict(asset_id=self.asset, field="price", op="gte", value="1.20",
                         expires_at=(NOW + 2 * DAY).isoformat())

    def call(self, action, at=NOW, **data):
        return watch.handle(self.db, action, data, at)

    def add(self, **changes):
        return self.call("add", **{**self.rule, **changes})

    def ingest(self, kind="quote", as_of=NOW, available=NOW, recorded=NOW, **values):
        row = dict(kind=kind, asset_id=self.asset, as_of=as_of.isoformat(), available_at=available.isoformat(),
                   source="合成", **values)
        market.handle(self.db, "ingest", {"rows": [row]}, recorded)

    def test_default_off_decimal_equivalence_and_first_evidence_survives(self):
        self.assertEqual(self.call("list"), {"enabled": False, "rules": []})
        self.call("notify", enabled=False)
        key = self.add()
        self.assertRegex(key["id"], "^[a-f0-9]{32}$")
        self.assertEqual(key, self.add(value="1.2000", expires_at="2030-05-04T00:00:00+08:00", max_age_hours=24))
        self.assertEqual(self.call("list")["rules"][0]["condition"], "missing")
        self.ingest(price="1.20")
        self.assertEqual(watch.check(self.db, NOW), {"triggered": 1, "queued": 0})
        self.call("notify", enabled=True)
        self.ingest(price="2", as_of=NOW + TICK, available=NOW + TICK, recorded=NOW + TICK)
        self.assertEqual(watch.check(self.db, NOW + TICK), EMPTY)
        self.assertEqual(self.call("inbox")["items"], [])
        rule, = self.call("list", NOW + TICK)["rules"]
        self.assertEqual(rule["status"], "triggered")
        self.assertEqual(rule["evidence"]["price"], "1.20")
        self.assertEqual(rule["evidence"]["source"], "合成")
        self.assertEqual(rule["evidence"]["recorded_at"], NOW.isoformat())

    def test_clear_position_keeps_condition_and_invalid_asset_does_not_trigger(self):
        account = portfolio.handle(self.db, "account", dict(kind="paper", currency="CNY", name="示例"), NOW)
        for version, quantity in enumerate((100, 0)):
            data = dict(account_id=account["id"], version=version, source="合成", as_of=NOW.isoformat(),
                        positions=[dict(asset_id=self.asset, quantity=quantity)])
            preview = portfolio.handle(self.db, "preview", data, NOW)
            portfolio.handle(self.db, "confirm", dict(data, token=preview["token"], confirm="确认"), NOW)
            if not version:
                self.add(op="lte")
        self.assertEqual(portfolio.handle(self.db, "state", {}, NOW)["accounts"][0]["positions"], [])
        self.call("notify", enabled=True)
        self.ingest(price="1.19")
        self.assertEqual(watch.check(self.db, NOW), {"triggered": 1, "queued": 1})
        self.add(value="1.00")
        portfolio.handle(self.db, "close", dict(id=self.asset, valid_to="2030-05-02", confirm="结束"), NOW)
        self.assertEqual(watch.check(self.db, NOW + DAY), EMPTY)
        self.assertEqual(watch.pending(self.db, NOW + DAY)["items"], [])

    def test_delivery_and_owner_ack_are_independent_idempotent_and_read_only_polling(self):
        self.call("notify", enabled=True)
        self.add()
        self.add(op="lte")
        self.ingest(price="1.2")
        self.assertEqual(watch.check(self.db, NOW), {"triggered": 2, "queued": 2})
        changes = self.db.total_changes
        self.db.execute("PRAGMA query_only=ON")
        first, second = watch.pending(self.db, NOW)["items"]
        self.assertEqual(set(first), {"id", "text"})
        self.assertIn("SH 股票 DEMO", first["text"])
        self.assertNotIn("合成", first["text"])
        self.assertEqual(watch.pending(self.db, NOW)["items"], [first, second])
        self.assertEqual(watch.check(self.db, NOW), EMPTY)
        for action in watch.READS:
            json.dumps(self.call(action))
        self.db.execute("PRAGMA query_only=OFF")
        self.assertEqual(changes, self.db.total_changes)
        for at in (NOW, NOW + TICK):
            self.assertEqual(watch.delivered(self.db, first["id"], at), {"id": first["id"]})
            self.call("ack", at, id=second["id"])
        self.assertEqual(watch.pending(self.db, NOW + TICK)["items"], [])
        messages = {row["id"]: row for row in self.call("inbox")["items"]}
        self.assertIsNone(messages[first["id"]]["acked_at"])
        self.assertIsNone(messages[second["id"]]["delivered_at"])
        self.assertEqual(messages[first["id"]]["delivered_at"], NOW.isoformat())
        self.assertEqual(messages[second["id"]]["acked_at"], NOW.isoformat())

    def test_disable_suppresses_unsent_even_after_reenable(self):
        self.call("notify", enabled=True)
        self.add()
        self.ingest(price="2")
        watch.check(self.db, NOW)
        self.assertEqual(len(watch.pending(self.db, NOW)["items"]), 1)
        for enabled in (False, False, True):
            self.call("notify", enabled=enabled)
            self.assertEqual(watch.check(self.db, NOW), EMPTY)
            self.assertFalse(watch.pending(self.db, NOW)["items"])
        msg, = self.call("inbox")["items"]
        self.assertTrue(msg["suppressed_at"])
        self.assertIsNone(msg["acked_at"])
        self.assertIsNone(msg["delivered_at"])

    def test_expiry_cancel_and_quote_freshness_rechecked_before_delivery(self):
        self.call("notify", enabled=True)
        self.add(expires_at=(NOW + TICK).isoformat())
        key = self.add(value="1.00")
        self.add(max_age_hours=1)
        self.ingest(price="1.21", as_of=NOW - timedelta(hours=1))
        self.assertEqual(watch.check(self.db, NOW)["queued"], 3)
        self.assertEqual(len(watch.pending(self.db, NOW)["items"]), 3)
        self.call("cancel", **key)
        self.assertEqual(len(watch.pending(self.db, NOW)["items"]), 2)
        self.assertFalse(watch.pending(self.db, NOW + TICK)["items"])
        self.assertIsInstance(self.call("list")["rules"][1]["evidence"], dict)

    def test_no_early_late_stale_or_cancelled_hits(self):
        self.add()
        self.add(expires_at=(NOW + TICK).isoformat())
        self.call("cancel", **self.add(value="1.10"))
        self.ingest(as_of=NOW - DAY - TICK, price="1.20")
        self.ingest(as_of=NOW, recorded=NOW + TICK, price="1.21")
        self.assertEqual(watch.check(self.db, NOW), EMPTY)
        self.assertEqual(self.call("list")["rules"][-1]["condition"], "stale")
        self.assertEqual(watch.check(self.db, NOW + TICK)["triggered"], 1)
        self.assertEqual([r["status"] for r in self.call("list", NOW + TICK)["rules"]],
                         ["cancelled", "expired", "triggered"])

    def test_latest_visible_report_and_valuation_missing_fields_and_decimal_precision(self):
        self.call("notify", enabled=True)
        self.add(field="net_profit", op="lte", value="-123456789012345678.0002")
        self.add(field="revenue", value="0")
        self.add(field="operating_cash_flow", value="1")
        self.add(field="pe_ttm", value="1.000002")
        self.add(field="pb", value="1.000001")
        self.ingest("report", as_of=NOW - 150 * DAY, revenue="5")
        self.ingest("report", as_of=NOW - 50 * DAY, period="q1", net_profit="-123456789012345678.0001",
                    operating_cash_flow="1")
        self.ingest("valuation", pe_ttm="1.000001", pb="1.000001")
        self.assertEqual(watch.check(self.db, NOW), {"triggered": 2, "queued": 2})
        self.assertTrue(any("一季报" in item["text"] for item in watch.pending(self.db, NOW)["items"]))
        rules = {r["field"]: r for r in self.call("list")["rules"]}
        self.assertEqual(rules["revenue"]["condition"], "missing")
        self.assertEqual(rules["net_profit"]["condition"], "unmet")
        self.assertEqual(rules["pe_ttm"]["condition"], "unmet")
        self.assertEqual(len(watch.pending(self.db, NOW + DAY)["items"]), 2)
        self.assertFalse(watch.pending(self.db, NOW + DAY + TICK)["items"])

    def test_latest_event_and_topic_at_local_midnight_move_or_clear_no_private_text(self):
        self.call("notify", enabled=True)
        choice = dict(stage="hold", assets=["示例"], words="私密原话", check_date="2030-05-02")
        entry = self.store.change_in(self.db, "choice", choice, now=NOW - TICK)
        draft = dict(title="私密标题", judgment="内容", check_date="2030-05-02")
        topic = research.handle(self.db, "topic", draft, NOW - TICK)
        self.assertEqual(self.call("due", NOW - TICK), {"today": "2030-05-01", "items": []})
        self.assertEqual([i["kind"] for i in self.call("due")["items"]], ["entry", "topic"])
        self.assertEqual(watch.check(self.db, NOW)["queued"], 2)
        self.assertNotIn("私密", json.dumps(watch.pending(self.db, NOW), ensure_ascii=False))
        topic = research.handle(self.db, "topic", dict(draft, **topic, title="更新"), NOW)
        self.db.execute("PRAGMA query_only=ON")
        self.assertEqual(watch.check(self.db, NOW), EMPTY)
        self.db.execute("PRAGMA query_only=OFF")
        review = dict(**entry, version=1, awareness="unknown", rethink="重看", conclusion="完成")
        self.store.change_in(self.db, "review", review, now=NOW)
        research.handle(self.db, "topic", dict(draft, **topic, check_date="2030-05-03"), NOW)
        self.assertEqual(self.call("due")["items"], [])
        self.assertFalse(watch.pending(self.db, NOW)["items"])
        self.assertEqual(watch.check(self.db, NOW + DAY)["queued"], 1)
        self.assertEqual(len(watch.pending(self.db, NOW + DAY)["items"]), 1)

    def test_trial_exact_time_and_completed_assessment(self):
        study.setup(self.db)
        rule = research.handle(self.db, "propose", dict(title="示例试用", statement="到期核对"), NOW - DAY)
        plan = dict(rule_id=rule["id"], version=rule["version"], horizon_days=1, benchmark="持有", criterion="按期复查")
        trial = study.handle(self.db, "trial", plan, NOW - DAY)["id"]
        sample, entry = "2" * 32, "3" * 32
        due = NOW + TICK
        self.db.execute("""INSERT INTO study_samples(id,trial_id,entry_id,start_at,due_at,body)
                           VALUES (?,?,?,?,?,'{}')""", (sample, trial, entry, (due - DAY).isoformat(), due.isoformat()))
        self.call("notify", enabled=True)
        self.assertEqual(watch.check(self.db, NOW), EMPTY)
        self.assertEqual(watch.check(self.db, NOW + TICK)["queued"], 1)
        item, = self.call("due", NOW + TICK)["items"]
        self.assertEqual((item["id"], item["trial_id"], item["entry_id"]), (sample, trial, entry))
        self.db.execute("UPDATE study_samples SET assessment='{}'")
        self.assertFalse(watch.pending(self.db, NOW + TICK)["items"])
        self.assertFalse(self.call("due", NOW + DAY)["items"])

    def test_delivery_batch_counts_only_live_messages_and_preserves_order(self):
        self.call("notify", enabled=True)
        for number in range(102):
            self.add(value=str(number + 1))
        self.ingest(price="102")
        self.assertEqual(watch.check(self.db, NOW)["queued"], 102)
        messages = self.call("inbox")["items"][::-1]
        self.call("cancel", id=messages[0]["subject_id"])
        batch = watch.pending(self.db, NOW)["items"]
        self.assertEqual([i["id"] for i in batch], [i["id"] for i in messages[1:101]])
        watch.delivered(self.db, batch[0]["id"], NOW)
        self.assertEqual(watch.pending(self.db, NOW)["items"][-1]["id"], messages[-1]["id"])

    def test_invalid_inputs_foreign_key_and_caller_rollback(self):
        etf = portfolio.handle(self.db, "asset", dict(ASSET, kind="etf"), NOW)
        for data in ({"asset_id": "0" * 32}, {"asset_id": etf["id"], "field": "revenue"}, {"field": []},
                     {"value": 1.2}, {"value": "-1"}, {"value": "0"}, {"value": "1e3"}, {"value": "1.00001"},
                     {"op": "gt"}, {"extra": "x"}, {"expires_at": NOW.isoformat()}, {"expires_at": "2031-01-01"},
                     {"max_age_hours": True}, {"max_age_hours": 0}, {"max_age_hours": 169}):
            with self.subTest(data=data), self.assertRaises(Invalid):
                self.add(**data)
        for action, data in (("notify", {"enabled": 1}), ("cancel", {"id": "0" * 32}), ("ack", {"id": []}),
                             ("list", {"extra": 1}), ("due", []), ("add", {}), ("delivered", {})):
            with self.subTest(action=action), self.assertRaises(Invalid):
                watch.handle(self.db, action, data, NOW)
        self.db.commit()
        self.db.execute("BEGIN IMMEDIATE")
        self.add()
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("DELETE FROM portfolio_assets WHERE id=?", (self.asset,))
        self.call("notify", enabled=True)
        self.ingest(price="3")
        watch.check(self.db, NOW)
        watch.setup(self.db)
        self.assertTrue(self.db.in_transaction)
        self.db.rollback()
        self.assertEqual(self.call("list"), {"enabled": False, "rules": []})
        self.assertFalse(self.call("inbox")["items"])

    def test_two_writers_and_reopen_only_enqueue_once(self):
        self.call("notify", enabled=True)
        self.add()
        self.ingest(price="1.20")
        self.db.commit()
        gate = Barrier(2)

        def run():
            with closing(self.store.connect()) as db, db:
                gate.wait(timeout=5)
                db.execute("BEGIN IMMEDIATE")
                return watch.check(db, NOW)["queued"]

        with ThreadPoolExecutor(max_workers=2) as pool:
            jobs = [pool.submit(run) for _ in range(2)]
            self.assertEqual(sorted(job.result() for job in jobs), [0, 1])
        with closing(Journal(self.store.directory).connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            watch.setup(db)
            self.assertEqual(watch.check(db, NOW), EMPTY)
            self.assertEqual(len(watch.pending(db, NOW)["items"]), 1)
