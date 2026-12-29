"""将委托和回报与同一版本链上的账户余额核对。事务边界由调用者持有。"""

from datetime import datetime
import json

from engine import ledger
from journal import portfolio
from journal.store import Invalid


READS = {"history"}
WRITES = {"order", "fill", "cancel", "reject", "flow", "corporate", "hold"}


def setup(db):
    db.execute("""CREATE TABLE IF NOT EXISTS execution_orders (
        account_id TEXT NOT NULL REFERENCES portfolio_accounts(id),
        order_id TEXT NOT NULL, asset_id TEXT NOT NULL REFERENCES portfolio_assets(id),
        decision_id TEXT, body TEXT NOT NULL, PRIMARY KEY(account_id, order_id)
    )""")
    db.execute("CREATE INDEX IF NOT EXISTS orders_by_decision ON execution_orders(decision_id)")
    db.execute("""CREATE TABLE IF NOT EXISTS execution_events (
        seq INTEGER PRIMARY KEY, account_id TEXT NOT NULL REFERENCES portfolio_accounts(id),
        event_id TEXT NOT NULL, order_id TEXT, asset_id TEXT REFERENCES portfolio_assets(id),
        kind TEXT NOT NULL, pending INTEGER NOT NULL, body TEXT NOT NULL,
        UNIQUE(account_id, event_id),
        FOREIGN KEY(account_id, order_id) REFERENCES execution_orders(account_id, order_id)
    )""")
    db.execute("CREATE INDEX IF NOT EXISTS reports_by_order ON execution_events(account_id,order_id)")
    db.execute("CREATE INDEX IF NOT EXISTS reports_pending ON execution_events(account_id,seq) WHERE pending=1")
    db.execute("""CREATE TABLE IF NOT EXISTS execution_holds (
        hold_id TEXT PRIMARY KEY REFERENCES portfolio_accounts(id),
        account_id TEXT NOT NULL REFERENCES portfolio_accounts(id), started_at TEXT NOT NULL,
        version INTEGER NOT NULL, synced_version INTEGER NOT NULL, start_seq INTEGER NOT NULL
    )""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS retain_order_decision BEFORE DELETE ON events
        WHEN EXISTS (SELECT 1 FROM execution_orders WHERE decision_id=OLD.entry)
        BEGIN SELECT RAISE(ABORT,'委托仍关联这条手记。'); END""")
    # 对照在同一事务内先标记将要写入的版号。其他途径不能向它追加手工核对。
    db.execute("""CREATE TRIGGER IF NOT EXISTS protect_hold BEFORE INSERT ON portfolio_history
        WHEN EXISTS (SELECT 1 FROM execution_holds WHERE hold_id=NEW.account_id
                     AND synced_version<>NEW.version)
        BEGIN SELECT RAISE(ABORT,'自动持有对照不可手工核对。'); END""")


def _dump(item):
    return json.dumps(item, ensure_ascii=False, sort_keys=True)


def _history(db, account_id, *, after=0):
    rows = db.execute("SELECT body FROM portfolio_history WHERE account_id=? AND version>? ORDER BY version DESC",
                      (account_id, after))
    for body, in rows:
        yield json.loads(body)


def _rows(event):
    """只看这一版真正核对的分量，包含明确清零的那一行。"""
    cash = event["cash"]
    if cash["status"] not in ("missing", "unknown"):
        yield "cash", cash["after"]["as_of"]
    for row in event["rows"]:
        if row["status"] != "missing":
            yield row["asset"]["id"], row["after"]["as_of"]


def _pending(db, account_id, at):
    """漏费、账面未知或倒序回报，逐项等到对应的人工核对。"""
    problems = {}
    for body, in db.execute("SELECT body FROM execution_events WHERE account_id=? AND pending=1 ORDER BY seq",
                            (account_id,)):
        event = json.loads(body)
        when = datetime.fromisoformat(event["at"])
        if when <= at:
            balance = event["balance"]
            pending = balance["pending"].copy()
            if balance.get("applied_at") and at < datetime.fromisoformat(balance["applied_at"]):
                for part in balance["changes"]:
                    key = "cash" if part == "cash" else event["asset_id"]
                    pending[key] = "补录变动在后续核对版本生效，无法验证中途余额。"
            for key, verified in balance.get("verified_at", {}).items():
                if at < datetime.fromisoformat(verified):
                    pending[key] = "该时点的补录回报只能由稍后的对账单核实。"
            for key, reason in pending.items():
                if key not in problems or problems[key][0] <= when:
                    problems[key] = (when, reason)
    if problems:
        for revision in _history(db, account_id):
            if "execution" in revision or datetime.fromisoformat(revision["as_of"]) > at:
                continue
            for key, stamp in _rows(revision):
                if key in problems and datetime.fromisoformat(stamp) >= problems[key][0]:
                    del problems[key]
            if not problems:
                break
    return {key: reason for key, (_, reason) in problems.items()}


def needs_position(db, account_id, asset_id, at):
    """只为待补核的分量开放显式零份额核对。"""
    return portfolio._id(asset_id) in _pending(db, portfolio._id(account_id), at)


def snapshot(db, account_id, at):
    """按事实时点取账面版本。补录的事实可以解释过去，不能充当事前依据。"""
    account = portfolio._account(db, account_id)
    if account["as_of"] and datetime.fromisoformat(account["as_of"]) > at:
        event = next((item for item in _history(db, account_id) if datetime.fromisoformat(item["as_of"]) <= at), {})
        cash = event["cash"]["after"] if event else None
        account.update(version=event.get("version", 0), as_of=event.get("as_of"), source=event.get("source"),
                       positions=[row["after"] for row in event.get("rows", []) if row["after"]["quantity"]],
                       cash=cash and cash["amount"], cash_as_of=cash and cash["as_of"],
                       cash_source=cash and cash["source"])
    problems = list(_pending(db, account_id, at).values())
    if db.execute("SELECT 1 FROM execution_holds WHERE hold_id=?", (account_id,)).fetchone():
        problems.extend(_mirror_problems(db, account_id, at))
    return dict(account, problems=list(dict.fromkeys(problems)))


def _instrument(db, key, at):
    asset, = portfolio.bind(db, [key], at)
    if asset["market"] not in ("SH", "SZ", "BJ") or asset["kind"] not in ("stock", "etf") or asset["currency"] != "CNY":
        raise Invalid("交易核算只支持境内人民币股票和场内 ETF。")
    return asset


def _quantity(value):
    quantity = portfolio._number(value)
    if not quantity:
        raise Invalid("数量须为正整数。")
    return quantity


def _price(value):
    return None if value is None else ledger.decimal(ledger.price(value), 6)


def _receipt(action, data, now):
    fields = ["account_id", "source", "at"]
    if action != "order":
        fields.append("event_id")
    options = {
        "order": ("order_id", "asset_id", "decision_id", "side", "quantity", "limit_price"),
        "fill": ("order_id", "quantity", "price", "fee", "reference_price"),
        "cancel": ("order_id", "reason"), "reject": ("order_id", "reason"),
        "flow": ("amount",),
        "corporate": ("asset_id", "split_numerator", "split_denominator", "dividend_per_share", "record_at"),
    }
    portfolio._fields(data, *fields, *options[action])
    item = dict(kind=action, account_id=data["account_id"], source=portfolio._text(data.get("source"), "来源", 120),
                at=portfolio._instant(data.get("at"), now, "回报时点").isoformat())
    if action != "order":
        item["event_id"] = portfolio._text(data.get("event_id"), "回报号", 100)
    if action in ("order", "fill", "cancel", "reject"):
        item["order_id"] = portfolio._text(data.get("order_id"), "委托号", 100)
    if action in ("order", "corporate"):
        item["asset_id"] = portfolio._id(data.get("asset_id"))
    if action == "order":
        if data.get("side") not in ("buy", "sell"):
            raise Invalid("请注明买入或卖出。")
        decision = data.get("decision_id")
        item.update(side=data["side"], quantity=_quantity(data.get("quantity")), limit_price=_price(data.get("limit_price")),
                    decision_id=None if decision is None else portfolio._id(decision))
    elif action == "fill":
        fee = data.get("fee")
        item.update(quantity=_quantity(data.get("quantity")), price=ledger.decimal(ledger.price(data.get("price")), 6),
                    fee=None if fee is None else ledger.decimal(ledger.cents(fee)),
                    reference_price=_price(data.get("reference_price")))
    elif action in ("reject", "cancel"):
        item["reason"] = None if data.get("reason") is None else portfolio._text(data["reason"], "原因", 300)
    elif action == "flow":
        amount = ledger.cents(data.get("amount"), signed=True)
        if not amount:
            raise Invalid("外部资金流不能为零。")
        item["amount"] = ledger.decimal(amount)
    elif "dividend_per_share" in data:
        if "split_numerator" in data or "split_denominator" in data:
            raise Invalid("分红与拆并须分开核对。")
        item["dividend_per_share"] = ledger.decimal(ledger.price(data["dividend_per_share"]), 6)
        item["record_at"] = portfolio._instant(data.get("record_at", item["at"]),
                                               datetime.fromisoformat(item["at"]), "权益登记时点").isoformat()
    else:
        if "record_at" in data:
            raise Invalid("只有分红可以单独指定权益登记时点。")
        item.update(split_numerator=_quantity(data.get("split_numerator")),
                    split_denominator=_quantity(data.get("split_denominator")))
        if item["split_numerator"] == item["split_denominator"]:
            raise Invalid("拆并比例须改变份额。")
    return item


def _order(db, account_id, order_id):
    row = db.execute("SELECT body FROM execution_orders WHERE account_id=? AND order_id=?",
                     (account_id, order_id)).fetchone()
    return json.loads(row[0]) if row else None


def _reports(db, account_id, order_id):
    return [json.loads(body) for body, in db.execute(
        "SELECT body FROM execution_events WHERE account_id=? AND order_id=? ORDER BY seq", (account_id, order_id))]


def _same(stored, item):
    if any(key not in stored or stored[key] != value for key, value in item.items()):
        raise Invalid("同一账户的编号已对应其他内容，请核对原始回报。")


def _create_order(db, item, now):
    key = item["account_id"], item["order_id"]
    old = _order(db, *key)
    if old:
        _same(old, item)
        return dict(duplicate=True, order=ledger.summarize(old, _reports(db, *key)))
    at = datetime.fromisoformat(item["at"])
    _instrument(db, item["asset_id"], at)
    if item["decision_id"]:
        row = db.execute("SELECT body FROM events WHERE entry=? ORDER BY seq LIMIT 1", (item["decision_id"],)).fetchone()
        decision = json.loads(row[0]) if row else {}
        if decision.get("kind") != "choice" or datetime.fromisoformat(decision["occurred_at"]) > at:
            raise Invalid("请选择发生于委托之前的手记。")
        if not decision.get("assets") and item["asset_id"] not in {a["id"] for a in decision.get("instruments", [])}:
            raise Invalid("委托标的与原手记不符。")
    item["recorded_at"] = now.isoformat()
    db.execute("INSERT INTO execution_orders VALUES(?,?,?,?,?)", (*key, item["asset_id"], item["decision_id"], _dump(item)))
    return dict(duplicate=False, order=ledger.summarize(item, []))


def _summary(orders, reports):
    grouped = {}
    for event in reports:
        if event.get("order_id"):
            grouped.setdefault((event["account_id"], event["order_id"]), []).append(event)
    summaries = []
    by_choice = {}
    fields = ("decision_id", "account_id", "asset_id", "side")
    for order in orders:
        events = grouped.get((order["account_id"], order["order_id"]), [])
        summaries.append(ledger.summarize(order, events))
        if order["decision_id"]:
            by_choice.setdefault(tuple(order[key] for key in fields), []).extend(events)
    totals = [dict(zip(fields, key)) | ledger.totals(events) for key, events in by_choice.items()]
    return dict(orders=summaries, events=reports, decision_totals=totals,
                decision_count=len({item["decision_id"] for item in totals}))


def by_decision(db, decision_id):
    """供已完成第一轮重新判断的复盘读取执行事实。"""
    key = portfolio._id(decision_id)
    orders = [json.loads(body) for body, in db.execute(
        "SELECT body FROM execution_orders WHERE decision_id=? ORDER BY rowid", (key,))]
    reports = [json.loads(body) for body, in db.execute("""
        SELECT e.body FROM execution_events e JOIN execution_orders o USING(account_id,order_id)
        WHERE o.decision_id=? ORDER BY e.seq""", (key,))]
    return _summary(orders, reports)


def _coverage(db, account, keys, at, now):
    """现金和各标的可分别核对。人工时点包含同刻回报，连续成交则可同刻发生。"""
    pending = _pending(db, account["id"], now)
    blocked = {key: pending[key] for key in keys if key in pending}
    verified = {}
    if account["as_of"] and datetime.fromisoformat(account["as_of"]) >= at:
        for event in _history(db, account["id"]):
            if datetime.fromisoformat(event["as_of"]) < at:
                break
            for key, stamp in _rows(event):
                if key not in keys:
                    continue
                when = datetime.fromisoformat(stamp)
                if "execution" not in event and when >= at:
                    # 倒序遍历，最后留下每项最早一次足以覆盖该回报的人工核对。
                    verified[key] = stamp
                    blocked.pop(key, None)
                elif when > at and key not in verified:
                    label = "现金" if key == "cash" else "持仓"
                    blocked[key] = f"补录早于已入账的变动，请重新核对{label}。"
    return verified, blocked


def _position(account, key):
    return next((row for row in account["positions"] if row["asset_id"] == key), None)


def _new_position(item, position, balance):
    quantity = position["quantity"] if position else 0
    available = position and position["available"]
    if item["kind"] == "fill":
        change = item["quantity_change"]
        if quantity + change < 0 or available is not None and available + change < 0:
            raise Invalid("卖出数量超过已核对的持有或可用数量，请先核对余额。")
        if change < 0:
            if available is not None:
                available += change
            else:
                balance["warnings"].append("卖出前可用份额未知，无法核实当时交易限制。")
        # 回报不能证明新买的份额何时可卖，已知旧可用量只作保守上限。
        quantity += change
    elif quantity:
        ratio = item["split_numerator"], item["split_denominator"]
        quantity = ledger.split(quantity, *ratio)
        if available is not None:
            available = ledger.split(available, *ratio)
    else:
        return None
    return dict(asset_id=item["asset_id"], quantity=quantity, available=available)


def _write_revision(db, account, item, now, changes, *, mirror):
    """沿用核对历史格式。补录只更新尚未覆盖的分量，并保留每行原始时点。"""
    when = datetime.fromisoformat(item["at"])
    if account["as_of"]:
        when = max(when, datetime.fromisoformat(account["as_of"]))
    new = portfolio._compare(db, account, dict(changes, as_of=when.isoformat(), source=item["source"]), now)
    if new["as_of"] != item["at"]:
        for row in [*new["rows"], new["cash"]]:
            if row["status"] not in ("missing", "unknown"):
                row["after"]["as_of"] = item["at"]
    new.update(recorded_at=now.isoformat(), execution={
        "kind": item["kind"], "event_id": item["event_id"], "account_id": item["account_id"], "at": item["at"]})
    if mirror:
        db.execute("UPDATE execution_holds SET synced_version=? WHERE hold_id=?", (new["version"], account["id"]))
    db.execute("INSERT INTO portfolio_history VALUES (?,?,?)", (account["id"], new["version"], _dump(new)))
    return new["version"]


def _apply(db, account, item, now, *, mirror=False):
    key = item.get("asset_id")
    at = datetime.fromisoformat(item["at"])
    position = _position(account, key)
    is_split = "split_numerator" in item
    dividend = "dividend_per_share" in item
    keys = {key} if is_split else {"cash", key} if item["kind"] == "fill" else {"cash"}
    covered, pending = _coverage(db, account, keys, at, now)
    result = dict(version=account["version"], covered=sorted(covered), verified_at=covered,
                  pending=pending, warnings=[], changes={})
    changes = result["changes"]
    if key in keys and key not in covered and key not in pending:
        if (not position and item["kind"] == "fill" and account["as_of"] and
                ("cash" in covered or datetime.fromisoformat(account["as_of"]) > at)):
            pending[key] = "补录缺此前持有数量，请核对该项持仓。"
        else:
            revised = _new_position(item, position, result)
            if revised:
                changes["positions"] = [revised]

    if "cash" in keys and "cash" not in covered and "cash" not in pending:
        change = item.get("cash_change")
        if dividend:
            record_at = datetime.fromisoformat(item["record_at"])
            eligible = snapshot(db, account["id"], record_at)
            row = _position(eligible, key)
            if not eligible["version"] or key in _pending(db, account["id"], record_at):
                pending["cash"] = "分红时持有份额未核实，请核对现金。"
            else:
                result["eligible_quantity"] = row["quantity"] if row else 0
                change = ledger.decimal(ledger.proceeds(item["dividend_per_share"], result["eligible_quantity"]))
        if "cash" not in pending:
            result["cash_change"] = change
            if change is None:
                pending["cash"] = "成交费用未知，请核对现金。"
            elif account["cash"] is None:
                pending["cash"] = "现金起点未知，请核对现金。"
            elif change != "0.00":
                cash = ledger.cents(account["cash"]) + ledger.units(change, 2, 24, signed=True)
                if not 0 <= cash < 10**14:
                    raise Invalid("变动后现金为负或超出范围，请核对余额与回报金额。")
                changes["cash"] = ledger.decimal(cash)
    if changes:
        result["version"] = _write_revision(db, account, item, now, changes, mirror=mirror)
        if account["as_of"] and datetime.fromisoformat(account["as_of"]) > at:
            result["applied_at"] = account["as_of"]
            result["warnings"].append("补录变动在后续核对版本生效，无法验证中途余额。")
    return result


def _hold(db, account, data, now):
    portfolio._fields(data, "account_id", "name")
    if (not account["version"] or account["cash"] is None or _pending(db, account["id"], now)
            or datetime.fromisoformat(account["as_of"]) > now):
        raise Invalid("请先核对持有和现金，处理欠缺的回报。")
    rows = []
    for position in account["positions"]:
        asset = _instrument(db, position["asset_id"], now)
        rows.append(dict(portfolio._difference(None, position), asset=asset))
    key = portfolio._add_account(db, dict(name=data.get("name"), currency=account["currency"], kind="hold"))["id"]
    start = now.isoformat()
    cash = dict(amount=account["cash"], as_of=account["cash_as_of"], source=account["cash_source"])
    event = dict(account_id=key, version=1, recorded_at=start, as_of=start, source="持有对照起点", correction=False,
                 execution=dict(kind="hold", account_id=account["id"], version=account["version"], at=start),
                 rows=rows, cash=portfolio._difference(None, cash))
    db.execute("INSERT INTO portfolio_history VALUES(?,?,?)", (key, 1, _dump(event)))
    seq, = db.execute("SELECT coalesce(max(seq),0) FROM execution_events").fetchone()
    db.execute("INSERT INTO execution_holds VALUES (?,?,?,?,?,?)", (key, account["id"], start, account["version"], 1, seq))
    return dict(hold_id=key, account_id=account["id"], version=account["version"], started_at=start,
                cash=account["cash"], positions=account["positions"])


def _mirror(db, item, now):
    result = {}
    for key, start in db.execute("SELECT hold_id,started_at FROM execution_holds WHERE account_id=? ORDER BY rowid",
                                 (item["account_id"],)):
        if datetime.fromisoformat(start) > datetime.fromisoformat(item["at"]):
            continue
        # 资金不足、零碎份额等仅使对照不可比，已核实的源账户事实仍应保存。
        try:
            result[key] = _apply(db, portfolio._account(db, key), item, now, mirror=True)
        except ValueError as error:
            result[key] = {"error": str(error)}
    return result


def _mirror_problems(db, hold_id, at):
    problems = []
    for body, in db.execute("""SELECT e.body FROM execution_events e JOIN execution_holds h USING(account_id)
                              WHERE h.hold_id=? AND e.seq>h.start_seq AND e.kind IN ('flow','corporate')""", (hold_id,)):
        event = json.loads(body)
        result = event.get("mirrors", {}).get(hold_id, {})
        if (datetime.fromisoformat(event["at"]) <= at and
                (result.get("error") or result.get("pending") or result.get("warnings"))):
            problems.append("持有对照未能同步资金流或公司行动，请另建对照起点。")
            break
    return problems


def _manual_change(event):
    cash = event["cash"]
    if cash["after"] and (cash["before"] or {}).get("amount") != cash["after"]["amount"]:
        return True
    return any((row["before"] or {}).get("quantity", 0) != row["after"]["quantity"] for row in event["rows"])


def control(db, hold_id, at):
    """核实持有起点后的资金流与账户变动，不给资金未对齐的两侧排胜负。"""
    row = db.execute("SELECT account_id,started_at,version,start_seq FROM execution_holds WHERE hold_id=?",
                     (portfolio._id(hold_id),)).fetchone()
    if not row or datetime.fromisoformat(row[1]) > at:
        raise Invalid("在该时点找不到已建立的持有对照。")
    account_id, stamp, version, seq = row
    start = datetime.fromisoformat(stamp)
    flows = []
    problems = _mirror_problems(db, hold_id, at)
    for revision in _history(db, account_id, after=version):
        if datetime.fromisoformat(revision["as_of"]) <= at and "execution" not in revision and _manual_change(revision):
            problems.append("期间有直接校准的余额变动，无法还原完整路径。")
            break
    for body, in db.execute("SELECT body FROM execution_events WHERE account_id=? AND seq>? ORDER BY seq",
                            (account_id, seq)):
        event = json.loads(body)
        when = datetime.fromisoformat(event["at"])
        if when > at or "balance" not in event:
            continue
        balance = event["balance"]
        if when < start:
            if balance["changes"] or balance["pending"]:
                problems.append("补录的更早变动影响持有起点。")
            continue
        if event["kind"] == "flow":
            flows.append({"at": event["at"], "amount": event["amount"]})
        if event["kind"] == "fill" and event["fee"] is None:
            problems.append("期间存在费用未知的成交。")
        if balance["covered"]:
            problems.append("期间存在先核对后补录的回报，无法验证完整变化路径。")
        problems.extend(balance["pending"].values())
        problems.extend(balance["warnings"])
    flows.sort(key=lambda item: datetime.fromisoformat(item["at"]))
    return dict(account_id=account_id, hold_id=hold_id, started_at=stamp, version=version,
                flows=flows, problems=list(dict.fromkeys(problems)))


def _record(db, account, item, now):
    key = account["id"]
    previous = db.execute("SELECT body FROM execution_events WHERE account_id=? AND event_id=?",
                          (key, item["event_id"])).fetchone()
    at = datetime.fromisoformat(item["at"])
    if previous:
        stored = json.loads(previous[0])
        _same(stored, item)
        result = dict(duplicate=True, event=stored)
        if "order_id" in item:
            result["order"] = ledger.summarize(_order(db, key, item["order_id"]), _reports(db, key, item["order_id"]))
        return result
    item["recorded_at"] = now.isoformat()
    result = dict(duplicate=False, event=item)
    if "order_id" in item:
        order = _order(db, key, item["order_id"])
        if not order or datetime.fromisoformat(order["at"]) > at:
            raise Invalid("回报须对应本账户已发生的委托。")
        reports = _reports(db, key, item["order_id"])
        terminal = next((event for event in reports if event["kind"] != "fill"), None)
        # 迟报可解释撤单前的部分成交。撤单本身仍须有剩余份额，拒单不能有任何成交。
        if terminal and not (item["kind"] == "fill" and terminal["kind"] == "cancel" and
                             at < datetime.fromisoformat(terminal["at"])):
            raise Invalid("委托已撤销或已被拒绝，不能继续入账。")
        item.update(asset_id=order["asset_id"], side=order["side"])
        if item["kind"] == "fill":
            _instrument(db, item["asset_id"], at)
            item.update(ledger.execution(order, item))
        elif any(datetime.fromisoformat(fill["at"]) > at for fill in reports):
            raise Invalid("撤单或拒单时点不能早于已有成交。")
        result["order"] = ledger.summarize(order, [*reports, item])
    elif item["kind"] == "flow":
        item["cash_change"] = item["amount"]
    else:
        _instrument(db, item["asset_id"], at)
        if "record_at" in item:
            _instrument(db, item["asset_id"], datetime.fromisoformat(item["record_at"]))
    if item["kind"] in ("fill", "flow", "corporate"):
        item["balance"] = _apply(db, account, item, now)
    if item["kind"] in ("flow", "corporate"):
        item["mirrors"] = _mirror(db, item, now)
    balance = item.get("balance", {})
    pending = bool(balance.get("pending") or balance.get("applied_at") or balance.get("covered"))
    db.execute("""INSERT INTO execution_events(account_id,event_id,order_id,asset_id,kind,pending,body)
                  VALUES (?,?,?,?,?,?,?)""", (key, item["event_id"], item.get("order_id"), item.get("asset_id"),
                                              item["kind"], pending, _dump(item)))
    return result


def _list(db, account, now):
    key = account["id"]
    orders = [json.loads(body) for body, in db.execute(
        "SELECT body FROM execution_orders WHERE account_id=? ORDER BY rowid", (key,))]
    events = [json.loads(body) for body, in db.execute(
        "SELECT body FROM execution_events WHERE account_id=? ORDER BY seq", (key,))]
    holds = [control(db, hold, now) for hold, in db.execute(
        "SELECT hold_id FROM execution_holds WHERE account_id=? OR hold_id=? ORDER BY rowid", (key, key))]
    return dict(_summary(orders, events), account_id=key, version=account["version"], holds=holds,
                problems=snapshot(db, key, now)["problems"])


def handle(db, action, data, now):
    if not isinstance(action, str) or action not in READS | WRITES or not isinstance(data, dict):
        raise Invalid("请检查执行操作和提交的字段。")
    account = portfolio._account(db, data.get("account_id"))
    if action == "history":
        portfolio._fields(data, "account_id")
        return _list(db, account, now)
    if account["kind"] == "hold" or account["currency"] != "CNY":
        raise Invalid("请使用人民币实盘记录或模拟账户。持有对照不接受交易。")
    if action == "hold":
        return _hold(db, account, data, now)
    try:
        item = _receipt(action, data, now)
        return _create_order(db, item, now) if action == "order" else _record(db, account, item, now)
    except Invalid:
        raise
    except ValueError as error:
        raise Invalid(str(error)) from None
