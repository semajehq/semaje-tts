# TTS Service: Contract (v1)

Open-source text-to-speech. Base URL `TTS_URL` (default `http://localhost:8012`).
Optional `TTS_API_TOKEN` bearer auth on every route except `/health`,
`/health/ready`, and `/health/live` (compared in constant time). The platform
client is `semaje/services/speech/tts-client.ts`.

## Voices and licenses

| engine | coverage | license | default |
|---|---|---|---|
| `piper` | 177 voices, 58 locales | engine GPL-3.0-or-later; per-voice dataset license recorded | on, except 25 non-commercial voices (opt-in) |
| `custom` | any language you train | yours (declared in `.semaje.json`) | on (drop files in `TTS_CUSTOM_VOICE_DIR`) |
| `mms` | ~1,100 languages (Meta MMS-TTS) | weights **CC-BY-NC-4.0** | off; `TTS_ALLOW_NONCOMMERCIAL=true` and the `-mms` image |

Every voice carries `license.commercialUse`:

* `"no"`: non-commercial or research-only (MMS-TTS, Piper voices whose dataset
  license says CC-BY-NC or research-only, e.g. `en_US-lessac-*`,
  `sw_CD-lanfrica-medium`). Never chosen or served unless
  `TTS_ALLOW_NONCOMMERCIAL=true`. `license.commercialUseReason` says why
  (every engine, including custom voices declared `no`).
* `"verify"`: nothing says non-commercial, but semaje has not verified the
  voice end to end; check its MODEL_CARD before commercial use.
* `"yes"`: declared by the operator for a custom voice (the WAXAL-trained
  voices: see [docs/licensing.md](docs/licensing.md)).

Selection (`catalog.choose_voice`, pure): explicit `voice`, else for the
language: custom → Piper → MMS (only if allowed); commercially usable voices
before non-commercial ones; within an engine prefer the requested region
(`en-GB`), then installed voices, then quality. If only non-commercial voices
exist and they are not allowed: **403 `license_noncommercial`** with the
remedy. No voice at all: **404 `no_voice`**.

Custom voice: `<id>.onnx` + `<id>.onnx.json` (Piper format) + `<id>.semaje.json`
`{"language": "kik_Latn", "name": "Mumbi", "license": "CC-BY-4.0", "commercialUse": "yes",
"speakers": ["Female 2", "Male 1"], "defaultSpeaker": 0, "attribution": "...", "quality": "medium"}`.
`<id>` matches `[A-Za-z0-9][A-Za-z0-9._-]{0,127}`. `language` is required;
`commercialUse` is `yes|no|verify` (default `verify`); `speakers` is a list of
names; `defaultSpeaker` is an index into it. A bundle that fails these checks
is skipped and logged once (`custom_voice.skipped`), never fatal.
Multi-speaker voices honor `speaker` (index into `speakers`); out-of-range is 400.
`training/` produces these bundles.

## `POST /synthesize` (JSON)

`{ "text": "...", "language": "sw", "voice": null, "format": "wav|mp3|ogg|webm|flac", "speed": 1.0, "speaker": null }`

`language` or `voice` is required. Returns audio bytes with `content-type`
`audio/wav`, `audio/mpeg`, `audio/ogg`, `audio/webm`, or `audio/flac`, mono.
WAV is 16-bit PCM at the voice's sample rate; compressed formats may be
resampled by the encoder (Opus in ogg/webm runs at 48 kHz), so read the rate
from the decoder. Headers: `x-semaje-voice`,
`x-semaje-engine`, `x-semaje-language` (canonical), `x-semaje-duration`
(seconds), `x-semaje-license` (JSON), `x-semaje-synthesis-ms`, `x-request-id`.

Text is NFC-normalized, control characters removed, split at sentence ends
across scripts (Latin, Ethiopic, Devanagari, Arabic, CJK) into
≤`TTS_CHUNK_CHARS` chunks. Max `TTS_MAX_CHARS` characters; request bodies over
`TTS_MAX_BODY_BYTES` are refused before parsing.

`x-request-id`: a caller value matching `[A-Za-z0-9._:-]{1,128}` is echoed
and logged (the platform forwards its own); anything else is replaced by a
fresh id.

## Errors

Every error body is `{error, code, requestId}` and carries `x-request-id`.
The one exception is an unready `/health` / `/health/ready`: its 503 keeps the
readiness object shape below, so health clients parse one shape.

| status | code | when |
|---|---|---|
| 400 | `invalid_text` | empty after cleaning, over `TTS_MAX_CHARS`, speaker out of range, or the voice produced no audio for the text |
| 400 | `invalid_format` | format not in the list above |
| 400 | `unknown_language` | language code not recognised |
| 400 | `invalid_request` | neither `language` nor `voice` |
| 401 | `unauthorized` | token required and missing or wrong |
| 403 | `license_noncommercial` | only non-commercial voices exist (or one was named) and `TTS_ALLOW_NONCOMMERCIAL=false` |
| 404 | `no_voice` | unknown voice id, or no voice for the language |
| 404 / 405 | `not_found` / `method_not_allowed` | unknown route or method |
| 413 | `payload_too_large` | body over `TTS_MAX_BODY_BYTES` |
| 422 | `invalid_request` | body fails validation: bad JSON, missing `text`, wrong types, `speed` outside 0.25-4, negative `speaker` |
| 500 | `internal` | unexpected failure; the message names the request id, details are only in the log |
| 502 | `download_failed` | `POST /voices/download` could not fetch the voice |
| 503 | `busy` | all `TTS_MAX_CONCURRENCY` slots taken for `TTS_QUEUE_TIMEOUT_SEC`; `Retry-After: 10` |
| 503 | `voice_unavailable` | the voice cannot load here: not installed with `TTS_AUTO_DOWNLOAD=false`, download or model load failed, or the MMS runtime is missing from this image |
| 503 | `encoder_unavailable` | a compressed format was asked for and ffmpeg is missing |
| 504 | `timeout` | synthesis exceeded `TTS_SYNTH_TIMEOUT_SEC` |

## Other routes

* `GET /voices?language=`: `{count, languages, allowNoncommercial, voices: [{id,
  engine, language, name, quality, locale, speakers, speakerNames,
  defaultSpeaker, sizeBytes, license, files, noncommercial, installed}]}`.
  Non-commercial Piper voices are listed with `noncommercial: true`; MMS voices
  are listed only when allowed. `installed` is true when the voice can load
  without a download (MMS: a complete cached snapshot).
* `POST /voices/download {voice}`: fetch a catalog Piper voice into
  `TTS_VOICE_DIR`. `{ok, voice}`.
* `GET /health` (alias `/health/ready`): `{ok, ready, problems[], warnings[],
  engines: {piper, custom, mms}, platform: {arch, python, cuda}, version,
  allowNoncommercial, autoDownload, loadedVoices, installedVoices}`. 200 when
  ready, **503 with `ok: false`** when no voice can be served (no
  license-allowed voice installed and auto-download off or the voice dir not
  writable). When `TTS_API_TOKEN` is set, a request without the token gets
  only `{ok, ready, version, allowNoncommercial}` (same status code); send the
  token to get `problems`, `warnings`, and the rest.
* `GET /health/live`: `{ok: true}` while the process is up. Use it for
  container liveness.
* `GET /metrics`: Prometheus text.
