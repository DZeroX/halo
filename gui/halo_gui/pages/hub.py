from PyQt6.QtCore import Qt, QUrl
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import (
    QComboBox,
    QDialogButtonBox,
    QFormLayout,
    QLineEdit,
    QSplitter,
    QTabWidget,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from .. import widgets as W
from . import Page


class AddDialog(W.Dialog):
    """halo models add <slot> <repo> [id]"""

    def __init__(self, repo, slots, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Add to a slot")
        form = QFormLayout(self)
        self.repo = QLineEdit(repo)
        self.slot = QComboBox()
        self.slot.addItems(slots)
        self.mid = QLineEdit()
        self.mid.setPlaceholderText("derived from the repo name")
        self.select = QComboBox()
        self.select.addItems(["Add and select it", "Add only"])
        form.addRow("Repository", self.repo)
        form.addRow("Slot", self.slot)
        form.addRow("Id (optional)", self.mid)
        form.addRow("", self.select)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)

    def derived_id(self):
        import re
        if self.mid.text().strip():
            return self.mid.text().strip()
        name = self.repo.text().strip().split("/")[-1].lower()
        name = re.sub(r"-gguf$", "", name)
        return re.sub(r"[^a-z0-9._-]", "-", name)


class ResultsTab(QWidget):
    """A table of repos with a detail pane (info, quants, model card)."""

    COLS = ["Repository", "Downloads", "Params", "Context", "Licence", "Best fit", ""]

    def __init__(self, page, placeholder, run_label, with_terms=True):
        super().__init__()
        self.page = page
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 8, 0, 0)
        self.terms = W.SearchBox(placeholder)
        self.terms.returnPressed.connect(self.go)
        self.btn = W.button(run_label, self.go, "edit-find")
        self.status = W.dim_label("")
        if with_terms:
            lay.addLayout(W.hbox(self.terms, self.btn, stretch=False))
        else:
            lay.addLayout(W.hbox(self.btn, self.status))
        if with_terms:
            lay.addWidget(self.status)
        split = QSplitter(Qt.Orientation.Horizontal)
        self.table = W.table(self.COLS, stretch_col=0)
        self.table.itemSelectionChanged.connect(self.show_detail)
        split.addWidget(self.table)
        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(0, 0, 0, 0)
        self.info = QTextBrowser()
        self.info.setOpenExternalLinks(True)
        rl.addWidget(self.info, 1)
        rl.addLayout(W.hbox(
            W.button("Add to slot…", self.add_repo, "list-add"),
            W.button("Model card", self.readme, "document-preview"),
            W.button("Open on Hugging Face", self.open_hf, "internet-web-browser")))
        split.addWidget(right)
        split.setSizes([620, 420])
        lay.addWidget(split, 1)
        self.repos = []

    def go(self):
        raise NotImplementedError

    def set_repos(self, repos, error=None):
        self.repos = repos
        rows = []
        for r in repos:
            i = r.get("info") or {}
            best = next((q for q in i.get("quants") or [] if q.get("fits")), None)
            fit = "%s (%s)" % (best["name"], W.human_bytes(best["bytes"])) if best else (
                "does not fit" if i.get("fits") is False else "")
            flags = []
            if r.get("in_catalog"):
                flags.append("in catalog")
            if i.get("gated"):
                flags.append("gated")
            rows.append([
                W.cell(r["repo"], r["repo"]),
                W.cell(W.human_count(r.get("downloads")), align="right"),
                W.cell(i.get("params") or ""),
                W.cell("%dK" % (i["context"] // 1024) if i.get("context") else "", align="right"),
                W.cell(i.get("license") or ""),
                W.cell(fit, color=W.RED if i.get("fits") is False else None),
                W.cell(", ".join(flags), color=W.ORANGE if i.get("gated") else W.GREY),
            ])
        W.fill_table(self.table, rows)
        self.status.setText(error or "%d repositories" % len(repos))

    def current(self):
        r = self.table.currentRow()
        return self.repos[r] if 0 <= r < len(self.repos) else None

    def show_detail(self):
        r = self.current()
        if not r:
            self.info.clear()
            return
        i = r.get("info")
        if i:
            self.render(r, i)
        else:
            self.info.setHtml("<h3>%s</h3><p>Loading details…</p>" % r["repo"])
            self.page.ctx.cli.read(["models", "info", r["repo"]],
                                   lambda doc, rr=r: (rr.__setitem__("info", doc), self.render(rr, doc)),
                                   lambda job: self.info.setHtml("<h3>%s</h3><p>%s</p>" % (r["repo"], job.error_text())))

    def render(self, r, i):
        if self.current() is not r:
            return
        budget = (self.page.ctx.store.state or {}).get("quant_budget_gib")
        html = "<h3>%s</h3>" % r["repo"]
        if i.get("gated"):
            html += "<p style='color:#f39c12'>Gated: accept its terms on the Hub first, and set HF_TOKEN.</p>"
        html += "<p>%s params · %s · %s context · %s · %s downloads · updated %s</p>" % (
            i.get("params") or "?", i.get("arch") or "?", "{:,}".format(i.get("context") or 0),
            i.get("license") or "?", W.human_count(i.get("downloads")), i.get("modified") or "?")
        if i.get("quant_error"):
            html += "<p>%s</p>" % i["quant_error"]
        if i.get("quants"):
            html += "<table cellspacing=3><tr><th align=left>Quant</th><th align=right>Size</th><th>Fits %s GiB</th></tr>" % (
                budget or "?")
            for q in i["quants"]:
                fit = {True: "<span style='color:#27ae60'>yes</span>", False: "<span style='color:gray'>no</span>"}.get(
                    q.get("fits"), "")
                html += "<tr><td>%s</td><td align=right>%s</td><td align=center>%s</td></tr>" % (
                    q["name"], W.human_bytes(q["bytes"]), fit)
            html += "</table>"
        self.info.setHtml(html)

    def add_repo(self):
        r = self.current()
        if not r:
            return
        ctx = self.page.ctx
        dlg = AddDialog(r["repo"], ctx.store.slot_names(), self)
        if not dlg.exec():
            return
        args = ["models", "add", dlg.slot.currentText(), dlg.repo.text().strip()]
        if dlg.mid.text().strip():
            args.append(dlg.mid.text().strip())
        slot, mid, select = dlg.slot.currentText(), dlg.derived_id(), dlg.select.currentIndex() == 0

        def added(job):
            if job.rc != 0:
                W.error(self, job.title, job.error_text())
            elif select:
                ctx.run(["models", "select", "--set", "%s=%s" % (slot, mid)], "Select %s" % mid)

        ctx.run(args, "Add %s to %s" % (dlg.repo.text().strip(), slot), on_done=added)

    def readme(self):
        r = self.current()
        if not r:
            return
        ctx = self.page.ctx

        def done(doc):
            text = doc.get("markdown") or ""
            # Drop YAML front matter, which Markdown renders as a table of noise.
            if text.startswith("---"):
                end = text.find("\n---", 3)
                if end > 0:
                    text = text[end + 4:]
            W.TextDialog("Model card: " + r["repo"], text, self, markdown=True).exec()

        ctx.cli.read(["models", "readme", r["repo"]], done,
                     lambda job: W.error(self, "Model card", job.error_text()))

    def open_hf(self):
        r = self.current()
        if r:
            QDesktopServices.openUrl(QUrl("https://huggingface.co/" + r["repo"]))


class SearchTab(ResultsTab):
    def __init__(self, page):
        super().__init__(page, "Search Hugging Face for GGUF repos, e.g. qwen3 coder", "Search")

    def go(self):
        terms = self.terms.text().split()
        if not terms:
            return
        self.status.setText("Searching… (details for the first few results take a moment)")
        self.page.ctx.cli.read(["models", "search"] + terms,
                               lambda d: self.set_repos(d.get("repos") or [], d.get("error")),
                               lambda j: self.status.setText(j.error_text()))


class DiscoverTab(ResultsTab):
    def __init__(self, page):
        super().__init__(page, "Search terms (empty = every family in the catalog)", "Discover")

    def go(self):
        self.status.setText("Searching…")
        self.page.ctx.cli.read(["models", "discover"] + self.terms.text().split(),
                               lambda d: self.set_repos(d.get("repos") or [], d.get("error")),
                               lambda j: self.status.setText(j.error_text()))


class UpgradesTab(ResultsTab):
    def __init__(self, page):
        super().__init__(page, "Extra families to search (optional)", "Check for upgrades")
        self.fit = W.dim_label("")
        self.layout().insertWidget(2, self.fit)

    def go(self):
        self.status.setText("Checking… this asks the Hub about each selected model.")
        self.page.ctx.cli.read(["models", "upgrades"] + self.terms.text().split(), self.got,
                               lambda j: self.status.setText(j.error_text()))

    def got(self, d):
        lines = []
        for s in d.get("slots") or []:
            if s.get("error"):
                lines.append("⚠ %s (%s): %s" % (s["slot"], s["model"], s["error"]))
            elif s.get("fits"):
                b = s.get("best") or {}
                lines.append("✓ %s (%s) fits at %s %s" % (s["slot"], s["model"], b.get("name"),
                                                          W.human_bytes(b.get("bytes"))))
            else:
                lines.append("✗ %s (%s): no quant fits %s GiB" % (s["slot"], s["model"], d.get("budget_gib")))
        self.fit.setText("\n".join(lines))
        self.set_repos(d.get("newer") or [])
        self.status.setText("%d newer or different repos in your families (newer, not necessarily better)"
                            % len(d.get("newer") or []))


class HubPage(Page):
    id = "hub"
    title = "Hugging Face Hub"
    icon = "edit-find"

    def __init__(self, ctx):
        super().__init__(ctx)
        tabs = QTabWidget()
        self.search = SearchTab(self)
        tabs.addTab(self.search, "Search")
        tabs.addTab(DiscoverTab(self), "Discover")
        tabs.addTab(UpgradesTab(self), "Upgrades")
        self.add(tabs, 1)
