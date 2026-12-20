"""
Searching trusted legal websites, for questions the law books don't cover
(case law, recent changes, Acts that are not loaded yet).

How it works:
  1. Tavily (free: 1,000 searches a month, if you add a key) or Groq's free built-in browser
     search finds pages; we keep the text of the best 2-3, so the answer can quote them exactly
     and the fact-checker can compare the answer against the same text.
  2. If one search is busy or out of quota, the other one is tried (order: WEB_SEARCH_ORDER).
  3. Results are saved in Supabase for a few days, so a repeated question is
     answered without searching again (faster, and saves the free limits).

Official sites (*.gov.in, *.nic.in) come first, then Indian Kanoon (full text of
judgments and Acts), then legal news and articles, which are marked "secondary".
"""
import hashlib
import json
import logging
import re
from datetime import date, datetime, timedelta, timezone
from urllib.parse import urlparse

import httpx

from . import ai, config, library

log = logging.getLogger(__name__)

MAX_PAGES = 3
PAGE_CHARS = 2400  # text kept from each page (the parts that match the question best)

TRUSTED_DOMAINS = [
    "indiankanoon.org", "sci.gov.in", "indiacode.nic.in", "egazette.gov.in", "legislative.gov.in",
    "lawmin.gov.in", "ecourts.gov.in", "nic.in", "gov.in",
    "livelaw.in", "barandbench.com", "scobserver.in", "prsindia.org",
]

SEARCH_PROMPT = """You find sources for a legal research assistant for advocates in India. Today is {today}.
1. Search the web in ENGLISH (translate the question first if needed). Make 1 to 3 short, focused searches.
2. Prefer official and full-text sources: indiankanoon.org, sci.gov.in, indiacode.nic.in, High Court
   websites (*.nic.in, *.gov.in), egazette.gov.in, legislative.gov.in. Then reputed legal news:
   livelaw.in, barandbench.com, scobserver.in.
3. Open the 2 most relevant and most authoritative results (for a section of an Act, a page with the
   full text of that section). If a page opens with almost no text, open the next best result instead.
4. Then reply with only the word DONE."""


# ---------------------------------------------------------------- how much to trust a site

def domain_of(url: str) -> str:
    host = (urlparse(url).hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


def trust_of(url: str) -> str:
    """'official' (government / court site), 'full text' (Indian Kanoon) or 'secondary' (news, blogs)."""
    host = domain_of(url)
    if host.endswith((".gov.in", ".nic.in")) or host in ("gov.in", "nic.in"):
        return "official"
    if host.endswith("indiankanoon.org"):
        return "full text"
    return "secondary"


_TRUST_ORDER = {"official": 0, "full text": 1, "secondary": 2}


# ---------------------------------------------------------------- cleaning page text

def _clean(raw: str) -> str:
    """Groq's page text -> plain text (drop line numbers, link markers and markdown escapes)."""
    lines = [re.sub(r"^L\d+:\s?", "", ln) for ln in (raw or "").splitlines()]
    text = "\n".join(ln for ln in lines if not ln.startswith("URL:") and not re.match(r"^https?://\S+$", ln))
    text = re.sub(r"【\d+†([^†】]*)†[^】]*】", r"\1", text)  # 【0†title†site】 -> title
    text = re.sub(r"\\([\\\[\]\-*_#().!>+`{}|])", r"\1", text)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n[ \t]*\n(?:[ \t]*\n)+", "\n\n", text)
    return text.strip()


_STOP = library._STOP | {"india", "indian", "court", "case", "cases", "state", "what", "held", "under"}


def _terms(*texts: str) -> list[str]:
    words: list[str] = []
    for text in texts:
        for w in re.findall(r"[A-Za-z][A-Za-z\-]{2,}|\d+[A-Za-z]?", text or ""):
            w = w.lower()
            if w not in _STOP and w not in words:
                words.append(w)
    return words[:25]


def best_passages(text: str, terms: list[str], limit: int = PAGE_CHARS) -> str:
    """Keep the parts of a long page that mention the question's words most (in page order)."""
    if len(text) <= limit:
        return text
    chunks: list[str] = []
    current = ""
    for para in re.split(r"\n\s*\n", text):
        para = para.strip()
        while len(para) > 900:  # very long paragraph: cut at a sentence end
            cut = para.rfind(". ", 300, 800)
            cut = cut + 1 if cut > 0 else 800
            chunks.append(para[:cut].strip())
            para = para[cut:].strip()
        if not para:
            continue
        if len(current) + len(para) < 600:
            current = f"{current}\n{para}".strip()
        else:
            if current:
                chunks.append(current)
            current = para
    if current:
        chunks.append(current)

    # Match word beginnings, so "punishment" also finds "punished" and "arrested" finds "arrest".
    stems = {t if len(t) <= 5 or t.isdigit() else t[:5] for t in terms}

    def score(i: int) -> float:
        low = chunks[i].lower()
        hits = sum(min(low.count(t), 3) for t in stems)  # many different words beat one repeated word
        return hits + (2 if i == 0 else 0)  # the top of a page names the case / Act, date and citation

    picked: set[int] = set()
    used = 0
    for i in sorted(range(len(chunks)), key=lambda i: -score(i)):
        if score(i) <= 0 and picked:
            break
        if used + len(chunks[i]) > limit:
            continue
        picked.add(i)
        used += len(chunks[i]) + 3
    return "\n…\n".join(chunks[i] for i in sorted(picked)) or text[:limit]


# ---------------------------------------------------------------- 1) Groq browser search

ONE_PAGE = ("\nIMPORTANT: open only ONE result - a short page about the specific section, article or case. "
            "Do not open long documents such as the full text of a whole Act or of the Constitution.")


def _groq_search(question: str) -> list[dict]:
    errors = []
    tries = [(m, "") for m in config.GROQ_SEARCH_MODELS]
    for model, extra in tries:
        try:
            resp = ai.groq().chat.completions.create(
                model=model,
                messages=[{"role": "system", "content": SEARCH_PROMPT.format(today=date.today().isoformat()) + extra},
                          {"role": "user", "content": question[:1500]}],
                tools=[{"type": "browser_search"}], tool_choice="required",
                reasoning_effort="low", max_completion_tokens=600, temperature=0.1,
            )
        except Exception as exc:  # noqa: BLE001 - busy / out of quota: try the next model
            log.warning("Groq search with %s failed: %s", model, str(exc)[:200])
            errors.append(str(exc)[:100])
            if "context_length" in str(exc) and not extra:  # a page was too long: retry opening one short page
                tries.append((model, ONE_PAGE))
            continue
        tools = (resp.choices[0].message.model_dump().get("executed_tools") or [])
        titles: dict[str, str] = {}
        queries: list[str] = []
        pages: list[dict] = []
        for tool in tools:
            results = ((tool.get("search_results") or {}).get("results")) or []
            if tool.get("type") == "browser_search":
                try:
                    queries.append(json.loads(tool.get("arguments") or "{}").get("query", ""))
                except ValueError:
                    pass
                for r in results:
                    if r.get("url") and r.get("title"):
                        titles[r["url"]] = r["title"]
            elif str(tool.get("type", "")).startswith("browser.open"):
                raw = tool.get("output") or ""
                url = (results[0].get("url") if results else "") or (re.findall(r"URL:\s*(https?://\S+)", raw) or [""])[0]
                text = _clean(raw)
                if url and len(text) > 200:
                    pages.append({"url": url, "title": titles.get(url, ""), "text": text})
        if pages:
            return _finish(pages, _terms(question, *queries))
        errors.append(f"{model}: no pages opened")
    raise ai.AIUnavailable("Groq web search failed: " + " | ".join(errors))


# ---------------------------------------------------------------- 2) Tavily (backup)

QUERY_PROMPT = """Turn this question about Indian law into ONE short English web search query
(6-15 words: Act names, section numbers, case names, key legal terms). Output only the query."""


def _english_query(question: str) -> str:
    """Tavily searches the words it is given, so questions in Hindi, Tamil, ... become English keywords."""
    if sum(c.isascii() for c in question) >= 0.8 * len(question):
        return question
    try:
        query, _ = ai.chat(QUERY_PROMPT, question[:1000], max_tokens=200, temperature=0, models=[config.GROQ_SMALL_MODEL])
        return query.strip().strip('"')[:380] or question
    except Exception as exc:  # noqa: BLE001
        log.info("Could not make an English search query: %s", str(exc)[:120])
        return question


def _tavily_search(question: str) -> list[dict]:
    query = _english_query(question)

    def call(domains: list[str] | None) -> list[dict]:
        body = {"query": query[:380], "search_depth": "basic", "max_results": 5,
                "include_raw_content": "text", "country": "india"}
        if domains:
            body["include_domains"] = domains
        r = httpx.post("https://api.tavily.com/search", json=body, timeout=40,
                       headers={"Authorization": f"Bearer {config.TAVILY_API_KEY}"})
        r.raise_for_status()
        return r.json().get("results") or []

    results = call(TRUSTED_DOMAINS) or call(None)
    pages = [{"url": r.get("url", ""), "title": r.get("title", ""),
              "text": (r.get("raw_content") or r.get("content") or "").strip()}
             for r in results if r.get("url")]
    return _finish([p for p in pages if len(p["text"]) > 200], _terms(query))


def _finish(pages: list[dict], terms: list[str]) -> list[dict]:
    """Best sources first, keep the parts that match the question, at most MAX_PAGES pages."""
    seen, out = set(), []
    for p in sorted(pages, key=lambda p: _TRUST_ORDER[trust_of(p["url"])]):
        if p["url"] in seen:
            continue
        seen.add(p["url"])
        out.append({
            "kind": "web",
            "url": p["url"],
            "domain": domain_of(p["url"]),
            "trust": trust_of(p["url"]),
            "title": (p.get("title") or _first_heading(p["text"]) or domain_of(p["url"]))[:150],
            "content": best_passages(p["text"], terms),
        })
    return out[:MAX_PAGES]


def _first_heading(text: str) -> str:
    m = re.search(r"^#+\s*(.+)$", text, re.M)
    return m.group(1).strip() if m else ""


# ---------------------------------------------------------------- 3) memory (web_cache table)

def _key(question: str) -> str:
    norm = re.sub(r"[^\w]+", " ", question.lower()).strip()
    return hashlib.sha256(norm.encode()).hexdigest()[:32]


def _cache_get(key: str) -> list[dict] | None:
    try:
        since = (datetime.now(timezone.utc) - timedelta(days=config.WEB_CACHE_DAYS)).isoformat()
        rows = (library.db().table("web_cache").select("pages").eq("key", key)
                .gte("created_at", since).limit(1).execute().data)
        return rows[0]["pages"] if rows else None
    except Exception as exc:  # noqa: BLE001 - e.g. table not created yet: just search again
        log.info("web cache unavailable: %s", str(exc)[:120])
        return None


def _cache_put(key: str, question: str, pages: list[dict]) -> None:
    try:
        library.db().table("web_cache").upsert(
            {"key": key, "query": question[:500], "pages": pages,
             "created_at": datetime.now(timezone.utc).isoformat()}, on_conflict="key").execute()
    except Exception as exc:  # noqa: BLE001
        log.info("could not save web results: %s", str(exc)[:120])


# ---------------------------------------------------------------- the one function the bot uses

def search(question: str) -> list[dict]:
    """Question -> up to 3 web pages: {kind, url, domain, trust, title, content}. [] if nothing found."""
    if not config.WEB_SEARCH or not question.strip():
        return []
    key = _key(question)
    cached = _cache_get(key)
    if cached:
        log.info("web results from memory (%d pages)", len(cached))
        return cached
    pages: list[dict] = []
    for provider in config.WEB_SEARCH_ORDER:
        if pages:
            break
        if provider == "tavily" and not config.TAVILY_API_KEY:
            continue
        try:
            pages = _tavily_search(question) if provider == "tavily" else _groq_search(question)
        except Exception as exc:  # noqa: BLE001 - try the next search provider
            log.warning("%s search failed: %s", provider, str(exc)[:300])
    if pages:
        _cache_put(key, question, pages)
    log.info("web search found %d pages: %s", len(pages), [p["domain"] for p in pages])
    return pages
