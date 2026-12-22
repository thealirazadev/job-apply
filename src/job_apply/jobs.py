"""Job postings from public job-board APIs (Greenhouse, Lever, Ashby) or a JSON file.

All three boards publish these endpoints for exactly this use: listing a company's open roles,
with no key. We read postings only; applying happens through the company's own process (see
``submit.py``). Rate limits and server errors are retried with backoff; Lever is paged, with a cap
on pages so a board that ignores the offset can't loop forever. Board names are escaped into the
URL path, so a name can only ever address that board.
"""

from __future__ import annotations

import html
import json
import re
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import quote

import httpx
from pydantic import BaseModel

from teamcore import IntegrationError
from teamcore.http import request

_TAGS = re.compile(r"<[^>]+>")
# Tags that end a line. Kept as line breaks, each list item and paragraph starts a line, so the
# fact checker reads "Ownership" at the start of a bullet as an ordinary word, not as the name of
# a tool in the middle of a sentence.
_BREAKS = re.compile(r"<\s*/?\s*(?:br|p|div|li|ul|ol|h[1-6]|tr|section)\b[^>]*>", re.IGNORECASE)


def strip_html(text: str) -> str:
    text = html.unescape(text)  # Greenhouse double-escapes its content
    text = _TAGS.sub(" ", _BREAKS.sub("\n", text))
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


class _Board:
    """Holds the HTTP client a board reads with, and closes it if it made it."""

    def __init__(self, client: httpx.AsyncClient | None) -> None:
        self._client = client or httpx.AsyncClient(timeout=20)
        self._owns_client = client is None

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()


class GreenhouseBoard(_Board):
    def __init__(self, board: str, client: httpx.AsyncClient | None = None) -> None:
        super().__init__(client)
        self.board = board

    async def jobs(self) -> list[Job]:
        url = f"https://boards-api.greenhouse.io/v1/boards/{quote(self.board, safe='')}/jobs"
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


class LeverBoard(_Board):
    def __init__(
        self,
        company: str,
        client: httpx.AsyncClient | None = None,
        page_size: int = 100,
        max_pages: int = 50,
    ) -> None:
        super().__init__(client)
        self.company = company
        self.page_size = page_size
        self.max_pages = max_pages

    async def jobs(self) -> list[Job]:
        url = f"https://api.lever.co/v0/postings/{quote(self.company, safe='')}"
        postings: list[dict[str, Any]] = []
        for _ in range(self.max_pages):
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
        else:
            raise IntegrationError("lever", f"more than {self.max_pages} pages; stopped paging")
        return [
            Job(
                id=f"lever-{self.company}-{raw['id']}",
                company=self.company,
                title=raw.get("text", ""),
                location=(raw.get("categories") or {}).get("location", ""),
                url=raw.get("hostedUrl", ""),
                description=_lever_description(raw),
            )
            for raw in postings
        ]


def _lever_description(raw: dict[str, Any]) -> str:
    """The posting's text and its lists (requirements, responsibilities). Lever keeps the lists
    separate from ``descriptionPlain``, and they are where most requirements live."""
    body = raw.get("descriptionPlain") or raw.get("description") or ""
    lists = [
        f"{item.get('text', '')}:\n{item.get('content', '')}" for item in raw.get("lists") or []
    ]
    return strip_html("\n".join([body, *lists]))


class AshbyBoard(_Board):
    def __init__(self, board: str, client: httpx.AsyncClient | None = None) -> None:
        super().__init__(client)
        self.board = board

    async def jobs(self) -> list[Job]:
        url = f"https://api.ashbyhq.com/posting-api/job-board/{quote(self.board, safe='')}"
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
