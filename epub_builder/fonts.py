"""Bundled open-licensed fonts: measuring text, wrapping titles and subsetting for EPUBs.

Covers are rendered by rsvg-convert, which lays out text itself, so the builder has to
know real glyph widths to wrap a title before rendering. The same fonts are embedded in
the EPUB as small static subsets so a template looks the same in every reader.
All families are under the SIL Open Font License; the licence files sit beside them.
"""

from __future__ import annotations

import functools
import io
from dataclasses import dataclass
from pathlib import Path

from fontTools import subset
from fontTools.ttLib import TTFont
from fontTools.varLib import instancer

FONT_DIR = Path(__file__).parent / "fonts"


@dataclass(frozen=True)
class FontFamily:
    files: dict[str, str]  # "normal" / "italic" (variable), or "400" / "700" (static)
    licence: str
    variable: bool = True
    weights: tuple[int, int] = (400, 700)  # supported weight range
    fixed_axes: tuple[tuple[str, float], ...] = ()
    generic: str = "sans-serif"  # CSS fallback family


FAMILIES: dict[str, FontFamily] = {
    "Lato": FontFamily({"400": "Lato-Regular.ttf", "700": "Lato-Bold.ttf"}, "Lato-OFL.txt", variable=False),
    "Oswald": FontFamily({"normal": "Oswald.ttf"}, "Oswald-OFL.txt", weights=(200, 700)),
    "Inter": FontFamily({"normal": "Inter.ttf"}, "Inter-OFL.txt", weights=(100, 900), fixed_axes=(("opsz", 14.0),)),
    "EB Garamond": FontFamily(
        {"normal": "EBGaramond.ttf", "italic": "EBGaramond-Italic.ttf"},
        "EBGaramond-OFL.txt", weights=(400, 800), generic="serif",
    ),
    "Jost": FontFamily({"normal": "Jost.ttf"}, "Jost-OFL.txt", weights=(100, 900)),
    "JetBrains Mono": FontFamily(
        {"normal": "JetBrainsMono.ttf"}, "JetBrainsMono-OFL.txt", weights=(100, 800), generic="monospace"
    ),
}


def _family(name: str) -> FontFamily:
    if name not in FAMILIES:
        raise ValueError(f"Unknown font family '{name}'. Bundled families: {', '.join(FAMILIES)}.")
    return FAMILIES[name]


def has_italic(family: str) -> bool:
    return "italic" in _family(family).files


@functools.lru_cache(maxsize=None)
def static_font(family: str, weight: int = 400, italic: bool = False) -> TTFont:
    """Load a font at one weight. Variable fonts are pinned to a static instance."""
    spec = _family(family)
    if not spec.variable:
        nearest = min(spec.files, key=lambda w: abs(int(w) - weight))
        return TTFont(FONT_DIR / spec.files[nearest])
    font = TTFont(FONT_DIR / spec.files["italic" if italic and "italic" in spec.files else "normal"])
    low, high = spec.weights
    axes = {"wght": float(min(max(weight, low), high)), **dict(spec.fixed_axes)}
    return instancer.instantiateVariableFont(font, axes, inplace=False)


@functools.lru_cache(maxsize=None)
def _metrics(family: str, weight: int, italic: bool) -> tuple[dict[int, int], int, int]:
    font = static_font(family, weight, italic)
    cmap = font.getBestCmap()
    hmtx = font["hmtx"].metrics
    advances = {code: hmtx[glyph][0] for code, glyph in cmap.items()}
    fallback = advances.get(ord("n"), font["head"].unitsPerEm // 2)
    return advances, font["head"].unitsPerEm, fallback


def text_width(
    text: str, family: str, weight: int, size: float, letter_spacing: float = 0.0, italic: bool = False
) -> float:
    """Width of `text` in px at `size` px, from glyph advances (kerning is ignored)."""
    advances, units, fallback = _metrics(family, weight, italic)
    total = sum(advances.get(ord(ch), fallback) for ch in text)
    return total * size / units + letter_spacing * len(text)


def wrap_text(
    text: str, family: str, weight: int, size: float, max_width: float, max_lines: int,
    letter_spacing: float = 0.0, italic: bool = False,
) -> list[str]:
    """Wrap `text` to lines no wider than `max_width`; extra lines are cut with an ellipsis."""

    def width(s: str) -> float:
        return text_width(s, family, weight, size, letter_spacing, italic)

    words: list[str] = []
    for word in " ".join(text.split()).split(" "):
        while word and width(word) > max_width:  # a single word wider than the line
            cut = len(word) - 1
            while cut > 1 and width(word[:cut] + "-") > max_width:
                cut -= 1
            words.append(word[:cut] + "-")
            word = word[cut:]
        if word:
            words.append(word)

    lines: list[str] = []
    current = ""
    for word in words:
        candidate = f"{current} {word}".strip()
        if current and width(candidate) > max_width:
            lines.append(current)
            current = word
        else:
            current = candidate
    if current:
        lines.append(current)

    if len(lines) > max_lines:
        last = lines[max_lines - 1]
        while last and width(last + "…") > max_width:
            last = last[:-1].rstrip()
        lines = lines[: max_lines - 1] + [last + "…"]
    return lines


def fit_text(
    text: str, family: str, weight: int, sizes: tuple[float, ...], max_width: float, max_lines: int,
    letter_spacing_em: float = 0.0, italic: bool = False,
) -> tuple[float, list[str]]:
    """Return (size, lines) for the largest size at which `text` fits without truncation.

    `sizes` are tried in order; if none fits, the last is used and the text is truncated.
    """
    size, lines = sizes[-1], []
    for size in sizes:
        spacing = letter_spacing_em * size
        lines = wrap_text(text, family, weight, size, max_width, max_lines + 1, spacing, italic)
        if len(lines) <= max_lines:
            return size, lines
    return size, wrap_text(text, family, weight, size, max_width, max_lines, letter_spacing_em * size, italic)


def subset_font(family: str, weight: int, italic: bool, characters: str) -> bytes:
    """Return a static TrueType font holding only the glyphs needed for `characters`."""
    source = static_font(family, weight, italic)
    buffer = io.BytesIO()
    source.save(buffer)
    font = TTFont(io.BytesIO(buffer.getvalue()))
    options = subset.Options()
    options.name_IDs = ["*"]
    options.notdef_outline = True
    options.hinting = False
    subsetter = subset.Subsetter(options)
    subsetter.populate(text=characters + " ")
    subsetter.subset(font)
    out = io.BytesIO()
    font.save(out)
    return out.getvalue()


def fontconfig_file(work_dir: Path) -> Path:
    """Write a fontconfig file that adds the bundled fonts to the system's, for rsvg-convert."""
    # fontconfig resolves a relative FONTCONFIG_FILE against /etc/fonts, so be absolute.
    work_dir = work_dir.resolve()
    work_dir.mkdir(parents=True, exist_ok=True)
    conf = work_dir / "fonts.conf"
    conf.write_text(
        '<?xml version="1.0"?>\n<!DOCTYPE fontconfig SYSTEM "fonts.dtd">\n<fontconfig>\n'
        '  <include ignore_missing="yes">/etc/fonts/fonts.conf</include>\n'
        f"  <dir>{FONT_DIR.resolve()}</dir>\n"
        f"  <cachedir>{work_dir / 'fontconfig-cache'}</cachedir>\n"
        "</fontconfig>\n",
        encoding="utf-8",
    )
    return conf
