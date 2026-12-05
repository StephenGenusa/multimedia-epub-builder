"""XML text helpers that never emit characters XML 1.0 cannot represent."""

from __future__ import annotations

import re
from xml.sax import saxutils

# XML 1.0 allows #x9 | #xA | #xD | [#x20-#xD7FF] | [#xE000-#xFFFD] | [#x10000-#x10FFFF].
_INVALID_XML_CHARS_RE = re.compile("[^\x09\x0a\x0d\x20-퟿-�\U00010000-\U0010ffff]")


def strip_invalid_xml_chars(text: str) -> str:
    """Remove control characters and other code points that make XML not well-formed."""
    return _INVALID_XML_CHARS_RE.sub("", text)


def escape(text: str) -> str:
    """Escape text for XML element content, dropping characters XML cannot carry."""
    return saxutils.escape(strip_invalid_xml_chars(text))


def quoteattr(text: str) -> str:
    """Quote text as an XML attribute value, dropping characters XML cannot carry."""
    return saxutils.quoteattr(strip_invalid_xml_chars(text))
