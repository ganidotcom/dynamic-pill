"""Local ~/Music library scanner & built-in GStreamer playbin audio player."""

from __future__ import annotations

import os
import random
import re
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import gi

gi.require_version("Gst", "1.0")
from gi.repository import GLib, Gst  # noqa: E402

Gst.init(None)

AUDIO_EXTS = frozenset({".mp3", ".flac", ".ogg", ".opus", ".m4a", ".wav", ".aac", ".webm"})
_CLEAN_RE = re.compile(r"(_muzzik|\(Lyrics\)|\[Official.*?\]|Lyrical Song)", re.IGNORECASE)


@dataclass(frozen=True)
class LocalTrack:
    path: str
    title: str
    artist: str
    ext: str


def _parse_track_meta(path: str) -> LocalTrack:
    p = Path(path)
    stem = _CLEAN_RE.sub("", p.stem).strip()
    stem = stem.replace("｜", "|").replace("_", " ")
    stem = re.sub(r"\s+", " ", stem).strip(" -_|")
    artist = "Local Music"
    title = stem or p.stem
    if " - " in stem:
        left, right = stem.split(" - ", 1)
        if left.strip() and right.strip():
            artist = left.strip()
            title = right.strip()
    return LocalTrack(path=path, title=title, artist=artist, ext=p.suffix.lstrip(".").upper())


class LocalMusicService:
    """Scans ~/Music and plays tracks locally via GStreamer playbin."""

    def __init__(
        self,
        music_dir: str | Path | None = None,
        on_change: Callable[[], None] | None = None,
    ) -> None:
        self._on_change = on_change
        self.music_dir = Path(music_dir) if music_dir is not None else Path.home() / "Music"
        self.tracks: list[LocalTrack] = []
        self.current_idx: int = -1
        self.playback_status: str = "Stopped"  # "Playing" | "Paused" | "Stopped"
        self.shuffle: bool = False
        self.scanning: bool = False
        self._closed: bool = False
        self._playbin = Gst.ElementFactory.make("playbin", "pill_local_playbin")
        self._bus = None
        if self._playbin is not None:
            self._bus = self._playbin.get_bus()
            if self._bus is not None:
                self._bus.add_signal_watch()
                self._bus.connect("message::eos", self._on_eos)
                self._bus.connect("message::error", self._on_gst_error)
        self.rescan_async()

    def _emit(self) -> None:
        if not self._closed and self._on_change:
            self._on_change()

    @property
    def has_tracks(self) -> bool:
        return bool(self.tracks)

    @property
    def is_playing(self) -> bool:
        return self.playback_status == "Playing"

    @property
    def is_active(self) -> bool:
        return self.current_idx >= 0 and self.playback_status in ("Playing", "Paused")

    @property
    def current_track(self) -> LocalTrack | None:
        if 0 <= self.current_idx < len(self.tracks):
            return self.tracks[self.current_idx]
        return None

    @property
    def position_us(self) -> int:
        if self._playbin is None or not self.is_active:
            return 0
        ok, pos = self._playbin.query_position(Gst.Format.TIME)
        return max(0, int(pos // 1000)) if ok and pos >= 0 else 0

    @property
    def duration_us(self) -> int:
        if self._playbin is None or not self.is_active:
            return 0
        ok, dur = self._playbin.query_duration(Gst.Format.TIME)
        return max(0, int(dur // 1000)) if ok and dur > 0 else 0

    def rescan_async(self) -> None:
        if self.scanning or self._closed:
            return
        self.scanning = True

        def worker() -> None:
            found: list[LocalTrack] = []
            if self.music_dir.is_dir():
                for root, _dirs, files in os.walk(self.music_dir):
                    for fn in files:
                        ext = os.path.splitext(fn)[1].lower()
                        if ext in AUDIO_EXTS:
                            found.append(_parse_track_meta(os.path.join(root, fn)))
            found.sort(key=lambda t: t.title.lower())

            def apply_tracks() -> bool:
                if self._closed:
                    return False
                cur_path = self.current_track.path if self.current_track else None
                self.tracks = found
                self.scanning = False
                if cur_path:
                    self.current_idx = next(
                        (i for i, t in enumerate(found) if t.path == cur_path), -1
                    )
                self._emit()
                return False

            GLib.idle_add(apply_tracks)

        threading.Thread(target=worker, daemon=True).start()

    def play_index(self, idx: int) -> bool:
        if not (0 <= idx < len(self.tracks)) or self._playbin is None:
            return False
        track = self.tracks[idx]
        uri = Path(track.path).resolve().as_uri()
        self._playbin.set_state(Gst.State.READY)
        self._playbin.set_property("uri", uri)
        self._playbin.set_state(Gst.State.PLAYING)
        self.current_idx = idx
        self.playback_status = "Playing"
        self._emit()
        return True

    def play_pause(self) -> None:
        if self._playbin is None:
            return
        if not self.is_active:
            if self.tracks:
                self.play_index(0 if self.current_idx < 0 else self.current_idx)
            return
        if self.playback_status == "Playing":
            self._playbin.set_state(Gst.State.PAUSED)
            self.playback_status = "Paused"
        else:
            self._playbin.set_state(Gst.State.PLAYING)
            self.playback_status = "Playing"
        self._emit()

    def pause_if_playing(self) -> None:
        if self._playbin is not None and self.playback_status == "Playing":
            self._playbin.set_state(Gst.State.PAUSED)
            self.playback_status = "Paused"
            self._emit()

    def next_track(self) -> None:
        if not self.tracks:
            return
        if self.shuffle and len(self.tracks) > 1:
            choices = [i for i in range(len(self.tracks)) if i != self.current_idx]
            nxt = random.choice(choices)
        else:
            nxt = (self.current_idx + 1) % len(self.tracks)
        self.play_index(nxt)

    def prev_track(self) -> None:
        if not self.tracks:
            return
        if self.position_us > 4_000_000:
            self.seek_fraction(0.0)
            return
        prv = (self.current_idx - 1) % len(self.tracks) if self.current_idx >= 0 else 0
        self.play_index(prv)

    def seek_fraction(self, frac: float) -> None:
        if self._playbin is None or not self.is_active:
            return
        dur = self.duration_us
        if dur <= 0:
            return
        target_ns = int(max(0.0, min(1.0, frac)) * dur * 1000)
        self._playbin.seek_simple(
            Gst.Format.TIME,
            Gst.SeekFlags.FLUSH | Gst.SeekFlags.KEY_UNIT,
            target_ns,
        )
        self._emit()

    def toggle_shuffle(self) -> None:
        self.shuffle = not self.shuffle
        self._emit()

    def _on_eos(self, _bus, _msg) -> None:
        if not self._closed:
            self.next_track()

    def _on_gst_error(self, _bus, _msg) -> None:
        if not self._closed:
            self.playback_status = "Stopped"
            self._emit()

    def close(self) -> None:
        self._closed = True
        if self._bus is not None:
            try:
                self._bus.remove_signal_watch()
            except Exception:
                pass
            self._bus = None
        if self._playbin is not None:
            try:
                self._playbin.set_state(Gst.State.NULL)
            except Exception:
                pass
            self._playbin = None
