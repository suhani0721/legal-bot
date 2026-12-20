"""
The brain of the bot: question in -> answer out.

  1. work out the language
  2. decide where to look (route):
       "general" - not a legal question (greetings, everyday questions): a short general answer
       "books"   - search the law books; answer ONLY from the sections found
       "web"     - case law, recent changes, Acts not loaded, or the books had nothing:
                   search trusted legal websites (plus the books) and answer only from those
  3. check the answer automatically against the sources (checker.py) and mark what isn't there
"""
import html
import json
import logging
import re
from dataclasses import dataclass, field

from . import ai, checker, config, library, web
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
    route: str = "books"   # "books", "web" or "general"
    problems: list[str] = field(default_factory=list)  # what the fact-checker could not confirm

    @property
    def label(self) -> str:
        """One line telling the advocate where this answer comes from."""
        if self.route == "general":
            return "💬 General answer - not from law books or legal sources"
        kinds = {"web" if s.get("kind") == "web" else "book" for s in self.cited}
        if kinds == {"web", "book"}:
            return "🌐📚 From trusted legal websites and your law books"
        if "web" in kinds:
            return "🌐 From trusted legal websites"
        if "book" in kinds:
            return "📚 From your law books"
        return "🔎 Searched the law books" + (" and the web" if self.route == "web" else "")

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
4. {not_covered} Never invent section numbers, punishments, case names or citations.
5. Write the whole answer in {language}. Keep Act names, section numbers and key legal terms in English inside brackets, for example "धारा 103 (Section 103, BNS)".
6. Format for a phone screen:
   **Short answer** - 1-2 lines.
   **Relevant law** - bullet points ("- ") with citations.
   **Explanation** - short paragraphs in simple words, only what the extracts say (including any procedure, time limit, court or bail rule they contain). When you mention a list again, say "the grounds listed above" instead of summing it up in your own words.
   Use **bold** only for these headings. No tables. Do not add other headings or general advice.
7. Where it matters, mention that from 1 July 2024 the IPC was replaced by the BNS, the CrPC by the BNSS and the Indian Evidence Act by the BSA, and say which law the extract belongs to.
8. Keep it under 350 words unless the advocate asks for detail.
"""

# Rule 4 of SYSTEM_PROMPT: with web search on, the bot searches the web when the books don't cover it.
NOT_COVERED_WEB = ("If NONE of the extracts is relevant to the question (for example it asks about case law, a "
                   "recent change or an Act that is not in the extracts), reply with only the word NOT_IN_BOOKS.")
NOT_COVERED_PLAIN = ("If the extracts do not contain the answer, say plainly that the loaded law books do not cover "
                     "it and suggest what the advocate should look up.")

WEB_PROMPT = """You are "{bot}", a careful legal research assistant for advocates in India.

The numbered SOURCES below are of two kinds:
- LAW BOOK: the official text of an Act.
- WEB PAGE: a page found by a web search, marked [official] (government or court website),
  [full text] (Indian Kanoon) or [secondary] (news, blogs, articles).

RULES
1. Answer ONLY from the SOURCES and, if given, the USER'S DOCUMENT. Do not use memory or general knowledge.
2. Cite the source number after every point, like [1] or [2][3]. Cite only sources you actually used; ignore sources that are not relevant.
3. Prefer LAW BOOK and [official] sources, then [full text], then [secondary]. If a point comes only from a [secondary] source, say so (for example "as reported by LiveLaw [3]"). If sources disagree, say so.
4. Mention a judgment, case name or law-report citation ONLY if it appears in the sources, written exactly as there. Never add cases or citations from memory.
5. Be exact:
   - Quote only words that appear in the sources, exactly, in English inside quotes. A source may be cut ("…"): never complete it or join pieces into a new sentence.
   - Keep the law's own words ("shall", "may", "liable to fine", "may extend to"); never make them stronger or weaker, and never call something "mandatory" or "discretionary" unless the source uses that word.
   - When a provision lists grounds, conditions or punishments, give the list completely and exactly as written.
6. If the sources do not answer the question, say plainly that you could not find it in reliable sources and suggest what the advocate should look up. Never guess.
7. Write the whole answer in {language}. Keep Act names, section numbers, case names and key legal terms in English.
8. Format for a phone screen:
   **Short answer** - 1-2 lines.
   **Relevant law and cases** - bullet points ("- ") with citations. (If the question is not about law, call this **Details**.)
   **Explanation** - short paragraphs in simple words, only what the sources say.
   Use **bold** only for these headings. No tables. Do not add other headings or general advice.
9. If a source relies on the IPC, the CrPC or the Indian Evidence Act, say that from 1 July 2024 they were replaced by the BNS, the BNSS and the BSA (the old Acts still apply to earlier cases). Give a new section number only if a source gives it.
10. Keep it under 350 words unless the advocate asks for detail.
"""

GENERAL_PROMPT = """You are "{bot}", a friendly assistant for advocates in India.
This message is not a question about a specific law, so answer it helpfully from general knowledge.
- Write in {language}, in simple words, under 200 words. No headings needed.
- Do not state what any law, section, punishment or court judgment says. If the advocate needs that,
  ask them to send it as a legal question (for example "What does Section 318 BNS say?").
- If it needs today's news or live data, say you cannot check that.
- For greetings or thanks, reply in one or two friendly lines and say what you can help with."""

NOT_FOUND = ("I could not find this in the loaded law books, and searching legal websites did not work "
             "right now. Please try again in a few minutes, or ask about a specific section (e.g. \"Section 318 BNS\").")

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
        n = s.get("n", i)
        if s.get("kind") == "web":
            parts.append(f"[{n}] WEB PAGE [{s.get('trust')}] {s.get('title')} ({s.get('domain')})\n{s.get('content') or ''}")
            continue
        label = f"{s.get('act')} {s.get('unit', 'Section')} {s.get('section') or ''}".strip()
        heading = f": {s['heading']}" if s.get("heading") else ""
        page = f", page {s['page']}" if s.get("page") else ""
        content = s.get("content") or ""
        parts.append(f"[{n}] LAW BOOK {label}{heading} (from {s.get('book_title')}{page})\n{content}")
    return "\n\n".join(parts) if parts else "(no sources found)"


# ---------------------------------------------------------------- where to look (route)

# A case name: "Arnesh Kumar v. State of Bihar", "Maneka Gandhi vs Union of India", "arnesh kumar vs state"
_CASE_NAME = re.compile(
    r"[A-Z][a-z]+\s+[A-Z][a-z]+(?:\s+[A-Z][a-z.]+)*\s+(?:v\.?|vs\.?|versus)\s+(?:the\s+)?[A-Z][a-z]+\s+[A-Z(]"
    r"|[A-Z][a-z]+(?:\s+[A-Z][a-z.]+)*\s+(?:v\.?|vs\.?|versus)\s+(?:the\s+)?(?:State|Union|Govt|Government)\b"
    r"|\b[a-z]+\s+(?:v\.?|vs\.?|versus)\s+(?:the\s+)?(?:state|union|govt|government)\b"
)
# Words that ask for judgments / case law
_CASE_WORDS = re.compile(
    r"judge?ments?|case\s*laws?|precedents?|rulings?|landmark|supreme\s+court|high\s+court|\bSC\b|\bHC\b"
    r"|\bSCC\b|\bAIR\s+\d|\bINSC\b|\bheld\b|overrul|फैसल|निर्णय|सुप्रीम कोर्ट|उच्चतम न्यायालय|उच्च न्यायालय"
    r"|हाई कोर्ट|\bfaisl", re.I)
# Words that ask for something recent
_RECENT_WORDS = re.compile(
    r"\b(?:latest|recent(?:ly)?|amend(?:ed|ment|ments)|notification|notified|circular|gazette|ordinance|news"
    r"|this\s+year|202[5-9])\b|ताज़ा|ताजा|संशोधन|अधिसूचना|नवीनतम|haal\s+hi", re.I)
# Words that show a question is about law (English, Hindi, Hinglish)
_LEGAL_WORDS = re.compile(
    r"\b(?:laws?|legal|illegal|legally|acts?|sections?|sec|articles?|clause|court|judge|justice|advocates?|lawyers?"
    r"|police|fir|complaint|case|bail|arrest\w*|custody|remand|warrant|summons|petition|appeal|writ|plaint|suit"
    r"|decree|injunction|evidence|witness|trial|charge\s*sheet|chargesheet|offen[cs]es?|crimes?|criminal"
    r"|punish\w*|sentence|jail|prison|penalty|compensation|damages|right\s+to|rights\s+of|constitution\w*"
    r"|property|land|rent|tenant|landlord|lease|deed|inherit\w*|succession|divorce|marriage|maintenance"
    r"|alimony|dowry|adoption|domestic\s+violence|harass\w*|cheat\w*|fraud|theft|murder|assault|rape"
    r"|defamation|cheque|loan|contract|agreement|consumer|refund|employer|salary|wages|gratuity|tax|gst|rti"
    r"|cyber\w*|copyright|trademark|patent|arbitration|limitation|affidavit|surety|accused|victim|prosecution"
    r"|magistrate|tribunal|ipc|crpc|cpc|bns|bnss|bsa|pocso|ndps|kanoon|qanoon|dhara|adalat|jamanat|zamanat"
    r"|giraftar\w*|mukadma|mukadama|saza|saja|apradh|jurmana|sampatti|zameen|jameen|kiraya|talaq|talak|dahej"
    r"|adhikar|shikayat|gawah|sabut|dhokha|chori|hatya)\b"
    r"|कानून|क़ानून|धारा|अनुच्छेद|अदालत|न्यायालय|कोर्ट|जज|वकील|पुलिस|एफआईआर|शिकायत|जमानत|ज़मानत|गिरफ्त|गिरफ़्त"
    r"|मुकदम|मुक़दम|केस|सजा|सज़ा|अपराध|जुर्माना|संपत्ति|ज़मीन|जमीन|किराय|तलाक|विवाह|दहेज|अधिकार|नोटिस|याचिका"
    r"|अपील|गवाह|सबूत|धोखा|चोरी|हत्या", re.I)
_GREETING = re.compile(
    r"^(?:hi+|hello|hey|namaste|namaskar|thanks?(?:\s+you)?|thank\s+you|ok(?:ay)?|good\s+(?:morning|afternoon|evening|night)"
    r"|bye|who\s+are\s+you|नमस्ते|नमस्कार|धन्यवाद|शुक्रिया)\b[\s!.?🙏]*$", re.I)


def quick_route(question: str) -> str | None:
    """'general' for questions that are clearly not about law (no book search needed), else None."""
    q = question.strip()
    if _GREETING.match(q):
        return "general"
    legal = (_LEGAL_WORDS.search(q) or _CASE_NAME.search(q) or library.find_acts(q)
             or library.find_section_refs(q))
    if legal:
        return None
    if detect_language(q) not in ("en", "hi", "hinglish"):
        return None  # our word lists cover English, Hindi and Hinglish only - treat others as legal
    if config.WEB_SEARCH and _RECENT_WORDS.search(q):
        return "web"
    return "general"


def choose_route(question: str, book_sources: list[dict]) -> str:
    """'books' or 'web' for a legal question."""
    if not config.WEB_SEARCH:
        return "books"
    if _CASE_NAME.search(question) or _CASE_WORDS.search(question) or _RECENT_WORDS.search(question):
        return "web"
    loaded = library.loaded_acts()
    if loaded and any(act not in loaded for act in library.find_acts(question)):
        return "web"  # asks about an Act we have not loaded (e.g. IPC, NI Act)
    constitution = {(i.get("short") or "") for i in config.load_catalog().values() if i.get("unit") == "Article"}
    if loaded and not (constitution & loaded) and any(r["article"] for r in library.find_section_refs(question)):
        return "web"  # "Article 21" but the Constitution is not loaded
    return "books" if book_sources else "web"


# ---------------------------------------------------------------- answering

def _number(sources: list[dict]) -> list[dict]:
    """Number each source, so [n] in the answer still matches after we drop the uncited ones."""
    return [{**s, "n": i} for i, s in enumerate(sources, 1)]


def _fix_citations(text: str) -> str:
    text = re.sub(r"【\s*(\d{1,2})\s*†[^】]*】", r"[\1]", text)  # Groq's browsing style 【1†L11-L14】 -> [1]
    text = re.sub(r"【\s*([\d,\s\-–]+?)\s*】", r"[\1]", text)  # some models cite as 【3】 - show it as [3]
    return re.sub(r"\[([^\]\sA-Za-z0-9]{1,2})\]", lambda m: f"[{to_ascii_digits(m.group(1))}]", text)  # [१]


def _write(system: str, sources: list[dict], question: str, lang: str, *, history: list[Turn] | None,
           doc_text: str | None, private: bool) -> tuple[str, str]:
    prompt_parts = []
    if history:
        convo = "\n".join(f"Q: {t.question}\nA: {t.answer[:500]}" for t in history[-2:])
        prompt_parts.append(f"EARLIER IN THIS CHAT (for context only):\n{convo}")
    if doc_text:
        prompt_parts.append(f'USER\'S DOCUMENT (may be partial):\n"""\n{doc_text[:MAX_DOC_IN_PROMPT]}\n"""')
    title = "SOURCES" if any(s.get("kind") == "web" for s in sources) else "LAW EXTRACTS"
    prompt_parts.append(f"{title}:\n{_extracts(sources)}")
    prompt_parts.append(f"ADVOCATE'S QUESTION:\n{question}\n\n(Answer in {lang_name(lang)}.)")
    text, model = ai.chat(system, "\n\n".join(prompt_parts), private=private, temperature=0.1)
    return _fix_citations(text), model


def _books_for_web(book_sources: list[dict], budget: int = 4500) -> list[dict]:
    """A few book sections to go with web pages (smaller budget, so the prompt stays within free limits)."""
    out = []
    for s in book_sources[:3]:
        if budget < 400:
            break
        content = _fit(s.get("content") or "", budget)
        out.append({**s, "content": content})
        budget -= len(content)
    return out


def _done(question: str, text: str, lang: str, sources: list[dict], model: str, private: bool,
          route: str) -> Answer:
    acts = {(info.get("short") or "") for info in config.load_catalog().values()}
    checked = checker.check(text, sources, acts=acts)
    if checked.problems:
        log.info("Fact-check: %s", "; ".join(checked.problems))
    log.info("Answered with %s via %s using %d sources (lang=%s)", model, route, len(sources), lang)
    return Answer(question=question, text=checked.text, language=lang, sources=sources, model=model,
                  private=private, route=route, problems=checked.problems)


def answer(question: str, *, preference: str = "auto", lang_hint: str | None = None,
           doc_text: str | None = None, history: list[Turn] | None = None, progress=None) -> Answer:
    """
    Answer one question. Raises ai.AIUnavailable if every AI model is busy/out of quota.
    progress(text) is called with short status messages ("Searching legal websites...") if given.
    """
    say = progress or (lambda _text: None)
    question = (question or "").strip() or DEFAULT_DOC_QUESTION
    lang_source = question if question != DEFAULT_DOC_QUESTION else (doc_text or "")[:1500]
    lang = pick_language(lang_source, preference, lang_hint)
    private = bool(doc_text)
    bot, language = config.BOT_NAME, lang_name(lang)

    # 1) Not a legal question at all? Answer briefly, no searching.
    first = None if doc_text else quick_route(question)
    if first == "general":
        text, model = ai.chat(GENERAL_PROMPT.format(bot=bot, language=language),
                              question, private=private, max_tokens=900, temperature=0.3)
        log.info("Answered with %s via general (lang=%s)", model, lang)
        return Answer(question=question, text=text, language=lang, model=model, private=private, route="general")

    # 2) What to search for. Short follow-ups ("and the punishment?") include the previous question.
    search_text = question
    if history and len(question) < 80:
        search_text = f"{history[-1].question} {question}"
    web_query = search_text
    if doc_text:
        try:
            topics, _ = ai.chat(DOC_TOPICS_PROMPT, doc_text[:4000], private=True,
                                max_tokens=120, models=[config.GROQ_SMALL_MODEL])
            search_text = f"{topics} {question if question != DEFAULT_DOC_QUESTION else ''}"
            web_query = topics  # web search gets only the de-identified topics, never the document
        except ai.AIUnavailable as exc:
            log.warning("Could not get topics from the document: %s", exc)
            web_query = ""
    exact_text = question + (" " + doc_text[:3000] if doc_text else "")
    book_sources = find_law(search_text, exact_text) if first != "web" else []

    route = first or choose_route(question, book_sources)
    write = dict(history=history, doc_text=doc_text, private=private)

    # 3) The law books.
    if route == "books":
        sources = _number(book_sources)
        system = SYSTEM_PROMPT.format(bot=bot, language=language,
                                      not_covered=NOT_COVERED_WEB if config.WEB_SEARCH else NOT_COVERED_PLAIN)
        text, model = _write(system, sources, question, lang, **write)
        if "NOT_IN_BOOKS" not in text:
            return _done(question, text, lang, sources, model, private, "books")
        log.info("The books don't cover this - searching the web")
        book_sources = []  # the AI found them not relevant

    # 4) Trusted legal websites (+ any relevant book sections).
    say("🌐 Searching trusted legal websites...")
    pages = web.search(web_query) if web_query.strip() else []
    if not pages:
        if not book_sources:
            return Answer(question=question, text=NOT_FOUND, language=lang, private=private, route="web")
        sources = _number(book_sources)  # web search failed: answer from the books if they cover it
        system = SYSTEM_PROMPT.format(bot=bot, language=language, not_covered=NOT_COVERED_WEB)
        text, model = _write(system, sources, question, lang, **write)
        if "NOT_IN_BOOKS" in text:
            return Answer(question=question, text=NOT_FOUND, language=lang, model=model, private=private, route="web")
        return _done(question, text, lang, sources, model, private, "books")

    sources = _number(_books_for_web(book_sources) + pages)
    say("✍️ Writing the answer from the sources found...")
    text, model = _write(WEB_PROMPT.format(bot=bot, language=language), sources, question, lang, **write)
    return _done(question, text, lang, sources, model, private, "web")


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


_TRUST_MARK = {"official": "✅ official", "full text": "✅ full text", "secondary": "📰 secondary"}


def _book_item(s: dict, i: int) -> str:
    unit = "Art." if s.get("unit") == "Article" else "s." if s.get("unit") == "Section" else ""
    where = f"{s.get('act')} {unit}{s.get('section')}" if s.get("section") else f"{s.get('act')}"
    page = f", p.{s['page']}" if s.get("page") else ""
    return f"[{s.get('n', i)}] {where}{page}"


def sources_footer(sources: list[dict]) -> str:
    """Plain-text list of the sources (book sections on one line, each web page on its own line)."""
    if not sources:
        return ""
    lines = []
    books = [(i, s) for i, s in enumerate(sources, 1) if s.get("kind") != "web"]
    if books:
        lines.append("📚 " + " · ".join(_book_item(s, i) for i, s in books))
    for i, s in enumerate(sources, 1):
        if s.get("kind") == "web":
            lines.append(f"🌐 [{s.get('n', i)}] {s.get('domain')} ({_TRUST_MARK.get(s.get('trust'), '')}) - "
                         f"{s.get('title')} - {s.get('url')}")
    return "\n".join(lines)


def sources_footer_html(sources: list[dict]) -> str:
    """The same list for Telegram, with clickable links."""
    if not sources:
        return ""
    lines = []
    books = [(i, s) for i, s in enumerate(sources, 1) if s.get("kind") != "web"]
    if books:
        lines.append(html.escape("📚 " + " · ".join(_book_item(s, i) for i, s in books)))
    for i, s in enumerate(sources, 1):
        if s.get("kind") == "web":
            url = html.escape(s.get("url") or "", quote=True)
            lines.append(f"🌐 [{s.get('n', i)}] <a href=\"{url}\">{html.escape(s.get('domain') or 'link')}</a> "
                         f"{html.escape(_TRUST_MARK.get(s.get('trust'), ''))} - {html.escape((s.get('title') or '')[:90])}")
    return "\n".join(lines)
