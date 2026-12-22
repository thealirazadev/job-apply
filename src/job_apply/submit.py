"""Submission: plain code, once per job, and only with an approval for that exact package.

The default submitter writes an application packet (CV, cover letter, the job link) for you to
upload on the company's own careers page. Filling applicant-tracking forms with a bot breaks
most of their terms, so it is deliberately not offered. Roles that take applications by email
can use ``EmailSubmitter``.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid
from pathlib import Path
from typing import Protocol

from teamcore import ApprovalStatus, ApprovalStore, NotApproved, SMTPClient, Tracer, metrics_

from .pdf import letter_pdf, markdown_pdf
from .pipeline import Application
from .profile import Profile, slug
from .tracker import Tracker


class Submitter(Protocol):
    def submit(self, application: Application) -> str: ...


def documents(application: Application, author: str) -> dict[str, bytes]:
    """The approved CV and cover letter as PDF files, rendered from the approved text."""
    role = f"{application.title} at {application.company}"
    return {
        "cv.pdf": markdown_pdf(application.cv_markdown, title=f"CV: {role}", author=author),
        "cover-letter.pdf": letter_pdf(
            application.cover_letter, title=f"Cover letter: {role}", author=author
        ),
    }


class PacketExporter:
    """Writes the approved packet (PDF and Markdown versions, and the job link) to a folder."""

    def __init__(self, path: str | Path, author: str = "") -> None:
        self.path = Path(path)
        self.author = author

    def submit(self, application: Application) -> str:
        folder = self.path / slug(f"{application.company}-{application.job_id}")
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "cv.md").write_text(application.cv_markdown, encoding="utf-8")
        (folder / "cover-letter.md").write_text(application.cover_letter, encoding="utf-8")
        for name, data in documents(application, self.author).items():
            (folder / name).write_bytes(data)
        (folder / "job.json").write_text(
            json.dumps(
                {
                    "title": application.title,
                    "company": application.company,
                    "apply_at": application.url,
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        return str(folder)


class EmailSubmitter:
    """Emails the application to roles that list an address: the letter as the body, the CV and
    letter as PDF attachments, through the shared SMTP client (``teamcore.mail``). Roles with no
    address go to ``fallback`` when one is given."""

    def __init__(
        self, profile: Profile, smtp: SMTPClient, fallback: Submitter | None = None
    ) -> None:
        self.profile = profile
        self.smtp = smtp
        self.fallback = fallback

    def _headers(self, application: Application) -> EmailMessage:
        if not application.apply_email:
            raise ValueError(f"{application.job_id} has no application email")
        message = EmailMessage()
        message["From"] = formataddr((self.profile.name, self.profile.email))
        message["To"] = application.apply_email
        message["Subject"] = f"Application: {application.title}"
        message["Date"] = formatdate(localtime=False, usegmt=True)
        message["Message-ID"] = make_msgid(domain=self.profile.email.rpartition("@")[2] or None)
        return message

    def check(self, application: Application) -> None:
        """Raise ValueError when this application can't be emailed (no address and no fallback,
        or a title or address that can't go in a header), before its approval is used."""
        if application.apply_email or self.fallback is None:
            self._headers(application)

    def message(self, application: Application) -> EmailMessage:
        message = self._headers(application)
        message.set_content(application.cover_letter)
        for name, data in documents(application, self.profile.name).items():
            message.add_attachment(data, maintype="application", subtype="pdf", filename=name)
        return message

    def submit(self, application: Application) -> str:
        if not application.apply_email and self.fallback is not None:
            return self.fallback.submit(application)
        message = self.message(application)
        self.smtp.send(message)
        return f"emailed {application.apply_email} ({message['Message-ID']})"


@dataclass
class SubmitReport:
    submitted: dict[str, str] = field(default_factory=dict)
    held: dict[str, str] = field(default_factory=dict)
    failed: dict[str, str] = field(default_factory=dict)


def submit_approved(
    approvals: ApprovalStore, tracker: Tracker, submitter: Submitter, tracer: Tracer | None = None
) -> SubmitReport:
    tracer = tracer or Tracer(service="job-apply")
    report = SubmitReport()
    waiting = approvals.list_requests("job_application", ApprovalStatus.APPROVED, unused=True)
    for request in waiting:
        application = Application.model_validate(request.payload)
        if tracker.submitted(application.job_id):
            report.held[request.id] = "already submitted"
            continue
        with tracer.span("submit", job_id=application.job_id, approval_id=request.id):
            # A package the submitter can't send keeps its approval and stays unsubmitted.
            check = getattr(submitter, "check", None)
            try:
                if check is not None:
                    check(application)
            except ValueError as exc:
                report.held[request.id] = f"cannot be submitted: {exc}"
                continue
            try:
                approvals.consume(request.id, application)
            except NotApproved as exc:
                report.held[request.id] = str(exc)
                continue
            if not tracker.mark_submitted(application.job_id):
                report.held[request.id] = "already submitted"
                continue
            # Marked before sending: a crash mid-send can lose one submission (re-approve it)
            # but can never send the same application twice.
            try:
                where = submitter.submit(application)
            except Exception as exc:  # one failure never stops the other submissions
                report.failed[request.id] = (
                    f"{type(exc).__name__}: {exc}. Nothing else was sent for this job; check it "
                    "and submit it by hand."
                )
                tracker.record_destination(application.job_id, f"failed: {exc}")
                metrics_.event("application_failed")
                continue
            tracker.record_destination(application.job_id, where)
            metrics_.event("application_submitted")
            report.submitted[request.id] = where
    return report
