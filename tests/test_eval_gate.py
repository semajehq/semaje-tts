"""Gate tests: the round-trip eval's verdict is a real gate (pure + a faked end-to-end run)."""
import json
import urllib.error

import pytest

from semaje_tts.evals import eval_roundtrip as ev

TH = {"en": 0.12, "sw": 0.10}


def test_pass_when_every_scored_language_is_under_threshold():
    r = ev.verdict([{"language": "en", "cer": 0.05}, {"language": "sw", "cer": 0.1}], TH)
    assert r["passed"] and ev.exit_code(r) == 0 and r["summary"]["scoredLines"] == 2


def test_threshold_applies_to_the_language_mean():
    rows = [{"language": "en", "cer": 0.2}, {"language": "en", "cer": 0.02}]  # mean 0.11
    assert ev.verdict(rows, TH)["passed"]
    rows.append({"language": "en", "cer": 0.3})
    r = ev.verdict(rows, TH)
    assert not r["passed"] and ev.exit_code(r) == 1 and "mean CER" in r["reasons"][0]


def test_missing_threshold_fails_unless_exploratory():
    rows = [{"language": "de", "cer": 0.01}]
    assert not ev.verdict(rows, TH)["passed"]
    assert ev.verdict(rows, TH, allow_unthresholded=True)["passed"]


def test_nothing_scored_never_passes():
    r = ev.verdict([{"language": "kik", "skipped": "license_noncommercial"}], TH)
    assert not r["passed"] and "nothing was scored" in r["reasons"]
    assert not ev.verdict([], TH)["passed"]


def test_skips_only_fail_under_strict():
    rows = [{"language": "en", "cer": 0.05}, {"language": "kik", "skipped": "license_noncommercial"}]
    assert ev.verdict(rows, TH)["passed"]
    r = ev.verdict(rows, TH, strict=True)
    assert not r["passed"] and r["summary"]["skippedLanguages"] == 1


def test_infra_error_is_exit_2():
    r = ev.verdict([{"language": "en", "cer": 0.05}, {"language": "sw", "error": "STT down"}], TH)
    assert not r["passed"] and r["infraError"] and ev.exit_code(r) == 2


def test_shipped_thresholds_cover_the_default_languages():
    th = ev.load_thresholds()
    for lang in ("en", "sw", "fr", "ne"):
        assert 0 < th[lang] < 0.5


def test_main_end_to_end_with_fake_services(monkeypatch, tmp_path):
    def fake_synth(url, body, token):
        if body["language"] == "kik":
            raise urllib.error.HTTPError(url, 403, "Forbidden", {},
                                         _Body(json.dumps({"code": "license_noncommercial", "error": "nc"})))
        return b"RIFF", {"x-semaje-voice": "v", "x-semaje-engine": "piper", "x-semaje-duration": "1.0"}

    monkeypatch.setattr(ev, "synthesize", fake_synth)
    monkeypatch.setattr(ev, "transcribe", lambda url, audio, lang, token: {"text": ev.SENTENCES["en"], "engine": "w"})
    report = tmp_path / "r.json"
    assert ev.main(["--langs", "en,kik", "--report", str(report)]) == 0
    data = json.loads(report.read_text())
    assert data["schema"] == ev.SCHEMA and data["passed"] is True
    assert {l["language"]: l["passed"] for l in data["languages"]} == {"en": True, "kik": True}
    assert ev.main(["--langs", "en,kik", "--strict", "--report", str(report)]) == 1


def test_main_unreachable_service_is_exit_2(monkeypatch, tmp_path):
    monkeypatch.setenv("TTS_URL", "http://127.0.0.1:9")
    assert ev.main(["--langs", "en", "--report", str(tmp_path / "r.json")]) == 2


class _Body:
    def __init__(self, text):
        self.text = text.encode()

    def read(self, *a):
        return self.text

    def close(self):
        pass


def test_exact_threshold_passes_despite_float_noise():
    assert ev.verdict([{"language": "sw", "cer": 0.1}] * 3, TH)["passed"]


def test_missing_reference_sentence_fails():
    r = ev.verdict([{"language": "en", "cer": 0.05}, {"language": "typo", "skipped": "no_reference_sentence"}], TH)
    assert not r["passed"] and "typo" in r["reasons"][0]


def _http_error(status, code):
    return urllib.error.HTTPError("u", status, "x", {}, _Body(json.dumps({"code": code, "error": "e"})))


@pytest.mark.parametrize("status,code,expect", [
    (403, "license_noncommercial", "skipped"),
    (404, "no_voice", "skipped"),
    (400, "invalid_text", "cer"),        # the voice produced no audio: a quality failure, CER 1.0
    (400, "unknown_language", "cer"),
])
def test_only_no_voice_refusals_are_skips(monkeypatch, status, code, expect):
    def fail(url, body, token):
        raise _http_error(status, code)
    monkeypatch.setattr(ev, "synthesize", fail)
    row = ev.run_line("t", "s", "fr", "x", "", None)
    assert expect in row
    if expect == "cer":
        assert row["cer"] == 1.0 and row["failedWith"] == code


def test_truncated_responses_are_infra_errors(monkeypatch):
    import http.client

    def cut(url, body, token):
        raise http.client.IncompleteRead(b"")
    monkeypatch.setattr(ev, "synthesize", cut)
    with pytest.raises(ev.InfraError):
        ev.run_line("t", "s", "en", "x", "", None)


def test_main_reports_a_400_as_a_quality_fail(monkeypatch, tmp_path):
    def fail(url, body, token):
        raise _http_error(400, "invalid_text")
    monkeypatch.setattr(ev, "synthesize", fail)
    report = tmp_path / "r.json"
    assert ev.main(["--langs", "fr", "--report", str(report)]) == 1
    assert json.loads(report.read_text())["languages"][0]["meanCer"] == 1.0


def test_one_refused_line_fails_the_language_even_if_the_mean_is_low():
    rows = [{"language": "en", "cer": 0.0}] * 9 + [{"language": "en", "cer": 1.0, "failedWith": "invalid_text"}]
    r = ev.verdict(rows, TH)
    assert not r["passed"] and "invalid_text" in r["reasons"][0]


def test_strict_counts_partial_skips():
    rows = [{"language": "sw", "cer": 0.0}, {"language": "sw", "skipped": "license_noncommercial"}]
    assert ev.verdict(rows, TH)["passed"]
    r = ev.verdict(rows, TH, strict=True)
    assert not r["passed"] and r["summary"]["skippedLanguages"] == 1


def test_5xx_is_infra_without_reading_the_body(monkeypatch):
    class Exploding(_Body):
        def read(self, *a):
            raise AssertionError("body must not be read")

    def fail(url, body, token):
        raise urllib.error.HTTPError("u", 502, "x", {}, Exploding(""))
    monkeypatch.setattr(ev, "synthesize", fail)
    with pytest.raises(ev.InfraError):
        ev.run_line("t", "s", "en", "x", "", None)


@pytest.mark.parametrize("payload", [b"null", b"[]", b'{"engine": "w"}', b'{"text": 5}'])
def test_malformed_stt_responses_are_infra_errors(monkeypatch, payload):
    class Res:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return payload
    monkeypatch.setattr(ev.urllib.request, "urlopen", lambda req, timeout: Res())
    with pytest.raises(ev.InfraError):
        ev.transcribe("http://stt", b"RIFF", "en", "")


def test_auth_failure_is_infra_not_quality(monkeypatch):
    def fail(url, body, token):
        raise _http_error(401, "unauthorized")
    monkeypatch.setattr(ev, "synthesize", fail)
    with pytest.raises(ev.InfraError):
        ev.run_line("t", "s", "en", "x", "", None)


def test_malformed_error_code_does_not_crash(monkeypatch):
    def fail(url, body, token):
        raise urllib.error.HTTPError("u", 400, "x", {}, _Body(json.dumps({"code": {"a": 1}})))
    monkeypatch.setattr(ev, "synthesize", fail)
    assert ev.run_line("t", "s", "en", "x", "", None)["failedWith"] == "http_400"


def test_full_precision_cer_reaches_the_verdict():
    rows = [{"language": "en", "cer": 2 / 13}, {"language": "en", "cer": 5 / 58}]  # mean 0.1200265 > 0.12
    assert not ev.verdict(rows, TH)["passed"]


def test_malformed_duration_header_is_infra(monkeypatch):
    monkeypatch.setattr(ev, "synthesize", lambda url, body, token: (b"RIFF", {"x-semaje-duration": "unknown"}))
    with pytest.raises(ev.InfraError):
        ev.run_line("t", "s", "en", "x", "", None)
