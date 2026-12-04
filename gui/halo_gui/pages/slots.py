from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtWidgets import QComboBox, QMenu, QSplitter, QTextBrowser, QToolButton

from .. import dialogs as D
from .. import widgets as W
from . import Page


def model_summary(m):
    if not m:
        return ""
    if (m.get("id") or "").startswith("none"):
        return m.get("note") or "empty"
    total, active = m.get("params_total") or 0, m.get("params_active") or 0
    if not total:
        size = "size unknown"
    elif total == active:
        size = "%sB dense" % total
    else:
        size = "%sB-A%sB" % (total, active)
    bits = [size]
    if m.get("served_spec_ts") and m.get("served_ts"):
        bits.append("served ~%s t/s, ~%s with drafting" % (m["served_ts"], m["served_spec_ts"]))
    elif m.get("served_spec_ts"):
        if m.get("measured_ts"):
            bits.append("~%s t/s raw" % m["measured_ts"])
        bits.append("~%s served with drafting" % m["served_spec_ts"])
    elif m.get("measured_ts"):
        bits.append("~%s t/s" % m["measured_ts"])
    if m.get("swebench"):
        bits.append("SWE-bench %s*" % m["swebench"])
    if m.get("needs_fork"):
        bits.append("NEEDS FORK")
    return ", ".join(bits)


def model_card_html(m, extra=""):
    if not m:
        return "<i>Pick a slot to see its model.</i>"
    rows = [
        ("Repository", m.get("repo") or "–"),
        ("Parameters", model_summary(m)),
        ("Context", "%s tokens" % "{:,}".format(m.get("context") or 0) if m.get("context") else "–"),
        ("Measured speed", "%s t/s raw (llama-bench)" % m["measured_ts"] if m.get("measured_ts") else "not measured"),
        ("Served", "%s t/s, %s t/s with drafting" % (m.get("served_ts") or "–", m["served_spec_ts"])
         if m.get("served_spec_ts") else "–"),
        ("With MTP", "%s t/s" % m["measured_mtp_ts"] if m.get("measured_mtp_ts") else "–"),
        ("SWE-bench", "%s (%s)" % (m["swebench"], m.get("swebench_source") or "vendor claim")
         if m.get("swebench") else "–"),
        ("Slot", ", ".join([m.get("slot") or ""] + (m.get("also") or []))),
        ("Sampling profiles", ", ".join((m.get("sampling") or {}).keys()) or "–"),
    ]
    res = m.get("resolved") or {}
    if res:
        rows.append(("Resolved quant", "%s · %s · %d file(s)" % (res.get("quant"), W.human_bytes(res.get("bytes")),
                                                                 len(res.get("files") or []))))
    html = "<h3>%s</h3>" % m.get("id")
    if m.get("needs_fork"):
        html += ("<p style='color:%s'><b>Needs poolside's llama.cpp fork; the stock build will not load it.</b></p>"
                 % W.tone("red"))
    html += "<table cellspacing=4>" + "".join(
        "<tr><td style='color:gray'>%s</td><td>%s</td></tr>" % (k, v) for k, v in rows) + "</table>"
    if m.get("note"):
        html += "<p>%s</p>" % m["note"]
    if m.get("user"):
        html += "<p><i>Added by you; sizes and speeds unknown until benchmarked.</i></p>"
    return html + extra


class SlotsPage(Page):
    id = "slots"
    title = "Slots"
    icon = "view-list-details"

    COLS = ["Slot", "Kind", "Model", "Quant", "Size", "Status", "Speed", "Spec", "Quant pin", ""]

    def __init__(self, ctx):
        super().__init__(ctx)
        self.add(W.dim_label(
            "Each slot is an API model name (coder, fast, reason). Pick a model for each, then download it. "
            "Slots that pick the same model share one copy and one process."))
        self.add(W.hbox(
            W.button("Resolve quants", lambda: ctx.run(["models", "refresh"], "Resolve quants for every slot"),
                     "view-refresh", "Ask the Hub which quant of each selected model fits (halo models refresh)"),
            W.button("Download all", lambda: ctx.run(["models", "pull", "all"], "Download every slot"),
                     "download"),
            W.button("Restart router to apply", lambda: ctx.run(["restart"], "Restart the router"),
                     "view-refresh"),
            W.button("Add slot…", self.add_slot, "list-add",
                     "A new API model name, including embedding, rerank and speech slots"),
            None,
            W.button("Hub search…", lambda: ctx.go("hub"), "edit-find")))
        self.plan_label = W.dim_label("", wrap=False)
        self.plan_btn = W.button("Memory plan…", self.show_plan, "view-statistics",
                                 "Do the selected models fit in GPU memory together? (halo plan)")
        self.add(W.hbox(self.plan_label, None, self.plan_btn))
        split = QSplitter(Qt.Orientation.Vertical)
        self.table = W.table(self.COLS, stretch_col=2)
        self.table.itemSelectionChanged.connect(self.show_detail)
        split.addWidget(self.table)
        self.detail = QTextBrowser()
        self.detail.setOpenExternalLinks(True)
        split.addWidget(self.detail)
        split.setSizes([320, 220])
        self.add(split, 1)
        self.rows = []
        self.specs = {}
        self.user_slots = set()
        self.plan = None
        # The extras cost three halo processes: one read for a burst of
        # changes, and none while the page is hidden (on_show catches up).
        self._extras_timer = QTimer(self)
        self._extras_timer.setSingleShot(True)
        self._extras_timer.setInterval(300)
        self._extras_timer.timeout.connect(self.refresh_extras)
        ctx.store.options_changed.connect(lambda _o: self.extras_soon())
        ctx.store.config_changed.connect(lambda _c: self.extras_soon())
        ctx.store.state_changed.connect(lambda _s: self.rebuild())
        ctx.store.options_changed.connect(lambda _o: self.rebuild())
        ctx.store.config_changed.connect(lambda _c: self.rebuild())

    def on_show(self):
        self.ctx.store.refresh_options()
        self.refresh_extras()

    def extras_soon(self):
        if self.isVisible():
            self._extras_timer.start()

    def refresh_extras(self):
        """Speculative modes, user-added slots and the memory plan."""
        def got_spec(d):
            self.specs = {x["slot"]: x for x in d.get("slots") or []}
            self.rebuild()

        def got_slots(d):
            self.user_slots = {x["name"] for x in d.get("slots") or [] if x.get("user")}

        def got_plan(d):
            self.plan = d
            worst, gtt = d.get("worst_case") or 0, d.get("gtt") or 1
            mark = "✓" if d.get("fits") else "✗ does not fit"
            self.plan_label.setText("GPU memory, worst case: %s of %s %s" % (
                W.human_bytes(worst), W.human_bytes(gtt), mark))

        self.ctx.cli.read(["models", "spec"], got_spec)
        self.ctx.cli.read(["slots"], got_slots)
        self.ctx.cli.read(["plan"], got_plan, lambda j: self.plan_label.setText("Memory plan: " + j.error_text()))

    def popup_open(self):
        """True while one of the table's drop-downs or Actions menus is open."""
        from PyQt6.QtWidgets import QApplication
        return QApplication.activePopupWidget() is not None

    def fingerprint(self):
        import json
        store = self.ctx.store
        return json.dumps([store.slots(), (store.options or {}).get("slots"),
                           [m.get("id") for m in (store.options or {}).get("models") or []],
                           [(x["key"], x.get("value")) for x in (store.config or {}).get("settings") or []
                            if x["key"].startswith("HALO_QUANT_")], (store.config or {}).get("quants"),
                           self.specs, sorted(self.user_slots)], sort_keys=True, default=str)

    def rebuild(self, force=False):
        """Redraw the table, but only when something it shows changed, and
        never under an open drop-down or menu (the 5-second state poll would
        otherwise close it in your hand)."""
        fp = self.fingerprint()
        if not force and fp == getattr(self, "_fp", None):
            return
        if self.popup_open():
            QTimer.singleShot(1000, self.rebuild)
            return
        self._fp = fp
        store = self.ctx.store
        slots = store.slots()
        opts = (store.options or {}).get("slots") or {}
        models = (store.options or {}).get("models") or []
        cfg = {s["key"]: s for s in (store.config or {}).get("settings") or []}
        quants = (store.config or {}).get("quants") or []
        selected_row = self.table.currentRow()
        self.rows = slots
        rows = []
        for s in slots:
            slot = s["slot"]
            combo = QComboBox()
            combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
            menu = (opts.get(slot) or {}).get("menu") or []
            for mid in menu:
                combo.addItem("%s — %s" % (mid, model_summary(store.model(mid))), mid)
            others = [m["id"] for m in models if m["id"] not in menu]
            if others:
                combo.insertSeparator(combo.count())
                for mid in others:
                    combo.addItem("%s — %s (from another slot)" % (mid, model_summary(store.model(mid))), mid)
            i = combo.findData(s.get("selected"))
            combo.setCurrentIndex(max(i, 0))
            combo.currentIndexChanged.connect(lambda _i, c=combo, sl=slot: self.select(sl, c.currentData()))

            pin = QComboBox()
            pin.addItem("automatic", "")
            for q in quants:
                pin.addItem(q, q)
            current = (cfg.get("HALO_QUANT_" + slot) or {}).get("value") or ""
            pin.setCurrentIndex(max(pin.findData(current), 0))
            pin.setEnabled(not s.get("empty"))
            pin.currentIndexChanged.connect(lambda _i, p=pin, sl=slot: self.pin(sl, p.currentData()))

            status = s.get("status")
            color = W.GREEN if status == "downloaded" else (W.GREY if status == "none" else W.ORANGE)
            status_tip = None
            if s.get("server_missing"):
                # The model is here, but the program that serves it is not built.
                status = "needs %s" % s["server_missing"]
                color = W.ORANGE
                status_tip = "Setup and update → tick %s → Build only the checked extras" % (
                    "whisper.cpp" if s["server_missing"] == "whisper-server" else "stable-diffusion.cpp")
            actions = self.actions_button(s)
            purpose = (opts.get(slot) or {}).get("purpose") or s.get("purpose") or ""
            spec = (self.specs.get(slot) or {})
            spec_text = spec.get("spec", "auto")
            if spec_text == "auto":
                spec_text = "auto (MTP)" if "draft-mtp" in (spec.get("flags") or "") else "auto"
            rows.append([
                W.cell(slot, slot, tip=purpose),
                W.cell(s.get("kind") or "chat"),
                combo,
                W.cell(s.get("quant") or "–"),
                W.cell(W.human_bytes(s.get("bytes")) if s.get("bytes") else "–", align="right"),
                W.cell(status, color=color, tip=status_tip),
                W.cell("~%s t/s" % s["speed_ts"] if s.get("speed_ts") else "–", align="right"),
                W.cell(spec_text, tip=spec.get("flags") or "no speculative decoding"),
                pin,
                actions,
            ])
        W.fill_table(self.table, rows)
        self.table.resizeRowsToContents()
        if 0 <= selected_row < len(rows):
            self.table.selectRow(selected_row)
        elif rows:
            self.table.selectRow(0)
        self.show_detail()

    def actions_button(self, s):
        slot = s["slot"]
        btn = QToolButton()
        btn.setText("Actions")
        btn.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = W.themed_menu(QMenu(btn))
        run = self.ctx.run
        if not s.get("empty"):
            W.action(menu, "view-refresh", "Resolve quant",
                           lambda: run(["models", "refresh", slot], "Resolve quant for %s" % slot))
            W.action(menu, "download", "Download" if s.get("status") != "downloaded"
                           else "Download again (resume or repair)",
                           lambda: run(["models", "pull", slot], "Download %s" % slot))
            W.action(menu, "view-sort", "Compare quants…",
                           lambda: D.QuantsDialog(self.ctx, slot, self).exec())
            if (s.get("kind") or "chat") == "chat":
                W.action(menu, "media-seek-forward", "Speculative decoding…",
                               lambda: self.edit_spec(slot))
            W.action(menu, "configure", "Server flags for %s…" % s.get("selected"),
                           lambda: self.edit_flags(s.get("selected")))
            if s.get("status") == "downloaded":
                W.action(menu, "speedometer", "Benchmark",
                               lambda: self.ctx.go("bench", slot=slot))
                if (s.get("kind") or "chat") == "chat":
                    W.action(menu, "dialog-messages", "Chat with it",
                                   lambda: self.ctx.go("chat", slot=slot))
            menu.addSeparator()
        W.action(menu, "edit-delete", "Remove weights…", lambda: self.remove(slot))
        if slot in self.user_slots:
            W.action(menu, "list-remove", "Remove this slot…", lambda: self.remove_slot(slot))
        btn.setMenu(menu)
        return btn

    def edit_spec(self, slot):
        drafts = [m for m in (self.ctx.store.options or {}).get("models", [])
                  if m.get("slot") == "draft" or "draft" in (m.get("also") or [])]
        current = (self.specs.get(slot) or {}).get("spec", "auto")
        dlg = D.SpecDialog(slot, current, drafts, self)
        if dlg.exec() and dlg.value() != current:
            value = dlg.value()      # the dialog is freed after exec
            self.ctx.run(["models", "spec", slot, value], "Speculative decoding for %s: %s" % (slot, value),
                         on_done=lambda j: self.after_change(j, value.startswith("draft:"), slot))

    def after_change(self, job, offer_pull=False, slot=None):
        if job.rc != 0:
            W.job_error(self, job)
            return
        self.refresh_extras()
        if offer_pull and W.confirm(self, "Draft model", "Download the draft model for %s now?" % slot,
                                    danger=False, ok_text="Download"):
            self.ctx.run(["models", "pull", slot], "Download %s and its draft" % slot)

    def edit_flags(self, model_id):
        def got(d):
            dlg = D.FlagsDialog(model_id, d.get("overrides") or {}, self, effective=d.get("cache_type"))
            if dlg.exec():
                args = dlg.args()
                if args:
                    self.ctx.run(["models", "flags", model_id] + args, "Server flags for %s" % model_id,
                                 on_done=lambda j: self.after_change(j))

        self.ctx.cli.read(["models", "flags", model_id], got, lambda j: W.error(self, "Server flags", j.error_text()))

    def add_slot(self):
        dlg = D.AddSlotDialog(self)
        if dlg.exec() and dlg.name.text().strip():
            self.ctx.run(dlg.args(), "Add slot %s" % dlg.name.text().strip(),
                         on_done=lambda j: self.after_change(j))

    def remove_slot(self, slot):
        if W.confirm(self, "Remove slot", "Remove the slot '%s'? Its weights stay on disk until you clean up." % slot,
                     ok_text="Remove"):
            self.ctx.run(["slots", "rm", slot, "--yes"], "Remove slot %s" % slot, on_done=lambda j: self.after_change(j))

    def show_plan(self):
        d = self.plan
        if not d:
            return
        lines = ["%-24s %-6s %8s %9s %9s %9s" % ("PROCESS", "GROUP", "CONTEXT", "WEIGHTS", "KV", "TOTAL")]
        for k in d.get("keys") or []:
            lines.append("%-24s %-6s %7dK %9s %9s %9s%s" % (
                k["key"], k["group"], k["ctx"] // 1024, W.human_bytes(k["weights"]),
                W.human_bytes(k["kv"]) if k.get("kv") is not None else "?", W.human_bytes(k["total"]),
                "" if k.get("downloaded") else "  (not downloaded)"))
        lines += ["", "Worst case together: %s of %s GTT; %s" % (
            W.human_bytes(d.get("worst_case")), W.human_bytes(d.get("gtt")),
            "fits" if d.get("fits") else "DOES NOT FIT"), "", d.get("note") or ""]
        W.TextDialog("Memory plan", "\n".join(lines), self).exec()

    def show_detail(self):
        r = self.table.currentRow()
        if not (0 <= r < len(self.rows)):
            self.detail.setHtml(model_card_html(None))
            return
        s = self.rows[r]
        m = self.ctx.store.model(s.get("selected"))
        extra = "<p style='color:gray'>Served as <b>%s</b>; weights in <code>%s</code></p>" % (
            s.get("swap_key"), s.get("path") or "not downloaded") if not s.get("empty") else ""
        self.detail.setHtml(model_card_html(m, extra))

    def select(self, slot, model_id):
        if not model_id:
            return
        m = self.ctx.store.model(model_id) or {}
        if m.get("needs_fork") and not W.confirm(
                self, "Needs a fork", "%s needs poolside's llama.cpp fork; the stock Vulkan build will not load it. "
                "Select it anyway?" % model_id, danger=False, ok_text="Select"):
            self.rebuild(force=True)   # put the drop-down back
            return
        def done(job):
            if job.rc != 0:
                W.job_error(self, job)
                self.rebuild(force=True)   # show what is really selected

        self.ctx.run(["models", "select", "--set", "%s=%s" % (slot, model_id)], "Select %s for %s" % (model_id, slot),
                     on_done=done)

    def pin(self, slot, quant):
        key = "HALO_QUANT_" + slot

        def done(job):
            if job.rc != 0:
                # Nothing was pinned: say why, and put the drop-down back on
                # the pin that is really set.
                W.job_error(self, job, "halo config failed (exit %s)" % job.rc)
                self.rebuild(force=True)
                return
            self.ctx.run(["models", "refresh", slot], "Resolve quant for %s" % slot)

        if quant:
            self.ctx.run(["config", "--set", "%s=%s" % (key, quant)], "Pin %s to %s" % (slot, quant), on_done=done)
        else:
            self.ctx.run(["config", "--unset", key], "Unpin %s" % slot, on_done=done)

    def remove(self, slot):
        def planned(job):
            plan = next((e for e in job.events if e.get("ev") == "plan"), None)
            if job.rc != 0 or not plan:
                if job.rc == 0:
                    W.error(self, "Remove weights", "Nothing to remove for %s." % slot)
                else:
                    W.job_error(self, job, "Nothing to remove for %s." % slot, title="Remove weights")
                return
            text = "Delete %s (%s)?" % (plan["path"], W.human_bytes(plan.get("bytes")))
            if plan.get("strands"):
                text += "\n\nAlso used by: %s. They are unavailable until the next download." % ", ".join(
                    plan["strands"])
            if W.confirm(self, "Remove weights", text):
                self.ctx.run(["models", "rm", slot, "--yes"], "Remove weights for %s" % slot)

        self.ctx.run(["models", "rm", slot, "--dry-run"], "Check what removing %s deletes" % slot,
                     queued=False, on_done=planned, quiet=True)
