"""Core: the CLI runner, jobs, the lock, state reads, the window and tray.

Part of the GUI smoke test: run tests/test_gui_smoke.py, which imports the
check_*.py files in order. They share one app, window and sandbox, and later
ones build on what earlier ones did (slots added, settings saved, ctx.run
replaced by a recorder), so run the whole test, not a file on its own.
"""

from harness import *

logs = win.pages["logs"]


print("Core fixes")
import io
import time as _time

from halo_gui import cli as C
from halo_gui import core as GC
from halo_gui import dialogs as D
from halo_gui import state as GS
from halo_gui.cli import Job
from PyQt6 import sip
from PyQt6.QtCore import QObject, Qt, pyqtSignal
from PyQt6.QtGui import QExposeEvent, QRegion

# A stand-in for the halo program: the last argument says how to behave.
stub = os.path.join(sb, "stub-halo")
stub_pids = os.path.join(sb, "stub.pids")
stub_lock = os.path.join(sb, "stub.locked")
with open(stub, "w") as fh:
    fh.write("""#!/bin/bash
cmd="${@: -1}"
case "$cmd" in
  stubborn) trap '' TERM; sleep 300 & echo "$$ $!" >> '%s'; wait ;;
  busy) if [ -e '%s' ]; then echo '{"ev":"error","msg":"locked"}'; exit 75; fi; echo '{"ev":"done"}' ;;
  split) printf 'hel' >&2; sleep 0.3; printf 'lo\\n' >&2; printf 'tail' >&2 ;;
  slow) sleep 0.5 ;;
  fail) echo '{"ev":"error","msg":"nope"}'; exit 1 ;;
  *) echo '{}' ;;
esac
""" % (stub_pids, stub_lock))
os.chmod(stub, 0o755)
real_bin = os.environ["HALO_BIN"]
os.environ["HALO_BIN"] = stub

def gone(pid):
    try:
        with open("/proc/%d/stat" % pid) as fh:
            return fh.read().rsplit(")", 1)[1].split()[0] in ("Z", "X")
    except OSError:
        return True

class Win:                       # what Ctx.run needs of the window
    def __init__(self, answer):
        self.answer, self.asked, self.failed = answer, [], []

    def ask_run_when_free(self, job):
        self.asked.append(job.title)
        return self.answer

    def job_failed(self, job):
        self.failed.append(job.title)

class FakeStore(QObject):
    state_changed = pyqtSignal(dict)

    def __init__(self):
        super().__init__()
        self.state, self.refreshed, self.forced = {"lock": {"held": True}}, 0, 0

    def refresh(self, force=False):
        self.refreshed += 1
        self.forced += bool(force)

try:
    # 1. The queue moves on before the caller's on_done (and its dialogs).
    c1 = HaloCli()
    seen1 = {}
    j2 = []
    j1 = c1.run(["slow"], "first", on_done=lambda j: seen1.update(current=c1.running_job(),
                                                                   second=j2[0].state))
    j2.append(c1.run(["ok"], "second"))
    wait_for(lambda: not j2[0].running, 10000)
    t("on_done runs after the next queued job started",
      seen1.get("current") is j2[0] and seen1.get("second") == "running", seen1)
    # A failure dialog waits until the signal is handled.
    c1b = HaloCli()
    ctx1 = A.Ctx(c1b, store, router, telemetry)
    ctx1.window = Win(False)
    jf = ctx1.run(["fail"], "failing")
    during = []
    jf.finished.connect(lambda j: during.append(list(ctx1.window.failed)))
    wait_for(lambda: ctx1.window.failed, 10000)
    t("the failure dialog opens after the job's signal", during == [[]] and ctx1.window.failed == ["failing"],
      (during, ctx1.window.failed))

    # 2. Jobs stopped by quitting call nobody back.
    c2 = HaloCli()
    ctx2 = A.Ctx(c2, store, router, telemetry)
    ctx2.window = Win(False)
    calls2 = []
    ctx2.run(["slow"], "a", on_done=lambda j: calls2.append("a"))
    ctx2.run(["slow"], "b", on_done=lambda j: calls2.append("b"))
    ctx2.quitting = True
    c2.shutdown()
    QTest.qWait(300)
    t("jobs stopped by the quit call nobody back", calls2 == [] and not ctx2.window.failed, calls2)
    notes = []
    real_notify = tray.notify
    tray.notify = lambda *a: notes.append(a)
    jq = Job(["models", "pull", "coder"], queued=True)
    jq.state, jq.shutdown, jq.progress, jq.started, jq.ended = "cancelled", True, (1, 2), 1.0, 100.0
    win.on_job_finished(jq)
    t("no 'failed' notification for a job the quit stopped", notes == [], notes)
    jq.shutdown = False
    win.isActiveWindow = lambda: False
    win.on_job_finished(jq)
    del win.isActiveWindow
    tray.notify = real_notify
    t("other finished downloads still notify", len(notes) == 1, notes)

    # 3. Shutdown SIGKILLs a process group that ignores SIGTERM, once.
    c3 = HaloCli()
    j3 = c3.run(["stubborn"], "stubborn", queued=False)
    r3 = c3.read(["stubborn"])
    wait_for(lambda: os.path.exists(stub_pids) and len(open(stub_pids).read().split()) >= 4, 10000)
    pids = [int(p) for p in open(stub_pids).read().split()]
    pid3 = j3.pgid
    t("a job is its own process group", pid3 and os.getpgid(pid3) == pid3, (pid3, pid3 and os.getpgid(pid3)))
    t0 = _time.monotonic()
    c3.shutdown(wait_ms=500)
    took = _time.monotonic() - t0
    t("shutdown does not wait past its deadline", took < 4, took)
    t("halo, its children and readers are SIGKILLed", wait_for(lambda: all(gone(p) for p in pids), 5000),
      [(p, gone(p)) for p in pids])
    t0 = _time.monotonic()
    c3.shutdown()
    t("a second shutdown does nothing", _time.monotonic() - t0 < 0.1 and c3.shutting_down)
    t("its jobs were marked as stopped by the quit", j3.shutdown and r3.shutdown, (j3.shutdown, r3.shutdown))

    # 4. Declining "Run when free" still reports back.
    open(stub_lock, "w").close()
    c4 = HaloCli()
    ctx4 = A.Ctx(c4, store, router, telemetry)
    ctx4.window = Win(False)
    got4 = []
    ctx4.run(["busy"], "busy one", on_done=lambda j: got4.append(j.state))
    wait_for(lambda: got4, 10000)
    t("declining run-when-free calls on_done", got4 == ["busy"] and ctx4.window.asked == ["busy one"],
      (got4, ctx4.window.asked))

    # 5 and 15. Run when free: waits on the lock file's state, no timer;
    # pending, cancellable; on_job follows the replacement job.
    c5 = HaloCli()
    fs = FakeStore()
    ctx5 = A.Ctx(c5, fs, router, telemetry)
    ctx5.window = Win(True)
    done5, jobs5 = [], []
    ctx5.run(["busy"], "waits", on_done=lambda j: done5.append(j.state), on_job=jobs5.append)
    wait_for(lambda: jobs5[0].state == "waiting", 10000)
    t("a job waiting for the lock is 'waiting'", jobs5[0].state == "waiting", jobs5[0].state)
    t("and counts as pending (quit asks)", jobs5[0] in c5.pending(), c5.pending())
    timers = c5.findChildren(QTimer, options=Qt.FindChildOption.FindDirectChildrenOnly)
    t("no polling timer", not timers and fs.refreshed == 1, (timers, fs.refreshed))
    t("its one state read is forced past a read already under way", fs.forced == 1, fs.forced)
    fs.state_changed.emit({"lock": {"held": True}})
    QTest.qWait(100)
    t("still waits while the lock is held", jobs5[0].state == "waiting" and len(jobs5) == 1)
    os.remove(stub_lock)
    fs.state_changed.emit({"lock": {"held": False}})
    wait_for(lambda: done5, 10000)
    t("a free lock runs it again and reports back", done5 == ["done"], done5)
    t("on_job is told about the replacement job", len(jobs5) == 2 and jobs5[1] is not jobs5[0]
      and jobs5[1].args == ["busy"], [j.args for j in jobs5])
    t("the replaced job is no longer pending", jobs5[0] not in c5.pending(), jobs5[0].state)
    open(stub_lock, "w").close()
    done5b = []
    w5 = ctx5.run(["busy"], "cancel me", on_done=lambda j: done5b.append(j.state))
    wait_for(lambda: w5.state == "waiting", 10000)
    w5.cancel()
    t("cancelling a waiting job reports back", done5b == ["cancelled"] and w5 not in c5.pending(), done5b)
    os.remove(stub_lock)
    fs.state_changed.emit({"lock": {"held": False}})
    QTest.qWait(300)
    t("and it does not run later", len([j for j in c5.jobs if j.title == "cancel me"]) == 1,
      [j.title for j in c5.jobs])

    # 15. Setup and Benchmarks follow a replacement job.
    two = [Job(["setup"], "Setup"), Job(["setup", "--yes"], "Setup")]
    real_run5 = ctx.run

    def fake_run(args, title=None, **kw):
        for j in two:
            kw["on_job"](j)
        return two[0]

    ctx.run = fake_run
    win.pages["setup"].run_setup()
    t("setup's console follows the replacement job", win.pages["setup"].console.job is two[1])
    bench = win.pages["bench"]
    bench.ctx_rows = []
    bench.start(["bench-ctx", "coder"], "Context benchmark coder")
    ctx.run = real_run5
    t("bench's console follows the replacement job", bench.console.job is two[1])
    two[1].message.emit({"ev": "ctx_row", "size": 32768, "pp": 100.0, "tg": 10.0, "fill_s": 3,
                         "status": "comfortable"})
    t("and its rows", len(bench.ctx_rows) == 1, bench.ctx_rows)

    # 13. stderr comes in whole lines.
    c13 = HaloCli()
    j13 = c13.run(["split"], "split", queued=False, quiet=True)
    wait_for(lambda: not j13.running, 10000)
    t("stderr lines are not split by reads", j13.stderr == ["hello", "tail"], j13.stderr)
finally:
    os.environ["HALO_BIN"] = real_bin
    for f in (stub_lock,):
        if os.path.exists(f):
            os.remove(f)

# 6. The version facts are cached and read again after update or setup.
views = GC.core()[1]
real_vj = views.version_json
vcalls = []
views.version_json = lambda h: (vcalls.append(1), real_vj(h))[1]
GC.invalidate_version()
d6 = GC.state_doc()
GC.state_doc()
t("state reads the version once", len(vcalls) == 1 and (d6.get("version") or {}).get("version"), vcalls)
store._on_job_finished(Job(["update"], queued=True))
GC.state_doc()
t("and again after an update", len(vcalls) == 2, vcalls)
views.version_json = real_vj

# 7. Fewer wake-ups: no 1 s timer without a job, one icon per look, a
# tooltip only when it changes.
idle(ctx)
win.update_job_status()
t("the job timer stops with nothing running", not win.job_timer.isActive())
real_cur, real_on = ctx.cli._current, win.on_screen
ctx.cli._current, win.on_screen = Job(["x"]), True
win.update_job_status()
ticking = win.job_timer.isActive()
ctx.cli._current, win.on_screen = real_cur, real_on
win.update_job_status()
t("and runs while one does", ticking and not win.job_timer.isActive())
t("status icons are rendered once per look", A.status_icon("#123456", True) is A.status_icon("#123456", True))

class Icon:
    def __init__(self):
        self.icons, self.tips = 0, 0

    def setIcon(self, _i):
        self.icons += 1

    def setToolTip(self, _t):
        self.tips += 1

real_icon = tray.icon
tray.icon = Icon()
tray.look = None
tray.on_state({"service": {"active": False}})
tray.on_state({"service": {"active": False}})
tray.on_sample({"gpu": {"busy_pct": 3}})
tray.on_sample({"gpu": {"busy_pct": 3}})
t("the tray icon is set only when it changes", tray.icon.icons == 1, tray.icon.icons)
t("the tooltip is set only when it changes", tray.icon.tips == 1, tray.icon.tips)
tray.icon = real_icon

# 8 and 14. Minimised or unexposed counts as hidden for the current page.
win.show_page("dashboard")
QTest.qWait(200)
dash = win.pages["dashboard"]
seen8 = []
dash.on_show = lambda **kw: seen8.append("show")
dash.on_hide = lambda: seen8.append("hide")
win.showMinimized()
QTest.qWait(200)
t("minimising tells the page it is hidden", seen8[-1:] == ["hide"], seen8)
win.showNormal()
QTest.qWait(200)
t("restoring tells it it is shown", seen8[-1:] == ["show"], seen8)

class Unexposed:
    def isExposed(self):
        return False

handle = win._filtered
win.windowHandle = lambda: Unexposed()
QApplication.sendEvent(handle, QExposeEvent(QRegion()))
QTest.qWait(100)
t("an unexposed window counts as hidden", seen8[-1:] == ["hide"] and not win.on_screen, seen8)
del win.windowHandle
QApplication.sendEvent(handle, QExposeEvent(QRegion(0, 0, 10, 10)))
QTest.qWait(100)
t("exposed again, it is shown", seen8[-1:] == ["show"] and win.on_screen, seen8)
del dash.on_show, dash.on_hide

# 9. A second launch passes its activation token on.
os.environ["XDG_ACTIVATION_TOKEN"] = "tok-1"
t("the show message carries the token", A.show_message("logs") == "show logs tok-1" and
  A.show_message(None) == "show  tok-1", (A.show_message("logs"), A.show_message(None)))
os.environ.pop("XDG_ACTIVATION_TOKEN")
t("and stays the old message without one", A.show_message(None) == "show ", repr(A.show_message(None)))
shown9 = []
real_bu, real_sp = win.bring_up, win.show_page
win.bring_up = lambda: shown9.append(("up", os.environ.get("XDG_ACTIVATION_TOKEN")))
win.show_page = lambda p, **kw: shown9.append((p, os.environ.get("XDG_ACTIVATION_TOKEN")))
A.on_message(ctx, "show  tok-2\n")
A.on_message(ctx, "show logs tok-3\n")
A.on_message(ctx, "show logs\n")
win.bring_up, win.show_page = real_bu, real_sp
os.environ.pop("XDG_ACTIVATION_TOKEN", None)
t("the running app activates with the token", shown9 == [("up", "tok-2"), ("logs", "tok-3"), ("logs", "tok-3")],
  shown9)

# 10. One instance: a locked decision, and connections read without blocking.
srv10 = A.single_instance(None)
t("the first launch listens", srv10 is not None and srv10.isListening())
lk = A.instance_lock()
t("the instance lock is released", lk.tryLock(0))
lk.unlock()
got10 = []
A.serve(srv10, got10.append)
t("a second launch finds it", A.single_instance("logs") is None)
A.send_to_running("quit")
wait_for(lambda: len(got10) == 2, 3000)
t("each connection's line arrives", sorted(got10) == ["quit\n", "show logs\n"], got10)
QTest.qWait(100)
from PyQt6.QtNetwork import QLocalSocket

t("and the connections are freed", not srv10.findChildren(QLocalSocket), srv10.findChildren(QLocalSocket))
srv10.close()

# 11. In-process reads: failures logged, given up after a few, stale ones ignored.
s11 = StateStore(HaloCli())
s11._timer.stop()
reads = []
s11.cli.read = lambda args, cb=None, err=None: reads.append((cb, err))

def boom():
    raise RuntimeError("boom")

real_debug = C.DEBUG
C.DEBUG = True
buf = io.StringIO()
real_err = sys.stderr
sys.stderr = buf
try:
    for i in range(GS.CORE_MAX_FAILS):
        s11._pending["x"] = None
        s11._once("x", ["state"], s11.state_changed, "state", boom)
        wait_for(lambda i=i: len(reads) == i + 1, 5000)
finally:
    sys.stderr = real_err
    C.DEBUG = real_debug
t("a failed in-process read is logged with its traceback", "boom" in buf.getvalue(), buf.getvalue()[-300:])
t("after %d failures only the command is used" % GS.CORE_MAX_FAILS, "x" in s11._no_core)
s11._pending["x"] = None
s11._once("x", ["state"], s11.state_changed, "state", boom)
t("so the next read goes straight to the command", len(reads) == GS.CORE_MAX_FAILS + 1, len(reads))
stale_err = reads[-1][1]
s11._pending["x"] = None
s11._once("x", ["state"], s11.state_changed, "state", boom)
errs11 = []
s11.error.connect(errs11.append)

class Bad:
    rc = 1

    def error_text(self):
        return "stale"

stale_err(Bad())
t("a stale failure does not clear a newer read", s11._pending.get("x") and not errs11, (s11._pending, errs11))

# 12. An error is shown once, however often it happens; all go to stderr.
boxes = []
real_box, real_hook = A.error_box, sys.excepthook
A.error_box = boxes.append
sys.stderr = io.StringIO()
try:
    hook = A.install_excepthook()
    for _ in range(3):
        hook(ValueError, ValueError("same"), None)
    hook(KeyError, KeyError("other"), None)
    printed = sys.stderr.getvalue()
finally:
    sys.stderr = real_err
    A.error_box, sys.excepthook = real_box, real_hook
t("each distinct error opens one box", len(boxes) == 2, len(boxes))
t("and every one is printed", printed.count("ValueError") == 3, printed.count("ValueError"))

# 16. A refill keeps the selected record, even when sorting moves it.
tb = W.table(["id", "n"])
tb.setSortingEnabled(True)
tb.sortByColumn(0, Qt.SortOrder.AscendingOrder)
W.fill_table(tb, [[W.cell(k, k), W.cell(k)] for k in ("b", "a", "c")])
tb.selectRow([W.row_key(tb, r) for r in range(3)].index("b"))
W.fill_table(tb, [[W.cell(k, k), W.cell(k)] for k in ("c", "aa", "b", "a")])
t("the selection follows the record", W.row_key(tb, tb.currentRow()) == "b",
  (tb.currentRow(), W.row_key(tb, tb.currentRow())))
t("a sorting table still sorts", tb.isSortingEnabled() and
  [W.row_key(tb, r) for r in range(4)] == ["a", "aa", "b", "c"], [W.row_key(tb, r) for r in range(4)])
W.fill_table(tb, [[W.cell(k, k), W.cell(k)] for k in ("c", "a")])
t("a record that is gone is not replaced by another", tb.currentRow() == -1, tb.currentRow())

# 17. The quants dialog closed before a slow Hub failure.
caught = []
real_read = ctx.cli.read
ctx.cli.read = lambda args, cb=None, err=None: caught.append(err)
dlg = D.QuantsDialog(ctx, "coder")
ctx.cli.read = real_read
sip.delete(dlg)
try:
    caught[0](Bad())
    ok17 = True
except Exception as e:
    ok17 = e
t("a closed quants dialog ignores a late failure", ok17 is True, ok17)

# --- review fixes ---
# Declined, waiting or cancelled commands are not reported as failures.
shown = []
real_err = W.error
W.error = lambda parent, title, text: shown.append(title)

class J:
    title, rc, state, declined = "Apply settings", 75, "busy", False

    def error_text(self):
        return "halo is busy"

    @property
    def not_run(self):
        return self.declined or self.state in ("busy", "waiting", "cancelled")
j = J()
W.job_error(win, j)
j.state = "cancelled"
W.job_error(win, j)
j.state, j.declined, j.rc = "failed", True, 3
W.job_error(win, j)
t("declined, busy or cancelled commands show no error", shown == [], shown)
j.declined, j.rc = False, 1
W.job_error(win, j)
t("a real failure still does", shown == ["Apply settings"], shown)
W.error = real_err
from halo_gui.cli import Job as _Job

jj = _Job(["config"], title="x")
jj.state = "busy"
t("a busy job counts as not run", jj.not_run)
jj.state, jj.declined = "failed", True
t("so does a declined one", jj.not_run)
jj.declined = False
t("a failed one does not", not jj.not_run)

# The version cache: a read that started before an update does not store
# the old version over the invalidation.
from halo_gui import core as hcore

hcore.invalidate_version()

class V:
    calls = 0

    @staticmethod
    def version_json(_h):
        V.calls += 1
        hcore.invalidate_version()      # an update finishes while this reads
        return {"v": "old"}
hcore.cached_version(None, V)
t("a version read raced by an update is not cached", hcore._version is None)
V.version_json = staticmethod(lambda _h: {"v": "new"})
t("the next read caches", hcore.cached_version(None, V) == {"v": "new"} and hcore._version is not None)
hcore.invalidate_version()

# A forced state read replaces one already under way; the older answer is dropped.
st_reads = []
real_core_ok = hcore.core
real_cli_read = store.cli.read
hcore.core = lambda: None
store.cli.read = lambda args, ok, bad: st_reads.append((ok, bad))
store._pending["state"] = None
seen_states = []
store.state_changed.connect(seen_states.append)
store.refresh()
store.refresh()                       # under way: skipped
store.refresh(force=True)             # forced: a second read
t("a forced state read starts despite one under way", len(st_reads) == 2, len(st_reads))
st_reads[0][0]({"lock": {"held": False}, "old": True})
t("the older read's answer is dropped", seen_states == [], seen_states)
st_reads[1][0]({"lock": {"held": True}})
t("the forced read's answer counts", len(seen_states) == 1 and seen_states[0]["lock"]["held"])
store.state_changed.disconnect(seen_states.append)
hcore.core = real_core_ok
store.cli.read = real_cli_read
store._pending["state"] = None
store.refresh()
wait_for(lambda: store._pending.get("state") is None, 10000)

# Logs: a filter change keeps your place when you scrolled up.
win.show_page("logs")
win.bring_up()
logs.tabs.setCurrentIndex(0)          # the service journal
logs.stop()
logs.level.setCurrentIndex(0)
logs.filter.setText("")
logs.received.clear()
for i in range(3000):
    logs.received.append({"ev": "data", "msg": "row %d" % i, "prio": 6})
logs.redraw()
bar = logs.view.verticalScrollBar()
wait_for(lambda: bar.maximum() > 100, 3000)
bar.setValue(bar.maximum() // 3)
kept = bar.value()
logs.filter.setText("row")
QTest.qWait(400)
t("a filter change keeps your place when scrolled up", bar.value() < bar.maximum() and bar.value() <= kept + 5,
  (bar.value(), kept, bar.maximum()))
bar.setValue(bar.maximum())
logs.filter.setText("ro")
QTest.qWait(400)
t("at the end it stays at the end", bar.value() == bar.maximum(), (bar.value(), bar.maximum()))
logs.filter.setText("")
logs.received.clear()

# A confirming --yes goes before "--"; a note that reads "--yes" stays the note.
from halo_gui.cli import split_yes

t("trailing --yes becomes the global option", split_yes(["models", "clean", "--yes"]) == (True, ["models", "clean"]))
t("a note reading --yes stays an argument",
  split_yes(["profile", "save", "p", "--note", "--yes"]) == (False, ["profile", "save", "p", "--note", "--yes"]))
t("a note then the confirmation",
  split_yes(["profile", "save", "p", "--note", "--yes", "--yes"]) == (True, ["profile", "save", "p", "--note", "--yes"]))

activity = win.pages["activity"]
win.show_page("activity")
QTest.qWait(300)
t("activity lists the changes", activity.table.rowCount() >= 4, activity.table.rowCount())
