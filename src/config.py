"""Atomic persistent configuration & shelf storage for Dynamic Pill."""

from __future__ import annotations

import json
import math
import os
from pathlib import Path
from typing import Any

DEFAULT_CONFIG: dict[str, Any] = {
    "custom_x": None,
    "custom_y": None,
    "hover_expand": True,
    "pinned_open": False,
    "active_tab": "media",
    "time_mode": "pomodoro",  # "pomodoro" | "timer" | "stopwatch"
    "pomodoro_focus_min": 25,
    "pomodoro_short_min": 5,
    "pomodoro_long_min": 15,
    "timer_duration_sec": 300,
    "glass_opacity": 0.84,
    "theme": "liquid",
    "refraction": 1.0,
    "compact_scale": "normal",  # "compact" | "normal" | "large"
    "orientation_mode": "auto",  # "auto" | "horizontal" | "vertical"
    "auto_dock_center": True,
    "clock_24h": None,  # None (system) | True (24h) | False (12h)
    "show_clock": False,
    "show_net_speed": True,
    "show_battery": True,
    "show_media_eq": True,
    "show_status_dots": True,
    "hover_glow": True,
    "pill_gradient": True,
    "backdrop_blur": True,
    "game_scores": {"breaker": 0, "flappy": 0, "snake": 0},
    "shelf_items": [],
}


class ConfigStore:
    """Thread-safe/atomic JSON store under XDG_CONFIG_HOME/dynamic-pill/state.json."""

    def __init__(self, path: Path | None = None) -> None:
        if path is None:
            xdg = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
            path = Path(xdg) / "dynamic-pill" / "state.json"
        self.path = Path(path)
        self.data: dict[str, Any] = dict(DEFAULT_CONFIG)
        self.load()

    def load(self) -> dict[str, Any]:
        merged = dict(DEFAULT_CONFIG)
        if self.path.is_file():
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    for k in DEFAULT_CONFIG:
                        if k in raw:
                            merged[k] = raw[k]
            except (OSError, ValueError, TypeError):
                pass
        for coord_key in ("custom_x", "custom_y"):
            v = merged.get(coord_key)
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
                merged[coord_key] = None
            else:
                merged[coord_key] = int(round(v))
        merged["hover_expand"] = bool(merged.get("hover_expand", True))
        merged["pinned_open"] = bool(merged.get("pinned_open", False))
        for int_key, lo, hi, default_v in (
            ("pomodoro_focus_min", 1, 180, 25),
            ("pomodoro_short_min", 1, 60, 5),
            ("pomodoro_long_min", 1, 120, 15),
            ("timer_duration_sec", 10, 10800, 300),
        ):
            raw_v = merged.get(int_key, default_v)
            try:
                if isinstance(raw_v, bool):
                    raise TypeError
                merged[int_key] = max(lo, min(hi, int(raw_v)))
            except (TypeError, ValueError):
                merged[int_key] = default_v

        merged["shelf_items"] = self._sanitize_shelf(merged.get("shelf_items", []))
        if merged.get("active_tab") not in ("media", "controls", "focus", "games", "style"):
            merged["active_tab"] = "media"
        if merged.get("time_mode") not in ("pomodoro", "timer", "stopwatch"):
            merged["time_mode"] = "pomodoro"
        try:
            op = float(merged.get("glass_opacity", 0.84))
            merged["glass_opacity"] = max(0.55, min(0.96, op))
        except (TypeError, ValueError):
            merged["glass_opacity"] = 0.84
        valid_themes = (
            "liquid", "void", "obsidian", "carbon", "graphite", "slate", "midnight",
            "aurora", "cyber", "sunset", "sakura", "emerald", "solar", "prism",
        )
        if merged.get("theme") not in valid_themes:
            merged["theme"] = "liquid"
        try:
            ref = float(merged.get("refraction", 1.0))
            if not math.isfinite(ref):
                raise ValueError
            merged["refraction"] = max(0.2, min(1.8, ref))
        except (TypeError, ValueError):
            merged["refraction"] = 1.0
        if merged.get("compact_scale") not in ("compact", "normal", "large"):
            merged["compact_scale"] = "normal"
        if merged.get("orientation_mode") not in ("auto", "horizontal", "vertical"):
            merged["orientation_mode"] = "auto"
        merged["auto_dock_center"] = bool(merged.get("auto_dock_center", True))
        clk = merged.get("clock_24h", None)
        merged["clock_24h"] = clk if isinstance(clk, bool) else None
        for bk, default_b in (
            ("show_clock", False),
            ("show_net_speed", True),
            ("show_battery", True),
            ("show_media_eq", True),
            ("show_status_dots", True),
            ("hover_glow", True),
            ("pill_gradient", True),
            ("backdrop_blur", True),
        ):
            merged[bk] = bool(merged.get(bk, default_b))
        raw_scores = merged.get("game_scores")
        scores = {"breaker": 0, "flappy": 0, "snake": 0}
        if isinstance(raw_scores, dict):
            for gk in scores:
                try:
                    v = raw_scores.get(gk, 0)
                    if not isinstance(v, bool):
                        scores[gk] = max(0, int(v))
                except (TypeError, ValueError):
                    pass
        merged["game_scores"] = scores
        self.data = merged
        return self.data

    @staticmethod
    def _sanitize_shelf(items: Any) -> list[str]:
        if not isinstance(items, list):
            return []
        cleaned: list[str] = []
        seen: set[str] = set()
        for item in items:
            if not isinstance(item, str) or not item.strip():
                continue
            p = os.path.abspath(os.path.expanduser(item.strip()))
            if p not in seen and os.path.exists(p):
                seen.add(p)
                cleaned.append(p)
            if len(cleaned) >= 16:
                break
        return cleaned

    def get(self, key: str, default: Any = None) -> Any:
        return self.data.get(key, default)

    def set(self, key: str, value: Any, save_now: bool = True) -> None:
        self.data[key] = value
        if save_now:
            self.save()

    def update(self, patch: dict[str, Any], save_now: bool = True) -> None:
        self.data.update(patch)
        if save_now:
            self.save()

    def save(self) -> bool:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(self.data, indent=2), encoding="utf-8")
            os.replace(tmp, self.path)
            return True
        except OSError:
            return False
