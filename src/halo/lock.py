"""Serialise commands that change things.

Two concurrent pulls into one directory, or a refresh racing a pull, would
interleave writes to resolved.json and could leave a half-downloaded model
for llama-server to load. The lock is ~/.config/halo/.halo.lock (flock).
The holder writes "pid<TAB>epoch<TAB>command" into it so `halo state` and the desktop app can say who is busy.

Re-entrant across processes: a locked command exports HALO_LOCK_HELD=1, and
the halo commands it runs as sub-steps run under the lock it already holds.
HALO_LOCK_WAIT=<seconds> waits instead of failing at once (exit 75).
"""

from __future__ import annotations

import fcntl
import os
import time

from .context import Halo


class Lock:
    def __init__(self) -> None:
        self.fd: int | None = None
        self.owner = False

    def acquire(self, h: Halo) -> None:
        if os.environ.get("HALO_LOCK_HELD") == "1" or self.fd is not None:
            return
        os.makedirs(h.config_dir, exist_ok=True)
        # O_RDWR without O_TRUNC: a failed attempt must not erase the record of
        # the command that does hold it. Python's descriptors are not inherited
        # by children, so a download that outlives halo cannot keep the lock.
        fd = os.open(h.lock_file, os.O_RDWR | os.O_CREAT, 0o644)
        wait = h.environ.get("HALO_LOCK_WAIT", "")
        got = False
        deadline = None
        if wait:
            try:
                deadline = time.monotonic() + float(wait)
            except ValueError:
                deadline = time.monotonic()
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                got = True
                break
            except BlockingIOError:
                if deadline is None or time.monotonic() >= deadline:
                    break
                time.sleep(0.1)
        if not got:
            os.close(fd)
            from .views import lock_holder
            holder = lock_holder(h)
            text = ""
            if holder:
                pid, epoch, cmd = holder
                bits = []
                if cmd:
                    bits.append("halo %s" % cmd)
                if pid:
                    bits.append("pid %s" % pid)
                try:
                    if epoch and int(epoch) > 0:
                        bits.append("since %s" % time.strftime("%H:%M:%S", time.localtime(int(epoch))))
                except (ValueError, OverflowError):
                    pass
                text = " (%s)" % ", ".join(bits) if bits else ""
            raise h.out.die("another halo command is running%s" % text, 75)
        os.ftruncate(fd, 0)
        os.write(fd, ("%d\t%d\t%s\n" % (os.getpid(), int(time.time()), h.argv_text or "?")).encode())
        self.fd = fd
        self.owner = True
        os.environ["HALO_LOCK_HELD"] = "1"
        # Settings were read before the lock: another command may have changed
        # slots.conf, config.env or the catalog while this one waited
        # (HALO_LOCK_WAIT). Read them again so saving cannot undo its changes.
        h.reload_vars()

    def release(self) -> None:
        if self.fd is None:
            return
        if self.owner:
            try:
                os.ftruncate(self.fd, 0)
            except OSError:
                pass
        os.close(self.fd)
        self.fd = None
        self.owner = False


LOCK = Lock()


def with_lock(h: Halo, fn, *args):
    LOCK.acquire(h)
    return fn(*args)
