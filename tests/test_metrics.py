#!/usr/bin/env python3
"""Tests for halo-metrics against a fake sysfs tree. No real hardware is read.

  python3 tests/test_metrics.py
"""

import importlib.machinery
import importlib.util
import json
import os
import shutil
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)

root = tempfile.mkdtemp(prefix="halo-sysfs.")
os.environ["HALO_SYSFS_ROOT"] = root


def put(path, value):
    full = root + path
    os.makedirs(os.path.dirname(full), exist_ok=True)
    with open(full, "w") as fh:
        fh.write("%s\n" % value)


# An AMD card behind a connector entry that must be skipped, hwmons in an
# order that differs from the real machine, AC and a battery.
put("/sys/class/drm/card0-eDP-1/device/vendor", "0x1002")
put("/sys/class/drm/card1/device/vendor", "0x1002")
put("/sys/class/drm/card1/device/gpu_busy_percent", 42)
put("/sys/class/drm/card1/device/mem_info_gtt_used", 30 * 2 ** 30)
put("/sys/class/drm/card1/device/mem_info_gtt_total", 112 * 2 ** 30)
put("/sys/class/drm/card1/device/mem_info_vram_used", 1)
put("/sys/class/drm/card1/device/mem_info_vram_total", 2)
put("/sys/class/hwmon/hwmon0/name", "asus")
put("/sys/class/hwmon/hwmon0/fan1_input", 2400)
put("/sys/class/hwmon/hwmon0/fan1_label", "cpu_fan")
put("/sys/class/hwmon/hwmon1/name", "k10temp")
put("/sys/class/hwmon/hwmon1/temp1_input", 61250)
put("/sys/class/hwmon/hwmon7/name", "amdgpu")
put("/sys/class/hwmon/hwmon7/power1_input", 87500000)
put("/sys/class/hwmon/hwmon7/temp1_input", 74000)
put("/sys/class/hwmon/hwmon7/freq1_input", 2900000000)
put("/sys/class/power_supply/AC0/type", "Mains")
put("/sys/class/power_supply/AC0/online", 0)
put("/sys/class/power_supply/BAT0/type", "Battery")
put("/sys/class/power_supply/BAT0/capacity", 18)
put("/sys/class/power_supply/BAT0/status", "Discharging")
put("/sys/class/power_supply/BAT0/current_now", 2000000)
put("/sys/class/power_supply/BAT0/voltage_now", 15000000)
put("/sys/class/power_supply/hid-pen-battery/type", "Battery")
put("/sys/class/power_supply/hid-pen-battery/scope", "Device")
put("/sys/class/power_supply/hid-pen-battery/capacity", 100)
put("/sys/firmware/acpi/platform_profile", "balanced")
put("/proc/meminfo", "MemTotal:  131072000 kB\nMemAvailable: 65536000 kB\nSwapTotal: 0 kB\nSwapFree: 0 kB")
put("/proc/loadavg", "1.50 1.25 1.00 2/900 1234")

loader = importlib.machinery.SourceFileLoader("halo_metrics", os.path.join(REPO, "halo-metrics"))
spec = importlib.util.spec_from_loader("halo_metrics", loader)
hm = importlib.util.module_from_spec(spec)
loader.exec_module(hm)

passed = failed = 0


def t(name, got, want):
    global passed, failed
    if got == want:
        passed += 1
        print("  PASS  %s" % name)
    else:
        failed += 1
        print("  FAIL  %s: got %r, want %r" % (name, got, want))


try:
    s = hm.sample()
    g = s["gpu"]
    t("finds the card, not the connector", g["device"], "/sys/class/drm/card1/device")
    t("busy percent", g["busy_pct"], 42)
    t("gtt used", g["gtt_used"], 30 * 2 ** 30)
    t("power in watts from microwatts", g["power_w"], 87.5)
    t("temperature in C from millidegrees", g["temp_c"], 74.0)
    t("clock in MHz", g["sclk_mhz"], 2900.0)
    t("cpu temperature", s["cpu"]["temp_c"], 61.25)
    t("fan with its label", s["fans"], [{"name": "cpu_fan", "rpm": 2400}])
    t("on battery", s["power"]["ac_online"], False)
    t("system battery, not the pen", s["power"]["battery_pct"], 18)
    t("battery watts from current x voltage", s["power"]["battery_w"], 30.0)
    t("platform profile", s["platform_profile"], "balanced")
    t("memory", s["mem"]["available"], 65536000 * 1024)
    t("load", s["load"], [1.5, 1.25, 1.0])

    # Missing hardware degrades to None instead of failing.
    shutil.rmtree(root + "/sys/class/power_supply")
    shutil.rmtree(root + "/sys/class/hwmon/hwmon7")
    s2 = hm.sample()
    t("no battery is None", s2["power"]["battery_pct"], None)
    t("no amdgpu hwmon means no power", s2["gpu"].get("power_w"), None)

    # Recording and history.
    db_path = os.path.join(root, "t.sqlite")
    db = hm.open_db(db_path)
    for i in range(10):
        row = list(hm.row_of(s, {"total_requests": i, "total_input_tokens": 10 * i, "total_output_tokens": i}))
        row[0] = s["ts"] - 100 + i * 10
        db.execute("INSERT INTO samples VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", row)
    db.commit()
    import contextlib
    import io
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        hm.cmd_history(["--since", "3600", "--points", "5", "--db", db_path])
    h = json.loads(buf.getvalue())
    t("history averages into buckets", 0 < len(h["rows"]) <= 6, True)
    t("history columns", h["columns"][:3], ["ts", "gpu_busy", "gtt_used"])
    t("history keeps the request total", h["rows"][-1][h["columns"].index("requests")], 9)
    t("recording while samples are fresh", h["recording"], True)
    stale = hm.open_db(os.path.join(root, "stale.sqlite"))
    stale.execute("INSERT INTO samples (ts) VALUES (?)", (s["ts"] - 600,))
    stale.commit()
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        hm.cmd_history(["--db", os.path.join(root, "stale.sqlite")])
    t("not recording once the recorder stopped", json.loads(buf.getvalue())["recording"], False)
    old = s["ts"] - 40 * 86400
    db.execute("INSERT INTO samples (ts) VALUES (?)", (old,))
    db.commit()
    hm.thin(db, s["ts"])
    t("thinning drops rows older than 30 days",
      db.execute("SELECT COUNT(*) FROM samples WHERE ts = ?", (old,)).fetchone()[0], 0)

    # Guard decisions, with the router faked.
    os.environ["XDG_CONFIG_HOME"] = os.path.join(root, "cfg")
    os.makedirs(os.path.join(root, "cfg", "halo"))
    with open(os.path.join(root, "cfg", "halo", "config.env"), "w") as fh:
        fh.write("HALO_GUARD_TEMP_C=90\nHALO_GUARD_SUSTAIN_S=20\nHALO_GUARD_ON_BATTERY=unload-all\n"
                 "HALO_GUARD_BATTERY_PCT=20\n")
    guard = hm.Guard(1, notify=False)
    unloaded = []
    guard.running = lambda: ["coder"]
    guard.busy = lambda *a: False
    guard.unload = lambda models, why: unloaded.append((tuple(models), why)) or list(models)

    hot = {"ts": 1000.0, "gpu": {"temp_c": 95}, "power": {"ac_online": True}}
    guard.check(hot)
    t("heat must last the sustain window", unloaded, [])
    guard.check(dict(hot, ts=1021.0))
    t("sustained heat unloads", len(unloaded), 1)
    guard.check(dict(hot, ts=1040.0))
    t("acts once until it cools", len(unloaded), 1)
    guard.check({"ts": 1050.0, "gpu": {"temp_c": 86}, "power": {"ac_online": True}})
    guard.check(dict(hot, ts=1060.0))
    guard.check(dict(hot, ts=1070.0))
    t("4 degrees below is not cool enough to re-arm", len(unloaded), 1)
    guard.check({"ts": 1080.0, "gpu": {"temp_c": 80}, "power": {"ac_online": True}})
    guard.check(dict(hot, ts=1090.0))
    guard.check(dict(hot, ts=1111.0))
    t("re-arms after cooling 5 degrees", len(unloaded), 2)

    # A dip below the limit restarts the sustain window.
    g2 = hm.Guard(1, notify=False)
    calls = []
    g2.running = lambda: ["coder"]
    g2.busy = lambda *a: False
    g2.unload = lambda models, why: calls.append(models) or list(models)
    g2.check(dict(hot, ts=5000.0))
    g2.check({"ts": 5010.0, "gpu": {"temp_c": 88}, "power": {"ac_online": True}})
    g2.check(dict(hot, ts=5025.0))
    t("a dip restarts the sustain window", calls, [])
    # A refused unload is retried on the next check.
    g3 = hm.Guard(1, notify=False)
    tries = []
    g3.running = lambda: ["coder"]
    g3.busy = lambda *a: False
    g3.unload = lambda models, why: tries.append(1) or ([] if len(tries) == 1 else list(models))
    g3.check(dict(hot, ts=6000.0))
    g3.check(dict(hot, ts=6021.0))
    g3.check(dict(hot, ts=6026.0))
    t("a failed unload is retried", len(tries), 2)
    t("then it stops", (g3.check(dict(hot, ts=6031.0)), len(tries))[1], 2)
    # The router port follows config.env.
    with open(os.path.join(root, "cfg", "halo", "config.env"), "a") as fh:
        fh.write("HALO_PORT=8123\n")
    t("guard reads the port from config.env", hm.Guard(8080).port, 8123)

    # Profiles follow the power source, through `halo profile load`.
    stub = os.path.join(root, "halo-stub")
    log = os.path.join(root, "halo-calls")
    with open(stub, "w") as fh:
        fh.write("#!/bin/sh\necho \"$@\" >>%s\n" % log)
    os.chmod(stub, 0o755)
    os.environ["HALO_BIN"] = stub
    with open(os.path.join(root, "cfg", "halo", "config.env"), "a") as fh:
        fh.write("HALO_PROFILE_ON_AC=docked\nHALO_PROFILE_ON_BATTERY=battery\n")
    gp = hm.Guard(1, notify=False)
    gp.running_router = lambda: True
    t("first reading only records the state", gp.switch_profile({"power": {"ac_online": True}}, hm.halo_config()), None)
    t("same state does nothing", gp.switch_profile({"power": {"ac_online": True}}, hm.halo_config()), None)
    t("unplugging loads the battery profile", gp.switch_profile({"power": {"ac_online": False}}, hm.halo_config()),
      "battery")
    t("plugging in loads the docked profile", gp.switch_profile({"power": {"ac_online": True}}, hm.halo_config()),
      "docked")
    calls = open(log).read().splitlines()
    t("profile loaded, then the router restarted",
      calls, ["profile load battery --yes", "restart", "profile load docked --yes", "restart"])

    unloaded.clear()
    low = {"ts": 2000.0, "gpu": {"temp_c": 50}, "power": {"ac_online": False, "battery_pct": 15}}
    guard.busy = lambda *a: True
    guard.check(low)
    t("never unloads mid-request", unloaded, [])
    guard.busy = lambda *a: False
    guard.check(low)
    t("low battery unloads", unloaded[0][0], ("coder",))
    guard.check(low)
    t("battery acts once", len(unloaded), 1)
    guard.check({"ts": 2100.0, "gpu": {"temp_c": 50}, "power": {"ac_online": True, "battery_pct": 16}})
    guard.check(low)
    t("re-arms after AC returns", len(unloaded), 2)
    # --- review fixes -----------------------------------------------------------
    # busy(): asks each loaded llama-server for its slots.
    import http.server
    import threading
    state = {"processing": False}

    class FakeRouter(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            if self.path.startswith("/upstream/coder/slots"):
                body = json.dumps([{"id": 0, "is_processing": state["processing"]}]).encode()
                self.send_response(200)
            elif self.path.startswith("/upstream/"):
                body = b"not found"
                self.send_response(404)
            else:
                body = json.dumps({"running": [{"model": "coder", "state": "ready"}]}).encode()
                self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    srv = http.server.HTTPServer(("127.0.0.1", 0), FakeRouter)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    fport = srv.server_address[1]
    with open(os.path.join(root, "cfg", "halo", "config.env"), "w") as fh:
        fh.write("HALO_PORT='%d'  # quoted, with a comment\n" % fport)
    gb = hm.Guard(1, notify=False)
    t("config values are read like bash reads them", gb.port, fport)
    t("an idle model is not busy", gb.busy(["coder"]), False)
    state["processing"] = True
    t("a generating model is busy", gb.busy(["coder"]), True)
    state["processing"] = False
    t("a model without /slots (whisper, sd) does not block", gb.busy(["ears"]), False)
    # A halo image or video job keeps a marker fresh; sd-server cannot say it is busy.
    # It lives in halo's data directory: halo writes nothing outside $HOME.
    os.environ["XDG_DATA_HOME"] = os.path.join(root, "data")
    os.makedirs(os.path.join(root, "data", "halo", "busy"), exist_ok=True)
    marker = os.path.join(root, "data", "halo", "busy", "paint.123-456")
    open(marker, "w").close()
    t("an image job in progress is busy", gb.busy(["paint"]), True)
    os.utime(marker, (time.time() - 120, time.time() - 120))
    t("a stale marker (a crashed client) does not block", gb.busy(["paint"]), False)
    os.unlink(marker)
    # unload-heavy reads the heavy list halo writes into the router config.
    with open(os.path.join(root, "cfg", "halo", "llama-swap.yaml"), "w") as fh:
        fh.write('routing:\n  router:\n    use: matrix\n    settings:\n'
                 '      # heavy: "reason" "paint" "film"\n      matrix:\n        vars:\n          m1: "fast"\n')
    t("heavy models come from the router config", gb.heavy_models(), ["reason", "paint", "film"])
    srv.shutdown()
    t("a router that does not answer counts as busy", gb.busy(["coder"]), True)

    # Malformed settings fall back instead of crashing the recorder.
    with open(os.path.join(root, "cfg", "halo", "config.env"), "w") as fh:
        fh.write("HALO_GUARD_TEMP_C=90\nHALO_GUARD_SUSTAIN_S=30s\nHALO_GUARD_ON_BATTERY=unload-all\n"
                 "HALO_GUARD_BATTERY_PCT=20%\n")
    gm = hm.Guard(1, notify=False)
    gm.running = lambda: ["coder"]
    gm.busy = lambda *a: False
    gm.unload = lambda models, why: list(models)
    try:
        gm.check({"ts": 1.0, "gpu": {"temp_c": 50}, "power": {"ac_online": False, "battery_pct": 0}})
        t("malformed numbers do not crash the guard", True, True)
    except Exception as exc:
        t("malformed numbers do not crash the guard", repr(exc), None)

    # 0% battery is low, not "unknown".
    with open(os.path.join(root, "cfg", "halo", "config.env"), "w") as fh:
        fh.write("HALO_GUARD_ON_BATTERY=unload-all\nHALO_GUARD_BATTERY_PCT=20\n")
    g0 = hm.Guard(1, notify=False)
    g0.running = lambda: ["coder"]
    g0.busy = lambda *a: False
    gone = []
    g0.unload = lambda models, why: gone.extend(models) or list(models)
    g0.check({"ts": 1.0, "gpu": {}, "power": {"ac_online": False, "battery_pct": 0}})
    t("0% battery unloads", gone, ["coder"])

    # unload-heavy stays armed while no heavy model is loaded.
    with open(os.path.join(root, "cfg", "halo", "config.env"), "w") as fh:
        fh.write("HALO_GUARD_ON_BATTERY=unload-heavy\nHALO_GUARD_BATTERY_PCT=20\n")
    gh = hm.Guard(1, notify=False)
    loaded_now = ["fast"]
    gh.running = lambda: list(loaded_now)
    gh.busy = lambda *a: False
    gh.heavy_models = lambda: ["coder"]
    heavy_gone = []
    gh.unload = lambda models, why: heavy_gone.extend(models) or list(models)
    low = {"ts": 1.0, "gpu": {}, "power": {"ac_online": False, "battery_pct": 10}}
    gh.check(low)
    loaded_now.append("coder")
    gh.check(dict(low, ts=2.0))
    t("a heavy model loaded later is still unloaded", heavy_gone, ["coder"])

    # Cooling down while nothing is loaded still re-arms the heat guard.
    with open(os.path.join(root, "cfg", "halo", "config.env"), "w") as fh:
        fh.write("HALO_GUARD_TEMP_C=90\nHALO_GUARD_SUSTAIN_S=10\n")
    gc = hm.Guard(1, notify=False)
    now = {"loaded": ["coder"]}
    gc.running = lambda: list(now["loaded"])
    gc.busy = lambda *a: False
    hits = []
    gc.unload = lambda models, why: hits.append(1) or list(models)
    gc.check({"ts": 0.0, "gpu": {"temp_c": 96}, "power": {}})
    gc.check({"ts": 11.0, "gpu": {"temp_c": 96}, "power": {}})
    now["loaded"] = []
    gc.check({"ts": 20.0, "gpu": {"temp_c": 40}, "power": {}})
    now["loaded"] = ["coder"]
    gc.check({"ts": 30.0, "gpu": {"temp_c": 96}, "power": {}})
    gc.check({"ts": 41.0, "gpu": {"temp_c": 96}, "power": {}})
    t("re-armed by a cool-down with nothing loaded", len(hits), 2)

    # guard --once acts on what is true now.
    go = hm.Guard(1, notify=False, once=True)
    go.running = lambda: ["coder"]
    go.busy = lambda *a: False
    go.unload = lambda models, why: list(models)
    t("--once needs no sustain window", go.check({"ts": 5.0, "gpu": {"temp_c": 99}, "power": {}}), ["coder"])

    # Profile switching waits for an idle router and retries a failed load.
    with open(os.path.join(root, "cfg", "halo", "config.env"), "w") as fh:
        fh.write("HALO_PROFILE_ON_BATTERY=battery\n")
    calls2 = os.path.join(root, "halo-calls2")
    stub2 = os.path.join(root, "halo-stub2")
    with open(stub2, "w") as fh:
        fh.write("#!/bin/sh\necho \"$@\" >>%s\n[ -f %s/fail ] && exit 75\nexit 0\n" % (calls2, root))
    os.chmod(stub2, 0o755)
    os.environ["HALO_BIN"] = stub2
    gp2 = hm.Guard(1, notify=False)
    gp2.running_router = lambda: True
    busy_now = {"v": True}
    gp2.busy = lambda *a: busy_now["v"]
    gp2.switch_profile({"power": {"ac_online": True}}, hm.halo_config())
    gp2.switch_profile({"power": {"ac_online": False}}, hm.halo_config())
    t("no profile switch while a model answers", os.path.exists(calls2), False)
    busy_now["v"] = False
    open(os.path.join(root, "fail"), "w").close()
    gp2.switch_profile({"power": {"ac_online": False}}, hm.halo_config())
    os.remove(os.path.join(root, "fail"))
    t("a failed load is retried", gp2.switch_profile({"power": {"ac_online": False}}, hm.halo_config()), "battery")
    t("load then restart", open(calls2).read().splitlines()[-2:], ["profile load battery --yes", "restart"])

    # The recorder accepts a database path without a directory.
    cwd = os.getcwd()
    os.chdir(root)
    try:
        hm.open_db("bare.sqlite").close()
        t("record --db without a directory", os.path.exists(os.path.join(root, "bare.sqlite")), True)
    finally:
        os.chdir(cwd)

    # --- review fixes (2026-11-30) ----------------------------------------------
    # 1. The guard runs before, and apart from, storing the reading.
    class Stop(Exception):
        pass

    checked = []

    class FakeGuard:
        def __init__(self, port):
            pass

        def check(self, s):
            checked.append(s["ts"])

    blocker = os.path.join(root, "not-a-dir")
    open(blocker, "w").close()
    real_guard, real_sleep = hm.Guard, hm.time.sleep
    hm.Guard = FakeGuard
    hm.time.sleep = lambda s: (_ for _ in ()).throw(Stop())
    import contextlib as _cl
    import io as _io
    err = _io.StringIO()
    try:
        with _cl.redirect_stderr(err):
            hm.cmd_record(["--guard", "--db", os.path.join(blocker, "t.sqlite")])
    except Stop:
        pass
    except SystemExit as exc:
        t("record survives a database it cannot open", "exit %s" % exc.code, "no exit")
    finally:
        hm.Guard, hm.time.sleep = real_guard, real_sleep
    t("guard runs although the database cannot be opened", len(checked), 1)
    t("the database error is logged", "record:" in err.getvalue(), True)

    rec = hm.Recorder(os.path.join(blocker, "t.sqlite"))
    with _cl.redirect_stderr(_io.StringIO()) as e1:
        rec.store(s, None)
        rec.store(s, None)
    t("a lasting failure is logged once", e1.getvalue().count("record:"), 1)
    os.remove(blocker)
    os.makedirs(blocker)
    with _cl.redirect_stderr(_io.StringIO()):
        t("the database is opened once it can be", rec.store(dict(s, ts=s["ts"] + 1), None), True)

    class FlakyDb:
        """A connection whose commit fails, like a full disk or a long lock."""
        def __init__(self, db):
            self.db, self.rolled_back = db, 0

        def execute(self, *a):
            return self.db.execute(*a)

        def commit(self):
            raise hm.sqlite3.OperationalError("database or disk is full")

        def rollback(self):
            self.rolled_back += 1
            self.db.rollback()

    flaky = FlakyDb(rec.db)
    rec.db = flaky
    with _cl.redirect_stderr(_io.StringIO()):
        t("a failed write is reported, not raised", rec.store(dict(s, ts=s["ts"] + 2), None), False)
    t("a failed write is rolled back", flaky.rolled_back, 1)
    t("the uncommitted row is gone", flaky.db.execute("SELECT COUNT(*) FROM samples WHERE ts = ?",
                                                    (s["ts"] + 2,)).fetchone()[0], 0)

    # 2. Heat stops waiting for a busy GPU: after FORCE_AFTER_S more seconds,
    # or at once past the sustain window when FORCE_MARGIN_C over the limit.
    with open(os.path.join(root, "cfg", "halo", "config.env"), "w") as fh:
        fh.write("HALO_GUARD_TEMP_C=90\nHALO_GUARD_SUSTAIN_S=30\n")
    gf = hm.Guard(1, notify=False)
    gf.running = lambda: ["coder"]
    gf.busy = lambda *a: True
    forced = []
    gf.unload = lambda models, why: forced.append(why) or list(models)
    warm = {"gpu": {"temp_c": 92}, "power": {}}
    gf.check(dict(warm, ts=0.0))
    gf.check(dict(warm, ts=31.0))
    gf.check(dict(warm, ts=100.0))
    t("busy holds the unload inside the grace period", forced, [])
    gf.check(dict(warm, ts=30.0 + hm.FORCE_AFTER_S))
    t("busy no longer holds it after FORCE_AFTER_S", len(forced), 1)
    t("and the notice says why", "too hot to wait" in forced[0], True)
    gf2 = hm.Guard(1, notify=False)
    gf2.running = lambda: ["coder"]
    gf2.busy = lambda *a: True
    forced2 = []
    gf2.unload = lambda models, why: forced2.append(why) or list(models)
    gf2.check({"ts": 0.0, "gpu": {"temp_c": 95}, "power": {}})
    t("far over the limit still waits out the sustain window", forced2, [])
    gf2.check({"ts": 30.0, "gpu": {"temp_c": 95}, "power": {}})
    t("5 C over the limit unloads although busy", len(forced2), 1)

    # 2. A malformed limit or an unreadable temperature is reported, once.
    with open(os.path.join(root, "cfg", "halo", "config.env"), "w") as fh:
        fh.write("HALO_GUARD_TEMP_C=90C\n")
    gw = hm.Guard(1, notify=False)
    gw.running = lambda: []
    with _cl.redirect_stderr(_io.StringIO()) as e2:
        gw.check({"ts": 1.0, "gpu": {"temp_c": 50}, "power": {}})
        gw.check({"ts": 2.0, "gpu": {"temp_c": 50}, "power": {}})
    t("a malformed limit is a problem", gw.problems, ["HALO_GUARD_TEMP_C=90C is not a number; using off"])
    t("and is logged once", e2.getvalue().count("HALO_GUARD_TEMP_C=90C"), 1)
    with open(os.path.join(root, "cfg", "halo", "config.env"), "w") as fh:
        fh.write("HALO_GUARD_TEMP_C=90\n")
    with _cl.redirect_stderr(_io.StringIO()) as e3:
        gw.check({"ts": 3.0, "gpu": {}, "power": {}})
    t("an unreadable temperature with a limit set is logged", "cannot be read" in e3.getvalue(), True)
    # guard --once lists them in its JSON (the fake tree lost its amdgpu hwmon above).
    with open(os.path.join(root, "cfg", "halo", "config.env"), "w") as fh:
        fh.write("HALO_GUARD_TEMP_C=90C\nHALO_PORT=1\n")
    buf = _io.StringIO()
    with _cl.redirect_stdout(buf), _cl.redirect_stderr(_io.StringIO()) as e4:
        hm.cmd_guard(["--once", "--port", "1"])
    once = json.loads(buf.getvalue())
    t("guard --once lists the warnings", once.get("warnings"), ["HALO_GUARD_TEMP_C=90C is not a number; using off"])
    t("guard --once does not repeat them on stderr", e4.getvalue(), "")
    with open(os.path.join(root, "cfg", "halo", "config.env"), "w") as fh:
        fh.write("HALO_PORT=1\n")
    buf = _io.StringIO()
    with _cl.redirect_stdout(buf):
        hm.cmd_guard(["--once", "--port", "1"])
    t("no warnings key when all is well", json.loads(buf.getvalue()), {"acted": []})

    # 8. A router restart refused after a profile switch is retried.
    with open(os.path.join(root, "cfg", "halo", "config.env"), "w") as fh:
        fh.write("HALO_PROFILE_ON_BATTERY=battery\n")
    calls3 = os.path.join(root, "halo-calls3")
    stub3 = os.path.join(root, "halo-stub3")
    with open(stub3, "w") as fh:
        fh.write("#!/bin/sh\necho \"$@\" >>%s\n[ \"$1\" = restart ] && [ -f %s/busy ] && exit 75\nexit 0\n"
                 % (calls3, root))
    os.chmod(stub3, 0o755)
    os.environ["HALO_BIN"] = stub3
    open(os.path.join(root, "busy"), "w").close()
    gr = hm.Guard(1, notify=False)
    gr.running_router = lambda: True
    gr.busy = lambda *a: False
    with _cl.redirect_stdout(_io.StringIO()) as o5:
        gr.switch_profile({"power": {"ac_online": True}}, hm.halo_config())
        r1 = gr.switch_profile({"power": {"ac_online": False}}, hm.halo_config())
    t("a refused restart is not reported as done", (r1, '"ok": false' in o5.getvalue()), (None, True))
    t("and is owed", gr.pending_restart is not None, True)
    with _cl.redirect_stdout(_io.StringIO()):
        gr.switch_profile({"power": {"ac_online": False}}, hm.halo_config())
    t("still owed while refused", gr.pending_restart is not None, True)
    os.remove(os.path.join(root, "busy"))
    with _cl.redirect_stdout(_io.StringIO()) as o6:
        gr.switch_profile({"power": {"ac_online": False}}, hm.halo_config())
    t("retried until it happens", (gr.pending_restart, '"ok": true' in o6.getvalue()), (None, True))
    t("the profile is loaded once, the restart retried",
      open(calls3).read().splitlines(), ["profile load battery --yes", "restart", "restart", "restart"])

    # 11. Temperature and power from the GPU's own hwmon, not the first amdgpu
    # one by name (hwmon10 sorts before hwmon2).
    put("/sys/class/hwmon/hwmon10/name", "amdgpu")
    put("/sys/class/hwmon/hwmon10/temp1_input", 99000)
    put("/sys/class/drm/card1/device/hwmon/hwmon2/name", "amdgpu")
    put("/sys/class/drm/card1/device/hwmon/hwmon2/temp1_input", 55000)
    put("/sys/class/drm/card1/device/hwmon/hwmon2/power1_input", 20000000)
    s11 = hm.sample()
    t("GPU temperature from its own hwmon", s11["gpu"]["temp_c"], 55.0)
    t("GPU power from its own hwmon", s11["gpu"]["power_w"], 20.0)

    # The router gets the first API key, as halo sends it.
    with open(os.path.join(root, "cfg", "halo", "apikeys.env"), "w") as fh:
        fh.write("# keys\nHALO_KEY_laptop=sk-first\nHALO_KEY_phone=sk-second\n")
    t("the first API key", hm.api_key(), "sk-first")

    # config.env is read by the same rules as halo's envfile.py.
    sys.path.insert(0, os.path.join(REPO, "src"))
    from halo import envfile
    t("config.env line pattern matches envfile's", hm.ENV_ASSIGN.pattern, envfile.ASSIGN.pattern)
    for raw in ['a b', '"a b" # x', "'a b'", 'x\\ y', '"q\\"x"', 'v # c', '', "'open", 'a"b c"d', '1\t# tab']:
        t("config.env value %r reads as halo reads it" % raw, hm.parse_env_value(raw), envfile._value(raw))
finally:
    shutil.rmtree(root, ignore_errors=True)

print()
print("passed=%d failed=%d" % (passed, failed))
sys.exit(1 if failed else 0)
