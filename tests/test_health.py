"""Gate tests: readiness decision. Pure."""
from semaje_tts.health import readiness, writable

BASE = dict(installed=0, auto_download=True, voice_dir_writable=True, ffmpeg=True, mms_runtime=False,
            allow_noncommercial=False)


def test_fresh_install_with_auto_download_is_ready_with_a_warning():
    r = readiness(**BASE)
    assert r["ready"] and not r["problems"] and "first request" in r["warnings"][0]


def test_no_voices_and_no_download_is_not_ready():
    r = readiness(**{**BASE, "auto_download": False})
    assert not r["ready"] and "TTS_AUTO_DOWNLOAD=false" in r["problems"][0]


def test_unwritable_voice_dir_blocks_only_when_nothing_is_installed():
    assert not readiness(**{**BASE, "voice_dir_writable": False})["ready"]
    assert readiness(**{**BASE, "voice_dir_writable": False, "installed": 2})["ready"]


def test_missing_ffmpeg_and_mms_runtime_degrade_but_do_not_fail():
    r = readiness(**{**BASE, "installed": 1, "ffmpeg": False, "allow_noncommercial": True})
    assert r["ready"] and len(r["warnings"]) == 2 and r["engines"]["mms"] is False
    assert readiness(**{**BASE, "mms_runtime": True, "allow_noncommercial": True})["engines"]["mms"] is True


def test_writable_walks_up_to_an_existing_parent(tmp_path):
    assert writable(tmp_path / "not" / "yet" / "there")


def test_a_file_is_not_a_writable_voice_dir(tmp_path):
    f = tmp_path / "voices"
    f.write_text("oops")
    assert not writable(f) and not writable(f / "piper")
