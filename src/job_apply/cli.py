"""``job-apply run|review|approve|reject|submit|status|eval``.

Environment: ``LLM_*`` for the model, ``JOBS_DB`` (default var/jobs.db). ``submit --email`` also
needs ``SMTP_HOST``, ``SMTP_PORT``, ``SMTP_USERNAME`` and ``SMTP_PASSWORD``.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

from teamcore import ApprovalStatus, ApprovalStore, JSONLExporter, LLMSettings, Tracer

from .jobs import GreenhouseBoard, JobSource, JSONJobs, LeverBoard
from .pipeline import Application, JobTeam
from .profile import Profile
from .submit import EmailSubmitter, PacketExporter, Submitter, submit_approved
from .tracker import Tracker


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="job-apply")
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="score jobs and prepare applications (submits nothing)")
    run.add_argument("profile", type=Path)
    source = run.add_mutually_exclusive_group(required=True)
    source.add_argument("--jobs", type=Path, help="JSON file of postings")
    source.add_argument("--greenhouse", help="Greenhouse board token")
    source.add_argument("--lever", help="Lever company name")
    run.add_argument("--min-fit", type=int, default=60)
    run.add_argument("--limit", type=int, default=5, help="stop after this many packages")
    sub.add_parser("review", help="show packages waiting for approval")
    for name in ("approve", "reject"):
        p = sub.add_parser(name)
        p.add_argument("request_id")
        p.add_argument("--by", required=True)
        p.add_argument("--note")
    submit = sub.add_parser("submit", help="submit approved packages, once each")
    submit.add_argument("profile", type=Path)
    submit.add_argument("--email", action="store_true", help="email roles that list an address")
    sub.add_parser("status", help="application history")
    sub.add_parser("eval", help="run the offline eval set")
    args = parser.parse_args(argv)

    if args.command == "eval":
        from .evaluation import THRESHOLDS, evaluate

        report = asyncio.run(evaluate())
        print(report.render())
        failures = report.failures(THRESHOLDS)
        for failure in failures:
            print(f"FAIL {failure}", file=sys.stderr)
        return 1 if failures else 0

    db = Path(os.environ.get("JOBS_DB", "var/jobs.db"))
    tracker, approvals = Tracker(db), ApprovalStore(db.with_name("approvals.db"))
    tracer = Tracer(JSONLExporter(db.with_name("traces.jsonl")), service="job-apply")
    try:
        if args.command == "run":
            team = JobTeam(
                LLMSettings.from_env().build(),
                Profile.load(args.profile),
                tracker,
                approvals,
                min_fit=args.min_fit,
                tracer=tracer,
            )
            src: JobSource
            if args.jobs:
                src = JSONJobs(args.jobs)
            elif args.greenhouse:
                src = GreenhouseBoard(args.greenhouse)
            else:
                src = LeverBoard(args.lever)
            jobs = asyncio.run(src.jobs())
            for result in asyncio.run(team.run(jobs, args.limit)):
                job = result.job
                print(f"{result.fit:>3}  {result.status:<18} {job.title} at {job.company}")
                for problem in result.problems:
                    print(f"       - {problem}")
            print("Run `job-apply review` to read the packages waiting for you.")
        elif args.command == "review":
            for r in approvals.list_requests("job_application", ApprovalStatus.PENDING):
                app = Application.model_validate(r.payload)
                print(f"== {r.id}  {r.subject}\n{app.url}\n")
                print(f"{app.cv_markdown}\n---\n{app.cover_letter}")
        elif args.command in ("approve", "reject"):
            approvals.decide(
                args.request_id, approved=args.command == "approve", by=args.by, note=args.note
            )
            print(f"{args.command}d {args.request_id}")
        elif args.command == "submit":
            submitter: Submitter = PacketExporter(db.with_name("applications"))
            if args.email:
                submitter = EmailSubmitter(
                    Profile.load(args.profile),
                    os.environ["SMTP_HOST"],
                    int(os.environ.get("SMTP_PORT", "587")),
                    os.environ["SMTP_USERNAME"],
                    os.environ["SMTP_PASSWORD"],
                )
            outcome = submit_approved(approvals, tracker, submitter, tracer)
            for request_id, where in outcome.submitted.items():
                print(f"submitted {request_id}: {where}")
            for request_id, reason in outcome.held.items():
                print(f"held {request_id}: {reason}")
        elif args.command == "status":
            print(json.dumps(tracker.all(), indent=2))
        return 0
    finally:
        tracker.close()
        approvals.close()


if __name__ == "__main__":
    raise SystemExit(main())
