"""校验访客摘要，向全新目录导出纯静态站点。此模块不连接后台。"""

import argparse
from datetime import date
import json
from pathlib import Path
import re
import sys
import unicodedata


ASSETS = ("index.html", "public.css", "public.js", "coast.svg")
GROUPS = ("stock", "etf", "cash")
MODES = {"off": (), "ratio": ("portfolio",), "notes": ("notes",), "both": ("portfolio", "notes")}


def _fields(record, *keys):
    if type(record) is not dict or record.keys() != set(keys):
        raise ValueError("请核对公开模式及对应字段。")


def _day(value, latest=None):
    if type(value) is str and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        try:
            if date.fromisoformat(value).isoformat() == value and (latest is None or value <= latest):
                return value
        except ValueError:
            pass
    raise ValueError("请使用有效的年-月-日日期，内容日期不能晚于公开日。")


def _text(value, limit):
    if (type(value) is not str or not 1 <= len(value) <= limit or not value.strip()
            or any(unicodedata.category(c) in ("Cc", "Cf", "Cs", "Zl", "Zp") for c in value)):
        raise ValueError(f"请用一行不超过 {limit} 字的公开文字。")
    # 拦下常见的误贴。语义、身份线索和间接披露仍需本人逐句核对。
    compact = "".join(unicodedata.normalize("NFKC", value).lower().split())
    if re.search(r"[¥$€£@<>]|://|data:|[a-f0-9]{32}|\d{7}|"
                 r"(?:余额|总资产|总额|本金|净值|股数|份额|持仓数量|成交价|金额|人民币|cny|usd|hkd)[:=约为]*\d|"
                 r"\d(?:股|份|手)|"
                 r"[\d零〇一二两三四五六七八九十百千万亿壹贰叁肆伍陆柒捌玖拾佰仟萬億](?:[万亿千百萬億仟佰])?"
                 r"(?:元|圆|圓|块钱|港元|美元|人民币|股|份(?![\u4e00-\u9fff])|份基金|手(?!资料)|万|亿|萬|億)", compact):
        raise ValueError("请移除公开文字中的金额、数量、长编号、链接或标记后再预览。")
    return value.strip()


def _notes(records, published):
    if type(records) is not list or not 1 <= len(records) <= 24:
        raise ValueError("每版请单独撰写 1 至 24 则公开摘要。")
    result = []
    for note in records:
        _fields(note, "kind", "date", "title", "summary")
        if note["kind"] not in ("research", "strategy", "review"):
            raise ValueError("公开文字仅支持研究、策略与复盘。")
        result.append({"kind": note["kind"], "date": _day(note["date"], published),
                       "title": _text(note["title"], 48), "summary": _text(note["summary"], 240)})
    return sorted(result, key=lambda note: note["date"], reverse=True)


def _portfolio(record, published):
    _fields(record, "weights", "positions_on", "quoted_on", "conditional")
    weights = record["weights"]
    _fields(weights, *GROUPS)
    if (any(type(v) is not int or not 0 <= v <= 100 for v in weights.values())
            or sum(weights.values()) != 100 or type(record["conditional"]) is not bool):
        raise ValueError("请核对比例合计与估算条件。")
    held = _day(record["positions_on"], published)
    quoted = record["quoted_on"]
    if quoted is not None:
        quoted = _day(quoted, published)
        if held != quoted and not record["conditional"]:
            raise ValueError("不同时点的持仓与行情须注明估算条件。")
    elif weights["cash"] != 100:
        raise ValueError("缺少行情日期。")
    return {"weights": {key: weights[key] for key in GROUPS}, "positions_on": held,
            "quoted_on": quoted, "conditional": record["conditional"]}


def validate(summary):
    """只返回当前模式允许的字段。输入与结果互不共享可变对象。"""
    mode = summary.get("mode") if type(summary) is dict else None
    if type(mode) is not str or mode not in MODES:
        raise ValueError("请选择有效的公开模式。")
    if mode == "off":
        _fields(summary, "mode")
        return {"mode": "off"}
    _fields(summary, "mode", "published_on", *MODES[mode])
    published = _day(summary["published_on"])
    result = {"mode": mode, "published_on": published}
    if "portfolio" in MODES[mode]:
        result["portfolio"] = _portfolio(summary["portfolio"], published)
    if "notes" in MODES[mode]:
        result["notes"] = _notes(summary["notes"], published)
    return result


def parse(raw):
    """拒绝重名字段，防止同一份摘要在不同读取端解释成不同的内容。"""
    def unique(pairs):
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise ValueError("公开摘要中的字段不能重名。")
        return obj

    return json.loads(raw, object_pairs_hook=unique)


def export(summary, destination):
    """拒绝覆盖已有目录，绝不递归复制源码、配置或运行文件。"""
    body = json.dumps(validate(summary), ensure_ascii=False, allow_nan=False) + "\n"
    root = Path(__file__).resolve().parent
    files = {}
    for name in ASSETS:
        path = root / name
        if path.is_symlink() or not path.is_file():
            raise ValueError("请先核对静态资源。")
        files[name] = path.read_bytes()
    target = Path(destination)
    target.mkdir()
    for name, content in files.items():
        with (target / name).open("xb") as output:
            output.write(content)
    with (target / "summary.json").open("x", encoding="utf-8") as output:
        output.write(body)


def main():
    parser = argparse.ArgumentParser(description="从标准输入读取访客摘要，导出到一个全新目录。")
    parser.add_argument("directory")
    args = parser.parse_args()
    try:
        raw = sys.stdin.buffer.read(131073)
        if len(raw) > 131072:
            raise ValueError
        export(parse(raw.decode("utf-8")), args.directory)
    except (OSError, ValueError, RecursionError):
        parser.error("导出失败。请检查摘要内容与目标目录，勿发布不完整的文件。")


if __name__ == "__main__":
    main()
