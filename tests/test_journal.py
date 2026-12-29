"""只使用临时目录、随机本机端口和虚构记录。"""

from contextlib import closing
from datetime import datetime
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import patch

from journal.__main__ import make_server
from journal.practice import seed
from journal.store import Invalid, Journal


CHOICE = {"assets": ["示例/股票/风屿"], "stage": "thought", "words": "  考虑减持。\n尚未决定。  "}
REVIEW = {"awareness": "unknown", "rethink": "仍会等待", "conclusion": "依据还需核实"}


class TemporaryStore(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name) / "journal"


class UpgradeTests(TemporaryStore):
    def test_old_event_bodies_remain_unchanged_after_upgrade_and_restart(self):
        self.folder.mkdir(mode=0o700)
        path = self.folder / "journal.sqlite3"
        path.touch(mode=0o600)
        when = "2024-03-01T08:50:00+00:00"
        original = dict(CHOICE, kind="choice", recorded_at=when, occurred_at=when, topics=[], next_check="",
                        check_date="", alternatives="各减一半", materials="", suggestion="")
        review = dict(REVIEW, kind="review", recorded_at=when, next_check="", check_date="", execution="")
        raw = [json.dumps(event, ensure_ascii=False) for event in (original, review)]
        key = "0" * 32
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("CREATE TABLE events (seq INTEGER PRIMARY KEY, entry TEXT NOT NULL, body TEXT NOT NULL)")
            db.execute("CREATE INDEX timeline ON events(entry)")
            db.executemany("INSERT INTO events(entry,body) VALUES (?,?)", [(key, body) for body in raw])
        store = Journal(self.folder)
        self.assertEqual(store.entries(), [{"id": key, "events": [original, review]}])
        store.module("research", "topic", {"title": "交付", "judgment": "资料待补"})
        store.change("correction", dict(id=key, version=2, stage="hold", assets=["新标签"], note="补充"))
        reopened = Journal(self.folder)
        with closing(reopened.connect()) as db:
            self.assertEqual([r[0] for r in db.execute("SELECT body FROM events ORDER BY seq LIMIT 2")], raw)
        saved = json.loads(Path(reopened.export()["file"]).read_text(encoding="utf-8"))
        self.assertEqual(saved["entries"][0]["events"][:2], [original, review])
        self.assertEqual(len(saved["research"]["topics"]), 1)


class JournalTests(TemporaryStore):
    def setUp(self):
        super().setUp()
        self.store = Journal(self.folder)

    def test_stages_are_explicit_and_never_infer_execution(self):
        for stage in ("thought", "hold", "intent", "order"):
            self.store.change("choice", {**CHOICE, "stage": stage})
        events = [entry["events"][0] for entry in Journal(self.folder).entries()]
        self.assertEqual([record["stage"] for record in events], ["order", "intent", "hold", "thought"])
        for record in events:
            self.assertEqual(record["words"], CHOICE["words"])
            self.assertEqual(record["occurred_at"], record["recorded_at"])
            self.assertEqual(record["topics"], [])
            self.assertNotIn("execution", record)

    def test_multi_asset_decision_keeps_original_and_appends_reviews(self):
        assets = [*CHOICE["assets"], "示例/ETF/SEA"]
        key = self.store.change("choice", {
            **CHOICE, "stage": "hold", "assets": [*assets, " 示例/ｅｔｆ/sea "],
            "words": "等交付日确定。", "materials": "公告未列日期", "suggestion": "核对合同条款",
            "alternatives": "各减一半", "occurred_at": "2024-03-01T10:00:00+08:00",
        })
        initial = self.store.entries()[0]["events"][0]
        self.assertEqual(initial["occurred_at"], "2024-03-01T02:00:00+00:00")
        self.assertLess(datetime.fromisoformat(initial["occurred_at"]), datetime.fromisoformat(initial["recorded_at"]))
        self.assertEqual(initial["assets"], assets)
        self.store.change("correction", {
            **key, "version": 1, "assets": assets, "topics": ["交付", "海风"], "note": "补充主题",
            "stage": "hold", "next_check": "核对条款",
        })
        self.store.change("review", {
            **key, "version": 2, **REVIEW, "next_check": "交付推迟时再看", "check_date": "2027-01-31",
        })
        self.store.change("review", {**key, "version": 3, **REVIEW, "awareness": "known"})
        entry, = Journal(self.folder).entries()
        original, correction, first, second = entry["events"]
        self.assertEqual(original, initial)
        self.assertEqual((original["words"], original["materials"], original["suggestion"]),
                         ("等交付日确定。", "公告未列日期", "核对合同条款"))
        self.assertEqual(correction["topics"], ["交付", "海风"])
        self.assertEqual(first["execution"], "")
        self.assertEqual(first["check_date"], "2027-01-31")
        self.assertEqual(second["awareness"], "known")
        self.assertEqual(second["next_check"], "")

    def test_invalid_input_does_not_leave_partial_records(self):
        for change in (
            {"stage": "filled"}, {"words": "  \n"}, {"words": "字" * 4001}, {"assets": []},
            {"assets": [" "]}, {"assets": "风屿"}, {"topics": [1]}, {"check_date": "2025-02-29"},
            {"occurred_at": "2099-01-01T00:00:00Z"}, {"occurred_at": "2020-01-01"},
            {"recorded_at": "2023-08-01T00:00:00Z"}, {"execution": "成交"},
        ):
            with self.subTest(change=change), self.assertRaises(Invalid):
                self.store.change("choice", {**CHOICE, **change})
        self.assertEqual(self.store.entries(), [])

    def test_stale_or_unconfirmed_deletion_cannot_erase_new_review(self):
        key = self.store.change("choice", CHOICE)
        other = self.store.change("choice", CHOICE)
        self.store.change("review", {**key, "version": 1, **REVIEW})
        for action, data in [
            ("review", {**REVIEW, "version": 1}),
            ("review", {**REVIEW, "version": 2, "awareness": ""}),
            ("delete", {"version": 2}),
            ("delete", {"version": 1, "confirm": "删除"}),
        ]:
            with self.assertRaises(Invalid):
                self.store.change(action, {**key, **data})
        before = self.store.entries()
        self.assertEqual(len(before[1]["events"]), 2)
        exported = self.store.export()
        self.store.change("delete", {**key, "version": 2, "confirm": "删除"})
        remaining, = self.store.entries()
        self.assertEqual(remaining["id"], other["id"])
        self.assertEqual(exported["count"], 2)
        saved = json.loads(Path(exported["file"]).read_text(encoding="utf-8"))
        self.assertEqual(saved["entries"], before)
        self.assertEqual(saved["format"], "investment-research/2")
        self.assertEqual(saved["portfolio"]["accounts"], [])
        self.assertEqual(saved["research"]["topics"], [])

    def test_distinct_identity_and_original_occurrence_for_corrections(self):
        data = dict(market="SH", kind="stock", code="000021", name="风屿", currency="CNY")
        old = self.store.module("portfolio", "asset", dict(data, valid_from="2021-01-01", valid_to="2023-12-31"))
        new = self.store.module("portfolio", "asset", dict(data, valid_from="2024-01-01"))
        then = dict(stage="hold", words="当时决定等待", occurred_at="2023-12-31T15:59:00Z", asset_ids=[old["id"]])
        key = self.store.change("choice", then)
        with self.assertRaises(Invalid):
            self.store.change("choice", {**then, "occurred_at": "2023-12-31T16:00:00Z"})
        with self.assertRaises(Invalid):
            self.store.change("correction", dict(key, version=1, stage="hold", note="跨期", asset_ids=[new["id"]]))
        self.store.change("correction", dict(key, version=1, stage="hold", note="补标签", assets=["手填"],
                                             asset_ids=[old["id"]]))
        events = self.store.entries()[0]["events"]
        self.assertEqual(len(events), 2)
        self.assertEqual(events[0]["assets"], [])
        self.assertEqual(events[1]["instruments"], events[0]["instruments"])
        self.assertEqual(events[0]["instruments"][0]["id"], old["id"])
        self.assertEqual(events[1]["assets"], ["手填"])

    def test_notes_pin_research_and_rule_versions_before_new_information(self):
        post = lambda action, data: self.store.module("research", action, data)
        topic = post("topic", {"title": "交付", "judgment": "待确认", "evidence": "只有订单"})
        rule = post("propose", {"title": "检查交付", "statement": "不按签单当作交付"})
        with self.assertRaises(Invalid):
            self.store.change("choice", dict(CHOICE, refs=[dict(rule, kind="rule")]))
        active = post("activate", dict(rule, confirm="启用"))
        refs = [dict(topic, kind="topic"), dict(active, kind="rule")]
        for extra in [{"refs": refs, "occurred_at": "2020-01-01T09:30:00Z"}, {"research": refs},
                      {"instruments": [{}]}, {"asset_ids": [None]}, {"refs": [*refs, refs[0]]}]:
            with self.assertRaises(Invalid):
                self.store.change("choice", {**CHOICE, **extra})
        key = self.store.change("choice", dict(CHOICE, refs=refs))
        post("topic", dict(topic, title="交付", judgment="已交付"))
        post("disable", dict(active, confirm="停用"))
        with self.assertRaises(Invalid):
            self.store.change("choice", dict(CHOICE, refs=refs))
        self.store.change("review", dict(REVIEW, **key, version=1))
        entry, = Journal(self.folder).entries()
        saved = entry["events"][0]["research"]
        self.assertEqual([s["version"] for s in saved], [1, 2])
        self.assertEqual(saved[0]["judgment"], "待确认")
        self.assertNotIn("已交付", str(entry))
        self.assertEqual(saved[1]["action"], "activate")

    def test_reject_source_directory(self):
        source = self.folder.parent / "source"
        with patch("journal.store.ROOT", source), self.assertRaises(Invalid):
            Journal(source / "journal")
        self.assertFalse(source.exists())

    def test_isolated_practice_preserves_earlier_version_and_rejects_nonempty_store(self):
        lesson = seed(self.store)
        account, = self.store.module('portfolio', 'state', {})['accounts']
        self.assertEqual(account['id'], lesson['account'])
        self.assertEqual(len(lesson['presets']), 2)
        original = self.store.entries()[0]['events'][0]
        self.assertEqual(original['research'][0]['version'], 1)
        active = self.store.module('research', 'state', {})
        self.assertEqual(active['topics'][0]['version'], 2)
        self.assertEqual(len(active['rules']), 1)
        with self.assertRaises(Invalid):
            seed(self.store)
        self.assertEqual(len(self.store.entries()), 1)

    @unittest.skipUnless(os.name == "posix", "POSIX 文件权限")
    def test_private_permissions_and_no_overwriting_links(self):
        paths = [Path(self.store.export()["file"]) for _ in range(2)]
        self.assertNotEqual(*paths)
        self.assertEqual(self.folder.stat().st_mode & 0o777, 0o700)
        for path in [self.store.path, *paths]:
            self.assertEqual(path.parent, self.folder)
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        alias = self.folder.parent / "alias"
        alias.mkdir(mode=0o700)
        (alias / "journal.sqlite3").symlink_to(self.store.path)
        with self.assertRaises(Invalid):
            Journal(alias)
        self.folder.chmod(0o755)
        with self.assertRaises(Invalid):
            Journal(self.folder)


class LocalHTTPTests(TemporaryStore):
    def setUp(self):
        super().setUp()
        self.server = make_server(self.folder, 0)
        worker = Thread(target=self.server.serve_forever, args=(0.02,), daemon=True)
        worker.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(worker.join)
        self.addCleanup(self.server.shutdown)

    def request(self, path, data=None, **extra):
        headers = {}
        body = None
        if data is not None:
            headers.update({"Origin": self.server.origin, "X-Journal-Key": self.server.key,
                            "Content-Type": "application/json"})
            body = json.dumps(data).encode("utf-8")
        client = HTTPConnection(*self.server.server_address, timeout=3)
        try:
            client.request("GET" if data is None else "POST", path, body, {**headers, **extra})
            response = client.getresponse()
            self.assertEqual(response.headers["Cache-Control"], "no-store")
            self.assertIsNone(response.headers.get("Access-Control-Allow-Origin"))
            return response.status, response.read()
        finally:
            client.close()

    def test_only_local_page_and_static_files_are_public(self):
        self.assertEqual(self.server.server_address[0], "127.0.0.1")
        for path in ("/", "/app.js", "/style.css", "/scenario.js", "/portfolio.js", "/research.js",
                     "/research.css", "/portfolio.css", "/scenario.css", "/motion.js", "/coast.js", "/motion.css"):
            code, page = self.request(path)
            self.assertEqual(code, 200)
            self.assertNotIn(self.server.key.encode(), page)
        for path in ("/journal.sqlite3", "/store.py", "/api/entries"):
            self.assertEqual(self.request(path)[0], 404)
        for wrong in ({"Host": "other.invalid"}, {"Origin": "null"}, {"X-Journal-Key": ""}):
            self.assertEqual(self.request("/api/choice", CHOICE, **wrong)[0], 403)
        self.assertEqual(self.request("/api/choice", CHOICE, **{"Content-Type": "text/plain"})[0], 400)
        self.assertEqual(self.request("/api/choice", [CHOICE])[0], 400)
        self.assertEqual(self.server.store.entries(), [])

    def test_page_api_round_trip(self):
        code, result = self.request("/api/choice", CHOICE)
        self.assertEqual(code, 200)
        key = json.loads(result)
        self.assertEqual(self.request("/api/review", {**key, **REVIEW, "version": 1})[0], 200)
        record, = json.loads(self.request("/api/entries", {})[1])["entries"]
        self.assertEqual([item["kind"] for item in record["events"]], ["choice", "review"])
        archive = json.loads(self.request("/api/export", {})[1])
        self.assertTrue(Path(archive["file"]).match("investment-journal-*.json"))
        self.assertEqual(self.request("/api/delete", {**key, "version": 2, "confirm": "删除"})[0], 200)
        self.assertEqual(self.server.store.entries(), [])

    def test_practice_uses_the_account_calculator_and_cannot_export(self):
        lesson = self.server.practice = seed(self.server.store)
        self.assertEqual(json.loads(self.request("/api/entries", {})[1])["practice"], lesson)
        payload = dict(account_id=lesson["account"], version=1, quote_at=lesson["at"], percent="10", fees="3",
                       rows=[dict(asset_id=key, **fields) for key, fields in lesson["presets"].items()])
        status, response = self.request("/api/portfolio/compare", payload)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(response)["cents"]["down"]["difference"], "29700")
        self.assertEqual(self.request("/api/export", {})[0], 400)
        self.assertFalse(list(self.folder.glob("*.json")))

    def test_modules_share_one_export_but_never_export_pending_previews(self):
        def call(path, **data):
            code, result = self.request("/api/" + path, data)
            self.assertEqual(code, 200, result)
            return json.loads(result)

        acct = call("portfolio/account", name="风电练习", kind="paper", currency="CNY")
        topic = call("research/topic", title="交付", judgment="检查时间")
        call("choice", **CHOICE, refs=[dict(topic, kind="topic")])
        change = dict(account_id=acct["id"], version=0, as_of="2025-01-01T02:00:00Z", source="练习", cash="23.12")
        preview = call("portfolio/preview", **change)
        initial = Path(call("export")["file"]).read_text(encoding="utf-8")
        self.assertNotIn(preview["token"], initial)
        self.assertEqual(json.loads(initial)["portfolio"]["history"], [])
        call("portfolio/confirm", **change, token=preview["token"], confirm="确认")
        archive = json.loads(Path(call("export")["file"]).read_text(encoding="utf-8"))
        self.assertEqual(archive["portfolio"]["accounts"][0]["cash"], "23.12")
        self.assertEqual(archive["research"]["topics"][0]["versions"], archive["entries"][0]["events"][0]["research"])
