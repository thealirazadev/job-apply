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
from pathlib import Path
from typing import Protocol

from teamcore import ApprovalStatus, ApprovalStore, NotApproved, Tracer

from .pipeline import Application
from .profile import Profile, slug
from .tracker import Tracker


class Submitter(Protocol):
    def submit(self, application: Application) -> str: ...


class PacketExporter:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

    def submit(self, application: Application) -> str:
        folder = self.path / slug(f"{application.company}-{application.job_id}")
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "cv.md").write_text(application.cv_markdown, encoding="utf-8")
        (folder / "cover-letter.md").write_text(application.cover_letter, encoding="utf-8")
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
    def __init__(
        self, profile: Profile, host: str, port: int, username: str, password: str
    ) -> None:
        self.profile = profile
        self.host, self.port, self.username, self.password = host, port, username, password

    def message(self, application: Application) -> EmailMessage:
        if not application.apply_email:
            raise ValueError(f"{application.job_id} has no application email")
        message = EmailMessage()
        message["From"] = f"{self.profile.name} <{self.profile.email}>"
        message["To"] = application.apply_email
        message["Subject"] = f"Application: {application.title}"
        message.set_content(application.cover_letter)
        message.add_attachment(
            application.cv_markdown.encode(), maintype="text", subtype="markdown", filename="cv.md"
        )
        return message

    def submit(self, application: Application) -> str:  # pragma: no cover - needs a live server
        message = self.message(application)
        with smtplib.SMTP(self.host, self.port, timeout=30) as smtp:
            smtp.starttls(context=ssl.create_default_context())
            smtp.login(self.username, self.password)
            smtp.send_message(message)
        return f"emailed {application.apply_email}"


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
            report.submitted[request.id] = submitter.submit(application)
    return report
