"""PDF versions of the CV and cover letter, which is what careers pages and recruiters expect.

The PDFs are rendered from exactly the text the reviewer approved, so they can't say anything the
approved Markdown doesn't. Only the small Markdown subset the renderer in ``documents.py`` writes
is understood: ``#`` headings, ``-`` bullets, ``**bold**`` and plain paragraphs.

Fonts: set ``JOBS_PDF_FONT`` to a TrueType file (DejaVu Sans, Noto Sans...) for full Unicode,
including names in any script. Without it the built-in Helvetica is used and typographic
punctuation is mapped to plain equivalents; any other character it can't show is replaced with
``?`` rather than failing.
"""

from __future__ import annotations

import os
import unicodedata
from pathlib import Path

from fpdf import FPDF
from fpdf.enums import XPos, YPos

_PLAIN = str.maketrans(
    {
        "\u2018": "'",
        "\u2019": "'",
        "\u201c": '"',
        "\u201d": '"',
        "\u2013": "-",
        "\u2014": "-",
        "\u2022": "-",
        "\u2026": "...",
        "\u00a0": " ",
        "\u2192": "->",
    }
)


class _Document(FPDF):
    def __init__(self, title: str, author: str, font: str | Path | None) -> None:
        super().__init__(format="A4")
        self.set_margins(18, 16, 18)
        self.set_auto_page_break(True, margin=16)
        self.set_title(title)
        self.set_author(author)
        self.set_creator("job-apply")
        self.unicode = False
        if font:
            path = Path(font)
            self.add_font("Body", "", str(path))
            bold = path.with_name(path.stem + "-Bold" + path.suffix)
            self.add_font("Body", "B", str(bold if bold.exists() else path))
            self.family = "Body"
            self.unicode = True
        else:
            self.family = "Helvetica"
        self.add_page()

    def text_for(self, text: str) -> str:
        if self.unicode:
            return text
        text = text.translate(_PLAIN)
        if all(ord(c) < 256 for c in text):
            return text
        # Drop accents where that keeps the letter (é -> e), then replace what's left.
        folded = unicodedata.normalize("NFKD", text)
        folded = "".join(c for c in folded if not unicodedata.combining(c))
        return "".join(c if ord(c) < 256 else "?" for c in folded)

    def rich(self, text: str, size: float) -> None:
        """``text`` with its ``**bold**`` spans, wrapped to the left margin. fpdf2's own markdown
        is not used: it also reads ``__``, ``--``, ``~~`` and ``[text](url)``, which would drop
        characters from the approved text (``__init__``) or ask for an italic font that a custom
        font doesn't have."""
        parts = self.text_for(text).split("**")
        if len(parts) % 2 == 0:  # an unmatched marker is text, not the start of bold
            parts[-2:] = ["**".join(parts[-2:])]
        for index, part in enumerate(parts):
            self.set_font(self.family, "B" if index % 2 else "", size)
            self.write(size * 0.5, part)
        self.ln(size * 0.5)

    def write_line(self, text: str, size: float, style: str = "", gap: float = 1.5) -> None:
        if not style and "**" in text:
            self.rich(text, size)
        else:
            self.set_font(self.family, style, size)
            self.multi_cell(0, size * 0.5, self.text_for(text), new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        self.ln(gap)

    def bullet(self, text: str, size: float) -> None:
        self.set_font(self.family, "", size)
        self.cell(5, size * 0.5, "-")
        margin = self.l_margin
        self.set_left_margin(self.get_x())  # wrapped lines line up with the text, not the dash
        self.rich(text, size)
        self.set_left_margin(margin)
        self.ln(0.8)


def pdf_font(font: str | Path | None = None) -> str | Path | None:
    """``font``, else ``JOBS_PDF_FONT``, else None (the built-in font); an error if it's missing."""
    chosen = font if font is not None else os.environ.get("JOBS_PDF_FONT") or None
    if chosen and not Path(chosen).is_file():
        raise FileNotFoundError(f"PDF font not found: {chosen}")
    return chosen


def markdown_pdf(
    markdown: str, *, title: str, author: str, font: str | Path | None = None
) -> bytes:
    pdf = _Document(title, author, pdf_font(font))
    for raw in markdown.splitlines():
        line = raw.rstrip()
        if not line:
            pdf.ln(2)
        elif line.startswith("### "):
            pdf.write_line(line[4:], 11, "B", gap=0.5)
        elif line.startswith("## "):
            pdf.ln(1)
            pdf.write_line(line[3:].upper(), 10.5, "B", gap=1)
            pdf.set_draw_color(160, 160, 160)
            pdf.line(pdf.l_margin, pdf.get_y() - 0.5, pdf.w - pdf.r_margin, pdf.get_y() - 0.5)
            pdf.ln(1)
        elif line.startswith("# "):
            pdf.write_line(line[2:], 18, "B", gap=1)
        elif line.startswith("- "):
            pdf.bullet(line[2:], 10)
        else:
            pdf.write_line(line, 10)
    return bytes(pdf.output())


def letter_pdf(letter: str, *, title: str, author: str, font: str | Path | None = None) -> bytes:
    """A cover letter: paragraphs separated by blank lines, the signature lines last."""
    pdf = _Document(title, author, pdf_font(font))
    for paragraph in letter.strip().split("\n\n"):
        for line in paragraph.splitlines():
            pdf.write_line(line, 11, gap=0.3)
        pdf.ln(4)
    return bytes(pdf.output())
