"""Talk to the running llama-swap router over HTTP.

Only endpoints that never start a model are polled: /running, the metrics
and the log stream. Anything under /upstream/<model>/ would load that model,
so it is used only on explicit request (halo load) and for chat, and only
for models /running already reports as ready when polling.
"""

import json
import os
import re
import time

from PyQt6.QtCore import QByteArray, QObject, QTimer, QUrl, pyqtSignal
from PyQt6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest

from . import paths

_key_cache = (None, None)


def api_key():
    """The first key from halo's apikeys.env, when the router requires one.
    Read again only when the file changes: every request asks."""
    global _key_cache
    path = os.path.join(paths.config_dir(), "apikeys.env")
    try:
        st = os.stat(path)
        stamp = (st.st_mtime_ns, st.st_size, st.st_ino)
    except OSError:
        _key_cache = (None, None)
        return None
    if _key_cache[0] == stamp:
        return _key_cache[1]
    key = None
    seen = {}
    try:
        with open(path, "rb") as fh:
            raw = fh.read()
        # As halo's slots.apikey_items reads them: lines split on \n only,
        # a line that is not UTF-8 skipped, the last line for a name wins,
        # one pair of quotes dropped, and only KEY_VALUE characters count.
        for bline in raw.split(b"\n"):
            try:
                line = bline.decode("utf-8").rstrip("\r")
            except UnicodeDecodeError:
                continue
            m = re.match(r"^HALO_KEY_([A-Za-z0-9_]*)=(.*)$", line)
            if not m:
                continue
            v = m.group(2).strip()
            if len(v) >= 2 and v[0] == v[-1] and v[0] in "'\"":
                v = v[1:-1]
            seen[m.group(1)] = v
        key = next((v for v in seen.values() if re.fullmatch(r"[A-Za-z0-9._~+/=-]+", v)), None)
    except OSError:
        pass
    _key_cache = (stamp, key)
    return key


class Router(QObject):
    running_changed = pyqtSignal(list)    # [{model, state, ...}]
    stats_changed = pyqtSignal(dict)      # /api/metrics/stats
    log_line = pyqtSignal(str)            # /logs/stream
    log_started = pyqtSignal()            # a new /logs/stream connection: llama-swap replays its history

    def __init__(self, store, parent=None):
        super().__init__(parent)
        self.store = store
        self.net = QNetworkAccessManager(self)
        self.running = []
        self.stats = {}
        self._log_reply = None
        self._log_buf = b""
        self._log_wanted = False
        self._timer = QTimer(self, interval=2000)
        self._timer.timeout.connect(self.poll)
        self._timer.start()
        self._last_poll = 0.0
        # Poll at once when halo's state changes (a start or stop shows
        # immediately), but not again if the timer just did.
        store.state_changed.connect(lambda _s: self.poll() if time.monotonic() - self._last_poll > 1.0 else None)

    def base(self):
        # Loopback, unless the router serves on one specific other address
        # (halo expose tailscale), where loopback is refused.
        listen = (((self.store.state or {}).get("service") or {}).get("listen")) or "127.0.0.1"
        host = "127.0.0.1" if listen in ("127.0.0.1", "0.0.0.0", "localhost") else listen
        return "http://%s:%d" % (host, self.store.port)

    def request(self, path, timeout=3000):
        """A request to the router, authenticated when keys are configured."""
        req = QNetworkRequest(QUrl(self.base() + path))
        if timeout:
            req.setTransferTimeout(timeout)
        key = api_key()
        if key:
            req.setRawHeader(b"Authorization", ("Bearer " + key).encode())
        return req

    def set_interval(self, ms):
        self._timer.setInterval(ms)

    # -- requests ------------------------------------------------------------
    def get(self, path, callback=None, error=None, timeout=3000):
        reply = self.net.get(self.request(path, timeout))
        reply.finished.connect(lambda: self._done(reply, callback, error))
        return reply

    def post(self, path, body=None, callback=None, error=None, timeout=10000, headers=None):
        req = self.request(path, timeout)
        req.setHeader(QNetworkRequest.KnownHeaders.ContentTypeHeader, "application/json")
        for k, v in (headers or {}).items():
            req.setRawHeader(k.encode(), v.encode())
        data = QByteArray(json.dumps(body).encode() if body is not None else b"")
        reply = self.net.post(req, data)
        reply.finished.connect(lambda: self._done(reply, callback, error))
        return reply

    def _done(self, reply, callback, error):
        try:
            if reply.error() != QNetworkReply.NetworkError.NoError:
                if error:
                    # Keep the server's reason, not just "Internal Server Error".
                    body = bytes(reply.readAll()).decode("utf-8", "replace").strip()
                    reason = body
                    try:
                        doc = json.loads(body)
                        err = doc.get("error") if isinstance(doc, dict) else None
                        reason = (err.get("message") if isinstance(err, dict) else err) or body
                    except ValueError:
                        pass
                    status = reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute)
                    head = "HTTP %s" % status if status else reply.errorString()
                    error("%s: %s" % (head, reason[:400]) if reason else head)
                return
            raw = bytes(reply.readAll())
            if callback:
                try:
                    callback(json.loads(raw) if raw.strip() else {})
                except ValueError:
                    callback(raw.decode("utf-8", "replace"))
        finally:
            reply.deleteLater()

    # -- polling ---------------------------------------------------------------
    def poll(self):
        self._last_poll = time.monotonic()
        if not self.store.active:
            if self.running:
                self.running = []
                self.running_changed.emit([])
            return

        def got_running(doc):
            running = doc.get("running", []) if isinstance(doc, dict) else []
            if running != self.running:
                self.running = running
                self.running_changed.emit(running)

        def got_stats(doc):
            if isinstance(doc, dict):
                self.stats = doc
                self.stats_changed.emit(doc)

        self.get("/running", got_running, lambda _e: got_running({}))
        self.get("/api/metrics/stats", got_stats)

    def loaded_keys(self):
        return [m.get("model") for m in self.running if m.get("state") == "ready"]

    # -- log stream ------------------------------------------------------------
    def follow_logs(self, on):
        """Stream llama-swap's log while on; reconnects when the router comes
        back (it is restarted by config changes) or starts later."""
        self._log_wanted = on
        if not hasattr(self, "_log_retry"):
            self._log_retry = QTimer(self, interval=3000)
            self._log_retry.timeout.connect(lambda: self.follow_logs(True) if self._log_wanted else None)
        if on:
            self._log_retry.start()
        else:
            self._log_retry.stop()
        if on and self._log_reply is None and self.store.active:
            self._log_buf = b""
            self.log_started.emit()
            req = self.request("/logs/stream", timeout=0)
            self._log_reply = self.net.get(req)
            self._log_reply.readyRead.connect(self._log_ready)
            self._log_reply.finished.connect(self._log_closed)
        elif not on and self._log_reply is not None:
            self._log_reply.abort()

    def _log_ready(self):
        self._log_buf += bytes(self._log_reply.readAll())
        while b"\n" in self._log_buf:
            line, self._log_buf = self._log_buf.split(b"\n", 1)
            self.log_line.emit(line.decode("utf-8", "replace"))

    def _log_closed(self):
        if self._log_reply is not None:
            self._log_reply.deleteLater()
        self._log_reply = None
