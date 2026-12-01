"""Profiles: named snapshots of the setup (settings, slot choices, your
catalog additions and resolved quants) that can be switched, diffed,
exported and imported. Profiles never hold API keys, nor HALO_LISTEN: the
network exposure changes only with `halo expose`."""

from __future__ import annotations

import locale
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

from . import files, jsonfmt
from . import slots as S
from .context import Halo
from .modelcmds import confirm
from .settings import config_keys, regen_fresh, valid_profile_name

PROFILE_FILES = ("config.env", "slots.conf", "models.user.json", "resolved.json")
# Settings a profile never saves or loads, like the API keys (which live in
# apikeys.env): who can reach the router changes only with `halo expose`.
NOT_IN_PROFILES = ("HALO_LISTEN",)


def _read_text(path: str) -> str | None:
    try:
        with open(path) as fh:
            return fh.read()
    except OSError:
        return None


def drop_unprofiled(text: str) -> tuple[str, list[str]]:
    """config.env text without the settings profiles leave alone, and the
    lines that were taken out."""
    pats = [files.assignment_re(k) for k in NOT_IN_PROFILES]
    kept, dropped = [], []
    for ln in text.splitlines(keepends=True):
        (dropped if any(p.match(ln) for p in pats) else kept).append(ln)
    return "".join(kept), dropped


def _listen_note(h: Halo, name: str) -> None:
    h.out.note("profile '%s' sets HALO_LISTEN; ignored: profiles never change who can reach the router "
               "(use 'halo expose')" % name)


def profile_dir(h: Halo) -> str:
    return os.path.join(h.config_dir, "profiles")


def _sorted_like_glob(names: list[str]) -> list[str]:
    """Bash sorts glob results by the locale's collation."""
    try:
        locale.setlocale(locale.LC_COLLATE, "")
        return sorted(names, key=locale.strxfrm)
    except locale.Error:
        return sorted(names)


def _id(v) -> bool:
    return isinstance(v, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", v) is not None


def _safe(v) -> bool:
    return isinstance(v, str) and re.fullmatch(r"[A-Za-z0-9 ._:,=/+-]*", v) is not None and ".." not in v


def _values(v):
    """What jq's all(...) iterates: an array's items or an object's values;
    anything else is an error, which rejects the file."""
    if isinstance(v, list):
        return v
    if isinstance(v, dict):
        return list(v.values())
    raise TypeError


def _entries(v):
    """jq's to_entries: an object's pairs; an array gives index keys, which
    then fail the key checks; anything else is an error."""
    if isinstance(v, dict):
        return list(v.items())
    if isinstance(v, list):
        return [(i, x) for i, x in enumerate(v)]
    raise TypeError


def user_catalog_ok(path: str) -> bool:
    """Model ids, slot names and defaults are plain names, and every value
    that can reach a command line passes the checks halo applies when you
    set it."""
    try:
        with open(path) as fh:
            d = jsonfmt.load(fh)
        if not isinstance(d, dict):
            return False

        def orv(v, default):
            return v if v is not None and v is not False else default

        def key_ok(k):
            return isinstance(k, str) and re.fullmatch(r"[a-z][a-z0-9_]{0,15}", k) is not None
        for m in _values(orv(d.get("models"), [])):
            if not _id(m.get("id")):
                return False
            if not all(_safe(f) and not f.startswith("/") for f in _values(orv(m.get("files"), []))):
                return False
            if not _safe(orv(m.get("args"), "")):
                return False
            # Server arguments reach llama-server's command line: only the
            # flags halo accepts for `models flags extra=` may appear.
            margs = orv(m.get("args"), "")
            if margs and not S.valid_extra_flags(margs):
                return False
            for k, v in _entries(orv(m.get("parts"), {})):
                if not key_ok(k):
                    return False
                if not _safe(orv(v.get("repo"), "")):
                    return False
                f = orv(v.get("file"), "")
                if not (_safe(f) and not f.startswith("/")):
                    return False
        for k, v in _entries(orv(d.get("slots"), {})):
            if not key_ok(k) or not _id(orv(v.get("default"), "none")):
                return False
        for k, v in _entries(orv(d.get("overrides"), {})):
            if not _id(k):
                return False
            if not all(_safe(x if isinstance(x, str) else jsonfmt.compact(x)) for _k, x in _entries(v)):
                return False
            extra = orv(v.get("extra"), "")
            if extra and not (isinstance(extra, str) and S.valid_extra_flags(extra)):
                return False
        return True
    except (OSError, ValueError, AttributeError, TypeError):
        return False


LINE_OK = re.compile(r'^([A-Za-z_][A-Za-z0-9_]*)=("[A-Za-z0-9 ._:/+-]*"|[A-Za-z0-9._:/+-]*)$')


def profile_file_ok(h: Halo, path: str, kind: str) -> bool:
    """Every line is a plain assignment to a setting halo knows."""
    known = {k for k, *_ in config_keys(h)}
    try:
        with open(path) as fh:
            lines = fh.read().split("\n")
    except OSError:
        return False
    if lines and lines[-1] == "":
        lines.pop()
    for line in lines:
        if re.fullmatch(r"[ \t\n\r\f\v]*(#.*)?", line):
            continue
        m = LINE_OK.match(line)
        if not m:
            return False
        key = m.group(1)
        if kind == "config.env":
            if key not in known and not re.fullmatch(r"HALO_(QUANT|THINK)_[a-z][a-z0-9_]*", key):
                return False
        elif kind == "slots.conf":
            if not re.fullmatch(r"(SLOT|SPEC)_[a-z][a-z0-9_]*", key):
                return False
        else:
            return False
    return True


def read_meta(h: Halo, name: str) -> tuple[str, str]:
    try:
        with open(os.path.join(profile_dir(h), name, "meta.json")) as fh:
            m = jsonfmt.load(fh)
        created = m.get("created")
        note = m.get("note")
        return (jsonfmt.text(created) if created not in (None, False) else "0",
                jsonfmt.text(note) if note not in (None, False) else "")
    except (OSError, ValueError, AttributeError):
        return "0", ""


def profile_save(h: Halo, name: str, note: str) -> None:
    d = os.path.join(profile_dir(h), name)
    os.makedirs(d, exist_ok=True)
    for f in PROFILE_FILES:
        try:
            os.unlink(os.path.join(d, f))
        except OSError:
            pass
        src = os.path.join(h.config_dir, f)
        if not os.path.isfile(src):
            continue
        if f == "config.env":
            text = _read_text(src)
            if text is not None:
                with open(os.path.join(d, f), "w") as fh:
                    fh.write(drop_unprofiled(text)[0])
                continue
        shutil.copy(src, os.path.join(d, f))
    with open(os.path.join(d, "meta.json"), "w") as fh:
        fh.write(jsonfmt.pretty({"created": int(time.time()), "note": note, "halo": h.version}) + "\n")


def _json_obj(path: str) -> dict | None:
    """A JSON object file's contents; None when missing or not an object."""
    try:
        with open(path) as fh:
            d = jsonfmt.load(fh)
    except (OSError, ValueError):
        return None
    return d if isinstance(d, dict) else None


def resolved_changes(h: Halo, name: str) -> list[str]:
    """The models whose resolved entry the profile would change: loading
    merges the profile's entries into the current resolved.json."""
    prof = _json_obj(os.path.join(profile_dir(h), name, "resolved.json")) or {}
    cur = _json_obj(h.resolved_file) or {}
    return sorted(k for k, v in prof.items() if cur.get(k) != v)


def diff_text(h: Halo, name: str) -> str:
    out = ""
    with tempfile.TemporaryDirectory() as tmp:
        for f in PROFILE_FILES:
            if f == "resolved.json":
                continue
            cur = os.path.join(h.config_dir, f)
            prof = os.path.join(profile_dir(h), name, f)
            exists = os.path.exists(cur) or os.path.exists(prof)
            if f == "config.env":
                # HALO_LISTEN is neither saved nor loaded, so it is no difference.
                sides = []
                for side, p in (("cur", cur), ("prof", prof)):
                    text = _read_text(p)
                    q = os.path.join(tmp, side)
                    if text is not None:
                        with open(q, "w") as fh:
                            fh.write(drop_unprofiled(text)[0])
                    sides.append(q)
                cur, prof = sides
            try:
                r = subprocess.run(["diff", "-uN", "--label", "current/" + f, "--label", "%s/%s" % (name, f), cur,
                                    prof], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
                d = r.stdout.decode("utf-8", "replace").rstrip("\n")
            except OSError:
                d = ""
            if not exists:
                d = ""
            if d:
                out += d + "\n"
    changed = resolved_changes(h, name)
    if changed:
        out += "resolved.json: the profile has other files for %s\n" % ", ".join(changed)
    return out


def profile_diff(h: Halo, name: str) -> None:
    o = h.out
    out = diff_text(h, name)
    if h.json:
        o.line(jsonfmt.pretty({"name": name, "diff": out, "changes": out != ""}))
    elif not out:
        o.ok("profile '%s' matches the current setup" % name)
    else:
        o.write(out)


def profile_load(h: Halo, name: str) -> None:
    o = h.out
    pd = os.path.join(profile_dir(h), name)
    for f in ("config.env", "slots.conf"):
        p = os.path.join(pd, f)
        if os.path.isfile(p) and not profile_file_ok(h, p, f):
            raise o.die("profile '%s': %s sets something other than halo settings; not loading it" % (name, f))
    # Checked on every load, not only on import: the guard loads profiles
    # unattended, and a profile's files may have been edited since.
    p = os.path.join(pd, "models.user.json")
    if os.path.isfile(p) and not user_catalog_ok(p):
        raise o.die("profile '%s': models.user.json has ids, slots or values halo does not accept; not loading it"
                    % name)
    p = os.path.join(pd, "resolved.json")
    if os.path.isfile(p) and _json_obj(p) is None:
        raise o.die("profile '%s': resolved.json is not a JSON object; not loading it" % name)
    prof_cfg = _read_text(os.path.join(pd, "config.env"))
    if prof_cfg is not None and drop_unprofiled(prof_cfg)[1]:
        _listen_note(h, name)
    d = diff_text(h, name)
    if not d:
        o.ok("profile '%s' already matches" % name)
        return
    d = d.rstrip("\n")
    if not h.json:
        o.line(d)
    o.event("diff", {"diff": d})
    if not confirm(h, "Load profile '%s'? The current setup is saved first as an autosave-<date> profile." % name):
        o.note("kept")
        return
    auto = "autosave-" + time.strftime("%Y%m%d-%H%M%S")
    profile_save(h, auto, "before loading %s" % name)
    cur_cfg = _read_text(h.config_file)
    keep_lines = drop_unprofiled(cur_cfg)[1] if cur_cfg is not None else []
    for f in PROFILE_FILES:
        src = os.path.join(pd, f)
        dst = os.path.join(h.config_dir, f)
        if f == "config.env":
            # The profile's settings, with this machine's HALO_LISTEN kept.
            text = drop_unprofiled(prof_cfg)[0] if prof_cfg is not None else ""
            if keep_lines:
                if text and not text.endswith("\n"):
                    text += "\n"
                text += "".join(keep_lines)
                if not text.endswith("\n"):
                    text += "\n"
            if prof_cfg is not None or keep_lines:
                files.atomic_write(dst, text, prefix=".config.", mode=0o644)
            else:
                try:
                    os.unlink(dst)
                except OSError:
                    pass
        elif f == "resolved.json":
            # Merged: the profile's quants for its models; what is resolved
            # for every other model stays.
            prof = _json_obj(src)
            if prof is None:
                continue
            merged = _json_obj(dst) or {}
            merged.update(prof)
            files.atomic_write(dst, jsonfmt.pretty(merged) + "\n", prefix=".resolved.", mode=0o644)
        elif os.path.isfile(src):
            tmp = os.path.join(h.config_dir, ".%s.new" % f)
            shutil.copy(src, tmp)
            os.replace(tmp, dst)
        else:
            try:
                os.unlink(dst)
            except OSError:
                pass
    h.invalidate()
    regen_fresh(h)
    o.ok("loaded profile '%s' (previous setup saved as '%s')" % (name, auto))
    o.note("Run 'halo restart' to apply; 'halo models pull all' if it selects models you have not downloaded.")


def profile_import(h: Halo, path: str, as_name: str) -> None:
    o = h.out
    try:
        r = subprocess.run(["tar", "-tzf", path], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                           stderr=subprocess.DEVNULL)
    except OSError:
        raise o.die("%s is not a profile archive" % path) from None
    top = ""
    for member in r.stdout.decode("utf-8", "replace").splitlines():
        if member.endswith("/"):
            member = member[:-1]
        d = member.split("/", 1)[0]
        base = member.split("/", 1)[1] if "/" in member else member
        if not top:
            top = d
        if d != top:
            raise o.die("unexpected layout in %s" % path)
        if member == d:
            continue
        if base not in ("config.env", "slots.conf", "models.user.json", "resolved.json", "meta.json"):
            raise o.die("unexpected file in %s: %s" % (path, member))
    if r.returncode != 0:
        raise o.die("%s is not a profile archive" % path)
    if not valid_profile_name(top):
        raise o.die("unexpected profile name in %s" % path)
    v = subprocess.run(["tar", "-tvzf", path], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                       stderr=subprocess.DEVNULL).stdout.decode("utf-8", "replace")
    if any(re.match(r"^[lhcbp]", line) for line in v.splitlines()):
        raise o.die("%s contains links or special files" % path)
    as_name = as_name or top
    if not valid_profile_name(as_name):
        raise o.usage("not a valid profile name: %s" % as_name)
    dest = os.path.join(profile_dir(h), as_name)
    with tempfile.TemporaryDirectory() as tmp:
        if subprocess.run(["tar", "-xzf", path, "-C", tmp, "--no-same-owner", "--no-same-permissions"],
                          stdin=subprocess.DEVNULL).returncode != 0:
            raise o.die("could not unpack %s" % path)
        # Everything is checked before anything is replaced: a bad archive
        # leaves an existing profile of that name as it was.
        for f in ("config.env", "slots.conf", "models.user.json", "resolved.json", "meta.json"):
            p = os.path.join(tmp, top, f)
            if not os.path.isfile(p):
                continue
            if f in ("config.env", "slots.conf"):
                if not profile_file_ok(h, p, f):
                    raise o.die("%s in %s sets something other than halo settings" % (f, path))
            else:
                try:
                    with open(p) as fh:
                        doc = jsonfmt.load(fh)
                    if doc is None or doc is False:
                        raise ValueError
                except ValueError:
                    raise o.die("%s in %s is not valid JSON" % (f, path)) from None
                if f == "models.user.json" and not user_catalog_ok(p):
                    raise o.die("models.user.json in %s has ids, slots or values halo does not accept" % path)
                if f in ("resolved.json", "meta.json") and not isinstance(doc, dict):
                    raise o.die("%s in %s is not a JSON object" % (f, path))
        if os.path.isdir(dest) and not confirm(h, "Replace existing profile '%s'?" % as_name):
            o.note("kept")
            return
        # Unpacked beside the profile under a hidden name (never listed as a
        # profile), then swapped in.
        os.makedirs(profile_dir(h), exist_ok=True)
        new = os.path.join(profile_dir(h), ".%s.new" % as_name)
        old = os.path.join(profile_dir(h), ".%s.old" % as_name)
        for stale in (new, old):
            shutil.rmtree(stale, ignore_errors=True)
        os.makedirs(new)
        try:
            dropped = False
            for f in ("config.env", "slots.conf", "models.user.json", "resolved.json", "meta.json"):
                p = os.path.join(tmp, top, f)
                if not os.path.isfile(p):
                    continue
                q = os.path.join(new, f)
                if f == "config.env":
                    text, gone = drop_unprofiled(_read_text(p) or "")
                    dropped = dropped or bool(gone)
                    with open(q, "w") as fh:
                        fh.write(text)
                else:
                    shutil.copyfile(p, q)
                os.chmod(q, 0o644)
            if not os.path.isfile(os.path.join(new, "meta.json")):
                with open(os.path.join(new, "meta.json"), "w") as fh:
                    fh.write(jsonfmt.pretty({"created": int(time.time()),
                                             "note": "imported from %s" % os.path.basename(path)}) + "\n")
            if os.path.isdir(dest):
                os.rename(dest, old)
            os.rename(new, dest)
        except BaseException:
            shutil.rmtree(new, ignore_errors=True)
            if os.path.isdir(old) and not os.path.exists(dest):
                os.rename(old, dest)
            raise
        shutil.rmtree(old, ignore_errors=True)
    if dropped:
        _listen_note(h, as_name)
    o.ok("imported profile '%s'. Review it with: halo profile show %s" % (as_name, as_name))


def cmd_profile(h: Halo, args: list[str]) -> None:
    from .lock import with_lock
    o = h.out
    action = args[0] if args else "list"
    name = args[1] if len(args) > 1 else ""
    pdir = profile_dir(h)
    if action in ("save", "rm", "import"):
        with_lock(h, lambda: None)  # the lock first, as the dispatcher took it
    if action == "list":
        rows = []
        if os.path.isdir(pdir):
            for p in _sorted_like_glob([e.name for e in os.scandir(pdir) if e.is_dir() and not e.name.startswith(".")]):
                rows.append((p, *read_meta(h, p)))
        if h.json:
            def num(c):
                try:
                    return jsonfmt.loads(c)
                except ValueError:
                    return 0
            o.line(jsonfmt.pretty({"profiles": [{"name": n, "created": num(c), "note": t} for n, c, t in rows]}))
        elif not rows:
            o.note("no profiles yet. Save the current setup with: halo profile save <name>")
        else:
            for n, c, t in rows:
                try:
                    date = time.strftime("%Y-%m-%d %H:%M", time.localtime(int(float(c))))
                except (ValueError, OverflowError):
                    date = ""
                o.line("  %-24s %s  %s" % (n, date, t))
        return
    if action == "save":
        o.stream = True
        if not valid_profile_name(name):
            raise o.usage("usage: halo profile save <name> [--note TEXT]  (letters, digits, . _ -)")
        note = args[3] if len(args) > 2 and args[2] == "--note" and len(args) > 3 else ""
        if os.path.isdir(os.path.join(pdir, name)) and not confirm(h, "Overwrite profile '%s'?" % name):
            o.note("kept")
            return
        profile_save(h, name, note)
        o.ok("saved profile '%s'" % name)
        return
    exists = valid_profile_name(name) and os.path.isdir(os.path.join(pdir, name))
    if action in ("show", "diff"):
        if not exists:
            raise o.die("no profile named '%s'" % name)
        profile_diff(h, name)
        return
    if action == "load":
        o.stream = True
        if not exists:
            raise o.die("no profile named '%s'" % name)
        with_lock(h, profile_load, h, name)
        return
    if action == "rm":
        o.stream = True
        if not exists:
            raise o.die("no profile named '%s'" % name)
        if not confirm(h, "Delete profile '%s'?" % name):
            o.note("kept")
            return
        shutil.rmtree(os.path.join(pdir, name), ignore_errors=True)
        o.ok("deleted profile '%s'" % name)
        return
    if action == "export":
        o.stream = True
        f = args[2] if len(args) > 2 else ""
        if not exists:
            raise o.die("no profile named '%s'" % name)
        if not f:
            raise o.usage("usage: halo profile export <name> <file.tar.gz>")
        sys.stdout.flush()
        if subprocess.run(["tar", "-czf", f, "-C", pdir, name]).returncode != 0:
            raise o.die("could not write %s" % f)
        o.ok("exported '%s' to %s" % (name, f))
        if os.path.isfile(os.path.join(pdir, name, "models.user.json")):
            o.note("It includes your catalog additions; there are no secrets in a profile.")
        return
    if action == "import":
        o.stream = True
        if not os.path.isfile(name):
            raise o.usage("usage: halo profile import <file.tar.gz> [name]")
        profile_import(h, name, args[2] if len(args) > 2 else "")
        return
    raise o.usage("usage: halo profile [list|save <name> [--note T]|show <name>|load <name>|rm <name>|export <name> "
                  "<file>|import <file> [name]]")
