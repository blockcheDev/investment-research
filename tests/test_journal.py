"""只使用临时目录、随机本机端口和虚构记录。"""

from datetime import datetime
from http.client import HTTPConnection
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import patch

from journal.__main__ import make_server
from journal.store import Invalid, Journal


CHOICE = {"assets": ["示例/股票/风屿"], "stage": "thought", "words": "  考虑减持。\n尚未决定。  "}
REVIEW = {"awareness": "unknown", "rethink": "仍会等待", "conclusion": "依据还需核实"}


class TemporaryStore(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name) / "journal"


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
        self.assertEqual(saved["format"], "investment-research/1")

    def test_reject_source_directory(self):
        source = self.folder.parent / "source"
        with patch("journal.store.ROOT", source), self.assertRaises(Invalid):
            Journal(source / "journal")
        self.assertFalse(source.exists())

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
        for path in ("/", "/app.js", "/style.css"):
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
