"""Chat, Compare, Images and Video: the chat fixes.

Part of the GUI smoke test: run tests/test_gui_smoke.py, which imports the
check_*.py files in order. They share one app, window and sandbox, and later
ones build on what earlier ones did (slots added, settings saved, ctx.run
replaced by a recorder), so run the whole test, not a file on its own.
"""

from harness import *

chat = win.pages["chat"]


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
