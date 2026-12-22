"""Tracker on SQLite and Postgres, PDF documents, real SMTP (aiosmtpd, with TLS), job-board
paging and retries, the review screen, settings and the new commands."""

import base64
import io
import json
import os
import re
import smtplib
import socket
import ssl
from collections.abc import Iterator
from email import message_from_bytes, policy
from email.message import EmailMessage
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
import trustme
from aiosmtpd.controller import Controller
from aiosmtpd.smtp import AuthResult, Envelope, Session
from fastapi.testclient import TestClient
from pypdf import PdfReader
from sqlalchemy import Engine

from job_apply import api, cli, settings
from job_apply.jobs import AshbyBoard, GreenhouseBoard, Job, LeverBoard
from job_apply.pdf import letter_pdf, markdown_pdf
from job_apply.pipeline import Application
from job_apply.profile import Profile
from job_apply.submit import EmailSubmitter, PacketExporter, documents, submit_approved
from job_apply.tracker import Tracker
from teamcore import (
    ApprovalStatus,
    ApprovalStore,
    IntegrationError,
    MemoryRateLimiter,
    SMTPClient,
)
from teamcore.web import Reviewers

ROOT = Path(__file__).resolve().parents[1]
PROFILE = ROOT / "examples" / "profile.toml"
DEJAVU = Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")
TOKEN = "sam-review-token-123456"
API = "api-token-abcdefghijklmnop"

CV = """# Ana Müller
Backend engineer
ana@example.dev | Berlin

## Summary
Builds reliable payment systems “end to end” — calm under pressure.

## Experience

### Senior Engineer, Northwind
2021-03 to present
- Cut checkout latency by 40% with **careful caching**
- Ran the on-call rotation for 6 engineers

## Skills
Python, PostgreSQL
"""


def text_of(pdf: bytes) -> str:
    return "\n".join(page.extract_text() for page in PdfReader(io.BytesIO(pdf)).pages)


def application(**changes: Any) -> Application:
    base = Application(
        job_id="gh-acme-1",
        company="Acme",
        title="Backend Engineer",
        url="https://boards.greenhouse.io/acme/jobs/1",
        apply_email="jobs@acme.test",
        cv_markdown=CV,
        cover_letter="Dear team,\n\nI build payment systems.\n\nAna Müller\nana@example.dev\n",
    )
    return base.model_copy(update=changes)


@pytest.fixture(scope="module")
def profile() -> Profile:
    return Profile.load(PROFILE)


# ---------------------------------------------------------------- tracker


def test_tracker_submits_once(engine: Engine) -> None:
    tracker = Tracker(engine)
    job = Job(id="j1", company="Acme", title="Eng", url="u", description="d")
    tracker.save(job, 70, "awaiting_approval", "a1", ["weak summary"])
    assert tracker.seen("j1") and not tracker.seen("j2")
    assert tracker.mark_submitted("j1", "packet") is True
    assert tracker.mark_submitted("j1") is False
    tracker.save(job, 10, "skipped", None, [])  # a submitted application is never overwritten
    (row,) = tracker.all()
    assert (row["status"], row["fit"], row["submitted_to"]) == ("submitted", 70, "packet")
    tracker.record_destination("j1", "emailed")
    assert tracker.all()[0]["submitted_to"] == "emailed" and tracker.submitted("j1")
    assert not tracker.submitted("j2")
    tracker.close()


# ---------------------------------------------------------------- PDFs


def test_cv_pdf_carries_the_approved_text() -> None:
    pdf = markdown_pdf(CV, title="CV", author="Ana")
    text = text_of(pdf)
    assert pdf.startswith(b"%PDF-")
    for phrase in ("Ana Müller", "SUMMARY", "Senior Engineer, Northwind", "40%", "careful caching"):
        assert phrase in text
    assert '"end to end" - calm' in text  # typographic punctuation mapped for the core font
    assert PdfReader(io.BytesIO(pdf)).metadata.title == "CV"  # type: ignore[union-attr]


@pytest.mark.parametrize("font", [None, DEJAVU])
def test_pdf_shows_markup_characters_as_written(font: Path | None) -> None:
    if font and not font.exists():
        pytest.skip("DejaVu Sans not installed")
    line = r"**queuewatch**: reads __init__ files, CI--CD, ~~x~~, C:\dir and [docs](https://x.y)"
    text = text_of(markdown_pdf(f"# Ana\n- {line}\n{line} **", title="t", author="a", font=font))
    expected = line.replace("**", "")
    assert text.count(expected) == 2 and f"{expected} **" in text


def test_characters_the_core_font_lacks_do_not_fail() -> None:
    text = text_of(markdown_pdf("# 王小明\nZoë", title="t", author="a"))
    assert "Zoë" in text and "?" in text


@pytest.mark.skipif(not DEJAVU.exists(), reason="DejaVu Sans not installed")
def test_unicode_font(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JOBS_PDF_FONT", str(DEJAVU))
    text = text_of(markdown_pdf(CV, title="CV", author="Ana"))
    assert "Ana Müller" in text and "“end to end” — calm" in text
    assert "I build payment systems." in text_of(
        letter_pdf("I build payment systems.", title="L", author="A")
    )


def test_missing_font_is_a_clear_error() -> None:
    with pytest.raises(FileNotFoundError, match="font"):
        markdown_pdf("x", title="t", author="a", font="/nope/font.ttf")


def test_packet_has_pdfs(tmp_path: Path) -> None:
    folder = Path(PacketExporter(tmp_path, "Ana").submit(application()))
    assert {p.name for p in folder.iterdir()} == {
        "cv.md",
        "cover-letter.md",
        "cv.pdf",
        "cover-letter.pdf",
        "job.json",
    }
    assert "I build payment systems." in text_of((folder / "cover-letter.pdf").read_bytes())


# ---------------------------------------------------------------- SMTP


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


class Recorder:
    def __init__(self) -> None:
        self.envelopes: list[Envelope] = []

    async def handle_RCPT(
        self, server: Any, session: Session, envelope: Envelope, address: str, options: Any
    ) -> str:
        if address.startswith("bad@"):
            return "550 5.1.1 no such user"
        envelope.rcpt_tos.append(address)
        return "250 OK"

    async def handle_DATA(self, server: Any, session: Session, envelope: Envelope) -> str:
        self.envelopes.append(envelope)
        return "250 Message accepted"


def accept(server: Any, session: Session, envelope: Envelope, mechanism: str, data: Any) -> Any:
    ok = data.login in (b"ana", "ana") and data.password in (b"pw", "pw")
    return AuthResult(success=ok, handled=False)


@pytest.fixture
def smtp_server() -> Iterator[tuple[int, Recorder]]:
    recorder = Recorder()
    port = free_port()
    controller = Controller(
        recorder, hostname="127.0.0.1", port=port, authenticator=accept, auth_require_tls=False
    )
    controller.start()
    yield port, recorder
    controller.stop()


def test_email_submission_attaches_pdfs(
    profile: Profile, smtp_server: tuple[int, Recorder]
) -> None:
    port, recorder = smtp_server
    submitter = EmailSubmitter(profile, SMTPClient("127.0.0.1", port, "ana", "pw", security="none"))
    where = submitter.submit(application())
    assert where.startswith("emailed jobs@acme.test (<")
    raw = recorder.envelopes[0].original_content
    sent = message_from_bytes(raw, policy=policy.default)  # type: ignore[arg-type]
    assert isinstance(sent, EmailMessage)
    attachments = {a.get_filename(): a.get_content() for a in sent.iter_attachments()}
    assert set(attachments) == {"cv.pdf", "cover-letter.pdf"}
    assert "Senior Engineer, Northwind" in text_of(attachments["cv.pdf"])
    assert "I build payment systems." in sent.get_body(("plain",)).get_content()  # type: ignore[union-attr]
    with pytest.raises(smtplib.SMTPRecipientsRefused):
        submitter.submit(application(apply_email="jobs@acme.test, bad@acme.test"))
    with pytest.raises(smtplib.SMTPAuthenticationError):
        EmailSubmitter(
            profile, SMTPClient("127.0.0.1", port, "ana", "wrong", security="none")
        ).submit(application())


def test_email_over_starttls_and_tls(profile: Profile) -> None:
    ca = trustme.CA()
    server = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    ca.issue_cert("localhost").configure_cert(server)
    client = ssl.create_default_context()
    ca.configure_trust(client)
    for kind in ("starttls", "ssl"):
        recorder, port = Recorder(), free_port()
        options: dict[str, Any] = (
            {"tls_context": server, "require_starttls": True}
            if kind == "starttls"
            else {"ssl_context": server}
        )
        controller = Controller(recorder, hostname="127.0.0.1", port=port, **options)
        controller.start()
        try:
            EmailSubmitter(
                profile,
                SMTPClient("localhost", port, security=kind, context=client),  # type: ignore[arg-type]
            ).submit(application())
            assert len(recorder.envelopes) == 1
        finally:
            controller.stop()
    with pytest.raises(ValueError, match="security"):
        SMTPClient("h", security="tls")  # type: ignore[arg-type]


def test_submit_records_where_it_went(tmp_path: Path) -> None:
    tracker, approvals = Tracker(), ApprovalStore()
    app = application()
    job = Job(id=app.job_id, company="Acme", title=app.title, url=app.url, description="d")
    request = approvals.request("job_application", "Acme", app)
    tracker.save(job, 80, "awaiting_approval", request.id, [])
    approvals.decide(request.id, approved=True, by="sam")
    report = submit_approved(approvals, tracker, PacketExporter(tmp_path, "Ana"))
    assert list(report.submitted) == [request.id]
    assert tracker.all()[0]["submitted_to"] == report.submitted[request.id]
    assert set(documents(app, "Ana")) == {"cv.pdf", "cover-letter.pdf"}
    tracker.close()
    approvals.close()


# ---------------------------------------------------------------- job boards


@respx.mock
async def test_lever_pages_until_a_short_page() -> None:
    def posting(i: int) -> dict[str, Any]:
        return {
            "id": str(i),
            "text": f"Role {i}",
            "hostedUrl": f"https://jobs.lever.co/o/{i}",
            "descriptionPlain": "Do things",
            "categories": {"location": "Remote"},
        }

    route = respx.get("https://api.lever.co/v0/postings/orbit").mock(
        side_effect=[
            httpx.Response(200, json=[posting(1), posting(2)]),
            httpx.Response(429, headers={"Retry-After": "0"}),
            httpx.Response(200, json=[posting(3)]),
        ]
    )
    jobs = await LeverBoard("orbit", page_size=2).jobs()
    assert [j.id for j in jobs] == ["lever-orbit-1", "lever-orbit-2", "lever-orbit-3"]
    skips = [c.request.url.params["skip"] for c in route.calls]
    assert skips == ["0", "2", "2"]


@respx.mock
async def test_lever_keeps_the_requirement_lists_and_stops_runaway_paging() -> None:
    posting = {
        "id": "1",
        "text": "ML Engineer",
        "hostedUrl": "https://jobs.lever.co/o/1",
        "descriptionPlain": "Join the team.",
        "lists": [{"text": "Requirements", "content": "<li>PyTorch</li><li>5 years</li>"}],
    }
    respx.get("https://api.lever.co/v0/postings/orbit").mock(
        return_value=httpx.Response(200, json=[posting])
    )
    (job,) = await LeverBoard("orbit").jobs()
    assert "Join the team." in job.description and "PyTorch" in job.description
    respx.get("https://api.lever.co/v0/postings/stuck").mock(
        return_value=httpx.Response(200, json=[posting, posting])
    )
    board = LeverBoard("stuck", page_size=2, max_pages=3)
    with pytest.raises(IntegrationError, match="more than 3 pages"):
        await board.jobs()
    await board.aclose()


@respx.mock
async def test_board_names_cannot_leave_their_path() -> None:
    route = respx.get("https://boards-api.greenhouse.io/v1/boards/a%2F..%2Fadmin/jobs").mock(
        return_value=httpx.Response(200, json={"jobs": []})
    )
    board = GreenhouseBoard("a/../admin")
    assert await board.jobs() == [] and route.called
    await board.aclose()


@respx.mock
async def test_ashby_board_skips_unlisted_roles() -> None:
    respx.get("https://api.ashbyhq.com/posting-api/job-board/acme").mock(
        return_value=httpx.Response(
            200,
            json={
                "jobs": [
                    {
                        "id": "a1",
                        "title": "Data Engineer",
                        "location": "Lahore",
                        "jobUrl": "https://jobs.ashbyhq.com/acme/a1",
                        "descriptionHtml": "<p>Build &amp; run pipelines</p>",
                        "isListed": True,
                    },
                    {"id": "a2", "title": "Hidden", "isListed": False},
                ]
            },
        )
    )
    (job,) = await AshbyBoard("acme").jobs()
    assert (job.id, job.location, job.description) == (
        "ashby-acme-a1",
        "Lahore",
        "Build & run pipelines",
    )


@respx.mock
async def test_board_errors_fail_fast() -> None:
    respx.get("https://boards-api.greenhouse.io/v1/boards/nope/jobs").mock(
        return_value=httpx.Response(404, json={"status": 404, "error": "Job not found"})
    )
    with pytest.raises(IntegrationError, match="404"):
        await GreenhouseBoard("nope").jobs()


LIVE = {
    "greenhouse": os.environ.get("LIVE_GREENHOUSE_BOARD"),
    "lever": os.environ.get("LIVE_LEVER_COMPANY"),
    "ashby": os.environ.get("LIVE_ASHBY_BOARD"),
}


@pytest.mark.parametrize("board", sorted(LIVE))
async def test_live_board(board: str) -> None:
    """Reads a real board when its LIVE_* variable names one (the scheduled live workflow)."""
    name = LIVE[board]
    if not name:
        pytest.skip(f"no live {board} board configured")
    source = {"greenhouse": GreenhouseBoard, "lever": LeverBoard, "ashby": AshbyBoard}[board]
    jobs = await source(name).jobs()  # type: ignore[abstract]
    assert jobs, f"{board} board {name} returned no open roles"
    assert all(j.title and j.url.startswith("https://") for j in jobs)


# ---------------------------------------------------------------- review screen and API


@pytest.fixture
def stores() -> Iterator[tuple[Tracker, ApprovalStore]]:
    tracker, approvals = Tracker(), ApprovalStore()
    yield tracker, approvals
    tracker.close()
    approvals.close()


def basic() -> dict[str, str]:
    return {"Authorization": "Basic " + base64.b64encode(f"sam:{TOKEN}".encode()).decode()}


def test_review_screen(stores: tuple[Tracker, ApprovalStore]) -> None:
    tracker, approvals = stores
    request = approvals.request("job_application", "Backend Engineer at Acme", application())
    app = api.create_app(
        tracker, approvals, Reviewers({"sam": TOKEN}), API, MemoryRateLimiter(100, 60)
    )
    http = TestClient(app)
    page = http.get(f"/approvals/{request.id}", headers=basic())
    assert "Backend Engineer at Acme" in page.text and "jobs@acme.test" in page.text
    assert "careful caching" in page.text and "I build payment systems." in page.text
    csrf = re.search(r"name='csrf' value='([0-9a-f]+)'", page.text)
    assert csrf is not None
    done = http.post(
        f"/approvals/{request.id}/decision",
        headers=basic(),
        data={"decision": "reject", "csrf": csrf.group(1), "note": "wrong role"},
        follow_redirects=False,
    )
    assert done.status_code == 303
    assert approvals.get(request.id).status is ApprovalStatus.REJECTED
    assert http.get("/applications").status_code == 401
    assert http.get("/applications", headers={"Authorization": f"Bearer {API}"}).json() == []
    assert http.get("/readyz").json()["ready"] is True


def test_app_from_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("JOBS_DB", str(tmp_path / "jobs.db"))
    monkeypatch.delenv("APPROVERS", raising=False)
    with pytest.raises(RuntimeError, match="APPROVERS"):
        api.app_from_env()
    monkeypatch.setenv("APPROVERS", f"sam:{TOKEN}")
    monkeypatch.delenv("JOBS_API_TOKEN", raising=False)
    with pytest.raises(RuntimeError, match="JOBS_API_TOKEN"):
        api.app_from_env()
    monkeypatch.setenv("JOBS_INSECURE_NO_AUTH", "1")
    with TestClient(api.app_from_env()) as http:
        assert http.get("/applications").json() == []


def test_settings(profile: Profile, tmp_path: Path) -> None:
    (tmp_path / "pw").write_text("secret\n")
    env = {
        "SMTP_HOST": "smtp.test",
        "SMTP_SECURITY": "ssl",
        "SMTP_PASSWORD_FILE": str(tmp_path / "pw"),
    }
    submitter = settings.email_submitter(profile, env)
    smtp = submitter.smtp
    assert (smtp.port, smtp.password, smtp.username) == (465, "secret", None)
    with pytest.raises(SystemExit):
        settings.email_submitter(profile, {})
    assert settings.database({"DATABASE_URL": "postgresql://x/y"}) == "postgresql://x/y"
    assert settings.database({"JOBS_DB": str(tmp_path / "d" / "j.db")}).endswith("j.db")
    settings.engine({"JOBS_DB": str(tmp_path / "e.db")}).dispose()


def test_cli_serve_and_ashby(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    import uvicorn

    seen: dict[str, Any] = {}
    monkeypatch.setattr(uvicorn, "run", lambda app, **kw: seen.update(app=app, **kw))
    assert cli.main(["serve", "--workers", "2"]) == 0
    assert seen["app"] == "job_apply.api:app_from_env" and seen["workers"] == 2

    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("JOBS_DB", str(tmp_path / "jobs.db"))
    monkeypatch.setattr(cli, "VAR", tmp_path)

    async def no_jobs(self: AshbyBoard) -> list[Job]:
        seen["board"] = self.board
        return []

    monkeypatch.setattr(AshbyBoard, "jobs", no_jobs)
    from teamcore import LLMSettings, ScriptedLLM

    monkeypatch.setattr(LLMSettings, "build", lambda self: ScriptedLLM({}))
    assert cli.main(["run", str(PROFILE), "--ashby", "acme"]) == 0
    assert seen["board"] == "acme"
    monkeypatch.setenv("SMTP_HOST", "")
    with pytest.raises(SystemExit):
        cli.main(["submit", str(PROFILE), "--email"])
    assert json.loads(json.dumps(seen["workers"])) == 2
