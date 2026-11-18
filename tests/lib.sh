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
