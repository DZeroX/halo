"""The Images and Video tabs: sd-server's job API behind the router."""

import os
import re
import time

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QHBoxLayout,
    QPlainTextEdit,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from ... import widgets as W


class GenTab(QWidget):
    """Pictures or clips through sd-server's job API behind the router
    (/upstream/<slot>/sdcpp/v1/img_gen or vid_gen, then jobs/<id>), with the
    same request building and saving as `halo image` and `halo video`."""

    KIND = "image"
    SIZES = ["1024x1024", "1344x768", "768x1344", "1152x896", "896x1152", "1536x1536", "2048x2048",
             "768x768", "512x512"]
    WHAT = "image"

    def __init__(self, page):
        super().__init__()
        self.page = page
        self.ctx = page.ctx
        self.job = None
        self.body = None
        self.cancelled = False
        self.started = 0.0
        self.timer = QTimer(self)
        self.timer.setInterval(1000)
        self.timer.timeout.connect(self.poll)
        # Keeps the job's busy marker fresh from submit to finish: the first
        # request waits for the model to load, which may take minutes, and
        # the guard treats a marker older than 30 s as stale (gen.keep_busy
        # does the same for the CLI).
        self.heartbeat = QTimer(self)
        self.heartbeat.setInterval(10000)
        self.heartbeat.timeout.connect(self.beat)
        self.polling = False         # a poll is on its way
        self.poll_seq = 0
        self.fails = 0
        self.submit_reply = None
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 8, 0, 0)
        self.slot = QComboBox()
        self.size_box = QComboBox()
        self.size_box.setEditable(True)
        self.size_box.addItems(["model default"] + self.SIZES)
        self.steps = QSpinBox()
        self.steps.setRange(0, 200)
        self.steps.setSpecialValueText("steps: model")
        self.steps.setPrefix("steps ")
        self.seed = QSpinBox()
        self.seed.setRange(-1, 2147483647)
        self.seed.setValue(-1)
        self.seed.setSpecialValueText("seed: random")
        self.seed.setPrefix("seed ")
        lay.addLayout(W.hbox(W.dim_label("Model", wrap=False), self.slot, self.size_box, self.steps, self.seed,
                             *self.extra_controls(), None))
        self.prompt = QPlainTextEdit()
        self.prompt.setPlaceholderText(self.placeholder())
        self.prompt.setFixedHeight(80)
        lay.addWidget(self.prompt)
        self.negative = QPlainTextEdit()
        self.negative.setPlaceholderText("What to avoid (optional)")
        self.negative.setFixedHeight(40)
        lay.addWidget(self.negative)
        self.input_path = ""
        self.input_btn = W.button(self.input_label(), self.pick_input, "insert-image")
        self.go = W.button("Generate", self.generate, "media-playback-start", variant="primary")
        self.stop_btn = W.button("Cancel", self.cancel, "process-stop")
        self.stop_btn.setEnabled(False)
        self.setup_btn = W.button("Open Setup", lambda: self.ctx.go("setup"), "system-software-update")
        self.setup_btn.setVisible(False)
        self.folder_btn = W.button("Open folder", self.open_folder, "folder-open")
        # The studio (SwarmUI on ComfyUI) for working by hand; halo swarm
        # says how to install it when it is not.
        self.studio_btn = W.button("Open SwarmUI", self.open_studio, "internet-web-browser")
        self.studio_btn.setToolTip("SwarmUI on ComfyUI, with the same models: editing, inpainting, upscaling and "
                                   "ComfyUI's node editor. Opening it unloads the other modes.")
        lay.addLayout(W.hbox(self.go, self.stop_btn, self.input_btn, self.folder_btn, self.studio_btn,
                             self.setup_btn))
        # Progress and results get a full-width line of their own: beside the
        # buttons they wrapped into a narrow column.
        self.status = W.dim_label("")
        lay.addWidget(self.status)
        self.slot.currentIndexChanged.connect(lambda _i: self.check_server())
        self.build_output(lay)
        self.files = []
        self.note = W.dim_label("")
        lay.addWidget(self.note)

    # -- per-kind pieces ------------------------------------------------------
    def extra_controls(self):
        self.count = QSpinBox()
        self.count.setRange(1, 8)
        self.count.setPrefix("× ")
        return [self.count]

    def placeholder(self):
        return "Describe the image"

    def input_label(self):
        return "Start from picture…"

    def build_output(self, lay):
        from PyQt6.QtWidgets import QScrollArea
        area = QScrollArea()
        area.setWidgetResizable(True)
        self.gallery = QWidget()
        self.grid = QHBoxLayout(self.gallery)
        area.setWidget(self.gallery)
        lay.addWidget(area, 1)
        self.images = []

    def options(self):
        return {"n": self.count.value()}

    def show_result(self, files):
        from PyQt6.QtGui import QPixmap
        from PyQt6.QtWidgets import QLabel
        while self.grid.count():
            w = self.grid.takeAt(0).widget()
            if w:
                w.deleteLater()
        self.images = []
        for f in files:
            with open(f, "rb") as fh:
                data = fh.read()
            pm = QPixmap()
            pm.loadFromData(data)
            label = QLabel()
            label.setToolTip(f)
            label.setPixmap(pm.scaled(384, 384, Qt.AspectRatioMode.KeepAspectRatio,
                                      Qt.TransformationMode.SmoothTransformation))
            self.grid.addWidget(label)
            self.images.append(data)
        self.grid.addStretch(1)

    # -- shared ---------------------------------------------------------------
    def halo(self):
        from ...core import core
        c = core()
        if not c:
            return None, None
        from halo import gen
        return c[0].Halo({"json": True}), gen

    def fill_slots(self):
        names = [s["slot"] for s in self.ctx.store.slots() if not s.get("empty") and s.get("kind") == self.KIND]
        if names != [self.slot.itemText(i) for i in range(self.slot.count())] and not self.job:
            self.slot.clear()
            self.slot.addItems(names)
        if not self.job:
            self.go.setEnabled(bool(names))
        self.note.setText("" if names else (
            "No %s slot yet. On the Slots page: Add slot… → %s generation, pick a model (minimax-h3-image for "
            "pictures, hyperflow-h3-flash for video) and download it; then "
            "Setup → build stable-diffusion.cpp (halo setup --sd-only)." % (self.KIND, self.KIND.capitalize())))
        self.check_server()

    def slot_row(self):
        slot = self.slot.currentText()
        return self.ctx.store.slot(slot)

    def missing_server(self):
        return self.slot_row().get("server_missing")

    def check_server(self):
        """Say up front when stable-diffusion.cpp is not built, instead of failing on Generate."""
        missing = self.missing_server()
        self.setup_btn.setVisible(bool(missing))
        if missing:
            self.go.setEnabled(False)
            self.status.setText("%s generation needs stable-diffusion.cpp, which is not built yet. Open Setup, "
                                "tick stable-diffusion.cpp and press 'Build only the checked extras' "
                                "(or run: halo setup --sd-only). It takes a few minutes." % self.WHAT.capitalize())
        elif self.slot.count() and not self.job:
            self.go.setEnabled(True)
            if "needs stable-diffusion.cpp" in self.status.text():
                self.status.setText("")

    def pick_input(self):
        from PyQt6.QtWidgets import QFileDialog
        if self.input_path:
            self.input_path = ""
            self.input_btn.setText(self.input_label())
            return
        f, _ = QFileDialog.getOpenFileName(self, self.input_label().rstrip("…"), os.path.expanduser("~"),
                                           "Pictures (*.png *.jpg *.jpeg *.webp)")
        if f:
            self.input_path = f
            self.input_btn.setText("✕ " + os.path.basename(f))

    def open_studio(self):
        self.ctx.run(["swarm"], "Open SwarmUI (unloads the other modes)")

    def open_folder(self):
        from PyQt6.QtCore import QUrl
        from PyQt6.QtGui import QDesktopServices
        h, gen = self.halo()
        if h:
            d = gen.output_dir(h, self.KIND)
            os.makedirs(d, exist_ok=True)
            QDesktopServices.openUrl(QUrl.fromLocalFile(d))

    def generate(self):
        prompt = self.prompt.toPlainText().strip()
        slot = self.slot.currentText()
        if not prompt or not slot or self.job:
            return
        h, gen = self.halo()
        if not h:
            self.status.setText("error: this halo is too old for generation; update it")
            return
        opts = dict(self.options(), prompt=prompt, negative=self.negative.toPlainText().strip() or None,
                    steps=self.steps.value() or None, seed=self.seed.value() if self.seed.value() >= 0 else None)
        size = self.size_box.currentText().strip()
        if size and size != "model default":
            try:
                opts["width"], opts["height"] = gen.parse_size(size)
            except gen.GenError as e:
                self.status.setText("error: %s" % e)
                return
        if self.input_path:
            opts["image"] = self.input_path
        try:
            self.body = gen.build_body(h, slot, opts)
            engine = gen.choose_engine(h, slot, self.body)
        except gen.GenError as e:
            self.status.setText("error: %s" % e)
            return
        if engine == "comfyui":
            return self.run_comfy(h, gen, slot)
        if self.missing_server():
            self.check_server()
            return
        self.cancelled = False
        self.job_slot = slot
        self.go.setEnabled(False)
        self.stop_btn.setEnabled(True)
        self.started = time.time()
        self.status.setText("Starting… switching to %s mode unloads the chat models first" % self.KIND)
        key = self.slot_row().get("swap_key") or slot
        self.job_key = key
        self.job_token = "gui-%d-%d" % (os.getpid(), id(self))
        gen.mark_busy(key, self.job_token)
        self.heartbeat.start()
        self.base = "/upstream/%s/sdcpp/v1" % key
        endpoint = "vid_gen" if self.KIND == "video" else "img_gen"

        def submitted(d):
            if self.job != "pending":
                return  # ended meanwhile
            jid = d.get("id") if isinstance(d, dict) else None
            # It goes into the poll and cancel URLs: only a plain id.
            plain = isinstance(jid, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,128}", jid)
            try:
                _h, gen = self.halo()
            except Exception:
                _h = gen = None
            check = getattr(gen, "valid_job_id", None)
            if gen is None:
                # halo's package did not load: stop the job the server took,
                # and finish without touching halo again.
                self.job_key = None
                if plain:
                    self.ctx.router.post("%s/jobs/%s/cancel" % (self.base, jid), {}, lambda _d: None, lambda *_a: None)
                return self.finish("error: halo could not be loaded%s" % (", so the job was cancelled" if plain else ""))
            if not (check(jid) if check else plain):
                return self.finish("cancelled" if self.cancelled else "error: the server did not return a job")
            self.job = jid
            self.fails = 0
            self.timer.start()
            if self.cancelled:
                # Cancelled while the answer was on its way: cancel the job on
                # the server; polling sees it end.
                self.cancel()

        def submit_failed(e):
            if self.job == "pending":
                self.finish("cancelled" if self.cancelled else "error: %s" % e)

        self.job = "pending"
        self.fails = 0
        self.submit_reply = self.ctx.router.post("%s/%s" % (self.base, endpoint), self.body, submitted,
                                                 submit_failed, timeout=1800000)

    # Polls in a row that may fail (router restarting, a slow answer) before
    # the job counts as lost.
    MAX_FAILS = 5

    def model_up(self, doc, states=("ready", "starting")):
        """Whether the router's /running answer has this job's model in one of
        `states`; None when the answer is not a list (the router cannot say)."""
        running = doc.get("running") if isinstance(doc, dict) else None
        if not isinstance(running, list):
            return None
        return any(isinstance(r, dict) and r.get("model") == self.job_key and r.get("state", "ready") in states
                   for r in running)

    def run_comfy(self, h, gen, slot):
        """The job on ComfyUI (faster here), through halo's own runner on a
        worker thread: the timer shows its progress, Stop sets the flag it
        checks."""
        from ...core import run_async
        self.cancelled = False
        self.job, self.job_slot, self.job_key = "comfy", slot, None
        self.comfy_text = "loading ComfyUI (the other modes unload first)"
        self.go.setEnabled(False)
        self.stop_btn.setEnabled(True)
        self.started = time.time()
        self.status.setText("Starting… %s" % self.comfy_text)
        body = self.body

        def progress(st):
            self.comfy_text = gen.progress_text(st)

        def work():
            try:
                job = gen.run_job(h, slot, body, "comfyui", progress, lambda: self.cancelled)
                return True, gen.save(h, slot, body, job)
            except (gen.GenError, OSError) as e:
                return False, str(e)

        def done(result):
            if self.job != "comfy":
                return
            ok, value = result
            if not ok:
                return self.finish("cancelled" if self.cancelled else "error: %s" % value)
            self.files = value
            self.show_result(value)
            self.finish("%d file(s) in %.0fs with ComfyUI, seed %s: %s" % (
                len(value), time.time() - self.started, body["seed"], os.path.dirname(value[0])))

        def crashed(text):
            if self.job == "comfy":
                self.finish("error: %s" % (text.strip().splitlines() or ["generation failed"])[-1])

        self.timer.start()
        run_async(work, done, crashed)

    def poll(self):
        if self.job == "comfy":
            self.status.setText("%s%s  (%.0fs)" % ("cancelling… " if self.cancelled else "", self.comfy_text,
                                                   time.time() - self.started))
            return
        # "saving": the finished job's files are being written off the UI thread.
        if not self.job or self.job in ("pending", "saving") or self.polling:
            return
        from halo import gen
        jid = self.job
        # One poll at a time: a finished job's answer carries the whole
        # result, which must not be fetched and parsed twice.
        self.poll_seq += 1
        seq = self.poll_seq
        self.polling = True

        def release():
            if self.poll_seq == seq:
                self.polling = False

        def failed(e):
            release()
            if self.job != jid:
                return
            self.fails += 1
            if self.fails >= self.MAX_FAILS or not self.ctx.store.active:
                self.finish("lost the job: the router stopped answering (%s)" % e)

        def check_running(doc):
            if self.job != jid:
                return release()  # a late answer about a job that has ended
            # Polling through /upstream would load the model again: after another
            # mode unloaded it, stop instead.
            if self.model_up(doc) is False:
                release()
                return self.finish("lost the job: a request for a model of another mode unloaded the %s model"
                                   % self.job_slot)
            self.ctx.router.get("%s/jobs/%s" % (self.base, jid), got, job_error, timeout=30000)

        def job_error(e):
            # 404/410: sd-server no longer has the job (restarted, or reloaded
            # between two polls). Anything else may pass; the next poll retries.
            if self.job == jid and ("HTTP 404" in str(e) or "HTTP 410" in str(e)):
                release()
                return self.finish("lost the job: the %s model was restarted while it worked" % self.job_slot)
            failed(e)

        def got(st):
            release()
            if not isinstance(st, dict) or self.job != jid or st.get("id", jid) != jid:
                return
            self.fails = 0
            s = st.get("status")
            if s == "completed":
                self.timer.stop()
                try:
                    h, _gen = self.halo()
                except Exception:
                    h = None
                if h is None:
                    return self.finish("error: halo could not be loaded to save the result")
                return self.save_result(h, gen, st)
            if s in ("failed", "cancelled"):
                self.timer.stop()
                return self.finish("%s: %s" % (s, gen.error_text(st)))
            self.status.setText("%s%s  (%.0fs)" % ("cancelling… " if self.cancelled else "",
                                                   gen.progress_text(st), time.time() - self.started))

        self.ctx.router.get("/running", check_running, failed, timeout=10000)

    def save_result(self, h, gen, st):
        """Decode and write the result on a worker thread (a clip is tens of
        megabytes of base64), then show it."""
        from ...core import run_async
        self.job = "saving"
        self.status.setText("saving…")
        body, slot = self.body, self.job_slot

        def work():
            try:
                return True, gen.save(h, slot, body, st)
            except (gen.GenError, OSError) as e:
                return False, str(e)

        def done(result):
            if self.job != "saving":
                return
            ok, value = result
            if not ok:
                return self.finish("error: %s" % value)
            self.files = value
            self.show_result(value)
            self.finish("%d file(s) in %.0fs, seed %s: %s" % (
                len(value), time.time() - self.started, body["seed"], os.path.dirname(value[0])))

        def crashed(text):
            if self.job == "saving":
                self.finish("error: %s" % (text.strip().splitlines() or ["saving failed"])[-1])

        run_async(work, done, crashed)

    def cancel(self):
        if self.job == "saving":
            return                  # finished already; only the files are being written
        self.cancelled = True
        if self.job == "comfy":
            return                  # the runner sees the flag and cancels the queued prompts
        jid = self.job
        self.status.setText("cancelling…")
        if jid == "pending":
            def drop_submit():
                reply = getattr(self, "submit_reply", None)
                try:
                    if reply is not None and reply.isRunning():
                        reply.abort()   # its error handler ends the job as cancelled
                except RuntimeError:
                    pass                # already gone; the answer handler ends it

            def decide(doc):
                if self.job != "pending":
                    return              # the id arrived meanwhile; submitted() cancels it
                # While the model still loads, llama-swap holds the request and
                # no job exists yet: dropping the request is the whole cancel.
                # Once the model is ready the request has reached sd-server,
                # which answers with the job id at once: wait for it, so
                # submitted() cancels that job instead of leaving it running.
                if not self.model_up(doc, ("ready",)):
                    drop_submit()

            self.ctx.router.get("/running", decide, lambda _e: drop_submit(), timeout=10000)
            return
        if jid:
            def maybe_cancel(doc):
                if self.job != jid:
                    return
                # Through /upstream only while the model is still there: asking an
                # unloaded one would load it again.
                if self.model_up(doc):
                    # Polling goes on and sees the job end as cancelled.
                    self.timer.start()
                    self.ctx.router.post("%s/jobs/%s/cancel" % (self.base, jid), {}, lambda _d: None,
                                         cancel_failed)
                else:
                    self.finish("cancelled (the model was already unloaded)")

            def cancel_failed(e):
                if self.job == jid:
                    self.finish("cancelled (the server did not confirm: %s)" % e)

            self.ctx.router.get("/running", maybe_cancel, cancel_failed, timeout=10000)

    def beat(self):
        if getattr(self, "job_key", None) and self.job is not None:
            from halo import gen
            gen.mark_busy(self.job_key, self.job_token)

    def finish(self, text):
        self.timer.stop()
        self.heartbeat.stop()
        self.polling = False
        self.poll_seq += 1          # late poll answers no longer count
        if getattr(self, "job_key", None):
            from halo import gen
            gen.clear_busy(self.job_key, self.job_token)
        self.job = None
        self.stop_btn.setEnabled(False)
        self.go.setEnabled(bool(self.slot.count()) and not self.missing_server())
        self.status.setText(text)


class ImagesTab(GenTab):
    """Text to image (and image to image) with the image slot."""


class VideoTab(GenTab):
    """Text or picture to video, with sound when the model makes it."""

    KIND = "video"
    WHAT = "video"
    SIZES = ["768x432", "432x768", "1024x576", "1280x720", "864x480", "640x640"]

    def extra_controls(self):
        self.seconds = QDoubleSpinBox()
        self.seconds.setRange(0, 60)
        self.seconds.setDecimals(1)
        self.seconds.setSpecialValueText("length: model")
        self.seconds.setSuffix(" s")
        self.audio = QCheckBox("Sound")
        self.audio.setChecked(True)
        return [self.seconds, self.audio]

    def placeholder(self):
        return "Describe the clip, and its sound"

    def input_label(self):
        return "Animate a picture…"

    def options(self):
        return {"seconds": self.seconds.value() or None, "audio": self.audio.isChecked()}

    def build_output(self, lay):
        self.player = None
        try:
            from PyQt6.QtMultimedia import QAudioOutput, QMediaPlayer
            from PyQt6.QtMultimediaWidgets import QVideoWidget
            self.video = QVideoWidget()
            self.video.setMinimumHeight(240)
            self.player = QMediaPlayer(self)
            self.audio_out = QAudioOutput(self)
            self.player.setAudioOutput(self.audio_out)
            self.player.setVideoOutput(self.video)
            lay.addWidget(self.video, 1)
        except ImportError:
            self.video = W.dim_label("Qt Multimedia is not installed, so clips open in your video player.")
            lay.addWidget(self.video, 1)
        self.play_btn = W.button("Play again", self.play, "media-playback-start")
        self.play_btn.setEnabled(False)
        self.open_btn = W.button("Open in player", self.open_file, "video-x-generic")
        self.open_btn.setEnabled(False)
        lay.addLayout(W.hbox(self.play_btn, self.open_btn, None))

    def show_result(self, files):
        self.play_btn.setEnabled(self.player is not None)
        self.open_btn.setEnabled(True)
        self.play()

    def play(self):
        from PyQt6.QtCore import QUrl
        if self.player is not None and self.files:
            self.player.setSource(QUrl.fromLocalFile(self.files[0]))
            self.player.play()

    def open_file(self):
        from PyQt6.QtCore import QUrl
        from PyQt6.QtGui import QDesktopServices
        if self.files:
            QDesktopServices.openUrl(QUrl.fromLocalFile(self.files[0]))
