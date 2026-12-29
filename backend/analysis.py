"""按账户估值、固定观察窗和离线历史验证。由调用方管理事务。"""

from datetime import datetime, time, timezone
from decimal import Decimal, ROUND_HALF_UP, localcontext
import json
import re
import secrets

from engine import history
from journal import portfolio
from journal.store import Invalid

from . import execution, market


READS = {"valuation", "snapshots", "comparison", "windows", "backtest"}
WRITES = {"lock"}
UTC = timezone.utc
EAST = portfolio.EAST


def setup(db):
    db.execute("""CREATE TABLE IF NOT EXISTS analysis_snapshots (
        account_id TEXT NOT NULL REFERENCES portfolio_accounts(id) ON DELETE CASCADE,
        day TEXT NOT NULL, as_of TEXT NOT NULL, body TEXT NOT NULL,
        PRIMARY KEY(account_id, day)
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS analysis_windows (
        id TEXT PRIMARY KEY, hold_id TEXT NOT NULL UNIQUE REFERENCES portfolio_accounts(id),
        account_id TEXT NOT NULL REFERENCES portfolio_accounts(id),
        decision_id TEXT, body TEXT NOT NULL
    )""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS analysis_keep_decision BEFORE DELETE ON events
        WHEN EXISTS (SELECT 1 FROM analysis_windows WHERE decision_id = OLD.entry)
        BEGIN SELECT RAISE(ABORT, '观察窗仍引用这条手记。'); END""")


def _parse(stamp):
    return datetime.fromisoformat(stamp.replace("Z", "+00:00")).astimezone(UTC)


def _day(stamp):
    return stamp.astimezone(EAST).date()


def _round(amount, scale):
    nearest = (abs(amount) + scale // 2) // scale
    return -nearest if amount < 0 else nearest


def _fixed(hundredths):
    integer, fraction = divmod(abs(hundredths), 100)
    return ("-" if hundredths < 0 else "") + f"{integer}.{fraction:02}"


def _units(text):
    # 行情至多四位小数，内部统一用万分之一元，合计后才舍入。
    whole, _, fraction = text.partition(".")
    return int(whole + fraction.ljust(4, "0"))


def _money(units):
    return _fixed(_round(units, 100))


def _stress(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,3}(\.[0-9]{1,2})?", value):
        raise Invalid("共同跌幅请填百分数的十进制字符串，最多两位小数。")
    rate = _units(value) // 100
    if not 1 <= rate <= 10000:
        raise Invalid("共同跌幅须在 0.01% 到 100% 之间。")
    return rate


def _percentages(values, points=10000):
    """将尾差按余数从大到小分配。同余数时保留调用方指定的顺序。"""
    if not values:
        return {}
    total = sum(values.values())
    portions = {key: divmod(value * points, total) for key, value in values.items()}
    result = {key: part for key, (part, _) in portions.items()}
    remaining = points - sum(result.values())
    for key in sorted(portions, key=lambda k: -portions[k][1])[:remaining]:
        result[key] += 1
    return result


def _allocation(positions, values, cash):
    # 先定大类再分到标的，避免等额组合因持仓拆分或随机标识而改变公开比例。
    groups = {"stock": {}, "etf": {}}
    for row in positions:
        key = row["asset_id"]
        groups[row["kind"]][key] = values[key]
    totals = {kind: sum(items.values()) for kind, items in groups.items()}
    grouped = _percentages(dict(totals, cash=cash))
    members = {}
    for kind, items in groups.items():
        members.update(_percentages(dict(sorted(items.items())), grouped[kind]))
    return grouped, members


def _closing_quote(db, key, at, *, recorded=False):
    midnight = datetime.combine(_day(at), time.min, EAST).astimezone(UTC)
    rows = market.history(db, key, midnight, at, close_only=True, recorded=recorded)
    return rows[-1] if rows else None


def _valuation(db, account_id, at, rate=1000, *, closing=False, recorded=False):
    account = execution.snapshot(db, account_id, at)
    reasons = list(account["problems"])
    missing = []
    if not account["version"]:
        missing.append("尚无已核对的余额。")
    if account["cash"] is None:
        missing.append("现金余额未知。")
    if account["currency"] != "CNY":
        missing.append("仅支持人民币账户，缺少汇率和专属模型。")
    stamps = [_parse(account["cash_as_of"])] if account["cash_as_of"] else []
    quote_stamps = []
    positions = []
    values = {}
    for position in account["positions"]:
        key = position["asset_id"]
        asset = portfolio._asset(db, key)
        stamps.append(_parse(position["as_of"]))
        row = dict(asset_id=key, kind=asset["kind"], quantity=position["quantity"],
                   available=position["available"], as_of=position["as_of"],
                   price=None, quote_as_of=None, available_at=None, source=None,
                   recorded_at=None, value=None, percent=None)
        positions.append(row)
        if (asset["kind"] not in ("stock", "etf") or asset["market"] not in ("SH", "SZ", "BJ")
                or asset["currency"] != "CNY" or not portfolio._valid(asset, _day(at).isoformat())):
            missing.append(f"{asset['code']} 超出估值范围或有效期。")
            continue
        quote = (_closing_quote if closing else market.quote)(db, key, at, recorded=recorded)
        if quote is None:
            missing.append(f"{asset['code']} 缺少当时可见的报价。")
            continue
        quote_stamps.append(_parse(quote["as_of"]))
        values[key] = _units(quote["price"]) * position["quantity"]
        row.update(price=quote["price"], quote_as_of=quote["as_of"], available_at=quote["available_at"],
                   source=quote["source"], recorded_at=quote["recorded_at"], value=_money(values[key]))
    if len(set(stamps + quote_stamps)) > 1:
        reasons.append("持仓、现金和报价时点有差异，估值假设余额未变。")
    if any(_day(stamp) < _day(at) for stamp in stamps + quote_stamps):
        reasons.append("部分余额或报价早于估值日，请核对期间变化。")
    if any(p["recorded_at"] and _parse(p["recorded_at"]) > at for p in positions):
        reasons.append("部分行情在估值时点后入库，本次按公开可得时间补算。")

    risk = dict(largest_percent=None, stock_percent=None, etf_percent=None,
                stress_pct=_fixed(rate), stress_loss=None, stressed_value=None)
    total = sum(values.values())
    priced = len(values) == len(positions) and account["currency"] == "CNY" and account["version"] > 0
    net_value = cash_percent = None
    complete = not missing and not account["problems"]
    if complete:
        cash = _units(account["cash"])
        net = total + cash
        net_value = _money(net)
        loss = _round(total * rate, 10000 * 100)
        risk.update(stress_loss=_fixed(loss), stressed_value=_fixed(_round(net, 100) - loss))
        if _round(net, 100) > 0:
            grouped, portions = _allocation(positions, values, cash)
            cash_percent = _fixed(grouped["cash"])
            for row in positions:
                row["percent"] = _fixed(portions[row["asset_id"]])
            risk["largest_percent"] = _fixed(max(portions.values(), default=0))
            for kind in ("stock", "etf"):
                risk[kind + "_percent"] = _fixed(grouped[kind])
        else:
            reasons.append("净值不足一分，无法计算比例。")
    return dict(account_id=account_id, version=account["version"], currency=account["currency"],
                as_of=at.isoformat(), positions_as_of=min(stamps).isoformat() if stamps else None,
                quote_as_of=min(quote_stamps).isoformat() if quote_stamps else None,
                complete=complete, conditional=bool(reasons or missing), reasons=missing + reasons,
                positions=positions, cash=account["cash"], cash_as_of=account["cash_as_of"],
                market_value=_money(total) if priced else None, net_value=net_value,
                cash_percent=cash_percent, risk=risk)


def weights(db, account_id, now):
    """供独立发布模块在同一读事务内核验，标识和版号只限内部使用。"""
    result = _valuation(db, account_id, now)
    if not result["complete"] or result["cash_percent"] is None:
        return None
    summary = {key: result[key] for key in ("as_of", "version", "positions_as_of", "quote_as_of",
                                            "conditional", "cash_percent")}
    summary["weights"] = [{key: row[key] for key in ("asset_id", "kind", "percent")}
                          for row in result["positions"]]
    return summary


def snapshot_all(db, now):
    """保留东八区每个自然日的末次估值，包括缺项。不会用较早时点覆盖新快照。"""
    count = missing = 0
    for key, in db.execute("SELECT id FROM portfolio_accounts ORDER BY rowid"):
        valuation = _valuation(db, key, now)
        updated = db.execute("""INSERT INTO analysis_snapshots VALUES (?,?,?,?)
            ON CONFLICT(account_id,day) DO UPDATE SET as_of=excluded.as_of,body=excluded.body
            WHERE excluded.as_of >= analysis_snapshots.as_of""",
            (key, _day(now).isoformat(), now.isoformat(), json.dumps(valuation, ensure_ascii=False)))
        count += updated.rowcount
        if not valuation["complete"]:
            missing += updated.rowcount
    return {"count": count, "missing": missing}


def _snapshots(db, data, now):
    portfolio._fields(data, "account_id", "limit", "before")
    account = portfolio._account(db, data.get("account_id"))
    limit = data.get("limit", 30)
    if type(limit) is not int or not 1 <= limit <= 120:
        raise Invalid("每次可读取 1 到 120 个估值日。")
    before = portfolio._date(data["before"]) if "before" in data else "9999-12-31"
    rows = db.execute("""SELECT day,body FROM analysis_snapshots WHERE account_id=?
        AND day<? AND as_of<=? ORDER BY day DESC LIMIT ?""",
        (account["id"], before, now.isoformat(), limit))
    return {"snapshots": [dict(json.loads(body), day=day) for day, body in rows]}


def _instant(value, ceiling, label):
    try:
        stamp = portfolio._instant(value, ceiling, label)
        _day(stamp)
        return stamp
    except OverflowError:
        raise Invalid(f"{label}超出东八区可用范围。") from None


def _balances(valuation):
    return valuation["cash"], {p["asset_id"]: p["quantity"] for p in valuation["positions"]}


def _pair(db, control, at, *, closing=False):
    return {side: _valuation(db, control[key], at, closing=closing, recorded=control.get("recorded", False))
            for side, key in (("actual", "account_id"), ("hold", "hold_id"))}


def _valuation_issues(pair, at):
    reasons = []
    for view in pair.values():
        if not view["complete"]:
            reasons.extend(view["reasons"])
        if view["quote_as_of"] and _day(_parse(view["quote_as_of"])) != _day(at):
            reasons.append("缺少估值日当日可见的报价。")
    return reasons


def _decision(db, key, now, reasons):
    if key is None:
        return None
    rows = db.execute("SELECT body FROM events WHERE entry=? ORDER BY seq", (portfolio._id(key),)).fetchall()
    if not rows:
        raise Invalid("找不到关联的原始手记。")
    first = json.loads(rows[0][0])
    if first["kind"] != "choice" or _parse(first["recorded_at"]) > now:
        raise Invalid("起点时尚无这笔决定。")
    if _parse(first["occurred_at"]) != _parse(first["recorded_at"]):
        reasons.append("关联决定属于事后补记。")
    return len(rows)


def _recorded(data):
    recorded = data.get("recorded", False)
    if type(recorded) is not bool:
        raise Invalid("请用布尔值指定是否按实际入库时点截断。")
    return recorded


def _lock(db, data, now):
    portfolio._fields(data, "hold_id", "end_at", "alternative", "price_rule", "decision_id", "recorded")
    try:
        end = _instant(data.get("end_at"), datetime.max.replace(tzinfo=UTC), "截止时间")
    except Invalid:
        raise Invalid("请指定带时区的未来截止时间。") from None
    if end <= now:
        raise Invalid("观察窗须在截止时间前锁定。")
    key = portfolio._id(data.get("hold_id"))
    if db.execute("SELECT 1 FROM analysis_windows WHERE hold_id=?", (key,)).fetchone():
        raise Invalid("这份对照已有固定观察窗。新观察请另建持有对照。")
    control = execution.control(db, key, now)
    control["recorded"] = _recorded(data)
    opening = _pair(db, control, now)
    if _balances(opening["actual"]) != _balances(opening["hold"]):
        raise Invalid("持有对照与账户起点不一致，请按当前余额重新建对照。")
    reasons = list(control["problems"]) + _valuation_issues(opening, now)
    if opening["actual"]["net_value"] == "0.00":
        reasons.append("开窗净值须为正数。")
    alternative = data.get("alternative")
    if alternative in (None, ""):
        reasons.append("缺少事前备选。")
    else:
        alternative = portfolio._text(alternative, "备选", 500)
    rule = data.get("price_rule")
    if rule in (None, ""):
        reasons.append("缺少事前价格规则。")
    elif rule not in ("收盘估值", "最新可见价"):
        raise Invalid("请选用收盘估值或最新可见价。")
    decision_id = data.get("decision_id")
    version = _decision(db, decision_id, now, reasons)
    window = dict(window_id=secrets.token_hex(16), account_id=control["account_id"], hold_id=key,
                  start_at=now.isoformat(), end_at=end.isoformat(), alternative=alternative,
                  price_rule=rule, recorded=control["recorded"], decision_id=decision_id, decision_version=version,
                  reasons=list(dict.fromkeys(reasons)), opening=opening)
    db.execute("INSERT INTO analysis_windows VALUES (?,?,?,?,?)", (
        window["window_id"], key, control["account_id"], decision_id, json.dumps(window, ensure_ascii=False)))
    return window


def _windows(db, data, now):
    portfolio._fields(data, "account_id", "hold_id")
    for key in data.values():
        portfolio._id(key)
    result = []
    for body, in db.execute("SELECT body FROM analysis_windows ORDER BY rowid DESC"):
        window = json.loads(body)
        if _parse(window["start_at"]) <= now and all(window[k] == v for k, v in data.items()):
            window.pop("opening")
            result.append(dict(window, due=_parse(window["end_at"]) <= now))
    return {"windows": result}


def _marks(db, window, start, end):
    """从双方持仓变动中收集持有过的标的，仅在有实际收盘样本的日期估值。"""
    assets = {p["asset_id"] for p in window["opening"]["actual"]["positions"]}
    for side, key in (("actual", "account_id"), ("hold", "hold_id")):
        rows = db.execute("""SELECT body FROM portfolio_history WHERE account_id=? AND version>?
                             ORDER BY version""", (window[key], window["opening"][side]["version"]))
        for body, in rows:
            event = json.loads(body)
            if _parse(event["as_of"]) > end:
                break
            assets.update(row["asset"]["id"] for row in event["rows"] if row["after"]["quantity"])
    marks = {end}
    for key in assets:
        # 先收集有收盘记录的日期，再按逐日可见性取价。仅有迟报的样本会明确中断回撤。
        for quote in market.history(db, key, start, end, close_only=True):
            stamp = _parse(quote["as_of"])
            if start < stamp and _day(stamp) < _day(end):
                marks.add(datetime.combine(_day(stamp), time.max, EAST).astimezone(UTC))
    return marks


def _drawdown(db, window, final, flows):
    """收盘样本间插入每个外部资金流时点，按资金变动前净值连乘。"""
    start, end = _parse(window["start_at"]), _parse(window["end_at"])
    close_marks = _marks(db, window, start, end)
    by_time = {}
    for flow in flows:
        at = _parse(flow["at"])
        by_time[at] = by_time.get(at, 0) + _units(flow["amount"])
    sides = ("actual", "hold")
    previous = {side: _units(window["opening"][side]["net_value"]) for side in sides}
    index = dict.fromkeys(sides, Decimal(1))
    peak = index.copy()
    worst = dict.fromkeys(sides, 0)
    path = [dict(at=start.isoformat(), flow="0.00", actual=_money(previous["actual"]),
                 hold=_money(previous["hold"]), actual_bps=0, hold_bps=0)]
    for at in sorted(close_marks | by_time.keys()):
        pair = final if at == end else _pair(db, window, at, closing=at in close_marks)
        reasons = _valuation_issues(pair, at)
        flow = by_time.get(at, 0)
        if not reasons:
            current = {side: _units(pair[side]["net_value"]) for side in sides}
            if any(previous[s] <= 0 or current[s] < flow for s in sides):
                reasons.append("资金变动前后净值不能衔接。")
        if reasons:
            return dict(complete=False, actual_bps=None, hold_bps=None, path=path,
                        missing_at=at.isoformat(), reasons=list(dict.fromkeys(reasons)))
        row = dict(at=at.isoformat(), flow=_money(flow))
        for side in sides:
            with localcontext() as ctx:
                ctx.prec = 40
                index[side] *= Decimal(current[side] - flow) / previous[side]
                peak[side] = max(peak[side], index[side])
                loss = 10000 * (1 - index[side] / peak[side])
                drawdown = int(loss.to_integral_value(rounding=ROUND_HALF_UP))
            worst[side] = max(worst[side], drawdown)
            row[side] = _money(current[side])
            row[side + "_bps"] = drawdown
        path.append(row)
        previous = current
    return dict(complete=True, actual_bps=worst["actual"], hold_bps=worst["hold"], path=path, reasons=[])


def _comparison(db, data, now):
    portfolio._fields(data, "hold_id", "window_id")
    if len(data) != 1:
        raise Invalid("请指定一份持有对照或一个固定观察窗。")
    window = None
    reasons = []
    closing = False
    at = now
    if "window_id" in data:
        row = db.execute("SELECT body FROM analysis_windows WHERE id=?",
                         (portfolio._id(data["window_id"]),)).fetchone()
        if not row:
            raise Invalid("找不到观察窗。")
        window = json.loads(row[0])
        key = window["hold_id"]
        start, end = _parse(window["start_at"]), _parse(window["end_at"])
        if start > now:
            raise Invalid("该时点尚未建立观察窗。")
        reasons.extend(window["reasons"])
        for side in ("actual", "hold"):
            opening = window["opening"][side]
            if execution.snapshot(db, opening["account_id"], start)["version"] != opening["version"]:
                reasons.append("后补记录改变了已锁定的起点版本。")
                break
        if now < end:
            reasons.append("尚未到约定截止时间。")
        else:
            at = end
            closing = window["price_rule"] == "收盘估值"
    else:
        key = portfolio._id(data["hold_id"])
        reasons.append("未指定事前锁定的观察窗，仅展示双方现状。")
    control = execution.control(db, key, at)
    if window:
        control["recorded"] = window.get("recorded", False)
    else:
        start = _parse(control["started_at"])
    pair = _pair(db, control, at, closing=closing)
    reasons.extend(control["problems"])
    reasons.extend(_valuation_issues(pair, at))
    flows = [flow for flow in control["flows"] if start < _parse(flow["at"]) <= at]
    result = dict(**pair, window=window, flows=flows, comparable=not reasons,
                  reasons=list(dict.fromkeys(reasons)), difference=None, actual_gain=None,
                  hold_gain=None, drawdown=None)
    if not reasons:
        external = sum(_units(flow["amount"]) for flow in flows)
        for side in ("actual", "hold"):
            opening = _units(window["opening"][side]["net_value"])
            result[side + "_gain"] = _money(_units(pair[side]["net_value"]) - opening - external)
        result["difference"] = _money(_units(pair["actual"]["net_value"]) - _units(pair["hold"]["net_value"]))
        result["drawdown"] = _drawdown(db, window, pair, flows)
    return result


def _backtest(db, data, now):
    portfolio._fields(data, "asset_id", "benchmark_id", "start_at", "end_at", "capital", "fee_bps",
                      "slippage_bps", "lot", "rule", "lookback", "recorded", "source")
    params = data.copy()
    recorded = _recorded(data)
    params.pop("recorded", None)
    source = portfolio._text(params.pop("source"), "行情来源", 120) if "source" in params else None
    if any(params.get(k) is None for k in ("asset_id", "benchmark_id", "start_at", "end_at")):
        return history.backtest([], [], params)
    start = _instant(params["start_at"], now, "回测起点")
    end = _instant(params["end_at"], now, "回测终点")
    if end <= start:
        raise Invalid("回测终点须晚于起点。")
    params.update(start_at=start.isoformat(), end_at=end.isoformat())
    series = []
    for field, kinds, label in (("asset_id", ("stock", "etf"), "标的"), ("benchmark_id", ("index",), "基准")):
        key = params[field]
        asset = portfolio._asset(db, key)
        if (asset["market"] not in ("SH", "SZ", "BJ") or asset["currency"] != "CNY"
                or asset["kind"] not in kinds or not all(portfolio._valid(asset, _day(t).isoformat())
                                                         for t in (start, end))):
            return {"comparable": False, "reasons": [f"{label}的市场、币种、品种或有效期不支持该区间。"]}
        visible = market.history(db, key, start, end, close_only=True, point_in_time=True,
                                 source=source, recorded=recorded)
        # 两侧同一天都只有晚到的收盘版本时，直接比较筛后日期会一起漏掉这一天。
        all_rows = market.history(db, key, start, end, close_only=True, source=source)
        delayed = {_day(_parse(r["as_of"])) for r in all_rows} - {_day(_parse(r["as_of"])) for r in visible}
        if delayed:
            return {"comparable": False, "reasons": [f"{label}在 {min(delayed)} 没有按期可见的收盘版本。"]}
        series.append(visible)
    try:
        result = history.backtest(*series, params)
    except ValueError as error:
        raise Invalid(str(error)) from None
    if result["comparable"]:
        result["params"]["recorded"] = recorded
        if source is not None:
            result["params"]["source"] = source
        first = result["path"][0]["date"]
        last = result["path"][-1]["date"]
        result["coverage"] = dict(first=first, last=last, samples=result["days"])
        if first != _day(start).isoformat() or last != _day(end).isoformat():
            result["limitations"].append("观察边界缺少收盘样本，结果仅覆盖首尾共同样本之间。")
        if not recorded:
            result["limitations"].append("按公开可得时间回放，允许事后补入历史资料。")
    return result


def handle(db, action, data, now):
    if not isinstance(action, str) or action not in READS | WRITES or not isinstance(data, dict):
        raise Invalid("请检查分析操作和提交内容。")
    if action == "valuation":
        portfolio._fields(data, "account_id", "stress_pct")
        return _valuation(db, data.get("account_id"), now, _stress(data.get("stress_pct", "10")))
    functions = {"snapshots": _snapshots, "lock": _lock, "windows": _windows,
                 "comparison": _comparison, "backtest": _backtest}
    return functions[action](db, data, now)
