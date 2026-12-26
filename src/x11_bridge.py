"""X11 / XWayland EWMH bridge for always-on-top, non-focus-stealing, click-through HUD."""

from __future__ import annotations

import ctypes
import warnings
from typing import Any

import cairo
import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("GdkX11", "4.0")
from gi.repository import Gdk, GdkX11, Gtk  # noqa: E402


class _XWMHints(ctypes.Structure):
    _fields_ = [
        ("flags", ctypes.c_long),
        ("input", ctypes.c_int),
        ("initial_state", ctypes.c_int),
        ("icon_pixmap", ctypes.c_ulong),
        ("icon_window", ctypes.c_ulong),
        ("icon_x", ctypes.c_int),
        ("icon_y", ctypes.c_int),
        ("icon_mask", ctypes.c_ulong),
        ("window_group", ctypes.c_ulong),
    ]


class _XClientMessageEvent(ctypes.Structure):
    _fields_ = [
        ("type", ctypes.c_int),
        ("serial", ctypes.c_ulong),
        ("send_event", ctypes.c_int),
        ("display", ctypes.c_void_p),
        ("window", ctypes.c_ulong),
        ("message_type", ctypes.c_ulong),
        ("format", ctypes.c_int),
        ("data", ctypes.c_long * 5),
    ]


class _XEvent(ctypes.Union):
    _fields_ = [("xclient", _XClientMessageEvent), ("pad", ctypes.c_long * 24)]


class X11Bridge:
    """Manages XWayland DOCK window hints, HiDPI positioning, workarea, and input region."""

    def __init__(self) -> None:
        self._x11: ctypes.CDLL | None = None
        self._xdisplay: int | None = None
        self._atoms: dict[str, int] = {}
        self._last_input_rect: tuple[int, int, int, int] | None = None
        self._init_xlib()

    def _init_xlib(self) -> None:
        try:
            x11 = ctypes.CDLL("libX11.so.6")
            x11.XOpenDisplay.argtypes = [ctypes.c_char_p]
            x11.XOpenDisplay.restype = ctypes.c_void_p
            x11.XCloseDisplay.argtypes = [ctypes.c_void_p]
            x11.XCloseDisplay.restype = ctypes.c_int
            x11.XDefaultRootWindow.argtypes = [ctypes.c_void_p]
            x11.XDefaultRootWindow.restype = ctypes.c_ulong
            x11.XQueryPointer.argtypes = [
                ctypes.c_void_p,
                ctypes.c_ulong,
                ctypes.POINTER(ctypes.c_ulong),
                ctypes.POINTER(ctypes.c_ulong),
                ctypes.POINTER(ctypes.c_int),
                ctypes.POINTER(ctypes.c_int),
                ctypes.POINTER(ctypes.c_int),
                ctypes.POINTER(ctypes.c_int),
                ctypes.POINTER(ctypes.c_uint),
            ]
            x11.XQueryPointer.restype = ctypes.c_int
            x11.XInternAtom.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int]
            x11.XInternAtom.restype = ctypes.c_ulong
            x11.XChangeProperty.argtypes = [
                ctypes.c_void_p,
                ctypes.c_ulong,
                ctypes.c_ulong,
                ctypes.c_ulong,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_void_p,
                ctypes.c_int,
            ]
            x11.XGetWindowProperty.argtypes = [
                ctypes.c_void_p,
                ctypes.c_ulong,
                ctypes.c_ulong,
                ctypes.c_long,
                ctypes.c_long,
                ctypes.c_int,
                ctypes.c_ulong,
                ctypes.POINTER(ctypes.c_ulong),
                ctypes.POINTER(ctypes.c_int),
                ctypes.POINTER(ctypes.c_ulong),
                ctypes.POINTER(ctypes.c_ulong),
                ctypes.POINTER(ctypes.c_void_p),
            ]
            x11.XGetWindowProperty.restype = ctypes.c_int
            x11.XFree.argtypes = [ctypes.c_void_p]
            x11.XMoveWindow.argtypes = [
                ctypes.c_void_p,
                ctypes.c_ulong,
                ctypes.c_int,
                ctypes.c_int,
            ]
            x11.XSetWMHints.argtypes = [
                ctypes.c_void_p,
                ctypes.c_ulong,
                ctypes.POINTER(_XWMHints),
            ]
            x11.XSendEvent.argtypes = [
                ctypes.c_void_p,
                ctypes.c_ulong,
                ctypes.c_int,
                ctypes.c_long,
                ctypes.POINTER(_XEvent),
            ]
            x11.XFlush.argtypes = [ctypes.c_void_p]
            x11.XSync.argtypes = [ctypes.c_void_p, ctypes.c_int]

            disp = x11.XOpenDisplay(None)
            if disp:
                self._x11 = x11
                self._xdisplay = disp
        except OSError:
            self._x11 = None
            self._xdisplay = None

    @property
    def available(self) -> bool:
        return bool(self._x11 and self._xdisplay)

    def close(self) -> None:
        if self._x11 is not None and self._xdisplay:
            try:
                self._x11.XCloseDisplay(self._xdisplay)
            except Exception:
                pass
        self._xdisplay = None

    def query_root_pointer_logical(self, scale: int = 1) -> tuple[int, int] | None:
        """Queries exact physical root-window cursor position and converts to logical px."""
        if not self.available:
            return None
        assert self._x11 is not None
        root = self._x11.XDefaultRootWindow(self._xdisplay)
        root_ret = ctypes.c_ulong()
        child_ret = ctypes.c_ulong()
        rx = ctypes.c_int()
        ry = ctypes.c_int()
        wx = ctypes.c_int()
        wy = ctypes.c_int()
        mask = ctypes.c_uint()
        ok = self._x11.XQueryPointer(
            self._xdisplay,
            root,
            ctypes.byref(root_ret),
            ctypes.byref(child_ret),
            ctypes.byref(rx),
            ctypes.byref(ry),
            ctypes.byref(wx),
            ctypes.byref(wy),
            ctypes.byref(mask),
        )
        if not ok:
            return None
        sc = max(1, int(scale))
        return (int(round(rx.value / sc)), int(round(ry.value / sc)))

    def atom(self, name: str) -> int:
        if not self.available:
            return 0
        cached = self._atoms.get(name)
        if cached is not None:
            return cached
        assert self._x11 is not None
        val = int(self._x11.XInternAtom(self._xdisplay, name.encode("ascii"), 0))
        self._atoms[name] = val
        return val

    @staticmethod
    def get_xid(window: Gtk.Window) -> int:
        surf = window.get_surface()
        if surf is None or not isinstance(surf, GdkX11.X11Surface):
            return 0
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            return int(surf.get_xid())

    def get_workarea_top_logical(self, scale: int = 1, mon_y: int = 0) -> int:
        """Reads _NET_WORKAREA top inset relative to monitor Y (e.g. 32px GNOME top bar)."""
        if not self.available:
            return 32 if mon_y == 0 else 0
        assert self._x11 is not None
        root = self._x11.XDefaultRootWindow(self._xdisplay)
        actual_type = ctypes.c_ulong()
        actual_format = ctypes.c_int()
        nitems = ctypes.c_ulong()
        bytes_after = ctypes.c_ulong()
        prop_ptr = ctypes.c_void_p()

        rc = self._x11.XGetWindowProperty(
            self._xdisplay,
            root,
            self.atom("_NET_WORKAREA"),
            0,
            16,
            0,
            self.atom("CARDINAL"),
            ctypes.byref(actual_type),
            ctypes.byref(actual_format),
            ctypes.byref(nitems),
            ctypes.byref(bytes_after),
            ctypes.byref(prop_ptr),
        )
        top_phys = 64
        if rc == 0 and prop_ptr.value and nitems.value >= 2:
            arr = ctypes.cast(prop_ptr, ctypes.POINTER(ctypes.c_ulong))
            top_phys = int(arr[1])
        if prop_ptr.value:
            self._x11.XFree(prop_ptr)
        sc = max(1, int(scale))
        wa_y = max(0, top_phys // sc)
        if wa_y >= mon_y and (wa_y - mon_y) <= 96:
            return wa_y - mon_y
        return 0 if mon_y > 0 else min(96, wa_y)

    def apply_no_focus_hints(self, xid: int) -> None:
        if not self.available or not xid:
            return
        assert self._x11 is not None
        hints = _XWMHints()
        hints.flags = 1  # InputHint
        hints.input = 0  # False: never steal keyboard focus from active app
        self._x11.XSetWMHints(self._xdisplay, xid, ctypes.byref(hints))
        user_time = (ctypes.c_ulong * 1)(0)
        self._x11.XChangeProperty(
            self._xdisplay,
            xid,
            self.atom("_NET_WM_USER_TIME"),
            self.atom("CARDINAL"),
            32,
            0,
            user_time,
            1,
        )

    def configure_on_realize(
        self, window: Gtk.Window, x_logical: int, y_logical: int, scale: int
    ) -> None:
        xid = self.get_xid(window)
        if not self.available or not xid:
            return
        assert self._x11 is not None
        self.apply_no_focus_hints(xid)

        wtype = (ctypes.c_ulong * 1)(self.atom("_NET_WM_WINDOW_TYPE_DOCK"))
        self._x11.XChangeProperty(
            self._xdisplay,
            xid,
            self.atom("_NET_WM_WINDOW_TYPE"),
            self.atom("ATOM"),
            32,
            0,
            wtype,
            1,
        )

        states = (ctypes.c_ulong * 4)(
            self.atom("_NET_WM_STATE_ABOVE"),
            self.atom("_NET_WM_STATE_STICKY"),
            self.atom("_NET_WM_STATE_SKIP_TASKBAR"),
            self.atom("_NET_WM_STATE_SKIP_PAGER"),
        )
        self._x11.XChangeProperty(
            self._xdisplay,
            xid,
            self.atom("_NET_WM_STATE"),
            self.atom("ATOM"),
            32,
            0,
            states,
            4,
        )

        desktop = (ctypes.c_ulong * 1)(0xFFFFFFFF)
        self._x11.XChangeProperty(
            self._xdisplay,
            xid,
            self.atom("_NET_WM_DESKTOP"),
            self.atom("CARDINAL"),
            32,
            0,
            desktop,
            1,
        )

        sc = max(1, int(scale))
        self._x11.XMoveWindow(
            self._xdisplay, xid, int(x_logical * sc), int(y_logical * sc)
        )
        self._x11.XSync(self._xdisplay, 0)

    def configure_on_map(
        self, window: Gtk.Window, x_logical: int, y_logical: int, scale: int
    ) -> None:
        xid = self.get_xid(window)
        if not self.available or not xid:
            return
        assert self._x11 is not None
        # Re-apply input=False after GTK maps the surface so GTK doesn't reset it
        self.apply_no_focus_hints(xid)

        sc = max(1, int(scale))
        self._x11.XMoveWindow(
            self._xdisplay, xid, int(x_logical * sc), int(y_logical * sc)
        )

        root = self._x11.XDefaultRootWindow(self._xdisplay)
        mask = (1 << 20) | (1 << 19)  # SubstructureRedirectMask | SubstructureNotifyMask
        for st in (
            "_NET_WM_STATE_ABOVE",
            "_NET_WM_STATE_STICKY",
            "_NET_WM_STATE_SKIP_TASKBAR",
            "_NET_WM_STATE_SKIP_PAGER",
        ):
            ev = _XEvent()
            ev.xclient.type = 33  # ClientMessage
            ev.xclient.display = self._xdisplay
            ev.xclient.window = xid
            ev.xclient.message_type = self.atom("_NET_WM_STATE")
            ev.xclient.format = 32
            ev.xclient.data[0] = 1  # _NET_WM_STATE_ADD
            ev.xclient.data[1] = self.atom(st)
            ev.xclient.data[2] = 0
            ev.xclient.data[3] = 1
            self._x11.XSendEvent(self._xdisplay, root, 0, mask, ctypes.byref(ev))

        ev_desk = _XEvent()
        ev_desk.xclient.type = 33
        ev_desk.xclient.display = self._xdisplay
        ev_desk.xclient.window = xid
        ev_desk.xclient.message_type = self.atom("_NET_WM_DESKTOP")
        ev_desk.xclient.format = 32
        ev_desk.xclient.data[0] = 0xFFFFFFFF
        ev_desk.xclient.data[1] = 1
        self._x11.XSendEvent(self._xdisplay, root, 0, mask, ctypes.byref(ev_desk))
        self._x11.XSync(self._xdisplay, 0)

    def move_window(
        self, window: Gtk.Window, x_logical: int, y_logical: int, scale: int
    ) -> None:
        xid = self.get_xid(window)
        if not self.available or not xid:
            return
        assert self._x11 is not None
        sc = max(1, int(scale))
        self._x11.XMoveWindow(
            self._xdisplay, xid, int(x_logical * sc), int(y_logical * sc)
        )
        self._x11.XFlush(self._xdisplay)

    def update_input_region(
        self, window: Gtk.Window, x: float, y: float, w: float, h: float, pad: int = 2
    ) -> None:
        """Restricts pointer/click capture strictly to the live pill rect."""
        surf: Any = window.get_surface()
        if surf is None:
            return
        ix = max(0, int(round(x)) - pad)
        iy = max(0, int(round(y)) - pad)
        iw = max(16, int(round(w)) + pad * 2)
        ih = max(16, int(round(h)) + pad * 2)
        rect_tuple = (ix, iy, iw, ih)
        if rect_tuple == self._last_input_rect:
            return
        self._last_input_rect = rect_tuple
        region = cairo.Region(cairo.RectangleInt(ix, iy, iw, ih))
        surf.set_input_region(region)
