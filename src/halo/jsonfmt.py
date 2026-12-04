"""JSON in and out exactly as halo has always printed it (jq's formatting), so
scripts, the GUI and the MCP server see byte-identical documents.

jq keeps a number from its input as written ("59.50" stays 59.50); numbers
it computes print in shortest form, integral ones without ".0". Floats read
through load()/loads() remember their text to match.
"""

from __future__ import annotations

import json
from typing import Any


class LitFloat(float):
    """A float read from JSON that prints as it was written."""

    __slots__ = ("lit",)

    def __new__(cls, text: str):
        f = super().__new__(cls, text)
        f.lit = text
        return f


def loads(text: str) -> Any:
    return json.loads(text, parse_float=LitFloat)


def load(fh) -> Any:
    return json.load(fh, parse_float=LitFloat)


def load_file(path: str, want: type | None = None) -> Any:
    """A JSON file's contents; None when it is missing, unreadable, not JSON,
    or (with want) not of that type."""
    try:
        with open(path) as fh:
            d = load(fh)
    except (OSError, ValueError):
        return None
    return d if want is None or isinstance(d, want) else None


def num(x: float | int) -> float | int:
    """A computed number as jq prints it: integral values without ".0"."""
    if isinstance(x, LitFloat):
        return x
    if isinstance(x, float) and x.is_integer() and abs(x) < 1e17:
        return int(x)
    return x


def _num_text(v: int | float) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, LitFloat):
        return v.lit
    if v != v or v in (float("inf"), float("-inf")):
        return "null"
    if v.is_integer() and abs(v) < 1e17:
        return str(int(v))
    return repr(v)


def _str(s: str) -> str:
    return json.encoder.py_encode_basestring(s).replace("\x7f", "\\u007f")


def _dump(v: Any, indent: int | None, level: int, out: list[str]) -> None:
    if v is None:
        out.append("null")
    elif v is True:
        out.append("true")
    elif v is False:
        out.append("false")
    elif isinstance(v, str):
        out.append(_str(v))
    elif isinstance(v, (int, float)):
        out.append(_num_text(v))
    elif isinstance(v, dict):
        if not v:
            out.append("{}")
            return
        if indent is None:
            out.append("{")
            for i, (k, x) in enumerate(v.items()):
                if i:
                    out.append(",")
                out.append(_str(str(k)) + ":")
                _dump(x, None, 0, out)
            out.append("}")
        else:
            pad = " " * (indent * (level + 1))
            out.append("{\n")
            for i, (k, x) in enumerate(v.items()):
                if i:
                    out.append(",\n")
                out.append(pad + _str(str(k)) + ": ")
                _dump(x, indent, level + 1, out)
            out.append("\n" + " " * (indent * level) + "}")
    elif isinstance(v, (list, tuple)):
        if not v:
            out.append("[]")
            return
        if indent is None:
            out.append("[")
            for i, x in enumerate(v):
                if i:
                    out.append(",")
                _dump(x, None, 0, out)
            out.append("]")
        else:
            pad = " " * (indent * (level + 1))
            out.append("[\n")
            for i, x in enumerate(v):
                if i:
                    out.append(",\n")
                out.append(pad)
                _dump(x, indent, level + 1, out)
            out.append("\n" + " " * (indent * level) + "]")
    else:
        out.append(_str(str(v)))


def pretty(obj: Any) -> str:
    """jq's default output: two-space indent, UTF-8 left as is."""
    out: list[str] = []
    _dump(obj, 2, 0, out)
    return "".join(out)


def compact(obj: Any) -> str:
    """jq -c."""
    out: list[str] = []
    _dump(obj, None, 0, out)
    return "".join(out)


def text(v: Any) -> str:
    """A value as jq -r or "\\(x)" renders it."""
    if v is None:
        return "null"
    if isinstance(v, str):
        return v
    if isinstance(v, (bool, int, float)):
        return _num_text(v)
    return pretty(v)
