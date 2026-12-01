"""Icons by their freedesktop name.

In halo's own look they are Lucide line icons (resources/icons, ISC
licence) drawn in the theme's colours, sharp at any size; in the native look
they come from the desktop's icon theme, as before.
"""

import os
import re

from PyQt6.QtCore import QByteArray, QRectF, QSize, Qt
from PyQt6.QtGui import QIcon, QIconEngine, QPainter, QPixmap

try:                          # qt6-svg is optional on Arch; without it, the desktop's icons
    from PyQt6.QtSvg import QSvgRenderer
except ImportError:
    QSvgRenderer = None

from . import paths

# freedesktop icon name -> Lucide icon
LUCIDE = {
    "appearance": "sun-moon",
    "applications-science": "flask-conical",
    "application-exit": "log-out",
    "bookmarks": "bookmark",
    "configure": "sliders-horizontal",
    "dialog-error": "circle-x",
    "dialog-information": "info",
    "dialog-messages": "message-square",
    "dialog-ok": "check",
    "dialog-ok-apply": "check-check",
    "dialog-warning": "triangle-alert",
    "document-export": "file-output",
    "document-import": "file-input",
    "document-new": "file-plus",
    "document-open": "folder-open",
    "document-preview": "eye",
    "document-save": "save",
    "document-save-as": "save",
    "document-send": "send",
    "download": "download",
    "drive-harddisk": "hard-drive",
    "edit-clear": "eraser",
    "edit-clear-history": "history",
    "edit-copy": "copy",
    "edit-delete": "trash-2",
    "edit-find": "search",
    "edit-undo": "undo-2",
    "folder-open": "folder-open",
    "go-home": "layout-dashboard",
    "go-next": "chevron-right",
    "go-up": "arrow-up",
    "help-contents": "circle-question-mark",
    "insert-image": "image-plus",
    "internet-web-browser": "globe",
    "list-add": "plus",
    "list-remove": "minus",
    "media-eject": "power",
    "media-playback-start": "play",
    "media-playback-stop": "square",
    "media-seek-forward": "fast-forward",
    "network-connect": "key-round",
    "network-server": "blocks",
    "object-locked": "lock",
    "preferences-system": "settings",
    "process-stop": "circle-stop",
    "run-build": "hammer",
    "speedometer": "gauge",
    "system-software-update": "package",
    "text-x-log": "scroll-text",
    "tools-check-spelling": "stethoscope",
    "utilities-system-monitor": "activity",
    "view-catalog": "library-big",
    "view-list-details": "list",
    "view-process-tree": "layers",
    "view-refresh": "refresh-cw",
    "view-sort": "arrow-down-up",
    "video-x-generic": "film",
    "view-statistics": "chart-spline",
    "window": "app-window",
}

_svg_cache = {}


def lucide_path(name):
    return paths.resource(os.path.join("icons", name + ".svg"))


def lucide_svg(name, color, width=None):
    """A Lucide icon's SVG text in one colour (and optionally another stroke width)."""
    if name not in _svg_cache:
        with open(lucide_path(name), encoding="utf-8") as fh:
            _svg_cache[name] = re.sub(r"<!--.*?-->\s*", "", fh.read(), flags=re.S)
    svg = _svg_cache[name].replace("currentColor", color)
    if width is not None:
        svg = re.sub(r'stroke-width="[\d.]+"', 'stroke-width="%s"' % width, svg)
    return svg


class _Engine(QIconEngine):
    """Renders the SVG at whatever size is asked, in a colour per mode."""

    def __init__(self, name, colors):
        super().__init__()
        self.name = name
        self.colors = colors           # {QIcon.Mode: "#rrggbb"}
        self.renderers = {}

    def _renderer(self, mode):
        color = self.colors.get(mode) or self.colors[QIcon.Mode.Normal]
        r = self.renderers.get(color)
        if r is None:
            r = self.renderers[color] = QSvgRenderer(QByteArray(lucide_svg(self.name, color).encode()))
        return r

    def paint(self, painter, rect, mode, state):
        self._renderer(mode).render(painter, QRectF(rect))

    def pixmap(self, size, mode, state):
        return self.scaledPixmap(size, mode, state, 1.0)

    def scaledPixmap(self, size, mode, state, scale):
        pm = QPixmap(QSize(max(1, round(size.width() * scale)), max(1, round(size.height() * scale))))
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        self._renderer(mode).render(p, QRectF(0, 0, pm.width(), pm.height()))
        p.end()
        pm.setDevicePixelRatio(scale)
        return pm

    def actualSize(self, size, mode, state):
        return size

    def clone(self):
        return _Engine(self.name, dict(self.colors))

    def key(self):
        return "halo-lucide"


_icon_cache = {}


def icon(name, color=None, selected=None):
    """The icon for a freedesktop name: Lucide in halo's look, the desktop
    theme's otherwise. color/selected override the theme's text colours."""
    from .theme import THEME
    lucide = LUCIDE.get(name) or (name if os.path.exists(lucide_path(name)) else None)
    if not THEME.active() or not name or lucide is None or QSvgRenderer is None:
        return QIcon.fromTheme(name) if name else QIcon()
    t = THEME.t
    colors = {
        QIcon.Mode.Normal: color or t["fg"],
        QIcon.Mode.Active: color or t["fg"],
        QIcon.Mode.Selected: selected or color or t["fg"],
        QIcon.Mode.Disabled: t["ring"],
    }
    key = (lucide, tuple(sorted((m.value, c) for m, c in colors.items())))
    if key not in _icon_cache:
        _icon_cache[key] = QIcon(_Engine(lucide, colors))
    return _icon_cache[key]
