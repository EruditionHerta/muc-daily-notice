"""日报渲染：把某个日期的已完成记录渲染成 Markdown，并维护日报索引。"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from .config import TYPE_ORDER
from .state import State
from .workspace import is_bullet_like


def _type_order_key(type_id: int) -> tuple[int, int]:
    rank = TYPE_ORDER.index(type_id) if type_id in TYPE_ORDER else len(TYPE_ORDER)
    return (rank, type_id)


def _attachments(row: sqlite3.Row) -> list[dict]:
    try:
        return json.loads(row["attachments"] or "[]")
    except ValueError:
        return []


def _notes(row: sqlite3.Row) -> list[str]:
    try:
        return json.loads(row["notes"] or "[]")
    except ValueError:
        return []


def _render_notice(index: int, row: sqlite3.Row) -> list[str]:
    title = row["title"]
    when = f"`{row['release_time']}`" if row["release_time"] else "时间未知"
    who = [row["organization"]] if row["organization"] else []
    out = [f"### {index}. {title}"]
    if row["is_external"]:
        url = row["external_url"]
        out.append(
            " · ".join([when, *who, f"**站外链接**（未整理内容）：<{url}>", f"[门户记录]({row['web_url']})"])
        )
        out.append("")
        return out

    parts = [when, *who, f"[原文]({row['web_url']})"]
    atts = _attachments(row)
    if atts:
        parts.append(f"附件 {len(atts)} 个")
    out.append(" · ".join(parts))
    out.append("")

    summary = (row["summary"] or "").strip()
    if summary:
        out.append(summary if is_bullet_like(summary) else f"- {summary}")
    else:
        out.append("（本轮未生成要点，请查看原文）")
    out.append("")

    extras: list[str] = []
    if atts:
        names = "、".join(f"`{a.get('name', '')}`" for a in atts)
        extras.append(f"> 附件（需登录门户下载，未查看）：{names}")
    if row["external_url"]:
        extras.append(f"> 文内链接：<{row['external_url']}>")
    for note in _notes(row):
        extras.append(f"> ⚠ {note}")
    if extras:
        out.extend(extras)
        out.append("")
    return out


def render_digest(rows: list[sqlite3.Row], digest_date: str, generated_at: str) -> str:
    groups: dict[int, list[sqlite3.Row]] = {}
    names: dict[int, str] = {}
    for row in rows:
        groups.setdefault(row["type_id"], []).append(row)
        names.setdefault(row["type_id"], row["type_name"] or f"type {row['type_id']}")
    ordered = sorted(groups, key=_type_order_key)

    external = sum(1 for r in rows if r["is_external"])
    with_attachments = sum(1 for r in rows if _attachments(r))
    stats = " · ".join(f"{names[t]} {len(groups[t])}" for t in ordered)
    lines = [
        f"# 中央民族大学信息门户通知日报 · {digest_date}",
        "",
        f"> 生成于 {generated_at} · 共 {len(rows)} 条（{stats}）"
        f"· 其中站外链接 {external} 条、带附件 {with_attachments} 条",
        "",
        "> 附件仅标注、未下载；「站外链接」的通知未整理内容；要点由 Agent 依据正文与图片整理，细节以原文为准。",
        "",
    ]
    for type_id in ordered:
        members = sorted(groups[type_id], key=lambda r: r["release_time"], reverse=True)
        lines.append(f"## {names[type_id]}（{len(members)}）")
        lines.append("")
        for i, row in enumerate(members, start=1):
            lines.extend(_render_notice(i, row))
    return "\n".join(lines).rstrip() + "\n"


def write_digest(digest_dir: Path, state: State, digest_date: str, generated_at: str) -> Path | None:
    rows = state.rows_for_digest(digest_date)
    if not rows:
        return None
    digest_dir.mkdir(parents=True, exist_ok=True)
    path = digest_dir / f"{digest_date}.md"
    path.write_text(render_digest(rows, digest_date, generated_at), encoding="utf-8")
    return path


def write_index(digest_dir: Path, state: State, generated_at: str) -> Path:
    lines = [
        "# 通知日报索引",
        "",
        f"> 更新于 {generated_at}。每天一份，正文图片不留存，只保留要点摘要。",
        "",
        "| 日期 | 条数 | 站外链接 | 带附件 |",
        "| --- | ---: | ---: | ---: |",
    ]
    for r in state.digest_counts():
        lines.append(
            f"| [{r['digest_date']}]({r['digest_date']}.md) | {r['total']} | "
            f"{r['external'] or 0} | {r['with_attachments'] or 0} |"
        )
    digest_dir.mkdir(parents=True, exist_ok=True)
    path = digest_dir / "README.md"
    path.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")
    return path
