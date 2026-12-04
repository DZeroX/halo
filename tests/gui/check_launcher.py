"""halo gui's checks for PyQt6 and qt6-svg before it starts the app.

Part of the GUI smoke test: run tests/test_gui_smoke.py, which imports the
check_*.py files in order. They share one app, window and sandbox, and later
ones build on what earlier ones did (slots added, settings saved, ctx.run
replaced by a recorder), so run the whole test, not a file on its own.
"""

from harness import *

print("halo gui checks for PyQt6 and qt6-svg")
import contextlib
import io
import subprocess as _sp

from halo import context as _context
from halo import telemetry as _tel
from halo.output import HaloExit


class _Exec(Exception):
    pass

def _launch(missing):
    """Run cmd_gui with `missing` modules failing to import; returns
    (output, argv it would exec or None, the CLI's exit or None). Only the
    telemetry module's own `subprocess` and `os` names are replaced, so the
    app's background work keeps the real ones."""
    real_sub, real_os = _tel.subprocess, _tel.os

    class Sub:
        DEVNULL = _sp.DEVNULL
        CompletedProcess = _sp.CompletedProcess

        @staticmethod
        def run(cmd, *a, **kw):
            # The launcher's probe: 1 without PyQt6, 10 without QtSvg.
            if cmd[-1].startswith("import PyQt6.QtWidgets"):
                if "PyQt6.QtWidgets" in missing:
                    return _sp.CompletedProcess(cmd, 1)
                return _sp.CompletedProcess(cmd, 10 if "PyQt6.QtSvg" in missing else 0)
            return real_sub.run(cmd, *a, **kw)

    class Os:
        def __getattr__(self, name):
            return getattr(real_os, name)

        @staticmethod
        def execve(path, argv, env):
            raise _Exec(argv)

    _tel.subprocess, _tel.os = Sub, Os()
    buf, argv, exc = io.StringIO(), None, None
    try:
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            _tel.cmd_gui(_context.Halo({}), ["--page", "slots"])
    except _Exec as e:
        argv = e.args[0]
    except HaloExit as e:           # the CLI's die()
        exc = e
    finally:
        _tel.subprocess, _tel.os = real_sub, real_os
    return buf.getvalue(), argv, exc

out_, argv_, exc_ = _launch(["PyQt6.QtSvg"])
t("no qt6-svg: warns with the pacman line and still starts",
  "qt6-svg" in out_ and "pacman -S --needed qt6-svg" in out_ and argv_ and argv_[1:3] == ["-m", "halo_gui"],
  (out_, argv_, exc_))
out_, argv_, exc_ = _launch(["PyQt6.QtWidgets"])
t("no PyQt6: refuses with the pacman line", argv_ is None and exc_ is not None
  and "python-pyqt6 qt6-svg" in out_, (out_, exc_))
