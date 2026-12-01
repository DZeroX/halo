#!/usr/bin/env bash
# End to end, on real hardware: real downloads, a real llama-swap, real models.
#
#   HALO_E2E=1 bash tests/test_e2e.sh
#
# Opt-in, because it downloads a few GB of small models (cached in
# $HALO_E2E_DIR, default ~/.cache/halo-e2e, so later runs are quick), builds
# whisper.cpp there once, and loads models on the GPU. It never touches your
# own halo config, weights or service: everything runs under its own
# XDG_CONFIG_HOME / XDG_DATA_HOME, with its own llama-swap on a free port.
# Needs an existing 'halo setup' (it reuses your llama-server and llama-swap).
set -uo pipefail
[ "${HALO_E2E:-0}" = "1" ] || { echo "skipped: set HALO_E2E=1 to run (downloads a few GB of small models, uses the GPU)"; exit 0; }

here="$(cd "$(dirname "$0")" && pwd)"
repo="$(dirname "$here")"
halo="${HALO_BIN:-$repo/halo}"
real_bin="$HOME/.local/share/halo/bin"
real_venv="$HOME/.local/share/halo/venv"
root="${HALO_E2E_DIR:-$HOME/.cache/halo-e2e}"
cfg="$root/cfg/halo"
data="$root/data/halo"
pass=0 fail=0
swap_pid=""

for b in llama-server llama-swap; do
  [ -x "$real_bin/$b" ] || { echo "needs a built $b in $real_bin (run: halo setup)"; exit 1; }
done
[ -x "$real_venv/bin/hf" ] || { echo "needs the Hugging Face CLI (halo setup --with-hf)"; exit 1; }

port=$(python3 -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1])')
# Model processes start their ports here, away from a router you may be running (5800+).
upstream=$(( 20000 + RANDOM % 20000 ))
cleanup() { [ -z "$swap_pid" ] || { kill "$swap_pid" 2>/dev/null; wait "$swap_pid" 2>/dev/null; }; }
trap cleanup EXIT

h() {
  env -i PATH="$PATH" HOME="$HOME" XDG_CONFIG_HOME="$root/cfg" XDG_DATA_HOME="$root/data" \
    HALO_PORT="$port" HALO_UPSTREAM_PORT="$upstream" HALO_CTX_HEAVY=8192 HALO_CTX_FAST=8192 HALO_IDLE_TTL=300 \
    bash "$halo" "$@"
}
expect() { if [ "$2" = "$3" ]; then echo "  PASS  $1"; pass=$((pass+1)); else echo "  FAIL  $1: got [$2], want [$3]"; fail=$((fail+1)); fi; }
check() { local n="$1"; shift; if "$@" >/dev/null 2>&1; then echo "  PASS  $n"; pass=$((pass+1)); else echo "  FAIL  $n"; fail=$((fail+1)); fi; }
jqe() { jq -e "$1" >/dev/null 2>&1 <<<"$2"; }
url() { printf 'http://127.0.0.1:%s%s' "$port" "$1"; }

echo "Sandbox at $root (port $port)"
rm -rf "$cfg"
mkdir -p "$cfg" "$data/bin" "$data/venv/bin"
cp "$repo/models.json" "$cfg/models.json"
for b in llama-server llama-bench llama-swap; do ln -sf "$real_bin/$b" "$data/bin/$b"; done
ln -sf "$real_venv/bin/hf" "$data/venv/bin/hf"

echo "Slots of every kind, with small models"
h slots add embed --kind embedding >/dev/null
h slots add rr --kind rerank >/dev/null
h slots add ears --kind stt >/dev/null
h slots add paint --kind image >/dev/null
h models select --set coder=qwen3-0.6b-draft --set fast=none-fast --set reason=none \
  --set embed=nomic-embed-1.5 --set rr=bge-reranker-v2-m3 --set ears=whisper-base-en \
  --set paint=sd-turbo >/dev/null
check "speculative decoding with a draft model" h models spec coder draft:qwen3-0.6b-draft
echo "  downloading (cached after the first run)..."
out=$(h models pull all --json 2>/dev/null)
check "pull finishes" jqe 'select(.ev == "done" and .rc == 0)' "$(tail -n1 <<<"$out")"
check "pull reported progress or found files" jqe 'select(.ev == "progress" or .ev == "ok")' "$out"
check "draft model downloaded" test -n "$(find "$data/models/coder/draft" -name '*.gguf' 2>/dev/null)"
expect "every slot downloaded" "$(h models list --json | jq '[.slots[] | select(.empty | not) | select(.status != "downloaded")] | length')" "0"

if [ ! -x "$data/bin/whisper-server" ]; then
  echo "  building whisper.cpp (once)..."
  h setup --whisper-only >"$root/whisper-build.log" 2>&1
fi
check "whisper-server built" test -x "$data/bin/whisper-server"
if [ ! -x "$data/bin/sd-server" ]; then
  echo "  building stable-diffusion.cpp (once)..."
  h setup --sd-only >"$root/sd-build.log" 2>&1
fi
check "sd-server built" test -x "$data/bin/sd-server"

echo "API key, then the router"
h apikey new e2e >/dev/null
key=$(h apikey show e2e)
check "llama-swap accepts the generated config" \
  bash -c 'set -a; . "$1/apikeys.env"; set +a; exec "$2" -validate --config "$1/llama-swap.yaml"' _ "$cfg" "$data/bin/llama-swap"
( set -a; . "$cfg/apikeys.env"; set +a
  exec "$data/bin/llama-swap" --config "$cfg/llama-swap.yaml" --listen "127.0.0.1:$port" ) >"$root/swap.log" 2>&1 &
swap_pid=$!
for _ in $(seq 50); do curl -s -o /dev/null "$(url /health)" && break; sleep 0.2; done
expect "a request without the key is refused" "$(curl -s -o /dev/null -w '%{http_code}' "$(url /v1/models)")" "401"
expect "with the key it is accepted" "$(curl -s -o /dev/null -w '%{http_code}' -H "Authorization: Bearer $key" "$(url /v1/models)")" "200"
check "halo's own requests authenticate" jqe '.running != null' "$(h status --json)"

echo "Chat (draft speculative decoding)"
check "halo load" h load coder
# whisper-server and sd-server have no /health: load must ask what the router checks.
check "halo load speech" h load ears
check "halo load image" h load paint
out=$(h ask coder "Reply with exactly the word: pong" --max-tokens 400 --json)
check "halo ask answers" jqe '.content | ascii_downcase | test("pong")' "$out"
check "with token counts" jqe '.usage.completion_tokens > 0' "$out"
act=$(curl -s -H "Authorization: Bearer $key" "$(url '/api/metrics/activity?limit=20')")
check "the draft model was used" jqe '[.data[] | select(.model == "coder") | .tokens.draft_tokens // 0] | max > 0' "$act"
stream=$(curl -sN -H "Authorization: Bearer $key" -H 'Content-Type: application/json' \
  -d '{"model":"coder","stream":true,"max_tokens":200,"stream_options":{"include_usage":true},"messages":[{"role":"user","content":"Say hi"}]}' \
  "$(url /v1/chat/completions)")
check "streams end with [DONE]" grep -q 'data: \[DONE\]' <<<"$stream"
check "streams carry llama-server timings" grep -q '"predicted_per_second"' <<<"$stream"

echo "Embeddings, rerank, speech"
out=$(curl -s -H "Authorization: Bearer $key" -H 'Content-Type: application/json' \
  -d '{"model":"embed","input":["search_query: what is halo"]}' "$(url /v1/embeddings)")
expect "embedding has 768 dimensions" "$(jq '.data[0].embedding | length' <<<"$out" 2>/dev/null)" "768"
out=$(curl -s -H "Authorization: Bearer $key" -H 'Content-Type: application/json' \
  -d '{"model":"rr","query":"capital of France","documents":["Berlin is in Germany.","Paris is the capital of France."]}' \
  "$(url /v1/rerank)")
expect "rerank puts the right document first" "$(jq -r '.results | max_by(.relevance_score) | .index' <<<"$out" 2>/dev/null)" "1"
wav="$data/whisper.cpp/samples/jfk.wav"
out=$(curl -s -H "Authorization: Bearer $key" -F model=ears -F file=@"$wav" -F response_format=json \
  "$(url /v1/audio/transcriptions)")
check "speech to text" jqe '.text | ascii_downcase | test("ask not what your country")' "$out"
out=$(curl -s --max-time 900 -H "Authorization: Bearer $key" -H 'Content-Type: application/json' \
  -d '{"model":"paint","prompt":"a red fox in the snow","n":1,"size":"512x512","response_format":"b64_json"}' \
  "$(url /v1/images/generations)")
jq -r '.data[0].b64_json // empty' <<<"$out" | base64 -d >"$root/fox.png" 2>/dev/null
check "image generation returns a PNG" bash -c "file '$root/fox.png' | grep -q 'PNG image data, 512 x 512'"
expect "image mode: the chat model unloads, the helpers stay" \
  "$(h status --json | jq '[.running.running[] | select(.state == "ready") | .model] | sort | join(",")')" '"ears,embed,paint,rr"'
expect "halo mode says image" "$(h mode)" "image"
out=$(h image "a lighthouse in a storm" --size 512x512 --seed 3 -o "$root/gen/" --json)
check "halo image writes a PNG" bash -c "file \"\$(jq -r '.files[0]' <<<'$out')\" | grep -q 'PNG image data, 512 x 512'"
check "with its sidecar" jqe '.seed == 3' "$(cat "$(jq -r '.files[0]' <<<"$out" | sed 's/png$/json/')")"
out=$(h ask coder "Reply with exactly the word: pong" --max-tokens 400 --json)
check "a chat request switches back to text" jqe '.content | ascii_downcase | test("pong")' "$out"
expect "and the image model unloads" \
  "$(h status --json | jq '[.running.running[] | select(.state == "ready") | .model] | sort | join(",")')" '"coder,ears,embed,rr"'
check "halo mode switches ahead of time" h mode image
expect "halo mode says image again" "$(h mode)" "image"

echo "The GUI's chat client against the real router"
gui_out=$(cd "$repo/gui" && env QT_QPA_PLATFORM=offscreen XDG_CONFIG_HOME="$root/cfg" HALO_PORT="$port" /usr/bin/python3 - <<'PY'
import json, sys
from PyQt6.QtCore import QCoreApplication, QTimer
app = QCoreApplication(sys.argv)
from halo_gui.router import Router
from halo_gui.pages.chat import Stream
class Store:  # just what Router needs
    port = int(__import__("os").environ["HALO_PORT"]); active = True; state = None
    class _S:
        def connect(self, *a): pass
    state_changed = _S()
r = Router(Store())
out = {"text": ""}
s = Stream(r, {"model": "coder", "stream": True, "max_tokens": 400, "stream_options": {"include_usage": True},
               "messages": [{"role": "user", "content": "Reply with exactly: pong"}]})
s.delta.connect(lambda c, _r: out.__setitem__("text", out["text"] + c))
s.done.connect(lambda st: (out.update(st), app.quit()))
s.start()
QTimer.singleShot(120000, app.quit)
app.exec()
print(json.dumps({"text": out["text"], "tps": (out.get("timings") or {}).get("predicted_per_second"),
                  "error": out.get("error")}))
PY
)
check "GUI stream gets the answer" jqe '.text | ascii_downcase | test("pong")' "$gui_out"
check "GUI stream gets the speed" jqe '.tps > 0' "$gui_out"

echo "Router activity log (the GUI's Requests tab)"
act=$(curl -s -H "Authorization: Bearer $key" "$(url '/api/metrics/activity?limit=5')")
check "activity has entries" jqe '.data | length > 0' "$act"
echo "    sample: $(jq -c '.data[0]' <<<"$act")"

echo "MCP, through the real model"
out=$(printf '%s\n' '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{}}' \
  '{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"ask_slot","arguments":{"slot":"coder","prompt":"Reply with exactly: pong","max_tokens":300}}}' \
  | h mcp)
check "MCP ask_slot answers" jqe 'select(.id == 2) | .result.content[0].text | ascii_downcase | test("pong")' "$out"

echo "Exports point at this router"
out=$(h export opencode --json | jq -r .content)
check "opencode lists the chat slot" jqe '.provider.halo.models | has("coder")' "$out"
check "opencode carries the key" jqe ".provider.halo.options.apiKey == \"$key\"" "$out"

echo "Guard"
h config --set HALO_PORT="$port" --set HALO_GUARD_TEMP_C=1 --set HALO_GUARD_SUSTAIN_S=0 >/dev/null
env -i PATH="$PATH" HOME="$HOME" XDG_CONFIG_HOME="$root/cfg" python3 "$repo/halo-metrics" guard --once >/dev/null
out=$(env -i PATH="$PATH" HOME="$HOME" XDG_CONFIG_HOME="$root/cfg" python3 "$repo/halo-metrics" guard --once)
running=$(h status --json | jq '[.running.running[] | select(.state == "ready")] | length')
expect "the guard unloads everything when it is too hot" "$running" "0"
h config --unset HALO_GUARD_TEMP_C --unset HALO_GUARD_SUSTAIN_S >/dev/null

echo "Serving on one non-loopback address (as with expose tailscale)"
# Any 127.x address works locally; a stub `ip` reports 127.0.0.2 for tailscale0.
mkdir -p "$root/tsbin"
printf '#!/bin/sh\necho "5: tailscale0    inet 127.0.0.2/32 scope global tailscale0"\n' >"$root/tsbin/ip"
chmod +x "$root/tsbin/ip"
PATH="$root/tsbin:$PATH" h expose tailscale >/dev/null 2>&1
cleanup; swap_pid=""
( set -a; . "$cfg/apikeys.env"; set +a
  exec "$data/bin/llama-swap" --config "$cfg/llama-swap.yaml" --listen "127.0.0.2:$port" ) >"$root/swap2.log" 2>&1 &
swap_pid=$!
for _ in $(seq 50); do curl -s -o /dev/null "http://127.0.0.2:$port/health" && break; sleep 0.2; done
expect "loopback is refused now" "$(curl -s -o /dev/null -w '%{http_code}' "$(url /health)")" "000"
out=$(h ask coder "Reply with exactly the word: pong" --max-tokens 400 2>/dev/null); rc=$?
check "halo ask still reaches the router" grep -qi pong <<<"$out"
expect "and exits 0" "$rc" "0"
check "status still sees it" jqe '.running != null' "$(h status --json)"
h expose local >/dev/null 2>&1
cleanup; swap_pid=""
( set -a; . "$cfg/apikeys.env"; set +a
  exec "$data/bin/llama-swap" --config "$cfg/llama-swap.yaml" --listen "127.0.0.1:$port" ) >"$root/swap3.log" 2>&1 &
swap_pid=$!
for _ in $(seq 50); do curl -s -o /dev/null "$(url /health)" && break; sleep 0.2; done

echo "Unload"
h load coder >/dev/null
check "halo unload" h unload coder
expect "nothing left" "$(h status --json | jq '[.running.running[] | select(.model == "coder" and .state == "ready")] | length')" "0"

echo
echo "passed=$pass failed=$fail"
[ "$fail" -eq 0 ]
