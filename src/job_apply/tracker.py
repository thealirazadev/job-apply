"""Application history: what was prepared, its fit, its status, and when it was submitted.

SQLAlchemy Core, so it runs on a SQLite file or on Postgres. ``mark_submitted`` is a single
conditional ``UPDATE``: two workers racing on the same job can't both submit it.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import Column, Engine, Integer, MetaData, String, Table, Text, select, update
from sqlalchemy.dialects import postgresql, sqlite

from teamcore import coerce_engine

from .jobs import Job

metadata = MetaData()
applications = Table(
    "applications",
    metadata,
    Column("job_id", String(200), primary_key=True),
    Column("company", Text, nullable=False),
    Column("title", Text, nullable=False),
    Column("url", Text, nullable=False),
    Column("fit", Integer, nullable=False),
    Column("status", String(32), nullable=False),
    Column("approval_id", String(32)),
    Column("problems", Text, nullable=False, default="[]"),
    Column("updated_at", String(40), nullable=False),
    Column("submitted_at", String(40)),
    Column("submitted_to", Text),
)


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


class Tracker:
    def __init__(self, database: Engine | str | Path | None = None) -> None:
        self.engine, self._owned = coerce_engine(database)
        metadata.create_all(self.engine)

    def close(self) -> None:
        if self._owned:
            self.engine.dispose()

    def seen(self, job_id: str) -> bool:
        query = select(applications.c.job_id).where(applications.c.job_id == job_id)
        with self.engine.connect() as conn:
            return conn.execute(query).first() is not None

    def save(
        self, job: Job, fit: int, status: str, approval_id: str | None, problems: list[str]
    ) -> None:
        dialect = postgresql if self.engine.dialect.name == "postgresql" else sqlite
        statement = dialect.insert(applications).values(
            job_id=job.id,
            company=job.company,
            title=job.title,
            url=job.url,
            fit=fit,
            status=status,
            approval_id=approval_id,
            problems=json.dumps(problems),
            updated_at=_now(),
        )
        statement = statement.on_conflict_do_update(
            index_elements=[applications.c.job_id],
            set_={
                name: statement.excluded[name]
                for name in ("fit", "status", "approval_id", "problems", "updated_at")
            },
            where=applications.c.submitted_at.is_(None),
        )
        with self.engine.begin() as conn:
            conn.execute(statement)

    def mark_submitted(self, job_id: str, where: str | None = None) -> bool:
        """True the first time; False if this job was already submitted (never submit twice)."""
        now = _now()
        statement = (
            update(applications)
            .where(applications.c.job_id == job_id, applications.c.submitted_at.is_(None))
            .values(status="submitted", submitted_at=now, updated_at=now, submitted_to=where)
        )
        with self.engine.begin() as conn:
            return conn.execute(statement).rowcount == 1

    def record_destination(self, job_id: str, where: str) -> None:
        with self.engine.begin() as conn:
            conn.execute(
                update(applications)
                .where(applications.c.job_id == job_id)
                .values(submitted_to=where)
            )

    def submitted(self, job_id: str) -> bool:
        query = select(applications.c.submitted_at).where(applications.c.job_id == job_id)
        with self.engine.connect() as conn:
            row = conn.execute(query).first()
        return row is not None and row[0] is not None

    def all(self) -> list[dict[str, Any]]:
        query = select(applications).order_by(applications.c.updated_at.desc())
        with self.engine.connect() as conn:
            rows = conn.execute(query).mappings().all()
        return [{**dict(r), "problems": json.loads(r["problems"])} for r in rows]
