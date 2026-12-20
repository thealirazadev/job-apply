"""Review screen and a small read API.

* ``/approvals`` is the review screen: reviewers sign in with HTTP Basic (``APPROVERS`` holds
  ``name:token`` pairs) and read each package exactly as it will be submitted (the job, the CV
  and the cover letter) before approving or rejecting it. ``/api/approvals`` offers the same
  decisions as JSON with a bearer token.
* ``GET /applications`` lists the application history; it needs
  ``Authorization: Bearer <JOBS_API_TOKEN>``.
* ``GET /healthz`` and ``GET /readyz`` need no token.

Approving here submits nothing. ``job-apply submit`` does, once per job, through the same
hash-bound, single-use approval check.

(No ``from __future__ import annotations``: FastAPI resolves the route dependencies at runtime.)
"""

import os
from collections.abc import Iterable, Mapping
from typing import Annotated, Any

from fastapi import Depends, FastAPI

from teamcore import ApprovalStore, RateLimiter, SQLRateLimiter, configure, ping, secret
from teamcore.web import (
    Reviewers,
    approvals_router,
    bearer_auth,
    client_key,
    harden,
    health_router,
    rate_limit,
    single_token,
)

from .settings import engine
from .tracker import Tracker


def render_application(payload: Mapping[str, Any]) -> Iterable[tuple[str, str]]:
    yield "Job", f"{payload.get('title', '')} at {payload.get('company', '')}"
    yield "Apply at", str(payload.get("url", ""))
    if payload.get("apply_email"):
        yield "Emailed to", str(payload["apply_email"])
    yield "CV", str(payload.get("cv_markdown", ""))
    yield "Cover letter", str(payload.get("cover_letter", ""))


async def _local() -> str:
    return "local"


def create_app(
    tracker: Tracker,
    approvals: ApprovalStore,
    reviewers: Reviewers,
    api_token: str | None,
    limiter: RateLimiter,
) -> FastAPI:
    app = FastAPI(title="job-apply", version="0.2.0")
    harden(app)
    app.include_router(health_router({"database": lambda: ping(tracker.engine)}))
    guard = [Depends(rate_limit(limiter, client_key))]
    app.include_router(
        approvals_router(
            approvals,
            reviewers,
            kinds=["job_application"],
            renderers={"job_application": render_application},
            title="Application approvals",
        ),
        dependencies=guard,
    )
    caller = bearer_auth(single_token(api_token)) if api_token else _local

    @app.get("/applications", dependencies=guard)
    async def history(_: Annotated[str, Depends(caller)]) -> list[dict[str, Any]]:
        return tracker.all()

    return app


def app_from_env() -> FastAPI:
    """Uvicorn factory: each worker builds its own engine and telemetry."""
    configure("job-apply")
    reviewers = Reviewers.from_env()
    if not reviewers:
        raise RuntimeError("APPROVERS is not set (name:token pairs, tokens of 16+ characters)")
    token = secret("JOBS_API_TOKEN")
    if not token and os.environ.get("JOBS_INSECURE_NO_AUTH") != "1":
        raise RuntimeError("JOBS_API_TOKEN is not set")
    shared = engine()
    limit = int(os.environ.get("JOBS_RATE_LIMIT", "120"))
    return create_app(
        Tracker(shared),
        ApprovalStore(shared),
        reviewers,
        token,
        SQLRateLimiter(shared, limit=limit),
    )
