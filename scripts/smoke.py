"""Image smoke test: run against a started container, exit 0 only if it really speaks.

    python3 scripts/smoke.py --url http://127.0.0.1:8012 --token smoke-token

Stdlib only (runs on the CI host, outside the image). Checks, in order:
  1. /health/live answers, then /health reports ready
  2. auth: /voices without the token is 401 (when --token is given)
  3. POST /synthesize {language: en} returns a WAV that is mono, >= 16 kHz,
     longer than 0.5 s, not silent, and matches x-semaje-duration
  4. format=mp3 returns MPEG audio (ffmpeg works inside the image)
  5. with non-commercial voices off, the research/non-profit-only voice
     sw_CD-lanfrica-medium is 403 license_noncommercial
  6. --expect-mms: /health says the MMS engine is available and voice mms:eng
     synthesizes real speech (downloads ~150 MB of weights)
The token comes from --token or TTS_API_TOKEN (never put it on a command line you log).
Prints one JSON line per check and a final summary.
"""
from __future__ import annotations

import argparse
import io
import json
import math
import os
import sys
import time
import urllib.error
import urllib.request
import wave
from array import array

SENTENCE = "The weather is warm today and the market opens at nine in the morning."


def check_wav(data: bytes, declared_seconds: float | None = None) -> dict:
    """Validate synthesized speech. Pure; raises AssertionError with the reason."""
    assert data[:4] == b"RIFF" and data[8:12] == b"WAVE", "not a RIFF/WAVE file"
    with wave.open(io.BytesIO(data)) as wf:
        channels, width, rate, frames = wf.getnchannels(), wf.getsampwidth(), wf.getframerate(), wf.getnframes()
        raw = wf.readframes(frames)
    assert len(raw) == frames * channels * width, \
        f"truncated: header declares {frames} frames, body has {len(raw) // max(1, channels * width)}"
    assert channels == 1, f"expected mono, got {channels} channels"
    assert width == 2, f"expected 16-bit PCM, got {8 * width}-bit"
    assert rate >= 16000, f"sample rate {rate} Hz is too low for speech"
    seconds = frames / rate
    assert seconds > 0.5, f"audio is only {seconds:.3f} s"
    samples = array("h")
    samples.frombytes(raw)
    if sys.byteorder == "big":
        samples.byteswap()
    rms = math.sqrt(sum(s * s for s in samples) / max(1, len(samples))) / 32768
    assert rms > 0.01, f"audio is silent (RMS {rms:.5f})"
    if declared_seconds is not None:
        assert abs(declared_seconds - seconds) < 0.05, f"x-semaje-duration {declared_seconds} != {seconds:.3f}"
    return {"seconds": round(seconds, 3), "sampleRate": rate, "rms": round(rms, 4)}


_MP3_BITRATES = {  # kbps by bitrate index, Layer III: MPEG-1, and MPEG-2/2.5 (LSF)
    "1": [0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320],
    "2": [0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160],
}
_MP3_RATES = {3: [44100, 48000, 32000], 2: [22050, 24000, 16000], 0: [11025, 12000, 8000]}


def _mp3_frame_length(header: bytes) -> int | None:
    """Byte length of the Layer III frame starting with this 4-byte header, or None if invalid."""
    if len(header) < 4 or header[0] != 0xFF or header[1] & 0xE0 != 0xE0:
        return None
    version, layer = (header[1] >> 3) & 3, (header[1] >> 1) & 3
    bitrate_index, rate_index, padding = header[2] >> 4, (header[2] >> 2) & 3, (header[2] >> 1) & 1
    if version == 1 or layer != 1 or bitrate_index in (0, 15) or rate_index == 3:
        return None
    kbps = _MP3_BITRATES["1" if version == 3 else "2"][bitrate_index]
    rate = _MP3_RATES[version][rate_index]
    return (144 if version == 3 else 72) * kbps * 1000 // rate + padding


def is_mp3(data: bytes, min_bytes: int = 1000, frames: int = 3) -> bool:
    """MPEG Layer III audio: skip an ID3v2 tag, then walk `frames` consecutive valid frames."""
    if len(data) < min_bytes:
        return False
    pos = 0
    if data[:3] == b"ID3" and len(data) >= 10:
        pos = 10 + ((data[6] & 0x7F) << 21 | (data[7] & 0x7F) << 14 | (data[8] & 0x7F) << 7 | (data[9] & 0x7F))
    for _ in range(frames):
        length = _mp3_frame_length(data[pos:pos + 4])
        if not length:
            return False
        pos += length
    return pos <= len(data)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never follow redirects: the bearer token must not travel to another host."""

    def redirect_request(self, *args, **kwargs):
        return None


_opener = urllib.request.build_opener(_NoRedirect)


# Same deadlines as the platform client (semaje/services/speech/tts-client.ts).
SYNTH_DEADLINE, HEALTH_DEADLINE = 300, 2


def call(url: str, method: str = "GET", body: dict | None = None, token: str = "", timeout: float = SYNTH_DEADLINE):
    headers = {"x-request-id": "ci-smoke"}
    if body is not None:
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, data=json.dumps(body).encode() if body is not None else None,
                                 method=method, headers=headers)
    try:
        with _opener.open(req, timeout=timeout) as res:
            return res.status, dict(res.headers), res.read()
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers), exc.read()


def wait_for(url: str, deadline: float) -> None:
    while True:
        try:
            if call(url, timeout=3)[0] == 200:
                return
        except OSError:
            pass
        if time.time() > deadline:
            raise AssertionError(f"{url} did not answer 200 in time")
        time.sleep(1)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8012")
    ap.add_argument("--token", default=os.getenv("TTS_API_TOKEN", ""))
    ap.add_argument("--wait", type=float, default=120)
    ap.add_argument("--expect-mms", action="store_true")
    ap.add_argument("--allow-noncommercial", action="store_true",
                    help="the service is expected to run with TTS_ALLOW_NONCOMMERCIAL=true")
    ap.add_argument("--skip-synthesis", action="store_true", help="health/auth/licensing only")
    args = ap.parse_args(argv)
    base = args.url.rstrip("/")
    results, failed = [], 0

    def step(name, fn):
        nonlocal failed
        started = time.time()
        try:
            detail = fn() or {}
            row = {"check": name, "ok": True, "sec": round(time.time() - started, 2), **detail}
        except AssertionError as exc:
            failed += 1
            row = {"check": name, "ok": False, "error": str(exc)}
        results.append(row)
        print(json.dumps(row), flush=True)
        return row["ok"]

    def health():
        wait_for(f"{base}/health/live", time.time() + args.wait)
        status, _, body = call(f"{base}/health", token=args.token, timeout=HEALTH_DEADLINE)
        info = json.loads(body)
        assert info.get("allowNoncommercial") is args.allow_noncommercial, \
            f"allowNoncommercial is {info.get('allowNoncommercial')}, expected {args.allow_noncommercial}"
        assert status == 200 and info["ready"], f"/health {status}: {info.get('problems')}"
        if args.expect_mms:
            assert info["engines"]["mms"], f"MMS engine not available: {info.get('warnings')}"
        return {"version": info["version"], "arch": info["platform"]["arch"], "engines": info["engines"]}

    def auth():
        status, _, _ = call(f"{base}/voices")
        assert status == 401, f"/voices without a token returned {status}, expected 401"

    def synth_wav():
        status, headers, body = call(f"{base}/synthesize", "POST",
                                     {"text": SENTENCE, "language": "en", "format": "wav"}, args.token)
        assert status == 200, f"/synthesize {status}: {body[:300]!r}"
        h = {k.lower(): v for k, v in headers.items()}
        assert h.get("x-request-id") == "ci-smoke", "x-request-id not echoed"
        assert h.get("content-type") == "audio/wav", f"content-type {h.get('content-type')}"
        assert h.get("x-semaje-engine") in ("piper", "custom"), f"engine {h.get('x-semaje-engine')}"
        lic = json.loads(h["x-semaje-license"])
        assert lic.get("commercialUse") in ("yes", "verify"), f"default voice license: {lic}"
        return {"voice": h.get("x-semaje-voice"), **check_wav(body, float(h["x-semaje-duration"]))}

    def synth_mp3():
        status, headers, body = call(f"{base}/synthesize", "POST",
                                     {"text": "Hello.", "language": "en", "format": "mp3"}, args.token)
        assert status == 200 and is_mp3(body), f"/synthesize mp3 {status}: {body[:100]!r}"
        ctype = {k.lower(): v for k, v in headers.items()}.get("content-type")
        assert ctype == "audio/mpeg", f"mp3 content-type {ctype}"
        return {"bytes": len(body)}

    def license_gate():
        status, _, body = call(f"{base}/synthesize", "POST",
                               {"text": "Habari", "voice": "sw_CD-lanfrica-medium"}, args.token)
        assert status == 403 and json.loads(body)["code"] == "license_noncommercial", f"sw: {status} {body[:200]!r}"

    def synth_mms():
        status, headers, body = call(f"{base}/synthesize", "POST",
                                     {"text": "Good morning.", "voice": "mms:eng", "format": "wav"}, args.token)
        assert status == 200, f"/synthesize mms {status}: {body[:300]!r}"
        h = {k.lower(): v for k, v in headers.items()}
        assert h.get("x-semaje-engine") == "mms", f"engine {h.get('x-semaje-engine')}"
        assert json.loads(h["x-semaje-license"])["commercialUse"] == "no"
        return check_wav(body, float(h["x-semaje-duration"]))

    if step("health", health):
        if args.token:
            step("auth", auth)
        if not args.skip_synthesis:
            step("synthesize.wav", synth_wav)
            step("synthesize.mp3", synth_mp3)
            if args.expect_mms:
                step("synthesize.mms", synth_mms)
        if not args.allow_noncommercial:
            step("license_gate", license_gate)
    print(json.dumps({"smoke": "PASS" if not failed else "FAIL", "failed": failed, "checks": len(results)}))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
