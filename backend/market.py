"""保留资料日期、公开可得时间和实际入库时间。所有操作共用调用方的事务。"""

from datetime import datetime, timezone
from decimal import Decimal
import json
import re

from journal import portfolio
from journal.store import Invalid


READS = {"quote", "latest", "history", "overlap", "sources"}
WRITES = {"ingest"}
KINDS = {
    "quote": ("stock", "etf", "index"),
    "valuation": ("stock", "etf", "index"),
    "report": ("stock",),
    "holdings": ("etf", "index"),
}
ADDRESS = {"asset_id", "market", "code", "asset_kind"}
META = ADDRESS | {"kind", "source", "as_of", "available_at"}
MAX_ROWS = 1000
MAX_COMPONENTS = 4000


def setup(db):
    from . import feeds

    db.execute("""CREATE INDEX IF NOT EXISTS market_asset_code
                  ON portfolio_assets(market, kind, code, valid_from)""")
    db.execute("""CREATE TABLE IF NOT EXISTS market_rows (
        id INTEGER PRIMARY KEY, asset_id TEXT NOT NULL REFERENCES portfolio_assets(id),
        kind TEXT NOT NULL, as_of TEXT NOT NULL, available_at TEXT NOT NULL,
        source TEXT NOT NULL, recorded_at TEXT NOT NULL, body TEXT NOT NULL,
        UNIQUE (asset_id, kind, as_of, available_at, source)
    )""")
    # 成分与主标的一样持久引用标的库，即使披露版本已被修订也不能误删。
    db.execute("""CREATE TABLE IF NOT EXISTS market_components (
        asset_id TEXT NOT NULL REFERENCES portfolio_assets(id),
        row_id INTEGER NOT NULL REFERENCES market_rows(id),
        PRIMARY KEY (asset_id, row_id)
    )""")
    feeds.setup(db)


def _fields(data, allowed):
    if not isinstance(data, dict) or data.keys() - allowed:
        raise Invalid("请检查行情操作的字段。")


def _utc(value):
    try:
        if isinstance(value, datetime) and value.utcoffset() is not None:
            result = value.astimezone(timezone.utc)
            result.astimezone(portfolio.EAST)
            return result
    except (ValueError, OverflowError):
        pass
    raise Invalid("请使用带时区且能换算到东八区的时间。")


def _day(instant):
    return instant.astimezone(portfolio.EAST).date().isoformat()


def _kind(value):
    if not isinstance(value, str) or value not in KINDS:
        raise Invalid("请指定行情、财报、估值或成分。")
    return value


def asset(db, asset_id, kind, at):
    """在标的生效区间内检查品种和市场。指数只提供研究数据。"""
    item, = portfolio.bind(db, [asset_id], _utc(at))
    if (item["market"] not in ("SH", "SZ", "BJ") or item["currency"] != "CNY"
            or item["kind"] not in KINDS[_kind(kind)]):
        raise Invalid("该市场、品种或币种暂不支持这类资料。")
    return item


def _resolve(db, row, kind, at):
    keys = ADDRESS & row.keys()
    if keys == {"asset_id"}:
        key = row["asset_id"]
    elif keys == {"market", "code", "asset_kind"}:
        market, code, category = (row[k] for k in ("market", "code", "asset_kind"))
        if (market not in ("SH", "SZ", "BJ") or category not in KINDS[kind]
                or not isinstance(code, str) or not re.fullmatch(r"[A-Z0-9][A-Z0-9.-]{0,19}", code)):
            raise Invalid("请检查资料的市场、代码和标的品种。")
        day = _day(at)
        found = db.execute("""SELECT id FROM portfolio_assets WHERE market=? AND code=? AND kind=?
                              AND valid_from<=? AND (valid_to IS NULL OR valid_to>=?)""",
                           (market, code, category, day, day)).fetchall()
        if len(found) != 1:
            raise Invalid("该时点找不到唯一有效的标的，请核对标的库。")
        key = found[0][0]
    else:
        raise Invalid("请提供标的标识，或同时提供市场、代码和品种。")
    return asset(db, key, kind, at)


def _number(value, width, places, *, positive=False):
    pattern = rf"-?[0-9]{{1,{width}}}(\.[0-9]{{1,{places}}})?"
    if (not isinstance(value, str) or not re.fullmatch(pattern, value)
            or positive and Decimal(value) <= 0):
        sign = "正" if positive else ""
        raise Invalid(f"请使用{sign}十进制数字字符串，最多 {width} 位整数、{places} 位小数。")
    return format(Decimal(value), "f")


def _percent(value):
    return format(value.normalize(), "f")


def _components(db, row, at):
    _fields(row, META | {"scope", "components"})
    parts = row.get("components")
    if (row.get("scope") not in ("full", "partial") or not isinstance(parts, list)
            or not 1 <= len(parts) <= MAX_COMPONENTS):
        raise Invalid("请注明披露范围并提供 1 到 4000 项成分。")
    weights = {}
    for part in parts:
        _fields(part, ADDRESS | {"weight"})
        stock = _resolve(db, part, "quote", at)
        if stock["kind"] != "stock" or stock["id"] in weights:
            raise Invalid("成分限不重复的股票。")
        weights[stock["id"]] = _number(part.get("weight"), 3, 6, positive=True)
    total = sum(map(Decimal, weights.values()))
    if total > 100:
        raise Invalid("成分权重按百分数录入，合计不能超过 100%。")
    return {"scope": row["scope"], "coverage_pct": _percent(total), "components": [
        {"asset_id": key, "weight": weights[key]} for key in sorted(weights)
    ]}


def _values(db, row, kind, at):
    if kind == "quote":
        _fields(row, META | {"price", "session"})
        session = row.get("session", "close")
        if session not in ("close", "intraday"):
            raise Invalid("请注明收盘或盘中报价。")
        return {"price": _number(row.get("price"), 9, 4, positive=True), "session": session}
    if kind == "holdings":
        return _components(db, row, at)
    if kind == "report":
        names = {"revenue", "net_profit", "operating_cash_flow"}
        _fields(row, META | names | {"period"})
        period = row.get("period", "annual")
        if period not in ("q1", "half", "q3", "annual"):
            raise Invalid("请检查报告期类别。")
        values, width, places = {"period": period}, 18, 4
    else:
        names = {"pe_ttm", "pb"}
        _fields(row, META | names)
        values, width, places = {}, 9, 6
    if not row.keys() & names:
        raise Invalid("请至少提供一项已知指标，未知项请省略。")
    for name in names & row.keys():
        values[name] = _number(row[name], width, places)
    return values


def _comparable(values):
    # 仅尾随零变化时保留首次写入的精度和实际入库时间。
    if "components" in values:
        return values["scope"], {p["asset_id"]: Decimal(p["weight"]) for p in values["components"]}
    return {k: v if k in ("period", "session") else Decimal(v) for k, v in values.items()}


def ingest(db, rows, now):
    """整批先核对再追加。相同来源的同一版本不能原地改写。"""
    now = _utc(now)
    if not isinstance(rows, list) or not 1 <= len(rows) <= MAX_ROWS:
        raise Invalid("每批请提供 1 到 1000 行资料。")
    additions = {}
    components = 0
    for row in rows:
        if not isinstance(row, dict):
            raise Invalid("请逐行提供资料对象。")
        kind = _kind(row.get("kind"))
        if isinstance(row.get("components"), list):
            components += len(row["components"])
            if components > MAX_COMPONENTS:
                raise Invalid("单批成分明细合计最多 4000 项。")
        at = _utc(portfolio._instant(row.get("as_of"), now, "资料时点"))
        available = _utc(portfolio._instant(row.get("available_at"), now, "可得时间"))
        if available < at:
            raise Invalid("可得时间不能早于资料时点。")
        item = _resolve(db, row, kind, at)
        source = portfolio._text(row.get("source"), "来源", 120)
        values = _values(db, row, kind, at)
        key = (item["id"], kind, at.isoformat(), available.isoformat(), source)
        body = json.dumps(values, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        existing = additions.get(key) or db.execute("""SELECT body FROM market_rows
            WHERE asset_id=? AND kind=? AND as_of=? AND available_at=? AND source=?""", key).fetchone()
        if existing is None:
            additions[key] = (body, values.get("components", ()))
        elif existing[0] != body and _comparable(json.loads(existing[0])) != _comparable(values):
            raise Invalid("同一来源和时点已有不同内容，修订请注明新的实际可得时间。")

    for key, (body, parts) in additions.items():
        cursor = db.execute("""INSERT INTO market_rows
            (asset_id, kind, as_of, available_at, source, recorded_at, body)
            VALUES (?, ?, ?, ?, ?, ?, ?)""", (*key, now.isoformat(), body))
        if parts:
            db.executemany("INSERT INTO market_components(asset_id, row_id) VALUES (?, ?)",
                           ((part["asset_id"], cursor.lastrowid) for part in parts))
    return {"inserted": len(additions), "duplicates": len(rows) - len(additions)}


def _rows(db, key, kind, at, *, recorded, source=None, start=None, limit=None, max_id=None):
    """所有可见性限制在版本排序前应用。时间统一为 UTC，避免按不同时区的原文排序。"""
    key = portfolio._id(key)
    end = _utc(at).isoformat()
    if not isinstance(recorded, bool):
        raise Invalid("请明确是否限制实际入库时间。")
    sql = """SELECT as_of, available_at, source, recorded_at, body FROM market_rows
             WHERE asset_id=? AND kind=? AND as_of<=? AND available_at<=?"""
    args = [key, _kind(kind), end, end]
    if recorded:
        sql += " AND recorded_at<=?"
        args.append(end)
    if max_id is not None:
        # 同一时刻先保存决定再录入资料时，时间戳还不足以区分先后。
        if type(max_id) is not int or not 0 <= max_id < 2**63:
            raise Invalid("请核对资料的入库序号。")
        sql += " AND id<=?"
        args.append(max_id)
    if source is not None:
        sql += " AND source=?"
        args.append(portfolio._text(source, "来源", 120))
    if start is not None:
        sql += " AND as_of>=?"
        args.append(_utc(start).isoformat())
    order = "DESC" if limit else "ASC"
    sql += f" ORDER BY as_of {order}, available_at DESC, source ASC"
    if limit:
        sql += " LIMIT ?"
        args.append(limit)
    for stamp, available, label, stored, body in db.execute(sql, args):
        yield {"asset_id": key, "kind": kind, "as_of": stamp, "available_at": available,
               "source": label, "recorded_at": stored, **json.loads(body)}


def latest(db, asset_id, kind, at, *, recorded=False, source=None, max_id=None):
    """以资料时点优先，再选当时可见的修订。失效后的标的不再沿用旧行情。"""
    row = next(_rows(db, asset_id, kind, at, recorded=recorded, source=source, max_id=max_id, limit=1), None)
    if row:
        day = _day(_utc(at))
        valid = db.execute("""SELECT 1 FROM portfolio_assets WHERE id=? AND valid_from<=?
                             AND (valid_to IS NULL OR valid_to>=?)""", (asset_id, day, day)).fetchone()
        if not valid:
            return None
    return row


def quote(db, asset_id, at, *, recorded=False, source=None, max_id=None):
    return latest(db, asset_id, "quote", at, recorded=recorded, source=source, max_id=max_id)


def history(db, asset_id, start_at, end_at, *, close_only=False, point_in_time=False,
            recorded=False, source=None):
    """闭区间原始价格升序。可按东八区逐日截断，防止后来的修订泄入当日。"""
    if start_at is not None and _utc(start_at) > _utc(end_at):
        raise Invalid("行情起点不能晚于终点。")
    if not isinstance(close_only, bool) or not isinstance(point_in_time, bool):
        raise Invalid("请检查历史行情筛选条件。")
    result = {}
    previous = None
    for row in _rows(db, asset_id, "quote", end_at, recorded=recorded, source=source, start=start_at):
        stamp = row["as_of"]
        if stamp == previous:
            continue
        day = _day(datetime.fromisoformat(stamp))
        if point_in_time and (_day(datetime.fromisoformat(row["available_at"])) > day or
                              recorded and _day(datetime.fromisoformat(row["recorded_at"])) > day):
            continue
        previous = stamp
        if not close_only or row["session"] == "close":
            result[day if close_only else stamp] = row
    return list(result.values())


def _overlap(db, keys, at, recorded, source):
    if not isinstance(keys, list) or len(keys) != 2 or keys[0] == keys[1]:
        raise Invalid("请指定两只不同的 ETF 或指数。")
    disclosures, weights = [], []
    for key in keys:
        asset(db, key, "holdings", at)
        row = latest(db, key, "holdings", at, recorded=recorded, source=source)
        if row:
            parts = row.pop("components")
            weights.append({part["asset_id"]: Decimal(part["weight"]) for part in parts})
            row["count"] = len(parts)
        disclosures.append(row)
    result = {"asset_ids": keys, "disclosures": disclosures, "at": at.isoformat(),
              "overlap_pct": None, "observed_overlap_pct": None, "components": []}
    if len(weights) < 2:
        return dict(result, reason="缺少当时可得的成分披露。")
    if len({_day(datetime.fromisoformat(row["as_of"])) for row in disclosures}) != 1:
        return dict(result, reason="两份披露的持仓日期不同。")
    left, right = weights
    total = Decimal(0)
    for key in sorted(left.keys() & right.keys()):
        common = min(left[key], right[key])
        total += common
        result["components"].append({"asset_id": key, "common_pct": _percent(common)})
    result["observed_overlap_pct"] = _percent(total)
    if any(row["scope"] != "full" for row in disclosures):
        return dict(result, reason="存在部分披露，仅计算已知成分的交集。")
    return dict(result, overlap_pct=_percent(total), reason="")


def handle(db, action, data, now):
    now = _utc(now)
    if action == "ingest":
        _fields(data, {"rows"})
        return ingest(db, data.get("rows"), now)
    if action == "sources":
        from . import feeds

        _fields(data, set())
        return feeds.status(db)
    fields = {"quote": {"asset_id"}, "latest": {"asset_id", "kind"},
              "history": {"asset_id", "kind", "limit"}, "overlap": {"asset_ids"}}
    if not isinstance(action, str) or action not in fields:
        raise Invalid("未知的行情操作。")
    _fields(data, fields[action] | {"at", "source", "recorded"})
    at = _utc(portfolio._instant(data["at"], now, "查询时点")) if "at" in data else now
    recorded, source = data.get("recorded", False), data.get("source")
    if action == "overlap":
        return _overlap(db, data.get("asset_ids"), at, recorded, source)
    key = data.get("asset_id")
    if action == "quote":
        return {"quote": quote(db, key, at, recorded=recorded, source=source)}
    kind = _kind(data.get("kind"))
    if action == "latest":
        return {"row": latest(db, key, kind, at, recorded=recorded, source=source)}
    limit = data.get("limit", 20)
    if type(limit) is not int or not 1 <= limit <= 500:
        raise Invalid("每次可读取 1 到 500 个版本。")
    # 历史接口保留每个修订版本。成分只列摘要，明细通过指定时点的 latest 读取。
    rows = []
    for row in _rows(db, key, kind, at, recorded=recorded, source=source, limit=limit):
        if kind == "holdings":
            row["count"] = len(row.pop("components"))
        rows.append(row)
    return {"rows": rows}
