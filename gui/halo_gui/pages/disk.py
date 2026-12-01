from PyQt6.QtCore import QUrl
from PyQt6.QtGui import QDesktopServices

from .. import widgets as W
from . import Page


class DiskPage(Page):
    id = "disk"
    title = "Disk"
    icon = "drive-harddisk"

    COLS = ["Directory", "Model", "Size", "Quant", "GGUF files", ""]

    def __init__(self, ctx):
        super().__init__(ctx)
        self.summary = W.dim_label("")
        self.free = W.Meter(W.BLUE)
        self.add(self.free)
        self.add(self.summary)
        self.add(W.hbox(
            W.button("Refresh", self.load, "view-refresh"),
            W.button("Clean up leftovers…", self.clean, "edit-clear",
                     "Delete weights no slot uses any more (halo models clean)"),
            W.button("Open models folder", self.open_dir, "folder-open")))
        self.table = W.table(self.COLS, stretch_col=1)
        self.add(self.table, 1)
        self.add(W.dim_label("halo keeps 5 GiB free on every download: a full btrfs filesystem can refuse "
                             "even deletes until it is balanced."))
        self.doc = {}
        ctx.cli.job_finished.connect(lambda j: self.load() if self.isVisible() and j.queued else None)

    def on_show(self):
        self.load()

    def load(self):
        self.ctx.cli.read(["models", "disk"], self.render, lambda j: self.summary.setText(j.error_text()))

    def render(self, d):
        self.doc = d
        rows = []
        for x in d.get("dirs") or []:
            rm = None
            if not x.get("orphan"):
                rm = W.button("Remove…", lambda _=False, s=x["name"]: self.ctx.go("slots") or
                              self.ctx.page("slots").remove(s), "edit-delete")
            rows.append([
                W.cell(x["name"]),
                W.cell(x.get("model") or ("not a slot (left over)" if x.get("orphan") else ""),
                       color=W.ORANGE if x.get("orphan") else None),
                W.cell(W.human_bytes(x.get("bytes")), align="right"),
                W.cell(x.get("quant") or "–"),
                W.cell(x.get("files"), align="right"),
                rm or W.cell(""),
            ])
        W.fill_table(self.table, rows)
        free, total = d.get("free_bytes") or 0, d.get("total") or 0
        self.summary.setText("Weights: %s · Hugging Face cache (shared with other tools): %s · %s free on %s" % (
            W.human_bytes(total), W.human_bytes(d.get("hf_cache")), W.human_bytes(free), d.get("mount") or "?"))
        self.free.set(total / (total + free) if total + free else 0,
                      "halo weights %s · %s free" % (W.human_bytes(total), W.human_bytes(free)))

    def clean(self):
        def planned(d):
            doomed = d.get("doomed") or []
            if not doomed:
                msg = "Nothing to clean."
                if d.get("skipped"):
                    msg += ("\n\nLeft alone: %s. Their files are not resolved yet, are still downloading, or a "
                            "saved profile uses a model there without a file list; 'halo models clean "
                            "--dry-run' in a terminal says which." % ", ".join(d["skipped"]))
                W.info(self, "Clean up", msg)
                return
            details = ["%10s  %s" % (W.human_bytes(x["bytes"]), x["path"]) for x in doomed]
            if W.confirm(self, "Clean up", "Delete %d leftover item(s), freeing %s?" % (
                    len(doomed), W.human_bytes(d.get("freed"))), details=details):
                self.ctx.run(["models", "clean", "--yes"], "Clean up leftover weights")

        self.ctx.cli.read(["models", "clean", "--dry-run"], planned,
                          lambda j: W.error(self, "Clean up", j.error_text()))

    def open_dir(self):
        d = self.doc.get("model_dir")
        if d:
            QDesktopServices.openUrl(QUrl.fromLocalFile(d))
