"""流程编排：fetch（抓取 + 生成 Agent 任务包）/ render（回写要点 → 日报）等命令。"""
from __future__ import annotations

import asyncio
import logging
import re
import shutil
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from .auth import MucAuth, NOTICE_LIST_URL, NOTICE_WEB_URL
from .config import KNOWN_TYPES, Settings
from .content import absolute_url, extract_body
from .digest import write_digest, write_index
from .images import download_images
from .models import Attachment, Notice
from .portal import PortalClient
from .state import (
    STATUS_DONE,
    STATUS_EXTERNAL,
    STATUS_PENDING,
    STATUS_SKIPPED,
    State,
    norm_title,
)
from .timeutil import CHINA_TZ, format_dt, now_cn, parse_api_time
from .workspace import (
    SUMMARIES_FILE,
    TASKS_FILE,
    TEMPLATE_FILE,
    read_summaries,
    write_work_package,
)

logger = logging.getLogger(__name__)

# 正文有效字数低于这个值且带跳转链接 → 视为「站外链接」通知，只标注不整理
EXTERNAL_TEXT_THRESHOLD = 30
# 游标回看的上限：太久没跑时不补齐全部历史
MAX_LOOKBACK_DAYS = 14
DATE_FORMAT = "%Y-%m-%d"


def _to_int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


# 新闻类通知的 organization_name 常是接口占位符，不当作发文单位显示
_PLACEHOLDER_ORGS = {"", "暂无数据", "无", "null", "None"}


def _clean_org(value: Any) -> str:
    text = str(value or "").strip()
    return "" if text in _PLACEHOLDER_ORGS else text


def format_deadline(dt) -> str:
    """截止时间：接口给的多是当天 00:00，只显示日期；带具体时刻的显示到分钟。"""
    if dt is None:
        return ""
    if (dt.hour, dt.minute) == (0, 0):
        return dt.strftime(DATE_FORMAT)
    return format_dt(dt)


def _parse_attachments(raw: Any) -> list[Attachment]:
    if not isinstance(raw, list):
        return []
    out: list[Attachment] = []
    for idx, item in enumerate(raw, start=1):
        if not isinstance(item, dict):
            continue
        name = str(item.get("notice_annex_name") or "").strip() or f"attachment-{idx}"
        out.append(
            Attachment(
                name=name,
                suffix=str(item.get("suffix") or "").strip(),
                annex_id=str(item.get("notice_annex_id") or "").strip(),
            )
        )
    return out


def _window(
    state: State, date: str | None, lookback_days: float, now: datetime
) -> tuple[datetime, datetime | None, str]:
    """计算抓取窗口：指定日期 → 当天；否则从上次完成处回看 2 小时，首次运行回看 lookback 天。"""
    if date:
        start = datetime.strptime(date, DATE_FORMAT).replace(tzinfo=CHINA_TZ)
        return start, start + timedelta(days=1), f"{date} 当天发布的通知"
    floor = now - timedelta(days=MAX_LOOKBACK_DAYS)
    start = now - timedelta(days=lookback_days)
    note = f"最近 {lookback_days:g} 天"
    latest = state.latest_finished_release_time()
    if latest:
        cursor = (
            datetime.strptime(latest, "%Y-%m-%d %H:%M").replace(tzinfo=CHINA_TZ)
            - timedelta(hours=2)
        )
        if cursor < start:
            start = max(cursor, floor)
            note = f"自上次完成处（{latest}）回看 2 小时"
            if cursor < floor:
                note += f"；更早的超过 {MAX_LOOKBACK_DAYS} 天上限，未补齐"
    return start, None, note


async def _build_notice(
    portal: PortalClient,
    settings: Settings,
    work: Path,
    type_id: int,
    item: dict[str, Any],
) -> Notice:
    notice_id = str(item.get("notice_id") or "").strip()
    notes: list[str] = []
    info: dict[str, Any] = {}
    try:
        info = await portal.fetch_detail(notice_id)
    except Exception as exc:  # noqa: BLE001 - 详情失败仍可用列表数据
        notes.append(f"详情接口获取失败（{type(exc).__name__}），正文取自列表数据，附件可能缺失")
        logger.warning("详情接口失败 notice=%s：%s", notice_id, exc)

    content = str(info.get("notice_content") or item.get("notice_content") or "")
    link = absolute_url(info.get("notice_link") or item.get("notice_link"))
    body = extract_body(content)
    # 链接型通知：带跳转链接、正文为空且没有图片（notice_link_state 有时为 0，不能只靠它）
    is_external = bool(link) and body.text_len < EXTERNAL_TEXT_THRESHOLD and not body.image_urls
    notice = Notice(
        notice_id=notice_id,
        type_id=type_id,
        type_name=str(
            item.get("notice_type_name") or KNOWN_TYPES.get(type_id, f"type {type_id}")
        ).strip(),
        title=str(item.get("notice_title") or "").strip(),
        release_time=format_dt(parse_api_time(item.get("notice_release_time"))),
        organization=_clean_org(info.get("organization_name") or item.get("organization_name")),
        deadline=format_deadline(
            parse_api_time(info.get("notice_deadline") or item.get("notice_deadline"))
        ),
        web_url=f"{NOTICE_WEB_URL}?type={type_id}&notice_id={notice_id}&show_type=1",
        is_external=is_external,
        external_url=link,
        body_md=body.body_md,
        attachments=_parse_attachments(info.get("notice_annext") or item.get("notice_annext")),
        notes=notes,
    )
    if not is_external and body.image_urls:
        notice.image_total = len(body.image_urls)
        refs, errors = await download_images(
            portal,
            notice,
            body.image_urls,
            work / "images",
            settings.root or Path.cwd(),
            settings.image_max_side,
        )
        notice.images = refs
        notice.notes.extend(errors)
    return notice


def _rel(settings: Settings, path: Path) -> str:
    try:
        return path.relative_to(settings.root).as_posix() if settings.root else str(path)
    except ValueError:
        return str(path)


def _live_work_dates(settings: Settings) -> set[str]:
    if not settings.work_dir.exists():
        return set()
    return {p.name for p in settings.work_dir.iterdir() if p.is_dir()}


def _pending_count(state: State, digest_date: str) -> int:
    return len(state.pending_rows(digest_date))


def _print_next_step(settings: Settings, digest_date: str) -> None:
    # 打印绝对路径：别家的 Agent 不一定在项目根目录下工作
    work = (settings.work_dir / digest_date).resolve()
    print()
    print("下一步（交给 Agent，完整说明见项目根目录 AGENTS.md）：")
    print(f"  1. 阅读 {work / TASKS_FILE}，按其中说明读图，把要点写入 {work / SUMMARIES_FILE}"
          f"（可复制 {TEMPLATE_FILE} 后填写）")
    print("  2. 运行：uv run muc-daily render")


async def fetch(
    settings: Settings,
    *,
    date: str | None,
    lookback_days: float | None,
    portal: PortalClient | None = None,
) -> int:
    if date:
        try:
            datetime.strptime(date, DATE_FORMAT)
        except ValueError:
            print(f"✗ --date 格式应为 YYYY-MM-DD：{date}")
            return 1

    state = State(settings.db_path).open()
    auth = MucAuth(settings)
    owned_portal = portal is None
    portal = portal or PortalClient(auth, settings)
    try:
        now = now_cn()
        digest_date = date or now.strftime(DATE_FORMAT)
        lookback = settings.lookback_days if lookback_days is None else lookback_days
        start, end, note = _window(state, date, lookback, now)

        # 上次没跑完、工作目录又已不存在的 pending 记录：删掉后在窗口内会重新抓取
        orphans = state.pending_ids_outside(_live_work_dates(settings))
        if orphans:
            state.delete_ids(orphans)
            logger.info("清理 %d 条上次未完成且工作目录已丢失的记录", len(orphans))

        known = state.existing_ids()
        found: dict[str, tuple[int, dict[str, Any]]] = {}
        # 去重键从已入库记录初始化：同一通知挂在多个类型下时各有一个 id，只认 id 会漏
        seen: set[tuple[str, str]] = state.title_day_keys()
        excluded: Counter[str] = Counter()
        async for item in portal.iter_list(
            since_dt=start, until_dt=end, page_size=settings.page_size
        ):
            notice_id = str(item.get("notice_id") or "").strip()
            title = str(item.get("notice_title") or "").strip()
            if not notice_id or not title:
                continue
            type_id = _to_int(item.get("notice_type"))
            type_name = str(item.get("notice_type_name") or KNOWN_TYPES.get(type_id, "")).strip()
            if not settings.accepts(type_id, type_name):
                excluded[type_name or str(type_id)] += 1
                continue
            # 同一通知可能在列表里出现多次（如 新华网 与 校园新闻 各挂一次），按 标题+日期 去重
            day = (parse_api_time(item.get("notice_release_time")) or now).strftime(DATE_FORMAT)
            key = (norm_title(title), day)
            if key in seen:
                continue
            if notice_id in known or notice_id in found:
                continue
            seen.add(key)
            found[notice_id] = (type_id, item)
        if excluded:
            logger.info("按类型过滤掉 %s", "、".join(f"{k} {v} 条" for k, v in excluded.most_common()))

        print(f"✓ 抓取窗口：{note}（{_fmt_window(start, end, now)}）")
        if not found:
            print("✓ 窗口内没有新通知")
            pending = _pending_count(state, digest_date)
            if pending and (settings.work_dir / digest_date).exists():
                print(f"· {digest_date} 仍有 {pending} 条待写要点（工作目录已存在，未改动）")
                _print_next_step(settings, digest_date)
            return 0

        work = settings.work_dir / digest_date
        sem = asyncio.Semaphore(settings.concurrency)

        async def build(args: tuple[int, dict[str, Any]]) -> Notice | None:
            async with sem:
                try:
                    return await _build_notice(portal, settings, work, *args)
                except Exception as exc:  # noqa: BLE001 - 单条失败不影响其他，下轮会重试
                    logger.error("处理通知失败，本轮跳过：%s", exc)
                    return None

        built = [n for n in await asyncio.gather(*(build(v) for v in found.values())) if n]
        state.upsert_notices(built, digest_date, now.strftime("%Y-%m-%d %H:%M:%S"))
        pending = [n for n in built if not n.is_external]
        merged = write_work_package(settings.root or Path.cwd(), work, digest_date, pending)

        external = sum(1 for n in built if n.is_external)
        with_att = sum(1 for n in built if n.attachments)
        images = sum(len({img.index for img in n.images}) for n in pending)
        print(f"✓ 新增 {len(built)} 条：需写要点 {len(pending)} 条，站外链接 {external} 条（仅标注），"
              f"带附件 {with_att} 条，已下载图片 {images} 张")
        print(f"✓ 任务包：{_rel(settings, work)}/{TASKS_FILE}（本日期累计待摘要 {len(merged)} 条）")
        _print_next_step(settings, digest_date)
        return 0
    finally:
        if owned_portal:
            await auth.close()
        state.close()


def _fmt_window(start: datetime, end: datetime | None, now: datetime) -> str:
    left = format_dt(start)
    right = format_dt(end) if end else format_dt(now)
    return f"{left} ~ {right}"


def render(
    settings: Settings,
    *, date: str | None, allow_missing: bool, keep_work: bool
) -> int:
    state = State(settings.db_path).open()
    try:
        if date:
            digest_date = date
        else:
            # 默认取最近的工作目录；没有工作目录时退而刷新最近一份日报
            dates = sorted(_live_work_dates(settings), reverse=True)
            if not dates:
                latest = state.latest_digest_date()
                if not latest:
                    print("没有待处理的工作目录，请先运行：uv run muc-daily fetch")
                    return 1
                digest_date = latest
            else:
                digest_date = dates[0]
        work = settings.work_dir / digest_date
        rows = state.pending_rows(digest_date)
        if not rows:
            now = now_cn().strftime("%Y-%m-%d %H:%M")
            path = write_digest(settings.digest_dir, state, digest_date, now)
            write_index(settings.digest_dir, state, now)
            if path:
                print(f"✓ {digest_date} 没有待写要点的通知，日报与索引已刷新：{_rel(settings, path)}")
            else:
                print(f"· {digest_date} 没有待处理或已完成的通知")
            return 0

        summaries = read_summaries(work / SUMMARIES_FILE)
        ids = {r["notice_id"] for r in rows}
        unknown = sorted(set(summaries) - ids)
        if unknown:
            print(f"⚠ summaries.md 里有 {len(unknown)} 个 id 对不上（已忽略）：{', '.join(unknown[:10])}")
        missing = [r for r in rows if not summaries.get(r["notice_id"], "").strip()]
        if missing and not allow_missing:
            print(f"✗ 还有 {len(missing)} 条通知没有要点，请写入 {_rel(settings, work / SUMMARIES_FILE)} 后重试：")
            for r in missing[:20]:
                print(f"  - {r['notice_id']}  {r['title']}")
            if len(missing) > 20:
                print(f"  … 另有 {len(missing) - 20} 条")
            print("  （或用 --allow-missing 跳过它们，日报里会标注「未生成要点」）")
            return 2

        for r in rows:
            text = summaries.get(r["notice_id"], "").strip()
            state.set_summary(r["notice_id"], text or None, STATUS_DONE if text else STATUS_SKIPPED)
        now = now_cn().strftime("%Y-%m-%d %H:%M")
        path = write_digest(settings.digest_dir, state, digest_date, now)
        write_index(settings.digest_dir, state, now)
        done = sum(1 for r in rows if (summaries.get(r["notice_id"]) or "").strip())
        print(f"✓ 已写入 {done} 条要点" + (f"，{len(rows) - done} 条跳过" if done < len(rows) else ""))
        print(f"✓ 日报：{_rel(settings, path) if path else '（无）'}")
        if not keep_work:
            shutil.rmtree(work, ignore_errors=True)
            print(f"✓ 已清理工作目录（图片不留存）：{_rel(settings, work)}")
            if settings.work_dir.exists() and not any(settings.work_dir.iterdir()):
                settings.work_dir.rmdir()
        return 0
    finally:
        state.close()


async def status(settings: Settings, *, check_session: bool = True) -> int:
    state = State(settings.db_path).open()
    auth = MucAuth(settings)
    try:
        print(f"账号：{'已配置' if settings.has_credentials else '未配置（.env 缺少 MUC_USERNAME / MUC_PASSWORD）'}")
        print("抓取类型：" + settings.describe_types())
        if check_session:
            try:
                await auth.ensure_client()
                print("会话：有效（复用 Cookie 缓存或已重新登录）")
            except Exception as exc:  # noqa: BLE001
                print(f"会话：不可用 —— {exc}")
        else:
            print("会话：未检查")
        counts = state.status_counts()
        print(
            "记录："
            + "，".join(
                f"{label} {counts.get(key, 0)}"
                for key, label in (
                    (STATUS_PENDING, "待写要点"),
                    (STATUS_DONE, "已完成"),
                    (STATUS_EXTERNAL, "站外链接"),
                    (STATUS_SKIPPED, "已跳过"),
                )
            )
        )
        dates = sorted(_live_work_dates(settings), reverse=True)
        if dates:
            print("工作目录：")
            for d in dates:
                print(f"  - {d}  待写要点 {_pending_count(state, d)} 条")
        else:
            print("工作目录：无")
        latest = state.latest_finished_release_time()
        print(f"增量游标：{latest or '尚无（首次运行）'}")
    finally:
        await auth.close()
        state.close()
    return 0


async def list_types(settings: Settings, max_id: int) -> int:
    auth = MucAuth(settings)
    portal = PortalClient(auth, settings)
    try:
        rows = await portal.probe_types(max_id)
        # 合并列表里可能有用 type 参数查不到的类型，再扫最近几页补充
        merged: dict[int, str] = {}
        for page in range(1, 4):
            payload = await portal.post_api(
                NOTICE_LIST_URL, {"currentPage": page, "pageSize": 50}
            )
            for item in (payload.get("datas") or {}).get("tables") or []:
                merged.setdefault(_to_int(item.get("notice_type")), str(item.get("notice_type_name") or ""))
    finally:
        await auth.close()
    if not rows and not merged:
        print("没有探测到任何有效类型（会话可能无效）")
        return 1
    print(f"{'type':>5}  {'名称':<8}  {'总条数':>8}  抓取")
    for type_id, name, total in rows:
        flag = "✓" if settings.accepts(type_id, name) else "—"
        print(f"{type_id:>5}  {name or '?':<8}  {str(total or '?'):>8}  {flag}")
    probed = {t for t, _, _ in rows}
    extra = sorted((t, n) for t, n in merged.items() if t not in probed)
    if extra:
        print("仅合并列表可见（type 参数查不到，抓取时会一并收录）：")
        for type_id, name in extra:
            flag = "✓" if settings.accepts(type_id, name) else "—"
            print(f"{type_id:>5}  {name or '?':<8}  {'?':>8}  {flag}")
    return 0


async def login(settings: Settings) -> int:
    auth = MucAuth(settings)
    try:
        if not settings.has_credentials:
            print("✗ 未配置凭据：请在 .env 中填写 MUC_USERNAME / MUC_PASSWORD")
            return 1
        await auth.force_login()
        print("✓ 登录成功，Cookie 已缓存")
        return 0
    finally:
        await auth.close()


def logout(settings: Settings) -> int:
    removed = settings.cookie_path.exists()
    if removed:
        settings.cookie_path.unlink()
    print("✓ 已删除 Cookie 缓存" if removed else "· 没有 Cookie 缓存")
    return 0
