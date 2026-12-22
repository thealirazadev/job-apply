# Decisions

## The core is vendored, and checked for drift

Each agent system lives in its own repository so it can be read, run and deployed alone. They
share `teamcore`. It is copied into `src/teamcore` (tests in `tests/core`) rather than installed
from another repository, so CI and Docker builds never depend on a second repo being reachable or
public. A published package was weighed and set aside for now: it would add a release step and a
second repository to every change, for code that changes together with the teams that use it.

Copies are kept identical by a check, not by hope. `tests/core/core.sha256` records a checksum of
every core file and `tests/core/test_vendored.py` fails CI if a copy differs. Change the core in
one repository, run `python scripts/sync_core.py --record`, then `python scripts/sync_core.py
../<other repo>` for each of the others.

## Models propose, code decides

No agent performs a side effect. Agents return pydantic objects; code validates them against
what was really retrieved, fetched or computed, and only code sends, submits, writes or deploys.
Prompts still ask for good behaviour, but no guarantee depends on a prompt being obeyed.

## Approvals bind to a hash and are single use

A boolean "approved" flag invites two bugs: acting on a payload that was edited after approval,
and acting twice when two workers pick up the same job. `ApprovalStore` stores a SHA-256 of the
canonical JSON payload. `consume()` is one conditional `UPDATE ... WHERE status = 'approved' AND
payload_hash = ? AND consumed_at IS NULL`, so it succeeds once, for the exact payload approved.
Side effects consume before they act: a crash can lose an action, which needs a fresh approval,
but can never repeat one.

## Structured output, validated anyway

The client asks for JSON-schema output when the server supports it, but every reply is validated
with pydantic regardless. A reply that fails validation goes back once with the error. One repair
fixes most formatting slips; more would let a confused model burn the budget.

## Retries live in the client, revisions live in the pipeline

Transport problems (429, 5xx, timeouts) are retried with backoff and jitter in the client.
Content problems (an ungrounded answer, a failing test, a critic's objection) are handled by the
pipeline with an explicit cap, because only the pipeline knows what a second attempt should change.

## Every line cites a fact

CV lines and cover-letter paragraphs cite profile fact ids. The checker rejects unknown ids,
numbers that are not in the cited facts, skills not in the profile, and tools or fields the job
ad names that appear nowhere in the profile. It is crude on purpose: it catches the usual shape
of invented experience without a second model call.

## No form-filling bots

Submitting through applicant-tracking web forms by automation breaks most of their terms and
fails often. The team prepares and records a packet for the person to upload, or emails it where
the posting asks for email. It submits once per job, enforced by the tracker.

## Postgres for anything shared

The tracker, the approval queue and the rate limits use SQLAlchemy Core: a SQLite file for one
person on one machine, Postgres when the review screen and the scheduled `submit` run as separate
processes. "Submit once" holds either way, because marking a job submitted is one conditional
`UPDATE` that only one worker can win.

## PDFs from the approved text

Recruiters and careers pages expect PDFs, but a PDF is also a place where content could drift
from what was reviewed. The PDFs are rendered at submit time from exactly the Markdown that was
approved (and bound to the approval hash), using a deliberately small Markdown subset, so there
is no second source of text to check.

## Fonts degrade, they don't fail

With a TrueType font configured the PDFs show any name or punctuation. Without one, the built-in
font is used, typographic punctuation is mapped to plain characters and anything else becomes
`?`. A slightly plainer PDF is better than a submission that crashes on someone's name.

## Live boards on a schedule, not in CI

The board parsers are tested against recorded responses on every push, so CI never depends on a
third party being up. A separate weekly workflow reads real boards, so a change in one of their
APIs is caught within a week rather than at the moment someone runs a search.

## Retries only when repeating is harmless

Every outbound call (model, Shopify, HubSpot, job boards, search, GitHub) goes through one retry
policy in `teamcore.http`. Reads and other idempotent calls retry 429s, 5xx, timeouts and dropped
connections with backoff, jitter and `Retry-After`. A `POST` that creates something is retried
only when it provably never took effect (the connection failed, or the server answered 429): after
a timeout or a 5xx it may already exist, and a second copy (a duplicate CRM record, note or pull
request) is worse than a reported error. Calls that are safe to repeat say so with
`idempotent=True`.

## Sign-ins are throttled per client address

Rate limits and failed sign-ins are counted per client address, never per credential: keyed by
the token, every wrong guess would start a fresh bucket. After 10 failed sign-ins in 5 minutes an
address gets 429, even with a correct token, counted in the database so it holds across replicas.
Behind a reverse proxy, start uvicorn with `--forwarded-allow-ips` (or `FORWARDED_ALLOW_IPS`) set
to the proxy's address so the real client address is used.

## Nothing blocks the event loop

SQLAlchemy and the stores are synchronous. Routes that touch them are plain functions, which
FastAPI runs in its thread pool; async code that needs the database (pipelines, the rate-limit
check) calls it through a worker thread. One slow query never stalls every other request.

## Lists are paged, startup is race-free, clients are closed

Every list endpoint takes `limit` (at most 500) and `offset`. Schemas are migrated under a lock
(next section), so several workers starting at once can't race to create the same table. HTTP
clients, pools and engines are closed when the service shuts down.

## Board data is read completely and safely

Lever keeps a posting's requirement lists apart from its description, so both are read. Paging
stops after `max_pages` so a board that ignores the offset can't loop forever, and board names
are escaped into the URL so a name can only ever address that board. Jobs are prepared a few at
a time, never more than the approvals still wanted. One failed submission is reported and the
others still go.

## Schemas change through migrations

Tables used to be created with `create_all`, which adds missing tables but never changes one that
exists: a new column would silently be missing on every existing deployment. The core's tables
(approvals, rate limit windows) and this team's (the application tracker) each have their own
Alembic history, in `src/teamcore/migrations` and `src/job_apply/migrations`, with their own version
table. The core's history is part of the vendored core, identical in every repository, so a core
schema change ships with the core and never collides with a team's revision numbers.

Stores migrate on first use (`DB_AUTO_MIGRATE`, on by default): on Postgres in one transaction under
an advisory lock, so replicas starting together take turns and the rest find nothing to do; on
SQLite through a lock file next to the database. Where the application's database role should not
change the schema, set `DB_AUTO_MIGRATE=false`, run `job-apply db upgrade` as a release step, and
stores refuse to start against an older schema instead of failing on a missing column later.
`job-apply db check` exits non-zero when a migration is pending.

The first revision of each history creates only missing tables, so databases made by `create_all`
before this change are taken over with no manual step. Tests build each schema from its migrations
on SQLite and Postgres and fail if the result differs from the table definitions in code, so a model
change without its migration can't merge.
