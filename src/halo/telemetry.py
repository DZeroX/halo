"""Watching the machine: telemetry, top, monitor, history, guard; and the
desktop app's entry point (gui). The readings come from halo-metrics."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import time

from . import jsonfmt, router
from . import slots as S
from .context import Halo
from .hubcmds import jq_round

MONITOR_SERVICE = "halo-monitor.service"


def require_metrics(h: Halo) -> None:
    if not os.access(h.metrics, os.X_OK):
        raise h.out.die("halo-metrics not found beside halo (%s). Re-run install.sh" % h.metrics)


def exec_metrics(h: Halo, *args: str) -> None:
    sys.stdout.flush()
    os.execv(h.metrics, [h.metrics, *args])


def metrics_sample(h: Halo) -> str:
    try:
        r = subprocess.run([h.metrics, "sample"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE)
        return r.stdout.decode("utf-8", "replace")
    except OSError:
        return ""


def telemetry_text(sample: str) -> str:
    try:
        d = jsonfmt.loads(sample)
    except ValueError:
        return ""
    t = jsonfmt.text

    def gib(v):
        return "?" if v is None else t(jsonfmt.num(jq_round(v / 1073741824 * 10) / 10)) + "G"

    def val(v, unit):
        return "?" if v is None else t(v) + unit

    gpu = d.get("gpu") or {}
    cpu = d.get("cpu") or {}
    power = d.get("power") or {}
    mem = d.get("mem") or {}
    load = d.get("load") if d.get("load") not in (None, False) else []
    fans = ", ".join("%s %s" % (t(f.get("name")), t(f.get("rpm"))) for f in d.get("fans") or []) or "-"
    ac = power.get("ac_online")
    acs = "on AC" if ac not in (None, False) else "on battery" if ac is False else "?"
    status = power.get("battery_status")
    prof = d.get("platform_profile")
    return "\n".join([
        "GPU     %s busy   %s   %s   %s" % (val(gpu.get("busy_pct"), "%"), val(gpu.get("power_w"), " W"),
                                         val(gpu.get("temp_c"), " C"), val(gpu.get("sclk_mhz"), " MHz")),
        "GTT     %s of %s used" % (gib(gpu.get("gtt_used")), gib(gpu.get("gtt_total"))),
        "CPU     %s   load %s" % (val(cpu.get("temp_c"), " C"), " ".join(t(x) for x in load)),
        "Fans    %s" % fans,
        "Power   %s  battery %s %s  profile %s" % (acs, val(power.get("battery_pct"), "%"),
                                                  t(status) if status not in (None, False) else "",
                                                  t(prof) if prof not in (None, False) else "?"),
        "Memory  %s available of %s" % (gib(mem.get("available")), gib(mem.get("total"))),
    ]) + "\n"


def cmd_telemetry(h: Halo, args: list[str]) -> None:
    o = h.out
    require_metrics(h)
    watch = ""
    a = args[0] if args else ""
    if a == "--watch":
        watch = args[1] if len(args) > 1 else "1"
    elif a.startswith("--watch="):
        watch = a[len("--watch="):]
    elif a:
        raise o.usage("usage: halo telemetry [--watch SECONDS]")
    if watch and not re.fullmatch(r"[0-9]+(\.[0-9]+)?", watch):
        raise o.usage("--watch takes seconds")
    if h.json:
        if watch:
            exec_metrics(h, "watch", "--interval", watch)
        exec_metrics(h, "sample")
    while True:
        o.write(telemetry_text(metrics_sample(h)))
        sys.stdout.flush()
        if not watch:
            break
        time.sleep(float(watch))
        o.blank()


def cmd_top(h: Halo, args: list[str]) -> None:
    o = h.out
    require_metrics(h)
    h.require_catalog()
    interval = args[0] if args else "2"
    if not re.fullmatch(r"[0-9]+", interval):
        raise o.usage("usage: halo top [seconds]")
    if not sys.stdout.isatty():
        raise o.die("halo top needs a terminal; use: halo telemetry --json")
    while True:
        running = router.get(h, "/running", 1)
        stats = router.get(h, "/api/metrics/stats", 1)
        o.write("\033[H\033[2J")
        o.write("%shalo top%s  %s  (every %ss, Ctrl-C to quit)\n\n" % (o.BOLD, o.RESET, time.strftime("%H:%M:%S"), interval))
        o.write(telemetry_text(metrics_sample(h)))
        o.blank()
        if running:
            o.line("%sLoaded%s" % (o.BOLD, o.RESET))
            try:
                rd = jsonfmt.loads(running)
                items = rd.get("running") or []
            except (ValueError, AttributeError):
                items = []
            for r in items:
                o.line("  %s  [%s]" % (jsonfmt.text(r.get("model")), jsonfmt.text(r.get("state"))))
            if not items:
                o.note("nothing loaded")
            if stats:
                try:
                    st = jsonfmt.loads(stats)
                    o.line("\nRequests %s   tokens in %s   out %s" % (jsonfmt.text(st.get("total_requests")),
                                                                      jsonfmt.text(st.get("total_input_tokens")),
                                                                      jsonfmt.text(st.get("total_output_tokens"))))
                except (ValueError, AttributeError):
                    pass
        else:
            o.note("router not running")
        sys.stdout.flush()
        time.sleep(int(interval))


def monitor_unit(h: Halo) -> str:
    return f"""[Unit]
Description=halo - telemetry recorder and guard

[Service]
Type=simple
# No --port: halo-metrics reads HALO_PORT from config.env on every check, so a
# later port change reaches the recorder and the guard without re-enabling.
ExecStart="{h.metrics}" record --interval 5 --db "{h.telemetry_db}" --guard
Restart=on-failure
RestartSec=10
Nice=10

[Install]
WantedBy=default.target
"""


def cmd_monitor(h: Halo, args: list[str]) -> None:
    from .service import systemctl
    o = h.out
    action = args[0] if args else "status"
    if action != "status":
        o.stream = True
    require_metrics(h)
    unit = os.path.join(h.unit_dir, MONITOR_SERVICE)
    if action == "enable":
        os.makedirs(h.unit_dir, exist_ok=True)
        with open(unit, "w") as fh:
            fh.write(monitor_unit(h))
        rc = systemctl("daemon-reload", quiet=False)
        if rc != 0:
            from .output import HaloExit
            raise HaloExit(rc)  # as bash under set -e: stop, with systemctl's own message
        if systemctl("enable", "--now", MONITOR_SERVICE, quiet=False) != 0:
            raise o.die("could not start %s" % MONITOR_SERVICE)
        o.ok("recording telemetry to %s" % h.telemetry_db)
        o.note("The guard acts only on HALO_GUARD_* settings (halo config --show).")
    elif action == "disable":
        if os.path.isfile(unit):
            subprocess.run(["systemctl", "--user", "disable", "--now", MONITOR_SERVICE], stdin=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL)
            o.ok("monitor stopped; recorded history is kept in %s" % h.telemetry_db)
        else:
            o.note("monitor is not installed")
    elif action == "status":
        installed = os.path.isfile(unit)
        active = systemctl("is-active", "--quiet", MONITOR_SERVICE) == 0
        size = os.path.getsize(h.telemetry_db) if os.path.isfile(h.telemetry_db) else 0
        if h.json:
            o.line(jsonfmt.pretty({"installed": installed, "active": active, "db": h.telemetry_db, "db_bytes": size}))
        else:
            if active:
                o.ok("monitor running")
            else:
                o.note("monitor not running (halo monitor enable)")
            o.note("history: %s (%s)" % (h.telemetry_db, S.human_gib(size)))
    else:
        raise o.usage("usage: halo monitor [enable|disable|status]")


def cmd_history(h: Halo, args: list[str]) -> None:
    o = h.out
    require_metrics(h)
    since, points = "3600", ""
    i = 0
    while i < len(args):
        a = args[i]
        if a in ("--since", "--points"):
            if i + 1 >= len(args):
                raise o.usage("%s needs a value" % a)
            i += 1
            if a == "--since":
                since = args[i]
            else:
                points = args[i]
        else:
            raise o.usage("usage: halo history [--since SECONDS] [--points N]")
        i += 1
    if not (re.fullmatch(r"[0-9]+", since) and re.fullmatch(r"[0-9]*", points)):
        raise o.usage("--since and --points take numbers")
    sys.stdout.flush()
    if h.json:
        subprocess.run([h.metrics, "history", "--since", since, "--points", points or "600", "--db", h.telemetry_db])
        return
    # A table for people: 12 rows unless --points asks for more or fewer.
    r = subprocess.run([h.metrics, "history", "--since", since, "--points", points or "12", "--db", h.telemetry_db],
                       stdout=subprocess.PIPE)
    try:
        d = jsonfmt.loads(r.stdout.decode("utf-8", "replace"))
    except ValueError:
        return
    rows = d.get("rows") or []
    if not rows:
        o.line("  nothing recorded yet. Start recording with: halo monitor enable")
        return
    o.line("  TIME   GPU%  POWER  GPU C  GTT     BATT")

    def fl(v):
        return int((v or 0) // 1)
    for row in rows:
        busy = str(fl(row[1]))[:4]
        batt = row[8] if row[8] not in (None, False) else "-"
        o.line("  %s  %s\t%dW\t%d\t%dG\t%s" % (time.strftime("%H:%M", time.localtime(row[0])), busy, fl(row[3]), fl(row[4]),
                                             int((row[2] or 0) / 1073741824 // 1), jsonfmt.text(batt)))


def cmd_guard(h: Halo, args: list[str]) -> None:
    o = h.out
    require_metrics(h)
    if args and args[0] == "--once":
        sys.stdout.flush()
        rc = subprocess.run([h.metrics, "guard", "--once", "--port", h.var("HALO_PORT")]).returncode
        return rc
    o.note("Running the guard in the foreground. 'halo monitor enable' runs it in the background.")
    exec_metrics(h, "guard", "--port", h.var("HALO_PORT"))


def cmd_gui(h: Halo, args: list[str]) -> None:
    o = h.out
    py = "/usr/bin/python3"
    if not os.access(py, os.X_OK):
        py = shutil.which("python3", path=h.environ.get("PATH")) or ""
    if not py:
        raise o.die("python3 not found")
    gui_dir = os.path.join(h.home_dir, "gui")
    if not os.path.isdir(os.path.join(gui_dir, "halo_gui")):
        raise o.die("GUI files not found at %s. Re-run install.sh" % gui_dir)
    # One probe for both: 1 without PyQt6, 10 without QtSvg (each start of
    # Python and Qt costs a fraction of a second).
    probe = ("import PyQt6.QtWidgets, sys, importlib.util\n"
             "sys.exit(0 if importlib.util.find_spec('PyQt6.QtSvg') else 10)")
    rc = subprocess.run([py, "-c", probe], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL).returncode
    if rc not in (0, 10):
        o.warn("PyQt6 is not installed. Install it yourself when you are ready:")
        o.write("\n    sudo pacman -S --needed python-pyqt6 qt6-svg\n\n")
        raise o.die("cannot start the GUI without PyQt6")
    # QtSvg is optional in Arch's python-pyqt6 (qt6-svg). halo's own look
    # draws its icons, check marks and arrows from SVG; without it the app
    # uses the desktop's style.
    if rc == 10:
        o.warn("qt6-svg is not installed, so the app uses the desktop's style. For halo's own look:")
        o.write("\n    sudo pacman -S --needed qt6-svg\n\n")
    env = dict(os.environ)
    env["HALO_BIN"] = h.self_path
    env["PYTHONPATH"] = gui_dir + (":" + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    sys.stdout.flush()
    os.execve(py, [py, "-m", "halo_gui", *args], env)
