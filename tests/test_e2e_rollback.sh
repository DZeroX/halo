#!/usr/bin/env bash
# update and update --rollback with real llama.cpp builds.
#
#   HALO_E2E=1 bash tests/test_e2e_rollback.sh
#
# Opt-in: it builds llama.cpp with Vulkan three times (allow 15-40 minutes;
# ccache helps). Everything happens in a sandbox ($HALO_ROLLBACK_DIR, default
# ~/.cache/halo-e2e-rollback), removed afterwards; your own build is untouched.
# A local mirror of upstream stands in for GitHub so "the latest commit" can
# be moved: the first build is one commit behind, update moves it forward,
# rollback goes back, and a second rollback returns.
set -uo pipefail
[ "${HALO_E2E:-0}" = "1" ] || { echo "skipped: set HALO_E2E=1 to run (three real llama.cpp builds)"; exit 0; }

here="$(cd "$(dirname "$0")" && pwd)"
halo="${HALO_BIN:-$(dirname "$here")/halo}"
root="${HALO_ROLLBACK_DIR:-$HOME/.cache/halo-e2e-rollback}"
# Only ever delete a directory this test created (it leaves a marker).
if [ -e "$root" ] && [ ! -f "$root/.halo-test-sandbox" ]; then
  echo "refusing to use $root: it exists and was not created by this test"; exit 1
fi
pass=0 fail=0
expect() { if [ "$2" = "$3" ]; then echo "  PASS  $1"; pass=$((pass+1)); else echo "  FAIL  $1: got [$2], want [$3]"; fail=$((fail+1)); fi; }

rm -rf "$root"
mkdir -p "$root" && touch "$root/.halo-test-sandbox"
trap '[ "${KEEP:-0}" = 1 ] || rm -rf "$root"' EXIT

echo "Mirror of upstream llama.cpp, two commits deep"
git clone -q --bare --depth 2 https://github.com/ggml-org/llama.cpp "$root/mirror.git" || { echo "clone failed"; exit 1; }
git -C "$root/mirror.git" config uploadpack.allowAnySHA1InWant true
new=$(git -C "$root/mirror.git" rev-parse master)
old=$(git -C "$root/mirror.git" rev-parse master~1)
git -C "$root/mirror.git" update-ref refs/heads/master "$old"
echo "  old ${old:0:12}  new ${new:0:12}"

h() {
  env -i PATH="$PATH" HOME="$HOME" XDG_CONFIG_HOME="$root/cfg" XDG_DATA_HOME="$root/data" \
    HALO_THREADS="$(nproc)" HALO_LLAMA_CPP_REPO="file://$root/mirror.git" \
    HALO_LLAMA_SWAP_API="file:///nonexistent" bash "$halo" "$@" </dev/null
}
built() { git -C "$root/data/halo/llama.cpp" rev-parse HEAD; }
works() { grep -q "version" < <("$root/data/halo/bin/llama-server" --version 2>&1); }

echo "Build 1: the old commit"
h update >"$root/build1.log" 2>&1
expect "first build" "$(built)" "$old"
works && { echo "  PASS  llama-server runs"; pass=$((pass+1)); } || { echo "  FAIL  llama-server runs"; fail=$((fail+1)); }

echo "Build 2: update to the new commit"
git -C "$root/mirror.git" update-ref refs/heads/master "$new"
expect "update --check sees it" "$(h update --check --json | jq -r .llama_cpp.update)" "true"
h update >"$root/build2.log" 2>&1
expect "updated" "$(built)" "$new"
expect "old commit kept as the rollback target" "$(cat "$root/data/halo/last-known-good.sha")" "$old"
v_new=$("$root/data/halo/bin/llama-server" --version 2>&1 | grep -m1 version)

echo "Build 3: rollback"
h update --rollback --yes >"$root/build3.log" 2>&1
expect "rolled back" "$(built)" "$old"
v_old=$("$root/data/halo/bin/llama-server" --version 2>&1 | grep -m1 version)
[ "$v_old" != "$v_new" ] && { echo "  PASS  the binary really changed ($v_old)"; pass=$((pass+1)); } \
  || { echo "  FAIL  the binary did not change"; fail=$((fail+1)); }
expect "the new commit is now the target" "$(cat "$root/data/halo/last-known-good.sha")" "$new"

echo
echo "passed=$pass failed=$fail"
[ "$fail" -eq 0 ]
