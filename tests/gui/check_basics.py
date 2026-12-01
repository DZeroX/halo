"""State loads, every page shows, parity with the CLI, clicks go through the CLI.

Part of the GUI smoke test: run tests/test_gui_smoke.py, which imports the
check_*.py files in order. They share one app, window and sandbox, and later
ones build on what earlier ones did (slots added, settings saved, ctx.run
replaced by a recorder), so run the whole test, not a file on its own.
"""

from harness import *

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
