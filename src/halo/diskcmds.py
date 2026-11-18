"""Weights on disk: models pull, rm, disk and clean, and the interactive
selection menu."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import threading
from collections.abc import Iterator

from . import jsonfmt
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
    if os.path.islink(d):
        os.unlink(d)  # rm -rf removes a link, not what it points to
    else:
        shutil.rmtree(d, ignore_errors=True)
    h.invalidate()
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
        spec = S.slot_spec(h, slot)
        if spec.startswith("draft:"):
            keep_in.setdefault(S.owner_slot(h, slot), []).extend(resolved_keep_list(h, spec[len("draft:"):], False))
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
        keep = list(keep_in.get(slot, []))
        if not served_in.get(sel) or served_in[sel] == slot:
            keep += own
        keep_set = set(keep)
        for f in find_iter(d):
            if not f.endswith(".gguf"):
                continue
            base = f[len(d) + 1:] if f.startswith(d + "/") else f
            if base not in keep_set and os.path.basename(f) not in keep_set:
                doomed.append(f)
    for d in subdirs(h.model_dir):
        if S.valid_slot(h, os.path.basename(d)):
            continue
        doomed.append(d)

    def rel(f: str) -> str:
        return f[len(h.model_dir) + 1:] if f.startswith(h.model_dir + "/") else f

    if doc:
        rows = [{"bytes": du_b(f), "path": rel(f)} for f in doomed]
        o.line(jsonfmt.pretty({"model_dir": h.model_dir, "doomed": rows, "freed": sum(r["bytes"] for r in rows),
                               "skipped": [s for s in skipped if s]}))
        return
    if not doomed:
        o.ok("nothing to clean")
        return
    freed = 0
    for f in doomed:
        size = du_b(f)
        freed += size
        if h.json:
            o.event("doomed", {"path": rel(f), "bytes": size})
        else:
            o.line("  %-10s %s" % (S.human_gib(size), rel(f)))
    o.blank()
    o.note("Would free %s" % S.human_gib(freed))
    if dry:
        o.note("Dry run; nothing removed.")
        return
    if not confirm(h, "Remove these?"):
        o.note("kept")
        return
    for f in doomed:
        if f.startswith(h.model_dir + "/"):
            if os.path.isdir(f) and not os.path.islink(f):
                shutil.rmtree(f, ignore_errors=True)
            else:
                try:
                    os.unlink(f)
                except OSError:
                    pass
        else:
            o.warn("refusing to remove %s" % f)
    # Quant subdirectories emptied above would otherwise linger.
    subprocess.run(["find", h.model_dir, "-mindepth", "1", "-type", "d", "-empty", "-delete"],
                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    h.invalidate()
    o.ok("freed %s" % S.human_gib(freed))
    write_swap_config(h)


# -- models pull -----------------------------------------------------------------------

class Pull:
    def __init__(self) -> None:
        self.failed = 0
        self.pending_kib = 0


def check_disk_space(h: Halo, mid: str, st: Pull) -> bool:
    o = h.out
    need_t = S.resolved_get(h, mid, "bytes") or "0"
    try:
        need = int(need_t)
    except ValueError:
        return True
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
    while not stop.wait(2):
        have = 0
        for f in files:
            p = os.path.join(d, f)
            if os.path.isfile(p):
                try:
                    have += os.path.getsize(p)
                except OSError:
                    pass
        cache = os.path.join(d, ".cache", "huggingface", "download")
        if os.path.isdir(cache):
            for x in find_iter(cache):
                if x.endswith(".incomplete"):
                    try:
                        have += os.lstat(x).st_size
                    except OSError:
                        pass
        sys.stdout.write('{"ev":"progress","slot":%s,"model":%s,"done":%d,"total":%d}\n'
                         % (json_str(slot), json_str(mid), have, total))
        sys.stdout.flush()


def hf_download(h: Halo, cli: str, repo: str, includes: list[str], d: str) -> int:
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
    try:
        p = subprocess.Popen(argv, env=env, **kw)
    except OSError:
        return 127
    try:
        return p.wait()
    except BaseException:
        # Interrupted: let hf stop cleanly (its partial file resumes later).
        p.terminate()
        try:
            p.wait(timeout=10)
        except subprocess.TimeoutExpired:
            p.kill()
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
        if not check_disk_space(h, sel, st):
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
            rc = hf_download(h, cli, repo, includes, target)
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
                r2 = hf_download(h, cli, prepo, pinc, target)
                if r2 != 0:
                    rc = r2
        o.event("download_end", {"slot": slot, "model": sel, "rc": rc})
        h.invalidate()
        if rc != 0:
            o.bad("%s: download exited with code %d" % (slot, rc))
            o.note("Re-run 'halo models pull %s' to resume." % slot)
            st.failed += 1
            if total > 0:
                st.pending_kib = max(0, st.pending_kib - total // 1024)
        if S.slot_model_path(h, slot) is not None:
            o.ok("%s ready" % slot)
        else:
            o.bad("%s: no .gguf landed on disk" % slot)
            if rc == 0:
                st.failed += 1
    # Draft models, beside their owner's weights.
    done_dir: set[str] = set()
    for slot in targets:
        spec = S.slot_spec(h, slot)
        if not spec.startswith("draft:"):
            continue
        mid = spec[len("draft:"):]
        dd = S.draft_dir(h, slot)
        if dd in done_dir:
            continue
        done_dir.add(dd)
        if S.resolved_get(h, mid, "quant") is None and not resolve_model_id(h, mid, 16, "Q8_0"):
            continue
        if model_complete_in(h, dd, mid):
            o.ok("%s: draft %s already downloaded" % (slot, mid))
            continue
        inc = S.resolved_files(h, mid)
        if not check_disk_space(h, mid, st):
            st.failed += 1
            continue
        o.say("Downloading draft %s for %s" % (mid, slot))
        os.makedirs(dd, exist_ok=True)
        if hf_download(h, cli, S.model_field(h, mid, "repo") or "", inc, dd) != 0:
            o.bad("draft download failed; re-run to resume")
            st.failed += 1
            continue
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
    mtp_speed = f(h, mid, "measured_mtp_ts") or ""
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
    if mtp_speed:
        extra += " (%s with MTP)" % mtp_speed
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
