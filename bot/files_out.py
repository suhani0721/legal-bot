"""
Making the extra outputs: Word file, PDF file, flowchart picture, picture of the
book page, and a spoken (voice) answer.
"""
import io
import logging
import re
from datetime import datetime
from functools import lru_cache

import pymupdf
from docx import Document
from docx.shared import Pt, RGBColor
from fpdf import FPDF

from . import config
from .languages import LANGUAGES

log = logging.getLogger(__name__)

NAVY = (31, 58, 95)
DISCLAIMER = ("This is AI-generated legal research help, not legal advice. "
              "Always verify with the official text of the law before relying on it.")

# ---------------------------------------------------------------- simple markdown reading

_BOLD = re.compile(r"\*\*(.+?)\*\*")


def blocks(md: str) -> list[tuple[str, str]]:
    """Split the AI's answer into (kind, text): kind is 'h' heading, 'li' bullet, 'p' paragraph."""
    out = []
    for raw in md.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("#"):
            out.append(("h", line.lstrip("#").strip().strip("*")))
        elif re.match(r"^[-*•]\s+", line):
            out.append(("li", re.sub(r"^[-*•]\s+", "", line)))
        elif re.match(r"^\*\*[^*]{1,80}\*\*:?$", line):
            out.append(("h", line.strip("*: ")))
        else:
            out.append(("p", line))
    return out


def source_lines(sources: list[dict]) -> list[str]:
    lines = []
    for i, s in enumerate(sources, 1):
        if s.get("kind") == "web":  # a web page: title, site, how trusted, link
            lines.append(f"[{s.get('n', i)}] {s.get('title')} ({s.get('domain')}, {s.get('trust')}) - {s.get('url')}")
            continue
        where = f"{s.get('act', '')} {s.get('unit', 'Section')} {s.get('section') or ''}".strip()
        heading = f" - {s['heading']}" if s.get("heading") else ""
        page = f", p. {s['page']}" if s.get("page") else ""
        lines.append(f"[{s.get('n', i)}] {where}{heading} ({s.get('book_title', s.get('book', ''))}{page})")
    return lines


# ---------------------------------------------------------------- Word (.docx)

def _add_runs(paragraph, text: str) -> None:
    """Add text to a Word paragraph, making **bold** parts bold."""
    pos = 0
    for m in _BOLD.finditer(text):
        if m.start() > pos:
            paragraph.add_run(text[pos:m.start()])
        paragraph.add_run(m.group(1)).bold = True
        pos = m.end()
    if pos < len(text):
        paragraph.add_run(text[pos:])


def make_docx(question: str, answer: str, sources: list[dict]) -> bytes:
    doc = Document()
    doc.styles["Normal"].font.size = Pt(11)
    title = doc.add_heading(f"{config.BOT_NAME} - Legal Research Note", level=1)
    for run in title.runs:
        run.font.color.rgb = RGBColor(*NAVY)
    doc.add_paragraph(datetime.now().strftime("Prepared on %d %B %Y, %I:%M %p"))

    doc.add_heading("Question", level=2)
    doc.add_paragraph(question)

    doc.add_heading("Answer", level=2)
    for kind, text in blocks(answer):
        if kind == "h":
            doc.add_heading(text, level=3)
        elif kind == "li":
            _add_runs(doc.add_paragraph(style="List Bullet"), text)
        else:
            _add_runs(doc.add_paragraph(), text)

    if sources:
        doc.add_heading("Sources", level=2)
        for line in source_lines(sources):
            doc.add_paragraph(line)

    note = doc.add_paragraph()
    run = note.add_run(DISCLAIMER)
    run.italic = True
    run.font.size = Pt(9)

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


# ---------------------------------------------------------------- PDF

_ALL_FONTS = sorted({info["font"] for info in LANGUAGES.values()})


def _pdf_with_fonts(lang: str, **kwargs) -> FPDF:
    """A new PDF with every Noto font loaded, so any Indian script prints correctly."""
    pdf = FPDF(**kwargs)
    for family in _ALL_FONTS:
        pdf.add_font(family, "", str(config.FONTS_DIR / f"{family}-Regular.ttf"))
        pdf.add_font(family, "B", str(config.FONTS_DIR / f"{family}-Bold.ttf"))
    main = LANGUAGES.get(lang, LANGUAGES["en"])["font"]
    pdf.set_font(main, size=11)
    # If a letter is missing in the main font, take it from the others (e.g. English inside Hindi).
    pdf.set_fallback_fonts([f for f in ["NotoSans", *_ALL_FONTS] if f != main])
    pdf.set_text_shaping(True)  # joins Indian letters correctly (needs the uharfbuzz package)
    pdf._main_font = main  # remember for later
    return pdf


def _safe(text: str) -> str:
    """fpdf2 treats __ -- ~~ as formatting marks; make them plain."""
    return text.replace("__", "_").replace("--", "–").replace("~~", "~")


def make_pdf(question: str, answer: str, sources: list[dict], lang: str) -> bytes:
    rtl = LANGUAGES.get(lang, {}).get("rtl", False)
    align = "R" if rtl else "L"
    pdf = _pdf_with_fonts(lang)
    main = pdf._main_font
    pdf.set_auto_page_break(True, margin=18)
    pdf.set_margins(18, 18, 18)
    pdf.add_page()
    width = pdf.w - pdf.l_margin - pdf.r_margin

    def write(text: str, size: float = 11, bold: bool = False, color=(0, 0, 0), indent: float = 0, gap: float = 1.5):
        pdf.set_font(main, "B" if bold else "", size)
        pdf.set_text_color(*color)
        pdf.set_x(pdf.l_margin + (0 if rtl else indent))
        pdf.multi_cell(width - indent, size * 0.55, _safe(text), markdown=True, align=align,
                       new_x="LMARGIN", new_y="NEXT")
        pdf.ln(gap)

    write(f"{config.BOT_NAME} - Legal Research Note", 16, True, NAVY, gap=1)
    write(datetime.now().strftime("Prepared on %d %B %Y, %I:%M %p"), 9, color=(90, 90, 90), gap=4)
    write("Question", 12, True, NAVY)
    write(question, gap=4)
    write("Answer", 12, True, NAVY)
    for kind, text in blocks(answer):
        if kind == "h":
            write(text, 11.5, True, NAVY, gap=1)
        elif kind == "li":
            write(("• " if not rtl else "") + text + (" •" if rtl else ""), indent=4)
        else:
            write(text)
    if sources:
        pdf.ln(2)
        write("Sources", 12, True, NAVY)
        for line in source_lines(sources):
            write(line, 9.5, color=(60, 60, 60), gap=0.8)
    pdf.ln(4)
    write(DISCLAIMER, 8.5, color=(110, 110, 110))
    return bytes(pdf.output())


# ---------------------------------------------------------------- flowchart picture

def make_flowchart(title: str, steps: list[str], lang: str) -> bytes:
    """Draw the steps as boxes joined by arrows and return a PNG picture."""
    steps = [s.strip() for s in steps if s and s.strip()][:10]
    if not steps:
        raise ValueError("no steps")
    page_w, box_w, margin, gap, line_h = 130.0, 104.0, 13.0, 9.0, 5.4
    rtl = LANGUAGES.get(lang, {}).get("rtl", False)

    # First pass: measure how tall each box must be.
    probe = _pdf_with_fonts(lang, format=(page_w, 400))
    probe.add_page()
    probe.set_font(probe._main_font, "", 10.5)
    heights = []
    for i, step in enumerate(steps, 1):
        lines = probe.multi_cell(box_w - 8, line_h, _safe(f"{i}. {step}"), dry_run=True, output="LINES")
        heights.append(len(lines) * line_h + 7)
    probe.set_font(probe._main_font, "B", 13)
    title_lines = probe.multi_cell(page_w - 2 * margin, 6.5, _safe(title), dry_run=True, output="LINES")
    title_h = len(title_lines) * 6.5 + 6
    total_h = margin + title_h + sum(heights) + gap * (len(steps) - 1) + margin

    # Second pass: draw.
    pdf = _pdf_with_fonts(lang, format=(page_w, total_h))
    pdf.set_auto_page_break(False)
    pdf.add_page()
    main = pdf._main_font
    pdf.set_font(main, "B", 13)
    pdf.set_text_color(*NAVY)
    pdf.set_xy(margin, margin)
    pdf.multi_cell(page_w - 2 * margin, 6.5, _safe(title), align="C")

    x = (page_w - box_w) / 2
    y = margin + title_h
    pdf.set_font(main, "", 10.5)
    for i, (step, h) in enumerate(zip(steps, heights), 1):
        first, last = i == 1, i == len(steps)
        fill = (226, 241, 231) if first else (253, 240, 214) if last else (232, 240, 250)
        pdf.set_fill_color(*fill)
        pdf.set_draw_color(*NAVY)
        pdf.set_line_width(0.45)
        pdf.rect(x, y, box_w, h, style="DF", round_corners=True, corner_radius=3)
        pdf.set_text_color(25, 25, 25)
        pdf.set_xy(x + 4, y + 3.5)
        pdf.multi_cell(box_w - 8, line_h, _safe(f"{i}. {step}"), align="R" if rtl else "C")
        if not last:  # arrow down to the next box
            cx, top, bottom = page_w / 2, y + h, y + h + gap
            pdf.line(cx, top + 0.5, cx, bottom - 2.2)
            pdf.set_fill_color(*NAVY)
            pdf.polygon([(cx - 2, bottom - 2.6), (cx + 2, bottom - 2.6), (cx, bottom - 0.3)], style="F")
        y += h + gap

    doc = pymupdf.open(stream=bytes(pdf.output()), filetype="pdf")
    try:
        return doc[0].get_pixmap(dpi=200).tobytes("png")
    finally:
        doc.close()


# ---------------------------------------------------------------- picture of the book page

def source_page_png(book: str, page: int | None, find_text: str | None = None) -> bytes | None:
    """Photo of the exact page in the law book, with the section heading highlighted."""
    path = config.BOOKS_DIR / (book or "")
    if not page or not path.is_file():
        return None
    doc = pymupdf.open(path)
    try:
        if not 1 <= page <= doc.page_count:
            return None
        pg = doc[page - 1]
        if find_text:
            for rect in pg.search_for(find_text[:60])[:3]:
                pg.add_highlight_annot(rect)
        return pg.get_pixmap(dpi=130).tobytes("png")
    finally:
        doc.close()


# ---------------------------------------------------------------- voice answer

def speech_text(answer: str, limit: int = 1500) -> str:
    """Remove citation numbers and formatting so the voice reads naturally."""
    text = re.sub(r"\[\d+(?:\]\[\d+)*\]", "", answer)
    text = text.replace("⚠️", "")
    text = text.replace("**", "").replace("#", "")
    text = re.sub(r"^\s*[-*•]\s+", "", text, flags=re.M)
    text = re.sub(r"https?://\S+", "", text)
    text = re.sub(r"[ \t]+", " ", text).strip()
    if len(text) > limit:
        cut = max(text.rfind(".", 0, limit), text.rfind("।", 0, limit), text.rfind("\n", 0, limit))
        text = text[: cut + 1 if cut > limit // 2 else limit]
    return text


@lru_cache(maxsize=1)
def _edge_tts():
    import edge_tts  # imported only when a voice answer is needed

    return edge_tts


async def make_voice(answer: str, lang: str) -> bytes | None:
    """Spoken answer as MP3 bytes, or None if there is no free voice for this language."""
    voice = LANGUAGES.get(lang, {}).get("voice")
    if not voice:
        return None
    communicate = _edge_tts().Communicate(speech_text(answer), voice)
    audio = bytearray()
    async for chunk in communicate.stream():
        if chunk.get("type") == "audio":
            audio.extend(chunk["data"])
    return bytes(audio) or None
