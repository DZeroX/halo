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


def _same_file(a: str, b: str) -> bool | None:
    """Whether two paths are one file (symlinks and spellings aside); None
    when that cannot be told (a path that cannot be looked at)."""
    try:
        return os.path.samefile(a, b)
    except OSError:
        return None


def unit_is_halos(h: Halo) -> bool:
    """Whether the unit file on disk is exactly what this halo writes (it
    loads router.env and nothing else)."""
    from .service import router_unit
    try:
        with open(os.path.join(h.unit_dir, h.service), encoding="utf-8", errors="replace") as fh:
            return fh.read() == router_unit(h)
    except Exception:             # OSError, or a setting router_unit refuses
        return False


def unit_state(h: Halo) -> dict | None:
    """What systemd says about the service's keys, from its own answer only
    (copying its lookup rules here would always miss a case). None: no
    unit file, or systemd cannot be asked. {"other": path}: systemd runs a
    different, existing unit file. {"unseen": True}: systemd finds no unit
    file of that name (it has not rescanned since the file was written, or
    it looks in another config directory; halo cannot tell which).
    {"unknown": path}: systemd names a file halo cannot compare with its own.
    {"reload": True}: it holds an older copy; nothing else is judged until a
    daemon-reload. Otherwise {"reload": False, "loads": the key files it
    loads, "dropins": whether drop-ins change the unit}."""
    cached = getattr(h, "_unit_state", False)
    if cached is not False:
        return cached
    unit = os.path.normpath(os.path.join(h.unit_dir, h.service))
    state = None
    if os.path.isfile(unit):
        try:
            r = subprocess.run(["systemctl", "--user", "show", "-p", "FragmentPath", "-p", "NeedDaemonReload",
                                "-p", "DropInPaths", "-p", "EnvironmentFiles", h.service],
                               stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                               encoding="utf-8", errors="replace", timeout=10)
        except (OSError, subprocess.SubprocessError):
            r = None
        frag = re.search(r"(?m)^FragmentPath=(.*)$", r.stdout) if r is not None and r.returncode == 0 else None
        same = _same_file(frag.group(1), unit) if frag and frag.group(1) else None
        if frag and re.search(r"(?m)^NeedDaemonReload=yes$", r.stdout):
            state = {"reload": True}          # an older copy: a reload first
        elif frag and not frag.group(1):
            state = {"unseen": True}          # not rescanned, or another config directory
        elif frag and same is False:
            state = {"other": frag.group(1)}
        elif frag and same is None:
            state = {"unknown": frag.group(1)}  # an answer halo cannot compare with its unit file
        elif frag:
            state = {
                "loads": [os.path.normpath(m.group(1)) for m in re.finditer(
                    r"(?m)^EnvironmentFiles=(.*?)(?: \(ignore_errors=\w+\))?$", r.stdout) if m.group(1)],
                "reload": False,
                "dropins": bool(re.search(r"(?m)^DropInPaths=.+$", r.stdout)),
            }
    h._unit_state = state
    return state


def unit_loads_router_env(h: Halo) -> bool:
    """Whether systemd says the service loads router.env, as the unit this
    halo writes does. False when it cannot say, or a reload comes first."""
    st = unit_state(h)
    if not st or "loads" not in st or st["reload"]:
        return False
    return os.path.normpath(h.router_env_file) in st["loads"]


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


class _Section:
    """Output for one doctor section whose heading prints only before its
    first line that shows (notes do not show in quiet mode), so a section
    with nothing to say prints nothing at all."""

    def __init__(self, out, title: str) -> None:
        self.out, self.title, self.opened = out, title, False

    def _open(self) -> None:
        if not self.opened:
            self.opened = True
            self.out.say(self.title)

    def ok(self, msg: str) -> None:
        self._open()
        self.out.ok(msg)

    def warn(self, msg: str) -> None:
        self._open()
        self.out.warn(msg)

    def bad(self, msg: str) -> None:
        self._open()
        self.out.bad(msg)

    def note(self, msg: str) -> None:
        if self.out.shows_notes():
            self._open()
            self.out.note(msg)


def compatibility_report(h: Halo) -> None:
    """doctor's check that the installed binaries take what halo generates."""
    o = _Section(h.out, "Compatibility")
    server = os.path.join(h.bin_dir, "llama-server")
    swap = os.path.join(h.bin_dir, "llama-swap")
    st = unit_state(h)
    missing_keys = config_keys_missing(h)
    other = st.get("other") if st else None
    unseen = bool(st and st.get("unseen"))
    unknown = st.get("unknown") if st else None
    reload = bool(st and st.get("reload"))
    unit_off = bool(st and "loads" in st and not reload
                    and os.path.normpath(h.router_env_file) not in st["loads"])
    unasked = st is None and os.path.isfile(os.path.join(h.unit_dir, h.service))
    # The unit and the key files first: they matter even without binaries.
    if unasked:
        o.note("could not ask systemd about %s (no user session bus?); skipped its key-file check" % h.service)
    if other:
        o.warn("systemd runs %s from %s, not the unit halo writes (%s)"
               % (h.service, other, os.path.join(h.unit_dir, h.service)))
        o.note("Another copy takes precedence, or systemd uses another config directory; skipped the key-file check")
    if unseen:
        o.warn("systemd finds no %s; halo writes it to %s" % (h.service, h.unit_dir))
        o.note("Either systemd has not rescanned since the file was written (systemctl --user daemon-reload, "
               "then halo doctor again) or it uses another config directory (XDG_CONFIG_HOME). "
               "Skipped the key-file check")
    if unknown:
        o.note("could not compare systemd's unit file %s with halo's; skipped the key-file check" % unknown)
    if reload:
        o.warn("systemd has not loaded the current %s" % h.service)
        o.note("Reload it: systemctl --user daemon-reload; run halo doctor again after it to check the key file")
    elif unit_off:
        loads = ", ".join(st["loads"]) or "no key file"
        if os.path.normpath(h.apikeys_file) in st["loads"]:
            o.warn("the service unit is from an older halo and loads apikeys.env itself")
        else:
            o.warn("the service does not load %s (systemd loads: %s)" % (h.router_env_file, loads))
        if unit_is_halos(h) and st["dropins"]:
            # halo's own unit is in place: a drop-in decides, and a restart
            # would rewrite the same file.
            o.note("The unit is halo's own; a drop-in overrides it (halo restart will not help): "
                   "systemctl --user cat %s" % h.service)
        else:
            o.note("halo restart (or halo start) writes the current unit")
            if st["dropins"]:
                o.note("It has drop-ins too, which may still override it: systemctl --user cat %s" % h.service)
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
    pin_note(h, o, server)


def pin_note(h: Halo, o, server: str) -> None:
    """Say when the installed llama.cpp is not the tested pin, judged as
    setup and update --check judge it: only with llama-server installed,
    the commit from llama.cpp.installed (else halo's record, never the
    clone's HEAD, which a failed build leaves ahead), and only when the
    clone's origin is the repository the pin names (a fork is not pinned)."""
    if not os.access(server, os.X_OK):
        return
    from .setup import capture, same_repo
    p = pin(h, "llama.cpp")
    want = p.get("commit") or ""
    rc, url = capture(["git", "-C", h.build_dir, "remote", "get-url", "origin"])
    if not want or rc != 0 or not same_repo(p.get("repo") or "", url):
        return
    sha = ""
    try:
        with open(os.path.join(h.data_dir, "llama.cpp.installed")) as fh:
            sha = fh.readline().strip()
    except OSError:
        pass
    if not re.fullmatch(r"[0-9a-f]{7,40}", sha):
        sha = (installed(h).get("llama.cpp") or {}).get("commit") or ""
    if sha and not (sha.startswith(want) or want.startswith(sha)):
        o.note("llama.cpp %s is not the commit upstream.lock.json was tested with (%s)" % (sha[:12], want[:12]))
