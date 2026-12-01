"""Writing halo's own files safely: a temporary file in the same directory,
renamed into place, so a crash or a full disk never leaves half a file."""

from __future__ import annotations

import os
import re
import tempfile
from typing import Any

from . import jsonfmt
from .context import Halo


def atomic_write(path: str, text: str, prefix: str | None = None, mode: int | None = None,
                 errors: str = "strict") -> None:
    """Write text to path via a same-directory temp file. Without `mode` the
    file ends up 0600, as mktemp made it in bash. A symlink is written
    through (dotfiles kept elsewhere stay linked), not replaced."""
    if os.path.islink(path):
        path = os.path.realpath(path)
    d = os.path.dirname(path) or "."
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=prefix or ("." + os.path.basename(path) + "."), dir=d)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", errors=errors) as fh:
            fh.write(text)
            # On disk before the rename, so a crash cannot leave an empty file
            # where the old one was.
            fh.flush()
            os.fsync(fh.fileno())
        if mode is not None:
            os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    try:
        dfd = os.open(d, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(dfd)
    except OSError:
        pass
    finally:
        os.close(dfd)


def assignment_re(key: str) -> re.Pattern[str]:
    """A line that sets key, in any form the parser reads (envfile.ASSIGN):
    KEY=..., export KEY=..., indented or not. A commented-out line does not."""
    return re.compile(r"^\s*(?:export\s+)?%s=" % re.escape(key))


def ensure_user_catalog(h: Halo) -> None:
    os.makedirs(h.config_dir, exist_ok=True)
    try:
        if os.path.getsize(h.user_catalog) > 0:
            return
    except OSError:
        pass
    with open(h.user_catalog, "w") as fh:
        fh.write('{"models": []}\n')


def read_user_catalog(h: Halo) -> Any:
    with open(h.user_catalog) as fh:
        return jsonfmt.load(fh)


def write_user_catalog(h: Halo, data: Any) -> None:
    try:
        atomic_write(h.user_catalog, jsonfmt.pretty(data) + "\n", prefix=".models.user.")
    except OSError:
        raise h.out.die("could not update %s" % h.user_catalog) from None
    h.invalidate()


CONFIG_HEADER = """# halo configuration. Written by 'halo config'; safe to edit by hand.
# Model choices live in slots.conf - change those with 'halo models select'.
# See every available setting with: halo help config

"""


def set_config_var(h: Halo, key: str, value: str) -> None:
    os.makedirs(h.config_dir, exist_ok=True)
    if not os.path.isfile(h.config_file):
        with open(h.config_file, "w") as fh:
            fh.write(CONFIG_HEADER)
    with open(h.config_file) as fh:
        lines = fh.read().splitlines(keepends=True)
    pat = assignment_re(key)
    kept = [ln for ln in lines if not pat.match(ln)]
    if kept and not kept[-1].endswith("\n"):
        kept[-1] += "\n"
    atomic_write(h.config_file, "".join(kept) + "%s=%s\n" % (key, value), prefix=".config.")
    h.vars[key] = value


def unset_config_var(h: Halo, key: str) -> None:
    if not os.path.isfile(h.config_file):
        return
    with open(h.config_file) as fh:
        lines = fh.read().splitlines(keepends=True)
    pat = assignment_re(key)
    kept = [ln for ln in lines if not pat.match(ln)]
    if kept and not kept[-1].endswith("\n"):
        kept[-1] += "\n"
    atomic_write(h.config_file, "".join(kept), prefix=".config.")
