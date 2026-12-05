"""Commercial-use classification for Piper voices. Pure and gate-tested.

semaje-languages records each Piper voice's dataset license as free text with
`commercialUse: "verify"`. That is not enough to keep non-commercial voices
opt-in: 24 of them say CC-BY-NC(-SA) or "non-commercial" in that text, and the
Lessac voices point at the Blizzard 2013 research-only license. This module
turns the free text into "no" where the license is clearly non-commercial and
adds verified per-voice overrides where the text says only "See URL".

Values:
  "no"     - non-commercial or research-only; needs TTS_ALLOW_NONCOMMERCIAL=true
  "verify" - nothing says non-commercial, but semaje has not verified the voice
             (some Piper voices are fine-tuned from other checkpoints); read the
             voice's MODEL_CARD before commercial use. See docs/licensing.md.

Nothing here ever upgrades a voice to "yes".
"""
from __future__ import annotations

import re

# Free-text dataset licenses that forbid commercial use.
_NONCOMMERCIAL = re.compile(
    r"by-nc|cc[\s_-]*by[\s_-]*nc|non[\s_-]?commercial|lessac_blizzard2013|research[\s_-]only",
    re.IGNORECASE,
)

# Voices whose recorded license text is a pointer ("See URL") but whose source
# was read and found to be non-commercial. Each entry cites what was read.
OVERRIDES: dict[str, dict] = {
    "sw_CD-lanfrica-medium": {
        "commercialUse": "no",
        "commercialUseReason": (
            "Dataset page (https://lanfrica.com/record/kiswahili-tts-dataset): "
            "\"The authors permit use for non-profit, educational, and public benefit purposes.\""
        ),
    },
}


def classify(dataset_license: str | None) -> str:
    """'no' when the dataset license text is non-commercial, else 'verify'."""
    return "no" if dataset_license and _NONCOMMERCIAL.search(dataset_license) else "verify"


def piper_license(voice_id: str, license: dict) -> dict:
    """Return a copy of a Piper voice's license with commercialUse set honestly."""
    out = dict(license or {})
    override = OVERRIDES.get(voice_id)
    if override:
        out.update(override)
        return out
    if out.get("commercialUse") == "no" or classify(out.get("dataset")) == "no":
        out["commercialUse"] = "no"
        out.setdefault("commercialUseReason", f"Dataset license is non-commercial: {out.get('dataset')}")
    else:
        out.setdefault("commercialUse", "verify")
    return out
