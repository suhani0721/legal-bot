"""
Reading what advocates send: PDF, Word (.docx), text files and photos.
"""
import io
import logging

import pymupdf
from docx import Document

from . import ai

log = logging.getLogger(__name__)

MAX_OCR_PAGES = 3          # scanned PDFs: read only the first 3 pages (one vision request)
MAX_DOC_CHARS = 60_000     # keep at most this much text from any file


class UnsupportedFile(Exception):
    pass


def read_file(data: bytes, filename: str, mime: str | None) -> tuple[str, str]:
    """
    Any supported file -> (text, how_it_was_read).
    how_it_was_read is shown to the user, e.g. "PDF, 4 pages".
    """
    name = (filename or "").lower()
    mime = (mime or "").lower()
    if name.endswith(".pdf") or mime == "application/pdf":
        return _read_pdf(data)
    if name.endswith(".docx") or "wordprocessingml" in mime:
        return _read_docx(data), "Word document"
    if name.endswith((".txt", ".md")) or mime.startswith("text/"):
        return data.decode("utf-8", errors="replace")[:MAX_DOC_CHARS], "text file"
    if mime.startswith("image/") or name.endswith((".jpg", ".jpeg", ".png", ".webp", ".heic")):
        return read_photo(data), "photo"
    if name.endswith(".doc"):
        raise UnsupportedFile("Old .doc files are not supported. Please save it as .docx or PDF and send again.")
    raise UnsupportedFile("I can read PDF, Word (.docx), text files and photos.")


def read_photo(data: bytes) -> str:
    return ai.read_images([data])[:MAX_DOC_CHARS]


def _read_pdf(data: bytes) -> tuple[str, str]:
    doc = pymupdf.open(stream=data, filetype="pdf")
    try:
        pages = doc.page_count
        text = "\n".join(page.get_text() for page in doc).strip()
        # A real text PDF has plenty of text; a scanned PDF has almost none.
        if len(text) >= 80 * min(pages, 3):
            return text[:MAX_DOC_CHARS], f"PDF, {pages} page(s)"
        images = []
        for page in doc.pages(0, min(pages, MAX_OCR_PAGES)):
            images.append(page.get_pixmap(dpi=150).tobytes("jpeg"))
        note = f"scanned PDF, read first {len(images)} of {pages} page(s)"
        return ai.read_images(images)[:MAX_DOC_CHARS], note
    finally:
        doc.close()


def _read_docx(data: bytes) -> str:
    doc = Document(io.BytesIO(data))
    parts = [p.text for p in doc.paragraphs if p.text.strip()]
    for table in doc.tables:
        for row in table.rows:
            cells = [c.text.strip() for c in row.cells if c.text.strip()]
            if cells:
                parts.append(" | ".join(cells))
    return "\n".join(parts)[:MAX_DOC_CHARS]
