"""Submission: plain code, once per job, and only with an approval for that exact package.

The default submitter writes an application packet (CV, cover letter, the job link) for you to
upload on the company's own careers page. Filling applicant-tracking forms with a bot breaks
most of their terms, so it is deliberately not offered. Roles that take applications by email
can use ``EmailSubmitter``.
"""

from __future__ import annotations

import json
import smtplib
import ssl
from dataclasses import dataclass, field
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid
from pathlib import Path
from typing import Literal, Protocol

from teamcore import ApprovalStatus, ApprovalStore, NotApproved, Tracer, metrics_

from .pdf import letter_pdf, markdown_pdf
from .pipeline import Application
from .profile import Profile, slug
from .tracker import Tracker

Security = Literal["starttls", "ssl", "none"]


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
    letter as PDF attachments. ``starttls`` (587) and ``ssl`` (465) verify the certificate."""

    def __init__(
        self,
        profile: Profile,
        host: str,
        port: int = 587,
        username: str | None = None,
        password: str | None = None,
        *,
        security: Security = "starttls",
        timeout: float = 30,
        context: ssl.SSLContext | None = None,
    ) -> None:
        if security not in ("starttls", "ssl", "none"):
            raise ValueError(f"unknown SMTP security {security!r}")
        self.profile = profile
        self.host, self.port, self.username, self.password = host, port, username, password
        self.security, self.timeout = security, timeout
        self.context = context or ssl.create_default_context()

    def message(self, application: Application) -> EmailMessage:
        if not application.apply_email:
            raise ValueError(f"{application.job_id} has no application email")
        message = EmailMessage()
        message["From"] = formataddr((self.profile.name, self.profile.email))
        message["To"] = application.apply_email
        message["Subject"] = f"Application: {application.title}"
        message["Date"] = formatdate(localtime=False, usegmt=True)
        message["Message-ID"] = make_msgid(domain=self.profile.email.rpartition("@")[2] or None)
        message.set_content(application.cover_letter)
        for name, data in documents(application, self.profile.name).items():
            message.add_attachment(data, maintype="application", subtype="pdf", filename=name)
        return message

    def _connect(self) -> smtplib.SMTP:
        if self.security == "ssl":
            return smtplib.SMTP_SSL(
                self.host, self.port, timeout=self.timeout, context=self.context
            )
        smtp = smtplib.SMTP(self.host, self.port, timeout=self.timeout)
        if self.security == "starttls":
            smtp.starttls(context=self.context)
        return smtp

    def submit(self, application: Application) -> str:
        message = self.message(application)
        with self._connect() as smtp:
            if self.username:
                smtp.login(self.username, self.password or "")
            refused = smtp.send_message(message)
        if refused:
            raise smtplib.SMTPRecipientsRefused(refused)
        return f"emailed {application.apply_email} ({message['Message-ID']})"


@dataclass
class SubmitReport:
    submitted: dict[str, str] = field(default_factory=dict)
    held: dict[str, str] = field(default_factory=dict)


def submit_approved(
    approvals: ApprovalStore, tracker: Tracker, submitter: Submitter, tracer: Tracer | None = None
) -> SubmitReport:
    tracer = tracer or Tracer(service="job-apply")
    report = SubmitReport()
    for request in approvals.list_requests("job_application", ApprovalStatus.APPROVED):
        if request.consumed_at is not None:
            continue
        application = Application.model_validate(request.payload)
        if tracker.submitted(application.job_id):
            report.held[request.id] = "already submitted"
            continue
        with tracer.span("submit", job_id=application.job_id, approval_id=request.id):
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
            where = submitter.submit(application)
            tracker.record_destination(application.job_id, where)
            metrics_.event("application_submitted")
            report.submitted[request.id] = where
    return report
