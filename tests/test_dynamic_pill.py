"""Comprehensive automated unit, DBus integration, X11 EWMH, & GPU shader test suite."""

from __future__ import annotations

import base64
import math
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

os.environ["GDK_BACKEND"] = "x11"

APP_ROOT = Path(__file__).resolve().parents[1]
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))

import cairo  # noqa: E402
import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("GdkPixbuf", "2.0")
from gi.repository import Gdk, GdkPixbuf, Gio, GLib, Gtk  # noqa: E402

from src.config import ConfigStore  # noqa: E402
from src.main import APP_CSS  # noqa: E402
from src.services.audio import AudioService  # noqa: E402
from src.services.mpris import MprisService  # noqa: E402
from src.services.productivity import ProductivityService  # noqa: E402
from src.spring import SpringBank, SpringValue  # noqa: E402
from src.ui.pill_window import CANVAS_H, CANVAS_W, PillWindow  # noqa: E402
from src.wallpaper_glass import WallpaperMonitor  # noqa: E402

Gtk.init()
_css = Gtk.CssProvider()
_css.load_from_string(APP_CSS)
if Gdk.Display.get_default() is not None:
    Gtk.StyleContext.add_provider_for_display(
        Gdk.Display.get_default(), _css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
    )


def pump_gtk(duration_sec: float = 0.15) -> None:
    ctx = GLib.MainContext.default()
    deadline = time.monotonic() + duration_sec
    while time.monotonic() < deadline:
        while ctx.pending():
            ctx.iteration(False)
        time.sleep(0.008)


def make_test_png_data_uri(r: int = 235, g: int = 64, b: int = 120) -> str:
    surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, 48, 48)
    cr = cairo.Context(surf)
    cr.set_source_rgb(r / 255.0, g / 255.0, b / 255.0)
    cr.paint()
    buf_path = tempfile.NamedTemporaryFile(suffix=".png", delete=False)
    buf_path.close()
    try:
        surf.write_to_png(buf_path.name)
        raw = Path(buf_path.name).read_bytes()
    finally:
        os.unlink(buf_path.name)
    return "data:image/png;base64," + base64.b64encode(raw).decode("ascii")


class TestCodebasePurity(unittest.TestCase):
    def test_zero_token_usage_counter_references(self) -> None:
        """Task explicitly forbids any token usage counter anywhere in the app."""
        forbidden = ("token_usage", "token_count", "token counter", "antigravity_token")
        for py_file in (APP_ROOT / "src").rglob("*.py"):
            content = py_file.read_text(encoding="utf-8").lower()
            for term in forbidden:
                self.assertNotIn(term, content, f"Forbidden token counter term in {py_file}")


class TestSpringPhysics(unittest.TestCase):
    def test_convergence_and_rest_detection(self) -> None:
        sp = SpringValue(100.0, stiffness=340.0, damping=28.5, precision=0.1)
        sp.set_target(320.0)
        self.assertFalse(sp.at_rest)
        for _ in range(90):
            sp.step(1.0 / 60.0)
        self.assertTrue(sp.at_rest)
        self.assertEqual(sp.value, 320.0)
        self.assertEqual(sp.velocity, 0.0)

    def test_extreme_dt_spike_and_nan_safety(self) -> None:
        bank = SpringBank()
        w = bank.add("w", 216.0)
        w.set_target(500.0)
        # Simulate 30-second laptop suspend/resume spike + bad dt values
        bank.step_all(30.0)
        self.assertTrue(math.isfinite(w.value))
        self.assertTrue(200.0 <= w.value <= 650.0)
        bank.step_all(-5.0)
        bank.step_all(float("nan"))
        self.assertTrue(math.isfinite(w.value))


class TestConfigStore(unittest.TestCase):
    def test_corrupt_json_and_shelf_sanitization(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg_path = Path(td) / "state.json"
            cfg_path.write_text("{broken json!!!", encoding="utf-8")
            store = ConfigStore(cfg_path)
            self.assertEqual(store.get("active_tab"), "media")
            self.assertEqual(store.get("glass_opacity"), 0.84)

            real_file = Path(td) / "sample note.txt"
            real_file.write_text("hello", encoding="utf-8")
            cfg_path.write_text(
                f'{{"active_tab":"invalid","glass_opacity":9.9,"shelf_items":["{real_file}","{real_file}","/nonexistent/ghost.xyz"]}}',
                encoding="utf-8",
            )
            store.load()
            self.assertEqual(store.get("active_tab"), "media")
            self.assertEqual(store.get("glass_opacity"), 0.96)
            self.assertEqual(store.get("shelf_items"), [str(real_file)])


class TestProductivityAndShelf(unittest.TestCase):
    def test_pomodoro_four_cycle_and_timer_alert(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg = ConfigStore(Path(td) / "state.json")
            alerts: list[tuple[str, str]] = []
            prod = ProductivityService(
                cfg, on_alert=lambda title, sub: alerts.append((title, sub))
            )
            try:
                self.assertEqual(prod.pomo_phase, "focus")
                for expected_break in ("short_break", "short_break", "short_break", "long_break"):
                    prod.skip_pomo_phase()
                    self.assertEqual(prod.pomo_phase, expected_break)
                    prod.skip_pomo_phase()
                    self.assertEqual(prod.pomo_phase, "focus")

                # Switch to timer and verify completion alert trigger
                prod.set_mode("timer")
                prod._remaining_sec = 0.05
                prod.start()
                pump_gtk(0.35)
                self.assertFalse(prod.running)
                self.assertTrue(any("Timer Complete" in t for t, _ in alerts))
            finally:
                prod.close()

    def test_shelf_file_uri_spaces_and_thumbnails(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg = ConfigStore(Path(td) / "state.json")
            prod = ProductivityService(cfg)
            try:
                spaced = Path(td) / "My Screenshot 2026.png"
                surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, 32, 32)
                cr = cairo.Context(surf)
                cr.set_source_rgb(0.2, 0.7, 0.95)
                cr.paint()
                surf.write_to_png(str(spaced))

                added = prod.add_paths([spaced.as_uri(), str(spaced)])
                self.assertEqual(added, 1)
                self.assertEqual(len(prod.shelf), 1)
                self.assertEqual(prod.shelf[0].kind, "IMG")
                pump_gtk(0.25)
                self.assertIsNotNone(prod.shelf[0].thumb)
                thumb_bytes = bytes(prod.shelf[0].thumb.get_data())
                self.assertGreater(
                    sum(1 for b in thumb_bytes if b != 0),
                    500,
                    "Thumbnail Cairo surface was blank/all-zeros!",
                )

                glsl_file = Path(td) / "glass.glsl"
                glsl_file.write_text("void main(){}", encoding="utf-8")
                prod.add_paths([str(glsl_file)])
                self.assertEqual(prod.shelf[0].kind, "CODE")

                prod.remove_path(str(spaced))
                prod.remove_path(str(glsl_file))
                self.assertEqual(len(prod.shelf), 0)
            finally:
                prod.close()


class TestWallpaperAndMpris(unittest.TestCase):
    def test_wallpaper_modes_and_missing_file_fallback(self) -> None:
        wp = WallpaperMonitor()
        t0 = time.monotonic()
        buf1, w, h = wp.render_screen_mapped_bgra(1536, 864)
        self.assertEqual((w, h, len(buf1)), (512, 288, 512 * 288 * 4))

        # Second call hits disk cache in <20ms
        t1 = time.monotonic()
        buf2, _, _ = wp.render_screen_mapped_bgra(1536, 864)
        dt_cached_ms = (time.monotonic() - t1) * 1000.0
        self.assertEqual(buf1, buf2)
        if wp.wallpaper_path and os.path.isfile(wp.wallpaper_path):
            self.assertLess(dt_cached_ms, 50.0)

        # Fallback on missing path
        wp.wallpaper_path = "/nonexistent/missing_wallpaper.jxl"
        for opt in ("zoom", "scaled", "stretched", "centered", "none"):
            wp.picture_options = opt
            b_fall, fw, fh = wp.render_screen_mapped_bgra(1536, 864)
            self.assertEqual(len(b_fall), fw * fh * 4)

    def test_mpris_mock_player_discovery_and_art_accent(self) -> None:
        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        node_info = Gio.DBusNodeInfo.new_for_xml(
            """
            <node>
              <interface name="org.mpris.MediaPlayer2">
                <property name="Identity" type="s" access="read"/>
              </interface>
              <interface name="org.mpris.MediaPlayer2.Player">
                <method name="PlayPause"/>
                <method name="Next"/>
                <method name="Previous"/>
                <method name="SetPosition">
                  <arg name="TrackId" type="o" direction="in"/>
                  <arg name="Position" type="x" direction="in"/>
                </method>
                <property name="PlaybackStatus" type="s" access="read"/>
                <property name="Rate" type="d" access="read"/>
                <property name="Position" type="x" access="read"/>
                <property name="CanSeek" type="b" access="read"/>
                <property name="CanGoNext" type="b" access="read"/>
                <property name="CanGoPrevious" type="b" access="read"/>
                <property name="Metadata" type="a{sv}" access="read"/>
              </interface>
            </node>
            """
        )

        calls: list[str] = []
        art_uri = make_test_png_data_uri(240, 50, 110)
        state = {"status": "Playing", "pos": 42_000_000}

        def handle_call(_c, _s, _p, _if, method: str, params: GLib.Variant, inv) -> None:
            calls.append(method)
            if method == "PlayPause":
                state["status"] = "Paused" if state["status"] == "Playing" else "Playing"
            elif method == "SetPosition":
                _tid, new_pos = params.unpack()
                state["pos"] = int(new_pos)
            inv.return_value(None)

        def handle_get(_c, _s, _p, iface: str, prop: str):
            if iface == "org.mpris.MediaPlayer2" and prop == "Identity":
                return GLib.Variant("s", "TestSynth")
            if prop == "PlaybackStatus":
                return GLib.Variant("s", state["status"])
            if prop == "Rate":
                return GLib.Variant("d", 1.0)
            if prop == "Position":
                return GLib.Variant("x", state["pos"])
            if prop in ("CanSeek", "CanGoNext", "CanGoPrevious"):
                return GLib.Variant("b", True)
            if prop == "Metadata":
                return GLib.Variant(
                    "a{sv}",
                    {
                        "mpris:trackid": GLib.Variant("o", "/org/test/track1"),
                        "xesam:title": GLib.Variant("s", "Midnight Glass"),
                        "xesam:artist": GLib.Variant("as", ["Aether Lab"]),
                        "xesam:album": GLib.Variant("s", "Refraction EP"),
                        "mpris:length": GLib.Variant("x", 180_000_000),
                        "mpris:artUrl": GLib.Variant("s", art_uri),
                    },
                )
            return None

        reg_ids = [
            bus.register_object(
                "/org/mpris/MediaPlayer2", iface, handle_call, handle_get, None
            )
            for iface in node_info.interfaces
        ]
        own_id = Gio.bus_own_name_on_connection(
            bus,
            "org.mpris.MediaPlayer2.testsynth_pill",
            Gio.BusNameOwnerFlags.NONE,
            None,
            None,
        )
        pump_gtk(0.15)

        mpris = MprisService()
        try:
            pump_gtk(0.30)
            self.assertIn("org.mpris.MediaPlayer2.testsynth_pill", mpris.players)
            self.assertEqual(mpris.title, "Midnight Glass")
            self.assertEqual(mpris.artist, "Aether Lab")
            self.assertIsNotNone(mpris.art_surface)
            art_bytes = bytes(mpris.art_surface.get_data())
            self.assertGreater(
                sum(1 for b in art_bytes if b != 0),
                2000,
                "MPRIS album art Cairo surface was blank/all-zeros!",
            )
            # Dominant accent from magenta/crimson (240, 50, 110) must be red-dominant
            self.assertGreater(mpris.art_accent[0], mpris.art_accent[1] + 0.25)

            mpris.seek_fraction(0.5)
            mpris.play_pause()
            mpris.next_track()
            pump_gtk(0.15)
            self.assertIn("SetPosition", calls)
            self.assertIn("PlayPause", calls)
            self.assertIn("Next", calls)
        finally:
            mpris.close()
            Gio.bus_unown_name(own_id)
            for rid in reg_ids:
                bus.unregister_object(rid)
            pump_gtk(0.05)


class TestPillWindowOpticalGlassAndEWMH(unittest.TestCase):
    def test_full_window_ewmh_optical_glass_and_all_states(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            sample_file = Path(td) / "architecture.py"
            sample_file.write_text("print('glass')\n", encoding="utf-8")

            cfg = ConfigStore(Path(td) / "state.json")
            app = Gtk.Application(
                application_id="com.ganidotcom.DynamicPillTest",
                flags=Gio.ApplicationFlags.NON_UNIQUE,
            )
            app.register(None)
            win = PillWindow(app, cfg)
            win.set_visible(True)
            pump_gtk(0.45)

            try:
                # 1. Verify OpenGL ES 3.2 Optical Glass shader compiled & initialized
                self.assertTrue(win.gl_area.gl_ready, "OpticalGlassGLArea failed to init GLES3!")

                # 2. Verify X11 EWMH DOCK, ABOVE, STICKY, 32-bit RGBA, & ZERO focus-stealing
                xid = win.x11.get_xid(win)
                self.assertGreater(xid, 0)
                xinfo = subprocess.check_output(["xwininfo", "-id", hex(xid)], text=True)
                self.assertIn("Depth: 32", xinfo)
                xprops = subprocess.check_output(
                    ["xprop", "-id", hex(xid), "_NET_WM_WINDOW_TYPE", "_NET_WM_STATE", "WM_HINTS"],
                    text=True,
                )
                self.assertIn("_NET_WM_WINDOW_TYPE_DOCK", xprops)
                self.assertIn("_NET_WM_STATE_ABOVE", xprops)
                self.assertIn("_NET_WM_STATE_STICKY", xprops)
                self.assertIn("_NET_WM_STATE_SKIP_TASKBAR", xprops)
                self.assertIn("Client accepts input or input focus: False", xprops)

                # 3. Verify pixel-level RGBA transparency, soft drop shadow, & live wallpaper refraction
                snap1 = Path(td) / "snap_compact.png"
                self.assertTrue(win.save_snapshot_png(str(snap1)))
                pb = GdkPixbuf.Pixbuf.new_from_file(str(snap1))
                px = pb.get_pixels()
                rs, nc = pb.get_rowstride(), pb.get_n_channels()

                # Top-left outside pill MUST be 100% transparent (alpha == 0)
                self.assertEqual(list(px[0:4]), [0, 0, 0, 0])

                # Shadow zone ~8px below compact pill bottom (y = PILL_TOP_Y + 38 + 8)
                from src.ui.pill_window import PILL_TOP_Y
                sh_y = int(PILL_TOP_Y) + 38 + 8
                sh_off = sh_y * rs + (CANVAS_W // 2) * nc
                sh_alpha = px[sh_off + 3]
                self.assertTrue(10 <= sh_alpha <= 150, f"Expected soft drop shadow alpha, got {sh_alpha}")

                # Glass interior pixel (x = center - 55, y = PILL_TOP_Y + 19, away from center text)
                in_y = int(PILL_TOP_Y) + 19
                in_off = in_y * rs + (CANVAS_W // 2 - 55) * nc
                in_rgba_pos1 = list(px[in_off : in_off + 4])
                self.assertTrue(
                    180 <= in_rgba_pos1[3] <= 248,
                    f"Expected translucent RGBA glass alpha, got {in_rgba_pos1}",
                )

                # Move window to a different screen coordinate & verify wallpaper refraction shifts!
                # Use a deterministic two-tone wallpaper so this test doesn't depend on user's desktop wallpaper
                grad_wp = Path(td) / "grad_wp.png"
                gs = cairo.ImageSurface(cairo.FORMAT_ARGB32, 64, 64)
                gc = cairo.Context(gs)
                gc.set_source_rgb(0.10, 0.20, 0.85)
                gc.rectangle(0, 0, 32, 64)
                gc.fill()
                gc.set_source_rgb(0.90, 0.25, 0.15)
                gc.rectangle(32, 0, 32, 64)
                gc.fill()
                gs.write_to_png(str(grad_wp))
                win.wallpaper.wallpaper_path = str(grad_wp)
                win.gl_area.mark_wallpaper_dirty()
                win._sync_gl_uniforms()
                win._request_redraw()
                pump_gtk(0.15)
                snap1g = Path(td) / "snap_grad1.png"
                win.save_snapshot_png(str(snap1g))
                pb1g = GdkPixbuf.Pixbuf.new_from_file(str(snap1g))
                in_rgba_pos1 = list(pb1g.get_pixels()[in_off : in_off + 4])

                win.win_x += 380
                win.win_y += 280
                win._sync_gl_uniforms()
                win._request_redraw()
                pump_gtk(0.15)
                snap2 = Path(td) / "snap_moved.png"
                win.save_snapshot_png(str(snap2))
                pb2 = GdkPixbuf.Pixbuf.new_from_file(str(snap2))
                in_rgba_pos2 = list(pb2.get_pixels()[in_off : in_off + 4])
                self.assertNotEqual(
                    in_rgba_pos1[:3],
                    in_rgba_pos2[:3],
                    "Glass interior RGB did not respond to live (x, y) wallpaper coordinates!",
                )

                # 4. Exercise OSD Popups (Volume, Brightness, Mic, Battery)
                for kind, title in (
                    ("volume", "Volume"),
                    ("brightness", "Brightness"),
                    ("mic", "Microphone"),
                    ("battery", "Charging"),
                ):
                    win.trigger_osd(kind, 72, title, "Built-in", duration_ms=5000)
                    pump_gtk(0.18)
                    self.assertEqual(win.state, "osd")

                # 5. Exercise Expanded Command Deck across all 3 Tabs + Shelf DragSource
                win.productivity.add_paths([str(sample_file)])
                for tab in ("media", "controls", "focus"):
                    win.toggle_expanded(tab)
                    pump_gtk(0.30)
                    self.assertEqual(win.state, "expanded")
                    self.assertEqual(win.active_tab, tab)
                    tab_png = Path(td) / f"snap_{tab}.png"
                    self.assertTrue(win.save_snapshot_png(str(tab_png)))
                    self.assertGreater(tab_png.stat().st_size, 5000)

                # Verify DragSource ContentProvider returns file union on shelf card & None elsewhere
                shelf_hb = next(h for h in win.hitboxes if h.drag_file_path)
                cp = win._on_shelf_drag_prepare(
                    Gtk.DragSource.new(), shelf_hb.x + 10, shelf_hb.y + 10
                )
                self.assertIsNotNone(cp)
                cp_none = win._on_shelf_drag_prepare(Gtk.DragSource.new(), 5.0, 5.0)
                self.assertIsNone(cp_none)

                # Verify external deletion of shelf file auto-prunes cleanly on drag prepare
                sample_file.unlink()
                cp_deleted = win._on_shelf_drag_prepare(
                    Gtk.DragSource.new(), shelf_hb.x + 10, shelf_hb.y + 10
                )
                self.assertIsNone(cp_deleted)
                self.assertEqual(len(win.productivity.shelf), 0)

                # 6. Verify header hitboxes (clock/tabs/auto/pin/collapse) never overlap & 5-sink picker scrolls
                win.toggle_expanded("controls")
                pump_gtk(0.25)
                hdr_ids = ("tab_media", "tab_controls", "tab_focus", "btn_hover_auto", "btn_pin", "btn_collapse")
                hdr_boxes = [next(h for h in win.hitboxes if h.box_id == hid) for hid in hdr_ids]
                for i in range(len(hdr_boxes)):
                    for j in range(i + 1, len(hdr_boxes)):
                        a, b = hdr_boxes[i], hdr_boxes[j]
                        overlap_x = min(a.x + a.w, b.x + b.w) - max(a.x, b.x)
                        overlap_y = min(a.y + a.h, b.y + b.h) - max(a.y, b.y)
                        self.assertFalse(
                            overlap_x > 0.5 and overlap_y > 0.5,
                            f"Header hitboxes {a.box_id} and {b.box_id} overlap!",
                        )

                # Toggle hover-auto button & verify persistence
                prev_hover = win.hover_expand
                auto_hb = next(h for h in win.hitboxes if h.box_id == "btn_hover_auto")
                assert auto_hb.on_click is not None
                auto_hb.on_click(auto_hb.x + 5, auto_hb.y + 5)
                self.assertEqual(win.hover_expand, not prev_hover)
                self.assertEqual(cfg.get("hover_expand"), not prev_hover)

                # Test 5-endpoint PipeWire picker morph + wheel scrolling to 5th sink
                from src.services.audio import AudioEndpoint

                win.audio.sinks = [
                    AudioEndpoint(100 + k, f"sink_{k}", f"Optical Sink {k}", is_default=(k == 0))
                    for k in range(5)
                ]
                win._audio_picker_mode = "sink"
                win._audio_picker_scroll = 0
                win._recompute_morph_targets()
                pump_gtk(0.30)
                dev_ids_top = [h.box_id for h in win.hitboxes if h.box_id.startswith("audiodev_")]
                self.assertEqual(dev_ids_top, ["audiodev_100", "audiodev_101", "audiodev_102", "audiodev_103"])
                first_dev_hb = next(h for h in win.hitboxes if h.box_id == "audiodev_100")
                assert first_dev_hb.on_scroll is not None
                first_dev_hb.on_scroll(-1.0)  # wheel down -> reveal 5th sink (104)
                pump_gtk(0.08)
                dev_ids_scrolled = [h.box_id for h in win.hitboxes if h.box_id.startswith("audiodev_")]
                self.assertIn("audiodev_104", dev_ids_scrolled)

            finally:
                win.shutdown_cleanup()
                win.destroy()
                pump_gtk(0.05)


class TestEdgeCasesAndPrivacyGuarantees(unittest.TestCase):
    def test_zero_screencast_or_screenshot_portal_usage(self) -> None:
        """Optical glass must never invoke ScreenCast/Screenshot portals (no orange GNOME dot)."""
        forbidden_portals = (
            "org.freedesktop.portal.screencast",
            "org.freedesktop.portal.screenshot",
            "org.gnome.shell.screenshot",
        )
        for py_file in (APP_ROOT / "src").rglob("*.py"):
            txt = py_file.read_text(encoding="utf-8").lower()
            for term in forbidden_portals:
                self.assertNotIn(term, txt, f"Privacy-indicator portal {term} found in {py_file}")

    def test_corrupt_types_and_boundary_clamping(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg_path = Path(td) / "state.json"
            cfg_path.write_text(
                '{"custom_x": true, "custom_y": "nan", "pomodoro_focus_min": false, '
                '"timer_duration_sec": -500, "shelf_items": "not-a-list"}',
                encoding="utf-8",
            )
            cfg = ConfigStore(cfg_path)
            self.assertIsNone(cfg.get("custom_x"))
            self.assertIsNone(cfg.get("custom_y"))
            self.assertEqual(cfg.get("pomodoro_focus_min"), 25)
            self.assertEqual(cfg.get("timer_duration_sec"), 10)
            self.assertEqual(cfg.get("shelf_items"), [])

            prod = ProductivityService(cfg)
            try:
                self.assertEqual(prod.add_paths(["", "   ", "file:///nonexistent/nope.png"]), 0)
                prod.set_mode("timer")
                prod.adjust_duration_seconds(-999999)
                self.assertEqual(prod.timer_total_sec, 30)
                prod.adjust_duration_seconds(999999)
                self.assertEqual(prod.timer_total_sec, 3 * 3600)
            finally:
                prod.close()

    def test_wallpaper_zero_dimensions_and_centered_mode(self) -> None:
        wp = WallpaperMonitor()
        wp.picture_options = "centered"
        buf, w, h = wp.render_screen_mapped_bgra(0, -10)
        self.assertEqual((w, h, len(buf)), (512, 288, 512 * 288 * 4))

    def test_gstreamer_spectrum_parser_boundaries(self) -> None:
        import gi

        gi.require_version("Gst", "1.0")
        from gi.repository import Gst

        aud = AudioService()
        try:
            mags = ", ".join(["-80.0"] + [f"{-60.0 + i * 2.2:.1f}" for i in range(27)])
            st = Gst.Structure.from_string(f"spectrum, magnitude=(float){{ {mags} }};")[0]
            elem = Gst.ElementFactory.make("fakesink", None)
            msg = Gst.Message.new_element(elem, st)
            aud._on_gst_element_msg(None, msg)  # type: ignore[arg-type]
            self.assertEqual(len(aud.bars), AudioService.NUM_BARS)
            self.assertTrue(all(0.0 <= b <= 1.0 and math.isfinite(b) for b in aud.bars))
            self.assertGreater(aud.bars[-1], aud.bars[0])
        finally:
            aud.close()

    def test_shell_scripts_syntax_and_executable_permissions(self) -> None:
        for script_name in ("dynamic-pill", "install.sh", "uninstall.sh"):
            sp = APP_ROOT / script_name
            self.assertTrue(sp.is_file(), f"Missing {script_name}")
            self.assertTrue(os.access(sp, os.X_OK), f"{script_name} is not executable")
            res = subprocess.run(["bash", "-n", str(sp)], capture_output=True, text=True, check=False)
            self.assertEqual(res.returncode, 0, f"bash -n failed on {script_name}: {res.stderr}")

    def test_multiprocess_cli_single_instance_ipc(self) -> None:
        launcher = str(APP_ROOT / "dynamic-pill")
        with tempfile.TemporaryDirectory() as td:
            env = {
                **os.environ,
                "GDK_BACKEND": "x11",
                "XDG_CONFIG_HOME": td,
                "XDG_CACHE_HOME": td,
            }
            # --help should print usage and exit 0 without starting daemon
            help_res = subprocess.run(
                [launcher, "--help"], env=env, capture_output=True, text=True, timeout=5.0, check=False
            )
            self.assertEqual(help_res.returncode, 0)
            self.assertIn("--toggle", help_res.stdout)

            # Start primary daemon instance
            proc = subprocess.Popen(
                [launcher], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
            )
            try:
                # Wait until primary instance registers on session bus & maps X11 window
                state_file = Path(td) / "dynamic-pill" / "state.json"
                time.sleep(1.1)
                if proc.poll() is not None:
                    err_out = proc.stderr.read() if proc.stderr else ""
                    self.fail(f"Daemon exited prematurely ({proc.returncode}): {err_out}")

                for cmd in (
                    [launcher, "--tab", "controls"],
                    [launcher, "--tab", "focus"],
                    [launcher, "--osd-demo"],
                    [launcher, "--reset-pos"],
                    [launcher, "--toggle"],
                ):
                    r = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=5.0, check=False)
                    self.assertEqual(r.returncode, 0, f"IPC command {cmd} failed: {r.stderr}")

                self.assertTrue(state_file.is_file(), "Primary daemon did not persist state.json on IPC tab switch")
                cfg_after = ConfigStore(state_file)
                self.assertEqual(cfg_after.get("active_tab"), "focus")

                # Clean remote shutdown via --quit
                q = subprocess.run([launcher, "--quit"], env=env, capture_output=True, text=True, timeout=5.0, check=False)
                self.assertEqual(q.returncode, 0)
                proc.wait(timeout=5.0)
                self.assertEqual(proc.returncode, 0)
            finally:
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=3.0)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                if proc.stdout is not None:
                    proc.stdout.close()
                if proc.stderr is not None:
                    proc.stderr.close()


class TestReviewerBreakAndFixRegressions(unittest.TestCase):
    def test_real_xi2_mouse_clicks_tabs_double_click_and_compact_drag(self) -> None:
        """Exercises real X11 XI2 pointer clicks & drags via libXtst against GTK4 controllers."""
        import ctypes

        try:
            xtst = ctypes.CDLL("libXtst.so.6")
        except OSError:
            self.skipTest("libXtst.so.6 unavailable")
        xtst.XTestFakeMotionEvent.argtypes = [
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_ulong,
        ]
        xtst.XTestFakeButtonEvent.argtypes = [
            ctypes.c_void_p,
            ctypes.c_uint,
            ctypes.c_int,
            ctypes.c_ulong,
        ]

        with tempfile.TemporaryDirectory() as td:
            cfg = ConfigStore(Path(td) / "state.json")
            cfg.set("hover_expand", False)
            app = Gtk.Application(
                application_id="com.ganidotcom.DynamicPillRealClickTest",
                flags=Gio.ApplicationFlags.NON_UNIQUE,
            )
            app.register(None)
            win = PillWindow(app, cfg)
            win.set_visible(True)
            pump_gtk(0.40)

            dpy = win.x11._xdisplay
            x11 = win.x11._x11
            self.assertIsNotNone(dpy)
            self.assertIsNotNone(x11)
            assert x11 is not None
            saved_pt = win.x11.query_root_pointer_logical(1)
            sc = win.scale_factor

            def click_logical(lx: float, ly: float, count: int = 1) -> None:
                px = int(round((win.win_x + lx) * sc))
                py = int(round((win.win_y + ly) * sc))
                xtst.XTestFakeMotionEvent(dpy, -1, px, py, 0)
                x11.XFlush(dpy)
                pump_gtk(0.04)
                for _ in range(count):
                    xtst.XTestFakeButtonEvent(dpy, 1, 1, 0)
                    x11.XFlush(dpy)
                    pump_gtk(0.03)
                    xtst.XTestFakeButtonEvent(dpy, 1, 0, 0)
                    x11.XFlush(dpy)
                    pump_gtk(0.04)

            try:
                # 1. Real left-click on compact pill expands it
                from src.ui.pill_window import PILL_TOP_Y
                self.assertEqual(win.state, "compact")
                click_logical(CANVAS_W * 0.5, PILL_TOP_Y + 19.0)
                pump_gtk(0.28)
                self.assertEqual(win.state, "expanded")

                # 2. Real left-click on Controls & Focus tabs switches active_tab
                ctrl_hb = next(h for h in win.hitboxes if h.box_id == "tab_controls")
                click_logical(ctrl_hb.x + ctrl_hb.w * 0.5, ctrl_hb.y + ctrl_hb.h * 0.5)
                pump_gtk(0.15)
                self.assertEqual(win.active_tab, "controls")

                foc_hb = next(h for h in win.hitboxes if h.box_id == "tab_focus")
                click_logical(foc_hb.x + foc_hb.w * 0.5, foc_hb.y + foc_hb.h * 0.5)
                pump_gtk(0.15)
                self.assertEqual(win.active_tab, "focus")

                # 3. Real left-click on Pin Open and Collapse (x)
                pin_hb = next(h for h in win.hitboxes if h.box_id == "btn_pin")
                click_logical(pin_hb.x + 11.5, pin_hb.y + 11.5)
                self.assertTrue(win.pinned_open)

                col_hb = next(h for h in win.hitboxes if h.box_id == "btn_collapse")
                click_logical(col_hb.x + 11.5, col_hb.y + 11.5)
                pump_gtk(0.28)
                self.assertEqual(win.state, "compact")
                self.assertFalse(win.pinned_open)

                # 4. Real drag (>=4px) on compact pill moves window without expanding
                orig_x = win.win_x
                p0x = int(round((win.win_x + CANVAS_W * 0.5) * sc))
                p0y = int(round((win.win_y + PILL_TOP_Y + 19.0) * sc))
                xtst.XTestFakeMotionEvent(dpy, -1, p0x, p0y, 0)
                x11.XFlush(dpy)
                pump_gtk(0.04)
                xtst.XTestFakeButtonEvent(dpy, 1, 1, 0)
                x11.XFlush(dpy)
                pump_gtk(0.04)
                xtst.XTestFakeMotionEvent(dpy, -1, p0x + int(85 * sc), p0y + int(35 * sc), 0)
                x11.XFlush(dpy)
                pump_gtk(0.08)
                xtst.XTestFakeButtonEvent(dpy, 1, 0, 0)
                x11.XFlush(dpy)
                pump_gtk(0.10)
                self.assertEqual(win.state, "compact")
                self.assertGreater(win.win_x, orig_x + 50)

                # 5. Double-click top grip resets moved window back to default_win_x
                win.set_state("expanded")
                pump_gtk(0.28)
                grip_hb = next(h for h in win.hitboxes if h.box_id == "window_grip")
                click_logical(grip_hb.x + grip_hb.w * 0.5, grip_hb.y + 7.0, count=2)
                pump_gtk(0.48)
                self.assertEqual(win.win_x, win.default_win_x)
            finally:
                if saved_pt is not None:
                    xtst.XTestFakeMotionEvent(dpy, -1, saved_pt[0], saved_pt[1], 0)
                    x11.XFlush(dpy)
                win.shutdown_cleanup()
                win.destroy()
                pump_gtk(0.05)

    def test_invalid_cli_args_do_not_crash_running_daemon(self) -> None:
        launcher = str(APP_ROOT / "dynamic-pill")
        with tempfile.TemporaryDirectory() as td:
            env = {
                **os.environ,
                "GDK_BACKEND": "x11",
                "XDG_CONFIG_HOME": td,
                "XDG_CACHE_HOME": td,
            }
            proc = subprocess.Popen(
                [launcher], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
            )
            try:
                time.sleep(1.1)
                self.assertIsNone(proc.poll(), "Daemon failed to start")

                for bad_cmd in (
                    [launcher, "--tab", "nonexistent_tab"],
                    [launcher, "--tab"],
                    [launcher, "--unknown-flag"],
                ):
                    r = subprocess.run(
                        bad_cmd, env=env, capture_output=True, text=True, timeout=5.0, check=False
                    )
                    self.assertEqual(r.returncode, 2, f"Expected exit 2 for {bad_cmd}")
                    self.assertIn("error:", r.stderr)
                    # Primary daemon MUST still be alive!
                    self.assertIsNone(proc.poll(), f"Daemon crashed on invalid CLI {bad_cmd}!")

                ok = subprocess.run(
                    [launcher, "--tab", "controls"],
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=5.0,
                    check=False,
                )
                self.assertEqual(ok.returncode, 0)

                q = subprocess.run(
                    [launcher, "--quit"], env=env, capture_output=True, text=True, timeout=5.0, check=False
                )
                self.assertEqual(q.returncode, 0)
                proc.wait(timeout=5.0)
                self.assertEqual(proc.returncode, 0)
            finally:
                if proc.poll() is None:
                    proc.terminate()
                    proc.wait(timeout=3.0)
                if proc.stdout is not None:
                    proc.stdout.close()
                if proc.stderr is not None:
                    proc.stderr.close()

    def test_mpris_multi_player_isolation_and_non_object_path_trackid(self) -> None:
        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        seek_calls: list[tuple[str, int]] = []
        mpris = MprisService()
        try:
            mpris.players = [
                "org.mpris.MediaPlayer2.alpha",
                "org.mpris.MediaPlayer2.beta",
            ]
            mpris.active_bus_name = "org.mpris.MediaPlayer2.alpha"
            mpris._name_owners = {
                "org.mpris.MediaPlayer2.alpha": ":1.9001",
                "org.mpris.MediaPlayer2.beta": ":1.9002",
            }
            mpris.playback_status = "Paused"
            mpris.length_us = 200_000_000
            mpris._base_pos_us = 80_000_000

            # Seeked signal from inactive player (:1.9002) MUST be ignored
            mpris._on_seeked(
                bus, ":1.9002", "/org/mpris/MediaPlayer2", "", "Seeked", GLib.Variant("(x)", (0,))
            )
            self.assertEqual(mpris.position_us, 80_000_000)

            # Seeked signal from active player (:1.9001) MUST update position
            mpris._on_seeked(
                bus,
                ":1.9001",
                "/org/mpris/MediaPlayer2",
                "",
                "Seeked",
                GLib.Variant("(x)", (125_000_000,)),
            )
            self.assertEqual(mpris.position_us, 125_000_000)

            # Non-object-path trackid starting with '/' must NOT abort GLib.Variant('(ox)', ...)
            mpris.track_id = "/home/user/My Song (1).mp3"
            mpris._call_player_async = lambda method, params=None: seek_calls.append(  # type: ignore[method-assign]
                (method, int(params.unpack()[0]) if params is not None else 0)
            )
            mpris.seek_fraction(0.25)
            self.assertEqual(len(seek_calls), 1)
            self.assertEqual(seek_calls[0][0], "Seek")
        finally:
            mpris.close()

    def test_running_timer_clamp_silence_floor_and_desktop_no_battery(self) -> None:
        import gi

        gi.require_version("Gst", "1.0")
        from gi.repository import Gst
        from src.services.hardware_osd import HardwareService

        with tempfile.TemporaryDirectory() as td:
            cfg = ConfigStore(Path(td) / "state.json")
            prod = ProductivityService(cfg)
            try:
                # 1. Running timer at 30s floor must not slash remaining_sec on -60s click
                prod.set_mode("timer")
                prod.timer_total_sec = 30
                prod._remaining_sec = 24.0
                prod.running = True
                prod.adjust_duration_seconds(-60)
                self.assertEqual(prod.timer_total_sec, 30)
                self.assertAlmostEqual(prod._remaining_sec, 24.0, places=1)

                # Running timer at 3h ceiling must not push remaining_sec above 10800s
                prod.timer_total_sec = 10800
                prod._remaining_sec = 10790.0
                prod.adjust_duration_seconds(300)
                self.assertEqual(prod.timer_total_sec, 10800)
                self.assertAlmostEqual(prod._remaining_sec, 10790.0, places=1)
                prod.running = False
            finally:
                prod.close()

        # 2. GStreamer -76dB digital silence floor must yield 0.0 across all 24 bands
        aud = AudioService()
        try:
            silent_mags = ", ".join(["-76.0"] * 28)
            st = Gst.Structure.from_string(f"spectrum, magnitude=(float){{ {silent_mags} }};")[0]
            elem = Gst.ElementFactory.make("fakesink", None)
            msg = Gst.Message.new_element(elem, st)
            aud.bars = [0.0] * AudioService.NUM_BARS
            aud._on_gst_element_msg(None, msg)  # type: ignore[arg-type]
            self.assertEqual(max(aud.bars), 0.0)
        finally:
            aud.close()
            self.assertFalse(aud._spectrum_wanted)

        # 3. Desktop PC UPower IsPresent=False + BlueZ RSSI spam filter
        hw = HardwareService()
        try:
            pull_calls = [0]
            hw._pull_bluetooth_async = lambda: pull_calls.__setitem__(0, pull_calls[0] + 1)  # type: ignore[method-assign]
            hw._on_bluez_props_changed(
                None,
                "",
                "/org/bluez/hci0/dev_AA",
                "",
                "",
                GLib.Variant(
                    "(sa{sv}as)",
                    ("org.bluez.Device1", {"RSSI": GLib.Variant("n", -62)}, []),
                ),
            )
            self.assertEqual(pull_calls[0], 0, "BlueZ RSSI noise should not trigger GetManagedObjects!")
            hw._on_bluez_props_changed(
                None,
                "",
                "/org/bluez/hci0/dev_AA",
                "",
                "",
                GLib.Variant(
                    "(sa{sv}as)",
                    ("org.bluez.Device1", {"Connected": GLib.Variant("b", True)}, []),
                ),
            )
            self.assertEqual(pull_calls[0], 1)
        finally:
            hw.close()

    def test_cairo_zero_stray_lines_and_slider_clip_preservation(self) -> None:
        from src.ui import icons

        # 1. draw_text followed by draw_arc_gauge must NOT draw a stray connecting line
        surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, 300, 120)
        cr = cairo.Context(surf)
        icons.draw_text(cr, "Anchor", 20.0, 20.0, size_px=12.0)
        icons.draw_arc_gauge(
            cr,
            cx=240.0,
            cy=60.0,
            radius=28.0,
            thickness=5.2,
            fraction=0.5,
            accent=(0.4, 0.8, 1.0),
            value_text="50%",
            label="RAM",
            sub_text="4/8 GB",
        )
        surf.flush()
        raw = surf.get_data()
        stride = surf.get_stride()
        # Midpoint along the old stray line from (20, 20) to (240 - 24, 60 + 14) -> ~(120, 47)
        any_bleed = any(
            raw[y * stride + 120 * 4 + 3] > 0 for y in range(25, 75)
        )
        self.assertFalse(any_bleed, "Stray Cairo connecting line detected between draw_text and draw_arc_gauge!")

        # 2. draw_glass_slider(hovered=True) must NOT wipe out outer pill rounded_rect clip
        surf2 = cairo.ImageSurface(cairo.FORMAT_ARGB32, 200, 80)
        cr2 = cairo.Context(surf2)
        cr2.save()
        icons.rounded_rect(cr2, 20.0, 20.0, 100.0, 40.0, 12.0)
        cr2.clip()
        # Slider extends to x=160 (outside outer clip right edge x=120) with hovered thumb at x=156
        icons.draw_glass_slider(cr2, 30.0, 36.0, 130.0, 8.0, 1.0, hovered=True)
        cr2.restore()
        surf2.flush()
        raw2 = surf2.get_data()
        stride2 = surf2.get_stride()
        outside_thumb_alpha = raw2[40 * stride2 + 155 * 4 + 3]
        self.assertEqual(
            outside_thumb_alpha,
            0,
            "draw_glass_slider wiped out outer pill clip via cr.reset_clip()!",
        )

    def test_multimonitor_workarea_xml_and_tiled_wallpaper(self) -> None:
        from src.x11_bridge import X11Bridge

        with tempfile.TemporaryDirectory() as td:
            img_p = Path(td) / "tile.png"
            s = cairo.ImageSurface(cairo.FORMAT_ARGB32, 32, 32)
            c = cairo.Context(s)
            c.set_source_rgb(0.3, 0.5, 0.9)
            c.paint()
            s.write_to_png(str(img_p))

            xml_p = Path(td) / "timed.xml"
            xml_p.write_text(
                f"<background><static><file>{img_p}</file></static></background>",
                encoding="utf-8",
            )
            self.assertEqual(WallpaperMonitor._resolve_wallpaper_image(str(xml_p)), str(img_p))

            wp = WallpaperMonitor()
            wp.wallpaper_path = str(img_p)
            wp.picture_options = "wallpaper"
            buf, tw, th = wp.render_screen_mapped_bgra(1920, 1080)
            self.assertEqual((tw, th, len(buf)), (512, 288, 512 * 288 * 4))

        xb = X11Bridge()
        try:
            inset_bottom_mon = xb.get_workarea_top_logical(scale=2, mon_y=1080)
            self.assertLessEqual(inset_bottom_mon, 96)
        finally:
            xb.close()

    def test_clamp_prevents_dragging_behind_top_status_bar(self) -> None:
        from src.ui.pill_window import PILL_TOP_Y, PillWindow

        with tempfile.TemporaryDirectory() as td:
            cfg = ConfigStore(Path(td) / "cfg.json")
            app = Gtk.Application(
                application_id="com.ganidotcom.DynamicPill.TestClampTopBar",
                flags=Gio.ApplicationFlags.NON_UNIQUE,
            )
            app.register(None)
            win = PillWindow(app, cfg)
            try:
                win.mon_y = 0
                win.workarea_top = 32
                win.win_y = -20
                win._clamp_window_position()
                self.assertGreaterEqual(
                    win.win_y + int(PILL_TOP_Y),
                    win.workarea_top + 2,
                    "Pill top edge must stay strictly below GNOME status bar",
                )
            finally:
                win.shutdown_cleanup()
                win.close()

    def test_idle_compact_periodic_refresh_does_not_redraw_every_second(self) -> None:
        import datetime
        from src.ui.pill_window import PillWindow

        with tempfile.TemporaryDirectory() as td:
            cfg = ConfigStore(Path(td) / "cfg.json")
            app = Gtk.Application(
                application_id="com.ganidotcom.DynamicPill.TestIdle",
                flags=Gio.ApplicationFlags.NON_UNIQUE,
            )
            app.register(None)
            win = PillWindow(app, cfg)
            try:
                win.set_state("compact")
                win.show_net_speed = False
                win.mpris.playback_status = "Stopped"
                win.productivity.running = False
                now = datetime.datetime.now()
                win._last_clock_minute = (now.year, now.month, now.day, now.hour, now.minute)

                redraws = 0
                orig_redraw = win._request_redraw

                def count_redraw() -> None:
                    nonlocal redraws
                    redraws += 1
                    orig_redraw()

                win._request_redraw = count_redraw  # type: ignore[method-assign]
                for _ in range(10):
                    win._on_periodic_refresh()
                self.assertEqual(redraws, 0, "Idle compact pill must not redraw when clock minute is unchanged")

                # Minute rollover must trigger a redraw
                win._last_clock_minute = (2000, 1, 1, 0, 0)
                win._on_periodic_refresh()
                self.assertEqual(redraws, 1, "Clock minute rollover must trigger a redraw")
            finally:
                win.shutdown_cleanup()
                win.close()

    def test_x11_shape_input_restricts_clicks_and_updates_on_morph(self) -> None:
        import ctypes
        from src.ui.pill_window import CANVAS_H, CANVAS_W, PillWindow

        class XRectangle(ctypes.Structure):
            _fields_ = [
                ("x", ctypes.c_short),
                ("y", ctypes.c_short),
                ("width", ctypes.c_ushort),
                ("height", ctypes.c_ushort),
            ]

        x11 = ctypes.CDLL("libX11.so.6")
        xext = ctypes.CDLL("libXext.so.6")
        x11.XOpenDisplay.restype = ctypes.c_void_p
        x11.XOpenDisplay.argtypes = [ctypes.c_char_p]
        x11.XCloseDisplay.argtypes = [ctypes.c_void_p]
        x11.XFree.argtypes = [ctypes.c_void_p]
        xext.XShapeGetRectangles.restype = ctypes.POINTER(XRectangle)
        xext.XShapeGetRectangles.argtypes = [
            ctypes.c_void_p,
            ctypes.c_ulong,
            ctypes.c_int,
            ctypes.POINTER(ctypes.c_int),
            ctypes.POINTER(ctypes.c_int),
        ]

        def read_input_rects(xid: int) -> list[tuple[int, int, int, int]]:
            dpy = x11.XOpenDisplay(None)
            self.assertTrue(dpy)
            try:
                cnt = ctypes.c_int(0)
                order = ctypes.c_int(0)
                ptr = xext.XShapeGetRectangles(dpy, xid, 2, ctypes.byref(cnt), ctypes.byref(order))
                out = [(ptr[i].x, ptr[i].y, ptr[i].width, ptr[i].height) for i in range(cnt.value)]
                if ptr:
                    x11.XFree(ptr)
                return out
            finally:
                x11.XCloseDisplay(dpy)

        with tempfile.TemporaryDirectory() as td:
            cfg = ConfigStore(Path(td) / "cfg.json")
            cfg.set("hover_expand", False)
            app = Gtk.Application(
                application_id="com.ganidotcom.DynamicPill.TestShape",
                flags=Gio.ApplicationFlags.NON_UNIQUE,
            )
            app.register(None)
            win = PillWindow(app, cfg)
            try:
                win.set_visible(True)
                win.set_state("compact")
                for _ in range(45):
                    win.springs.step_all(1.0 / 60.0)
                win._update_input_shape()
                ctx = GLib.MainContext.default()
                for _ in range(30):
                    while ctx.pending():
                        ctx.iteration(False)
                    time.sleep(0.01)

                xid = win.x11.get_xid(win)
                self.assertGreater(xid, 0)
                compact_rects = read_input_rects(xid)
                self.assertEqual(len(compact_rects), 1)
                _, _, cw, ch = compact_rects[0]
                full_area = (CANVAS_W * win.scale_factor) * (CANVAS_H * win.scale_factor)
                self.assertLess(cw * ch, full_area * 0.15, "Compact ShapeInput must leave >85% of window click-through")

                win.set_state("expanded")
                for _ in range(45):
                    win.springs.step_all(1.0 / 60.0)
                win._update_input_shape()
                for _ in range(10):
                    while ctx.pending():
                        ctx.iteration(False)
                    time.sleep(0.01)

                exp_rects = read_input_rects(xid)
                self.assertEqual(len(exp_rects), 1)
                _, _, ew, eh = exp_rects[0]
                self.assertGreater(ew * eh, cw * ch * 5, "Expanded ShapeInput must grow to cover expanded deck")
            finally:
                win.shutdown_cleanup()
                win.close()

    def test_themes_style_tab_and_customization_persistence(self) -> None:
        from src.themes import THEME_IDS
        from src.ui.pill_window import PillWindow

        with tempfile.TemporaryDirectory() as td:
            cfg_path = Path(td) / "cfg.json"
            cfg = ConfigStore(cfg_path)
            app = Gtk.Application(
                application_id="com.ganidotcom.DynamicPill.TestThemes",
                flags=Gio.ApplicationFlags.NON_UNIQUE,
            )
            app.register(None)
            win = PillWindow(app, cfg)
            try:
                self.assertEqual(len(THEME_IDS), 14)
                self.assertFalse(win.show_clock)
                self.assertTrue(win.show_net_speed)
                self.assertTrue(win.hover_glow)
                self.assertTrue(win.pill_gradient)
                self.assertTrue(win.backdrop_blur)
                self.assertTrue(win.gl_area.blur_enabled)
                win._toggle_display_flag("backdrop_blur")
                self.assertFalse(win.gl_area.blur_enabled)
                win._toggle_display_flag("backdrop_blur")
                self.assertTrue(win.gl_area.blur_enabled)
                self.assertGreater(win.gl_area.grad_amt, 0.0)
                win._toggle_display_flag("pill_gradient")
                self.assertEqual(win.gl_area.grad_amt, 0.0)
                win._toggle_display_flag("pill_gradient")
                self.assertGreater(win.gl_area.grad_amt, 0.0)
                win.toggle_expanded("style")
                self.assertEqual(win.active_tab, "style")

                for tid in THEME_IDS:
                    win.set_theme(tid)
                    self.assertEqual(win.theme_id, tid)
                    self.assertEqual(win.gl_area.theme_tint, win.active_theme.tint_rgb)

                win.set_theme("aurora")
                win.set_glass_opacity(0.72)
                win.set_refraction(1.45)
                win.set_compact_scale("large")
                win.set_orientation_mode("auto")
                win._cycle_clock_format()  # None -> True (24h)
                self.assertTrue(win.clock_24h)

                reloaded = ConfigStore(cfg_path)
                self.assertEqual(reloaded.get("theme"), "aurora")
                self.assertAlmostEqual(reloaded.get("glass_opacity"), 0.72, places=2)
                self.assertAlmostEqual(reloaded.get("refraction"), 1.45, places=2)
                self.assertEqual(reloaded.get("compact_scale"), "large")
                self.assertTrue(reloaded.get("clock_24h"))
            finally:
                win.shutdown_cleanup()
                win.close()

    def test_vertical_horizontal_edge_morph_and_magnetic_center_dock(self) -> None:
        from src.ui.pill_window import CANVAS_W, PillWindow

        with tempfile.TemporaryDirectory() as td:
            cfg = ConfigStore(Path(td) / "cfg.json")
            app = Gtk.Application(
                application_id="com.ganidotcom.DynamicPill.TestEdgeDock",
                flags=Gio.ApplicationFlags.NON_UNIQUE,
            )
            app.register(None)
            win = PillWindow(app, cfg)
            try:
                win.mon_x, win.mon_y = 0, 0
                win.screen_w, win.screen_h = 1536, 864
                win.workarea_top = 32
                win.default_win_x = (1536 - CANVAS_W) // 2
                win.default_win_y = 28
                win.set_state("compact")

                # 1. Near left edge -> auto vertical pill anchored on left (no off-screen expand clip)
                win.dock_edge = win._compute_dock_edge_for(-14)
                self.assertEqual(win.dock_edge, "left")
                self.assertTrue(win.is_vertical_compact)
                vw, vh, _ = win._compact_dimensions()
                self.assertGreater(vh, vw * 2.5)
                self.assertEqual(win._target_pill_cx(500.0), 270.0)  # 20..520 inside canvas

                # 2. Near right edge -> auto vertical pill anchored on right (expands leftward)
                win.dock_edge = win._compute_dock_edge_for(1536 - CANVAS_W + 14)
                self.assertEqual(win.dock_edge, "right")
                self.assertTrue(win.is_vertical_compact)
                self.assertEqual(win._target_pill_cx(500.0), CANVAS_W - 270.0)  # 40..540 inside canvas

                # 3. Dragging close to top-center enters elastic magnetic zone (NO hard teleport) & docks smoothly on release
                win._dragging_window = True
                win._win_drag_origin = (win.default_win_x + 40, win.default_win_y + 25)
                win._pointer_drag_origin = None
                win.springs["cx"].value = CANVAS_W * 0.5
                win._on_drag_update(Gtk.GestureDrag.new(), 0.0, 0.0)
                self.assertEqual(win._snap_preview, "center")
                self.assertGreater(win.win_x, win.default_win_x)  # Smooth elastic pull, NOT hard teleport!
                self.assertLess(win.win_x, win.default_win_x + 40)
                win._on_drag_end(Gtk.GestureDrag.new(), 0.0, 0.0)
                self.assertAlmostEqual(win.springs["wx"].target, float(win.default_win_x), places=1)
                self.assertAlmostEqual(win.springs["wy"].target, float(win.default_win_y), places=1)
                self.assertEqual(win.dock_edge, "top")
                self.assertFalse(win.is_vertical_compact)
                hw, hh, _ = win._compact_dimensions()
                self.assertGreater(hw, hh * 3.0)
            finally:
                win.shutdown_cleanup()
                win.close()

    def test_net_speed_local_playlist_games_hover_glow_and_fluid_dock(self) -> None:
        from src.services.games import MiniGamesEngine
        from src.services.hardware_osd import HardwareService
        from src.services.local_music import LocalMusicService, _parse_track_meta
        from src.ui.pill_window import PillWindow

        # 1. Net speed formatter
        self.assertEqual(HardwareService.format_rate(0.0, True), "0K")
        self.assertEqual(HardwareService.format_rate(250 * 1024, True), "250K")
        self.assertEqual(HardwareService.format_rate(2.4 * 1024 * 1024, True), "2.4M")

        # 2. Local music metadata cleanup & library scan
        tr = _parse_track_meta("/tmp/The_Local_Train_Choo_Lo_muzzik.m4a")
        self.assertNotIn("muzzik", tr.title.lower())
        self.assertEqual(tr.ext, "M4A")
        tr2 = _parse_track_meta("/tmp/Vishal Mishra - Bas Tera Pyaar Hai.opus")
        self.assertEqual((tr2.artist, tr2.title), ("Vishal Mishra", "Bas Tera Pyaar Hai"))

        with tempfile.TemporaryDirectory() as td:
            mdir = Path(td) / "Music"
            mdir.mkdir()
            (mdir / "Artist A - Song One.opus").write_bytes(b"")
            (mdir / "Song_Two_muzzik.m4a").write_bytes(b"")
            (mdir / "notes.txt").write_text("ignore")
            lm = LocalMusicService(music_dir=mdir)
            ctx = GLib.MainContext.default()
            for _ in range(40):
                while ctx.pending():
                    ctx.iteration(False)
                if not lm.scanning:
                    break
                time.sleep(0.01)
            self.assertEqual(len(lm.tracks), 2)
            lm.toggle_shuffle()
            self.assertTrue(lm.shuffle)
            lm.close()

            # 3. Mini-games engine (Breaker, Flappy, Snake + persistent best scores)
            cfg = ConfigStore(Path(td) / "cfg.json")
            games = MiniGamesEngine(cfg)
            for gid in ("breaker", "flappy", "snake"):
                games.select_game(gid)
                games.on_arena_click(100.0, 100.0)
                self.assertTrue(games.running)
                games.on_pointer_move(250.0, 120.0)
                for _ in range(10):
                    games.step(1.0 / 60.0)
            games._record_score(42)
            self.assertEqual(ConfigStore(Path(td) / "cfg.json").get("game_scores")["snake"], 42)

            # 4. Fluid spring docking + hover glow uniform
            app = Gtk.Application(
                application_id="com.ganidotcom.DynamicPill.TestFluidGlow",
                flags=Gio.ApplicationFlags.NON_UNIQUE,
            )
            app.register(None)
            win = PillWindow(app, cfg)
            try:
                win.springs.snap("wx", 100.0)
                win.springs.snap("wy", 200.0)
                win._glide_window_to(win.default_win_x, win.default_win_y, instant=False)
                self.assertAlmostEqual(win.springs["wx"].target, float(win.default_win_x), places=1)
                self.assertAlmostEqual(win.springs["wy"].target, float(win.default_win_y), places=1)
                self.assertTrue(win.gl_area.hover_glow_enabled)
                win._toggle_display_flag("hover_glow")
                self.assertFalse(win.gl_area.hover_glow_enabled)

                # 5. Click-to-expand vs Hover-to-expand toggle + safe temp cleaner
                self.assertTrue(win.hover_expand)
                win._toggle_hover_expand()
                self.assertFalse(win.hover_expand)
                self.assertFalse(ConfigStore(Path(td) / "cfg.json").get("hover_expand"))

                cache_dir = Path(td) / "fake_cache"
                cache_dir.mkdir()
                (cache_dir / "a.tmp").write_bytes(b"x" * 4096)
                (cache_dir / "sub").mkdir()
                (cache_dir / "sub" / "b.tmp").write_bytes(b"y" * 2048)
                freed, removed = HardwareService.clean_safe_storage_paths([str(cache_dir)])
                self.assertEqual(freed, 6144)
                self.assertEqual(removed, 2)
                self.assertEqual(list(cache_dir.iterdir()), [])
            finally:
                win.shutdown_cleanup()
                win.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
