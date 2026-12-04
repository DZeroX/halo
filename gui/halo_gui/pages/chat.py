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
from PyQt6.QtGui import QTextCursor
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
        self.err_body = b""

    def start(self):
        req = self.router.request("/v1/chat/completions", timeout=0)
        req.setHeader(QNetworkRequest.KnownHeaders.ContentTypeHeader, "application/json")
        self.reply = self.router.net.post(req, QByteArray(json.dumps(self.body).encode()))
        self.reply.readyRead.connect(self._read)
        self.reply.finished.connect(self._finished)

    def stop(self):
        if self.reply is not None:
            self.reply.abort()

    def _http_status(self):
        status = self.reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute) if self.reply else None
        try:
            return int(status or 0)
        except (TypeError, ValueError):
            return 0

    def _read(self):
        if self._http_status() >= 400:
            # An error page, not a stream: keep it whole for _finished, which
            # shows the server's reason ("context size exceeded").
            self.err_body += bytes(self.reply.readAll())
            return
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
            # readyRead may already have taken (part of) the error body.
            body = (self.err_body + bytes(self.reply.readAll())).decode("utf-8", "replace").strip()
            msg = body
            try:
                doc = json.loads(body)
                err = doc.get("error") if isinstance(doc, dict) else None
                msg = (err.get("message") if isinstance(err, dict) else err) or body
            except ValueError:
                pass
            self.stats["error"] = str(msg)[:2000] if msg else self.reply.errorString()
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
        think = W.think_html(reasoning)
    body = W.markdown_html(content) if content else ("<i style='color:gray'>…</i>" if live else "")
    return head + think + body


@functools.lru_cache(maxsize=512)
def cached_message_html(role, content, reasoning, model, stats):
    return message_html(role, content, reasoning, model, stats)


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



def render_delay(chars):
    """Milliseconds between renders of a streaming answer. Each render turns
    the whole answer into HTML, so a long answer renders less often: 80 ms
    at first, about 280 ms at 8,000 characters, at most 500 ms."""
    return min(500, 80 + chars // 40)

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
        from ..theme import THEME
        THEME.changed.connect(self._retheme)
        self.stats = W.dim_label("")
        ml.addWidget(self.stats)
        self.input = QPlainTextEdit()
        self.input.setPlaceholderText("Message (Ctrl+Enter to send)")
        self.input.setFixedHeight(90)
        self.input.installEventFilter(self)
        ml.addWidget(self.input)
        self.send_btn = W.button("Send", self.send, "document-send", variant="primary")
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
        self.stream_slot = None      # the slot the answer in progress comes from
        self.chat_slot = None        # the slot this chat is saved with
        self._sent = None            # the question the answer in progress is for
        self._discard = False        # the chat was deleted while it streamed
        self._live_start = None      # where the streamed answer starts in the view
        self._titles = {}            # file -> ((mtime_ns, size), title)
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
            title = self._title(d, f)
            if title is None:
                continue
            item = QListWidgetItem(title)
            item.setData(Qt.ItemDataRole.UserRole, f)
            self.chats.addItem(item)
        self.chats.blockSignals(False)
        self._select_current()

    def _title(self, d, f):
        """A chat's title, parsed again only when its file changed."""
        path = os.path.join(d, f)
        try:
            st = os.stat(path)
        except OSError:
            return None
        stamp = (st.st_mtime_ns, st.st_size)
        hit = self._titles.get(f)
        if hit and hit[0] == stamp:
            return hit[1]
        try:
            with open(path, encoding="utf-8") as fh:
                doc = json.load(fh)
            title = (doc.get("title") if isinstance(doc, dict) else None) or f
        except (OSError, ValueError):
            return None
        self._titles[f] = (stamp, title)
        return title

    def _item(self, f):
        for i in range(self.chats.count()):
            if self.chats.item(i).data(Qt.ItemDataRole.UserRole) == f:
                return self.chats.item(i)
        return None

    def _select_current(self):
        """The highlight always names the chat on screen (none for a new one)."""
        self.chats.blockSignals(True)
        item = self._item(self.current_file) if self.current_file else None
        if item is not None:
            self.chats.setCurrentItem(item)
        else:
            self.chats.setCurrentRow(-1)
            self.chats.clearSelection()
        self.chats.blockSignals(False)

    def new_chat(self):
        if self.stream:
            # Stopping saves what has arrived to the chat it belongs to; only
            # then start afresh (abort may report back at once or later).
            self.stream.done.connect(lambda _st: self.new_chat())
            self.stream.stop()
            return
        self.messages = []
        self.current_file = None
        self.chat_slot = None
        self._select_current()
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
            self._select_current()
            return
        self.current_file = f
        self.messages = d.get("messages") or []
        self.chat_slot = d.get("slot")
        if d.get("slot"):
            i = self.slot.findData(d["slot"])
            if i >= 0:
                self.slot.setCurrentIndex(i)
        self._select_current()
        self.show_messages()

    def save(self):
        if not self.messages:
            return
        d = paths.chats_dir()
        os.makedirs(d, mode=0o700, exist_ok=True)
        os.chmod(d, 0o700)
        first = next((m["content"] for m in self.messages if m["role"] == "user"), "chat")
        title = re.sub(r"\s+", " ", first).strip()[:60]
        doc = {"title": title, "slot": self.chat_slot or self.slot.currentData(), "messages": self.messages}
        data = json.dumps(doc, indent=1).encode("utf-8")
        # Atomic and private from the first byte: a crash or a full disk
        # leaves the old file, never half a chat.
        tmp = os.path.join(d, ".%s-%d.tmp" % (self.current_file or "new", os.getpid()))
        try:
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            try:
                view = memoryview(data)
                while view:
                    view = view[os.write(fd, view):]
                os.fsync(fd)
            finally:
                os.close(fd)
            if self.current_file:
                os.replace(tmp, os.path.join(d, self.current_file))
            else:
                # A new name nobody has: link() refuses an existing one, so
                # two chats in one second never overwrite each other.
                stamp = time.strftime("%Y%m%d-%H%M%S")
                n = 1
                while True:
                    name = stamp + ("_%d" % n if n > 1 else "") + ".json"
                    try:
                        os.link(tmp, os.path.join(d, name))
                        break
                    except FileExistsError:
                        n += 1
                os.unlink(tmp)
                self.current_file = name
        except OSError as e:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            self.stats.setText("could not save the chat: %s" % e)
            return
        # Only this chat's line changes: no re-reading every chat.
        item = self._item(self.current_file)
        if item is None:
            item = QListWidgetItem(title)
            item.setData(Qt.ItemDataRole.UserRole, self.current_file)
            self.chats.blockSignals(True)
            self.chats.insertItem(0, item)
            self.chats.blockSignals(False)
        item.setText(title)
        try:
            st = os.stat(os.path.join(d, self.current_file))
            self._titles[self.current_file] = ((st.st_mtime_ns, st.st_size), title)
        except OSError:
            pass
        self._select_current()

    def delete_chat(self):
        item = self.chats.currentItem()
        if not item:
            return
        f = item.data(Qt.ItemDataRole.UserRole)
        if W.confirm(self, "Delete chat", "Delete '%s'?" % item.text()):
            if f == self.current_file:
                # Stop first, and without saving: a save after the delete
                # would bring the chat back.
                if self.stream:
                    self._discard = True
                    self.stream.stop()
                self.messages = []
                self.current_file = None
                self.chat_slot = None
            try:
                os.remove(os.path.join(paths.chats_dir(), f))
            except OSError:
                pass
            self._titles.pop(f, None)
            item = self._item(f)
            if item is not None:
                self.chats.blockSignals(True)
                self.chats.takeItem(self.chats.row(item))
                self.chats.blockSignals(False)
            if self.current_file is None:
                self.new_chat()
            else:
                self._select_current()

    def export(self):
        if not self.messages:
            return
        md = []
        for m in self.messages:
            reasoning = (m.get("reasoning") or "").strip() if m["role"] != "user" else ""
            think = ""
            if reasoning:
                think = "<details><summary>Thinking</summary>\n\n%s\n\n</details>\n\n" % reasoning
            md.append("## %s\n\n%s%s\n" % ("You" if m["role"] == "user" else m.get("model") or "Assistant",
                                           think, m["content"]))
        first = next((m["content"] for m in self.messages if m["role"] == "user"), "")
        name = re.sub(r"[^A-Za-z0-9]+", "-", first).strip("-")[:50].rstrip("-").lower() or "chat"
        W.save_text(self, "\n".join(md), name + ".md")

    # -- sending -------------------------------------------------------------------
    def send(self):
        text = self.input.toPlainText().strip()
        slot = self.slot.currentData()
        if not text or self.stream or not slot:
            if not slot:
                self.stats.setText("No chat model is selected and downloaded.")
            return
        self.input.clear()
        self._sent = {"role": "user", "content": text}
        self.messages.append(self._sent)
        msgs = []
        system = self.sampling.system.toPlainText().strip()
        if system:
            msgs.append({"role": "system", "content": system})
        msgs += [{"role": m["role"], "content": m["content"]} for m in self.messages]
        custom = self.sampling.mode.currentData() == "custom"
        body = self.sampling.body(target_for(self.ctx.store, slot, custom), msgs)
        self.answer, self.reasoning = "", ""
        # The answer belongs to the slot asked, whatever the combo says later.
        self.stream_slot = slot
        self.chat_slot = slot
        self._discard = False
        self.stream = Stream(self.ctx.router, body, self)
        self.stream.delta.connect(self.on_delta)
        self.stream.done.connect(self.on_done)
        self.stream.start()
        self.send_btn.setEnabled(False)
        self.stop_btn.setEnabled(True)
        self.stats.setText("Waiting for %s… (a cold model takes a while to load)" % slot)
        self.show_messages(follow=True)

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
            QTimer.singleShot(render_delay(len(self.answer) + len(self.reasoning)), self._flush)

    def _flush(self):
        self._render_queued = False
        if self.stream and self._live_start is not None:
            self._render_tail()
        else:
            self.show_messages()

    def on_done(self, st):
        sent, self._sent = self._sent, None
        self.stream = None
        self.send_btn.setEnabled(True)
        self.stop_btn.setEnabled(False)
        self.stats.setText(stats_line(st))
        if self._discard:
            # The chat was deleted while it streamed: nothing to keep.
            self._discard = False
            self.answer, self.reasoning = "", ""
            self.show_messages()
            return
        if self.answer or self.reasoning:
            self.messages.append({"role": "assistant", "content": self.answer, "reasoning": self.reasoning,
                                  "model": self.stream_slot, "stats": stats_line(st)})
        elif sent is not None and self.messages and self.messages[-1] is sent:
            # No answer at all (an error, or stopped before the first token):
            # take the question back, so the next send does not carry two
            # user turns in a row, and give its text back to edit or resend.
            self.messages.pop()
            typed = self.input.toPlainText()
            if not typed.strip():
                self.input.setPlainText(sent["content"])
            elif sent["content"] not in typed:
                self.input.setPlainText(sent["content"] + "\n\n" + typed)
        self.answer, self.reasoning = "", ""
        self.show_messages()
        self.save()

    def _live_html(self):
        return message_html("assistant", self.answer, self.reasoning, self.stream_slot or "", "", True)

    def _scroll_state(self):
        bar = self.view.verticalScrollBar()
        return bar, bar.value(), bar.value() >= bar.maximum() - 4

    def _scroll_back(self, state, follow=False):
        bar, value, at_bottom = state
        # Follow the answer only when you were already at the bottom; else
        # stay where you scrolled to.
        bar.setValue(bar.maximum() if follow or at_bottom else min(value, bar.maximum()))

    def _retheme(self):
        # Code blocks and thinking take the theme's colours; a desktop notice
        # that changes nothing here (a font, Native's palette) redraws nothing.
        if self.view.document().defaultStyleSheet() != W.rich_css():
            self.show_messages()

    def show_messages(self, live=False, follow=False):
        state = self._scroll_state()
        # Finished messages never change: render each once.
        parts = [cached_message_html(m["role"], m.get("content") or "", m.get("reasoning") or "",
                                     m.get("model") or "", m.get("stats") or "")
                 for m in self.messages]
        W.set_rich_html(self.view, "".join(parts))
        self._live_start = None
        if live or self.stream:
            # The answer being streamed goes after a mark; later updates
            # replace only what follows it, so the finished part keeps its
            # layout and your selection.
            cur = QTextCursor(self.view.document())
            cur.movePosition(QTextCursor.MoveOperation.End)
            if self.messages:
                cur.insertBlock()
            self._live_start = cur.position()
            cur.insertHtml(self._live_html())
        self._scroll_back(state, follow)

    def _render_tail(self):
        state = self._scroll_state()
        cur = QTextCursor(self.view.document())
        cur.setPosition(self._live_start)
        cur.movePosition(QTextCursor.MoveOperation.End, QTextCursor.MoveMode.KeepAnchor)
        cur.beginEditBlock()
        cur.removeSelectedText()
        cur.insertHtml(self._live_html())
        cur.endEditBlock()
        self._scroll_back(state)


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
        from ..theme import THEME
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


class GenTab(QWidget):
    """Pictures or clips through sd-server's job API behind the router
    (/upstream/<slot>/sdcpp/v1/img_gen or vid_gen, then jobs/<id>), with the
    same request building and saving as `halo image` and `halo video`."""

    KIND = "image"
    SIZES = ["1024x1024", "1344x768", "768x1344", "1152x896", "896x1152", "1536x1536", "2048x2048",
             "768x768", "512x512"]
    WHAT = "image"

    def __init__(self, page):
        super().__init__()
        self.page = page
        self.ctx = page.ctx
        self.job = None
        self.body = None
        self.cancelled = False
        self.started = 0.0
        self.timer = QTimer(self)
        self.timer.setInterval(1000)
        self.timer.timeout.connect(self.poll)
        # Keeps the job's busy marker fresh from submit to finish: the first
        # request waits for the model to load, which may take minutes, and
        # the guard treats a marker older than 30 s as stale (gen.keep_busy
        # does the same for the CLI).
        self.heartbeat = QTimer(self)
        self.heartbeat.setInterval(10000)
        self.heartbeat.timeout.connect(self.beat)
        self.polling = False         # a poll is on its way
        self.poll_seq = 0
        self.fails = 0
        self.submit_reply = None
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 8, 0, 0)
        self.slot = QComboBox()
        self.size_box = QComboBox()
        self.size_box.setEditable(True)
        self.size_box.addItems(["model default"] + self.SIZES)
        self.steps = QSpinBox()
        self.steps.setRange(0, 200)
        self.steps.setSpecialValueText("steps: model")
        self.steps.setPrefix("steps ")
        self.seed = QSpinBox()
        self.seed.setRange(-1, 2147483647)
        self.seed.setValue(-1)
        self.seed.setSpecialValueText("seed: random")
        self.seed.setPrefix("seed ")
        lay.addLayout(W.hbox(W.dim_label("Model", wrap=False), self.slot, self.size_box, self.steps, self.seed,
                             *self.extra_controls(), None))
        self.prompt = QPlainTextEdit()
        self.prompt.setPlaceholderText(self.placeholder())
        self.prompt.setFixedHeight(80)
        lay.addWidget(self.prompt)
        self.negative = QPlainTextEdit()
        self.negative.setPlaceholderText("What to avoid (optional)")
        self.negative.setFixedHeight(40)
        lay.addWidget(self.negative)
        self.input_path = ""
        self.input_btn = W.button(self.input_label(), self.pick_input, "insert-image")
        self.go = W.button("Generate", self.generate, "media-playback-start", variant="primary")
        self.stop_btn = W.button("Cancel", self.cancel, "process-stop")
        self.stop_btn.setEnabled(False)
        self.setup_btn = W.button("Open Setup", lambda: self.ctx.go("setup"), "system-software-update")
        self.setup_btn.setVisible(False)
        self.folder_btn = W.button("Open folder", self.open_folder, "folder-open")
        lay.addLayout(W.hbox(self.go, self.stop_btn, self.input_btn, self.folder_btn, self.setup_btn))
        # Progress and results get a full-width line of their own: beside the
        # buttons they wrapped into a narrow column.
        self.status = W.dim_label("")
        lay.addWidget(self.status)
        self.slot.currentIndexChanged.connect(lambda _i: self.check_server())
        self.build_output(lay)
        self.files = []
        self.note = W.dim_label("")
        lay.addWidget(self.note)

    # -- per-kind pieces ------------------------------------------------------
    def extra_controls(self):
        self.count = QSpinBox()
        self.count.setRange(1, 8)
        self.count.setPrefix("× ")
        return [self.count]

    def placeholder(self):
        return "Describe the image"

    def input_label(self):
        return "Start from picture…"

    def build_output(self, lay):
        from PyQt6.QtWidgets import QScrollArea
        area = QScrollArea()
        area.setWidgetResizable(True)
        self.gallery = QWidget()
        self.grid = QHBoxLayout(self.gallery)
        area.setWidget(self.gallery)
        lay.addWidget(area, 1)
        self.images = []

    def options(self):
        return {"n": self.count.value()}

    def show_result(self, files):
        from PyQt6.QtGui import QPixmap
        from PyQt6.QtWidgets import QLabel
        while self.grid.count():
            w = self.grid.takeAt(0).widget()
            if w:
                w.deleteLater()
        self.images = []
        for f in files:
            with open(f, "rb") as fh:
                data = fh.read()
            pm = QPixmap()
            pm.loadFromData(data)
            label = QLabel()
            label.setToolTip(f)
            label.setPixmap(pm.scaled(384, 384, Qt.AspectRatioMode.KeepAspectRatio,
                                      Qt.TransformationMode.SmoothTransformation))
            self.grid.addWidget(label)
            self.images.append(data)
        self.grid.addStretch(1)

    # -- shared ---------------------------------------------------------------
    def halo(self):
        from ..core import core
        c = core()
        if not c:
            return None, None
        from halo import gen
        return c[0].Halo({"json": True}), gen

    def fill_slots(self):
        names = [s["slot"] for s in self.ctx.store.slots() if not s.get("empty") and s.get("kind") == self.KIND]
        if names != [self.slot.itemText(i) for i in range(self.slot.count())] and not self.job:
            self.slot.clear()
            self.slot.addItems(names)
        if not self.job:
            self.go.setEnabled(bool(names))
        self.note.setText("" if names else (
            "No %s slot yet. On the Slots page: Add slot… → %s generation, pick a model (minimax-h3-image for "
            "pictures, hyperflow-h3-flash for video) and download it; then "
            "Setup → build stable-diffusion.cpp (halo setup --sd-only)." % (self.KIND, self.KIND.capitalize())))
        self.check_server()

    def slot_row(self):
        slot = self.slot.currentText()
        return next((x for x in self.ctx.store.slots() if x["slot"] == slot), {})

    def missing_server(self):
        return self.slot_row().get("server_missing")

    def check_server(self):
        """Say up front when stable-diffusion.cpp is not built, instead of failing on Generate."""
        missing = self.missing_server()
        self.setup_btn.setVisible(bool(missing))
        if missing:
            self.go.setEnabled(False)
            self.status.setText("%s generation needs stable-diffusion.cpp, which is not built yet. Open Setup, "
                                "tick stable-diffusion.cpp and press 'Build only the checked extras' "
                                "(or run: halo setup --sd-only). It takes a few minutes." % self.WHAT.capitalize())
        elif self.slot.count() and not self.job:
            self.go.setEnabled(True)
            if "needs stable-diffusion.cpp" in self.status.text():
                self.status.setText("")

    def pick_input(self):
        from PyQt6.QtWidgets import QFileDialog
        if self.input_path:
            self.input_path = ""
            self.input_btn.setText(self.input_label())
            return
        f, _ = QFileDialog.getOpenFileName(self, self.input_label().rstrip("…"), os.path.expanduser("~"),
                                           "Pictures (*.png *.jpg *.jpeg *.webp)")
        if f:
            self.input_path = f
            self.input_btn.setText("✕ " + os.path.basename(f))

    def open_folder(self):
        from PyQt6.QtCore import QUrl
        from PyQt6.QtGui import QDesktopServices
        h, gen = self.halo()
        if h:
            d = gen.output_dir(h, self.KIND)
            os.makedirs(d, exist_ok=True)
            QDesktopServices.openUrl(QUrl.fromLocalFile(d))

    def generate(self):
        prompt = self.prompt.toPlainText().strip()
        slot = self.slot.currentText()
        if not prompt or not slot or self.job:
            return
        if self.missing_server():
            self.check_server()
            return
        h, gen = self.halo()
        if not h:
            self.status.setText("error: this halo is too old for generation; update it")
            return
        opts = dict(self.options(), prompt=prompt, negative=self.negative.toPlainText().strip() or None,
                    steps=self.steps.value() or None, seed=self.seed.value() if self.seed.value() >= 0 else None)
        size = self.size_box.currentText().strip()
        if size and size != "model default":
            try:
                opts["width"], opts["height"] = gen.parse_size(size)
            except gen.GenError as e:
                self.status.setText("error: %s" % e)
                return
        if self.input_path:
            opts["image"] = self.input_path
        try:
            self.body = gen.build_body(h, slot, opts)
        except gen.GenError as e:
            self.status.setText("error: %s" % e)
            return
        self.cancelled = False
        self.job_slot = slot
        self.go.setEnabled(False)
        self.stop_btn.setEnabled(True)
        self.started = time.time()
        self.status.setText("Starting… switching to %s mode unloads the chat models first" % self.KIND)
        key = self.slot_row().get("swap_key") or slot
        self.job_key = key
        self.job_token = "gui-%d-%d" % (os.getpid(), id(self))
        gen.mark_busy(key, self.job_token)
        self.heartbeat.start()
        self.base = "/upstream/%s/sdcpp/v1" % key
        endpoint = "vid_gen" if self.KIND == "video" else "img_gen"

        def submitted(d):
            if self.job != "pending":
                return  # ended meanwhile
            jid = d.get("id") if isinstance(d, dict) else None
            # It goes into the poll and cancel URLs: only a plain id.
            plain = isinstance(jid, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,128}", jid)
            try:
                _h, gen = self.halo()
            except Exception:
                _h = gen = None
            check = getattr(gen, "valid_job_id", None)
            if gen is None:
                # halo's package did not load: stop the job the server took,
                # and finish without touching halo again.
                self.job_key = None
                if plain:
                    self.ctx.router.post("%s/jobs/%s/cancel" % (self.base, jid), {}, lambda _d: None, lambda *_a: None)
                return self.finish("error: halo could not be loaded%s" % (", so the job was cancelled" if plain else ""))
            if not (check(jid) if check else plain):
                return self.finish("cancelled" if self.cancelled else "error: the server did not return a job")
            self.job = jid
            self.fails = 0
            self.timer.start()
            if self.cancelled:
                # Cancelled while the answer was on its way: cancel the job on
                # the server; polling sees it end.
                self.cancel()

        def submit_failed(e):
            if self.job == "pending":
                self.finish("cancelled" if self.cancelled else "error: %s" % e)

        self.job = "pending"
        self.fails = 0
        self.submit_reply = self.ctx.router.post("%s/%s" % (self.base, endpoint), self.body, submitted,
                                                 submit_failed, timeout=1800000)

    # Polls in a row that may fail (router restarting, a slow answer) before
    # the job counts as lost.
    MAX_FAILS = 5

    def model_up(self, doc, states=("ready", "starting")):
        """Whether the router's /running answer has this job's model in one of
        `states`; None when the answer is not a list (the router cannot say)."""
        running = doc.get("running") if isinstance(doc, dict) else None
        if not isinstance(running, list):
            return None
        return any(isinstance(r, dict) and r.get("model") == self.job_key and r.get("state", "ready") in states
                   for r in running)

    def poll(self):
        # "saving": the finished job's files are being written off the UI thread.
        if not self.job or self.job in ("pending", "saving") or self.polling:
            return
        from halo import gen
        jid = self.job
        # One poll at a time: a finished job's answer carries the whole
        # result, which must not be fetched and parsed twice.
        self.poll_seq += 1
        seq = self.poll_seq
        self.polling = True

        def release():
            if self.poll_seq == seq:
                self.polling = False

        def failed(e):
            release()
            if self.job != jid:
                return
            self.fails += 1
            if self.fails >= self.MAX_FAILS or not self.ctx.store.active:
                self.finish("lost the job: the router stopped answering (%s)" % e)

        def check_running(doc):
            if self.job != jid:
                return release()  # a late answer about a job that has ended
            # Polling through /upstream would load the model again: after another
            # mode unloaded it, stop instead.
            if self.model_up(doc) is False:
                release()
                return self.finish("lost the job: a request for a model of another mode unloaded the %s model"
                                   % self.job_slot)
            self.ctx.router.get("%s/jobs/%s" % (self.base, jid), got, job_error, timeout=30000)

        def job_error(e):
            # 404/410: sd-server no longer has the job (restarted, or reloaded
            # between two polls). Anything else may pass; the next poll retries.
            if self.job == jid and ("HTTP 404" in str(e) or "HTTP 410" in str(e)):
                release()
                return self.finish("lost the job: the %s model was restarted while it worked" % self.job_slot)
            failed(e)

        def got(st):
            release()
            if not isinstance(st, dict) or self.job != jid or st.get("id", jid) != jid:
                return
            self.fails = 0
            s = st.get("status")
            if s == "completed":
                self.timer.stop()
                try:
                    h, _gen = self.halo()
                except Exception:
                    h = None
                if h is None:
                    return self.finish("error: halo could not be loaded to save the result")
                return self.save_result(h, gen, st)
            if s in ("failed", "cancelled"):
                self.timer.stop()
                return self.finish("%s: %s" % (s, gen.error_text(st)))
            self.status.setText("%s%s  (%.0fs)" % ("cancelling… " if self.cancelled else "",
                                                   gen.progress_text(st), time.time() - self.started))

        self.ctx.router.get("/running", check_running, failed, timeout=10000)

    def save_result(self, h, gen, st):
        """Decode and write the result on a worker thread (a clip is tens of
        megabytes of base64), then show it."""
        from ..core import run_async
        self.job = "saving"
        self.status.setText("saving…")
        body, slot = self.body, self.job_slot

        def work():
            try:
                return True, gen.save(h, slot, body, st)
            except (gen.GenError, OSError) as e:
                return False, str(e)

        def done(result):
            if self.job != "saving":
                return
            ok, value = result
            if not ok:
                return self.finish("error: %s" % value)
            self.files = value
            self.show_result(value)
            self.finish("%d file(s) in %.0fs, seed %s: %s" % (
                len(value), time.time() - self.started, body["seed"], os.path.dirname(value[0])))

        def crashed(text):
            if self.job == "saving":
                self.finish("error: %s" % (text.strip().splitlines() or ["saving failed"])[-1])

        run_async(work, done, crashed)

    def cancel(self):
        if self.job == "saving":
            return                  # finished already; only the files are being written
        self.cancelled = True
        jid = self.job
        self.status.setText("cancelling…")
        if jid == "pending":
            def drop_submit():
                reply = getattr(self, "submit_reply", None)
                try:
                    if reply is not None and reply.isRunning():
                        reply.abort()   # its error handler ends the job as cancelled
                except RuntimeError:
                    pass                # already gone; the answer handler ends it

            def decide(doc):
                if self.job != "pending":
                    return              # the id arrived meanwhile; submitted() cancels it
                # While the model still loads, llama-swap holds the request and
                # no job exists yet: dropping the request is the whole cancel.
                # Once the model is ready the request has reached sd-server,
                # which answers with the job id at once: wait for it, so
                # submitted() cancels that job instead of leaving it running.
                if not self.model_up(doc, ("ready",)):
                    drop_submit()

            self.ctx.router.get("/running", decide, lambda _e: drop_submit(), timeout=10000)
            return
        if jid:
            def maybe_cancel(doc):
                if self.job != jid:
                    return
                # Through /upstream only while the model is still there: asking an
                # unloaded one would load it again.
                if self.model_up(doc):
                    # Polling goes on and sees the job end as cancelled.
                    self.timer.start()
                    self.ctx.router.post("%s/jobs/%s/cancel" % (self.base, jid), {}, lambda _d: None,
                                         cancel_failed)
                else:
                    self.finish("cancelled (the model was already unloaded)")

            def cancel_failed(e):
                if self.job == jid:
                    self.finish("cancelled (the server did not confirm: %s)" % e)

            self.ctx.router.get("/running", maybe_cancel, cancel_failed, timeout=10000)

    def beat(self):
        if getattr(self, "job_key", None) and self.job is not None:
            from halo import gen
            gen.mark_busy(self.job_key, self.job_token)

    def finish(self, text):
        self.timer.stop()
        self.heartbeat.stop()
        self.polling = False
        self.poll_seq += 1          # late poll answers no longer count
        if getattr(self, "job_key", None):
            from halo import gen
            gen.clear_busy(self.job_key, self.job_token)
        self.job = None
        self.stop_btn.setEnabled(False)
        self.go.setEnabled(bool(self.slot.count()) and not self.missing_server())
        self.status.setText(text)


class ImagesTab(GenTab):
    """Text to image (and image to image) with the image slot."""


class VideoTab(GenTab):
    """Text or picture to video, with sound when the model makes it."""

    KIND = "video"
    WHAT = "video"
    SIZES = ["768x432", "432x768", "1024x576", "1280x720", "864x480", "640x640"]

    def extra_controls(self):
        self.seconds = QDoubleSpinBox()
        self.seconds.setRange(0, 60)
        self.seconds.setDecimals(1)
        self.seconds.setSpecialValueText("length: model")
        self.seconds.setSuffix(" s")
        self.audio = QCheckBox("Sound")
        self.audio.setChecked(True)
        return [self.seconds, self.audio]

    def placeholder(self):
        return "Describe the clip, and its sound"

    def input_label(self):
        return "Animate a picture…"

    def options(self):
        return {"seconds": self.seconds.value() or None, "audio": self.audio.isChecked()}

    def build_output(self, lay):
        self.player = None
        try:
            from PyQt6.QtMultimedia import QAudioOutput, QMediaPlayer
            from PyQt6.QtMultimediaWidgets import QVideoWidget
            self.video = QVideoWidget()
            self.video.setMinimumHeight(240)
            self.player = QMediaPlayer(self)
            self.audio_out = QAudioOutput(self)
            self.player.setAudioOutput(self.audio_out)
            self.player.setVideoOutput(self.video)
            lay.addWidget(self.video, 1)
        except ImportError:
            self.video = W.dim_label("Qt Multimedia is not installed, so clips open in your video player.")
            lay.addWidget(self.video, 1)
        self.play_btn = W.button("Play again", self.play, "media-playback-start")
        self.play_btn.setEnabled(False)
        self.open_btn = W.button("Open in player", self.open_file, "video-x-generic")
        self.open_btn.setEnabled(False)
        lay.addLayout(W.hbox(self.play_btn, self.open_btn, None))

    def show_result(self, files):
        self.play_btn.setEnabled(self.player is not None)
        self.open_btn.setEnabled(True)
        self.play()

    def play(self):
        from PyQt6.QtCore import QUrl
        if self.player is not None and self.files:
            self.player.setSource(QUrl.fromLocalFile(self.files[0]))
            self.player.play()

    def open_file(self):
        from PyQt6.QtCore import QUrl
        from PyQt6.QtGui import QDesktopServices
        if self.files:
            QDesktopServices.openUrl(QUrl.fromLocalFile(self.files[0]))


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
        self.video = VideoTab(self)
        self.tabs.addTab(self.video, "Video")
        self.mode = W.dim_label("", wrap=False)
        self.mode_btns = {m: W.button(m.capitalize(), functools.partial(self.switch_mode, m)) for m in
                          ("text", "image", "video")}
        self.add(W.hbox(W.dim_label("Mode (one at a time; switching unloads the others):", wrap=False),
                               self.mode, *self.mode_btns.values(), None))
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
        self.video.fill_slots()
        self.mode.setText("<b>%s</b>" % self.current_mode())

    def current_mode(self):
        """text, image, video or idle, from what the router has loaded."""
        running = [r.get("model") for r in ((self.ctx.store.state or {}).get("running") or {}).get("running") or []]
        modes = []
        for s in self.ctx.store.slots():
            if s.get("swap_key") in running:
                kind = s.get("kind") or "chat"
                m = kind if kind in ("image", "video") else "text" if kind == "chat" else None
                if m and m not in modes:
                    modes.append(m)
        return " + ".join(modes) if modes else ("idle" if self.ctx.store.active else "router stopped")

    def switch_mode(self, mode):
        self.ctx.run(["mode", mode], "Switch to %s mode" % mode, on_done=lambda _j: self.ctx.store.refresh())

    def on_show(self, slot=None):
        self.refresh()
        if slot:
            self.tabs.setCurrentIndex(0)
            self.chat.fill_slots(slot)
