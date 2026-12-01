#!/usr/bin/env bash
# Run every halo test suite. Exit code is non-zero if any fails.
#   bash tests/run_all.sh
set -uo pipefail
# No bytecode in the repo from loading the scripts under test.
export PYTHONDONTWRITEBYTECODE=1
here="$(cd "$(dirname "$0")" && pwd)"
cd "$(dirname "$here")" || exit 1
rc=0
# The export checks parse YAML with whatever python3 is first on PATH.
if ! python3 -c 'import yaml' 2>/dev/null; then
  echo "PyYAML is missing for $(command -v python3): run  pip install -r requirements-dev.txt" >&2
  exit 1
fi
log=$(mktemp)
trap 'rm -f "$log"' EXIT
run() {
  echo "== $*"
  "$@" >"$log" 2>&1
  local r=$?
  tail -n 1 "$log"
  # A failing suite shows what failed, not just its count.
  if [ "$r" -ne 0 ]; then grep -E -A8 '^\s*FAIL' "$log" | head -60; rc=1; fi
}
run bash tests/test_config.sh
run bash tests/test_json.sh
run bash tests/test_features.sh
run bash tests/test_commands.sh
run bash tests/test_diff.sh
run python3 tests/test_resolve.py
run python3 tests/test_catalog.py
run python3 tests/test_inventory.py
run python3 tests/test_docs.py
run bash tests/test_install.sh
run python3 tests/test_metrics.py
run bash tests/test_build_safety.sh
run python3 tests/test_guard_resolve.py
run bash tests/test_data_safety.sh
run bash tests/test_access.sh
if /usr/bin/python3 -c 'import PyQt6.QtWidgets' 2>/dev/null; then
  run env QT_QPA_PLATFORM=offscreen /usr/bin/python3 tests/test_gui_smoke.py
else
  echo "== GUI smoke test skipped (no PyQt6)"
fi
exit "$rc"
