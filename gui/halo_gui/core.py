"""halo's own code, called in-process on a worker thread.

Reading halo's state used to mean starting `halo state --json` every few
seconds. The same functions the command line uses are imported from the
package beside the halo program instead, and run off the UI thread, so the
window never waits on them. Changes still go through the halo command (its
lock and its process boundary).
"""

import os
import sys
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


def state_doc():
    context, views, _settings = core()
    return views.state_doc(context.Halo({"json": True}))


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
