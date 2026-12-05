"""Gate tests: TTS HTTP surface with a fake synthesizer (no model, no network)."""
import asyncio
import io
import json
import logging
import time
import wave

import numpy as np
import pytest
from fastapi.testclient import TestClient

import semaje_tts.app as tts_app
from semaje_tts import config, health
from semaje_tts.engines.base import Audio, Synth

REAL_MAKE_SYNTH = tts_app.make_synth


class FakeSynth(Synth):
    engine = "fake"
    delay = 0.0
    seconds_per_chunk = 0.5
    fail_load: Exception | None = None
    fail_synth: Exception | None = None

    def __init__(self, voice):
        self.voice = voice
        self.calls = []

    def load(self):
        if FakeSynth.fail_load:
            raise FakeSynth.fail_load

    def synthesize(self, chunks, speed=1.0, speaker=None):
        if FakeSynth.fail_synth:
            raise FakeSynth.fail_synth
        time.sleep(FakeSynth.delay)
        self.calls.append((chunks, speed))
        n = int(22050 * FakeSynth.seconds_per_chunk * len(chunks))
        return Audio((0.3 * np.sin(np.arange(n) / 8.0)).astype(np.float32), 22050)


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(FakeSynth, "delay", 0.0)
    monkeypatch.setattr(FakeSynth, "seconds_per_chunk", 0.5)
    monkeypatch.setattr(FakeSynth, "fail_load", None)
    monkeypatch.setattr(FakeSynth, "fail_synth", None)
    monkeypatch.setattr(tts_app, "make_synth", lambda voice: FakeSynth(voice))
    monkeypatch.setattr(tts_app, "installed_ids", lambda: set())
    monkeypatch.setattr(tts_app, "cache", tts_app.SynthCache(2))
    monkeypatch.setattr(tts_app, "_slots", asyncio.Semaphore(config.MAX_CONCURRENCY))
    monkeypatch.setattr(config, "API_TOKEN", "")
    monkeypatch.setattr(config, "ALLOW_NONCOMMERCIAL", False)
    monkeypatch.setattr(config, "AUTO_DOWNLOAD", True)
    with TestClient(tts_app.app) as c:  # one event loop for the whole test, as in production
        yield c


def assert_contract_error(r, status, code):
    assert r.status_code == status, r.text
    body = r.json()
    assert set(body) == {"error", "code", "requestId"}, body
    assert body["code"] == code and body["error"]
    assert r.headers["x-request-id"] == body["requestId"]


# ── health ─────────────────────────────────────────────────────────────
def test_health(client):
    assert client.get("/health/live").json() == {"ok": True}
    body = client.get("/health").json()
    assert body["ok"] is True and body["ready"] is True and body["allowNoncommercial"] is False
    assert body["platform"]["arch"] and body["engines"]["piper"] is True
    assert body["version"] == tts_app.VERSION


def test_health_is_503_when_nothing_can_be_served(client, monkeypatch):
    monkeypatch.setattr(config, "AUTO_DOWNLOAD", False)
    r = client.get("/health")
    assert r.status_code == 503 and r.json()["ok"] is False
    assert "TTS_AUTO_DOWNLOAD" in r.json()["problems"][0]
    assert client.get("/health/ready").status_code == 503
    assert client.get("/health/live").status_code == 200  # liveness never depends on voices


def test_health_counts_only_voices_the_license_settings_allow(client, monkeypatch):
    monkeypatch.setattr(config, "AUTO_DOWNLOAD", False)
    monkeypatch.setattr(tts_app, "installed_ids", lambda: {"en_US-lessac-high"})  # research-only
    r = client.get("/health")
    assert r.status_code == 503 and r.json()["installedVoices"] == 1 and r.json()["servableVoices"] == 0
    monkeypatch.setattr(config, "ALLOW_NONCOMMERCIAL", True)
    assert client.get("/health").status_code == 200


def test_health_counts_cached_mms_models(client, monkeypatch, tmp_path):
    model = tmp_path / "mms" / "models--facebook--mms-tts-kik"
    snap = model / "snapshots" / "abc"
    snap.mkdir(parents=True)
    (model / "refs").mkdir()
    (model / "refs" / "main").write_text("abc")
    (snap / "config.json").write_text("{}")
    (snap / "vocab.json").write_text("{}")
    monkeypatch.setattr(config, "VOICE_DIR", tmp_path)
    monkeypatch.setattr(config, "AUTO_DOWNLOAD", False)
    monkeypatch.setattr(config, "ALLOW_NONCOMMERCIAL", True)
    monkeypatch.setattr(health, "mms_runtime", lambda: True)
    assert client.get("/health").json()["servableVoices"] == 0  # interrupted download: no weights yet
    (snap / "model.safetensors").write_bytes(b"x")
    (model / "refs" / "main").write_text("stale-sha")
    assert client.get("/health").json()["servableVoices"] == 0  # ref points at a missing snapshot
    (model / "refs" / "main").write_text("abc\n")
    monkeypatch.setattr(config, "AUTO_DOWNLOAD", False)
    monkeypatch.setattr(config, "ALLOW_NONCOMMERCIAL", True)
    monkeypatch.setattr(health, "mms_runtime", lambda: True)
    body = client.get("/health").json()
    assert body["ready"] is True and body["servableVoices"] == 1
    rows = client.get("/voices", params={"language": "kik"}).json()["voices"]
    assert next(v for v in rows if v["id"] == "mms:kik")["installed"] is True
    bad = tmp_path / "mms" / "models--facebook--mms-tts-xyz" / "refs"
    bad.mkdir(parents=True)
    (bad / "main").write_bytes(b"\xff\xfe")  # corrupt ref: skipped, not a 500
    assert client.get("/voices", params={"language": "kik"}).status_code == 200
    monkeypatch.setattr(health, "mms_runtime", lambda: False)  # base image reusing an MMS volume
    rows = client.get("/voices", params={"language": "kik"}).json()["voices"]
    assert all(not v["installed"] for v in rows if v["engine"] == "mms")
    monkeypatch.setattr(health, "mms_runtime", lambda: True)
    yor = client.get("/voices", params={"language": "yo"}).json()["voices"]
    assert next(v for v in yor if v["id"] == "mms:yor")["installed"] is False  # not cached, would download


def test_health_reports_missing_mms_runtime(client, monkeypatch):
    monkeypatch.setattr(config, "ALLOW_NONCOMMERCIAL", True)
    monkeypatch.setattr(health, "mms_runtime", lambda: False)
    body = client.get("/health").json()
    assert body["engines"]["mms"] is False and any("-mms image" in w for w in body["warnings"])


# ── synthesize: success contract ──────────────────────────────────────
def test_synthesize_returns_wav_with_provenance_headers(client):
    r = client.post("/synthesize", json={"text": "Good morning. Welcome.", "language": "en"},
                    headers={"x-request-id": "plat-123"})
    assert r.status_code == 200, r.text
    assert r.headers["content-type"] == "audio/wav"
    assert r.headers["x-request-id"] == "plat-123"
    assert r.headers["x-semaje-engine"] == "piper"
    assert r.headers["x-semaje-language"] == "eng_Latn"
    assert float(r.headers["x-semaje-duration"]) > 0
    assert int(r.headers["x-semaje-synthesis-ms"]) >= 0
    lic = json.loads(r.headers["x-semaje-license"])
    assert lic["engine"] == "GPL-3.0-or-later" and lic["commercialUse"] == "verify"
    with wave.open(io.BytesIO(r.content)) as wf:
        assert wf.getframerate() == 22050 and wf.getnchannels() == 1


MAGIC = {"wav": (b"RIFF", "audio/wav"), "mp3": (None, "audio/mpeg"), "ogg": (b"OggS", "audio/ogg"),
         "webm": (b"\x1a\x45\xdf\xa3", "audio/webm"), "flac": (b"fLaC", "audio/flac")}


@pytest.mark.parametrize("fmt", ["wav", "mp3", "ogg", "webm", "flac"])
def test_every_contract_format(client, fmt):
    """Every format in the platform client's union type (tts-client.ts SynthesizeInput.format)."""
    r = client.post("/synthesize", json={"text": "Hello there.", "language": "en", "format": fmt})
    assert r.status_code == 200, r.text
    magic, mime = MAGIC[fmt]
    assert r.headers["content-type"] == mime
    if magic:
        assert r.content.startswith(magic)
    else:
        assert r.content[:3] == b"ID3" or r.content[0] == 0xFF
    assert len(r.content) > 100


def test_platform_client_body_shape(client):
    """Exactly what tts-client.ts sends: no speaker, voice may be absent."""
    r = client.post("/synthesize", json={"text": "Hello.", "language": "en", "format": "mp3", "speed": 1.25})
    assert r.status_code == 200


# ── synthesize: error contract ────────────────────────────────────────
def test_license_gate_is_403(client):
    assert_contract_error(client.post("/synthesize", json={"text": "Wĩ mwega?", "language": "kik"}),
                          403, "license_noncommercial")


def test_swahili_default_is_license_gated(client):
    assert_contract_error(client.post("/synthesize", json={"text": "Habari", "language": "sw"}),
                          403, "license_noncommercial")


def test_no_voice_is_404(client):
    assert_contract_error(client.post("/synthesize", json={"text": "Kedu?", "language": "ig"}), 404, "no_voice")
    assert_contract_error(client.post("/synthesize", json={"text": "hi", "voice": "../../etc/passwd"}),
                          404, "no_voice")


@pytest.mark.parametrize("body,code", [
    ({"text": "", "language": "en"}, "invalid_text"),
    ({"text": "\x00\x01 ​", "language": "en"}, "invalid_text"),
    ({"text": "hi", "language": "klingon"}, "unknown_language"),
    ({"text": "hi", "language": "en", "format": "aiff"}, "invalid_format"),
    ({"text": "hi", "language": "en", "format": ""}, "invalid_format"),
    ({"text": "hi", "language": "en", "format": "x" * 100}, "invalid_format"),
    ({"text": "hi"}, "invalid_request"),                    # neither language nor voice
])
def test_bad_input_is_400(client, body, code):
    assert_contract_error(client.post("/synthesize", json=body), 400, code)


@pytest.mark.parametrize("kwargs", [
    {"json": {"text": "hi", "language": "en", "speed": 9}},
    {"json": {"text": "hi", "language": "en", "speed": 0.1}},
    {"json": {"language": "en"}},
    {"json": {"text": ["a"], "language": "en"}},
    {"json": {"text": "hi", "language": "en", "speaker": -1}},
    {"json": {"text": "hi", "language": "en", "speed": "1.5"}},
    {"json": {"text": "hi", "language": "en", "speaker": True}},
    {"json": {"text": 12, "language": "en"}},
    {"content": b"{not json", "headers": {"content-type": "application/json"}},
])
def test_validation_errors_use_the_contract_shape(client, kwargs):
    assert_contract_error(client.post("/synthesize", **kwargs), 422, "invalid_request")


def test_integer_speed_is_accepted(client):
    assert client.post("/synthesize", json={"text": "hi", "language": "en", "speed": 1}).status_code == 200


def test_unexpected_errors_on_any_route_use_the_contract_shape(client, monkeypatch):
    def boom():
        raise PermissionError(13, "Permission denied", "/srv/secret")
    monkeypatch.setattr(tts_app, "installed_ids", boom)
    with TestClient(tts_app.app, raise_server_exceptions=False) as c:
        r = c.get("/voices", headers={"x-request-id": "r-500"})
    assert_contract_error(r, 500, "internal")
    assert r.json()["requestId"] == "r-500" and "/srv/secret" not in r.text


def test_text_limit(client, monkeypatch):
    monkeypatch.setattr(config, "MAX_CHARS", 10)
    r = client.post("/synthesize", json={"text": "this is too long", "language": "en"})
    assert_contract_error(r, 400, "invalid_text")
    assert "TTS_MAX_CHARS" in r.json()["error"]


def test_speaker_out_of_range_is_400(client):
    r = client.post("/synthesize", json={"text": "hi", "language": "en", "speaker": 5})
    assert_contract_error(r, 400, "invalid_text")
    assert "speaker" in r.json()["error"]


def test_unpronounceable_text_is_400_not_empty_audio(client, monkeypatch):
    monkeypatch.setattr(FakeSynth, "seconds_per_chunk", 0.0)
    r = client.post("/synthesize", json={"text": "🙂🙂🙂", "language": "en"})
    assert_contract_error(r, 400, "invalid_text")


def test_unknown_route_and_method_use_the_contract_shape(client):
    assert_contract_error(client.get("/nope"), 404, "not_found")
    r = client.get("/synthesize")
    assert_contract_error(r, 405, "method_not_allowed")
    assert r.headers["allow"] == "POST"


# ── robustness ────────────────────────────────────────────────────────
def test_internal_error_does_not_leak_details(client, monkeypatch):
    monkeypatch.setattr(FakeSynth, "fail_synth", RuntimeError("/secret/path/model.onnx exploded"))
    r = client.post("/synthesize", json={"text": "hi", "language": "en"})
    assert_contract_error(r, 500, "internal")
    assert "secret" not in r.text and r.json()["requestId"] in r.json()["error"]


@pytest.mark.parametrize("exc", [FileNotFoundError("not installed"), RuntimeError("corrupt onnx"),
                                 OSError("download failed")])
def test_voice_load_failures_are_503(client, monkeypatch, exc):
    monkeypatch.setattr(FakeSynth, "fail_load", exc)
    assert_contract_error(client.post("/synthesize", json={"text": "hi", "language": "en"}),
                          503, "voice_unavailable")


def test_os_errors_do_not_leak_server_paths(client, monkeypatch):
    monkeypatch.setattr(FakeSynth, "fail_load", PermissionError(13, "Permission denied", "/srv/secret/voices/x.onnx"))
    r = client.post("/synthesize", json={"text": "hi", "language": "en"})
    assert_contract_error(r, 503, "voice_unavailable")
    assert "/srv/secret" not in r.text


def test_mms_without_runtime_is_503_with_remedy(client, monkeypatch):
    monkeypatch.setattr(config, "ALLOW_NONCOMMERCIAL", True)
    monkeypatch.setattr(health, "mms_runtime", lambda: False)
    monkeypatch.setattr(tts_app, "make_synth", REAL_MAKE_SYNTH)
    r = client.post("/synthesize", json={"text": "Wĩ mwega?", "language": "kik"})
    assert_contract_error(r, 503, "voice_unavailable")
    assert "-mms" in r.json()["error"]


def test_missing_ffmpeg_is_503_and_wav_still_works(client, monkeypatch):
    monkeypatch.setattr(config, "FFMPEG_BIN", "/nonexistent/ffmpeg")
    assert_contract_error(client.post("/synthesize", json={"text": "hi", "language": "en", "format": "mp3"}),
                          503, "encoder_unavailable")
    assert client.post("/synthesize", json={"text": "hi", "language": "en"}).status_code == 200


def test_synthesis_timeout_is_504_and_keeps_the_slot_until_the_thread_ends(client, monkeypatch):
    monkeypatch.setattr(tts_app, "_slots", asyncio.Semaphore(1))
    monkeypatch.setattr(config, "SYNTH_TIMEOUT_SEC", 0.1)
    monkeypatch.setattr(config, "QUEUE_TIMEOUT_SEC", 0.05)
    monkeypatch.setattr(FakeSynth, "delay", 0.6)
    assert_contract_error(client.post("/synthesize", json={"text": "hi", "language": "en"}), 504, "timeout")
    # The timed-out synthesis is still running in its thread: capacity is not double-booked.
    busy = client.post("/synthesize", json={"text": "hi", "language": "en"})
    assert_contract_error(busy, 503, "busy")
    assert busy.headers["retry-after"] == "10"
    monkeypatch.setattr(FakeSynth, "delay", 0.0)
    monkeypatch.setattr(config, "QUEUE_TIMEOUT_SEC", 2)
    assert client.post("/synthesize", json={"text": "hi", "language": "en"}).status_code == 200


def test_synth_cache_is_bounded(client):
    for lang in ("en", "fr", "de", "es"):
        assert client.post("/synthesize", json={"text": "hi", "language": lang}).status_code == 200
    assert len(tts_app.cache.items) == 2


def test_default_time_budget_fits_the_platform_client_deadline():
    """tts-client.ts aborts synthesis after 300 s; queue + synthesis must answer before that."""
    import importlib
    import os
    saved = {k: os.environ.pop(k) for k in ("TTS_QUEUE_TIMEOUT_SEC", "TTS_SYNTH_TIMEOUT_SEC") if k in os.environ}
    try:
        fresh = importlib.reload(config)
        assert fresh.QUEUE_TIMEOUT_SEC + fresh.SYNTH_TIMEOUT_SEC <= 300 - 20
    finally:
        os.environ.update(saved)
        importlib.reload(config)


def test_graceful_shutdown_is_configured(monkeypatch):
    import uvicorn
    seen = {}
    monkeypatch.setattr(uvicorn, "run", lambda app, **kw: seen.update(kw))
    monkeypatch.setattr(config, "SHUTDOWN_GRACE_SEC", 7.0)
    tts_app.main()
    assert seen["timeout_graceful_shutdown"] == 7.0


# ── security ──────────────────────────────────────────────────────────
def test_token_auth(client, monkeypatch):
    monkeypatch.setattr(config, "API_TOKEN", "t0k")
    assert_contract_error(client.post("/synthesize", json={"text": "hi", "language": "en"}), 401, "unauthorized")
    assert_contract_error(client.post("/synthesize", json={"text": "hi", "language": "en"},
                                      headers={"Authorization": "Bearer t0kX"}), 401, "unauthorized")
    for path in ("/health/live", "/health", "/health/ready"):
        assert client.get(path).status_code == 200, path
    public = client.get("/health").json()
    assert set(public) == {"ok", "ready", "version", "allowNoncommercial"}  # no inventory without the token
    full = client.get("/health", headers={"Authorization": "Bearer t0k"}).json()
    assert "loadedVoices" in full and "platform" in full
    for method, path in (("get", "/voices"), ("get", "/metrics"), ("post", "/voices/download"),
                         ("get", "/openapi.json"), ("get", "/docs")):
        assert getattr(client, method)(path).status_code == 401, path
    ok = client.post("/synthesize", json={"text": "hi", "language": "en"}, headers={"Authorization": "Bearer t0k"})
    assert ok.status_code == 200


def test_token_ok_is_exact():
    assert tts_app.token_ok("Bearer abc", "abc")
    assert not tts_app.token_ok("Bearer abcd", "abc")
    assert not tts_app.token_ok("bearer abc", "abc")
    assert not tts_app.token_ok("", "abc")
    assert not tts_app.token_ok("Bearer ábc", "abc")  # non-ASCII must not raise


def test_body_size_limit_declared(client, monkeypatch):
    monkeypatch.setattr(config, "MAX_BODY_BYTES", 1000)
    r = client.post("/synthesize", json={"text": "x" * 5000, "language": "en"})
    assert_contract_error(r, 413, "payload_too_large")


def test_body_size_limit_streamed(client, monkeypatch):
    """Chunked uploads carry no content-length; the stream itself is capped."""
    monkeypatch.setattr(config, "MAX_BODY_BYTES", 1000)

    def body():
        yield b'{"language": "en", "text": "'
        for _ in range(20):
            yield b"x" * 200
        yield b'"}'
    r = client.post("/synthesize", content=body(), headers={"content-type": "application/json"})
    assert_contract_error(r, 413, "payload_too_large")


@pytest.mark.parametrize("raw", ["x" * 200, "<script>", "a b", "oké", "abc\n"])
def test_hostile_request_ids_are_replaced(client, raw):
    r = client.get("/voices", params={"language": "en"}, headers={"x-request-id": raw.encode("utf-8")})
    assert r.headers["x-request-id"] != raw and len(r.headers["x-request-id"]) == 32


# ── voices, metrics, logs ─────────────────────────────────────────────
VOICE_FIELDS = {"id", "engine", "language", "name", "quality", "locale", "speakers", "speakerNames",
                "defaultSpeaker", "sizeBytes", "license", "files", "noncommercial", "installed"}


def test_voices_listing_and_filter(client):
    body = client.get("/voices", params={"language": "sw"}).json()
    assert {"count", "languages", "allowNoncommercial", "voices"} <= set(body)
    assert body["count"] >= 1 and all(v["language"] == "swh_Latn" for v in body["voices"])
    for v in body["voices"]:
        assert set(v) == VOICE_FIELDS
        assert v["license"]["commercialUse"] in ("yes", "no", "verify")
    lanfrica = next(v for v in body["voices"] if v["id"] == "sw_CD-lanfrica-medium")
    assert lanfrica["noncommercial"] is True
    assert_contract_error(client.get("/voices", params={"language": "klingon"}), 400, "unknown_language")


def test_download_transport_errors_are_502(client, monkeypatch):
    import http.client
    from semaje_tts.engines import piper_engine

    def broken(voice, root):
        raise http.client.IncompleteRead(b"partial")
    monkeypatch.setattr(piper_engine, "download", broken)
    r = client.post("/voices/download", json={"voice": "en_GB-cori-high"})
    assert_contract_error(r, 502, "download_failed")


def test_download_unknown_voice_is_404(client):
    assert_contract_error(client.post("/voices/download", json={"voice": "../../etc/passwd"}), 404, "no_voice")


def test_metrics(client):
    client.post("/synthesize", json={"text": "hi", "language": "en"})
    assert "semaje_tts_requests_total" in client.get("/metrics").text


class Capture(logging.Handler):
    def __init__(self):
        super().__init__()
        self.rows = []

    def emit(self, record):
        self.rows.append({"msg": record.getMessage(), **(getattr(record, "fields", {}) or {})})


@pytest.fixture
def logs():
    handler = Capture()
    tts_app.log.addHandler(handler)
    yield handler.rows
    tts_app.log.removeHandler(handler)


def test_synthesis_is_logged_with_request_id_voice_and_timing(client, logs):
    client.post("/synthesize", json={"text": "Hello there.", "language": "en"}, headers={"x-request-id": "r-1"})
    row = next(r for r in logs if r["msg"] == "synthesize")
    assert row["requestId"] == "r-1" and row["engine"] == "piper" and row["voice"]
    assert row["chars"] == len("Hello there.") and row["audioSec"] > 0 and "synthMs" in row
    http = next(r for r in logs if r["msg"] == "http")
    assert http["requestId"] == "r-1" and http["status"] == 200 and "ms" in http


def test_rejections_are_logged_and_tokens_never_are(client, logs, monkeypatch):
    monkeypatch.setattr(config, "API_TOKEN", "sup3r-secret")
    client.post("/synthesize", json={"text": "Kedu?", "language": "ig"},
                headers={"Authorization": "Bearer sup3r-secret", "x-request-id": "r-2"})
    row = next(r for r in logs if r["msg"] == "synthesize.rejected")
    assert (row["requestId"], row["code"], row["status"]) == ("r-2", "no_voice", 404)
    client.post("/synthesize", json={"text": "hi", "language": "en"},
                headers={"Authorization": "Bearer wrong-secret", "x-request-id": "r-3"})
    denied = next(r for r in logs if r["msg"] == "http.unauthorized")
    assert denied["requestId"] == "r-3" and "wrong-secret" not in json.dumps(logs)
    assert "sup3r-secret" not in json.dumps(logs)



def test_request_id_validation_is_a_full_match():
    assert tts_app.request_id_from("plat-123:x.y_z") == "plat-123:x.y_z"
    assert tts_app.request_id_from("abc\n") != "abc\n"
