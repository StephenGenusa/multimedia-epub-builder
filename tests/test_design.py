"""Templates, palettes and modes: resolution, contrast, CSS and cover rendering."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from conftest import read_entry
from epub_builder.color import contrast_ratio
from epub_builder.cover import render_cover_svg
from epub_builder.design import (
    dark_mode_overrides, design_for, list_palettes, list_templates, render_css, resolve_design, resolve_palette,
)
from epub_builder.discovery import discover_book
from epub_builder.models import BookConfig, MediaItem, VALID_BOOK_TYPES

TEMPLATES = list_templates()
PALETTES = list(list_palettes())


def test_classic_template_and_curated_palettes_exist() -> None:
    assert "classic" in TEMPLATES
    assert {"classic", "editorial", "ocean", "ember", "forest", "plum", "rose", "gold", "teal", "slate"} <= set(PALETTES)


@pytest.mark.parametrize("palette", PALETTES)
@pytest.mark.parametrize("mode", ["light", "dark"])
@pytest.mark.parametrize("book_type", VALID_BOOK_TYPES)
def test_every_palette_is_readable(palette: str, mode: str, book_type: str) -> None:
    c = resolve_palette(palette).colors(mode, book_type)
    for back in (c["bg"], c["surface"]):
        assert contrast_ratio(c["fg"], back) >= 7, "body text"
        assert contrast_ratio(c["muted"], back) >= 4.5, "secondary text"
        assert contrast_ratio(c["accent"], back) >= 4.5, "links"
    assert contrast_ratio(c["on_accent"], c["accent"]) >= 4.5
    k = c["cover"]
    for back in (k["bg0"], k["bg1"]):
        assert contrast_ratio(k["fg"], back) >= 7, "cover title"
        assert contrast_ratio(k["muted"], back) >= 4.5, "cover small text"


@pytest.mark.parametrize(
    ("theme", "expected"),
    [("cinema", ("classic", "classic", "dark", "#0d0f14")), ("full", ("classic", "classic", "light", "#ffffff")),
     ("editorial", ("classic", "editorial", "light", "#faf9f6")), ("auto", ("classic", "classic", "auto", "#ffffff"))],
)
def test_legacy_themes_map_to_template_palette_and_mode(theme: str, expected: tuple[str, str, str, str]) -> None:
    d = resolve_design(theme=theme)
    assert (d.template.name, d.palette.name, d.mode) == expected[:3]
    assert d.palette.colors(d.page_mode)["bg"] == expected[3]


def test_explicit_options_override_a_legacy_theme() -> None:
    d = resolve_design(theme="cinema", palette="forest", mode="light")
    assert (d.template.name, d.palette.name, d.mode) == ("classic", "forest", "light")


def test_custom_accent_derives_a_palette() -> None:
    d = resolve_design(accent="#ff6600", harmony="complementary", mode="dark")
    assert d.palette.name == "custom"
    assert contrast_ratio(d.palette.colors("dark")["accent"], d.palette.colors("dark")["bg"]) >= 4.5


@pytest.mark.parametrize(
    "kwargs", [{"template": "nope"}, {"palette": "nope"}, {"mode": "nope"}, {"theme": "nope"},
               {"accent": "orange"}, {"harmony": "nope"}, {"template": "_base"}],
)
def test_unknown_design_options_are_rejected(kwargs: dict[str, str]) -> None:
    with pytest.raises(ValueError):
        resolve_design(**kwargs)


def test_dark_overrides_hold_only_changed_declarations() -> None:
    light = "/* c */\n@font-face { src: url(a); }\na { color: #111; margin: 0; }\nb, i { width: 1px; }\n.x { border: 1px solid #eee; }\n"
    dark = light.replace("#111", "#eee").replace("#eee;", "#222;")
    block = dark_mode_overrides(light, light.replace("#111", "#fff").replace("solid #eee", "solid #222"))
    assert block == (
        "@media (prefers-color-scheme: dark) {\n  a { color: #fff; }\n  .x { border: 1px solid #222; }\n}\n"
    )
    assert dark_mode_overrides(light, light) == ""
    assert dark  # (built only to show the same shape in both inputs)


@pytest.mark.parametrize("layout", ["reflowable", "fixed"])
def test_auto_mode_css_is_light_with_a_dark_media_block(layout: str) -> None:
    css = render_css(resolve_design(theme="auto"), layout, True)
    head, _, dark = css.partition("@media (prefers-color-scheme: dark)")
    assert "background-color: #ffffff" in head and "background-color: #0d0f14" in dark
    assert "prefers-color-scheme" not in render_css(resolve_design(theme="full"), layout, True)


def test_css_has_no_unrendered_template_syntax() -> None:
    for name in TEMPLATES:
        for layout in ("reflowable", "fixed"):
            css = render_css(resolve_design(template=name, mode="auto"), layout, True)
            assert "{{" not in css and "{%" not in css


def _config(**kw) -> BookConfig:
    items = [MediaItem(index=i, source_path=Path("x.mp4"), kind="video", title="t") for i in range(1, 4)]
    base = dict(title="A Fairly Long Book Title for Wrapping & Escaping <Tests>", subtitle="Sub & title",
                author="An Author", items=items, date="2020-01-01")
    return BookConfig(**{**base, **kw})


@pytest.mark.parametrize("template", TEMPLATES)
@pytest.mark.parametrize("book_type", VALID_BOOK_TYPES)
@pytest.mark.parametrize("layout", ["reflowable", "fixed"])
def test_cover_svg_is_well_formed_for_every_template_type_and_layout(template: str, book_type: str, layout: str) -> None:
    for mode in ("light", "dark"):
        svg = render_cover_svg(_config(template=template, book_type=book_type, layout=layout, mode=mode))
        root = ET.fromstring(svg.encode("utf-8"))
        assert root.attrib["width"] == ("1280" if layout == "fixed" else "1200")
        assert "{{" not in svg and "{%" not in svg
        text = " ".join(root.itertext())
        assert "escaping" in text.lower() or "…" in text


def test_classic_cover_keeps_the_legacy_colours_per_book_type() -> None:
    assert "#07090e" in render_cover_svg(_config(theme="cinema", book_type="video"))
    assert "#10b981" in render_cover_svg(_config(theme="cinema", book_type="audio"))  # audio's green glow
    assert "#f6f3ec" in render_cover_svg(_config(theme="editorial", book_type="text"))


def test_very_long_unbroken_title_is_truncated_not_overflowing() -> None:
    svg = render_cover_svg(_config(title="Supercalifragilistic" * 12))
    lines = re.findall(r'font-size="\d+" font-weight="700" letter-spacing="-1.5"[^>]*>([^<]+)<', svg)
    assert 1 <= len(lines) <= 3 and lines[-1].endswith("…")


# --- Options reach the design through discovery and the CLI ------------------------------------

def test_discovery_reads_design_options_from_cli_and_manifest(tmp_path: Path) -> None:
    (tmp_path / "a.md").write_text("x", encoding="utf-8")
    (tmp_path / "book.yaml").write_text(
        "type: text\ntemplate: classic\npalette: plum\nmode: light\nharmony: split\n", encoding="utf-8"
    )
    cfg = discover_book(tmp_path)
    assert (cfg.template, cfg.palette, cfg.mode, cfg.harmony) == ("classic", "plum", "light", "split")
    cfg = discover_book(tmp_path, palette="teal", mode="dark", accent="#123456")
    assert (cfg.palette, cfg.mode, cfg.accent) == ("teal", "dark", "#123456")
    assert design_for(cfg).palette.name == "custom"


def test_discovery_rejects_bad_design_options_early(tmp_path: Path) -> None:
    (tmp_path / "a.md").write_text("x", encoding="utf-8")
    with pytest.raises(ValueError, match="palette"):
        discover_book(tmp_path, book_type="text", palette="nope")


def test_cli_palette_and_mode_reach_the_stylesheet(tmp_path: Path, build) -> None:
    src = tmp_path / "in"
    src.mkdir()
    (src / "a.md").write_text("x", encoding="utf-8")
    rc, out = build(src, "--type", "text", "--palette", "forest", "--mode", "light")
    assert rc == 0
    css = read_entry(out, "OEBPS/styles/book.css")
    assert resolve_palette("forest").colors("light")["bg"] in css
    assert "forest palette" in css


def test_tables_are_styled_without_touching_the_navigation_table() -> None:
    for layout in ("reflowable", "fixed"):
        css = render_css(resolve_design(template="classic"), layout, True)
        assert ".doc-page table:not(.page-nav)" in css and ".doc-page tbody td" in css
