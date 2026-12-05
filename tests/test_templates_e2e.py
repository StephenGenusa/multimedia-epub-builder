"""Whole-book checks for every template: embedded fonts, photo covers, previews, EPUBCheck."""

from __future__ import annotations

import io
import re
import shutil
from pathlib import Path

import pytest
from fontTools.ttLib import TTFont

from conftest import entry_names, make_image, make_mixed_book, make_mp4, read_entry
from epub_builder import cli
from epub_builder.cover import cover_photo_uris
from epub_builder.design import list_templates, load_template
from epub_builder.epubcheck import find_epubcheck, run_epubcheck
from epub_builder.media import probe_image

TEMPLATES = list_templates()
EMBEDDING = [t for t in TEMPLATES if load_template(t).embed]


def test_six_templates_are_available() -> None:
    assert TEMPLATES == ["blueprint", "classic", "gallery", "monograph", "noir", "swiss"]
    assert EMBEDDING == ["blueprint", "gallery", "monograph", "noir", "swiss"]


def _text_book(tmp_path: Path) -> Path:
    src = tmp_path / "in"
    src.mkdir()
    (src / "a.md").write_text("# Héllo wörld\n\nSome *body* text.\n", encoding="utf-8")
    return src


def _read_bytes(epub: Path, name: str) -> bytes:
    import zipfile

    with zipfile.ZipFile(epub) as zf:
        return zf.read(name)


@pytest.mark.parametrize("template", EMBEDDING)
def test_template_fonts_are_embedded_as_small_subsets(tmp_path: Path, build, template: str) -> None:
    rc, out = build(_text_book(tmp_path), "--type", "text", "--template", template)
    assert rc == 0
    faces = load_template(template).embed
    fonts = sorted(n for n in entry_names(out) if n.startswith("OEBPS/fonts/"))
    assert fonts == sorted(f"OEBPS/fonts/{face.file_name}" for face in faces)
    opf, css = read_entry(out, "OEBPS/content.opf"), read_entry(out, "OEBPS/styles/book.css")
    for face in faces:
        assert f'href="fonts/{face.file_name}" media-type="font/ttf"' in opf
        assert f'url("../fonts/{face.file_name}")' in css
        data = _read_bytes(out, f"OEBPS/fonts/{face.file_name}")
        assert len(data) < 60_000
        cmap = TTFont(io.BytesIO(data)).getBestCmap()
        assert {ord(c) for c in "Hélowrd"} <= set(cmap)  # the book's own letters...
        assert ord("H") in cmap and ord("W") in cmap  # ...and capitals, for uppercase headings
    # Apple Books ignores publisher fonts unless this option is set.
    assert "specified-fonts" in read_entry(out, "META-INF/com.apple.ibooks.display-options.xml")


def test_classic_template_embeds_nothing(tmp_path: Path, build) -> None:
    rc, out = build(_text_book(tmp_path), "--type", "text")
    assert rc == 0
    assert not [n for n in entry_names(out) if "/fonts/" in n]
    assert "@font-face" not in read_entry(out, "OEBPS/styles/book.css")


def test_no_embed_fonts_falls_back_to_reader_fonts(tmp_path: Path, build) -> None:
    rc, out = build(_text_book(tmp_path), "--type", "text", "--template", "monograph", "--no-embed-fonts")
    assert rc == 0
    css = read_entry(out, "OEBPS/styles/book.css")
    assert not [n for n in entry_names(out) if "/fonts/" in n]
    assert "@font-face" not in css and "EB Garamond" not in css and "Georgia" in css


# --- Photo covers ---------------------------------------------------------------------------------

def test_cover_photo_uris_are_downscaled_jpeg_data(tmp_path: Path) -> None:
    big = make_image(tmp_path / "big.png", 3000, 2000)
    uris = cover_photo_uris([big, tmp_path / "missing.png"], tmp_path / "cache")
    assert len(uris) == 1 and uris[0].startswith("data:image/jpeg;base64,")
    import base64

    (tmp_path / "x.jpg").write_bytes(base64.b64decode(uris[0].split(",", 1)[1]))
    assert probe_image(tmp_path / "x.jpg").width == 1200


def _cover_png(epub: Path) -> bytes:
    name = next(n for n in entry_names(epub) if n.startswith("OEBPS/posters/cover."))
    return _read_bytes(epub, name)


@pytest.mark.parametrize("template", ["classic", "swiss"])
def test_photo_cover_uses_the_first_item_picture(tmp_path: Path, build, template: str) -> None:
    src = tmp_path / "in"
    src.mkdir()
    make_mp4(src / "clip.mp4")
    rc, out = build(src, "--template", template, cover=True)
    plain = _cover_png(out)
    rc2, out = build(src, "--template", template, "--photo-cover", cover=True)
    assert (rc, rc2) == (0, 0)
    assert _cover_png(out) != plain


def test_cover_photo_file_implies_a_photo_cover(tmp_path: Path, build) -> None:
    photo = make_image(tmp_path / "photo.png", 400, 300)
    src = _text_book(tmp_path)
    rc, out = build(src, "--type", "text", cover=True)
    plain = _cover_png(out)
    rc2, out = build(src, "--type", "text", "--cover-photo", str(photo), cover=True)
    assert (rc, rc2) == (0, 0) and _cover_png(out) != plain


def test_photo_cover_without_any_picture_warns_and_uses_the_graphic_cover(
    tmp_path: Path, build, capsys: pytest.CaptureFixture[str]
) -> None:
    rc, _out = build(_text_book(tmp_path), "--type", "text", "--photo-cover", cover=True)
    assert rc == 0
    assert "--photo-cover" in capsys.readouterr().out


# --- Preview --------------------------------------------------------------------------------------

def test_preview_designs_writes_a_contact_sheet(tmp_path: Path) -> None:
    out = tmp_path / "sheet.png"
    rc = cli.main(["--preview-designs", str(out), "--palette", "teal", "--type", "audio",
                   "--cache-dir", str(tmp_path / "cache")])
    assert rc == 0
    probe = probe_image(out)
    assert probe.width > 600 and probe.height > 1500  # two columns, six rows


# --- Every template through the real EPUBCheck ----------------------------------------------------

@pytest.mark.skipif(not (shutil.which("java") and find_epubcheck()), reason="Java is not installed")
@pytest.mark.parametrize("template", TEMPLATES)
@pytest.mark.parametrize("layout_mode", [("reflowable", "auto"), ("fixed", "dark")])
def test_every_template_passes_epubcheck(tmp_path: Path, build, template: str, layout_mode: tuple[str, str]) -> None:
    src = make_mixed_book(tmp_path / "in")
    layout, mode = layout_mode
    rc, out = build(
        src, "--type", "mixed", "--include", "mp4,mp3,png,gif,md,html", "-r",
        "--template", template, "--layout", layout, "--mode", mode, "--photo-cover", cover=True,
    )
    assert rc == 0
    result = run_epubcheck(out)
    assert result.errors == [] and result.warnings == []
    assert re.search(r"template · \w+ palette", read_entry(out, "OEBPS/styles/book.css"))
