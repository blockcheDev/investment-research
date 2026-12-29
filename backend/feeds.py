"""实例管理员显式开启的 JSON 采集。定时器只传入实例与本轮时点。"""

from collections import Counter
from concurrent.futures import Future
from contextlib import ExitStack, closing, suppress
from datetime import timedelta, timezone
from http.client import HTTPSConnection
from ipaddress import ip_address, ip_network
import os
import re
import socket
import ssl
import stat
from threading import BoundedSemaphore, Thread, Timer
from time import monotonic
from urllib.parse import urlsplit

from journal.store import Invalid
from .common import decode, transaction


_CONFIG_LIMIT = 64 * 1024
_BODY_LIMIT = 2 * 1024 * 1024
_SOURCE_LIMIT = 16
_TIMEOUT = 8
_RESOLVERS = BoundedSemaphore(4)


def setup(db):
    db.execute("""CREATE TABLE IF NOT EXISTS market_feed_state (
        name TEXT PRIMARY KEY, last_attempt_at TEXT NOT NULL, last_success_at TEXT,
        status TEXT NOT NULL, error TEXT, inserted INTEGER NOT NULL, duplicates INTEGER NOT NULL
    )""")


def status(db):
    """每个尝试过的来源只保留一行，不读配置或原始输入。"""
    rows = db.execute("""SELECT name, last_attempt_at, last_success_at, status, error, inserted, duplicates
                         FROM market_feed_state ORDER BY last_attempt_at DESC, name""")
    fields = [item[0] for item in rows.description]
    return {"sources": [dict(zip(fields, row)) for row in rows]}


def _read_file(directory, filename=None):
    """固定根和子目录，逐级拒绝链接。先检查文件类型，再比对打开的文件。"""
    if os.open not in os.supports_dir_fd or not hasattr(os, "O_NOFOLLOW"):
        if filename is None:
            (directory / "feeds.json").lstat()  # 没有配置的实例仍可正常运行。
        raise Invalid("当前系统不支持安全打开采集目录。")
    with ExitStack() as stack:
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        parent = os.open(directory, flags)
        stack.callback(os.close, parent)
        if filename is None:
            filename, limit = "feeds.json", _CONFIG_LIMIT
        else:
            if not isinstance(filename, str) or not re.fullmatch(r"[\w-][\w.-]{0,80}\.json", filename):
                raise Invalid("请指定单个 JSON 文件名。")
            parent = os.open("feeds", flags, dir_fd=parent)
            stack.callback(os.close, parent)
            limit = _BODY_LIMIT

        info = os.stat(filename, dir_fd=parent, follow_symlinks=False)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > limit:
            raise Invalid("只接受限额内的独立普通文件。")
        fd = os.open(filename, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        with os.fdopen(fd, "rb") as source:
            opened = os.fstat(fd)
            if not os.path.samestat(info, opened) or not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1:
                raise Invalid("采集文件已变化。")
            data = source.read(limit + 1)
            if len(data) > limit:
                raise Invalid("采集文件超限。")
            return data


def _resolve(host, deadline):
    # 系统解析不受套接字超时约束。迟到的结果不会触发连接，后台解析的数量也受限。
    result = Future()

    def lookup():
        try:
            result.set_result(socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM))
        except Exception as exc:
            result.set_exception(exc)
        finally:
            _RESOLVERS.release()

    if not _RESOLVERS.acquire(blocking=False):
        raise TimeoutError
    try:
        Thread(target=lookup, daemon=True).start()
    except RuntimeError:
        _RESOLVERS.release()
        raise
    addresses = []
    for family, _, _, _, address in result.result(timeout=deadline - monotonic()):
        ip = ip_address(address[0])
        # 兼容不同 Python 版本的特殊地址分类。混合应答里有一个非公网地址也整组拒绝。
        if (not ip.is_global or ip.is_multicast or ip.is_reserved or "%" in address[0]
                or ip in ip_network("192.0.0.0/24")
                or (ip.version == 6 and (ip not in ip_network("2000::/3") or ip in ip_network("2001::/23")
                                        or ip in ip_network("2002::/16") or ip in ip_network("3fff::/20")))):
            raise Invalid("仅支持公网来源。")
        addresses.append((family, str(ip)))
    if not addresses:
        raise Invalid("无法解析来源。")
    return addresses[0]


def _response(connection, target):
    connection.request("GET", target, headers={"Accept": "application/json", "Connection": "close"})
    with connection.getresponse() as response:
        length = response.getheader("Content-Length")
        transfer = response.getheader("Transfer-Encoding", "").lower()
        if (response.status != 200 or response.getheader("Content-Encoding", "identity").lower() != "identity"
                or transfer not in ("", "chunked") or (length is not None and
                    (transfer or not re.fullmatch(r"[0-9]{1,9}", length) or int(length) > _BODY_LIMIT))):
            raise Invalid("请检查 HTTPS 响应。")
        body = response.read(_BODY_LIMIT + 1)
        if len(body) > _BODY_LIMIT or (length is not None and len(body) != int(length)):
            raise Invalid("采集响应超限或不完整。")
        return body


def _download(url):
    if not re.fullmatch(r"https://[!-~]{1,2040}", url) or "\\" in url or "#" in url:
        raise Invalid("请检查 HTTPS 地址。")
    parts = urlsplit(url)
    host = parts.hostname or ""
    if (len(host) > 253 or not re.fullmatch(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}", host)
            or host.endswith((".local", ".localhost", ".internal", ".home.arpa"))
            or parts.netloc.lower() not in (host, host + ":443") or parts.path.startswith("//")):
        raise Invalid("请使用公网域名和默认 HTTPS 端口。")
    target = (parts.path or "/") + ("?" + parts.query if parts.query else "")
    deadline = monotonic() + _TIMEOUT
    family, address = _resolve(host, deadline)
    context = ssl.create_default_context()
    # 仅直连已核验的数值地址。证书、SNI 和 Host 仍校验或使用原域名。
    with socket.socket(family, socket.SOCK_STREAM) as raw, closing(HTTPSConnection(host, context=context)) as conn:
        raw.settimeout(deadline - monotonic())
        raw.connect((address, 443))
        raw.settimeout(deadline - monotonic())
        with context.wrap_socket(raw, server_hostname=host) as secure:
            conn.sock, conn.auto_open = secure, False

            def interrupt():
                with suppress(OSError):
                    secure.shutdown(socket.SHUT_RDWR)

            # 逐字节发送头或正文也不能无限延长等待。
            timer = Timer(deadline - monotonic(), interrupt)
            timer.start()
            try:
                body = _response(conn, target)
                if monotonic() >= deadline:
                    raise TimeoutError
                return body
            finally:
                timer.cancel()


def _configured(directory, totals):
    try:
        config = decode(_read_file(directory))
    except FileNotFoundError:
        return []
    except (Invalid, OSError):
        totals["config_errors"] += 1
        return []
    items = config.get("feeds")
    if config.keys() != {"feeds"} or not isinstance(items, list) or len(items) > _SOURCE_LIMIT:
        totals["config_errors"] += 1
        return []

    enabled = []
    for item in items:
        if not isinstance(item, dict) or type(item.get("enabled", False)) is not bool:
            totals["config_errors"] += 1
            continue
        if not item.get("enabled"):
            continue
        name = item.get("name")
        interval = item.get("interval_seconds", 300)
        if (item.keys() - {"name", "enabled", "interval_seconds", "file", "url"}
                or ("file" in item) == ("url" in item)
                or not isinstance(item.get("file", item.get("url")), str)
                or not isinstance(name, str) or not re.fullmatch(r"[\w-](?:[\w -]{0,38}[\w-])?", name)
                or type(interval) is not int or not 60 <= interval <= 86400):
            totals["config_errors"] += 1
            continue
        enabled.append(item)
    counts = Counter(item["name"] for item in enabled)
    totals["config_errors"] += sum(n for n in counts.values() if n > 1)
    return [item for item in enabled if counts[item["name"]] == 1]


def _attempt(journal, now, item, clock):
    from . import market

    name = item["name"]
    stamp = now.isoformat(timespec="microseconds")
    cutoff = (now - timedelta(seconds=item.get("interval_seconds", 300))).isoformat(timespec="microseconds")
    # 先原子登记本轮，失败和中断也遵守间隔。读文件、联网和解码期间不持有写锁。
    with transaction(journal, write=True) as db:
        claimed = db.execute("""INSERT INTO market_feed_state VALUES (?, ?, NULL, 'running', NULL, 0, 0)
            ON CONFLICT(name) DO UPDATE SET last_attempt_at=excluded.last_attempt_at, status='running',
                error=NULL, inserted=0, duplicates=0 WHERE last_attempt_at<=?""", (name, stamp, cutoff))
        if not claimed.rowcount:
            return {"skipped": 1}

    error = "file" if "file" in item else "https"
    try:
        body = _read_file(journal.directory, item["file"]) if "file" in item else _download(item["url"])
        error = "rows"
        payload = decode(body)
        rows = payload.get("rows")
        if (payload.keys() != {"rows"} or not isinstance(rows, list) or not 1 <= len(rows) <= market.MAX_ROWS
                or any(not isinstance(row, dict) for row in rows)):
            raise Invalid("请检查采集行。")
        for row in rows:
            row["source"] = name

        with transaction(journal, write=True) as db:
            # 进程暂停后若已由下一轮接管，旧批次不再写入。
            if not db.execute("SELECT 1 FROM market_feed_state WHERE name=? AND last_attempt_at=?",
                              (name, stamp)).fetchone():
                return {"skipped": 1}
            # 获取资料期间经过的时间不能倒算为当时已入库。
            recorded = now if clock is None else clock()
            result = market.ingest(db, rows, recorded)
            db.execute("""UPDATE market_feed_state SET status='ok', last_success_at=?, inserted=?, duplicates=?
                          WHERE name=?""", (recorded.astimezone(timezone.utc).isoformat(),
                                            result["inserted"], result["duplicates"], name))
        return {"succeeded": 1, "inserted": result["inserted"], "duplicates": result["duplicates"]}
    except Exception:
        # 写入事务已回滚。隔离各源，异常原文可能含地址、响应或本机路径。
        with transaction(journal, write=True) as db:
            db.execute("""UPDATE market_feed_state SET status='failed', error=?
                          WHERE name=? AND last_attempt_at=?""", (error, name, stamp))
        return {"failed": 1}


def collect(journal, now, *, clock=None):
    """now 是本轮开始时间，后台用 clock 取后续来源的尝试时间和各批入库时间。"""
    if now.utcoffset() is None:
        raise Invalid("采集时间须带时区。")
    now = now.astimezone(timezone.utc)
    totals = dict(enabled=0, skipped=0, failed=0, succeeded=0, inserted=0, duplicates=0, config_errors=0)
    for index, item in enumerate(_configured(journal.directory, totals)):
        totals["enabled"] += 1
        # 前一来源的等待时间不能抵扣本来源的采集间隔。
        attempt_at = now if index == 0 or clock is None else clock().astimezone(timezone.utc)
        for key, count in _attempt(journal, attempt_at, item, clock).items():
            totals[key] += count
    return totals
