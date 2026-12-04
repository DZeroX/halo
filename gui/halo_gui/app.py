"""Main window, system tray, and the context every page shares."""

import os
import sys

from PyQt6.QtCore import QEvent, QSize, Qt, QTimer
from PyQt6.QtGui import QAction, QActionGroup, QKeySequence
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
    QVBoxLayout,
    QWidget,
)

from . import __version__, theme
from . import widgets as W
from .cli import EXIT_CONFIRM, HaloCli
from .icons import icon
from .instance import (  # noqa: F401 (also used from here by the tests)
    instance_lock,
    instance_name,
    on_message,
    quit_running,
    send_to_running,
    serve,
    show_message,
    single_instance,
)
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
from .tray import Tray, app_icon, status_icon  # noqa: F401 (status_icon: the tests)

# QEvent::ThemeChange: the desktop's font or colours changed. PyQt6's enum
# leaves it out, so it is compared by number.
THEME_CHANGE = 210

PAGES = [DashboardPage, SlotsPage, ChatPage, CatalogPage, HubPage, ActivityPage, DiskPage, LogsPage, ConfigPage,
         ProfilesPage, AccessPage, TelemetryPage, BenchPage, DoctorPage, TunePage, SetupPage, IntegrationsPage,
         HelpPage]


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
        for cls in PAGES:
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
        self._switch(self.pages[self.order[row]])

    def _switch(self, page, **kw):
        if self.current and self.current is not page:
            self.current.on_hide()
        self.stack.setCurrentWidget(page)
        self.current = page
        page.on_show(**kw)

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
            self._switch(self.pages[page_id], **kw)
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
