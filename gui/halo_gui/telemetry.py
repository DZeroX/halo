"""Live telemetry: the same sampler as `halo telemetry`, loaded in-process.

halo-metrics is a script without a .py extension; load it as a module so
there is exactly one implementation of every sysfs read.
"""

import collections
import importlib.machinery
import importlib.util
import os

from PyQt6.QtCore import QObject, QTimer, pyqtSignal

from . import paths


def load_metrics():
    path = paths.metrics_path()
    if not os.path.exists(path):
        return None
    loader = importlib.machinery.SourceFileLoader("halo_metrics", path)
    spec = importlib.util.spec_from_loader("halo_metrics", loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


class Telemetry(QObject):
    sampled = pyqtSignal(dict)

    HISTORY = 600   # samples kept in memory (10 minutes at 1 Hz)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.metrics = load_metrics()
        self.samples = collections.deque(maxlen=self.HISTORY)
        self.last = None
        self._busy = False
        self._timer = QTimer(self, interval=1000)
        self._timer.timeout.connect(self.tick)
        if self.metrics:
            self._timer.start()
            self.tick()

    @property
    def available(self):
        return self.metrics is not None

    def set_interval(self, ms):
        # setInterval restarts a running timer: only on a real change, or
        # every focus change would push the next poll back.
        if self._timer.interval() != ms:
            self._timer.setInterval(ms)

    def tick(self):
        # Reading sysfs takes a few milliseconds; do it off the UI thread,
        # one read at a time.
        if self._busy:
            return
        self._busy = True
        from . import core
        core.run_async(self.metrics.sample, self._got, self._lost)

    def _lost(self, _text):
        self._busy = False

    def _got(self, s):
        self._busy = False
        self.last = s
        self.samples.append(s)
        self.sampled.emit(s)

    def series(self, getter, seconds=None):
        out = []
        newest = self.samples[-1]["ts"] if self.samples else 0
        for s in self.samples:
            if seconds and newest - s["ts"] > seconds:
                continue
            try:
                v = getter(s)
            except (KeyError, TypeError):
                v = None
            out.append(v)
        return out
