# Changelog

All notable changes to semaje-tts. Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/);
versions follow [SemVer](https://semver.org/). The version lives in `semaje_tts/__init__.py`
(`pyproject.toml` must match; a gate test and the tag build enforce both). Release: add the
entry here, bump the version, merge, then push tag `vX.Y.Z`.

## [1.1.0] - unreleased

Launch readiness for semaje self-host v1. Audit: [docs/launch-readiness.md](docs/launch-readiness.md).

### Changed (licensing; operators should read this)
- 25 Piper voices whose dataset license is non-commercial or research-only are now flagged
  `commercialUse: "no"` and need `TTS_ALLOW_NONCOMMERCIAL=true`, like MMS-TTS. This includes
  `en_US-lessac-*` (Blizzard 2013 research-only license) and `sw_CD-lanfrica-medium` (dataset
  permits non-profit use only). **Swahili now returns 403 `license_noncommercial` by default**;
  opt in, or install the WAXAL-trained Swahili voice. See [docs/licensing.md](docs/licensing.md).
- `setup.sh` preloads `en_US-libritts_r-medium` and `en_GB-cori-high` instead of
  `en_US-lessac-high` and `sw_CD-lanfrica-medium`.
- A request with neither `language` nor `voice` is 400 `invalid_request` (was 404 `no_voice`).
- `/health` and `/health/ready` return 503 with `ok: false` and `problems` when no voice can be
  served (no license-allowed voice installed and auto-download off or impossible). With
  `TTS_API_TOKEN` set, an unauthenticated `/health` shows only `ok, ready, version,
  allowNoncommercial`. `/health/live` is unchanged.
- `TTS_QUEUE_TIMEOUT_SEC` default 60 -> 30, so queue wait plus `TTS_SYNTH_TIMEOUT_SEC` (240)
  answers inside the platform client's 300 s abort.
- `speed`, `speaker`, `text`, `format` are validated strictly: `"1.5"` or `true` is 422.

### Added
- Every error, including request validation (422), unknown routes (404/405), and oversized
  bodies (413), uses the `{error, code, requestId}` shape.
- `TTS_SYNTH_TIMEOUT_SEC` (504 `timeout`), `TTS_MAX_BODY_BYTES` (413 `payload_too_large`),
  `TTS_SHUTDOWN_GRACE_SEC` (graceful SIGTERM).
- 503 `voice_unavailable` when a voice cannot load (corrupt model, failed download, MMS runtime
  missing) and 503 `encoder_unavailable` when ffmpeg is missing; both were 500s.
- 400 `invalid_text` when the voice produces no audio for the text (was an empty 200).
- `/health` reports `ready`, `problems`, `warnings`, `engines`, and `platform` (arch).
- `ghcr.io/semajehq/semaje-tts:<version>-mms` image with the MMS-TTS runtime.
- CI image smoke on amd64 and native arm64: health, auth, real synthesis validated as non-silent
  speech, mp3 encoding, license gate. `scripts/smoke.py`.
- Structured `synthesize` / `synthesize.rejected` log lines with request id, voice, engine,
  language, characters, audio seconds, and timing.
- OCI labels in the Dockerfile; `.dockerignore`; gate test that no weights are tracked in git.
- Round-trip eval verdict is machine-readable and cannot pass vacuously (missing thresholds and
  unreachable services fail). [docs/evals.md](docs/evals.md).

### Security
- Bearer token compared in constant time; `/health/ready` reachable without the token.
- Custom voice bundles are schema-checked; a bad `.semaje.json` is skipped and logged instead of
  breaking `/voices` for everyone.
- 500 responses no longer echo exception text; caller `x-request-id` values are sanitized.

## [1.0.0] - 2026-10-12

- First standalone release (split from the semaje monorepo): Piper voices, opt-in MMS-TTS,
  custom voices, license-aware voice selection, multi-arch image on GHCR.
