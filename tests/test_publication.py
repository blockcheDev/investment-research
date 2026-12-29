"""合成账户、公开委托与静态导出。无需行情、个人配置或联网。"""

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from backend import execution, market, publication
from backend.service import Service
from frontend.export import ASSETS, export, validate
from journal import portfolio
from journal.store import Invalid


NOW = datetime(2025, 2, 14, 16, 5, tzinfo=timezone.utc)
DAY = "2025-02-15"
HELD = "2025-02-13T15:10:00+08:00"
QUOTED = "2025-02-14T15:00:00+08:00"
NOTE = dict(kind="research", date="2025-02-11", title="交付跟踪", summary="等待下一份验收公告。")
RULE = dict(kind="strategy", date="2025-02-13", title="调整观察周期", summary="延长至 3 个季度。")
REVIEW = dict(kind="review", date="2025-02-13", title="复查证据", summary="项目已开工，等待验收。")


class Publication(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.execute("BEGIN IMMEDIATE")
        self.db.execute("CREATE TABLE events (seq INTEGER PRIMARY KEY, entry TEXT, body TEXT)")
        for module in (portfolio, execution, market, publication):
            module.setup(self.db)

    def ledger(self, action, **data):
        return portfolio.handle(self.db, action, data, NOW)

    def publish(self, **data):
        return publication.handle(self.db, "publish", data, NOW)

    def reconcile(self, account, version, **new):
        body = dict(account_id=account, version=version, source="个人核对凭据", as_of=HELD, **new)
        check = self.ledger("preview", **body)
        self.ledger("confirm", **body, token=check["token"], confirm="确认")
        return {"account_id": account, "version": version + 1}

    def quotes(self, keys, prices, stamp=QUOTED):
        rows = [dict(kind="quote", asset_id=key, source="内部报价", price=price,
                     as_of=stamp, available_at=stamp) for key, price in zip(keys, prices)]
        market.handle(self.db, "ingest", {"rows": rows}, NOW)

    def account(self, *, scale=1, cash="1000.00", full=True):
        account = self.ledger("account", name=f"内部账户{scale}", kind="real", currency="CNY")["id"]
        keys = [self.ledger("asset", name="内部资产", market="SH", currency="CNY", kind=kind,
                            valid_from="2025-01-01", code=f"TEST{scale}-{i}")["id"]
                for i, kind in enumerate(("stock", "stock", "etf"))]
        positions = [dict(asset_id=key, quantity=100 * scale) for key in keys]
        entry = self.reconcile(account, 0, positions=positions, **({} if cash is None else {"cash": cash}))
        self.quotes(keys, ["6.01", "3.99", "10"] if full else ["6.01", "3.99"])
        return entry, keys

    def test_default_off_and_rollback_preserve_prior_view(self):
        initial = publication.handle(self.db, "state", {}, NOW)
        self.assertEqual(initial, {"version": 0, "snapshot": {"mode": "off"}, "warnings": []})
        self.assertEqual(publication.snapshot(self.db), {"mode": "off"})
        self.db.execute("SAVEPOINT draft")
        draft = self.publish(version=0, mode="notes", notes=[NOTE])
        self.assertTrue(self.db.in_transaction)
        self.db.execute("ROLLBACK TO draft")
        self.db.execute("RELEASE draft")
        self.assertEqual(publication.snapshot(self.db), {"mode": "off"})
        result = self.publish(version=0, mode="notes", notes=[NOTE])
        self.assertEqual(result, draft)
        self.assertEqual(result["snapshot"], {"published_on": DAY, "mode": "notes", "notes": [NOTE]})
        result["snapshot"]["notes"][0]["summary"] = "返回值不会改写记录"
        self.db.execute("PRAGMA query_only=ON")
        self.assertEqual(publication.snapshot(self.db), draft["snapshot"])

    def test_percent_only_aggregate_rounding_and_scale_invariance(self):
        first, keys = self.account()
        second, _ = self.account(scale=73, cash="73000.00")
        before = self.publish(version=0, mode="ratio", portfolio=first)["snapshot"]
        # 两只股票加起来与基金、现金各占三分之一。整百分比合计仍为 100。
        self.assertEqual(before, {"mode": "ratio", "published_on": DAY, "portfolio": {
            "weights": {"stock": 34, "etf": 33, "cash": 33}, "positions_on": "2025-02-13",
            "quoted_on": "2025-02-14", "conditional": True}})
        self.assertEqual(before, self.publish(version=1, mode="ratio", portfolio=second)["snapshot"])
        stored, = self.db.execute("SELECT body FROM publication_snapshot").fetchone()
        for secret in (*keys, first["account_id"], second["account_id"], "73000", "6.01", "内部", "凭据",
                       "TEST", "asset_id", "account_id", "version", "source", "quantity", "price", "available"):
            self.assertNotIn(secret, stored)

    def test_missing_inputs_never_become_zero(self):
        absent, _ = self.account(cash=None)
        unpriced, keys = self.account(scale=2, full=False)
        zero = self.ledger("account", name="零净值", kind="paper", currency="CNY")["id"]
        empty = self.reconcile(zero, 0, cash="0")
        for row in (absent, unpriced, empty, dict(unpriced, version=0), dict(unpriced, version=True),
                    dict(unpriced, weights={}), {"account_id": keys[0], "version": 1}, None):
            with self.subTest(row=row), self.assertRaises(Invalid):
                self.publish(version=0, mode="ratio", portfolio=row)
        self.assertEqual(publication.snapshot(self.db), {"mode": "off"})

    def test_cash_only_has_no_fabricated_quote(self):
        account = self.ledger("account", name="现金练习", kind="paper", currency="CNY")["id"]
        source = self.reconcile(account, 0, cash="123.45")
        view = self.publish(version=0, mode="ratio", portfolio=source)["snapshot"]["portfolio"]
        self.assertIsNone(view["quoted_on"])
        self.assertEqual(view["weights"], {"stock": 0, "etf": 0, "cash": 100})

    def test_frozen_both_mode_never_joins_working_tables_again(self):
        source, keys = self.account()
        result = self.publish(version=0, mode="both", portfolio=source, notes=[NOTE, RULE, REVIEW])
        self.assertEqual(result["snapshot"]["notes"], [RULE, REVIEW, NOTE])
        self.assertTrue(any("数字" in line for line in result["warnings"]))
        self.quotes(keys, ["18"], "2025-02-14T15:10:00+08:00")
        self.reconcile(source["account_id"], 1, cash="9822")
        with self.assertRaises(Invalid):
            self.publish(version=1, mode="ratio", portfolio=source)
        reads = set()

        def audit(operation, table, column, database, trigger):
            if operation == sqlite3.SQLITE_READ:
                reads.add(table)
            return sqlite3.SQLITE_OK

        # 每个测试有独立连接。保留审计直到关闭，Python 3.10 不支持用 None 解除回调。
        self.db.set_authorizer(audit)
        self.assertEqual(publication.snapshot(self.db), result["snapshot"])
        self.assertEqual(reads, {"publication_snapshot"})
        new = self.publish(version=1, mode="notes", notes=[REVIEW])
        self.assertEqual(publication.snapshot(self.db), new["snapshot"])
        self.assertNotIn("portfolio", new["snapshot"])
        self.assertEqual(new["snapshot"]["notes"], [REVIEW])
        with self.assertRaises(Invalid):
            publication.handle(self.db, "withdraw", {"version": 1}, NOW)
        withdrawn = publication.handle(self.db, "withdraw", {"version": 2}, NOW)
        self.assertEqual(withdrawn["version"], 3)
        self.assertEqual(publication.snapshot(self.db), {"mode": "off"})
        self.assertEqual(self.db.execute("SELECT count(*) FROM publication_snapshot").fetchone(), (1,))
        with self.assertRaises(Invalid):
            self.publish(version=0, mode="notes", notes=[RULE])
        self.assertEqual(reads, {"publication_snapshot"})

    def test_invalid_extra_fields_and_private_markers(self):
        bad = [{"mode": "notes", "notes": []}, {"mode": [], "notes": [NOTE]},
               {"mode": "off"}, {"mode": "ratio", "notes": [NOTE]}, {"mode": "both", "notes": [NOTE]},
               {"mode": "notes", "notes": [NOTE], "portfolio": {}}, {"mode": "notes", "notes": [NOTE] * 25}]
        for replacement in ({"id": "private"}, {"asset_id": "private"}, {"words": "private"}, {"kind": "rule"},
                            {"date": "2025-02-29"}, {"date": "2025-02-16"}, {"date": "20250214"},
                            {"title": "空" * 49}, {"summary": "文" * 241}, {"summary": " "}, {"summary": []}):
            bad.append({"mode": "notes", "notes": [dict(NOTE, **replacement)]})
        for text in ("１ ２ ００ 股", "2.54 万元", "贰仟５００份", "壹萬圓", "九十元", "金额为 897.31", "人民币３００",
                     "本金 3080.26", "持仓数量为 1020",
                     "收件人@example", "https://example.invalid", "<img src=test>", "\u202e正文", "a" * 32):
            bad.append({"mode": "notes", "notes": [dict(NOTE, summary=text)]})
        for data in bad:
            with self.subTest(data=data), self.assertRaises(Invalid):
                self.publish(version=0, **data)
        for action, data in (("withdraw", {"version": 0}), ("state", {"mode": "both"}),
                             ("publish", {"version": False, "mode": "notes", "notes": [NOTE]}), ("preview", {})):
            with self.assertRaises(Invalid):
                publication.handle(self.db, action, data, NOW)
        self.assertEqual(publication.snapshot(self.db), {"mode": "off"})

    def test_unexpected_stored_fields_fail_closed(self):
        saved = self.publish(version=0, mode="notes", notes=[NOTE])["snapshot"]
        for body in ("{", "null", '{"mode":"off",' + json.dumps(saved)[1:], json.dumps(dict(saved, image="internal")),
                     json.dumps(dict(saved, notes=[dict(NOTE, words="private")]))):
            self.db.execute("UPDATE publication_snapshot SET body=?", (body,))
            self.assertEqual(publication.snapshot(self.db), {"mode": "off"})
        publication.handle(self.db, "withdraw", {"version": 1}, NOW)
        row, = self.db.execute("SELECT body FROM publication_snapshot").fetchone()
        self.assertEqual(json.loads(row), {"mode": "off"})

    def test_service_rejects_changed_day_and_rolls_back(self):
        with TemporaryDirectory() as directory:
            service = Service(directory, create=True)
            near_midnight = NOW - timedelta(minutes=6)
            body = dict(action="publication.publish", data=dict(version=0, mode="notes", notes=[NOTE]))
            preview = service.call("preview", body, now=near_midnight)
            self.assertEqual(preview["effect"]["snapshot"]["published_on"], "2025-02-14")
            with self.assertRaises(Invalid):
                service.call("confirm", {"ticket": preview["ticket"]}, now=NOW)
            self.assertEqual(service.public(), {"mode": "off"})


class StaticSite(unittest.TestCase):
    def test_forbidden_fields_and_inconsistent_portfolio(self):
        pie = dict(positions_on=DAY, quoted_on=DAY, conditional=False, weights=dict(stock=44, etf=47, cash=9))
        for row in (dict(pie, quoted_on=None), dict(pie, positions_on="2025-02-14"), dict(pie, conditional=1),
                    dict(pie, weights={"stock": True, "etf": 99, "cash": 0}), dict(pie, weights={}),
                    dict(pie, weights=dict(pie["weights"], price=0)), dict(pie, weights=dict(pie["weights"], cash=10))):
            with self.subTest(row=row), self.assertRaises(ValueError):
                validate(dict(mode="ratio", published_on=DAY, portfolio=row))
        with TemporaryDirectory() as directory:
            target = Path(directory) / "public"
            for extra in ({"price": "2"}, {"body": {}}, {"notes": [NOTE]}):
                with self.assertRaises(ValueError):
                    export({"mode": "off", **extra}, target)
                self.assertFalse(target.exists())

    def test_cli_exports_only_approved_assets_without_backend(self):
        with TemporaryDirectory() as directory:
            target = Path(directory) / "public"
            summary = {"mode": "notes", "published_on": DAY, "notes": [NOTE]}
            program = Path(__file__).resolve().parents[1] / "frontend" / "export.py"
            run = subprocess.run([sys.executable, "-IB", str(program), str(target)], cwd=directory,
                                 input=json.dumps(summary).encode(), check=True, capture_output=True)
            self.assertFalse(run.stdout)
            self.assertEqual(set(ASSETS), {"coast.svg", "index.html", "public.css", "public.js"})
            self.assertEqual({p.name for p in target.iterdir()}, {*ASSETS, "summary.json"})
            with self.assertRaises(FileExistsError):
                export({"mode": "off"}, target)
            self.assertEqual(json.loads((target / "summary.json").read_text(encoding="utf-8")), summary)


if __name__ == "__main__":
    unittest.main()
