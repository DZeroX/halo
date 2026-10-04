from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import QApplication, QTreeWidget, QTreeWidgetItem

from .. import widgets as W
from . import Page

ICONS = {"ok": "dialog-ok", "warn": "dialog-warning", "bad": "dialog-error", "error": "dialog-error",
         "note": "dialog-information"}


class DoctorPage(Page):
    id = "doctor"
    title = "Doctor"
    icon = "tools-check-spelling"

    def __init__(self, ctx):
        super().__init__(ctx)
        self.add(W.dim_label("A read-only report on this machine and the stack (halo doctor)."))
        self.summary = W.dim_label("")
        self.add(W.hbox(W.button("Run again", self.run, "view-refresh"),
                        W.button("Copy report", self.copy, "edit-copy"), self.summary))
        self.tree = QTreeWidget()
        self.tree.setHeaderHidden(True)
        self.add(self.tree, 1)
        self.events = []
        self.ran = False

    def on_show(self):
        if not self.ran:
            self.run()

    def run(self):
        self.ran = True
        self.tree.clear()
        self.events = []
        self.section = None
        job = self.ctx.run(["doctor"], "Doctor", queued=False, quiet=True)
        job.message.connect(self.on_event)
        job.finished.connect(lambda j: self.done())

    def on_event(self, ev):
        kind, msg = ev.get("ev"), ev.get("msg", "")
        if kind not in ("say", "ok", "warn", "bad", "note", "error", "text"):
            return
        self.events.append(ev)
        if kind == "say":
            self.section = QTreeWidgetItem([msg])
            f = self.section.font(0)
            f.setBold(True)
            self.section.setFont(0, f)
            self.tree.addTopLevelItem(self.section)
            self.section.setExpanded(True)
            return
        item = QTreeWidgetItem([msg])
        item.setIcon(0, QIcon.fromTheme(ICONS.get(kind, "")))
        if self.section is None:
            self.tree.addTopLevelItem(item)
        else:
            self.section.addChild(item)

    def done(self):
        n = {k: sum(1 for e in self.events if e.get("ev") == k) for k in ("ok", "warn", "bad")}
        self.summary.setText("%d ok · %d warnings · %d problems" % (n["ok"], n["warn"], n["bad"]))

    def copy(self):
        prefix = {"say": "==> ", "ok": "  [ ok ] ", "warn": "  [warn] ", "bad": "  [fail] "}
        QApplication.clipboard().setText("\n".join(prefix.get(e["ev"], "  ") + e.get("msg", "") for e in self.events))
