from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication, QTreeWidget, QTreeWidgetItem

from .. import widgets as W
from ..icons import icon
from ..theme import THEME
from . import Page

ICONS = {"ok": "dialog-ok", "warn": "dialog-warning", "bad": "dialog-error", "error": "dialog-error",
         "note": "dialog-information"}
COLORS = {"ok": W.GREEN, "warn": W.ORANGE, "bad": W.RED, "error": W.RED, "note": W.GREY}


class DoctorPage(Page):
    id = "doctor"
    title = "Doctor"
    icon = "tools-check-spelling"

    def __init__(self, ctx):
        super().__init__(ctx)
        self.add(W.dim_label("A read-only report on this machine and the stack (halo doctor)."))
        self.summary = W.dim_label("", wrap=False)
        self.add(W.hbox(W.button("Run again", self.run, "view-refresh"),
                        W.button("Copy report", self.copy, "edit-copy"), self.summary))
        self.tree = QTreeWidget()
        self.tree.setHeaderHidden(True)
        self.add(self.tree, 1)
        self.events = []
        self.ran = False
        self.job = None
        THEME.changed.connect(self.retint)

    def set_icon(self, item):
        kind = item.data(0, Qt.ItemDataRole.UserRole)
        color = COLORS.get(kind)
        item.setIcon(0, icon(ICONS.get(kind, ""), color.name() if color is not None else None))

    def retint(self):
        """Redraw the result icons in the new theme's colours."""
        for i in range(self.tree.topLevelItemCount()):
            top = self.tree.topLevelItem(i)
            for item in [top] + [top.child(j) for j in range(top.childCount())]:
                if item.data(0, Qt.ItemDataRole.UserRole):
                    self.set_icon(item)

    def on_show(self):
        if not self.ran:
            self.run()

    def run(self):
        self.ran = True
        self.stop()
        self.tree.clear()
        self.events = []
        self.section = None
        self.summary.setText("Running…")
        job = self.ctx.run(["doctor"], "Doctor", queued=False, quiet=True)
        self.job = job
        # Only the newest run reports here: a run replaced by "Run again"
        # may still flush lines or finish, and must not mix into this one.
        job.message.connect(lambda ev, j=job: self.on_event(ev) if j is self.job else None)
        job.finished.connect(lambda j: self.done() if j is self.job else None)

    def stop(self):
        old, self.job = self.job, None
        if old is not None and old.running:
            old.cancel()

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
        item.setData(0, Qt.ItemDataRole.UserRole, kind)
        self.set_icon(item)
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
