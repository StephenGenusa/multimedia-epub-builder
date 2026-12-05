"""Polymorphic EPUB 3 ebook packager (video, audio+SMIL, image/animated GIF, text/HTML)."""

from __future__ import annotations

import copy
import datetime as dt
import mimetypes
import re
import uuid
import zipfile
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Optional
from .xmlutil import escape, quoteattr

from .design import design_for, render_css
from .fonts import subset_font
from .markdown import markdown_has_h1, markdown_to_xhtml
from .models import BookConfig, MediaItem
from .paginate import paginate_xhtml

MIMETYPE_BYTES = b"application/epub+zip"
FXL_WIDTH = 1280
FXL_HEIGHT = 720
_IDENTIFIER_NAMESPACE = uuid.UUID("6f0c5e0a-5d1b-4c57-9b0e-3a7f2c1d9e44")

CONTAINER_XML = """<?xml version="1.0" encoding="UTF-8"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <rootfiles>
    <rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml" />
  </rootfiles>
</container>
"""

IBOOKS_DISPLAY_OPTIONS_FIXED = """<?xml version="1.0" encoding="UTF-8"?>
<display_options>
  <platform name="*">
    <option name="fixed-layout">true</option>
    <option name="open-to-spread">false</option>
    <option name="specified-fonts">true</option>
  </platform>
</display_options>
"""


IBOOKS_DISPLAY_OPTIONS_FONTS = """<?xml version="1.0" encoding="UTF-8"?>
<display_options>
  <platform name="*">
    <option name="specified-fonts">true</option>
  </platform>
</display_options>
"""


def _characters_used(documents: list[str]) -> str:
    """Every character in the book's pages, in both cases (CSS may upper-case headings)."""
    chars = set("".join(documents))
    chars |= {c.upper() for c in chars} | {c.lower() for c in chars}
    return "".join(sorted(c for c in chars if len(c) == 1 and c.isprintable()))


def format_duration(seconds: float) -> str:
    total = max(int(round(seconds)), 0)
    hours, rem = divmod(total, 3600)
    mins, secs = divmod(rem, 60)
    if hours:
        return f"{hours}:{mins:02d}:{secs:02d}"
    return f"{mins:02d}:{secs:02d}"


def format_smil_clock(seconds: float) -> str:
    """Format seconds as SMIL clock value H:MM:SS.mmm."""
    clamped = max(seconds, 0.0)
    hours = int(clamped // 3600)
    rem = clamped - hours * 3600
    mins = int(rem // 60)
    secs = rem - mins * 60
    return f"{hours}:{mins:02d}:{secs:06.3f}"


def _image_media_type(path: Path) -> str:
    ext = path.suffix.lower()
    if ext in (".jpg", ".jpeg"):
        return "image/jpeg"
    if ext == ".png":
        return "image/png"
    if ext == ".gif":
        return "image/gif"
    if ext == ".webp":
        return "image/webp"
    if ext == ".svg":
        return "image/svg+xml"
    guessed, _ = mimetypes.guess_type(path.name)
    return guessed or "image/jpeg"


def _xhtml_document(lang: str, title: str, css_href: str, body_html: str, layout: str) -> str:
    viewport_meta = (
        f'  <meta name="viewport" content="width={FXL_WIDTH}, height={FXL_HEIGHT}" />\n'
        if layout == "fixed"
        else ""
    )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        "<!DOCTYPE html>\n"
        f'<html xmlns="http://www.w3.org/1999/xhtml" '
        f'xmlns:epub="http://www.idpf.org/2007/ops" '
        f'xml:lang={quoteattr(lang)} lang={quoteattr(lang)}>\n'
        "<head>\n"
        '  <meta charset="UTF-8" />\n'
        f"{viewport_meta}"
        f"  <title>{escape(title)}</title>\n"
        f'  <link rel="stylesheet" type="text/css" href={quoteattr(css_href)} />\n'
        "</head>\n"
        "<body>\n"
        f"{body_html}\n"
        "</body>\n"
        "</html>\n"
    )


def _render_cover_xhtml(
    config: BookConfig,
    cover_href: Optional[str],
    full_artwork_cover: bool = False,
) -> str:
    if full_artwork_cover and cover_href:
        body = (
            '<section class="cover-page cover-fullbleed" epub:type="cover">\n'
            f'  <img src={quoteattr(cover_href)} alt={quoteattr(config.title)} />\n'
            "</section>"
        )
        return _xhtml_document(config.language, config.title, "styles/book.css", body, config.layout)

    parts = ['<section class="cover-page" epub:type="cover">']
    if cover_href:
        parts.append('  <div class="cover-frame">')
        parts.append(f'    <img src={quoteattr(cover_href)} alt={quoteattr(config.title)} />')
        parts.append("  </div>")
    parts.append(f'  <h1 class="cover-title">{escape(config.title)}</h1>')
    if config.subtitle:
        parts.append(f'  <p class="cover-subtitle">{escape(config.subtitle)}</p>')
    if config.author:
        parts.append(f'  <p class="cover-author">{escape(config.author)}</p>')
    count = len(config.items)
    parts.append(f'  <p class="cover-count">{count} {"item" if count == 1 else "items"}</p>')
    parts.append("</section>")
    return _xhtml_document(config.language, config.title, "styles/book.css", "\n".join(parts), config.layout)


def _text_page_budgets(config: BookConfig) -> tuple[int, int]:
    """Return (first page, later pages) text height budgets in px for fixed-layout pages.

    A 720px page has 640px inside its padding. The in-page navigation bar, the
    "continued" kicker and a safety margin come off every page; the chapter heading and
    specs line come off the first.
    """
    budget = 640 - (40 if config.in_page_nav else 0) - 24 - 36
    return budget - 90, budget


def _paginate_for_layout(config: BookConfig, inner_html: str, first_page_extra: int = 0) -> list[str]:
    """Split text across pages in fixed layout; reflowable text is a single flowing page."""
    if config.layout != "fixed":
        return [inner_html]
    first, budget = _text_page_budgets(config)
    return paginate_xhtml(inner_html, min(budget, first + first_page_extra), budget)


def _part_name(stem: str, part: int) -> str:
    return f"{stem}.xhtml" if part == 1 else f"{stem}_p{part:02d}.xhtml"


def _part_id(base_id: str, part: int) -> str:
    return base_id if part == 1 else f"{base_id}-p{part:02d}"


def _continued_kicker(title: str, part: int, total: int) -> str:
    return f'  <p class="media-section-kicker">{escape(title)} · continued ({part}/{total})</p>\n'


def _render_doc_pages(
    config: BookConfig, title: str, markdown_text: str, epub_type: str, stem: str, base_id: str
) -> list[tuple[str, str, str]]:
    """Render an About/Contact document as [(manifest id, href, xhtml)], one per page."""
    content_html = markdown_to_xhtml(markdown_text)
    has_h1 = markdown_has_h1(markdown_text)
    chunks = _paginate_for_layout(config, content_html, first_page_extra=0 if not has_h1 else 60)
    pages: list[tuple[str, str, str]] = []
    for part, chunk in enumerate(chunks, start=1):
        if part == 1:
            header = "" if has_h1 else f"  <h1>{escape(title)}</h1>\n"
        else:
            header = _continued_kicker(title, part, len(chunks))
        body = f'<section class="doc-page" epub:type={quoteattr(epub_type)}>\n{header}{chunk}\n</section>'
        xhtml = _xhtml_document(
            config.language, f"{config.title} — {title}", "styles/book.css", body, config.layout
        )
        pages.append((_part_id(base_id, part), _part_name(stem, part), xhtml))
    return pages


def _render_section_divider_xhtml(
    config: BookConfig, section_num: int, section_name: str, item_count: int
) -> str:
    label = "item" if item_count == 1 else "items"
    body = (
        f'<section class="section-divider" aria-label={quoteattr(section_name)}>\n'
        f'  <p class="section-kicker">Section {section_num:02d}</p>\n'
        f'  <h1 class="section-title">{escape(section_name)}</h1>\n'
        f'  <p class="section-count">{item_count} {label}</p>\n'
        "</section>"
    )
    return _xhtml_document(
        config.language, section_name, "../styles/book.css", body, config.layout
    )


def _item_specs_text(item: MediaItem, include_section: bool = False) -> str:
    parts: list[str] = []
    if include_section and item.section:
        parts.append(item.section)
    p = item.final_probe
    if item.kind == "video" and p:
        if p.duration > 0:
            parts.append(format_duration(p.duration))
        if p.width > 0 and p.height > 0:
            parts.append(f"{p.width}×{p.height}")
        if item.is_animated_loop:
            parts.append("Loop")
        if item.subtitles:
            parts.append("CC")
    elif item.kind == "audio" and p:
        if p.duration > 0:
            parts.append(format_duration(p.duration))
        if p.audio_codec:
            parts.append(p.audio_codec.upper())
        if p.sample_rate:
            parts.append(f"{p.sample_rate / 1000:.1f} kHz")
    elif item.kind == "image" and p:
        if p.is_animated:
            suffix = item.processed_path.suffix.lstrip(".").upper() if item.processed_path else ""
            parts.append(f"Animated {suffix}".strip())
        if p.width > 0 and p.height > 0:
            parts.append(f"{p.width}×{p.height}")
    elif item.kind == "text" and p and p.word_count > 0:
        mins = max(1, round(p.word_count / 220))
        parts.append(f"{p.word_count:,} words")
        parts.append(f"{mins} min read")
    return " · ".join(parts)


def _group_items_by_section(items: list[MediaItem]) -> list[tuple[Optional[str], list[MediaItem]]]:
    if not any(it.section for it in items):
        return [(None, items)]
    groups: list[tuple[Optional[str], list[MediaItem]]] = []
    for item in items:
        label = item.section or "General"
        if groups and groups[-1][0] == label:
            groups[-1][1].append(item)
        else:
            groups.append((label, [item]))
    return groups


def _render_nav_xhtml(
    config: BookConfig,
    toc_landmark_href: Optional[str],
    section_groups: list[tuple[Optional[str], list[MediaItem], Optional[str]]],
) -> str:
    lines = [
        '<nav epub:type="toc" id="toc" class="toc-page">',
        '  <h1 class="toc-heading">Contents</h1>',
        '  <ol class="toc-list">',
    ]
    if config.about_markdown:
        lines.append('    <li><a href="about.xhtml">About</a></li>')

    has_sections = len(section_groups) > 1 or (section_groups and section_groups[0][0] is not None)
    if has_sections:
        for sec_name, sec_items, sec_href in section_groups:
            target = sec_href or f"pages/item_{sec_items[0].index:03d}.xhtml"
            lines.append(f'    <li><a href={quoteattr(target)}>{escape(sec_name or "General")}</a>')
            lines.append("      <ol>")
            for item in sec_items:
                page_href = f"pages/item_{item.index:03d}.xhtml"
                dur = (
                    format_duration(item.final_probe.duration)
                    if item.final_probe and item.final_probe.duration > 0
                    else ""
                )
                dur_span = f' <span class="toc-meta">{escape(dur)}</span>' if dur else ""
                lines.append(
                    f'        <li><a href={quoteattr(page_href)}>'
                    f'<span class="toc-index">{item.index:02d}</span>{escape(item.title)}'
                    f"{dur_span}</a></li>"
                )
            lines.append("      </ol>")
            lines.append("    </li>")
    else:
        for item in config.items:
            page_href = f"pages/item_{item.index:03d}.xhtml"
            dur = (
                format_duration(item.final_probe.duration)
                if item.final_probe and item.final_probe.duration > 0
                else ""
            )
            dur_span = f' <span class="toc-meta">{escape(dur)}</span>' if dur else ""
            lines.append(
                f'    <li><a href={quoteattr(page_href)}>'
                f'<span class="toc-index">{item.index:02d}</span>{escape(item.title)}'
                f"{dur_span}</a></li>"
            )

    if config.contact_markdown:
        lines.append('    <li><a href="contact.xhtml">Contact</a></li>')

    landmarks = ['    <li><a epub:type="cover" href="cover.xhtml">Cover</a></li>']
    if config.about_markdown:
        landmarks.append('    <li><a epub:type="frontmatter" href="about.xhtml">About</a></li>')
    if toc_landmark_href:
        landmarks.append(f'    <li><a epub:type="toc" href={quoteattr(toc_landmark_href)}>Contents</a></li>')
    first_body = (
        section_groups[0][2]
        if (has_sections and section_groups and section_groups[0][2])
        else "pages/item_001.xhtml"
    )
    landmarks.append(f'    <li><a epub:type="bodymatter" href={quoteattr(first_body)}>Start</a></li>')
    if config.contact_markdown:
        landmarks.append('    <li><a epub:type="backmatter" href="contact.xhtml">Contact</a></li>')

    lines.extend([
        "  </ol>",
        "</nav>",
        '<nav epub:type="landmarks" id="landmarks" hidden="hidden">',
        "  <ol>",
        *landmarks,
        "  </ol>",
        "</nav>",
    ])
    return _xhtml_document(
        config.language, f"{config.title} — Contents", "styles/book.css", "\n".join(lines), config.layout
    )


def _render_toc_items_block(
    style: str,
    items_slice: list[MediaItem],
    thumb_href_by_idx: dict[int, str],
    include_section_in_meta: bool = False,
) -> list[str]:
    lines: list[str] = []
    if style == "grid":
        lines.append('  <table class="toc-grid">')
        for start in range(0, len(items_slice), 2):
            pair = items_slice[start : start + 2]
            lines.append("    <tr>")
            for item in pair:
                page_href = f"pages/item_{item.index:03d}.xhtml"
                thumb_href = thumb_href_by_idx.get(item.index)
                specs = _item_specs_text(item, include_section=include_section_in_meta)
                meta_span = f'<span class="toc-card-meta">{escape(specs)}</span>' if specs else ""
                if thumb_href:
                    visual_html = (
                        f'<img class="toc-card-thumb" src={quoteattr(thumb_href)} '
                        f'alt={quoteattr(item.title)} />'
                    )
                else:
                    visual_html = (
                        f'<span class="toc-placeholder">'
                        f'<span class="toc-placeholder-label">{escape(item.kind.upper())} · {item.index:02d}</span>'
                        f"</span>"
                    )
                lines.append(
                    '      <td class="toc-grid-cell">'
                    f'<a class="toc-card" href={quoteattr(page_href)}>'
                    f"{visual_html}"
                    f'<span class="toc-card-title"><span class="toc-index">{item.index:02d}</span>'
                    f"{escape(item.title)}</span>"
                    f"{meta_span}"
                    "</a></td>"
                )
            if len(pair) == 1:
                lines.append('      <td class="toc-grid-cell toc-grid-empty"></td>')
            lines.append("    </tr>")
        lines.append("  </table>")
    elif style == "list":
        lines.append('  <table class="toc-list-table">')
        for item in items_slice:
            page_href = f"pages/item_{item.index:03d}.xhtml"
            thumb_href = thumb_href_by_idx.get(item.index)
            specs = _item_specs_text(item, include_section=include_section_in_meta)
            meta_span = f'<span class="toc-list-meta">{escape(specs)}</span>' if specs else ""
            excerpt = ""
            if item.description:
                short_desc = " ".join(item.description.split())
                if len(short_desc) > 120:
                    short_desc = short_desc[:119].rstrip() + "…"
                excerpt = f'<span class="toc-list-desc">{escape(short_desc)}</span>'
            if thumb_href:
                thumb_html = (
                    f'<img class="toc-list-thumb" src={quoteattr(thumb_href)} '
                    f'alt={quoteattr(item.title)} />'
                )
            else:
                thumb_html = (
                    f'<span class="toc-placeholder-sm">'
                    f'<span class="toc-placeholder-label">{escape(item.kind.upper())}</span>'
                    f"</span>"
                )
            lines.append(
                "    <tr>"
                f'<td class="toc-list-thumb-col"><a href={quoteattr(page_href)}>{thumb_html}</a></td>'
                f'<td class="toc-list-info-col"><a class="toc-list-link" href={quoteattr(page_href)}>'
                f'<span class="toc-list-title"><span class="toc-index">{item.index:02d}</span>'
                f"{escape(item.title)}</span>"
                f"{meta_span}{excerpt}"
                "</a></td>"
                "</tr>"
            )
        lines.append("  </table>")
    else:
        lines.append('  <ol class="toc-list">')
        for item in items_slice:
            page_href = f"pages/item_{item.index:03d}.xhtml"
            specs = _item_specs_text(item, include_section=include_section_in_meta)
            meta_span = f' <span class="toc-meta">{escape(specs)}</span>' if specs else ""
            lines.append(
                f'    <li><a href={quoteattr(page_href)}>'
                f'<span class="toc-index">{item.index:02d}</span>{escape(item.title)}'
                f"{meta_span}</a></li>"
            )
        lines.append("  </ol>")
    return lines


def _build_contents_pages(
    config: BookConfig,
    thumb_href_by_idx: dict[int, str],
) -> list[tuple[str, str, str]]:
    if not config.include_toc_page:
        return []

    if config.layout == "fixed":
        per_page = {"grid": 4, "list": 5, "text": 12}[config.toc_style]
        chunks = [config.items[i : i + per_page] for i in range(0, len(config.items), per_page)]
    else:
        chunks = [config.items]

    pages: list[tuple[str, str, str]] = []
    total = len(chunks)
    for idx, chunk in enumerate(chunks, start=1):
        manifest_id = "contents" if total == 1 else f"contents-{idx:03d}"
        href = "contents.xhtml" if total == 1 else f"contents_{idx:03d}.xhtml"
        heading = "Contents" if total == 1 else f"Contents ({idx}/{total})"
        lines = [
            '<section class="toc-page" aria-label="Contents">',
            f'  <h1 class="toc-heading">{escape(heading)}</h1>',
        ]
        if config.layout == "reflowable" and any(it.section for it in chunk):
            for sec_name, sec_items in _group_items_by_section(chunk):
                lines.append(f'  <h2 class="toc-section-heading">{escape(sec_name or "General")}</h2>')
                lines.extend(
                    _render_toc_items_block(config.toc_style, sec_items, thumb_href_by_idx, False)
                )
        else:
            lines.extend(
                _render_toc_items_block(
                    config.toc_style,
                    chunk,
                    thumb_href_by_idx,
                    include_section_in_meta=any(it.section for it in chunk),
                )
            )
        lines.append("</section>")
        xhtml = _xhtml_document(
            config.language, f"{config.title} — {heading}", "styles/book.css", "\n".join(lines), config.layout
        )
        pages.append((manifest_id, href, xhtml))
    return pages


def _render_in_page_nav(
    prev_href: Optional[str],
    next_href: Optional[str],
    contents_rel_href: Optional[str],
) -> str:
    left_cell = (
        f'<a href={quoteattr(prev_href)}>← Previous</a>'
        if prev_href
        else '<span class="page-nav-disabled">← Previous</span>'
    )
    center_cell = f'<a href={quoteattr(contents_rel_href)}>Contents</a>' if contents_rel_href else ""
    right_cell = (
        f'<a href={quoteattr(next_href)}>Next →</a>'
        if next_href
        else '<span class="page-nav-disabled">Next →</span>'
    )
    return (
        '  <table class="page-nav" role="navigation" aria-label="Page navigation">\n'
        "    <tr>\n"
        f'      <td class="page-nav-left">{left_cell}</td>\n'
        f'      <td class="page-nav-center">{center_cell}</td>\n'
        f'      <td class="page-nav-right">{right_cell}</td>\n'
        "    </tr>\n"
        "  </table>\n"
    )


@dataclass
class _ItemPlan:
    """How one item's content is laid out across its page(s)."""

    main_inner: str = ""  # text chapters: XHTML shown on the item's first page
    has_h1: bool = False
    inline_notes: str = ""  # audio: transcript XHTML shown under the player
    description: str = ""  # video/image: caption shown under the media
    extra: list[str] = field(default_factory=list)  # XHTML for continuation pages


def _plan_item(config: BookConfig, item: MediaItem) -> _ItemPlan:
    fixed = config.layout == "fixed"
    if item.kind == "text":
        inner = item.html_body or markdown_to_xhtml(item.text_content)
        has_h1 = bool(re.search(r"<h1[\s>]", inner, re.IGNORECASE))
        chunks = _paginate_for_layout(config, inner, first_page_extra=60 if has_h1 else 0)
        return _ItemPlan(main_inner=chunks[0], has_h1=has_h1, extra=chunks[1:])

    if not item.description:
        return _ItemPlan()
    if item.kind == "audio":
        notes = markdown_to_xhtml(item.description)
        if not fixed:
            return _ItemPlan(inline_notes=notes)
        # The player card fills a fixed page, so the transcript follows on its own pages.
        budget = _text_page_budgets(config)[1]
        return _ItemPlan(extra=paginate_xhtml(notes, budget, budget))

    description = item.description.strip()
    if fixed and (len(description) > 110 or "\n" in description):
        budget = _text_page_budgets(config)[1]
        first_line = description.splitlines()[0]
        teaser = first_line[:109].rstrip() + "…"
        return _ItemPlan(
            description=teaser,
            extra=paginate_xhtml(markdown_to_xhtml(description), budget, budget),
        )
    return _ItemPlan(description=description)


def _render_continuation_page_xhtml(
    config: BookConfig,
    item: MediaItem,
    part: int,
    total_parts: int,
    inner_html: str,
    prev_href: Optional[str],
    next_href: Optional[str],
    contents_rel_href: Optional[str],
) -> str:
    nav_html = _render_in_page_nav(prev_href, next_href, contents_rel_href) if config.in_page_nav else ""
    body = (
        f'<section class="doc-page text-chapter" aria-label={quoteattr(item.title)}>\n'
        f"{_continued_kicker(item.title, part, total_parts)}"
        f"{inner_html}\n"
        f"{nav_html}"
        "</section>"
    )
    return _xhtml_document(config.language, item.title, "../styles/book.css", body, config.layout)


def _render_item_page_xhtml(
    config: BookConfig,
    item: MediaItem,
    plan: _ItemPlan,
    total_items: int,
    media_rel_href: Optional[str],
    thumb_rel_href: Optional[str],
    subtitle_entries: list[tuple[str, str, str]],
    prev_href: Optional[str],
    next_href: Optional[str],
    contents_rel_href: Optional[str],
) -> str:
    nav_html = _render_in_page_nav(prev_href, next_href, contents_rel_href) if config.in_page_nav else ""
    specs_text = _item_specs_text(item, include_section=False)
    section_html = (
        f'    <p class="media-section-kicker">{escape(item.section)}</p>\n' if item.section else ""
    )
    specs_html = f'    <p class="media-specs">{escape(specs_text)}</p>\n' if specs_text else ""

    if item.kind == "video":
        assert media_rel_href is not None
        width_attr = ""
        height_attr = ""
        cls_attr = ""
        if item.final_probe and item.final_probe.width > 0 and item.final_probe.height > 0:
            width_attr = f' width="{item.final_probe.width}"'
            height_attr = f' height="{item.final_probe.height}"'
            if config.layout == "reflowable" and item.final_probe.height > item.final_probe.width:
                cls_attr = ' class="media-portrait"'
        poster_attr = f" poster={quoteattr(thumb_rel_href)}" if thumb_rel_href else ""
        loop_attr = ' loop="loop" muted="muted"' if item.is_animated_loop else ""
        tracks_html = "".join(
            f'      <track kind="subtitles" src={quoteattr(href)} '
            f'srclang={quoteattr(lang)} label={quoteattr(label)} />\n'
            for href, lang, label in subtitle_entries
        )
        desc_html = (
            f'    <p class="media-description">{escape(plan.description)}</p>\n' if plan.description else ""
        )
        body = (
            f'<section class="media-page" aria-label={quoteattr(item.title)}>\n'
            '  <div class="media-stage">\n'
            f"    <video{cls_attr} src={quoteattr(media_rel_href)}{poster_attr}"
            f'{width_attr}{height_attr} controls="controls" playsinline="playsinline"{loop_attr} preload="none">\n'
            f"{tracks_html}"
            '      <p class="media-fallback">Your reader does not support HTML5 MP4 video playback.</p>\n'
            "    </video>\n"
            "  </div>\n"
            '  <div class="media-meta">\n'
            f"{section_html}"
            f'    <h1 class="media-title"><span class="media-counter">{item.index:02d}/{total_items:02d}</span>'
            f"{escape(item.title)}</h1>\n"
            f"{specs_html}{desc_html}"
            "  </div>\n"
            f"{nav_html}"
            "</section>"
        )
    elif item.kind == "audio":
        assert media_rel_href is not None
        art_html = (
            f'    <img class="audio-art" src={quoteattr(thumb_rel_href)} alt={quoteattr(item.title)} />\n'
            if thumb_rel_href
            else ""
        )
        notes_html = (
            f'  <div class="audio-notes doc-page">\n{plan.inline_notes}\n  </div>\n'
            if plan.inline_notes
            else ""
        )
        mo_id = f"mo-{item.index:03d}"
        body = (
            f'<section id={quoteattr(mo_id)} class="audio-page" aria-label={quoteattr(item.title)}>\n'
            '  <div class="audio-card">\n'
            f"{art_html}"
            f"{section_html}"
            f'    <h1 class="media-title"><span class="media-counter">{item.index:02d}/{total_items:02d}</span>'
            f"{escape(item.title)}</h1>\n"
            f"{specs_html}"
            '    <div class="audio-player-wrap">\n'
            f'      <audio src={quoteattr(media_rel_href)} controls="controls" preload="none">\n'
            '        <p class="media-fallback">Your reader does not support HTML5 audio playback.</p>\n'
            "      </audio>\n"
            "    </div>\n"
            "  </div>\n"
            f"{notes_html}"
            f"{nav_html}"
            "</section>"
        )
    elif item.kind == "image":
        assert media_rel_href is not None
        width_attr = ""
        height_attr = ""
        cls_attr = ""
        if item.final_probe and item.final_probe.width > 0 and item.final_probe.height > 0:
            width_attr = f' width="{item.final_probe.width}"'
            height_attr = f' height="{item.final_probe.height}"'
            if config.layout == "reflowable" and item.final_probe.height > item.final_probe.width:
                cls_attr = ' class="media-portrait"'
        desc_html = (
            f'    <p class="media-description">{escape(plan.description)}</p>\n' if plan.description else ""
        )
        body = (
            f'<section class="media-page" aria-label={quoteattr(item.title)}>\n'
            '  <div class="media-stage">\n'
            f"    <img{cls_attr} src={quoteattr(media_rel_href)} alt={quoteattr(item.title)}"
            f"{width_attr}{height_attr} />\n"
            "  </div>\n"
            '  <div class="media-meta">\n'
            f"{section_html}"
            f'    <h1 class="media-title"><span class="media-counter">{item.index:02d}/{total_items:02d}</span>'
            f"{escape(item.title)}</h1>\n"
            f"{specs_html}{desc_html}"
            "  </div>\n"
            f"{nav_html}"
            "</section>"
        )
    else:  # text / html
        inner_html = plan.main_inner
        has_h1 = plan.has_h1
        heading_html = (
            ""
            if has_h1
            else (
                f"{section_html}"
                f'  <h1><span class="media-counter">{item.index:02d}/{total_items:02d}</span>'
                f"{escape(item.title)}</h1>\n"
            )
        )
        body = (
            f'<section class="doc-page text-chapter" aria-label={quoteattr(item.title)}>\n'
            f"{heading_html}"
            f"{specs_html}"
            f"{inner_html}\n"
            f"{nav_html}"
            "</section>"
        )

    return _xhtml_document(config.language, item.title, "../styles/book.css", body, config.layout)


def _render_smil_xml(idx: str, audio_rel_href: str, duration: float) -> str:
    end_clock = format_smil_clock(max(duration, 0.1))
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<smil xmlns="http://www.w3.org/ns/SMIL" '
        'xmlns:epub="http://www.idpf.org/2007/ops" version="3.0">\n'
        "  <body>\n"
        f'    <seq id="seq-{idx}" epub:textref="../pages/item_{idx}.xhtml">\n'
        f'      <par id="par-{idx}">\n'
        f'        <text src="../pages/item_{idx}.xhtml#mo-{idx}" />\n'
        f'        <audio src={quoteattr(audio_rel_href)} clipBegin="0:00:00.000" clipEnd={quoteattr(end_clock)} />\n'
        "      </par>\n"
        "    </seq>\n"
        "  </body>\n"
        "</smil>\n"
    )


def book_identifier(config: BookConfig) -> str:
    """Return dc:identifier: the configured one, or a UUID derived from the book's metadata.

    Deriving it keeps the identifier stable across rebuilds, so a reader app replaces
    the earlier copy of the book instead of adding a duplicate.
    """
    if config.identifier:
        return config.identifier
    seed = "\x1f".join([
        config.title,
        config.author,
        config.language,
        config.collection_name,
        "" if config.collection_position is None else str(config.collection_position),
    ])
    return f"urn:uuid:{uuid.uuid5(_IDENTIFIER_NAMESPACE, seed)}"


def split_into_volumes(
    config: BookConfig,
    max_epub_mb: float,
    warnings: Optional[list[str]] = None,
) -> list[BookConfig]:
    """Partition processed items into <= max_epub_mb volumes with EPUB 3 series metadata.

    Items are never split, so one that is larger than the cap gets a volume to itself
    and is reported in `warnings`. Volume numbers continue from `collection_position`.
    """
    if max_epub_mb <= 0 or not config.items:
        return [config]

    overhead_bytes = 2 * 1024 * 1024
    max_bytes = max(int(max_epub_mb * 1024 * 1024) - overhead_bytes, 1)

    buckets: list[list[MediaItem]] = []
    current: list[MediaItem] = []
    current_bytes = 0

    for item in config.items:
        item_bytes = 0
        if item.processed_path and item.processed_path.is_file():
            item_bytes += item.processed_path.stat().st_size
        if item.thumbnail_path and item.thumbnail_path.is_file():
            item_bytes += item.thumbnail_path.stat().st_size
        for asset in item.bundled_assets:
            if asset.processed_path.is_file():
                item_bytes += asset.processed_path.stat().st_size

        if item_bytes > max_bytes and warnings is not None:
            warnings.append(
                f"{item.source_path.name} is {item_bytes / (1024 * 1024):.0f} MB, larger than the "
                f"--max-epub-mb {max_epub_mb:g} cap; its volume will exceed the cap "
                "(use --compression to shrink it)."
            )
        if current and (current_bytes + item_bytes > max_bytes):
            buckets.append(current)
            current = [item]
            current_bytes = item_bytes
        else:
            current.append(item)
            current_bytes += item_bytes

    if current:
        buckets.append(current)

    if len(buckets) <= 1:
        return [config]

    total_vols = len(buckets)
    series_name = config.collection_name or config.title
    first_position = config.collection_position or 1
    volumes: list[BookConfig] = []

    for vol_idx, bucket in enumerate(buckets, start=1):
        reindexed: list[MediaItem] = []
        for new_i, item in enumerate(bucket, start=1):
            cloned = copy.copy(item)
            cloned.index = new_i
            reindexed.append(cloned)

        volumes.append(
            replace(
                config,
                title=f"{config.title} — Vol. {vol_idx}",
                about_markdown=config.about_markdown if vol_idx == 1 else "",
                contact_markdown=config.contact_markdown,
                collection_name=series_name,
                collection_position=first_position + vol_idx - 1,
                volume_total=total_vols,
                items=reindexed,
            )
        )

    return volumes


def build_epub(
    config: BookConfig,
    output_path: Path,
    generated_cover_path: Optional[Path] = None,
) -> Path:
    """Assemble all processed items, covers, TOC, subtitles, SMIL overlays, and assets into EPUB 3."""
    if not config.items:
        raise ValueError("Cannot build an EPUB with zero items.")

    output_path = output_path.resolve()
    output_path.parent.mkdir(parents=True, exist_ok=True)

    # Resolve cover image
    cover_src: Optional[Path] = None
    cover_href: Optional[str] = None
    cover_media_type: Optional[str] = None
    full_artwork_cover = False

    if config.cover_image is not None:
        cover_src = config.cover_image
        cover_ext = cover_src.suffix.lower() or ".jpg"
        cover_href = f"posters/cover{cover_ext}"
        cover_media_type = _image_media_type(cover_src)
    elif generated_cover_path is not None and generated_cover_path.is_file():
        cover_src = generated_cover_path
        cover_ext = cover_src.suffix.lower() or ".png"
        cover_href = f"posters/cover{cover_ext}"
        cover_media_type = _image_media_type(cover_src)
        full_artwork_cover = True
    else:
        first_thumb = next((it.thumbnail_path for it in config.items if it.thumbnail_path and it.thumbnail_path.is_file()), None)
        if first_thumb is not None:
            cover_src = first_thumb
            cover_ext = cover_src.suffix.lower() or ".jpg"
            cover_href = f"posters/cover{cover_ext}"
            cover_media_type = _image_media_type(cover_src)

    # Map thumbnails (posters/album art/image thumbs) for TOC and pages
    thumb_href_by_idx: dict[int, str] = {}
    thumb_files_to_write: list[tuple[Path, str, str, str]] = []  # (src, zip_entry, href, mime)
    for item in config.items:
        if item.thumbnail_path and item.thumbnail_path.is_file():
            idx = f"{item.index:03d}"
            ext = item.thumbnail_path.suffix.lower() or ".jpg"
            href = f"posters/item_{idx}{ext}"
            thumb_href_by_idx[item.index] = href
            thumb_files_to_write.append(
                (item.thumbnail_path, f"OEBPS/{href}", href, _image_media_type(item.thumbnail_path))
            )

    contents_pages = _build_contents_pages(config, thumb_href_by_idx)
    # Landmarks may only point at spine pages; without a Contents page there is no toc landmark.
    toc_landmark_href = contents_pages[0][1] if contents_pages else None
    contents_rel_from_pages = f"../{contents_pages[0][1]}" if contents_pages else None

    # Section divider pages
    raw_groups = _group_items_by_section(config.items)
    has_sections = len(raw_groups) > 1 or (raw_groups and raw_groups[0][0] is not None)
    section_pages: list[tuple[str, str, str]] = []
    section_groups_for_nav: list[tuple[Optional[str], list[MediaItem], Optional[str]]] = []
    section_before_item: dict[int, str] = {}

    if has_sections:
        for sec_idx, (sec_name, sec_items) in enumerate(raw_groups, start=1):
            sec_id = f"section-{sec_idx:03d}"
            sec_href = f"pages/section_{sec_idx:03d}.xhtml"
            sec_xhtml = _render_section_divider_xhtml(
                config, sec_idx, sec_name or "General", len(sec_items)
            )
            section_pages.append((sec_id, sec_href, sec_xhtml))
            section_groups_for_nav.append((sec_name, sec_items, sec_href))
            section_before_item[sec_items[0].index] = sec_id
    else:
        section_groups_for_nav.append((None, config.items, None))

    # Page plan: fixed-layout text can need several pages per item or document.
    plans = {item.index: _plan_item(config, item) for item in config.items}
    part_names = {
        item.index: [
            _part_name(f"item_{item.index:03d}", part)
            for part in range(1, len(plans[item.index].extra) + 2)
        ]
        for item in config.items
    }
    page_chain = [name for item in config.items for name in part_names[item.index]]
    about_pages = (
        _render_doc_pages(config, "About", config.about_markdown, "frontmatter", "about", "about-page")
        if config.about_markdown
        else []
    )
    contact_pages = (
        _render_doc_pages(config, "Contact", config.contact_markdown, "backmatter", "contact", "contact-page")
        if config.contact_markdown
        else []
    )

    # Spine order
    spine_order: list[str] = ["cover-page"]
    spine_order.extend(page_id for page_id, _href, _xhtml in about_pages)
    for manifest_id, _href, _xhtml in contents_pages:
        spine_order.append(manifest_id)
    for item in config.items:
        if item.index in section_before_item:
            spine_order.append(section_before_item[item.index])
        spine_order.extend(
            _part_id(f"page-{item.index:03d}", part)
            for part in range(1, len(part_names[item.index]) + 1)
        )
    spine_order.extend(page_id for page_id, _href, _xhtml in contact_pages)

    # Prepare per-item media, subtitles, SMIL overlays, bundled HTML assets, and XHTML pages
    media_files_to_write: list[tuple[Path, str, str, str, int]] = []  # (src, zip_entry, id, href, compress)
    media_manifest_entries: list[tuple[str, str, str]] = []  # (id, href, mime)
    subtitle_files_to_write: list[tuple[Path, str]] = []
    smil_entries: list[tuple[str, str, str, float]] = []  # (smil_id, smil_href, smil_xml, dur)
    smil_by_page_idx: dict[int, str] = {}
    bundled_written: set[str] = set()
    rendered_pages: list[tuple[str, str]] = []

    total = len(config.items)
    for pos, item in enumerate(config.items):
        idx = f"{item.index:03d}"
        media_rel_href: Optional[str] = None

        if item.kind == "video":
            assert item.processed_path is not None and item.processed_path.is_file()
            m_href = f"videos/item_{idx}.mp4"
            media_rel_href = f"../{m_href}"
            media_manifest_entries.append((f"video-{idx}", m_href, "video/mp4"))
            media_files_to_write.append(
                (item.processed_path, f"OEBPS/{m_href}", f"video-{idx}", m_href, zipfile.ZIP_STORED)
            )
        elif item.kind == "audio":
            assert item.processed_path is not None and item.processed_path.is_file()
            ext = item.processed_path.suffix.lower() or ".mp3"
            m_href = f"audio/item_{idx}{ext}"
            media_rel_href = f"../{m_href}"
            mime = item.mime_type or ("audio/mpeg" if ext == ".mp3" else "audio/mp4")
            media_manifest_entries.append((f"audio-{idx}", m_href, mime))
            media_files_to_write.append(
                (item.processed_path, f"OEBPS/{m_href}", f"audio-{idx}", m_href, zipfile.ZIP_STORED)
            )
            if config.enable_smil and item.final_probe and item.final_probe.duration > 0:
                smil_id = f"smil-{idx}"
                smil_href = f"smil/item_{idx}.smil"
                smil_xml = _render_smil_xml(idx, media_rel_href, item.final_probe.duration)
                smil_entries.append((smil_id, smil_href, smil_xml, item.final_probe.duration))
                smil_by_page_idx[item.index] = smil_id
        elif item.kind == "image":
            assert item.processed_path is not None and item.processed_path.is_file()
            ext = item.processed_path.suffix.lower() or ".jpg"
            m_href = f"images/item_{idx}{ext}"
            media_rel_href = f"../{m_href}"
            mime = item.mime_type or _image_media_type(item.processed_path)
            compress = zipfile.ZIP_DEFLATED if ext == ".svg" else zipfile.ZIP_STORED
            media_manifest_entries.append((f"image-{idx}", m_href, mime))
            media_files_to_write.append(
                (item.processed_path, f"OEBPS/{m_href}", f"image-{idx}", m_href, compress)
            )

        # Subtitles (video)
        sub_entries_rel: list[tuple[str, str, str]] = []
        for t_idx, track in enumerate(item.subtitles, start=1):
            vtt_src = track.processed_vtt_path or track.source_path
            safe_lang = re.sub(r"[^a-zA-Z0-9_-]", "", track.lang) or "und"
            sub_id = f"sub-{idx}-{t_idx}"
            sub_href = f"subtitles/item_{idx}_{t_idx}_{safe_lang}.vtt"
            media_manifest_entries.append((sub_id, sub_href, "text/vtt"))
            subtitle_files_to_write.append((vtt_src, f"OEBPS/{sub_href}"))
            sub_entries_rel.append((f"../{sub_href}", track.lang, track.label))

        # Local assets bundled from HTML chapters
        for a_idx, asset in enumerate(item.bundled_assets, start=1):
            if asset.zip_href in bundled_written:
                continue
            bundled_written.add(asset.zip_href)
            a_id = f"asset-{idx}-{a_idx}"
            compress = zipfile.ZIP_DEFLATED if asset.zip_href.endswith(".svg") else zipfile.ZIP_STORED
            media_manifest_entries.append((a_id, asset.zip_href, asset.mime_type))
            media_files_to_write.append(
                (asset.processed_path, f"OEBPS/{asset.zip_href}", a_id, asset.zip_href, compress)
            )

        thumb_rel = f"../{thumb_href_by_idx[item.index]}" if item.index in thumb_href_by_idx else None
        plan = plans[item.index]
        names = part_names[item.index]
        chain_pos = page_chain.index(names[0])

        def _neighbours(offset: int) -> tuple[Optional[str], Optional[str]]:
            at = chain_pos + offset
            return (
                page_chain[at - 1] if at > 0 else None,
                page_chain[at + 1] if at + 1 < len(page_chain) else None,
            )

        prev_href, next_href = _neighbours(0)
        page_xhtml = _render_item_page_xhtml(
            config=config,
            item=item,
            plan=plan,
            total_items=total,
            media_rel_href=media_rel_href,
            thumb_rel_href=thumb_rel,
            subtitle_entries=sub_entries_rel,
            prev_href=prev_href,
            next_href=next_href,
            contents_rel_href=contents_rel_from_pages,
        )
        rendered_pages.append((f"OEBPS/pages/{names[0]}", page_xhtml))
        for part, inner_html in enumerate(plan.extra, start=2):
            part_prev, part_next = _neighbours(part - 1)
            rendered_pages.append((
                f"OEBPS/pages/{names[part - 1]}",
                _render_continuation_page_xhtml(
                    config, item, part, len(names), inner_html,
                    part_prev, part_next, contents_rel_from_pages,
                ),
            ))

    # Build OPF 3.0 package document
    modified = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    meta_lines = [
        f'    <dc:identifier id="book-id">{escape(book_identifier(config))}</dc:identifier>',
        f"    <dc:title>{escape(config.title)}</dc:title>",
        f"    <dc:language>{escape(config.language)}</dc:language>",
        f'    <meta property="dcterms:modified">{modified}</meta>',
    ]
    if config.author:
        meta_lines.append(f"    <dc:creator>{escape(config.author)}</dc:creator>")
    if config.subtitle:
        meta_lines.append(f"    <dc:description>{escape(config.subtitle)}</dc:description>")
    if config.publisher:
        meta_lines.append(f"    <dc:publisher>{escape(config.publisher)}</dc:publisher>")
    if config.date:
        meta_lines.append(f"    <dc:date>{escape(config.date)}</dc:date>")
    if config.rights:
        meta_lines.append(f"    <dc:rights>{escape(config.rights)}</dc:rights>")
    for subj in config.subjects:
        meta_lines.append(f"    <dc:subject>{escape(subj)}</dc:subject>")

    if config.collection_name:
        meta_lines.append(
            f'    <meta property="belongs-to-collection" id="collection-id">'
            f"{escape(config.collection_name)}</meta>"
        )
        meta_lines.append('    <meta refines="#collection-id" property="collection-type">series</meta>')
        if config.collection_position is not None:
            meta_lines.append(
                f'    <meta refines="#collection-id" property="group-position">'
                f"{config.collection_position}</meta>"
            )

    # SMIL Media Overlays duration metadata
    if smil_entries:
        total_smil_dur = sum(dur for _, _, _, dur in smil_entries)
        for smil_id, _href, _xml, dur in smil_entries:
            meta_lines.append(
                f'    <meta property="media:duration" refines="#{smil_id}">'
                f"{format_smil_clock(dur)}</meta>"
            )
        meta_lines.append(
            f'    <meta property="media:duration">{format_smil_clock(total_smil_dur)}</meta>'
        )
        meta_lines.append(
            '    <meta property="media:active-class">-epub-media-overlay-active</meta>'
        )

    # Accessibility metadata
    has_visual = any(it.kind in ("video", "image") for it in config.items)
    has_audio = any(
        it.kind == "audio" or (it.kind == "video" and it.final_probe and it.final_probe.has_audio)
        for it in config.items
    )
    has_captions = any(it.subtitles for it in config.items)
    meta_lines.append('    <meta property="schema:accessMode">textual</meta>')
    if has_visual:
        meta_lines.append('    <meta property="schema:accessMode">visual</meta>')
    if has_audio:
        meta_lines.append('    <meta property="schema:accessMode">auditory</meta>')
    meta_lines.append('    <meta property="schema:accessibilityFeature">tableOfContents</meta>')
    if has_captions:
        meta_lines.append('    <meta property="schema:accessibilityFeature">captions</meta>')
    if smil_entries:
        meta_lines.append('    <meta property="schema:accessibilityFeature">synchronizedAudioText</meta>')
    has_motion = any(
        it.kind == "video" or (it.kind == "image" and it.final_probe and it.final_probe.is_animated)
        for it in config.items
    )
    # Video and animation are not analysed for flashing, so no claim is made about them.
    hazard = "unknown" if has_motion else "none"
    meta_lines.append(f'    <meta property="schema:accessibilityHazard">{hazard}</meta>')

    prefixes = ["schema: http://schema.org/"]
    if config.layout == "fixed":
        prefixes.append("rendition: http://www.idpf.org/vocab/rendition/#")
        meta_lines.extend([
            '    <meta property="rendition:layout">pre-paginated</meta>',
            '    <meta property="rendition:orientation">landscape</meta>',
            '    <meta property="rendition:spread">none</meta>',
        ])
    package_prefix = f' prefix="{" ".join(prefixes)}"'

    manifest_lines = [
        '    <item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav" />',
        '    <item id="style" href="styles/book.css" media-type="text/css" />',
        '    <item id="cover-page" href="cover.xhtml" media-type="application/xhtml+xml" />',
    ]
    if cover_href and cover_media_type:
        manifest_lines.append(
            f'    <item id="cover-image" href={quoteattr(cover_href)} '
            f'media-type={quoteattr(cover_media_type)} properties="cover-image" />'
        )
    for page_id, href, _xhtml in about_pages + contact_pages:
        manifest_lines.append(
            f'    <item id={quoteattr(page_id)} href={quoteattr(href)} '
            'media-type="application/xhtml+xml" />'
        )
    for manifest_id, href, _xhtml in contents_pages:
        manifest_lines.append(
            f'    <item id={quoteattr(manifest_id)} href={quoteattr(href)} '
            'media-type="application/xhtml+xml" />'
        )
    for manifest_id, href, _xhtml in section_pages:
        manifest_lines.append(
            f'    <item id={quoteattr(manifest_id)} href={quoteattr(href)} '
            'media-type="application/xhtml+xml" />'
        )
    for item in config.items:
        idx = f"{item.index:03d}"
        mo_attr = (
            f' media-overlay={quoteattr(smil_by_page_idx[item.index])}'
            if item.index in smil_by_page_idx
            else ""
        )
        manifest_lines.append(
            f'    <item id="page-{idx}" href="pages/item_{idx}.xhtml" '
            f'media-type="application/xhtml+xml"{mo_attr} />'
        )
        for part in range(2, len(part_names[item.index]) + 1):
            manifest_lines.append(
                f'    <item id="{_part_id(f"page-{idx}", part)}" '
                f'href="pages/{part_names[item.index][part - 1]}" '
                'media-type="application/xhtml+xml" />'
            )
    for smil_id, smil_href, _smil_xml, _dur in smil_entries:
        manifest_lines.append(
            f'    <item id={quoteattr(smil_id)} href={quoteattr(smil_href)} '
            'media-type="application/smil+xml" />'
        )
    for idx_i, (_src, _z, href, mime) in enumerate(thumb_files_to_write, start=1):
        manifest_lines.append(
            f'    <item id="thumb-{idx_i:03d}" href={quoteattr(href)} media-type={quoteattr(mime)} />'
        )
    for m_id, m_href, m_mime in media_manifest_entries:
        manifest_lines.append(
            f'    <item id={quoteattr(m_id)} href={quoteattr(m_href)} media-type={quoteattr(m_mime)} />'
        )

    template_faces = design_for(config).template.embed if config.embed_fonts else ()
    for face_no, face in enumerate(template_faces, start=1):
        manifest_lines.append(
            f'    <item id="font-{face_no}" href="fonts/{face.file_name}" media-type="font/ttf" />'
        )

    spine_lines = [f'    <itemref idref={quoteattr(idref)} />' for idref in spine_order]
    opf_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        f'<package xmlns="http://www.idpf.org/2007/opf" version="3.0" '
        f'unique-identifier="book-id"{package_prefix}>\n'
        '  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">\n'
        + "\n".join(meta_lines)
        + "\n  </metadata>\n"
        "  <manifest>\n"
        + "\n".join(manifest_lines)
        + "\n  </manifest>\n"
        "  <spine>\n"
        + "\n".join(spine_lines)
        + "\n  </spine>\n"
        "</package>\n"
    )

    design = design_for(config)
    css_text = render_css(
        design, config.layout, config.in_page_nav,
        book_type=config.book_type, embed_fonts=config.embed_fonts,
    )
    font_faces = design.template.embed if config.embed_fonts else ()
    cover_xhtml = _render_cover_xhtml(config, cover_href, full_artwork_cover=full_artwork_cover)
    nav_xhtml = _render_nav_xhtml(config, toc_landmark_href, section_groups_for_nav)

    tmp_output = output_path.with_suffix(output_path.suffix + ".tmp")
    try:
        with zipfile.ZipFile(tmp_output, "w") as zf:
            mime_info = zipfile.ZipInfo("mimetype")
            mime_info.compress_type = zipfile.ZIP_STORED
            zf.writestr(mime_info, MIMETYPE_BYTES)

            zf.writestr("META-INF/container.xml", CONTAINER_XML.encode("utf-8"), zipfile.ZIP_DEFLATED)
            if config.layout == "fixed":
                zf.writestr(
                    "META-INF/com.apple.ibooks.display-options.xml",
                    IBOOKS_DISPLAY_OPTIONS_FIXED.encode("utf-8"),
                    zipfile.ZIP_DEFLATED,
                )
            elif font_faces:
                zf.writestr(
                    "META-INF/com.apple.ibooks.display-options.xml",
                    IBOOKS_DISPLAY_OPTIONS_FONTS.encode("utf-8"),
                    zipfile.ZIP_DEFLATED,
                )
            zf.writestr("OEBPS/content.opf", opf_xml.encode("utf-8"), zipfile.ZIP_DEFLATED)
            zf.writestr("OEBPS/styles/book.css", css_text.encode("utf-8"), zipfile.ZIP_DEFLATED)
            zf.writestr("OEBPS/cover.xhtml", cover_xhtml.encode("utf-8"), zipfile.ZIP_DEFLATED)
            zf.writestr("OEBPS/nav.xhtml", nav_xhtml.encode("utf-8"), zipfile.ZIP_DEFLATED)

            for _page_id, href, xhtml in about_pages + contact_pages:
                zf.writestr(f"OEBPS/{href}", xhtml.encode("utf-8"), zipfile.ZIP_DEFLATED)
            for _manifest_id, href, xhtml in contents_pages:
                zf.writestr(f"OEBPS/{href}", xhtml.encode("utf-8"), zipfile.ZIP_DEFLATED)
            for _sec_id, sec_href, sec_xhtml in section_pages:
                zf.writestr(f"OEBPS/{sec_href}", sec_xhtml.encode("utf-8"), zipfile.ZIP_DEFLATED)

            if cover_src and cover_href:
                zf.write(cover_src, f"OEBPS/{cover_href}", compress_type=zipfile.ZIP_STORED)

            for src, zip_entry, _href, _mime in thumb_files_to_write:
                compress = zipfile.ZIP_DEFLATED if zip_entry.endswith(".svg") else zipfile.ZIP_STORED
                zf.write(src, zip_entry, compress_type=compress)

            for vtt_src, zip_entry in subtitle_files_to_write:
                zf.write(vtt_src, zip_entry, compress_type=zipfile.ZIP_DEFLATED)

            for _smil_id, smil_href, smil_xml, _dur in smil_entries:
                zf.writestr(f"OEBPS/{smil_href}", smil_xml.encode("utf-8"), zipfile.ZIP_DEFLATED)

            for page_entry, page_xhtml in rendered_pages:
                zf.writestr(page_entry, page_xhtml.encode("utf-8"), zipfile.ZIP_DEFLATED)

            if font_faces:
                documents = [cover_xhtml, nav_xhtml, *(x for _e, x in rendered_pages)]
                documents += [x for _i, _h, x in contents_pages + section_pages + about_pages + contact_pages]
                characters = _characters_used(documents)
                for face in font_faces:
                    zf.writestr(
                        f"OEBPS/fonts/{face.file_name}",
                        subset_font(face.family, face.weight, face.italic, characters),
                        zipfile.ZIP_DEFLATED,
                    )

            for src, zip_entry, _m_id, _m_href, compress in media_files_to_write:
                zf.write(src, zip_entry, compress_type=compress)
    except BaseException:
        tmp_output.unlink(missing_ok=True)
        raise

    tmp_output.replace(output_path)
    return output_path
