# Decisions

## The core is vendored

Each agent system lives in its own repository so it can be read, run and deployed alone. They
share `teamcore` (about 600 lines). It is copied into `src/teamcore` rather than installed from
another repository, so CI and Docker builds never depend on a second repo being reachable or
public. The copies are identical; a change is made once and copied to all five. Publishing it as
a package is the next step once its API settles.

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
