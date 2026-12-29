"""两个独立的回环监听器。访客监听器只接收静态资源和白名单摘要读取函数。"""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import re
import sqlite3

from frontend import export
from journal.store import Invalid

from .common import decode, encode
from .service import Denied


MAX_BODY = 1024 * 1024
MIME = {".html": "text/html", ".css": "text/css", ".js": "text/javascript", ".svg": "image/svg+xml"}


class Listener(ThreadingHTTPServer):
    def __init__(self, port, handler):
        super().__init__(("127.0.0.1", port), handler)
        self.host = f"127.0.0.1:{self.server_port}" if self.server_port != 80 else "127.0.0.1"
        self.origin = "http://" + self.host

    def handle_error(self, request, client_address):
        # 日常日志不包含请求、远端异常或本机文件信息。
        pass


class Reply(BaseHTTPRequestHandler):
    timeout = 8
    server_version = "InvestmentResearch"
    sys_version = ""

    def log_message(self, *args):
        pass

    def reply(self, code, content, mime="application/json"):
        if mime == "application/json":
            content = encode(content).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'self'; style-src 'self'; "
                         "img-src 'self'; connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(content)

    def failure(self, code, message):
        self.reply(code, {"ok": False, "error": message})

    def send_error(self, code, message=None, explain=None):
        self.failure(code, "不支持该请求。")

    def valid_host(self):
        return self.headers.get_all("Host") == [self.server.host]


class Private(Reply):
    def do_POST(self):
        if not self.valid_host() or "Origin" in self.headers or "Sec-Fetch-Site" in self.headers:
            return self.failure(403, "仅限本机插件。")
        if self.path not in {"/v1/read", "/v1/preview", "/v1/confirm", "/v1/cancel", "/v1/pending", "/v1/delivered"}:
            return self.failure(404, "未找到该操作。")
        headers = self.headers.get_all("Authorization", [])
        if len(headers) != 1 or not re.fullmatch(r"Bearer [A-Za-z0-9_-]{43}", headers[0]):
            return self.failure(403, "仅已绑定的本人私聊可访问。")
        sizes = self.headers.get_all("Content-Length", [])
        if ("Transfer-Encoding" in self.headers or len(sizes) != 1 or not re.fullmatch(r"[0-9]{1,7}", sizes[0])
                or not 0 < int(sizes[0]) <= MAX_BODY or len(self.headers.get_all("Content-Type", [])) != 1
                or self.headers.get_content_type() != "application/json"):
            return self.failure(400, "请提交不超过 1 MiB 的 JSON。")
        try:
            raw = self.rfile.read(int(sizes[0]))
            if len(raw) != int(sizes[0]):
                raise Invalid("内容未传完。")
            result = self.server.call(self.path[4:], decode(raw), auth=headers[0][7:])
        except Denied as exc:
            return self.failure(403, str(exc))
        except Invalid as exc:
            return self.failure(400, str(exc))
        except (ValueError, KeyError, TypeError, OverflowError, RecursionError):
            return self.failure(400, "请检查参数类型、字段和时点。")
        except (sqlite3.Error, OSError):
            return self.failure(503, "暂时无法读写，请先核对实例状态。")
        except Exception:
            return self.failure(500, "操作未能完成，请核对记录。")
        self.reply(200, {"ok": True, "result": result})


class Public(Reply):
    def do_GET(self):
        if not self.valid_host():
            return self.failure(404, "页面不存在。")
        if self.path == "/summary.json":
            try:
                summary = export.validate(self.server.summary())
            except Exception:
                return self.reply(503, {"mode": "off"})
            return self.reply(200, summary)
        resource = self.server.assets.get(self.path)
        if resource is None:
            return self.failure(404, "页面不存在。")
        self.reply(200, *resource)

    do_HEAD = do_GET

    def do_POST(self):
        self.failure(405, "访客页面只读。")


def private_server(service, port):
    server = Listener(port, Private)
    server.call = service.call
    return server


def public_server(summary, port):
    root = Path(export.__file__).resolve().parent
    assets = {"/" + name: ((root / name).read_bytes(), MIME[Path(name).suffix]) for name in export.ASSETS}
    assets["/"] = assets["/index.html"]
    server = Listener(port, Public)
    server.summary, server.assets = summary, assets
    return server
