"""Read-only views: slot status, the model menus, version and state. Each
prints the same text, or the same JSON document, as it always has."""

from __future__ import annotations

import fcntl
import os
import re
import shutil
import subprocess
from typing import Any

from . import jsonfmt, router
from . import slots as S
from .context import Halo, truthy


def _num(text: str | None) -> Any:
    """jq's tonumber on a field we printed as text; "" -> null."""
    if text is None or text == "":
        return None
    try:
        return jsonfmt.loads(text)
    except ValueError:
        return None


def slot_speed(h: Halo, slot: str, sel: str) -> str | None:
    """The speed a slot is shown with, for what its process actually runs: with
    the model's own drafting (MTP or its drafter) the served or MTP speed,
    otherwise the plain served speed, else the raw one."""
    if S.slot_drafts_own(h, slot):
        speed = S.model_field(h, sel, "served_spec_ts") or S.model_field(h, sel, "measured_mtp_ts")
        if speed:
            return speed
    return S.model_field(h, sel, "served_ts") or S.model_field(h, sel, "measured_ts")


def slot_rows(h: Halo) -> list[list[str]]:
    rows = []
    for slot in h.slots:
        sel = S.selected_for_slot(h, slot)
        if S.is_none(sel):
            rows.append([slot, sel, "", "", "none", "", "", "", "", ""])
            continue
        quant = S.resolved_get(h, sel, "quant") or ""
        nbytes = S.resolved_get(h, sel, "bytes") or ""
        path = S.slot_model_path(h, slot)
        status = "downloaded" if path is not None else "not pulled"
        rows.append([slot, sel, quant, nbytes, status, path or "", slot_speed(h, slot, sel) or "", S.swap_key(h, slot),
                     S.owner_slot(h, slot), S.slot_server_missing(h, slot)])
    return rows


def slots_json(h: Halo) -> list[dict[str, Any]]:
    cat_slots = (h.catalog or {}).get("slots") or {}

    def str_or_null(v: str) -> str | None:
        return None if v == "" else v

    def cat(slot: str, field: str, default: Any) -> Any:
        s = cat_slots.get(slot)
        v = s.get(field) if isinstance(s, dict) else None
        return v if truthy(v) else default

    out = []
    for r in slot_rows(h):
        out.append({
            "slot": r[0],
            "purpose": cat(r[0], "purpose", None),
            "group": cat(r[0], "group", "heavy"),
            "profile": cat(r[0], "profile", None),
            "kind": cat(r[0], "kind", "chat"),
            "selected": str_or_null(r[1]),
            "empty": r[4] == "none",
            "quant": str_or_null(r[2]),
            "bytes": _num(r[3]),
            "status": r[4],
            "path": str_or_null(r[5]),
            "speed_ts": _num(r[6]),
            "swap_key": str_or_null(r[7]),
            "owner": str_or_null(r[8]),
            "server_missing": str_or_null(r[9]),
        })
    return out


def models_list(h: Halo) -> None:
    o = h.out
    if h.json:
        o.line(jsonfmt.pretty({"slots": slots_json(h), "resolved": os.path.isfile(h.resolved_file)}))
        return
    fmt = "%-8s %-20s %-12s %-8s %-12s %s"
    o.line(fmt % ("SLOT", "MODEL", "QUANT", "SIZE", "STATUS", "SPEED"))
    for slot in h.slots:
        sel = S.selected_for_slot(h, slot)
        if S.is_none(sel):
            o.line(fmt % (slot, "(none)", "-", "-", "-", "-"))
            continue
        quant = S.resolved_get(h, sel, "quant") or "-"
        nbytes = S.resolved_get(h, sel, "bytes")
        size = S.human_gib(int(float(nbytes))) if nbytes else "?"
        status = "downloaded" if S.slot_model_path(h, slot) is not None else "not pulled"
        miss = S.slot_server_missing(h, slot)
        if miss:
            status = "needs " + miss
        speed = slot_speed(h, slot, sel)
        if S.slot_kind(h, slot) in S.GEN_KINDS:
            secs = S.model_field(h, sel, "measured_s")
            shown = ("~%s s/%s" % (secs, "clip" if S.slot_kind(h, slot) == "video" else "image")) if secs else "-"
        else:
            shown = ("~%s t/s" % speed) if speed else "-"
        o.line(fmt % (slot, sel, quant, size, status, shown))
    o.blank()
    if not os.path.isfile(h.resolved_file):
        o.note("Quants not resolved yet. Run: halo models refresh")
    S.warn_missing_servers(h)
    o.note("Change a selection with: halo models select [slot]")


def slot_menu(h: Halo, slot: str, sel: str) -> list[dict[str, Any]]:
    """The catalog models a slot's menu offers: those filed under it, those
    that list it in "also", and its current pick wherever that is filed."""
    out = []
    for m in (h.catalog or {}).get("models") or []:
        if not isinstance(m, dict):
            continue
        also = m.get("also")
        in_also = (slot in also) if isinstance(also, (list, str)) else False
        if m.get("slot") == slot or in_also or m.get("id") == sel:
            out.append(m)
    return out


def _model_summary(h: Halo, m: dict[str, Any]) -> str:
    t = jsonfmt.text
    mid = m.get("id") or ""
    if isinstance(mid, str) and mid.startswith("none"):
        return t(m.get("note"))
    total = m.get("params_total")
    if not truthy(total) or total == 0:
        size = "size unknown"
    elif total == m.get("params_active"):
        size = "%sB dense" % t(total)
    else:
        size = "%sB-A%sB" % (t(total), t(m.get("params_active")))
    s = size
    if truthy(m.get("measured_ts")):
        s += ", ~%s t/s" % t(m["measured_ts"])
    if truthy(m.get("measured_s")):
        s += ", ~%s s per %s" % (t(m["measured_s"]), "clip" if m.get("slot") == "video" else "image")
    s += S.speed_note(h, jsonfmt.text(m.get("id")))
    if truthy(m.get("swebench")):
        s += ", SWE-bench %s*" % t(m["swebench"])
    if truthy(m.get("needs_fork")):
        s += ", NEEDS FORK"
    note = m.get("note")
    return s + ". " + (t(note) if truthy(note) else "")


def models_options(h: Halo) -> None:
    o = h.out
    if h.json:
        o.line(jsonfmt.pretty(models_options_json(h)))
        return
    for slot in h.slots:
        sel = S.selected_for_slot(h, slot)
        o.line("\n%s%s%s  %s%s%s" % (o.BOLD, slot, o.RESET, o.DIM, S.slot_purpose(h, slot), o.RESET))
        for m in slot_menu(h, slot, sel):
            mid = jsonfmt.text(m.get("id"))
            # bash read these through `read` with IFS=tab, which trims tabs.
            summary = _model_summary(h, m).strip("\t")
            if m.get("id") == sel:
                o.line(" %s*%s %-18s %s%s%s" % (o.GREEN, o.RESET, mid, o.DIM, summary, o.RESET))
            else:
                o.line("   %-18s %s%s%s" % (mid, o.DIM, summary, o.RESET))
    o.blank()
    o.note("* Scores are self-reported by model authors, not official SWE-bench submissions.")


def models_options_json(h: Halo) -> dict[str, Any]:
    cat = h.catalog or {}
    sel = {s: S.selected_for_slot(h, s) for s in h.slots}
    user_ids = []
    u = h.user_catalog_data
    if isinstance(u, dict) and isinstance(u.get("models"), list):
        user_ids = [m.get("id") for m in u["models"] if isinstance(m, dict)]
    res = h.resolved if isinstance(h.resolved, dict) else {}
    slots_out = {}
    for s, v in (cat.get("slots") or {}).items():
        val = dict(v) if isinstance(v, dict) else {}
        val["selected"] = sel.get(s)
        val["menu"] = [m.get("id") for m in slot_menu(h, s, sel.get(s) or "\0")]
        slots_out[s] = val
    models_out = []
    for m in cat.get("models") or []:
        mm = dict(m)
        mm["user"] = m.get("id") in user_ids
        r = res.get(m.get("id"))
        mm["resolved"] = r if truthy(r) else None
        mm["selected_by"] = [s for s, v in sel.items() if v == m.get("id")]
        models_out.append(mm)
    return {"updated": cat.get("updated"), "slots": slots_out, "models": models_out}


# -- version, status, state -----------------------------------------------------------

def _run(cmd: list[str], env: dict[str, str] | None = None) -> subprocess.CompletedProcess | None:
    try:
        return subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              text=True, timeout=30, env=env)
    except (OSError, subprocess.SubprocessError):
        return None


def llama_swap_version(h: Halo) -> str:
    b = os.path.join(h.bin_dir, "llama-swap")
    if not os.access(b, os.X_OK):
        return ""
    r = _run([b, "-version"])
    for line in (r.stdout if r else "").splitlines():
        m = re.match(r"^version: ([^ ]*)", line)
        if m:
            return m.group(1)
    return ""


def version_json(h: Halo) -> dict[str, Any]:
    sha = ""
    # The installed commit (as update --check reports it), not the clone's
    # HEAD, which a failed build leaves ahead.
    from .setup import installed_report_sha
    sha = installed_report_sha(h)[:7]
    lkg = ""
    try:
        with open(os.path.join(h.data_dir, "last-known-good.sha"), "rb") as fh:
            lkg = fh.read(12).decode("utf-8", "replace").rstrip("\n")
    except OSError:
        pass
    swap = llama_swap_version(h)
    return {"version": h.version, "path": h.self_path, "llama_cpp_sha": sha or None,
            "last_known_good": lkg or None, "llama_swap_version": swap or None}


def cmd_version(h: Halo, args: list[str]) -> None:
    if not h.json:
        h.out.line("halo %s" % h.version)
        return
    h.out.line(jsonfmt.pretty(version_json(h)))


# The unit-file states for which systemctl is-enabled succeeds (its man page,
# "is-enabled output"): linked, masked, disabled and bad fail.
ENABLED_STATES = {"enabled", "enabled-runtime", "alias", "static", "indirect", "generated", "transient"}


def unit_states(h: Halo) -> tuple[bool, bool, bool]:
    """(active, enabled, failed), as is-active, is-enabled and is-failed answer,
    from one systemctl show instead of three processes."""
    r = _run(["systemctl", "--user", "show", "-p", "ActiveState", "-p", "UnitFileState", h.service])
    if r is None or r.returncode != 0:
        return False, False, False
    props = dict(line.partition("=")[::2] for line in r.stdout.splitlines())
    state = props.get("ActiveState", "")
    return state in ("active", "reloading", "refreshing"), props.get("UnitFileState", "") in ENABLED_STATES, \
        state == "failed"


def service_json(h: Halo) -> dict[str, Any]:
    unit = os.path.join(h.unit_dir, h.service)
    port_text = h.var("HALO_PORT")
    try:
        port: Any = int(port_text)
    except ValueError:
        port = port_text
    active, enabled, failed = unit_states(h)
    return {
        "installed": os.path.isfile(unit),
        "active": active,
        "enabled": enabled,
        "failed": failed,
        "port": port,
        "url": router.endpoint_url(h) + "/v1",
        "listen": h.var("HALO_LISTEN", "127.0.0.1"),
        "auth": bool(S.apikey_names(h)),
    }


def memory_json() -> dict[str, int]:
    t = a = st = sf = 0
    try:
        with open("/proc/meminfo") as fh:
            for line in fh:
                k, _, rest = line.partition(":")
                v = int(rest.split()[0]) if rest.split() else 0
                if k == "MemTotal":
                    t = v
                elif k == "MemAvailable":
                    a = v
                elif k == "SwapTotal":
                    st = v
                elif k == "SwapFree":
                    sf = v
    except (OSError, ValueError):
        pass
    return {"total": t * 1024, "available": a * 1024, "swap_total": st * 1024, "swap_used": (st - sf) * 1024}


def running_json(h: Halo, timeout: float = 2) -> Any:
    body = router.get(h, "/running", timeout)
    try:
        doc = jsonfmt.loads(body)
    except ValueError:
        return None
    return doc if isinstance(doc, dict) and truthy(doc.get("running")) else None


def status_json(h: Halo) -> dict[str, Any]:
    svc = service_json(h)
    running = running_json(h)
    svc["listening"] = running is not None
    return {"service": svc, "slots": slots_json(h), "running": running, "memory": memory_json(),
            "gtt_gib": h.gtt_gib, "quant_budget_gib": S.quant_budget_gib(h)}


def lock_held(path: str) -> bool:
    """Whether a halo command holds the lock: its flock, not the pid written
    in the file, which outlives a holder killed with SIGKILL and may by then
    belong to another process. A non-blocking shared probe fails only while
    someone holds the exclusive lock, and is let go at once."""
    try:
        st = os.stat(path)
    except OSError:
        return False
    # /proc/locks lists every held flock without touching it, so a command
    # starting at this instant never sees our probe as a holder. Its device
    # column is the filesystem's, which on btrfs differs from st_dev (and
    # inode numbers repeat across subvolumes): a line with this inode on our
    # device is ours; one on another device is checked with the probe below.
    dev = "%02x:%02x" % (os.major(st.st_dev), os.minor(st.st_dev))
    maybe = False
    try:
        with open("/proc/locks", encoding="ascii", errors="replace") as fh:
            for line in fh:
                f = line.split()
                if len(f) < 6 or f[1] != "FLOCK" or f[3] != "WRITE":
                    continue
                d, _, ino = f[5].rpartition(":")
                if ino != str(st.st_ino):
                    continue
                if d == dev:
                    return True
                maybe = True
        if not maybe:
            return False
    except OSError:
        pass                # no /proc: probe the lock itself, briefly
    try:
        fd = os.open(path, os.O_RDONLY | os.O_CLOEXEC)
    except OSError:
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    except OSError:
        return False
    finally:
        os.close(fd)        # closing releases the probe's own lock
    return False


def lock_holder(h: Halo) -> tuple[int, str, str] | None:
    if not lock_held(h.lock_file):
        return None
    try:
        with open(h.lock_file) as fh:
            line = fh.readline().rstrip("\n")
    except OSError:
        line = ""
    parts = line.split("\t", 2)
    pid = parts[0]
    if not re.fullmatch(r"[0-9]+", pid):
        # Held, but the holder has not written its record yet: who and since
        # when are unknown (0 and ""), not pid 0 since 1970.
        return 0, "", ""
    return int(pid), (parts[1] if len(parts) > 1 else "") or "0", parts[2] if len(parts) > 2 else ""


def lock_json(h: Halo) -> dict[str, Any]:
    holder = lock_holder(h)
    if not holder:
        return {"held": False}
    pid, epoch, cmd = holder
    doc: dict[str, Any] = {"held": True}
    if pid:
        doc["pid"] = pid
    if _num(epoch):
        doc["since"] = _num(epoch)
    if cmd:
        doc["command"] = cmd
    return doc


def hf_cli(h: Halo) -> str:
    for name in ("hf", "huggingface-cli"):
        p = os.path.join(h.data_dir, "venv", "bin", name)
        if os.access(p, os.X_OK):
            return p
    for name in ("hf", "huggingface-cli"):
        if shutil.which(name, path=h.environ.get("PATH")):
            return name
    return ""


def catalog_ok(h: Halo) -> bool:
    try:
        with open(h.catalog_file) as fh:
            d = jsonfmt.load(fh)
        return isinstance(d, dict) and truthy(d.get("slots")) and truthy(d.get("models"))
    except (OSError, ValueError):
        return False


def cmd_state(h: Halo, args: list[str]) -> None:
    o = h.out
    if not h.json:
        raise o.usage("state is machine-readable only: halo state --json")
    o.line(jsonfmt.pretty(state_doc(h)))


def state_doc(h: Halo, version: dict[str, Any] | None = None) -> dict[str, Any]:
    """One snapshot for a GUI's first paint (halo state --json).

    version: a version_json(h) the caller already has (the GUI caches it;
    it costs a git and a llama-swap process)."""
    cat_ok = catalog_ok(h)
    res_ok = truthy(h.resolved) if os.path.isfile(h.resolved_file) else False
    hf = hf_cli(h)
    bins = {b: os.access(os.path.join(h.bin_dir, b), os.X_OK) for b in ("llama-server", "llama-bench", "llama-swap")}
    doc: dict[str, Any] = status_json(h) if cat_ok else {}
    doc.update({
        "version": version if version is not None else version_json(h),
        "lock": lock_json(h),
        "binaries": bins,
        "hf_cli": hf or None,
        "catalog_ok": cat_ok,
        "resolved_ok": res_ok,
        "paths": {"config_dir": h.config_dir, "data_dir": h.data_dir, "model_dir": h.model_dir,
                  "unit": os.path.join(h.unit_dir, h.service), "swap_config": h.swap_config,
                  "catalog": h.catalog_file, "user_catalog": h.user_catalog},
    })
    return doc


# -- models spec / flags (read-only forms) ---------------------------------------------

SPEC_MODES = ["auto", "mtp", "none", "ngram-mod", "ngram-cache", "ngram-simple", "ngram-map-k", "draft:<model-id>"]
OVERRIDE_KEYS = "ctx ubatch cache_type_k cache_type_v parallel threads extra"


def models_spec_list(h: Halo, slot: str) -> None:
    o = h.out
    if slot:
        S.require_slot(h, slot)
    rows = []
    active = S.active_slots(h)
    for s in h.slots:
        if slot and s != slot:
            continue
        key = S.swap_key(h, s)
        sharing = [a for a in active if S.swap_key(h, a) == key] or [s]
        flags = S.spec_flags_for(h, sharing)
        flags = re.sub(r" +", " ", flags.replace("\n", " ")).lstrip(" ")
        rows.append((s, S.slot_spec(h, s), flags))
    if h.json:
        o.line(jsonfmt.pretty({"slots": [{"slot": s, "spec": m, "flags": f} for s, m, f in rows],
                               "modes": SPEC_MODES}))
        return
    for s, m, f in rows:
        o.line("  %-8s %-24s %s%s%s" % (s, m, o.DIM, f or "no speculative decoding", o.RESET))
    o.note("Change with: halo models spec <slot> auto|mtp|none|ngram-mod|ngram-cache|ngram-simple|ngram-map-k|draft:<model-id>")


def models_flags_show(h: Halo, model_id: str) -> None:
    o = h.out
    u = h.user_catalog_data
    cur: Any = {}
    if isinstance(u, dict):
        ov = u.get("overrides")
        if isinstance(ov, dict) and truthy(ov.get(model_id)):
            cur = ov[model_id]
    eff_k = S.model_cache_type(h, model_id, "k")
    eff_v = S.model_cache_type(h, model_id, "v")
    if h.json:
        o.line(jsonfmt.pretty({"model": model_id, "overrides": cur, "keys": OVERRIDE_KEYS.split(" "),
                               "cache_type": {"k": eff_k, "v": eff_v}}))
        return
    if cur == {}:
        o.note("%s: no overrides; halo's defaults apply" % model_id)
    elif isinstance(cur, dict):
        for k, v in cur.items():
            o.line("  %s = %s" % (k, jsonfmt.text(v)))
    o.note("KV cache: K %s, V %s" % (eff_k, eff_v))
    o.note("Keys: " + OVERRIDE_KEYS)
