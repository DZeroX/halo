"""Review fixes and the page fixes (Settings, Profiles, Bench, Hub, Logs…).

Part of the GUI smoke test: run tests/test_gui_smoke.py, which imports the
check_*.py files in order. They share one app, window and sandbox, and later
ones build on what earlier ones did (slots added, settings saved, ctx.run
replaced by a recorder), so run the whole test, not a file on its own.
"""

from harness import *

chat = win.pages["chat"]
slots_page = win.pages["slots"]
config_page = win.pages["config"]
logs = win.pages["logs"]


print("Review fixes")
# Custom sampling survives the state refresh.
win.show_page("chat")
chat.tabs.setCurrentIndex(0)
chat.chat.sampling.mode.setCurrentIndex(1)
chat.chat.sampling.temp.setValue(1.7)
store.state_changed.emit(store.state)
QTest.qWait(100)
t("custom sliders survive a refresh", abs(chat.chat.sampling.temp.value() - 1.7) < 1e-6,
  chat.chat.sampling.temp.value())
chat.chat.sampling.mode.setCurrentIndex(0)

# The Slots table is not rebuilt when nothing changed.
win.show_page("slots")
QTest.qWait(300)
before = slots_page.table.cellWidget(0, 2)
store.state_changed.emit(store.state)
QTest.qWait(100)
t("unchanged state keeps the table", slots_page.table.cellWidget(0, 2) is before)

# Meters copy the shared colours instead of changing them.
red_alpha = W.RED.alpha()
m = W.Meter()
m.set(0.95, "x")
m.grab()
t("a meter does not change the shared red", W.RED.alpha() == red_alpha, W.RED.alpha())

# "Run again" does not repeat a confirmation.
from halo_gui.cli import Job

seen = []
old_job = Job(["models", "rm", "coder", "--yes"], queued=True)
old_job.dispatch = lambda args: seen.append(args)
ctx.cli.retry(old_job)
t("run again drops --yes", seen == [["models", "rm", "coder"]], seen)
ctx.cli.retry(old_job, keep_yes=True)
t("run when free keeps it", seen[-1][-1] == "--yes", seen)

# Profile import lets halo ask before replacing.
ran = []
real_run = ctx.run
ctx.run = lambda args, title=None, **kw: ran.append(args)
from PyQt6.QtWidgets import QFileDialog

real_open = QFileDialog.getOpenFileName
QFileDialog.getOpenFileName = staticmethod(lambda *a, **k: ("/tmp/x.tar.gz", ""))
win.pages["profiles"].import_()
QFileDialog.getOpenFileName = real_open
t("import passes no --yes", ran and "--yes" not in ran[-1], ran)

# Bench starts only after the unload finished.
bench = win.pages["bench"]
bench.loaded = lambda slot: True
ran.clear()
pending = []
ctx.run = lambda args, title=None, **kw: (ran.append(args), pending.append(kw.get("on_done")), Job(args))[2]
bench.slot.clear(); bench.slot.addItem("coder")
bench.run_bench()
t("bench waits for the unload", ran == [["unload", "coder"]], ran)

class Done:
    rc = 0
pending[0](Done())
t("then runs", ran[-1][:2] == ["bench", "coder"], ran)

# --- pages fixes ---
print("Pages fixes")
import copy
import time as _time

from PyQt6.QtCore import Qt as _Qt
from PyQt6.QtWidgets import QComboBox as _Combo
from PyQt6.QtWidgets import QLabel as _Label

fix_errors, fix_infos = [], []
stub_error, stub_info, stub_confirm, real_read = W.error, W.info, W.confirm, ctx.cli.read
W.error = lambda parent, title, text: fix_errors.append((title, text))
W.info = lambda parent, title, text: fix_infos.append(text)
reads = []

def fake_read(args, cb=None, err=None):
    reads.append((list(args), cb, err))

class Res:
    """A finished job, as on_done and read error callbacks see it."""
    def __init__(self, rc=0, args=(), err="boom"):
        self.rc, self.args, self.title, self._err = rc, list(args), "job", err
        self.state = "done" if rc == 0 else "failed"

    def error_text(self):
        return self._err

# 1. The catalog opens A to Z.
cat = win.pages["catalog"]
win.show_page("catalog")
wait_for(lambda: cat.table.rowCount() > 1, 8000)
ids = [cat.table.item(r, 0).text() for r in range(cat.table.rowCount())]
t("catalog opens sorted A to Z", len(ids) > 1 and ids == sorted(ids) and
  cat.table.horizontalHeader().sortIndicatorOrder() == _Qt.SortOrder.AscendingOrder, ids[:4])

# 2. Saving one setting keeps the other unsaved edits.
win.show_page("config")
wait_for(lambda: len(config_page.fields) > 2, 8000)
config_page.rebuild(force=True)
editable = [f for f in config_page.fields.values() if isinstance(f.w, _Combo) and f.w.isEditable()]
f1, f2 = editable[0], editable[1]
f1.w.setEditText("777")
f2.w.setEditText("888")
config_page.after(Res(0, ["config", "--set", "%s=777" % f1.key]))
QTest.qWait(600)
f2 = config_page.fields[f2.key]
t("a saved setting does not discard other edits", not config_page.fields[f1.key].changed()
  and f2.changed() and f2.value() == "888", (f1.key, f2.key, f2.value()))
config_page.rebuild(force=True)

# 3. An unchanged config keeps the form; a rebuild keeps the scroll position.
host = config_page.form_host.widget()
store.config_changed.emit(store.config)
t("an unchanged config keeps the settings form", config_page.form_host.widget() is host)
config_page.tabs.setCurrentIndex(0)
QTest.qWait(100)
sbar = config_page.form_host.verticalScrollBar()
sbar.setValue(sbar.maximum() // 2)
pos = sbar.value()
config_page.rebuild(force=True)
t("a rebuild keeps the scroll position", pos > 0 and config_page.form_host.widget() is not host
  and sbar.value() == pos, (pos, sbar.value(), sbar.maximum()))

# 4. The raw config.env save asks before it unsets anything.
env_path = os.path.join(cfg, "config.env")
env_before = open(env_path).read() if os.path.exists(env_path) else ""
with open(env_path, "w") as fh:
    fh.write(env_before + ("" if env_before.endswith("\n") or not env_before else "\n") + "HALO_UBATCH=512\n")
store.refresh_config()
wait_for(lambda: any(s["key"] == "HALO_UBATCH" and s.get("source") == "file"
                     for s in (store.config or {}).get("settings") or []), 8000)
config_page.load_raw()
config_page.raw.setPlainText("\n".join(x for x in config_page.raw.toPlainText().splitlines()
                                       if not x.startswith("HALO_UBATCH=")))
ran.clear(); pending.clear()
n_asked = len(asked)
W.confirm = lambda parent, title, text, **kw: asked.append(title) or False
config_page.save_raw()
W.confirm = stub_confirm
t("raw save asks before removing a setting", asked[n_asked:] == ["Save config.env"] and not ran,
  (asked[n_asked:], ran))
config_page.save_raw()
t("and removes it once confirmed", ran == [["config", "--unset", "HALO_UBATCH"]], ran)
with open(env_path, "w") as fh:
    fh.write(env_before)
store.refresh_config()
wait_for(lambda: not any(s["key"] == "HALO_UBATCH" and s.get("source") == "file"
                         for s in (store.config or {}).get("settings") or []), 8000)
config_page.load_raw()

# 5. The live view starts over only on a new stream connection (which
# replays the history); showing the page again over an open one keeps it.
win.show_page("logs")
logs.live.add("an old history line")
logs.on_show()                       # Refresh, or the window coming back
t("refreshing logs keeps the live lines", "an old history line" in logs.live.toPlainText())
ctx.router.log_started.emit()
t("router (live) does not repeat its history", "an old history line" not in logs.live.toPlainText())

# 6. Level and filter redraw 20,000 lines in one pass; typing is debounced.
logs.stop()
logs.filter.setText("")
QTest.qWait(300)
logs.received.clear()
for i in range(20000):
    logs.received.append({"ev": "data", "msg": "line %d here" % i, "prio": 3 if i % 100 == 0 else 6})
t0 = _time.monotonic()
logs.level.setCurrentIndex(2)
took_err = _time.monotonic() - t0
t("errors only shows only errors", logs.view.blockCount() == 200, logs.view.blockCount())
t0 = _time.monotonic()
logs.level.setCurrentIndex(0)
took_all = _time.monotonic() - t0
t("everything redraws 20,000 lines quickly", logs.view.blockCount() == 20000 and took_all < 0.5,
  (logs.view.blockCount(), took_err, took_all))
logs.filter.setText("line 1999")
t("filter typing waits for a pause", logs._filter_timer.isActive() and logs.view.blockCount() == 20000)
QTest.qWait(400)
t("then filters", logs.view.toPlainText().split("\n") == ["line 1999 here", "line 19990 here",
                                                          "line 19991 here", "line 19992 here",
                                                          "line 19993 here", "line 19994 here",
                                                          "line 19995 here", "line 19996 here",
                                                          "line 19997 here", "line 19998 here",
                                                          "line 19999 here"], logs.view.blockCount())
logs.filter.setText("")
logs.received.clear()
logs.redraw()

# 7. Telemetry: a failed recorder toggle and a failed history read are shown.
tel = win.pages["telemetry"]
win.show_page("telemetry")
fix_errors.clear()
tel.monitor_done(Res(1, err="no user manager"))
t("a failed recorder toggle is reported", fix_errors and "no user manager" in fix_errors[-1][1], fix_errors)
ctx.cli.read = lambda args, cb=None, err=None: (err(Res(1, err="no database")) if args[0] == "history"
                                                else real_read(args, cb, err))
tel.range.setCurrentIndex(1)
ctx.cli.read = real_read
t("a failed history read says so", "no database" in tel.history_note.text(), tel.history_note.text())
tel.range.setCurrentIndex(0)
t("and the live range clears it", tel.history_note.text() == "")

# 8. Hub: the newest search wins; details wait for the row you stop on.
hub_s = win.pages["hub"].search
win.show_page("hub")
ctx.cli.read = fake_read
reads.clear()
hub_s.terms.setText("first"); hub_s.go()
hub_s.terms.setText("second"); hub_s.go()
reads[1][1]({"repos": [{"repo": "org/new", "info": {"params": "1B"}}]})
reads[0][1]({"repos": [{"repo": "org/old", "info": {"params": "1B"}}]})
t("a slow earlier search does not overwrite a newer one", [r["repo"] for r in hub_s.repos] == ["org/new"],
  hub_s.repos)
hub_s.set_repos([{"repo": "a/1"}, {"repo": "a/2"}, {"repo": "a/3"}])
QTest.qWait(400)
reads.clear()
for r in (1, 2, 0, 1, 2):
    hub_s.table.selectRow(r)
t("moving through results asks the Hub nothing yet", not reads, [a for a, _c, _e in reads])
QTest.qWait(450)
t("then only the row you stop on is fetched", [a for a, _c, _e in reads] == [["models", "info", "a/3"]],
  [a for a, _c, _e in reads])
hub_s.table.selectRow(0)
QTest.qWait(450)
reads[0][2](Res(1, err="stale failure"))
reads[0][1]({"params": "9B"})
t("a stale detail reply is not shown", "stale failure" not in hub_s.info.toHtml()
  and "a/1" in hub_s.info.toHtml(), hub_s.info.toPlainText())
reads[1][1]({"params": "5B"})
t("the current one is", "5B" in hub_s.info.toPlainText(), hub_s.info.toPlainText())
hub_s.set_repos([])

# 9. Profiles: the diff belongs to the selected profile; Load waits for it.
prof = win.pages["profiles"]
win.show_page("profiles")
reads.clear()
prof.render({"profiles": [{"name": "p1", "created": 0}, {"name": "p2", "created": 0}]})
prof.table.clearSelection()
prof.table.setCurrentCell(-1, -1)
prof.table.selectRow(0)
prof.table.selectRow(1)
p1 = next(x for x in reads if x[0] == ["profile", "show", "p1"])
p2 = next(x for x in reads if x[0] == ["profile", "show", "p2"])
p1[1]({"diff": "P1 DIFF"})
t("a late diff for another profile is dropped", "P1 DIFF" not in prof.diff.toPlainText()
  and prof.diff_for is None, prof.diff.toPlainText())
ran.clear(); pending.clear(); reads.clear()
n_asked = len(asked)
texts = []
W.confirm = lambda parent, title, text, **kw: asked.append(title) or texts.append(text) or True
prof.load_selected()
t("load does not confirm against a missing diff", asked[n_asked:] == [] and not ran
  and [a for a, _c, _e in reads] == [["profile", "show", "p2"]], (asked[n_asked:], ran, reads))
p2[1]({"diff": "STALE P2"})       # the first request for p2 is stale now
reads[0][1]({"diff": "P2 DIFF"})
W.confirm = stub_confirm
t("then confirms with this profile's diff and loads it", asked[n_asked:] == ["Load profile"]
  and "P2 DIFF" in texts[0] and ran == [["profile", "load", "p2", "--yes"]], (asked[n_asked:], texts, ran))
# Even with this profile's comparison on screen, Load compares afresh:
# the setup may have changed since (Settings, a terminal).
ran.clear(); reads.clear(); texts = []
n_asked = len(asked)
W.confirm = lambda parent, title, text, **kw: asked.append(title) or texts.append(text) or True
prof.load_selected()
t("load compares afresh even with a comparison on screen", asked[n_asked:] == []
  and [a for a, _c, _e in reads] == [["profile", "show", "p2"]], (asked[n_asked:], reads))
reads[-1][1]({"diff": "FRESH P2"})
W.confirm = stub_confirm
t("and confirms with the fresh one", texts and "FRESH P2" in texts[0], texts)
reads.clear()
prof.table.selectRow(0)
reads[-1][2](Res(1, err="no such profile"))
t("a failed diff says so and is not used", "no such profile" in prof.diff.toPlainText()
  and prof.diff_for is None)
fix_errors.clear()
prof.reload()
reads[-1][2](Res(1, err="list broke"))
t("a failed profile list is reported", fix_errors and "list broke" in fix_errors[-1][1], fix_errors)
ctx.cli.read = real_read
prof.reload()

# 10. Benchmarks offer downloaded chat slots only.
bench.fill_slots()
names = [bench.slot.itemText(i) for i in range(bench.slot.count())]
kinds = {s["slot"]: s.get("kind") or "chat" for s in store.slots()}
t("benchmarks offer only chat slots", names and all(kinds.get(x) == "chat" for x in names)
  and "paint" not in names, (names, kinds))
store.slots = lambda: [{"slot": "paint", "kind": "image", "status": "downloaded"}]
bench.fill_slots()
ran.clear(); fix_infos.clear()
bench.run_bench()
del store.slots
t("with none, a click explains why", bench.slot.count() == 0 and not ran and fix_infos
  and "chat slot" in fix_infos[-1], (ran, fix_infos))
bench.fill_slots()

# 11. The dashboard's model rows survive a poll that changed nothing.
dash = win.pages["dashboard"]
dash.on_state(store.state)
w0 = dash.models_box.itemAt(0).widget()
dash.on_state(store.state)
router.running_changed.emit(list(router.running))
t("unchanged state keeps the dashboard's model rows", dash.models_box.itemAt(0).widget() is w0)
st2 = copy.deepcopy(store.state)
st2["slots"][0]["quant"] = "XYZ"
dash.on_state(st2)
t("a change redraws them", dash.models_box.itemAt(0).widget() is not w0 and
  any("XYZ" in x.text() for x in dash.models_box.itemAt(0).widget().findChildren(_Label)))
dash.on_state(store.state)

# 12. Doctor: "Run again" replaces the running report instead of mixing in.
doc_page = win.pages["doctor"]
made = []
ctx.run = lambda args, title=None, **kw: made.append(Job(args)) or made[-1]
doc_page.run()
doc_page.run()
made[0].message.emit({"ev": "ok", "msg": "OLD"})
made[1].message.emit({"ev": "ok", "msg": "NEW"})
made[0].finished.emit(made[0])
t("run again stops the first doctor run", made[0].state == "cancelled")
t("and shows only the new run", doc_page.tree.topLevelItemCount() == 1
  and doc_page.tree.topLevelItem(0).text(0) == "NEW" and doc_page.summary.text() == "Running…",
  (doc_page.tree.topLevelItemCount(), doc_page.summary.text()))
made[1].finished.emit(made[1])
t("the new run's end is reported", doc_page.summary.text().startswith("1 ok"), doc_page.summary.text())
ctx.run = lambda args, title=None, **kw: (ran.append(args), pending.append(kw.get("on_done")), Job(args))[2]

# 13. Activity: no tick while idle; rows and bars update in place.
act = win.pages["activity"]
win.show_page("activity")
QTest.qWait(100)
t("activity does not tick while nothing runs", not act.timer.isActive())
bar0 = act.table.cellWidget(0, 2)
act.refresh()
t("activity updates rows in place", act.table.rowCount() > 0 and bar0 is not None
  and act.table.cellWidget(0, 2) is bar0)
fj = Job(["version"], title="a running job")
ctx.cli.jobs.append(fj)
ctx.cli.job_added.emit(fj)
fj.state, fj.started = "running", _time.time()
fj.changed.emit()
QTest.qWait(300)
t("activity ticks while a job runs", act.timer.isActive())
bar_fj = act.table.cellWidget(0, 2)
fj.progress = (50, 100)
fj.changed.emit()
QTest.qWait(300)
t("progress moves the same bar", act.table.cellWidget(0, 2) is bar_fj and bar_fj.value() == 500,
  bar_fj.value())
win.show_page("dashboard")
t("and stops ticking when you leave", not act.timer.isActive())
win.show_page("activity")
fj.state, fj.rc, fj.ended = "done", 0, _time.time()
ctx.cli.jobs.remove(fj)
ctx.cli.job_finished.emit(fj)
t("and stops when nothing runs", not act.timer.isActive())

# 14. Tune: a failed read explains the empty page.
tune = win.pages["tune"]
win.show_page("tune")
tune.loaded = False
ctx.cli.read = lambda args, cb=None, err=None: err(Res(1, err="tune broke"))
tune.on_show()
ctx.cli.read = real_read
t("a failed tuning read is explained", any("tune broke" in x.text() for x in
                                           tune.items_box.findChildren(_Label)))
tune.on_show()
wait_for(lambda: tune.loaded, 8000)

# 15. Slots: a failed pin is reported and the drop-down goes back.
win.show_page("slots")
slots_page.rebuild(force=True)
prow = next(i for i, x in enumerate(slots_page.rows) if not x.get("empty"))
pslot = slots_page.rows[prow]["slot"]
actual = next((s.get("value") or "" for s in (store.config or {}).get("settings") or []
               if s["key"] == "HALO_QUANT_" + pslot), "")
pin = slots_page.table.cellWidget(prow, 8)
other = next(i for i in range(pin.count()) if pin.itemData(i) != actual)
ran.clear(); pending.clear(); fix_errors.clear()
pin.setCurrentIndex(other)
t("a pin waits for its config change", len(ran) == 1 and ran[0][0] == "config", ran)
pending[0](Res(1, err="bad quant"))
t("a failed pin is reported and nothing refreshed", fix_errors and "bad quant" in fix_errors[-1][1]
  and len(ran) == 1, (fix_errors, ran))
t("and the drop-down shows the real pin", slots_page.table.cellWidget(prow, 8).currentData() == actual,
  slots_page.table.cellWidget(prow, 8).currentData())
slots_page.table.cellWidget(prow, 8).setCurrentIndex(other)
pending[-1](Res(0))
t("a pin that worked re-resolves the quant", ran[-1] == ["models", "refresh", pslot], ran)
slots_page.rebuild(force=True)

W.error, W.info, W.confirm, ctx.cli.read = stub_error, stub_info, stub_confirm, real_read
ran.clear(); pending.clear()

# A reconnected router log stream replays its history: the view starts over.
logs_pg = win.pages["logs"]
logs_pg.live.add("old line", None)
ctx.router.log_started.emit()
t("a new log stream connection clears the live view", "old line" not in logs_pg.live.toPlainText())

# "Add and select" selects only after a successful add.
ran.clear(); pending.clear()
hub_tab = win.pages["hub"].search
from halo_gui.pages import hub as hubmod


class FakeDlg:
    def __init__(self, *a):
        from PyQt6.QtWidgets import QComboBox, QLineEdit
        self.repo = QLineEdit("org/Model-GGUF"); self.mid = QLineEdit(""); self.slot = QComboBox()
        self.slot.addItem("coder"); self.select = QComboBox(); self.select.addItem("a")
    def exec(self):
        return True
    def derived_id(self):
        return "model"
real_dlg = hubmod.AddDialog
hubmod.AddDialog = FakeDlg
hub_tab.repos = [{"repo": "org/Model-GGUF"}]
hub_tab.table.setRowCount(1); hub_tab.table.selectRow(0)
hub_tab.current = lambda: {"repo": "org/Model-GGUF"}
hub_tab.add_repo()
hubmod.AddDialog = real_dlg

class Failed:
    rc = 1
    title = "add"
    def error_text(self):
        return "exists"
real_error = W.error
W.error = lambda *a: None
pending[0](Failed())
W.error = real_error
t("a failed add selects nothing", len(ran) == 1, ran)
ctx.run = real_run

# The log filter works on received lines; no new process per keystroke.
logs = win.pages["logs"]
win.show_page("logs")
QTest.qWait(300)
job_before = logs.job
logs.filter.setText("abc")
QTest.qWait(400)
t("filtering does not restart the follower", logs.job is job_before)

# Quitting asks while a change is pending.
asked_before = len(asked)
real_confirm = W.confirm
W.confirm = lambda parent, title, text, **kw: asked.append(title) or False
ctx.cli.pending = lambda: [old_job]
ctx.quit()
W.confirm = real_confirm
del ctx.cli.pending
t("quit asks while work is pending", asked[asked_before:] == ["Quit halo"], asked[asked_before:])

# One window per setup: the instance name carries the config folder.
srv = A.single_instance(None)
import hashlib

from halo_gui import paths as gp

t("instance name is per setup", srv is not None and
  srv.serverName().endswith(hashlib.sha1(gp.config_dir().encode()).hexdigest()[:8]), srv and srv.serverName())
# Another launch talks to it: "quit" reaches ctx.quit, "show" does not.
if srv:
    t("a second launch finds it", A.send_to_running("quit"))
    got = srv.waitForNewConnection(1000) and srv.nextPendingConnection()
    if got:
        got.waitForReadyRead(300)
    text = bytes(got.readAll()).decode() if got else ""
    t("--quit sends quit", text == "quit\n", repr(text))
    srv.close()
t("--quit with nothing running says so", not A.send_to_running("quit"))
quits = []
real_quit = ctx.quit
ctx.quit = lambda: quits.append(1)
A.on_message(ctx, "show \n")
t("show does not quit", not quits)
A.on_message(ctx, "quit\n")
t("quit message quits", quits == [1], quits)
ctx.quit = real_quit

# Qt 6 closes windows on quit: that close must not hide to the tray and
# notify "still running".
hints = []
real_hint = tray.hint_once
tray.hint_once = lambda: hints.append(1)
from PyQt6.QtGui import QCloseEvent

ev = QCloseEvent()
ctx.quitting = True
win.closeEvent(ev)
t("closing while quitting is accepted", ev.isAccepted() and not hints, (ev.isAccepted(), hints))
ctx.quitting = False
tray.hint_once = real_hint

# --- core fixes ---

# config.env lines are read as halo's envfile.py reads them.
from halo_gui.pages import config as _cfgmod

for _line, _want in [("export HALO_PORT=1", ("HALO_PORT", "1")), ("HALO_X='a b'", ("HALO_X", "a b")),
                     ("HALO_X=1  # note", ("HALO_X", "1")), ("echo hi", None)]:
    _got = _cfgmod._assignment(_line)
    t("config editor reads %r as halo does" % _line, _got == _want, _got)

# The spec dialog offers every mode halo models spec takes.
from halo_gui import dialogs as _dlg

from halo.views import SPEC_MODES as _SM

_modes = sorted(m for m, _l in _dlg.spec_modes())
t("spec dialog lists every spec mode", _modes == sorted(m for m in _SM if not m.startswith("draft:")), _modes)
