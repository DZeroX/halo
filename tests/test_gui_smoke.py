#!/usr/bin/env python3
"""Smoke test for the halo GUI, run headless against a sandboxed halo.

  QT_QPA_PLATFORM=offscreen python3 tests/test_gui_smoke.py

The real `halo` script runs underneath, with XDG_CONFIG_HOME and
XDG_DATA_HOME pointed at a throwaway directory, so the GUI's clicks really go
through the CLI. Nothing touches your own config or weights. Hub access is
never needed, and nothing starts or stops your router.

HOME points into the sandbox too, so Integrations → Apply writes there. A
fake OpenAI-compatible router (streamed chat, images, /running) stands in for
llama-swap.

Checks:
  * every page builds and shows without an exception
  * every halo command and models subcommand is mapped in parity.PARITY
  * selecting a model, changing a setting, cleaning up and removing weights
    from the GUI produce exactly the CLI's effect on disk
  * chat (profile and custom sampling, saved privately), compare, images
  * Integrations: destination, steps, Apply (create, merge, refuse YAML)
  * Access (keys, exposure, the GUI authenticating), profiles, slot dialogs,
    the memory plan, the request log's real llama-swap fields
"""

import json
import os
import re
import shutil
import sys
import tempfile
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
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
shutil.copy(os.path.join(REPO, "models.json"), os.path.join(cfg, "models.json"))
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

_probe = subprocess.run(["systemctl", "--user", "is-system-running"], capture_output=True, text=True,
                        env=dict(os.environ, HOME=os.path.join(sb, "home")))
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


try:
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

    print("State loads")
    t("state arrives", wait_for(lambda: store.state is not None and store.options is not None
                                and store.config is not None))
    t("three slots", len(store.slots()) == 3, store.slots())

    print("Every page shows")
    for pid in win.order:
        before = len(errors)
        win.show_page(pid)
        QTest.qWait(300)
        t("page %s" % pid, len(errors) == before, errors[before:])

    print("Parity with the CLI")
    sys.path.insert(0, os.path.join(REPO, "src"))
    from halo import cli as halo_cli
    top = {c for c in halo_cli.COMMANDS if c and not c.startswith("-")}
    subs = set(halo_cli.MODELS_SUBCOMMANDS)
    missing = sorted(c for c in top if c not in PARITY and c not in INTERNAL and c not in ("help", "version"))
    missing += sorted("models " + s for s in subs if "models " + s not in PARITY)
    t("found the dispatch tables", len(top) > 15 and len(subs) > 10, (len(top), len(subs)))
    t("every command has a place in the GUI", not missing, missing)
    t("parity names real pages", all(p in win.pages for p, _w in PARITY.values()),
      [p for p, _w in PARITY.values() if p not in win.pages])

    print("Clicks go through the CLI")
    slots_page = win.pages["slots"]
    win.show_page("slots")
    wait_for(lambda: slots_page.table.rowCount() == 3)
    combo = slots_page.table.cellWidget(0, 2)
    target = combo.findData("nemotron-3.5-lightning")
    t("model menu lists other models", target >= 0)
    combo.setCurrentIndex(target)
    idle(ctx)
    conf = open(os.path.join(cfg, "slots.conf")).read()
    t("selecting a model writes slots.conf", 'SLOT_coder="nemotron-3.5-lightning"' in conf, conf)

    config_page = win.pages["config"]
    win.show_page("config")
    wait_for(lambda: "HALO_UBATCH" in config_page.fields)
    config_page.fields["HALO_UBATCH"].w.setEditText("1024")
    config_page.apply()
    idle(ctx)
    env = open(os.path.join(cfg, "config.env")).read()
    t("applying settings writes config.env", "HALO_UBATCH=1024" in env, env)
    swap = open(os.path.join(cfg, "llama-swap.yaml")).read()
    t("and regenerates the router config", "--ubatch-size 1024" in swap)
    wait_for(lambda: (config_page.fields.get("HALO_UBATCH") or None) is not None
             and config_page.fields["HALO_UBATCH"].s.get("source") == "file")
    config_page.reset("HALO_UBATCH")
    idle(ctx)
    t("reset removes the setting", "HALO_UBATCH" not in open(os.path.join(cfg, "config.env")).read())

    disk = win.pages["disk"]
    win.show_page("disk")
    disk.clean()
    wait_for(lambda: not os.path.exists(os.path.join(data, "models", "reason", "stale.gguf")))
    idle(ctx)
    t("clean up asks first", "Clean up" in asked, asked)
    t("clean up deletes the leftover", not os.path.exists(os.path.join(data, "models", "reason", "stale.gguf")))

    store.refresh()
    wait_for(lambda: True, 500)
    slots_page.remove("coder")
    wait_for(lambda: not os.path.exists(os.path.join(data, "models", "coder")))
    idle(ctx)
    t("remove weights asks first", "Remove weights" in asked, asked)
    t("remove weights deletes the directory", not os.path.exists(os.path.join(data, "models", "coder")))

    print("New pages")
    # Restore a downloaded coder for the remaining checks.
    os.makedirs(os.path.join(data, "models", "coder"), exist_ok=True)
    open(os.path.join(data, "models", "coder", "q.gguf"), "w").write("x")
    # Coder back on the shared model, whose process has its own name.
    ctx.run(["models", "select", "--set", "coder=qwen3.6-35b"], "select")
    idle(ctx)
    store.refresh_all()
    t("coder is back on the shared model",
      wait_for(lambda: any(s.get("slot") == "coder" and s.get("status") == "downloaded" and
                           s.get("swap_key") == "qwen3.6-35b" for s in store.slots()), 90000),
      [(s.get("slot"), s.get("swap_key"), s.get("status")) for s in store.slots()])

    chat = win.pages["chat"]
    win.show_page("chat", slot="coder")
    wait_for(lambda: chat.chat.slot.count() > 0)
    chat.chat.input.setPlainText("hi there")
    chat.chat.send()
    t("chat streams an answer", wait_for(lambda: chat.chat.stream is None and len(chat.chat.messages) == 2, 10000),
      chat.chat.messages)
    last = chat.chat.messages[-1] if chat.chat.messages else {}
    t("answer text", last.get("content") == "Hello from **coder**.", last)
    t("reasoning kept apart", last.get("reasoning") == "Let me think.", last)
    t("speed reported", "42.5 t/s" in (last.get("stats") or ""), last.get("stats"))
    t("profile mode asks for the slot", seen_requests and seen_requests[-1]["body"]["model"] == "coder")
    chat.chat.sampling.mode.setCurrentIndex(1)
    chat.chat.sampling.temp.setValue(0.3)
    chat.chat.input.setPlainText("again")
    chat.chat.send()
    wait_for(lambda: chat.chat.stream is None and len(chat.chat.messages) == 4, 10000)
    body = seen_requests[-1]["body"]
    t("custom mode asks the serving process", body["model"] == "qwen3.6-35b", body["model"])
    t("custom mode sends the sliders", abs(body.get("temperature", 0) - 0.3) < 1e-6, body)
    t("whole conversation sent", len([m for m in body["messages"] if m["role"] == "user"]) == 2)
    t("a Qwen slot gets only enable_thinking", body.get("chat_template_kwargs") == {"enable_thinking": True},
      body.get("chat_template_kwargs"))
    sp = chat.chat.sampling
    sp.load_profile({"chat_template_kwargs": {"reasoning_effort": 0.5}, "temperature": 0.6})
    t("an Inkling profile keeps its own effort", sp.thinking_kwargs() == {"reasoning_effort": 0.5}, sp.thinking_kwargs())
    sp.thinking.setChecked(False)
    t("and turns off with effort 0", sp.thinking_kwargs() == {"reasoning_effort": 0.0}, sp.thinking_kwargs())
    sp.load_profile({"chat_template_kwargs": {"reasoning_effort": 0.0}})
    sp.thinking.setChecked(True)
    t("an off profile thinks at the default effort when ticked", sp.thinking_kwargs() == {"reasoning_effort": 0.9},
      sp.thinking_kwargs())
    sp.load_profile(None)
    t("no profile: enable_thinking again", "enable_thinking" in sp.thinking_kwargs(), sp.thinking_kwargs())
    levels = {"sampling": {"thinking": {"chat_template_kwargs": {"reasoning_effort": "high"}}}}
    sp.load_profile(None, levels)
    t("a level-name effort is kept as given", sp.thinking_kwargs() == {"reasoning_effort": "high"}, sp.thinking_kwargs())
    sp.thinking.setChecked(False)
    t("and turns off as the level none", sp.thinking_kwargs() == {"reasoning_effort": "none"}, sp.thinking_kwargs())
    inkling = {"sampling": {"thinking": {"chat_template_kwargs": {"reasoning_effort": 0.9}},
                            "instruct": {"chat_template_kwargs": {"reasoning_effort": 0.0}}}}
    sp.thinking.setChecked(False)
    sp.load_profile(None, inkling)
    t("no profile resets the box to the template default (thinking)", sp.thinking.isChecked())
    t("at the model's own effort", sp.thinking_kwargs() == {"reasoning_effort": 0.9}, sp.thinking_kwargs())
    sp.thinking.setChecked(False)
    t("a slot without a profile on an Inkling model still sends reasoning_effort",
      sp.thinking_kwargs() == {"reasoning_effort": 0.0}, sp.thinking_kwargs())
    sp.load_profile({"chat_template_kwargs": {"enable_thinking": True}})  # back to the Qwen slot's switch
    chats = os.path.join(data, "chats")
    t("chat saved privately", os.path.isdir(chats) and oct(os.stat(chats).st_mode)[-3:] == "700")

    chat.tabs.setCurrentIndex(1)
    chat.compare.fill_slots()
    chat.compare.prompt.setPlainText("compare me")
    for n, cb in chat.compare.checks.items():
        cb.setChecked(n in ("coder", "fast"))
    chat.compare.run()
    t("compare runs each slot", wait_for(lambda: chat.compare.stream is None and chat.compare.go.isEnabled(), 10000))
    t("compare asked both", [r["body"]["model"] for r in seen_requests[-2:]] == ["coder", "fast"],
      [r["body"]["model"] for r in seen_requests[-2:]])

    integ = win.pages["integrations"]
    win.show_page("integrations")
    for i in range(integ.target.count()):
        integ.target.setCurrentIndex(i)
        wait_for(lambda: integ.text.toPlainText().strip() != "", 8000)
        t("export %s" % integ.target.currentText(), integ.text.toPlainText().strip() != "", integ.hint.text())
        integ.text.clear()

    # Where it goes, and Apply.
    integ.target.setCurrentIndex([t for _l, t in integ.TARGETS].index("fish"))
    wait_for(lambda: integ.doc.get("target") == "fish", 8000)
    # Under $XDG_CONFIG_HOME (the sandbox's cfg), where install.sh puts fish files.
    fish = os.path.join(sb, "cfg", "fish", "conf.d", "halo.fish")
    t("destination shown", fish in integ.dest.text(), integ.dest.text())
    t("steps shown", "fish loads" in integ.steps.text(), integ.steps.text()[:80])
    t("apply says what it will do", integ.apply_btn.text() == "Create " + fish, integ.apply_btn.text())
    infos = []
    W.info = lambda parent, title, text: infos.append(text)
    integ.apply()
    idle(ctx)
    t("apply writes the file", os.path.isfile(fish) and "HALO_BASE_URL" in open(fish).read())
    t("and the page now says it exists", wait_for(lambda: integ.doc.get("exists") is True, 8000))
    pi_dir = os.path.join(sb, "home", ".pi", "agent")
    os.makedirs(pi_dir)
    with open(os.path.join(pi_dir, "models.json"), "w") as fh:
        json.dump({"providers": {"other": {"baseUrl": "http://x/v1", "api": "openai-completions", "models": []}}}, fh)
    integ.target.setCurrentIndex([t for _l, t in integ.TARGETS].index("pi"))
    wait_for(lambda: integ.doc.get("target") == "pi", 8000)
    t("an existing JSON config is merged", integ.apply_btn.text().startswith("Add halo to"), integ.apply_btn.text())
    integ.apply()
    idle(ctx)
    merged = json.load(open(os.path.join(pi_dir, "models.json")))
    t("merge keeps your providers and adds halo", "other" in merged.get("providers", {})
      and "halo" in merged.get("providers", {}), merged)
    with open(os.path.join(sb, "home", ".aider.conf.yml"), "w") as fh:
        fh.write("model: mine\n")
    integ.target.setCurrentIndex([t for _l, t in integ.TARGETS].index("aider"))
    t("nothing can act on the old target while the new one loads",
      integ.doc == {} and not integ.apply_btn.isEnabled() and not integ.copy_btn.isEnabled())
    wait_for(lambda: integ.doc.get("target") == "aider", 8000)
    t("an existing YAML config is never rewritten", not integ.apply_btn.isEnabled())

    access = win.pages["access"]
    win.show_page("access")
    wait_for(lambda: access.group.checkedButton() is not None)
    t("access shows local only", access.group.checkedButton().property("mode") == "local")
    infos = []
    W.info = lambda parent, title, text: infos.append(text)
    access.group.button(1).setChecked(True)   # my network
    access.apply()
    idle(ctx)
    unit = open(os.path.join(sb, "cfg", "systemd", "user", "halo-swap.service")).read()
    t("lan needs and gets a key first", any("sk-" in x for x in infos), infos)
    t("lan applied to the unit", "--listen 0.0.0.0:" in unit)
    access.load()
    wait_for(lambda: len(access.keys) >= 1)
    # The router always has a key: halo made 'local' when it wrote the config.
    t("key listed", access.keys[:1] == ["local"], access.keys)
    seen_requests.clear()
    chat.chat.sampling.mode.setCurrentIndex(0)
    win.show_page("chat")
    chat.tabs.setCurrentIndex(0)
    chat.chat.input.setPlainText("with a key")
    chat.chat.send()
    wait_for(lambda: chat.chat.stream is None and seen_requests, 10000)
    t("the GUI authenticates to the router", seen_requests and (seen_requests[-1]["auth"] or "").startswith("Bearer sk-"))
    access.group.button(0).setChecked(True)
    access.apply()
    idle(ctx)
    t("back to local", "--listen 127.0.0.1:" in open(os.path.join(sb, "cfg", "systemd", "user", "halo-swap.service")).read())

    prof = win.pages["profiles"]
    win.show_page("profiles")
    ctx.run(["profile", "save", "test-profile", "--note", "from the GUI test"], "save")
    idle(ctx)
    prof.reload()
    t("profile listed", wait_for(lambda: prof.table.rowCount() >= 1, 5000))
    prof.table.selectRow(0)
    t("profile diff shown", wait_for(lambda: prof.diff_for == prof.selected()
                                     and not prof.diff.toPlainText().startswith("Comparing"), 5000),
      prof.diff.toPlainText()[:80])

    win.show_page("slots")
    wait_for(lambda: slots_page.plan_label.text() != "", 8000)
    t("memory plan line", "GPU memory" in slots_page.plan_label.text(), slots_page.plan_label.text())
    ctx.run(["models", "spec", "coder", "ngram-mod"], "spec")
    idle(ctx)
    slots_page.refresh_extras()
    t("spec column follows", wait_for(lambda: slots_page.table.rowCount() and
                                      slots_page.table.item(0, 7) and
                                      slots_page.table.item(0, 7).text() == "ngram-mod", 8000))
    from halo_gui import dialogs as D
    fd = D.FlagsDialog("qwen3.6-35b", {"ctx": "65536"})
    fd.ctx.setValue(32768)
    fd.ck.setCurrentIndex(fd.ck.findData("q8_0"))
    t("flags dialog builds the CLI arguments", fd.args() == ["--set", "ctx=32768", "--set", "cache_type_k=q8_0"],
      fd.args())
    fd2 = D.FlagsDialog("qwen3.6-35b", {}, effective={"k": "q8_0", "v": "q8_0"})
    t("flags dialog names the catalog KV default", fd2.ck.itemText(0) == "default (q8_0)", fd2.ck.itemText(0))
    t("an empty choice sets nothing", fd2.args() == [], fd2.args())
    asd = D.AddSlotDialog()
    asd.name.setText("embed")
    asd.kind.setCurrentIndex(1)
    ctx.run(asd.args(), "add slot")
    idle(ctx)
    store.refresh_all()
    t("slot added from the dialog", wait_for(lambda: "embed" in store.slot_names(), 8000), store.slot_names())

    # Images: an image slot, then the Images tab against the fake router.
    os.makedirs(os.path.join(data, "models", "paint"), exist_ok=True)
    open(os.path.join(data, "models", "paint", "sd_turbo-f16-q8_0.gguf"), "w").write("x")
    for args in (["slots", "add", "paint", "--kind", "image"], ["models", "select", "paint", "sd-turbo"],
                 ["models", "refresh", "paint"]):
        ctx.run(args, "image slot")
        idle(ctx)
    store.refresh_all()
    wait_for(lambda: any(x.get("kind") == "image" and x.get("status") == "downloaded" for x in store.slots()))
    win.show_page("chat")
    chat.tabs.setCurrentIndex(2)
    chat.refresh()
    t("images tab offers the image slot", chat.images.slot.currentText() == "paint", chat.images.slot.currentText())
    # Without stable-diffusion.cpp built, say so instead of failing on Generate.
    t("a missing sd-server is explained", chat.images.setup_btn.isVisibleTo(chat.images)
      and not chat.images.go.isEnabled() and "stable-diffusion.cpp" in chat.images.status.text(),
      chat.images.status.text())
    slots_page.rebuild()
    row = next((i for i, x in enumerate(slots_page.rows) if x["slot"] == "paint"), None)
    t("the Slots page shows what is missing", row is not None and
      slots_page.table.item(row, 5).text() == "needs sd-server",
      row is not None and slots_page.table.item(row, 5).text())
    os.makedirs(os.path.join(data, "bin"), exist_ok=True)
    sd = os.path.join(data, "bin", "sd-server")
    open(sd, "w").write("#!/bin/sh\n")
    os.chmod(sd, 0o755)
    store.refresh()
    wait_for(lambda: not next(x for x in store.slots() if x["slot"] == "paint").get("server_missing"))
    chat.refresh()
    t("once built, Generate is enabled", chat.images.go.isEnabled() and not chat.images.setup_btn.isVisibleTo(
        chat.images))
    chat.images.prompt.setPlainText("a red fox")
    chat.images.count.setValue(2)
    chat.images.generate()
    t("images generated and shown", wait_for(lambda: len(chat.images.images) == 2, 10000), chat.images.status.text())
    req = next(r for r in reversed(seen_requests) if "img_gen" in r["path"])
    body = req["body"]
    t("images request goes to sd-server's job API", req["path"] == "/upstream/paint/sdcpp/v1/img_gen"
      and body.get("prompt") == "a red fox" and body.get("batch_count") == 2 and isinstance(body.get("seed"), int),
      req)
    t("images decode as PNG", all(img[:8] == b"\x89PNG\r\n\x1a\n" for img in chat.images.images))
    saved = chat.images.files
    t("images saved with sidecars under ~/Pictures/halo", len(saved) == 2 and all(
        f.startswith(os.path.join(sb, "home", "Pictures", "halo")) and os.path.isfile(f[:-4] + ".json")
        for f in saved), saved)
    t("the Video tab has no slot yet and says how to add one", chat.video.slot.count() == 0
      and "No video slot" in chat.video.note.text(), chat.video.note.text())
    t("mode buttons are there", set(chat.mode_btns) == {"text", "image", "video"})
    # A long status gets its own full-width line, not a narrow column beside the buttons.
    for tab in (chat.video, chat.images):
        chat.tabs.setCurrentWidget(tab)
        before = tab.status.text()
        tab.status.setText("1 file(s) in 331s, seed 1729384756: %s" % os.path.join(sb, "home", "Videos", "halo"))
        QTest.qWait(200)
        t("%s: the status line is below the buttons, full width" % tab.KIND,
          tab.status.y() > tab.folder_btn.y() + tab.folder_btn.height() // 2
          and tab.status.width() > tab.width() * 0.8,
          (tab.status.geometry(), tab.folder_btn.geometry(), tab.width()))
        tab.status.setText(before)

    # --- chat fixes ---
    print("Chat fixes")
    from PyQt6.QtCore import Qt
    from PyQt6.QtGui import QTextCursor

    from halo import gen as hgen
    win.show_page("chat")
    chat.tabs.setCurrentIndex(0)
    ct = chat.chat
    cdir = os.path.join(data, "chats")
    first_slot = ct.slot.itemData(0)

    def chat_idle():
        return wait_for(lambda: ct.stream is None, 10000)

    def asked_for(word):
        return wait_for(lambda: any(word in json.dumps(r["body"]) for r in seen_requests), 10000)

    def answer_started():
        return wait_for(lambda: ct.stream is not None and ct.answer.startswith("Hello"), 10000)

    def row_of(f):
        return next(i for i in range(ct.chats.count()) if ct.chats.item(i).data(Qt.ItemDataRole.UserRole) == f)

    def current_item_file():
        it = ct.chats.currentItem()
        return it.data(Qt.ItemDataRole.UserRole) if it is not None and it.isSelected() else None

    # 3: an HTTP error's own reason, not "server replied: Bad Request".
    ct.new_chat()
    ct.input.setPlainText("TOO-LONG please")
    ct.send()
    chat_idle()
    t("chat fix 3: an HTTP 400 shows the server's reason", "context size" in ct.stats.text(), ct.stats.text())
    # 7: no answer takes the question back and gives its text back.
    t("chat fix 7: a failed send leaves no user turn behind", ct.messages == [], ct.messages)
    t("chat fix 7: its text is back in the input", ct.input.toPlainText() == "TOO-LONG please",
      ct.input.toPlainText())
    ct.input.setPlainText("TOO-LONG again")
    ct.send()
    ct.input.setPlainText("typed meanwhile")
    chat_idle()
    t("chat fix 7: what you typed meanwhile is kept", ct.input.toPlainText() == "TOO-LONG again\n\ntyped meanwhile",
      ct.input.toPlainText())
    ct.input.setPlainText("chat A")
    ct.send()
    chat_idle()
    file_a = ct.current_file
    chat_gate.clear()
    ct.input.setPlainText("HOLD0 stop early")
    ct.send()
    asked_for("HOLD0 stop early")
    ct.stop()
    chat_idle()
    chat_gate.set()
    on_disk = json.load(open(os.path.join(cdir, file_a)))["messages"]
    t("chat fix 7: stop before the first token keeps no dangling turn",
      [m["role"] for m in ct.messages] == ["user", "assistant"] and
      [m["role"] for m in on_disk] == ["user", "assistant"], (ct.messages, on_disk))
    t("chat fix 7: and the stopped question is back to resend", ct.input.toPlainText() == "HOLD0 stop early",
      ct.input.toPlainText())
    ct.input.setPlainText("next one")
    ct.send()
    chat_idle()
    roles = [m["role"] for m in seen_requests[-1]["body"]["messages"] if m["role"] != "system"]
    t("chat fix 7: the next send alternates user and assistant", roles == ["user", "assistant", "user"], roles)

    # 11: the answer belongs to the slot asked, even if the combo changes.
    chat_gate.clear()
    ct.slot.setCurrentIndex(0)
    ct.input.setPlainText("HOLD2 which model")
    ct.send()
    answer_started()
    ct.slot.setCurrentIndex(1)
    chat_gate.set()
    chat_idle()
    saved_a = json.load(open(os.path.join(cdir, file_a)))
    t("chat fix 11: a mid-stream model switch does not take the credit",
      ct.messages[-1].get("model") == first_slot and saved_a["slot"] == first_slot,
      (ct.messages[-1].get("model"), saved_a["slot"], first_slot))
    ct.slot.setCurrentIndex(0)

    # 6: atomic, private, unique names.
    ct.new_chat()
    ct.input.setPlainText("chat B")
    ct.send()
    chat_idle()
    file_b = ct.current_file
    names = []
    for word in ("same second one", "same second two"):
        ct.new_chat()
        ct.messages = [{"role": "user", "content": word}]
        ct.save()
        names.append(ct.current_file)
    t("chat fix 6: two chats in one second get two files", len(set(names)) == 2 and all(
        json.load(open(os.path.join(cdir, n)))["messages"][0]["content"] == w
        for n, w in zip(names, ("same second one", "same second two"), strict=False)), names)
    t("chat fix 6: files are private and no temp file is left",
      all(oct(os.stat(os.path.join(cdir, n)).st_mode)[-3:] == "600" for n in names + [file_a, file_b])
      and not [f for f in os.listdir(cdir) if f.endswith(".tmp")], os.listdir(cdir))
    real_fsync = os.fsync

    def no_space(_fd):
        raise OSError(28, "No space left on device")
    os.fsync = no_space
    ct.messages.append({"role": "assistant", "content": "lost on a full disk"})
    ct.save()
    os.fsync = real_fsync
    t("chat fix 6: a failed save keeps the old file whole",
      json.load(open(os.path.join(cdir, names[1])))["messages"] == [{"role": "user", "content": "same second two"}]
      and not [f for f in os.listdir(cdir) if f.endswith(".tmp")] and "could not save" in ct.stats.text(),
      ct.stats.text())

    # 12: a save updates its own line; no re-reading every chat.
    reloads = []
    real_load_list = ct.load_list
    ct.load_list = lambda: reloads.append(1) or real_load_list()
    ct.new_chat()
    ct.input.setPlainText("fresh title here")
    ct.send()
    chat_idle()
    ct.load_list = real_load_list
    t("chat fix 12: saving does not reload the whole list", not reloads and
      ct.chats.item(0).text() == "fresh title here" and current_item_file() == ct.current_file,
      (reloads, ct.chats.item(0).text()))
    exported = []
    real_save_text = W.save_text
    W.save_text = lambda parent, text, suggested: exported.append((text, suggested))
    ct.export()
    W.save_text = real_save_text
    t("chat fix 12: export suggests a name from the title and keeps the thinking",
      exported and exported[0][1] == "fresh-title-here.md" and "<details><summary>Thinking</summary>" in exported[0][0]
      and "Let me think." in exported[0][0] and "## You\n\nfresh title here" in exported[0][0], exported)

    # 4: the highlight always names the chat on screen.
    ct.open_chat(row_of(file_a))
    ct.new_chat()
    t("chat fix 4: New highlights nothing", ct.chats.currentRow() == -1 and current_item_file() is None,
      ct.chats.currentRow())
    ct.chats.setCurrentRow(row_of(file_a))
    t("chat fix 4: the chat just left opens again with one click", ct.current_file == file_a, ct.current_file)
    chat_gate.clear()
    ct.input.setPlainText("HOLD2 switching away")
    ct.send()
    answer_started()
    ct.chats.setCurrentRow(row_of(file_b))
    chat_gate.set()
    wait_for(lambda: ct.current_file == file_b, 5000)
    t("chat fix 4: switching chats mid-stream highlights the chat shown",
      ct.current_file == file_b and current_item_file() == file_b, (ct.current_file, current_item_file()))
    t("chat fix 4: and the partial answer went to the first chat",
      json.load(open(os.path.join(cdir, file_a)))["messages"][-1]["content"].startswith("Hello"))

    # 5: deleting the chat that streams does not bring it back.
    chat_gate.clear()
    ct.input.setPlainText("HOLD2 delete me")
    ct.send()
    answer_started()
    ct.delete_chat()
    chat_gate.set()
    QTest.qWait(400)
    t("chat fix 5: a streaming chat stays deleted", not os.path.exists(os.path.join(cdir, file_b))
      and ct.current_file is None and ct.messages == [] and ct.stream is None
      and all(ct.chats.item(i).data(Qt.ItemDataRole.UserRole) != file_b for i in range(ct.chats.count())),
      (os.listdir(cdir), ct.current_file))

    # 8: streaming keeps your scroll position and selection.
    ct.new_chat()
    ct.messages = [m for i in range(40) for m in (
        {"role": "user", "content": "question %d " % i + "word " * 60},
        {"role": "assistant", "content": "answer %d " % i + "text " * 60, "model": first_slot})]
    ct.show_messages()
    chat_gate.clear()
    ct.input.setPlainText("HOLD2 scrolling")
    ct.send()
    answer_started()
    QTest.qWait(200)
    bar = ct.view.verticalScrollBar()
    t("chat fix 8: a new question scrolls to the bottom", bar.maximum() > 0 and bar.value() == bar.maximum(),
      (bar.value(), bar.maximum()))
    ct.on_delta("more text ", "")
    QTest.qWait(200)
    t("chat fix 8: at the bottom it follows the answer", bar.value() == bar.maximum(), (bar.value(), bar.maximum()))
    bar.setValue(0)
    cur = ct.view.textCursor()
    cur.setPosition(0)
    cur.setPosition(5, QTextCursor.MoveMode.KeepAnchor)
    ct.view.setTextCursor(cur)
    doc_before = ct.view.document()
    for _ in range(3):
        ct.on_delta("and more ", "")
        QTest.qWait(150)
    t("chat fix 8: scrolled up, it stays put", bar.value() == 0, bar.value())
    t("chat fix 8: a selection survives the live updates", ct.view.textCursor().hasSelection()
      and ct.view.document() is doc_before, ct.view.textCursor().selectedText())
    t("chat fix 8: only the tail changes", "and more and more and more" in ct.view.toPlainText()
      and ct.view.toPlainText().startswith("You"), ct.view.toPlainText()[:40])
    chat_gate.set()
    chat_idle()

    # 9: Compare shows thinking, uses Max tokens, can stop, renders throttled.
    cmp = chat.compare
    chat.tabs.setCurrentIndex(1)
    for n, cb in cmp.checks.items():
        cb.setChecked(n in ("coder", "fast"))
    cmp.prompt.setPlainText("THINK-ONLY compare")
    cmp.run()
    wait_for(lambda: cmp.stream is None and cmp.go.isEnabled(), 10000)
    pane = cmp.panes["coder"]
    t("chat fix 9: compare shows the thinking", "long thought" in pane["view"].toPlainText()
      and "no answer" in pane["stat"].text(), (pane["view"].toPlainText(), pane["stat"].text()))
    t("chat fix 9: compare asks for the Sampling max tokens",
      seen_requests[-1]["body"]["max_tokens"] == ct.sampling.max_tokens.value(), seen_requests[-1]["body"])
    cmp.prompt.setPlainText("TOO-LONG compare")
    cmp.run()
    wait_for(lambda: cmp.stream is None and cmp.go.isEnabled(), 10000)
    t("chat fix 3: compare shows the server's reason too", "context size" in cmp.panes["coder"]["stat"].text(),
      cmp.panes["coder"]["stat"].text())
    chat_gate.clear()
    cmp.prompt.setPlainText("HOLD2 compare")
    cmp.run()
    wait_for(lambda: cmp.stream is not None and cmp.panes["coder"]["text"], 10000)
    renders = []
    real_render = cmp._render
    cmp._render = lambda p: renders.append(1) or real_render(p)
    for _ in range(60):
        cmp.stream.delta.emit("x", "")
    QTest.qWait(250)
    cmp._render = real_render
    t("chat fix 9: compare renders at most every 80 ms, not per token", 1 <= len(renders) <= 3, len(renders))
    t("chat fix 9: compare has a Stop", cmp.stop_btn.isEnabled())
    cmp.stop()
    wait_for(lambda: cmp.stream is None, 5000)
    chat_gate.set()
    t("chat fix 9: Stop ends the run and skips the rest", cmp.stream is None and cmp.go.isEnabled()
      and not cmp.queue and cmp.panes["fast"]["stat"].text() == "skipped" and not cmp.stop_btn.isEnabled(),
      cmp.panes["fast"]["stat"].text())

    # 1, 2, 10: the Images tab always reaches an end.
    im = chat.images
    chat.tabs.setCurrentWidget(im)
    chat.refresh()

    def busy_file():
        return hgen.busy_path(im.job_key) + "." + im.job_token

    def gen_idle(ms=15000):
        return wait_for(lambda: im.job is None, ms)

    submit_gate.clear()
    im.prompt.setPlainText("slow-submit fox")
    im.generate()
    asked_for("slow-submit fox")
    t("chat fix 1: waiting for the model to take the job", im.job == "pending")
    im.cancel()
    t("chat fix 1: cancel before the job id ends at once", gen_idle(3000) and im.status.text() == "cancelled"
      and im.go.isEnabled() and not im.stop_btn.isEnabled() and not os.path.exists(busy_file()),
      im.status.text())
    submit_gate.set()

    # The model is ready, so sd-server has (or is about to have) the job:
    # Cancel waits for its id and cancels it there, rather than dropping the
    # request and leaving the job running.
    submit_gate.clear()
    fake_ctl["held_but_ready"] = True
    n_posts = len(seen_requests)
    im.prompt.setPlainText("slow-submit fox ready")
    im.generate()
    asked_for("slow-submit fox ready")
    im.cancel()
    QTest.qWait(600)
    t("cancel with the model ready waits for the job id", im.job == "pending", im.status.text())
    submit_gate.set()
    ok = gen_idle(15000)
    fake_ctl["held_but_ready"] = False
    t("then cancels that job on the server", ok and "cancel" in im.status.text()
      and any(r["path"].endswith("/cancel") for r in seen_requests[n_posts:]), im.status.text())

    marks = []
    real_mark = hgen.mark_busy
    im.prompt.setPlainText("forever fox")
    im.generate()
    wait_for(lambda: im.job not in (None, "pending") and "sampling" in im.status.text(), 10000)
    fake_ctl["fail_running"] = True
    wait_for(lambda: not im.polling, 3000)    # a poll already past /running may still succeed
    hgen.mark_busy = lambda *a: marks.append(a)
    ok = gen_idle(15000)
    fake_ctl["fail_running"] = False
    hgen.mark_busy = real_mark
    t("chat fix 2: a router that stops answering ends the job", ok and "lost the job" in im.status.text(),
      im.status.text())
    t("chat fix 2: failed polls do not keep the busy marker fresh", not marks and not os.path.exists(busy_file()),
      marks)

    im.prompt.setPlainText("forever fox two")
    im.generate()
    wait_for(lambda: im.job not in (None, "pending") and "sampling" in im.status.text(), 10000)
    fake_ctl["fail_running"] = True
    im.cancel()
    ok = gen_idle(5000)
    fake_ctl["fail_running"] = False
    t("chat fix 2: cancel when the router does not answer still ends", ok and im.status.text().startswith("cancelled"),
      im.status.text())

    im.prompt.setPlainText("forever fox three")
    im.generate()
    wait_for(lambda: im.job not in (None, "pending") and "sampling" in im.status.text(), 10000)
    im.cancel()
    t("chat fix 1: cancelling a running job ends as the server reports",
      gen_idle(8000) and im.status.text().startswith("cancelled"), im.status.text())

    im.timer.setInterval(100)
    im.prompt.setPlainText("slow-poll fox")
    gets_before = len(seen_gets)
    im.generate()
    wait_for(lambda: im.job not in (None, "pending"), 10000)
    QTest.qWait(2500)
    jid = im.job
    polls = [g for g in seen_gets[gets_before:] if g.endswith("/jobs/%s" % jid)]
    t("chat fix 10: one poll at a time", 1 <= len(polls) <= 4, len(polls))
    im.cancel()
    gen_idle(8000)
    im.timer.setInterval(1000)
    t("chat fix 10: and it still ends", im.job is None, im.status.text())

    # Setup: the extras build only what is ticked, without rebuilding llama.cpp.
    setup = win.pages["setup"]
    ran = []
    real_run = ctx.run
    ctx.run = lambda args, title=None, **kw: ran.append(args) or real_run(["version"], title, **kw)
    setup.with_whisper.setChecked(True)
    setup.with_sd.setChecked(True)
    setup.run_extras()
    ctx.run = real_run
    idle(ctx)
    t("setup builds the ticked extras", ran == [["setup", "--whisper-only", "--sd-only"]], ran)

    # The Requests tab, fed a record exactly as llama-swap v257 returns it.
    logs = win.pages["logs"]
    sample = {"data": [{"id": 6, "timestamp": "2026-10-01T23:18:15-05:00", "src": "ip:127.0.0.1", "model": "coder",
                        "req_path": "/v1/chat/completions", "resp_content_type": "text/event-stream",
                        "resp_status_code": 200,
                        "tokens": {"cache_tokens": 3, "draft_tokens": 304, "draft_acc_tokens": 90, "input_tokens": 10,
                                   "output_tokens": 107, "prompt_per_second": 340.9, "tokens_per_second": 53.33},
                        "duration_ms": 2054, "has_capture": True}]}
    logs.show_requests(sample)
    row = [logs.requests.item(0, c).text() if logs.requests.item(0, c) else "" for c in range(10)]
    t("requests tab maps the real fields", row == ["23:18:15", "coder", "200", "10", "107", "3", "53.3", "30%",
                                                   "2.1s", "/v1/chat/completions"], row)

    print("Review fixes")
    # Custom sampling survives the state refresh.
    win.show_page("chat")
    chat.tabs.setCurrentIndex(0)
    chat.chat.sampling.mode.setCurrentIndex(1)
    chat.chat.sampling.temp.setValue(1.7)
    store.state_changed.emit(store.state)
    QTest.qWait(100)
    t("custom sliders survive a refresh", abs(chat.chat.sampling.temp.value() - 1.7) < 1e-6,
      chat.chat.sampling.temp.value())
    chat.chat.sampling.mode.setCurrentIndex(0)

    # The Slots table is not rebuilt when nothing changed.
    win.show_page("slots")
    QTest.qWait(300)
    before = slots_page.table.cellWidget(0, 2)
    store.state_changed.emit(store.state)
    QTest.qWait(100)
    t("unchanged state keeps the table", slots_page.table.cellWidget(0, 2) is before)

    # Meters copy the shared colours instead of changing them.
    red_alpha = W.RED.alpha()
    m = W.Meter()
    m.set(0.95, "x")
    m.grab()
    t("a meter does not change the shared red", W.RED.alpha() == red_alpha, W.RED.alpha())

    # "Run again" does not repeat a confirmation.
    from halo_gui.cli import Job
    seen = []
    old_job = Job(["models", "rm", "coder", "--yes"], queued=True)
    old_job.dispatch = lambda args: seen.append(args)
    ctx.cli.retry(old_job)
    t("run again drops --yes", seen == [["models", "rm", "coder"]], seen)
    ctx.cli.retry(old_job, keep_yes=True)
    t("run when free keeps it", seen[-1][-1] == "--yes", seen)

    # Profile import lets halo ask before replacing.
    ran = []
    real_run = ctx.run
    ctx.run = lambda args, title=None, **kw: ran.append(args)
    from PyQt6.QtWidgets import QFileDialog
    real_open = QFileDialog.getOpenFileName
    QFileDialog.getOpenFileName = staticmethod(lambda *a, **k: ("/tmp/x.tar.gz", ""))
    win.pages["profiles"].import_()
    QFileDialog.getOpenFileName = real_open
    t("import passes no --yes", ran and "--yes" not in ran[-1], ran)

    # Bench starts only after the unload finished.
    bench = win.pages["bench"]
    bench.loaded = lambda slot: True
    ran.clear()
    pending = []
    ctx.run = lambda args, title=None, **kw: (ran.append(args), pending.append(kw.get("on_done")), Job(args))[2]
    bench.slot.clear(); bench.slot.addItem("coder")
    bench.run_bench()
    t("bench waits for the unload", ran == [["unload", "coder"]], ran)

    class Done:
        rc = 0
    pending[0](Done())
    t("then runs", ran[-1][:2] == ["bench", "coder"], ran)

    # --- pages fixes ---
    print("Pages fixes")
    import copy
    import time as _time

    from PyQt6.QtCore import Qt as _Qt
    from PyQt6.QtWidgets import QComboBox as _Combo
    from PyQt6.QtWidgets import QLabel as _Label
    fix_errors, fix_infos = [], []
    stub_error, stub_info, stub_confirm, real_read = W.error, W.info, W.confirm, ctx.cli.read
    W.error = lambda parent, title, text: fix_errors.append((title, text))
    W.info = lambda parent, title, text: fix_infos.append(text)
    reads = []

    def fake_read(args, cb=None, err=None):
        reads.append((list(args), cb, err))

    class Res:
        """A finished job, as on_done and read error callbacks see it."""
        def __init__(self, rc=0, args=(), err="boom"):
            self.rc, self.args, self.title, self._err = rc, list(args), "job", err
            self.state = "done" if rc == 0 else "failed"

        def error_text(self):
            return self._err

    # 1. The catalog opens A to Z.
    cat = win.pages["catalog"]
    win.show_page("catalog")
    wait_for(lambda: cat.table.rowCount() > 1, 8000)
    ids = [cat.table.item(r, 0).text() for r in range(cat.table.rowCount())]
    t("catalog opens sorted A to Z", len(ids) > 1 and ids == sorted(ids) and
      cat.table.horizontalHeader().sortIndicatorOrder() == _Qt.SortOrder.AscendingOrder, ids[:4])

    # 2. Saving one setting keeps the other unsaved edits.
    win.show_page("config")
    wait_for(lambda: len(config_page.fields) > 2, 8000)
    config_page.rebuild(force=True)
    editable = [f for f in config_page.fields.values() if isinstance(f.w, _Combo) and f.w.isEditable()]
    f1, f2 = editable[0], editable[1]
    f1.w.setEditText("777")
    f2.w.setEditText("888")
    config_page.after(Res(0, ["config", "--set", "%s=777" % f1.key]))
    QTest.qWait(600)
    f2 = config_page.fields[f2.key]
    t("a saved setting does not discard other edits", not config_page.fields[f1.key].changed()
      and f2.changed() and f2.value() == "888", (f1.key, f2.key, f2.value()))
    config_page.rebuild(force=True)

    # 3. An unchanged config keeps the form; a rebuild keeps the scroll position.
    host = config_page.form_host.widget()
    store.config_changed.emit(store.config)
    t("an unchanged config keeps the settings form", config_page.form_host.widget() is host)
    config_page.tabs.setCurrentIndex(0)
    QTest.qWait(100)
    sbar = config_page.form_host.verticalScrollBar()
    sbar.setValue(sbar.maximum() // 2)
    pos = sbar.value()
    config_page.rebuild(force=True)
    t("a rebuild keeps the scroll position", pos > 0 and config_page.form_host.widget() is not host
      and sbar.value() == pos, (pos, sbar.value(), sbar.maximum()))

    # 4. The raw config.env save asks before it unsets anything.
    env_path = os.path.join(cfg, "config.env")
    env_before = open(env_path).read() if os.path.exists(env_path) else ""
    with open(env_path, "w") as fh:
        fh.write(env_before + ("" if env_before.endswith("\n") or not env_before else "\n") + "HALO_UBATCH=512\n")
    store.refresh_config()
    wait_for(lambda: any(s["key"] == "HALO_UBATCH" and s.get("source") == "file"
                         for s in (store.config or {}).get("settings") or []), 8000)
    config_page.load_raw()
    config_page.raw.setPlainText("\n".join(x for x in config_page.raw.toPlainText().splitlines()
                                           if not x.startswith("HALO_UBATCH=")))
    ran.clear(); pending.clear()
    n_asked = len(asked)
    W.confirm = lambda parent, title, text, **kw: asked.append(title) or False
    config_page.save_raw()
    W.confirm = stub_confirm
    t("raw save asks before removing a setting", asked[n_asked:] == ["Save config.env"] and not ran,
      (asked[n_asked:], ran))
    config_page.save_raw()
    t("and removes it once confirmed", ran == [["config", "--unset", "HALO_UBATCH"]], ran)
    with open(env_path, "w") as fh:
        fh.write(env_before)
    store.refresh_config()
    wait_for(lambda: not any(s["key"] == "HALO_UBATCH" and s.get("source") == "file"
                             for s in (store.config or {}).get("settings") or []), 8000)
    config_page.load_raw()

    # 5. The live view starts over only on a new stream connection (which
    # replays the history); showing the page again over an open one keeps it.
    win.show_page("logs")
    logs.live.add("an old history line")
    logs.on_show()                       # Refresh, or the window coming back
    t("refreshing logs keeps the live lines", "an old history line" in logs.live.toPlainText())
    ctx.router.log_started.emit()
    t("router (live) does not repeat its history", "an old history line" not in logs.live.toPlainText())

    # 6. Level and filter redraw 20,000 lines in one pass; typing is debounced.
    logs.stop()
    logs.filter.setText("")
    QTest.qWait(300)
    logs.received.clear()
    for i in range(20000):
        logs.received.append({"ev": "data", "msg": "line %d here" % i, "prio": 3 if i % 100 == 0 else 6})
    t0 = _time.monotonic()
    logs.level.setCurrentIndex(2)
    took_err = _time.monotonic() - t0
    t("errors only shows only errors", logs.view.blockCount() == 200, logs.view.blockCount())
    t0 = _time.monotonic()
    logs.level.setCurrentIndex(0)
    took_all = _time.monotonic() - t0
    t("everything redraws 20,000 lines quickly", logs.view.blockCount() == 20000 and took_all < 0.5,
      (logs.view.blockCount(), took_err, took_all))
    logs.filter.setText("line 1999")
    t("filter typing waits for a pause", logs._filter_timer.isActive() and logs.view.blockCount() == 20000)
    QTest.qWait(400)
    t("then filters", logs.view.toPlainText().split("\n") == ["line 1999 here", "line 19990 here",
                                                              "line 19991 here", "line 19992 here",
                                                              "line 19993 here", "line 19994 here",
                                                              "line 19995 here", "line 19996 here",
                                                              "line 19997 here", "line 19998 here",
                                                              "line 19999 here"], logs.view.blockCount())
    logs.filter.setText("")
    logs.received.clear()
    logs.redraw()

    # 7. Telemetry: a failed recorder toggle and a failed history read are shown.
    tel = win.pages["telemetry"]
    win.show_page("telemetry")
    fix_errors.clear()
    tel.monitor_done(Res(1, err="no user manager"))
    t("a failed recorder toggle is reported", fix_errors and "no user manager" in fix_errors[-1][1], fix_errors)
    ctx.cli.read = lambda args, cb=None, err=None: (err(Res(1, err="no database")) if args[0] == "history"
                                                    else real_read(args, cb, err))
    tel.range.setCurrentIndex(1)
    ctx.cli.read = real_read
    t("a failed history read says so", "no database" in tel.history_note.text(), tel.history_note.text())
    tel.range.setCurrentIndex(0)
    t("and the live range clears it", tel.history_note.text() == "")

    # 8. Hub: the newest search wins; details wait for the row you stop on.
    hub_s = win.pages["hub"].search
    win.show_page("hub")
    ctx.cli.read = fake_read
    reads.clear()
    hub_s.terms.setText("first"); hub_s.go()
    hub_s.terms.setText("second"); hub_s.go()
    reads[1][1]({"repos": [{"repo": "org/new", "info": {"params": "1B"}}]})
    reads[0][1]({"repos": [{"repo": "org/old", "info": {"params": "1B"}}]})
    t("a slow earlier search does not overwrite a newer one", [r["repo"] for r in hub_s.repos] == ["org/new"],
      hub_s.repos)
    hub_s.set_repos([{"repo": "a/1"}, {"repo": "a/2"}, {"repo": "a/3"}])
    QTest.qWait(400)
    reads.clear()
    for r in (1, 2, 0, 1, 2):
        hub_s.table.selectRow(r)
    t("moving through results asks the Hub nothing yet", not reads, [a for a, _c, _e in reads])
    QTest.qWait(450)
    t("then only the row you stop on is fetched", [a for a, _c, _e in reads] == [["models", "info", "a/3"]],
      [a for a, _c, _e in reads])
    hub_s.table.selectRow(0)
    QTest.qWait(450)
    reads[0][2](Res(1, err="stale failure"))
    reads[0][1]({"params": "9B"})
    t("a stale detail reply is not shown", "stale failure" not in hub_s.info.toHtml()
      and "a/1" in hub_s.info.toHtml(), hub_s.info.toPlainText())
    reads[1][1]({"params": "5B"})
    t("the current one is", "5B" in hub_s.info.toPlainText(), hub_s.info.toPlainText())
    hub_s.set_repos([])

    # 9. Profiles: the diff belongs to the selected profile; Load waits for it.
    prof = win.pages["profiles"]
    win.show_page("profiles")
    reads.clear()
    prof.render({"profiles": [{"name": "p1", "created": 0}, {"name": "p2", "created": 0}]})
    prof.table.clearSelection()
    prof.table.setCurrentCell(-1, -1)
    prof.table.selectRow(0)
    prof.table.selectRow(1)
    p1 = next(x for x in reads if x[0] == ["profile", "show", "p1"])
    p2 = next(x for x in reads if x[0] == ["profile", "show", "p2"])
    p1[1]({"diff": "P1 DIFF"})
    t("a late diff for another profile is dropped", "P1 DIFF" not in prof.diff.toPlainText()
      and prof.diff_for is None, prof.diff.toPlainText())
    ran.clear(); pending.clear(); reads.clear()
    n_asked = len(asked)
    texts = []
    W.confirm = lambda parent, title, text, **kw: asked.append(title) or texts.append(text) or True
    prof.load_selected()
    t("load does not confirm against a missing diff", asked[n_asked:] == [] and not ran
      and [a for a, _c, _e in reads] == [["profile", "show", "p2"]], (asked[n_asked:], ran, reads))
    p2[1]({"diff": "STALE P2"})       # the first request for p2 is stale now
    reads[0][1]({"diff": "P2 DIFF"})
    W.confirm = stub_confirm
    t("then confirms with this profile's diff and loads it", asked[n_asked:] == ["Load profile"]
      and "P2 DIFF" in texts[0] and ran == [["profile", "load", "p2", "--yes"]], (asked[n_asked:], texts, ran))
    # Even with this profile's comparison on screen, Load compares afresh:
    # the setup may have changed since (Settings, a terminal).
    ran.clear(); reads.clear(); texts = []
    n_asked = len(asked)
    W.confirm = lambda parent, title, text, **kw: asked.append(title) or texts.append(text) or True
    prof.load_selected()
    t("load compares afresh even with a comparison on screen", asked[n_asked:] == []
      and [a for a, _c, _e in reads] == [["profile", "show", "p2"]], (asked[n_asked:], reads))
    reads[-1][1]({"diff": "FRESH P2"})
    W.confirm = stub_confirm
    t("and confirms with the fresh one", texts and "FRESH P2" in texts[0], texts)
    reads.clear()
    prof.table.selectRow(0)
    reads[-1][2](Res(1, err="no such profile"))
    t("a failed diff says so and is not used", "no such profile" in prof.diff.toPlainText()
      and prof.diff_for is None)
    fix_errors.clear()
    prof.reload()
    reads[-1][2](Res(1, err="list broke"))
    t("a failed profile list is reported", fix_errors and "list broke" in fix_errors[-1][1], fix_errors)
    ctx.cli.read = real_read
    prof.reload()

    # 10. Benchmarks offer downloaded chat slots only.
    bench.fill_slots()
    names = [bench.slot.itemText(i) for i in range(bench.slot.count())]
    kinds = {s["slot"]: s.get("kind") or "chat" for s in store.slots()}
    t("benchmarks offer only chat slots", names and all(kinds.get(x) == "chat" for x in names)
      and "paint" not in names, (names, kinds))
    store.slots = lambda: [{"slot": "paint", "kind": "image", "status": "downloaded"}]
    bench.fill_slots()
    ran.clear(); fix_infos.clear()
    bench.run_bench()
    del store.slots
    t("with none, a click explains why", bench.slot.count() == 0 and not ran and fix_infos
      and "chat slot" in fix_infos[-1], (ran, fix_infos))
    bench.fill_slots()

    # 11. The dashboard's model rows survive a poll that changed nothing.
    dash = win.pages["dashboard"]
    dash.on_state(store.state)
    w0 = dash.models_box.itemAt(0).widget()
    dash.on_state(store.state)
    router.running_changed.emit(list(router.running))
    t("unchanged state keeps the dashboard's model rows", dash.models_box.itemAt(0).widget() is w0)
    st2 = copy.deepcopy(store.state)
    st2["slots"][0]["quant"] = "XYZ"
    dash.on_state(st2)
    t("a change redraws them", dash.models_box.itemAt(0).widget() is not w0 and
      any("XYZ" in x.text() for x in dash.models_box.itemAt(0).widget().findChildren(_Label)))
    dash.on_state(store.state)

    # 12. Doctor: "Run again" replaces the running report instead of mixing in.
    doc_page = win.pages["doctor"]
    made = []
    ctx.run = lambda args, title=None, **kw: made.append(Job(args)) or made[-1]
    doc_page.run()
    doc_page.run()
    made[0].message.emit({"ev": "ok", "msg": "OLD"})
    made[1].message.emit({"ev": "ok", "msg": "NEW"})
    made[0].finished.emit(made[0])
    t("run again stops the first doctor run", made[0].state == "cancelled")
    t("and shows only the new run", doc_page.tree.topLevelItemCount() == 1
      and doc_page.tree.topLevelItem(0).text(0) == "NEW" and doc_page.summary.text() == "Running…",
      (doc_page.tree.topLevelItemCount(), doc_page.summary.text()))
    made[1].finished.emit(made[1])
    t("the new run's end is reported", doc_page.summary.text().startswith("1 ok"), doc_page.summary.text())
    ctx.run = lambda args, title=None, **kw: (ran.append(args), pending.append(kw.get("on_done")), Job(args))[2]

    # 13. Activity: no tick while idle; rows and bars update in place.
    act = win.pages["activity"]
    win.show_page("activity")
    QTest.qWait(100)
    t("activity does not tick while nothing runs", not act.timer.isActive())
    bar0 = act.table.cellWidget(0, 2)
    act.refresh()
    t("activity updates rows in place", act.table.rowCount() > 0 and bar0 is not None
      and act.table.cellWidget(0, 2) is bar0)
    fj = Job(["version"], title="a running job")
    ctx.cli.jobs.append(fj)
    ctx.cli.job_added.emit(fj)
    fj.state, fj.started = "running", _time.time()
    fj.changed.emit()
    QTest.qWait(300)
    t("activity ticks while a job runs", act.timer.isActive())
    bar_fj = act.table.cellWidget(0, 2)
    fj.progress = (50, 100)
    fj.changed.emit()
    QTest.qWait(300)
    t("progress moves the same bar", act.table.cellWidget(0, 2) is bar_fj and bar_fj.value() == 500,
      bar_fj.value())
    win.show_page("dashboard")
    t("and stops ticking when you leave", not act.timer.isActive())
    win.show_page("activity")
    fj.state, fj.rc, fj.ended = "done", 0, _time.time()
    ctx.cli.jobs.remove(fj)
    ctx.cli.job_finished.emit(fj)
    t("and stops when nothing runs", not act.timer.isActive())

    # 14. Tune: a failed read explains the empty page.
    tune = win.pages["tune"]
    win.show_page("tune")
    tune.loaded = False
    ctx.cli.read = lambda args, cb=None, err=None: err(Res(1, err="tune broke"))
    tune.on_show()
    ctx.cli.read = real_read
    t("a failed tuning read is explained", any("tune broke" in x.text() for x in
                                               tune.items_box.findChildren(_Label)))
    tune.on_show()
    wait_for(lambda: tune.loaded, 8000)

    # 15. Slots: a failed pin is reported and the drop-down goes back.
    win.show_page("slots")
    slots_page.rebuild(force=True)
    prow = next(i for i, x in enumerate(slots_page.rows) if not x.get("empty"))
    pslot = slots_page.rows[prow]["slot"]
    actual = next((s.get("value") or "" for s in (store.config or {}).get("settings") or []
                   if s["key"] == "HALO_QUANT_" + pslot), "")
    pin = slots_page.table.cellWidget(prow, 8)
    other = next(i for i in range(pin.count()) if pin.itemData(i) != actual)
    ran.clear(); pending.clear(); fix_errors.clear()
    pin.setCurrentIndex(other)
    t("a pin waits for its config change", len(ran) == 1 and ran[0][0] == "config", ran)
    pending[0](Res(1, err="bad quant"))
    t("a failed pin is reported and nothing refreshed", fix_errors and "bad quant" in fix_errors[-1][1]
      and len(ran) == 1, (fix_errors, ran))
    t("and the drop-down shows the real pin", slots_page.table.cellWidget(prow, 8).currentData() == actual,
      slots_page.table.cellWidget(prow, 8).currentData())
    slots_page.table.cellWidget(prow, 8).setCurrentIndex(other)
    pending[-1](Res(0))
    t("a pin that worked re-resolves the quant", ran[-1] == ["models", "refresh", pslot], ran)
    slots_page.rebuild(force=True)

    W.error, W.info, W.confirm, ctx.cli.read = stub_error, stub_info, stub_confirm, real_read
    ran.clear(); pending.clear()

    # A reconnected router log stream replays its history: the view starts over.
    logs_pg = win.pages["logs"]
    logs_pg.live.add("old line", None)
    ctx.router.log_started.emit()
    t("a new log stream connection clears the live view", "old line" not in logs_pg.live.toPlainText())

    # "Add and select" selects only after a successful add.
    ran.clear(); pending.clear()
    hub_tab = win.pages["hub"].search
    from halo_gui.pages import hub as hubmod
    class FakeDlg:
        def __init__(self, *a):
            from PyQt6.QtWidgets import QComboBox, QLineEdit
            self.repo = QLineEdit("org/Model-GGUF"); self.mid = QLineEdit(""); self.slot = QComboBox()
            self.slot.addItem("coder"); self.select = QComboBox(); self.select.addItem("a")
        def exec(self):
            return True
        def derived_id(self):
            return "model"
    real_dlg = hubmod.AddDialog
    hubmod.AddDialog = FakeDlg
    hub_tab.repos = [{"repo": "org/Model-GGUF"}]
    hub_tab.table.setRowCount(1); hub_tab.table.selectRow(0)
    hub_tab.current = lambda: {"repo": "org/Model-GGUF"}
    hub_tab.add_repo()
    hubmod.AddDialog = real_dlg

    class Failed:
        rc = 1
        title = "add"
        def error_text(self):
            return "exists"
    real_error = W.error
    W.error = lambda *a: None
    pending[0](Failed())
    W.error = real_error
    t("a failed add selects nothing", len(ran) == 1, ran)
    ctx.run = real_run

    # The log filter works on received lines; no new process per keystroke.
    logs = win.pages["logs"]
    win.show_page("logs")
    QTest.qWait(300)
    job_before = logs.job
    logs.filter.setText("abc")
    QTest.qWait(400)
    t("filtering does not restart the follower", logs.job is job_before)

    # Quitting asks while a change is pending.
    asked_before = len(asked)
    real_confirm = W.confirm
    W.confirm = lambda parent, title, text, **kw: asked.append(title) or False
    ctx.cli.pending = lambda: [old_job]
    ctx.quit()
    W.confirm = real_confirm
    del ctx.cli.pending
    t("quit asks while work is pending", asked[asked_before:] == ["Quit halo"], asked[asked_before:])

    # One window per setup: the instance name carries the config folder.
    srv = A.single_instance(None)
    import hashlib

    from halo_gui import paths as gp
    t("instance name is per setup", srv is not None and
      srv.serverName().endswith(hashlib.sha1(gp.config_dir().encode()).hexdigest()[:8]), srv and srv.serverName())
    # Another launch talks to it: "quit" reaches ctx.quit, "show" does not.
    if srv:
        t("a second launch finds it", A.send_to_running("quit"))
        got = srv.waitForNewConnection(1000) and srv.nextPendingConnection()
        if got:
            got.waitForReadyRead(300)
        text = bytes(got.readAll()).decode() if got else ""
        t("--quit sends quit", text == "quit\n", repr(text))
        srv.close()
    t("--quit with nothing running says so", not A.send_to_running("quit"))
    quits = []
    real_quit = ctx.quit
    ctx.quit = lambda: quits.append(1)
    A.on_message(ctx, "show \n")
    t("show does not quit", not quits)
    A.on_message(ctx, "quit\n")
    t("quit message quits", quits == [1], quits)
    ctx.quit = real_quit

    # Qt 6 closes windows on quit: that close must not hide to the tray and
    # notify "still running".
    hints = []
    real_hint = tray.hint_once
    tray.hint_once = lambda: hints.append(1)
    from PyQt6.QtGui import QCloseEvent
    ev = QCloseEvent()
    ctx.quitting = True
    win.closeEvent(ev)
    t("closing while quitting is accepted", ev.isAccepted() and not hints, (ev.isAccepted(), hints))
    ctx.quitting = False
    tray.hint_once = real_hint

    # --- core fixes ---
    print("Core fixes")
    import io
    import time as _time

    from halo_gui import cli as C
    from halo_gui import core as GC
    from halo_gui import dialogs as D
    from halo_gui import state as GS
    from halo_gui.cli import Job
    from PyQt6 import sip
    from PyQt6.QtCore import QObject, Qt, pyqtSignal
    from PyQt6.QtGui import QExposeEvent, QRegion

    # A stand-in for the halo program: the last argument says how to behave.
    stub = os.path.join(sb, "stub-halo")
    stub_pids = os.path.join(sb, "stub.pids")
    stub_lock = os.path.join(sb, "stub.locked")
    with open(stub, "w") as fh:
        fh.write("""#!/bin/bash
cmd="${@: -1}"
case "$cmd" in
  stubborn) trap '' TERM; sleep 300 & echo "$$ $!" >> '%s'; wait ;;
  busy) if [ -e '%s' ]; then echo '{"ev":"error","msg":"locked"}'; exit 75; fi; echo '{"ev":"done"}' ;;
  split) printf 'hel' >&2; sleep 0.3; printf 'lo\\n' >&2; printf 'tail' >&2 ;;
  slow) sleep 0.5 ;;
  fail) echo '{"ev":"error","msg":"nope"}'; exit 1 ;;
  *) echo '{}' ;;
esac
""" % (stub_pids, stub_lock))
    os.chmod(stub, 0o755)
    real_bin = os.environ["HALO_BIN"]
    os.environ["HALO_BIN"] = stub

    def gone(pid):
        try:
            with open("/proc/%d/stat" % pid) as fh:
                return fh.read().rsplit(")", 1)[1].split()[0] in ("Z", "X")
        except OSError:
            return True

    class Win:                       # what Ctx.run needs of the window
        def __init__(self, answer):
            self.answer, self.asked, self.failed = answer, [], []

        def ask_run_when_free(self, job):
            self.asked.append(job.title)
            return self.answer

        def job_failed(self, job):
            self.failed.append(job.title)

    class FakeStore(QObject):
        state_changed = pyqtSignal(dict)

        def __init__(self):
            super().__init__()
            self.state, self.refreshed, self.forced = {"lock": {"held": True}}, 0, 0

        def refresh(self, force=False):
            self.refreshed += 1
            self.forced += bool(force)

    try:
        # 1. The queue moves on before the caller's on_done (and its dialogs).
        c1 = HaloCli()
        seen1 = {}
        j2 = []
        j1 = c1.run(["slow"], "first", on_done=lambda j: seen1.update(current=c1.running_job(),
                                                                       second=j2[0].state))
        j2.append(c1.run(["ok"], "second"))
        wait_for(lambda: not j2[0].running, 10000)
        t("on_done runs after the next queued job started",
          seen1.get("current") is j2[0] and seen1.get("second") == "running", seen1)
        # A failure dialog waits until the signal is handled.
        c1b = HaloCli()
        ctx1 = A.Ctx(c1b, store, router, telemetry)
        ctx1.window = Win(False)
        jf = ctx1.run(["fail"], "failing")
        during = []
        jf.finished.connect(lambda j: during.append(list(ctx1.window.failed)))
        wait_for(lambda: ctx1.window.failed, 10000)
        t("the failure dialog opens after the job's signal", during == [[]] and ctx1.window.failed == ["failing"],
          (during, ctx1.window.failed))

        # 2. Jobs stopped by quitting call nobody back.
        c2 = HaloCli()
        ctx2 = A.Ctx(c2, store, router, telemetry)
        ctx2.window = Win(False)
        calls2 = []
        ctx2.run(["slow"], "a", on_done=lambda j: calls2.append("a"))
        ctx2.run(["slow"], "b", on_done=lambda j: calls2.append("b"))
        ctx2.quitting = True
        c2.shutdown()
        QTest.qWait(300)
        t("jobs stopped by the quit call nobody back", calls2 == [] and not ctx2.window.failed, calls2)
        notes = []
        real_notify = tray.notify
        tray.notify = lambda *a: notes.append(a)
        jq = Job(["models", "pull", "coder"], queued=True)
        jq.state, jq.shutdown, jq.progress, jq.started, jq.ended = "cancelled", True, (1, 2), 1.0, 100.0
        win.on_job_finished(jq)
        t("no 'failed' notification for a job the quit stopped", notes == [], notes)
        jq.shutdown = False
        win.isActiveWindow = lambda: False
        win.on_job_finished(jq)
        del win.isActiveWindow
        tray.notify = real_notify
        t("other finished downloads still notify", len(notes) == 1, notes)

        # 3. Shutdown SIGKILLs a process group that ignores SIGTERM, once.
        c3 = HaloCli()
        j3 = c3.run(["stubborn"], "stubborn", queued=False)
        r3 = c3.read(["stubborn"])
        wait_for(lambda: os.path.exists(stub_pids) and len(open(stub_pids).read().split()) >= 4, 10000)
        pids = [int(p) for p in open(stub_pids).read().split()]
        pid3 = j3.pgid
        t("a job is its own process group", pid3 and os.getpgid(pid3) == pid3, (pid3, pid3 and os.getpgid(pid3)))
        t0 = _time.monotonic()
        c3.shutdown(wait_ms=500)
        took = _time.monotonic() - t0
        t("shutdown does not wait past its deadline", took < 4, took)
        t("halo, its children and readers are SIGKILLed", wait_for(lambda: all(gone(p) for p in pids), 5000),
          [(p, gone(p)) for p in pids])
        t0 = _time.monotonic()
        c3.shutdown()
        t("a second shutdown does nothing", _time.monotonic() - t0 < 0.1 and c3.shutting_down)
        t("its jobs were marked as stopped by the quit", j3.shutdown and r3.shutdown, (j3.shutdown, r3.shutdown))

        # 4. Declining "Run when free" still reports back.
        open(stub_lock, "w").close()
        c4 = HaloCli()
        ctx4 = A.Ctx(c4, store, router, telemetry)
        ctx4.window = Win(False)
        got4 = []
        ctx4.run(["busy"], "busy one", on_done=lambda j: got4.append(j.state))
        wait_for(lambda: got4, 10000)
        t("declining run-when-free calls on_done", got4 == ["busy"] and ctx4.window.asked == ["busy one"],
          (got4, ctx4.window.asked))

        # 5 and 15. Run when free: waits on the lock file's state, no timer;
        # pending, cancellable; on_job follows the replacement job.
        c5 = HaloCli()
        fs = FakeStore()
        ctx5 = A.Ctx(c5, fs, router, telemetry)
        ctx5.window = Win(True)
        done5, jobs5 = [], []
        ctx5.run(["busy"], "waits", on_done=lambda j: done5.append(j.state), on_job=jobs5.append)
        wait_for(lambda: jobs5[0].state == "waiting", 10000)
        t("a job waiting for the lock is 'waiting'", jobs5[0].state == "waiting", jobs5[0].state)
        t("and counts as pending (quit asks)", jobs5[0] in c5.pending(), c5.pending())
        timers = c5.findChildren(QTimer, options=Qt.FindChildOption.FindDirectChildrenOnly)
        t("no polling timer", not timers and fs.refreshed == 1, (timers, fs.refreshed))
        t("its one state read is forced past a read already under way", fs.forced == 1, fs.forced)
        fs.state_changed.emit({"lock": {"held": True}})
        QTest.qWait(100)
        t("still waits while the lock is held", jobs5[0].state == "waiting" and len(jobs5) == 1)
        os.remove(stub_lock)
        fs.state_changed.emit({"lock": {"held": False}})
        wait_for(lambda: done5, 10000)
        t("a free lock runs it again and reports back", done5 == ["done"], done5)
        t("on_job is told about the replacement job", len(jobs5) == 2 and jobs5[1] is not jobs5[0]
          and jobs5[1].args == ["busy"], [j.args for j in jobs5])
        t("the replaced job is no longer pending", jobs5[0] not in c5.pending(), jobs5[0].state)
        open(stub_lock, "w").close()
        done5b = []
        w5 = ctx5.run(["busy"], "cancel me", on_done=lambda j: done5b.append(j.state))
        wait_for(lambda: w5.state == "waiting", 10000)
        w5.cancel()
        t("cancelling a waiting job reports back", done5b == ["cancelled"] and w5 not in c5.pending(), done5b)
        os.remove(stub_lock)
        fs.state_changed.emit({"lock": {"held": False}})
        QTest.qWait(300)
        t("and it does not run later", len([j for j in c5.jobs if j.title == "cancel me"]) == 1,
          [j.title for j in c5.jobs])

        # 15. Setup and Benchmarks follow a replacement job.
        two = [Job(["setup"], "Setup"), Job(["setup", "--yes"], "Setup")]
        real_run5 = ctx.run

        def fake_run(args, title=None, **kw):
            for j in two:
                kw["on_job"](j)
            return two[0]

        ctx.run = fake_run
        win.pages["setup"].run_setup()
        t("setup's console follows the replacement job", win.pages["setup"].console.job is two[1])
        bench = win.pages["bench"]
        bench.ctx_rows = []
        bench.start(["bench-ctx", "coder"], "Context benchmark coder")
        ctx.run = real_run5
        t("bench's console follows the replacement job", bench.console.job is two[1])
        two[1].message.emit({"ev": "ctx_row", "size": 32768, "pp": 100.0, "tg": 10.0, "fill_s": 3,
                             "status": "comfortable"})
        t("and its rows", len(bench.ctx_rows) == 1, bench.ctx_rows)

        # 13. stderr comes in whole lines.
        c13 = HaloCli()
        j13 = c13.run(["split"], "split", queued=False, quiet=True)
        wait_for(lambda: not j13.running, 10000)
        t("stderr lines are not split by reads", j13.stderr == ["hello", "tail"], j13.stderr)
    finally:
        os.environ["HALO_BIN"] = real_bin
        for f in (stub_lock,):
            if os.path.exists(f):
                os.remove(f)

    # 6. The version facts are cached and read again after update or setup.
    views = GC.core()[1]
    real_vj = views.version_json
    vcalls = []
    views.version_json = lambda h: (vcalls.append(1), real_vj(h))[1]
    GC.invalidate_version()
    d6 = GC.state_doc()
    GC.state_doc()
    t("state reads the version once", len(vcalls) == 1 and (d6.get("version") or {}).get("version"), vcalls)
    store._on_job_finished(Job(["update"], queued=True))
    GC.state_doc()
    t("and again after an update", len(vcalls) == 2, vcalls)
    views.version_json = real_vj

    # 7. Fewer wake-ups: no 1 s timer without a job, one icon per look, a
    # tooltip only when it changes.
    idle(ctx)
    win.update_job_status()
    t("the job timer stops with nothing running", not win.job_timer.isActive())
    real_cur, real_on = ctx.cli._current, win.on_screen
    ctx.cli._current, win.on_screen = Job(["x"]), True
    win.update_job_status()
    ticking = win.job_timer.isActive()
    ctx.cli._current, win.on_screen = real_cur, real_on
    win.update_job_status()
    t("and runs while one does", ticking and not win.job_timer.isActive())
    t("status icons are rendered once per look", A.status_icon("#123456", True) is A.status_icon("#123456", True))

    class Icon:
        def __init__(self):
            self.icons, self.tips = 0, 0

        def setIcon(self, _i):
            self.icons += 1

        def setToolTip(self, _t):
            self.tips += 1

    real_icon = tray.icon
    tray.icon = Icon()
    tray.look = None
    tray.on_state({"service": {"active": False}})
    tray.on_state({"service": {"active": False}})
    tray.on_sample({"gpu": {"busy_pct": 3}})
    tray.on_sample({"gpu": {"busy_pct": 3}})
    t("the tray icon is set only when it changes", tray.icon.icons == 1, tray.icon.icons)
    t("the tooltip is set only when it changes", tray.icon.tips == 1, tray.icon.tips)
    tray.icon = real_icon

    # 8 and 14. Minimised or unexposed counts as hidden for the current page.
    win.show_page("dashboard")
    QTest.qWait(200)
    dash = win.pages["dashboard"]
    seen8 = []
    dash.on_show = lambda **kw: seen8.append("show")
    dash.on_hide = lambda: seen8.append("hide")
    win.showMinimized()
    QTest.qWait(200)
    t("minimising tells the page it is hidden", seen8[-1:] == ["hide"], seen8)
    win.showNormal()
    QTest.qWait(200)
    t("restoring tells it it is shown", seen8[-1:] == ["show"], seen8)

    class Unexposed:
        def isExposed(self):
            return False

    handle = win._filtered
    win.windowHandle = lambda: Unexposed()
    QApplication.sendEvent(handle, QExposeEvent(QRegion()))
    QTest.qWait(100)
    t("an unexposed window counts as hidden", seen8[-1:] == ["hide"] and not win.on_screen, seen8)
    del win.windowHandle
    QApplication.sendEvent(handle, QExposeEvent(QRegion(0, 0, 10, 10)))
    QTest.qWait(100)
    t("exposed again, it is shown", seen8[-1:] == ["show"] and win.on_screen, seen8)
    del dash.on_show, dash.on_hide

    # 9. A second launch passes its activation token on.
    os.environ["XDG_ACTIVATION_TOKEN"] = "tok-1"
    t("the show message carries the token", A.show_message("logs") == "show logs tok-1" and
      A.show_message(None) == "show  tok-1", (A.show_message("logs"), A.show_message(None)))
    os.environ.pop("XDG_ACTIVATION_TOKEN")
    t("and stays the old message without one", A.show_message(None) == "show ", repr(A.show_message(None)))
    shown9 = []
    real_bu, real_sp = win.bring_up, win.show_page
    win.bring_up = lambda: shown9.append(("up", os.environ.get("XDG_ACTIVATION_TOKEN")))
    win.show_page = lambda p, **kw: shown9.append((p, os.environ.get("XDG_ACTIVATION_TOKEN")))
    A.on_message(ctx, "show  tok-2\n")
    A.on_message(ctx, "show logs tok-3\n")
    A.on_message(ctx, "show logs\n")
    win.bring_up, win.show_page = real_bu, real_sp
    os.environ.pop("XDG_ACTIVATION_TOKEN", None)
    t("the running app activates with the token", shown9 == [("up", "tok-2"), ("logs", "tok-3"), ("logs", "tok-3")],
      shown9)

    # 10. One instance: a locked decision, and connections read without blocking.
    srv10 = A.single_instance(None)
    t("the first launch listens", srv10 is not None and srv10.isListening())
    lk = A.instance_lock()
    t("the instance lock is released", lk.tryLock(0))
    lk.unlock()
    got10 = []
    A.serve(srv10, got10.append)
    t("a second launch finds it", A.single_instance("logs") is None)
    A.send_to_running("quit")
    wait_for(lambda: len(got10) == 2, 3000)
    t("each connection's line arrives", sorted(got10) == ["quit\n", "show logs\n"], got10)
    QTest.qWait(100)
    from PyQt6.QtNetwork import QLocalSocket
    t("and the connections are freed", not srv10.findChildren(QLocalSocket), srv10.findChildren(QLocalSocket))
    srv10.close()

    # 11. In-process reads: failures logged, given up after a few, stale ones ignored.
    s11 = StateStore(HaloCli())
    s11._timer.stop()
    reads = []
    s11.cli.read = lambda args, cb=None, err=None: reads.append((cb, err))

    def boom():
        raise RuntimeError("boom")

    real_debug = C.DEBUG
    C.DEBUG = True
    buf = io.StringIO()
    real_err = sys.stderr
    sys.stderr = buf
    try:
        for i in range(GS.CORE_MAX_FAILS):
            s11._pending["x"] = None
            s11._once("x", ["state"], s11.state_changed, "state", boom)
            wait_for(lambda i=i: len(reads) == i + 1, 5000)
    finally:
        sys.stderr = real_err
        C.DEBUG = real_debug
    t("a failed in-process read is logged with its traceback", "boom" in buf.getvalue(), buf.getvalue()[-300:])
    t("after %d failures only the command is used" % GS.CORE_MAX_FAILS, "x" in s11._no_core)
    s11._pending["x"] = None
    s11._once("x", ["state"], s11.state_changed, "state", boom)
    t("so the next read goes straight to the command", len(reads) == GS.CORE_MAX_FAILS + 1, len(reads))
    stale_err = reads[-1][1]
    s11._pending["x"] = None
    s11._once("x", ["state"], s11.state_changed, "state", boom)
    errs11 = []
    s11.error.connect(errs11.append)

    class Bad:
        rc = 1

        def error_text(self):
            return "stale"

    stale_err(Bad())
    t("a stale failure does not clear a newer read", s11._pending.get("x") and not errs11, (s11._pending, errs11))

    # 12. An error is shown once, however often it happens; all go to stderr.
    boxes = []
    real_box, real_hook = A.error_box, sys.excepthook
    A.error_box = boxes.append
    sys.stderr = io.StringIO()
    try:
        hook = A.install_excepthook()
        for _ in range(3):
            hook(ValueError, ValueError("same"), None)
        hook(KeyError, KeyError("other"), None)
        printed = sys.stderr.getvalue()
    finally:
        sys.stderr = real_err
        A.error_box, sys.excepthook = real_box, real_hook
    t("each distinct error opens one box", len(boxes) == 2, len(boxes))
    t("and every one is printed", printed.count("ValueError") == 3, printed.count("ValueError"))

    # 16. A refill keeps the selected record, even when sorting moves it.
    tb = W.table(["id", "n"])
    tb.setSortingEnabled(True)
    tb.sortByColumn(0, Qt.SortOrder.AscendingOrder)
    W.fill_table(tb, [[W.cell(k, k), W.cell(k)] for k in ("b", "a", "c")])
    tb.selectRow([W.row_key(tb, r) for r in range(3)].index("b"))
    W.fill_table(tb, [[W.cell(k, k), W.cell(k)] for k in ("c", "aa", "b", "a")])
    t("the selection follows the record", W.row_key(tb, tb.currentRow()) == "b",
      (tb.currentRow(), W.row_key(tb, tb.currentRow())))
    t("a sorting table still sorts", tb.isSortingEnabled() and
      [W.row_key(tb, r) for r in range(4)] == ["a", "aa", "b", "c"], [W.row_key(tb, r) for r in range(4)])
    W.fill_table(tb, [[W.cell(k, k), W.cell(k)] for k in ("c", "a")])
    t("a record that is gone is not replaced by another", tb.currentRow() == -1, tb.currentRow())

    # 17. The quants dialog closed before a slow Hub failure.
    caught = []
    real_read = ctx.cli.read
    ctx.cli.read = lambda args, cb=None, err=None: caught.append(err)
    dlg = D.QuantsDialog(ctx, "coder")
    ctx.cli.read = real_read
    sip.delete(dlg)
    try:
        caught[0](Bad())
        ok17 = True
    except Exception as e:
        ok17 = e
    t("a closed quants dialog ignores a late failure", ok17 is True, ok17)

    # --- review fixes ---
    # Declined, waiting or cancelled commands are not reported as failures.
    shown = []
    real_err = W.error
    W.error = lambda parent, title, text: shown.append(title)

    class J:
        title, rc, state, declined = "Apply settings", 75, "busy", False

        def error_text(self):
            return "halo is busy"

        @property
        def not_run(self):
            return self.declined or self.state in ("busy", "waiting", "cancelled")
    j = J()
    W.job_error(win, j)
    j.state = "cancelled"
    W.job_error(win, j)
    j.state, j.declined, j.rc = "failed", True, 3
    W.job_error(win, j)
    t("declined, busy or cancelled commands show no error", shown == [], shown)
    j.declined, j.rc = False, 1
    W.job_error(win, j)
    t("a real failure still does", shown == ["Apply settings"], shown)
    W.error = real_err
    from halo_gui.cli import Job as _Job
    jj = _Job(["config"], title="x")
    jj.state = "busy"
    t("a busy job counts as not run", jj.not_run)
    jj.state, jj.declined = "failed", True
    t("so does a declined one", jj.not_run)
    jj.declined = False
    t("a failed one does not", not jj.not_run)

    # The version cache: a read that started before an update does not store
    # the old version over the invalidation.
    from halo_gui import core as hcore
    hcore.invalidate_version()

    class V:
        calls = 0

        @staticmethod
        def version_json(_h):
            V.calls += 1
            hcore.invalidate_version()      # an update finishes while this reads
            return {"v": "old"}
    hcore.cached_version(None, V)
    t("a version read raced by an update is not cached", hcore._version is None)
    V.version_json = staticmethod(lambda _h: {"v": "new"})
    t("the next read caches", hcore.cached_version(None, V) == {"v": "new"} and hcore._version is not None)
    hcore.invalidate_version()

    # A forced state read replaces one already under way; the older answer is dropped.
    st_reads = []
    real_core_ok = hcore.core
    real_cli_read = store.cli.read
    hcore.core = lambda: None
    store.cli.read = lambda args, ok, bad: st_reads.append((ok, bad))
    store._pending["state"] = None
    seen_states = []
    store.state_changed.connect(seen_states.append)
    store.refresh()
    store.refresh()                       # under way: skipped
    store.refresh(force=True)             # forced: a second read
    t("a forced state read starts despite one under way", len(st_reads) == 2, len(st_reads))
    st_reads[0][0]({"lock": {"held": False}, "old": True})
    t("the older read's answer is dropped", seen_states == [], seen_states)
    st_reads[1][0]({"lock": {"held": True}})
    t("the forced read's answer counts", len(seen_states) == 1 and seen_states[0]["lock"]["held"])
    store.state_changed.disconnect(seen_states.append)
    hcore.core = real_core_ok
    store.cli.read = real_cli_read
    store._pending["state"] = None
    store.refresh()
    wait_for(lambda: store._pending.get("state") is None, 10000)

    # Logs: a filter change keeps your place when you scrolled up.
    win.show_page("logs")
    win.bring_up()
    logs.tabs.setCurrentIndex(0)          # the service journal
    logs.stop()
    logs.level.setCurrentIndex(0)
    logs.filter.setText("")
    logs.received.clear()
    for i in range(3000):
        logs.received.append({"ev": "data", "msg": "row %d" % i, "prio": 6})
    logs.redraw()
    bar = logs.view.verticalScrollBar()
    wait_for(lambda: bar.maximum() > 100, 3000)
    bar.setValue(bar.maximum() // 3)
    kept = bar.value()
    logs.filter.setText("row")
    QTest.qWait(400)
    t("a filter change keeps your place when scrolled up", bar.value() < bar.maximum() and bar.value() <= kept + 5,
      (bar.value(), kept, bar.maximum()))
    bar.setValue(bar.maximum())
    logs.filter.setText("ro")
    QTest.qWait(400)
    t("at the end it stays at the end", bar.value() == bar.maximum(), (bar.value(), bar.maximum()))
    logs.filter.setText("")
    logs.received.clear()

    # A confirming --yes goes before "--"; a note that reads "--yes" stays the note.
    from halo_gui.cli import split_yes
    t("trailing --yes becomes the global option", split_yes(["models", "clean", "--yes"]) == (True, ["models", "clean"]))
    t("a note reading --yes stays an argument",
      split_yes(["profile", "save", "p", "--note", "--yes"]) == (False, ["profile", "save", "p", "--note", "--yes"]))
    t("a note then the confirmation",
      split_yes(["profile", "save", "p", "--note", "--yes", "--yes"]) == (True, ["profile", "save", "p", "--note", "--yes"]))

    activity = win.pages["activity"]
    win.show_page("activity")
    QTest.qWait(300)
    t("activity lists the changes", activity.table.rowCount() >= 4, activity.table.rowCount())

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
    TH.apply(app, "native")

    print("halo gui checks for PyQt6 and qt6-svg")
    import contextlib
    import io
    import subprocess as _sp

    from halo import context as _context
    from halo import telemetry as _tel

    class _Exec(Exception):
        pass

    def _launch(missing):
        """Run cmd_gui with `missing` modules failing to import; returns
        (output, argv it would exec or None, exception)."""
        real_run, real_exec = _tel.subprocess.run, _tel.os.execve

        def fake_run(cmd, *a, **kw):
            if cmd[-1].startswith("import ") and any(m in cmd[-1] for m in missing):
                return _sp.CompletedProcess(cmd, 1)
            return real_run(cmd, *a, **kw)

        def fake_exec(path, argv, env):
            raise _Exec(argv)
        _tel.subprocess.run, _tel.os.execve = fake_run, fake_exec
        buf, argv, exc = io.StringIO(), None, None
        try:
            with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
                _tel.cmd_gui(_context.Halo({}), ["--page", "slots"])
        except _Exec as e:
            argv = e.args[0]
        except BaseException as e:      # the CLI's die()
            exc = e
        finally:
            _tel.subprocess.run, _tel.os.execve = real_run, real_exec
        return buf.getvalue(), argv, exc

    out_, argv_, exc_ = _launch(["PyQt6.QtSvg"])
    t("no qt6-svg: warns with the pacman line and still starts",
      "qt6-svg" in out_ and "pacman -S --needed qt6-svg" in out_ and argv_ and argv_[1:3] == ["-m", "halo_gui"],
      (out_, argv_, exc_))
    out_, argv_, exc_ = _launch(["PyQt6.QtWidgets"])
    t("no PyQt6: refuses with the pacman line", argv_ is None and exc_ is not None
      and "python-pyqt6 qt6-svg" in out_, (out_, exc_))

    t("no errors anywhere", not errors, "\n".join(errors))
except Exception:
    failed += 1
    print("  FAIL  test crashed:\n" + traceback.format_exc())
finally:
    fake.shutdown()
    if errors and failed:
        print("errors:\n" + "\n".join(errors))
    QTimer.singleShot(0, app.quit)
    shutil.rmtree(sb, ignore_errors=True)

print()
print("passed=%d failed=%d" % (passed, failed))
sys.exit(1 if failed else 0)
