#!/usr/bin/env python3
"""Schema checks for models.json. Nothing else validates the catalog, and halo
reads it field by field, so a wrong type or a dangling default
only shows up at runtime."""
import json
import re
import sys

p = f = 0


def t(name, ok, detail=""):
    global p, f
    if ok:
        p += 1
    else:
        print(f"  FAIL  {name}{': ' + detail if detail else ''}")
        f += 1


cat = json.load(open("models.json"))
models = cat["models"]
ids = [m.get("id") for m in models]
by_id = {m["id"]: m for m in models}

t("schema is 2", cat.get("schema") == 2)
t("updated is a date", bool(re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(cat.get("updated")))))
t("ids are unique", len(ids) == len(set(ids)), str([i for i in ids if ids.count(i) > 1]))

NUM = (int, float)
OPT_NUM = (int, float, type(None))
TYPES = {
    "id": str, "slot": str, "note": str,
    "repo": (str, type(None)),
    "params_total": NUM, "params_active": NUM, "context": int,
    "measured_ts": OPT_NUM, "measured_mtp_ts": OPT_NUM,
    "swebench": OPT_NUM, "swebench_source": (str, type(None)),
    "needs_fork": bool, "mtp": int, "draft_n": int,
    "also": list, "discover": list, "files": list,
    "sampling": dict, "bytes": int, "quant": str, "args": str,
    "cache_type_k": str, "cache_type_v": str, "include": str,
    "mtp_sidecar": bool, "mtp_quant": str, "parts": dict,
    "drafter": str, "draft_type": str, "served_ts": OPT_NUM, "served_spec_ts": OPT_NUM,
    "measured_s": OPT_NUM, "peak_gib": OPT_NUM, "gen_defaults": dict, "uncensored": bool,
}
# Keys of gen_defaults: what halo image / halo video send when not told otherwise.
GEN_DEFAULTS = {"width": int, "height": int, "steps": int, "cfg": NUM, "frames": int, "fps": int, "audio": bool,
                "negative": str}
DRAFT_TYPES = {"dspark"}  # llama-server --spec-type draft-<type>; absent means draft-simple
sys.path.insert(0, "src")
from halo.slots import PART_FLAGS

PART_ROLES = set(PART_FLAGS)
GEN = ("image", "video")
SAFE_PATH = re.compile(r"^[A-Za-z0-9._/+-]+$")
CACHE_TYPES = {"f32", "f16", "bf16", "q8_0", "q4_0", "q4_1", "iq4_nl", "q5_0", "q5_1"}
REQUIRED = ("id", "slot", "note")
SLOTS = set(cat["slots"]) | {"embed", "rerank", "stt", "image", "video", "draft"}
PROFILES = {"coding", "instruct", "thinking"}

for m in models:
    mid = m.get("id", "?")
    for k in REQUIRED:
        t(f"{mid} has {k}", k in m)
    for k, v in m.items():
        t(f"{mid}.{k} is a known field", k in TYPES)
        if k in TYPES:
            # bool is an int subclass; do not let true/false pass as a number
            ok = isinstance(v, TYPES[k]) and not (isinstance(v, bool) and TYPES[k] is not bool)
            t(f"{mid}.{k} type", ok, type(v).__name__)
    t(f"{mid} slot is known", m.get("slot") in SLOTS, str(m.get("slot")))
    for s in m.get("also", []):
        t(f"{mid}.also names a chat slot", s in cat["slots"], s)
    if m.get("slot") in ("stt",) + GEN:
        t(f"{mid} names its files", bool(m.get("files")))
    if not mid.startswith("none"):
        t(f"{mid} has a repo", bool(m.get("repo")))
    for k in ("cache_type_k", "cache_type_v"):
        if k in m:
            t(f"{mid}.{k} is a llama.cpp cache type", m[k] in CACHE_TYPES, str(m[k]))
    if "parts" in m:
        t(f"{mid}.parts only on image and video models", m.get("slot") in GEN, str(m.get("slot")))
        for role, part in m["parts"].items():
            t(f"{mid}.parts.{role} is a known role", role in PART_ROLES, role)
            t(f"{mid}.parts.{role} has repo and file", isinstance(part, dict) and set(part) == {"repo", "file"}, str(part))
            pf = part.get("file", "") if isinstance(part, dict) else ""
            t(f"{mid}.parts.{role}.file is a safe relative path",
              bool(SAFE_PATH.match(pf)) and ".." not in pf and not pf.startswith("/"), pf)
    for k in ("measured_s", "peak_gib", "gen_defaults", "uncensored"):
        if k in m:
            t(f"{mid}.{k} only on image and video models", m.get("slot") in GEN, str(m.get("slot")))
    for k, v in (m.get("gen_defaults") or {}).items():
        t(f"{mid}.gen_defaults.{k} is known", k in GEN_DEFAULTS, k)
        if k in GEN_DEFAULTS:
            t(f"{mid}.gen_defaults.{k} type", (isinstance(v, GEN_DEFAULTS[k]) and not isinstance(v, bool)) or
              (GEN_DEFAULTS[k] is bool and isinstance(v, bool)), repr(v))
    if m.get("slot") == "video":
        t(f"{mid} video defaults name frames and fps",
          {"frames", "fps"} <= set(m.get("gen_defaults") or {}), str(m.get("gen_defaults")))
    if "include" in m:
        try:
            re.compile(m["include"])
            t(f"{mid}.include compiles", True)
        except re.error as exc:
            t(f"{mid}.include compiles", False, str(exc))
    if m.get("mtp_sidecar"):
        t(f"{mid} with an MTP sidecar has a draft length", "mtp" in m)
    if "mtp_quant" in m:
        t(f"{mid}.mtp_quant is a head quant", m["mtp_quant"] in {"Q8_0", "Q6_K", "Q5_K_M", "Q5_K", "Q5_0", "Q4_K_M", "Q4_K", "Q4_0", "Q3_K_M", "Q2_K", "Q2_0"}, m["mtp_quant"])
    if "mtp" in m:
        t(f"{mid}.mtp is a draft length", 1 <= m["mtp"] <= 8, str(m["mtp"]))
    if "drafter" in m:
        d = by_id.get(m["drafter"], {})
        t(f"{mid}.drafter names a draft model", d.get("slot") == "draft", m["drafter"])
        t(f"{mid} with a drafter has no MTP (auto would never use it)", "mtp" not in m)
        t(f"{mid} with a drafter sets its draft length", "draft_n" in m)
    if "draft_type" in m:
        t(f"{mid}.draft_type only on draft models", m.get("slot") == "draft", str(m.get("slot")))
        t(f"{mid}.draft_type is known", m["draft_type"] in DRAFT_TYPES, m["draft_type"])
        t(f"{mid} with a draft_type names its files", bool(m.get("files")))
    for prof, s in m.get("sampling", {}).items():
        t(f"{mid}.sampling.{prof} is a profile", prof in PROFILES, prof)
        t(f"{mid}.sampling.{prof} is an object", isinstance(s, dict))
    if isinstance(m.get("measured_ts"), NUM) and isinstance(m.get("measured_mtp_ts"), NUM):
        t(f"{mid} MTP speed is a speedup", m["measured_mtp_ts"] >= m["measured_ts"])
    # Served speeds go through the router with the slot's sampling, so they are
    # compared with each other, never with llama-bench's raw measured_ts.
    if isinstance(m.get("served_ts"), NUM) and isinstance(m.get("served_spec_ts"), NUM):
        t(f"{mid} served drafting is a speedup", m["served_spec_ts"] >= m["served_ts"])
    if "served_spec_ts" in m and m["served_spec_ts"] is not None:
        t(f"{mid} served drafting speed comes with the plain one", isinstance(m.get("served_ts"), NUM))

for name, s in cat["slots"].items():
    for k in ("purpose", "default", "group", "profile"):
        t(f"slot {name} has {k}", k in s)
    d = s.get("default")
    t(f"slot {name} default exists", d in by_id, str(d))
    if d in by_id:
        dm = by_id[d]
        t(f"slot {name} default serves it", dm["slot"] == name or name in dm.get("also", []), d)
    t(f"slot {name} group", s.get("group") in ("heavy", "fast", "aux"), str(s.get("group")))
    t(f"slot {name} profile", s.get("profile") in PROFILES, str(s.get("profile")))
    if "think_budget" in s:
        tb = s["think_budget"]
        t(f"slot {name} think_budget is -1, 0 or a token count",
          isinstance(tb, int) and not isinstance(tb, bool) and tb >= -1, str(tb))

# A slot's default model must carry that slot's sampling profile when it has
# any profiles at all; otherwise HALO_SLOT_PARAMS silently applies nothing.
for name, s in cat["slots"].items():
    dm = by_id.get(s.get("default"), {})
    if dm.get("sampling"):
        t(f"slot {name} default has the {s.get('profile')} profile", s.get("profile") in dm["sampling"],
          ",".join(dm["sampling"]))

# Each chat slot offers at most five models (plus its "none"), all of them
# uncensored builds with at least a 256K context, each with the slot's profile.
UNCENSORED = re.compile(r"abliterated|heretic|unbound")
for name, s in cat["slots"].items():
    menu = [m for m in models if (m["slot"] == name or name in m.get("also", [])) and not m["id"].startswith("none")]
    t(f"slot {name} offers at most five models", len(menu) <= 5, ",".join(m["id"] for m in menu))
    for m in menu:
        t(f"slot {name}: {m['id']} is uncensored", bool(UNCENSORED.search(m["id"])))
        t(f"slot {name}: {m['id']} takes 256K", m.get("context", 0) >= 262144, str(m.get("context")))
        if m.get("sampling"):
            t(f"slot {name}: {m['id']} has the {s.get('profile')} profile", s.get("profile") in m["sampling"],
              ",".join(m["sampling"]))

print(f"\npassed={p} failed={f}")
sys.exit(1 if f else 0)
