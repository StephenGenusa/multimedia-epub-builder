"""Tests for defects found by code review (identifier, probing, covers, volumes, metadata)."""

from __future__ import annotations

import datetime as dt
import os
import re
import struct
import subprocess
import zipfile
from pathlib import Path

import pytest

from conftest import entry_names, make_gif, make_image, make_mp3, make_mp4, read_entry
from epub_builder import cli
from epub_builder.cover import render_cover_svg
from epub_builder.discovery import discover_book
from epub_builder.media import _cache_key, _run_cmd, _webp_is_animated, probe_image
from epub_builder.models import BookConfig, MediaItem, SubtitleTrack
from epub_builder.packager import build_epub, split_into_volumes


def _text_book(tmp_path: Path, name: str = "in") -> Path:
    src = tmp_path / name
    src.mkdir()
    (src / "a.md").write_text("hello world\n", encoding="utf-8")
    return src


def _identifier(epub: Path) -> str:
    return re.search(r"<dc:identifier[^>]*>([^<]+)<", read_entry(epub, "OEBPS/content.opf")).group(1)


# --- Stable book identifier -----------------------------------------------------------------

def test_rebuilding_a_book_keeps_its_identifier(tmp_path: Path, build) -> None:
    src = _text_book(tmp_path)
    rc, out = build(src, "--type", "text", "--title", "Same", "--author", "A")
    first = _identifier(out)
    rc2, out = build(src, "--type", "text", "--title", "Same", "--author", "A")
    assert (rc, rc2) == (0, 0)
    assert first == _identifier(out) and first.startswith("urn:uuid:")


def test_different_titles_get_different_identifiers(tmp_path: Path, build) -> None:
    src = _text_book(tmp_path)
    build(src, "--type", "text", "--title", "One")
    one = _identifier(build(src, "--type", "text", "--title", "One")[1])
    two = _identifier(build(src, "--type", "text", "--title", "Two")[1])
    assert one != two


def test_explicit_identifier_is_used_verbatim(tmp_path: Path, build) -> None:
    rc, out = build(_text_book(tmp_path), "--type", "text", "--identifier", "urn:isbn:9780000000002")
    assert rc == 0 and _identifier(out) == "urn:isbn:9780000000002"


def test_manifest_identifier(tmp_path: Path) -> None:
    src = _text_book(tmp_path)
    (src / "book.yaml").write_text("type: text\nidentifier: my-book-id\n", encoding="utf-8")
    assert discover_book(src).identifier == "my-book-id"


# --- Animated WebP detection ----------------------------------------------------------------

def _webp(flags: int, chunks: list[tuple[bytes, bytes]]) -> bytes:
    body = b"WEBP" + b"VP8X" + struct.pack("<I", 10) + bytes([flags]) + b"\x00" * 9
    for tag, payload in chunks:
        body += tag + struct.pack("<I", len(payload)) + payload + (b"\x00" if len(payload) % 2 else b"")
    return b"RIFF" + struct.pack("<I", len(body)) + body


def test_animated_webp_detected_behind_a_large_icc_profile(tmp_path: Path) -> None:
    p = tmp_path / "a.webp"
    p.write_bytes(_webp(0x02 | 0x20, [(b"ICCP", b"\x00" * 3000), (b"ANIM", b"\x00" * 6)]))
    assert _webp_is_animated(p)


def test_static_webp_mentioning_anim_in_metadata_is_not_animated(tmp_path: Path) -> None:
    p = tmp_path / "s.webp"
    p.write_bytes(_webp(0x20, [(b"ICCP", b"ANIM and ANMF appear in this profile text")]))
    assert not _webp_is_animated(p)


def test_simple_lossy_webp_is_not_animated(tmp_path: Path) -> None:
    p = tmp_path / "l.webp"
    p.write_bytes(b"RIFF" + struct.pack("<I", 20) + b"WEBP" + b"VP8 " + struct.pack("<I", 8) + b"\x00" * 8)
    assert not _webp_is_animated(p)


# --- Subprocesses never read the terminal ----------------------------------------------------

def test_run_cmd_detaches_stdin(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, object] = {}
    real_run = subprocess.run

    def spy(cmd, **kwargs):
        seen.update(kwargs)
        return real_run(cmd, **kwargs)

    monkeypatch.setattr(subprocess, "run", spy)
    _run_cmd(["true"])
    assert seen.get("stdin") is subprocess.DEVNULL


# --- Progress is visible before a slow item finishes -----------------------------------------

def test_item_name_is_printed_before_processing_starts(
    tmp_path: Path, build, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    printed_before: list[str] = []
    real = cli.process_media_item

    def spy(item, *args, **kwargs):
        printed_before.append(capsys.readouterr().out)
        return real(item, *args, **kwargs)

    monkeypatch.setattr(cli, "process_media_item", spy)
    rc, _out = build(_text_book(tmp_path), "--type", "text")
    assert rc == 0
    assert "[01/01] a.md" in printed_before[0]


# --- Covers and companion artwork obey the target limits --------------------------------------

def _extract(epub: Path, name: str, dest: Path) -> Path:
    with zipfile.ZipFile(epub) as zf:
        dest.write_bytes(zf.read(name))
    return dest


def test_custom_cover_is_capped_for_apple_books(tmp_path: Path, build) -> None:
    cover = make_image(tmp_path / "big.png", 3000, 2400)  # 7.2 MP > Apple's 5.6 MP
    rc, out = build(_text_book(tmp_path), "--type", "text", "--cover", str(cover))
    assert rc == 0
    name = next(n for n in entry_names(out) if n.startswith("OEBPS/posters/cover."))
    probe = probe_image(_extract(out, name, tmp_path / Path(name).name))
    assert probe.width * probe.height <= 5_600_000


def test_companion_audio_artwork_is_downscaled(tmp_path: Path, build) -> None:
    src = tmp_path / "in"
    src.mkdir()
    make_mp3(src / "song.mp3")
    make_image(src / "song.jpg", 2000, 2000)
    rc, out = build(src, "--type", "audio")
    assert rc == 0
    probe = probe_image(_extract(out, "OEBPS/posters/item_001.jpg", tmp_path / "art.jpg"))
    assert probe.width <= 800


# --- Volume splitting -------------------------------------------------------------------------

def _sized_items(tmp_path: Path, sizes_mb: list[float]) -> list[MediaItem]:
    items = []
    for i, mb in enumerate(sizes_mb, start=1):
        p = tmp_path / f"f{i}.md"
        p.write_bytes(b"x" * int(mb * 1024 * 1024))
        items.append(MediaItem(index=i, source_path=p, kind="text", title=f"T{i}", processed_path=p))
    return items


def test_item_larger_than_the_volume_cap_is_reported(tmp_path: Path) -> None:
    cfg = BookConfig(title="B", items=_sized_items(tmp_path, [5, 1, 1]))
    warnings: list[str] = []
    volumes = split_into_volumes(cfg, 4, warnings=warnings)
    assert [len(v.items) for v in volumes] == [1, 2]
    assert len(warnings) == 1 and "f1.md" in warnings[0] and "4" in warnings[0]


def test_series_position_offsets_volume_numbers(tmp_path: Path) -> None:
    cfg = BookConfig(title="B", collection_name="S", collection_position=3,
                     items=_sized_items(tmp_path, [1.5, 1.5, 1.5]))
    volumes = split_into_volumes(cfg, 3.6)
    assert [v.collection_position for v in volumes] == [3, 4, 5]
    assert [v.title for v in volumes] == ["B — Vol. 1", "B — Vol. 2", "B — Vol. 3"]


# --- Accessibility metadata ---------------------------------------------------------------------

def _hazards(epub: Path) -> list[str]:
    return re.findall(r'accessibilityHazard">([^<]+)<', read_entry(epub, "OEBPS/content.opf"))


def test_text_book_declares_no_hazards(tmp_path: Path, build) -> None:
    rc, out = build(_text_book(tmp_path), "--type", "text")
    assert rc == 0 and _hazards(out) == ["none"]


def test_moving_images_declare_unknown_hazard(tmp_path: Path, build) -> None:
    src = tmp_path / "in"
    src.mkdir()
    make_gif(src / "loop.gif")
    rc, out = build(src, "--type", "image")
    assert rc == 0 and _hazards(out) == ["unknown"]


def test_video_declares_unknown_hazard(tmp_path: Path, build) -> None:
    src = tmp_path / "in"
    src.mkdir()
    make_mp4(src / "clip.mp4")
    rc, out = build(src)
    assert rc == 0 and _hazards(out) == ["unknown"]


# --- Smaller fixes ------------------------------------------------------------------------------

def test_cover_year_comes_from_the_publication_date() -> None:
    svg = render_cover_svg(BookConfig(title="T", date="1999-05-01"))
    assert "·  1999<" in svg and str(dt.datetime.now().year) not in svg


def test_audio_title_tag_replaces_filename_title(tmp_path: Path, build) -> None:
    src = tmp_path / "in"
    src.mkdir()
    make_mp3(src / "01_track.mp3", title="Real Song Name")
    rc, out = build(src, "--type", "audio")
    assert rc == 0 and "Real Song Name" in read_entry(out, "OEBPS/nav.xhtml")


def test_missing_manifest_subtitle_fails_at_discovery(tmp_path: Path) -> None:
    (tmp_path / "v.mp4").write_bytes(b"")
    (tmp_path / "book.yaml").write_text(
        "items:\n  - file: v.mp4\n    subtitles: [nope.vtt]\n", encoding="utf-8"
    )
    with pytest.raises(FileNotFoundError, match="nope.vtt"):
        discover_book(tmp_path)


def test_manifest_subtitle_must_be_vtt_or_srt(tmp_path: Path) -> None:
    (tmp_path / "v.mp4").write_bytes(b"")
    (tmp_path / "notes.txt").write_text("x", encoding="utf-8")
    (tmp_path / "book.yaml").write_text(
        "items:\n  - file: v.mp4\n    subtitles: [notes.txt]\n", encoding="utf-8"
    )
    with pytest.raises(ValueError, match="notes.txt"):
        discover_book(tmp_path)


def test_cache_key_distinguishes_same_named_files_in_different_folders(tmp_path: Path) -> None:
    paths = []
    for d in ("a", "b"):
        (tmp_path / d).mkdir()
        p = tmp_path / d / "clip.mp4"
        p.write_bytes(b"12345")
        os.utime(p, ns=(1_000_000_000, 1_000_000_000))
        paths.append(p)
    assert _cache_key(paths[0], {}) != _cache_key(paths[1], {})


def test_missing_rsvg_convert_is_reported_before_any_processing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    real_which = cli.shutil.which
    monkeypatch.setattr(cli.shutil, "which", lambda tool: None if tool == "rsvg-convert" else real_which(tool))
    processed: list[object] = []
    monkeypatch.setattr(cli, "process_media_item", lambda *a, **k: processed.append(a) or [])
    rc = cli.main([str(_text_book(tmp_path)), "--type", "text", "-o", str(tmp_path / "o.epub")])
    assert rc == 2 and processed == []
    assert "rsvg-convert" in capsys.readouterr().err


def test_failed_build_leaves_no_temp_file(tmp_path: Path) -> None:
    src = tmp_path / "a.md"
    src.write_text("x", encoding="utf-8")
    item = MediaItem(index=1, source_path=src, kind="text", title="T", processed_path=src,
                     subtitles=[SubtitleTrack(source_path=tmp_path / "missing.vtt")])
    out_dir = tmp_path / "out"
    with pytest.raises(OSError):
        build_epub(BookConfig(title="B", items=[item]), out_dir / "b.epub")
    assert list(out_dir.iterdir()) == []
