#!/usr/bin/env bash
# Golden tests for the llama-swap config halo generates.
#
# Each case builds a throwaway config and data directory with stub weights,
# runs halo against it, and compares the generated llama-swap.yaml with
# tests/golden/<case>.yaml. Nothing outside the sandbox is read or written:
# halo runs under `env -i`, so your own config.env cannot leak in.
#
#   bash tests/test_config.sh            run every case
#   bash tests/test_config.sh --update   rewrite the golden files
#   HALO_BIN=/path/to/halo bash tests/test_config.sh   test another copy
set -uo pipefail

here="$(cd "$(dirname "$0")" && pwd)"
repo="$(dirname "$here")"
halo="${HALO_BIN:-$repo/halo}"
golden="$here/golden"
update=0
[ "${1:-}" = "--update" ] && update=1

sb=$(mktemp -d)
trap 'rm -rf "$sb"' EXIT
pass=0 fail=0

# stage <slots.conf body> <file>...   (files relative to the models dir)
stage() {
  rm -rf "${sb:?}/cfg" "${sb:?}/data" "${sb:?}/home"
  mkdir -p "$sb/cfg/halo" "$sb/data/halo/models" "$sb/home"
  cp "$repo/models.json" "$sb/cfg/halo/models.json"
  printf '%s\n' "$1" >"$sb/cfg/halo/slots.conf"
  shift
  local f
  for f in "$@"; do
    mkdir -p "$(dirname "$sb/data/halo/models/$f")"
    : >"$sb/data/halo/models/$f"
  done
}

# render [VAR=value ...] -> generated config on stdout, sandbox path as SB.
# HALO_PRELOAD=1 so the golden files keep their startup hook; the case
# "no-preload" covers the default.
render() {
  env -i PATH="$PATH" HOME="$sb/home" \
      XDG_CONFIG_HOME="$sb/cfg" XDG_DATA_HOME="$sb/data" \
      HALO_GTT_GIB=112 HALO_PORT=18999 HALO_THREADS=16 HALO_PRELOAD=1 EDITOR=true "$@" \
      bash "$halo" config --edit >/dev/null 2>"$sb/stderr" || return 1
  sed "s#$sb#SB#g" "$sb/cfg/halo/llama-swap.yaml"
}

check() {
  local name="$1" out="$2"
  if [ "$update" -eq 1 ]; then
    printf '%s\n' "$out" >"$golden/$name.yaml"
    echo "  UPDATED $name"
    return
  fi
  if diff -u "$golden/$name.yaml" <(printf '%s\n' "$out") >"$sb/diff"; then
    echo "  PASS  $name"; pass=$(( pass + 1 ))
  else
    echo "  FAIL  $name"; sed 's/^/        /' "$sb/diff"; fail=$(( fail + 1 ))
  fi
}

mkdir -p "$golden"

SHARED=$'SLOT_coder="qwen3.6-35b"\nSLOT_fast="qwen3.6-35b"\nSLOT_reason="qwen3.6-35b"'

# One model per slot, none with profiles: the layout every earlier release
# generated. Its golden file was produced by the pre-change script, so this
# case proves existing configs come out byte-identical.
stage $'SLOT_coder="qwen3-coder-next"\nSLOT_fast="glm-4.7-flash"\nSLOT_reason="gpt-oss-120b"' \
  coder/c.gguf fast/f.gguf reason/r.gguf
# Headers the memory plan can size the KV cache from: both chat models preload.
python3 "$here/fixtures/gguf_stub.py" "$sb"/data/halo/models/{coder/c,fast/f,reason/r}.gguf
check legacy-distinct "$(render)"

# Every slot on one model: one process, preloaded, slot names as profiles.
stage "$SHARED" coder/q.gguf
check shared-all "$(render HALO_UBATCH=1024 HALO_CACHE_RAM=32768)"

# HALO_PRELOAD off (the default): the same config, with no startup hook.
stage "$SHARED" coder/q.gguf
got=$(render HALO_UBATCH=1024 HALO_CACHE_RAM=32768 HALO_PRELOAD=0)
if [ "$got" = "$(sed '/^hooks:/,$d' "$golden/shared-all.yaml")" ]; then
  echo "  PASS  no-preload: shared-all without its hook"; pass=$(( pass + 1 ))
else
  echo "  FAIL  no-preload: shared-all without its hook"; fail=$(( fail + 1 ))
fi

# Profiles disabled: still one process, slot names become plain aliases.
stage "$SHARED" coder/q.gguf
check shared-no-profiles "$(render HALO_SLOT_PARAMS=0 HALO_MTP=0)"

# Two slots share, one stands alone: the lone slot keeps the classic block,
# and both are preloaded (the shared one in the fast group, the lone one in
# the heavy group).
stage $'SLOT_coder="qwen3.6-35b"\nSLOT_fast="qwen3.6-35b"\nSLOT_reason="gpt-oss-120b"' \
  coder/q.gguf reason/r.gguf
python3 "$here/fixtures/gguf_stub.py" "$sb"/data/halo/models/{coder/q,reason/r}.gguf
check shared-mixed "$(render)"

# The same without GGUF headers: the plan cannot size the KV caches, so it
# cannot show that both fit, and only the first loads at boot.
stage $'SLOT_coder="qwen3.6-35b"\nSLOT_fast="qwen3.6-35b"\nSLOT_reason="gpt-oss-120b"' \
  coder/q.gguf reason/r.gguf
got=$(render | sed -n '/^    preload:/,$p' | sed -n 's/^      - "\(.*\)"$/\1/p' | paste -sd' ')
if [ "$got" = "qwen3.6-35b" ]; then
  echo "  PASS  unknown KV cache: one preload"; pass=$(( pass + 1 ))
else
  echo "  FAIL  unknown KV cache: one preload: got [$got]"; fail=$(( fail + 1 ))
fi

# A single slot on a model with profiles is served under the model id, so
# its profile still applies. Different contexts: the shared entry takes the
# largest one its slots ask for.
stage $'SLOT_coder="qwen3.6-35b"\nSLOT_fast="none-fast"\nSLOT_reason="none"' coder/q.gguf
check single-with-profile "$(render HALO_CTX_HEAVY=131072 HALO_CTX_FAST=65536)"
stage $'SLOT_coder="none-coder"\nSLOT_fast="qwen3.6-35b"\nSLOT_reason="qwen3.6-35b"' reason/q.gguf fast/q.gguf
check shared-max-context "$(render HALO_CTX_HEAVY=262144 HALO_CTX_FAST=65536)"

# Speculative-decoding sidecars are never served as the model.
stage "$SHARED" coder/MTP/mtp-q.gguf coder/dspark-q.gguf coder/q.gguf
check sidecars-ignored "$(render)"

# A non-owner slot's leftover of another model must not be served under the
# shared model's name: with nothing in the owner directory, nothing is ready.
stage "$SHARED" fast/some-other-model.gguf
check non-owner-leftover "$(render)"

# Invalid numbers fail loudly instead of writing a broken config.
stage "$SHARED" coder/q.gguf
for bad in HALO_CACHE_RAM=lots HALO_UBATCH=big; do
  if render "$bad" >/dev/null; then
    echo "  FAIL  rejects $bad"; fail=$(( fail + 1 ))
  elif grep -q "must be" "$sb/stderr"; then
    echo "  PASS  rejects $bad"; pass=$(( pass + 1 ))
  else
    echo "  FAIL  rejects $bad (no message)"; fail=$(( fail + 1 ))
  fi
done

# --- models clean: which files it would delete -----------------------------
# resolve <id> <file>...   add the model's files to resolved.json
resolve() {
  local id="$1" r="$sb/cfg/halo/resolved.json"; shift
  [ -f "$r" ] || echo '{}' >"$r"
  printf '%s\n' "$@" | jq -R . | jq -s --arg id "$id" --slurpfile cur "$r" \
    '$cur[0] + {($id): {quant: "UD-Q5_K_XL", bytes: 1, files: .}}' >"$r.new" && mv "$r.new" "$r"
}
# run_halo <args...> -> halo's combined output, in the sandbox
run_halo() {
  env -i PATH="$PATH" HOME="$sb/home" XDG_CONFIG_HOME="$sb/cfg" XDG_DATA_HOME="$sb/data" \
      HALO_GTT_GIB=112 HALO_PORT=18999 HALO_THREADS=16 ${HALO_TEST_ENV:-} bash "$halo" "$@" 2>&1
}
# doomed -> sorted paths `clean --dry-run` would remove, relative to models/
doomed() {
  env -i PATH="$PATH" HOME="$sb/home" XDG_CONFIG_HOME="$sb/cfg" XDG_DATA_HOME="$sb/data" \
      HALO_GTT_GIB=112 HALO_PORT=18999 bash "$halo" models clean --dry-run 2>/dev/null \
    | awk '$1 ~ /^[0-9.]+[BKMG]$/ && NF == 2 { print $2 }' | LC_ALL=C sort | tr '\n' ' '
}
expect() {
  local name="$1" got="$2" want="$3"
  if [ "$got" = "$want" ]; then
    echo "  PASS  $name"; pass=$(( pass + 1 ))
  else
    echo "  FAIL  $name: got [$got], want [$want]"; fail=$(( fail + 1 ))
  fi
}
stub_sizes() { local f; for f in "$@"; do printf 'x' >"$sb/data/halo/models/$f"; done; }

[ "$update" -eq 1 ] && exit 0

# The resolved copy sits in a sharing slot's directory while the owner holds a
# stale quant. The served copy must survive; only the stale one goes.
stage "$SHARED" coder/Q-UD-Q4_K_XL.gguf fast/Q-UD-Q5_K_XL.gguf
stub_sizes coder/Q-UD-Q4_K_XL.gguf fast/Q-UD-Q5_K_XL.gguf
resolve qwen3.6-35b Q-UD-Q5_K_XL.gguf
expect "clean keeps the served copy" "$(doomed)" "coder/Q-UD-Q4_K_XL.gguf "
out=$(render)
case "$out" in
  *"models/fast/Q-UD-Q5_K_XL.gguf"*) echo "  PASS  resolved copy in a sharer is served"; pass=$(( pass + 1 )) ;;
  *) echo "  FAIL  resolved copy in a sharer is served"; fail=$(( fail + 1 )) ;;
esac

# Owner holds the resolved copy: redundant copies in sharing slots and other
# models' leftovers go, the owner's copy stays.
stage "$SHARED" coder/Q-UD-Q5_K_XL.gguf fast/Q-UD-Q5_K_XL.gguf reason/Old-Model.gguf
stub_sizes coder/Q-UD-Q5_K_XL.gguf fast/Q-UD-Q5_K_XL.gguf reason/Old-Model.gguf
resolve qwen3.6-35b Q-UD-Q5_K_XL.gguf
expect "clean drops redundant copies" "$(doomed)" "fast/Q-UD-Q5_K_XL.gguf reason/Old-Model.gguf "

# Only one copy exists and it is in a sharer: nothing of it is deleted.
stage "$SHARED" reason/Q-UD-Q5_K_XL.gguf
stub_sizes reason/Q-UD-Q5_K_XL.gguf
resolve qwen3.6-35b Q-UD-Q5_K_XL.gguf
expect "clean never deletes the only copy" "$(doomed)" ""

# The slot holding a shared copy switches to another model. The remaining
# sharers keep being served from that copy, and clean leaves it alone.
stage $'SLOT_coder="qwen3-coder-next"\nSLOT_fast="qwen3.6-35b"\nSLOT_reason="qwen3.6-35b"' coder/Q-UD-Q5_K_XL.gguf
stub_sizes coder/Q-UD-Q5_K_XL.gguf
resolve qwen3.6-35b Q-UD-Q5_K_XL.gguf
resolve qwen3-coder-next CN-UD-Q5_K_XL.gguf
out=$(render)
case "$out" in
  *"models/coder/Q-UD-Q5_K_XL.gguf"*'"fast"'*'"reason"'*) echo "  PASS  sharers keep a copy after its slot switches model"; pass=$(( pass + 1 )) ;;
  *) echo "  FAIL  sharers keep a copy after its slot switches model"; fail=$(( fail + 1 )) ;;
esac
expect "clean keeps a copy still serving other slots" "$(doomed)" ""

# Never refreshed: with no resolved file list there is no way to tell the real
# copy from a leftover, so nothing belonging to that model is deleted.
stage $'SLOT_coder="qwen3.6-35b"\nSLOT_fast="qwen3.6-35b"\nSLOT_reason="none"' coder/Old-GLM.gguf fast/Qwen3.6.gguf
stub_sizes coder/Old-GLM.gguf fast/Qwen3.6.gguf
expect "clean skips an unresolved shared model" "$(doomed)" ""

# models rm warns about every slot actually served from what it deletes,
# wherever the copy lives, and points at the right slot when asked for one
# that holds nothing.
stage "$SHARED" fast/Q-UD-Q5_K_XL.gguf
stub_sizes fast/Q-UD-Q5_K_XL.gguf
resolve qwen3.6-35b Q-UD-Q5_K_XL.gguf
out=$(run_halo models rm reason)
case "$out" in
  *"served from fast"*"halo models rm fast"*) echo "  PASS  rm names the slot holding the copy"; pass=$(( pass + 1 )) ;;
  *) echo "  FAIL  rm names the slot holding the copy: $out"; fail=$(( fail + 1 )) ;;
esac
out=$(run_halo models rm fast --yes)
case "$out" in
  *"also used by: coder reason"*) echo "  PASS  rm warns about every slot it strands"; pass=$(( pass + 1 )) ;;
  *) echo "  FAIL  rm warns about every slot it strands: $out"; fail=$(( fail + 1 )) ;;
esac

# A quant pin set on any sharing slot applies to the shared model, whichever
# slot refresh reaches first; conflicting pins are reported. A stub resolver
# echoes the pin it was given, so no network is involved.
mkdir -p "$sb/bin"
# A copy of the program with the stub resolver beside it, where halo looks.
cp -r "$repo/halo" "$repo/src" "$repo/models.json" "$repo/upstream.lock.json" "$sb/bin/"
cat >"$sb/bin/halo-resolve" <<'STUB'
#!/usr/bin/env bash
[ "$1" = resolve ] || exit 2
printf '%s %s\n' "$2" "${HALO_RESOLVE_INCLUDE:-<none>}" >>"$(dirname "$0")/include.log"
q=$4; [ "$q" = - ] && q=UD-Q5_K_XL
printf 'QUANT\t%s\t1\tbest fit\t3\nFILE\tQ-%s.gguf\n' "$q" "$q"
[ "${HALO_RESOLVE_MTP:-}" = 1 ] && printf 'FILE\tmtp-%s.gguf\nMTP\tmtp-%s.gguf\t2\n' "${HALO_RESOLVE_MTP_QUANT:-Q8_0}" "${HALO_RESOLVE_MTP_QUANT:-Q8_0}"
exit 0
STUB
chmod +x "$sb/bin/halo" "$sb/bin/halo-resolve"
halo_real="$halo"; halo="$sb/bin/halo"
stage "$SHARED"
HALO_TEST_ENV="HALO_QUANT_fast=Q6_K" run_halo models refresh >/dev/null
expect "pin on a later sharing slot applies" "$(jq -r '."qwen3.6-35b".quant' "$sb/cfg/halo/resolved.json")" "Q6_K"
stage "$SHARED"
out=$(HALO_TEST_ENV="HALO_QUANT_coder=Q4_K_M HALO_QUANT_fast=Q6_K" run_halo models refresh)
case "$out" in
  *"HALO_QUANT_coder=Q4_K_M"*"HALO_QUANT_fast=Q6_K"*) echo "  PASS  conflicting pins are reported"; pass=$(( pass + 1 )) ;;
  *) echo "  FAIL  conflicting pins are reported: $out"; fail=$(( fail + 1 )) ;;
esac
# A catalog entry's "include" pattern reaches the resolver; others pass none.
stage $'SLOT_coder="qwen3.6-35b"\nSLOT_fast="none-fast"\nSLOT_reason="qwen3.8-flash-next-abliterated-unsloth"'
rm -f "$sb/bin/include.log"
run_halo models refresh >/dev/null
expect "include pattern passed for its entry" \
  "$(grep -c '^huihui-ai/Huihui-Qwen3.8-Flash-Next-abliterated-v2-GGUF \^unsloth-$' "$sb/bin/include.log")" "1"
expect "no include for an entry without one" \
  "$(grep -c '^unsloth/Qwen3.6-35B-A3B-MTP-GGUF <none>$' "$sb/bin/include.log")" "1"
expect "an entry without a separate head records none" \
  "$(jq -r '."qwen3.6-35b".mtp_file // "none"' "$sb/cfg/halo/resolved.json")" "none"
# An entry whose MTP head ships separately asks for it, with its head quant.
stage $'SLOT_coder="qwen3.6-35b"\nSLOT_fast="none-fast"\nSLOT_reason="qwen3.8-flash-next-abliterated"'
run_halo models refresh >/dev/null
expect "a separate MTP head is recorded, with the catalog's head quant" \
  "$(jq -r '."qwen3.8-flash-next-abliterated".mtp_file' "$sb/cfg/halo/resolved.json")" "mtp-Q4_0.gguf"
expect "the head is a file to download" \
  "$(jq -r '."qwen3.8-flash-next-abliterated".files | index("mtp-Q4_0.gguf") != null' "$sb/cfg/halo/resolved.json")" "true"
halo="$halo_real"

# Every slot's menu lists its current model, even one filed under another
# slot, so select and options show what each slot actually runs.
stage "$SHARED" coder/q.gguf
out=$(printf '\n\n\n' | run_halo models select)
expect "select marks the current model in every slot" "$(grep -c 'qwen3.6-35b.*(current)' <<<"$out")" "3"
out=$(run_halo models options)
expect "options marks the current model in every slot" "$(grep -c '^ \* qwen3.6-35b' <<<"$out")" "3"
# A hand-picked model from another slot still shows as current.
stage $'SLOT_coder="nemotron-3.5-lightning"\nSLOT_fast="none-fast"\nSLOT_reason="none"'
out=$(printf '\n\n\n' | run_halo models select)
expect "select shows a cross-slot pick as current" "$(grep -c 'nemotron-3.5-lightning.*(current)' <<<"$out")" "1"

# config --edit applies what was just saved in the editor.
stage "$SHARED" coder/q.gguf
printf '#!/bin/sh\necho HALO_UBATCH=2048 >>"$1"\n' >"$sb/bin/editor"; chmod +x "$sb/bin/editor"
env -i PATH="$PATH" HOME="$sb/home" XDG_CONFIG_HOME="$sb/cfg" XDG_DATA_HOME="$sb/data" \
    HALO_GTT_GIB=112 HALO_PORT=18999 EDITOR="$sb/bin/editor" bash "$halo" config --edit >/dev/null 2>&1
if grep -q -- '--ubatch-size 2048' "$sb/cfg/halo/llama-swap.yaml"; then
  echo "  PASS  config --edit applies the edited values"; pass=$(( pass + 1 ))
else
  echo "  FAIL  config --edit applies the edited values"; fail=$(( fail + 1 ))
fi

echo
echo "passed=$pass failed=$fail"
[ "$fail" -eq 0 ]
