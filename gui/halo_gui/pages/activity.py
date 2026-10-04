import time

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtWidgets import QProgressBar, QSplitter

from .. import widgets as W
from . import Page

STATE_COLOR = {"running": W.BLUE, "queued": W.GREY, "done": W.GREEN, "failed": W.RED,
               "cancelled": W.GREY, "busy": W.ORANGE}


class ActivityPage(Page):
    """Every command the GUI ran: downloads with progress, builds, changes."""

    id = "activity"
    title = "Activity"
    icon = "view-process-tree"

    COLS = ["Task", "State", "Progress", "Speed", "ETA", "Started", "Took"]

    def __init__(self, ctx):
        super().__init__(ctx)
        self.add(W.dim_label("Changes run one at a time, like the CLI's lock requires. Downloads resume "
                             "where they stopped if you cancel and start them again."))
        self.cancel_btn = W.button("Cancel", self.cancel, "process-stop")
        self.retry_btn = W.button("Run again", self.retry, "view-refresh")
        self.add(W.hbox(self.cancel_btn, self.retry_btn, None,
                        W.button("Clear finished", self.clear, "edit-clear-history")))
        split = QSplitter(Qt.Orientation.Vertical)
        self.table = W.table(self.COLS, stretch_col=0)
        self.table.itemSelectionChanged.connect(self.select)
        split.addWidget(self.table)
        self.console = W.JobConsole()
        split.addWidget(self.console)
        split.setSizes([260, 320])
        self.add(split, 1)
        self.jobs = []
        ctx.cli.job_added.connect(self.on_added)
        ctx.cli.job_finished.connect(lambda _j: self.refresh())
        self.timer = QTimer(self, interval=1000)
        self.timer.timeout.connect(self.refresh)
        self.timer.start()

    def on_added(self, job):
        if getattr(job, "quiet", False):
            return
        self.refresh()
        if not self.table.selectedItems():
            self.table.selectRow(0)

    def visible_jobs(self):
        return [j for j in reversed(self.ctx.cli.jobs) if not getattr(j, "quiet", False)]

    def refresh(self):
        if not self.isVisible() and self.jobs:
            return
        selected = self.current()
        self.jobs = self.visible_jobs()
        rows = []
        for j in self.jobs:
            bar = QProgressBar()
            bar.setTextVisible(True)
            speed = eta = ""
            if j.progress and j.progress[1]:
                done, total = j.progress
                bar.setRange(0, 1000)
                bar.setValue(int(1000 * min(done, total) / total))
                bar.setFormat("%s / %s" % (W.human_bytes(done), W.human_bytes(total)))
                if j.rate and j.state == "running":
                    speed = "%s/s" % W.human_bytes(j.rate)
                    eta = W.human_duration(max(0, total - done) / j.rate) if j.rate > 0 else ""
            elif j.state == "running":
                bar.setRange(0, 0)
            else:
                bar.setRange(0, 1)
                bar.setValue(1 if j.state == "done" else 0)
                bar.setFormat("")
            state = j.state if j.state != "failed" else "failed (%s)" % j.rc
            rows.append([
                W.cell(j.title, j.id, tip="halo " + " ".join(j.args)),
                W.cell(state, color=STATE_COLOR.get(j.state)),
                bar,
                W.cell(speed, align="right"),
                W.cell(eta, align="right"),
                W.cell(time.strftime("%H:%M:%S", time.localtime(j.started or j.created))),
                W.cell(W.human_duration(j.elapsed) if j.started else "", align="right"),
            ])
        W.fill_table(self.table, rows)
        if selected in self.jobs:
            self.table.selectRow(self.jobs.index(selected))
        self.update_buttons()

    def current(self):
        r = self.table.currentRow()
        return self.jobs[r] if 0 <= r < len(self.jobs) else None

    def select(self):
        job = self.current()
        if job is not self.console.job:
            self.console.show_job(job)
        self.update_buttons()

    def update_buttons(self):
        job = self.current()
        self.cancel_btn.setEnabled(bool(job and job.running))
        self.retry_btn.setEnabled(bool(job and not job.running))

    def cancel(self):
        job = self.current()
        if job and job.running:
            job.cancel()

    def retry(self):
        job = self.current()
        if job and not job.running:
            self.ctx.cli.retry(job)

    def clear(self):
        self.ctx.cli.clear_finished()
        self.console.show_job(None)
        self.jobs = []
        self.refresh()

    def on_show(self):
        self.refresh()
