#!/usr/bin/env python3
"""Tests for halo-resolve: quant parsing, selection, pagination, and edge cases."""
# Load halo-resolve as a module without executing its __main__ block.
# The file has no .py extension, so we must provide a loader explicitly.
import importlib.machinery
import importlib.util
import os
import sys

_loader = importlib.machinery.SourceFileLoader("hr", "halo-resolve")
_spec = importlib.util.spec_from_loader("hr", _loader)
hr = importlib.util.module_from_spec(_spec)
try:
    _spec.loader.exec_module(hr)
except SystemExit:
    pass

p = f = 0

def t(name, got, want):
    global p, f
    if got == want:
        print(f"  PASS  {name}")
        p += 1
    else:
        print(f"  FAIL  {name}: got {got!r} want {want!r}")
        f += 1


# --- quant extraction ---
t("UD prefix wins over Q4_K", hr.quant_of("Qwen3-Coder-Next-UD-Q4_K_XL-00001-of-00002.gguf"), "UD-Q4_K_XL")
t("plain Q4_K_M",            hr.quant_of("GLM-4.7-Flash-Q4_K_M.gguf"), "Q4_K_M")
t("IQ4_XS",                  hr.quant_of("model-IQ4_XS.gguf"), "IQ4_XS")
t("MXFP4",                   hr.quant_of("gpt-oss-120b-MXFP4-00001-of-00003.gguf"), "MXFP4")
t("BF16",                    hr.quant_of("Laguna-XS-2.1-BF16.gguf"), "BF16")
t("unknown returns None",    hr.quant_of("readme-weights.gguf"), None)
t("lowercase filename",      hr.quant_of("model-q8_0.gguf"), "Q8_0")

# --- quant extraction: substring matching edge cases (fixed) ---
t("Q2_K_S is not Q2_K",      hr.quant_of("model-Q2_K_S.gguf"), None)
t("UD-IQ1_M not IQ1_M",      hr.quant_of("model-UD-IQ1_M.gguf"), "UD-IQ1_M")
t("F32 recognised",          hr.quant_of("model-F32.gguf"), "F32")
t("Q3_K_S not a known quant", hr.quant_of("model-Q3_K_S.gguf"), None)
t("Q5_K_S correct",          hr.quant_of("model-Q5_K_S.gguf"), "Q5_K_S")
t("Q4_K_S correct",          hr.quant_of("model-Q4_K_S.gguf"), "Q4_K_S")
t("Q4_0 correct",            hr.quant_of("model-Q4_0.gguf"), "Q4_0")
t("UD-Q6_K_XL",              hr.quant_of("model-UD-Q6_K_XL.gguf"), "UD-Q6_K_XL")
t("IQ2_XXS",                 hr.quant_of("model-IQ2_XXS.gguf"), "IQ2_XXS")
t("IQ3_XXS",                 hr.quant_of("model-IQ3_XXS.gguf"), "IQ3_XXS")
t("IQ4_NL",                  hr.quant_of("model-IQ4_NL.gguf"), "IQ4_NL")
t("UD-Q2_K_XL",              hr.quant_of("model-UD-Q2_K_XL.gguf"), "UD-Q2_K_XL")
t("UD-Q3_K_XL",              hr.quant_of("model-UD-Q3_K_XL.gguf"), "UD-Q3_K_XL")
t("UD-IQ1_M",                hr.quant_of("model-UD-IQ1_M.gguf"), "UD-IQ1_M")

# --- shard grouping sums sizes ---
files = [("a-UD-Q4_K_XL-00001-of-00002.gguf", 10), ("a-UD-Q4_K_XL-00002-of-00002.gguf", 15),
         ("a-Q8_0.gguf", 100)]
g = hr.group_by_quant(files)
t("shards summed", g["UD-Q4_K_XL"]["bytes"], 25)
t("shard file count", len(g["UD-Q4_K_XL"]["files"]), 2)
t("single file", g["Q8_0"]["bytes"], 100)

# --- projector files attached to every quant ---
proj_files = [("model-Q4_K_M.gguf", 100), ("mmproj-f16.gguf", 5)]
gp = hr.group_by_quant(proj_files)
t("projector attached to quant", "mmproj-f16.gguf" in gp["Q4_K_M"]["files"], True)
t("projector size added", gp["Q4_K_M"]["bytes"], 105)

# --- selection honours rank + budget ---
t("picks best that fits", hr.choose_quant(g, 50)[0], "UD-Q4_K_XL")
t("generous budget still stops at ceiling", hr.choose_quant(g, 200)[0], "UD-Q4_K_XL")
t("raising the ceiling reaches Q8", hr.choose_quant(g, 200, None, "Q8_0")[0], "Q8_0")
t("falls back to smallest", hr.choose_quant(g, 5)[0], "UD-Q4_K_XL")
t("fallback reason", hr.choose_quant(g, 5)[1], "nothing fits; smallest shown")
t("pin honoured", hr.choose_quant(g, 200, "UD-Q4_K_XL")[0], "UD-Q4_K_XL")
t("pin over budget flagged", hr.choose_quant(g, 5, "Q8_0")[1], "pinned, over budget")
t("empty groups", hr.choose_quant({}, 100)[0], None)

# --- Link header pagination ---
t("next page parsed", hr.next_page_url('<https://x/p2>; rel="next"'), "https://x/p2")
t("no next", hr.next_page_url('<https://x/p1>; rel="prev"'), None)
t("no header", hr.next_page_url(None), None)
t("multiple links in header", hr.next_page_url('<https://x/p1>; rel="prev", <https://x/p2>; rel="next"'), "https://x/p2")
t("no rel attribute", hr.next_page_url('<https://x/p1>'), None)
t("rel in second segment", hr.next_page_url('<https://x/p2>; type="text/html"; rel="next"'), "https://x/p2")
t("rel single quotes", hr.next_page_url("<https://x/p2>; rel='next'"), "https://x/p2")
t("rel no quotes", hr.next_page_url('<https://x/p2>; rel=next'), "https://x/p2")

# --- unquantized formats must not be auto-selected (bandwidth-bound hardware) ---
G = lambda **kw: {k: {"files": [], "bytes": v} for k, v in kw.items()}
gq = G(BF16=54*1024**3, Q8_0=28*1024**3)
t("BF16 skipped when quantized exists", hr.choose_quant(gq, 67*1024**3)[0], "Q8_0")
t("BF16 selectable by pin", hr.choose_quant(gq, 67*1024**3, "BF16")[0], "BF16")
t("BF16-only repo still resolves", hr.choose_quant(G(BF16=10*1024**3), 67*1024**3)[0], "BF16")
t("BF16-only reason is explicit", hr.choose_quant(G(BF16=10*1024**3), 67*1024**3)[1], "only unquantized available")
t("F16 also skipped", hr.choose_quant(G(F16=54*1024**3, Q4_K_M=16*1024**3), 67*1024**3)[0], "Q4_K_M")
t("F32 selectable by pin", hr.choose_quant(G(F32=100*1024**3, Q4_K_M=16*1024**3), 200*1024**3, "F32")[0], "F32")
t("F32 skipped when quantized exists", hr.choose_quant(G(F32=100*1024**3, Q4_K_M=16*1024**3), 200*1024**3)[0], "Q4_K_M")

# --- quality ceiling: do not take the largest thing that merely fits ---
gc = {"BF16": {"files": [], "bytes": 54*1024**3}, "Q8_0": {"files": [], "bytes": 28*1024**3},
      "UD-Q5_K_XL": {"files": [], "bytes": 20*1024**3}, "Q4_K_M": {"files": [], "bytes": 16*1024**3}}
t("stops at default ceiling", hr.choose_quant(gc, 67*1024**3)[0], "UD-Q5_K_XL")
t("ceiling can be raised", hr.choose_quant(gc, 67*1024**3, None, "Q8_0")[0], "Q8_0")
t("ceiling can be lowered", hr.choose_quant(gc, 67*1024**3, None, "Q4_K_M")[0], "Q4_K_M")
t("pin overrides ceiling", hr.choose_quant(gc, 67*1024**3, "Q8_0")[0], "Q8_0")
t("above-ceiling-only is explicit",
  hr.choose_quant({"Q8_0": {"files": [], "bytes": 10*1024**3}}, 67*1024**3)[1],
  "above ceiling; nothing smaller offered")

# --- human_params ---
t("human_params 1B", hr.human_params(1000000000), "1.0B")
t("human_params 1.5B keeps the decimal", hr.human_params(1500000000), "1.5B")
t("human_params 35B", hr.human_params(35500000000), "36B")
t("human_params 500M", hr.human_params(500000000), "500M")
t("human_params zero", hr.human_params(0), "")
t("human_params small", hr.human_params(42), "42")

# --- rank_of ---
t("rank_of BF16 is 0", hr.rank_of("BF16"), 0)
t("rank_of unknown is len", hr.rank_of("NONEXISTENT"), len(hr.QUANT_RANK))
t("F32 in QUANT_RANK", "F32" in hr.QUANT_RANK, True)

# --- UD variants are distinct quants, never folded into the plain label ---
t("UD-IQ4_XS recognised",    hr.quant_of("UD-IQ4_XS/m-UD-IQ4_XS-00001-of-00003.gguf"), "UD-IQ4_XS")
t("UD-Q8_K_XL not Q8_0",     hr.quant_of("m-UD-Q8_K_XL.gguf"), "UD-Q8_K_XL")
t("UD-IQ1_S not IQ1_S",      hr.quant_of("m-UD-IQ1_S.gguf"), "UD-IQ1_S")
t("unknown UD quant is None", hr.quant_of("m-UD-Q9_K_XL.gguf"), None)
t("unknown UD-IQ4 is not IQ4", hr.quant_of("m-UD-IQ4_KS.gguf"), None)
gu = hr.group_by_quant([("m-UD-IQ4_XS.gguf", 58), ("m-IQ4_XS.gguf", 60)])
t("UD and plain groups kept apart", sorted(gu), ["IQ4_XS", "UD-IQ4_XS"])
t("UD group not doubled", gu["UD-IQ4_XS"]["bytes"], 58)
t("UD ranks above plain", hr.rank_of("UD-IQ4_XS") < hr.rank_of("IQ4_XS"), True)
t("every UD label ranked above its plain twin",
  all(hr.rank_of(q) < hr.rank_of(q[3:]) for q in hr.QUANT_RANK
      if q.startswith("UD-") and q[3:] in hr.QUANT_RANK), True)
t("no duplicate ranks", len(hr.QUANT_RANK), len(set(hr.QUANT_RANK)))

# --- speculative-decoding sidecars are never quant groups ---
GIB = 1024**3
flash = [("MTP/mtp-M-Q4_K_M.gguf", int(2.5*GIB)), ("MTP/mtp-M-shared-Q4_K_M.gguf", int(1.7*GIB)),
         ("MTP/mtp-M-BF16.gguf", 7*GIB), ("mmproj-F16.gguf", GIB),
         ("UD-IQ1_M/M-UD-IQ1_M-00001-of-00002.gguf", 40*GIB),
         ("UD-IQ1_M/M-UD-IQ1_M-00002-of-00002.gguf", 30*GIB)]
gf = hr.group_by_quant(flash)
t("MTP heads excluded", sorted(gf), ["UD-IQ1_M"])
t("MTP heads not in files", any("mtp" in x.lower() for x in gf["UD-IQ1_M"]["files"]), False)
t("draft head cannot win budget", hr.choose_quant(gf, 67*GIB)[1], "nothing fits; smallest shown")
t("root mtp file excluded", hr.group_by_quant([("mtp-gemma-Q8_0.gguf", 1), ("g-Q4_0.gguf", 9)]).keys() == {"Q4_0"}, True)
t("dspark drafter excluded", sorted(hr.group_by_quant([("dspark-D-Q8_0.gguf", 10), ("dspark/dspark-D-BF16.gguf", 11),
                                                       ("Q4_0/D-Q4_0.gguf", 90)])), ["Q4_0"])
t("dflash drafter excluded", sorted(hr.group_by_quant([("dflash/x-BF16.gguf", 1), ("x-Q4_0.gguf", 9)])), ["Q4_0"])
t("model named like mtp kept", sorted(hr.group_by_quant([("SmtpBot-Q4_0.gguf", 9)])), ["Q4_0"])

# --- non-uniform (GSQ) quant labels ---
t("IQ2_XS recognised", hr.quant_of("IQ2_XS/M-GSQ-RCO-IQ2_XS-00001-of-00002.gguf"), "IQ2_XS")
t("Q2_0 recognised", hr.quant_of("Q2_0/M-GSQ-RCO-Q2_0-00001-of-00002.gguf"), "Q2_0")
t("IQ2_XS not read as IQ2_XXS", hr.quant_of("m-IQ2_XXS.gguf"), "IQ2_XXS")

# --- misspelled quant names fail loudly instead of changing behaviour ---
import contextlib
import io


def run_quiet(fn, *args):
    """Call fn, returning (result, stderr text). No network is touched when
    argument validation rejects the call first."""
    err = io.StringIO()
    with contextlib.redirect_stderr(err):
        try:
            rc = fn(*args)
        except hr.HubError as exc:
            rc = "network: %s" % exc
    return rc, err.getvalue()


rc, err = run_quiet(hr.cmd_resolve, ["x/y", "67", "-", "Q5_K_XL"])
t("unknown ceiling rejected before any network call", rc, 2)
t("unknown ceiling named in the error", "Q5_K_XL" in err and "ceiling" in err, True)
rc, err = run_quiet(hr.cmd_resolve, ["x/y", "67", "Q6K"])
t("unknown pinned quant rejected", rc, 2)
t("unknown pin named in the error", "Q6K" in err, True)
gp2 = G(**{"UD-Q5_K_XL": 20 * 1024**3, "Q4_K_M": 16 * 1024**3})
q, why = hr.choose_quant(gp2, 67 * 1024**3, "Q6_K")
t("pin missing from repo falls back", q, "UD-Q5_K_XL")
t("pin missing from repo says so", why.startswith("pin Q6_K not offered"), True)

# --- the pagination warning only fires when pages were really cut off ---
_real_fetch = hr.fetch_json


def fake_tree(responses):
    """responses: branch -> list of pages, or an exception to raise."""
    def fetch(url):
        branch = "main" if "/tree/main" in url else "master"
        page = int(url.rsplit("&page=", 1)[1]) if "&page=" in url else 0
        r = responses[branch]
        if isinstance(r, Exception):
            raise r
        nxt = url.split("&page=")[0] + "&page=%d" % (page + 1) if page + 1 < len(r) else None
        return r[page], nxt
    return fetch


hr.fetch_json = fake_tree({"main": [[]], "master": hr.HubError("repository not found")})
files, err = run_quiet(hr.list_gguf_files, "x/empty")
t("empty main, no master: no files", files, [])
t("empty main, no master: no false page warning", "pages" in err, False)

one = [{"type": "file", "path": "m-Q4_0.gguf", "size": 1}]
hr.fetch_json = fake_tree({"main": [one] * 25, "master": hr.HubError("repository not found")})
files, err = run_quiet(hr.list_gguf_files, "x/huge")
t("really truncated listing still warns", "more than 20 pages" in err, True)
t("truncated listing keeps what it read", len(files), 20)
hr.fetch_json = _real_fetch

# --- ggufinfo on a hybrid model with per-layer KV heads ---
import json as _json
import struct as _struct
import subprocess as _sp
import tempfile as _tf


def _gguf(path, kv):
    def st(x):
        b = x.encode()
        return _struct.pack("<Q", len(b)) + b
    out = b"GGUF" + _struct.pack("<IQQ", 3, 0, len(kv))
    for k, t, v in kv:
        out += st(k) + _struct.pack("<I", t) + v
    open(path, "wb").write(out)


with _tf.TemporaryDirectory() as _d:
    _p = _d + "/h.gguf"
    _gguf(_p, [("general.architecture", 8, _struct.pack("<Q", 6) + b"hybrid"),
               ("hybrid.block_count", 4, _struct.pack("<I", 4)),
               ("hybrid.attention.head_count", 4, _struct.pack("<I", 32)),
               ("hybrid.attention.head_count_kv", 9, _struct.pack("<IQ", 4, 4) + _struct.pack("<4I", 0, 0, 0, 8)),
               ("hybrid.attention.key_length", 4, _struct.pack("<I", 128))])
    _out = _json.loads(_sp.run(["./halo-resolve", "ggufinfo", _p], capture_output=True, text=True).stdout)
    t("ggufinfo: only layers with KV heads keep a cache", _out["kv_layers"], 1)
    t("ggufinfo: per-layer KV heads", _out["kv_heads"], 8)
    # Inkling 2: sliding-window layers (a bool per block) and a looped core
    # (blocks 6..17 three times): 8 full-attention layer instances, 40 sliding.
    _pattern = [i % 6 != 5 for i in range(24)]
    _p2 = _d + "/loop.gguf"
    _gguf(_p2, [("general.architecture", 8, _struct.pack("<Q", 4) + b"loop"),
                ("loop.block_count", 4, _struct.pack("<I", 24)),
                ("loop.attention.head_count", 4, _struct.pack("<I", 24)),
                ("loop.attention.head_count_kv", 9, _struct.pack("<IQ", 4, 24) + _struct.pack("<24I", *[8] * 24)),
                ("loop.attention.key_length", 4, _struct.pack("<I", 128)),
                ("loop.attention.sliding_window", 4, _struct.pack("<I", 1024)),
                ("loop.attention.sliding_window_pattern", 9,
                 _struct.pack("<IQ", 7, 24) + bytes(int(b) for b in _pattern)),
                ("loop.loop.start", 4, _struct.pack("<I", 6)),
                ("loop.loop.end", 4, _struct.pack("<I", 18)),
                ("loop.loop.count", 4, _struct.pack("<I", 3))])
    _out = _json.loads(_sp.run(["./halo-resolve", "ggufinfo", _p2], capture_output=True, text=True).stdout)
    t("ggufinfo: full-attention layer instances, loop passes counted", _out["kv_layers"], 8)
    t("ggufinfo: sliding-window layer instances", _out["swa_layers"], 40)
    t("ggufinfo: layer instances", _out["layer_passes"], 48)
    t("ggufinfo: the window", _out["sliding_window"], 1024)
    # A pattern given as one number: every 4th block is full attention.
    _p3 = _d + "/every4.gguf"
    _gguf(_p3, [("general.architecture", 8, _struct.pack("<Q", 2) + b"g4"),
                ("g4.block_count", 4, _struct.pack("<I", 8)),
                ("g4.attention.head_count", 4, _struct.pack("<I", 8)),
                ("g4.attention.sliding_window", 4, _struct.pack("<I", 512)),
                ("g4.attention.sliding_window_pattern", 4, _struct.pack("<I", 4))])
    _out = _json.loads(_sp.run(["./halo-resolve", "ggufinfo", _p3], capture_output=True, text=True).stdout)
    t("ggufinfo: numeric pattern, full layers", _out["kv_layers"], 2)
    t("ggufinfo: numeric pattern, sliding layers", _out["swa_layers"], 6)

# --- one quant group must be one file set, never two copies summed ---
# Xing4.0's repo ships IQ4_NL twice, the names differing only in case. Summed,
# they looked like one 37 GB quant and both would have been downloaded.
dup = hr.group_by_quant([("xing-IQ4_NL.gguf", 18), ("xing-iq4_nl.gguf", 17),
                         ("xing-iq4_xs.gguf", 16)])
t("case duplicate: one file kept", len(dup["IQ4_NL"]["files"]), 1)
t("case duplicate: size is one file's", dup["IQ4_NL"]["bytes"] in (17, 18), True)
t("case duplicate: the dropped copy is reported", len(dup["IQ4_NL"].get("dropped", [])), 1)
t("other groups untouched", dup["IQ4_XS"]["bytes"], 16)
sets = hr.group_by_quant([("Q4_K_M/m-Q4_K_M-00001-of-00002.gguf", 10),
                          ("Q4_K_M/m-Q4_K_M-00002-of-00002.gguf", 10),
                          ("m-Q4_K_M.gguf", 19)])
t("shards plus a single file: one set kept", sets["Q4_K_M"]["bytes"] in (19, 20), True)
t("shards of one set are all kept together",
  sets["Q4_K_M"]["bytes"] != 20 or len(sets["Q4_K_M"]["files"]) == 2, True)
t("a normal sharded quant is not touched",
  hr.group_by_quant([("a-Q8_0-00001-of-00002.gguf", 5), ("a-Q8_0-00002-of-00002.gguf", 6)])["Q8_0"].get("dropped"), None)
with_proj = hr.group_by_quant([("m-Q4_0.gguf", 9), ("m-q4_0.gguf", 8), ("mmproj-F16.gguf", 1)])
t("projector still attached after dropping a duplicate", "mmproj-F16.gguf" in with_proj["Q4_0"]["files"], True)

# --- legacy Q5_0 is ranked, between the 5-bit K quants and the 4-bit ones ---
t("Q5_0 recognised", hr.quant_of("xing4_0-29b-q5_0.gguf"), "Q5_0")
t("Q5_0 ranks below Q5_K_S", hr.rank_of("Q5_0") > hr.rank_of("Q5_K_S"), True)
t("Q5_0 ranks above UD-Q4_K_XL", hr.rank_of("Q5_0") < hr.rank_of("UD-Q4_K_XL"), True)

# --- importance-matrix files are never models ---
t("imatrix file skipped even with a quant label",
  sorted(hr.group_by_quant([("m-Q4_K_M.imatrix.gguf", 1), ("m-Q4_K_M.gguf", 9)])["Q4_K_M"]["files"]),
  ["m-Q4_K_M.gguf"])
t("plain imatrix file skipped", hr.group_by_quant([("m-imatrix.gguf", 1)]), {})

# --- llama-quantize's short K names, as huihui-ai ships them ---
# "Q5_K" is llama-quantize's alias for Q5_K_M. Unrecognised, a repo offering
# Q2_K..Q8_0 resolved to Q2_K at a 67 GiB budget.
t("Q5_K recognised", hr.quant_of("Huihui-Qwen3.6-35B-A3B-abliterated-ggml-model-Q5_K.gguf"), "Q5_K")
t("Q4_K recognised", hr.quant_of("m-ggml-model-Q4_K.gguf"), "Q4_K")
t("Q3_K recognised", hr.quant_of("m-ggml-model-Q3_K.gguf"), "Q3_K")
t("Q5_K_M is still Q5_K_M", hr.quant_of("m-Q5_K_M.gguf"), "Q5_K_M")
t("Q3_K_S is still unknown", hr.quant_of("m-Q3_K_S.gguf"), None)
t("Q5_K ranks with Q5_K_M", hr.rank_of("Q5_K") == hr.rank_of("Q5_K_M") + 1, True)
t("Q4_K ranks with Q4_K_M", hr.rank_of("Q4_K") == hr.rank_of("Q4_K_M") + 1, True)
huihui = hr.group_by_quant([("m-ggml-model-Q2_K.gguf", 13), ("m-ggml-model-Q4_K.gguf", 21),
                            ("m-ggml-model-Q5_K.gguf", 25), ("m-ggml-model-Q8_0.gguf", 38)])
t("short K names: the Q5 class is chosen under the ceiling",
  hr.choose_quant(huihui, 67 * 1024 ** 3)[0], "Q5_K")

# --- patch files (huihui's patch-unsloth) cannot be loaded ---
t("patch files are never a quant",
  hr.group_by_quant([("patch-unsloth/patch-unsloth-all/m-patch-all-0.gguf", 19),
                     ("patch-unsloth/m-Q4_K_M-patch.gguf", 5), ("m-Q4_K_M.gguf", 9)])["Q4_K_M"]["files"],
  ["m-Q4_K_M.gguf"])

# --- an include pattern keeps one family of files in a mixed repo ---
# huihui's Flash-Next repo holds abliterated Unsloth quants (unsloth-*/) and
# GSQ ones (swift-*/); the catalog entry asks for the Unsloth ones only.
mixed = [("swift-IQ2_XS/S-IQ2_XS-00001-of-00002.gguf", 40), ("swift-IQ2_XS/S-IQ2_XS-00002-of-00002.gguf", 28),
         ("unsloth-UD-IQ4_XS/F-UD-IQ4_XS-00001-of-00002.gguf", 50),
         ("unsloth-UD-IQ4_XS/F-UD-IQ4_XS-00002-of-00002.gguf", 44), ("mmproj-BF16.gguf", 1)]
inc = hr.group_by_quant(mixed, include="^unsloth-")
t("include: other families dropped", sorted(inc), ["UD-IQ4_XS"])
t("include: projector still attached", "mmproj-BF16.gguf" in inc["UD-IQ4_XS"]["files"], True)
t("no include: every family", sorted(hr.group_by_quant(mixed)), ["IQ2_XS", "UD-IQ4_XS"])
t("include matches paths case-insensitively", sorted(hr.group_by_quant(mixed, include="^UNSLOTH-")), ["UD-IQ4_XS"])
import subprocess as _sp2

_bad = _sp2.run(["./halo-resolve", "resolve", "x/y", "67"], capture_output=True, text=True,
                env=dict(os.environ, HALO_RESOLVE_INCLUDE="(["))
t("a bad include pattern is refused before the network", (_bad.returncode, "include" in _bad.stderr), (2, True))

# --- Q3_K_L (llmfan46's 122B ships Q3_K_S/M/L) ranks above Q3_K_M ---
t("Q3_K_L recognised", hr.quant_of("m-Q3_K_L.gguf"), "Q3_K_L")
t("Q3_K_L ranks above Q3_K_M", hr.rank_of("Q3_K_L") < hr.rank_of("Q3_K_M"), True)
t("Q3_K_L ranks below Q4_K_S", hr.rank_of("Q3_K_L") > hr.rank_of("Q4_K_S"), True)

# --- MTP heads shipped as separate files (every Qwen3.8-Flash-Next build) ---
fn = [("IQ2_XS/F-IQ2_XS-00001-of-00002.gguf", 40), ("IQ2_XS/F-IQ2_XS-00002-of-00002.gguf", 28),
      ("Q2_0/F-Q2_0-00001-of-00002.gguf", 38), ("Q2_0/F-Q2_0-00002-of-00002.gguf", 28),
      ("mtp-F-Q8_0.gguf", 4), ("mtp-F-Q4_0.gguf", 2), ("mtp-q2_0.gguf", 1), ("mmproj-F-BF16.gguf", 1)]
t("sidecars never form a quant group", sorted(hr.group_by_quant(fn)), ["IQ2_XS", "Q2_0"])
t("MTP head: Q8_0 preferred", hr.pick_mtp(fn), ("mtp-F-Q8_0.gguf", 4))
t("MTP head: a pin is honoured", hr.pick_mtp(fn, "Q4_0"), ("mtp-F-Q4_0.gguf", 2))
t("MTP head: an unknown pin falls back to the preference", hr.pick_mtp(fn, "Q6_K"), ("mtp-F-Q8_0.gguf", 4))
t("MTP head: none offered", hr.pick_mtp([("m-Q4_K_M.gguf", 9)]), None)
t("MTP head: unquantized heads are not picked",
  hr.pick_mtp([("mtp-F-BF16.gguf", 8), ("mtp-F-Q4_0.gguf", 2)]), ("mtp-F-Q4_0.gguf", 2))
t("MTP head: a plain one beats a 'shared' one of the same quant",
  hr.pick_mtp([("MTP/mtp-F-shared-Q8_0.gguf", 2), ("MTP/mtp-F-Q8_0.gguf", 4)]), ("MTP/mtp-F-Q8_0.gguf", 4))
t("MTP head: files that only mention mtp later in the name are not heads",
  hr.pick_mtp([("F-IQ3_S-mtp.gguf", 9)]), None)
t("MTP head: include pattern does not hide it",
  hr.pick_mtp(fn, include=hr.re.compile("^IQ2_XS/", hr.re.I)), ("mtp-F-Q8_0.gguf", 4))

# resolve with HALO_RESOLVE_MTP=1, the Hub listing stubbed: the head's bytes
# count against the budget and it is listed as a file and on an MTP line.
import contextlib as _cl
import io as _io

_orig = hr.list_gguf_files
hr.list_gguf_files = lambda repo: [(p_, s_ * 1024 ** 3) for p_, s_ in fn]
def _resolve(budget, env):
    old = {k: os.environ.get(k) for k in env}
    os.environ.update(env)
    buf = _io.StringIO()
    try:
        with _cl.redirect_stdout(buf), _cl.redirect_stderr(_io.StringIO()):
            rc = hr.cmd_resolve(["x/y", str(budget)])
    finally:
        for k, v in old.items():
            if v is None: os.environ.pop(k, None)
            else: os.environ[k] = v
    return rc, [l.split("\t") for l in buf.getvalue().splitlines()]
rc, out = _resolve(74, {"HALO_RESOLVE_MTP": "1"})
quant = [l for l in out if l[0] == "QUANT"][0]
t("resolve+MTP: picks the quant that fits with the head", quant[1], "IQ2_XS")
t("resolve+MTP: bytes include the head and projector", int(quant[2]), (68 + 1 + 4) * 1024 ** 3)
t("resolve+MTP: MTP line", [l[1] for l in out if l[0] == "MTP"], ["mtp-F-Q8_0.gguf"])
t("resolve+MTP: the head is a file to download", ["FILE", "mtp-F-Q8_0.gguf"] in out, True)
rc, out = _resolve(72, {"HALO_RESOLVE_MTP": "1"})
t("resolve+MTP: the head's bytes can push the choice down a quant",
  [l[1] for l in out if l[0] == "QUANT"], ["Q2_0"])
rc, out = _resolve(74, {"HALO_RESOLVE_MTP": "1", "HALO_RESOLVE_MTP_QUANT": "Q4_0"})
t("resolve+MTP: head pin", [l[1] for l in out if l[0] == "MTP"], ["mtp-F-Q4_0.gguf"])
rc, out = _resolve(74, {})
t("resolve without MTP: no head", [l for l in out if l[0] == "MTP" or l[-1].startswith("mtp-")], [])
hr.list_gguf_files = _orig

print(f"\npassed={p} failed={f}")
sys.exit(1 if f else 0)
