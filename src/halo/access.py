"""Who may use the router, and asking it something: halo apikey, expose,
and ask."""

from __future__ import annotations

import base64
import os
import re
import subprocess
import sys

from . import files, jsonfmt, router
from . import slots as S
from .context import Halo
from .modelcmds import confirm
from .swapconfig import write_swap_config


def apply_access_change(h: Halo) -> None:
    from .service import is_active, setup_service, systemctl
    o = h.out
    write_swap_config(h)
    setup_service(h, quiet=True)
    if is_active(h):
        if systemctl("restart", h.service, quiet=False) != 0:
            raise o.die("failed to restart. Check: halo logs")
        o.ok("router restarted with the new settings")
    else:
        o.note("Takes effect when the router starts.")


def new_key() -> str:
    return "sk-" + base64.b64encode(os.urandom(36)).decode().translate(str.maketrans("", "", "/+=\n"))


def read_key(h: Halo, name: str) -> str:
    try:
        with open(h.apikeys_file) as fh:
            for line in fh.read().splitlines():
                if line.startswith("HALO_KEY_%s=" % name):
                    return line[len("HALO_KEY_%s=" % name):]
    except OSError:
        pass
    return ""


def cmd_apikey(h: Halo, args: list[str]) -> None:
    from .lock import with_lock
    o = h.out
    action = args[0] if args else "list"
    name = args[1] if len(args) > 1 else ""
    if action == "list":
        names = S.apikey_names(h)
        if h.json:
            o.line(jsonfmt.pretty({"file": h.apikeys_file, "keys": names, "required": bool(names)}))
            return
        if not names:
            o.note("no API keys: the router accepts any request from this machine")
        else:
            for n in names:
                o.line("  %s" % n)
            o.note("Every request must send one: Authorization: Bearer <key>")
        return
    if action == "show":
        if not name:
            raise o.usage("usage: halo apikey show <name>")
        if not re.fullmatch(r"[A-Za-z0-9_]{1,32}", name):
            raise o.usage("key names are letters, digits and _")
        key = read_key(h, name)
        if not key:
            raise o.die("no key named '%s'" % name)
        o.line(jsonfmt.pretty({"name": name, "key": key}) if h.json else key)
        return
    if action in ("new", "revoke"):
        # The lock first, as before: a refused lock is not an event stream.
        with_lock(h, apikey_new if action == "new" else apikey_revoke, h, name)
        return
    raise o.usage("usage: halo apikey [list|new [name]|show <name>|revoke <name>]")


def apikey_new(h: Halo, name: str) -> None:
    o = h.out
    o.stream = True
    names = S.apikey_names(h)
    if not name:
        n = len(names) + 1
        while "key%d" % n in names:
            n += 1
        name = "key%d" % n
    if not re.fullmatch(r"[A-Za-z0-9_]{1,32}", name):
        raise o.usage("key names are letters, digits and _ (up to 32)")
    if name in names:
        raise o.usage("a key named '%s' already exists" % name)
    key = new_key()
    os.makedirs(h.config_dir, exist_ok=True)
    fd = os.open(h.apikeys_file, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    os.chmod(h.apikeys_file, 0o600)
    with os.fdopen(fd, "a") as fh:
        fh.write("HALO_KEY_%s=%s\n" % (name, key))
    o.ok("created key '%s'" % name)
    if h.json:
        o.event("key", {"name": name, "key": key})
    else:
        o.write("\n    %s\n\n" % key)
        o.note("Shown once here; 'halo apikey show %s' prints it again." % name)
    apply_access_change(h)


def apikey_revoke(h: Halo, name: str) -> None:
    o = h.out
    o.stream = True
    if not name or not re.fullmatch(r"[A-Za-z0-9_]+", name):
        raise o.usage("usage: halo apikey revoke <name>")
    names = S.apikey_names(h)
    if name not in names:
        raise o.die("no key named '%s'" % name)
    listen = h.var("HALO_LISTEN", "127.0.0.1")
    if len(names) == 1 and not router.is_loopback(listen):
        raise o.die("that is the last key while the router serves %s; run 'halo expose local' first" % h.var("HALO_LISTEN"))
    if not confirm(h, "Revoke key '%s'? Clients using it stop working." % name):
        o.note("kept")
        return
    with open(h.apikeys_file) as fh:
        kept = [ln for ln in fh.read().splitlines(keepends=True) if not ln.startswith("HALO_KEY_%s=" % name)]
    if kept and not kept[-1].endswith("\n"):
        kept[-1] += "\n"
    files.atomic_write(h.apikeys_file, "".join(kept), prefix=".apikeys.", mode=0o600)
    o.ok("revoked '%s'" % name)
    apply_access_change(h)


def tailscale_addr() -> str:
    try:
        r = subprocess.run(["ip", "-4", "-o", "addr", "show", "dev", "tailscale0"], stdin=subprocess.DEVNULL,
                           stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    except OSError:
        return ""
    for line in r.stdout.splitlines():
        cols = line.split()
        if len(cols) > 3:
            return re.sub(r"/.*", "", cols[3])
    return ""


def cmd_expose(h: Halo, args: list[str]) -> None:
    from .lock import with_lock
    o = h.out
    mode = args[0] if args else ""
    if not mode:
        listen = h.var("HALO_LISTEN", "127.0.0.1")
        names = S.apikey_names(h)
        if h.json:
            try:
                port = int(h.var("HALO_PORT"))
            except ValueError:
                port = h.var("HALO_PORT")
            o.line(jsonfmt.pretty({"listen": listen, "port": port, "local_only": listen.startswith("127."),
                                   "keys": len(names)}))
        elif router.is_loopback(listen):
            o.ok("this machine only (%s:%s)" % (listen, h.var("HALO_PORT")))
        else:
            o.ok("serving on %s:%s; %d API key(s) required" % (listen, h.var("HALO_PORT"), len(names)))
        return
    with_lock(h, expose_set, h, mode)


def expose_set(h: Halo, mode: str) -> None:
    o = h.out
    o.stream = True
    if mode == "local":
        addr = "127.0.0.1"
    elif mode == "lan":
        addr = "0.0.0.0"
    elif mode == "tailscale":
        addr = tailscale_addr()
        if not addr:
            raise o.die("no tailscale0 address. Is Tailscale installed and up? (sudo pacman -S tailscale; sudo tailscale up)")
    else:
        raise o.usage("usage: halo expose [local|lan|tailscale]")
    if not router.is_loopback(addr) and not S.apikey_names(h):
        raise o.die("create an API key first (halo apikey new), so nobody else can start models on this machine")
    files.set_config_var(h, "HALO_LISTEN", addr)
    o.ok("router will listen on %s:%s" % (addr, h.var("HALO_PORT")))
    apply_access_change(h)
    port = h.var("HALO_PORT")
    if mode == "lan":
        o.note("If a firewall is active, you may need to open the port yourself, e.g.:")
        o.note("  sudo ufw allow %s/tcp      or      sudo firewall-cmd --add-port=%s/tcp" % (port, port))
    if not router.is_loopback(addr):
        o.note("Clients use http://<this machine>:%s/v1 with: Authorization: Bearer <key> (halo apikey show <name>)" % port)


def cmd_ask(h: Halo, args: list[str]) -> None:
    from .hubcmds import jq_round
    o = h.out
    h.require_catalog()
    slot, system, mx = "", "", "2048"
    images: list[str] = []
    words: list[str] = []
    i = 0
    while i < len(args):
        a = args[i]
        if a in ("--system", "--max-tokens", "--image"):
            if i + 1 >= len(args):
                raise o.usage("%s needs a value" % a)
            i += 1
            if a == "--system":
                system = args[i]
            elif a == "--image":
                images.append(args[i])
            else:
                mx = args[i]
        elif not slot:
            slot = a
        else:
            words.append(a)
        i += 1
    if not slot:
        raise o.usage("usage: halo ask <slot> [prompt] [--system TEXT] [--max-tokens N] [--image FILE]")
    S.require_slot(h, slot)
    if not re.fullmatch(r"[1-9][0-9]*", mx):
        raise o.usage("--max-tokens takes a number")
    prompt = " ".join(words)
    if not prompt:
        prompt = sys.stdin.read().rstrip("\n")
    if not prompt:
        raise o.usage("no prompt given")
    if not router.get(h, "/running"):
        raise o.die("the router is not running. Start it with: halo start")
    user: object = prompt
    if images:
        # Needs a model with its vision projector loaded (HALO_VISION=1).
        import mimetypes
        parts: list[dict] = [{"type": "text", "text": prompt}]
        for img in images:
            try:
                with open(img, "rb") as fh:
                    data = base64.b64encode(fh.read()).decode()
            except OSError as e:
                raise o.die("cannot read %s: %s" % (img, e.strerror)) from None
            mime = mimetypes.guess_type(img)[0] or "image/png"
            parts.append({"type": "image_url", "image_url": {"url": "data:%s;base64,%s" % (mime, data)}})
        user = parts
    messages = ([{"role": "system", "content": system}] if system else []) + [{"role": "user", "content": user}]
    body = jsonfmt.pretty({"model": slot, "max_tokens": int(mx), "stream": False, "messages": messages}).encode()
    host, port = router.router_host(h), int(h.var("HALO_PORT"))
    headers = dict(router.auth_headers(h))
    headers["Content-Type"] = "application/json"
    try:
        status, raw = router.request(host, port, "POST", "/v1/chat/completions", headers, body, timeout=1800)
    except OSError as e:
        raise o.die("request failed: curl: (7) Failed to connect to %s port %d: %s" % (host, port, e)) from None
    if status >= 400:
        raise o.die("request failed: curl: (22) The requested URL returned error: %d" % status)
    try:
        reply = jsonfmt.loads(raw.decode("utf-8", "replace"))
    except ValueError:
        raise o.die("request failed: the router did not answer with JSON") from None
    choice = ((reply.get("choices") or [{}])[0] or {}) if isinstance(reply, dict) else {}
    message = choice.get("message") or {}
    if h.json:
        r = message.get("reasoning_content")
        o.line(jsonfmt.pretty({"slot": reply.get("model"), "content": message.get("content"),
                               "reasoning": r if r not in (None, False) else None,
                               "finish": choice.get("finish_reason"), "usage": reply.get("usage"),
                               "timings": reply.get("timings") if reply.get("timings") not in (None, False) else None}))
        return
    content = message.get("content")
    o.line(jsonfmt.text(content) if content not in (None, False) else "")
    if sys.stderr.isatty():
        usage = reply.get("usage") or {}
        pt = usage.get("prompt_tokens")
        ct = usage.get("completion_tokens")
        line = "%s in, %s out" % (jsonfmt.text(pt) if pt not in (None, False) else "?",
                                  jsonfmt.text(ct) if ct not in (None, False) else "?")
        t = (reply.get("timings") or {}).get("predicted_per_second")
        if t not in (None, False):
            line += ", %s t/s" % jsonfmt.text(jsonfmt.num(jq_round(t * 10) / 10))
        sys.stdout.flush()
        sys.stderr.write("%s%s%s\n" % (o.DIM, line, o.RESET))
