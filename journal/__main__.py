"""仅在本机提供手记页面和同源接口。"""

import argparse
from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import secrets
import sqlite3
from tempfile import TemporaryDirectory

from .store import Invalid, Journal


STATIC = {
    "/": ("index.html", "text/html"),
    **{f"/{name}.js": (name + ".js", "text/javascript")
       for name in ("app", "portfolio", "research", "scenario", "motion", "coast")},
    **{f"/{name}.css": (name + ".css", "text/css")
       for name in ("style", "portfolio", "research", "scenario", "motion")},
}


class Handler(BaseHTTPRequestHandler):
    timeout = 10

    def log_message(self, *args):
        pass  # 不在控制台记录请求。

    def reply(self, status, content, mime="application/json"):
        if mime == "application/json":
            content = json.dumps(content, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'self'; "
                         "style-src 'self'; connect-src 'self'; form-action 'none'; "
                         "frame-ancestors 'none'; base-uri 'none'")
        self.end_headers()
        self.wfile.write(content)

    def allowed(self):
        return self.headers.get_all("Host") == [self.server.host]

    def do_GET(self):
        if not self.allowed() or self.path not in STATIC:
            return self.reply(404, {"error": "页面不存在。"})
        name, mime = STATIC[self.path]
        self.reply(200, Path(__file__).with_name(name).read_bytes(), mime)

    def do_POST(self):
        if (not self.allowed() or self.headers.get_all("Origin") != [self.server.origin]
                or self.headers.get_all("X-Journal-Key") != [self.server.key]):
            return self.reply(403, {"error": "请用终端显示的本次完整链接重新打开手记。"})
        try:
            sizes = self.headers.get_all("Content-Length", [])
            if (self.headers.get_content_type() != "application/json" or "Transfer-Encoding" in self.headers
                    or len(sizes) != 1 or not sizes[0].isascii() or not sizes[0].isdigit()
                    or not 0 < int(sizes[0]) <= 160 * 1024):
                raise Invalid("请使用有效的手记表单，单次提交不超过 160 KB。")
            data = json.loads(self.rfile.read(int(sizes[0])).decode("utf-8"))
            if not isinstance(data, dict):
                raise Invalid("请检查提交的内容。")
            # 拒绝不能写入 UTF-8 的孤立代理码。
            json.dumps(data, ensure_ascii=False, allow_nan=False).encode("utf-8")
            store = self.server.store
            if self.path == "/api/entries" and not data:
                result = {"entries": store.entries(), "practice": self.server.practice}
            elif self.path == "/api/export" and not data:
                if self.server.practice:
                    raise Invalid("练习只写入临时目录，不提供导出。")
                result = store.export()
            elif self.path in ("/api/choice", "/api/correction", "/api/review", "/api/delete"):
                result = store.change(self.path.removeprefix("/api/"), data)
            elif self.path.startswith(("/api/portfolio/", "/api/research/")) and self.path.count("/") == 3:
                _, _, area, action = self.path.split("/")
                result = store.module(area, action, data)
            else:
                return self.reply(404, {"error": "未找到操作。"})
        except Invalid as error:
            return self.reply(400, {"error": str(error)})
        except (ValueError, RecursionError):
            return self.reply(400, {"error": "请检查输入格式。"})
        except (sqlite3.Error, OSError):
            return self.reply(500, {"error": "本机读写失败。请检查数据目录权限和可用空间。"})
        self.reply(200, result)


def make_server(directory, port):
    store = Journal(directory)
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.store = store
    server.practice = None
    server.host = "127.0.0.1" + (f":{server.server_port}" if server.server_port != 80 else "")
    server.origin = "http://" + server.host
    server.key = secrets.token_urlsafe(32)
    return server


def main():
    parser = argparse.ArgumentParser(description="投资手记 · 单人本机版")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--data-dir", type=Path, default=Path("~/.investment-research"),
                      help="源码目录外的私有文件夹，默认 ~/.investment-research")
    mode.add_argument("--practice", action="store_true", help="用虚构案例练习，正常退出后清除临时库")
    parser.add_argument("--port", type=int, default=8765, help="本机端口，填 0 自动选择")
    args = parser.parse_args()
    if not 0 <= args.port <= 65535:
        parser.error("端口范围为 0 到 65535。")
    with ExitStack() as stack:
        try:
            directory = args.data_dir
            if args.practice:
                directory = stack.enter_context(TemporaryDirectory(prefix="journal-practice-"))
            server = stack.enter_context(make_server(directory, args.port))
            if args.practice:
                from .practice import seed
                server.practice = seed(server.store)
                print("虚构练习，正常退出后清除临时库。请勿录入个人资料。")
        except Invalid as error:
            parser.error(str(error))
        except (sqlite3.Error, OSError):
            parser.error("启动失败。请检查本地目录和数据库，或用 --port 0 自动选择端口。")
        print("请在本机打开以下完整链接。请勿分享，按 Ctrl+C 停止。")
        print(f"{server.origin}/#{server.key}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
