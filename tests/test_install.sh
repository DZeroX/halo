#!/usr/bin/env bash
# install.sh, run against a throwaway HOME: it installs the files, and on an
# upgrade refreshes the config catalog with a backup, never touching your
# additions in models.user.json.
#
#   bash tests/test_install.sh
set -uo pipefail
# shellcheck source=tests/lib.sh
. "$(dirname "$0")/lib.sh"

inst() {
  env -i PATH="$PATH" HOME="$sb/home" XDG_CONFIG_HOME="$sb/cfg" XDG_DATA_HOME="$sb/data" \
    bash "$repo/install.sh" 2>&1 </dev/null
}
cat_file="$sb/cfg/halo/models.json"
backups() { find "$sb/cfg/halo" -name 'models.json.*.bak' 2>/dev/null | wc -l; }

echo "First install"
rm -rf "${sb:?}/cfg" "${sb:?}/data" "${sb:?}/home"; mkdir -p "$sb/home"
out=$(inst)
check "files installed" test -x "$sb/data/halo/halo"
check "shipped catalog installed" cmp -s "$repo/models.json" "$sb/data/halo/models.json"
check "PATH link made" test -L "$sb/home/.local/bin/halo"
check "config dir left to setup" test ! -e "$cat_file"
check "no catalog message" bash -c '! grep -q "Catalog updated" <<<"$1"' _ "$out"

echo "Upgrade with an up-to-date catalog"
mkdir -p "$sb/cfg/halo"
cp "$repo/models.json" "$cat_file"
out=$(inst)
expect "no backup made" "$(backups)" "0"
check "no catalog message" bash -c '! grep -q "Catalog updated" <<<"$1"' _ "$out"

echo "Upgrade with an old catalog"
jq '.updated = "2000-01-01"' "$repo/models.json" >"$cat_file"
old=$(cat "$cat_file")
printf '{"models":[{"id":"mine"}]}\n' >"$sb/cfg/halo/models.user.json"
user_before=$(cat "$sb/cfg/halo/models.user.json")
out=$(inst)
check "catalog replaced" cmp -s "$repo/models.json" "$cat_file"
expect "one backup made" "$(backups)" "1"
bak=$(find "$sb/cfg/halo" -name 'models.json.*.bak' | head -1)
expect "backup holds the old catalog" "$(cat "$bak")" "$old"
expect "your additions untouched" "$(cat "$sb/cfg/halo/models.user.json")" "$user_before"
check "says what it did" grep -q "Catalog updated: .*previous saved as models.json.*.bak" <<<"$out"

echo
echo "passed=$pass failed=$fail"
[ "$fail" -eq 0 ]
