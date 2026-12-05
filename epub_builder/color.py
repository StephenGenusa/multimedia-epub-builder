"""Colour maths for palettes: sRGB <-> OKLCH, WCAG contrast, and palette derivation.

OKLCH (lightness, chroma, hue) is perceptually uniform: equal steps look equal, and
changing lightness does not shift the apparent hue. Palettes are built there and
written out as sRGB hex, the one colour space every screen and reader agrees on.
"""

from __future__ import annotations

import math
import re

ROLES = ("bg", "surface", "fg", "muted", "border", "accent", "accent2", "on_accent")
HARMONIES = {"mono": 0.0, "analogous": 35.0, "triadic": 120.0, "split": 150.0, "complementary": 180.0}
_HEX_RE = re.compile(r"^#?([0-9a-fA-F]{6})$")


def _hex_to_rgb(hex_color: str) -> tuple[float, float, float]:
    m = _HEX_RE.match(hex_color.strip())
    if not m:
        raise ValueError(f"Not a #rrggbb colour: {hex_color!r}")
    v = m.group(1)
    return tuple(int(v[i : i + 2], 16) / 255 for i in (0, 2, 4))  # type: ignore[return-value]


def _to_linear(c: float) -> float:
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def _to_gamma(c: float) -> float:
    return 12.92 * c if c <= 0.0031308 else 1.055 * (c ** (1 / 2.4)) - 0.055


def hex_to_oklch(hex_color: str) -> tuple[float, float, float]:
    """Convert #rrggbb to (lightness 0-1, chroma, hue in degrees)."""
    r, g, b = (_to_linear(c) for c in _hex_to_rgb(hex_color))
    l_ = math.cbrt(0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b)
    m_ = math.cbrt(0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b)
    s_ = math.cbrt(0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b)
    lightness = 0.2104542553 * l_ + 0.7936177850 * m_ - 0.0040720468 * s_
    a = 1.9779984951 * l_ - 2.4285922050 * m_ + 0.4505937099 * s_
    bb = 0.0259040371 * l_ + 0.7827717662 * m_ - 0.8086757660 * s_
    return lightness, math.hypot(a, bb), math.degrees(math.atan2(bb, a)) % 360


def _oklch_to_linear_rgb(lightness: float, chroma: float, hue: float) -> tuple[float, float, float]:
    a = chroma * math.cos(math.radians(hue))
    b = chroma * math.sin(math.radians(hue))
    l_ = (lightness + 0.3963377774 * a + 0.2158037573 * b) ** 3
    m_ = (lightness - 0.1055613458 * a - 0.0638541728 * b) ** 3
    s_ = (lightness - 0.0894841775 * a - 1.2914855480 * b) ** 3
    return (
        4.0767416621 * l_ - 3.3077115913 * m_ + 0.2309699292 * s_,
        -1.2684380046 * l_ + 2.6097574011 * m_ - 0.3413193965 * s_,
        -0.0041960863 * l_ - 0.7034186147 * m_ + 1.7076147010 * s_,
    )


def _in_gamut(rgb: tuple[float, float, float]) -> bool:
    return all(-1e-4 <= c <= 1 + 1e-4 for c in rgb)


def oklch_to_hex(lightness: float, chroma: float, hue: float) -> str:
    """Convert OKLCH to #rrggbb, reducing chroma (never hue or lightness) to fit sRGB."""
    lightness = min(max(lightness, 0.0), 1.0)
    rgb = _oklch_to_linear_rgb(lightness, chroma, hue)
    if not _in_gamut(rgb):
        lo, hi = 0.0, chroma
        for _ in range(24):
            mid = (lo + hi) / 2
            if _in_gamut(_oklch_to_linear_rgb(lightness, mid, hue)):
                lo = mid
            else:
                hi = mid
        rgb = _oklch_to_linear_rgb(lightness, lo, hue)
    return "#" + "".join(f"{round(min(max(_to_gamma(min(max(c, 0.0), 1.0)), 0.0), 1.0) * 255):02x}" for c in rgb)


def _luminance(hex_color: str) -> float:
    r, g, b = (_to_linear(c) for c in _hex_to_rgb(hex_color))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast_ratio(a: str, b: str) -> float:
    """WCAG 2 contrast ratio between two colours (1 to 21)."""
    la, lb = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def ensure_contrast(color: str, against: str, ratio: float) -> str:
    """Return `color`, shifted in lightness just far enough to reach `ratio` against `against`."""
    if contrast_ratio(color, against) >= ratio:
        return color
    lightness, chroma, hue = hex_to_oklch(color)
    step = -0.01 if _luminance(against) > 0.18 else 0.01  # darken on light, lighten on dark
    candidate = color
    for _ in range(100):
        lightness += step
        if not 0.0 <= lightness <= 1.0:
            break
        candidate = oklch_to_hex(lightness, chroma, hue)
        if contrast_ratio(candidate, against) >= ratio:
            return candidate
    return "#000000" if step < 0 else "#ffffff"


def mix(a: str, b: str, t: float) -> str:
    """Blend two colours in OKLab; t=0 gives a, t=1 gives b."""
    la, ca, ha = hex_to_oklch(a)
    lb, cb, hb = hex_to_oklch(b)
    ax, ay = ca * math.cos(math.radians(ha)), ca * math.sin(math.radians(ha))
    bx, by = cb * math.cos(math.radians(hb)), cb * math.sin(math.radians(hb))
    x, y = ax + (bx - ax) * t, ay + (by - ay) * t
    return oklch_to_hex(la + (lb - la) * t, math.hypot(x, y), math.degrees(math.atan2(y, x)) % 360)


def derive_palette(seed: str, mode: str = "light", harmony: str = "analogous") -> dict[str, str]:
    """Build a full role palette from one seed colour.

    The seed gives the accent hue. The second accent is the seed rotated around the hue
    wheel by the harmony's angle. Backgrounds and greys carry a trace of the seed hue so
    they sit with the accents instead of looking like unrelated grey. Text and accent
    colours are then nudged in lightness until they meet WCAG contrast on both the page
    background and the raised surface.
    """
    if harmony not in HARMONIES:
        raise ValueError(f"Unknown harmony '{harmony}'. Choose from: {', '.join(HARMONIES)}.")
    if mode not in ("light", "dark"):
        raise ValueError(f"Unknown mode '{mode}'. Choose from: light, dark.")
    _l, seed_c, hue = hex_to_oklch(seed)
    tint = min(seed_c, 0.03)  # a near-grey seed gives near-grey neutrals
    accent_c = max(min(seed_c, 0.19), 0.0)
    hue2 = (hue + HARMONIES[harmony]) % 360

    if mode == "light":
        bg = oklch_to_hex(0.985, tint * 0.15, hue)
        surface = oklch_to_hex(0.955, tint * 0.30, hue)
        border = oklch_to_hex(0.875, tint * 0.50, hue)
        fg = oklch_to_hex(0.21, tint * 0.80, hue)
        muted = oklch_to_hex(0.47, tint * 0.80, hue)
        accent_l = 0.52
    else:
        bg = oklch_to_hex(0.165, tint * 0.60, hue)
        surface = oklch_to_hex(0.215, tint * 0.75, hue)
        border = oklch_to_hex(0.31, tint * 0.90, hue)
        fg = oklch_to_hex(0.955, tint * 0.30, hue)
        muted = oklch_to_hex(0.74, tint * 0.70, hue)
        accent_l = 0.74

    def readable(color: str, ratio: float) -> str:
        # The stricter of the two backgrounds decides; check both to be safe.
        for _ in range(2):
            for back in (bg, surface):
                color = ensure_contrast(color, back, ratio)
        return color

    accent = readable(oklch_to_hex(accent_l, accent_c, hue), 4.5)
    accent2 = readable(oklch_to_hex(accent_l, accent_c, hue2), 4.5)
    on_accent = "#ffffff" if contrast_ratio("#ffffff", accent) >= contrast_ratio("#000000", accent) else "#000000"
    if contrast_ratio(on_accent, accent) < 4.5:
        accent = ensure_contrast(accent, on_accent, 4.5)
        accent = readable(accent, 4.5)
    return {
        "bg": bg,
        "surface": surface,
        "fg": readable(fg, 7.0),
        "muted": readable(muted, 4.5),
        "border": border,
        "accent": accent,
        "accent2": accent2,
        "on_accent": on_accent,
    }
