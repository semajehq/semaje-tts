#!/usr/bin/env bash
# Train WAXAL voices on a rented CUDA box over SSH, gate them with the TTS -> STT round trip,
# and pull back only voices that passed.
#
#   training/remote.sh <cmd> user@host [ssh-port]
#
#   start     copy this repo, build images, start semaje-stt (GPU), train $LANGS in the background
#   status    one progress line per language (step, epoch, checkpoints, errors)
#   eval      serve this run's exported voices with semaje-tts; strict round trip per voice -> eval-<lang>.json
#   fetch     copy back (to ./work/remote/<run id>/) voices whose eval passed, plus eval-*.json, report.json, progress.log
#   stop      stop the containers (delete the instance in the provider console to stop billing)
#
# Env: LANGS=swa,kik,luo (WAXAL codes)  EPOCHS=2000  REMOTE_DIR=semaje-train (letters, digits, . _ - only)
# Requires on the box: Docker with the NVIDIA runtime, git, rsync, curl. Nothing secret is sent.
set -euo pipefail

cmd=${1:?usage: training/remote.sh start|status|eval|fetch|stop user@host [port]}
host=${2:?usage: training/remote.sh <cmd> user@host [port]}
port=${3:-22}
LANGS=${LANGS:-swa,kik,luo}
EPOCHS=${EPOCHS:-2000}
REMOTE_DIR=${REMOTE_DIR:-semaje-train}
STT_REPO=${STT_REPO:-https://github.com/semajehq/semaje-stt.git}

# Everything below is passed to the remote shell as words: keep it word-safe instead of quoting twice.
# Must be a plain child dir of the remote home: never ".", "..", or anything rsync --delete could widen.
[[ $REMOTE_DIR =~ ^[A-Za-z0-9_][A-Za-z0-9._-]*$ && $REMOTE_DIR != *..* ]] || { echo "REMOTE_DIR must be a simple directory name" >&2; exit 2; }
[[ $STT_REPO =~ ^https://[A-Za-z0-9./_-]+$ ]] || { echo "STT_REPO must be an https git URL without spaces" >&2; exit 2; }
[[ $LANGS =~ ^[a-z]{2,3}(,[a-z]{2,3})*$ ]] || { echo "LANGS must be comma-separated WAXAL codes" >&2; exit 2; }
[[ $EPOCHS =~ ^[0-9]+$ ]] || { echo "EPOCHS must be a number" >&2; exit 2; }
[[ $port =~ ^[0-9]+$ ]] || { echo "port must be a number" >&2; exit 2; }

ssh_() { ssh -p "$port" -o StrictHostKeyChecking=accept-new -o ServerAliveInterval=30 "$host" "$@"; }

case "$cmd" in
start)
  here=$(cd "$(dirname "$0")/.." && pwd)
  # semaje-stt is cloned OUTSIDE the synced dir so --delete can never touch it.
  rsync -az --delete -e "ssh -p $port" --exclude .git --exclude /work --exclude __pycache__ --exclude .venv \
    "$here/" "$host:$REMOTE_DIR/"
  ssh_ bash -s -- "$REMOTE_DIR" "$LANGS" "$EPOCHS" "$STT_REPO" <<'REMOTE'
set -euo pipefail
dir=$1; langs=$2; epochs=$3; stt_repo=$4
cd "$dir"; mkdir -p work
run_id=$(date -u +%Y%m%dT%H%M%SZ); echo "$run_id" > work/run_id
echo "$(date -u +%FT%TZ) run:$run_id start langs=$langs epochs=$epochs" >> work/progress.log
docker build -q -f training/Dockerfile -t semaje-tts-train . >/dev/null
docker build -q -t semaje-tts:local . >/dev/null
[ -d ../semaje-stt-src/.git ] || git clone -q --depth 1 "$stt_repo" ../semaje-stt-src
docker build -q -f ../semaje-stt-src/Dockerfile.cuda -t semaje-stt:local ../semaje-stt-src >/dev/null
docker rm -f semaje-stt >/dev/null 2>&1 || true
docker run -d --name semaje-stt --gpus all --network host -v semaje-stt-models:/models semaje-stt:local >/dev/null
# ASR filtering is required (it removes clips whose speech disagrees with the script): wait for STT.
for _ in $(seq 1 180); do curl -fs http://127.0.0.1:8011/health/ready >/dev/null && break; sleep 10; done
curl -fs http://127.0.0.1:8011/health/ready >/dev/null || { echo "$(date -u +%FT%TZ) run:$run_id ABORT semaje-stt not ready" >> work/progress.log; exit 1; }
docker rm -f semaje-train >/dev/null 2>&1 || true
docker run -d --name semaje-train --gpus all --network host --shm-size 8g -v "$PWD/work:/app/work" \
  -e LANGS="$langs" -e EPOCHS="$epochs" -e RUN_ID="$run_id" semaje-tts-train bash -c '
    ts() { date -u +%FT%TZ; }
    failed=0
    for lang in ${LANGS//,/ }; do
      rm -f "work/exported-$lang"
      echo "$(ts) $lang data:start" >> work/progress.log
      if ! curl -fs http://127.0.0.1:8011/health/ready >/dev/null; then
        echo "$(ts) $lang data:FAILED stt-down" >> work/progress.log; failed=1; continue
      fi
      if ! make voice-data LANG=$lang STT_URL=http://127.0.0.1:8011 >> work/$lang.log 2>&1; then
        echo "$(ts) $lang data:FAILED" >> work/progress.log; failed=1; continue
      fi
      echo "$(ts) $lang train:start" >> work/progress.log
      if ! make voice-train LANG=$lang ACCEL=gpu EPOCHS=$EPOCHS >> work/$lang.log 2>&1; then
        echo "$(ts) $lang train:FAILED" >> work/progress.log; failed=1; continue
      fi
      if make voice-export LANG=$lang >> work/$lang.log 2>&1; then
        echo "$RUN_ID" > "work/exported-$lang"   # marks this bundle as produced by this run
        echo "$(ts) $lang export:done" >> work/progress.log
      else
        echo "$(ts) $lang export:FAILED" >> work/progress.log; failed=1
      fi
    done
    if [ $failed = 0 ]; then echo "$(ts) all:done" >> work/progress.log; else echo "$(ts) all:done-with-failures" >> work/progress.log; fi
    exit $failed'
echo "started run $run_id"
REMOTE
  ;;
status)
  ssh_ bash -s -- "$REMOTE_DIR" "$LANGS" <<'REMOTE'
dir=$1; langs=$2; cd "$dir" 2>/dev/null || { echo "not started"; exit 1; }
running=$(docker inspect -f '{{.State.Running}}' semaje-train 2>/dev/null || echo false)
echo "trainer running: $running   gpu: $(nvidia-smi --query-gpu=utilization.gpu,memory.used --format=csv,noheader 2>/dev/null | head -1)"
for lang in ${langs//,/ }; do
  last=$(grep " $lang " work/progress.log 2>/dev/null | tail -1)
  epoch=$(grep -o 'Epoch [0-9]*' "work/$lang.log" 2>/dev/null | tail -1)
  ckpts=$(find "work/run-$lang" -name '*.ckpt' 2>/dev/null | wc -l)
  errs=$(grep -ci 'error\|traceback' "work/$lang.log" 2>/dev/null || true)
  echo "$lang | ${last:-pending} | ${epoch:-no epoch yet} | checkpoints=$ckpts | error lines=${errs:-0}"
done
if tail -1 work/progress.log 2>/dev/null | grep -q 'all:done'; then tail -1 work/progress.log; fi
exit 0
REMOTE
  ;;
eval)
  ssh_ bash -s -- "$REMOTE_DIR" "$LANGS" <<'REMOTE'
set -euo pipefail
dir=$1; langs=$2; cd "$dir"
run_id=$(cat work/run_id)
iso() { case "$1" in swa) echo sw ;; *) echo "$1" ;; esac; }
# Fresh staging dir with ONLY bundles exported by this run (no stale voices under the same id).
rm -rf work/custom && mkdir -p work/custom
for l in ${langs//,/ }; do
  if [ "$(cat "work/exported-$l" 2>/dev/null)" = "$run_id" ]; then cp -r "work/voices/semaje-$l-waxal/." work/custom/
  else echo "$l: no export from run $run_id, not evaluated"; fi
done
chmod -R a+rX work/custom; chmod a+rwx work
docker rm -f semaje-tts >/dev/null 2>&1 || true
# Non-commercial voices stay OFF: a refusal means the trained voice was not picked up (strict fails it).
docker run -d --name semaje-tts --network host -v "$PWD/work/custom:/voices/custom:ro" \
  -e TTS_CUSTOM_VOICE_DIR=/voices/custom -e TTS_ALLOW_NONCOMMERCIAL=false semaje-tts:local >/dev/null
for _ in $(seq 1 60); do curl -fs http://127.0.0.1:8012/health/live >/dev/null && break; sleep 2; done
fail=0
for l in ${langs//,/ }; do
  [ "$(cat "work/exported-$l" 2>/dev/null)" = "$run_id" ] || { fail=1; continue; }
  rm -f "work/eval-$l.json" "work/passed-$l"
  # No --allow-unthresholded: a language without a threshold in roundtrip_thresholds.json fails.
  if docker run --rm --network host --user "$(id -u):$(id -g)" -v "$PWD/work:/out" \
      -e TTS_URL=http://127.0.0.1:8012 -e STT_URL=http://127.0.0.1:8011 \
      semaje-tts:local python -m semaje_tts.evals.eval_roundtrip --langs "$(iso "$l")" --voice "custom:semaje-$l-waxal" \
      --sentences-file "/out/$l/heldout.csv" --strict --report "/out/eval-$l.json"; then
    echo "$run_id" > "work/passed-$l"; echo "$l: PASS"
  else
    echo "$l: FAIL (see work/eval-$l.json)"; fail=1
  fi
done
exit $fail
REMOTE
  ;;
fetch)
  run_id=$(ssh_ "cat $REMOTE_DIR/work/run_id")
  [[ $run_id =~ ^[0-9]{8}T[0-9]{6}Z$ ]] || { echo "no valid run id on the box (got: '$run_id')" >&2; exit 1; }
  # One directory per run: nothing from an earlier run can be mistaken for this one.
  dest=work/remote/$run_id; rm -rf "$dest"; mkdir -p "$dest"
  echo "run $run_id -> $dest"
  rsync -az -e "ssh -p $port" "$host:$REMOTE_DIR/work/progress.log" "$dest/"
  for l in ${LANGS//,/ }; do
    rsync -az -e "ssh -p $port" "$host:$REMOTE_DIR/work/eval-$l.json" "$dest/" 2>/dev/null || echo "$l: no eval report"
    rsync -az -e "ssh -p $port" "$host:$REMOTE_DIR/work/$l/report.json" "$dest/report-$l.json" 2>/dev/null || echo "$l: no data report"
    if [ "$(ssh_ "cat $REMOTE_DIR/work/passed-$l 2>/dev/null" || true)" = "$run_id" ]; then
      mkdir -p "$dest/voices/semaje-$l-waxal"
      rsync -az -e "ssh -p $port" "$host:$REMOTE_DIR/work/voices/semaje-$l-waxal/" "$dest/voices/semaje-$l-waxal/"
      echo "$l: fetched passing voice ($(du -sh "$dest/voices/semaje-$l-waxal" | cut -f1))"
    else
      echo "$l: voice not fetched (did not pass this run's eval)"
    fi
  done
  ;;
stop)
  ssh_ 'docker rm -f semaje-train semaje-tts semaje-stt >/dev/null 2>&1; left=$(docker ps -q --filter name=semaje-); if [ -n "$left" ]; then echo "containers still running: $left" >&2; exit 1; fi; echo "stopped. Delete the instance in the provider console to stop billing."'
  ;;
*) echo "unknown command: $cmd" >&2; exit 2 ;;
esac
