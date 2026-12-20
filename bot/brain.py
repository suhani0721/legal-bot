"""
The brain of the bot: question in -> answer out.

  1. work out the language
  2. find the right law sections (exact section numbers + search by meaning + search by words)
  3. ask the AI to answer ONLY from those sections, with citations, in the user's language
"""
import html
import json
import logging
import re
from dataclasses import dataclass, field

from . import ai, config, library
from .languages import LANGUAGES, detect_language, name as lang_name

log = logging.getLogger(__name__)

MAX_SOURCES = 7
MAX_SOURCE_CHARS = 1400   # per law extract sent to the AI (keeps us inside free token limits)
MAX_DOC_IN_PROMPT = 5000  # characters of the user's own document sent to the AI


@dataclass
class Answer:
    question: str
    text: str
    language: str
    sources: list[dict] = field(default_factory=list)
    model: str = ""
    private: bool = False  # True when the user's own document was used


@dataclass
class Turn:
    question: str
    answer: str


SYSTEM_PROMPT = """You are "{bot}", a careful legal research assistant for advocates in India.

RULES
1. Answer ONLY from the numbered LAW EXTRACTS below and, if given, the USER'S DOCUMENT. Do not use memory for what a section says.
2. Cite the extract number after every legal point, like [1] or [2][3].
3. If the extracts do not contain the answer, say plainly that the loaded law books do not cover it and suggest what the advocate should look up. Never invent section numbers, punishments, case names or citations.
4. Write the whole answer in {language}. Keep Act names, section numbers and key legal terms in English inside brackets, for example "धारा 103 (Section 103, BNS)".
5. Format for a phone screen:
   **Short answer** - 1-2 lines.
   **Relevant law** - bullet points ("- ") with citations.
   **Explanation** - short paragraphs.
   **Practical points** - only if useful (procedure, limitation, court, bail, etc.).
   Use **bold** only for these headings. No tables.
6. Where it matters, mention that from 1 July 2024 the IPC was replaced by the BNS, the CrPC by the BNSS and the Indian Evidence Act by the BSA, and say which law the extract belongs to.
7. Keep it under 350 words unless the advocate asks for detail.
"""

DOC_TOPICS_PROMPT = """Read this legal document and write ONE line of English search keywords
describing its legal issues (offences, procedures, rights, remedies, Acts and section numbers mentioned).
Do NOT include names of people, places, phone numbers or other personal details.
Maximum 30 words. Output only the keywords."""

FLOW_PROMPT = """Turn the legal answer below into a simple flowchart of 3 to 8 steps, in {language}.
Each step: one short sentence (max 18 words). Keep section numbers in English, e.g. (Section 480, BNSS).
If the answer is not a process, show the logical steps an advocate would follow.
Return ONLY JSON like: {{"title": "...", "steps": ["...", "..."]}}"""

DEFAULT_DOC_QUESTION = (
    "Summarise this document in simple points, identify the legal issues in it, "
    "and list the relevant sections from the law books with a short reason for each."
)


# ---------------------------------------------------------------- language

def pick_language(text: str, preference: str = "auto", hint: str | None = None) -> str:
    """User's fixed choice wins; otherwise the voice-detected language; otherwise detect from text."""
    if preference and preference != "auto" and preference in LANGUAGES:
        return preference
    if hint in LANGUAGES:
        return hint
    return detect_language(text)


# ---------------------------------------------------------------- finding law

def _dedupe(rows: list[dict]) -> list[dict]:
    seen, out = set(), []
    for r in rows:
        if r.get("id") in seen:
            continue
        seen.add(r.get("id"))
        out.append(r)
    return out


def find_law(search_text: str, exact_text: str) -> list[dict]:
    """Exact sections the user named + best search matches."""
    exact = library.lookup_sections(library.find_section_refs(exact_text))
    hits: list[dict] = []
    try:
        vector = ai.embed([search_text[:2000]], query=True)[0]
        hits = library.search(search_text, vector, count=8)
    except Exception as exc:  # noqa: BLE001 - Gemini busy or out of free quota: search by words instead
        log.warning("Search by meaning failed (%s) - using word search instead", str(exc)[:150])
        try:
            hits = library.keyword_search(search_text, count=8)
        except Exception as exc2:  # noqa: BLE001 - still answer with exact sections if both fail
            log.warning("Word search also failed: %s", exc2)
    return _dedupe(exact + hits)[:MAX_SOURCES]


def _extracts(sources: list[dict]) -> str:
    parts = []
    for i, s in enumerate(sources, 1):
        label = f"{s.get('act')} {s.get('unit', 'Section')} {s.get('section') or ''}".strip()
        heading = f": {s['heading']}" if s.get("heading") else ""
        page = f", page {s['page']}" if s.get("page") else ""
        content = (s.get("content") or "")[:MAX_SOURCE_CHARS]
        parts.append(f"[{i}] {label}{heading} (from {s.get('book_title')}{page})\n{content}")
    return "\n\n".join(parts) if parts else "(no extracts found in the loaded law books)"


# ---------------------------------------------------------------- answering

def answer(question: str, *, preference: str = "auto", lang_hint: str | None = None,
           doc_text: str | None = None, history: list[Turn] | None = None) -> Answer:
    """Answer one question. Raises ai.AIUnavailable if every AI model is busy/out of quota."""
    question = (question or "").strip() or DEFAULT_DOC_QUESTION
    lang_source = question if question != DEFAULT_DOC_QUESTION else (doc_text or "")[:1500]
    lang = pick_language(lang_source, preference, lang_hint)
    private = bool(doc_text)

    # What to search for. Short follow-ups ("and the punishment?") include the previous question.
    search_text = question
    if history and len(question) < 80:
        search_text = f"{history[-1].question} {question}"
    if doc_text:
        try:
            topics, _ = ai.chat(DOC_TOPICS_PROMPT, doc_text[:4000], private=True,
                                max_tokens=120, models=[config.GROQ_SMALL_MODEL])
            search_text = f"{topics} {question if question != DEFAULT_DOC_QUESTION else ''}"
        except ai.AIUnavailable as exc:
            log.warning("Could not get topics from the document: %s", exc)
    exact_text = question + (" " + doc_text[:3000] if doc_text else "")
    sources = find_law(search_text, exact_text)

    prompt_parts = []
    if history:
        convo = "\n".join(f"Q: {t.question}\nA: {t.answer[:500]}" for t in history[-2:])
        prompt_parts.append(f"EARLIER IN THIS CHAT (for context only):\n{convo}")
    if doc_text:
        prompt_parts.append(f'USER\'S DOCUMENT (may be partial):\n"""\n{doc_text[:MAX_DOC_IN_PROMPT]}\n"""')
    prompt_parts.append(f"LAW EXTRACTS:\n{_extracts(sources)}")
    prompt_parts.append(f"ADVOCATE'S QUESTION:\n{question}\n\n(Answer in {lang_name(lang)}.)")

    system = SYSTEM_PROMPT.format(bot=config.BOT_NAME, language=lang_name(lang))
    text, model = ai.chat(system, "\n\n".join(prompt_parts), private=private)
    log.info("Answered with %s using %d sources (lang=%s)", model, len(sources), lang)
    return Answer(question=question, text=text, language=lang, sources=sources, model=model, private=private)


def flowchart_steps(ans: Answer) -> tuple[str, list[str]]:
    """Ask the AI to turn an answer into flowchart steps -> (title, steps)."""
    prompt = FLOW_PROMPT.format(language=lang_name(ans.language))
    raw, _ = ai.chat(prompt, f"QUESTION: {ans.question}\n\nANSWER:\n{ans.text}",
                     private=ans.private, max_tokens=700, temperature=0.1)
    match = re.search(r"\{.*\}", raw, re.S)
    if match:
        try:
            data = json.loads(match.group(0))
            steps = [str(s) for s in data.get("steps", []) if str(s).strip()]
            if steps:
                return str(data.get("title") or ans.question[:80]), steps
        except json.JSONDecodeError:
            pass
    lines = [re.sub(r"^\s*(\d+[.)]|[-*•])\s*", "", ln).strip() for ln in raw.splitlines()]
    return ans.question[:80], [ln for ln in lines if ln and not ln.startswith(("{", "}"))][:8]


# ---------------------------------------------------------------- Telegram formatting

def to_telegram_html(md: str) -> str:
    """The AI writes simple markdown; Telegram wants HTML. Convert the safe parts."""
    text = html.escape(md, quote=False)
    text = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", text)
    text = re.sub(r"(?m)^#{1,6}\s*(.+)$", r"<b>\1</b>", text)
    text = re.sub(r"(?m)^\s*[-*]\s+", "• ", text)
    return text


def split_message(text: str, limit: int = 3500) -> list[str]:
    """Telegram allows 4096 characters per message, so split long answers at paragraph breaks."""
    if len(text) <= limit:
        return [text]
    parts, current = [], ""
    for para in text.split("\n"):
        while len(para) > limit:  # one giant paragraph
            parts.append(para[:limit])
            para = para[limit:]
        if len(current) + len(para) + 1 > limit:
            parts.append(current)
            current = para
        else:
            current = f"{current}\n{para}" if current else para
    if current:
        parts.append(current)
    return [p for p in parts if p.strip()]


def sources_footer(sources: list[dict]) -> str:
    if not sources:
        return ""
    items = []
    for i, s in enumerate(sources, 1):
        unit = "Art." if s.get("unit") == "Article" else "s." if s.get("unit") == "Section" else ""
        where = f"{s.get('act')} {unit}{s.get('section')}" if s.get("section") else f"{s.get('act')}"
        page = f", p.{s['page']}" if s.get("page") else ""
        items.append(f"[{i}] {where}{page}")
    return "📚 " + " · ".join(items)
