import html
import os

from PyQt6.QtCore import QUrl
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import QApplication, QComboBox, QLabel, QPlainTextEdit

from .. import widgets as W
from . import Page


class IntegrationsPage(Page):
    """Client configuration: what to put where, and a button that does it."""

    id = "integrations"
    title = "Integrations"
    icon = "network-connect"

    # (label, halo export target)
    TARGETS = [
        ("Pi", "pi"),
        ("OpenCode", "opencode"),
        ("Aider", "aider"),
        ("Continue (VS Code, JetBrains)", "continue"),
        ("Open WebUI", "openwebui"),
        ("LiteLLM proxy", "litellm"),
        ("Codex CLI", "codex"),
        ("Qwen Code", "qwen-code"),
        ("Claude Code (Anthropic API)", "claude-code"),
        ("Shell environment: fish", "fish"),
        ("Shell environment: bash / zsh", "env"),
        ("MCP server (Claude Code and others)", "mcp"),
    ]

    def __init__(self, ctx):
        super().__init__(ctx)
        self.endpoint = W.dim_label("")
        self.add(self.endpoint)
        self.target = QComboBox()
        for label, t in self.TARGETS:
            self.target.addItem(label, t)
        self.target.currentIndexChanged.connect(self.load)
        self.add(W.hbox(W.dim_label("Client", wrap=False), self.target, None))

        where = W.Card("Where this goes")
        self.dest = QLabel()
        self.dest.setWordWrap(True)
        where.add(self.dest)
        self.steps = QLabel()
        self.steps.setWordWrap(True)
        where.add(self.steps)
        self.apply_btn = W.button("Apply", self.apply, "dialog-ok-apply", variant="primary")
        self.open_btn = W.button("Open folder", self.open_folder, "folder-open")
        self.copy_btn = W.button("Copy", self.copy, "edit-copy")
        self.save_btn = W.button("Save as…", self.save, "document-save-as")
        where.add(W.hbox(self.apply_btn, self.copy_btn, self.save_btn, self.open_btn))
        self.add(where)

        self.text = QPlainTextEdit()
        self.text.setReadOnly(True)
        self.text.setFont(W.mono_font())
        self.add(self.text, 1)
        self.hint = W.dim_label("")
        self.add(self.hint)
        self.doc = {}
        ctx.store.state_changed.connect(self.on_state)

    def on_state(self, st):
        svc = st.get("service") or {}
        names = ", ".join(s["slot"] for s in st.get("slots") or [] if not s.get("empty"))
        self.endpoint.setText("Endpoint: %s (OpenAI-compatible). Model names are the slot names: %s." % (
            svc.get("url"), names or "none selected"))

    def on_show(self):
        self.load()

    def current(self):
        return self.target.currentData() or self.TARGETS[0][1]

    def load(self):
        # Reads finish out of order: a reload after Apply can land after the
        # user has already switched target. Only the newest request may paint.
        self._load_seq = getattr(self, "_load_seq", 0) + 1
        seq = self._load_seq
        # Until the new target's export arrives, nothing on the page may act
        # on the previous one: Apply would confirm one client's change and run
        # another's, and Copy/Save would hand out the wrong text.
        self.doc = {}
        self.text.setPlainText("")
        for b in (self.apply_btn, self.copy_btn, self.save_btn, self.open_btn):
            b.setEnabled(False)

        def done(doc):
            if seq != self._load_seq:
                return
            self.doc = doc
            self.text.setPlainText(doc.get("content") or "")
            self.hint.setText(doc.get("hint") or "")
            if doc.get("file"):
                state = ("<span style='color:%s'>exists</span>" % W.tone("orange") if doc.get("exists")
                         else "<span style='color:gray'>does not exist yet</span>")
                self.dest.setText("<b>%s</b> &nbsp; %s" % (html.escape(doc["file"]), state))
            else:
                self.dest.setText("<b>Command:</b> <code>%s</code>" % html.escape(doc.get("command") or ""))
            self.steps.setText("<ol style='margin-left:-20px'>%s</ol>" % "".join(
                "<li>%s</li>" % html.escape(s) for s in doc.get("steps") or []))
            apply = doc.get("apply")
            self.apply_btn.setEnabled(bool(apply))
            self.apply_btn.setText(apply or "Apply")
            self.apply_btn.setToolTip("" if apply else "That file already exists and is YAML, TOML or plain text; halo "
                                                       "will not rewrite it. Add the lines below to it yourself.")
            self.open_btn.setEnabled(bool(doc.get("path")))
            self.copy_btn.setEnabled(True)
            self.save_btn.setEnabled(True)

        def failed(job):
            if seq != self._load_seq:
                return
            self.doc = {}
            self.text.setPlainText("")
            self.dest.setText("")
            self.steps.setText("")
            self.apply_btn.setEnabled(False)
            self.hint.setText(job.error_text())

        self.ctx.cli.read(["export", self.current()], done, failed)

    def apply(self):
        d = self.doc
        if not d.get("apply"):
            return
        detail = "\n".join(d.get("steps") or [])
        if d.get("exists") and d.get("mode") != "command":
            detail += "\n\nA copy of the current file is kept beside it (.halo-backup-<date>)."
        if not W.confirm(self, "Apply", d["apply"] + "?", details=detail, danger=False, ok_text="Apply"):
            return

        def done(job):
            if job.rc != 0:
                W.job_error(self, job, title="Apply")
            else:
                msgs = [e.get("msg") for e in job.events if e.get("ev") in ("ok", "note")]
                W.info(self, "Applied", "\n".join(m for m in msgs if m))
            self.load()

        # The target the confirmed text describes, not whatever is selected now.
        self.ctx.run(["export", d.get("target") or self.current(), "--write", "--yes"], "Apply %s config" % self.target.currentText(),
                     on_done=done)

    def copy(self):
        QApplication.clipboard().setText(self.text.toPlainText())

    def save(self):
        name = os.path.basename(self.doc.get("path") or "halo-%s.txt" % self.current())
        W.save_text(self, self.text.toPlainText(), name)

    def open_folder(self):
        path = self.doc.get("path")
        if path:
            folder = os.path.dirname(path)
            os.makedirs(folder, exist_ok=True)
            QDesktopServices.openUrl(QUrl.fromLocalFile(folder))
