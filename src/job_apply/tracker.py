"""Application history: what was prepared, its fit, its status, and when it was submitted."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .jobs import Job

_SCHEMA = """
CREATE TABLE IF NOT EXISTS applications (
    job_id TEXT PRIMARY KEY,
    company TEXT NOT NULL,
    title TEXT NOT NULL,
    url TEXT NOT NULL,
    fit INTEGER NOT NULL,
    status TEXT NOT NULL,
    approval_id TEXT,
    problems TEXT NOT NULL DEFAULT '[]',
    updated_at TEXT NOT NULL,
    submitted_at TEXT
)
"""


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


class Tracker:
    def __init__(self, path: str | Path = ":memory:") -> None:
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(path), isolation_level=None, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute(_SCHEMA)

    def close(self) -> None:
        self._conn.close()

    def seen(self, job_id: str) -> bool:
        row = self._conn.execute(
            "SELECT 1 FROM applications WHERE job_id = ?", (job_id,)
        ).fetchone()
        return row is not None

    def save(
        self, job: Job, fit: int, status: str, approval_id: str | None, problems: list[str]
    ) -> None:
        self._conn.execute(
            "INSERT INTO applications (job_id, company, title, url, fit, status, approval_id,"
            " problems, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)"
            " ON CONFLICT(job_id) DO UPDATE SET fit = excluded.fit, status = excluded.status,"
            " approval_id = excluded.approval_id, problems = excluded.problems,"
            " updated_at = excluded.updated_at WHERE applications.submitted_at IS NULL",
            (
                job.id,
                job.company,
                job.title,
                job.url,
                fit,
                status,
                approval_id,
                json.dumps(problems),
                _now(),
            ),
        )

    def mark_submitted(self, job_id: str) -> bool:
        """True the first time; False if this job was already submitted (never submit twice)."""
        updated = self._conn.execute(
            "UPDATE applications SET status = 'submitted', submitted_at = ?, updated_at = ?"
            " WHERE job_id = ? AND submitted_at IS NULL",
            (_now(), _now(), job_id),
        ).rowcount
        return updated == 1

    def submitted(self, job_id: str) -> bool:
        row = self._conn.execute(
            "SELECT submitted_at FROM applications WHERE job_id = ?", (job_id,)
        ).fetchone()
        return row is not None and row["submitted_at"] is not None

    def all(self) -> list[dict[str, Any]]:
        rows = self._conn.execute("SELECT * FROM applications ORDER BY updated_at DESC").fetchall()
        return [{**dict(r), "problems": json.loads(r["problems"])} for r in rows]
