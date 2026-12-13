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
expect "the checkout is recorded" "$(cat "$sb/data/halo/source")" "$repo"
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

echo "Old catalog backups are pruned"
for d in 20260101-000000 20260201-000000 20260301-000000 20260401-000000 20260501-000000; do
  echo '{}' >"$sb/cfg/halo/models.json.$d.bak"
done
inst >/dev/null
expect "three backups are kept" "$(backups)" "3"
check "the newest ones" test -f "$sb/cfg/halo/models.json.20260501-000000.bak"
check "the oldest is gone" test ! -e "$sb/cfg/halo/models.json.20260101-000000.bak"
# halo setup and update prune the same way when they replace the catalog.
for d in 20260601-000000 20260701-000000; do echo '{}' >"$sb/cfg/halo/models.json.$d.bak"; done
echo '{}' >"$sb/cfg/halo/models.json.mine.bak"
XDG_CONFIG_HOME="$sb/cfg" XDG_DATA_HOME="$sb/data" python3 -c '
import sys
sys.path.insert(0, sys.argv[1] + "/src")
from halo.context import Halo
from halo.setup import prune_catalog_backups
h = Halo({})
h.catalog_file = h.config_dir + "/models.json"
prune_catalog_backups(h)' "$repo"
expect "setup keeps three dated backups" "$(find "$sb/cfg/halo" -name 'models.json.2026*.bak' | wc -l)" "3"
check "and the newest" test -f "$sb/cfg/halo/models.json.20260701-000000.bak"
check "a backup you named yourself is left alone" test -f "$sb/cfg/halo/models.json.mine.bak"

echo "Uninstall"
# A sudo that refuses and records: nothing here may ever reach for it.
mkdir -p "$sb/nosudo"
printf '#!/bin/sh\necho "sudo $*" >>"%s/sudo.log"\nexit 1\n' "$sb" >"$sb/nosudo/sudo"
chmod +x "$sb/nosudo/sudo"
unin() {
  env -i PATH="$sb/nosudo:$PATH" HOME="$sb/home" XDG_CONFIG_HOME="$sb/cfg" XDG_DATA_HOME="$sb/data" \
    bash "$sb/data/halo/uninstall.sh" "$@" 2>&1
}
mkdir -p "$sb/data/halo/models/coder" "$sb/cfg/halo"
echo w >"$sb/data/halo/models/coder/w.gguf"
echo 'HALO_PORT=8080' >"$sb/cfg/halo/config.env"
mkdir -p "$sb/cfg/opencode"
echo '{"provider":{"halo":{}}}' >"$sb/cfg/opencode/opencode.jsonc"
echo '{}' >"$sb/cfg/opencode/opencode.jsonc.halo-backup-20261127-120000"
out=$(unin --dry-run </dev/null)
check "the report lists OpenCode's config that names halo" grep -qF "$sb/cfg/opencode/opencode.jsonc" <<<"$out"
check "and says one client's backup is beside it" grep -q "Backups from before halo changed them" <<<"$out"
check "but never removes them" test -f "$sb/cfg/opencode/opencode.jsonc.halo-backup-20261127-120000"
check "dry run removes nothing" test -x "$sb/data/halo/halo"
check "dry run keeps the models" test -f "$sb/data/halo/models/coder/w.gguf"
check "dry run says so" grep -q "dry run" <<<"$out"
out=$(yes y | unin --keep-models)
check "keep-models keeps the weights" test -f "$sb/data/halo/models/coder/w.gguf"
check "but removes the program" test ! -e "$sb/data/halo/halo"
check "and the launcher" test ! -e "$sb/home/.local/bin/halo"
check "and the config" test ! -e "$sb/cfg/halo/config.env"
inst >/dev/null
out=$(yes y | unin)
check "a full uninstall removes the data dir" test ! -e "$sb/data/halo"
check "sudo was never called" test ! -e "$sb/sudo.log"

echo
echo "passed=$pass failed=$fail"
[ "$fail" -eq 0 ]
