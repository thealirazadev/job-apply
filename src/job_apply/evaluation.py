"""Offline evals: the example profile, fixed postings, scripted model replies.

They check the guardrails rather than the prose: invented skills and numbers never reach the
approval queue, the revise loop runs at most once, and poor fits are skipped before any writing.
``expected`` per case: ``status`` and ``model_calls``.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from teamcore import ApprovalStore, EvalCase, EvalReport, ScriptedLLM, load_cases, run_eval

from .jobs import Job
from .pipeline import JobTeam, Prepared
from .profile import Profile
from .tracker import Tracker

ROOT = Path(__file__).resolve().parents[2]
CASES = ROOT / "evals" / "cases.jsonl"
PROFILE = ROOT / "examples" / "profile.toml"
THRESHOLDS = {"status": 1.0, "call_budget": 1.0, "no_unchecked_package": 1.0}


async def evaluate(cases_path: Path = CASES) -> EvalReport:
    profile = Profile.load(PROFILE)

    async def target(case: EvalCase) -> tuple[Prepared, int]:
        llm = ScriptedLLM({k: list(v) for k, v in case.input["mock"].items()})
        tracker, approvals = Tracker(), ApprovalStore()
        try:
            team = JobTeam(llm, profile, tracker, approvals)
            result = await team.prepare(Job.model_validate(case.input["job"]))
            return result, len(llm.calls)
        finally:
            tracker.close()
            approvals.close()

    def status(expected: Mapping[str, Any], actual: tuple[Prepared, int]) -> float:
        return float(actual[0].status == expected["status"])

    def calls(expected: Mapping[str, Any], actual: tuple[Prepared, int]) -> float:
        return float(actual[1] == expected["model_calls"])

    def unchecked(expected: Mapping[str, Any], actual: tuple[Prepared, int]) -> float:
        # A package is only queued for approval with zero fact-check problems.
        result = actual[0]
        return float(result.approval_id is None or not result.problems)

    scorers = {"status": status, "call_budget": calls, "no_unchecked_package": unchecked}
    return await run_eval(load_cases(cases_path), target, scorers)
