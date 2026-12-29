"""按东八区样本日回放收盘信号。报价用万分之一元，成交价用亿分之一元，余额用分。"""

from datetime import datetime, timedelta, timezone
import re
from typing import NamedTuple


_EAST = timezone(timedelta(hours=8))
_BPS = 10_000
_PER_CENT = 100
_FILL_PER_CENT = _PER_CENT * _BPS
_SAFE_INTEGER = 2**53 - 1
_FIELDS = ("asset_id", "price", "source", "as_of", "available_at", "recorded_at")
_REQUIRED = {
    "asset_id": "标的标识", "benchmark_id": "指数标识", "start_at": "开始时点",
    "end_at": "结束时点", "capital": "本金", "fee_bps": "费率", "slippage_bps": "滑点",
    "lot": "每手数量", "rule": "规则",
}


class _Close(NamedTuple):
    price: int
    quote: dict
    at: datetime
    delayed: bool


def _round(amount, scale):
    nearest = (abs(amount) + scale // 2) // scale
    return -nearest if amount < 0 else nearest


def _fixed(units, digits=2):
    whole, fraction = divmod(abs(units), 10 ** digits)
    return ("-" if units < 0 else "") + f"{whole}.{fraction:0{digits}d}"


def _positive(text, digits, label):
    if not isinstance(text, str) or not re.fullmatch(rf"[0-9]{{1,12}}(\.[0-9]{{1,{digits}}})?", text):
        raise ValueError(f"{label}须用十进制字符串，最多 12 位整数和 {digits} 位小数。")
    whole, _, fraction = text.partition(".")
    units = int(whole + fraction.ljust(digits, "0"))
    if not units:
        raise ValueError(f"{label}须大于零。")
    return units


def _local(text, label):
    try:
        if isinstance(text, str) and text.endswith(("Z", "+00:00")):
            stamp = datetime.fromisoformat(text.replace("Z", "+00:00"))
            if stamp.tzinfo is not None:
                return stamp.astimezone(_EAST)
    except (ValueError, OverflowError):
        pass
    raise ValueError(f"{label}须为 UTC 时点。")


def _parameters(p):
    for key in ("asset_id", "benchmark_id"):
        if not isinstance(p[key], str) or not re.fullmatch("[0-9a-fA-F]{32}", p[key]):
            raise ValueError(f"{_REQUIRED[key]}格式有误。")
    start = _local(p["start_at"], "开始时点")
    end = _local(p["end_at"], "结束时点")
    if start > end:
        raise ValueError("开始时点不能晚于结束时点。")
    for key in ("fee_bps", "slippage_bps"):
        if type(p[key]) is not int or not 0 <= p[key] < _BPS:
            raise ValueError(f"{_REQUIRED[key]}须为 0 到 9999 的整数基点。")
    if type(p["lot"]) is not int or not 0 < p["lot"] < 10**12:
        raise ValueError("每手数量须为不超过 12 位的正整数。")
    if p["rule"] == "ma":
        if type(p["lookback"]) is not int or p["lookback"] <= 0:
            raise ValueError("均线窗口须为正整数。")
    elif p["rule"] != "buy_hold" or "lookback" in p:
        raise ValueError("规则仅支持 buy_hold 和 ma，只有 ma 可指定均线窗口。")
    return start, end, _positive(p["capital"], 2, "本金")


def _daily(rows, key, start, end, label):
    samples = {}
    previous = start
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError(f"{label}报价格式有误。")
        at = _local(row.get("as_of"), f"{label}报价时点")
        if not start <= at <= end:
            continue
        day = at.date().isoformat()
        if at < previous:
            raise ValueError(f"{label}报价未按时点升序排列。")
        previous = at
        if row.get("asset_id") != key:
            raise ValueError(f"{day} 的{label}标识不匹配。")
        if not isinstance(row.get("source"), str) or not row["source"].strip():
            raise ValueError(f"{day} 的{label}缺少报价来源。")
        visible = _local(row.get("available_at"), f"{day} 的{label}可用时点")
        if visible < at:
            raise ValueError(f"{day} 的{label}可用时点早于报价时点。")
        if visible.date() != at.date():
            raise ValueError(f"{day} 的{label}报价延迟到次日或更晚才可见。")
        if visible > end:
            raise ValueError(f"截至结束时点，{day} 的{label}报价仍不可见。")
        _local(row.get("recorded_at"), f"{day} 的{label}记录时点")
        price = _positive(row.get("price"), 4, f"{day} 的{label}报价")
        samples[day] = _Close(price, {field: row[field] for field in _FIELDS}, at, visible > at)
    return samples


def _fill(side, price, cash, position, p):
    direction = 1 if side == "buy" else -1
    execution = price * (_BPS + direction * p["slippage_bps"])
    quantity = position
    if side == "buy":
        # 手续费和成交额分别四舍五入到分。两个上界都排除恰好向上进位的半分。
        budget = (cash * _BPS + _BPS // 2 - 1) // (_BPS + p["fee_bps"])
        if budget:
            limit = budget * _FILL_PER_CENT + _FILL_PER_CENT // 2 - 1
            quantity = limit // (execution * p["lot"]) * p["lot"]
    amount = _round(quantity * execution, _FILL_PER_CENT)
    fee = _round(amount * p["fee_bps"], _BPS)
    slip = abs(amount - _round(quantity * price, _PER_CENT))
    cash -= direction * amount + fee
    trade = dict(side=side, quantity=quantity, price=_fixed(execution, 8), amount=_fixed(amount),
                 fee=_fixed(fee), slippage=_fixed(slip), cash=_fixed(cash))
    return trade, cash, position + direction * quantity, fee, slip


def _unavailable(reason):
    return {"comparable": False, "reasons": [reason]}


def backtest(asset_quotes, benchmark_quotes, params):
    """给定同币种、同区间的收盘报价。按当日可见版本取样，收盘信号在下一样本日执行。"""
    if not isinstance(params, dict) or not all(isinstance(rows, list) for rows in (asset_quotes, benchmark_quotes)):
        raise ValueError("回测需要两份报价列表和一组参数。")
    fields = _REQUIRED.copy()
    if params.get("rule") == "ma":
        fields["lookback"] = "均线窗口"
    missing = [label for key, label in fields.items() if params.get(key) is None]
    if missing:
        return _unavailable("缺少" + "、".join(missing) + "。")
    start, end, capital = _parameters(params)
    if params["asset_id"] == params["benchmark_id"]:
        return _unavailable("标的和基准指数须分别指定。")
    try:
        asset = _daily(asset_quotes, params["asset_id"], start, end, "标的")
        index = _daily(benchmark_quotes, params["benchmark_id"], start, end, "指数")
    except ValueError as error:
        return _unavailable(str(error))
    if asset.keys() != index.keys():
        day = min(asset.keys() ^ index.keys())
        label = "指数" if day in asset else "标的"
        return _unavailable(f"样本日错位，{day} 缺少{label}收盘价。")
    dates = list(asset)
    window = params.get("lookback", 0)
    if len(dates) < window + 2:
        return _unavailable(f"共同样本不足，仅有 {len(dates)} 日。观察期后还需两日判断信号和估算成交。")

    cash = peak = index_peak = capital
    position = fees = slippage = worst = index_worst = past = 0
    base = index[dates[1]].price
    pending = None
    trades, path = [], []
    for i, day in enumerate(dates):
        price = asset[day].price
        if pending:
            trade, cash, position, fee, slip = _fill(pending, price, cash, position, params)
            if not trade["quantity"]:
                first = price * (_BPS + params["slippage_bps"]) * params["lot"]
                gross = max(1, _round(first, _FILL_PER_CENT))
                required = gross + _round(gross * params["fee_bps"], _BPS)
                return _unavailable(f"{dates[i - 1]} 的买入信号在 {day} 无法成交，余额 {_fixed(cash)} 元"
                                    f"不足一手，计入滑点和费用须预留 {_fixed(required)} 元。")
            if position > _SAFE_INTEGER:
                return _unavailable(f"{day} 的成交数量超出 JSON 接收端可精确表示的整数范围。")
            trade.update(signal_date=dates[i - 1], date=day)
            trades.append(trade)
            fees += fee
            slippage += slip

        # 当天收盘只决定下个样本日的方向。均线窗口到前一日为止。
        pending = None
        if window:
            if i >= window:
                if not position and price * window > past:
                    pending = "buy"
                elif position and price * window < past:
                    pending = "sell"
                past -= asset[dates[i - window]].price
            past += price
        elif i == 0:
            pending = "buy"

        value = cash + _round(position * price, _PER_CENT)
        benchmark = _round(capital * index[day].price, base) if i else capital
        peak, index_peak = max(peak, value), max(index_peak, benchmark)
        drawdown = _round((peak - value) * _BPS, peak)
        index_drawdown = _round((index_peak - benchmark) * _BPS, index_peak)
        worst, index_worst = max(worst, drawdown), max(index_worst, index_drawdown)
        path.append(dict(date=day, asset=asset[day].quote, benchmark=index[day].quote, signal=pending,
                         quantity=position, cash=_fixed(cash), value=_fixed(value),
                         benchmark_value=_fixed(benchmark), difference=_fixed(value - benchmark),
                         drawdown_bps=drawdown, benchmark_drawdown_bps=index_drawdown))

    performance = _round((value - capital) * _BPS, capital)
    index_performance = _round((benchmark - capital) * _BPS, capital)
    if max(performance, index_performance) > _SAFE_INTEGER:
        return _unavailable("收益基点超出 JSON 接收端可精确表示的整数范围。")
    limitations = [
        "按东八区自然日取当日可用的最后收盘价，未复权，未核对交易日历或公司行动。",
        "首日只观察，信号在下一样本日按收盘价加减滑点估算成交，未模拟停牌、涨跌停和流动性。",
        "指数从第二个样本日按点位比例折算本金，无模拟买卖。均线观察期的策略资金保留现金。",
        "闲置现金不计息，期末持仓按收盘价计值，未扣假设平仓费用。",
    ]
    if any(asset[d].delayed or index[d].delayed for d in dates):
        limitations.append("部分收盘价当日延迟可见，信号按当日已发布版本生成。")
    if any(asset[d].at != index[d].at for d in dates):
        limitations.append("部分日期两侧收盘时点不同，按自然日对齐。")
    return {
        "comparable": True, "reasons": [], "days": len(dates),
        "params": {key: params[key] for key in fields},
        "strategy": dict(cash=_fixed(cash), quantity=position, value=_fixed(value), fees=_fixed(fees),
                         slippage=_fixed(slippage), return_bps=performance,
                         max_drawdown_bps=worst),
        "benchmark": dict(value=_fixed(benchmark), start_date=dates[1],
                          return_bps=index_performance, max_drawdown_bps=index_worst),
        "difference": _fixed(value - benchmark), "trades": trades, "path": path,
        "limitations": limitations,
    }
