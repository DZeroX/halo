import collections
import time

from PyQt6.QtCore import QTimer
from PyQt6.QtGui import QColor, QTextCharFormat, QTextCursor
from PyQt6.QtWidgets import QCheckBox, QComboBox, QSpinBox, QTabWidget, QVBoxLayout, QWidget

from .. import widgets as W
from . import Page

PRIO_COLOR = {0: W.RED, 1: W.RED, 2: W.RED, 3: W.RED, 4: W.ORANGE}


class LogsPage(Page):
    id = "logs"
    title = "Logs"
    icon = "text-x-log"

    def __init__(self, ctx):
        super().__init__(ctx)
        tabs = QTabWidget()

        # --- journal (halo logs) ---
        journal = QWidget()
        jl = QVBoxLayout(journal)
        jl.setContentsMargins(0, 8, 0, 0)
        self.lines = QSpinBox()
        self.lines.setRange(10, 20000)
        self.lines.setValue(300)
        self.lines.setPrefix("last ")
        self.lines.setSuffix(" lines")
        self.follow = QCheckBox("Follow")
        self.follow.setChecked(True)
        self.follow.toggled.connect(self.restart)
        self.level = QComboBox()
        self.level.addItems(["Everything", "Warnings and errors", "Errors only"])
        # Level and filter work on lines already received: no new process.
        self.level.currentIndexChanged.connect(self.redraw)
        self.filter = W.SearchBox("Filter lines…")
        self._filter_timer = QTimer(self, singleShot=True, interval=250)
        self._filter_timer.timeout.connect(self.redraw)
        self.filter.textChanged.connect(lambda _t: self._filter_timer.start())
        jl.addLayout(W.hbox(self.lines, self.follow, self.level, self.filter,
                            W.button("Reload", self.restart, "view-refresh"), stretch=False))
        self.view = W.LogView(20000)
        jl.addWidget(self.view, 1)
        tabs.addTab(journal, "Service journal")

        # --- router stream ---
        live = QWidget()
        ll = QVBoxLayout(live)
        ll.setContentsMargins(0, 8, 0, 0)
        self.live_note = W.dim_label("llama-swap's own log, streamed while the router runs.")
        ll.addLayout(W.hbox(self.live_note, None, W.button("Clear", lambda: self.live.clear(), "edit-clear")))
        self.live = W.LogView(20000)
        ll.addWidget(self.live, 1)
        tabs.addTab(live, "Router (live)")

        # --- requests (llama-swap's activity log) ---
        req = QWidget()
        rl = QVBoxLayout(req)
        rl.setContentsMargins(0, 8, 0, 0)
        self.req_note = W.dim_label("Recent requests from the router's activity log, newest first.")
        rl.addLayout(W.hbox(self.req_note, None, W.button("Refresh", self.load_requests, "view-refresh")))
        self.requests = W.table(["Time", "Model", "Status", "Prompt", "Output", "Cached", "t/s", "Draft hit",
                                 "Took", "Path"], stretch_col=9)
        rl.addWidget(self.requests, 1)
        tabs.addTab(req, "Requests")
        self.tabs = tabs
        tabs.currentChanged.connect(lambda i: self.load_requests() if i == 2 else None)
        self.add(tabs, 1)

        self.job = None
        self.received = collections.deque(maxlen=20000)
        ctx.router.log_line.connect(self.on_live)
        # Each (re)connection replays llama-swap's buffered history: start clean
        # so a dropped stream or a restarted router does not repeat lines.
        ctx.router.log_started.connect(self.live.clear)

    def on_show(self):
        self.restart()
        # A new stream connection replays llama-swap's history and clears the
        # view first (router.log_started); an open one keeps what it shows.
        self.ctx.router.follow_logs(True)

    def on_hide(self):
        self.stop()
        self.ctx.router.follow_logs(False)

    def stop(self):
        if self.job is not None:
            try:
                # Lines an old follower flushes while dying must not land here.
                self.job.message.disconnect(self.on_event)
            except TypeError:
                pass
            if self.job.running:
                self.job.cancel()
        self.job = None

    def restart(self):
        self.stop()
        self.view.clear()
        self.received.clear()
        args = ["logs", str(self.lines.value())]
        if not self.follow.isChecked():
            args.append("--no-follow")
        job = self.ctx.cli.run(args, "Service log", queued=False, quiet=True)
        job.message.connect(self.on_event)
        self.job = job

    def on_event(self, ev):
        if "msg" not in ev or ev.get("ev") not in ("data", "text"):
            return
        self.received.append(ev)
        self.show_line(ev)

    def redraw(self):
        """Show the received lines again under the current level and filter,
        in one pass: one document edit, not one append per line."""
        self._filter_timer.stop()
        want, f = self.level.currentIndex(), self.filter.text().lower()
        lines = [x for x in (self.format_line(ev, want, f) for ev in self.received) if x]
        bar = self.view.verticalScrollBar()
        at_end = bar.value() >= bar.maximum() - 4
        self.view.setUpdatesEnabled(False)
        try:
            self.view.clear()
            if not any(color for _t, color in lines):
                if lines:
                    self.view.setPlainText("\n".join(t for t, _c in lines))
            else:
                cur = QTextCursor(self.view.document())
                cur.beginEditBlock()
                plain = QTextCharFormat()
                for i, (text, color) in enumerate(lines):
                    if i:
                        cur.insertBlock()
                    fmt = plain
                    if color is not None:
                        fmt = QTextCharFormat()
                        fmt.setForeground(QColor(color))
                    cur.insertText(text, fmt)
                cur.endEditBlock()
        finally:
            self.view.setUpdatesEnabled(True)
        # Follow the end only when following and already there; scrolled up
        # to read something, stay near it.
        if getattr(self.view, "follow", True) and at_end:
            bar.setValue(bar.maximum())

    def format_line(self, ev, want, f):
        """(text, color) for a received line, or None when filtered out."""
        prio = ev.get("prio", 6)
        if (want == 1 and prio > 4) or (want == 2 and prio > 3):
            return None
        msg = ev.get("msg", "")
        if f and f not in msg.lower():
            return None
        ts = time.strftime("%b %d %H:%M:%S ", time.localtime(ev["ts"])) if ev.get("ts") else ""
        return ts + msg, PRIO_COLOR.get(prio)

    def show_line(self, ev):
        line = self.format_line(ev, self.level.currentIndex(), self.filter.text().lower())
        if line:
            self.view.add(*line)

    def load_requests(self):
        if not self.ctx.store.active:
            self.req_note.setText("The router is not running.")
            return
        self.ctx.router.get("/api/metrics/activity?limit=200", self.show_requests,
                            lambda e: self.req_note.setText("Could not read the activity log: %s" % e))

    def show_requests(self, d):
        # llama-swap v257 records: timestamp (ISO), model, req_path,
        # resp_status_code, duration_ms, tokens {input_tokens, output_tokens,
        # cache_tokens, tokens_per_second, draft_tokens, draft_acc_tokens}.
        rows = []
        for r in (d.get("data") if isinstance(d, dict) else None) or []:
            tok = r.get("tokens") or {}
            ts = r.get("timestamp") or ""
            when = ts[11:19] if isinstance(ts, str) and len(ts) >= 19 else str(ts)
            status = r.get("resp_status_code")
            speed = tok.get("tokens_per_second")
            took = r.get("duration_ms")
            drafted, accepted = tok.get("draft_tokens") or 0, tok.get("draft_acc_tokens") or 0
            rows.append([
                W.cell(when, tip=ts), W.cell(r.get("model")),
                W.cell(status, color=W.RED if str(status)[:1] in ("4", "5") else None, tip=r.get("error_msg")),
                W.cell(tok.get("input_tokens"), align="right"),
                W.cell(tok.get("output_tokens"), align="right"),
                W.cell(tok.get("cache_tokens"), align="right"),
                W.cell("%.1f" % speed if isinstance(speed, (int, float)) else "", align="right"),
                W.cell("%.0f%%" % (100 * accepted / drafted) if drafted else "", align="right",
                       tip="%d of %d drafted tokens accepted" % (accepted, drafted) if drafted else None),
                W.cell("%.1fs" % (took / 1000) if isinstance(took, (int, float)) else "", align="right"),
                W.cell(r.get("req_path")),
            ])
        W.fill_table(self.requests, rows)
        self.req_note.setText("%d request(s) in the router's activity log." % len(rows))

    def on_live(self, line):
        color = W.RED if "[ERROR]" in line else (W.ORANGE if "[WARN]" in line else None)
        self.live.add(line, color)
