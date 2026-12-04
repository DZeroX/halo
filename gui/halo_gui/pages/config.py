import os
import re

from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QGridLayout,
    QLabel,
    QPlainTextEdit,
    QScrollArea,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from .. import widgets as W
from ..core import core
from . import Page


def _envfile():
    """halo's own KEY=VALUE reader (export, quotes, comments), so the editor
    reads config.env exactly as halo does."""
    if core() is None:
        return None
    try:
        from halo import envfile
        return envfile
    except Exception:
        return None


def _assignment(line):
    """(key, value) for one config.env line, or None when it is not one."""
    ef = _envfile()
    if ef is not None:
        m = ef.ASSIGN.match(line)
        return (m.group(1), ef._value(m.group(2))) if m else None
    m = re.match(r'^\s*([A-Za-z_][A-Za-z0-9_]*)=(.*)$', line)
    return (m.group(1), m.group(2).strip().strip('"')) if m else None

GROUP_TITLES = {
    "context": "Context", "server": "llama-server", "service": "Service", "models": "Models and quants",
    "system": "System", "bench": "Benchmarks", "guard": "Guard (thermal and battery)",
    "studio": "Image and video studio (SwarmUI)",
}
SOURCE_COLOR = {"file": W.BLUE, "env": W.PURPLE, "default": W.GREY}


class Field:
    """One setting's editor."""

    def __init__(self, s):
        self.s = s
        self.key = s["key"]
        t = s["type"]
        if t == "bool":
            self.w = QCheckBox()
        else:
            self.w = QComboBox()
            self.w.setEditable(not t.startswith("enum:"))
            self.w.setMinimumWidth(220)
            seen = set()
            for p in s.get("presets") or []:
                self.w.addItem("%s — %s" % (p["value"] or "(empty)", p["label"]) if p["label"] else p["value"],
                               p["value"])
                seen.add(p["value"])
            if t.startswith("enum:"):
                for v in t[5:].split("|"):
                    if v not in seen:
                        self.w.addItem(v, v)
            if self.w.isEditable():
                self.w.lineEdit().setPlaceholderText("default: %s" % (s.get("default") or "unset"))
        self.load(s)

    def load(self, s):
        """Show the setting's current value and take it as the unchanged state."""
        self.s = s
        if isinstance(self.w, QCheckBox):
            self.w.setChecked((s.get("value") or s.get("default") or "0") == "1")
        else:
            self.set_text(s.get("value") or "")
        self.original = self.value()

    def set_text(self, v):
        i = self.w.findData(v)
        if i >= 0:
            self.w.setCurrentIndex(i)
            if self.w.isEditable():
                self.w.setEditText(v)
        elif self.w.isEditable():
            self.w.setEditText(v)

    def value(self):
        if isinstance(self.w, QCheckBox):
            return "1" if self.w.isChecked() else "0"
        if self.w.isEditable():
            text = self.w.currentText().strip()
            data = self.w.currentData()
            # A preset's label is shown; its value is what gets written.
            if data is not None and self.w.itemText(self.w.currentIndex()) == text:
                return data
            return text.split(" — ")[0].strip() if " — " in text else text
        return self.w.currentData() or ""

    def changed(self):
        return self.value() != self.original


class ConfigPage(Page):
    id = "config"
    title = "Settings"
    icon = "configure"

    def __init__(self, ctx):
        super().__init__(ctx)
        self.info = W.dim_label("")
        self.add(self.info)
        self.add(W.hbox(
            W.button("Apply changes", self.apply, "dialog-ok-apply", variant="primary"),
            W.button("Discard", lambda: self.rebuild(force=True), "edit-undo"),
            W.button("Restart router", lambda: ctx.run(["restart"], "Restart the router"), "view-refresh"),
            None,
            W.button("Re-resolve quants", lambda: ctx.run(["models", "refresh"], "Resolve quants"),
                     "view-refresh", "Changed the budget or ceiling? Ask the Hub again (halo models refresh)")))
        self.tabs = QTabWidget()
        self.form_host = QScrollArea()
        self.form_host.setWidgetResizable(True)
        self.tabs.addTab(self.form_host, "Settings")

        raw = QWidget()
        rl = QVBoxLayout(raw)
        rl.setContentsMargins(0, 8, 0, 0)
        rl.addWidget(W.dim_label("config.env as text. Saving checks every value with halo, exactly like "
                                 "'halo config --set', and writes nothing if one is invalid."))
        self.raw = QPlainTextEdit()
        self.raw.setFont(W.mono_font())
        rl.addWidget(self.raw, 1)
        rl.addLayout(W.hbox(W.button("Save", self.save_raw, "document-save"),
                            W.button("Reload", self.load_raw, "view-refresh")))
        self.tabs.addTab(raw, "config.env")
        self.add(self.tabs, 1)
        self.fields = {}
        self.badges = {}
        self.resets = {}
        self._fp = None
        ctx.store.config_changed.connect(lambda _c: self.rebuild())

    def on_show(self):
        self.ctx.store.refresh_config()
        self.load_raw()

    def dirty(self):
        return any(f.changed() for f in self.fields.values())

    @staticmethod
    def fingerprint(cfg):
        import json
        return json.dumps([cfg.get("settings"), cfg.get("gtt_gib"), cfg.get("quant_budget_gib"), cfg.get("file")],
                          sort_keys=True, default=str)

    def rebuild(self, force=False):
        cfg = self.ctx.store.config or {}
        fp = self.fingerprint(cfg)
        if not force and fp == self._fp:
            # Nothing changed: keep the form (its scroll position, an open
            # drop-down) as it is.
            return
        if self.dirty() and not force:
            # Do not throw away edits in progress: refresh the badges, and
            # the fields you have not touched, in place.
            for s in cfg.get("settings") or []:
                k = s["key"]
                if k in self.badges:
                    self.badges[k].set(s.get("source"), SOURCE_COLOR.get(s.get("source"), W.GREY))
                if k in self.resets:
                    self.resets[k].setEnabled(s.get("source") == "file")
                f = self.fields.get(k)
                if f is not None and not f.changed() and f.s.get("value") != s.get("value"):
                    f.load(s)
            return
        self._fp = fp
        bar = self.form_host.verticalScrollBar()
        scroll = bar.value()
        self.info.setText("Detected GTT: %s GiB · quant budget %s GiB · file %s. Changes to context, threads or "
                          "flags apply at the next router restart." % (
                              cfg.get("gtt_gib"), cfg.get("quant_budget_gib"), cfg.get("file")))
        host = QWidget()
        outer = QVBoxLayout(host)
        self.fields, self.badges, self.resets = {}, {}, {}
        groups = {}
        for s in cfg.get("settings") or []:
            groups.setdefault(s.get("group") or "other", []).append(s)
        for g, items in groups.items():
            card = W.Card(GROUP_TITLES.get(g, g.title()))
            grid = QGridLayout()
            grid.setColumnStretch(2, 1)
            for r, s in enumerate(items):
                f = Field(s)
                self.fields[s["key"]] = f
                name = QLabel("<b>%s</b>" % s["key"])
                name.setToolTip(s.get("description"))
                grid.addWidget(name, 2 * r, 0)
                grid.addWidget(f.w, 2 * r, 1)
                badge = W.Badge(s.get("source"), SOURCE_COLOR.get(s.get("source"), W.GREY))
                badge.setToolTip({"file": "set in config.env", "env": "set in the environment halo started with",
                                  "default": "built-in default: %s" % s.get("default")}.get(s.get("source"), ""))
                self.badges[s["key"]] = badge
                reset = W.button("Reset", lambda _=False, k=s["key"]: self.reset(k), "edit-undo",
                                 "Remove from config.env (halo config --unset)")
                reset.setEnabled(s.get("source") == "file")
                self.resets[s["key"]] = reset
                grid.addLayout(W.hbox(badge, reset), 2 * r, 2)
                desc = W.dim_label(s.get("description") or "")
                grid.addWidget(desc, 2 * r + 1, 0, 1, 3)
            card.add(grid)
            outer.addWidget(card)
        outer.addStretch(1)
        self.form_host.setWidget(host)
        if scroll:
            # Stay where you were: lay the new form out, then scroll back.
            host.adjustSize()
            bar.setValue(scroll)

    def apply(self):
        changed = [f for f in self.fields.values() if f.changed()]
        if not changed:
            W.info(self, "Settings", "Nothing changed.")
            return
        args = ["config"]
        for f in changed:
            args += ["--set", "%s=%s" % (f.key, f.value())]
        self.ctx.run(args, "Change %s" % ", ".join(f.key for f in changed),
                     on_done=lambda job: self.after(job))

    @staticmethod
    def job_keys(args):
        """The settings a `halo config` command sets or unsets."""
        keys, args = set(), list(args)
        for i, a in enumerate(args[:-1]):
            if a == "--set":
                keys.add(args[i + 1].split("=", 1)[0])
            elif a == "--unset":
                keys.add(args[i + 1])
        return keys

    def after(self, job):
        if job.rc == 0:
            # Only what this command wrote is saved; edits to other settings
            # stay pending (and the form keeps them across the refresh).
            for k in self.job_keys(job.args):
                f = self.fields.get(k)
                if f is not None:
                    f.original = f.value()
            self.ctx.store.refresh_config()
            self.load_raw()
        else:
            W.job_error(self, job, "halo config failed", title="Settings")

    def reset(self, key):
        self.ctx.run(["config", "--unset", key], "Reset %s" % key, on_done=lambda job: self.after(job))

    # -- raw file ------------------------------------------------------------
    def path(self):
        from .. import paths
        return (self.ctx.store.config or {}).get("file") or os.path.join(paths.config_dir(), "config.env")

    def load_raw(self):
        try:
            with open(self.path(), encoding="utf-8") as fh:
                self.raw.setPlainText(fh.read())
        except OSError:
            self.raw.setPlainText("# halo configuration (no file yet)\n")

    # Per-slot settings stay valid after their slot is removed (halo accepts
    # and can unset them), but no longer appear in the settings list.
    PER_SLOT = re.compile(r'^HALO_(QUANT|THINK)_[a-z][a-z0-9_]*$')

    def file_values(self):
        try:
            with open(self.path(), encoding="utf-8") as fh:
                text = fh.read()
        except OSError:
            return {}
        pairs = (_assignment(line) for line in text.splitlines() if not line.lstrip().startswith("#"))
        return dict(p for p in pairs if p)

    def save_raw(self):
        known = set(self.fields)
        want, bad = {}, []
        for n, line in enumerate(self.raw.toPlainText().splitlines(), 1):
            s = line.strip()
            if not s or s.startswith("#"):
                continue
            pair = _assignment(s)
            if not pair:
                bad.append("line %d: %s" % (n, s))
                continue
            key, value = pair
            if key not in known and not self.PER_SLOT.match(key):
                bad.append("line %d: unknown setting %s" % (n, key))
                continue
            want[key] = value
        if bad:
            W.error(self, "config.env", "Not saved:\n\n" + "\n".join(bad))
            return
        cfg = {s["key"]: s for s in (self.ctx.store.config or {}).get("settings") or []}
        on_disk = self.file_values()
        sets, unsets = [], []
        for key, value in want.items():
            if key not in cfg and on_disk.get(key) == value:
                continue
            if key in cfg and cfg[key].get("source") == "file" and cfg[key].get("value") == value:
                continue
            sets.append("%s=%s" % (key, value))
        for key, s in cfg.items():
            if s.get("source") == "file" and key not in want:
                unsets.append(key)
        for key in sorted(set(on_disk) - set(cfg) - set(want)):
            if self.PER_SLOT.match(key):
                unsets.append(key)
        if not sets and not unsets:
            W.info(self, "config.env", "Nothing changed.")
            return
        if unsets:
            # A line missing from the text removes that setting: say so first.
            text = "Remove %d setting(s) from config.env (back to their defaults)?\n\n%s" % (
                len(unsets), "\n".join("• " + k for k in unsets))
            if sets:
                text += "\n\nAnd set:\n\n%s" % "\n".join("• " + kv for kv in sets)
            if not W.confirm(self, "Save config.env", text, ok_text="Save"):
                return
        args = ["config"]
        for kv in sets:
            args += ["--set", kv]
        for k in unsets:
            args += ["--unset", k]
        self.ctx.run(args, "Save config.env", on_done=lambda job: self.after(job))
