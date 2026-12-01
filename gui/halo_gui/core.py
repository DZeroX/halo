"""halo's own code, called in-process on a worker thread.

Reading halo's state used to mean starting `halo state --json` every few
seconds. The same functions the command line uses are imported from the
package beside the halo program instead, and run off the UI thread, so the
window never waits on them. Changes still go through the halo command (its
lock and its process boundary).
"""

import os
import sys
import threading
import time
import traceback

from PyQt6.QtCore import QObject, QRunnable, QThreadPool, pyqtSignal

from . import paths

_core = None


def core():
    """The halo package's read functions, or None when this halo predates it."""
    global _core
    if _core is None:
        src = os.path.join(paths.halo_home(), "src")
        if os.path.isdir(os.path.join(src, "halo")) and src not in sys.path:
            sys.path.insert(0, src)
        try:
            from halo import context, settings, views
            _core = (context, views, settings)
        except Exception:
            _core = False
    return _core or None


# The version part of the state (llama.cpp's git commit, llama-swap -version)
# costs two processes and changes only when something is built or updated:
# read it once, again after setup or update (invalidate_version), and at the
# latest after VERSION_TTL_S (a build from a terminal).
VERSION_TTL_S = 600
_version = None             # (monotonic time, version_json)
_version_gen = 0            # bumped by invalidate_version
_version_lock = threading.Lock()


def invalidate_version():
    global _version, _version_gen
    with _version_lock:
        _version = None
        _version_gen += 1


def cached_version(h, views):
    global _version
    with _version_lock:
        cached, gen = _version, _version_gen
    if cached is None or time.monotonic() - cached[0] > VERSION_TTL_S:
        cached = (time.monotonic(), views.version_json(h))
        with _version_lock:
            # A read that started before an update finished must not cache
            # the old version over the invalidation.
            if gen == _version_gen:
                _version = cached
    return cached[1]


def state_doc():
    context, views, _settings = core()
    h = context.Halo({"json": True})
    import inspect
    if "version" not in inspect.signature(views.state_doc).parameters:
        return views.state_doc(h)        # a halo from before state_doc took the version
    return views.state_doc(h, version=cached_version(h, views))


def options_doc():
    context, views, _settings = core()
    return views.models_options_json(context.Halo({"json": True}))


def config_doc():
    context, _views, settings = core()
    return settings.config_json(context.Halo({"json": True}), False)


class _Relay(QObject):
    done = pyqtSignal(object, object)
    failed = pyqtSignal(object, str)


class _Task(QRunnable):
    def __init__(self, fn, relay, ok, bad):
        super().__init__()
        self.fn, self.relay, self.ok, self.bad = fn, relay, ok, bad

    def run(self):
        try:
            result = self.fn()
        except BaseException:  # reported to the UI thread, never lost
            self.relay.failed.emit(self.bad, traceback.format_exc(limit=3))
            return
        self.relay.done.emit(self.ok, result)


_relay = None


def run_async(fn, ok, bad=None):
    """fn() on a worker thread; ok(result) or bad(text) back on the UI thread."""
    global _relay
    if _relay is None:
        _relay = _Relay()
        _relay.done.connect(lambda cb, r: cb(r) if cb else None)
        _relay.failed.connect(lambda cb, t: cb(t) if cb else None)
    QThreadPool.globalInstance().start(_Task(fn, _relay, ok, bad))


def wait_idle(ms=5000):
    """Wait for reads still running on worker threads. Called as the app
    quits: a worker that finished after Python had shut down would call into
    it and abort the process."""
    pool = QThreadPool.globalInstance()
    pool.clear()                  # reads not started yet never start
    return pool.waitForDone(ms)
