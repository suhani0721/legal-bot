"""
The web chat: the same assistant as on Telegram, in any phone or laptop browser at /chat.

It uses the same brain (brain.py), so both give the same answers. This file only handles what is
different on the web: who is asking (a signed cookie), limits, uploads, and sending files back.

How one question travels:
  1. the page sends the question (and maybe a file or a voice recording) to /chat/api/ask
     and gets a job number back at once;
  2. the page asks /chat/api/job/<number> every second: "Searching..." -> the finished answer.
     (A phone may lock its screen while waiting; it simply asks again when it is back.)

Try it on your laptop without Telegram:   python -m bot.webchat   then open http://localhost:8099/chat
"""
import asyncio
import hashlib
import hmac
import html
import logging
import re
import secrets
import time
from collections import OrderedDict, deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable
from urllib.parse import quote, unquote, urlsplit

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response

from . import ai, brain, config, files_in, files_out, library
from .languages import LANGUAGES, wanted_outputs
from .telegram_handlers import BUSY, DOC_MEMORY_SECONDS, FAILED, MAX_FILE_BYTES, _book_page_available

log = logging.getLogger(__name__)

STATIC = Path(__file__).resolve().parent / "static"
COOKIE = "nyaya_chat"
MAX_QUESTION = 4000
MAX_SESSIONS = 1000
MAX_ANSWERS = 200
MAX_ACTIVE_JOBS = 3               # questions answered at the same moment (Render's free server is small)
ANSWER_MEMORY_SECONDS = 2 * 3600  # how long the Word / PDF / voice buttons keep working
JOB_MEMORY_SECONDS = 15 * 60
IP_DAILY = 80                     # one address can be many people (mobile networks share them), so be generous
AUDIO_TYPES = {"webm", "ogg", "oga", "mp4", "m4a", "mp3", "mpeg", "mpga", "wav", "flac"}

_KEY = hashlib.sha256(f"webchat:{config.TELEGRAM_BOT_TOKEN}:{config.SUPABASE_KEY}".encode()).digest()


# ---------------------------------------------------------------- what we remember (in memory only)

@dataclass
class Session:
    uid: int                      # negative, so it can never clash with a Telegram user id
    lang: str = "auto"
    allowed: bool = False
    known: bool = False           # already has a row in the database
    history: list = field(default_factory=list)
    doc: dict | None = None
    busy: bool = False


@dataclass
class Job:
    uid: int
    text: str = "🔎 Searching the law books..."
    status: str = "working"       # working / done / error
    result: dict | None = None
    heard: str = ""               # what we understood from a voice recording
    note: str = ""                # "I have read notice.pdf ..."


@dataclass
class Saved:
    uid: int
    answer: brain.Answer
    flow: tuple | None = None     # flowchart steps, so a second tap does not use the AI again


SESSIONS: "OrderedDict[int, Session]" = OrderedDict()
JOBS: dict[str, Job] = {}
ANSWERS: "OrderedDict[str, Saved]" = OrderedDict()
_TASKS: set = set()               # keeps running jobs alive
_HITS: dict[str, deque] = {}


class Say(Exception):
    """A friendly message to show instead of an answer."""


def _allow(key: str, times: int, seconds: int) -> bool:
    """True if this happened fewer than `times` in the last `seconds`."""
    now = time.monotonic()
    if len(_HITS) > 5000:
        for k in [k for k, q in _HITS.items() if not q or now - q[-1] > 86400]:
            del _HITS[k]
    hits = _HITS.setdefault(key, deque())
    while hits and now - hits[0] > seconds:
        hits.popleft()
    if len(hits) >= times:
        return False
    hits.append(now)
    return True


# ---------------------------------------------------------------- who is asking

def _sign(uid: int) -> str:
    return hmac.new(_KEY, str(uid).encode(), hashlib.sha256).hexdigest()[:32]


def _cookie_uid(request: Request) -> int | None:
    """The visitor number from the cookie, or None if it is missing or was changed by hand."""
    uid, _, sig = (request.cookies.get(COOKIE) or "").partition(".")
    if re.fullmatch(r"-\d{1,18}", uid) and hmac.compare_digest(sig.encode(), _sign(int(uid)).encode()):
        return int(uid)
    return None


async def _session(uid: int, new: bool = False) -> Session:
    sess = SESSIONS.get(uid)
    if sess is None:
        sess = Session(uid)
        if not new:
            try:
                row = await asyncio.to_thread(library.get_user, uid)
                if row:
                    sess.known, sess.lang = True, row.get("language") or "auto"
                    sess.allowed = bool(row.get("is_allowed"))
            except Exception as exc:  # noqa: BLE001 - the chat still works if the database hiccups
                log.warning("Could not load web visitor: %s", exc)
        sess = SESSIONS.setdefault(uid, sess)
    SESSIONS.move_to_end(uid)
    if len(SESSIONS) > MAX_SESSIONS:
        for old in [u for u, s in SESSIONS.items() if not s.busy and u != uid][:len(SESSIONS) - MAX_SESSIONS]:
            del SESSIONS[old]
    return sess


async def _save(sess: Session, **fields) -> None:
    try:
        if not sess.known:
            fields.setdefault("name", "Web visitor")
        await asyncio.to_thread(library.save_user, sess.uid, **fields)
        sess.known = True
    except Exception as exc:  # noqa: BLE001
        log.warning("Could not save web visitor: %s", exc)


def _address(request: Request) -> str:
    """The visitor's internet address. Render sits behind Cloudflare, which fills in cf-connecting-ip."""
    ip = request.headers.get("cf-connecting-ip") or (request.client.host if request.client else "?")
    return hashlib.sha256(_KEY + ip.encode()).hexdigest()[:16]  # only a fingerprint is kept


def _locked(sess: Session) -> bool:
    return bool(config.WEB_ACCESS_CODE) and not sess.allowed


def _error(message: str, status: int, kind: str = "error") -> JSONResponse:
    return JSONResponse({"error": kind, "message": message}, status_code=status)


async def _visitor(request: Request) -> Session | JSONResponse:
    """The visitor's session, or the error to send back."""
    if request.method == "POST" and request.headers.get("x-chat") != "1":
        return _error("Please open the chat page and try again.", 403)  # another website cannot add this header
    uid = _cookie_uid(request)
    if uid is None:
        return _error("Please reload the page.", 401, "session")
    return await _session(uid)


# ---------------------------------------------------------------- answering

def _source(s: dict) -> dict:
    if s.get("kind") == "web":
        url = s.get("url") or ""
        safe = url if urlsplit(url).scheme in ("http", "https") else ""
        title = (s.get("title") or "").strip()
        if not title or title.startswith("http"):  # no real title: use the file name in the address
            title = unquote(urlsplit(url).path.rstrip("/").rsplit("/", 1)[-1]) or s.get("domain") or "Link"
        return {"n": s.get("n"), "kind": "web", "title": title[:160],
                "domain": s.get("domain") or "", "trust": s.get("trust") or "secondary", "url": safe}
    unit = {"Article": "Article", "Section": "Section"}.get(s.get("unit") or "", "")
    where = f"{s.get('act') or ''} {unit} {s.get('section') or ''}" if s.get("section") else s.get("act") or ""
    return {"n": s.get("n"), "kind": "book", "title": " ".join(where.split()),
            "heading": s.get("heading") or "", "book": s.get("book_title") or "", "page": s.get("page")}


def _forget(seconds: int, action: Callable[[], None]) -> None:
    asyncio.get_running_loop().call_later(seconds, action)


def _remember_answer(sess: Session, ans: brain.Answer) -> str:
    answer_id = secrets.token_urlsafe(12)
    ANSWERS[answer_id] = Saved(sess.uid, ans)
    while len(ANSWERS) > MAX_ANSWERS:
        ANSWERS.popitem(last=False)
    # Answers about the user's own document are forgotten as fast as the document itself.
    _forget(DOC_MEMORY_SECONDS if ans.private else ANSWER_MEMORY_SECONDS, lambda: ANSWERS.pop(answer_id, None))
    return answer_id


def _remember_doc(sess: Session, text: str, name: str) -> None:
    doc = {"text": text, "name": name}
    sess.doc = doc

    def drop() -> None:
        if sess.doc is doc:  # not replaced by a newer document
            sess.doc, sess.history = None, []

    _forget(DOC_MEMORY_SECONDS, drop)


def _payload(answer_id: str, ans: brain.Answer, wants: set[str]) -> dict:
    lang = LANGUAGES.get(ans.language, {})
    outputs = ["docx", "pdf"] + (["voice"] if lang.get("voice") else []) + ["flow"]
    if _book_page_available(ans):
        outputs.append("page")
    return {
        "id": answer_id, "text": ans.text, "label": ans.label, "route": ans.route,
        "language": "en" if ans.language in ("en", "hinglish") else ans.language, "rtl": bool(lang.get("rtl")),
        "sources": [_source(s) for s in ans.cited], "unconfirmed": bool(ans.problems),
        "outputs": outputs, "wants": [k for k in ("docx", "pdf", "flow", "voice") if k in wants and k in outputs],
    }


async def _run(job: Job, sess: Session, question: str, upload: dict | None) -> None:
    """Do the work for one question. The page keeps asking for job.text while this runs."""
    lang_hint, from_voice = None, False
    try:
        if upload and upload["audio"]:
            job.text = "🎤 Listening..."
            hint = LANGUAGES.get(sess.lang, {}).get("whisper") if sess.lang != "auto" else None
            heard, lang_hint = await asyncio.to_thread(ai.transcribe, upload["data"], upload["name"], hint)
            if not heard:
                raise Say("🤔 I could not hear any words. Please try again, a little closer to the phone.")
            job.heard, from_voice = heard[:3500], True
            question = f"{heard}\n{question}".strip()[:MAX_QUESTION]
        elif upload:
            job.text = f"📄 Reading {upload['name']}..."
            try:
                text, how = await asyncio.to_thread(files_in.read_file, upload["data"], upload["name"], upload["mime"])
            except files_in.UnsupportedFile as exc:
                raise Say(f"⚠️ {exc}") from exc
            except ai.AIUnavailable:
                raise
            except Exception as exc:  # noqa: BLE001
                log.exception("Reading web upload failed")
                raise Say("😔 I could not open that file. Is it damaged or password-protected?") from exc
            if len(text.strip()) < 20:
                raise Say("🤔 I could not find readable text in that file. "
                          "If it is a photo, please send a clearer, well-lit picture.")
            _remember_doc(sess, text, upload["name"])
            job.note = f"📄 I have read {upload['name']} ({how}). You can keep asking about it for 30 minutes."
        upload = None  # free the memory before the slow part

        job.text = "🔎 Searching the law books..."

        def progress(text: str) -> None:
            job.text = text

        ans = await asyncio.to_thread(
            brain.answer, question, preference=sess.lang, lang_hint=lang_hint,
            doc_text=sess.doc["text"] if sess.doc else None, history=list(sess.history), progress=progress)
        sess.history = sess.history[-2:] + [brain.Turn(ans.question, ans.text)]
        wants = wanted_outputs(question)
        if from_voice and config.AUTO_VOICE_REPLY:
            wants.add("voice")
        job.result = _payload(_remember_answer(sess, ans), ans, wants)
        job.status = "done"
    except Say as exc:
        job.text, job.status = str(exc), "error"
    except ai.AIUnavailable as exc:
        log.warning("All AI models busy (web): %s", exc)
        job.text, job.status = BUSY, "error"
    except Exception:  # noqa: BLE001
        log.exception("Answering on the web failed")
        job.text, job.status = FAILED, "error"
    finally:
        sess.busy = False


async def _read_form(request: Request) -> tuple[str, dict | None]:
    """The question and the optional file. Raises Say if something is wrong with them."""
    length = request.headers.get("content-length") or ""
    if not length.isdigit():
        raise Say("⚠️ The upload was incomplete. Please try again.")
    if int(length) > MAX_FILE_BYTES + 100_000:
        raise Say("⚠️ That file is too big (max 20 MB). Please send a smaller file or only the key pages.")
    async with request.form(max_files=1, max_fields=5, max_part_size=64 * 1024) as form:
        question = str(form.get("question") or "").strip()
        item = form.get("file")
        if len(question) > MAX_QUESTION:
            raise Say(f"⚠️ That question is too long (max {MAX_QUESTION} letters). "
                      "Please shorten it, or send the long text as a file.")
        if item is None or isinstance(item, str):
            if not question:
                raise Say("Please type a question first.")
            return question, None
        data = await item.read()
        mime = (item.content_type or "").split(";")[0].strip().lower()
        name = re.sub(r"[^\w .()\-]+", "_", Path(item.filename or "file").name).strip()[-80:] or "file"
    if not data:
        raise Say("⚠️ That file is empty.")
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    audio = mime.startswith("audio/") or (ext in AUDIO_TYPES and not mime.startswith("image/"))
    if audio and ext not in AUDIO_TYPES:
        raise Say("⚠️ I can't play that kind of recording. Please send MP3, M4A, OGG or WAV.")
    return question, {"data": data, "name": name, "mime": mime, "audio": audio}


async def _over_limit(request: Request, sess: Session) -> str | None:
    """Count this question. Returns a message if a daily limit is used up."""
    if not _allow(f"ip:{_address(request)}", IP_DAILY, 86400):
        return "📅 Too many questions from this internet connection today. Please come back tomorrow."
    try:
        if await asyncio.to_thread(library.web_questions_today) >= config.WEB_DAILY_TOTAL:
            return "📅 Today's free questions for the website are used up. Please come back tomorrow."
        if await asyncio.to_thread(library.count_question, sess.uid) > config.DAILY_LIMIT:
            return f"📅 You have used today's {config.DAILY_LIMIT} free questions. Please come back tomorrow."
    except Exception as exc:  # noqa: BLE001 - the address limit above still protects us
        log.warning("Web usage count failed: %s", exc)
    return None


# ---------------------------------------------------------------- Word / PDF / voice / pictures

async def _make(kind: str, saved: Saved) -> tuple[bytes, str, str, str]:
    """-> (file, type, file name, caption)"""
    ans = saved.answer
    if kind == "docx":
        data = await asyncio.to_thread(files_out.make_docx, ans.question, ans.text, ans.cited)
        return data, "application/vnd.openxmlformats-officedocument.wordprocessingml.document", "legal-answer.docx", ""
    if kind == "pdf":
        data = await asyncio.to_thread(files_out.make_pdf, ans.question, ans.text, ans.cited, ans.language)
        return data, "application/pdf", "legal-answer.pdf", ""
    if kind == "voice":
        audio = await files_out.make_voice(ans.text, ans.language)
        if not audio:
            raise Say("🔇 Sorry, a free voice for this language is not available yet.")
        return audio, "audio/mpeg", "legal-answer.mp3", ""
    if kind == "flow":
        if saved.flow is None:
            saved.flow = await asyncio.to_thread(brain.flowchart_steps, ans)
        title, steps = saved.flow
        return await asyncio.to_thread(files_out.make_flowchart, title, steps, ans.language), "image/png", "flowchart.png", title
    for s in ans.cited:  # kind == "page"
        png = await asyncio.to_thread(files_out.source_page_png, s.get("book"), s.get("page"), s.get("heading"))
        if png:
            caption = f"{s.get('book_title')} - page {s.get('page')} ({s.get('unit', 'Section')} {s.get('section') or ''})"
            return png, "image/png", "book-page.png", caption
    raise Say("📖 The book page is not available on the server.")


# ---------------------------------------------------------------- web addresses

SECURITY = {
    "Content-Security-Policy": ("default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
                                "img-src 'self' blob:; media-src blob:; manifest-src 'self'; base-uri 'none'; "
                                "form-action 'self'; frame-ancestors 'none'"),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-cache",
}
FILES = {"chat.css": "text/css", "chat.js": "text/javascript", "icon-192.png": "image/png",
         "icon-512.png": "image/png", "preview.png": "image/png"}


def create_router(telegram_username: Callable[[], str | None] = lambda: None) -> APIRouter:
    router = APIRouter(prefix="/chat")

    @router.get("")
    async def page() -> HTMLResponse:
        text = (STATIC / "chat.html").read_text(encoding="utf-8")
        text = text.replace("{{BOT}}", html.escape(config.BOT_NAME)).replace("{{URL}}", html.escape(config.PUBLIC_URL))
        return HTMLResponse(text, headers=SECURITY)

    @router.get("/manifest.webmanifest")
    async def manifest() -> JSONResponse:  # lets people add the chat to their phone's home screen
        icons = [{"src": f"/chat/icon-{n}.png", "sizes": f"{n}x{n}", "type": "image/png"} for n in (192, 512)]
        return JSONResponse({"name": config.BOT_NAME, "short_name": config.BOT_NAME, "start_url": "/chat",
                             "scope": "/chat", "display": "standalone", "background_color": "#f4f5f8",
                             "theme_color": "#1f3a5f", "icons": icons}, media_type="application/manifest+json")

    @router.get("/api/me")
    async def me(request: Request) -> JSONResponse:
        uid = _cookie_uid(request)
        new = uid is None
        if new:
            uid = -(secrets.randbits(59) + 1)
        sess = await _session(uid, new)
        try:
            telegram = telegram_username()
        except Exception:  # noqa: BLE001 - Telegram is not connected yet
            telegram = None
        resp = JSONResponse({
            "bot": config.BOT_NAME, "locked": _locked(sess), "language": sess.lang, "limit": config.DAILY_LIMIT,
            "languages": [{"code": c, "name": i["native"]} for c, i in LANGUAGES.items()],
            "telegram": f"https://t.me/{telegram}" if telegram else None,
        }, headers={"Cache-Control": "no-store"})
        resp.set_cookie(COOKIE, f"{uid}.{_sign(uid)}", max_age=365 * 86400, path="/chat", httponly=True,
                        samesite="lax", secure=config.PUBLIC_URL.startswith("https"))
        return resp

    @router.post("/api/code")
    async def code(request: Request) -> JSONResponse:
        sess = await _visitor(request)
        if isinstance(sess, JSONResponse):
            return sess
        if not _allow(f"code:{_address(request)}", 10, 3600):
            return _error("Too many tries. Please wait an hour and try again.", 429)
        given = str((await _json(request)).get("code") or "").strip()
        if config.WEB_ACCESS_CODE and not hmac.compare_digest(given.encode(), config.WEB_ACCESS_CODE.encode()):
            return _error("That code is not correct. Please check with the person who shared this link.", 403, "code")
        sess.allowed = True
        await _save(sess, is_allowed=True)
        return JSONResponse({"ok": True})

    @router.post("/api/language")
    async def language(request: Request) -> JSONResponse:
        sess = await _visitor(request)
        if isinstance(sess, JSONResponse):
            return sess
        value = (await _json(request)).get("language")
        if value != "auto" and value not in LANGUAGES:
            return _error("Unknown language.", 400)
        if not _allow(f"lang:{_address(request)}", 60, 3600):
            return _error("Please wait a little and try again.", 429)
        sess.lang = value
        await _save(sess, language=value)
        return JSONResponse({"ok": True})

    @router.post("/api/clear")
    async def clear(request: Request) -> JSONResponse:
        sess = await _visitor(request)
        if isinstance(sess, JSONResponse):
            return sess
        sess.doc, sess.history = None, []
        for answer_id in [k for k, s in ANSWERS.items() if s.uid == sess.uid]:
            del ANSWERS[answer_id]
        return JSONResponse({"ok": True})

    @router.post("/api/ask")
    async def ask(request: Request) -> JSONResponse:
        sess = await _visitor(request)
        if isinstance(sess, JSONResponse):
            return sess
        if _locked(sess):
            return _error("Please enter your access code first.", 403, "code")
        if sess.busy:
            return _error("⏳ I am still working on your last question.", 409)
        if sum(j.status == "working" for j in JOBS.values()) >= MAX_ACTIVE_JOBS:
            return _error("⏳ Many people are asking right now. Please try again in half a minute.", 503)
        sess.busy = True
        started = False
        try:
            question, upload = await _read_form(request)
            message = await _over_limit(request, sess)
            if message:
                return _error(message, 429, "limit")
            if not sess.known:
                await _save(sess)
            job_id, job = secrets.token_urlsafe(12), Job(sess.uid)
            JOBS[job_id] = job
            _forget(JOB_MEMORY_SECONDS, lambda: JOBS.pop(job_id, None))
            task = asyncio.create_task(_run(job, sess, question, upload))
            _TASKS.add(task)
            task.add_done_callback(_TASKS.discard)
            started = True
            return JSONResponse({"job": job_id})
        except Say as exc:
            return _error(str(exc), 400)
        finally:
            if not started:
                sess.busy = False

    @router.get("/api/job/{job_id}")
    async def job_status(job_id: str, request: Request) -> JSONResponse:
        job = JOBS.get(job_id)
        if job is None or job.uid != _cookie_uid(request):
            return _error("This question is no longer in memory. Please ask it again.", 404)
        return JSONResponse({"status": job.status, "text": job.text, "heard": job.heard, "note": job.note,
                             "answer": job.result}, headers={"Cache-Control": "no-store"})

    @router.get("/api/out/{answer_id}/{kind}")
    async def out(answer_id: str, kind: str, request: Request) -> Response:
        saved = ANSWERS.get(answer_id)
        uid = _cookie_uid(request)
        if saved is None or saved.uid != uid:
            return _error("This answer has expired. Please ask the question again.", 404)
        if kind not in ("docx", "pdf", "voice", "flow", "page"):
            return _error("Unknown file type.", 404)
        if not _allow(f"out:{uid}", 40, 600):
            return _error("Please wait a few minutes before making more files.", 429)
        try:
            data, media, name, caption = await _make(kind, saved)
        except Say as exc:
            return _error(str(exc), 404)
        except ai.AIUnavailable:
            return _error(BUSY, 503)
        except Exception:  # noqa: BLE001
            log.exception("Making %s for the web failed", kind)
            return _error("😔 Sorry, I could not make that right now.", 500)
        return Response(data, media_type=media, headers={
            "Content-Disposition": f'attachment; filename="{name}"', "X-Caption": quote(caption[:300]),
            "X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"})

    @router.post("/api/feedback")
    async def feedback(request: Request) -> JSONResponse:
        sess = await _visitor(request)
        if isinstance(sess, JSONResponse):
            return sess
        body = await _json(request)
        saved = ANSWERS.get(str(body.get("id")))
        if saved is None or saved.uid != sess.uid:
            return _error("This answer has expired.", 404)
        if body.get("rating") not in (1, -1):
            return _error("Unknown rating.", 400)
        if _allow(f"fb:{sess.uid}", 40, 3600):
            try:
                await asyncio.to_thread(library.save_feedback, sess.uid, body["rating"],
                                        saved.answer.question, saved.answer.text)
            except Exception as exc:  # noqa: BLE001
                log.warning("Could not save web feedback: %s", exc)
        return JSONResponse({"ok": True})

    @router.get("/{name}")
    async def static(name: str) -> Response:
        if name not in FILES:
            return _error("Not found.", 404)
        return FileResponse(STATIC / name, media_type=FILES[name],
                            headers={"Cache-Control": "no-cache", "X-Content-Type-Options": "nosniff"})

    return router


async def _json(request: Request) -> dict:
    """A small JSON message from the page ({} if it is not valid)."""
    if int(request.headers.get("content-length") or 0) > 2000:
        return {}
    try:
        data = await request.json()
    except Exception:  # noqa: BLE001
        return {}
    return data if isinstance(data, dict) else {}


def main() -> None:
    """Only the web chat, on this laptop, without Telegram."""
    import uvicorn
    from fastapi import FastAPI

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    for noisy in ("httpx", "httpx2", "httpcore"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.include_router(create_router())
    print("Open http://localhost:8099/chat   (press Ctrl+C to stop)")
    uvicorn.run(app, host="127.0.0.1", port=8099, log_level="warning")


if __name__ == "__main__":
    main()
