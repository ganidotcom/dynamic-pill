"""Crisp HiDPI Cairo + Pango vector primitives, SF-grade icons, sliders, and arc gauges."""

from __future__ import annotations

import math

import cairo
import gi

gi.require_version("Pango", "1.0")
gi.require_version("PangoCairo", "1.0")
from gi.repository import Pango, PangoCairo  # noqa: E402

FONT_STACK = "Inter, Cantarell, Noto Sans, Sans"
ColorRGBA = tuple[float, float, float, float]
ColorRGB = tuple[float, float, float]


def rounded_rect(
    cr: cairo.Context, x: float, y: float, w: float, h: float, r: float
) -> None:
    if w <= 0.0 or h <= 0.0:
        return
    rr = max(0.0, min(r, w * 0.5, h * 0.5))
    cr.new_sub_path()
    cr.arc(x + w - rr, y + rr, rr, -math.pi * 0.5, 0.0)
    cr.arc(x + w - rr, y + h - rr, rr, 0.0, math.pi * 0.5)
    cr.arc(x + rr, y + h - rr, rr, math.pi * 0.5, math.pi)
    cr.arc(x + rr, y + rr, rr, math.pi, math.pi * 1.5)
    cr.close_path()


def draw_text(
    cr: cairo.Context,
    text: str,
    x: float,
    y: float,
    size_px: float = 13.0,
    weight: int = 500,
    color: ColorRGBA = (1.0, 1.0, 1.0, 0.95),
    align: str = "left",
    valign: str = "middle",
    max_width: float | None = None,
    tabular: bool = False,
) -> tuple[float, float]:
    """Draws crisp Pango text in logical pixels and returns (width, height)."""
    if not text or color[3] <= 0.004:
        return (0.0, 0.0)

    layout = PangoCairo.create_layout(cr)
    desc = Pango.FontDescription.from_string(FONT_STACK)
    desc.set_absolute_size(int(round(size_px * Pango.SCALE)))
    desc.set_weight(Pango.Weight(weight))
    layout.set_font_description(desc)

    if tabular:
        attrs = Pango.AttrList.new()
        attrs.insert(Pango.attr_font_features_new("tnum=1"))
        layout.set_attributes(attrs)

    if max_width is not None and max_width > 4.0:
        layout.set_width(int(round(max_width * Pango.SCALE)))
        layout.set_ellipsize(Pango.EllipsizeMode.END)
        layout.set_single_paragraph_mode(True)

    layout.set_text(text, -1)
    tw_p, th_p = layout.get_size()
    tw = tw_p / Pango.SCALE
    th = th_p / Pango.SCALE

    dx = x
    if align == "center":
        if max_width is not None:
            layout.set_alignment(Pango.Alignment.CENTER)
            dx = x - max_width * 0.5
        else:
            dx = x - tw * 0.5
    elif align == "right":
        if max_width is not None:
            layout.set_alignment(Pango.Alignment.RIGHT)
            dx = x - max_width
        else:
            dx = x - tw

    dy = y
    if valign == "middle":
        dy = y - th * 0.5
    elif valign == "bottom":
        dy = y - th

    cr.save()
    cr.set_source_rgba(*color)
    cr.move_to(dx, dy)
    PangoCairo.show_layout(cr, layout)
    cr.new_path()
    cr.restore()
    return (tw, th)


def draw_glass_card(
    cr: cairo.Context,
    x: float,
    y: float,
    w: float,
    h: float,
    r: float = 12.0,
    hovered: bool = False,
    pressed: bool = False,
    active: bool = False,
    accent: ColorRGB = (0.38, 0.68, 1.0),
    alpha: float = 1.0,
) -> None:
    """Draws an inner translucent sub-card / button with subtle top rim specular."""
    if alpha <= 0.004:
        return
    cr.save()
    rounded_rect(cr, x, y, w, h, r)
    if active:
        base_a = (0.24 if pressed else (0.34 if hovered else 0.28)) * alpha
        cr.set_source_rgba(accent[0], accent[1], accent[2], base_a)
    else:
        fill_a = (0.17 if pressed else (0.135 if hovered else 0.075)) * alpha
        cr.set_source_rgba(1.0, 1.0, 1.0, fill_a)
    cr.fill_preserve()

    # Subtle 1px rim border
    if active:
        cr.set_source_rgba(
            min(1.0, accent[0] + 0.25),
            min(1.0, accent[1] + 0.25),
            min(1.0, accent[2] + 0.25),
            0.48 * alpha,
        )
    else:
        border_a = (0.24 if hovered else 0.12) * alpha
        cr.set_source_rgba(1.0, 1.0, 1.0, border_a)
    cr.set_line_width(1.0)
    cr.stroke()
    cr.restore()


def draw_glass_slider(
    cr: cairo.Context,
    x: float,
    y: float,
    w: float,
    h: float,
    fraction: float,
    accent: ColorRGB = (0.38, 0.72, 1.0),
    hovered: bool = False,
    alpha: float = 1.0,
) -> None:
    """Draws a tactile recessed glass capsule slider with luminous fill and thumb."""
    frac = max(0.0, min(1.0, fraction))
    r = h * 0.5
    cr.save()
    rounded_rect(cr, x, y, w, h, r)
    cr.set_source_rgba(1.0, 1.0, 1.0, (0.14 if hovered else 0.10) * alpha)
    cr.fill_preserve()
    cr.set_source_rgba(1.0, 1.0, 1.0, 0.12 * alpha)
    cr.set_line_width(0.9)
    cr.stroke()

    # Clip to capsule for smooth luminous bar without wiping outer pill clip
    cr.save()
    rounded_rect(cr, x, y, w, h, r)
    cr.clip()
    fill_w = max(h if frac > 0.01 else 0.0, w * frac)
    if fill_w > 0.5:
        grad = cairo.LinearGradient(x, y, x + max(12.0, fill_w), y)
        grad.add_color_stop_rgba(
            0.0,
            accent[0] * 0.85,
            accent[1] * 0.85,
            accent[2] * 0.85,
            0.88 * alpha,
        )
        grad.add_color_stop_rgba(
            1.0,
            min(1.0, accent[0] + 0.18),
            min(1.0, accent[1] + 0.18),
            min(1.0, accent[2] + 0.18),
            0.96 * alpha,
        )
        rounded_rect(cr, x, y, fill_w, h, r)
        cr.set_source(grad)
        cr.fill()
    cr.restore()

    if hovered:
        thumb_x = max(x + r, min(x + w - r, x + w * frac))
        cr.new_sub_path()
        cr.arc(thumb_x, y + r, r + 1.5, 0.0, math.tau)
        cr.set_source_rgba(1.0, 1.0, 1.0, 0.96 * alpha)
        cr.fill()
    cr.restore()


def draw_arc_gauge(
    cr: cairo.Context,
    cx: float,
    cy: float,
    radius: float,
    thickness: float,
    fraction: float,
    accent: ColorRGB,
    value_text: str,
    label: str,
    sub_text: str = "",
    alpha: float = 1.0,
) -> None:
    """240-degree precision optical arc gauge for CPU, RAM, Battery, or Pomodoro."""
    frac = max(0.0, min(1.0, fraction))
    start_a = math.radians(150.0)
    span_a = math.radians(240.0)
    end_a = start_a + span_a

    cr.save()
    cr.set_line_cap(cairo.LINE_CAP_ROUND)
    cr.set_line_width(thickness)

    # Track
    cr.new_sub_path()
    cr.arc(cx, cy, radius, start_a, end_a)
    cr.set_source_rgba(1.0, 1.0, 1.0, 0.11 * alpha)
    cr.stroke()

    # Active glowing arc
    if frac > 0.005:
        act_end = start_a + span_a * frac
        # Soft outer glow
        cr.set_line_width(thickness + 3.0)
        cr.new_sub_path()
        cr.arc(cx, cy, radius, start_a, act_end)
        cr.set_source_rgba(accent[0], accent[1], accent[2], 0.22 * alpha)
        cr.stroke()

        cr.set_line_width(thickness)
        grad = cairo.LinearGradient(cx - radius, cy + radius, cx + radius, cy - radius)
        grad.add_color_stop_rgba(
            0.0, accent[0] * 0.85, accent[1] * 0.85, accent[2], 0.95 * alpha
        )
        grad.add_color_stop_rgba(
            1.0,
            min(1.0, accent[0] + 0.24),
            min(1.0, accent[1] + 0.24),
            min(1.0, accent[2] + 0.24),
            1.0 * alpha,
        )
        cr.new_sub_path()
        cr.arc(cx, cy, radius, start_a, act_end)
        cr.set_source(grad)
        cr.stroke()

    cr.restore()

    draw_text(
        cr,
        value_text,
        cx,
        cy - 2.0,
        size_px=13.0,
        weight=700,
        color=(1.0, 1.0, 1.0, 0.96 * alpha),
        align="center",
        tabular=True,
    )
    draw_text(
        cr,
        label,
        cx,
        cy + radius * 0.72,
        size_px=10.5,
        weight=600,
        color=(0.82, 0.87, 0.95, 0.85 * alpha),
        align="center",
    )
    if sub_text:
        draw_text(
            cr,
            sub_text,
            cx,
            cy + radius * 0.72 + 13.0,
            size_px=9.5,
            weight=500,
            color=(0.68, 0.74, 0.84, 0.72 * alpha),
            align="center",
            max_width=radius * 3.1,
        )


# ----------------------------------------------------------------------
# Crisp Vector Iconography
# ----------------------------------------------------------------------
def draw_icon_speaker(
    cr: cairo.Context,
    cx: float,
    cy: float,
    size: float,
    vol_pct: int,
    muted: bool,
    color: ColorRGBA = (1.0, 1.0, 1.0, 0.95),
) -> None:
    s = size * 0.5
    cr.save()
    cr.set_source_rgba(*color)
    cr.set_line_cap(cairo.LINE_CAP_ROUND)
    cr.set_line_join(cairo.LINE_JOIN_ROUND)

    # Speaker body + cone
    cr.move_to(cx - s * 0.75, cy - s * 0.28)
    cr.line_to(cx - s * 0.38, cy - s * 0.28)
    cr.line_to(cx + s * 0.04, cy - s * 0.68)
    cr.line_to(cx + s * 0.04, cy + s * 0.68)
    cr.line_to(cx - s * 0.38, cy + s * 0.28)
    cr.line_to(cx - s * 0.75, cy + s * 0.28)
    cr.close_path()
    cr.fill()

    cr.set_line_width(max(1.4, size * 0.10))
    if muted or vol_pct <= 0:
        cr.move_to(cx + s * 0.30, cy - s * 0.30)
        cr.line_to(cx + s * 0.78, cy + s * 0.30)
        cr.move_to(cx + s * 0.78, cy - s * 0.30)
        cr.line_to(cx + s * 0.30, cy + s * 0.30)
        cr.stroke()
    else:
        if vol_pct > 5:
            cr.new_sub_path()
            cr.arc(cx + s * 0.06, cy, s * 0.38, -0.68, 0.68)
            cr.stroke()
        if vol_pct >= 50:
            cr.new_sub_path()
            cr.arc(cx + s * 0.06, cy, s * 0.70, -0.74, 0.74)
            cr.stroke()
    cr.restore()


def draw_icon_mic(
    cr: cairo.Context,
    cx: float,
    cy: float,
    size: float,
    muted: bool,
    color: ColorRGBA = (1.0, 1.0, 1.0, 0.95),
) -> None:
    s = size * 0.5
    cr.save()
    cr.set_source_rgba(*color)
    cr.set_line_cap(cairo.LINE_CAP_ROUND)
    cr.set_line_width(max(1.4, size * 0.105))

    rounded_rect(cr, cx - s * 0.28, cy - s * 0.78, s * 0.56, s * 0.96, s * 0.28)
    cr.fill()

    cr.new_sub_path()
    cr.arc(cx, cy - s * 0.08, s * 0.54, 0.15, math.pi - 0.15)
    cr.stroke()

    cr.move_to(cx, cy + s * 0.46)
    cr.line_to(cx, cy + s * 0.78)
    cr.move_to(cx - s * 0.30, cy + s * 0.78)
    cr.line_to(cx + s * 0.30, cy + s * 0.78)
    cr.stroke()

    if muted:
        cr.set_source_rgba(1.0, 0.40, 0.44, color[3])
        cr.set_line_width(max(1.6, size * 0.12))
        cr.move_to(cx - s * 0.72, cy - s * 0.68)
        cr.line_to(cx + s * 0.72, cy + s * 0.68)
        cr.stroke()
    cr.restore()


def draw_icon_sun(
    cr: cairo.Context,
    cx: float,
    cy: float,
    size: float,
    pct: int = 80,
    color: ColorRGBA = (1.0, 0.86, 0.38, 0.96),
) -> None:
    s = size * 0.5
    cr.save()
    cr.set_source_rgba(*color)
    cr.new_sub_path()
    cr.arc(cx, cy, s * 0.36, 0.0, math.tau)
    cr.fill()

    ray_scale = 0.72 + 0.28 * max(0.0, min(1.0, pct / 100.0))
    cr.set_line_cap(cairo.LINE_CAP_ROUND)
    cr.set_line_width(max(1.3, size * 0.095))
    for i in range(8):
        ang = i * (math.tau / 8.0)
        r0 = s * 0.56
        r1 = s * (0.86 * ray_scale)
        cr.move_to(cx + math.cos(ang) * r0, cy + math.sin(ang) * r0)
        cr.line_to(cx + math.cos(ang) * r1, cy + math.sin(ang) * r1)
    cr.stroke()
    cr.restore()


def draw_icon_battery(
    cr: cairo.Context,
    x: float,
    y: float,
    w: float,
    h: float,
    pct: int,
    charging: bool,
    alpha: float = 1.0,
) -> None:
    body_w = w - 2.6
    r = min(3.4, h * 0.32)
    cr.save()
    rounded_rect(cr, x, y, body_w, h, r)
    cr.set_source_rgba(1.0, 1.0, 1.0, 0.42 * alpha)
    cr.set_line_width(1.15)
    cr.stroke()

    # Terminal nub
    nub_h = h * 0.42
    rounded_rect(cr, x + body_w + 1.0, y + (h - nub_h) * 0.5, 1.8, nub_h, 0.9)
    cr.set_source_rgba(1.0, 1.0, 1.0, 0.42 * alpha)
    cr.fill()

    # Fill level
    pad = 1.9
    inner_w = max(0.0, (body_w - pad * 2.0) * max(0.06, min(1.0, pct / 100.0)))
    inner_h = max(1.0, h - pad * 2.0)
    if charging:
        fill_col = (0.24, 0.92, 0.58, 0.96 * alpha)
    elif pct <= 15:
        fill_col = (1.0, 0.36, 0.38, 0.96 * alpha)
    elif pct <= 25:
        fill_col = (1.0, 0.74, 0.24, 0.96 * alpha)
    else:
        fill_col = (0.94, 0.97, 1.0, 0.92 * alpha)

    rounded_rect(cr, x + pad, y + pad, inner_w, inner_h, max(1.2, r - 1.2))
    cr.set_source_rgba(*fill_col)
    cr.fill()

    if charging:
        bx = x + body_w * 0.5
        by = y + h * 0.5
        cr.move_to(bx + 0.8, by - h * 0.42)
        cr.line_to(bx - 2.6, by + 0.4)
        cr.line_to(bx - 0.2, by + 0.4)
        cr.line_to(bx - 1.0, by + h * 0.42)
        cr.line_to(bx + 2.6, by - 0.4)
        cr.line_to(bx + 0.2, by - 0.4)
        cr.close_path()
        cr.set_source_rgba(0.05, 0.12, 0.08, 0.95 * alpha)
        cr.fill_preserve()
        cr.set_source_rgba(1.0, 1.0, 1.0, 0.95 * alpha)
        cr.set_line_width(0.6)
        cr.stroke()
    cr.restore()


def draw_icon_wifi(
    cr: cairo.Context,
    cx: float,
    cy: float,
    size: float,
    enabled: bool,
    connected: bool,
    color: ColorRGBA = (1.0, 1.0, 1.0, 0.95),
) -> None:
    s = size * 0.5
    cr.save()
    base_y = cy + s * 0.46
    col = color if (enabled and connected) else (color[0], color[1], color[2], color[3] * 0.42)
    cr.set_source_rgba(*col)
    cr.set_line_cap(cairo.LINE_CAP_ROUND)
    cr.set_line_width(max(1.35, size * 0.105))

    cr.new_sub_path()
    cr.arc(cx, base_y, max(1.3, size * 0.09), 0.0, math.tau)
    cr.fill()

    for mult in (0.44, 0.78, 1.12):
        cr.new_sub_path()
        cr.arc(cx, base_y, s * mult, -math.pi * 0.76, -math.pi * 0.24)
        cr.stroke()

    if not enabled:
        cr.set_source_rgba(1.0, 0.42, 0.45, color[3])
        cr.move_to(cx - s * 0.75, cy - s * 0.65)
        cr.line_to(cx + s * 0.75, cy + s * 0.65)
        cr.stroke()
    cr.restore()


def draw_icon_bluetooth(
    cr: cairo.Context,
    cx: float,
    cy: float,
    size: float,
    powered: bool,
    connected: bool,
    color: ColorRGBA = (1.0, 1.0, 1.0, 0.95),
) -> None:
    s = size * 0.5
    cr.save()
    col = color if powered else (color[0], color[1], color[2], color[3] * 0.40)
    cr.set_source_rgba(*col)
    cr.set_line_cap(cairo.LINE_CAP_ROUND)
    cr.set_line_join(cairo.LINE_JOIN_ROUND)
    cr.set_line_width(max(1.35, size * 0.10))

    cr.move_to(cx - s * 0.42, cy - s * 0.36)
    cr.line_to(cx + s * 0.42, cy + s * 0.38)
    cr.line_to(cx, cy + s * 0.80)
    cr.line_to(cx, cy - s * 0.80)
    cr.line_to(cx + s * 0.42, cy - s * 0.38)
    cr.line_to(cx - s * 0.42, cy + s * 0.36)
    cr.stroke()

    if connected:
        for dx in (-s * 0.62, s * 0.62):
            cr.new_sub_path()
            cr.arc(cx + dx, cy, 1.4, 0.0, math.tau)
            cr.fill()
    cr.restore()


def draw_icon_play_pause(
    cr: cairo.Context,
    cx: float,
    cy: float,
    size: float,
    is_playing: bool,
    color: ColorRGBA = (1.0, 1.0, 1.0, 0.98),
) -> None:
    s = size * 0.5
    cr.save()
    cr.set_source_rgba(*color)
    if is_playing:
        bw = max(2.2, s * 0.32)
        bh = s * 1.15
        gap = s * 0.24
        rounded_rect(cr, cx - gap - bw, cy - bh * 0.5, bw, bh, bw * 0.45)
        cr.fill()
        rounded_rect(cr, cx + gap, cy - bh * 0.5, bw, bh, bw * 0.45)
        cr.fill()
    else:
        # Optical right-shift (+10%) for triangular centroid balance
        ox = cx + s * 0.10
        cr.move_to(ox - s * 0.48, cy - s * 0.62)
        cr.line_to(ox + s * 0.58, cy)
        cr.line_to(ox - s * 0.48, cy + s * 0.62)
        cr.close_path()
        cr.set_line_join(cairo.LINE_JOIN_ROUND)
        cr.set_line_width(2.0)
        cr.fill_preserve()
        cr.stroke()
    cr.restore()


def draw_icon_skip(
    cr: cairo.Context,
    cx: float,
    cy: float,
    size: float,
    direction: int = 1,
    color: ColorRGBA = (1.0, 1.0, 1.0, 0.92),
) -> None:
    s = size * 0.5
    d = 1.0 if direction >= 0 else -1.0
    cr.save()
    cr.set_source_rgba(*color)
    cr.move_to(cx - d * s * 0.55, cy - s * 0.52)
    cr.line_to(cx + d * s * 0.22, cy)
    cr.line_to(cx - d * s * 0.55, cy + s * 0.52)
    cr.close_path()
    cr.fill()

    bw = max(1.8, s * 0.20)
    rounded_rect(
        cr,
        (cx + d * s * 0.34) - bw * 0.5,
        cy - s * 0.50,
        bw,
        s * 1.0,
        bw * 0.45,
    )
    cr.fill()
    cr.restore()


def draw_icon_music_note(
    cr: cairo.Context,
    cx: float,
    cy: float,
    size: float,
    color: ColorRGBA = (1.0, 1.0, 1.0, 0.90),
) -> None:
    s = size * 0.5
    cr.save()
    cr.set_source_rgba(*color)
    cr.set_line_width(max(1.5, size * 0.10))
    cr.set_line_cap(cairo.LINE_CAP_ROUND)
    cr.set_line_join(cairo.LINE_JOIN_ROUND)

    cr.new_sub_path()
    cr.arc(cx - s * 0.34, cy + s * 0.42, s * 0.24, 0.0, math.tau)
    cr.fill()
    cr.new_sub_path()
    cr.arc(cx + s * 0.32, cy + s * 0.26, s * 0.24, 0.0, math.tau)
    cr.fill()

    cr.move_to(cx - s * 0.12, cy + s * 0.40)
    cr.line_to(cx - s * 0.12, cy - s * 0.48)
    cr.line_to(cx + s * 0.54, cy - s * 0.64)
    cr.line_to(cx + s * 0.54, cy + s * 0.24)
    cr.stroke()
    cr.restore()


def draw_icon_timer(
    cr: cairo.Context,
    cx: float,
    cy: float,
    size: float,
    color: ColorRGBA = (1.0, 0.78, 0.32, 0.95),
) -> None:
    s = size * 0.5
    cr.save()
    cr.set_source_rgba(*color)
    cr.set_line_width(max(1.3, size * 0.10))
    cr.set_line_cap(cairo.LINE_CAP_ROUND)

    cr.new_sub_path()
    cr.arc(cx, cy + s * 0.10, s * 0.68, 0.0, math.tau)
    cr.stroke()

    cr.move_to(cx - s * 0.24, cy - s * 0.78)
    cr.line_to(cx + s * 0.24, cy - s * 0.78)
    cr.move_to(cx, cy + s * 0.10)
    cr.line_to(cx + s * 0.30, cy - s * 0.18)
    cr.stroke()
    cr.restore()


def draw_icon_pin(
    cr: cairo.Context,
    cx: float,
    cy: float,
    size: float,
    pinned: bool,
    color: ColorRGBA = (1.0, 1.0, 1.0, 0.85),
) -> None:
    s = size * 0.5
    cr.save()
    cr.set_source_rgba(*color)
    cr.set_line_width(max(1.3, size * 0.10))
    cr.set_line_cap(cairo.LINE_CAP_ROUND)

    # Padlock icon (closed when pinned, open shackle when unpinned)
    rounded_rect(cr, cx - s * 0.52, cy - s * 0.08, s * 1.04, s * 0.82, s * 0.20)
    if pinned:
        cr.fill()
    else:
        cr.stroke()

    cr.new_sub_path()
    if pinned:
        cr.arc(cx, cy - s * 0.14, s * 0.34, math.pi, 0.0)
    else:
        cr.arc(cx + s * 0.16, cy - s * 0.22, s * 0.32, math.pi, 0.1)
    cr.stroke()
    cr.restore()


def draw_icon_shelf(
    cr: cairo.Context,
    cx: float,
    cy: float,
    size: float,
    color: ColorRGBA = (0.45, 0.82, 1.0, 0.92),
) -> None:
    s = size * 0.5
    cr.save()
    cr.set_source_rgba(*color)
    cr.set_line_width(max(1.4, size * 0.09))
    cr.set_line_cap(cairo.LINE_CAP_ROUND)
    cr.set_line_join(cairo.LINE_JOIN_ROUND)

    # Tray
    cr.move_to(cx - s * 0.72, cy + s * 0.10)
    cr.line_to(cx - s * 0.56, cy + s * 0.68)
    cr.line_to(cx + s * 0.56, cy + s * 0.68)
    cr.line_to(cx + s * 0.72, cy + s * 0.10)
    cr.stroke()

    # Downward arrow into tray
    cr.move_to(cx, cy - s * 0.68)
    cr.line_to(cx, cy + s * 0.26)
    cr.move_to(cx - s * 0.32, cy - s * 0.06)
    cr.line_to(cx, cy + s * 0.28)
    cr.line_to(cx + s * 0.32, cy - s * 0.06)
    cr.stroke()
    cr.restore()


def draw_icon_auto_hover(
    cr: cairo.Context,
    cx: float,
    cy: float,
    size: float,
    enabled: bool,
    color: ColorRGBA = (1.0, 1.0, 1.0, 0.85),
) -> None:
    """Draws a crisp hover-sensor wave / cursor-pulse icon for Hover-Auto expand."""
    s = size * 0.5
    cr.save()
    cr.set_source_rgba(*color)
    cr.set_line_width(max(1.2, size * 0.095))
    cr.set_line_cap(cairo.LINE_CAP_ROUND)

    # Center sensor dot
    cr.new_sub_path()
    cr.arc(cx, cy + s * 0.14, max(1.3, s * 0.20), 0.0, math.tau)
    cr.fill()

    # Concentric upper hover waves
    cr.new_sub_path()
    cr.arc(cx, cy + s * 0.14, s * 0.52, -math.pi * 0.82, -math.pi * 0.18)
    cr.stroke()
    cr.new_sub_path()
    cr.arc(cx, cy + s * 0.14, s * 0.84, -math.pi * 0.76, -math.pi * 0.24)
    cr.stroke()

    if not enabled:
        cr.set_source_rgba(1.0, 0.45, 0.48, color[3])
        cr.move_to(cx - s * 0.68, cy - s * 0.64)
        cr.line_to(cx + s * 0.68, cy + s * 0.64)
        cr.stroke()
    cr.restore()
