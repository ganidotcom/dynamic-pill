"""Hardware telemetry & live OSD service: Brightness, UPower Battery, Wi-Fi, BlueZ, CPU/RAM."""

from __future__ import annotations

import os
import subprocess
import threading
import time
from typing import Callable

import gi
import psutil

from gi.repository import Gio, GLib  # noqa: E402

PROPS_IFACE = "org.freedesktop.DBus.Properties"
GSD_POWER_BUS = "org.gnome.SettingsDaemon.Power"
GSD_POWER_PATH = "/org/gnome/SettingsDaemon/Power"
GSD_SCREEN_IFACE = "org.gnome.SettingsDaemon.Power.Screen"

UPOWER_BUS = "org.freedesktop.UPower"
UPOWER_DEV_PATH = "/org/freedesktop/UPower/devices/DisplayDevice"
UPOWER_DEV_IFACE = "org.freedesktop.UPower.Device"

BLUEZ_BUS = "org.bluez"


class HardwareService:
    """Event-driven DBus hardware monitor + non-blocking system gauges."""

    def __init__(
        self,
        on_change: Callable[[], None] | None = None,
        on_osd: Callable[[str, int, str, str], None] | None = None,
    ) -> None:
        """on_osd(kind, value_pct, title, subtitle) where kind in ('brightness', 'battery')."""
        self._on_change = on_change
        self._on_osd = on_osd

        self._session_bus: Gio.DBusConnection | None = None
        self._system_bus: Gio.DBusConnection | None = None
        self._session_subs: list[int] = []
        self._system_subs: list[int] = []
        self._closed: bool = False

        # Brightness
        self.brightness_available: bool = False
        self.brightness: int = 50
        self._suppress_bright_osd_until: float = 0.0

        # Battery (UPower State: 1=Charging, 2=Discharging, 3=Empty, 4=FullyCharged, 5=PendingCharge)
        self.battery_present: bool = False
        self.battery_pct: int = 100
        self.battery_state: int = 4
        self.battery_charging: bool = False
        self.battery_time_sec: int = 0
        self._last_low_warn_tier: int = 100

        # Wi-Fi & Bluetooth
        self.wifi_enabled: bool = True
        self.wifi_connected: bool = False
        self.wifi_ssid: str = "Wi-Fi"
        self.bt_powered: bool = False
        self.bt_connected: bool = False
        self.bt_device_name: str = ""
        self._bt_adapter_path: str = "/org/bluez/hci0"

        # CPU / RAM & Live Network Speed (/proc/net/dev)
        self.cpu_pct: float = 0.0
        self.ram_pct: float = 0.0
        self.ram_used_gb: float = 0.0
        self.ram_total_gb: float = 1.0
        self.net_down_bps: float = 0.0
        self.net_up_bps: float = 0.0
        self._net_prev_rx: int | None = None
        self._net_prev_tx: int | None = None
        self._net_prev_ts: float = 0.0

        # Clock format (24h vs 12h synced with GNOME)
        self.use_24h: bool = True
        self._iface_settings: Gio.Settings | None = None

        psutil.cpu_percent(interval=None)
        self._init_clock_settings()
        self._init_dbus()
        self.sample_telemetry()
        self.refresh_network_async()

    def close(self) -> None:
        self._closed = True
        if self._session_bus is not None:
            for sid in self._session_subs:
                try:
                    self._session_bus.signal_unsubscribe(sid)
                except Exception:
                    pass
        if self._system_bus is not None:
            for sid in self._system_subs:
                try:
                    self._system_bus.signal_unsubscribe(sid)
                except Exception:
                    pass
        self._session_subs.clear()
        self._system_subs.clear()

    def _emit(self) -> None:
        if self._on_change:
            self._on_change()

    def _init_clock_settings(self) -> None:
        try:
            self._iface_settings = Gio.Settings.new("org.gnome.desktop.interface")
            self._iface_settings.connect(
                "changed::clock-format", lambda *_: self._sync_clock_fmt()
            )
            self._sync_clock_fmt()
        except Exception:
            self.use_24h = True

    def _sync_clock_fmt(self) -> None:
        if self._iface_settings is not None:
            self.use_24h = self._iface_settings.get_string("clock-format") != "12h"
            self._emit()

    def _init_dbus(self) -> None:
        try:
            self._session_bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
            self._pull_brightness()
            self._session_subs.append(
                self._session_bus.signal_subscribe(
                    GSD_POWER_BUS,
                    PROPS_IFACE,
                    "PropertiesChanged",
                    GSD_POWER_PATH,
                    None,
                    Gio.DBusSignalFlags.NONE,
                    self._on_gsd_props_changed,
                )
            )
        except Exception:
            self._session_bus = None

        try:
            self._system_bus = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
            self._pull_battery(initial=True)
            self._pull_bluetooth()
            self._system_subs.append(
                self._system_bus.signal_subscribe(
                    UPOWER_BUS,
                    PROPS_IFACE,
                    "PropertiesChanged",
                    UPOWER_DEV_PATH,
                    None,
                    Gio.DBusSignalFlags.NONE,
                    self._on_upower_props_changed,
                )
            )
            self._system_subs.append(
                self._system_bus.signal_subscribe(
                    BLUEZ_BUS,
                    PROPS_IFACE,
                    "PropertiesChanged",
                    None,
                    None,
                    Gio.DBusSignalFlags.NONE,
                    self._on_bluez_props_changed,
                )
            )
        except Exception:
            self._system_bus = None

    # ------------------------------------------------------------------
    # Screen Brightness (GNOME SettingsDaemon Power)
    # ------------------------------------------------------------------
    def _pull_brightness(self) -> None:
        if self._session_bus is None:
            return
        try:
            res = self._session_bus.call_sync(
                GSD_POWER_BUS,
                GSD_POWER_PATH,
                PROPS_IFACE,
                "Get",
                GLib.Variant("(ss)", (GSD_SCREEN_IFACE, "Brightness")),
                GLib.VariantType("(v)"),
                Gio.DBusCallFlags.NONE,
                600,
                None,
            )
            val = int(res.unpack()[0])
            if 0 <= val <= 100:
                self.brightness = val
                self.brightness_available = True
        except Exception:
            self.brightness_available = False

    def _on_gsd_props_changed(
        self, _conn, _sender, _path, _iface, _sig, params: GLib.Variant
    ) -> None:
        iface_name, changed, _inv = params.unpack()
        if iface_name != GSD_SCREEN_IFACE or changed.get("Brightness") is None:
            return
        val = int(changed["Brightness"])
        if val < 0:
            return
        self.brightness_available = True
        if val != self.brightness:
            self.brightness = max(0, min(100, val))
            self._emit()
            if (
                time.monotonic() >= self._suppress_bright_osd_until
                and self._on_osd is not None
            ):
                self._on_osd("brightness", self.brightness, "Brightness", f"{self.brightness}%")

    def set_brightness(self, pct: int, show_osd: bool = False) -> None:
        if not self.brightness_available or self._session_bus is None:
            return
        clamped = max(1, min(100, int(round(pct))))
        self.brightness = clamped
        if not show_osd:
            self._suppress_bright_osd_until = time.monotonic() + 0.75
        try:
            self._session_bus.call(
                GSD_POWER_BUS,
                GSD_POWER_PATH,
                PROPS_IFACE,
                "Set",
                GLib.Variant(
                    "(ssv)", (GSD_SCREEN_IFACE, "Brightness", GLib.Variant("i", clamped))
                ),
                None,
                Gio.DBusCallFlags.NONE,
                600,
                None,
                None,
            )
        except Exception:
            pass
        self._emit()
        if show_osd and self._on_osd is not None:
            self._suppress_bright_osd_until = time.monotonic() + 0.75
            self._on_osd("brightness", clamped, "Brightness", f"{clamped}%")

    def adjust_brightness(self, delta: int, show_osd: bool = True) -> None:
        self.set_brightness(self.brightness + delta, show_osd=show_osd)

    # ------------------------------------------------------------------
    # Battery & AC Charging (UPower)
    # ------------------------------------------------------------------
    def _pull_battery(self, initial: bool = False) -> None:
        if self._system_bus is None:
            return
        try:
            res = self._system_bus.call_sync(
                UPOWER_BUS,
                UPOWER_DEV_PATH,
                PROPS_IFACE,
                "GetAll",
                GLib.Variant("(s)", (UPOWER_DEV_IFACE,)),
                GLib.VariantType("(a{sv})"),
                Gio.DBusCallFlags.NONE,
                600,
                None,
            )
            props = res.unpack()[0]
        except Exception:
            return

        present = bool(props.get("IsPresent", False))
        prev_charging = self.battery_charging
        prev_state = self.battery_state

        if not present:
            self.battery_present = False
            self.battery_pct = 100
            self.battery_state = 4
            self.battery_charging = True
            self.battery_time_sec = 0
            if not initial:
                self._emit()
            return

        pct = int(round(float(props.get("Percentage", 100.0))))
        state = int(props.get("State", 4))
        charging = state in (1, 4, 5)
        t_sec = int(
            props.get("TimeToFull", 0) if state == 1 else props.get("TimeToEmpty", 0)
        )

        self.battery_present = True
        self.battery_pct = max(0, min(100, pct))
        self.battery_state = state
        self.battery_charging = charging
        self.battery_time_sec = max(0, t_sec)

        if initial:
            self._last_low_warn_tier = 10 if pct <= 10 else (20 if pct <= 20 else 100)
            return

        self._emit()
        if not present or self._on_osd is None:
            return

        # Charging / AC transition OSD
        if charging != prev_charging or (state == 4 and prev_state == 1):
            if state == 4:
                self._on_osd("battery", self.battery_pct, "Battery Full", "100% Charged")
            elif charging:
                sub = self._fmt_eta(self.battery_time_sec, "until full") or "AC Power Connected"
                self._on_osd("battery", self.battery_pct, "Charging", sub)
                self._last_low_warn_tier = 100
            else:
                sub = self._fmt_eta(self.battery_time_sec, "remaining") or "Running on Battery"
                self._on_osd("battery", self.battery_pct, "On Battery", sub)
        elif not charging:
            if self.battery_pct <= 10 and self._last_low_warn_tier > 10:
                self._last_low_warn_tier = 10
                self._on_osd("battery", self.battery_pct, "Critical Battery", "Connect Charger")
            elif self.battery_pct <= 20 and self._last_low_warn_tier > 20:
                self._last_low_warn_tier = 20
                self._on_osd("battery", self.battery_pct, "Low Battery", f"{self.battery_pct}% Remaining")

    @staticmethod
    def _fmt_eta(sec: int, suffix: str) -> str:
        if sec <= 60:
            return ""
        hrs, rem = divmod(sec, 3600)
        mins = rem // 60
        if hrs > 0:
            return f"{hrs}h {mins}m {suffix}"
        return f"{mins}m {suffix}"

    def _on_upower_props_changed(self, *_args) -> None:
        self._pull_battery(initial=False)

    @property
    def battery_status_label(self) -> str:
        if not self.battery_present:
            return "AC Power"
        if self.battery_state == 4:
            return "Full"
        if self.battery_state == 5:
            return "Plugged In"
        if self.battery_state == 1:
            return "Charging"
        return "Battery"

    # ------------------------------------------------------------------
    # Bluetooth (BlueZ System DBus) & Wi-Fi (nmcli async)
    # ------------------------------------------------------------------
    def _on_bluez_props_changed(
        self, _conn, _sender, _path, _iface, _sig, params: GLib.Variant
    ) -> None:
        if self._closed:
            return
        iface_name, changed, invalidated = params.unpack()
        if iface_name not in ("org.bluez.Adapter1", "org.bluez.Device1"):
            return
        watched = ("Powered", "Connected", "Alias", "Name")
        if not any(k in changed or k in invalidated for k in watched):
            return
        self._pull_bluetooth_async()

    def _pull_bluetooth(self, notify: bool = False) -> None:
        if self._system_bus is None:
            return
        try:
            res = self._system_bus.call_sync(
                BLUEZ_BUS,
                "/",
                "org.freedesktop.DBus.ObjectManager",
                "GetManagedObjects",
                None,
                GLib.VariantType("(a{oa{sa{sv}}})"),
                Gio.DBusCallFlags.NONE,
                700,
                None,
            )
            objs = res.unpack()[0]
        except Exception:
            return
        self._apply_bluetooth_objects(objs, notify=notify)

    def _pull_bluetooth_async(self) -> None:
        if self._system_bus is None or self._closed:
            return

        def on_done(bus: Gio.DBusConnection, res: Gio.AsyncResult) -> None:
            if self._closed:
                return
            try:
                objs = bus.call_finish(res).unpack()[0]
            except Exception:
                return
            self._apply_bluetooth_objects(objs, notify=True)

        self._system_bus.call(
            BLUEZ_BUS,
            "/",
            "org.freedesktop.DBus.ObjectManager",
            "GetManagedObjects",
            None,
            GLib.VariantType("(a{oa{sa{sv}}})"),
            Gio.DBusCallFlags.NONE,
            700,
            None,
            on_done,
        )

    def _apply_bluetooth_objects(self, objs: dict, notify: bool = False) -> None:
        powered = False
        connected = False
        dev_name = ""
        for path, ifaces in objs.items():
            if "org.bluez.Adapter1" in ifaces:
                self._bt_adapter_path = path
                if bool(ifaces["org.bluez.Adapter1"].get("Powered", False)):
                    powered = True
            if "org.bluez.Device1" in ifaces:
                d = ifaces["org.bluez.Device1"]
                if bool(d.get("Connected", False)):
                    connected = True
                    dev_name = str(d.get("Alias") or d.get("Name") or "Connected")

        new_connected = powered and connected
        new_name = dev_name if new_connected else ""
        changed = (
            powered != self.bt_powered
            or new_connected != self.bt_connected
            or new_name != self.bt_device_name
        )
        self.bt_powered = powered
        self.bt_connected = new_connected
        self.bt_device_name = new_name
        if notify and changed:
            self._emit()

    def toggle_bluetooth(self) -> None:
        if self._system_bus is None:
            return
        target = not self.bt_powered
        self.bt_powered = target
        if not target:
            self.bt_connected = False
            self.bt_device_name = ""
        self._emit()
        try:
            self._system_bus.call(
                BLUEZ_BUS,
                self._bt_adapter_path,
                PROPS_IFACE,
                "Set",
                GLib.Variant(
                    "(ssv)",
                    ("org.bluez.Adapter1", "Powered", GLib.Variant("b", target)),
                ),
                None,
                Gio.DBusCallFlags.NONE,
                1000,
                None,
                None,
            )
        except Exception:
            pass

    def refresh_network_async(self) -> None:
        threading.Thread(target=self._network_worker, daemon=True).start()

    def _network_worker(self) -> None:
        env = {**os.environ, "LC_ALL": "C"}
        enabled = True
        connected = False
        ssid = "Disconnected"
        try:
            radio = subprocess.check_output(
                ["nmcli", "radio", "wifi"],
                env=env,
                stderr=subprocess.DEVNULL,
                text=True,
                timeout=1.2,
            ).strip()
            enabled = radio.lower() == "enabled"
            if enabled:
                out = subprocess.check_output(
                    ["nmcli", "-t", "-f", "TYPE,STATE,CONNECTION", "dev", "status"],
                    env=env,
                    stderr=subprocess.DEVNULL,
                    text=True,
                    timeout=1.2,
                )
                for line in out.splitlines():
                    parts = line.split(":", 2)
                    if len(parts) >= 3 and parts[0] == "wifi":
                        if parts[1].startswith("connected") and parts[2]:
                            connected = True
                            ssid = (
                                parts[2]
                                .replace("\\\\", "\x00")
                                .replace("\\:", ":")
                                .replace("\x00", "\\")
                            )
                            break
            else:
                ssid = "Off"
        except Exception:
            pass

        def apply_net() -> bool:
            if self._closed:
                return False
            changed = (
                enabled != self.wifi_enabled
                or connected != self.wifi_connected
                or ssid != self.wifi_ssid
            )
            self.wifi_enabled = enabled
            self.wifi_connected = connected
            self.wifi_ssid = ssid
            if changed:
                self._emit()
            return False

        GLib.idle_add(apply_net)

    def toggle_wifi(self) -> None:
        target = not self.wifi_enabled
        self.wifi_enabled = target
        if not target:
            self.wifi_connected = False
            self.wifi_ssid = "Off"
        else:
            self.wifi_ssid = "Connecting..."
        self._emit()

        def worker() -> None:
            try:
                subprocess.run(
                    ["nmcli", "radio", "wifi", "on" if target else "off"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=2.5,
                    check=False,
                )
            except Exception:
                pass
            time.sleep(0.8)
            self._network_worker()

        threading.Thread(target=worker, daemon=True).start()

    # ------------------------------------------------------------------
    # CPU & Memory Telemetry
    # ------------------------------------------------------------------
    def sample_telemetry(self) -> None:
        raw_cpu = float(psutil.cpu_percent(interval=None))
        self.cpu_pct = (
            raw_cpu
            if self.cpu_pct == 0.0
            else (self.cpu_pct * 0.55 + raw_cpu * 0.45)
        )
        vm = psutil.virtual_memory()
        self.ram_pct = float(vm.percent)
        self.ram_used_gb = vm.used / (1024**3)
        self.ram_total_gb = max(0.1, vm.total / (1024**3))

    @staticmethod
    def _read_net_bytes() -> tuple[int, int]:
        rx_total = 0
        tx_total = 0
        try:
            with open("/proc/net/dev", "r", encoding="utf-8") as fh:
                for line in fh.readlines()[2:]:
                    if ":" not in line:
                        continue
                    iface, rest = line.split(":", 1)
                    name = iface.strip()
                    if not name or name == "lo":
                        continue
                    cols = rest.split()
                    if len(cols) >= 9:
                        rx_total += int(cols[0])
                        tx_total += int(cols[8])
        except (OSError, ValueError):
            pass
        return rx_total, tx_total

    def sample_net_speed(self) -> tuple[float, float]:
        now = time.monotonic()
        rx, tx = self._read_net_bytes()
        if self._net_prev_rx is None or self._net_prev_tx is None or self._net_prev_ts <= 0.0:
            self._net_prev_rx, self._net_prev_tx, self._net_prev_ts = rx, tx, now
            self.net_down_bps = 0.0
            self.net_up_bps = 0.0
            return 0.0, 0.0
        dt = max(0.2, now - self._net_prev_ts)
        drx = max(0, rx - self._net_prev_rx)
        dtx = max(0, tx - self._net_prev_tx)
        self._net_prev_rx, self._net_prev_tx, self._net_prev_ts = rx, tx, now
        raw_down = drx / dt
        raw_up = dtx / dt
        self.net_down_bps = raw_down if raw_down < 512 else (self.net_down_bps * 0.30 + raw_down * 0.70)
        self.net_up_bps = raw_up if raw_up < 512 else (self.net_up_bps * 0.30 + raw_up * 0.70)
        return self.net_down_bps, self.net_up_bps

    @staticmethod
    def format_rate(bps: float, compact: bool = False) -> str:
        if bps < 1024.0:
            return "0K" if compact else "0 KB/s"
        kb = bps / 1024.0
        if kb < 100.0:
            return f"{kb:.0f}K" if compact else f"{kb:.1f}K"
        if kb < 1024.0:
            return f"{kb:.0f}K"
        mb = kb / 1024.0
        if mb < 10.0:
            return f"{mb:.1f}M"
        return f"{mb:.0f}M"

    @property
    def net_speed_compact_text(self) -> str:
        return f"↓{self.format_rate(self.net_down_bps, True)} ↑{self.format_rate(self.net_up_bps, True)}"

    @property
    def net_speed_vertical_pair(self) -> tuple[str, str]:
        return (
            f"↓{self.format_rate(self.net_down_bps, True)}",
            f"↑{self.format_rate(self.net_up_bps, True)}",
        )

    # ------------------------------------------------------------------
    # One-Click Safe RAM Cache & Temp Storage Cleaners
    # ------------------------------------------------------------------
    @staticmethod
    def _format_bytes(num_bytes: int) -> str:
        val = float(max(0, num_bytes))
        for unit in ("B", "KB", "MB", "GB"):
            if val < 1024.0 or unit == "GB":
                return f"{val:.1f} {unit}" if unit in ("MB", "GB") else f"{int(val)} {unit}"
            val /= 1024.0
        return "0 B"

    @staticmethod
    def _dir_size(path: str) -> int:
        total = 0
        if not os.path.exists(path):
            return 0
        if os.path.isfile(path) or os.path.islink(path):
            try:
                return os.lstat(path).st_size
            except OSError:
                return 0
        for root, _dirs, files in os.walk(path):
            for fn in files:
                try:
                    total += os.lstat(os.path.join(root, fn)).st_size
                except OSError:
                    pass
        return total

    @classmethod
    def clean_safe_storage_paths(cls, targets: list[str] | None = None) -> tuple[int, int]:
        """Deletes only safe, regenerable user caches & temp files. Returns (bytes_freed, items_removed)."""
        import glob
        import shutil

        if targets is None:
            home = os.path.expanduser("~")
            targets = [
                os.path.join(home, ".local/share/Trash/files"),
                os.path.join(home, ".local/share/Trash/info"),
                os.path.join(home, ".cache/thumbnails"),
                os.path.join(home, ".cache/pip"),
                os.path.join(home, ".cache/uv"),
                os.path.join(home, ".npm/_cacache"),
                os.path.join(home, "snap/brave/common/.cache"),
                *glob.glob(os.path.join(home, ".cache/mozilla/firefox/*/cache2")),
                *glob.glob(os.path.join(home, ".cache/fs-chrome-*")),
                *glob.glob("/tmp/anime-cdp-*"),
                *glob.glob("/tmp/org.chromium.Chromium.*"),
            ]

        freed = 0
        removed = 0
        for tpath in targets:
            if not os.path.exists(tpath):
                continue
            if os.path.isdir(tpath) and not os.path.islink(tpath):
                for entry in list(os.listdir(tpath)):
                    full = os.path.join(tpath, entry)
                    sz = cls._dir_size(full)
                    try:
                        if os.path.isdir(full) and not os.path.islink(full):
                            shutil.rmtree(full, ignore_errors=True)
                        else:
                            os.unlink(full)
                        freed += sz
                        removed += 1
                    except OSError:
                        pass
            else:
                sz = cls._dir_size(tpath)
                try:
                    os.unlink(tpath)
                    freed += sz
                    removed += 1
                except OSError:
                    pass
        return freed, removed

    def clear_ram_cache_async(self, on_done: Callable[[str], None]) -> None:
        """Flushes dirty buffers, trims heap, and drops kernel page cache if passwordless sudo allows."""
        def worker() -> None:
            import ctypes
            import gc

            before_avail = psutil.virtual_memory().available
            gc.collect()
            try:
                libc = ctypes.CDLL("libc.so.6")
                libc.malloc_trim(0)
            except Exception:
                pass
            try:
                os.sync()
            except Exception:
                pass
            dropped_kernel = False
            try:
                r = subprocess.run(
                    ["sudo", "-n", "sh", "-c", "sync && echo 3 > /proc/sys/vm/drop_caches"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=3.0,
                    check=False,
                )
                dropped_kernel = r.returncode == 0
            except Exception:
                pass
            time.sleep(0.15)
            after_avail = psutil.virtual_memory().available
            self.sample_telemetry()
            delta = max(0, after_avail - before_avail)
            if delta >= 1024 * 1024:
                msg = f"Freed {self._format_bytes(delta)}"
            elif dropped_kernel:
                msg = "Caches dropped"
            else:
                msg = "Heap & sync OK"

            def finish() -> bool:
                if not self._closed:
                    on_done(msg)
                    self._emit()
                return False

            GLib.idle_add(finish)

        threading.Thread(target=worker, daemon=True).start()

    def clear_safe_storage_async(self, on_done: Callable[[str], None]) -> None:
        """Clears safe user caches, Trash, thumbnails, and stale render temp dirs asynchronously."""
        def worker() -> None:
            freed, count = self.clean_safe_storage_paths()
            msg = f"Freed {self._format_bytes(freed)}" if freed > 0 else ("Already clean" if count == 0 else "Cleaned")

            def finish() -> bool:
                if not self._closed:
                    on_done(msg)
                    self._emit()
                return False

            GLib.idle_add(finish)

        threading.Thread(target=worker, daemon=True).start()
