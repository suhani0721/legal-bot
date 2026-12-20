"""
Indian language support: which languages we know, how to detect them from text,
which voice reads them aloud, and which font writes them in PDFs.
"""
import re
import unicodedata

# code -> details
#   name   : English name (used in the AI instructions)
#   native : name in its own script (shown on buttons)
#   voice  : edge-tts voice for spoken replies (None = no free voice available)
#   font   : font family in the fonts/ folder used for PDFs and flowcharts
#   whisper: language code for speech-to-text (None = let Whisper guess)
#   rtl    : written right-to-left
LANGUAGES: dict[str, dict] = {
    "en": {"name": "English", "native": "English", "voice": "en-IN-NeerjaNeural", "font": "NotoSans", "whisper": "en"},
    "hi": {"name": "Hindi", "native": "हिन्दी", "voice": "hi-IN-SwaraNeural", "font": "NotoSansDevanagari", "whisper": "hi"},
    "hinglish": {
        "name": "Hinglish (Hindi written in English/Roman letters, like 'bail kaise milegi')",
        "native": "Hinglish", "voice": "hi-IN-SwaraNeural", "font": "NotoSans", "whisper": "hi",
    },
    "bn": {"name": "Bengali", "native": "বাংলা", "voice": "bn-IN-TanishaaNeural", "font": "NotoSansBengali", "whisper": "bn"},
    "mr": {"name": "Marathi", "native": "मराठी", "voice": "mr-IN-AarohiNeural", "font": "NotoSansDevanagari", "whisper": "mr"},
    "te": {"name": "Telugu", "native": "తెలుగు", "voice": "te-IN-ShrutiNeural", "font": "NotoSansTelugu", "whisper": "te"},
    "ta": {"name": "Tamil", "native": "தமிழ்", "voice": "ta-IN-PallaviNeural", "font": "NotoSansTamil", "whisper": "ta"},
    "gu": {"name": "Gujarati", "native": "ગુજરાતી", "voice": "gu-IN-DhwaniNeural", "font": "NotoSansGujarati", "whisper": "gu"},
    "ur": {"name": "Urdu", "native": "اردو", "voice": "ur-IN-GulNeural", "font": "NotoNaskhArabic", "whisper": "ur", "rtl": True},
    "kn": {"name": "Kannada", "native": "ಕನ್ನಡ", "voice": "kn-IN-SapnaNeural", "font": "NotoSansKannada", "whisper": "kn"},
    "ml": {"name": "Malayalam", "native": "മലയാളം", "voice": "ml-IN-SobhanaNeural", "font": "NotoSansMalayalam", "whisper": "ml"},
    "pa": {"name": "Punjabi", "native": "ਪੰਜਾਬੀ", "voice": None, "font": "NotoSansGurmukhi", "whisper": "pa"},
    "or": {"name": "Odia", "native": "ଓଡ଼ିଆ", "voice": None, "font": "NotoSansOriya", "whisper": None},
    "as": {"name": "Assamese", "native": "অসমীয়া", "voice": None, "font": "NotoSansBengali", "whisper": "as"},
}

# Unicode blocks of Indian scripts
_SCRIPTS = [
    ("deva", 0x0900, 0x097F),
    ("beng", 0x0980, 0x09FF),
    ("guru", 0x0A00, 0x0A7F),
    ("gujr", 0x0A80, 0x0AFF),
    ("orya", 0x0B00, 0x0B7F),
    ("taml", 0x0B80, 0x0BFF),
    ("telu", 0x0C00, 0x0C7F),
    ("knda", 0x0C80, 0x0CFF),
    ("mlym", 0x0D00, 0x0D7F),
    ("arab", 0x0600, 0x06FF),
    ("arab", 0x0750, 0x077F),
    ("arab", 0xFB50, 0xFDFF),
    ("arab", 0xFE70, 0xFEFF),
]
_SCRIPT_TO_LANG = {
    "beng": "bn", "guru": "pa", "gujr": "gu", "orya": "or", "taml": "ta",
    "telu": "te", "knda": "kn", "mlym": "ml", "arab": "ur",
}

# Common words that tell Marathi apart from Hindi (both use Devanagari)
_MARATHI_WORDS = {"आहे", "आहेत", "नाही", "काय", "आणि", "मध्ये", "साठी", "कसे", "कशी", "होते", "झाले", "करावे", "करावी", "मला", "तुम्ही", "आम्ही", "किंवा"}
_HINDI_WORDS = {"है", "हैं", "में", "का", "की", "के", "नहीं", "क्या", "और", "कैसे", "मुझे", "हम", "आप", "या", "से", "को"}

# Common Hindi words written in English letters (Hinglish)
_HINGLISH_WORDS = {
    "kya", "hai", "hain", "kaise", "kaisa", "kaun", "kab", "kyun", "kyon", "mein", "mujhe", "mera", "meri",
    "hota", "hoti", "hote", "karna", "karte", "karen", "chahiye", "milega", "milegi", "milti", "nahi", "nahin",
    "aur", "agar", "toh", "bataye", "batao", "bataiye", "kitni", "kitna", "saja", "saza", "jamanat", "dhara",
    "kanoon", "kanun", "vakil", "kuch", "sakta", "sakti", "sakte", "wala", "wali", "liye", "baare",
}

# Split on spaces and punctuation. (Python's \w would break Indian words apart at vowel signs.)
_WORD_RE = re.compile(r"[^\s.,;:!?()\[\]{}\"'।॥\-–—/]+")


def _script_counts(text: str) -> dict[str, int]:
    counts: dict[str, int] = {}
    for ch in text:
        cp = ord(ch)
        if ch.isascii():
            if ch.isalpha():
                counts["latn"] = counts.get("latn", 0) + 1
            continue
        for name, lo, hi in _SCRIPTS:
            if lo <= cp <= hi:
                counts[name] = counts.get(name, 0) + 1
                break
    return counts


def detect_language(text: str) -> str:
    """Best guess of the language code of `text` (default English)."""
    text = text or ""
    counts = _script_counts(text)
    if not counts:
        return "en"
    script = max(counts, key=counts.get)
    if script == "latn":
        words = [w.lower() for w in _WORD_RE.findall(text)]
        hits = sum(1 for w in words if w in _HINGLISH_WORDS)
        if words and hits >= 2 and hits / len(words) >= 0.15:
            return "hinglish"
        return "en"
    if script == "deva":
        words = set(_WORD_RE.findall(text))
        marathi = len(words & _MARATHI_WORDS)
        hindi = len(words & _HINDI_WORDS)
        return "mr" if marathi > hindi else "hi"
    if script == "beng":
        # Assamese uses two letters Bengali does not: ৰ and ৱ
        return "as" if ("ৰ" in text or "ৱ" in text) else "bn"
    return _SCRIPT_TO_LANG.get(script, "en")


_WHISPER_NAMES = {
    "english": "en", "hindi": "hi", "bengali": "bn", "bangla": "bn", "marathi": "mr", "telugu": "te",
    "tamil": "ta", "gujarati": "gu", "urdu": "ur", "kannada": "kn", "malayalam": "ml",
    "punjabi": "pa", "panjabi": "pa", "assamese": "as", "odia": "or", "oriya": "or",
}


def from_whisper(value: str | None) -> str | None:
    """Whisper may report 'hindi' or 'hi'. Turn either into our code (or None if unknown)."""
    if not value:
        return None
    value = value.strip().lower()
    if value in LANGUAGES:
        return value
    return _WHISPER_NAMES.get(value)


def name(code: str) -> str:
    return LANGUAGES.get(code, LANGUAGES["en"])["name"]


def to_ascii_digits(text: str) -> str:
    """'धारा १०३' -> 'धारा 103' (Indian-script digits become 0-9)."""
    out = []
    for ch in text:
        if ch.isdigit() and not ch.isascii():
            try:
                out.append(str(unicodedata.digit(ch)))
                continue
            except (TypeError, ValueError):
                pass
        out.append(ch)
    return "".join(out)


# ---------- What output did the user ask for? ----------
# Only clear requests count ("send as pdf", "pdf mein do"), so a question that merely
# mentions a PDF ("is a PDF copy valid evidence?") does not trigger a file.
_ASK = r"(in|as|send|give|make|create|generate|share|want|need)\s+(me\s+)?(a\s+|an\s+|the\s+)?"
_WANT_PATTERNS = {
    "pdf": rf"\b{_ASK}pdf\b|\bpdf\s+(me|mein|bana|banao|banado|format|file)\b|पीडीएफ",
    "docx": rf"\b{_ASK}(docx?|word)\b|\b(word|docx)\s+(file|format|me|mein)\b|वर्ड फ़ाइल|वर्ड फाइल",
    "flow": r"flow\s*-?\s*chart|फ्लो\s*चार्ट|फ़्लोचार्ट",
    "voice": rf"\b{_ASK}(voice|audio)\b|\b(voice|audio)\s+(reply|answer|me|mein)\b|बोलकर|आवाज़ में|आवाज में",
}


def wanted_outputs(text: str) -> set[str]:
    """Which extra outputs (pdf, docx, flow, voice) the user asked for in their message."""
    low = (text or "").lower()
    return {kind for kind, pattern in _WANT_PATTERNS.items() if re.search(pattern, low)}
