"""halo help [topic], and `halo <command> --help`."""

from __future__ import annotations

import sys

from . import router
from . import slots as S
from .context import Halo
from .helptext import OVERVIEW, TOPICS

_BY_NAME = {name: text for labels, text in TOPICS.items() for name in labels.split("|")}
# The model card shares the info topic.
_BY_NAME["models-readme"] = _BY_NAME["readme"] = _BY_NAME["models-info"]


def help_topic(h: Halo, topic: str) -> bool:
    """Print a topic; False (and a hint on stderr) when there is none."""
    o = h.out
    if not topic:
        return False
    text = _BY_NAME.get(topic)
    if text is None:
        sys.stdout.flush()
        sys.stderr.write("No detailed help for: %s\nTry: halo help\n" % topic)
        return False
    o.write(text.format(B=o.BOLD, R=o.RESET, D=o.DIM, VERSION=h.version))
    return True


def cmd_help(h: Halo, args: list[str]) -> int:
    o = h.out
    if not args:
        o.write(OVERVIEW.format(
            B=o.BOLD, R=o.RESET, VERSION=h.version, ENDPOINT=router.endpoint_url(h),
            AUTH="API key required: halo apikey" if S.apikey_names(h) else "any API key",
            SLOTS=" ".join(h.slots), HOME_DIR=h.home_dir))
        return 0
    if args[0] == "models" and len(args) > 1 and args[1]:
        return 0 if help_topic(h, "models-" + args[1]) else 1
    return 0 if help_topic(h, args[0]) else 1
