"""Tailored CV and cover letter, the fact checker that guards them, and rendering.

The model chooses which facts to use and how to phrase them. It cannot change employers, titles
or dates (code renders those from the profile), and every sentence must cite the facts it rests
on. The checker then rejects:

* a citation to a fact that does not exist;
* a number (``40%``, ``$2M``, ``12``) that is not in the cited facts;
* a role's bullet that cites another role's facts (one job's work listed under another);
* a skill that is not in the profile;
* a term from the job ad that appears nowhere in the profile, which is how invented experience
  usually shows up ("led Kubernetes migrations" when the profile never mentions Kubernetes).
"""

from __future__ import annotations

import re

from pydantic import BaseModel, Field

from .jobs import Job
from .profile import Profile


class Line(BaseModel):
    text: str
    fact_ids: list[str] = Field(description="Ids of the profile facts this line rests on")


class RoleSection(BaseModel):
    role_id: str
    bullets: list[Line] = Field(max_length=6)


class TailoredCV(BaseModel):
    summary: Line
    roles: list[RoleSection]
    skills: list[str] = Field(description="Skills from the profile, most relevant first")
    project_ids: list[str] = Field(default_factory=list)


class CoverLetter(BaseModel):
    paragraphs: list[Line] = Field(min_length=2, max_length=5)


_NUMBER = re.compile(r"(?<![\w.])[$£€]?\d[\d,.]*(?:%|\+|(?:k|m|bn|x)\b)?", re.IGNORECASE)
_TERM = re.compile(r"[A-Za-z][A-Za-z0-9+#.\-]{1,}")
_COMMON = frozenset(
    [
        "about",
        "across",
        "after",
        "also",
        "and",
        "are",
        "based",
        "build",
        "built",
        "business",
        "with",
        "team",
        "teams",
        "work",
        "worked",
        "working",
        "years",
        "year",
        "experience",
        "role",
        "company",
        "product",
        "products",
        "customer",
        "customers",
        "using",
        "used",
        "including",
        "help",
        "helped",
        "make",
        "made",
        "from",
        "their",
        "they",
        "this",
        "that",
        "into",
        "over",
        "more",
        "most",
        "new",
        "your",
        "you",
        "our",
        "will",
        "would",
        "have",
        "has",
        "had",
        "been",
        "being",
        "for",
        "the",
        "was",
        "were",
        "what",
        "when",
        "where",
        "which",
        "while",
        "who",
        "strong",
        "excellent",
        "proven",
        "solid",
        "deep",
        "good",
        "great",
        "familiarity",
        "knowledge",
        "ability",
        "bonus",
        "required",
        "preferred",
        "responsibilities",
        "requirements",
        "qualifications",
        "must",
        "nice",
        "plus",
        "degree",
    ]
)


def numbers(text: str) -> set[str]:
    return {re.sub(r"[\s,]", "", n.lower()).rstrip(".") for n in _NUMBER.findall(text)}


def technical_terms(text: str) -> set[str]:
    """Names of tools, fields and credentials: tokens with inner capitals or symbols (FastAPI,
    C++, Node.js, AWS), and capitalised words that start neither a sentence nor a line
    (Kubernetes)."""
    found = set()
    for match in _TERM.finditer(text):
        token = match.group(0).rstrip(".-")
        before = text[: match.start()].rstrip(" \t")  # keep a line break: a line starts anew
        sentence_start = not before or before[-1] in ".!?\n;(-•*"
        inner = any(c.isupper() for c in token[1:]) or any(c in "+#." for c in token[1:])
        if len(token) > 1 and (
            inner or any(c.isdigit() for c in token) or (token[0].isupper() and not sentence_start)
        ):
            found.add(token.lower())
    return found


def _in_corpus(term: str, corpus: str) -> bool:
    return term in corpus or term.removesuffix("s") in corpus


def job_only_terms(job: Job, profile: Profile) -> set[str]:
    """Tools and fields the job ad names that the profile never does: the usual shape of
    invented experience ("led Kubernetes migrations" when the profile has no Kubernetes)."""
    corpus = profile.corpus().lower()
    terms = technical_terms(f"{job.title}.\n{job.description}")
    return {t for t in terms if t not in _COMMON and not _in_corpus(t, corpus)}


def check_line(
    line: Line, label: str, facts: dict[str, str], forbidden: set[str], extra_numbers: set[str]
) -> list[str]:
    problems = []
    missing = [f for f in line.fact_ids if f not in facts]
    if missing:
        problems.append(f"{label}: cites unknown facts {missing}")
    if not line.fact_ids:
        problems.append(f"{label}: cites no facts")
    cited = " ".join(facts.get(f, "") for f in line.fact_ids)
    unsupported = numbers(line.text) - numbers(cited) - extra_numbers
    if unsupported:
        problems.append(f"{label}: numbers {sorted(unsupported)} are not in the cited facts")
    words = {t.lower().strip(".-") for t in _TERM.findall(line.text)}
    invented = sorted(t for t in forbidden if t in words or (" " in t and t in line.text.lower()))
    if invented:
        problems.append(f"{label}: mentions {invented}, which the profile does not")
    return problems


def _skill_key(skill: str) -> str:
    return " ".join(skill.lower().split())


def check_cv(cv: TailoredCV, profile: Profile, job: Job) -> list[str]:
    facts = profile.facts()
    forbidden = job_only_terms(job, profile)
    roles = {r.id for r in profile.roles}
    years = {str(profile.years_of_experience()), f"{profile.years_of_experience()}+"}
    problems = check_line(cv.summary, "summary", facts, forbidden, years)
    for section in cv.roles:
        if section.role_id not in roles:
            problems.append(f"unknown role {section.role_id}")
            continue
        for number, bullet in enumerate(section.bullets, 1):
            label = f"{section.role_id} bullet {number}"
            problems += check_line(bullet, label, facts, forbidden, set())
            # Work from one job listed under another is invented experience too.
            elsewhere = [f for f in bullet.fact_ids if f.split(".")[0] in roles - {section.role_id}]
            if elsewhere:
                problems.append(f"{label}: cites {elsewhere} from another role")
    # Compared as written, not as slugs: "C#" and "C++" share the slug "c".
    known_skills = {_skill_key(s) for s in profile.skills}
    for skill in cv.skills:
        if _skill_key(skill) not in known_skills:
            problems.append(f"skill {skill!r} is not in the profile")
    known_projects = {p.id for p in profile.projects}
    problems += [f"unknown project {p}" for p in cv.project_ids if p not in known_projects]
    return problems


def check_letter(letter: CoverLetter, profile: Profile, job: Job) -> list[str]:
    facts = profile.facts()
    forbidden = job_only_terms(job, profile)
    # The letter may name the company and role it is applying to.
    allowed = {t.lower() for t in _TERM.findall(f"{job.company} {job.title}")}
    problems = []
    for number, paragraph in enumerate(letter.paragraphs, 1):
        problems += check_line(
            paragraph,
            f"paragraph {number}",
            facts,
            forbidden - allowed,
            {str(profile.years_of_experience())},
        )
    return problems


def render_cv(cv: TailoredCV, profile: Profile) -> str:
    roles = {r.id: r for r in profile.roles}
    projects = {p.id: p for p in profile.projects}
    out = [f"# {profile.name}", profile.headline, f"{profile.email} | {profile.location}"]
    out += [" | ".join(profile.links)] if profile.links else []
    out += ["", "## Summary", cv.summary.text, "", "## Experience"]
    for section in cv.roles:
        role = roles.get(section.role_id)
        if role is None:  # reported by check_cv; the draft still renders for a person to fix
            continue
        out += [
            "",
            f"### {role.title}, {role.employer}",
            f"{role.start} to {role.end or 'present'}",
        ]
        out += [f"- {b.text}" for b in section.bullets]
    listed = [projects[p] for p in cv.project_ids if p in projects]
    if listed:
        out += ["", "## Projects"]
        out += [f"- **{p.name}**: {p.description}" for p in listed]
    out += ["", "## Skills", ", ".join(cv.skills)]
    if profile.education:
        out += ["", "## Education"]
        out += [f"- {e.degree}, {e.school} ({e.year})" for e in profile.education]
    return "\n".join(out) + "\n"


def render_letter(letter: CoverLetter, profile: Profile) -> str:
    body = "\n\n".join(p.text for p in letter.paragraphs)
    return f"{body}\n\n{profile.name}\n{profile.email}\n"
