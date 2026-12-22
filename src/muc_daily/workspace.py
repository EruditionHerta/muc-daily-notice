"""工作目录：程序写给 Agent 的任务包（TASKS.md + 图片 + 摘要模板），以及 Agent 回写的 summaries.md。"""
from __future__ import annotations

import json
import logging
import re
from pathlib import Path

from .config import TYPE_ORDER
from .content import IMG_MARK
from .models import Notice

logger = logging.getLogger(__name__)

TASKS_FILE = "TASKS.md"
NOTICES_FILE = "notices.json"
TEMPLATE_FILE = "summaries.template.md"
SUMMARIES_FILE = "summaries.md"

# `## notice:<id>` 标题行；级别放宽到 2~4 级，标题后多写文字也认
SUMMARY_HEADING = re.compile(r"^#{2,4}\s*`?notice:\s*([A-Za-z0-9_.:-]+)", re.M)
_LIST_START = re.compile(r"^\s*(-|\*|\+|\d+[.、)]|\|)")


def work_path(root: Path, base: Path, digest_date: str) -> Path:
    return base / digest_date


def _order_key(n: Notice) -> tuple:
    rank = TYPE_ORDER.index(n.type_id) if n.type_id in TYPE_ORDER else len(TYPE_ORDER)
    return (rank, n.release_time)


def write_work_package(root: Path, work: Path, digest_date: str, notices: list[Notice]) -> list[Notice]:
    """写入（或合并到）工作目录，返回其中全部待摘要通知。"""
    path = work / NOTICES_FILE
    existing: list[Notice] = []
    if path.exists():
        try:
            existing = [Notice.from_dict(d) for d in json.loads(path.read_text(encoding="utf-8"))]
        except (ValueError, KeyError, TypeError, OSError) as exc:
            logger.warning("已有的 %s 无法解析，将覆盖：%s", path.name, exc)
    have = {n.notice_id for n in existing}
    merged = existing + [n for n in notices if n.notice_id not in have]
    merged.sort(key=_order_key)

    (work / "images").mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps([n.to_dict() for n in merged], ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (work / TASKS_FILE).write_text(render_tasks(root, work, digest_date, merged), encoding="utf-8")
    (work / TEMPLATE_FILE).write_text(render_template(digest_date, merged), encoding="utf-8")
    return merged


def _attachment_line(n: Notice) -> str:
    if not n.attachments:
        return "- 附件：无"
    names = "、".join(a.name for a in n.attachments)
    return f"- 附件（{len(n.attachments)} 个，仅标注、不下载）：{names}"


def render_tasks(root: Path, work: Path, digest_date: str, notices: list[Notice]) -> str:
    pending = [n for n in notices if not n.is_external]
    images_total = sum(len({img.index for img in n.images}) for n in pending)
    lines = [
        f"# 通知要点任务 · {digest_date}",
        "",
        f"> 共 **{len(pending)}** 条通知需要写要点摘要（已下载图片 {images_total} 张）。",
        f"> 工作目录：`{work}`；图片以绝对路径给出，用读图工具逐张查看。",
        ">",
        "> **步骤**",
        "> 1. 逐条阅读下方正文；标有图片的，用读图工具**逐张查看**（长图会切成多片，每片都要读）。图片里的表格、名单、时间地点、金额名额等关键信息必须读出来，不能只写「见图片」；小字看不清就先裁剪放大再读，不要靠猜。",
        f"> 2. 把 `{TEMPLATE_FILE}` 复制为 `{SUMMARIES_FILE}`，在每个 `## notice:<id>` 标题下写该条要点。标题行必须原样保留、id 不能改。",
        "> 3. 全部写完后运行：`uv run muc-daily render`；退出码 2 表示还有通知没写要点，按列出的 id 补齐后重跑。",
        f"> 不要修改 `{NOTICES_FILE}` 和 `images/`；render 成功后会自动删除本目录（图片不留存）。完整操作手册见项目根目录 `AGENTS.md`。",
        "",
        "## 要点要求",
        "",
        "- 用 1~3 句话或 2~5 条要点说清：这是什么事、面向谁、关键时间/地点/截止日期、需要做什么（如何报名/申请/提交）、关键条件与数字。",
        "- 正文或图片里的表格若是核心信息（日程、名额分配、名单等），用 Markdown 表格或列表给出；上百人的长名单只概述（如「公示拟录取 35 人，名单见原文」）。",
        "- 只依据正文与图片内容，不臆造、不补充外部知识；图片模糊看不清时注明「图片不清晰，需查看原文」。",
        "- 不要寒暄和套话，直接陈述。",
        "",
        "---",
        "",
        f"## 待摘要通知（{len(pending)} 条）",
        "",
    ]
    for n in pending:
        lines.extend(_render_task(root, n))
    return "\n".join(lines).rstrip() + "\n"


def _render_task(root: Path, n: Notice) -> list[str]:
    out = [f"### [{n.type_name}] {n.title}", ""]
    out.append(f"- notice_id：`{n.notice_id}`")
    out.append(f"- 发布时间：{n.release_time or '未知'}")
    if n.organization:
        out.append(f"- 发文单位：{n.organization}")
    if n.deadline:
        out.append(f"- 门户有效期至：{n.deadline}（发布者设置的展示期限，不是办事截止时间；截止日期以正文为准）")
    out.append(f"- 原文：{n.web_url}")
    out.append(_attachment_line(n))
    if n.external_url:
        out.append(f"- 文内链接：{n.external_url}")
    for note in n.notes:
        out.append(f"- ⚠ {note}")
    out.append("")
    out.append("**正文：**")
    out.append("")
    out.append(_mark_failed_images(n) or "（无正文内容，请根据标题写一句要点）")
    out.append("")
    if n.images:
        out.append(f"**图片（{n.image_total} 张，请逐张读图）：**")
        out.append("")
        out.extend(f"- {img.label}：`{(root / img.path).resolve()}`" for img in n.images)
        out.append("")
    out.append("---")
    out.append("")
    return out


def _mark_failed_images(n: Notice) -> str:
    """把下载失败的图片占位改写成明确提示，避免 Agent 以为有图可读。"""
    body = n.body_md.strip()
    ok = {img.index for img in n.images}
    for idx in range(1, n.image_total + 1):
        if idx not in ok:
            body = body.replace(IMG_MARK.format(n=idx), f"【图片{idx}：下载失败，需查看原文】")
    return body


def render_template(digest_date: str, notices: list[Notice]) -> str:
    lines = [
        f"# 摘要回写文件 · {digest_date}",
        "",
        "<!-- 每个 `## notice:<id>` 标题下写该条要点（Markdown）。标题行必须原样保留，不要删除。 -->",
        "",
    ]
    for n in notices:
        if n.is_external:
            continue
        lines.append(f"## notice:{n.notice_id}")
        lines.append("")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def read_summaries(path: Path) -> dict[str, str]:
    """解析 summaries.md：`## notice:<id>` 之后的全部内容即该条要点。"""
    if not path.exists():
        return {}
    text = path.read_text(encoding="utf-8-sig")
    result: dict[str, str] = {}
    current: str | None = None
    parts: list[str] = []
    for line in text.splitlines():
        found = SUMMARY_HEADING.match(line)
        if found:
            if current is not None:
                result[current] = "\n".join(parts).strip()
            current, parts = found.group(1), []
        elif current is not None:
            parts.append(line)
    if current is not None:
        result[current] = "\n".join(parts).strip()
    return result


def is_bullet_like(summary: str) -> bool:
    """单行且不以列表/表格开头 → 日报里补一个列表符号。"""
    return "\n" in summary or bool(_LIST_START.match(summary))
