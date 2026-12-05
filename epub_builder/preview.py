"""Contact sheets: every template's cover side by side, for choosing a design."""

from __future__ import annotations

import base64
import tempfile
from dataclasses import replace
from pathlib import Path
from typing import Optional

from .cover import rasterize_svg, render_cover_svg
from .design import list_palettes, list_templates, load_template
from .models import BookConfig, MediaItem
from .xmlutil import escape

_THUMB_W = 300
_GAP = 24
_LABEL_H = 34
_LEFT = 150


def _sample_config(book_type: str, layout: str, title: str, subtitle: str, author: str) -> BookConfig:
    items = [
        MediaItem(index=i, source_path=Path(f"item{i}"), kind="text", title=f"Item {i}")
        for i in range(1, 8)
    ]
    return BookConfig(
        title=title, subtitle=subtitle, author=author, book_type=book_type, layout=layout,
        items=items, date="",
    )


def render_contact_sheet(
    out_png: Path,
    cache_dir: Path,
    book_type: str = "video",
    layout: str = "reflowable",
    palettes: Optional[list[str]] = None,
    mode: Optional[str] = None,
    title: str = "Field Notes and Recordings",
    subtitle: str = "Essays, commentary and visual loops",
    author: str = "A. N. Author",
    photos: Optional[list[str]] = None,
) -> Path:
    """Write a PNG grid of covers: one row per template, one column per palette.

    The first column shows each template in its own default palette. `mode` forces
    light or dark; otherwise each template uses its default.
    """
    columns = ["(default)"] + list(palettes if palettes is not None else list_palettes())
    templates = list_templates()
    base = _sample_config(book_type, layout, title, subtitle, author)
    thumb_h = int(_THUMB_W * (720 / 1280 if layout == "fixed" else 1600 / 1200))
    cell_w, cell_h = _THUMB_W + _GAP, thumb_h + _GAP
    width = _LEFT + len(columns) * cell_w + _GAP
    height = _LABEL_H + len(templates) * cell_h + _GAP

    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" '
        f'width="{width}" height="{height}" viewBox="0 0 {width} {height}">',
        f'<rect width="{width}" height="{height}" fill="#e5e7eb" />',
    ]
    for col, name in enumerate(columns):
        x = _LEFT + col * cell_w + _THUMB_W / 2
        parts.append(
            f'<text x="{x}" y="23" text-anchor="middle" font-family="Inter" font-size="15" '
            f'font-weight="700" fill="#111827">{escape(name)}</text>'
        )
    with tempfile.TemporaryDirectory(prefix="epub_preview_") as tmp:
        for row, template in enumerate(templates):
            tmpl = load_template(template)
            y = _LABEL_H + row * cell_h
            parts.append(
                f'<text x="16" y="{y + 24}" font-family="Inter" font-size="16" font-weight="700" '
                f'fill="#111827">{escape(tmpl.label)}</text>'
                f'<text x="16" y="{y + 46}" font-family="Inter" font-size="12" fill="#4b5563">'
                f'{escape(mode or tmpl.default_mode)}</text>'
            )
            for col, palette in enumerate(columns):
                cfg = replace(
                    base, template=template, palette="" if col == 0 else palette, mode=mode or "",
                    theme="",
                )
                png = rasterize_svg(
                    render_cover_svg(cfg, photos), Path(tmp) / f"{row}_{col}.png", cache_dir, width=_THUMB_W
                )
                data = base64.b64encode(png.read_bytes()).decode("ascii")
                parts.append(
                    f'<image x="{_LEFT + col * cell_w}" y="{y}" width="{_THUMB_W}" height="{thumb_h}" '
                    f'xlink:href="data:image/png;base64,{data}" />'
                )
    parts.append("</svg>")
    return rasterize_svg("\n".join(parts), out_png, cache_dir)
