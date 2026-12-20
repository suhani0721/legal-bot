"""
Automatic fact-checker for answers. Plain code, no AI, so it costs nothing and cannot "hallucinate".

After the AI writes an answer, we compare it with the exact source text it was given:
  - every [n] must point to a real source
  - every link must be one of the sources
  - every quoted sentence (in English) must really appear in a source
  - every case name ("X v. Y") and law-report citation ("(2014) 8 SCC 273") must appear in a source
Anything that fails is marked ⚠️ (or removed, for fake links / numbers), so the advocate knows
exactly which parts to double-check.
"""
import re
import unicodedata
from dataclasses import dataclass, field

from .languages import to_ascii_digits

MARK = " ⚠️"


@dataclass
class Checked:
    text: str
    problems: list[str] = field(default_factory=list)


def _norm(text: str) -> str:
    """Letters and digits only, lower case, no spaces: robust to line breaks and punctuation in PDFs."""
    text = unicodedata.normalize("NFKC", text or "").lower()
    text = text.replace("indiacode", "")  # watermark printed on India Code pages
    return re.sub(r"[^a-z0-9]+", "", text)


def _words(text: str) -> list[str]:
    return [_norm(w) for w in re.findall(r"[A-Za-z0-9]+", text or "") if _norm(w)]


def _found(fragment: str, corpus: str, corpus_grams: set[str]) -> bool:
    """Exact match, or nearly all 4-word runs found (tolerates small PDF junk like page numbers)."""
    if _norm(fragment) in corpus:
        return True
    words = _words(fragment)
    grams = ["".join(words[i:i + 4]) for i in range(len(words) - 3)]
    return bool(grams) and sum(g in corpus_grams for g in grams) / len(grams) >= 0.85


# "..." quotes of at least 6 English words
_QUOTE = re.compile(r"[“\"]([^“”\"\n]{25,700})[”\"]")
# Case names: "Arnesh Kumar v. State of Bihar", "Maneka Gandhi vs Union of India"
_PARTY = r"(?:[A-Z][\w.&'’\-]*(?:\s+(?:of|and|&|the|for)\s+|\s+)){0,5}[A-Z][\w.&'’\-]*"
_CASE = re.compile(rf"({_PARTY})\s+(?:v\.|vs\.?|Vs\.?|V\.|versus)\s+(?:the\s+)?({_PARTY})")
_GENERIC = {
    "state", "union", "india", "of", "the", "and", "anr", "ors", "others", "another", "government",
    "govt", "ltd", "limited", "pvt", "private", "co", "company", "inc", "through", "thr", "by", "mr",
    "mrs", "ms", "dr", "smt", "shri", "sri", "for", "in", "re", "nct", "delhi", "municipal",
    "corporation", "commissioner", "secretary", "director", "officer", "bank", "union", "territory",
}
# Law-report citations: (2014) 8 SCC 273, [2014] 8 S.C.R. 128, AIR 1978 SC 597, 2014 INSC 463
_CITATION = re.compile(
    r"\(\d{4}\)\s*\d+\s*SCC\s*\d+|\[\d{4}\]\s*\d+\s*S\.?\s?C\.?\s?R\.?\s*\d+|AIR\s*\d{4}\s*SC\s*\d+"
    r"|\d{4}\s*INSC\s*\d+|\d{4}\s*SCC\s*OnLine\s*[A-Za-z]+\s*\d+",
)
_URL = re.compile(r"https?://[^\s)\]>]+")
_CITE_NUM = re.compile(r"\[(\d{1,2})\]")


def check(text: str, sources: list[dict], acts: set[str] | None = None) -> Checked:
    """Mark or remove what the sources do not support. `acts` = Act short codes (so "BNS vs IPC" is not a case)."""
    corpus_raw = "\n".join(f"{s.get('title', '')} {s.get('heading', '')} {s.get('content', '')}" for s in sources)
    corpus = _norm(corpus_raw)
    words = _words(corpus_raw)
    grams = {"".join(words[i:i + 4]) for i in range(len(words) - 3)}
    acts_low = {a.lower() for a in (acts or set())}
    problems: dict[str, int] = {}
    marks: list[int] = []  # positions after which to put ⚠️

    def problem(kind: str) -> None:
        problems[kind] = problems.get(kind, 0) + 1

    # 1) [n] must point to a real source; links must be our sources
    valid = {s.get("n") for s in sources}

    def fix_num(m: re.Match) -> str:
        if int(m.group(1)) in valid:
            return m.group(0)
        problem("citation numbers that pointed to no source were removed")
        return ""

    text = re.sub(r"\[([^\]\sA-Za-z0-9]{1,2})\]", lambda m: f"[{to_ascii_digits(m.group(1))}]", text)  # [१] -> [1]
    text = _CITE_NUM.sub(fix_num, text)
    allowed = {s.get("url", "").rstrip("/.") for s in sources if s.get("url")}

    def fix_url(m: re.Match) -> str:
        if m.group(0).rstrip("/.,") in allowed:
            return m.group(0)
        problem("links not from the sources were removed")
        return ""

    text = _URL.sub(fix_url, text)

    # 2) quotes
    for m in _QUOTE.finditer(text):
        quote = m.group(1)
        latin = len(re.findall(r"[A-Za-z]", quote))
        if len(re.findall(r"[A-Za-z]+", quote)) < 6 or latin < 0.6 * len(re.sub(r"\s", "", quote)):
            continue
        pieces = [p for p in re.split(r"…|\.\.\.|\[\s*\.\.\.\s*\]", quote) if len(_words(p)) >= 4]
        if pieces and not all(_found(p, corpus, grams) for p in pieces):
            marks.append(m.end())
            problem("quotes not found word-for-word in the sources")

    # 3) case names
    for m in _CASE.finditer(text):
        a, b = m.group(1), m.group(2)
        if a.strip().lower() in acts_low or b.strip().split()[0].lower() in acts_low:
            continue  # "BNS vs IPC" is a comparison, not a case
        sig = [w for w in _words(a) + _words(b) if len(w) >= 3 and w not in _GENERIC]
        if sig and not all(w in corpus for w in sig):
            marks.append(m.end())
            problem("case names not found in the sources")

    # 4) law-report citations
    for m in _CITATION.finditer(text):
        if _norm(m.group(0)) not in corpus:
            marks.append(m.end())
            problem("case citations not found in the sources")

    for pos in sorted(set(marks), reverse=True):
        text = text[:pos] + MARK + text[pos:]
    text = re.sub(r"[ \t]+\n", "\n", re.sub(r"[ \t]{2,}", " ", text))
    return Checked(text=text.strip(), problems=[f"{n} {kind}" for kind, n in problems.items()])
