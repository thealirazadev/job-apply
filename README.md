# job-apply

A job application team: it scores roles against your real history, tailors a CV and cover
letter without inventing anything, reviews them the way a recruiter would, and submits once,
after you approve.

```mermaid
flowchart LR
    P[Profile TOML<br/>facts with ids] --> SC
    J[Greenhouse / Lever / JSON] --> SC[Scout agent<br/>requirements to facts]
    SC --> FIT{Fit score in code}
    FIT -- below bar --> SKIP[skipped_low_fit]
    FIT -- fits --> CV[CV agent] & CL[Cover letter agent]
    CV & CL --> FC{Fact checker}
    FC --> RV[Recruiter reviewer]
    RV -- revise, once --> CV
    FC -- still failing --> NE[needs_edits]
    RV -- ready --> AP[(Approval queue)]
    AP -- you approve --> SUB[Submit once<br/>packet or email]
    SUB --> TR[(Tracker)]
```

## Guardrails

- **Every line cites a fact.** The profile gives each bullet, skill, project and degree an id.
  CV lines and cover-letter paragraphs must cite the facts they rest on.
- **The fact checker** rejects citations to facts that don't exist, numbers that aren't in the
  cited facts (`60,000` when the fact says `40,000`), skills not in the profile, and tools or
  fields the job ad names that appear nowhere in the profile, which is how invented experience
  usually shows up.
- **Titles, employers and dates come from the profile.** The model never writes them.
- **One revision.** The recruiter reviewer can ask for one rewrite. A package that still fails the
  checker is parked as `needs_edits` with its problems listed for you.
- **Approval, then one submission.** The approval binds to the exact package. Submission is plain
  code that runs once per job; a second approval for the same job is held.
- **No bots on applicant-tracking forms.** The default submitter writes a packet (CV, cover letter,
  link) for you to upload on the company's site. Postings that ask for email can use `--email`.
  Job listings come from Greenhouse's and Lever's public job-board APIs.

## Run it

```bash
uv run job-apply run examples/profile.toml --jobs examples/jobs.json     # or --greenhouse <board>
uv run job-apply review
uv run job-apply approve <id> --by "Your Name"
uv run job-apply submit examples/profile.toml       # packets land in var/applications
uv run job-apply status
```

## Evals

Cases cover a clean first pass, an invented number fixed on revision, an invented skill that
persists (parked), a recruiter revision, a job-ad term claimed in the letter, an unknown fact id,
a poor fit skipped before any writing, and unusable model output. Metrics: status, the exact
number of model calls (the revise cap), and that no package reaches approval with problems.

## Setup

```bash
uv sync
uv run pytest                      # 56 tests, no network or API key needed
uv run job-apply eval                  # offline eval set
cp .env.example .env               # then set LLM_* to use a real model
docker build -t job-apply . && docker run --rm job-apply eval
```

## Under the hood: teamcore

`src/teamcore` is the small core shared by all five agent repos. It is vendored (copied in) so
this repo's tests, CI and image depend on nothing outside it.

- **Models propose, code decides.** An `Agent` takes instructions and returns one validated
  pydantic object; a reply that fails validation goes back once with the error. Agents never act.
  Code checks their output against what was really retrieved, fetched or computed, and only code
  performs side effects.
- **Approvals are a gate in code.** `ApprovalStore.consume(request_id, payload)` succeeds only if
  a named person approved that exact payload (it is bound to a SHA-256 of it) and nobody has used
  the approval. Editing after approval voids it; consuming is one conditional `UPDATE`, so two
  workers can't both act.
- **Budgets.** Every run has a cap on model calls (and optionally tokens); revise loops have
  fixed caps on top.
- **Tracing.** Each run is a tree of spans with OpenTelemetry's fields (agent calls with token
  counts, tool calls, checks, side effects), written as JSON lines after emails, phone numbers
  and card-like numbers are masked.
- **Any OpenAI-compatible model.** `LLM_MODEL`, `LLM_BASE_URL` and `LLM_API_KEY` select OpenAI,
  [llm-gateway](https://github.com/thealirazadev/llm-gateway), vLLM or Ollama. Rate limits and
  server errors are retried with backoff and `Retry-After`.
- **Offline tests and evals.** `ScriptedLLM` replays fixed replies per agent, so every test and
  eval runs in CI with no network or API key.

## Development

```bash
uv run ruff check . && uv run ruff format --check .
uv run mypy                        # strict
uv run pytest --cov=job_apply --cov=teamcore
```

CI runs lint and strict typing, the tests on Python 3.12 and 3.13 with a 95% coverage floor, the
eval set, and a Docker build that runs the evals inside the image.

## Related

Five agent systems built on the same core:

- [support-desk](https://github.com/thealirazadev/support-desk): triage, grounded answers, safe order lookups, human escalation
- [lead-research](https://github.com/thealirazadev/lead-research): public-web prospecting, evidence-checked scoring, approved outreach
- [dev-team](https://github.com/thealirazadev/dev-team): plan, build, test, capped fixer, reviewed deploys
- [data-analyst](https://github.com/thealirazadev/data-analyst): read-only SQL, typed stats, a critic, charts

## License

MIT
