"""
Everything the user sees in Telegram: commands, messages, voice notes, files, photos, buttons.
"""
import asyncio
import html
import io
import logging
import re
import time
import uuid
from collections import OrderedDict

from telegram import (BotCommand, InlineKeyboardButton, InlineKeyboardMarkup, InputFile,
                      LinkPreviewOptions, Message, Update)
from telegram.constants import ChatAction, ParseMode
from telegram.error import BadRequest
from telegram.ext import (Application, CallbackQueryHandler, CommandHandler, ContextTypes,
                          MessageHandler, filters)

from . import ai, brain, config, files_in, files_out, library
from .languages import LANGUAGES, wanted_outputs

log = logging.getLogger(__name__)

MAX_FILE_BYTES = 20 * 1024 * 1024   # Telegram lets bots download files up to 20 MB
DOC_MEMORY_SECONDS = 30 * 60        # remember an uploaded document for 30 minutes
ANSWERS: "OrderedDict[str, brain.Answer]" = OrderedDict()  # recent answers, for the buttons
MAX_REMEMBERED_ANSWERS = 300

WELCOME = """👋 <b>Namaste! I am {bot}</b>, a legal research assistant for advocates.

I answer from Indian law books (BNS, BNSS, BSA...) and show the exact sections I used. When the books don't cover a question (case law, recent changes, other Acts), I search trusted legal websites (Supreme Court, India Code, Indian Kanoon...) and give the links.

Every answer says where it comes from: 📚 law books, 🌐 legal websites or 💬 general. Anything I could not confirm in the sources is marked ⚠️.

<b>You can send me:</b>
✍️ a question in any Indian language
🎤 a voice note
📄 a PDF or Word file, or 📷 a photo of a document

Under every answer you get buttons for <b>Word</b>, <b>PDF</b>, <b>voice</b>, <b>flowchart</b> and the <b>book page</b>.

<b>Commands</b>
/language - choose the reply language
/clear - forget the last document and chat
/help - examples

🔒 <b>Privacy:</b> questions are processed by AI services (Groq, including its web search; Google for search). Uploaded documents go only to Groq and are kept in memory for 30 minutes, never saved by this bot.
⚠️ This is research help, <b>not legal advice</b>. Always verify with the official text."""

HELP = """<b>Examples</b>
• What is the punishment for murder under BNS?
• IPC 420 ka naya section kya hai?
• धारा 498A में जमानत कैसे मिलती है?
• Article 21 explain in simple words, send as PDF
• Bail process flowchart under BNSS
• Arnesh Kumar v. State of Bihar - what are the arrest guidelines?
• Latest Supreme Court judgment on Section 138 NI Act

<b>Documents:</b> send a PDF/Word file or a photo (an FIR, notice, order). Add a question as the caption, or send it alone to get a summary + relevant sections. Then keep asking about it for 30 minutes.

<b>Voice:</b> hold the 🎤 button and speak in your language. I reply in the same language, with a voice note.

You can ask {limit} questions per day."""

BUSY = ("⏳ The free AI service is busy or has reached today's limit. "
        "Please try again in a few minutes.")
FAILED = "😔 Something went wrong while answering. Please try again, or rephrase the question."


# ---------------------------------------------------------------- small helpers

def _remember(ans: brain.Answer) -> str:
    answer_id = uuid.uuid4().hex[:10]
    ANSWERS[answer_id] = ans
    while len(ANSWERS) > MAX_REMEMBERED_ANSWERS:
        ANSWERS.popitem(last=False)
    return answer_id


def _book_page_available(ans: brain.Answer) -> bool:
    return any(s.get("page") and (config.BOOKS_DIR / (s.get("book") or "")).is_file() for s in ans.cited)


def _buttons(answer_id: str, ans: brain.Answer) -> InlineKeyboardMarkup:
    row1 = [InlineKeyboardButton("📄 Word", callback_data=f"out:docx:{answer_id}"),
            InlineKeyboardButton("📕 PDF", callback_data=f"out:pdf:{answer_id}")]
    if LANGUAGES.get(ans.language, {}).get("voice"):
        row1.append(InlineKeyboardButton("🔊 Voice", callback_data=f"out:voice:{answer_id}"))
    row2 = [InlineKeyboardButton("🔀 Flowchart", callback_data=f"out:flow:{answer_id}")]
    if _book_page_available(ans):
        row2.append(InlineKeyboardButton("📖 Book page", callback_data=f"out:page:{answer_id}"))
    row3 = [InlineKeyboardButton("👍 Helpful", callback_data=f"fb:1:{answer_id}"),
            InlineKeyboardButton("👎 Not helpful", callback_data=f"fb:-1:{answer_id}")]
    return InlineKeyboardMarkup([row1, row2, row3])


async def _reply_html(msg: Message, text: str, markup=None) -> Message:
    """Send formatted text; if Telegram rejects the formatting, send it as plain text."""
    try:
        return await msg.reply_html(text, reply_markup=markup,
                                    link_preview_options=LinkPreviewOptions(is_disabled=True))
    except BadRequest:
        plain = html.unescape(re.sub(r"<[^>]+>", "", text))
        return await msg.reply_text(plain, reply_markup=markup)


async def _edit_quietly(msg: Message, text: str) -> None:
    try:
        await msg.edit_text(text)
    except Exception:  # noqa: BLE001 - the status message may already be gone
        pass


async def _delete(msg: Message | None) -> None:
    if msg:
        try:
            await msg.delete()
        except Exception:  # noqa: BLE001 - not important
            pass


async def _download(file_obj) -> bytes:
    tg_file = await file_obj.get_file()
    return bytes(await tg_file.download_as_bytearray())


# ---------------------------------------------------------------- who may use the bot

async def _load_user(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    ud = context.user_data
    if ud.get("loaded"):
        return
    user = update.effective_user
    row = None
    try:
        row = await asyncio.to_thread(library.get_user, user.id)
        if row is None:
            await asyncio.to_thread(library.save_user, user.id, name=user.full_name[:100])
    except Exception as exc:  # noqa: BLE001 - the bot still works if the database hiccups
        log.warning("Could not load user %s: %s", user.id, exc)
    ud["lang"] = (row or {}).get("language") or "auto"
    ud["allowed"] = bool((row or {}).get("is_allowed"))
    ud["loaded"] = True


def _is_admin(update: Update) -> bool:
    return update.effective_user.id in config.ADMIN_IDS


async def _gate(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """Check the access code and the daily limit. Returns True if we may answer."""
    await _load_user(update, context)
    msg = update.effective_message
    if config.ACCESS_CODE and not context.user_data.get("allowed") and not _is_admin(update):
        await msg.reply_text("🔐 This bot is for registered advocates.\n"
                             "Please send your access code like this:  /code 12345")
        return False
    if _is_admin(update):
        return True
    try:
        used = await asyncio.to_thread(library.count_question, update.effective_user.id)
    except Exception as exc:  # noqa: BLE001
        log.warning("Usage count failed: %s", exc)
        return True
    if used > config.DAILY_LIMIT:
        await msg.reply_text(f"📅 You have used today's {config.DAILY_LIMIT} free questions. "
                             "Please come back tomorrow.")
        return False
    return True


# ---------------------------------------------------------------- commands

async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await _load_user(update, context)
    if config.ACCESS_CODE and context.args and context.args[0] == config.ACCESS_CODE:
        await _grant_access(update, context)
    await update.effective_message.reply_html(WELCOME.format(bot=html.escape(config.BOT_NAME)))


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.effective_message.reply_html(HELP.format(limit=config.DAILY_LIMIT))


async def _grant_access(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    context.user_data["allowed"] = True
    try:
        await asyncio.to_thread(library.save_user, update.effective_user.id, is_allowed=True)
    except Exception as exc:  # noqa: BLE001
        log.warning("Could not save access for %s: %s", update.effective_user.id, exc)


async def cmd_code(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await _load_user(update, context)
    msg = update.effective_message
    if not config.ACCESS_CODE:
        await msg.reply_text("No access code is needed - just ask your question.")
    elif context.args and context.args[0] == config.ACCESS_CODE:
        await _grant_access(update, context)
        await msg.reply_text("✅ Access granted. Ask me anything about Indian law!")
    else:
        await msg.reply_text("❌ That code is not correct. Please check with the person who shared this bot.")


async def cmd_language(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await _load_user(update, context)
    buttons = [InlineKeyboardButton("🔄 Auto-detect", callback_data="lang:auto")]
    buttons += [InlineKeyboardButton(info["native"], callback_data=f"lang:{code}")
                for code, info in LANGUAGES.items()]
    rows = [buttons[i:i + 3] for i in range(0, len(buttons), 3)]
    current = context.user_data.get("lang", "auto")
    current_name = "Auto-detect" if current == "auto" else LANGUAGES.get(current, {}).get("native", current)
    await update.effective_message.reply_text(
        f"🌐 Reply language now: {current_name}\nChoose the language for my answers:",
        reply_markup=InlineKeyboardMarkup(rows),
    )


async def cmd_clear(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    context.user_data.pop("doc", None)
    context.user_data["history"] = []
    await update.effective_message.reply_text("🧹 Done. I have forgotten the last document and our chat.")


async def cmd_stats(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_admin(update):
        return
    try:
        s = await asyncio.to_thread(library.stats)
        await update.effective_message.reply_text(
            f"👥 Users: {s['users']}\n❓ Questions today: {s['questions_today']}\n"
            f"📚 Library pieces: {s['library_chunks']}\n🧠 Answers in memory: {len(ANSWERS)}")
    except Exception as exc:  # noqa: BLE001
        await update.effective_message.reply_text(f"Stats failed: {exc}")


# ---------------------------------------------------------------- answering

async def _ask(update: Update, context: ContextTypes.DEFAULT_TYPE, question: str, *,
               lang_hint: str | None = None, from_voice: bool = False) -> None:
    msg = update.effective_message
    ud = context.user_data
    doc = ud.get("doc")
    if doc and time.time() - doc["at"] > DOC_MEMORY_SECONDS:
        ud.pop("doc", None)
        doc = None

    status = await msg.reply_text("🔎 Searching the law books...")
    await context.bot.send_chat_action(msg.chat_id, ChatAction.TYPING)
    loop = asyncio.get_running_loop()

    def progress(text: str) -> None:  # called from the worker thread while answering
        asyncio.run_coroutine_threadsafe(_edit_quietly(status, text), loop)

    try:
        ans = await asyncio.to_thread(
            brain.answer, question,
            preference=ud.get("lang", "auto"), lang_hint=lang_hint,
            doc_text=doc["text"] if doc else None, history=ud.get("history"), progress=progress,
        )
    except ai.AIUnavailable as exc:
        log.warning("All AI models busy: %s", exc)
        await status.edit_text(BUSY)
        return
    except Exception:  # noqa: BLE001
        log.exception("Answering failed")
        await status.edit_text(FAILED)
        return
    await _delete(status)

    answer_id = _remember(ans)
    ud["history"] = (ud.get("history") or [])[-2:] + [brain.Turn(ans.question, ans.text)]

    label = f"<i>{html.escape(ans.label)}</i>\n\n"
    body = brain.to_telegram_html(ans.text)
    footer = brain.sources_footer_html(ans.cited)
    footer = f"{footer}\n" if footer else ""
    checked = ("<i>⚠️ Parts marked ⚠️ were not found in the sources - check them before relying on them.</i>\n"
               if ans.problems else "")
    full = f"{label}{body}\n\n{footer}{checked}<i>⚠️ AI research help - verify before relying on it in court.</i>"
    parts = brain.split_message(full)
    for i, part in enumerate(parts):
        markup = _buttons(answer_id, ans) if i == len(parts) - 1 else None
        await _reply_html(msg, part, markup)

    wants = wanted_outputs(question)
    if from_voice and config.AUTO_VOICE_REPLY:
        wants.add("voice")
    for kind in ("docx", "pdf", "flow", "voice"):
        if kind in wants:
            await _send_output(context, msg, kind, ans)


async def _send_output(context: ContextTypes.DEFAULT_TYPE, msg: Message, kind: str, ans: brain.Answer) -> None:
    """Send one extra output (Word / PDF / voice / flowchart / book page) for an answer."""
    chat_id = msg.chat_id
    try:
        if kind == "docx":
            await context.bot.send_chat_action(chat_id, ChatAction.UPLOAD_DOCUMENT)
            data = await asyncio.to_thread(files_out.make_docx, ans.question, ans.text, ans.cited)
            await msg.reply_document(InputFile(io.BytesIO(data), filename="legal-answer.docx"))
        elif kind == "pdf":
            await context.bot.send_chat_action(chat_id, ChatAction.UPLOAD_DOCUMENT)
            data = await asyncio.to_thread(files_out.make_pdf, ans.question, ans.text, ans.cited, ans.language)
            await msg.reply_document(InputFile(io.BytesIO(data), filename="legal-answer.pdf"))
        elif kind == "voice":
            await context.bot.send_chat_action(chat_id, ChatAction.RECORD_VOICE)
            audio = await files_out.make_voice(ans.text, ans.language)
            if not audio:
                name = LANGUAGES.get(ans.language, {}).get("name", ans.language)
                await msg.reply_text(f"🔇 Sorry, a free voice for {name} is not available yet.")
                return
            try:
                await msg.reply_voice(voice=audio)
            except BadRequest:
                await msg.reply_audio(audio=InputFile(io.BytesIO(audio), filename="answer.mp3"))
        elif kind == "flow":
            await context.bot.send_chat_action(chat_id, ChatAction.UPLOAD_PHOTO)
            title, steps = await asyncio.to_thread(brain.flowchart_steps, ans)
            png = await asyncio.to_thread(files_out.make_flowchart, title, steps, ans.language)
            await msg.reply_photo(photo=png, caption=title[:1000])
        elif kind == "page":
            for s in ans.cited:
                png = await asyncio.to_thread(files_out.source_page_png, s.get("book"), s.get("page"),
                                              s.get("heading"))
                if png:
                    unit = s.get("unit", "Section")
                    caption = f"📖 {s.get('book_title')} - page {s.get('page')} ({unit} {s.get('section') or ''})"
                    await msg.reply_photo(photo=png, caption=caption[:1000])
                    return
            await msg.reply_text("📖 The book page is not available on the server.")
    except ai.AIUnavailable:
        await msg.reply_text(BUSY)
    except Exception:  # noqa: BLE001
        log.exception("Making %s failed", kind)
        await msg.reply_text(f"😔 Sorry, I could not make the {kind} right now.")


# ---------------------------------------------------------------- incoming messages

async def on_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    text = (update.effective_message.text or "").strip()
    if not text:
        return
    if not await _gate(update, context):
        return
    await _ask(update, context, text)


async def _handle_audio(update: Update, context: ContextTypes.DEFAULT_TYPE, data: bytes, filename: str) -> None:
    msg = update.effective_message
    status = await msg.reply_text("🎤 Listening...")
    preference = context.user_data.get("lang", "auto")
    hint = LANGUAGES.get(preference, {}).get("whisper") if preference != "auto" else None
    try:
        text, detected = await asyncio.to_thread(ai.transcribe, data, filename, hint)
    except ai.AIUnavailable as exc:
        log.warning("Transcription failed: %s", exc)
        await status.edit_text(BUSY)
        return
    if not text:
        await status.edit_text("🤔 I could not hear any words. Please try again, a little closer to the phone.")
        return
    await status.edit_text(f"🎤 You said:\n{text[:3500]}")
    await _ask(update, context, text, lang_hint=detected, from_voice=True)


async def on_voice(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.effective_message
    media = msg.voice or msg.audio
    if media is None:
        return
    if media.file_size and media.file_size > MAX_FILE_BYTES:
        await msg.reply_text("⚠️ That recording is too big (max 20 MB). Please send a shorter one.")
        return
    if not await _gate(update, context):
        return
    filename = "voice.ogg" if msg.voice else (getattr(media, "file_name", None) or "audio.mp3")
    await _handle_audio(update, context, await _download(media), filename)


async def _use_document_text(update: Update, context: ContextTypes.DEFAULT_TYPE, text: str,
                             name: str, how: str, status: Message) -> None:
    msg = update.effective_message
    if len(text.strip()) < 20:
        await status.edit_text("🤔 I could not find readable text in that file. "
                               "If it is a photo, please send a clearer, well-lit picture.")
        return
    context.user_data["doc"] = {"text": text, "name": name, "at": time.time()}
    await status.edit_text(f"📄 I have read {name} ({how}).\n"
                           "You can keep asking about it for 30 minutes. /clear to forget it.")
    await _ask(update, context, (msg.caption or "").strip())


async def on_document(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.effective_message
    doc = msg.document
    if doc.file_size and doc.file_size > MAX_FILE_BYTES:
        await msg.reply_text("⚠️ That file is too big (max 20 MB). Please send a smaller file or only the key pages.")
        return
    if not await _gate(update, context):
        return
    data = await _download(doc)
    if (doc.mime_type or "").startswith("audio/"):
        await _handle_audio(update, context, data, doc.file_name or "audio.mp3")
        return
    name = doc.file_name or "your file"
    status = await msg.reply_text(f"📄 Reading {name}...")
    try:
        text, how = await asyncio.to_thread(files_in.read_file, data, doc.file_name, doc.mime_type)
    except files_in.UnsupportedFile as exc:
        await status.edit_text(f"⚠️ {exc}")
        return
    except ai.AIUnavailable:
        await status.edit_text(BUSY)
        return
    except Exception:  # noqa: BLE001
        log.exception("Reading file failed")
        await status.edit_text("😔 I could not open that file. Is it damaged or password-protected?")
        return
    await _use_document_text(update, context, text, name, how, status)


async def on_photo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.effective_message
    if not await _gate(update, context):
        return
    status = await msg.reply_text("📷 Reading the photo...")
    try:
        data = await _download(msg.photo[-1])  # the largest size
        text = await asyncio.to_thread(files_in.read_photo, data)
    except ai.AIUnavailable:
        await status.edit_text(BUSY)
        return
    except Exception:  # noqa: BLE001
        log.exception("Reading photo failed")
        await status.edit_text("😔 I could not read that photo. Please try again.")
        return
    await _use_document_text(update, context, text, "the photo", "photo", status)


# ---------------------------------------------------------------- buttons

async def on_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    data = query.data or ""

    if data.startswith("lang:"):
        code = data.split(":", 1)[1]
        if code != "auto" and code not in LANGUAGES:
            await query.answer()
            return
        context.user_data["lang"] = code
        try:
            await asyncio.to_thread(library.save_user, update.effective_user.id, language=code)
        except Exception as exc:  # noqa: BLE001
            log.warning("Could not save language: %s", exc)
        label = "Auto-detect (same as your question)" if code == "auto" else LANGUAGES[code]["native"]
        await query.answer("Saved")
        await query.edit_message_text(f"✅ Reply language: {label}")
        return

    parts = data.split(":", 2)
    if len(parts) != 3:
        await query.answer()
        return
    kind, value, answer_id = parts
    ans = ANSWERS.get(answer_id)
    if ans is None:
        await query.answer("This answer has expired. Please ask the question again.", show_alert=True)
        return

    if kind == "fb":
        try:
            await asyncio.to_thread(library.save_feedback, update.effective_user.id, int(value), ans.question, ans.text)
        except Exception as exc:  # noqa: BLE001
            log.warning("Could not save feedback: %s", exc)
        await query.answer("Thank you for the feedback! 🙏")
        return

    if kind == "out":
        await query.answer("Preparing...")
        await _send_output(context, query.message, value, ans)
        return
    await query.answer()


async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    log.error("Unhandled error", exc_info=context.error)


# ---------------------------------------------------------------- wiring

COMMANDS = [
    BotCommand("start", "Welcome and how to use"),
    BotCommand("language", "Choose reply language"),
    BotCommand("clear", "Forget the last document and chat"),
    BotCommand("help", "Examples"),
]


async def set_menu(app: Application) -> None:
    """Show the commands in Telegram's menu button."""
    try:
        await app.bot.set_my_commands(COMMANDS)
    except Exception as exc:  # noqa: BLE001
        log.warning("Could not set the command menu: %s", exc)


def register(app: Application) -> None:
    private = filters.ChatType.PRIVATE  # the bot answers only in one-to-one chats
    app.add_handler(CommandHandler("start", cmd_start, filters=private))
    app.add_handler(CommandHandler("help", cmd_help, filters=private))
    app.add_handler(CommandHandler("code", cmd_code, filters=private))
    app.add_handler(CommandHandler("language", cmd_language, filters=private))
    app.add_handler(CommandHandler("clear", cmd_clear, filters=private))
    app.add_handler(CommandHandler("stats", cmd_stats, filters=private))
    app.add_handler(MessageHandler(private & filters.TEXT & ~filters.COMMAND, on_text))
    app.add_handler(MessageHandler(private & (filters.VOICE | filters.AUDIO), on_voice))
    app.add_handler(MessageHandler(private & filters.Document.ALL, on_document))
    app.add_handler(MessageHandler(private & filters.PHOTO, on_photo))
    app.add_handler(CallbackQueryHandler(on_button))
    app.add_error_handler(on_error)
