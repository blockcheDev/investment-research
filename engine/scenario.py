"""同币种股票和场内基金的共同涨跌假设。金额在合计后舍入到分。"""

import re


MICROS_PER_CENT = 10_000
BASIS_POINTS = 10_000


def _decimal(value, width, digits, label):
    if not isinstance(value, str) or not re.fullmatch(rf"[0-9]{{1,{width}}}(\.[0-9]{{1,{digits}}})?", value):
        raise ValueError(f"{label}最多 {width} 位整数、{digits} 位小数。")
    whole, _, fraction = value.partition(".")
    return int(whole + fraction.ljust(digits, "0"))


def _round(numerator, denominator):
    value = (abs(numerator) + denominator // 2) // denominator
    return -value if numerator < 0 else value


def compare(rows, percent, fees):
    """只消费已核对的持仓和显式假设。金额以整数分的十进制字符串返回。"""
    if not isinstance(rows, list) or not rows:
        raise ValueError("请至少选择一项持仓。")
    move = _decimal(percent, 3, 2, "涨跌幅")
    if not 0 < move <= BASIS_POINTS:
        raise ValueError("涨跌幅须大于 0 且不超过 100%。")
    fee = _decimal(fees, 12, 2, "总费用")
    total = sale = 0
    uncertain = False
    seen = set()
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("请检查持仓项目。")
        key = row.get("asset_id")
        if not isinstance(key, str) or not key or key in seen:
            raise ValueError("持仓标识有误或重复。")
        seen.add(key)
        size, available = row.get("quantity"), row.get("available")
        if (type(size) is not int or not 0 < size < 10**12 or
                available is not None and (type(available) is not int or not 0 <= available <= size)):
            raise ValueError("请先核对持有和可用数量。")
        price = _decimal(row.get("price"), 9, 6, "参考价")
        if not price:
            raise ValueError("参考价须大于 0。")
        sell = row.get("sell")
        if not isinstance(sell, str) or not re.fullmatch("[0-9]{1,12}", sell):
            raise ValueError("请填入整数减持数量，保留的项目填 0。")
        quantity = int(sell)
        if quantity > (size if available is None else available):
            raise ValueError("减持数量超过持有数量或已知可用数量。")
        if quantity and available is None:
            uncertain = True
        total += price * size
        sale += price * quantity
    if not sale:
        raise ValueError("请输入至少一项拟减数量。")
    if fee * MICROS_PER_CENT > sale:
        raise ValueError("总费用超过减持金额，请检查单位。")

    def outcome(rate):
        scale = MICROS_PER_CENT * BASIS_POINTS
        hold = _round(total * rate, scale)
        # 费用与净变动一起舍入。扣费跨过零点时，先舍入会差一分。
        reduce = _round((total - sale) * rate - fee * scale, scale)
        return {"hold": str(hold), "reduce": str(reduce), "difference": str(reduce - hold)}

    return {
        "value": str(_round(total, MICROS_PER_CENT)),
        "proceeds": str(_round(sale, MICROS_PER_CENT) - fee),
        "fee": str(fee), "uncertain": uncertain,
        "down": outcome(-move), "flat": outcome(0), "up": outcome(move),
    }
