#!/usr/bin/env bash
# Run every halo test suite. Exit code is non-zero if any fails.
#   bash tests/run_all.sh          # one suite after another
#   bash tests/run_all.sh -j       # all at once (each has its own sandbox and ports); output in order
#   GUI_PYTHON=python bash tests/run_all.sh   # the GUI suite with another Python (default /usr/bin/python3)
set -uo pipefail
# No bytecode in the repo from loading the scripts under test.
export PYTHONDONTWRITEBYTECODE=1
here="$(cd "$(dirname "$0")" && pwd)"
cd "$(dirname "$here")" || exit 1
parallel=0
[ "${1:-}" = "-j" ] && parallel=1
gui_python="${GUI_PYTHON:-/usr/bin/python3}"
# The export checks parse YAML with whatever python3 is first on PATH.
if ! python3 -c 'import yaml' 2>/dev/null; then
  echo "PyYAML is missing for $(command -v python3): run  pip install -r requirements-dev.txt" >&2
  exit 1
fi
logs=$(mktemp -d)
trap 'rm -rf "$logs"' EXIT

suites=(
  "bash tests/test_config.sh"
  "bash tests/test_json.sh"
  "bash tests/test_features.sh"
  "bash tests/test_commands.sh"
  "python3 tests/test_resolve.py"
  "python3 tests/test_catalog.py"
  "python3 tests/test_inventory.py"
  "python3 tests/test_docs.py"
  "bash tests/test_install.sh"
  "python3 tests/test_metrics.py"
  "bash tests/test_build_safety.sh"
  "python3 tests/test_guard_resolve.py"
  "bash tests/test_data_safety.sh"
  "bash tests/test_access.sh"
  "python3 tests/test_upstream.py"
  "python3 tests/test_studio.py"
)
if "$gui_python" -c 'import PyQt6.QtWidgets' 2>/dev/null; then
  suites+=("env QT_QPA_PLATFORM=offscreen $gui_python tests/test_gui_smoke.py")
else
  echo "== GUI smoke test skipped (no PyQt6 for $gui_python)"
fi

start() {  # start <n> <command...>: run a suite, its output and exit code under $logs/<n>
  local n="$1"; shift
  "$@" >"$logs/$n.log" 2>&1
  echo $? >"$logs/$n.rc"
}
report() {  # report <n> <command>
  local n="$1" r
  echo "== $2"
  tail -n 1 "$logs/$n.log"
  r=$(cat "$logs/$n.rc")
  # A failing suite shows what failed, not just its count.
  if [ "$r" -ne 0 ]; then grep -E -A8 '^\s*FAIL' "$logs/$n.log" | head -60; return 1; fi
}

rc=0
for i in "${!suites[@]}"; do
  # shellcheck disable=SC2086  # each entry is a command line, split on purpose
  if [ "$parallel" = 1 ]; then start "$i" ${suites[$i]} & else start "$i" ${suites[$i]}; report "$i" "${suites[$i]}" || rc=1; fi
done
if [ "$parallel" = 1 ]; then
  wait
  for i in "${!suites[@]}"; do report "$i" "${suites[$i]}" || rc=1; done
fi
exit "$rc"
