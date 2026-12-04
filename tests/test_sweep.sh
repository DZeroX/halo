#!/usr/bin/env bash
# Nearly every halo command and subcommand, run for real on this machine.
#
#   HALO_E2E=1 bash tests/test_sweep.sh
#
# Opt-in: it loads real models on the GPU, benchmarks for a few minutes, does
# a full 'halo setup' (a llama.cpp build), and makes Hub requests. It runs in a
# sandbox under $HALO_SWEEP_DIR (default ~/.cache/halo-sweep) with its own
# llama-swap on a free port. Your binaries and weights are hard-linked in, so
# nothing is downloaded twice and nothing of yours can be deleted; your
# config, service and other programs' files are never touched (halo runs under
# env -i, without your session's systemd connection).
set -uo pipefail
[ "${HALO_E2E:-0}" = "1" ] || { echo "skipped: set HALO_E2E=1 to run (real models, a build, a few GB of RAM)"; exit 0; }

here="$(cd "$(dirname "$0")" && pwd)"
# The model the slots default to, whose weights you have.
main=$(jq -r '.slots.coder.default' "$(cd "$here/.." && pwd)/models.json")
repo="$(dirname "$here")"
halo="$repo/halo"
real="$HOME/.local/share/halo"
root="${HALO_SWEEP_DIR:-$HOME/.cache/halo-sweep}"
cfg="$root/cfg/halo" data="$root/data/halo" home="$root/home"
pass=0 fail=0
failures=()
swap_pid=""

for b in llama-server llama-bench llama-swap; do
  [ -x "$real/bin/$b" ] || { echo "needs a built $b in $real/bin (run: halo setup)"; exit 1; }
done
[ -x "$real/venv/bin/hf" ] || { echo "needs the Hugging Face CLI (halo setup --with-hf)"; exit 1; }

port=$(python3 -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1])')
# Model processes start their ports here, away from a router you may be running (5800+).
upstream=$(( 20000 + RANDOM % 20000 ))
cleanup() { [ -z "$swap_pid" ] || { kill "$swap_pid" 2>/dev/null; wait "$swap_pid" 2>/dev/null; }; }
trap cleanup EXIT

h() {
  env -i PATH="$PATH" HOME="$home" XDG_CONFIG_HOME="$root/cfg" XDG_DATA_HOME="$root/data" \
    HALO_PORT="$port" HALO_UPSTREAM_PORT="$upstream" HALO_CTX_HEAVY=16384 HALO_CTX_FAST=16384 HALO_IDLE_TTL=300 TERM=xterm \
    ${SWEEP_ENV:-} bash "$halo" "$@"
}
# step <name> <expected-rc> <command...>: run it, keep the output in $out
step() {
  local name="$1" want="$2"; shift 2
  out=$("$@" 2>&1 </dev/null); local rc=$?
  if [ "$rc" = "$want" ]; then
    pass=$((pass + 1)); printf '  PASS  %s\n' "$name"
  else
    fail=$((fail + 1)); failures+=("$name")
    printf '  FAIL  %s (rc %s, want %s)\n' "$name" "$rc" "$want"
    printf '%s\n' "$out" | tail -n 6 | sed 's/^/          /'
  fi
}
# expect <name> <command...>: passes when the command succeeds (for checks on $out)
expect() {
  local name="$1"; shift
  if "$@" >/dev/null 2>&1; then pass=$((pass + 1)); printf '  PASS  %s\n' "$name"
  else fail=$((fail + 1)); failures+=("$name"); printf '  FAIL  %s\n' "$name"; fi
}
jqe() { jq -e "$1" >/dev/null 2>&1 <<<"$out"; }
has() { grep -q -- "$1" <<<"$out"; }

echo "Sandbox at $root (port $port)"
# Only ever delete a directory this test created (it leaves a marker).
if [ -e "$root" ] && [ ! -f "$root/.halo-test-sandbox" ]; then
  echo "refusing to use $root: it exists and was not created by this test"; exit 1
fi
rm -rf "$root"
mkdir -p "$cfg" "$data" "$home" && touch "$root/.halo-test-sandbox"
cp "$repo/models.json" "$cfg/models.json"
[ -f "$HOME/.config/halo/slots.conf" ] && cp "$HOME/.config/halo/slots.conf" "$cfg/slots.conf"
[ -f "$HOME/.config/halo/resolved.json" ] && cp "$HOME/.config/halo/resolved.json" "$cfg/resolved.json"
[ -f "$HOME/.config/halo/models.user.json" ] && cp "$HOME/.config/halo/models.user.json" "$cfg/models.user.json"
# Hard links: same files, no copies; deleting a link never deletes your data.
cp -al "$real/bin" "$data/bin"
cp -al "$real/models" "$data/models"
mkdir -p "$data/venv/bin" && ln -s "$real/venv/bin/hf" "$data/venv/bin/hf"

echo "== Information"
version=$(sed -n 's/^VERSION = "\(.*\)"$/\1/p' "$repo/src/halo/__init__.py")
step "version" 0 h version; expect "version says $version" has "halo $version"
# The sandbox has no llama.cpp source tree of its own, so no commit to report.
step "version --json" 0 h version --json; expect "  with the version" jqe ".version == \"$version\""
step "help" 0 h help
topics="setup doctor tune update config start stop restart status state logs enable disable load unload bench bench-ctx
        telemetry top monitor history guard gui opencode-config ask apikey expose export mcp slots profile plan version help
        uninstall json usage completions"
for t in $topics; do step "help $t" 0 h help "$t"; done
for m in list options select search info readme add forget refresh quants upgrades discover pull spec flags rm disk clean; do
  step "help models $m" 0 h help models "$m"
done
step "<command> --help" 0 h bench --help
step "unknown command exits 2" 2 h frobnicate
step "doctor" 0 h doctor; expect "  doctor checks the stack" has "llama-swap"
step "doctor --json" 0 h doctor --json; last=$(tail -n1 <<<"$out"); expect "  as events ending in done" jq -e '.ev == "done"' <<<"$last"
step "tune" 0 h tune; step "tune --json" 0 h tune --json; expect "  items" jqe '.items | length >= 5'
step "state --json" 0 h state --json; expect "  state has paths" jqe '.paths.config_dir'
step "status" 0 h status; step "status --json" 0 h status --json
step "plan" 0 h plan; step "plan --json" 0 h plan --json; expect "  plan has KV" jqe '.keys[0].kv > 0'
step "plan --ctx" 0 h plan --ctx 65536 --json
step "config --show" 0 h config --show; step "config --show --json" 0 h config --show --json
step "config --schema --json" 0 h config --schema --json
step "telemetry" 0 h telemetry; step "telemetry --json" 0 h telemetry --json; expect "  gpu reading" jqe '.gpu.gtt_total > 0'
step "telemetry --watch" 124 timeout 4 env -i PATH="$PATH" HOME="$home" XDG_CONFIG_HOME="$root/cfg" XDG_DATA_HOME="$root/data" bash "$halo" telemetry --watch 1
expect "  watch printed readings" test "$(grep -c '^GPU' <<<"$out")" -ge 2
step "top (in a terminal; runs until stopped)" 124 timeout 5 script -qec "env -i PATH=$PATH HOME=$home XDG_CONFIG_HOME=$root/cfg XDG_DATA_HOME=$root/data HALO_PORT=$port TERM=xterm bash $halo top 1" /dev/null
expect "  top drew a screen" has "halo top"
step "top refuses without a terminal" 1 h top
step "history" 0 h history; step "history --json" 0 h history --json
step "monitor status" 0 h monitor status; step "monitor status --json" 0 h monitor status --json
step "bench history" 0 h bench history
step "update --check" 0 h update --check --json; expect "  sees GitHub" jqe '.llama_cpp.remote != null'
step "logs --no-follow" 0 h logs 5 --no-follow
step "logs --json --no-follow" 0 h logs 5 --no-follow --json
step "usage without a router" 1 h usage
for sh in fish bash zsh; do
  step "completions $sh" 0 h completions "$sh"; printf '%s\n' "$out" >"$root/halo.$sh"
done
expect "  fish parses it" fish --no-execute "$root/halo.fish"
expect "  bash parses it" bash -n "$root/halo.bash"
expect "  zsh parses it" zsh -n "$root/halo.zsh"
step "tab completion: commands" 0 h _complete words ""; expect "  lists usage" has '^usage$'
step "tab completion: spec modes" 0 h _complete words models spec coder ""; expect "  lists ngram-map-k" has '^ngram-map-k$'
step "tab completion: slots" 0 h _complete words models pull ""; expect "  lists coder and all" bash -c "grep -qx coder <<<\"\$1\" && grep -qx all <<<\"\$1\"" _ "$out"

echo "== Models"
step "models list" 0 h models list; step "models list --json" 0 h models list --json
step "models options" 0 h models options; step "models options --json" 0 h models options --json
step "models disk" 0 h models disk; step "models disk --json" 0 h models disk --json
step "models info" 0 h models info unsloth/Qwen3.6-35B-A3B-GGUF --json; expect "  info has quants" jqe '.quants | length > 3'
step "models readme" 0 h models readme unsloth/Qwen3.6-35B-A3B-GGUF --json; expect "  readme" jqe '.markdown | length > 100'
step "models quants" 0 h models quants coder; step "models quants --json" 0 h models quants coder --json
step "models discover" 0 h models discover qwen3-coder --json; expect "  found repos" jqe '.repos | length > 0'
step "models search" 0 h models search devstral --json; expect "  search details" jqe '[.repos[].info] | map(select(. != null)) | length > 0'
step "models search (text, no terminal)" 0 h models search devstral
step "models upgrades" 0 h models upgrades --json
step "models select menu (keep all)" 0 bash -c "printf '\n\n\n' | env -i PATH='$PATH' HOME='$home' XDG_CONFIG_HOME='$root/cfg' XDG_DATA_HOME='$root/data' bash '$halo' models select"
step "models select --set" 0 h models select --set fast=$main
step "models select <slot> <id>" 0 h models select reason $main
step "models refresh" 0 h models refresh coder
step "models add" 0 h models add fast unsloth/Qwen3-0.6B-GGUF sweep-small
step "models add: duplicate id" 1 h models add fast unsloth/Qwen3-0.6B-GGUF sweep-small
step "models forget" 0 h models forget sweep-small
step "models forget: shipped model refused" 1 h models forget $main
step "models spec (list)" 0 h models spec
step "models spec set" 0 h models spec coder ngram-mod
step "models spec back to auto" 0 h models spec coder auto
step "models flags (show)" 0 h models flags $main
step "models flags set" 0 h models flags $main --set cache_type_k=q8_0
step "models flags unset" 0 h models flags $main --unset cache_type_k
step "models pull (already here)" 0 h models pull coder
step "models clean --dry-run" 0 h models clean --dry-run --json
step "models rm --dry-run" 0 h models rm coder --dry-run
step "models rm without --yes" 3 h models rm coder

echo "== Settings, slots, profiles"
step "config --set" 0 h config --set HALO_UBATCH=1024
step "config --unset" 0 h config --unset HALO_UBATCH
step "config --set invalid" 2 h config --set HALO_PORT=0
step "config (guided, keep everything)" 0 bash -c "printf '\n\n\n\n\n\n\n\n\n' | env -i PATH='$PATH' HOME='$home' XDG_CONFIG_HOME='$root/cfg' XDG_DATA_HOME='$root/data' bash '$halo' config"
step "config --edit" 0 env -i PATH="$PATH" HOME="$home" XDG_CONFIG_HOME="$root/cfg" XDG_DATA_HOME="$root/data" EDITOR=true bash "$halo" config --edit
step "slots" 0 h slots; step "slots --json" 0 h slots --json
step "slots add" 0 h slots add sweepembed --kind embedding
step "slots rm" 0 h slots rm sweepembed --yes
step "profile save" 0 h profile save sweep --note "sweep"
step "profile list" 0 h profile list; step "profile show" 0 h profile show sweep
step "profile load (identical)" 0 h profile load sweep
step "profile export" 0 h profile export sweep "$root/sweep.tgz"
step "profile import" 0 h profile import "$root/sweep.tgz" sweep2
step "profile rm" 0 h profile rm sweep2 --yes
step "opencode-config" 0 h opencode-config
for t in opencode aider continue openwebui litellm env fish mcp codex qwen-code claude-code; do
  step "export $t" 0 h export "$t" --json
done
step "export codex --write" 0 h export codex --write --yes
expect "  a valid TOML file" python3 -c "import sys, tomllib; d = tomllib.load(open(sys.argv[1], 'rb')); assert 'halo' in str(d)" "$home/.codex/config.toml"
step "export qwen-code --write" 0 h export qwen-code --write --yes
expect "  a valid JSON file with the slots" python3 -c "import json, sys; d = json.load(open(sys.argv[1])); assert 'coder' in json.dumps(d)" "$home/.qwen/settings.json"
step "export claude-code --write" 0 h export claude-code --write --yes
expect "  the ANTHROPIC_* file" grep -q '^export ANTHROPIC_BASE_URL=http://127.0.0.1:' "$cfg/claude-code.env"
step "export fish --write" 0 h export fish --write --yes
expect "  fish file in the sandbox home" test -f "$home/.config/fish/conf.d/halo.fish"
step "mcp --print-config" 0 h mcp --print-config
step "gui --install-desktop" 0 env -i PATH="$PATH" HOME="$home" XDG_CONFIG_HOME="$root/cfg" XDG_DATA_HOME="$root/data" bash "$halo" gui --install-desktop
expect "  menu entry has no actions (Plasma lists them in search)" bash -c '! grep -q "^Actions=" "$1"' _ "$root/data/applications/halo.desktop"
step "gui --quit (nothing running)" 0 env -i PATH="$PATH" HOME="$home" XDG_CONFIG_HOME="$root/cfg" XDG_DATA_HOME="$root/data" QT_QPA_PLATFORM=offscreen bash "$halo" gui --quit
step "gui --autostart on" 0 env -i PATH="$PATH" HOME="$home" XDG_CONFIG_HOME="$root/cfg" XDG_DATA_HOME="$root/data" bash "$halo" gui --autostart on
step "gui --autostart off" 0 env -i PATH="$PATH" HOME="$home" XDG_CONFIG_HOME="$root/cfg" XDG_DATA_HOME="$root/data" bash "$halo" gui --autostart off
step "gui starts (headless)" 124 timeout 6 env -i PATH="$PATH" HOME="$home" XDG_CONFIG_HOME="$root/cfg" XDG_DATA_HOME="$root/data" QT_QPA_PLATFORM=offscreen bash "$halo" gui

echo "== Benchmarks (real, a few minutes)"
step "bench" 0 h bench coder --json; expect "  bench rows" has '"bench_row"'
step "bench-ctx" 0 h bench-ctx coder 4096 --json; expect "  ctx row" has '"ctx_row"'
step "bench history has them" 0 h bench history --json; expect "  two kinds" jqe '[.runs[].kind] | unique | length == 2'
step "bench sweep --apply" 0 h bench sweep coder --apply --json
expect "  six combinations measured" bash -c "grep '\"ev\":\"sweep\"' <<<\"\$1\" | jq -e '.results | length == 6'" _ "$out"
step "  and the best stored as flags" 0 h models flags "$main" --json
expect "  ubatch and KV cache type set" jqe '(.overrides.ubatch // .flags.ubatch // empty) and (.overrides.cache_type_k // .flags.cache_type_k // empty)'
step "flags back to the catalog's" 0 h models flags "$main" --unset ubatch --unset cache_type_k --unset cache_type_v

echo "== The router, with an API key"
step "apikey new" 0 h apikey new sweep --json
key=$(h apikey show sweep)
step "apikey list" 0 h apikey list; step "expose (show)" 0 h expose
# Vision on, so the chat model is served with its downloaded projector.
step "config --set HALO_VISION=1" 0 h config --set HALO_VISION=1
expect "  the router config passes --mmproj" grep -q -- '--mmproj' "$cfg/llama-swap.yaml"
# A 64x64 solid red PNG, made with the standard library.
python3 - "$root/red.png" <<'PY'
import struct, sys, zlib
w = h = 64
raw = b"".join(b"\x00" + b"\xff\x00\x00" * w for _ in range(h))
def chunk(t, d): return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d))
open(sys.argv[1], "wb").write(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
                              + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))
PY
( set -a; . "$cfg/apikeys.env"; set +a
  exec "$data/bin/llama-swap" --config "$cfg/llama-swap.yaml" --listen "127.0.0.1:$port" ) >"$root/swap.log" 2>&1 &
swap_pid=$!
for _ in $(seq 50); do curl -s -o /dev/null "http://127.0.0.1:$port/health" && break; sleep 0.2; done
step "load" 0 h load coder
step "status sees it loaded" 0 h status --json; expect "  loaded" jqe '[.running.running[] | select(.state == "ready")] | length > 0'
step "ask" 0 h ask fast "Reply with exactly the word: pong" --max-tokens 400; expect "  answered" grep -qi pong <<<"$out"
step "ask --json" 0 h ask coder "Say hi" --max-tokens 300 --json; expect "  with usage" jqe '.usage.completion_tokens > 0'
step "ask from stdin" 0 bash -c "echo 'Reply with exactly: pong' | env -i PATH='$PATH' HOME='$home' XDG_CONFIG_HOME='$root/cfg' XDG_DATA_HOME='$root/data' HALO_PORT=$port bash '$halo' ask fast --max-tokens 300"
step "mcp ask_slot" 0 bash -c "printf '%s\n' '{\"jsonrpc\":\"2.0\",\"id\":1,\"method\":\"tools/call\",\"params\":{\"name\":\"ask_slot\",\"arguments\":{\"slot\":\"fast\",\"prompt\":\"Reply with exactly: pong\",\"max_tokens\":300}}}' | env -i PATH='$PATH' HOME='$home' XDG_CONFIG_HOME='$root/cfg' XDG_DATA_HOME='$root/data' HALO_PORT=$port bash '$halo' mcp"
expect "  mcp answer" grep -qi pong <<<"$out"
step "mcp resource halo://state" 0 bash -c "printf '%s\n' '{\"jsonrpc\":\"2.0\",\"id\":1,\"method\":\"resources/read\",\"params\":{\"uri\":\"halo://state\"}}' | env -i PATH='$PATH' HOME='$home' XDG_CONFIG_HOME='$root/cfg' XDG_DATA_HOME='$root/data' HALO_PORT=$port bash '$halo' mcp"
expect "  returns the state" jqe '.result.contents[0].text | fromjson | .paths.config_dir'
step "ask --image" 0 h ask coder "What single colour fills this image? Answer with one word." --image "$root/red.png" --max-tokens 600
expect "  sees red" grep -qi red <<<"$out"
step "Anthropic API (what the claude-code export uses)" 0 curl -sf --max-time 300 -H "Authorization: Bearer $key" \
  -H 'Content-Type: application/json' -H 'anthropic-version: 2023-06-01' \
  -d '{"model":"fast","max_tokens":400,"messages":[{"role":"user","content":"Reply with exactly the word: pong"}]}' \
  "http://127.0.0.1:$port/v1/messages"
expect "  answers in Anthropic's format" jqe '[.content[] | select(.type == "text") | .text] | join("") | test("pong"; "i")'
step "usage" 0 h usage; expect "  a table" has 'REQUESTS'
step "usage --json" 0 h usage --json; expect "  requests and tokens counted" jqe '[.models[] | select(.requests > 0 and .output_tokens > 0)] | length > 0'
if [ -x "$data/bin/sd-server" ] && h models list --json | jq -e '.slots[] | select(.kind == "image" and .status == "downloaded")' >/dev/null; then
  islot=$(h models list --json | jq -r '[.slots[] | select(.kind == "image")][0].slot')
  step "image generation" 0 curl -sf --max-time 600 -H "Authorization: Bearer $key" -H 'Content-Type: application/json' \
    -d "{\"model\":\"$islot\",\"prompt\":\"a red apple\",\"size\":\"512x512\",\"response_format\":\"b64_json\"}" \
    "http://127.0.0.1:$port/v1/images/generations"
  expect "  returns an image" jqe '.data[0].b64_json | length > 1000'
fi
step "guard --once (nothing to do)" 0 h guard --once
step "bench refuses a loaded model" 1 h bench coder
step "unload one" 0 h unload coder
step "unload all" 0 h unload all
step "apikey revoke" 0 h apikey revoke sweep --yes
cleanup; swap_pid=""

echo "== A full 'halo setup' (builds llama.cpp from your checkout, ~5-10 min)"
step "setup" 0 env -i PATH="$PATH" HOME="$home" XDG_CONFIG_HOME="$root/cfg2" XDG_DATA_HOME="$root/data2" \
  HALO_LLAMA_CPP_REPO="file://$real/llama.cpp" HALO_THREADS="$(nproc)" bash "$halo" setup
expect "  built llama-server" test -x "$root/data2/halo/bin/llama-server"
expect "  wrote the unit" test -f "$root/cfg2/systemd/user/halo-swap.service"
expect "  installed the catalog" test -f "$root/cfg2/halo/models.json"

echo
echo "passed=$pass failed=$fail"
[ ${#failures[@]} -eq 0 ] || printf 'failed: %s\n' "${failures[@]}"
[ "$fail" -eq 0 ] && rm -rf "$root"
[ "$fail" -eq 0 ]
