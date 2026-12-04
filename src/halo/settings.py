"""The settings registry: every HALO_* setting declared once, with its type,
group, whether `halo config` asks for it, its description, its default and
its presets. `config --show`, `--schema`, validation and the desktop app's
form all read this."""

from __future__ import annotations

import importlib.machinery
import importlib.util
import os
import re
import sys
from typing import Any

from . import jsonfmt
from . import slots as S
from .context import Halo
from .output import read_answer

# key, type, group, interactive, description
KEYS = [
    ("HALO_CTX_HEAVY", "ctx", "context", True, "context for coder and reason; the main latency lever"),
    ("HALO_CTX_FAST", "ctx", "context", True, "context for the fast slot"),
    ("HALO_IDLE_TTL", "int", "service", True, "seconds before an idle model unloads (0 = never)"),
    ("HALO_NO_MMAP", "bool", "server", True, "disable mmap; only if you see load thrash"),
    ("HALO_MTP", "bool", "server", True, "auto speculative decoding: MTP layers, or a catalog drafter (DSpark)"),
    ("HALO_CACHE_RAM", "cacheram", "server", True, "prompt cache in RAM (MiB); keeps agent sessions warm"),
    ("HALO_QUANT_BUDGET_GIB", "intopt", "models", True, "per-model size ceiling used by refresh (GiB)"),
    ("HALO_QUANT_CEILING", "quant", "models", True, "best quant refresh will auto-select"),
    ("HALO_PORT", "port", "service", True, "port the endpoint listens on"),
    ("HALO_UBATCH", "intopt", "server", False, "llama-server --ubatch-size; llama.cpp default if empty"),
    ("HALO_THREADS", "int", "server", False, "CPU threads per llama-server"),
    ("HALO_SLOT_PARAMS", "bool", "models", False, "apply each slot's catalog sampling profile"),
    ("HALO_GTT_GIB", "intopt", "system", False, "GPU-addressable memory in GiB; auto-detected if empty"),
    ("HALO_MEMORY_MAX", "memsize", "service", False, "MemoryHigh brake on the service cgroup (e.g. 116G)"),
    ("HALO_CTX_SIZES", "intlist", "bench", False, "context sizes bench-ctx measures"),
    ("HALO_MEASURED_PP", "number", "bench", False, "prefill t/s used for fill-time hints (bench --save-pp sets it)"),
    ("HALO_SEARCH_DETAIL", "int", "models", False, "search results enriched with details"),
    ("HALO_METRICS", "bool", "server", False, "add --metrics to llama-server (Prometheus endpoint per model)"),
    ("HALO_VISION", "bool", "server", False,
     "give chat models their vision projector (mmproj) when it is downloaded, so they accept images"),
    ("HALO_PRELOAD", "bool", "service", False,
     "load the chat models when the router starts, so the first request does not wait"),
    ("HALO_LISTEN", "listen", "service", False,
     "address the endpoint binds (halo expose); every request needs an API key"),
    ("HALO_UPSTREAM_PORT", "portopt", "service", False,
     "first port for model processes (llama-swap's startPort; default 5800); change it to run a second router"),
    ("HALO_GEN_BACKEND", "enum:auto|comfyui|sdcpp", "studio", False,
     "engine for halo image and video: auto (ComfyUI when the studio is installed and knows the model; faster "
     "here), comfyui, or sdcpp (stable-diffusion.cpp)"),
    ("HALO_COMFY_PORT", "portopt", "studio", False,
     "port of the studio's ComfyUI (halo swarm; default 8188); SwarmUI connects to it directly"),
    ("HALO_SWARM_PORT", "portopt", "studio", False, "port SwarmUI serves on (halo swarm; default 7801), on loopback only"),
    ("HALO_GUARD_TEMP_C", "intopt", "guard", False, "unload models when the GPU stays above this many degrees C"),
    ("HALO_GUARD_SUSTAIN_S", "int", "guard", False, "seconds a guard condition must hold before acting"),
    ("HALO_GUARD_ON_BATTERY", "enum:none|unload-heavy|unload-all", "guard", False, "what the guard does on battery"),
    ("HALO_GUARD_BATTERY_PCT", "int", "guard", False, "battery level that triggers the battery action"),
    ("HALO_PROFILE_ON_AC", "profile", "guard", False, "profile the guard loads when AC power returns (halo profile)"),
    ("HALO_PROFILE_ON_BATTERY", "profile", "guard", False, "profile the guard loads when running on battery"),
]


def config_keys(h: Halo) -> list[tuple[str, str, str, bool, str]]:
    rows = list(KEYS)
    for slot in h.slots:
        rows.append(("HALO_QUANT_%s" % slot, "quantopt", "models", False,
                     "pin the quant for slot %s (empty = automatic)" % slot))
    for slot in h.slots:
        if S.slot_kind(h, slot) != "chat":
            continue
        rows.append(("HALO_THINK_%s" % slot, "think", "models", False,
                     "thinking budget for slot %s in tokens, when its model thinks "
                     "(empty = catalog default, -1 = unlimited, 0 = none)" % (slot, )))
    return rows


def quant_budget_default(h: Halo) -> int:
    b = h.gtt_gib * 60 // 100
    return b if b >= 4 else 4


def config_default(h: Halo, key: str) -> str:
    fixed = {
        "HALO_PORT": "8080", "HALO_CTX_HEAVY": "131072", "HALO_CTX_FAST": "65536", "HALO_IDLE_TTL": "900",
        "HALO_MTP": "1", "HALO_SLOT_PARAMS": "1", "HALO_NO_MMAP": "0", "HALO_METRICS": "0", "HALO_VISION": "0",
        "HALO_PRELOAD": "0",
        "HALO_LISTEN": "127.0.0.1", "HALO_QUANT_CEILING": "UD-Q5_K_XL", "HALO_GTT_GIB": "auto",
        "HALO_MEMORY_MAX": "GTT+4G", "HALO_CTX_SIZES": "32768 65536 131072 262144", "HALO_SEARCH_DETAIL": "8",
        "HALO_MEASURED_PP": "244", "HALO_GUARD_SUSTAIN_S": "30", "HALO_GUARD_ON_BATTERY": "none",
        "HALO_GUARD_BATTERY_PCT": "20",
    }
    if key in fixed:
        return fixed[key]
    if key == "HALO_THREADS":
        from .context import nproc
        return str(nproc())
    if key == "HALO_QUANT_BUDGET_GIB":
        return str(quant_budget_default(h))
    if key.startswith("HALO_THINK_"):
        v = h.catalog_slot(key[len("HALO_THINK_"):]).get("think_budget")
        return jsonfmt.text(v) if v is not None and v is not False else "-1"
    return ""


def ctx_hint(h: Halo, tokens: int) -> str:
    try:
        rate = float(h.var("HALO_MEASURED_PP", "244"))
        s = tokens / rate
    except (ValueError, ZeroDivisionError):
        return ""
    return "~%ds to fill" % int(s) if s < 60 else "~%dm to fill" % int(s / 60)


def config_presets(h: Halo, key: str) -> list[tuple[str, str]]:
    g = h.gtt_gib
    table: dict[str, list[str]] = {
        "HALO_CTX_HEAVY": ["32768|32K  " + ctx_hint(h, 32768), "65536|64K  " + ctx_hint(h, 65536),
                           "131072|128K " + ctx_hint(h, 131072), "262144|256K " + ctx_hint(h, 262144)],
        "HALO_CTX_FAST": ["16384|16K  quick edits", "32768|32K  balanced", "65536|64K  roomy",
                          "262144|256K for hybrid models, whose KV cache stays small"],
        "HALO_IDLE_TTL": ["900|15 min  default; kind to battery", "3600|1 hour",
                          "14400|4 hours  avoids reloads all day", "0|never    stays resident"],
        "HALO_NO_MMAP": ["0|off  much faster cold starts", "1|on   reads the whole file up front"],
        "HALO_MTP": ["1|on   ~1.5-2x decode (default)", "0|off  plain decoding"],
        "HALO_CACHE_RAM": ["8192|8 GiB   llama.cpp default", "32768|32 GiB  several 256K sessions; fine beside one model",
                           "0|off"],
        "HALO_QUANT_BUDGET_GIB": ["%d|60%% of GTT (default)" % (g * 60 // 100), "%d|45%%  leaves room for two models" % (g * 45 // 100),
                                  "%d|80%%  one large model only" % (g * 80 // 100)],
        "HALO_QUANT_CEILING": ["UD-Q4_K_XL|fastest sensible; ~4 bits", "UD-Q5_K_XL|default; good balance",
                               "Q6_K|higher quality, slower", "Q8_0|near-lossless, about half the speed of Q4"],
        "HALO_PORT": ["8080|default", "8081|if 8080 is taken"],
        "HALO_UBATCH": ["512|llama.cpp default", "1024|faster prefill on this GPU", "2048|faster still; more compute buffer"],
        "HALO_SLOT_PARAMS": ["1|on (default)", "0|off  clients send their own sampling"],
        "HALO_METRICS": ["0|off (default)", "1|on"],
        "HALO_VISION": ["0|off (default)", "1|on   images in chat; the projector takes about 1 GiB more"],
        "HALO_PRELOAD": ["0|off (default)  load models yourself or on first request",
                         "1|on   chat models load when the router starts"],
        "HALO_LISTEN": ["127.0.0.1|this machine only (default)", "0.0.0.0|every network; needs an API key"],
        "HALO_GUARD_TEMP_C": ["|off (default)", "90|90 C", "95|95 C"],
        "HALO_GUARD_SUSTAIN_S": ["30|30 s (default)", "120|2 min"],
        "HALO_GUARD_ON_BATTERY": ["none|do nothing (default)", "unload-heavy|unload heavy models", "unload-all|unload everything"],
        "HALO_GUARD_BATTERY_PCT": ["20|20% (default)", "10|10%"],
    }
    rows = table.get(key)
    if rows is None and key.startswith("HALO_THINK_"):
        rows = ["|catalog default", "-1|unlimited: best on hard problems", "4096|long", "1024|balanced", "256|quick",
                "0|no thinking"]
    if rows is None and key.startswith("HALO_QUANT_"):
        rows = ["|automatic", "UD-Q4_K_XL|~4 bits", "UD-Q5_K_XL|balanced", "Q6_K|higher quality", "Q8_0|near-lossless"]
    return [tuple(r.split("|", 1)) for r in rows or []]  # type: ignore[misc]


def config_source(h: Halo, key: str) -> str:
    if key in h.env_keys:
        return "env"
    try:
        with open(h.config_file) as fh:
            from .files import assignment_re
            pat = assignment_re(key)
            if any(pat.match(line) for line in fh):
                return "file"
    except OSError:
        pass
    return "default"


_resolver_mod = None


def resolver(h: Halo):
    """halo-resolve, loaded in-process (it is a module as well as a script)."""
    global _resolver_mod
    if _resolver_mod is None:
        if not os.path.isfile(h.resolver):
            return None
        loader = importlib.machinery.SourceFileLoader("halo_resolve", h.resolver)
        spec = importlib.util.spec_from_loader("halo_resolve", loader)
        mod = importlib.util.module_from_spec(spec)
        sys.dont_write_bytecode, old = True, sys.dont_write_bytecode
        try:
            loader.exec_module(mod)
        except Exception:
            return None  # not the Python resolver (a stand-in program): callers run it instead
        finally:
            sys.dont_write_bytecode = old
        _resolver_mod = mod
    return _resolver_mod


def quant_names(h: Halo) -> list[str]:
    if not os.access(h.resolver, os.X_OK):
        return []
    r = resolver(h)
    if r is not None:
        return list(r.QUANT_RANK)
    import subprocess
    try:
        out = subprocess.run([h.resolver, "quants"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL).stdout.decode("utf-8", "replace")
    except OSError:
        return []
    return out.split("\n")[:-1] if out.endswith("\n") else out.split("\n") if out else []


def config_json(h: Halo, schema: bool) -> dict[str, Any]:
    settings = []
    for key, typ, group, inter, desc in config_keys(h):
        row: dict[str, Any] = {
            "key": key, "type": typ, "group": group, "interactive": inter, "description": desc,
            "default": config_default(h, key),
            "presets": [{"value": v, "label": lab} for v, lab in config_presets(h, key)],
        }
        if not schema:
            row["value"] = h.vars.get(key, "")
            row["source"] = config_source(h, key)
        settings.append(row)
    return {"file": h.config_file, "gtt_gib": h.gtt_gib, "quant_budget_gib": S.quant_budget_gib(h),
            "quants": quant_names(h), "settings": settings}


def config_show(h: Halo) -> None:
    o = h.out
    if h.json:
        o.line(jsonfmt.pretty(config_json(h, False)))
        return
    o.line("%sEffective settings%s" % (o.BOLD, o.RESET))
    for key, _t, _g, _i, _d in config_keys(h):
        v = h.vars.get(key, "")
        if v:
            o.line("  %-24s %-14s %s%s%s" % (key, v, o.DIM, config_source(h, key), o.RESET))
        else:
            o.line("  %-24s %-14s %s%s%s" % (key, "<default>", o.DIM, config_default(h, key), o.RESET))
    o.line("\n  %sGTT detected: %s GiB, quant budget %s GiB%s" % (o.DIM, h.gtt_gib, S.quant_budget_gib(h), o.RESET))
    o.line("  %sFile: %s%s" % (o.DIM, h.config_file, o.RESET))


# -- changing settings ---------------------------------------------------------------

def config_type(h: Halo, key: str) -> str:
    """Per-slot keys keep their type even after the slot is gone, so a
    leftover line can still be unset and a profile from a setup with more
    slots loads."""
    if key.startswith("HALO_THINK_") and re.fullmatch(r"HALO_THINK_[a-z][a-z0-9_]*", key):
        return "think"
    if key.startswith("HALO_QUANT_") and re.fullmatch(r"HALO_QUANT_[a-z][a-z0-9_]*", key):
        return "quantopt"
    for k, t, _g, _i, _d in config_keys(h):
        if k == key:
            return t
    return ""


def valid_profile_name(name: str) -> bool:
    return re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,39}", name) is not None


def config_valid(h: Halo, key: str, v: str) -> str | None:
    """None when valid, else the reason."""
    t = config_type(h, key)
    if not t:
        return "unknown setting %s (see: halo config --show)" % key
    m = re.fullmatch
    if t == "portopt":
        if not v or (m(r"[1-9][0-9]*", v) and 1024 <= int(v) <= 65000):
            return None
        return "%s must be a port 1024-65000, or empty" % key
    if t == "port":
        if m(r"[1-9][0-9]*", v) and 1 <= int(v) <= 65535:
            return None
        return "%s must be a port 1-65535" % key
    checks = {
        "int": (r"0|[1-9][0-9]*", "%s must be a whole number"),
        "intopt": (r"(0|[1-9][0-9]*)?", "%s must be a whole number or empty"),
        "cacheram": (r"(-1|0|[1-9][0-9]*)?", "%s must be MiB, 0 or -1"),
        "think": (r"(-1|0|[1-9][0-9]*)?", "%s must be a token count, 0, -1, or empty"),
        "bool": (r"[01]", "%s must be 0 or 1"),
        "memsize": (r"([0-9]+[KMGT]?)?", "%s must look like 116G"),
        "intlist": (r"[1-9][0-9]*( [1-9][0-9]*)*", "%s must be numbers separated by spaces"),
        "number": (r"(0|[1-9][0-9]*)(\.[0-9]+)?", "%s must be a number"),
        "listen": (r"([0-9]{1,3}\.){3}[0-9]{1,3}", "%s must be an IPv4 address"),
        "path": (r"[A-Za-z0-9._/~+-]*", "%s must be a plain file path"),
    }
    if t == "ctx":
        if m(r"[1-9][0-9]*", v) and int(v) >= 512:
            return None
        return "%s must be a token count of at least 512" % key
    if t in checks:
        pat, msg = checks[t]
        return None if m(pat, v) else msg % key
    if t == "profile":
        return None if not v or valid_profile_name(v) else "%s must be a profile name" % key
    if t in ("quant", "quantopt"):
        if t == "quantopt" and not v:
            return None
        if v in quant_names(h):
            return None
        return "%s: unknown quant %s (one of: %s)" % (key, v, ", ".join(quant_names(h)))
    if t.startswith("enum:"):
        opts = t[len("enum:"):]
        return None if v in opts.split("|") else "%s must be one of: %s" % (key, opts.replace("|", ", "))
    return "%s has unknown type %s" % (key, t)


def regen_fresh(h: Halo) -> None:
    """Regenerate the router config from a fresh read of config.env, so a
    deleted line really reverts to its default. A new Halo in this process
    does that; its output goes where the halo _regen child's used to (stdout
    discarded, warnings on stderr)."""
    import contextlib
    import io

    from .output import HaloExit
    from .swapconfig import write_swap_config
    env = dict(os.environ)
    env["HALO_JSON"] = "0"
    sys.stdout.flush()
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            write_swap_config(Halo({}, env))
    except (HaloExit, OSError):
        raise h.out.die("could not regenerate the router config") from None


def config_set(h: Halo, args: list[str]) -> None:
    from . import files
    from .router import is_loopback
    o = h.out
    sets: list[str] = []
    unsets: list[str] = []
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--set":
            i += 1
            if i >= len(args):
                raise o.usage("--set needs KEY=VALUE")
            sets.append(args[i])
        elif a.startswith("--set="):
            sets.append(a[len("--set="):])
        elif a == "--unset":
            i += 1
            if i >= len(args):
                raise o.usage("--unset needs KEY")
            unsets.append(args[i])
        elif "=" in a:
            sets.append(a)
        else:
            raise o.usage("expected KEY=VALUE, got '%s'" % a)
        i += 1
    if not sets and not unsets:
        raise o.usage("usage: halo config --set KEY=VALUE [...] | --unset KEY")
    for arg in sets:
        key, _, value = arg.partition("=")
        why = config_valid(h, key, value)
        if why:
            raise o.usage(why)
        if key == "HALO_LISTEN" and not is_loopback(value) and not S.apikey_names(h):
            # The router always requires a key; make it now, as expose does.
            from . import swapconfig
            name = swapconfig.ensure_api_key(h)
            if name:
                swapconfig.notice(h, swapconfig.created_key_note(name, "the router requires one beyond this machine"))
    for key in unsets:
        if not config_type(h, key):
            raise o.usage("unknown setting %s (see: halo config --show)" % key)
    for arg in sets:
        key, _, value = arg.partition("=")
        if key in h.env_keys:
            o.warn("%s is also set in your environment, which wins for commands run from it" % key)
        files.set_config_var(h, key, '"%s"' % value if " " in value else value)
        o.ok("%s = %s" % (key, value))
    for key in unsets:
        files.unset_config_var(h, key)
        o.ok("%s reset to default" % key)
    regen_fresh(h)
    o.note("Run 'halo restart' to apply.")


def config_edit(h: Halo) -> int:
    import shutil
    import subprocess

    from .lock import with_lock
    o = h.out
    os.makedirs(h.config_dir, exist_ok=True)
    if not os.path.isfile(h.config_file):
        with open(h.config_file, "w") as fh:
            fh.write("# halo configuration.\n")
    path = h.environ.get("PATH")
    editor = h.environ.get("EDITOR", "")
    if not editor:
        for cand in ("nano", "vim", "vi", "micro", "helix", "nvim"):
            if shutil.which(cand, path=path):
                editor = cand
                break
    if not editor or not shutil.which(editor, path=path):
        o.warn("no editor found (tried $EDITOR, nano, vim, vi, micro, helix, nvim)")
        o.note("Set one:  EDITOR=vim halo config --edit")
        o.note("Or edit directly:  %s" % h.config_file)
        return 1
    sys.stdout.flush()
    try:
        rc = subprocess.run([editor, h.config_file]).returncode
    except OSError:
        rc = 127
    if rc != 0:
        o.warn("editor exited with an error; config may not have been saved")
        return 1
    # The lock only now, so an open editor never blocks other commands.
    with_lock(h, regen_fresh, h)
    o.note("Run 'halo restart' to apply.")
    return 0


def ask_setting(h: Halo, var: str, desc: str, presets: list[tuple[str, str]]) -> None:
    from . import files
    o = h.out
    current = h.vars.get(var, "")
    values = [v for v, _l in presets]
    labels = [lab for _v, lab in presets]
    o.line("\n%s%s%s  %s%s%s" % (o.BOLD, var, o.RESET, o.DIM, desc, o.RESET))
    o.line("  current: %s%s%s" % (o.GREEN, current or "unset", o.RESET))
    for i, v in enumerate(values, 1):
        if v == current:
            o.line("  %s%2d)%s %-12s %s  %s(current)%s" % (o.CYAN, i, o.RESET, v, labels[i - 1], o.GREEN, o.RESET))
        else:
            o.line("  %s%2d)%s %-12s %s" % (o.CYAN, i, o.RESET, v, labels[i - 1]))
    o.write("  Choose 1-%d, type a value, or enter to keep: " % len(values))
    sys.stdout.flush()
    choice = read_answer()
    if not choice:
        return
    if re.fullmatch(r"[0-9]+", choice) and 1 <= int(choice) <= len(values):
        choice = values[int(choice) - 1]
    why = config_valid(h, var, choice)
    if why:
        o.warn("%s; keeping %s" % (why, current or "unset"))
        return
    files.set_config_var(h, var, choice)
    o.ok("%s = %s" % (var, choice))


def config_interactive(h: Halo) -> None:
    from .swapconfig import write_swap_config
    o = h.out
    if h.json:
        raise o.usage("the guided config needs a terminal; with --json use: config --set KEY=VALUE")
    o.say("Configure halo")
    o.note("Enter keeps the current value. Ctrl-C to stop; earlier answers are saved.")
    o.note("Detected GTT: %s GiB. Quant budget: %s GiB." % (h.gtt_gib, S.quant_budget_gib(h)))
    for key, _t, _g, inter, desc in config_keys(h):
        if inter:
            ask_setting(h, key, desc, config_presets(h, key))
    o.blank()
    write_swap_config(h)
    o.ok("saved to %s" % h.config_file)
    o.note("Run 'halo restart' to apply.")
    o.note("Changed the context or budget? Re-run 'halo models refresh' too.")
