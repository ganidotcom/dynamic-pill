"""Single-instance Gtk.Application entrypoint & remote IPC command handler."""

from __future__ import annotations

import argparse
import os
import signal
import sys

# Force XWayland backend BEFORE importing Gtk/Gdk so EWMH DOCK positioning,
# _NET_WM_STATE_ABOVE/_STICKY, zero-focus-steal WM_HINTS, and click-through
# input region masks work natively on GNOME Shell Wayland.
os.environ["GDK_BACKEND"] = "x11"

import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, Gio, GLib, Gtk  # noqa: E402

from src.config import ConfigStore  # noqa: E402
from src.ui.pill_window import PillWindow  # noqa: E402

APP_CSS = """
window,
window.background,
overlay,
glarea,
drawingarea {
    background: transparent;
    background-color: transparent;
    box-shadow: none;
    border: none;
    outline: none;
}
"""


class _CLIParseError(Exception):
    """Raised on invalid remote/local CLI arguments without exiting the daemon."""


class _IPCArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise _CLIParseError(message)


class DynamicPillApp(Gtk.Application):
    """Single-instance desktop HUD application with CLI remote control."""

    def __init__(self) -> None:
        super().__init__(
            application_id="com.ganidotcom.DynamicPill",
            flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE,
        )
        self.config = ConfigStore()
        self.pill_window: PillWindow | None = None
        self._css_loaded = False

    def _ensure_css(self) -> None:
        if self._css_loaded:
            return
        disp = Gdk.Display.get_default()
        if disp is not None:
            provider = Gtk.CssProvider()
            provider.load_from_string(APP_CSS)
            Gtk.StyleContext.add_provider_for_display(
                disp, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
            )
            self._css_loaded = True

    def do_activate(self) -> None:
        self._ensure_css()
        if self.pill_window is None:
            self.pill_window = PillWindow(self, self.config)
            # Use set_visible(True) instead of present() so Mutter does NOT steal focus!
            self.pill_window.set_visible(True)

    def do_shutdown(self) -> None:
        if self.pill_window is not None:
            self.pill_window.shutdown_cleanup()
            self.pill_window = None
        Gtk.Application.do_shutdown(self)

    def do_command_line(self, command_line: Gio.ApplicationCommandLine) -> int:
        argv = [
            a for a in command_line.get_arguments()[1:] if a != "--gapplication-service"
        ]
        parser = _IPCArgumentParser(prog="dynamic-pill", add_help=False)
        parser.add_argument("--toggle", action="store_true")
        parser.add_argument("--tab", choices=["media", "controls", "focus", "games", "style"])
        parser.add_argument(
            "--theme",
            choices=[
                "liquid", "void", "obsidian", "carbon", "graphite", "slate", "midnight",
                "aurora", "cyber", "sunset", "sakura", "emerald", "solar", "prism",
            ],
        )
        parser.add_argument("--reset-pos", action="store_true")
        parser.add_argument("--osd-demo", action="store_true")
        parser.add_argument("--quit", action="store_true")
        parser.add_argument("-h", "--help", action="store_true")
        try:
            args, unknown = parser.parse_known_args(argv)
            if unknown:
                raise _CLIParseError(f"unrecognized arguments: {' '.join(unknown)}")
        except _CLIParseError as exc:
            command_line.printerr_literal(
                f"dynamic-pill: error: {exc}\n"
                "Usage: dynamic-pill [--toggle] [--tab media|controls|focus] "
                "[--reset-pos] [--osd-demo] [--quit]\n"
            )
            return 2

        if args.help:
            command_line.print_literal(
                "Usage: dynamic-pill [--toggle] [--tab media|controls|focus] "
                "[--reset-pos] [--osd-demo] [--quit]\n"
            )
            return 0

        if args.quit:
            if self.pill_window is not None:
                GLib.idle_add(lambda: (self.quit(), False)[-1])
            return 0

        already_running = self.pill_window is not None
        self.activate()
        assert self.pill_window is not None

        if args.reset_pos:
            self.pill_window.reset_position()
        if args.theme:
            self.pill_window.set_theme(args.theme)
        if args.tab:
            self.pill_window.toggle_expanded(args.tab)
        elif args.toggle:
            self.pill_window.toggle_expanded()
        elif args.osd_demo:
            self.pill_window.run_osd_demo()
        elif already_running and not (args.reset_pos or args.osd_demo or args.theme):
            # Re-launching desktop icon while already running toggles the Command Deck
            self.pill_window.toggle_expanded()

        return 0


def main(argv: list[str] | None = None) -> int:
    app = DynamicPillApp()
    GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGINT, lambda: (app.quit(), True)[-1])
    GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGTERM, lambda: (app.quit(), True)[-1])
    run_args = [sys.argv[0], *(argv if argv is not None else sys.argv[1:])]
    return int(app.run(run_args))


if __name__ == "__main__":
    raise SystemExit(main())
