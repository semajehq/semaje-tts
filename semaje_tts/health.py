"""Readiness: can this process serve speech right now? `readiness()` is pure and gate-tested."""
from __future__ import annotations

import importlib.util
import os
import platform
import shutil
from functools import lru_cache
from pathlib import Path

from . import config


def readiness(*, installed: int, auto_download: bool, voice_dir_writable: bool, ffmpeg: bool,
              mms_runtime: bool, allow_noncommercial: bool) -> dict:
    """Decide ready/not-ready and list what an operator should fix.

    Not ready (503) only when no request could succeed: no installed voice that
    the license settings allow, and no way to fetch one. Everything that only degrades service is a warning.
    """
    problems, warnings = [], []
    if installed == 0 and not auto_download:
        problems.append("No servable voice is installed and TTS_AUTO_DOWNLOAD=false: install voices into "
                        "TTS_VOICE_DIR (license-blocked ones do not count) or enable auto-download.")
    if installed == 0 and auto_download and not voice_dir_writable:
        problems.append("No servable voice is installed and TTS_VOICE_DIR is not writable, so auto-download "
                        "cannot store one. Fix the volume ownership (uid 10001 in the image).")
    if installed == 0 and auto_download and voice_dir_writable:
        warnings.append("No voice installed yet; the first request per language downloads one (60-140 MB).")
    if not ffmpeg:
        warnings.append("ffmpeg not found (FFMPEG_BIN): only format=wav works.")
    if allow_noncommercial and not mms_runtime:
        warnings.append("TTS_ALLOW_NONCOMMERCIAL=true but the MMS-TTS runtime is not installed: MMS voices "
                        "return 503 voice_unavailable. Use the -mms image.")
    return {
        "ready": not problems,
        "problems": problems,
        "warnings": warnings,
        "engines": {"piper": True, "custom": True, "mms": bool(mms_runtime and allow_noncommercial)},
    }


def writable(path: Path) -> bool:
    """Can the service create files under path (creating missing directories as needed)?"""
    probe = path
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    return probe.is_dir() and os.access(probe, os.W_OK | os.X_OK)


def ffmpeg_ok() -> bool:
    return shutil.which(config.FFMPEG_BIN) is not None


def cached_mms_models(cache_dir: Path) -> set[str]:
    """MMS-TTS model codes (e.g. "kik") fully present in the cache, usable without a download."""
    found = set()
    if not cache_dir.is_dir():
        return found
    for model in cache_dir.glob("models--facebook--mms-tts-*"):
        try:  # offline loads resolve refs/main -> snapshots/<sha>, so only that snapshot counts
            revision = (model / "refs" / "main").read_text(encoding="utf-8").strip()
        except (OSError, UnicodeDecodeError):
            continue
        if revision and "/" not in revision and _complete_snapshot(model / "snapshots" / revision):
            found.add(model.name[len("models--facebook--mms-tts-"):])
    return found


def _complete_snapshot(snap: Path) -> bool:
    """config + tokenizer vocab + weights: an interrupted download does not count."""
    weights = (snap / "model.safetensors").is_file() or (snap / "pytorch_model.bin").is_file()
    return weights and (snap / "config.json").is_file() and (snap / "vocab.json").is_file()


@lru_cache(maxsize=1)
def mms_runtime() -> bool:
    """True when the optional MMS-TTS dependencies (requirements-mms.txt) are importable."""
    return all(importlib.util.find_spec(m) is not None for m in ("torch", "transformers", "uroman"))


@lru_cache(maxsize=1)
def platform_info() -> dict:
    return {"arch": platform.machine(), "python": platform.python_version(), "cuda": config.USE_CUDA}
