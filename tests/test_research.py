"""用虚构资料验证研究簿，独立于手记服务和个人数据目录。"""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest

from journal import research
from journal.store import Invalid


TOPIC = {
    "title": "虚构海风项目交付", "judgment": "  下季度交付。\n等验收。  ",
    "evidence": "样例周报称主体完工", "counter": "配套电缆还在路上",
    "invalidation": "月底前未通电", "check_date": "2028-02-29",
}
RULE = {
    "title": "等待交付日期", "statement": "没有明确日期时，先不调整。",
    "reason": "样例复盘", "counter": "合同已经取消", "test": "下次核对交付与验收日期",
}


class ResearchTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.execute("BEGIN IMMEDIATE")
        research.setup(self.db)

    def call(self, action, **data):
        return research.handle(self.db, action, data)

    def enable(self, proposal):
        return self.call("activate", **proposal, confirm="启用")

    def test_topic_revision_keeps_original_time_evidence_and_ref(self):
        first = self.call("topic", **TOPIC)
        ref = {"kind": "topic", **first}
        snapshot, = research.bind(self.db, [ref])
        self.assertEqual({k: snapshot[k] for k in TOPIC}, TOPIC)
        self.assertEqual(snapshot["version"], 1)
        self.assertEqual(datetime.fromisoformat(snapshot["recorded_at"]).tzinfo, timezone.utc)
        for field in ("judgment", "evidence", "counter", "invalidation", "check_date"):
            self.assertIn(TOPIC[field], snapshot["summary"])

        second = self.call("topic", **first, title="项目延期", judgment="不再预计下季度交付。")
        current, = self.call("state")["topics"]
        self.assertEqual(second, {"id": first["id"], "version": 2})
        self.assertEqual(current["check_date"], "")
        self.assertEqual(self.call("history", **second)["versions"], [snapshot, current])
        with self.assertRaises(Invalid):
            research.bind(self.db, [ref])
        with self.assertRaises(Invalid):
            self.call("topic", **first, **TOPIC)

    def test_proposal_is_never_selectable_and_activation_takes_exact_content(self):
        first = self.call("propose", **RULE)
        self.assertEqual(self.call("state"), {"topics": [], "rules": []})
        self.assertIsNone(self.call("list")["rules"][0]["active"])
        with self.assertRaises(Invalid):
            research.bind(self.db, [{"kind": "rule", **first}])
        for data in ({}, {"confirm": True}, {"confirm": "停用"}, {"confirm": "启用", "statement": "改写"}):
            with self.subTest(data=data), self.assertRaises(Invalid):
                self.call("activate", **first, **data)
        with self.assertRaises(Invalid):
            self.call("disable", **first, confirm="停用")

        active = self.enable(first)
        old, = self.call("state")["rules"]
        self.assertEqual(old["from_version"], first["version"])
        self.assertEqual({k: old[k] for k in RULE}, RULE)
        with self.assertRaises(Invalid):
            self.enable(active)

        proposal = self.call("propose", **active, title="等签收", statement="等实物签收。")
        listing, = self.call("list")["rules"]
        self.assertEqual(listing["latest"]["title"], "等签收")
        self.assertEqual(listing["active"], old)
        self.assertEqual(self.call("state")["rules"], [old])
        old_ref = {"kind": "rule", **active}
        self.assertEqual(research.bind(self.db, [old_ref]), [old])
        with self.assertRaises(Invalid):
            research.bind(self.db, [{"kind": "rule", **proposal}])
        with self.assertRaises(Invalid):
            self.call("disable", **active, confirm="停用")

        new = self.enable(proposal)
        self.assertEqual(new["version"], 4)
        self.assertEqual(self.call("state")["rules"][0]["statement"], "等实物签收。")
        with self.assertRaises(Invalid):
            research.bind(self.db, [old_ref])
        self.assertEqual(self.call("history", **new)["versions"][1], old)

    def test_draft_does_not_reorder_existing_options_or_change_another_rule(self):
        first = self.enable(self.call("propose", **RULE))
        second = self.enable(self.call("propose", title="另一条", statement="月底核对。"))
        before = self.call("state")
        self.assertEqual([v["id"] for v in before["rules"]], [second["id"], first["id"]])
        self.call("propose", **first, title="待确认", statement="再看一次。")
        self.assertEqual(self.call("state"), before)

    def test_disabling_retains_unsent_proposal_and_reuse_requires_fresh_confirmation(self):
        first = self.call("propose", **RULE)
        active = self.enable(first)
        proposal = self.call("propose", **active, title="新提案", statement="等到次月再看。")
        with self.assertRaises(Invalid):
            self.call("disable", **proposal)
        stopped = self.call("disable", **proposal, confirm="停用")
        self.assertEqual(self.call("state")["rules"], [])
        self.assertIsNone(self.call("list")["rules"][0]["active"])
        with self.assertRaises(Invalid):
            research.bind(self.db, [{"kind": "rule", **active}])
        with self.assertRaises(Invalid):
            self.enable(proposal)
        with self.assertRaises(Invalid):
            self.enable(stopped)

        restored = self.call("propose", **stopped, **RULE)
        self.assertEqual(self.call("state")["rules"], [])
        new = self.enable(restored)
        versions = self.call("history", **new)["versions"]
        self.assertEqual([v["version"] for v in versions], list(range(1, 7)))
        self.assertEqual(versions[2]["title"], "新提案")
        self.assertEqual(versions[3]["from_version"], active["version"])
        self.assertEqual(versions[5]["from_version"], restored["version"])

    def test_bind_checks_identity_order_and_limit_and_rejects_client_text(self):
        topic = {"kind": "topic", **self.call("topic", **TOPIC)}
        rule = {"kind": "rule", **self.enable(self.call("propose", **RULE))}
        self.assertEqual(research.bind(self.db, []), [])
        self.assertEqual([v["kind"] for v in research.bind(self.db, [rule, topic])], ["rule", "topic"])
        for refs in (None, "", {}, [1], [topic, topic], [{**topic, "id": []}], [{**rule, "kind": "topic"}],
                     [{**topic, "version": True}], [{**topic, "version": 1.0}], [{**rule, "version": -1}],
                     [{**topic, "id": "0" * 32}], [{**topic, "summary": "伪造"}], [{"id": rule["id"]}]):
            with self.subTest(refs=refs), self.assertRaises(Invalid):
                research.bind(self.db, refs)
        refs = [{"kind": "topic", **self.call("topic", **TOPIC)} for _ in range(11)]
        self.assertEqual(len(research.bind(self.db, refs[:10])), 10)
        with self.assertRaises(Invalid):
            research.bind(self.db, refs)

    def test_invalid_fields_do_not_write_or_echo_private_text(self):
        for change in (
            {"title": "\n "}, {"title": "一\n二"}, {"title": "字" * 81}, {"judgment": "\t"},
            {"counter": 1}, {"evidence": "字" * 4001}, {"invalidation": "\x00"}, {"judgment": "\ud800"},
            {"check_date": "2027-02-29"}, {"check_date": "20240229"}, {"check_date": "2024-01-01T00:00"},
            {"version": 1}, {"id": "不完整"}, {"recorded_at": "2020-02-01"}, {"usable": 1}, {"confirm": "启用"},
        ):
            with self.subTest(change=change), self.assertRaises(Invalid) as raised:
                self.call("topic", **{**TOPIC, **change})
            self.assertNotIn(TOPIC["title"], str(raised.exception))
        for action, data in (("state", {"extra": 1}), ("propose", {"title": "无内容"}),
                             ("list", []), ("delete", {}), ("propose", {**RULE, "version": False})):
            with self.subTest(action=action), self.assertRaises(Invalid):
                research.handle(self.db, action, data)
        self.assertEqual(research.dump(self.db), {"topics": [], "rules": []})

    def test_cross_kind_updates_and_superseded_confirmations_never_write(self):
        topic = self.call("topic", **TOPIC)
        draft = self.call("propose", **RULE)
        newer = self.call("propose", **draft, **RULE)
        before = research.dump(self.db)
        for action, data in (("propose", {**topic, **RULE}), ("activate", {**topic, "confirm": "启用"}),
                             ("topic", {**newer, **TOPIC}), ("activate", {**draft, "confirm": "启用"}),
                             ("history", draft), ("history", {**newer, "extra": True})):
            with self.subTest(action=action), self.assertRaises(Invalid):
                research.handle(self.db, action, data)
        self.assertEqual(research.dump(self.db), before)

    def test_owner_controls_rollback_and_json_export_includes_every_version(self):
        research.setup(self.db)
        self.assertTrue(self.db.in_transaction)
        self.db.commit()
        self.db.execute("BEGIN IMMEDIATE")
        topic = self.call("topic", **TOPIC)
        draft = self.call("propose", **RULE)
        active = self.enable(draft)
        disabled = self.call("disable", **active, confirm="停用")
        archive = json.loads(json.dumps(research.dump(self.db), ensure_ascii=False))
        self.assertEqual(archive["topics"], [self.call("history", **topic)])
        self.assertEqual(archive["rules"], [self.call("history", **disabled)])
        self.assertIsNone(self.db.row_factory)
        self.assertTrue(self.db.in_transaction)
        self.db.rollback()
        self.assertEqual(research.dump(self.db), {"topics": [], "rules": []})

    def test_two_writers_cannot_confirm_and_revise_the_same_proposal(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "fiction.sqlite3"
            with closing(sqlite3.connect(path)) as db, db:
                db.execute("BEGIN IMMEDIATE")
                research.setup(db)
                first = research.handle(db, "propose", RULE)
            gate = Barrier(2)

            def write(action, data):
                with closing(sqlite3.connect(path)) as db, db:
                    gate.wait(timeout=5)
                    db.execute("BEGIN IMMEDIATE")
                    try:
                        research.handle(db, action, {**first, **data})
                    except Invalid:
                        return "stale"
                    return action

            with ThreadPoolExecutor(max_workers=2) as workers:
                enable = workers.submit(write, "activate", {"confirm": "启用"})
                revise = workers.submit(write, "propose", {"title": "下一版", "statement": "等两周。"})
                outcomes = [enable.result(), revise.result()]
            self.assertEqual(outcomes.count("stale"), 1)
            with closing(sqlite3.connect(path)) as db:
                versions = research.dump(db)["rules"][0]["versions"]
                self.assertEqual(len(versions), 2)
                self.assertIn(versions[-1]["action"], outcomes)
                active = research.handle(db, "state", {})["rules"]
                self.assertEqual(active, [versions[-1]] if "activate" in outcomes else [])


if __name__ == "__main__":
    unittest.main()
