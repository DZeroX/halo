"""Pinned, verified upstream versions.

upstream.lock.json beside halo names the llama.cpp, stable-diffusion.cpp and
whisper.cpp commits, the llama-swap release (with its sha256) and the
huggingface_hub version known to work together. A fresh `halo setup`
installs exactly those. `halo update` moves to the newest, but checks a new
build before it replaces anything: the new llama-server must accept every
flag the router config uses, and a new llama-swap must accept the config.
What is installed is recorded in ~/.local/share/halo/upstream.installed.json
(apart from the pins: installed, the program and its data share a directory).
"""

from __future__ import annotations

import hashlib
import os
import re
import subprocess
import time
from typing import Any

from . import jsonfmt
from .context import Halo


def shipped(h: Halo) -> dict[str, Any]:
    try:
        with open(os.path.join(h.home_dir, "upstream.lock.json")) as fh:
            d = jsonfmt.load(fh)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def pin(h: Halo, name: str) -> dict[str, Any]:
    e = shipped(h).get(name)
    return e if isinstance(e, dict) else {}


def state_file(h: Halo) -> str:
    return os.path.join(h.data_dir, "upstream.installed.json")


def installed(h: Halo) -> dict[str, Any]:
    try:
        with open(state_file(h)) as fh:
            d = jsonfmt.load(fh)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def record(h: Halo, name: str, entry: dict[str, Any]) -> None:
    """Note what was installed (best effort: never fails the install)."""
    from .files import atomic_write
    d = installed(h)
    d[name] = {**entry, "installed": time.strftime("%Y-%m-%dT%H:%M:%S")}
    try:
        atomic_write(state_file(h), jsonfmt.pretty(d) + "\n", mode=0o644)
    except OSError:
        pass


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


# -- what the router config needs from the binaries ---------------------------------

def server_flags_in_use(text: str, server: str) -> list[str]:
    """Every --flag the router config passes to llama-server."""
    flags: list[str] = []
    in_server = False
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("cmd:"):
            in_server = False
            continue
        # The binary's path is single-quoted (older configs left it bare).
        if s.strip("'") == server or s.strip("'").endswith("/llama-server"):
            in_server = True
            continue
        if in_server:
            if not line.startswith("      "):
                in_server = False
                continue
            for tok in s.split():
                if tok.startswith("--") and tok not in flags:
                    flags.append(tok)
    return flags


def server_help_flags(binary: str) -> set[str] | None:
    """The options a llama-server accepts, from its --help; None when it
    gives no recognisable list (not a real build)."""
    try:
        r = subprocess.run([binary, "--help"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                           stderr=subprocess.STDOUT, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return None
    found = set(re.findall(r"(?<![\w-])(--[a-z0-9][a-z0-9-]*)", r.stdout.decode("utf-8", "replace")))
    return found if len(found) >= 10 else None


def missing_server_flags(h: Halo, binary: str) -> list[str] | None:
    """Flags the current config needs that `binary` does not offer; None when
    that cannot be told."""
    import contextlib
    import io

    from .swapconfig import render
    try:
        # Only to learn the flags: an invalid setting is reported later, by
        # the config write itself, not twice.
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            text = render(h)
    except Exception:          # HaloExit included; Ctrl-C is not swallowed
        return None
    need = server_flags_in_use(text, os.path.join(h.bin_dir, "llama-server"))
    if not need:
        return []
    have = server_help_flags(binary)
    if have is None:
        return None
    return [f for f in need if f not in have]


def swap_validates(binary: str, config: str) -> tuple[bool, str]:
    """Whether a llama-swap accepts the config (llama-swap -validate)."""
    env = dict(os.environ)
    # -validate checks the config, not the keys: it only needs each key
    # variable set, so every one the config names gets a stand-in (whether
    # the service will have them is config_keys_missing's question).
    try:
        with open(config, encoding="utf-8", errors="replace") as fh:
            for var in re.findall(r"\$\{env\.(HALO_KEY_[A-Za-z0-9_]*)\}", fh.read()):
                env[var] = "validate"
    except OSError:
        pass
    try:
        r = subprocess.run([binary, "-validate", "-config", config], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                           stderr=subprocess.STDOUT, env=env, timeout=60)
    except (OSError, subprocess.SubprocessError) as e:
        return False, str(e)
    return r.returncode == 0, r.stdout.decode("utf-8", "replace").strip()


def supports_validate(binary: str) -> bool:
    try:
        r = subprocess.run([binary, "-h"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                           timeout=30)
    except (OSError, subprocess.SubprocessError):
        return False
    return b"-validate" in r.stdout


def _env_files_in(paths: list[str]) -> list[str] | None:
    """The key files these unit files load, read as systemd reads them:
    EnvironmentFile= under [Service] only, spaces around '=', one optional
    '-', the rest of the line as the path, an empty value resetting the
    list, files in order. None when a path cannot be judged here (a
    %-specifier, or not absolute)."""
    out: list[str] = []
    for path in paths:
        try:
            with open(path, encoding="utf-8", errors="replace") as fh:
                text = fh.read().replace("\\\n", " ")
        except OSError:
            continue
        section = ""
        for line in text.splitlines():
            line = line.strip()
            if line.startswith("[") and line.endswith("]"):
                section = line
                continue
            m = re.match(r"^EnvironmentFile\s*=\s*(.*)$", line)
            if section != "[Service]" or not m:
                continue
            v = m.group(1).strip()
            if not v:
                out = []
                continue
            v = v[1:] if v.startswith("-") else v
            if "%" in v or not v.startswith("/"):
                return None
            out.append(v)
    return out


def unit_state(h: Halo) -> dict | None:
    """What the service unit does about keys, or None when there is no unit
    file: {"loads": key files (None: cannot tell), "reload": systemd holds
    an older copy, "dropins": drop-in files, "file_loads": what the main
    file alone names}. systemd is asked once; its answer counts only for
    the unit file halo manages (a sandbox or another XDG_CONFIG_HOME has
    its own). Without it, the files are read by systemd's rules."""
    cached = getattr(h, "_unit_state", False)
    if cached is not False:
        return cached
    unit = os.path.join(h.unit_dir, h.service)
    state = None
    if os.path.isfile(unit):
        import glob
        dropins = sorted(glob.glob(glob.escape(unit + ".d") + "/*.conf"))
        state = {"loads": _env_files_in([unit, *dropins]), "reload": False, "dropins": dropins,
                 "file_loads": _env_files_in([unit])}
        try:
            r = subprocess.run(["systemctl", "--user", "show", "-p", "FragmentPath", "-p", "NeedDaemonReload",
                                "-p", "DropInPaths", "-p", "EnvironmentFiles", h.service],
                               stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                               encoding="utf-8", errors="replace", timeout=10)
        except (OSError, subprocess.SubprocessError):
            r = None
        if r is not None and r.returncode == 0 and ("FragmentPath=%s\n" % unit) in r.stdout + "\n":
            state["loads"] = [m.group(1) for m in re.finditer(
                r"(?m)^EnvironmentFiles=(.*?)(?: \(ignore_errors=\w+\))?$", r.stdout) if m.group(1)]
            state["reload"] = "NeedDaemonReload=yes" in r.stdout
            dm = re.search(r"(?m)^DropInPaths=(.*)$", r.stdout)
            state["dropins"] = dm.group(1).split() if dm and dm.group(1) else []
    h._unit_state = state
    return state


def unit_loads_router_env(h: Halo) -> bool:
    """Whether the installed unit loads router.env, as the unit this halo writes does."""
    st = unit_state(h)
    return bool(st and st["loads"] and h.router_env_file in st["loads"])


def config_keys_missing(h: Halo) -> list[str]:
    """Key variables the config names that router.env does not give, when
    the installed unit loads router.env: the service could not start."""
    if not unit_loads_router_env(h):
        return []                 # no unit, an older one, or one halo cannot judge
    try:
        with open(h.swap_config, encoding="utf-8", errors="replace") as fh:
            text = fh.read()
    except OSError:
        return []
    have = set()
    try:
        with open(h.router_env_file, encoding="utf-8", errors="replace") as fh:
            have = {ln.partition("=")[0] for ln in fh}
    except OSError:
        pass
    return sorted(set(re.findall(r"\$\{env\.(HALO_KEY_[A-Za-z0-9_]*)\}", text)) - have)


def compatibility_report(h: Halo) -> None:
    """doctor's check that the installed binaries take what halo generates."""
    o = h.out
    server = os.path.join(h.bin_dir, "llama-server")
    swap = os.path.join(h.bin_dir, "llama-swap")
    st = unit_state(h)
    loads = st["loads"] if st else None
    missing_keys = config_keys_missing(h)
    reload = bool(st and st["reload"])
    unit_off = loads is not None and h.router_env_file not in loads
    if not (os.access(server, os.X_OK) or os.access(swap, os.X_OK) or unit_off or missing_keys or reload):
        return
    o.say("Compatibility")
    # The unit and the key files first: they matter even without binaries.
    if reload:
        o.warn("systemd still holds an older copy of %s" % h.service)
        o.note("Reload it: systemctl --user daemon-reload")
    elif unit_off:
        if st["dropins"] and h.router_env_file in (st["file_loads"] or []):
            # The unit file is right; a drop-in layered on it is not.
            o.warn("a drop-in overrides the key file of %s (%s; systemd loads: %s)"
                   % (h.service, ", ".join(st["dropins"]), ", ".join(loads) or "no key file"))
            o.note("Remove or fix it: systemctl --user edit %s" % h.service)
        elif h.apikeys_file in loads:
            o.warn("the service unit is from an older halo and loads apikeys.env itself")
            o.note("halo restart (or halo start) writes the current one")
        else:
            o.warn("the service unit does not load %s (it loads: %s)"
                   % (h.router_env_file, ", ".join(loads) or "no key file"))
            o.note("halo restart (or halo start) writes the current one")
    if missing_keys:
        o.bad("the router config needs %s, which router.env does not have" % ", ".join(missing_keys))
        o.note("The router will not start like this. Fix: halo restart")
    if os.access(server, os.X_OK):
        missing = missing_server_flags(h, server)
        if missing is None:
            o.note("could not read llama-server's options; skipped the flag check")
        elif missing:
            o.bad("llama-server does not accept: %s" % " ".join(missing))
            o.note("A model using them will not load. Roll back with: halo update --rollback")
        else:
            o.ok("llama-server accepts every flag the router config uses")
    if os.access(swap, os.X_OK) and os.path.isfile(h.swap_config) and supports_validate(swap):
        good, msg = swap_validates(swap, h.swap_config)
        if good:
            o.ok("llama-swap accepts the router config")
        else:
            o.bad("llama-swap rejects the router config: %s" % (msg.splitlines()[-1] if msg else "no reason given"))
    lock = shipped(h)
    have = installed(h)
    sha = (have.get("llama.cpp") or {}).get("commit") or ""
    want = (lock.get("llama.cpp") or {}).get("commit") or ""
    if sha and want and sha != want:
        o.note("llama.cpp %s is newer than the tested pin %s (halo update moved it)" % (sha[:12], want[:12]))
