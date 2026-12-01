import time

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QCheckBox, QComboBox, QLineEdit, QSplitter, QTabWidget, QVBoxLayout, QWidget

from .. import widgets as W
from . import Page


class BenchPage(Page):
    id = "bench"
    title = "Benchmarks"
    icon = "speedometer"

    def __init__(self, ctx):
        super().__init__(ctx)
        self.add(W.dim_label(
            "bench measures prompt processing (pp512) and decode (tg128) speed. bench-ctx measures how long a full "
            "context takes to ingest at several sizes, so you can pick a context you are willing to wait for. "
            "Both load their own copy of the model, so the slot must not be loaded in the router."))
        self.slot = QComboBox()
        self.save_pp = QCheckBox("Use the result for fill-time hints")
        self.save_pp.setToolTip("bench --save-pp: store the measured prefill speed as HALO_MEASURED_PP")
        self.sizes = QLineEdit()
        self.sizes.setPlaceholderText("32768 65536 131072 262144")
        self.add(W.hbox(QLabelW("Slot"), self.slot,
                        W.button("Run bench", self.run_bench, "media-playback-start", variant="primary"), self.save_pp))
        self.add(W.hbox(QLabelW("Context sizes"), self.sizes,
                        W.button("Run bench-ctx", self.run_ctx, "media-playback-start"), stretch=False))
        tabs = QTabWidget()
        # Current run.
        run = QWidget()
        rl = QVBoxLayout(run)
        rl.setContentsMargins(0, 8, 0, 0)
        split = QSplitter(Qt.Orientation.Vertical)
        self.ctx_table = W.table(["Context", "Prefill", "Decode", "Fill time", "Verdict"], stretch_col=4)
        split.addWidget(self.ctx_table)
        self.console = W.JobConsole()
        split.addWidget(self.console)
        rl.addWidget(split)
        tabs.addTab(run, "Current run")
        # History.
        hist = QWidget()
        hl = QVBoxLayout(hist)
        hl.setContentsMargins(0, 8, 0, 0)
        self.chart = W.Chart("Decode speed (tg) per run", " t/s", time_axis=False, bars=True)
        hl.addWidget(self.chart)
        self.hist = W.table(["Date", "Kind", "Slot", "Model", "Quant", "Test", "Depth", "t/s", "llama.cpp"], 3)
        hl.addWidget(self.hist, 1)
        hl.addLayout(W.hbox(W.button("Reload history", self.load_history, "view-refresh")))
        tabs.addTab(hist, "History")
        self.add(tabs, 1)
        self.ctx_rows = []
        ctx.store.state_changed.connect(lambda _s: self.fill_slots())

    def on_show(self, slot=None):
        self.fill_slots(slot)
        self.load_history()

    def fill_slots(self, want=None):
        current = want or self.slot.currentText()
        # llama-bench measures text models only: image, video, speech and
        # embedding slots are not offered.
        names = [s["slot"] for s in self.ctx.store.slots()
                 if s.get("status") == "downloaded" and (s.get("kind") or "chat") == "chat"]
        if names != [self.slot.itemText(i) for i in range(self.slot.count())]:
            self.slot.clear()
            self.slot.addItems(names)
        if current in names:
            self.slot.setCurrentText(current)
        self.slot.setPlaceholderText("no downloaded chat slot" if not names else "")
        self.slot.setToolTip("" if names else self.NO_SLOT)

    NO_SLOT = ("No chat slot has its model downloaded. Download one on the Slots page; image, video, speech and "
               "embedding slots cannot be benchmarked.")

    def chosen_slot(self):
        slot = self.slot.currentText()
        if not slot:
            W.info(self, "Benchmarks", self.NO_SLOT)
        return slot

    def loaded(self, slot):
        s = next((x for x in self.ctx.store.slots() if x["slot"] == slot), {})
        return s.get("swap_key") in self.ctx.router.loaded_keys()

    def prepare(self, slot, then):
        """bench refuses a loaded model: offer to unload it first, and start
        the benchmark only once the unload has finished."""
        if not self.loaded(slot):
            then()
            return
        if not W.confirm(self, "Model loaded", "%s is loaded in the router. Benchmarking now would hold two "
                         "copies in memory. Unload it first?" % slot, danger=False, ok_text="Unload and run"):
            return

        def unloaded(job):
            if job.rc == 0:
                then()
            else:
                W.job_error(self, job, "could not unload %s" % slot, title="Unload")

        self.ctx.run(["unload", slot], "Unload %s" % slot, queued=False, on_done=unloaded)

    def run_bench(self):
        slot = self.chosen_slot()
        if not slot:
            return
        args = ["bench", slot] + (["--save-pp"] if self.save_pp.isChecked() else [])
        self.prepare(slot, lambda: self.start(args, "Benchmark %s" % slot))

    def run_ctx(self):
        slot = self.chosen_slot()
        if not slot:
            return
        sizes = self.sizes.text().split()
        if any(not s.isdigit() or int(s) < 512 for s in sizes):
            W.error(self, "bench-ctx", "Context sizes must be numbers of at least 512.")
            return

        def go():
            self.ctx_rows = []
            W.fill_table(self.ctx_table, [])
            self.start(["bench-ctx", slot] + sizes, "Context benchmark %s" % slot)

        self.prepare(slot, go)

    def start(self, args, title):
        # Benchmarks take halo's lock (two at once would fight for memory);
        # queue them with the other locked work.
        # A confirmation or "Run when free" runs a new job: follow each one.
        self.ctx.run(args, title, queued=True, on_done=lambda _j: self.load_history(), on_job=self.follow)

    def follow(self, job):
        job.message.connect(self.on_event)
        self.console.show_job(job)

    def on_event(self, ev):
        if ev.get("ev") == "ctx_row" and ev.get("error"):
            self.ctx_rows.append([W.cell("%dK" % (ev["size"] // 1024)), W.cell("–"), W.cell("–"), W.cell("–"),
                                  W.cell(ev["error"], color=W.RED)])
            W.fill_table(self.ctx_table, self.ctx_rows)
        elif ev.get("ev") == "ctx_row":
            self.ctx_rows.append([
                W.cell("%dK" % (ev["size"] // 1024)),
                W.cell("%.0f t/s" % ev["pp"], align="right"),
                W.cell("%.1f t/s" % ev["tg"], align="right"),
                W.cell(W.human_duration(ev["fill_s"]), align="right"),
                W.cell(ev["status"], color={"comfortable": W.GREEN, "noticeable": W.BLUE,
                                            "painful": W.ORANGE}.get(ev["status"], W.RED)),
            ])
            W.fill_table(self.ctx_table, self.ctx_rows)

    def load_history(self):
        self.ctx.cli.read(["bench", "history"], self.show_history)

    def show_history(self, doc):
        runs = doc.get("runs") or []
        rows = []
        for r in reversed(runs):
            rows.append([
                W.cell(time.strftime("%Y-%m-%d %H:%M", time.localtime(r["ts"]))),
                W.cell(r.get("kind")), W.cell(r.get("slot")), W.cell(r.get("model")), W.cell(r.get("quant") or "–"),
                W.cell("pp%s" % r["n_prompt"] if r.get("n_prompt") else "tg%s" % r.get("n_gen")),
                W.cell(r.get("n_depth"), align="right"),
                W.cell("%.1f" % (r.get("avg_ts") or 0), align="right"),
                W.cell(r.get("llama_cpp") or "–"),
            ])
        W.fill_table(self.hist, rows)
        tg = [r for r in runs if r.get("kind") == "bench" and r.get("n_gen")][-12:]
        # Label each point with its KV cache type: f16 and q8_0 runs of one
        # model decode at different speeds and should not read as a trend.
        self.chart.set_series([("tg128", W.BLUE, [(i, r["avg_ts"]) for i, r in enumerate(tg)])],
                              labels=["%s %s %s" % (r["model"][:14], r.get("cache_type_k") or "f16",
                                                    (r.get("llama_cpp") or "")[:7]) for r in tg])


def QLabelW(text):
    from PyQt6.QtWidgets import QLabel
    return QLabel(text)
