"""Small widgets shared by the pages. Charts are drawn with QPainter; this
machine's PyQt6 has no QtCharts."""

import html
import time

from PyQt6.QtCore import QPointF, QRectF, QSize, Qt
from PyQt6.QtGui import QBrush, QColor, QFont, QFontDatabase, QIcon, QPainter, QPainterPath, QPalette, QPen
from PyQt6.QtWidgets import (
    QApplication,
    QDialog,
    QDialogButtonBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

# --- formatting --------------------------------------------------------------


def human_bytes(n):
    if n is None:
        return "?"
    n = float(n)
    for unit, size in (("T", 1 << 40), ("G", 1 << 30), ("M", 1 << 20), ("K", 1 << 10)):
        if n >= size:
            return "%.1f%s" % (n / size, unit)
    return "%dB" % n


def human_duration(s):
    if s is None:
        return "?"
    s = int(s)
    if s < 60:
        return "%ds" % s
    if s < 3600:
        return "%dm %02ds" % (s // 60, s % 60)
    return "%dh %02dm" % (s // 3600, (s % 3600) // 60)


def human_count(n):
    if n is None:
        return "-"
    n = float(n)
    for unit, size in (("B", 1e9), ("M", 1e6), ("K", 1e3)):
        if n >= size:
            return "%.1f%s" % (n / size, unit)
    return "%d" % n


def mono_font():
    return QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)


# Accent colours that read on both light and dark Breeze.
GREEN = QColor("#27ae60")
ORANGE = QColor("#f39c12")
RED = QColor("#da4453")
BLUE = QColor("#3daee9")
PURPLE = QColor("#9b59b6")
GREY = QColor("#7f8c8d")


def dim_color(widget):
    return widget.palette().color(QPalette.ColorRole.PlaceholderText)


# --- layout helpers ----------------------------------------------------------


def heading(text, size=1.25, role=None):
    """A bold label, size times the normal text. role ("page-title",
    "card-title") lets halo's look size it from the stylesheet instead."""
    label = QLabel(text)
    label.setIndent(0)
    f = label.font()
    f.setPointSizeF(f.pointSizeF() * size)
    f.setWeight(QFont.Weight.DemiBold)
    label.setFont(f)
    if role:
        label.setProperty("role", role)
    return label


def dim_label(text="", wrap=True):
    label = QLabel(text)
    label.setWordWrap(wrap)
    pal = label.palette()
    pal.setColor(QPalette.ColorRole.WindowText, dim_color(label))
    label.setPalette(pal)
    label.setProperty("muted", True)     # the stylesheet's colour, which follows theme changes
    label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    return label


def hbox(*widgets, stretch=True, margin=0):
    box = QHBoxLayout()
    box.setContentsMargins(margin, margin, margin, margin)
    for w in widgets:
        if w is None:
            box.addStretch(1)
        elif isinstance(w, QWidget):
            box.addWidget(w)
        else:
            box.addLayout(w)
    if stretch and None not in widgets:
        box.addStretch(1)
    return box


def button(text, slot=None, icon=None, tip=None, variant=None):
    """A push button. variant: "primary" (the page's main action),
    "destructive", "ghost" or None (outline); only halo's look shows it."""
    b = QPushButton(text)
    if variant:
        b.setProperty("variant", variant)
    if icon:
        set_icon(b, icon)
    if slot:
        b.clicked.connect(slot)
    if tip:
        b.setToolTip(tip)
    return b


def icon_color(w):
    """The colour a button's icon is drawn in: its text colour, per variant."""
    from .theme import THEME
    variant = w.property("variant")
    if variant == "primary":
        return THEME.t["primary_fg"]
    if variant == "destructive":
        return THEME.t["destructive_fg"]
    return None


def set_variant(w, variant):
    """Change a button's variant after it was created: the stylesheet only
    reads a property when the widget is polished, so polish it again."""
    w.setProperty("variant", variant)
    w.style().unpolish(w)
    w.style().polish(w)
    name = w.property("haloIcon")
    if name:
        set_icon(w, name)


def set_icon(w, name):
    """Give a button a named icon that follows theme changes."""
    from .icons import icon
    w.setProperty("haloIcon", name)
    w.setIcon(icon(name, icon_color(w)))


def tone(name):
    """A status colour (green, orange, red, blue, purple, grey) for rich text,
    in the current theme's shade."""
    from .theme import THEME
    return THEME.status(name)


def retint():
    """After a theme change: redraw named icons, badges and dim labels in the
    new colours (the stylesheet colours dim labels; the native look reads
    the palette colour they were given, so give them the current one)."""
    from .icons import icon
    dim = QApplication.palette().color(QPalette.ColorRole.PlaceholderText)
    for w in QApplication.allWidgets():
        name = w.property("haloIcon")
        if name and hasattr(w, "setIcon"):
            w.setIcon(icon(name, icon_color(w)))
        if isinstance(w, Badge):
            w.set(w.text(), w.color)
        elif isinstance(w, QLabel) and w.property("muted"):
            pal = w.palette()
            pal.setColor(QPalette.ColorRole.WindowText, dim)
            w.setPalette(pal)


def action(menu, name, text, slot):
    """A menu item with a named icon; menus made with themed_menu() redraw
    it in the current theme each time they open."""
    from .icons import icon
    a = menu.addAction(icon(name), text, slot)
    a.setProperty("haloIcon", name)
    return a


def themed_menu(menu):
    def retint_actions():
        from .icons import icon
        for a in menu.actions():
            name = a.property("haloIcon")
            if name:
                a.setIcon(icon(name))
    menu.aboutToShow.connect(retint_actions)
    return menu


class Card(QFrame):
    """A framed group with a title."""

    def __init__(self, title=None, parent=None):
        super().__init__(parent)
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self.setProperty("card", True)
        self.layout_ = QVBoxLayout(self)
        self.layout_.setContentsMargins(16, 12, 16, 14)
        self.layout_.setSpacing(8)
        if title:
            self.title = heading(title, 1.05, "card-title")
            self.layout_.addWidget(self.title)

    def add(self, w):
        if isinstance(w, QWidget):
            self.layout_.addWidget(w)
        else:
            self.layout_.addLayout(w)
        return w


def table(headers, stretch_col=None):
    t = QTableWidget(0, len(headers))
    t.setHorizontalHeaderLabels(headers)
    t.verticalHeader().setVisible(False)
    t.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
    t.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
    t.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
    t.setAlternatingRowColors(True)
    t.setWordWrap(False)
    h = t.horizontalHeader()
    h.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
    if stretch_col is not None:
        h.setSectionResizeMode(stretch_col, QHeaderView.ResizeMode.Stretch)
    else:
        h.setStretchLastSection(True)
    return t


def cell(text, data=None, align=None, color=None, tip=None):
    item = QTableWidgetItem("" if text is None else str(text))
    if data is not None:
        item.setData(Qt.ItemDataRole.UserRole, data)
    if align == "right":
        item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
    if color is not None:
        item.setForeground(QBrush(color))
    if tip:
        item.setToolTip(tip)
    return item


def row_key(t, r):
    """What identifies row r: its first cell's data, else that cell's text."""
    item = t.item(r, 0) if r >= 0 else None
    if item is None:
        return None
    data = item.data(Qt.ItemDataRole.UserRole)
    return data if data is not None else item.text()


def fill_table(t, rows):
    """rows: lists of cell() items or plain values.

    The selected record stays selected: rows are written unsorted and a
    sorted table sorts again, so the same row number can be another record.
    The selection follows the first column's key (cell data, else text) and
    is cleared when that record is gone, so a button acting on the selected
    row never acts on a different one. A table that sorts keeps sorting."""
    sorting = t.isSortingEnabled()
    key = row_key(t, t.currentRow())
    t.setSortingEnabled(False)
    t.setRowCount(len(rows))
    for r, row in enumerate(rows):
        for c, v in enumerate(row):
            if isinstance(v, QWidget):
                # Styled first: the column is sized from its size hint,
                # which the stylesheet's padding changes.
                v.ensurePolished()
                t.setCellWidget(r, c, v)
            else:
                t.setItem(r, c, v if isinstance(v, QTableWidgetItem) else cell(v))
    if sorting:
        t.setSortingEnabled(True)
    if key is None:
        return
    found = next((r for r in range(t.rowCount()) if row_key(t, r) == key), -1)
    if found < 0:
        t.clearSelection()
        t.setCurrentCell(-1, -1)
    elif found != t.currentRow():
        t.selectRow(found)


# --- charts --------------------------------------------------------------------


class Sparkline(QWidget):
    """A filled line of recent values."""

    def __init__(self, color=BLUE, maximum=None, minimum=0.0, height=42, parent=None):
        super().__init__(parent)
        self.color = color if isinstance(color, QColor) else QColor(color)   # shared colours follow the theme
        self.maximum = maximum
        self.minimum = minimum
        self.values = []
        self.setMinimumHeight(height)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def sizeHint(self):
        return QSize(160, self.minimumHeight())

    def set_values(self, values):
        self.values = list(values)
        self.update()

    def paintEvent(self, _ev):
        vals = [v for v in self.values if v is not None]
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect()).adjusted(1, 2, -1, -2)
        grid = QColor(dim_color(self))
        grid.setAlpha(60)
        p.setPen(QPen(grid, 1))
        p.drawLine(r.bottomLeft(), r.bottomRight())
        if len(vals) < 2:
            return
        top = self.maximum if self.maximum is not None else max(vals) * 1.15 or 1
        bottom = self.minimum
        span = (top - bottom) or 1
        n = len(self.values)
        path = QPainterPath()
        started = False
        for i, v in enumerate(self.values):
            if v is None:
                continue
            x = r.left() + r.width() * i / max(1, n - 1)
            y = r.bottom() - r.height() * (min(max(v, bottom), top) - bottom) / span
            if not started:
                path.moveTo(x, r.bottom())
                path.lineTo(x, y)
                started = True
            else:
                path.lineTo(x, y)
        line = QPainterPath(path)
        path.lineTo(path.currentPosition().x(), r.bottom())
        path.closeSubpath()
        fill = QColor(self.color)
        fill.setAlpha(50)
        p.fillPath(path, fill)
        p.setPen(QPen(self.color, 1.6))
        p.drawPath(line)


class Meter(QWidget):
    """A horizontal bar with a caption, e.g. GTT used of total."""

    def __init__(self, color=BLUE, parent=None):
        super().__init__(parent)
        self.color = color if isinstance(color, QColor) else QColor(color)   # shared colours follow the theme
        self.fraction = 0.0
        self.text = ""
        self.setMinimumHeight(22)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def set(self, fraction, text):
        self.fraction = max(0.0, min(1.0, fraction or 0.0))
        self.text = text
        self.update()

    def paintEvent(self, _ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        from .theme import THEME
        if THEME.active():
            bg = THEME.color("muted" if THEME.scheme == "dark" else "accent_strong")
            radius = 6
        else:
            bg = QColor(dim_color(self))
            bg.setAlpha(40)
            radius = 4
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(bg)
        p.drawRoundedRect(r, radius, radius)
        color = QColor(self.color)
        if self.fraction > 0.9:
            color = QColor(RED)        # copies: the module colours are shared
        elif self.fraction > 0.75:
            color = QColor(ORANGE)
        color.setAlpha(170)
        p.setBrush(color)
        p.drawRoundedRect(QRectF(r.left(), r.top(), r.width() * self.fraction, r.height()), radius, radius)
        p.setPen(self.palette().color(QPalette.ColorRole.WindowText))
        p.drawText(r.adjusted(8, 0, -8, 0), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, self.text)


class Chart(QWidget):
    """A time-series chart with axes, for the Telemetry and Bench pages.

    series: [(label, color, [(x, y), ...])]; x is a unix time or an index.
    """

    def __init__(self, title="", unit="", parent=None, time_axis=True, bars=False):
        super().__init__(parent)
        self.title = title
        self.unit = unit
        self.series = []
        self.time_axis = time_axis
        self.bars = bars
        self.labels = []          # x tick labels for bar charts
        self.y_max = None
        self.setMinimumHeight(170)

    def set_series(self, series, y_max=None, labels=None):
        self.series = series
        self.y_max = y_max
        self.labels = labels or []
        self.update()

    def paintEvent(self, _ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        fg = self.palette().color(QPalette.ColorRole.WindowText)
        dim = QColor(dim_color(self))
        fm = p.fontMetrics()
        left, top, right, bottom = 52, 22, 12, 24
        r = QRectF(left, top, self.width() - left - right, self.height() - top - bottom)
        p.setPen(fg)
        p.drawText(QRectF(0, 0, self.width(), top - 4), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                   "  " + self.title)
        pts = [(x, y) for _l, _c, s in self.series for x, y in s if y is not None]
        # Legend.
        lx = self.width() - right
        for label, color, _s in reversed(self.series):
            w = fm.horizontalAdvance(label) + 22
            lx -= w
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(color))
            p.drawRect(QRectF(lx, top / 2 - 4, 10, 8))
            p.setPen(fg)
            p.drawText(QPointF(lx + 14, top / 2 + 4), label)
        grid = QColor(dim)
        grid.setAlpha(50)
        if not pts:
            p.setPen(dim)
            p.drawText(r, Qt.AlignmentFlag.AlignCenter, "no data yet")
            return
        xs = [x for x, _ in pts]
        x0, x1 = min(xs), max(xs)
        y1 = self.y_max if self.y_max is not None else max(y for _, y in pts) * 1.15 or 1
        if x1 == x0:
            x1 = x0 + 1
        # Grid and y labels.
        for i in range(5):
            y = r.bottom() - r.height() * i / 4
            p.setPen(QPen(grid, 1))
            p.drawLine(QPointF(r.left(), y), QPointF(r.right(), y))
            p.setPen(dim)
            val = y1 * i / 4
            txt = ("%.0f" % val if y1 >= 10 else ("%.1f" % val if y1 >= 1 else "%.2f" % val)) + self.unit
            p.drawText(QRectF(0, y - 8, left - 6, 16), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, txt)
        # X labels.
        p.setPen(dim)
        if self.bars and self.labels:
            n = len(self.labels)
            for i, lab in enumerate(self.labels):
                x = r.left() + r.width() * (i + 0.5) / n
                p.drawText(QRectF(x - 60, r.bottom() + 4, 120, 16), Qt.AlignmentFlag.AlignHCenter, lab)
        elif self.time_axis:
            for i in range(5):
                t = x0 + (x1 - x0) * i / 4
                x = r.left() + r.width() * i / 4
                fmt = "%H:%M:%S" if x1 - x0 < 600 else ("%H:%M" if x1 - x0 < 86400 * 2 else "%d %b")
                # Keep the end labels inside the chart.
                box = QRectF(x - 40, r.bottom() + 4, 80, 16)
                align = Qt.AlignmentFlag.AlignHCenter
                if i == 4:
                    box = QRectF(x - 80, r.bottom() + 4, 80, 16)
                    align = Qt.AlignmentFlag.AlignRight
                p.drawText(box, align, time.strftime(fmt, time.localtime(t)))
        # Series.
        if self.bars:
            n = max(1, len(self.labels) or len(pts))
            k = len(self.series)
            for si, (_label, color, s) in enumerate(self.series):
                for x, y in s:
                    if y is None:
                        continue
                    slot_w = r.width() / n
                    bw = slot_w * 0.8 / k
                    bx = r.left() + slot_w * x + slot_w * 0.1 + bw * si
                    h = r.height() * min(y, y1) / y1
                    p.setPen(Qt.PenStyle.NoPen)
                    p.setBrush(QColor(color))
                    p.drawRect(QRectF(bx, r.bottom() - h, bw - 1, h))
            return
        for _label, color, s in self.series:
            path = QPainterPath()
            started = False
            for x, y in s:
                if y is None:
                    started = False
                    continue
                px = r.left() + r.width() * (x - x0) / (x1 - x0)
                py = r.bottom() - r.height() * min(y, y1) / y1
                if started:
                    path.lineTo(px, py)
                else:
                    path.moveTo(px, py)
                    started = True
            p.setPen(QPen(QColor(color), 1.6))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(path)


# --- text views --------------------------------------------------------------------


class LogView(QPlainTextEdit):
    """Read-only, monospace, capped so a long follow never eats memory."""

    def __init__(self, max_lines=5000, parent=None):
        super().__init__(parent)
        self.setReadOnly(True)
        self.setFont(mono_font())
        self.setMaximumBlockCount(max_lines)
        self.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.follow = True

    def add(self, text, color=None):
        bar = self.verticalScrollBar()
        at_end = bar.value() >= bar.maximum() - 4
        if color is None:
            self.appendPlainText(text)
        else:
            self.appendHtml('<span style="color:%s">%s</span>' % (QColor(color).name(),
                                                                   html.escape(text).replace(" ", "&nbsp;")))
        if self.follow and at_end:
            bar.setValue(bar.maximum())


EVENT_STYLE = {
    "say": (None, "==> "),
    "ok": (GREEN, "  [ ok ] "),
    "warn": (ORANGE, "  [warn] "),
    "bad": (RED, "  [fail] "),
    "error": (RED, "error: "),
    "note": (GREY, "  "),
    "stderr": (GREY, "  "),
    "text": (None, ""),
}


class JobConsole(LogView):
    """Shows a job's events as the CLI would print them."""

    def __init__(self, parent=None):
        super().__init__(parent=parent)
        self.job = None

    def show_job(self, job):
        if self.job is not None:
            try:
                self.job.message.disconnect(self.add_event)
            except TypeError:
                pass
        self.clear()
        self.job = job
        if job is None:
            return
        self.add("$ halo " + " ".join(job.args), GREY)
        for ev in job.events:
            self.add_event(ev)
        for line in job.stderr:
            self.add_event({"ev": "stderr", "msg": line})
        job.message.connect(self.add_event)

    def add_event(self, ev):
        kind = ev.get("ev")
        if kind in ("progress",):
            return
        if kind in EVENT_STYLE:
            color, prefix = EVENT_STYLE[kind]
            self.add(prefix + str(ev.get("msg", "")), color)
        elif kind == "done":
            rc = ev.get("rc")
            self.add("finished" if rc == 0 else "exited with code %s" % rc, GREEN if rc == 0 else RED)
        else:
            extra = {k: v for k, v in ev.items() if k != "ev"}
            self.add("  %s %s" % (kind, extra), BLUE)


def markdown_html(text):
    """Markdown to HTML via Qt, keeping the result inline-friendly."""
    import re

    from PyQt6.QtGui import QTextDocument
    doc = QTextDocument()
    doc.setMarkdown(text)
    out = doc.toHtml()
    m = re.search(r"<body[^>]*>(.*)</body>", out, re.S)
    if not m:
        return html.escape(text)
    # Qt writes the palette's link colour into each link; drop it so links
    # follow rich_css() (and a theme change) instead of the colour at render.
    return re.sub(r"(<a [^>]*>.*?</a>)",
                  lambda a: re.sub(r"\s*color:#[0-9a-fA-F]{6};", "", a.group(1)), m.group(1), flags=re.S)


def think_html(reasoning):
    """A model's thinking, as a shaded box above its answer (Qt's rich text
    has no left border, but a table cell takes a background)."""
    return ('<table width="100%%" cellspacing="0" cellpadding="8" class="think"><tr><td class="think">'
            "<i>Thinking</i><br>%s</td></tr></table>" % html.escape(reasoning).replace("\n", "<br>"))


def rich_css():
    """The stylesheet for chat and Markdown views: code blocks, tables and
    thinking in the theme's colours."""
    from .theme import THEME
    # pre-wrap as Qt's own Markdown view has it: runs of spaces are kept.
    keep = "p, li { white-space: pre-wrap; }"
    if not THEME.active():
        shade = QApplication.palette().color(QPalette.ColorRole.AlternateBase).name()
        link = QApplication.palette().color(QPalette.ColorRole.Link).name()
        return keep + " td.think { background-color: %s; color: gray; } a { color: %s; }" % (shade, link)
    t = THEME.t
    return (keep + " pre { background-color: %(muted)s; }"
            " table { border-color: %(border)s; border-style: solid; }"
            " td.think { background-color: %(muted)s; color: %(muted_fg)s; }"
            " a { color: %(link)s; }" % dict(t, link=THEME.status("blue")))


def set_rich_html(view, text):
    """setHtml with rich_css(): the stylesheet must be in place first."""
    view.document().setDefaultStyleSheet(rich_css())
    view.setHtml(text)


# --- dialogs -----------------------------------------------------------------------


def confirm(parent, title, text, details=None, danger=True, ok_text=None):
    box = QMessageBox(parent)
    box.setWindowTitle(title)
    box.setIcon(QMessageBox.Icon.Warning if danger else QMessageBox.Icon.Question)
    box.setText(text)
    if details:
        box.setDetailedText(details if isinstance(details, str) else "\n".join(details))
    ok = box.addButton(ok_text or ("Delete" if danger else "OK"), QMessageBox.ButtonRole.AcceptRole)
    set_variant(ok, "destructive" if danger else "primary")
    set_variant(box.addButton(QMessageBox.StandardButton.Cancel), "outline")
    box.setDefaultButton(QMessageBox.StandardButton.Cancel)
    box.exec()
    accepted = box.clickedButton() is ok
    box.deleteLater()
    return accepted


def info(parent, title, text):
    QMessageBox.information(parent, title, text)


def error(parent, title, text):
    QMessageBox.warning(parent, title, text)


def job_error(parent, job, fallback="", title=None):
    """Report a failed halo command, unless it was declined, is waiting for
    the lock, or was cancelled: that is not a failure worth a dialog."""
    if getattr(job, "not_run", False):
        return
    error(parent, title or job.title, job.error_text() or fallback or "%s failed (exit %s)" % (job.title, job.rc))


class Dialog(QDialog):
    """A dialog that frees itself once exec() returns (read its fields right
    after exec, not later). Without this every opened dialog stays alive as
    a child of its page."""

    def exec(self):
        result = super().exec()
        from PyQt6.QtCore import QTimer
        QTimer.singleShot(0, self.deleteLater)
        return result

    def showEvent(self, ev):
        # The button that accepts (OK, Save, Add) is the dialog's primary
        # action; marked once, not by focus, so it never changes as you tab.
        if not getattr(self, "_variants_set", False):
            self._variants_set = True
            for box in self.findChildren(QDialogButtonBox):
                for b in box.buttons():
                    if b.property("variant") is None and box.buttonRole(b) in (
                            QDialogButtonBox.ButtonRole.AcceptRole, QDialogButtonBox.ButtonRole.YesRole):
                        set_variant(b, "primary")
                        from .theme import THEME
                        if THEME.active() and not b.property("haloIcon"):
                            # The desktop's dialog-ok is drawn for an outline
                            # button and vanishes on the filled one.
                            b.setIcon(QIcon())
        super().showEvent(ev)


class TextDialog(Dialog):
    """Shows text (or Markdown) with Copy and an optional Save."""

    def __init__(self, title, text, parent=None, markdown=False, mono=True, save_name=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(820, 600)
        lay = QVBoxLayout(self)
        view = QTextEdit()
        view.setReadOnly(True)
        if markdown:
            set_rich_html(view, markdown_html(text))
        else:
            view.setPlainText(text)
            if mono:
                view.setFont(mono_font())
        lay.addWidget(view)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        copy = buttons.addButton("Copy", QDialogButtonBox.ButtonRole.ActionRole)
        copy.clicked.connect(lambda: QApplication.clipboard().setText(text))
        if save_name:
            save = buttons.addButton("Save as…", QDialogButtonBox.ButtonRole.ActionRole)
            save.clicked.connect(lambda: save_text(self, text, save_name))
        buttons.rejected.connect(self.reject)
        lay.addWidget(buttons)


def save_text(parent, text, suggested):
    from PyQt6.QtWidgets import QFileDialog
    path, _ = QFileDialog.getSaveFileName(parent, "Save as", suggested)
    if not path:
        return None
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)
    return path


class SearchBox(QLineEdit):
    def __init__(self, placeholder="Filter…", parent=None):
        super().__init__(parent)
        self.setPlaceholderText(placeholder)
        self.setClearButtonEnabled(True)


class Badge(QLabel):
    """A small coloured pill."""

    def __init__(self, text="", color=GREY, parent=None):
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.set(text, color)

    def set(self, text, color):
        from .theme import THEME
        c = QColor(color)
        self.color = color             # kept as given: retint() re-reads a shared colour
        # The status bar sets its badge on every state read: restyle only
        # when the text, colour or theme changed.
        key = (text, c.name(), THEME.active(), THEME.scheme)
        if key == getattr(self, "_key", None):
            return
        self._key = key
        self.setText(text)
        if THEME.active():
            # A tinted pill: the colour as text on a faint wash of itself.
            self.setStyleSheet(
                "QLabel { background: rgba(%d,%d,%d,%d); color: %s; border: 1px solid rgba(%d,%d,%d,%d);"
                " border-radius: 6px; padding: 1px 7px; font-weight: 500; }"
                % (c.red(), c.green(), c.blue(), 30 if THEME.scheme == "light" else 38, c.name(),
                   c.red(), c.green(), c.blue(), 70))
        else:
            self.setStyleSheet("QLabel { background: %s; color: white; border-radius: 8px; padding: 1px 8px; }"
                               % c.name())
        self.setVisible(bool(text))
