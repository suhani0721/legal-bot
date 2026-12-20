"""
Splitting a law book (PDF) into sections.

Bare Acts print each section like:
    103. Punishment for murder.—(1) Whoever commits murder shall be punished ...
We find these headings, cut the text between them, and remember the page each
section starts on. If a PDF does not look like that (a commentary, a judgment),
we simply cut it page by page.
"""
import re
from dataclasses import dataclass

import pymupdf

CHUNK_CHARS = 1800   # long sections are cut into pieces of about this size
OVERLAP = 200        # pieces overlap a little so no sentence is lost at the cut

# "103. Punishment for murder.—"   "21A. Right to education.–"   "2. Definitions.-"
# The heading may wrap onto a second line. The dash after the heading is what tells a real
# section apart from the table of contents and footnotes.
# Some official PDFs have a stray dash after the number ("255.—Public servant ..."), so allow it.
_HEADING = re.compile(
    r"^[ \t]*(?P<num>\d{1,3}[A-Z]{0,3})\.[ \t]*[—–]?[ \t]*"
    r"(?P<head>[A-Z\[][^\n—–]{1,200}?(?:\n[^\n—–]{1,200}?)?)"
    r"[ \t]*(?:\.[ \t]*[—–]|\.[ \t]*-{1,2}|[—–]|:-)",
    re.M,
)
_SCHEDULE = re.compile(
    r"^[ \t]*(?:THE[ \t]+)?(?:FIRST|SECOND|THIRD|FOURTH|FIFTH|SIXTH|SEVENTH|EIGHTH|NINTH|TENTH|"
    r"ELEVENTH|TWELFTH)?[ \t]*SCHEDULE\b",
    re.M,
)
_PAGE_NUMBER_LINE = re.compile(r"^[ \t]*\d{1,4}[ \t]*$", re.M)


@dataclass
class Piece:
    section: str | None   # "103", or None for page-based pieces
    heading: str          # "Punishment for murder" or "Page 12"
    unit: str             # "Section", "Article", "Schedule", "Page"
    page: int             # page in the PDF where it starts (1 = first page)
    text: str


def read_pages(path: str) -> list[str]:
    doc = pymupdf.open(path)
    try:
        return [page.get_text() for page in doc]
    finally:
        doc.close()


def _clean(text: str) -> str:
    text = _PAGE_NUMBER_LINE.sub("", text)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _number(num: str) -> int:
    return int(re.match(r"\d+", num).group(0))


def _page_of(offset: int, starts: list[int]) -> int:
    page = 1
    for i, start in enumerate(starts):
        if offset >= start:
            page = i + 1
        else:
            break
    return page


def find_sections(pages: list[str], unit: str = "Section") -> list[Piece]:
    """Return one Piece per section (or per page if no sections are found)."""
    full, starts = "", []
    for text in pages:
        starts.append(len(full))
        full += text + "\n"

    heads = []
    prev = None
    for m in _HEADING.finditer(full):
        n = _number(m.group("num"))
        # Sections go up in order. This skips footnotes like "1. Subs. by Act 26 of 1955".
        if prev is None:
            if n > 5:
                continue
        elif not (prev <= n <= prev + 15):
            continue
        heads.append(m)
        prev = n

    if len(heads) < 5:
        return pages_as_pieces(pages)

    # Schedules after the last section are cut page by page instead.
    body_end = len(full)
    sched = _SCHEDULE.search(full, heads[-1].end())
    if sched:
        body_end = sched.start()

    pieces = []
    for i, m in enumerate(heads):
        end = heads[i + 1].start() if i + 1 < len(heads) else body_end
        heading = re.sub(r"\s+", " ", m.group("head")).strip(" .[]")
        text = _clean(full[m.start():end])
        if text:
            pieces.append(Piece(m.group("num"), heading, unit, _page_of(m.start(), starts), text))

    if sched:
        first_page = _page_of(sched.start(), starts)
        for p in pages_as_pieces(pages[first_page - 1:], first_page=first_page):
            p.unit, p.heading = "Schedule", f"Schedule (page {p.page})"
            pieces.append(p)
    return pieces


def pages_as_pieces(pages: list[str], first_page: int = 1) -> list[Piece]:
    out = []
    for i, text in enumerate(pages):
        cleaned = _clean(text)
        if len(cleaned) > 40:
            page = first_page + i
            out.append(Piece(None, f"Page {page}", "Page", page, cleaned))
    return out


def split_long(text: str, size: int = CHUNK_CHARS, overlap: int = OVERLAP) -> list[str]:
    """Cut long text into overlapping pieces, preferably at a line or sentence end."""
    if len(text) <= size:
        return [text]
    parts, start = [], 0
    while start < len(text):
        end = min(start + size, len(text))
        if end < len(text):
            cut = max(text.rfind("\n", start + size // 2, end), text.rfind(". ", start + size // 2, end))
            if cut > start:
                end = cut + 1
        parts.append(text[start:end].strip())
        if end >= len(text):
            break
        start = max(end - overlap, start + 1)
    return [p for p in parts if p]


def to_rows(pieces: list[Piece], book: str, info: dict) -> list[dict]:
    """Pieces -> database rows. Each row's text starts with a short label to help search."""
    rows = []
    for p in pieces:
        if p.section:
            label = f"{info['short']} {p.unit} {p.section} - {p.heading}"
        else:
            label = f"{info['title']} - {p.heading}"
        chunks = split_long(p.text)
        for i, chunk in enumerate(chunks, 1):
            part = f" (part {i} of {len(chunks)})" if len(chunks) > 1 else ""
            rows.append({
                "book": book,
                "book_title": info["title"],
                "act": info["short"],
                "unit": p.unit,
                "section": p.section,
                "heading": p.heading[:300],
                "page": p.page,
                "content": f"{label}{part}\n{chunk}",
            })
    return rows
