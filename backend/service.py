"""实例的操作边界。只读、试写、本人确认和定时任务均走短事务。"""

from datetime import timedelta
from hashlib import sha256
import hmac
import json
import re
import secrets

from journal import portfolio, research
from journal.store import Invalid, Journal, private_directory

from . import analysis, execution, feeds, market, publication, study, watch
from .common import copy_store, encode, source_file, transaction, utcnow, writable_file


class Denied(Invalid):
    """客户端统一收到同一种拒绝响应。"""


MODULES = {m.__name__.split('.')[-1]: m for m in (market, execution, analysis, study, watch, publication)}
READS = {"system.status", "system.catalog", "journal.entries", "journal.get", "journal.blind",
         "portfolio.state", "portfolio.history", "portfolio.compare",
         "research.list", "research.state", "research.history"}
WRITES = {"journal.choice", "journal.correction", "journal.review", "portfolio.asset", "portfolio.close",
          "portfolio.account", "portfolio.reconcile", "research.topic", "research.propose",
          "research.activate", "research.disable"}
for area, module in MODULES.items():
    READS.update(f"{area}.{name}" for name in module.READS)
    WRITES.update(f"{area}.{name}" for name in module.WRITES)


def _setup(db):
    for module in MODULES.values():
        module.setup(db)
    db.execute("""CREATE TABLE IF NOT EXISTS instance (
        id INTEGER PRIMARY KEY CHECK(id=1), version INTEGER NOT NULL, revision INTEGER NOT NULL,
        prices INTEGER NOT NULL, alerts INTEGER NOT NULL)""")
    db.execute("INSERT OR IGNORE INTO instance VALUES (1,1,0,0,0)")
    db.execute("""CREATE TABLE IF NOT EXISTS access_grant (
        id INTEGER PRIMARY KEY CHECK(id=1), bot TEXT NOT NULL, peer TEXT NOT NULL, digest TEXT NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS pending_changes (
        ticket TEXT PRIMARY KEY, channel TEXT NOT NULL, action TEXT NOT NULL, data TEXT NOT NULL,
        revision TEXT NOT NULL, snapshot TEXT, expires REAL NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS operations (
        seq INTEGER PRIMARY KEY, recorded_at TEXT NOT NULL, channel TEXT NOT NULL, action TEXT NOT NULL)""")
    db.execute("CREATE TABLE IF NOT EXISTS jobs (name TEXT PRIMARY KEY, at TEXT, ok INTEGER, result TEXT)")
    # 覆盖另一个本机编辑进程。采集心跳与每日统计不使无关预览失效。
    for field, tables in {
        "revision": ("events", "portfolio_accounts", "portfolio_assets", "portfolio_history", "research_versions"),
        "prices": ("market_rows",), "alerts": ("watch_rules", "watch_inbox"),
    }.items():
        for table in tables:
            for operation in ("INSERT", "UPDATE", "DELETE"):
                db.execute(f"""CREATE TRIGGER IF NOT EXISTS changed_{table}_{operation}
                            AFTER {operation} ON {table} BEGIN
                            UPDATE instance SET {field}={field}+1 WHERE id=1; END""")


def _revision(db, action):
    # 撤下只依赖 publication.handle 再次核对的公开版号。新行情和私有编辑不能阻碍撤下。
    if action == "publication.withdraw":
        return encode([])
    version, prices, alerts = db.execute("SELECT revision,prices,alerts FROM instance").fetchone()
    return encode([version, prices if action.startswith(("market.", "publication.", "analysis.", "study.")) else 0,
                   alerts if action.startswith("watch.") else 0])


def _audit(db, now, channel, action):
    db.execute("INSERT INTO operations(recorded_at, channel, action) VALUES(?,?,?)",
               (now.isoformat(), channel, action))


def _entry(db, data):
    if set(data) != {"id"} or not isinstance(data["id"], str):
        raise Invalid("请指定一笔已有手记。")
    rows = [json.loads(row[0]) for row in db.execute(
        "SELECT body FROM events WHERE entry=? ORDER BY seq", (data["id"],))]
    if not rows:
        raise Invalid("找不到该手记。")
    return {"id": data["id"], "events": rows, "version": len(rows)}


def _blind_index(db, data):
    limit = data.get("limit", 20)
    before = data.get("before", 2**63 - 1)
    if (data.keys() - {"limit", "before"} or type(limit) is not int or not 1 <= limit <= 50
            or type(before) is not int or not 1 <= before < 2**63):
        raise Invalid("请使用上一页的游标，每次查看 1 至 50 条。")
    rows = db.execute("""SELECT seq,entry,body FROM events AS first
                         WHERE seq < ? AND seq=(SELECT min(seq) FROM events WHERE entry=first.entry)
                         ORDER BY seq DESC LIMIT ?""", (before, limit + 1)).fetchall()
    entries = []
    for _, key, body in rows[:limit]:
        first = json.loads(body)
        fields = ("occurred_at", "recorded_at", "assets", "topics", "instruments")
        entries.append({"id": key, **{field: first[field] for field in fields if field in first}})
    return {"entries": entries, "before": rows[limit - 1][0] if len(rows) > limit else None}


def _research_current(db, data):
    if "id" not in data:
        return None
    old = research.handle(db, "history", {key: data.get(key) for key in ("id", "version")})
    return old["versions"][-1]


def _status(db):
    return {
        "paired": bool(db.execute("SELECT 1 FROM access_grant").fetchone()),
        "revision": db.execute("SELECT revision FROM instance").fetchone()[0],
        "jobs": {name: {"at": at, "ok": bool(ok), "result": json.loads(result)}
                 for name, at, ok, result in db.execute("SELECT * FROM jobs ORDER BY name")},
        "recent": [dict(at=at, channel=channel, action=action) for at, channel, action in db.execute(
            "SELECT recorded_at,channel,action FROM operations ORDER BY seq DESC LIMIT 20")]}


def _authorize(db, auth, actor):
    if auth is None:
        # 仅本机 Python 调用可省略凭据。HTTP 入口永远传入字符串。
        return "local"
    row = db.execute("SELECT bot,peer,digest FROM access_grant WHERE id=1").fetchone()
    if (not row or not isinstance(auth, str) or not auth.isascii()
            or not hmac.compare_digest(row[2], sha256(auth.encode()).hexdigest())
            or actor != {"bot": row[0], "peer": row[1], "scope": "private"}):
        raise Denied("仅已绑定的本人私聊可访问。")
    return "qq"


class Service:
    def __init__(self, directory, *, create=False, source=None):
        if create:
            directory = private_directory(directory)
            if any(directory.iterdir()):
                raise Invalid("请为新实例选择空目录。旧手记可通过 --from-dir 复制升级。")
            if source is not None:
                copy_store(source, directory)
        else:
            source_file(directory)
        self.store = Journal(directory, require_instance=not create, restoring=create and source is not None)
        with transaction(self.store, write=True) as db:
            exists = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='instance'").fetchone()
            _setup(db)
            if create and exists:
                self._reset_access(db, utcnow())
                state = publication.handle(db, "state", {}, utcnow())
                if state["snapshot"]["mode"] != "off":
                    publication.handle(db, "withdraw", {"version": state["version"]}, utcnow())
                _audit(db, utcnow(), "local", "system.restore")
            if create and source is not None:
                db.execute("DROP TABLE instance_backup")

    def _reset_access(self, db, now):
        db.execute("DELETE FROM access_grant")
        db.execute("DELETE FROM pending_changes")
        watch.handle(db, "notify", {"enabled": False}, now)

    def pair(self, identity, port):
        if (set(identity) != {"bot", "peer"} or not 1 <= port <= 65535
                or any(not isinstance(x, str) for x in identity.values())
                or not re.fullmatch(r"qq:[A-Za-z0-9_-]{1,196}", identity["bot"])
                or not re.fullmatch(r"[A-Za-z0-9_-]{1,200}", identity["peer"])):
            raise Invalid("请按插件说明提供 bot、peer 和固定的后台端口。")
        key = secrets.token_urlsafe(32)
        client = dict(identity, url=f"http://127.0.0.1:{port}", token=key)
        with transaction(self.store, write=True) as db:
            now = utcnow()
            prior = db.execute("SELECT bot,peer FROM access_grant").fetchone()
            if prior and prior != (identity["bot"], identity["peer"]):
                raise Invalid("实例已绑定其他身份。更换使用者请新建独立实例。")
            self._reset_access(db, now)
            db.execute("INSERT INTO access_grant VALUES (1,?,?,?)",
                       (identity["bot"], identity["peer"], sha256(key.encode()).hexdigest()))
            writable_file(self.store.directory / "client.json", encode(client).encode())
            _audit(db, now, "local", "system.pair")

    def revoke(self):
        with transaction(self.store, write=True) as db:
            now = utcnow()
            self._reset_access(db, now)
            _audit(db, now, "local", "system.revoke")
            (self.store.directory / "client.json").unlink(missing_ok=True)

    def _run(self, db, action, data, now, preview=False):
        area, name = action.split(".", 1)
        if area == "system":
            if data:
                raise Invalid("此查询无需额外参数。")
            if name == "catalog":
                return {"read": sorted(READS), "preview": sorted(WRITES)}
            return _status(db)
        if area == "journal":
            if name == "entries":
                if data:
                    raise Invalid("手记列表无需参数。")
                return {"entries": self.store._entries(db)}
            if name == "blind" and "id" not in data:
                return _blind_index(db, data)
            if name in ("get", "blind"):
                row = _entry(db, data)
                if name == "get":
                    return row
                item = row["events"][0]
                return {k: item[k] for k in ("occurred_at", "recorded_at", "assets", "topics", "instruments",
                                             "materials", "research") if k in item}
            result = self.store.change_in(db, name, data, now=now)
            if preview:
                row = _entry(db, result)
                return {"previous_events": row["version"] - 1, "append": row["events"][-1]}
            return result
        if area == "portfolio":
            if name != "reconcile":
                return portfolio.handle(db, name, data, now)
            check = portfolio.handle(db, "preview", data, now)
            if preview:
                return {k: v for k, v in check.items() if k not in ("token", "expires_at")}
            return portfolio.handle(db, "confirm", dict(data, token=check["token"], confirm="确认"), now)
        if area == "research":
            before = _research_current(db, data) if preview else None
            result = research.handle(db, name, data, now)
            if preview:
                return {"before": before, "after": _research_current(db, result)}
            return result
        if preview and area == "execution" and "account_id" in data:
            before = portfolio._account(db, data["account_id"])
            result = execution.handle(db, name, data, now)
            after = portfolio._account(db, data["account_id"])
            return {"result": result, "before": before, "after": after}
        return MODULES[area].handle(db, name, data, now)

    def call(self, mode, body, *, auth=None, now=None):
        """本机命令与插件共用预览。确认只接受票据，不接受替换后的动作或参数。"""
        with transaction(self.store, write=mode not in ("read", "pending")) as db:
            now = now or utcnow()
            request = body.copy()
            actor = request.pop("actor", None) if auth is not None else None
            channel = _authorize(db, auth, actor)
            if mode == "pending" and not request and channel == "qq":
                return watch.pending(db, now)
            if mode == "delivered" and set(request) == {"id"} and channel == "qq":
                return watch.delivered(db, request["id"], now)
            if mode in ("confirm", "cancel") and set(request) == {"ticket"}:
                return self._consume(db, channel, request["ticket"], mode, now)
            action, data = request.get("action"), request.get("data")
            if (mode not in ("read", "preview") or set(request) != {"action", "data"}
                    or not isinstance(action, str) or not isinstance(data, dict)
                    or action not in (READS if mode == "read" else WRITES)):
                raise Invalid("请按 system.catalog 中的查询或预览动作提供参数。")
            if mode == "read":
                return self._run(db, action, data, now)
            db.execute("DELETE FROM pending_changes WHERE expires<=?", (now.timestamp(),))
            if db.execute("SELECT count(*) FROM pending_changes").fetchone()[0] >= 128:
                raise Invalid("待确认项已满，请取消不用的预览或等它们过期。")
            original = encode(data)
            db.execute("SAVEPOINT simulate")
            effect = self._run(db, action, json.loads(original), now, preview=True)
            db.execute("ROLLBACK TO simulate")
            db.execute("RELEASE simulate")
            ticket = secrets.token_hex(12)
            expiry = now + timedelta(minutes=15)
            published = encode(effect["snapshot"]) if action.startswith("publication.") else None
            db.execute("INSERT INTO pending_changes VALUES(?,?,?,?,?,?,?)",
                       (ticket, channel, action, original, _revision(db, action), published, expiry.timestamp()))
            return {"ticket": ticket, "action": action, "data": data, "effect": effect, "expires_at": expiry.isoformat()}

    def _consume(self, db, channel, ticket, mode, now):
        if not isinstance(ticket, str) or not re.fullmatch("[0-9a-f]{24}", ticket):
            raise Invalid("请核对预览编号。")
        row = db.execute("""SELECT action,data,revision,snapshot FROM pending_changes
                            WHERE ticket=? AND channel=? AND expires>?""", (ticket, channel, now.timestamp())).fetchone()
        if not row:
            raise Invalid("预览不存在、已过期或已经处理。")
        db.execute("DELETE FROM pending_changes WHERE ticket=?", (ticket,))
        if mode == "cancel":
            return {"cancelled": True}
        action, data, revision, snapshot = row
        if revision != _revision(db, action):
            raise Invalid("预览后记录已变，请重新核对差异。")
        result = self._run(db, action, json.loads(data), now)
        if snapshot and json.loads(snapshot) != result["snapshot"]:
            raise Invalid("公开摘要与预览不一致，请重新预览。")
        db.execute("UPDATE instance SET revision=revision+1 WHERE id=1")
        _audit(db, now, channel, action)
        return result

    def tick(self, now=None):
        """网络等待期间不持有账簿写锁。单个来源或计算阶段失败不阻塞复查。"""
        report = {}
        for name, task in (("feeds", feeds.collect), ("valuation", analysis.snapshot_all), ("watch", watch.check)):
            instant = now or utcnow()
            try:
                if name == "feeds":
                    outcome = task(self.store, instant) if now else task(self.store, instant, clock=utcnow)
                else:
                    with transaction(self.store, write=True) as db:
                        outcome = task(db, instant)
                ok = name != "feeds" or not (outcome.get("failed") or outcome.get("config_errors"))
            except Exception:
                # 外部错误可能含路径、URL 或原文。只公开阶段状态，在下轮重试。
                ok, outcome = False, {"error": "本阶段未完成，请核对配置和数据。"}
            with transaction(self.store, write=True) as db:
                db.execute("INSERT OR REPLACE INTO jobs VALUES (?,?,?,?)", (name, instant.isoformat(), ok, encode(outcome)))
            report[name] = {"ok": ok, "result": outcome}
        with transaction(self.store, write=True) as db:
            db.execute("DELETE FROM pending_changes WHERE expires<=?", ((now or utcnow()).timestamp(),))
        return report

    def public(self):
        with transaction(self.store) as db:
            return publication.snapshot(db)
