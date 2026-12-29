"""只用虚构标的核对资料版本、时点、披露范围和采集边界。"""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from io import BytesIO
import json
import os
from pathlib import Path
import socket
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from backend import feeds, market
from backend.common import transaction
from journal import portfolio
from journal.store import Invalid, Journal


FIRST = "2025-02-28T15:00:00+08:00"
RELEASE = "2025-02-28T07:01:00+00:00"
REVISION = "2025-02-28T16:00:00+00:00"
NOW = datetime(2025, 3, 5, tzinfo=timezone.utc)


class MarketTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.execute("BEGIN IMMEDIATE")
        portfolio.setup(self.db)
        market.setup(self.db)
        market.setup(self.db)
        self.assertTrue(self.db.in_transaction)
        self.stock = self.asset("FICT1")
        self.etf = self.asset("FICT2", kind="etf")
        self.index = self.asset("FICT3", kind="index")
        self.row = dict(kind="quote", asset_id=self.stock, as_of=FIRST,
                        available_at=RELEASE, source="合成甲", price="1.20")

    def asset(self, code, **patch):
        base = dict(name="合成标的", market="SZ", kind="stock", currency="CNY", valid_from="2020-01-01")
        return portfolio.handle(self.db, "asset", dict(base, code=code, **patch))["id"]

    def call(self, action, **data):
        result = market.handle(self.db, action, data, NOW)
        self.assertTrue(self.db.in_transaction)
        self.assertEqual(result, json.loads(json.dumps(result, allow_nan=False)))
        return result

    def test_preview_rollback_and_read_only(self):
        self.db.execute("SAVEPOINT preview")
        result = self.call("ingest", rows=[self.row, self.row])
        self.assertEqual(result, {"inserted": 1, "duplicates": 1})
        self.db.execute("ROLLBACK TO preview")
        self.assertIsNone(market.quote(self.db, self.stock, NOW))
        self.call("ingest", rows=[self.row])
        changes = self.db.total_changes
        self.assertEqual(self.call("ingest", rows=[self.row]), {"inserted": 0, "duplicates": 1})
        self.db.execute("PRAGMA query_only=ON")
        self.assertEqual(self.call("sources"), {"sources": []})
        quote = self.call("quote", asset_id=self.stock)["quote"]
        self.assertEqual(quote["price"], "1.20")
        self.assertEqual(quote["as_of"], "2025-02-28T07:00:00+00:00")
        self.assertEqual(quote["recorded_at"], NOW.isoformat())
        self.assertEqual(self.call("latest", asset_id=self.stock, kind="quote"), {"row": quote})
        self.assertEqual(self.call("history", asset_id=self.stock, kind="quote"), {"rows": [quote]})
        self.assertIsNone(self.call("overlap", asset_ids=[self.index, self.etf])["overlap_pct"])
        self.assertEqual(self.db.total_changes, changes)

    def test_revision_release_and_actual_recording_cutoffs(self):
        original = datetime.fromisoformat(RELEASE)
        revision = dict(self.row, price="1.32", available_at=REVISION)
        market.ingest(self.db, [self.row], original)
        self.call("ingest", rows=[revision])
        self.assertIsNone(self.call("quote", asset_id=self.stock, at=FIRST)["quote"])
        self.assertEqual(self.call("quote", asset_id=self.stock, at=RELEASE)["quote"]["price"], "1.20")
        self.assertEqual(self.call("quote", asset_id=self.stock, at=REVISION)["quote"]["price"], "1.32")
        personal = self.call("quote", asset_id=self.stock, at=REVISION, recorded=True)["quote"]
        self.assertEqual(personal["price"], "1.20")
        self.assertEqual(personal["recorded_at"], RELEASE)
        self.assertEqual(self.call("quote", asset_id=self.stock, recorded=True)["quote"]["price"], "1.32")
        rows = self.call("history", asset_id=self.stock, kind="quote")["rows"]
        self.assertEqual([r["price"] for r in rows], ["1.32", "1.20"])
        self.assertEqual(market.history(self.db, self.stock, None, NOW), rows[:1])
        self.assertEqual(market.history(self.db, self.stock, None, NOW, point_in_time=True), rows[1:])

    def test_same_clock_cutoff_prevents_post_decision_revisions(self):
        self.call("ingest", rows=[self.row])
        cutoff, = self.db.execute("SELECT MAX(id) FROM market_rows").fetchone()
        equivalent = dict(self.row, price="1.2000", as_of="2025-02-28T07:00Z")
        self.assertEqual(self.call("ingest", rows=[equivalent])["duplicates"], 1)
        self.call("ingest", rows=[dict(self.row, price="2", available_at=REVISION)])
        self.assertEqual(market.quote(self.db, self.stock, NOW, recorded=True)["price"], "2")
        old = market.latest(self.db, self.stock, "quote", NOW, recorded=True, max_id=cutoff)
        self.assertEqual(old["price"], "1.20")
        self.assertIsNone(market.quote(self.db, self.stock, NOW, max_id=0))
        for invalid in (-1, True, 2**63):
            with self.assertRaises(Invalid):
                market.quote(self.db, self.stock, NOW, max_id=invalid)

    def test_history_orders_actual_quotes_and_cuts_at_east_midnight(self):
        boundary = "2025-02-28T15:59:59.999999+00:00"
        crossing = "2025-02-28T16:00:00.000001+00:00"
        rows = [dict(self.row, as_of="2025-02-28T08:00Z", available_at=boundary, price="1.22"),
                dict(self.row, as_of="2025-02-28T08:00Z", available_at=REVISION, price="1.23"),
                dict(self.row, as_of=crossing, available_at=crossing, session="intraday", price="1.25"),
                dict(self.row, as_of="2025-03-01T07:00Z", available_at="2025-03-02T00:01Z", price="1.26")]
        self.call("ingest", rows=list(reversed(rows)) + [self.row])

        def prices(start=None, end=NOW, **kwargs):
            return [r["price"] for r in market.history(self.db, self.stock, start, end, **kwargs)]

        self.assertEqual(prices(), ["1.20", "1.23", "1.25", "1.26"])
        self.assertEqual(prices(close_only=True), ["1.23", "1.26"])
        self.assertEqual(prices(point_in_time=True, close_only=True), ["1.22"])
        self.assertEqual(prices(point_in_time=True, recorded=True), [])
        self.assertEqual(prices(end=datetime.fromisoformat(boundary)), ["1.20", "1.22"])
        self.assertEqual(prices(start=datetime.fromisoformat(crossing)), ["1.25", "1.26"])
        self.assertEqual(prices(end=datetime.fromisoformat(FIRST)), [])
        with self.assertRaises(Invalid):
            prices(start=NOW + timedelta(seconds=1))
        with self.assertRaises(Invalid):
            market.quote(self.db, self.stock, NOW.replace(tzinfo=None))

    def test_atomic_conflicts_and_sources(self):
        other = dict(self.row, source="合成乙", price="1.31")
        conflict = dict(self.row, price="9")
        with self.assertRaises(Invalid):
            self.call("ingest", rows=[other, self.row, conflict])
        self.assertIsNone(market.quote(self.db, self.stock, NOW))
        self.call("ingest", rows=[self.row])
        with self.assertRaises(Invalid):
            self.call("ingest", rows=[other, conflict])
        self.assertIsNone(market.quote(self.db, self.stock, NOW, source="合成乙"))
        self.call("ingest", rows=[other])
        self.assertEqual(self.call("quote", asset_id=self.stock, source="合成乙")["quote"]["price"], "1.31")
        self.assertEqual(self.call("quote", asset_id=self.stock, source="合成甲")["quote"]["price"], "1.20")
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("DELETE FROM portfolio_assets WHERE id=?", (self.stock,))

    def test_asset_code_reuse_cannot_carry_price_forward(self):
        old = self.asset("AGAIN", valid_to="2025-02-28")
        new = self.asset("AGAIN", valid_from="2025-03-01")
        code = dict(self.row, market="SZ", code="AGAIN", asset_kind="stock")
        del code["asset_id"]
        new_quote = dict(code, as_of=REVISION, available_at=REVISION, price="2")
        self.call("ingest", rows=[code, new_quote])
        self.assertEqual(self.call("quote", asset_id=old, at=RELEASE)["quote"]["price"], "1.20")
        self.assertIsNone(self.call("quote", asset_id=old)["quote"])
        self.assertIsNone(self.call("quote", asset_id=new, at=RELEASE)["quote"])
        self.assertEqual(self.call("quote", asset_id=new)["quote"]["price"], "2")
        self.assertEqual(len(market.history(self.db, old, None, NOW)), 1)
        for row in [dict(self.row, asset_id=new), dict(code, asset_id=old), dict(code, code="NONE"),
                    dict(code, asset_kind="index"), dict(self.row, asset_id=self.asset("H", market="HK")),
                    dict(self.row, asset_id=self.asset("U", currency="USD"))]:
            with self.subTest(row=row), self.assertRaises(Invalid):
                self.call("ingest", rows=[row])

    def test_report_and_index_valuation_have_independent_versions(self):
        report = dict(kind="report", asset_id=self.stock, source="合成财报", period="annual",
                      as_of="2024-12-31T23:59:59+08:00", available_at=RELEASE,
                      revenue="120000000000000001.12", operating_cash_flow="0", net_profit="-10")
        valuation = dict(kind="valuation", asset_id=self.index, as_of=FIRST,
                         available_at=REVISION, source="合成估值", pb="1.210004")
        patch = dict(report, available_at=REVISION, net_profit="-9")
        self.call("ingest", rows=[report, patch, valuation, dict(self.row, asset_id=self.index)])
        self.assertIsNone(self.call("latest", asset_id=self.stock, kind="report", at=FIRST)["row"])
        visible = self.call("latest", asset_id=self.stock, kind="report", at=RELEASE)["row"]
        self.assertEqual(visible["net_profit"], "-10")
        self.assertEqual(visible["operating_cash_flow"], "0")
        self.assertEqual(visible["revenue"], report["revenue"])
        self.assertEqual(market.latest(self.db, self.stock, "report", NOW)["net_profit"], "-9")
        self.assertIsNone(market.latest(self.db, self.stock, "report", datetime.fromisoformat(RELEASE),
                                        recorded=True))
        self.assertIsNone(self.call("latest", asset_id=self.index, kind="valuation", at=RELEASE)["row"])
        self.assertNotIn("pe_ttm", market.latest(self.db, self.index, "valuation", NOW))
        self.assertEqual(market.quote(self.db, self.index, NOW)["price"], "1.20")
        for bad in [dict(report, asset_id=self.etf), dict(report, period="latest"),
                    dict(report, net_profit=None), dict(valuation, pe_ttm="unknown"),
                    dict(valuation, pe_ttm="1.1234567"), {k: v for k, v in valuation.items() if k != "pb"}]:
            with self.subTest(row=bad), self.assertRaises(Invalid):
                self.call("ingest", rows=[bad])

    def test_overlap_is_limited_to_joint_disclosure(self):
        extra = self.asset("FICT4")
        a = dict(asset_id=self.stock, weight="12.100001")
        b = dict(market="SZ", code="FICT4", asset_kind="stock", weight="4.3")
        fund = dict(kind="holdings", asset_id=self.etf, scope="partial", as_of=FIRST,
                    available_at=RELEASE, source="合成披露", components=[a])
        index = dict(fund, asset_id=self.index, scope="full", components=[dict(a, weight="13"), b])
        self.call("ingest", rows=[fund, index])
        equivalent = dict(index, components=[dict(b, weight="4.30"), dict(a, weight="13.00")])
        self.assertEqual(self.call("ingest", rows=[equivalent])["duplicates"], 1)
        keys = [self.etf, self.index]
        partial = self.call("overlap", asset_ids=keys)
        self.assertIsNone(partial["overlap_pct"])
        self.assertEqual(partial["observed_overlap_pct"], "12.100001")
        self.assertEqual(partial["disclosures"][1]["coverage_pct"], "17.3")
        full = dict(fund, scope="full", available_at=REVISION, components=[a, dict(b, weight="5")])
        self.call("ingest", rows=[full])
        self.assertEqual(self.call("overlap", asset_ids=keys)["overlap_pct"], "16.400001")
        self.assertIsNone(self.call("overlap", asset_ids=keys, at=RELEASE)["overlap_pct"])
        versions = self.call("history", asset_id=self.etf, kind="holdings")["rows"]
        self.assertEqual([r["count"] for r in versions], [2, 1])
        self.assertNotIn("components", versions[0])
        self.call("ingest", rows=[dict(full, as_of=REVISION)])
        self.assertIsNone(self.call("overlap", asset_ids=keys)["observed_overlap_pct"])
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("DELETE FROM portfolio_assets WHERE id=?", (extra,))
        for parts in [[], [a, a], [dict(a, weight="0")], [dict(a, weight="101")],
                      [dict(a, asset_id=self.index)], [a, dict(b, weight="90")], [a] * 4001]:
            with self.subTest(size=len(parts)), self.assertRaises(Invalid):
                self.call("ingest", rows=[dict(fund, components=parts)])

    def test_reject_future_times_extended_fields_and_unbounded_values(self):
        future = (NOW + timedelta(microseconds=1)).isoformat()
        for change in [dict(as_of=future), dict(available_at=future), dict(available_at="2024-01-01T01:00Z"),
                       dict(as_of="2025-01-01"), dict(as_of="2025-01-01T00:00"), dict(available_at=None),
                       dict(asset_id=[]), dict(source="\n"), dict(source="x\x00"), dict(session="adjusted"),
                       dict(recorded_at=FIRST), dict(kind=[]), dict(account_id=self.stock),
                       *[dict(price=p) for p in ("0", "-1", "1.00001", "1e3", "1,000", "NaN", 1, True, [])]]:
            with self.subTest(change=change), self.assertRaises(Invalid):
                self.call("ingest", rows=[self.row | change])
        for action, data in [("sources", {"path": "example.json"}), ("quote", {"url": "https://example.invalid"}),
                             ("quote", dict(asset_id=self.stock, at=future)), ("quote", dict(asset_id="x")),
                             ("latest", dict(asset_id=self.stock, kind="quote", recorded=1)),
                             ("history", dict(asset_id=self.stock, kind="quote", limit=True)),
                             ("history", dict(asset_id=self.stock, kind="quote", limit=501)),
                             ("overlap", dict(asset_ids=[self.index, self.index])),
                             ("ingest", dict(rows=[])), ("ingest", dict(rows=[self.row] * 1001)),
                             ("ingest", dict(rows=[False])), ("fetch", {})]:
            with self.subTest(action=action), self.assertRaises(Invalid):
                self.call(action, **data)
        self.assertIsNone(market.quote(self.db, self.stock, NOW))


@unittest.skipUnless(os.open in os.supports_dir_fd and hasattr(os, "O_NOFOLLOW"), "需要安全目录接口")
class FeedTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.journal = Journal(self.root)
        self.config = self.root / "feeds.json"
        self.folder = self.root / "feeds"
        self.folder.mkdir()
        self.now = datetime(2025, 8, 10, tzinfo=timezone.utc)
        with transaction(self.journal, write=True) as db:
            market.setup(db)
        self.key = self.journal.module("portfolio", "asset", dict(
            market="SH", code="FAKE", name="虚构样本", kind="stock", currency="CNY", valid_from="2024-01-01"))["id"]
        self.source = dict(name="样本", enabled=True, file="sample.json", interval_seconds=60)
        self.row = dict(market="SH", asset_kind="stock", code="FAKE", kind="quote", price="1.20",
                        as_of="2025-08-08T15:00:00+08:00", available_at="2025-08-08T15:01:00+08:00")
        # 全程离线，连 DNS 和套接字都只使用替身。
        dns = patch.object(socket, "getaddrinfo")
        network = patch.object(socket, "socket")
        self.dns, self.network = dns.start(), network.start()
        self.addCleanup(dns.stop)
        self.addCleanup(network.stop)

    def configure(self, *items):
        self.config.write_text(json.dumps({"feeds": items}), encoding="utf-8")

    def sample(self, *rows):
        (self.folder / "sample.json").write_text(json.dumps({"rows": rows}), encoding="utf-8")

    def collect(self, seconds=0):
        return feeds.collect(self.journal, self.now + timedelta(seconds=seconds))

    def sources(self):
        with transaction(self.journal) as db:
            return market.handle(db, "sources", {}, self.now)["sources"]

    def test_opt_in_only_and_invalid_config(self):
        self.assertFalse(any(self.collect().values()))
        self.configure({"url": "https://feed.example"}, {"enabled": False}, dict(self.source, enabled=1),
                       self.source, self.source, dict(self.source, name="bad", interval_seconds=True))
        result = self.collect()
        self.assertEqual((result["enabled"], result["config_errors"]), (0, 4))
        self.dns.assert_not_called()
        for body in (b'{"feeds":[],"feeds":[]}', b" " * 65537, b"[]", b"\xff"):
            self.config.write_bytes(body)
            self.assertEqual(self.collect()["config_errors"], 1)
        self.assertEqual(self.sources(), [])
        with self.assertRaises(Invalid):
            feeds.collect(self.journal, datetime(2025, 8, 10))

    def test_interval_survives_restart_and_same_row_is_deduplicated(self):
        self.configure(self.source)
        self.sample(dict(self.row, source="伪造"))
        self.assertEqual(self.collect()["inserted"], 1)
        self.journal = Journal(self.root)
        self.assertEqual(self.collect(59)["skipped"], 1)
        self.assertEqual(self.collect(60)["duplicates"], 1)
        self.sample(dict(self.row, price="0"))
        self.assertEqual(self.collect(120)["failed"], 1)
        self.assertEqual(self.collect(121)["skipped"], 1)
        state, = self.sources()
        self.assertEqual((state["status"], state["error"]), ("failed", "rows"))
        self.assertEqual(datetime.fromisoformat(state["last_success_at"]), self.now + timedelta(seconds=60))
        with transaction(self.journal) as db:
            self.assertEqual(market.quote(db, self.key, self.now)["source"], self.source["name"])

    def test_batch_rolls_back_and_next_source_still_runs(self):
        self.configure(dict(self.source, name="坏源"), self.source)
        self.sample(self.row)
        original = market.ingest

        def ingest(db, rows, now):
            result = original(db, rows, now)
            if rows[0]["source"] == "坏源":
                raise Invalid("不应回显")
            return result

        with patch.object(market, "ingest", ingest):
            result = self.collect()
        self.assertEqual((result["failed"], result["succeeded"], result["inserted"]), (1, 1, 1))
        with transaction(self.journal) as db:
            self.assertEqual(db.execute("SELECT source FROM market_rows").fetchall(), [("样本",)])
        self.assertNotIn("不应回显", json.dumps(self.sources(), ensure_ascii=False))

    def test_recorded_visibility_starts_after_download(self):
        self.configure(dict(name="采集", enabled=True, url="https://feed.example/sample.json"))
        complete = self.now + timedelta(seconds=5)
        body = json.dumps({"rows": [self.row]}).encode()
        with patch.object(feeds, "_download", return_value=body) as fetch:
            def clock():
                fetch.assert_called_once()
                return complete

            self.assertEqual(feeds.collect(self.journal, self.now, clock=clock)["inserted"], 1)
        with transaction(self.journal) as db:
            self.assertIsNone(market.quote(db, self.key, self.now, recorded=True))
            self.assertEqual(market.quote(db, self.key, complete, recorded=True)["recorded_at"], complete.isoformat())
        state, = self.sources()
        self.assertEqual(datetime.fromisoformat(state["last_attempt_at"]), self.now)
        self.assertEqual(datetime.fromisoformat(state["last_success_at"]), complete)

    def test_each_source_keeps_its_own_attempt_time(self):
        self.configure(dict(name="首个", enabled=True, url="https://feed.example/sample.json"), self.source)
        self.sample(self.row)
        clock = [self.now]

        def delayed(url):
            clock[0] += timedelta(seconds=6)
            return json.dumps({"rows": [self.row]}).encode()

        with patch.object(feeds, "_download", delayed):
            totals = feeds.collect(self.journal, self.now, clock=lambda: clock[0])
        self.assertEqual(totals["succeeded"], 2)
        states = {row["name"]: row for row in self.sources()}
        self.assertEqual(datetime.fromisoformat(states["样本"]["last_attempt_at"]), clock[0])
        self.assertEqual(self.collect(60)["skipped"], 2)
        self.assertEqual(self.collect(66)["duplicates"], 1)

    def test_late_completion_cannot_replace_newer_attempt(self):
        self.configure(dict(name="采集", enabled=True, interval_seconds=60, url="https://feed.example/sample.json"))

        def delayed(url):
            recent = json.dumps({"rows": [dict(self.row, price="2.00")]}).encode()
            with patch.object(feeds, "_download", return_value=recent):
                self.assertEqual(self.collect(60)["inserted"], 1)
            return json.dumps({"rows": [self.row]}).encode()

        with patch.object(feeds, "_download", delayed):
            self.assertEqual(self.collect()["skipped"], 1)
        state, = self.sources()
        self.assertEqual(state["status"], "ok")
        with transaction(self.journal) as db:
            self.assertEqual(market.quote(db, self.key, self.now + timedelta(seconds=60))["price"], "2.00")

    def test_linked_configuration_never_enables_fetch(self):
        external = self.root / "alternate.json"
        external.write_text(json.dumps({"feeds": [dict(name="样本", enabled=True, url="https://feed.example")]}),
                            encoding="utf-8")
        self.config.symlink_to(external)
        self.assertEqual(self.collect()["config_errors"], 1)
        self.dns.assert_not_called()
        self.network.assert_not_called()

    def test_reject_links_traversal_special_file_and_oversize(self):
        outside = self.root / "outside.json"
        outside.write_text(json.dumps({"rows": [self.row]}), encoding="utf-8")
        (self.folder / "link.json").symlink_to(outside)
        os.link(outside, self.folder / "hard.json")
        os.mkfifo(self.folder / "pipe.json")
        (self.folder / "large.json").write_bytes(b" " * (2 * 1024 * 1024 + 1))
        paths = ["link.json", "hard.json", "pipe.json", "large.json", "../outside.json", str(outside)]
        self.configure(*(dict(self.source, name=f"样本{index}", file=path) for index, path in enumerate(paths)))
        self.assertEqual(self.collect()["failed"], len(paths))
        self.assertTrue(all(s["error"] == "file" for s in self.sources()))
        self.assertNotIn("outside", json.dumps(self.sources()))

    def test_concurrent_ticks_fetch_once_outside_transaction(self):
        self.configure(dict(name="采集", enabled=True, url="https://feed.example/sample.json"))

        def fetch(url):
            with transaction(self.journal, write=True) as db:
                self.assertEqual(feeds.status(db)["sources"][0]["status"], "running")
            return json.dumps({"rows": [dict(self.row, source=url)]}).encode()

        with patch.object(feeds, "_download", side_effect=fetch) as load, ThreadPoolExecutor(2) as pool:
            results = list(pool.map(self.collect, [0, 0]))
        load.assert_called_once()
        self.assertEqual(sum(r["inserted"] for r in results), 1)
        self.assertEqual(sum(r["skipped"] for r in results), 1)
        with transaction(self.journal) as db:
            self.assertEqual(market.quote(db, self.key, self.now)["source"], "采集")

    def test_forbid_private_and_mixed_resolution(self):
        for url in ("http://feed.example/", "https://127.0.0.1", "https://[::1]", "https://user@feed.example",
                    "https://feed.example:444", "https://localhost", "https://feed.example/\nfoo"):
            with self.subTest(url=url), self.assertRaises(Invalid):
                feeds._download(url)
        self.dns.assert_not_called()
        for ip in ("10.2.3.4", "127.0.0.1", "169.254.169.254", "224.0.0.1", "::1", "::ffff:7f00:1", "64:ff9b::1"):
            self.dns.return_value = [(socket.AF_INET, 1, 6, "", (host, 443)) for host in ("8.8.8.8", ip)]
            with self.subTest(ip=ip), self.assertRaises(Invalid):
                feeds._download("https://feed.example")
        self.network.assert_not_called()

    def test_https_pins_checked_address_and_rejects_redirect_or_oversize(self):
        self.dns.return_value = [(socket.AF_INET, 1, 6, "", ("8.8.8.8", 443))]
        raw = self.network.return_value.__enter__.return_value
        url = "https://feed.example/sample.json?public=1"
        with patch.object(feeds.ssl, "create_default_context") as context:
            wrap = context.return_value.wrap_socket
            secure = wrap.return_value.__enter__.return_value
            secure.makefile.return_value = BytesIO(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\n{}")
            self.assertEqual(feeds._download(url), b"{}")
            self.dns.assert_called_once()
            raw.connect.assert_called_once_with(("8.8.8.8", 443))
            wrap.assert_called_once_with(raw, server_hostname="feed.example")
            self.assertIn(b"Host: feed.example\r\n", secure.sendall.call_args.args[0])
            for message in (b"302 Found\r\nLocation: https://other.example/\r\n\r\n", b"200 OK\r\nContent-Encoding: gzip\r\n\r\n",
                            b"200 OK\r\nContent-Length: 2097153\r\n\r\n", b"200 OK\r\nContent-Length: 5\r\n\r\n{}",
                            b"200 OK\r\n\r\n" + b"0" * 2097153):
                secure.makefile.return_value = BytesIO(b"HTTP/1.1 " + message)
                with self.assertRaises(Invalid):
                    feeds._download(url)
