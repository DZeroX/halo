"""The halo command line: global flags and dispatch.

Global flags are accepted anywhere: --json (machine-readable output), --yes
(confirmations), --quiet (no notes); "--" ends them. Exit codes: 0 ok,
1 error, 2 usage, 3 needs --yes, 75 another halo command holds the lock.
"""

from __future__ import annotations

import os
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


# -- commands -------------------------------------------------------------------------
# Each handler takes (halo, args) and returns an exit code or None. Commands
# that change things set out.stream, so --json prints JSON Lines events
# ending in {"ev":"done","rc":N}; read commands print one document.

def _regen(h, args):
    from .swapconfig import write_swap_config
    write_swap_config(h)


def _version(h, args):
    from .views import cmd_version
    cmd_version(h, args)


def _state(h, args):
    from .views import cmd_state
    cmd_state(h, args)


MODELS_SUBCOMMANDS = ("list", "options", "select", "search", "add", "forget", "refresh", "discover", "upgrades",
                      "pull", "rm", "disk", "clean", "info", "readme", "quants", "spec", "flags")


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
        h.out.stream = True  # before parsing, so a usage error still ends the stream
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
    elif sub != "flags":
        raise h.out.usage("usage: halo models [%s]" % "|".join(MODELS_SUBCOMMANDS))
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
            return with_lock(h, fn, h, args)
        return fn(h, args)
    return run


def _setup_cmd(name, lock=False, stream=False):
    def run(h, args):
        from . import setup
        from .lock import with_lock
        fn = getattr(setup, "cmd_" + name)
        if stream:
            h.out.stream = True
        if lock:
            return with_lock(h, fn, h, args)
        return fn(h, args)
    return run


def _module_cmd(module, name):
    def run(h, args):
        import importlib
        return getattr(importlib.import_module("halo." + module), "cmd_" + name)(h, args)
    return run


def _bench_ctx(h, args):
    from .bench import cmd_bench_ctx
    h.out.stream = True
    return cmd_bench_ctx(h, args)


def _help(h, args):
    from .help import cmd_help
    return cmd_help(h, args)


def _help_exact(h, args):
    """`--help` after a command: the topic, or exit 1 when there is none."""
    from .help import help_topic
    if args[0] == "models" and len(args) > 1:
        return 0 if help_topic(h, "models-" + args[1]) else 1
    return 0 if help_topic(h, args[0]) else 1


def _unknown(h, args):
    raise h.out.usage("unknown command: %s  (try: halo help)" % h.command)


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
COMMANDS: dict[str, Handler] = {
    "_regen": _regen,
    "version": _version,
    "--version": _version,
    "state": _state,
    "models": _models,
    "plan": _plan,
    "slots": _slots,
    "start": _service("start", lock=True, stream=True),
    "stop": _service("stop", lock=True, stream=True),
    "restart": _service("restart", lock=True, stream=True),
    "enable": _service("enable", stream=True),
    "disable": _service("disable", stream=True),
    "status": _service("status"),
    "logs": _service("logs"),
    "load": _service("load", stream=True),
    "unload": _service("unload", stream=True),
    "setup": _setup_cmd("setup", lock=True, stream=True),
    "update": _setup_cmd("update", stream=True),
    "doctor": _setup_cmd("doctor", stream=True),
    "tune": _setup_cmd("tune"),
    "config": _config,
    "apikey": _module_cmd("access", "apikey"),
    "expose": _module_cmd("access", "expose"),
    "ask": _module_cmd("access", "ask"),
    "image": _module_cmd("gencmds", "image"),
    "video": _module_cmd("gencmds", "video"),
    "mode": _module_cmd("gencmds", "mode"),
    "export": _module_cmd("clients", "export"),
    "pi-config": _module_cmd("clients", "pi_config"),
    "mcp": _module_cmd("clients", "mcp"),
    "bench": _module_cmd("bench", "bench"),
    "bench-ctx": _bench_ctx,
    "profile": _module_cmd("profiles", "profile"),
    "telemetry": _module_cmd("telemetry", "telemetry"),
    "top": _module_cmd("telemetry", "top"),
    "monitor": _module_cmd("telemetry", "monitor"),
    "history": _module_cmd("telemetry", "history"),
    "guard": _module_cmd("telemetry", "guard"),
    "gui": _module_cmd("telemetry", "gui"),
    "completions": _module_cmd("completions", "completions"),
    "usage": _module_cmd("usage", "usage"),
    "_complete": _module_cmd("completions", "complete"),
    "help": _help,
    "-h": _help,
    "--help": _help,
    "": _help,
}


class Terminated(BaseException):
    """SIGTERM, turned into an exception so cleanup still runs."""


def _terminate(signum, frame):
    raise Terminated()


def main(argv: list[str]) -> int:
    flags, args = split_globals(argv)
    cmd = args[0] if args else ""
    handler = COMMANDS.get(cmd, _unknown)
    # `halo <command> --help` and `halo models <sub> --help`, exactly where
    # they have always been recognised.
    if len(args) >= 2 and args[1] in ("--help", "-h"):
        topic = ["models", args[2]] if cmd == "models" and len(args) >= 3 and args[2] else [cmd]
        handler = lambda h, a, _t=topic: _help_exact(h, _t)
    elif cmd == "models" and len(args) >= 3 and args[2] in ("--help", "-h"):
        handler = lambda h, a, _t=["models", args[1]]: _help_exact(h, _t)
    signal.signal(signal.SIGPIPE, signal.SIG_DFL)
    signal.signal(signal.SIGTERM, _terminate)
    from . import VERSION
    os.environ["HALO_VERSION"] = VERSION  # halo-resolve's User-Agent
    from .context import Halo
    h = Halo(flags)
    h.argv_text = " ".join(args)
    h.command = cmd
    rc = 0
    try:
        r = handler(h, args[1:])
        rc = r or 0
    except HaloExit as e:
        rc = e.code
    except KeyboardInterrupt:
        rc = 130
    except Terminated:
        rc = 143
    except OSError as e:
        # An unexpected file or process error: reported like any other, so a
        # --json stream still ends with its "done" event.
        rc = h.out.die("%s%s" % (e.strerror or e, (": " + e.filename) if getattr(e, "filename", None) else "")).code
    finally:
        sys.stdout.flush()
        from .lock import LOCK
        LOCK.release()
    if h.json and h.out.stream:
        sys.stdout.write('{"ev":"done","rc":%d}\n' % rc)
        sys.stdout.flush()
    return rc
