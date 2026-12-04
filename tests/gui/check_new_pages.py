"""Slots, Chat, Catalog, Integrations, Access, Profiles and the other pages.

Part of the GUI smoke test: run tests/test_gui_smoke.py, which imports the
check_*.py files in order. They share one app, window and sandbox, and later
ones build on what earlier ones did (slots added, settings saved, ctx.run
replaced by a recorder), so run the whole test, not a file on its own.
"""

from harness import *

slots_page = win.pages["slots"]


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
# The page must know it is on lan now (its read is asynchronous), or
# choosing local again looks like no change; a slow machine shows the race.
wait_for(lambda: access.current_mode() == "lan", 10000)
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
