import os

from PyQt6.QtWidgets import QCheckBox, QLabel

from .. import paths
from .. import widgets as W
from . import Page


class SetupPage(Page):
    id = "setup"
    title = "Setup and update"
    icon = "system-software-update"

    def __init__(self, ctx):
        super().__init__(ctx)
        card = W.Card("This installation")
        self.facts = QLabel()
        self.facts.setWordWrap(True)
        card.add(self.facts)
        self.add(card)

        setup = W.Card("Setup")
        setup.add(W.dim_label(
            "Builds llama.cpp with Vulkan (5-15 minutes), downloads llama-swap, writes the systemd user unit and "
            "installs the catalog. Never calls sudo and never writes outside your home directory. Missing "
            "packages are reported with the pacman line to run yourself."))
        self.with_hf = QCheckBox("Also install the Hugging Face CLI into halo's private venv (--with-hf)")
        setup.add(self.with_hf)
        self.with_whisper = QCheckBox("Also build whisper.cpp for speech-to-text slots (--with-whisper)")
        setup.add(self.with_whisper)
        self.with_sd = QCheckBox("Also build stable-diffusion.cpp for image and video slots (--with-sd)")
        setup.add(self.with_sd)
        setup.add(W.hbox(W.button("Run setup", self.run_setup, "run-build", variant="primary"),
                         W.button("Build only the checked extras", self.run_extras, "run-build",
                                  "Add speech, images or video to an existing setup without rebuilding llama.cpp")))
        self.add(setup)

        update = W.Card("Update")
        update.add(W.dim_label(
            "Rebuilds llama.cpp from the latest upstream commit and downloads the latest llama-swap. Each is checked "
            "against your router config first; if a check fails, the working binaries are kept. The previous "
            "commit is recorded as last-known-good, so a bad upstream commit can be rolled back."))
        self.update_status = W.dim_label("")
        update.add(self.update_status)
        self.rollback_btn = W.button("Roll back llama.cpp", self.run_rollback, "edit-undo",
                                     "Rebuild the last commit that built (halo update --rollback)")
        self.rollback_btn.setEnabled(False)
        self.checked = False
        update.add(W.hbox(W.button("Check for updates", self.check, "view-refresh"),
                          W.button("Update now", self.run_update, "system-software-update"), self.rollback_btn))
        self.add(update)

        uninstall = W.Card("Uninstall")
        uninstall.add(W.dim_label(
            "uninstall.sh asks before each group and can keep your downloaded weights. Run it in a terminal:"))
        self.uninstall = QLabel()
        self.uninstall.setTextInteractionFlags(self.uninstall.textInteractionFlags())
        uninstall.add(self.uninstall)
        self.add(uninstall)

        self.console = W.JobConsole()
        self.add(self.console, 1)
        ctx.store.state_changed.connect(self.on_state)

    def on_state(self, st):
        v = st.get("version") or {}
        bins = st.get("binaries") or {}
        p = st.get("paths") or {}
        rows = [
            ("halo", "%s  <span style='color:gray'>%s</span>" % (v.get("version"), v.get("path"))),
            ("llama.cpp", v.get("llama_cpp_sha") or "not built"),
            ("last known good", v.get("last_known_good") or "–"),
            ("llama-swap", v.get("llama_swap_version") or "not installed"),
            ("binaries", " · ".join("%s %s" % (k, "✓" if ok else "✗") for k, ok in bins.items())),
            ("Hugging Face CLI", st.get("hf_cli") or "not found — run setup with --with-hf"),
            ("data", p.get("data_dir")),
            ("config", p.get("config_dir")),
        ]
        self.facts.setText("<table cellspacing=4>" + "".join(
            "<tr><td style='color:gray'>%s</td><td>%s</td></tr>" % r for r in rows) + "</table>")
        self.uninstall.setText("<code>bash %s/uninstall.sh</code> &nbsp; (add --dry-run to preview, "
                               "--keep-models to keep weights)" % os.path.dirname(os.path.realpath(paths.halo_bin())))

    def on_show(self):
        if not self.checked:
            self.checked = True
            self.check()

    def check(self):
        self.update_status.setText("Checking for updates…")

        def got(d):
            lc, ls = d.get("llama_cpp") or {}, d.get("llama_swap") or {}
            parts = []
            if not lc.get("built", lc.get("local") is not None):
                parts.append("llama.cpp: not built" + ("; first: %s" % lc["problem"] if lc.get("problem") else ""))
            elif lc.get("local") is None:
                parts.append("llama.cpp: installed, commit unknown"
                             + ("; %s" % lc["problem"] if lc.get("problem") else ""))
            elif lc.get("problem"):
                parts.append("llama.cpp: %s" % lc["problem"])
            elif lc.get("remote") is None:
                parts.append("llama.cpp: newest commit unknown")
            else:
                parts.append("llama.cpp: %s" % ("update available (%s → %s)" % (lc["local"][:10], lc["remote"][:10])
                                                 if lc.get("update") else "up to date (%s)" % lc["local"][:10]))
            if ls.get("local"):
                parts.append("llama-swap: %s" % ("update available (%s → %s)" % (ls["local"], ls.get("remote"))
                                                  if ls.get("update") else "up to date (%s)" % ls["local"]))
            if lc.get("can_rollback"):
                parts.append("rollback target: %s" % (lc.get("last_known_good") or "")[:10])
            self.rollback_btn.setEnabled(bool(lc.get("can_rollback")))
            self.update_status.setText(" · ".join(parts))

        self.ctx.cli.read(["update", "--check"], got, lambda j: self.update_status.setText(j.error_text()))

    def run_rollback(self):
        if W.confirm(self, "Roll back", "Rebuild llama.cpp at the last commit that built? This takes a few "
                     "minutes; a running router restarts afterwards.", danger=False, ok_text="Roll back"):
            self.ctx.run(["update", "--rollback", "--yes"], "Roll back llama.cpp", on_done=lambda j: self.check(),
                         on_job=self.console.show_job)

    def run_setup(self):
        args = ["setup"] + (["--with-hf"] if self.with_hf.isChecked() else []) + (
            ["--with-whisper"] if self.with_whisper.isChecked() else []) + (
            ["--with-sd"] if self.with_sd.isChecked() else [])
        self.ctx.run(args, "Setup", on_job=self.console.show_job)

    def run_extras(self):
        args = (["--whisper-only"] if self.with_whisper.isChecked() else []) + (
            ["--sd-only"] if self.with_sd.isChecked() else [])
        if not args:
            W.info(self, "Build extras", "Tick whisper.cpp, stable-diffusion.cpp, or both first.")
            return
        self.ctx.run(["setup"] + args, "Build " + " and ".join(a[2:].replace("-only", "") for a in args),
                     on_job=self.console.show_job)

    def run_update(self):
        if W.confirm(self, "Update", "Rebuild llama.cpp from the latest source and download the latest llama-swap? "
                     "Nothing is replaced unless the new ones pass halo's checks. A running router restarts afterwards.", danger=False, ok_text="Update"):
            self.ctx.run(["update"], "Update llama.cpp and llama-swap", on_job=self.console.show_job)
