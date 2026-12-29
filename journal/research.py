"""本机研究簿。由手记在同一事务里检查版本、取用快照和写入。"""

from datetime import date, datetime, timezone
import json
import re
import secrets

from .store import Invalid


TOPIC = {
    "judgment": "我的判断", "evidence": "支持证据", "counter": "反例",
    "invalidation": "失效条件", "check_date": "复查日期",
}
RULE = {
    "statement": "个人规则", "reason": "缘由", "counter": "反例与例外", "test": "如何验证",
}
STALE = "研究主题或规则已变化。请刷新后重新核对版本。"


def setup(db):
    # usable 指向本次写入后仍可引用的版本。提出新方案时保留旧指向。
    db.execute("""CREATE TABLE IF NOT EXISTS research_versions (
        seq INTEGER PRIMARY KEY, item TEXT NOT NULL, version INTEGER NOT NULL,
        usable INTEGER, body TEXT NOT NULL, UNIQUE(item, version)
    )""")


def _heads(db, key=None, *, selectable=False):
    """每条记录只读最新版与可引用版，后者不携带后来提案的任何字段。"""
    where = "" if key is None else "WHERE item = ?"
    # 手记按启用次序排列，保存提案时连现行规则的顺序也不改变。
    order = "u.seq" if selectable else "h.seq"
    rows = db.execute(f"""
        SELECT h.body, u.body FROM research_versions h
        LEFT JOIN research_versions u ON u.item = h.item AND u.version = h.usable
        WHERE h.seq IN (SELECT MAX(seq) FROM research_versions {where} GROUP BY item)
        ORDER BY {order} DESC
    """, () if key is None else (key,))
    for latest, usable in rows:
        head = json.loads(latest)
        current = head if latest == usable else (json.loads(usable) if usable else None)
        yield head, current


def _get(db, data):
    key, version = data.get("id"), data.get("version")
    if (not isinstance(key, str) or not re.fullmatch("[0-9a-f]{32}", key)
            or type(version) is not int or version < 1):
        raise Invalid("请选择已有研究主题或规则及其版本。")
    result = next(_heads(db, key), None)
    if not result:
        raise Invalid(STALE)
    return result


def bind(db, refs):
    """核实新手记选中的版本。回看旧手记直接读当时保存的快照。"""
    if not isinstance(refs, list) or len(refs) > 10:
        raise Invalid("一笔手记最多引用 10 项研究主题和规则。")
    snapshots, seen = [], set()
    for ref in refs:
        if not isinstance(ref, dict) or ref.keys() != {"kind", "id", "version"}:
            raise Invalid("请检查研究主题和规则的引用。")
        _, current = _get(db, ref)
        if not current or any(current[k] != ref[k] for k in ref):
            raise Invalid(STALE)
        if current["id"] in seen:
            raise Invalid("同一主题或规则只能引用一次。")
        seen.add(current["id"])
        snapshots.append(current)
    return snapshots


def dump(db):
    """完整导出，包括尚未启用的提案和已经停用的规则。"""
    groups = {"topics": {}, "rules": {}}
    for key, body in db.execute("SELECT item, body FROM research_versions ORDER BY seq"):
        entry = json.loads(body)
        groups[entry["kind"] + "s"].setdefault(key, {"id": key, "versions": []})["versions"].append(entry)
    return {kind: list(items.values()) for kind, items in groups.items()}


def _text(data, name, limit=4000):
    value = data.get(name, "")
    if (not isinstance(value, str) or len(value) > limit or "\x00" in value
            or re.search(r"[\ud800-\udfff]", value)):
        raise Invalid(f"请使用不超过 {limit} 字的文字。")
    return value if value.strip() else ""


def _content(data, fields):
    if data.keys() - fields.keys() - {"id", "version", "title"}:
        raise Invalid("研究记录包含不支持的字段。")
    title = _text(data, "title", 80).strip()
    if not title or len(title.splitlines()) != 1:
        raise Invalid("请用一行写下标题。")
    values = {name: _text(data, name) for name in fields}
    if not (values.get("judgment") or values.get("statement")):
        raise Invalid("请填写判断或规则正文。")
    day = values.get("check_date")
    try:
        if day and date.fromisoformat(day).isoformat() != day:
            raise ValueError
    except ValueError:
        raise Invalid("请检查复查日期。") from None
    summary = "\n".join(f"{label}　{values[k]}" for k, label in fields.items() if values[k])
    return {"title": title, **values, "summary": summary}


def handle(db, action, data, now=None):
    if not isinstance(data, dict):
        raise Invalid("请检查研究记录。")
    if action in ("list", "state") and not data:
        result = {"topics": [], "rules": []}
        for latest, usable in _heads(db, selectable=action == "state"):
            if action == "state":
                if usable:
                    result[usable["kind"] + "s"].append(usable)
            elif latest["kind"] == "topic":
                result["topics"].append(latest)
            else:
                result["rules"].append({"latest": latest, "active": usable})
        return result
    if action not in ("topic", "propose", "activate", "disable", "history"):
        raise Invalid("请检查研究簿操作或参数。")

    kind = "topic" if action == "topic" else "rule"
    if action in ("topic", "propose") and not data.keys() & {"id", "version"}:
        key, version, active = secrets.token_hex(16), 1, None
    else:
        latest, active = _get(db, data)
        if data["version"] != latest["version"]:
            raise Invalid(STALE)
        key, version = latest["id"], latest["version"] + 1
        if action == "history" and data.keys() == {"id", "version"}:
            rows = db.execute("SELECT body FROM research_versions WHERE item=? ORDER BY version", (key,))
            return {"id": key, "versions": [json.loads(body) for body, in rows]}
        if latest["kind"] != kind or action == "history":
            raise Invalid("请检查研究记录的类型和操作。")

    if action in ("topic", "propose"):
        item = _content(data, TOPIC if kind == "topic" else RULE)
        usable = version if kind == "topic" else (active["version"] if active else None)
    else:
        enable = action == "activate"
        word = "启用" if enable else "停用"
        if data.keys() != {"id", "version", "confirm"} or data["confirm"] != word:
            raise Invalid(f"请明确确认{word}规则。")
        if enable and latest["action"] != "propose":
            raise Invalid("只有最新的待确认提案可以启用。")
        if not enable and not active:
            raise Invalid("没有正在使用的规则可供停用。")
        # 只复制用户刚核对过的已存版本，确认请求不能改写正文或指定时间。
        source = latest if enable else active
        item = {**source, "from_version": source["version"]}
        usable = version if enable else None

    item.update(kind=kind, id=key, version=version, action=action,
                recorded_at=(now or datetime.now(timezone.utc)).isoformat())
    db.execute("INSERT INTO research_versions(item, version, usable, body) VALUES (?, ?, ?, ?)",
               (key, version, usable, json.dumps(item, ensure_ascii=False)))
    return {"id": key, "version": version}
