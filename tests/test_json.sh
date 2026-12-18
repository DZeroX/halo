#!/usr/bin/env bash
# The machine-readable contract the GUI relies on: --json output, the
# non-interactive forms of interactive commands, exit codes, and locking.
#
#   bash tests/test_json.sh
#   HALO_BIN=/path/to/halo bash tests/test_json.sh   test another copy
#
# No network: Hub calls go to a stub resolver, downloads to a stub `hf`.
set -uo pipefail
# shellcheck source=tests/lib.sh
. "$(dirname "$0")/lib.sh"


# one_doc <json>: exactly one JSON document, with no terminal escapes in it
one_doc() { [ "$(jq -s length <<<"$1" 2>/dev/null)" = "1" ] && ! grep -q $'\033' <<<"$1"; }
# stream_ok <jsonl>: every line parses and the last event is done
stream_ok() { jq -e . >/dev/null 2>&1 <<<"$1" && [ "$(tail -n1 <<<"$1" | jq -r .ev)" = "done" ]; }

echo "Read commands print one JSON document"
stage "$SHARED" coder/q.gguf
resolve qwen3.6-35b q.gguf
for cmd in "models list" "models options" "models disk" "models clean --dry-run" \
           "config --show" "config --schema" "status" "state" "version" "tune" "bench history"; do
  # shellcheck disable=SC2086
  out=$(run $cmd --json)
  check "$cmd --json" one_doc "$out"
done

out=$(run models list --json)
expect "list has every slot" "$(jq '.slots | length' <<<"$out")" "3"
expect "list reports the download" "$(jq -r '.slots[0].status' <<<"$out")" "downloaded"
expect "list names the shared swap key" "$(jq -r '.slots[1].swap_key' <<<"$out")" "qwen3.6-35b"
out=$(run models options --json)
expect "options marks selections" "$(jq -r '.models[] | select(.id == "qwen3.6-35b") | .selected_by | join(",")' <<<"$out")" "coder,fast,reason"
out=$(run config --show --json)
expect "show reports the source" "$(jq -r '.settings[] | select(.key == "HALO_GTT_GIB") | .source' <<<"$out")" "env"
expect "show offers presets" "$(jq '[.settings[] | select(.key == "HALO_MTP") | .presets[]] | length' <<<"$out")" "2"
expect "per-slot quant pins are settings" "$(jq '[.settings[] | select(.key | startswith("HALO_QUANT_coder"))] | length' <<<"$out")" "1"

echo "Commands that change things stream events ending in done"
out=$(run models select --set coder=nemotron-3.5-lightning --json)
check "select --set streams" stream_ok "$out"
expect "select --set saves" "$(grep -c 'SLOT_coder="nemotron-3.5-lightning"' "$sb/cfg/halo/slots.conf")" "1"
run models select fast granite-4-small >/dev/null
expect "select <slot> <id> saves" "$(grep -c 'SLOT_fast="granite-4-small"' "$sb/cfg/halo/slots.conf")" "1"
cp "$sb/cfg/halo/slots.conf" "$sb/before"
run models select --set coder=no-such-model >/dev/null; rc=$?
expect "unknown model exits 2" "$rc" "2"
check "unknown model changes nothing" cmp -s "$sb/before" "$sb/cfg/halo/slots.conf"
run models select --set nope=qwen3.6-35b >/dev/null; rc=$?
expect "unknown slot fails" "$rc" "1"

echo "config --set validates before writing"
stage "$SHARED" coder/q.gguf
out=$(run config --set HALO_UBATCH=1024 --set HALO_CTX_SIZES="32768 65536" --json)
check "config --set streams" stream_ok "$out"
expect "value written" "$(grep -c '^HALO_UBATCH=1024$' "$sb/cfg/halo/config.env")" "1"
expect "list values are quoted" "$(grep -c '^HALO_CTX_SIZES="32768 65536"$' "$sb/cfg/halo/config.env")" "1"
check "router config regenerated" grep -q -- '--ubatch-size 1024' "$sb/cfg/halo/llama-swap.yaml"
cp "$sb/cfg/halo/config.env" "$sb/before"
for bad in HALO_UBATCH=big HALO_PORT=99999 HALO_MTP=2 HALO_CTX_FAST=100 "HALO_UBATCH=1;rm" HALO_NOPE=1 \
           HALO_GUARD_ON_BATTERY=explode; do
  run config --set "$bad" >/dev/null; rc=$?
  expect "rejects $bad" "$rc" "2"
done
check "rejected values change nothing" cmp -s "$sb/before" "$sb/cfg/halo/config.env"
run config --set HALO_QUANT_CEILING=Q9_K >/dev/null; rc=$?
expect "rejects an unknown quant" "$rc" "2"
run config --set HALO_QUANT_coder=Q6_K >/dev/null
expect "slot pins are settable" "$(grep -c '^HALO_QUANT_coder=Q6_K$' "$sb/cfg/halo/config.env")" "1"
run config --unset HALO_UBATCH >/dev/null
expect "unset removes the line" "$(grep -c '^HALO_UBATCH=' "$sb/cfg/halo/config.env")" "0"
check "unset takes effect" bash -c "! grep -q -- '--ubatch-size' '$sb/cfg/halo/llama-swap.yaml'"

echo "Destructive commands need --yes when nobody can answer"
stage "$SHARED" coder/q.gguf reason/stale.gguf
resolve qwen3.6-35b q.gguf
run models clean --json >/dev/null; rc=$?
expect "clean without --yes exits 3" "$rc" "3"
check "clean without --yes deletes nothing" test -f "$sb/data/halo/models/reason/stale.gguf"
out=$(run models clean --dry-run --json)
expect "dry run lists the leftover" "$(jq -r '.doomed[].path' <<<"$out")" "reason/stale.gguf"
out=$(run models clean --yes --json)
check "clean --yes streams" stream_ok "$out"
check "clean --yes deletes" test ! -e "$sb/data/halo/models/reason/stale.gguf"
run models rm coder >/dev/null; rc=$?
expect "rm without --yes exits 3" "$rc" "3"
check "rm without --yes deletes nothing" test -f "$sb/data/halo/models/coder/q.gguf"
out=$(run models rm coder --dry-run --json)
expect "rm --dry-run names the strand" "$(jq -r 'select(.ev == "plan") | .strands | join(",")' <<<"$out")" "fast,reason"
check "rm --dry-run deletes nothing" test -f "$sb/data/halo/models/coder/q.gguf"
run models rm coder --yes >/dev/null
check "rm --yes deletes" test ! -e "$sb/data/halo/models/coder"

echo "Locking"
stage "$SHARED" coder/q.gguf
# An interactive select waiting on its first answer holds the lock.
( sleep 2 | env -i PATH="$PATH" HOME="$sb/home" XDG_CONFIG_HOME="$sb/cfg" XDG_DATA_HOME="$sb/data" \
    HALO_GTT_GIB=112 bash "$halo" models select coder >/dev/null 2>&1 ) &
holder=$!
# Until it holds the lock, rather than a fixed wait.
for _ in $(seq 50); do [ "$(run state --json | jq -r '.lock.held')" = true ] && break; sleep 0.1; done
run models select --set coder=granite-4-small >/dev/null; rc=$?
expect "busy lock exits 75" "$rc" "75"
check "busy message names the holder" grep -q 'models select coder' "$sb/stderr"
out=$(run state --json)
expect "state reports the holder" "$(jq -r '.lock.held' <<<"$out")" "true"
expect "state names the command" "$(jq -r '.lock.command' <<<"$out")" "models select coder"
wait "$holder"
out=$(run state --json)
expect "lock released afterwards" "$(jq -r '.lock.held' <<<"$out")" "false"
run models select --set coder=granite-4-small >/dev/null; rc=$?
expect "free lock works again" "$rc" "0"

echo "Pull reports progress"
stage "$SHARED"
resolve qwen3.6-35b q-00001-of-00002.gguf q-00002-of-00002.gguf
jq '."qwen3.6-35b".bytes = 400000' "$sb/cfg/halo/resolved.json" >"$sb/r" && mv "$sb/r" "$sb/cfg/halo/resolved.json"
mkdir -p "$sb/bin"
# Stub hf: writes each file through .incomplete in chunks, like the real one.
cat >"$sb/bin/hf" <<'STUB'
#!/usr/bin/env bash
dir=""; files=()
while [ $# -gt 0 ]; do
  case "$1" in
    --local-dir) shift; dir="$1" ;;
    --include) shift; files+=("$1") ;;
  esac
  shift
done
mkdir -p "$dir/.cache/huggingface/download"
n=0
for f in "${files[@]}"; do
  inc="$dir/.cache/huggingface/download/$f.x.incomplete"
  # The first file takes longer than one 2 s progress poll; the rest are instant.
  n=$((n + 1))
  for _ in 1 2 3; do head -c 70000 /dev/zero >>"$inc"; [ "$n" = 1 ] && sleep 1; done
  mv "$inc" "$dir/$f"
done
echo "$dir"
STUB
chmod +x "$sb/bin/hf"
# A leftover partial is not progress, even of a file whose download has
# not started yet; a killed hf 2.0+ download's is removed before downloading.
orphan="$sb/data/halo/models/coder/.cache/huggingface/download/q-00002-of-00002.gguf.old.incomplete"
mkdir -p "${orphan%/*}"
head -c 1000000 /dev/zero >"$orphan"
touch -d '1 hour ago' "$orphan"
dead="$sb/data/halo/models/coder/.cache/huggingface/download/$(python3 -c 'import base64, hashlib; print(base64.urlsafe_b64encode(hashlib.sha1(b"q-00002-of-00002.gguf.metadata").digest()).decode())').etag.0a1b2c3d.incomplete"
head -c 1000 /dev/zero >"$dead"
touch -d '1 hour ago' "$dead"
out=$(TEST_PATH="$sb/bin:$PATH" run models pull coder --json)
check "pull streams" stream_ok "$out"
expect "progress leaves an orphaned partial out" \
  "$(jq -s '[.[] | select(.ev == "progress") | .done] | max <= 400000' <<<"$out")" "true"
check "a dead hf 2.0+ partial is removed before downloading" test ! -e "$dead"
expect "pull announces the download" "$(jq -r 'select(.ev == "download_start") | .bytes' <<<"$out")" "400000"
check "pull reports progress" jq -e 'select(.ev == "progress") | select(.done > 0)' <<<"$out"
expect "pull reports the end" "$(jq -r 'select(.ev == "download_end") | .rc' <<<"$out")" "0"
check "pull output is pure JSON Lines" jq -e . <<<"$out"


echo "An interrupted pull removes the partial its hf wrote"
stage "$SHARED"
resolve qwen3.6-35b q-00001-of-00002.gguf q-00002-of-00002.gguf
cp "$sb/bin/hf" "$sb/hf.saved"
key1=$(python3 -c 'import base64, hashlib; print(base64.urlsafe_b64encode(hashlib.sha1(b"q-00001-of-00002.gguf.metadata").digest()).decode())')
key2=$(python3 -c 'import base64, hashlib; print(base64.urlsafe_b64encode(hashlib.sha1(b"q-00002-of-00002.gguf.metadata").digest()).decode())')
cdir="$sb/data/halo/models/coder"
dl="$cdir/.cache/huggingface/download"
wrote="$dl/$key1.etag.0a1b2c3d.incomplete"   # hf 2.x's per-attempt name
resumed="$dl/$key2.etag.incomplete"         # a 1.x hf's, which it resumes
other="$dl/other-quant.gguf.z.0a1b2c3d.incomplete"
cat >"$sb/bin/hf" <<STUB
#!/usr/bin/env bash
# Dies on SIGTERM without cleaning up, like an hf whose workers ignore it.
head -c 1000 /dev/zero >"$wrote"
head -c 100 /dev/zero >>"$resumed"
head -c 100 /dev/zero >>"$other"
exec sleep 30
STUB
chmod +x "$sb/bin/hf"
mkdir -p "$dl"
head -c 500 /dev/zero >"$resumed"
head -c 500 /dev/zero >"$other"
TEST_PATH="$sb/bin:$PATH" run models pull coder --json >/dev/null &
pull=$!
for _ in $(seq 100); do [ -e "$wrote" ] && break; sleep 0.1; done
sleep 0.3
kill -TERM "$(pgrep -P "$pull" | head -n1)" 2>/dev/null
wait "$pull" 2>/dev/null
check "the stopped hf's partial is gone" test ! -e "$wrote"
check "  a resumable one it appended to is kept (an hf from PATH may be 1.x)" test -e "$resumed"
check "  another file's is not touched" test -e "$other"
pkill -f "$sb/bin/hf" 2>/dev/null
# hf that fails by itself (a crash, the OOM killer) is cleaned up after too.
rm -f "$wrote"
cat >"$sb/bin/hf" <<STUB
#!/usr/bin/env bash
head -c 1000 /dev/zero >"$wrote"
exit 1
STUB
TEST_PATH="$sb/bin:$PATH" run models pull coder --json >/dev/null
check "a failed hf's partial is gone" test ! -e "$wrote"
# One still held open by a process here (an hf that outlived halo): no second download.
python3 -c 'import sys, time; f = open(sys.argv[1], "ab"); time.sleep(30)' "$wrote" &
holder=$!
for _ in $(seq 50); do [ -e "$wrote" ] && break; sleep 0.1; done
TEST_PATH="$sb/bin:$PATH" run models pull coder --json >"$sb/out" 2>/dev/null; rc=$?
expect "a pull refuses while another process writes the same file" "$rc" "1"
check "  and names it" grep -q "still writing (pid $holder)" "$sb/out" "$sb/stderr"
kill "$holder" 2>/dev/null; wait "$holder" 2>/dev/null
rm -f "$wrote"
mv "$sb/hf.saved" "$sb/bin/hf"

echo "Fresh install"
rm -rf "$sb/cfg" "$sb/data"
mkdir -p "$sb/home"
out=$(run models disk --json); rc=$?
expect "disk --json works before setup" "$rc" "0"
check "and prints one document" one_doc "$out"

echo "HALO_METRICS reaches llama-server"
stage "$SHARED" coder/q.gguf
run config --set HALO_METRICS=1 >/dev/null
check "--metrics in the router config" grep -q -- '--metrics' "$sb/cfg/halo/llama-swap.yaml"
run config --unset HALO_METRICS >/dev/null
check "and gone when unset" bash -c "! grep -q -- '--metrics' '$sb/cfg/halo/llama-swap.yaml'"

echo "Pull on a fresh install, and failed pulls"
stage "$SHARED"
resolve qwen3.6-35b q.gguf
rm -rf "$sb/data/halo/models"
TEST_PATH="$sb/bin:$PATH" run models pull coder >/dev/null; rc=$?
expect "pull works before the models directory exists" "$rc" "0"
check "and the weights landed" test -f "$sb/data/halo/models/coder/q.gguf"
mkdir -p "$sb/failbin"
printf '#!/bin/sh\nexit 1\n' >"$sb/failbin/hf"
chmod +x "$sb/failbin/hf"
stage "$SHARED"
resolve qwen3.6-35b q.gguf
out=$(TEST_PATH="$sb/failbin:$PATH" run models pull coder --json); rc=$?
expect "a failed download fails the pull" "$rc" "1"
check "and says so" jqe 'select(.ev == "error") | .msg | test("did not complete")' "$out"

echo "Pull downloads each part of a video model from its own repo"
stage "$SHARED"
run slots add film --kind video >/dev/null
run models select film hyperflow-h3-flash >/dev/null
run models refresh film >/dev/null
mkdir -p "$sb/partbin"
cat >"$sb/partbin/hf" <<'STUB'
#!/usr/bin/env bash
# Records "repo file..." per call and writes each file instantly.
shift; repo="$1"; shift; dir=""; files=()
while [ $# -gt 0 ]; do
  case "$1" in --local-dir) shift; dir="$1" ;; --include) shift; files+=("$1") ;; esac
  shift
done
echo "$repo ${files[*]}" >>"$(dirname "$0")/calls"
for f in "${files[@]}"; do mkdir -p "$dir/$(dirname "$f")"; : >"$dir/$f"; done
STUB
chmod +x "$sb/partbin/hf"
TEST_PATH="$sb/partbin:$PATH" run models pull film >/dev/null; rc=$?
expect "parts pull succeeds" "$rc" "0"
# LC_ALL=C: the same order under any locale (uppercase first).
expect "one download per repo, both VAEs from the same one" "$(LC_ALL=C sort "$sb/partbin/calls" | tr '\n' ';')" \
  "Comfy-Org/MiniMax-H3 vae/minimax_h3_video_vae_fp16.safetensors vae/minimax_h3_audio_vae_fp32.safetensors;VideoRebirthAI/hyperflow-h3-flash fl2va_gguf/minimax_h3_fl2va_hyperflow_flash_14b-Q8_0.gguf;eraiko/Qwen3-VL-32B-Ultra-Heretic-Minimax-H3-GGUF qwen3-vl-32b-ultra-heretic-minimax-h3-q6_k.gguf;"
check "the audio VAE landed in the slot directory" test -f "$sb/data/halo/models/film/vae/minimax_h3_audio_vae_fp32.safetensors"
expect "and the slot is ready" "$(run models list --json | jq -r '.slots[] | select(.slot == "film") | .status')" "downloaded"
rm "$sb/data/halo/models/film/qwen3-vl-32b-ultra-heretic-minimax-h3-q6_k.gguf"
TEST_PATH="$sb/partbin:$PATH" run models pull film >/dev/null
check "a missing part is fetched on the next pull" test -f "$sb/data/halo/models/film/qwen3-vl-32b-ultra-heretic-minimax-h3-q6_k.gguf"

echo "Errors are events too"
out=$(run models rm nope --json); rc=$?
expect "usage error code" "$(jq -r 'select(.ev == "error") | .code' <<<"$out")" "1"
out=$(run frobnicate --json); rc=$?
expect "unknown command exits 2" "$rc" "2"

finish
