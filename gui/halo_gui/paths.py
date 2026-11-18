"""Where halo lives. Mirrors the path logic in src/halo/context.py (Halo.__init__)."""

import os
import shutil

HERE = os.path.dirname(os.path.abspath(__file__))


def halo_bin():
    """The halo script: $HALO_BIN, the copy beside this package, then PATH."""
    env = os.environ.get("HALO_BIN")
    if env and os.access(env, os.X_OK):
        return env
    beside = os.path.normpath(os.path.join(HERE, "..", "..", "halo"))
    if os.access(beside, os.X_OK):
        return beside
    found = shutil.which("halo")
    if found:
        return found
    return os.path.expanduser("~/.local/bin/halo")


def halo_home():
    return os.path.dirname(os.path.realpath(halo_bin()))


def metrics_path():
    return os.path.join(halo_home(), "halo-metrics")


def config_dir():
    return os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"), "halo")


def data_dir():
    return os.path.join(os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share"), "halo")


def chats_dir():
    return os.path.join(data_dir(), "chats")


def resource(name):
    return os.path.join(HERE, "resources", name)
