"""KEY=VALUE files: config.env, slots.conf, apikeys.env.

These used to be sourced as bash. They are parsed instead, so a stray line
can no longer run code or redefine paths: only assignments are read, in the
forms halo writes and people type by hand (export, quotes, comments).
"""

from __future__ import annotations

import re

ASSIGN = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)=(.*)$")


def _value(raw: str) -> str:
    raw = raw.strip()
    if not raw:
        return ""
    out = []
    i = 0
    while i < len(raw):
        c = raw[i]
        if c == "'":
            j = raw.find("'", i + 1)
            if j < 0:
                out.append(raw[i + 1:])
                break
            out.append(raw[i + 1:j])
            i = j + 1
        elif c == '"':
            i += 1
            while i < len(raw) and raw[i] != '"':
                if raw[i] == "\\" and i + 1 < len(raw) and raw[i + 1] in '"\\$`':
                    i += 1
                out.append(raw[i])
                i += 1
            i += 1
        elif c.isspace():
            break  # an unquoted value ends at whitespace; a comment may follow
        elif c == "\\" and i + 1 < len(raw):
            out.append(raw[i + 1])
            i += 2
        else:
            out.append(c)
            i += 1
    return "".join(out)


def parse(text: str) -> list[tuple[str, str]]:
    """Assignments in file order. Anything else (comments, blank lines,
    commands) is ignored."""
    pairs = []
    for line in text.splitlines():
        if line.lstrip().startswith("#"):
            continue
        m = ASSIGN.match(line)
        if m:
            pairs.append((m.group(1), _value(m.group(2))))
    return pairs


def read(path: str) -> list[tuple[str, str]]:
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return parse(fh.read())
    except OSError:
        return []
