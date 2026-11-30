from PyQt6.QtCore import Qt, QUrl
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import QComboBox, QInputDialog, QSplitter, QTextBrowser

from .. import widgets as W
from . import Page
from .slots import model_card_html


class CatalogPage(Page):
    id = "catalog"
    title = "Catalog"
    icon = "view-catalog"

    COLS = ["Model", "Slot", "Params", "Context", "t/s", "Drafting t/s", "SWE-bench", "Quant", "Size", "Used by", ""]

    def __init__(self, ctx):
        super().__init__(ctx)
        self.add(W.dim_label(
            "Every model halo knows: the curated catalog plus models you added. Scores are vendor claims, "
            "not official SWE-bench submissions."))
        self.filter = W.SearchBox("Filter by name, slot or repo…")
        self.filter.textChanged.connect(self.rebuild)
        self.slot_filter = QComboBox()
        self.slot_filter.currentIndexChanged.connect(self.rebuild)
        self.add(W.hbox(self.filter, self.slot_filter,
                        W.button("Use in slot…", self.use_in_slot, "go-next"),
                        W.button("Open on Hugging Face", self.open_hf, "internet-web-browser"),
                        W.button("Forget", self.forget, "edit-delete", "Remove a model you added (halo models forget)"),
                        stretch=False))
        split = QSplitter(Qt.Orientation.Vertical)
        self.table = W.table(self.COLS, stretch_col=0)
        self.table.setSortingEnabled(True)
        # Qt starts a sortable header descending (Z to A); open A to Z.
        self.table.sortByColumn(0, Qt.SortOrder.AscendingOrder)
        self.table.itemSelectionChanged.connect(self.show_detail)
        self.table.doubleClicked.connect(lambda _i: self.use_in_slot())
        split.addWidget(self.table)
        self.detail = QTextBrowser()
        split.addWidget(self.detail)
        split.setSizes([380, 200])
        self.add(split, 1)
        ctx.store.options_changed.connect(lambda _o: self.rebuild())

    def on_show(self):
        self.ctx.store.refresh_options()

    def rebuild(self):
        opts = self.ctx.store.options or {}
        slots = list((opts.get("slots") or {}).keys())
        if self.slot_filter.count() != len(slots) + 1:
            self.slot_filter.blockSignals(True)
            self.slot_filter.clear()
            self.slot_filter.addItem("All slots", "")
            for s in slots:
                self.slot_filter.addItem(s, s)
            self.slot_filter.blockSignals(False)
        text = self.filter.text().lower()
        want = self.slot_filter.currentData() or ""
        rows = []
        for m in opts.get("models") or []:
            hay = " ".join(str(m.get(k) or "") for k in ("id", "slot", "repo", "note")).lower()
            if text and text not in hay:
                continue
            if want and m.get("slot") != want and want not in (m.get("also") or []):
                continue
            res = m.get("resolved") or {}
            total, active = m.get("params_total") or 0, m.get("params_active") or 0
            params = "–" if not total else ("%sB" % total if total == active else "%sB-A%sB" % (total, active))
            rows.append([
                W.cell(m["id"], m["id"], tip=m.get("note")),
                W.cell(", ".join([m.get("slot") or ""] + (m.get("also") or []))),
                W.cell(params),
                W.cell("%dK" % (m["context"] // 1024) if m.get("context") else "–", align="right"),
                # Served speeds (through the router, with the slot's sampling) are only
                # shown beside each other, never beside llama-bench's raw figure.
                W.cell(m.get("served_ts") or m.get("measured_ts") or "–", align="right",
                       tip="served through the router" if m.get("served_ts") else "raw, llama-bench"),
                W.cell(m.get("served_spec_ts") or m.get("measured_mtp_ts") or "–", align="right"),
                W.cell(m.get("swebench") or "–", align="right"),
                W.cell(res.get("quant") or "–"),
                W.cell(W.human_bytes(res.get("bytes")) if res else "–", align="right"),
                W.cell(", ".join(m.get("selected_by") or []), color=W.GREEN),
                W.cell(("yours" if m.get("user") else "") + (" · fork" if m.get("needs_fork") else ""),
                       color=W.ORANGE if m.get("needs_fork") else None),
            ])
        W.fill_table(self.table, rows)
        self.table.setSortingEnabled(True)

    def current(self):
        r = self.table.currentRow()
        if r < 0:
            return None
        item = self.table.item(r, 0)
        return self.ctx.store.model(item.data(Qt.ItemDataRole.UserRole)) if item else None

    def show_detail(self):
        self.detail.setHtml(model_card_html(self.current()))

    def use_in_slot(self):
        m = self.current()
        if not m:
            return
        slots = self.ctx.store.slot_names()
        default = slots.index(m["slot"]) if m.get("slot") in slots else 0
        slot, ok = QInputDialog.getItem(self, "Use in slot", "Serve %s as:" % m["id"], slots, default, False)
        if ok and slot:
            self.ctx.run(["models", "select", "--set", "%s=%s" % (slot, m["id"])], "Select %s for %s" % (m["id"], slot))

    def open_hf(self):
        m = self.current()
        if m and m.get("repo"):
            QDesktopServices.openUrl(QUrl("https://huggingface.co/" + m["repo"]))

    def forget(self):
        m = self.current()
        if not m:
            return
        if not m.get("user"):
            W.info(self, "Forget", "%s is part of the shipped catalog and cannot be removed." % m["id"])
            return
        if W.confirm(self, "Forget model", "Remove %s from your catalog? Downloaded weights are not touched." % m["id"],
                     ok_text="Forget"):
            self.ctx.run(["models", "forget", m["id"]], "Forget %s" % m["id"])
