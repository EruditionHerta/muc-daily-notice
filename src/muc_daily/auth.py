"""统一身份认证：SM2 加密登录 + Cookie 持久化 + 会话失效自动重登。

登录流程移植自校友项目 KardeniaPoyu/astrbot_plugin_MUC_Notices 与
MoMoJee/MucNoticeEngine 的 auth_service.py：
GET 登录页 → 解析 flowId 与实时 SM2 公钥 → 加密密码 → POST → 跟随重定向 →
调门户接口校验会话。CAS 会不定期轮换公钥，所以公钥必须每次从登录页解析，不能写死。
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import re
import stat
from typing import Any

import httpx

from .config import Settings

logger = logging.getLogger(__name__)

LOGIN_PAGE_URL = "https://ca.muc.edu.cn/zfca/login"
PORTAL_BASE_URL = "https://my.muc.edu.cn"
PORTAL_SERVICE = f"{PORTAL_BASE_URL}/user/simpleSSOLogin"
NOTICE_LIST_URL = f"{PORTAL_BASE_URL}/comsys-portal-notice-web/getNoticeByPage"
NOTICE_DETAIL_URL = f"{PORTAL_BASE_URL}/comsys-portal-notice-web/getNotice"
NOTICE_WEB_URL = f"{PORTAL_BASE_URL}/page/11#/print"
# 会话失效时接口仍返回 HTTP 200，但响应开头带这个标记。
SESSION_INVALID_MARK = "error_comsys_session_invalid"

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)
HTML_HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
}
AJAX_HEADERS = {
    "User-Agent": USER_AGENT,
    "Origin": PORTAL_BASE_URL,
    "Referer": f"{PORTAL_BASE_URL}/page/11",
    "X-Requested-With": "XMLHttpRequest",
    "Accept": "application/json, text/plain, */*",
    "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
}
FLOW_ID_PATTERN = re.compile(r'name="flowId"\s+value="([^"]+)"')
PUBLIC_KEY_PATTERN = re.compile(r'"publicKey"\s*:\s*"([^"]+)"')
# 登录页是服务端渲染的模板：无错误时这两个槽位渲染成 var error = null; / var mfaType = null;
ERROR_SLOT_PATTERN = re.compile(r"var\s+error\s*=\s*(.+?);\s*$", re.M)
MFA_SLOT_PATTERN = re.compile(r"var\s+mfaType\s*=\s*(.+?);\s*$", re.M)


def _slot_value(html: str, pattern: re.Pattern[str]) -> str:
    found = pattern.search(html)
    if not found:
        return ""
    value = found.group(1).strip()
    return "" if value in ("null", "''", '""') else value


class LoginError(RuntimeError):
    """登录失败或未配置凭据。"""


def sm2_encrypt(plaintext: str, public_key_b64: str) -> str:
    """用登录页下发的 SM2 公钥加密口令，返回 base64（C1C3C2 结构，与门户前端一致）。"""
    from gmssl.sm2 import CryptSM2  # 延迟导入：只有登录时才需要

    raw = base64.b64decode(public_key_b64)
    if len(raw) == 65 and raw[0] == 0x04:
        point = raw[1:].hex()
    elif len(raw) == 64:
        point = raw.hex()
    else:
        raise LoginError(f"SM2 公钥格式异常（{len(raw)} 字节）")
    sm2 = CryptSM2(private_key="unused", public_key=point, mode=1)
    return base64.b64encode(sm2.encrypt(plaintext.encode("utf-8"))).decode("ascii")


def looks_like_invalid_session(resp: httpx.Response) -> bool:
    return SESSION_INVALID_MARK in resp.text[:200]


class MucAuth:
    """负责登录、复用 Cookie，向调用方提供会话已校验的 httpx client。"""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._client: httpx.AsyncClient | None = None
        self._lock = asyncio.Lock()
        self._logged_in = False
        # 每次成功登录 +1。并发请求同时发现会话失效时，凭它判断是否已被别的协程重登。
        self.epoch = 0

    @property
    def logged_in(self) -> bool:
        return self._logged_in

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None
        self._logged_in = False

    async def ensure_client(self) -> httpx.AsyncClient:
        """返回会话已校验的 client；必要时先加载 Cookie 缓存或重新登录。"""
        async with self._lock:
            if self._logged_in and self._client is not None:
                return self._client
            if self._client is None:
                self._client = httpx.AsyncClient(
                    follow_redirects=False,
                    timeout=self.settings.request_timeout,
                    headers={"User-Agent": USER_AGENT},
                )
            client = self._client
            if await self._load_cookies(client) and await self._session_valid(client):
                logger.info("Cookie 缓存有效，直接复用")
                self._logged_in = True
                return client
            if not self.settings.has_credentials:
                raise LoginError("会话无效且未配置凭据：请在 .env 中填写 MUC_USERNAME / MUC_PASSWORD")
            await self._login(client)
            await self._save_cookies(client)
            self._logged_in = True
            self.epoch += 1
            logger.info("登录成功，Cookie 已缓存")
            return client

    async def relogin_if_stale(self, epoch: int) -> None:
        """请求发现会话失效时调用；若其他协程已经重登过（epoch 变化）则什么都不做。"""
        async with self._lock:
            stale = self.epoch == epoch and self._logged_in
            if stale:
                self._logged_in = False
                logger.info("会话失效，准备重新登录")
        if stale:
            await self.ensure_client()

    async def force_login(self) -> None:
        """丢弃 Cookie 缓存，强制重新登录（`muc-daily login`）。"""
        async with self._lock:
            self._logged_in = False
            self._remove_cookies()
        await self.ensure_client()

    async def _login(self, client: httpx.AsyncClient) -> None:
        login_url = f"{LOGIN_PAGE_URL}?service={httpx.URL(PORTAL_SERVICE)}"
        resp = await client.get(login_url, headers=HTML_HEADERS)
        if resp.is_redirect:
            # CAS 侧会话仍在：登录页直接 302 带 ticket 跳回门户。
            final = await self._follow_redirects(client, resp)
            if self._portal_ready(final) and await self._session_valid(client):
                logger.info("CAS 会话仍有效，免密登录")
                return
            resp = await client.get(login_url, headers=HTML_HEADERS)
        resp.raise_for_status()
        html = resp.text

        flow = FLOW_ID_PATTERN.search(html)
        if not flow:
            raise LoginError("登录页中未找到 flowId（页面结构可能已变化）")
        key = PUBLIC_KEY_PATTERN.search(html)
        if not key:
            raise LoginError("登录页中未找到 SM2 公钥（页面结构可能已变化）")
        encrypted = sm2_encrypt(self.settings.password, key.group(1))

        resp = await client.post(
            login_url,
            data={
                "username": self.settings.username,
                "password": encrypted,
                "loginType": "username_password",
                "flowId": flow.group(1),
                "captcha": "",
                "delegator": "",
                "tokenCode": "",
                "continue": "",
                "asserts": "",
                "submit": "登录",
                "pageFrom": "",
            },
            headers={
                **HTML_HEADERS,
                "Referer": login_url,
                "Content-Type": "application/x-www-form-urlencoded",
            },
        )
        final = await self._follow_redirects(client, resp)
        if self._portal_ready(final) and await self._session_valid(client):
            return
        raise LoginError(self._describe_failure(final))

    @staticmethod
    def _describe_failure(resp: httpx.Response) -> str:
        where = str(resp.url)
        if "ca.muc.edu.cn" in where:
            error = _slot_value(resp.text, ERROR_SLOT_PATTERN)
            if error:
                return f"认证页返回错误：{error[:200]}"
            mfa = _slot_value(resp.text, MFA_SLOT_PATTERN)
            if mfa:
                return f"账号要求多因素验证（mfaType={mfa[:80]}），本工具不支持，请改用其他登录方式"
            return f"登录未通过，仍停留在认证页且未给出原因（可能是账号或密码错误）。最终地址：{where}"
        if "my.muc.edu.cn" in where:
            return (
                f"已跳回门户但会话校验未通过（状态码 {resp.status_code}），"
                "可能是密码加密公钥已轮换或会话异常"
            )
        return f"登录后落在未知页面：{where}（状态码 {resp.status_code}）"

    @staticmethod
    async def _follow_redirects(
        client: httpx.AsyncClient, resp: httpx.Response, *, limit: int = 10
    ) -> httpx.Response:
        """手动跟随 Location，最多 limit 跳（CAS 票据链）。"""
        location = resp.headers.get("Location", "")
        while location and limit > 0:
            if location.startswith("/"):
                location = f"{resp.url.scheme}://{resp.url.netloc}{location}"
            resp = await client.get(location, headers=HTML_HEADERS)
            location = resp.headers.get("Location", "")
            limit -= 1
        return resp

    @staticmethod
    def _portal_ready(resp: httpx.Response) -> bool:
        return "my.muc.edu.cn" in str(resp.url) and resp.status_code == 200

    @staticmethod
    async def _session_valid(client: httpx.AsyncClient) -> bool:
        """调一个轻量的门户接口确认会话可用（落回门户 200 并不代表登录成功）。"""
        try:
            resp = await client.post(
                NOTICE_LIST_URL,
                data={"currentPage": 1, "pageSize": 1, "type": 5},
                headers=AJAX_HEADERS,
            )
            if resp.status_code != 200 or looks_like_invalid_session(resp):
                return False
            payload = resp.json()
            return isinstance(payload, dict) and "datas" in payload and payload.get("state") is not False
        except Exception:  # noqa: BLE001 - 任何异常都只说明会话不可用
            return False

    def _remove_cookies(self) -> None:
        try:
            self.settings.cookie_path.unlink(missing_ok=True)
        except OSError as exc:
            logger.warning("删除 Cookie 缓存失败：%s", exc)

    async def _save_cookies(self, client: httpx.AsyncClient) -> None:
        try:
            cookies = [
                {
                    "name": cookie.name,
                    "value": cookie.value,
                    "domain": cookie.domain,
                    "path": cookie.path or "/",
                }
                for cookie in client.cookies.jar
            ]
            if not cookies:
                logger.warning("没有可保存的 Cookie")
                return
            path = self.settings.cookie_path
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(cookies, ensure_ascii=False), encoding="utf-8")
            try:  # 仅所有者可读写（Windows 上基本是空操作）
                path.chmod(stat.S_IRUSR | stat.S_IWUSR)
            except OSError:
                pass
            logger.info("已缓存 %d 个 Cookie", len(cookies))
        except OSError as exc:
            logger.warning("保存 Cookie 失败：%s", exc)

    async def _load_cookies(self, client: httpx.AsyncClient) -> bool:
        path = self.settings.cookie_path
        if not path.exists():
            return False
        try:
            data: Any = json.loads(path.read_text(encoding="utf-8"))
            client.cookies.clear()
            for c in data:
                client.cookies.set(
                    name=c["name"],
                    value=c["value"],
                    domain=c.get("domain", ""),
                    path=c.get("path", "/"),
                )
            return bool(data)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            logger.warning("加载 Cookie 缓存失败，将重新登录：%s", exc)
            return False
