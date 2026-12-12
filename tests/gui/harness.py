"""The GUI smoke test's shared setup: a sandboxed halo, a fake router, the
app and its main window, and the check helpers. Imported by every
check_*.py file and by tests/test_gui_smoke.py, which runs them.
"""

import json
import os
import re
import shutil
import sys
import tempfile
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))      # tests/gui -> the repo
sys.path.insert(0, os.path.join(REPO, "gui"))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

passed = failed = 0


def t(name, ok, detail=""):
    global passed, failed
    if ok:
        passed += 1
        print("  PASS  %s" % name)
    else:
        failed += 1
        print("  FAIL  %s %s" % (name, detail))


# --- sandbox --------------------------------------------------------------------
sb = tempfile.mkdtemp(prefix="halo-gui-test.")
cfg = os.path.join(sb, "cfg", "halo")
data = os.path.join(sb, "data", "halo")
os.makedirs(cfg)
os.makedirs(os.path.join(data, "models", "coder"))
os.makedirs(os.path.join(data, "models", "reason"))
# The shipped catalog plus the dropped models tests still use as examples.
_cat = json.load(open(os.path.join(REPO, "models.json")))
_cat["models"] += json.load(open(os.path.join(REPO, "tests", "fixtures", "catalog-extra.json")))["models"]
with open(os.path.join(cfg, "models.json"), "w") as _fh:
    json.dump(_cat, _fh, indent=2)
with open(os.path.join(cfg, "slots.conf"), "w") as fh:
    fh.write('SLOT_coder="qwen3.6-35b"\nSLOT_fast="qwen3.6-35b"\nSLOT_reason="qwen3.6-35b"\n')
for f in ("coder/q.gguf", "reason/stale.gguf"):
    with open(os.path.join(data, "models", f), "w") as fh:
        fh.write("x")
with open(os.path.join(cfg, "resolved.json"), "w") as fh:
    json.dump({"qwen3.6-35b": {"quant": "UD-Q5_K_XL", "bytes": 1, "files": ["q.gguf"]}}, fh)
# A fake OpenAI-compatible router: streams a chat answer with llama-server's
# timings, and records what each request asked for.
import http.server
import socket
import threading

seen_requests = []
gen_jobs = {}
gen_loaded = []
seen_gets = []
gen_cancelled = set()
# Switches for the chat-fix checks: hold a chat stream or an img_gen answer
# until released, and fail /running as a stopped router would.
chat_gate = threading.Event()
chat_gate.set()
submit_gate = threading.Event()
submit_gate.set()
fake_ctl = {"fail_running": False}


class FakeRouter(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _json(self, obj):
        body = json.dumps(obj).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        seen_gets.append(self.path)
        m = re.fullmatch(r"/upstream/[^/]+/sdcpp/v1/jobs/(job[0-9]+)", self.path)
        if m:
            kind, body = gen_jobs[m.group(1)]
            if "slow-poll" in body.get("prompt", ""):
                import time
                time.sleep(1.0)
            if m.group(1) in gen_cancelled:
                self._json({"id": m.group(1), "status": "cancelled"})
                return
            if "forever" in body.get("prompt", "") or "slow-poll" in body.get("prompt", ""):
                self._json({"id": m.group(1), "status": "running", "progress": {"stage": "sampling"}})
                return
            png = ("iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAIAAAD91JpzAAAAFklEQVR4nGP8z8DAwMDAxMDAwMDAAAANHQEDasKb6QAAAABJRU5ErkJggg==")
            if kind == "vid_gen":
                result = {"output_format": body.get("output_format"), "b64_json": "QVZJ"}
            else:
                result = {"output_format": "png",
                          "images": [{"b64_json": png}] * int(body.get("batch_count") or 1)}
            self._json({"id": m.group(1), "status": "completed", "result": result,
                        "progress": {"stage": "done", "elapsed_ms": 1200}})
        elif self.path.startswith("/running") and fake_ctl["fail_running"]:
            self.send_response(503)
            self.send_header("Content-Length", "0")
            self.end_headers()
        elif self.path.startswith("/running"):
            # A held submit is a cold load: the model is still starting, unless
            # the test says it already took the request (ready, id on its way).
            loading = not submit_gate.is_set() and not fake_ctl.get("held_but_ready")
            self._json({"running": [{"model": k, "state": "starting" if loading else "ready"} for k in gen_loaded]})
        elif self.path.startswith("/api/metrics/stats"):
            self._json({"total_requests": len(seen_requests)})
        else:
            self._json({"data": []})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        seen_requests.append({"path": self.path, "body": body, "auth": self.headers.get("Authorization")})
        m = re.fullmatch(r"/upstream/([^/]+)/sdcpp/v1/(img_gen|vid_gen)", self.path)
        c = re.fullmatch(r"/upstream/[^/]+/sdcpp/v1/jobs/(job[0-9]+)/cancel", self.path)
        if c:
            gen_cancelled.add(c.group(1))
            self._json({})
            return
        if m:
            if "slow-submit" in body.get("prompt", ""):
                submit_gate.wait(15)    # a cold load: no job id yet
            gen_loaded[:] = [m.group(1)]
            m = re.fullmatch(r"/upstream/[^/]+/sdcpp/v1/(img_gen|vid_gen)", self.path)
            jid = "job%d" % (len(gen_jobs) + 1)
            gen_jobs[jid] = (m.group(1), body)
            try:
                self._json({"id": jid, "status": "queued"})
            except OSError:
                pass                    # the GUI gave up waiting (cancelled)
            return
        if self.path.startswith("/v1/images/generations"):
            # A real 2x2 PNG, as many times as asked for.
            png = ("iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAIAAAD91JpzAAAAFklEQVR4nGP8z8DAwMDAxMDAwMDAAAANHQEDasKb6QAAAABJRU5ErkJggg==")
            self._json({"data": [{"b64_json": png}] * int(body.get("n") or 1)})
            return
        last = ((body.get("messages") or [{}])[-1].get("content") or "") if isinstance(body, dict) else ""
        if "TOO-LONG" in last:
            # llama-server's refusal, as an HTTP error with a JSON reason.
            err = json.dumps({"error": {"code": 400, "type": "exceed_context_size_error",
                                        "message": "the request exceeds the available context size"}}).encode()
            self.send_response(400)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(err)))
            self.end_headers()
            self.wfile.write(err)
            return
        if "HOLD0" in last:
            chat_gate.wait(15)          # nothing streamed until released
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        if "THINK-ONLY" in last:
            try:
                self.wfile.write(b"data: " + json.dumps(
                    {"choices": [{"delta": {"reasoning_content": "Hmm, a long thought."}}]}).encode() + b"\n\n")
                self.wfile.write(b"data: [DONE]\n\n")
            except OSError:
                pass
            return
        chunks = [{"choices": [{"delta": {"reasoning_content": "Let me think."}}]},
                  {"choices": [{"delta": {"content": "Hello "}}]},
                  {"choices": [{"delta": {"content": "from **%s**." % body.get("model")}}]},
                  {"choices": [], "usage": {"prompt_tokens": 7, "completion_tokens": 4},
                   "timings": {"predicted_per_second": 42.5, "prompt_per_second": 300}}]
        try:
            for i, c in enumerate(chunks):
                if i == 2 and "HOLD2" in last:
                    chat_gate.wait(15)  # mid-answer until released
                self.wfile.write(b"data: " + json.dumps(c).encode() + b"\n\n")
                self.wfile.flush()
            self.wfile.write(b"data: [DONE]\n\n")
        except OSError:
            pass                        # the GUI stopped the stream


sock = socket.socket()
sock.bind(("127.0.0.1", 0))
fake_port = sock.getsockname()[1]
sock.close()
fake = http.server.ThreadingHTTPServer(("127.0.0.1", fake_port), FakeRouter)
threading.Thread(target=fake.serve_forever, daemon=True).start()

os.makedirs(os.path.join(sb, "home"))
# Cut the link to your session's systemd: without these, `systemctl --user`
# cannot reach your user manager, so nothing here can start, stop or restart
# your real halo service (halo expose / apikey restart a running router).
for var in ("DBUS_SESSION_BUS_ADDRESS", "XDG_RUNTIME_DIR"):
    os.environ.pop(var, None)
for var in [v for v in os.environ if v.startswith("HALO_")]:
    os.environ.pop(var)       # your own settings must not change the test
import subprocess

try:
    _probe = subprocess.run(["systemctl", "--user", "is-system-running"], capture_output=True, text=True,
                            env=dict(os.environ, HOME=os.path.join(sb, "home")))
except FileNotFoundError:     # no systemd at all (a CI container): nothing to reach
    _probe = subprocess.CompletedProcess([], 1, "", "")
if _probe.returncode == 0 or _probe.stdout.strip() in ("running", "degraded", "starting"):
    sys.exit("refusing to run: this test can still reach your systemd user manager")
os.environ.update({
    # A sandbox HOME too: Integrations → Apply writes client configs there.
    "HOME": os.path.join(sb, "home"),
    "XDG_CONFIG_HOME": os.path.join(sb, "cfg"), "XDG_DATA_HOME": os.path.join(sb, "data"),
    "HALO_GTT_GIB": "112", "HALO_THREADS": "16", "HALO_PORT": str(fake_port),
    "HALO_BIN": os.path.join(REPO, "halo"),
})

from PyQt6.QtCore import QTimer
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication

errors = []
sys.excepthook = lambda k, v, tb: errors.append("".join(traceback.format_exception(k, v, tb)))

app = QApplication(sys.argv[:1])
from halo_gui import app as A
from halo_gui import widgets as W
from halo_gui.cli import HaloCli
from halo_gui.parity import INTERNAL, PARITY
from halo_gui.router import Router
from halo_gui.state import StateStore
from halo_gui.telemetry import Telemetry

# Dialogs would block a headless run: answer yes, record what was asked.
asked = []
W.confirm = lambda parent, title, text, **kw: asked.append(title) or True
W.info = lambda *a, **kw: None
W.error = lambda parent, title, text: errors.append("error dialog: %s: %s" % (title, text))


def wait_for(cond, ms=20000):
    """Process events until cond() is true or ms pass (PyQt6 lacks qWaitFor)."""
    import time
    end = time.monotonic() + ms / 1000
    while time.monotonic() < end:
        if cond():
            return True
        QTest.qWait(50)
    return bool(cond())


def idle(ctx):
    return wait_for(lambda: not any(j.running for j in ctx.cli.jobs if j.queued))

cli = HaloCli()
store = StateStore(cli)
router = Router(store)
telemetry = Telemetry()
ctx = A.Ctx(cli, store, router, telemetry)
tray = A.Tray(ctx)
win = A.MainWindow(ctx, tray)
win.job_failed = lambda job: errors.append("job failed: %s: %s" % (job.title, job.error_text()))
win.show()
store.refresh_all()
