"""Event-driven Gio.DBus MPRIS2 controller with async album art & palette extraction."""

from __future__ import annotations

import base64
import colorsys
import os
import threading
import time
import urllib.request
from collections import OrderedDict
from typing import Callable
from urllib.parse import unquote, urlparse

import cairo
import gi

gi.require_version("Gdk", "4.0")
gi.require_version("GdkPixbuf", "2.0")
from gi.repository import Gdk, GdkPixbuf, Gio, GLib  # noqa: E402

MPRIS_PREFIX = "org.mpris.MediaPlayer2."
MPRIS_PATH = "/org/mpris/MediaPlayer2"
PLAYER_IFACE = "org.mpris.MediaPlayer2.Player"
ROOT_IFACE = "org.mpris.MediaPlayer2"
PROPS_IFACE = "org.freedesktop.DBus.Properties"


class MprisService:
    """Tracks all active MPRIS2 media players, metadata, seek position, and album art."""

    def __init__(self, on_change: Callable[[], None] | None = None) -> None:
        self._on_change = on_change
        self._bus: Gio.DBusConnection | None = None
        self._subs: list[int] = []

        self.players: list[str] = []
        self.active_bus_name: str = ""
        self.player_identity: str = ""
        self.playback_status: str = "Stopped"  # "Playing" | "Paused" | "Stopped"
        self.title: str = ""
        self.artist: str = ""
        self.album: str = ""
        self.art_url: str = ""
        self.track_id: str = ""
        self.length_us: int = 0
        self.can_seek: bool = False
        self.can_go_next: bool = True
        self.can_go_prev: bool = True

        self._base_pos_us: int = 0
        self._base_mono: float = time.monotonic()
        self._rate: float = 1.0

        self.art_surface: cairo.ImageSurface | None = None
        self.art_accent: tuple[float, float, float] = (0.38, 0.68, 1.0)
        self._art_cache: OrderedDict[
            str, tuple[cairo.ImageSurface, tuple[float, float, float]]
        ] = OrderedDict()
        self._loading_url: str = ""
        self._name_owners: dict[str, str] = {}
        self._manual_bus_name: str = ""
        self._closed: bool = False

        self._connect_bus()

    def _connect_bus(self) -> None:
        try:
            self._bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        except Exception:
            self._bus = None
            return

        self._subs.append(
            self._bus.signal_subscribe(
                "org.freedesktop.DBus",
                "org.freedesktop.DBus",
                "NameOwnerChanged",
                "/org/freedesktop/DBus",
                None,
                Gio.DBusSignalFlags.NONE,
                self._on_name_owner_changed,
            )
        )
        self._subs.append(
            self._bus.signal_subscribe(
                None,
                PROPS_IFACE,
                "PropertiesChanged",
                MPRIS_PATH,
                None,
                Gio.DBusSignalFlags.NONE,
                self._on_properties_changed,
            )
        )
        self._subs.append(
            self._bus.signal_subscribe(
                None,
                PLAYER_IFACE,
                "Seeked",
                MPRIS_PATH,
                None,
                Gio.DBusSignalFlags.NONE,
                self._on_seeked,
            )
        )
        self.refresh_players()

    def close(self) -> None:
        self._closed = True
        if self._bus is not None:
            for sid in self._subs:
                try:
                    self._bus.signal_unsubscribe(sid)
                except Exception:
                    pass
        self._subs.clear()

    @property
    def has_player(self) -> bool:
        return bool(self.active_bus_name)

    @property
    def is_playing(self) -> bool:
        return self.playback_status == "Playing"

    @property
    def position_us(self) -> int:
        if self.playback_status == "Playing":
            elapsed = max(0.0, time.monotonic() - self._base_mono)
            pos = self._base_pos_us + int(elapsed * 1_000_000 * self._rate)
        else:
            pos = self._base_pos_us
        if self.length_us > 0:
            return max(0, min(self.length_us, pos))
        return max(0, pos)

    @property
    def progress(self) -> float:
        if self.length_us <= 0:
            return 0.0
        return max(0.0, min(1.0, self.position_us / self.length_us))

    def _emit(self) -> None:
        if self._on_change:
            self._on_change()

    def _is_active_sender(self, sender: str) -> bool:
        if not self.active_bus_name:
            return False
        if not sender or sender == self.active_bus_name:
            return True
        owner = self._name_owners.get(self.active_bus_name, "")
        if owner:
            return sender == owner
        # If sender belongs to a known non-active player, reject it immediately
        for bus_name, known_owner in self._name_owners.items():
            if known_owner == sender and bus_name != self.active_bus_name:
                return False
        return True

    def _on_name_owner_changed(
        self, _conn, _sender, _path, _iface, _sig, params: GLib.Variant
    ) -> None:
        if self._closed:
            return
        name, _old_owner, new_owner = params.unpack()
        if isinstance(name, str) and name.startswith(MPRIS_PREFIX):
            if new_owner:
                self._name_owners[name] = str(new_owner)
            else:
                self._name_owners.pop(name, None)
                if self._manual_bus_name == name:
                    self._manual_bus_name = ""
            self.refresh_players()

    def _on_properties_changed(
        self, _conn, sender: str, _path, _iface, _sig, params: GLib.Variant
    ) -> None:
        if self._closed:
            return
        iface_name, changed, _invalid = params.unpack()
        if iface_name != PLAYER_IFACE:
            return
        # Re-evaluate best player whenever PlaybackStatus transitions (Play, Pause, Stop)
        if "PlaybackStatus" in changed:
            if str(changed["PlaybackStatus"]) == "Playing" and not self._is_active_sender(sender):
                self._manual_bus_name = ""
            self.refresh_players()
            return
        if self.active_bus_name and self._is_active_sender(sender):
            self._pull_player_state(self.active_bus_name)
            self._emit()

    def _on_seeked(
        self, _conn, sender: str, _path, _iface, _sig, params: GLib.Variant
    ) -> None:
        if self._closed or not self._is_active_sender(sender):
            return
        (pos_us,) = params.unpack()
        self._base_pos_us = max(0, int(pos_us))
        self._base_mono = time.monotonic()
        self._emit()

    def refresh_players(self) -> None:
        if self._bus is None:
            return
        self._bus.call(
            "org.freedesktop.DBus",
            "/org/freedesktop/DBus",
            "org.freedesktop.DBus",
            "ListNames",
            None,
            GLib.VariantType("(as)"),
            Gio.DBusCallFlags.NONE,
            600,
            None,
            self._on_list_names_done,
        )

    def _on_list_names_done(self, bus: Gio.DBusConnection, res: Gio.AsyncResult) -> None:
        if self._closed:
            return
        try:
            val = bus.call_finish(res)
            names = [n for n in val.unpack()[0] if n.startswith(MPRIS_PREFIX)]
        except Exception:
            names = []

        self.players = sorted(names)
        for stale in list(self._name_owners):
            if stale not in self.players:
                self._name_owners.pop(stale, None)
        if self._manual_bus_name and self._manual_bus_name not in self.players:
            self._manual_bus_name = ""

        if not self.players:
            self._clear_state()
            self._emit()
            return

        for pname in self.players:
            self._resolve_name_owner_async(pname)

        # Query all discovered players asynchronously so a hung media app never blocks UI
        statuses: dict[str, str] = {}
        pending = len(self.players)

        def on_status_reply(b: Gio.DBusConnection, r: Gio.AsyncResult, pname: str) -> None:
            nonlocal pending
            try:
                v = b.call_finish(r)
                statuses[pname] = str(v.unpack()[0])
            except Exception:
                statuses[pname] = "Stopped"
            pending -= 1
            if pending <= 0:
                self._select_best_player(statuses)

        for name in list(self.players):
            bus.call(
                name,
                MPRIS_PATH,
                PROPS_IFACE,
                "Get",
                GLib.Variant("(ss)", (PLAYER_IFACE, "PlaybackStatus")),
                GLib.VariantType("(v)"),
                Gio.DBusCallFlags.NONE,
                500,
                None,
                on_status_reply,
                name,
            )

    def _resolve_name_owner_async(self, bus_name: str) -> None:
        if self._bus is None or not bus_name or self._closed:
            return

        def on_owner(b: Gio.DBusConnection, r: Gio.AsyncResult) -> None:
            if self._closed:
                return
            try:
                owner = str(b.call_finish(r).unpack()[0])
                if owner:
                    self._name_owners[bus_name] = owner
            except Exception:
                pass

        self._bus.call(
            "org.freedesktop.DBus",
            "/org/freedesktop/DBus",
            "org.freedesktop.DBus",
            "GetNameOwner",
            GLib.Variant("(s)", (bus_name,)),
            GLib.VariantType("(s)"),
            Gio.DBusCallFlags.NONE,
            400,
            None,
            on_owner,
        )

    def _select_best_player(self, statuses: dict[str, str]) -> None:
        if self._closed:
            return
        if not self.players:
            self._clear_state()
            self._emit()
            return
        if self._manual_bus_name in self.players:
            any_other_playing = any(
                statuses.get(n) == "Playing"
                for n in self.players
                if n != self._manual_bus_name
            )
            if statuses.get(self._manual_bus_name) == "Playing" or not any_other_playing:
                self.active_bus_name = self._manual_bus_name
                self._pull_player_state(self.active_bus_name)
                return
        best = ""
        best_rank = -1.0
        for name in self.players:
            status = statuses.get(name, "Stopped")
            rank = 2.0 if status == "Playing" else (1.0 if status == "Paused" else 0.0)
            if name == self.active_bus_name:
                rank += 0.5
            if rank > best_rank:
                best_rank = rank
                best = name
        self.active_bus_name = best or self.players[0]
        self._pull_player_state(self.active_bus_name)

    def cycle_player(self) -> None:
        if len(self.players) <= 1:
            return
        try:
            idx = self.players.index(self.active_bus_name)
            self.active_bus_name = self.players[(idx + 1) % len(self.players)]
        except ValueError:
            self.active_bus_name = self.players[0]
        self._manual_bus_name = self.active_bus_name
        self._pull_player_state(self.active_bus_name)

    def _clear_state(self) -> None:
        self.active_bus_name = ""
        self.player_identity = ""
        self.playback_status = "Stopped"
        self.title = ""
        self.artist = ""
        self.album = ""
        self.art_url = ""
        self.track_id = ""
        self.length_us = 0
        self._base_pos_us = 0
        self.art_surface = None
        self.art_accent = (0.38, 0.68, 1.0)

    def _pull_player_state(self, bus_name: str) -> None:
        if self._bus is None or not bus_name:
            return
        short = bus_name[len(MPRIS_PREFIX) :].split(".")[0].capitalize()
        self.player_identity = short

        def on_ident(b: Gio.DBusConnection, r: Gio.AsyncResult) -> None:
            try:
                ident = b.call_finish(r).unpack()[0]
                if ident and self.active_bus_name == bus_name:
                    self.player_identity = str(ident)
                    self._emit()
            except Exception:
                pass

        self._bus.call(
            bus_name,
            MPRIS_PATH,
            PROPS_IFACE,
            "Get",
            GLib.Variant("(ss)", (ROOT_IFACE, "Identity")),
            GLib.VariantType("(v)"),
            Gio.DBusCallFlags.NONE,
            500,
            None,
            on_ident,
        )

        def on_all_props(b: Gio.DBusConnection, r: Gio.AsyncResult) -> None:
            if self.active_bus_name != bus_name:
                return
            try:
                props = b.call_finish(r).unpack()[0]
            except Exception:
                return
            self._apply_player_props(props)
            self._emit()

        self._bus.call(
            bus_name,
            MPRIS_PATH,
            PROPS_IFACE,
            "GetAll",
            GLib.Variant("(s)", (PLAYER_IFACE,)),
            GLib.VariantType("(a{sv})"),
            Gio.DBusCallFlags.NONE,
            600,
            None,
            on_all_props,
        )

    def _apply_player_props(self, props: dict) -> None:
        self.playback_status = str(props.get("PlaybackStatus", "Stopped"))
        self._rate = float(props.get("Rate", 1.0) or 1.0)
        self.can_seek = bool(props.get("CanSeek", False))
        self.can_go_next = bool(props.get("CanGoNext", True))
        self.can_go_prev = bool(props.get("CanGoPrevious", True))

        if "Position" in props:
            self._base_pos_us = max(0, int(props["Position"]))
            self._base_mono = time.monotonic()

        old_tid = self.track_id
        old_title = self.title
        meta = props.get("Metadata", {}) or {}
        self.track_id = str(meta.get("mpris:trackid", ""))
        self.title = str(meta.get("xesam:title", "") or "").strip()
        if "Position" not in props and (
            self.track_id != old_tid or self.title != old_title
        ):
            self._base_pos_us = 0
            self._base_mono = time.monotonic()
        artists = meta.get("xesam:artist", [])
        if isinstance(artists, (list, tuple)):
            self.artist = ", ".join(str(a) for a in artists if a).strip()
        else:
            self.artist = str(artists or "").strip()
        self.album = str(meta.get("xesam:album", "") or "").strip()
        try:
            self.length_us = max(0, int(meta.get("mpris:length", 0) or 0))
        except (TypeError, ValueError):
            self.length_us = 0

        new_art = str(meta.get("mpris:artUrl", "") or "").strip()
        if new_art != self.art_url:
            self.art_url = new_art
            self._load_art_async(new_art)

    def _load_art_async(self, url: str) -> None:
        if not url:
            self.art_surface = None
            self.art_accent = (0.38, 0.68, 1.0)
            return
        if url in self._art_cache:
            surf, acc = self._art_cache[url]
            self.art_surface = surf
            self.art_accent = acc
            return

        self._loading_url = url
        threading.Thread(
            target=self._fetch_art_worker, args=(url,), daemon=True
        ).start()

    def _fetch_art_worker(self, url: str) -> None:
        raw_bytes: bytes | None = None
        try:
            if url.startswith("file://"):
                p = unquote(urlparse(url).path)
                if os.path.isfile(p):
                    with open(p, "rb") as fh:
                        raw_bytes = fh.read(8 * 1024 * 1024)
            elif url.startswith("data:image/"):
                _, b64 = url.split(",", 1)
                raw_bytes = base64.b64decode(b64)
            elif url.startswith(("http://", "https://")):
                req = urllib.request.Request(
                    url, headers={"User-Agent": "DynamicPill/1.0"}
                )
                with urllib.request.urlopen(req, timeout=3.5) as resp:
                    raw_bytes = resp.read(8 * 1024 * 1024)
            else:
                local_p = os.path.expanduser(url)
                if os.path.isfile(local_p):
                    with open(local_p, "rb") as fh:
                        raw_bytes = fh.read(8 * 1024 * 1024)
        except Exception:
            raw_bytes = None

        if not raw_bytes:
            return

        try:
            loader = GdkPixbuf.PixbufLoader.new()
            loader.write(raw_bytes)
            loader.close()
            pb = loader.get_pixbuf()
            if pb is None:
                return
            scaled = pb.scale_simple(128, 128, GdkPixbuf.InterpType.BILINEAR)
            if scaled is None:
                return
            accent = self._extract_vibrant_accent(scaled)
            surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, 128, 128)
            scr = cairo.Context(surf)
            Gdk.cairo_set_source_pixbuf(scr, scaled, 0, 0)
            scr.paint()
            surf.flush()
        except Exception:
            return

        def apply_on_main() -> bool:
            if self._closed:
                return False
            self._art_cache[url] = (surf, accent)
            while len(self._art_cache) > 16:
                self._art_cache.popitem(last=False)
            if self.art_url == url:
                self.art_surface = surf
                self.art_accent = accent
                self._emit()
            return False

        GLib.idle_add(apply_on_main)

    @staticmethod
    def _extract_vibrant_accent(pb: GdkPixbuf.Pixbuf) -> tuple[float, float, float]:
        small = pb.scale_simple(16, 16, GdkPixbuf.InterpType.BILINEAR)
        if small is None:
            return (0.38, 0.68, 1.0)
        px = small.get_pixels()
        nc = small.get_n_channels()
        rs = small.get_rowstride()
        w, h = small.get_width(), small.get_height()

        best_score = -1.0
        best_rgb = (0.38, 0.68, 1.0)
        r_acc = g_acc = b_acc = w_acc = 0.0

        for y in range(h):
            row_off = y * rs
            for x in range(w):
                off = row_off + x * nc
                r = px[off] / 255.0
                g = px[off + 1] / 255.0
                b = px[off + 2] / 255.0
                hue, sat, val = colorsys.rgb_to_hsv(r, g, b)
                weight = (sat * 1.4 + 0.15) * (1.0 - abs(val - 0.62))
                if val > 0.15 and sat > 0.18:
                    r_acc += r * weight
                    g_acc += g * weight
                    b_acc += b * weight
                    w_acc += weight
                    if weight > best_score:
                        best_score = weight
                        best_rgb = colorsys.hsv_to_rgb(
                            hue, min(1.0, sat * 1.15), max(0.58, min(0.95, val))
                        )

        if w_acc > 0.5:
            ar, ag, ab = r_acc / w_acc, g_acc / w_acc, b_acc / w_acc
            hue, sat, val = colorsys.rgb_to_hsv(ar, ag, ab)
            return colorsys.hsv_to_rgb(
                hue, max(0.45, min(0.95, sat * 1.25)), max(0.62, min(0.96, val))
            )
        return best_rgb

    def _call_player_async(
        self, method: str, params: GLib.Variant | None = None
    ) -> None:
        if self._bus is None or not self.active_bus_name:
            return
        try:
            self._bus.call(
                self.active_bus_name,
                MPRIS_PATH,
                PLAYER_IFACE,
                method,
                params,
                None,
                Gio.DBusCallFlags.NONE,
                800,
                None,
                None,
            )
        except Exception:
            pass

    def play_pause(self) -> None:
        self._call_player_async("PlayPause")

    def next_track(self) -> None:
        self._call_player_async("Next")

    def previous_track(self) -> None:
        self._call_player_async("Previous")

    def seek_fraction(self, fraction: float) -> None:
        if not self.active_bus_name or self.length_us <= 0:
            return
        frac = max(0.0, min(1.0, float(fraction)))
        target_us = int(round(self.length_us * frac))
        if self.track_id and GLib.Variant.is_object_path(self.track_id):
            self._base_pos_us = target_us
            self._base_mono = time.monotonic()
            self._call_player_async(
                "SetPosition", GLib.Variant("(ox)", (self.track_id, target_us))
            )
            self._emit()
        else:
            delta = target_us - self.position_us
            self._base_pos_us = target_us
            self._base_mono = time.monotonic()
            self._call_player_async("Seek", GLib.Variant("(x)", (delta,)))
            self._emit()
