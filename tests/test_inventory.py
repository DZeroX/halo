#!/usr/bin/env python3
"""The feature inventory: every user-facing surface of halo must have a test.

  python3 tests/test_inventory.py

The surface is read from the code itself:
  - top-level commands (the dispatcher in `halo`)
  - `models` subcommands, `export` targets, help topics
  - settings (config_keys)
  - MCP tools (halo-mcp)
and each item must appear in tests/inventory.json with at least one piece of
evidence: "<test file>: <regex>" (the regex must match inside that file) or
"snapshots/<name>.txt" (that snapshot must exist). Inventory rows that no
longer match any code surface fail too, so the list cannot rot.

A port or refactor that drops a command, or a test that silently stops
covering one, fails here.
"""

import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
passed = failed = 0


def check(name, ok, detail=""):
    global passed, failed
    if ok:
        passed += 1
    else:
        failed += 1
        print("  FAIL  %s%s" % (name, (": " + detail) if detail else ""))


def read(path):
    with open(os.path.join(REPO, path)) as fh:
        return fh.read()


def function_body(src, name):
    m = re.search(r"^%s\(\) \{\n(.*?)^\}" % re.escape(name), src, re.S | re.M)
    return m.group(1) if m else ""


def case_labels(body, indent):
    labels = []
    for m in re.finditer(r"^%s([a-z_-][a-z0-9|_-]*)\)" % (" " * indent), body, re.M):
        labels.extend(m.group(1).split("|"))
    return labels


def surface():
    halo = read("libexec/halo-legacy")
    items = {}
    dispatch = halo[halo.index("# Dispatch"):]
    for c in case_labels(dispatch, 2):
        if c not in ("help", "version"):
            items["command " + c] = True
    items["command help"] = items["command version"] = True
    for c in case_labels(function_body(halo, "cmd_models"), 4):
        items["models " + c] = True
    targets = re.search(r'^EXPORT_TARGETS="([^"]+)"', halo, re.M).group(1).split()
    for t in targets:
        items["export " + t] = True
    for t in case_labels(function_body(halo, "help_topic"), 2):
        items["help " + t] = True
    for k in re.findall(r"^(HALO_[A-Z0-9_]+)\t", function_body(halo, "config_keys"), re.M):
        items["setting " + k] = True
    items["setting HALO_QUANT_<slot>"] = items["setting HALO_THINK_<slot>"] = True
    mcp = read("halo-mcp")
    tools = mcp[mcp.index("TOOLS = ["):]
    tools = tools[:tools.index("\n]\n")]
    for name in re.findall(r'^    \("([a-z_]+)"', tools, re.M):
        items["mcp " + name] = True
    return sorted(items)


def evidence_ok(ev, texts):
    if ev.startswith("snapshots/"):
        return os.path.exists(os.path.join(HERE, ev))
    fname, _, pattern = ev.partition(": ")
    text = texts.get(fname)
    return text is not None and re.search(pattern, text, re.M) is not None


def main():
    inv = json.load(open(os.path.join(HERE, "inventory.json")))
    rows = inv["features"]
    texts = {}
    for f in os.listdir(HERE):
        if f.endswith((".sh", ".py")) and f != "test_inventory.py":
            texts[f] = open(os.path.join(HERE, f)).read()
    surf = surface()
    check("the code surface was found", len(surf) > 100, "%d items" % len(surf))
    for item in surf:
        evs = rows.get(item)
        check("inventory lists %s" % item, evs is not None)
        if not evs:
            continue
        good = [e for e in evs if evidence_ok(e, texts)]
        check("%s is covered" % item, bool(good), "no evidence matched: %s" % evs)
        for e in evs:
            check("%s evidence holds: %s" % (item, e), evidence_ok(e, texts))
    for item in rows:
        check("%s still exists in the code" % item, item in surf)
    print("passed=%d failed=%d" % (passed, failed))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
