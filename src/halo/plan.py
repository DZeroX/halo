"""halo plan: whether the selected models fit in GPU memory together."""

from __future__ import annotations

import os
import re
from typing import Any

from . import jsonfmt
from . import slots as S
from .context import Halo

# Bytes per element for each KV cache type.
TB = {"f32": 4, "f16": 2, "bf16": 2, "q8_0": 1.0625, "q5_0": 0.6875, "q5_1": 0.75,
      "q4_0": 0.5625, "q4_1": 0.625, "iq4_nl": 0.5625}
COMPUTE_GUESS = 1.5 * 1073741824
NOTE = ("One mode runs at a time: text (one heavy model, one fast model and every aux model), image or video "
        "(the generation model and the aux models). Image and video use their measured peak where the catalog has one. "
        "KV is estimated from the GGUF header; compute buffers are a flat 1.5 GiB guess.")


def du_bytes(path: str) -> int:
    """du -sbL: apparent size, following symlinks; each file once, plus the
    folders themselves, in one walk."""
    total = 0
    seen = set()
    try:
        total += os.stat(path).st_size
    except OSError:
        pass
    for root, dirs, files in os.walk(path, followlinks=True):
        for d in dirs:
            try:
                total += os.stat(os.path.join(root, d)).st_size
            except OSError:
                pass
        for n in files:
            try:
                st = os.stat(os.path.join(root, n))
            except OSError:
                continue
            if (st.st_dev, st.st_ino) in seen:
                continue
            seen.add((st.st_dev, st.st_ino))
            total += st.st_size
    return total


GGUFINFO_VERSION = "2"


def gguf_info(h: Halo, path: str) -> dict[str, Any]:
    """The GGUF header facts the planner needs. Reading a header means walking
    the tokenizer's ~250k entries (about 150 ms), and a file's header never
    changes, so results are cached by path, size and modification time."""
    try:
        st = os.stat(path)
    except OSError:
        return {}
    cache_file = os.path.join(h.data_dir, "cache", "ggufinfo.json")
    # The suffix is the reader's version: entries from an older reader (no
    # sliding-window or loop counts) are read again.
    ident = "%s|%d|%d|%s" % (path, st.st_size, st.st_mtime_ns, GGUFINFO_VERSION)
    # The file is read once per halo run, not once per model.
    cache = h.__dict__.get("_ggufinfo_cache")
    if cache is None:
        try:
            with open(cache_file) as fh:
                cache = jsonfmt.load(fh)
        except (OSError, ValueError):
            cache = {}
        if not isinstance(cache, dict):
            cache = {}
        h.__dict__["_ggufinfo_cache"] = cache
    if isinstance(cache.get(ident), dict):
        return cache[ident]
    from .settings import resolver
    r = resolver(h)
    try:
        if r is not None:
            info = r.gguf_info(path)
        else:
            import subprocess
            out = subprocess.run([h.resolver, "ggufinfo", path], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                 stderr=subprocess.DEVNULL)
            info = jsonfmt.loads(out.stdout.decode()) if out.returncode == 0 else {}
    except Exception:  # as `halo-resolve ggufinfo || echo '{}'`
        return {}
    if not isinstance(info, dict):
        return {}
    # Keep entries for files that still exist; add this one.
    cache = {k: v for k, v in cache.items()
             if k.endswith("|" + GGUFINFO_VERSION) and os.path.exists(k.split("|", 1)[0])}
    cache[ident] = info
    h.__dict__["_ggufinfo_cache"] = cache
    try:
        os.makedirs(os.path.dirname(cache_file), exist_ok=True)
        tmp = cache_file + ".%d.tmp" % os.getpid()
        with open(tmp, "w") as fh:
            fh.write(jsonfmt.compact(cache))
        os.replace(tmp, cache_file)
    except OSError:
        pass
    return info


def kv_bytes(info: dict[str, Any], ctx: int, ck: str, cv: str, ub: int) -> float | None:
    """KV cache bytes from GGUF header facts: full-attention layers hold ctx
    tokens; sliding-window layers the window plus one batch, as llama.cpp
    sizes them (padded to 256 cells), never more than ctx. None when the
    header does not say."""
    layers = info.get("kv_layers") or 0
    heads = info.get("kv_heads") or 0
    if layers <= 0 or heads <= 0:
        return None
    per_token = heads * ((info.get("key_length") or 128) * TB.get(ck, 2)
                         + (info.get("value_length") or 128) * TB.get(cv, 2))
    swa_cells = 0
    swa, swa_layers = info.get("sliding_window") or 0, info.get("swa_layers") or 0
    if swa > 0 and swa_layers > 0:
        swa_cells = min(ctx, -(-(swa + ub) // 256) * 256)
    return per_token * (layers * ctx + swa_layers * swa_cells)


def compute_guess(ub: int) -> float:
    """llama.cpp's compute buffers grow with the physical batch: about 1.5 GiB
    at its default of 512, measured 3.3 GiB for Inkling 2 at 1024."""
    return COMPUTE_GUESS * max(1.0, ub / 512)


def served_ubatch(h: Halo, model_id: str) -> int:
    """The --ubatch-size the model is served with: its override, HALO_UBATCH,
    else llama.cpp's default of 512."""
    for v in (S.model_override(h, model_id, "ubatch"), h.var("HALO_UBATCH")):
        if v and v.isdigit() and int(v) > 0:
            return int(v)
    return 512


def draft_bytes(h: Halo, slot: str, downloaded: bool) -> tuple[int, str]:
    """Weights of the draft model the slot's process loads (a DSpark head or a
    draft:<id> model) and its path. For a downloaded model only a drafter on
    disk counts: without it the router serves the model without drafting. For
    a model still to download, its drafter's resolved or catalog size."""
    d = S.slot_draft(h, slot)
    if not d:
        return 0, ""
    p = S.draft_path(h, slot, d)
    if p:
        try:
            return os.path.getsize(p), p
        except OSError:
            return 0, ""
    if downloaded:
        return 0, ""
    for v in (S.resolved_get(h, d, "bytes"), S.model_field(h, d, "bytes")):
        if v and v.isdigit():
            return int(v), ""
    return 0, ""


def plan_doc(h: Halo, ctx_override: str, only_keys: set[str] | None = None) -> dict[str, Any]:
    """Memory per serving process and the worst case. only_keys limits it to
    those processes (the router config's, when deciding what to preload)."""
    keys: list[dict[str, Any]] = []
    seen: set[str] = set()
    active = S.active_slots(h)
    for slot in active:
        key = S.swap_key(h, slot)
        if key in seen or (only_keys is not None and key not in only_keys):
            continue
        seen.add(key)
        sel = S.selected_for_slot(h, slot)
        kind = S.slot_kind(h, slot)
        # The process's group, decided as the router config decides it, so
        # the plan counts each process where llama-swap actually puts it.
        group = "heavy"
        ctx = 0
        for s2 in active:
            if S.swap_key(h, s2) != key:
                continue
            g2 = S.slot_group(h, s2)
            if g2 in ("fast", "aux"):
                group = g2
            c2 = int(h.var("HALO_CTX_FAST") or 0) if g2 == "fast" else 8192 if g2 == "aux" else int(h.var("HALO_CTX_HEAVY") or 0)
            if S.slot_kind(h, s2) != "chat":
                c2 = 8192
            if c2 > ctx:
                ctx = c2
        o_ctx = S.model_override(h, sel, "ctx")
        if re.fullmatch(r"[0-9]+", o_ctx):
            ctx = int(o_ctx)
        if ctx_override:
            ctx = int(ctx_override)
        ck = S.model_cache_type(h, sel, "k")
        cv = S.model_cache_type(h, sel, "v")
        info: dict[str, Any] = {}
        path = S.slot_model_path(h, slot)
        from_du = False
        if path is not None:
            # The resolved size when there is one; walking the folder only otherwise.
            rb = S.resolved_get(h, sel, "bytes")
            try:
                nbytes: Any = int(rb) if rb and int(rb) > 0 else None
            except ValueError:
                nbytes = None
            from_du = nbytes is None
            if from_du:
                nbytes = du_bytes(os.path.dirname(path))
            if kind != "stt":
                info = gguf_info(h, path)
        else:
            rb = S.resolved_get(h, sel, "bytes")
            nbytes = jsonfmt.loads(rb) if rb else 0
        if not isinstance(nbytes, (int, float)) or isinstance(nbytes, bool):
            nbytes = 0
        dbytes, dpath = draft_bytes(h, slot, path is not None)
        # Sized from the model's folder (no resolved size), that folder's draft/
        # is already counted.
        if not (from_du and dpath and path is not None
                and dpath.startswith(os.path.join(os.path.dirname(path), ""))):
            nbytes += dbytes
        layers = info.get("kv_layers") or 0
        # --ubatch-size is a llama-server setting; whisper and sd servers keep the base guess.
        ub = served_ubatch(h, sel) if kind not in ("stt",) + S.GEN_KINDS else 512
        kv = kv_bytes(info, ctx, ck, cv, ub)
        compute = compute_guess(ub)
        # A drafter runs a context of its own: its KV cache (f16, llama.cpp's
        # default for the draft) at the same size, and its compute buffers.
        if dpath:
            dinfo = gguf_info(h, dpath)
            dkv = kv_bytes(dinfo, ctx, "f16", "f16", ub)
            if dkv is not None:
                kv = (kv or 0) + dkv
            compute += compute_guess(ub)
        row = {"key": key, "model": sel, "group": group, "ctx": ctx, "weights": nbytes,
               "downloaded": path is not None, "kv": jsonfmt.num(kv) if kv is not None else None,
               "compute": jsonfmt.num(compute),
               "arch": info.get("arch") or None, "kv_layers": layers, "layers": info.get("layers") or 0}
        total = nbytes + (kv or 0) + compute
        mode = kind if kind in S.GEN_KINDS else "text"
        if mode != "text":
            # Generation working memory grows with the picture or clip, so a
            # measured peak at the model's default size beats the guess.
            peak = S.model_field(h, sel, "peak_gib")
            try:
                total = max(total, float(peak) * 1073741824) if peak else total
            except ValueError:
                pass
        row["mode"] = mode
        row["kind"] = kind
        row["total"] = jsonfmt.num(total)
        keys.append(row)
    gtt = h.gtt_gib * 1073741824
    # The router runs one mode at a time. Text: one heavy, one fast and the
    # small aux models; image or video: the largest such model and the aux.
    text = [k for k in keys if k["mode"] == "text"]
    # The small helpers (embedding, rerank, speech) stay in every mode; a chat
    # model in the aux group only in text mode.
    helpers = sum(k["total"] for k in text if k["group"] == "aux" and k["kind"] != "chat")
    chat_aux = sum(k["total"] for k in text if k["group"] == "aux" and k["kind"] == "chat")
    modes: dict[str, Any] = {}
    if text:
        heavy = max([k["total"] for k in text if k["group"] == "heavy"], default=0)
        fast = max([k["total"] for k in text if k["group"] == "fast"], default=0)
        modes["text"] = jsonfmt.num(heavy + fast + helpers + chat_aux)
    for m in S.GEN_KINDS:
        gen = [k["total"] for k in keys if k["mode"] == m]
        if gen:
            modes[m] = jsonfmt.num(max(gen) + helpers)
    worst = jsonfmt.num(max(modes.values(), default=0))
    return {"keys": keys, "gtt": gtt, "modes": modes, "worst_case": worst, "headroom": jsonfmt.num(gtt - worst),
            "fits": worst <= gtt, "note": NOTE}


def cmd_plan(h: Halo, args: list[str]) -> None:
    o = h.out
    h.require_catalog()
    ctx_override = ""
    if args and args[0] == "--ctx":
        ctx_override = args[1] if len(args) > 1 else ""
        if not re.fullmatch(r"[0-9]+", ctx_override):
            raise o.usage("--ctx takes a token count")
    elif args and args[0] != "":
        raise o.usage("usage: halo plan [--ctx N]")
    doc = plan_doc(h, ctx_override)
    if h.json:
        o.line(jsonfmt.pretty(doc))
        return
    # The name column fits the longest model name, so long ids stay aligned.
    width = max([22] + [len(k["key"]) for k in doc["keys"]])
    fmt = "  %-" + str(width) + "s %-6s %-9s %-9s %-9s %-9s %s"
    o.line(fmt % ("MODEL", "GROUP", "CONTEXT", "WEIGHTS", "KV", "TOTAL", ""))
    for k in doc["keys"]:
        text = k["mode"] == "text"
        # Image and video models have no context window or KV cache.
        kv = "-" if not text else "?" if k["kv"] is None else S.human_gib(int(k["kv"]))
        ctx = "%dK" % (k["ctx"] // 1024) if text else "-"
        o.line(fmt % (k["key"], k["group"] if text else k["mode"], ctx, S.human_gib(k["weights"]), kv,
                      S.human_gib(int(k["total"])), "" if k["downloaded"] else "not downloaded"))
    o.blank()
    if len(doc["modes"]) > 1:
        for m, n in doc["modes"].items():
            o.line("  %-6s mode %s" % (m, S.human_gib(int(n))))
        o.blank()
    worst = int(doc["worst_case"] // 1)
    head = int(doc["headroom"] // 1)
    if doc["fits"]:
        o.ok("worst case %s of %s GiB GTT; %s to spare" % (S.human_gib(worst), h.gtt_gib, S.human_gib(head)))
    else:
        o.bad("worst case %s exceeds %s GiB GTT by %s" % (S.human_gib(worst), h.gtt_gib, S.human_gib(abs(head))))
        o.note("Lower a context (halo config), quantize the KV cache (halo models flags <id> --set cache_type_k=q8_0),")
        o.note("or pick a smaller quant (halo models quants <slot>).")
    o.note("One mode runs at a time: text (one heavy, one fast and the aux models), image or video.")
