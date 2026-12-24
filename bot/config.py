"""
All settings live here.

On your laptop they come from the `.env` file.
On Render they come from the "Environment" tab of your web service.
You never need to edit this file - change the values in `.env` instead.
"""
import hashlib
import json
import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")


def _get(name: str, default: str = "") -> str:
    return (os.getenv(name) or default).strip()


def _list(name: str, default: str) -> list[str]:
    return [item.strip() for item in _get(name, default).split(",") if item.strip()]


def _yes(name: str, default: str) -> bool:
    return _get(name, default).lower() in ("1", "yes", "true", "on")


# ---------- Secret keys (from .env) ----------
TELEGRAM_BOT_TOKEN = _get("TELEGRAM_BOT_TOKEN")
GROQ_API_KEY = _get("GROQ_API_KEY")
GEMINI_API_KEY = _get("GEMINI_API_KEY")
SUPABASE_URL = _get("SUPABASE_URL").rstrip("/")
SUPABASE_KEY = _get("SUPABASE_SERVICE_KEY")

# ---------- AI models (free tiers change often, so they are settings) ----------
# Groq models are tried in this order. If one hits its daily limit, the next is used.
GROQ_CHAT_MODELS = _list("GROQ_CHAT_MODELS", "openai/gpt-oss-120b,qwen/qwen3.8-27b,openai/gpt-oss-20b")
GROQ_SMALL_MODEL = _get("GROQ_SMALL_MODEL", "openai/gpt-oss-20b")
GROQ_VISION_MODEL = _get("GROQ_VISION_MODEL", "qwen/qwen3.8-27b")
GROQ_WHISPER_MODELS = _list("GROQ_WHISPER_MODELS", "whisper-large-v3-turbo,whisper-large-v3")
# Gemini is the last backup for answers. It is never sent your users' private files
# unless you set ALLOW_GEMINI_FOR_PRIVATE_FILES=yes.
GEMINI_CHAT_MODELS = _list("GEMINI_CHAT_MODELS", "gemini-3.8-flash,gemini-3.5-flash-lite")
GEMINI_EMBED_MODEL = _get("GEMINI_EMBED_MODEL", "gemini-embedding-001")
EMBED_DIM = 768  # must match vector(768) in supabase_setup.sql

# ---------- Bot behaviour ----------
BOT_NAME = _get("BOT_NAME", "Nyaya Sahayak")
DAILY_LIMIT = int(_get("DAILY_QUESTION_LIMIT", "20") or 20)
ACCESS_CODE = _get("ACCESS_CODE")  # empty = anyone can use the bot
ADMIN_IDS = {int(x) for x in _list("ADMIN_TELEGRAM_IDS", "") if x.isdigit()}
ALLOW_GEMINI_FOR_PRIVATE_FILES = _yes("ALLOW_GEMINI_FOR_PRIVATE_FILES", "no")
AUTO_VOICE_REPLY = _yes("AUTO_VOICE_REPLY", "yes")  # answer voice notes with a voice note too

# ---------- Web search (when the law books don't cover a question) ----------
WEB_SEARCH = _yes("WEB_SEARCH", "yes")
# Groq's built-in browser search works only with these models (free plan, tried in order).
GROQ_SEARCH_MODELS = _list("GROQ_SEARCH_MODELS", "openai/gpt-oss-20b,openai/gpt-oss-120b")
TAVILY_API_KEY = _get("TAVILY_API_KEY")  # optional search (free: 1,000 searches a month)
# Which search to try first. Tavily uses none of Groq's free daily tokens (a Groq search reads whole
# pages: ~15,000 tokens), so when a Tavily key is set it goes first and Groq's search is the backup.
WEB_SEARCH_ORDER = _list("WEB_SEARCH_ORDER", "tavily,groq")
WEB_CACHE_DAYS = int(_get("WEB_CACHE_DAYS", "7") or 7)  # reuse search results for this many days

# ---------- Web chat (the same assistant in a browser, at /chat) ----------
WEB_CHAT = _yes("WEB_CHAT", "yes")
WEB_ACCESS_CODE = _get("WEB_ACCESS_CODE") or ACCESS_CODE  # empty = anyone with the link can use it
# All web visitors together, per day. It keeps enough of Groq's free allowance for Telegram users.
WEB_DAILY_TOTAL = int(_get("WEB_DAILY_TOTAL", "120") or 120)

# ---------- Server (Render) ----------
# Render fills in RENDER_EXTERNAL_URL by itself. When it is set, the bot runs as a web
# server (webhook). When it is empty (your laptop), the bot uses "polling".
PUBLIC_URL = (_get("PUBLIC_URL") or _get("RENDER_EXTERNAL_URL")).rstrip("/")
PORT = int(_get("PORT", "10000") or 10000)
WEBHOOK_SECRET = _get("WEBHOOK_SECRET") or hashlib.sha256(
    ("webhook:" + TELEGRAM_BOT_TOKEN).encode()
).hexdigest()[:40]

# ---------- Folders ----------
BOOKS_DIR = ROOT / "books"
FONTS_DIR = ROOT / "fonts"
CATALOG_FILE = BOOKS_DIR / "catalog.json"


def load_catalog() -> dict[str, dict]:
    """Read books/catalog.json -> {"BNS.pdf": {"title": ..., "short": ..., "unit": ..., "aliases": [...]}}"""
    if not CATALOG_FILE.exists():
        return {}
    data = json.loads(CATALOG_FILE.read_text(encoding="utf-8"))
    return data.get("books", {})


def book_info(filename: str) -> dict:
    """Catalog entry for a PDF, with sensible defaults if the PDF is not listed."""
    info = dict(load_catalog().get(filename, {}))
    stem = Path(filename).stem
    info.setdefault("title", stem.replace("_", " "))
    info.setdefault("short", stem.replace(" ", "")[:20])
    info.setdefault("unit", "Section")
    info.setdefault("aliases", [])
    return info


def missing(*names: str) -> list[str]:
    """Names of required settings that are empty."""
    values = {
        "TELEGRAM_BOT_TOKEN": TELEGRAM_BOT_TOKEN,
        "GROQ_API_KEY": GROQ_API_KEY,
        "GEMINI_API_KEY": GEMINI_API_KEY,
        "SUPABASE_URL": SUPABASE_URL,
        "SUPABASE_SERVICE_KEY": SUPABASE_KEY,
    }
    return [n for n in names if not values.get(n)]
