"""只给新建的临时库写入虚构教学案例。"""

from datetime import datetime, timedelta, timezone

from .store import Invalid


def seed(store):
    def portfolio(action, **data):
        return store.module("portfolio", action, data)

    def research(action, **data):
        return store.module("research", action, data)

    if store.entries() or any(portfolio("state").values()) or any(research("list").values()):
        raise Invalid("练习需要新的临时数据目录。")
    now = datetime.now(timezone.utc).replace(second=0, microsecond=0)
    then = (now - timedelta(days=2)).isoformat()
    start = (now.date() - timedelta(days=365)).isoformat()
    stock = portfolio("asset", market="SH", kind="stock", code="DEMO01", name="风屿机电",
                      currency="CNY", valid_from=start)["id"]
    fund = portfolio("asset", market="SZ", kind="etf", code="DEMO02", name="潮汐风电",
                     currency="CNY", valid_from=start)["id"]
    account = portfolio("account", name="海风练习", kind="paper", currency="CNY")["id"]
    balance = dict(account_id=account, version=0, as_of=then, source="虚构练习单", cash="4000.00", positions=[
        {"asset_id": stock, "quantity": 200, "available": 200},
        {"asset_id": fund, "quantity": 1000, "available": 1000},
    ])
    preview = portfolio("preview", **balance)
    portfolio("confirm", **balance, token=preview["token"], confirm="确认")
    topic = research("topic", title="海上风电交付", judgment="签单已落地，交付节奏仍待核对。",
                     evidence="风屿机电公布中标消息。", counter="另一处项目的安装进度放缓。",
                     invalidation="若项目延期，重新评估交付时间。")
    proposal = research("propose", title="同时看两边", statement="调整仓位前，把一起涨和一起跌的代价都算一遍。",
                        reason="通过同一主题的股票和基金，可能重复承担风险。", test="记录假设和费用，再回看实际偏差。")
    rule = research("activate", **proposal, confirm="启用")
    later = (now.date() + timedelta(days=7)).isoformat()
    store.change("choice", dict(asset_ids=[stock, fund], stage="hold", topics=["海上风电"],
                                words="先等两份交付安排，再决定要不要调整。", alternatives="各减一半，或者继续等待。",
                                refs=[dict(topic, kind="topic"), dict(rule, kind="rule")],
                                check_date=later, next_check="核对实际安装节点。"))
    research("topic", **topic, title="海上风电交付", judgment="第一份排期已经公开，第二份仍待确认。",
             evidence="风屿机电公布首批设备的安装计划。", counter="安装计划仍有变动的可能。",
             invalidation="若实际开工晚于计划两周，复查原判断。", check_date=later)
    research("propose", title="对照实际执行", statement="复盘时另外核对实际成交与原先计划的差别。",
             counter="只有意向时不推断成交。")
    return {"account": account, "at": now.isoformat(), "presets": {
        stock: {"price": "20", "sell": "100"}, fund: {"price": "2", "sell": "500"},
    }}
