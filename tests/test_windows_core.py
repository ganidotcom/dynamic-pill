"""Cross-platform and Windows CI tests for the standalone Windows Dynamic Pill port."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from src.config import ConfigStore
from src.themes import THEMES
from windows.win_services import FocusEngine, LocalMusicLibrary, MiniGamesEngine, SystemService


class WindowsCoreTests(unittest.TestCase):
    def test_system_service_speed_format_and_refresh(self) -> None:
        svc = SystemService()
        svc.refresh_fast()
        self.assertEqual(svc.format_speed(512), "512B")
        self.assertEqual(svc.format_speed(2048), "2K")
        self.assertEqual(svc.format_speed(2.5 * 1024 * 1024), "2.5M")
        self.assertIn("↓", svc.compact_net_label())
        self.assertIn("↑", svc.compact_net_label())

    def test_local_music_scanner(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "track_a.mp3").write_bytes(b"fake")
            (root / "sub").mkdir()
            (root / "sub" / "track_b.opus").write_bytes(b"fake")
            (root / "notes.txt").write_text("ignore", encoding="utf-8")
            lib = LocalMusicLibrary(music_dir=root)
            self.assertEqual(len(lib.tracks), 2)
            self.assertEqual([t.title for t in lib.tracks], ["track_b", "track_a"])

    def test_focus_engine_modes(self) -> None:
        f = FocusEngine()
        self.assertEqual(f.display_text(), "25:00")
        f.toggle()
        f.tick(65.0)
        self.assertEqual(f.display_text(), "23:55")
        f.set_mode("stopwatch")
        f.toggle()
        f.tick(12.2)
        self.assertEqual(f.display_text(), "00:12")

    def test_mini_games_step_and_score(self) -> None:
        g = MiniGamesEngine()
        for mode in ("breaker", "flappy", "snake"):
            g.reset(mode)
            g.on_pointer_move(0.65, 0.35)
            g.on_click()
            for _ in range(10):
                g.step(0.016)
        self.assertEqual(set(g.scores.keys()), {"breaker", "flappy", "snake"})

    def test_shared_config_and_14_themes(self) -> None:
        self.assertEqual(len(THEMES), 14)
        with tempfile.TemporaryDirectory() as td:
            cfg = ConfigStore(path=Path(td) / "state.json")
            cfg.set("theme", "aurora")
            cfg.set("backdrop_blur", False)
            reloaded = ConfigStore(path=Path(td) / "state.json")
            self.assertEqual(reloaded.get("theme"), "aurora")
            self.assertFalse(reloaded.get("backdrop_blur"))

    def test_pyside6_window_smoke_if_installed(self) -> None:
        try:
            os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
            from PySide6.QtWidgets import QApplication
            from windows.pill_win import DynamicPillWindow
        except ImportError:
            self.skipTest("PySide6 not installed in this environment")
            return

        app = QApplication.instance() or QApplication([])
        win = DynamicPillWindow(initial_tab="style", initial_theme="cyber")
        win.show()
        win._on_frame()
        pix = win.grab()
        self.assertFalse(pix.isNull())
        win.toggle_expand()
        for tab in ("media", "controls", "focus", "games", "style"):
            win.config.set("active_tab", tab)
            win._on_frame()
            self.assertFalse(win.grab().isNull())
        win.close()
        app.processEvents()


if __name__ == "__main__":
    unittest.main()
