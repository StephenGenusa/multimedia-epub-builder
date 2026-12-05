"""Markdown rendering: CommonMark + tables + strikethrough, sanitized to XHTML5."""

from __future__ import annotations

import subprocess
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

from epub_builder.cli import main as cli_main
from epub_builder.markdown import markdown_to_xhtml


def _flat(html: str) -> str:
    return "".join(line.strip() for line in html.splitlines())


def test_underscore_and_asterisk_emphasis() -> None:
    assert _flat(markdown_to_xhtml("_ital_ __bold__ *i* **b** ~~gone~~")) == (
        "<p><em>ital</em> <strong>bold</strong> <em>i</em> <strong>b</strong> <s>gone</s></p>"
    )


def test_table() -> None:
    out = _flat(markdown_to_xhtml("| a | b |\n|---|--:|\n| 1 | 2 |"))
    assert out == (
        "<table><thead><tr><th>a</th><th>b</th></tr></thead>"
        "<tbody><tr><td>1</td><td>2</td></tr></tbody></table>"
    )


def test_nested_list() -> None:
    out = _flat(markdown_to_xhtml("- a\n  - nested\n- b"))
    assert out == "<ul><li>a<ul><li>nested</li></ul></li><li>b</li></ul>"


def test_headings_to_level_six_and_fenced_code() -> None:
    out = markdown_to_xhtml("###### deep\n\n```py\nx = 1 < 2\n```")
    assert "<h6>deep</h6>" in out
    assert "x = 1 &lt; 2" in out and "<pre><code" in out


def test_bare_urls_are_linked() -> None:
    out = markdown_to_xhtml("See https://example.com/a and [site](https://example.com).")
    assert '<a href="https://example.com/a">https://example.com/a</a>' in out
    assert '<a href="https://example.com">site</a>' in out


def test_relative_link_loses_href_and_is_reported() -> None:
    warnings: list[str] = []
    out = markdown_to_xhtml("[rel](page.md)", warn=warnings.append)
    assert _flat(out) == "<p><a>rel</a></p>"
    assert any("page.md" in w for w in warnings)


def test_raw_html_is_sanitized() -> None:
    out = markdown_to_xhtml('before <script>alert(1)</script><span onclick="x()">kept</span>')
    assert "script" not in out and "onclick" not in out and "alert" not in out
    assert "<span>kept</span>" in out


def test_image_is_dropped_without_a_rewriter_and_rewritten_with_one() -> None:
    assert "<img" not in markdown_to_xhtml("![alt](a.png)")
    out = markdown_to_xhtml("![alt](a.png)", image_rewriter=lambda src: f"../assets/{src}")
    assert '<img src="../assets/a.png" alt="alt" />' in out


def test_output_is_well_formed_for_awkward_input() -> None:
    out = markdown_to_xhtml("a & b < c\x0c\n\n<br>\n\n<p>unclosed\n\n> quote\n\n1. one\n2. two")
    ET.fromstring(f"<div>{out}</div>")
    assert "\x0c" not in out


def test_markdown_chapter_bundles_local_image(tmp_path: Path) -> None:
    src = tmp_path / "in"
    src.mkdir()
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "color=c=red:s=64x48",
         "-frames:v", "1", str(src / "pic one.png")],
        check=True, stdin=subprocess.DEVNULL,
    )
    (src / "a.md").write_text("# Chapter\n\n![A picture](pic%20one.png)\n\n| a | b |\n|---|---|\n| 1 | 2 |\n", encoding="utf-8")
    out = tmp_path / "out.epub"
    rc = cli_main([str(src), "--type", "text", "-o", str(out), "--no-generated-cover",
                   "--cache-dir", str(tmp_path / "cache")])
    assert rc == 0
    with zipfile.ZipFile(out) as zf:
        page = zf.read("OEBPS/pages/item_001.xhtml").decode("utf-8")
        assert '<img src="../assets/item_001_img_01.png" alt="A picture" />' in page
        assert "<table>" in page
        assert "OEBPS/assets/item_001_img_01.png" in zf.namelist()


def test_h1_detection_ignores_comments_in_code_fences() -> None:
    from epub_builder.markdown import markdown_has_h1

    assert markdown_has_h1("intro\n\n# Title\n")
    assert not markdown_has_h1("```sh\n# just a comment\n```\n\n## Sub\n")
