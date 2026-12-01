#!/usr/bin/env bash
# Commands that write or delete your data: they never replace, delete or lose
# what they should not. Generation never overwrites a file (sidecars
# included); models clean keeps what saved profiles and not-yet-downloaded
# quants need; profile import/load are checked and atomic and leave
# HALO_LISTEN alone; settings read before a lock wait are re-read; client
# configs that are symlinks stay symlinks; the MCP server takes only picture
# files from your home folder.
#
#   bash tests/test_data_safety.sh
#
# Everything runs in a sandbox (HOME and XDG_* point into a temp dir) against
# a fake router; nothing of yours is read or written.
set -uo pipefail
# shellcheck source=tests/lib.sh
. "$(dirname "$0")/lib.sh"
export PYTHONDONTWRITEBYTECODE=1
fixtures="$here/fixtures"
SHARED=$'SLOT_coder="qwen3.6-35b"\nSLOT_fast="qwen3.6-35b"\nSLOT_reason="qwen3.6-35b"'
M="$sb/data/halo/models"
P="$sb/cfg/halo/profiles"

free_port() { python3 -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1])'; }
port=$(free_port)
state="$sb/state" stub="$sb/stub"
mkdir -p "$state" "$stub"
# systemctl: no unit is running, and nothing is ever started.
printf '#!/bin/sh\n[ "$2" = is-active ] || [ "$1" = is-active ] && exit 3\nexit 0\n' >"$stub/systemctl"
chmod +x "$stub/systemctl"
export TEST_PATH="$stub:$PATH" TEST_PORT="$port"
python3 "$fixtures/fake_router.py" 127.0.0.1 "$port" "$state" & router_pid=$!
trap 'kill $router_pid 2>/dev/null; rm -rf "$sb"' EXIT
for _ in $(seq 50); do curl -fs "http://127.0.0.1:$port/running" >/dev/null 2>&1 && break; sleep 0.1; done

# py <code>: Python with halo importable, in the sandbox's environment.
py() {
  env -i PATH="$TEST_PATH" HOME="$sb/home" XDG_CONFIG_HOME="$sb/cfg" XDG_DATA_HOME="$sb/data" \
      HALO_GTT_GIB=112 HALO_THREADS=16 HALO_PORT="$port" PYTHONPATH="$repo/src" PYTHONDONTWRITEBYTECODE=1 \
      HALO_SELF="$repo/halo" SB="$sb" python3 -c "$1"
}
# mcp <tool> <json args>: one tools/call to halo's MCP server; prints the reply.
mcp() {
  printf '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"%s","arguments":%s}}\n' "$1" "$2" \
    | env -i PATH="$TEST_PATH" HOME="$sb/home" XDG_CONFIG_HOME="$sb/cfg" XDG_DATA_HOME="$sb/data" \
        HALO_GTT_GIB=112 HALO_THREADS=16 HALO_PORT="$port" bash "$halo" mcp 2>/dev/null
}
gen_ready() {
  stage "$SHARED"$'\nSLOT_paint="sd-turbo"' coder/q.gguf paint/sd_turbo-f16-q8_0.gguf
  resolve qwen3.6-35b q.gguf
  resolve sd-turbo sd_turbo-f16-q8_0.gguf
  run slots add paint --kind image >/dev/null
  mkdir -p "$sb/data/halo/bin" && printf '#!/bin/sh\n' >"$sb/data/halo/bin/sd-server" && chmod +x "$sb/data/halo/bin/sd-server"
  run _regen >/dev/null
}
jobs_sent() { grep -c 'img_gen' "$state/requests.log" 2>/dev/null || true; }

echo "1. Generation never replaces a file"
gen_ready
mkdir -p "$sb/proj"
printf 'precious\n' >"$sb/proj/package.json"
: >"$state/requests.log"
run image "a cat" --seed 1 -o "$sb/proj/package" >/dev/null; rc=$?
expect "-o NAME refused when NAME.json (its sidecar) exists" "$rc" "1"
expect "  package.json untouched" "$(cat "$sb/proj/package.json")" "precious"
expect "  refused before any job ran" "$(jobs_sent)" "0"
printf 'one\n' >"$sb/proj/shot-1.png"
run image "a cat" --seed 1 -n 2 -o "$sb/proj/shot.png" >/dev/null; rc=$?
expect "-o shot.png -n 2 refused when shot-1.png exists" "$rc" "1"
expect "  shot-1.png untouched" "$(cat "$sb/proj/shot-1.png")" "one"
run image "a cat" --seed 1 -n 2 -o "$sb/proj/new.png" >/dev/null; rc=$?
expect "-o new.png -n 2 with free names works" "$rc" "0"
check "  new-1.png and new-2.json written" test -f "$sb/proj/new-1.png" -a -f "$sb/proj/new-2.json"
run image "a cat" --seed 1 -o "$sb/proj/new-1.png" >/dev/null; rc=$?
expect "an existing -o file is refused (it used to be overwritten)" "$rc" "1"
printf 'mine\n' >"$sb/proj/.mcp.json"
out=$(mcp generate_image "{\"prompt\":\"x\",\"seed\":1,\"out\":\"$sb/proj/.mcp.png\"}")
expect "MCP out=.mcp.png refused when .mcp.json exists" "$(jq -r '.result.isError' <<<"$out")" "true"
expect "  .mcp.json untouched" "$(cat "$sb/proj/.mcp.json")" "mine"
check "  and no .mcp.png left" test ! -e "$sb/proj/.mcp.png"
# A file that appears after the check (a race) is not replaced either: the
# result moves on to a free name.
out=$(py '
import os
from halo.context import Halo
from halo import gen
h = Halo({})
sb = os.environ["SB"]
body = {"prompt": "race", "seed": 1, "width": 64, "height": 64, "output_format": "png"}
gen.check_out(sb + "/proj/race.png", body, True, h, "image")
open(sb + "/proj/race.json", "w").write("theirs\n")
job = {"result": {"output_format": "png", "images": [{"b64_json": "UE5H"}]}}
print(gen.save(h, "paint", body, job, sb + "/proj/race.png")[0])
')
expect "a sidecar created after the check is kept; the result moves on" "$out" "$sb/proj/race_2.png"
expect "  the other file untouched" "$(cat "$sb/proj/race.json")" "theirs"
check "  the moved result has its own sidecar" test -f "$sb/proj/race_2.json"
out=$(py '
import os, time
from halo import gen
sb = os.environ["SB"]
d = sb + "/data/halo/out"
os.makedirs(d, exist_ok=True)
open(d + "/20260101-000000-x.json", "w").write("{}")
# Two outputs of one second, one sidecar name already taken.
from halo.context import Halo
h = Halo({})
ps = gen.planned_paths(h, "image", {"prompt": "x"}, d + "/", 1, "png", stamp="20260101-000000")
print(os.path.basename(ps[0]))
')
expect "automatic names skip a name whose sidecar exists" "$out" "20260101-000000-x_2.png"

echo "11. The busy marker stays fresh while a job is submitted"
out=$(py '
import os, subprocess, time
from halo import gen
key, tok = "paint", "t1"
p = gen.busy_path(key)
os.makedirs(os.path.dirname(p), exist_ok=True)
dead = subprocess.Popen(["true"]); dead.wait()
open(p + ".dead", "w").write("%d\n" % dead.pid)
open(p + ".alive", "w").write("%d\n" % os.getpid())
for f in (p + ".dead", p + ".alive"):
    os.utime(f, (time.time() - 120, time.time() - 120))
with gen.keep_busy(key, tok, every=0.2):
    time.sleep(1.0)
    age = time.time() - os.path.getmtime(p + "." + tok)
print("fresh" if age < 0.6 else "stale %.1f" % age)
print("dead-gone" if not os.path.exists(p + ".dead") else "dead-kept")
print("alive-kept" if os.path.exists(p + ".alive") else "alive-gone")
')
expect "refreshed from a thread while blocked" "$(sed -n 1p <<<"$out")" "fresh"
expect "a dead process's marker is cleaned up" "$(sed -n 2p <<<"$out")" "dead-gone"
expect "a live process's marker is kept" "$(sed -n 3p <<<"$out")" "alive-kept"

echo "15. MCP takes only picture files from your home folder"
mkdir -p "$sb/home/.ssh" "$sb/home/pics"
printf '\x89PNG\r\n\x1a\nxxxxxxxx' >"$sb/home/pics/ok.png"
printf '\x89PNG\r\n\x1a\nxxxxxxxx' >"$sb/home/.ssh/id.png"
printf 'secret\n' >"$sb/home/pics/fake.png"
printf '\x89PNG\r\n\x1a\nxxxxxxxx' >"$sb/outside.png"
printf 'secret\n' >"$sb/home/notes.txt"
ln -s "$sb/home/.ssh/id.png" "$sb/home/pics/link.png"
for c in ".ssh/id.png|hidden folder" "pics/fake.png|not a picture by content" "notes.txt|not a picture by name" \
         "pics/link.png|a link into a hidden folder"; do
  out=$(mcp generate_image "{\"prompt\":\"x\",\"image\":\"$sb/home/${c%%|*}\"}")
  expect "image refused: ${c#*|}" "$(jq -r '.result.isError' <<<"$out")" "true"
done
out=$(mcp generate_image "{\"prompt\":\"x\",\"image\":\"$sb/outside.png\"}")
expect "image refused: outside the home folder" "$(jq -r '.result.isError' <<<"$out")" "true"
out=$(mcp generate_image "{\"prompt\":\"x\",\"ref\":[\"$sb/home/pics/ok.png\",\"$sb/home/.ssh/id.png\"]}")
expect "ref refused when any is not allowed" "$(jq -r '.result.isError' <<<"$out")" "true"
: >"$state/requests.log"
out=$(mcp generate_image "{\"prompt\":\"x\",\"seed\":1,\"image\":\"$sb/home/pics/ok.png\",\"out\":\"$sb/home/mcpout/\"}")
expect "a picture in your home folder is used" "$(jq -r '.result.isError // false' <<<"$out")" "false"
check "  and sent as the init image" grep -q '"init_image"' "$state/requests.log"

echo "2. models clean keeps what saved profiles use"
stage "$SHARED" coder/q.gguf coder/old-Q4.gguf coder/stale.gguf extra/m.gguf extra/notes.txt orphan/x.gguf orphan/readme.md
resolve qwen3.6-35b q.gguf
mkdir -p "$P/battery" "$P/autosave-20260101-000000"
printf 'SLOT_coder="qwen3-coder-next"\n' >"$P/battery/slots.conf"
printf '{"qwen3-coder-next": {"quant": "Q4", "files": ["old-Q4.gguf"]}, "mine": {"files": ["m.gguf"]}}\n' \
  >"$P/battery/resolved.json"
printf '{"models": [{"id": "mine", "repo": "a/b"}], "slots": {"extra": {"default": "mine"}}}\n' \
  >"$P/battery/models.user.json"
printf 'SLOT_coder="glm-4.7-flash"\n' >"$P/autosave-20260101-000000/slots.conf"
printf '{"glm-4.7-flash": {"files": ["stale.gguf"]}}\n' >"$P/autosave-20260101-000000/resolved.json"
out=$(run --json models clean --dry-run)
expect "a profile's weights (also a quant switched away from) are kept" \
  "$(jq -c '[.doomed[].path] | sort' <<<"$out")" '["coder/stale.gguf","orphan/x.gguf"]'
expect "  and reported" "$(jq -c '[.kept_for_profiles[] | .path + "=" + (.profiles | join(","))] | sort' <<<"$out")" \
  '["coder/old-Q4.gguf=battery","extra/m.gguf=battery"]'
expect "  files that are not weights are listed and left alone" "$(jq -c '.left | sort' <<<"$out")" \
  '["extra/notes.txt","orphan/readme.md"]'
out=$(run models clean --dry-run)
case "$out" in *"kept for profile battery: coder/old-Q4.gguf"*) r=yes ;; *) r=no ;; esac
expect "  the text output says which profile keeps what" "$r" "yes"
printf 'HALO_PROFILE_ON_AC=autosave-20260101-000000\n' >"$sb/cfg/halo/config.env"
out=$(run --json models clean --dry-run)
expect "an autosave named by HALO_PROFILE_ON_AC is kept too" "$(jq -c '[.doomed[].path] | sort' <<<"$out")" \
  '["orphan/x.gguf"]'
rm -f "$sb/cfg/halo/config.env"
mkdir -p "$M/coder/keepme"
run --yes models clean >/dev/null; rc=$?
expect "clean runs" "$rc" "0"
check "  non-weights in an old slot folder survive" test -f "$M/orphan/readme.md" -a -f "$M/extra/notes.txt"
check "  profile weights survive" test -f "$M/coder/old-Q4.gguf" -a -f "$M/extra/m.gguf"
check "  stale weights are gone" test ! -e "$M/coder/stale.gguf" -a ! -e "$M/orphan/x.gguf"
check "  an empty folder it did not empty is left alone" test -d "$M/coder/keepme"

echo "3. clean keeps the weights in use while new ones are not downloaded"
stage "$SHARED" coder/Q-UD-Q4_K_XL.gguf
resolve qwen3.6-35b Q-UD-Q5_K_XL.gguf
out=$(run --json models clean --dry-run)
expect "the served old quant is not doomed" "$(jq -c '[.doomed[].path]' <<<"$out")" '[]'
expect "  the slot is reported skipped" "$(jq -c '.skipped' <<<"$out")" '["coder"]'

echo "12. clean shows the folders it empties; rm fails loudly"
stage "$SHARED" coder/q.gguf coder/UD-Q4/old-00001-of-00002.gguf coder/UD-Q4/old-00002-of-00002.gguf
resolve qwen3.6-35b q.gguf
mkdir -p "$M/fast/empty-but-not-mine"
out=$(run --json models clean --dry-run)
expect "dry run lists the emptied folder" "$(jq -c '.empty_dirs' <<<"$out")" '["coder/UD-Q4/"]'
out=$(run models clean --dry-run)
case "$out" in *"leaves empty: coder/UD-Q4/"*) r=yes ;; *) r=no ;; esac
expect "  in text too" "$r" "yes"
run --yes models clean >/dev/null
check "  the emptied folder is gone" test ! -e "$M/coder/UD-Q4"
check "  an unrelated empty folder stays" test -d "$M/fast/empty-but-not-mine"
if [ "$(id -u)" != 0 ]; then
  stage "$SHARED" coder/q.gguf coder/sub/locked.gguf
  chmod 555 "$M/coder/sub"
  run --yes models rm coder >/dev/null; rc=$?
  chmod 755 "$M/coder/sub"
  expect "models rm that cannot delete everything fails" "$rc" "1"
  case "$(cat "$sb/stderr")" in *"could not remove all of"*) r=yes ;; *) r=no ;; esac
  expect "  and says so" "$r" "yes"
fi

echo "8. A resumed download only needs room for what is missing"
stage "$SHARED"
mkdir -p "$M/coder/.cache/huggingface/download"
truncate -s 15G "$M/coder/part-1.gguf"
truncate -s 3G "$M/coder/.cache/huggingface/download/part-2.gguf.incomplete"
out=$(py '
from halo.context import Halo
from halo import diskcmds as D
h = Halo({})
G = 1 << 30
import json, os
json.dump({"m": {"files": ["part-1.gguf", "part-2.gguf"], "bytes": 20 * G}}, open(h.resolved_file, "w"))
D.df_row = lambda path, *f: ["fs", "1", "1", str(10 * G // 1024), "1%", "/"]
h.out.quiet = True
print(D.bytes_present(h, "m", h.model_dir + "/coder") // G)
print(D.check_disk_space(h, "m", D.Pull(), h.model_dir + "/coder"))
print(D.check_disk_space(h, "m", D.Pull(), h.model_dir + "/fast"))
' 2>/dev/null | grep -E '^([0-9]+|True|False)$')
expect "bytes already there, partials included" "$(sed -n 1p <<<"$out")" "18"
expect "  so 2 GiB more fits in 10 GiB free" "$(sed -n 2p <<<"$out")" "True"
expect "  while 20 GiB from scratch does not" "$(sed -n 3p <<<"$out")" "False"

echo "4. A bad profile archive never deletes the profile it would replace"
stage "$SHARED" coder/q.gguf
run profile save one --note keep >/dev/null
mkdir -p "$sb/arc/one"
printf 'HALO_X=$(rm -rf /)\n' >"$sb/arc/one/config.env"
tar -czf "$sb/bad.tar.gz" -C "$sb/arc" one
run --yes profile import "$sb/bad.tar.gz" >/dev/null; rc=$?
expect "the import is refused" "$rc" "1"
check "  the existing profile is intact" grep -q SLOT_coder "$P/one/slots.conf"
expect "  with its note" "$(jq -r .note "$P/one/meta.json")" "keep"
printf 'HALO_CTX_HEAVY=32768\nHALO_LISTEN=0.0.0.0\n' >"$sb/arc/one/config.env"
printf '{"created": 1, "note": "new"}\n' >"$sb/arc/one/meta.json"
tar -czf "$sb/good.tar.gz" -C "$sb/arc" one
out=$(run --yes profile import "$sb/good.tar.gz"); rc=$?
expect "a good archive replaces it" "$(jq -r .note "$P/one/meta.json")" "new"
check "  completely (no file of the old one left)" test ! -e "$P/one/slots.conf"
expect "  and leaves no temporary folders" "$(find "$P" -maxdepth 1 -name '.*' | wc -l)" "0"
echo "16. ... and HALO_LISTEN never comes in with a profile"
check "  HALO_LISTEN dropped on import" bash -c "! grep -q HALO_LISTEN '$P/one/config.env'"
case "$out" in *"sets HALO_LISTEN; ignored"*) r=yes ;; *) r=no ;; esac
expect "  and said so" "$r" "yes"

echo "16. Profiles never save or load HALO_LISTEN"
stage "$SHARED" coder/q.gguf
printf 'HALO_CTX_HEAVY=65536\nHALO_LISTEN=0.0.0.0\n' >"$sb/cfg/halo/config.env"
run profile save lan >/dev/null
check "not saved" bash -c "! grep -q HALO_LISTEN '$P/lan/config.env'"
check "  the rest is" grep -q HALO_CTX_HEAVY=65536 "$P/lan/config.env"
run profile diff lan >/dev/null
out=$(run profile diff lan)
case "$out" in *"matches the current setup"*) r=yes ;; *) r=no ;; esac
expect "  the dropped HALO_LISTEN is no difference" "$r" "yes"
mkdir -p "$P/old"
printf 'HALO_CTX_HEAVY=32768\nHALO_LISTEN=1.2.3.4\n' >"$P/old/config.env"
out=$(run --yes profile load old); rc=$?
expect "an old profile with HALO_LISTEN loads" "$rc" "0"
expect "  the current HALO_LISTEN stays" "$(grep HALO_LISTEN "$sb/cfg/halo/config.env")" "HALO_LISTEN=0.0.0.0"
check "  its other settings apply" grep -q HALO_CTX_HEAVY=32768 "$sb/cfg/halo/config.env"
case "$out" in *"sets HALO_LISTEN; ignored"*) r=yes ;; *) r=no ;; esac
expect "  with a note, once" "$(grep -c "sets HALO_LISTEN; ignored" <<<"$out")" "1"
check "  the autosave has no HALO_LISTEN either" bash -c "! grep -q HALO_LISTEN '$P'/autosave-*/config.env"

echo "9. profile load merges resolved.json and counts it as a difference"
stage "$SHARED" coder/q.gguf
resolve qwen3.6-35b q.gguf
resolve glm-4.7-flash g.gguf
run profile save same >/dev/null
printf '{"qwen3.6-35b": {"quant": "Q6_K", "files": ["q6.gguf"]}}\n' >"$P/same/resolved.json"
out=$(run --yes profile load same); rc=$?
case "$out" in *"already matches"*) r=no ;; *) r=yes ;; esac
expect "a profile differing only in resolved.json is loaded" "$r" "yes"
expect "  its entries replace the current ones" "$(jq -r '."qwen3.6-35b".files[0]' "$sb/cfg/halo/resolved.json")" "q6.gguf"
expect "  others stay" "$(jq -r '."glm-4.7-flash".files[0]' "$sb/cfg/halo/resolved.json")" "g.gguf"
out=$(run profile load same)
case "$out" in *"already matches"*) r=yes ;; *) r=no ;; esac
expect "  then it matches" "$r" "yes"

echo "13. Every profile load checks its catalog additions"
stage "$SHARED" coder/q.gguf
mkdir -p "$P/evil"
printf 'SLOT_coder="x"\n' >"$P/evil/slots.conf"
printf '{"models": [{"id": "x", "repo": "a/b", "args": "-m /etc/x.gguf"}]}\n' >"$P/evil/models.user.json"
run --yes profile load evil >/dev/null; rc=$?
expect "server args that are not halo's accepted flags are refused" "$rc" "1"
check "  nothing changed" grep -q 'SLOT_coder="qwen3.6-35b"' "$sb/cfg/halo/slots.conf"
printf '{"overrides": {"x": {"extra": "-m /etc/x.gguf"}}}\n' >"$P/evil/models.user.json"
run --yes profile load evil >/dev/null; rc=$?
expect "and so are such extra flags" "$rc" "1"
printf '{"models": [{"id": "x", "repo": "a/b", "args": "--jinja"}]}\n' >"$P/evil/models.user.json"
run --yes profile load evil >/dev/null; rc=$?
expect "accepted flags load" "$rc" "0"

echo "10. config --set/--unset and export lines"
stage "$SHARED"
printf '# HALO_CTX_HEAVY=999 was too much\n#HALO_IDLE_TTL=5\nexport HALO_IDLE_TTL=60\n' >"$sb/cfg/halo/config.env"
run config --unset HALO_IDLE_TTL >/dev/null
check "--unset removes an export KEY= line" bash -c "! grep -q '^export HALO_IDLE_TTL' '$sb/cfg/halo/config.env'"
check "  and keeps the commented one" grep -q '^#HALO_IDLE_TTL=5' "$sb/cfg/halo/config.env"
run config --set HALO_CTX_HEAVY=65536 >/dev/null
check "--set keeps a commented-out line" grep -q '^# HALO_CTX_HEAVY=999 was too much' "$sb/cfg/halo/config.env"
expect "  and sets it once" "$(grep -c '^HALO_CTX_HEAVY=65536' "$sb/cfg/halo/config.env")" "1"
printf 'export HALO_IDLE_TTL=60\n' >>"$sb/cfg/halo/config.env"
out=$(run --json config --show)
expect "config_source sees export lines" "$(jq -r '.settings[] | select(.key == "HALO_IDLE_TTL") | .source' <<<"$out")" "file"

echo "5/6. Settings are read again after waiting for the lock; slots.conf is replaced, not rewritten"
stage "$SHARED"
python3 - "$sb/cfg/halo" <<'EOF' &
import fcntl, os, sys, time
d = sys.argv[1]
fd = os.open(d + "/.halo.lock", os.O_RDWR | os.O_CREAT, 0o644)
fcntl.flock(fd, fcntl.LOCK_EX)
open(d + "/held", "w").close()
time.sleep(1.5)
# Another command changed a slot while the next one waited.
with open(d + "/slots.conf", "w") as fh:
    fh.write('SLOT_coder="qwen3-coder-next"\nSLOT_fast="qwen3.6-35b"\nSLOT_reason="qwen3.6-35b"\n')
fcntl.flock(fd, fcntl.LOCK_UN)
EOF
holder=$!
for _ in $(seq 50); do [ -e "$sb/cfg/halo/held" ] && break; sleep 0.1; done
rm -f "$sb/slots.before"; ln "$sb/cfg/halo/slots.conf" "$sb/slots.before"
HALO_TEST_ENV="HALO_LOCK_WAIT=20" run models select fast none-fast >/dev/null; rc=$?
wait "$holder"
expect "select waited and ran" "$rc" "0"
check "  the change made while it waited survives" grep -q 'SLOT_coder="qwen3-coder-next"' "$sb/cfg/halo/slots.conf"
check "  and its own change is there" grep -q 'SLOT_fast="none-fast"' "$sb/cfg/halo/slots.conf"
check "slots.conf was replaced by rename (the old file is untouched)" grep -q 'SLOT_coder="qwen3-coder-next"' "$sb/slots.before"
check "  (and is not the new file)" bash -c "! grep -q none-fast '$sb/slots.before'"
run slots add extra1 --kind chat >/dev/null
rm -f "$sb/cfg/halo/held"
python3 - "$sb/cfg/halo" <<'EOF' &
import fcntl, os, sys, time
d = sys.argv[1]
fd = os.open(d + "/.halo.lock", os.O_RDWR | os.O_CREAT, 0o644)
fcntl.flock(fd, fcntl.LOCK_EX)
open(d + "/held", "w").close()
time.sleep(1.5)
with open(d + "/slots.conf", "a") as fh:
    fh.write('SLOT_reason="none-reason"\n')
fcntl.flock(fd, fcntl.LOCK_UN)
EOF
holder=$!
for _ in $(seq 50); do [ -e "$sb/cfg/halo/held" ] && break; sleep 0.1; done
HALO_TEST_ENV="HALO_LOCK_WAIT=20" run --yes slots rm extra1 >/dev/null; rc=$?
wait "$holder"
expect "slots rm waited and ran" "$rc" "0"
check "  the change made while it waited survives" grep -q 'SLOT_reason="none-reason"' "$sb/cfg/halo/slots.conf"

echo "7/14. export --write keeps symlinked configs; fish under XDG_CONFIG_HOME; HALO_* not OPENAI_*"
stage "$SHARED" coder/q.gguf
resolve qwen3.6-35b q.gguf
mkdir -p "$sb/dotfiles" "$sb/home/.pi/agent" "$sb/cfg/fish/conf.d"
printf '{"providers": {"other": {}}}\n' >"$sb/dotfiles/models.json"
printf '{"theme": "dark"}\n' >"$sb/dotfiles/settings.json"
printf '{"mcpServers": {}}\n' >"$sb/dotfiles/mcp.json"
printf '# Generated by halo export fish.\n' >"$sb/dotfiles/halo.fish"
for f in models.json settings.json mcp.json; do ln -s "$sb/dotfiles/$f" "$sb/home/.pi/agent/$f"; done
ln -s "$sb/dotfiles/halo.fish" "$sb/cfg/fish/conf.d/halo.fish"
run --yes export pi --write >/dev/null; rc=$?
expect "export pi --write runs" "$rc" "0"
for f in models.json settings.json mcp.json; do
  check "  $f is still a symlink" test -L "$sb/home/.pi/agent/$f"
done
check "  models.json written through" jq -e '.providers.halo and .providers.other' "$sb/dotfiles/models.json"
check "  settings.json written through" jq -e '.defaultProvider == "halo" and .theme == "dark"' "$sb/dotfiles/settings.json"
check "  mcp.json written through" jq -e '.mcpServers.halo' "$sb/dotfiles/mcp.json"
check "  backups kept" bash -c "ls '$sb'/home/.pi/agent/models.json.halo-backup-*"
run --yes export fish --write >/dev/null
check "fish: the link stays a link" test -L "$sb/cfg/fish/conf.d/halo.fish"
check "  written through, under XDG_CONFIG_HOME" grep -q "set -gx HALO_BASE_URL http://127.0.0.1:$port/v1" "$sb/dotfiles/halo.fish"
check "  nothing in ~/.config when XDG_CONFIG_HOME is elsewhere" test ! -e "$sb/home/.config/fish/conf.d/halo.fish"
check "  HALO_API_KEY, no OPENAI_*" bash -c "grep -q 'set -gx HALO_API_KEY' '$sb/dotfiles/halo.fish' && ! grep -q OPENAI '$sb/dotfiles/halo.fish'"
out=$(run --json export env)
check "env: HALO_BASE_URL and HALO_API_KEY, no OPENAI_*" \
  jq -e '(.content | test("export HALO_BASE_URL=")) and (.content | test("export HALO_API_KEY=")) and (.content | test("OPENAI") | not)' <<<"$out"

finish
