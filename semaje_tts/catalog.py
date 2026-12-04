"""Voice catalog + selection. Selection is pure and gate-tested.

Three voice sources, each with its license recorded:

* piper   — Piper voices (engine GPL-3.0; each voice's dataset license varies,
            see license.dataset). Commercial-safe default.
* custom  — operator-supplied Piper-format voices for languages nobody ships
            (train one for Kikuyu, drop it in TTS_CUSTOM_VOICE_DIR).
* mms     — Meta MMS-TTS, ~1100 languages. Weights are CC-BY-NC-4.0, so it is
            only offered when TTS_ALLOW_NONCOMMERCIAL=true.
"""
from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field, asdict
from functools import lru_cache
from pathlib import Path

from semaje_languages import Language, UnknownLanguage, piper_catalog, registry

from . import config, licenses

log = logging.getLogger("semaje.tts")

QUALITY_RANK = {"high": 0, "medium": 1, "low": 2, "x_low": 3}
MMS_LICENSE = {
    "engine": "MIT (transformers VITS: Apache-2.0)",
    "weights": "CC-BY-NC-4.0",
    "url": "https://github.com/facebookresearch/fairseq/tree/main/examples/mms",
    "commercialUse": "no",
    "commercialUseReason": "Meta MMS-TTS weights are CC-BY-NC-4.0 (non-commercial).",
}


class VoiceError(Exception):
    status = 404
    code = "no_voice"

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


class MissingLanguage(VoiceError):
    status = 400
    code = "invalid_request"


class LicenseBlocked(VoiceError):
    status = 403
    code = "license_noncommercial"


@dataclass
class Voice:
    id: str
    engine: str                 # piper | custom | mms
    language: str               # canonical code
    name: str
    quality: str = "medium"
    locale: str | None = None
    speakers: int = 1
    speaker_names: list = field(default_factory=list)
    default_speaker: int | None = None
    size_bytes: int = 0
    license: dict = field(default_factory=dict)
    files: list = field(default_factory=list)

    @property
    def noncommercial(self) -> bool:
        return self.license.get("commercialUse") == "no"

    def to_dict(self) -> dict:
        d = asdict(self)
        d["sizeBytes"] = d.pop("size_bytes")
        d["noncommercial"] = self.noncommercial
        d["speakerNames"] = d.pop("speaker_names")
        d["defaultSpeaker"] = d.pop("default_speaker")
        return d


@lru_cache(maxsize=1)
def piper_voices() -> tuple[Voice, ...]:
    return tuple(
        Voice(
            id=v["id"], engine="piper", language=v["language"], name=v["id"].split("-")[1],
            quality=v["quality"], locale=v["locale"], speakers=v["speakers"], size_bytes=v["sizeBytes"],
            license=licenses.piper_license(v["id"], v["license"]), files=v["files"],
        )
        for v in piper_catalog()
    )


# A custom voice id ends up in a response header and a file name: keep it boring.
CUSTOM_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
COMMERCIAL_USE = ("yes", "no", "verify")
_warned: set = set()


def custom_meta_problem(meta) -> str | None:
    """Why a .semaje.json is unusable, or None. Pure; schema in contract.md."""
    if not isinstance(meta, dict):
        return "metadata must be a JSON object"
    if not isinstance(meta.get("language"), str) or not meta["language"].strip():
        return "language must be a non-empty string"
    for key in ("name", "license", "attribution"):
        if key in meta and meta[key] is not None and not isinstance(meta[key], str):
            return f"{key} must be a string"
    if "quality" in meta and (not isinstance(meta["quality"], str) or meta["quality"] not in QUALITY_RANK):
        return f"quality must be one of {', '.join(QUALITY_RANK)}"
    if meta.get("commercialUse", "verify") not in COMMERCIAL_USE:
        return f"commercialUse must be one of {', '.join(COMMERCIAL_USE)}"
    names = meta.get("speakers")
    if names is not None and (not isinstance(names, list) or not all(isinstance(n, str) for n in names)
                              or len(names) > 10_000):
        return "speakers must be a list of names"
    default = meta.get("defaultSpeaker")
    if default is not None:
        if not names:
            return "defaultSpeaker needs a non-empty speakers list"
        if isinstance(default, bool) or not isinstance(default, int) or not 0 <= default < len(names):
            return f"defaultSpeaker must be an integer from 0 to {len(names) - 1}"
    return None


def _skip(path: Path, reason: str) -> None:
    key = (str(path), reason)
    if key not in _warned:  # the directory is rescanned per request; warn once per bundle and reason
        _warned.add(key)
        log.warning("custom_voice.skipped", extra={"fields": {"file": path.name, "reason": reason}})


def custom_voices(directory: Path | None = None) -> list[Voice]:
    """Scan the operator's custom voice dir. Each voice needs a <id>.semaje.json naming its language.

    Bundles that fail validation are skipped (and logged once), never fatal:
    one bad file must not take /voices or /synthesize down for every language.
    """
    root = directory or config.CUSTOM_VOICE_DIR
    voices = []
    if not root.is_dir():
        return voices
    for meta_path in sorted(root.glob("*.semaje.json")):
        voice_id = meta_path.name[: -len(".semaje.json")]
        if not CUSTOM_ID.fullmatch(voice_id):
            _skip(meta_path, "voice id must match [A-Za-z0-9._-] and be at most 128 characters")
            continue
        if not (root / f"{voice_id}.onnx").is_file() or not (root / f"{voice_id}.onnx.json").is_file():
            _skip(meta_path, "missing .onnx or .onnx.json next to it")
            continue
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, RecursionError) as exc:  # RecursionError: absurdly nested JSON
            _skip(meta_path, f"unreadable metadata: {exc.__class__.__name__}")
            continue
        problem = custom_meta_problem(meta)
        if problem:
            _skip(meta_path, problem)
            continue
        try:
            lang = registry().resolve(meta["language"])
        except UnknownLanguage:
            lang = None
        if lang is None:
            _skip(meta_path, f"unknown language {meta['language']!r}")
            continue
        names = meta.get("speakers") or []
        voices.append(Voice(
            id=f"custom:{voice_id}", engine="custom", language=lang.code, name=meta.get("name") or voice_id,
            quality=meta.get("quality", "medium"),
            speakers=max(1, len(names)), speaker_names=list(names),
            default_speaker=meta.get("defaultSpeaker") if names else None,
            license={"dataset": meta.get("license"), "commercialUse": meta.get("commercialUse", "verify"),
                     "attribution": meta.get("attribution"),
                     **({"commercialUseReason": f"Declared non-commercial in {voice_id}.semaje.json "
                                                f"(license: {meta.get('license') or 'unspecified'})."}
                        if meta.get("commercialUse") == "no" else {})},
            files=[f"{voice_id}.onnx", f"{voice_id}.onnx.json"],
        ))
    return voices


def mms_voice(lang: Language) -> Voice | None:
    if not lang.mms_tts:
        return None
    return Voice(id=f"mms:{lang.mms_tts}", engine="mms", language=lang.code, name=f"MMS {lang.name}",
                 quality="medium", license=dict(MMS_LICENSE))


def all_voices(allow_noncommercial: bool | None = None) -> list[Voice]:
    allow = config.ALLOW_NONCOMMERCIAL if allow_noncommercial is None else allow_noncommercial
    voices = [*custom_voices(), *piper_voices()]
    if allow:
        voices += [v for lang in registry().languages if (v := mms_voice(lang))]
    return voices


def _region(raw: str | None) -> str | None:
    if not raw:
        return None
    parts = raw.replace("_", "-").split("-")
    return next((p.upper() for p in parts[1:] if len(p) == 2), None)


def choose_voice(
    language: str | None,
    voice_id: str | None,
    voices: list[Voice],
    allow_noncommercial: bool,
    installed: set[str] | None = None,
) -> Voice:
    """Pick the voice for a request. Deterministic given its inputs."""
    installed = installed or set()
    if voice_id:
        if voice_id.startswith("mms:"):
            try:
                lang = registry().resolve(voice_id[4:]) if voice_id[4:] else None
            except UnknownLanguage:
                lang = None
            found = mms_voice(lang) if lang else None
        else:
            found = next((v for v in voices if v.id == voice_id), None)
        if found is None:
            raise VoiceError(f"Unknown voice {voice_id!r}. GET /voices lists the available voices.")
        if found.noncommercial and not allow_noncommercial:
            raise LicenseBlocked(
                f"Voice {voice_id} is licensed for non-commercial use only "
                f"({found.license.get('weights') or found.license.get('dataset') or 'see GET /voices'}). "
                "An operator must set TTS_ALLOW_NONCOMMERCIAL=true to enable it."
            )
        return found

    lang = registry().resolve(language)
    if lang is None:
        raise MissingLanguage("Pass a language (e.g. 'sw', 'kik', 'yo') or a voice id.")
    region = _region(language)

    def rank(v: Voice):
        return (
            {"custom": 0, "piper": 1, "mms": 2}.get(v.engine, 3),
            0 if region and v.locale and v.locale.endswith(f"_{region}") else 1,
            0 if v.id in installed else 1,
            QUALITY_RANK.get(v.quality, 9),
            v.id,
        )

    candidates = sorted((v for v in voices if v.language == lang.code), key=rank)
    commercial = [v for v in candidates if not v.noncommercial]
    if commercial:
        return commercial[0]
    if allow_noncommercial:
        if candidates:
            return candidates[0]
        mms = mms_voice(lang)
        if mms:
            return mms
    mms = mms_voice(lang)
    if mms or candidates:
        raise LicenseBlocked(
            f"No commercially licensed voice exists for {lang.name}. "
            f"{'A Piper voice' if candidates else 'MMS-TTS'} covers it under a non-commercial license; "
            "set TTS_ALLOW_NONCOMMERCIAL=true to use it, or add a custom voice."
        )
    raise VoiceError(
        f"No voice is available for {lang.name} ({lang.code}). Add a Piper-format voice to "
        "TTS_CUSTOM_VOICE_DIR with a .semaje.json naming this language."
    )
