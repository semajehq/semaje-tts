"""Periodic eval: TTS intelligibility, measured by machine.

Synthesizes known sentences with the RUNNING TTS service, transcribes the audio
with the RUNNING STT service, and scores character error rate (CER). A voice
that STT cannot understand is a voice people will struggle with too.

Gate: each language's mean CER must be at or below its threshold in
roundtrip_thresholds.json. The verdict (`verdict()`, pure and gate-tested)
cannot pass vacuously: a language with no threshold fails, a run that scores
nothing fails, and an unreachable service is an infrastructure error.

Exit codes: 0 pass, 1 quality fail, 2 infrastructure error (service down).
Report: JSON at --report (default data/observability/tts-roundtrip-eval.json).

    make eval                                       # needs this service and semaje-stt running
    TTS_URL=... STT_URL=... python -m semaje_tts.evals.eval_roundtrip --langs sw,en,kik
"""
from __future__ import annotations

import argparse
import csv
import http.client
import json
import math
import os
import sys
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path

from semaje_tts.evals.metrics import cer

HERE = Path(__file__).resolve().parent
THRESHOLDS = HERE / "roundtrip_thresholds.json"
SCHEMA = "semaje.tts.roundtrip/1"
SENTENCES = {
    "en": "The weather is warm today and the market opens at nine in the morning.",
    "sw": "Hali ya hewa ni nzuri leo na soko linafunguliwa saa tatu asubuhi.",
    "fr": "Il fait beau aujourd'hui et le marché ouvre à neuf heures du matin.",
    "de": "Das Wetter ist heute schön und der Markt öffnet um neun Uhr morgens.",
    "es": "Hoy hace buen tiempo y el mercado abre a las nueve de la mañana.",
    "ne": "आज मौसम राम्रो छ र बजार बिहान नौ बजे खुल्छ।",
    "kik": "Mũthenya ũyũ nĩ mwega na thoko nĩ ĩkũhingũka rũciinĩ.",
    "yo": "Ojú ọjọ́ dára lónìí, ọjà sì ṣí ní aago mẹ́sàn-án àárọ̀.",
    "am": "ዛሬ የአየር ሁኔታው ጥሩ ነው ገበያውም ጠዋት ሶስት ሰዓት ይከፈታል።",
}


# Refusals that mean "no voice for this language here", reported as skips (fail only with --strict).
SKIPPABLE = {(403, "license_noncommercial"), (404, "no_voice")}


class InfraError(Exception):
    """A service is unreachable or broken; the run says nothing about quality."""


def load_thresholds(path: Path = THRESHOLDS) -> dict[str, float]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    return {k: float(v) for k, v in raw.items() if not k.startswith("_")}


def verdict(rows: list[dict], thresholds: dict[str, float], *, strict: bool = False,
            allow_unthresholded: bool = False) -> dict:
    """Pure gate decision over eval rows.

    rows: {"language", "cer"} for scored lines (plus "failedWith" when synthesis was
    refused with a non-skippable 4xx), {"language", "skipped": code} for lines the
    service refused for lack of a usable voice, {"language", "error"} for infra errors.
    Any failed line fails its language; skips and scores are tracked independently.
    """
    langs: dict[str, dict] = {}
    for row in rows:
        entry = langs.setdefault(row["language"], {"language": row["language"], "cers": [], "skipped": [],
                                                   "errors": [], "failed": []})
        if "error" in row:
            entry["errors"].append(row["error"])
        elif "skipped" in row:
            entry["skipped"].append(row["skipped"])
        else:
            entry["cers"].append(float(row["cer"]))
            if row.get("failedWith"):
                entry["failed"].append(row["failedWith"])
    per_language, reasons = [], []
    for lang, entry in sorted(langs.items()):
        threshold = thresholds.get(lang)
        out = {"language": lang, "lines": len(entry["cers"]), "threshold": threshold, "passed": True}
        if entry["skipped"]:
            out["skipped"] = sorted(set(entry["skipped"]))
        if entry["cers"]:
            out["meanCer"] = round(math.fsum(entry["cers"]) / len(entry["cers"]), 4)
        if entry["errors"]:
            out.update(passed=False, reason=f"infrastructure error: {entry['errors'][0]}")
        elif "no_reference_sentence" in entry["skipped"]:
            out.update(passed=False, reason="no reference sentence for this language (typo, or pass --sentences-file)")
        elif entry["failed"]:
            out.update(passed=False, reason=f"synthesis refused for {len(entry['failed'])} line(s): "
                                            f"{', '.join(sorted(set(entry['failed'])))}")
        elif strict and entry["skipped"]:
            out.update(passed=False, reason=f"skipped ({', '.join(out['skipped'])}) under --strict")
        elif entry["cers"]:
            mean = math.fsum(entry["cers"]) / len(entry["cers"])
            if threshold is None and not allow_unthresholded:
                out.update(passed=False, reason="no threshold in roundtrip_thresholds.json; measure a baseline first")
            elif threshold is not None and mean > threshold + 1e-9:  # float noise at the boundary is not a fail
                out.update(passed=False, reason=f"mean CER {mean:.3f} > threshold {threshold}")
        per_language.append(out)
        if not out["passed"]:
            reasons.append(f"{lang}: {out['reason']}")
    scored = [cer for e in langs.values() for cer in e["cers"]]
    if not scored:
        reasons.append("nothing was scored")
    infra = any(e["errors"] for e in langs.values())
    return {
        "passed": not reasons,
        "infraError": infra,
        "reasons": reasons,
        "languages": per_language,
        "summary": {
            "scoredLines": len(scored),
            "failedLanguages": sum(not p["passed"] for p in per_language),
            "skippedLanguages": sum("skipped" in p for p in per_language),
            "meanCer": round(sum(scored) / len(scored), 4) if scored else None,
        },
    }


def exit_code(result: dict) -> int:
    if result["passed"]:
        return 0
    return 2 if result["infraError"] else 1


def _auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"} if token else {}


def synthesize(url: str, body: dict, token: str) -> tuple[bytes, dict]:
    req = urllib.request.Request(f"{url}/synthesize", data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json", **_auth(token)})
    with urllib.request.urlopen(req, timeout=600) as res:
        return res.read(), {k.lower(): v for k, v in res.headers.items()}


def transcribe(url: str, audio: bytes, language: str, token: str) -> dict:
    boundary = uuid.uuid4().hex
    body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"language\"\r\n\r\n{language}\r\n"
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"audio\"; filename=\"tts.wav\"\r\n"
            f"Content-Type: audio/wav\r\n\r\n").encode() + audio + f"\r\n--{boundary}--\r\n".encode()
    req = urllib.request.Request(f"{url}/transcribe", data=body, method="POST",
                                 headers={"Content-Type": f"multipart/form-data; boundary={boundary}", **_auth(token)})
    try:
        with urllib.request.urlopen(req, timeout=600) as res:
            payload = json.loads(res.read())
    except (urllib.error.URLError, OSError, ValueError, http.client.HTTPException) as exc:
        raise InfraError(f"STT {url}: {exc}") from exc
    if not isinstance(payload, dict) or not isinstance(payload.get("text"), str):
        raise InfraError(f"STT {url}: response is not an object with a string 'text'")
    return payload


def run_line(tts: str, stt: str, lang: str, text: str, voice: str, speaker: int | None) -> dict:
    body = {"text": text, "language": lang, "format": "wav"}
    if voice:
        body["voice"] = voice
    if speaker is not None:
        body["speaker"] = speaker
    t0 = time.perf_counter()
    try:
        audio, headers = synthesize(tts, body, os.getenv("TTS_API_TOKEN", ""))
    except urllib.error.HTTPError as exc:
        if exc.code >= 500 or exc.code in (401, 429):  # outage, auth, or rate limit: says nothing about voices  # classify before touching the body: a truncated 5xx body must not crash the run
            raise InfraError(f"TTS {tts}: HTTP {exc.code}") from exc
        try:
            detail = json.loads(exc.read() or b"{}")
        except (ValueError, OSError, http.client.HTTPException):
            detail = {}
        if not isinstance(detail, dict):
            detail = {}
        code = detail.get("code") if isinstance(detail.get("code"), str) and detail.get("code") else f"http_{exc.code}"
        if (exc.code, code) in SKIPPABLE:  # the service has no usable voice here: not a quality result
            return {"language": lang, "skipped": code, "message": detail.get("error")}
        # Any other 4xx, e.g. 400 invalid_text: the voice produced no audio for the reference line.
        return {"language": lang, "cer": 1.0, "failedWith": code, "message": detail.get("error")}
    except (urllib.error.URLError, OSError, http.client.HTTPException) as exc:
        raise InfraError(f"TTS {tts}: {exc}") from exc
    synth_s = time.perf_counter() - t0
    try:
        audio_sec = float(headers.get("x-semaje-duration", "nan"))
    except ValueError:
        audio_sec = float("nan")
    if not math.isfinite(audio_sec):
        raise InfraError(f"TTS {tts}: missing or malformed x-semaje-duration {headers.get('x-semaje-duration')!r}")
    heard = transcribe(stt, audio, lang, os.getenv("STT_API_TOKEN", ""))
    # Full precision for the verdict; rounding is for display only (verdict() rounds meanCer).
    return {"language": lang, "text": text, "voice": headers.get("x-semaje-voice"),
            "ttsEngine": headers.get("x-semaje-engine"), "sttEngine": heard.get("engine"),
            "cer": cer(text, heard["text"]), "synthSec": round(synth_s, 3),
            "audioSec": audio_sec, "heard": heard["text"]}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--langs", default="en,sw,fr")
    ap.add_argument("--voice", default="", help="score one voice (e.g. custom:semaje-kik-waxal)")
    ap.add_argument("--sentences-file", default="", help="held-out lines (heldout.csv from training: id|text)")
    ap.add_argument("--speaker", type=int, default=None)
    ap.add_argument("--strict", action="store_true", help="a language the service refuses (no voice, license) fails")
    ap.add_argument("--allow-unthresholded", action="store_true", help="exploratory: report CER without a threshold")
    ap.add_argument("--report", default=os.getenv("EVAL_REPORT_PATH", "data/observability/tts-roundtrip-eval.json"))
    args = ap.parse_args(argv)
    tts = os.getenv("TTS_URL", "http://localhost:8012").rstrip("/")
    stt = os.getenv("STT_URL", "http://localhost:8011").rstrip("/")
    thresholds = load_thresholds()
    jobs = []
    for lang in [l.strip() for l in args.langs.split(",") if l.strip()]:
        if args.sentences_file:
            with open(args.sentences_file, encoding="utf-8") as fh:
                jobs += [(lang, row[-1]) for row in csv.reader(fh, delimiter="|", escapechar="\\") if row]
        elif SENTENCES.get(lang):
            jobs.append((lang, SENTENCES[lang]))
        else:
            jobs.append((lang, None))
    started = datetime.now(timezone.utc).isoformat(timespec="seconds")
    rows = []
    for lang, text in jobs:
        if text is None:
            row = {"language": lang, "skipped": "no_reference_sentence"}
        else:
            try:
                row = run_line(tts, stt, lang, text, args.voice, args.speaker)
            except InfraError as exc:
                row = {"language": lang, "error": str(exc)}
        rows.append(row)
        if "cer" in row:
            print(f"[LINE] {lang:4} voice={row.get('voice')} CER={row['cer']:.3f} "
                  f"{row.get('failedWith') or 'heard=' + repr(row.get('heard'))}", flush=True)
        else:
            print(f"[{'SKIP' if 'skipped' in row else 'ERROR'}] {lang:4} {row.get('skipped') or row.get('error')}",
                  flush=True)
    result = verdict(rows, thresholds, strict=args.strict, allow_unthresholded=args.allow_unthresholded)
    for lang in result["languages"]:
        state = "PASS" if lang["passed"] else "FAIL"
        print(f"[{state}] {lang['language']:4} meanCER={lang.get('meanCer')} limit={lang['threshold']} "
              f"{lang.get('reason', '')}")
    report = {"schema": SCHEMA, "startedAt": started, "ttsUrl": tts, "sttUrl": stt,
              "thresholdsFile": THRESHOLDS.name, **result, "results": rows}
    Path(args.report).parent.mkdir(parents=True, exist_ok=True)
    Path(args.report).write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print("EVAL PASS" if result["passed"] else f"EVAL FAIL: {'; '.join(result['reasons'])}")
    print(f"report: {args.report}")
    return exit_code(result)


if __name__ == "__main__":
    sys.exit(main())
