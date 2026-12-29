"""在新建的虚构实例中按模拟时钟走完一轮。这个入口不接收插件请求。"""

from datetime import timedelta

from journal.store import Invalid

from .common import encode, utcnow, writable_file


def exercise(service):
    root = service.store.directory
    if (set(p.name for p in root.iterdir()) != {"journal.sqlite3"} or service.store.entries()
            or any(service.store.module("portfolio", "state", {}).values())
            or any(service.store.module("research", "list", {}).values())):
        raise Invalid("练习只在全新空实例中运行。")
    day = utcnow().replace(hour=7, minute=0, second=0, microsecond=0)
    monday = day - timedelta(days=day.weekday() + 7)
    tuesday, wednesday = (monday + timedelta(days=i) for i in (1, 2))
    end = wednesday + timedelta(minutes=10)
    clock = monday - timedelta(minutes=10)

    def read(action, **data):
        return service.call("read", {"action": action, "data": data}, now=clock)

    def record(action, **data):
        nonlocal clock
        clock += timedelta(seconds=1)
        preview = service.call("preview", {"action": action, "data": data}, now=clock)
        return service.call("confirm", {"ticket": preview["ticket"]}, now=clock)

    def asset(name, market, kind, code):
        return record("portfolio.asset", market=market, kind=kind, code=code, name=name, currency="CNY",
                      valid_from=(monday.date() - timedelta(days=365)).isoformat())["id"]

    stock = asset("风屿机电", "SH", "stock", "DEMO01")
    fund = asset("潮汐风电", "SZ", "etf", "DEMO02")
    index = asset("海岸设备指数", "SH", "index", "DEMO03")
    account = record("portfolio.account", name="海风练习", kind="paper", currency="CNY")["id"]
    record("portfolio.reconcile", account_id=account, version=0, source="虚构练习单", cash="4000.00",
           as_of=clock.isoformat(), positions=[{"asset_id": stock, "quantity": 200, "available": 200},
                                               {"asset_id": fund, "quantity": 1000, "available": 1000}])

    # 素材由真正的文件采集器逐批读取。只给这个练习实例配置一个本地来源。
    (root / "feeds").mkdir(mode=0o700)
    config = {"feeds": [{"enabled": True, "name": "虚构周报", "file": "coast.json", "interval_seconds": 300}]}
    writable_file(root / "feeds.json", encode(config).encode())

    def collect(instant, prices, extra=()):
        nonlocal clock
        clock = instant
        rows = [dict(kind="quote", asset_id=key, price=price, session="close")
                for key, price in zip((stock, fund, index), prices)] + list(extra)
        for row in rows:
            row.setdefault("as_of", clock.isoformat())
            row["available_at"] = clock.isoformat()
        writable_file(root / "feeds" / "coast.json", encode({"rows": rows}).encode())
        report = service.tick(now=clock)
        if not all(job["ok"] for job in report.values()) or report["feeds"]["result"]["inserted"] != len(rows):
            raise Invalid("练习数据采集、估值或观察异常。")
        return report["watch"]["result"]["triggered"]

    collect(monday, ("20", "2", "1000"), [
        {"kind": "report", "asset_id": stock, "period": "half", "revenue": "900", "net_profit": "120",
         "operating_cash_flow": "84", "as_of": (monday - timedelta(days=40)).isoformat()},
        {"kind": "valuation", "asset_id": stock, "pe_ttm": "12.4", "pb": "1.3"},
        {"kind": "holdings", "asset_id": fund, "scope": "partial", "components": [{"asset_id": stock, "weight": "10.2"}]},
    ])
    topic = record("research.topic", title="海上风电交付", judgment="签单已经落地，安装节奏仍待核对。",
                   evidence="设备排期已公布。", counter="部分海域受天气影响。", invalidation="两条产线同时延期。")
    for key in (stock, fund, index):
        record("study.link", topic_id=topic["id"], version=1, asset_id=key, linked=True)
    record("study.evidence", topic_id=topic["id"], version=1, stance="counter", source="虚构项目简报",
           available_at=monday.isoformat(), body="第二个项目还未披露验收日。")
    proposal = record("research.propose", title="核对重复暴露", statement="交付延期时，试着降低重复的主题敞口。",
                      reason="个股也在基金的成分里。", counter="基金可能换仓。", test="比较同一观察窗内的净额。")
    trial = record("study.trial", rule_id=proposal["id"], version=1, horizon_days=2,
                   benchmark="保持原仓位", criterion="账户期末净值高于持有对照")
    views = []
    for viewpoint, judgment, forecast in (("person", "先减少重复仓位。", "met"),
                                          ("model", "排期尚有不确定性。", "uncertain"),
                                          ("research", "等待验收，保留原仓位。", "missed")):
        views.append(record("study.view", topic_id=topic["id"], version=1, viewpoint=viewpoint, judgment=judgment,
                            invalidation="两个项目都按时通过验收。", trial_id=trial["id"], prediction=forecast)["id"])
    decision = record("journal.choice", refs=[dict(topic, kind="topic")], stage="intent", asset_ids=[stock, fund],
                      words="计划减持潮汐风电，保留风屿机电。", alternatives="保持原仓位，等到周三收盘。",
                      materials="已披露部分成分，完整重叠程度未知。")
    sample = record("study.sample", trial_id=trial["id"], entry_id=decision["id"], views=views)
    hold = record("execution.hold", account_id=account, name="原仓持有对照")
    window = record("analysis.lock", hold_id=hold["hold_id"], decision_id=decision["id"], end_at=end.isoformat(),
                    alternative="保持原仓位，现金留在账户。", price_rule="收盘估值", recorded=True)
    record("watch.add", asset_id=fund, field="price", op="lte", value="1.90", expires_at=end.isoformat())

    clock = tuesday - timedelta(hours=5, minutes=25)

    def report(action, **data):
        return record("execution." + action, account_id=account, source="虚构回报", at=clock.isoformat(), **data)

    report("order", order_id="SALE", asset_id=fund, side="sell", quantity=1000, limit_price="2",
           decision_id=decision["id"])
    for event_id, quantity, fee in (("FIRST", 300, "1"), ("SECOND", 200, "2")):
        report("fill", order_id="SALE", event_id=event_id, quantity=quantity, price="2", fee=fee, reference_price="2")
    report("cancel", order_id="SALE", event_id="CANCEL", reason="撤销剩余委托。")
    triggered = collect(tuesday, ("19", "1.90", "950"))
    clock += timedelta(minutes=1)
    report("flow", event_id="DEPOSIT", amount="500")
    clock = wednesday - timedelta(hours=5)
    report("corporate", event_id="DIVIDEND", asset_id=stock, dividend_per_share="0.10")
    triggered += collect(wednesday, ("18", "1.80", "900"))
    clock = end + timedelta(minutes=1)
    record("research.topic", **topic, title="海上风电交付", judgment="第二个项目延期，等待新排期。")
    before = read("study.review", sample_id=sample["id"])
    if before["phase"] != "blind" or "choice" in before:
        raise Invalid("练习复盘的第一步应只展示当时材料。")
    record("study.rethink", sample_id=sample["id"], awareness="unknown", rethink="先减少重复风险，等新的排期。")
    comparison = read("analysis.comparison", window_id=window["window_id"])
    if not comparison["comparable"] or comparison["difference"] != "97.00":
        raise Invalid("合成回报与手算结果不一致。请核对共同资金流和费用。")
    replay = read("analysis.backtest", asset_id=fund, benchmark_id=index, rule="buy_hold", recorded=True,
                  capital="10000", lot=100, fee_bps=1, slippage_bps=2, start_at=monday.isoformat(), end_at=end.isoformat())
    if not replay["comparable"]:
        raise Invalid("合成行情未覆盖指数回测。")
    record("study.assess", sample_id=sample["id"], result="met", adherence="followed", basis="虚构结算单和对照净值",
           execution="卖出三百份和两百份，余单撤销。", conclusion="本次少亏九十七元，单个样本不能证明规则有效。")
    history = read("execution.history", account_id=account)
    actual = comparison["actual"]
    dates = [day.date().isoformat() for day in (monday, tuesday, wednesday)]
    record("publication.publish", version=0, mode="both", portfolio={"account_id": account, "version": actual["version"]},
           notes=[{"kind": "research", "date": dates[0], "title": "海上风电的交付节奏",
                   "summary": "设备已经排产，海上安装仍取决于天气。下一次核对以项目验收公告为准。"},
                  {"kind": "strategy", "date": dates[1], "title": "个股和基金，重叠了多少？",
                   "summary": "基金披露的重仓名单里也有设备公司。先核对两边共同的风险，未披露部分保留未知。"},
                  {"kind": "review", "date": dates[2], "title": "在回看涨跌之前，重新做一次选择",
                   "summary": "只看当时的项目排期，先写下自己的判断。再比较实际成交与继续持有，单次结果留作观察。"}])
    result = {"案例": "虚构海上风电组合", "决定数": history["decision_count"], "成交份额": history["orders"][0]["filled"],
              "条件命中次数": triggered, "期末净值": actual["net_value"], "持有对照": comparison["hold"]["net_value"],
              "扣除资金流后的损益": comparison["actual_gain"], "相对持有少亏": comparison["difference"],
              "区间回撤基点": {"账户": comparison["drawdown"]["actual_bps"], "持有": comparison["drawdown"]["hold_bps"]},
              "回测共同样本日": replay["days"], "复盘完成数": read("study.performance", trial_id=trial["id"])["completed"],
              "展示比例": service.public()["portfolio"]["weights"]}
    lesson = {"account": account, "version": actual["version"], "at": wednesday.isoformat(), "presets": {
        stock: {"price": "18", "sell": "100"}, fund: {"price": "1.80", "sell": "250"}}}
    return result, lesson
