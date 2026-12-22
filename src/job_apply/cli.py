"""The ``job-apply`` command line: run, review, approve, reject, submit, status, serve, eval.

Environment (see .env.example): ``LLM_*`` for the model; ``DATABASE_URL`` (Postgres) or
``JOBS_DB`` (SQLite file, default var/jobs.db); ``SMTP_*`` for ``submit --email``; ``APPROVERS``
and ``JOBS_API_TOKEN`` for ``serve``.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

from teamcore import (
    ApprovalStatus,
    ApprovalStore,
    JSONLExporter,
    LLMSettings,
    Tracer,
    close,
    configure,
    schema,
)

from . import settings
from .jobs import AshbyBoard, GreenhouseBoard, JobSource, JSONJobs, LeverBoard
from .pdf import pdf_font
from .pipeline import Application, JobTeam, Prepared
from .profile import Profile
from .schema import HISTORIES
from .submit import PacketExporter, Submitter, submit_approved
from .tracker import Tracker

VAR = Path(os.environ.get("JOBS_VAR_DIR", "var"))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="job-apply")
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="score jobs and prepare applications (submits nothing)")
    run.add_argument("profile", type=Path)
    source = run.add_mutually_exclusive_group(required=True)
    source.add_argument("--jobs", type=Path, help="JSON file of postings")
    source.add_argument("--greenhouse", help="Greenhouse board token")
    source.add_argument("--lever", help="Lever company name")
    source.add_argument("--ashby", help="Ashby job board name")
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
    submit.add_argument(
        "--email",
        action="store_true",
        help="email roles that list an address; the rest get a packet",
    )
    sub.add_parser("status", help="application history")
    serve = sub.add_parser("serve", help="review screen and read API")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8000)
    serve.add_argument("--workers", type=int, default=1)
    sub.add_parser("eval", help="run the offline eval set")
    schema.add_cli(sub)
    args = parser.parse_args(argv)

    if args.command == "eval":
        from .evaluation import THRESHOLDS, evaluate

        report = asyncio.run(evaluate())
        print(report.render())
        failures = report.failures(THRESHOLDS)
        for failure in failures:
            print(f"FAIL {failure}", file=sys.stderr)
        return 1 if failures else 0

    if args.command == "serve":
        import uvicorn

        uvicorn.run(
            "job_apply.api:app_from_env",
            factory=True,
            host=args.host,
            port=args.port,
            workers=args.workers,
            proxy_headers=True,
        )
        return 0

    if args.command == "db":
        engine = settings.engine()
        try:
            return schema.run_cli(args, engine, HISTORIES)
        finally:
            engine.dispose()

    configure("job-apply")
    engine = settings.engine()
    tracker, approvals = Tracker(engine), ApprovalStore(engine)
    VAR.mkdir(parents=True, exist_ok=True)
    tracer = Tracer(JSONLExporter(VAR / "traces.jsonl"), service="job-apply")
    try:
        if args.command == "run":
            llm = LLMSettings.from_env().build()
            team = JobTeam(
                llm,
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
            elif args.ashby:
                src = AshbyBoard(args.ashby)
            else:
                src = LeverBoard(args.lever)

            async def prepare() -> list[Prepared]:
                try:
                    return await team.run(await src.jobs(), args.limit)
                finally:
                    await close(src, llm)  # one event loop, every client closed

            for result in asyncio.run(prepare()):
                job = result.job
                print(f"{result.fit:>3}  {result.status:<18} {job.title} at {job.company}")
                for problem in result.problems:
                    print(f"       - {problem}")
            print("Run `job-apply review` to read the packages waiting for you.")
        elif args.command == "review":
            for r in approvals.list_requests("job_application", ApprovalStatus.PENDING):
                app = Application.model_validate(r.payload)
                print(f"== {r.id}  {r.subject}\n{app.url}")
                if app.apply_email:
                    print(f"Emailed to {app.apply_email}")
                print()
                print(f"{app.cv_markdown}\n---\n{app.cover_letter}")
        elif args.command in ("approve", "reject"):
            approvals.decide(
                args.request_id, approved=args.command == "approve", by=args.by, note=args.note
            )
            print(f"{args.command}d {args.request_id}")
        elif args.command == "submit":
            profile = Profile.load(args.profile)
            try:
                pdf_font()  # a wrong JOBS_PDF_FONT stops here, before any approval is used
            except FileNotFoundError as exc:
                raise SystemExit(str(exc)) from exc
            submitter: Submitter = PacketExporter(VAR / "applications", profile.name)
            if args.email:
                submitter = settings.email_submitter(profile, fallback=submitter)
            outcome = submit_approved(approvals, tracker, submitter, tracer)
            for request_id, where in outcome.submitted.items():
                print(f"submitted {request_id}: {where}")
            for request_id, reason in outcome.held.items():
                print(f"held {request_id}: {reason}")
            for request_id, reason in outcome.failed.items():
                print(f"failed {request_id}: {reason}", file=sys.stderr)
            if outcome.failed:
                return 1
        elif args.command == "status":
            print(json.dumps(tracker.all(), indent=2))
        return 0
    finally:
        tracker.close()
        approvals.close()
        engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
