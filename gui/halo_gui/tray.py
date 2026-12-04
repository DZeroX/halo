"""The system tray icon, and the status icons it and the window show."""

import os

from PyQt6.QtCore import QSize
from PyQt6.QtGui import QColor, QIcon, QPainter, QPixmap
from PyQt6.QtWidgets import (
    QMenu,
    QSystemTrayIcon,
)

from . import paths
from . import widgets as W
from .theme import NATIVE_STATUS


def app_icon():
    path = paths.resource("halo.svg")
    return QIcon(path) if os.path.exists(path) else QIcon.fromTheme("applications-science")


_status_icons = {}


def status_icon(color, busy=False):
    """The app icon with a coloured status dot (rendered once per look)."""
    key = (color, bool(busy))
    if key not in _status_icons:
        _status_icons[key] = _render_status_icon(color, busy)
    return _status_icons[key]


def _render_status_icon(color, busy):
    base = app_icon().pixmap(QSize(64, 64))
    pm = QPixmap(base)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(QColor("white"))
    p.setBrush(QColor(color))
    p.drawEllipse(36, 36, 26, 26)
    if busy:
        p.setBrush(QColor("white"))
        p.drawEllipse(45, 45, 8, 8)
    p.end()
    return QIcon(pm)


class Tray:
    """System tray icon: status at a glance, quick actions, notifications."""

    def __init__(self, ctx):
        self.ctx = ctx
        self.available = QSystemTrayIcon.isSystemTrayAvailable()
        self.icon = None
        self.hinted = False
        self.look = (NATIVE_STATUS["grey"], False)      # (colour, busy) the icon shows
        self.tip = "halo"
        self.last_failed = False
        if not self.available:
            return
        self.icon = QSystemTrayIcon(status_icon(*self.look))
        self.icon.setToolTip(self.tip)
        self.menu = QMenu()
        self.menu.aboutToShow.connect(self.build_menu)
        self.icon.setContextMenu(self.menu)
        self.icon.activated.connect(self.activated)
        self.icon.show()
        ctx.store.state_changed.connect(self.on_state)
        ctx.router.running_changed.connect(lambda _r: self.on_state(ctx.store.state or {}))
        ctx.telemetry.sampled.connect(self.on_sample)

    def activated(self, reason):
        if reason in (QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick):
            w = self.ctx.window
            if w.isVisible() and w.isActiveWindow():
                w.hide()
            else:
                w.bring_up()

    def notify(self, title, text, ok=True):
        if self.icon:
            self.icon.showMessage(title, text, QSystemTrayIcon.MessageIcon.Information if ok else
                                  QSystemTrayIcon.MessageIcon.Warning, 6000)

    def hint_once(self):
        if not self.hinted:
            self.hinted = True
            self.notify("halo is still running", "halo keeps running in the system tray. Quit it from the tray menu.")

    def on_state(self, st):
        if not self.icon:
            return
        svc = st.get("service") or {}
        busy = bool((st.get("lock") or {}).get("held")) or self.ctx.cli.running_job() is not None
        loaded = bool(self.ctx.router.loaded_keys())
        if svc.get("failed"):
            color = NATIVE_STATUS["red"]
        elif svc.get("active"):
            color = NATIVE_STATUS["green"] if loaded else NATIVE_STATUS["blue"]
        else:
            color = NATIVE_STATUS["grey"]
        # Most refreshes change nothing; a new icon only when the look does.
        if (color, busy) != self.look:
            self.look = (color, busy)
            self.icon.setIcon(status_icon(color, busy))
        if svc.get("failed") and not self.last_failed:
            self.notify("halo router failed", "The router stopped with an error. Open Logs for details.", False)
        self.last_failed = bool(svc.get("failed"))

    def on_sample(self, s):
        if not self.icon:
            return
        g = s.get("gpu") or {}
        st = self.ctx.store.state or {}
        svc = st.get("service") or {}
        loaded = ", ".join(self.ctx.router.loaded_keys()) or "nothing loaded"
        tip = "halo — %s\n%s\nGPU %s%% · %.1f W · %.0f °C · GTT %s" % (
            "running" if svc.get("active") else "stopped", loaded if svc.get("active") else "",
            g.get("busy_pct", "?"), g.get("power_w") or 0, g.get("temp_c") or 0, W.human_bytes(g.get("gtt_used")))
        if tip != self.tip:
            self.tip = tip
            self.icon.setToolTip(tip)

    def build_menu(self):
        m = self.menu
        m.clear()
        ctx = self.ctx
        st = ctx.store.state or {}
        svc = st.get("service") or {}
        head = m.addAction("halo — router %s" % ("running" if svc.get("active") else "stopped"))
        head.setEnabled(False)
        for key in ctx.router.loaded_keys():
            a = m.addAction("   loaded: %s" % key)
            a.setEnabled(False)
        job = ctx.cli.running_job()
        if job:
            a = m.addAction("   working: %s" % job.title)
            a.setEnabled(False)
        m.addSeparator()
        # The desktop's own icons: on Plasma the shell draws this menu in its
        # own colours, which halo's light or dark choice cannot know.
        m.addAction(QIcon.fromTheme("window"), "Open halo", lambda: ctx.go("dashboard"))
        if svc.get("active"):
            m.addAction(QIcon.fromTheme("media-playback-stop"), "Stop router", lambda: ctx.run(["stop"], "Stop the router"))
            m.addAction(QIcon.fromTheme("view-refresh"), "Restart router",
                        lambda: ctx.run(["restart"], "Restart the router"))
            m.addAction(QIcon.fromTheme("media-eject"), "Unload all models",
                        lambda: ctx.run(["unload", "all"], "Unload every model", queued=False))
        elif svc.get("installed"):
            m.addAction(QIcon.fromTheme("media-playback-start"), "Start router",
                        lambda: ctx.run(["start"], "Start the router"))
        # Slot switching.
        slots = m.addMenu(QIcon.fromTheme("view-list-details"), "Slots")
        opts = (ctx.store.options or {}).get("slots") or {}
        for s in ctx.store.slots():
            sub = slots.addMenu("%s: %s" % (s["slot"], s.get("selected") or "none"))
            for mid in (opts.get(s["slot"]) or {}).get("menu") or []:
                a = sub.addAction(mid, lambda sl=s["slot"], i=mid: ctx.run(
                    ["models", "select", "--set", "%s=%s" % (sl, i)], "Select %s for %s" % (i, sl)))
                a.setCheckable(True)
                a.setChecked(mid == s.get("selected"))
            if svc.get("active") and s.get("status") == "downloaded" and not s.get("empty"):
                sub.addSeparator()
                sub.addAction("Load now", lambda sl=s["slot"]: ctx.run(["load", sl], "Load %s" % sl, queued=False))
        m.addSeparator()
        for pid, label in (("activity", "Activity"), ("telemetry", "Telemetry"), ("logs", "Logs"),
                           ("config", "Settings")):
            m.addAction(label, lambda p=pid: ctx.go(p))
        m.addSeparator()
        m.addAction(QIcon.fromTheme("application-exit"), "Quit halo GUI", ctx.quit)
