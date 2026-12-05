"""Colour maths (OKLCH, WCAG contrast) and palette derivation."""

from __future__ import annotations

import pytest

from epub_builder.color import (
    contrast_ratio, derive_palette, ensure_contrast, hex_to_oklch, oklch_to_hex, ROLES,
)


@pytest.mark.parametrize("hex_color", ["#000000", "#ffffff", "#2563eb", "#c2410c", "#10b981", "#808080"])
def test_oklch_round_trip(hex_color: str) -> None:
    assert oklch_to_hex(*hex_to_oklch(hex_color)) == hex_color


def test_known_oklch_values() -> None:
    l, c, h = hex_to_oklch("#ff0000")
    assert (round(l, 3), round(c, 3), round(h, 1)) == (0.628, 0.258, 29.2)
    assert hex_to_oklch("#ffffff")[0] == pytest.approx(1.0, abs=1e-3)


def test_out_of_gamut_colour_is_clipped_by_reducing_chroma() -> None:
    out = oklch_to_hex(0.7, 0.5, 150)  # far outside sRGB
    l, c, h = hex_to_oklch(out)
    assert l == pytest.approx(0.7, abs=0.02) and h == pytest.approx(150, abs=3) and c < 0.3


def test_contrast_ratio_matches_wcag() -> None:
    assert contrast_ratio("#000000", "#ffffff") == pytest.approx(21.0)
    assert contrast_ratio("#777777", "#ffffff") == pytest.approx(4.48, abs=0.01)


@pytest.mark.parametrize("background", ["#ffffff", "#0d0f14", "#faf9f6"])
def test_ensure_contrast_moves_lightness_only_as_far_as_needed(background: str) -> None:
    fixed = ensure_contrast("#7aa2ff", background, 4.5)
    assert contrast_ratio(fixed, background) >= 4.5
    assert abs(hex_to_oklch(fixed)[2] - hex_to_oklch("#7aa2ff")[2]) < 6  # hue kept
    assert ensure_contrast("#000000", "#ffffff", 4.5) == "#000000"  # already fine: untouched


@pytest.mark.parametrize("seed", ["#2563eb", "#c2410c", "#10b981", "#9333ea", "#e11d48", "#737373", "#facc15"])
@pytest.mark.parametrize("mode", ["light", "dark"])
@pytest.mark.parametrize("harmony", ["analogous", "complementary", "split", "triadic", "mono"])
def test_derived_palette_has_every_role_and_readable_contrast(seed: str, mode: str, harmony: str) -> None:
    p = derive_palette(seed, mode=mode, harmony=harmony)
    assert set(p) == set(ROLES)
    for bg in (p["bg"], p["surface"]):
        assert contrast_ratio(p["fg"], bg) >= 7
        assert contrast_ratio(p["muted"], bg) >= 4.5
        assert contrast_ratio(p["accent"], bg) >= 4.5
        assert contrast_ratio(p["accent2"], bg) >= 4.5
    assert contrast_ratio(p["on_accent"], p["accent"]) >= 4.5
    assert contrast_ratio(p["border"], p["bg"]) >= 1.15


def test_modes_differ_and_neutrals_are_tinted_toward_the_seed() -> None:
    light, dark = derive_palette("#2563eb", mode="light"), derive_palette("#2563eb", mode="dark")
    assert hex_to_oklch(light["bg"])[0] > 0.9 > 0.3 > hex_to_oklch(dark["bg"])[0]
    seed_hue = hex_to_oklch("#2563eb")[2]
    assert abs(hex_to_oklch(dark["bg"])[2] - seed_hue) < 25
    assert hex_to_oklch(dark["bg"])[1] > 0.005


def test_harmony_rotates_the_second_accent() -> None:
    seed_hue = hex_to_oklch("#2563eb")[2]
    comp = hex_to_oklch(derive_palette("#2563eb", harmony="complementary")["accent2"])[2]
    assert abs(((comp - seed_hue) % 360) - 180) < 20


def test_bad_inputs() -> None:
    with pytest.raises(ValueError):
        hex_to_oklch("blue")
    with pytest.raises(ValueError):
        derive_palette("#2563eb", harmony="nope")
