"""
Checks that every key in .env works, one by one, and tells you what to fix.

    python scripts/check_setup.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import httpx  # noqa: E402

from bot import config  # noqa: E402

OK, BAD, WARN = "✅", "❌", "⚠️ "
problems = 0


def report(ok: bool, text: str, fix: str = "") -> None:
    global problems
    print(f"{OK if ok else BAD} {text}")
    if not ok:
        problems += 1
        if fix:
            print(f"   👉 {fix}")


def check_env() -> None:
    env = config.ROOT / ".env"
    report(env.exists(), ".env file exists", "Copy .env.example to .env and fill it in (README Part 4).")
    for name in config.missing("TELEGRAM_BOT_TOKEN", "GROQ_API_KEY", "GEMINI_API_KEY",
                               "SUPABASE_URL", "SUPABASE_SERVICE_KEY"):
        report(False, f"{name} is set", f"Put your {name} in the .env file.")


def check_telegram() -> None:
    if not config.TELEGRAM_BOT_TOKEN:
        return
    try:
        r = httpx.get(f"https://api.telegram.org/bot{config.TELEGRAM_BOT_TOKEN}/getMe", timeout=20).json()
        ok = r.get("ok", False)
        report(ok, f"Telegram bot: @{r.get('result', {}).get('username')}" if ok else "Telegram token works",
               "The token is wrong. Copy it again from @BotFather.")
    except Exception as exc:  # noqa: BLE001
        report(False, f"Telegram reachable ({exc})", "Check your internet connection.")


def check_groq() -> None:
    if not config.GROQ_API_KEY:
        return
    from bot import ai

    try:
        available = {m.id for m in ai.groq().models.list().data}
        report(True, f"Groq key works ({len(available)} models available)")
    except Exception as exc:  # noqa: BLE001
        report(False, f"Groq key works ({str(exc)[:120]})", "Create a new key at console.groq.com/keys.")
        return
    wanted = [*config.GROQ_CHAT_MODELS, config.GROQ_SMALL_MODEL, config.GROQ_VISION_MODEL, *config.GROQ_WHISPER_MODELS]
    for model in dict.fromkeys(wanted):
        report(model in available, f"Groq model {model}",
               "This model no longer exists. Open console.groq.com/docs/models, pick a current one and "
               "put it in .env (GROQ_CHAT_MODELS / GROQ_SMALL_MODEL / GROQ_VISION_MODEL / GROQ_WHISPER_MODELS).")
    try:
        text, model = ai.chat("Reply with the single word OK.", "Say OK", max_tokens=200,
                              models=config.GROQ_CHAT_MODELS[:1])
        report(True, f"Groq answered: {text[:30]!r} ({model})")
    except Exception as exc:  # noqa: BLE001
        print(f"{WARN} Groq test question failed: {str(exc)[:200]}")
        print("   👉 If it says rate limit, wait and try later. Otherwise check the model names.")


def check_gemini() -> None:
    if not config.GEMINI_API_KEY:
        return
    from bot import ai

    try:
        vec = ai.embed(["Punishment for murder"], query=True)[0]
        report(len(vec) == config.EMBED_DIM, f"Gemini embeddings work ({len(vec)} numbers, model {config.GEMINI_EMBED_MODEL})")
    except Exception as exc:  # noqa: BLE001
        report(False, f"Gemini embeddings ({str(exc)[:160]})",
               "Check GEMINI_API_KEY (aistudio.google.com/apikey) and GEMINI_EMBED_MODEL.")


def check_supabase() -> None:
    if not (config.SUPABASE_URL and config.SUPABASE_KEY):
        return
    from bot import library

    try:
        n = library.db().table("law_chunks").select("id", count="exact").limit(1).execute().count or 0
        report(True, f"Supabase works - library has {n} pieces")
        if n == 0:
            print(f"{WARN} The library is empty. Run: python scripts/ingest.py  (README Part 6)")
    except Exception as exc:  # noqa: BLE001
        report(False, f"Supabase ({str(exc)[:160]})",
               "Check SUPABASE_URL and SUPABASE_SERVICE_KEY, and that you ran supabase_setup.sql (README Part 3).")
        return
    try:
        library.db().rpc("usage_today").execute()
        report(True, "Supabase functions exist")
    except Exception as exc:  # noqa: BLE001
        report(False, f"Supabase functions ({str(exc)[:120]})", "Run supabase_setup.sql again in the SQL Editor.")
    if config.WEB_SEARCH:
        try:
            library.db().table("web_cache").select("key").limit(1).execute()
            report(True, "Web-search memory table exists")
        except Exception:  # noqa: BLE001
            print(f"{WARN} Web-search memory table missing - run supabase_web_search.sql in the SQL Editor "
                  "(README Part 14.1). The bot still works without it.")
        print(f"{'✅' if config.TAVILY_API_KEY else WARN} Tavily backup search: "
              f"{'key set' if config.TAVILY_API_KEY else 'no key (optional, README Part 14.2)'}")


def check_files() -> None:
    fonts = list(config.FONTS_DIR.glob("*.ttf"))
    report(len(fonts) >= 22, f"Fonts present ({len(fonts)} files)", "Run: python scripts/download_fonts.py")
    pdfs = sorted(p.name for p in config.BOOKS_DIR.glob("*.pdf"))
    if not pdfs:
        print(f"{WARN} No PDFs in books/ yet (README Part 5).")
    catalog = config.load_catalog()
    for name in pdfs:
        listed = name in catalog
        print(f"{OK if listed else WARN} books/{name}" + ("" if listed else "  (not in catalog.json - file name used as title)"))


if __name__ == "__main__":
    print(f"Checking {config.BOT_NAME} setup...\n")
    check_env()
    check_telegram()
    check_groq()
    check_gemini()
    check_supabase()
    check_files()
    print("\n🎉 Everything looks good!" if problems == 0 else f"\n{problems} problem(s) found - fix them and run again.")
    sys.exit(1 if problems else 0)
