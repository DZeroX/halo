"""The halo command line: global flags, dispatch, and the hand-over to the
legacy bash implementation for commands not yet ported.

Global flags are accepted anywhere: --json (machine-readable output), --yes
(confirmations), --quiet (no notes); "--" ends them. Exit codes: 0 ok,
1 error, 2 usage, 3 needs --yes, 75 another halo command holds the lock.
"""

from __future__ import annotations

import os
import shutil
import signal
import sys
from collections.abc import Callable

from .output import HaloExit

GLOBAL_FLAGS = {"--json": "json", "--yes": "yes", "--quiet": "quiet"}


def split_globals(argv: list[str]) -> tuple[dict[str, bool], list[str]]:
    flags = {"json": False, "yes": False, "quiet": False}
    args: list[str] = []
    end = False
    for a in argv:
        if end:
            args.append(a)
        elif a in GLOBAL_FLAGS:
            flags[GLOBAL_FLAGS[a]] = True
        elif a == "--":
            end = True
        else:
            args.append(a)
    return flags, args


def home() -> str:
    """The directory holding the launcher, the helpers and the shipped catalog."""
    self = os.environ.get("HALO_SELF") or os.path.realpath(os.path.join(os.path.dirname(__file__), "..", "..", "halo"))
    return os.path.dirname(self)


def run_legacy(argv: list[str]) -> int:
    """Replace this process with the bash implementation, same arguments."""
    legacy = os.path.join(home(), "libexec", "halo-legacy")
    bash = shutil.which("bash") or "/bin/bash"
    sys.stdout.flush()
    sys.stderr.flush()
    os.execv(bash, [bash, legacy, *argv])
    return 127  # not reached


# -- ported commands ----------------------------------------------------------------
# Each handler takes (halo, args) and returns an exit code or None. A command
# is routed here only when `route` accepts its arguments; anything else (and
# every command not listed) still runs in bash.

def _regen(h, args):
    from .swapconfig import write_swap_config
    write_swap_config(h)


def _version(h, args):
    from .views import cmd_version
    cmd_version(h, args)


def _state(h, args):
    from .views import cmd_state
    cmd_state(h, args)


def _models_route(a: list[str]) -> bool:
    sub = a[0] if a else "list"
    if sub in ("list", "options", "spec", "flags", "forget", "info", "readme", "quants", "discover", "search",
               "upgrades", "add", "refresh"):
        return True
    return sub in ("select", "pull", "rm", "disk", "clean")


def _models(h, args):
    from . import views
    h.require_catalog()
    sub = args[0] if args else "list"
    if sub == "list":
        views.models_list(h)
    elif sub == "options":
        views.models_options(h)
    elif sub == "spec" and len(args) - 1 >= 2:
        from .modelcmds import locked, models_spec_set
        locked(h, models_spec_set, args[1], args[2])
    elif sub == "spec":
        views.models_spec_list(h, args[1] if len(args) > 1 else "")
    elif sub == "flags" and len(args) - 1 >= 2:
        from .lock import with_lock
        from .modelcmds import models_flags_set
        if any(x in ("--set", "--unset") or "=" in x for x in args[2:]):
            h.out.stream = True
        with_lock(h, models_flags_set, h, args[1:])
    elif sub == "select":
        from .modelcmds import locked, models_select, select_pairs
        pairs, only = select_pairs(args[1:], h)
        if pairs:
            locked(h, models_select, args[1:])
        else:
            from .diskcmds import models_select_menu
            locked(h, models_select_menu, only)
    elif sub in ("pull", "rm", "disk", "clean"):
        from . import diskcmds
        from .lock import with_lock
        fn = getattr(diskcmds, "models_" + sub)
        dry = "--dry-run" in args[1:]
        if sub in ("pull", "rm") or (sub == "clean" and not dry):
            h.out.stream = True
        if sub == "pull" or (sub in ("rm", "clean") and not dry):
            with_lock(h, fn, h, args[1:])
        else:
            fn(h, args[1:])
    elif sub == "forget":
        from .modelcmds import locked, models_forget
        locked(h, models_forget, args[1:])
    elif sub in ("info", "readme", "quants", "discover", "search", "upgrades"):
        from . import hubcmds
        getattr(hubcmds, "models_" + sub)(h, args[1:])
    elif sub in ("add", "refresh"):
        from . import hubcmds
        from .modelcmds import locked
        locked(h, getattr(hubcmds, "models_" + sub), args[1:])
    elif sub == "flags":
        from . import slots as S
        mid = args[1] if len(args) > 1 else ""
        if not mid:
            raise h.out.usage("usage: halo models flags <model-id> [--set key=value ...] [--unset key ...]")
        if not S.model_exists(h, mid):
            raise h.out.usage("no model '%s' in the catalog" % mid)
        for x in args[2:]:
            if x != "--show":
                raise h.out.usage("expected --set key=value or --unset key, got '%s'" % x)
        views.models_flags_show(h, mid)


def _slots(h, args):
    from . import modelcmds as M
    h.require_catalog()
    sub = args[0] if args else "list"
    if sub == "list":
        M.slots_list(h)
    elif sub == "add":
        M.locked(h, M.slots_add, args[1:])
    elif sub == "rm":
        M.locked(h, M.slots_rm, args[1:])
    else:
        raise h.out.usage("usage: halo slots [list|add <name> [--kind K] [--group G] [--purpose TEXT]|rm <name>]")


def _service(name, lock=False, stream=False):
    def run(h, args):
        from . import service
        from .lock import with_lock
        fn = getattr(service, "cmd_" + name)
        if stream:
            h.out.stream = True
        if lock:
            with_lock(h, fn, h, args)
        else:
            fn(h, args)
    return run


def _setup_cmd(name, lock=False, stream=False):
    def run(h, args):
        from . import setup
        from .lock import with_lock
        fn = getattr(setup, "cmd_" + name)
        if stream:
            h.out.stream = True
        if lock:
            with_lock(h, fn, h, args)
        else:
            fn(h, args)
    return run


def _module_cmd(module, name):
    def run(h, args):
        import importlib
        return getattr(importlib.import_module("halo." + module), "cmd_" + name)(h, args)
    return run


def _bench_ctx(h, args):
    from .bench import cmd_bench_ctx
    h.out.stream = True
    cmd_bench_ctx(h, args)


def _plan(h, args):
    from .plan import cmd_plan
    cmd_plan(h, args)


def _config(h, args):
    from . import jsonfmt, settings
    from .lock import with_lock
    a = args[0] if args else ""
    if a == "--edit":
        return settings.config_edit(h)
    if a == "--show":
        settings.config_show(h)
    elif a == "--schema":
        h.out.line(jsonfmt.pretty(settings.config_json(h, True)))
    elif a in ("--set", "--unset"):
        h.out.stream = True
        with_lock(h, settings.config_set, h, args)
    elif a == "":
        h.out.stream = True
        with_lock(h, settings.config_interactive, h)
    else:
        raise h.out.usage("unknown option: %s  (try: halo help config)" % a)
    return None


Handler = Callable[..., "int | None"]
PORTED: dict[str, tuple[Callable[[list[str]], bool], Handler]] = {
    "_regen": (lambda a: True, _regen),
    "version": (lambda a: True, _version),
    "--version": (lambda a: True, _version),
    "state": (lambda a: True, _state),
    "models": (_models_route, _models),
    "plan": (lambda a: True, _plan),
    "slots": (lambda a: True, _slots),
    "start": (lambda a: True, _service("start", lock=True, stream=True)),
    "stop": (lambda a: True, _service("stop", lock=True, stream=True)),
    "restart": (lambda a: True, _service("restart", lock=True, stream=True)),
    "enable": (lambda a: True, _service("enable", stream=True)),
    "disable": (lambda a: True, _service("disable", stream=True)),
    "status": (lambda a: True, _service("status")),
    "logs": (lambda a: True, _service("logs")),
    "load": (lambda a: True, _service("load", stream=True)),
    "unload": (lambda a: True, _service("unload", stream=True)),
    "setup": (lambda a: True, _setup_cmd("setup", lock=True, stream=True)),
    "update": (lambda a: True, _setup_cmd("update", stream=True)),
    "doctor": (lambda a: True, _setup_cmd("doctor", stream=True)),
    "tune": (lambda a: True, _setup_cmd("tune")),
    "apikey": (lambda a: True, _module_cmd("access", "apikey")),
    "expose": (lambda a: True, _module_cmd("access", "expose")),
    "ask": (lambda a: True, _module_cmd("access", "ask")),
    "export": (lambda a: True, _module_cmd("clients", "export")),
    "crush-config": (lambda a: True, _module_cmd("clients", "crush_config")),
    "mcp": (lambda a: True, _module_cmd("clients", "mcp")),
    "bench": (lambda a: True, _module_cmd("bench", "bench")),
    "bench-ctx": (lambda a: True, _bench_ctx),
    "profile": (lambda a: True, _module_cmd("profiles", "profile")),
    "telemetry": (lambda a: True, _module_cmd("telemetry", "telemetry")),
    "top": (lambda a: True, _module_cmd("telemetry", "top")),
    "monitor": (lambda a: True, _module_cmd("telemetry", "monitor")),
    "history": (lambda a: True, _module_cmd("telemetry", "history")),
    "guard": (lambda a: True, _module_cmd("telemetry", "guard")),
    "gui": (lambda a: True, _module_cmd("telemetry", "gui")),
    "config": (lambda a: True, _config),
}


def main(argv: list[str]) -> int:
    flags, args = split_globals(argv)
    cmd = args[0] if args else ""
    entry = PORTED.get(cmd)
    # `halo <command> --help` and `halo models <sub> --help`, exactly where
    # they have always been recognised.
    wants_help = (len(args) >= 2 and args[1] in ("--help", "-h")) or \
        (cmd == "models" and len(args) >= 3 and args[2] in ("--help", "-h"))
    if entry is None or wants_help or not entry[0](args[1:]):
        return run_legacy(argv)
    signal.signal(signal.SIGPIPE, signal.SIG_DFL)
    from . import VERSION
    os.environ["HALO_VERSION"] = VERSION  # halo-resolve's User-Agent
    from .context import Halo
    h = Halo(flags)
    h.argv_text = " ".join(args)
    rc = 0
    try:
        r = entry[1](h, args[1:])
        rc = r or 0
    except HaloExit as e:
        rc = e.code
    except KeyboardInterrupt:
        rc = 130
    finally:
        sys.stdout.flush()
        from .lock import LOCK
        LOCK.release()
    if h.json and h.out.stream:
        sys.stdout.write('{"ev":"done","rc":%d}\n' % rc)
        sys.stdout.flush()
    return rc
