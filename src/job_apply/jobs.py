"""Job postings from public job-board APIs (Greenhouse, Lever, Ashby) or a JSON file.

All three boards publish these endpoints for exactly this use: listing a company's open roles,
with no key. We read postings only; applying happens through the company's own process (see
``submit.py``). Rate limits and server errors are retried with backoff; Lever is paged.
"""

from __future__ import annotations

import html
import json
import re
from pathlib import Path
from typing import Any, Protocol

import httpx
from pydantic import BaseModel

from teamcore.http import request

_TAGS = re.compile(r"<[^>]+>")


def strip_html(text: str) -> str:
    text = html.unescape(text)  # Greenhouse double-escapes its content
    text = _TAGS.sub(" ", text)
    return "\n".join(
        " ".join(line.split()) for line in html.unescape(text).splitlines() if line.strip()
    )


class Job(BaseModel):
    id: str
    company: str
    title: str
    location: str = ""
    url: str
    description: str
    apply_email: str | None = None


class JobSource(Protocol):
    async def jobs(self) -> list[Job]: ...


class GreenhouseBoard:
    def __init__(self, board: str, client: httpx.AsyncClient | None = None) -> None:
        self.board = board
        self._client = client or httpx.AsyncClient(timeout=20)

    async def jobs(self) -> list[Job]:
        url = f"https://boards-api.greenhouse.io/v1/boards/{self.board}/jobs"
        response = await request(
            self._client, "GET", url, service="greenhouse", params={"content": "true"}
        )
        return [
            Job(
                id=f"gh-{self.board}-{raw['id']}",
                company=self.board,
                title=raw.get("title", ""),
                location=(raw.get("location") or {}).get("name", ""),
                url=raw.get("absolute_url", ""),
                description=strip_html(raw.get("content", "")),
            )
            for raw in response.json().get("jobs", [])
        ]


class LeverBoard:
    def __init__(
        self, company: str, client: httpx.AsyncClient | None = None, page_size: int = 100
    ) -> None:
        self.company = company
        self._client = client or httpx.AsyncClient(timeout=20)
        self.page_size = page_size

    async def jobs(self) -> list[Job]:
        url = f"https://api.lever.co/v0/postings/{self.company}"
        postings: list[dict[str, Any]] = []
        while True:
            response = await request(
                self._client,
                "GET",
                url,
                service="lever",
                params={"mode": "json", "skip": len(postings), "limit": self.page_size},
            )
            page = response.json()
            postings += page
            if len(page) < self.page_size:
                break
        return [
            Job(
                id=f"lever-{self.company}-{raw['id']}",
                company=self.company,
                title=raw.get("text", ""),
                location=(raw.get("categories") or {}).get("location", ""),
                url=raw.get("hostedUrl", ""),
                description=strip_html(
                    raw.get("descriptionPlain")
                    or raw.get("description", "")
                    + " ".join(
                        f"{lst.get('text', '')}: {lst.get('content', '')}"
                        for lst in raw.get("lists", [])
                    )
                ),
            )
            for raw in postings
        ]


class AshbyBoard:
    def __init__(self, board: str, client: httpx.AsyncClient | None = None) -> None:
        self.board = board
        self._client = client or httpx.AsyncClient(timeout=20)

    async def jobs(self) -> list[Job]:
        url = f"https://api.ashbyhq.com/posting-api/job-board/{self.board}"
        response = await request(self._client, "GET", url, service="ashby")
        return [
            Job(
                id=f"ashby-{self.board}-{raw['id']}",
                company=self.board,
                title=raw.get("title", ""),
                location=raw.get("location") or "",
                url=raw.get("jobUrl") or raw.get("applyUrl") or "",
                description=strip_html(
                    raw.get("descriptionPlain") or raw.get("descriptionHtml") or ""
                ),
            )
            for raw in response.json().get("jobs", [])
            if raw.get("isListed", True)
        ]


class JSONJobs:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

    async def jobs(self) -> list[Job]:
        return [Job.model_validate(j) for j in json.loads(self.path.read_text(encoding="utf-8"))]
