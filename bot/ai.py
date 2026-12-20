"""
Talking to the free AI services.

- Groq    : writes answers, turns voice into text (Whisper), reads photos (vision)
- Gemini  : turns text into "embeddings" (number lists used for searching by meaning),
            and is the last backup for writing answers.

Free plans have daily limits, so every function here tries a list of models one
after another: if one model is out of quota, the next one is used.
"""
import base64
import io
import logging
import math
import time

from google import genai
from google.genai import types
from groq import Groq

from . import config
from .languages import from_whisper

log = logging.getLogger(__name__)

_groq: Groq | None = None
_gemini: genai.Client | None = None


class AIUnavailable(Exception):
    """Every model we tried failed (usually: free daily limit reached)."""


def groq() -> Groq:
    global _groq
    if _groq is None:
        if not config.GROQ_API_KEY:
            raise AIUnavailable("GROQ_API_KEY is missing in .env")
        _groq = Groq(api_key=config.GROQ_API_KEY, timeout=90, max_retries=1)
    return _groq


def gemini() -> genai.Client:
    global _gemini
    if _gemini is None:
        if not config.GEMINI_API_KEY:
            raise AIUnavailable("GEMINI_API_KEY is missing in .env")
        _gemini = genai.Client(api_key=config.GEMINI_API_KEY)
    return _gemini


def _short(exc: Exception) -> str:
    return f"{type(exc).__name__}: {str(exc)[:200]}"


# ---------------------------------------------------------------- writing text

def _groq_extra(model: str) -> dict:
    """Reasoning models 'think' before answering. We keep thinking short to save free tokens."""
    if "gpt-oss" in model:
        return {"reasoning_effort": "low", "include_reasoning": False}
    if "qwen" in model:
        return {"reasoning_effort": "none"}
    return {}


def _groq_chat(model: str, system: str, user: str, max_tokens: int, temperature: float) -> str:
    messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
    base = {"model": model, "messages": messages, "max_completion_tokens": max_tokens, "temperature": temperature}
    extra = _groq_extra(model)
    try:
        resp = groq().chat.completions.create(**base, **extra)
    except Exception as exc:  # the model may not accept the thinking settings - try without them
        if extra and getattr(exc, "status_code", None) == 400:
            resp = groq().chat.completions.create(**base)
        else:
            raise
    return (resp.choices[0].message.content or "").strip()


def _gemini_chat(model: str, system: str, user: str, max_tokens: int, temperature: float) -> str:
    resp = gemini().models.generate_content(
        model=model,
        contents=user,
        config=types.GenerateContentConfig(
            system_instruction=system,
            temperature=temperature,
            # Gemini models also "think"; give them room so the answer is not cut off.
            max_output_tokens=max_tokens + 3000,
        ),
    )
    return (resp.text or "").strip()


def chat(system: str, user: str, *, private: bool = False, max_tokens: int = 1800,
         temperature: float = 0.2, models: list[str] | None = None) -> tuple[str, str]:
    """
    Ask an AI model. Returns (answer_text, model_name).

    private=True means the text contains the user's own document. Such text is only
    sent to Groq, never to the free Gemini plan (which may use data to improve Google's
    products) unless ALLOW_GEMINI_FOR_PRIVATE_FILES=yes.
    """
    errors = []
    for model in models or config.GROQ_CHAT_MODELS:
        try:
            text = _groq_chat(model, system, user, max_tokens, temperature)
            if text:
                return text, model
            errors.append(f"{model}: empty answer")
        except Exception as exc:  # noqa: BLE001 - try the next model
            log.warning("Groq model %s failed: %s", model, _short(exc))
            errors.append(f"{model}: {_short(exc)}")

    if models is None and config.GEMINI_API_KEY and (not private or config.ALLOW_GEMINI_FOR_PRIVATE_FILES):
        for model in config.GEMINI_CHAT_MODELS:
            try:
                text = _gemini_chat(model, system, user, max_tokens, temperature)
                if text:
                    return text, model
            except Exception as exc:  # noqa: BLE001
                log.warning("Gemini model %s failed: %s", model, _short(exc))
                errors.append(f"{model}: {_short(exc)}")
    raise AIUnavailable(" | ".join(errors) or "no model configured")


# ---------------------------------------------------------------- voice -> text

def transcribe(audio: bytes, filename: str, language: str | None = None) -> tuple[str, str | None]:
    """Voice note -> (text, language code or None). Uses Groq Whisper."""
    errors = []
    for model in config.GROQ_WHISPER_MODELS:
        try:
            kwargs = {"file": (filename, audio), "model": model, "response_format": "verbose_json", "temperature": 0}
            if language:
                kwargs["language"] = language
            resp = groq().audio.transcriptions.create(**kwargs)
            text = (getattr(resp, "text", "") or "").strip()
            detected = getattr(resp, "language", None)
            if detected is None and getattr(resp, "model_extra", None):
                detected = resp.model_extra.get("language")
            return text, from_whisper(detected) or language
        except Exception as exc:  # noqa: BLE001
            log.warning("Whisper model %s failed: %s", model, _short(exc))
            errors.append(f"{model}: {_short(exc)}")
    raise AIUnavailable(" | ".join(errors))


# ---------------------------------------------------------------- image -> text

def _jpeg(image: bytes, max_side: int = 1800) -> bytes:
    """Make any picture a reasonably small JPEG (the AI limit is 20 MB per request)."""
    from PIL import Image

    img = Image.open(io.BytesIO(image))
    img = img.convert("RGB")
    img.thumbnail((max_side, max_side))
    out = io.BytesIO()
    img.save(out, format="JPEG", quality=85)
    return out.getvalue()


OCR_PROMPT = (
    "Read this document image carefully. Copy out ALL the text exactly as written, in its original "
    "language and script, keeping headings, numbering and paragraphs. If something is handwritten or "
    "unclear, write [unclear]. If there is no text, describe the image in 2-3 lines. Output only the text."
)


def read_images(images: list[bytes]) -> str:
    """Photos / scanned pages -> text, using a Groq vision model (max 3 images per request)."""
    texts = []
    for start in range(0, len(images), 3):
        content = [{"type": "text", "text": OCR_PROMPT}]
        for img in images[start:start + 3]:
            b64 = base64.b64encode(_jpeg(img)).decode()
            content.append({"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}})
        texts.append(_read_one_batch(content, images[start:start + 3]))
    return "\n\n".join(t for t in texts if t).strip()


def _read_one_batch(content: list, raw_images: list[bytes]) -> str:
    model = config.GROQ_VISION_MODEL
    base = {"model": model, "messages": [{"role": "user", "content": content}],
            "max_completion_tokens": 4000, "temperature": 0}
    try:
        try:
            resp = groq().chat.completions.create(**base, **_groq_extra(model))
        except Exception as exc:
            if getattr(exc, "status_code", None) == 400 and _groq_extra(model):
                resp = groq().chat.completions.create(**base)
            else:
                raise
        return (resp.choices[0].message.content or "").strip()
    except Exception as exc:  # noqa: BLE001
        log.warning("Vision model %s failed: %s", model, _short(exc))
        if config.ALLOW_GEMINI_FOR_PRIVATE_FILES and config.GEMINI_API_KEY:
            parts = [types.Part.from_bytes(data=_jpeg(img), mime_type="image/jpeg") for img in raw_images]
            for gmodel in config.GEMINI_CHAT_MODELS:
                try:
                    resp = gemini().models.generate_content(model=gmodel, contents=[OCR_PROMPT, *parts])
                    return (resp.text or "").strip()
                except Exception as gexc:  # noqa: BLE001
                    log.warning("Gemini vision %s failed: %s", gmodel, _short(gexc))
        raise AIUnavailable(_short(exc)) from exc


# ---------------------------------------------------------------- embeddings

def _normalise(vec: list[float]) -> list[float]:
    size = math.sqrt(sum(v * v for v in vec)) or 1.0
    return [v / size for v in vec]


def embed(texts: list[str], *, query: bool = False, patient: bool = False) -> list[list[float]]:
    """
    Turn texts into 768-number vectors so we can search by meaning.
    query=True for a user's question, False for book passages.
    patient=True waits and retries when the free per-minute limit is hit (used when loading books).
    """
    model = config.GEMINI_EMBED_MODEL
    if model.startswith("gemini-embedding-2"):
        # This newer model takes no task_type; it wants a short prefix instead.
        prefixed = [f"task: search result | query: {t}" if query else f"title: none | text: {t}" for t in texts]
        contents = [types.Content(parts=[types.Part(text=p)]) for p in prefixed]
        cfg = types.EmbedContentConfig(output_dimensionality=config.EMBED_DIM)
    else:
        contents = texts
        cfg = types.EmbedContentConfig(
            output_dimensionality=config.EMBED_DIM,
            task_type="RETRIEVAL_QUERY" if query else "RETRIEVAL_DOCUMENT",
        )

    attempts = 8 if patient else 2
    for attempt in range(1, attempts + 1):
        try:
            resp = gemini().models.embed_content(model=model, contents=contents, config=cfg)
            vectors = [_normalise(list(e.values)) for e in resp.embeddings]
            if len(vectors) != len(texts):
                raise AIUnavailable(f"asked for {len(texts)} embeddings, got {len(vectors)}")
            return vectors
        except AIUnavailable:
            raise
        except Exception as exc:  # noqa: BLE001
            if "PerDay" in str(exc):  # the DAILY free limit is used up - waiting a minute won't help
                raise AIUnavailable("Gemini daily free limit reached (resets around 1:30 PM India time)") from exc
            busy = "429" in str(exc) or "RESOURCE_EXHAUSTED" in str(exc) or "503" in str(exc)
            if attempt == attempts or not busy:
                raise AIUnavailable(f"embedding failed: {_short(exc)}") from exc
            wait = min(65, 10 * attempt) if patient else 3
            log.info("Embedding limit reached, waiting %ss (try %s/%s)", wait, attempt, attempts)
            time.sleep(wait)
    raise AIUnavailable("embedding failed")
