import time

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QFileDialog, QPlainTextEdit, QSplitter

from .. import widgets as W
from ..dialogs import TextInputDialog
from . import Page


class ProfilesPage(Page):
    """Named snapshots of settings, slot choices and catalog additions."""

    id = "profiles"
    title = "Profiles"
    icon = "bookmarks"

    def __init__(self, ctx):
        super().__init__(ctx)
        self.add(W.dim_label(
            "A profile saves config.env, your slot choices, speculative decoding and the models you added, e.g. "
            "'battery' with short contexts and a small model, and 'docked' with everything at full size. Loading "
            "one saves the current setup first as an autosave profile."))
        self.add(W.hbox(W.button("Save current as…", self.save, "document-save-as"),
                        W.button("Load", self.load_selected, "document-open"),
                        W.button("Delete…", self.delete, "edit-delete"), None,
                        W.button("Import…", self.import_, "document-import"),
                        W.button("Export…", self.export, "document-export")))
        split = QSplitter(Qt.Orientation.Vertical)
        self.table = W.table(["Profile", "Saved", "Note"], stretch_col=2)
        self.table.itemSelectionChanged.connect(self.show_diff)
        split.addWidget(self.table)
        self.diff = QPlainTextEdit()
        self.diff.setReadOnly(True)
        self.diff.setFont(W.mono_font())
        split.addWidget(self.diff)
        split.setSizes([240, 300])
        self.add(split, 1)
        self.profiles = []
        self.diff_for = None          # the profile whose comparison self.diff shows
        self._diff_seq = 0

    def on_show(self):
        self.reload()

    def reload(self):
        self.ctx.cli.read(["profile", "list"], self.render, lambda j: W.error(
            self, "Profiles", "Could not list the profiles: %s" % (j.error_text() or "exit %s" % j.rc)))

    def render(self, d):
        self.profiles = d.get("profiles") or []
        W.fill_table(self.table, [[
            W.cell(p["name"]),
            W.cell(time.strftime("%Y-%m-%d %H:%M", time.localtime(p.get("created") or 0))),
            W.cell(p.get("note") or ""),
        ] for p in self.profiles])

    def selected(self):
        r = self.table.currentRow()
        return self.profiles[r]["name"] if 0 <= r < len(self.profiles) else None

    def show_diff(self, then=None):
        """Compare the selected profile with the current setup. Answers that
        come back for an earlier selection are dropped."""
        self._diff_seq += 1
        seq = self._diff_seq
        self.diff_for = None
        name = self.selected()
        if not name:
            self.diff.clear()
            return
        self.diff.setPlainText("Comparing '%s' with the current setup…" % name)

        def got(d):
            if seq != self._diff_seq:
                return
            self.diff.setPlainText(d.get("diff") or "Matches the current setup.")
            self.diff_for = name
            if then:
                then()

        def failed(j):
            if seq != self._diff_seq:
                return
            self.diff.setPlainText("Could not compare '%s': %s" % (name, j.error_text() or "exit %s" % j.rc))

        self.ctx.cli.read(["profile", "show", name], got, failed)

    def after(self, job):
        if job.rc != 0:
            W.job_error(self, job)
        # The setup may have changed: no comparison made before it still holds.
        self.diff_for = None
        self.reload()

    def save(self):
        dlg = TextInputDialog("Save profile", "Name", "e.g. battery", self)
        if not dlg.exec() or not dlg.text():
            return
        note = TextInputDialog("Save profile", "Note (optional)", "what makes this setup different", self)
        args = ["profile", "save", dlg.text()]
        if note.exec() and note.text():
            args += ["--note", note.text()]
        if dlg.text() in [p["name"] for p in self.profiles]:
            if not W.confirm(self, "Save profile", "Overwrite '%s'?" % dlg.text(), ok_text="Overwrite"):
                return
            args.append("--yes")
        self.ctx.run(args, "Save profile %s" % dlg.text(), on_done=self.after)

    def load_selected(self):
        name = self.selected()
        if not name:
            return
        # Always compare afresh before asking: the setup may have changed
        # since the comparison on screen (Settings, a terminal, a load).
        self.show_diff(then=lambda: self.confirm_load(name))

    def confirm_load(self, name):
        if self.selected() != name or self.diff_for != name:
            return                      # the selection moved on meanwhile
        if W.confirm(self, "Load profile", "Load '%s'? The current setup is saved as an autosave first.\n\n%s" % (
                name, self.diff.toPlainText()[:2000]), danger=False, ok_text="Load"):
            def done(job):
                self.after(job)
                if job.rc == 0 and W.confirm(self, "Restart", "Restart the router to apply it?", danger=False,
                                             ok_text="Restart"):
                    self.ctx.run(["restart"], "Restart the router")

            self.ctx.run(["profile", "load", name, "--yes"], "Load profile %s" % name, on_done=done)

    def delete(self):
        name = self.selected()
        if name and W.confirm(self, "Delete profile", "Delete '%s'?" % name):
            self.ctx.run(["profile", "rm", name, "--yes"], "Delete profile %s" % name, on_done=self.after)

    def export(self):
        name = self.selected()
        if not name:
            return
        path, _ = QFileDialog.getSaveFileName(self, "Export profile", "%s.halo-profile.tar.gz" % name)
        if path:
            self.ctx.run(["profile", "export", name, path], "Export profile %s" % name, on_done=self.after)

    def import_(self):
        path, _ = QFileDialog.getOpenFileName(self, "Import profile", "", "halo profiles (*.tar.gz *.tgz)")
        if path:
            # No --yes: if a profile of that name exists, halo asks (exit 3),
            # and Ctx.run shows that question before anything is replaced.
            self.ctx.run(["profile", "import", path], "Import profile", on_done=self.after)
