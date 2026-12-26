"""Main XWayland RGBA Morphing Window combining OpticalGlassGLArea + Cairo Vector HUD."""

from __future__ import annotations

import datetime
import math
import os
import time
from dataclasses import dataclass
from typing import Callable

import cairo
import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, Gio, GLib, Graphene, Gtk  # noqa: E402

from src.config import ConfigStore
from src.services.audio import AudioService
from src.services.games import MiniGamesEngine
from src.services.hardware_osd import HardwareService
from src.services.local_music import LocalMusicService
from src.services.mpris import MprisService
from src.services.productivity import ProductivityService
from src.spring import SpringBank
from src.themes import THEME_IDS, THEMES, GlassTheme, get_theme
from src.ui import icons
from src.wallpaper_glass import OpticalGlassGLArea, WallpaperMonitor
from src.x11_bridge import X11Bridge

CANVAS_W = 560
CANVAS_H = 484
PILL_TOP_Y = 24.0


@dataclass
class HitBox:
    box_id: str
    x: float
    y: float
    w: float
    h: float
    on_click: Callable[[float, float], None] | None = None
    on_drag: Callable[[float, float], None] | None = None
    on_scroll: Callable[[float], None] | None = None
    drag_file_path: str = ""

    def contains(self, px: float, py: float) -> bool:
        return self.x <= px <= (self.x + self.w) and self.y <= py <= (self.y + self.h)


class PillWindow(Gtk.ApplicationWindow):
    """Always-on-top click-through morphing Dynamic Pill desktop HUD."""

    def __init__(self, app: Gtk.Application, config: ConfigStore) -> None:
        super().__init__(application=app, title="Dynamic Pill")
        self._ready: bool = False
        self.config = config
        self.x11 = X11Bridge()

        self.set_decorated(False)
        self.set_resizable(False)
        self.set_can_focus(False)
        self.set_focusable(False)
        self.set_default_size(CANVAS_W, CANVAS_H)

        # Query active monitor geometry & HiDPI scale (+ live hotplug tracking)
        self.mon_x = 0
        self.mon_y = 0
        self.screen_w = 1536
        self.screen_h = 864
        self.scale_factor = 2
        self._monitors_model: Gio.ListModel | None = None
        self._monitors_sig_id: int = 0
        self._mon_prop_sigs: list[tuple[Gdk.Monitor, int]] = []

        saved_x = self.config.get("custom_x")
        saved_y = self.config.get("custom_y")
        if isinstance(saved_x, (int, float)) and isinstance(saved_y, (int, float)):
            self._sync_monitor_for_point(
                int(saved_x) + CANVAS_W // 2,
                int(saved_y) + int(PILL_TOP_Y) + 19,
            )
            self.win_x = int(saved_x)
            self.win_y = int(saved_y)
        else:
            self._sync_monitor_geometry()
            self.win_x = self.default_win_x
            self.win_y = self.default_win_y
        self._clamp_window_position()
        self._init_monitor_watch()

        # UI State
        self.state: str = "compact"  # "compact" | "osd" | "drop_hover" | "expanded"
        self.active_tab: str = str(self.config.get("active_tab", "media"))
        self.hover_expand: bool = bool(self.config.get("hover_expand", True))
        self.pinned_open: bool = bool(self.config.get("pinned_open", False))
        self.theme_id: str = str(self.config.get("theme", "liquid"))
        self.refraction: float = float(self.config.get("refraction", 1.0))
        self.compact_scale: str = str(self.config.get("compact_scale", "normal"))
        self.orientation_mode: str = str(self.config.get("orientation_mode", "auto"))
        self.auto_dock_center: bool = bool(self.config.get("auto_dock_center", True))
        self.clock_24h: bool | None = self.config.get("clock_24h", None)
        self.show_clock: bool = bool(self.config.get("show_clock", False))
        self.show_net_speed: bool = bool(self.config.get("show_net_speed", True))
        self.show_battery: bool = bool(self.config.get("show_battery", True))
        self.show_media_eq: bool = bool(self.config.get("show_media_eq", True))
        self.show_status_dots: bool = bool(self.config.get("show_status_dots", True))
        self.hover_glow: bool = bool(self.config.get("hover_glow", True))
        self.pill_gradient: bool = bool(self.config.get("pill_gradient", True))
        self.backdrop_blur: bool = bool(self.config.get("backdrop_blur", True))
        self.dock_edge: str = self._compute_dock_edge_for(self.win_x)
        self._snap_preview: str = ""
        self._media_view: str = "now"  # "now" | "playlist"
        self._playlist_scroll: int = 0
        self._last_net_text: str = ""
        self._ram_status: str = "Cache"
        self._storage_status: str = "Safe Temp"
        self._cleaning_ram: bool = False
        self._cleaning_storage: bool = False
        if self.pinned_open:
            self.state = "expanded"

        self.pointer_inside: bool = False
        self.pointer_x: float = CANVAS_W * 0.5
        self.pointer_y: float = PILL_TOP_Y + 19.0
        self.hovered_id: str = ""
        self.pressed_id: str = ""
        self._active_slider_box: HitBox | None = None
        self._dragging_window: bool = False
        self._drag_candidate_win: bool = False
        self._ignore_drag_seq: bool = False
        self._drag_consumed_click: bool = False
        self._dragging_shelf_out: bool = False
        self._win_drag_origin: tuple[int, int] = (0, 0)
        self._pointer_drag_origin: tuple[int, int] | None = None
        self._shelf_scroll_idx: int = 0
        self._audio_picker_mode: str = ""  # "" | "sink" | "source"
        self._audio_picker_scroll: int = 0
        self._bg_tick_count: int = 0
        now0 = datetime.datetime.now()
        self._last_clock_minute: tuple[int, int, int, int, int] = (
            now0.year,
            now0.month,
            now0.day,
            now0.hour,
            now0.minute,
        )
        self._copied_flash_path: str = ""
        self._copied_flash_until: float = 0.0

        # OSD popup state
        self.osd_kind: str = "volume"  # "volume" | "mic" | "brightness" | "battery" | "alert"
        self.osd_value: int = 80
        self.osd_muted: bool = False
        self.osd_title: str = "Volume"
        self.osd_subtitle: str = ""
        self._osd_timer_id: int = 0
        self._hover_open_timer_id: int = 0
        self._hover_close_timer_id: int = 0
        self._demo_timer_ids: list[int] = []

        self.hitboxes: list[HitBox] = []

        # Springs
        init_w, init_h, init_r = (500.0, 344.0, 28.0) if self.state == "expanded" else (216.0, 38.0, 19.0)
        init_cx = self._target_pill_cx(init_w)
        self.springs = SpringBank()
        self.springs.add("w", init_w, stiffness=330.0, damping=28.0, precision=0.2)
        self.springs.add("h", init_h, stiffness=320.0, damping=27.5, precision=0.2)
        self.springs.add("r", init_r, stiffness=340.0, damping=30.0, precision=0.1)
        self.springs.add("cx", init_cx, stiffness=340.0, damping=29.0, precision=0.2)
        self.springs.add("wx", float(self.win_x), stiffness=260.0, damping=25.0, precision=0.5)
        self.springs.add("wy", float(self.win_y), stiffness=260.0, damping=25.0, precision=0.5)
        self.springs.add("hover", 0.0, stiffness=240.0, damping=24.0, precision=0.005)
        self.springs.add("a_compact", 0.0 if self.state == "expanded" else 1.0, stiffness=360.0, damping=32.0, precision=0.005)
        self.springs.add("a_osd", 0.0, stiffness=360.0, damping=32.0, precision=0.005)
        self.springs.add("a_drop", 0.0, stiffness=360.0, damping=32.0, precision=0.005)
        self.springs.add("a_expanded", 1.0 if self.state == "expanded" else 0.0, stiffness=310.0, damping=29.0, precision=0.005)
        self.springs.add("osd_bar", 0.8, stiffness=300.0, damping=28.0, precision=0.003)
        tab_idx = {"media": 0.0, "controls": 1.0, "focus": 2.0, "games": 3.0, "style": 4.0}.get(self.active_tab, 0.0)
        self.springs.add("tab_idx", tab_idx, stiffness=380.0, damping=31.0, precision=0.004)

        self._tick_id: int = 0
        self._last_frame_us: int = 0

        # Backend Services
        self.wallpaper = WallpaperMonitor(on_change=self._on_wallpaper_changed)
        self.mpris = MprisService(on_change=self._on_service_changed)
        self.audio = AudioService(
            on_change=self._on_service_changed,
            on_osd=self._on_audio_osd,
            on_spectrum=self._on_spectrum_frame,
        )
        self.hardware = HardwareService(
            on_change=self._on_service_changed,
            on_osd=self._on_hardware_osd,
        )
        self.productivity = ProductivityService(
            config=self.config,
            on_change=self._on_service_changed,
            on_alert=self._on_productivity_alert,
        )
        self.local_music = LocalMusicService(on_change=self._on_service_changed)
        self.games = MiniGamesEngine(self.config, on_score=self._request_redraw)

        # Build Visual Stack: Layer 0 = GLES3 Optical Glass, Layer 1 = Cairo/Pango HUD
        self.overlay = Gtk.Overlay()
        self.gl_area = OpticalGlassGLArea(self.wallpaper)
        self.gl_area.set_size_request(CANVAS_W, CANVAS_H)
        self.gl_area.glass_alpha = float(self.config.get("glass_opacity", 0.84))
        self.overlay.set_child(self.gl_area)

        self.canvas = Gtk.DrawingArea()
        self.canvas.set_content_width(CANVAS_W)
        self.canvas.set_content_height(CANVAS_H)
        self.canvas.set_draw_func(self._on_cairo_draw)
        self.overlay.add_overlay(self.canvas)
        self.set_child(self.overlay)

        self._install_controllers()
        self.connect("realize", self._on_window_realize)
        self.connect("map", self._on_window_map)

        # Periodic lightweight 1s background timer (clock, active media scrub, & telemetry)
        self._bg_timer_id = GLib.timeout_add_seconds(1, self._on_periodic_refresh)

        self._ready = True
        self._recompute_morph_targets()
        self._sync_gl_uniforms()
        self._update_spectrum_gate()

    def _cancel_demo_timers(self) -> None:
        for tid in self._demo_timer_ids:
            if tid:
                GLib.source_remove(tid)
        self._demo_timer_ids.clear()

    def run_osd_demo(self) -> None:
        self._cancel_demo_timers()
        self.set_state("compact")
        bat_title = "Battery Status" if self.hardware.battery_present else "Power Status"
        steps = [
            (100, ("volume", self.audio.volume, "Volume", self.audio.default_sink_desc, self.audio.muted)),
            (1800, ("brightness", self.hardware.brightness, "Brightness", f"{self.hardware.brightness}%", False)),
            (3500, ("mic", self.audio.mic_volume, "Microphone", self.audio.default_source_desc, self.audio.mic_muted)),
            (5200, ("battery", self.hardware.battery_pct, bat_title, self.hardware.battery_status_label, False)),
        ]
        for delay_ms, payload in steps:
            kind, val, title, sub, muted = payload
            holder: list[int] = [0]

            def fire(k=kind, v=val, t=title, s=sub, m=muted, h=holder) -> bool:
                if h[0] in self._demo_timer_ids:
                    self._demo_timer_ids.remove(h[0])
                if self._ready:
                    self.trigger_osd(k, v, t, s, muted=m, duration_ms=1550)
                return False

            tid = GLib.timeout_add(delay_ms, fire)
            holder[0] = tid
            self._demo_timer_ids.append(tid)

    def shutdown_cleanup(self) -> None:
        self._ready = False
        self._cancel_demo_timers()
        if self._tick_id:
            self.remove_tick_callback(self._tick_id)
            self._tick_id = 0
        for attr in (
            "_osd_timer_id",
            "_hover_open_timer_id",
            "_hover_close_timer_id",
            "_bg_timer_id",
        ):
            tid = getattr(self, attr, 0)
            if tid:
                GLib.source_remove(tid)
                setattr(self, attr, 0)
        self._teardown_monitor_watch()
        self.mpris.close()
        self.local_music.close()
        self.audio.close()
        self.hardware.close()
        self.productivity.close()
        self.x11.close()

    # ------------------------------------------------------------------
    # Window Positioning & Multi-Monitor Hotplug Sync
    # ------------------------------------------------------------------
    def _apply_monitor(self, m: Gdk.Monitor) -> None:
        g = m.get_geometry()
        self.mon_x = g.x
        self.mon_y = g.y
        self.screen_w = max(640, g.width)
        self.screen_h = max(480, g.height)
        self.scale_factor = max(1, m.get_scale_factor())
        top_bar_h = self.x11.get_workarea_top_logical(self.scale_factor, self.mon_y)
        self.workarea_top = max(0, top_bar_h)
        self.default_win_x = self.mon_x + (self.screen_w - CANVAS_W) // 2
        self.default_win_y = self.mon_y + max(4, self.workarea_top + 6 - int(PILL_TOP_Y))

    def _sync_monitor_geometry(self) -> None:
        disp = Gdk.Display.get_default()
        if disp is None:
            top_bar_h = self.x11.get_workarea_top_logical(self.scale_factor, self.mon_y)
            self.workarea_top = max(0, top_bar_h)
            self.default_win_x = self.mon_x + (self.screen_w - CANVAS_W) // 2
            self.default_win_y = self.mon_y + max(4, self.workarea_top + 6 - int(PILL_TOP_Y))
            return
        mons = disp.get_monitors()
        if mons.get_n_items() > 0:
            m = mons.get_item(0)
            if isinstance(m, Gdk.Monitor):
                self._apply_monitor(m)

    def _sync_monitor_for_point(self, cx: int, cy: int) -> None:
        disp = Gdk.Display.get_default()
        if disp is None:
            return
        mons = disp.get_monitors()
        n = mons.get_n_items()
        if n <= 0:
            return
        best_mon: Gdk.Monitor | None = None
        best_dist2 = float("inf")
        for i in range(n):
            m = mons.get_item(i)
            if not isinstance(m, Gdk.Monitor):
                continue
            g = m.get_geometry()
            dx = 0 if g.x <= cx <= (g.x + g.width) else min(abs(cx - g.x), abs(cx - (g.x + g.width)))
            dy = 0 if g.y <= cy <= (g.y + g.height) else min(abs(cy - g.y), abs(cy - (g.y + g.height)))
            d2 = float(dx * dx + dy * dy)
            if d2 < best_dist2:
                best_dist2 = d2
                best_mon = m
        if best_mon is not None:
            self._apply_monitor(best_mon)

    def _init_monitor_watch(self) -> None:
        disp = Gdk.Display.get_default()
        if disp is None:
            return
        self._monitors_model = disp.get_monitors()
        self._monitors_sig_id = self._monitors_model.connect(
            "items-changed", self._on_monitors_changed
        )
        self._rebind_monitor_prop_signals()

    def _rebind_monitor_prop_signals(self) -> None:
        for mon, sid in self._mon_prop_sigs:
            try:
                mon.disconnect(sid)
            except Exception:
                pass
        self._mon_prop_sigs.clear()
        if self._monitors_model is None:
            return
        for i in range(self._monitors_model.get_n_items()):
            m = self._monitors_model.get_item(i)
            if isinstance(m, Gdk.Monitor):
                s1 = m.connect("notify::geometry", self._on_monitor_prop_changed)
                s2 = m.connect("notify::scale-factor", self._on_monitor_prop_changed)
                self._mon_prop_sigs.append((m, s1))
                self._mon_prop_sigs.append((m, s2))

    def _teardown_monitor_watch(self) -> None:
        for mon, sid in self._mon_prop_sigs:
            try:
                mon.disconnect(sid)
            except Exception:
                pass
        self._mon_prop_sigs.clear()
        if self._monitors_model is not None and self._monitors_sig_id:
            try:
                self._monitors_model.disconnect(self._monitors_sig_id)
            except Exception:
                pass
        self._monitors_sig_id = 0
        self._monitors_model = None

    def _on_monitors_changed(self, *_args) -> None:
        self._rebind_monitor_prop_signals()
        self._handle_monitor_layout_change()

    def _on_monitor_prop_changed(self, *_args) -> None:
        self._handle_monitor_layout_change()

    def _handle_monitor_layout_change(self) -> None:
        if self.config.get("custom_x") is None or self.config.get("custom_y") is None:
            self._sync_monitor_geometry()
            self.win_x = self.default_win_x
            self.win_y = self.default_win_y
        else:
            self._sync_monitor_for_point(
                self.win_x + CANVAS_W // 2,
                self.win_y + int(PILL_TOP_Y) + 19,
            )
            self._clamp_window_position()
        self.x11.move_window(self, self.win_x, self.win_y, self.scale_factor)
        if self._ready:
            self.gl_area.mark_wallpaper_dirty()
            self._sync_gl_uniforms()
            self._request_redraw()

    @property
    def active_theme(self) -> GlassTheme:
        return get_theme(getattr(self, "theme_id", "liquid"))

    @property
    def is_vertical_compact(self) -> bool:
        mode = getattr(self, "orientation_mode", "auto")
        if mode == "vertical":
            return True
        if mode == "horizontal":
            return False
        return getattr(self, "dock_edge", "top") in ("left", "right")

    def _compute_dock_edge_for(self, wx: int) -> str:
        mode = getattr(self, "orientation_mode", "auto")
        if mode == "horizontal":
            return "top"
        pill_cx = wx + CANVAS_W * 0.5
        if mode == "vertical":
            return "left" if pill_cx < (self.mon_x + self.screen_w * 0.5) else "right"
        if wx <= self.mon_x + 40 or pill_cx <= self.mon_x + 115:
            return "left"
        if wx >= self.mon_x + self.screen_w - CANVAS_W - 40 or pill_cx >= self.mon_x + self.screen_w - 115:
            return "right"
        return "top"

    def _target_pill_cx(self, pw: float) -> float:
        edge = getattr(self, "dock_edge", "top")
        if edge == "left":
            return 20.0 + pw * 0.5
        if edge == "right":
            return (CANVAS_W - 20.0) - pw * 0.5
        return CANVAS_W * 0.5

    def _clamp_window_position(self) -> None:
        # Keep expanded 500px deck inside screen bounds & pill strictly below top status bar
        edge = getattr(self, "dock_edge", "top")
        if edge == "left":
            min_x = self.mon_x - 14
            max_x = self.mon_x + self.screen_w - CANVAS_W + 14
        elif edge == "right":
            min_x = self.mon_x - 14
            max_x = self.mon_x + self.screen_w - CANVAS_W + 14
        else:
            min_x = self.mon_x - 24
            max_x = self.mon_x + self.screen_w - CANVAS_W + 24
        top_bar = getattr(self, "workarea_top", 0)
        min_y = self.mon_y + max(0, top_bar + 2 - int(PILL_TOP_Y))
        max_y = self.mon_y + self.screen_h - (240 if self.is_vertical_compact else 60)
        self.win_x = max(min_x, min(max_x, self.win_x))
        self.win_y = max(min_y, min(max_y, self.win_y))

    def _glide_window_to(self, target_x: int, target_y: int, instant: bool = False) -> None:
        self.win_x = int(target_x)
        self.win_y = int(target_y)
        self._clamp_window_position()
        if instant:
            self.springs.snap("wx", float(self.win_x))
            self.springs.snap("wy", float(self.win_y))
            self.x11.move_window(self, self.win_x, self.win_y, self.scale_factor)
        else:
            self.springs.set_target("wx", float(self.win_x))
            self.springs.set_target("wy", float(self.win_y))
            self._start_animation()

    def reset_position(self) -> None:
        self._sync_monitor_geometry()
        self.dock_edge = "left" if self.orientation_mode == "vertical" else "top"
        self._snap_preview = ""
        self.config.update({"custom_x": None, "custom_y": None})
        self._glide_window_to(self.default_win_x, self.default_win_y, instant=False)
        self._recompute_morph_targets()
        self._sync_gl_uniforms()
        self._request_redraw()

    def _toggle_display_flag(self, attr: str) -> None:
        val = not bool(getattr(self, attr, True))
        setattr(self, attr, val)
        self.config.set(attr, val)
        if self.state == "compact":
            self._recompute_morph_targets()
        self._sync_gl_uniforms()
        self._request_redraw()

    def set_theme(self, theme_id: str) -> None:
        if theme_id not in THEME_IDS:
            return
        self.theme_id = theme_id
        self.config.set("theme", theme_id)
        self._sync_gl_uniforms()
        self._request_redraw()

    def set_glass_opacity(self, value: float) -> None:
        op = max(0.55, min(0.96, float(value)))
        self.gl_area.glass_alpha = op
        self.config.set("glass_opacity", round(op, 3))
        self._request_redraw()

    def set_refraction(self, value: float) -> None:
        ref = max(0.2, min(1.8, float(value)))
        self.refraction = ref
        self.config.set("refraction", round(ref, 3))
        self._sync_gl_uniforms()
        self._request_redraw()

    def set_compact_scale(self, scale_name: str) -> None:
        if scale_name not in ("compact", "normal", "large"):
            return
        self.compact_scale = scale_name
        self.config.set("compact_scale", scale_name)
        self._recompute_morph_targets()
        self._request_redraw()

    def set_orientation_mode(self, mode: str) -> None:
        if mode not in ("auto", "horizontal", "vertical"):
            return
        self.orientation_mode = mode
        self.config.set("orientation_mode", mode)
        self.dock_edge = self._compute_dock_edge_for(self.win_x)
        self._clamp_window_position()
        self.x11.move_window(self, self.win_x, self.win_y, self.scale_factor)
        self._recompute_morph_targets()
        self._sync_gl_uniforms()
        self._request_redraw()

    def _toggle_auto_dock_center(self) -> None:
        self.auto_dock_center = not self.auto_dock_center
        self.config.set("auto_dock_center", self.auto_dock_center)
        self._request_redraw()

    def _cycle_clock_format(self) -> None:
        # Cycle: None (System) -> True (24h) -> False (12h) -> None
        if self.clock_24h is None:
            self.clock_24h = True
        elif self.clock_24h is True:
            self.clock_24h = False
        else:
            self.clock_24h = None
        self.config.set("clock_24h", self.clock_24h)
        self._request_redraw()

    def _on_window_realize(self, _win: Gtk.Window) -> None:
        self.x11.configure_on_realize(self, self.win_x, self.win_y, self.scale_factor)

    def _on_window_map(self, _win: Gtk.Window) -> None:
        self.x11.configure_on_map(self, self.win_x, self.win_y, self.scale_factor)
        self._update_input_shape()
        self._request_redraw()

    def _update_input_shape(self) -> None:
        pw = self.springs["w"].value
        ph = self.springs["h"].value
        px = self.springs["cx"].value - pw * 0.5
        py = PILL_TOP_Y
        self.x11.update_input_region(self, px, py, pw, ph, pad=3)

    # ------------------------------------------------------------------
    # State Transitions & Animation Loop
    # ------------------------------------------------------------------
    def set_state(self, new_state: str) -> None:
        if new_state == self.state:
            self._recompute_morph_targets()
            return
        self.state = new_state
        if new_state != "expanded":
            self._audio_picker_mode = ""
        self._recompute_morph_targets()
        self._update_spectrum_gate()

    def toggle_expanded(self, tab: str | None = None) -> None:
        self._cancel_demo_timers()
        if tab in ("media", "controls", "focus", "games", "style"):
            self.switch_tab(tab)
            if self.state != "expanded":
                self.set_state("expanded")
            return
        if self.state == "expanded":
            self.pinned_open = False
            self.config.set("pinned_open", False)
            self.set_state("compact")
        else:
            self.set_state("expanded")

    def switch_tab(self, tab: str) -> None:
        if tab not in ("media", "controls", "focus", "games", "style"):
            return
        if self.active_tab == "games" and tab != "games" and self.games.running:
            self.games.running = False
        self.active_tab = tab
        self._audio_picker_mode = ""
        self.config.set("active_tab", tab)
        idx = {"media": 0.0, "controls": 1.0, "focus": 2.0, "games": 3.0, "style": 4.0}[tab]
        self.springs.set_target("tab_idx", idx)
        if tab == "controls":
            self.hardware.sample_telemetry()
            self.hardware.refresh_network_async()
            self.audio.refresh_devices_async()
        self._update_spectrum_gate()
        self._start_animation()

    def _compact_dimensions(self) -> tuple[float, float, float]:
        has_media = self.mpris.has_player
        t_txt = self.productivity.compact_badge_text
        has_timer = bool(t_txt)
        scale_m = {"compact": 0.88, "normal": 1.0, "large": 1.12}.get(
            getattr(self, "compact_scale", "normal"), 1.0
        )
        if self.is_vertical_compact:
            vw = round(48.0 * scale_m, 1)
            vh = 192.0
            if has_media and has_timer:
                vh = 252.0
            elif has_media or has_timer:
                vh = 224.0
            vh = round(vh * scale_m, 1)
            if self.pointer_inside and self.state == "compact":
                vh += 8.0
            return (vw, vh, vw * 0.5)

        extra_timer = max(0.0, (len(t_txt) - 5) * 7.5) if has_timer else 0.0
        w = 212.0
        if has_media and has_timer:
            w = 316.0 + extra_timer
        elif has_timer:
            w = 268.0 + extra_timer
        elif has_media:
            w = 264.0
        w = round(w * scale_m, 1)
        h = round(38.0 * scale_m, 1)
        if self.pointer_inside and self.state == "compact":
            w += 10.0
        return (w, h, h * 0.5)

    def _recompute_morph_targets(self) -> None:
        if self.state == "expanded":
            extra_h = 0.0
            if self.active_tab == "controls" and self._audio_picker_mode:
                devs = (
                    self.audio.sinks
                    if self._audio_picker_mode == "sink"
                    else self.audio.sources
                )
                n_vis = min(4, len(devs))
                extra_h = max(26.0, n_vis * 25.0 + 4.0) if n_vis > 0 else 0.0
            tw, th, tr = 500.0, 344.0 + extra_h, 28.0
            ac, ao, ad, ae = 0.0, 0.0, 0.0, 1.0
        elif self.state == "osd":
            tw, th, tr = 336.0, 58.0, 26.0
            ac, ao, ad, ae = 0.0, 1.0, 0.0, 0.0
        elif self.state == "drop_hover":
            tw, th, tr = 360.0, 92.0, 26.0
            ac, ao, ad, ae = 0.0, 0.0, 1.0, 0.0
        else:
            tw, th, tr = self._compact_dimensions()
            ac, ao, ad, ae = 1.0, 0.0, 0.0, 0.0

        self.springs.set_target("w", tw)
        self.springs.set_target("h", th)
        self.springs.set_target("r", tr)
        self.springs.set_target("cx", self._target_pill_cx(tw))
        self.springs.set_target("a_compact", ac)
        self.springs.set_target("a_osd", ao)
        self.springs.set_target("a_drop", ad)
        self.springs.set_target("a_expanded", ae)
        self.springs.set_target("hover", 1.0 if self.pointer_inside else 0.0)
        self._start_animation()

    def _current_accent_rgba(self) -> tuple[float, float, float, float]:
        if self.state == "osd":
            if self.osd_kind == "brightness":
                return (1.0, 0.80, 0.28, 0.50)
            if self.osd_kind == "battery":
                if self.hardware.battery_charging:
                    return (0.20, 0.92, 0.56, 0.55)
                return (1.0, 0.45, 0.36, 0.55)
            if self.osd_kind == "mic":
                return (1.0, 0.38, 0.46, 0.52) if self.osd_muted else (0.35, 0.90, 0.65, 0.48)
            if self.osd_kind == "alert":
                return (1.0, 0.72, 0.24, 0.62)
            return (0.36, 0.74, 1.0, 0.48)
        if self.state == "drop_hover":
            return (0.32, 0.82, 1.0, 0.60)
        if self.mpris.has_player:
            r, g, b = self.mpris.art_accent
            strength = 0.52 if self.mpris.is_playing else 0.30
            return (r, g, b, strength)
        if self.productivity.running:
            return (1.0, 0.68, 0.26, 0.40)
        ar, ag, ab = self.active_theme.accent_rgb
        return (ar, ag, ab, 0.28)

    def _sync_gl_uniforms(self) -> None:
        pw = self.springs["w"].value
        ph = self.springs["h"].value
        pr = self.springs["r"].value
        pcx = self.springs["cx"].value
        th = self.active_theme
        self.gl_area.canvas_w = float(CANVAS_W)
        self.gl_area.canvas_h = float(CANVAS_H)
        self.gl_area.pill_cx = pcx
        self.gl_area.pill_cy = PILL_TOP_Y + ph * 0.5
        self.gl_area.pill_w = pw
        self.gl_area.pill_h = ph
        self.gl_area.pill_radius = pr
        self.gl_area.win_x = float(self.win_x - self.mon_x)
        self.gl_area.win_y = float(self.win_y - self.mon_y)
        self.gl_area.screen_w = float(self.screen_w)
        self.gl_area.screen_h = float(self.screen_h)
        self.gl_area.mouse_x = self.pointer_x
        self.gl_area.mouse_y = self.pointer_y
        self.gl_area.hover_amt = self.springs["hover"].value
        self.gl_area.accent_rgba = self._current_accent_rgba()
        self.gl_area.theme_tint = th.tint_rgb
        self.gl_area.theme_rim = th.rim_rgb
        self.gl_area.theme_params = (
            th.vibrance,
            th.tint_bias,
            th.frost_boost,
            getattr(self, "refraction", 1.0),
        )
        self.gl_area.hover_glow_enabled = getattr(self, "hover_glow", True)
        self.gl_area.anim_time = time.monotonic() % 600.0
        self.gl_area.grad_a = th.swatch_a
        self.gl_area.grad_b = th.swatch_b
        self.gl_area.grad_amt = th.gradient_strength if getattr(self, "pill_gradient", True) else 0.0
        self.gl_area.blur_enabled = getattr(self, "backdrop_blur", True)

    def _start_animation(self) -> None:
        if self._tick_id == 0:
            self._last_frame_us = 0
            self._tick_id = self.add_tick_callback(self._on_frame_tick)
        self._request_redraw()

    def _on_frame_tick(self, _widget: Gtk.Widget, frame_clock: Gdk.FrameClock) -> bool:
        now_us = frame_clock.get_frame_time()
        if self._last_frame_us == 0:
            dt = 1.0 / 60.0
        else:
            dt = max(0.001, (now_us - self._last_frame_us) / 1_000_000.0)
        self._last_frame_us = now_us

        still_moving = self.springs.step_all(dt)
        game_running = (
            self.state == "expanded"
            and self.active_tab == "games"
            and self.games.step(dt)
        )
        glow_orbiting = self.pointer_inside and self.hover_glow
        if not self._dragging_window:
            sx = int(round(self.springs["wx"].value))
            sy = int(round(self.springs["wy"].value))
            if (sx, sy) != (self.win_x, self.win_y) or not self.springs["wx"].at_rest or not self.springs["wy"].at_rest:
                self.win_x = sx
                self.win_y = sy
                self.x11.move_window(self, self.win_x, self.win_y, self.scale_factor)

        self._sync_gl_uniforms()
        self._update_input_shape()
        self._request_redraw()

        if not still_moving and not game_running and not glow_orbiting:
            self._tick_id = 0
            self._last_frame_us = 0
            return False
        return True

    def _request_redraw(self) -> None:
        if not self._ready:
            return
        self.gl_area.queue_render()
        self.canvas.queue_draw()

    # ------------------------------------------------------------------
    # Service Callbacks & OSD Popups
    # ------------------------------------------------------------------
    def _on_wallpaper_changed(self) -> None:
        if not self._ready:
            return
        self.gl_area.mark_wallpaper_dirty()
        self._request_redraw()

    def _on_service_changed(self) -> None:
        if not self._ready:
            return
        if self.state == "compact":
            self._recompute_morph_targets()
        self._update_spectrum_gate()
        self._sync_gl_uniforms()
        self._request_redraw()

    def _on_spectrum_frame(self, _bars: list[float]) -> None:
        if not self._ready:
            return
        self._request_redraw()

    def _update_spectrum_gate(self) -> None:
        want = (
            self.mpris.is_playing
            or self.local_music.is_playing
            or (self.state == "expanded" and self.active_tab == "media")
        )
        self.audio.set_spectrum_active(want)

    def trigger_osd(
        self,
        kind: str,
        value_pct: int,
        title: str,
        subtitle: str = "",
        muted: bool = False,
        duration_ms: int = 2200,
    ) -> None:
        if self.state == "expanded":
            # Already showing full deck; just refresh live values
            self._request_redraw()
            return
        self.osd_kind = kind
        self.osd_value = max(0, min(150, int(value_pct)))
        self.osd_muted = muted
        self.osd_title = title
        self.osd_subtitle = subtitle
        frac = 0.0 if muted else max(0.0, min(1.0, self.osd_value / 100.0))
        if self.state != "osd":
            self.springs.snap("osd_bar", frac)
        else:
            self.springs.set_target("osd_bar", frac)

        self.set_state("osd")
        if self._osd_timer_id:
            GLib.source_remove(self._osd_timer_id)
        self._osd_timer_id = GLib.timeout_add(duration_ms, self._on_osd_timeout)

    def _on_osd_timeout(self) -> bool:
        self._osd_timer_id = 0
        if self.state == "osd":
            if self.pointer_inside and self.hover_expand:
                self.set_state("expanded")
            else:
                self.set_state("compact")
        return False

    def _on_audio_osd(self, kind: str, val: int, muted: bool, dev_desc: str) -> None:
        if kind == "mic":
            title = "Mic Muted" if muted else "Microphone"
            self.trigger_osd("mic", val, title, dev_desc, muted=muted)
        else:
            title = "Muted" if muted else "Volume"
            self.trigger_osd("volume", val, title, dev_desc, muted=muted)

    def _on_hardware_osd(self, kind: str, val: int, title: str, subtitle: str) -> None:
        self.trigger_osd(kind, val, title, subtitle, muted=False)

    def _on_productivity_alert(self, title: str, subtitle: str) -> None:
        if self.state == "expanded":
            self.switch_tab("focus")
            return
        self.trigger_osd("alert", 100, title, subtitle, duration_ms=3600)

    def _on_periodic_refresh(self) -> bool:
        self._bg_tick_count += 1
        now = datetime.datetime.now()
        minute_key = (now.year, now.month, now.day, now.hour, now.minute)
        needs_redraw = minute_key != self._last_clock_minute
        self._last_clock_minute = minute_key

        if self.show_net_speed or (self.state == "expanded" and self.active_tab == "controls"):
            self.hardware.sample_net_speed()
            nt = self.hardware.net_speed_compact_text
            if nt != self._last_net_text:
                self._last_net_text = nt
                needs_redraw = True

        if self.state == "expanded":
            if self.active_tab == "controls":
                if self._bg_tick_count % 2 == 0:
                    self.hardware.sample_telemetry()
                    needs_redraw = True
            elif self._bg_tick_count % 8 == 0:
                self.hardware.sample_telemetry()
                self.hardware.refresh_network_async()
            if self.active_tab == "media" and (self.mpris.is_playing or self.local_music.is_playing):
                needs_redraw = True
            if self._copied_flash_until > 0.0:
                if time.monotonic() >= self._copied_flash_until:
                    self._copied_flash_until = 0.0
                    self._copied_flash_path = ""
                needs_redraw = True
        else:
            if self._bg_tick_count % 30 == 0:
                self.hardware.sample_telemetry()
                self.hardware.refresh_network_async()
            if self.mpris.is_playing or self.local_music.is_playing or self.productivity.running:
                needs_redraw = True

        if needs_redraw:
            self._request_redraw()
        return True

    # ------------------------------------------------------------------
    # Input Event Controllers (Hover, Click, Drag, Scroll, DND In & Out)
    # ------------------------------------------------------------------
    def _install_controllers(self) -> None:
        # 1. Pointer Motion & Hover Dwell
        motion = Gtk.EventControllerMotion.new()
        motion.connect("enter", self._on_pointer_enter)
        motion.connect("motion", self._on_pointer_motion)
        motion.connect("leave", self._on_pointer_leave)
        self.canvas.add_controller(motion)

        # 2. Primary Click + Double Click + Middle Click
        click = Gtk.GestureClick.new()
        click.set_button(0)  # All mouse buttons
        click.connect("pressed", self._on_mouse_pressed)
        click.connect("released", self._on_mouse_released)
        click.connect("cancel", self._on_click_cancelled)
        self.canvas.add_controller(click)

        # 3. Slider & Window Reposition Drag
        drag = Gtk.GestureDrag.new()
        drag.set_button(1)
        drag.connect("drag-begin", self._on_drag_begin)
        drag.connect("drag-update", self._on_drag_update)
        drag.connect("drag-end", self._on_drag_end)
        self.canvas.add_controller(drag)

        # 4. Smooth Scroll Wheel (Volume / Brightness / Sliders / Shelf)
        scroll = Gtk.EventControllerScroll.new(
            Gtk.EventControllerScrollFlags.VERTICAL
            | Gtk.EventControllerScrollFlags.DISCRETE
        )
        scroll.connect("scroll", self._on_scroll)
        self.canvas.add_controller(scroll)

        # 5. File Drop Target INTO Shelf (FileList, Gio.File, or URI string)
        drop_files = Gtk.DropTarget.new(Gdk.FileList, Gdk.DragAction.COPY)
        drop_files.connect("enter", self._on_dnd_enter)
        drop_files.connect("leave", self._on_dnd_leave)
        drop_files.connect("drop", self._on_dnd_drop_filelist)
        self.canvas.add_controller(drop_files)

        drop_str = Gtk.DropTarget.new(GObjectStringType(), Gdk.DragAction.COPY)
        drop_str.connect("enter", self._on_dnd_enter)
        drop_str.connect("leave", self._on_dnd_leave)
        drop_str.connect("drop", self._on_dnd_drop_string)
        self.canvas.add_controller(drop_str)

        # 6. File Drag Source OUT OF Shelf into any external app
        drag_src = Gtk.DragSource.new()
        drag_src.set_actions(Gdk.DragAction.COPY)
        drag_src.connect("prepare", self._on_shelf_drag_prepare)
        drag_src.connect("drag-begin", self._on_shelf_drag_begin)
        drag_src.connect("drag-end", self._on_shelf_drag_end)
        self.canvas.add_controller(drag_src)

    def _find_hitbox(self, x: float, y: float) -> HitBox | None:
        for hb in reversed(self.hitboxes):
            if hb.contains(x, y):
                return hb
        return None

    def _on_pointer_enter(self, _ctrl, x: float, y: float) -> None:
        self.pointer_inside = True
        self.pointer_x, self.pointer_y = x, y
        if self._hover_close_timer_id:
            GLib.source_remove(self._hover_close_timer_id)
            self._hover_close_timer_id = 0

        if self.state == "compact":
            self._recompute_morph_targets()
            if self.hover_expand and self._hover_open_timer_id == 0:
                self._hover_open_timer_id = GLib.timeout_add(
                    230, self._on_hover_expand_dwell
                )
        else:
            self.springs.set_target("hover", 1.0)
            self._start_animation()

    def _on_hover_expand_dwell(self) -> bool:
        self._hover_open_timer_id = 0
        if self.pointer_inside and self.state == "compact" and self.hover_expand:
            self.set_state("expanded")
        return False

    def _on_pointer_motion(self, _ctrl, x: float, y: float) -> None:
        self.pointer_x, self.pointer_y = x, y
        if self.state == "expanded" and self.active_tab == "games":
            self.games.on_pointer_move(x, y)
        hb = self._find_hitbox(x, y)
        new_hov = hb.box_id if hb else ""
        if new_hov != self.hovered_id:
            self.hovered_id = new_hov
            cursor_name = "default"
            if hb is not None:
                if hb.box_id == "window_grip":
                    cursor_name = "grab"
                elif hb.drag_file_path:
                    cursor_name = "grab"
                elif hb.on_click or hb.on_drag:
                    cursor_name = "pointer"
            self.set_cursor_from_name(cursor_name)
        self._sync_gl_uniforms()
        self._request_redraw()

    def _schedule_hover_close_if_needed(self, delay_ms: int = 360) -> bool:
        if (
            not self.pointer_inside
            and self.state == "expanded"
            and not self.pinned_open
            and not self._dragging_window
            and self._active_slider_box is None
            and not self._dragging_shelf_out
        ):
            if self._hover_close_timer_id:
                GLib.source_remove(self._hover_close_timer_id)
            self._hover_close_timer_id = GLib.timeout_add(
                delay_ms, self._on_hover_collapse_dwell
            )
            return True
        return False

    def _on_pointer_leave(self, _ctrl) -> None:
        self.pointer_inside = False
        self.hovered_id = ""
        self.set_cursor_from_name("default")
        if self._hover_open_timer_id:
            GLib.source_remove(self._hover_open_timer_id)
            self._hover_open_timer_id = 0

        self.springs.set_target("hover", 0.0)
        if self._schedule_hover_close_if_needed(360):
            self._start_animation()
        elif self.state == "compact":
            self._recompute_morph_targets()
        else:
            self._start_animation()

    def _on_hover_collapse_dwell(self) -> bool:
        self._hover_close_timer_id = 0
        if (
            not self.pointer_inside
            and self.state == "expanded"
            and not self.pinned_open
            and not self._dragging_window
            and self._active_slider_box is None
            and not self._dragging_shelf_out
        ):
            self.set_state("compact")
        return False

    def _on_click_cancelled(self, *_args) -> None:
        if self.pressed_id:
            self.pressed_id = ""
            self._request_redraw()

    def _on_mouse_pressed(
        self, gesture: Gtk.GestureClick, n_press: int, x: float, y: float
    ) -> None:
        btn = gesture.get_current_button()
        if btn == 2:
            # Middle click anywhere toggles Media Play/Pause
            self.mpris.play_pause()
            return
        if btn == 3:
            # Right click toggles pinned state when expanded or expands directly
            if self.state == "expanded":
                self._toggle_pin()
            else:
                self.set_state("expanded")
            return
        if btn != 1:
            return

        mods = gesture.get_current_event_state()
        alt_held = bool(mods & Gdk.ModifierType.ALT_MASK)
        hb = self._find_hitbox(x, y)
        self.pressed_id = hb.box_id if hb else ""
        if n_press == 2 and (alt_held or (hb and hb.box_id == "window_grip")):
            self._ignore_drag_seq = True
            self._drag_consumed_click = True
            self._drag_candidate_win = False
            self._dragging_window = False
            self.reset_position()
            self.pressed_id = ""
            return
        self._request_redraw()

    def _on_mouse_released(
        self, gesture: Gtk.GestureClick, _n_press: int, x: float, y: float
    ) -> None:
        if gesture.get_current_button() != 1:
            return
        was_pressed = self.pressed_id
        self.pressed_id = ""
        consumed = (
            self._drag_consumed_click
            or self._dragging_window
            or self._active_slider_box is not None
            or self._ignore_drag_seq
            or self._dragging_shelf_out
        )
        self._drag_consumed_click = False
        if consumed:
            self._request_redraw()
            return

        hb = self._find_hitbox(x, y)
        if hb is not None and hb.box_id == was_pressed and hb.on_click is not None:
            hb.on_click(x, y)
        self._request_redraw()

    def _on_drag_begin(self, gesture: Gtk.GestureDrag, start_x: float, start_y: float) -> None:
        self._drag_consumed_click = False
        self._ignore_drag_seq = False
        self._drag_candidate_win = False
        mods = gesture.get_current_event_state()
        alt_held = bool(mods & Gdk.ModifierType.ALT_MASK)
        hb = self._find_hitbox(start_x, start_y)

        if (
            alt_held
            or (hb is not None and hb.box_id == "window_grip")
            or (self.state == "compact" and (hb is None or not hb.drag_file_path))
        ):
            self._drag_candidate_win = True
            self._win_drag_origin = (self.win_x, self.win_y)
            self._pointer_drag_origin = self.x11.query_root_pointer_logical(
                self.scale_factor
            )
            return

        if hb is not None and hb.on_drag is not None and not hb.drag_file_path:
            self._active_slider_box = hb
            hb.on_drag(start_x, start_y)

    def _on_drag_update(
        self, _gesture: Gtk.GestureDrag, offset_x: float, offset_y: float
    ) -> None:
        if self._ignore_drag_seq:
            return
        if self._drag_candidate_win or self._dragging_window:
            cur_root = self.x11.query_root_pointer_logical(self.scale_factor)
            if cur_root is not None and self._pointer_drag_origin is not None:
                dx = cur_root[0] - self._pointer_drag_origin[0]
                dy = cur_root[1] - self._pointer_drag_origin[1]
            else:
                dx = int(round(offset_x))
                dy = int(round(offset_y))

            if not self._dragging_window:
                thresh = 4.0 if self.state == "compact" else 3.0
                if math.hypot(dx, dy) < thresh:
                    return
                self._dragging_window = True
                if self._hover_open_timer_id:
                    GLib.source_remove(self._hover_open_timer_id)
                    self._hover_open_timer_id = 0
                self.set_cursor_from_name("grabbing")

            raw_x = self._win_drag_origin[0] + dx
            raw_y = self._win_drag_origin[1] + dy
            self._sync_monitor_for_point(
                raw_x + int(self.springs["cx"].value),
                raw_y + int(PILL_TOP_Y) + 19,
            )
            prev_edge = self.dock_edge
            cand_cx = raw_x + self.springs["cx"].value
            cand_top = raw_y + PILL_TOP_Y
            screen_cx = self.mon_x + self.screen_w * 0.5
            top_dock_y = self.mon_y + self.workarea_top + 72

            # Smooth magnetic attraction (NO hard teleport!) while dragging; fluid spring glide docks on release
            if (
                self.auto_dock_center
                and abs(cand_cx - screen_cx) <= 72.0
                and cand_top <= top_dock_y
            ):
                # Gentle 28% elastic pull toward center dock so user feels lock-in without jarring jump
                raw_x = int(round(raw_x + (self.default_win_x - raw_x) * 0.28))
                raw_y = int(round(raw_y + (self.default_win_y - raw_y) * 0.28))
                self.dock_edge = "left" if self.orientation_mode == "vertical" else "top"
                self._snap_preview = "center"
            elif self.orientation_mode != "horizontal" and cand_cx <= self.mon_x + 95.0:
                tx = self.mon_x - 14
                raw_x = int(round(raw_x + (tx - raw_x) * 0.28))
                self.dock_edge = "left"
                self._snap_preview = "left"
            elif self.orientation_mode != "horizontal" and cand_cx >= self.mon_x + self.screen_w - 95.0:
                tx = self.mon_x + self.screen_w - CANVAS_W + 14
                raw_x = int(round(raw_x + (tx - raw_x) * 0.28))
                self.dock_edge = "right"
                self._snap_preview = "right"
            else:
                self._snap_preview = ""
                if self.orientation_mode == "vertical":
                    self.dock_edge = "left" if cand_cx < screen_cx else "right"
                else:
                    self.dock_edge = "top"

            # Smoothly track pointer during drag, keeping wx/wy synced so release glides fluidly
            self.win_x = raw_x
            self.win_y = raw_y
            self._clamp_window_position()
            self.springs.snap("wx", float(self.win_x))
            self.springs.snap("wy", float(self.win_y))
            if self.dock_edge != prev_edge:
                self._recompute_morph_targets()
            self.x11.move_window(self, self.win_x, self.win_y, self.scale_factor)
            self._sync_gl_uniforms()
            self._request_redraw()
            return

        if self._active_slider_box is not None and self._active_slider_box.on_drag:
            ok, sx, sy = _gesture.get_start_point()
            if ok:
                self._active_slider_box.on_drag(sx + offset_x, sy + offset_y)

    def _on_drag_end(self, _gesture: Gtk.GestureDrag, _ox: float, _oy: float) -> None:
        self._drag_consumed_click = bool(
            self._dragging_window
            or self._active_slider_box is not None
            or self._ignore_drag_seq
            or self._dragging_shelf_out
        )
        if self._dragging_window and not self._ignore_drag_seq:
            self._dragging_window = False
            self.set_cursor_from_name("default")
            if self._snap_preview == "center":
                self.config.update({"custom_x": None, "custom_y": None})
                self._glide_window_to(self.default_win_x, self.default_win_y, instant=False)
            elif self._snap_preview == "left":
                tx = self.mon_x - 14
                self.config.update({"custom_x": tx, "custom_y": self.win_y})
                self._glide_window_to(tx, self.win_y, instant=False)
            elif self._snap_preview == "right":
                tx = self.mon_x + self.screen_w - CANVAS_W + 14
                self.config.update({"custom_x": tx, "custom_y": self.win_y})
                self._glide_window_to(tx, self.win_y, instant=False)
            elif (self.win_x, self.win_y) != self._win_drag_origin:
                self.config.update({"custom_x": self.win_x, "custom_y": self.win_y})
        self._snap_preview = ""
        self._drag_candidate_win = False
        self._dragging_window = False
        self._ignore_drag_seq = False
        self._pointer_drag_origin = None
        self._active_slider_box = None
        # Do NOT clear self.pressed_id on simple clicks because GestureDrag::drag-end
        # runs BEFORE GestureClick::released in GTK4's prepended controller chain!
        if self._drag_consumed_click:
            self.pressed_id = ""
        self._schedule_hover_close_if_needed(360)
        self._request_redraw()

    def _on_scroll(self, ctrl: Gtk.EventControllerScroll, _dx: float, dy: float) -> bool:
        if abs(dy) < 0.01:
            return False
        step_dir = -1.0 if dy > 0 else 1.0  # Wheel up = +1, Wheel down = -1
        hb = self._find_hitbox(self.pointer_x, self.pointer_y)
        if hb is not None and hb.on_scroll is not None:
            hb.on_scroll(step_dir)
            return True

        mods = ctrl.get_current_event_state()
        if bool(mods & Gdk.ModifierType.SHIFT_MASK) and self.hardware.brightness_available:
            self.hardware.adjust_brightness(int(step_dir * 4), show_osd=(self.state != "expanded"))
            return True

        self.audio.adjust_volume(int(step_dir * 3), show_osd=(self.state != "expanded"))
        return True

    def _on_dnd_enter(self, _target, _x: float, _y: float) -> Gdk.DragAction:
        if self.state != "expanded":
            self.set_state("drop_hover")
        return Gdk.DragAction.COPY

    def _on_dnd_leave(self, _target) -> None:
        if self.state == "drop_hover":
            self.set_state("compact")

    def _on_dnd_drop_filelist(self, _target, value, _x: float, _y: float) -> bool:
        paths: list[str] = []
        if isinstance(value, Gdk.FileList):
            for gfile in value.get_files():
                p = gfile.get_path()
                if p:
                    paths.append(p)
        if paths:
            self.productivity.add_paths(paths)
            self.switch_tab("focus")
            self.set_state("expanded")
            return True
        if self.state == "drop_hover":
            self.set_state("compact")
        return False

    def _on_dnd_drop_string(self, _target, value, _x: float, _y: float) -> bool:
        if isinstance(value, str) and value.strip():
            lines = [ln.strip() for ln in value.splitlines() if ln.strip() and not ln.startswith("#")]
            if self.productivity.add_paths(lines) > 0:
                self.switch_tab("focus")
                self.set_state("expanded")
                return True
        if self.state == "drop_hover":
            self.set_state("compact")
        return False

    def _on_shelf_drag_prepare(
        self, _source: Gtk.DragSource, x: float, y: float
    ) -> Gdk.ContentProvider | None:
        hb = self._find_hitbox(x, y)
        if hb is None or not hb.drag_file_path:
            return None
        if not os.path.exists(hb.drag_file_path):
            self.productivity.remove_path(hb.drag_file_path)
            return None
        gfile = Gio.File.new_for_path(hb.drag_file_path)
        fl = Gdk.FileList.new_from_list([gfile])
        cp_files = Gdk.ContentProvider.new_for_value(fl)
        uri_bytes = GLib.Bytes.new((gfile.get_uri() + "\r\n").encode("utf-8"))
        cp_uri = Gdk.ContentProvider.new_for_bytes("text/uri-list", uri_bytes)
        return Gdk.ContentProvider.new_union([cp_files, cp_uri])

    def _on_shelf_drag_begin(self, *_args) -> None:
        self._dragging_shelf_out = True
        self._drag_consumed_click = True
        self.pressed_id = ""
        if self._hover_close_timer_id:
            GLib.source_remove(self._hover_close_timer_id)
            self._hover_close_timer_id = 0
        self._request_redraw()

    def _on_shelf_drag_end(self, *_args) -> None:
        self._dragging_shelf_out = False
        self._schedule_hover_close_if_needed(420)
        self._request_redraw()

    def _open_add_file_dialog(self) -> None:
        was_pinned = self.pinned_open
        self.pinned_open = True
        dlg = Gtk.FileDialog.new()
        dlg.set_title("Pin Files to Dynamic Pill Shelf")

        def on_done(dialog: Gtk.FileDialog, res: Gio.AsyncResult) -> None:
            self.pinned_open = was_pinned
            added_any = False
            try:
                files = dialog.open_multiple_finish(res)
                if files is not None:
                    paths = []
                    for i in range(files.get_n_items()):
                        gf = files.get_item(i)
                        if isinstance(gf, Gio.File) and gf.get_path():
                            paths.append(gf.get_path())
                    if paths:
                        added_any = self.productivity.add_paths(paths) > 0
            except Exception:
                pass
            self._schedule_hover_close_if_needed(900 if added_any else 360)
            self._request_redraw()

        dlg.open_multiple(self, None, on_done)

    # ------------------------------------------------------------------
    # Snapshot Capture Helper (Zero GNOME Orange Screen-Recording Dot!)
    # ------------------------------------------------------------------
    def save_snapshot_png(self, out_path: str) -> bool:
        ctx = GLib.MainContext.default()
        node = None
        renderer = None
        for _ in range(25):
            self._request_redraw()
            while ctx.pending():
                ctx.iteration(False)
            paintable = Gtk.WidgetPaintable.new(self)
            snap = Gtk.Snapshot.new()
            paintable.snapshot(snap, CANVAS_W, CANVAS_H)
            node = snap.to_node()
            renderer = self.get_renderer()
            if node is not None and renderer is not None:
                break
            time.sleep(0.015)
        if node is None or renderer is None:
            return False
        tex = renderer.render_texture(
            node, Graphene.Rect().init(0, 0, CANVAS_W, CANVAS_H)
        )
        return bool(tex.save_to_png(out_path))

    # ------------------------------------------------------------------
    # Cairo + Pango Vector Scene Graph Renderer (Clipped to Pill SDF)
    # ------------------------------------------------------------------
    def _clock_strings(self) -> tuple[str, str]:
        now = datetime.datetime.now()
        use_24 = self.hardware.use_24h if self.clock_24h is None else self.clock_24h
        t_str = now.strftime("%H:%M") if use_24 else now.strftime("%I:%M").lstrip("0")
        d_str = now.strftime("%a %d %b")
        return t_str, d_str

    def _on_cairo_draw(
        self, _area: Gtk.DrawingArea, cr: cairo.Context, _w: int, _h: int
    ) -> None:
        self.hitboxes.clear()

        pw = self.springs["w"].value
        ph = self.springs["h"].value
        pr = self.springs["r"].value
        px = self.springs["cx"].value - pw * 0.5
        py = PILL_TOP_Y

        # Fallback frosted glass fill only if OpenGL ES failed on software/headless Xvfb
        if not self.gl_area.gl_ready:
            cr.save()
            icons.rounded_rect(cr, px, py, pw, ph, pr)
            cr.set_source_rgba(0.08, 0.11, 0.17, 0.88)
            cr.fill_preserve()
            cr.set_source_rgba(1.0, 1.0, 1.0, 0.28)
            cr.set_line_width(1.2)
            cr.stroke()
            cr.restore()

        # Clip ALL vector content strictly inside the live rounded-pill contour
        cr.save()
        icons.rounded_rect(cr, px, py, pw, ph, pr)
        cr.clip()

        a_comp = self.springs["a_compact"].value
        a_osd = self.springs["a_osd"].value
        a_drop = self.springs["a_drop"].value
        a_exp = self.springs["a_expanded"].value

        if a_comp > 0.02:
            self._draw_compact_mode(cr, px, py, pw, ph, a_comp)
        if a_osd > 0.02:
            self._draw_osd_mode(cr, px, py, pw, ph, a_osd)
        if a_drop > 0.02:
            self._draw_drop_hover_mode(cr, px, py, pw, ph, a_drop)
        if a_exp > 0.02 and ph > 95.0:
            self._draw_expanded_deck(cr, px, py, pw, ph, a_exp)

        if self._snap_preview and self._dragging_window:
            ar, ag, ab = self.active_theme.accent_rgb
            icons.rounded_rect(cr, px + 1.5, py + 1.5, pw - 3.0, ph - 3.0, max(2.0, pr - 1.5))
            cr.set_source_rgba(ar, ag, ab, 0.85)
            cr.set_line_width(2.0)
            cr.stroke()

        cr.restore()

    # ------------------------------------------------------------------
    # State 1: Compact Pill (Horizontal & Auto-Vertical Side Pill)
    # ------------------------------------------------------------------
    def _draw_compact_vertical(
        self, cr: cairo.Context, px: float, py: float, pw: float, ph: float, alpha: float
    ) -> None:
        cx = px + pw * 0.5
        clock_str, _ = self._clock_strings()
        parts = clock_str.split(":")
        hh = parts[0] if len(parts) == 2 else clock_str
        mm = parts[1] if len(parts) == 2 else ""
        has_media = self.mpris.has_player
        timer_txt = self.productivity.compact_badge_text

        self.hitboxes.append(
            HitBox("compact_body", px, py, pw, ph, on_click=lambda *_: self.set_state("expanded"))
        )

        # Top cluster: Album art + mini EQ OR status dots
        ty = py + 13.0
        if has_media:
            art_sz = min(26.0, pw - 14.0)
            self._draw_album_art(cr, cx - art_sz * 0.5, ty, art_sz, 7.0, alpha)
            eq_y = ty + art_sz + 8.0
            acc = self.mpris.art_accent
            has_live_fft = max(self.audio.bars, default=0.0) >= 0.025
            t_sec = self.mpris.position_us / 1_000_000.0
            for i in range(4):
                if self.mpris.is_playing:
                    bval = (
                        self.audio.bars[i * 4 + 1]
                        if has_live_fft
                        else 0.28 + 0.42 * (0.5 + 0.5 * math.sin(t_sec * (3.4 + i * 0.85) + i * 1.3))
                    )
                else:
                    bval = 0.14
                bh = max(3.0, min(11.0, 3.0 + bval * 10.0))
                icons.rounded_rect(cr, cx - 7.0 + i * 4.0, eq_y - bh * 0.5, 2.2, bh, 1.1)
                cr.set_source_rgba(min(1.0, acc[0] + 0.2), min(1.0, acc[1] + 0.2), min(1.0, acc[2] + 0.2), 0.92 * alpha)
                cr.fill()
            self.hitboxes.append(
                HitBox("compact_media", px, py, pw, 54.0, on_click=lambda *_: self.toggle_expanded("media"))
            )
            top_end = eq_y + 9.0
        else:
            dots: list[tuple[float, float, float, float]] = []
            if self.hardware.wifi_enabled and self.hardware.wifi_connected:
                dots.append((0.28, 0.90, 0.64, 0.95))
            else:
                dots.append((0.62, 0.68, 0.78, 0.40))
            if self.hardware.bt_connected:
                dots.append((0.38, 0.74, 1.0, 0.96))
            elif self.hardware.bt_powered:
                dots.append((0.48, 0.76, 1.0, 0.52))
            if self.audio.mic_muted:
                dots.append((1.0, 0.42, 0.46, 0.90))
            elif self.audio.muted:
                dots.append((1.0, 0.68, 0.28, 0.90))
            vis_dots = dots[:3]
            for idx, col in enumerate(vis_dots):
                cr.new_sub_path()
                cr.arc(cx, ty + 4.0 + idx * 9.5, 3.0, 0.0, math.tau)
                cr.set_source_rgba(col[0], col[1], col[2], col[3] * alpha)
                cr.fill()
            top_end = ty + 4.0 + max(0, len(vis_dots) - 1) * 9.5 + 8.0

        # Bottom cluster: Battery icon + % / AC
        by = py + ph - 14.0
        bat_txt = f"{self.hardware.battery_pct}%" if self.hardware.battery_present else "AC"
        icons.draw_text(
            cr,
            bat_txt,
            cx,
            by,
            size_px=10.0,
            weight=600,
            color=(0.90, 0.94, 1.0, 0.88 * alpha),
            align="center",
            tabular=True,
        )
        icons.draw_icon_battery(
            cr,
            cx - 10.0,
            by - 19.0,
            20.0,
            10.5,
            self.hardware.battery_pct,
            self.hardware.battery_charging,
            alpha=alpha,
        )
        self.hitboxes.append(
            HitBox("compact_controls", px, by - 24.0, pw, 34.0, on_click=lambda *_: self.toggle_expanded("controls"))
        )
        bot_start = by - 25.0

        # Optional Pomodoro / Timer badge above battery
        if timer_txt:
            badge_h = 18.0
            badge_y = bot_start - badge_h - 6.0
            bot_start = badge_y - 4.0
            icons.rounded_rect(cr, px + 5.0, badge_y, pw - 10.0, badge_h, 9.0)
            cr.set_source_rgba(1.0, 0.70, 0.22, 0.24 * alpha)
            cr.fill_preserve()
            cr.set_source_rgba(1.0, 0.76, 0.30, 0.45 * alpha)
            cr.set_line_width(0.85)
            cr.stroke()
            icons.draw_text(
                cr,
                timer_txt[:5],
                cx,
                badge_y + badge_h * 0.5,
                size_px=9.2,
                weight=700,
                color=(1.0, 0.86, 0.44, 0.98 * alpha),
                align="center",
                tabular=True,
            )
            self.hitboxes.append(
                HitBox("compact_timer", px, badge_y, pw, badge_h, on_click=lambda *_: self.toggle_expanded("focus"))
            )

        # Optically centered vertical readout: Net Speed (default) and/or Clock
        mid_y = (top_end + bot_start) * 0.5
        if self.show_net_speed and not self.show_clock:
            dn_s, up_s = self.hardware.net_speed_vertical_pair
            icons.draw_text(
                cr, dn_s, cx, mid_y - 8.5, size_px=10.5, weight=700,
                color=(0.40, 0.94, 0.74, 0.98 * alpha), align="center", tabular=True, max_width=pw - 6.0,
            )
            icons.draw_text(
                cr, up_s, cx, mid_y + 8.5, size_px=10.0, weight=600,
                color=(0.56, 0.80, 1.0, 0.88 * alpha), align="center", tabular=True, max_width=pw - 6.0,
            )
        elif self.show_clock:
            icons.draw_text(
                cr, hh, cx, mid_y - 9.0, size_px=15.0, weight=700,
                color=(1.0, 1.0, 1.0, 0.98 * alpha), align="center", tabular=True,
            )
            if mm:
                icons.draw_text(
                    cr, mm, cx, mid_y + 9.0, size_px=14.0, weight=600,
                    color=(0.86, 0.92, 1.0, 0.84 * alpha), align="center", tabular=True,
                )
        else:
            icons.draw_text(
                cr, "PILL", cx, mid_y, size_px=10.0, weight=700,
                color=(0.86, 0.92, 1.0, 0.78 * alpha), align="center",
            )

    def _draw_compact_mode(
        self, cr: cairo.Context, px: float, py: float, pw: float, ph: float, alpha: float
    ) -> None:
        if ph > pw * 1.15:
            self._draw_compact_vertical(cr, px, py, pw, ph, alpha)
            return
        cy = py + ph * 0.5
        clock_str, _ = self._clock_strings()
        has_media = self.show_media_eq and (self.mpris.has_player or self.local_music.is_active)
        timer_txt = self.productivity.compact_badge_text

        # Whole-pill fallback click -> expand
        self.hitboxes.append(
            HitBox("compact_body", px, py, pw, ph, on_click=lambda *_: self.set_state("expanded"))
        )

        # Left Cluster: Mini Album Art + 5-bar EQ (if media active) OR Live Connectivity Dots
        lx = px + 13.0
        if has_media:
            art_sz = 22.0
            ay = cy - art_sz * 0.5
            self._draw_album_art(cr, lx, ay, art_sz, 6.5, alpha)
            # Mini 4-bar equalizer
            eq_x = lx + art_sz + 6.0
            acc = self.mpris.art_accent
            has_live_fft = max(self.audio.bars, default=0.0) >= 0.025
            t_sec = self.mpris.position_us / 1_000_000.0
            for i in range(4):
                if self.mpris.is_playing or self.local_music.is_playing:
                    if has_live_fft:
                        bval = self.audio.bars[i * 4 + 1]
                    else:
                        bval = 0.28 + 0.42 * (
                            0.5 + 0.5 * math.sin(t_sec * (3.4 + i * 0.85) + i * 1.3)
                        )
                else:
                    bval = 0.12
                bh = max(3.0, min(14.0, 3.0 + bval * 13.0))
                icons.rounded_rect(cr, eq_x + i * 3.6, cy - bh * 0.5, 2.2, bh, 1.1)
                cr.set_source_rgba(
                    min(1.0, acc[0] + 0.2),
                    min(1.0, acc[1] + 0.2),
                    min(1.0, acc[2] + 0.2),
                    0.92 * alpha,
                )
                cr.fill()
            self.hitboxes.append(
                HitBox(
                    "compact_media",
                    px,
                    py,
                    64.0,
                    ph,
                    on_click=lambda *_: self.toggle_expanded("media"),
                )
            )
            left_end = eq_x + 4 * 3.6
        elif self.show_status_dots:
            # Crisp glowing status dots: Wi-Fi, Bluetooth, Mic/Audio
            dots: list[tuple[float, float, float, float]] = []
            if self.hardware.wifi_enabled and self.hardware.wifi_connected:
                dots.append((0.28, 0.90, 0.64, 0.95))  # Emerald Wi-Fi connected
            else:
                dots.append((0.62, 0.68, 0.78, 0.40))
            if self.hardware.bt_connected:
                dots.append((0.38, 0.74, 1.0, 0.96))   # Sky Blue BT device connected
            elif self.hardware.bt_powered:
                dots.append((0.48, 0.76, 1.0, 0.52))
            if self.audio.mic_muted:
                dots.append((1.0, 0.42, 0.46, 0.90))   # Coral Mic Muted indicator
            elif self.audio.muted:
                dots.append((1.0, 0.68, 0.28, 0.90))

            vis_dots = dots[:3]
            for idx, col in enumerate(vis_dots):
                dx = lx + 4.0 + idx * 9.5
                cr.new_sub_path()
                cr.arc(dx, cy, 3.1, 0.0, math.tau)
                cr.set_source_rgba(col[0], col[1], col[2], col[3] * alpha)
                cr.fill()
            left_end = lx + 4.0 + max(0, len(vis_dots) - 1) * 9.5 + 4.0
        else:
            left_end = px + 14.0

        # Right Cluster: Optional Timer Badge + Live Battery / AC Capsule
        rx = px + pw - 13.0
        if self.show_battery:
            bat_txt = (
                f"{self.hardware.battery_pct}%"
                if self.hardware.battery_present
                else "AC"
            )
            tw_bat, _ = icons.draw_text(
                cr,
                bat_txt,
                rx,
                cy,
                size_px=11.5,
                weight=600,
                color=(0.90, 0.94, 1.0, 0.88 * alpha),
                align="right",
                tabular=True,
            )
            bat_x = rx - tw_bat - 24.0
            icons.draw_icon_battery(
                cr,
                bat_x,
                cy - 5.5,
                20.0,
                11.0,
                self.hardware.battery_pct,
                self.hardware.battery_charging,
                alpha=alpha,
            )
            self.hitboxes.append(
                HitBox(
                    "compact_controls",
                    bat_x - 4.0,
                    py,
                    rx - bat_x + 14.0,
                    ph,
                    on_click=lambda *_: self.toggle_expanded("controls"),
                )
            )
            right_start = bat_x
        else:
            bat_x = rx
            right_start = rx

        if timer_txt:
            badge_w = max(54.0, len(timer_txt) * 7.0 + 16.0)
            badge_x = bat_x - badge_w - 8.0
            right_start = badge_x
            icons.rounded_rect(cr, badge_x, cy - 10.5, badge_w, 21.0, 10.5)
            cr.set_source_rgba(1.0, 0.70, 0.22, 0.22 * alpha)
            cr.fill_preserve()
            cr.set_source_rgba(1.0, 0.76, 0.30, 0.45 * alpha)
            cr.set_line_width(0.9)
            cr.stroke()
            icons.draw_text(
                cr,
                timer_txt,
                badge_x + badge_w * 0.5,
                cy,
                size_px=11.0,
                weight=700,
                color=(1.0, 0.84, 0.42, 0.98 * alpha),
                align="center",
                tabular=True,
            )
            self.hitboxes.append(
                HitBox(
                    "compact_timer",
                    badge_x,
                    py,
                    badge_w,
                    ph,
                    on_click=lambda *_: self.toggle_expanded("focus"),
                )
            )

        # Optically centered primary readout: Net Speed (default) and/or Clock
        center_cx = (left_end + right_start) * 0.5 if right_start > left_end + 36.0 else (px + pw * 0.5)
        avail_w = max(44.0, right_start - left_end - 12.0)
        if self.show_net_speed and self.show_clock:
            center_txt = f"{self.hardware.net_speed_compact_text} · {clock_str}"
            c_sz = 11.0
            c_col = (0.94, 0.98, 1.0, 0.96 * alpha)
        elif self.show_net_speed:
            center_txt = self.hardware.net_speed_compact_text
            c_sz = 11.8
            c_col = (0.64, 0.96, 0.86, 0.96 * alpha)
        elif self.show_clock:
            center_txt = clock_str
            c_sz = 13.5
            c_col = (1.0, 1.0, 1.0, 0.97 * alpha)
        else:
            center_txt = (self.local_music.current_track.title if self.local_music.current_track else (self.mpris.title or "Dynamic Pill"))
            c_sz = 11.5
            c_col = (0.90, 0.94, 1.0, 0.88 * alpha)
        icons.draw_text(
            cr,
            center_txt,
            center_cx,
            cy,
            size_px=c_sz,
            weight=700,
            color=c_col,
            align="center",
            max_width=avail_w,
            tabular=True,
        )

    # ------------------------------------------------------------------
    # State 2: Hardware / Completion Live OSD Popup
    # ------------------------------------------------------------------
    def _draw_osd_mode(
        self, cr: cairo.Context, px: float, py: float, pw: float, ph: float, alpha: float
    ) -> None:
        target_tab = "focus" if self.osd_kind == "alert" else "controls"
        self.hitboxes.append(
            HitBox("osd_body", px, py, pw, ph, on_click=lambda *_: self.toggle_expanded(target_tab))
        )

        cy = py + ph * 0.5
        badge_cx = px + 29.0
        acc = self._current_accent_rgba()[:3]

        # Glowing circular icon medallion
        cr.new_sub_path()
        cr.arc(badge_cx, cy, 17.5, 0.0, math.tau)
        cr.set_source_rgba(acc[0], acc[1], acc[2], 0.22 * alpha)
        cr.fill()

        if self.osd_kind == "volume":
            icons.draw_icon_speaker(
                cr, badge_cx, cy, 18.0, self.osd_value, self.osd_muted, (1.0, 1.0, 1.0, 0.96 * alpha)
            )
        elif self.osd_kind == "mic":
            icons.draw_icon_mic(
                cr, badge_cx, cy, 18.0, self.osd_muted, (1.0, 1.0, 1.0, 0.96 * alpha)
            )
        elif self.osd_kind == "brightness":
            icons.draw_icon_sun(
                cr, badge_cx, cy, 19.0, self.osd_value, (1.0, 0.88, 0.42, 0.98 * alpha)
            )
        elif self.osd_kind == "battery":
            icons.draw_icon_battery(
                cr,
                badge_cx - 10.5,
                cy - 5.5,
                21.0,
                11.0,
                self.osd_value,
                self.hardware.battery_charging,
                alpha=alpha,
            )
        else:
            icons.draw_icon_timer(
                cr, badge_cx, cy, 18.0, (1.0, 0.82, 0.36, 0.98 * alpha)
            )

        lx = px + 56.0
        rx = px + pw - 18.0
        bar_w = max(40.0, rx - lx)

        header_txt = self.osd_title
        if self.osd_subtitle and self.osd_kind in ("volume", "mic"):
            header_txt = f"{self.osd_title} · {self.osd_subtitle}"

        icons.draw_text(
            cr,
            header_txt,
            lx,
            py + 19.5,
            size_px=12.5,
            weight=600,
            color=(1.0, 1.0, 1.0, 0.95 * alpha),
            max_width=bar_w - 48.0,
        )

        if self.osd_kind in ("volume", "mic", "brightness", "battery"):
            if self.osd_kind == "battery" and not self.hardware.battery_present:
                val_label = "AC"
            else:
                val_label = "Off" if self.osd_muted else f"{self.osd_value}%"
            icons.draw_text(
                cr,
                val_label,
                rx,
                py + 19.5,
                size_px=12.5,
                weight=700,
                color=(acc[0] * 0.5 + 0.5, acc[1] * 0.5 + 0.5, acc[2] * 0.5 + 0.5, 0.96 * alpha),
                align="right",
                tabular=True,
            )
            icons.draw_glass_slider(
                cr,
                lx,
                py + 34.5,
                bar_w,
                7.5,
                self.springs["osd_bar"].value,
                accent=acc,
                hovered=False,
                alpha=alpha,
            )
        else:
            icons.draw_text(
                cr,
                self.osd_subtitle,
                lx,
                py + 37.0,
                size_px=11.5,
                weight=500,
                color=(0.82, 0.88, 0.96, 0.82 * alpha),
                max_width=bar_w,
            )

    # ------------------------------------------------------------------
    # State 3: Drag-Over Drop Zone
    # ------------------------------------------------------------------
    def _draw_drop_hover_mode(
        self, cr: cairo.Context, px: float, py: float, pw: float, ph: float, alpha: float
    ) -> None:
        cr.save()
        icons.rounded_rect(cr, px + 9.0, py + 9.0, pw - 18.0, ph - 18.0, 18.0)
        cr.set_source_rgba(0.38, 0.84, 1.0, 0.58 * alpha)
        cr.set_dash([6.0, 4.0])
        cr.set_line_width(1.5)
        cr.stroke()
        cr.restore()

        icons.draw_icon_shelf(cr, px + 46.0, py + ph * 0.5, 26.0, (0.45, 0.86, 1.0, 0.96 * alpha))
        icons.draw_text(
            cr,
            "Drop Files to Pin on Shelf",
            px + 74.0,
            py + ph * 0.5 - 8.5,
            size_px=13.5,
            weight=700,
            color=(1.0, 1.0, 1.0, 0.98 * alpha),
        )
        icons.draw_text(
            cr,
            "Hold files temporarily · Drag out into any app",
            px + 74.0,
            py + ph * 0.5 + 10.5,
            size_px=11.0,
            weight=500,
            color=(0.76, 0.86, 0.98, 0.80 * alpha),
        )

    # ------------------------------------------------------------------
    # State 4: Expanded Command Deck
    # ------------------------------------------------------------------
    def _draw_expanded_deck(
        self, cr: cairo.Context, px: float, py: float, pw: float, ph: float, alpha: float
    ) -> None:
        # 1. Subtle Top Drag-to-Reposition Grip Pill (double-click resets to top-center)
        grip_w = 40.0
        grip_x = px + (pw - grip_w) * 0.5
        icons.rounded_rect(cr, grip_x, py + 6.0, grip_w, 3.6, 1.8)
        grip_hov = self.hovered_id == "window_grip"
        cr.set_source_rgba(1.0, 1.0, 1.0, (0.48 if grip_hov else 0.22) * alpha)
        cr.fill()
        self.hitboxes.append(HitBox("window_grip", grip_x - 16.0, py, grip_w + 32.0, 14.0))

        # 2. Top Navigation Bar (Net Speed / Clock | 5-Tab Switcher | Auto/Pin/Collapse)
        nav_cy = py + 28.0
        clock_str, date_str = self._clock_strings()
        nav_left = (
            self.hardware.net_speed_compact_text
            if (self.show_net_speed and not self.show_clock)
            else f"{clock_str} · {date_str}"
        )
        icons.draw_text(
            cr,
            nav_left,
            px + 14.0,
            nav_cy,
            size_px=10.6,
            weight=600,
            color=(0.76, 0.94, 0.90, 0.90 * alpha) if (self.show_net_speed and not self.show_clock) else (0.88, 0.92, 0.98, 0.86 * alpha),
            max_width=98.0,
            tabular=True,
        )

        # 5-Tab Segmented Glass Switcher (Media | Controls | Focus | Games | Style)
        seg_w = 290.0
        seg_h = 26.0
        seg_x = px + 112.0
        seg_y = nav_cy - seg_h * 0.5
        icons.rounded_rect(cr, seg_x, seg_y, seg_w, seg_h, 13.0)
        cr.set_source_rgba(0.0, 0.0, 0.0, 0.24 * alpha)
        cr.fill_preserve()
        cr.set_source_rgba(1.0, 1.0, 1.0, 0.13 * alpha)
        cr.set_line_width(0.9)
        cr.stroke()

        cell_w = (seg_w - 4.0) / 5.0
        slide_x = seg_x + 2.0 + self.springs["tab_idx"].value * cell_w
        icons.rounded_rect(cr, slide_x, seg_y + 2.0, cell_w, seg_h - 4.0, 11.0)
        cr.set_source_rgba(1.0, 1.0, 1.0, 0.20 * alpha)
        cr.fill_preserve()
        cr.set_source_rgba(1.0, 1.0, 1.0, 0.32 * alpha)
        cr.set_line_width(0.85)
        cr.stroke()

        tabs = [
            ("media", "Media"),
            ("controls", "Controls"),
            ("focus", "Focus"),
            ("games", "Games"),
            ("style", "Style"),
        ]
        for idx, (tid, tlabel) in enumerate(tabs):
            tx = seg_x + 2.0 + idx * cell_w
            is_act = self.active_tab == tid
            icons.draw_text(
                cr,
                tlabel,
                tx + cell_w * 0.5,
                nav_cy,
                size_px=10.6,
                weight=700 if is_act else 500,
                color=(1.0, 1.0, 1.0, (0.98 if is_act else 0.70) * alpha),
                align="center",
                max_width=cell_w - 8.0,
            )
            self.hitboxes.append(
                HitBox(
                    f"tab_{tid}",
                    tx,
                    seg_y,
                    cell_w,
                    seg_h,
                    on_click=lambda _x, _y, t=tid: self.switch_tab(t),
                )
            )

        # Top-Right Utility Buttons: Hover-Auto Toggle, Pin Open, Collapse
        rx = px + pw - 14.0
        # Collapse button
        col_x = rx - 23.0
        icons.draw_glass_card(
            cr,
            col_x,
            nav_cy - 11.5,
            23.0,
            23.0,
            11.5,
            hovered=(self.hovered_id == "btn_collapse"),
            pressed=(self.pressed_id == "btn_collapse"),
            alpha=alpha,
        )
        icons.draw_text(
            cr,
            "×",
            col_x + 11.5,
            nav_cy - 0.5,
            size_px=14.5,
            weight=600,
            color=(0.92, 0.95, 1.0, 0.88 * alpha),
            align="center",
        )
        self.hitboxes.append(
            HitBox(
                "btn_collapse",
                col_x,
                nav_cy - 11.5,
                23.0,
                23.0,
                on_click=lambda *_: self._collapse_now(),
            )
        )

        # Pin Open lock button
        pin_x = col_x - 26.5
        icons.draw_glass_card(
            cr,
            pin_x,
            nav_cy - 11.5,
            23.0,
            23.0,
            11.5,
            hovered=(self.hovered_id == "btn_pin"),
            pressed=(self.pressed_id == "btn_pin"),
            active=self.pinned_open,
            accent=(0.38, 0.76, 1.0),
            alpha=alpha,
        )
        icons.draw_icon_pin(
            cr,
            pin_x + 11.5,
            nav_cy,
            12.0,
            self.pinned_open,
            (1.0, 1.0, 1.0, (0.98 if self.pinned_open else 0.75) * alpha),
        )
        self.hitboxes.append(
            HitBox(
                "btn_pin",
                pin_x,
                nav_cy - 11.5,
                23.0,
                23.0,
                on_click=lambda *_: self._toggle_pin(),
            )
        )

        # Hover-Auto expand toggle button
        auto_x = pin_x - 26.5
        icons.draw_glass_card(
            cr,
            auto_x,
            nav_cy - 11.5,
            23.0,
            23.0,
            11.5,
            hovered=(self.hovered_id == "btn_hover_auto"),
            pressed=(self.pressed_id == "btn_hover_auto"),
            active=self.hover_expand,
            accent=(0.28, 0.84, 0.64),
            alpha=alpha,
        )
        icons.draw_icon_auto_hover(
            cr,
            auto_x + 11.5,
            nav_cy,
            12.0,
            self.hover_expand,
            (1.0, 1.0, 1.0, (0.96 if self.hover_expand else 0.68) * alpha),
        )
        self.hitboxes.append(
            HitBox(
                "btn_hover_auto",
                auto_x,
                nav_cy - 11.5,
                23.0,
                23.0,
                on_click=lambda *_: self._toggle_hover_expand(),
            )
        )

        # Subtle hairline separator below top bar
        cr.move_to(px + 18.0, py + 47.0)
        cr.line_to(px + pw - 18.0, py + 47.0)
        cr.set_source_rgba(1.0, 1.0, 1.0, 0.10 * alpha)
        cr.set_line_width(1.0)
        cr.stroke()

        body_y = py + 56.0
        body_h = ph - 68.0
        if self.active_tab == "media":
            self._draw_tab_media(cr, px + 18.0, body_y, pw - 36.0, body_h, alpha)
        elif self.active_tab == "controls":
            self._draw_tab_controls(cr, px + 18.0, body_y, pw - 36.0, body_h, alpha)
        elif self.active_tab == "focus":
            self._draw_tab_focus_shelf(cr, px + 18.0, body_y, pw - 36.0, body_h, alpha)
        elif self.active_tab == "games":
            self._draw_tab_games(cr, px + 18.0, body_y, pw - 36.0, body_h, alpha)
        else:
            self._draw_tab_style(cr, px + 18.0, body_y, pw - 36.0, body_h, alpha)

    # ------------------------------------------------------------------
    # Tab 4: Built-In Glass Mini-Games (Breaker, Flappy Orb, Neon Snake)
    # ------------------------------------------------------------------
    def _draw_tab_games(
        self, cr: cairo.Context, x: float, y: float, w: float, _h: float, alpha: float
    ) -> None:
        acc = self.active_theme.accent_rgb
        # Top game selector + score + action controls
        g_w = 64.0
        for i, gid in enumerate(MiniGamesEngine.GAME_IDS):
            gx = x + i * (g_w + 5.0)
            hid = f"game_sel_{gid}"
            is_act = self.games.active_game == gid
            icons.draw_glass_card(
                cr, gx, y, g_w, 24.0, 10.0,
                hovered=(self.hovered_id == hid), pressed=(self.pressed_id == hid),
                active=is_act, accent=acc, alpha=alpha,
            )
            icons.draw_text(
                cr, MiniGamesEngine.GAME_LABELS[gid], gx + g_w * 0.5, y + 12.0,
                size_px=10.2, weight=700 if is_act else 500,
                color=(1.0, 1.0, 1.0, (0.98 if is_act else 0.74) * alpha), align="center",
            )
            self.hitboxes.append(
                HitBox(hid, gx, y, g_w, 24.0, on_click=lambda _x, _y, g=gid: (self.games.select_game(g), self._request_redraw()))
            )

        # Score & Best badge
        icons.draw_text(
            cr, f"Score {self.games.score} · Best {self.games.best_score}",
            x + 216.0, y + 12.0, size_px=10.2, weight=600,
            color=(0.90, 0.95, 1.0, 0.88 * alpha), tabular=True, max_width=136.0,
        )

        # Play/Pause & Reset buttons
        rst_x = x + w - 48.0
        icons.draw_glass_card(
            cr, rst_x, y, 48.0, 24.0, 10.0,
            hovered=(self.hovered_id == "game_reset"), pressed=(self.pressed_id == "game_reset"),
            alpha=alpha,
        )
        icons.draw_text(cr, "Reset", rst_x + 24.0, y + 12.0, size_px=9.8, weight=600, color=(0.92, 0.96, 1.0, 0.90 * alpha), align="center")
        self.hitboxes.append(HitBox("game_reset", rst_x, y, 48.0, 24.0, on_click=lambda *_: (self.games.reset_game(), self._request_redraw())))

        pp_x = rst_x - 54.0
        icons.draw_glass_card(
            cr, pp_x, y, 49.0, 24.0, 10.0,
            hovered=(self.hovered_id == "game_play"), pressed=(self.pressed_id == "game_play"),
            active=self.games.running, accent=acc, alpha=alpha,
        )
        icons.draw_text(
            cr, "Pause" if self.games.running else "Play", pp_x + 24.5, y + 12.0,
            size_px=9.8, weight=700, color=(1.0, 1.0, 1.0, 0.96 * alpha), align="center",
        )
        def _toggle_game(*_) -> None:
            self.games.toggle_run()
            if self.games.running:
                self._start_animation()
            else:
                self._request_redraw()
        self.hitboxes.append(HitBox("game_play", pp_x, y, 49.0, 24.0, on_click=_toggle_game))

        # Arena (shrink slightly on Snake to show crisp glass D-pad controls below)
        is_snake = self.games.active_game == "snake"
        arena_y = y + 32.0
        arena_h = 204.0 if is_snake else 238.0
        self.games.draw_arena(cr, x, arena_y, w, arena_h, acc, alpha)

        def _click_arena(mx: float, my: float) -> None:
            self.games.on_arena_click(mx, my)
            if self.games.running:
                self._start_animation()
            else:
                self._request_redraw()

        self.hitboxes.append(HitBox("game_arena", x, arena_y, w, arena_h, on_click=_click_arena))

        if is_snake:
            dp_y = arena_y + arena_h + 6.0
            dirs = [
                ("snake_left", "◀", (-1, 0)),
                ("snake_up", "▲", (0, -1)),
                ("snake_down", "▼", (0, 1)),
                ("snake_right", "▶", (1, 0)),
            ]
            bw = 54.0
            total_w = len(dirs) * bw + (len(dirs) - 1) * 8.0
            sx0 = x + (w - total_w) * 0.5
            for i, (hid, lbl, dvec) in enumerate(dirs):
                bx = sx0 + i * (bw + 8.0)
                icons.draw_glass_card(
                    cr, bx, dp_y, bw, 26.0, 10.0,
                    hovered=(self.hovered_id == hid), pressed=(self.pressed_id == hid),
                    accent=acc, alpha=alpha,
                )
                icons.draw_text(cr, lbl, bx + bw * 0.5, dp_y + 13.0, size_px=11.0, weight=700, color=(1.0, 1.0, 1.0, 0.94 * alpha), align="center")
                def _steer(_mx: float, _my: float, dv=dvec) -> None:
                    self.games.steer_snake(dv)
                    self._start_animation()
                self.hitboxes.append(HitBox(hid, bx, dp_y, bw, 26.0, on_click=_steer))

    # ------------------------------------------------------------------
    # Tab 5: 12 Themes & Pill Customization
    # ------------------------------------------------------------------
    def _draw_tab_style(
        self, cr: cairo.Context, x: float, y: float, w: float, _h: float, alpha: float
    ) -> None:
        acc = self.active_theme.accent_rgb

        # 1. 14 Optical Glass Themes in a crisp 7x2 grid (7 Neutral/Dark + 7 Colour Gradients)
        icons.draw_text(
            cr, "Glass & Gradient Themes (14)", x + 2.0, y + 6.0, size_px=10.2, weight=600,
            color=(0.82, 0.88, 0.96, 0.78 * alpha),
        )
        icons.draw_text(
            cr, self.active_theme.label, x + w - 2.0, y + 6.0, size_px=10.2, weight=700,
            color=(acc[0], acc[1], acc[2], 0.96 * alpha), align="right",
        )

        cols = 7
        gap_x, gap_y = 5.0, 5.0
        sw_w = (w - gap_x * (cols - 1)) / cols
        sw_h = 40.0
        sw_y0 = y + 16.0
        for i, th in enumerate(THEMES):
            r_idx, c_idx = divmod(i, cols)
            sx = x + c_idx * (sw_w + gap_x)
            sy = sw_y0 + r_idx * (sw_h + gap_y)
            is_act = self.theme_id == th.id
            hid = f"theme_{th.id}"
            icons.draw_glass_card(
                cr, sx, sy, sw_w, sw_h, 10.0,
                hovered=(self.hovered_id == hid), pressed=(self.pressed_id == hid),
                active=is_act, accent=th.accent_rgb, alpha=alpha,
            )
            orb_cx = sx + sw_w * 0.5
            orb_cy = sy + 14.5
            pat = cairo.LinearGradient(orb_cx - 8.0, orb_cy - 8.0, orb_cx + 8.0, orb_cy + 8.0)
            pat.add_color_stop_rgba(0.0, th.swatch_a[0], th.swatch_a[1], th.swatch_a[2], 0.96 * alpha)
            pat.add_color_stop_rgba(1.0, th.swatch_b[0], th.swatch_b[1], th.swatch_b[2], 0.96 * alpha)
            cr.new_sub_path()
            cr.arc(orb_cx, orb_cy, 7.2, 0.0, math.tau)
            cr.set_source(pat)
            cr.fill_preserve()
            cr.set_source_rgba(1.0, 1.0, 1.0, (0.88 if is_act else 0.30) * alpha)
            cr.set_line_width(1.1 if is_act else 0.7)
            cr.stroke()
            icons.draw_text(
                cr, th.label, orb_cx, sy + 30.5, size_px=8.8,
                weight=700 if is_act else 500,
                color=(1.0, 1.0, 1.0, (0.98 if is_act else 0.74) * alpha),
                align="center",
                max_width=sw_w - 6.0,
            )
            self.hitboxes.append(
                HitBox(hid, sx, sy, sw_w, sw_h, on_click=lambda _x, _y, tid=th.id: self.set_theme(tid))
            )

        # 2. Optical Sliders: Glass Opacity & Lens Refraction
        row2_y = sw_y0 + 2 * sw_h + gap_y + 9.0
        half_w = (w - 10.0) * 0.5
        sl_h = 46.0

        op_frac = (self.gl_area.glass_alpha - 0.55) / (0.96 - 0.55)
        icons.draw_glass_card(cr, x, row2_y, half_w, sl_h, 12.0, alpha=alpha)
        icons.draw_text(cr, "Opacity", x + 11.0, row2_y + 14.0, size_px=10.0, weight=600, color=(0.86, 0.91, 0.98, 0.84 * alpha))
        icons.draw_text(cr, f"{int(round(self.gl_area.glass_alpha * 100))}%", x + half_w - 11.0, row2_y + 14.0, size_px=10.0, weight=700, color=(1.0, 1.0, 1.0, 0.95 * alpha), align="right", tabular=True)
        op_sx, op_sw = x + 11.0, half_w - 22.0
        icons.draw_glass_slider(
            cr, op_sx, row2_y + 28.0, op_sw, 6.5, op_frac, accent=acc,
            hovered=(self.hovered_id == "slider_opacity" or (self._active_slider_box is not None and self._active_slider_box.box_id == "slider_opacity")),
            alpha=alpha,
        )
        def _drag_op(mx: float, _my: float, sx=op_sx, sw=op_sw) -> None:
            f = max(0.0, min(1.0, (mx - sx) / max(1.0, sw)))
            self.set_glass_opacity(0.55 + f * (0.96 - 0.55))
        self.hitboxes.append(HitBox("slider_opacity", op_sx - 6.0, row2_y + 18.0, op_sw + 12.0, 26.0, on_click=_drag_op, on_drag=_drag_op))

        rx = x + half_w + 10.0
        ref_frac = (self.refraction - 0.2) / (1.8 - 0.2)
        icons.draw_glass_card(cr, rx, row2_y, half_w, sl_h, 12.0, alpha=alpha)
        icons.draw_text(cr, "Refraction", rx + 11.0, row2_y + 14.0, size_px=10.0, weight=600, color=(0.86, 0.91, 0.98, 0.84 * alpha))
        icons.draw_text(cr, f"{int(round(self.refraction * 100))}%", rx + half_w - 11.0, row2_y + 14.0, size_px=10.0, weight=700, color=(1.0, 1.0, 1.0, 0.95 * alpha), align="right", tabular=True)
        rf_sx, rf_sw = rx + 11.0, half_w - 22.0
        icons.draw_glass_slider(
            cr, rf_sx, row2_y + 28.0, rf_sw, 6.5, ref_frac, accent=self.active_theme.swatch_a,
            hovered=(self.hovered_id == "slider_refraction" or (self._active_slider_box is not None and self._active_slider_box.box_id == "slider_refraction")),
            alpha=alpha,
        )
        def _drag_ref(mx: float, _my: float, sx=rf_sx, sw=rf_sw) -> None:
            f = max(0.0, min(1.0, (mx - sx) / max(1.0, sw)))
            self.set_refraction(0.2 + f * (1.8 - 0.2))
        self.hitboxes.append(HitBox("slider_refraction", rf_sx - 6.0, row2_y + 18.0, rf_sw + 12.0, 26.0, on_click=_drag_ref, on_drag=_drag_ref))

        # 3. Orientation & Compact Size
        row3_y = row2_y + sl_h + 8.0
        seg_card_h = 46.0
        ob_w = (half_w - 22.0 - 8.0) / 3.0

        icons.draw_glass_card(cr, x, row3_y, half_w, seg_card_h, 12.0, alpha=alpha)
        icons.draw_text(cr, "Orientation", x + 11.0, row3_y + 12.0, size_px=9.8, weight=600, color=(0.84, 0.90, 0.98, 0.80 * alpha))
        for i, (oval, olabel) in enumerate((("auto", "Auto"), ("horizontal", "Horiz"), ("vertical", "Vert"))):
            bx = x + 11.0 + i * (ob_w + 4.0)
            by = row3_y + 20.0
            hid = f"ori_{oval}"
            is_act = self.orientation_mode == oval
            icons.draw_glass_card(cr, bx, by, ob_w, 20.0, 7.0, hovered=(self.hovered_id == hid), pressed=(self.pressed_id == hid), active=is_act, accent=acc, alpha=alpha)
            icons.draw_text(cr, olabel, bx + ob_w * 0.5, by + 10.0, size_px=9.4, weight=700 if is_act else 500, color=(1.0, 1.0, 1.0, (0.98 if is_act else 0.72) * alpha), align="center")
            self.hitboxes.append(HitBox(hid, bx, by, ob_w, 20.0, on_click=lambda _x, _y, m=oval: self.set_orientation_mode(m)))

        icons.draw_glass_card(cr, rx, row3_y, half_w, seg_card_h, 12.0, alpha=alpha)
        icons.draw_text(cr, "Pill Size", rx + 11.0, row3_y + 12.0, size_px=9.8, weight=600, color=(0.84, 0.90, 0.98, 0.80 * alpha))
        for i, (sval, slabel) in enumerate((("compact", "Small"), ("normal", "Normal"), ("large", "Large"))):
            bx = rx + 11.0 + i * (ob_w + 4.0)
            by = row3_y + 20.0
            hid = f"size_{sval}"
            is_act = self.compact_scale == sval
            icons.draw_glass_card(cr, bx, by, ob_w, 20.0, 7.0, hovered=(self.hovered_id == hid), pressed=(self.pressed_id == hid), active=is_act, accent=acc, alpha=alpha)
            icons.draw_text(cr, slabel, bx + ob_w * 0.5, by + 10.0, size_px=9.4, weight=700 if is_act else 500, color=(1.0, 1.0, 1.0, (0.98 if is_act else 0.72) * alpha), align="center")
            self.hitboxes.append(HitBox(hid, bx, by, ob_w, 20.0, on_click=lambda _x, _y, s=sval: self.set_compact_scale(s)))

        # 4. Customize What to Show on Compact Pill + Open Mode / Glow / Blur / Grad / Dock
        row4_y = row3_y + seg_card_h + 8.0
        chips = [
            ("tog_net", "Net", "On" if self.show_net_speed else "Off", self.show_net_speed, lambda *_: self._toggle_display_flag("show_net_speed")),
            ("tog_clk", "Clock", "On" if self.show_clock else "Off", self.show_clock, lambda *_: self._toggle_display_flag("show_clock")),
            ("tog_bat", "Bat", "On" if self.show_battery else "Off", self.show_battery, lambda *_: self._toggle_display_flag("show_battery")),
            ("tog_open", "Open", "Hover" if self.hover_expand else "Click", self.hover_expand, lambda *_: self._toggle_hover_expand()),
            ("tog_glow", "Glow", "On" if self.hover_glow else "Off", self.hover_glow, lambda *_: self._toggle_display_flag("hover_glow")),
            ("tog_blur", "Blur", "On" if self.backdrop_blur else "Off", self.backdrop_blur, lambda *_: self._toggle_display_flag("backdrop_blur")),
            ("tog_grad", "Grad", "On" if self.pill_gradient else "Off", self.pill_gradient, lambda *_: self._toggle_display_flag("pill_gradient")),
            ("tog_snap", "Snap", "On" if self.auto_dock_center else "Off", self.auto_dock_center, lambda *_: self._toggle_auto_dock_center()),
            ("style_reset", "Dock", "Reset", False, lambda *_: self.reset_position()),
        ]
        cg = 5.0
        cw_chip = (w - cg * (len(chips) - 1)) / len(chips)
        ch_chip = 38.0
        for i, (hid, lbl, sub, active, cb) in enumerate(chips):
            tx = x + i * (cw_chip + cg)
            icons.draw_glass_card(
                cr, tx, row4_y, cw_chip, ch_chip, 10.0,
                hovered=(self.hovered_id == hid), pressed=(self.pressed_id == hid),
                active=active, accent=acc, alpha=alpha,
            )
            icons.draw_text(
                cr, lbl, tx + cw_chip * 0.5, row4_y + 13.5, size_px=9.2, weight=600,
                color=(0.96, 0.98, 1.0, 0.94 * alpha), align="center", max_width=cw_chip - 4.0,
            )
            icons.draw_text(
                cr, sub, tx + cw_chip * 0.5, row4_y + 27.0, size_px=8.8, weight=700,
                color=(acc[0], acc[1], acc[2], 0.96 * alpha) if active else (0.72, 0.78, 0.88, 0.74 * alpha),
                align="center",
            )
            self.hitboxes.append(HitBox(hid, tx, row4_y, cw_chip, ch_chip, on_click=cb))

    def _collapse_now(self) -> None:
        self.pinned_open = False
        self.config.set("pinned_open", False)
        self.set_state("compact")

    def _toggle_pin(self) -> None:
        self.pinned_open = not self.pinned_open
        self.config.set("pinned_open", self.pinned_open)
        self._schedule_hover_close_if_needed(360)
        self._request_redraw()

    def _toggle_hover_expand(self) -> None:
        self.hover_expand = not self.hover_expand
        self.config.set("hover_expand", self.hover_expand)
        self._request_redraw()

    # ------------------------------------------------------------------
    # Tab 1: Media (MPRIS + Album Art + 24-Bar Visualizer + Scrub + Transport)
    # ------------------------------------------------------------------
    def _draw_album_art(
        self, cr: cairo.Context, x: float, y: float, sz: float, r: float, alpha: float
    ) -> None:
        cr.save()
        icons.rounded_rect(cr, x, y, sz, sz, r)
        cr.clip()
        if self.mpris.art_surface is not None:
            iw = max(1, self.mpris.art_surface.get_width())
            ih = max(1, self.mpris.art_surface.get_height())
            cr.save()
            cr.translate(x, y)
            cr.scale(sz / iw, sz / ih)
            cr.set_source_surface(self.mpris.art_surface, 0, 0)
            cr.paint_with_alpha(alpha)
            cr.restore()
        else:
            acc = self.mpris.art_accent
            grad = cairo.LinearGradient(x, y, x + sz, y + sz)
            grad.add_color_stop_rgba(0.0, acc[0] * 0.75, acc[1] * 0.65, acc[2], 0.88 * alpha)
            grad.add_color_stop_rgba(1.0, 0.14, 0.18, 0.28, 0.92 * alpha)
            cr.set_source(grad)
            cr.paint()
            icons.draw_icon_music_note(
                cr, x + sz * 0.5, y + sz * 0.5, sz * 0.46, (1.0, 1.0, 1.0, 0.92 * alpha)
            )
        cr.restore()

        cr.save()
        icons.rounded_rect(cr, x, y, sz, sz, r)
        cr.set_source_rgba(1.0, 1.0, 1.0, 0.22 * alpha)
        cr.set_line_width(1.0)
        cr.stroke()
        cr.restore()

    def _play_local_track(self, idx: int) -> None:
        if self.mpris.is_playing:
            self.mpris.play_pause()
        self.local_music.play_index(idx)
        self._update_spectrum_gate()
        self._request_redraw()

    def _draw_local_playlist(
        self, cr: cairo.Context, x: float, y: float, w: float, _h: float, alpha: float
    ) -> None:
        acc = self.active_theme.accent_rgb
        tracks = self.local_music.tracks
        n_tracks = len(tracks)

        # Header: Local Playlist (N) | Shuffle | Rescan | Now Playing
        icons.draw_text(
            cr,
            f"Local Playlist ({n_tracks})",
            x + 2.0,
            y + 12.0,
            size_px=11.5,
            weight=700,
            color=(0.96, 0.98, 1.0, 0.95 * alpha),
        )

        np_w = 82.0
        np_x = x + w - np_w
        icons.draw_glass_card(
            cr, np_x, y + 1.0, np_w, 22.0, 10.0,
            hovered=(self.hovered_id == "media_view_now"), pressed=(self.pressed_id == "media_view_now"),
            active=True, accent=acc, alpha=alpha,
        )
        icons.draw_text(cr, "Now Playing", np_x + np_w * 0.5, y + 12.0, size_px=9.8, weight=700, color=(1.0, 1.0, 1.0, 0.96 * alpha), align="center")
        self.hitboxes.append(
            HitBox("media_view_now", np_x, y + 1.0, np_w, 22.0, on_click=lambda *_: (setattr(self, "_media_view", "now"), self._request_redraw()))
        )

        sh_w = 56.0
        sh_x = np_x - sh_w - 6.0
        icons.draw_glass_card(
            cr, sh_x, y + 1.0, sh_w, 22.0, 10.0,
            hovered=(self.hovered_id == "local_shuffle"), pressed=(self.pressed_id == "local_shuffle"),
            active=self.local_music.shuffle, accent=acc, alpha=alpha,
        )
        icons.draw_text(cr, "Shuffle", sh_x + sh_w * 0.5, y + 12.0, size_px=9.6, weight=600, color=(1.0, 1.0, 1.0, 0.92 * alpha), align="center")
        self.hitboxes.append(
            HitBox("local_shuffle", sh_x, y + 1.0, sh_w, 22.0, on_click=lambda *_: self.local_music.toggle_shuffle())
        )

        # Scrollable Track List (6 visible rows)
        list_y = y + 29.0
        row_h = 31.0
        max_vis = 6
        list_h = max_vis * row_h + 6.0
        icons.draw_glass_card(cr, x, list_y, w, list_h, 13.0, alpha=alpha * 0.90)

        max_scroll = max(0, n_tracks - max_vis)
        self._playlist_scroll = max(0, min(max_scroll, self._playlist_scroll))

        def _scroll_playlist(step_dir: float) -> None:
            delta = -2 if step_dir > 0 else 2
            self._playlist_scroll = max(0, min(max_scroll, self._playlist_scroll + delta))
            self._request_redraw()

        self.hitboxes.append(HitBox("playlist_scroll_zone", x, list_y, w, list_h, on_scroll=_scroll_playlist))

        if n_tracks == 0:
            msg = "Scanning ~/Music..." if self.local_music.scanning else "No local audio files found in ~/Music"
            icons.draw_text(
                cr, msg, x + w * 0.5, list_y + list_h * 0.5, size_px=11.0, weight=500,
                color=(0.78, 0.84, 0.94, 0.78 * alpha), align="center",
            )
        else:
            for slot in range(min(max_vis, n_tracks - self._playlist_scroll)):
                idx = self._playlist_scroll + slot
                tr = tracks[idx]
                ry = list_y + 3.0 + slot * row_h
                is_cur = idx == self.local_music.current_idx
                hid = f"pl_track_{idx}"
                hov = self.hovered_id == hid
                if is_cur or hov:
                    icons.rounded_rect(cr, x + 5.0, ry + 1.5, w - 16.0, row_h - 3.0, 8.0)
                    cr.set_source_rgba(acc[0], acc[1], acc[2], (0.28 if is_cur else 0.14) * alpha)
                    cr.fill()
                # Track number or playing indicator dot
                if is_cur and self.local_music.is_playing:
                    cr.new_sub_path()
                    cr.arc(x + 18.0, ry + row_h * 0.5, 3.6, 0.0, math.tau)
                    cr.set_source_rgba(acc[0], acc[1], acc[2], 0.98 * alpha)
                    cr.fill()
                else:
                    icons.draw_text(
                        cr, str(idx + 1), x + 18.0, ry + row_h * 0.5, size_px=9.4, weight=600,
                        color=(0.72, 0.78, 0.88, 0.68 * alpha), align="center", tabular=True,
                    )
                icons.draw_text(
                    cr, tr.title, x + 32.0, ry + 10.5, size_px=10.6,
                    weight=700 if is_cur else 600,
                    color=(1.0, 1.0, 1.0, (0.98 if is_cur else 0.88) * alpha),
                    max_width=w - 92.0,
                )
                icons.draw_text(
                    cr, tr.artist, x + 32.0, ry + 22.0, size_px=9.2, weight=500,
                    color=(0.76, 0.82, 0.92, 0.72 * alpha), max_width=w - 92.0,
                )
                icons.draw_text(
                    cr, tr.ext, x + w - 18.0, ry + row_h * 0.5, size_px=8.5, weight=700,
                    color=(acc[0], acc[1], acc[2], 0.82 * alpha) if is_cur else (0.70, 0.76, 0.86, 0.55 * alpha),
                    align="right",
                )
                self.hitboxes.append(
                    HitBox(
                        hid, x + 5.0, ry, w - 16.0, row_h,
                        on_click=lambda _mx, _my, i=idx: self._play_local_track(i),
                        on_scroll=_scroll_playlist,
                    )
                )
            # Scrollbar thumb when >6 tracks
            if n_tracks > max_vis:
                sb_h = max(20.0, (max_vis / n_tracks) * (list_h - 12.0))
                sb_y = list_y + 6.0 + (self._playlist_scroll / max(1, max_scroll)) * (list_h - 12.0 - sb_h)
                icons.rounded_rect(cr, x + w - 7.0, sb_y, 3.2, sb_h, 1.6)
                cr.set_source_rgba(1.0, 1.0, 1.0, 0.36 * alpha)
                cr.fill()

        # Bottom mini transport strip inside Playlist view
        bar_y = list_y + list_h + 7.0
        cur_tr = self.local_music.current_track
        lbl = f"{cur_tr.title} — {cur_tr.artist}" if cur_tr else "Click any song to play locally"
        icons.draw_text(cr, lbl, x + 4.0, bar_y + 15.0, size_px=10.2, weight=600, color=(0.90, 0.94, 1.0, 0.86 * alpha), max_width=w - 116.0)
        for i, (hid, sym, cb) in enumerate((
            ("pl_prev", "⏮", lambda *_: self.local_music.prev_track()),
            ("pl_play", "⏸" if self.local_music.is_playing else "▶", lambda *_: self.local_music.play_pause()),
            ("pl_next", "⏭", lambda *_: self.local_music.next_track()),
        )):
            bx = x + w - 104.0 + i * 36.0
            icons.draw_glass_card(
                cr, bx, bar_y + 1.0, 30.0, 28.0, 10.0,
                hovered=(self.hovered_id == hid), pressed=(self.pressed_id == hid),
                active=(hid == "pl_play" and self.local_music.is_playing), accent=acc, alpha=alpha,
            )
            icons.draw_text(cr, sym, bx + 15.0, bar_y + 15.0, size_px=11.0, weight=700, color=(1.0, 1.0, 1.0, 0.96 * alpha), align="center")
            self.hitboxes.append(HitBox(hid, bx, bar_y + 1.0, 30.0, 28.0, on_click=cb))

    def _draw_tab_media(
        self, cr: cairo.Context, x: float, y: float, w: float, h: float, alpha: float
    ) -> None:
        if self._media_view == "playlist":
            self._draw_local_playlist(cr, x, y, w, h, alpha)
            return

        use_local = self.local_music.is_active or (not self.mpris.has_player and self.local_music.has_tracks)
        acc = self.active_theme.accent_rgb if use_local else (self.mpris.art_accent if self.mpris.has_player else self.active_theme.accent_rgb)

        # Row 1: Hero Album Art (88x88) + Metadata + Player Pill + Playlist Toggle
        art_sz = 88.0
        self._draw_album_art(cr, x, y + 2.0, art_sz, 16.0, alpha)

        tx = x + art_sz + 16.0
        tw = w - art_sz - 16.0

        # Playlist toggle button on top-right of Media header
        pl_lbl = f"Playlist ({len(self.local_music.tracks)})"
        pl_w = max(84.0, len(pl_lbl) * 6.0 + 16.0)
        pl_x = x + w - pl_w
        icons.draw_glass_card(
            cr, pl_x, y + 2.0, pl_w, 21.0, 10.5,
            hovered=(self.hovered_id == "media_view_playlist"), pressed=(self.pressed_id == "media_view_playlist"),
            active=use_local, accent=acc, alpha=alpha,
        )
        icons.draw_text(
            cr, pl_lbl, pl_x + pl_w * 0.5, y + 12.5, size_px=9.8, weight=700,
            color=(1.0, 1.0, 1.0, 0.95 * alpha), align="center",
        )
        self.hitboxes.append(
            HitBox("media_view_playlist", pl_x, y + 2.0, pl_w, 21.0, on_click=lambda *_: (setattr(self, "_media_view", "playlist"), self._request_redraw()))
        )

        # Source player badge
        player_lbl = (
            "Local Music"
            if use_local
            else (self.mpris.player_identity if self.mpris.has_player else "System Audio Monitor")
        )
        if not use_local and len(self.mpris.players) > 1:
            player_lbl += f" ({len(self.mpris.players)}) ▾"

        badge_max = max(72.0, pl_x - tx - 8.0)
        badge_w = min(badge_max, max(82.0, len(player_lbl) * 6.8 + 18.0))
        is_now_playing = self.local_music.is_playing if use_local else self.mpris.is_playing
        icons.draw_glass_card(
            cr,
            tx,
            y + 2.0,
            badge_w,
            21.0,
            10.5,
            hovered=(self.hovered_id == "media_player_cycle"),
            active=is_now_playing,
            accent=acc,
            alpha=alpha,
        )
        icons.draw_text(
            cr,
            player_lbl,
            tx + badge_w * 0.5,
            y + 12.5,
            size_px=10.2,
            weight=600,
            color=(0.94, 0.97, 1.0, 0.92 * alpha),
            align="center",
            max_width=badge_w - 10.0,
        )
        if not use_local and len(self.mpris.players) > 1:
            self.hitboxes.append(
                HitBox(
                    "media_player_cycle",
                    tx,
                    y + 2.0,
                    badge_w,
                    21.0,
                    on_click=lambda *_: self.mpris.cycle_player(),
                )
            )

        if use_local:
            cur_tr = self.local_music.current_track or (self.local_music.tracks[0] if self.local_music.tracks else None)
            title = cur_tr.title if cur_tr else "Local Music Ready"
            subtitle = cur_tr.artist if cur_tr else f"{len(self.local_music.tracks)} local songs in ~/Music"
        else:
            title = self.mpris.title or (
                "Ready to Play" if self.mpris.has_player else "No Active Media Player"
            )
            subtitle = (
                self.mpris.artist
                or self.mpris.album
                or (
                    "Paused"
                    if self.mpris.has_player
                    else f"Live FFT listening on {self.audio.default_sink_desc}"
                )
            )
            if self.mpris.artist and self.mpris.album:
                subtitle = f"{self.mpris.artist} — {self.mpris.album}"

        icons.draw_text(
            cr,
            title,
            tx,
            y + 42.0,
            size_px=15.5,
            weight=700,
            color=(1.0, 1.0, 1.0, 0.98 * alpha),
            max_width=tw,
        )
        icons.draw_text(
            cr,
            subtitle,
            tx,
            y + 64.0,
            size_px=12.0,
            weight=500,
            color=(0.80, 0.86, 0.95, 0.80 * alpha),
            max_width=tw,
        )

        # Row 2: 24-Bar Real-Time Reactive Audio Visualizer Card
        viz_y = y + 102.0
        viz_h = 56.0
        icons.draw_glass_card(cr, x, viz_y, w, viz_h, 14.0, alpha=alpha * 0.85)
        n_bars = len(self.audio.bars)
        pad_x = 18.0
        usable_w = w - pad_x * 2.0
        slot_w = usable_w / max(1, n_bars)
        bar_w = min(5.2, max(3.2, slot_w * 0.30))
        mid_y = viz_y + viz_h * 0.5

        # Subtle acoustic center horizon hairline
        cr.move_to(x + pad_x, mid_y)
        cr.line_to(x + w - pad_x, mid_y)
        cr.set_source_rgba(1.0, 1.0, 1.0, 0.06 * alpha)
        cr.set_line_width(1.0)
        cr.stroke()

        has_live_fft = max(self.audio.bars, default=0.0) >= 0.025
        pos_us_cur = self.local_music.position_us if use_local else self.mpris.position_us
        len_us_cur = self.local_music.duration_us if use_local else self.mpris.length_us
        t_sec = pos_us_cur / 1_000_000.0

        for i, val in enumerate(self.audio.bars):
            rest_contour = 0.08 + 0.06 * math.sin(i * 0.55) ** 2
            if has_live_fft:
                eff_val = max(val, rest_contour)
            elif is_now_playing:
                # Tasteful harmonic acoustic wave when active player is remote or monitor silent
                env = math.sin(math.pi * (i + 0.5) / max(1, n_bars)) ** 0.75
                wave = (
                    0.50 * math.sin(t_sec * 3.8 + i * 0.48)
                    + 0.32 * math.sin(t_sec * 6.1 - i * 0.72)
                    + 0.18 * math.cos(t_sec * 2.3 + i * 0.95)
                )
                eff_val = max(rest_contour, (0.26 + 0.36 * (wave * 0.5 + 0.5)) * env)
            else:
                eff_val = rest_contour * 0.85

            bh = max(4.2, min(viz_h - 12.0, 3.8 + eff_val * (viz_h - 13.0)))
            bx = x + pad_x + i * slot_w + (slot_w - bar_w) * 0.5
            icons.rounded_rect(cr, bx, mid_y - bh * 0.5, bar_w, bh, bar_w * 0.5)
            t = i / max(1, n_bars - 1)
            r_c = min(1.0, acc[0] * (1.0 - 0.25 * t) + 0.28 * t + 0.14)
            g_c = min(1.0, acc[1] * 0.9 + 0.22 * (1.0 - t) + 0.12)
            b_c = min(1.0, acc[2] * 0.85 + 0.35 * t + 0.14)
            bar_a = (0.36 + 0.62 * min(1.0, eff_val * 1.35 + 0.12)) * alpha
            cr.set_source_rgba(r_c, g_c, b_c, bar_a)
            cr.fill()

        # Row 3: Interactive Scrub Bar + Timestamps
        scrub_y = y + 174.0
        pos_sec = pos_us_cur // 1_000_000
        len_sec = len_us_cur // 1_000_000
        rem_sec = max(0, len_sec - pos_sec)

        has_any_player = use_local or self.mpris.has_player
        el_str = f"{pos_sec // 60}:{pos_sec % 60:02d}" if has_any_player else "0:00"
        rem_str = f"-{rem_sec // 60}:{rem_sec % 60:02d}" if len_sec > 0 else "0:00"

        icons.draw_text(
            cr,
            el_str,
            x,
            scrub_y + 4.0,
            size_px=11.0,
            weight=600,
            color=(0.82, 0.87, 0.95, 0.80 * alpha),
            tabular=True,
        )
        icons.draw_text(
            cr,
            rem_str,
            x + w,
            scrub_y + 4.0,
            size_px=11.0,
            weight=600,
            color=(0.82, 0.87, 0.95, 0.80 * alpha),
            align="right",
            tabular=True,
        )

        bar_x = x + 44.0
        bar_w = w - 88.0
        scrub_hov = (
            self.hovered_id == "media_scrub"
            or (self._active_slider_box and self._active_slider_box.box_id == "media_scrub")
        )
        prog_cur = (pos_us_cur / len_us_cur) if len_us_cur > 0 else (0.0 if use_local else self.mpris.progress)
        icons.draw_glass_slider(
            cr,
            bar_x,
            scrub_y,
            bar_w,
            8.0,
            prog_cur,
            accent=acc,
            hovered=bool(scrub_hov),
            alpha=alpha,
        )
        if has_any_player and len_us_cur > 0:
            def seek_at(mx: float, _my: float, local=use_local) -> None:
                frac = (mx - bar_x) / max(1.0, bar_w)
                if local:
                    self.local_music.seek_fraction(frac)
                else:
                    self.mpris.seek_fraction(frac)

            self.hitboxes.append(
                HitBox(
                    "media_scrub",
                    bar_x - 6.0,
                    scrub_y - 8.0,
                    bar_w + 12.0,
                    24.0,
                    on_click=seek_at,
                    on_drag=seek_at,
                )
            )

        # Row 4: Transport Controls (Prev | Play/Pause | Next) + Inline Output Volume
        ctrl_cy = y + 230.0
        has_p = has_any_player
        prev_a = (0.92 if (use_local or (self.mpris.has_player and self.mpris.can_go_prev)) else 0.42) * alpha
        play_a = (0.98 if has_p else 0.50) * alpha
        next_a = (0.92 if (use_local or (self.mpris.has_player and self.mpris.can_go_next)) else 0.42) * alpha

        # Prev
        prev_x = x + 16.0
        icons.draw_glass_card(
            cr,
            prev_x,
            ctrl_cy - 18.0,
            36.0,
            36.0,
            18.0,
            hovered=(self.hovered_id == "media_prev" and has_p),
            pressed=(self.pressed_id == "media_prev" and has_p),
            alpha=alpha * (1.0 if has_p else 0.65),
        )
        icons.draw_icon_skip(cr, prev_x + 18.0, ctrl_cy, 15.0, -1, (1.0, 1.0, 1.0, prev_a))
        self.hitboxes.append(
            HitBox(
                "media_prev",
                prev_x,
                ctrl_cy - 18.0,
                36.0,
                36.0,
                on_click=(lambda *_: self.local_music.prev_track()) if use_local else (lambda *_: self.mpris.previous_track()),
            )
        )

        # Play / Pause Hero Button
        play_x = prev_x + 46.0
        icons.draw_glass_card(
            cr,
            play_x,
            ctrl_cy - 22.0,
            44.0,
            44.0,
            22.0,
            hovered=(self.hovered_id == "media_play" and has_p),
            pressed=(self.pressed_id == "media_play" and has_p),
            active=has_p,
            accent=acc,
            alpha=alpha * (1.0 if has_p else 0.70),
        )
        icons.draw_icon_play_pause(
            cr,
            play_x + 22.0,
            ctrl_cy,
            18.0,
            is_now_playing,
            (1.0, 1.0, 1.0, play_a),
        )
        self.hitboxes.append(
            HitBox(
                "media_play",
                play_x,
                ctrl_cy - 22.0,
                44.0,
                44.0,
                on_click=(lambda *_: self.local_music.play_pause()) if use_local else (lambda *_: self.mpris.play_pause()),
            )
        )

        # Next
        next_x = play_x + 54.0
        icons.draw_glass_card(
            cr,
            next_x,
            ctrl_cy - 18.0,
            36.0,
            36.0,
            18.0,
            hovered=(self.hovered_id == "media_next" and has_p),
            pressed=(self.pressed_id == "media_next" and has_p),
            alpha=alpha * (1.0 if has_p else 0.65),
        )
        icons.draw_icon_skip(cr, next_x + 18.0, ctrl_cy, 15.0, 1, (1.0, 1.0, 1.0, next_a))
        self.hitboxes.append(
            HitBox(
                "media_next",
                next_x,
                ctrl_cy - 18.0,
                36.0,
                36.0,
                on_click=(lambda *_: self.local_music.next_track()) if use_local else (lambda *_: self.mpris.next_track()),
            )
        )

        # Inline Volume Mini-Control on Right Side of Transport Row
        spk_x = x + 214.0
        icons.draw_glass_card(
            cr,
            spk_x,
            ctrl_cy - 15.0,
            30.0,
            30.0,
            15.0,
            hovered=(self.hovered_id == "media_mute"),
            active=self.audio.muted,
            accent=(1.0, 0.42, 0.45),
            alpha=alpha,
        )
        icons.draw_icon_speaker(
            cr,
            spk_x + 15.0,
            ctrl_cy,
            15.0,
            self.audio.volume,
            self.audio.muted,
            (1.0, 1.0, 1.0, 0.92 * alpha),
        )
        self.hitboxes.append(
            HitBox(
                "media_mute",
                spk_x,
                ctrl_cy - 15.0,
                30.0,
                30.0,
                on_click=lambda *_: self.audio.toggle_mute(),
            )
        )

        vbar_x = spk_x + 38.0
        vbar_w = (x + w) - vbar_x - 38.0
        vol_frac = 0.0 if self.audio.muted else min(1.0, self.audio.volume / 100.0)
        v_hov = self.hovered_id == "media_vol" or (
            self._active_slider_box and self._active_slider_box.box_id == "media_vol"
        )
        icons.draw_glass_slider(
            cr,
            vbar_x,
            ctrl_cy - 4.0,
            vbar_w,
            8.0,
            vol_frac,
            accent=(0.38, 0.76, 1.0),
            hovered=bool(v_hov),
            alpha=alpha,
        )
        icons.draw_text(
            cr,
            f"{self.audio.volume}%",
            x + w,
            ctrl_cy,
            size_px=11.0,
            weight=600,
            color=(0.86, 0.90, 0.98, 0.86 * alpha),
            align="right",
            tabular=True,
        )

        def set_mvol(mx: float, _my: float) -> None:
            pct = int(round(max(0.0, min(1.0, (mx - vbar_x) / max(1.0, vbar_w))) * 100.0))
            self.audio.set_volume(pct)

        self.hitboxes.append(
            HitBox(
                "media_vol",
                vbar_x - 4.0,
                ctrl_cy - 14.0,
                vbar_w + 8.0,
                28.0,
                on_click=set_mvol,
                on_drag=set_mvol,
                on_scroll=lambda d: self.audio.adjust_volume(int(d * 3), show_osd=False),
            )
        )

    # ------------------------------------------------------------------
    # Tab 2: Quick Controls, Audio Switcher & System Arc Gauges
    # ------------------------------------------------------------------
    def _draw_tab_controls(
        self, cr: cairo.Context, x: float, y: float, w: float, _h: float, alpha: float
    ) -> None:
        # Row 1: Output Volume & Screen Brightness Capsule Sliders side-by-side
        col_gap = 12.0
        half_w = (w - col_gap) * 0.5

        # Volume Card
        icons.draw_glass_card(cr, x, y, half_w, 50.0, 14.0, alpha=alpha)
        icons.draw_icon_speaker(
            cr,
            x + 20.0,
            y + 25.0,
            16.0,
            self.audio.volume,
            self.audio.muted,
            (1.0, 1.0, 1.0, 0.94 * alpha),
        )
        self.hitboxes.append(
            HitBox(
                "ctrl_mute_btn",
                x + 4.0,
                y + 4.0,
                32.0,
                42.0,
                on_click=lambda *_: self.audio.toggle_mute(),
            )
        )
        icons.draw_text(
            cr,
            "Muted" if self.audio.muted else "Volume",
            x + 38.0,
            y + 15.5,
            size_px=11.0,
            weight=600,
            color=(0.88, 0.92, 0.98, 0.88 * alpha),
        )
        icons.draw_text(
            cr,
            f"{self.audio.volume}%",
            x + half_w - 12.0,
            y + 15.5,
            size_px=11.0,
            weight=700,
            color=(1.0, 1.0, 1.0, 0.95 * alpha),
            align="right",
            tabular=True,
        )
        vs_x = x + 38.0
        vs_w = half_w - 50.0
        v_frac = 0.0 if self.audio.muted else min(1.0, self.audio.volume / 100.0)
        ctrl_v_hov = self.hovered_id == "ctrl_vol_slider" or (
            self._active_slider_box and self._active_slider_box.box_id == "ctrl_vol_slider"
        )
        icons.draw_glass_slider(
            cr,
            vs_x,
            y + 30.0,
            vs_w,
            8.0,
            v_frac,
            accent=(0.36, 0.76, 1.0),
            hovered=bool(ctrl_v_hov),
            alpha=alpha,
        )

        def drag_vol(mx: float, _my: float) -> None:
            pct = int(round(max(0.0, min(1.0, (mx - vs_x) / max(1.0, vs_w))) * 100.0))
            self.audio.set_volume(pct)

        self.hitboxes.append(
            HitBox(
                "ctrl_vol_slider",
                vs_x - 4.0,
                y + 22.0,
                vs_w + 8.0,
                24.0,
                on_click=drag_vol,
                on_drag=drag_vol,
                on_scroll=lambda d: self.audio.adjust_volume(int(d * 3), show_osd=False),
            )
        )

        # Brightness Card
        bx = x + half_w + col_gap
        icons.draw_glass_card(cr, bx, y, half_w, 50.0, 14.0, alpha=alpha)
        icons.draw_icon_sun(
            cr,
            bx + 20.0,
            y + 25.0,
            17.0,
            self.hardware.brightness,
            (1.0, 0.86, 0.38, 0.96 * alpha),
        )
        icons.draw_text(
            cr,
            "Brightness",
            bx + 38.0,
            y + 15.5,
            size_px=11.0,
            weight=600,
            color=(0.88, 0.92, 0.98, 0.88 * alpha),
        )
        b_lbl = f"{self.hardware.brightness}%" if self.hardware.brightness_available else "N/A"
        icons.draw_text(
            cr,
            b_lbl,
            bx + half_w - 12.0,
            y + 15.5,
            size_px=11.0,
            weight=700,
            color=(1.0, 1.0, 1.0, 0.95 * alpha),
            align="right",
            tabular=True,
        )
        bs_x = bx + 38.0
        bs_w = half_w - 50.0
        ctrl_b_hov = self.hovered_id == "ctrl_bright_slider" or (
            self._active_slider_box and self._active_slider_box.box_id == "ctrl_bright_slider"
        )
        icons.draw_glass_slider(
            cr,
            bs_x,
            y + 30.0,
            bs_w,
            8.0,
            self.hardware.brightness / 100.0,
            accent=(1.0, 0.78, 0.28),
            hovered=bool(ctrl_b_hov),
            alpha=alpha,
        )
        if self.hardware.brightness_available:
            def drag_bright(mx: float, _my: float) -> None:
                pct = int(round(max(0.01, min(1.0, (mx - bs_x) / max(1.0, bs_w))) * 100.0))
                self.hardware.set_brightness(pct)

            self.hitboxes.append(
                HitBox(
                    "ctrl_bright_slider",
                    bs_x - 4.0,
                    y + 22.0,
                    bs_w + 8.0,
                    24.0,
                    on_click=drag_bright,
                    on_drag=drag_bright,
                    on_scroll=lambda d: self.hardware.adjust_brightness(int(d * 4), show_osd=False),
                )
            )

        # Row 2: 3 Quick Action Tiles (Wi-Fi | Bluetooth | Mic)
        r2_y = y + 60.0
        tile_gap = 10.0
        tile_w = (w - tile_gap * 2.0) / 3.0
        tile_h = 48.0

        # Wi-Fi Tile
        icons.draw_glass_card(
            cr,
            x,
            r2_y,
            tile_w,
            tile_h,
            13.0,
            hovered=(self.hovered_id == "tile_wifi"),
            pressed=(self.pressed_id == "tile_wifi"),
            active=self.hardware.wifi_enabled and self.hardware.wifi_connected,
            accent=(0.24, 0.78, 0.62),
            alpha=alpha,
        )
        icons.draw_icon_wifi(
            cr,
            x + 20.0,
            r2_y + 24.0,
            16.0,
            self.hardware.wifi_enabled,
            self.hardware.wifi_connected,
            (1.0, 1.0, 1.0, 0.96 * alpha),
        )
        icons.draw_text(
            cr, "Wi-Fi", x + 36.0, r2_y + 16.5, size_px=11.5, weight=700, color=(1.0, 1.0, 1.0, 0.96 * alpha)
        )
        icons.draw_text(
            cr,
            self.hardware.wifi_ssid,
            x + 36.0,
            r2_y + 32.5,
            size_px=10.0,
            weight=500,
            color=(0.82, 0.90, 0.98, 0.80 * alpha),
            max_width=tile_w - 44.0,
        )
        self.hitboxes.append(
            HitBox("tile_wifi", x, r2_y, tile_w, tile_h, on_click=lambda *_: self.hardware.toggle_wifi())
        )

        # Bluetooth Tile
        bt_x = x + tile_w + tile_gap
        icons.draw_glass_card(
            cr,
            bt_x,
            r2_y,
            tile_w,
            tile_h,
            13.0,
            hovered=(self.hovered_id == "tile_bt"),
            pressed=(self.pressed_id == "tile_bt"),
            active=self.hardware.bt_powered,
            accent=(0.34, 0.68, 1.0),
            alpha=alpha,
        )
        icons.draw_icon_bluetooth(
            cr,
            bt_x + 20.0,
            r2_y + 24.0,
            16.0,
            self.hardware.bt_powered,
            self.hardware.bt_connected,
            (1.0, 1.0, 1.0, 0.96 * alpha),
        )
        icons.draw_text(
            cr,
            "Bluetooth",
            bt_x + 36.0,
            r2_y + 16.5,
            size_px=11.5,
            weight=700,
            color=(1.0, 1.0, 1.0, 0.96 * alpha),
        )
        bt_sub = (
            self.hardware.bt_device_name
            if self.hardware.bt_connected
            else ("On" if self.hardware.bt_powered else "Off")
        )
        icons.draw_text(
            cr,
            bt_sub,
            bt_x + 36.0,
            r2_y + 32.5,
            size_px=10.0,
            weight=500,
            color=(0.82, 0.90, 0.98, 0.80 * alpha),
            max_width=tile_w - 44.0,
        )
        self.hitboxes.append(
            HitBox(
                "tile_bt",
                bt_x,
                r2_y,
                tile_w,
                tile_h,
                on_click=lambda *_: self.hardware.toggle_bluetooth(),
            )
        )

        # Microphone Tile (Click to mute, scroll to adjust mic gain)
        mic_x = bt_x + tile_w + tile_gap
        icons.draw_glass_card(
            cr,
            mic_x,
            r2_y,
            tile_w,
            tile_h,
            13.0,
            hovered=(self.hovered_id == "tile_mic"),
            pressed=(self.pressed_id == "tile_mic"),
            active=not self.audio.mic_muted,
            accent=(0.30, 0.80, 0.62) if not self.audio.mic_muted else (1.0, 0.38, 0.44),
            alpha=alpha,
        )
        icons.draw_icon_mic(
            cr,
            mic_x + 20.0,
            r2_y + 24.0,
            16.0,
            self.audio.mic_muted,
            (1.0, 1.0, 1.0, 0.96 * alpha),
        )
        icons.draw_text(
            cr,
            "Mic",
            mic_x + 36.0,
            r2_y + 16.5,
            size_px=11.5,
            weight=700,
            color=(1.0, 1.0, 1.0, 0.96 * alpha),
        )
        mic_sub = "Muted" if self.audio.mic_muted else f"Live · {self.audio.mic_volume}%"
        icons.draw_text(
            cr,
            mic_sub,
            mic_x + 36.0,
            r2_y + 32.5,
            size_px=10.0,
            weight=500,
            color=(0.82, 0.90, 0.98, 0.80 * alpha),
            max_width=tile_w - 44.0,
            tabular=True,
        )
        self.hitboxes.append(
            HitBox(
                "tile_mic",
                mic_x,
                r2_y,
                tile_w,
                tile_h,
                on_click=lambda *_: self.audio.toggle_mic_mute(show_osd=False),
                on_scroll=lambda d: self.audio.set_mic_volume(
                    self.audio.mic_volume + int(d * 4), show_osd=False
                ),
            )
        )

        # Row 3: Audio Output & Input Switcher Cards
        r3_y = y + 118.0
        sw_h = 34.0
        icons.draw_glass_card(
            cr,
            x,
            r3_y,
            half_w,
            sw_h,
            11.0,
            hovered=(self.hovered_id == "switch_sink"),
            active=(self._audio_picker_mode == "sink"),
            accent=(0.38, 0.74, 1.0),
            alpha=alpha,
        )
        icons.draw_text(
            cr,
            f"Out: {self.audio.default_sink_desc}",
            x + 12.0,
            r3_y + sw_h * 0.5,
            size_px=10.8,
            weight=600,
            color=(0.94, 0.97, 1.0, 0.92 * alpha),
            max_width=half_w - 30.0,
        )
        icons.draw_text(
            cr,
            "▾",
            x + half_w - 11.0,
            r3_y + sw_h * 0.5,
            size_px=11.0,
            weight=700,
            color=(0.80, 0.88, 1.0, 0.80 * alpha),
            align="right",
        )
        self.hitboxes.append(
            HitBox(
                "switch_sink",
                x,
                r3_y,
                half_w,
                sw_h,
                on_click=lambda *_: self._toggle_audio_picker("sink"),
            )
        )

        icons.draw_glass_card(
            cr,
            bx,
            r3_y,
            half_w,
            sw_h,
            11.0,
            hovered=(self.hovered_id == "switch_source"),
            active=(self._audio_picker_mode == "source"),
            accent=(0.38, 0.74, 1.0),
            alpha=alpha,
        )
        icons.draw_text(
            cr,
            f"In: {self.audio.default_source_desc}",
            bx + 12.0,
            r3_y + sw_h * 0.5,
            size_px=10.8,
            weight=600,
            color=(0.94, 0.97, 1.0, 0.92 * alpha),
            max_width=half_w - 30.0,
        )
        icons.draw_text(
            cr,
            "▾",
            bx + half_w - 11.0,
            r3_y + sw_h * 0.5,
            size_px=11.0,
            weight=700,
            color=(0.80, 0.88, 1.0, 0.80 * alpha),
            align="right",
        )
        self.hitboxes.append(
            HitBox(
                "switch_source",
                bx,
                r3_y,
                half_w,
                sw_h,
                on_click=lambda *_: self._toggle_audio_picker("source"),
            )
        )

        gauges_y = y + 206.0
        if self._audio_picker_mode:
            devs = (
                self.audio.sinks
                if self._audio_picker_mode == "sink"
                else self.audio.sources
            )
            max_dev_scroll = max(0, len(devs) - 4)
            self._audio_picker_scroll = max(
                0, min(max_dev_scroll, self._audio_picker_scroll)
            )
            vis_devs = devs[self._audio_picker_scroll : self._audio_picker_scroll + 4]
            py_list = r3_y + sw_h + 6.0

            def scroll_devs(step_dir: float) -> None:
                self._audio_picker_scroll = max(
                    0, min(max_dev_scroll, self._audio_picker_scroll - int(step_dir))
                )
                self._request_redraw()

            for idx, dev in enumerate(vis_devs):
                dy = py_list + idx * 25.0
                hid = f"audiodev_{dev.node_id}"
                icons.draw_glass_card(
                    cr,
                    x,
                    dy,
                    w,
                    22.0,
                    9.0,
                    hovered=(self.hovered_id == hid),
                    active=dev.is_default,
                    accent=(0.28, 0.82, 0.62),
                    alpha=alpha,
                )
                prefix = "✓ " if dev.is_default else "   "
                icons.draw_text(
                    cr,
                    f"{prefix}{dev.description}",
                    x + 12.0,
                    dy + 11.0,
                    size_px=10.5,
                    weight=600 if dev.is_default else 500,
                    color=(1.0, 1.0, 1.0, 0.94 * alpha),
                    max_width=w - 24.0,
                )
                self.hitboxes.append(
                    HitBox(
                        hid,
                        x,
                        dy,
                        w,
                        22.0,
                        on_click=lambda _x, _y, nid=dev.node_id, m=self._audio_picker_mode: self._select_audio_device(m, nid),
                        on_scroll=scroll_devs,
                    )
                )
            if vis_devs:
                list_total_h = len(vis_devs) * 25.0 - 3.0
                if len(devs) > 4:
                    sb_x = x + w + 4.0
                    icons.rounded_rect(cr, sb_x, py_list, 2.6, list_total_h, 1.3)
                    cr.set_source_rgba(1.0, 1.0, 1.0, 0.14 * alpha)
                    cr.fill()
                    th_h = max(16.0, list_total_h * (4.0 / len(devs)))
                    th_y = py_list + (list_total_h - th_h) * (
                        self._audio_picker_scroll / max(1, max_dev_scroll)
                    )
                    icons.rounded_rect(cr, sb_x, th_y, 2.6, th_h, 1.3)
                    cr.set_source_rgba(0.45, 0.82, 1.0, 0.78 * alpha)
                    cr.fill()
                gauges_y += max(26.0, len(vis_devs) * 25.0 + 4.0)

        # Row 4: 3 Optical Arc Gauges (CPU | RAM | Battery) + 1-Click Clear RAM & Clear Storage
        gauges_w = 300.0
        g_step = gauges_w / 3.0
        icons.draw_arc_gauge(
            cr,
            x + g_step * 0.5,
            gauges_y,
            radius=24.0,
            thickness=4.8,
            fraction=self.hardware.cpu_pct / 100.0,
            accent=(0.38, 0.76, 1.0) if self.hardware.cpu_pct < 80 else (1.0, 0.48, 0.38),
            value_text=f"{int(round(self.hardware.cpu_pct))}%",
            label="CPU",
            sub_text="Processor",
            alpha=alpha,
        )
        icons.draw_arc_gauge(
            cr,
            x + g_step * 1.5,
            gauges_y,
            radius=24.0,
            thickness=4.8,
            fraction=self.hardware.ram_pct / 100.0,
            accent=(0.62, 0.52, 1.0),
            value_text=f"{int(round(self.hardware.ram_pct))}%",
            label="RAM",
            sub_text=f"{self.hardware.ram_used_gb:.1f}/{self.hardware.ram_total_gb:.0f} GB",
            alpha=alpha,
        )
        bat_acc = (
            (0.24, 0.90, 0.58)
            if self.hardware.battery_charging
            else ((1.0, 0.42, 0.42) if self.hardware.battery_pct <= 20 else (0.32, 0.86, 0.68))
        )
        icons.draw_arc_gauge(
            cr,
            x + g_step * 2.5,
            gauges_y,
            radius=24.0,
            thickness=4.8,
            fraction=self.hardware.battery_pct / 100.0,
            accent=bat_acc,
            value_text=f"{self.hardware.battery_pct}%" if self.hardware.battery_present else "AC",
            label="Battery" if self.hardware.battery_present else "Power",
            sub_text=self.hardware.battery_status_label,
            alpha=alpha,
        )

        # Right side of Row 4: 1-Click Clear RAM & Clear Storage cards
        act_x = x + gauges_w + 10.0
        act_w = w - gauges_w - 10.0
        act_h = 34.0
        ram_y = gauges_y - 30.0
        stg_y = ram_y + act_h + 6.0

        def _do_clear_ram(*_) -> None:
            if self._cleaning_ram:
                return
            self._cleaning_ram = True
            self._ram_status = "Clearing..."
            self._request_redraw()

            def _done(msg: str) -> None:
                self._cleaning_ram = False
                self._ram_status = msg
                self._request_redraw()

            self.hardware.clear_ram_cache_async(_done)

        def _do_clear_storage(*_) -> None:
            if self._cleaning_storage:
                return
            self._cleaning_storage = True
            self._storage_status = "Cleaning..."
            self._request_redraw()

            def _done(msg: str) -> None:
                self._cleaning_storage = False
                self._storage_status = msg
                self._request_redraw()

            self.hardware.clear_safe_storage_async(_done)

        icons.draw_glass_card(
            cr, act_x, ram_y, act_w, act_h, 11.0,
            hovered=(self.hovered_id == "btn_clear_ram"), pressed=(self.pressed_id == "btn_clear_ram"),
            active=self._cleaning_ram, accent=(0.62, 0.52, 1.0), alpha=alpha,
        )
        icons.draw_text(cr, "Clear RAM", act_x + 11.0, ram_y + 11.5, size_px=10.2, weight=700, color=(1.0, 1.0, 1.0, 0.95 * alpha))
        icons.draw_text(cr, self._ram_status, act_x + 11.0, ram_y + 24.0, size_px=9.0, weight=600, color=(0.76, 0.72, 1.0, 0.88 * alpha), max_width=act_w - 20.0)
        self.hitboxes.append(HitBox("btn_clear_ram", act_x, ram_y, act_w, act_h, on_click=_do_clear_ram))

        icons.draw_glass_card(
            cr, act_x, stg_y, act_w, act_h, 11.0,
            hovered=(self.hovered_id == "btn_clear_storage"), pressed=(self.pressed_id == "btn_clear_storage"),
            active=self._cleaning_storage, accent=(0.28, 0.88, 0.68), alpha=alpha,
        )
        icons.draw_text(cr, "Clear Storage", act_x + 11.0, stg_y + 11.5, size_px=10.2, weight=700, color=(1.0, 1.0, 1.0, 0.95 * alpha))
        icons.draw_text(cr, self._storage_status, act_x + 11.0, stg_y + 24.0, size_px=9.0, weight=600, color=(0.48, 0.94, 0.78, 0.88 * alpha), max_width=act_w - 20.0)
        self.hitboxes.append(HitBox("btn_clear_storage", act_x, stg_y, act_w, act_h, on_click=_do_clear_storage))

    def _toggle_audio_picker(self, mode: str) -> None:
        self.audio.refresh_devices_sync()
        self._audio_picker_scroll = 0
        if self._audio_picker_mode == mode:
            self._audio_picker_mode = ""
        else:
            self._audio_picker_mode = mode
        self._recompute_morph_targets()

    def _select_audio_device(self, mode: str, node_id: int) -> None:
        if mode == "sink":
            self.audio.set_default_sink(node_id)
        else:
            self.audio.set_default_source(node_id)
        self._audio_picker_mode = ""
        self._recompute_morph_targets()

    # ------------------------------------------------------------------
    # Tab 3: Productivity (Pomodoro / Timer / Stopwatch + File Drop Shelf)
    # ------------------------------------------------------------------
    def _draw_tab_focus_shelf(
        self, cr: cairo.Context, x: float, y: float, w: float, _h: float, alpha: float
    ) -> None:
        left_w = 214.0
        right_x = x + left_w + 14.0
        right_w = w - left_w - 14.0

        # LEFT PANEL: Pomodoro / Timer / Stopwatch
        icons.draw_glass_card(cr, x, y, left_w, 268.0, 16.0, alpha=alpha * 0.9)

        # Mode switcher pills
        modes = [("pomodoro", "Pomo"), ("timer", "Timer"), ("stopwatch", "Watch")]
        mw = (left_w - 20.0) / 3.0
        for idx, (mid, mlbl) in enumerate(modes):
            mx = x + 10.0 + idx * mw
            is_m = self.productivity.mode == mid
            icons.draw_glass_card(
                cr,
                mx + 1.5,
                y + 10.0,
                mw - 3.0,
                23.0,
                11.0,
                hovered=(self.hovered_id == f"pmode_{mid}"),
                active=is_m,
                accent=(1.0, 0.68, 0.24),
                alpha=alpha,
            )
            icons.draw_text(
                cr,
                mlbl,
                mx + mw * 0.5,
                y + 21.5,
                size_px=10.5,
                weight=700 if is_m else 500,
                color=(1.0, 1.0, 1.0, (0.98 if is_m else 0.72) * alpha),
                align="center",
            )
            self.hitboxes.append(
                HitBox(
                    f"pmode_{mid}",
                    mx,
                    y + 10.0,
                    mw,
                    23.0,
                    on_click=lambda _x, _y, m=mid: self.productivity.set_mode(m),
                )
            )

        # Circular Dial Ring
        dial_cx = x + left_w * 0.5
        dial_cy = y + 114.0
        dial_r = 58.0
        cr.save()
        cr.set_line_width(5.5)
        cr.set_line_cap(cairo.LINE_CAP_ROUND)
        cr.new_sub_path()
        cr.arc(dial_cx, dial_cy, dial_r, 0.0, math.tau)
        cr.set_source_rgba(1.0, 1.0, 1.0, 0.10 * alpha)
        cr.stroke()

        prog = self.productivity.progress
        if prog > 0.003:
            p_col = (
                (0.28, 0.88, 0.62)
                if (self.productivity.mode == "pomodoro" and self.productivity.pomo_phase != "focus")
                else (1.0, 0.70, 0.24)
            )
            cr.new_sub_path()
            cr.arc(
                dial_cx,
                dial_cy,
                dial_r,
                -math.pi * 0.5,
                -math.pi * 0.5 + math.tau * prog,
            )
            cr.set_source_rgba(p_col[0], p_col[1], p_col[2], 0.96 * alpha)
            cr.stroke()
        cr.restore()

        icons.draw_text(
            cr,
            self.productivity.display_time,
            dial_cx,
            dial_cy - 5.0,
            size_px=22.0,
            weight=700,
            color=(1.0, 1.0, 1.0, 0.98 * alpha),
            align="center",
            tabular=True,
        )
        icons.draw_text(
            cr,
            self.productivity.phase_label,
            dial_cx,
            dial_cy + 18.0,
            size_px=10.0,
            weight=600,
            color=(0.82, 0.88, 0.96, 0.78 * alpha),
            align="center",
            max_width=dial_r * 1.8,
        )
        # Scroll on dial adjusts timer/pomodoro minutes!
        self.hitboxes.append(
            HitBox(
                "time_dial",
                dial_cx - dial_r,
                dial_cy - dial_r,
                dial_r * 2.0,
                dial_r * 2.0,
                on_click=lambda *_: self.productivity.toggle_start_pause(),
                on_scroll=lambda d: self.productivity.adjust_duration_seconds(int(d * 60)),
            )
        )

        # Quick duration adjustment chips (-1m | +1m | +5m or Skip for Pomodoro)
        adj_y = y + 186.0
        if self.productivity.mode in ("timer", "pomodoro"):
            chips: list[tuple[str, str, Callable[[], None]]] = [
                ("-1m", "adj_m1", lambda: self.productivity.adjust_duration_seconds(-60)),
                ("+1m", "adj_p1", lambda: self.productivity.adjust_duration_seconds(60)),
                ("+5m", "adj_p5", lambda: self.productivity.adjust_duration_seconds(300)),
            ]
            if self.productivity.mode == "pomodoro":
                chips[2] = ("Skip ⏭", "adj_skip", self.productivity.skip_pomo_phase)

            cw = (left_w - 28.0) / 3.0
            for idx, (clbl, cid, cfn) in enumerate(chips):
                cx_b = x + 10.0 + idx * (cw + 4.0)
                icons.draw_glass_card(
                    cr,
                    cx_b,
                    adj_y,
                    cw,
                    24.0,
                    10.0,
                    hovered=(self.hovered_id == cid),
                    pressed=(self.pressed_id == cid),
                    alpha=alpha,
                )
                icons.draw_text(
                    cr,
                    clbl,
                    cx_b + cw * 0.5,
                    adj_y + 12.0,
                    size_px=10.5,
                    weight=600,
                    color=(0.90, 0.94, 1.0, 0.90 * alpha),
                    align="center",
                )
                self.hitboxes.append(
                    HitBox(cid, cx_b, adj_y, cw, 24.0, on_click=lambda _x, _y, f=cfn: f())
                )

        # Primary Start/Pause + Reset Row
        act_y = y + 222.0
        start_w = left_w - 82.0
        icons.draw_glass_card(
            cr,
            x + 10.0,
            act_y,
            start_w,
            34.0,
            13.0,
            hovered=(self.hovered_id == "time_start"),
            pressed=(self.pressed_id == "time_start"),
            active=True,
            accent=(0.24, 0.84, 0.58) if not self.productivity.running else (1.0, 0.64, 0.24),
            alpha=alpha,
        )
        icons.draw_text(
            cr,
            "Pause" if self.productivity.running else "Start",
            x + 10.0 + start_w * 0.5,
            act_y + 17.0,
            size_px=12.5,
            weight=700,
            color=(1.0, 1.0, 1.0, 0.98 * alpha),
            align="center",
        )
        self.hitboxes.append(
            HitBox(
                "time_start",
                x + 10.0,
                act_y,
                start_w,
                34.0,
                on_click=lambda *_: self.productivity.toggle_start_pause(),
            )
        )

        rst_x = x + 16.0 + start_w
        rst_w = left_w - start_w - 26.0
        icons.draw_glass_card(
            cr,
            rst_x,
            act_y,
            rst_w,
            34.0,
            13.0,
            hovered=(self.hovered_id == "time_reset"),
            pressed=(self.pressed_id == "time_reset"),
            alpha=alpha,
        )
        icons.draw_text(
            cr,
            "Reset",
            rst_x + rst_w * 0.5,
            act_y + 17.0,
            size_px=11.5,
            weight=600,
            color=(0.90, 0.94, 1.0, 0.88 * alpha),
            align="center",
        )
        self.hitboxes.append(
            HitBox(
                "time_reset",
                rst_x,
                act_y,
                rst_w,
                34.0,
                on_click=lambda *_: self.productivity.reset(),
            )
        )

        # RIGHT PANEL: Persistent Media & File Drop Shelf
        icons.draw_glass_card(cr, right_x, y, right_w, 268.0, 16.0, alpha=alpha * 0.9)

        icons.draw_text(
            cr,
            f"Drop Shelf ({len(self.productivity.shelf)})",
            right_x + 12.0,
            y + 21.0,
            size_px=12.0,
            weight=700,
            color=(1.0, 1.0, 1.0, 0.96 * alpha),
        )

        # "+ Add" button & "Clear" button
        add_x = right_x + right_w - 94.0
        if not self.productivity.shelf:
            add_x = right_x + right_w - 54.0
        icons.draw_glass_card(
            cr,
            add_x,
            y + 9.0,
            44.0,
            23.0,
            10.0,
            hovered=(self.hovered_id == "shelf_add"),
            active=True,
            accent=(0.36, 0.76, 1.0),
            alpha=alpha,
        )
        icons.draw_text(
            cr,
            "+ Add",
            add_x + 22.0,
            y + 20.5,
            size_px=10.5,
            weight=700,
            color=(1.0, 1.0, 1.0, 0.96 * alpha),
            align="center",
        )
        self.hitboxes.append(
            HitBox(
                "shelf_add",
                add_x,
                y + 9.0,
                44.0,
                23.0,
                on_click=lambda *_: self._open_add_file_dialog(),
            )
        )

        if self.productivity.shelf:
            clr_x = right_x + right_w - 46.0
            icons.draw_glass_card(
                cr,
                clr_x,
                y + 9.0,
                36.0,
                23.0,
                10.0,
                hovered=(self.hovered_id == "shelf_clear"),
                alpha=alpha,
            )
            icons.draw_text(
                cr,
                "Clear",
                clr_x + 18.0,
                y + 20.5,
                size_px=10.0,
                weight=600,
                color=(1.0, 0.62, 0.64, 0.90 * alpha),
                align="center",
            )
            self.hitboxes.append(
                HitBox(
                    "shelf_clear",
                    clr_x,
                    y + 9.0,
                    36.0,
                    23.0,
                    on_click=lambda *_: self.productivity.clear_shelf(),
                )
            )

        list_y = y + 40.0
        list_h = 218.0
        items = self.productivity.shelf
        if not items:
            cr.save()
            icons.rounded_rect(cr, right_x + 12.0, list_y + 4.0, right_w - 24.0, list_h - 8.0, 14.0)
            cr.set_source_rgba(1.0, 1.0, 1.0, 0.16 * alpha)
            cr.set_dash([5.0, 4.0])
            cr.set_line_width(1.2)
            cr.stroke()
            cr.restore()

            icons.draw_icon_shelf(
                cr, right_x + right_w * 0.5, list_y + 84.0, 28.0, (0.48, 0.82, 1.0, 0.85 * alpha)
            )
            icons.draw_text(
                cr,
                "Drag files or images here",
                right_x + right_w * 0.5,
                list_y + 124.0,
                size_px=11.5,
                weight=600,
                color=(0.90, 0.94, 1.0, 0.86 * alpha),
                align="center",
            )
            icons.draw_text(
                cr,
                "Drag out anytime to share or move",
                right_x + right_w * 0.5,
                list_y + 143.0,
                size_px=10.0,
                weight=500,
                color=(0.72, 0.80, 0.92, 0.70 * alpha),
                align="center",
            )
            return

        max_scroll = max(0, len(items) - 4)
        self._shelf_scroll_idx = max(0, min(max_scroll, self._shelf_scroll_idx))
        visible = items[self._shelf_scroll_idx : self._shelf_scroll_idx + 4]

        # Scroll handler over shelf container
        def scroll_shelf(step_dir: float) -> None:
            self._shelf_scroll_idx = max(
                0, min(max_scroll, self._shelf_scroll_idx - int(step_dir))
            )
            self._request_redraw()

        self.hitboxes.append(
            HitBox("shelf_scroll_zone", right_x, list_y, right_w, list_h, on_scroll=scroll_shelf)
        )
        if len(items) > 4:
            sb_x = right_x + right_w - 5.5
            sb_h = 4 * 54.0 - 6.0
            icons.rounded_rect(cr, sb_x, list_y, 2.5, sb_h, 1.25)
            cr.set_source_rgba(1.0, 1.0, 1.0, 0.14 * alpha)
            cr.fill()
            th_h = max(20.0, sb_h * (4.0 / len(items)))
            th_y = list_y + (sb_h - th_h) * (self._shelf_scroll_idx / max(1, max_scroll))
            icons.rounded_rect(cr, sb_x, th_y, 2.5, th_h, 1.25)
            cr.set_source_rgba(0.45, 0.82, 1.0, 0.78 * alpha)
            cr.fill()

        now_mono = time.monotonic()
        for idx, item in enumerate(visible):
            cy_card = list_y + idx * 54.0
            card_x = right_x + 10.0
            card_w = right_w - 20.0
            card_h = 48.0
            hid = f"shelf_item_{idx}"
            icons.draw_glass_card(
                cr,
                card_x,
                cy_card,
                card_w,
                card_h,
                12.0,
                hovered=(self.hovered_id == hid),
                alpha=alpha,
            )

            # Thumbnail or semantic file badge
            tx_b = card_x + 7.0
            ty_b = cy_card + 7.0
            if item.thumb is not None:
                cr.save()
                icons.rounded_rect(cr, tx_b, ty_b, 34.0, 34.0, 8.0)
                cr.clip()
                iw = max(1, item.thumb.get_width())
                ih = max(1, item.thumb.get_height())
                cr.translate(tx_b, ty_b)
                cr.scale(34.0 / iw, 34.0 / ih)
                cr.set_source_surface(item.thumb, 0, 0)
                cr.paint_with_alpha(alpha)
                cr.restore()
            else:
                kind_colors = {
                    "IMG": (0.32, 0.78, 0.98),
                    "VID": (0.76, 0.48, 1.0),
                    "AUD": (1.0, 0.56, 0.36),
                    "PDF": (1.0, 0.38, 0.44),
                    "CODE": (0.28, 0.88, 0.62),
                    "ZIP": (1.0, 0.76, 0.28),
                }
                kc = kind_colors.get(item.kind, (0.52, 0.66, 0.88))
                icons.rounded_rect(cr, tx_b, ty_b, 34.0, 34.0, 8.0)
                cr.set_source_rgba(kc[0], kc[1], kc[2], 0.28 * alpha)
                cr.fill()
                icons.draw_text(
                    cr,
                    item.kind,
                    tx_b + 17.0,
                    ty_b + 17.0,
                    size_px=9.5,
                    weight=700,
                    color=(1.0, 1.0, 1.0, 0.94 * alpha),
                    align="center",
                )

            is_copied = (
                self._copied_flash_path == item.path
                and now_mono < self._copied_flash_until
            )
            icons.draw_text(
                cr,
                item.name,
                card_x + 48.0,
                cy_card + 17.0,
                size_px=11.0,
                weight=600,
                color=(1.0, 1.0, 1.0, 0.95 * alpha),
                max_width=card_w - 96.0,
            )
            icons.draw_text(
                cr,
                "Copied path!" if is_copied else f"{item.size_label} · drag or click",
                card_x + 48.0,
                cy_card + 33.0,
                size_px=9.5,
                weight=500,
                color=(
                    (0.36, 0.95, 0.68, 0.95 * alpha)
                    if is_copied
                    else (0.74, 0.82, 0.94, 0.74 * alpha)
                ),
                max_width=card_w - 96.0,
            )

            # Main draggable/clickable file area
            self.hitboxes.append(
                HitBox(
                    hid,
                    card_x,
                    cy_card,
                    card_w - 44.0,
                    card_h,
                    on_click=lambda _x, _y, p=item.path: self._open_or_prune_shelf_item(p),
                    on_scroll=scroll_shelf,
                    drag_file_path=item.path,
                )
            )

            # Copy path mini-button
            cp_x = card_x + card_w - 42.0
            cp_id = f"shelf_copy_{idx}"
            icons.draw_glass_card(
                cr,
                cp_x,
                cy_card + 13.0,
                19.0,
                22.0,
                6.0,
                hovered=(self.hovered_id == cp_id),
                alpha=alpha,
            )
            icons.draw_text(
                cr,
                "⧉",
                cp_x + 9.5,
                cy_card + 24.0,
                size_px=11.0,
                weight=600,
                color=(0.88, 0.94, 1.0, 0.88 * alpha),
                align="center",
            )
            self.hitboxes.append(
                HitBox(
                    cp_id,
                    cp_x,
                    cy_card + 10.0,
                    20.0,
                    28.0,
                    on_click=lambda _x, _y, p=item.path: self._copy_shelf_path(p),
                )
            )

            # Remove mini-button
            rm_x = card_x + card_w - 21.0
            rm_id = f"shelf_rm_{idx}"
            icons.draw_glass_card(
                cr,
                rm_x,
                cy_card + 13.0,
                17.0,
                22.0,
                6.0,
                hovered=(self.hovered_id == rm_id),
                alpha=alpha,
            )
            icons.draw_text(
                cr,
                "×",
                rm_x + 8.5,
                cy_card + 23.5,
                size_px=12.5,
                weight=600,
                color=(1.0, 0.65, 0.68, 0.90 * alpha),
                align="center",
            )
            self.hitboxes.append(
                HitBox(
                    rm_id,
                    rm_x,
                    cy_card + 10.0,
                    19.0,
                    28.0,
                    on_click=lambda _x, _y, p=item.path: self.productivity.remove_path(p),
                )
            )

    def _open_or_prune_shelf_item(self, path: str) -> None:
        if not os.path.exists(path):
            self.productivity.remove_path(path)
            return
        self.productivity.open_item(path)

    def _copy_shelf_path(self, path: str) -> None:
        self.productivity.copy_item_to_clipboard(path, self.get_display())
        self._copied_flash_path = path
        self._copied_flash_until = time.monotonic() + 1.4
        self._request_redraw()


def GObjectStringType():
    from gi.repository import GObject

    return GObject.TYPE_STRING
