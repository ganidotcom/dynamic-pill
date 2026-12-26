"""PipeWire / WirePlumber audio I/O controller + real-time 24-band GStreamer FFT analyzer."""

from __future__ import annotations

import json
import os
import re
import subprocess
import threading
import time
from dataclasses import dataclass
from typing import Callable

import gi

gi.require_version("Gst", "1.0")
from gi.repository import GLib, Gst  # noqa: E402

Gst.init(None)

_MAG_RE = re.compile(r"magnitude=\(float\)\{\s*([^}]*)\}")
_VOL_RE = re.compile(r"Volume:\s*([0-9]+(?:\.[0-9]+)?)")
_CLEAN_ENV = {**os.environ, "LC_ALL": "C"}


@dataclass
class AudioEndpoint:
    node_id: int
    name: str
    description: str
    is_default: bool = False


class AudioService:
    """Manages PipeWire volume, mic, output/input switching, OSD detection, and FFT spectrum."""

    NUM_BARS = 24

    def __init__(
        self,
        on_change: Callable[[], None] | None = None,
        on_osd: Callable[[str, int, bool, str], None] | None = None,
        on_spectrum: Callable[[list[float]], None] | None = None,
    ) -> None:
        self._on_change = on_change
        self._on_osd = on_osd
        self._on_spectrum = on_spectrum

        self.volume: int = 75
        self.muted: bool = False
        self.mic_volume: int = 100
        self.mic_muted: bool = False

        self.sinks: list[AudioEndpoint] = []
        self.sources: list[AudioEndpoint] = []
        self.default_sink_name: str = ""
        self.default_sink_desc: str = "Output"
        self.default_source_name: str = ""
        self.default_source_desc: str = "Microphone"

        self.bars: list[float] = [0.0] * self.NUM_BARS
        self._pipe: Gst.Element | None = None
        self._pipe_sink_name: str = ""
        self._spectrum_wanted: bool = False

        self._suppress_vol_osd_until: float = 0.0
        self._suppress_mic_osd_until: float = 0.0
        self._running: bool = True
        self._initialized: bool = False
        self._last_poll_ok: bool = True
        self._poll_lock = threading.Lock()

        self.refresh_devices_sync()
        self._poll_volumes_sync(trigger_osd=False)
        self._initialized = True

        self._watcher_thread = threading.Thread(
            target=self._background_volume_watcher, daemon=True
        )
        self._watcher_thread.start()

    def close(self) -> None:
        self._running = False
        self._spectrum_wanted = False
        self._stop_spectrum_pipeline()

    # ------------------------------------------------------------------
    # Real-time GStreamer Output Monitor FFT Spectrum (zero mic indicator)
    # ------------------------------------------------------------------
    def set_spectrum_active(self, active: bool) -> None:
        self._spectrum_wanted = bool(active)
        if active:
            self._ensure_spectrum_pipeline()
        else:
            self._stop_spectrum_pipeline()
            if any(b > 0.005 for b in self.bars):
                self.bars = [0.0] * self.NUM_BARS
                if self._on_spectrum:
                    self._on_spectrum(self.bars)

    def _ensure_spectrum_pipeline(self) -> None:
        monitor = (
            f"{self.default_sink_name}.monitor"
            if self.default_sink_name
            else "@DEFAULT_MONITOR@"
        )
        if self._pipe is not None and self._pipe_sink_name == monitor:
            self._pipe.set_state(Gst.State.PLAYING)
            return

        self._stop_spectrum_pipeline()
        self._pipe_sink_name = monitor
        launch = (
            f'pulsesrc device="{monitor}" '
            'stream-properties="props,stream.monitor=true" ! '
            "spectrum bands=28 threshold=-76 interval=33000000 post-messages=true ! "
            "fakesink sync=false"
        )
        try:
            pipe = Gst.parse_launch(launch)
            bus = pipe.get_bus()
            if bus is not None:
                bus.add_signal_watch()
                bus.connect("message::element", self._on_gst_element_msg)
                bus.connect("message::error", self._on_gst_error_msg)
            pipe.set_state(Gst.State.PLAYING)
            self._pipe = pipe
        except Exception:
            self._pipe = None

    def _stop_spectrum_pipeline(self) -> None:
        if self._pipe is not None:
            try:
                bus = self._pipe.get_bus()
                if bus is not None:
                    bus.remove_signal_watch()
                self._pipe.set_state(Gst.State.NULL)
            except Exception:
                pass
            self._pipe = None

    def _on_gst_error_msg(self, _bus: Gst.Bus, _msg: Gst.Message) -> None:
        self._stop_spectrum_pipeline()

    def _on_gst_element_msg(self, _bus: Gst.Bus, msg: Gst.Message) -> None:
        struct = msg.get_structure()
        if struct is None or struct.get_name() != "spectrum":
            return
        m = _MAG_RE.search(struct.to_string())
        if not m:
            return
        raw_parts = m.group(1).split(",")
        vals: list[float] = []
        for idx, tok in enumerate(raw_parts):
            if idx == 0:
                continue  # skip DC bin 0
            if len(vals) >= self.NUM_BARS:
                break
            try:
                db = float(tok.strip())
            except ValueError:
                db = -76.0
            if db <= -73.5:
                vals.append(0.0)
                continue
            # Perceptual treble lift + sensitive -70dB..0dB dynamic range for desktop music
            lift = min(14.0, idx * 0.55)
            norm = max(0.0, min(1.0, (db + 70.0 + lift) / 48.0))
            vals.append(norm**1.25)

        while len(vals) < self.NUM_BARS:
            vals.append(0.0)

        changed = False
        new_bars: list[float] = []
        for old, target in zip(self.bars, vals):
            if target >= old:
                cur = old + (target - old) * 0.62
            else:
                cur = max(0.0, old * 0.76 - 0.012)
            if abs(cur - old) > 0.008:
                changed = True
            new_bars.append(cur)

        self.bars = new_bars
        if changed and self._on_spectrum:
            self._on_spectrum(self.bars)

    # ------------------------------------------------------------------
    # Volume & Endpoint Discovery
    # ------------------------------------------------------------------
    @staticmethod
    def _parse_wpctl_volume(target: str) -> tuple[int, bool] | None:
        try:
            out = subprocess.check_output(
                ["wpctl", "get-volume", target],
                env=_CLEAN_ENV,
                stderr=subprocess.DEVNULL,
                text=True,
                timeout=0.8,
            )
        except Exception:
            return None
        m = _VOL_RE.search(out)
        if not m:
            return None
        pct = int(round(float(m.group(1)) * 100.0))
        muted = "[MUTED]" in out
        return max(0, min(150, pct)), muted

    def _poll_volumes_sync(self, trigger_osd: bool = True) -> bool:
        with self._poll_lock:
            sink_res = self._parse_wpctl_volume("@DEFAULT_AUDIO_SINK@")
            src_res = self._parse_wpctl_volume("@DEFAULT_AUDIO_SOURCE@")
        self._last_poll_ok = (sink_res is not None) or (src_res is not None)

        changed = False
        osd_events: list[tuple[str, int, bool, str]] = []
        now = time.monotonic()

        if sink_res is not None:
            vol, muted = sink_res
            if vol != self.volume or muted != self.muted:
                self.volume = vol
                self.muted = muted
                changed = True
                if (
                    trigger_osd
                    and self._initialized
                    and now >= self._suppress_vol_osd_until
                ):
                    osd_events.append(("volume", vol, muted, self.default_sink_desc))

        if src_res is not None:
            mvol, mmuted = src_res
            if mvol != self.mic_volume or mmuted != self.mic_muted:
                self.mic_volume = mvol
                self.mic_muted = mmuted
                changed = True
                if (
                    trigger_osd
                    and self._initialized
                    and now >= self._suppress_mic_osd_until
                ):
                    osd_events.append(("mic", mvol, mmuted, self.default_source_desc))

        if changed or osd_events:
            def notify() -> bool:
                if not self._running:
                    return False
                if changed and self._on_change:
                    self._on_change()
                if self._on_osd:
                    for kind, val, mut, label in osd_events:
                        self._on_osd(kind, val, mut, label)
                return False

            GLib.idle_add(notify)
        return changed

    def _background_volume_watcher(self) -> None:
        ticks = 0
        fail_streak = 0
        while self._running:
            delay = 0.35 if fail_streak < 3 else min(2.5, 0.35 * (fail_streak - 1))
            time.sleep(delay)
            if not self._running:
                break
            self._poll_volumes_sync(trigger_osd=True)
            if self._last_poll_ok:
                fail_streak = 0
            else:
                fail_streak = min(10, fail_streak + 1)
            ticks += 1
            if ticks % 12 == 0 and fail_streak < 3:
                self._refresh_devices_worker()

    def refresh_devices_async(self) -> None:
        threading.Thread(target=self._refresh_devices_worker, daemon=True).start()

    def refresh_devices_sync(self) -> None:
        sinks, sources, def_sink, def_src = self._query_pw_dump()
        self._apply_devices(sinks, sources, def_sink, def_src, notify=False)

    def _refresh_devices_worker(self) -> None:
        sinks, sources, def_sink, def_src = self._query_pw_dump()
        GLib.idle_add(
            lambda: (
                self._apply_devices(sinks, sources, def_sink, def_src, notify=True),
                False,
            )[-1]
        )

    @staticmethod
    def _query_pw_dump() -> tuple[
        list[AudioEndpoint], list[AudioEndpoint], str, str
    ]:
        try:
            out = subprocess.check_output(
                ["pw-dump"],
                env=_CLEAN_ENV,
                stderr=subprocess.DEVNULL,
                text=True,
                timeout=1.5,
            )
            data = json.loads(out)
        except Exception:
            return [], [], "", ""

        def_sink = ""
        def_source = ""
        for obj in data:
            if obj.get("type") == "PipeWire:Interface:Metadata":
                for meta in obj.get("metadata", []):
                    key = meta.get("key")
                    val = meta.get("value")
                    name = val.get("name", "") if isinstance(val, dict) else ""
                    if key == "default.audio.sink" and name:
                        def_sink = name
                    elif key == "default.audio.source" and name:
                        def_source = name

        sinks: list[AudioEndpoint] = []
        sources: list[AudioEndpoint] = []
        for obj in data:
            props = obj.get("info", {}).get("props", {})
            mclass = props.get("media.class", "")
            if mclass not in ("Audio/Sink", "Audio/Source"):
                continue
            nid = int(obj.get("id", 0))
            name = str(props.get("node.name", "") or "")
            desc = str(
                props.get("node.description")
                or props.get("node.nick")
                or name
                or f"Device {nid}"
            )
            if mclass == "Audio/Sink":
                sinks.append(
                    AudioEndpoint(nid, name, desc, is_default=(name == def_sink))
                )
            else:
                sources.append(
                    AudioEndpoint(nid, name, desc, is_default=(name == def_source))
                )

        if sinks and not any(s.is_default for s in sinks):
            sinks[0].is_default = True
            def_sink = sinks[0].name
        if sources and not any(s.is_default for s in sources):
            sources[0].is_default = True
            def_source = sources[0].name

        return sinks, sources, def_sink, def_source

    def _apply_devices(
        self,
        sinks: list[AudioEndpoint],
        sources: list[AudioEndpoint],
        def_sink: str,
        def_src: str,
        notify: bool = True,
    ) -> None:
        if (not self._running and notify) or (not sinks and not sources):
            return
        prev_sink = self.default_sink_name
        self.sinks = sinks
        self.sources = sources
        self.default_sink_name = def_sink
        self.default_source_name = def_src

        for s in sinks:
            if s.is_default:
                self.default_sink_desc = s.description
                break
        for s in sources:
            if s.is_default:
                self.default_source_desc = s.description
                break

        if self._spectrum_wanted and def_sink and def_sink != prev_sink:
            self._ensure_spectrum_pipeline()
        if notify and self._on_change:
            self._on_change()

    # ------------------------------------------------------------------
    # Mutations
    # ------------------------------------------------------------------
    def set_volume(self, pct: int, show_osd: bool = False) -> None:
        clamped = max(0, min(120, int(round(pct))))
        self.volume = clamped
        if not show_osd:
            self._suppress_vol_osd_until = time.monotonic() + 0.85
        threading.Thread(
            target=self._run_wpctl,
            args=(["set-volume", "@DEFAULT_AUDIO_SINK@", f"{clamped / 100.0:.2f}"],),
            daemon=True,
        ).start()
        if self.muted and clamped > 0:
            self.muted = False
            threading.Thread(
                target=self._run_wpctl,
                args=(["set-mute", "@DEFAULT_AUDIO_SINK@", "0"],),
                daemon=True,
            ).start()
        if self._on_change:
            self._on_change()
        if show_osd and self._on_osd:
            self._suppress_vol_osd_until = time.monotonic() + 0.85
            self._on_osd("volume", self.volume, self.muted, self.default_sink_desc)

    def adjust_volume(self, delta_pct: int, show_osd: bool = True) -> None:
        self.set_volume(self.volume + delta_pct, show_osd=show_osd)

    def toggle_mute(self, show_osd: bool = False) -> None:
        self.muted = not self.muted
        self._suppress_vol_osd_until = time.monotonic() + 0.85
        val = "1" if self.muted else "0"
        threading.Thread(
            target=self._run_wpctl,
            args=(["set-mute", "@DEFAULT_AUDIO_SINK@", val],),
            daemon=True,
        ).start()
        if self._on_change:
            self._on_change()
        if show_osd and self._on_osd:
            self._on_osd("volume", self.volume, self.muted, self.default_sink_desc)

    def set_mic_volume(self, pct: int, show_osd: bool = False) -> None:
        clamped = max(0, min(120, int(round(pct))))
        self.mic_volume = clamped
        if not show_osd:
            self._suppress_mic_osd_until = time.monotonic() + 0.85
        threading.Thread(
            target=self._run_wpctl,
            args=(["set-volume", "@DEFAULT_AUDIO_SOURCE@", f"{clamped / 100.0:.2f}"],),
            daemon=True,
        ).start()
        if self.mic_muted and clamped > 0:
            self.mic_muted = False
            threading.Thread(
                target=self._run_wpctl,
                args=(["set-mute", "@DEFAULT_AUDIO_SOURCE@", "0"],),
                daemon=True,
            ).start()
        if self._on_change:
            self._on_change()
        if show_osd and self._on_osd:
            self._suppress_mic_osd_until = time.monotonic() + 0.85
            self._on_osd(
                "mic", self.mic_volume, self.mic_muted, self.default_source_desc
            )

    def toggle_mic_mute(self, show_osd: bool = True) -> None:
        self.mic_muted = not self.mic_muted
        self._suppress_mic_osd_until = time.monotonic() + 0.85
        val = "1" if self.mic_muted else "0"
        threading.Thread(
            target=self._run_wpctl,
            args=(["set-mute", "@DEFAULT_AUDIO_SOURCE@", val],),
            daemon=True,
        ).start()
        if self._on_change:
            self._on_change()
        if show_osd and self._on_osd:
            self._on_osd(
                "mic", self.mic_volume, self.mic_muted, self.default_source_desc
            )

    def set_default_sink(self, node_id: int) -> None:
        for s in self.sinks:
            s.is_default = s.node_id == node_id
            if s.is_default:
                self.default_sink_name = s.name
                self.default_sink_desc = s.description
        if self._spectrum_wanted:
            self._ensure_spectrum_pipeline()
        if self._on_change:
            self._on_change()

        def worker() -> None:
            self._run_wpctl(["set-default", str(node_id)])
            time.sleep(0.12)
            self._poll_volumes_sync(trigger_osd=False)
            self._refresh_devices_worker()

        threading.Thread(target=worker, daemon=True).start()

    def set_default_source(self, node_id: int) -> None:
        for s in self.sources:
            s.is_default = s.node_id == node_id
            if s.is_default:
                self.default_source_name = s.name
                self.default_source_desc = s.description
        if self._on_change:
            self._on_change()

        def worker() -> None:
            self._run_wpctl(["set-default", str(node_id)])
            time.sleep(0.12)
            self._poll_volumes_sync(trigger_osd=False)
            self._refresh_devices_worker()

        threading.Thread(target=worker, daemon=True).start()

    @staticmethod
    def _run_wpctl(args: list[str]) -> None:
        try:
            subprocess.run(
                ["wpctl", *args],
                env=_CLEAN_ENV,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=1.0,
                check=False,
            )
        except Exception:
            pass
