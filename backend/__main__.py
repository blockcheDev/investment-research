"""只供实例所有者在本机运行。输入文件和终端输出按私有内容处理。"""

import argparse
import json
import os
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory

from frontend.export import export
from journal.store import Invalid, ROOT

from .api import MAX_BODY
from .common import copy_store, decode
from .runtime import serve
from .service import Service


def parser():
    cli = argparse.ArgumentParser(description="投资研究实例 · 独立后台与本机维护")
    commands = cli.add_subparsers(dest="cmd", required=True)

    def command(name, description):
        cmd = commands.add_parser(name, help=description, description=description)
        if name != "demo":
            cmd.add_argument("--data-dir", required=True, type=Path, help="源码目录外的实例私有目录")
        return cmd

    create = command("init", "新建静默实例，或从本机手记和备份复制升级")
    inputs = create.add_mutually_exclusive_group()
    inputs.add_argument("--from-dir", type=Path, help="可信的原数据目录，原库保留")
    inputs.add_argument("--sample", action="store_true", help="向空实例写入虚构练习")
    demo = command("demo", "自动演练所有模块，启动临时手记和只读站")
    demo.add_argument("--once", action="store_true", help="只跑完整练习，无需浏览器")
    command("pair", "从标准输入读取 bot 与 peer，生成或轮换插件凭据").add_argument("--port", type=int, default=8787)
    command("revoke", "立即吊销插件授权和待确认请求，关闭通知")
    daemon = command("serve", "运行私有 API 与独立调度器")
    for cmd in (daemon, demo):
        cmd.add_argument("--port", type=int, default=0 if cmd is demo else 8787, help="私有 API 端口，0 自动选择")
        cmd.add_argument("--public-port", type=int, default=0 if cmd is demo else None,
                         help="独立访客端口，0 自动选择，正式实例默认关闭")
        cmd.add_argument("--interval", type=int, default=60, help="每轮结束到下次调度的秒数，1 至 86400")
    command("tick", "立即执行一轮采集、估值和观察检查")
    command("status", "查看各阶段近况和最近确认的动作")
    for name, help_text in (("read", "只读查询"), ("preview", "预演一次写入并查看差异")):
        cmd = command(name, help_text)
        cmd.add_argument("action", help="例如 system.catalog")
        cmd.add_argument("--stdin", action="store_true", help="从标准输入读取业务参数 JSON，缺省为空对象")
    for name, help_text in (("confirm", "确认本机预览"), ("cancel", "取消本机预览")):
        command(name, help_text).add_argument("ticket", help="本机预览编号")
    for name, help_text in (("backup", "备份数据库到独立目录，不复制配对与配置"),
                            ("export-site", "仅导出已获授权的公开静态页面")):
        command(name, help_text).add_argument("--to-dir", type=Path, required=True, help="尚未存在的目录")
    return cli


def _input():
    raw = sys.stdin.buffer.read(MAX_BODY + 1)
    if len(raw) > MAX_BODY:
        raise Invalid("输入请勿超过 1 MiB。")
    return decode(raw)


def _output(value):
    print(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False), flush=True)


def _execute(args):
    if hasattr(args, "port") and not 0 <= args.port <= 65535:
        raise Invalid("端口号须在 0 至 65535 之间。")
    if args.cmd in ("serve", "demo"):
        if args.public_port is not None and not 0 <= args.public_port <= 65535:
            raise Invalid("访客端口号须在 0 至 65535 之间。")
        if not 1 <= args.interval <= 86400:
            raise Invalid("请核对调度间隔。")
    if args.cmd == "demo":
        from .sample import exercise
        with TemporaryDirectory(prefix="research-demo-") as directory:
            service = Service(directory, create=True)
            result, lesson = exercise(service)
            _output(result)
            if not args.once:
                print("虚构练习，正常停止后清空。请勿录入个人数据。")
                serve(service, args.port, args.public_port, args.interval, lesson=lesson)
        return
    if args.cmd == "init":
        service = Service(args.data_dir, create=True, source=args.from_dir)
        if args.sample:
            from .sample import exercise
            _output(exercise(service)[0])
        print("独立实例已建立。插件未配对，通知关闭。")
        return
    service = Service(args.data_dir)
    if args.cmd == "pair":
        service.pair(_input(), args.port)
        print("已更新配对。请只在本机为插件指定私有 client.json。通知默认关闭。")
    elif args.cmd == "revoke":
        service.revoke()
        print("配对、通知和未确认的请求已停用。")
    elif args.cmd == "serve":
        serve(service, args.port, args.public_port, args.interval)
    elif args.cmd == "tick":
        report = service.tick()
        _output(report)
        if not all(part["ok"] for part in report.values()):
            raise SystemExit(1)
    elif args.cmd == "status":
        _output(service.call("read", {"action": "system.status", "data": {}}))
    elif args.cmd in ("read", "preview"):
        _output(service.call(args.cmd, {"action": args.action, "data": _input() if args.stdin else {}}))
    elif args.cmd in ("confirm", "cancel"):
        _output(service.call(args.cmd, {"ticket": args.ticket}))
    elif args.cmd in ("backup", "export-site"):
        target = args.to_dir.expanduser()
        if (target.is_symlink() or target.exists() or target.resolve().is_relative_to(ROOT)
                or target.resolve().is_relative_to(service.store.directory)):
            raise Invalid("请在源码和实例目录外另选不存在的目录。")
        if args.cmd == "backup":
            copy_store(service.store.directory, target)
            print("完整数据库副本已校验。保留为私密备份，恢复请使用 init --from-dir。")
        else:
            export(service.public(), target)
            print("静态页面已导出。撤下或更新时须同步替换所有已分发的副本。")


def main():
    os.umask(0o077)
    cli = parser()
    args = cli.parse_args()
    try:
        _execute(args)
    except Invalid as exc:
        cli.error(str(exc))
    except (TypeError, KeyError, OverflowError, ValueError, RecursionError):
        cli.error("请核对参数及数据格式。")
    except (OSError, sqlite3.Error):
        cli.error("本机操作失败。请核对数据库版本、目录权限、可用空间和端口。")


if __name__ == "__main__":
    main()
