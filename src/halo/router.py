"""Talking to the running llama-swap router.

Requests go to this machine (or the tailnet address it listens on) and are
small, so a minimal HTTP/1.1 client over a socket does: importing urllib
alone costs more than the whole `halo state` budget.
"""

from __future__ import annotations

import socket

from . import slots as S
from .context import Halo


def router_host(h: Halo) -> str:
    """Loopback, unless the router listens on one specific other address."""
    listen = h.var("HALO_LISTEN", "127.0.0.1")
    return "127.0.0.1" if listen in ("127.0.0.1", "0.0.0.0", "localhost", "") else listen


def endpoint_url(h: Halo) -> str:
    return "http://%s:%s" % (router_host(h), h.var("HALO_PORT"))


def is_loopback(addr: str) -> bool:
    return addr.startswith("127.") or addr in ("localhost", "::1")


def request(host: str, port: int, method: str, path: str, headers: dict[str, str] | None = None,
            body: bytes = b"", timeout: float = 3) -> tuple[int, bytes]:
    """One HTTP/1.1 request; (status, body). Raises OSError on failure."""
    hdrs = {"Host": "%s:%d" % (host, port), "Connection": "close", "User-Agent": "halo"}
    if body or method == "POST":
        hdrs["Content-Length"] = str(len(body))
    hdrs.update(headers or {})
    head = "%s %s HTTP/1.1\r\n%s\r\n" % (method, path, "".join("%s: %s\r\n" % kv for kv in hdrs.items()))
    with socket.create_connection((host, port), timeout=timeout) as s:
        s.settimeout(timeout)
        s.sendall(head.encode("latin-1") + body)
        chunks = []
        while True:
            b = s.recv(65536)
            if not b:
                break
            chunks.append(b)
    raw = b"".join(chunks)
    head_end = raw.find(b"\r\n\r\n")
    if head_end < 0:
        raise OSError("malformed HTTP response")
    lines = raw[:head_end].decode("latin-1").split("\r\n")
    parts = lines[0].split(" ", 2)
    if len(parts) < 2 or not parts[1].isdigit():
        raise OSError("malformed HTTP status line")
    status = int(parts[1])
    rh = {}
    for line in lines[1:]:
        k, _, v = line.partition(":")
        rh[k.strip().lower()] = v.strip()
    data = raw[head_end + 4:]
    if "chunked" in rh.get("transfer-encoding", "").lower():
        data = _dechunk(data)
    elif "content-length" in rh and rh["content-length"].isdigit():
        data = data[:int(rh["content-length"])]
    return status, data


def _dechunk(data: bytes) -> bytes:
    out = []
    i = 0
    while True:
        j = data.find(b"\r\n", i)
        if j < 0:
            break
        size = int(data[i:j].split(b";")[0].strip() or b"0", 16)
        if size == 0:
            break
        out.append(data[j + 2:j + 2 + size])
        i = j + 2 + size + 2
    return b"".join(out)


def auth_headers(h: Halo) -> dict[str, str]:
    key = S.apikey_first(h)
    return {"Authorization": "Bearer " + key} if key else {}


def get(h: Halo, path: str, timeout: float = 3) -> str:
    """The body of a GET to the router, or "" when it is down or answers an
    error (curl -fsS)."""
    try:
        port = int(h.var("HALO_PORT"))
        status, body = request(router_host(h), port, "GET", path, auth_headers(h), timeout=timeout)
    except (OSError, ValueError):
        return ""
    if status >= 400:
        return ""
    return body.decode("utf-8", "replace")
