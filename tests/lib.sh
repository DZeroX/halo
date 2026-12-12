# shellcheck shell=bash
# Shared helpers for halo's shell tests. Source it; do not run it.
#
# Every helper works inside a throwaway sandbox ($sb) and runs halo under
# `env -i`, so your own config.env, slots and weights can never leak in.

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
repo="$(dirname "$here")"
halo="${HALO_BIN:-$repo/halo}"

sb=$(mktemp -d)
trap 'rm -rf "$sb"' EXIT
pass=0 fail=0

# Three slots sharing one model: the layout most cases start from.
# shellcheck disable=SC2034  # used by the suites that source this file
SHARED=$'SLOT_coder="qwen3.6-35b"\nSLOT_fast="qwen3.6-35b"\nSLOT_reason="qwen3.6-35b"'

free_port() { python3 -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1])'; }

# wait_http <url>: until something answers there (5 s at most), instead of a fixed sleep
wait_http() {
  local _
  for _ in $(seq 50); do curl -s -o /dev/null "$1" 2>/dev/null && return 0; sleep 0.1; done
  return 1
}

# The router config halo generated, and checks on it.
cfg() { cat "$sb/cfg/halo/llama-swap.yaml"; }
has() { grep -qF -- "$1" "$sb/cfg/halo/llama-swap.yaml"; }
lacks() { ! grep -qF -- "$1" "$sb/cfg/halo/llama-swap.yaml"; }
# jqe <filter> <json> [jq args...]: passes when the filter is truthy for that JSON
jqe() { local f="$1" j="$2"; shift 2; jq -e "$@" "$f" >/dev/null 2>&1 <<<"$j"; }

# test_catalog <dest>: the shipped catalog plus tests/fixtures/catalog-extra.json,
# models dropped from the shipped list that suites still use as examples
# (shared slots, cross-slot picks, MTP sidecars, include, over-budget).
test_catalog() {
  jq --slurpfile x "$here/fixtures/catalog-extra.json" '.models += $x[0].models' "$repo/models.json" >"$1"
}

# stage <slots.conf body> <file>...   (files relative to the models dir)
stage() {
  rm -rf "${sb:?}/cfg" "${sb:?}/data" "${sb:?}/home"
  mkdir -p "$sb/cfg/halo" "$sb/data/halo/models" "$sb/home"
  test_catalog "$sb/cfg/halo/models.json"
  printf '%s\n' "$1" >"$sb/cfg/halo/slots.conf"
  shift
  local f
  for f in "$@"; do
    mkdir -p "$(dirname "$sb/data/halo/models/$f")"
    : >"$sb/data/halo/models/$f"
  done
}

# resolve <id> <file>...   add the model's files to resolved.json
resolve() {
  local id="$1" r="$sb/cfg/halo/resolved.json"; shift
  [ -f "$r" ] || echo '{}' >"$r"
  printf '%s\n' "$@" | jq -R . | jq -s --arg id "$id" --slurpfile cur "$r" \
    '$cur[0] + {($id): {quant: "UD-Q5_K_XL", bytes: 1, files: .}}' >"$r.new" && mv "$r.new" "$r"
}

# run <args...> -> halo's stdout only; stderr goes to $sb/stderr, exit code to $rc
run() {
  env -i PATH="${TEST_PATH:-$PATH}" HOME="$sb/home" XDG_CONFIG_HOME="$sb/cfg" XDG_DATA_HOME="$sb/data" \
      HALO_GTT_GIB=112 HALO_THREADS=16 HALO_PORT="${TEST_PORT:-18999}" ${HALO_TEST_ENV:-} \
      bash "$halo" "$@" 2>"$sb/stderr" </dev/null
}

expect() {
  local name="$1" got="$2" want="$3"
  if [ "$got" = "$want" ]; then
    echo "  PASS  $name"; pass=$(( pass + 1 ))
  else
    echo "  FAIL  $name: got [$got], want [$want]"; fail=$(( fail + 1 ))
  fi
}

# check <name> <command...>: passes when the command succeeds
check() {
  local name="$1"; shift
  if "$@" >/dev/null 2>&1; then
    echo "  PASS  $name"; pass=$(( pass + 1 ))
  else
    echo "  FAIL  $name"; fail=$(( fail + 1 ))
  fi
}

finish() {
  echo
  echo "passed=$pass failed=$fail"
  [ "$fail" -eq 0 ]
}
