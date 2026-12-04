from PyQt6.QtWidgets import QListWidget, QPlainTextEdit, QSplitter

from .. import widgets as W
from . import Page

TOPICS = [
    ("Overview", []),
    ("setup", ["setup"]), ("doctor", ["doctor"]), ("tune", ["tune"]), ("update", ["update"]),
    ("config", ["config"]), ("start / stop / restart", ["start"]), ("status", ["status"]), ("state", ["state"]),
    ("logs", ["logs"]), ("enable / disable", ["enable"]), ("load / unload", ["load"]), ("bench", ["bench"]),
    ("bench-ctx", ["bench-ctx"]), ("telemetry", ["telemetry"]), ("top", ["top"]), ("monitor", ["monitor"]),
    ("history", ["history"]), ("guard", ["guard"]), ("gui", ["gui"]), ("opencode-config", ["opencode-config"]),
    ("ask", ["ask"]), ("image", ["image"]), ("video", ["video"]), ("mode", ["mode"]), ("swarm", ["swarm"]), ("apikey / expose", ["apikey"]), ("export", ["export"]), ("mcp", ["mcp"]),
    ("slots", ["slots"]), ("profile", ["profile"]), ("plan", ["plan"]), ("usage", ["usage"]),
    ("completions", ["completions"]), ("version", ["version"]),
    ("models", ["models"]),
] + [("models " + s, ["models", s]) for s in (
    "list", "options", "select", "search", "add", "forget", "refresh", "upgrades", "pull", "rm", "disk", "clean",
    "discover", "info", "readme", "quants", "spec", "flags")] + [("uninstall", ["uninstall"]), ("json", ["json"])]


class HelpPage(Page):
    id = "help"
    title = "Help"
    icon = "help-contents"

    def __init__(self, ctx):
        super().__init__(ctx)
        self.add(W.dim_label("The CLI's own help. Every change in this window runs these commands for you."))
        split = QSplitter()
        self.list = QListWidget()
        for label, _args in TOPICS:
            self.list.addItem(label)
        self.list.currentRowChanged.connect(self.show_topic)
        split.addWidget(self.list)
        self.text = QPlainTextEdit()
        self.text.setReadOnly(True)
        self.text.setFont(W.mono_font())
        split.addWidget(self.text)
        split.setSizes([200, 700])
        self.add(split, 1)

    def on_show(self):
        if self.list.currentRow() < 0:
            self.list.setCurrentRow(0)

    def show_topic(self, row):
        if row < 0:
            return
        args = ["help"] + TOPICS[row][1]

        self._asked = row

        def done(text, job, asked=row):
            if asked == self._asked:      # ignore an older topic answering late
                self.text.setPlainText(text or job.error_text())

        self.ctx.cli.text(args, done)
