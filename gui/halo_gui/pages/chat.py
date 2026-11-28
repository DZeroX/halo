"""Chat with the local models, and compare slots side by side.

Requests go straight to the router's OpenAI-compatible API, streamed. With
"Slot profile" the request names the slot, so the catalog's sampling profile
for that slot applies (llama-swap overrides the client's sampling for slot
aliases). With "Custom" it names the serving process directly, so the
sliders here take effect.
"""

import functools
import html
import json
import os
import re
import time

from PyQt6.QtCore import QByteArray, QObject, Qt, QTimer, pyqtSignal
from PyQt6.QtNetwork import QNetworkReply, QNetworkRequest
from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QSpinBox,
    QSplitter,
    QTabWidget,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from .. import paths
from .. import widgets as W
from . import Page


class Stream(QObject):
    """One streamed chat completion."""

    delta = pyqtSignal(str, str)      # content, reasoning
    done = pyqtSignal(dict)           # {usage, timings, error, ttft, elapsed}

    def __init__(self, router, body, parent=None):
        super().__init__(parent)
        self.router = router
        self.body = body
        self.buf = b""
        self.stats = {}
        self.started = time.time()
        self.first = None
        self.reply = None
        self.finished_ok = False

    def start(self):
        req = self.router.request("/v1/chat/completions", timeout=0)
        req.setHeader(QNetworkRequest.KnownHeaders.ContentTypeHeader, "application/json")
        self.reply = self.router.net.post(req, QByteArray(json.dumps(self.body).encode()))
        self.reply.readyRead.connect(self._read)
        self.reply.finished.connect(self._finished)

    def stop(self):
        if self.reply is not None:
            self.reply.abort()

    def _read(self):
        self.buf += bytes(self.reply.readAll())
        while b"\n" in self.buf:
            line, self.buf = self.buf.split(b"\n", 1)
            line = line.strip()
            if not line.startswith(b"data:"):
                continue
            data = line[5:].strip()
            if data == b"[DONE]":
                self.finished_ok = True
                continue
            try:
                chunk = json.loads(data)
            except ValueError:
                continue
            if chunk.get("error"):
                self.stats["error"] = chunk["error"].get("message") if isinstance(chunk["error"], dict) else str(
                    chunk["error"])
                continue
            for key in ("usage", "timings"):
                if chunk.get(key):
                    self.stats[key] = chunk[key]
            for choice in chunk.get("choices") or []:
                d = choice.get("delta") or {}
                content, reasoning = d.get("content") or "", d.get("reasoning_content") or ""
                if (content or reasoning) and self.first is None:
                    self.first = time.time()
                if content or reasoning:
                    self.delta.emit(content, reasoning)

    def _finished(self):
        if self.reply.error() not in (QNetworkReply.NetworkError.NoError,
                                      QNetworkReply.NetworkError.OperationCanceledError):
            body = bytes(self.reply.readAll()).decode("utf-8", "replace")
            try:
                msg = json.loads(body).get("error", {}).get("message") or body
            except (ValueError, AttributeError):
                msg = body or self.reply.errorString()
            self.stats["error"] = msg or self.reply.errorString()
        elif self.reply.error() == QNetworkReply.NetworkError.OperationCanceledError:
            self.stats["stopped"] = True
        self.stats["ttft"] = (self.first - self.started) if self.first else None
        self.stats["elapsed"] = time.time() - self.started
        self.reply.deleteLater()
        self.reply = None
        self.done.emit(self.stats)


def message_html(role, content, reasoning, model, stats, live=False):
    if role == "user":
        return "<p style='margin-top:12px'><b>You</b></p><div>%s</div>" % html.escape(content).replace("\n", "<br>")
    head = "<p style='margin-top:12px'><b>%s</b> <span style='color:gray'>%s</span></p>" % (
        html.escape(model or "assistant"), html.escape(stats))
    think = ""
    if reasoning:
        think = ("<div style='color:gray; border-left: 3px solid gray; padding-left: 6px'>"
                 "<i>Thinking</i><br>%s</div>" % html.escape(reasoning).replace("\n", "<br>"))
    body = render_markdown_html(content) if content else ("<i style='color:gray'>…</i>" if live else "")
    return head + think + body


@functools.lru_cache(maxsize=512)
def cached_message_html(role, content, reasoning, model, stats):
    return message_html(role, content, reasoning, model, stats)


def render_markdown_html(text):
    """Markdown to HTML via Qt, keeping the result inline-friendly."""
    from PyQt6.QtGui import QTextDocument
    doc = QTextDocument()
    doc.setMarkdown(text)
    out = doc.toHtml()
    m = re.search(r"<body[^>]*>(.*)</body>", out, re.S)
    return m.group(1) if m else html.escape(text)


class Sampling(QGroupBox):
    """Sampling controls. Defaults come from the slot's catalog profile."""

    def __init__(self):
        super().__init__("Sampling")
        form = QFormLayout(self)
        self.mode = QComboBox()
        self.mode.addItem("Slot profile (catalog defaults)", "profile")
        self.mode.addItem("Custom (use these values)", "custom")
        self.mode.setToolTip("llama-swap applies a slot's catalog profile and overrides client sampling. "
                             "Custom sends the request to the serving process directly, so these values apply.")
        self.temp = self._d(0, 2, 0.05, 0.7)
        self.top_p = self._d(0, 1, 0.05, 0.95)
        self.top_k = QSpinBox()
        self.top_k.setRange(0, 500)
        self.top_k.setValue(20)
        self.min_p = self._d(0, 1, 0.01, 0.0)
        self.presence = self._d(-2, 2, 0.1, 0.0)
        self.repeat = self._d(0.5, 2, 0.05, 1.0)
        self.max_tokens = QSpinBox()
        self.max_tokens.setRange(16, 131072)
        self.max_tokens.setSingleStep(256)
        self.max_tokens.setValue(4096)
        self.thinking = QCheckBox("Let the model think first")
        self.thinking.setChecked(True)
        # The chat-template switch the slot's model thinks with, and the
        # effort its profile thinks at (Inkling 2 uses reasoning_effort).
        self.switch = "enable_thinking"
        self.effort = 0.9
        self.system = QPlainTextEdit()
        self.system.setPlaceholderText("System prompt (optional)")
        self.system.setFixedHeight(70)
        for label, w in (("Mode", self.mode), ("Temperature", self.temp), ("Top-p", self.top_p),
                         ("Top-k", self.top_k), ("Min-p", self.min_p), ("Presence penalty", self.presence),
                         ("Repeat penalty", self.repeat), ("Max tokens", self.max_tokens)):
            form.addRow(label, w)
        form.addRow(self.thinking)
        form.addRow(self.system)
        self.mode.currentIndexChanged.connect(self._mode)
        self._mode()

    def _d(self, lo, hi, step, val):
        s = QDoubleSpinBox()
        s.setRange(lo, hi)
        s.setSingleStep(step)
        s.setDecimals(2)
        s.setValue(val)
        return s

    def _mode(self):
        custom = self.mode.currentData() == "custom"
        for w in (self.temp, self.top_p, self.top_k, self.min_p, self.presence, self.repeat, self.thinking):
            w.setEnabled(custom)

    def load_profile(self, profile, model=None):
        """Sampling defaults from the slot's profile. The thinking switch comes
        from the model (any of its profiles), so a slot without a profile on an
        Inkling 2 model still sends reasoning_effort."""
        self.switch, self.effort = model_thinking(model)
        if not profile:
            # No profile: the model's template default, which thinks.
            self.thinking.setChecked(True)
            return
        for key, w in (("temperature", self.temp), ("top_p", self.top_p), ("min_p", self.min_p),
                       ("presence_penalty", self.presence), ("repeat_penalty", self.repeat)):
            if key in profile:
                w.setValue(float(profile[key]))
        if "top_k" in profile:
            self.top_k.setValue(int(profile["top_k"]))
        kw = profile.get("chat_template_kwargs") or {}
        think = kw.get("enable_thinking")
        if think is None and "reasoning_effort" in kw:
            self.switch = "reasoning_effort"
            effort = kw["reasoning_effort"]
            think = _effort_on(effort)
            if think:
                self.effort = effort
        if think is not None:
            self.thinking.setChecked(bool(think))

    def thinking_kwargs(self):
        """Only the switch the slot's model reads, so no template gets a value it
        does not expect."""
        on = self.thinking.isChecked()
        if self.switch == "reasoning_effort":
            off = "none" if isinstance(self.effort, str) else 0.0
            return {"reasoning_effort": self.effort if on else off}
        return {"enable_thinking": on}

    def body(self, model, messages):
        body = {"model": model, "messages": messages, "stream": True, "max_tokens": self.max_tokens.value(),
                "stream_options": {"include_usage": True}, "timings_per_token": False}
        if self.mode.currentData() == "custom":
            body.update({"temperature": self.temp.value(), "top_p": self.top_p.value(),
                         "top_k": self.top_k.value(), "min_p": self.min_p.value(),
                         "presence_penalty": self.presence.value(), "repeat_penalty": self.repeat.value(),
                         "chat_template_kwargs": self.thinking_kwargs()})
        return body


def _effort_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0


def _effort_on(v):
    """A reasoning_effort that thinks: a positive number or a level other than none."""
    return _effort_number(v) or (isinstance(v, str) and v.strip() not in ("", "none", "0"))


def model_thinking(model):
    """(switch, effort when on) for a catalog model: reasoning_effort when its
    profiles set that and none sets enable_thinking (Inkling 2), at the effort
    its thinking profiles use (a number or a level name, as they give it); else
    enable_thinking, as Qwen templates read."""
    switch, effort = "enable_thinking", 0.9
    sampling = (model or {}).get("sampling") or {}
    efforts, levels = [], []
    for prof in sampling.values() if isinstance(sampling, dict) else []:
        kw = (prof.get("chat_template_kwargs") or {}) if isinstance(prof, dict) else {}
        if "enable_thinking" in kw:
            return "enable_thinking", 0.9
        if "reasoning_effort" in kw:
            switch = "reasoning_effort"
            v = kw["reasoning_effort"]
            if _effort_number(v):
                efforts.append(v)
            elif _effort_on(v):
                levels.append(v)
    return switch, (max(efforts) if efforts else levels[0] if levels else effort)


def target_for(store, slot, custom):
    """The model name to request: the slot, or its serving process."""
    s = next((x for x in store.slots() if x["slot"] == slot), {})
    return (s.get("swap_key") or slot) if custom else slot


def stats_line(st, n_chars=0):
    if st.get("error"):
        return "error: %s" % st["error"]
    bits = []
    t = st.get("timings") or {}
    u = st.get("usage") or {}
    if st.get("ttft") is not None:
        bits.append("first token %.1fs" % st["ttft"])
    if t.get("predicted_per_second"):
        bits.append("%.1f t/s" % t["predicted_per_second"])
    if t.get("prompt_per_second"):
        bits.append("prompt %.0f t/s" % t["prompt_per_second"])
    if u.get("prompt_tokens") is not None:
        bits.append("%s in / %s out" % (u.get("prompt_tokens"), u.get("completion_tokens")))
    if st.get("stopped"):
        bits.append("stopped")
    return " · ".join(bits) or "%.1fs" % (st.get("elapsed") or 0)


class ChatTab(QWidget):
    def __init__(self, page):
        super().__init__()
        self.page = page
        self.ctx = page.ctx
        outer = QHBoxLayout(self)
        outer.setContentsMargins(0, 8, 0, 0)
        split = QSplitter()
        # Conversations.
        left = QWidget()
        ll = QVBoxLayout(left)
        ll.setContentsMargins(0, 0, 0, 0)
        ll.addLayout(W.hbox(W.button("New", self.new_chat, "document-new"),
                            W.button("Delete", self.delete_chat, "edit-delete"), stretch=True))
        self.chats = QListWidget()
        self.chats.currentRowChanged.connect(self.open_chat)
        ll.addWidget(self.chats, 1)
        ll.addWidget(W.button("Export as Markdown…", self.export, "document-export"))
        split.addWidget(left)
        # Conversation.
        mid = QWidget()
        ml = QVBoxLayout(mid)
        ml.setContentsMargins(0, 0, 0, 0)
        self.slot = QComboBox()
        self.slot.currentIndexChanged.connect(self.on_slot)
        ml.addLayout(W.hbox(W.dim_label("Model", wrap=False), self.slot, None))
        self.view = QTextBrowser()
        self.view.setOpenExternalLinks(True)
        ml.addWidget(self.view, 1)
        self.stats = W.dim_label("")
        ml.addWidget(self.stats)
        self.input = QPlainTextEdit()
        self.input.setPlaceholderText("Message (Ctrl+Enter to send)")
        self.input.setFixedHeight(90)
        self.input.installEventFilter(self)
        ml.addWidget(self.input)
        self.send_btn = W.button("Send", self.send, "document-send")
        self.stop_btn = W.button("Stop", self.stop, "process-stop")
        self.stop_btn.setEnabled(False)
        ml.addLayout(W.hbox(None, self.stop_btn, self.send_btn))
        split.addWidget(mid)
        self.sampling = Sampling()
        holder = QWidget()
        hl = QVBoxLayout(holder)
        hl.setContentsMargins(0, 0, 0, 0)
        hl.addWidget(self.sampling)
        hl.addStretch(1)
        split.addWidget(holder)
        split.setSizes([180, 640, 280])
        outer.addWidget(split)

        self.messages = []
        self.current_file = None
        self.stream = None
        self.answer = ""
        self.reasoning = ""
        self.load_list()

    def eventFilter(self, obj, ev):
        from PyQt6.QtCore import QEvent
        if obj is self.input and ev.type() == QEvent.Type.KeyPress and \
                ev.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and \
                ev.modifiers() & Qt.KeyboardModifier.ControlModifier:
            self.send()
            return True
        return False

    # -- slots ---------------------------------------------------------------
    def fill_slots(self, want=None):
        current = want or self.slot.currentData()
        names = [s["slot"] for s in self.ctx.store.slots()
                 if not s.get("empty") and (s.get("kind") or "chat") == "chat"]
        if names != [self.slot.itemData(i) for i in range(self.slot.count())]:
            self.slot.blockSignals(True)
            self.slot.clear()
            for n in names:
                s = next(x for x in self.ctx.store.slots() if x["slot"] == n)
                self.slot.addItem("%s — %s" % (n, s.get("selected")), n)
            self.slot.blockSignals(False)
        if current:
            i = self.slot.findData(current)
            if i >= 0:
                self.slot.setCurrentIndex(i)
        self.on_slot()

    def on_slot(self):
        """Load the slot's catalog sampling, only when the slot really changed
        and never over values you chose in Custom mode."""
        slot = self.slot.currentData()
        if not slot or slot == getattr(self, "_profile_slot", None):
            return
        self._profile_slot = slot
        if self.sampling.mode.currentData() == "custom":
            return
        s = next((x for x in self.ctx.store.slots() if x["slot"] == slot), {})
        m = self.ctx.store.model(s.get("selected")) or {}
        profile_name = ((self.ctx.store.options or {}).get("slots", {}).get(slot) or {}).get("profile")
        self.sampling.load_profile((m.get("sampling") or {}).get(profile_name), m)

    # -- conversations -----------------------------------------------------------
    def load_list(self):
        d = paths.chats_dir()
        files = []
        if os.path.isdir(d):
            files = sorted((f for f in os.listdir(d) if f.endswith(".json")), reverse=True)
        self.chats.blockSignals(True)
        self.chats.clear()
        for f in files:
            try:
                with open(os.path.join(d, f), encoding="utf-8") as fh:
                    title = json.load(fh).get("title") or f
            except (OSError, ValueError):
                continue
            item = QListWidgetItem(title)
            item.setData(Qt.ItemDataRole.UserRole, f)
            self.chats.addItem(item)
            if f == self.current_file:
                self.chats.setCurrentItem(item)
        self.chats.blockSignals(False)

    def new_chat(self):
        self.stop()
        self.messages = []
        self.current_file = None
        self.chats.clearSelection()
        self.show_messages()

    def open_chat(self, row):
        if row < 0:
            return
        f = self.chats.item(row).data(Qt.ItemDataRole.UserRole)
        if self.stream:
            # Finish the answer in progress first: stopping saves what has
            # arrived, and only then is the file on disk current.
            self.stream.done.connect(lambda _st, ff=f: self.open_file(ff))
            self.stream.stop()
            return
        self.open_file(f)

    def open_file(self, f):
        try:
            with open(os.path.join(paths.chats_dir(), f), encoding="utf-8") as fh:
                d = json.load(fh)
        except (OSError, ValueError):
            return
        self.current_file = f
        self.messages = d.get("messages") or []
        if d.get("slot"):
            i = self.slot.findData(d["slot"])
            if i >= 0:
                self.slot.setCurrentIndex(i)
        self.show_messages()

    def save(self):
        if not self.messages:
            return
        d = paths.chats_dir()
        os.makedirs(d, mode=0o700, exist_ok=True)
        os.chmod(d, 0o700)
        if not self.current_file:
            self.current_file = time.strftime("%Y%m%d-%H%M%S") + ".json"
        first = next((m["content"] for m in self.messages if m["role"] == "user"), "chat")
        title = re.sub(r"\s+", " ", first).strip()[:60]
        path = os.path.join(d, self.current_file)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump({"title": title, "slot": self.slot.currentData(), "messages": self.messages}, fh, indent=1)
        os.chmod(path, 0o600)
        self.load_list()

    def delete_chat(self):
        item = self.chats.currentItem()
        if not item:
            return
        if W.confirm(self, "Delete chat", "Delete '%s'?" % item.text()):
            try:
                os.remove(os.path.join(paths.chats_dir(), item.data(Qt.ItemDataRole.UserRole)))
            except OSError:
                pass
            self.new_chat()
            self.load_list()

    def export(self):
        if not self.messages:
            return
        md = []
        for m in self.messages:
            md.append("## %s\n\n%s\n" % ("You" if m["role"] == "user" else m.get("model") or "Assistant",
                                         m["content"]))
        W.save_text(self, "\n".join(md), "chat.md")

    # -- sending -------------------------------------------------------------------
    def send(self):
        text = self.input.toPlainText().strip()
        slot = self.slot.currentData()
        if not text or self.stream or not slot:
            if not slot:
                self.stats.setText("No chat model is selected and downloaded.")
            return
        self.input.clear()
        self.messages.append({"role": "user", "content": text})
        msgs = []
        system = self.sampling.system.toPlainText().strip()
        if system:
            msgs.append({"role": "system", "content": system})
        msgs += [{"role": m["role"], "content": m["content"]} for m in self.messages]
        custom = self.sampling.mode.currentData() == "custom"
        body = self.sampling.body(target_for(self.ctx.store, slot, custom), msgs)
        self.answer, self.reasoning = "", ""
        self.stream = Stream(self.ctx.router, body, self)
        self.stream.delta.connect(self.on_delta)
        self.stream.done.connect(self.on_done)
        self.stream.start()
        self.send_btn.setEnabled(False)
        self.stop_btn.setEnabled(True)
        self.stats.setText("Waiting for %s… (a cold model takes a while to load)" % slot)
        self.show_messages()

    def stop(self):
        if self.stream:
            self.stream.stop()

    def on_delta(self, content, reasoning):
        self.answer += content
        self.reasoning += reasoning
        self._pending_render()

    def _pending_render(self):
        if not getattr(self, "_render_queued", False):
            self._render_queued = True
            QTimer.singleShot(80, self._flush)

    def _flush(self):
        self._render_queued = False
        self.show_messages(live=True)

    def on_done(self, st):
        if self.answer or self.reasoning:
            self.messages.append({"role": "assistant", "content": self.answer, "reasoning": self.reasoning,
                                  "model": self.slot.currentData(), "stats": stats_line(st)})
        self.stream = None
        self.send_btn.setEnabled(True)
        self.stop_btn.setEnabled(False)
        self.stats.setText(stats_line(st))
        self.answer, self.reasoning = "", ""
        self.show_messages()
        self.save()

    def show_messages(self, live=False):
        msgs = list(self.messages)
        if live or self.stream:
            msgs.append({"role": "assistant", "content": self.answer, "reasoning": self.reasoning,
                         "model": self.slot.currentData(), "live": True})
        # Finished messages never change: render each once. Only the answer
        # being streamed is rendered again, so a long chat stays smooth.
        parts = [message_html(m["role"], m.get("content") or "", m.get("reasoning") or "", m.get("model") or "",
                              m.get("stats") or "", bool(m.get("live")))
                 if m.get("live") else
                 cached_message_html(m["role"], m.get("content") or "", m.get("reasoning") or "",
                                     m.get("model") or "", m.get("stats") or "")
                 for m in msgs]
        self.view.setHtml("".join(parts))
        bar = self.view.verticalScrollBar()
        bar.setValue(bar.maximum())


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
        lay.addLayout(W.hbox(self.go))
        self.panes_box = QHBoxLayout()
        lay.addLayout(self.panes_box, 1)
        self.queue = []
        self.panes = {}
        self.stream = None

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
            self.panes[n] = {"view": view, "stat": stat, "text": ""}
        self.queue = list(slots)
        self.text = text
        self.go.setEnabled(False)
        self.next()

    def next(self):
        if not self.queue:
            self.stream = None
            self.go.setEnabled(True)
            return
        slot = self.queue.pop(0)
        pane = self.panes[slot]
        pane["stat"].setText("running…")
        body = {"model": slot, "stream": True, "max_tokens": 2048, "stream_options": {"include_usage": True},
                "messages": [{"role": "user", "content": self.text}]}
        self.stream = Stream(self.ctx.router, body, self)

        def delta(content, _reasoning, p=pane):
            p["text"] += content
            p["view"].setMarkdown(p["text"])

        def done(st, p=pane):
            p["stat"].setText(stats_line(st))
            self.next()

        self.stream.delta.connect(delta)
        self.stream.done.connect(done)
        self.stream.start()


class ImagesTab(QWidget):
    """Text to image through the router's /v1/images/generations."""

    SIZES = ["512x512", "768x768", "1024x1024", "512x768", "768x512"]

    def __init__(self, page):
        super().__init__()
        self.page = page
        self.ctx = page.ctx
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 8, 0, 0)
        self.slot = QComboBox()
        self.size_box = QComboBox()
        self.size_box.addItems(self.SIZES)
        self.count = QSpinBox()
        self.count.setRange(1, 8)
        self.count.setPrefix("× ")
        lay.addLayout(W.hbox(W.dim_label("Model", wrap=False), self.slot, self.size_box, self.count, None))
        self.prompt = QPlainTextEdit()
        self.prompt.setPlaceholderText("Describe the image")
        self.prompt.setFixedHeight(80)
        lay.addWidget(self.prompt)
        self.go = W.button("Generate", self.generate, "media-playback-start")
        self.setup_btn = W.button("Open Setup", lambda: self.ctx.go("setup"), "system-software-update")
        self.setup_btn.setVisible(False)
        self.save_btn = W.button("Save all…", self.save_all, "document-save")
        self.save_btn.setEnabled(False)
        self.status = W.dim_label("")
        lay.addLayout(W.hbox(self.go, self.save_btn, self.setup_btn, self.status))
        self.slot.currentIndexChanged.connect(lambda _i: self.check_server())
        from PyQt6.QtWidgets import QScrollArea
        area = QScrollArea()
        area.setWidgetResizable(True)
        self.gallery = QWidget()
        self.grid = QHBoxLayout(self.gallery)
        area.setWidget(self.gallery)
        lay.addWidget(area, 1)
        self.images = []
        self.note = W.dim_label("")
        lay.addWidget(self.note)

    def fill_slots(self):
        names = [s["slot"] for s in self.ctx.store.slots() if not s.get("empty") and s.get("kind") == "image"]
        if names != [self.slot.itemText(i) for i in range(self.slot.count())]:
            self.slot.clear()
            self.slot.addItems(names)
        self.go.setEnabled(bool(names))
        self.note.setText("" if names else "No image slot yet. On the Slots page: Add slot… → Image generation, "
                                           "pick sd-turbo or sdxl-turbo, download it; then Setup → build "
                                           "stable-diffusion.cpp (halo setup --sd-only).")
        self.check_server()

    def missing_server(self):
        slot = self.slot.currentText()
        s = next((x for x in self.ctx.store.slots() if x["slot"] == slot), {})
        return s.get("server_missing")

    def check_server(self):
        """Say up front when stable-diffusion.cpp is not built, instead of failing on Generate."""
        missing = self.missing_server()
        self.setup_btn.setVisible(bool(missing))
        if missing:
            self.go.setEnabled(False)
            self.status.setText("Image generation needs stable-diffusion.cpp, which is not built yet. Open Setup, "
                                "tick stable-diffusion.cpp and press 'Build only the checked extras' "
                                "(or run: halo setup --sd-only). It takes a few minutes.")
        elif self.slot.count():
            self.go.setEnabled(True)
            if self.status.text().startswith("Image generation needs"):
                self.status.setText("")

    def generate(self):
        prompt = self.prompt.toPlainText().strip()
        slot = self.slot.currentText()
        if not prompt or not slot:
            return
        if self.missing_server():
            self.check_server()
            return
        self.go.setEnabled(False)
        self.status.setText("Generating… (the first image also loads the model)")
        started = time.time()
        body = {"model": slot, "prompt": prompt, "n": self.count.value(), "size": self.size_box.currentText(),
                "response_format": "b64_json"}

        def done(d):
            self.go.setEnabled(True)
            if not isinstance(d, dict) or d.get("error"):
                err = d.get("error") if isinstance(d, dict) else d
                self.status.setText("error: %s" % (err.get("message") if isinstance(err, dict) else err))
                return
            self.show_images([x.get("b64_json") for x in d.get("data") or [] if x.get("b64_json")])
            self.status.setText("%d image(s) in %.1fs" % (len(self.images), time.time() - started))

        def failed(e):
            self.go.setEnabled(True)
            self.status.setText("error: %s" % e)

        self.ctx.router.post("/v1/images/generations", body, done, failed, timeout=900000)

    def show_images(self, b64s):
        import base64

        from PyQt6.QtGui import QPixmap
        from PyQt6.QtWidgets import QLabel
        while self.grid.count():
            w = self.grid.takeAt(0).widget()
            if w:
                w.deleteLater()
        self.images = []
        for b in b64s:
            data = base64.b64decode(b)
            pm = QPixmap()
            pm.loadFromData(data)
            label = QLabel()
            label.setPixmap(pm.scaled(384, 384, Qt.AspectRatioMode.KeepAspectRatio,
                                      Qt.TransformationMode.SmoothTransformation))
            self.grid.addWidget(label)
            self.images.append(data)
        self.grid.addStretch(1)
        self.save_btn.setEnabled(bool(self.images))

    def save_all(self):
        from PyQt6.QtWidgets import QFileDialog
        d = QFileDialog.getExistingDirectory(self, "Save images to")
        if not d:
            return
        stamp = time.strftime("%Y%m%d-%H%M%S")
        for i, data in enumerate(self.images):
            with open(os.path.join(d, "halo-%s-%d.png" % (stamp, i + 1)), "wb") as fh:
                fh.write(data)
        self.status.setText("saved %d image(s) to %s" % (len(self.images), d))


class ChatPage(Page):
    id = "chat"
    title = "Chat"
    icon = "dialog-messages"

    def __init__(self, ctx):
        super().__init__(ctx)
        self.note = W.dim_label("")
        self.add(self.note)
        self.tabs = QTabWidget()
        self.chat = ChatTab(self)
        self.compare = CompareTab(self)
        self.tabs.addTab(self.chat, "Chat")
        self.tabs.addTab(self.compare, "Compare slots")
        self.images = ImagesTab(self)
        self.tabs.addTab(self.images, "Images")
        self.add(self.tabs, 1)
        ctx.store.state_changed.connect(lambda _s: self.refresh())

    def refresh(self):
        if not self.ctx.store.active:
            self.note.setText("The router is not running. Start it on the Dashboard; the first message then loads "
                              "the model.")
        else:
            self.note.setText("Answers stream from %s." % ((self.ctx.store.state or {}).get("service") or {}).get(
                "url", ""))
        self.chat.fill_slots()
        self.compare.fill_slots()
        self.images.fill_slots()

    def on_show(self, slot=None):
        self.refresh()
        if slot:
            self.tabs.setCurrentIndex(0)
            self.chat.fill_slots(slot)
