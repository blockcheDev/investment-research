"""一次选择对应一条时间线。更正与复盘只追加，整条删除须确认。"""

from contextlib import closing
from datetime import date, datetime, timezone
import json
import os
from pathlib import Path
import secrets
import sqlite3
import stat
import unicodedata


ROOT = Path(__file__).resolve().parents[1]
STAGES = ("thought", "hold", "intent", "order")


class Invalid(ValueError):
    """可以直接向使用者解释的输入问题。"""


def private_directory(path):
    path = Path(path).expanduser()
    if path.is_symlink() or path.resolve().is_relative_to(ROOT):
        raise Invalid("请选择源码目录外的本机专用目录，不能使用符号链接。")
    path = path.resolve()
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.stat()
    if os.name == "posix" and (info.st_uid != os.getuid() or info.st_mode & 0o077):
        raise Invalid("数据目录须归当前用户独享。请指定一个尚未创建的子目录。")
    return path


def text(data, key, *, required=False, limit=4000):
    value = data.get(key, "")
    if not isinstance(value, str) or "\x00" in value or len(value) > limit:
        raise Invalid(f"请使用不超过 {limit} 字的文字。")
    if not value.strip():
        if required:
            raise Invalid("必填内容不能只含空白。")
        return ""
    return value  # 原话的换行和前后空格也要保留。


def labels(data, key):
    values = data.get(key, [])
    if not isinstance(values, list) or len(values) > 20:
        raise Invalid("标的和主题各最多 20 项。")
    result = []
    for value in values:
        if not isinstance(value, str):
            raise Invalid("请检查标的或主题。")
        value = value.strip()
        if key == "assets":
            value = unicodedata.normalize("NFKC", value).upper()
        if not 1 <= len(value) <= 80 or any(c in value for c in "\x00\n\r,，、"):
            raise Invalid("每个标的或主题限 1 到 80 字，用逗号或顿号分开。")
        if value not in result:
            result.append(value)
    return result


def occurrence(value, now):
    if not value:
        return now
    try:
        instant = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if instant.tzinfo is None:
            raise ValueError
        instant = instant.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        raise Invalid("发生时间须包含时区。") from None
    if instant > now:
        raise Invalid("发生时间不能晚于现在。未来的计划请填写复查日期。")
    return instant


def event(kind, data, *, has_ids=False, now=None):
    now = now or datetime.now(timezone.utc)
    item = {"kind": kind, "recorded_at": now.isoformat()}
    item["next_check"] = text(data, "next_check")
    day = item["check_date"] = text(data, "check_date")
    try:
        if day and date.fromisoformat(day).isoformat() != day:
            raise ValueError
    except ValueError:
        raise Invalid("请检查复查日期。") from None

    if kind in ("choice", "correction"):
        if data.get("stage") not in STAGES:
            raise Invalid("请选择记录阶段。")
        item.update(stage=data["stage"], assets=labels(data, "assets"), topics=labels(data, "topics"))
        if not item["assets"] and not has_ids:
            raise Invalid("请填写标的，或从标的库中选择。")
        if kind == "choice":
            item["occurred_at"] = occurrence(text(data, "occurred_at"), now).isoformat()
            item["words"] = text(data, "words", required=True)
            for field in ("alternatives", "materials", "suggestion"):
                item[field] = text(data, field)
        else:
            item["note"] = text(data, "note", required=True)
    elif kind == "review":
        if data.get("awareness") not in ("known", "unknown", "unsure"):
            raise Invalid("请选择复盘前是否知道结果。")
        item["awareness"] = data["awareness"]
        item["rethink"] = text(data, "rethink", required=True)
        item["execution"] = text(data, "execution")
        item["conclusion"] = text(data, "conclusion", required=True)
    else:
        raise Invalid("未知的记录类型。")
    if data.keys() - item.keys() or {"kind", "recorded_at"} & data.keys():
        raise Invalid("记录中包含不支持的字段。")
    return item


class Journal:
    def __init__(self, directory, *, require_instance=False, restoring=False):
        from . import portfolio, research

        self.modules = {"portfolio": portfolio, "research": research}
        self.directory = private_directory(directory)
        self.path = self.directory / "journal.sqlite3"
        try:
            os.close(os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        except FileExistsError:
            info = self.path.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or (
                os.name == "posix" and (info.st_uid != os.getuid() or info.st_mode & 0o077)
            ):
                raise Invalid("请使用仅当前用户可读写的独立数据库文件。") from None
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            # 在创建表或索引之前识别备份、旧手记和其他版本，误选目录时不做升级。
            tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if "instance_backup" in tables and not restoring:
                raise Invalid("该目录是备份。请用 init --from-dir 恢复到独立实例。")
            if "instance" in tables and db.execute("SELECT version FROM instance WHERE id=1").fetchone() != (1,):
                raise Invalid("数据库版本不兼容，请使用创建该实例的发行版。")
            if require_instance and "instance" not in tables:
                raise Invalid("请先用 init 和 --from-dir 将旧手记复制到新实例。")
            db.execute("""CREATE TABLE IF NOT EXISTS events (
                seq INTEGER PRIMARY KEY, entry TEXT NOT NULL, body TEXT NOT NULL
            )""")
            db.execute("CREATE INDEX IF NOT EXISTS timeline ON events(entry)")
            for module in self.modules.values():
                module.setup(db)

    def connect(self):
        # 仅打开已按私有权限创建的文件。运行中移走数据库时不要自动建空库。
        db = sqlite3.connect(self.path.as_uri() + "?mode=rw", uri=True)
        db.execute("PRAGMA secure_delete = ON")
        db.execute("PRAGMA foreign_keys = ON")
        db.execute("PRAGMA temp_store = MEMORY")
        return db

    def module(self, area, action, data):
        if area not in self.modules or not isinstance(data, dict):
            raise Invalid("请检查操作和提交内容。")
        with closing(self.connect()) as db, db:
            read_only = action in ("list", "state", "history", "compare")
            if read_only:
                db.execute("PRAGMA query_only = ON")
            db.execute("BEGIN" if read_only else "BEGIN IMMEDIATE")
            try:
                return self.modules[area].handle(db, action, data)
            except sqlite3.IntegrityError:
                raise Invalid("其他记录仍引用这一项，请保留原记录。") from None

    @staticmethod
    def _entries(db):
        timelines = {}
        for key, body in db.execute("SELECT entry, body FROM events ORDER BY seq"):
            timelines.setdefault(key, []).append(json.loads(body))
        return [{"id": key, "events": events} for key, events in reversed(timelines.items())]

    def entries(self):
        with closing(self.connect()) as db:
            return self._entries(db)

    def _record(self, db, key, action, data, now=None):
        # 引用与写入共用一次事务。只接受标识和版号，内容从本机历史中读取。
        ids = data.pop("asset_ids", []) if action in ("choice", "correction") else []
        refs = data.pop("refs", []) if action == "choice" else []
        if (not isinstance(ids, list) or len(ids) > 20 or
                any(not isinstance(x, str) or not 1 <= len(x) <= 80 for x in ids)
                or len(set(ids)) != len(ids)):
            raise Invalid("请重新选择标的库中的标的，最多 20 项且不可重复。")
        if not isinstance(refs, list) or len(refs) > 10:
            raise Invalid("一笔最多引用 10 份研究或规则。")
        item = event(action, data, has_ids=bool(ids), now=now)
        if ids:
            if len(ids) + len(item["assets"]) > 20:
                raise Invalid("标的库和手填标的合计最多 20 项。")
            if action == "correction":
                body, = db.execute("SELECT body FROM events WHERE entry=? ORDER BY seq LIMIT 1", (key,)).fetchone()
                when = json.loads(body)["occurred_at"]
            else:
                when = item["occurred_at"]
            item["instruments"] = self.modules["portfolio"].bind(db, ids, datetime.fromisoformat(when))
        if refs:
            if item["occurred_at"] != item["recorded_at"]:
                raise Invalid("补记不能引用现在的研究或规则。可在资料栏注明事后补充。")
            item["research"] = self.modules["research"].bind(db, refs)
        return item

    def change(self, action, data):
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            return self.change_in(db, action, data)

    def change_in(self, db, action, data, *, now=None):
        """本机编辑与后台共享同一写入路径，事务与时钟由调用方持有。"""
        data = data.copy()
        key = secrets.token_hex(16)
        if action != "choice":
            key = data.pop("id", None)
            version = data.pop("version", None)
            if not isinstance(key, str) or type(version) is not int or version < 1:
                raise Invalid("请先选择已有记录。")
            count, = db.execute("SELECT count(*) FROM events WHERE entry=?", (key,)).fetchone()
            if count != version:
                raise Invalid("这笔记录已更改或删除。请刷新后核对。")
        if action == "delete":
            if data != {"confirm": "删除"}:
                raise Invalid("请输入“删除”确认。")
            try:
                db.execute("DELETE FROM events WHERE entry=?", (key,))
            except sqlite3.IntegrityError:
                raise Invalid("这笔决定仍关联执行、对照或试用样本，请保留原记录。") from None
        else:
            body = json.dumps(self._record(db, key, action, data, now), ensure_ascii=False)
            db.execute("INSERT INTO events(entry, body) VALUES (?, ?)", (key, body))
        return {"id": key}

    def export(self):
        # 读事务保证手记、持仓和研究簿对应同一时刻。
        with closing(self.connect()) as db, db:
            db.execute("BEGIN")
            entries = self._entries(db)
            now = datetime.now(timezone.utc)
            archive = {"format": "investment-research/2", "exported_at": now.isoformat(), "entries": entries}
            for name, module in self.modules.items():
                archive[name] = module.dump(db)
        path = self.directory / f"investment-journal-{now:%Y%m%d-%H%M%SZ}-{secrets.token_hex(3)}.json"
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as output:
            json.dump(archive, output, indent=2, ensure_ascii=False)
            output.write("\n")
        return {"file": str(path), "count": len(entries)}
