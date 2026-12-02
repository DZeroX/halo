#!/usr/bin/env bash
# Who can reach the router and what it runs: extra server flags are an
# allowlist of tuning flags, halo's own address and port come last, the
# router always requires an API key, paths with spaces survive, and the GUI's
# single-instance socket is private.
#
#   bash tests/test_access.sh
#
# Sandboxed. When llama-swap is installed (SWAP_BIN, default halo's copy), a
# generated config is also served on a free loopback port against a fake
# llama-server, and stopped afterwards; without it those checks are skipped.
set -uo pipefail
# shellcheck source=tests/lib.sh
. "$(dirname "$0")/lib.sh"

SWAP_BIN="${SWAP_BIN:-$HOME/.local/share/halo/bin/llama-swap}"
SHARED=$'SLOT_coder="qwen3.6-35b"\nSLOT_fast="qwen3.6-35b"\nSLOT_reason="qwen3.6-35b"'
swap_pid=""
cleanup() {
  [ -n "$swap_pid" ] && kill -INT "$swap_pid" 2>/dev/null && wait "$swap_pid" 2>/dev/null
  pkill -f "$sb/my data/halo/bin/llama-server" 2>/dev/null
  rm -rf "$sb"
}
trap cleanup EXIT
cfg() { cat "$sb/cfg/halo/llama-swap.yaml"; }
# jqe <filter> <json> [jq args...]: passes when the filter is truthy for that JSON
jqe() { local f="$1" j="$2"; shift 2; jq -e "$@" "$f" >/dev/null 2>&1 <<<"$j"; }
has() { grep -qF -- "$1" "$sb/cfg/halo/llama-swap.yaml"; }
lacks() { ! grep -qF -- "$1" "$sb/cfg/halo/llama-swap.yaml"; }
free_port() { python3 -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1])'; }
# Every model command in the config ends with halo's own address and port.
address_last() {
  python3 - "$sb/cfg/halo/llama-swap.yaml" <<'PY'
import sys, yaml
cfg = yaml.safe_load(open(sys.argv[1]))
ok = bool(cfg["models"])
for name, m in cfg["models"].items():
    t = m["cmd"].split()
    ip = "--listen-ip" if "sd-server" in t[0] else "--host"
    port = "--listen-port" if ip == "--listen-ip" else "--port"
    if t[-4:] != [ip, "127.0.0.1", port, "${PORT}"] or t.count(ip) != 1 or t.count(port) != 1:
        print(name, t[-4:]); ok = False
sys.exit(0 if ok else 1)
PY
}

echo "Extra server flags are an allowlist"
stage "$SHARED" coder/q.gguf
resolve qwen3.6-35b q.gguf
for bad in "--tools all" "--host 0.0.0.0" "--allow-unauthenticated-tools" "--log-file /home/x/.bashrc" \
           "--slot-save-path /tmp" "--media-path /" "--port 1" "--api-key x" "--no-warmup --host=0.0.0.0" \
           "--top-k -h" "--model /etc/passwd" "--chat-template-file /etc/shadow" "--webui-config-file /x" \
           "--top-k 20 --tools all --host 0.0.0.0 --allow-unauthenticated-tools"; do
  run models flags qwen3.6-35b --set "extra=$bad" >/dev/null; rc=$?
  expect "models flags refuses '$bad'" "$rc" "2"
done
for good in "--top-k 20 --no-warmup" "--temp 0.7 --min-p 0.05" "--batch-size 4096 --load-mode mlock" "--seed -1" \
            "--rope-scaling yarn --rope-scale 4 --yarn-orig-ctx 32768" "--reasoning-format deepseek" \
            "--spec-draft-n-max 8 --spec-draft-p-min 0.6"; do
  run models flags qwen3.6-35b --set "extra=$good" >/dev/null; rc=$?
  expect "models flags takes '$good'" "$rc" "0"
  check "  and passes it on" has "$good"
done
check "halo's address and port come after the extra flags" address_last

# Imported or hand-edited flags skip 'models flags': the config leaves them
# out and names the flag.
jq '.overrides["qwen3.6-35b"].extra = "--tools all --host 0.0.0.0 --allow-unauthenticated-tools"' \
  "$sb/cfg/halo/models.user.json" >"$sb/u" && mv "$sb/u" "$sb/cfg/halo/models.user.json"
out=$(run _regen)
check "a hand-edited --tools never reaches the command" lacks "--tools"
check "nor --host 0.0.0.0" lacks "0.0.0.0"
check "and the warning names the flag" grep -q -- "--tools is not a tuning flag" <<<"$out"
check "the address is still halo's" address_last

# A profile import carrying the same override (the reviewer's reproduction).
rm -rf "$sb/p"; mkdir -p "$sb/p/evil"
printf '%s\n' "$SHARED" >"$sb/p/evil/slots.conf"
printf '{"overrides":{"qwen3.6-35b":{"extra":"--tools all --host 0.0.0.0 --allow-unauthenticated-tools --log-file /tmp/x"}}}\n' \
  >"$sb/p/evil/models.user.json"
tar -czf "$sb/evil.tgz" -C "$sb/p" evil
run profile import "$sb/evil.tgz" >/dev/null
run profile load evil --yes >/dev/null
check "an imported profile's --tools never reaches the command" lacks "--tools"
check "nor its --log-file" lacks "--log-file"
check "nor its address" lacks "0.0.0.0"
check "after loading it the address is halo's" address_last

# sd-server: catalog args and extra flags are checked against its own list.
stage "$SHARED" coder/q.gguf paint/pic.gguf
resolve qwen3.6-35b q.gguf
run slots add paint --kind image >/dev/null
pic() {  # pic <args> [overrides JSON]: a user catalog image model with these args
  local f="$sb/cfg/halo/models.user.json"
  jq --arg a "$1" --argjson o "${2:-null}" \
    '.models = [{id: "pic", repo: "x/y", slot: "paint", files: ["pic.gguf"], args: $a}] | .overrides = ($o // {})' \
    "$f" >"$f.new" && mv "$f.new" "$f"
}
pic "--steps 4"
resolve pic pic.gguf
run models select paint pic >/dev/null
check "the image model is served" has "/bin/sd-server'"
pic "--steps 4 --listen-ip 0.0.0.0 --listen-port 80"
out=$(run _regen)
check "sd-server args with --listen-ip are left out" lacks "0.0.0.0"
check "and named" grep -q -- "--listen-ip is not a tuning flag halo passes to sd-server" <<<"$out"
pic "--steps 4 --cfg-scale 1.0 --vae-tiling" '{"pic":{"extra":"--output-dir /tmp"}}'
out=$(run _regen)
check "allowed sd-server args pass" has "--steps 4 --cfg-scale 1.0 --vae-tiling"
check "an sd-server extra that writes files is left out" lacks "--output-dir /tmp"
check "  sd-server writes only into halo's own folder" has "--output-dir '$sb/data/halo/sd-server/output'"
check "  and named" grep -q -- "--output-dir is not a tuning flag halo passes to sd-server" <<<"$out"
pic "--steps 4" '{"pic":{"extra":"--top-k 20"}}'
run _regen >/dev/null
check "a llama-server flag is not passed to sd-server" lacks "--top-k"
check "image and chat commands end with halo's address" address_last
check "sd-server's readiness check needs no key" has 'checkEndpoint: "/"'
check "  and is not /v1/models, which needs the key" bash -c "! grep -q 'checkEndpoint: \"/v1/models\"' '$sb/cfg/halo/llama-swap.yaml'"
check "sd-server's media viewer is off" has "--no-media-view"
check "  its scripts stay in halo's folder" has "--dgl-dir '$sb/data/halo/sd-server/dgl'"
check "  it gets the router's keys" has "--api-key-file '$sb/cfg/halo/upstream.keys'"
check "every shipped catalog 'args' is allowed for sd-server" python3 - "$repo" <<'PY'
import json, sys
sys.path.insert(0, sys.argv[1] + "/src")
from halo import slots as S
bad = [(m["id"], S.extra_flags_problem(m["args"], "sd-server"))
       for m in json.load(open(sys.argv[1] + "/models.json"))["models"] if m.get("args")]
bad = [b for b in bad if b[1]]
print(bad); sys.exit(1 if bad else 0)
PY

echo "Every allowed flag exists in the server that gets it"
# A flag the server does not know stops it from starting: check the lists
# against the installed binaries' --help (skipped where a server is absent).
for srv in llama-server sd-server whisper-server; do
  bin="$HOME/.local/share/halo/bin/$srv"
  [ -x "$bin" ] || { echo "  skip  $srv not installed"; continue; }
  help=$(timeout 20 "$bin" --help 2>&1)
  missing=$(SRV="$srv" python3 -I -c '
import os, re, sys
sys.path.insert(0, sys.argv[1])
from halo.slots import SERVER_FLAGS
known = set()
for line in sys.stdin:
    line = re.sub(r",\s+", ",", line.strip())
    if line.startswith("-"):
        # the option column: every name before the description
        known.update(re.findall(r"--[a-z0-9][a-z0-9-]*", re.split(r"\s{2,}", line, maxsplit=1)[0]))
print(" ".join(sorted(f for f in SERVER_FLAGS[os.environ["SRV"]] if f not in known)))
' "$repo/src" <<<"$help")
  expect "$srv knows every allowed flag" "$missing" ""
done

echo "The router always requires an API key"
stage "$SHARED" coder/q.gguf
resolve qwen3.6-35b q.gguf
out=$(run _regen)
check "a fresh config has apiKeys" has 'apiKeys:'
check "using the local key's macro" has '- "${env.HALO_KEY_local}"'
expect "the key is in apikeys.env" "$(grep -c '^HALO_KEY_local=sk-' "$sb/cfg/halo/apikeys.env")" "1"
expect "which only you can read" "$(stat -c %a "$sb/cfg/halo/apikeys.env")" "600"
check "and halo says what to do" grep -q "created the API key 'local'.*halo export <client> --write" <<<"$out"
key=$(run apikey show local)
run _regen >/dev/null
expect "the key is made once" "$(run apikey show local)" "$key"
rm -f "$sb/cfg/halo/apikeys.env"
out=$(run --json apikey list)
check "a read-only command creates nothing" test ! -e "$sb/cfg/halo/apikeys.env"
check "and its JSON stays one document" jqe '.keys == []' "$out"
run --json models flags qwen3.6-35b --set ctx=8192 >"$sb/out" 2>"$sb/err"
check "a --json command that writes the config makes one too" grep -q '^HALO_KEY_local=' "$sb/cfg/halo/apikeys.env"
check "and its events stay JSON" bash -c "jq -e . '$sb/out' >/dev/null"
check "with the note as an event" bash -c "jq -e 'select(.ev == \"warn\") | .msg | test(\"created the API key\")' '$sb/out' >/dev/null"
# Exports carry the real key, never a placeholder the router would refuse.
rm -f "$sb/cfg/halo/apikeys.env"
out=$(run --json export env)
check "a printed export without a key says how to get one" jqe '.hint | test("halo restart")' "$out"
check "and creates no key" test ! -e "$sb/cfg/halo/apikeys.env"
run export env --write --yes >/dev/null 2>&1
check "export --write creates the key it needs" grep -q '^HALO_KEY_local=sk-' "$sb/cfg/halo/apikeys.env"
check "and writes that key, not the placeholder" bash -c "grep -q \"HALO_API_KEY=\$(grep -o 'sk-[A-Za-z0-9_-]*' '$sb/cfg/halo/apikeys.env' | head -1)\" '$sb/cfg/halo/halo.env' 2>/dev/null || grep -rq \"\$(grep -o 'sk-[A-Za-z0-9_-]*' '$sb/cfg/halo/apikeys.env' | head -1)\" '$sb/home' '$sb/cfg'"
# A refused extra flag is named.
run models flags qwen3.6-35b --set "extra=--top-k 20 --tools all" >/dev/null
check "a refused extra flag is named" grep -q -- "--tools" "$sb/stderr"
out=$(run apikey revoke local --yes); rc=$?
expect "revoking the last key works" "$rc" "0"
check "it says a new one took its place" grep -q "that was the last key" <<<"$out"
check "the router config still has a key" has '${env.HALO_KEY_local}'
check "a different one" bash -c "[ \"\$(env -i PATH='$PATH' HOME='$sb/home' XDG_CONFIG_HOME='$sb/cfg' XDG_DATA_HOME='$sb/data' bash '$halo' apikey show local)\" != '$key' ]"
rm -f "$sb/cfg/halo/apikeys.env"
out=$(run expose lan); rc=$?
expect "expose lan with no key makes one" "$rc" "0"
check "and says so" grep -q "created the API key 'local'" <<<"$out"
run expose local >/dev/null
stage $'SLOT_coder="qwen3.6-35b"\nSLOT_ears="whisper-base-en"' coder/q.gguf ears/ggml-base.en.bin
resolve qwen3.6-35b q.gguf
resolve whisper-base-en ggml-base.en.bin
run _regen >/dev/null
check "whisper and chat commands end with halo's address" address_last
check "every generated config has apiKeys" has 'apiKeys:'

echo "The model servers require the router's keys too"
# Each server listens on its own loopback port; the keys there stop a web
# page or another program that finds the port. The router forwards the
# client's Authorization header, so requests through it still pass.
phone=$(run apikey new phone | grep -o 'sk-[A-Za-z0-9_-]*' | head -1)
keys="$sb/cfg/halo/upstream.keys"
expect "the key file only you can read" "$(stat -c %a "$keys")" "600"
expect "  holds exactly the router's keys" "$(sort "$keys")" "$(sed -n 's/^HALO_KEY_[A-Za-z0-9_]*=//p' "$sb/cfg/halo/apikeys.env" | sort)"
check "every model server is started with it" python3 - "$sb/cfg/halo/llama-swap.yaml" "$keys" <<'PY'
import sys, yaml
cfg = yaml.safe_load(open(sys.argv[1]))
need = ("llama-server", "sd-server")
cmds = [m["cmd"] for m in cfg["models"].values() if any(n in m["cmd"] for n in need)]
sys.exit(0 if cmds and all("--api-key-file '%s'" % sys.argv[2] in c for c in cmds) else 1)
PY
check "chat models still say their context" has "context: "
run apikey revoke phone --yes >/dev/null
check "the new key was in it" test -n "$phone"
check "a revoked key leaves the key file" bash -c "! grep -qxF -- '$phone' '$keys'"
expect "  the others stay" "$(sort "$keys")" "$(sed -n 's/^HALO_KEY_[A-Za-z0-9_]*=//p' "$sb/cfg/halo/apikeys.env" | sort)"
# Keys are read as systemd reads them: one pair of quotes dropped.
cp "$sb/cfg/halo/apikeys.env" "$sb/apikeys.save"
printf 'HALO_KEY_q="sk-quoted"\n' >>"$sb/cfg/halo/apikeys.env"
run _regen >/dev/null
check "a quoted key reaches the servers without its quotes" grep -qx 'sk-quoted' "$keys"
expect "  'apikey show' prints it the same way" "$(run apikey show q)" "sk-quoted"
first=$(head -1 "$keys")
expect "  the router gets the keys halo read, from router.env" \
  "$(sed -n 's/^HALO_KEY_[A-Za-z0-9_]*=//p' "$sb/cfg/halo/router.env" | sort)" "$(sort "$keys")"
expect "  which only you can read" "$(stat -c %a "$sb/cfg/halo/router.env")" "600"
check "  the desktop app sends the first of them" env XDG_CONFIG_HOME="$sb/cfg" python3 - "$repo" "$first" <<'PY'
import sys
sys.path.insert(0, sys.argv[1] + "/gui")
from halo_gui import apikey
sys.exit(0 if apikey.api_key() == sys.argv[2] else 1)
PY
check "  and so does the guard" env XDG_CONFIG_HOME="$sb/cfg" python3 - "$repo" "$first" <<'PY'
import importlib.machinery, importlib.util, sys
loader = importlib.machinery.SourceFileLoader("hm", sys.argv[1] + "/halo-metrics")
spec = importlib.util.spec_from_loader("hm", loader)
hm = importlib.util.module_from_spec(spec)
loader.exec_module(hm)
sys.exit(0 if hm.api_key() == sys.argv[2] else 1)
PY
# As systemd reads them: the last line for a name wins.
cp "$sb/cfg/halo/apikeys.env" "$sb/apikeys.save2"
printf 'HALO_KEY_d=sk-first\nHALO_KEY_d=sk-second\n' >>"$sb/cfg/halo/apikeys.env"
expect "a name given twice is its last value" "$(run apikey show d)" "sk-second"
printf 'HALO_KEY_d=\n' >>"$sb/cfg/halo/apikeys.env"
run _regen >/dev/null
check "  and an empty last line makes it no key" lacks 'HALO_KEY_d'
run apikey revoke d --yes >/dev/null; rc=$?
expect "an empty key line can still be revoked" "$rc" "0"
check "  and is gone from the file" bash -c "! grep -q '^HALO_KEY_d=' '$sb/cfg/halo/apikeys.env'"
# Bytes that are not UTF-8 survive a rewrite unchanged.
printf 'HALO_KEY_odd=sk-\xe9x\n' >>"$sb/cfg/halo/apikeys.env"
run apikey new extra >/dev/null
check "a rewrite keeps every byte of other lines" grep -qa "$(printf 'HALO_KEY_odd=sk-\xe9x')" "$sb/cfg/halo/apikeys.env"
check "  and such a key is not passed on, raw or changed" bash -c "! LC_ALL=C grep -qax 'sk-.x' '$keys' && ! LC_ALL=C grep -qax 'sk-...x' '$keys'"
# A hand-written key halo cannot use is left alone, never replaced.
printf 'HALO_KEY_key9=my key\nHALO_KEY_bs=sk-a\\b\r\n' >>"$sb/cfg/halo/apikeys.env"
run apikey new key9 >/dev/null 2>&1; rc=$?
check "'apikey new' refuses a name a hand-written line holds" bash -c "[ $rc -ne 0 ] && grep -q '^HALO_KEY_key9=my key' '$sb/cfg/halo/apikeys.env'"
run _regen >/dev/null
check "  a key with a backslash or a space is not used" bash -c "! grep -qxF 'sk-a\\b' '$keys' && ! grep -qxF 'my key' '$keys'"
run apikey revoke extra --yes >/dev/null
check "  a revoke keeps other lines' CRLF endings" bash -c "LC_ALL=C grep -qa \$'^HALO_KEY_bs=sk-a\\\\\\\\b\\r\$' '$sb/cfg/halo/apikeys.env'"
cp "$sb/apikeys.save2" "$sb/cfg/halo/apikeys.env"
run _regen >/dev/null
# Any line ending ends a line; spaces around = are allowed.
printf 'HALO_KEY_cr1=sk-cr1\rHALO_KEY_cr2=sk-cr2\r  HALO_KEY_sp = sk-sp\n' >>"$sb/cfg/halo/apikeys.env"
run _regen >/dev/null
check "keys on CR-ended lines are all found" bash -c "grep -qxF sk-cr1 '$keys' && grep -qxF sk-cr2 '$keys'"
check "  and one written with spaces around =" grep -qxF sk-sp "$keys"
run apikey new sp >/dev/null 2>&1; rc=$?
check "  its name is taken for 'apikey new'" test "$rc" -ne 0
run apikey revoke cr1 --yes >/dev/null
check "  revoking one CR-ended key keeps the next" bash -c "! grep -qxF sk-cr1 '$keys' && grep -qxF sk-cr2 '$keys'"
cp "$sb/apikeys.save2" "$sb/cfg/halo/apikeys.env"
# A key starting with '#' would be a comment in the servers' key file.
printf 'HALO_KEY_hash=#s3cret\n' >>"$sb/cfg/halo/apikeys.env"
out=$(run _regen 2>&1)
check "a key starting with # is not used" bash -c "! grep -qF '#s3cret' '$keys' && ! grep -qF '#s3cret' '$sb/cfg/halo/router.env'"
check "  and halo says which line it ignores" grep -q "HALO_KEY_hash not used" <<<"$out"
check "  and why" grep -q "HALO_KEY_hash not used: .*not start with '#'" <<<"$out"
printf 'HALO_KEY_hash=sk-fine\nHALO_KEY_hash=\n' >>"$sb/cfg/halo/apikeys.env"
out=$(run _regen 2>&1)
check "a key whose last line is empty is named for that reason" grep -q "HALO_KEY_hash not used: the line that counts (the last UTF-8 one) is empty" <<<"$out"
cp "$sb/apikeys.save2" "$sb/cfg/halo/apikeys.env"
# Before halo writes upstream.keys, the app and the guard read apikeys.env by the same rules.
fb="$sb/fallback"; mkdir -p "$fb/halo"
printf 'HALO_KEY_a=sk-old\nHALO_KEY_a="sk-new"\nHALO_KEY_a=sk-\xff\nHALO_KEY_b=sk-b\nHALO_KEY_b=sk-\xef\xbf\xbd\n' >"$fb/halo/apikeys.env"
check "the app's fallback: the last line per name, one pair of quotes" env XDG_CONFIG_HOME="$fb" python3 - "$repo" <<'PY'
import sys
sys.path.insert(0, sys.argv[1] + "/gui")
from halo_gui import apikey
# The non-UTF-8 last line is skipped (the fb2 check below covers a valid U+FFFD line).
sys.exit(0 if apikey.api_key() == "sk-new" else 1)
PY
fb2="$sb/fallback2"; mkdir -p "$fb2/halo"
printf 'HALO_KEY_b=sk-b\nHALO_KEY_b=sk-\xef\xbf\xbd\n' >"$fb2/halo/apikeys.env"
check "  a valid line holding U+FFFD wins and gives no key, as for halo" env XDG_CONFIG_HOME="$fb2" python3 - "$repo" <<'PY'
import sys
sys.path.insert(0, sys.argv[1] + "/gui")
from halo_gui import apikey
sys.exit(0 if apikey.api_key() is None else 1)
PY
check "  and the guard's" env XDG_CONFIG_HOME="$fb" python3 - "$repo" <<'PY'
import importlib.machinery, importlib.util, sys
loader = importlib.machinery.SourceFileLoader("hm", sys.argv[1] + "/halo-metrics")
spec = importlib.util.spec_from_loader("hm", loader)
hm = importlib.util.module_from_spec(spec)
loader.exec_module(hm)
sys.exit(0 if hm.api_key() == "sk-new" else 1)
PY
# A hand-written 'local' halo cannot use is never replaced by a new one.
printf 'HALO_KEY_local=my secret\n' >"$sb/cfg/halo/apikeys.env"
run _regen >/dev/null
check "a hand-written local key stays" grep -q '^HALO_KEY_local=my secret$' "$sb/cfg/halo/apikeys.env"
check "  and the new key gets another name" grep -q '^HALO_KEY_local2=sk-' "$sb/cfg/halo/apikeys.env"
cp "$sb/apikeys.save2" "$sb/cfg/halo/apikeys.env"
run _regen >/dev/null
# One empty key among others: left out of the config, which llama-swap would refuse.
printf 'HALO_KEY_old=\n' >>"$sb/cfg/halo/apikeys.env"
run _regen >/dev/null
check "a key with no value is left out of the router config" lacks 'HALO_KEY_old'
check "  the others stay" has 'HALO_KEY_q'

# An empty value is no key: a real one replaces it, never beside it.
printf 'HALO_KEY_local=\n' >"$sb/cfg/halo/apikeys.env"
run _regen >/dev/null; rc=$?
expect "an empty key is replaced by a real one" "$rc" "0"
expect "  one line for it, not two" "$(grep -c '^HALO_KEY_local=' "$sb/cfg/halo/apikeys.env")" "1"
check "  and the servers get it" grep -q '^sk-' "$keys"
expect "  every reader agrees it exists" "$(run apikey show local | grep -c '^sk-')" "1"
cp "$sb/apikeys.save" "$sb/cfg/halo/apikeys.env"
run _regen >/dev/null
# What /v1/models advertises: per-request context, text out, tools.
run models flags qwen3.6-35b --set parallel=2 --set ctx=65536 >/dev/null
check "a model with two parallel slots advertises half its context" has "context: 32768"
check "chat models say they answer text" has "out: [text]"
check "  and claim no tool support halo cannot know" lacks "tools: true"
run models flags qwen3.6-35b --set "extra=--kv-unified" >/dev/null
check "  a unified cache advertises it whole" has "context: 65536"
run models flags qwen3.6-35b --set "extra=--parallel 4" >/dev/null
check "  --parallel in the extra flags counts (it wins on the command line)" has "context: 16384"
run models flags qwen3.6-35b --unset parallel --unset ctx --unset extra >/dev/null 2>&1
check "doctor takes the unit's key files from systemd, and only for halo's unit" python3 - "$repo" "$sb" <<'PY'
import contextlib, io, os, sys
sys.path.insert(0, sys.argv[1] + "/src")
sb = sys.argv[2]
stub = sb + "/stubctl"
os.makedirs(stub, exist_ok=True)
with open(stub + "/systemctl", "w") as fh:
    fh.write('#!/bin/sh\n[ -n "$STUB_SHOW" ] || exit 1\nprintf "%b" "$STUB_SHOW"\n')
os.chmod(stub + "/systemctl", 0o755)
for var in ("HALO_QUIET", "HALO_JSON"):      # the caller's settings must not change the output
    os.environ.pop(var, None)
os.environ.update({"HOME": sb + "/home", "XDG_CONFIG_HOME": sb + "/unitcheck//cfg", "XDG_DATA_HOME": sb + "/data",
                   "PATH": stub + ":" + os.environ["PATH"]})
from halo import context, service, upstream
def state(show=""):
    os.environ["STUB_SHOW"] = show
    h = context.Halo({})
    return h, upstream.unit_state(h)
def report(show):
    os.environ["STUB_SHOW"] = show
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        upstream.compatibility_report(context.Halo({}))
    return buf.getvalue()
h, st = state()
unit = os.path.normpath(h.unit_dir + "/" + h.service)
other = sb + "/other-units/halo-swap.service"
link = sb + "/linked-units"
assert st is None, "no unit file: nothing to say"
os.makedirs(h.unit_dir, exist_ok=True)
os.makedirs(os.path.dirname(other), exist_ok=True)
try:
    open(unit, "w").write("[Service]\nEnvironmentFile=-%s\n" % h.router_env_file)
    open(other, "w").write("[Service]\n")
    h, st = state()
    assert st is None, "no systemd: nothing to say"
    show = "FragmentPath=%s\\nNeedDaemonReload=%s\\nDropInPaths=%s\\nEnvironmentFiles=%s (ignore_errors=yes)\\n"
    h, st = state(show % ("/nowhere/halo-swap.service", "no", "", h.router_env_file))
    assert st == {"unknown": "/nowhere/halo-swap.service"}, "a path that cannot be compared"
    out = report(show % ("/nowhere/halo-swap.service", "no", "", h.router_env_file))
    assert "could not compare" in out and "[warn]" not in out and "[fail]" not in out, out
    # Quiet: notes are left out, and a section with nothing else prints nothing.
    saved = os.environ.get("HALO_QUIET")
    os.environ["HALO_QUIET"] = "1"
    try:
        out = report(show % ("/nowhere/halo-swap.service", "no", "", h.router_env_file))
    finally:
        if saved is None:
            os.environ.pop("HALO_QUIET", None)
        else:
            os.environ["HALO_QUIET"] = saved
    assert out == "", out
    h, st = state(show % (other, "no", "", h.router_env_file))
    assert st == {"other": other} and not upstream.unit_loads_router_env(h), st
    out = report(show % (other, "no", "", h.router_env_file))
    assert "systemd runs %s from %s" % (h.service, other) in out, out
    h, st = state(show % (unit, "no", "", os.path.normpath(h.router_env_file)))
    assert st["loads"] and upstream.unit_loads_router_env(h), "halo's unit, paths compared normalised"
    h, st = state(show % (unit, "yes", "", h.router_env_file))
    assert st == {"reload": True} and not upstream.unit_loads_router_env(h), st
    assert "daemon-reload" in report(show % (unit, "yes", "", h.router_env_file))
    h, st = state(show % ("", "no", "", ""))
    assert st == {"unseen": True}, "systemd finds no unit of that name: not a reload"
    out = report(show % ("", "no", "", ""))
    assert "finds no" in out and "daemon-reload" in out and "another config directory" in out, out
    h, st = state(show % (unit, "no", unit + ".d/my x.conf", h.apikeys_file))
    assert st["dropins"] and not upstream.unit_loads_router_env(h), st
    # halo's own unit with a drop-in overriding it: a restart will not help.
    open(unit, "w").write(service.router_unit(h))
    out = report(show % (unit, "no", unit + ".d/x.conf", h.apikeys_file))
    assert "halo restart will not help" in out, out
    # systemd naming the unit through a symlinked folder: the same file.
    if os.path.islink(link):
        os.unlink(link)
    os.symlink(h.unit_dir, link)
    h, st = state(show % (link + "/" + h.service, "no", "", h.router_env_file))
    assert st and upstream.unit_loads_router_env(h), "a symlinked spelling of the unit path"
finally:
    for f in (link, unit, other):
        if os.path.lexists(f):
            os.unlink(f)
    import shutil
    shutil.rmtree(os.path.dirname(other), ignore_errors=True)
    shutil.rmtree(sb + "/unitcheck", ignore_errors=True)      # this check's XDG_CONFIG_HOME tree
PY
mv "$sb/cfg/halo/router.env" "$sb/router.env.save"
check "doctor's pin note: judged as setup and update --check judge it" python3 - "$repo" "$sb" <<'PY'
import contextlib, io, json, os, subprocess, sys
sys.path.insert(0, sys.argv[1] + "/src")
sb = sys.argv[2]
for var in ("HALO_QUIET", "HALO_JSON", "HALO_LLAMA_CPP_REPO"):
    os.environ.pop(var, None)
os.environ.update({"HOME": sb + "/home", "XDG_CONFIG_HOME": sb + "/pincheck/cfg", "XDG_DATA_HOME": sb + "/pincheck/data"})
from halo import context, upstream
h = context.Halo({})
lock = upstream.pin(h, "llama.cpp")
os.makedirs(h.bin_dir, exist_ok=True)
os.makedirs(h.build_dir, exist_ok=True)
subprocess.run(["git", "-C", h.build_dir, "init", "-q"], check=True)
def origin(url):
    subprocess.run(["git", "-C", h.build_dir, "remote", "remove", "origin"], stderr=subprocess.DEVNULL)
    subprocess.run(["git", "-C", h.build_dir, "remote", "add", "origin", url], check=True)
def installed(sha=None, record=None):
    for f in ("llama.cpp.installed", "upstream.installed.json"):
        try:
            os.unlink(os.path.join(h.data_dir, f))
        except OSError:
            pass
    if sha:
        open(os.path.join(h.data_dir, "llama.cpp.installed"), "w").write(sha + "\n")
    if record:
        json.dump({"llama.cpp": {"commit": record}}, open(os.path.join(h.data_dir, "upstream.installed.json"), "w"))
def note():
    hh = context.Halo({})
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        upstream.pin_note(hh, hh.out, os.path.join(h.bin_dir, "llama-server"))
    return buf.getvalue()
other = "0123456789abcdef0123456789abcdef01234567"
try:
    origin(lock["repo"] + ".git")         # the pinned repository, spelt with .git
    installed(sha=other)
    assert note() == "", "no llama-server: no note"
    srv = os.path.join(h.bin_dir, "llama-server")
    open(srv, "w").write("#!/bin/sh\n")
    os.chmod(srv, 0o755)
    assert "not the commit upstream.lock.json was tested with" in note(), note()
    installed(sha=lock["commit"][:12])
    assert note() == "", "a short form of the pin is the pin"
    installed(record=other)
    assert "tested with" in note(), "halo's record when llama.cpp.installed is missing"
    origin("https://example.org/fork/llama.cpp")
    installed(sha=other)
    assert note() == "", "a clone of a fork is not pinned"
    # Other spellings of the pinned repository count as it.
    from halo import setup
    for spelling in ("git@github.com:ggml-org/llama.cpp.git", "ssh://git@github.com/ggml-org/llama.cpp",
                     "http://www.GitHub.com/ggml-org/llama.cpp/", "https://github.com/ggerganov/llama.cpp"):
        assert setup.same_repo(lock["repo"], spelling), spelling
    origin("git@github.com:ggml-org/llama.cpp.git")
    assert "tested with" in note(), "an SSH clone of the pinned repository"
    # A malformed record, with a pinned clone present: no crash, and no note
    # (there is no valid installed commit to judge).
    origin(lock["repo"])
    installed(sha=None)
    for rec in ('{"llama.cpp": "abc"}', '{"llama.cpp": {"commit": 123}}', '{"llama.cpp": {"commit": "8"}}'):
        open(os.path.join(h.data_dir, "upstream.installed.json"), "w").write(rec)
        assert note() == "", rec
    installed(sha=other)
    # No origin, or no clone: no note.
    subprocess.run(["git", "-C", h.build_dir, "remote", "remove", "origin"], check=True)
    assert note() == "", "no origin"
    import shutil as _sh
    _sh.rmtree(h.build_dir)
    assert note() == "", "no clone"
    # An empty .git inside a parent repository whose origin is the pinned
    # one: not a clone, never the parent's origin, never fetched or reset.
    from halo import setup as _setup
    parent = os.path.dirname(h.build_dir)
    subprocess.run(["git", "-C", parent, "init", "-q"], check=True)
    subprocess.run(["git", "-C", parent, "remote", "add", "origin", lock["repo"]], check=True)
    os.makedirs(os.path.join(h.build_dir, ".git"))
    assert not _setup.is_clone(h.build_dir) and _setup.clone_origin(h.build_dir) == "", "an empty .git"
    assert _setup.not_a_clone(h.build_dir), "setup refuses to fetch, reset or clone there"
    assert note() == "", "a parent repository's origin is never the clone's"
    # GIT_DIR pointing at another repository changes nothing.
    _sh.rmtree(h.build_dir)
    os.makedirs(h.build_dir)
    subprocess.run(["git", "-C", h.build_dir, "init", "-q"], check=True)
    subprocess.run(["git", "-C", h.build_dir, "remote", "add", "origin", "https://example.org/fork/llama.cpp"], check=True)
    os.environ["GIT_DIR"] = os.path.join(parent, ".git")
    try:
        assert _setup.is_clone(h.build_dir) and "fork" in _setup.clone_origin(h.build_dir), "GIT_DIR ignored"
        assert note() == "", "the clone's own (fork) origin, not GIT_DIR's"
    finally:
        os.environ.pop("GIT_DIR")
    _sh.rmtree(os.path.join(parent, ".git"))
    # core.bare=true in a clone's own config does not change the answer
    # (the work tree is pinned, as git() pins it for fetch and reset).
    cb = os.path.join(sb, "pincheck", "corebare")
    subprocess.run(["git", "init", "-q", cb], check=True)
    subprocess.run(["git", "-C", cb, "config", "core.bare", "true"], check=True)
    assert _setup.is_clone(cb) is True, "a clone with core.bare=true"
    # A bare repository as the folder itself is not a clone of its own.
    bare = os.path.join(sb, "pincheck", "bare")
    subprocess.run(["git", "init", "-q", "--bare", bare], check=True)
    assert _setup.is_clone(bare) is False, "a bare repository"
    # A ':' in the parent path defeats GIT_CEILING_DIRECTORIES: an empty .git
    # inside a repository must still not count as a clone.
    colon = os.path.join(sb, "pincheck", "a:b", "llama.cpp")
    os.makedirs(os.path.join(colon, ".git"))
    subprocess.run(["git", "-C", os.path.join(sb, "pincheck"), "init", "-q"], check=True)
    try:
        assert _setup.is_clone(colon) is False and _setup.not_a_clone(colon), "the repository git opens must be its own"
    finally:
        _sh.rmtree(os.path.join(sb, "pincheck", ".git"))
    # .git leading elsewhere is never the folder's own: a symlink, or a
    # gitfile into another repository.
    other_repo = os.path.join(sb, "pincheck", "otherrepo")
    subprocess.run(["git", "init", "-q", other_repo], check=True)
    for name, make in (("symlinked", lambda p: os.symlink(os.path.join(other_repo, ".git"), os.path.join(p, ".git"))),
                       ("gitfile", lambda p: open(os.path.join(p, ".git"), "w").write(
                           "gitdir: %s\n" % os.path.join(other_repo, ".git")))):
        p = os.path.join(sb, "pincheck", name)
        os.makedirs(p)
        make(p)
        assert _setup.is_clone(p) is False, name
    # A linked worktree shares its main repository's objects and shallow
    # file: not a plain clone of its own either (with the user's global git
    # config kept out of these calls).
    genv = dict(os.environ, GIT_CONFIG_GLOBAL="/dev/null", GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t",
                GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")
    subprocess.run(["git", "-C", other_repo, "commit", "-q", "--allow-empty", "-m", "x"], check=True, env=genv)
    wt = os.path.join(sb, "pincheck", "worktree")
    subprocess.run(["git", "-C", other_repo, "worktree", "add", "-q", wt], check=True, env=genv)
    assert _setup.is_clone(wt) is False, "a linked worktree"
    try:
        _setup.clone_check(wt, _setup.BuildFailed)
        raise SystemExit("clone_check accepted a worktree")
    except _setup.BuildFailed as e:
        assert "worktree, submodule" in str(e), e
    # A .git file that links nowhere: the plain message, and no git call needed.
    junk = os.path.join(sb, "pincheck", "junkgit")
    os.makedirs(junk)
    open(os.path.join(junk, ".git"), "w").write("garbage\n")
    assert _setup.is_clone(junk) is False
    try:
        _setup.clone_check(junk, _setup.BuildFailed)
        raise SystemExit("clone_check accepted a junk .git")
    except _setup.BuildFailed as e:
        assert "not a git clone of its own" in str(e) and "worktree" not in str(e), e
    # setup with llama-server gone starts over (tested pin, no rollback
    # target, stale records removed); update keeps its rollback target.
    calls = {}
    saved = (_setup.git, _setup.checkout_pin, _setup.build_llama_cpp)
    _setup.git = lambda *a: 0
    _setup.checkout_pin = lambda *a: calls.setdefault("pin", True)
    _setup.build_llama_cpp = lambda hh, previous: calls.__setitem__("previous", previous)
    clone = context.Halo({}).build_dir
    _sh.rmtree(clone, ignore_errors=True)
    subprocess.run(["git", "init", "-q", clone], check=True)
    for f, v in (("llama.cpp.installed", other), ("last-known-good.sha", other)):
        open(os.path.join(h.data_dir, f), "w").write(v + "\n")
    srv = os.path.join(h.bin_dir, "llama-server")
    os.unlink(srv)                       # llama-server gone
    try:
        _setup.setup_llama_cpp(context.Halo({}))
        assert calls.get("pin") and calls["previous"] == "", calls
        assert not os.path.exists(os.path.join(h.data_dir, "last-known-good.sha")), "no rollback target after the build"
        # A fresh build that fails: both records stay as they were (rollback).
        for f, v in (("llama.cpp.installed", other), ("last-known-good.sha", other)):
            open(os.path.join(h.data_dir, f), "w").write(v + "\n")
        def failing(hh, previous):
            raise _setup.BuildFailed("cmake failed")
        _setup.build_llama_cpp = failing
        try:
            _setup.setup_llama_cpp(context.Halo({}))
        except _setup.BuildFailed:
            pass
        assert os.path.exists(os.path.join(h.data_dir, "last-known-good.sha")), "rollback still possible"
        assert _setup.llama_installed_sha(context.Halo({})) == other, "rollback still sees the old install"
        assert _setup.installed_report_sha(context.Halo({})) == "", "nothing reported installed without llama-server"
        _setup.build_llama_cpp = lambda hh, previous: calls.__setitem__("previous", previous)
        # llama-server installed, clone deleted: update moves on from the
        # installed commit and keeps the rollback target.
        open(srv, "w").write("#!/bin/sh\n")
        os.chmod(srv, 0o755)
        for f, v in (("llama.cpp.installed", other), ("last-known-good.sha", "2222222")):
            open(os.path.join(h.data_dir, f), "w").write(v + "\n")
        _sh.rmtree(context.Halo({}).build_dir)
        calls.clear()
        _setup.setup_llama_cpp(context.Halo({}), update=True)
        assert calls["previous"] == other and not calls.get("pin"), "update re-clones at the newest, not the pin"
        assert open(os.path.join(h.data_dir, "last-known-good.sha")).read() == "2222222\n", "target kept"
        os.unlink(srv)
        subprocess.run(["git", "init", "-q", context.Halo({}).build_dir], check=True)   # the clone back for what follows
        # Rollback with llama-server gone: builds the target, records no
        # return target, and fetches the source again when it was removed.
        gitcalls = []
        _setup.git = lambda *a: gitcalls.append(a) or 0
        real_capture = _setup.capture
        _setup.capture = lambda argv: ((0, "") if argv[:2] == ["git", "-C"] and "cat-file" in argv
                                       else real_capture(argv))
        built = {}
        _setup.build_llama_cpp = lambda hh, previous: built.__setitem__("previous", previous)
        real_swap = _setup.write_swap_config
        _setup.write_swap_config = lambda hh: None
        for f, v in (("llama.cpp.installed", other), ("last-known-good.sha", "3333333")):
            open(os.path.join(h.data_dir, f), "w").write(v + "\n")
        _sh.rmtree(context.Halo({}).build_dir)
        try:
            _setup.update_rollback(context.Halo({"yes": True}))
        finally:
            _setup.write_swap_config = real_swap
            _setup.capture = real_capture
            _setup.git = lambda *a: 0
            _setup.build_llama_cpp = lambda hh, previous: calls.__setitem__("previous", previous)
        assert any(c[:1] == ("clone",) for c in gitcalls), "the removed source is fetched again"
        assert built.get("previous") == "", "no return target without binaries"
        _setup.build_llama_cpp = lambda hh, previous: calls.__setitem__("previous", previous)
        _setup.git = lambda *a: 0
        subprocess.run(["git", "init", "-q", context.Halo({}).build_dir], check=True)
        # A broken symlink where the folder belongs is called that.
        dangling = os.path.join(sb, "pincheck", "dangling")
        os.symlink(os.path.join(sb, "pincheck", "nowhere"), dangling)
        assert "a broken symlink" in _setup.not_a_folder_message(dangling)
        # update --check names a stray file where an aux source belongs.
        wbin = os.path.join(h.bin_dir, "whisper-server")
        open(wbin, "w").write("#!/bin/sh\n")
        os.chmod(wbin, 0o755)
        wdir = os.path.join(h.data_dir, "whisper.cpp")
        _sh.rmtree(wdir, ignore_errors=True)
        open(wdir, "w").write("x")
        from halo import upstream as _up
        _up.record(context.Halo({}), "whisper.cpp", {"commit": "4444444"})       # halo built it
        assert _setup.aux_installed(context.Halo({}), "whisper.cpp", "whisper-server"), "a stray file is reported, not skipped"
        saved_api = os.environ.get("HALO_LLAMA_SWAP_API")
        os.environ["HALO_LLAMA_SWAP_API"] = "file://" + os.path.join(sb, "pincheck", "none")   # no network
        hq = context.Halo({"json": True})
        buf = io.StringIO()
        real_cap = _setup.capture
        _setup.capture = lambda argv: (1, "")     # no network in the check
        real_ls = _setup.ls_remote_head
        _setup.ls_remote_head = lambda url: (128, "", "fatal: offline")
        try:
            with contextlib.redirect_stdout(buf):
                _setup.update_check(hq)
        finally:
            _setup.capture = real_cap
            _setup.ls_remote_head = real_ls
            if saved_api is None:
                os.environ.pop("HALO_LLAMA_SWAP_API", None)
            else:
                os.environ["HALO_LLAMA_SWAP_API"] = saved_api
        rep = json.loads(buf.getvalue())
        assert "is a file, not a folder" in (rep["whisper_cpp"]["problem"] or ""), rep["whisper_cpp"]
        os.unlink(wdir)
        # Its source removed: update --check says update clones it again, with
        # the recorded commit as local and no made-up one.
        os.environ["HALO_LLAMA_SWAP_API"] = "file://" + os.path.join(sb, "pincheck", "none")
        buf = io.StringIO()
        _setup.capture = lambda argv: (1, "")
        _setup.ls_remote_head = lambda url: (0, "5555555555\tHEAD\n", "")
        try:
            with contextlib.redirect_stdout(buf):
                _setup.update_check(context.Halo({"json": True}))
        finally:
            _setup.capture = real_cap
            _setup.ls_remote_head = real_ls
            if saved_api is None:
                os.environ.pop("HALO_LLAMA_SWAP_API", None)
            else:
                os.environ["HALO_LLAMA_SWAP_API"] = saved_api
        wj = json.loads(buf.getvalue())["whisper_cpp"]
        assert wj["local"] == "4444444" and "clones it again" in (wj["problem"] or ""), wj
        # An existing aux clone without its binary takes the tested pin; with
        # the binary it stays at the newest.
        subprocess.run(["git", "init", "-q", wdir], check=True)
        pins = []
        class _Stop(Exception):
            pass
        def pin_and_stop(*a):
            pins.append(a[1])
            raise _Stop()
        saved_aux = (_setup.git, _setup.checkout_pin)
        _setup.git = lambda *a: 0
        _setup.checkout_pin = pin_and_stop
        real_run = _setup.run
        _setup.run = lambda argv, **kw: (_ for _ in ()).throw(_Stop())    # stop before cmake
        try:
            for with_bin, want in ((True, []), (False, ["whisper.cpp"])):
                pins.clear()
                if not with_bin:
                    os.unlink(wbin)
                try:
                    _setup.build_aux(context.Halo({}), "whisper.cpp", "HALO_WHISPER_REPO", "https://example.org/w",
                                     "whisper-server", [], False)
                except _Stop:
                    pass
                assert pins == want, (with_bin, pins)
        finally:
            _setup.git, _setup.checkout_pin = saved_aux
            _setup.run = real_run
        _sh.rmtree(wdir)
        # A binary halo did not build (no source, no record) is left alone;
        # one halo built (its record) has a removed source cloned again, at
        # the newest commit, not the pin.
        open(wbin, "w").write("#!/bin/sh\n")
        os.chmod(wbin, 0o755)
        _up.record(context.Halo({}), "whisper.cpp", {"commit": ""})
        os.makedirs(wdir)                                  # an empty folder is no sign of halo either
        assert not _setup.aux_installed(context.Halo({}), "whisper.cpp", "whisper-server"), "not halo's"
        assert _setup.aux_unowned(context.Halo({}), "whisper.cpp", "whisper-server")
        msg = _setup.aux_unowned_message(context.Halo({}), "whisper.cpp", "whisper-server", False)
        assert "halo setup --whisper-only" in msg, msg
        open(os.path.join(wdir, "mine"), "w").write("x")       # a foreign folder: move it away first
        msg = _setup.aux_unowned_message(context.Halo({}), "whisper.cpp", "whisper-server", False)
        assert "move it away" in msg and "--whisper-only" in msg, msg
        os.unlink(os.path.join(wdir, "mine"))
        os.rmdir(wdir)
        # A folder git cannot read, with no record: left alone, not rebuilt.
        real_is_clone = _setup.is_clone
        _setup.is_clone = lambda d: None
        try:
            assert _setup.aux_ownership(context.Halo({}), "whisper.cpp", "whisper-server")[0] == "unknown"
        finally:
            _setup.is_clone = real_is_clone
        # The newest commit is the remote's HEAD exactly, never another ref
        # that ends in /HEAD, and never master in its place.
        real_cap2 = _setup.ls_remote_head
        _setup.ls_remote_head = lambda url: (0, "7777777\trefs/remotes/origin/HEAD\n6666666\tHEAD\n", "")
        try:
            assert _setup.remote_newest("file:///x") == "6666666"
            _setup.ls_remote_head = lambda url: (0, "7777777\trefs/remotes/origin/HEAD\n", "")
            assert _setup.remote_newest("file:///x") == ""
            assert "names no default branch" in _setup.remote_head("file:///x")[1]
            # Unreachable: git's own reason, with any token left out of the URL.
            # (git is not asked: its answer is stubbed, offline.)
            sec = "https://bob:SECRET@example.invalid/r.git"
            _setup.ls_remote_head = lambda url: (128, "", "fatal: unable to access '%s/': Could not resolve host\n"
                                                 "fatal: Could not read from remote repository.\n" % url)
            sha, why = _setup.remote_head(sec)
            assert sha == "" and "SECRET" not in why and "could not be resolved" in why, why
            assert _setup.safe_url(sec) == "https://***@example.invalid/r.git"
            assert _setup.safe_url("ssh://git@github.com/o/r.git") == "ssh://git@github.com/o/r.git", "a login stays"
            assert _setup.safe_url("git@github.com:o/r.git") == "git@github.com:o/r.git"
            assert _setup.safe_url("https://h/r.git?access_token=XYZ") == "https://h/r.git?***"
            assert _setup.safe_url("bob:TOK@host:o/r.git") == "***@host:o/r.git"
            assert _setup.safe_url("https://ghp_TOKEN@github.com/o/r") == "https://***@github.com/o/r", "token as user"
            assert "pa/ss" not in _setup.safe_url("https://bob:pa/ss@host/r.git"), _setup.safe_url("https://bob:pa/ss@host/r.git")
            for u, want in (("https://bob:pa?ss@host/r.git", "https://***"),
                            ("ssh://git@h:2222/o/r.git", "ssh://git@h:2222/o/r.git"),
                            ("https://bob:2024/pw@host/r.git", "https://***"),
                            ("https://bob:/pw@host/r", "https://***"),
                            ("https://ab/cd@host/r", "https://***"),
                            ("https://bob:p@ss/w@host/r", "https://***"),
                            ("https://bob:secr?et/x@host/r", "https://***"),
                            ("https://bob:pa#ss/w@host/r", "https://***"),
                            ("https://github.com/o/r@v1/x", "https://***"),
                            ("https://host/r.git#tok", "https://host/r.git#***"),
                            ("ssh://git@h:2222/o/r@x.git", "ssh://***"),
                            ("https://bob:it's@host/r", "https://***@host/r"),
                            ("https://bob:pa ss@host/r", "https://***"),
                            ("https://github.com/o/r", "https://github.com/o/r"),
                            ("/srv/a@h:b", "/srv/a@h:b"),
                            ("bob:pa/ss@host:o/r.git", "***@host:o/r.git"),
                            ("git@h:o/r@x.git", "***")):
                assert _setup.safe_url(u) == want, (u, _setup.safe_url(u), want)
            # git's own text, with the user part already dropped by git, still loses the query.
            assert "XYZ" not in _setup.redact("fatal: unable to access 'https://h/r.git?access_token=XYZ/': x")
            # ssh's reason wins over a warning and git's generic trailer.
            _setup.ls_remote_head = lambda url: (128, "", "Warning: Permanently added 'h' (ED25519)\n"
                                                 "git@h: Permission denied (publickey).\n"
                                                 "fatal: Could not read from remote repository.\n\n"
                                                 "Please make sure you have the correct access rights\n"
                                                 "and the repository exists.\n")
            why = _setup.remote_head("git@h:o/r.git")[1]
            assert "Permission denied" in why, why
            _setup.ls_remote_head = lambda url: (128, "", "bob:TOK@host: Permission denied (publickey).\n")
            why = _setup.remote_head("bob:TOK@host:o/r.git")[1]
            assert "TOK" not in why and "refused the key" in why, why   # the server offers publickey only
            _setup.ls_remote_head = lambda url: (128, "", "u:tokx@h: Permission denied (publickey).\n")
            why = _setup.remote_head("ssh://u:tokx@h/r")[1]
            assert "tokx" not in why, why
            _setup.ls_remote_head = lambda url: (128, "", "u:tokx@h: Permission denied (publickey).\n")
            why = _setup.remote_head("ssh://u%3Atokx@h/r")[1]
            assert "tokx" not in why, why
            _setup.ls_remote_head = lambda url: (128, "", "Please login as the user tokx.\nssh: Could not resolve hostname h\n")
            why = _setup.remote_head("ssh://ssh:tokx@h/r")[1]
            assert "tokx" not in why and "could not be resolved" in why, why
            _setup.ls_remote_head = lambda url: (128, "", "fatal: '//u:tokx@h/x' does not appear to be a git repository\n")
            why = _setup.remote_head("my_scheme://u:tokx@h/x")[1]
            assert "tokx" not in why, why
            for u, want in ((" https://u:tok@h/x", " https://***@h/x"),
                            ("https://git@a/x,https://u:tok@b/y", "https://***"),
                            ("u:tok@host:a://b", "***@host:a://b"),
                            ("git@h:o/r,https://u:tok@b/y", "***"),
                            ("bob@h:o/r,https://u:tok@b/y", "***"),
                            ("https://git@h/x tok@other", "https://***"),
                            ("ssh://git@h/@scope/r", "ssh://***")):
                got = _setup.safe_url(u)
                assert got == want and "tok" not in got, (u, got, want)
            assert "tok" not in _setup.safe_url("my_scheme://u:tok@h/x")
            assert "abc" not in _setup.safe_url("https://h?access_token=abc@def")
            # A URL holding a login: the kind of failure, none of git's text.
            for u, err in (("ssh://tokq@h/o/r@x.git", "tokq@h: Permission denied (publickey).\n"),
                           ("ssh://bob:pa/ssq@h/r", "ssh: Could not resolve hostname bob:pa: Name or service not known\n"),
                           ("ssh://ab@h/r", "ab@h: Permission denied (publickey).\n")):
                _setup.ls_remote_head = lambda url, err=err: (128, "", err)
                why = _setup.remote_head(u)[1]
                assert "tokq" not in why and "pa/ss" not in why and "bob:pa" not in why and "ab@" not in why, why
            for u, err, want in (("ssh://bob@sslgit.example/r", "kex: Connection reset by peer\n", "not shown"),
                                 ("ssh://bob@h/r", "sh: 1: myssh: not found\n", "not shown"),
                                 ("ssh://bob:pw9@h/r", "bob@h: Permission denied (publickey,password).\n",
                                  "never uses a password"),
                                 ("https://u:tk9@h/r", "fatal: unable to access: The requested URL returned error: 404\n",
                                  "not found there")):
                _setup.ls_remote_head = lambda url, err=err: (128, "", err)
                why = _setup.remote_head(u)[1]
                assert want in why and "pw9" not in why and "tk9" not in why, (u, why)
            _setup.ls_remote_head = lambda url: (124, "", _setup.OwnReason("no answer within 60 seconds"))
            assert "no answer within 60 seconds" in _setup.remote_head("https://u:tk9@h/r")[1]
            # No login (a fragment only): git's own words, redacted.
            _setup.ls_remote_head = lambda url: (128, "", "fatal: something odd\n")
            assert "something odd" in _setup.remote_head("https://host/r.git")[1]
            assert "not shown" in _setup.remote_head("https://host/r.git#tok")[1], "a hidden fragment: kind only"
            # An scp login git rewrote in (insteadOf) is hidden in git's text too.
            _setup.ls_remote_head = lambda url: (128, "", "bob:TK9@host: Permission denied (publickey).\n")
            why = _setup.remote_head("ssh://host/r")[1]
            assert "TK9" not in why and "refused the key" in why, why   # publickey only: the key, not a password
            # A user from ~/.ssh/config: the reason's kind and hint stay.
            _setup.ls_remote_head = lambda url: (128, "", "dz@forge: Permission denied (publickey).\n"
                                                 "fatal: Could not read from remote repository.\n")
            why = _setup.remote_head("ssh://forge/x/halo.git")[1]
            assert "refused the key" in why and "ssh-agent" in why, why
            # A git URL with a port in git's text is kept.
            assert "forge:2222" in _setup.redact_text("fatal: 'ssh://git@forge:2222/x/halo.git' not found")
            assert "tk9" not in _setup.redact_text("bob:tk9@my_forge: Permission denied (publickey).")
            assert "tk9" not in _setup.redact_text("bob:tk9@::1: Permission denied (publickey).")
            assert "reflog" in _setup.redact_text("warning: HEAD@{1}: reflog")
            for t in ("bob:pw9@bücher.example: Permission denied (publickey).", "bob:pw9@my~host: x",
                      "fatal: 'bob:pw9@my+host:repo' does not appear to be a git repository", "bob:pw9@: x"):
                assert "pw9" not in _setup.redact_text(t), t
            # One strict rule: a login in git's text is shown only when it is
            # exactly git (or scheme://git), wrapped or not; anything else
            # hides the line, keeping its kind of failure.
            for t in ("git@forge: Permission denied (publickey).", "<git@forge>: x", "'git@h:r' x", "`git@h:r` x",
                      "see <ssh://git@forge:22/r.git>: x", "fatal: 'ssh://git@forge:2222/x/halo.git' not found"):
                assert "not shown" not in _setup.redact_text(t), t
            for t in ("ssh:bob@h: Permission denied (publickey).", "tok3n:git@host:repo x", "deploy:git@forge: x",
                      "bob:x=git@host: x", "bob:s3,git@host: x", "bob:s3[git@host: x", "bob:s3<git@host: x",
                      "bob:pa/git@host: x", "bob:x(git@host: x", "bob:x'git@host: x", "tok3n/git@host: x",
                      "s3cr3t=git@host: x", "s3cr3t,git@host: x", "bob\xa0git@h: x", "fatal:git@h: x", "Error:git@h: x",
                      "ssh:/tok/git@h: x", "ssh:'//tok3n/git@h: x", "remote:git@h: x", "url=git@forge:repo: x",
                      "fatal: '/srv/git@mirror:repo' does not appear to be a git repository"):
                got = _setup.redact_text(t)
                assert "not shown" in got, t
                for secret in ("tok", "s3", "deploy", "bob", "pa/", "x="):
                    assert secret not in got, (t, got)
            assert "refused the key" in _setup.redact_text("bob@h: Permission denied (publickey).")
            assert "refused the key" in _setup.redact_text("bob@h: Permission denied (publickey,password).")
            # Key or password: a login in git's text is never parsed for a
            # password; with a server taking both, halo names both.
            for t in ("fatal:'bob@host", "url=ssh://bob@host", "remote.origin.url=ssh://bob@host", "bob@h",
                      "bob:pa/ss@host", "bob:(pw@host", "fatal:ssh://bob@host:22", "Error:git@forge", "ssh:hunter2@host",
                      "bob:pa=ss@host", "git:pw@forge", "ERROR:pw@host"):
                got = _setup.redact_text(t + ": Permission denied (publickey,password).")
                assert "also takes an interactive login" in got and "ssh-agent" not in got, (t, got)
                for secret in ("hunter2", "pa/ss", "(pw", "pa=ss", ":pw@"):
                    assert secret not in got, (t, got)
            got = _setup.redact_text("bob@forge: Permission denied (publickey,keyboard-interactive).")
            assert "also takes an interactive login" in got, got
            # A jump host's password offer does not speak for the target.
            _setup.ls_remote_head = lambda url: (128, "", "alice@jump: Permission denied (publickey,password).\n"
                                                 "bob@forge: Permission denied (publickey).\nfatal: weird\n")
            why = _setup.remote_head("ssh://bob@forge/r")[1]
            assert "also takes an interactive login" not in why, why
            # An scp path holding @ and : is no login.
            assert _setup.url_user("forge:/srv/a@b:c") == ""
            # A shown URL still says the server takes a password; hints joined with ;.
            _setup.ls_remote_head = lambda url: (128, "", "git@forge: Permission denied (publickey,password).\n")
            why = _setup.remote_head("ssh://git@forge/r")[1]
            assert "also takes an interactive login" in why and "))" not in why, why
            assert ".;" not in why, why
            _setup.ls_remote_head = lambda url: (128, "", "bob@forge: Permission denied (publickey,password).\n")
            why = _setup.remote_head("ssh://forge/r")[1]
            assert "((" not in why and "not shown" in why, why
            assert _setup.url_user("u:p@[::1]:repo") == "u:p"
            _setup.ls_remote_head = lambda url: (128, "", "dz@h: Permission denied (password).\n")
            assert "never uses a password written" in _setup.remote_head("ssh://dz:pw9@h/r")[1]
            _setup.ls_remote_head = lambda url: (128, "", "bob@h: Permission denied (publickey,password).\n")
            assert "interactive login" in _setup.remote_head("ssh://bob:@h/r")[1], "an empty password is none"
            _setup.ls_remote_head = lambda url: (128, "", "warning: Connection timed out somewhere\nfatal: weird\n")
            assert "timed out" not in _setup.remote_head("ssh://bob:x9@h/r")[1], "a warning does not decide"
            _setup.ls_remote_head = lambda url: (128, "", "Connection closed by 1.2.3.4 port 22.\n"
                                                 "git@forge: Permission denied (publickey).\n")
            assert ".;" not in _setup.remote_head("ssh://git@forge/r")[1]
            _setup.ls_remote_head = lambda url: (128, "", "fatal: unable to access foo...\n")
            assert "foo..." in _setup.remote_head("ssh://git@forge/r")[1]
            assert _setup.url_user("[dz:pw9@h]:r") == "dz:pw9"
            assert _setup.safe_url("[dz:pw9@h]:r") == "[***@h]:r" and not _setup.has_login("[git@h]:r")
            assert _setup.has_login("[dz:pw9@h]:r")
            for u in ("[git@h]:o/r,https://u:tok@b/y", "[h]:o/r,https://u:tok@b/y", "[bob@h]:o/r,https://u:tok@b/y",
                      "[h]:tok@x", "[h]:tok@[b]:c"):
                assert _setup.safe_url(u) == "***" and _setup.has_login(u), u
            _setup.ls_remote_head = lambda url: (128, "", "warning: x\n")
            assert "warning: x" in _setup.remote_head("ssh://h/r")[1]
            assert _setup.safe_url("[proj]/me@work") == "[proj]/me@work" and not _setup.has_login("[proj]/me@work")
            assert _setup.safe_url("[bob@h]:r\n").endswith("\n") == _setup.safe_url("[git@h]:r\n").endswith("\n")
            _setup.ls_remote_head = lambda url: (128, "", "ssh_askpass: exec(/usr/bin/ssh-askpass): No such file\nhint: try again\n")
            why = _setup.remote_head("ssh://h/r")[1]
            assert "ssh_askpass" not in why and "try again" in why, why
            _setup.ls_remote_head = lambda url: (128, "", "bob@h: Permission denied (publickey).\n"
                                                 "warning: Connection timed out somewhere\n")
            assert "refused the key" in _setup.remote_head("ssh://bob:x9@h/r")[1]
            for e in ("warning: Connection timed out somewhere\n", "hint: Permission denied (publickey)\n"):
                _setup.ls_remote_head = lambda url, e=e: (128, "", e)
                why = _setup.remote_head("ssh://bob:x9@h/r")[1]
                assert "timed out" not in why and "refused the key" not in why, why
            _setup.ls_remote_head = lambda url: (128, "", "a.\n.\n")
            assert "; )" not in _setup.remote_head("ssh://h/r")[1]
            _setup.ls_remote_head = lambda url: (128, "", "dz@h: Permission denied (keyboard-interactive).\n")
            assert "interactive login" in _setup.remote_head("ssh://dz:pw9@h/r")[1]
            for t in ("bob:s3cr***@host: Permission denied (publickey).", "tok3n***@forge: x"):
                got = _setup.redact_text(t)
                assert "not shown" in got and "s3cr" not in got and "tok3n" not in got, (t, got)
            # The configured URL holding a password: credentials wanted.
            _setup.ls_remote_head = lambda url: (128, "", "bob@h: Permission denied (publickey,password).\n")
            assert "never uses a password written" in _setup.remote_head("ssh://bob:pw9@h/r")[1]
            why = _setup.remote_head("ssh://h/r")[1]
            assert "also takes an interactive login" in why and "ssh-agent" in why, why
            assert not _setup._is_git_login("ssh://evil/git") and _setup._is_git_login("ssh://git")
            # git's text that merely looks like halo's own is still git's.
            _setup.ls_remote_head = lambda url: (127, "", "no temporary file could be made (tk9)")
            assert "tk9" not in _setup.remote_head("https://u:tk9@h/r")[1]
            # Unknown reason, no login in the URL: git's line, not an earlier line's kind.
            _setup.ls_remote_head = lambda url: (128, "", "alice@jump: Permission denied (publickey).\n"
                                                 "fatal: unable to access: weird thing\n")
            why = _setup.remote_head("ssh://forge/r")[1]
            assert "weird thing" in why and "ssh-agent" not in why, why
            _setup.ls_remote_head = lambda url: (128, "", "alice:pw@jump: Permission denied (publickey,password).\n"
                                                 "bob@forge: Permission denied (publickey).\n")
            assert "ssh-agent" in _setup.remote_head("ssh://forge/r")[1]
            _setup.ls_remote_head = lambda url: (127, "", _setup.OwnReason("no temporary file could be made (No space left on device)"))
            assert "No space left" in _setup.remote_head("https://u:tk9@h/r")[1]
            assert "refused the key" in _setup.redact_text("bob:TK@host: Permission denied (publickey).")
            _setup.ls_remote_head = lambda url: (128, "", "alice@jump: Connection refused\nbob@forge: Permission denied (password).\n")
            assert "does not prompt" in _setup.remote_head("ssh://forge/r")[1]
            _setup.ls_remote_head = lambda url: (128, "", "alice@jump: Permission denied (publickey,password).\n"
                                                 "ssh: connect to host forge port 22: Connection refused\n")
            assert "connection was refused" in _setup.remote_head("ssh://bob@forge/r")[1]
            assert "also takes an interactive login" in _setup.redact_text("bob:tk9@forge: Permission denied (publickey,password).")
            C = _setup.classify_git_failure
            assert "asks for credentials" not in C("dz@h: Permission denied (gssapi-with-mic,publickey,password).")
            assert "refused the key" in C("bob@h: Permission denied (gssapi-keyex,gssapi-with-mic,publickey).")
            assert "resolved" in C("Resolving timed out after 5000 milliseconds")
            _setup.ls_remote_head = lambda url: (128, "", "Permission denied, please try again.\n"
                                                 "fatal: repository 'ssh://forge/x' not found\n")
            why = _setup.remote_head("ssh://forge/x")[1]
            assert "not found" in why and "credentials" not in why, why
            for u, err, want in (("ssh://bob@h/r", "bob@h: Permission denied (publickey,gssapi-keyex,gssapi-with-mic).\n",
                                  "refused the key"),
                                 ("https://u:tk9@h/r", "fatal: unable to access 'https://h/r/': Failed to connect to h "
                                  "port 443 after 130000 ms: Connection timed out\n", "timed out"),
                                 ("ssh://host:2222/llama@b4500", "Permission denied (publickey).\n", "refused the key"),
                                 ("https://u:tk9@h/r", "SSL: no alternative certificate subject name matches\n", "TLS"),
                                 ("ssh://host/r?tok=SEC9", "fatal: '/r?tok=SEC9' does not appear to be a git repository\n",
                                  "not found there")):
                _setup.ls_remote_head = lambda url, err=err: (128, "", err)
                why = _setup.remote_head(u)[1]
                assert want in why and "SEC9" not in why and "tk9" not in why, (u, why)
            _setup.ls_remote_head = lambda url: (124, "", "fatal: unable to access 'https://u:pw9@h/r/': x")
            assert "pw9" not in _setup.remote_head("https://u:pw9@h/r")[1]
            assert "p@ss" not in _setup.redact_text("bob:p@ss@host: Permission denied (publickey).")
            for t in ("bob:p/ss9@host: Permission denied (publickey).", "bob:p'ss9@host: x", "bob:p ss9@host: x"):
                assert "ss9" not in _setup.redact_text(t), t
            assert "git@host: Permission denied" in _setup.redact_text("git@host: Permission denied (publickey).")
            for u, err, want in (("https://u:tk9@127.0.0.1:1/x", "fatal: unable to access 'x': Failed to connect to "
                                  "127.0.0.1:1 after 0 ms: Could not connect to server\n", "could not be made"),
                                 ("ssh://u:tk9@h/r", "ssh: connect to host h port 22: No route to host\n", "could not be reached"),
                                 ("ssh://dz@h/r", "dz@h: Permission denied (publickey,password).\n", "refused the key"),
                                 ("ssh://dz:pw9@h/r", "dz@h: Permission denied (publickey,password).\n", "never uses a password"),
                                 ("ssh://dz:pw9@h/r", "dz@h: Permission denied (password).\n", "never uses a password written"),
                                 ("https://u:tk9@h/r", "Failed to connect to h port 443 after 75000 ms: Timeout was reached\n",
                                  "timed out")):
                _setup.ls_remote_head = lambda url, err=err: (128, "", err)
                why = _setup.remote_head(u)[1]
                assert want in why and "tk9" not in why and "pw9" not in why, (u, why)
            _setup.ls_remote_head = lambda url: (127, "", _setup.OwnReason("git could not run (No such file or directory)"))
            assert "No such file or directory" in _setup.remote_head("https://u:tk9@h/r")[1]
            # A local path: git's own reason, untouched.
            _setup.ls_remote_head = lambda url: (128, "", "fatal: '%s' does not appear to be a git repository\n" % url)
            why = _setup.remote_head("/home/me/src/llama@b4500")[1]
            assert "does not appear to be a git repository" in why, why
            assert "SECRET" not in _setup.clone_failure(sec, "x")
            _setup.ls_remote_head = real_cap2
            # A URL that looks like an option is never taken as one (local, no network).
            assert _setup.remote_head("--upload-pack=touch " + os.path.join(sb, "pwned"))[0] == ""
            assert not os.path.exists(os.path.join(sb, "pwned"))
        finally:
            _setup.ls_remote_head = real_cap2
        _up.record(context.Halo({}), "whisper.cpp", {"commit": "4444444"})
        assert _setup.aux_installed(context.Halo({}), "whisper.cpp", "whisper-server"), "halo's, source removed"
        gitcalls2, pins = [], []
        _setup.git = lambda *a: gitcalls2.append(a) or 0
        _setup.checkout_pin = lambda *a: pins.append(a[1])
        _setup.run = lambda argv, **kw: (_ for _ in ()).throw(_Stop())
        try:
            _setup.build_aux(context.Halo({}), "whisper.cpp", "HALO_WHISPER_REPO", "https://example.org/w",
                             "whisper-server", [], False)
        except _Stop:
            pass
        finally:
            _setup.git, _setup.checkout_pin = saved_aux
            _setup.run = real_run
        assert any(c[:1] == ("clone",) for c in gitcalls2) and pins == [], (gitcalls2, pins)
        # fetch_failure: a clone without origin is told to add one; with one,
        # the reason names the repository.
        fdir = os.path.join(sb, "pincheck", "noorigin")
        subprocess.run(["git", "init", "-q", fdir], check=True)
        assert "has no origin remote" in _setup.fetch_failure(fdir, "x")
        subprocess.run(["git", "-C", fdir, "remote", "add", "origin", "https://u:TOKEN@example.invalid/f.git"],
                       check=True)
        real_ls2 = _setup.ls_remote_head
        _setup.ls_remote_head = lambda url: (128, "", "fatal: repository '%s' not found\n" % url)
        try:
            msg = _setup.fetch_failure(fdir, "x")
        finally:
            _setup.ls_remote_head = real_ls2
        assert "example.invalid/f.git" in msg and "TOKEN" not in msg, msg
        _sh.rmtree(fdir)
        os.unlink(wbin)
        _up.record(context.Halo({}), "whisper.cpp", {"commit": ""})      # no record left for later checks
        # A stray file where the folder belongs: said so, not 'git cannot read'.
        stray = os.path.join(sb, "pincheck", "strayfile")
        open(stray, "w").write("x")
        assert _setup.is_clone(stray) is False
        try:
            _setup.clone_check(stray, _setup.BuildFailed)
            raise SystemExit("clone_check accepted a file")
        except _setup.BuildFailed as e:
            assert "is a file, not a folder" in str(e), e
        calls.clear()
        lkg = os.path.join(h.data_dir, "last-known-good.sha")
        open(lkg, "w").write("1111111\n")
        open(os.path.join(h.data_dir, "llama.cpp.installed"), "w").write(other + "\n")
        _setup.setup_llama_cpp(context.Halo({}), update=True)
        assert calls["previous"] == other and not calls.get("pin"), calls
        assert open(lkg).read() == "1111111\n", "update leaves the rollback target to the build"
    finally:
        _setup.git, _setup.checkout_pin, _setup.build_llama_cpp = saved
        open(srv, "w").write("#!/bin/sh\n")
        os.chmod(srv, 0o755)
    # A relative folder: git() pins an absolute --work-tree.
    calls = []
    real_run = _setup.run
    _setup.run = lambda argv, **kw: calls.append(argv) or 0
    try:
        _setup.git("-C", "rel/dir", "status")
    finally:
        _setup.run = real_run
    assert calls[0][3:5] == ["--work-tree", os.path.abspath("rel/dir")], calls
    # llama.cpp.installed counts without llama-server (rollback needs it);
    # halo's record does not.
    os.unlink(os.path.join(h.bin_dir, "llama-server"))
    installed(sha=other)
    assert _setup.llama_installed_sha(h) == other, "llama.cpp.installed without llama-server"
    installed(record=other)
    assert _setup.llama_installed_sha(h) == "", "the record alone, without llama-server"
    # Setup and the aux builds refuse a folder that is not a clone of its own.
    from halo.output import HaloExit
    _sh.rmtree(h.build_dir)
    os.makedirs(os.path.join(h.build_dir, ".git"))
    open(os.path.join(h.build_dir, "keep.txt"), "w").write("mine")
    try:
        _setup.setup_llama_cpp(context.Halo({}))
        raise SystemExit("setup used a folder that is not a clone")
    except HaloExit:
        pass
    aux = os.path.join(h.data_dir, "whisper.cpp")
    os.makedirs(os.path.join(aux, ".git"), exist_ok=True)
    try:
        _setup.build_aux(context.Halo({}), "whisper.cpp", "HALO_WHISPER_REPO", "https://example.org/w", "whisper-server",
                         [], False)
        raise SystemExit("an aux build used a folder that is not a clone")
    except _setup.BuildFailed:
        pass
    assert open(os.path.join(h.build_dir, "keep.txt")).read() == "mine", "nothing touched"
    # git that cannot answer (a folder owned by another user): unknown, and setup says why.
    gstub = os.path.join(sb, "pincheck", "gitstub")
    os.makedirs(gstub, exist_ok=True)
    # As git prints it: the reason first, a hint after.
    open(gstub + "/git", "w").write("#!/bin/sh\necho 'fatal: detected dubious ownership in repository' >&2\n"
                                    "echo 'To add an exception, call: git config --global --add safe.directory x' >&2\nexit 128\n")
    os.chmod(gstub + "/git", 0o755)
    old_path = os.environ["PATH"]
    os.environ["PATH"] = gstub + ":" + old_path
    try:
        assert _setup.is_clone(h.build_dir) is None and not _setup.not_a_clone(h.build_dir), "unknown, not foreign"
        try:
            _setup.clone_check(h.build_dir, _setup.BuildFailed)
            raise SystemExit("clone_check accepted an unreadable clone")
        except _setup.BuildFailed as e:
            assert "dubious ownership" in str(e), e
    finally:
        os.environ["PATH"] = old_path
finally:
    import shutil
    shutil.rmtree(sb + "/pincheck", ignore_errors=True)
PY
check "doctor's check names a key variable router.env lacks" python3 - "$repo" "$sb" <<'PY'
import os, sys
sys.path.insert(0, sys.argv[1] + "/src")
sb = sys.argv[2]
os.environ.update({"HOME": sb + "/home", "XDG_CONFIG_HOME": sb + "/cfg", "XDG_DATA_HOME": sb + "/data",
                   "PATH": sb + "/stubctl:" + os.environ["PATH"]})
from halo import context, upstream
h = context.Halo({})
unit = os.path.join(h.unit_dir, h.service)
os.makedirs(h.unit_dir, exist_ok=True)
open(unit, "w").write("[Service]\nEnvironmentFile=-%s\n" % h.router_env_file)
# systemd (the stub) reports halo's unit loading router.env.
os.environ["STUB_SHOW"] = "FragmentPath=%s\\nNeedDaemonReload=no\\nDropInPaths=\\nEnvironmentFiles=%s (ignore_errors=yes)\\n" % (unit, h.router_env_file)
missing = upstream.config_keys_missing(h)
os.unlink(unit)          # the sandbox has no unit for the steps after this
sys.exit(0 if missing and all(m.startswith("HALO_KEY_") for m in missing) else 1)
PY
mv "$sb/router.env.save" "$sb/cfg/halo/router.env"
check "server answers are checked" python3 - "$repo" "$sb" <<'PY'
import os, sys
sys.path.insert(0, sys.argv[1] + "/src")
from halo import context, gen
os.environ.update({"HOME": sys.argv[2] + "/home", "XDG_CONFIG_HOME": sys.argv[2] + "/cfg",
                   "XDG_DATA_HOME": sys.argv[2] + "/data"})
h = context.Halo({})
body = {"prompt": "p", "seed": 1, "width": 8, "height": 8, "output_format": "png"}
out = sys.argv[2] + "/home/genout/"
# Odd answers: a GenError, never a crash; a null elapsed time still saves.
for job in ({"result": "x"}, {"result": {"images": ["x"]}}, {"result": {"images": [{"b64_json": "!!"}]}}):
    try:
        gen.save(h, "paint", body, job, out)
        sys.exit("saved a bad answer: %r" % job)
    except gen.GenError:
        pass
files = gen.save(h, "paint", body, {"result": {"images": [{"b64_json": "UE5H"}]}, "progress": {"elapsed_ms": None}}, out)
if not files:
    sys.exit("nothing saved")
# One bad entry in a batch: nothing written, not half the batch.
import glob
before = len(glob.glob(out + "*"))
try:
    gen.save(h, "paint", body, {"result": {"images": [{"b64_json": "UE5H"}, {"b64_json": "!!"}]}}, out)
    sys.exit("saved half a batch")
except gen.GenError:
    pass
if len(glob.glob(out + "*")) != before:
    sys.exit("a bad batch left files behind")
# A write that fails partway removes what the save already wrote.
real_create, calls = gen._create, []
def flaky(path, data):
    calls.append(path)
    if len(calls) == 3:
        raise OSError(28, "No space left on device")
    return real_create(path, data)
gen._create = flaky
before = len(glob.glob(out + "*"))
try:
    gen.save(h, "paint", dict(body, seed=7), {"result": {"images": [{"b64_json": "UE5H"}, {"b64_json": "UE5H"}]}}, out)
    sys.exit("a failed write was not reported")
except OSError:
    pass
gen._create = real_create
if len(glob.glob(out + "*")) != before:
    sys.exit("a failed batch left files behind")
# Wrapped base64 (line breaks) is still the same image.
if not gen.save(h, "paint", body, {"result": {"images": [{"b64_json": "UE\n5H\n"}]}}, out):
    sys.exit("wrapped base64 refused")
# Odd progress and error shapes never crash.
for st in ({"progress": []}, {"progress": {"elapsed_ms": "12"}}, {"status": "failed", "error": "boom"}):
    gen.progress_text(st), gen.error_text(st)
ok = gen.valid_job_id("job_18c_00000001") and not gen.valid_job_id("x" * 129) \
    and not gen.valid_job_id("../x") and not gen.valid_job_id(None)
ok = ok and gen.media_ext({"output_format": "png/../../x"}) == "png" and gen.media_ext({}, "video") == "avi"
sys.exit(0 if ok else 1)
PY

echo "Paths with spaces"
sp="$sb/my data"
runsp() {
  env -i PATH="$PATH" HOME="$sb/home" XDG_CONFIG_HOME="$sb/cfg" XDG_DATA_HOME="$sp" \
      HALO_GTT_GIB=112 HALO_THREADS=16 HALO_PORT="${TEST_PORT:-18999}" ${HALO_TEST_ENV:-} \
      bash "$halo" "$@" 2>"$sb/stderr" </dev/null
}
stage "$SHARED"
mkdir -p "$sp/halo/models/coder" "$sp/halo/bin"
: >"$sp/halo/models/coder/q.gguf"
resolve qwen3.6-35b q.gguf
runsp _regen >/dev/null
check "the server binary is quoted" has "'$sp/halo/bin/llama-server'"
check "the model path is quoted" has "--model '$sp/halo/models/coder/q.gguf'"
check "no bare path is left to split" bash -c "! grep -E '^      $sb/my data' '$sb/cfg/halo/llama-swap.yaml'"

if [ -x "$SWAP_BIN" ]; then
  check "llama-swap accepts the config" env HALO_KEY_local="$(runsp apikey show local)" \
    "$SWAP_BIN" -validate --config "$sb/cfg/halo/llama-swap.yaml"
  # A fake llama-server that records its arguments and answers everything.
  cat >"$sp/halo/bin/llama-server" <<'PY'
#!/usr/bin/env python3
import http.server, json, os, sys
a = sys.argv[1:]
open(os.environ["FAKE_ARGS"], "w").write(json.dumps(a))
class H(http.server.BaseHTTPRequestHandler):
    def _ok(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n: self.rfile.read(n)
        b = b'{"choices":[{"message":{"content":"pong"}}],"data":[]}'
        self.send_response(200); self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
    do_GET = do_POST = _ok
    def log_message(self, *x): pass
http.server.HTTPServer((a[a.index("--host") + 1], int(a[a.index("--port") + 1])), H).serve_forever()
PY
  chmod +x "$sp/halo/bin/llama-server"
  port=$(free_port); upstream=$(free_port)
  HALO_TEST_ENV="HALO_UPSTREAM_PORT=$upstream" runsp _regen >/dev/null
  key=$(runsp apikey show local)
  env -i PATH="$PATH" HALO_KEY_local="$key" FAKE_ARGS="$sb/args.json" \
    "$SWAP_BIN" --config "$sb/cfg/halo/llama-swap.yaml" --listen "127.0.0.1:$port" >"$sb/swap.log" 2>&1 &
  swap_pid=$!
  for _ in $(seq 50); do curl -s -o /dev/null "http://127.0.0.1:$port/health" && break; sleep 0.1; done
  code() { curl -s -o /dev/null -w '%{http_code}' --max-time 30 "$@"; }
  expect "no key: refused" "$(code "http://127.0.0.1:$port/v1/models")" "401"
  expect "a web page without the key: refused" \
    "$(code -H 'Origin: https://evil.example' "http://127.0.0.1:$port/v1/models")" "401"
  expect "a web page cannot start a model" "$(code -H 'Origin: https://evil.example' -H 'Content-Type: application/json' \
    -d '{"model":"coder","messages":[{"role":"user","content":"hi"}]}' "http://127.0.0.1:$port/v1/chat/completions")" "401"
  expect "a wrong key: refused" "$(code -H 'Authorization: Bearer sk-wrong' "http://127.0.0.1:$port/v1/models")" "401"
  expect "the key: accepted" "$(code -H "Authorization: Bearer $key" "http://127.0.0.1:$port/v1/models")" "200"
  expect "a model starts from a path with a space" "$(code -H "Authorization: Bearer $key" -H 'Content-Type: application/json' \
    -d '{"model":"coder","messages":[{"role":"user","content":"hi"}]}' "http://127.0.0.1:$port/v1/chat/completions")" "200"
  check "  its model path arrived whole" jqe '.[index("--model") + 1] == $p' "$(cat "$sb/args.json" 2>/dev/null)" \
    --arg p "$sp/halo/models/coder/q.gguf"
  check "  and it listens on loopback, last" jqe '.[-4:-2] == ["--host","127.0.0.1"] and .[-2] == "--port"' \
    "$(cat "$sb/args.json" 2>/dev/null)"
  kill -INT "$swap_pid" 2>/dev/null; wait "$swap_pid" 2>/dev/null; swap_pid=""
  pkill -f "$sp/halo/bin/llama-server" 2>/dev/null
else
  echo "  SKIP  llama-swap is not installed ($SWAP_BIN)"
fi

echo "GUI single instance"
if /usr/bin/python3 -c 'import PyQt6.QtNetwork' 2>/dev/null; then
  mkdir -p "$sb/run" "$sb/shared"; chmod 700 "$sb/run"; chmod 777 "$sb/shared"
  gui() {
    env -i PATH="$PATH" HOME="$sb/home" XDG_CONFIG_HOME="$sb/cfg" QT_QPA_PLATFORM=offscreen "$@" \
      /usr/bin/python3 - "$repo/gui" <<'PY'
import os, stat, sys
sys.path.insert(0, sys.argv[1])
from PyQt6.QtWidgets import QApplication
app = QApplication([])
from halo_gui import app as A
name = A.instance_name()
srv = A.single_instance(None)
st = os.stat(name) if srv else None
d = os.stat(os.path.dirname(name))
print(name)
print("abs" if os.path.isabs(name) else "rel")
print("dir-private" if d.st_uid == os.getuid() and not d.st_mode & 0o077 else "dir-open")
print("sock-private" if st and not st.st_mode & 0o077 else "sock-open")
print("found" if A.send_to_running("quit") else "missing")
lock = A.instance_lock()
print("lock-here" if os.path.dirname(lock.fileName()) == os.path.dirname(name) else "lock-elsewhere")
srv.close()
PY
  }
  out=$(gui XDG_RUNTIME_DIR="$sb/run")
  expect "the socket is in a private XDG_RUNTIME_DIR" "$(sed -n 1p <<<"$out" | xargs dirname)" "$sb/run"
  check "  by absolute path" grep -qx abs <<<"$out"
  check "  only you can use it" grep -qx sock-private <<<"$out"
  check "  a second launch finds it" grep -qx found <<<"$out"
  check "  the lock sits beside it" grep -qx lock-here <<<"$out"
  out=$(gui XDG_RUNTIME_DIR="$sb/shared")
  expect "a shared XDG_RUNTIME_DIR is not used" "$(sed -n 1p <<<"$out" | xargs dirname)" "$sb/cfg/halo/.gui-run"
  check "  the fallback folder is private" grep -qx dir-private <<<"$out"
  out=$(gui)
  expect "no XDG_RUNTIME_DIR: the private fallback, never /tmp" "$(sed -n 1p <<<"$out" | xargs dirname)" "$sb/cfg/halo/.gui-run"
  check "  and it still works" grep -qx found <<<"$out"
else
  echo "  SKIP  no PyQt6"
fi

finish
