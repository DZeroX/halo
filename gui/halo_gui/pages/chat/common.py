"""The chat stream and the pieces the Chat, Compare and generation tabs share."""

import functools
import html
import json
import time

from PyQt6.QtCore import QByteArray, QObject, pyqtSignal
from PyQt6.QtNetwork import QNetworkReply, QNetworkRequest
from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QGroupBox,
    QPlainTextEdit,
    QSpinBox,
)

from ... import widgets as W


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
            from ...router import error_reason
            msg = error_reason(self.err_body + bytes(self.reply.readAll()))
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
    s = store.slot(slot)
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
