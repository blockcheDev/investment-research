"""定时器与服务生命周期。进程不需要模型、浏览器或聊天会话。"""

from contextlib import ExitStack, contextmanager
import signal
import sqlite3
import sys
from threading import Event, Thread

from journal.__main__ import make_server

from .api import private_server, public_server


def scheduler(service, interval, stop):
    while not stop.is_set():
        try:
            service.tick()
        except (OSError, sqlite3.Error, ValueError):
            print("定时任务暂时无法读写，下一轮重试。", file=sys.stderr, flush=True)
        if stop.wait(interval):
            break


@contextmanager
def listening(server):
    with server:
        worker = Thread(target=server.serve_forever, args=(0.1,), daemon=True)
        worker.start()
        try:
            yield server
        finally:
            server.shutdown()
            worker.join()


def serve(service, port, public_port, interval, *, lesson=None):
    stop = Event()
    with ExitStack() as stack:
        for sig in (signal.SIGINT, signal.SIGTERM):
            old = signal.signal(sig, lambda *_: stop.set())
            stack.callback(signal.signal, sig, old)
        private = stack.enter_context(listening(private_server(service, port)))
        public = None
        if public_port is not None:
            public = stack.enter_context(listening(public_server(service.public, public_port)))
        print(f"后台 {private.origin} （仅限本机插件）")
        if public:
            print(f"访客只读页 {public.origin}/")
        if lesson:
            local = stack.enter_context(listening(make_server(service.store.directory, 0)))
            local.practice = lesson
            print(f"临时手记 {local.origin}/#{local.key} （请勿分享完整链接）")
        worker = Thread(target=scheduler, args=(service, interval, stop), daemon=True)
        worker.start()
        print(f"每轮结束后等待 {interval} 秒。按 Ctrl+C 停止。", flush=True)
        try:
            while not stop.wait(1):
                if not worker.is_alive():
                    raise RuntimeError("定时任务已停止。")
        finally:
            stop.set()
            worker.join(timeout=15)
