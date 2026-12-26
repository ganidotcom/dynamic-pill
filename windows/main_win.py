"""Standalone Windows 10/11 entry point for Dynamic Pill."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

# Ensure repo root is importable (works both from source and PyInstaller bundle)
ROOT_DIR = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from PySide6.QtWidgets import QApplication  # noqa: E402
from windows.pill_win import DynamicPillWindow  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="dynamic-pill", description="Dynamic Pill Optical Glass HUD for Windows")
    parser.add_argument("--tab", choices=("media", "controls", "focus", "games", "style"), default=None)
    parser.add_argument("--theme", default=None)
    parser.add_argument("--reset-pos", action="store_true")
    args = parser.parse_args(argv)

    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    app.setApplicationName("Dynamic Pill")

    win = DynamicPillWindow(initial_tab=args.tab, initial_theme=args.theme, reset_pos=args.reset_pos)
    win.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
