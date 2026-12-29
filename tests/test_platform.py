"""从空目录联调两个独立服务。只使用进程内合成事件和本机回环。"""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing
from datetime import datetime, timedelta, timezone
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from backend.api import private_server, public_server
from backend.common import copy_store, decode, encode, utcnow
from backend.runtime import listening
from backend.sample import exercise
from backend.service import Denied, READS, Service, WRITES
from frontend.export import ASSETS, export
from journal.store import Invalid, Journal


def read(service, action, **data):
    return service.call("read", dict(action=action, data=data))


def save(service, action, **data):
    preview = service.call("preview", dict(action=action, data=data))
    return service.call("confirm", {"ticket": preview["ticket"]})


def pair(service, port=8787, peer="fiction"):
    service.pair({"bot": "qq:demo", "peer": peer}, port)
    client = service.store.directory / "client.json"
    if os.name == "posix":
        assert client.stat().st_mode & 0o777 == 0o600
    cfg = decode(client.read_bytes())
    return cfg["token"], {"bot": cfg["bot"], "peer": peer, "scope": "private"}


def http(server, path, data=None, *, key=None, headers=None):
    h = {"Content-Type": "application/json"}
    if key:
        h["Authorization"] = "Bearer " + key
    if not isinstance(data, bytes) and data is not None:
        data = encode(data).encode()
    with closing(HTTPConnection("127.0.0.1", server.server_port, timeout=5)) as client:
        client.request("GET" if data is None else "POST", path, data, {**h, **(headers or {})})
        response = client.getresponse()
        body = response.read()
        if response.getheader("Content-Type").startswith("application/json"):
            body = decode(body)
        return response.status, body


class Platform(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(TemporaryDirectory()))
        self.a = Service(self.root / "a", create=True)
        self.b = Service(self.root / "b", create=True)
        self.choice = {"action": "journal.choice", "data": {"assets": ["风屿"], "words": "想再等等", "stage": "thought"}}

    def listen(self, server):
        return self.stack.enter_context(listening(server))

    def test_catalog_and_read_only(self):
        guide = read(self.a, "system.catalog")
        self.assertFalse(READS & WRITES)
        self.assertEqual(set(guide["read"]), READS)
        self.assertEqual(set(guide["preview"]), WRITES)
        md = Path(__file__).resolve().parents[1] / "skills" / "investment-research" / "actions.md"
        examples = re.findall(r"^\| `([a-z.]+)` \| `([^`]+)`", md.read_text(encoding="utf-8"), re.MULTILINE)
        self.assertCountEqual([name for name, _ in examples], READS | WRITES)
        for _, body in examples:
            self.assertIsInstance(json.loads(body), dict)
        for mode, actions in (("read", WRITES), ("preview", READS)):
            for action in actions:
                with self.assertRaises(Invalid):
                    self.a.call(mode, {"action": action, "data": {}})
        for data in (b'{"a":1,"a":2}', b'{"a":NaN}', b'[]', b'{"a":"\\ud800"}'):
            with self.assertRaises(Invalid):
                decode(data)

    def test_channels_expiry_cancel_and_editor_revision(self):
        key, actor = pair(self.a)
        start = utcnow()
        pending = self.a.call("preview", dict(self.choice, actor=actor), auth=key, now=start)
        self.assertEqual(self.a.store.entries(), [])
        ticket = {"ticket": pending["ticket"]}
        with self.assertRaises(Invalid):
            self.a.call("confirm", ticket)
        with self.assertRaises(Invalid):
            self.a.call("confirm", dict(ticket, actor=actor, data={}), auth=key)
        with self.assertRaises(Invalid):
            self.a.call("confirm", dict(ticket, actor=actor), auth=key, now=start + timedelta(minutes=15))
        cancelled = self.a.call("cancel", dict(ticket, actor=actor), auth=key, now=start + timedelta(minutes=2))
        self.assertTrue(cancelled["cancelled"])
        pending = self.a.call("preview", self.choice)
        self.a.store.change("choice", self.choice["data"])
        with self.assertRaisesRegex(Invalid, "记录已变"):
            self.a.call("confirm", {"ticket": pending["ticket"]})
        self.assertEqual(len(self.a.store.entries()), 1)

    def test_commit_once_even_after_restart_and_concurrent_confirmation(self):
        ticket = self.a.call("preview", self.choice)["ticket"]
        restarted = Service(self.a.store.directory)

        def commit(instance):
            try:
                return instance.call("confirm", {"ticket": ticket})["id"]
            except Invalid:
                return None

        with ThreadPoolExecutor(4) as pool:
            results = list(pool.map(commit, [self.a, restarted] * 2))
        self.assertEqual(sum(bool(value) for value in results), 1)
        self.assertEqual(len(restarted.store.entries()), 1)
        self.assertIsNone(commit(self.b))
        self.assertEqual(self.b.store.entries(), [])

    def test_blind_index_pages_use_first_record_without_results(self):
        first = save(self.a, "journal.choice", **self.choice["data"], materials="第一份公告")
        second = save(self.a, "journal.choice", stage="order", words="后来的决定", assets=["云岛"])
        save(self.a, "journal.correction", **first, version=1, stage="intent", assets=["海港"], note="事后补正")
        save(self.a, "journal.review", **first, version=2, awareness="known", rethink="重新选择", conclusion="已知结果")
        page = read(self.a, "journal.blind", limit=1)
        self.assertEqual([row["id"] for row in page["entries"]], [second["id"]])
        last = read(self.a, "journal.blind", before=page["before"], limit=1)
        self.assertIsNone(last["before"])
        row, = last["entries"]
        self.assertEqual((row["id"], row["assets"]), (first["id"], ["风屿"]))
        self.assertEqual(set(row), {"id", "assets", "topics", "recorded_at", "occurred_at"})
        self.assertEqual(read(self.a, "journal.blind", **first)["materials"], "第一份公告")
        for invalid in ({"limit": True}, {"before": 0}, {"limit": 51}, {"before": 2**63}, {"stage": "hold"}):
            with self.assertRaises(Invalid):
                read(self.a, "journal.blind", **invalid)

    @patch("backend.service.utcnow", new=lambda: datetime(2026, 5, 1, tzinfo=timezone.utc))
    def test_skill_portfolio_examples_match_editor_calculation(self):
        md = Path(__file__).resolve().parents[1] / "skills" / "investment-research" / "actions.md"
        examples = dict(re.findall(r"^\| `portfolio\.([a-z]+)` \| `([^`]+)`", md.read_text(encoding="utf-8"), re.M))
        account = save(self.a, "portfolio.account", **json.loads(examples["account"]))["id"]
        asset = save(self.a, "portfolio.asset", **json.loads(examples["asset"]))["id"]

        def params(name):
            return json.loads(examples[name].replace('"A"', encode(asset)).replace('"C"', encode(account)))

        save(self.a, "portfolio.reconcile", **params("reconcile"))
        data = params("compare")
        result = read(self.a, "portfolio.compare", **data)
        self.assertEqual(result["cents"]["down"]["difference"], "19700")
        data["rows"][0]["sell"] = "100"
        self.assertEqual(read(self.a, "portfolio.compare", **data), result)
        data["rows"][0]["sell"] = True
        with self.assertRaises(Invalid):
            read(self.a, "portfolio.compare", **data)

    def test_private_http_identity_rotation_and_instances(self):
        one, two = (self.listen(private_server(s, 0)) for s in (self.a, self.b))
        key, actor = pair(self.a, one.server_port)
        other, user = pair(self.b, two.server_port, "second")
        request = dict(actor=actor, action="journal.entries", data={})
        for node, token, owner in ((one, None, actor), (two, key, user), (one, key, user),
                                   (one, other, actor), (one, key, dict(actor, scope="group")),
                                   (one, key, dict(actor, bot="qq:second")), (one, key, None)):
            self.assertEqual(http(node, "/v1/read", dict(request, actor=owner), key=token)[0], 403)
        self.assertEqual(http(one, "/v1/read", request, key=key, headers={"Origin": one.origin})[0], 403)
        self.assertEqual(http(one, "/v1/read", request, key=key, headers={"Host": "localhost"})[0], 403)
        self.assertEqual(http(one, "/v1/read", b"not JSON", key=key)[0], 400)
        self.assertEqual(http(one, "/v1/read", request, key=key)[1]["result"], {"entries": []})
        code, view = http(one, "/v1/preview", dict(self.choice, actor=actor), key=key)
        self.assertEqual(code, 200)
        ticket = view["result"]["ticket"]
        self.assertEqual(http(two, "/v1/confirm", dict(actor=user, ticket=ticket), key=other)[0], 400)
        self.assertEqual(http(one, "/v1/confirm", dict(actor=actor, ticket=ticket), key=key)[0], 200)
        self.assertEqual(http(one, "/v1/confirm", dict(actor=actor, ticket=ticket), key=key)[0], 400)
        self.assertEqual(len(self.a.store.entries()), 1)
        self.assertFalse(self.b.store.entries())
        next_key, _ = pair(self.a, one.server_port)
        self.assertEqual(http(one, "/v1/read", request, key=key)[0], 403)
        self.assertEqual(http(one, "/v1/read", request, key=next_key)[0], 200)
        self.a.revoke()
        self.assertEqual(http(one, "/v1/read", request, key=next_key)[0], 403)
        self.assertFalse((self.a.store.directory / "client.json").exists())

    def test_public_listener_whitelist_withdraw_and_static_export(self):
        one, two = (self.listen(public_server(s.public, 0)) for s in (self.a, self.b))
        self.assertEqual(http(one, "/summary.json"), (200, {"mode": "off"}))
        save(self.a, "journal.choice", **self.choice["data"])
        draft = dict(version=0, mode="notes", notes=[dict(date="2024-01-01", kind="research",
                                                          title="项目进展", summary="设备如期到港。")])
        view = self.a.call("preview", dict(action="publication.publish", data=draft))
        self.assertEqual(http(one, "/summary.json")[1]["mode"], "off")
        self.a.call("confirm", {"ticket": view["ticket"]})
        response = http(one, "/summary.json")[1]
        self.assertEqual(response, view["effect"]["snapshot"])
        self.assertNotIn("想再等等", encode(response))
        self.assertEqual(http(two, "/summary.json")[1]["mode"], "off")
        for name in (*ASSETS, ""):
            self.assertEqual(http(one, "/" + name)[0], 200)
        for path in ("/v1/read", "/api/export", "/client.json", "/journal.sqlite3", "/export.py", "/summary.json?extra=1"):
            self.assertEqual(http(one, path)[0], 404)
            self.assertEqual(http(one, path, {})[0], 405)
        dest = self.root / "snapshot"
        export(response, dest)
        self.assertEqual({p.name for p in dest.iterdir()}, {*ASSETS, "summary.json"})
        self.assertEqual(decode((dest / "summary.json").read_bytes()), response)
        save(self.a, "publication.withdraw", version=1)
        self.assertEqual(http(one, "/summary.json"), (200, {"mode": "off"}))

    def test_failure_isolation_and_delivery_receipt(self):
        key, actor = pair(self.a)
        save(self.a, "journal.choice", **self.choice["data"], check_date="2023-01-01")
        self.assertEqual(self.a.tick()["watch"]["result"]["queued"], 0)
        save(self.a, "watch.notify", enabled=True)
        with patch("backend.feeds.collect", side_effect=OSError("private source name")):
            result = self.a.tick()
        self.assertFalse(result["feeds"]["ok"])
        self.assertNotIn("private source name", encode(read(self.a, "system.status")))
        self.assertTrue(result["valuation"]["ok"])
        self.assertEqual(result["watch"]["result"]["queued"], 1)
        restarted = Service(self.a.store.directory)
        self.assertEqual(restarted.tick()["watch"]["result"]["queued"], 0)
        notice, = restarted.call("pending", dict(actor=actor), auth=key)["items"]
        self.assertNotIn("想再等等", notice["text"])
        restarted.call("delivered", dict(actor=actor, id=notice["id"]), auth=key)
        self.assertFalse(self.a.call("pending", dict(actor=actor), auth=key)["items"])
        self.assertFalse(read(self.b, "watch.list")["enabled"])

    def test_withdrawal_depends_only_on_current_public_version(self):
        news = dict(mode="notes", notes=[dict(date="2024-01-01", kind="review", title="项目", summary="通过验收。")])
        save(self.a, "publication.publish", version=0, **news)

        def draft(version):
            view = self.a.call("preview", dict(action="publication.withdraw", data={"version": version}))
            return {"ticket": view["ticket"]}

        obsolete = draft(1)
        save(self.a, "publication.publish", version=1, **news)
        with self.assertRaisesRegex(Invalid, "公开版号"):
            self.a.call("confirm", obsolete)
        valid = draft(2)
        save(self.a, "journal.choice", **self.choice["data"])
        with closing(self.a.store.connect()) as db, db:
            db.execute("UPDATE instance SET prices = prices + 1")
        self.a.call("confirm", valid)
        self.assertEqual(self.a.public(), {"mode": "off"})

    def test_no_schema_change_on_wrong_version_or_legacy_start(self):
        old = Journal(self.root / "earlier")
        for book in (old, self.a.store):
            with closing(book.connect()) as db, db:
                db.execute("DROP INDEX timeline")
                if book is not old:
                    db.execute("UPDATE instance SET version=20")
            before = book.path.read_bytes()
            with self.assertRaises(Invalid):
                Service(book.directory)
            self.assertEqual(book.path.read_bytes(), before)

    def test_copy_legacy_and_restore_without_permissions(self):
        old = Journal(self.root / "legacy")
        first = old.change("choice", self.choice["data"])
        expected = old.path.read_bytes()
        upgraded = Service(self.root / "upgrade", create=True, source=old.directory)
        self.assertEqual(old.path.read_bytes(), expected)
        self.assertEqual(read(upgraded, "journal.get", **first)["events"], old.entries()[0]["events"])
        key, actor = pair(upgraded)
        save(upgraded, "watch.notify", enabled=True)
        save(upgraded, "publication.publish", version=0, mode="notes", notes=[
            dict(kind="strategy", date="2024-01-01", title="规则", summary="留出现金。")])
        ticket = upgraded.call("preview", self.choice)["ticket"]
        backup = copy_store(upgraded.store.directory, self.root / "backup")
        with self.assertRaises(Invalid):
            copy_store(old.directory, backup)
        self.assertEqual([p.name for p in backup.iterdir()], ["journal.sqlite3"])
        preserved = (backup / "journal.sqlite3").read_bytes()
        for launch in (Journal, Service):
            with self.assertRaisesRegex(Invalid, "备份"):
                launch(backup)
        restored = Service(self.root / "restore", create=True, source=backup)
        self.assertEqual((backup / "journal.sqlite3").read_bytes(), preserved)
        self.assertEqual(Service(restored.store.directory).public(), {"mode": "off"})
        self.assertEqual(restored.store.entries(), old.entries())
        self.assertFalse(read(restored, "system.status")["paired"])
        self.assertFalse(read(restored, "watch.list")["enabled"])
        self.assertEqual(restored.public(), {"mode": "off"})
        with self.assertRaises(Denied):
            restored.call("read", dict(action="system.status", data={}, actor=actor), auth=key)
        with self.assertRaises(Invalid):
            restored.call("confirm", {"ticket": ticket})
        self.assertEqual(upgraded.public()["mode"], "notes")
        self.assertTrue(read(upgraded, "watch.list")["enabled"])
        self.assertEqual(old.path.read_bytes(), expected)

    def test_complete_fictional_week(self):
        result, lesson = exercise(self.a)
        self.assertEqual((result["决定数"], result["成交份额"], result["复盘完成数"], result["条件命中次数"]), (1, 500, 1, 1))
        self.assertEqual(result["区间回撤基点"], {"账户": 472, "持有": 566})
        self.assertEqual(result["相对持有少亏"], "97.00")
        self.assertEqual(result["回测共同样本日"], 3)
        accounts = read(self.a, "portfolio.state")["accounts"]
        self.assertEqual([bool(a.get("automatic_hold")) for a in accounts], [False, True])
        after = self.a.tick()
        self.assertEqual(after["feeds"]["result"]["duplicates"], 3)
        self.assertEqual(after["watch"]["result"], {"triggered": 0, "queued": 0})
        self.assertEqual(after["valuation"]["result"], {"count": 2, "missing": 0})
        public = self.a.public()
        self.assertEqual(public["portfolio"]["weights"], {"stock": 36, "etf": 9, "cash": 55})
        for private in (lesson["account"], "DEMO01", "10017", "海风练习", "潮汐风电", "available", "quantity"):
            self.assertNotIn(private, encode(public))
        choice, = self.a.store.entries()
        self.assertEqual(choice["events"][0]["research"][0]["version"], 1)
        self.assertNotIn("words", read(self.a, "journal.blind", id=choice["id"]))
        with self.assertRaises(Invalid):
            self.a.store.change("delete", dict(id=choice["id"], version=2, confirm="删除"))
        self.assertEqual(self.b.public(), {"mode": "off"})

    def test_service_process_stops_and_restarts(self):
        command = [sys.executable, "-B", "-m", "backend", "serve", "--data-dir", str(self.a.store.directory),
                   "--port", "0", "--interval", "1"]
        for _ in range(2):
            with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as process:
                try:
                    url = process.stdout.readline().split()[1]
                    self.assertTrue(url.startswith("http://127.0.0.1:"))
                    port = int(url.rsplit(":", 1)[-1])
                    key, actor = pair(self.a, port)
                    request = dict(action="system.status", data={}, actor=actor)
                    with closing(HTTPConnection("127.0.0.1", port, timeout=5)) as client:
                        client.request("POST", "/v1/read", encode(request).encode(),
                                       {"Authorization": "Bearer " + key, "Content-Type": "application/json"})
                        self.assertTrue(decode(client.getresponse().read())["ok"])
                finally:
                    process.terminate()
                    try:
                        process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        process.kill()
                self.assertEqual(process.returncode, 0, process.stderr.read())
        self.assertIn("watch", read(self.a, "system.status")["jobs"])
