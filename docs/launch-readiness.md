# semaje-tts launch readiness (self-host v1)

Audit of `main` at `60f55aa` (tag `v1.0.0` points at `139ebd5`), 2026-12-04.
Each row is PASS or GAP at audit time, with the evidence (file:line on `main`).
The "Fix" column names the planned change on `feat/launch-readiness`. The
"Status after fixes" section at the bottom is filled in only once each fix and
its tests are committed.

Platform client read: `semaje/services/speech/tts-client.ts`. Compose read:
`semaje/docker-compose.yml` (service `tts`).

## 1. Contract (contract.md vs code vs platform client)

| # | Item | Status | Evidence | Fix |
|---|---|---|---|---|
| 1.1 | `POST /synthesize` body fields `text, language, voice, format, speed, speaker` | PASS | `semaje_tts/app.py:172-178`; client sends `text, language, voice, format, speed` (`tts-client.ts:47-54`) | |
| 1.2 | Formats `wav, mp3, ogg, webm, flac` match the client union type | PASS (webm untested) | `semaje_tts/encode.py:10-16`, `tts-client.ts:51`; `tests/test_api.py:55` covers mp3/ogg/flac only | contract test for every format |
| 1.3 | Provenance headers `x-semaje-*` + `x-request-id` | PASS | `app.py:225-233`; client forwards every `x-semaje-*` (`tts-client.ts:65`) | contract test asserts all seven |
| 1.4 | Error body `{error, code, requestId}` on every error | GAP | 422 comes from FastAPI as `{"detail": [...]}` (no `code`), so the client reports `tts_error` (`tts-client.ts:19`). Missing `text` or bad JSON gives the same shape | JSON error handler, code `invalid_request` |
| 1.5 | No language and no voice | GAP | returns 404 `no_voice` (`catalog.py:155-157`); it is a client error, not a missing voice | 400 `invalid_request` |
| 1.6 | Undocumented codes | GAP | 500 `internal` (`app.py:220`), 502 `download_failed` (`app.py:167`), 401 `unauthorized` code missing from contract | documented in contract.md |
| 1.7 | `GET /voices` shape `{voices[], allowNoncommercial}` used by client | PASS | `app.py:135-148`, `tts-client.ts:42-46` | contract test on per-voice fields |
| 1.8 | `GET /health` returns `{ok, allowNoncommercial}` used by client | PASS | `app.py:121-131`, `tts-client.ts:33-40` | |
| 1.9 | Speaker index validation | PASS | `app.py:189-190`, `tests/test_api.py:121` | |

## 2. Release

| # | Item | Status | Evidence | Fix |
|---|---|---|---|---|
| 2.1 | Tag push builds and publishes multi-arch to `ghcr.io/semajehq/semaje-tts` | PASS | `.github/workflows/ci.yml:3-6, 52-63` (`linux/amd64,linux/arm64`, semver tags) | |
| 2.2 | OCI `source` label | PASS (CI only) | `docker/metadata-action` labels (`ci.yml:43-51`); local `docker build` gets none | `LABEL`s in Dockerfile |
| 2.3 | OCI `licenses` label | GAP | repo has no LICENSE file (`gh repo view` licenseInfo null), so the label is empty | NEEDS DECISION by Mark (see below) |
| 2.4 | CHANGELOG | GAP | no CHANGELOG.md | CHANGELOG.md (Keep a Changelog) |
| 2.5 | Version discipline | GAP | version lives in `pyproject.toml:4` and `app.py:23` with nothing keeping them equal or tied to the tag | single source + gate test + CI tag check |
| 2.6 | MMS opt-in usable from a published image | GAP | CI builds with default `MMS=0` (`Dockerfile:6`, `ci.yml:53-63`), so `TTS_ALLOW_NONCOMMERCIAL=true` lists MMS voices that then fail with `ModuleNotFoundError` -> 500 | `-mms` image variant + 503 `voice_unavailable` when runtime missing |
| 2.7 | GHCR package visibility public | OPERATOR | GitHub UI only | operator action |

## 3. Image smoke in CI

| # | Item | Status | Evidence | Fix |
|---|---|---|---|---|
| 3.1 | Build, run, wait for health, synthesize, validate audio | GAP | `ci.yml:33-36` only imports the catalog inside the image | `scripts/smoke.py` + CI step (amd64 and native arm64) |
| 3.2 | No voice weights in git | PASS (unguarded) | `git ls-files` has no `.onnx`; `.gitignore` does not block them | `.gitignore` + gate test |
| 3.3 | Voices download at runtime | PASS | `engines/piper_engine.py:27-37`, `config.py:24` | |

## 4. Security

| # | Item | Status | Evidence | Fix |
|---|---|---|---|---|
| 4.1 | Token enforced on non-health routes | PASS | `app.py:97-101` | |
| 4.2 | Constant-time compare | GAP | plain `!=` at `app.py:98` | `hmac.compare_digest` |
| 4.3 | `/health/ready` reachable without token | GAP | alias at `app.py:121` missing from `PUBLIC_PATHS` (`app.py:90`) | added |
| 4.4 | Text length limit | PASS | `text.py:32-37`, `config.py:27` | |
| 4.5 | Request body size bounded before parsing | GAP | any JSON body is read and parsed before the `TTS_MAX_CHARS` check | 413 `payload_too_large` ASGI guard |
| 4.6 | Voice id validation (no traversal, no arbitrary model) | PASS (untested) | ids must match the catalog or the custom-dir scan (`catalog.py:146-152`); `mms:` maps through the language registry | gate tests for `../`, absolute paths, `mms:` junk |
| 4.7 | Custom voice registration validated | GAP | `catalog.py:97-110`: a `.semaje.json` that is a list raises `TypeError` and takes `/voices` down; non-int `defaultSpeaker` gives 500 at synthesis | strict schema check, bad bundles skipped and logged |
| 4.8 | Non-root user | PASS | `Dockerfile:21-22` (uid 10001) | |
| 4.9 | No secrets or internals in responses/logs | GAP | 500 returns `str(exc)` to clients (`app.py:220`); 503 returns `str(exc)` of OS errors, which carry server paths (`app.py:216`); 502 echoes the download error (`app.py:167`); client `x-request-id` echoed unbounded into logs (`app.py:95`) | generic 500/502/503 bodies for OS errors, details only in the log; sanitized request id |

## 5. Licensing

| # | Item | Status | Evidence | Fix |
|---|---|---|---|---|
| 5.1 | Every voice's license recorded and surfaced in `/voices` and `x-semaje-license` | PASS | `catalog.py:58-70`, `app.py:231` | |
| 5.2 | Non-commercial Piper voices flagged and opt-in | GAP (launch blocker) | every Piper voice is `commercialUse: "verify"` (`catalog.py:79-84`, from semaje-languages), including 24 whose dataset license says non-commercial (CC-BY-NC, CC-BY-NC-SA, Blizzard 2013 research-only). `en_US-lessac-high`, the default English preload in `setup.sh:20`, is research-only | `semaje_tts/licenses.py` classifier + verified overrides |
| 5.3 | Default Swahili voice | GAP (launch blocker) | `sw_CD-lanfrica-medium` (`setup.sh:20`) records "See URL"; the dataset page says "The authors permit use for non-profit, educational, and public benefit purposes" | marked non-commercial; Swahili needs opt-in or the WAXAL voice |
| 5.4 | MMS-TTS CC-BY-NC opt-in and flagged | PASS | `catalog.py:23-28, 119-123, 145-151`, `tests/test_catalog.py:67` | |
| 5.5 | WAXAL "commercially usable" claim backed by dataset license | GAP | asserted in `training/README.md` and `training/waxal.py:136` with no citation | `docs/licensing.md` quoting the WaxalNLP card per language |

## 6. Robustness

| # | Item | Status | Evidence | Fix |
|---|---|---|---|---|
| 6.1 | Concurrency bounded | PASS | `app.py:87, 200-204` | |
| 6.2 | Synthesis timeout | GAP | queue timeout only; a stuck synthesis holds the request until the client's 5 min abort (`tts-client.ts:60`) | `TTS_SYNTH_TIMEOUT_SEC` -> 504 `timeout`, slot held until the thread ends. Residual: a Python thread cannot be killed, so a synthesis that never returns keeps its slot until restart (all slots stuck = 503 `busy`). Piper/ONNX calls are bounded by text length in practice; a killable worker process is the full fix |
| 6.3 | Empty / huge text | PASS | `tests/test_api.py:74-89` | |
| 6.4 | Unpronounceable text (emoji only, script the voice cannot read) | GAP | engine returns 0 samples; service answers 200 with an empty WAV | 400 `invalid_text` |
| 6.5 | Unknown language / voice per contract | PASS | `tests/test_api.py:66-82` | |
| 6.6 | Graceful shutdown | GAP | `uvicorn.run` has no `timeout_graceful_shutdown` (`app.py:237`); an in-flight synthesis outlives Docker's 10 s stop | `TTS_SHUTDOWN_GRACE_SEC` |
| 6.7 | Health reflects voice readiness | GAP | `/health` is always `ok: true` (`app.py:121-131`) even with zero voices and `TTS_AUTO_DOWNLOAD=false` | readiness function, 503 when nothing can be served |
| 6.8 | Memory bounded by loaded-voice LRU | PASS | `app.py:47-66`, `tests/test_api.py:110` | |

## 7. Observability

| # | Item | Status | Evidence | Fix |
|---|---|---|---|---|
| 7.1 | Structured JSON logs with request id and timing | PASS | `app.py:27-31, 104-106` | |
| 7.2 | Voice chosen, engine, chars, audio seconds per synthesis | GAP | not logged | `synthesize` log line |
| 7.3 | Rejected requests logged with their code | GAP | only 500s logged (`app.py:219`) | `synthesize.rejected` log line |

## 8. Platform fit

| # | Item | Status | Evidence | Fix |
|---|---|---|---|---|
| 8.1 | Env compose sets are honoured | PASS | compose sets `TTS_ALLOW_NONCOMMERCIAL, TTS_AUTO_DOWNLOAD, TTS_API_TOKEN`; read in `config.py:21-32` | |
| 8.2 | arm64 runtime verified | GAP | arm64 image is built but never run | native arm64 smoke job |
| 8.3 | Limitations reported in `/health` | GAP | no engine/arch info | `/health.engines`, `/health.platform` |
| 8.4 | Platform runs the fixed image | GAP (other repo) | compose pins `ghcr.io/semajehq/semaje-tts:${SEMAJE_TTS_VERSION:-1.0.0}` (`semaje/docker-compose.yml:98`), which serves research-only Lessac voices by default | operator action: after tagging, bump the compose default to the new version |

## 9. Evals

| # | Item | Status | Evidence | Fix |
|---|---|---|---|---|
| 9.1 | Round-trip eval with per-language CER threshold | PASS | `evals/eval_roundtrip.py`, `evals/roundtrip_thresholds.json` | |
| 9.2 | Machine-readable pass/fail that cannot pass vacuously | GAP | a language without a threshold passes (`eval_roundtrip.py:99`); an unreachable service crashes with a traceback (`:91` catches `HTTPError` only) | pure `verdict()` + exit codes 0/1/2 + gate tests |
| 9.3 | Eval documented | GAP | one README line | `docs/evals.md` |
| 9.4 | Training documented as optional/advanced | PASS (partial) | `training/README.md` | README marks it optional |

## 10. Docs

| # | Item | Status | Evidence | Fix |
|---|---|---|---|---|
| 10.1 | Operator section: sizing, env vars, adding voices, troubleshooting | GAP | README has none; 6 env vars undocumented | README operator section |

## Needs a decision from Mark

* **Repository license.** No LICENSE file in semaje-tts (or semaje, semaje-stt,
  semaje-languages). The service imports `piper-tts` (GPL-3.0-or-later) in
  process, so the image is a GPL combined work whatever the repo license is.
  Recommendation: GPL-3.0-or-later for semaje-tts. Not chosen here because a
  license is a legal decision.

## Status after fixes

Commits on `feat/launch-readiness`: `66e22fa` (licensing, contract,
security, robustness, health, logs), `96b1190` (CI smoke, -mms image,
version discipline), `c22e99b` (eval gate), then this docs commit. Gate tests:
52 on `main`, 203 now (`make test`, about 1.5 s).

| area | status | how it is closed |
|---|---|---|
| 1. Contract | PASS | contract.md matches code and tts-client.ts; every error is `{error, code, requestId}` (`tests/test_api.py::assert_contract_error`), all five formats checked by magic bytes, 422/404/405/413 shapes, `/voices` field set pinned |
| 2. Release | PASS except 2.3, 2.7 | tag must equal `semaje_tts.__version__` (CI), pyproject/CHANGELOG kept in step by `tests/test_release.py`, OCI labels in Dockerfile and metadata-action, `-mms` variant published |
| 3. Image smoke | PASS | `scripts/smoke.py` in CI on amd64 and native arm64 (real `en_GB-cori-high` speech: 3.4 s, RMS 0.18, mp3 frames, 401, 403 for the restricted voice, SIGTERM stop in 1 s); MMS variant synthesizes `mms:eng`; no weights in git (gate test) |
| 4. Security | PASS | `hmac.compare_digest`; body cap 413 (declared and streamed); voice ids looked up, never pathed (traversal tests); custom bundles schema-checked; uid 10001; no exception text or paths in responses; sanitized request ids; unauthenticated `/health` shows only the verdict when a token is set |
| 5. Licensing | PASS | `semaje_tts/licenses.py`: 25 non-commercial Piper voices opt-in; [licensing.md](licensing.md) quotes the Lessac, lanfrica, WaxalNLP, and LibriTTS-R sources |
| 6. Robustness | PASS with residual | 504 `timeout`, slot held until the worker ends, queue 30 s + synth 240 s under the client's 300 s; unpronounceable text 400; load failures 503; graceful shutdown; readiness counts only license-allowed voices. Residual: a synthesis that never returns keeps its slot until restart |
| 7. Observability | PASS | `synthesize`, `synthesize.rejected`, `unhandled`, `http` log lines with `requestId`, voice, engine, timing |
| 8. Platform fit | PASS except 8.4 | compose env honoured; arm64 smoke-tested; `/health.platform.arch` and `engines` |
| 9. Evals | PASS | `verdict()` gate with exit codes 0/1/2 and JSON report; [evals.md](evals.md) |
| 10. Docs | PASS | README operator guide (images, sizing, every env var, adding voices, observability, troubleshooting); `tests/test_docs.py` fails if an env var the code reads is undocumented |

### Remaining, and why

* **2.3 LICENSE file**: a legal decision for Mark (recommendation:
  GPL-3.0-or-later, since the image links piper-tts in process).
* **2.7 GHCR visibility**: GitHub UI only (operator action).
* **8.4 compose pin**: the semaje repo pins `1.0.0`; bump
  `SEMAJE_TTS_VERSION` default after tagging `v1.1.0` (other repo, out of scope here).
* **Publish rebuilds after smoke**: the publish job rebuilds multi-arch with
  QEMU instead of promoting the smoked digests, so the published arm64 `-mms`
  image is never run in CI. Fix: per-arch native builds pushed by digest,
  smoke those, merge manifests.
* **Stuck synthesis thread**: needs a killable worker process; Piper calls are
  bounded by `TTS_MAX_CHARS` in practice.
* **Round-trip eval is not in CI**: it needs a running semaje-stt with models;
  run it before tagging and nightly against staging (docs/evals.md).
* **Platform client type** (`semaje/services/speech/tts-client.ts`,
  `SynthesizeInput`) has no `speaker?: number`, so typed platform code cannot
  pick a speaker of a multi-speaker voice (for example the WAXAL voices). The
  body is forwarded as is, so adding the field is a one-line change in the
  semaje repo (out of scope here).
* **Hardware sizing** in the README is a starting estimate, not measured on a
  VPS.
