"""Normalize HTML/HTM/XHTML chapters into strictly valid XHTML5 and collect local assets."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import unquote

from .models import IMAGE_EXTS
from .xmlutil import escape, quoteattr

_VOID_TAGS = frozenset({
    "area", "base", "br", "col", "embed", "hr", "img", "input",
    "link", "meta", "param", "source", "track", "wbr",
})

# Elements whose whole subtree is dropped.
_SKIP_SUBTREE_TAGS = frozenset({
    "script", "style", "noscript", "iframe", "object", "svg", "math", "template",
})

# Elements that may legally appear inside <head>; anything else implicitly ends the head.
_HEAD_CONTENT_TAGS = frozenset({"title", "meta", "link", "base"}) | _SKIP_SUBTREE_TAGS

_ALLOWED_TAGS = frozenset({
    "a", "abbr", "article", "aside", "b", "blockquote", "br", "caption", "cite",
    "code", "col", "colgroup", "dd", "del", "details", "dfn", "div", "dl", "dt",
    "em", "figcaption", "figure", "footer", "h1", "h2", "h3", "h4", "h5", "h6",
    "header", "hr", "i", "img", "ins", "kbd", "li", "main", "mark", "nav", "ol",
    "p", "pre", "q", "s", "samp", "section", "small", "span", "strong", "sub",
    "summary", "sup", "table", "tbody", "td", "tfoot", "th", "thead", "time",
    "tr", "u", "ul", "wbr",
})

_BOOLEAN_ATTRS = frozenset({"open", "hidden", "disabled", "controls", "loop", "muted", "reversed"})
_DROPPED_ATTRS = frozenset({"style", "srcset", "sizes"})
_XML_ATTR_NAME_RE = re.compile(r"^[a-z_][a-z0-9_.-]*$")

_SCHEME_RE = re.compile(r"^([a-zA-Z][a-zA-Z0-9+.-]*):")
_URL_NOISE_RE = re.compile(r"[\x00-\x20]+")
_SAFE_LINK_SCHEMES = frozenset({"http", "https", "mailto", "tel"})

# HTML lets these end tags be omitted: opening <key> closes an open element from <value>.
_BLOCK_TAGS = frozenset({
    "article", "aside", "blockquote", "details", "div", "dl", "figure", "footer",
    "h1", "h2", "h3", "h4", "h5", "h6", "header", "hr", "main", "nav", "ol", "p",
    "pre", "section", "table", "ul",
})
_IMPLIED_END: dict[str, tuple[frozenset[str], frozenset[str]]] = {
    # opened tag -> (elements it closes, elements that stop the search)
    "li": (frozenset({"li"}), frozenset({"ul", "ol"})),
    "dt": (frozenset({"dt", "dd"}), frozenset({"dl"})),
    "dd": (frozenset({"dt", "dd"}), frozenset({"dl"})),
    "tr": (frozenset({"tr"}), frozenset({"table", "thead", "tbody", "tfoot"})),
    "td": (frozenset({"td", "th"}), frozenset({"tr", "table"})),
    "th": (frozenset({"td", "th"}), frozenset({"tr", "table"})),
}


@dataclass
class NormalizedChapter:
    """An HTML chapter reduced to an XHTML5 body fragment."""

    title: str
    body: str
    word_count: int
    warnings: list[str] = field(default_factory=list)


class _XHTMLNormalizer(HTMLParser):
    """Parse arbitrary HTML5 and emit strictly well-formed XHTML5 body markup."""

    def __init__(
        self,
        image_rewriter: Optional[Callable[[str], Optional[str]]] = None,
        warn: Optional[Callable[[str], None]] = None,
    ) -> None:
        super().__init__(convert_charrefs=True)
        self._image_rewriter = image_rewriter
        self._warn = warn or (lambda _msg: None)
        self._title_mode: Optional[str] = None  # "capture" | "skip"
        self._title_parts: list[str] = []
        self._title_done = False
        self._in_head = False
        self._skip_depth = 0
        self._has_body = False
        self._in_body = False
        self._body_parts: list[str] = []
        self._fallback_parts: list[str] = []
        self._open_stack: list[str] = []
        self.text_words: list[str] = []

    @property
    def extracted_title(self) -> str:
        return " ".join("".join(self._title_parts).split()).strip()

    @property
    def xhtml_body(self) -> str:
        return "".join(self._target()).strip()

    def _target(self) -> list[str]:
        return self._body_parts if self._has_body else self._fallback_parts

    def _emitting(self) -> bool:
        return (
            self._skip_depth == 0
            and not self._in_head
            and self._title_mode is None
            and (not self._has_body or self._in_body)
        )

    def _link_href(self, val: str) -> Optional[str]:
        """Return a safe href, or None when the link target cannot exist inside the EPUB."""
        cleaned = _URL_NOISE_RE.sub("", val)
        if cleaned.startswith("#"):
            return cleaned
        if cleaned.startswith("//"):
            return f"https:{cleaned}"
        scheme = _SCHEME_RE.match(cleaned)
        if scheme:
            return val.strip() if scheme.group(1).lower() in _SAFE_LINK_SCHEMES else None
        if cleaned:
            self._warn(f"link to '{val.strip()}' removed (target is not part of the EPUB)")
        return None

    def _sanitize_attrs(self, tag: str, attrs: list[tuple[str, Optional[str]]]) -> Optional[str]:
        """Render attributes as XHTML, or return None when the element itself must be dropped."""
        rendered: list[str] = []
        seen: set[str] = set()
        has_src = False
        for raw_name, val in attrs:
            name = raw_name.lower().strip()
            if (
                not _XML_ATTR_NAME_RE.match(name)
                or name.startswith("on")
                or name in _DROPPED_ATTRS
                or name in seen
            ):
                continue
            seen.add(name)

            if val is None:
                if name in _BOOLEAN_ATTRS:
                    rendered.append(f'{name}="{name}"')
                continue

            if tag == "img" and name == "src":
                new_src = self._image_rewriter(val) if self._image_rewriter else val
                if new_src is None:
                    return None
                val = new_src
                has_src = True
            elif tag == "a" and name == "href":
                href = self._link_href(val)
                if href is None:
                    continue
                val = href

            rendered.append(f"{name}={quoteattr(val)}")
        if tag == "img" and not has_src:
            return None
        return (" " + " ".join(rendered)) if rendered else ""

    def _close_implied(self, tag: str) -> None:
        if tag in _BLOCK_TAGS and "p" in self._open_stack:
            self._close_through("p")
        if tag in _IMPLIED_END:
            closes, stops = _IMPLIED_END[tag]
            for open_tag in reversed(self._open_stack):
                if open_tag in stops:
                    break
                if open_tag in closes:
                    self._close_through(open_tag)
                    break

    def _close_through(self, tag: str) -> None:
        while self._open_stack:
            top = self._open_stack.pop()
            self._target().append(f"</{top}>")
            if top == tag:
                break

    def _begin(self, tag: str) -> bool:
        """Handle document-structure tags; return True when the tag was consumed."""
        if self._in_head and tag not in _HEAD_CONTENT_TAGS:
            self._in_head = False
        if tag == "head":
            self._in_head = not self._has_body
            return True
        if tag == "body":
            self._in_head = False
            self._skip_depth = 0
            self._has_body = True
            self._in_body = True
            return True
        return tag == "html"

    def handle_starttag(self, tag: str, attrs: list[tuple[str, Optional[str]]]) -> None:
        tag = tag.lower()
        if self._begin(tag):
            return
        if tag in _SKIP_SUBTREE_TAGS:
            self._skip_depth += 1
            return
        if tag == "title":
            if self._skip_depth == 0:
                capture = not self._title_done and not self._in_body
                self._title_mode = "capture" if capture else "skip"
            return
        if not self._emitting() or tag not in _ALLOWED_TAGS:
            return

        attr_str = self._sanitize_attrs(tag, attrs)
        if attr_str is None:
            return
        self._close_implied(tag)
        if tag in _VOID_TAGS:
            self._target().append(f"<{tag}{attr_str} />")
        else:
            self._target().append(f"<{tag}{attr_str}>")
            self._open_stack.append(tag)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, Optional[str]]]) -> None:
        tag = tag.lower()
        if self._begin(tag) or tag in _SKIP_SUBTREE_TAGS or tag == "title":
            return
        if not self._emitting() or tag not in _ALLOWED_TAGS:
            return
        attr_str = self._sanitize_attrs(tag, attrs)
        if attr_str is None:
            return
        self._close_implied(tag)
        self._target().append(f"<{tag}{attr_str} />")

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag == "head":
            self._in_head = False
            return
        if tag == "title":
            if self._title_mode == "capture":
                self._title_done = True
            self._title_mode = None
            return
        if tag == "body":
            self._close_remaining()
            self._in_body = False
            return
        if tag in _SKIP_SUBTREE_TAGS:
            if self._skip_depth > 0:
                self._skip_depth -= 1
            return
        if not self._emitting() or tag not in _ALLOWED_TAGS or tag in _VOID_TAGS:
            return
        if tag in self._open_stack:
            self._close_through(tag)

    def handle_data(self, data: str) -> None:
        if self._title_mode == "capture":
            self._title_parts.append(data)
            return
        if not self._emitting() or not data:
            return
        self._target().append(escape(data))
        self.text_words.extend(data.split())

    def _close_remaining(self) -> None:
        while self._open_stack:
            top = self._open_stack.pop()
            self._target().append(f"</{top}>")

    def finish(self) -> None:
        self._close_remaining()


def html_to_xhtml_fragment(
    raw_html: str,
    image_rewriter: Optional[Callable[[str], Optional[str]]] = None,
    warn: Optional[Callable[[str], None]] = None,
) -> tuple[str, str, int]:
    """Sanitize an HTML string into (title, xhtml_body, word_count)."""
    parser = _XHTMLNormalizer(image_rewriter=image_rewriter, warn=warn)
    parser.feed(raw_html)
    parser.close()
    parser.finish()
    return parser.extracted_title, parser.xhtml_body, len(parser.text_words)


def make_image_rewriter(
    base_dir: Path,
    asset_root: Path,
    image_resolver: Optional[Callable[[Path], Optional[str]]],
    warn: Callable[[str], None],
) -> Callable[[str], Optional[str]]:
    """Build an <img src> rewriter that bundles local images found under asset_root.

    The rewriter returns the new href, or None when the image must be dropped: remote
    images (an EPUB has to work offline), files outside asset_root, missing files and
    files that are not images.
    """
    root = asset_root.resolve()

    def _rewrite(src: str) -> Optional[str]:
        clean = src.strip()
        compact = _URL_NOISE_RE.sub("", clean)
        if compact.lower().startswith("data:image/"):
            return compact
        if compact.startswith("//") or _SCHEME_RE.match(compact):
            warn(f"image '{clean[:120]}' removed (only local images can be bundled)")
            return None
        rel = unquote(clean.split("?", 1)[0].split("#", 1)[0])
        candidate = (base_dir / rel).resolve()
        if not candidate.is_relative_to(root):
            warn(f"image '{clean}' removed (outside the book folder)")
            return None
        if not candidate.is_file() or candidate.suffix.lower() not in IMAGE_EXTS:
            warn(f"image '{clean}' removed (file not found or not an image)")
            return None
        new_href: Optional[str] = None
        if image_resolver is not None:
            try:
                new_href = image_resolver(candidate)
            except (RuntimeError, ValueError) as exc:
                warn(f"image '{clean}' removed (could not be processed: {str(exc).splitlines()[0]})")
                return None
        if not new_href:
            warn(f"image '{clean}' removed (could not be bundled)")
            return None
        return new_href

    return _rewrite


def normalize_html_chapter(
    html_path: Path,
    image_resolver: Optional[Callable[[Path], Optional[str]]] = None,
    asset_root: Optional[Path] = None,
) -> NormalizedChapter:
    """Parse an HTML/HTM/XHTML file into a sanitized XHTML5 body fragment.

    Each local `<img src>` that resolves to an image file under `asset_root` (default:
    the HTML file's directory) is passed to `image_resolver(abs_path)` and rewritten to
    the returned EPUB href. Images that cannot be bundled and links that cannot work
    inside the EPUB are removed and reported in `warnings`.
    """
    raw_html = html_path.read_text(encoding="utf-8", errors="replace")
    warnings: list[str] = []

    def warn(msg: str) -> None:
        full = f"{html_path.name}: {msg}"
        if full not in warnings:
            warnings.append(full)

    rewriter = make_image_rewriter(
        html_path.parent, asset_root or html_path.parent, image_resolver, warn
    )
    title, body, words = html_to_xhtml_fragment(raw_html, image_rewriter=rewriter, warn=warn)
    return NormalizedChapter(title=title, body=body, word_count=words, warnings=warnings)
