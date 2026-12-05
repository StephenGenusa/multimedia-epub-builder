"""Regression tests for bugs found in review (text-only inputs, so they run fast)."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

import pytest

from epub_builder.cli import main as cli_main
from epub_builder.discovery import discover_book, title_from_filename
from epub_builder.html_ingest import normalize_html_chapter
from epub_builder.xmlutil import escape, quoteattr


def _build(tmp_path: Path, src: Path, *extra: str) -> tuple[int, Path]:
    out = tmp_path / "out.epub"
    rc = cli_main([
        str(src), "-o", str(out), "--no-generated-cover",
        "--cache-dir", str(tmp_path / "cache"), *extra,
    ])
    return rc, out


def _page(epub: Path, name: str = "OEBPS/pages/item_001.xhtml") -> str:
    with zipfile.ZipFile(epub) as zf:
        return zf.read(name).decode("utf-8")


def _html(tmp_path: Path, body: str, name: str = "a.html", wrap: bool = True) -> Path:
    path = tmp_path / name
    path.write_text(f"<html><body>{body}</body></html>" if wrap else body, encoding="utf-8")
    return path


def _assert_well_formed(body: str) -> None:
    ET.fromstring(f"<div>{body}</div>")


# --- Bug 1: XML-illegal control characters -------------------------------------------------

def test_escape_strips_characters_xml_cannot_represent() -> None:
    assert escape("a\x0cb\x00c\x1bd￾e") == "abcde"
    assert escape("tab\tnl\n<ok>") == "tab\tnl\n&lt;ok&gt;"
    assert quoteattr("x\x0cy") == '"xy"'


def test_markdown_chapter_with_form_feed_builds(tmp_path: Path) -> None:
    src = tmp_path / "in"
    src.mkdir()
    (src / "a.md").write_text("page one\x0cpage two\n", encoding="utf-8")
    rc, out = _build(tmp_path, src, "--type", "text")
    assert rc == 0
    assert "\x0c" not in _page(out)


# --- Bug 2: HTML chapters with ordinary web markup -----------------------------------------

def test_relative_link_loses_href_but_keeps_text(tmp_path: Path) -> None:
    ch = normalize_html_chapter(_html(tmp_path, '<p><a href="other.html">next</a></p>'))
    assert ch.body == "<p><a>next</a></p>"
    assert any("other.html" in w for w in ch.warnings)


def test_external_and_fragment_links_are_kept(tmp_path: Path) -> None:
    ch = normalize_html_chapter(_html(
        tmp_path,
        '<a href="tel:+15551234">c</a><a href="https://example.com/x">w</a>'
        '<a href="mailto:a@example.com">m</a><a href="#top">t</a>',
    ))
    for href in ("tel:+15551234", "https://example.com/x", "mailto:a@example.com", "#top"):
        assert f'href="{href}"' in ch.body
    assert ch.warnings == []


def test_javascript_link_loses_href(tmp_path: Path) -> None:
    ch = normalize_html_chapter(_html(tmp_path, '<a href="JavaScript:alert(1)">x</a>'))
    assert ch.body == "<a>x</a>"


def test_missing_and_remote_images_are_dropped_with_warning(tmp_path: Path) -> None:
    ch = normalize_html_chapter(_html(
        tmp_path, '<p>a<img src="nope.png">b<img src="https://example.com/a.png">c</p>'
    ))
    assert ch.body == "<p>abc</p>"
    assert any("nope.png" in w for w in ch.warnings)
    assert any("example.com/a.png" in w for w in ch.warnings)


def test_local_image_src_is_url_decoded_and_srcset_removed(tmp_path: Path) -> None:
    (tmp_path / "my image.png").write_bytes(b"x")
    seen: list[Path] = []

    def resolver(p: Path) -> str:
        seen.append(p)
        return "../assets/new.png"

    ch = normalize_html_chapter(
        _html(tmp_path, '<img src="my%20image.png" srcset="big.png 2x" sizes="100vw" alt="A">'),
        image_resolver=resolver,
    )
    assert seen == [(tmp_path / "my image.png").resolve()]
    assert ch.body == '<img src="../assets/new.png" alt="A" />'


def test_attribute_names_that_are_not_xml_names_are_dropped(tmp_path: Path) -> None:
    ch = normalize_html_chapter(_html(tmp_path, '<div @click="x" v-on:x="1" [y]="2" id="k">hi</div>'))
    assert ch.body == '<div id="k">hi</div>'
    _assert_well_formed(ch.body)


def test_head_without_closing_tag_keeps_body(tmp_path: Path) -> None:
    ch = normalize_html_chapter(_html(
        tmp_path, "<html><head><title>T</title><body><p>Hello world</p></body></html>", wrap=False
    ))
    assert (ch.title, ch.body, ch.word_count) == ("T", "<p>Hello world</p>", 2)


def test_head_without_closing_tag_or_body_keeps_content(tmp_path: Path) -> None:
    ch = normalize_html_chapter(_html(
        tmp_path, "<head><meta charset=utf-8><title>T</title><p>Hello</p>", wrap=False
    ))
    assert (ch.title, ch.body) == ("T", "<p>Hello</p>")


def test_inline_svg_is_dropped_and_its_title_ignored(tmp_path: Path) -> None:
    ch = normalize_html_chapter(_html(tmp_path, "<p>one<svg><title>icon</title><path d='M0 0'/></svg> two</p>"))
    assert (ch.title, ch.body) == ("", "<p>one two</p>")


def test_html_chapter_with_web_markup_builds(tmp_path: Path) -> None:
    src = tmp_path / "in"
    src.mkdir()
    _html(
        src,
        '<p @click="x"><a href="other.html">next</a> <a href="tel:+15551234">call</a>'
        '<img src="nope.png"><img src="https://example.com/a.png" srcset="b.png 2x"></p>',
    )
    rc, out = _build(tmp_path, src, "--type", "text", "--include", "html")
    assert rc == 0
    page = _page(out)
    assert "<img" not in page and "other.html" not in page and "tel:+15551234" in page


# --- Bug 3: titles derived from filenames --------------------------------------------------

@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("01_product-demo.mp4", "Product Demo"),
        ("10-ui_reel_HD.mp4", "Ui Reel HD"),
        ("003.mp4", "003"),
        ("my iPhone demo.mp4", "My iPhone Demo"),
        (
            "20240314_Can LLMs reason？ ｜ Yann LeCun and Lex Fridman_N09C6oUQX5M.mp4",
            "Can LLMs Reason？ ｜ Yann LeCun And Lex Fridman",
        ),
        ("Some Talk [dQw4w9WgXcQ].mp4", "Some Talk"),
        ("release_performance.mp4", "Release Performance"),
        ("Review_iPhone15Pro.mp4", "Review iPhone15Pro"),
        ("v1.2 clips", "V1.2 Clips"),
        ("notes.final.md", "Notes.final"),
    ],
)
def test_title_from_filename(name: str, expected: str) -> None:
    assert title_from_filename(Path(name)) == expected


# --- Bug 4: HTML <title> replaces only an auto-derived title --------------------------------

def _nav_titles(epub: Path) -> list[str]:
    return re.findall(r'<span class="toc-index">\d+</span>([^<]+)', _page(epub, "OEBPS/nav.xhtml"))


def test_html_title_used_when_filename_has_numeric_prefix(tmp_path: Path) -> None:
    src = tmp_path / "in"
    src.mkdir()
    _html(src, "<html><head><title>The Real Title</title></head><body><p>hi</p></body></html>",
          name="01_intro.html", wrap=False)
    rc, out = _build(tmp_path, src, "--type", "text", "--include", "html")
    assert rc == 0
    assert _nav_titles(out) == ["The Real Title"]


def test_manifest_title_wins_over_html_title(tmp_path: Path) -> None:
    src = tmp_path / "in"
    src.mkdir()
    _html(src, "<html><head><title>The Real Title</title></head><body><p>hi</p></body></html>",
          name="intro.html", wrap=False)
    (src / "book.yaml").write_text(
        "type: text\ninclude: [html]\nitems:\n  - file: intro.html\n    title: Intro\n", encoding="utf-8"
    )
    rc, out = _build(tmp_path, src)
    assert rc == 0
    assert _nav_titles(out) == ["Intro"]


def test_discovery_marks_auto_titles(tmp_path: Path) -> None:
    (tmp_path / "a.md").write_text("x", encoding="utf-8")
    (tmp_path / "b.md").write_text("y", encoding="utf-8")
    (tmp_path / "book.yaml").write_text(
        "type: text\nitems:\n  - file: a.md\n    title: Named\n", encoding="utf-8"
    )
    items = discover_book(tmp_path).items
    assert [(it.title, it.title_is_auto) for it in items] == [("Named", False), ("B", True)]


# --- Bug 5: user errors are reported, not raised --------------------------------------------

def test_missing_input_dir_is_a_clean_error(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rc = cli_main([str(tmp_path / "nope")])
    err = capsys.readouterr().err
    assert rc == 2
    assert err.startswith("error: ") and "does not exist" in err and "Traceback" not in err


def test_mixed_without_include_is_a_clean_error(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rc = cli_main([str(tmp_path), "--type", "mixed"])
    assert rc == 2
    assert "--include" in capsys.readouterr().err


def test_invalid_yaml_manifest_is_a_clean_error(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "book.yaml").write_text("title: [unclosed\n", encoding="utf-8")
    assert cli_main([str(tmp_path)]) == 2
    assert capsys.readouterr().err.startswith("error: ")


def test_negative_max_epub_mb_is_rejected(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        cli_main([str(tmp_path), "--max-epub-mb", "-5"])
    assert exc.value.code == 2
    assert "--max-epub-mb" in capsys.readouterr().err


# --- Hardening: untrusted HTML cannot pull in files from outside the book folder ------------

def test_image_outside_asset_root_is_not_bundled(tmp_path: Path) -> None:
    book = tmp_path / "book"
    book.mkdir()
    (tmp_path / "secret.png").write_bytes(b"x")
    called: list[Path] = []
    ch = normalize_html_chapter(
        _html(book, '<img src="../secret.png"><img src="/etc/hostname">'),
        image_resolver=lambda p: called.append(p) or "x",
        asset_root=book,
    )
    assert called == [] and ch.body == ""
    assert len(ch.warnings) == 2


def test_non_image_file_is_not_bundled(tmp_path: Path) -> None:
    (tmp_path / "notes.txt").write_text("x", encoding="utf-8")
    called: list[Path] = []
    ch = normalize_html_chapter(
        _html(tmp_path, '<img src="notes.txt">'), image_resolver=lambda p: called.append(p) or "x"
    )
    assert called == [] and ch.body == ""


def test_obfuscated_javascript_scheme_loses_href(tmp_path: Path) -> None:
    ch = normalize_html_chapter(_html(tmp_path, '<a href=" java\tscript:alert(1)">x</a><a href="data:text/html,x">y</a>'))
    assert ch.body == "<a>x</a><a>y</a>"


def test_implied_end_tags_do_not_nest_paragraphs_or_list_items(tmp_path: Path) -> None:
    ch = normalize_html_chapter(_html(tmp_path, "<p>one<p>two<ul><li>a<li>b</ul><table><tr><td>1<td>2<tr><td>3</table>"))
    assert ch.body == (
        "<p>one</p><p>two</p><ul><li>a</li><li>b</li></ul>"
        "<table><tr><td>1</td><td>2</td></tr><tr><td>3</td></tr></table>"
    )
