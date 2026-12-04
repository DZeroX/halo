#!/usr/bin/env bash
# Command-level snapshots: every user-facing command whose output does not
# depend on this machine, run against stubs, with its exit code, stdout,
# stderr and the external calls it made compared to tests/snapshots/.
#
#   bash tests/test_commands.sh            # compare
#   UPDATE=1 bash tests/test_commands.sh   # rewrite the snapshots (review the diff)
#
# Stubs: systemctl/journalctl/loginctl/ss record their arguments and keep unit
# state in files; a fake llama-swap router and a fake Hugging Face Hub
# (HF_ENDPOINT) run on free ports; telemetry reads a fake sysfs. No network,
# no GPU, nothing outside the sandbox.
set -uo pipefail
# shellcheck source=tests/lib.sh
. "$(dirname "$0")/lib.sh"
fixtures="$here/fixtures"
snapdir="$here/snapshots"
mkdir -p "$snapdir"


port=$(free_port)
hub_port=$(free_port)

# --- stubs -------------------------------------------------------------------
stub="$sb/stub"; state="$sb/state"
mkdir -p "$stub" "$state"
calls="$state/calls.log"
cat >"$stub/systemctl" <<'EOF'
#!/usr/bin/env bash
st="$(dirname "$0")/../state"
echo "systemctl $*" >>"$st/calls.log"
args=(); now=0
for a in "$@"; do
  case "$a" in --user|--quiet|-q) ;; --now) now=1 ;; *) args+=("$a") ;; esac
done
verb="${args[0]:-}"; units=("${args[@]:1}")
# SYSTEMCTL_FAIL=1: actions fail (queries still answer), as on a broken bus.
case "$verb" in start|stop|restart|enable|disable) [ -n "${SYSTEMCTL_FAIL:-}" ] && exit 4 ;; esac
case "$verb" in
  is-active)  [ -f "$st/active.${units[0]}" ] ;;
  is-enabled) [ -f "$st/enabled.${units[0]}" ] ;;
  show) u="${units[-1]}"
        if [ -f "$st/active.$u" ]; then echo ActiveState=active; else echo ActiveState=inactive; fi
        if [ -f "$st/enabled.$u" ]; then echo UnitFileState=enabled; else echo UnitFileState=disabled; fi ;;
  start|restart) for u in "${units[@]}"; do touch "$st/active.$u"; done ;;
  stop) for u in "${units[@]}"; do rm -f "$st/active.$u"; done ;;
  enable)  for u in "${units[@]}"; do touch "$st/enabled.$u"; [ "$now" = 1 ] && touch "$st/active.$u"; done; true ;;
  disable) for u in "${units[@]}"; do rm -f "$st/enabled.$u"; [ "$now" = 1 ] && rm -f "$st/active.$u"; done; true ;;
  daemon-reload|reset-failed) ;;
  *) exit 1 ;;
esac
EOF
cat >"$stub/journalctl" <<'EOF'
#!/usr/bin/env bash
echo "journalctl $*" >>"$(dirname "$0")/../state/calls.log"
case " $* " in
  *" -o json "*)
    printf '%s\n' '{"__REALTIME_TIMESTAMP":"1763460000000000","PRIORITY":"6","MESSAGE":"llama-swap listening"}' \
      '{"__REALTIME_TIMESTAMP":"1763460001500000","PRIORITY":"3","MESSAGE":[104,105]}' ;;
  *) printf '%s\n' "Nov 18 10:00:00 host llama-swap[1]: listening" "Nov 18 10:00:01 host llama-swap[1]: ready" ;;
esac
exit "${JOURNAL_RC:-0}"
EOF
cat >"$stub/loginctl" <<'EOF'
#!/usr/bin/env bash
echo "loginctl $*" >>"$(dirname "$0")/../state/calls.log"
echo no
EOF
printf '#!/bin/sh\nexit 0\n' >"$stub/ss"
cat >"$stub/notify-send" <<'EOF'
#!/usr/bin/env bash
echo "notify-send $*" >>"$(dirname "$0")/../state/calls.log"
EOF
# A sudo that refuses and records. halo must never call it, on any path.
cat >"$stub/sudo" <<'EOF'
#!/usr/bin/env bash
echo "sudo $*" >>"$(dirname "$0")/../state/sudo.log"
exit 1
EOF
chmod +x "$stub"/*

# --- fake sysfs ----------------------------------------------------------------
sysfs="$sb/sysfs"
put() { mkdir -p "$(dirname "$sysfs$1")"; printf '%s\n' "$2" >"$sysfs$1"; }
put /sys/class/drm/card1/device/vendor 0x1002
put /sys/class/drm/card1/device/gpu_busy_percent 42
put /sys/class/drm/card1/device/mem_info_gtt_used $(( 30 * 1073741824 ))
put /sys/class/drm/card1/device/mem_info_gtt_total $(( 112 * 1073741824 ))
put /sys/class/drm/card1/device/mem_info_vram_used 1
put /sys/class/drm/card1/device/mem_info_vram_total 2
put /sys/class/hwmon/hwmon1/name k10temp
put /sys/class/hwmon/hwmon1/temp1_input 61250
put /sys/class/hwmon/hwmon7/name amdgpu
put /sys/class/hwmon/hwmon7/power1_input 87500000
put /sys/class/hwmon/hwmon7/temp1_input 74000
put /sys/class/hwmon/hwmon7/freq1_input 2900000000
put /sys/class/power_supply/AC0/type Mains
put /sys/class/power_supply/AC0/online 1
put /sys/class/power_supply/BAT0/type Battery
put /sys/class/power_supply/BAT0/capacity 80
put /sys/class/power_supply/BAT0/status Charging
put /sys/firmware/acpi/platform_profile performance
put /proc/meminfo $'MemTotal:  131072000 kB\nMemAvailable: 65536000 kB\nSwapTotal: 0 kB\nSwapFree: 0 kB'
put /proc/loadavg "1.50 1.25 1.00 2/900 1234"

# --- fake servers --------------------------------------------------------------
python3 "$fixtures/fake_router.py" 127.0.0.1 "$port" "$state" & router_pid=$!
python3 "$fixtures/fake_hub.py" "$hub_port" "$state/hub.log" & hub_pid=$!
trap 'kill $router_pid $hub_pid 2>/dev/null; rm -rf "$sb"' EXIT
for _ in $(seq 50); do
  curl -fs "http://127.0.0.1:$port/running" >/dev/null 2>&1 \
    && curl -fs "http://127.0.0.1:$hub_port/api/models?search=x" >/dev/null 2>&1 && break
  sleep 0.1
done

# h <args...>: halo with the stubs first on PATH, the fake Hub and sysfs.
h() {
  env -i PATH="$stub:$PATH" HOME="$sb/home" XDG_CONFIG_HOME="$sb/cfg" XDG_DATA_HOME="$sb/data" \
      USER=tester HALO_GTT_GIB=112 HALO_THREADS=16 HALO_PORT="$port" \
      HF_ENDPOINT="http://127.0.0.1:$hub_port" HALO_SYSFS_ROOT="$sysfs" PYTHONDONTWRITEBYTECODE=1 \
      ${HALO_TEST_ENV:-} bash "$halo" "$@" 2>"$sb/stderr" </dev/null
}
reset_calls() { : >"$calls"; : >"$state/requests.log"; : >"$state/hub.log"; }
norm() { sed -e "s#$sb#SB#g" -e "s#127\.0\.0\.1:$port#127.0.0.1:PORT#g" -e "s#127\.0\.0\.1:$hub_port#127.0.0.1:HUB#g" \
             -e "s#:$port\\b#:PORT#g" -e "s#\"port\": $port\\b#\"port\": PORT#g" -e "s#$repo#REPO#g" \
             -e 's/sk-[A-Za-z0-9]\{20,\}/sk-KEY/g'; }

# snap <name> <args...>: run halo, compare everything it did to the snapshot.
snap() {
  local name="$1"; shift
  reset_calls
  local out rc
  out=$(h "$@"); rc=$?
  local got
  got=$(
    printf '$ halo %s\nrc=%s\n--- stdout\n%s\n--- stderr\n%s\n' "$*" "$rc" "$out" "$(cat "$sb/stderr")"
    [ -s "$calls" ] && printf -- '--- calls\n%s\n' "$(cat "$calls")"
    [ -s "$state/requests.log" ] && printf -- '--- router\n%s\n' "$(cat "$state/requests.log")"
    [ -s "$state/hub.log" ] && printf -- '--- hub\n%s\n' "$(LC_ALL=C sort -u "$state/hub.log")"
    true
  )
  got=$(printf '%s\n' "$got" | norm | ${SNAP_FILTER:-cat})
  local file="$snapdir/$name.txt"
  if [ "${UPDATE:-0}" = "1" ]; then
    printf '%s\n' "$got" >"$file"
    echo "  WROTE $name"; pass=$(( pass + 1 ))
    return
  fi
  if [ ! -f "$file" ]; then
    echo "  FAIL  $name (no recording; run with UPDATE=1 and review it)"; fail=$(( fail + 1 ))
    return
  fi
  if diff -u "$file" <(printf '%s\n' "$got") >"$sb/diff"; then
    echo "  PASS  $name"; pass=$(( pass + 1 ))
  else
    echo "  FAIL  $name"; sed 's/^/        /' "$sb/diff"; fail=$(( fail + 1 ))
  fi
}

# A sandbox with the shared default and its weights on disk.
ready() {
  stage "$SHARED" coder/q.gguf
  resolve qwen3.6-35b q.gguf
  rm -f "$state"/active.* "$state"/enabled.* "$state/running.json"
  h _regen >/dev/null
}

echo "Service"
stage "$SHARED"
snap start-no-config start
ready
snap start start
check "start writes the unit this halo makes" grep -q "EnvironmentFile=-$sb/cfg/halo/router.env" "$sb/cfg/systemd/user/halo-swap.service"
snap start-already start
SNAP_FILTER="sed /^==>.Memory/q" snap status-text status
# The memory figures are this machine's, read live.
SNAP_FILTER="sed -E s/\"(total|available|swap_total|swap_used)\":.[0-9]+/\"\1\":N/" snap status-json --json status
snap stop stop
snap stop-not-running stop
# An older halo's config and unit: start writes the current pair.
cfgf="$sb/cfg/halo/llama-swap.yaml"; unitf="$sb/cfg/systemd/user/halo-swap.service"
sed -i '/--api-key-file/d' "$cfgf"; rm -f "$sb/cfg/halo/router.env"
sed -i 's#router\.env#apikeys.env#' "$unitf"
h start >/dev/null 2>&1; rc=$?
expect "start works with an older halo's config and unit" "$rc" "0"
check "  and writes the current config" grep -q -- "--api-key-file" "$cfgf"
check "  its router.env" test -s "$sb/cfg/halo/router.env"
check "  and the unit that loads it" grep -q "EnvironmentFile=-$sb/cfg/halo/router.env" "$unitf"
h stop >/dev/null 2>&1
# A current config that lost router.env gets it back on start.
h _regen >/dev/null; rm -f "$sb/cfg/halo/router.env"
h start >/dev/null 2>&1; rc=$?
expect "start works when router.env was lost" "$rc" "0"
check "  and writes it again" test -s "$sb/cfg/halo/router.env"
check "  and the unit that loads it" grep -q "EnvironmentFile=-$sb/cfg/halo/router.env" "$unitf"
h stop >/dev/null 2>&1
rm -f "$sb/cfg/systemd/user/halo-swap.service"    # start wrote it; this case has none
snap enable-no-unit enable
snap restart restart
check "restart wrote the unit" test -f "$sb/cfg/systemd/user/halo-swap.service"
snap enable enable
snap enable-again enable
snap disable disable
snap disable-again disable

echo "Logs"
snap logs logs
snap logs-flags logs 5 --no-follow --since "1 hour ago"
snap logs-n logs -n 7 --no-follow
snap logs-json --json logs --no-follow
snap logs-bad logs abc

echo "Load and unload"
ready
snap load-no-router-file load
printf '[{"model":"qwen3.6-35b","state":"ready"}]' >"$state/running.json"
snap load load coder
snap unload-all unload
snap unload-slot unload coder
snap load-unknown load nosuch

echo "Ask"
snap ask ask coder "ping" --system "be terse" --max-tokens 64
snap ask-json --json ask fast "hello"

echo "Image, video and modes"
gen_ready() {
  stage "$SHARED"$'\nSLOT_paint="sd-turbo"' coder/q.gguf paint/sd_turbo-f16-q8_0.gguf
  resolve qwen3.6-35b q.gguf
  resolve sd-turbo sd_turbo-f16-q8_0.gguf
  h slots add paint --kind image >/dev/null
  mkdir -p "$sb/data/halo/bin" && printf '#!/bin/sh\n' >"$sb/data/halo/bin/sd-server" && chmod +x "$sb/data/halo/bin/sd-server"
  rm -f "$state/running.json"
  h _regen >/dev/null
}
gen_ready
SNAP_FILTER="sed -E -e s/[0-9]{8}-[0-9]{6}/STAMP/g -e s/\"seed\":.[0-9]+/\"seed\":N/g" \
  snap image image "a red fox in snow" --size 512x512 --steps 4 --seed 7 -n 2 -o "$sb/out/"
check "image wrote both files" bash -c "ls '$sb'/out/*-a-red-fox-in-snow-1.png '$sb'/out/*-a-red-fox-in-snow-2.png"
check "each with a sidecar recording its seed" bash -c "grep -q '\"seed\": 8' '$sb'/out/*-a-red-fox-in-snow-2.json"
SNAP_FILTER="sed -E s/\"seed\":.[0-9]+/\"seed\":N/g" snap image-json --json image "a cat" --seed 3 -o "$sb/out/cat.png"
check "image -o names the file" test -f "$sb/out/cat.png"
check "image -o names the sidecar" test -f "$sb/out/cat.json"
snap image-fail image "this will fail" --seed 1 -o "$sb/out/f.png"
mkdir -p "$sb/data/halo/loras/paint/styles" && : >"$sb/data/halo/loras/paint/styles/ink.safetensors" && : >"$sb/data/halo/loras/paint/ink.safetensors"
snap image-lora image "a cat" --seed 2 --lora ink:0.8 --lora styles/ink.safetensors -o "$sb/out/l.png"
snap image-lora-missing image "a cat" --seed 2 --lora nope
# Another mode's request unloaded the model mid-job: say so, and never poll
# through /upstream, which would load it back.
printf '[{"model":"qwen3.6-35b","state":"ready"}]' >"$state/running.json"
snap image-lost image "a castle" --seed 4 -o "$sb/out/c.png"
check "a lost job is not polled" bash -c "! grep -q 'jobs/' '$state/requests.log'"
rm -f "$state/running.json"
printf '[{"model":"paint","state":"stopping"}]' >"$state/running.json"
snap image-stopping image "a castle" --seed 4 -o "$sb/out/c.png"
rm -f "$state/running.json"
snap image-wrong-ext image "a castle" --seed 4 -o "$sb/out/c.json"
check "a wrong extension is refused before any job" bash -c "! grep -q 'img_gen' '$state/requests.log'"
h image "a castle" --seed 4 -o "$sb/out/noext" >/dev/null
check "a name with no extension gets one" test -f "$sb/out/noext.png"
h image "same second" --seed 4 -o "$sb/out/same/" >/dev/null; h image "same second" --seed 4 -o "$sb/out/same/" >/dev/null
expect "results never overwrite each other" "$(find "$sb/out/same/" -maxdepth 1 -name '*.png' | wc -l | tr -d ' ')" "2"
# SIGTERM (an MCP client cancelling its call) cancels the job on the server.
reset_calls
env -i PATH="$stub:$PATH" HOME="$sb/home" XDG_CONFIG_HOME="$sb/cfg" XDG_DATA_HOME="$sb/data" HALO_GTT_GIB=112 \
  HALO_THREADS=16 HALO_PORT="$port" bash "$halo" image "slow castle" --seed 1 </dev/null >/dev/null 2>&1 &
gpid=$!
for _ in $(seq 50); do grep -q 'jobs/' "$state/requests.log" 2>/dev/null && break; sleep 0.1; done
check "a running job keeps a busy marker for the guard" bash -c "ls '$sb/data/halo/busy/' | grep -q '^paint\.'"
pkill -TERM -P "$gpid" 2>/dev/null; kill -TERM "$gpid" 2>/dev/null; wait "$gpid" 2>/dev/null
check "SIGTERM cancels the job on the server" grep -q 'jobs/job[0-9]*/cancel' "$state/requests.log"
check "and clears the busy marker" bash -c "! ls '$sb/data/halo/busy/' 2>/dev/null | grep -q ."
snap image-bad-size image "x" --size big
snap image-no-prompt image
snap image-video-slot image "x" --slot coder
snap video-no-slot video "waves"
# Two image slots on one model share one process, and so one LoRA folder.
h slots add paint2 --kind image >/dev/null
h models select paint2 sd-turbo >/dev/null
h _regen >/dev/null
check "the shared process uses the first slot's LoRA folder" grep -q "lora-model-dir '$sb/data/halo/loras/paint'" "$sb/cfg/halo/llama-swap.yaml"
snap image-lora-shared image "a cat" --slot paint2 --seed 2 --lora ink -o "$sb/out/l2.png"
h slots rm paint2 --yes >/dev/null
h _regen >/dev/null
snap video-both-lengths video "waves" --seconds 4 --frames 97
snap mode-idle mode
printf '[{"model":"qwen3.6-35b","state":"ready"}]' >"$state/running.json"
snap mode-text mode
snap mode-json --json mode
printf '[{"model":"paint","state":"ready"}]' >"$state/running.json"
snap mode-image mode
snap mode-switch mode text
snap mode-bad mode painting
rm -f "$state/running.json"

echo "Hub"
ready
snap search --json models search widget
snap search-text models search widget
snap discover --json models discover widget
snap info --json models info acme/Widget-7B-GGUF
snap info-text models info acme/Widget-7B-GGUF
snap readme models readme acme/Widget-7B-GGUF
snap quants-repo --json models quants acme/Widget-7B-GGUF
snap quants-repo-text models quants acme/Widget-7B-GGUF
snap info-missing models info acme/Nope-GGUF
snap add --json --yes models add coder acme/Widget-7B-GGUF widget-7b
h models select coder widget-7b >/dev/null
snap upgrades --json models upgrades
snap upgrades-text models upgrades
h models select coder qwen3.6-35b >/dev/null
snap forget --json --yes models forget widget-7b

echo "Telemetry"
ready
SNAP_FILTER="sed -E s/\"ts\":.[0-9.]+/\"ts\":TS/" snap telemetry --json telemetry
snap telemetry-text telemetry
# top redraws a terminal; without one it says what to use instead.
snap top-no-terminal top
snap top-bad-interval top soon
# The studio (SwarmUI on ComfyUI) is not installed in the sandbox: status says
# so, and opening it says how to install it, before touching the router.
snap swarm-status swarm status
snap swarm-status-json swarm status --json
snap swarm-not-installed swarm --no-browser
snap swarm-bad-sub swarm frobnicate
snap history-empty history
snap history-json --json history --since 600 --points 10
snap history-bad history --since x
snap guard-once guard --once
snap monitor-status monitor status
snap monitor-enable monitor enable
snap monitor-status-on monitor status
snap monitor-disable monitor disable

echo "Bench history"
ready
mkdir -p "$sb/data/halo"
printf '%s\n' \
  '{"ts":1763460000,"kind":"bench","slot":"coder","model":"qwen3.6-35b","quant":"UD-Q5_K_XL","llama_cpp":"abc1234","n_prompt":512,"n_gen":0,"n_depth":0,"avg_ts":812.5,"stddev_ts":3.1}' \
  '{"ts":1763460000,"kind":"bench","slot":"coder","model":"qwen3.6-35b","quant":"UD-Q5_K_XL","llama_cpp":"abc1234","n_prompt":0,"n_gen":128,"n_depth":0,"avg_ts":71.2,"stddev_ts":0.4}' \
  '{"ts":1763463600,"kind":"bench-ctx","slot":"fast","model":"qwen3.6-35b","quant":"UD-Q5_K_XL","llama_cpp":"abc1234","n_prompt":0,"n_gen":64,"n_depth":65536,"avg_ts":33.0,"stddev_ts":0}' \
  >"$sb/data/halo/bench.jsonl"
SNAP_FILTER="sed -E s/[0-9]{4}-[0-9]{2}-[0-9]{2}.[0-9]{2}:[0-9]{2}/DATE/g" snap bench-history bench history
snap bench-history-json --json bench history coder

echo "Clients"
ready
snap export-litellm export litellm
snap export-openwebui export openwebui
snap export-env export env
snap mcp-print-config mcp --print-config
snap slots-list slots list
snap slots-json --json slots

echo "Profiles"
ready
h profile save one --note "first" >/dev/null
h models select fast none-fast >/dev/null
snap profile-diff profile diff one

echo "Setup (whisper and stable-diffusion only)"
ready
mkdir -p "$sb/fakebin"
cat >"$sb/fakebin/cmake" <<'STUB'
#!/usr/bin/env bash
if [ "$1" = "--build" ]; then
  dir="$2"; t=""; shift 2
  while [ $# -gt 0 ]; do [ "$1" = --target ] && t="$2"; shift; done
  mkdir -p "$dir/bin"
  for b in ${t:-llama-server llama-bench}; do printf '#!/bin/sh\necho %s\n' "$b" >"$dir/bin/$b"; chmod +x "$dir/bin/$b"; done
fi
exit 0
STUB
printf '#!/bin/sh\nexit 0\n' >"$sb/fakebin/ninja"; printf '#!/bin/sh\nexit 0\n' >"$sb/fakebin/cc"
chmod +x "$sb/fakebin"/*
for r in whisper sd; do
  git init -q -b master "$sb/src-$r" && git -C "$sb/src-$r" -c user.email=t@t -c user.name=t commit -q --allow-empty -m init
done
SNAP_FILTER="grep -v ^systemctl" \
  HALO_TEST_ENV="HALO_WHISPER_REPO=file://$sb/src-whisper HALO_SD_REPO=file://$sb/src-sd" \
  PATH="$sb/fakebin:$PATH" snap setup-whisper-only setup --whisper-only
check "whisper-server installed" test -x "$sb/data/halo/bin/whisper-server"
PATH="$sb/fakebin:$PATH" HALO_TEST_ENV="HALO_SD_REPO=file://$sb/src-sd" snap setup-sd-only setup --sd-only
check "sd-server installed" test -x "$sb/data/halo/bin/sd-server"
snap setup-bad-combo setup --whisper-only --with-hf
snap setup-unknown setup --frobnicate

echo "Help and version"
snap version version
snap help help
# Every topic is recorded once, under its first name; each other name it
# answers to must print exactly the same.
while IFS='|' read -r primary aliases; do
  snap "help-$primary" help "$primary"
  for a in ${aliases//|/ }; do
    expect "help $a is help $primary" "$(run help "$a")" "$(run help "$primary")"
  done
done < <(PYTHONDONTWRITEBYTECODE=1 python3 -c 'import sys; sys.path.insert(0, sys.argv[1]); from halo.helptext import TOPICS
print("\n".join(sorted(TOPICS)))' "$repo/src")
snap help-unknown help nosuchtopic
for c in setup models bench export profile logs; do
  expect "$c --help is help $c" "$(run "$c" --help)" "$(run help "$c")"
done

snap version-flag --version
snap help-short -h
expect "--help is -h" "$(run --help)" "$(run -h)"

echo "GUI entry point"
if /usr/bin/python3 -c 'import PyQt6.QtWidgets' 2>/dev/null; then
  snap gui-help gui --help
else
  echo "  skip  gui-help (no PyQt6)"
fi

echo "MCP tools against the router"
ready
printf '[{"model":"qwen3.6-35b","state":"ready"}]' >"$state/running.json"
printf '%s\n' '{"ts":1763460000,"kind":"bench","slot":"coder","model":"qwen3.6-35b","quant":"UD-Q5_K_XL","llama_cpp":"abc1234","n_prompt":0,"n_gen":128,"n_depth":0,"avg_ts":71.2,"stddev_ts":0.4}' \
  >"$sb/data/halo/bench.jsonl"
# snap reads stdin from /dev/null; MCP needs the request, so feed it directly.
mcpsnap() {
  local name="$1" tool="$2" args="$3"; shift 3
  reset_calls
  local req out rc
  req=$(jq -cn --arg t "$tool" --argjson a "$args" \
    '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":$t,"arguments":$a}}')
  out=$(printf '%s\n' "$req" | env -i PATH="$stub:$PATH" HOME="$sb/home" XDG_CONFIG_HOME="$sb/cfg" XDG_DATA_HOME="$sb/data" \
      USER=tester HALO_GTT_GIB=112 HALO_THREADS=16 HALO_PORT="$port" HALO_SYSFS_ROOT="$sysfs" \
      PYTHONDONTWRITEBYTECODE=1 bash "$halo" mcp "$@" 2>"$sb/stderr"); rc=$?
  # The tool result is JSON inside a text block: unwrap it so the snapshot
  # shows what halo returned, not escaped quotes.
  local body
  body=$(jq -r '.result.content[0].text // . | if type == "string" then (fromjson? // .) else . end' <<<"$out" 2>/dev/null \
    | jq -S '.' 2>/dev/null || printf '%s' "$out")
  local got
  got=$(printf 'mcp %s %s %s\nrc=%s\nisError=%s\n--- result\n%s\n' "$tool" "$args" "$*" "$rc" \
        "$(jq -r '.result.isError // false' <<<"$out")" "$body"
        [ -s "$calls" ] && printf -- '--- calls\n%s\n' "$(cat "$calls")"
        [ -s "$state/requests.log" ] && printf -- '--- router\n%s\n' "$(cat "$state/requests.log")"
        true)
  got=$(printf '%s\n' "$got" | norm | ${SNAP_FILTER:-cat})
  local file="$snapdir/mcp-$name.txt"
  if [ "${UPDATE:-0}" = "1" ]; then
    printf '%s\n' "$got" >"$file"; echo "  WROTE mcp-$name"; pass=$(( pass + 1 )); return
  fi
  if [ ! -f "$file" ]; then
    echo "  FAIL  mcp-$name (no recording; run with UPDATE=1)"; fail=$(( fail + 1 )); return
  fi
  if diff -u "$file" <(printf '%s\n' "$got") >"$sb/diff"; then
    echo "  PASS  mcp-$name"; pass=$(( pass + 1 ))
  else
    echo "  FAIL  mcp-$name"; sed 's/^/        /' "$sb/diff"; fail=$(( fail + 1 ))
  fi
}
SNAP_FILTER="sed -E s/\"(total|available|swap_total|swap_used)\":.[0-9]+/\"\1\":N/" mcpsnap status halo_status '{}'
mcpsnap list-slots list_slots '{}'
mcpsnap catalog-fast catalog '{"slot":"fast"}'
mcpsnap ask ask_slot '{"slot":"coder","prompt":"ping","system":"terse","max_tokens":8}'
SNAP_FILTER="sed -E s/\"ts\":.[0-9.]+/\"ts\":TS/" mcpsnap telemetry telemetry '{}'
mcpsnap plan memory_plan '{}'
mcpsnap bench-history bench_history '{"slot":"coder"}'
mcpsnap logs router_logs '{"lines":5}'
mcpsnap start start_router '{}' --allow-mutations
mcpsnap stop stop_router '{}' --allow-mutations
mcpsnap select select_model '{"slot":"fast","model":"none-fast"}' --allow-mutations
mcpsnap load load_slot '{"slot":"coder"}' --allow-mutations
mcpsnap unload unload '{"slot":"all"}' --allow-mutations
mcpsnap select-refused select_model '{"slot":"fast","model":"none-fast"}'
gen_ready
SNAP_FILTER="sed -E s/[0-9]{8}-[0-9]{6}/STAMP/g" mcpsnap image generate_image "{\"prompt\":\"a lighthouse\",\"width\":512,\"height\":512,\"seed\":5,\"out\":\"$sb/home/mcp/\"}"
check "generate_image attaches the picture" bash -c "printf '%s\n' '{\"jsonrpc\":\"2.0\",\"id\":1,\"method\":\"tools/call\",\"params\":{\"name\":\"generate_image\",\"arguments\":{\"prompt\":\"x\",\"seed\":1,\"out\":\"$sb/home/mcp/x.png\"}}}' \
  | env -i PATH='$stub:$PATH' HOME='$sb/home' XDG_CONFIG_HOME='$sb/cfg' XDG_DATA_HOME='$sb/data' HALO_PORT='$port' \
    bash '$halo' mcp | jq -e '.result.content[1] | .type == \"image\" and .data == \"UE5HREFUQQ==\"'"
mcpsnap image-no-prompt generate_image '{"prompt":""}'
: >"$sb/home/precious.txt"
mcpsnap image-out-exists generate_image "{\"prompt\":\"x\",\"out\":\"$sb/home/precious.txt\"}"
check "an MCP call never replaces a file" test ! -s "$sb/home/precious.txt"
# A model's tool call saves only inside home, never in a hidden folder.
mcpsnap image-out-outside generate_image "{\"prompt\":\"x\",\"out\":\"$sb/elsewhere/\"}"
mcpsnap image-out-hidden generate_image "{\"prompt\":\"x\",\"out\":\"$sb/home/.config/x.png\"}"
check "an MCP call writes nothing outside home or in hidden folders" \
  bash -c "test ! -e '$sb/elsewhere' && test ! -e '$sb/home/.config/x.png'"
# The first image slot whose model is on disk is used, not merely the first.
h slots rm paint --yes >/dev/null
h slots add early --kind image >/dev/null && h models select early minimax-h3-image >/dev/null
h slots add paint --kind image >/dev/null && h models select paint sd-turbo >/dev/null
rm -rf "$sb/data/halo/models/early"
h _regen >/dev/null
out=$(h --json image "x" --seed 1 -o "$sb/mcp/")
expect "a slot that is not downloaded is skipped" "$(jq -r .slot <<<"$out")" "paint"
h slots rm early --yes >/dev/null
mcpsnap video-no-slot generate_video '{"prompt":"waves","seconds":4}'
mcpsnap video-bad-seconds generate_video '{"prompt":"waves","seconds":600}'

echo "Settings with no other test"
ready
HALO_TEST_ENV="HALO_NO_MMAP=1" h _regen >/dev/null
check "HALO_NO_MMAP=1 adds --load-mode none" grep -q -- '--load-mode none' "$sb/cfg/halo/llama-swap.yaml"
h _regen >/dev/null
check "and it is absent by default" bash -c "! grep -q -- --load-mode '$sb/cfg/halo/llama-swap.yaml'"
HALO_TEST_ENV="HALO_MEMORY_MAX=99G" h restart >/dev/null
check "HALO_MEMORY_MAX sets the unit's MemoryHigh" grep -qx 'MemoryHigh=99G' "$sb/cfg/systemd/user/halo-swap.service"
h --json config --set HALO_MEASURED_PP=500 >/dev/null
expect "HALO_MEASURED_PP is stored" "$(h --json config --show | jq -r '.settings[] | select(.key == "HALO_MEASURED_PP") | .value')" "500"
HALO_TEST_ENV="HALO_SEARCH_DETAIL=1" snap search-detail-1 models search widget

echo "New in 3.0"
ready
for sh in fish bash zsh; do snap "completions-$sh" completions "$sh"; done
snap completions-bad completions tcsh
snap complete-top _complete words ""
snap complete-models _complete words models ""
snap complete-pull _complete words models pull ""
snap complete-export _complete words export ""
snap complete-bench _complete words bench ""
snap complete-spec _complete words models spec coder ""
snap complete-clean _complete words models clean ""
snap complete-kind _complete words slots add x --kind ""
snap complete-export-write _complete words export opencode ""
h models pull >/dev/null; rc=$?; expect "models pull with no slot is a usage error" "$rc" "2"
h models forget >/dev/null; rc=$?; expect "models forget with no id is a usage error" "$rc" "2"
command -v fish >/dev/null && { h completions fish >"$sb/c.fish"; check "the fish script parses" fish -n "$sb/c.fish"; }
h completions bash >"$sb/c.bash"; check "the bash script parses" bash -n "$sb/c.bash"
for t in codex qwen-code claude-code; do snap "export-$t" export "$t"; done
mkdir -p "$sb/home/.qwen"
echo '{"theme":"dark","modelProviders":{"openai":[{"id":"other","baseUrl":"http://x/v1","envKey":"X"}]},"model":{"name":"other"}}' \
  >"$sb/home/.qwen/settings.json"
h --yes export qwen-code --write >/dev/null
q="$sb/home/.qwen/settings.json"
check "qwen-code keeps your other settings" jq -e '.theme == "dark"' "$q"
check "and your other providers" jq -e '.modelProviders.openai | map(.id) | index("other") != null' "$q"
check "adds halo's slots" jq -e '.modelProviders.openai | map(.id) | index("coder") != null' "$q"
check "and keeps your default model" jq -e '.model.name == "other"' "$q"
h --yes export qwen-code --write >/dev/null
expect "writing again does not duplicate halo's entries" "$(jq '[.modelProviders.openai[] | select(.envKey == "HALO_API_KEY")] | length' "$q")" "3"
h _regen
check "vision is off by default" bash -c "! grep -q -- --mmproj '$sb/cfg/halo/llama-swap.yaml'"
: >"$sb/data/halo/models/coder/mmproj-F16.gguf"
jq '."qwen3.6-35b".files += ["mmproj-F16.gguf"]' "$sb/cfg/halo/resolved.json" >"$sb/r" && mv "$sb/r" "$sb/cfg/halo/resolved.json"
HALO_TEST_ENV="HALO_VISION=1" h _regen
check "HALO_VISION=1 adds the projector" grep -q -- "--mmproj '$sb/data/halo/models/coder/mmproj-F16.gguf'" "$sb/cfg/halo/llama-swap.yaml"
rm "$sb/data/halo/models/coder/mmproj-F16.gguf"
HALO_TEST_ENV="HALO_VISION=1" h _regen
check "but only once it is downloaded" bash -c "! grep -q -- --mmproj '$sb/cfg/halo/llama-swap.yaml'"
printf '[{"model":"qwen3.6-35b","state":"ready"}]' >"$state/running.json"
printf 'PNGDATA' >"$sb/pic.png"
reset_calls
h ask coder "what is this" --image "$sb/pic.png" >/dev/null
check "ask --image sends the image" grep -q '"url": "data:image/png;base64,UE5HREFUQQ=="' "$state/requests.log"
check "with the prompt as text" grep -q '"text": "what is this"' "$state/requests.log"
snap ask-image-missing ask coder hi --image "$sb/nope.png"
snap usage usage
snap usage-json --json usage
rm -f "$state/running.json"
mkdir -p "$sb/data/halo/bin"
cat >"$sb/data/halo/bin/llama-bench" <<'STUB'
#!/usr/bin/env bash
# A stand-in llama-bench for the sweep: rows for every ubatch it is given.
kv=f16; ubs=512
while [ $# -gt 0 ]; do case "$1" in -ctk) kv="$2"; shift ;; -ub) ubs="$2"; shift ;; esac; shift; done
for ub in ${ubs//,/ }; do
  pp=$(( 600 + ub / 8 )); tg=70; [ "$kv" = q8_0 ] && tg=72
  printf '{"n_ubatch":%s,"type_k":"%s","type_v":"%s","n_prompt":512,"n_gen":0,"n_depth":0,"avg_ts":%s}\n' "$ub" "$kv" "$kv" "$pp"
  printf '{"n_ubatch":%s,"type_k":"%s","type_v":"%s","n_prompt":0,"n_gen":128,"n_depth":0,"avg_ts":%s}\n' "$ub" "$kv" "$kv" "$tg"
done
STUB
chmod +x "$sb/data/halo/bin/llama-bench"
snap bench-sweep bench sweep coder
snap bench-sweep-apply --yes bench sweep coder --apply
expect "the best is applied" "$(jq -c '.overrides."qwen3.6-35b"' "$sb/cfg/halo/models.user.json")" \
  '{"ubatch":"2048","cache_type_k":"q8_0","cache_type_v":"q8_0"}'
check "and recorded in the history" grep -q '"kind":"sweep"' "$sb/data/halo/bench.jsonl"

echo "Review fixes"
ready
: >"$calls"
h restart >/dev/null
# A deliberate restart clears systemd's start limit first: otherwise a few
# restarts within 300 s leave the unit failed with start-limit-hit.
expect "restart clears the start limit, then restarts" \
  "$(grep -o -E 'systemctl --user (reset-failed|restart) halo-swap.service' "$calls" | cut -d' ' -f3 | paste -sd' ')" \
  "reset-failed restart"
h stop >/dev/null; : >"$calls"
h start >/dev/null
expect "start clears it too" \
  "$(grep -o -E 'systemctl --user (reset-failed|start) halo-swap.service' "$calls" | cut -d' ' -f3 | paste -sd' ')" \
  "reset-failed start"
HALO_TEST_ENV="SYSTEMCTL_FAIL=1" h stop >/dev/null; rc=$?
expect "a failing systemctl stop fails halo stop" "$rc" "4"
HALO_TEST_ENV="SYSTEMCTL_FAIL=1" h disable >/dev/null
h enable >/dev/null
HALO_TEST_ENV="SYSTEMCTL_FAIL=1" h disable >/dev/null; rc=$?
expect "and disable" "$rc" "4"
rm -f "$state"/enabled.*
out=$(HALO_TEST_ENV="SYSTEMCTL_FAIL=1" h enable); rc=$?
expect "and enable" "$rc" "4"
check "without claiming success" bash -c "! grep -q 'will start' <<<'$out'"
HALO_TEST_ENV="JOURNAL_RC=3" h logs --no-follow >/dev/null; rc=$?
expect "logs returns journalctl's exit code" "$rc" "3"
cp "$sb/cfg/halo/models.json" "$sb/models.json.keep"
echo '[1,2]' >"$sb/cfg/halo/models.json"
out=$(h doctor); rc=$?
expect "doctor survives a catalog that is not an object" "$rc" "0"
check "and says so" grep -q "not an object" <<<"$out"
cp "$sb/models.json.keep" "$sb/cfg/halo/models.json"
gcfg() {
  env -i PATH="$stub:$PATH" HOME="$sb/home" XDG_CONFIG_HOME="$sb/cfg" XDG_DATA_HOME="$sb/data" HALO_GTT_GIB=112 \
    HALO_PORT="$port" PYTHONDONTWRITEBYTECODE=1 bash "$halo" config >/dev/null 2>&1
}
printf '\n\n 3 \n\n\n\n\n\n\n' | gcfg
check "the guided config trims an answer's blanks" grep -qx 'HALO_IDLE_TTL=14400' "$sb/cfg/halo/config.env"
printf '\n\n\n\n\n\n\n\n8081' | gcfg
check "and a last line without a newline is no answer" bash -c "! grep -q HALO_PORT '$sb/cfg/halo/config.env'"

ready
mkdir -p "$sb/elsewhere" && mv "$sb/data/halo/models/coder" "$sb/elsewhere/coder"
ln -s "$sb/elsewhere/coder" "$sb/data/halo/models/coder"
h --yes models rm coder >/dev/null
check "models rm removes a slot directory that is a symlink" test ! -e "$sb/data/halo/models/coder"
check "but not what it points to" test -f "$sb/elsewhere/coder/q.gguf"
out=$(h --json models select --set); rc=$?
expect "a select usage error still ends the stream" "$(tail -n1 <<<"$out")" '{"ev":"done","rc":2}'
h "foo bar" >/dev/null; check "an unknown command is named in full" grep -q "unknown command: foo bar" "$sb/stderr"
h models --help "" >/dev/null; rc=$?
expect "models --help with an empty topic shows the models help" "$rc" "0"
out=$(HALO_TEST_ENV="OMP_NUM_THREADS=3" h --json config --show)
expect "the default thread count honours OMP_NUM_THREADS" \
  "$(jq -r '.settings[] | select(.key == "HALO_THREADS") | .default' <<<"$out")" "3"
h models flags qwen3.6-35b --set $'extra=--foo\n' >/dev/null; rc=$?
expect "extra flags with a trailing newline are refused" "$rc" "2"
HALO_TEST_ENV="HALO_GTT_GIB=64.5" h --json tune >/dev/null
check "a GTT that is not a whole number is reported" grep -q "HALO_GTT_GIB=64.5 is not a whole number" "$sb/stderr"

echo "Machine-dependent commands (shape only)"
ready
out=$(h --json tune); rc=$?
expect "tune --json exits 0" "$rc" "0"
check "tune --json lists items" jq -e '.items | length > 0' <<<"$out"
out=$(h --json doctor); rc=$?
check "doctor --json is JSON Lines" bash -c "jq -e . >/dev/null <<<'$(printf '%s' "$out" | tr -d "'")'"
check "doctor ends its stream" bash -c "tail -n1 <<<'$(printf '%s' "$out" | tr -d "'")' | jq -e '.ev == \"done\"'"

check "no command ever called sudo" test ! -e "$state/sudo.log"

finish
