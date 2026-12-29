"""按标的观察，按当前复查计划提醒。时钟和 SQLite 事务均由调用方提供。"""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
import re
import secrets

from journal.portfolio import EAST
from journal.store import Invalid

from . import market


READS = frozenset({"list", "due", "inbox"})
WRITES = frozenset({"add", "cancel", "notify", "ack"})
FIELDS = {
    "price": ("quote", "价格"), "pe_ttm": ("valuation", "滚动市盈率"), "pb": ("valuation", "市净率"),
    "revenue": ("report", "营业收入"), "net_profit": ("report", "净利润"),
    "operating_cash_flow": ("report", "经营活动现金流量净额"),
}
PERIODS = {"q1": "一季报", "half": "半年报", "q3": "三季报", "annual": "年报"}
ASSET_LABELS = {"stock": "股票", "etf": "ETF", "index": "指数"}
DUE_LABELS = {"entry": "手记复盘", "topic": "研究主题复查", "sample": "试用样本评估"}
PENDING_LIMIT = 100


def setup(db):
    db.execute("""CREATE TABLE IF NOT EXISTS watch_rules (
        id TEXT PRIMARY KEY, asset_id TEXT NOT NULL REFERENCES portfolio_assets(id),
        field TEXT NOT NULL, op TEXT NOT NULL, value TEXT NOT NULL, max_age_hours INTEGER NOT NULL,
        expires_at TEXT NOT NULL, created_at TEXT NOT NULL, cancelled_at TEXT,
        triggered_at TEXT, evidence TEXT
    )""")
    db.execute("""CREATE INDEX IF NOT EXISTS watch_active ON watch_rules(expires_at)
                  WHERE cancelled_at IS NULL AND triggered_at IS NULL""")
    db.execute("""CREATE TABLE IF NOT EXISTS watch_settings (
        id INTEGER PRIMARY KEY CHECK(id = 1), enabled INTEGER NOT NULL CHECK(enabled IN (0, 1))
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS watch_inbox (
        id TEXT PRIMARY KEY, kind TEXT NOT NULL, subject_id TEXT NOT NULL, due_key TEXT NOT NULL,
        text TEXT NOT NULL, created_at TEXT NOT NULL, delivered_at TEXT, acked_at TEXT, suppressed_at TEXT,
        UNIQUE(kind, subject_id, due_key)
    )""")
    db.execute("""CREATE INDEX IF NOT EXISTS watch_pending ON watch_inbox(created_at)
                  WHERE delivered_at IS NULL AND acked_at IS NULL AND suppressed_at IS NULL""")


def _id(value):
    if not isinstance(value, str) or not re.fullmatch("[0-9a-f]{32}", value):
        raise Invalid("请核对标识。")
    return value


def _instant(value):
    if isinstance(value, str) and re.fullmatch(
        r"\d{4}-\d\d-\d\dT\d\d:\d\d(:\d\d(\.\d{1,6})?)?(Z|[+-]\d\d:[0-5]\d)", value, re.ASCII
    ):
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)
        except (ValueError, OverflowError):
            pass
    raise Invalid("请填写包含时区的有效时间。")


def _add(db, data, now):
    required = {"asset_id", "field", "op", "value", "expires_at"}
    if not required <= data.keys() <= required | {"max_age_hours"}:
        raise Invalid("请核对观察条件的字段。")
    key = _id(data["asset_id"])
    field, op, value = data["field"], data["op"], data["value"]
    if not isinstance(field, str) or field not in FIELDS or op not in ("gte", "lte"):
        raise Invalid("请核对观察指标和比较方向。")
    kind = FIELDS[field][0]
    precision = {"quote": (9, 4), "valuation": (9, 6), "report": (18, 4)}[kind]
    value = market._number(value, *precision, positive=kind == "quote")
    hours = data.get("max_age_hours", 24)
    if type(hours) is not int or not 1 <= hours <= 168:
        raise Invalid("数据时效须为 1 至 168 之间的整数小时。")
    expires = _instant(data["expires_at"])
    if expires <= now:
        raise Invalid("观察截止时间须晚于现在。")
    market.asset(db, key, kind, now)
    # 同一条件的等价十进制、时区写法也只保留一份。明确撤销后可重新设定。
    rows = db.execute("""SELECT id, value FROM watch_rules WHERE asset_id=? AND field=? AND op=?
                         AND expires_at=? AND max_age_hours=? AND cancelled_at IS NULL""",
                      (key, field, op, expires.isoformat(), hours))
    for old_id, old_value in rows:
        if Decimal(old_value) == Decimal(value):
            return {"id": old_id}
    rule = secrets.token_hex(16)
    db.execute("""INSERT INTO watch_rules(id,asset_id,field,op,value,max_age_hours,expires_at,created_at)
                  VALUES (?,?,?,?,?,?,?,?)""", (rule, key, field, op, value, hours, expires.isoformat(), now.isoformat()))
    return {"id": rule}


def _due(db, now):
    today = now.astimezone(EAST).date().isoformat()
    items = []
    # 先取每条时间线的最后一版。复盘清空日期或改到将来后，旧版不再到期。
    for kind, sql in (
        ("entry", """SELECT e.entry, h.version, e.body FROM events e JOIN
                   (SELECT MAX(seq) seq, COUNT(*) version FROM events GROUP BY entry) h USING(seq)"""),
        ("topic", """SELECT item, version, body FROM research_versions
                   WHERE seq IN (SELECT MAX(seq) FROM research_versions GROUP BY item)"""),
    ):
        for key, version, body in db.execute(sql):
            item = json.loads(body)
            if kind == "topic" and item["kind"] != "topic":
                continue
            day = item.get("check_date")
            if day and day <= today:
                items.append(dict(kind=kind, id=key, version=version, check_date=day))
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='study_samples'").fetchone():
        rows = db.execute("""SELECT id, entry_id, trial_id, due_at FROM study_samples
                             WHERE assessment IS NULL""")
        for key, entry, trial, stamp in rows:
            at = _instant(stamp)
            if at <= now:
                items.append(dict(kind="sample", id=key, entry_id=entry, trial_id=trial,
                                  due_at=at.isoformat(), check_date=at.astimezone(EAST).date().isoformat()))
    items.sort(key=lambda x: (x["check_date"], x.get("due_at", ""), x["kind"], x["id"]))
    return {"today": today, "items": items}


def _due_key(item):
    return item["kind"], item["id"], item.get("due_at", item["check_date"])


def _enabled(db):
    return db.execute("SELECT 1 FROM watch_settings WHERE id=1 AND enabled=1").fetchone() is not None


def _notify(db, enabled, now):
    if type(enabled) is not bool:
        raise Invalid("请明确开启或关闭提醒。")
    if _enabled(db) != enabled:
        db.execute("""INSERT INTO watch_settings VALUES (1,?)
                      ON CONFLICT(id) DO UPDATE SET enabled=excluded.enabled""", (enabled,))
    if not enabled:
        # 关闭、恢复副本都不得在下次开启后补发旧消息。保留去重记录和实际回执。
        db.execute("""UPDATE watch_inbox SET suppressed_at=? WHERE delivered_at IS NULL
                      AND acked_at IS NULL AND suppressed_at IS NULL""", (now.isoformat(),))
    return {"enabled": enabled}


def _fresh(record, hours, now):
    clock = "available_at" if record["kind"] == "report" else "as_of"
    return timedelta(0) <= now - _instant(record[clock]) <= timedelta(hours=hours)


def _rows(cursor):
    columns = [col[0] for col in cursor.description]
    return [dict(zip(columns, row)) for row in cursor]


def _rules(db, now, *, active_only=False):
    sql = """SELECT r.*, a.market, a.kind asset_kind, a.code, a.valid_from, a.valid_to FROM watch_rules r
             JOIN portfolio_assets a ON r.asset_id=a.id"""
    params = ()
    if active_only:
        sql += " WHERE cancelled_at IS NULL AND triggered_at IS NULL AND expires_at>?"
        params = (now.isoformat(),)
    today = now.astimezone(EAST).date().isoformat()
    cache = {}
    for rule in _rows(db.execute(sql + " ORDER BY r.rowid DESC", params)):
        if rule["evidence"]:
            rule["evidence"] = json.loads(rule["evidence"])
        if rule["cancelled_at"]:
            rule["status"] = "cancelled"
        elif rule["triggered_at"]:
            rule["status"] = "triggered"
        elif now >= _instant(rule["expires_at"]) or (rule["valid_to"] and today > rule["valid_to"]):
            rule["status"] = "expired"
        elif now < _instant(rule["created_at"]) or today < rule["valid_from"]:
            rule["status"] = "scheduled"
        else:
            rule["status"] = "active"
            field = rule["field"]
            lookup = rule["asset_id"], FIELDS[field][0]
            if lookup not in cache:
                cache[lookup] = market.latest(db, *lookup, now, recorded=True)
            latest = cache[lookup]
            if not latest or latest.get(field) is None:
                rule["condition"] = "missing"
            elif not _fresh(latest, rule["max_age_hours"], now):
                rule["condition"] = "stale"
            else:
                actual, target = Decimal(latest[field]), Decimal(rule["value"])
                met = actual >= target if rule["op"] == "gte" else actual <= target
                rule["condition"] = "met" if met else "unmet"
                rule["latest"] = {k: latest[k] for k in ("kind", "as_of", "available_at", "recorded_at",
                                                          "source", "session", "period", field) if k in latest}
        yield rule


def _enqueue(db, key, text, now):
    db.execute("""INSERT INTO watch_inbox(id,kind,subject_id,due_key,text,created_at)
                  VALUES (?,?,?,?,?,?)""", (secrets.token_hex(16), *key, text, now.isoformat()))


def _notice(rule, evidence):
    # 通知只用受限代码、数值、时间与固定标签。来源和研究原话留在实例内。
    field = rule["field"]
    op = "达到或高于" if rule["op"] == "gte" else "达到或低于"
    asset = f"{rule['market']} {ASSET_LABELS[rule['asset_kind']]} {rule['code']}"
    period = PERIODS.get(evidence.get("period"), "")
    stamp = _instant(evidence["as_of"]).astimezone(EAST).isoformat(sep=" ")
    return (f"{asset} 的{period}{FIELDS[field][1]}为 {evidence[field]}，"
            f"{op} {rule['value']}。数据时点 {stamp}。")


def check(db, now):
    """同一写事务内保存首次命中的依据和可选提醒。无变化时仅查询。"""
    now = market._utc(now)
    enabled = _enabled(db)
    triggered = queued = 0
    for rule in _rules(db, now, active_only=True):
        if rule.get("condition") != "met":
            continue
        evidence = rule["latest"]
        changed = db.execute("""UPDATE watch_rules SET triggered_at=?, evidence=? WHERE id=?
                                AND cancelled_at IS NULL AND triggered_at IS NULL""",
                             (now.isoformat(), json.dumps(evidence, ensure_ascii=False), rule["id"]))
        if not changed.rowcount:
            continue
        triggered += 1
        if enabled:
            _enqueue(db, ("rule", rule["id"], ""), _notice(rule, evidence), now)
            queued += 1
    if enabled:
        for item in _due(db, now)["items"]:
            key = _due_key(item)
            if db.execute("SELECT 1 FROM watch_inbox WHERE kind=? AND subject_id=? AND due_key=?", key).fetchone():
                continue
            text = f"{DUE_LABELS[item['kind']]}已到期。复查日 {item['check_date']}，编号 {item['id']}。"
            _enqueue(db, key, text, now)
            queued += 1
    return {"triggered": triggered, "queued": queued}


def pending(db, now):
    """只读取仍有效的待发消息。插件确认送达前可按相同标识重取。"""
    now = market._utc(now)
    items = []
    if not _enabled(db):
        return {"items": items}
    rows = db.execute("""SELECT i.id, i.text, i.kind, i.subject_id, i.due_key,
                                r.expires_at, r.cancelled_at, r.evidence, r.max_age_hours, a.valid_to
                         FROM watch_inbox i LEFT JOIN watch_rules r ON i.kind='rule' AND r.id=i.subject_id
                         LEFT JOIN portfolio_assets a ON a.id=r.asset_id
                         WHERE i.delivered_at IS NULL AND i.acked_at IS NULL AND i.suppressed_at IS NULL
                         AND i.created_at<=? ORDER BY i.created_at, i.rowid""", (now.isoformat(),))
    due = None
    today = now.astimezone(EAST).date().isoformat()
    for key, text, kind, subject, date, expires, cancelled, body, hours, end in rows:
        if kind == "rule":
            if (not expires or cancelled or now >= _instant(expires) or (end and end < today)
                    or not _fresh(json.loads(body), hours, now)):
                continue
        else:
            if due is None:
                due = {_due_key(item) for item in _due(db, now)["items"]}
            if (kind, subject, date) not in due:
                continue
        items.append({"id": key, "text": text})
        if len(items) >= PENDING_LIMIT:
            break
    return {"items": items}


def _mark(db, table, field, key, now):
    # 表名与字段只由本模块指定。重复确认保留首次时间。
    row = db.execute(f"SELECT {field} FROM {table} WHERE id=?", (_id(key),)).fetchone()
    if not row:
        raise Invalid("找不到该观察条件或提醒。")
    if not row[0]:
        db.execute(f"UPDATE {table} SET {field}=? WHERE id=?", (now.isoformat(), key))
    return {"id": key}


def delivered(db, id, now):
    return _mark(db, "watch_inbox", "delivered_at", id, market._utc(now))


def handle(db, action, data, now):
    now = market._utc(now)
    if not isinstance(data, dict):
        raise Invalid("请检查观察参数。")
    if action == "list" and not data:
        return {"enabled": _enabled(db), "rules": list(_rules(db, now))}
    if action == "due" and not data:
        return _due(db, now)
    if action == "inbox" and not data:
        rows = db.execute("SELECT * FROM watch_inbox ORDER BY rowid DESC")
        return {"enabled": _enabled(db), "items": _rows(rows)}
    if action == "add":
        return _add(db, data, now)
    if action == "notify" and data.keys() == {"enabled"}:
        return _notify(db, data["enabled"], now)
    if action == "cancel" and data.keys() == {"id"}:
        return _mark(db, "watch_rules", "cancelled_at", data["id"], now)
    if action == "ack" and data.keys() == {"id"}:
        return _mark(db, "watch_inbox", "acked_at", data["id"], now)
    raise Invalid("请检查观察操作和参数。")
