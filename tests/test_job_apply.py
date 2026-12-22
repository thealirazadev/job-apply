import json
from datetime import date
from pathlib import Path

import httpx
import pytest
import respx
from sqlalchemy import text

from job_apply import cli
from job_apply.documents import (
    CoverLetter,
    Line,
    TailoredCV,
    check_cv,
    check_letter,
    job_only_terms,
    numbers,
    render_cv,
    technical_terms,
)
from job_apply.evaluation import PROFILE, THRESHOLDS, evaluate
from job_apply.jobs import GreenhouseBoard, Job, JSONJobs, LeverBoard, strip_html
from job_apply.pipeline import Application, JobTeam
from job_apply.profile import Profile
from job_apply.submit import EmailSubmitter, PacketExporter, submit_approved
from job_apply.tracker import Tracker
from teamcore import ApprovalStatus, ApprovalStore, LLMError, ScriptedLLM, SMTPClient

ROOT = Path(__file__).resolve().parents[1]
CASES = [json.loads(line) for line in (ROOT / "evals" / "cases.jsonl").read_text().splitlines()]


def case(case_id: str) -> dict:  # type: ignore[type-arg]
    return next(c for c in CASES if c["id"] == case_id)


@pytest.fixture(scope="module")
def profile() -> Profile:
    return Profile.load(PROFILE)


@pytest.fixture
def stores():  # type: ignore[no-untyped-def]
    tracker, approvals = Tracker(), ApprovalStore()
    yield tracker, approvals
    tracker.close()
    approvals.close()


def acme() -> Job:
    return Job.model_validate(case("ready-first-time")["input"]["job"])


def test_skill_ids_keep_similar_skills_apart(profile: Profile) -> None:
    listed = ["C", "C++", "C#", "Go", "go"]
    facts = profile.model_copy(update={"skills": listed}).facts()
    skills = {k: v for k, v in facts.items() if k.startswith("skill:")}
    assert sorted(skills.values()) == sorted(listed)
    assert skills["skill:c-plus-plus"] == "C++" and skills["skill:c-sharp"] == "C#"
    assert skills["skill:c"] == "C" and skills["skill:go-2"] == "go"


def test_profile_facts_and_years(profile: Profile) -> None:
    facts = profile.facts()
    assert facts["northwind.2"].startswith("Cut p95")
    assert (
        facts["skill:postgresql"] == "PostgreSQL"
        and "edu:bsc" in facts
        and "proj:queuewatch" in facts
    )
    assert profile.years_of_experience(date(2026, 12, 1)) == 7
    # A side job held alongside the main one adds no years.
    side = profile.roles[0].model_copy(
        update={"id": "side", "start": profile.roles[0].start, "end": None}
    )
    overlapping = profile.model_copy(update={"roles": [*profile.roles, side]})
    assert overlapping.years_of_experience(date(2026, 12, 1)) == 7
    with pytest.raises(ValueError, match="unique"):
        Profile.model_validate(
            {
                **profile.model_dump(),
                "projects": [{"id": "northwind", "name": "x", "description": "y"}],
            }
        )


def test_numbers_and_terms() -> None:
    assert numbers("from 900 ms to 180 ms, 40,000 a day, 35% to 85%, $2M, 4+ years") == {
        "900",
        "180",
        "40000",
        "35%",
        "85%",
        "$2m",
        "4+",
    }
    terms = technical_terms("Build APIs. Experience with Kubernetes and C++ or Node.js is a plus.")
    assert {"apis", "kubernetes", "c++", "node.js"} <= terms and "build" not in terms


def test_checker_catches_inventions(profile: Profile) -> None:
    job = acme().model_copy(update={"description": "Python and Kubernetes. Bonus: Go."})
    cv = TailoredCV(
        summary=Line(text="Engineer with 12 years of Python", fact_ids=["skill:python"]),
        roles=[
            {
                "role_id": "northwind",
                "bullets": [  # type: ignore[list-item]
                    {"text": "Ran Kubernetes clusters", "fact_ids": ["northwind.1"]},
                    {"text": "Built pricing", "fact_ids": []},
                    {"text": "Cut latency to 100 ms", "fact_ids": ["northwind.2"]},
                    {"text": "Containerised services", "fact_ids": ["brightcart.3"]},
                ],
            },
            {"role_id": "ghost", "bullets": []},  # type: ignore[list-item]
        ],
        skills=["Python", "Go", "python ", "Postgre-SQL"],
        project_ids=["nope"],
    )
    problems = " | ".join(check_cv(cv, profile, job))
    for expected in [
        "['12']",
        "kubernetes",
        "cites no facts",
        "['100']",
        "unknown role ghost",
        "northwind bullet 4: cites ['brightcart.3'] from another role",
        "'Go' is not in the profile",
        "'Postgre-SQL' is not in the profile",
        "unknown project nope",
    ]:
        assert expected in problems, expected
    cpp = profile.model_copy(update={"skills": ["C++"]})
    sharp = " | ".join(check_cv(cv.model_copy(update={"skills": ["C#"]}), cpp, job))
    assert "'C#' is not in the profile" in sharp
    letter = CoverLetter(
        paragraphs=[
            Line(text="I love Acme Freight and want this role.", fact_ids=["northwind"]),
            Line(text="I run Kubernetes daily.", fact_ids=["northwind.9"]),
        ]
    )
    letter_problems = " | ".join(check_letter(letter, profile, job))
    assert "kubernetes" in letter_problems and "unknown facts" in letter_problems
    assert "acme" not in letter_problems


def test_render_cv_uses_profile_for_titles_and_dates(profile: Profile) -> None:
    cv = TailoredCV.model_validate(case("ready-first-time")["input"]["mock"]["cv"][0])
    text = render_cv(cv, profile)
    assert "### Senior Backend Engineer, Northwind Logistics\n2022-03 to present" in text
    assert "**queuewatch**" in text and "BSc Computer Science" in text


async def test_unknown_role_or_project_parks_the_package(profile: Profile, stores) -> None:  # type: ignore[no-untyped-def]
    tracker, approvals = stores
    mock = {k: list(v) for k, v in case("ready-first-time")["input"]["mock"].items()}
    cv = {
        **mock["cv"][0],
        "roles": [*mock["cv"][0]["roles"], {"role_id": "ghost", "bullets": []}],
        "project_ids": ["nope"],
    }
    mock["cv"], mock["cover_letter"] = [cv, cv], mock["cover_letter"] * 2
    prepared = await JobTeam(ScriptedLLM(mock), profile, tracker, approvals).prepare(acme())
    assert prepared.status == "needs_edits" and "unknown role ghost" in prepared.problems
    assert "Northwind Logistics" in prepared.cv_markdown
    assert "## Projects" not in prepared.cv_markdown


async def test_offline_evals_pass() -> None:
    report = await evaluate()
    assert report.failures(THRESHOLDS) == [], report.render()


async def test_run_skips_seen_and_stops_at_limit(profile: Profile, stores) -> None:  # type: ignore[no-untyped-def]
    tracker, approvals = stores
    mock = case("ready-first-time")["input"]["mock"]
    llm = ScriptedLLM({k: list(v) * 2 for k, v in mock.items()})
    team = JobTeam(llm, profile, tracker, approvals)
    jobs = [acme(), acme().model_copy(update={"id": "second"})]
    first = await team.run(jobs, limit=1)
    assert [p.job.id for p in first] == ["acme-backend"] and first[0].approval_id
    second = await team.run(jobs, limit=1)
    assert [p.job.id for p in second] == ["second"]


async def test_a_job_that_failed_is_tried_again_next_run(profile: Profile, stores) -> None:  # type: ignore[no-untyped-def]
    tracker, approvals = stores
    mock = case("ready-first-time")["input"]["mock"]
    script = {k: list(v) for k, v in mock.items()}
    script["scout"] = [LLMError("model unavailable"), *script["scout"]]
    team = JobTeam(ScriptedLLM(script), profile, tracker, approvals)
    first = await team.run([acme()])
    assert [p.status for p in first] == ["model_unavailable"]
    again = await team.run([acme()])
    assert [p.status for p in again] == ["awaiting_approval"] and again[0].approval_id
    assert await team.run([acme()]) == []  # prepared now: never twice
    # A job whose output stays invalid is left for a person instead of retried every run.
    broken = ScriptedLLM({"scout": ["not json", "still not json"]})
    stuck = acme().model_copy(update={"id": "stuck"})
    team = JobTeam(broken, profile, tracker, approvals)
    assert [p.status for p in await team.run([stuck])] == ["failed"]
    assert await team.run([stuck]) == []


async def test_a_posting_listed_twice_is_prepared_once(profile: Profile, stores) -> None:  # type: ignore[no-untyped-def]
    tracker, approvals = stores
    mock = case("ready-first-time")["input"]["mock"]
    team = JobTeam(
        ScriptedLLM({k: list(v) * 2 for k, v in mock.items()}), profile, tracker, approvals
    )
    jobs = [acme(), acme(), acme().model_copy(update={"id": "second"})]
    assert [p.job.id for p in await team.run(jobs)] == ["acme-backend", "second"]


async def test_jobs_are_prepared_concurrently_up_to_the_limit(profile: Profile, stores) -> None:  # type: ignore[no-untyped-def]
    import asyncio

    tracker, approvals = stores
    mock = case("ready-first-time")["input"]["mock"]
    llm = ScriptedLLM({k: list(v) * 3 for k, v in mock.items()})
    active = peak = 0
    original = llm.complete

    async def slow(*args, **kwargs):  # type: ignore[no-untyped-def]
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.01)
        active -= 1
        return await original(*args, **kwargs)

    llm.complete = slow  # type: ignore[method-assign]
    team = JobTeam(llm, profile, tracker, approvals, concurrency=2)
    jobs = [acme().model_copy(update={"id": f"job-{i}"}) for i in range(3)]
    prepared = await team.run(jobs, limit=2)
    assert [p.job.id for p in prepared] == ["job-0", "job-1"] and peak == 2
    with pytest.raises(ValueError):
        JobTeam(llm, profile, tracker, approvals, concurrency=0)


async def test_one_failed_submission_does_not_stop_the_rest(
    profile: Profile, stores, tmp_path: Path
) -> None:  # type: ignore[no-untyped-def]
    tracker, approvals = stores
    mock = case("ready-first-time")["input"]["mock"]
    team = JobTeam(
        ScriptedLLM({k: list(v) * 2 for k, v in mock.items()}), profile, tracker, approvals
    )
    first = await team.prepare(acme())
    second = await team.prepare(acme().model_copy(update={"id": "other"}))
    for prepared in (first, second):
        assert prepared.approval_id
        approvals.decide(prepared.approval_id, approved=True, by="sam")

    class Flaky:
        def submit(self, application: Application) -> str:
            if application.job_id == "acme-backend":
                raise ConnectionError("mail server down")
            return "sent"

    report = submit_approved(approvals, tracker, Flaky())
    assert first.approval_id and second.approval_id
    assert "mail server down" in report.failed[first.approval_id]
    assert report.submitted == {second.approval_id: "sent"}
    assert tracker.all(limit=1, offset=0)[0]["job_id"] in {"acme-backend", "other"}


async def test_submit_once_and_only_when_approved(profile: Profile, stores, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    tracker, approvals = stores
    mock = case("ready-first-time")["input"]["mock"]
    team = JobTeam(ScriptedLLM({k: list(v) for k, v in mock.items()}), profile, tracker, approvals)
    prepared = await team.prepare(acme())
    exporter = PacketExporter(tmp_path)
    assert submit_approved(approvals, tracker, exporter).submitted == {}
    assert prepared.approval_id is not None
    approvals.decide(prepared.approval_id, approved=True, by="sam")
    report = submit_approved(approvals, tracker, exporter)
    folder = Path(report.submitted[prepared.approval_id])
    assert (folder / "cv.md").read_text().startswith("# Sam Rivera")
    assert json.loads((folder / "job.json").read_text())["apply_at"].startswith("https://")
    assert tracker.submitted("acme-backend") and tracker.all()[0]["status"] == "submitted"
    # A second approved package for the same job is held, not submitted again.
    payload = Application.model_validate(approvals.get(prepared.approval_id).payload)
    again = approvals.request("job_application", "again", payload)
    approvals.decide(again.id, approved=True, by="sam")
    assert submit_approved(approvals, tracker, exporter).held[again.id] == "already submitted"


async def test_tampered_package_is_held(profile: Profile, stores, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    tracker, approvals = stores
    mock = case("ready-first-time")["input"]["mock"]
    team = JobTeam(ScriptedLLM({k: list(v) for k, v in mock.items()}), profile, tracker, approvals)
    prepared = await team.prepare(acme())
    assert prepared.approval_id
    approvals.decide(prepared.approval_id, approved=True, by="sam")
    payload = {**approvals.get(prepared.approval_id).payload, "cv_markdown": "Led 900 people"}
    with approvals.engine.begin() as conn:
        conn.execute(
            text("UPDATE approvals SET payload = :p WHERE id = :id"),
            {"p": json.dumps(payload), "id": prepared.approval_id},
        )
    report = submit_approved(approvals, tracker, PacketExporter(tmp_path))
    assert "different payload" in report.held[prepared.approval_id]
    assert not tracker.submitted("acme-backend")


def test_email_submitter_message(profile: Profile) -> None:
    app = Application(
        job_id="j",
        company="c",
        title="Engineer",
        url="u",
        apply_email="jobs@c.test",
        cv_markdown="# cv",
        cover_letter="Hello",
    )
    message = EmailSubmitter(profile, SMTPClient("h", 587, "u", "p")).message(app)
    assert message["To"] == "jobs@c.test" and message["Subject"] == "Application: Engineer"
    with pytest.raises(ValueError):
        EmailSubmitter(profile, SMTPClient("h", 587, "u", "p")).message(
            app.model_copy(update={"apply_email": None})
        )


async def test_a_package_that_cannot_be_emailed_keeps_its_approval(
    profile: Profile, stores
) -> None:  # type: ignore[no-untyped-def]
    tracker, approvals = stores
    mock = case("ready-first-time")["input"]["mock"]
    team = JobTeam(
        ScriptedLLM({k: list(v) * 2 for k, v in mock.items()}), profile, tracker, approvals
    )
    broken = acme().model_copy(
        update={"title": "Engineer\nBcc: x@evil.test", "apply_email": "jobs@acme.test"}
    )
    no_address = acme().model_copy(update={"id": "no-address"})
    ids = []
    for job in (broken, no_address):
        prepared = await team.prepare(job)
        assert prepared.approval_id
        approvals.decide(prepared.approval_id, approved=True, by="sam")
        ids.append(prepared.approval_id)

    class Mailer(EmailSubmitter):
        def submit(self, application: Application) -> str:
            raise AssertionError("must not be called")

    report = submit_approved(approvals, tracker, Mailer(profile, SMTPClient("h", 587)))
    assert set(report.held) == set(ids) and report.submitted == report.failed == {}
    assert all("cannot be submitted" in reason for reason in report.held.values())
    assert all(approvals.get(i).consumed_at is None for i in ids)
    assert not tracker.submitted(broken.id) and not tracker.submitted(no_address.id)


def test_roles_without_an_address_get_a_packet(profile: Profile, tmp_path: Path) -> None:
    app = Application(
        job_id="j",
        company="c",
        title="Engineer",
        url="u",
        apply_email=None,
        cv_markdown="# cv",
        cover_letter="Hello",
    )
    submitter = EmailSubmitter(profile, SMTPClient("h", 587), fallback=PacketExporter(tmp_path))
    assert submitter.submit(app) == str(tmp_path / "c-j")


def test_strip_html() -> None:
    assert strip_html("&lt;p&gt;Hello &amp;amp; <b>bye</b>&lt;/p&gt;") == "Hello & bye"
    listed = "<p>We build APIs.</p><ul><li>Python</li><li>Ownership of services</li></ul>x<br/>y"
    assert strip_html(listed) == "We build APIs.\nPython\nOwnership of services\nx\ny"


def test_bullet_openings_are_not_taken_for_tools(profile: Profile) -> None:
    ad = strip_html("<ul><li>Python</li><li>Ownership of services</li><li>Mentoring</li></ul>")
    job = acme().model_copy(update={"description": ad})
    assert job_only_terms(job, profile) == set()


@respx.mock
async def test_public_boards() -> None:
    respx.get("https://boards-api.greenhouse.io/v1/boards/acme/jobs").mock(
        return_value=httpx.Response(
            200,
            json={
                "jobs": [
                    {
                        "id": 7,
                        "title": "Engineer",
                        "location": {"name": "Remote"},
                        "absolute_url": "https://x.test/7",
                        "content": "&lt;p&gt;Python&lt;/p&gt;",
                    }
                ]
            },
        )
    )
    respx.get("https://api.lever.co/v0/postings/orbit").mock(
        return_value=httpx.Response(
            200,
            json=[
                {
                    "id": "a1",
                    "text": "ML",
                    "categories": {"location": "London"},
                    "hostedUrl": "https://y.test",
                    "descriptionPlain": "PyTorch",
                }
            ],
        )
    )
    (gh,) = await GreenhouseBoard("acme").jobs()
    assert gh.id == "gh-acme-7" and gh.description == "Python" and gh.location == "Remote"
    (lever,) = await LeverBoard("orbit").jobs()
    assert lever.id == "lever-orbit-a1" and lever.description == "PyTorch"


async def test_json_jobs() -> None:
    jobs = await JSONJobs(ROOT / "examples" / "jobs.json").jobs()
    assert [j.id for j in jobs] == ["acme-backend", "orbit-ml"]


def test_cli(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("JOBS_DB", str(tmp_path / "jobs.db"))
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setattr(cli, "VAR", tmp_path)
    mock = case("ready-first-time")["input"]["mock"]
    from teamcore import LLMSettings

    monkeypatch.setattr(
        LLMSettings, "build", lambda self: ScriptedLLM({k: list(v) for k, v in mock.items()})
    )
    single = tmp_path / "jobs.json"
    job = {**case("ready-first-time")["input"]["job"], "apply_email": "jobs@acme.test"}
    single.write_text(json.dumps([job]))
    assert cli.main(["run", str(PROFILE), "--jobs", str(single)]) == 0
    assert "awaiting_approval" in capsys.readouterr().out
    assert cli.main(["review"]) == 0
    out = capsys.readouterr().out
    request_id = out.split()[1]
    assert "Northwind Logistics" in out and "Emailed to jobs@acme.test" in out
    assert cli.main(["approve", request_id, "--by", "sam"]) == 0
    monkeypatch.setenv("JOBS_PDF_FONT", str(tmp_path / "missing.ttf"))
    with pytest.raises(SystemExit, match="font not found"):
        cli.main(["submit", str(PROFILE)])
    monkeypatch.delenv("JOBS_PDF_FONT")
    assert cli.main(["submit", str(PROFILE)]) == 0
    assert "submitted" in capsys.readouterr().out
    assert cli.main(["submit", str(PROFILE)]) == 0
    assert cli.main(["status"]) == 0
    assert json.loads(capsys.readouterr().out)[0]["status"] == "submitted"
    with ApprovalStore(tmp_path / "jobs.db") as approvals:
        pending = approvals.list_requests("job_application", ApprovalStatus.APPROVED)
        assert pending[0].consumed_at is not None
    assert cli.main(["eval"]) == 0
