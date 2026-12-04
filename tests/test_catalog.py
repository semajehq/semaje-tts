"""Gate tests: voice selection + license gating. Pure."""
import json

import pytest

from semaje_tts import catalog
from semaje_tts.catalog import LicenseBlocked, VoiceError, choose_voice


def piper():
    return list(catalog.piper_voices())


def test_catalog_has_piper_voices_with_license_metadata():
    voices = piper()
    assert len(voices) >= 150
    for v in voices:
        assert v.license["engine"] == "GPL-3.0-or-later"
        assert v.license["commercialUse"] in ("verify", "no")  # never "yes": see semaje_tts/licenses.py
        assert v.files and all(f.startswith(v.locale.split("_")[0] + "/") for f in v.files)


def test_swahili_piper_voice_is_noncommercial_and_opt_in():
    """sw_CD-lanfrica-medium's dataset permits only non-profit use (docs/licensing.md)."""
    with pytest.raises(LicenseBlocked) as exc:
        choose_voice("sw", None, piper(), allow_noncommercial=False)
    assert "Piper voice" in exc.value.message
    v = choose_voice("sw", None, piper(), allow_noncommercial=True)
    assert (v.id, v.engine, v.language) == ("sw_CD-lanfrica-medium", "piper", "swh_Latn")


def test_language_with_only_noncommercial_piper_voice_is_403_not_404():
    """Korean's only Piper voice (kss) is CC-BY-NC-SA: a licensing refusal, not a missing voice."""
    with pytest.raises(LicenseBlocked):
        choose_voice("ko", None, piper(), allow_noncommercial=False)


def test_region_preference():
    gb = choose_voice("en-GB", None, piper(), allow_noncommercial=False)
    us = choose_voice("en-US", None, piper(), allow_noncommercial=False)
    assert gb.locale == "en_GB" and us.locale == "en_US"


def test_highest_quality_wins_when_nothing_is_installed():
    voices = [v for v in piper() if v.locale == "en_US"]
    assert choose_voice("en-US", None, voices, allow_noncommercial=False).quality == "high"


def test_installed_voice_beats_better_uninstalled_one():
    """An installed voice answers now; a better one would mean a download inside the request."""
    voices = [v for v in piper() if v.locale == "en_US"]
    low = next(v for v in voices if v.quality == "low")
    assert choose_voice("en-US", None, voices, allow_noncommercial=False, installed={low.id}).id == low.id


def test_low_resource_language_without_commercial_voice_is_license_blocked():
    with pytest.raises(LicenseBlocked) as exc:
        choose_voice("kik", None, piper(), allow_noncommercial=False)
    assert exc.value.status == 403
    assert "TTS_ALLOW_NONCOMMERCIAL" in exc.value.message


def test_noncommercial_opt_in_unlocks_mms():
    v = choose_voice("kik", None, piper(), allow_noncommercial=True)
    assert (v.engine, v.id, v.language) == ("mms", "mms:kik", "kik_Latn")
    assert v.noncommercial


def test_language_with_no_voice_anywhere_is_404_with_guidance():
    with pytest.raises(VoiceError) as exc:
        choose_voice("ig", None, piper(), allow_noncommercial=True)  # Igbo: not in MMS-TTS or Piper
    assert exc.value.status == 404
    assert "TTS_CUSTOM_VOICE_DIR" in exc.value.message


def test_explicit_mms_voice_requires_opt_in():
    with pytest.raises(LicenseBlocked):
        choose_voice(None, "mms:swh", piper(), allow_noncommercial=False)
    assert choose_voice(None, "mms:swh", piper(), allow_noncommercial=True).engine == "mms"


def test_unknown_voice_and_missing_language():
    with pytest.raises(VoiceError):
        choose_voice(None, "nope-voice-x", piper(), allow_noncommercial=False)
    with pytest.raises(catalog.MissingLanguage) as exc:
        choose_voice(None, None, piper(), allow_noncommercial=False)
    assert (exc.value.status, exc.value.code) == (400, "invalid_request")


@pytest.mark.parametrize("voice_id", [
    "../../etc/passwd", "custom:../../etc/passwd", "custom:/etc/passwd", "/voices/piper/x.onnx",
    "mms:", "mms:../../x", "mms:klingon", "piper:en_US-lessac-high", "en_US-lessac-high.onnx",
])
def test_voice_ids_outside_the_catalog_are_404(voice_id):
    """Voice ids are looked up, never turned into paths or model names."""
    with pytest.raises(VoiceError) as exc:
        choose_voice(None, voice_id, piper(), allow_noncommercial=True)
    assert exc.value.status == 404


def test_custom_voice_beats_everything(tmp_path, monkeypatch):
    for suffix in (".onnx", ".onnx.json"):
        (tmp_path / f"kikuyu-mumbi{suffix}").write_bytes(b"x")
    (tmp_path / "kikuyu-mumbi.semaje.json").write_text(json.dumps(
        {"language": "Kikuyu", "name": "Mumbi", "license": "CC-BY-4.0", "commercialUse": "yes"}))
    (tmp_path / "broken.semaje.json").write_text("{not json")
    (tmp_path / "orphan.semaje.json").write_text(json.dumps({"language": "sw"}))  # no model files
    customs = catalog.custom_voices(tmp_path)
    assert [v.id for v in customs] == ["custom:kikuyu-mumbi"]
    v = choose_voice("kik", None, customs + piper(), allow_noncommercial=False)
    assert v.id == "custom:kikuyu-mumbi" and v.language == "kik_Latn"


def test_mms_voices_only_listed_when_allowed():
    assert not any(v.engine == "mms" for v in catalog.all_voices(allow_noncommercial=False))
    mms = [v for v in catalog.all_voices(allow_noncommercial=True) if v.engine == "mms"]
    assert len(mms) >= 1000


def test_multispeaker_custom_voice_metadata(tmp_path):
    for suffix in (".onnx", ".onnx.json"):
        (tmp_path / f"semaje-kik-waxal{suffix}").write_bytes(b"x")
    (tmp_path / "semaje-kik-waxal.semaje.json").write_text(json.dumps({
        "language": "kik", "name": "Kikuyu (WAXAL, 8 speakers)", "speakers": ["Female 1", "Male 2"],
        "defaultSpeaker": 1, "license": "CC-BY-SA-4.0", "commercialUse": "yes",
        "attribution": "Trained on Google WAXAL (Loud and Clear)"}))
    (voice,) = catalog.custom_voices(tmp_path)
    assert (voice.speakers, voice.default_speaker, voice.speaker_names) == (2, 1, ["Female 1", "Male 2"])
    assert voice.license["attribution"].startswith("Trained on Google WAXAL")
    assert not voice.noncommercial
    # A commercially licensed custom voice now serves Kikuyu without the MMS opt-in.
    assert choose_voice("kik", None, [voice] + piper(), allow_noncommercial=False).id == "custom:semaje-kik-waxal"
    d = voice.to_dict()
    assert d["speakerNames"] == ["Female 1", "Male 2"] and d["defaultSpeaker"] == 1


def _bundle(root, voice_id, meta):
    for suffix in (".onnx", ".onnx.json"):
        (root / f"{voice_id}{suffix}").write_bytes(b"x")
    (root / f"{voice_id}.semaje.json").write_text(meta if isinstance(meta, str) else json.dumps(meta))


@pytest.mark.parametrize("meta", [
    [1, 2],                                                          # not an object
    {"name": "x"},                                                   # no language
    {"language": 5},
    {"language": "kik", "speakers": "Female 1"},                     # not a list
    {"language": "kik", "speakers": ["A", "B"], "defaultSpeaker": 2},  # out of range
    {"language": "kik", "speakers": ["A"], "defaultSpeaker": "0"},
    {"language": "kik", "defaultSpeaker": True},
    {"language": "kik", "speakers": [], "defaultSpeaker": 0},
    "[" * 100_000 + "]" * 100_000,                                   # RecursionError in json.loads
    {"language": "kik", "commercialUse": "sure"},
    {"language": "kik", "quality": "ultra"},
    {"language": "kik", "quality": []},
    {"language": "kik", "license": {"spdx": "MIT"}},
    {"language": "klingon"},
])
def test_invalid_custom_voice_bundles_are_skipped_not_fatal(tmp_path, meta):
    _bundle(tmp_path, "bad", meta)
    _bundle(tmp_path, "good", {"language": "kik", "commercialUse": "yes", "license": "CC-BY-SA-4.0"})
    assert [v.id for v in catalog.custom_voices(tmp_path)] == ["custom:good"]


def test_custom_voice_id_must_be_header_and_path_safe(tmp_path):
    _bundle(tmp_path, "we ird\u00e9", {"language": "kik"})
    _bundle(tmp_path, ".hidden", {"language": "kik"})
    _bundle(tmp_path, "newline\n", {"language": "kik"})
    assert catalog.custom_voices(tmp_path) == []


def test_custom_meta_problem_accepts_the_contract_example():
    example = {"language": "kik_Latn", "name": "Mumbi", "license": "CC-BY-4.0", "commercialUse": "yes",
               "speakers": ["Female 2", "Male 1"], "defaultSpeaker": 0, "attribution": "..."}
    assert catalog.custom_meta_problem(example) is None


def test_every_noncommercial_voice_says_why():
    voices = list(catalog.piper_voices()) + [v for v in catalog.all_voices(allow_noncommercial=True) if v.engine == "mms"][:5]
    assert all(v.license.get("commercialUseReason") for v in voices if v.noncommercial)


def test_custom_noncommercial_voice_has_a_reason(tmp_path):
    _bundle(tmp_path, "nc", {"language": "kik", "commercialUse": "no", "license": "CC-BY-NC-4.0"})
    (voice,) = catalog.custom_voices(tmp_path)
    assert voice.noncommercial and "CC-BY-NC-4.0" in voice.license["commercialUseReason"]
