"""Markdown to XHTML5: CommonMark with tables, strikethrough and bare-URL links.

Rendering uses markdown-it-py and passes the result through the same sanitizer as HTML
chapters, so raw HTML inside Markdown is cleaned and the output is always well-formed.
"""

from __future__ import annotations

import re
from typing import Callable, Optional

from markdown_it import MarkdownIt

from .html_ingest import html_to_xhtml_fragment

_FENCE_RE = re.compile(r"^(`{3,}|~{3,})")
_ATX_H1_RE = re.compile(r"^ {0,3}#\s+\S")


_renderer = MarkdownIt("commonmark", {"html": True, "linkify": True}).enable(
    ["table", "strikethrough", "linkify"]
)


def _drop_unbundled_image(src: str) -> Optional[str]:
    compact = "".join(src.split())
    return compact if compact.lower().startswith("data:image/") else None


def markdown_to_xhtml(
    md_text: str,
    image_rewriter: Optional[Callable[[str], Optional[str]]] = None,
    warn: Optional[Callable[[str], None]] = None,
) -> str:
    """Render Markdown as a sanitized XHTML5 fragment.

    `image_rewriter` maps an image URL to its href inside the EPUB, or None to drop the
    image. Without one, only inline `data:image/` images survive, because nothing else
    would be present in the package.
    """
    html = _renderer.render(md_text)
    _title, body, _words = html_to_xhtml_fragment(
        html, image_rewriter=image_rewriter or _drop_unbundled_image, warn=warn
    )
    return body


def markdown_has_h1(md_text: str) -> bool:
    """True when the Markdown has a level-1 ATX heading outside fenced code blocks."""
    fence: Optional[str] = None
    for line in md_text.splitlines():
        stripped = line.strip()
        marker = _FENCE_RE.match(stripped)
        if marker:
            token = marker.group(1)
            if fence is None:
                fence = token[0]
            elif token[0] == fence:
                fence = None
            continue
        if fence is None and _ATX_H1_RE.match(line):
            return True
    return False
