"""The Compare tab: one prompt to several slots, side by side."""


from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import (
    QCheckBox,
    QGroupBox,
    QHBoxLayout,
    QPlainTextEdit,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from ... import widgets as W
from .common import (
    Stream,
    render_delay,
    stats_line,
)


class CompareTab(QWidget):
    """The same prompt to several slots, one after another."""

    def __init__(self, page):
        super().__init__()
        self.page = page
        self.ctx = page.ctx
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 8, 0, 0)
        lay.addWidget(W.dim_label(
            "Runs one slot after another, never at once: slots on different heavy models swap, so a comparison "
            "includes their load time. Slots that share one process answer with no reload."))
        self.prompt = QPlainTextEdit()
        self.prompt.setPlaceholderText("Prompt to send to each selected slot")
        self.prompt.setFixedHeight(90)
        lay.addWidget(self.prompt)
        self.pick = QHBoxLayout()
        self.checks = {}
        lay.addLayout(self.pick)
        self.go = W.button("Compare", self.run, "media-playback-start")
        self.stop_btn = W.button("Stop", self.stop, "process-stop")
        self.stop_btn.setEnabled(False)
        lay.addLayout(W.hbox(self.go, self.stop_btn))
        self.panes_box = QHBoxLayout()
        lay.addLayout(self.panes_box, 1)
        self.queue = []
        self.panes = {}
        from ...theme import THEME
        THEME.changed.connect(self._retheme)
        self.stream = None
        self._dirty = []
        self._render_queued = False

    def fill_slots(self):
        names = [s["slot"] for s in self.ctx.store.slots()
                 if not s.get("empty") and (s.get("kind") or "chat") == "chat"]
        if sorted(names) == sorted(self.checks):
            return
        while self.pick.count():
            w = self.pick.takeAt(0).widget()
            if w:
                w.deleteLater()
        self.checks = {}
        for n in names:
            cb = QCheckBox(n)
            cb.setChecked(len(self.checks) < 3)
            self.checks[n] = cb
            self.pick.addWidget(cb)
        self.pick.addStretch(1)

    def run(self):
        text = self.prompt.toPlainText().strip()
        slots = [n for n, cb in self.checks.items() if cb.isChecked()]
        if not text or not slots or self.stream:
            return
        self._dirty = []
        while self.panes_box.count():
            w = self.panes_box.takeAt(0).widget()
            if w:
                w.deleteLater()
        self.panes = {}
        for n in slots:
            box = QGroupBox(n)
            bl = QVBoxLayout(box)
            view = QTextBrowser()
            stat = W.dim_label("queued")
            bl.addWidget(view, 1)
            bl.addWidget(stat)
            self.panes_box.addWidget(box)
            self.panes[n] = {"view": view, "stat": stat, "text": "", "reasoning": "", "running": False}
        self.queue = list(slots)
        self.text = text
        self.go.setEnabled(False)
        self.stop_btn.setEnabled(True)
        self.next()

    def stop(self):
        """Skip the slots still queued and end the answer in progress."""
        for slot in self.queue:
            p = self.panes.get(slot)
            if p:
                p["stat"].setText("skipped")
        self.queue = []
        if self.stream:
            self.stream.stop()

    def max_tokens(self):
        # The Chat tab's Sampling value: a thinking model spends much of it
        # reasoning, so a small fixed budget left panes empty.
        sampling = getattr(getattr(self.page, "chat", None), "sampling", None)
        return sampling.max_tokens.value() if sampling is not None else 8192

    def next(self):
        if not self.queue:
            self.stream = None
            self.go.setEnabled(True)
            self.stop_btn.setEnabled(False)
            return
        slot = self.queue.pop(0)
        pane = self.panes[slot]
        pane["running"] = True
        pane["stat"].setText("running…")
        body = {"model": slot, "stream": True, "max_tokens": self.max_tokens(),
                "stream_options": {"include_usage": True},
                "messages": [{"role": "user", "content": self.text}]}
        self.stream = Stream(self.ctx.router, body, self)

        def delta(content, reasoning, p=pane):
            p["text"] += content
            p["reasoning"] += reasoning
            self._queue_render(p)

        def done(st, p=pane):
            p["running"] = False
            self._render(p)
            line = stats_line(st)
            if not p["text"] and not st.get("error"):
                line += " · no answer" + (" (it used the budget thinking; raise Max tokens)"
                                         if p["reasoning"] else "")
            p["stat"].setText(line)
            self.next()

        self.stream.delta.connect(delta)
        self.stream.done.connect(done)
        self.stream.start()

    def _queue_render(self, pane):
        # Like the Chat tab: one render per interval, not one per token.
        if pane not in self._dirty:
            self._dirty.append(pane)
        if not self._render_queued:
            self._render_queued = True
            QTimer.singleShot(render_delay(max(len(p["text"]) + len(p["reasoning"]) for p in self._dirty)),
                              self._flush)

    def _flush(self):
        self._render_queued = False
        dirty, self._dirty = self._dirty, []
        for p in dirty:
            if any(p is q for q in self.panes.values()):
                self._render(p)

    def _retheme(self):
        """Code blocks and thinking take the new theme's colours."""
        for p in list(self.panes.values()):
            self._render(p)

    def _render(self, p):
        try:
            if p["running"] and p["reasoning"] and not p["text"]:
                p["stat"].setText("thinking… %d chars" % len(p["reasoning"]))
            elif p["running"]:
                p["stat"].setText("running…")
            # Thinking shows greyed above the answer, as in the Chat tab.
            think = ""
            if p["reasoning"]:
                think = W.think_html(p["reasoning"])
            bar = p["view"].verticalScrollBar()
            value, at_bottom = bar.value(), bar.value() >= bar.maximum() - 4
            W.set_rich_html(p["view"], think + (W.markdown_html(p["text"]) if p["text"] else ""))
            bar.setValue(bar.maximum() if at_bottom else min(value, bar.maximum()))
        except RuntimeError:
            pass   # the pane went away with a new comparison
