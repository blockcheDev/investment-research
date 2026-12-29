"""人民币现货回报的整数计算。单价到微元，逐笔结算到分。"""

import re


def units(value, places, width, *, signed=False):
    if type(value) is int:
        value = str(value)
    sign = "-?" if signed else ""
    if not isinstance(value, str) or not re.fullmatch(
        rf"{sign}[0-9]{{1,{width}}}(\.[0-9]{{1,{places}}})?", value
    ):
        raise ValueError(f"金额须用十进制，整数最多 {width} 位，小数最多 {places} 位。")
    whole, _, fraction = value.partition(".")
    return int(whole + fraction.ljust(places, "0"))


def decimal(number, places=2):
    whole, fraction = divmod(abs(number), 10 ** places)
    return f"{'-' if number < 0 else ''}{whole}.{fraction:0{places}d}"


def cents(value, *, signed=False):
    return units(value, 2, 12, signed=signed)


def price(value):
    amount = units(value, 6, 9)
    if amount <= 0:
        raise ValueError("价格或每份分红须大于零。")
    return amount


def _round(value, divisor):
    result = (abs(value) + divisor // 2) // divisor
    return -result if value < 0 else result


def proceeds(unit_price, quantity):
    return _round(price(unit_price) * quantity, 10_000)


def execution(order, fill):
    """不利滑点为正，已体现在成交价中。仅在费用已知时给出净现金变动。"""
    side = 1 if order["side"] == "buy" else -1
    size = fill["quantity"]
    actual = price(fill["price"])
    limit = order["limit_price"]
    if limit is not None and side * (actual - price(limit)) > 0:
        raise ValueError("成交价超出委托限价。")
    gross = proceeds(fill["price"], size)
    reference = fill["reference_price"]
    slip = None if reference is None else decimal(_round(side * (actual - price(reference)) * size, 10_000))
    net = None if fill["fee"] is None else decimal(-side * gross - cents(fill["fee"]))
    return dict(notional=decimal(gross), cash_change=net, slippage=slip, quantity_change=side * size)


def totals(events):
    """只合计同账户、同标的、同方向的成交。多笔汇总时不二次估费。"""
    fills = [item for item in events if item["kind"] == "fill"]
    filled = sum(item["quantity"] for item in fills)

    def total(field):
        if not fills or any(item[field] is None for item in fills):
            return None
        return decimal(sum(units(item[field], 2, 24, signed=True) for item in fills))

    volume = sum(price(item["price"]) * item["quantity"] for item in fills)
    return dict(filled=filled, fill_count=len(fills),
                average_price=decimal(_round(volume, filled), 6) if filled else None,
                fee=total("fee"), slippage=total("slippage"), notional=total("notional"),
                cash_change=total("cash_change"))


def summarize(order, events):
    summary = totals(events)
    filled = summary["filled"]
    remaining = order["quantity"] - filled
    if remaining < 0:
        raise ValueError("累计成交超过委托数量。")
    terminal = [item for item in events if item["kind"] in ("cancel", "reject")]
    if len(terminal) > 1 or (terminal and not remaining):
        raise ValueError("委托已结束，请核对回报。")
    status = "filled" if not remaining else "partial" if filled else "open"
    if terminal:
        last, = terminal
        if last["kind"] == "reject" and filled:
            raise ValueError("已有成交，无法将整笔委托记为拒单。")
        status = "cancelled" if last["kind"] == "cancel" else "rejected"
    return dict(order, status=status, unfilled=remaining, **summary)


def split(quantity, numerator, denominator):
    scaled, remainder = divmod(quantity * numerator, denominator)
    if remainder or scaled >= 10**12:
        raise ValueError("拆并后存在零碎份额或数量过大，请按实际回报核对。")
    return scaled
