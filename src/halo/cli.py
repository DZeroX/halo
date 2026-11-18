"""The halo command line: global flags, dispatch, and the hand-over to the
legacy bash implementation for commands not yet ported."""

from __future__ import annotations

import os
import shutil
import sys

GLOBAL_FLAGS = {"--json": "json", "--yes": "yes", "--quiet": "quiet"}


def split_globals(argv: list[str]) -> tuple[dict[str, bool], list[str]]:
    """Global flags are accepted anywhere; everything after "--" is an
    argument, even "--yes"."""
    flags = {"json": False, "yes": False, "quiet": False}
    args: list[str] = []
    end = False
    for a in argv:
        if end:
            args.append(a)
        elif a in GLOBAL_FLAGS:
            flags[GLOBAL_FLAGS[a]] = True
        elif a == "--":
            end = True
        else:
            args.append(a)
    return flags, args


def home() -> str:
    """The directory holding the launcher, the helpers and the shipped catalog."""
    self = os.environ.get("HALO_SELF") or os.path.realpath(sys.argv[0])
    return os.path.dirname(self)


def run_legacy(argv: list[str]) -> int:
    """Replace this process with the bash implementation, same arguments."""
    legacy = os.path.join(home(), "libexec", "halo-legacy")
    bash = shutil.which("bash") or "/bin/bash"
    sys.stdout.flush()
    sys.stderr.flush()
    os.execv(bash, [bash, legacy, *argv])
    return 127  # not reached


def main(argv: list[str]) -> int:
    return run_legacy(argv)
