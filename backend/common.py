"""单实例文件与无歧义 JSON。所有持久化路径都来自本机启动参数。"""

from contextlib import closing, contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import secrets
import sqlite3
import stat

from journal.store import Invalid, ROOT, private_directory


def utcnow():
    return datetime.now(timezone.utc)


def encode(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def decode(body):
    def unique(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise Invalid("同一个 JSON 对象不能有重名字段。")
        return result

    try:
        obj = json.loads(body.decode("utf-8"), object_pairs_hook=unique)
        if not isinstance(obj, dict):
            raise Invalid("请使用 JSON 对象。")
        encode(obj).encode("utf-8")
        return obj
    except Invalid:
        raise
    except (RecursionError, ValueError):
        raise Invalid("请检查 JSON 格式、字符和数字。") from None


@contextmanager
def transaction(journal, *, write=False):
    with closing(journal.connect()) as db, db:
        if not write:
            db.execute("PRAGMA query_only = ON")
        db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        try:
            yield db
        except sqlite3.IntegrityError:
            raise Invalid("关联记录不完整、重复或仍被引用。请刷新后核对。") from None


def writable_file(path, data):
    """在同一私有目录下原子替换，撤销配对时数据库先失效。"""
    temporary = path.with_name("." + secrets.token_hex(12) + ".tmp")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def source_file(directory):
    directory = Path(directory).expanduser()
    if not directory.is_dir():
        raise Invalid("找不到数据目录。请先初始化独立实例。")
    path = private_directory(directory) / "journal.sqlite3"
    if not path.exists():
        raise Invalid("未找到数据库。请先初始化实例或检查来源。")
    meta = path.lstat()
    if not stat.S_ISREG(meta.st_mode) or meta.st_nlink != 1 or (
            os.name == "posix" and (meta.st_uid != os.getuid() or meta.st_mode & 0o077)):
        raise Invalid("数据库必须是本人的私有独立文件。")
    return path


def copy_store(source, destination):
    """从受信本地手记或实例复制一致的快照，绝不覆盖旧库。"""
    src = source_file(source)
    target = private_directory(destination) / "journal.sqlite3"
    if target.exists() or target.is_symlink() or target.is_relative_to(ROOT):
        raise Invalid("目标必须是源码目录外无数据库的独立目录。")
    with closing(sqlite3.connect(src.as_uri() + "?mode=ro", uri=True)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='events'").fetchone():
            raise Invalid("来源不含手记。")
        os.close(os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        with closing(sqlite3.connect(target.as_uri() + "?mode=rw", uri=True)) as copy, copy:
            db.backup(copy)
            if copy.execute("PRAGMA integrity_check").fetchall() != [("ok",)] or copy.execute(
                    "PRAGMA foreign_key_check").fetchone():
                raise Invalid("副本完整性检查未通过。请保留原库。")
            copy.execute("PRAGMA secure_delete=ON")
            # 备份可留存当时的公开稿，恢复过程关闭通知和展示后才解除标记。
            copy.execute("BEGIN IMMEDIATE")
            copy.execute("CREATE TABLE IF NOT EXISTS instance_backup (id INTEGER PRIMARY KEY)")
            tables = {r[0] for r in copy.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            for table in ("access_grant", "pending_changes", "portfolio_previews"):
                if table in tables:
                    copy.execute(f"DELETE FROM {table}")
    return target.parent
