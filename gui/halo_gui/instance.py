"""One app per user: the instance lock, and the local socket a second
launch uses to hand its page to the running app."""

import os
import sys

from PyQt6.QtCore import QLockFile
from PyQt6.QtNetwork import QLocalServer, QLocalSocket

from . import paths


def _private_dir(path):
    """Whether `path` is a directory only this user can enter."""
    import stat
    try:
        st = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISDIR(st.st_mode) and st.st_uid == os.getuid() and not st.st_mode & 0o077


def instance_dir():
    """Where the instance socket and lock live: a folder no other user can
    write to, so nobody can take the name first and keep the app from
    starting. $XDG_RUNTIME_DIR when it is private (it is, under systemd),
    else a 0700 folder in halo's config folder."""
    run = os.environ.get("XDG_RUNTIME_DIR") or ""
    if run and os.path.isabs(run) and _private_dir(run):
        return run
    d = os.path.join(paths.config_dir(), ".gui-run")
    try:
        os.makedirs(d, mode=0o700, exist_ok=True)
        if not os.path.islink(d) and os.stat(d).st_uid == os.getuid():
            os.chmod(d, 0o700)
    except OSError:
        pass
    return d


def instance_name():
    # One window per halo setup: a second launch against the same config
    # brings it forward, one against a different config (a test sandbox,
    # another XDG_CONFIG_HOME) gets its own. An absolute path: a bare name
    # would put the socket in the shared /tmp.
    import hashlib
    tag = hashlib.sha1(paths.config_dir().encode()).hexdigest()[:8]
    return os.path.join(instance_dir(), "halo-gui-%d-%s" % (os.getuid(), tag))


def send_to_running(msg):
    """Send one line to the running instance; False when none is listening."""
    sock = QLocalSocket()
    sock.connectToServer(instance_name())
    if not sock.waitForConnected(300):
        return False
    sock.write((msg + "\n").encode())
    sock.waitForBytesWritten(300)
    sock.disconnectFromServer()
    return True


def quit_running():
    """halo gui --quit: ask the running app to quit (it confirms if work is pending)."""
    if send_to_running("quit"):
        print("asked the halo GUI to quit")
    else:
        print("halo GUI is not running")
    return 0


def show_message(page):
    """The line a second launch sends: "show <page> <token>".

    The page may be empty. The token is the XDG activation token this launch
    got from the desktop (Plasma's launcher sets XDG_ACTIVATION_TOKEN): on
    Wayland the compositor lets only a window holding one take the focus."""
    token = os.environ.get("XDG_ACTIVATION_TOKEN", "").strip()
    msg = "show %s" % (page or "")
    return msg + " " + token if token and " " not in token else msg


def instance_lock():
    """Held while a launch decides whether it is the first: two launches at
    once must not both remove the other's socket and listen."""
    return QLockFile(instance_name() + ".lock")


def single_instance(page):
    """Return a server if this is the first instance; otherwise poke it and return None."""
    from .cli import debug
    lock = instance_lock()
    # A crashed launch's lock is stale once its pid is gone; QLockFile sees that.
    locked = lock.tryLock(5000)
    if not locked:
        debug("instance lock busy; going on without it")
    try:
        if send_to_running(show_message(page)):
            return None
        name = instance_name()
        # Nobody answered, so a socket left behind is a dead instance's.
        QLocalServer.removeServer(name)
        server = QLocalServer()
        # Only this user may connect (the folder is private too).
        server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
        if not server.listen(name):
            # Lost a race after all (without the lock): the winner takes it.
            if send_to_running(show_message(page)):
                return None
            sys.stderr.write("halo gui: cannot listen on %s: %s; a second launch will open another window\n"
                             % (name, server.errorString()))
        return server
    finally:
        if locked:
            lock.unlock()


def serve(server, handle):
    """Read each connection's line without blocking, then hand it to
    handle(text) and free the connection."""

    def accept():
        while server.hasPendingConnections():
            conn = server.nextPendingConnection()
            if conn is None:
                break
            buf = bytearray()
            done = []

            def finish(c=conn, b=buf, d=done):
                if not d:
                    d.append(True)
                    text = bytes(b).decode("utf-8", "replace")
                    c.deleteLater()
                    if text.strip():
                        handle(text)

            def read(c=conn, b=buf):
                b.extend(bytes(c.readAll()))
                if b"\n" in b:
                    finish()

            conn.readyRead.connect(read)
            conn.disconnected.connect(lambda c=conn, b=buf: (b.extend(bytes(c.readAll())), finish()))
            read()           # it may have arrived before the connect

    server.newConnection.connect(accept)
    return accept


def on_message(ctx, text):
    """Act on a line from another launch: "show [page] [token]" or "quit"."""
    from .cli import debug
    msg = text.strip().split(" ")
    window = ctx.window
    if msg[:1] == ["quit"]:
        debug("another launch asked to quit")
        # Pending work makes quit() ask; show the window so the question is seen.
        if ctx.cli.pending():
            window.bring_up()
        ctx.quit()
        return
    page = msg[1] if len(msg) > 1 else None
    token = msg[2] if len(msg) > 2 else ""
    if token:
        # Qt's Wayland backend activates with this token, then forgets it.
        os.environ["XDG_ACTIVATION_TOKEN"] = token
    debug("second launch asked for", page or "the window")
    if page:
        window.show_page(page)
    else:
        window.bring_up()
