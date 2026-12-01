"""Commands that change slot choices and the user catalog: models select,
spec, flags, forget, and slots add/rm."""

from __future__ import annotations

import os
import re
import sys

from . import files, jsonfmt
from . import slots as S
from .context import Halo
from .lock import with_lock
from .output import read_answer
from .swapconfig import write_swap_config
from .views import OVERRIDE_KEYS

VALID_MODEL_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
VALID_SLOT_VALUE = re.compile(r"([A-Za-z0-9][A-Za-z0-9._-]{0,63}|draft:[A-Za-z0-9][A-Za-z0-9._-]{0,63}|[a-z-]{1,20})?")


def confirm(h: Halo, question: str) -> bool:
    """Yes with --yes; asks on a terminal; otherwise exits 3, because a script
    or the GUI must say --yes explicitly to destroy anything."""
    if h.yes:
        return True
    if h.json or not sys.stdin.isatty():
        raise h.out.die("%s -- confirmation needed; re-run with --yes" % question, 3)
    sys.stdout.write("  %s [y/N] " % question)
    sys.stdout.flush()
    answer = read_answer()
    return re.fullmatch(r"[yY]|[yY][eE][sS]", answer) is not None


def save_slots(h: Halo) -> None:
    os.makedirs(h.config_dir, exist_ok=True)
    for s in h.slots:
        for v in (S.selected_for_slot(h, s), S.slot_spec(h, s)):
            if not VALID_SLOT_VALUE.fullmatch(v):
                raise h.out.die("refusing to save slot '%s': '%s' is not a plain model id" % (s, v))
    lines = ["# Written by 'halo models select'. Edit by hand if you prefer.\n"]
    for s in h.slots:
        lines.append('SLOT_%s="%s"\n' % (s, S.selected_for_slot(h, s)))
    for s in h.slots:
        if S.slot_spec(h, s) != "auto":
            lines.append('SPEC_%s="%s"\n' % (s, S.slot_spec(h, s)))
    try:
        mode = os.stat(h.slots_file).st_mode & 0o7777
    except OSError:
        mode = 0o644
    # A crash or a full disk mid-write must not leave slots.conf half written.
    files.atomic_write(h.slots_file, "".join(lines), prefix=".slots.", mode=mode)


def set_slot(h: Halo, slot: str, value: str) -> None:
    h.vars["SLOT_" + slot] = value
    h.__dict__.pop("_path_cache", None)


# -- models select ----------------------------------------------------------------

def apply_slot_choice(h: Halo, slot: str, picked: str) -> None:
    o = h.out
    sel = S.selected_for_slot(h, slot)
    set_slot(h, slot, picked)
    o.ok("%s -> %s" % (slot, picked))
    if picked != sel and os.path.isdir(os.path.join(h.model_dir, slot)):
        users = []
        for s in S.active_slots(h):
            if s == slot:
                continue
            p = S.slot_model_path(h, s)
            if p and S.slot_dir_of(h, p) == slot:
                users.append(s)
        if users:
            o.note("%s/%s keeps serving: %s" % (h.model_dir, slot, " ".join(users)))
        else:
            o.warn("%s/%s still holds the old weights. Remove with: halo models rm %s" % (h.model_dir, slot, slot))
    if S.model_field(h, picked, "needs_fork") == "true":
        o.warn("%s needs poolside's llama.cpp fork; the stock Vulkan build will not load it." % picked)
    S.warn_missing_servers(h, [slot])


def select_pairs(args: list[str], h: Halo) -> tuple[list[str], str]:
    pairs: list[str] = []
    only = ""
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--set":
            i += 1
            if i >= len(args):
                raise h.out.usage("--set needs slot=model-id")
            pairs.append(args[i])
        elif a.startswith("--set="):
            pairs.append(a[len("--set="):])
        elif "=" in a:
            pairs.append(a)
        elif not only:
            only = a
        elif not pairs:
            pairs.append("%s=%s" % (only, a))
            only = ""
        else:
            raise h.out.usage("unexpected argument: %s" % a)
        i += 1
    return pairs, only


def models_select(h: Halo, args: list[str]) -> None:
    o = h.out
    pairs, only = select_pairs(args, h)
    if only:
        raise o.usage("usage: halo models select <slot> <model-id> | --set slot=id [...]")
    for p in pairs:
        slot, _, mid = p.partition("=")
        S.require_slot(h, slot)
        if not S.model_exists(h, mid):
            raise o.usage("no model '%s' in the catalog (see: halo models options)" % mid)
    for p in pairs:
        slot, _, mid = p.partition("=")
        apply_slot_choice(h, slot, mid)
    save_slots(h)
    write_swap_config(h)
    o.blank()
    o.ok("selections saved to %s" % h.slots_file)
    o.note("Run 'halo models refresh' then 'halo models pull all'.")


# -- models spec <slot> <mode> -------------------------------------------------------

def valid_spec(h: Halo, mode: str) -> bool:
    if mode in ("auto", "mtp", "none", "ngram-mod", "ngram-cache", "ngram-simple", "ngram-map-k"):
        return True
    if mode.startswith("draft:"):
        return S.model_exists(h, mode[len("draft:"):])
    return False


def models_spec_set(h: Halo, slot: str, mode: str) -> None:
    o = h.out
    S.require_slot(h, slot)
    if not valid_spec(h, mode):
        raise o.usage("not a speculative decoding mode: %s (auto, mtp, none, ngram-mod, ngram-cache, ngram-simple, "
                      "ngram-map-k, draft:<model-id>)" % mode)
    if mode == "mtp" and not re.match(r"^[1-9]", S.model_field(h, S.selected_for_slot(h, slot), "mtp") or ""):
        o.warn("%s ships no MTP layers in the catalog; mtp will do nothing" % S.selected_for_slot(h, slot))
    h.vars["SPEC_" + slot] = mode
    key = S.swap_key(h, slot)
    others = [x for x in S.active_slots(h) if x != slot and S.swap_key(h, x) == key]
    if others:
        o.warn("%s shares one process with %s; the first explicit choice among them applies to all"
               % (slot, " ".join(others)))
    save_slots(h)
    write_swap_config(h)
    o.ok("%s: speculative decoding %s" % (slot, mode))
    if mode.startswith("draft:"):
        if S.draft_path(h, slot, mode[len("draft:"):]) is None:
            o.note("Download the draft with: halo models pull %s" % slot)
        o.note("A draft must share the main model's tokenizer (same family).")
    o.note("Run 'halo restart' to apply.")


# -- models flags <id> --set/--unset -------------------------------------------------

def models_flags_set(h: Halo, args: list[str]) -> None:
    o = h.out
    mid = args[0] if args else ""
    if not mid:
        raise o.usage("usage: halo models flags <model-id> [--set key=value ...] [--unset key ...]")
    if not S.model_exists(h, mid):
        raise o.usage("no model '%s' in the catalog" % mid)
    sets: list[str] = []
    unsets: list[str] = []
    i = 1
    while i < len(args):
        a = args[i]
        if a == "--set":
            if i + 1 >= len(args):
                raise o.usage("--set needs key=value")
            i += 1
            sets.append(args[i])
        elif a == "--unset":
            if i + 1 >= len(args):
                raise o.usage("--unset needs a key")
            i += 1
            unsets.append(args[i])
        elif a == "--show":
            pass
        elif "=" in a:
            sets.append(a)
        else:
            raise o.usage("expected --set key=value or --unset key, got '%s'" % a)
        i += 1
    if not sets and not unsets:
        from .views import models_flags_show
        models_flags_show(h, mid)
        return
    keys = OVERRIDE_KEYS.split(" ")
    for arg in sets:
        k, _, v = arg.partition("=")
        if k == "ctx":
            if not (re.fullmatch(r"[0-9]+", v) and int(v) >= 512):
                raise o.usage("ctx must be a token count of at least 512")
        elif k in ("ubatch", "threads"):
            if not re.fullmatch(r"[1-9][0-9]*", v):
                raise o.usage("%s must be a positive number" % k)
        elif k == "parallel":
            if not re.fullmatch(r"[1-9][0-9]?", v):
                raise o.usage("parallel must be 1-99")
        elif k in ("cache_type_k", "cache_type_v"):
            if v not in S.CACHE_TYPES:
                raise o.usage("%s must be one of: f32 f16 bf16 q8_0 q4_0 q4_1 iq4_nl q5_0 q5_1" % k)
        elif k == "extra":
            if not S.valid_extra_flags(v):
                raise o.usage("extra must be llama-server flags like '--flag' or '--flag value'")
        else:
            raise o.usage("unknown key '%s' (keys: %s)" % (k, OVERRIDE_KEYS))
    for k in unsets:
        if k not in keys:
            raise o.usage("unknown key '%s' (keys: %s)" % (k, OVERRIDE_KEYS))
    files.ensure_user_catalog(h)
    try:
        data = files.read_user_catalog(h)
        # As the jq edit did: only a --set creates .overrides; an entry left
        # empty is removed.
        if sets and data.get("overrides") is None:
            data["overrides"] = {}
        ov = data.get("overrides")
        for arg in sets:
            k, _, v = arg.partition("=")
            if ov.get(mid) is None:
                ov[mid] = {}
            ov[mid][k] = v
        if isinstance(ov, dict):
            for k in unsets:
                if isinstance(ov.get(mid), dict):
                    ov[mid].pop(k, None)
            if ov.get(mid) in (None, False, {}):
                ov.pop(mid, None)
    except (OSError, ValueError, AttributeError, TypeError):
        raise o.die("could not update %s" % h.user_catalog) from None
    files.write_user_catalog(h, data)
    for arg in sets:
        k, _, v = arg.partition("=")
        o.ok("%s: %s = %s" % (mid, k, v))
    for k in unsets:
        o.ok("%s: %s back to the default" % (mid, k))
    write_swap_config(h)
    o.note("Run 'halo restart' to apply.")


# -- models forget ----------------------------------------------------------------

def models_forget(h: Halo, args: list[str]) -> None:
    o = h.out
    if not args:
        raise o.usage("usage: halo models forget <id>")
    mid = args[0]
    try:
        empty = os.path.getsize(h.user_catalog) == 0
    except OSError:
        empty = True
    if empty:
        raise o.die("no user-added models")
    try:
        data = files.read_user_catalog(h)
        ok = any(isinstance(m, dict) and m.get("id") == mid for m in data.get("models") or [])
    except (OSError, ValueError, AttributeError):
        ok = False
    if not ok:
        raise o.die("'%s' is not a user-added model (shipped models cannot be removed)" % mid)
    data["models"] = [m for m in data["models"] if not (isinstance(m, dict) and m.get("id") == mid)]
    files.write_user_catalog(h, data)
    o.ok("removed '%s' from the catalog" % mid)
    for s in h.slots:
        if S.selected_for_slot(h, s) == mid:
            o.warn("slot %s still selects '%s'; pick another with: halo models select %s" % (s, mid, s))
    o.note("Downloaded weights are untouched; use 'halo models rm <slot>' for those.")


# -- slots ---------------------------------------------------------------------------

def slots_list(h: Halo) -> None:
    o = h.out
    if h.json:
        u = h.user_catalog_data
        user = (u.get("slots") or {}) if isinstance(u, dict) else {}
        out = []
        for k, v in ((h.catalog or {}).get("slots") or {}).items():
            v = v if isinstance(v, dict) else {}
            out.append({"name": k, "purpose": v.get("purpose"),
                        "group": v.get("group") if v.get("group") not in (None, False) else "heavy",
                        "kind": v.get("kind") if v.get("kind") not in (None, False) else "chat",
                        "profile": v.get("profile") if v.get("profile") not in (None, False) else None,
                        "selected": S.selected_for_slot(h, k), "user": k in user})
        o.line(jsonfmt.pretty({"slots": out}))
        return
    for s in h.slots:
        o.line("  %-10s %-10s %-6s %s" % (s, S.slot_kind(h, s), S.slot_group(h, s), S.slot_purpose(h, s)))
    o.note("Add one with: halo slots add <name> --kind chat|embedding|rerank|stt|image|video")


def slots_add(h: Halo, args: list[str]) -> None:
    o = h.out
    name = args[0] if args else ""
    if not name:
        raise o.usage("usage: halo slots add <name> [--kind chat|embedding|rerank|stt|image|video] [--group heavy|fast|aux] "
                      "[--purpose TEXT]")
    kind, group, purpose = "chat", "", ""
    i = 1
    while i < len(args):
        a = args[i]
        if a in ("--kind", "--group", "--purpose"):
            if i + 1 >= len(args):
                raise o.usage("%s needs a value" % a)
            i += 1
            if a == "--kind":
                kind = args[i]
            elif a == "--group":
                group = args[i]
            else:
                purpose = args[i]
        else:
            raise o.usage("unknown option: %s" % a)
        i += 1
    if not re.fullmatch(r"[a-z][a-z0-9_]{0,15}", name):
        raise o.usage("slot names are lowercase letters, digits and _, starting with a letter (up to 16)")
    if S.valid_slot(h, name):
        raise o.usage("slot '%s' already exists" % name)
    if kind not in S.KINDS:
        raise o.usage("--kind must be chat, embedding, rerank, stt, image or video")
    if not group:
        group = "heavy" if kind == "chat" else "aux"
    if group not in ("heavy", "fast", "aux"):
        raise o.usage("--group must be heavy, fast or aux")
    if not purpose:
        purpose = "%s slot added by you" % kind
    files.ensure_user_catalog(h)
    try:
        data = files.read_user_catalog(h)
        if not isinstance(data.get("slots"), dict):
            data["slots"] = {}
        data["slots"][name] = {"purpose": purpose, "default": "none", "group": group, "kind": kind}
    except (OSError, ValueError, AttributeError):
        raise o.die("could not update %s" % h.user_catalog) from None
    files.write_user_catalog(h, data)
    o.ok("added slot '%s' (%s, %s group)" % (name, kind, group))
    if kind == "stt":
        o.note("Needs whisper.cpp: halo setup --whisper-only. Pick a model with: halo models select %s <id>" % name)
    elif kind in S.GEN_KINDS:
        o.note("Needs stable-diffusion.cpp: halo setup --sd-only. Pick a model with: halo models select %s <id>" % name)
    else:
        o.note("Pick a model with: halo models select %s <id>, or find one: halo models search <term>" % name)
    o.note("The API model name is '%s'." % name)


def slots_rm(h: Halo, args: list[str]) -> None:
    o = h.out
    name = args[0] if args else ""
    if not name:
        raise o.usage("usage: halo slots rm <name>")
    if not S.valid_slot(h, name):
        raise o.die("not a known slot: '%s'" % name)
    u = h.user_catalog_data
    if not (isinstance(u, dict) and isinstance(u.get("slots"), dict) and name in u["slots"]):
        raise o.die("'%s' is a built-in slot and cannot be removed" % name)
    if not confirm(h, "Remove slot '%s'? Its weights stay until 'halo models clean'." % name):
        o.note("kept")
        return
    data = files.read_user_catalog(h)
    del data["slots"][name]
    files.write_user_catalog(h, data)
    h.vars.pop("SLOT_" + name, None)
    h.vars.pop("SPEC_" + name, None)
    files.unset_config_var(h, "HALO_QUANT_" + name)
    files.unset_config_var(h, "HALO_THINK_" + name)
    save_slots(h)
    write_swap_config(h)
    o.ok("removed slot '%s'" % name)


# -- dispatch helpers -------------------------------------------------------------------

def locked(h: Halo, fn, *args) -> None:
    h.out.stream = True
    with_lock(h, fn, h, *args)
