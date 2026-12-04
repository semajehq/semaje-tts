# Evals

Two lanes, as in every semaje service.

| lane | command | cost | runs |
|---|---|---|---|
| gate tests | `make test` | free, about 2 s, no models, no network | every commit (CI `test` job) |
| image smoke | `scripts/smoke.py` | one voice download | every push and PR, amd64 + arm64 (CI `smoke` job) |
| round-trip eval | `make eval` | real TTS + STT services, minutes | before a release and nightly |

## Round-trip intelligibility (`make eval`)

`semaje_tts/evals/eval_roundtrip.py` synthesizes a reference sentence per
language with the running TTS service, transcribes the audio with the running
semaje-stt service, and scores character error rate (CER, after lowercasing,
Unicode NFKC, and punctuation removal, matching semaje-stt's eval). A voice
that STT cannot understand is a voice people will struggle with too.

```bash
# both services up (docker compose up tts stt, or make run here + semaje-stt)
make eval                                   # en,sw,fr,ne
make eval LANGS=en,fr
TTS_URL=http://tts:8012 STT_URL=http://stt:8011 \
  python -m semaje_tts.evals.eval_roundtrip --langs kik --voice custom:semaje-kik-waxal \
  --sentences-file work/kik/heldout.csv     # held-out WAXAL lines for a trained voice
```

### Pass rule

* Each language's **mean CER must be at or below its threshold** in
  `semaje_tts/evals/roundtrip_thresholds.json` (en 0.12, sw 0.10, fr 0.25,
  ne 0.15, kik 0.35, yo 0.15, am 0.28; baseline 2026-10-12 in the
  `roundtrip-baseline-*.json` files next to it).
* A language with no threshold **fails** (measure a baseline and add one).
  `--allow-unthresholded` reports CER without gating, for exploration.
* A language the service refuses with 403 `license_noncommercial` or 404
  `no_voice` is reported as skipped; it fails only with `--strict`. Any other
  4xx (for example 400 `invalid_text` when the voice produced no audio) scores
  CER 1.0 and fails. With the default license settings Swahili is skipped;
  run with `TTS_ALLOW_NONCOMMERCIAL=true` on the TTS side, or install a WAXAL
  Swahili voice, to score it.
* A language with no reference sentence (and no `--sentences-file`) fails.
* A run that scores nothing **fails**.
* An unreachable or erroring service (connection refused, 5xx) is an
  infrastructure error, not a quality result.

The decision is `verdict()` in `eval_roundtrip.py`, gate-tested in
`tests/test_eval_gate.py`.

### Output

Exit code of `python -m semaje_tts.evals.eval_roundtrip`: **0** pass, **1**
quality fail, **2** infrastructure error. (`make eval` collapses 1 and 2 into
make's own failure status; schedulers that need the distinction call the module.)

Report (default `data/observability/tts-roundtrip-eval.json`, override with
`--report` or `EVAL_REPORT_PATH`):

```json
{
  "schema": "semaje.tts.roundtrip/1",
  "startedAt": "2026-12-04T10:00:00+00:00",
  "passed": true,
  "infraError": false,
  "reasons": [],
  "summary": {"scoredLines": 4, "failedLanguages": 0, "skippedLanguages": 0, "meanCer": 0.0812},
  "languages": [{"language": "en", "lines": 1, "threshold": 0.12, "meanCer": 0.0714, "passed": true}],
  "results": [{"language": "en", "voice": "en_GB-cori-high", "cer": 0.0714, "heard": "..."}]
}
```

A nightly job (cron, or the platform's scheduler) runs `make eval` against a
staging stack and alerts on a non-zero exit.

## Voice training (optional, advanced)

`make voice LANG=kik` and friends (see [training/README.md](../training/README.md))
build new voices from WAXAL on a GPU box. Operators do not need them to run
semaje-tts; they exist to cover languages that no open voice ships.
