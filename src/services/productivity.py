"""Productivity service: Pomodoro / Timer / Stopwatch engine + Persistent File Drop Shelf."""

from __future__ import annotations

import os
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable
from urllib.parse import unquote, urlparse

import cairo
import gi

gi.require_version("Gdk", "4.0")
gi.require_version("GdkPixbuf", "2.0")
gi.require_version("Gst", "1.0")
from gi.repository import Gdk, GdkPixbuf, Gio, GLib, Gst  # noqa: E402

from src.config import ConfigStore

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".jxl", ".gif", ".bmp", ".svg"}
VIDEO_EXTS = {".mp4", ".mkv", ".webm", ".mov", ".avi"}
AUDIO_EXTS = {".mp3", ".wav", ".flac", ".ogg", ".m4a", ".opus"}
CODE_EXTS = {
    ".py", ".js", ".ts", ".tsx", ".rs", ".c", ".cpp", ".h", ".go", ".sh",
    ".json", ".md", ".glsl", ".vert", ".frag", ".html", ".css", ".yaml",
    ".yml", ".toml", ".kt", ".java", ".sql",
}
ARCHIVE_EXTS = {".zip", ".tar", ".gz", ".xz", ".zst", ".7z", ".rar"}


@dataclass
class ShelfItem:
    path: str
    name: str
    size_label: str
    kind: str  # "IMG" | "VID" | "AUD" | "PDF" | "CODE" | "ZIP" | "FILE"
    thumb: cairo.ImageSurface | None = None

    @property
    def uri(self) -> str:
        return Path(self.path).as_uri()


class ProductivityService:
    """Drives Pomodoro/Timer/Stopwatch countdowns and the drag-in/drag-out Drop Shelf."""

    def __init__(
        self,
        config: ConfigStore,
        on_change: Callable[[], None] | None = None,
        on_alert: Callable[[str, str], None] | None = None,
    ) -> None:
        self.config = config
        self._on_change = on_change
        self._on_alert = on_alert

        # Modes: "pomodoro" | "timer" | "stopwatch"
        self.mode: str = str(config.get("time_mode", "pomodoro"))
        self.running: bool = False

        # Pomodoro state
        self.pomo_phase: str = "focus"  # "focus" | "short_break" | "long_break"
        self.pomo_completed: int = 0
        self.focus_sec: int = max(60, int(config.get("pomodoro_focus_min", 25)) * 60)
        self.short_break_sec: int = max(60, int(config.get("pomodoro_short_min", 5)) * 60)
        self.long_break_sec: int = max(60, int(config.get("pomodoro_long_min", 15)) * 60)

        # Timer state
        self.timer_total_sec: int = max(10, int(config.get("timer_duration_sec", 300)))

        # Active remaining / elapsed tracking
        self._remaining_sec: float = float(
            self.focus_sec if self.mode == "pomodoro" else self.timer_total_sec
        )
        self._stopwatch_elapsed: float = 0.0
        self._last_tick_mono: float = time.monotonic()
        self._tick_source_id: int = 0
        self._closed: bool = False

        # Drop Shelf
        self.shelf: list[ShelfItem] = []
        self._load_saved_shelf()

    def close(self) -> None:
        self._closed = True
        if self._tick_source_id:
            GLib.source_remove(self._tick_source_id)
            self._tick_source_id = 0

    def _emit(self) -> None:
        if self._on_change:
            self._on_change()

    # ------------------------------------------------------------------
    # Timepiece (Pomodoro / Timer / Stopwatch)
    # ------------------------------------------------------------------
    def set_mode(self, mode: str) -> None:
        if mode not in ("pomodoro", "timer", "stopwatch") or mode == self.mode:
            return
        self.pause()
        self.mode = mode
        self.config.set("time_mode", mode)
        if mode == "pomodoro":
            self._remaining_sec = float(self._current_pomo_phase_total())
        elif mode == "timer":
            self._remaining_sec = float(self.timer_total_sec)
        self._emit()

    def _current_pomo_phase_total(self) -> int:
        if self.pomo_phase == "short_break":
            return self.short_break_sec
        if self.pomo_phase == "long_break":
            return self.long_break_sec
        return self.focus_sec

    @property
    def current_total_sec(self) -> float:
        if self.mode == "pomodoro":
            return float(self._current_pomo_phase_total())
        if self.mode == "timer":
            return float(max(1, self.timer_total_sec))
        return 60.0

    @property
    def progress(self) -> float:
        if self.mode == "stopwatch":
            return (self._stopwatch_elapsed % 60.0) / 60.0
        tot = max(1.0, self.current_total_sec)
        return max(0.0, min(1.0, 1.0 - (self._remaining_sec / tot)))

    @property
    def display_time(self) -> str:
        if self.mode == "stopwatch":
            t = max(0.0, self._stopwatch_elapsed)
            mins = int(t) // 60
            secs = int(t) % 60
            tenths = int((t - int(t)) * 10)
            if mins >= 60:
                hrs, rem_m = divmod(mins, 60)
                return f"{hrs}:{rem_m:02d}:{secs:02d}"
            return f"{mins:02d}:{secs:02d}.{tenths}"
        rem = max(0, int(round(self._remaining_sec)))
        mins, secs = divmod(rem, 60)
        if mins >= 60:
            hrs, rem_m = divmod(mins, 60)
            return f"{hrs}:{rem_m:02d}:{secs:02d}"
        return f"{mins:02d}:{secs:02d}"

    @property
    def compact_badge_text(self) -> str:
        """Short MM:SS string shown in Compact Pill when actively counting."""
        if not self.running:
            return ""
        if self.mode == "stopwatch":
            t = int(self._stopwatch_elapsed)
            return f"{t // 60:02d}:{t % 60:02d}"
        rem = max(0, int(round(self._remaining_sec)))
        return f"{rem // 60:02d}:{rem % 60:02d}"

    @property
    def phase_label(self) -> str:
        if self.mode == "stopwatch":
            return "Stopwatch"
        if self.mode == "timer":
            return "Countdown"
        if self.pomo_phase == "short_break":
            return f"Short Break · {self.pomo_completed % 4 or 4}/4"
        if self.pomo_phase == "long_break":
            return "Long Break · 4/4"
        return f"Focus Session · {(self.pomo_completed % 4) + 1}/4"

    def toggle_start_pause(self) -> None:
        if self.running:
            self.pause()
        else:
            self.start()

    def start(self) -> None:
        if self.running:
            return
        if self.mode in ("pomodoro", "timer") and self._remaining_sec <= 0.0:
            self._remaining_sec = self.current_total_sec
        self.running = True
        self._last_tick_mono = time.monotonic()
        interval_ms = 100 if self.mode == "stopwatch" else 200
        self._tick_source_id = GLib.timeout_add(interval_ms, self._on_tick)
        self._emit()

    def pause(self) -> None:
        if not self.running:
            return
        self._advance_clock()
        self.running = False
        if self._tick_source_id:
            GLib.source_remove(self._tick_source_id)
            self._tick_source_id = 0
        self._emit()

    def reset(self) -> None:
        self.pause()
        if self.mode == "stopwatch":
            self._stopwatch_elapsed = 0.0
        elif self.mode == "timer":
            self._remaining_sec = float(self.timer_total_sec)
        else:
            self._remaining_sec = float(self._current_pomo_phase_total())
        self._emit()

    def skip_pomo_phase(self) -> None:
        if self.mode != "pomodoro":
            return
        was_running = self.running
        self.pause()
        self._advance_pomo_phase()
        if was_running:
            self.start()
        else:
            self._emit()

    def adjust_duration_seconds(self, delta_sec: int) -> None:
        if self.mode == "timer":
            old_total = self.timer_total_sec
            self.timer_total_sec = max(30, min(3 * 3600, old_total + delta_sec))
            actual_delta = self.timer_total_sec - old_total
            if not self.running:
                self._remaining_sec = float(self.timer_total_sec)
            elif actual_delta != 0:
                self._remaining_sec = max(
                    5.0,
                    min(float(self.timer_total_sec), self._remaining_sec + actual_delta),
                )
            self.config.set("timer_duration_sec", self.timer_total_sec)
            self._emit()
        elif self.mode == "pomodoro" and not self.running:
            if self.pomo_phase == "focus":
                self.focus_sec = max(60, min(120 * 60, self.focus_sec + delta_sec))
                self.config.set("pomodoro_focus_min", self.focus_sec // 60)
            elif self.pomo_phase == "short_break":
                self.short_break_sec = max(60, min(60 * 60, self.short_break_sec + delta_sec))
                self.config.set("pomodoro_short_min", self.short_break_sec // 60)
            else:
                self.long_break_sec = max(60, min(90 * 60, self.long_break_sec + delta_sec))
                self.config.set("pomodoro_long_min", self.long_break_sec // 60)
            self._remaining_sec = float(self._current_pomo_phase_total())
            self._emit()

    def _advance_clock(self) -> None:
        now = time.monotonic()
        dt = max(0.0, now - self._last_tick_mono)
        self._last_tick_mono = now
        if self.mode == "stopwatch":
            self._stopwatch_elapsed += dt
        else:
            self._remaining_sec = max(0.0, self._remaining_sec - dt)

    def _on_tick(self) -> bool:
        if not self.running:
            self._tick_source_id = 0
            return False
        self._advance_clock()
        if self.mode in ("pomodoro", "timer") and self._remaining_sec <= 0.0:
            self.running = False
            self._tick_source_id = 0
            self._handle_completion()
            return False
        self._emit()
        return True

    def _advance_pomo_phase(self) -> None:
        if self.pomo_phase == "focus":
            self.pomo_completed += 1
            if self.pomo_completed % 4 == 0:
                self.pomo_phase = "long_break"
            else:
                self.pomo_phase = "short_break"
        else:
            self.pomo_phase = "focus"
        self._remaining_sec = float(self._current_pomo_phase_total())

    def _handle_completion(self) -> None:
        self._play_chime_async()
        if self.mode == "pomodoro":
            finished_focus = self.pomo_phase == "focus"
            self._advance_pomo_phase()
            title = "Focus Complete!" if finished_focus else "Break Finished!"
            nxt = (
                "Long Break Ready"
                if self.pomo_phase == "long_break"
                else ("Short Break Ready" if self.pomo_phase == "short_break" else "Next Focus Ready")
            )
            if self._on_alert:
                self._on_alert(title, nxt)
        else:
            self._remaining_sec = float(self.timer_total_sec)
            if self._on_alert:
                self._on_alert("Timer Complete!", "Countdown finished")
        self._emit()

    @staticmethod
    def _play_chime_async() -> None:
        def worker() -> None:
            for freq, bufs, vol, dur in (
                (880.0, 12, 0.18, 0.32),
                (1318.5, 18, 0.15, 0.45),
            ):
                pipe = None
                try:
                    pipe = Gst.parse_launch(
                        f"audiotestsrc wave=sine freq={freq} num-buffers={bufs} volume={vol} ! "
                        "audioconvert ! audioresample ! autoaudiosink"
                    )
                    pipe.set_state(Gst.State.PLAYING)
                    time.sleep(dur)
                except Exception:
                    pass
                finally:
                    if pipe is not None:
                        try:
                            pipe.set_state(Gst.State.NULL)
                        except Exception:
                            pass

        threading.Thread(target=worker, daemon=True).start()

    # ------------------------------------------------------------------
    # Persistent Media & File Drop Shelf
    # ------------------------------------------------------------------
    def _load_saved_shelf(self) -> None:
        paths = self.config.get("shelf_items", [])
        if isinstance(paths, list):
            for p in paths:
                if isinstance(p, str) and os.path.exists(p):
                    self.shelf.append(self._make_shelf_item(p))

    def _save_shelf(self) -> None:
        self.config.set("shelf_items", [it.path for it in self.shelf])

    @staticmethod
    def _human_size(path: str) -> str:
        try:
            if os.path.isdir(path):
                return "Folder"
            sz = float(os.path.getsize(path))
        except OSError:
            return "—"
        for unit in ("B", "KB", "MB", "GB"):
            if sz < 1024.0 or unit == "GB":
                return f"{int(sz)} B" if unit == "B" else f"{sz:.1f} {unit}"
            sz /= 1024.0
        return "—"

    @staticmethod
    def _classify_kind(path: str) -> str:
        if os.path.isdir(path):
            return "DIR"
        ext = os.path.splitext(path)[1].lower()
        if ext in IMAGE_EXTS:
            return "IMG"
        if ext in VIDEO_EXTS:
            return "VID"
        if ext in AUDIO_EXTS:
            return "AUD"
        if ext == ".pdf":
            return "PDF"
        if ext in CODE_EXTS:
            return "CODE"
        if ext in ARCHIVE_EXTS:
            return "ZIP"
        return "FILE"

    def _make_shelf_item(self, path: str) -> ShelfItem:
        ap = os.path.abspath(path)
        kind = self._classify_kind(ap)
        item = ShelfItem(
            path=ap,
            name=os.path.basename(ap) or ap,
            size_label=self._human_size(ap),
            kind=kind,
            thumb=None,
        )
        if kind == "IMG":
            threading.Thread(
                target=self._load_thumb_worker, args=(item,), daemon=True
            ).start()
        return item

    def _load_thumb_worker(self, item: ShelfItem) -> None:
        try:
            pb = GdkPixbuf.Pixbuf.new_from_file_at_scale(item.path, 72, 72, True)
            if pb is None:
                return
            surf = cairo.ImageSurface(
                cairo.FORMAT_ARGB32, pb.get_width(), pb.get_height()
            )
            tcr = cairo.Context(surf)
            Gdk.cairo_set_source_pixbuf(tcr, pb, 0, 0)
            tcr.paint()
            surf.flush()

            def finish() -> bool:
                if self._closed:
                    return False
                item.thumb = surf
                self._emit()
                return False

            GLib.idle_add(finish)
        except Exception:
            pass

    def add_paths(self, raw_paths: list[str]) -> int:
        added = 0
        existing = {it.path for it in self.shelf}
        for raw in raw_paths:
            if not raw or not isinstance(raw, str):
                continue
            s = raw.strip()
            if not s:
                continue
            if s.startswith("file://"):
                s = unquote(urlparse(s).path)
            if not s:
                continue
            ap = os.path.abspath(os.path.expanduser(s))
            if not os.path.exists(ap) or ap in existing:
                continue
            self.shelf.insert(0, self._make_shelf_item(ap))
            existing.add(ap)
            added += 1

        if len(self.shelf) > 16:
            self.shelf = self.shelf[:16]
        if added > 0:
            self._save_shelf()
            self._emit()
        return added

    def remove_path(self, path: str) -> None:
        before = len(self.shelf)
        self.shelf = [it for it in self.shelf if it.path != path]
        if len(self.shelf) != before:
            self._save_shelf()
            self._emit()

    def clear_shelf(self) -> None:
        if not self.shelf:
            return
        self.shelf.clear()
        self._save_shelf()
        self._emit()

    @staticmethod
    def open_item(path: str) -> None:
        if not os.path.exists(path):
            return
        try:
            Gio.AppInfo.launch_default_for_uri(Path(path).as_uri(), None)
        except Exception:
            pass

    @staticmethod
    def copy_item_to_clipboard(path: str, display: Gdk.Display | None = None) -> None:
        disp = display or Gdk.Display.get_default()
        if disp is None:
            return
        cb = disp.get_clipboard()
        cb.set(path)
