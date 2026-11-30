from PyQt6.QtWidgets import QComboBox, QGridLayout, QWidget

from .. import widgets as W
from . import Page

RANGES = [("Last 5 minutes (live)", 300), ("Last hour", 3600), ("Last 24 hours", 86400), ("Last 7 days", 7 * 86400)]


class TelemetryPage(Page):
    id = "telemetry"
    title = "Telemetry"
    icon = "utilities-system-monitor"
    scrollable = True

    def __init__(self, ctx):
        super().__init__(ctx)
        self.range = QComboBox()
        for label, secs in RANGES:
            self.range.addItem(label, secs)
        self.range.currentIndexChanged.connect(self.reload)
        self.monitor = W.dim_label("")
        self.mon_btn = W.button("", self.toggle_monitor)
        self.add(W.hbox(self.range, self.mon_btn, self.monitor))
        self.add(W.dim_label(
            "Live readings come straight from sysfs while this window is open. Longer ranges need the recorder "
            "(halo monitor enable), a small user service that also runs the thermal and battery guard set on the "
            "Settings page."))
        self.history_note = W.dim_label("")
        self.add(self.history_note)
        grid = QGridLayout()
        self.c_gpu = W.Chart("GPU busy", "%")
        self.c_power = W.Chart("Power", " W")
        self.c_temp = W.Chart("Temperature", " °C")
        self.c_mem = W.Chart("GTT used", " G")
        for i, c in enumerate((self.c_gpu, self.c_power, self.c_temp, self.c_mem)):
            grid.addWidget(c, i // 2, i % 2)
        holder = QWidget()
        holder.setLayout(grid)
        self.add(holder)
        self.c_req = W.Chart("Router tokens (cumulative)", "")
        self.add(self.c_req)
        self.body.addStretch(1)
        self.mon = {}
        ctx.telemetry.sampled.connect(self.on_sample)

    def on_show(self):
        self.ctx.cli.read(["monitor", "status"], self.on_monitor, lambda j: self.monitor.setText(
            "Could not read the recorder's status: %s" % (j.error_text() or "exit %s" % j.rc)))
        self.reload()

    def on_monitor(self, d):
        self.mon = d
        if d.get("active"):
            self.monitor.setText("Recording to %s (%s)" % (d.get("db"), W.human_bytes(d.get("db_bytes"))))
            self.mon_btn.setText("Stop recording")
        else:
            self.monitor.setText("Not recording." + (" History so far: %s." % W.human_bytes(d["db_bytes"])
                                                     if d.get("db_bytes") else ""))
            self.mon_btn.setText("Start recording")

    def toggle_monitor(self):
        action = "disable" if self.mon.get("active") else "enable"
        self.ctx.run(["monitor", action], "%s the telemetry recorder" % ("Stop" if action == "disable" else "Start"),
                     queued=False, on_done=self.monitor_done)

    def monitor_done(self, job):
        if job.rc != 0:
            W.error(self, job.title, job.error_text() or "halo monitor failed (exit %s)" % job.rc)
        self.on_show()

    def live(self):
        return self.range.currentData() == 300

    def on_sample(self, _s):
        if self.isVisible() and self.live():
            self.draw_live()

    def draw_live(self):
        t = self.ctx.telemetry
        ts = t.series(lambda s: s["ts"], 300)

        def ser(getter, scale=1.0):
            return [(x, None if v is None else v * scale) for x, v in zip(ts, t.series(getter, 300), strict=False)]

        self.c_gpu.set_series([("GPU", W.BLUE, ser(lambda s: s["gpu"]["busy_pct"]))], y_max=100)
        self.c_power.set_series([("GPU", W.ORANGE, ser(lambda s: s["gpu"]["power_w"])),
                                 ("battery", W.GREEN, ser(lambda s: s["power"]["battery_w"]))])
        self.c_temp.set_series([("GPU", W.RED, ser(lambda s: s["gpu"]["temp_c"])),
                                ("CPU", W.PURPLE, ser(lambda s: s["cpu"]["temp_c"]))])
        self.c_mem.set_series([("GTT", W.PURPLE, ser(lambda s: s["gpu"]["gtt_used"], 1 / 2 ** 30))])
        self.c_req.set_series([])

    def reload(self):
        if self.live():
            self._hist_seq = getattr(self, "_hist_seq", 0) + 1   # a pending history read is now stale
            self.history_note.setText("")
            self.draw_live()
            return
        secs = self.range.currentData()
        self._hist_seq = seq = getattr(self, "_hist_seq", 0) + 1
        self.history_note.setText("Loading history…")
        self.ctx.cli.read(["history", "--since", str(secs), "--points", "400"],
                          lambda d: self.draw_history(d) if seq == self._hist_seq else None,
                          lambda j: self.history_failed(j) if seq == self._hist_seq else None)

    def history_failed(self, job):
        # Say so, and do not leave another range's charts up as if they were these.
        for c in (self.c_gpu, self.c_power, self.c_temp, self.c_mem, self.c_req):
            c.set_series([])
        self.history_note.setText("Could not read the history: %s" % (job.error_text() or "exit %s" % job.rc))

    def draw_history(self, d):
        self.history_note.setText("")
        cols = d.get("columns") or []
        rows = d.get("rows") or []
        idx = {c: i for i, c in enumerate(cols)}

        def ser(col, scale=1.0):
            i = idx[col]
            return [(r[0], None if r[i] is None else r[i] * scale) for r in rows]

        self.c_gpu.set_series([("GPU", W.BLUE, ser("gpu_busy"))], y_max=100)
        self.c_power.set_series([("GPU", W.ORANGE, ser("gpu_power")), ("battery", W.GREEN, ser("battery_w"))])
        self.c_temp.set_series([("GPU", W.RED, ser("gpu_temp")), ("CPU", W.PURPLE, ser("cpu_temp"))])
        self.c_mem.set_series([("GTT", W.PURPLE, ser("gtt_used", 1 / 2 ** 30))])
        self.c_req.set_series([("in", W.BLUE, ser("tokens_in")), ("out", W.GREEN, ser("tokens_out"))])
