"""JSON output that matches what halo has always printed (jq's formatting), so
scripts, the GUI and the MCP server see byte-identical documents."""

from __future__ import annotations

import json
from typing import Any


def pretty(obj: Any) -> str:
    """jq's default output: two-space indent, UTF-8 left as is."""
    return json.dumps(obj, indent=2, ensure_ascii=False)


def compact(obj: Any) -> str:
    """jq -c."""
    return json.dumps(obj, separators=(",", ":"), ensure_ascii=False)


def num(x: float | int) -> float | int:
    """A computed number as jq prints it: integral values without ".0"."""
    if isinstance(x, float) and x.is_integer() and abs(x) < 1e17:
        return int(x)
    return x


def text(v: Any) -> str:
    """A value as jq -r or "\\(x)" renders it."""
    if v is None:
        return "null"
    if v is True:
        return "true"
    if v is False:
        return "false"
    if isinstance(v, str):
        return v
    if isinstance(v, (int, float)):
        return repr(v) if isinstance(v, float) else str(v)
    return pretty(v)
