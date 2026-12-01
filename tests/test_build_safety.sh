#!/usr/bin/env bash
# Build, update and install safety, in a throwaway sandbox with stub builds:
# llama.cpp is built static and only self-contained binaries are installed;
# the rollback target moves only when a build installs; update --check
# reports the installed build; setup on an existing clone goes to the pin;
# the launcher ignores modules in the current directory; install.sh stages
# its copies and never leaves an empty fish completion; uninstall.sh is
# honest about symlinks and keeps LoRAs with the models.
#
#   bash tests/test_build_safety.sh
#
# No network, no real build: git works on local repositories, and cmake and
# readelf are stubs on the PATH.
set -uo pipefail
# shellcheck source=tests/lib.sh
. "$(dirname "$0")/lib.sh"
export PYTHONDONTWRITEBYTECODE=1

SLOTS=$'SLOT_coder="qwen3.6-35b"\nSLOT_fast="qwen3.6-35b"\nSLOT_reason="qwen3.6-35b"'
fb="$sb/fakebin"
mkdir -p "$fb"

# A llama.cpp "upstream": a local repository whose commits stand in for releases.
src="$sb/src"
newsrc() {
  rm -rf "$src"; mkdir -p "$src"
  git -C "$src" init -q -b master && git -C "$src" config user.email t@t && git -C "$src" config user.name t
  git -C "$src" config uploadpack.allowAnySHA1InWant true
  echo a >"$src/f" && git -C "$src" add f && git -C "$src" commit -qm A
}
commit() { echo "$1" >"$src/f" && git -C "$src" commit -qam "$1" && git -C "$src" rev-parse HEAD; }

# Stub cmake: logs its arguments; the "build" writes binaries that print the
# commit they came from and carry a marker ($sb/link: shared or static) the
# stub readelf reads. $sb/fail makes the build fail.
cat >"$fb/cmake" <<STUB
#!/usr/bin/env bash
echo "\$*" >>"$sb/cmake.args"
if [ "\$1" = "--build" ]; then
  [ -e "$sb/fail" ] && exit 1
  sha=\$(git -C "\$(dirname "\$2")" rev-parse HEAD)
  link=\$(cat "$sb/link" 2>/dev/null || echo static)
  mkdir -p "\$2/bin"
  for b in llama-server llama-bench whisper-server sd-server; do
    printf '#!/bin/sh\n# halo-test-%s\necho %s\n' "\$link" "\$sha" >"\$2/bin/\$b"; chmod +x "\$2/bin/\$b"
  done
fi
exit 0
STUB
# Stub readelf: a "shared" binary needs libllama.so.1 with a RUNPATH into the
# directory it sits in, as llama.cpp's default shared build does.
cat >"$fb/readelf" <<'STUB'
#!/usr/bin/env bash
f="${@: -1}"
if grep -q '^# halo-test-shared' "$f" 2>/dev/null; then
  echo " 0x0000000000000001 (NEEDED)             Shared library: [libllama-server-impl.so]"
  echo " 0x0000000000000001 (NEEDED)             Shared library: [libllama.so.1]"
  echo " 0x0000000000000001 (NEEDED)             Shared library: [libc.so.6]"
  echo " 0x000000000000001d (RUNPATH)            Library runpath: [$(cd "$(dirname "$f")" && pwd):]"
elif grep -q '^# halo-test-static' "$f" 2>/dev/null; then
  echo " 0x0000000000000001 (NEEDED)             Shared library: [libvulkan.so.1]"
  echo " 0x0000000000000001 (NEEDED)             Shared library: [libc.so.6]"
else
  echo "readelf: Error: Not an ELF file" >&2; exit 1
fi
STUB
printf '#!/bin/sh\nexit 0\n' >"$fb/ninja"; printf '#!/bin/sh\nexit 0\n' >"$fb/cc"
chmod +x "$fb"/*

upd() {
  env -i PATH="$fb:$PATH" HOME="$sb/home" XDG_CONFIG_HOME="$sb/cfg" XDG_DATA_HOME="$sb/data" \
    HALO_GTT_GIB=112 HALO_THREADS=2 HALO_PORT=18999 HALO_LLAMA_CPP_REPO="file://$src" HALO_LLAMA_CPP_UPSTREAM= \
    HALO_LLAMA_SWAP_API="file://$sb/none" ${HALO_TEST_ENV:-} bash "$halo" "$@" 2>"$sb/stderr" </dev/null
}
bin="$sb/data/halo/bin"
lkg() { cat "$sb/data/halo/last-known-good.sha" 2>/dev/null; }
# llama-swap is already installed, so update's refresh of it is the only network step, and it fails quietly.
fresh() {
  stage "$SLOTS"; newsrc; rm -f "$sb/cmake.args" "$sb/fail"; echo static >"$sb/link"
  mkdir -p "$bin"; printf '#!/bin/sh\necho "version: v1 (x)"\n' >"$bin/llama-swap"; chmod +x "$bin/llama-swap"
}

echo "llama.cpp is configured static (item 1, 7)"
fresh
shaA=$(git -C "$src" rev-parse HEAD)
upd update >/dev/null; rc=$?
expect "first update builds" "$rc" "0"
expect "binary from A" "$("$bin/llama-server")" "$shaA"
check "configured with -DBUILD_SHARED_LIBS=OFF" grep -q -- "-DBUILD_SHARED_LIBS=OFF" "$sb/cmake.args"
check "no release tag: a stale LLAMA_BUILD_NUMBER is dropped from the cache" grep -q -- "-ULLAMA_BUILD_NUMBER" "$sb/cmake.args"
git -C "$src" tag b777
rm -f "$sb/cmake.args"; commit A2 >/dev/null; git -C "$src" tag b778
upd update >/dev/null
check "a tagged commit passes its number" grep -q -- "-DLLAMA_BUILD_NUMBER=778" "$sb/cmake.args"
check "and does not drop it" bash -c "! grep -q -- -ULLAMA_BUILD_NUMBER '$sb/cmake.args'"

echo "A shared build is refused (item 1)"
fresh
upd update >/dev/null
shaA=$(git -C "$src" rev-parse HEAD)
echo shared >"$sb/link"
shaB=$(commit B)
out=$(upd update 2>&1); rc=$?
expect "the update fails" "$rc" "1"
check "and says the build is not self-contained" grep -q "not self-contained" "$sb/stderr"
check "naming the library from the build tree" grep -q "libllama.so.1" <<<"$out"
expect "the installed llama-server is untouched" "$("$bin/llama-server")" "$shaA"
expect "and still static" "$(sed -n 2p "$bin/llama-server")" "# halo-test-static"
expect "the installed commit is still A" "$(cat "$sb/data/halo/llama.cpp.installed")" "$shaA"
check "no rollback target from a refused build (item 2)" test ! -e "$sb/data/halo/last-known-good.sha"
out=$(upd --json update --check)
expect "check reports the installed A, not the clone's B (item 3)" "$(jq -r .llama_cpp.local <<<"$out")" "$shaA"
expect "and that B is available" "$(jq -r .llama_cpp.update <<<"$out")" "true"
expect "no rollback offered" "$(jq -r .llama_cpp.can_rollback <<<"$out")" "false"
echo static >"$sb/link"
upd update >/dev/null; rc=$?
expect "a static build of B installs" "$rc" "0"
expect "from B" "$("$bin/llama-server")" "$shaB"

echo "An older shared install is not called untouched (item 1)"
printf '#!/bin/sh\n# halo-test-shared\necho old\n' >"$bin/llama-server"
touch "$sb/fail"; commit C >/dev/null
out=$(upd update; cat "$sb/stderr")
check "the failed build warns that the old shared binaries may be affected" grep -q "older shared build" <<<"$out"
check "instead of calling them untouched" bash -c "! grep -q 'untouched and still work' <<<\"\$1\"" _ "$out"
rm -f "$sb/fail"

echo "The stale llama-cli is removed (item 1)"
fresh
mkdir -p "$bin"; printf '#!/bin/sh\n# halo-test-shared\n' >"$bin/llama-cli"; chmod +x "$bin/llama-cli"
out=$(upd update); rc=$?
expect "update succeeds" "$rc" "0"
check "llama-cli is gone" test ! -e "$bin/llama-cli"
check "and it says so" grep -q "removed the old llama-cli" <<<"$out"
check "llama-server and llama-bench are installed" test -x "$bin/llama-bench"

echo "The rollback target moves only when a build installs (item 2, 3, 10)"
fresh
shaA=$(git -C "$src" rev-parse HEAD)
upd update >/dev/null
shaB=$(commit B)
upd update >/dev/null
expect "A is the target after B installs" "$(lkg)" "$shaA"
touch "$sb/fail"; commit C >/dev/null
upd update >/dev/null; rc=$?
expect "C does not build" "$rc" "1"
expect "the target stays A" "$(lkg)" "$shaA"
expect "binaries still B" "$("$bin/llama-server")" "$shaB"
out=$(upd --json update --check)
expect "check reports B as installed" "$(jq -r .llama_cpp.local <<<"$out")" "$shaB"
expect "and offers the rollback to A" "$(jq -r .llama_cpp.can_rollback <<<"$out")" "true"
check "text check says an update is available, not up to date" grep -q "update available: ${shaB:0:12}" <<<"$(upd update --check)"
touch "$sb/fail"; upd update >/dev/null
expect "a second failed update still keeps A" "$(lkg)" "$shaA"
rm -f "$sb/fail"
git -C "$src" reset -q --hard "$shaB"
upd update >/dev/null
expect "a no-op update keeps A" "$(lkg)" "$shaA"
upd update --rollback --yes >/dev/null; rc=$?
expect "rollback to A works" "$rc" "0"
expect "binaries from A" "$("$bin/llama-server")" "$shaA"
expect "B is the target now" "$(lkg)" "$shaB"
expect "recorded atomically, one line" "$(wc -l <"$sb/data/halo/llama.cpp.installed")" "1"
check "no temp files left beside them" bash -c "! ls -A '$sb/data/halo' | grep -q '^\.llama.cpp.installed\.\|^\.last-known-good'"
check "setup.py writes those files with atomic_write only" bash -c "! grep -nE 'open\([^)]*(installed|lkg|known)[^)]*\"w\"' '$repo/src/halo/setup.py'"

echo "build_tree_deps (item 1)"
py() { env -i PATH="$PATH" PYTHONDONTWRITEBYTECODE=1 python3 -I -c 'import sys; sys.path.insert(0, sys.argv.pop(1)); exec(sys.argv.pop(1))' "$repo/src" "$@"; }
deps() {  # deps <PATH> <file> <tree>
  py 'import types, sys
from halo.setup import build_tree_deps
h = types.SimpleNamespace(environ={"PATH": sys.argv[1]})
print(",".join(build_tree_deps(h, sys.argv[2], sys.argv[3])))' "$@"
}
mkdir -p "$sb/tree/build/bin"
printf '#!/bin/sh\n# halo-test-shared\n' >"$sb/tree/build/bin/x"
printf '#!/bin/sh\n# halo-test-static\n' >"$sb/tree/build/bin/y"
got=$(deps "$fb" "$sb/tree/build/bin/x" "$sb/tree")
check "a shared build's libraries are found" grep -q "libllama-server-impl.so" <<<"$got"
check "and its RUNPATH into the tree" grep -q "RUNPATH $sb/tree/build/bin" <<<"$got"
check "but not libc" bash -c "! grep -q libc <<<'$got'"
expect "a static build passes" "$(deps "$fb" "$sb/tree/build/bin/y" "$sb/tree")" ""
expect "a RUNPATH elsewhere is fine" "$(deps "$fb" "$sb/tree/build/bin/x" "$sb/othertree")" "libllama-server-impl.so,libllama.so.1"
expect "no readelf: nothing to check" "$(deps "$sb/empty" "$sb/tree/build/bin/x" "$sb/tree")" ""
expect "not an ELF file: nothing to check" "$(deps "$fb" "$sb/tree/build/bin" "$sb/tree")" ""
if command -v readelf >/dev/null; then
  expect "the real readelf on a system binary" "$(deps "$(dirname "$(command -v readelf)")" /usr/bin/env /usr)" ""
fi

echo "setup on an existing clone with nothing installed goes to the pin (item 5)"
# Python-level: a full 'halo setup' checks system packages first.
fresh
shaA=$(git -C "$src" rev-parse HEAD)
shaB=$(commit B)
git clone -q "file://$src" "$sb/data/halo/llama.cpp"
app="$sb/app"; mkdir -p "$app"; cp "$repo/models.json" "$app/"
jq -n --arg r "file://$src" --arg c "$shaA" '{"llama.cpp": {repo: $r, commit: $c}}' >"$app/upstream.lock.json"
setup_llama() {  # setup_llama <update: 0|1>
  env -i PATH="$fb:$PATH" HOME="$sb/home" XDG_CONFIG_HOME="$sb/cfg" XDG_DATA_HOME="$sb/data" \
    HALO_SELF="$app/halo" HALO_GTT_GIB=112 HALO_THREADS=2 HALO_LLAMA_CPP_REPO="file://$src" HALO_LLAMA_CPP_UPSTREAM= \
    PYTHONDONTWRITEBYTECODE=1 python3 -I -c 'import sys; sys.path.insert(0, sys.argv[1])
from halo.context import Halo
from halo.output import HaloExit
from halo import setup
h = Halo({})
try:
    setup.setup_llama_cpp(h, update=sys.argv[2] == "1")
except HaloExit as e:
    sys.exit(e.code)' "$repo/src" "$1" >/dev/null 2>&1
}
setup_llama 0; rc=$?
expect "setup succeeds" "$rc" "0"
expect "and builds the pinned A, not master's B" "$("$bin/llama-server")" "$shaA"
setup_llama 0
expect "setup with A installed moves to master, as documented" "$("$bin/llama-server")" "$shaB"
expect "with A as the rollback target" "$(lkg)" "$shaA"
rm -rf "$sb/data/halo/llama.cpp.installed" "$bin/llama-server"
git -C "$sb/data/halo/llama.cpp" reset -q --hard "$shaA"
setup_llama 1
expect "update with nothing installed takes master" "$("$bin/llama-server")" "$shaB"

echo "A fresh stable-diffusion.cpp clone whose submodules fail is an error (item 13)"
fresh
sdsrc="$sb/sdsrc"; mkdir -p "$sdsrc"
git -C "$sdsrc" init -q -b master && git -C "$sdsrc" config user.email t@t && git -C "$sdsrc" config user.name t
git -C "$sdsrc" config uploadpack.allowAnySHA1InWant true
echo s >"$sdsrc/f" && git -C "$sdsrc" add f && git -C "$sdsrc" commit -qm S
shaS=$(git -C "$sdsrc" rev-parse HEAD)
jq -n --arg r "file://$sdsrc" --arg c "$shaS" '{"stable-diffusion.cpp": {repo: $r, commit: $c}}' >"$app/upstream.lock.json"
mkdir -p "$sb/badgit"
printf '#!/bin/sh\nfor a in "$@"; do [ "$a" = submodule ] && exit 1; done\nexec %s "$@"\n' "$(command -v git)" >"$sb/badgit/git"
chmod +x "$sb/badgit/git"
build_sd() {
  env -i PATH="$1:$fb:$PATH" HOME="$sb/home" XDG_CONFIG_HOME="$sb/cfg" XDG_DATA_HOME="$sb/data" \
    HALO_SELF="$app/halo" HALO_GTT_GIB=112 HALO_THREADS=2 HALO_SD_REPO="file://$sdsrc" \
    PYTHONDONTWRITEBYTECODE=1 python3 -I -c 'import sys; sys.path.insert(0, sys.argv[1])
from halo.context import Halo
from halo import setup
try:
    setup.build_sd(Halo({}))
except setup.BuildFailed as e:
    print("BuildFailed:", e); sys.exit(1)' "$repo/src" 2>&1
}
out=$(build_sd "$sb/badgit"); rc=$?
expect "the build stops" "$rc" "1"
check "with a submodule error" grep -q "BuildFailed: could not check out its submodules" <<<"$out"
check "nothing installed" test ! -e "$bin/sd-server"
rm -rf "$sb/data/halo/stable-diffusion.cpp"
out=$(build_sd "$sb/empty"); rc=$?
expect "with working submodules it builds" "$rc" "0"
check "sd-server installed" test -x "$bin/sd-server"
echo shared >"$sb/link"
out=$(build_sd "$sb/empty"); rc=$?
expect "a shared sd-server build is not installed" "$rc" "1"
check "because it needs its build tree" grep -q "needs files from its build tree" <<<"$out"
expect "the installed one stays" "$(sed -n 2p "$bin/sd-server")" "# halo-test-static"

echo "The launcher ignores modules in the current directory and PYTHONPATH (item 4)"
mkdir -p "$sb/cwd" "$sb/pp"
printf 'raise SystemExit("planted json.py was imported")\n' >"$sb/cwd/json.py"
printf 'raise SystemExit("planted re.py was imported")\n' >"$sb/pp/re.py"
out=$(cd "$sb/cwd" && env -i PATH="$PATH" PYTHONDONTWRITEBYTECODE=1 HOME="$sb/home" XDG_CONFIG_HOME="$sb/cfg" XDG_DATA_HOME="$sb/data" \
  PYTHONPATH="$sb/pp" bash "$halo" version 2>&1); rc=$?
expect "halo version runs" "$rc" "0"
check "and is halo's" grep -q "^halo " <<<"$out"
check "no planted module" bash -c "! grep -q planted <<<'$out'"
out=$(cd "$sb/cwd" && env -i PATH="$PATH" PYTHONDONTWRITEBYTECODE=1 HOME="$sb/home" XDG_CONFIG_HOME="$sb/cfg" XDG_DATA_HOME="$sb/data" \
  bash "$halo" --json doctor 2>&1)
check "a JSON command in that directory works too" bash -c "! grep -q planted <<<'$out'"
check "PYTHONDONTWRITEBYTECODE is still honoured" bash -c "! find '$repo/src' -name '*.pyc' -newer '$sb/cwd/json.py' | grep -q ."

echo "install.sh: staged copies and fish completion (item 8, 9)"
inst() {  # inst <repo dir> [extra PATH]
  env -i PATH="${2:+$2:}$PATH" HOME="$sb/home" XDG_CONFIG_HOME="$sb/cfg" XDG_DATA_HOME="$sb/data" \
    bash "$1/install.sh" 2>&1 </dev/null
}
rm -rf "${sb:?}/cfg" "${sb:?}/data" "${sb:?}/home"; mkdir -p "$sb/home"
mkdir -p "$sb/fish"; printf '#!/bin/sh\nexit 0\n' >"$sb/fish/fish"; chmod +x "$sb/fish/fish"
comp="$sb/cfg/fish/completions/halo.fish"
mkdir -p "$(dirname "$comp")"; : >"$comp"
out=$(inst "$repo" "$sb/fish"); rc=$?
expect "install succeeds" "$rc" "0"
check "an empty completion file (from a failed run) is treated as halo's and rewritten" \
  bash -c "head -n1 '$comp' | grep -q '^# halo completions'"
check "no staging copies left" bash -c "! ls -d '$sb/data/halo/'*.new '$sb/data/halo/'*.old 2>/dev/null | grep -q ."
check "the package is importable" test -f "$sb/data/halo/src/halo/cli.py"
check "the app is copied" test -d "$sb/data/halo/gui/halo_gui"
# A copy of the source whose halo cannot print completions.
copy="$sb/copy"; rm -rf "$copy"; mkdir -p "$copy"
(cd "$repo" && cp -r halo src gui halo-resolve halo-metrics halo-mcp models.json upstream.lock.json uninstall.sh install.sh "$copy/")
find "$copy" -name __pycache__ -prune -exec rm -rf {} +
sed -i '2i [ "${1:-}" = completions ] \&\& exit 1' "$copy/halo"
rm -f "$comp"
out=$(inst "$copy" "$sb/fish"); rc=$?
expect "install still succeeds" "$rc" "0"
check "a failed completion leaves no file behind" test ! -e "$comp"
check "nor a temp file" bash -c "! ls -A '$(dirname "$comp")' | grep -q ."
check "and says so" grep -q "could not write fish completion" <<<"$out"
echo '# my own' >"$comp"
inst "$repo" "$sb/fish" >/dev/null
expect "a completion file you wrote stays" "$(cat "$comp")" "# my own"
# An interrupted copy: an unreadable source file stops the install, and the
# installed package stays whole.
if [ "$(id -u)" != 0 ]; then
  cp -r "$repo/src" "$sb/src.bak"
  echo "# new" >"$copy/src/halo/zz_new.py"; chmod 000 "$copy/src/halo/zz_new.py"
  out=$(inst "$copy"); rc=$?
  chmod 644 "$copy/src/halo/zz_new.py"
  check "a failed copy fails the install" test "$rc" -ne 0
  check "the installed package is untouched" test -f "$sb/data/halo/src/halo/cli.py"
  check "and has none of the new files" test ! -e "$sb/data/halo/src/halo/zz_new.py"
  check "and still runs" bash -c "env -i PATH='$PATH' HOME='$sb/home' XDG_CONFIG_HOME='$sb/cfg' XDG_DATA_HOME='$sb/data' bash '$sb/data/halo/halo' version"
  check "no staging copy is left" test ! -e "$sb/data/halo/src.new"
fi

echo "uninstall.sh: symlinks, LoRAs and __pycache__ (item 6, 11)"
mkdir -p "$sb/nosudo"
printf '#!/bin/sh\necho "sudo $*" >>"%s/sudo.log"\nexit 1\n' "$sb" >"$sb/nosudo/sudo"
printf '#!/bin/sh\necho "$*" >>"%s/mktemp.log"\nexec %s "%s/reloc.XXXXXX"\n' "$sb" "$(command -v mktemp)" "$sb" >"$sb/nosudo/mktemp"
chmod +x "$sb/nosudo"/*
unin() {
  env -i PATH="$sb/nosudo:$PATH" HOME="$sb/home" XDG_CONFIG_HOME="$sb/cfg" XDG_DATA_HOME="$sb/data" \
    bash "$sb/data/halo/uninstall.sh" "$@" 2>&1
}
# --keep-models keeps LoRAs, removes __pycache__.
rm -rf "${sb:?}/data" "${sb:?}/cfg"; inst "$repo" >/dev/null; rm -rf "$sb/cfg/fish"
mkdir -p "$sb/data/halo/loras/image" "$sb/data/halo/__pycache__"
echo l >"$sb/data/halo/loras/image/style.safetensors"; echo x >"$sb/data/halo/__pycache__/x.pyc"
out=$(yes y | unin --keep-models)
check "LoRAs are listed with the models" grep -qF "$sb/data/halo/loras" <<<"$out"
check "kept with --keep-models" test -f "$sb/data/halo/loras/image/style.safetensors"
check "__pycache__ is removed" test ! -e "$sb/data/halo/__pycache__"
check "and the program" test ! -e "$sb/data/halo/halo"
# A models directory that is a symlink to a place halo would not remove.
rm -rf "${sb:?}/data" "${sb:?}/cfg" "$sb/bigdisk"; inst "$repo" >/dev/null; rm -rf "$sb/cfg/fish"
mkdir -p "$sb/bigdisk/weights/coder"; echo w >"$sb/bigdisk/weights/coder/w.gguf"
ln -s "$sb/bigdisk/weights" "$sb/data/halo/models"
out=$(yes y | unin)
check "the link is removed" test ! -L "$sb/data/halo/models"
check "and called a link" grep -qF "removed the link $sb/data/halo/models" <<<"$out"
check "its target is left" test -f "$sb/bigdisk/weights/coder/w.gguf"
check "and it says so" grep -qF "its target $sb/bigdisk/weights was left" <<<"$out"
check "never claims to have removed the models" bash -c "! grep -qF 'removed $sb/data/halo/models' <<<'$out'"
# A models link into a halo directory: its target is offered too.
rm -rf "${sb:?}/data" "${sb:?}/cfg" "$sb/bigdisk"; inst "$repo" >/dev/null; rm -rf "$sb/cfg/fish"
mkdir -p "$sb/bigdisk/halo/models/coder"; echo w >"$sb/bigdisk/halo/models/coder/w.gguf"
ln -s "$sb/bigdisk/halo/models" "$sb/data/halo/models"
out=$(printf 'y\nn\nn\nn\nn\nn\nn\n' | unin)
check "the target is offered" grep -qF "its target: $sb/bigdisk/halo/models" <<<"$out"
check "and kept on no" test -f "$sb/bigdisk/halo/models/coder/w.gguf"
check "saying it was left" grep -qF "its target $sb/bigdisk/halo/models was left" <<<"$out"
ln -s "$sb/bigdisk/halo/models" "$sb/data/halo/models"
out=$(yes y | unin)
check "and removed on yes" test ! -e "$sb/bigdisk/halo/models"
# The whole data dir a symlink: the uninstaller still runs from a copy.
rm -rf "${sb:?}/data" "${sb:?}/cfg" "$sb/bigdisk" "$sb/mktemp.log"; mkdir -p "$sb/bigdisk/halo" "$sb/data"
ln -s "$sb/bigdisk/halo" "$sb/data/halo"
inst "$repo" >/dev/null
out=$(yes y | unin)
check "a symlinked data dir: the uninstaller relocates itself first" test -s "$sb/mktemp.log"
check "removes the link" test ! -e "$sb/data/halo"
check "and, asked, its target" test ! -e "$sb/bigdisk/halo"
check "and finishes" grep -q "Done." <<<"$out"
check "sudo was never called" test ! -e "$sb/sudo.log"

finish
