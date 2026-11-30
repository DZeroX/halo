from PyQt6.QtWidgets import QApplication, QLabel, QPlainTextEdit

from .. import widgets as W
from . import Page


class TunePage(Page):
    id = "tune"
    title = "System tuning"
    icon = "preferences-system"
    scrollable = True

    def __init__(self, ctx):
        super().__init__(ctx)
        self.add(W.dim_label(
            "halo never applies any of this: it needs root, and changes your system. Read each item and its "
            "rollback, then run what you want yourself in a terminal."))
        self.items_box = self.add(W.Card())
        self.body.addStretch(1)
        self.loaded = False

    def on_show(self):
        if not self.loaded:
            self.ctx.cli.read(["tune"], self.render, self.failed)

    def clear(self):
        lay = self.items_box.layout_
        while lay.count():
            w = lay.takeAt(0).widget()
            if w:
                w.deleteLater()
        return lay

    def failed(self, job):
        # Say why the page is empty; the next visit tries again.
        lay = self.clear()
        msg = W.dim_label("Could not read the tuning report (halo tune): %s" % (
            job.error_text() or "exit %s" % job.rc))
        msg.setObjectName("tune-error")
        lay.addWidget(msg)
        lay.addWidget(W.button("Try again", self.on_show, "view-refresh"))

    def render(self, doc):
        self.loaded = True
        lay = self.clear()
        lay.addWidget(W.dim_label("Detected GTT right now: %s GiB." % doc.get("gtt_gib")))
        for it in doc.get("items") or []:
            card = W.Card(it["title"])
            if it.get("applied") is True:
                card.add(W.Badge("already in place", W.GREEN))
            card.add(W.dim_label(it.get("why") or ""))
            for opt in it.get("options") or []:
                card.add(QLabel("<b>%s</b>" % opt["label"]))
                if opt.get("detail"):
                    card.add(W.dim_label(opt["detail"]))
                text = "\n".join(opt.get("commands") or [])
                box = QPlainTextEdit(text)
                box.setReadOnly(True)
                box.setFont(W.mono_font())
                box.setFixedHeight(28 + 18 * len(opt.get("commands") or []))
                card.add(box)
                card.add(W.hbox(W.button("Copy", lambda _=False, t=text: QApplication.clipboard().setText(t),
                                         "edit-copy")))
            if it.get("rollback"):
                card.add(QLabel("<i>Rollback:</i> %s" % it["rollback"]))
            if it.get("verify"):
                card.add(QLabel("<i>Verify:</i> <code>%s</code>" % it["verify"]))
            lay.addWidget(card)
