from PyQt6.QtWidgets import QApplication, QButtonGroup, QRadioButton

from .. import widgets as W
from . import Page

MODES = [("local", "This machine only", "127.0.0.1. Nothing else on the network can reach the router."),
         ("lan", "My network", "Every interface. Phones and other computers on your network can use the models; "
                               "an API key is required."),
         ("tailscale", "Tailscale", "Only your Tailscale network, from anywhere. Needs Tailscale up; an API key is "
                                    "required.")]


class AccessPage(Page):
    id = "access"
    title = "Access and API keys"
    icon = "network-server"
    scrollable = True

    def __init__(self, ctx):
        super().__init__(ctx)
        self.add(W.dim_label(
            "llama-swap starts processes on request, so anything that can reach it can make this machine load "
            "models. halo refuses to serve beyond this machine without an API key. Keys live in apikeys.env "
            "(readable only by you), never in the router config."))
        where = W.Card("Who can reach the router")
        self.group = QButtonGroup(self)
        for i, (mode, label, desc) in enumerate(MODES):
            rb = QRadioButton(label)
            rb.setProperty("mode", mode)
            self.group.addButton(rb, i)
            where.add(rb)
            where.add(W.dim_label("      " + desc))
        self.status = W.dim_label("")
        where.add(self.status)
        where.add(W.hbox(W.button("Apply", self.apply, "dialog-ok-apply")))
        self.add(where)

        keys = W.Card("API keys")
        self.table = W.table(["Name", ""], stretch_col=1)
        self.table.setMinimumHeight(140)
        keys.add(self.table)
        keys.add(W.hbox(W.button("New key…", self.new_key, "list-add"),
                        W.button("Copy selected", self.copy_key, "edit-copy"),
                        W.button("Revoke selected…", self.revoke, "edit-delete")))
        keys.add(W.dim_label("Clients send it as 'Authorization: Bearer <key>'. halo and this app use the first "
                             "key automatically. Changing keys or access restarts a running router."))
        self.add(keys)
        self.body.addStretch(1)
        self.keys = []
        self.state = {}

    def on_show(self):
        self.load()

    def load(self):
        self.ctx.cli.read(["expose"], self.got_expose)
        self.ctx.cli.read(["apikey", "list"], self.got_keys)

    def current_mode(self):
        d = self.state or {}
        listen = d.get("listen", "127.0.0.1")
        return "local" if d.get("local_only", True) else ("lan" if listen == "0.0.0.0" else "tailscale")

    def got_expose(self, d):
        self.state = d
        mode = self.current_mode()
        for b in self.group.buttons():
            b.setChecked(b.property("mode") == mode)
        self.status.setText("Listening on %s:%s · %d key(s)" % (d.get("listen", "127.0.0.1"), d.get("port"), d.get("keys", 0)))

    def got_keys(self, d):
        self.keys = d.get("keys") or []
        W.fill_table(self.table, [[W.cell(k), W.cell("required on every request")] for k in self.keys])

    def apply(self):
        b = self.group.checkedButton()
        if not b:
            return
        mode = b.property("mode")
        if mode == self.current_mode():
            # Applying the same mode would only restart the router for nothing.
            W.info(self, "Access", "The router already serves: %s." % b.text())
            return
        if mode != "local" and not self.keys:
            if not W.confirm(self, "API key needed", "Serving beyond this machine needs an API key. Create one now?",
                             danger=False, ok_text="Create key"):
                return
            self.ctx.run(["apikey", "new"], "Create an API key", on_done=lambda j: self.done(j))
        self.ctx.run(["expose", mode], "Serve on: %s" % b.text(), on_done=lambda j: self.done(j))

    def done(self, job):
        if job.rc != 0:
            W.error(self, job.title, job.error_text())
        new = next((e for e in job.events if e.get("ev") == "key"), None)
        if new:
            QApplication.clipboard().setText(new["key"])
            W.info(self, "New API key", "Key '%s' created and copied to the clipboard:\n\n%s" % (new["name"], new["key"]))
        self.load()

    def new_key(self):
        from ..dialogs import TextInputDialog
        dlg = TextInputDialog("New API key", "Name", "e.g. phone, laptop (optional)", self)
        if dlg.exec():
            args = ["apikey", "new"] + ([dlg.text()] if dlg.text() else [])
            self.ctx.run(args, "Create an API key", on_done=lambda j: self.done(j))

    def selected(self):
        r = self.table.currentRow()
        return self.keys[r] if 0 <= r < len(self.keys) else None

    def copy_key(self):
        name = self.selected()
        if name:
            self.ctx.cli.read(["apikey", "show", name], lambda d: QApplication.clipboard().setText(d["key"]))

    def revoke(self):
        name = self.selected()
        if name and W.confirm(self, "Revoke key", "Revoke '%s'? Clients using it stop working." % name,
                              ok_text="Revoke"):
            self.ctx.run(["apikey", "revoke", name, "--yes"], "Revoke key %s" % name, on_done=lambda j: self.done(j))
