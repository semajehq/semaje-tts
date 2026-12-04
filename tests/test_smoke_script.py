"""Gate tests for scripts/smoke.py's audio checks (the CI image smoke relies on them)."""
import importlib.util
import io
import wave
from pathlib import Path

import numpy as np
import pytest

spec = importlib.util.spec_from_file_location("smoke", Path(__file__).resolve().parents[1] / "scripts" / "smoke.py")
smoke = importlib.util.module_from_spec(spec)
spec.loader.exec_module(smoke)


def wav(samples, rate=22050, channels=1):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes((np.asarray(samples) * 32767).astype("<i2").tobytes())
    return buf.getvalue()


SPEECHLIKE = 0.3 * np.sin(np.arange(22050) / 8.0)


def test_accepts_speech():
    info = smoke.check_wav(wav(SPEECHLIKE), declared_seconds=1.0)
    assert info["seconds"] == 1.0 and info["rms"] > 0.1


@pytest.mark.parametrize("data,reason", [
    (wav(np.zeros(22050)), "silent"),
    (wav(SPEECHLIKE[:2000]), "only"),
    (wav(SPEECHLIKE, rate=8000), "too low"),
    (wav(np.repeat(SPEECHLIKE, 2), channels=2), "mono"),
    (b"ID3" + b"\x00" * 100, "RIFF"),
])
def test_rejects_bad_audio(data, reason):
    with pytest.raises(AssertionError, match=reason):
        smoke.check_wav(data)


def test_duration_header_must_match():
    with pytest.raises(AssertionError, match="x-semaje-duration"):
        smoke.check_wav(wav(SPEECHLIKE), declared_seconds=2.0)


def _frames(n=5):
    # MPEG-2 Layer III, 64 kbps, 22050 Hz, no padding: 72 * 64000 // 22050 = 208 bytes per frame
    return (b"\xff\xf3\x80\xc4" + b"\x00" * 204) * n


def test_is_mp3_needs_real_frames():
    tag = b"ID3\x04\x00\x00\x00\x00\x00\x0a" + b"\x00" * 10   # 10-byte tag body
    assert smoke.is_mp3(_frames()) and smoke.is_mp3(tag + _frames())
    assert not smoke.is_mp3(tag + b"\x00" * 2000)                 # metadata, no audio frame
    assert not smoke.is_mp3(b"\xff" * 2000)                        # sync bits but not Layer III frames
    assert not smoke.is_mp3(b"ID3\x04")                            # too small
    assert not smoke.is_mp3(b"RIFF" + b"\x00" * 2000)


def test_real_ffmpeg_mp3_passes():
    import numpy as np
    from semaje_tts.encode import encode
    data, _ = encode((0.3 * np.sin(np.arange(22050) / 8.0)).astype(np.float32), 22050, "mp3")
    assert smoke.is_mp3(data)


def test_truncated_wav_is_rejected():
    data = wav(SPEECHLIKE)
    with pytest.raises(AssertionError, match="truncated"):
        smoke.check_wav(data[:200])


def test_redirects_are_not_followed():
    assert smoke._NoRedirect().redirect_request(None, None, 302, "Found", {}, "http://evil/") is None
