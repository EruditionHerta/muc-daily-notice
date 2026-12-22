"""SQLite 状态：只存摘要与元数据（不留正文和图片），用于去重、增量窗口与日报重渲染。"""
from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path
from typing import Iterable

from .models import Notice

# pending: 等 Agent 写要点；done: 已有摘要；external: 站外链接，无需摘要；skipped: Agent 未完成
STATUS_PENDING = "pending"
STATUS_DONE = "done"
STATUS_EXTERNAL = "external"
STATUS_SKIPPED = "skipped"
FINISHED_STATUSES = (STATUS_DONE, STATUS_EXTERNAL, STATUS_SKIPPED)

SCHEMA = """
CREATE TABLE IF NOT EXISTS notices (
    notice_id     TEXT PRIMARY KEY,
    digest_date   TEXT NOT NULL,
    type_id       INTEGER NOT NULL,
    type_name     TEXT NOT NULL,
    title         TEXT NOT NULL,
    release_time  TEXT NOT NULL DEFAULT '',
    organization  TEXT NOT NULL DEFAULT '',
    deadline      TEXT NOT NULL DEFAULT '',
    web_url       TEXT NOT NULL DEFAULT '',
    is_external   INTEGER NOT NULL DEFAULT 0,
    external_url  TEXT NOT NULL DEFAULT '',
    attachments   TEXT NOT NULL DEFAULT '[]',
    notes         TEXT NOT NULL DEFAULT '[]',
    summary       TEXT,
    status        TEXT NOT NULL DEFAULT 'pending',
    fetched_at    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_notices_digest ON notices(digest_date, status);
CREATE INDEX IF NOT EXISTS idx_notices_status ON notices(status);
"""


def norm_title(title: str) -> str:
    return re.sub(r"\s+", "", title).lower()


class State:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._conn: sqlite3.Connection | None = None

    def open(self) -> "State":
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.path)
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript(SCHEMA)
        self._migrate()
        return self

    def _migrate(self) -> None:
        """旧库补齐后加的列（ALTER TABLE 只能加列，所以这里只处理新增）。"""
        existing = {r["name"] for r in self.conn.execute("PRAGMA table_info(notices)").fetchall()}
        if "organization" not in existing:
            self.conn.execute("ALTER TABLE notices ADD COLUMN organization TEXT NOT NULL DEFAULT ''")
        if "deadline" not in existing:
            self.conn.execute("ALTER TABLE notices ADD COLUMN deadline TEXT NOT NULL DEFAULT ''")
        self.conn.commit()

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    @property
    def conn(self) -> sqlite3.Connection:
        if self._conn is None:
            raise RuntimeError("State 尚未 open()")
        return self._conn

    def existing_ids(self) -> set[str]:
        rows = self.conn.execute("SELECT notice_id FROM notices").fetchall()
        return {r["notice_id"] for r in rows}

    def title_day_keys(self) -> set[tuple[str, str]]:
        """已入库通知的（规范化标题, 发布日期）集合，用于跨类型去重。

        同一条通知可能挂在多个类型下、各有一个 notice_id；只按 id 去重会让它在下一轮
        以另一个 id 再次出现。
        """
        rows = self.conn.execute("SELECT title, release_time FROM notices").fetchall()
        return {(norm_title(r["title"]), r["release_time"][:10]) for r in rows}

    def upsert_notices(self, notices: Iterable[Notice], digest_date: str, fetched_at: str) -> None:
        rows = [
            (
                n.notice_id,
                digest_date,
                n.type_id,
                n.type_name,
                n.title,
                n.release_time,
                n.organization,
                n.deadline,
                n.web_url,
                int(n.is_external),
                n.external_url,
                json.dumps([a.__dict__ for a in n.attachments], ensure_ascii=False),
                json.dumps(n.notes, ensure_ascii=False),
                STATUS_EXTERNAL if n.is_external else STATUS_PENDING,
                fetched_at,
            )
            for n in notices
        ]
        self.conn.executemany(
            """
            INSERT INTO notices (
                notice_id, digest_date, type_id, type_name, title, release_time,
                organization, deadline, web_url,
                is_external, external_url, attachments, notes, status, fetched_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(notice_id) DO UPDATE SET
                type_id = excluded.type_id,
                type_name = excluded.type_name,
                title = excluded.title,
                release_time = excluded.release_time,
                organization = excluded.organization,
                deadline = excluded.deadline,
                web_url = excluded.web_url,
                attachments = excluded.attachments,
                notes = excluded.notes
            """,
            rows,
        )
        self.conn.commit()

    def set_summary(self, notice_id: str, summary: str | None, status: str) -> None:
        self.conn.execute(
            "UPDATE notices SET summary = ?, status = ? WHERE notice_id = ?",
            (summary, status, notice_id),
        )
        self.conn.commit()

    def pending_rows(self, digest_date: str) -> list[sqlite3.Row]:
        return self.conn.execute(
            "SELECT * FROM notices WHERE digest_date = ? AND status = ? ORDER BY release_time DESC",
            (digest_date, STATUS_PENDING),
        ).fetchall()

    def pending_ids_outside(self, live_dates: set[str]) -> list[str]:
        """pending 但其工作目录已不存在的记录（上次没跑完就被清理了）。"""
        if live_dates:
            placeholders = ",".join("?" * len(live_dates))
            rows = self.conn.execute(
                "SELECT notice_id FROM notices WHERE status = ? AND digest_date NOT IN (%s)"
                % placeholders,
                (STATUS_PENDING, *live_dates),
            ).fetchall()
        else:
            rows = self.conn.execute(
                "SELECT notice_id FROM notices WHERE status = ?", (STATUS_PENDING,)
            ).fetchall()
        return [r["notice_id"] for r in rows]

    def delete_ids(self, ids: Iterable[str]) -> None:
        ids = list(ids)
        if ids:
            self.conn.executemany("DELETE FROM notices WHERE notice_id = ?", [(i,) for i in ids])
            self.conn.commit()

    def rows_for_digest(self, digest_date: str) -> list[sqlite3.Row]:
        placeholders = ",".join("?" * len(FINISHED_STATUSES))
        return self.conn.execute(
            "SELECT * FROM notices WHERE digest_date = ? AND status IN (%s)" % placeholders,
            (digest_date, *FINISHED_STATUSES),
        ).fetchall()

    def latest_finished_release_time(self) -> str:
        """已完成记录里最晚的发布时间，作为增量抓取的游标。"""
        placeholders = ",".join("?" * len(FINISHED_STATUSES))
        row = self.conn.execute(
            "SELECT MAX(release_time) AS t FROM notices WHERE status IN (%s)" % placeholders,
            FINISHED_STATUSES,
        ).fetchone()
        return (row["t"] or "") if row else ""

    def latest_digest_date(self) -> str:
        """最近一份已有记录的日报日期；没有则返回空串。"""
        placeholders = ",".join("?" * len(FINISHED_STATUSES))
        row = self.conn.execute(
            "SELECT MAX(digest_date) AS d FROM notices WHERE status IN (%s)" % placeholders,
            FINISHED_STATUSES,
        ).fetchone()
        return (row["d"] or "") if row else ""

    def digest_counts(self) -> list[sqlite3.Row]:
        placeholders = ",".join("?" * len(FINISHED_STATUSES))
        return self.conn.execute(
            """
            SELECT digest_date,
                   COUNT(*) AS total,
                   SUM(is_external) AS external,
                   SUM(CASE WHEN attachments != '[]' THEN 1 ELSE 0 END) AS with_attachments,
                   MIN(fetched_at) AS fetched_at
            FROM notices WHERE status IN (%s)
            GROUP BY digest_date ORDER BY digest_date DESC
            """
            % placeholders,
            FINISHED_STATUSES,
        ).fetchall()

    def status_counts(self) -> dict[str, int]:
        rows = self.conn.execute("SELECT status, COUNT(*) AS n FROM notices GROUP BY status").fetchall()
        return {r["status"]: r["n"] for r in rows}
