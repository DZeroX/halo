"""The API key the app sends to the router.

Kept free of Qt so the hermetic test suites (and CI, which has no PyQt6)
can import it.
"""

import os
import re

from . import paths

_key_cache = (None, None)


# The rules of halo's slots.apikey_items (KEY_VALUE, KEY_LINE, unquote_key),
# for a copy of halo that has not written upstream.keys yet.
KEY_VALUE = r"[!$-&(-\[\]-~][!#-&(-\[\]-~]*"


def _utf8(line):
    try:
        line.encode("utf-8")
        return True
    except UnicodeEncodeError:
        return False


def first_key(text, env_file):
    """The first usable key: upstream.keys holds one per line; apikeys.env
    is NAME=value lines, the last line for a name winning, one pair of
    quotes dropped."""
    lines = re.split(r"\r\n|\r|\n", text)
    if not env_file:
        return next((ln for ln in lines if re.fullmatch(KEY_VALUE, ln)), None)
    seen = {}
    for line in lines:
        m = re.match(r"^[ \t]*HALO_KEY_([A-Za-z0-9_]*)[ \t]*=(.*)$", line)
        if m and _utf8(line):   # a line that is not UTF-8 is skipped, as halo does
            v = m.group(2).strip(" \t")
            if len(v) >= 2 and v[0] == v[-1] and v[0] in "'\"":
                v = v[1:-1]
            seen[m.group(1)] = v
    return next((v for v in seen.values() if re.fullmatch(KEY_VALUE, v)), None)


def api_key():
    """The key halo sends: the first line of upstream.keys, which halo writes
    from apikeys.env with its one reader (slots.apikey_items), so the app
    never parses the hand-edited file itself. Before halo has written it
    (an install that has not regenerated its config yet), apikeys.env's
    first plain key. Read again only when the file changes."""
    global _key_cache
    cfg = paths.config_dir()
    for name in ("upstream.keys", "apikeys.env"):
        path = os.path.join(cfg, name)
        try:
            st = os.stat(path)
            break
        except OSError:
            continue
    else:
        _key_cache = (None, None)
        return None
    stamp = (path, st.st_mtime_ns, st.st_size, st.st_ino)
    if _key_cache[0] == stamp:
        return _key_cache[1]
    key = None
    try:
        with open(path, "rb") as fh:
            text = fh.read().decode("utf-8", "surrogateescape")
        key = first_key(text, path.endswith("apikeys.env"))
    except OSError:
        pass
    _key_cache = (stamp, key)
    return key
