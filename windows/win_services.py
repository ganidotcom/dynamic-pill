"""Windows 10/11 backend services for Dynamic Pill (telemetry, audio, local music, focus, games, cleaner)."""

from __future__ import annotations

import gc
import math
import os
import random
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

try:
    import psutil
except ImportError:  # pragma: no cover
    psutil = None  # type: ignore[assignment]

AUDIO_EXTS = {".mp3", ".wav", ".flac", ".ogg", ".opus", ".m4a", ".aac", ".wma"}


def get_windows_config_path() -> Path:
    appdata = os.environ.get("APPDATA")
    if appdata:
        return Path(appdata) / "dynamic-pill" / "state.json"
    return Path.home() / ".config" / "dynamic-pill" / "state.json"


def get_windows_wallpaper_path() -> Path | None:
    """Read current Windows desktop wallpaper path from HKCU registry."""
    if sys.platform != "win32":
        return None
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Control Panel\Desktop") as key:
            val, _ = winreg.QueryValueEx(key, "WallPaper")
            if val:
                p = Path(str(val))
                if p.is_file():
                    return p
    except OSError:
        pass
    transcoded = Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "Themes" / "TranscodedWallpaper"
    return transcoded if transcoded.is_file() else None


def is_startup_enabled() -> bool:
    if sys.platform != "win32":
        return False
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run") as key:
            winreg.QueryValueEx(key, "DynamicPill")
            return True
    except OSError:
        return False


def set_startup_enabled(enable: bool) -> bool:
    if sys.platform != "win32":
        return False
    try:
        import winreg

        exe = f'"{sys.executable}"' if getattr(sys, "frozen", False) else f'"{sys.executable}" "{Path(__file__).resolve().parent / "main_win.py"}"'
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Run",
            0,
            winreg.KEY_SET_VALUE,
        ) as key:
            if enable:
                winreg.SetValueEx(key, "DynamicPill", 0, winreg.REG_SZ, exe)
            else:
                try:
                    winreg.DeleteValue(key, "DynamicPill")
                except FileNotFoundError:
                    pass
        return True
    except OSError:
        return False


class SystemService:
    """Live CPU, RAM, Battery, Network speed, Volume, Brightness, Wi-Fi, and 1-click cleaners."""

    def __init__(self) -> None:
        self.cpu_pct: float = 0.0
        self.ram_pct: float = 0.0
        self.battery_pct: int = 100
        self.battery_charging: bool = False
        self.has_battery: bool = False
        self.net_down_bps: float = 0.0
        self.net_up_bps: float = 0.0
        self.volume: int = 50
        self.muted: bool = False
        self.brightness: int = 70
        self.brightness_available: bool = False
        self.wifi_name: str = "Wi-Fi"
        self.wifi_connected: bool = True

        self._last_net_ts: float = time.monotonic()
        self._last_rx: int = 0
        self._last_tx: int = 0
        self._ep_volume: Any = None
        self._init_audio()
        self._init_net()
        self.refresh_fast()
        self.refresh_slow()

    def _init_audio(self) -> None:
        if sys.platform != "win32":
            return
        try:
            from ctypes import POINTER, cast
            from comtypes import CLSCTX_ALL
            from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume

            devices = AudioUtilities.GetSpeakers()
            interface = devices.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
            self._ep_volume = cast(interface, POINTER(IAudioEndpointVolume))
        except Exception:
            self._ep_volume = None

    def _init_net(self) -> None:
        if psutil is None:
            return
        try:
            io = psutil.net_io_counters()
            if io:
                self._last_rx = int(io.bytes_recv)
                self._last_tx = int(io.bytes_sent)
                self._last_net_ts = time.monotonic()
        except Exception:
            pass

    def refresh_fast(self) -> None:
        """Called every ~1s for CPU, RAM, Net speed, and Volume."""
        if psutil is not None:
            try:
                self.cpu_pct = float(psutil.cpu_percent(interval=None))
                self.ram_pct = float(psutil.virtual_memory().percent)
                io = psutil.net_io_counters()
                now = time.monotonic()
                dt = max(0.2, now - self._last_net_ts)
                if io:
                    self.net_down_bps = max(0.0, (io.bytes_recv - self._last_rx) / dt)
                    self.net_up_bps = max(0.0, (io.bytes_sent - self._last_tx) / dt)
                    self._last_rx = int(io.bytes_recv)
                    self._last_tx = int(io.bytes_sent)
                    self._last_net_ts = now
                bat = psutil.sensors_battery()
                if bat is not None:
                    self.has_battery = True
                    self.battery_pct = max(0, min(100, int(round(bat.percent))))
                    self.battery_charging = bool(bat.power_plugged)
            except Exception:
                pass

        if self._ep_volume is not None:
            try:
                self.volume = int(round(self._ep_volume.GetMasterVolumeLevelScalar() * 100.0))
                self.muted = bool(self._ep_volume.GetMute())
            except Exception:
                pass

    def refresh_slow(self) -> None:
        """Called occasionally for Brightness and Wi-Fi SSID."""
        if sys.platform == "win32":
            try:
                import screen_brightness_control as sbc

                vals = sbc.get_brightness()
                if isinstance(vals, list) and vals:
                    self.brightness = max(0, min(100, int(vals[0])))
                    self.brightness_available = True
                elif isinstance(vals, (int, float)):
                    self.brightness = max(0, min(100, int(vals)))
                    self.brightness_available = True
            except Exception:
                self.brightness_available = False

            def _poll_wifi() -> None:
                try:
                    out = subprocess.check_output(
                        ["netsh", "wlan", "show", "interfaces"],
                        stderr=subprocess.DEVNULL,
                        text=True,
                        timeout=2.0,
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    )
                    ssid = ""
                    connected = False
                    for line in out.splitlines():
                        low = line.strip().lower()
                        if low.startswith("state") and "connected" in low and "disconnected" not in low:
                            connected = True
                        elif low.startswith("ssid") and not low.startswith("bssid"):
                            parts = line.split(":", 1)
                            if len(parts) == 2:
                                ssid = parts[1].strip()
                    self.wifi_connected = connected
                    self.wifi_name = ssid or ("Wi-Fi" if connected else "Offline")
                except Exception:
                    pass

            threading.Thread(target=_poll_wifi, daemon=True).start()

    def set_volume(self, pct: int) -> None:
        pct = max(0, min(100, int(pct)))
        self.volume = pct
        if self._ep_volume is not None:
            try:
                self._ep_volume.SetMasterVolumeLevelScalar(pct / 100.0, None)
                if pct > 0 and self.muted:
                    self._ep_volume.SetMute(0, None)
                    self.muted = False
            except Exception:
                pass

    def toggle_mute(self) -> None:
        self.muted = not self.muted
        if self._ep_volume is not None:
            try:
                self._ep_volume.SetMute(1 if self.muted else 0, None)
            except Exception:
                pass

    def set_brightness(self, pct: int) -> None:
        pct = max(5, min(100, int(pct)))
        self.brightness = pct
        if sys.platform != "win32" or not self.brightness_available:
            return

        def _apply() -> None:
            try:
                import screen_brightness_control as sbc

                sbc.set_brightness(pct)
            except Exception:
                pass

        threading.Thread(target=_apply, daemon=True).start()

    @staticmethod
    def send_media_key(vk_code: int) -> None:
        """Send global Windows media key (Play/Pause=0xB3, Next=0xB0, Prev=0xB1)."""
        if sys.platform != "win32":
            return
        try:
            import ctypes

            user32 = ctypes.windll.user32
            user32.keybd_event(vk_code, 0, 0, 0)
            user32.keybd_event(vk_code, 0, 0x0002, 0)
        except Exception:
            pass

    @staticmethod
    def open_windows_settings(uri: str) -> None:
        if sys.platform == "win32":
            try:
                os.startfile(uri)  # type: ignore[attr-defined]
            except OSError:
                pass

    @staticmethod
    def format_speed(bps: float) -> str:
        if bps >= 1024 * 1024:
            return f"{bps / (1024 * 1024):.1f}M"
        if bps >= 1024:
            return f"{bps / 1024:.0f}K"
        return f"{int(bps)}B"

    def compact_net_label(self) -> str:
        return f"↓{self.format_speed(self.net_down_bps)} ↑{self.format_speed(self.net_up_bps)}"

    def clear_ram(self, callback: Callable[[str], None]) -> None:
        def _run() -> None:
            gc.collect()
            trimmed = 0
            if sys.platform == "win32":
                try:
                    import ctypes

                    k32 = ctypes.windll.kernel32
                    psapi = ctypes.windll.psapi
                    proc = k32.GetCurrentProcess()
                    psapi.EmptyWorkingSet(proc)
                    trimmed = 1
                except Exception:
                    pass
            avail_gb = 0.0
            if psutil is not None:
                try:
                    avail_gb = psutil.virtual_memory().available / (1024**3)
                except Exception:
                    pass
            msg = f"RAM trimmed ({avail_gb:.1f} GB free)" if trimmed else f"GC done ({avail_gb:.1f} GB free)"
            callback(msg)

        threading.Thread(target=_run, daemon=True).start()

    def clear_storage(self, callback: Callable[[str], None]) -> None:
        def _run() -> None:
            freed = 0
            removed = 0
            now = time.time()
            targets = [Path(tempfile.gettempdir())]
            local_app = os.environ.get("LOCALAPPDATA")
            if local_app:
                targets.append(Path(local_app) / "Temp")
            seen: set[Path] = set()
            for root in targets:
                try:
                    real = root.resolve()
                except OSError:
                    continue
                if real in seen or not real.is_dir():
                    continue
                seen.add(real)
                for entry in real.iterdir():
                    try:
                        st = entry.stat()
                        # Only remove temp files older than 30 minutes to avoid touching active apps
                        if now - st.st_mtime < 1800:
                            continue
                        if entry.is_file():
                            sz = st.st_size
                            entry.unlink(missing_ok=True)
                            freed += sz
                            removed += 1
                    except OSError:
                        continue
            mb = freed / (1024 * 1024)
            callback(f"Freed {mb:.1f} MB ({removed} temp files)")

        threading.Thread(target=_run, daemon=True).start()


@dataclass
class TrackInfo:
    path: Path
    title: str


class LocalMusicLibrary:
    """Scans ~/Music recursively for local tracks."""

    def __init__(self, music_dir: Path | None = None) -> None:
        self.music_dir = music_dir or (Path.home() / "Music")
        self.tracks: list[TrackInfo] = []
        self.index: int = -1
        self.scan()

    def scan(self) -> list[TrackInfo]:
        found: list[TrackInfo] = []
        if self.music_dir.is_dir():
            for p in sorted(self.music_dir.rglob("*")):
                if p.is_file() and p.suffix.lower() in AUDIO_EXTS:
                    found.append(TrackInfo(path=p, title=p.stem))
                if len(found) >= 500:
                    break
        self.tracks = found
        if self.index >= len(self.tracks):
            self.index = 0 if self.tracks else -1
        return self.tracks

    @property
    def current(self) -> TrackInfo | None:
        if 0 <= self.index < len(self.tracks):
            return self.tracks[self.index]
        return None


class FocusEngine:
    """Pomodoro / Timer / Stopwatch engine."""

    def __init__(self) -> None:
        self.mode: str = "pomodoro"  # pomodoro | timer | stopwatch
        self.phase: str = "focus"  # focus | short | long
        self.running: bool = False
        self.remaining: float = 25 * 60.0
        self.total: float = 25 * 60.0
        self.elapsed: float = 0.0

    def set_mode(self, mode: str) -> None:
        self.mode = mode
        self.running = False
        self.reset()

    def set_pomodoro_phase(self, phase: str) -> None:
        self.mode = "pomodoro"
        self.phase = phase
        self.running = False
        mins = {"focus": 25, "short": 5, "long": 15}.get(phase, 25)
        self.total = mins * 60.0
        self.remaining = self.total

    def reset(self) -> None:
        self.running = False
        if self.mode == "pomodoro":
            self.set_pomodoro_phase(self.phase)
        elif self.mode == "timer":
            self.total = 300.0
            self.remaining = self.total
        else:
            self.elapsed = 0.0

    def toggle(self) -> None:
        self.running = not self.running

    def tick(self, dt: float) -> bool:
        """Advance timer. Returns True when countdown completes."""
        if not self.running:
            return False
        if self.mode == "stopwatch":
            self.elapsed += dt
            return False
        self.remaining = max(0.0, self.remaining - dt)
        if self.remaining <= 0.0:
            self.running = False
            return True
        return False

    def display_text(self) -> str:
        secs = int(self.elapsed if self.mode == "stopwatch" else math.ceil(self.remaining))
        m, s = divmod(max(0, secs), 60)
        return f"{m:02d}:{s:02d}"

    @property
    def progress(self) -> float:
        if self.mode == "stopwatch":
            return (self.elapsed % 60.0) / 60.0
        return 1.0 - (self.remaining / max(1.0, self.total))


class MiniGamesEngine:
    """3 mouse-native glass mini-games (Breaker, Flappy, Snake) — zero keyboard focus needed."""

    def __init__(self, scores: dict[str, int] | None = None) -> None:
        self.active_game: str = "breaker"  # breaker | flappy | snake
        self.scores: dict[str, int] = dict(scores or {"breaker": 0, "flappy": 0, "snake": 0})
        self.score: int = 0
        self.game_over: bool = False
        self.running: bool = False
        self.pointer_x: float = 0.5
        self.pointer_y: float = 0.5

        # Breaker state (normalized 0..1 arena)
        self.paddle_x: float = 0.5
        self.ball_x: float = 0.5
        self.ball_y: float = 0.72
        self.ball_vx: float = 0.42
        self.ball_vy: float = -0.56
        self.bricks: list[tuple[float, float, float, float]] = []

        # Flappy state
        self.bird_y: float = 0.5
        self.bird_vy: float = 0.0
        self.pipes: list[list[float]] = []

        # Snake state (16x10 grid)
        self.snake: list[tuple[int, int]] = [(8, 5), (7, 5), (6, 5)]
        self.food: tuple[int, int] = (12, 5)
        self._snake_accum: float = 0.0
        self.reset("breaker")

    def reset(self, game: str | None = None) -> None:
        if game is not None:
            self.active_game = game
        self.score = 0
        self.game_over = False
        self.running = True
        if self.active_game == "breaker":
            self.paddle_x = 0.5
            self.ball_x, self.ball_y = 0.5, 0.72
            self.ball_vx, self.ball_vy = 0.44, -0.58
            self.bricks = []
            for row in range(3):
                for col in range(6):
                    self.bricks.append((0.05 + col * 0.153, 0.10 + row * 0.11, 0.135, 0.075))
        elif self.active_game == "flappy":
            self.bird_y = 0.48
            self.bird_vy = -0.25
            self.pipes = [[0.78, 0.45, 0.0], [1.28, 0.58, 0.0]]
        else:
            self.snake = [(8, 5), (7, 5), (6, 5)]
            self.food = (random.randint(1, 14), random.randint(1, 8))
            self._snake_accum = 0.0

    def on_pointer_move(self, nx: float, ny: float) -> None:
        self.pointer_x = max(0.0, min(1.0, nx))
        self.pointer_y = max(0.0, min(1.0, ny))
        if self.active_game == "breaker":
            self.paddle_x = max(0.11, min(0.89, self.pointer_x))

    def on_click(self) -> None:
        if self.game_over or not self.running:
            self.reset(self.active_game)
            return
        if self.active_game == "flappy":
            self.bird_vy = -0.52

    def _record_score(self) -> None:
        if self.score > self.scores.get(self.active_game, 0):
            self.scores[self.active_game] = self.score

    def step(self, dt: float) -> None:
        if not self.running or self.game_over:
            return
        dt = min(dt, 0.04)
        if self.active_game == "breaker":
            self.ball_x += self.ball_vx * dt
            self.ball_y += self.ball_vy * dt
            if self.ball_x < 0.03:
                self.ball_x, self.ball_vx = 0.03, abs(self.ball_vx)
            elif self.ball_x > 0.97:
                self.ball_x, self.ball_vx = 0.97, -abs(self.ball_vx)
            if self.ball_y < 0.04:
                self.ball_y, self.ball_vy = 0.04, abs(self.ball_vy)
            # Paddle hit
            if self.ball_vy > 0 and 0.84 <= self.ball_y <= 0.91 and abs(self.ball_x - self.paddle_x) <= 0.12:
                self.ball_vy = -abs(self.ball_vy)
                self.ball_vx = max(-0.85, min(0.85, (self.ball_x - self.paddle_x) * 4.5))
            # Brick hit
            hit_idx = -1
            for i, (bx, by, bw, bh) in enumerate(self.bricks):
                if bx <= self.ball_x <= bx + bw and by <= self.ball_y <= by + bh:
                    hit_idx = i
                    break
            if hit_idx >= 0:
                self.bricks.pop(hit_idx)
                self.ball_vy = -self.ball_vy
                self.score += 10
                self._record_score()
                if not self.bricks:
                    self.reset("breaker")
            if self.ball_y > 0.99:
                self.game_over = True
        elif self.active_game == "flappy":
            self.bird_vy += 1.45 * dt
            self.bird_y += self.bird_vy * dt
            for pipe in self.pipes:
                pipe[0] -= 0.36 * dt
                if pipe[0] < -0.10:
                    pipe[0] = 1.05
                    pipe[1] = random.uniform(0.28, 0.72)
                    pipe[2] = 0.0
                if pipe[2] == 0.0 and pipe[0] < 0.24:
                    pipe[2] = 1.0
                    self.score += 1
                    self._record_score()
                if abs(pipe[0] - 0.24) < 0.065 and abs(self.bird_y - pipe[1]) > 0.16:
                    self.game_over = True
            if self.bird_y < 0.04 or self.bird_y > 0.96:
                self.game_over = True
        else:
            self._snake_accum += dt
            if self._snake_accum >= 0.13:
                self._snake_accum = 0.0
                hx, hy = self.snake[0]
                tx, ty = int(self.pointer_x * 16), int(self.pointer_y * 10)
                dx, dy = tx - hx, ty - hy
                if abs(dx) >= abs(dy):
                    step_x = 1 if dx > 0 else (-1 if dx < 0 else 1)
                    step_y = 0
                else:
                    step_x = 0
                    step_y = 1 if dy > 0 else (-1 if dy < 0 else 1)
                nx, ny = (hx + step_x) % 16, (hy + step_y) % 10
                if (nx, ny) in self.snake[:-1]:
                    self.game_over = True
                    return
                self.snake.insert(0, (nx, ny))
                if (nx, ny) == self.food:
                    self.score += 1
                    self._record_score()
                    self.food = (random.randint(0, 15), random.randint(0, 9))
                else:
                    self.snake.pop()
