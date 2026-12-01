"""halo's look: shadcn/ui-style design tokens rendered as one Qt stylesheet.

Modes: "system" (light or dark, following the desktop), "light", "dark",
and "native" (the desktop's own style, e.g. Breeze, exactly as before).
The choice is kept in QSettings (halo/gui.conf); HALO_GUI_THEME overrides it.

Themed modes run on Fusion (the one style that honours every stylesheet
rule) with a matching palette, so widgets the stylesheet doesn't reach, and
the charts that paint from the palette, still agree with it. Inter is
bundled (resources/fonts, OFL) and the icons are Lucide (resources/icons,
ISC), recoloured per theme by icons.py.
"""

import os
import stat
import sys
import tempfile

from PyQt6.QtCore import QObject, QSettings, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QFontDatabase, QImageReader, QPalette
from PyQt6.QtWidgets import QApplication, QStyleFactory

from . import paths

MODES = ("system", "light", "dark", "native")
MODE_NAMES = {"system": "System", "light": "Light", "dark": "Dark", "native": "Native (desktop style)"}

# Neutral palette (shadcn/ui "neutral" base colour).
TOKENS = {
    "light": {
        "bg": "#ffffff", "fg": "#0a0a0a",
        "card": "#ffffff", "popover": "#ffffff",
        "sidebar": "#fafafa",
        "muted": "#f5f5f5", "muted_fg": "#737373",
        "accent": "#f2f2f2", "accent_strong": "#e8e8e8",
        "border": "#e5e5e5", "input": "#e0e0e0", "input_bg": "#ffffff",
        "ring": "#a3a3a3",
        "primary": "#171717", "primary_fg": "#fafafa", "primary_hover": "#2e2e2e",
        "destructive": "#dc2626", "destructive_hover": "#b91c1c", "destructive_fg": "#ffffff",
        "selection": "#d4d4d4",
        "scroll": "#d4d4d4", "scroll_hover": "#a3a3a3",
    },
    "dark": {
        "bg": "#0a0a0a", "fg": "#fafafa",
        "card": "#121212", "popover": "#171717",
        "sidebar": "#111111",
        "muted": "#1f1f1f", "muted_fg": "#a1a1a1",
        "accent": "#232323", "accent_strong": "#2e2e2e",
        "border": "#262626", "input": "#333333", "input_bg": "#141414",
        "ring": "#737373",
        "primary": "#e5e5e5", "primary_fg": "#171717", "primary_hover": "#cfcfcf",
        "destructive": "#dc2626", "destructive_hover": "#ef4444", "destructive_fg": "#ffffff",
        "selection": "#404040",
        "scroll": "#333333", "scroll_hover": "#525252",
    },
}

# Status colours (Tailwind 600s on light, 400s on dark: readable as text and
# as chart lines on either background).
STATUS = {
    "light": {"green": "#059669", "orange": "#d97706", "red": "#dc2626",
              "blue": "#2563eb", "purple": "#7c3aed", "grey": "#71717a"},
    "dark": {"green": "#34d399", "orange": "#fbbf24", "red": "#f87171",
             "blue": "#60a5fa", "purple": "#a78bfa", "grey": "#a1a1aa"},
}
# The colours halo used before themes (they read on light and dark Breeze).
NATIVE_STATUS = {"green": "#27ae60", "orange": "#f39c12", "red": "#da4453",
                 "blue": "#3daee9", "purple": "#9b59b6", "grey": "#7f8c8d"}

FONT_FILES = ("Inter-Regular.ttf", "Inter-Medium.ttf", "Inter-SemiBold.ttf", "Inter-Bold.ttf")


def saved_mode():
    env = os.environ.get("HALO_GUI_THEME", "").strip().lower()
    if env in MODES:
        return env
    value = str(QSettings("halo", "gui").value("appearance/theme", "system") or "system")
    return value if value in MODES else "system"


def save_mode(mode):
    s = QSettings("halo", "gui")
    s.setValue("appearance/theme", mode)
    s.sync()


class Theme(QObject):
    """The app's current look. `changed` fires after every apply."""

    changed = pyqtSignal()

    def __init__(self):
        super().__init__()
        self.mode = "native"
        self.scheme = "light"         # what a themed mode resolved to
        self.t = TOKENS["light"]
        self._app = None
        self._native = None           # the desktop's style name, from before the first apply
        self._font_family = None
        self._asset_dir = None
        self._pending = False
        self.problem = ""             # why halo's look could not be used, if it could not
        self._watching = False
        self.base_style = None        # the style under the stylesheet: "fusion" or the desktop's

    # -- state ---------------------------------------------------------------
    def active(self):
        """True when halo's own look is on (not the desktop style)."""
        return self.mode != "native"

    def color(self, key):
        return QColor(self.t[key])

    def status(self, name):
        return (STATUS[self.scheme] if self.active() else NATIVE_STATUS)[name]

    # -- applying --------------------------------------------------------------
    def apply(self, app=None, mode=None):
        app = app or self._app or QApplication.instance()
        self._app = app
        if self._native is None:
            self._native = app.style().name()
            self.base_style = self._native
        if mode is not None:
            self.mode = mode if mode in MODES else "system"
        if not self._watching:
            self._watching = True
            app.styleHints().colorSchemeChanged.connect(self._scheme_changed)
        if self.mode != "native":
            self.problem = svg_problem()
            sheet = None
            if not self.problem:
                self.scheme = self._resolve(app)
                self.t = TOKENS[self.scheme]
                try:
                    sheet = self.stylesheet()
                except OSError as e:
                    self.problem = "cannot write the theme's images: %s" % e
            if self.problem:
                print("halo gui: using the desktop's style (%s)" % self.problem, file=sys.stderr)
                self.mode = "native"
        if self.mode == "native":
            app.setStyleSheet("")
            if self.base_style != self._native:
                style = QStyleFactory.create(self._native)
                if style is not None:
                    app.setStyle(style)
                self.base_style = self._native
            # Empty palette and the desktop's font: Qt goes back to the
            # desktop's current ones (not a copy from startup) and keeps
            # following them.
            app.setPalette(QPalette())
            app.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.GeneralFont))
            self.scheme = "dark" if app.palette().color(QPalette.ColorRole.Window).lightness() < 128 else "light"
            self.t = TOKENS[self.scheme]
        else:
            # app.style() is Qt's stylesheet wrapper once a stylesheet is set
            # (no name), so whether Fusion is on is kept here.
            if self.base_style != "fusion":
                app.setStyle(QStyleFactory.create("Fusion"))
                self.base_style = "fusion"
            app.setPalette(self.palette())
            app.setFont(self.font())
            app.setStyleSheet(sheet)
        self._recolor_status()
        self.changed.emit()

    def _resolve(self, app):
        if self.mode in ("light", "dark"):
            return self.mode
        return "dark" if app.styleHints().colorScheme() == Qt.ColorScheme.Dark else "light"

    def _scheme_changed(self, _scheme):
        self.desktop_changed()

    def desktop_changed(self):
        """The desktop's colour scheme, palette or font changed. System
        follows it; Native takes the new font and palette again (Qt stops
        following a font the app set) and recolours what reads the palette.
        Several notices for one change are answered once."""
        if self.mode not in ("system", "native") or self._pending:
            return
        self._pending = True

        def run():
            self._pending = False
            self.apply()
        QTimer.singleShot(0, run)

    def _recolor_status(self):
        # The module colours are shared QColor objects that pages pass around:
        # recolour them in place so every later use picks the new shade.
        from . import widgets as W
        for name in ("green", "orange", "red", "blue", "purple", "grey"):
            getattr(W, name.upper()).setRgba(QColor(self.status(name)).rgba())

    def font(self):
        if self._font_family is None:
            family = None
            for name in FONT_FILES:
                fid = QFontDatabase.addApplicationFont(paths.resource(os.path.join("fonts", name)))
                fams = QFontDatabase.applicationFontFamilies(fid) if fid >= 0 else []
                family = family or (fams[0] if fams else None)
            self._font_family = family or ""
        base = QFontDatabase.systemFont(QFontDatabase.SystemFont.GeneralFont)
        f = QFont(base)
        if self._font_family:
            f.setFamilies([self._font_family])
        size = base.pointSizeF()
        f.setPointSizeF(size if size > 0 else 10.0)
        f.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
        return f

    def palette(self):
        t = self.t
        p = QPalette()
        R = QPalette.ColorRole
        G = QPalette.ColorGroup
        roles = {
            R.Window: t["bg"], R.WindowText: t["fg"], R.Base: t["input_bg"], R.AlternateBase: t["muted"],
            R.ToolTipBase: t["primary"], R.ToolTipText: t["primary_fg"], R.PlaceholderText: t["muted_fg"],
            R.Text: t["fg"], R.Button: t["card"], R.ButtonText: t["fg"], R.BrightText: "#ffffff",
            R.Light: t["card"], R.Midlight: t["border"], R.Mid: t["input"], R.Dark: t["ring"], R.Shadow: "#000000",
            R.Highlight: t["selection"], R.HighlightedText: t["fg"],
            R.Link: STATUS[self.scheme]["blue"], R.LinkVisited: STATUS[self.scheme]["purple"],
            R.Accent: t["primary"],
        }
        for role, c in roles.items():
            p.setColor(role, QColor(c))
        for role in (R.WindowText, R.Text, R.ButtonText):
            p.setColor(G.Disabled, role, QColor(t["muted_fg"]))
        p.setColor(G.Disabled, R.Base, QColor(t["muted"]))
        p.setColor(G.Disabled, R.Button, QColor(t["muted"]))
        return p

    # -- stylesheet --------------------------------------------------------------
    def assets(self):
        """Small SVGs the stylesheet points at (check marks, arrows), in this
        scheme's colours, written to the user's cache. If that cannot be
        written (read-only, full), to a private folder for this user under
        the runtime or temporary directory instead."""
        from .icons import lucide_svg
        t = self.t
        files = {
            "check.svg": lucide_svg("check", t["primary_fg"], width=3),
            "chevron-down.svg": lucide_svg("chevron-down", t["muted_fg"]),
            "chevron-down-disabled.svg": lucide_svg("chevron-down", t["border"]),
            "chevron-up.svg": lucide_svg("chevron-up", t["muted_fg"]),
            "chevron-up-disabled.svg": lucide_svg("chevron-up", t["border"]),
            "radio.svg": ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16">'
                          '<circle cx="8" cy="8" r="3.5" fill="%s"/></svg>' % t["primary"]),
        }
        cache = os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
        try:
            return _write_assets(os.path.join(cache, "halo", "gui-theme", self.scheme), files)
        except OSError:
            if self._asset_dir is None:
                self._asset_dir = _private_dir()
            return _write_assets(os.path.join(self._asset_dir, self.scheme), files)

    def stylesheet(self):
        t = dict(self.t)
        # Quoted, so a cache path with a space or a parenthesis is one token
        # whatever Qt's CSS parser makes of unquoted ones.
        t.update({"a_" + k: '"%s"' % v.replace("\\", "\\\\").replace('"', '\\"')
                  for k, v in self.assets().items()})
        return QSS % t


def _write_assets(d, files):
    os.makedirs(d, exist_ok=True)
    out = {}
    for name, svg in files.items():
        path = os.path.join(d, name)
        data = svg.encode()
        try:
            with open(path, "rb") as fh:
                same = fh.read() == data
        except OSError:
            same = False
        if not same:
            tmp = path + ".tmp"
            with open(tmp, "wb") as fh:
                fh.write(data)
            os.replace(tmp, path)
        out[name.rsplit(".", 1)[0].replace("-", "_")] = path
    return out


def _private_dir():
    """A folder only this user can use, reused between runs: in
    $XDG_RUNTIME_DIR (emptied at logout), else the temporary directory.
    One that is not ours or is a symlink is never used."""
    base = os.environ.get("XDG_RUNTIME_DIR") or tempfile.gettempdir()
    d = os.path.join(base, "halo-gui-theme-%d" % os.getuid())
    try:
        os.mkdir(d, 0o700)
    except FileExistsError:
        pass
    st = os.lstat(d)
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
        return tempfile.mkdtemp(prefix="halo-gui-theme-")
    return d


def svg_problem():
    """Why halo's look cannot be drawn here, or "" if it can: its icons,
    check marks and arrows are SVG, which needs Qt's SVG module (qt6-svg)."""
    try:
        from PyQt6.QtSvg import QSvgRenderer  # noqa: F401
    except ImportError:
        return "PyQt6.QtSvg is missing; install qt6-svg"
    if b"svg" not in [bytes(f) for f in QImageReader.supportedImageFormats()]:
        return "Qt cannot read SVG images; install qt6-svg"
    return ""


QSS = """
* { outline: 0; }
QWidget { color: %(fg)s; }
QMainWindow, QDialog, QMessageBox { background: %(bg)s; }
QLabel { background: transparent; }
QLabel[muted="true"] { color: %(muted_fg)s; }
QLabel[role="page-title"] { font-size: 21px; font-weight: 600; padding-bottom: 2px; }
QLabel[role="card-title"] { font-weight: 600; }
QLabel:disabled { color: %(muted_fg)s; }

/* Sidebar */
#sidebar { background: %(sidebar)s; border-right: 1px solid %(border)s; }
#sidebarTitle { font-size: 15px; font-weight: 600; }
#sidebarVersion { color: %(muted_fg)s; font-size: 11px; }
QListWidget#nav { background: transparent; border: none; padding: 0 8px; }
QListWidget#nav::item { padding: 6px 8px; border-radius: 6px; color: %(fg)s; margin: 0; }
QListWidget#nav::item:hover { background: %(accent)s; }
QListWidget#nav::item:selected { background: %(accent_strong)s; color: %(fg)s; }

/* Buttons: outline by default; primary, destructive, ghost by property */
QPushButton, QToolButton {
    background: %(card)s; color: %(fg)s; border: 1px solid %(input)s; border-radius: 6px;
    padding: 5px 12px; min-height: 20px;
}
QToolButton { padding: 5px 8px; }
QPushButton:hover, QToolButton:hover { background: %(accent)s; }
QPushButton:pressed, QToolButton:pressed, QToolButton:checked { background: %(accent_strong)s; }
QPushButton:focus, QToolButton:focus { border-color: %(ring)s; }
QPushButton:disabled, QToolButton:disabled { color: %(muted_fg)s; background: %(muted)s; border-color: %(border)s; }
QPushButton[variant="primary"] { background: %(primary)s; color: %(primary_fg)s; border-color: %(primary)s; }
QPushButton[variant="primary"]:hover { background: %(primary_hover)s; border-color: %(primary_hover)s; }
QPushButton[variant="destructive"] {
    background: %(destructive)s; color: %(destructive_fg)s; border-color: %(destructive)s;
}
QPushButton[variant="destructive"]:hover { background: %(destructive_hover)s; border-color: %(destructive_hover)s; }
QPushButton[variant="outline"] { background: %(card)s; color: %(fg)s; border-color: %(input)s; }
QPushButton[variant="outline"]:hover { background: %(accent)s; }
QPushButton[variant="ghost"], QToolButton[variant="ghost"] { background: transparent; border-color: transparent; }
QPushButton[variant="ghost"]:hover, QToolButton[variant="ghost"]:hover { background: %(accent)s; }
QPushButton[variant]:disabled { color: %(muted_fg)s; background: %(muted)s; border-color: %(border)s; }
QPushButton::menu-indicator, QToolButton::menu-indicator {
    image: url(%(a_chevron_down)s); subcontrol-origin: padding; subcontrol-position: right center;
    width: 12px; height: 12px; right: 4px;
}
QToolButton[popupMode="2"] { padding-right: 20px; }

/* Inputs */
QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox, QDateTimeEdit {
    background: %(input_bg)s; border: 1px solid %(input)s; border-radius: 6px;
    padding: 4px 8px; min-height: 20px;
    selection-background-color: %(selection)s; selection-color: %(fg)s;
}
QPlainTextEdit, QTextEdit, QTextBrowser {
    background: %(input_bg)s; border: 1px solid %(input)s; border-radius: 8px; padding: 4px;
    selection-background-color: %(selection)s; selection-color: %(fg)s;
}
QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus, QDateTimeEdit:focus,
QPlainTextEdit:focus, QTextEdit:focus { border-color: %(ring)s; }
QLineEdit:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled, QComboBox:disabled,
QPlainTextEdit:disabled, QTextEdit:disabled { background: %(muted)s; color: %(muted_fg)s; border-color: %(border)s; }
QLineEdit[readOnly="true"] { background: %(muted)s; }
QComboBox { padding-right: 26px; combobox-popup: 0; }
QComboBox:hover, QLineEdit:hover, QSpinBox:hover, QDoubleSpinBox:hover { border-color: %(ring)s; }
QComboBox::drop-down {
    subcontrol-origin: padding; subcontrol-position: right center; width: 24px; border: none; background: transparent;
}
QComboBox::down-arrow { image: url(%(a_chevron_down)s); width: 14px; height: 14px; }
QComboBox::down-arrow:disabled { image: url(%(a_chevron_down_disabled)s); }
QComboBox QAbstractItemView {
    background: %(popover)s; border: 1px solid %(border)s; padding: 4px; outline: 0;
    selection-background-color: %(accent_strong)s; selection-color: %(fg)s;
}
QComboBox QAbstractItemView::item { min-height: 26px; padding: 0 8px; border: none; border-radius: 4px; }
QComboBox QAbstractItemView::item:hover { background: %(accent)s; }
QComboBox QAbstractItemView::item:selected { background: %(accent_strong)s; }
QSpinBox, QDoubleSpinBox { padding-right: 22px; }
QSpinBox::up-button, QDoubleSpinBox::up-button {
    subcontrol-origin: border; subcontrol-position: top right; width: 20px; border: none; background: transparent;
    margin-top: 2px; margin-right: 2px;
}
QSpinBox::down-button, QDoubleSpinBox::down-button {
    subcontrol-origin: border; subcontrol-position: bottom right; width: 20px; border: none; background: transparent;
    margin-bottom: 2px; margin-right: 2px;
}
QSpinBox::up-button:hover, QDoubleSpinBox::up-button:hover,
QSpinBox::down-button:hover, QDoubleSpinBox::down-button:hover { background: %(accent)s; border-radius: 4px; }
QSpinBox::up-arrow, QDoubleSpinBox::up-arrow { image: url(%(a_chevron_up)s); width: 11px; height: 11px; }
QSpinBox::down-arrow, QDoubleSpinBox::down-arrow { image: url(%(a_chevron_down)s); width: 11px; height: 11px; }
QSpinBox::up-arrow:disabled, QDoubleSpinBox::up-arrow:disabled { image: url(%(a_chevron_up_disabled)s); }
QSpinBox::down-arrow:disabled, QDoubleSpinBox::down-arrow:disabled { image: url(%(a_chevron_down_disabled)s); }

/* Check boxes and radio buttons */
QCheckBox, QRadioButton { spacing: 8px; background: transparent; }
QCheckBox::indicator, QRadioButton::indicator {
    width: 14px; height: 14px; border: 1px solid %(ring)s; background: %(input_bg)s;
}
QCheckBox::indicator { border-radius: 4px; }
QRadioButton::indicator { border-radius: 8px; }
QCheckBox::indicator:hover, QRadioButton::indicator:hover { border-color: %(fg)s; }
QCheckBox::indicator:checked { background: %(primary)s; border-color: %(primary)s; image: url(%(a_check)s); }
QRadioButton::indicator:checked { border-color: %(primary)s; image: url(%(a_radio)s); }
QCheckBox::indicator:disabled, QRadioButton::indicator:disabled { border-color: %(border)s; background: %(muted)s; }
QCheckBox::indicator:checked:disabled { background: %(ring)s; border-color: %(ring)s; }
QCheckBox:disabled, QRadioButton:disabled { color: %(muted_fg)s; }

/* Cards and group boxes */
QFrame[card="true"] { background: %(card)s; border: 1px solid %(border)s; border-radius: 12px; }
QGroupBox {
    background: %(card)s; border: 1px solid %(border)s; border-radius: 10px;
    margin-top: 22px; padding: 10px 8px 8px 8px;
}
QGroupBox::title {
    subcontrol-origin: margin; subcontrol-position: top left; left: 2px; padding: 0 2px 4px 2px;
    font-weight: 600; color: %(fg)s;
}

/* Tabs: the underline style */
QTabWidget::pane { border: none; border-top: 1px solid %(border)s; top: -1px; padding-top: 10px; }
QTabWidget::tab-bar { left: 0; }
QTabBar { background: transparent; }
QTabBar::tab {
    background: transparent; color: %(muted_fg)s; border: none; border-bottom: 2px solid transparent;
    padding: 6px 2px 7px 2px; margin-right: 18px; font-weight: 500;
}
QTabBar::tab:hover { color: %(fg)s; }
QTabBar::tab:selected { color: %(fg)s; border-bottom: 2px solid %(fg)s; }
QTabBar::tab:disabled { color: %(border)s; }

/* Tables, trees and lists */
QTableView, QTreeView, QListView {
    background: %(card)s; alternate-background-color: %(card)s; border: 1px solid %(border)s; border-radius: 8px;
    gridline-color: transparent; selection-background-color: %(accent_strong)s; selection-color: %(fg)s;
}
QTableView::item, QTreeView::item { padding: 2px 4px; border: none; border-bottom: 1px solid %(border)s; }
QListView::item { padding: 4px 6px; border-radius: 6px; }
QTableView::item:hover, QTreeView::item:hover, QListView::item:hover { background: %(accent)s; }
QTableView::item:selected, QTreeView::item:selected, QListView::item:selected {
    background: %(accent_strong)s; color: %(fg)s;
}
QTableView QComboBox { padding: 1px 6px; padding-right: 22px; min-height: 18px; border-radius: 5px; }
QTableView QPushButton, QTableView QToolButton { padding: 2px 8px; min-height: 18px; border-radius: 5px; }
QTableView QToolButton[popupMode="2"] { padding-right: 18px; }
QHeaderView { background: transparent; border: none; }
QHeaderView::section {
    background: %(card)s; color: %(muted_fg)s; font-weight: 500; border: none;
    border-bottom: 1px solid %(border)s; padding: 6px 6px;
}
QHeaderView::section:first { border-top-left-radius: 8px; }
QHeaderView::section:last { border-top-right-radius: 8px; }
QTableCornerButton::section { background: %(card)s; border: none; }
QTreeView::branch { background: transparent; }

/* Scroll bars */
QScrollBar:vertical { background: transparent; width: 10px; margin: 2px 2px 2px 0; }
QScrollBar:horizontal { background: transparent; height: 10px; margin: 0 2px 2px 2px; }
QScrollBar::handle:vertical { background: %(scroll)s; border-radius: 4px; min-height: 28px; }
QScrollBar::handle:horizontal { background: %(scroll)s; border-radius: 4px; min-width: 28px; }
QScrollBar::handle:hover { background: %(scroll_hover)s; }
QScrollBar::add-line, QScrollBar::sub-line { width: 0; height: 0; border: none; background: none; }
QScrollBar::add-page, QScrollBar::sub-page { background: none; }
QAbstractScrollArea::corner { background: transparent; }
QScrollArea { background: transparent; border: none; }
QScrollArea > QWidget > QWidget { background: transparent; }

/* Progress, splitters, status bar */
QProgressBar {
    background: %(muted)s; border: none; border-radius: 4px; text-align: center; color: %(fg)s;
    font-size: 11px; min-height: 14px; max-height: 14px;
}
QProgressBar::chunk { background: %(primary)s; border-radius: 4px; }
QSplitter::handle { background: transparent; }
QSplitter::handle:vertical { height: 10px; }
QSplitter::handle:horizontal { width: 10px; }
QStatusBar { background: %(sidebar)s; border-top: 1px solid %(border)s; color: %(muted_fg)s; }
QStatusBar::item { border: none; }
QStatusBar QLabel { color: %(muted_fg)s; padding: 0 4px; }

/* Menus and tooltips */
QMenu { background: %(popover)s; border: 1px solid %(border)s; padding: 4px; }
QMenu::item { padding: 6px 14px 6px 8px; border-radius: 4px; background: transparent; }
QMenu::item:selected { background: %(accent_strong)s; color: %(fg)s; }
QMenu::item:disabled { color: %(muted_fg)s; }
QMenu::icon { padding-left: 8px; }
QMenu::separator { height: 1px; background: %(border)s; margin: 4px 2px; }
QToolTip {
    background: %(primary)s; color: %(primary_fg)s; border: 1px solid %(primary)s; border-radius: 6px; padding: 4px 8px;
}
QDialogButtonBox QPushButton { min-width: 64px; }
"""

THEME = Theme()


def apply(app=None, mode=None):
    """Apply a mode (default: the saved one) to the application."""
    THEME.apply(app, saved_mode() if mode is None else mode)
    return THEME
