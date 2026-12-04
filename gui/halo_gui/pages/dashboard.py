from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication, QCheckBox, QGridLayout, QLabel, QVBoxLayout, QWidget

from .. import widgets as W
from . import Page


class Stat(W.Card):
    """Title, a large value, a caption and a sparkline."""

    def __init__(self, title, color, maximum=None):
        super().__init__(title)
        self.value = W.heading("–", 1.6)
        self.caption = W.dim_label("")
        self.spark = W.Sparkline(color=color, maximum=maximum)
        self.add(self.value)
        self.add(self.caption)
        self.add(self.spark)


class DashboardPage(Page):
    id = "dashboard"
    title = "Dashboard"
    icon = "go-home"
    scrollable = True

    def __init__(self, ctx):
        super().__init__(ctx)
        # --- service ---
        svc = W.Card("Service")
        self.svc_state = W.Badge()
        self.svc_url = W.dim_label("", wrap=False)
        self.svc_url.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        copy = W.button("Copy URL", lambda: QApplication.clipboard().setText(self.url()), "edit-copy")
        self.btn_start = W.button("Start", lambda: ctx.run(["start"], "Start the router"), "media-playback-start",
                                  variant="primary")
        self.btn_stop = W.button("Stop", lambda: ctx.run(["stop"], "Stop the router"), "media-playback-stop")
        self.btn_restart = W.button("Restart", lambda: ctx.run(["restart"], "Restart the router"), "view-refresh")
        self.enabled = QCheckBox("Start at login")
        self.enabled.clicked.connect(self.toggle_enabled)
        svc.add(W.hbox(self.svc_state, self.svc_url, copy))
        svc.add(W.hbox(self.btn_start, self.btn_stop, self.btn_restart, self.enabled))
        self.lock_label = W.dim_label("")
        svc.add(self.lock_label)
        self.add(svc)

        # --- loaded models ---
        self.models_card = W.Card("Models")
        self.models_box = QVBoxLayout()
        self.models_card.add(self.models_box)
        self.models_card.add(W.hbox(
            W.button("Unload all", lambda: ctx.run(["unload", "all"], "Unload every model", queued=False),
                     "media-eject"),
            W.button("Manage slots…", lambda: ctx.go("slots"), "view-list-details")))
        self.add(self.models_card)

        # --- telemetry ---
        grid = QGridLayout()
        grid.setSpacing(10)
        self.gpu = Stat("GPU busy", W.BLUE, 100)
        self.power = Stat("GPU power", W.ORANGE)
        self.temp = Stat("GPU temperature", W.RED, 105)
        self.gtt = Stat("GTT used", W.PURPLE)
        for i, s in enumerate((self.gpu, self.power, self.temp, self.gtt)):
            grid.addWidget(s, 0, i)
        holder = QWidget()
        holder.setLayout(grid)
        self.add(holder)

        sysc = W.Card("System")
        self.mem = W.Meter(W.GREEN)
        self.gtt_meter = W.Meter(W.PURPLE)
        self.sys_line = W.dim_label("")
        self.req_line = W.dim_label("")
        sysc.add(self.mem)
        sysc.add(self.gtt_meter)
        sysc.add(self.sys_line)
        sysc.add(self.req_line)
        self.add(sysc)
        self.body.addStretch(1)

        ctx.store.state_changed.connect(self.on_state)
        ctx.router.running_changed.connect(lambda _r: self.on_state(ctx.store.state or {}))
        ctx.router.stats_changed.connect(self.on_stats)
        ctx.telemetry.sampled.connect(self.on_sample)

    def on_show(self):
        self.ctx.router.want_stats = True
        self.ctx.router.poll_stats()

    def on_hide(self):
        self.ctx.router.want_stats = False

    def url(self):
        return ((self.ctx.store.state or {}).get("service") or {}).get("url", "")

    def toggle_enabled(self, on):
        self.ctx.run(["enable" if on else "disable"], "Start at login" if on else "Do not start at login",
                     queued=False)

    def on_state(self, st):
        svc = st.get("service") or {}
        active = svc.get("active")
        if svc.get("failed"):
            self.svc_state.set("failed", W.RED)
        elif active:
            self.svc_state.set("running", W.GREEN)
        elif not svc.get("installed"):
            self.svc_state.set("not set up", W.ORANGE)
        else:
            self.svc_state.set("stopped", W.GREY)
        self.svc_url.setText(svc.get("url", "") + ("" if active else "  (not listening)"))
        self.btn_start.setEnabled(not active and bool(svc.get("installed")))
        self.btn_stop.setEnabled(bool(active))
        self.btn_restart.setEnabled(bool(svc.get("installed")))
        self.enabled.setChecked(bool(svc.get("enabled")))
        self.enabled.setEnabled(bool(svc.get("installed")))
        lock = st.get("lock") or {}
        self.lock_label.setText("Busy: halo %s (pid %s)" % (lock.get("command"), lock.get("pid"))
                                if lock.get("held") else "")

        # Models: one row per swap key, with the slots it serves.
        loaded = {m.get("model"): m.get("state") for m in self.ctx.router.running}
        keys = {}
        for s in st.get("slots") or []:
            if s.get("empty"):
                continue
            keys.setdefault(s.get("swap_key"), []).append(s)
        # Rebuild the rows (and their Unload / Load now buttons) only when
        # what they show changed: the 5-second poll must not swallow a click
        # or move the focus.
        fp = (bool(active), tuple(
            (key, tuple(s["slot"] for s in slots), slots[0].get("selected"), slots[0].get("quant"),
             slots[0].get("bytes"), slots[0].get("status"), loaded.get(key))
            for key, slots in keys.items()))
        if fp == getattr(self, "_models_fp", None):
            return
        self._models_fp = fp
        while self.models_box.count():
            item = self.models_box.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        if not keys:
            self.models_box.addWidget(W.dim_label("No models selected. Choose some on the Slots page."))
        for key, slots in keys.items():
            first = slots[0]
            state = loaded.get(key)
            badge = W.Badge()
            if state == "ready":
                badge.set("loaded", W.GREEN)
            elif state:
                badge.set(state, W.ORANGE)
            elif first.get("status") != "downloaded":
                badge.set("not downloaded", W.GREY)
            else:
                badge.set("idle", W.GREY)
            text = QLabel("<b>%s</b> &nbsp; %s · %s · %s" % (
                ", ".join(s["slot"] for s in slots), first.get("selected"), first.get("quant") or "?",
                W.human_bytes(first.get("bytes"))))
            row = [badge, text, None]
            slot = first["slot"]
            if state == "ready":
                row.append(W.button("Unload", lambda _=False, sl=slot: self.ctx.run(
                    ["unload", sl], "Unload %s" % sl, queued=False), "media-eject"))
            elif active and first.get("status") == "downloaded":
                row.append(W.button("Load now", lambda _=False, sl=slot: self.ctx.run(
                    ["load", sl], "Load %s" % sl, queued=False), "go-up"))
            w = QWidget()
            w.setLayout(W.hbox(*row))
            self.models_box.addWidget(w)

    def on_stats(self, stats):
        self.req_line.setText("Router since start: %s requests · %s tokens in · %s tokens out" % (
            W.human_count(stats.get("total_requests")), W.human_count(stats.get("total_input_tokens")),
            W.human_count(stats.get("total_output_tokens"))))

    def on_sample(self, s):
        if not self.isVisible():
            return
        t = self.ctx.telemetry
        g = s.get("gpu") or {}
        self.gpu.value.setText("%s%%" % g.get("busy_pct", "?"))
        self.gpu.caption.setText("%s MHz" % g.get("sclk_mhz", "?"))
        self.gpu.spark.set_values(t.series(lambda x: x["gpu"]["busy_pct"], 300))
        self.power.value.setText("%.1f W" % (g.get("power_w") or 0))
        self.power.spark.set_values(t.series(lambda x: x["gpu"]["power_w"], 300))
        self.temp.value.setText("%.0f °C" % (g.get("temp_c") or 0))
        self.temp.caption.setText("CPU %.0f °C" % ((s.get("cpu") or {}).get("temp_c") or 0))
        self.temp.spark.set_values(t.series(lambda x: x["gpu"]["temp_c"], 300))
        used, total = g.get("gtt_used") or 0, g.get("gtt_total") or 1
        self.gtt.value.setText(W.human_bytes(used))
        self.gtt.caption.setText("of %s" % W.human_bytes(total))
        self.gtt.spark.maximum = total
        self.gtt.spark.set_values(t.series(lambda x: x["gpu"]["gtt_used"], 300))
        self.gtt_meter.set(used / total, "GTT  %s of %s" % (W.human_bytes(used), W.human_bytes(total)))
        m = s.get("mem") or {}
        if m.get("total"):
            avail = m.get("available") or 0
            self.mem.set(1 - avail / m["total"], "RAM  %s used of %s" % (
                W.human_bytes(m["total"] - avail), W.human_bytes(m["total"])))
        pw = s.get("power") or {}
        fans = ", ".join("%s %s rpm" % (f["name"], f["rpm"]) for f in s.get("fans") or [])
        power = "on AC" if pw.get("ac_online") else ("on battery" if pw.get("ac_online") is False else "")
        bat = "battery %s%% %s" % (pw.get("battery_pct"), pw.get("battery_status") or "") \
            if pw.get("battery_pct") is not None else ""
        self.sys_line.setText(" · ".join(x for x in (
            power, bat, "profile %s" % s.get("platform_profile") if s.get("platform_profile") else "", fans,
            "load %s" % " ".join(str(v) for v in s.get("load") or [])) if x))
