"""Appearance: themes, icons, the Appearance menu, dialogs and rich text.

Part of the GUI smoke test: run tests/test_gui_smoke.py, which imports the
check_*.py files in order. They share one app, window and sandbox, and later
ones build on what earlier ones did (slots added, settings saved, ctx.run
replaced by a recorder), so run the whole test, not a file on its own.
"""

from harness import *

print("Appearance")
import glob
import re as _re

from halo_gui import icons as I
from halo_gui import theme as TH
from PyQt6.QtCore import QSettings
from PyQt6.QtGui import QPalette
from PyQt6.QtWidgets import QLabel, QToolButton

# The window above was built without theme.apply (main() calls it), so the
# pages were first exercised in the plain desktop style.
t("pages above ran unthemed", TH.THEME.mode == "native" and not app.styleSheet())
native_style = app.style().name()
native_green = W.GREEN.name()
native_window = app.palette().color(QPalette.ColorRole.Window).name()
missing = [v for v in I.LUCIDE.values() if not os.path.exists(I.lucide_path(v))]
t("every mapped icon is bundled", not missing, missing)
used = set()
for path in glob.glob(os.path.join(REPO, "gui", "halo_gui", "**", "*.py"), recursive=True):
    src = open(path, encoding="utf-8").read()
    used |= set(_re.findall(r'\bicon\("([a-z][a-z0-9-]*)"', src))
    used |= set(_re.findall(r'^\s+icon = "([a-z][a-z0-9-]*)"', src, _re.M))
    used |= set(_re.findall(r'"(dialog-[a-z-]+)"', src))
    used |= set(_re.findall(r'W\.action\(\w+, "([a-z][a-z0-9-]*)"', src))
used |= {w.property("haloIcon") for w in QApplication.allWidgets() if w.property("haloIcon")}
unmapped = sorted(n for n in used if n not in I.LUCIDE and not os.path.exists(I.lucide_path(n)))
t("every icon the app names has a Lucide drawing", not unmapped, unmapped)
for mode in ("light", "dark"):
    TH.apply(app, mode)
    QTest.qWait(50)
    th = TH.THEME
    t("%s: Fusion with the stylesheet" % mode,
      TH.THEME.base_style == "fusion" and "QPushButton" in app.styleSheet(), TH.THEME.base_style)
    t("%s: palette from the tokens" % mode,
      app.palette().color(QPalette.ColorRole.Window).name() == th.t["bg"], app.palette().color(QPalette.ColorRole.Window).name())
    t("%s: the stylesheet's images exist" % mode, all(os.path.exists(p) for p in th.assets().values()))
    t("%s: Inter is loaded" % mode, "Inter" in app.font().family() or "Inter" in "".join(app.font().families()),
      app.font().families())
    t("%s: status colours recoloured in place" % mode, W.GREEN.name() == TH.STATUS[mode]["green"], W.GREEN.name())
    pm = I.icon("edit-delete").pixmap(16, 16)
    img = pm.toImage()
    t("%s: a Lucide icon draws" % mode, not pm.isNull() and any(
        img.pixelColor(x, y).alpha() > 0 for x in range(16) for y in range(16)))
    nav_ok = all(not win.nav.item(i).icon().isNull() for i in range(win.nav.count()))
    t("%s: every page has a navigation icon" % mode, nav_ok)
    badge = win.sb_service
    t("%s: badges are tinted" % mode, "rgba(" in badge.styleSheet(), badge.styleSheet())
    for pid in win.order:          # every page lays out and paints under the stylesheet
        win.show_page(pid)
        win.pages[pid].grab()
    win.show_page("dashboard")
# Without Qt's SVG support (qt6-svg is optional on Arch) the app falls
# back to the desktop's style instead of failing or drawing blank ticks.
real_svg_problem = TH.svg_problem
TH.svg_problem = lambda: "PyQt6.QtSvg is missing; install qt6-svg"
TH.apply(app, "dark")
t("no SVG support: the desktop's style, not a broken theme",
  TH.THEME.mode == "native" and not app.styleSheet() and "qt6-svg" in TH.THEME.problem)
t("no SVG support: the Appearance menu says why",
  win.appearance_note.isVisible() and "qt6-svg" in win.appearance_note.text(), win.appearance_note.text())
TH.svg_problem = real_svg_problem
# Startup as main() does it: no saved choice means "system", themed.
TH.apply(app)
t("no saved choice: follows the system, themed", TH.THEME.mode == "system" and TH.THEME.active()
  and "QPushButton" in app.styleSheet(), TH.THEME.mode)
# A cache path with a space and parentheses still themes the app (the
# image paths are quoted; Qt 6.12 copes either way, older parsers may not).
probe = QLabel("probe")
probe.setProperty("muted", True)
old_cache = os.environ.get("XDG_CACHE_HOME")
os.environ["XDG_CACHE_HOME"] = os.path.join(sb, "cache dir (odd)")
TH.apply(app, "light")
probe.ensurePolished()
t("a cache path with spaces keeps the stylesheet",
  'url("' in app.styleSheet() and probe.palette().color(QPalette.ColorRole.WindowText).name() == TH.TOKENS["light"]["muted_fg"],
  probe.palette().color(QPalette.ColorRole.WindowText).name())
# An unwritable cache: images go to a private temporary folder.
blocker = os.path.join(sb, "not-a-dir")
open(blocker, "w").close()
os.environ["XDG_CACHE_HOME"] = blocker
TH.apply(app, "dark")
t("an unwritable cache still themes the app", TH.THEME.active() and all(
    os.path.exists(p) for p in TH.THEME.assets().values()), TH.THEME.problem)
if old_cache is None:
    os.environ.pop("XDG_CACHE_HOME")
else:
    os.environ["XDG_CACHE_HOME"] = old_cache
probe.deleteLater()
# Menus made with W.action redraw their icons when they open.
win.show_page("slots")
QTest.qWait(300)
slots_page = win.pages["slots"]
btn = next((slots_page.table.cellWidget(0, c) for c in range(slots_page.table.columnCount())
            if isinstance(slots_page.table.cellWidget(0, c), QToolButton)), None)
named = [a for a in btn.menu().actions() if a.property("haloIcon")] if btn else []
def ink(qicon):
    """The colour an icon is drawn in: its most opaque pixel."""
    img = qicon.pixmap(24, 24).toImage()
    best = max(((img.pixelColor(x, y)) for x in range(24) for y in range(24)), key=lambda c: c.alpha())
    best.setAlpha(255)
    return best.name()
if named:
    TH.apply(app, "dark")
    btn.menu().aboutToShow.emit()
    dark_ink = ink(named[0].icon())
    TH.apply(app, "light")
    btn.menu().aboutToShow.emit()
    t("a slot's menu icons follow a theme change",
      dark_ink == TH.TOKENS["dark"]["fg"] and ink(named[0].icon()) == TH.TOKENS["light"]["fg"],
      (dark_ink, ink(named[0].icon())))
else:
    t("a slot's menu icons follow a theme change", False, "no Actions menu with named icons")
win.show_page("dashboard")
# The sidebar's menu saves the choice and applies it.
win.appearance_actions["dark"].trigger()
QTest.qWait(50)
t("the appearance menu applies and saves",
  TH.THEME.mode == "dark" and QSettings("halo", "gui").value("appearance/theme") == "dark"
  and TH.saved_mode() == "dark")
os.environ["HALO_GUI_THEME"] = "light"
t("HALO_GUI_THEME overrides the saved choice", TH.saved_mode() == "light")
os.environ.pop("HALO_GUI_THEME")
win.appearance_actions["native"].trigger()
QTest.qWait(50)
t("native restores the desktop style",
  app.style().name() == native_style and not app.styleSheet() and W.GREEN.name() == native_green,
  (app.style().name(), W.GREEN.name()))
t("native badges are solid again", "rgba(" not in win.sb_service.styleSheet())
dims = [w for w in QApplication.allWidgets() if isinstance(w, QLabel) and w.property("muted")]
t("native dim labels take the desktop's dim colour", dims and all(
    w.palette().color(QPalette.ColorRole.WindowText) == app.palette().color(QPalette.ColorRole.PlaceholderText)
    for w in dims))
# A desktop theme change (font, colours) in Native re-reads them, once.
applied = []
TH.THEME.changed.connect(lambda: applied.append(1))
from PyQt6.QtCore import QEvent

for _ in range(3):
    QApplication.sendEvent(win, QEvent(QEvent.Type(A.THEME_CHANGE)))
QTest.qWait(50)
t("a desktop theme change re-applies Native once", len(applied) == 1 and TH.THEME.mode == "native", applied)
t("native uses the desktop's own palette",
  app.palette().color(QPalette.ColorRole.Window).name() == native_window,
  app.palette().color(QPalette.ColorRole.Window).name())
QSettings("halo", "gui").remove("appearance/theme")

print("Dialogs and rich text")
from halo_gui.dialogs import TextInputDialog as _TID
from PyQt6.QtWidgets import QDialogButtonBox as _BB

TH.apply(app, "light")
dlg = _TID("Save profile", "Name", "e.g. battery", win)
dlg.show()
QTest.qWait(50)
box = dlg.findChild(_BB)
roles = {box.buttonRole(b): b.property("variant") for b in box.buttons()}
t("a dialog's OK is its primary button, Cancel is not",
  roles.get(_BB.ButtonRole.AcceptRole) == "primary" and roles.get(_BB.ButtonRole.RejectRole) is None, roles)
dlg.close()
chat_tab = win.pages["chat"].chat
css = chat_tab.view.document().defaultStyleSheet()
t("chat code blocks and thinking use the theme's colours",
  TH.TOKENS["light"]["muted"] in css and "td.think" in css, css)

# Links carry no colour of their own, so they follow the theme.
link_html = W.markdown_html("[docs](http://example.org)")
t("Markdown links take the theme's link colour", "<a " in link_html and "color:#" not in link_html, link_html)
t("runs of spaces in Markdown are kept", "white-space: pre-wrap" in W.rich_css())
# A finished Compare pane recolours on a theme change.
from PyQt6.QtWidgets import QTextBrowser as _TB

cmp_tab = win.pages["chat"].compare
pane_view = _TB()
cmp_tab.panes["probe"] = {"view": pane_view, "stat": QLabel(), "text": "```\ncode\n```",
                          "reasoning": "hmm", "running": False}
cmp_tab._render(cmp_tab.panes["probe"])
TH.apply(app, "dark")
t("a finished Compare pane takes the new theme's colours",
  TH.TOKENS["dark"]["muted"] in pane_view.document().defaultStyleSheet(), pane_view.document().defaultStyleSheet())
del cmp_tab.panes["probe"]
# The primary OK button carries no desktop icon drawn for an outline button.
dlg = _TID("Save profile", "Name", "", win)
dlg.show()
QTest.qWait(50)
ok_btn = next(b for b in dlg.findChild(_BB).buttons() if dlg.findChild(_BB).buttonRole(b) == _BB.ButtonRole.AcceptRole)
t("the primary OK button has no stray icon", ok_btn.icon().isNull())
dlg.close()
TH.apply(app, "native")
t("Native: thinking is shaded too", "td.think { background-color: #" in W.rich_css(), W.rich_css())
