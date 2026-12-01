"""Messages for people, and JSON Lines events for scripts and the GUI.

In --json mode every message is an event {"ev": ..., "msg": ...} on stdout;
otherwise it is a coloured line. Errors raise HaloExit, which the CLI turns
into the exit code (0 ok, 1 error, 2 usage, 3 needs --yes, 75 lock held).
"""

from __future__ import annotations

import sys

from . import jsonfmt


class HaloExit(Exception):
    def __init__(self, code: int):
        super().__init__(code)
        self.code = code


class Out:
    def __init__(self, json_mode: bool, quiet: bool):
        self.json = json_mode
        self.quiet = quiet
        self.stream = False  # True: a JSON Lines event stream ending in "done"
        color = sys.stdout.isatty() and not json_mode
        self.RESET = "\033[0m" if color else ""
        self.BOLD = "\033[1m" if color else ""
        self.DIM = "\033[2m" if color else ""
        self.RED = "\033[31m" if color else ""
        self.GREEN = "\033[32m" if color else ""
        self.YELLOW = "\033[33m" if color else ""
        self.CYAN = "\033[36m" if color else ""

    # -- writing ---------------------------------------------------------------
    @staticmethod
    def write(s: str) -> None:
        sys.stdout.write(s)

    def line(self, s: str = "") -> None:
        sys.stdout.write(s + "\n")

    def emit(self, ev: str, msg: str) -> None:
        self.line('{"ev":%s,"msg":%s}' % (json_str(ev), json_str(msg)))

    def event(self, ev: str, fields: dict) -> None:
        if self.json:
            self.line(jsonfmt.compact({"ev": ev, **fields}))

    # -- messages ----------------------------------------------------------------
    def say(self, msg: str) -> None:
        if self.json:
            self.emit("say", msg)
        else:
            self.line("%s==>%s %s" % (self.BOLD, self.RESET, msg))

    def ok(self, msg: str) -> None:
        if self.json:
            self.emit("ok", msg)
        else:
            self.line("  %s[ ok ]%s %s" % (self.GREEN, self.RESET, msg))

    def warn(self, msg: str) -> None:
        if self.json:
            self.emit("warn", msg)
        else:
            self.line("  %s[warn]%s %s" % (self.YELLOW, self.RESET, msg))

    def bad(self, msg: str) -> None:
        if self.json:
            self.emit("bad", msg)
        else:
            self.line("  %s[fail]%s %s" % (self.RED, self.RESET, msg))

    def shows_notes(self) -> bool:
        """Whether note() prints anything (quiet mode leaves notes out)."""
        return not self.quiet

    def note(self, msg: str) -> None:
        if not self.shows_notes():
            return
        if self.json:
            self.emit("note", msg)
        else:
            self.line("  %s%s%s" % (self.DIM, msg, self.RESET))

    def blank(self) -> None:
        if not self.json:
            self.line()

    def die(self, msg: str, code: int = 1) -> HaloExit:
        """Print the error and return the exception to raise: raise out.die(...)."""
        sys.stdout.flush()
        if self.json:
            sys.stderr.write("error: %s\n" % msg)
            sys.stderr.flush()
            self.line('{"ev":"error","msg":%s,"code":%d}' % (json_str(msg), code))
        else:
            sys.stderr.write("%serror:%s %s\n" % (self.RED, self.RESET, msg))
        return HaloExit(code)

    def usage(self, msg: str) -> HaloExit:
        return self.die(msg, 2)


def json_str(s: str) -> str:
    """A JSON string literal exactly as halo's bash helper made it: backslash,
    quote, newline, tab and CR escaped, other control characters dropped."""
    s = s.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n").replace("\t", "\\t").replace("\r", "\\r")
    s = "".join(c for c in s if not (ord(c) < 32 or ord(c) == 127))
    return '"%s"' % s


def read_answer() -> str:
    """An answer typed at a prompt, as bash's `read -r` gave it: blanks at
    either end dropped, and a last line without a newline (EOF) counts as
    no answer."""
    line = sys.stdin.readline()
    if not line.endswith("\n"):
        return ""
    return line.rstrip("\n").strip(" \t")
