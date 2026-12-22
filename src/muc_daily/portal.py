"""门户通知接口封装：列表分页、详情（附件）、图片下载，带会话失效自动重登重试。"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from typing import Any, AsyncIterator

import httpx

from .auth import (
    AJAX_HEADERS,
    NOTICE_DETAIL_URL,
    NOTICE_LIST_URL,
    PORTAL_BASE_URL,
    MucAuth,
    looks_like_invalid_session,
)
from .config import Settings
from .timeutil import parse_api_time

logger = logging.getLogger(__name__)

PAGE_DELAY = 0.2  # 翻页的礼貌间隔
MAX_PAGES = 60  # 单个 type 最多翻这么多页，防止指定很久以前的日期时无限翻页


class SessionInvalidError(RuntimeError):
    """重登后会话仍然无效。"""


class PortalClient:
    def __init__(self, auth: MucAuth, settings: Settings) -> None:
        self.auth = auth
        self.settings = settings
        self._sem = asyncio.Semaphore(settings.concurrency)

    async def _send(
        self,
        method: str,
        url: str,
        *,
        data: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        follow_redirects: bool = False,
    ) -> httpx.Response:
        """发送请求；若接口报告会话失效，则自动重登并重试一次。"""
        async with self._sem:
            client = await self.auth.ensure_client()
            epoch = self.auth.epoch
            resp = await client.request(
                method, url, data=data, headers=headers, follow_redirects=follow_redirects
            )
            if looks_like_invalid_session(resp):
                await self.auth.relogin_if_stale(epoch)
                client = await self.auth.ensure_client()
                resp = await client.request(
                    method, url, data=data, headers=headers, follow_redirects=follow_redirects
                )
                if looks_like_invalid_session(resp):
                    raise SessionInvalidError(f"重登后会话仍无效：{url}")
            return resp

    async def post_api(self, url: str, data: dict[str, Any]) -> dict[str, Any]:
        resp = await self._send("POST", url, data=data, headers=AJAX_HEADERS)
        resp.raise_for_status()
        payload = resp.json()
        if not isinstance(payload, dict):
            raise ValueError(f"接口返回的不是 JSON 对象：{url}")
        if payload.get("state") is False:
            logger.warning("接口返回 state=false：%s", payload.get("message") or payload)
        return payload

    async def iter_list(
        self,
        *,
        since_dt: datetime,
        until_dt: datetime | None,
        page_size: int,
    ) -> AsyncIterator[dict[str, Any]]:
        """按发布时间倒序逐条产出合并列表（不带 type，含全部类型）中时间窗口 [since, until) 内的通知。

        合并列表比按 type 逐个查更全：像 9980「学术信息」这种类型用 type 参数查不到，
        但会出现在合并列表里。
        """
        page = 1
        while page <= MAX_PAGES:
            payload = await self.post_api(
                NOTICE_LIST_URL, {"currentPage": page, "pageSize": page_size}
            )
            datas = payload.get("datas") or {}
            tables = datas.get("tables") or []
            if not tables:
                break
            times = [parse_api_time(item.get("notice_release_time")) for item in tables]
            for item, dt in zip(tables, times):
                if dt is None:  # 时间解析不了的不丢，交给调用方处理
                    yield item
                    continue
                if until_dt is not None and dt >= until_dt:
                    continue
                if dt < since_dt:
                    continue
                yield item
            # 列表按时间倒序：整页都早于窗口起点，后面的页只会更早
            if times and all(t is not None and t < since_dt for t in times):
                break
            total_pages = int((datas.get("page") or {}).get("totalCounts") or 0)
            if total_pages and page >= total_pages:
                break
            if len(tables) < page_size:
                break
            page += 1
            await asyncio.sleep(PAGE_DELAY)

    async def fetch_detail(self, notice_id: str) -> dict[str, Any]:
        """详情接口的 notice_info：含完整正文与附件列表 notice_annext。"""
        payload = await self.post_api(NOTICE_DETAIL_URL, {"notice_id": notice_id})
        info = (payload.get("datas") or {}).get("notice_info") or {}
        return info if isinstance(info, dict) else {}

    async def fetch_bytes(self, url: str) -> bytes:
        # 图片可能跨主机或再跳转一次，这里允许跟随重定向（Cookie 按域名隔离，不会外泄）
        resp = await self._send(
            "GET",
            url,
            headers={"Referer": f"{PORTAL_BASE_URL}/page/11"},
            follow_redirects=True,
        )
        resp.raise_for_status()
        return resp.content

    async def probe_types(self, max_id: int = 100) -> list[tuple[int, str, Any]]:
        """逐个探测 type 编号，返回有效的 (type, 名称, 总条数)。"""
        async def one(type_id: int) -> tuple[int, str, Any] | None:
            try:
                payload = await self.post_api(
                    NOTICE_LIST_URL,
                    {"currentPage": 1, "pageSize": 1, "type": type_id},
                )
            except Exception as exc:  # noqa: BLE001 - 探测时单个失败不影响其他
                logger.debug("探测 type=%s 失败：%s", type_id, exc)
                return None
            datas = payload.get("datas") or {}
            tables = datas.get("tables") or []
            if not tables:
                return None
            name = str(tables[0].get("notice_type_name") or "").strip()
            total = (datas.get("page") or {}).get("total")
            return type_id, name, total

        results = await asyncio.gather(*(one(t) for t in range(max_id + 1)))
        return [r for r in results if r is not None]
