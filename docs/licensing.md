# Voice licensing

semaje-tts records a license for every voice and returns it in `GET /voices`
and in the `x-semaje-license` header of every synthesis. This page explains
what the `commercialUse` value means and where each claim comes from. It is
engineering documentation, not legal advice.

## The service itself

* Piper engine (`piper-tts`): GPL-3.0-or-later. semaje-tts imports it in
  process, so the published image is a GPL-covered combined work.
* This repository has no LICENSE file yet (see
  [launch-readiness.md](launch-readiness.md), "Needs a decision").

## `commercialUse` values

| value | meaning | served by default |
|---|---|---|
| `yes` | the operator declared it for a custom voice (`.semaje.json`) | yes |
| `verify` | nothing in the recorded license says non-commercial, but semaje has not traced the voice end to end (some Piper voices are fine-tuned from other checkpoints); read the voice's MODEL_CARD before commercial use | yes |
| `no` | non-commercial or research-only | only with `TTS_ALLOW_NONCOMMERCIAL=true` |

The rules live in `semaje_tts/licenses.py` (gate-tested in
`tests/test_licenses.py`). Nothing in semaje-tts ever upgrades a Piper voice to
`yes`.

## Piper voices that are non-commercial

The Piper catalog (from semaje-languages) records each voice's dataset license
as free text. 24 voices say CC-BY-NC, CC-BY-NC-SA, "non-commercial", or point
at the Blizzard 2013 Lessac license; one more is flagged from its source page.
They are listed by `GET /voices` with `noncommercial: true` and
`license.commercialUseReason`.

Two of them were the old defaults:

* **`en_US-lessac-*`** (low, medium, high). Dataset license:
  https://www.cstr.ed.ac.uk/projects/blizzard/2013/lessac_blizzard2013/license.html.
  Clause 3.2 grants a licence "to use the Materials exclusively for Research
  Purposes only", and "Research Purposes" "excludes ... using the Materials for
  any commercial purpose, including the development, marketing,
  commercialisation, sale or licencing of voice synthesis or speech recognition
  products or services". Read 2026-12-04.
* **`sw_CD-lanfrica-medium`** (the only Piper Swahili voice). Its MODEL_CARD
  says "License: See URL" and points at
  https://lanfrica.com/record/kiswahili-tts-dataset, which says: "The authors
  permit use for non-profit, educational, and public benefit purposes." Read
  2026-12-04. Treated as non-commercial.

Consequence: with the default `TTS_ALLOW_NONCOMMERCIAL=false`, **Swahili
returns 403 `license_noncommercial`** until a commercially usable Swahili
voice is installed (train one from WAXAL, below) or the operator opts in.

The new English defaults are `en_GB-cori-high` (LibriVox, public domain) and
`en_US-libritts_r-medium` (LibriTTS-R, CC BY 4.0; its checkpoint MODEL_CARD at
https://huggingface.co/datasets/rhasspy/piper-checkpoints says "Trained from
scatch" [sic], so no Lessac base). Both are `verify`.

## MMS-TTS

Meta MMS-TTS weights are CC-BY-NC-4.0
(https://github.com/facebookresearch/fairseq/tree/main/examples/mms). Every
MMS voice is `commercialUse: "no"`, listed only when
`TTS_ALLOW_NONCOMMERCIAL=true`, and needs the `-mms` image.

## WAXAL-trained voices (Kikuyu, Dholuo, and others)

`training/` fine-tunes Piper voices on Google's WaxalNLP TTS recordings and
exports them with `commercialUse: "yes"`. The claim rests on the dataset card,
https://huggingface.co/datasets/google/WaxalNLP (README read 2026-12-04). Its
TTS license table:

| provider | languages | license |
|---|---|---|
| Makerere University | Acholi, Luganda, Kiswahili, Nyankole | CC-BY-SA-4.0 |
| University of Ghana | Akan (Fante, Twi), Baoule, Ewe | CC-BY-4.0 |
| Media Trust | Fula, Igbo, Hausa, Yoruba, Nigerian Pidgin | CC-BY-SA-4.0 |
| Loud and Clear | Kikuyu, Luganda, Luo, Swahili | CC-BY-SA-4.0 |
| AIMS Senegal | Bambara, Pular, Wolof | CC-BY-SA-4.0 |

No row is non-commercial. The card adds: "Please check the license for the
specific languages you are using, as they may differ between providers."
`training/waxal.py` (`dataset_license`) records CC-BY-4.0 for the University
of Ghana languages (Akan incl. Fante/Twi, Baoule, Ewe) and CC-BY-SA-4.0 for
the rest, matching the table (gate test in `tests/test_training.py`).

Base checkpoint: Piper `en_US/libritts_r/medium`, dataset LibriTTS-R
(http://www.openslr.org/141/), CC BY 4.0 per its MODEL_CARD; the checkpoint
repository is tagged MIT.

What that means for an exported voice:

* Commercial use is allowed with attribution. The `.semaje.json` carries the
  attribution string and semaje-tts returns it in `x-semaje-license`.
* For CC-BY-SA-4.0 sources (Kikuyu, Dholuo, and the rest), share-alike
  applies: distribute the voice under CC-BY-SA-4.0. Akan and Ewe voices only
  need attribution.
* Whether a trained model is an "adaptation" of its training data under
  CC-BY-SA is not settled law. semaje treats it as one and releases these
  voices under CC-BY-SA-4.0, which is the conservative reading.

## Checklist for adding a voice

1. Find the dataset license on its source page, not only the MODEL_CARD.
2. If it is non-commercial, research-only, or "non-profit", it must end up
   `commercialUse: "no"`. For Piper catalog voices whose text does not say so,
   add an entry to `OVERRIDES` in `semaje_tts/licenses.py` quoting the source.
3. For custom voices, set `license`, `commercialUse`, and `attribution` in the
   `.semaje.json`.
