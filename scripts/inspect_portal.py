"""只读核对门户接口的真实结构——学校改了接口、或代码报字段错误时运行。

用法（在项目根目录）：
    uv run python scripts/inspect_portal.py            # 看列表项与详情的字段
    uv run python scripts/inspect_portal.py --types    # 另外探测当前有效的类型编号

只打印字段名和截断后的值，不打印 Cookie、不打印发布人姓名。
"""

from __future__ import annotations

import argparse
import asyncio

from muc_daily.auth import MucAuth, NOTICE_LIST_URL
from muc_daily.config import Settings
from muc_daily.portal import PortalClient

HIDDEN = {"user_name"}  # 发布人姓名属于个人信息，不打印


def show(obj: dict, indent: str = "  ", width: int = 90) -> None:
    for key, value in obj.items():
        if key in HIDDEN:
            print(f"{indent}{key}: <hidden>")
            continue
        print(f"{indent}{key}: {type(value).__name__} = {str(value)[:width]!r}")


async def run(probe: bool) -> int:
    settings = Settings.load()
    auth = MucAuth(settings)
    portal = PortalClient(auth, settings)
    try:
        payload = await portal.post_api(NOTICE_LIST_URL, {"currentPage": 1, "pageSize": 3})
        datas = payload.get("datas") or {}
        print("state:", payload.get("state"), "| msg:", payload.get("msg"))
        print("page:", datas.get("page"))
        item = (datas.get("tables") or [{}])[0]
        print("--- 列表项字段 ---")
        show(item)
        if item:
            info = await portal.fetch_detail(str(item.get("notice_id")))
            print("--- 详情 notice_info 字段 ---")
            show(info)
        if probe:
            print("--- 类型探测（type 0..120）---")
            for type_id, name, total in await portal.probe_types(120):
                print(f"  type={type_id:<5} {name or '?':<8} total={total}")
    finally:
        await auth.close()
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="只读核对门户接口字段")
    parser.add_argument("--types", action="store_true", help="同时探测有效的类型编号")
    args = parser.parse_args()
    return asyncio.run(run(args.types))


if __name__ == "__main__":
    raise SystemExit(main())
