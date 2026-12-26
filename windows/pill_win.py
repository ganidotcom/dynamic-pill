"""Native 60 FPS PySide6 + Win32 Optical Glass Desktop HUD for Windows 10/11."""

from __future__ import annotations

import math
import os
import sys
import time
from pathlib import Path
from typing import Callable

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, QUrl
from PySide6.QtGui import (
    QAction,
    QBrush,
    QColor,
    QConicalGradient,
    QDragEnterEvent,
    QDropEvent,
    QFont,
    QImage,
    QLinearGradient,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QWheelEvent,
)
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon, QWidget

try:
    from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer

    HAS_MULTIMEDIA = True
except Exception:  # pragma: no cover
    HAS_MULTIMEDIA = False

from src.config import ConfigStore
from src.spring import SpringBank
from src.themes import THEMES, GlassTheme, get_theme
from windows.win_services import (
    FocusEngine,
    LocalMusicLibrary,
    MiniGamesEngine,
    SystemService,
    get_windows_config_path,
    get_windows_wallpaper_path,
    is_startup_enabled,
    set_startup_enabled,
)

CANVAS_W = 540
CANVAS_H = 468
PILL_TOP_Y = 24.0
EXPANDED_W = 476.0
EXPANDED_H = 388.0
EXPANDED_R = 28.0


def _rgb(c: tuple[float, float, float], alpha: float = 1.0) -> QColor:
    return QColor(
        max(0, min(255, int(c[0] * 255))),
        max(0, min(255, int(c[1] * 255))),
        max(0, min(255, int(c[2] * 255))),
        max(0, min(255, int(alpha * 255))),
    )


class WallpaperBackdrop:
    """Loads and Gaussian-blurs the Windows desktop wallpaper for optical glass refraction."""

    def __init__(self, screen_w: int, screen_h: int) -> None:
        self.screen_w = max(1, screen_w)
        self.screen_h = max(1, screen_h)
        self.blurred_pixmap: QPixmap | None = None
        self.reload()

    def reload(self) -> None:
        wp = get_windows_wallpaper_path()
        if wp is None:
            self.blurred_pixmap = None
            return
        try:
            from PIL import Image, ImageFilter

            img = Image.open(wp).convert("RGB")
            # Cover-scale to screen dimensions then downscale-blur-upscale for fast creamy Gaussian blur
            iw, ih = img.size
            scale = max(self.screen_w / max(1, iw), self.screen_h / max(1, ih))
            nw, nh = int(iw * scale), int(ih * scale)
            img = img.resize((nw, nh), Image.Resampling.BILINEAR)
            left = max(0, (nw - self.screen_w) // 2)
            top = max(0, (nh - self.screen_h) // 2)
            img = img.crop((left, top, left + self.screen_w, top + self.screen_h))
            small = img.resize((max(64, self.screen_w // 4), max(64, self.screen_h // 4)), Image.Resampling.BILINEAR)
            small = small.filter(ImageFilter.GaussianBlur(radius=8))
            blurred = small.resize((self.screen_w, self.screen_h), Image.Resampling.BILINEAR)
            data = blurred.tobytes("raw", "RGB")
            qimg = QImage(data, self.screen_w, self.screen_h, self.screen_w * 3, QImage.Format.Format_RGB888).copy()
            self.blurred_pixmap = QPixmap.fromImage(qimg)
        except Exception:
            self.blurred_pixmap = None


class DynamicPillWindow(QWidget):
    """Frameless, always-on-top, non-focus-stealing optical glass HUD for Windows."""

    def __init__(
        self,
        initial_tab: str | None = None,
        initial_theme: str | None = None,
        reset_pos: bool = False,
    ) -> None:
        super().__init__(None)
        self.setWindowTitle("Dynamic Pill")
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setMouseTracking(True)
        self.setAcceptDrops(True)
        self.setFixedSize(CANVAS_W, CANVAS_H)

        self.config = ConfigStore(path=get_windows_config_path())
        if initial_tab in ("media", "controls", "focus", "games", "style"):
            self.config.set("active_tab", initial_tab)
        if initial_theme:
            self.config.set("theme", initial_theme)
        if reset_pos:
            self.config.set("custom_x", None)
            self.config.set("custom_y", None)

        self.sys_svc = SystemService()
        self.music_lib = LocalMusicLibrary()
        self.focus = FocusEngine()
        self.games = MiniGamesEngine(scores=self.config.get("game_scores"))

        self.player: Any = None
        self.audio_out: Any = None
        self.local_playing: bool = False
        if HAS_MULTIMEDIA:
            try:
                self.player = QMediaPlayer(self)
                self.audio_out = QAudioOutput(self)
                self.player.setAudioOutput(self.audio_out)
                self.audio_out.setVolume(0.8)
            except Exception:
                self.player = None

        # Screen geometry & wallpaper blur
        screen = QApplication.primaryScreen()
        geo = screen.geometry() if screen else QRectF(0, 0, 1920, 1080).toRect()
        avail = screen.availableGeometry() if screen else geo
        self.mon_x, self.mon_y, self.mon_w, self.mon_h = geo.x(), geo.y(), geo.width(), geo.height()
        self.avail_top = avail.y()
        self.avail_bottom = avail.y() + avail.height()
        self.wallpaper = WallpaperBackdrop(self.mon_w, self.mon_h)

        # State
        self.state: str = "compact"  # compact | expanded
        self.hovered: bool = False
        self.toast_text: str = ""
        self.toast_until: float = 0.0
        self.playlist_scroll: int = 0
        self._dragging: bool = False
        self._drag_moved: bool = False
        self._drag_start_global: QPointF = QPointF()
        self._drag_start_win: QPointF = QPointF()
        self._active_slider: str | None = None
        self._hitboxes: list[tuple[QRectF, Callable[[], None]]] = []
        self._sliders: list[tuple[str, QRectF, Callable[[float], None]]] = []
        self._game_rect: QRectF = QRectF()
        self._t0: float = time.monotonic()
        self._last_tick: float = self._t0
        self._hover_expand_timer = QTimer(self)
        self._hover_expand_timer.setSingleShot(True)
        self._hover_expand_timer.timeout.connect(self._on_hover_expand_fire)
        self._hover_collapse_timer = QTimer(self)
        self._hover_collapse_timer.setSingleShot(True)
        self._hover_collapse_timer.timeout.connect(self._on_hover_collapse_fire)

        # Window position & springs
        self.default_x = self.mon_x + (self.mon_w - CANVAS_W) // 2
        self.default_y = self.avail_top + 4 - int(PILL_TOP_Y)
        cx = self.config.get("custom_x")
        cy = self.config.get("custom_y")
        self.win_x = float(cx if cx is not None else self.default_x)
        self.win_y = float(cy if cy is not None else self.default_y)
        self._clamp_pos()

        cw, ch, cr = self._compact_target_dims()
        self.springs = SpringBank()
        self.springs.add("w", cw, stiffness=330.0, damping=28.0)
        self.springs.add("h", ch, stiffness=330.0, damping=28.0)
        self.springs.add("r", cr, stiffness=330.0, damping=28.0)
        self.springs.add("cx", self._target_pill_cx(cw), stiffness=340.0, damping=28.5)
        self.springs.add("wx", self.win_x, stiffness=290.0, damping=27.0)
        self.springs.add("wy", self.win_y, stiffness=290.0, damping=27.0)
        self.springs.add("hover", 0.0, stiffness=260.0, damping=24.0, precision=0.01)

        self.move(int(round(self.win_x)), int(round(self.win_y)))
        self._apply_win32_noactivate()
        self._setup_tray()

        # 60 FPS animation loop + 1s telemetry refresh
        self._frame_timer = QTimer(self)
        self._frame_timer.timeout.connect(self._on_frame)
        self._frame_timer.start(16)

        self._slow_timer = QTimer(self)
        self._slow_timer.timeout.connect(self._on_telemetry)
        self._slow_timer.start(1000)

    def _apply_win32_noactivate(self) -> None:
        if sys.platform != "win32":
            return
        try:
            import ctypes

            hwnd = int(self.winId())
            GWL_EXSTYLE = -20
            WS_EX_NOACTIVATE = 0x08000000
            WS_EX_TOOLWINDOW = 0x00000080
            user32 = ctypes.windll.user32
            style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
            user32.SetWindowLongW(hwnd, GWL_EXSTYLE, style | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW)
        except Exception:
            pass

    def _setup_tray(self) -> None:
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        pix = QPixmap(32, 32)
        pix.fill(Qt.GlobalColor.transparent)
        p = QPainter(pix)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setBrush(QColor(22, 36, 62))
        p.setPen(QPen(QColor(96, 165, 250), 2))
        p.drawRoundedRect(2, 8, 28, 16, 8, 8)
        p.setBrush(QColor(52, 211, 153))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(7, 13, 6, 6)
        p.end()

        self.tray = QSystemTrayIcon(pix, self)
        menu = QMenu()
        act_toggle = QAction("Toggle Pill", self)
        act_toggle.triggered.connect(self.toggle_expand)
        act_reset = QAction("Reset Position", self)
        act_reset.triggered.connect(self.reset_position)
        act_quit = QAction("Quit Dynamic Pill", self)
        act_quit.triggered.connect(QApplication.quit)
        menu.addAction(act_toggle)
        menu.addAction(act_reset)
        menu.addSeparator()
        menu.addAction(act_quit)
        self.tray.setContextMenu(menu)
        self.tray.setToolTip("Dynamic Pill HUD")
        self.tray.activated.connect(lambda r: self.toggle_expand() if r == QSystemTrayIcon.ActivationReason.Trigger else None)
        self.tray.show()

    def _theme(self) -> GlassTheme:
        return get_theme(str(self.config.get("theme")))

    def _edge_side(self) -> str:
        center_x = self.win_x + CANVAS_W * 0.5
        if center_x < self.mon_x + 150:
            return "left"
        if center_x > self.mon_x + self.mon_w - 150:
            return "right"
        return "center"

    def _is_vertical_compact(self) -> bool:
        mode = str(self.config.get("orientation_mode") or "auto")
        if mode == "vertical":
            return True
        if mode == "horizontal":
            return False
        return self._edge_side() in ("left", "right")

    def _compact_target_dims(self) -> tuple[float, float, float]:
        scale_map = {"compact": 0.88, "normal": 1.0, "large": 1.14}
        s = scale_map.get(str(self.config.get("compact_scale") or "normal"), 1.0)
        if self._is_vertical_compact():
            return (54.0 * s, 186.0 * s, 27.0 * s)
        w = 196.0
        if self.config.get("show_clock"):
            w += 52.0
        if self.config.get("show_battery") and self.sys_svc.has_battery:
            w += 38.0
        return (w * s, 40.0 * s, 20.0 * s)

    def _target_pill_cx(self, pill_w: float) -> float:
        side = self._edge_side()
        if side == "left":
            return 20.0 + pill_w * 0.5
        if side == "right":
            return CANVAS_W - 20.0 - pill_w * 0.5
        return CANVAS_W * 0.5

    def _clamp_pos(self) -> None:
        min_x = self.mon_x - 20
        max_x = self.mon_x + self.mon_w - CANVAS_W + 20
        min_y = self.avail_top - int(PILL_TOP_Y) + 2
        max_y = self.avail_bottom - 120
        self.win_x = max(min_x, min(max_x, self.win_x))
        self.win_y = max(min_y, min(max_y, self.win_y))

    def _pill_rect(self) -> QRectF:
        pw = self.springs["w"].value
        ph = self.springs["h"].value
        cx = self.springs["cx"].value
        return QRectF(cx - pw * 0.5, PILL_TOP_Y, pw, ph)

    def _sync_targets(self) -> None:
        if self.state == "expanded":
            tw, th, tr = EXPANDED_W, EXPANDED_H, EXPANDED_R
        else:
            tw, th, tr = self._compact_target_dims()
        self.springs.set_target("w", tw)
        self.springs.set_target("h", th)
        self.springs.set_target("r", tr)
        self.springs.set_target("cx", self._target_pill_cx(tw))

    def toggle_expand(self) -> None:
        self.state = "compact" if self.state == "expanded" else "expanded"
        self._sync_targets()

    def reset_position(self) -> None:
        self.win_x, self.win_y = float(self.default_x), float(self.default_y)
        self.springs.set_target("wx", self.win_x)
        self.springs.set_target("wy", self.win_y)
        self.config.set("custom_x", None)
        self.config.set("custom_y", None)
        self._sync_targets()
        self._show_toast("Docked to center")

    def _show_toast(self, text: str, duration: float = 2.6) -> None:
        self.toast_text = text
        self.toast_until = time.monotonic() + duration

    def _on_hover_expand_fire(self) -> None:
        if self.hovered and self.config.get("hover_expand") and self.state == "compact":
            self.state = "expanded"
            self._sync_targets()

    def _on_hover_collapse_fire(self) -> None:
        if not self.hovered and not self.config.get("pinned_open") and self.state == "expanded":
            self.state = "compact"
            self._sync_targets()

    def _on_telemetry(self) -> None:
        self.sys_svc.refresh_fast()
        if int(time.monotonic()) % 8 == 0:
            self.sys_svc.refresh_slow()

    def _on_frame(self) -> None:
        now = time.monotonic()
        dt = min(0.05, max(0.001, now - self._last_tick))
        self._last_tick = now

        if self.focus.tick(dt):
            self._show_toast("Focus session complete!")
        if self.state == "expanded" and self.config.get("active_tab") == "games":
            prev_best = dict(self.games.scores)
            self.games.step(dt)
            if self.games.scores != prev_best:
                self.config.set("game_scores", dict(self.games.scores))

        self.springs.step_all(dt)
        if not self._dragging:
            wx, wy = self.springs["wx"].value, self.springs["wy"].value
            if abs(wx - self.x()) > 0.5 or abs(wy - self.y()) > 0.5:
                self.move(int(round(wx)), int(round(wy)))
                self.win_x, self.win_y = wx, wy

        self.update()

    # ── Local Music Playback ───────────────────────────────────────────────
    def _play_track_index(self, idx: int) -> None:
        if not self.music_lib.tracks:
            return
        idx = idx % len(self.music_lib.tracks)
        self.music_lib.index = idx
        track = self.music_lib.current
        if track is None or self.player is None:
            return
        self.player.setSource(QUrl.fromLocalFile(str(track.path)))
        self.player.play()
        self.local_playing = True

    def _toggle_play_pause(self) -> None:
        if self.player is not None and self.music_lib.current is not None:
            if self.local_playing:
                self.player.pause()
                self.local_playing = False
            else:
                self.player.play()
                self.local_playing = True
        else:
            self.sys_svc.send_media_key(0xB3)  # VK_MEDIA_PLAY_PAUSE

    # ── Pointer / Drag / Scroll / Drop Events ──────────────────────────────
    def mouseMoveEvent(self, ev: QMouseEvent) -> None:
        pos = ev.position()
        pr = self._pill_rect()

        if self._active_slider is not None:
            for sid, srect, cb in self._sliders:
                if sid == self._active_slider:
                    frac = max(0.0, min(1.0, (pos.x() - srect.left()) / max(1.0, srect.width())))
                    cb(frac)
                    return

        if self._dragging:
            gpos = ev.globalPosition()
            dx = gpos.x() - self._drag_start_global.x()
            dy = gpos.y() - self._drag_start_global.y()
            if math.hypot(dx, dy) > 4.0:
                self._drag_moved = True
            tx = self._drag_start_win.x() + dx
            ty = self._drag_start_win.y() + dy
            # Elastic magnetic attraction near top-center dock
            if self.config.get("auto_dock_center"):
                dist = math.hypot(tx - self.default_x, ty - self.default_y)
                if dist < 96.0:
                    pull = 0.28 * (1.0 - dist / 96.0)
                    tx += (self.default_x - tx) * pull
                    ty += (self.default_y - ty) * pull
            self.win_x, self.win_y = tx, ty
            self._clamp_pos()
            self.springs.snap("wx", self.win_x)
            self.springs.snap("wy", self.win_y)
            self.move(int(round(self.win_x)), int(round(self.win_y)))
            self._sync_targets()
            return

        inside = pr.adjusted(-6, -6, 6, 6).contains(pos)
        if inside != self.hovered:
            self.hovered = inside
            self.springs.set_target("hover", 1.0 if inside else 0.0)
            if inside:
                self._hover_collapse_timer.stop()
                if self.config.get("hover_expand") and self.state == "compact":
                    self._hover_expand_timer.start(140)
            else:
                self._hover_expand_timer.stop()
                if self.state == "expanded" and not self.config.get("pinned_open"):
                    self._hover_collapse_timer.start(340)

        if self.state == "expanded" and self.config.get("active_tab") == "games" and self._game_rect.contains(pos):
            nx = (pos.x() - self._game_rect.left()) / max(1.0, self._game_rect.width())
            ny = (pos.y() - self._game_rect.top()) / max(1.0, self._game_rect.height())
            self.games.on_pointer_move(nx, ny)

    def leaveEvent(self, _ev: object) -> None:
        self.hovered = False
        self.springs.set_target("hover", 0.0)
        self._hover_expand_timer.stop()
        if self.state == "expanded" and not self.config.get("pinned_open"):
            self._hover_collapse_timer.start(360)

    def mousePressEvent(self, ev: QMouseEvent) -> None:
        pos = ev.position()
        pr = self._pill_rect()
        if not pr.contains(pos):
            return

        if ev.button() == Qt.MouseButton.MiddleButton:
            self._toggle_play_pause()
            return

        if ev.button() != Qt.MouseButton.LeftButton:
            return

        # Sliders first
        for sid, srect, cb in self._sliders:
            if srect.adjusted(-4, -6, 4, 6).contains(pos):
                self._active_slider = sid
                frac = max(0.0, min(1.0, (pos.x() - srect.left()) / max(1.0, srect.width())))
                cb(frac)
                return

        # Game canvas click
        if self.state == "expanded" and self.config.get("active_tab") == "games" and self._game_rect.contains(pos):
            self.games.on_click()
            return

        # Compact drag or expanded top-grip drag
        grip_rect = QRectF(pr.left(), pr.top(), pr.width(), 34.0)
        if self.state == "compact" or grip_rect.contains(pos):
            self._dragging = True
            self._drag_moved = False
            self._drag_start_global = ev.globalPosition()
            self._drag_start_win = QPointF(self.win_x, self.win_y)

    def mouseReleaseEvent(self, ev: QMouseEvent) -> None:
        pos = ev.position()
        if self._active_slider is not None:
            self._active_slider = None
            return

        was_dragged = self._drag_moved
        if self._dragging:
            self._dragging = False
            if was_dragged:
                if self.config.get("auto_dock_center") and math.hypot(self.win_x - self.default_x, self.win_y - self.default_y) < 96.0:
                    self.reset_position()
                else:
                    self.config.set("custom_x", int(round(self.win_x)))
                    self.config.set("custom_y", int(round(self.win_y)))
                    self._sync_targets()
                return

        # Click dispatch
        if self.state == "compact":
            if self._pill_rect().contains(pos):
                self.toggle_expand()
            return

        for rect, cb in reversed(self._hitboxes):
            if rect.contains(pos):
                cb()
                return

    def mouseDoubleClickEvent(self, ev: QMouseEvent) -> None:
        pr = self._pill_rect()
        if QRectF(pr.left(), pr.top(), pr.width(), 34.0).contains(ev.position()):
            self.reset_position()

    def wheelEvent(self, ev: QWheelEvent) -> None:
        delta = 1 if ev.angleDelta().y() > 0 else -1
        if self.state == "compact":
            if ev.modifiers() & Qt.KeyboardModifier.ShiftModifier:
                self.sys_svc.set_brightness(self.sys_svc.brightness + delta * 5)
                self._show_toast(f"Brightness {self.sys_svc.brightness}%", 1.4)
            else:
                self.sys_svc.set_volume(self.sys_svc.volume + delta * 4)
                self._show_toast(f"Volume {self.sys_svc.volume}%", 1.4)
        elif self.config.get("active_tab") == "media":
            max_scroll = max(0, len(self.music_lib.tracks) - 5)
            self.playlist_scroll = max(0, min(max_scroll, self.playlist_scroll - delta))

    def dragEnterEvent(self, ev: QDragEnterEvent) -> None:
        if ev.mimeData().hasUrls():
            ev.acceptProposedAction()
            if self.state == "compact":
                self.state = "expanded"
                self.config.set("active_tab", "focus")
                self._sync_targets()

    def dropEvent(self, ev: QDropEvent) -> None:
        items = list(self.config.get("shelf_items") or [])
        for url in ev.mimeData().urls():
            path_str = url.toLocalFile()
            if path_str and path_str not in items:
                items.insert(0, path_str)
        self.config.set("shelf_items", items[:12])
        self._show_toast("Added to Drop Shelf")

    # ── Painting ───────────────────────────────────────────────────────────
    def paintEvent(self, _ev: object) -> None:
        self._hitboxes.clear()
        self._sliders.clear()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

        pr = self._pill_rect()
        rad = min(self.springs["r"].value, pr.height() * 0.5, pr.width() * 0.5)
        theme = self._theme()
        now = time.monotonic() - self._t0
        hover_amt = self.springs["hover"].value

        # 1. Orbiting Gemini-style hover comet glow (fits strictly inside PILL_TOP_Y=24 headroom)
        if self.config.get("hover_glow") and hover_amt > 0.02:
            self._paint_orbit_glow(p, pr, rad, theme, now, hover_amt)

        # 2. Pill glass body (wallpaper optical blur + smoked tint + optional diagonal colour gradient)
        path = QPainterPath()
        path.addRoundedRect(pr, rad, rad)
        p.save()
        p.setClipPath(path)

        opacity = float(self.config.get("glass_opacity") or 0.84)
        blur_on = bool(self.config.get("backdrop_blur"))

        if blur_on and self.wallpaper.blurred_pixmap is not None:
            src_x = int(self.win_x - self.mon_x + pr.left())
            src_y = int(self.win_y - self.mon_y + pr.top())
            p.setOpacity(0.92)
            p.drawPixmap(pr.toRect(), self.wallpaper.blurred_pixmap, QRectF(src_x, src_y, pr.width(), pr.height()).toRect())
            p.setOpacity(1.0)
            tint_alpha = max(0.32, min(0.88, opacity * 0.78 + theme.tint_bias * 0.35))
        else:
            tint_alpha = max(0.18, min(0.96, opacity))

        p.fillRect(pr, _rgb(theme.tint_rgb, tint_alpha))

        if self.config.get("pill_gradient"):
            grad = QLinearGradient(pr.topLeft(), pr.bottomRight())
            g_str = max(0.12, theme.gradient_strength * 0.85)
            grad.setColorAt(0.0, _rgb(theme.swatch_a, g_str))
            grad.setColorAt(0.55, _rgb(theme.tint_rgb, 0.06))
            grad.setColorAt(1.0, _rgb(theme.swatch_b, g_str))
            p.fillRect(pr, QBrush(grad))

        # Subtle top specular highlight
        spec = QLinearGradient(pr.left(), pr.top(), pr.left(), pr.top() + pr.height() * 0.35)
        spec.setColorAt(0.0, QColor(255, 255, 255, 34))
        spec.setColorAt(1.0, QColor(255, 255, 255, 0))
        p.fillRect(pr, QBrush(spec))

        # 3. Foreground UI
        if self.state == "compact" and pr.height() < 220:
            self._paint_compact(p, pr, theme)
        else:
            self._paint_expanded(p, pr, theme, now)

        p.restore()

        # 4. Crisp glass rim border
        p.setPen(QPen(_rgb(theme.rim_rgb, 0.42 + 0.25 * hover_amt), 1.35))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(pr, rad, rad)
        p.end()

    def _paint_orbit_glow(
        self, p: QPainter, pr: QRectF, rad: float, theme: GlassTheme, now: float, hover_amt: float
    ) -> None:
        angle = (now * 145.0) % 360.0
        for spread, alpha in ((14.0, 0.14), (9.0, 0.28), (4.5, 0.55)):
            g = QConicalGradient(pr.center(), -angle)
            g.setColorAt(0.0, _rgb(theme.accent_rgb, 0.0))
            g.setColorAt(0.06, _rgb(theme.rim_rgb, alpha * hover_amt))
            g.setColorAt(0.22, _rgb(theme.swatch_a, alpha * 0.85 * hover_amt))
            g.setColorAt(0.40, _rgb(theme.swatch_b, alpha * 0.35 * hover_amt))
            g.setColorAt(0.56, _rgb(theme.accent_rgb, 0.0))
            g.setColorAt(1.0, _rgb(theme.accent_rgb, 0.0))
            p.setPen(QPen(QBrush(g), spread, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(pr.adjusted(-spread * 0.35, -spread * 0.35, spread * 0.35, spread * 0.35), rad + spread * 0.35, rad + spread * 0.35)

    def _paint_compact(self, p: QPainter, pr: QRectF, theme: GlassTheme) -> None:
        p.setPen(QColor(244, 247, 252))
        if self._is_vertical_compact():
            p.setFont(QFont("Segoe UI", 8, QFont.Weight.DemiBold))
            p.drawText(QRectF(pr.left(), pr.top() + 14, pr.width(), 22), Qt.AlignmentFlag.AlignCenter, f"↓{self.sys_svc.format_speed(self.sys_svc.net_down_bps)}")
            p.drawText(QRectF(pr.left(), pr.top() + 38, pr.width(), 22), Qt.AlignmentFlag.AlignCenter, f"↑{self.sys_svc.format_speed(self.sys_svc.net_up_bps)}")
            if self.sys_svc.has_battery:
                p.setPen(_rgb(theme.accent_rgb, 0.95))
                p.drawText(QRectF(pr.left(), pr.bottom() - 36, pr.width(), 22), Qt.AlignmentFlag.AlignCenter, f"{self.sys_svc.battery_pct}%")
            return

        x = pr.left() + 14.0
        cy = pr.center().y()
        if self.config.get("show_status_dots"):
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(52, 211, 153) if self.sys_svc.wifi_connected else QColor(248, 113, 113))
            p.drawEllipse(QPointF(x + 4, cy), 4.0, 4.0)
            x += 16.0

        p.setPen(QColor(244, 247, 252))
        p.setFont(QFont("Segoe UI", 9, QFont.Weight.DemiBold))
        if time.monotonic() < self.toast_until and self.toast_text:
            p.drawText(QRectF(x, pr.top(), pr.right() - x - 12, pr.height()), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignCenter, self.toast_text)
            return

        parts: list[str] = []
        if self.config.get("show_net_speed"):
            parts.append(self.sys_svc.compact_net_label())
        if self.config.get("show_clock"):
            parts.append(time.strftime("%H:%M"))
        if self.focus.running:
            parts.append(self.focus.display_text())
        if not parts:
            parts.append("Dynamic Pill")
        p.drawText(QRectF(x, pr.top(), pr.right() - x - (46 if self.config.get("show_battery") and self.sys_svc.has_battery else 14), pr.height()), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, "  ·  ".join(parts))

        if self.config.get("show_battery") and self.sys_svc.has_battery:
            p.setPen(_rgb(theme.accent_rgb, 0.95))
            p.drawText(QRectF(pr.right() - 48, pr.top(), 38, pr.height()), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight, f"{self.sys_svc.battery_pct}%")

    def _draw_chip(self, p: QPainter, rect: QRectF, label: str, active: bool, theme: GlassTheme, on_click: Callable[[], None]) -> None:
        self._hitboxes.append((rect, on_click))
        bg = _rgb(theme.accent_rgb, 0.36) if active else QColor(255, 255, 255, 22)
        border = _rgb(theme.rim_rgb, 0.65) if active else QColor(255, 255, 255, 34)
        p.setBrush(bg)
        p.setPen(QPen(border, 1.0))
        p.drawRoundedRect(rect, rect.height() * 0.45, rect.height() * 0.45)
        p.setPen(QColor(250, 252, 255) if active else QColor(208, 218, 232))
        p.setFont(QFont("Segoe UI", 8, QFont.Weight.DemiBold if active else QFont.Weight.Normal))
        p.drawText(rect, Qt.AlignmentFlag.AlignCenter, label)

    def _draw_slider(self, p: QPainter, sid: str, rect: QRectF, frac: float, theme: GlassTheme, on_change: Callable[[float], None]) -> None:
        self._sliders.append((sid, rect, on_change))
        cy = rect.center().y()
        track = QRectF(rect.left(), cy - 3.5, rect.width(), 7.0)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(255, 255, 255, 32))
        p.drawRoundedRect(track, 3.5, 3.5)
        fill_w = max(7.0, rect.width() * max(0.0, min(1.0, frac)))
        p.setBrush(_rgb(theme.accent_rgb, 0.92))
        p.drawRoundedRect(QRectF(track.left(), track.top(), fill_w, 7.0), 3.5, 3.5)
        p.setBrush(QColor(255, 255, 255))
        p.drawEllipse(QPointF(track.left() + fill_w, cy), 6.5, 6.5)

    def _paint_expanded(self, p: QPainter, pr: QRectF, theme: GlassTheme, now: float) -> None:
        # Top grip bar
        grip = QRectF(pr.center().x() - 22, pr.top() + 8, 44, 4)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(255, 255, 255, 72))
        p.drawRoundedRect(grip, 2, 2)

        # Pin & Close chips
        pinned = bool(self.config.get("pinned_open"))
        self._draw_chip(p, QRectF(pr.right() - 78, pr.top() + 12, 34, 20), "Pin", pinned, theme, lambda: self.config.set("pinned_open", not pinned))
        self._draw_chip(p, QRectF(pr.right() - 40, pr.top() + 12, 24, 20), "×", False, theme, self.toggle_expand)

        # Toast banner
        if time.monotonic() < self.toast_until and self.toast_text:
            p.setPen(_rgb(theme.rim_rgb, 0.95))
            p.setFont(QFont("Segoe UI", 8, QFont.Weight.DemiBold))
            p.drawText(QRectF(pr.left() + 16, pr.top() + 11, 220, 20), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, self.toast_text)

        # 5-tab bar
        tabs = [("media", "Media"), ("controls", "Controls"), ("focus", "Focus"), ("games", "Games"), ("style", "Style")]
        active_tab = str(self.config.get("active_tab") or "media")
        tab_y = pr.top() + 40
        tab_w = (pr.width() - 32 - 24) / len(tabs)
        for i, (tid, tlabel) in enumerate(tabs):
            r = QRectF(pr.left() + 16 + i * (tab_w + 6), tab_y, tab_w, 26)
            self._draw_chip(p, r, tlabel, tid == active_tab, theme, lambda t=tid: self.config.set("active_tab", t))

        body = QRectF(pr.left() + 16, tab_y + 36, pr.width() - 32, pr.bottom() - (tab_y + 50))
        if active_tab == "media":
            self._paint_tab_media(p, body, theme, now)
        elif active_tab == "controls":
            self._paint_tab_controls(p, body, theme)
        elif active_tab == "focus":
            self._paint_tab_focus(p, body, theme)
        elif active_tab == "games":
            self._paint_tab_games(p, body, theme)
        else:
            self._paint_tab_style(p, body, theme)

    def _paint_tab_media(self, p: QPainter, b: QRectF, theme: GlassTheme, now: float) -> None:
        cur = self.music_lib.current
        title = cur.title if cur else "Windows Media / Local ~/Music"
        p.setPen(QColor(246, 249, 255))
        p.setFont(QFont("Segoe UI", 11, QFont.Weight.Bold))
        p.drawText(QRectF(b.left(), b.top(), b.width(), 24), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, title[:42])

        # 24-band reactive spectrum
        bars = 24
        bw = (b.width() - (bars - 1) * 3) / bars
        for i in range(bars):
            amp = (0.30 + 0.65 * abs(math.sin(now * 4.5 + i * 0.42))) if self.local_playing else 0.14
            bh = 34.0 * amp
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(_rgb(theme.accent_rgb, 0.55 + 0.4 * amp))
            p.drawRoundedRect(QRectF(b.left() + i * (bw + 3), b.top() + 64 - bh, bw, bh), 2.5, 2.5)

        # Transport controls
        btn_y = b.top() + 76
        self._draw_chip(p, QRectF(b.left(), btn_y, 76, 28), "Prev", False, theme, lambda: self._play_track_index(self.music_lib.index - 1) if self.music_lib.tracks else self.sys_svc.send_media_key(0xB1))
        self._draw_chip(p, QRectF(b.left() + 84, btn_y, 92, 28), "Pause" if self.local_playing else "Play", self.local_playing, theme, self._toggle_play_pause)
        self._draw_chip(p, QRectF(b.left() + 184, btn_y, 76, 28), "Next", False, theme, lambda: self._play_track_index(self.music_lib.index + 1) if self.music_lib.tracks else self.sys_svc.send_media_key(0xB0))
        self._draw_chip(p, QRectF(b.right() - 88, btn_y, 88, 28), "Rescan", False, theme, lambda: (self.music_lib.scan(), self._show_toast(f"{len(self.music_lib.tracks)} tracks")))

        # Local ~/Music playlist
        list_y = btn_y + 40
        p.setPen(QColor(180, 194, 214))
        p.setFont(QFont("Segoe UI", 8, QFont.Weight.DemiBold))
        p.drawText(QRectF(b.left(), list_y, b.width(), 18), Qt.AlignmentFlag.AlignLeft, f"LOCAL PLAYLIST ({len(self.music_lib.tracks)} songs in ~/Music)")
        if not self.music_lib.tracks:
            p.setPen(QColor(156, 168, 188))
            p.drawText(QRectF(b.left(), list_y + 28, b.width(), 40), Qt.AlignmentFlag.AlignCenter, "Drop audio files into ~/Music and click Rescan")
            return
        for row in range(5):
            idx = self.playlist_scroll + row
            if idx >= len(self.music_lib.tracks):
                break
            tr = self.music_lib.tracks[idx]
            rr = QRectF(b.left(), list_y + 22 + row * 28, b.width(), 24)
            is_cur = idx == self.music_lib.index
            self._draw_chip(p, rr, f"{'▶ ' if is_cur else ''}{tr.title[:48]}", is_cur, theme, lambda i=idx: self._play_track_index(i))

    def _paint_tab_controls(self, p: QPainter, b: QRectF, theme: GlassTheme) -> None:
        # Volume slider
        p.setPen(QColor(228, 236, 248))
        p.setFont(QFont("Segoe UI", 9, QFont.Weight.DemiBold))
        p.drawText(QRectF(b.left(), b.top(), 110, 22), Qt.AlignmentFlag.AlignVCenter, f"Volume  {self.sys_svc.volume}%")
        self._draw_slider(p, "vol", QRectF(b.left() + 114, b.top(), b.width() - 178, 22), self.sys_svc.volume / 100.0, theme, lambda f: self.sys_svc.set_volume(int(f * 100)))
        self._draw_chip(p, QRectF(b.right() - 56, b.top(), 56, 22), "Mute" if not self.sys_svc.muted else "Unmute", self.sys_svc.muted, theme, self.sys_svc.toggle_mute)

        # Brightness slider
        by = b.top() + 34
        blbl = f"Bright  {self.sys_svc.brightness}%" if self.sys_svc.brightness_available else "Bright  N/A"
        p.setPen(QColor(228, 236, 248))
        p.drawText(QRectF(b.left(), by, 110, 22), Qt.AlignmentFlag.AlignVCenter, blbl)
        self._draw_slider(p, "bri", QRectF(b.left() + 114, by, b.width() - 114, 22), self.sys_svc.brightness / 100.0, theme, lambda f: self.sys_svc.set_brightness(int(5 + f * 95)))

        # Quick toggles & 1-click cleaners
        qy = by + 36
        qw = (b.width() - 18) / 4
        self._draw_chip(p, QRectF(b.left(), qy, qw, 30), self.sys_svc.wifi_name[:12], self.sys_svc.wifi_connected, theme, lambda: self.sys_svc.open_windows_settings("ms-settings:network-wifi"))
        self._draw_chip(p, QRectF(b.left() + (qw + 6), qy, qw, 30), "Bluetooth", False, theme, lambda: self.sys_svc.open_windows_settings("ms-settings:bluetooth"))
        self._draw_chip(p, QRectF(b.left() + 2 * (qw + 6), qy, qw, 30), "Clear RAM", False, theme, lambda: self.sys_svc.clear_ram(self._show_toast))
        self._draw_chip(p, QRectF(b.left() + 3 * (qw + 6), qy, qw, 30), "Clear Temp", False, theme, lambda: self.sys_svc.clear_storage(self._show_toast))

        # Circular CPU / RAM / Battery gauges
        gy = qy + 52
        gauges = [
            ("CPU", self.sys_svc.cpu_pct, f"{int(self.sys_svc.cpu_pct)}%"),
            ("RAM", self.sys_svc.ram_pct, f"{int(self.sys_svc.ram_pct)}%"),
            ("BAT", float(self.sys_svc.battery_pct), f"{self.sys_svc.battery_pct}%" if self.sys_svc.has_battery else "AC"),
        ]
        slot_w = b.width() / 3
        for i, (lbl, pct, val_txt) in enumerate(gauges):
            cx = b.left() + slot_w * (i + 0.5)
            cy = gy + 44
            gr = QRectF(cx - 34, cy - 34, 68, 68)
            p.setPen(QPen(QColor(255, 255, 255, 28), 6.0))
            p.drawArc(gr, 0, 360 * 16)
            p.setPen(QPen(_rgb(theme.accent_rgb, 0.95), 6.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.drawArc(gr, 90 * 16, -int(360 * 16 * max(0.0, min(1.0, pct / 100.0))))
            p.setPen(QColor(246, 250, 255))
            p.setFont(QFont("Segoe UI", 10, QFont.Weight.Bold))
            p.drawText(gr, Qt.AlignmentFlag.AlignCenter, val_txt)
            p.setPen(QColor(175, 190, 212))
            p.setFont(QFont("Segoe UI", 8))
            p.drawText(QRectF(cx - 34, cy + 40, 68, 18), Qt.AlignmentFlag.AlignCenter, lbl)

        # Live Net Speed footer
        p.setPen(_rgb(theme.rim_rgb, 0.92))
        p.setFont(QFont("Segoe UI", 9, QFont.Weight.DemiBold))
        p.drawText(QRectF(b.left(), b.bottom() - 24, b.width(), 20), Qt.AlignmentFlag.AlignCenter, f"Network:  {self.sys_svc.compact_net_label()}")

    def _paint_tab_focus(self, p: QPainter, b: QRectF, theme: GlassTheme) -> None:
        # Mode pills
        for i, (m, lbl) in enumerate([("pomodoro", "Pomodoro"), ("timer", "5m Timer"), ("stopwatch", "Stopwatch")]):
            self._draw_chip(p, QRectF(b.left() + i * 96, b.top(), 88, 24), lbl, self.focus.mode == m, theme, lambda md=m: self.focus.set_mode(md))

        # Big timer display
        p.setPen(QColor(248, 250, 255))
        p.setFont(QFont("Segoe UI", 28, QFont.Weight.Bold))
        p.drawText(QRectF(b.left(), b.top() + 34, b.width(), 54), Qt.AlignmentFlag.AlignCenter, self.focus.display_text())

        # Start / Reset / Phases
        by = b.top() + 94
        self._draw_chip(p, QRectF(b.center().x() - 96, by, 90, 28), "Pause" if self.focus.running else "Start", self.focus.running, theme, self.focus.toggle)
        self._draw_chip(p, QRectF(b.center().x() + 6, by, 90, 28), "Reset", False, theme, self.focus.reset)

        # Drop Shelf
        sy = by + 44
        p.setPen(QColor(180, 194, 214))
        p.setFont(QFont("Segoe UI", 8, QFont.Weight.DemiBold))
        p.drawText(QRectF(b.left(), sy, b.width() - 60, 18), Qt.AlignmentFlag.AlignLeft, "DROP SHELF (drag files onto pill)")
        self._draw_chip(p, QRectF(b.right() - 56, sy - 2, 56, 20), "Clear", False, theme, lambda: self.config.set("shelf_items", []))

        items = list(self.config.get("shelf_items") or [])
        if not items:
            p.setPen(QColor(150, 164, 184))
            p.drawText(QRectF(b.left(), sy + 32, b.width(), 50), Qt.AlignmentFlag.AlignCenter, "Drag & drop any file here to pin it for quick access")
        else:
            for idx, fpath in enumerate(items[:4]):
                rr = QRectF(b.left(), sy + 24 + idx * 28, b.width(), 24)
                name = Path(fpath).name
                self._draw_chip(p, rr, name[:50], False, theme, lambda fp=fpath: os.startfile(fp) if sys.platform == "win32" and Path(fp).exists() else None)  # type: ignore[attr-defined]

    def _paint_tab_games(self, p: QPainter, b: QRectF, theme: GlassTheme) -> None:
        for i, (gid, glbl) in enumerate([("breaker", "Breaker"), ("flappy", "Flappy"), ("snake", "Snake")]):
            self._draw_chip(p, QRectF(b.left() + i * 94, b.top(), 86, 24), glbl, self.games.active_game == gid, theme, lambda g=gid: self.games.reset(g))
        best = self.games.scores.get(self.games.active_game, 0)
        p.setPen(QColor(235, 242, 252))
        p.setFont(QFont("Segoe UI", 9, QFont.Weight.DemiBold))
        p.drawText(QRectF(b.right() - 150, b.top(), 150, 24), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight, f"Score {self.games.score} · Best {best}")

        arena = QRectF(b.left(), b.top() + 34, b.width(), b.height() - 38)
        self._game_rect = arena
        p.setBrush(QColor(8, 12, 22, 130))
        p.setPen(QPen(QColor(255, 255, 255, 36), 1.0))
        p.drawRoundedRect(arena, 14, 14)

        def ax(nx: float) -> float:
            return arena.left() + nx * arena.width()

        def ay(ny: float) -> float:
            return arena.top() + ny * arena.height()

        p.setPen(Qt.PenStyle.NoPen)
        if self.games.active_game == "breaker":
            for bx, by, bw, bh in self.games.bricks:
                p.setBrush(_rgb(theme.accent_rgb, 0.85))
                p.drawRoundedRect(QRectF(ax(bx), ay(by), bw * arena.width(), bh * arena.height()), 4, 4)
            p.setBrush(QColor(245, 248, 255))
            p.drawRoundedRect(QRectF(ax(self.games.paddle_x - 0.11), ay(0.87), 0.22 * arena.width(), 8), 4, 4)
            p.setBrush(_rgb(theme.rim_rgb, 1.0))
            p.drawEllipse(QPointF(ax(self.games.ball_x), ay(self.games.ball_y)), 6.0, 6.0)
        elif self.games.active_game == "flappy":
            p.setBrush(_rgb(theme.accent_rgb, 0.80))
            for px, gap_y, _ in self.games.pipes:
                pw = 0.08 * arena.width()
                p.drawRoundedRect(QRectF(ax(px) - pw * 0.5, arena.top(), pw, max(4.0, (gap_y - 0.16) * arena.height())), 4, 4)
                bot_y = ay(gap_y + 0.16)
                p.drawRoundedRect(QRectF(ax(px) - pw * 0.5, bot_y, pw, max(4.0, arena.bottom() - bot_y)), 4, 4)
            p.setBrush(QColor(250, 224, 90))
            p.drawEllipse(QPointF(ax(0.24), ay(self.games.bird_y)), 8.0, 8.0)
        else:
            cw, ch = arena.width() / 16.0, arena.height() / 10.0
            fx, fy = self.games.food
            p.setBrush(QColor(248, 113, 113))
            p.drawEllipse(QRectF(arena.left() + fx * cw + 3, arena.top() + fy * ch + 3, cw - 6, ch - 6))
            for i, (sx, sy) in enumerate(self.games.snake):
                p.setBrush(_rgb(theme.accent_rgb, 1.0 if i == 0 else 0.72))
                p.drawRoundedRect(QRectF(arena.left() + sx * cw + 2, arena.top() + sy * ch + 2, cw - 4, ch - 4), 4, 4)

        if self.games.game_over:
            p.setPen(QColor(255, 255, 255))
            p.setFont(QFont("Segoe UI", 12, QFont.Weight.Bold))
            p.drawText(arena, Qt.AlignmentFlag.AlignCenter, "Game Over — Click to Restart")

    def _paint_tab_style(self, p: QPainter, b: QRectF, theme: GlassTheme) -> None:
        # 14 Theme swatches (2 rows x 7)
        sw = (b.width() - 6 * 6) / 7
        for i, th in enumerate(THEMES):
            row, col = divmod(i, 7)
            rr = QRectF(b.left() + col * (sw + 6), b.top() + row * 34, sw, 28)
            self._hitboxes.append((rr, lambda tid=th.id: self.config.set("theme", tid)))
            grad = QLinearGradient(rr.topLeft(), rr.bottomRight())
            grad.setColorAt(0.0, _rgb(th.swatch_a, 0.95))
            grad.setColorAt(1.0, _rgb(th.swatch_b, 0.95))
            p.setBrush(QBrush(grad))
            p.setPen(QPen(QColor(255, 255, 255, 235 if th.id == theme.id else 55), 2.0 if th.id == theme.id else 1.0))
            p.drawRoundedRect(rr, 8, 8)
            p.setPen(QColor(255, 255, 255))
            p.setFont(QFont("Segoe UI", 7, QFont.Weight.DemiBold))
            p.drawText(rr, Qt.AlignmentFlag.AlignCenter, th.label[:7])

        # Opacity slider
        oy = b.top() + 78
        op = float(self.config.get("glass_opacity") or 0.84)
        p.setPen(QColor(228, 236, 248))
        p.setFont(QFont("Segoe UI", 9, QFont.Weight.DemiBold))
        p.drawText(QRectF(b.left(), oy, 100, 22), Qt.AlignmentFlag.AlignVCenter, f"Opacity {int(op * 100)}%")
        self._draw_slider(p, "opacity", QRectF(b.left() + 104, oy, b.width() - 104, 22), (op - 0.25) / 0.75, theme, lambda f: self.config.set("glass_opacity", round(0.25 + f * 0.75, 2)))

        # Orientation & Size row
        ry = oy + 34
        modes = [("auto", "Auto"), ("horizontal", "Horiz"), ("vertical", "Vert")]
        for i, (m, lbl) in enumerate(modes):
            self._draw_chip(p, QRectF(b.left() + i * 66, ry, 60, 24), lbl, self.config.get("orientation_mode") == m, theme, lambda mv=m: (self.config.set("orientation_mode", mv), self._sync_targets()))
        sizes = [("compact", "S"), ("normal", "M"), ("large", "L")]
        for i, (sz, lbl) in enumerate(sizes):
            self._draw_chip(p, QRectF(b.right() - 126 + i * 44, ry, 38, 24), lbl, self.config.get("compact_scale") == sz, theme, lambda sv=sz: (self.config.set("compact_scale", sv), self._sync_targets()))

        # Toggle grid (2 rows x 4)
        toggles: list[tuple[str, bool, Callable[[], None]]] = [
            ("Net", bool(self.config.get("show_net_speed")), lambda: self.config.set("show_net_speed", not self.config.get("show_net_speed"))),
            ("Clock", bool(self.config.get("show_clock")), lambda: self.config.set("show_clock", not self.config.get("show_clock"))),
            ("Hover" if self.config.get("hover_expand") else "Click", bool(self.config.get("hover_expand")), lambda: self.config.set("hover_expand", not self.config.get("hover_expand"))),
            ("Glow", bool(self.config.get("hover_glow")), lambda: self.config.set("hover_glow", not self.config.get("hover_glow"))),
            ("Blur", bool(self.config.get("backdrop_blur")), lambda: self.config.set("backdrop_blur", not self.config.get("backdrop_blur"))),
            ("Grad", bool(self.config.get("pill_gradient")), lambda: self.config.set("pill_gradient", not self.config.get("pill_gradient"))),
            ("Dock", bool(self.config.get("auto_dock_center")), lambda: self.config.set("auto_dock_center", not self.config.get("auto_dock_center"))),
            ("Startup", is_startup_enabled(), lambda: self._show_toast("Startup updated") if set_startup_enabled(not is_startup_enabled()) else None),
        ]
        tw = (b.width() - 18) / 4
        for idx, (lbl, val, cb) in enumerate(toggles):
            r, c = divmod(idx, 4)
            self._draw_chip(p, QRectF(b.left() + c * (tw + 6), ry + 36 + r * 32, tw, 26), lbl, val, theme, cb)
