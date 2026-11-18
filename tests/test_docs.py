#!/usr/bin/env python3
"""The documentation cannot drift from the code.

  python3 tests/test_docs.py

Everything the code defines in a list (commands, settings and their
defaults, export targets, speculative decoding modes, help topics) must
appear where people read about it: the help overview, the help topics, the
README, the desktop app. The version must agree everywhere it is written.
Adding a command, setting or target without documenting it fails here.
"""

import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(REPO, "src"))

from halo import VERSION
from halo.cli import COMMANDS, MODELS_SUBCOMMANDS
from halo.clients import EXPORT_TARGETS
from halo.context import DEFAULTS
from halo.helptext import OVERVIEW, TOPICS
from halo.settings import KEYS
from halo.views import SPEC_MODES

passed = failed = 0


def check(name, ok, detail=""):
    global passed, failed
    if ok:
        passed += 1
    else:
        failed += 1
        print("  FAIL  %s%s" % (name, ("  (" + detail + ")") if detail else ""))


def read(*parts):
    with open(os.path.join(REPO, *parts)) as fh:
        return fh.read()


def topic(name):
    for labels, text in TOPICS.items():
        if name in labels.split("|"):
            return text
    return ""


def word(w, text):
    return re.search(r"(?<![\w-])%s(?![\w-])" % re.escape(w), text) is not None


README = read("README.md")
CHANGELOG = read("CHANGELOG.md")
PUBLIC = [c for c in COMMANDS if c and not c.startswith(("-", "_")) and c != "help"]

# -- commands --------------------------------------------------------------------------
for c in PUBLIC:
    check("help overview lists '%s'" % c, word(c, OVERVIEW))
    check("there is a help topic for '%s'" % c, topic(c) != "")
    check("the README mentions 'halo %s'" % c,
          re.search(r"halo (?:[\w-]+ / )*%s(?![\w-])" % re.escape(c), README) is not None)
for s in MODELS_SUBCOMMANDS:
    check("help overview lists 'models %s'" % s, ("models " + s) in OVERVIEW)
    check("there is a help topic for 'models %s'" % s, topic("models-" + s) != "")

# -- settings and their defaults --------------------------------------------------------
config_help = topic("config")
for key in [k[0] for k in KEYS]:
    line = next((ln for ln in config_help.splitlines() if ln.strip().startswith(key + " ")), "")
    check("help config lists %s" % key, line != "")
    d = DEFAULTS.get(key, "")
    if line and re.fullmatch(r"[0-9]+", d or ""):
        check("help config gives %s's default %s" % (key, d), re.search(r"\((default )?%s\)" % d, line) is not None,
              line.strip())

# -- export targets ---------------------------------------------------------------------
gui_targets = set(re.findall(r'\("[^"]+", "([a-z-]+)"\)', read("gui", "halo_gui", "pages", "integrations.py")))
for t in EXPORT_TARGETS.split():
    check("help export lists '%s'" % t, word(t, topic("export")))
    check("the README's export table has '%s'" % t, "| `%s` |" % t in README)
    check("the app's Integrations page offers '%s'" % t, t in gui_targets)

# -- speculative decoding modes -----------------------------------------------------------
src = read("src", "halo", "modelcmds.py")
accepted = re.search(r'def valid_spec.*?if mode in \(([^)]*)\)', src, re.S)
accepted_modes = re.findall(r'"([^"]+)"', accepted.group(1)) if accepted else []
check("valid_spec's modes were found", bool(accepted_modes))
for m in accepted_modes:
    check("spec mode '%s' is in SPEC_MODES" % m, m in SPEC_MODES)
    check("help models spec names '%s'" % m, word(m, topic("models-spec")))
    check("the spec usage error names '%s'" % m, word(m, src[src.index("def models_spec_set"):][:600]))

# -- help topics in the app ---------------------------------------------------------------
gui_help = read("gui", "halo_gui", "pages", "help.py")
for labels in TOPICS:
    first = labels.split("|")[0]
    if first.startswith("models-"):
        ok = '"%s"' % first[len("models-"):] in gui_help
    else:
        ok = '["%s"]' % first in gui_help
    check("the app's Help page has the '%s' topic" % first, ok)

# -- usage errors exit 2 ----------------------------------------------------------------
for name in sorted(os.listdir(os.path.join(REPO, "src", "halo"))):
    if name.endswith(".py"):
        bad = [str(n) for n, ln in enumerate(read("src", "halo", name).splitlines(), 1) if re.search(r'\.die\("usage:', ln)]
        check("%s reports usage errors with exit 2" % name, not bad, "lines " + ", ".join(bad))

# -- the version --------------------------------------------------------------------------
check("pyproject.toml has version %s" % VERSION, re.search(r'^version = "%s"' % re.escape(VERSION),
                                                            read("pyproject.toml"), re.M) is not None)
check("CHANGELOG starts with %s" % VERSION, re.search(r"^## (\S+)", CHANGELOG, re.M).group(1) == VERSION)

print("passed=%d failed=%d" % (passed, failed))
sys.exit(1 if failed else 0)
