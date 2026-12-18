#!/usr/bin/env python3
"""Hub commands, the lock probe, locked benchmarks, refresh's memory check and
the boot preload, in a sandbox. No network: the resolver is stubbed.

  python3 tests/test_guard_resolve.py

(halo-resolve and halo-metrics have their own suites: test_resolve.py and
test_metrics.py.)
"""

import contextlib
import fcntl
import io
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(REPO, "src"))
sys.dont_write_bytecode = True

sb = tempfile.mkdtemp(prefix="halo-test.")
ENV = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": os.path.join(sb, "home"),
       "XDG_CONFIG_HOME": os.path.join(sb, "cfg"), "XDG_DATA_HOME": os.path.join(sb, "data"),
       "HALO_GTT_GIB": "112", "HALO_THREADS": "16", "HALO_PORT": "1", "PYTHONDONTWRITEBYTECODE": "1"}
for d in ("home", "cfg/halo", "data/halo/models"):
    os.makedirs(os.path.join(sb, d), exist_ok=True)
shutil.copy(os.path.join(REPO, "models.json"), os.path.join(sb, "cfg", "halo", "models.json"))
# Nothing below may see the real config, data or Hub token.
for k in list(os.environ):
    if k.startswith(("HALO_", "XDG_", "HF_")):
        del os.environ[k]
os.environ.update(ENV)

from halo import hubcmds, views
from halo.cli import Terminated
from halo.context import Halo
from halo.output import HaloExit

passed = failed = 0


def t(name, got, want):
    global passed, failed
    if got == want:
        passed += 1
        print("  PASS  %s" % name)
    else:
        failed += 1
        print("  FAIL  %s: got %r, want %r" % (name, got, want))


class Tty(io.StringIO):
    def isatty(self):
        return True


def halo(json_mode=False):
    return Halo({"json": json_mode}, dict(ENV))


def capture(fn, *args, out_cls=io.StringIO):
    out, err = out_cls(), out_cls()
    rc = 0
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            fn(*args)
        except HaloExit as exc:
            rc = exc.code
    return rc, out.getvalue(), err.getvalue()


real_hubcall = hubcmds.hubcall
try:
    # 3. info rows from the resolver: "?" and garbage sizes do not crash.
    info = ("REPO\tx/y\nPARAMS\t7B\nCONTEXT\t4096\nQUANT\tQ4_K_M\t?\t?\nQUANT\tQ2_K\tlots\tno\n"
            "QUANT\tQ8_0\t1073741824\tyes\nFITS\tyes")
    doc = hubcmds.info_to_json(info)
    t("info_to_json: unknown size is None", doc["quants"][0], {"name": "Q4_K_M", "bytes": None, "fits": None})
    t("info_to_json: a non-numeric size does not raise", doc["quants"][1]["bytes"], None)
    t("info_to_json: a real size", doc["quants"][2], {"name": "Q8_0", "bytes": 1073741824, "fits": True})

    hubcmds.hubcall = lambda h, argv, env=None, merge=False: (0, info, "")
    rc, out, _ = capture(hubcmds.models_info, halo(), ["x/y"])
    t("models info shows an unknown size as ?", [ln.split()[:3] for ln in out.splitlines() if "Q4_K_M" in ln],
      [["Q4_K_M", "?", "size"]])
    rc, out, _ = capture(hubcmds.models_quants, halo(True), ["x/y"])
    q = json.loads(out)["quants"]
    t("models quants: no estimate for an unknown size, no crash", (rc, q[0]["bytes"], q[0]["est_ts"]), (0, None, None))

    # 3. The model card reaches a terminal without its escape sequences.
    card = "# Card\n\x1b]52;c;ZXZpbA==\x07Hi\x1b[2J\r\n\tcode\n\x9b31mred\n"
    hubcmds.hubcall = lambda h, argv, env=None, merge=False: (0, card, "")
    rc, out, _ = capture(hubcmds.models_readme, halo(), ["x/y"], out_cls=Tty)
    t("readme on a terminal: ESC, C1 and CR stripped; newline and tab kept", out,
      "# Card\n]52;c;ZXZpbA==Hi[2J\n\tcode\n31mred\n")
    rc, out, _ = capture(hubcmds.models_readme, halo(), ["x/y"])
    t("readme into a pipe: unchanged", out, card)

    # 7. Refresh warns when the text models together exceed GTT.
    import halo.plan as plan_mod
    real_plan = plan_mod.plan_doc
    plan_mod.plan_doc = lambda h, ctx, only=None: {"modes": {"text": 130 * 2 ** 30}, "gtt": 112 * 2 ** 30}
    rc, out, err = capture(hubcmds.warn_text_plan, halo())
    t("refresh warns about the text mode, pointing at halo plan",
      "130.0G of 112 GiB" in out + err and "halo plan" in out + err, True)
    plan_mod.plan_doc = lambda h, ctx, only=None: {"modes": {"text": 50 * 2 ** 30}, "gtt": 112 * 2 ** 30}
    rc, out, err = capture(hubcmds.warn_text_plan, halo())
    t("no warning when it fits", out + err, "")
    plan_mod.plan_doc = real_plan

    # 7. ... at the end of models refresh itself (resolver stubbed, nothing selected to resolve).
    calls = []
    hubcmds.hubcall = real_hubcall
    real_warn = hubcmds.warn_text_plan
    hubcmds.warn_text_plan = lambda h: calls.append("plan")
    import halo.swapconfig as swap_mod
    real_write = swap_mod.write_swap_config
    swap_mod.write_swap_config = lambda h: calls.append("config")
    os.makedirs(os.path.join(sb, "home", "bin"), exist_ok=True)
    h = halo()
    h.resolver = os.path.join(sb, "home", "bin", "halo-resolve")
    with open(h.resolver, "w") as fh:
        fh.write("#!/bin/sh\nexit 1\n")
    os.chmod(h.resolver, 0o755)
    capture(hubcmds.models_refresh, h, [])
    t("models refresh checks the plan after writing the config", calls[-2:], ["config", "plan"])
    hubcmds.warn_text_plan = real_warn
    swap_mod.write_swap_config = real_write

    # 10. The lock is "held" only while a process holds its flock.
    h = halo()
    t("no lock file: free", views.lock_json(h), {"held": False})
    with open(h.lock_file, "w") as fh:
        fh.write("%d\t1700000000\tmodels pull coder\n" % os.getpid())
    t("a record left behind (SIGKILL, pid reused) is not a holder", views.lock_json(h), {"held": False})
    fd = os.open(h.lock_file, os.O_RDWR)
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    t("a held flock is held", views.lock_json(h),
      {"held": True, "pid": os.getpid(), "since": 1700000000, "command": "models pull coder"})
    other = os.open(h.lock_file, os.O_RDWR)
    try:
        fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
        still = False
    except BlockingIOError:
        still = True
    os.close(other)
    t("the probe does not take or release the holder's lock", still, True)
    fcntl.flock(fd, fcntl.LOCK_UN)

    # 12. Benchmarks run under the lock: refused (exit 75) while another command holds it.
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    env = dict(ENV)
    for args in (["bench", "coder"], ["bench-ctx", "coder"], ["bench", "sweep", "coder"]):
        r = subprocess.run(["bash", os.path.join(REPO, "halo"), *args], env=env, stdin=subprocess.DEVNULL,
                           capture_output=True, text=True)
        t("halo %s waits its turn for the lock" % " ".join(args),
          (r.returncode, "another halo command is running" in r.stderr), (75, True))
    r = subprocess.run(["bash", os.path.join(REPO, "halo"), "bench", "history"], env=env,
                       stdin=subprocess.DEVNULL, capture_output=True, text=True)
    t("bench history needs no lock", r.returncode, 0)
    fcntl.flock(fd, fcntl.LOCK_UN)
    os.close(fd)
    r = subprocess.run(["bash", os.path.join(REPO, "halo"), "bench", "coder"], env=env, stdin=subprocess.DEVNULL,
                       capture_output=True, text=True)
    t("with the lock free, bench runs (and finds nothing downloaded)",
      (r.returncode, "nothing downloaded" in r.stderr), (1, True))

    # 4. Boot preload: a chat model whose KV cache the plan cannot size is not
    # proven to fit, so only the first process loads.
    from halo import swapconfig
    real_plan = plan_mod.plan_doc

    def fake_plan(kv):
        return lambda h, ctx, only=None: {
            "gtt": 112 * 2 ** 30, "modes": {"text": 10 * 2 ** 30},
            "keys": [{"key": "fast", "mode": "text", "kind": "chat", "kv": 1.0},
                     {"key": "heavy", "mode": "text", "kind": "chat", "kv": kv}]}

    real_kind = swapconfig.S.slot_kind
    swapconfig.S.slot_kind = lambda h, s: "chat"
    groups = {"fast": "fast", "heavy": "heavy"}
    slots = {"fast": ["fast"], "heavy": ["heavy"]}
    plan_mod.plan_doc = fake_plan(2.0)
    t("by default (HALO_PRELOAD unset) nothing preloads",
      swapconfig.preload_keys(halo(), ["fast", "heavy"], slots, groups), [])
    on = lambda: Halo({"json": False}, dict(ENV, HALO_PRELOAD="1"))
    t("both preload when every KV cache is known and fits",
      swapconfig.preload_keys(on(), ["fast", "heavy"], slots, groups), ["fast", "heavy"])
    plan_mod.plan_doc = fake_plan(None)
    t("an unknown KV cache: only the first preloads",
      swapconfig.preload_keys(on(), ["fast", "heavy"], slots, groups), ["fast"])
    plan_mod.plan_doc = real_plan
    swapconfig.S.slot_kind = real_kind

    # --- review fixes ---
    import builtins

    from halo import diskcmds as D
    from halo import files as F
    from halo import views as V
    lk = os.path.join(sb, "rv.lock")
    open(lk, "w").close()
    st = os.stat(lk)
    real_open = builtins.open

    def proc_locks(text):
        def fake(path, *a, **kw):
            if path == "/proc/locks":
                return io.StringIO(text)
            return real_open(path, *a, **kw)
        return fake
    mine = "%02x:%02x:%d" % (os.major(st.st_dev), os.minor(st.st_dev), st.st_ino)
    other = "ff:ee:%d" % st.st_ino
    builtins.open = proc_locks("1: FLOCK  ADVISORY  WRITE 999 %s 0 EOF\n" % mine)
    t("a lock on this file's device is held", V.lock_held(lk), True)
    builtins.open = proc_locks("1: FLOCK  ADVISORY  WRITE 999 %s 0 EOF\n" % other)
    t("the same inode on another device is checked, not trusted", V.lock_held(lk), False)
    builtins.open = proc_locks("")
    t("no line: free", V.lock_held(lk), False)
    builtins.open = real_open

    # atomic_write writes through a symlink.
    real_file = os.path.join(sb, "dotfiles-slots.conf")
    link = os.path.join(sb, "cfg", "halo", "link-slots.conf")
    with real_open(real_file, "w") as fh:
        fh.write("old\n")
    os.symlink(real_file, link)
    F.atomic_write(link, "new\n", mode=0o644)
    t("a symlinked file stays a link", os.path.islink(link), True)
    with real_open(real_file) as fh:
        t("and its target gets the new text", fh.read(), "new\n")

    # Only this model's partial downloads count toward what is present.
    tgt = os.path.join(sb, "slotdir")
    cache = os.path.join(tgt, ".cache", "huggingface", "download")
    os.makedirs(cache)
    # Older hf: <path>.<etag>.incomplete; current hf: <dir>/<sha1 key>.<etag>.<id>.incomplete.
    os.makedirs(os.path.join(cache, "Q8"))
    t("hf_partial_key matches huggingface_hub's own name",
      D.hf_partial_key("model.safetensors"), "xGOKKLRSlIhH692hSVvI1-gpoa8=")
    for name, size in (("mine-Q6.gguf.abc123.incomplete", 7), ("other-Q5.gguf.def456.incomplete", 1000),
                       (D.hf_partial_key("mine-Q6.gguf") + ".abc123.838c219c.incomplete", 20),
                       (os.path.join("Q8", D.hf_partial_key("mine-Q8.gguf") + ".abc123.incomplete"), 300),
                       (D.hf_partial_key("other-Q5.gguf") + ".def456.incomplete", 4000)):
        with real_open(os.path.join(cache, name), "wb") as fh:
            fh.truncate(size)
    real_rf, real_rp = D.S.resolved_files, D.S.resolved_parts
    D.S.resolved_files = lambda _h, _m: ["mine-Q6.gguf", "Q8/mine-Q8.gguf"]
    D.S.resolved_parts = lambda _h, _m: []
    t("partials do not count as present: no hf 2.0+ partial is resumed", D.bytes_present(halo(), "m", tgt), 0)
    t("partials are listed by file, not another quant's",
      sorted((f, len(ps)) for f, ps in D.partials(tgt, ["mine-Q6.gguf", "Q8/mine-Q8.gguf"]).items()),
      [("Q8/mine-Q8.gguf", 1), ("mine-Q6.gguf", 2)])
    with real_open(os.path.join(tgt, "mine-Q6.gguf"), "wb") as fh:
        fh.truncate(50)
    t("a finished file counts at its size", D.bytes_present(halo(), "m", tgt), 50)
    q6 = D.hf_partial_key("mine-Q6.gguf")
    t("hf 2.0+'s per-attempt partial is dead", D.dead_partial(os.path.join(cache, q6 + ".abc123.838c219c.incomplete"), "mine-Q6.gguf"), True)
    t("  an older hf's resumable one is not", D.dead_partial(os.path.join(cache, q6 + ".abc123.incomplete"), "mine-Q6.gguf"), False)
    t("  nor one named by path", D.dead_partial(os.path.join(cache, "mine-Q6.gguf.abc123.incomplete"), "mine-Q6.gguf"), False)
    t("  nor one with a non-hex id", D.dead_partial(os.path.join(cache, q6 + ".abc123.notanid!.incomplete"), "mine-Q6.gguf"), False)
    t("  any name is dead when hf 2.0+ runs", D.dead_partial(os.path.join(cache, q6 + ".abc123.incomplete"), "mine-Q6.gguf", True), True)
    live = os.path.join(cache, q6 + ".abc123.838c219c.incomplete")
    with real_open(live, "ab"):
        t("a partial a process holds open is kept (an hf may still be writing it)",
          D.drop_dead_partials(tgt, ["mine-Q6.gguf", "Q8/mine-Q8.gguf"], watch_s=0), 0)
    # One that changes while watched has a writer this host cannot see.
    def append_soon():
        time.sleep(0.3)
        with real_open(live, "ab") as fh:
            fh.write(b"\0")
    th = threading.Thread(target=append_soon)
    th.start()
    t("  so is one that changes while watched (a writer on another machine)",
      D.drop_dead_partials(tgt, ["mine-Q6.gguf", "Q8/mine-Q8.gguf"], watch_s=1), 0)
    th.join()
    with real_open(live, "r+b") as fh:
        fh.truncate(20)
    t("drop_dead_partials frees only the dead one", D.drop_dead_partials(tgt, ["mine-Q6.gguf", "Q8/mine-Q8.gguf"], watch_s=0.2), 20)
    t("  and keeps the resumable and another quant's",
      sorted(os.listdir(cache)), sorted(["Q8", "mine-Q6.gguf.abc123.incomplete", "other-Q5.gguf.def456.incomplete",
                                         D.hf_partial_key("other-Q5.gguf") + ".def456.incomplete"]))
    t("  and Q8's", os.listdir(os.path.join(cache, "Q8")), [D.hf_partial_key("mine-Q8.gguf") + ".abc123.incomplete"])
    t("with hf 2.0+ the older names go too, another quant's stays",
      D.drop_dead_partials(tgt, ["mine-Q6.gguf", "Q8/mine-Q8.gguf"], True, watch_s=0), 307)
    t("  leaving another quant's", sorted(x for x in os.listdir(cache) if x != "Q8"),
      sorted(["other-Q5.gguf.def456.incomplete", D.hf_partial_key("other-Q5.gguf") + ".def456.incomplete"]))
    # An hf that may resume: its largest resumable partial counts, a dead one not.
    q8 = os.path.join(cache, "Q8", D.hf_partial_key("mine-Q8.gguf"))
    for name, size in ((q8 + ".e1.incomplete", 40), (q8 + ".e1.0a1b2c3d.incomplete", 90)):
        with real_open(name, "wb") as fh:
            fh.truncate(size)
    t("with an hf that resumes, the resumable partial counts", D.bytes_present(halo(), "m", tgt, True), 90)
    t("  and without, it does not", D.bytes_present(halo(), "m", tgt), 50)
    # After a successful download a finished file's partials go, however new.
    with real_open(os.path.join(cache, q6 + ".e2.incomplete"), "wb") as fh:
        fh.truncate(5)
    t("before a download a finished file's fresh partial stays", D.drop_dead_partials(tgt, ["mine-Q6.gguf"]), 0)
    t("after one succeeded it goes", D.drop_dead_partials(tgt, ["mine-Q6.gguf"], succeeded=True, watch_s=0), 5)
    with real_open(q8 + ".e1.0a1b2c3d.incomplete", "ab"):
        t("  an open one stays, even after a success", D.drop_dead_partials(tgt, ["Q8/mine-Q8.gguf"], True, succeeded=True, watch_s=0), 40)
    t("  and goes once closed", D.drop_dead_partials(tgt, ["Q8/mine-Q8.gguf"], True, watch_s=0), 90)
    # Progress counts a partial that changes, even with a clock an hour off
    # (a network share's), and not a leftover that stays as it was.
    pd = os.path.join(sb, "progdir")
    pc = os.path.join(pd, ".cache", "huggingface", "download")
    os.makedirs(pc)
    old_p = os.path.join(pc, "a.gguf.x.incomplete")
    new_p = os.path.join(pc, "b.gguf.y.incomplete")
    for f, n in ((old_p, 7), (new_p, 0)):
        with real_open(f, "wb") as fh:
            fh.truncate(n)
        os.utime(f, (time.time() - 3600,) * 2)
    D.S.resolved_files = lambda _h, _m: ["a.gguf", "b.gguf"]
    stop = threading.Event()
    buf = io.StringIO()
    def grow():
        with real_open(new_p, "ab") as fh:
            fh.write(b"\0" * 300)
        os.utime(new_p, (time.time() - 3600,) * 2)
    with contextlib.redirect_stdout(buf):
        th = threading.Thread(target=D.progress_sampler, args=(halo(), "coder", "m", pd, 1000, stop))
        th.start()
        time.sleep(0.5)
        grow()
        time.sleep(2.2)
        stop.set()
        th.join()
    D.S.resolved_files = real_rf
    done = [json.loads(x)["done"] for x in buf.getvalue().splitlines()]
    t("progress counts a growing partial whatever its clock, not a leftover", done, [300])
    # How an interrupted hf_download stops hf: SIGINT unless a terminal's
    # Ctrl-C already reached it (halo leads the tty's foreground group).
    class FakeHf:
        def __init__(self, *_a, **_k):
            self.sent, self.calls, self.done = [], 0, False
            procs.append(self)
        def wait(self, timeout=None):
            self.calls += 1
            if self.calls == 1:
                raise FakeHf.exc()
            self.done = True
            return 0
        def poll(self):
            return 0 if self.done else None
        def send_signal(self, sig):
            self.sent.append(sig)
        def kill(self):
            self.sent.append("kill")
    real_popen, real_fg = D.subprocess.Popen, D.tty_foreground
    D.subprocess.Popen = FakeHf
    for name, interrupt, fg, want in (("Ctrl-C at the terminal: only wait", KeyboardInterrupt, True, []),
                                      ("SIGINT to halo alone: pass it on", KeyboardInterrupt, False, [signal.SIGINT]),
                                      ("SIGTERM: SIGINT to hf", Terminated, True, [signal.SIGINT])):
        procs = []
        FakeHf.exc = interrupt
        D.tty_foreground = lambda fg=fg: fg
        try:
            D.hf_download(halo(), "/x/hf", "r", ["f"], sb)
        except BaseException:
            pass
        t(name, procs[0].sent, want)
    D.subprocess.Popen, D.tty_foreground = real_popen, real_fg
    # Which hf runs: halo's own venv at 2.0+ is known; one from PATH is not (1.x appends).
    hh = halo()
    site = os.path.join(hh.data_dir, "venv", "lib", "python3.99", "site-packages")
    os.makedirs(os.path.join(hh.data_dir, "venv", "bin"), exist_ok=True)
    venv_hf = os.path.join(hh.data_dir, "venv", "bin", "hf")
    os.makedirs(os.path.join(site, "huggingface_hub-2.0.0.dist-info"))
    t("halo's own hf 2.0 never resumes", D.hf_unique_partials(hh, venv_hf), True)
    t("  an hf from PATH may", D.hf_unique_partials(hh, "hf"), False)
    os.rename(os.path.join(site, "huggingface_hub-2.0.0.dist-info"), os.path.join(site, "huggingface_hub-1.16.0.dist-info"))
    t("  nor does halo's own at 1.16", D.hf_unique_partials(hh, venv_hf), False)
    shutil.rmtree(os.path.join(hh.data_dir, "venv"))
    D.S.resolved_files, D.S.resolved_parts = real_rf, real_rp

    # A held lock whose record is not written yet names no pid 0 or 1970.
    real_holder = V.lock_holder
    V.lock_holder = lambda _h: (0, "", "")
    t("lock_json leaves unknown parts out", V.lock_json(halo()), {"held": True})
    V.lock_holder = real_holder
finally:
    hubcmds.hubcall = real_hubcall
    shutil.rmtree(sb, ignore_errors=True)

print()
print("passed=%d failed=%d" % (passed, failed))
sys.exit(1 if failed else 0)
