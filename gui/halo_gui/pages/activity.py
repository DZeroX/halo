import time

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtWidgets import QProgressBar, QSplitter, QTableWidgetItem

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
        self.bars = {}                # job id -> its progress bar, updated in place
        ctx.cli.job_added.connect(self.on_added)
        ctx.cli.job_finished.connect(lambda _j: self.refresh())
        # A job's progress and output arrive as Job.changed; many per second
        # during a download, so they are gathered into one refresh.
        self._soon = QTimer(self, singleShot=True, interval=200)
        self._soon.timeout.connect(self.refresh)
        # Ticks the elapsed time and ETA, only while something runs and the
        # page is on screen.
        self.timer = QTimer(self, interval=1000)
        self.timer.timeout.connect(self.refresh)

    def on_added(self, job):
        if getattr(job, "quiet", False):
            return
        job.changed.connect(self.on_changed)
        self.refresh()
        if not self.table.selectedItems():
            self.table.selectRow(0)

    def on_changed(self):
        if self.isVisible() and not self._soon.isActive():
            self._soon.start()

    def visible_jobs(self):
        return [j for j in reversed(self.ctx.cli.jobs) if not getattr(j, "quiet", False)]

    def tick(self):
        """Run the clock only while a job is running and the page is shown."""
        running = any(j.state == "running" for j in self.jobs)
        if running and self.isVisible():
            if not self.timer.isActive():
                self.timer.start()
        else:
            self.timer.stop()

    def refresh(self):
        if not self.isVisible() and self.jobs:
            self.timer.stop()
            return
        selected = self.current()
        jobs = self.visible_jobs()
        if [j.id for j in jobs] != [j.id for j in self.jobs] or self.table.rowCount() != len(jobs):
            # Jobs came or went: lay the table out again.
            self.jobs = jobs
            self.bars = {}
            rows = []
            for j in jobs:
                bar = QProgressBar()
                bar.setTextVisible(True)
                self.bars[j.id] = bar
                rows.append(self.row(j, bar))
            W.fill_table(self.table, rows)
            if selected in self.jobs:
                self.table.selectRow(self.jobs.index(selected))
        else:
            # The same jobs: update their cells and bars where they are.
            for r, j in enumerate(jobs):
                for c, v in enumerate(self.row(j, self.bars[j.id])):
                    if isinstance(v, QTableWidgetItem):
                        self.set_cell(r, c, v)
        self.update_buttons()
        self.tick()

    def set_cell(self, r, c, new):
        item = self.table.item(r, c)
        if item is None:
            self.table.setItem(r, c, new)
            return
        if item.text() != new.text():
            item.setText(new.text())
        if item.foreground() != new.foreground():
            item.setForeground(new.foreground())
        if item.toolTip() != new.toolTip():
            item.setToolTip(new.toolTip())

    def row(self, j, bar):
        """One job's cells; sets up its progress bar."""
        speed = eta = ""
        if j.progress and j.progress[1]:
            done, total = j.progress
            if bar.maximum() != 1000:
                bar.setRange(0, 1000)
            bar.setValue(int(1000 * min(done, total) / total))
            bar.setFormat("%s / %s" % (W.human_bytes(done), W.human_bytes(total)))
            if j.rate and j.state == "running":
                speed = "%s/s" % W.human_bytes(j.rate)
                eta = W.human_duration(max(0, total - done) / j.rate) if j.rate > 0 else ""
        elif j.state == "running":
            if bar.maximum() != 0:
                bar.setRange(0, 0)
        else:
            if bar.maximum() != 1:
                bar.setRange(0, 1)
            bar.setValue(1 if j.state == "done" else 0)
            bar.setFormat("")
        state = j.state if j.state != "failed" else "failed (%s)" % j.rc
        return [
            W.cell(j.title, j.id, tip="halo " + " ".join(j.args)),
            W.cell(state, color=STATE_COLOR.get(j.state)),
            bar,
            W.cell(speed, align="right"),
            W.cell(eta, align="right"),
            W.cell(time.strftime("%H:%M:%S", time.localtime(j.started or j.created))),
            W.cell(W.human_duration(j.elapsed) if j.started else "", align="right"),
        ]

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

    def on_hide(self):
        self.timer.stop()
