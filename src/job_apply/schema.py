"""The job team's migration history (see teamcore.schema). ``HISTORIES`` is everything
``job-apply db`` manages: the core's tables, then the application tracker's."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from sqlalchemy import MetaData

from teamcore.schema import CORE, Migrations


def _metadata() -> Sequence[MetaData]:
    from . import tracker

    return (tracker.metadata,)


TRACKER = Migrations("job_apply", Path(__file__).resolve().parent / "migrations", _metadata)
HISTORIES = (CORE, TRACKER)
