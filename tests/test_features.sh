#!/usr/bin/env bash
# Features: speculative decoding, per-model flags, slot kinds
# (embedding, rerank, speech, image), the memory plan, API keys and exposure
# (including a router on a non-loopback address), export with destinations
# and --write, profiles and their import checks, MCP, update --check and
# --rollback (with stub builds; test_e2e_rollback.sh does real ones).
#
#   bash tests/test_features.sh
#
# No network and nothing outside a sandbox. When llama-swap is installed, the
# generated router configs are also checked with `llama-swap -validate`.
set -uo pipefail
# shellcheck source=tests/lib.sh
. "$(dirname "$0")/lib.sh"

SWAP_BIN="${SWAP_BIN:-$HOME/.local/share/halo/bin/llama-swap}"
CODER_ONLY=$'SLOT_coder="qwen3-coder-next"\nSLOT_fast="none-fast"\nSLOT_reason="none"'
validate() {
  [ -x "$SWAP_BIN" ] || return 0
  env HALO_KEY_test=sk-x HALO_KEY_second=sk-y HALO_KEY_local=sk-z "$SWAP_BIN" -validate --config "$sb/cfg/halo/llama-swap.yaml" >/dev/null 2>&1
}
golden() {
  local name="$1" out
  out=$(sed "s#$sb#SB#g" "$sb/cfg/halo/llama-swap.yaml")
  if [ "${UPDATE:-0}" = "1" ]; then printf '%s\n' "$out" >"$here/golden/$name.yaml"; echo "  UPDATED $name"; return; fi
  if diff -u "$here/golden/$name.yaml" <(printf '%s\n' "$out") >"$sb/diff"; then
    echo "  PASS  golden $name"; pass=$(( pass + 1 ))
  else
    echo "  FAIL  golden $name"; sed 's/^/        /' "$sb/diff"; fail=$(( fail + 1 ))
  fi
}

echo "Thinking budgets"
stage "$SHARED" coder/q.gguf
resolve qwen3.6-35b q.gguf
params() { sed -n "s/^        \"$1\": //p" "$sb/cfg/halo/llama-swap.yaml"; }
run _regen
expect "coder gets the catalog budget" "$(params coder | jq .reasoning_budget_tokens)" "1024"
expect "reason stays unlimited" "$(params reason | jq .reasoning_budget_tokens)" "null"
expect "fast never thinks, so no budget" "$(params fast | jq .reasoning_budget_tokens)" "null"
HALO_TEST_ENV="HALO_THINK_coder=-1" run _regen
expect "-1 lifts the catalog budget" "$(params coder | jq .reasoning_budget_tokens)" "null"
HALO_TEST_ENV="HALO_THINK_coder=256 HALO_THINK_reason=4096 HALO_THINK_fast=512" run _regen
expect "a setting replaces the budget" "$(params coder | jq .reasoning_budget_tokens)" "256"
expect "reason can be capped too" "$(params reason | jq .reasoning_budget_tokens)" "4096"
expect "a budget on a non-thinking profile is ignored" "$(params fast | jq .reasoning_budget_tokens)" "null"
HALO_TEST_ENV="HALO_THINK_coder=0" run _regen
expect "0 is kept (end thinking at once)" "$(params coder | jq .reasoning_budget_tokens)" "0"
run config --set HALO_THINK_coder=abc >/dev/null; rc=$?
check "a bad budget is refused" test "$rc" -ne 0
run config --set HALO_THINK_coder=-1 >/dev/null; rc=$?
check "-1 is accepted" test "$rc" -eq 0
expect "listed for chat slots only" "$(run config --schema --json | jq -r '[.settings[].key | select(startswith("HALO_THINK_"))] | join(" ")')" "HALO_THINK_coder HALO_THINK_fast HALO_THINK_reason"
run _regen
check "budgeted config validates" validate
run config --unset HALO_THINK_coder >/dev/null
HALO_TEST_ENV="HALO_SLOT_PARAMS=0" run _regen
expect "budgets survive HALO_SLOT_PARAMS=0" "$(params coder)" '{"reasoning_budget_tokens":1024}'
check "and sampling profiles do not" bash -c "! grep -q temperature '$sb/cfg/halo/llama-swap.yaml'"
run slots add mychat --kind chat >/dev/null
run models select --set mychat=qwen3.6-35b >/dev/null
HALO_TEST_ENV="HALO_THINK_mychat=300" run _regen
expect "an added chat slot on a shared model gets its budget" "$(params mychat)" '{"reasoning_budget_tokens":300}'
run config --set HALO_THINK_mychat=300 >/dev/null
run slots rm mychat --yes >/dev/null
check "slots rm clears the slot's budget" bash -c "! grep -q HALO_THINK_mychat '$sb/cfg/halo/config.env'"
echo 'HALO_THINK_gone=256' >>"$sb/cfg/halo/config.env"
run profile save leftover >/dev/null
run profile load leftover --yes >/dev/null; rc=$?
check "a leftover per-slot budget does not block profile load" test "$rc" -eq 0
run config --unset HALO_THINK_gone >/dev/null; rc=$?
check "a leftover per-slot budget can be unset" test "$rc" -eq 0
check "and is gone" bash -c "! grep -q HALO_THINK_gone '$sb/cfg/halo/config.env'"

echo "Thinking budget on a model one slot uses"
stage "$CODER_ONLY" coder/c.gguf
resolve qwen3-coder-next c.gguf
run _regen
check "goes on the server command line" has "--reasoning-budget 1024"
HALO_TEST_ENV="HALO_THINK_coder=-1" run _regen
check "-1 leaves it off" bash -c "! grep -q -- '--reasoning-budget' '$sb/cfg/halo/llama-swap.yaml'"

echo "Benchmarks run the served KV cache and batch"
stage "$SHARED" coder/q.gguf
resolve qwen3.6-35b q.gguf
mkdir -p "$sb/data/halo/bin"
cat >"$sb/data/halo/bin/llama-bench" <<'STUB'
#!/bin/sh
echo "$@" >>"$HOME/bench-args"
echo '{"n_prompt":512,"n_gen":0,"n_depth":0,"avg_ts":100,"stddev_ts":1,"type_k":"q8_0","n_ubatch":1024}'
STUB
chmod +x "$sb/data/halo/bin/llama-bench"
HALO_TEST_ENV="HALO_UBATCH=1024" run bench coder --json >/dev/null
check "bench uses the catalog KV type" grep -q -- "-ctk q8_0 -ctv q8_0" "$sb/home/bench-args"
check "bench uses the served ubatch" grep -q -- "-ub 1024" "$sb/home/bench-args"
expect "history records the KV type" "$(tail -n1 "$sb/data/halo/bench.jsonl" | jq -r .cache_type_k)" "q8_0"
: >"$sb/home/bench-args"
run models flags qwen3.6-35b --set cache_type_k=f16 --set cache_type_v=f16 --set ubatch=2048 >/dev/null
run bench coder --json >/dev/null
check "bench follows your override" grep -q -- "-ctk f16 -ctv f16 -ub 2048" "$sb/home/bench-args"

echo "Speculative decoding"
stage "$CODER_ONLY" coder/c.gguf coder/draft/Qwen3-0.6B-Q8_0.gguf
resolve qwen3-coder-next c.gguf
resolve qwen3-0.6b-draft Qwen3-0.6B-Q8_0.gguf
run _regen
check "default has no spec flags for a non-MTP model" bash -c "! grep -q -- '--spec-type' '$sb/cfg/halo/llama-swap.yaml'"
check "the draft file is not served as the model" bash -c "grep -q \"models/coder/c.gguf\" '$sb/cfg/halo/llama-swap.yaml'"
out=$(run models spec coder draft:qwen3-0.6b-draft --json)
check "spec streams" jqe 'select(.ev == "done" and .rc == 0)' "$out"
expect "spec saved" "$(grep -c '^SPEC_coder="draft:qwen3-0.6b-draft"$' "$sb/cfg/halo/slots.conf")" "1"
check "draft model on the command line" has "--spec-draft-model '$sb/data/halo/models/coder/draft/Qwen3-0.6B-Q8_0.gguf'"
check "draft offloaded" has "--spec-draft-ngl 99"
check "draft config validates" validate
golden spec-draft
run models spec coder ngram-mod >/dev/null
check "ngram mode" has "--spec-type ngram-mod"
golden spec-ngram
run models spec coder none >/dev/null
check "none removes spec flags" bash -c "! grep -q -- '--spec-type' '$sb/cfg/halo/llama-swap.yaml'"
run models spec coder bogus >/dev/null; rc=$?
expect "unknown mode exits 2" "$rc" "2"
run models spec coder draft:no-such-model >/dev/null; rc=$?
expect "unknown draft exits 2" "$rc" "2"
run models spec coder auto >/dev/null
expect "auto drops the line" "$(grep -c '^SPEC_coder' "$sb/cfg/halo/slots.conf")" "0"
stage "$SHARED" coder/q.gguf
run models spec fast none >/dev/null
check "a shared process takes the first explicit choice" bash -c "! grep -q -- '--spec-type' '$sb/cfg/halo/llama-swap.yaml'"
out=$(run models spec --json)
expect "spec lists every slot" "$(jq '.slots | length' <<<"$out")" "3"

echo "MTP heads shipped as separate files"
stage $'SLOT_coder="none-coder"\nSLOT_fast="none-fast"\nSLOT_reason="qwen3.8-flash-next-abliterated"' \
  reason/z-IQ2_XS/F-IQ2_XS-00001-of-00002.gguf reason/z-IQ2_XS/F-IQ2_XS-00002-of-00002.gguf reason/mtp-F-Q4_0.gguf
r="$sb/cfg/halo/resolved.json"
jq -n '{"qwen3.8-flash-next-abliterated": {quant: "IQ2_XS", bytes: 1, mtp_file: "mtp-F-Q4_0.gguf",
  files: ["z-IQ2_XS/F-IQ2_XS-00001-of-00002.gguf", "z-IQ2_XS/F-IQ2_XS-00002-of-00002.gguf", "mtp-F-Q4_0.gguf"]}}' >"$r"
run _regen
check "the model is the first shard, not the head" has "--model '$sb/data/halo/models/reason/z-IQ2_XS/F-IQ2_XS-00001-of-00002.gguf'"
check "the head is the draft model" has "--spec-draft-model '$sb/data/halo/models/reason/mtp-F-Q4_0.gguf'"
check "drafting with MTP" has "--spec-type draft-mtp"
check "head offloaded" has "--spec-draft-ngl 99"
check "the catalog draft length" has "--spec-draft-n-max 2"
check "head config validates" validate
rm "$sb/data/halo/models/reason/mtp-F-Q4_0.gguf"
run _regen
check "no head on disk: no MTP flags" bash -c "! grep -q -- '--spec-type' '$sb/cfg/halo/llama-swap.yaml'"
check "no head on disk: the model is still served" has "F-IQ2_XS-00001-of-00002.gguf"
: >"$sb/data/halo/models/reason/mtp-F-Q4_0.gguf"
HALO_TEST_ENV="HALO_MTP=0" run _regen
check "HALO_MTP=0 turns the head off too" bash -c "! grep -q -- '--spec-draft-model' '$sb/cfg/halo/llama-swap.yaml'"
run models spec reason none >/dev/null
check "spec none turns the head off" bash -c "! grep -q -- '--spec-draft-model' '$sb/cfg/halo/llama-swap.yaml'"

echo "DSpark drafters from the catalog"
INK=$'SLOT_coder="none-coder"\nSLOT_fast="none-fast"\nSLOT_reason="inkling2-mini-unbound"'
ink_resolved() {
  jq -n '{"inkling2-mini-unbound": {quant: "Q5_K_M", bytes: 1, files: ["Inkling-2-Mini-Unbound-v3-Q5_K_M.gguf"]},
    "inkling2-mini-dspark": {quant: "Q8_0", bytes: 1, files: ["dspark-Inkling-2-Mini-Q8_0.gguf"]}}' >"$sb/cfg/halo/resolved.json"
}
stage "$INK" reason/Inkling-2-Mini-Unbound-v3-Q5_K_M.gguf reason/draft/dspark-Inkling-2-Mini-Q8_0.gguf
ink_resolved
run _regen
check "the model is served, not the drafter" has "--model '$sb/data/halo/models/reason/Inkling-2-Mini-Unbound-v3-Q5_K_M.gguf'"
check "auto drafts with DSpark" has "--spec-type draft-dspark"
check "the drafter is the draft model" has "--spec-draft-model '$sb/data/halo/models/reason/draft/dspark-Inkling-2-Mini-Q8_0.gguf'"
check "drafter offloaded" has "--spec-draft-ngl 99"
check "the catalog draft length" has "--spec-draft-n-max 2"
check "dspark config validates" validate
golden spec-dspark
check "models spec shows the drafter" grep -q "draft-dspark" <<<"$(run models spec reason)"
expect "the reason profile sets reasoning_effort" "$(params reason | jq -c .chat_template_kwargs)" '{"reasoning_effort":0.9}'
expect "reason stays unlimited" "$(params reason | jq .reasoning_budget_tokens)" "null"
HALO_TEST_ENV="HALO_THINK_reason=2048" run _regen
expect "a budget applies to a reasoning_effort model" "$(params reason | jq .reasoning_budget_tokens)" "2048"
HALO_TEST_ENV="HALO_MTP=0" run _regen
check "HALO_MTP=0 turns auto drafting off" bash -c "! grep -q -- '--spec-type' '$sb/cfg/halo/llama-swap.yaml'"
run models spec reason none >/dev/null
check "spec none turns the drafter off" bash -c "! grep -q -- '--spec-type' '$sb/cfg/halo/llama-swap.yaml'"
run models spec reason auto >/dev/null
rm "$sb/data/halo/models/reason/draft/dspark-Inkling-2-Mini-Q8_0.gguf"
run _regen
check "no drafter on disk: no spec flags" bash -c "! grep -q -- '--spec-type' '$sb/cfg/halo/llama-swap.yaml'"
check "no drafter on disk: the model is still served" has "Inkling-2-Mini-Unbound-v3-Q5_K_M.gguf"
# pull fetches the drafter with the weights, from the drafter's own repo.
mkdir -p "$sb/hfbin"
cat >"$sb/hfbin/hf" <<'STUB'
#!/usr/bin/env bash
shift; repo="$1"; shift; dir=""; files=()
while [ $# -gt 0 ]; do
  case "$1" in --local-dir) shift; dir="$1" ;; --include) shift; files+=("$1") ;; esac
  shift
done
echo "$repo ${files[*]}" >>"$HOME/hf-calls"
for f in "${files[@]}"; do mkdir -p "$dir/$(dirname "$f")"; printf x >"$dir/$f"; done
STUB
chmod +x "$sb/hfbin/hf"
jq 'del(."inkling2-mini-dspark")' "$sb/cfg/halo/resolved.json" >"$sb/r.json" && mv "$sb/r.json" "$sb/cfg/halo/resolved.json"
HALO_TEST_ENV="PATH=$sb/hfbin:$PATH" run models pull reason >/dev/null; rc=$?
expect "pull succeeds" "$rc" "0"
check "the drafter came from its repo" grep -qx "AtomicChat/Inkling-2-Mini-Uncensored-GGUF dspark-Inkling-2-Mini-Q8_0.gguf" "$sb/home/hf-calls"
check "into the slot's draft folder" test -f "$sb/data/halo/models/reason/draft/dspark-Inkling-2-Mini-Q8_0.gguf"
expect "its fixed files were recorded" "$(jq -c '."inkling2-mini-dspark".files' "$sb/cfg/halo/resolved.json")" '["dspark-Inkling-2-Mini-Q8_0.gguf"]'
check "and it is served again" has "--spec-type draft-dspark"
printf x >"$sb/data/halo/models/reason/draft/old-draft.gguf"
out=$(run models clean --dry-run --json)
check "clean keeps the auto drafter" bash -c "! jq -r '.doomed[].path' <<<'$out' | grep -q dspark"
# OpenCode: a reasoning_effort model is a reasoning model.
out=$(run opencode-config)
expect "OpenCode sees reason as reasoning" "$(jq '.provider.halo.models.reason.reasoning' <<<"$out")" "true"
out=$(HALO_TEST_ENV="HALO_SLOT_PARAMS=0" run opencode-config)
expect "without profiles it thinks at its template's default: still reasoning to OpenCode" \
  "$(jq '.provider.halo.models.reason.reasoning' <<<"$out")" "true"
# A slot's speed follows what its process runs: served with DSpark under auto,
# served plain when drafting is off.
speed() { run --json models list | jq -r '.slots[] | select(.slot=="reason") | .speed_ts'; }
expect "auto shows the served DSpark speed" "$(speed)" "31.9"
run models spec reason none >/dev/null
expect "spec none shows the served plain speed" "$(speed)" "25.5"
run models spec reason auto >/dev/null
expect "HALO_MTP=0 shows the plain speed too" "$(HALO_TEST_ENV="HALO_MTP=0" speed)" "25.5"
# The memory plan counts the drafter once, and only one the router will load.
jq '."inkling2-mini-unbound".bytes = 0' "$sb/cfg/halo/resolved.json" >"$sb/r.json" && mv "$sb/r.json" "$sb/cfg/halo/resolved.json"
head -c 3000 /dev/zero >"$sb/data/halo/models/reason/Inkling-2-Mini-Unbound-v3-Q5_K_M.gguf"
head -c 500 /dev/zero >"$sb/data/halo/models/reason/draft/dspark-Inkling-2-Mini-Q8_0.gguf"
rm -f "$sb/data/halo/models/reason/draft/old-draft.gguf"
w1=$(run --json plan | jq '.keys[] | select(.model=="inkling2-mini-unbound") | .weights')
mv "$sb/data/halo/models/reason/draft/dspark-Inkling-2-Mini-Q8_0.gguf" "$sb/dspark.keep"
w0=$(run --json plan | jq '.keys[] | select(.model=="inkling2-mini-unbound") | .weights')
# 500 bytes of drafter (plus its directory entry), not twice that.
check "sized from its folder, the drafter in draft/ is counted once" test "$(( w1 - w0 ))" -ge 500 -a "$(( w1 - w0 ))" -lt 1000
mv "$sb/dspark.keep" "$sb/data/halo/models/reason/draft/dspark-Inkling-2-Mini-Q8_0.gguf"
printf x >"$sb/data/halo/models/reason/draft/stray.gguf"
rm "$sb/data/halo/models/reason/draft/dspark-Inkling-2-Mini-Q8_0.gguf"
run _regen
check "a stray .gguf in draft/ is not served as the drafter" bash -c "! grep -q -- '--spec-draft-model' '$sb/cfg/halo/llama-swap.yaml'"
expect "without its drafter on disk the slot shows the plain served speed" "$(speed)" "25.5"
check "doctor says the drafter is missing, and what is there instead" \
  grep -q "draft model inkling2-mini-dspark is not on disk (draft/ holds stray.gguf" <<<"$(run doctor)"
rm "$sb/data/halo/models/reason/draft/stray.gguf"; printf x >"$sb/data/halo/models/reason/draft/dspark-Inkling-2-Mini-Q8_0.gguf"
run models spec reason draft:inkling2-mini-dspark >/dev/null
expect "naming its own drafter shows the served drafting speed" "$(speed)" "31.9"
run models spec reason auto >/dev/null
rm "$sb/data/halo/models/reason/draft/dspark-Inkling-2-Mini-Q8_0.gguf"
jq '."inkling2-mini-unbound".bytes = 3000' "$sb/cfg/halo/resolved.json" >"$sb/r.json" && mv "$sb/r.json" "$sb/cfg/halo/resolved.json"
w=$(run --json plan | jq '.keys[] | select(.model=="inkling2-mini-unbound") | .weights')
expect "a drafter not on disk is not counted for a downloaded model" "$w" "3000"
# Slots sharing one process share its drafter: the first explicit choice
# among them decides for pull and clean, as it does for the router.
stage $'SLOT_coder="inkling2-mini-unbound"\nSLOT_fast="none-fast"\nSLOT_reason="inkling2-mini-unbound"' \
  coder/Inkling-2-Mini-Unbound-v3-Q5_K_M.gguf
jq -n '{"inkling2-mini-unbound": {quant: "Q5_K_M", bytes: 1, files: ["Inkling-2-Mini-Unbound-v3-Q5_K_M.gguf"]},
  "qwen3-0.6b-draft": {quant: "Q8_0", bytes: 1, files: ["Qwen3-0.6B-Q8_0.gguf"]}}' >"$sb/cfg/halo/resolved.json"
printf 'SPEC_coder="ngram-mod"\n' >>"$sb/cfg/halo/slots.conf"
: >"$sb/home/hf-calls"
HALO_TEST_ENV="PATH=$sb/hfbin:$PATH" run models pull reason >/dev/null
check "a shared process on ngram-mod fetches no drafter" bash -c "! grep -q dspark '$sb/home/hf-calls'"
sed -i 's/^SPEC_coder=.*/SPEC_coder="draft:qwen3-0.6b-draft"/' "$sb/cfg/halo/slots.conf"
HALO_TEST_ENV="PATH=$sb/hfbin:$PATH" run models pull reason >/dev/null
check "on draft:<id> it fetches that draft" grep -qx "unsloth/Qwen3-0.6B-GGUF Qwen3-0.6B-Q8_0.gguf" "$sb/home/hf-calls"
check "and not the auto drafter" bash -c "! grep -q dspark '$sb/home/hf-calls'"
check "the router serves the same draft" has "--spec-draft-model '$sb/data/halo/models/coder/draft/Qwen3-0.6B-Q8_0.gguf'"
# fast on Inkling: reasoning_effort 0 is thinking off, so no budget and not reasoning to OpenCode.
stage $'SLOT_coder="none-coder"\nSLOT_fast="inkling2-mini-unbound"\nSLOT_reason="none"' \
  fast/Inkling-2-Mini-Unbound-v3-Q5_K_M.gguf
ink_resolved
HALO_TEST_ENV="HALO_THINK_fast=512" run _regen
expect "reasoning_effort 0 takes no budget" "$(params fast | jq .reasoning_budget_tokens)" "null"
expect "and is not reasoning to OpenCode" "$(run opencode-config | jq '.provider.halo.models.fast.reasoning')" "false"

echo "Two chat models preload together"
# fast+coder on one model, reason on another: one process per swap group,
# both resident, so with HALO_PRELOAD=1 both load at boot when the memory plan
# says they fit. By default nothing loads at boot.
stage $'SLOT_coder="qwen3.6-35b-opus-abliterated"\nSLOT_fast="qwen3.6-35b-opus-abliterated"\nSLOT_reason="inkling2-mini-unbound"' \
  coder/q.gguf reason/Inkling-2-Mini-Unbound-v3-Q5_K_M.gguf
# Headers the plan can size the KV cache from (empty stubs: unknown, one preload).
stub_headers() { python3 "$here/fixtures/gguf_stub.py" "${@/#/$sb/data/halo/models/}"; }
stub_headers coder/q.gguf reason/Inkling-2-Mini-Unbound-v3-Q5_K_M.gguf
jq -n '{"qwen3.6-35b-opus-abliterated": {quant: "Q5_K", bytes: 1, files: ["q.gguf"]},
  "inkling2-mini-unbound": {quant: "Q5_K_M", bytes: 1, files: ["Inkling-2-Mini-Unbound-v3-Q5_K_M.gguf"]}}' >"$sb/cfg/halo/resolved.json"
preloads() { sed -n '/^    preload:/,$p' "$sb/cfg/halo/llama-swap.yaml" | sed -n 's/^      - "\(.*\)"$/\1/p' | paste -sd' '; }
HALO_TEST_ENV="HALO_PRELOAD=1" run _regen
expect "fast first, then heavy" "$(preloads)" "qwen3.6-35b-opus-abliterated inkling2-mini-unbound"
check "two-model config validates" validate
run _regen
expect "by default nothing preloads" "$(preloads)" ""
expect "by default the config has no startup hook" "$(grep -c '^hooks:' "$sb/cfg/halo/llama-swap.yaml")" "0"
check "the config without preload validates" validate
HALO_TEST_ENV="HALO_PRELOAD=0" run _regen
expect "HALO_PRELOAD=0: nothing preloads" "$(preloads)" ""
HALO_TEST_ENV="HALO_PRELOAD=1 HALO_GTT_GIB=1" run _regen
expect "not enough memory for both: the fast one only" "$(preloads)" "qwen3.6-35b-opus-abliterated"
stage $'SLOT_coder="qwen3.6-35b-opus-abliterated"\nSLOT_fast="none-fast"\nSLOT_reason="inkling2-mini-unbound"' \
  coder/q.gguf reason/Inkling-2-Mini-Unbound-v3-Q5_K_M.gguf
HALO_TEST_ENV="HALO_PRELOAD=1" run _regen
expect "two heavy processes: only the first loads (they swap)" "$(preloads)" "qwen3.6-35b-opus-abliterated"
# A selected model that is not downloaded is not in the config, so it does not
# count against the memory check: a huge one must not block the preload.
run slots add bigchat --kind chat >/dev/null
stage $'SLOT_coder="qwen3.6-35b-opus-abliterated"\nSLOT_fast="qwen3.6-35b-opus-abliterated"\nSLOT_reason="inkling2-mini-unbound"\nSLOT_bigchat="qwen3.8-flash-next"' \
  coder/q.gguf reason/Inkling-2-Mini-Unbound-v3-Q5_K_M.gguf
stub_headers coder/q.gguf reason/Inkling-2-Mini-Unbound-v3-Q5_K_M.gguf
jq -n '{"qwen3.6-35b-opus-abliterated": {quant: "Q5_K", bytes: 1, files: ["q.gguf"]},
  "inkling2-mini-unbound": {quant: "Q5_K_M", bytes: 1, files: ["Inkling-2-Mini-Unbound-v3-Q5_K_M.gguf"]},
  "qwen3.8-flash-next": {quant: "UD-IQ1_M", bytes: 200000000000, files: ["big.gguf"]}}' >"$sb/cfg/halo/resolved.json"
HALO_TEST_ENV="HALO_PRELOAD=1" run _regen
expect "an undownloaded heavy model does not block the preload" "$(preloads)" "qwen3.6-35b-opus-abliterated inkling2-mini-unbound"
run slots rm bigchat --yes >/dev/null
# A model only one slot uses, without profiles, runs under the slot's name;
# it is preloaded like any other chat process.
stage $'SLOT_coder="none-coder"\nSLOT_fast="nemotron-3.5-lightning"\nSLOT_reason="inkling2-mini-unbound"' \
  fast/n.gguf reason/Inkling-2-Mini-Unbound-v3-Q5_K_M.gguf
stub_headers fast/n.gguf reason/Inkling-2-Mini-Unbound-v3-Q5_K_M.gguf
jq -n '{"nemotron-3.5-lightning": {quant: "Q4_K_M", bytes: 1, files: ["n.gguf"]},
  "inkling2-mini-unbound": {quant: "Q5_K_M", bytes: 1, files: ["Inkling-2-Mini-Unbound-v3-Q5_K_M.gguf"]}}' >"$sb/cfg/halo/resolved.json"
HALO_TEST_ENV="HALO_PRELOAD=1" run _regen
expect "a slot-keyed fast process is preloaded too" "$(preloads)" "fast inkling2-mini-unbound"

echo "Memory plan: sliding windows, looped layers, drafter contexts"
# Headers shaped like Inkling 2 Mini and its DSpark head; the expected KV is
# what llama-server allocates for them (4352 + 170 MiB, and 1024 MiB).
stage "$INK" reason/Inkling-2-Mini-Unbound-v3-Q5_K_M.gguf reason/draft/dspark-Inkling-2-Mini-Q8_0.gguf
ink_resolved
python3 - "$sb/data/halo/models/reason" <<'PY'
import struct, sys
def gguf(path, arch, kv):
    def s(x):
        b = x.encode(); return struct.pack("<Q", len(b)) + b
    out = b"GGUF" + struct.pack("<IQQ", 3, 0, len(kv) + 1) + s("general.architecture") + struct.pack("<I", 8) + s(arch)
    for k, t, v in kv:
        out += s(arch + "." + k) + struct.pack("<I", t) + v
    open(path, "wb").write(out)
u32 = lambda n: (4, struct.pack("<I", n))
d = sys.argv[1]
gguf(d + "/Inkling-2-Mini-Unbound-v3-Q5_K_M.gguf", "inkling2_loop", [
    ("block_count",) + u32(24), ("attention.head_count",) + u32(24), ("attention.head_count_kv",) + u32(8),
    ("attention.key_length",) + u32(128), ("attention.value_length",) + u32(128),
    ("attention.sliding_window",) + u32(1024),
    ("attention.sliding_window_pattern", 9, struct.pack("<IQ", 7, 24) + bytes(int(i % 6 != 5) for i in range(24))),
    ("loop.start",) + u32(6), ("loop.end",) + u32(18), ("loop.count",) + u32(3)])
gguf(d + "/draft/dspark-Inkling-2-Mini-Q8_0.gguf", "dspark", [
    ("block_count",) + u32(1), ("attention.head_count",) + u32(8), ("attention.head_count_kv",) + u32(8),
    ("attention.key_length",) + u32(128), ("attention.value_length",) + u32(128)])
PY
out=$(HALO_TEST_ENV="HALO_UBATCH=1024" run --json plan --ctx 262144)
row() { jq ".keys[] | select(.model==\"inkling2-mini-unbound\") | .$1" <<<"$out"; }
expect "KV: 8 full layers at 256K, 40 sliding at window+batch, plus the drafter's" "$(row kv)" "$(( 4741660672 + 1073741824 ))"
expect "compute grows with the batch, and the drafter has its own" "$(row compute)" "$(( 6 * 1073741824 ))"
out=$(run --json plan --ctx 262144)
expect "at llama.cpp's default batch the sliding cells shrink (1024+512 -> 1536)" "$(row kv)" \
  "$(( 2176 * (8 * 262144 + 40 * 1536) + 1073741824 ))"

echo "Clean keeps draft models"
stage "$CODER_ONLY" coder/c.gguf coder/draft/Qwen3-0.6B-Q8_0.gguf coder/old.gguf
for f in coder/c.gguf coder/draft/Qwen3-0.6B-Q8_0.gguf coder/old.gguf; do printf x >"$sb/data/halo/models/$f"; done
resolve qwen3-coder-next c.gguf
resolve qwen3-0.6b-draft Qwen3-0.6B-Q8_0.gguf
printf 'SPEC_coder="draft:qwen3-0.6b-draft"\n' >>"$sb/cfg/halo/slots.conf"
out=$(run models clean --dry-run --json)
expect "only the stale file is doomed" "$(jq -r '[.doomed[].path] | join(",")' <<<"$out")" "coder/old.gguf"

echo "Per-model server flags"
stage "$SHARED" coder/q.gguf
run models flags qwen3.6-35b --set ctx=32768 --set cache_type_k=q8_0 --set cache_type_v=q8_0 \
  --set parallel=2 --set "extra=--top-k 20 --no-warmup" >/dev/null
check "ctx override" has "--ctx-size 32768"
check "cache type override" has "--cache-type-k q8_0"
check "parallel override" has "--parallel 2"
check "extra flags" has "--top-k 20 --no-warmup"
check "overrides config validates" validate
golden overrides
out=$(run models flags qwen3.6-35b --json)
expect "flags shows the overrides" "$(jq -r '.overrides.ctx' <<<"$out")" "32768"
for bad in "ctx=100" "cache_type_k=q3" "parallel=0" "nope=1" "extra=--x; rm -rf /" "extra=\$(id)" "extra=-x"; do
  run models flags qwen3.6-35b --set "$bad" >/dev/null; rc=$?
  expect "rejects $bad" "$rc" "2"
done
cp "$sb/cfg/halo/models.user.json" "$sb/before"
run models flags qwen3.6-35b --unset ctx --unset cache_type_k --unset cache_type_v --unset parallel --unset extra >/dev/null
check "unset all removes the entry" bash -c "! jq -e '.overrides[\"qwen3.6-35b\"]' '$sb/cfg/halo/models.user.json' >/dev/null"
check "defaults are back" has "--ctx-size 131072"
# A hand-edited override that breaks the rules is ignored, not passed on.
jq '.overrides["qwen3.6-35b"] = {extra: "--a; touch /tmp/pwned", ctx: "x"}' "$sb/cfg/halo/models.user.json" >"$sb/u" && mv "$sb/u" "$sb/cfg/halo/models.user.json"
run _regen
check "invalid hand edits never reach the command" bash -c "! grep -q 'pwned' '$sb/cfg/halo/llama-swap.yaml'"

echo "HALO_METRICS"
stage "$SHARED" coder/q.gguf
run config --set HALO_METRICS=1 >/dev/null
golden metrics-on

echo "Slot kinds"
stage "$SHARED" coder/q.gguf embed/nomic-embed-text-v1.5.Q8_0.gguf rr/bge.gguf ears/ggml-base.en.bin
run slots add embed --kind embedding >/dev/null
run slots add rr --kind rerank --purpose "rerank search results" >/dev/null
run slots add ears --kind stt >/dev/null
out=$(run slots --json)
expect "three new slots" "$(jq '[.slots[] | select(.user)] | length' <<<"$out")" "3"
expect "kind recorded" "$(jq -r '.slots[] | select(.name == "rr") | .kind' <<<"$out")" "rerank"
run slots add coder >/dev/null; rc=$?
expect "existing name refused" "$rc" "2"
run slots add Bad-Name >/dev/null; rc=$?
expect "bad name refused" "$rc" "2"
resolve nomic-embed-1.5 nomic-embed-text-v1.5.Q8_0.gguf
resolve bge-reranker-v2-m3 bge.gguf
run models select --set embed=nomic-embed-1.5 --set rr=bge-reranker-v2-m3 --set ears=whisper-base-en >/dev/null
out=$(run models refresh ears --json)
check "catalog-listed files resolve without the Hub" jqe 'select(.ev == "ok") | select(.msg | test("fixed files"))' "$out"
run _regen
check "embedding flag" has "--embeddings"
check "rerank flag" has "--rerank"
check "whisper server for stt" has "whisper-server"
check "stt path is the .bin" has "models/ears/ggml-base.en.bin"
check "matrix router" has "use: matrix"
check "kinds config validates" validate
golden aux-kinds
# With HALO_PRELOAD=1 the shared chat model still preloads beside aux slots.
HALO_TEST_ENV="HALO_PRELOAD=1" run _regen
expect "aux-kinds: HALO_PRELOAD=1 preloads the chat model" "$(sed -n '/^    preload:/,$p' "$sb/cfg/halo/llama-swap.yaml" | sed -n 's/^      - "\(.*\)"$/\1/p' | paste -sd' ')" "qwen3.6-35b"
run _regen
out=$(run models list --json)
expect "list reports kinds" "$(jq -r '.slots[] | select(.slot == "embed") | .kind' <<<"$out")" "embedding"
run slots rm coder --yes >/dev/null; rc=$?
expect "built-in slot cannot be removed" "$rc" "1"
run slots rm rr --yes >/dev/null
check "removed slot leaves slots.conf" bash -c "! grep -q SLOT_rr '$sb/cfg/halo/slots.conf'"
check "and the router config" bash -c "! grep -q -- '--rerank' '$sb/cfg/halo/llama-swap.yaml'"

echo "Image slots"
stage "$SHARED" coder/q.gguf paint/sd_turbo-f16-q8_0.gguf
run slots add paint --kind image >/dev/null
expect "image slots go in aux" "$(run slots --json | jq -r '.slots[] | select(.name == "paint") | .group')" "aux"
run models select paint sd-turbo >/dev/null
out=$(run models refresh paint --json)
check "image model resolves from the catalog" jqe 'select(.ev == "ok") | .msg | test("fixed files")' "$out"
run _regen
check "sd-server serves it" has "/bin/sd-server"
check "turbo defaults from the catalog" has "--steps 4 --cfg-scale 1.0"
check "image config validates" validate
golden image-kind
# With HALO_PRELOAD=1 the shared chat model still preloads beside image slots.
HALO_TEST_ENV="HALO_PRELOAD=1" run _regen
expect "image-kind: HALO_PRELOAD=1 preloads the chat model" "$(sed -n '/^    preload:/,$p' "$sb/cfg/halo/llama-swap.yaml" | sed -n 's/^      - "\(.*\)"$/\1/p' | paste -sd' ')" "qwen3.6-35b"
run _regen
out=$(run models list --json)
expect "a missing sd-server is reported" "$(jq -r '.slots[] | select(.slot == "paint") | .server_missing' <<<"$out")" "sd-server"
out=$(run models list)
check "models list says what it needs" grep -q "needs sd-server" <<<"$out"
check "and how to build it" grep -q "halo setup --sd-only" <<<"$out"
out=$(run doctor --json)
check "doctor flags it" jqe 'select(.ev == "bad") | .msg | test("sd-server is not built")' "$out"
mkdir -p "$sb/data/halo/bin" && printf '#!/bin/sh\n' >"$sb/data/halo/bin/sd-server" && chmod +x "$sb/data/halo/bin/sd-server"
expect "built: nothing missing" "$(run models list --json | jq -r '.slots[] | select(.slot == "paint") | .server_missing')" "null"
rm -f "$sb/data/halo/bin/sd-server"
out=$(run export opencode --json | jq -r .content)
expect "opencode skips image slots" "$(jq -r '.provider.halo.models | keys | join(",")' <<<"$out")" "coder,fast,reason"
out=$(run export continue --json | jq -r .content)
check "continue skips image slots" bash -c "! grep -q 'model: paint' <<<'$out'"
jq '(.models[] | select(.id == "sd-turbo") | .args) = "--steps 4; rm -rf /"' "$sb/cfg/halo/models.json" >"$sb/m" && mv "$sb/m" "$sb/cfg/halo/models.json"
run _regen
check "unsafe catalog args never reach the command" bash -c "! grep -q 'rm -rf' '$sb/cfg/halo/llama-swap.yaml'"

echo "Modes: text, image and video one at a time"
stage "$SHARED" coder/q.gguf paint/sd_turbo-f16-q8_0.gguf embed/nomic.gguf side/q.gguf
run slots add paint --kind image >/dev/null
run slots add embed --kind embedding >/dev/null
run slots add side --kind chat --group aux >/dev/null
run models select paint sd-turbo >/dev/null
run models select embed nomic-embed-1.5 >/dev/null
run models select side granite-4-small >/dev/null
run models refresh paint >/dev/null
jq '. + {"nomic-embed-1.5": {quant: "Q8_0", bytes: 1, files: ["nomic.gguf"]},
        "granite-4-small": {quant: "Q8_0", bytes: 1, files: ["q.gguf"]}}' "$sb/cfg/halo/resolved.json" >"$sb/r" \
  && mv "$sb/r" "$sb/cfg/halo/resolved.json"
run _regen
sets=$(sed -n '/^        sets:/,/^$/p' "$sb/cfg/halo/llama-swap.yaml")
var() { sed -n "s/^          \(m[0-9]*\): \"$1\"\$/\1/p" "$sb/cfg/halo/llama-swap.yaml"; }
img=$(grep '^          image:' <<<"$sets")
txt=$(grep '^          text:' <<<"$sets")
check "image mode keeps the embedding model" grep -qw "$(var embed)" <<<"$img"
check "image mode has no chat model" bash -c "! grep -qw '$(var qwen3.6-35b)' <<<'$img'"
check "not even a chat model in the aux group" bash -c "[ -n '$(var side)' ] && ! grep -qw '$(var side)' <<<'$img'"
check "text mode has both chat models and the embedding model" bash -c \
  "grep -qw '$(var qwen3.6-35b)' <<<'$txt' && grep -qw '$(var side)' <<<'$txt' && grep -qw '$(var embed)' <<<'$txt'"
check "the guard's heavy list names the image model, not the helpers" bash -c \
  "grep -q '# heavy: .*\"paint\"' '$sb/cfg/halo/llama-swap.yaml' && ! grep -q '# heavy: .*\"embed\"' '$sb/cfg/halo/llama-swap.yaml'"
check "modes config validates" validate
out=$(run plan --json)
expect "plan has a text and an image mode" "$(jq -r '.modes | keys | join(",")' <<<"$out")" "image,text"
expect "the worst case is the larger mode" "$(jq -r '(.worst_case == ([.modes[]] | max))' <<<"$out")" "true"
out=$(run plan)
expect "an image row has no context or KV cache" "$(awk '$1 == "paint" {print $3, $5}' <<<"$out")" "- -"
check "a chat row keeps its context" bash -c "awk '\$2 == \"fast\" || \$2 == \"heavy\" {print \$3}' <<<'$out' | grep -q 'K$'"
# Every row's GROUP starts under the header's, even past a 22-character name
# (a model shared by two slots is listed under its id).
was=$(run models list --json | jq -r '.slots[] | select(.slot == "fast" or .slot == "coder") | "--set \(.slot)=\(.selected)"')
run models select --set fast=qwen3.6-35b-opus-abliterated --set coder=qwen3.6-35b-opus-abliterated >/dev/null
out=$(run plan)
# shellcheck disable=SC2086  # $was is a list of --set arguments
run models select $was >/dev/null
expect "model names longer than the column stay aligned" "$(python3 -c '
import sys
rows = sys.stdin.read().split("\n\n")[0].splitlines()
col = rows[0].index("GROUP")
names = [r.split()[0] for r in rows[1:]]
print(max(map(len, names)) > 22, all(r[col - 1] == " " and r[col] != " " for r in rows[1:]))' <<<"$out")" "True True"

echo "Image models in parts (diffusion model, text encoder, VAE)"
stage "$SHARED" coder/q.gguf paint/minimax_h3_image_pruned-Q8_0.gguf paint/qwen3-vl-32b-ultra-heretic-minimax-h3-q6_k.gguf \
  paint/vae/minimax_h3_image_vae_fp16.safetensors paint/old-leftover.gguf
run slots add paint --kind image >/dev/null
run models select paint minimax-h3-image >/dev/null
out=$(run models refresh paint --json)
check "parts model resolves from the catalog" jqe 'select(.ev == "ok") | .msg | test("fixed files")' "$out"
expect "resolved.json records the parts" \
  "$(jq -r '."minimax-h3-image".parts | map(.role + "=" + .file) | join(",")' "$sb/cfg/halo/resolved.json")" \
  "llm=qwen3-vl-32b-ultra-heretic-minimax-h3-q6_k.gguf,vae=vae/minimax_h3_image_vae_fp16.safetensors"
run _regen
check "the diffusion model goes to --diffusion-model" has "--diffusion-model '$sb/data/halo/models/paint/minimax_h3_image_pruned-Q8_0.gguf'"
check "the text encoder goes to --llm" has "--llm '$sb/data/halo/models/paint/qwen3-vl-32b-ultra-heretic-minimax-h3-q6_k.gguf'"
check "the VAE goes to --vae" has "--vae '$sb/data/halo/models/paint/vae/minimax_h3_image_vae_fp16.safetensors'"
check "no --model for a parts model" bash -c "! grep -q -- \"--model '$sb/data/halo/models/paint\" '$sb/cfg/halo/llama-swap.yaml'"
check "schedule from the catalog" has "--steps 6 --cfg-scale 1.0 --sampling-method euler --sigmas minimax-h3-image"
check "parts config validates" validate
out=$(run models clean --dry-run --json)
expect "clean keeps the text encoder and drops only the leftover" \
  "$(jq -r '[.doomed[].path] | join(",")' <<<"$out")" "paint/old-leftover.gguf"
rm "$sb/data/halo/models/paint/vae/minimax_h3_image_vae_fp16.safetensors"
run _regen
check "a missing part keeps the slot out of the router" bash -c "! grep -q 'diffusion-model' '$sb/cfg/halo/llama-swap.yaml'"
out=$(run models list --json)
expect "and the slot is not ready" "$(jq -r '.slots[] | select(.slot == "paint") | .status' <<<"$out")" "not pulled"

echo "Video slots"
stage "$SHARED" coder/q.gguf film/fl2va_gguf/minimax_h3_fl2va_hyperflow_flash_14b-Q8_0.gguf \
  film/qwen3-vl-32b-ultra-heretic-minimax-h3-q6_k.gguf film/vae/minimax_h3_video_vae_fp16.safetensors \
  film/vae/minimax_h3_audio_vae_fp32.safetensors
run slots add film --kind video >/dev/null
expect "video slots go in aux" "$(run slots --json | jq -r '.slots[] | select(.name == "film") | .group')" "aux"
run models select film hyperflow-h3-flash >/dev/null
run models refresh film >/dev/null
run _regen
check "sd-server serves video too" has "/bin/sd-server"
check "a model in a subfolder is found" has "--diffusion-model '$sb/data/halo/models/film/fl2va_gguf/minimax_h3_fl2va_hyperflow_flash_14b-Q8_0.gguf'"
check "the audio VAE goes to --audio-vae" has "--audio-vae '$sb/data/halo/models/film/vae/minimax_h3_audio_vae_fp32.safetensors'"
check "4-step schedule from the catalog" has "--sigmas hyperflow-h3-flash-4"
check "a video mode of its own" grep -q '^          video: ' "$sb/cfg/halo/llama-swap.yaml"
check "video config validates" validate
golden video-kind
out=$(run models list)
check "models list shows seconds per clip" grep -q "s/clip" <<<"$out"
out=$(run plan --json)
expect "the plan uses the measured peak for video" \
  "$(jq -r '.keys[] | select(.key == "film") | (.total >= 42 * 1073741824)' <<<"$out")" "true"
out=$(run export continue --json | jq -r .content)
check "continue skips video slots" bash -c "! grep -q 'model: film' <<<'$out'"
for f in distilled/ltx-2.5-22b-distilled-Q8_0.gguf text_encoders/gemma4-12b-with-proj-ltx-2.5-bf16.safetensors \
         vae/ltx-2.5-video-vae-conv-bf16.safetensors vae/ltx-2.5-audio-vae-bf16.safetensors; do
  mkdir -p "$(dirname "$sb/data/halo/models/film/$f")" && : >"$sb/data/halo/models/film/$f"
done
run models select film ltx-2.5-distilled >/dev/null
run models refresh film >/dev/null
run _regen
check "LTX decodes in tiles" has "--vae-tiling --temporal-tiling"

echo "Memory plan"
stage "$SHARED" coder/q.gguf
python3 - "$sb/data/halo/models/coder/q.gguf" <<'PY'
# A minimal GGUF header: a hybrid model with 40 layers, KV every 4th.
import struct, sys
def s(x): b = x.encode(); return struct.pack("<Q", len(b)) + b
kv = [("general.architecture", 8, s("qwen35moe")), ("qwen35moe.block_count", 4, struct.pack("<I", 40)),
      ("qwen35moe.attention.head_count", 4, struct.pack("<I", 16)),
      ("qwen35moe.attention.head_count_kv", 4, struct.pack("<I", 2)),
      ("qwen35moe.attention.key_length", 4, struct.pack("<I", 256)),
      ("qwen35moe.attention.value_length", 4, struct.pack("<I", 256)),
      ("qwen35moe.full_attention_interval", 4, struct.pack("<I", 4)),
      ("tokenizer.ggml.tokens", 9, struct.pack("<IQ", 8, 2) + s("a") + s("bb"))]
out = b"GGUF" + struct.pack("<IQQ", 3, 0, len(kv))
for k, t, v in kv:
    out += s(k) + struct.pack("<I", t) + v
open(sys.argv[1], "wb").write(out)
PY
info=$("$repo/halo-resolve" ggufinfo "$sb/data/halo/models/coder/q.gguf")
expect "ggufinfo kv layers" "$(jq .kv_layers <<<"$info")" "10"
expect "ggufinfo skips arrays" "$(jq -r .arch <<<"$info")" "qwen35moe"
resolve qwen3.6-35b q.gguf
out=$(run plan --json)
# 10 layers x 2 heads x 131072 ctx x (256 + 256) x 1.0625 bytes: the catalog
# runs qwen3.6-35b with a q8_0 KV cache. The shared process takes the largest
# context its slots ask for, and sits in the fast group.
expect "plan KV estimate" "$(jq '.keys[0].kv' <<<"$out")" "$(( 10 * 2 * 131072 * 512 * 17 / 16 ))"
# Your own override beats the catalog default, in the plan and the router config.
run models flags qwen3.6-35b --set cache_type_k=f16 --set cache_type_v=f16 >/dev/null
out=$(run plan --json)
expect "override beats catalog KV type" "$(jq '.keys[0].kv' <<<"$out")" "$(( 10 * 2 * 131072 * 512 * 2 ))"
run _regen >/dev/null
check "override reaches the router config" has "--cache-type-k f16"
run models flags qwen3.6-35b --unset cache_type_k --unset cache_type_v >/dev/null
out=$(run plan --json)
expect "unset falls back to the catalog" "$(jq '.keys[0].kv' <<<"$out")" "$(( 10 * 2 * 131072 * 512 * 17 / 16 ))"
expect "flags reports the catalog KV type" "$(run models flags qwen3.6-35b --json | jq -c .cache_type)" '{"k":"q8_0","v":"q8_0"}'
expect "plan takes the largest context of a shared process" "$(jq '.keys[0].ctx' <<<"$out")" "131072"
expect "plan puts a process serving fast in the fast group" "$(jq -r '.keys[0].group' <<<"$out")" "fast"
expect "plan fits" "$(jq '.fits' <<<"$out")" "true"
out=$(run plan --ctx 262144 --json)
expect "plan --ctx" "$(jq '.keys[0].ctx' <<<"$out")" "262144"
out=$(HALO_TEST_ENV="HALO_GTT_GIB=1" run plan --json)
expect "plan reports a misfit" "$(jq '.fits' <<<"$out")" "false"

echo "API keys and exposure"
stage "$SHARED" coder/q.gguf
out=$(run expose lan); rc=$?
expect "lan without a key creates one first" "$rc" "0"
expect "named local" "$(run apikey list --json | jq -r '.keys | join(",")')" "local"
check "and says so" grep -q "created the API key 'local'" <<<"$out"
run expose local >/dev/null
rm -f "$sb/cfg/halo/apikeys.env"
run config --set HALO_LISTEN=0.0.0.0 >/dev/null; rc=$?
expect "config --set lan without a key makes one" "$rc" "0"
check "the local key" grep -q '^HALO_KEY_local=' "$sb/cfg/halo/apikeys.env"
run config --set HALO_LISTEN=127.0.0.1 >/dev/null
rm -f "$sb/cfg/halo/apikeys.env"
out=$(run apikey new test --json)
key=$(jq -r 'select(.ev == "key") | .key' <<<"$out")
check "key generated" bash -c "[[ '$key' =~ ^sk-[A-Za-z0-9]{40,}$ ]]"
expect "key file is private" "$(stat -c %a "$sb/cfg/halo/apikeys.env")" "600"
check "router config uses an env macro" has '${env.HALO_KEY_test}'
check "the key itself is not in the router config" bash -c "! grep -qF '$key' '$sb/cfg/halo/llama-swap.yaml'"
check "unit loads the keys halo read" grep -q "EnvironmentFile=-$sb/cfg/halo/router.env" "$sb/cfg/systemd/user/halo-swap.service"
check "api key config validates" validate
golden apikeys
expect "show prints it" "$(run apikey show test)" "$key"
run apikey new test >/dev/null; rc=$?
expect "duplicate name refused" "$rc" "2"
run expose lan >/dev/null
check "lan listen in the unit" grep -q -- "--listen 0.0.0.0:18999" "$sb/cfg/systemd/user/halo-swap.service"
out=$(run status --json)
expect "status reports auth" "$(jq -r '.service.auth' <<<"$out")" "true"
out=$(run apikey revoke test --yes); rc=$?
expect "the last key can go" "$rc" "0"
expect "a new one takes its place" "$(run apikey list --json | jq -r '.keys | join(",")')" "local"
check "and it says so" grep -q "that was the last key" <<<"$out"
check "the router config still requires a key" has '${env.HALO_KEY_local}'
run apikey new second >/dev/null
run apikey revoke local --yes >/dev/null
expect "revoked" "$(run apikey list --json | jq -r '.keys | join(",")')" "second"
resolve qwen3.6-35b q.gguf
key2=$(run apikey show second)
host=$(python3 -c 'import socket; print(socket.gethostname().split(".")[0] or "localhost")')
c=$(run export opencode --json | jq -r .content)
check "opencode gets the API key" jqe ".provider.halo.options.apiKey == \"$key2\"" "$c"
check "and the machine's name when the router serves the network" \
  jqe ".provider.halo.options.baseURL == \"http://$host:18999/v1\"" "$c"
run export opencode --write --yes >/dev/null
expect "an OpenCode config holding the key is private" "$(stat -c %a "$sb/cfg/opencode/opencode.json")" "600"
expect "opencode-config itself never prints the key" "$(run opencode-config | jq -r .provider.halo.options.apiKey)" "local"
rm -rf "$sb/cfg/opencode"
run expose local >/dev/null
check "back to loopback" grep -q -- "--listen 127.0.0.1:18999" "$sb/cfg/systemd/user/halo-swap.service"
check "unit ExecStart paths are quoted" grep -qF "ExecStart=\"$sb/data/halo/bin/llama-swap\" --config \"$sb/cfg/halo/llama-swap.yaml\"" "$sb/cfg/systemd/user/halo-swap.service"
check "unit has no network.target ordering" bash -c "! grep -q network.target '$sb/cfg/systemd/user/halo-swap.service'"
run expose tailscale >/dev/null; rc=$?
check "tailscale needs tailscale0" bash -c "[ $rc -ne 0 ] || ip -4 addr show tailscale0 >/dev/null 2>&1"

echo "Export"
stage "$SHARED" coder/q.gguf
resolve qwen3.6-35b q.gguf
for t in opencode mcp; do
  out=$(run export "$t" --json | jq -r .content)
  check "export $t is valid JSON" jqe . "$out"
done
for t in aider continue litellm; do
  run export "$t" --json | jq -r .content >"$sb/out.yaml"
  check "export $t is valid YAML" python3 -c "import yaml,sys; yaml.safe_load(open(sys.argv[1]))" "$sb/out.yaml"
done
out=$(run export opencode --json | jq -r .content)
expect "opencode uses the slots" "$(jq -r '.provider.halo.models | keys | join(",")' <<<"$out")" "coder,fast,reason"
expect "opencode small model shares the process" "$(jq -r '.small_model' <<<"$out")" "halo/fast"
out=$(run export aider --json | jq -r .content)
check "aider points at the endpoint" grep -q "openai-api-base: http://127.0.0.1:18999/v1" <<<"$out"
run apikey new test >/dev/null
out=$(run export env --json)
check "export carries the key" jqe '.content | test("HALO_API_KEY=sk-")' "$out"
check "and sets no OPENAI_* for every program" jqe '.content | test("OPENAI_") | not' "$out"
check "and warns about it" jqe '.hint | test("API key")' "$out"
run export nope >/dev/null; rc=$?
expect "unknown target exits 2" "$rc" "2"

echo "Export: where it goes, and --write"
stage "$SHARED" coder/q.gguf
resolve qwen3.6-35b q.gguf
H="$sb/home"
OC="$sb/cfg/opencode"
out=$(run export opencode --json)
expect "opencode goes in \$XDG_CONFIG_HOME/opencode/opencode.json" "$(jq -r .path <<<"$out")" "$OC/opencode.json"
expect "not there yet" "$(jq -r .exists <<<"$out")" "false"
check "steps explain it" jqe '.steps | length >= 2' "$out"
expect "apply says what it does" "$(jq -r .apply <<<"$out")" "Create $OC/opencode.json"
c=$(jq -r .content <<<"$out")
check "opencode talks OpenAI chat completions to halo" \
  jqe '.provider.halo.npm == "@ai-sdk/openai-compatible" and .provider.halo.options.baseURL == "http://127.0.0.1:18999/v1"' "$c"
check "a Qwen slot is a reasoning model" jqe '.provider.halo.models.coder.reasoning == true' "$c"
check "a slot whose profile pins thinking off is not" jqe '.provider.halo.models.fast.reasoning == false' "$c"
check "text-only without HALO_VISION" jqe '.provider.halo.models.coder | (has("attachment") or has("modalities")) | not' "$c"
check "the first chat slot is the default model, its fast twin the small one" \
  jqe '.model == "halo/coder" and .small_model == "halo/fast"' "$c"
check "halo's MCP server, with a timeout long enough for a clip" \
  jqe '.mcp.halo | .type == "local" and .command[1] == "mcp" and .enabled == true and .timeout == 3600000' "$c"
stage "$SHARED" coder/q.gguf coder/mmproj-F16.gguf
resolve qwen3.6-35b q.gguf mmproj-F16.gguf
check "a slot with its vision projector takes images under HALO_VISION=1" \
  jqe '.provider.halo.models.coder | .attachment == true and .modalities.input == ["text","image"]' \
  "$(HALO_TEST_ENV="HALO_VISION=1" run export opencode --json | jq -r .content)"
check "and text only without it" jqe '.provider.halo.models.coder | has("modalities") | not' "$(run export opencode --json | jq -r .content)"
stage "$SHARED" coder/q.gguf
resolve qwen3.6-35b q.gguf
c=$(HALO_TEST_ENV="HALO_CTX_FAST=8192" run export opencode --json | jq -r .content)
check "a reply never outgrows a small context" \
  jqe '.provider.halo.models.fast.limit | .context == 8192 and .output == 4096' "$c"
check "and a large one keeps 16384" jqe '.provider.halo.models.coder.limit.output == 16384' "$c"
stage "$CODER_ONLY" coder/q.gguf
resolve qwen3-coder-next q.gguf
check "a model without a thinking switch (Qwen Coder) is not a reasoning model" \
  jqe '.provider.halo.models.coder.reasoning == false' "$(run export opencode --json | jq -r .content)"
stage "$SHARED" coder/q.gguf
resolve qwen3.6-35b q.gguf
for t in opencode aider continue openwebui litellm env fish mcp; do
  out=$(run export "$t" --json)
  check "export $t has steps and a destination" jqe '(.steps | length > 0) and (.file != null or .command != null)' "$out"
done
run export opencode --write >/dev/null; rc=$?
expect "--write needs --yes without a terminal" "$rc" "3"
check "and writes nothing" test ! -e "$OC/opencode.json"
run export opencode --write --yes >/dev/null; rc=$?
expect "opencode create" "$rc" "0"
check "a fresh OpenCode gets halo as its default model and MCP server" \
  jqe '.model == "halo/coder" and .mcp.halo.command[1] == "mcp"' "$(cat "$OC/opencode.json")"
printf '%s\n' '{"provider":{"other":{"npm":"@ai-sdk/openai-compatible","models":{"m":{}}}},"model":"other/m","theme":"dark",' \
  '"mcp":{"halo":{"type":"local","command":["mine"]},"x":{"type":"local","command":["x"]}}}' >"$OC/opencode.json"
rm -f "$OC"/*.halo-backup-*
expect "apply now merges" "$(run export opencode --json | jq -r .apply)" "Add halo to $OC/opencode.json (backed up first)"
run export opencode --write --yes >/dev/null; rc=$?
expect "opencode merge" "$rc" "0"
f="$OC/opencode.json"
check "your providers are kept" jqe '.theme == "dark" and (.provider.other.models | has("m"))' "$(cat "$f")"
check "halo is added" jqe '.provider.halo.options.baseURL == "http://127.0.0.1:18999/v1" and (.provider.halo.models | has("coder"))' "$(cat "$f")"
check "your default model is kept" jqe '.model == "other/m"' "$(cat "$f")"
check "and your MCP servers, a halo one included" jqe '.mcp.halo.command == ["mine"] and .mcp.x.command == ["x"]' "$(cat "$f")"
check "a backup was kept" bash -c "ls '$OC' | grep -q 'opencode.json.halo-backup-'"
rm -f "$OC"/opencode.json*
printf '{"theme":"dark"}\n' >"$OC/opencode.jsonc"
expect "an opencode.jsonc is the file used when you have one" "$(run export opencode --json | jq -r .path)" "$OC/opencode.jsonc"
run export opencode --write --yes >/dev/null
check "and halo is merged into it" \
  jqe '.theme == "dark" and .provider.halo.models.coder != null and .mcp.halo != null' "$(cat "$OC/opencode.jsonc")"
check "with no opencode.json beside it" test ! -e "$OC/opencode.json"
printf '// mine\n{"theme":"dark"}\n' >"$OC/opencode.jsonc"
run export opencode --write --yes >/dev/null; rc=$?
expect "a .jsonc with comments is refused" "$rc" "1"
check "and says to add halo by hand" grep -q "not plain JSON" "$sb/stderr"
check "and is left as it was" grep -q "^// mine" "$OC/opencode.jsonc"
# chmod 000 doesn't stop root (CI jobs run as root), so there's no unreadable file to test with.
if [ "$(id -u)" -eq 0 ]; then
  echo "  skip  an unreadable opencode.jsonc (running as root)"
else
  chmod 000 "$OC/opencode.jsonc"
  run export opencode --write --yes >/dev/null; rc=$?
  chmod 644 "$OC/opencode.jsonc"
  expect "an unreadable config is an error, not a crash" "$rc" "1"
  check "that says what to check" grep -q "could not read .*permissions" "$sb/stderr"
fi
rm -f "$OC"/opencode.jsonc*
printf '{"model":"anthropic/claude","theme":"dark"}\n' >"$OC/opencode.json"
run export opencode --write --yes >/dev/null
f="$OC/opencode.json"
check "opencode keeps your default model" jqe '.model == "anthropic/claude" and .theme == "dark"' "$(cat "$f")"
check "and gains the halo provider" jqe '.provider.halo.models | has("coder")' "$(cat "$f")"
run export aider --write --yes >/dev/null
check "aider config created" grep -q "openai-api-base: http://127.0.0.1:18999/v1" "$H/.aider.conf.yml"
printf 'model: mine\n' >"$H/.aider.conf.yml"
run export aider --write --yes >/dev/null; rc=$?
expect "an existing aider config is never rewritten" "$rc" "2"
expect "and is untouched" "$(cat "$H/.aider.conf.yml")" "model: mine"
check "apply is not offered for it" jqe '.apply == null' "$(run export aider --json)"
run export fish --write --yes >/dev/null
# Under $XDG_CONFIG_HOME, where install.sh and uninstall.sh look for it.
check "fish conf.d file" grep -q "set -gx HALO_BASE_URL http://127.0.0.1:18999/v1" "$sb/cfg/fish/conf.d/halo.fish"
run apikey new test >/dev/null
run export fish --write --yes >/dev/null
check "rewritten with the key" grep -q "set -gx HALO_API_KEY sk-" "$sb/cfg/fish/conf.d/halo.fish"
expect "a file with a key is private" "$(stat -c %a "$sb/cfg/fish/conf.d/halo.fish")" "600"
run export env --write --yes >/dev/null
check "env file in halo's config" grep -q "^export HALO_API_KEY=sk-" "$sb/cfg/halo/client.env"
mkdir -p "$sb/claudebin"
printf '#!/bin/sh\necho "$@" >"%s/claude-args"\n' "$sb" >"$sb/claudebin/claude"
chmod +x "$sb/claudebin/claude"
TEST_PATH="$sb/claudebin:$PATH" run export mcp --write --yes >/dev/null
check "mcp apply runs claude mcp add" grep -q "^mcp add --scope user halo -- .*halo mcp$" "$sb/claude-args"
# A PATH with no claude on it, whether or not this machine has Claude Code.
no_claude=$(printf '%s' "$PATH" | tr ':' '\n' | while IFS= read -r d; do [ -x "$d/claude" ] || printf '%s:' "$d"; done)
TEST_PATH="${no_claude%:}" run export mcp --write --yes >/dev/null; rc=$?
expect "without claude installed it says so" "$rc" "1"

echo "Profiles"
stage "$SHARED" coder/q.gguf
run config --set HALO_CTX_HEAVY=65536 >/dev/null
run profile save small --note "64K context" >/dev/null
run config --set HALO_CTX_HEAVY=262144 >/dev/null
out=$(run profile show small --json)
check "diff sees the change" jqe '.changes' "$out"
run profile load small >/dev/null; rc=$?
expect "load needs --yes without a terminal" "$rc" "3"
run profile load small --yes >/dev/null
expect "load restores settings" "$(grep -c '^HALO_CTX_HEAVY=65536$' "$sb/cfg/halo/config.env")" "1"
check "and regenerates" has "--ctx-size 65536"
out=$(run profile list --json)
check "an autosave was made first" jqe '[.profiles[].name] | any(startswith("autosave-"))' "$out"
expect "note kept" "$(jq -r '.profiles[] | select(.name == "small") | .note' <<<"$out")" "64K context"
run profile export small "$sb/small.tgz" >/dev/null
run profile import "$sb/small.tgz" copy >/dev/null
check "import round-trips" test -f "$sb/cfg/halo/profiles/copy/config.env"
mkdir -p "$sb/evil/x"; printf 'HALO_PORT=$(touch %s/pwned)\n' "$sb" >"$sb/evil/x/config.env"
tar -czf "$sb/evil.tgz" -C "$sb/evil" x
run profile import "$sb/evil.tgz" >/dev/null; rc=$?
expect "import rejects code in config.env" "$rc" "1"
run profile list >/dev/null
check "and nothing ran" test ! -e "$sb/pwned"
mkdir -p "$sb/evil2/y"; printf 'x\n' >"$sb/evil2/y/notes.sh"
tar -czf "$sb/evil2.tgz" -C "$sb/evil2" y
run profile import "$sb/evil2.tgz" >/dev/null; rc=$?
expect "import rejects unexpected files" "$rc" "1"
run profile rm copy --yes >/dev/null
check "rm" test ! -e "$sb/cfg/halo/profiles/copy"
run profile save "../x" >/dev/null; rc=$?
expect "bad profile name" "$rc" "2"

echo "MCP"
stage "$SHARED" coder/q.gguf
resolve qwen3.6-35b q.gguf
mcp() {
  env -i PATH="$PATH" HOME="$sb/home" XDG_CONFIG_HOME="$sb/cfg" XDG_DATA_HOME="$sb/data" HALO_GTT_GIB=112 \
    HALO_PORT=18999 bash "$halo" mcp "$@" 2>/dev/null
}
req='{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18"}}
{"jsonrpc":"2.0","method":"notifications/initialized"}
{"jsonrpc":"2.0","id":2,"method":"tools/list"}
{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"list_slots","arguments":{}}}
{"jsonrpc":"2.0","id":4,"method":"tools/call","params":{"name":"stop_router","arguments":{}}}
{"jsonrpc":"2.0","id":5,"method":"nope"}
not json'
out=$(printf '%s\n' "$req" | mcp)
expect "one reply per request" "$(wc -l <<<"$out")" "6"
expect "initialize" "$(jq -r 'select(.id == 1) | .result.serverInfo.name' <<<"$out")" "halo"
check "read-only tools listed" jqe 'select(.id == 2) | .result.tools | map(.name) | index("ask_slot")' "$out"
expect "mutating tools hidden" "$(jq -r 'select(.id == 2) | .result.tools | map(.name) | index("stop_router")' <<<"$out")" "null"
expect "tool call works" "$(jq -r 'select(.id == 3) | .result.content[0].text | fromjson | .slots | length' <<<"$out")" "3"
expect "hidden tool refused" "$(jq -r 'select(.id == 4) | .error.code' <<<"$out")" "-32602"
expect "unknown method" "$(jq -r 'select(.id == 5) | .error.code' <<<"$out")" "-32601"
expect "bad JSON" "$(jq -r 'select(.id == null) | .error.code' <<<"$out")" "-32700"
out=$(printf '%s\n' 'null' '5' '{"jsonrpc":"2.0","id":7,"method":"ping"}' | mcp)
expect "non-object JSON is an invalid request" "$(head -n1 <<<"$out" | jq -r .error.code)" "-32600"
expect "and the server keeps going" "$(jq -r 'select(.id == 7) | .result | type' <<<"$out")" "object"
out=$(printf '%s\n' '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"1999-01-01"}}' | mcp)
expect "an unsupported protocol version gets ours" "$(jq -r .result.protocolVersion <<<"$out")" "2025-11-25"
out=$(printf '%s\n' '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18"}}' | mcp)
expect "an older version a client asks for is kept" "$(jq -r .result.protocolVersion <<<"$out")" "2025-06-18"
out=$(printf '%s\n' '{"jsonrpc":"2.0","id":2,"method":"tools/list"}' | mcp --allow-mutations)
check "tools have titles" jqe '.result.tools | all(.title | type == "string")' "$out"
check "and strict input schemas" jqe '.result.tools | all(.inputSchema.additionalProperties == false)' "$out"
check "and output schemas" jqe '.result.tools | all(.outputSchema.type == "object")' "$out"
expect "ask_slot is not read-only (it can load a model)" \
  "$(jq -r '.result.tools[] | select(.name == "ask_slot") | .annotations.readOnlyHint' <<<"$out")" "false"
expect "stopping the router is not destructive" \
  "$(jq -r '.result.tools[] | select(.name == "stop_router") | .annotations.destructiveHint' <<<"$out")" "false"
out=$(printf '%s\n' '{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"list_slots","arguments":{}}}' | mcp)
check "results come as structuredContent too" jqe '.result.structuredContent.slots | length == 3' "$out"
out=$(printf '%s\n' '{"jsonrpc":"2.0","id":9}' | mcp)
expect "an id without a method is an invalid request" "$(jq -r .error.code <<<"$out")" "-32600"
out=$(printf '%s\n' '{"jsonrpc":"2.0","id":4,"method":"resources/list"}' '{"jsonrpc":"2.0","id":5,"method":"resources/read","params":{"uri":"halo://state"}}' '{"jsonrpc":"2.0","id":6,"method":"resources/read","params":{"uri":"halo://nope"}}' | mcp)
expect "resources are listed" "$(jq -r 'select(.id == 4) | .result.resources | map(.uri) | join(",")' <<<"$out")" \
  "halo://state,halo://catalog,halo://plan,halo://logs"
check "and readable" jqe 'select(.id == 5) | .result.contents[0].text | fromjson | .slots | length == 3' "$out"
expect "an unknown resource is an error" "$(jq -r 'select(.id == 6) | .error.code' <<<"$out")" "-32002"
# A slow router: ping answers while ask_slot waits, and a cancelled call gets
# no answer.
cat >"$sb/slow_router.py" <<'PY'
import http.server, json, sys, time
class H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def send(self, obj):
        b = json.dumps(obj).encode()
        self.send_response(200); self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
    def do_GET(self): self.send({"running": []})
    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0)); time.sleep(1.5)
        self.send({"model": "coder", "choices": [{"message": {"content": "slow"}, "finish_reason": "stop"}]})
http.server.ThreadingHTTPServer(("127.0.0.1", int(sys.argv[1])), H).serve_forever()
PY
sport=$(free_port)
python3 "$sb/slow_router.py" "$sport" & spid=$!
wait_http "http://127.0.0.1:$sport/running"
smcp() {
  env -i PATH="$PATH" HOME="$sb/home" XDG_CONFIG_HOME="$sb/cfg" XDG_DATA_HOME="$sb/data" HALO_GTT_GIB=112 \
    HALO_PORT="$sport" bash "$halo" mcp 2>/dev/null
}
out=$( { printf '%s\n' '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"ask_slot","arguments":{"slot":"coder","prompt":"hi"}}}' \
           '{"jsonrpc":"2.0","id":2,"method":"ping"}'; sleep 2.5; } | smcp)
expect "ping answers while ask_slot is still waiting" "$(jq -r '.id' <<<"$out" | tr '\n' ',')" "2,1,"
check "and the answer still arrives" jqe 'select(.id == 1) | .result.content[0].text | fromjson | .content == "slow"' "$out"
start=$(date +%s)
out=$( { printf '%s\n' '{"jsonrpc":"2.0","id":7,"method":"tools/call","params":{"name":"ask_slot","arguments":{"slot":"coder","prompt":"hi"}}}'; sleep 0.5
         printf '%s\n' '{"jsonrpc":"2.0","method":"notifications/cancelled","params":{"requestId":7}}' '{"jsonrpc":"2.0","id":8,"method":"ping"}'; } | smcp)
expect "a cancelled call gets no answer" "$(jq -r '.id' <<<"$out" | tr '\n' ',')" "8,"
check "and stops at once" bash -c "[ \$(( \$(date +%s) - $start )) -lt 3 ]"
kill "$spid"; wait "$spid" 2>/dev/null
# Changes run one at a time, as before: three back-to-back select_model calls
# all succeed instead of colliding on halo's lock.
out=$(printf '%s\n' \
  '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"select_model","arguments":{"slot":"coder","model":"qwen3-coder-next"}}}' \
  '{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"select_model","arguments":{"slot":"fast","model":"none-fast"}}}' \
  '{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"select_model","arguments":{"slot":"reason","model":"none"}}}' \
  | mcp --allow-mutations)
expect "parallel changes all succeed" "$(jq -s '[.[] | .result.isError] | unique | tostring' <<<"$out")" '"[false]"'
check "and all land" bash -c "grep -q 'SLOT_coder=\"qwen3-coder-next\"' '$sb/cfg/halo/slots.conf' && grep -q 'SLOT_fast=\"none-fast\"' '$sb/cfg/halo/slots.conf' && grep -q 'SLOT_reason=\"none\"' '$sb/cfg/halo/slots.conf'"
out=$(printf '%s\n' '{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"ask_slot","arguments":{"slot":"coder","prompt":"x","max_tokens":"lots"}}}' | mcp)
expect "a bad argument is a tool error" "$(jq -r .result.isError <<<"$out")" "true"
out=$(printf '%s\n' '{"jsonrpc":"2.0","id":4,"method":"tools/call","params":{"name":"unload","arguments":{"slot":"--yes"}}}' | mcp --allow-mutations)
expect "a flag cannot be smuggled in as a slot" "$(jq -r .result.isError <<<"$out")" "true"
out=$(printf '%s\n' '{"jsonrpc":"2.0","id":5,"result":{}}' '{"jsonrpc":"2.0","id":6,"method":"ping"}' | mcp)
expect "a client's reply is not answered" "$(jq -s 'map(.id) | join(",")' <<<"$out")" '"6"'
out=$(printf '%s\n' '{"jsonrpc":"2.0","id":2,"method":"tools/list"}' | mcp --allow-mutations)
check "--allow-mutations lists them" jqe '.result.tools | map(.name) | index("stop_router")' "$out"

echo "Tailscale address, a loaded model, key names"
# A fake router: GET /running and a non-streamed chat answer, on any address.
cat >"$sb/fake_router.py" <<'PY'
import http.server, json, sys
class H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def send(self, obj):
        b = json.dumps(obj).encode()
        self.send_response(200); self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
    def do_GET(self): self.send({"running": [{"model": "coder", "state": "ready"}]})
    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self.send({"model": "coder", "choices": [{"message": {"content": "pong"}, "finish_reason": "stop"}],
                   "usage": {"prompt_tokens": 1, "completion_tokens": 1}})
http.server.HTTPServer((sys.argv[1], int(sys.argv[2])), H).serve_forever()
PY
fport=$(free_port)

# expose tailscale: halo must talk to the router where it listens. Any 127.x
# address works locally, so a stub `ip` reports 127.0.0.2 for tailscale0.
stage "$SHARED" coder/q.gguf
resolve qwen3.6-35b q.gguf
mkdir -p "$sb/tsbin"
printf '#!/bin/sh\necho "5: tailscale0    inet 127.0.0.2/32 scope global tailscale0"\n' >"$sb/tsbin/ip"
chmod +x "$sb/tsbin/ip"
export TEST_PORT="$fport"
run apikey new ts >/dev/null
TEST_PATH="$sb/tsbin:$PATH" run expose tailscale >/dev/null; rc=$?
expect "expose tailscale" "$rc" "0"
check "unit listens on the tailscale address" grep -q -- "--listen 127.0.0.2:$fport" "$sb/cfg/systemd/user/halo-swap.service"
python3 "$sb/fake_router.py" 127.0.0.2 "$fport" & fake_pid=$!
wait_http "http://127.0.0.2:$fport/running"
out=$(run status --json)
expect "status reaches a router on the tailscale address" "$(jq -r '.running.running[0].model' <<<"$out")" "coder"
out=$(run ask coder "ping" 2>/dev/null); rc=$?
expect "ask reaches it too" "$out" "pong"
expect "ask exits 0 when stderr is not a terminal" "$rc" "0"
expect "the guard connects there" \
  "$(env XDG_CONFIG_HOME="$sb/cfg" PYTHONDONTWRITEBYTECODE=1 python3 -c "import importlib.machinery as m, importlib.util as u
l=m.SourceFileLoader('hm','$repo/halo-metrics'); s=u.spec_from_loader('hm',l); h=u.module_from_spec(s); l.exec_module(h)
print(h.router_host())")" "127.0.0.2"
kill "$fake_pid"; wait "$fake_pid" 2>/dev/null
run expose local >/dev/null
unset TEST_PORT

# bench refuses a loaded model whether or not systemd started the router.
stage "$SHARED" coder/q.gguf
resolve qwen3.6-35b q.gguf
cat >"$sb/loaded_router.py" <<'PY'
import http.server, json, sys
class H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_GET(self):
        b = json.dumps({"running": [{"model": "qwen3.6-35b", "state": "ready"}]}).encode()
        self.send_response(200); self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
http.server.HTTPServer(("127.0.0.1", int(sys.argv[1])), H).serve_forever()
PY
python3 "$sb/loaded_router.py" "$fport" & lr_pid=$!
wait_http "http://127.0.0.1:$fport/running"
out=$(TEST_PORT="$fport" run bench coder); rc=$?
expect "bench refuses a model the router has loaded" "$rc" "1"
check "and says to unload it" grep -q "halo unload coder" <<<"$out"
kill "$lr_pid"; wait "$lr_pid" 2>/dev/null

# Default key names never collide.
stage "$SHARED"
run apikey new >/dev/null; run apikey new >/dev/null
run apikey revoke key1 --yes >/dev/null
run apikey new >/dev/null; rc=$?
expect "a new default key name after a revoke" "$rc" "0"
expect "keys" "$(run apikey list --json | jq -r '.keys | join(",")')" "key2,key3"

# OpenCode gets chat models only.
stage "$SHARED" coder/q.gguf embed/e.gguf
resolve qwen3.6-35b q.gguf
resolve nomic-embed-1.5 e.gguf
run slots add embed --kind embedding >/dev/null
run models select embed nomic-embed-1.5 >/dev/null
out=$(run export opencode --json | jq -r .content)
expect "opencode lists no embedding slot" "$(jq -r '.provider.halo.models | keys | join(",")' <<<"$out")" "coder,fast,reason"

# Profiles may only set halo settings.
stage "$SHARED"
for bad in 'MODEL_DIR=/home' 'PATH=/tmp' 'RESOLVER=/tmp/x' 'HALO_NOPE=1' 'BASH_ENV=/tmp/x'; do
  rm -rf "$sb/p"; mkdir -p "$sb/p/bad"; printf '%s\n' "$bad" >"$sb/p/bad/config.env"
  tar -czf "$sb/bad.tgz" -C "$sb/p" bad
  run profile import "$sb/bad.tgz" >/dev/null; rc=$?
  expect "import refuses $bad" "$rc" "1"
done
rm -rf "$sb/p"; mkdir -p "$sb/p/bad"; printf 'SLOT_coder="x"\nMODEL_DIR=/home\n' >"$sb/p/bad/slots.conf"
tar -czf "$sb/bad.tgz" -C "$sb/p" bad
run profile import "$sb/bad.tgz" >/dev/null; rc=$?
expect "import refuses non-slot keys in slots.conf" "$rc" "1"
rm -rf "$sb/p"; mkdir -p "$sb/p/good"
printf 'HALO_CTX_HEAVY=65536\nHALO_QUANT_coder=Q6_K\nHALO_CTX_SIZES="32768 65536"\n' >"$sb/p/good/config.env"
printf 'SLOT_coder="qwen3.6-35b"\nSPEC_coder="ngram-mod"\n' >"$sb/p/good/slots.conf"
tar -czf "$sb/good.tgz" -C "$sb/p" good
run profile import "$sb/good.tgz" >/dev/null; rc=$?
expect "a profile of real settings imports" "$rc" "0"
check "and is listed" jqe '.profiles | map(.name) | index("good")' "$(run profile list --json)"
printf 'MODEL_DIR=/home\n' >>"$sb/cfg/halo/profiles/good/config.env"
run profile load good --yes >/dev/null; rc=$?
expect "a hand-edited profile is refused at load" "$rc" "1"
check "and nothing was loaded" bash -c "! grep -q MODEL_DIR '$sb/cfg/halo/config.env' 2>/dev/null"
run profile save same >/dev/null
out=$(run profile load same); rc=$?
expect "loading an identical profile needs no confirmation" "$rc" "0"
check "and says it already matches" grep -q "already matches" <<<"$out"
expect "no autosave for a no-op" "$(run profile list --json | jq '[.profiles[] | select(.name | startswith("autosave-"))] | length')" "0"

echo "Unsafe model ids"
# Unsafe model ids never reach slots.conf, a file halo reads on every run and
# people edit by hand.
stage "$SHARED"
run models add coder unsloth/Qwen3-0.6B-GGUF '$(touch PWNED)' >/dev/null; rc=$?
expect "models add refuses an unsafe id" "$rc" "2"
rm -rf "$sb/p"; mkdir -p "$sb/p/evilcat"
printf '{"models":[{"id":"$(touch %s/PWNED2)","slot":"reason"}],"slots":{"reason":{"default":"$(id)"}}}\n' "$sb" \
  >"$sb/p/evilcat/models.user.json"
tar -czf "$sb/evilcat.tgz" -C "$sb/p" evilcat
run profile import "$sb/evilcat.tgz" >/dev/null; rc=$?
expect "import refuses unsafe ids in models.user.json" "$rc" "1"
rm -rf "$sb/p"; mkdir -p "$sb/p/evilparts"
printf '{"models":[{"id":"pic","slot":"image","files":["a.gguf"],"parts":{"vae":{"repo":"x/y","file":"../../../etc/passwd"}}}]}\n' \
  >"$sb/p/evilparts/models.user.json"
tar -czf "$sb/evilparts.tgz" -C "$sb/p" evilparts
run profile import "$sb/evilparts.tgz" >/dev/null; rc=$?
expect "import refuses a part path that leaves the model directory" "$rc" "1"
printf 'SLOT_coder="qwen3.6-35b"\nSLOT_fast="qwen3.6-35b"\n' >"$sb/cfg/halo/slots.conf"   # reason falls back to its default
printf '{"models":[],"slots":{"reason":{"purpose":"x","default":"$(touch %s/PWNED3)"}}}\n' "$sb" >"$sb/cfg/halo/models.user.json"
run models select fast none-fast >/dev/null; rc=$?
expect "a hand-edited unsafe default is refused when saving" "$rc" "1"
run version >/dev/null
check "and nothing ran" bash -c "! ls '$sb'/PWNED* '$sb'/home/PWNED* 2>/dev/null"
rm -f "$sb/cfg/halo/models.user.json"
# apikey show checks the name before using it.
run apikey show "x=//;w $sb/SEDWROTE" >/dev/null; rc=$?
expect "apikey show refuses a strange name" "$rc" "2"
check "and wrote nothing" test ! -e "$sb/SEDWROTE"
# Leading zeros would be read as octal.
for bad in HALO_GTT_GIB=096 HALO_PORT=08080 HALO_CTX_HEAVY=065536; do
  run config --set "$bad" >/dev/null; rc=$?
  expect "rejects $bad" "$rc" "2"
done
# The command line wins over config.env.
run config --set HALO_QUANT_BUDGET_GIB=40 >/dev/null
out=$(HALO_TEST_ENV="HALO_QUANT_BUDGET_GIB=20" run config --show --json)
expect "an environment value wins" "$(jq '.quant_budget_gib' <<<"$out")" "20"
expect "and is reported as env" "$(jq -r '.settings[] | select(.key == "HALO_QUANT_BUDGET_GIB") | .source' <<<"$out")" "env"
run config --unset HALO_QUANT_BUDGET_GIB >/dev/null
# Options that need a value say so.
for cmd in "logs -n" "ask coder --max-tokens" "models flags qwen3.6-35b --set" "slots add foo --kind" "history --since"; do
  # shellcheck disable=SC2086
  run $cmd >/dev/null; rc=$?
  expect "'$cmd' is a usage error" "$rc" "2"
done
# A slot whose model is not downloaded is not served another model's file.
stage $'SLOT_coder="nemotron-3.5-lightning"\nSLOT_fast="none-fast"\nSLOT_reason="none"' coder/old.gguf
resolve nemotron-3.5-lightning nemo.gguf
out=$(run models list --json)
expect "not downloaded, despite a leftover" "$(jq -r '.slots[0].status' <<<"$out")" "not pulled"
run _regen
check "and the leftover is not served" bash -c "! grep -q old.gguf '$sb/cfg/halo/llama-swap.yaml'"
# Shared non-chat slots get their aliases.
stage "$SHARED" embed/e.gguf
resolve nomic-embed-1.5 e.gguf
run slots add embed --kind embedding >/dev/null; run slots add embed2 --kind embedding >/dev/null
run models select --set embed=nomic-embed-1.5 --set embed2=nomic-embed-1.5 >/dev/null
check "shared embedding slots are aliases" bash -c "grep -A20 '\"nomic-embed-1.5\":' '$sb/cfg/halo/llama-swap.yaml' | grep -q '\- \"embed2\"'"
check "that config validates" validate
# export continue works when the last slot is not a chat slot.
run export continue --json >/dev/null; rc=$?
expect "export continue with an embedding slot last" "$rc" "0"
# OpenCode follows a per-model context.
stage "$SHARED" coder/q.gguf
resolve qwen3.6-35b q.gguf
run models flags qwen3.6-35b --set ctx=32768 >/dev/null
expect "opencode uses the per-model context" "$(run opencode-config | jq '.provider.halo.models.coder.limit.context')" "32768"
# models spec lists what a shared process really runs, and warns.
out=$(run models spec fast ngram-mod --json)
check "setting one shared slot warns about the others" jqe 'select(.ev == "warn") | .msg | test("shares one process")' "$out"
expect "coder lists the shared process's flags" "$(run models spec --json | jq -r '.slots[] | select(.slot == "coder") | .flags')" "--spec-type ngram-mod"
# The listing works when slots run different processes too.
run models select reason none >/dev/null
out=$(run models spec --json); rc=$?
expect "models spec lists separate processes" "$rc" "0"
expect "  every slot" "$(jq '.slots | length' <<<"$out")" "3"
# config --edit: a deleted line goes back to its default.
run config --set HALO_CTX_FAST=200000 >/dev/null
mkdir -p "$sb/bin"
printf '#!/bin/sh\nsed -i "/HALO_CTX_FAST/d" "$1"\n' >"$sb/bin/deleditor"; chmod +x "$sb/bin/deleditor"
HALO_TEST_ENV="EDITOR=$sb/bin/deleditor" run config --edit >/dev/null
check "config --edit: a deleted setting reverts" bash -c "! grep -q 'ctx-size 200000' '$sb/cfg/halo/llama-swap.yaml'"
# --json: one document or pure JSON Lines, never blank lines or menus.
out=$(run models select coder qwen3.6-35b --json)
check "no blank lines in an event stream" bash -c "! grep -q '^\$' <<<'$out'"
run models select coder --json >/dev/null; rc=$?
expect "the menu refuses --json" "$rc" "2"
run config --json >/dev/null; rc=$?
expect "the guided config refuses --json" "$rc" "2"
out=$(run models flags qwen3.6-35b --show --json)
expect "flags --show is one document" "$(jq -s length <<<"$out")" "1"
# profile show sees a file present on one side only.
run profile save one >/dev/null
rm -f "$sb/cfg/halo/config.env"
check "a missing file is a difference" jqe '.changes' "$(run profile show one --json)"
# "--" ends the global options.
expect "a literal --yes after --" "$(run --json -- slots add yesslot --purpose --yes >/dev/null; jq -r '.slots.yesslot.purpose' "$sb/cfg/halo/models.user.json")" "--yes"

# A second router's model ports.
run config --set HALO_UPSTREAM_PORT=21000 >/dev/null
check "startPort is written when set" grep -q '^startPort: 21000$' "$sb/cfg/halo/llama-swap.yaml"
check "that config validates" validate
run config --unset HALO_UPSTREAM_PORT >/dev/null
check "and gone when unset" bash -c "! grep -q startPort '$sb/cfg/halo/llama-swap.yaml'"

echo "update --check and --rollback"
stage "$SHARED"
src="$sb/src"; mkdir -p "$src" "$sb/fakebin"
git -C "$src" init -q -b master && git -C "$src" config user.email t@t && git -C "$src" config user.name t
git -C "$src" config uploadpack.allowAnySHA1InWant true
echo a >"$src/f" && git -C "$src" add f && git -C "$src" commit -qm A
shaA=$(git -C "$src" rev-parse HEAD)
# Stub cmake: the "build" writes binaries that print the commit they came from.
cat >"$sb/fakebin/cmake" <<'STUB'
#!/usr/bin/env bash
if [ "$1" = "--build" ]; then
  sha=$(git -C "$(dirname "$2")" rev-parse HEAD)
  mkdir -p "$2/bin"
  for b in llama-server llama-bench; do printf '#!/bin/sh\necho %s\n' "$sha" >"$2/bin/$b"; chmod +x "$2/bin/$b"; done
fi
exit 0
STUB
chmod +x "$sb/fakebin/cmake"
mkdir -p "$sb/rel" && printf '#!/bin/sh\necho "version: v999 (x)"\n' >"$sb/rel/llama-swap" && chmod +x "$sb/rel/llama-swap"
tar -czf "$sb/llama-swap_999_linux_amd64.tar.gz" -C "$sb/rel" llama-swap
printf '{"tag_name":"v999","assets":[{"browser_download_url":"file://%s"}]}' "$sb/llama-swap_999_linux_amd64.tar.gz" >"$sb/release.json"
upd() {
  env -i PATH="$sb/fakebin:$PATH" HOME="$sb/home" XDG_CONFIG_HOME="$sb/cfg" XDG_DATA_HOME="$sb/data" \
    HALO_GTT_GIB=112 HALO_THREADS=2 HALO_PORT=18999 HALO_LLAMA_CPP_REPO="file://$src" HALO_LLAMA_CPP_UPSTREAM= \
    HALO_LLAMA_SWAP_API="file://$sb/release.json" bash "$halo" "$@" 2>"$sb/stderr" </dev/null
}
upd update --json >/dev/null; rc=$?
expect "first update builds" "$rc" "0"
expect "binary from commit A" "$("$sb/data/halo/bin/llama-server")" "$shaA"
echo b >"$src/f" && git -C "$src" commit -qam B
shaB=$(git -C "$src" rev-parse HEAD)
out=$(upd update --check --json)
expect "check sees the new commit" "$(jq -r '.llama_cpp.update' <<<"$out")" "true"
expect "check sees llama-swap" "$(jq -r '.llama_swap.update' <<<"$out")" "false"
upd update >/dev/null
expect "update builds B" "$("$sb/data/halo/bin/llama-server")" "$shaB"
expect "A recorded for rollback" "$(cat "$sb/data/halo/last-known-good.sha")" "$shaA"
out=$(upd update --check --json)
expect "check offers the rollback" "$(jq -r '.llama_cpp.can_rollback' <<<"$out")" "true"
upd update --rollback >/dev/null; rc=$?
expect "rollback needs --yes without a terminal" "$rc" "3"
upd update --rollback --yes >/dev/null; rc=$?
expect "rollback succeeds" "$rc" "0"
expect "rolled back to A" "$("$sb/data/halo/bin/llama-server")" "$shaA"
upd update --rollback --yes >/dev/null
expect "rolling back again returns to B" "$("$sb/data/halo/bin/llama-server")" "$shaB"
expect "A is the target again" "$(cat "$sb/data/halo/last-known-good.sha")" "$shaA"
upd update >/dev/null; rc=$?
expect "an update with nothing new succeeds" "$rc" "0"
expect "and keeps the rollback target" "$(cat "$sb/data/halo/last-known-good.sha")" "$shaA"
expect "check still offers the rollback" "$(upd update --check --json | jq -r '.llama_cpp.can_rollback')" "true"
# The checkout install.sh ran from: update and --check say when it holds
# changes that were never installed (halo update builds upstream only).
co="$sb/checkout"; mkdir -p "$co/src/halo" "$sb/data/halo/src/halo"
: >"$co/install.sh"; echo '{"v":1}' >"$co/models.json"; echo 'x = 1' >"$co/src/halo/a.py"
cp "$co/models.json" "$sb/data/halo/models.json"; cp "$co/src/halo/a.py" "$sb/data/halo/src/halo/a.py"
expect "no recorded checkout, no report" "$(upd update --check --json | jq -c '.halo')" '{"source":null,"changed":[],"install":false}'
printf '%s\n' "$co" >"$sb/data/halo/source"
out=$(upd update --check --json)
expect "an installed checkout is up to date" "$(jq -c '[.halo.source == $co, .halo.install]' --arg co "$co" <<<"$out")" "[true,false]"
check "text check says installed and up to date" grep -q "installed from $co, up to date" <<<"$(upd update --check)"
echo '{"v":2}' >"$co/models.json"; echo 'x = 2' >"$co/src/halo/a.py"
out=$(upd update --check --json)
expect "a newer catalog and code are reported" "$(jq -c '.halo.changed' <<<"$out")" '["models.json","src/halo"]'
check "text check names install.sh" grep -q "not yet installed from $co: models.json, src/halo (bash $co/install.sh)" <<<"$(upd update --check)"
upd update >"$sb/out"
check "update itself prints the hint" grep -q "has changes halo update does not install (models.json, src/halo): bash $co/install.sh" "$sb/out"
rm -rf "$co"
expect "a checkout that is gone is ignored" "$(upd update --check --json | jq -c '.halo.install')" "false"
rm -f "$sb/data/halo/source"
# A commit that does not build: the binaries and the recorded target must
# both stay on commits that did build.
cat >"$sb/fakebin/cmake" <<'STUB'
#!/usr/bin/env bash
if [ "$1" = "--build" ]; then
  [ "$(cat "$(dirname "$2")/f")" = bad ] && exit 1
  sha=$(git -C "$(dirname "$2")" rev-parse HEAD)
  mkdir -p "$2/bin"
  for b in llama-server llama-bench; do printf '#!/bin/sh\necho %s\n' "$sha" >"$2/bin/$b"; chmod +x "$2/bin/$b"; done
fi
exit 0
STUB
echo bad >"$src/f" && git -C "$src" commit -qam C
upd update >/dev/null; rc=$?
expect "a failed build fails the update" "$rc" "1"
expect "binaries still from B" "$("$sb/data/halo/bin/llama-server")" "$shaB"
# Only a build that installs moves the target: it stays on A, so the way
# back from the installed B is not lost.
expect "A stays the target" "$(cat "$sb/data/halo/last-known-good.sha")" "$shaA"
out=$(upd update --check --json)
expect "check reports B, which is installed, not the clone's C" "$(jq -r '.llama_cpp.local' <<<"$out")" "$shaB"
expect "and still offers the rollback" "$(jq -r '.llama_cpp.can_rollback' <<<"$out")" "true"

echo "llama.cpp builds with its release number"
# A shallow clone counts as build 1, and llama.cpp then fetches the wrong web
# UI assets and fails; halo passes the number of the commit's release tag.
git -C "$src" tag b4242
cat >"$sb/fakebin/cmake" <<'STUB'
#!/usr/bin/env bash
echo "$*" >>"$(dirname "$0")/cmake.args"
if [ "$1" = "--build" ]; then
  mkdir -p "$2/bin"
  for b in llama-server llama-bench; do printf '#!/bin/sh\necho built\n' >"$2/bin/$b"; chmod +x "$2/bin/$b"; done
fi
exit 0
STUB
echo n >"$src/f" && git -C "$src" commit -qam N && git -C "$src" tag -f b4243 >/dev/null
upd update >/dev/null; rc=$?
expect "update with a tagged commit builds" "$rc" "0"
check "and passes its release number" grep -q -- "-DLLAMA_BUILD_NUMBER=4243" "$sb/fakebin/cmake.args"

# A build that leaves out a binary: an error and the end of the stream, no traceback.
cat >"$sb/fakebin/cmake" <<'STUB'
#!/usr/bin/env bash
if [ "$1" = "--build" ]; then mkdir -p "$2/bin"; rm -f "$2/bin/llama-bench"; printf '#!/bin/sh\n' >"$2/bin/llama-server"; chmod +x "$2/bin/llama-server"; fi
exit 0
STUB
echo nb >"$src/f" && git -C "$src" commit -qam NB
out=$(upd update --json); rc=$?
expect "a missing build output fails the update" "$rc" "1"
expect "and the stream still ends" "$(tail -n1 <<<"$out")" '{"ev":"done","rc":1}'
check "with no traceback" bash -c "! grep -q Traceback '$sb/stderr'"

echo "update rebuilds the optional parts it finds installed"
# whisper.cpp as setup leaves it (a clone plus its binary): update fetches its
# newest commit and rebuilds it; one that does not build keeps the old binary
# and does not fail the update.
wsrc="$sb/wsrc"; rm -rf "$wsrc" "$sb/data/halo/whisper.cpp"; mkdir -p "$wsrc"
git -C "$wsrc" init -q -b master && git -C "$wsrc" config user.email t@t && git -C "$wsrc" config user.name t
git -C "$wsrc" config uploadpack.allowAnySHA1InWant true
echo w1 >"$wsrc/f" && git -C "$wsrc" add f && git -C "$wsrc" commit -qm W1
git clone -q "$wsrc" "$sb/data/halo/whisper.cpp"
printf '#!/bin/sh\necho old\n' >"$sb/data/halo/bin/whisper-server"; chmod +x "$sb/data/halo/bin/whisper-server"
cat >"$sb/fakebin/cmake" <<'STUB'
#!/usr/bin/env bash
if [ "$1" = "--build" ]; then
  [ "$(cat "$(dirname "$2")/f")" = wbad ] && exit 1
  sha=$(git -C "$(dirname "$2")" rev-parse HEAD)
  mkdir -p "$2/bin"
  for b in llama-server llama-bench whisper-server; do printf '#!/bin/sh\necho %s\n' "$sha" >"$2/bin/$b"; chmod +x "$2/bin/$b"; done
fi
exit 0
STUB
echo w2 >"$wsrc/f" && git -C "$wsrc" commit -qam W2
shaW2=$(git -C "$wsrc" rev-parse HEAD)
echo u2 >"$src/f" && git -C "$src" commit -qam U2
out=$(upd update --check --json)
expect "check sees the whisper.cpp update" "$(jq -r '.whisper_cpp.update' <<<"$out")" "true"
expect "a clone of another repository gets no tested pin (it covers ggml-org's)" "$(jq -r '.whisper_cpp.tested' <<<"$out")" "null"
expect "stable-diffusion.cpp, not installed, has no local build" "$(jq -r '.stable_diffusion_cpp.local' <<<"$out")" "null"
expect "no hf venv, nothing to update" "$(jq -r '.huggingface_hub.update' <<<"$out")" "false"
check "text check lists whisper.cpp" grep -q "whisper.cpp" <<<"$(upd update --check)"
upd update >/dev/null; rc=$?
expect "update with whisper.cpp installed succeeds" "$rc" "0"
expect "whisper-server rebuilt from its newest commit" "$("$sb/data/halo/bin/whisper-server")" "$shaW2"
expect "and recorded" "$(jq -r '."whisper.cpp".commit' "$sb/data/halo/upstream.installed.json")" "$shaW2"
echo wbad >"$wsrc/f" && git -C "$wsrc" commit -qam W3
echo u3 >"$src/f" && git -C "$src" commit -qam U3
out=$(upd update --json); rc=$?
expect "a whisper.cpp that does not build does not fail the update" "$rc" "0"
check "and warns that it was kept" grep -q '"ev":"warn","msg":"whisper.cpp was not updated' <<<"$out"
check "with no error event in the stream" bash -c "! grep -q '\"ev\":\"error\"' <<<'$out'"
expect "llama.cpp still moved on" "$("$sb/data/halo/bin/llama-server")" "$(git -C "$src" rev-parse HEAD)"
expect "the working whisper-server stays" "$("$sb/data/halo/bin/whisper-server")" "$shaW2"
out=$(upd update --check --json)
expect "check still offers the whisper.cpp update" "$(jq -r '.whisper_cpp.update' <<<"$out")" "true"
expect "from the commit that is installed" "$(jq -r '.whisper_cpp.local' <<<"$out")" "$shaW2"
# Versions: a pre-release of the tested one is older; 2.5 is 2.5.0.
pinv=$(jq -r '.huggingface_hub.version' "$repo/upstream.lock.json")
hfv() {
  rm -rf "$sb/data/halo/venv"
  mkdir -p "$sb/data/halo/venv/bin" "$sb/data/halo/venv/lib/$2/site-packages/huggingface_hub-$1.dist-info"
  printf 'home = /usr/bin\nversion = 3.99.1\n' >"$sb/data/halo/venv/pyvenv.cfg"
  printf '#!/bin/sh\nexit 9\n' >"$sb/data/halo/venv/bin/python"; chmod +x "$sb/data/halo/venv/bin/python"
}
hfv "${pinv}rc1" python3.99
expect "a pre-release of the tested version is an update" "$(upd update --check --json | jq -r '.huggingface_hub.update')" "true"
hfv "${pinv%.0}" python3.99
[ "${pinv%.0}" != "$pinv" ] && expect "a.b is a.b.0: no update" "$(upd update --check --json | jq -r '.huggingface_hub.update')" "false"
hfv "${pinv}.post1" python3.99
expect "a post-release of the tested version is newer, no update" "$(upd update --check --json | jq -r '.huggingface_hub.update')" "false"
hfv "$pinv" python3.99t
expect "a suffixed python dir (3.99t) is found" "$(upd update --check --json | jq -r '.huggingface_hub.local')" "$pinv"
mkdir -p "$sb/data/halo/venv/lib/python3.99t/site-packages/huggingface_hub-1.0.0.dist-info"
expect "a leftover older dist-info does not win" "$(upd update --check --json | jq -r '.huggingface_hub.local')" "$pinv"
rm -rf "$sb/data/halo/venv"
# A huggingface_hub newer than the tested one is kept, not downgraded.
mkdir -p "$sb/data/halo/venv/bin" "$sb/data/halo/venv/lib/python3.99/site-packages/huggingface_hub-99.0.0.dist-info"
printf 'home = /usr/bin\nversion = 3.99.1\n' >"$sb/data/halo/venv/pyvenv.cfg"
printf '#!/bin/sh\nexit 9\n' >"$sb/data/halo/venv/bin/python"; chmod +x "$sb/data/halo/venv/bin/python"
out=$(upd update --check --json)
expect "a newer huggingface_hub is no update" "$(jq -r '.huggingface_hub.update' <<<"$out")" "false"
expect "and is reported as installed" "$(jq -r '.huggingface_hub.local' <<<"$out")" "99.0.0"
check "the text says it is newer" grep -q "newer than the tested" <<<"$(upd update --check)"
out=$(upd update); rc=$?
expect "update keeps it" "$rc" "0"
check "and says so" grep -q "huggingface_hub 99.0.0 is newer than the tested" <<<"$out"
# Its hf command missing: put it back at the same version, never the tested one.
printf '#!/bin/sh\necho "$*" >>"$(dirname "$0")/pip.args"\nprintf "#!/bin/sh\\n" >"$(dirname "$0")/hf"; chmod +x "$(dirname "$0")/hf"\n' \
  >"$sb/data/halo/venv/bin/pip"; chmod +x "$sb/data/halo/venv/bin/pip"
upd update >/dev/null; rc=$?
expect "update with the hf command missing succeeds" "$rc" "0"
check "it reinstalls the installed version" grep -q -- "--force-reinstall --no-deps huggingface_hub==99.0.0" "$sb/data/halo/venv/bin/pip.args"
check "and the command is back" test -x "$sb/data/halo/venv/bin/hf"
rm -f "$sb/data/halo/venv/bin/hf" "$sb/data/halo/venv/bin/pip.args"
printf '#!/bin/sh\n' >"$sb/data/halo/venv/bin/huggingface-cli"; chmod +x "$sb/data/halo/venv/bin/huggingface-cli"
upd update >/dev/null
check "huggingface-cli counts as the command: no reinstall" test ! -e "$sb/data/halo/venv/bin/pip.args"
rm -rf "$sb/data/halo/venv"
rm -rf "$sb/data/halo/whisper.cpp" "$sb/data/halo/bin/whisper-server"

echo "profile import checks the catalog's shape"
mkdir -p "$sb/tgz/odd" && echo '{"models":[{"id":"ok","files":".."}]}' >"$sb/tgz/odd/models.user.json"
tar -czf "$sb/odd.tgz" -C "$sb/tgz" odd
run --yes profile import "$sb/odd.tgz" >/dev/null; rc=$?
expect "files that are not a list are refused" "$rc" "1"

echo "update checks a new build before it replaces anything"
# The router config uses llama-server (weights staged), and the new build's
# llama-server lists its options but lacks --flash-attn.
stage "$SHARED" coder/q.gguf
resolve qwen3.6-35b q.gguf
rm -rf "$src"; mkdir -p "$src"
git -C "$src" init -q -b master && git -C "$src" config user.email t@t && git -C "$src" config user.name t
echo a >"$src/f" && git -C "$src" add f && git -C "$src" commit -qm A
cat >"$sb/fakebin/cmake" <<'STUB'
#!/usr/bin/env bash
if [ "$1" = "--build" ]; then
  mkdir -p "$2/bin"
  flags="--model --port --host --n-gpu-layers --jinja --ctx-size --cache-type-k --cache-type-v --parallel --threads"
  flags="$flags --spec-type --spec-draft-n-max --reasoning-budget --ubatch-size --api-key-file"
  [ "$(cat "$(dirname "$2")/f")" = full ] && flags="$flags --flash-attn"
  for b in llama-server llama-bench; do
    printf '#!/bin/sh
[ "$1" = --help ] && { for f in %s; do echo "  $f N"; done; exit 0; }
echo %s
' \
      "$flags" "$(git -C "$(dirname "$2")" rev-parse HEAD)" >"$2/bin/$b"; chmod +x "$2/bin/$b"
  done
fi
exit 0
STUB
upd _regen >/dev/null
mkdir -p "$sb/data/halo/bin"; printf '#!/bin/sh
echo old
' >"$sb/data/halo/bin/llama-server"; chmod +x "$sb/data/halo/bin/llama-server"
out=$(upd update); rc=$?
expect "a build missing a flag the config uses is refused" "$rc" "1"
check "and says which" grep -q -- "does not accept: --flash-attn" <<<"$out"
expect "the old llama-server is kept" "$("$sb/data/halo/bin/llama-server")" "old"
echo full >"$src/f" && git -C "$src" commit -qam full
upd update >/dev/null; rc=$?
expect "a complete build is installed" "$rc" "0"
expect "the new llama-server is in place" "$("$sb/data/halo/bin/llama-server")" "$(git -C "$src" rev-parse HEAD)"
expect "and recorded" "$(jq -r '."llama.cpp".commit' "$sb/data/halo/upstream.installed.json")" "$(git -C "$src" rev-parse HEAD)"
check "in its own file, not over the pins (installed, both live in one directory)" test ! -e "$sb/data/halo/upstream.lock.json"
# llama-swap: a download that does not match its published sha256 is refused.
printf '{"tag_name":"v999","assets":[{"browser_download_url":"file://%s","digest":"sha256:%s"}]}' \
  "$sb/llama-swap_999_linux_amd64.tar.gz" "$(printf 0%.0s $(seq 64))" >"$sb/release-bad.json"
printf '#!/bin/sh
echo "version: v1 (old)"
' >"$sb/data/halo/bin/llama-swap"; chmod +x "$sb/data/halo/bin/llama-swap"
env -i PATH="$sb/fakebin:$PATH" HOME="$sb/home" XDG_CONFIG_HOME="$sb/cfg" XDG_DATA_HOME="$sb/data" \
  HALO_GTT_GIB=112 HALO_THREADS=2 HALO_PORT=18999 HALO_LLAMA_CPP_REPO="file://$src" HALO_LLAMA_CPP_UPSTREAM= \
  HALO_LLAMA_SWAP_API="file://$sb/release-bad.json" bash "$halo" update >/dev/null 2>"$sb/stderr" </dev/null; rc=$?
expect "a llama-swap with the wrong sha256 is refused" "$rc" "1"
check "and says so" grep -q "does not match its published sha256" "$sb/stderr"
expect "the old llama-swap is kept" "$("$sb/data/halo/bin/llama-swap" -version)" "version: v1 (old)"
# A matching sha256 installs; a llama-swap that rejects the config does not.
printf '{"tag_name":"v999","assets":[{"browser_download_url":"file://%s","digest":"sha256:%s"}]}' \
  "$sb/llama-swap_999_linux_amd64.tar.gz" "$(sha256sum "$sb/llama-swap_999_linux_amd64.tar.gz" | cut -d' ' -f1)" \
  >"$sb/release-good.json"
env -i PATH="$sb/fakebin:$PATH" HOME="$sb/home" XDG_CONFIG_HOME="$sb/cfg" XDG_DATA_HOME="$sb/data" \
  HALO_GTT_GIB=112 HALO_THREADS=2 HALO_PORT=18999 HALO_LLAMA_CPP_REPO="file://$src" HALO_LLAMA_CPP_UPSTREAM= \
  HALO_LLAMA_SWAP_API="file://$sb/release-good.json" bash "$halo" update >/dev/null 2>"$sb/stderr" </dev/null; rc=$?
expect "a verified llama-swap is installed" "$rc" "0"
expect "it is the new one" "$("$sb/data/halo/bin/llama-swap" -version)" "version: v999 (x)"
mkdir -p "$sb/rel2" && printf '#!/bin/sh
[ "$1" = -h ] && { echo "  -validate"; exit 0; }
[ "$1" = -validate ] && { echo "unknown key: models"; exit 1; }
echo "version: v1000 (y)"
' \
  >"$sb/rel2/llama-swap" && chmod +x "$sb/rel2/llama-swap"
tar -czf "$sb/llama-swap_1000_linux_amd64.tar.gz" -C "$sb/rel2" llama-swap
printf '{"tag_name":"v1000","assets":[{"browser_download_url":"file://%s"}]}' "$sb/llama-swap_1000_linux_amd64.tar.gz" >"$sb/release-strict.json"
env -i PATH="$sb/fakebin:$PATH" HOME="$sb/home" XDG_CONFIG_HOME="$sb/cfg" XDG_DATA_HOME="$sb/data" \
  HALO_GTT_GIB=112 HALO_THREADS=2 HALO_PORT=18999 HALO_LLAMA_CPP_REPO="file://$src" HALO_LLAMA_CPP_UPSTREAM= \
  HALO_LLAMA_SWAP_API="file://$sb/release-strict.json" bash "$halo" update 2>"$sb/stderr" </dev/null >"$sb/out"; rc=$?
expect "a llama-swap that rejects the config is refused" "$rc" "1"
check "with its reason" grep -q "unknown key: models" "$sb/out"
expect "and the working one stays" "$("$sb/data/halo/bin/llama-swap" -version)" "version: v999 (x)"
out=$(upd --json doctor)
check "doctor checks the flags" jq -e 'select(.ev == "ok") | select(.msg | test("accepts every flag"))' <<<"$out"

echo "atomic router config"
stage "$SHARED" coder/q.gguf
resolve qwen3.6-35b q.gguf
run _regen >/dev/null
before=$(cat "$sb/cfg/halo/llama-swap.yaml")
HALO_TEST_ENV="HALO_CACHE_RAM=bogus" run _regen >/dev/null; rc=$?
expect "a bad setting fails the rewrite" "$rc" "1"
expect "the previous config is untouched" "$(cat "$sb/cfg/halo/llama-swap.yaml")" "$before"
check "no temp file is left behind" bash -c "! ls '$sb/cfg/halo'/.llama-swap.* 2>/dev/null"
expect "config mode follows the umask" "$(stat -c %a "$sb/cfg/halo/llama-swap.yaml")" "$(printf '%o' $(( 0666 & ~0$(umask) )))"

finish
