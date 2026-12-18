"""Weights on disk: models pull, rm, disk and clean, and the interactive
selection menu."""

from __future__ import annotations

import base64
import hashlib
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Iterator

from . import envfile, jsonfmt
from . import slots as S
from .context import Halo
from .modelcmds import apply_slot_choice, confirm, save_slots
from .output import json_str, read_answer
from .swapconfig import write_swap_config
from .views import hf_cli


def find_iter(top: str, files: bool = True, dirs: bool = False) -> Iterator[str]:
    """`find top -type f` in find's own order: directory order, descending
    into each subdirectory where it is met. Symlinks are not followed."""
    try:
        entries = list(os.scandir(top))
    except OSError:
        return
    for e in entries:
        try:
            is_dir = e.is_dir(follow_symlinks=False)
            is_file = e.is_file(follow_symlinks=False)
        except OSError:
            continue
        if is_file and files:
            yield e.path
        if is_dir:
            if dirs:
                yield e.path
            yield from find_iter(e.path, files, dirs)


def subdirs(top: str) -> list[str]:
    """`find top -mindepth 1 -maxdepth 1 -type d`"""
    try:
        return [e.path for e in os.scandir(top) if e.is_dir(follow_symlinks=False)]
    except OSError:
        return []


def du_b(path: str, follow: bool = False) -> int:
    """du -sb (or -sbL): what bash measured, measured the same way."""
    try:
        r = subprocess.run(["du", "-sbL" if follow else "-sb", path], stdin=subprocess.DEVNULL,
                           stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        return int(r.stdout.split("\t", 1)[0]) if r.stdout else 0
    except (OSError, ValueError):
        return 0


def df_row(path: str, *flags: str) -> list[str]:
    try:
        r = subprocess.run(["df", *flags, path], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                           stderr=subprocess.DEVNULL, text=True)
    except OSError:
        return []
    lines = r.stdout.splitlines()
    return lines[1].split() if len(lines) > 1 else []


# -- models disk -----------------------------------------------------------------------

def models_disk(h: Halo, args: list[str]) -> None:
    o = h.out
    if h.json:
        o.line(jsonfmt.pretty(models_disk_json(h)))
        return
    fmt = "  %-8s %-22s %-10s %-12s %s"
    o.line(fmt % ("SLOT", "MODEL", "SIZE", "QUANT", "FILES"))
    o.line(fmt % ("-------", "-----", "----", "-----", "-----"))
    total = 0
    for slot in h.slots:
        d = os.path.join(h.model_dir, slot)
        if not os.path.isdir(d):
            continue
        size = du_b(d)
        total += size
        nfiles = sum(1 for f in find_iter(d) if f.endswith(".gguf"))
        quant = S.resolved_get(h, S.selected_for_slot(h, slot), "quant") or "-"
        o.line(fmt % (slot, S.selected_for_slot(h, slot), S.human_gib(size), quant, nfiles))
    for orphan in subdirs(h.model_dir):
        if S.valid_slot(h, os.path.basename(orphan)):
            continue
        size = du_b(orphan)
        total += size
        o.line(fmt % (os.path.basename(orphan), "(not a slot)", S.human_gib(size), "-", "orphaned"))
    o.blank()
    o.line("  %-8s %-22s %s" % ("TOTAL", "", S.human_gib(total)))
    cache_dir = os.path.join(h.home, ".cache", "huggingface")
    if os.path.isdir(cache_dir):
        o.line("  %-8s %-22s %s   %sshared with other tools%s" % ("CACHE", ".cache/huggingface",
                                                             S.human_gib(du_b(cache_dir)), o.DIM, o.RESET))
    o.blank()
    row = df_row(h.model_dir, "-Ph")
    o.note("Free space: %s" % (("%s on %s" % (row[3], row[5])) if len(row) > 5 else ""))
    o.note("Remove a slot with:  halo models rm <slot>")
    o.note("Remove leftovers with:  halo models clean")


def models_disk_json(h: Halo) -> dict:
    dirs = []
    for slot in h.slots:
        d = os.path.join(h.model_dir, slot)
        if not os.path.isdir(d):
            continue
        sel = S.selected_for_slot(h, slot)
        dirs.append({"name": slot, "model": sel or None, "bytes": du_b(d),
                     "quant": S.resolved_get(h, sel, "quant") or None,
                     "files": sum(1 for f in find_iter(d) if f.endswith(".gguf")), "orphan": False})
    for orphan in subdirs(h.model_dir):
        if S.valid_slot(h, os.path.basename(orphan)):
            continue
        dirs.append({"name": os.path.basename(orphan), "model": None, "bytes": du_b(orphan), "quant": None,
                     "files": 0, "orphan": True})
    cache_dir = os.path.join(h.home, ".cache", "huggingface")
    cache = du_b(cache_dir) if os.path.isdir(cache_dir) else 0
    free = df_row(h.model_dir, "-PB1")
    mount = df_row(h.model_dir, "-P")
    return {"model_dir": h.model_dir, "dirs": dirs, "total": sum(d["bytes"] for d in dirs),
            "hf_cache": cache, "free_bytes": int(free[3]) if len(free) > 3 and free[3].isdigit() else 0,
            "mount": mount[5] if len(mount) > 5 else ""}


# -- models rm -------------------------------------------------------------------------

def models_rm(h: Halo, args: list[str]) -> None:
    o = h.out
    slot = ""
    dry = False
    for a in args:
        if a == "--dry-run":
            dry = True
        elif a.startswith("-"):
            raise o.usage("unknown option: %s  (try: halo help models rm)" % a)
        else:
            if slot:
                raise o.usage("usage: halo models rm <slot> [--dry-run] [--yes]")
            slot = a
    if not slot:
        raise o.usage("usage: halo models rm <slot> [--dry-run] [--yes]")
    S.require_slot(h, slot)
    d = os.path.join(h.model_dir, slot)
    if not os.path.isdir(d):
        p = S.slot_model_path(h, slot)
        if p:
            raise o.die("%s is served from %s; remove those weights with: halo models rm %s"
                        % (slot, S.slot_dir_of(h, p), S.slot_dir_of(h, p)))
        raise o.die("nothing downloaded for slot '%s'" % slot)
    sharers = []
    for s in S.active_slots(h):
        if s == slot:
            continue
        p = S.slot_model_path(h, s)
        if p and S.slot_dir_of(h, p) == slot:
            sharers.append(s)
    size = du_b(d)
    sh = "".join(" " + s for s in sharers)
    if dry:
        o.note("would remove %s (%s)" % (d, S.human_gib(size)))
        if sharers:
            o.warn("also used by:%s - they would be unavailable until the next pull" % sh)
        o.note("Dry run; nothing removed.")
        o.event("plan", {"path": d, "bytes": size, "strands": sharers})
        return
    if not confirm(h, "Delete %s (%s)%s?" % (d, S.human_gib(size), (", also used by" + sh) if sharers else "")):
        o.note("kept")
        return
    errors: list[str] = []
    if os.path.islink(d):
        try:
            os.unlink(d)  # rm -rf removes a link, not what it points to
        except OSError as e:
            errors.append("%s: %s" % (d, e.strerror or e))
    else:
        def failed(_fn, path, exc):
            errors.append("%s: %s" % (path, getattr(exc, "strerror", None) or exc))
        shutil.rmtree(d, onexc=failed)
    h.invalidate()
    if errors or os.path.lexists(d):
        write_swap_config(h)
        raise o.die("could not remove all of %s%s" % (d, (" (%s)" % errors[0]) if errors else ""))
    o.ok("removed weights for %s" % slot)
    if sharers:
        o.warn("also used by:%s - they are unavailable until the next pull" % sh)
    write_swap_config(h)


# -- models clean ----------------------------------------------------------------------

def resolved_keep_list(h: Halo, mid: str, with_parts: bool) -> list[str]:
    e = h.resolved_entry(mid)
    out = [jsonfmt.text(f) for f in (e.get("files") or []) if f is not None] if isinstance(e.get("files"), list) else []
    if with_parts and isinstance(e.get("parts"), list):
        for p in e["parts"]:
            f = p.get("file") if isinstance(p, dict) else None
            if f not in (None, False):
                out.append(jsonfmt.text(f))
    return out


def _entry_files(e: dict) -> list[str]:
    """Every file a resolved entry names: weights, parts and the MTP head."""
    out = [f for f in (e.get("files") or []) if isinstance(f, str) and f] if isinstance(e.get("files"), list) else []
    for p in e.get("parts") or [] if isinstance(e.get("parts"), list) else []:
        f = p.get("file") if isinstance(p, dict) else None
        if isinstance(f, str) and f:
            out.append(f)
    if isinstance(e.get("mtp_file"), str) and e["mtp_file"]:
        out.append(e["mtp_file"])
    return out


def _json_file(path: str):
    return jsonfmt.load_file(path)


def protected_profiles(h: Halo) -> list[str]:
    """The saved profiles whose weights clean keeps: every profile you saved
    or imported, and whatever HALO_PROFILE_ON_AC/_ON_BATTERY name (autosaves
    taken before a load are kept only when one of those names them)."""
    pdir = os.path.join(h.config_dir, "profiles")
    try:
        names = sorted(e.name for e in os.scandir(pdir) if e.is_dir() and not e.name.startswith("."))
    except OSError:
        return []
    named = {h.var("HALO_PROFILE_ON_AC"), h.var("HALO_PROFILE_ON_BATTERY")}
    return [n for n in names if not n.startswith("autosave-") or n in named]


def profile_keeps(h: Halo) -> tuple[dict[str, set[str]], dict[str, list[str]], set[str]]:
    """What saved profiles need on disk, from each profile's slots.conf,
    models.user.json and resolved.json: file names (and relative paths) ->
    the profiles needing them; slot directories -> profiles that select a
    model there without a resolved file list (so nothing in them can be told
    apart); and the slot names profiles define."""
    from .context import merge_catalog
    names: dict[str, set[str]] = {}
    unknown: dict[str, list[str]] = {}
    slot_names: set[str] = set()
    base = _json_file(h.catalog_file)
    if not isinstance(base, dict):
        base = {}
    cur_res = h.resolved if isinstance(h.resolved, dict) else {}
    for prof in protected_profiles(h):
        pd = os.path.join(h.config_dir, "profiles", prof)
        user = _json_file(os.path.join(pd, "models.user.json"))
        try:
            cat = merge_catalog(base, user) if isinstance(user, dict) else base
        except (AttributeError, TypeError):
            cat = base
        slots = cat.get("slots") if isinstance(cat.get("slots"), dict) else {}
        models = {m.get("id"): m for m in cat.get("models") or [] if isinstance(m, dict)}
        conf = dict(envfile.read(os.path.join(pd, "slots.conf")))
        order = list(slots) + [k[5:] for k in conf if k.startswith("SLOT_") and k[5:] not in slots]
        slot_names.update(order)
        res = _json_file(os.path.join(pd, "resolved.json"))
        res = res if isinstance(res, dict) else {}
        owner: dict[str, str] = {}
        wanted: list[tuple[str, str]] = []
        for slot in order:
            d = slots.get(slot) if isinstance(slots.get(slot), dict) else {}
            sel = conf.get("SLOT_" + slot) or (d.get("default") if isinstance(d.get("default"), str) else "")
            if S.is_none(sel):
                continue
            owner.setdefault(sel, slot)
            wanted.append((sel, owner[sel]))
            spec = conf.get("SPEC_" + slot, "")
            drafter = spec[len("draft:"):] if spec.startswith("draft:") else ""
            m = models.get(sel) or {}
            if not drafter and isinstance(m.get("drafter"), str) and m["drafter"] in models:
                drafter = m["drafter"]
            if drafter:
                wanted.append((drafter, ""))
        for mid, slot in wanted:
            e = res.get(mid) if isinstance(res.get(mid), dict) else cur_res.get(mid)
            fl = _entry_files(e) if isinstance(e, dict) else []
            if not fl:
                if slot:
                    unknown.setdefault(slot, [])
                    if prof not in unknown[slot]:
                        unknown[slot].append(prof)
                continue
            for f in fl:
                names.setdefault(f, set()).add(prof)
                names.setdefault(os.path.basename(f), set()).add(prof)
    return names, unknown, slot_names


def _walk_all(top: str) -> Iterator[str]:
    """Every file and symlink under top (links are not followed)."""
    try:
        entries = list(os.scandir(top))
    except OSError:
        return
    for e in entries:
        try:
            if e.is_dir(follow_symlinks=False):
                yield from _walk_all(e.path)
            else:
                yield e.path
        except OSError:
            continue


def _emptied_dirs(h: Halo, doomed: list[str]) -> list[str]:
    """The folders that removing `doomed` leaves empty (only parents of what
    is removed, never the models folder itself), deepest first."""
    gone = set(doomed)
    memo: dict[str, bool] = {}

    def empties(d: str) -> bool:
        if d in memo:
            return memo[d]
        ok = True
        try:
            for e in os.scandir(d):
                if e.path in gone:
                    continue
                if e.is_dir(follow_symlinks=False) and empties(e.path):
                    continue
                ok = False
                break
        except OSError:
            ok = False
        memo[d] = ok
        return ok

    cands: set[str] = set()
    for f in doomed:
        p = os.path.dirname(f)
        while p.startswith(h.model_dir + "/"):
            cands.add(p)
            p = os.path.dirname(p)
    return sorted((c for c in cands if c not in gone and empties(c)), key=lambda c: (-c.count("/"), c))


def models_clean(h: Halo, args: list[str]) -> None:
    o = h.out
    dry = False
    for a in args:
        if a == "--dry-run":
            dry = True
        else:
            raise o.usage("unknown option: %s  (try: halo help models clean)" % a)
    doc = dry and h.json
    if not doc:
        o.say("Looking for weights no longer in use")
    doomed: list[str] = []
    skipped: list[str] = []
    keep_in: dict[str, list[str]] = {}
    served_in: dict[str, str] = {}
    seen: set[str] = set()
    active = S.active_slots(h)
    for slot in active:
        sel = S.selected_for_slot(h, slot)
        if sel in seen:
            continue
        seen.add(sel)
        p = S.slot_model_path(h, slot)
        if not p:
            continue
        sd = S.slot_dir_of(h, p)
        served_in[sel] = sd
        keep_in.setdefault(sd, []).extend(resolved_keep_list(h, sel, True))
    for slot in active:
        mid = S.slot_draft(h, slot)
        if mid:
            keep_in.setdefault(S.owner_slot(h, slot), []).extend(resolved_keep_list(h, mid, False))
    # Saved profiles: their weights stay, wherever they are, unless the
    # current setup already serves that model (any copy serves a profile).
    prof_names, prof_unknown, _prof_slots = profile_keeps(h)
    served_names: set[str] = set()
    for sel in served_in:
        for f in resolved_keep_list(h, sel, True):
            served_names.update((f, os.path.basename(f)))
    kept_for: list[tuple[str, list[str]]] = []
    left: list[str] = []

    def rel(f: str) -> str:
        return f[len(h.model_dir) + 1:] if f.startswith(h.model_dir + "/") else f

    def for_profiles(f: str, base: str) -> list[str] | None:
        for k in (base, os.path.basename(f)):
            if k in prof_names and k not in served_names:
                return sorted(prof_names[k])
        return None

    for slot in h.slots:
        d = os.path.join(h.model_dir, slot)
        if not os.path.isdir(d):
            continue
        sel = S.selected_for_slot(h, slot)
        own = [f for f in resolved_keep_list(h, sel, True) if f]
        if not own:
            skipped.append(slot)
            if not doc:
                o.note("%s: no resolved file list, skipping (run 'halo models refresh')" % slot)
            continue
        if S.slot_model_path(h, slot) is None:
            # resolved.json names files that are not (all) here yet, after a
            # refresh or a profile load: what is here may be what the router
            # serves right now.
            skipped.append(slot)
            if not doc:
                o.note("%s: %s's resolved files are not all downloaded; keeping what is there "
                       "(run 'halo models pull %s' first)" % (slot, sel, slot))
            continue
        if slot in prof_unknown:
            skipped.append(slot)
            if not doc:
                o.note("%s: profile %s selects a model here with no resolved file list; skipping"
                       % (slot, ", ".join(prof_unknown[slot])))
            continue
        keep = list(keep_in.get(slot, []))
        if not served_in.get(sel) or served_in[sel] == slot:
            keep += own
        keep_set = set(keep)
        for f in find_iter(d):
            if not f.endswith(".gguf"):
                continue
            base = f[len(d) + 1:] if f.startswith(d + "/") else f
            if base not in keep_set and os.path.basename(f) not in keep_set:
                profs = for_profiles(f, base)
                if profs:
                    kept_for.append((f, profs))
                else:
                    doomed.append(f)
    # Folders of slots that no longer exist: their weights go, unless a
    # profile uses them; halo's download records go with them; anything
    # else in there is yours, and is left alone.
    for d in subdirs(h.model_dir):
        name = os.path.basename(d)
        if S.valid_slot(h, name):
            continue
        if name in prof_unknown:
            skipped.append(name)
            if not doc:
                o.note("%s: profile %s selects a model here with no resolved file list; skipping"
                       % (name, ", ".join(prof_unknown[name])))
            continue
        meta = os.path.join(d, ".cache")
        if os.path.isdir(meta) and not os.path.islink(meta):
            doomed.append(meta)
        for f in _walk_all(d):
            if f.startswith(meta + "/"):
                continue
            if f.endswith(".gguf"):
                base = f[len(d) + 1:]
                profs = for_profiles(f, base)
                if profs:
                    kept_for.append((f, profs))
                else:
                    doomed.append(f)
            else:
                left.append(f)
    empty = _emptied_dirs(h, doomed)

    def report_kept() -> None:
        for f, profs in kept_for:
            o.note("kept for profile %s: %s" % (", ".join(profs), rel(f)))
        for f in left:
            o.note("left alone (not model weights): %s" % rel(f))

    if doc:
        rows = [{"bytes": du_b(f), "path": rel(f)} for f in doomed]
        o.line(jsonfmt.pretty({"model_dir": h.model_dir, "doomed": rows, "freed": sum(r["bytes"] for r in rows),
                               "skipped": [s for s in skipped if s],
                               "empty_dirs": [rel(d) + "/" for d in empty],
                               "kept_for_profiles": [{"path": rel(f), "profiles": p} for f, p in kept_for],
                               "left": [rel(f) for f in left]}))
        return
    report_kept()
    if not doomed:
        o.ok("nothing to clean")
        return
    freed = 0
    sizes: dict[str, int] = {}
    for f in doomed:
        size = sizes[f] = du_b(f)
        freed += size
        if h.json:
            o.event("doomed", {"path": rel(f), "bytes": size})
        else:
            o.line("  %-10s %s" % (S.human_gib(size), rel(f)))
    if empty:
        if h.json:
            o.event("empty_dirs", {"paths": [rel(d) + "/" for d in empty]})
        else:
            o.note("and the folders this leaves empty: %s" % " ".join(rel(d) + "/" for d in empty))
    o.blank()
    if dry or not h.yes:
        o.note("Would free %s" % S.human_gib(freed))
    if dry:
        o.note("Dry run; nothing removed.")
        return
    if not confirm(h, "Remove these?"):
        o.note("kept")
        return
    failed: list[str] = []
    for f in doomed:
        if not f.startswith(h.model_dir + "/"):
            o.warn("refusing to remove %s" % f)
            continue
        try:
            if os.path.isdir(f) and not os.path.islink(f):
                shutil.rmtree(f)
            else:
                os.unlink(f)
        except FileNotFoundError:
            pass
        except OSError as e:
            failed.append(f)
            freed -= sizes.get(f, 0)
            o.warn("could not remove %s: %s" % (rel(f), e.strerror or e))
    # Only the folders emptied above, as listed; nothing else is touched.
    for d in empty:
        try:
            os.rmdir(d)
        except OSError:
            pass
    h.invalidate()
    o.ok("freed %s" % S.human_gib(max(0, freed)))
    write_swap_config(h)
    if failed:
        raise o.die("could not remove %d of %d path(s)" % (len(failed), len(doomed)))


# -- models pull -----------------------------------------------------------------------

class Pull:
    def __init__(self) -> None:
        self.failed = 0
        self.pending_kib = 0
        self.reserved_kib: dict[str, int] = {}


def hf_partial_key(name: str) -> str:
    """The prefix huggingface_hub gives a partial download of the file name
    (its _short_hash of "<name>.metadata"): urlsafe base64 of the SHA-1."""
    return base64.urlsafe_b64encode(hashlib.sha1((name + ".metadata").encode()).digest()).decode()


def partials(target: str, names: list[str]) -> dict[str, list[str]]:
    """hf's partial downloads of each file in names under target, by name.
    hf names one <dir>/<hf_partial_key(name)>.<etag>.<id>.incomplete (older
    hf: <dir>/<key>.<etag>.incomplete, or <its path>.<etag>.incomplete).
    Another quant's leftovers in the same slot are not listed."""
    cache = os.path.join(target, ".cache", "huggingface", "download")
    found: dict[str, list[str]] = {}
    if not names or not os.path.isdir(cache):
        return found
    prefixes = [(f, p) for f in names for p in (
        os.path.join(cache, f) + ".",
        os.path.join(cache, os.path.dirname(f), hf_partial_key(os.path.basename(f))) + ".")]
    for x in find_iter(cache):
        if not x.endswith(".incomplete"):
            continue
        for f, p in prefixes:
            if x.startswith(p):
                found.setdefault(f, []).append(x)
                break
    return found


def copy_partials(target: str, names: list[str]) -> list[str]:
    """hf 2.x's partial copies out of its hub cache, <dir>/<32 hex>.incomplete
    in the folder of each name: random, so never picked up again and dead
    whichever file they were for, once nobody writes them."""
    cache = os.path.join(target, ".cache", "huggingface", "download")
    found: list[str] = []
    for d in dict.fromkeys(os.path.join(cache, os.path.dirname(f)) for f in names):
        try:
            entries = os.listdir(d)
        except OSError:
            continue
        found += [os.path.join(d, x) for x in entries if re.fullmatch(r"[0-9a-f]{32}\.incomplete", x)]
    return found


def hf_unique_partials(h: Halo, cli: str) -> bool:
    """Whether cli is halo's own hf at huggingface_hub 2.0 or newer, which
    never resumes a partial of any name. An hf from PATH is of unknown age."""
    from .setup import hf_venv_version, version_key
    venv = os.path.join(h.data_dir, "venv")
    if not cli or not os.path.realpath(cli).startswith(os.path.realpath(venv) + os.sep):
        return False
    v = hf_venv_version(h)
    return bool(v) and version_key(v) >= version_key("2.0")


def dead_partial(path: str, name: str, any_name: bool = False) -> bool:
    """A partial no hf will pick up again: since huggingface_hub 2.0 each
    attempt writes <key>.<etag>.<8 hex>.incomplete under a name of its own,
    opened empty, and deletes it when the attempt fails, so one is left only
    by a killed download. Older names (<key>.<etag>.incomplete, or by path)
    are appended to by hf 1.x: dead only when any_name says hf 2.0+ runs."""
    if any_name:
        return True
    base = os.path.basename(path)
    key = hf_partial_key(os.path.basename(name)) + "."
    if not base.startswith(key):
        return False
    rest = base[len(key):].split(".")
    return (len(rest) == 3 and len(rest[1]) == 8
            and all(c in "0123456789abcdef" for c in rest[1]))


def _size(p: str) -> int:
    try:
        return os.lstat(p).st_size
    except OSError:
        return 0


def _mtime(p: str) -> float:
    try:
        return os.lstat(p).st_mtime
    except OSError:
        return 0.0


def model_names(h: Halo, mid: str) -> list[str]:
    return list(dict.fromkeys(S.resolved_files(h, mid) + [f for _r, _p, f in S.resolved_parts(h, mid) if f]))


def bytes_present(h: Halo, mid: str, target: str, resumable: bool = False) -> int:
    """What of a model is already in target: its finished files, and with
    resumable (an hf that may resume, see hf_unique_partials) the largest
    partial of each unfinished file that is not dead. hf 2.0+ resumes none."""
    have = 0
    names = model_names(h, mid)
    for f in names:
        p = os.path.join(target, f)
        try:
            if os.path.isfile(p):
                have += os.path.getsize(p)
        except OSError:
            pass
    if resumable:
        for f, ps in partials(target, names).items():
            live = [_size(p) for p in ps if not dead_partial(p, f)]
            if live and not os.path.isfile(os.path.join(target, f)):
                have += max(live)
    return have


def open_files() -> dict[str, int]:
    """Every file a process here holds open, by path, with that process's
    pid, read from the
    /proc/*/fd links (readlink only: a stat could hang on a dead network
    mount); empty when /proc cannot be read. A process in another mount
    namespace may see another path: drop_dead_partials also watches for
    change."""
    held: dict[str, int] = {}
    try:
        pids = [d for d in os.listdir("/proc") if d.isdigit()]
    except OSError:
        return held
    for pid in pids:
        fd_dir = os.path.join("/proc", pid, "fd")
        try:
            fds = os.listdir(fd_dir)
        except OSError:
            continue
        for fd in fds:
            try:
                held[os.readlink(os.path.join(fd_dir, fd))] = int(pid)
            except OSError:
                pass
    return held


def folder_now(d: str) -> float:
    """The time by d's own filesystem: the mtime of a file just made there
    (a network share's clock may differ from ours). Ours if that fails."""
    probe = os.path.join(d, ".halo-now-%d" % os.getpid())
    try:
        with open(probe, "w"):
            pass
        try:
            return os.stat(probe).st_mtime
        finally:
            os.unlink(probe)
    except OSError:
        return time.time()


def drop_dead_partials(target: str, names: list[str], any_name: bool = False, quiet_s: float = 600,
                       succeeded: bool = False) -> int:
    """Remove the partials of files in names that no hf will resume (see
    dead_partial, copy_partials), so a killed download's leftovers do not
    take the room the next one needs. Run before downloading, under halo's
    lock. A partial a process here holds open is kept (an hf can outlive a
    killed halo), and so is one written to in the last quiet_s seconds by
    the folder's own clock: a writer this host cannot see (another user, a
    container, another machine of a shared folder) may be stalled, and a
    network share's cached attributes lag. After a download succeeded
    (succeeded), a partial of a file now in place goes however recent;
    before one, that file may be an older revision. Returns bytes freed."""
    found = partials(target, names)
    finished = [p for f, ps in found.items() for p in ps
                if succeeded and os.path.isfile(os.path.join(target, f))]
    doomed = [p for f, ps in found.items() for p in ps
              if p not in finished and dead_partial(p, f, any_name)] + copy_partials(target, names)
    if not doomed and not finished:
        return 0
    held = open_files()
    cache = os.path.join(target, ".cache", "huggingface", "download")
    old = folder_now(cache) - quiet_s
    freed = 0
    for p in finished + doomed:
        if os.path.realpath(p) in held or (p not in finished and _mtime(p) > old):
            continue
        n = _size(p)
        try:
            os.unlink(p)
            freed += n
        except OSError:
            pass
    return freed


def check_disk_space(h: Halo, mid: str, st: Pull, target: str = "", resumable: bool = False) -> bool:
    o = h.out
    need_t = S.resolved_get(h, mid, "bytes") or "0"
    try:
        need = int(need_t)
    except ValueError:
        return True
    if target:
        need -= bytes_present(h, mid, target, resumable)
    if need <= 0:
        return True
    row = df_row(h.model_dir, "-Pk")
    try:
        free_kib = int(row[3])
    except (IndexError, ValueError):
        free_kib = 0
    need_kib = need // 1024
    margin_kib = 5 * 1024 * 1024
    if free_kib - st.pending_kib - need_kib < margin_kib:
        o.bad("not enough disk space for %s" % mid)
        o.note("download  %s" % S.human_gib(need))
        if st.pending_kib > 0:
            o.note("already queued this run  %.1fG" % (st.pending_kib / 1048576))
        mount = df_row(h.model_dir, "-Ph")
        o.note("free now  %.1fG on %s" % (free_kib / 1048576, mount[5] if len(mount) > 5 else ""))
        o.note("would leave under 5 GiB free, which risks wedging the filesystem")
        o.note("Free space, or pick a smaller quant: HALO_QUANT_BUDGET_GIB=20 halo models refresh")
        return False
    st.pending_kib += need_kib
    st.reserved_kib[mid] = need_kib
    return True


def model_complete_in(h: Halo, d: str, mid: str) -> bool:
    if not os.path.isdir(d):
        return False
    n = 0
    for f in S.resolved_files(h, mid):
        n += 1
        if not os.path.isfile(os.path.join(d, f)) and S.first_named(d, os.path.basename(f)) is None:
            return False
    return n > 0 and S.parts_complete_in(h, d, mid)


def progress_sampler(h: Halo, slot: str, mid: str, d: str, total: int, stop: threading.Event) -> None:
    files = S.resolved_files(h, mid)

    def stamp(p: str) -> tuple[int, float]:
        return _size(p), _mtime(p)
    # Leftovers present at the start, as they were: not this download's
    # unless they change. (No clock comparison: a network share's may differ.)
    before = {p: stamp(p) for ps in partials(d, files).values() for p in ps}
    while not stop.wait(2):
        have = 0
        for f in files:
            p = os.path.join(d, f)
            if os.path.isfile(p):
                try:
                    have += os.path.getsize(p)
                except OSError:
                    pass
        # Only partials this download writes: a leftover is not progress.
        for f, ps in partials(d, files).items():
            live = [p for p in ps if before.get(p) != stamp(p)]
            if live and not os.path.isfile(os.path.join(d, f)):
                have += _size(max(live, key=_mtime))
        sys.stdout.write('{"ev":"progress","slot":%s,"model":%s,"done":%d,"total":%d}\n'
                         % (json_str(slot), json_str(mid), have, total))
        sys.stdout.flush()


def partial_stamps(d: str, names: list[str]) -> dict[str, tuple[int, float]]:
    """The partials of names under d (see partials, copy_partials) with
    their size and mtime."""
    found = [x for ps in partials(d, names).values() for x in ps] + copy_partials(d, names)
    return {x: (_size(x), _mtime(x)) for x in found}


def drop_written(d: str, names: list[str], before: dict[str, tuple[int, float]], any_name: bool) -> None:
    """After halo's own hf has exited: remove the partials of names it wrote
    (new or changed since before) that no hf resumes (see dead_partial;
    any_name as for drop_dead_partials), unless another process holds one
    open."""
    try:
        held = open_files()
        by_name = partials(d, names)
        dead = {x for f, ps in by_name.items() for x in ps if dead_partial(x, f, any_name)}
        # A hub-cache copy is not tied to a name: only one that appeared now.
        dead.update(x for x in copy_partials(d, names) if x not in before)
        for x, st in partial_stamps(d, names).items():
            if x in dead and before.get(x) != st and os.path.realpath(x) not in held:
                try:
                    os.unlink(x)
                except OSError:
                    pass
    except Exception:
        pass  # never mask the interruption being raised


def writer_of(target: str, names: list[str]) -> int:
    """The pid of a process here that holds a partial of names open (an hf
    that outlived a killed halo), or 0."""
    found = [x for ps in partials(target, names).values() for x in ps] + copy_partials(target, names)
    if not found:
        return 0
    held = open_files()
    for x in found:
        pid = held.get(os.path.realpath(x))
        if pid:
            return pid
    return 0


def hf_download(h: Halo, cli: str, repo: str, includes: list[str], d: str, any_name: bool = False) -> int:
    argv = [cli, "download", repo]
    for f in includes:
        argv += ["--include", f]
    argv += ["--local-dir", d]
    env = dict(os.environ)
    kw = {}
    if h.json:
        env["HF_HUB_DISABLE_PROGRESS_BARS"] = "1"
        kw["stdout"] = sys.stderr.fileno()
    if cli in ("hf", "huggingface-cli"):
        argv[0] = shutil.which(cli, path=h.environ.get("PATH")) or cli
    sys.stdout.flush()
    before = partial_stamps(d, includes)
    try:
        p = subprocess.Popen(argv, env=env, **kw)
    except OSError:
        return 127
    try:
        rc = p.wait()
        if rc != 0:
            # hf failed or was killed (OOM killer, a crash): its partials
            # resume no more than an interrupted one's.
            drop_written(d, includes, before, any_name)
        return rc
    except BaseException:
        # Interrupted. Finished files stay; hf's partial does not resume
        # (hf 2.0+), and hf does not reliably remove it, so once hf is gone
        # the partials it wrote go too, or a retry would lack their room.
        p.terminate()
        try:
            p.wait(timeout=10)
        except subprocess.TimeoutExpired:
            p.kill()
            try:
                p.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass  # stuck in the kernel (a dead network mount): leave it
        if p.poll() is not None:
            drop_written(d, includes, before, any_name)
        raise


def models_pull(h: Halo, args: list[str]) -> None:
    from .hubcmds import models_refresh, resolve_model_id
    o = h.out
    if not args:
        raise o.usage("usage: halo models pull <slot...|all>")
    os.makedirs(h.model_dir, exist_ok=True)
    targets = S.active_slots(h) if args[0] == "all" else list(args)
    for t in targets:
        S.require_slot(h, t)
    cli = hf_cli(h)
    if not cli:
        raise o.die("Hugging Face CLI not found. Run: halo setup --with-hf")
    uniq = hf_unique_partials(h, cli)
    st = Pull()
    need_refresh = []
    seen: set[str] = set()
    for slot in targets:
        sel = S.selected_for_slot(h, slot)
        if S.is_none(sel) or sel in seen:
            continue
        seen.add(sel)
        if S.resolved_get(h, sel, "quant") is None:
            need_refresh.append(slot)
    if need_refresh:
        o.warn("resolving quants for: %s" % " ".join(need_refresh))
        models_refresh(h, need_refresh)
    pulled_by: dict[str, str] = {}
    for slot in targets:
        sel = S.selected_for_slot(h, slot)
        if S.is_none(sel):
            o.note("skipping %s (nothing selected)" % slot)
            continue
        if pulled_by.get(sel):
            o.note("%s shares %s with %s" % (slot, sel, pulled_by[sel]))
            continue
        pulled_by[sel] = slot
        owner = S.owner_slot(h, slot)
        have = ""
        for d in h.slots:
            if d == owner:
                continue
            if model_complete_in(h, os.path.join(h.model_dir, d), sel):
                have = d
                break
        if have:
            for d in dict.fromkeys((have, owner)):
                drop_dead_partials(os.path.join(h.model_dir, d), model_names(h, sel), uniq)
            o.ok("%s: %s already complete in %s/%s" % (slot, sel, h.model_dir, have))
            continue
        repo = S.model_field(h, sel, "repo") or ""
        if not repo or repo == "null":
            o.note("skipping %s (no repo)" % slot)
            continue
        includes = S.resolved_files(h, sel)
        if not includes:
            o.bad("%s: no files resolved for %s; try 'halo models refresh %s'" % (slot, sel, slot))
            st.failed += 1
            continue
        drop_dead_partials(os.path.join(h.model_dir, owner), model_names(h, sel), uniq)
        pid = writer_of(os.path.join(h.model_dir, owner), model_names(h, sel))
        if pid:
            o.bad("%s: another download of %s is still writing (pid %d); wait for it or stop it" % (slot, sel, pid))
            st.failed += 1
            continue
        if not check_disk_space(h, sel, st, os.path.join(h.model_dir, owner), not uniq):
            st.failed += 1
            continue
        o.say("Downloading %s = %s  (%s, %d file(s))" % (slot, sel, S.resolved_get(h, sel, "quant") or "?", len(includes)))
        o.note(repo)
        if owner != slot:
            o.note("stored with slot %s, which also uses it" % owner)
        total_t = S.resolved_get(h, sel, "bytes") or "0"
        total = int(total_t) if total_t.isdigit() else 0
        target = os.path.join(h.model_dir, owner)
        o.event("download_start", {"slot": slot, "model": sel, "repo": repo, "dir": target, "bytes": total,
                                   "files": len(includes)})
        stop = threading.Event()
        sampler = None
        if h.json:
            sampler = threading.Thread(target=progress_sampler, args=(h, slot, sel, target, total, stop), daemon=True)
            sampler.start()
        try:
            rc = hf_download(h, cli, repo, includes, target, uniq)
        finally:
            # Progress covers the main download only, as before.
            stop.set()
            if sampler is not None:
                sampler.join()
        if rc == 0:
            prepos: list[str] = []
            for _r, prepo, _f in S.resolved_parts(h, sel):
                if prepo not in prepos:
                    prepos.append(prepo)
            for prepo in prepos:
                if not prepo:
                    continue
                pinc = [f for _r, pr, f in S.resolved_parts(h, sel) if pr == prepo]
                o.note("parts from %s" % prepo)
                r2 = hf_download(h, cli, prepo, pinc, target, uniq)
                if r2 != 0:
                    rc = r2
        o.event("download_end", {"slot": slot, "model": sel, "rc": rc})
        if rc == 0:
            drop_dead_partials(target, model_names(h, sel), uniq, succeeded=True)
        h.invalidate()
        if rc != 0:
            o.bad("%s: download exited with code %d" % (slot, rc))
            o.note("Re-run 'halo models pull %s' to resume." % slot)
            st.failed += 1
            st.pending_kib = max(0, st.pending_kib - st.reserved_kib.pop(sel, 0))
        if S.slot_model_path(h, slot) is not None:
            o.ok("%s ready" % slot)
        else:
            o.bad("%s: no .gguf landed on disk" % slot)
            if rc == 0:
                st.failed += 1
    # Draft models, beside their owner's weights.
    done_dir: set[tuple[str, str]] = set()
    for slot in targets:
        mid = S.slot_draft(h, slot)
        if not mid:
            continue
        dd = S.draft_dir(h, slot)
        if (dd, mid) in done_dir:
            continue
        done_dir.add((dd, mid))
        if S.resolved_get(h, mid, "quant") is None and not resolve_model_id(h, mid, 16, "Q8_0"):
            continue
        drop_dead_partials(dd, model_names(h, mid), uniq)
        if model_complete_in(h, dd, mid):
            o.ok("%s: draft %s already downloaded" % (slot, mid))
            continue
        inc = S.resolved_files(h, mid)
        pid = writer_of(dd, model_names(h, mid))
        if pid:
            o.bad("%s: another download of draft %s is still writing (pid %d); wait for it or stop it" % (slot, mid, pid))
            st.failed += 1
            continue
        if not check_disk_space(h, mid, st, dd, not uniq):
            st.failed += 1
            continue
        o.say("Downloading draft %s for %s" % (mid, slot))
        os.makedirs(dd, exist_ok=True)
        if hf_download(h, cli, S.model_field(h, mid, "repo") or "", inc, dd, uniq) != 0:
            o.bad("draft download failed; re-run to resume")
            st.failed += 1
            continue
        drop_dead_partials(dd, model_names(h, mid), uniq, succeeded=True)
        h.invalidate()
        o.ok("%s: draft %s ready" % (slot, mid))
    write_swap_config(h)
    S.warn_missing_servers(h, targets)
    if st.failed:
        raise o.die("%d download(s) did not complete" % st.failed)


# -- interactive models select -----------------------------------------------------------

def model_summary(h: Halo, mid: str) -> str:
    f = S.model_field
    total = f(h, mid, "params_total") or "?"
    active = f(h, mid, "params_active") or "?"
    speed = f(h, mid, "measured_ts") or ""
    score = f(h, mid, "swebench") or ""
    fork = f(h, mid, "needs_fork") or "false"
    note = f(h, mid, "note") or ""
    if mid == "none" or mid.startswith("none-"):
        return note
    if total in ("0", "?"):
        extra = "size unknown"
    elif total == active:
        extra = "%sB dense" % total
    else:
        extra = "%sB-A%sB" % (total, active)
    if speed:
        extra += ", ~%s t/s" % speed
    extra += S.speed_note(h, mid)
    if score:
        extra += ", SWE-bench %s*" % score
    if fork == "true":
        extra += ", NEEDS FORK"
    return "%s. %s" % (extra, note)


def select_one_slot(h: Halo, slot: str) -> None:
    from .views import slot_menu
    o = h.out
    sel = S.selected_for_slot(h, slot)
    o.line("\n%s%s%s  %s" % (o.BOLD, slot, o.RESET, S.slot_purpose(h, slot)))
    choices = []
    for m in slot_menu(h, slot, sel):
        mid = jsonfmt.text(m.get("id")).strip()
        if not mid:
            continue
        choices.append(mid)
        i = len(choices)
        if mid == sel:
            o.line("  %s%2d)%s %-18s %s  %s(current)%s" % (o.CYAN, i, o.RESET, mid, model_summary(h, mid), o.GREEN, o.RESET))
        else:
            o.line("  %s%2d)%s %-18s %s" % (o.CYAN, i, o.RESET, mid, model_summary(h, mid)))
    if not choices:
        o.warn("no models defined for slot %s" % slot)
        return
    sys.stdout.write("  Choose 1-%d [enter keeps %s]: " % (len(choices), sel))
    sys.stdout.flush()
    choice = read_answer()
    if not choice:
        o.note("keeping %s" % sel)
        return
    if not re.fullmatch(r"[0-9]+", choice) or not 1 <= int(choice) <= len(choices):
        o.warn("not a valid choice; keeping %s" % sel)
        return
    apply_slot_choice(h, slot, choices[int(choice) - 1])


def models_select_menu(h: Halo, only: str) -> None:
    o = h.out
    if h.json:
        raise o.usage("the menu needs a terminal; with --json use: models select <slot> <id> or --set slot=id")
    if only:
        S.require_slot(h, only)
    for slot in h.slots:
        if only and only != slot:
            continue
        select_one_slot(h, slot)
    save_slots(h)
    write_swap_config(h)
    o.blank()
    o.ok("selections saved to %s" % h.slots_file)
    o.note("Run 'halo models refresh' then 'halo models pull all'.")
