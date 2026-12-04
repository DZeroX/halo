"""The Chat tab: one conversation with a slot, streamed and saved."""

import json
import os
import re
import time

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QTextCursor
from PyQt6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QSplitter,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from ... import paths
from ... import widgets as W
from .common import (
    Sampling,
    Stream,
    cached_message_html,
    message_html,
    render_delay,
    stats_line,
    target_for,
)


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
        from ...theme import THEME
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
        s = self.ctx.store.slot(slot)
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
