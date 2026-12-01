"""Main window, system tray, and the context every page shares."""

import os
import sys

from PyQt6.QtCore import QEvent, QLockFile, QSize, Qt, QTimer
from PyQt6.QtGui import QAction, QActionGroup, QColor, QIcon, QKeySequence, QPainter, QPixmap
from PyQt6.QtNetwork import QLocalServer, QLocalSocket
from PyQt6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QMessageBox,
    QProgressBar,
    QStackedWidget,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

from . import __version__, paths, theme
from . import widgets as W
from .cli import EXIT_CONFIRM, HaloCli
from .icons import icon
from .pages.access import AccessPage
from .pages.activity import ActivityPage
from .pages.bench import BenchPage
from .pages.catalog import CatalogPage
from .pages.chat import ChatPage
from .pages.config import ConfigPage
from .pages.dashboard import DashboardPage
from .pages.disk import DiskPage
from .pages.doctor import DoctorPage
from .pages.help import HelpPage
from .pages.hub import HubPage
from .pages.integrations import IntegrationsPage
from .pages.logs import LogsPage
from .pages.profiles import ProfilesPage
from .pages.setup import SetupPage
from .pages.slots import SlotsPage
from .pages.telemetry import TelemetryPage
from .pages.tune import TunePage
from .router import Router
from .state import StateStore
from .telemetry import Telemetry

# QEvent::ThemeChange: the desktop's font or colours changed. PyQt6's enum
# leaves it out, so it is compared by number.
THEME_CHANGE = 210

PAGES = [DashboardPage, SlotsPage, ChatPage, CatalogPage, HubPage, ActivityPage, DiskPage, LogsPage, ConfigPage,
         ProfilesPage, AccessPage, TelemetryPage, BenchPage, DoctorPage, TunePage, SetupPage, IntegrationsPage,
         HelpPage]


def page_classes():
    return PAGES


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


class Ctx:
    """What every page gets: the CLI runner, state, router and telemetry."""

    def __init__(self, cli, store, router, telemetry):
        self.cli = cli
        self.store = store
        self.router = router
        self.telemetry = telemetry
        self.window = None
        self.quitting = False

    def stopping(self, job=None):
        """True once the app quits: jobs it stopped call nobody back."""
        return self.quitting or self.cli.shutting_down or bool(job is not None and job.shutdown)

    def run(self, args, title=None, queued=True, on_done=None, quiet=False, on_job=None):
        """Run a halo command. Failures are reported unless the caller handles them.

        A confirmation (exit 3), "Run when free" (exit 75) or "Run again"
        runs a new Job. on_job(job) is called with the first one and with
        each that replaces it, so a page showing its output can follow;
        on_done(job) is called once, with the run that settled it."""

        def finished(job):
            if self.stopping(job):
                return                 # stopped by the quit: no dialogs, no page callbacks
            if job.rc == EXIT_CONFIRM and job.state != "cancelled":
                # halo wanted a yes we did not give; ask the person, then retry.
                yes = W.confirm(self.window, job.title, job.error_text().replace(" -- confirmation needed; "
                                                                                 "re-run with --yes", ""))
                if self.stopping():
                    return
                if yes:
                    self.run(job.args + ["--yes"], job.title, job.queued, on_done, quiet, on_job)
                elif on_done:
                    job.declined = True
                    on_done(job)       # declined: let the page refresh to what is really there
                return
            if job.state == "busy":
                # Another halo command holds the lock. Run this when it is
                # free (that run reports back here), or, declined, let the
                # caller refresh to what is really there.
                yes = bool(self.window) and self.window.ask_run_when_free(job)
                if self.stopping():
                    return
                if yes:
                    self.cli.retry_when_free(job, self.store)
                elif on_done:
                    job.declined = True
                    on_done(job)
                return
            if on_done:
                on_done(job)
            elif job.state == "failed" and not quiet and self.window:
                # After the signal has been handled, never inside it.
                QTimer.singleShot(0, lambda: None if self.stopping() else self.window.job_failed(job))

        job = self.cli.run(args, title=title, queued=queued, on_done=finished, quiet=quiet)
        # Retries ("Run again", "Run when free") come back through here, with
        # the same confirmation, on_done, on_job and error handling.
        job.dispatch = lambda new_args: self.run(new_args, title, queued, on_done, quiet, on_job)
        if on_job:
            on_job(job)
        return job

    def quit(self):
        """Quit, asking first when a change is still running or queued."""
        pending = self.cli.pending()
        if pending and self.window:
            names = "\n".join("• " + j.title for j in pending)
            if not W.confirm(self.window, "Quit halo", "These are still running or waiting:\n\n%s\n\nQuitting "
                             "stops them; a download resumes the next time you start it." % names,
                             ok_text="Stop them and quit"):
                return
        # Set first: Qt 6 sends every window a close event on quit, which must
        # not hide to the tray and say "still running"; and the jobs shutdown()
        # stops must not open dialogs or notify on their way out.
        self.quitting = True
        if self.window:
            self.window.hide()         # nothing on screen looks frozen while halo stops
        self.cli.shutdown()
        QApplication.quit()

    def go(self, page_id, **kw):
        if self.window:
            self.window.show_page(page_id, **kw)

    def page(self, page_id):
        return self.window.pages.get(page_id) if self.window else None


class MainWindow(QMainWindow):
    def __init__(self, ctx, tray):
        super().__init__()
        self.ctx = ctx
        self.tray = tray
        ctx.window = self
        self.setWindowTitle("halo")
        self.setWindowIcon(app_icon())
        self.resize(1240, 820)

        central = QWidget()
        lay = QHBoxLayout(central)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        # Sidebar: the app's name, the pages, and the appearance menu.
        side = QFrame()
        side.setObjectName("sidebar")
        side.setFixedWidth(216)
        side_lay = QVBoxLayout(side)
        side_lay.setContentsMargins(0, 14, 0, 10)
        side_lay.setSpacing(10)
        head = QHBoxLayout()
        head.setContentsMargins(16, 0, 16, 4)
        head.setSpacing(9)
        self.logo = QLabel()
        self.logo.setPixmap(app_icon().pixmap(QSize(26, 26), self.devicePixelRatioF()))
        title = QLabel("halo")
        title.setObjectName("sidebarTitle")
        version = QLabel(__version__)
        version.setObjectName("sidebarVersion")
        head.addWidget(self.logo)
        head.addWidget(title)
        head.addWidget(version, 0, Qt.AlignmentFlag.AlignBottom)
        head.addStretch(1)
        side_lay.addLayout(head)
        self.nav = QListWidget()
        self.nav.setObjectName("nav")
        self.nav.setIconSize(QSize(16, 16))
        self.nav.setSpacing(1)
        self.nav.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        side_lay.addWidget(self.nav, 1)
        self.appearance = W.button("Appearance", icon="appearance", variant="ghost")
        self.appearance.setToolTip("Light, dark, following the system, or the desktop's own style")
        self.appearance.setMenu(self.appearance_menu())
        self.appearance.setStyleSheet("QPushButton { text-align: left; padding-left: 10px; }")
        foot = QHBoxLayout()
        foot.setContentsMargins(8, 0, 8, 0)
        foot.addWidget(self.appearance)
        side_lay.addLayout(foot)
        self.stack = QStackedWidget()
        lay.addWidget(side)
        lay.addWidget(self.stack, 1)
        self.setCentralWidget(central)

        self.pages = {}
        self.order = []
        for cls in page_classes():
            page = cls(ctx)
            self.pages[cls.id] = page
            self.order.append(cls.id)
            self.stack.addWidget(page)
            item = QListWidgetItem(self.nav_icon(cls.icon), cls.title)
            item.setData(Qt.ItemDataRole.UserRole, cls.id)
            self.nav.addItem(item)
        self.nav.currentRowChanged.connect(self._on_nav)
        self.current = None

        # Status bar: service, current job, lock holder.
        sb = self.statusBar()
        self.sb_service = W.Badge()
        self.sb_job = QLabel()
        self.sb_progress = QProgressBar()
        self.sb_progress.setFixedWidth(160)
        self.sb_progress.setVisible(False)
        sb.addWidget(self.sb_service)
        sb.addWidget(self.sb_job, 1)
        sb.addPermanentWidget(self.sb_progress)
        theme.THEME.changed.connect(self.on_theme)

        # Shortcuts: Ctrl+1..9 for pages, F5 to refresh, Ctrl+Q to quit.
        for i in range(min(9, len(self.order))):
            a = QAction(self)
            a.setShortcut(QKeySequence("Ctrl+%d" % (i + 1)))
            a.triggered.connect(lambda _=False, n=i: self.nav.setCurrentRow(n))
            self.addAction(a)
        refresh = QAction(self)
        refresh.setShortcut(QKeySequence("F5"))
        refresh.triggered.connect(self.refresh_current)
        self.addAction(refresh)
        quit_ = QAction(self)
        quit_.setShortcut(QKeySequence("Ctrl+Q"))
        quit_.triggered.connect(ctx.quit)
        self.addAction(quit_)

        ctx.store.state_changed.connect(self.on_state)
        ctx.store.error.connect(lambda msg: self.statusBar().showMessage(msg, 8000))
        # A job that hits the lock is asked about by Ctx.run, which knows
        # the caller to report back to when the person declines.
        ctx.cli.job_added.connect(lambda _j: self.update_job_status())
        ctx.cli.job_finished.connect(self.on_job_finished)
        # Ticks the running job's time in the status bar; runs only while a
        # job is running or queued and the window is up (update_job_status).
        self.job_timer = QTimer(self, interval=1000)
        self.job_timer.timeout.connect(self.update_job_status)
        self.on_screen = False      # what the current page was last told (on_show / on_hide)
        self._filtered = None       # the QWindow whose expose events are watched
        self.nav.setCurrentRow(0)

    # -- appearance --------------------------------------------------------------
    def nav_icon(self, name):
        t = theme.THEME.t
        return icon(name, t["muted_fg"], t["fg"])

    def appearance_menu(self):
        menu = QMenu(self)
        group = QActionGroup(menu)
        self.appearance_actions = {}
        for mode in theme.MODES:
            a = menu.addAction(theme.MODE_NAMES[mode])
            a.setCheckable(True)
            a.setChecked(mode == theme.THEME.mode)
            group.addAction(a)
            a.triggered.connect(lambda _=False, m=mode: self.set_appearance(m))
            self.appearance_actions[mode] = a
            if mode == "dark":
                menu.addSeparator()
        # Why halo's look is off, when it is (e.g. no qt6-svg): shown here,
        # since stderr is invisible when the app starts from the menu.
        self.appearance_note = menu.addAction("")
        self.appearance_note.setEnabled(False)
        self.appearance_note.setVisible(False)
        return menu

    def set_appearance(self, mode):
        theme.save_mode(mode)
        theme.THEME.apply(mode=mode)

    def on_theme(self):
        for i, pid in enumerate(self.order):
            self.nav.item(i).setIcon(self.nav_icon(self.pages[pid].icon))
        for mode, a in self.appearance_actions.items():
            a.setChecked(mode == theme.THEME.mode)
        problem = theme.THEME.problem
        self.appearance_note.setText("halo's look is off: %s" % problem if problem else "")
        self.appearance_note.setVisible(bool(problem))
        self.appearance.setToolTip(problem or "Light, dark, following the system, or the desktop's own style")
        W.retint()

    # -- navigation ------------------------------------------------------------
    def _on_nav(self, row):
        if row < 0:
            return
        pid = self.order[row]
        page = self.pages[pid]
        if self.current and self.current is not page:
            self.current.on_hide()
        self.stack.setCurrentWidget(page)
        self.current = page
        page.on_show()

    def show_page(self, page_id, **kw):
        if page_id not in self.pages:
            return
        from .cli import debug
        debug("show page", page_id)
        row = self.order.index(page_id)
        if self.nav.currentRow() == row:
            if kw:
                self.pages[page_id].on_show(**kw)
        else:
            self.nav.blockSignals(True)
            self.nav.setCurrentRow(row)
            self.nav.blockSignals(False)
            page = self.pages[page_id]
            if self.current and self.current is not page:
                self.current.on_hide()
            self.stack.setCurrentWidget(page)
            self.current = page
            page.on_show(**kw)
        self.bring_up()

    def refresh_current(self):
        self.ctx.store.refresh_all()
        if self.current:
            self.current.on_show()

    def bring_up(self):
        self.show()
        self.setWindowState(self.windowState() & ~Qt.WindowState.WindowMinimized)
        self.raise_()
        self.activateWindow()

    # -- status ------------------------------------------------------------------
    def on_state(self, st):
        svc = st.get("service") or {}
        if svc.get("failed"):
            self.sb_service.set("router failed", W.RED)
        elif svc.get("active"):
            self.sb_service.set("router running", W.GREEN)
        else:
            self.sb_service.set("router stopped", W.GREY)
        self.update_job_status()

    def update_job_status(self):
        job = self.ctx.cli.running_job()
        lock = (self.ctx.store.state or {}).get("lock") or {}
        if job:
            self.sb_job.setText("%s · %s" % (job.title, W.human_duration(job.elapsed)))
            if job.progress and job.progress[1]:
                self.sb_progress.setVisible(True)
                self.sb_progress.setRange(0, 1000)
                self.sb_progress.setValue(int(1000 * min(job.progress[0], job.progress[1]) / job.progress[1]))
            else:
                self.sb_progress.setVisible(True)
                self.sb_progress.setRange(0, 0)
        else:
            self.sb_progress.setVisible(False)
            if lock.get("held"):
                self.sb_job.setText("Busy elsewhere: halo %s (pid %s)" % (lock.get("command"), lock.get("pid")))
            else:
                pending = sum(1 for j in self.ctx.cli.jobs if j.state == "queued")
                self.sb_job.setText("%d queued" % pending if pending else "")
        ticking = self.on_screen and (job is not None or any(j.state == "queued" for j in self.ctx.cli.jobs))
        if ticking and not self.job_timer.isActive():
            self.job_timer.start()
        elif not ticking and self.job_timer.isActive():
            self.job_timer.stop()

    def job_failed(self, job):
        msg = job.error_text() or "exited with code %s" % job.rc
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle(job.title)
        box.setText("%s failed." % job.title)
        box.setInformativeText(msg)
        box.setDetailedText("\n".join(e.get("msg", str(e)) for e in job.events[-40:]) + "\n" + "\n".join(
            job.stderr[-20:]))
        show = box.addButton("Show activity", QMessageBox.ButtonRole.ActionRole)
        box.addButton(QMessageBox.StandardButton.Close)
        box.exec()
        wanted = box.clickedButton() is show
        box.deleteLater()
        if wanted:
            self.show_page("activity")

    def ask_run_when_free(self, job):
        """A job hit another halo command's lock: run it when that finishes?"""
        lock = (self.ctx.store.state or {}).get("lock") or {}
        who = "halo %s (pid %s)" % (lock.get("command"), lock.get("pid")) if lock.get("held") else \
            "another halo command"
        return W.confirm(self, "halo is busy", "%s could not start: %s is running. Run it when that finishes?" % (
            job.title, who), danger=False, ok_text="Run when free")

    def on_job_finished(self, job):
        self.update_job_status()
        if job.quiet or not job.queued or self.ctx.stopping(job):
            return
        long_job = job.elapsed > 20 or job.progress is not None
        if long_job and (not self.isVisible() or not self.isActiveWindow()):
            ok = job.state == "done"
            self.tray.notify(job.title, "finished" if ok else "failed: %s" % job.error_text(), ok)

    # -- window lifecycle ---------------------------------------------------------
    def is_on_screen(self):
        """Shown, not minimised, and exposed. Plasma on Wayland may minimise
        a window without telling it (no state change, no hide event); the
        compositor then stops exposing it, which Qt does report."""
        if not self.isVisible() or self.isMinimized():
            return False
        handle = self.windowHandle()
        return handle is None or handle.isExposed()

    def update_intervals(self):
        """Poll fast while the window is on screen, slowly from the tray, and
        tell the current page when it goes off screen or comes back, so log
        followers and charts run only while someone can see them."""
        visible = self.is_on_screen()
        self.ctx.store.set_interval(5000 if visible else 30000)
        self.ctx.router.set_interval(2000 if visible else 10000)
        self.ctx.telemetry.set_interval(1000 if visible else 10000)
        if visible != self.on_screen:
            self.on_screen = visible
            if self.current:
                if visible:
                    self.current.on_show()
                else:
                    # Minimised, covered or in the tray: pages stop their
                    # followers (the log stream, for one).
                    self.current.on_hide()
        self.update_job_status()

    def changeEvent(self, ev):
        super().changeEvent(ev)
        if ev.type() in (QEvent.Type.WindowStateChange, QEvent.Type.ActivationChange):
            self.update_intervals()
        elif getattr(ev.type(), "value", ev.type()) == THEME_CHANGE:
            # The desktop's font or colours changed (not only light/dark).
            theme.THEME.desktop_changed()

    def eventFilter(self, obj, ev):
        if obj is self._filtered and ev.type() == QEvent.Type.Expose:
            # Exposed or not any more; Qt has updated isExposed() already.
            QTimer.singleShot(0, self.update_intervals)
        return super().eventFilter(obj, ev)

    def showEvent(self, ev):
        super().showEvent(ev)
        handle = self.windowHandle()
        if handle is not None and handle is not self._filtered:
            handle.installEventFilter(self)
            self._filtered = handle
        self.update_intervals()

    def hideEvent(self, ev):
        super().hideEvent(ev)
        self.update_intervals()

    def closeEvent(self, ev):
        if self.ctx.quitting:
            ev.accept()
        elif self.tray.available:
            self.tray.hint_once()
            ev.ignore()
            self.hide()
        else:
            ev.ignore()
            self.ctx.quit()


class Tray:
    """System tray icon: status at a glance, quick actions, notifications."""

    def __init__(self, ctx):
        self.ctx = ctx
        self.available = QSystemTrayIcon.isSystemTrayAvailable()
        self.icon = None
        self.hinted = False
        self.look = ("#7f8c8d", False)      # (colour, busy) the icon shows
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
            color = "#da4453"
        elif svc.get("active"):
            color = "#27ae60" if loaded else "#3daee9"
        else:
            color = "#7f8c8d"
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


def _private_dir(path):
    """Whether `path` is a directory only this user can enter."""
    import stat
    try:
        st = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISDIR(st.st_mode) and st.st_uid == os.getuid() and not st.st_mode & 0o077


def instance_dir():
    """Where the instance socket and lock live: a folder no other user can
    write to, so nobody can take the name first and keep the app from
    starting. $XDG_RUNTIME_DIR when it is private (it is, under systemd),
    else a 0700 folder in halo's config folder."""
    run = os.environ.get("XDG_RUNTIME_DIR") or ""
    if run and os.path.isabs(run) and _private_dir(run):
        return run
    d = os.path.join(paths.config_dir(), ".gui-run")
    try:
        os.makedirs(d, mode=0o700, exist_ok=True)
        if not os.path.islink(d) and os.stat(d).st_uid == os.getuid():
            os.chmod(d, 0o700)
    except OSError:
        pass
    return d


def instance_name():
    # One window per halo setup: a second launch against the same config
    # brings it forward, one against a different config (a test sandbox,
    # another XDG_CONFIG_HOME) gets its own. An absolute path: a bare name
    # would put the socket in the shared /tmp.
    import hashlib
    tag = hashlib.sha1(paths.config_dir().encode()).hexdigest()[:8]
    return os.path.join(instance_dir(), "halo-gui-%d-%s" % (os.getuid(), tag))


def send_to_running(msg):
    """Send one line to the running instance; False when none is listening."""
    sock = QLocalSocket()
    sock.connectToServer(instance_name())
    if not sock.waitForConnected(300):
        return False
    sock.write((msg + "\n").encode())
    sock.waitForBytesWritten(300)
    sock.disconnectFromServer()
    return True


def quit_running():
    """halo gui --quit: ask the running app to quit (it confirms if work is pending)."""
    if send_to_running("quit"):
        print("asked the halo GUI to quit")
    else:
        print("halo GUI is not running")
    return 0


def show_message(page):
    """The line a second launch sends: "show <page> <token>".

    The page may be empty. The token is the XDG activation token this launch
    got from the desktop (Plasma's launcher sets XDG_ACTIVATION_TOKEN): on
    Wayland the compositor lets only a window holding one take the focus."""
    token = os.environ.get("XDG_ACTIVATION_TOKEN", "").strip()
    msg = "show %s" % (page or "")
    return msg + " " + token if token and " " not in token else msg


def instance_lock():
    """Held while a launch decides whether it is the first: two launches at
    once must not both remove the other's socket and listen."""
    return QLockFile(instance_name() + ".lock")


def single_instance(page):
    """Return a server if this is the first instance; otherwise poke it and return None."""
    from .cli import debug
    lock = instance_lock()
    # A crashed launch's lock is stale once its pid is gone; QLockFile sees that.
    locked = lock.tryLock(5000)
    if not locked:
        debug("instance lock busy; going on without it")
    try:
        if send_to_running(show_message(page)):
            return None
        name = instance_name()
        # Nobody answered, so a socket left behind is a dead instance's.
        QLocalServer.removeServer(name)
        server = QLocalServer()
        # Only this user may connect (the folder is private too).
        server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
        if not server.listen(name):
            # Lost a race after all (without the lock): the winner takes it.
            if send_to_running(show_message(page)):
                return None
            sys.stderr.write("halo gui: cannot listen on %s: %s; a second launch will open another window\n"
                             % (name, server.errorString()))
        return server
    finally:
        if locked:
            lock.unlock()


def serve(server, handle):
    """Read each connection's line without blocking, then hand it to
    handle(text) and free the connection."""

    def accept():
        while server.hasPendingConnections():
            conn = server.nextPendingConnection()
            if conn is None:
                break
            buf = bytearray()
            done = []

            def finish(c=conn, b=buf, d=done):
                if not d:
                    d.append(True)
                    text = bytes(b).decode("utf-8", "replace")
                    c.deleteLater()
                    if text.strip():
                        handle(text)

            def read(c=conn, b=buf):
                b.extend(bytes(c.readAll()))
                if b"\n" in b:
                    finish()

            conn.readyRead.connect(read)
            conn.disconnected.connect(lambda c=conn, b=buf: (b.extend(bytes(c.readAll())), finish()))
            read()           # it may have arrived before the connect

    server.newConnection.connect(accept)
    return accept


def on_message(ctx, text):
    """Act on a line from another launch: "show [page] [token]" or "quit"."""
    from .cli import debug
    msg = text.strip().split(" ")
    window = ctx.window
    if msg[:1] == ["quit"]:
        debug("another launch asked to quit")
        # Pending work makes quit() ask; show the window so the question is seen.
        if ctx.cli.pending():
            window.bring_up()
        ctx.quit()
        return
    page = msg[1] if len(msg) > 1 else None
    token = msg[2] if len(msg) > 2 else ""
    if token:
        # Qt's Wayland backend activates with this token, then forgets it.
        os.environ["XDG_ACTIVATION_TOKEN"] = token
    debug("second launch asked for", page or "the window")
    if page:
        window.show_page(page)
    else:
        window.bring_up()


def desktop_entry_installed():
    dirs = [os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")]
    dirs += (os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share").split(":")
    return any(os.path.isfile(os.path.join(d, "applications", "halo.desktop")) for d in dirs if d)


def install_excepthook():
    """Report errors in slots instead of letting PyQt6 abort the process."""
    import traceback

    seen = set()        # each distinct error is shown once; a timer slot that keeps failing
    showing = []        # would otherwise reopen the box on every tick

    def hook(kind, value, tb):
        text = "".join(traceback.format_exception(kind, value, tb))
        sys.stderr.write(text)
        app = QApplication.instance()
        if app and not showing and text not in seen:
            seen.add(text)
            showing.append(True)
            try:
                error_box(text)
            finally:
                showing.clear()

    sys.excepthook = hook
    return hook


def error_box(text):
    box = QMessageBox(QMessageBox.Icon.Critical, "halo GUI error",
                      "Something went wrong in the halo GUI. halo itself is unaffected.")
    box.setDetailedText(text)
    box.exec()


def main(args):
    install_excepthook()
    QApplication.setApplicationName("halo")
    # Claim the desktop entry only when it exists: on Plasma, Qt registers the
    # name with the desktop portal, which rejects an app ID it cannot find
    # ("App info not found for 'halo'"). halo gui --install-desktop adds it.
    if desktop_entry_installed():
        QApplication.setDesktopFileName("halo")
    app = QApplication(sys.argv[:1])
    app.setWindowIcon(app_icon())
    theme.apply(app)
    app.setQuitOnLastWindowClosed(False)

    server = single_instance(args.page)
    if server is None:
        return 0

    cli = HaloCli(app)
    store = StateStore(cli)
    router = Router(store)
    telemetry = Telemetry()
    ctx = Ctx(cli, store, router, telemetry)
    tray = Tray(ctx)
    window = MainWindow(ctx, tray)

    # Out of the socket's signal before acting: "quit" may ask a question.
    serve(server, lambda text: QTimer.singleShot(0, lambda: on_message(ctx, text)))

    def about_to_quit():
        # Anything still running when Qt quits for another reason (session
        # end) is stopped cleanly rather than SIGKILLed when the objects go
        # away. After ctx.quit this does nothing: shutdown() runs once.
        ctx.quitting = True
        cli.shutdown()
        from . import core
        core.wait_idle()

    app.aboutToQuit.connect(about_to_quit)
    store.refresh_all()
    if args.tray and tray.available:
        window.update_intervals()
    else:
        window.show()
        if args.page:
            window.show_page(args.page)
    return app.exec()
