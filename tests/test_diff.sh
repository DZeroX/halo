#!/usr/bin/env bash
# Recorded behaviour of the commands, from the port to Python: each case's
# exit code, output and (for commands that change things) every file left
# behind, compared to tests/snapshots/diff/. These recordings were checked
# case by case against the bash implementation while it still existed; the
# differences that remain are the reviewed fixes noted beside their cases.
#
#   bash tests/test_diff.sh            # compare
#   UPDATE=1 bash tests/test_diff.sh   # re-record (review the diff first)
set -uo pipefail
# shellcheck source=tests/lib.sh
. "$(dirname "$0")/lib.sh"
snapdir="$here/snapshots/diff"
mkdir -p "$snapdir"
declare -A seen_case=()

# What differs between machines or runs, never between implementations.
normalize() {
  sed -E -e "s#$sb#SB#g" -e "s#$repo#REPO#g" \
    -e 's/"(available|swap_used|free_bytes|swap_total)": [0-9]+/"\1": N/' \
    -e 's/"mount": "[^"]*"/"mount": "M"/' \
    -e '/"memory": \{/,/\}/ s/"total": [0-9]+/"total": N/' \
    -e 's/Free space: .*/Free space: N/' \
    -e 's/sk-[A-Za-z0-9]{20,}/sk-KEY/g; s/halo-backup-[0-9]{8}-[0-9]{6}(-[0-9]+)?/halo-backup-TS/g' \
    -e 's/"ts":[0-9]+/"ts":T/g; s/finished in [0-9]+s/finished in Ns/g; s/autosave-[0-9]{8}-[0-9]{6}/autosave-TS/g' \
    -e 's/"hf_cli": [^,]*,/"hf_cli": H,/' \
    -e "s#http://$(hostname -s 2>/dev/null || echo localhost):#http://HOST:#g" \
    -e '/"key": "HALO_THREADS"/,/"default"/ s/"default": "[0-9]+"/"default": "N"/' \
    -e 's/^(  HALO_THREADS +[^ ]+ +)[0-9]+$/\1N/' \
    -e "s#127\.0\.0\.1:${rport:-NOPORT}\b#127.0.0.1:RPORT#g; s#\"port\": ${rport:-NOPORT}\b#\"port\": RPORT#g"
}
# Sizes measured with du depend on the filesystem's directory sizes.
sizes() { sed -E 's/\b[0-9]+(\.[0-9])?[BKMG]\b/SIZE/g; s/"bytes": [0-9]+/"bytes": N/g; s/"(total|freed)": [0-9]+/"\1": N/g'; }

run_case() {
  # TZ: dates print in local time; fix it so recordings match anywhere.
  env -i PATH="$PATH" HOME="$sb/home" XDG_CONFIG_HOME="$sb/cfg" XDG_DATA_HOME="$sb/data" TZ=UTC \
    HALO_GTT_GIB=112 HALO_THREADS=16 HALO_PORT=1 ${HALO_TEST_ENV:-} bash "$halo" "$@" 2>&1 </dev/null
}

compare() {  # compare <args as typed>; the recorded text is in $got
  local key n file args
  # The sandbox path differs every run: name the case without it.
  args=$(sed "s#$sb#SB#g" <<<"$1")
  key=$(printf '%s|%s' "$scenario" "$args" | sha1sum | cut -c1-12)
  n=$(( ${seen_case[$key]:-0} + 1 )); seen_case[$key]=$n
  file="$snapdir/$key-$n.txt"
  got=$(sed "s#$sb#SB#g" <<<"$got")
  if [ "${UPDATE:-0}" = "1" ]; then
    printf '%s\n' "$got" >"$file"; echo "  WROTE $scenario: $args"; pass=$(( pass + 1 )); return
  fi
  if [ ! -f "$file" ]; then
    echo "  FAIL  $scenario: $args (no recording; run with UPDATE=1 and review it)"; fail=$(( fail + 1 )); return
  fi
  if diff -u "$file" <(printf '%s\n' "$got") >"$sb/diff"; then
    echo "  PASS  $scenario: $*"; pass=$(( pass + 1 ))
  else
    echo "  FAIL  $scenario: $*"; sed 's/^/        /' "$sb/diff" | head -30; fail=$(( fail + 1 ))
  fi
}

host_dependent() {
  case " $* " in *" doctor "*|*" tune "*|*" history "*|*" gui "*) return 0 ;; esac
  return 1
}

both() {
  local out rc
  out=$(run_case "$@"); rc=$?
  out=$(normalize <<<"$out")
  case " $* " in *" disk "*|*" clean "*|*" rm "*) out=$(sizes <<<"$out") ;; esac
  if host_dependent "$@"; then out="(output depends on the machine)"; fi
  got=$(printf '$ halo %s\nrc=%s\n%s' "$*" "$rc" "$out")
  compare "$*"
}

# both_mut: a command that changes things; its files are recorded too.
both_mut() {
  local out rc files
  out=$(cd "$sb" && run_case "$@"); rc=$?
  out=$(normalize <<<"$out")
  case " $* " in *" disk "*|*" clean "*|*" rm "*) out=$(sizes <<<"$out") ;; esac
  files=$(cd "$sb" && find cfg data home -type f ! -name '*.sqlite*' ! -path 'home/.cache/*' 2>/dev/null | LC_ALL=C sort | while IFS= read -r f; do
            printf '%s %s\n' "$(sed -E 's/-[0-9]{8}-[0-9]{6}(-[0-9]+)?$/-TS/; s/autosave-[0-9]{8}-[0-9]{6}/autosave-TS/' <<<"$f")" \
              "$(normalize <"$f" | sed -E 's/"created": [0-9]+/"created": T/' | sha256sum | cut -c1-16)"
          done | LC_ALL=C sort)
  got=$(printf '$ halo %s\nrc=%s\n%s\n--- files\n%s' "$*" "$rc" "$out" "$files")
  compare "$*"
}

commands() {
  both version
  both --json version
  both --json state
  both state
  both models
  both models list
  both --json models list
  both models options
  both --json models options
  both models spec
  both --json models spec
  both models spec coder
  both --json models spec fast
  both models spec nosuch
  both models flags
  both models flags nosuch
  both models flags qwen3.6-35b
  both --json models flags qwen3.6-35b
  both models flags qwen3.6-35b --show
  both models flags qwen3.6-35b bogus
  both _regen
  both plan
  both --json plan
  both plan --ctx 32768
  both --json plan --ctx 4096
  both plan --ctx x
  both plan bogus
  both config --show
  both --json config --show
  both config --schema
  both --json config --schema
}

SHARED=$'SLOT_coder="qwen3.6-35b"\nSLOT_fast="qwen3.6-35b"\nSLOT_reason="qwen3.6-35b"'

scenario="fresh"
stage ""
rm -f "$sb/cfg/halo/models.json"
commands

scenario="shared, not downloaded"
stage "$SHARED"
commands

scenario="shared, downloaded"
stage "$SHARED" coder/q.gguf
resolve qwen3.6-35b q.gguf
commands

scenario="no MTP, no profiles"
HALO_TEST_ENV="HALO_MTP=0 HALO_SLOT_PARAMS=0" commands

scenario="distinct models, specs and overrides"
stage $'SLOT_coder="qwen3-coder-next"\nSLOT_fast="qwen3.6-35b"\nSLOT_reason="none"\nSPEC_coder="ngram-mod"' \
  coder/a.gguf fast/b-00001-of-00002.gguf fast/b-00002-of-00002.gguf
resolve qwen3-coder-next a.gguf
resolve qwen3.6-35b b-00001-of-00002.gguf b-00002-of-00002.gguf
printf '%s\n' '{"models":[{"id":"mine","slot":"coder","repo":"x/y","note":"my model","params_total":7,"params_active":7}],' \
  '"overrides":{"qwen3.6-35b":{"ctx":"32768","cache_type_k":"q8_0","extra":"--no-warmup"}}}' >"$sb/cfg/halo/models.user.json"
commands
both models flags mine

scenario="user slots of every kind"
stage "$SHARED" coder/q.gguf embed/e.gguf
resolve qwen3.6-35b q.gguf
resolve nomic-embed-1.5 e.gguf
printf '%s\n' '{"models":[],"slots":{"embed":{"purpose":"vectors","default":"nomic-embed-1.5","group":"aux","kind":"embedding"},' \
  '"talk":{"purpose":"speech","default":"none","group":"aux","kind":"stt"}}}' >"$sb/cfg/halo/models.user.json"
commands

scenario="bad files"
stage "$SHARED"
echo 'not json' >"$sb/cfg/halo/resolved.json"
echo '{"models": [' >"$sb/cfg/halo/models.user.json"
commands_no_flags() { local f; f=$(declare -f commands | grep -v 'models flags qwen3.6-35b'); eval "${f/commands/commands_nf}"; commands_nf; }
commands_no_flags
# Intended fix: bash crashed on a corrupt models.user.json here (jq parse
# error, exit 5); the port treats it as having no overrides.
out=$(run models flags qwen3.6-35b); rc=$?
expect "corrupt models.user.json: flags exits 0" "$rc" "0"
check "and reports the defaults" grep -q "no overrides" <<<"$out"
echo '{}' >"$sb/cfg/halo/models.json"
both models list
both --json state

# A fake Hub for the commands that ask it.
hub_port=$(python3 -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1])')
python3 "$here/fixtures/fake_hub.py" "$hub_port" "$sb/hub.log" & hub_pid=$!
trap 'kill $hub_pid 2>/dev/null; rm -rf "$sb"' EXIT
for _ in $(seq 50); do curl -fs "http://127.0.0.1:$hub_port/api/models?search=x" >/dev/null 2>&1 && break; sleep 0.1; done

scenario="hub"
stage "$SHARED" coder/q.gguf
resolve qwen3.6-35b q.gguf
export HALO_TEST_ENV="HF_ENDPOINT=http://127.0.0.1:$hub_port"
both models info acme/Widget-7B-GGUF
both --json models info acme/Widget-70B-GGUF
both models info acme/Nope-GGUF
both --json models info acme/Nope-GGUF
both models info
both models readme acme/Widget-7B-GGUF
both --json models readme acme/Widget-7B-GGUF
both models readme acme/Nope-GGUF
both --json models readme acme/Nope-GGUF
both models quants acme/Widget-7B-GGUF
both --json models quants acme/Widget-70B-GGUF
both models quants coder
both models quants nosuch
both models quants
both models discover widget
both --json models discover widget 70b
both models discover
both --json models discover
both models search widget
both --json models search widget
both models search nothingatall
both --json models search nothingatall
HALO_TEST_ENV="$HALO_TEST_ENV HALO_SEARCH_DETAIL=1" both models search widget
both models upgrades
both --json models upgrades
both models upgrades widget
both --json models upgrades widget
both_mut --json --yes models add coder acme/Widget-7B-GGUF
both_mut models add coder acme/Widget-70B-GGUF big70
both_mut models add coder acme/Nope-GGUF
both_mut models add coder not-a-repo
both_mut models add nosuch acme/Widget-7B-GGUF
both_mut models add coder acme/Widget-7B-GGUF qwen3.6-35b
both_mut models add coder
printf '%s\n' '{"models":[{"id":"w7","slot":"coder","repo":"acme/Widget-7B-GGUF","note":"n","discover":["widget"]},' \
  '{"id":"w70","slot":"fast","repo":"acme/Widget-70B-GGUF","note":"n","mtp":2,"mtp_sidecar":true},' \
  '{"id":"gone","slot":"reason","repo":"acme/Nope-GGUF","note":"n"}]}' >"$sb/cfg/halo/models.user.json"
printf 'SLOT_coder="w7"\nSLOT_fast="w70"\nSLOT_reason="gone"\nSPEC_coder="draft:w7"\n' >"$sb/cfg/halo/slots.conf"
both_mut --json models refresh
both_mut models refresh coder
HALO_TEST_ENV="$HALO_TEST_ENV HALO_QUANT_coder=Q4_K_M" both_mut models refresh coder fast
HALO_TEST_ENV="$HALO_TEST_ENV HALO_QUANT_coder=IQ1_S HALO_QUANT_BUDGET_GIB=4" both_mut models refresh
both_mut models refresh nosuch
both models upgrades
both --json models upgrades
both models quants coder
unset HALO_TEST_ENV

scenario="weights on disk"
mkdir -p "$sb/hfbin"
cat >"$sb/hfbin/hf" <<'STUB'
#!/usr/bin/env bash
# Writes each requested file at once, recording the call.
shift; repo="$1"; shift; dir=""; files=()
while [ $# -gt 0 ]; do
  case "$1" in --local-dir) shift; dir="$1" ;; --include) shift; files+=("$1") ;; esac
  shift
done
[ "$repo" = "fail/me" ] && exit 3
echo "$repo ${files[*]}"
for f in "${files[@]}"; do mkdir -p "$dir/$(dirname "$f")"; printf 'x%.0s' $(seq 100) >"$dir/$f"; done
STUB
chmod +x "$sb/hfbin/hf"
PATH="$sb/hfbin:$PATH"
stage "$SHARED"
resolve qwen3.6-35b q.gguf
both_mut models pull coder
both_mut --json models pull all
both_mut models pull
both_mut models pull nosuch
stage "$SHARED" coder/q.gguf coder/old-Q4.gguf fast/stale.gguf orphan/x.gguf
resolve qwen3.6-35b q.gguf
both models disk
both --json models disk
both models clean --dry-run
both --json models clean --dry-run
both_mut models clean
both_mut --yes models clean
both_mut --json --yes models clean
both_mut models clean --bogus
both_mut models rm coder --dry-run
both_mut --json models rm coder --dry-run
both_mut models rm coder
both_mut --yes models rm coder
both_mut --json --yes models rm fast
both_mut models rm reason
both_mut models rm
both_mut models rm coder fast
both_mut models rm --bogus
both_mut models select
both_mut models select coder
both_mut --json models select
printf '%s\n' '{"models":[{"id":"bad","slot":"coder","repo":"fail/me","note":"n"}]}' >"$sb/cfg/halo/models.user.json"
printf 'SLOT_coder="bad"\n' >"$sb/cfg/halo/slots.conf"
resolve bad b.gguf
both_mut models pull coder
both_mut --json models pull coder

scenario="diagnostics"
stage "$SHARED" coder/q.gguf
resolve qwen3.6-35b q.gguf
both doctor
both --json doctor
both tune
both --json tune
HALO_TEST_ENV="HALO_LLAMA_CPP_REPO=file://$sb/none HALO_LLAMA_SWAP_API=file://$sb/none" both update --check
# New in the port: the tested pins from upstream.lock.json are reported.
out=$(HALO_TEST_ENV="HALO_LLAMA_CPP_REPO=file://$sb/none HALO_LLAMA_SWAP_API=file://$sb/none" run --json update --check)
expect "update --check reports the tested llama.cpp pin" "$(jq -r '.llama_cpp.tested' <<<"$out")" \
  "$(jq -r '."llama.cpp".commit' "$repo/upstream.lock.json")"
expect "and the tested llama-swap" "$(jq -r '.llama_swap.tested' <<<"$out")" "$(jq -r '."llama-swap".tag' "$repo/upstream.lock.json")"
both update --bogus
both_mut update --rollback
both_mut setup --bogus
both_mut setup --whisper-only --with-sd
echo '{"models": 5}' >"$sb/cfg/halo/models.json"
echo 'nope' >"$sb/cfg/halo/resolved.json"
both doctor
rm -f "$sb/cfg/halo/models.json" "$sb/cfg/halo/resolved.json"
both doctor

scenario="config"
stage "$SHARED" coder/q.gguf
resolve qwen3.6-35b q.gguf
both_mut --json config --set HALO_CTX_HEAVY=65536 --set HALO_CTX_SIZES="8192 16384"
both_mut config --set HALO_PORT=8081 HALO_UBATCH=1024
both_mut config --unset HALO_PORT
both_mut config --set HALO_PORT=99999
both_mut config --set HALO_NOPE=1
both_mut config --unset HALO_NOPE
both_mut config --set HALO_LISTEN=0.0.0.0
both_mut config --set HALO_QUANT_CEILING=Q6_K HALO_QUANT_coder=bogus
both_mut config --set HALO_QUANT_coder=Q8_0 HALO_THINK_fast=-1 HALO_GUARD_ON_BATTERY=unload-all HALO_MEASURED_PP=310.5
both_mut config --set HALO_GUARD_ON_BATTERY=sometimes
both_mut config --set
both_mut config --set=HALO_PORT=1
both_mut config --bogus
both_mut config
both_mut --json config
HALO_TEST_ENV="HALO_PORT=4242" both_mut config --set HALO_PORT=5000
HALO_TEST_ENV="EDITOR=true" both_mut config --edit
HALO_TEST_ENV="EDITOR=false" both_mut config --edit

scenario="clients and access"
stage "$SHARED" coder/q.gguf embed/e.gguf
resolve qwen3.6-35b q.gguf
resolve nomic-embed-1.5 e.gguf
printf '%s\n' '{"models":[],"slots":{"embed":{"purpose":"v","default":"nomic-embed-1.5","group":"aux","kind":"embedding"}}}' \
  >"$sb/cfg/halo/models.user.json"
for t in pi opencode aider continue openwebui litellm env fish mcp; do  # the targets bash had (pi took the place of one)
  both export "$t"
  both --json export "$t"
done
# (the target list in these messages grew with codex, qwen-code, claude-code)
both pi-config
both --json pi-config
both apikey
both --json apikey list
both expose
both --json expose
both_mut --yes export aider --write
both_mut --json --yes export fish --write
both_mut export env --write
mkdir -p "$sb/home/.pi/agent" "$sb/home/.config/opencode"
echo '{"providers":{"other":{"baseUrl":"http://x/v1","api":"openai-completions","models":[{"id":"m"}]}},"x":1}' \
  >"$sb/home/.pi/agent/models.json"
echo '{"defaultProvider":"other","defaultModel":"m","theme":"dark"}' >"$sb/home/.pi/agent/settings.json"
echo '{"model":"other/m","provider":{"other":{}}}' >"$sb/home/.config/opencode/opencode.json"
both_mut --yes export pi --write
both_mut --yes export opencode --write
echo '// comment' >"$sb/home/.config/opencode/opencode.json"
rm -f "$sb"/home/.config/*/*.halo-backup-*
both_mut --yes export opencode --write
# A stand-in claude CLI: the real one must never run from a test.
mkdir -p "$sb/claudebin"
printf '#!/bin/sh\necho "claude $*" >>"$HOME/claude.calls"\n' >"$sb/claudebin/claude"
chmod +x "$sb/claudebin/claude"
PATH="$sb/claudebin:$PATH" both_mut --yes export mcp --write
PATH="$sb/claudebin:$PATH" both_mut export mcp --write
# Intended fix: a second write within the same second kept only one backup
# (the second overwrote the first, losing the original file).
echo '{"light":true}' >"$sb/home/.pi/agent/models.json"
rm -f "$sb"/home/.pi/agent/*.halo-backup-*
run --yes export pi --write >/dev/null; run --yes export pi --write >/dev/null
expect "back-to-back writes keep both backups" "$(ls "$sb"/home/.pi/agent/models.json.halo-backup-* | wc -l)" "2"
check "and the first one holds the original" grep -q light "$(ls "$sb"/home/.pi/agent/models.json.halo-backup-* | LC_ALL=C sort | head -n1)"
both_mut --json apikey new
both_mut apikey new my_key
both_mut apikey new "bad name"
both_mut apikey show nosuch
both_mut apikey revoke nosuch
both_mut apikey bogus
both_mut expose bogus
both_mut expose lan
both_mut --json expose local
printf 'HALO_KEY_one=sk-aaa\nHALO_KEY_two=sk-bbb\n' >"$sb/cfg/halo/apikeys.env"
chmod 600 "$sb/cfg/halo/apikeys.env"
both apikey
both apikey show two
both --json apikey show one
both export env
both --json export opencode
both_mut --yes apikey revoke one
both_mut apikey revoke two
both_mut --yes expose lan
printf 'HALO_LISTEN=0.0.0.0\n' >>"$sb/cfg/halo/config.env"
both expose
both --json export aider
both_mut --yes apikey revoke two
rm -f "$sb/cfg/halo/apikeys.env"; sed -i '/HALO_LISTEN/d' "$sb/cfg/halo/config.env"
# (ask with no slot now also mentions --image; see test_commands.sh)
both ask nosuch hi
both ask coder
both ask coder hi --max-tokens x
both ask coder hello there
rport=$(python3 -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1])')
mkdir -p "$sb/rstate"
python3 "$here/fixtures/fake_router.py" 127.0.0.1 "$rport" "$sb/rstate" & rpid=$!
trap 'kill $hub_pid $rpid 2>/dev/null; rm -rf "$sb"' EXIT
for _ in $(seq 50); do curl -fs "http://127.0.0.1:$rport/running" >/dev/null 2>&1 && break; sleep 0.1; done
HALO_TEST_ENV="HALO_PORT=$rport" both ask coder hello there --system "be brief" --max-tokens 9
HALO_TEST_ENV="HALO_PORT=$rport" both --json ask fast hi
HALO_TEST_ENV="HALO_PORT=$rport" both pi-config
HALO_TEST_ENV="HALO_PORT=$rport" both --json export pi

scenario="bench"
stage "$SHARED" coder/q.gguf
resolve qwen3.6-35b q.gguf
mkdir -p "$sb/data/halo/bin"
cat >"$sb/data/halo/bin/llama-bench" <<'STUB'
#!/usr/bin/env bash
# Fake llama-bench: one prefill and one decode row, in the format asked for.
fmt=table; d=0
while [ $# -gt 0 ]; do case "$1" in -o|-oe) fmt="$1:$2"; shift ;; -d) d="$2"; shift ;; esac; shift; done
p='{"build_commit":"abc1234","n_prompt":512,"n_gen":0,"n_depth":'$d',"avg_ts":812.345678,"stddev_ts":3.1,"type_k":"q8_0","type_v":"q8_0","n_ubatch":512}'
g='{"build_commit":"abc1234","n_prompt":0,"n_gen":64,"n_depth":'$d',"avg_ts":70.987,"stddev_ts":0.5,"type_k":"q8_0","type_v":"q8_0","n_ubatch":512}'
case "$fmt" in
  -o:jsonl) printf '%s\n%s\n' "$p" "$g" ;;
  -oe:jsonl) echo "| model | t/s |"; printf 'ggml_vulkan: found\n%s\n%s\n' "$p" "$g" >&2 ;;
  -o:json) [ "$d" = 4096 ] && { echo "boom: out of memory" >&2; exit 1; }; printf '[%s,%s]\n' "$p" "$g" ;;
esac
STUB
chmod +x "$sb/data/halo/bin/llama-bench"
both_mut bench
both_mut --json bench coder
both_mut bench fast --save-pp
both_mut bench --bogus
both_mut bench nosuch
both_mut bench-ctx coder 8192 4096 100 x
both_mut --json bench-ctx coder 8192 4096
HALO_TEST_ENV="HALO_CTX_SIZES=" both_mut bench-ctx
printf '%s\n' '{"ts":1763460000,"kind":"bench","slot":"coder","model":"m","quant":"Q","n_prompt":512,"n_gen":0,"n_depth":0,"avg_ts":812.35,"stddev_ts":1}' \
  '{"ts":1763460000,"kind":"bench-ctx","slot":"fast","model":"m","n_prompt":0,"n_gen":64,"n_depth":4096,"avg_ts":33.04,"stddev_ts":0,"cache_type_k":"q8_0"}' \
  >"$sb/data/halo/bench.jsonl"
both bench history
both bench history coder
both --json bench history fast
both bench history nosuch
# Intended fix: one corrupt line made bash's history fail (jq parse error,
# exit 5); it is skipped now.
echo 'not json' >>"$sb/data/halo/bench.jsonl"
out=$(run --json bench history); rc=$?
expect "a corrupt history line is skipped" "$rc" "0"
expect "and the good runs still show" "$(jq '.runs | length' <<<"$out")" "2"

scenario="profiles"
stage "$SHARED" coder/q.gguf
resolve qwen3.6-35b q.gguf
printf 'HALO_CTX_HEAVY=65536\n' >"$sb/cfg/halo/config.env"
both profile
both --json profile list
both_mut profile save one --note "first one"
both_mut profile save "bad name"
both_mut profile save
mkdir -p "$sb/cfg/halo/profiles/one" "$sb/cfg/halo/profiles/Two" "$sb/cfg/halo/profiles/.hidden"
cp "$sb/cfg/halo/slots.conf" "$sb/cfg/halo/profiles/one/"
printf 'SLOT_coder="qwen3-coder-next"\n' >"$sb/cfg/halo/profiles/Two/slots.conf"
printf 'HALO_CTX_HEAVY=32768\n' >"$sb/cfg/halo/profiles/Two/config.env"
printf '{"created": 1763460000, "note": "second"}\n' >"$sb/cfg/halo/profiles/Two/meta.json"
printf '{"created": 1763450000, "note": "first"}\n' >"$sb/cfg/halo/profiles/one/meta.json"
both profile
both --json profile
both profile show Two
both --json profile diff Two
both profile show one
both profile show nosuch
both_mut profile save one
both_mut --yes profile save one --note again
both_mut profile load Two
both_mut --json --yes profile load one
both_mut profile load nosuch
tar -czf "$sb/good.tar.gz" -C "$sb/cfg/halo/profiles" Two
both_mut profile export Two
both_mut profile export Two "$sb/two.tar.gz"
both_mut profile rm Two
both_mut --yes profile rm Two
both_mut profile import "$sb/nope.tar.gz"
both_mut profile import "$sb/good.tar.gz"
both_mut profile import "$sb/good.tar.gz" Three
both_mut --yes profile import "$sb/good.tar.gz" one
mkdir -p "$sb/evil/x" && printf 'PATH=/tmp\n' >"$sb/evil/x/config.env" && tar -czf "$sb/evil.tar.gz" -C "$sb/evil" x
both_mut profile import "$sb/evil.tar.gz"
mkdir -p "$sb/evil2/y" && printf 'x\n' >"$sb/evil2/y/other" && tar -czf "$sb/evil2.tar.gz" -C "$sb/evil2" y
both_mut profile import "$sb/evil2.tar.gz"
mkdir -p "$sb/cfg/halo/profiles/Two"
printf 'HALO_X=$(rm -rf /)\n' >"$sb/cfg/halo/profiles/Two/config.env"
both_mut --yes profile load Two
both_mut profile bogus
# Intended fix: a file that is not a tar archive got two errors from bash
# (one from inside a subshell); now it gets one clear one.
echo garbage >"$sb/bad.tar.gz"
out=$(run --json profile import "$sb/bad.tar.gz"); rc=$?
expect "a non-archive is refused" "$rc" "1"
expect "with one error" "$(jq -r 'select(.ev == "error") | .msg' <<<"$out")" "$sb/bad.tar.gz is not a profile archive"

scenario="telemetry"
stage "$SHARED" coder/q.gguf
resolve qwen3.6-35b q.gguf
fs="$sb/sysfs"
put() { mkdir -p "$(dirname "$fs$1")"; printf '%s\n' "$2" >"$fs$1"; }
put /sys/class/drm/card1/device/vendor 0x1002
put /sys/class/drm/card1/device/gpu_busy_percent 37
put /sys/class/drm/card1/device/mem_info_gtt_used 32212254720
put /sys/class/drm/card1/device/mem_info_gtt_total 120259084288
put /sys/class/hwmon/hwmon2/name amdgpu
put /sys/class/hwmon/hwmon2/power1_input 61000000
put /sys/class/hwmon/hwmon2/temp1_input 70500
put /sys/class/hwmon/hwmon3/name asus
put /sys/class/hwmon/hwmon3/fan1_input 2400
put /sys/class/hwmon/hwmon3/fan1_label cpu_fan
put /sys/class/power_supply/BAT0/type Battery
put /sys/class/power_supply/BAT0/capacity 64
put /sys/class/power_supply/BAT0/status Discharging
put /proc/meminfo $'MemTotal:  131072000 kB\nMemAvailable: 65536000 kB\nSwapTotal: 0 kB\nSwapFree: 0 kB'
put /proc/loadavg "0.50 0.25 1.00 2/900 1234"
export HALO_TEST_ENV="HALO_SYSFS_ROOT=$fs"
both telemetry
both telemetry --watch x
both telemetry bogus
both top
both top x
both history
both --json history --since 60 --points 5
both history --since x
both history --bogus
both monitor
both --json monitor status
both monitor bogus
both_mut monitor disable
both guard --once
/usr/bin/python3 -c 'import PyQt6.QtWidgets' 2>/dev/null && both gui --bogus-flag-for-argparse
# A few recorded samples, for the history table.
env HALO_SYSFS_ROOT="$fs" XDG_CONFIG_HOME="$sb/cfg" PYTHONDONTWRITEBYTECODE=1 \
  "$repo/halo-metrics" record --interval 1 --db "$sb/data/halo/telemetry.sqlite" >/dev/null 2>&1 & rec=$!
sleep 3.5; kill "$rec"; wait "$rec" 2>/dev/null
both history
both history --since 600
both --json history --points 2
both monitor
unset HALO_TEST_ENV

scenario="help"
stage "$SHARED"
both
both help
both --help
both -h
both help nosuch
both help models
both help models clean
both help models nosuch
both models clean --help
both models --help
both bench -h
both nosuch --help
both frobnicate
both --json frobnicate
for t in $(PYTHONDONTWRITEBYTECODE=1 python3 -c 'import sys; sys.path.insert(0, sys.argv[1]); from halo.helptext import TOPICS
print("\n".join(sorted({n for k in TOPICS for n in k.split("|")})))' "$repo/src"); do
  both help "$t"
done
printf 'HALO_KEY_a=sk-1\n' >"$sb/cfg/halo/apikeys.env"
HALO_TEST_ENV="HALO_LISTEN=127.0.0.5" both help

scenario="changes"
stage "$SHARED" coder/q.gguf
resolve qwen3.6-35b q.gguf
both_mut --json models select --set fast=none-fast
both_mut models select coder qwen3-coder-next
both_mut models select fast=qwen3-coder-next reason=none
both_mut models select --set nosuch=x
both_mut models select coder nosuch
both_mut models select coder a b
both_mut --json models spec coder ngram-mod
both_mut models spec coder mtp
both_mut models spec fast draft:qwen3.6-35b
both_mut models spec coder bogus
both_mut models spec nosuch auto
both_mut --json models flags qwen3.6-35b --set ctx=32768 --set cache_type_k=q8_0
both_mut models flags qwen3.6-35b ubatch=512 parallel=2 threads=8 extra=--no-warmup
both_mut models flags qwen3.6-35b --unset ctx
both_mut models flags qwen3.6-35b --show
both_mut models flags qwen3.6-35b --set ctx=12
both_mut models flags qwen3.6-35b --set bogus=1
both_mut models flags qwen3.6-35b --unset bogus
both_mut models flags qwen3.6-35b --set
both_mut models forget nosuch
both_mut slots
both_mut --json slots list
both_mut --json slots add embed --kind embedding
both_mut slots add talk --kind stt --purpose "speech in"
both_mut slots add pics --kind image --group fast
both_mut slots add Bad
both_mut slots add coder
both_mut slots add x --kind bogus
both_mut slots rm coder
both_mut slots bogus
printf '%s\n' '{"models":[{"id":"mine","slot":"coder","repo":"x/y","note":"n"}],' \
  '"slots":{"embed":{"purpose":"v","default":"none","group":"aux","kind":"embedding"}},' \
  '"overrides":{"mine":{"ctx":"4096"}}}' >"$sb/cfg/halo/models.user.json"
printf 'HALO_PORT=1\nHALO_QUANT_embed=Q8_0\nHALO_THINK_embed=5\n' >"$sb/cfg/halo/config.env"
both_mut --json models forget mine
both_mut models select coder mine
both_mut slots rm embed
both_mut --yes slots rm embed
both_mut --json --yes slots rm embed
both_mut --json models flags mine --unset ctx

finish
