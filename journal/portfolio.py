"""标的有效期与逐账户余额核对。由 Journal 在同一事务中调用。"""

from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
import json
import re
import secrets
import unicodedata

from engine.scenario import compare

from .store import Invalid


EAST = timezone(timedelta(hours=8))
ASSET = ("id", "name", "market", "kind", "code", "currency", "valid_from", "valid_to")
CURRENCIES = ("CNY", "HKD", "USD")


def setup(db):
    db.execute("""CREATE TABLE IF NOT EXISTS portfolio_assets (
        id TEXT PRIMARY KEY, name TEXT NOT NULL, market TEXT NOT NULL, kind TEXT NOT NULL,
        code TEXT NOT NULL, currency TEXT NOT NULL, valid_from TEXT NOT NULL, valid_to TEXT
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS portfolio_accounts (
        id TEXT PRIMARY KEY, name TEXT NOT NULL UNIQUE, kind TEXT NOT NULL, currency TEXT NOT NULL
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS portfolio_history (
        account_id TEXT NOT NULL REFERENCES portfolio_accounts(id),
        version INTEGER NOT NULL, body TEXT NOT NULL, PRIMARY KEY(account_id, version)
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS portfolio_previews (
        account_id TEXT PRIMARY KEY REFERENCES portfolio_accounts(id),
        digest TEXT NOT NULL, expires REAL NOT NULL
    )""")


def _fields(data, *allowed):
    if not isinstance(data, dict) or data.keys() - set(allowed):
        raise Invalid("请检查提交的字段。")


def _text(value, label, limit=40):
    if (not isinstance(value, str) or not 1 <= len(value.strip()) <= limit or
            any(unicodedata.category(c) in ("Cc", "Cf", "Cs", "Zl", "Zp") for c in value)):
        raise Invalid(f"{label}须为 1 到 {limit} 字的单行文字。")
    return value.strip()


def _id(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{32}", value):
        raise Invalid("请重新选择标的或账户。")
    return value


def _date(value):
    try:
        if isinstance(value, str) and date.fromisoformat(value).isoformat() == value:
            return value
    except ValueError:
        pass
    raise Invalid("请检查标的生效日期和截止日期。")


def _instant(value, now, label="持仓时点"):
    try:
        if isinstance(value, str) and re.fullmatch(
            r"\d{4}-\d\d-\d\dT\d\d:\d\d(:\d\d(\.\d{1,6})?)?(Z|[+-]\d\d:[0-5]\d)", value, re.ASCII
        ):
            instant = datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)
            if instant <= now:
                return instant
    except (ValueError, OverflowError):
        pass
    raise Invalid(f"{label}须带时区，且不能晚于现在。")


def _number(value, cash=False):
    # 金额用十进制字符串，份额用整数。拒绝浮点、科学计数和布尔值。
    if type(value) is int and 0 <= value < 10**12:
        value = str(value)
    pattern = r"[0-9]{1,12}(\.[0-9]{1,2})?" if cash else r"[0-9]{1,12}"
    if not isinstance(value, str) or not re.fullmatch(pattern, value):
        raise Invalid("现金须非负，最多 12 位整数、2 位小数。" if cash else "份额须为 12 位以内的非负整数。")
    whole, _, fraction = value.partition(".")
    return f"{int(whole)}.{fraction.ljust(2, '0')}" if cash else int(whole)


def _assets(db):
    return [dict(zip(ASSET, row)) for row in db.execute(
        "SELECT * FROM portfolio_assets ORDER BY market, code, kind, valid_from DESC")]


def _asset(db, key):
    row = db.execute("SELECT * FROM portfolio_assets WHERE id=?", (_id(key),)).fetchone()
    if not row:
        raise Invalid("找不到标的，请刷新后重新选择。")
    return dict(zip(ASSET, row))


def _valid(asset, day):
    return asset["valid_from"] <= day and (not asset["valid_to"] or day <= asset["valid_to"])


def bind(db, ids, instant):
    """按发生时点取标的快照，含只能用于研究的指数。"""
    if (not isinstance(ids, list) or any(not isinstance(key, str) for key in ids)
            or len(ids) != len(set(ids)) or not isinstance(instant, datetime) or instant.tzinfo is None):
        raise Invalid("请检查标的和发生时点。")
    try:
        day = instant.astimezone(EAST).date().isoformat()
    except OverflowError:
        raise Invalid("发生日期超出可用范围。") from None
    result = [_asset(db, key) for key in ids]
    if any(not _valid(asset, day) for asset in result):
        raise Invalid("发生日期超出标的有效期，请按东八区日期核对。")
    return result


def _add_asset(db, data):
    _fields(data, *ASSET[1:])
    name = _text(data.get("name"), "标的名称")
    code = unicodedata.normalize("NFKC", _text(data.get("code"), "代码", 20)).upper()
    market, kind, currency = (data.get(k) for k in ("market", "kind", "currency"))
    if (market not in ("SH", "SZ", "BJ", "HK", "US") or kind not in ("stock", "etf", "index")
            or currency not in CURRENCIES or not re.fullmatch(r"[A-Z0-9][A-Z0-9.-]{0,19}", code)):
        raise Invalid("请检查市场、品种、币种和代码。代码只用字母、数字、点和短横线。")
    start = _date(data.get("valid_from"))
    end = None if data.get("valid_to") in (None, "") else _date(data["valid_to"])
    if end and start > end:
        raise Invalid("截止日期不能早于生效日期。")
    # 两端都包含。同日交接也会产生歧义，币种或名称变化不绕过检查。
    if db.execute("""SELECT 1 FROM portfolio_assets WHERE market=? AND kind=? AND code=?
                     AND (valid_to IS NULL OR valid_to >= ?) AND valid_from <= ?""",
                  (market, kind, code, start, end or "9999-12-31")).fetchone():
        raise Invalid("同市场、品种和代码的有效期重叠。请核对已有标的和起止日期。")
    key = secrets.token_hex(16)
    db.execute("INSERT INTO portfolio_assets VALUES (?,?,?,?,?,?,?,?)",
               (key, name, market, kind, code, currency, start, end))
    return {"id": key}


def _manage_asset(db, action, data, now):
    fields = ("id", "confirm", "valid_to") if action == "close" else ("id", "confirm")
    _fields(data, *fields)
    asset = _asset(db, data.get("id"))
    key = asset["id"]
    if action == "close":
        end = _date(data.get("valid_to"))
        if (data.get("confirm") != "结束" or asset["valid_to"] or
                end < max(now.astimezone(EAST).date().isoformat(), asset["valid_from"])):
            raise Invalid("仅可为未设截止日的标的确认一次结束日期，不能早于今天或生效日。")
        db.execute("UPDATE portfolio_assets SET valid_to=? WHERE id=?", (end, key))
    else:
        if data.get("confirm") != "删除":
            raise Invalid("请输入“删除”确认。")
        for body, in db.execute("SELECT body FROM portfolio_history WHERE instr(body, ?)", (key,)):
            if any(row["asset"]["id"] == key for row in json.loads(body)["rows"]):
                raise Invalid("核对历史仍引用该标的，暂不能删除。")
        db.execute("DELETE FROM portfolio_assets WHERE id=?", (key,))
    return {"id": key}


def _add_account(db, data):
    _fields(data, "name", "kind", "currency")
    name = _text(data.get("name"), "账户别名")
    kind, currency = data.get("kind"), data.get("currency")
    if kind not in ("real", "paper", "hold") or currency not in CURRENCIES:
        raise Invalid("请选择账户用途和币种。")
    if db.execute("SELECT 1 FROM portfolio_accounts WHERE name=?", (name,)).fetchone():
        raise Invalid("已有同名账户，请换一个别名。")
    key = secrets.token_hex(16)
    db.execute("INSERT INTO portfolio_accounts VALUES (?,?,?,?)", (key, name, kind, currency))
    return {"id": key}


def _account(db, key):
    row = db.execute("SELECT * FROM portfolio_accounts WHERE id=?", (_id(key),)).fetchone()
    if not row:
        raise Invalid("找不到该账户，请刷新后重试。")
    account = dict(zip(("id", "name", "kind", "currency"), row))
    if (account["kind"] == "hold" and db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='execution_holds'").fetchone()
            and db.execute("SELECT 1 FROM execution_holds WHERE hold_id=?", (key,)).fetchone()):
        account["automatic_hold"] = True
    # 每次核对包含完整的确认后余额。当前账由最后一次核对得到，避免另写一份可变余额。
    last = db.execute("SELECT body FROM portfolio_history WHERE account_id=? ORDER BY version DESC LIMIT 1",
                      (account["id"],)).fetchone()
    event = json.loads(last[0]) if last else {}
    cash = event["cash"]["after"] if last else None
    return dict(account, version=event.get("version", 0), as_of=event.get("as_of"), source=event.get("source"),
                positions=[r["after"] for r in event.get("rows", []) if r["after"]["quantity"]],
                cash=cash and cash["amount"], cash_as_of=cash and cash["as_of"], cash_source=cash and cash["source"])


def _difference(before, after):
    if after is None:
        status = "missing" if before else "unknown"
        after = before
    elif after.get("quantity") == 0:
        status = "cleared"
    elif not before:
        status = "new"
    elif any(before[k] != v for k, v in after.items() if k not in ("as_of", "source")):
        status = "changed"
    else:
        status = "same"
    return {"before": before, "after": after, "status": status}


def _unsettled(db, account_id, key, when):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='execution_events'").fetchone():
        return False
    # 后补的卖出回报可能早于首次余额。允许本人明确核对该项为零。
    from backend.execution import needs_position
    return needs_position(db, account_id, key, when)


def _compare(db, account, data, now):
    when = _instant(data.get("as_of"), now)
    if account["as_of"] and when < datetime.fromisoformat(account["as_of"]):
        raise Invalid("持仓时点早于本账户上次核对。请核对日期，旧余额不能覆盖新余额。")
    day = when.astimezone(EAST).date().isoformat()
    stamp = {"as_of": when.isoformat(), "source": _text(data.get("source"), "来源", 120)}
    positions = data.get("positions", [])
    if not isinstance(positions, list) or len(positions) > 200 or (not positions and "cash" not in data):
        raise Invalid("请填写持仓或现金。单次最多核对 200 行。")
    old = {p["asset_id"]: p for p in account["positions"]}
    new = {}
    for item in positions:
        _fields(item, "asset_id", "quantity", "available")
        key = _id(item.get("asset_id"))
        if key in new:
            raise Invalid("同一标的重复录入，请合并核对。")
        quantity = _number(item.get("quantity"))
        available = None if item.get("available") is None else _number(item["available"])
        if available is not None and available > quantity:
            raise Invalid("可用份额不能超过持有份额。")
        if not quantity and key not in old and not _unsettled(db, account["id"], key, when):
            raise Invalid("账上没有这项持仓，无须清零。")
        new[key] = dict(stamp, asset_id=key, quantity=quantity, available=available)

    rows = []
    for key in dict.fromkeys([*new, *old]):
        asset = _asset(db, key)
        if asset["kind"] == "index" or asset["currency"] != account["currency"]:
            raise Invalid("指数仅供研究，持仓币种必须和账户一致。")
        # 到期后仍可把原持仓明确归零，不能把余额转给复用同一代码的新标的。
        if key in new and new[key]["quantity"] and not _valid(asset, day):
            raise Invalid(f"{asset['market']} {asset['code']} 在该时点无效。请按东八区日期核对。")
        rows.append(dict(_difference(old.get(key), new.get(key)), asset=asset))

    prior = None if account["cash"] is None else {
        "amount": account["cash"], "as_of": account["cash_as_of"], "source": account["cash_source"]}
    cash = _difference(prior, dict(stamp, amount=_number(data["cash"], cash=True)) if "cash" in data else None)
    correction = stamp["as_of"] == account["as_of"]
    if correction and all(r["before"] == r["after"] for r in [*rows, cash]):
        raise Invalid("该时点已核对相同内容，请勿重复提交。")
    return dict(stamp, account_id=account["id"], version=account["version"] + 1, correction=correction,
                rows=rows, cash=cash)


def _check(db, account, action, data, now):
    fields = ("account_id", "version", "as_of", "source", "positions", "cash")
    if action == "preview":
        _fields(data, *fields)
        token = secrets.token_hex(32)
    else:
        _fields(data, *fields, "token", "confirm")
        token = data.get("token")
        if not isinstance(token, str) or not re.fullmatch("[0-9a-f]{64}", token) or data.get("confirm") != "确认":
            raise Invalid("请先预览差异，再确认写入。")

    event = _compare(db, account, data, now)
    # 预览仅留短期摘要。提交时必须带原始输入，服务端按当前账簿重新计算整份差异。
    body = json.dumps(event, ensure_ascii=False, sort_keys=True)
    digest = sha256((token + body).encode()).hexdigest()
    key = account["id"]
    if action == "preview":
        expires = now + timedelta(minutes=15)
        db.execute("DELETE FROM portfolio_previews WHERE expires<=?", (now.timestamp(),))
        db.execute("INSERT OR REPLACE INTO portfolio_previews VALUES (?,?,?)", (key, digest, expires.timestamp()))
        return dict(event, token=token, expires_at=expires.isoformat())

    used = db.execute("DELETE FROM portfolio_previews WHERE account_id=? AND digest=? AND expires>?",
                      (key, digest, now.timestamp()))
    if not used.rowcount:
        raise Invalid("预览已失效或内容有变，请重新预览。")
    event["recorded_at"] = now.isoformat()
    db.execute("INSERT INTO portfolio_history VALUES (?,?,?)",
               (key, event["version"], json.dumps(event, ensure_ascii=False)))
    return {"id": key, "version": event["version"]}


def _scenario(db, account, data, now):
    """从同一版余额取得数量、可用数和时点。调用方只提供价格与拟减数量等假设。"""
    _fields(data, "account_id", "version", "quote_at", "percent", "fees", "rows")
    quote = _instant(data.get("quote_at"), now, "参考价时点")
    rows = data.get("rows")
    if not isinstance(rows, list) or not 1 <= len(rows) <= 200:
        raise Invalid("请选择 1 至 200 项持仓。")
    balances = {p["asset_id"]: p for p in account["positions"]}
    today, priced = (stamp.astimezone(EAST).date().isoformat() for stamp in (now, quote))
    selected = []
    for row in rows:
        _fields(row, "asset_id", "price", "sell")
        key = _id(row.get("asset_id"))
        if key not in balances:
            raise Invalid("所选项目不在该账户当前持仓中，请刷新后核对。")
        asset = _asset(db, key)
        if asset["kind"] == "index" or asset["currency"] != account["currency"]:
            raise Invalid("请选择与账户币种一致的股票或 ETF。")
        if not _valid(asset, today) or not _valid(asset, priced):
            raise Invalid(f"{asset['market']} {asset['code']}（{asset['valid_from']} 起）在今天或报价日无效。请按东八区日期核对。")
        position = balances[key]
        # 插件按份额传整数，编辑页传文本。计算引擎统一接收十进制文本。
        if type(row.get("sell")) is int:
            row = dict(row, sell=str(_number(row["sell"])))
        selected.append(dict(row, quantity=position["quantity"], available=position["available"], as_of=position["as_of"]))
    try:
        amounts = compare(selected, data.get("percent"), data.get("fees"))
    except ValueError as error:
        raise Invalid(str(error)) from None
    times = [datetime.fromisoformat(p["as_of"]) for p in selected]
    warning = ""
    if min(times) < quote < max(times):
        warning = "价格时点介于不同持仓记录之间。仅假设报价时持有和可用数量与各行相同。"
    elif max(times) > quote:
        warning = "价格早于部分持仓记录。仅假设报价时已持有这些数量，可用量相同。"
    elif min(times) < quote:
        warning = "价格晚于部分持仓记录。仅假设持有和可用数量一直未变。"
    return {"account_id": account["id"], "version": account["version"], "currency": account["currency"],
            "quote_at": quote.isoformat(), "percent": data["percent"], "rows": selected,
            "warning": warning, "cents": amounts}


def handle(db, action, data, now=None):
    now = now or datetime.now(timezone.utc)
    if action == "state":
        _fields(data)
        return {"assets": _assets(db), "accounts": [_account(db, key) for key, in db.execute(
            "SELECT id FROM portfolio_accounts ORDER BY rowid")]}
    if action == "asset":
        return _add_asset(db, data)
    if action in ("close", "delete-asset"):
        return _manage_asset(db, action, data, now)
    if action == "account":
        return _add_account(db, data)
    if action not in ("history", "preview", "confirm", "compare", "delete-account") or not isinstance(data, dict):
        raise Invalid("未知的持仓操作。")
    account = _account(db, data.get("account_id"))
    key = account["id"]
    if action == "history":
        _fields(data, "account_id")
        return {"history": [json.loads(body) for body, in db.execute(
            "SELECT body FROM portfolio_history WHERE account_id=? ORDER BY version DESC", (key,))]}
    if type(data.get("version")) is not int or data["version"] != account["version"]:
        raise Invalid("账户版本有变，请刷新后重新核对。")
    if action == "compare":
        return _scenario(db, account, data, now)
    if account.get("automatic_hold"):
        raise Invalid("独立持有对照只跟随约定的外部资金流和公司行动，不能手动调整或删除。")
    if action == "delete-account":
        if data != {"account_id": key, "version": account["version"], "confirm": "删除"}:
            raise Invalid("请输入“删除”确认。")
        db.execute("DELETE FROM portfolio_previews WHERE account_id=?", (key,))
        db.execute("DELETE FROM portfolio_history WHERE account_id=?", (key,))
        db.execute("DELETE FROM portfolio_accounts WHERE id=?", (key,))
        return {"id": key}
    return _check(db, account, action, data, now)


def dump(db):
    result = handle(db, "state", {})
    result["history"] = [json.loads(body) for body, in db.execute("SELECT body FROM portfolio_history ORDER BY rowid")]
    return result
