"""The job-apply migrations build exactly the tables the code defines, on SQLite and Postgres."""

import os
from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import Engine, text

from job_apply.cli import main
from job_apply.schema import HISTORIES, TRACKER
from job_apply.tracker import Tracker
from teamcore import make_engine, schema

POSTGRES = os.environ.get("TEST_DATABASE_URL", "")


@pytest.fixture(params=["sqlite", "postgres"])
def engine(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[Engine]:
    if request.param == "postgres":
        if not POSTGRES:
            pytest.skip("TEST_DATABASE_URL not set")
        built = make_engine(POSTGRES)
        with built.begin() as conn:
            conn.execute(text("DROP SCHEMA public CASCADE"))
            conn.execute(text("CREATE SCHEMA public"))
    else:
        built = make_engine(str(tmp_path / "team.db"))
    yield built
    built.dispose()


def test_migrations_match_the_tables(engine: Engine) -> None:
    for history in HISTORIES:
        schema.upgrade(engine, history)
        assert schema.differences(engine, history) == []
    schema.downgrade(engine, TRACKER, "base")
    schema.upgrade(engine, TRACKER)
    assert schema.differences(engine, TRACKER) == []


def test_a_database_made_by_create_all_is_taken_over(engine: Engine) -> None:
    for metadata in TRACKER.metadata():
        metadata.create_all(engine)
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO applications (job_id, company, title, url, fit, status, problems, "
                "updated_at) VALUES ('j1', 'Acme', 'Dev', 'https://x', 80, 'prepared', '[]', 'now')"
            )
        )
    Tracker(engine)
    assert schema.is_current(engine, TRACKER)
    assert schema.differences(engine, TRACKER) == []
    with engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM applications")).scalar() == 1


def test_db_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("DATABASE_URL", str(tmp_path / "cli.db"))
    assert main(["db", "check"]) == 1
    assert main(["db", "upgrade"]) == 0
    assert main(["db", "check"]) == 0
    out = capsys.readouterr().out
    assert "teamcore: teamcore_0001 (current)" in out
    assert "job_apply: job_apply_0001 (current)" in out
