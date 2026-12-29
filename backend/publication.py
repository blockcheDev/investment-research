"""本人确认后整版替换公开副本。事务和预演确认均由调用方管理。"""

from datetime import datetime
import json
import re

from frontend.export import GROUPS, MODES, parse, validate
from journal import portfolio
from journal.store import Invalid


READS = frozenset({"state"})
WRITES = frozenset({"publish", "withdraw"})


def setup(db):
    db.execute("""CREATE TABLE IF NOT EXISTS publication_snapshot (
        slot INTEGER PRIMARY KEY CHECK (slot = 1), version INTEGER NOT NULL, body TEXT NOT NULL
    )""")


def _current(db):
    row = db.execute("SELECT version, body FROM publication_snapshot WHERE slot = 1").fetchone()
    if not row:
        return 0, {"mode": "off"}
    version, body = row
    try:
        return version, validate(parse(body))
    except (TypeError, ValueError, RecursionError):
        # 旧格式、损坏或意外多出的字段一律停显。允许本人重新发布或撤下。
        return version, {"mode": "off"}


def snapshot(db):
    """只读独立副本。这里不能重算估值、拼接研究记录或附加内部版号。"""
    return _current(db)[1]


def _result(version, summary):
    warnings = []
    if "notes" in summary:
        warnings.append("任何访客都可保存公开文字，请逐句核对身份、账户和私人资料。")
        if any(c.isnumeric() for n in summary["notes"] for c in n["title"] + n["summary"]):
            warnings.append("公开文字含数字，请检查是否能结合其他信息反推金额或份额。")
    if "portfolio" in summary:
        warnings.append("比例按整百分比近似展示。外部信息和多次发布仍可能透露资产变化。")
    return {"version": version, "snapshot": summary, "warnings": warnings}


def _basis_points(value):
    if type(value) is str and re.fullmatch(r"[0-9]{1,3}\.[0-9]{2}", value):
        points = int(value.replace(".", ""))
        if points <= 10000:
            return points
    raise Invalid("估值比例缺失或无效。")


def _round(points):
    # 先按大类合并，再按最大余数法分配不足一个百分点的余数。
    if sum(points.values()) != 10000:
        raise Invalid("估值比例合计不完整。")
    shown = {key: points[key] // 100 for key in GROUPS}
    order = sorted(GROUPS, key=lambda key: points[key] % 100, reverse=True)
    for key in order[:100 - sum(shown.values())]:
        shown[key] += 1
    return shown


def _day(instant):
    return instant.astimezone(portfolio.EAST).date().isoformat()


def _allocation(db, source, now):
    if (type(source) is not dict or source.keys() != {"account_id", "version"}
            or type(source["version"]) is not int):
        raise Invalid("请明确选择一个已核对的账户和版本。")
    account = portfolio._account(db, source["account_id"])
    if account["version"] != source["version"] or not account["version"]:
        raise Invalid("账户版本已变或尚未核对，请刷新。")

    from .analysis import weights

    estimate = weights(db, account["id"], now)
    if not estimate or estimate.get("version") != account["version"]:
        raise Invalid("缺少同版完整估值，无法公开组合比例。")
    remaining = {p["asset_id"] for p in account["positions"]}
    points = {"stock": 0, "etf": 0, "cash": _basis_points(estimate.get("cash_percent"))}
    for item in estimate["weights"]:
        key, kind = item["asset_id"], item["kind"]
        if key not in remaining or kind not in ("stock", "etf"):
            raise Invalid("估值与已核对持仓不一致。")
        remaining.remove(key)
        points[kind] += _basis_points(item.get("percent"))
    if remaining:
        raise Invalid("估值没有覆盖全部持仓。")
    held = portfolio._instant(estimate.get("positions_as_of"), now)
    quote = None
    if account["positions"]:
        quote = portfolio._instant(estimate.get("quote_as_of"), now, "行情时点")
    return {"weights": _round(points), "positions_on": _day(held),
            "quoted_on": _day(quote) if quote else None, "conditional": estimate["conditional"]}


def _publish(db, data, now):
    mode = data.get("mode")
    if (mode not in ("notes", "ratio", "both") or data.keys() != {"version", "mode", *MODES[mode]}):
        raise Invalid("请明确选择公开模式，并只填写该模式对应的字段。")
    body = {"mode": mode, "published_on": _day(now)}
    if "portfolio" in data:
        body["portfolio"] = _allocation(db, data["portfolio"], now)
    if "notes" in data:
        # 公开稿由本人单独提供，不接受原始对象、引用标识或自动读取的私有文字。
        body["notes"] = data["notes"]
    try:
        return validate(body)
    except ValueError as exc:
        raise Invalid(str(exc)) from None


def handle(db, action, data, now: datetime):
    if type(data) is not dict or type(action) is not str or action not in READS | WRITES:
        raise Invalid("请检查公开操作及参数。")
    version, current = _current(db)
    if action == "state":
        if data:
            raise Invalid("查询公开状态无需参数。")
        return _result(version, current)
    if type(data.get("version")) is not int or data["version"] != version:
        raise Invalid("公开版号已变化，请查看当前内容后重新预览。")
    if action == "withdraw":
        if data.keys() != {"version"} or not version:
            raise Invalid("请核对要撤下的公开版本。")
        body = {"mode": "off"}
    else:
        body = _publish(db, data, now)
    db.execute("""INSERT INTO publication_snapshot VALUES (1, ?, ?)
                  ON CONFLICT(slot) DO UPDATE SET version=excluded.version, body=excluded.body""",
               (version + 1, json.dumps(body, ensure_ascii=False, allow_nan=False)))
    result = _result(version + 1, body)
    if action == "withdraw":
        result["warnings"].append("撤下后请同步更新静态站点副本。访客已经保存的内容无法收回。")
    return result
