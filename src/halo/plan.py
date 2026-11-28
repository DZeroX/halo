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
NOTE = ("Heavy models swap with each other; one heavy, one fast and every aux model can be resident at once. "
        "KV is estimated from the GGUF header; compute buffers are a flat 1.5 GiB guess.")


def du_bytes(path: str) -> int:
    """du -sbL: apparent size, following symlinks."""
    total = 0
    seen = set()
    for root, _dirs, files in os.walk(path, followlinks=True):
        for n in files:
            p = os.path.join(root, n)
            try:
                st = os.stat(p)
            except OSError:
                continue
            if (st.st_dev, st.st_ino) in seen:
                continue
            seen.add((st.st_dev, st.st_ino))
            total += st.st_size
    try:
        total += os.stat(path).st_size
    except OSError:
        pass
    for root, dirs, _files in os.walk(path, followlinks=True):
        for d in dirs:
            try:
                total += os.stat(os.path.join(root, d)).st_size
            except OSError:
                pass
    return total


def gguf_info(h: Halo, path: str) -> dict[str, Any]:
    """The GGUF header facts the planner needs. Reading a header means walking
    the tokenizer's ~250k entries (about 150 ms), and a file's header never
    changes, so results are cached by path, size and modification time."""
    try:
        st = os.stat(path)
    except OSError:
        return {}
    cache_file = os.path.join(h.data_dir, "cache", "ggufinfo.json")
    ident = "%s|%d|%d" % (path, st.st_size, st.st_mtime_ns)
    cache: dict[str, Any] = {}
    try:
        with open(cache_file) as fh:
            cache = jsonfmt.load(fh)
        if isinstance(cache, dict) and isinstance(cache.get(ident), dict):
            return cache[ident]
    except (OSError, ValueError):
        cache = {}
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
    if not isinstance(cache, dict):
        cache = {}
    cache = {k: v for k, v in cache.items() if os.path.exists(k.split("|", 1)[0])}
    cache[ident] = info
    try:
        os.makedirs(os.path.dirname(cache_file), exist_ok=True)
        tmp = cache_file + ".%d.tmp" % os.getpid()
        with open(tmp, "w") as fh:
            fh.write(jsonfmt.compact(cache))
        os.replace(tmp, cache_file)
    except OSError:
        pass
    return info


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
            nbytes: Any = du_bytes(os.path.dirname(path))
            from_du = True
            rb = S.resolved_get(h, sel, "bytes")
            try:
                if rb and int(rb) > 0:
                    nbytes = int(rb)
                    from_du = False
            except ValueError:
                pass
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
        heads = info.get("kv_heads") or 0
        kv = None
        if layers > 0 and heads > 0:
            kv = jsonfmt.num(layers * heads * ctx * ((info.get("key_length") or 128) * TB.get(ck, 2)
                                                       + (info.get("value_length") or 128) * TB.get(cv, 2)))
        row = {"key": key, "model": sel, "group": group, "ctx": ctx, "weights": nbytes,
               "downloaded": path is not None, "kv": kv, "compute": jsonfmt.num(COMPUTE_GUESS),
               "arch": info.get("arch") or None, "kv_layers": layers, "layers": info.get("layers") or 0}
        row["total"] = jsonfmt.num(nbytes + (kv or 0) + COMPUTE_GUESS)
        keys.append(row)
    gtt = h.gtt_gib * 1073741824
    heavy = max([k["total"] for k in keys if k["group"] == "heavy"], default=0)
    fast = max([k["total"] for k in keys if k["group"] == "fast"], default=0)
    aux = sum(k["total"] for k in keys if k["group"] == "aux")
    worst = jsonfmt.num(heavy + fast + aux)
    return {"keys": keys, "gtt": gtt, "worst_case": worst, "headroom": jsonfmt.num(gtt - worst),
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
    fmt = "  %-22s %-6s %-9s %-9s %-9s %-9s %s"
    o.line(fmt % ("MODEL", "GROUP", "CONTEXT", "WEIGHTS", "KV", "TOTAL", ""))
    for k in doc["keys"]:
        kv = "?" if k["kv"] is None else S.human_gib(int(k["kv"]))
        o.line(fmt % (k["key"], k["group"], "%dK" % (k["ctx"] // 1024), S.human_gib(k["weights"]), kv,
                      S.human_gib(int(k["total"])), "" if k["downloaded"] else "not downloaded"))
    o.blank()
    worst = int(doc["worst_case"] // 1)
    head = int(doc["headroom"] // 1)
    if doc["fits"]:
        o.ok("worst case %s of %s GiB GTT; %s to spare" % (S.human_gib(worst), h.gtt_gib, S.human_gib(head)))
    else:
        o.bad("worst case %s exceeds %s GiB GTT by %s" % (S.human_gib(worst), h.gtt_gib, S.human_gib(abs(head))))
        o.note("Lower a context (halo config), quantize the KV cache (halo models flags <id> --set cache_type_k=q8_0),")
        o.note("or pick a smaller quant (halo models quants <slot>).")
    o.note("Heavy models swap; one heavy, one fast and every aux model can be resident at once.")
