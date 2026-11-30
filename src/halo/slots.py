"""Slots and the models they select: which model a slot runs, where its
weights are on disk, which slots share one process, and under which name
llama-swap serves it."""

from __future__ import annotations

import fnmatch
import os
import re
from typing import Any

from . import jsonfmt
from .context import SLOT_NAME, Halo, truthy

GiB = 1073741824


def is_none(sel: str) -> bool:
    return sel == "" or sel == "none" or sel.startswith("none-")


def model_field(h: Halo, model_id: str, field: str) -> str | None:
    """`.models[] | select(.id == id) | .field // empty`, as jq -r prints it."""
    m = h.models_by_id.get(model_id)
    if m is None:
        return None
    v = m.get(field)
    if not truthy(v):
        return None
    return jsonfmt.text(v)


def model_exists(h: Halo, model_id: str) -> bool:
    return model_id in h.models_by_id


def slot_field(h: Halo, slot: str, field: str) -> str:
    v = h.catalog_slot(slot).get(field)
    return jsonfmt.text(v) if truthy(v) else ""


KINDS = ("chat", "embedding", "rerank", "stt", "image", "video")
# Kinds served by sd-server; each is a mode of its own in the router.
GEN_KINDS = ("image", "video")
# Catalog part roles and the sd-server flag each one is passed with.
PART_FLAGS = {
    "llm": "--llm",
    "vae": "--vae",
    "clip_l": "--clip_l",
    "t5xxl": "--t5xxl",
    "audio_vae": "--audio-vae",
    "embeddings_connectors": "--embeddings-connectors",
    "llm_vision": "--llm_vision",
    "tokenizer": "--tokenizer",
}


def slot_group(h: Halo, slot: str) -> str:
    return slot_field(h, slot, "group") or "heavy"


def slot_kind(h: Halo, slot: str) -> str:
    return slot_field(h, slot, "kind") or "chat"


def slot_purpose(h: Halo, slot: str) -> str:
    return slot_field(h, slot, "purpose")


def slot_profile(h: Halo, slot: str) -> str:
    return slot_field(h, slot, "profile")


def selected_for_slot(h: Halo, slot: str) -> str:
    # bash read these through $(...), which drops trailing newlines.
    return h.var("SLOT_" + slot).rstrip("\n") or slot_field(h, slot, "default")


def slot_spec(h: Halo, slot: str) -> str:
    return h.var("SPEC_" + slot).rstrip("\n") or "auto"


def active_slots(h: Halo) -> list[str]:
    return [s for s in h.slots if not is_none(selected_for_slot(h, s))]


def valid_slot(h: Halo, want: str) -> bool:
    if not want or " " in want or "/" in want or "." in want:
        return False
    return bool(SLOT_NAME.fullmatch(want)) and want in h.slots


def require_slot(h: Halo, slot: str) -> None:
    if not valid_slot(h, slot):
        raise h.out.die("not a known slot: '%s'  (valid: %s)" % (slot, " ".join(h.slots)))


def quant_budget_gib(h: Halo) -> int:
    b = h.var("HALO_QUANT_BUDGET_GIB")
    try:
        budget = int(b) if b else h.gtt_gib * 60 // 100
    except ValueError:
        budget = 0
    return budget if budget >= 4 else 4


def human_gib(b: int | float) -> str:
    """bytes -> "12.3G" / "480M" / "12K" / "12B"."""
    if b >= 1073741824:
        return "%.1fG" % (b / 1073741824)
    if b >= 1048576:
        return "%.0fM" % (b / 1048576)
    if b >= 1024:
        return "%.0fK" % (b / 1024)
    return "%dB" % b


# -- resolved.json ------------------------------------------------------------------

def resolved_get(h: Halo, model_id: str, field: str) -> str | None:
    v = h.resolved_entry(model_id).get(field)
    return jsonfmt.text(v) if truthy(v) else None


def resolved_files(h: Halo, model_id: str) -> list[str]:
    files = h.resolved_entry(model_id).get("files")
    if not isinstance(files, list):
        return []
    return [f for f in files if isinstance(f, str) and f]


def resolved_parts(h: Halo, model_id: str) -> list[tuple[str, str, str]]:
    parts = h.resolved_entry(model_id).get("parts")
    out = []
    if isinstance(parts, list):
        for p in parts:
            if isinstance(p, dict):
                out.append((jsonfmt.text(p.get("role")) if p.get("role") is not None else "",
                            jsonfmt.text(p.get("repo")) if p.get("repo") is not None else "",
                            jsonfmt.text(p.get("file")) if p.get("file") is not None else ""))
    return out


# -- files on disk ------------------------------------------------------------------

def find_files(top: str, keep) -> list[str]:
    """`find top -type f` (no symlinks followed), filtered, in C sort order."""
    found = []
    for root, _dirs, files in os.walk(top):
        for name in files:
            p = os.path.join(root, name)
            if os.path.isfile(p) and not os.path.islink(p) and keep(p, name):
                found.append(p)
    found.sort(key=lambda p: p.encode("utf-8", "surrogateescape"))
    return found


def first_named(top: str, name: str, keep=None) -> str | None:
    hits = find_files(top, lambda p, n: n == name and (keep is None or keep(p, n)))
    return hits[0] if hits else None


def part_path(directory: str, f: str) -> str | None:
    p = os.path.join(directory, f)
    if os.path.isfile(p):
        return p
    return first_named(directory, os.path.basename(f), lambda p, n: not fnmatch.fnmatchcase(p, "*/.cache/*"))


def parts_complete_in(h: Halo, directory: str, model_id: str) -> bool:
    return all(part_path(directory, f) is not None for _r, _p, f in resolved_parts(h, model_id) if f)


SIDECAR = re.compile(r"mmproj|(^|/)mtp[-_.]", re.I)
WEIGHT = re.compile(r"(-00001-of-|^[^/]*\.(gguf|bin|safetensors)$|/[^/]*\.(gguf|bin|safetensors)$)")


def model_path_in(h: Halo, directory: str, model_id: str, any_gguf: bool) -> str | None:
    if not os.path.isdir(directory):
        return None
    cands = [f for f in resolved_files(h, model_id) if not SIDECAR.search(f) and WEIGHT.search(f)]
    cands.sort(key=lambda p: p.encode("utf-8", "surrogateescape"))
    first = cands[0] if cands else ""
    if first and os.path.isfile(os.path.join(directory, first)):
        return os.path.join(directory, first)
    if first:
        found = first_named(directory, os.path.basename(first))
        if found:
            return found
    if not any_gguf:
        return None
    not_draft = "*/draft/*/draft/*" if fnmatch.fnmatchcase(directory, "*/draft") else "*/draft/*"

    def keep(pattern):
        def k(p, n):
            ln = n.lower()
            return (fnmatch.fnmatchcase(n, pattern) and "mmproj" not in ln
                    and not fnmatch.fnmatchcase(p, not_draft)
                    and not fnmatch.fnmatchcase(p.lower(), "*/mtp/*")
                    and not ln.startswith("mtp-") and not ln.startswith("dspark"))
        return k
    hits = find_files(directory, keep("*-00001-of-*.gguf")) or find_files(directory, keep("*.gguf"))
    return hits[0] if hits else None


def owner_slot(h: Halo, slot: str) -> str:
    sel = selected_for_slot(h, slot)
    for s in h.slots:
        if selected_for_slot(h, s) == sel:
            return s
    return slot


def sharing_slots(h: Halo, slot: str) -> list[str]:
    sel = selected_for_slot(h, slot)
    return [s for s in h.slots if selected_for_slot(h, s) == sel]


def slot_model_path(h: Halo, slot: str) -> str | None:
    cache = h.__dict__.setdefault("_path_cache", {})
    if slot in cache:
        return cache[slot]
    cache[slot] = p = _slot_model_path(h, slot)
    return p


def _slot_model_path(h: Halo, slot: str) -> str | None:
    owner = owner_slot(h, slot)
    sel = selected_for_slot(h, slot)
    if is_none(sel):
        return None
    for d in [owner, *h.slots]:
        directory = os.path.join(h.model_dir, d)
        found = model_path_in(h, directory, sel, False)
        if found is None or not parts_complete_in(h, directory, sel):
            continue
        return found
    if resolved_files(h, sel):
        return None
    return model_path_in(h, os.path.join(h.model_dir, owner), sel, True)


def slot_dir_of(h: Halo, path: str) -> str:
    prefix = h.model_dir + "/"
    rel = path[len(prefix):] if path.startswith(prefix) else path
    return rel.split("/", 1)[0]


# -- serving ----------------------------------------------------------------------

def model_has_profiles(h: Halo, model_id: str) -> bool:
    if h.var("HALO_SLOT_PARAMS", "1") == "0":
        return False
    m = h.models_by_id.get(model_id)
    # bash asked jq for `.sampling | keys[0]`: any object (even {}) or list.
    return m is not None and isinstance(m.get("sampling"), (dict, list))


def swap_key(h: Halo, slot: str) -> str:
    """The llama-swap model id serving a slot: the slot's own name for a model
    only it uses; the model id (slots as aliases) when shared or profiled."""
    sel = selected_for_slot(h, slot)
    n = sum(1 for s in active_slots(h) if selected_for_slot(h, s) == sel)
    if n > 1 or model_has_profiles(h, sel):
        return "model-" + sel if valid_slot(h, sel) else sel
    return slot


def slot_think_budget(h: Halo, slot: str) -> str:
    if slot_kind(h, slot) != "chat":
        return ""
    b = h.var("HALO_THINK_" + slot) or slot_field(h, slot, "think_budget")
    return b if re.fullmatch(r"0|[1-9][0-9]*", b) else ""


def thinking_off(params: Any) -> bool:
    """Whether sampling params switch thinking off: enable_thinking false (Qwen
    templates) or reasoning_effort 0 (Inkling 2 templates)."""
    kw = params.get("chat_template_kwargs") if isinstance(params, dict) else None
    if not isinstance(kw, dict):
        return False
    effort = kw.get("reasoning_effort")
    return kw.get("enable_thinking") is False or (
        isinstance(effort, (int, float)) and not isinstance(effort, bool) and effort == 0) or effort == "none"


def thinking_switch(params: Any) -> str:
    """The chat-template switch a profile uses for thinking: enable_thinking, reasoning_effort or ""."""
    kw = params.get("chat_template_kwargs") if isinstance(params, dict) else None
    if isinstance(kw, dict):
        for k in ("enable_thinking", "reasoning_effort"):
            if k in kw:
                return k
    return ""


def slot_profile_params(h: Halo, slot: str) -> dict[str, Any] | None:
    profile = "" if h.var("HALO_SLOT_PARAMS", "1") == "0" else slot_profile(h, slot)
    budget = slot_think_budget(h, slot)
    if not profile and not budget:
        return None
    if profile:
        m = h.models_by_id.get(selected_for_slot(h, slot))
        sampling = m.get("sampling") if m else None
        prof = sampling.get(profile) if isinstance(sampling, dict) else None
        if not truthy(prof):
            return None
    else:
        prof = None
    params = dict(prof) if isinstance(prof, dict) else {}
    if budget and not thinking_off(params):
        params["reasoning_budget_tokens"] = int(budget)
    return params or None


def model_override(h: Halo, model_id: str, key: str) -> str:
    u = h.user_catalog_data
    if not isinstance(u, dict):
        return ""
    o = u.get("overrides")
    if not isinstance(o, dict):
        return ""
    e = o.get(model_id)
    if not isinstance(e, dict):
        return ""
    v = e.get(key)
    return jsonfmt.text(v) if truthy(v) else ""


CACHE_TYPES = ("f32", "f16", "bf16", "q8_0", "q4_0", "q4_1", "iq4_nl", "q5_0", "q5_1")


def model_cache_type(h: Halo, model_id: str, kv: str) -> str:
    t = model_override(h, model_id, "cache_type_" + kv)
    if t in CACHE_TYPES:
        return t
    t = model_field(h, model_id, "cache_type_" + kv) or ""
    if t in CACHE_TYPES:
        return t
    return "f16"


EXTRA_FLAGS = re.compile(r"(--[a-z0-9][a-z0-9-]*( [A-Za-z0-9._:,=/+-]+)?)( --[a-z0-9][a-z0-9-]*( [A-Za-z0-9._:,=/+-]+)?)*")


def valid_extra_flags(s: str) -> bool:
    return bool(s) and bool(EXTRA_FLAGS.fullmatch(s))


def model_mtp_sidecar(h: Halo, model_id: str) -> bool:
    return model_field(h, model_id, "mtp_sidecar") == "true"


def mtp_head_path(h: Halo, slot: str) -> str | None:
    sel = selected_for_slot(h, slot)
    mf = resolved_get(h, sel, "mtp_file")
    if mf is None:
        return None
    mpath = slot_model_path(h, slot)
    if mpath is None:
        return None
    directory = os.path.join(h.model_dir, slot_dir_of(h, mpath))
    p = os.path.join(directory, mf)
    if os.path.isfile(p):
        return p
    return first_named(directory, os.path.basename(mf))


def draft_dir(h: Halo, slot: str) -> str:
    return os.path.join(h.model_dir, owner_slot(h, slot), "draft")


def draft_path(h: Halo, slot: str, model_id: str) -> str | None:
    """The draft model's file in the slot's draft/ folder. Any .gguf there will
    do only while the draft has no resolved files (as for a main model): once
    its files are known, a stray file is not served as its drafter."""
    d = draft_dir(h, slot)
    found = model_path_in(h, d, model_id, False)
    if found or resolved_files(h, model_id):
        return found
    return model_path_in(h, d, model_id, True)


def model_has_mtp(h: Halo, model_id: str) -> bool:
    return bool(re.fullmatch(r"[1-9][0-9]*", model_field(h, model_id, "mtp") or ""))


def model_drafter(h: Halo, model_id: str) -> str:
    """The catalog drafter a model uses under 'auto' (a draft entry's id), or ""."""
    d = model_field(h, model_id, "drafter") or ""
    return d if d != "null" and model_exists(h, d) else ""


DRAFT_LABELS = {"dspark": "DSpark"}


def draft_spec_type(h: Halo, draft_id: str) -> str:
    """llama-server's --spec-type for a draft model: its catalog draft_type, else draft-simple."""
    t = model_field(h, draft_id, "draft_type") or ""
    return "draft-" + t if re.fullmatch(r"[a-z][a-z0-9]*", t) else "draft-simple"


def spec_label(h: Halo, model_id: str) -> str:
    """What 'auto' speculative decoding is for a model, for speed notes: MTP, DSpark, ..."""
    if model_has_mtp(h, model_id):
        return "MTP"
    d = model_drafter(h, model_id)
    if not d:
        return "MTP"
    t = model_field(h, d, "draft_type") or ""
    return DRAFT_LABELS.get(t, "its draft model")


def process_slots(h: Halo, slot: str) -> list[str]:
    """The active slots served by the same llama-server process as `slot`."""
    key = swap_key(h, slot)
    return [a for a in active_slots(h) if swap_key(h, a) == key] or [slot]


def process_spec(h: Halo, slots: list[str]) -> str:
    """A shared process takes the first explicit choice among its slots."""
    for s in slots:
        if slot_spec(h, s) != "auto":
            return slot_spec(h, s)
    return "auto"


def speed_note(h: Halo, model_id: str) -> str:
    """What follows a model's raw speed in summaries: its speeds served through
    the router (plain, and with its speculative decoding) when measured, else
    its MTP speed; "" when neither is known."""
    plain = model_field(h, model_id, "served_ts")
    spec = model_field(h, model_id, "served_spec_ts")
    label = spec_label(h, model_id)
    if plain or spec:
        parts = [p for p in (plain, "%s with %s" % (spec, label) if spec else "") if p]
        return " (served: %s)" % ", ".join(parts)
    mtp = model_field(h, model_id, "measured_mtp_ts")
    return " (%s with %s)" % (mtp, label) if mtp else ""


def slot_drafts_own(h: Halo, slot: str) -> bool:
    """Whether the process serving `slot` drafts with its model's own MTP layers
    or catalog drafter, the setup its served_spec_ts and measured_mtp_ts were
    measured with ('auto' unless HALO_MTP=0, or 'mtp')."""
    slots = process_slots(h, slot)
    spec = process_spec(h, slots)
    first = slots[0]
    sel = selected_for_slot(h, first)

    def mtp_ready() -> bool:
        # Embedded MTP layers are always there; a sidecar head must be on disk.
        return model_has_mtp(h, sel) and (not model_mtp_sidecar(h, sel) or mtp_head_path(h, first) is not None)

    def drafter_ready(d: str) -> bool:
        return bool(d) and draft_path(h, first, d) is not None

    own = model_drafter(h, sel)
    if spec == "mtp":
        return mtp_ready()
    if spec == "auto" and h.var("HALO_MTP") != "0":
        return mtp_ready() if model_has_mtp(h, sel) else drafter_ready(own)
    if spec.startswith("draft:"):
        # Naming the model's own catalog drafter runs the measured setup.
        return spec[len("draft:"):] == own and drafter_ready(own)
    return False


def slot_draft(h: Halo, slot: str) -> str:
    """The draft model the process serving `slot` loads: the one named by
    draft:<id>, or under 'auto' the catalog drafter of a model without MTP.
    Decided per process, exactly as spec_flags_for decides the flags."""
    slots = process_slots(h, slot)
    spec = process_spec(h, slots)
    if spec.startswith("draft:"):
        return spec[len("draft:"):]
    if spec == "auto" and h.var("HALO_MTP") != "0":
        sel = selected_for_slot(h, slots[0])
        if not model_has_mtp(h, sel):
            return model_drafter(h, sel)
    return ""


def draft_flags(h: Halo, first: str, sel: str, draft_id: str) -> str:
    dpath = draft_path(h, first, draft_id)
    if dpath is None:
        return ""
    dn = model_field(h, sel, "draft_n") or ""
    if not re.fullmatch(r"[1-9][0-9]*", dn):
        dn = "16"
    return ("\n      --spec-type %s\n      --spec-draft-model '%s'\n      --spec-draft-ngl 99"
            "\n      --spec-draft-n-max %s" % (draft_spec_type(h, draft_id), sq(dpath), dn))


def sq(path: str) -> str:
    """Escape for the single-quoted paths in the router config."""
    return path.replace("'", "'\\''")


def spec_flags_for(h: Halo, slots: list[str]) -> str:
    """Speculative-decoding flags for one serving process; a shared process
    takes the first explicit choice among its slots."""
    if not slots:
        return ""
    first = slots[0]
    spec = process_spec(h, slots)
    sel = selected_for_slot(h, first)
    if spec in ("auto", "mtp"):
        if spec == "auto" and h.var("HALO_MTP") == "0":
            return ""
        mtp = model_field(h, sel, "mtp") or ""
        if not re.fullmatch(r"[1-9][0-9]*", mtp):
            # No MTP layers: 'auto' uses the model's catalog drafter, if it has one.
            drafter = model_drafter(h, sel) if spec == "auto" else ""
            return draft_flags(h, first, sel, drafter) if drafter else ""
        if model_mtp_sidecar(h, sel):
            dpath = mtp_head_path(h, first)
            if dpath is None:
                return ""
            return ("\n      --spec-type draft-mtp\n      --spec-draft-model '%s'\n      --spec-draft-ngl 99"
                    "\n      --spec-draft-n-max %s" % (sq(dpath), mtp))
        return "\n      --spec-type draft-mtp\n      --spec-draft-n-max %s" % mtp
    if spec == "none":
        return ""
    if spec.startswith("ngram-"):
        return "\n      --spec-type %s" % spec
    if spec.startswith("draft:"):
        return draft_flags(h, first, sel, spec[len("draft:"):])
    return ""


def apikey_names(h: Halo) -> list[str]:
    try:
        if os.path.getsize(h.apikeys_file) == 0:
            return []
        with open(h.apikeys_file) as fh:
            lines = fh.read().splitlines()
    except OSError:
        return []
    out = []
    for line in lines:
        m = re.match(r"^HALO_KEY_([A-Za-z0-9_]*)=", line)
        if m:
            out.append(m.group(1))
    return out


def apikey_first(h: Halo) -> str:
    try:
        with open(h.apikeys_file) as fh:
            for line in fh.read().splitlines():
                m = re.match(r"^HALO_KEY_[A-Za-z0-9_]*=(.*)$", line)
                if m:
                    return m.group(1)
    except OSError:
        pass
    return ""


def lora_dir(h: Halo, slot: str) -> str:
    """Where an image or video slot's LoRAs go. Outside models/, so
    'models clean' never takes them for leftovers."""
    return os.path.join(h.data_dir, "loras", slot)


def lora_slot(h: Halo, slot: str) -> str:
    """The slot whose LoRA folder a router process uses: slots sharing a model
    share one process, which the router config starts with its first ready
    slot's folder."""
    key = swap_key(h, slot)
    for s in active_slots(h):
        if swap_key(h, s) == key and slot_model_path(h, s) is not None:
            return s
    return slot


def slot_server(h: Halo, slot: str) -> str:
    k = slot_kind(h, slot)
    return {"stt": "whisper-server", "image": "sd-server", "video": "sd-server"}.get(k, "")


def slot_server_missing(h: Halo, slot: str) -> str:
    srv = slot_server(h, slot)
    if srv and not os.access(os.path.join(h.bin_dir, srv), os.X_OK):
        return srv
    return ""


def server_build_hint(srv: str) -> str:
    return {"whisper-server": "halo setup --whisper-only", "sd-server": "halo setup --sd-only"}.get(srv, "")


def warn_missing_servers(h: Halo, slots: list[str] | None = None) -> None:
    for s in slots or h.slots:
        if is_none(selected_for_slot(h, s)):
            continue
        miss = slot_server_missing(h, s)
        if miss:
            h.out.warn("%s needs %s, which is not built yet. Build it with: %s" % (s, miss, server_build_hint(miss)))
