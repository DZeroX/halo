#!/usr/bin/env python3
"""The feature inventory: every user-facing surface of halo must have a test.

  python3 tests/test_inventory.py

The surface is read from the code itself:
  - top-level commands (halo.cli.COMMANDS)
  - `models` subcommands, `export` targets, help topics
  - settings (halo.settings.KEYS)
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


def surface():
    """Everything a user can reach, read from the Python implementation."""
    sys.path.insert(0, os.path.join(REPO, "src"))
    from halo import cli, clients, helptext, settings
    items = {}
    for c in cli.COMMANDS:
        if c not in ("", "-h", "--help"):
            items["command " + c] = True
    items["command -h"] = items["command --help"] = True
    for c in cli.MODELS_SUBCOMMANDS:
        items["models " + c] = True
    for t in clients.EXPORT_TARGETS.split():
        items["export " + t] = True
    for labels in helptext.TOPICS:
        for t in labels.split("|"):
            items["help " + t] = True
    items["help models-readme"] = items["help readme"] = True
    for k, *_ in settings.KEYS:
        items["setting " + k] = True
    items["setting HALO_QUANT_<slot>"] = items["setting HALO_THINK_<slot>"] = True
    mcp = read("halo-mcp")
    tools = mcp[mcp.index("TOOLS = ["):]
    tools = tools[:tools.index("\n]\n")]
    for name in re.findall(r'^    \("([a-z_]+)"', tools, re.M):
        items["mcp " + name] = True
    return sorted(items)


# Suites run_all.sh (and CI) does not run, and the shared helpers: evidence
# from them may stand beside hermetic evidence, never alone.
NOT_IN_RUN_ALL = {"test_e2e.sh", "test_e2e_rollback.sh", "test_sweep.sh", "lib.sh"}


def hermetic(ev):
    return ev.startswith("snapshots/") or ev.partition(": ")[0] not in NOT_IN_RUN_ALL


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
    # The GUI smoke test's sections, cited as gui/<file>.
    for f in os.listdir(os.path.join(HERE, "gui")):
        if f.endswith(".py"):
            texts["gui/" + f] = open(os.path.join(HERE, "gui", f)).read()
    surf = surface()
    check("the code surface was found", len(surf) > 100, "%d items" % len(surf))
    for item in surf:
        evs = rows.get(item)
        check("inventory lists %s" % item, evs is not None)
        if not evs:
            continue
        good = [e for e in evs if evidence_ok(e, texts)]
        check("%s is covered" % item, bool(good), "no evidence matched: %s" % evs)
        check("%s is covered by a suite run_all.sh runs" % item, any(hermetic(e) for e in good),
              "only opt-in evidence: %s" % good)
        for e in evs:
            check("%s evidence holds: %s" % (item, e), evidence_ok(e, texts))
    for item in rows:
        check("%s still exists in the code" % item, item in surf)
    print("passed=%d failed=%d" % (passed, failed))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
