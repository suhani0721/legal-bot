"""
The law library and the bot's small database, both stored in Supabase (free Postgres).

Tables (created by supabase_setup.sql):
  law_chunks   - every section of every book, with its embedding
  bot_users    - who uses the bot, their language, whether they entered the access code
  usage_daily  - how many questions each user asked today (for the daily limit)
  feedback     - thumbs up / down
  web_cache    - recent web search results (see web.py)
"""
import logging
import re
import time
from datetime import datetime, timedelta, timezone

from supabase import Client, create_client

from . import config
from .languages import to_ascii_digits

log = logging.getLogger(__name__)
_client: Client | None = None

COLUMNS = "id,book,book_title,act,unit,section,heading,page,content"


def db() -> Client:
    global _client
    if _client is None:
        if not (config.SUPABASE_URL and config.SUPABASE_KEY):
            raise RuntimeError("SUPABASE_URL / SUPABASE_SERVICE_KEY missing in .env")
        _client = create_client(config.SUPABASE_URL, config.SUPABASE_KEY)
    return _client


# ---------------------------------------------------------------- searching

_STOP = {
    "the", "and", "for", "what", "which", "who", "whom", "when", "where", "why", "how", "under", "with",
    "this", "that", "there", "their", "from", "into", "about", "does", "did", "can", "could", "should",
    "would", "will", "shall", "may", "are", "was", "were", "been", "being", "have", "has", "had", "any",
    "all", "not", "but", "you", "your", "please", "tell", "explain", "give", "law", "act", "section",
    "sections", "per", "also", "than", "then", "some", "such", "other", "case", "india", "indian",
}


# Words found in hundreds of sections. They drown out the useful word ("theft" in
# "punishment for theft"), so we drop them whenever the question has better words.
_COMMON_LEGAL = {
    "punishment", "punishments", "punish", "punished", "punishable", "imprisonment", "imprisoned",
    "offence", "offences", "offense", "fine", "fined", "whoever", "person", "persons", "years", "year",
    "term", "extend", "commit", "commits", "committed", "committing", "liable", "provided", "court",
    "accused", "crime", "criminal", "legal", "rule", "rules", "kya", "hai", "ka", "ki", "ke", "mein",
}


def _keywords(text: str) -> list[str]:
    words = re.findall(r"[A-Za-z][A-Za-z\-]{2,}|\d+[A-Za-z]?", text)
    picked: list[str] = []
    for w in words:
        lw = w.lower()
        if lw not in _STOP and lw not in picked:
            picked.append(lw)
    useful = [w for w in picked if w not in _COMMON_LEGAL]
    return (useful or picked)[:12]


def keyword_query(text: str) -> str:
    """'What is the punishment for murder?' -> 'murder' (for Postgres full-text search)."""
    return " or ".join(_keywords(text))


def search(text: str, embedding: list[float], count: int = 8) -> list[dict]:
    """Hybrid search: by meaning (embedding) + by exact words. Best matches first."""
    resp = db().rpc(
        "hybrid_search",
        {"query_text": keyword_query(text), "query_embedding": embedding, "match_count": count},
    ).execute()
    return resp.data or []


def keyword_search(text: str, count: int = 8) -> list[dict]:
    """
    Backup search by words only - free and unlimited, no AI needed.
    Used when Gemini (search by meaning) is unavailable, e.g. its daily free limit is used up.
    Works for questions with English words or section numbers; returns [] for other text.
    """
    words = _keywords(text)
    if not words:
        return []
    # Re-use the same database function with the meaning part switched off (weight 0).
    # It still needs some vector, so we pass a constant one; it does not affect the result.
    resp = db().rpc(
        "hybrid_search",
        {"query_text": " or ".join(words), "query_embedding": [0.01] * config.EMBED_DIM,
         "match_count": min(count * 3, 30), "semantic_weight": 0.0},
    ).execute()
    # Rows with score 0 matched no words (they came only from the switched-off part).
    rows = [row for row in (resp.data or []) if (row.get("score") or 0) > 0]

    # Sections whose HEADING has the search word ("Theft", "Punishment for murder") go first.
    stems = [w[:5] for w in words if w.isalpha() and len(w) >= 4]

    def heading_hits(row: dict) -> int:
        heading = (row.get("heading") or "").lower()
        return 1 if any(s in heading for s in stems) else 0

    rows.sort(key=lambda r: (-heading_hits(r), -(r.get("score") or 0)))
    return rows[:count]


# ---------- "Section 103 BNS", "धारा 302 आईपीसी", "Article 21" -> exact lookup ----------

_SECTION_WORDS = (
    r"sections?|secs?\.?|s\.|u/s\.?|under\s+section|articles?|art\.?|"
    r"धारा|धाराओं|अनुच्छेद|कलम|কলম|ধারা|অনুচ্ছেদ|பிரிவு|கட்டுரை|సెక్షన్|ధార|ఆర్టికల్|ಸೆಕ್ಷನ್|ವಿಭಾಗ|"
    r"വകുപ്പ്|സെക്ഷൻ|કલમ|ਧਾਰਾ|ଧାରା|دفعہ|آرٹیکل"
)
_ARTICLE_WORDS = ("article", "art", "अनुच्छेद", "অনুচ্ছেদ", "ఆర్టికల్", "آرٹیکل")
_REF_RE = re.compile(rf"(?<![A-Za-z])({_SECTION_WORDS})\s*(\d{{1,3}}[A-Za-z]{{0,2}})(?![0-9])", re.IGNORECASE)


def _act_aliases() -> list[tuple[str, str]]:
    """[(alias, short_code), ...] from books/catalog.json, longest alias first."""
    pairs = []
    for info in config.load_catalog().values():
        short = info.get("short")
        if not short:
            continue
        for alias in [short, *info.get("aliases", [])]:
            pairs.append((alias.lower(), short))
    return sorted(set(pairs), key=lambda p: -len(p[0]))


_NEEDS_CAPS = {"it act"}  # aliases that are also ordinary English words when written in lower case


def find_acts(text: str) -> list[str]:
    """Act short codes mentioned in the text, e.g. ['BNS', 'IPC']."""
    low = text.lower()
    taken = [False] * len(low)
    found: list[str] = []
    for alias, short in _act_aliases():
        if alias in _NEEDS_CAPS:  # "IT Act" must be written with a capital IT ("is it act of god" is not it)
            first, rest = alias.split(" ", 1)
            matches = [m for m in re.finditer(rf"(?<![A-Za-z0-9]){first.upper()}\s+(?i:{re.escape(rest)})(?![A-Za-z0-9])", text)]
        elif alias.isascii():
            matches = re.finditer(rf"(?<![a-z0-9]){re.escape(alias)}(?![a-z0-9])", low)
        else:
            matches = re.finditer(re.escape(alias), low)
        for m in matches:
            if any(taken[m.start():m.end()]):
                continue
            for i in range(m.start(), m.end()):
                taken[i] = True
            if short not in found:
                found.append(short)
    return found


def find_section_refs(text: str) -> list[dict]:
    """
    Find section numbers the user named, so we can fetch them exactly.
    'Section 103 of BNS', 'IPC 302', '498A IPC', 'धारा 302', 'Article 21'
      -> [{'section': '103', 'act': 'BNS', 'article': False}, ...]
    """
    text = to_ascii_digits(text)
    low = text.lower()
    acts = find_acts(text)
    refs: list[dict] = []

    def add(section: str, act: str | None, article: bool) -> None:
        ref = {"section": section.upper(), "act": act, "article": article}
        if ref not in refs:
            refs.append(ref)

    # 1) "section 103 (of BNS)", "धारा 302", "article 21"
    for m in _REF_RE.finditer(text):
        word = m.group(1).lower()
        is_article = word.startswith("art") or word in _ARTICLE_WORDS
        tail_acts = find_acts(text[m.end(): m.end() + 40])  # "section 103 of BNS"
        act = tail_acts[0] if tail_acts else (acts[0] if len(acts) == 1 else None)
        add(m.group(2), act, is_article)

    # 2) "IPC 302", "BNS 103(1)", "302 IPC", "420 of the IPC"
    for alias, short in _act_aliases():
        a = re.escape(alias)
        for m in re.finditer(rf"(?<![a-z0-9]){a}\s*,?\s*(\d{{1,3}}[a-z]{{0,2}})(?![0-9])", low):
            add(m.group(1), short, False)
        for m in re.finditer(rf"(?<![0-9a-z])(\d{{1,3}}[a-z]{{0,2}})\s*(?:of\s+(?:the\s+)?)?{a}(?![a-z0-9])", low):
            add(m.group(1), short, False)
    return refs[:4]


_LOADED: tuple[float, set[str]] = (0.0, set())


def loaded_acts() -> set[str]:
    """Short codes of the Acts that are in the database, e.g. {'BNS'} (checked every 10 minutes)."""
    global _LOADED
    if time.time() - _LOADED[0] < 600:
        return _LOADED[1]
    try:
        # Every Act has a section (or article) 1, so one small query lists them all.
        rows = db().table("law_chunks").select("act").eq("section", "1").limit(500).execute().data or []
        _LOADED = (time.time(), {r["act"] for r in rows})
    except Exception as exc:  # noqa: BLE001 - unknown: assume nothing is missing
        log.warning("Could not list loaded Acts: %s", exc)
        return set()
    return _LOADED[1]


def section_pieces(keys: list[tuple]) -> dict[tuple, list[dict]]:
    """[(book, unit, section), ...] -> every stored piece of each section, in order (one database call)."""
    if not keys:
        return {}
    resp = (db().table("law_chunks").select(COLUMNS)
            .in_("book", sorted({k[0] for k in keys}))
            .in_("section", sorted({k[2] for k in keys}))
            .order("id").limit(200).execute())
    wanted = set(keys)
    out: dict[tuple, list[dict]] = {}
    for row in resp.data or []:
        key = (row.get("book"), row.get("unit"), row.get("section"))
        if key in wanted:
            out.setdefault(key, []).append(row)
    return out


def lookup_sections(refs: list[dict]) -> list[dict]:
    """Fetch the exact sections the user named."""
    rows: list[dict] = []
    for ref in refs:
        try:
            q = db().table("law_chunks").select(COLUMNS).eq("section", ref["section"])
            if ref.get("act"):
                q = q.eq("act", ref["act"])
            elif ref.get("article"):
                q = q.eq("unit", "Article")
            resp = q.order("id").limit(3 if ref.get("act") else 4).execute()
            rows.extend(resp.data or [])
        except Exception as exc:  # noqa: BLE001 - a failed lookup should not stop the answer
            log.warning("Section lookup failed for %s: %s", ref, exc)
    return rows


# ---------------------------------------------------------------- users & limits

def get_user(tg_id: int) -> dict | None:
    resp = db().table("bot_users").select("*").eq("tg_id", tg_id).limit(1).execute()
    return (resp.data or [None])[0]


def save_user(tg_id: int, **fields) -> None:
    """Create the user, or update only the fields given (name, language, is_allowed)."""
    row = {"tg_id": tg_id, "last_seen": datetime.now(timezone.utc).isoformat(), **fields}
    db().table("bot_users").upsert(row, on_conflict="tg_id").execute()


def count_question(tg_id: int) -> int:
    """Add one question to today's count and return the new total."""
    resp = db().rpc("bump_usage", {"p_tg_id": tg_id}).execute()
    return int(resp.data or 0)


def web_questions_today() -> int:
    """Questions asked today on the web chat (its visitors have negative ids)."""
    today = datetime.now(timezone(timedelta(hours=5, minutes=30))).date().isoformat()  # India time
    rows = db().table("usage_daily").select("questions").eq("day", today).lt("tg_id", 0).execute().data
    return sum(r["questions"] for r in rows or [])


def save_feedback(tg_id: int, rating: int, question: str, answer: str) -> None:
    db().table("feedback").insert(
        {"tg_id": tg_id, "rating": rating, "question": question[:4000], "answer": answer[:8000]}
    ).execute()


def stats() -> dict:
    users = db().table("bot_users").select("tg_id", count="exact").limit(1).execute().count
    today = db().rpc("usage_today").execute().data
    chunks = db().table("law_chunks").select("id", count="exact").limit(1).execute().count
    return {"users": users or 0, "questions_today": today or 0, "library_chunks": chunks or 0}


def ping() -> bool:
    """Tiny query used by /health so Supabase sees activity and does not pause the project."""
    try:
        db().table("law_chunks").select("id").limit(1).execute()
        return True
    except Exception as exc:  # noqa: BLE001
        log.warning("Supabase ping failed: %s", exc)
        return False
