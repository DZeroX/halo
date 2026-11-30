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
        m = re.fullmatch(r"/upstream/[^/]+/sdcpp/v1/jobs/(job[0-9]+)", self.path)
        if m:
            kind, body = gen_jobs[m.group(1)]
            png = ("iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAIAAAD91JpzAAAAFklEQVR4nGP8z8DAwMDAxMDAwMDAAAANHQEDasKb6QAAAABJRU5ErkJggg==")
            if kind == "vid_gen":
                result = {"output_format": body.get("output_format"), "b64_json": "QVZJ"}
            else:
                result = {"output_format": "png",
                          "images": [{"b64_json": png}] * int(body.get("batch_count") or 1)}
            self._json({"id": m.group(1), "status": "completed", "result": result,
                        "progress": {"stage": "done", "elapsed_ms": 1200}})
        elif self.path.startswith("/running"):
            self._json({"running": [{"model": k, "state": "ready"} for k in gen_loaded]})
        elif self.path.startswith("/api/metrics/stats"):
            self._json({"total_requests": len(seen_requests)})
        else:
            self._json({"data": []})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        seen_requests.append({"path": self.path, "body": body, "auth": self.headers.get("Authorization")})
        m = re.fullmatch(r"/upstream/([^/]+)/sdcpp/v1/(img_gen|vid_gen)", self.path)
        if m:
            gen_loaded[:] = [m.group(1)]
            m = re.fullmatch(r"/upstream/[^/]+/sdcpp/v1/(img_gen|vid_gen)", self.path)
            jid = "job%d" % (len(gen_jobs) + 1)
            gen_jobs[jid] = (m.group(1), body)
            self._json({"id": jid, "status": "queued"})
            return
        if self.path.startswith("/v1/images/generations"):
            # A real 2x2 PNG, as many times as asked for.
            png = ("iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAIAAAD91JpzAAAAFklEQVR4nGP8z8DAwMDAxMDAwMDAAAANHQEDasKb6QAAAABJRU5ErkJggg==")
            self._json({"data": [{"b64_json": png}] * int(body.get("n") or 1)})
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        chunks = [{"choices": [{"delta": {"reasoning_content": "Let me think."}}]},
                  {"choices": [{"delta": {"content": "Hello "}}]},
                  {"choices": [{"delta": {"content": "from **%s**." % body.get("model")}}]},
                  {"choices": [], "usage": {"prompt_tokens": 7, "completion_tokens": 4},
                   "timings": {"predicted_per_second": 42.5, "prompt_per_second": 300}}]
        for c in chunks:
            self.wfile.write(b"data: " + json.dumps(c).encode() + b"\n\n")
            self.wfile.flush()
        self.wfile.write(b"data: [DONE]\n\n")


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
    t("destination shown", "~/.config/fish/conf.d/halo.fish" in integ.dest.text(), integ.dest.text())
    t("steps shown", "fish loads" in integ.steps.text(), integ.steps.text()[:80])
    t("apply says what it will do", integ.apply_btn.text() == "Create ~/.config/fish/conf.d/halo.fish",
      integ.apply_btn.text())
    infos = []
    W.info = lambda parent, title, text: infos.append(text)
    integ.apply()
    idle(ctx)
    fish = os.path.join(sb, "home", ".config", "fish", "conf.d", "halo.fish")
    t("apply writes the file", os.path.isfile(fish) and "OPENAI_BASE_URL" in open(fish).read())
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
    wait_for(lambda: len(access.keys) == 1)
    t("key listed", len(access.keys) == 1, access.keys)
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
    t("profile diff shown", wait_for(lambda: prof.diff.toPlainText() != "", 5000))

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
    import signal as _signal
    import time as _time

    from PyQt6 import sip
    from PyQt6.QtCore import QObject, Qt, pyqtSignal
    from PyQt6.QtGui import QExposeEvent, QRegion

    from halo_gui import cli as C
    from halo_gui import core as GC
    from halo_gui import dialogs as D
    from halo_gui import state as GS
    from halo_gui.cli import Job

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
            self.state, self.refreshed = {"lock": {"held": True}}, 0

        def refresh(self):
            self.refreshed += 1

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
            wait_for(lambda: len(reads) == i + 1, 5000)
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
    except Exception as e:  # noqa: BLE001
        ok17 = e
    t("a closed quants dialog ignores a late failure", ok17 is True, ok17)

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
