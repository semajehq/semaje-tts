"""Gate tests: non-commercial voices are flagged and stay opt-in. Pure, no network."""
import re
from pathlib import Path

import pytest

from semaje_tts import catalog, licenses
from semaje_tts.catalog import choose_voice

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("text,expected", [
    ("CC BY-NC-SA 4.0", "no"),
    ("https://creativecommons.org/licenses/by-nc/4.0/", "no"),
    ("http://creativecommons.org/licenses/by-nc-sa/4.0/", "no"),
    ("CC BY-NC-SA 3.0 (**non-commercial**)", "no"),
    ("Non-commercial use (see https://www.data-baker.com/data/index/TNtts/)", "no"),
    ("https://www.cstr.ed.ac.uk/projects/blizzard/2013/lessac_blizzard2013/license.html", "no"),
    ("research only", "no"),
    ("CC0", "verify"),
    ("CC BY 4.0", "verify"),
    ("CC-BY-SA 4.0 International", "verify"),
    ("public domain", "verify"),
    ("See URL", "verify"),
    (None, "verify"),
    ("", "verify"),
])
def test_classify(text, expected):
    assert licenses.classify(text) == expected


def test_piper_license_never_upgrades_and_keeps_upstream_no():
    assert licenses.piper_license("x", {"dataset": "CC0"})["commercialUse"] == "verify"
    assert licenses.piper_license("x", {"dataset": "CC0", "commercialUse": "no"})["commercialUse"] == "no"
    out = licenses.piper_license("x", {"dataset": "CC BY-NC 4.0", "commercialUse": "verify"})
    assert out["commercialUse"] == "no" and "CC BY-NC 4.0" in out["commercialUseReason"]


def test_known_noncommercial_voices_are_flagged():
    by_id = {v.id: v for v in catalog.piper_voices()}
    for vid in ("en_US-lessac-high", "en_US-lessac-medium", "en_US-lessac-low", "sw_CD-lanfrica-medium",
                "en_US-ryan-high", "ko_KR-kss-medium"):
        assert by_id[vid].noncommercial, vid
        assert by_id[vid].license["commercialUseReason"]
    assert not by_id["en_GB-cori-high"].noncommercial          # LibriVox, public domain
    assert not by_id["en_US-libritts_r-medium"].noncommercial  # LibriTTS-R, CC BY 4.0


def test_every_voice_text_that_says_noncommercial_is_flagged():
    """Catch new catalog entries the regex misses: any 'nc'/'commercial'/'research' wording must be 'no'."""
    suspicious = re.compile(r"\bnc\b|-nc|commercial|research", re.IGNORECASE)
    for v in catalog.piper_voices():
        if suspicious.search(v.license.get("dataset") or ""):
            assert v.noncommercial, (v.id, v.license.get("dataset"))
    assert sum(v.noncommercial for v in catalog.piper_voices()) >= 25


def test_noncommercial_piper_voices_need_opt_in_when_asked_for_by_id():
    with pytest.raises(catalog.LicenseBlocked):
        choose_voice(None, "en_US-lessac-high", list(catalog.piper_voices()), allow_noncommercial=False)
    v = choose_voice(None, "en_US-lessac-high", list(catalog.piper_voices()), allow_noncommercial=True)
    assert v.id == "en_US-lessac-high"


def test_english_default_never_picks_a_noncommercial_voice_even_if_installed():
    voices = list(catalog.piper_voices())
    v = choose_voice("en-US", None, voices, allow_noncommercial=False, installed={"en_US-lessac-high"})
    assert not v.noncommercial


def test_setup_preloads_only_commercially_usable_voices():
    match = re.search(r'PRELOAD="\$\{TTS_PRELOAD:-([^}]*)\}"', (ROOT / "setup.sh").read_text())
    by_id = {v.id: v for v in catalog.piper_voices()}
    preload = match.group(1).split()
    assert preload and all(not by_id[vid].noncommercial for vid in preload)


def test_voices_listing_flags_noncommercial():
    d = next(v for v in catalog.piper_voices() if v.id == "sw_CD-lanfrica-medium").to_dict()
    assert d["noncommercial"] is True and d["license"]["commercialUse"] == "no"
