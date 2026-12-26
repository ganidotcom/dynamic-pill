"""Curated optical glassmorphism themes (7 Neutral/Dark + 7 Colour Gradients)."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class GlassTheme:
    id: str
    label: str
    tint_rgb: tuple[float, float, float]
    rim_rgb: tuple[float, float, float]
    accent_rgb: tuple[float, float, float]
    swatch_a: tuple[float, float, float]
    swatch_b: tuple[float, float, float]
    vibrance: float = 1.48
    tint_bias: float = 0.0
    frost_boost: float = 1.0
    gradient_strength: float = 0.24  # optical colour gradient intensity when pill_gradient=True


THEMES: tuple[GlassTheme, ...] = (
    # Row 1: 7 Neutral & Dark Studio Glass
    GlassTheme(
        id="liquid",
        label="Liquid",
        tint_rgb=(0.048, 0.056, 0.088),
        rim_rgb=(0.45, 0.78, 1.00),
        accent_rgb=(0.36, 0.66, 1.00),
        swatch_a=(0.24, 0.58, 0.98),
        swatch_b=(0.54, 0.34, 0.96),
        vibrance=1.48,
        tint_bias=0.0,
        frost_boost=1.0,
        gradient_strength=0.22,
    ),
    GlassTheme(
        id="void",
        label="Void",
        tint_rgb=(0.008, 0.009, 0.012),
        rim_rgb=(0.90, 0.92, 0.96),
        accent_rgb=(0.82, 0.86, 0.94),
        swatch_a=(0.05, 0.06, 0.09),
        swatch_b=(0.22, 0.25, 0.32),
        vibrance=1.02,
        tint_bias=0.34,
        frost_boost=0.28,
        gradient_strength=0.16,
    ),
    GlassTheme(
        id="obsidian",
        label="Obsidian",
        tint_rgb=(0.018, 0.022, 0.032),
        rim_rgb=(0.76, 0.84, 0.96),
        accent_rgb=(0.66, 0.74, 0.92),
        swatch_a=(0.12, 0.14, 0.22),
        swatch_b=(0.36, 0.44, 0.62),
        vibrance=1.18,
        tint_bias=0.22,
        frost_boost=0.55,
        gradient_strength=0.20,
    ),
    GlassTheme(
        id="carbon",
        label="Carbon",
        tint_rgb=(0.038, 0.040, 0.044),
        rim_rgb=(0.74, 0.76, 0.79),
        accent_rgb=(0.70, 0.72, 0.76),
        swatch_a=(0.16, 0.17, 0.19),
        swatch_b=(0.38, 0.40, 0.44),
        vibrance=0.92,
        tint_bias=0.26,
        frost_boost=0.72,
        gradient_strength=0.18,
    ),
    GlassTheme(
        id="graphite",
        label="Graphite",
        tint_rgb=(0.072, 0.072, 0.076),
        rim_rgb=(0.86, 0.84, 0.80),
        accent_rgb=(0.84, 0.81, 0.76),
        swatch_a=(0.28, 0.27, 0.26),
        swatch_b=(0.58, 0.55, 0.50),
        vibrance=0.88,
        tint_bias=0.14,
        frost_boost=1.12,
        gradient_strength=0.20,
    ),
    GlassTheme(
        id="slate",
        label="Slate",
        tint_rgb=(0.052, 0.064, 0.082),
        rim_rgb=(0.70, 0.80, 0.92),
        accent_rgb=(0.56, 0.70, 0.86),
        swatch_a=(0.20, 0.28, 0.40),
        swatch_b=(0.48, 0.60, 0.74),
        vibrance=1.08,
        tint_bias=0.16,
        frost_boost=0.95,
        gradient_strength=0.22,
    ),
    GlassTheme(
        id="midnight",
        label="Midnight",
        tint_rgb=(0.016, 0.024, 0.068),
        rim_rgb=(0.42, 0.64, 1.00),
        accent_rgb=(0.34, 0.56, 1.00),
        swatch_a=(0.08, 0.14, 0.42),
        swatch_b=(0.32, 0.54, 0.98),
        vibrance=1.28,
        tint_bias=0.20,
        frost_boost=0.68,
        gradient_strength=0.28,
    ),
    # Row 2: 7 Rich Colour Gradient Optical Glass Themes
    GlassTheme(
        id="aurora",
        label="Aurora",
        tint_rgb=(0.055, 0.035, 0.130),
        rim_rgb=(0.34, 0.96, 0.94),
        accent_rgb=(0.64, 0.42, 1.00),
        swatch_a=(0.14, 0.90, 0.82),
        swatch_b=(0.64, 0.26, 0.98),
        vibrance=1.68,
        tint_bias=0.04,
        frost_boost=1.15,
        gradient_strength=0.38,
    ),
    GlassTheme(
        id="cyber",
        label="Cyber",
        tint_rgb=(0.065, 0.022, 0.115),
        rim_rgb=(0.24, 0.94, 1.00),
        accent_rgb=(0.98, 0.28, 0.78),
        swatch_a=(0.10, 0.86, 1.00),
        swatch_b=(0.98, 0.22, 0.72),
        vibrance=1.70,
        tint_bias=0.05,
        frost_boost=1.05,
        gradient_strength=0.42,
    ),
    GlassTheme(
        id="sunset",
        label="Sunset",
        tint_rgb=(0.115, 0.048, 0.058),
        rim_rgb=(1.00, 0.68, 0.36),
        accent_rgb=(1.00, 0.56, 0.30),
        swatch_a=(0.96, 0.26, 0.42),
        swatch_b=(1.00, 0.74, 0.22),
        vibrance=1.56,
        tint_bias=0.04,
        frost_boost=1.05,
        gradient_strength=0.40,
    ),
    GlassTheme(
        id="sakura",
        label="Sakura",
        tint_rgb=(0.120, 0.052, 0.098),
        rim_rgb=(1.00, 0.60, 0.84),
        accent_rgb=(0.98, 0.48, 0.76),
        swatch_a=(1.00, 0.48, 0.76),
        swatch_b=(0.56, 0.36, 0.98),
        vibrance=1.54,
        tint_bias=0.03,
        frost_boost=1.25,
        gradient_strength=0.38,
    ),
    GlassTheme(
        id="emerald",
        label="Emerald",
        tint_rgb=(0.028, 0.092, 0.078),
        rim_rgb=(0.30, 0.96, 0.68),
        accent_rgb=(0.24, 0.92, 0.62),
        swatch_a=(0.12, 0.88, 0.54),
        swatch_b=(0.12, 0.62, 0.94),
        vibrance=1.55,
        tint_bias=0.04,
        frost_boost=1.10,
        gradient_strength=0.38,
    ),
    GlassTheme(
        id="solar",
        label="Solar",
        tint_rgb=(0.110, 0.068, 0.022),
        rim_rgb=(1.00, 0.82, 0.34),
        accent_rgb=(1.00, 0.68, 0.22),
        swatch_a=(1.00, 0.80, 0.22),
        swatch_b=(0.94, 0.32, 0.18),
        vibrance=1.58,
        tint_bias=0.05,
        frost_boost=1.05,
        gradient_strength=0.40,
    ),
    GlassTheme(
        id="prism",
        label="Prism",
        tint_rgb=(0.050, 0.045, 0.110),
        rim_rgb=(0.74, 0.86, 1.00),
        accent_rgb=(0.48, 0.80, 1.00),
        swatch_a=(0.38, 0.44, 1.00),
        swatch_b=(0.16, 0.94, 0.76),
        vibrance=1.66,
        tint_bias=0.02,
        frost_boost=1.20,
        gradient_strength=0.42,
    ),
)

THEME_MAP: dict[str, GlassTheme] = {t.id: t for t in THEMES}
THEME_IDS: tuple[str, ...] = tuple(t.id for t in THEMES)


def get_theme(theme_id: str | None) -> GlassTheme:
    if isinstance(theme_id, str) and theme_id in THEME_MAP:
        return THEME_MAP[theme_id]
    return THEMES[0]
