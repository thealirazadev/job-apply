"""Runtime settings and the integrations built from them, all read from the environment.

Every password and token can also come from a file: ``SMTP_PASSWORD_FILE`` beats
``SMTP_PASSWORD``, which suits Docker and Kubernetes secrets.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path

from sqlalchemy import Engine

from teamcore import make_engine, secret

from .profile import Profile
from .submit import EmailSubmitter


def _env(env: Mapping[str, str] | None) -> Mapping[str, str]:
    return os.environ if env is None else env


def _int(env: Mapping[str, str], name: str, default: int) -> int:
    raw = env.get(name, "").strip()
    return int(raw) if raw else default


def database(env: Mapping[str, str] | None = None) -> str:
    """``DATABASE_URL`` (Postgres in production), else a SQLite file at ``JOBS_DB``."""
    env = _env(env)
    url = secret("DATABASE_URL", env)
    if url:
        return url
    path = Path(env.get("JOBS_DB", "var/jobs.db"))
    path.parent.mkdir(parents=True, exist_ok=True)
    return str(path)


def engine(env: Mapping[str, str] | None = None) -> Engine:
    return make_engine(database(env))


def email_submitter(profile: Profile, env: Mapping[str, str] | None = None) -> EmailSubmitter:
    env = _env(env)
    host = env.get("SMTP_HOST")
    if not host:
        raise SystemExit("set SMTP_HOST (and SMTP_USERNAME / SMTP_PASSWORD) to email applications")
    security = env.get("SMTP_SECURITY", "starttls")
    return EmailSubmitter(
        profile,
        host,
        _int(env, "SMTP_PORT", {"ssl": 465, "none": 25}.get(security, 587)),
        env.get("SMTP_USERNAME") or None,
        secret("SMTP_PASSWORD", env),
        security=security,  # type: ignore[arg-type]
    )
