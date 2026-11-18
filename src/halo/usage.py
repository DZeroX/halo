"""halo usage: what the router has served since it started, per model.

llama-swap keeps a log of recent requests in memory (/api/metrics/activity,
at most its last 999 here):
tokens in, out and from the prompt cache, speed, and how many drafted
tokens MTP got accepted. This sums it per serving process and names the
slots each one serves.
"""

from __future__ import annotations

from typing import Any

from . import jsonfmt, router
from . import slots as S
from .context import Halo


def usage_doc(h: Halo, records: list[dict[str, Any]]) -> dict[str, Any]:
    by: dict[str, dict[str, Any]] = {}
    for r in records:
        if not isinstance(r, dict):
            continue
        m = r.get("model") or "?"
        t = r.get("tokens") if isinstance(r.get("tokens"), dict) else {}
        e = by.setdefault(m, {"model": m, "requests": 0, "errors": 0, "input_tokens": 0, "output_tokens": 0,
                              "cache_tokens": 0, "draft_tokens": 0, "draft_accepted": 0, "_tps": []})
        e["requests"] += 1
        if str(r.get("resp_status_code") or "")[:1] in ("4", "5"):
            e["errors"] += 1
        for k, src in (("input_tokens", "input_tokens"), ("output_tokens", "output_tokens"),
                       ("cache_tokens", "cache_tokens"), ("draft_tokens", "draft_tokens"),
                       ("draft_accepted", "draft_acc_tokens")):
            v = t.get(src)
            if isinstance(v, (int, float)) and v > 0:
                e[k] += int(v)
        tps = t.get("tokens_per_second")
        if isinstance(tps, (int, float)) and tps > 0:
            e["_tps"].append(tps)
    active = S.active_slots(h)
    out = []
    for e in by.values():
        tps = e.pop("_tps")
        e["tokens_per_second"] = round(sum(tps) / len(tps), 1) if tps else None
        e["draft_acceptance"] = round(e["draft_accepted"] / e["draft_tokens"], 3) if e["draft_tokens"] else None
        e["slots"] = [s for s in active if S.swap_key(h, s) == e["model"]] or ([e["model"]] if e["model"] in h.slots else [])
        out.append(e)
    out.sort(key=lambda e: -e["output_tokens"])
    return {"since": "the router started", "models": out}


def cmd_usage(h: Halo, args: list[str]) -> None:
    o = h.out
    h.require_catalog()
    if args:
        raise o.usage("usage: halo usage")
    body = router.get(h, "/api/metrics/activity?limit=999", 10)
    if not body:
        raise o.die("the router is not running (or keeps no activity log). Start it with: halo start")
    try:
        records = (jsonfmt.loads(body) or {}).get("data") or []
    except (ValueError, AttributeError):
        records = []
    doc = usage_doc(h, records)
    if h.json:
        o.line(jsonfmt.pretty(doc))
        return
    if not doc["models"]:
        o.note("nothing served since the router started")
        return
    fmt = "  %-30s %-16s %8s %10s %10s %10s %8s %6s"
    o.line(fmt % ("MODEL", "SLOTS", "REQUESTS", "IN", "OUT", "CACHED", "T/S", "MTP"))
    for e in doc["models"]:
        o.line(fmt % (e["model"], ",".join(e["slots"]) or "-", e["requests"], e["input_tokens"], e["output_tokens"],
                      e["cache_tokens"], e["tokens_per_second"] if e["tokens_per_second"] is not None else "-",
                      "%d%%" % round(100 * e["draft_acceptance"]) if e["draft_acceptance"] is not None else "-"))
        if e["errors"]:
            o.warn("%s: %d request(s) failed (halo logs)" % (e["model"], e["errors"]))
    o.note("Since the router started; MTP is the share of drafted tokens accepted.")
