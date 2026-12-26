"""Live GNOME Wallpaper-Synced Liquid Optical Glass (#version 300 es + RGBA Translucency).

Samples and multi-pass blurs the active GNOME wallpaper mapped to the pill's live (x, y)
screen coordinates without any screen-recording portal (zero orange GNOME privacy dot),
composited with curved SDF lens refraction, chromatic dispersion, interactive cursor
specular glint, frosted silica micro-grain, and real XWayland premultiplied RGBA alpha.
"""

from __future__ import annotations

import ctypes
import os
from urllib.parse import unquote, urlparse

import cairo
import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, Gio, Gtk  # noqa: E402

# OpenGL ES 3.2 constants
GL_COLOR_BUFFER_BIT = 0x00004000
GL_TRIANGLES = 0x0004
GL_TEXTURE_2D = 0x0DE1
GL_TEXTURE0 = 0x84C0
GL_TEXTURE1 = 0x84C1
GL_RGBA = 0x1908
GL_RGBA8 = 0x8058
GL_UNSIGNED_BYTE = 0x1401
GL_LINEAR = 0x2601
GL_CLAMP_TO_EDGE = 0x812F
GL_TEXTURE_MAG_FILTER = 0x2800
GL_TEXTURE_MIN_FILTER = 0x2801
GL_TEXTURE_WRAP_S = 0x2802
GL_TEXTURE_WRAP_T = 0x2803
GL_FRAMEBUFFER = 0x8D40
GL_FRAMEBUFFER_BINDING = 0x8CA6
GL_VIEWPORT = 0x0BA2
GL_COLOR_ATTACHMENT0 = 0x8CE0
GL_VERTEX_SHADER = 0x8B31
GL_FRAGMENT_SHADER = 0x8B30
GL_COMPILE_STATUS = 0x8B81
GL_LINK_STATUS = 0x8B82
GL_ARRAY_BUFFER = 0x8892
GL_STATIC_DRAW = 0x88E4
GL_FLOAT = 0x1406
GL_BLEND = 0x0BE2
GL_ONE = 1
GL_ONE_MINUS_SRC_ALPHA = 0x0303

VERT_SRC = b"""#version 300 es
precision highp float;
layout(location = 0) in vec2 a_pos;
out vec2 v_uv;
void main() {
    v_uv = a_pos * 0.5 + 0.5;
    gl_Position = vec4(a_pos, 0.0, 1.0);
}
"""

BLUR_FRAG_SRC = b"""#version 300 es
precision highp float;
in vec2 v_uv;
uniform sampler2D u_tex;
uniform vec2 u_dir;
uniform int u_swizzle_bgra;
out vec4 fragColor;

vec4 fetchTex(vec2 uv) {
    vec4 c = texture(u_tex, clamp(uv, vec2(0.001), vec2(0.999)));
    return (u_swizzle_bgra == 1) ? c.bgra : c;
}

void main() {
    // 9-tap hardware-interpolated separable Gaussian (effective 17-tap kernel)
    const float w0 = 0.2270270270;
    const float w1 = 0.3162162162;
    const float w2 = 0.0702702703;
    vec2 off1 = u_dir * 1.3846153846;
    vec2 off2 = u_dir * 3.2307692308;

    vec4 acc = fetchTex(v_uv) * w0;
    acc += (fetchTex(v_uv + off1) + fetchTex(v_uv - off1)) * w1;
    acc += (fetchTex(v_uv + off2) + fetchTex(v_uv - off2)) * w2;
    fragColor = vec4(acc.rgb, 1.0);
}
"""

GLASS_FRAG_SRC = b"""#version 300 es
precision highp float;

uniform sampler2D u_tex_refract;
uniform sampler2D u_tex_frosted;
uniform vec2 u_canvas_size;
uniform float u_scale;
uniform vec4 u_pill_rect;    // (center_x, center_y, half_w, half_h) in logical px
uniform float u_radius;      // corner radius in logical px
uniform vec2 u_win_pos;      // window top-left (x, y) in logical screen px
uniform vec2 u_screen_size;  // monitor logical (w, h)
uniform vec3 u_mouse;        // (mx, my, hover_intensity 0..1)
uniform vec4 u_accent;       // (r, g, b, intensity 0..1)
uniform float u_glass_alpha; // base premultiplied translucency (e.g. 0.84)
uniform float u_dark_mode;   // 1.0 dark glass, 0.0 light-adaptive glass
uniform vec3 u_theme_tint;   // theme base smoked glass tint
uniform vec3 u_theme_rim;    // theme chromatic bounce rim tint
uniform vec4 u_theme_params; // (vibrance, tint_bias, frost_boost, refraction_mult)
uniform float u_hover_glow;  // 0.0 off, 1.0 Gemini-style orbiting hover comet enabled
uniform float u_time;        // monotonic seconds for smooth orbiting comet phase
uniform vec3 u_grad_a;       // pill colour gradient start RGB
uniform vec3 u_grad_b;       // pill colour gradient end RGB
uniform float u_grad_amt;    // 0.0 off, >0 optical colour gradient blend strength
uniform float u_blur_enabled;// 1.0 deep optical frost blur, 0.0 clear translucent glass

out vec4 fragColor;

float sdRoundedBox(vec2 p, vec2 b, float r) {
    float rr = min(r, min(b.x, b.y));
    vec2 q = abs(p) - b + rr;
    return min(max(q.x, q.y), 0.0) + length(max(q, 0.0)) - rr;
}

vec2 sdfNormal(vec2 p, vec2 b, float r) {
    const float eps = 0.75;
    float dx = sdRoundedBox(p + vec2(eps, 0.0), b, r) - sdRoundedBox(p - vec2(eps, 0.0), b, r);
    float dy = sdRoundedBox(p + vec2(0.0, eps), b, r) - sdRoundedBox(p - vec2(0.0, eps), b, r);
    float len = max(length(vec2(dx, dy)), 1e-4);
    return vec2(dx, dy) / len;
}

float interleavedGradientNoise(vec2 uv) {
    vec3 magic = vec3(0.06711056, 0.00583715, 52.9829189);
    return fract(magic.z * fract(dot(uv, magic.xy)));
}

vec3 boostVibrance(vec3 c, float sat) {
    float luma = dot(c, vec3(0.2126, 0.7152, 0.0722));
    return clamp(mix(vec3(luma), c, sat), 0.0, 1.0);
}

void main() {
    // Convert GL bottom-left physical pixel to GTK top-left logical pixel
    vec2 p = vec2(gl_FragCoord.x / u_scale, u_canvas_size.y - (gl_FragCoord.y / u_scale));
    vec2 rel = p - u_pill_rect.xy;
    vec2 half_ext = u_pill_rect.zw;
    float d = sdRoundedBox(rel, half_ext, u_radius);

    // Dual-layer soft drop shadow outside the pill
    float d_amb = sdRoundedBox(rel - vec2(0.0, 6.5), half_ext, u_radius);
    float d_con = sdRoundedBox(rel - vec2(0.0, 2.0), half_ext, u_radius);
    float sh_amb = exp(-max(d_amb, 0.0) * 0.105) * 0.34 * smoothstep(32.0, 0.0, max(d_amb, 0.0));
    float sh_con = exp(-max(d_con, 0.0) * 0.36) * 0.24 * smoothstep(10.0, 0.0, max(d_con, 0.0));
    float shadow_a = clamp(sh_amb + sh_con, 0.0, 0.52);

    // Gemini-style smooth rounded orbiting comet around the pill perimeter on hover
    vec4 outer_pm = vec4(0.0, 0.0, 0.0, shadow_a);
    float glow_amt = clamp(u_mouse.z * u_hover_glow, 0.0, 1.0);
    float orbit_arc = 0.0;
    vec3 orbit_col = u_theme_rim;
    if (glow_amt > 0.005) {
        vec2 norm_rel = rel / max(half_ext, vec2(1.0));
        float ang = atan(norm_rel.y, norm_rel.x);
        float phase = mod(u_time * 2.45, 6.2831853) - 3.14159265;
        float delta1 = mod(phase - ang + 6.2831853, 6.2831853);
        float delta2 = mod(phase + 3.14159265 - ang + 6.2831853, 6.2831853);

        // Smooth rounded leading-edge comet (NO hard discontinuity at delta=0!)
        float lead1 = smoothstep(0.0, 0.36, delta1);
        float tail1 = exp(-max(0.0, delta1 - 0.16) * 1.65) * smoothstep(3.8, 0.25, delta1);
        float comet1 = lead1 * tail1;
        float lead2 = smoothstep(0.0, 0.40, delta2);
        float tail2 = exp(-max(0.0, delta2 - 0.18) * 2.15) * smoothstep(2.8, 0.30, delta2);
        float comet2 = lead2 * tail2 * 0.35;
        orbit_arc = clamp(comet1 + comet2, 0.0, 1.0);

        float head_hot = exp(-pow((delta1 - 0.26) * 3.8, 2.0));
        orbit_col = mix(u_theme_rim, boostVibrance(u_accent.rgb, 1.40), 0.45);
        orbit_col = mix(orbit_col, vec3(0.98, 0.99, 1.0), 0.58 * head_hot);

        // Confine outer bloom cleanly within 19px (fits comfortably inside PILL_TOP_Y=24px)
        float d_pos = max(d, 0.0);
        float edge_beam = exp(-d_pos * 0.30) * smoothstep(14.0, 0.0, d_pos);
        float soft_bloom = exp(-d_pos * 0.16) * smoothstep(19.5, 0.0, d_pos);
        float ga = clamp((edge_beam * 0.72 + soft_bloom * 0.32) * orbit_arc * glow_amt, 0.0, 0.85);
        outer_pm = vec4(orbit_col * ga, ga) + outer_pm * (1.0 - ga);
    }

    // Sub-pixel anti-aliased pill coverage mask
    float cov = clamp(0.5 - d * u_scale, 0.0, 1.0);
    if (cov <= 0.001) {
        fragColor = outer_pm;
        return;
    }

    // Screen-space UV of the desktop wallpaper directly underneath this fragment
    vec2 screen_uv = (u_win_pos + p) / max(u_screen_size, vec2(1.0));
    vec2 center_uv = (u_win_pos + u_pill_rect.xy) / max(u_screen_size, vec2(1.0));
    // Subtle 3.2% convex optical lens magnification across the capsule body
    vec2 lens_uv = center_uv + (screen_uv - center_uv) * 0.968;
    vec2 n = sdfNormal(rel, half_ext, u_radius);

    // Curved liquid-glass meniscus bevel profile (strong Snell bend across outer 18px rim)
    float bevel = exp(d * 0.088);
    float refr_mult = max(0.15, u_theme_params.w);
    vec2 refract_offset = -n * pow(bevel, 1.45) * ((34.0 * refr_mult) / max(u_screen_size, vec2(1.0)));

    // 3-channel RGB prismatic dispersion across the refractive curved rim
    vec3 refracted;
    refracted.r = texture(u_tex_refract, clamp(lens_uv + refract_offset * 0.72, 0.002, 0.998)).r;
    refracted.g = texture(u_tex_refract, clamp(lens_uv + refract_offset * 1.00, 0.002, 0.998)).g;
    refracted.b = texture(u_tex_refract, clamp(lens_uv + refract_offset * 1.30, 0.002, 0.998)).b;

    vec3 deep_frost = texture(u_tex_frosted, clamp(lens_uv + refract_offset * 0.30, 0.002, 0.998)).rgb;

    // Blend sharp refractive meniscus edge into creamy deep-frosted interior
    vec3 wp_glass = mix(deep_frost, refracted, clamp(bevel * 0.80, 0.0, 0.90));
    wp_glass = boostVibrance(wp_glass, u_theme_params.x);

    // Luminance-adaptive smoked optical tint: when Blur=On, lower Opacity reveals more
    // creamy 17-tap Gaussian-blurred frost instead of leaking unblurred text behind
    float wp_luma = dot(wp_glass, vec3(0.2126, 0.7152, 0.0722));
    vec3 base_tint = mix(u_theme_tint * 1.35 + vec3(0.015), u_theme_tint, u_dark_mode);
    float op_norm = clamp((u_glass_alpha - 0.55) / (0.96 - 0.55), 0.0, 1.0);
    float tint_mix = clamp(
        mix(0.14, 0.62, smoothstep(0.18, 0.78, wp_luma)) + u_theme_params.y + (op_norm - 0.70) * 0.22,
        0.06,
        0.84
    );
    vec3 frosted_rgb = mix(wp_glass, base_tint, tint_mix);
    // Frosted silica pearl scatter so dark wallpapers visibly separate from backdrop
    frosted_rgb += vec3(0.030, 0.036, 0.052) * u_theme_params.z * (1.0 - smoothstep(0.12, 0.55, wp_luma));
    vec3 glass_rgb = mix(base_tint * 1.15 + vec3(0.025, 0.03, 0.045), frosted_rgb, u_blur_enabled);

    // Top-to-bottom internal volume gradient + diagonal studio crown reflection sweep
    float v_grad = clamp((rel.y / max(half_ext.y, 1.0)) * 0.5 + 0.5, 0.0, 1.0);
    float h_grad = clamp((rel.x / max(half_ext.x, 1.0)) * 0.5 + 0.5, 0.0, 1.0);
    if (u_grad_amt > 0.005) {
        float diag_t = clamp(h_grad * 0.72 + v_grad * 0.28, 0.0, 1.0);
        vec3 pill_grad = mix(u_grad_a, u_grad_b, smoothstep(0.05, 0.95, diag_t));
        glass_rgb = mix(glass_rgb, pill_grad, clamp(u_grad_amt, 0.0, 0.55));
    }
    float crown_sheen = pow(clamp(1.0 - (v_grad * 0.82 + h_grad * 0.26), 0.0, 1.0), 2.2) * 0.052;
    glass_rgb += mix(vec3(0.046, 0.054, 0.072), vec3(-0.018, -0.020, -0.026), v_grad);
    glass_rgb += vec3(0.88, 0.94, 1.0) * crown_sheen;

    // Dynamic ambient subsurface glow (album art dominant palette / OSD / Pomodoro)
    vec2 aura_origin = u_pill_rect.xy - vec2(half_ext.x * 0.42, 0.0);
    float aura_dist = length((p - aura_origin) / max(vec2(half_ext.x * 1.15, half_ext.y * 1.45), vec2(24.0)));
    float aura = exp(-aura_dist * aura_dist * 1.35) * u_accent.a;
    glass_rgb = mix(glass_rgb, boostVibrance(u_accent.rgb, 1.30), clamp(aura * 0.38, 0.0, 0.44));

    // Interactive cursor-following studio light sheen
    if (u_mouse.z > 0.005) {
        float md = length(p - u_mouse.xy);
        float sheen = exp(-(md * md) / (2.0 * 115.0 * 115.0)) * 0.11 * u_mouse.z;
        float rim_glint = exp(-(md * md) / (2.0 * 68.0 * 68.0)) * bevel * 0.26 * u_mouse.z;
        glass_rgb += vec3(0.92, 0.96, 1.0) * (sheen + rim_glint);
    }

    // Dual-ring physical glass edge:
    // 1. Crisp 1.4px anisotropic Fresnel outer specular rim (top-left key + bottom-right chromatic bounce)
    float rim_band = exp(d * 0.70);
    float key_dir = clamp(dot(n, normalize(vec2(-0.42, -0.91))), 0.0, 1.0);
    float bounce_dir = clamp(dot(n, normalize(vec2(0.55, 0.83))), 0.0, 1.0);
    vec3 spec_col = vec3(1.0, 1.0, 1.0) * (0.20 + 0.54 * pow(key_dir, 1.45));
    spec_col += mix(u_theme_rim, u_accent.rgb + 0.25, 0.45) * (0.28 * pow(bounce_dir, 1.65));
    spec_col += orbit_col * (orbit_arc * glow_amt * 0.85);
    glass_rgb += spec_col * rim_band;

    // 2. Inner bevel thickness ridge / micro-caustic ~4.0px inside the meniscus
    float inner_caustic = exp(-pow((d + 4.0) * 0.55, 2.0)) * 0.075 * (0.35 + 0.65 * key_dir);
    glass_rgb += vec3(0.88, 0.94, 1.0) * inner_caustic;

    // Frosted silica micro-grain (+/- 1.6% dither eliminates 8-bit color banding)
    float grain = (interleavedGradientNoise(gl_FragCoord.xy) - 0.5) * 0.030;
    glass_rgb = clamp(glass_rgb + grain, 0.0, 1.0);

    // Real XWayland RGBA translucency:
    // - Blur=On: keeps dense frosted optical blur (0.89..0.97) so sharp unblurred text behind never bleeds
    // - Blur=Off: direct clear RGBA window translucency driven by Opacity slider (0.48..0.96)
    float blur_a = clamp(mix(0.89, 0.97, op_norm) + bevel * 0.04 + rim_band * 0.05, 0.0, 0.975);
    float clear_a = clamp(u_glass_alpha * 0.95 + bevel * 0.05 + rim_band * 0.06, 0.45, 0.965);
    float interior_a = mix(clear_a, blur_a, u_blur_enabled);

    // Composite anti-aliased premultiplied glass over outer soft shadow + hover glow
    vec4 glass_pm = vec4(glass_rgb * interior_a, interior_a);
    fragColor = mix(outer_pm, glass_pm, cov);
}
"""


class _GLESBindings:
    """Minimal ctypes wrapper over libGLESv2.so.2 (zero PyOpenGL dependency)."""

    def __init__(self) -> None:
        lib = ctypes.CDLL("libGLESv2.so.2")
        self.lib = lib

        lib.glGetIntegerv.argtypes = [ctypes.c_uint, ctypes.POINTER(ctypes.c_int)]
        lib.glViewport.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int]
        lib.glClearColor.argtypes = [ctypes.c_float] * 4
        lib.glClear.argtypes = [ctypes.c_uint]
        lib.glEnable.argtypes = [ctypes.c_uint]
        lib.glDisable.argtypes = [ctypes.c_uint]
        lib.glBlendFunc.argtypes = [ctypes.c_uint, ctypes.c_uint]

        lib.glCreateShader.argtypes = [ctypes.c_uint]
        lib.glCreateShader.restype = ctypes.c_uint
        lib.glShaderSource.argtypes = [
            ctypes.c_uint,
            ctypes.c_int,
            ctypes.POINTER(ctypes.c_char_p),
            ctypes.POINTER(ctypes.c_int),
        ]
        lib.glCompileShader.argtypes = [ctypes.c_uint]
        lib.glGetShaderiv.argtypes = [
            ctypes.c_uint,
            ctypes.c_uint,
            ctypes.POINTER(ctypes.c_int),
        ]
        lib.glGetShaderInfoLog.argtypes = [
            ctypes.c_uint,
            ctypes.c_int,
            ctypes.POINTER(ctypes.c_int),
            ctypes.c_char_p,
        ]
        lib.glDeleteShader.argtypes = [ctypes.c_uint]

        lib.glCreateProgram.argtypes = []
        lib.glCreateProgram.restype = ctypes.c_uint
        lib.glAttachShader.argtypes = [ctypes.c_uint, ctypes.c_uint]
        lib.glLinkProgram.argtypes = [ctypes.c_uint]
        lib.glGetProgramiv.argtypes = [
            ctypes.c_uint,
            ctypes.c_uint,
            ctypes.POINTER(ctypes.c_int),
        ]
        lib.glGetProgramInfoLog.argtypes = [
            ctypes.c_uint,
            ctypes.c_int,
            ctypes.POINTER(ctypes.c_int),
            ctypes.c_char_p,
        ]
        lib.glUseProgram.argtypes = [ctypes.c_uint]
        lib.glDeleteProgram.argtypes = [ctypes.c_uint]

        lib.glGetUniformLocation.argtypes = [ctypes.c_uint, ctypes.c_char_p]
        lib.glGetUniformLocation.restype = ctypes.c_int
        lib.glUniform1i.argtypes = [ctypes.c_int, ctypes.c_int]
        lib.glUniform1f.argtypes = [ctypes.c_int, ctypes.c_float]
        lib.glUniform2f.argtypes = [ctypes.c_int, ctypes.c_float, ctypes.c_float]
        lib.glUniform3f.argtypes = [
            ctypes.c_int,
            ctypes.c_float,
            ctypes.c_float,
            ctypes.c_float,
        ]
        lib.glUniform4f.argtypes = [
            ctypes.c_int,
            ctypes.c_float,
            ctypes.c_float,
            ctypes.c_float,
            ctypes.c_float,
        ]

        lib.glGenVertexArrays.argtypes = [ctypes.c_int, ctypes.POINTER(ctypes.c_uint)]
        lib.glBindVertexArray.argtypes = [ctypes.c_uint]
        lib.glDeleteVertexArrays.argtypes = [ctypes.c_int, ctypes.POINTER(ctypes.c_uint)]
        lib.glGenBuffers.argtypes = [ctypes.c_int, ctypes.POINTER(ctypes.c_uint)]
        lib.glBindBuffer.argtypes = [ctypes.c_uint, ctypes.c_uint]
        lib.glBufferData.argtypes = [
            ctypes.c_uint,
            ctypes.c_ssize_t,
            ctypes.c_void_p,
            ctypes.c_uint,
        ]
        lib.glDeleteBuffers.argtypes = [ctypes.c_int, ctypes.POINTER(ctypes.c_uint)]
        lib.glEnableVertexAttribArray.argtypes = [ctypes.c_uint]
        lib.glVertexAttribPointer.argtypes = [
            ctypes.c_uint,
            ctypes.c_int,
            ctypes.c_uint,
            ctypes.c_ubyte,
            ctypes.c_int,
            ctypes.c_void_p,
        ]
        lib.glDrawArrays.argtypes = [ctypes.c_uint, ctypes.c_int, ctypes.c_int]

        lib.glGenTextures.argtypes = [ctypes.c_int, ctypes.POINTER(ctypes.c_uint)]
        lib.glDeleteTextures.argtypes = [ctypes.c_int, ctypes.POINTER(ctypes.c_uint)]
        lib.glActiveTexture.argtypes = [ctypes.c_uint]
        lib.glBindTexture.argtypes = [ctypes.c_uint, ctypes.c_uint]
        lib.glTexParameteri.argtypes = [ctypes.c_uint, ctypes.c_uint, ctypes.c_int]
        lib.glTexImage2D.argtypes = [
            ctypes.c_uint,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_uint,
            ctypes.c_uint,
            ctypes.c_void_p,
        ]

        lib.glGenFramebuffers.argtypes = [ctypes.c_int, ctypes.POINTER(ctypes.c_uint)]
        lib.glDeleteFramebuffers.argtypes = [ctypes.c_int, ctypes.POINTER(ctypes.c_uint)]
        lib.glBindFramebuffer.argtypes = [ctypes.c_uint, ctypes.c_uint]
        lib.glFramebufferTexture2D.argtypes = [
            ctypes.c_uint,
            ctypes.c_uint,
            ctypes.c_uint,
            ctypes.c_uint,
            ctypes.c_int,
        ]

    def compile_program(self, vert_src: bytes, frag_src: bytes) -> int:
        vs = self._compile_shader(GL_VERTEX_SHADER, vert_src)
        fs = self._compile_shader(GL_FRAGMENT_SHADER, frag_src)
        prog = int(self.lib.glCreateProgram())
        self.lib.glAttachShader(prog, vs)
        self.lib.glAttachShader(prog, fs)
        self.lib.glLinkProgram(prog)
        ok = ctypes.c_int(0)
        self.lib.glGetProgramiv(prog, GL_LINK_STATUS, ctypes.byref(ok))
        self.lib.glDeleteShader(vs)
        self.lib.glDeleteShader(fs)
        if not ok.value:
            buf = ctypes.create_string_buffer(1024)
            self.lib.glGetProgramInfoLog(prog, 1024, None, buf)
            self.lib.glDeleteProgram(prog)
            raise RuntimeError(f"GL link failed: {buf.value.decode(errors='replace')}")
        return prog

    def _compile_shader(self, stype: int, src: bytes) -> int:
        sh = int(self.lib.glCreateShader(stype))
        ptr = ctypes.c_char_p(src)
        length = ctypes.c_int(len(src))
        self.lib.glShaderSource(sh, 1, ctypes.byref(ptr), ctypes.byref(length))
        self.lib.glCompileShader(sh)
        ok = ctypes.c_int(0)
        self.lib.glGetShaderiv(sh, GL_COMPILE_STATUS, ctypes.byref(ok))
        if not ok.value:
            buf = ctypes.create_string_buffer(1024)
            self.lib.glGetShaderInfoLog(sh, 1024, None, buf)
            self.lib.glDeleteShader(sh)
            raise RuntimeError(f"GL shader error: {buf.value.decode(errors='replace')}")
        return sh


class WallpaperMonitor:
    """Watches GNOME background GSettings and produces screen-mapped Cairo buffers."""

    TEX_W = 512
    TEX_H = 288

    def __init__(self, on_change=None) -> None:
        self._on_change = on_change
        self._bg_settings: Gio.Settings | None = None
        self._iface_settings: Gio.Settings | None = None
        self.dark_mode: bool = True
        self.wallpaper_path: str = ""
        self.picture_options: str = "zoom"
        self.primary_color: tuple[float, float, float] = (0.10, 0.12, 0.18)

        try:
            self._bg_settings = Gio.Settings.new("org.gnome.desktop.background")
            self._iface_settings = Gio.Settings.new("org.gnome.desktop.interface")
            for key in (
                "picture-uri",
                "picture-uri-dark",
                "picture-options",
                "primary-color",
            ):
                self._bg_settings.connect(f"changed::{key}", self._handle_changed)
            self._iface_settings.connect("changed::color-scheme", self._handle_changed)
        except Exception:
            pass
        self._refresh_metadata()

    def _handle_changed(self, *_args) -> None:
        self._refresh_metadata()
        if self._on_change:
            self._on_change()

    @staticmethod
    def _uri_to_path(uri: str) -> str:
        if not uri:
            return ""
        uri = uri.strip().strip("'\"")
        if uri.startswith("file://"):
            parsed = urlparse(uri)
            return unquote(parsed.path)
        return os.path.expanduser(uri)

    @staticmethod
    def _parse_color(hex_str: str) -> tuple[float, float, float]:
        rgba = Gdk.RGBA()
        if hex_str and rgba.parse(hex_str):
            return (float(rgba.red), float(rgba.green), float(rgba.blue))
        return (0.10, 0.12, 0.18)

    @staticmethod
    def _resolve_wallpaper_image(path: str) -> str:
        if not path or not path.lower().endswith(".xml") or not os.path.isfile(path):
            return path
        try:
            import xml.etree.ElementTree as ET

            root = ET.parse(path).getroot()
            for tag in ("file", "from"):
                for elem in root.iter(tag):
                    cand = (elem.text or "").strip()
                    if cand and os.path.isfile(cand):
                        return cand
        except Exception:
            pass
        return path

    def _refresh_metadata(self) -> None:
        if self._iface_settings is not None:
            scheme = self._iface_settings.get_string("color-scheme")
            self.dark_mode = scheme == "prefer-dark"
        if self._bg_settings is not None:
            key = "picture-uri-dark" if self.dark_mode else "picture-uri"
            uri = self._bg_settings.get_string(key) or self._bg_settings.get_string(
                "picture-uri"
            )
            self.wallpaper_path = self._resolve_wallpaper_image(self._uri_to_path(uri))
            self.picture_options = (
                self._bg_settings.get_string("picture-options") or "zoom"
            )
            self.primary_color = self._parse_color(
                self._bg_settings.get_string("primary-color")
            )

    def render_screen_mapped_bgra(
        self, screen_w: int = 1536, screen_h: int = 864
    ) -> tuple[bytes, int, int]:
        """Renders active wallpaper (including .jxl) into a 512x288 BGRA buffer with disk cache."""
        screen_w = max(1, int(screen_w))
        screen_h = max(1, int(screen_h))
        tw, th = self.TEX_W, self.TEX_H
        expected_len = tw * th * 4

        # Fast path: check ~/.cache/dynamic-pill raw buffer cache (~1ms load vs ~700ms 4K JXL decode)
        cache_file = ""
        if self.wallpaper_path and os.path.isfile(self.wallpaper_path):
            try:
                import hashlib

                st = os.stat(self.wallpaper_path)
                sig = f"{self.wallpaper_path}|{st.st_mtime_ns}|{st.st_size}|{self.picture_options}|{screen_w}x{screen_h}|{tw}x{th}"
                digest = hashlib.sha256(sig.encode("utf-8")).hexdigest()[:20]
                xdg_cache = os.environ.get("XDG_CACHE_HOME") or os.path.expanduser(
                    "~/.cache"
                )
                cache_dir = os.path.join(xdg_cache, "dynamic-pill")
                cache_file = os.path.join(cache_dir, f"wpv3_{digest}.bgra")
                if os.path.isfile(cache_file):
                    with open(cache_file, "rb") as fh:
                        cached = fh.read(expected_len + 1)
                    if len(cached) == expected_len:
                        return cached, tw, th
            except OSError:
                cache_file = ""

        surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, tw, th)
        cr = cairo.Context(surf)

        # Solid primary-color or subtle gradient fallback backdrop
        r, g, b = self.primary_color
        grad = cairo.LinearGradient(0, 0, tw, th)
        grad.add_color_stop_rgb(0.0, r, g, b)
        grad.add_color_stop_rgb(1.0, max(0.03, r * 0.65), max(0.04, g * 0.7), min(1.0, b * 1.15 + 0.05))
        cr.set_source(grad)
        cr.paint()

        if (
            self.picture_options != "none"
            and self.wallpaper_path
            and os.path.isfile(self.wallpaper_path)
        ):
            try:
                from gi.repository import GdkPixbuf

                # Decode directly near target resolution (~120ms for 4K .jxl vs 4.5s full 4K Cairo)
                decode_w = max(tw, min(1280, tw * 2))
                decode_h = max(th, min(720, th * 2))
                pb = GdkPixbuf.Pixbuf.new_from_file_at_scale(
                    self.wallpaper_path, decode_w, decode_h, True
                )
                if pb is not None:
                    iw = max(1, pb.get_width())
                    ih = max(1, pb.get_height())
                    raw_surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, iw, ih)
                    raw_cr = cairo.Context(raw_surf)
                    Gdk.cairo_set_source_pixbuf(raw_cr, pb, 0, 0)
                    raw_cr.paint()
                    raw_surf.flush()

                    opt = self.picture_options
                    extend_mode = cairo.EXTEND_PAD
                    if opt == "stretched":
                        sx, sy = tw / iw, th / ih
                        ox, oy = 0.0, 0.0
                    elif opt == "scaled":
                        scale_screen = min(screen_w / iw, screen_h / ih)
                        dw = iw * scale_screen * (tw / max(1, screen_w))
                        dh = ih * scale_screen * (th / max(1, screen_h))
                        sx, sy = dw / iw, dh / ih
                        ox, oy = (tw - dw) * 0.5, (th - dh) * 0.5
                    elif opt in ("centered", "wallpaper"):
                        _fmt, orig_w, orig_h = GdkPixbuf.Pixbuf.get_file_info(
                            self.wallpaper_path
                        )
                        nat_w = orig_w if orig_w > 0 else iw
                        nat_h = orig_h if orig_h > 0 else ih
                        dw = max(1.0, nat_w * (tw / max(1, screen_w)))
                        dh = max(1.0, nat_h * (th / max(1, screen_h)))
                        sx, sy = dw / iw, dh / ih
                        if opt == "wallpaper":
                            ox, oy = 0.0, 0.0
                            extend_mode = cairo.EXTEND_REPEAT
                        else:
                            ox, oy = (tw - dw) * 0.5, (th - dh) * 0.5
                    else:
                        scale_screen = max(screen_w / iw, screen_h / ih)
                        dw = iw * scale_screen * (tw / max(1, screen_w))
                        dh = ih * scale_screen * (th / max(1, screen_h))
                        sx, sy = dw / iw, dh / ih
                        ox, oy = (tw - dw) * 0.5, (th - dh) * 0.5

                    cr.save()
                    cr.translate(ox, oy)
                    cr.scale(sx, sy)
                    pat = cairo.SurfacePattern(raw_surf)
                    pat.set_filter(cairo.FILTER_BILINEAR)
                    pat.set_extend(extend_mode)
                    cr.set_source(pat)
                    cr.paint()
                    cr.restore()
            except Exception:
                pass

        surf.flush()
        raw = bytes(surf.get_data())
        if cache_file and len(raw) == expected_len:
            try:
                os.makedirs(os.path.dirname(cache_file), exist_ok=True)
                # Keep cache tidy (max 4 recent wallpaper buffers)
                cdir = os.path.dirname(cache_file)
                old_files = sorted(
                    (
                        os.path.join(cdir, fn)
                        for fn in os.listdir(cdir)
                        if fn.startswith(("wp_", "wpv2_", "wpv3_")) and fn.endswith(".bgra")
                    ),
                    key=lambda p: os.path.getmtime(p),
                )
                for stale in old_files[:-3]:
                    try:
                        os.unlink(stale)
                    except OSError:
                        pass
                tmp_c = f"{cache_file}.{os.getpid()}.tmp"
                with open(tmp_c, "wb") as fh:
                    fh.write(raw)
                os.replace(tmp_c, cache_file)
            except OSError:
                pass
        return raw, tw, th


class OpticalGlassGLArea(Gtk.GLArea):
    """60fps GPU #version 300 es Liquid Optical Glass renderer."""

    def __init__(self, wallpaper_monitor: WallpaperMonitor) -> None:
        super().__init__()
        self.set_has_depth_buffer(False)
        self.set_has_stencil_buffer(False)
        self.set_auto_render(False)

        self.wp = wallpaper_monitor
        self._gl: _GLESBindings | None = None
        self.gl_ready: bool = False

        # Uniform state updated by PillWindow on every animation frame
        self.canvas_w: float = 540.0
        self.canvas_h: float = 400.0
        self.pill_cx: float = 270.0
        self.pill_cy: float = 24.0
        self.pill_w: float = 216.0
        self.pill_h: float = 38.0
        self.pill_radius: float = 19.0
        self.win_x: float = 498.0
        self.win_y: float = 36.0
        self.screen_w: float = 1536.0
        self.screen_h: float = 864.0
        self.mouse_x: float = 270.0
        self.mouse_y: float = 24.0
        self.hover_amt: float = 0.0
        self.accent_rgba: tuple[float, float, float, float] = (0.38, 0.68, 1.0, 0.25)
        self.glass_alpha: float = 0.84
        self.theme_tint: tuple[float, float, float] = (0.048, 0.056, 0.088)
        self.theme_rim: tuple[float, float, float] = (0.45, 0.78, 1.0)
        self.theme_params: tuple[float, float, float, float] = (1.48, 0.0, 1.0, 1.0)
        self.hover_glow_enabled: bool = True
        self.anim_time: float = 0.0
        self.grad_a: tuple[float, float, float] = (0.24, 0.58, 0.98)
        self.grad_b: tuple[float, float, float] = (0.54, 0.34, 0.96)
        self.grad_amt: float = 0.0
        self.blur_enabled: bool = True

        self._wallpaper_dirty: bool = True
        self._built_screen_size: tuple[int, int] = (0, 0)
        self._prog_blur: int = 0
        self._prog_glass: int = 0
        self._vao: int = 0
        self._vbo: int = 0
        self._tex_raw: int = 0
        self._tex_ping_hi: int = 0
        self._tex_refract: int = 0
        self._tex_ping_lo: int = 0
        self._tex_frosted: int = 0
        self._fbo_ping_hi: int = 0
        self._fbo_refract: int = 0
        self._fbo_ping_lo: int = 0
        self._fbo_frosted: int = 0
        self._uniforms_blur: dict[str, int] = {}
        self._uniforms_glass: dict[str, int] = {}

        self.connect("realize", self._on_realize)
        self.connect("unrealize", self._on_unrealize)
        self.connect("render", self._on_render)

    def mark_wallpaper_dirty(self) -> None:
        self._wallpaper_dirty = True
        self.queue_render()

    def _create_tex_and_fbo(self, w: int, h: int) -> tuple[int, int]:
        assert self._gl is not None
        lib = self._gl.lib
        tex = ctypes.c_uint(0)
        lib.glGenTextures(1, ctypes.byref(tex))
        lib.glBindTexture(GL_TEXTURE_2D, tex.value)
        lib.glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, GL_LINEAR)
        lib.glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MAG_FILTER, GL_LINEAR)
        lib.glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_S, GL_CLAMP_TO_EDGE)
        lib.glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_T, GL_CLAMP_TO_EDGE)
        lib.glTexImage2D(
            GL_TEXTURE_2D, 0, GL_RGBA8, w, h, 0, GL_RGBA, GL_UNSIGNED_BYTE, None
        )

        fbo = ctypes.c_uint(0)
        lib.glGenFramebuffers(1, ctypes.byref(fbo))
        lib.glBindFramebuffer(GL_FRAMEBUFFER, fbo.value)
        lib.glFramebufferTexture2D(
            GL_FRAMEBUFFER, GL_COLOR_ATTACHMENT0, GL_TEXTURE_2D, tex.value, 0
        )
        return int(tex.value), int(fbo.value)

    def _on_realize(self, area: Gtk.GLArea) -> None:
        area.make_current()
        if area.get_error() is not None:
            self.gl_ready = False
            return

        try:
            self._gl = _GLESBindings()
            lib = self._gl.lib

            # Save GTK's currently bound FBO
            prev_fbo = ctypes.c_int(0)
            lib.glGetIntegerv(GL_FRAMEBUFFER_BINDING, ctypes.byref(prev_fbo))

            self._prog_blur = self._gl.compile_program(VERT_SRC, BLUR_FRAG_SRC)
            self._prog_glass = self._gl.compile_program(VERT_SRC, GLASS_FRAG_SRC)

            for name in ("u_tex", "u_dir", "u_swizzle_bgra"):
                self._uniforms_blur[name] = lib.glGetUniformLocation(
                    self._prog_blur, name.encode("ascii")
                )
            for name in (
                "u_tex_refract",
                "u_tex_frosted",
                "u_canvas_size",
                "u_scale",
                "u_pill_rect",
                "u_radius",
                "u_win_pos",
                "u_screen_size",
                "u_mouse",
                "u_accent",
                "u_glass_alpha",
                "u_dark_mode",
                "u_theme_tint",
                "u_theme_rim",
                "u_theme_params",
                "u_hover_glow",
                "u_time",
                "u_grad_a",
                "u_grad_b",
                "u_grad_amt",
                "u_blur_enabled",
            ):
                self._uniforms_glass[name] = lib.glGetUniformLocation(
                    self._prog_glass, name.encode("ascii")
                )

            # Fullscreen triangle-pair VAO
            verts = (ctypes.c_float * 12)(
                -1.0, -1.0,
                 1.0, -1.0,
                -1.0,  1.0,
                -1.0,  1.0,
                 1.0, -1.0,
                 1.0,  1.0,
            )
            vao = ctypes.c_uint(0)
            vbo = ctypes.c_uint(0)
            lib.glGenVertexArrays(1, ctypes.byref(vao))
            lib.glGenBuffers(1, ctypes.byref(vbo))
            self._vao = int(vao.value)
            self._vbo = int(vbo.value)

            lib.glBindVertexArray(self._vao)
            lib.glBindBuffer(GL_ARRAY_BUFFER, self._vbo)
            lib.glBufferData(
                GL_ARRAY_BUFFER, ctypes.sizeof(verts), verts, GL_STATIC_DRAW
            )
            lib.glEnableVertexAttribArray(0)
            lib.glVertexAttribPointer(0, 2, GL_FLOAT, 0, 8, ctypes.c_void_p(0))

            # Raw wallpaper texture + 2-tier Gaussian FBO pyramid (512x288 & 256x144)
            raw_tex = ctypes.c_uint(0)
            lib.glGenTextures(1, ctypes.byref(raw_tex))
            self._tex_raw = int(raw_tex.value)
            lib.glBindTexture(GL_TEXTURE_2D, self._tex_raw)
            lib.glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, GL_LINEAR)
            lib.glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MAG_FILTER, GL_LINEAR)
            lib.glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_S, GL_CLAMP_TO_EDGE)
            lib.glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_T, GL_CLAMP_TO_EDGE)

            w_hi, h_hi = WallpaperMonitor.TEX_W, WallpaperMonitor.TEX_H
            w_lo, h_lo = w_hi // 2, h_hi // 2
            self._tex_ping_hi, self._fbo_ping_hi = self._create_tex_and_fbo(w_hi, h_hi)
            self._tex_refract, self._fbo_refract = self._create_tex_and_fbo(w_hi, h_hi)
            self._tex_ping_lo, self._fbo_ping_lo = self._create_tex_and_fbo(w_lo, h_lo)
            self._tex_frosted, self._fbo_frosted = self._create_tex_and_fbo(w_lo, h_lo)

            lib.glBindFramebuffer(GL_FRAMEBUFFER, prev_fbo.value)
            self._wallpaper_dirty = True
            self.gl_ready = True
        except Exception:
            self.gl_ready = False

    def _on_unrealize(self, area: Gtk.GLArea) -> None:
        if not self.gl_ready or self._gl is None:
            return
        area.make_current()
        lib = self._gl.lib
        for fbo_id in (
            self._fbo_ping_hi,
            self._fbo_refract,
            self._fbo_ping_lo,
            self._fbo_frosted,
        ):
            if fbo_id:
                c = ctypes.c_uint(fbo_id)
                lib.glDeleteFramebuffers(1, ctypes.byref(c))
        for tex_id in (
            self._tex_raw,
            self._tex_ping_hi,
            self._tex_refract,
            self._tex_ping_lo,
            self._tex_frosted,
        ):
            if tex_id:
                c = ctypes.c_uint(tex_id)
                lib.glDeleteTextures(1, ctypes.byref(c))
        if self._vbo:
            c = ctypes.c_uint(self._vbo)
            lib.glDeleteBuffers(1, ctypes.byref(c))
        if self._vao:
            c = ctypes.c_uint(self._vao)
            lib.glDeleteVertexArrays(1, ctypes.byref(c))
        for prog in (self._prog_blur, self._prog_glass):
            if prog:
                lib.glDeleteProgram(prog)
        self.gl_ready = False

    def _rebuild_wallpaper_blur_pyramid(self) -> None:
        """Uploads wallpaper and runs multi-pass separable Gaussian FBO pyramid (<0.4ms)."""
        if not self.gl_ready or self._gl is None:
            return
        lib = self._gl.lib

        prev_fbo = ctypes.c_int(0)
        prev_vp = (ctypes.c_int * 4)()
        lib.glGetIntegerv(GL_FRAMEBUFFER_BINDING, ctypes.byref(prev_fbo))
        lib.glGetIntegerv(GL_VIEWPORT, prev_vp)

        target_sw = max(1, int(self.screen_w))
        target_sh = max(1, int(self.screen_h))
        bgra, w_hi, h_hi = self.wp.render_screen_mapped_bgra(target_sw, target_sh)
        self._built_screen_size = (target_sw, target_sh)
        w_lo, h_lo = w_hi // 2, h_hi // 2

        lib.glActiveTexture(GL_TEXTURE0)
        lib.glBindTexture(GL_TEXTURE_2D, self._tex_raw)
        lib.glTexImage2D(
            GL_TEXTURE_2D,
            0,
            GL_RGBA8,
            w_hi,
            h_hi,
            0,
            GL_RGBA,
            GL_UNSIGNED_BYTE,
            ctypes.cast(ctypes.c_char_p(bgra), ctypes.c_void_p),
        )

        lib.glDisable(GL_BLEND)
        lib.glUseProgram(self._prog_blur)
        lib.glBindVertexArray(self._vao)
        lib.glUniform1i(self._uniforms_blur["u_tex"], 0)

        def blur_pass(src_tex: int, dst_fbo: int, vw: int, vh: int, dx: float, dy: float, swiz: int) -> None:
            lib.glBindFramebuffer(GL_FRAMEBUFFER, dst_fbo)
            lib.glViewport(0, 0, vw, vh)
            lib.glActiveTexture(GL_TEXTURE0)
            lib.glBindTexture(GL_TEXTURE_2D, src_tex)
            lib.glUniform2f(self._uniforms_blur["u_dir"], dx, dy)
            lib.glUniform1i(self._uniforms_blur["u_swizzle_bgra"], swiz)
            lib.glDrawArrays(GL_TRIANGLES, 0, 6)

        # Tier 1: Medium optical blur (512x288, 2 H+V cycles) for curved bevel refraction
        blur_pass(self._tex_raw, self._fbo_ping_hi, w_hi, h_hi, 1.0 / w_hi, 0.0, 1)
        blur_pass(self._tex_ping_hi, self._fbo_refract, w_hi, h_hi, 0.0, 1.0 / h_hi, 0)
        blur_pass(self._tex_refract, self._fbo_ping_hi, w_hi, h_hi, 1.25 / w_hi, 0.0, 0)
        blur_pass(self._tex_ping_hi, self._fbo_refract, w_hi, h_hi, 0.0, 1.25 / h_hi, 0)

        # Tier 2: Deep creamy frosted blur (256x144, 4 H+V cycles -> ~68px effective screen sigma)
        blur_pass(self._tex_refract, self._fbo_ping_lo, w_lo, h_lo, 1.0 / w_lo, 0.0, 0)
        blur_pass(self._tex_ping_lo, self._fbo_frosted, w_lo, h_lo, 0.0, 1.0 / h_lo, 0)
        for radius_mul in (1.35, 1.75, 2.15):
            blur_pass(
                self._tex_frosted,
                self._fbo_ping_lo,
                w_lo,
                h_lo,
                radius_mul / w_lo,
                0.0,
                0,
            )
            blur_pass(
                self._tex_ping_lo,
                self._fbo_frosted,
                w_lo,
                h_lo,
                0.0,
                radius_mul / h_lo,
                0,
            )

        # Restore GTK's GLArea framebuffer & viewport
        lib.glBindFramebuffer(GL_FRAMEBUFFER, prev_fbo.value)
        lib.glViewport(prev_vp[0], prev_vp[1], prev_vp[2], prev_vp[3])
        self._wallpaper_dirty = False

    def _on_render(self, area: Gtk.GLArea, _ctx) -> bool:
        if not self.gl_ready or self._gl is None:
            return False
        lib = self._gl.lib

        if self._wallpaper_dirty or (
            max(1, int(self.screen_w)),
            max(1, int(self.screen_h)),
        ) != self._built_screen_size:
            self._rebuild_wallpaper_blur_pyramid()

        scale = float(max(1, area.get_scale_factor()))
        alloc_w = max(1, area.get_width())
        alloc_h = max(1, area.get_height())
        phys_w = int(round(alloc_w * scale))
        phys_h = int(round(alloc_h * scale))

        lib.glViewport(0, 0, phys_w, phys_h)
        lib.glClearColor(0.0, 0.0, 0.0, 0.0)
        lib.glClear(GL_COLOR_BUFFER_BIT)
        lib.glDisable(GL_BLEND)

        lib.glUseProgram(self._prog_glass)
        lib.glBindVertexArray(self._vao)

        lib.glActiveTexture(GL_TEXTURE0)
        lib.glBindTexture(GL_TEXTURE_2D, self._tex_refract)
        lib.glUniform1i(self._uniforms_glass["u_tex_refract"], 0)

        lib.glActiveTexture(GL_TEXTURE1)
        lib.glBindTexture(GL_TEXTURE_2D, self._tex_frosted)
        lib.glUniform1i(self._uniforms_glass["u_tex_frosted"], 1)

        u = self._uniforms_glass
        lib.glUniform2f(u["u_canvas_size"], float(alloc_w), float(alloc_h))
        lib.glUniform1f(u["u_scale"], scale)
        lib.glUniform4f(
            u["u_pill_rect"],
            float(self.pill_cx),
            float(self.pill_cy),
            float(self.pill_w * 0.5),
            float(self.pill_h * 0.5),
        )
        lib.glUniform1f(u["u_radius"], float(self.pill_radius))
        lib.glUniform2f(u["u_win_pos"], float(self.win_x), float(self.win_y))
        lib.glUniform2f(
            u["u_screen_size"], float(self.screen_w), float(self.screen_h)
        )
        lib.glUniform3f(
            u["u_mouse"],
            float(self.mouse_x),
            float(self.mouse_y),
            float(self.hover_amt),
        )
        ar, ag, ab, aa = self.accent_rgba
        lib.glUniform4f(u["u_accent"], float(ar), float(ag), float(ab), float(aa))
        lib.glUniform1f(u["u_glass_alpha"], float(self.glass_alpha))
        lib.glUniform1f(u["u_dark_mode"], 1.0 if self.wp.dark_mode else 0.0)
        tr, tg, tb = self.theme_tint
        lib.glUniform3f(u["u_theme_tint"], float(tr), float(tg), float(tb))
        rr, rg, rb = self.theme_rim
        lib.glUniform3f(u["u_theme_rim"], float(rr), float(rg), float(rb))
        p0, p1, p2, p3 = self.theme_params
        lib.glUniform4f(u["u_theme_params"], float(p0), float(p1), float(p2), float(p3))
        lib.glUniform1f(u["u_hover_glow"], 1.0 if self.hover_glow_enabled else 0.0)
        lib.glUniform1f(u["u_time"], float(self.anim_time))
        ga0, ga1, ga2 = self.grad_a
        gb0, gb1, gb2 = self.grad_b
        lib.glUniform3f(u["u_grad_a"], float(ga0), float(ga1), float(ga2))
        lib.glUniform3f(u["u_grad_b"], float(gb0), float(gb1), float(gb2))
        lib.glUniform1f(u["u_grad_amt"], float(self.grad_amt))
        lib.glUniform1f(u["u_blur_enabled"], 1.0 if self.blur_enabled else 0.0)

        lib.glDrawArrays(GL_TRIANGLES, 0, 6)
        return True
