"""Fixed-layout pages have a fixed height, so long text must flow onto extra pages."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from pathlib import Path

from conftest import entry_names, make_mp3, make_mp4, read_entry
from epub_builder.paginate import estimate_height, paginate_xhtml


def _words(fragment: str) -> list[str]:
    return " ".join(ET.fromstring(f"<div>{fragment}</div>").itertext()).split()


def _all_words(pages: list[str]) -> list[str]:
    return [w for page in pages for w in _words(page)]


def test_short_text_stays_on_one_page() -> None:
    body = "<p>hello</p><p>world</p>"
    assert paginate_xhtml(body, 400, 500) == [body]


def test_many_paragraphs_fill_several_pages_within_budget() -> None:
    body = "".join(f"<p>{' '.join(f'w{i}_{j}' for j in range(50))}</p>" for i in range(120))
    pages = paginate_xhtml(body, 400, 500)
    assert len(pages) > 5
    assert _all_words(pages) == _words(body)
    assert estimate_height(pages[0]) <= 400
    assert all(estimate_height(p) <= 500 for p in pages[1:])


def test_one_huge_paragraph_is_split_and_keeps_inline_markup() -> None:
    words = [f"word{i}" for i in range(4000)]
    body = f"<p>{' '.join(words[:2000])} <em>stressed bit</em> {' '.join(words[2000:])}</p>"
    pages = paginate_xhtml(body, 400, 500)
    assert len(pages) > 3
    assert _all_words(pages) == _words(body)
    assert sum(p.count("<em>stressed bit</em>") for p in pages) == 1
    assert all(estimate_height(p) <= 500 for p in pages)


def test_long_ordered_list_continues_its_numbering() -> None:
    body = "<ol>" + "".join(f"<li>item {i}</li>" for i in range(1, 101)) + "</ol>"
    pages = paginate_xhtml(body, 400, 500)
    assert len(pages) > 1
    assert _all_words(pages) == _words(body)
    first_on_page_two = int(re.search(r"<li>item (\d+)</li>", pages[1]).group(1))
    assert f'<ol start="{first_on_page_two}">' in pages[1]


def test_long_code_block_is_split_by_lines() -> None:
    lines = [f"line {i}" for i in range(300)]
    body = '<pre><code class="language-py">' + "\n".join(lines) + "\n</code></pre>"
    pages = paginate_xhtml(body, 400, 500)
    assert len(pages) > 1
    assert all(p.startswith('<pre><code class="language-py">') for p in pages)
    assert _all_words(pages) == _words(body)


def test_long_table_is_split_and_repeats_its_header() -> None:
    rows = "".join(f"<tr><td>r{i}</td></tr>" for i in range(200))
    body = f"<table><thead><tr><th>H</th></tr></thead><tbody>{rows}</tbody></table>"
    pages = paginate_xhtml(body, 400, 500)
    assert len(pages) > 1
    assert all("<th>H</th>" in p for p in pages)
    assert [w for w in _all_words(pages) if w != "H"] == [f"r{i}" for i in range(200)]


def test_oversized_wrapper_div_is_unwrapped() -> None:
    body = '<div class="post">' + "".join(f"<p>{'x ' * 200}{i}</p>" for i in range(40)) + "</div>"
    pages = paginate_xhtml(body, 400, 500)
    assert len(pages) > 3 and _all_words(pages) == _words(body)


def test_heading_is_not_left_alone_at_the_bottom_of_a_page() -> None:
    para = f"<p>{'x ' * 250}</p>"
    body = para * 3 + "<h2>Next part</h2>" + para * 3
    pages = paginate_xhtml(body, 400, 500)
    assert not any(p.rstrip().endswith("</h2>") for p in pages)


# --- End to end -----------------------------------------------------------------------------

LONG_MD = "\n\n".join(f"Paragraph {i} " + " ".join(f"tok{i}x{j}" for j in range(80)) for i in range(60))


def _spine_hrefs(epub: Path) -> list[str]:
    opf = read_entry(epub, "OEBPS/content.opf")
    hrefs = dict(re.findall(r'<item id="([^"]+)" href="([^"]+)"', opf))
    return [hrefs[idref] for idref in re.findall(r'<itemref idref="([^"]+)"', opf)]


def test_fixed_layout_text_chapter_spans_pages(tmp_path: Path, build) -> None:
    src = tmp_path / "in"
    src.mkdir()
    (src / "a.md").write_text(LONG_MD, encoding="utf-8")
    (src / "b.md").write_text("short", encoding="utf-8")
    rc, out = build(src, "--type", "text", "--layout", "fixed")
    assert rc == 0
    spine = _spine_hrefs(out)
    parts = [h for h in spine if h.startswith("pages/item_001")]
    assert parts[0] == "pages/item_001.xhtml" and parts[1] == "pages/item_001_p02.xhtml"
    assert len(parts) > 3
    assert spine.index(parts[-1]) + 1 == spine.index("pages/item_002.xhtml")
    text = " ".join(read_entry(out, f"OEBPS/{h}") for h in parts)
    assert all(f"tok{i}x79" in text for i in range(60))
    # In-page navigation walks every page in order.
    assert 'href="item_001_p02.xhtml">Next' in read_entry(out, "OEBPS/pages/item_001.xhtml")
    assert f'href="{Path(parts[-1]).name}">← Previous' in read_entry(out, "OEBPS/pages/item_002.xhtml")


def test_reflowable_text_chapter_stays_on_one_page(tmp_path: Path, build) -> None:
    src = tmp_path / "in"
    src.mkdir()
    (src / "a.md").write_text(LONG_MD, encoding="utf-8")
    rc, out = build(src, "--type", "text")
    assert rc == 0
    assert [n for n in entry_names(out) if "/pages/" in n] == ["OEBPS/pages/item_001.xhtml"]


def test_fixed_layout_audio_transcript_moves_to_following_pages(tmp_path: Path, build) -> None:
    src = tmp_path / "in"
    src.mkdir()
    make_mp3(src / "talk.mp3")
    (src / "talk.md").write_text(LONG_MD, encoding="utf-8")
    rc, out = build(src, "--type", "audio", "--layout", "fixed")
    assert rc == 0
    main = read_entry(out, "OEBPS/pages/item_001.xhtml")
    assert "<audio" in main and "tok0x79" not in main
    rest = " ".join(read_entry(out, n) for n in entry_names(out) if "item_001_p" in n)
    assert all(f"tok{i}x79" in rest for i in range(60))


def test_fixed_layout_long_video_description_gets_its_own_page(tmp_path: Path, build) -> None:
    src = tmp_path / "in"
    src.mkdir()
    make_mp4(src / "clip.mp4")
    (src / "clip.txt").write_text(LONG_MD, encoding="utf-8")
    rc, out = build(src, "--layout", "fixed")
    assert rc == 0
    main = read_entry(out, "OEBPS/pages/item_001.xhtml")
    assert "<video" in main and "tok59x79" not in main
    rest = " ".join(read_entry(out, n) for n in entry_names(out) if "item_001_p" in n)
    assert "tok0x79" in rest and "tok59x79" in rest


def test_fixed_layout_long_about_page_spans_pages(tmp_path: Path, build) -> None:
    src = tmp_path / "in"
    src.mkdir()
    (src / "a.md").write_text("short", encoding="utf-8")
    (src / "about.md").write_text(LONG_MD, encoding="utf-8")
    rc, out = build(src, "--type", "text", "--layout", "fixed")
    assert rc == 0
    spine = _spine_hrefs(out)
    assert spine[1:3] == ["about.xhtml", "about_p02.xhtml"]
    about = " ".join(read_entry(out, f"OEBPS/{h}") for h in spine if h.startswith("about"))
    assert "tok0x79" in about and "tok59x79" in about
