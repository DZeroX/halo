"""Run `halo` and turn its --json output into Qt signals.

Two kinds of call:

  read(args, callback)    a read command; runs at once, in parallel with
                          anything else, and hands back one JSON document.
  run(args, title=...)    a command that changes things. These go through a
                          queue and run one at a time, because halo takes a
                          lock for each and a second would fail with exit 75.

Each process starts in its own session (setsid), so cancelling a job can
signal the whole process group: halo, the hf download it started and its
progress sampler all stop together, and halo's exit hook still runs.
"""

import collections
import json
import os
import signal
import sys
import time

from PyQt6.QtCore import QObject, QProcess, QProcessEnvironment, QTimer, pyqtSignal

from . import paths

EXIT_BUSY = 75
EXIT_CONFIRM = 3
EXIT_USAGE = 2
DEBUG = os.environ.get("HALO_GUI_DEBUG") == "1"


def debug(*args):
    if DEBUG:
        sys.stderr.write("[halo-gui %s] %s\n" % (time.strftime("%H:%M:%S"), " ".join(str(a) for a in args)))
        sys.stderr.flush()



def split_yes(args):
    """Callers confirm by appending "--yes"; return (confirmed, the other args).

    Only a trailing "--yes" counts, and not when it is the value of a free-text
    option before it (a note that reads "--yes")."""
    args = list(args)
    if len(args) >= 2 and args[-1] == "--yes" and args[-2] not in ("--note", "--system"):
        return True, args[:-1]
    return False, args

class Job(QObject):
    """One halo process."""

    message = pyqtSignal(dict)        # each JSON Lines event, or {"ev": "text", "msg": line}
    changed = pyqtSignal()          # state, progress or output changed
    finished = pyqtSignal(object)   # self

    _next_id = 1

    def __init__(self, args, title=None, queued=False, stream=True, parent=None, raw=False):
        super().__init__(parent)
        self.id = Job._next_id
        Job._next_id += 1
        self.args = list(args)
        self.title = title or "halo " + " ".join(args)
        self.queued = queued
        self.stream = stream and not raw
        self.raw = raw              # plain text out, no --json (help pages)
        self.text = ""
        # queued, running, done, failed, cancelled, busy (hit another command's
        # lock), waiting (busy, and runs again once the lock is free)
        self.state = "queued"
        self.rc = None
        self.declined = False      # a confirmation or "Run when free" was answered no
        self.doc = None
        # Bounded: a log follower streams for hours.
        self.events = collections.deque(maxlen=5000)
        self.dispatch = None        # how to run it again (set by app.Ctx.run, so retries keep its handling)
        self.stderr = []
        self.quiet = False
        self.progress = None        # (done, total) from download progress events
        self.rate = None            # bytes per second, smoothed
        self.created = time.time()
        self.started = None
        self.ended = None
        self.proc = None
        self.pgid = None            # its process group (setsid makes it the pid), for the final SIGKILL
        self.shutdown = False       # stopped because the app quits: no callbacks, no dialogs
        self._buf = b""
        self._ebuf = b""
        self._out = b""
        self._last_progress = None

    # -- lifecycle -------------------------------------------------------
    def start(self):
        self.state = "running"
        self.started = time.time()
        self.proc = QProcess(self)
        env = QProcessEnvironment.systemEnvironment()
        env.insert("HALO_BIN", paths.halo_bin())
        self.proc.setProcessEnvironment(env)
        self.proc.setProgram("setsid")
        # Global options first, then "--": any argument after it, even a note
        # that reads "--yes", stays an argument.
        yes, rest = split_yes(self.args)
        self.proc.setArguments([paths.halo_bin()] + ([] if self.raw else ["--json"]) + (["--yes"] if yes else [])
                               + ["--"] + rest)
        self.proc.setStandardInputFile(QProcess.nullDevice())
        self.proc.readyReadStandardOutput.connect(self._on_stdout)
        self.proc.readyReadStandardError.connect(self._on_stderr)
        self.proc.finished.connect(self._on_finished)
        self.proc.errorOccurred.connect(self._on_error)
        self.proc.start()
        # QProcess's child is never a process group leader, so setsid does
        # not fork: it makes the process its own group, pid == pgid.
        self.pgid = int(self.proc.processId()) or None
        debug("start", self.id, self.args)
        self.changed.emit()

    @property
    def not_run(self):
        """True when the command did not fail but was not done: declined,
        still waiting for the lock, or cancelled. Pages say nothing then."""
        return self.declined or self.state in ("busy", "waiting", "cancelled")

    def cancel(self):
        if self.state == "waiting":
            # It finished once already (busy) and only waits for the lock:
            # finish again as cancelled, so its caller and the CLI let go.
            self.state = "cancelled"
            self.changed.emit()
            self.finished.emit(self)
            return
        if self.state == "queued":
            self.state = "cancelled"
            self.ended = time.time()
            self.changed.emit()
            self.finished.emit(self)
            return
        if self.proc and self.proc.state() != QProcess.ProcessState.NotRunning:
            self.state = "cancelled"
            pid = int(self.proc.processId())
            try:
                os.killpg(pid, signal.SIGTERM)
            except (ProcessLookupError, PermissionError):
                self.proc.terminate()
            # Escalate if it ignores SIGTERM.
            QTimer.singleShot(8000, self._kill_hard)

    def _kill_hard(self):
        if self.proc and self.proc.state() != QProcess.ProcessState.NotRunning:
            try:
                os.killpg(int(self.proc.processId()), signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                self.proc.kill()

    @property
    def running(self):
        return self.state in ("queued", "running", "waiting")

    @property
    def elapsed(self):
        if not self.started:
            return 0
        return (self.ended or time.time()) - self.started

    def error_text(self):
        for ev in reversed(self.events):
            if ev.get("ev") == "error":
                return ev.get("msg", "")
        for line in reversed(self.stderr):
            if line.startswith("error:"):
                return line[6:].strip()
        return self.stderr[-1] if self.stderr else ""

    # -- output ------------------------------------------------------------
    def _on_stdout(self):
        data = bytes(self.proc.readAllStandardOutput())
        if not self.stream:
            self._out += data
            return
        self._buf += data
        while b"\n" in self._buf:
            line, self._buf = self._buf.split(b"\n", 1)
            self._line(line.decode("utf-8", "replace"))

    def _line(self, text):
        text = text.rstrip("\r")
        if not text.strip():
            return
        try:
            ev = json.loads(text)
            if not isinstance(ev, dict):
                ev = {"ev": "text", "msg": text}
        except ValueError:
            ev = {"ev": "text", "msg": text}
        ev.setdefault("ev", "data")
        if ev["ev"] == "progress":
            self._progress(ev)
        else:
            self.events.append(ev)
        self.message.emit(ev)
        self.changed.emit()

    def _progress(self, ev):
        done, total = ev.get("done", 0), ev.get("total", 0)
        now = time.time()
        if self._last_progress:
            t0, d0 = self._last_progress
            if now > t0 and done >= d0:
                inst = (done - d0) / (now - t0)
                self.rate = inst if self.rate is None else 0.7 * self.rate + 0.3 * inst
        self._last_progress = (now, done)
        self.progress = (done, total)

    def _on_stderr(self):
        # Whole lines only: a read can end in the middle of one.
        self._ebuf += bytes(self.proc.readAllStandardError())
        if b"\n" not in self._ebuf:
            return
        text, self._ebuf = self._ebuf.rsplit(b"\n", 1)
        self._stderr_lines(text)

    def _stderr_lines(self, data):
        for line in data.decode("utf-8", "replace").splitlines():
            line = line.rstrip("\r")
            if line.strip():
                self.stderr.append(line)
                if self.stream:
                    self.message.emit({"ev": "stderr", "msg": line})
        self.changed.emit()

    def _on_error(self, err):
        if err == QProcess.ProcessError.FailedToStart:
            self.stderr.append("could not start %s" % paths.halo_bin())
            self._finish(127)

    def _on_finished(self, code, status):
        if self._buf:
            self._line(self._buf.decode("utf-8", "replace"))
            self._buf = b""
        if self._ebuf:
            self._stderr_lines(self._ebuf)
            self._ebuf = b""
        if status == QProcess.ExitStatus.CrashExit and self.state != "cancelled":
            code = code or 1
        self._finish(code)

    def _finish(self, code):
        if self.ended:
            return
        debug("finish", self.id, self.args, "rc=%s" % code, self.error_text() if code else "")
        self.rc = code
        self.ended = time.time()
        if self.raw:
            self.text = self._out.decode("utf-8", "replace")
        elif not self.stream:
            text = self._out.decode("utf-8", "replace").strip()
            try:
                self.doc = json.loads(text) if text else None
            except ValueError:
                # An error event, or several lines: keep the last parsable one.
                for line in reversed(text.splitlines()):
                    try:
                        self.events.append(json.loads(line))
                        break
                    except ValueError:
                        continue
        if self.state != "cancelled":
            if code == EXIT_BUSY:
                self.state = "busy"
            else:
                self.state = "done" if code == 0 else "failed"
        self.changed.emit()
        self.finished.emit(self)


class HaloCli(QObject):
    """Starts jobs. Commands that change things run one at a time."""

    job_added = pyqtSignal(object)
    job_finished = pyqtSignal(object)
    busy = pyqtSignal(object)            # a queued job hit another halo command's lock

    def __init__(self, parent=None):
        super().__init__(parent)
        self.jobs = []                   # every queued or long-running job, for the Activity page
        self._queue = []
        self._current = None
        self._readers = set()
        self._waiting = {}               # job -> its state_changed handler: retried when the lock frees
        self.shutting_down = False       # set by shutdown(): finished jobs call nobody back

    # -- reads ---------------------------------------------------------------
    # A read command (state, a Hub search, a model card) that has not
    # answered in this long is stopped, so nothing waits on it forever.
    READ_TIMEOUT_MS = 180000

    def read(self, args, callback=None, error=None):
        """Run a read command; callback(doc) on success, error(job) otherwise."""
        job = Job(args, stream=False, parent=self)
        self._readers.add(job)
        QTimer.singleShot(self.READ_TIMEOUT_MS, lambda j=job: j.cancel() if j in self._readers else None)

        def done(j):
            self._readers.discard(j)
            if self.shutting_down:
                pass                     # stopped by the quit: nobody is waiting for it
            elif j.rc == 0 and j.doc is not None:
                if callback:
                    callback(j.doc)
            elif error:
                error(j)
            j.deleteLater()

        job.finished.connect(done)
        job.start()
        return job

    def text(self, args, callback):
        """Run a command for its plain-text output; callback(text, job)."""
        job = Job(args, stream=False, raw=True, parent=self)
        self._readers.add(job)
        QTimer.singleShot(self.READ_TIMEOUT_MS, lambda j=job: j.cancel() if j in self._readers else None)

        def done(j):
            self._readers.discard(j)
            if not self.shutting_down:
                callback(j.text, j)
            j.deleteLater()

        job.finished.connect(done)
        job.start()
        return job

    # -- changes -------------------------------------------------------------
    def run(self, args, title=None, queued=True, on_done=None, quiet=False):
        """Run a command that changes things, or a long one worth watching.

        queued=True puts it in line behind other changes (halo would refuse a
        second locked command anyway). queued=False starts it now: benchmarks,
        log followers, doctor.

        on_done(job) runs after the queue has moved on, so a dialog it opens
        never holds up the next command (or leaves this one shown as working).
        """
        job = Job(args, title=title, queued=queued, stream=True, parent=self)
        job.quiet = quiet          # helpers (log followers, dry runs) stay off the Activity page
        job.finished.connect(self._on_job_finished)
        if on_done:
            job.finished.connect(lambda j: on_done(j))
        self.jobs.append(job)
        self.job_added.emit(job)
        if queued:
            self._queue.append(job)
            self._pump()
        else:
            job.start()
        return job

    def running_job(self):
        return self._current

    def _pump(self):
        if self._current is not None or self.shutting_down:
            return
        while self._queue:
            job = self._queue.pop(0)
            if job.state == "cancelled":
                continue
            self._current = job
            job.start()
            return

    def _on_job_finished(self, job):
        # Bookkeeping first: the next queued command starts before anyone
        # (the status bar, a page, a dialog) hears about this one.
        if job is self._current:
            self._current = None
        self._stop_waiting(self._waiting.pop(job, None))
        self._pump()
        self.job_finished.emit(job)
        if job.state == "busy":
            self.busy.emit(job)
        if job.quiet and job in self.jobs:
            # Helpers (log followers, dry runs, doctor) are not listed on the
            # Activity page; drop them so they do not pile up. The page that
            # started one keeps it alive as long as it holds a reference.
            self.jobs.remove(job)
            job.setParent(None)

    def retry(self, job, keep_yes=False):
        """Run a finished job again.

        Without keep_yes the --yes given after the original confirmation is
        dropped, so a destructive command asks again instead of repeating
        silently. It goes through the same handling as the original run
        (confirmation on exit 3, the caller's on_done, failure dialogs)."""
        args = list(job.args) if keep_yes else split_yes(job.args)[1]
        if job.dispatch:
            return job.dispatch(args)
        return self.run(args, title=job.title, queued=job.queued, quiet=job.quiet)

    def retry_when_free(self, job, state_store):
        """Re-queue a job that hit the lock once the other command finishes.

        No polling: halo's lock file is watched, so the store reports the
        moment it is released (and its own timer is the fallback). Meanwhile
        the job is "waiting": listed as pending, and Cancel drops it."""
        if job in self._waiting or self.shutting_down:
            return
        job.state = "waiting"
        job.changed.emit()

        def check(st):
            if job.state != "waiting":
                self._stop_waiting(self._waiting.pop(job, None))
                return
            if ((st or {}).get("lock") or {}).get("held"):
                return
            self._stop_waiting(self._waiting.pop(job, None))
            job.state = "busy"           # replaced by the new run
            job.changed.emit()
            # Already confirmed; it only waited for the lock.
            self.retry(job, keep_yes=True)

        self._waiting[job] = (state_store, check)
        state_store.state_changed.connect(check)
        # The lock was held a moment ago; read again rather than trust a
        # state from before the busy run. Forced: a read already under way
        # may have started before the other command took the lock, and its
        # answer ("free") would retry straight into the lock again.
        state_store.refresh(force=True)

    @staticmethod
    def _stop_waiting(entry):
        if entry:
            store, check = entry
            try:
                store.state_changed.disconnect(check)
            except TypeError:
                pass

    def waiting(self):
        return list(self._waiting)

    def clear_finished(self):
        for j in self.jobs:
            if not j.running:
                j.setParent(None)
        self.jobs = [j for j in self.jobs if j.running]

    def pending(self):
        """Commands that change things and have not finished: running, queued,
        or waiting for another command's lock."""
        return [j for j in self.jobs if j.queued and j.running]

    def shutdown(self, wait_ms=8000):
        """Stop everything still running, the way Cancel does: SIGTERM to each
        process group, so halo's exit hook runs and a download's hf process
        and progress sampler stop with it. Queued and waiting jobs are dropped.
        Whatever has not ended after wait_ms gets SIGKILL, the whole group.
        Jobs stopped here call nobody back. Safe to call twice; the second
        call does nothing. The app asks before quitting with changes in
        progress."""
        if self.shutting_down:
            return
        self.shutting_down = True
        jobs = list(self.jobs) + list(self._readers)
        for job in jobs:
            if job.running:
                job.shutdown = True
                job.cancel()
        deadline = time.monotonic() + wait_ms / 1000
        for job in jobs:
            if job.proc is not None and job.proc.state() != QProcess.ProcessState.NotRunning:
                left = max(0, int((deadline - time.monotonic()) * 1000))
                job.proc.waitForFinished(left)
        # A QTimer cannot escalate while this blocks, and QProcess's own
        # cleanup kills only the group leader: SIGKILL every group still
        # there (halo that ignored SIGTERM, or the hf and sampler it left).
        # Only groups stopped by this call, seconds ago: the kernel does not
        # hand out a group's id while any member lives, and pids are not
        # reused within seconds, so this cannot hit an unrelated group.
        for job in jobs:
            if job.shutdown and job.pgid:
                try:
                    os.killpg(job.pgid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    pass
        for job in jobs:
            if job.proc is not None and job.proc.state() != QProcess.ProcessState.NotRunning:
                job.proc.waitForFinished(1000)
