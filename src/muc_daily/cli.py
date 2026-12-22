"""命令行入口。"""
from __future__ import annotations

import argparse
import asyncio
import logging
import sys

from .auth import LoginError
from .config import Settings
from .pipeline import fetch, list_types, login, logout, render, status


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="muc-daily",
        description="中央民族大学信息门户通知日报：抓取 → Agent 读图写要点 → 每日 Markdown 日报",
    )
    parser.add_argument("-v", "--verbose", action="store_true", help="输出调试日志")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("fetch", help="登录并抓取新通知，生成给 Agent 的任务包")
    p.add_argument("--date", help="只抓某一天发布的通知（YYYY-MM-DD），日报也归到该日期")
    p.add_argument(
        "--days",
        type=float,
        help="首次运行（或找不到游标）时回看的天数，默认取 MUC_LOOKBACK_DAYS（1 天）",
    )

    p = sub.add_parser("render", help="读取 summaries.md 的要点，生成/更新当日日报")
    p.add_argument("--date", help="要渲染的日期（YYYY-MM-DD），默认取最近的工作目录")
    p.add_argument(
        "--allow-missing",
        action="store_true",
        help="允许部分通知没有要点（日报里标注「未生成要点」）",
    )
    p.add_argument(
        "--keep-work",
        action="store_true",
        help="渲染后保留工作目录和图片（调试用；默认删除，图片不留存）",
    )

    sub.add_parser("status", help="查看账号/会话/待处理情况")
    p = sub.add_parser("types", help="探测门户当前有效的通知类型")
    p.add_argument("--max-id", type=int, default=100, help="最多探测到哪个 type 编号，默认 100")
    sub.add_parser("login", help="丢弃 Cookie 缓存并强制重新登录")
    sub.add_parser("logout", help="删除 Cookie 缓存")
    return parser


def _dispatch(args: argparse.Namespace, settings: Settings) -> int:
    if args.command == "fetch":
        return asyncio.run(fetch(settings, date=args.date, lookback_days=args.days))
    if args.command == "render":
        return render(
            settings, date=args.date, allow_missing=args.allow_missing, keep_work=args.keep_work
        )
    if args.command == "status":
        return asyncio.run(status(settings))
    if args.command == "types":
        return asyncio.run(list_types(settings, args.max_id))
    if args.command == "login":
        return asyncio.run(login(settings))
    return logout(settings)


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:  # Windows 管道/控制台下统一用 UTF-8，避免中文乱码
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    args = build_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        datefmt="%H:%M:%S",
        stream=sys.stderr,
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)

    settings = Settings.load()
    try:
        return _dispatch(args, settings)
    except LoginError as exc:
        print(f"✗ 登录失败：{exc}")
        return 1
    except KeyboardInterrupt:
        print("已中断")
        return 130
