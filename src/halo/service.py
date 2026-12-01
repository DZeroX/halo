"""The router service: its systemd user unit, start/stop/restart,
enable/disable, status, logs, and loading or unloading a slot's model."""

from __future__ import annotations

import os
import re
import subprocess
import sys

from . import jsonfmt, router
from . import slots as S
from .context import Halo
from .output import HaloExit
from .swapconfig import write_swap_config


def systemctl(*args: str, quiet: bool = True) -> int:
    try:
        return subprocess.run(["systemctl", "--user", *args], stdin=subprocess.DEVNULL,
                              stdout=subprocess.DEVNULL if quiet else None,
                              stderr=subprocess.DEVNULL if quiet else None).returncode
    except OSError:
        return 127


def clear_start_limit(h: Halo) -> None:
    """Forget earlier starts before one you asked for. The unit's start limit
    (3 in 300 s) is there to stop a crash loop under Restart=on-failure, but
    systemd counts deliberate restarts too, so a few 'halo restart's while
    changing settings left the service failed with start-limit-hit."""
    systemctl("reset-failed", h.service)


def is_active(h: Halo) -> bool:
    return systemctl("is-active", "--quiet", h.service) == 0


def router_unit(h: Halo) -> str:
    listen = h.var("HALO_LISTEN", "127.0.0.1")
    return f"""[Unit]
Description=halo - llama-swap router for local LLMs
StartLimitIntervalSec=300
StartLimitBurst=3

[Service]
Type=simple
Environment=AMD_VULKAN_ICD=RADV
# API keys (halo apikey) for the ${{env.HALO_KEY_*}} macros in the router config,
# as halo read them from apikeys.env (router.env is written with the config).
EnvironmentFile=-{h.router_env_file}
ExecStart="{h.bin_dir}/llama-swap" --config "{h.swap_config}" --listen {listen}:{h.var("HALO_PORT")}
Restart=on-failure
RestartSec=5
# llama-server has historically ignored SIGTERM; SIGINT shuts it down cleanly.
KillSignal=SIGINT
TimeoutStopSec=30
# MemoryHigh throttles under pressure; MemoryMax would hard-kill mid-load.
# GPU allocations through GTT are not reliably charged to this cgroup anyway,
# so treat it as a brake, not a guarantee.
MemoryHigh={h.var("HALO_MEMORY_MAX")}

[Install]
WantedBy=default.target
"""


def setup_service(h: Halo, quiet: bool = False) -> None:
    o = h.out
    listen = h.var("HALO_LISTEN", "127.0.0.1")
    if not router.is_loopback(listen) and not S.apikey_names(h):
        raise o.die("HALO_LISTEN=%s needs an API key first: halo apikey new" % h.var("HALO_LISTEN"))
    if not quiet:
        o.say("Installing the systemd user service")
    os.makedirs(h.unit_dir, exist_ok=True)
    with open(os.path.join(h.unit_dir, h.service), "w") as fh:
        fh.write(router_unit(h))
    if systemctl("daemon-reload") != 0:
        # Always said: the unit just written does not apply until it is reloaded.
        o.warn("could not reload systemd user units; run: systemctl --user daemon-reload")
    if not quiet:
        o.ok("installed %s" % h.service)


def port_in_use(port: str) -> bool:
    try:
        r = subprocess.run(["ss", "-tlnH"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                           stderr=subprocess.DEVNULL, text=True)
    except OSError:
        return False
    for line in r.stdout.splitlines():
        cols = line.split()
        if len(cols) > 3 and re.search(r":%s$" % re.escape(port), cols[3]):
            return True
    return False


def warn_unknown_flags(h: Halo) -> None:
    """Say when the installed llama-server lacks a flag the config just
    written uses (an older build): a model using it would not load."""
    from . import upstream
    server = os.path.join(h.bin_dir, "llama-server")
    if os.access(server, os.X_OK):
        missing = upstream.missing_server_flags(h, server)
        if missing:
            h.out.warn("llama-server does not accept: %s. Update it: halo update" % " ".join(missing))


def cmd_start(h: Halo, args: list[str]) -> None:
    o = h.out
    if not os.path.isfile(h.swap_config):
        raise o.die("no config. Run: halo setup")
    if is_active(h):
        o.ok("already running on %s/v1" % router.endpoint_url(h))
        return
    import shutil
    if shutil.which("ss") and port_in_use(h.var("HALO_PORT")):
        raise o.die("port %s is already in use. Stop the other process or change HALO_PORT." % h.var("HALO_PORT"))
    # Like restart: the config, the key files (router.env, upstream.keys)
    # and the unit, written from the settings and apikeys.env as they are
    # now, so they always fit each other whatever wrote them before.
    write_swap_config(h)
    setup_service(h, quiet=True)
    warn_unknown_flags(h)
    with open(h.swap_config) as fh:
        if not any(line.startswith('  "') for line in fh):
            raise o.die("no models downloaded. Run: halo models pull all")
    clear_start_limit(h)
    if systemctl("start", h.service, quiet=False) != 0:
        raise o.die("failed to start. Check: halo logs")
    o.ok("started on %s/v1" % router.endpoint_url(h))


def cmd_stop(h: Halo, args: list[str]) -> None:
    o = h.out
    if is_active(h):
        rc = systemctl("stop", h.service, quiet=False)
        if rc != 0:
            raise HaloExit(rc)  # systemctl said why
        o.ok("stopped")
    else:
        o.note("not running")


def cmd_restart(h: Halo, args: list[str]) -> None:
    """Regenerates the unit too: GTT changes after system tuning, and the
    memory ceiling derived from it would otherwise throttle every load."""
    o = h.out
    write_swap_config(h)
    setup_service(h, quiet=True)
    warn_unknown_flags(h)
    clear_start_limit(h)
    if systemctl("restart", h.service, quiet=False) != 0:
        raise o.die("failed to restart. Check: halo logs")
    o.ok("restarted")


def cmd_enable(h: Halo, args: list[str]) -> None:
    o = h.out
    if not os.path.isfile(os.path.join(h.unit_dir, h.service)):
        raise o.die("service not installed. Run: halo setup")
    if systemctl("is-enabled", "--quiet", h.service) == 0:
        o.ok("already enabled (starts at login)")
    else:
        rc = systemctl("enable", h.service, quiet=False)
        if rc != 0:
            raise HaloExit(rc)
        o.ok("will start at login")
    me = h.environ.get("USER") or _whoami()
    try:
        r = subprocess.run(["loginctl", "show-user", me, "-p", "Linger", "--value"], stdin=subprocess.DEVNULL,
                           stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        linger = "yes" in r.stdout
    except OSError:
        linger = False
    if not linger:
        o.note("To keep it running after logout, you can run this yourself:")
        o.note("  sudo loginctl enable-linger %s" % me)


def _whoami() -> str:
    import pwd
    try:
        return pwd.getpwuid(os.getuid()).pw_name
    except KeyError:
        return str(os.getuid())


def cmd_disable(h: Halo, args: list[str]) -> None:
    o = h.out
    if not os.path.isfile(os.path.join(h.unit_dir, h.service)):
        raise o.die("service not installed. Run: halo setup")
    if systemctl("is-enabled", "--quiet", h.service) == 0:
        rc = systemctl("disable", h.service, quiet=False)
        if rc != 0:
            raise HaloExit(rc)
        o.ok("will not start at login")
    else:
        o.note("already disabled")


def cmd_logs(h: Halo, args: list[str]) -> int | None:
    o = h.out
    n, follow, since = "50", True, ""
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--no-follow":
            follow = False
        elif a == "--since":
            if i + 1 >= len(args):
                raise o.usage("--since needs a value")
            i += 1
            since = args[i]
        elif a.startswith("--since="):
            since = a[len("--since="):]
        elif a == "-n":
            if i + 1 >= len(args):
                raise o.usage("-n needs a value")
            i += 1
            n = args[i]
        else:
            n = a
        i += 1
    if not re.fullmatch(r"[0-9]+", n):
        raise o.usage("usage: halo logs [n] [--no-follow] [--since TIME]")
    argv = ["journalctl", "--user", "-u", h.service, "-n", n, "--no-pager"]
    if follow:
        argv.append("-f")
    if since:
        argv += ["--since", since]
    sys.stdout.flush()
    if not h.json:
        try:
            return subprocess.run(argv).returncode
        except OSError:
            return 127
    try:
        p = subprocess.Popen(argv + ["-o", "json"], stdout=subprocess.PIPE, stdin=subprocess.DEVNULL)
    except OSError:
        return
    assert p.stdout is not None
    for raw in p.stdout:
        try:
            rec = jsonfmt.loads(raw.decode("utf-8", "replace"))
        except ValueError:
            continue
        msg = rec.get("MESSAGE")
        if isinstance(msg, list):  # jq's implode: code points
            msg = "".join(chr(c) for c in msg if isinstance(c, int) and 0 <= c < 0x110000)
        elif msg is None:
            msg = ""
        ts = jsonfmt.num(int(rec.get("__REALTIME_TIMESTAMP") or "0") / 1000000)
        sys.stdout.write(jsonfmt.compact({"ts": ts, "prio": int(rec.get("PRIORITY") or "6"), "msg": msg}) + "\n")
        sys.stdout.flush()
    return p.wait()


def cmd_status(h: Halo, args: list[str]) -> None:
    from . import views
    o = h.out
    h.require_catalog()
    if h.json:
        o.line(jsonfmt.pretty(views.status_json(h)))
        return
    o.say("Service")
    if is_active(h):
        o.ok("running on %s/v1" % router.endpoint_url(h))
    else:
        o.warn("not running")
    o.say("Slots")
    views.models_list(h)
    o.say("Loaded right now")
    body = router.get(h, "/running", 3)
    try:
        doc = jsonfmt.loads(body) if body else None
    except ValueError:
        doc = None
    if doc is not None and doc is not False:
        active = S.active_slots(h)
        running = doc.get("running") if isinstance(doc, dict) else None
        for r in running if isinstance(running, list) else []:
            model = jsonfmt.text(r.get("model"))
            state = jsonfmt.text(r.get("state"))
            if not model:
                continue
            served = [sl for sl in active if S.swap_key(h, sl) == model]
            if served and served != [model]:
                o.line("  %s  [%s]  serving: %s" % (model, state, " ".join(served)))
            else:
                o.line("  %s  [%s]" % (model, state))
    else:
        o.note("(endpoint not responding)")
    o.say("Memory")
    sys.stdout.flush()
    try:
        r = subprocess.run(["free", "-h"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, text=True)
        for line in r.stdout.splitlines()[:2]:
            o.line("  " + line)
    except OSError:
        pass


def cmd_load(h: Halo, args: list[str]) -> None:
    o = h.out
    h.require_catalog()
    slot = args[0] if args else ""
    if not slot:
        raise o.usage("usage: halo load <slot>")
    S.require_slot(h, slot)
    if S.slot_model_path(h, slot) is None:
        raise o.die("nothing downloaded for slot '%s'" % slot)
    if not router.get(h, "/running"):
        raise o.die("the router is not running. Start it with: halo start")
    key = S.swap_key(h, slot)
    o.say("Loading %s (%s)" % (slot, key))
    o.note("A cold start can take a minute for large models.")
    probe = {"stt": "", "image": "v1/models", "video": "v1/models"}.get(S.slot_kind(h, slot), "health")
    try:
        status, _ = router.request(router.router_host(h), int(h.var("HALO_PORT")), "GET",
                                   "/upstream/%s/%s" % (key, probe), router.auth_headers(h), timeout=900)
    except (OSError, ValueError):
        status = 0
    if not 200 <= status < 400:
        raise o.die("%s did not become ready. Check: halo logs" % key)
    o.ok("%s is loaded" % slot)


def cmd_unload(h: Halo, args: list[str]) -> None:
    o = h.out
    h.require_catalog()
    target = args[0] if args else "all"
    if not router.get(h, "/running"):
        o.note("the router is not running; nothing is loaded")
        return
    port = int(h.var("HALO_PORT"))
    host = router.router_host(h)
    if target == "all":
        try:
            status, _ = router.request(host, port, "GET", "/unload", router.auth_headers(h), timeout=30)
        except OSError:
            status = 0
        if not 200 <= status < 400:
            raise o.die("unload failed")
        o.ok("unloaded every model")
        return
    S.require_slot(h, target)
    key = S.swap_key(h, target)
    try:
        status, _ = router.request(host, port, "POST", "/api/models/unload/%s" % key, router.auth_headers(h), timeout=30)
    except OSError:
        status = 0
    if not 200 <= status < 400:
        raise o.die("could not unload %s" % key)
    o.ok("unloaded %s" % key)
    others = [s for s in S.active_slots(h) if s != target and S.swap_key(h, s) == key]
    if others:
        o.note("the same process also served: %s" % " ".join(others))
