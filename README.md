# semaje-tts

Open-source text-to-speech: Piper by default, MMS-TTS for 1,100 languages when
an operator opts into its non-commercial license, custom voices for everything
else. Contract: [contract.md](contract.md). Part of
[semaje](https://github.com/semajehq/semaje); runs standalone too.

```bash
docker run -p 127.0.0.1:8012:8012 -v semaje-voices:/voices ghcr.io/semajehq/semaje-tts:1.1.0
curl -X POST localhost:8012/synthesize -H 'content-type: application/json' \
  -d '{"text":"Good morning, the market opens at nine.","language":"en","format":"mp3"}' -o hello.mp3
```

Licensing first: voices whose license forbids commercial use (MMS-TTS, and 25
Piper voices including the only Piper Swahili voice) are refused with 403
`license_noncommercial` unless the operator sets `TTS_ALLOW_NONCOMMERCIAL=true`.
See [docs/licensing.md](docs/licensing.md).

Native:

```bash
make setup                 # Piper + two default English voices (SEMAJE_MMS=1 make setup for MMS-TTS)
make run                   # :8012
make test                  # gate tests
make eval                  # TTS → STT round trip (needs semaje-stt running)
```

The voice catalog and language resolution come from
[semaje-languages](https://github.com/semajehq/semaje-languages).

## Measured round trip (TTS → STT CER, 2026-10-12)

Gate rules and report format: [docs/evals.md](docs/evals.md). Swahili and the
MMS rows were measured with non-commercial voices enabled.

| language | voice | CER |
|---|---|---|
| Swahili | piper `sw_CD-lanfrica-medium` | 5.7% |
| English | piper `en_GB-cori-high` | 7.1% |
| Nepali | piper `ne_NP-chitwan-medium` | 9.1% |
| French | piper `fr_FR-mls-medium` | 17.0% (digit normalization) |
| Kikuyu | mms `kik` (non-commercial) | 4.5% |
| Yoruba | mms `yor` (non-commercial) | 7.1% |
| Amharic | mms `amh` (non-commercial) | 18.2% |

Warm Piper synthesis: ~0.1 s for 4 s of speech on an M4 CPU.

## Training new voices (optional, advanced)

Not needed to run the service. `training/` builds commercially usable (CC-BY-SA-4.0) multi-speaker Piper voices
from Google WAXAL for Kikuyu, Dholuo, Igbo, Hausa, Yoruba, Wolof, Luganda,
Swahili, Akan, Ewe, Fula, Acholi, and Nyankole. See
[training/README.md](training/README.md): one command on a GPU box per language.

## Coverage gap, stated plainly

No prebuilt open voice exists today for Igbo, Zulu, Xhosa, Wolof, or Luo
(neither Piper nor MMS-TTS ships them). For Igbo, Wolof, and Luo (Dholuo) plus
Kikuyu, `training/` builds one from WAXAL. Zulu and Xhosa are not in WAXAL yet:
any Piper-format voice dropped in `TTS_CUSTOM_VOICE_DIR` is picked up with no
code change.

## Operator guide

### Images

| image | contents | use |
|---|---|---|
| `ghcr.io/semajehq/semaje-tts:<version>` | Piper + custom voices | default; what semaje's compose runs |
| `ghcr.io/semajehq/semaje-tts:<version>-mms` | + MMS-TTS runtime (CPU torch) | only with `TTS_ALLOW_NONCOMMERCIAL=true` |

Both are multi-arch (`linux/amd64`, `linux/arm64`), run as uid 10001
(`semaje`), and keep voices in the `/voices` volume. No voice is baked into the
image: the first request for a language downloads its voice (60 to 140 MB)
from Hugging Face, or preinstall with `POST /voices/download {"voice": "<id>"}`.
CI starts both architectures and synthesizes real speech on every push
(`scripts/smoke.py`); the MMS image is smoke-tested on amd64 only.

### Hardware sizing

Starting points, not guarantees; check `docker stats` under your load.

| setup | CPU | RAM | disk (`/voices`) |
|---|---|---|---|
| Piper, a few languages | 2 vCPU | 1 GB | 0.5 GB |
| Piper, `TTS_MAX_LOADED_VOICES=8` | 4 vCPU | 2 GB | 1 GB |
| `-mms` image, MMS voices | 4 vCPU | 3 GB | 0.2 GB per MMS language, plus torch in the image |

Piper on CPU synthesizes faster than real time (about 0.1 s for 4 s of speech
on an Apple M4; expect several times that on a small x86 or ARM VPS). Each
loaded voice holds its ONNX model in RAM, so RAM scales with
`TTS_MAX_LOADED_VOICES`; CPU scales with `TTS_MAX_CONCURRENCY`. GPU is not
supported in the published images.

### Environment variables

| variable | default | meaning |
|---|---|---|
| `TTS_API_TOKEN` | empty (no auth) | bearer token required on every route except `/health*` |
| `TTS_ALLOW_NONCOMMERCIAL` | `false` | serve non-commercial voices (MMS-TTS and flagged Piper voices) |
| `TTS_AUTO_DOWNLOAD` | `true` | download a missing Piper/MMS voice on first use; `false` for air-gapped hosts |
| `TTS_VOICE_DIR` | `/voices` (image), `data/voices` (native) | where downloaded voices live |
| `TTS_CUSTOM_VOICE_DIR` | `$TTS_VOICE_DIR/custom` | operator voices (`<id>.onnx`, `.onnx.json`, `.semaje.json`) |
| `TTS_MAX_CHARS` | `5000` | longest text accepted (400 `invalid_text` above) |
| `TTS_CHUNK_CHARS` | `400` | sentence-aware chunk size fed to the engine |
| `TTS_MAX_BODY_BYTES` | `TTS_MAX_CHARS * 12 + 16384` | larger request bodies get 413 before parsing |
| `TTS_MAX_CONCURRENCY` | `2` | syntheses running at once |
| `TTS_QUEUE_TIMEOUT_SEC` | `30` | wait for a free slot before 503 `busy`; queue + synthesis must stay under the platform's 300 s (default 30 + 240) |
| `TTS_SYNTH_TIMEOUT_SEC` | `240` | per-request synthesis limit (504 `timeout`); keep it under the platform's 300 s |
| `TTS_MAX_LOADED_VOICES` | `4` | voices kept in RAM (LRU) |
| `TTS_SHUTDOWN_GRACE_SEC` | `8` | on SIGTERM, wait this long for in-flight requests (Docker kills at 10 s) |
| `TTS_USE_CUDA` | `false` | native installs with `onnxruntime-gpu` only |
| `TTS_LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING`, `ERROR` |
| `TTS_HOST` / `TTS_PORT` | `0.0.0.0` / `8012` | bind address |
| `FFMPEG_BIN` | `ffmpeg` | encoder for mp3/ogg/webm/flac (wav needs none) |
| `HF_HOME` | `/voices/hf` (image) | general Hugging Face cache; MMS weights themselves are cached in `$TTS_VOICE_DIR/mms` (preload there for offline hosts) |

semaje's compose sets `TTS_ALLOW_NONCOMMERCIAL`, `TTS_AUTO_DOWNLOAD`, and
`TTS_API_TOKEN`; set the same `TTS_API_TOKEN` on the platform (`api`) side.

### Adding voices

* **A catalog Piper voice:** `curl -X POST http://localhost:8012/voices/download -H "authorization: Bearer $TOKEN" -H 'content-type: application/json' -d '{"voice":"en_US-libritts_r-medium"}'`.
  `GET /voices?language=xx` lists candidates with their licenses.
* **Your own or a WAXAL-trained voice:** copy `<id>.onnx`, `<id>.onnx.json`, and
  `<id>.semaje.json` into `TTS_CUSTOM_VOICE_DIR` (`docker compose cp ./voice/. tts:/voices/custom/`).
  It is picked up on the next request and outranks Piper and MMS for its language.
  Schema: [contract.md](contract.md). A malformed bundle is skipped and logged as
  `custom_voice.skipped` with the reason.

### Observability

Logs are JSON lines on stderr (`docker logs` shows them). Every authenticated request logs `http` with `requestId`
(the platform's `x-request-id` when it sends one), `path`, `status`, `ms`.
Every synthesis logs `synthesize` with `voice`, `engine`, `language`, `chars`,
`audioSec`, `synthMs`, `commercialUse`; refusals log `synthesize.rejected` with
the error `code`; rejected tokens log `http.unauthorized` (path and requestId only). Prometheus metrics at `/metrics`
(`semaje_tts_requests_total{engine,outcome}`, `semaje_tts_synthesis_seconds`,
`semaje_tts_rejected_total`, characters and audio seconds).

### Troubleshooting

| symptom | cause and fix |
|---|---|
| 403 `license_noncommercial` for Swahili, Kikuyu, Korean... | only non-commercial voices exist for that language. Install a commercially licensed custom voice, or set `TTS_ALLOW_NONCOMMERCIAL=true` if your use is non-commercial |
| 404 `no_voice` (Igbo, Zulu, ...) | no open voice exists; train one (`training/`) or drop a Piper-format voice in `TTS_CUSTOM_VOICE_DIR` |
| 503 `voice_unavailable` "MMS-TTS runtime is not installed" | you enabled non-commercial voices on the default image; switch to the `-mms` tag |
| 503 `voice_unavailable` on first request | the voice download failed (no internet, Hugging Face blocked) or `TTS_AUTO_DOWNLOAD=false`; preinstall voices into `/voices/piper/` |
| `/health` is 503 with `problems` | nothing installed and auto-download is off or `/voices` is not writable; fix the volume (owner uid 10001) or install a voice |
| 503 `busy` | raise `TTS_MAX_CONCURRENCY` (more CPU); raising `TTS_QUEUE_TIMEOUT_SEC` must keep queue + synthesis under 300 s |
| 504 `timeout` | text too long for the hardware; lower `TTS_MAX_CHARS` or raise `TTS_SYNTH_TIMEOUT_SEC` (stay under 300) |
| 503 `encoder_unavailable` | ffmpeg missing in a native install; `apt install ffmpeg` or request `format=wav` |
| 401 from the platform | `TTS_API_TOKEN` differs between the `api` and `tts` services |

## License

semaje-tts is licensed under **GPL-3.0-or-later** (see `LICENSE`), because it runs piper-tts (GPL-3.0) in the same process. Each voice keeps its own dataset license; see `docs/licensing.md`.
