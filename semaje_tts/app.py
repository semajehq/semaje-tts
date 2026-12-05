"""semaje TTS service — open-source text-to-speech. See contract.md."""
from __future__ import annotations

import asyncio
import hmac
import http.client
import json
import logging
import re
import threading
import time
import uuid
from collections import OrderedDict

from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, PlainTextResponse, Response
from pydantic import BaseModel, Field
from starlette.exceptions import HTTPException as StarletteHTTPException

from semaje_languages import UnknownLanguage, registry

from . import __version__, catalog, config, health as health_mod, metrics
from .encode import FORMATS, EncoderUnavailable, FormatError, encode
from .engines.base import Synth
from .text import TextError, chunk, validate

VERSION = __version__


class JsonFormatter(logging.Formatter):
    def format(self, record):
        payload = {"ts": round(record.created, 3), "level": record.levelname.lower(), "service": "tts",
                   "msg": record.getMessage(), **(getattr(record, "fields", {}) or {})}
        return json.dumps(payload, default=str, ensure_ascii=False)


log = logging.getLogger("semaje.tts")
if not log.handlers:
    _h = logging.StreamHandler()
    _h.setFormatter(JsonFormatter())
    log.addHandler(_h)
    log.setLevel(config.LOG_LEVEL.upper())
    log.propagate = False


def _log(level, msg, **fields):
    log.log(level, msg, extra={"fields": fields})


class VoiceUnavailable(Exception):
    """The chosen voice exists in the catalog but cannot be loaded here (503)."""
    status = 503
    code = "voice_unavailable"


# ── Loaded-voice cache (LRU, bounded so RAM stays predictable) ───
class SynthCache:
    def __init__(self, size: int):
        self.size = max(1, size)
        self.lock = threading.Lock()
        self.items: OrderedDict[str, Synth] = OrderedDict()

    def get(self, voice: catalog.Voice) -> Synth:
        with self.lock:
            synth = self.items.get(voice.id)
            if synth is not None:
                self.items.move_to_end(voice.id)
                return synth
        synth = make_synth(voice)
        try:
            synth.load()
        except VoiceUnavailable:
            raise
        except (FileNotFoundError, PermissionError) as exc:
            if getattr(exc, "filename", None) is None:  # raised by our engines with an operator-facing message
                raise VoiceUnavailable(str(exc)) from exc
            _log(logging.ERROR, "voice.load_failed", voice=voice.id, error=f"{exc.__class__.__name__}: {exc}")
            raise VoiceUnavailable(f"Voice {voice.id} could not be loaded; see the service log.") from exc
        except Exception as exc:  # noqa: BLE001 - a corrupt model or failed download is not a 500
            _log(logging.ERROR, "voice.load_failed", voice=voice.id, error=f"{exc.__class__.__name__}: {exc}")
            raise VoiceUnavailable(f"Voice {voice.id} could not be loaded; see the service log.") from exc
        with self.lock:
            self.items[voice.id] = synth
            self.items.move_to_end(voice.id)
            while len(self.items) > self.size:
                self.items.popitem(last=False)
        return synth

    def loaded(self) -> list[str]:
        with self.lock:
            return list(self.items.keys())


def make_synth(voice: catalog.Voice) -> Synth:
    if voice.engine in ("piper", "custom"):
        from .engines.piper_engine import PiperSynth
        return PiperSynth(voice, config.VOICE_DIR)
    if voice.engine == "mms":
        if not health_mod.mms_runtime():
            raise VoiceUnavailable(
                "The MMS-TTS runtime is not installed in this image. Use the "
                f"ghcr.io/semajehq/semaje-tts:{VERSION}-mms image or build with --build-arg MMS=1.")
        from .engines.mms_engine import MmsSynth
        return MmsSynth(voice, config.VOICE_DIR)
    raise ValueError(f"unknown engine {voice.engine}")


def servable_installed(installed: set[str]) -> int:
    """Installed voices this deployment may actually serve: license-blocked ones do not count,
    MMS models already in the cache do (when allowed and the runtime is present)."""
    blocked = set() if config.ALLOW_NONCOMMERCIAL else \
        {v.id for v in catalog.piper_voices() if v.noncommercial} | \
        {v.id for v in catalog.custom_voices() if v.noncommercial}
    count = len(installed - blocked)
    if config.ALLOW_NONCOMMERCIAL and health_mod.mms_runtime():
        count += len(health_mod.cached_mms_models(config.VOICE_DIR / "mms"))
    return count


def installed_ids() -> set[str]:
    from .engines.piper_engine import is_installed
    return {v.id for v in catalog.piper_voices() if is_installed(v, config.VOICE_DIR)} | \
           {v.id for v in catalog.custom_voices()}


cache = SynthCache(config.MAX_LOADED_VOICES)
_slots = asyncio.Semaphore(config.MAX_CONCURRENCY)

app = FastAPI(title="semaje TTS", version=VERSION)
PUBLIC_PATHS = {"/health/live", "/health", "/health/ready"}
# A caller-supplied x-request-id is echoed into headers and logs; anything else is replaced.
REQUEST_ID = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")


def request_id_from(raw: str | None) -> str:
    return raw if raw and REQUEST_ID.fullmatch(raw) else uuid.uuid4().hex


def token_ok(header: str, token: str) -> bool:
    """Constant-time bearer check (hmac.compare_digest over equal-type bytes)."""
    return hmac.compare_digest(header.encode("utf-8"), f"Bearer {token}".encode("utf-8"))


class PayloadTooLarge(StarletteHTTPException):
    def __init__(self, limit: int):
        super().__init__(413, f"Request body exceeds {limit} bytes (TTS_MAX_BODY_BYTES).")


class BodyLimit:
    """Bound request bodies while they stream in, so chunked uploads are capped too.

    Raised as an HTTPException because FastAPI turns any other error during body
    reading into a 400; the HTTPException handler below gives it the contract shape.
    """

    def __init__(self, app):
        self.inner = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.inner(scope, receive, send)
        limit = config.MAX_BODY_BYTES
        seen = 0

        async def guarded():
            nonlocal seen
            message = await receive()
            if message["type"] == "http.request":
                seen += len(message.get("body", b""))
                if seen > limit:
                    raise PayloadTooLarge(limit)
            return message

        await self.inner(scope, guarded, send)


app.add_middleware(BodyLimit)


@app.middleware("http")
async def request_context(request: Request, call_next):
    request_id = request_id_from(request.headers.get("x-request-id"))
    request.state.request_id = request_id
    if config.API_TOKEN and request.url.path not in PUBLIC_PATHS:
        if not token_ok(request.headers.get("authorization", ""), config.API_TOKEN):
            _log(logging.WARNING, "http.unauthorized", requestId=request_id, method=request.method,
                 path=request.url.path)
            return JSONResponse({"error": "Missing or wrong bearer token (TTS_API_TOKEN).", "code": "unauthorized",
                                 "requestId": request_id},
                                status_code=401, headers={"x-request-id": request_id, "www-authenticate": "Bearer"})
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > config.MAX_BODY_BYTES:
        return _error(request, 413, str(PayloadTooLarge(config.MAX_BODY_BYTES).detail), "payload_too_large")
    started = time.perf_counter()
    response = await call_next(request)
    response.headers["x-request-id"] = request_id
    if request.url.path not in ("/health/live", "/metrics"):
        _log(logging.INFO, "http", requestId=request_id, method=request.method, path=request.url.path,
             status=response.status_code, ms=round((time.perf_counter() - started) * 1000, 1))
    return response


def _rid(request: Request) -> str:
    return getattr(request.state, "request_id", None) or request_id_from(request.headers.get("x-request-id"))


def _error(request: Request, status: int, message: str, code: str, headers=None) -> JSONResponse:
    rid = _rid(request)
    return JSONResponse({"error": message, "code": code, "requestId": rid},
                        status_code=status, headers={"x-request-id": rid, **(headers or {})})


HTTP_CODES = {404: "not_found", 405: "method_not_allowed", 413: "payload_too_large"}


@app.exception_handler(StarletteHTTPException)
async def http_error(request: Request, exc: StarletteHTTPException):
    return _error(request, exc.status_code, str(exc.detail), HTTP_CODES.get(exc.status_code, "http_error"),
                  headers=dict(exc.headers or {}))


@app.exception_handler(RequestValidationError)
async def validation_error(request: Request, exc: RequestValidationError):
    problems = "; ".join(f"{'.'.join(str(p) for p in e.get('loc', ()) if p != 'body') or 'body'}: {e.get('msg')}"
                         for e in exc.errors()[:5])
    return _error(request, 422, f"Invalid request: {problems}", "invalid_request")


@app.exception_handler(Exception)
async def unexpected_error(request: Request, exc: Exception):
    """Last resort for any route: contract envelope, details only in the log."""
    rid = _rid(request)
    _log(logging.ERROR, "unhandled", requestId=rid, path=request.url.path, error=f"{exc.__class__.__name__}: {exc}")
    return _error(request, 500, f"Internal error; see the service log for requestId {rid}.", "internal")


@app.get("/health/live")
def live():
    return {"ok": True}


@app.get("/health")
@app.get("/health/ready")
def health(request: Request):
    installed = installed_ids()
    servable = servable_installed(installed)
    report = health_mod.readiness(
        installed=servable, auto_download=config.AUTO_DOWNLOAD,
        voice_dir_writable=health_mod.writable(config.VOICE_DIR), ffmpeg=health_mod.ffmpeg_ok(),
        mms_runtime=health_mod.mms_runtime(), allow_noncommercial=config.ALLOW_NONCOMMERCIAL,
    )
    body = {
        "ok": report["ready"],
        **report,
        "version": VERSION,
        "allowNoncommercial": config.ALLOW_NONCOMMERCIAL,
        "autoDownload": config.AUTO_DOWNLOAD,
        "loadedVoices": cache.loaded(),
        "installedVoices": len(installed),
        "servableVoices": servable,
        "platform": health_mod.platform_info(),
    }
    if config.API_TOKEN and not token_ok(request.headers.get("authorization", ""), config.API_TOKEN):
        # Public for orchestrators, but without the token only the verdict is shown, not the inventory.
        body = {k: body[k] for k in ("ok", "ready", "version", "allowNoncommercial")}
    return JSONResponse(body, status_code=200 if report["ready"] else 503)


@app.get("/metrics")
def prometheus():
    return PlainTextResponse(metrics.render(), media_type=metrics.CONTENT_TYPE)


@app.get("/voices")
def voices(request: Request, language: str = ""):
    try:
        lang = registry().resolve(language) if language else None
    except UnknownLanguage as exc:
        return _error(request, 400, str(exc), exc.code)
    installed = installed_ids()
    mms_cached = {f"mms:{code}" for code in health_mod.cached_mms_models(config.VOICE_DIR / "mms")} \
        if config.ALLOW_NONCOMMERCIAL and health_mod.mms_runtime() else set()
    rows = []
    for v in catalog.all_voices():
        if lang and v.language != lang.code:
            continue
        rows.append({**v.to_dict(), "installed": v.id in installed or v.id in mms_cached})
    covered = sorted({r["language"] for r in rows})
    return {"count": len(rows), "languages": len(covered), "allowNoncommercial": config.ALLOW_NONCOMMERCIAL,
            "voices": rows}


class VoiceRequest(BaseModel):
    voice: str = Field(..., max_length=200)


@app.post("/voices/download")
def download_voice(req: VoiceRequest, request: Request):
    from .engines.piper_engine import download
    voice = next((v for v in catalog.piper_voices() if v.id == req.voice), None)
    if voice is None:
        return _error(request, 404, f"Unknown Piper voice {req.voice[:80]!r}", "no_voice")
    try:
        download(voice, config.VOICE_DIR)
    except (OSError, http.client.HTTPException) as exc:
        _log(logging.ERROR, "voice.download_failed", requestId=_rid(request), voice=voice.id,
             error=f"{exc.__class__.__name__}: {exc}")
        return _error(request, 502, f"Download of {voice.id} failed; see the service log.", "download_failed")
    return {"ok": True, "voice": voice.id}


class SynthesizeRequest(BaseModel):
    # Strict: "1.5" is not a speed and true is not speaker 1 (422, not a coerced synthesis).
    text: str = Field(..., strict=True)
    language: str | None = Field(None, max_length=64, strict=True)
    voice: str | None = Field(None, max_length=200, strict=True)
    format: str = Field("wav", strict=True)
    speed: float = Field(1.0, ge=0.25, le=4.0, strict=True)
    speaker: int | None = Field(None, ge=0, strict=True)


def _synthesize_blocking(req: SynthesizeRequest):
    text = validate(req.text, config.MAX_CHARS)
    if req.format.lower() not in FORMATS:  # fail before spending CPU on synthesis
        raise FormatError(f"Unsupported format {req.format[:32]!r}; use one of {', '.join(FORMATS)}.")
    voice = catalog.choose_voice(req.language, req.voice, catalog.all_voices(), config.ALLOW_NONCOMMERCIAL,
                                 installed_ids())
    speaker = req.speaker if req.speaker is not None else voice.default_speaker
    if speaker is not None and speaker >= max(1, voice.speakers):
        raise TextError(f"Voice {voice.id} has {voice.speakers} speaker(s); speaker {speaker} does not exist.")
    started = time.perf_counter()
    synth = cache.get(voice)
    chunks = chunk(text, config.CHUNK_CHARS)
    audio = synth.synthesize(chunks, speed=req.speed, speaker=speaker)
    if audio.duration <= 0:
        raise TextError(f"Voice {voice.id} produced no speech for this text; nothing in it is pronounceable "
                        "for that voice (check the language and script).")
    data, mime = encode(audio.samples, audio.sample_rate, req.format.lower())
    elapsed = time.perf_counter() - started
    metrics.CHARS.labels(voice.engine).inc(len(text))
    metrics.AUDIO_SECONDS.labels(voice.engine).inc(audio.duration)
    metrics.LATENCY.labels(voice.engine).observe(elapsed)
    return voice, audio, data, mime, elapsed, len(text), len(chunks), speaker


def _release_when_done(future: asyncio.Future) -> None:
    """The slot is held until the worker thread really ends, so a timed-out request
    never lets more than TTS_MAX_CONCURRENCY syntheses run at once."""
    _slots.release()
    if not future.cancelled():
        future.exception()  # mark retrieved; a late failure after a 504 is already answered


@app.post("/synthesize")
async def synthesize(req: SynthesizeRequest, request: Request):
    rid = _rid(request)
    try:
        await asyncio.wait_for(_slots.acquire(), timeout=config.QUEUE_TIMEOUT_SEC)
    except asyncio.TimeoutError:
        metrics.REJECTED.inc()
        _log(logging.WARNING, "synthesize.rejected", requestId=rid, status=503, code="busy")
        return _error(request, 503, "TTS is at capacity; retry shortly.", "busy", {"Retry-After": "10"})
    work = asyncio.ensure_future(run_in_threadpool(_synthesize_blocking, req))
    work.add_done_callback(_release_when_done)
    try:
        voice, audio, data, mime, elapsed, chars, chunks, speaker = await asyncio.wait_for(
            asyncio.shield(work), timeout=config.SYNTH_TIMEOUT_SEC)
    except asyncio.TimeoutError:
        metrics.REQUESTS.labels("none", "timeout").inc()
        _log(logging.ERROR, "synthesize.timeout", requestId=rid, limitSec=config.SYNTH_TIMEOUT_SEC)
        return _error(request, 504, f"Synthesis took longer than {config.SYNTH_TIMEOUT_SEC:g} s "
                                    "(TTS_SYNTH_TIMEOUT_SEC); send shorter text.", "timeout")
    except (TextError, FormatError, UnknownLanguage) as exc:
        return _reject(request, 400, str(exc), exc.code)
    except catalog.VoiceError as exc:
        return _reject(request, exc.status, exc.message, exc.code)
    except (VoiceUnavailable, EncoderUnavailable) as exc:
        return _reject(request, 503, str(exc), exc.code)
    except Exception as exc:  # noqa: BLE001
        metrics.REQUESTS.labels("none", "error").inc()
        _log(logging.ERROR, "synthesize.failed", requestId=rid, error=f"{exc.__class__.__name__}: {exc}")
        return _error(request, 500, f"Internal error; see the service log for requestId {rid}.", "internal")
    metrics.REQUESTS.labels(voice.engine, "ok").inc()
    _log(logging.INFO, "synthesize", requestId=rid, voice=voice.id, engine=voice.engine, language=voice.language,
         speaker=speaker, format=req.format, chars=chars, chunks=chunks, audioSec=audio.duration,
         synthMs=round(elapsed * 1000), bytes=len(data), commercialUse=voice.license.get("commercialUse"))
    return Response(content=data, media_type=mime, headers={
        "x-request-id": rid,
        "x-semaje-voice": voice.id,
        "x-semaje-engine": voice.engine,
        "x-semaje-language": voice.language,
        "x-semaje-duration": f"{audio.duration:.3f}",
        "x-semaje-license": json.dumps(voice.license, separators=(",", ":"), ensure_ascii=True),
        "x-semaje-synthesis-ms": f"{elapsed * 1000:.0f}",
    })


def _reject(request: Request, status: int, message: str, code: str) -> JSONResponse:
    metrics.REQUESTS.labels("none", code).inc()
    _log(logging.INFO, "synthesize.rejected", requestId=_rid(request), status=status, code=code)
    return _error(request, status, message, code)


def main():
    import uvicorn
    uvicorn.run(app, host=config.HOST, port=config.PORT, log_level="warning",
                timeout_graceful_shutdown=config.SHUTDOWN_GRACE_SEC)


if __name__ == "__main__":
    main()
