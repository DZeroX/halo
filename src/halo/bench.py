"""Benchmarks: halo bench [slot] [--save-pp], bench history, bench-ctx.

Runs llama-bench on the downloaded weights with the KV cache type and
ubatch the model is served with, and appends every result to bench.jsonl.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
import time

from . import jsonfmt, router
from . import slots as S
from .context import Halo
from .hubcmds import jq_round, read_jsonl


def bench_flags(h: Halo, sel: str) -> list[str]:
    flags = ["-ctk", S.model_cache_type(h, sel, "k"), "-ctv", S.model_cache_type(h, sel, "v")]
    ub = S.model_override(h, sel, "ubatch")
    if not re.fullmatch(r"[1-9][0-9]*", ub):
        ub = h.var("HALO_UBATCH")
    if re.fullmatch(r"[1-9][0-9]*", ub):
        flags += ["-ub", ub]
    return flags


def bench_record(h: Halo, kind: str, slot: str, sel: str, lines: list[str]) -> None:
    quant = S.resolved_get(h, sel, "quant") or ""
    os.makedirs(h.data_dir, exist_ok=True)
    for line in lines:
        if not line:
            continue
        try:
            r = jsonfmt.loads(line)
            if not isinstance(r, dict):
                raise ValueError
        except ValueError:
            continue

        def g(k, d, r=r):
            v = r.get(k)
            return v if v is not None and v is not False else d
        rec = {"ts": int(time.time()), "kind": kind, "slot": slot, "model": sel, "quant": quant or None,
               "llama_cpp": g("build_commit", None), "n_prompt": g("n_prompt", 0), "n_gen": g("n_gen", 0),
               "n_depth": g("n_depth", 0), "avg_ts": g("avg_ts", 0), "stddev_ts": g("stddev_ts", 0),
               "cache_type_k": g("type_k", None), "cache_type_v": g("type_v", None), "n_ubatch": g("n_ubatch", None)}
        text = jsonfmt.compact(rec)
        with open(h.bench_history, "a") as fh:
            fh.write(text + "\n")
        h.out.event("bench_row", rec)


def refuse_if_loaded(h: Halo, slot: str) -> None:
    o = h.out
    key = S.swap_key(h, slot)
    body = router.get(h, "/running", 3)
    try:
        doc = jsonfmt.loads(body) if body else None
    except ValueError:
        doc = None
    running = doc.get("running") if isinstance(doc, dict) else None
    if isinstance(running, list) and any(isinstance(r, dict) and r.get("model") == key for r in running):
        o.warn("%s is currently loaded by the router" % slot)
        o.note("Benchmarking now would hold two copies in memory at once.")
        o.note("Run 'halo unload %s' first (or 'halo stop'), then benchmark." % slot)
        raise o.die("refusing to benchmark against a loaded model")


def cmd_bench(h: Halo, args: list[str]) -> None:
    from .lock import with_lock
    o = h.out
    if args and args[0] == "history":
        bench_history(h, args[1:])
        return
    if args and args[0] == "sweep":
        with_lock(h, bench_sweep, h, args[1:])
        return
    # Under halo's lock, like every command that loads weights: 'models rm'
    # or a pull cannot touch the files mid-run, and 'halo start' cannot bring
    # the router up beside it. The GUI queues benchmarks with the other
    # locked commands and offers "run when free" on exit 75.
    with_lock(h, bench_run, h, args)


def bench_run(h: Halo, args: list[str]) -> None:
    from .lock import with_lock
    o = h.out
    o.stream = True
    slot = ""
    save_pp = False
    for a in args:
        if a == "--save-pp":
            save_pp = True
        elif a.startswith("-"):
            raise o.usage("unknown option: %s  (try: halo help bench)" % a)
        else:
            slot = a
    slot = slot or "coder"
    h.require_catalog()
    S.require_slot(h, slot)
    path = S.slot_model_path(h, slot)
    if path is None:
        raise o.die("nothing downloaded for slot '%s'" % slot)
    sel = S.selected_for_slot(h, slot)
    refuse_if_loaded(h, slot)
    o.say("Benchmarking %s (%s)" % (slot, sel))
    o.note("Catalog speeds were measured on a Flow Z13 with this same tg128 test.")
    o.note("Nothing prints until the first result row completes - allow several minutes.")
    env = dict(os.environ)
    env["AMD_VULKAN_ICD"] = "RADV"
    argv = [os.path.join(h.bin_dir, "llama-bench"), "-m", path, "-p", "512", "-n", "128", "-r", "3", "--flash-attn", "on",
            *bench_flags(h, sel)]
    sys.stdout.flush()
    with tempfile.TemporaryFile() as err:
        try:
            if h.json:
                r = subprocess.run(argv + ["-o", "jsonl"], stdout=subprocess.PIPE, stderr=err, env=env)
                out_lines = r.stdout.decode("utf-8", "replace").splitlines()
            else:
                # The table goes to the terminal as before; a JSON copy goes to
                # stderr for the history, mixed with Vulkan's log lines.
                r = subprocess.run(argv + ["-oe", "jsonl"], stderr=err, env=env)
                out_lines = []
            rc = r.returncode
        except OSError:
            rc, out_lines = 127, []
        err.seek(0)
        err_lines = err.read().decode("utf-8", "replace").splitlines()
    if not h.json:
        out_lines = [ln for ln in err_lines if ln.startswith("{")]
    if rc != 0:
        tail = [ln for ln in err_lines if not ln.startswith("{")][-5:]
        if tail:
            sys.stderr.write("\n".join(tail) + "\n")
        raise o.die("llama-bench failed (exit %d)" % rc)
    bench_record(h, "bench", slot, sel, out_lines)
    if save_pp:
        pps = []
        for ln in out_lines:
            try:
                d = jsonfmt.loads(ln)
            except ValueError:
                continue
            if isinstance(d, dict) and isinstance(d.get("n_prompt"), (int, float)) and d["n_prompt"] > 0:
                pps.append(d)
        pp = pps[-1].get("avg_ts") if pps else None
        if isinstance(pp, (int, float)) and int(pp // 1) > 0:
            from . import files
            v = str(int(pp // 1))
            with_lock(h, files.set_config_var, h, "HALO_MEASURED_PP", v)
            o.ok("saved HALO_MEASURED_PP=%s; fill-time hints now use it" % v)
    o.note("Saved to the bench history: halo bench history")


def bench_history(h: Halo, args: list[str]) -> None:
    o = h.out
    slot = args[0] if args else ""
    if slot:
        S.require_slot(h, slot)
    try:
        empty = os.path.getsize(h.bench_history) == 0
    except OSError:
        empty = True
    if empty:
        if h.json:
            o.line('{"runs": []}')
        else:
            o.note("no benchmarks recorded yet")
        return
    runs = read_jsonl(h.bench_history)
    if h.json:
        o.line(jsonfmt.pretty({"runs": [r for r in runs if not slot or (isinstance(r, dict) and r.get("slot") == slot)]}))
        return
    fmt = "  %-16s %-9s %-7s %-20s %-12s %-5s %-9s %-7s %s"
    o.line(fmt % ("DATE", "KIND", "SLOT", "MODEL", "QUANT", "KV", "TEST", "DEPTH", "T/S"))
    t = jsonfmt.text
    for r in runs:
        if not isinstance(r, dict) or (slot and r.get("slot") != slot):
            continue
        try:
            date = time.strftime("%Y-%m-%d %H:%M", time.localtime(r.get("ts") or 0))
        except (TypeError, ValueError, OverflowError):
            continue
        test = ("pp%s" % t(r.get("n_prompt"))) if (r.get("n_prompt") or 0) > 0 else "tg%s" % t(r.get("n_gen"))
        ts = jsonfmt.num(jq_round((r.get("avg_ts") or 0) * 10) / 10)
        q = r.get("quant")
        kv = r.get("cache_type_k")
        o.line(fmt % (date, t(r.get("kind")), t(r.get("slot")), t(r.get("model")), t(q) if q not in (None, False) else "-",
                      t(kv) if kv not in (None, False) else "f16", test, t(r.get("n_depth")), t(ts)))


def fmt_duration(s: int) -> str:
    return "%ss" % s if s < 60 else "%dm %02ds" % (s // 60, s % 60)


def cmd_bench_ctx(h: Halo, args: list[str]) -> None:
    """halo bench-ctx, under the lock as halo bench is."""
    from .lock import with_lock
    with_lock(h, bench_ctx_run, h, args)


def bench_ctx_run(h: Halo, args: list[str]) -> None:
    from .diskcmds import du_b
    o = h.out
    slot = args[0] if args else "coder"
    S.require_slot(h, slot)
    path = S.slot_model_path(h, slot)
    if path is None:
        raise o.die("nothing downloaded for slot '%s'" % slot)
    sel = S.selected_for_slot(h, slot)
    refuse_if_loaded(h, slot)
    sizes = list(args[1:]) or h.var("HALO_CTX_SIZES").split()
    if not sizes:
        raise o.die("no context sizes to test (HALO_CTX_SIZES is empty)")
    model_bytes = du_b(os.path.dirname(path))
    free_gib = h.gtt_gib - model_bytes // 1073741824
    o.say("Context benchmark: %s (%s)" % (slot, sel))
    o.note("Model is %s; about %s GiB left for KV cache." % (S.human_gib(model_bytes), free_gib))
    o.note("Each size loads the model again. Budget several minutes per size.")
    o.blank()
    fmt = "  %-10s %-12s %-12s %-14s %s"
    if not h.json:
        o.line(fmt % ("CONTEXT", "PREFILL", "DECODE", "FILL TIME", "NOTE"))
        o.line(fmt % ("-------", "-------", "------", "---------", "----"))
    idx = 0
    total = len(sizes)
    env = dict(os.environ)
    env["AMD_VULKAN_ICD"] = "RADV"
    for size_t in sizes:
        if not re.fullmatch(r"[0-9]+", size_t) or int(size_t) < 512:
            o.warn("skipping invalid size: %s" % size_t)
            continue
        size = int(size_t)
        idx += 1
        started = time.monotonic()
        if h.json:
            o.event("ctx_start", {"index": idx, "of": total, "size": size})
        else:
            o.line("  %s[%d/%d]%s %sK context: loading model and running benchmark..." % (o.CYAN, idx, total, o.RESET,
                                                                                        size // 1024))
        argv = [os.path.join(h.bin_dir, "llama-bench"), "--model", path, "-p", "512", "-n", "64", "-d", str(size),
                "-r", "1", "--flash-attn", "on", *bench_flags(h, sel), "-o", "json"]
        sys.stdout.flush()
        try:
            r = subprocess.run(argv, capture_output=True, env=env)
            rc, out, err = r.returncode, r.stdout.decode("utf-8", "replace"), r.stderr.decode("utf-8", "replace")
        except OSError:
            rc, out, err = 127, "", ""
        elapsed = int(time.monotonic() - started)
        if not h.json:
            o.line("  %s        finished in %s%s" % (o.DIM, fmt_duration(elapsed), o.RESET))
        try:
            doc = jsonfmt.loads(out) if out.strip() else None
        except ValueError:
            doc = None
        if doc is None or doc is False:
            reason = next((ln for ln in err.splitlines() if ln and not ln.lower().startswith("ggml_vulkan")), "")
            reason = reason or "exit code %d, no output" % rc
            o.event("ctx_row", {"size": size, "error": reason})
            if h.json:
                continue
            o.line(fmt % ("%dK" % (size // 1024), "-", "-", "-", reason[:44]))
            continue
        rows = doc if isinstance(doc, list) else []
        pps = [x for x in rows if isinstance(x, dict) and (x.get("n_prompt") or 0) > 0]
        tgs = [x for x in rows if isinstance(x, dict) and (x.get("n_gen") or 0) > 0]
        pp = pps[-1].get("avg_ts") if pps and pps[-1].get("avg_ts") not in (None, False) else 0
        tg = tgs[-1].get("avg_ts") if tgs and tgs[-1].get("avg_ts") not in (None, False) else 0
        bench_record_silent(h, "bench-ctx", slot, sel, [jsonfmt.compact(x) for x in rows])
        if not pp > 0:
            o.event("ctx_row", {"size": size, "error": "no usable timing returned"})
            if h.json:
                continue
            o.line(fmt % ("%dK" % (size // 1024), "-", "-", "-", "no usable timing returned"))
            continue
        fill_s = int(round_half_even(size / pp))
        status = ("comfortable" if fill_s <= 60 else "noticeable" if fill_s <= 180
                  else "painful" if fill_s <= 420 else "impractical")
        o.event("ctx_row", {"size": size, "pp": pp, "tg": tg, "fill_s": fill_s, "status": status})
        if h.json:
            continue
        o.line(fmt % ("%dK" % (size // 1024), "%.0f t/s" % pp, "%.1f t/s" % tg, fmt_duration(fill_s), status))
    o.blank()
    o.note("FILL TIME is how long a full context takes to ingest before the first")
    o.note("token appears. Pick the largest size whose wait you accept, then set it:")
    o.note("  halo config    # HALO_CTX_HEAVY=<tokens>")


def round_half_even(x: float) -> float:
    """awk's printf "%.0f": round half to even."""
    return float("%.0f" % x)


def bench_record_silent(h: Halo, kind: str, slot: str, sel: str, lines: list[str]) -> None:
    """bench_record with its events discarded (bash ran it >/dev/null)."""
    real = sys.stdout
    sys.stdout = open(os.devnull, "w")
    try:
        bench_record(h, kind, slot, sel, lines)
    finally:
        sys.stdout.close()
        sys.stdout = real


# -- bench sweep ----------------------------------------------------------------------

SWEEP_UBATCH = (512, 1024, 2048)
SWEEP_KV = ("f16", "q8_0")
# What the score stands for: one agent turn, an 8K-token prompt read and a
# 512-token answer written. Lower is better.
TURN_PROMPT, TURN_ANSWER = 8192, 512


def bench_sweep(h: Halo, args: list[str]) -> None:
    """halo bench sweep [slot] [--depth N] [--apply]: llama-bench over
    ubatch x KV cache type, ranked by the time of a typical agent turn."""
    from . import modelcmds
    from .lock import with_lock
    o = h.out
    o.stream = True
    slot, apply, depth = "", False, "0"
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--apply":
            apply = True
        elif a == "--depth":
            if i + 1 >= len(args) or not re.fullmatch(r"[0-9]+", args[i + 1]):
                raise o.usage("--depth takes a token count")
            i += 1
            depth = args[i]
        elif a.startswith("-"):
            raise o.usage("usage: halo bench sweep [slot] [--depth N] [--apply]")
        else:
            slot = a
        i += 1
    slot = slot or "coder"
    h.require_catalog()
    S.require_slot(h, slot)
    path = S.slot_model_path(h, slot)
    if path is None:
        raise o.die("nothing downloaded for slot '%s'" % slot)
    sel = S.selected_for_slot(h, slot)
    refuse_if_loaded(h, slot)
    o.say("Sweeping %s (%s): ubatch %s x KV cache %s" % (slot, sel, "/".join(map(str, SWEEP_UBATCH)), "/".join(SWEEP_KV)))
    o.note("%s runs of llama-bench%s; this takes a while." % (len(SWEEP_UBATCH) * len(SWEEP_KV),
                                                            " at depth %s" % depth if depth != "0" else ""))
    env = dict(os.environ)
    env["AMD_VULKAN_ICD"] = "RADV"
    results: dict[tuple[int, str], dict[str, float]] = {}
    for kv in SWEEP_KV:
        argv = [os.path.join(h.bin_dir, "llama-bench"), "-m", path, "-p", "512", "-n", "128", "-r", "2",
                "--flash-attn", "on", "-ctk", kv, "-ctv", kv, "-ub", ",".join(map(str, SWEEP_UBATCH)),
                "-d", depth, "-o", "jsonl"]
        sys.stdout.flush()
        try:
            r = subprocess.run(argv, capture_output=True, env=env)
        except OSError as e:
            raise o.die("could not run llama-bench: %s" % e) from None
        if r.returncode != 0:
            tail = [ln for ln in r.stderr.decode("utf-8", "replace").splitlines() if ln.strip()][-3:]
            o.bad("llama-bench with KV %s failed: %s" % (kv, tail[-1] if tail else "exit %d" % r.returncode))
            continue
        lines = r.stdout.decode("utf-8", "replace").splitlines()
        bench_record(h, "sweep", slot, sel, lines)
        for ln in lines:
            try:
                d = jsonfmt.loads(ln)
            except ValueError:
                continue
            if not isinstance(d, dict):
                continue
            ub = int(d.get("n_ubatch") or 0)
            e = results.setdefault((ub, kv), {})
            if (d.get("n_prompt") or 0) > 0:
                e["pp"] = float(d.get("avg_ts") or 0)
            elif (d.get("n_gen") or 0) > 0:
                e["tg"] = float(d.get("avg_ts") or 0)
    rows = []
    for (ub, kv), e in results.items():
        if e.get("pp", 0) > 0 and e.get("tg", 0) > 0:
            rows.append({"ubatch": ub, "kv": kv, "pp": round(e["pp"], 1), "tg": round(e["tg"], 1),
                         "turn_s": round(TURN_PROMPT / e["pp"] + TURN_ANSWER / e["tg"], 2)})
    if not rows:
        raise o.die("no usable results")
    rows.sort(key=lambda x: x["turn_s"])
    best = rows[0]
    cur_kv = S.model_cache_type(h, sel, "k")
    cur_ub = S.model_override(h, sel, "ubatch") or h.var("HALO_UBATCH") or "default"
    o.event("sweep", {"slot": slot, "model": sel, "results": rows, "best": best})
    if not h.json:
        fmt = "  %-8s %-6s %-12s %-12s %s"
        o.line(fmt % ("UBATCH", "KV", "PREFILL", "DECODE", "8K PROMPT + 512 OUT"))
        for x in rows:
            o.line(fmt % (x["ubatch"], x["kv"], "%.0f t/s" % x["pp"], "%.1f t/s" % x["tg"],
                          "%.1fs%s" % (x["turn_s"], "   best" if x is best else "")))
    o.note("Served now with ubatch %s, KV cache %s." % (cur_ub, cur_kv))
    if apply:
        with_lock(h, modelcmds.models_flags_set, h,
                  [sel, "--set", "ubatch=%d" % best["ubatch"], "--set", "cache_type_k=%s" % best["kv"],
                   "--set", "cache_type_v=%s" % best["kv"]])
    else:
        o.note("Apply the best with: halo bench sweep %s --apply  (or halo models flags %s --set ...)" % (slot, sel))
