import argparse
import sys

from . import app


def main():
    parser = argparse.ArgumentParser(prog="halo gui", description="halo desktop app")
    parser.add_argument("--tray", action="store_true", help="start hidden in the system tray")
    parser.add_argument("--page", help="open on this page (e.g. slots, hub, config)")
    parser.add_argument("--install-desktop", action="store_true",
                        help="add halo to the application menu, then exit")
    parser.add_argument("--autostart", choices=["on", "off"],
                        help="start in the tray at login (on) or not (off), then exit")
    parser.add_argument("--quit", action="store_true",
                        help="quit the running app (it asks first if work is in progress)")
    args = parser.parse_args()
    if args.quit:
        return app.quit_running()
    if args.install_desktop or args.autostart:
        from . import desktop
        return desktop.main(args)
    return app.main(args)


if __name__ == "__main__":
    sys.exit(main())
