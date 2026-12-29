"""用虚构标的和账户核对标识、余额与事务边界。"""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest

from journal import portfolio
from journal.store import Invalid


ASSET = dict(name="风屿机电", market="SZ", kind="stock", code="００００９ａ", currency="CNY", valid_from="2020-02-29")
ACCOUNT = dict(name="海风观察", kind="paper", currency="CNY")
FIRST = "2024-01-31T15:00:00+08:00"
SECOND = "2024-02-01T08:00:00Z"


def request(db, action, data):
    with db:
        db.execute("BEGIN IMMEDIATE")
        result = portfolio.handle(db, action, data)
        if not db.in_transaction:
            raise AssertionError("事务应交由调用者提交")
        return result


class PortfolioTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "fiction.sqlite3"
        self.db = sqlite3.connect(self.path)
        self.addCleanup(self.db.close)
        self.db.execute("PRAGMA foreign_keys=ON")
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            portfolio.setup(self.db)
            portfolio.setup(self.db)
            self.assertTrue(self.db.in_transaction)

    def call(self, action, **data):
        return request(self.db, action, data)

    def asset(self, **changes):
        return self.call("asset", **{**ASSET, **changes})["id"]

    def account(self, **changes):
        return self.call("account", **{**ACCOUNT, **changes})["id"]

    def draft(self, **changes):
        self.a = self.asset()
        self.b = self.asset(kind="etf")
        self.key = self.account()
        self.rows = [dict(asset_id=self.a, quantity=1000, available="900"), dict(asset_id=self.b, quantity="50")]
        return dict(account_id=self.key, version=0, source="首张虚构对账单", as_of=FIRST, positions=self.rows,
                    cash="123.4") | changes

    def confirm(self, data):
        preview = self.call("preview", **data)
        result = self.call("confirm", **data, token=preview["token"], confirm="确认")
        self.assertEqual(result, {"id": data["account_id"], "version": data["version"] + 1})
        return preview

    def test_empty_and_strict_inputs(self):
        self.assertEqual(portfolio.dump(self.db), {"accounts": [], "assets": [], "history": []})
        for action, data in [
            ("state", {"visitor": True}), ("share", {}), ("confirm", {}), ("preview", []),
            ("account", ACCOUNT | {"positions": []}), ("account", ACCOUNT | {"cash": 1}),
            ("account", ACCOUNT | {"kind": []}), ("account", ACCOUNT | {"name": "\n"}),
            ("account", ACCOUNT | {"currency": ""}), ("history", {"account_id": []}),
        ]:
            with self.subTest(action=action, data=data), self.assertRaises(Invalid):
                request(self.db, action, data)
        for patch in ({"code": 9}, {"code": "0 1"}, {"name": "a\nb"}, {"market": []}, {"kind": "option"},
                      {"valid_from": "2023-02-29"}, {"valid_to": "2018-01-01"}, {"valid_to": False}):
            with self.subTest(patch=patch), self.assertRaises(Invalid):
                self.asset(**patch)
        self.account()
        with self.assertRaises(Invalid):
            self.account(name=" 海风观察 ")

    def test_reuse_market_kind_and_east_midnight(self):
        old = self.asset(valid_to="2024-01-31")
        for patch in (dict(valid_from="2024-01-31"), dict(valid_to="2020-02-29"),
                      dict(valid_from="2019-01-01"), dict(name="另一家公司", currency="USD")):
            with self.subTest(patch=patch), self.assertRaises(Invalid):
                self.asset(code="00009A", **patch)
        new = self.asset(valid_from="2024-02-01")
        other = self.asset(market="SH")
        index = self.asset(kind="index")
        self.assertEqual(len({new, old, other, index}), 4)
        before = datetime.fromisoformat("2024-01-31T15:59:59+00:00")
        after = datetime.fromisoformat("2024-01-31T16:00:00+00:00")
        bound = portfolio.bind(self.db, [index, old, other], before)
        self.assertEqual([v["id"] for v in bound], [index, old, other])
        self.assertEqual(bound[1]["code"], "00009A")
        self.assertEqual(portfolio.bind(self.db, [new], after)[0]["id"], new)
        for ids, when in [([new], before), ([old], after), ([index, index], before), (["missing"], after),
                          ([old], datetime(2024, 1, 1)), ([old], datetime(2019, 1, 1, tzinfo=timezone.utc))]:
            with self.subTest(ids=ids, when=when), self.assertRaises(Invalid):
                portfolio.bind(self.db, ids, when)

    def test_preview_and_explicit_zero_preserve_omitted_values_at_original_source(self):
        data = self.draft()
        pending = self.call("preview", **data)
        self.assertEqual(pending["cash"]["after"]["amount"], "123.40")
        self.assertEqual([r["status"] for r in pending["rows"]], ["new", "new"])
        initial = portfolio.dump(self.db)
        self.assertNotIn(pending["token"], json.dumps(initial))
        self.assertNotIn(data["source"], json.dumps(initial, ensure_ascii=False))
        self.assertEqual(initial["accounts"][0]["positions"], [])
        self.assertEqual(initial["history"], [])
        self.confirm(data)
        first = self.call("state")["accounts"][0]
        self.assertEqual(first["positions"][0]["available"], 900)
        self.assertIsNone(first["positions"][1]["available"])
        second = dict(account_id=self.key, version=1, as_of=SECOND, source="补页",
                      positions=[dict(asset_id=self.a, quantity=0, available=0)])
        diff = self.confirm(second)
        cleared, missing = diff["rows"]
        self.assertEqual((cleared["status"], cleared["before"]["quantity"], cleared["after"]["quantity"]),
                         ("cleared", 1000, 0))
        self.assertEqual(missing["status"], "missing")
        self.assertEqual(diff["cash"]["status"], "missing")
        current, = self.call("state")["accounts"]
        self.assertEqual(current["positions"], first["positions"][1:])
        self.assertEqual((current["cash"], current["cash_source"], current["cash_as_of"]),
                         ("123.40", data["source"], "2024-01-31T07:00:00+00:00"))
        self.assertEqual(current["source"], "补页")
        self.assertNotEqual(current["as_of"], current["cash_as_of"])
        self.confirm(dict(account_id=self.key, version=2, as_of=SECOND, source="现金页", cash="0"))
        with closing(sqlite3.connect(self.path)) as reopened:
            archive = portfolio.dump(reopened)
            self.assertEqual(archive["accounts"][0]["cash"], "0.00")
            self.assertEqual(archive["accounts"][0]["positions"], current["positions"])
            self.assertEqual(archive["history"], list(reversed(self.call("history", account_id=self.key)["history"])))
            self.assertTrue(archive["history"][-1]["correction"])
            self.assertNotIn("token", json.dumps(archive))
            self.assertIn("recorded_at", archive["history"][0])

    def test_unknown_available_never_reuses_old_value_and_old_time_cannot_overwrite(self):
        data = self.draft()
        del data["cash"]
        self.assertEqual(self.confirm(data)["cash"]["status"], "unknown")
        revision = dict(data, version=1, positions=[dict(asset_id=self.a, quantity=1000)])
        event = self.confirm(revision)
        self.assertTrue(event["correction"])
        self.assertEqual(event["rows"][0]["status"], "changed")
        self.assertIsNone(event["rows"][0]["after"]["available"])
        self.assertIsNone(self.call("state")["accounts"][0]["cash"])
        with self.assertRaises(Invalid):
            self.call("preview", **dict(revision, version=2))
        update = self.confirm(dict(revision, version=2, as_of=SECOND))
        self.assertEqual(update["rows"][0]["status"], "same")
        with self.assertRaises(Invalid):
            self.call("preview", **dict(data, version=3))

    def test_held_expired_code_can_only_be_cleared_and_never_rolls_over(self):
        old = self.asset(valid_to="2024-01-31")
        new = self.asset(valid_from="2024-02-01")
        account = self.account()
        base = dict(account_id=account, version=0, source="人工核对", as_of=FIRST,
                    positions=[dict(asset_id=old, quantity=60)])
        self.confirm(base)
        with self.assertRaises(Invalid):
            self.call("preview", **dict(base, version=1, as_of=SECOND))
        self.confirm(dict(base, version=1, as_of=SECOND, positions=[dict(asset_id=new, quantity=10)]))
        self.assertEqual(len(self.call("state")["accounts"][0]["positions"]), 2)
        self.confirm(dict(base, version=2, as_of=SECOND, positions=[dict(asset_id=old, quantity=0)]))
        residual, = self.call("state")["accounts"][0]["positions"]
        self.assertEqual((residual["asset_id"], residual["quantity"]), (new, 10))

    def test_strict_numbers_and_sources_and_index_rejection(self):
        data = self.draft()
        for patch in [dict(positions=[self.rows[0]] * 2), dict(positions=""), dict(version=True), dict(source=" "),
                      dict(as_of="2024-02-01"), dict(as_of="2024-01-31T15:00:00"), dict(as_of="9999-01-01T00:00Z"),
                      dict(as_of="2024-02-01T18:00+05:91"), dict(recorded_at=FIRST), dict(positions=[None]),
                      *(dict(cash=v) for v in (-1, None, 0.1, "1.005", True, "nan", "-0", 10**12))]:
            with self.subTest(patch=patch), self.assertRaises(Invalid):
                self.call("preview", **(data | patch))
        for patch in [dict(asset_id=self.asset(kind="index")), dict(asset_id=self.asset(market="US", currency="USD")),
                      dict(asset_id=self.asset(code="LONG", valid_from="2025-01-01")), dict(asset_id=1),
                      dict(price="3"), dict(available=1001), dict(available=-1),
                      *(dict(quantity=v) for v in (False, None, 0, -9, 0.5, "1e6", "-0", "１２", "", 10**12))]:
            with self.subTest(patch=patch), self.assertRaises(Invalid):
                self.call("preview", **dict(data, positions=[self.rows[0] | patch]))
        self.assertEqual(portfolio.dump(self.db)["history"], [])
        event = self.confirm(dict(data, cash="999999999999.99", positions=[dict(asset_id=self.b, quantity=10**12 - 1)]))
        self.assertEqual(event["cash"]["after"]["amount"], "999999999999.99")

    def test_receipt_binds_account_version_every_row_and_source(self):
        data = self.draft()
        other = self.account(name="独立对照", kind="hold")
        with self.assertRaises(Invalid):
            self.call("confirm", **data, confirm="确认", token="0" * 64)
        receipt = dict(data, token=self.call("preview", **data)["token"], confirm="确认")
        for patch in (dict(token=None), dict(confirm=True), dict(account_id=other), dict(version=1),
                      dict(as_of=SECOND), dict(source="新截图"), dict(cash="0"), dict(positions=self.rows[:1]),
                      dict(positions=[dict(self.rows[0], available=0), self.rows[1]])):
            with self.subTest(patch=patch), self.assertRaises(Invalid):
                self.call("confirm", **(receipt | patch))
        latest = self.call("preview", **data)
        with self.assertRaises(Invalid):
            self.call("confirm", **receipt)
        self.confirm(dict(data, account_id=other, cash="77"))
        receipt["token"] = latest["token"]
        self.call("confirm", **receipt)
        with self.assertRaises(Invalid):
            self.call("confirm", **receipt)
        self.assertEqual([a["cash"] for a in self.call("state")["accounts"]], ["123.40", "77.00"])
        self.assertEqual(len(self.call("history", account_id=other)["history"]), 1)

    def test_expiry_and_closed_identity_invalidate_preview(self):
        data = self.draft()
        receipt = dict(data, token=self.call("preview", **data)["token"], confirm="确认")
        with self.db:
            self.db.execute("UPDATE portfolio_previews SET expires=0")
        with self.assertRaises(Invalid):
            self.call("confirm", **receipt)
        receipt["token"] = self.call("preview", **data)["token"]
        close = dict(id=self.a, valid_to="2090-01-01", confirm="结束")
        with self.assertRaises(Invalid):
            self.call("close", **dict(close, valid_to="2020-01-01"))
        self.call("close", **close)
        with self.assertRaises(Invalid):
            self.call("close", **dict(close, valid_to="2090-01-02"))
        with self.assertRaises(Invalid):
            self.call("confirm", **receipt)
        self.assertEqual(portfolio.dump(self.db)["history"], [])

    def test_write_fault_rolls_back_balances_and_token_together(self):
        data = self.draft()
        receipt = dict(data, token=self.call("preview", **data)["token"], confirm="确认")
        self.db.execute("""CREATE TEMP TRIGGER reject_insert BEFORE INSERT ON portfolio_history
                           BEGIN SELECT RAISE(ABORT, 'simulated error'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.call("confirm", **receipt)
        self.assertEqual(portfolio.dump(self.db)["history"], [])
        self.db.execute("DROP TRIGGER reject_insert")
        self.call("confirm", **receipt)
        self.assertEqual(len(portfolio.dump(self.db)["history"]), 1)

    def test_two_connections_cannot_both_confirm(self):
        data = self.draft()
        receipt = dict(data, token=self.call("preview", **data)["token"], confirm="确认")
        barrier = Barrier(2, timeout=3)

        def race():
            with closing(sqlite3.connect(self.path)) as db:
                barrier.wait()
                try:
                    request(db, "confirm", receipt)
                    return True
                except Invalid:
                    return False

        with ThreadPoolExecutor(max_workers=2) as workers:
            results = [workers.submit(race) for _ in range(2)]
            self.assertEqual(sum(result.result() for result in results), 1)
        self.assertEqual(len(portfolio.dump(self.db)["history"]), 1)

    def test_delete_is_versioned_and_isolated(self):
        data = self.draft()
        other = self.account(name="另一账户", kind="real")
        self.confirm(data)
        pending = dict(data, version=1, as_of=SECOND)
        token = self.call("preview", **pending)["token"]
        with self.assertRaises(Invalid):
            self.call("delete-asset", id=self.a, confirm="删除")
        delete = dict(account_id=self.key, version=1, confirm="删除")
        for patch in (dict(confirm=""), dict(version=True), dict(version=0), dict(all=True)):
            with self.subTest(patch=patch), self.assertRaises(Invalid):
                self.call("delete-account", **(delete | patch))
        self.call("delete-account", **delete)
        with self.assertRaises(Invalid):
            self.call("confirm", **pending, token=token, confirm="确认")
        self.call("delete-asset", id=self.a, confirm="删除")
        result = portfolio.dump(self.db)
        self.assertEqual([a["id"] for a in result["accounts"]], [other])
        self.assertEqual([a["id"] for a in result["assets"]], [self.b])
        self.assertEqual(result["history"], [])
        self.assertEqual(self.db.execute("SELECT count(*) FROM portfolio_previews").fetchone()[0], 0)
