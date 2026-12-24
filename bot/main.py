"""
Start the bot:   python -m bot.main

- On your laptop (no PUBLIC_URL): "polling" - the bot keeps asking Telegram for new messages.
- On Render (RENDER_EXTERNAL_URL is set automatically): "webhook" - Telegram sends each
  message to our web address, and a small web server (FastAPI) receives it.
"""
import asyncio
import logging
import sys
from contextlib import asynccontextmanager

from telegram import Update
from telegram.ext import Application

from . import config, library, telegram_handlers, webchat

logging.basicConfig(
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    level=logging.INFO,
    stream=sys.stdout,
)
# These libraries log every web request, including the URL - and Telegram URLs contain your
# bot token. Hide them so the token never appears in Render's logs.
for noisy in ("httpx", "httpx2", "httpcore"):
    logging.getLogger(noisy).setLevel(logging.WARNING)
log = logging.getLogger("bot")


def build_app(webhook: bool) -> Application:
    builder = (
        Application.builder()
        .token(config.TELEGRAM_BOT_TOKEN)
        .concurrent_updates(True)  # answer several advocates at the same time
        .post_init(telegram_handlers.set_menu)
    )
    if webhook:
        builder = builder.updater(None)  # FastAPI receives the updates instead
    app = builder.build()
    telegram_handlers.register(app)
    return app


def run_polling() -> None:
    log.info("Starting in POLLING mode (laptop). Press Ctrl+C to stop.")
    app = build_app(webhook=False)
    app.run_polling(allowed_updates=Update.ALL_TYPES, drop_pending_updates=True)


def create_web_app(ptb: Application):
    """The small web server Telegram talks to when the bot runs on Render."""
    from fastapi import FastAPI, HTTPException, Request, Response

    webhook_url = f"{config.PUBLIC_URL}/telegram"

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        await ptb.initialize()
        await ptb.bot.set_webhook(url=webhook_url, secret_token=config.WEBHOOK_SECRET,
                                  allowed_updates=Update.ALL_TYPES)
        await ptb.start()
        await telegram_handlers.set_menu(ptb)
        log.info("Webhook set to %s", webhook_url)
        yield
        await ptb.stop()
        await ptb.shutdown()

    api = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    if config.WEB_CHAT:
        api.include_router(webchat.create_router(lambda: ptb.bot.username))
        log.info("Web chat is at %s/chat", config.PUBLIC_URL)

    @api.post("/telegram")
    async def telegram(request: Request) -> Response:
        # Only Telegram knows the secret, so nobody else can send fake messages to the bot.
        if request.headers.get("X-Telegram-Bot-Api-Secret-Token") != config.WEBHOOK_SECRET:
            raise HTTPException(status_code=403)
        update = Update.de_json(await request.json(), ptb.bot)
        await ptb.update_queue.put(update)  # answer in the background, reply OK to Telegram at once
        return Response(status_code=200)

    @api.api_route("/", methods=["GET", "HEAD"])
    @api.api_route("/health", methods=["GET", "HEAD"])
    async def health() -> dict:
        # Used by UptimeRobot every few minutes: keeps Render awake and Supabase active.
        db_ok = await asyncio.to_thread(library.ping)
        return {"status": "ok", "bot": config.BOT_NAME, "database": db_ok}

    return api


def run_webhook() -> None:
    import uvicorn

    api = create_web_app(build_app(webhook=True))
    log.info("Starting in WEBHOOK mode on port %s", config.PORT)
    uvicorn.run(api, host="0.0.0.0", port=config.PORT, log_level="warning")


def main() -> None:
    missing = config.missing("TELEGRAM_BOT_TOKEN", "GROQ_API_KEY", "GEMINI_API_KEY",
                             "SUPABASE_URL", "SUPABASE_SERVICE_KEY")
    if missing:
        sys.exit(f"Missing settings: {', '.join(missing)}. Fill them in the .env file (see README).")
    if config.PUBLIC_URL:
        run_webhook()
    else:
        run_polling()


if __name__ == "__main__":
    main()
