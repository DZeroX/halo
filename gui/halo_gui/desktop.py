"""Application menu entry and login autostart. Everything stays under $HOME."""

import os
import shutil

from . import paths

ENTRY = """[Desktop Entry]
Type=Application
Name=halo
GenericName=Local LLM manager
Comment=Manage the local llama.cpp stack on this Strix Halo machine
Exec={exec_} gui{extra}
Icon={icon}
Terminal=false
Categories=Development;
Keywords=llm;llama;ai;models;
StartupWMClass=halo
Actions=quit;

[Desktop Action quit]
Name=Quit halo GUI
Icon=application-exit
Exec={exec_} gui --quit
"""


def data_home():
    return os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")


def config_home():
    return os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")


def install_icon():
    dest = os.path.join(data_home(), "icons", "hicolor", "scalable", "apps", "halo.svg")
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    shutil.copyfile(paths.resource("halo.svg"), dest)
    icons_changed()
    return "halo"


def icons_changed():
    """Tell running KDE apps (the Plasma menu, the taskbar) to reload icons.

    They cache icon lookups, so an icon installed after Plasma started stays
    blank in the menu until this signal or the next login. Best effort."""
    import subprocess
    if shutil.which("dbus-send") and os.environ.get("DBUS_SESSION_BUS_ADDRESS"):
        subprocess.run(["dbus-send", "--session", "--type=signal", "/KIconLoader",
                        "org.kde.KIconLoader.iconChanged", "int32:0"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5, check=False)


def write_entry(path, extra=""):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(ENTRY.format(exec_=paths.halo_bin(), extra=extra, icon=install_icon()))
    return path


def main(args):
    if args.install_desktop:
        path = write_entry(os.path.join(data_home(), "applications", "halo.desktop"))
        print("installed %s" % path)
    if args.autostart == "on":
        path = write_entry(os.path.join(config_home(), "autostart", "halo.desktop"), " --tray")
        print("halo will start in the tray at login (%s)" % path)
    elif args.autostart == "off":
        path = os.path.join(config_home(), "autostart", "halo.desktop")
        if os.path.exists(path):
            os.remove(path)
            print("removed %s" % path)
        else:
            print("autostart was not on")
    return 0
