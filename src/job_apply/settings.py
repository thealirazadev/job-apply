"""Runtime settings and the integrations built from them, all read from the environment.

Every password and token can also come from a file: ``SMTP_PASSWORD_FILE`` beats
``SMTP_PASSWORD``, which suits Docker and Kubernetes secrets.
"""

from __future__ import annotations

import os
from collections.abc import Mapping

from sqlalchemy import Engine

from teamcore import MailNotConfigured, SMTPClient, local_database, make_engine

from .profile import Profile
from .submit import EmailSubmitter, Submitter


def _env(env: Mapping[str, str] | None) -> Mapping[str, str]:
    return os.environ if env is None else env


def database(env: Mapping[str, str] | None = None) -> str:
    """``DATABASE_URL`` (Postgres in production), else a SQLite file at ``JOBS_DB``."""
    return local_database("JOBS_DB", "var/jobs.db", env)


def engine(env: Mapping[str, str] | None = None) -> Engine:
    return make_engine(database(env))


def email_submitter(
    profile: Profile, env: Mapping[str, str] | None = None, fallback: Submitter | None = None
) -> EmailSubmitter:
    try:
        return EmailSubmitter(profile, SMTPClient.from_env(env), fallback)
    except MailNotConfigured as exc:
        raise SystemExit(f"{exc} to email applications") from exc
