"""Commands that ask the Hugging Face Hub: models info, readme, quants,
discover, search, upgrades, add and refresh.

halo-resolve does the Hub work, run as a separate process; its tab-separated
output is read with the same splitting rules halo has always used.
"""

from __future__ import annotations

import math
import os
import re
import subprocess
import sys
from typing import Any

from . import files, jsonfmt
from . import slots as S
from .context import Halo, truthy
from .modelcmds import VALID_MODEL_ID
from .output import read_answer


def hubcall(h: Halo, argv: list[str], env: dict[str, str] | None = None, merge: bool = False) -> tuple[int, str, str]:
    """Run `halo-resolve <argv>`: (exit code, stdout, stderr). With merge,
    stderr goes into stdout (2>&1). A separate process, as it always was:
    the resolver is a program with a tab-separated protocol (tests stub it),
    and a Hub request costs far more than starting it."""
    o = h.out
    if not os.access(h.resolver, os.X_OK):
        raise o.die("resolver not found at %s" % h.resolver)
    full_env = dict(os.environ)
    full_env.update(env or {})
    try:
        r = subprocess.run([h.resolver, *argv], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                           stderr=subprocess.STDOUT if merge else subprocess.PIPE, env=full_env)
    except OSError as e:
        return 126, "", "error: %s\n" % e
    out = r.stdout.decode("utf-8", "replace")
    err = "" if merge else r.stderr.decode("utf-8", "replace")
    return r.returncode, out, err


def infos(h: Halo, repos: list[str], budget: Any) -> dict[str, tuple[int, str, str]]:
    """`halo-resolve info` for several repos at once: each is a process and two
    Hub requests, so they run side by side; results are keyed by repo."""
    from concurrent.futures import ThreadPoolExecutor
    todo = list(dict.fromkeys(repos))
    if not todo:
        return {}
    with ThreadPoolExecutor(max_workers=min(8, len(todo))) as pool:
        got = list(pool.map(lambda r: hubcall(h, ["info", r, str(budget)]), todo))
    return dict(zip(todo, got, strict=True))


def slot_repos(h: Halo) -> list[str]:
    """The Hub repos of the models the slots have selected."""
    out = []
    for slot in h.slots:
        sel = S.selected_for_slot(h, slot)
        repo = "" if S.is_none(sel) else S.model_field(h, sel, "repo") or ""
        if repo and repo != "null":
            out.append(repo)
    return out


def rows(text: str) -> list[list[str]]:
    return [line.split("\t") for line in text.split("\n") if line]


def ifs_read(line: str, n: int) -> list[str]:
    """bash `IFS=$'\t' read -r a b c`: tabs are whitespace to read, so runs
    collapse and the ends are trimmed; the last name takes the rest."""
    s = line.strip("\t")
    out: list[str] = []
    while s and len(out) < n - 1:
        j = s.find("\t")
        if j < 0:
            out.append(s)
            s = ""
            break
        out.append(s[:j])
        s = s[j:].lstrip("\t")
    if s:
        out.append(s)
    return out + [""] * (n - len(out))


def info_to_json(text: str) -> dict[str, Any]:
    r = rows(text)

    def v(k: str) -> str | None:
        for row in r:
            if row[0] == k:
                return row[1] if len(row) > 1 else None
        return None

    def number(k: str) -> Any:
        try:
            return jsonfmt.loads(v(k) or "0")
        except ValueError:
            return 0

    fits = v("FITS")
    quants = []
    for row in r:
        if row[0] == "QUANT":
            fit = row[3] if len(row) > 3 else None
            # "yes" or "no"; "-" (no budget) and "?" (size unknown) are neither.
            quants.append({"name": row[1] if len(row) > 1 else None,
                           "bytes": _size(row[2]) if len(row) > 2 else None,
                           "fits": True if fit == "yes" else False if fit == "no" else None})
    return {"repo": v("REPO"), "params": v("PARAMS"), "arch": v("ARCH"), "context": number("CONTEXT"),
            "license": v("LICENSE"), "downloads": number("DOWNLOADS"), "modified": v("MODIFIED"),
            "gated": v("GATED") == "yes", "fits": None if fits is None else fits == "yes",
            "quant_error": v("QUANTERR"), "quants": quants}


def known_repos(h: Halo) -> list[str]:
    return [jsonfmt.text(m["repo"]) for m in (h.catalog or {}).get("models") or []
            if isinstance(m, dict) and truthy(m.get("repo"))]


def discover_to_json(text: str, known: list[str]) -> list[dict[str, Any]]:
    out = []
    for row in rows(text):
        if row[0] != "REPO":
            continue
        try:
            dl = jsonfmt.loads(row[2]) if len(row) > 2 else 0
        except ValueError:
            dl = 0
        out.append({"repo": row[1] if len(row) > 1 else None, "downloads": dl,
                    "modified": row[3] if len(row) > 3 else None,
                    "in_catalog": (row[1] if len(row) > 1 else None) in known})
    return out


def die_msg(text: str) -> str:
    return text[len("error: "):] if text.startswith("error: ") else text


def bash_capture(text: str) -> str:
    """$(...) drops trailing newlines."""
    return text.rstrip("\n")


# -- info / readme --------------------------------------------------------------------

def models_info(h: Halo, args: list[str]) -> None:
    o = h.out
    if not args:
        raise o.usage("usage: halo models info <hf-repo>")
    budget = S.quant_budget_gib(h)
    rc, out, _ = hubcall(h, ["info", args[0], str(budget)], merge=True)
    out = bash_capture(out)
    if rc != 0:
        raise o.die(die_msg(out))
    if h.json:
        o.line(jsonfmt.pretty(info_to_json(out)))
        return
    for line in out.split("\n"):
        k, a, b, c = ifs_read(line, 4)
        if k == "QUANT":
            o.line("  %-14s %-8s %s" % (a, _human_size(b), ("fits %s GiB" % budget) if c == "yes"
                                        else "size unknown" if c == "?" else ""))
        elif k in ("FITS", "QUANTERR"):
            pass
        else:
            o.line("%-10s %s" % (k, a))


def _int(s: str) -> int:
    try:
        return int(float(s))
    except (ValueError, OverflowError):
        return 0


def _size(s: str) -> int | None:
    """A byte count from the resolver; None when it is "?" (the Hub did not
    report it) or anything else that is not a whole number."""
    return int(s) if re.fullmatch(r"[0-9]+", s or "") else None


def _human_size(s: str) -> str:
    n = _size(s)
    return "?" if n is None else S.human_gib(n)


# ESC, C1 controls, DEL and every C0 control but newline and tab: a model card
# is someone else's text, and on a terminal an escape sequence in it could set
# the clipboard (OSC 52), forge links (OSC 8) or move the cursor.
TERMINAL_UNSAFE = re.compile("[\x00-\x08\x0b-\x1f\x7f-\x9f]")


def terminal_safe(text: str) -> str:
    return TERMINAL_UNSAFE.sub("", text)


def models_readme(h: Halo, args: list[str]) -> None:
    o = h.out
    if not args:
        raise o.usage("usage: halo models readme <hf-repo>")
    if h.json:
        rc, out, _ = hubcall(h, ["readme", args[0]], merge=True)
        out = bash_capture(out)
        if rc != 0:
            raise o.die(die_msg(out))
        o.line(jsonfmt.pretty({"repo": args[0], "markdown": out}))
        return
    rc, out, err = hubcall(h, ["readme", args[0]])
    # Raw into a pipe or file (it is the Markdown as published); on a
    # terminal without the control characters that would drive it.
    o.write(terminal_safe(out) if sys.stdout.isatty() else out)
    sys.stderr.write(terminal_safe(err) if sys.stderr.isatty() else err)
    if rc != 0:
        raise o.die("could not fetch the model card for %s" % args[0])


# -- quants ---------------------------------------------------------------------------

def jq_round(x: float) -> float:
    """jq's round: half away from zero."""
    return math.floor(x + 0.5) if x >= 0 else -math.floor(-x + 0.5)


def models_quants(h: Halo, args: list[str]) -> None:
    o = h.out
    arg = args[0] if args else ""
    if not arg:
        raise o.usage("usage: halo models quants <slot|hf-repo>")
    sel = slot = ""
    if "/" in arg:
        repo = arg
    else:
        S.require_slot(h, arg)
        slot = arg
        sel = S.selected_for_slot(h, slot)
        repo = S.model_field(h, sel, "repo") or ""
        if not repo or repo == "null":
            raise o.die("%s has no repository selected" % slot)
    if not os.access(h.resolver, os.X_OK):
        raise o.die("resolver not found at %s" % h.resolver)
    budget = S.quant_budget_gib(h)
    inc = model_include(h, sel) if sel else ""
    rc, info, _ = hubcall(h, ["info", repo, str(budget)], env={"HALO_RESOLVE_INCLUDE": inc}, merge=True)
    info = bash_capture(info)
    if rc != 0:
        raise o.die(die_msg(info))
    total = active = 0
    ref_ts = ref_bytes = cur = ""
    if sel:
        total = _jnum(S.model_field(h, sel, "params_total") or "0")
        active = _jnum(S.model_field(h, sel, "params_active") or "0")
        ref_ts = S.model_field(h, sel, "measured_ts") or ""
        ref_bytes = S.resolved_get(h, sel, "bytes") or ""
        cur = S.resolved_get(h, sel, "quant") or ""
    hist: list[dict[str, Any]] = []
    if sel and _nonempty(h.bench_history):
        kv = S.model_cache_type(h, sel, "k")
        for rec in read_jsonl(h.bench_history):
            if (isinstance(rec, dict) and rec.get("model") == sel and rec.get("kind") == "bench"
                    and _gt0(rec.get("n_gen")) and (rec.get("cache_type_k") or "f16") == kv):
                hist.append({"quant": rec.get("quant"), "avg_ts": rec.get("avg_ts")})
    i = info_to_json(info)

    def est(nbytes: Any) -> Any:
        # No estimate for a size the Hub did not report (or a zero one).
        if not isinstance(nbytes, (int, float)) or nbytes <= 0:
            return None
        if ref_ts != "" and ref_bytes != "":
            return float(ref_ts) * float(ref_bytes) / nbytes
        if total > 0 and active > 0:
            return 130e9 / (nbytes * active / total)
        return None

    quants = []
    for q in i["quants"]:
        ms = [x["avg_ts"] for x in hist if x["quant"] == q["name"]]
        measured = jsonfmt.num(jq_round(sum(ms) / len(ms) * 10) / 10) if ms else None
        e = est(q["bytes"])
        quants.append({"name": q["name"], "bytes": q["bytes"], "fits": q["fits"], "current": q["name"] == cur,
                       "measured_ts": measured,
                       "est_ts": None if e is None else jsonfmt.num(jq_round(e * 10) / 10)})
    doc = {"slot": slot or None, "model": sel or None, "repo": i["repo"], "budget_gib": budget, "quants": quants}
    if h.json:
        o.line(jsonfmt.pretty(doc))
        return
    fmt = "  %-14s %-9s %-6s %-12s %s"
    o.line(fmt % ("QUANT", "SIZE", "FITS", "DECODE", ""))
    for q in quants:
        f = "yes" if q["fits"] else "no" if q["fits"] is False else "-"
        if truthy(q["measured_ts"]):
            d = "%s t/s" % jsonfmt.text(q["measured_ts"])
        elif truthy(q["est_ts"]):
            d = "~%s t/s" % jsonfmt.text(q["est_ts"])
        else:
            d = "-"
        o.line(fmt % (q["name"], "?" if q["bytes"] is None else S.human_gib(q["bytes"]), f, d,
                      "current" if q["current"] else ""))
    o.note("~ marks an estimate; plain numbers come from 'halo bench'. Fits = within the %s GiB budget." % budget)
    if slot:
        o.note("Pin one with: halo config --set HALO_QUANT_%s=<quant>, then halo models refresh %s" % (slot, slot))


def _jnum(s: str) -> Any:
    try:
        return jsonfmt.loads(s)
    except ValueError:
        return 0


def _gt0(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0


def _nonempty(path: str) -> bool:
    try:
        return os.path.getsize(path) > 0
    except OSError:
        return False


def read_jsonl(path: str) -> list[Any]:
    out = []
    try:
        with open(path) as fh:
            for line in fh:
                line = line.strip()
                if line:
                    try:
                        out.append(jsonfmt.loads(line))
                    except ValueError:
                        pass
    except OSError:
        pass
    return out


def model_include(h: Halo, model_id: str) -> str:
    v = S.model_field(h, model_id, "include") or ""
    return "" if v == "null" else v


# -- discover / search / upgrades ---------------------------------------------------------

def catalog_discover_terms(h: Halo) -> list[str]:
    terms = []
    for m in (h.catalog or {}).get("models") or []:
        d = m.get("discover") if isinstance(m, dict) else None
        if isinstance(d, list):
            terms.extend(jsonfmt.text(t) for t in d if t is not None and t is not False)
    return terms


def models_discover(h: Halo, args: list[str]) -> None:
    o = h.out
    if not os.access(h.resolver, os.X_OK):
        raise o.die("resolver not found at %s" % h.resolver)
    terms = list(args) or sorted(set(catalog_discover_terms(h)), key=lambda t: t.encode())
    if not terms:
        raise o.die("nothing to search for")
    known = known_repos(h)
    if h.json:
        rc, out, _ = hubcall(h, ["discover", *terms])
        repos = discover_to_json(bash_capture(out), known)
        o.line(jsonfmt.pretty({"terms": terms, "repos": repos,
                               "error": ("search failed (exit %d)" % rc) if rc != 0 and not repos else None}))
        return
    o.say("Searching the Hub for GGUF repos")
    rc, out, _ = hubcall(h, ["discover", *terms])
    out = bash_capture(out)
    if rc != 0 and not out:
        o.warn("could not search the Hub (resolver exited with code %d)" % rc)
    for line in out.split("\n"):
        _k, repo, downloads, modified = ifs_read(line, 4)
        if not repo:
            continue
        if repo in known:
            o.line("  %s%-52s%s in catalog" % (o.DIM, repo, o.RESET))
        else:
            o.line("  %-52s %8s dl  %s" % (repo, downloads, modified))
    o.blank()
    o.note("Add one with:  halo models add <slot> <repo>")


def awk_best(info: str, sep: str) -> str:
    """The largest quant that fits: `printf "%s (%.1fG)"` of the first QUANT
    row marked yes."""
    for row in rows(info):
        if row[0] == "QUANT" and len(row) > 3 and row[3] == "yes":
            try:
                g = float(row[2]) / 1073741824
            except ValueError:
                g = 0.0
            return ("%s (%.1fG)" if sep == "(" else "%s %.1fG") % (row[1], g)
    return ""


def awk_field(info: str, key: str) -> str:
    vals = [row[1] if len(row) > 1 else "" for row in rows(info) if row[0] == key]
    return "\n".join(vals)


def models_search(h: Halo, args: list[str]) -> None:
    o = h.out
    if not args:
        raise o.usage("usage: halo models search <name> [more terms]")
    if not os.access(h.resolver, os.X_OK):
        raise o.die("resolver not found at %s" % h.resolver)
    if h.json:
        models_search_json(h, args)
        return
    o.say("Searching Hugging Face for GGUF repos")
    o.note("Terms: " + " ".join(args))
    o.blank()
    known = known_repos(h)
    budget = S.quant_budget_gib(h)
    try:
        max_detail = int(h.var("HALO_SEARCH_DETAIL", "8"))
    except ValueError:
        max_detail = 8
    rc, out, _ = hubcall(h, ["discover", *args])
    found = [r for r in (ifs_read(line, 4)[1] for line in bash_capture(out).split("\n")) if r]
    detail = infos(h, found[:max(max_detail, 0)], budget)
    repos = []
    i = 1
    for line in bash_capture(out).split("\n"):
        _k, repo, downloads, modified = ifs_read(line, 4)
        if not repo:
            continue
        repos.append(repo)
        mark = (" %s(in catalog)%s" % (o.DIM, o.RESET)) if repo in known else ""
        o.line("  %s%2d)%s %s%s" % (o.CYAN, i, o.RESET, repo, mark))
        if i <= max_detail:
            _rc, info, _ = detail[repo]
            info = bash_capture(info)
            if info:
                params, arch, ctx = awk_field(info, "PARAMS"), awk_field(info, "ARCH"), awk_field(info, "CONTEXT")
                lic, gated, fits = awk_field(info, "LICENSE"), awk_field(info, "GATED"), awk_field(info, "FITS")
                best = awk_best(info, "(")
                line_out = "     "
                if params:
                    line_out += "%s params  " % params
                if arch:
                    line_out += "%s  " % arch
                if re.fullmatch(r"[0-9]+", ctx or "") and int(ctx) > 0:
                    line_out += "%dK ctx  " % (int(ctx) // 1024)
                if lic:
                    line_out += lic
                o.line("%s%s%s" % (o.DIM, line_out, o.RESET))
                if fits == "no":
                    o.line("     %sdoes not fit your %s GiB budget%s" % (o.YELLOW, budget, o.RESET))
                elif best:
                    o.line("     %sbest fit: %s%s" % (o.DIM, best, o.RESET))
                if gated == "yes":
                    o.line("     %sgated: accept its terms on the Hub first%s" % (o.YELLOW, o.RESET))
        o.line("%s     %s downloads, updated %s%s" % (o.DIM, downloads, modified, o.RESET))
        i += 1
    if not repos:
        if rc != 0:
            o.warn("search failed (resolver exited with code %d)" % rc)
        else:
            o.warn("nothing found")
            o.note("Try a shorter term, or the exact repo name.")
        return
    o.blank()
    if not sys.stdin.isatty():
        o.note("Add one with:  halo models add <slot> <repo>")
        return
    sys.stdout.write("  Add one to a slot? [number, or enter to skip]: ")
    sys.stdout.flush()
    choice = read_answer()
    if not choice:
        o.note("nothing added")
        return
    if not re.fullmatch(r"[0-9]+", choice) or not 1 <= int(choice) <= len(repos):
        o.warn("not a valid choice")
        return
    picked = repos[int(choice) - 1]
    sys.stdout.write("  Which slot? [%s]: " % " ".join(h.slots))
    sys.stdout.flush()
    slot = read_answer()
    if not S.valid_slot(h, slot):
        o.warn("not a known slot: '%s'" % slot)
        return
    from .lock import with_lock
    with_lock(h, models_add, h, [slot, picked])


def models_search_json(h: Halo, terms: list[str]) -> None:
    known = known_repos(h)
    budget = S.quant_budget_gib(h)
    try:
        max_detail = int(h.var("HALO_SEARCH_DETAIL", "8"))
    except ValueError:
        max_detail = 8
    rc, out, _ = hubcall(h, ["discover", *terms])
    repos = discover_to_json(bash_capture(out), known)
    details: dict[str, Any] = {}
    fetched = infos(h, [r["repo"] for r in repos[:max(max_detail, 0)]], budget)
    for n, r in enumerate(repos, 1):
        if n > max_detail:
            break
        _rc, info, _ = fetched[r["repo"]]
        info = bash_capture(info)
        if info:
            details[r["repo"]] = info_to_json(info)
    h.out.line(jsonfmt.pretty({
        "terms": terms, "budget_gib": budget,
        "repos": [{**r, "info": details.get(r["repo"])} for r in repos],
        "error": ("search failed (exit %d)" % rc) if rc != 0 and not repos else None}))


def upgrade_terms(h: Halo, args: list[str]) -> list[str]:
    if args:
        return list(args)
    terms = []
    for sl in h.slots:
        mid = S.selected_for_slot(h, sl)
        if S.is_none(mid):
            continue
        m = h.models_by_id.get(mid)
        d = m.get("discover") if m else None
        if isinstance(d, list):
            terms.extend(jsonfmt.text(t) for t in d if t is not None and t is not False)
    return terms


def models_upgrades(h: Halo, args: list[str]) -> None:
    o = h.out
    if not os.access(h.resolver, os.X_OK):
        raise o.die("resolver not found at %s" % h.resolver)
    budget = S.quant_budget_gib(h)
    if h.json:
        models_upgrades_json(h, args)
        return
    o.say("Checking for newer releases and what fits %s GiB" % budget)
    o.blank()
    known = known_repos(h)
    fetched = infos(h, slot_repos(h), budget)
    o.line("  %sYour slots%s" % (o.BOLD, o.RESET))
    for slot in h.slots:
        sel = S.selected_for_slot(h, slot)
        if S.is_none(sel):
            o.note("%s: empty" % slot)
            continue
        repo = S.model_field(h, sel, "repo") or ""
        if not repo or repo == "null":
            continue
        _rc, info, err = fetched[repo]
        info = bash_capture(info)
        if not info:
            o.warn("%s (%s): %s" % (slot, sel, hub_reason(err)))
            continue
        fits = awk_field(info, "FITS")
        best = awk_best(info, " ")
        if fits == "yes":
            o.ok("%s (%s): fits at %s" % (slot, sel, best))
        else:
            o.bad("%s (%s): no quant fits %s GiB" % (slot, sel, budget))
            o.note("  Lower the context to free memory, or pick a smaller model.")
    o.blank()
    o.line("  %sNewer repos in families you already use%s" % (o.BOLD, o.RESET))
    terms = upgrade_terms(h, args)
    terms = [t for t in terms if t]
    if not terms:
        o.note("nothing to search for")
        return
    o.note("Searching %d model families (pass terms to widen)." % len(terms))
    rc, out, _ = hubcall(h, ["discover", *terms])
    out = bash_capture(out)
    if rc != 0 and not out:
        o.warn("could not search the Hub (resolver exited with code %d)" % rc)
        return
    found = 0
    for line in out.split("\n"):
        _k, new_repo, dl, mod = ifs_read(line, 4)
        if not new_repo or new_repo in known:
            continue
        o.line("  %-54s %8s dl  %s" % (new_repo, dl, mod))
        found += 1
        if found >= 15:
            break
    if rc != 0 and found == 0:
        o.warn("could not search the Hub (resolver exited with code %d)" % rc)
    elif found == 0:
        o.ok("nothing new found")
    else:
        o.blank()
        o.note("These are newer or different repos, not necessarily better models.")
        o.note("Inspect one with:  halo models search <name>")
        o.note("Add one with:      halo models add <slot> <repo>")


def models_upgrades_json(h: Halo, args: list[str]) -> None:
    budget = S.quant_budget_gib(h)
    known = known_repos(h)
    fetched = infos(h, slot_repos(h), budget)
    fit = []
    for slot in h.slots:
        sel = S.selected_for_slot(h, slot)
        if S.is_none(sel):
            continue
        repo = S.model_field(h, sel, "repo") or ""
        if not repo or repo == "null":
            continue
        _rc, info, err = fetched[repo]
        info = bash_capture(info)
        if not info:
            fit.append({"slot": slot, "model": sel, "repo": repo, "error": hub_reason(err)})
            continue
        i = info_to_json(info)
        best = next((q for q in i["quants"] if truthy(q["fits"])), None)
        fit.append({"slot": slot, "model": sel, "repo": repo, "fits": i["fits"], "best": best})
    terms = upgrade_terms(h, args)
    newer: list[Any] = []
    if terms:
        _rc, out, _ = hubcall(h, ["discover", *terms])
        newer = [r for r in discover_to_json(bash_capture(out), known) if not r["in_catalog"]][:15]
    h.out.line(jsonfmt.pretty({"budget_gib": budget, "slots": fit, "terms": [t for t in terms if t], "newer": newer}))


# -- add / refresh ------------------------------------------------------------------------

def hub_reason(err: str) -> str:
    """Why the Hub gave no answer: its own message (a missing or gated repo
    is not a network problem), or the old generic one."""
    return err_message(err) if err.strip() else "could not reach the Hub"


def err_message(err: str) -> str:
    for line in err.split("\n"):
        if line.startswith("error:"):
            return re.sub(r"^error: ", "", line)
    lines = err.rstrip("\n").split("\n")
    return lines[-1] if lines else ""


def pass_warnings(err: str) -> None:
    for line in err.split("\n"):
        if line.startswith("warning:"):
            sys.stderr.write(line + "\n")


def models_add(h: Halo, args: list[str]) -> None:
    o = h.out
    if len(args) < 2:
        raise o.usage("usage: halo models add <slot> <hf-repo> [id]")
    slot, repo = args[0], args[1]
    mid = args[2] if len(args) > 2 else ""
    S.require_slot(h, slot)
    if not mid:
        mid = re.sub(r"[^a-z0-9._-]", "-", re.sub(r"-gguf$", "", repo.rsplit("/", 1)[-1].lower()))
    if not VALID_MODEL_ID.fullmatch(mid):
        raise o.usage("model ids are letters, digits, '.', '_' and '-' (up to 64), got '%s'" % mid)
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9][A-Za-z0-9._-]*", repo):
        raise o.usage("not a Hugging Face repo name: '%s'" % repo)
    if S.model_exists(h, mid):
        raise o.die("a model with id '%s' already exists; pass a different id" % mid)
    o.say("Checking %s" % repo)
    budget = S.quant_budget_gib(h)
    rc, out, err = hubcall(h, ["resolve", repo, str(budget), "-", h.var("HALO_QUANT_CEILING")])
    if rc != 0:
        o.bad(err_message(err))
        raise o.die("not adding a repo that cannot be resolved")
    pass_warnings(err)
    quant = nbytes = ""
    for row in rows(out):
        if row[0] == "QUANT":
            quant = row[1] if len(row) > 1 else ""
            nbytes = row[2] if len(row) > 2 else ""
            break
    o.ok("found %s, %s" % (quant, _human_size(nbytes)))
    files.ensure_user_catalog(h)
    try:
        data = files.read_user_catalog(h)
        if data.get("models") is None:
            data["models"] = []
        data["models"].append({
            "id": mid, "slot": slot, "repo": repo, "params_total": 0, "params_active": 0, "context": 0,
            "measured_ts": None, "swebench": None, "swebench_source": None, "needs_fork": False,
            "note": "added by you; sizes and speeds unknown until benchmarked", "discover": []})
    except (OSError, ValueError, AttributeError):
        raise o.die("could not update %s" % h.user_catalog) from None
    files.write_user_catalog(h, data)
    o.ok("added '%s' to slot %s" % (mid, slot))
    o.note("Select it with:  halo models select %s" % slot)


def resolved_set(h: Halo, mid: str, quant: str, nbytes: Any, file_list: Any, mtp_file: str = "",
                 parts: Any = None) -> None:
    o = h.out
    os.makedirs(h.config_dir, exist_ok=True)
    if not os.path.isfile(h.resolved_file):
        with open(h.resolved_file, "w") as fh:
            fh.write("{}\n")
    try:
        with open(h.resolved_file) as fh:
            data = jsonfmt.load(fh)
        if not isinstance(data, dict):
            raise ValueError
        entry: dict[str, Any] = {"quant": quant, "bytes": nbytes, "files": file_list}
        if mtp_file:
            entry["mtp_file"] = mtp_file
        if parts:
            entry["parts"] = parts
        data[mid] = entry
        files.atomic_write(h.resolved_file, jsonfmt.pretty(data) + "\n", prefix=".resolved.")
    except (OSError, ValueError):
        raise o.die("could not update %s" % h.resolved_file) from None
    h.invalidate()


def resolve_model_id(h: Halo, mid: str, budget: int, ceiling: str) -> bool:
    """Resolve a draft model's files: fixed in the catalog, else the best quant
    under the budget and ceiling from the Hub."""
    o = h.out
    repo = S.model_field(h, mid, "repo") or ""
    if not repo or repo == "null":
        o.bad("%s has no repository" % mid)
        return False
    flist = (h.models_by_id.get(mid) or {}).get("files")
    if isinstance(flist, list) and flist and truthy(flist[0]):
        # A drafter such as dspark-*.gguf: the resolver never picks those as a quant.
        quant = S.model_field(h, mid, "quant") or "ggml"
        nb = S.model_field(h, mid, "bytes") or "0"
        resolved_set(h, mid, quant, _jnum(nb), flist)
        o.ok("draft %s: %s  %s  (fixed files from the catalog)" % (mid, quant, S.human_gib(_int(nb))))
        return True
    rc, out, _ = hubcall(h, ["resolve", repo, str(budget), "-", ceiling])
    if rc != 0:
        o.bad("could not resolve %s (%s)" % (mid, repo))
        return False
    quant, nbytes, flist = "", "0", []
    for line in bash_capture(out).split("\n"):
        kind, a, b, _c, _d = ifs_read(line, 5)
        if kind == "QUANT":
            quant, nbytes = a, b
        elif kind == "FILE":
            flist.append(a)
    if not quant:
        o.bad("no usable quant for %s" % mid)
        return False
    resolved_set(h, mid, quant, _jnum(nbytes), flist or [""])
    o.ok("draft %s: %s  %s" % (mid, quant, _human_size(nbytes)))
    return True


def models_refresh(h: Halo, args: list[str]) -> None:
    o = h.out
    if not os.access(h.resolver, os.X_OK):
        raise o.die("resolver not found at %s" % h.resolver)
    budget = S.quant_budget_gib(h)
    o.say("Resolving quantizations from the Hugging Face API (budget %s GiB each)" % budget)
    targets = list(args) or S.active_slots(h)
    for t in targets:
        S.require_slot(h, t)
    resolved_by: dict[str, str] = {}
    for slot in targets:
        sel = S.selected_for_slot(h, slot)
        if S.is_none(sel):
            o.note("%s: nothing selected" % slot)
            continue
        if resolved_by.get(sel):
            o.note("%s: same model as %s" % (slot, resolved_by[sel]))
            continue
        resolved_by[sel] = slot
        repo = S.model_field(h, sel, "repo") or ""
        if not repo or repo == "null":
            o.note("%s: %s has no repo" % (slot, sel))
            continue
        m = h.models_by_id.get(sel) or {}
        flist = m.get("files")
        if truthy(flist) and isinstance(flist, list) and flist and truthy(flist[0]):
            quant = S.model_field(h, sel, "quant") or "ggml"
            nb = S.model_field(h, sel, "bytes") or "0"
            ps = m.get("parts")
            parts = [{"role": k, "repo": (v or {}).get("repo"), "file": (v or {}).get("file")}
                     for k, v in (ps.items() if isinstance(ps, dict) else [])]
            resolved_set(h, sel, quant, _jnum(nb), flist, "", parts)
            o.ok("%s: %s  %s  (fixed files from the catalog)" % (slot, quant, S.human_gib(_int(nb))))
            continue
        pin, pin_from = "-", ""
        for s in S.sharing_slots(h, slot):
            v = h.var("HALO_QUANT_" + s)
            if not v:
                continue
            if pin == "-":
                pin, pin_from = v, s
            elif v != pin:
                o.warn("HALO_QUANT_%s=%s and HALO_QUANT_%s=%s disagree for %s; using %s" % (pin_from, pin, s, v, sel, pin))
        env = {"HALO_RESOLVE_INCLUDE": model_include(h, sel),
               "HALO_RESOLVE_MTP": "1" if S.model_mtp_sidecar(h, sel) else "",
               "HALO_RESOLVE_MTP_QUANT": S.model_field(h, sel, "mtp_quant") or ""}
        rc, out, err = hubcall(h, ["resolve", repo, str(budget), pin, h.var("HALO_QUANT_CEILING")], env=env)
        if rc != 0:
            o.bad("%s (%s): %s" % (slot, repo, err_message(err)))
            resolved_by[sel] = "%s, which failed" % slot
            continue
        pass_warnings(err)
        quant, nbytes, reason, count = "", "0", "", "0"
        mtp_file, mtp_bytes = "", "0"
        flist2: list[str] = []
        for line in bash_capture(out).split("\n"):
            kind, a, b, c, d = ifs_read(line, 5)
            if kind == "QUANT":
                quant, nbytes, reason, count = a, b, c, d
            elif kind == "FILE":
                flist2.append(a)
            elif kind == "MTP":
                mtp_file, mtp_bytes = a, b
        if not quant:
            o.bad("%s (%s): no usable quantization found" % (slot, repo))
            resolved_by[sel] = "%s, which failed" % slot
            continue
        resolved_set(h, sel, quant, _jnum(nbytes), flist2 or [""], mtp_file)
        o.ok("%s: %s  %s  (%s, %s quants available)" % (slot, quant, _human_size(nbytes), reason, count))
        if mtp_file:
            o.note("  with its MTP head %s (%s, included)" % (mtp_file.rsplit("/", 1)[-1], _human_size(mtp_bytes)))
        if S.model_mtp_sidecar(h, sel) and not mtp_file:
            o.warn("  %s offers no separate MTP head; serving without MTP" % repo)
        if reason.endswith("nothing fits; smallest shown"):
            o.warn("  even the smallest quant exceeds the %s GiB budget" % budget)
        if "size unknown" in reason or "sizes unknown" in reason:
            o.warn("  the Hub does not report the size of %s; whether it fits is unknown" % quant)
        if reason.startswith("pin "):
            o.warn("  %s does not offer the pinned %s; picked %s instead" % (repo, pin, quant))
    drafts: list[str] = []
    for slot in targets:
        mid = S.slot_draft(h, slot)
        if mid and mid not in drafts:
            drafts.append(mid)
            resolve_model_id(h, mid, 16, "Q8_0")
    from .swapconfig import write_swap_config
    write_swap_config(h)
    warn_text_plan(h)


def warn_text_plan(h: Halo) -> None:
    """Each slot is resolved alone against the budget, before any KV cache,
    so the picks can fit one by one and still not fit together: say so when
    the text mode (one heavy, one fast and the aux models) exceeds GTT."""
    from .plan import plan_doc
    try:
        doc = plan_doc(h, "")
    except (OSError, ValueError):
        return
    need = (doc.get("modes") or {}).get("text")
    if isinstance(need, (int, float)) and need > doc["gtt"]:
        h.out.warn("together the text models need about %s of %s GiB GTT (weights, KV cache and compute)"
                   % (S.human_gib(int(need)), h.gtt_gib))
        h.out.note("See 'halo plan' for the breakdown; lower a context or pin smaller quants.")
