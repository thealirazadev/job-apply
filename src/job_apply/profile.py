"""The candidate's real history. Every line of a tailored CV must trace back to a fact here.

Facts get stable ids so the model can cite them: ``acme.1`` is the first bullet under the
``acme`` role, ``skill:python`` a skill, ``proj:ledger`` a project, ``edu:uet`` a degree.
"""

from __future__ import annotations

import re
import tomllib
from datetime import date
from pathlib import Path

from pydantic import BaseModel, Field, model_validator


class Role(BaseModel):
    id: str = Field(pattern=r"^[a-z0-9-]+$")
    employer: str
    title: str
    start: str = Field(pattern=r"^\d{4}-\d{2}$")
    end: str | None = Field(None, pattern=r"^\d{4}-\d{2}$", description="None while current")
    location: str | None = None
    bullets: list[str]


class Project(BaseModel):
    id: str = Field(pattern=r"^[a-z0-9-]+$")
    name: str
    description: str
    url: str | None = None


class Education(BaseModel):
    id: str = Field(pattern=r"^[a-z0-9-]+$")
    school: str
    degree: str
    year: int


class Profile(BaseModel):
    name: str
    headline: str
    email: str
    location: str
    links: list[str] = Field(default_factory=list)
    skills: list[str]
    roles: list[Role]
    projects: list[Project] = Field(default_factory=list)
    education: list[Education] = Field(default_factory=list)

    @model_validator(mode="after")
    def _unique_ids(self) -> Profile:
        ids = (
            [r.id for r in self.roles]
            + [p.id for p in self.projects]
            + [e.id for e in self.education]
        )
        if len(ids) != len(set(ids)):
            raise ValueError("role, project and education ids must be unique")
        return self

    @classmethod
    def load(cls, path: str | Path) -> Profile:
        return cls.model_validate(tomllib.loads(Path(path).read_text(encoding="utf-8")))

    def facts(self) -> dict[str, str]:
        """Every citable fact, by id."""
        facts: dict[str, str] = {}
        for role in self.roles:
            span = f"{role.start} to {role.end or 'present'}"
            facts[role.id] = f"{role.title} at {role.employer}, {span}"
            for number, bullet in enumerate(role.bullets, 1):
                facts[f"{role.id}.{number}"] = bullet
        for skill in self.skills:
            key = base = f"skill:{skill_slug(skill)}"
            number = 1
            while key in facts and facts[key] != skill:  # never let one skill hide another
                number += 1
                key = f"{base}-{number}"
            facts[key] = skill
        for project in self.projects:
            facts[f"proj:{project.id}"] = f"{project.name}: {project.description}"
        for edu in self.education:
            facts[f"edu:{edu.id}"] = f"{edu.degree}, {edu.school}, {edu.year}"
        return facts

    def years_of_experience(self, today: date | None = None) -> int:
        """Whole years in work, counting a month once even when two roles overlap (a side job,
        a handover), so the CV never claims more years than the calendar allows."""
        today = today or date.today()
        spans = []
        for role in self.roles:
            start = date.fromisoformat(f"{role.start}-01")
            end = date.fromisoformat(f"{role.end}-01") if role.end else today
            spans.append((start.year * 12 + start.month, end.year * 12 + end.month))
        months, reached = 0, None
        for start_month, end_month in sorted(spans):
            if reached is not None:
                start_month = max(start_month, reached)
            if end_month > start_month:
                months += end_month - start_month
            reached = end_month if reached is None else max(reached, end_month)
        return months // 12

    def corpus(self) -> str:
        """All profile text, for checking that a claimed term or number is really there."""
        return "\n".join(
            [
                self.name,
                self.headline,
                self.location,
                *self.facts().values(),
                *(r.employer for r in self.roles),
                *(r.title for r in self.roles),
            ]
        )


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def skill_slug(skill: str) -> str:
    """``C++`` -> ``c-plus-plus`` and ``C#`` -> ``c-sharp``: a plain slug would give "C", "C++"
    and "C#" the same id, and the last one listed would replace the others."""
    return slug(skill.replace("+", " plus ").replace("#", " sharp "))
