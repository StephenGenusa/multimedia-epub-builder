"""Bundled fonts: text measurement, wrapping and subsetting for embedding."""

from __future__ import annotations

import io

import pytest
from fontTools.ttLib import TTFont

from epub_builder.fonts import FAMILIES, fit_text, subset_font, text_width, wrap_text


def test_every_bundled_family_has_its_files_and_licence() -> None:
    from epub_builder.fonts import FONT_DIR

    for family, spec in FAMILIES.items():
        for name in spec.files.values():
            assert (FONT_DIR / name).is_file(), (family, name)
        assert (FONT_DIR / spec.licence).is_file(), family


def test_width_depends_on_glyphs_size_and_weight() -> None:
    assert text_width("MMMM", "Inter", 400, 20) > text_width("iiii", "Inter", 400, 20)
    assert text_width("Hello", "Inter", 400, 40) == pytest.approx(2 * text_width("Hello", "Inter", 400, 20))
    assert text_width("Hello", "Oswald", 700, 20) > text_width("Hello", "Oswald", 300, 20)
    assert text_width("ab", "Lato", 400, 20, letter_spacing=5) == pytest.approx(text_width("ab", "Lato", 400, 20) + 10)
    assert text_width("mmmm", "JetBrains Mono", 400, 20) == pytest.approx(text_width("iiii", "JetBrains Mono", 400, 20))


def test_wrap_keeps_every_line_within_the_width() -> None:
    text = "The quick brown fox jumps over the lazy dog near the riverbank"
    lines = wrap_text(text, "EB Garamond", 500, 60, max_width=700, max_lines=5)
    assert len(lines) > 1 and " ".join(lines) == text
    assert all(text_width(line, "EB Garamond", 500, 60) <= 700 for line in lines)


def test_wrap_truncates_with_an_ellipsis_and_breaks_overlong_words() -> None:
    lines = wrap_text("word " * 60, "Jost", 400, 40, max_width=400, max_lines=2)
    assert len(lines) == 2 and lines[-1].endswith("…")
    assert text_width(lines[-1], "Jost", 400, 40) <= 400
    long_word = wrap_text("Pneumonoultramicroscopicsilicovolcanoconiosis", "Inter", 700, 60, 500, 4)
    assert len(long_word) > 1 and all(text_width(l, "Inter", 700, 60) <= 500 for l in long_word)


def test_fit_picks_the_largest_size_that_fits() -> None:
    size, lines = fit_text("Short", "Inter", 700, sizes=(120, 90, 60), max_width=900, max_lines=2)
    assert size == 120 and lines == ["Short"]
    size, lines = fit_text("A considerably longer book title that needs room", "Inter", 700,
                           sizes=(120, 90, 60), max_width=900, max_lines=2)
    assert size == 60 and len(lines) <= 2


def test_subset_is_a_small_static_font_with_only_the_requested_characters() -> None:
    data = subset_font("Inter", 700, False, "Hello Wörld")
    font = TTFont(io.BytesIO(data))
    assert "fvar" not in font
    assert set(font.getBestCmap()) >= {ord(c) for c in "HeloWörd "}
    assert ord("Z") not in font.getBestCmap()
    assert len(data) < 40_000
    italic = TTFont(io.BytesIO(subset_font("EB Garamond", 400, True, "abc")))
    assert italic["post"].italicAngle != 0


def test_unknown_family_is_rejected() -> None:
    with pytest.raises(ValueError, match="Comic"):
        text_width("x", "Comic Sans", 400, 10)


def test_fontconfig_file_uses_absolute_paths(tmp_path, monkeypatch) -> None:
    """fontconfig looks up a relative FONTCONFIG_FILE in /etc/fonts, not the working directory."""
    from epub_builder.fonts import FONT_DIR, fontconfig_file

    monkeypatch.chdir(tmp_path)
    conf = fontconfig_file(__import__("pathlib").Path("relative/cache"))
    assert conf.is_absolute()
    text = conf.read_text()
    assert f"<dir>{FONT_DIR.resolve()}</dir>" in text
    assert f"<cachedir>{tmp_path / 'relative/cache/fontconfig-cache'}</cachedir>" in text
