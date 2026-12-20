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
from .languages import LANGUAGES, detect_language, name as lang_name, to_ascii_digits

log = logging.getLogger(__name__)

MAX_SOURCES = 7
MAX_SECTION_CHARS = 3200  # one whole section sent to the AI (long ones lose their illustrations first)
MAX_EXTRACT_CHARS = 9800  # all law extracts together (keeps us inside Groq's free token limits)
MAX_DOC_IN_PROMPT = 5000  # characters of the user's own document sent to the AI


@dataclass
class Answer:
    question: str
    text: str
    language: str
    sources: list[dict] = field(default_factory=list)
    model: str = ""
    private: bool = False  # True when the user's own document was used

    @property
    def cited(self) -> list[dict]:
        """Only the sources the answer actually cites ([1], [2][3], [१] ...). Each keeps its number "n"."""
        numbers = cited_numbers(self.text)
        return [s for i, s in enumerate(self.sources, 1) if s.get("n", i) in numbers]


_CITE = re.compile(r"\[(\d{1,2}(?:\s*[,\-–]\s*\d{1,2})*)\]")


def cited_numbers(text: str) -> set[int]:
    """'... [1] and [2][4], also [5-6]' -> {1, 2, 4, 5, 6}. Works with Indian-script digits too."""
    found: set[int] = set()
    for group in _CITE.findall(to_ascii_digits(text or "")):
        for part in group.split(","):
            ends = [int(x) for x in re.split(r"\s*[\-–]\s*", part.strip()) if x]
            if len(ends) == 2 and 0 < ends[1] - ends[0] < 10:
                found.update(range(ends[0], ends[1] + 1))
            else:
                found.update(ends)
    return found


@dataclass
class Turn:
    question: str
    answer: str


SYSTEM_PROMPT = """You are "{bot}", a careful legal research assistant for advocates in India.

RULES
1. Answer ONLY from the numbered LAW EXTRACTS below and, if given, the USER'S DOCUMENT. Do not use memory, general legal knowledge, court practice or case law.
2. Cite the extract number after every legal point, like [1] or [2][3]. Cite only extracts you actually used; ignore extracts that are not relevant to the question.
3. Be exact:
   - When a section lists grounds, conditions, exceptions or punishments, give the list completely and exactly as written. Do not add, drop, merge or swap items (for example, do not add "religion" if the text says "personal belief").
   - If you translate such a list into {language}, translate every item one-for-one and put the Act's English word in brackets after it, for example "samuday (community)".
   - Keep the Act's own words for what the law requires, in English inside quotes, for example "shall also be liable to fine", "may extend to seven years". Never make them stronger or weaker (do not call something "mandatory" if the text says "liable to", or "may" if it says "shall").
   - Quote only words that appear in the extracts, exactly. An extract may be cut short ("…[rest of the section cut]"): never complete it or join pieces into a new sentence.
   - If a section has different punishments in different sub-sections, give every one of them with its sub-section number, e.g. "318(2)", "318(3)", "318(4)".
   - Never call a punishment or fine "mandatory", "compulsory", "anivarya", "discretionary" or similar unless the extract itself uses that word.
   - If the extracts do not answer something, say so instead of guessing.
4. If the extracts do not contain the answer, say plainly that the loaded law books do not cover it and suggest what the advocate should look up. Never invent section numbers, punishments, case names or citations.
5. Write the whole answer in {language}. Keep Act names, section numbers and key legal terms in English inside brackets, for example "धारा 103 (Section 103, BNS)".
6. Format for a phone screen:
   **Short answer** - 1-2 lines.
   **Relevant law** - bullet points ("- ") with citations.
   **Explanation** - short paragraphs in simple words, only what the extracts say (including any procedure, time limit, court or bail rule they contain). When you mention a list again, say "the grounds listed above" instead of summing it up in your own words.
   Use **bold** only for these headings. No tables. Do not add other headings or general advice.
7. Where it matters, mention that from 1 July 2024 the IPC was replaced by the BNS, the CrPC by the BNSS and the Indian Evidence Act by the BSA, and say which law the extract belongs to.
8. Keep it under 350 words unless the advocate asks for detail.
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
    return _whole_sections(_dedupe(exact + hits))


# ---------------------------------------------------------------- whole sections

# Long sections are stored in pieces ("BNS Section 318 - Cheating (part 2 of 3)"). If the AI sees
# only one piece it can miss a sub-section or guess the rest, so we join the pieces back together.
_PART_LABEL = re.compile(r"^[^\n]*\(part \d+ of \d+\)[ \t]*\n")
_ILLUSTRATIONS = re.compile(r"\n[ \t]*Illustrations?\.?[ \t]*\n.*?(?=\n[ \t]*(?:\(\d+[A-Z]?\)|Explanation)|\Z)", re.S)


def _join_pieces(texts: list[str]) -> str:
    """Join pieces in order. Each piece repeats the end of the one before it (overlap), so cut that out."""
    out = texts[0]
    for text in texts[1:]:
        text = _PART_LABEL.sub("", text, count=1)
        overlap = next((k for k in range(min(len(out), len(text), 400), 20, -1) if out.endswith(text[:k])), 0)
        out += text[overlap:] if overlap else "\n" + text
    return re.sub(r"\(part 1 of \d+\)", "", out, count=1)


def _fit(text: str, limit: int) -> str:
    """Shorten a section to fit: drop the illustrations first, then cut the end."""
    if len(text) > limit:
        text = _ILLUSTRATIONS.sub("\n[illustrations left out]", text)
    if len(text) > limit:
        text = text[:limit].rstrip() + " …[rest of the section cut]"
    return text


def _whole_sections(rows: list[dict]) -> list[dict]:
    """Best matches (in order) -> one source per section, with all its pieces, within the size budget."""
    keys: list[tuple] = []
    for r in rows:
        key = (r.get("book"), r.get("unit"), r.get("section"))
        if key not in keys:
            keys.append(key)
    keys = keys[:MAX_SOURCES]

    pieces: dict[tuple, list[dict]] = {}
    try:
        pieces = library.section_pieces([k for k in keys if k[2]])
    except Exception as exc:  # noqa: BLE001 - fall back to the pieces search found
        log.warning("Could not fetch whole sections: %s", exc)

    sources, budget = [], MAX_EXTRACT_CHARS
    for key in keys:
        if budget < 400:
            break
        parts = pieces.get(key) or [r for r in rows if (r.get("book"), r.get("unit"), r.get("section")) == key]
        content = _fit(_join_pieces([p.get("content") or "" for p in parts]), min(MAX_SECTION_CHARS, budget))
        sources.append({**parts[0], "content": content})
        budget -= len(content)
    return sources


def _extracts(sources: list[dict]) -> str:
    parts = []
    for i, s in enumerate(sources, 1):
        label = f"{s.get('act')} {s.get('unit', 'Section')} {s.get('section') or ''}".strip()
        heading = f": {s['heading']}" if s.get("heading") else ""
        page = f", page {s['page']}" if s.get("page") else ""
        content = s.get("content") or ""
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
    # Number each source, so [n] in the answer still matches after we drop the uncited ones.
    sources = [{**s, "n": i} for i, s in enumerate(find_law(search_text, exact_text), 1)]

    prompt_parts = []
    if history:
        convo = "\n".join(f"Q: {t.question}\nA: {t.answer[:500]}" for t in history[-2:])
        prompt_parts.append(f"EARLIER IN THIS CHAT (for context only):\n{convo}")
    if doc_text:
        prompt_parts.append(f'USER\'S DOCUMENT (may be partial):\n"""\n{doc_text[:MAX_DOC_IN_PROMPT]}\n"""')
    prompt_parts.append(f"LAW EXTRACTS:\n{_extracts(sources)}")
    prompt_parts.append(f"ADVOCATE'S QUESTION:\n{question}\n\n(Answer in {lang_name(lang)}.)")

    system = SYSTEM_PROMPT.format(bot=config.BOT_NAME, language=lang_name(lang))
    text, model = ai.chat(system, "\n\n".join(prompt_parts), private=private, temperature=0.1)
    text = re.sub(r"【\s*([\d,\s\-–]+?)\s*】", r"[\1]", text)  # some models cite as 【3】 - show it as [3]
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
        items.append(f"[{s.get('n', i)}] {where}{page}")
    return "📚 " + " · ".join(items)
