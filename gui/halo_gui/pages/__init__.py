"""Pages of the main window. Each page is one area of the CLI."""

from PyQt6.QtWidgets import QScrollArea, QVBoxLayout, QWidget

from .. import widgets as W


class Page(QWidget):
    id = ""
    title = ""
    icon = ""
    scrollable = False

    def __init__(self, ctx, parent=None):
        super().__init__(parent)
        self.ctx = ctx
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        inner = QWidget()
        self.body = QVBoxLayout(inner)
        self.body.setContentsMargins(24, 18, 24, 16)
        self.body.setSpacing(12)
        if self.scrollable:
            area = QScrollArea()
            area.setWidgetResizable(True)
            area.setFrameShape(QScrollArea.Shape.NoFrame)
            area.setWidget(inner)
            outer.addWidget(area)
        else:
            outer.addWidget(inner)
        self.header = W.heading(self.title, 1.5, "page-title")
        self.body.addWidget(self.header)

    def add(self, w, stretch=0):
        if isinstance(w, QWidget):
            self.body.addWidget(w, stretch)
        else:
            self.body.addLayout(w, stretch)
        return w

    def on_show(self):
        """Called each time the page becomes visible."""

    def on_hide(self):
        """Called when another page is shown."""
