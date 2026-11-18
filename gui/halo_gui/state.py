"""The GUI's picture of halo, rebuilt by halo's own read functions called
in-process (core.py), falling back to `halo ... --json`.

Refreshes when halo's config files change (whoever changed them: this GUI,
a terminal, or an editor), when a job finishes, and on a slow timer.
"""

import os
import time

from PyQt6.QtCore import QFileSystemWatcher, QObject, QTimer, pyqtSignal

from . import core, paths

# A read still pending after this long is treated as lost, so one hung read
# can never stop the window from refreshing again.
STALE_S = 30

WATCHED = ("slots.conf", "config.env", "models.user.json", "resolved.json",
           "llama-swap.yaml", "models.json", ".halo.lock")


class StateStore(QObject):
    state_changed = pyqtSignal(dict)      # halo state --json
    options_changed = pyqtSignal(dict)    # halo models options --json
    config_changed = pyqtSignal(dict)     # halo config --show --json
    error = pyqtSignal(str)

    def __init__(self, cli, parent=None):
        super().__init__(parent)
        self.cli = cli
        self.state = None
        self.options = None
        self.config = None
        self._pending = {}
        self._gen = {}
        self._debounce = QTimer(self, singleShot=True, interval=400)
        self._debounce.timeout.connect(self.refresh_all)
        self._timer = QTimer(self, interval=5000)
        self._timer.timeout.connect(self.refresh)
        self._timer.start()

        self._watcher = QFileSystemWatcher(self)
        self._watch()
        self._watcher.fileChanged.connect(self._on_fs)
        self._watcher.directoryChanged.connect(self._on_fs)
        cli.job_finished.connect(lambda job: self._debounce.start() if job.queued else None)

    def _watch(self):
        cfg = paths.config_dir()
        if os.path.isdir(cfg) and cfg not in self._watcher.directories():
            self._watcher.addPath(cfg)
        elif not os.path.isdir(cfg):
            # Fresh install: watch the parent until halo creates its folder.
            parent = os.path.dirname(cfg)
            if os.path.isdir(parent) and parent not in self._watcher.directories():
                self._watcher.addPath(parent)
        for name in WATCHED:
            f = os.path.join(cfg, name)
            if os.path.exists(f) and f not in self._watcher.files():
                self._watcher.addPath(f)

    def _on_fs(self, _path):
        # Files replaced by rename drop out of the watcher; add them back.
        self._watch()
        self._debounce.start()

    def set_interval(self, ms):
        self._timer.setInterval(ms)

    # -- refreshers --------------------------------------------------------
    def _once(self, key, args, signal, attr, fn):
        started = self._pending.get(key)
        if started and time.monotonic() - started < STALE_S:
            return
        self._pending[key] = time.monotonic()
        # Results land in order: a read that was given up on and answers
        # late must not overwrite a newer one.
        self._gen[key] = gen = self._gen.get(key, 0) + 1

        def ok(doc):
            if gen != self._gen.get(key):
                return
            self._pending[key] = None
            setattr(self, attr, doc)
            signal.emit(doc)

        def bad_job(job):
            self._pending[key] = None
            self.error.emit("halo %s: %s" % (" ".join(args), job.error_text() or "exit %s" % job.rc))

        def bad_text(text):
            # The in-process read failed: fall back to the command.
            self._pending[key] = None
            self.cli.read(args, ok, bad_job)

        if core.core() is not None:
            core.run_async(fn, ok, bad_text)
        else:
            self.cli.read(args, ok, bad_job)

    def refresh(self):
        self._once("state", ["state"], self.state_changed, "state", core.state_doc)

    def refresh_options(self):
        self._once("options", ["models", "options"], self.options_changed, "options", core.options_doc)

    def refresh_config(self):
        self._once("config", ["config", "--show"], self.config_changed, "config", core.config_doc)

    def refresh_all(self):
        self.refresh()
        self.refresh_options()
        self.refresh_config()

    # -- helpers -------------------------------------------------------------
    @property
    def port(self):
        return ((self.state or {}).get("service") or {}).get("port", 8080)

    @property
    def active(self):
        return bool(((self.state or {}).get("service") or {}).get("active"))

    def slots(self):
        return (self.state or {}).get("slots") or []

    def slot_names(self):
        return [s["slot"] for s in self.slots()]

    def model(self, model_id):
        for m in (self.options or {}).get("models", []):
            if m.get("id") == model_id:
                return m
        return None
