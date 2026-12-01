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
  * the CLI runner: queue, lock, cancel, quit, state reads; window and tray
  * appearance: light, dark, system and native, icons, dialogs, rich text
  * halo gui's checks for PyQt6 and qt6-svg

The checks live in tests/gui: harness.py builds the sandbox, the fake router,
the app and its window; each check_*.py file covers one area. They run in
the order below, in one app, and later files build on what earlier ones did.
"""

import importlib
import os
import shutil
import sys
import traceback

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "gui"))

import harness as H

SECTIONS = [
    "check_basics",       # state, every page, CLI parity, clicks through the CLI
    "check_new_pages",    # each page's own features
    "check_chat",         # Chat, Compare, Images, Video
    "check_pages",        # page fixes from the reviews
    "check_core",         # the CLI runner, jobs, lock, state, window, tray
    "check_appearance",   # themes, icons, dialogs, rich text
    "check_launcher",     # halo gui's PyQt6 and qt6-svg checks
]

try:
    for name in SECTIONS:
        importlib.import_module(name)
    H.t("no errors anywhere", not H.errors, "\n".join(H.errors))
except Exception:
    H.failed += 1
    print("  FAIL  test crashed:\n" + traceback.format_exc())
finally:
    H.fake.shutdown()
    if H.errors and H.failed:
        print("errors:\n" + "\n".join(H.errors))
    H.QTimer.singleShot(0, H.app.quit)
    shutil.rmtree(H.sb, ignore_errors=True)

print()
print("passed=%d failed=%d" % (H.passed, H.failed))
sys.exit(1 if H.failed else 0)
