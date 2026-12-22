# job-apply

A job application team: it scores roles against your real history, tailors a CV and cover
letter without inventing anything, reviews them the way a recruiter would, and submits once,
after you approve.

```mermaid
flowchart LR
    P[Profile TOML<br/>facts with ids] --> SC
    J[Greenhouse / Lever / Ashby / JSON] --> SC[Scout agent<br/>requirements to facts]
    SC --> FIT{Fit score in code}
    FIT -- below bar --> SKIP[skipped_low_fit]
    FIT -- fits --> CV[CV agent] & CL[Cover letter agent]
    CV & CL --> FC{Fact checker}
    FC --> RV[Recruiter reviewer]
    RV -- revise, once --> CV
    FC -- still failing --> NE[needs_edits]
    RV -- ready --> AP[(Approval queue)]
    AP -- you approve<br/>in the review screen --> SUB[Submit once<br/>PDF packet or email]
    SUB --> TR[(Tracker: Postgres)]
```

## Guardrails

- **Every line cites a fact.** The profile gives each bullet, skill, project and degree an id.
  CV lines and cover-letter paragraphs must cite the facts they rest on.
- **The fact checker** rejects citations to facts that don't exist, numbers that aren't in the
  cited facts (`60,000` when the fact says `40,000`), a role's bullet resting on another role's
  facts (one job's work listed under another), skills not in the profile, and tools or
  fields the job ad names that appear nowhere in the profile, which is how invented experience
  usually shows up.
- **Titles, employers and dates come from the profile.** The model never writes them.
- **One revision.** The recruiter reviewer can ask for one rewrite. A package that still fails the
  checker is parked as `needs_edits` with its problems listed for you.
- **Failures are recorded, not retried blindly.** A job the model couldn't be reached for is
  `model_unavailable` and the next run tries it again; one whose output stayed invalid or that
  used up its call budget is `failed` and waits for you, so it doesn't cost calls on every run.
- **Approval, then one submission.** The approval binds to the exact package. Submission is plain
  code that runs once per job; a second approval for the same job is held.
- **No bots on applicant-tracking forms.** The default submitter writes a packet (CV and cover
  letter as PDF and Markdown, plus the link) for you to upload on the company's site. Postings
  that ask for email can use `--email`, which sends the letter with both PDFs attached; the other
  approved packages still get a packet. Job
  listings come from Greenhouse's, Lever's and Ashby's public job-board APIs.
- **The PDFs are the approved text.** They are rendered from exactly the Markdown the reviewer
  approved, so a PDF can't say anything the approval didn't cover.

## Run it

```bash
uv run job-apply run examples/profile.toml --jobs examples/jobs.json     # or --greenhouse, --lever, --ashby
uv run job-apply review                                  # or the review screen, below
uv run job-apply approve <id> --by "Your Name"
uv run job-apply submit examples/profile.toml       # PDF packets land in var/applications
uv run job-apply status
```

### Review screen

```bash
APPROVERS="sam:a-long-random-token-1" JOBS_API_TOKEN=change-me uv run job-apply serve
```

| Route | Auth | What it does |
| --- | --- | --- |
| `GET /approvals` | HTTP Basic (reviewer name and token) | Packages waiting for review |
| `GET /approvals/{id}` | HTTP Basic | The job, the CV and the cover letter exactly as they will be sent, with Approve and Reject |
| `GET /api/approvals`, `POST /api/approvals/{id}/decision` | bearer (reviewer token) | The same decisions as JSON |
| `GET /applications` | bearer (`JOBS_API_TOKEN`) | Application history: fit, status, where each one went |
| `GET /healthz`, `GET /readyz` | none | Liveness, and readiness (database reachable) |

Approving records who decided; `submit` does the submitting, once per job, through the same
hash-bound, single-use check. Form posts carry a per-reviewer HMAC token and must come from the
same origin, and routes are rate limited per caller in the database.

With Postgres, and optionally the OpenTelemetry collector and Prometheus with the alert rules in
`deploy/`:

```bash
cp .env.example .env              # set LLM_*, APPROVERS, JOBS_API_TOKEN, POSTGRES_PASSWORD
docker compose up --build
docker compose --profile observability up --build
```

## Integrations

| Piece | Production | Demo and tests |
| --- | --- | --- |
| Job listings | Greenhouse, Lever (paged) and Ashby public board APIs, retried on rate limits; a weekly workflow reads real boards | `examples/jobs.json`, recorded responses |
| Documents | PDF CV and cover letter (fpdf2), full Unicode with `JOBS_PDF_FONT` (DejaVu Sans in the image) | text checked by reading the PDFs back |
| Email submission | Any SMTP relay (`SMTP_SECURITY` starttls, ssl or none), certificate verified, PDFs attached | a real SMTP server (aiosmtpd) with TLS in the tests |
| Storage | Postgres (applications, approvals, rate limits) | SQLite |
| Telemetry | OTLP to any OpenTelemetry collector | JSON lines in `var/traces.jsonl` |

The live board check (`.github/workflows/live-boards.yml`) runs weekly and on demand. Set the
repository variables `LIVE_GREENHOUSE_BOARD`, `LIVE_LEVER_COMPANY` and `LIVE_ASHBY_BOARD` to
boards you follow; any that are unset are skipped.

## What still needs your credentials

- `LLM_*`: a model endpoint and key. The offline evals check the fact checker and the flow; how
  well a given model tailors a CV is only measured once it runs on your key.
- `SMTP_*`, only if you use `--email`. The sending code is tested against a real SMTP server,
  not your provider.
- The three `LIVE_*` repository variables, to switch on the weekly check against real boards.

## Evals

Cases cover a clean first pass, an invented number fixed on revision, an invented skill that
persists (parked), a recruiter revision, a job-ad term claimed in the letter, an unknown fact id,
a poor fit skipped before any writing, and unusable model output. Metrics: status, the exact
number of model calls (the revise cap), and that no package reaches approval with problems.

## Setup

```bash
uv sync
uv run pytest                      # no network or API key needed
uv run job-apply eval                  # offline eval set
cp .env.example .env               # then set LLM_* to use a real model
docker build -t job-apply . && docker run --rm job-apply eval
```

## Under the hood: teamcore

`src/teamcore` is the small core shared by all five agent repos. It is vendored (copied in, the
same in every repo) so this repo's tests, CI and image depend on nothing outside it. A test fails
if this copy drifts from the others; `scripts/sync_core.py` copies a change across.

- **Models propose, code decides.** An `Agent` takes instructions and returns one validated
  pydantic object; a reply that fails validation goes back once with the error. Agents never act.
  Code checks their output against what was really retrieved, fetched or computed, and only code
  performs side effects.
- **Approvals are a gate in code.** `ApprovalStore.consume(request_id, payload)` succeeds only if
  a named person approved that exact payload (bound to its SHA-256) and nobody has used the
  approval. Editing after approval voids it; consuming is one conditional `UPDATE`, so two workers
  can't both act. Reviewers decide in a web screen or over a JSON API (see below).
- **Storage on SQLite or Postgres.** Every store uses SQLAlchemy Core. `DATABASE_URL` takes a
  SQLite path for one host or a `postgresql://` URL for anything shared; CI runs the store tests on
  both.
- **Schema migrations.** Alembic histories for the core's tables and this team's, applied on first
  use under a lock or as a release step with `job-apply db upgrade` (`DB_AUTO_MIGRATE=false`). Tests
  fail if the migrations and the table definitions disagree.
- **Budgets and caps.** Every run has a cap on model calls (and optionally tokens); revise loops
  have fixed caps on top. The model client caps in-flight calls per process.
- **Retries where they belong.** Model and third-party HTTP calls retry 429s, 5xx and timeouts
  with backoff, jitter and `Retry-After`; other errors fail at once with the status. A request that
  creates something is never repeated once it may have taken effect.
- **Observability.** Every step is a span and every model call records latency, tokens and outcome.
  Set `OTEL_EXPORTER_OTLP_ENDPOINT` and traces and metrics go to any OpenTelemetry collector;
  `deploy/` has a collector config, a Prometheus config and alert rules. Emails, phone numbers and
  card-like numbers are masked before anything leaves the process.
- **Secrets from files.** Any secret setting also reads `<NAME>_FILE` (Docker and Kubernetes
  secrets), which wins over the variable.
- **HTTP services.** Shared building blocks: bearer auth, rate limits and failed sign-in throttling
  per client address stored in the database (so they hold across replicas), paged lists, routes
  that never block the event loop, `/healthz` and `/readyz`, and strict security headers.
- **Any OpenAI-compatible model.** `LLM_MODEL`, `LLM_BASE_URL` and `LLM_API_KEY` select OpenAI,
  [llm-gateway](https://github.com/thealirazadev/llm-gateway), vLLM or Ollama.
- **Offline tests and evals.** `ScriptedLLM` replays fixed replies per agent, so every test and
  eval runs in CI with no network or API key.

## Development

```bash
uv run ruff check . && uv run ruff format --check .
uv run mypy                        # strict
uv run pytest --cov=job_apply --cov=teamcore
```

CI runs lint and strict typing, the tests on Python 3.12 and 3.13 against Postgres with a 95%
coverage floor, the eval set, and a Docker build that runs the evals inside the image. Set
`TEST_DATABASE_URL` to run the Postgres tests locally.

## Related

Five agent systems built on the same core:

- [support-desk](https://github.com/thealirazadev/support-desk): triage, grounded answers, safe order lookups, human escalation
- [lead-research](https://github.com/thealirazadev/lead-research): public-web prospecting, evidence-checked scoring, approved outreach
- [dev-team](https://github.com/thealirazadev/dev-team): plan, build, test, capped fixer, reviewed deploys
- [data-analyst](https://github.com/thealirazadev/data-analyst): read-only SQL, typed stats, a critic, charts

## License

MIT
