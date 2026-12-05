"""Split an XHTML body fragment into pages for fixed-layout (pre-paginated) books.

A fixed-layout page has a fixed pixel height and cannot scroll, so text that does not
fit is simply cut off. No layout engine is available at build time, so block heights
are estimated from text length using deliberately pessimistic metrics for the
1280x720 `.doc-page` styles: a page may end up a little short, but should not overflow.
"""

from __future__ import annotations

import copy
import math
import re
import xml.etree.ElementTree as ET
from collections import deque
from typing import Optional

# Metrics for the fixed-layout .doc-page CSS (16px body text in a 1080px column).
_CHARS_PER_LINE = 120
_LINE_PX = 25
_PARA_GAP_PX = 12
_PRE_CHARS_PER_LINE = 125
_PRE_LINE_PX = 19
_PRE_CHROME_PX = 40
_LIST_ITEM_GAP_PX = 6
_TABLE_ROW_PX = 32
_IMAGE_PX = 384
_MIN_SPLIT_PX = 110

_HEADING_METRICS = {  # tag -> (chars per line, line height, vertical chrome)
    "h1": (60, 40, 32),
    "h2": (90, 28, 26),
    "h3": (110, 24, 20),
    "h4": (110, 24, 20),
    "h5": (110, 24, 20),
    "h6": (110, 24, 20),
}
_CONTAINER_TAGS = frozenset({
    "div", "section", "article", "main", "header", "footer", "aside", "nav", "details",
})
_TOKEN_RE = re.compile(r"\S+\s*|\s+")


def _text_len(el: ET.Element) -> int:
    return len("".join(el.itertext()))


def _lines(chars: int, per_line: int) -> int:
    return max(1, math.ceil(chars / per_line))


def _images(el: ET.Element) -> int:
    return (1 if el.tag == "img" else 0) + sum(1 for _ in el.iter("img")) - (1 if el.tag == "img" else 0)


def _inline_height(chars: int, breaks: int = 0) -> int:
    return (_lines(chars, _CHARS_PER_LINE) + breaks) * _LINE_PX + _PARA_GAP_PX


def _pre_lines(text: str) -> int:
    return sum(_lines(len(line), _PRE_CHARS_PER_LINE) for line in text.split("\n"))


def _block_height(el: ET.Element) -> int:
    tag = el.tag
    if tag == "img":
        return _IMAGE_PX
    if tag == "hr":
        return 37
    if tag in _HEADING_METRICS:
        per_line, line_px, chrome = _HEADING_METRICS[tag]
        return _lines(_text_len(el), per_line) * line_px + chrome
    if tag == "pre":
        return _pre_lines("".join(el.itertext()).rstrip("\n")) * _PRE_LINE_PX + _PRE_CHROME_PX
    if tag in ("ul", "ol"):
        return sum(_item_height(li) for li in el) + _PARA_GAP_PX
    if tag == "table":
        return sum(1 for _ in el.iter("tr")) * _TABLE_ROW_PX + 20
    if tag == "blockquote":
        return _children_height(el) + 28
    if tag in _CONTAINER_TAGS or tag == "figure":
        return _children_height(el)
    breaks = sum(1 for _ in el.iter("br"))
    return _inline_height(_text_len(el), breaks) + _images(el) * _IMAGE_PX


def _item_height(li: ET.Element) -> int:
    nested = sum(_block_height(c) for c in li if c.tag in ("ul", "ol", "pre", "table", "blockquote"))
    own = _text_len(li) - sum(_text_len(c) for c in li if c.tag in ("ul", "ol", "pre", "table", "blockquote"))
    return _lines(own, _CHARS_PER_LINE - 5) * _LINE_PX + _LIST_ITEM_GAP_PX + nested + _images(li) * _IMAGE_PX


def _children_height(el: ET.Element) -> int:
    return sum(_block_height(b) for b in _child_blocks(el))


def _child_blocks(root: ET.Element) -> list[ET.Element]:
    """Return root's children as blocks, wrapping loose text in <p>."""
    blocks: list[ET.Element] = []

    def add_text(text: Optional[str]) -> None:
        if text and text.strip():
            p = ET.Element("p")
            p.text = text.strip()
            blocks.append(p)

    add_text(root.text)
    for child in root:
        block = copy.copy(child)
        tail, block.tail = block.tail, None
        blocks.append(block)
        add_text(tail)
    return blocks


def _expand_containers(blocks: list[ET.Element], budget: int) -> list[ET.Element]:
    """Replace wrapper elements that cannot fit on a page with their children."""
    out: list[ET.Element] = []
    for block in blocks:
        if block.tag in _CONTAINER_TAGS and _block_height(block) > budget // 2:
            out.extend(_expand_containers(_child_blocks(block), budget))
        else:
            out.append(block)
    return out


def _shell(el: ET.Element) -> ET.Element:
    return ET.Element(el.tag, dict(el.attrib))


def _split_inline(el: ET.Element, avail: int) -> Optional[tuple[ET.Element, ET.Element]]:
    """Split a paragraph-like element at a word boundary so the head fits in `avail` px."""
    if any(child.tag == "img" for child in el.iter()):
        return None
    max_chars = ((avail - _PARA_GAP_PX) // _LINE_PX) * _CHARS_PER_LINE
    if max_chars <= 0:
        return None

    tokens: list[object] = list(_TOKEN_RE.findall(el.text or ""))
    for child in el:
        inline = copy.copy(child)
        tail, inline.tail = inline.tail, None
        tokens.append(inline)
        tokens.extend(_TOKEN_RE.findall(tail or ""))

    used = 0
    cut = 0
    for tok in tokens:
        size = len(tok) if isinstance(tok, str) else _text_len(tok)  # type: ignore[arg-type]
        if used + size > max_chars:
            break
        used += size
        cut += 1
    if cut == 0 or cut == len(tokens):
        return None

    def build(part: list[object]) -> ET.Element:
        new = _shell(el)
        last: Optional[ET.Element] = None
        for tok in part:
            if isinstance(tok, str):
                if last is None:
                    new.text = (new.text or "") + tok
                else:
                    last.tail = (last.tail or "") + tok
            else:
                last = tok  # type: ignore[assignment]
                new.append(last)
        return new

    return build(tokens[:cut]), build(tokens[cut:])


def _split_list(el: ET.Element, avail: int) -> Optional[tuple[ET.Element, ET.Element]]:
    items = list(el)
    used = _PARA_GAP_PX
    cut = 0
    for li in items:
        h = _item_height(li)
        if used + h > avail:
            break
        used += h
        cut += 1
    if cut == 0 or cut == len(items):
        return None
    head, rest = _shell(el), _shell(el)
    head.extend(items[:cut])
    rest.extend(items[cut:])
    if el.tag == "ol":
        try:
            start = int(el.attrib.get("start", "1"))
        except ValueError:
            start = 1
        rest.set("start", str(start + sum(1 for li in items[:cut] if li.tag == "li")))
    return head, rest


def _split_pre(el: ET.Element, avail: int) -> Optional[tuple[ET.Element, ET.Element]]:
    children = list(el)
    code = children[0] if len(children) == 1 and children[0].tag == "code" and not (el.text or "").strip() else None
    holder = code if code is not None else el
    if len(holder):
        return None  # highlighted code with nested markup: keep whole
    lines = (holder.text or "").rstrip("\n").split("\n")
    budget_lines = (avail - _PRE_CHROME_PX) // _PRE_LINE_PX
    used = 0
    cut = 0
    for line in lines:
        need = _lines(len(line), _PRE_CHARS_PER_LINE)
        if used + need > budget_lines:
            break
        used += need
        cut += 1
    if cut == 0 or cut == len(lines):
        return None

    def build(part: list[str]) -> ET.Element:
        new = _shell(el)
        text = "\n".join(part) + "\n"
        if code is not None:
            inner = _shell(code)
            inner.text = text
            new.append(inner)
        else:
            new.text = text
        return new

    return build(lines[:cut]), build(lines[cut:])


def _split_table(el: ET.Element, avail: int) -> Optional[tuple[ET.Element, ET.Element]]:
    head_parts = [c for c in el if c.tag in ("caption", "colgroup", "thead")]
    bodies = [c for c in el if c.tag == "tbody"]
    rows = [r for body in bodies for r in body if r.tag == "tr"] or [c for c in el if c.tag == "tr"]
    header_rows = sum(1 for part in head_parts for _ in part.iter("tr"))
    fit = (avail - 20) // _TABLE_ROW_PX - header_rows
    if fit <= 0 or fit >= len(rows):
        return None

    def build(part: list[ET.Element]) -> ET.Element:
        new = _shell(el)
        new.extend(copy.deepcopy(head_parts))
        body = ET.SubElement(new, "tbody")
        body.extend(part)
        return new

    return build(rows[:fit]), build(rows[fit:])


def _split_block(el: ET.Element, avail: int) -> Optional[tuple[ET.Element, ET.Element]]:
    if el.tag in ("ul", "ol"):
        return _split_list(el, avail)
    if el.tag == "pre":
        return _split_pre(el, avail)
    if el.tag == "table":
        return _split_table(el, avail)
    if el.tag in _HEADING_METRICS or el.tag in ("img", "hr", "figure", "blockquote"):
        return None
    return _split_inline(el, avail)


def _serialize(blocks: list[ET.Element]) -> str:
    return "".join(ET.tostring(b, encoding="unicode") for b in blocks)


def estimate_height(fragment: str) -> int:
    """Estimated rendered height in px of an XHTML fragment on a fixed-layout text page."""
    return _children_height(ET.fromstring(f"<div>{fragment}</div>"))


def paginate_xhtml(body: str, first_budget: int, budget: int) -> list[str]:
    """Split `body` into fragments of at most `first_budget` px, then `budget` px each.

    Long paragraphs are split at word boundaries, lists by item, code blocks by line and
    tables by row (repeating the header). A block that cannot be split, such as an image
    or a blockquote taller than a page, gets a page to itself. Returns [body] unchanged
    when it already fits.
    """
    if not body.strip():
        return [body]
    try:
        root = ET.fromstring(f"<div>{body}</div>")
    except ET.ParseError:
        return [body]
    if _children_height(root) <= first_budget:
        return [body]

    queue = deque(_expand_containers(_child_blocks(root), budget))
    pages: list[list[ET.Element]] = []
    current: list[ET.Element] = []
    used = 0

    def limit() -> int:
        return budget if pages else first_budget

    def flush() -> None:
        nonlocal current, used
        carried: list[ET.Element] = []
        # Keep a heading with the text that follows it.
        while len(current) > 1 and current[-1].tag in _HEADING_METRICS and queue:
            carried.insert(0, current.pop())
        pages.append(current)
        queue.extendleft(reversed(carried))
        current, used = [], 0

    while queue:
        block = queue.popleft()
        height = _block_height(block)
        avail = limit() - used
        if height <= avail:
            current.append(block)
            used += height
            continue
        parts = _split_block(block, avail) if (height > budget or avail >= _MIN_SPLIT_PX) else None
        if parts:
            head, rest = parts
            current.append(head)
            queue.appendleft(rest)
            flush()
        elif current:
            queue.appendleft(block)
            flush()
        else:
            current.append(block)  # unsplittable and taller than a page
            flush()
    if current:
        pages.append(current)
    return [_serialize(p) for p in pages]
