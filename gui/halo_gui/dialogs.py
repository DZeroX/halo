"""Dialogs for slot-level settings: speculative decoding, server flags,
quant comparison, adding a slot."""

from PyQt6.QtWidgets import (
    QComboBox,
    QDialogButtonBox,
    QFormLayout,
    QLabel,
    QLineEdit,
    QSpinBox,
    QVBoxLayout,
)

from . import widgets as W
from .core import core

SPEC_LABELS = {
    "auto": "Automatic: MTP when the model ships MTP layers",
    "mtp": "MTP: the model's own draft layers",
    "ngram-mod": "n-gram: reuse text already in the context (no extra memory)",
    "ngram-cache": "n-gram cache",
    "ngram-simple": "n-gram, simple",
    "ngram-map-k": "n-gram, key map",
    "none": "Off",
}


def spec_modes():
    """(mode, label) for every mode halo models spec takes, from halo's own
    list so the two cannot drift; draft models are listed separately."""
    c = core()
    modes = [m for m in c[1].SPEC_MODES if not m.startswith("draft:")] if c else list(SPEC_LABELS)
    return [(m, SPEC_LABELS.get(m, m)) for m in sorted(modes, key=lambda m: m == "none")]  # Off last


class SpecDialog(W.Dialog):
    """halo models spec <slot> <mode>"""

    def __init__(self, slot, current, models, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Speculative decoding: %s" % slot)
        lay = QVBoxLayout(self)
        lay.addWidget(W.dim_label(
            "A cheap guess of the next tokens that the model then checks in one pass: faster decoding with the "
            "same output. A draft model must share the main model's tokenizer."))
        self.mode = QComboBox()
        for value, label in spec_modes():
            self.mode.addItem(label, value)
        for m in models:
            self.mode.addItem("Draft model: %s" % m["id"], "draft:" + m["id"])
        # A draft chosen on the command line may not be filed as a draft;
        # keep it, so OK does not silently switch to auto.
        if current and self.mode.findData(current) < 0:
            self.mode.addItem("Current: %s" % current, current)
        i = self.mode.findData(current or "auto")
        self.mode.setCurrentIndex(max(i, 0))
        lay.addWidget(self.mode)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        lay.addWidget(buttons)

    def value(self):
        return self.mode.currentData()


class FlagsDialog(W.Dialog):
    """halo models flags <id> --set ... --unset ..."""

    CACHE = ["", "f16", "q8_0", "q5_1", "q5_0", "q4_1", "q4_0", "iq4_nl", "bf16", "f32"]

    def __init__(self, model_id, current, parent=None, effective=None):
        super().__init__(parent)
        self.setWindowTitle("Server flags: %s" % model_id)
        self.current = {k: str(v) for k, v in (current or {}).items()}
        form = QFormLayout(self)
        form.addRow(W.dim_label("Per-model llama-server settings. Empty means halo's default. "
                                "A q8_0 KV cache halves its memory and decodes faster at long context."))
        self.ctx = self._spin(0, 1048576, 1024, "default (from Settings)")
        self.ubatch = self._spin(0, 16384, 128, "default")
        self.parallel = self._spin(0, 32, 1, "default (1)")
        self.threads = self._spin(0, 256, 1, "default")
        self.ck = QComboBox()
        self.cv = QComboBox()
        for box in (self.ck, self.cv):
            for c in self.CACHE:
                box.addItem(c or "default", c)
        # Name what "default" means for this model: the catalog may ship one
        # (qwen3.6-35b runs q8_0), so a fixed "f16" label would mislead.
        eff = effective or {}
        for box, k in ((self.ck, "k"), (self.cv, "v")):
            if not self.current.get("cache_type_" + k):
                box.setItemText(0, "default (%s)" % (eff.get(k) or "f16"))
        self.extra = QLineEdit()
        self.extra.setPlaceholderText("e.g. --no-warmup --top-k 20")
        for key, w in (("ctx", self.ctx), ("ubatch", self.ubatch), ("parallel", self.parallel),
                       ("threads", self.threads)):
            w.setValue(int(self.current.get(key) or 0))
        self.ck.setCurrentIndex(max(0, self.ck.findData(self.current.get("cache_type_k", ""))))
        self.cv.setCurrentIndex(max(0, self.cv.findData(self.current.get("cache_type_v", ""))))
        self.extra.setText(self.current.get("extra", ""))
        form.addRow("Context (tokens)", self.ctx)
        form.addRow("Micro-batch", self.ubatch)
        form.addRow("Parallel slots", self.parallel)
        form.addRow("CPU threads", self.threads)
        form.addRow("KV cache type, K", self.ck)
        form.addRow("KV cache type, V", self.cv)
        form.addRow("Extra flags", self.extra)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)

    def _spin(self, lo, hi, step, special):
        s = QSpinBox()
        s.setRange(lo, hi)
        s.setSingleStep(step)
        s.setSpecialValueText(special)
        return s

    def args(self):
        """CLI arguments for the changes, or [] if nothing changed."""
        want = {
            "ctx": str(self.ctx.value() or ""), "ubatch": str(self.ubatch.value() or ""),
            "parallel": str(self.parallel.value() or ""), "threads": str(self.threads.value() or ""),
            "cache_type_k": self.ck.currentData() or "", "cache_type_v": self.cv.currentData() or "",
            "extra": self.extra.text().strip(),
        }
        args = []
        for k, v in want.items():
            old = self.current.get(k, "")
            if v == old:
                continue
            args += ["--set", "%s=%s" % (k, v)] if v else ["--unset", k]
        return args


class QuantsDialog(W.Dialog):
    """halo models quants <slot>, with a button to pin one."""

    def __init__(self, ctx, slot, parent=None):
        super().__init__(parent)
        self.ctx = ctx
        self.slot = slot
        self.setWindowTitle("Quants for %s" % slot)
        self.resize(760, 520)
        lay = QVBoxLayout(self)
        self.info = W.dim_label("Asking the Hub…")
        lay.addWidget(self.info)
        self.table = W.table(["Quant", "Size", "Fits", "Decode", ""], stretch_col=4)
        lay.addWidget(self.table, 1)
        lay.addWidget(W.dim_label("Decode speed scales with bytes read per token. Numbers with ~ are estimates "
                                  "from the measured speed of the current quant; plain numbers are from your "
                                  "benchmarks. Higher bit quants keep more quality."))
        self.pin = W.button("Pin selected quant", self.pin_selected, "object-locked")
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        lay.addLayout(W.hbox(self.pin, None))
        lay.addWidget(buttons)
        self.rows = []
        ctx.cli.read(["models", "quants", slot], self.render, self.failed)

    def failed(self, job):
        from PyQt6 import sip
        if sip.isdeleted(self):
            return               # closed before the Hub answered
        self.info.setText(job.error_text())

    def render(self, d):
        from PyQt6 import sip
        if sip.isdeleted(self):
            return               # closed before the Hub answered
        self.rows = d.get("quants") or []
        self.info.setText("%s · budget %s GiB" % (d.get("repo"), d.get("budget_gib")))
        rows = []
        for q in self.rows:
            speed = "%s t/s" % q["measured_ts"] if q.get("measured_ts") else (
                "~%s t/s" % q["est_ts"] if q.get("est_ts") else "–")
            rows.append([
                W.cell(q["name"]), W.cell(W.human_bytes(q["bytes"]), align="right"),
                W.cell({True: "yes", False: "no"}.get(q.get("fits"), "–"),
                       color=W.GREEN if q.get("fits") else W.GREY),
                W.cell(speed, align="right"),
                W.cell("current" if q.get("current") else "", color=W.BLUE),
            ])
        W.fill_table(self.table, rows)

    def pin_selected(self):
        r = self.table.currentRow()
        if not (0 <= r < len(self.rows)):
            return
        q = self.rows[r]["name"]
        self.ctx.run(["config", "--set", "HALO_QUANT_%s=%s" % (self.slot, q)], "Pin %s to %s" % (self.slot, q))
        self.ctx.run(["models", "refresh", self.slot], "Resolve quant for %s" % self.slot)
        if W.confirm(self, "Download", "Download %s for %s now?" % (q, self.slot), danger=False, ok_text="Download"):
            self.ctx.run(["models", "pull", self.slot], "Download %s" % self.slot)
        self.accept()


class AddSlotDialog(W.Dialog):
    """halo slots add <name> --kind K --group G --purpose P"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Add a slot")
        form = QFormLayout(self)
        form.addRow(W.dim_label("A slot is an API model name. Embedding, rerank and speech slots stay loaded "
                                "beside your chat models; speech needs whisper.cpp (Setup page)."))
        self.name = QLineEdit()
        self.name.setPlaceholderText("e.g. embed")
        self.kind = QComboBox()
        for k, label in (("chat", "Chat"), ("embedding", "Embeddings"), ("rerank", "Rerank"),
                         ("stt", "Speech to text"), ("image", "Image generation"), ("video", "Video generation")):
            self.kind.addItem(label, k)
        self.group = QComboBox()
        for g, label in (("", "automatic"), ("heavy", "heavy (one at a time)"), ("fast", "fast"),
                         ("aux", "aux (always alongside)")):
            self.group.addItem(label, g)
        self.purpose = QLineEdit()
        form.addRow("Name", self.name)
        form.addRow("Kind", self.kind)
        form.addRow("Group", self.group)
        form.addRow("Purpose", self.purpose)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)

    def args(self):
        a = ["slots", "add", self.name.text().strip(), "--kind", self.kind.currentData()]
        if self.group.currentData():
            a += ["--group", self.group.currentData()]
        if self.purpose.text().strip():
            a += ["--purpose", self.purpose.text().strip()]
        return a


class TextInputDialog(W.Dialog):
    def __init__(self, title, label, placeholder="", parent=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        form = QFormLayout(self)
        self.edit = QLineEdit()
        self.edit.setPlaceholderText(placeholder)
        form.addRow(QLabel(label), self.edit)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)

    def text(self):
        return self.edit.text().strip()
