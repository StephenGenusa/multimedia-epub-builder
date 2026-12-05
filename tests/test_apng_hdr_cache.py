"""Animated PNG handling, HDR tone mapping and cache pruning."""

from __future__ import annotations

import json
import os
import subprocess
import time
import zipfile
from pathlib import Path

import pytest

from conftest import entry_names, make_apng, make_hdr_mp4, make_image, make_mp4, read_entry
from epub_builder import media
from epub_builder.cache import clear_cache, prune_cache, record_use
from epub_builder.media import probe_image, probe_video


def _extract(epub: Path, name: str, dest: Path) -> Path:
    with zipfile.ZipFile(epub) as zf:
        dest.write_bytes(zf.read(name))
    return dest


# --- Animated PNG ---------------------------------------------------------------------------

def test_probe_distinguishes_animated_and_static_png(tmp_path: Path) -> None:
    assert probe_image(make_apng(tmp_path / "anim.png")).is_animated
    assert not probe_image(make_image(tmp_path / "still.png")).is_animated


def test_animated_png_is_kept_as_png_not_labelled_gif(tmp_path: Path, build) -> None:
    src = tmp_path / "in"
    src.mkdir()
    original = make_apng(src / "anim.png")
    rc, out = build(src, "--type", "image")
    assert rc == 0
    opf = read_entry(out, "OEBPS/content.opf")
    assert 'href="images/item_001.png" media-type="image/png"' in opf
    assert 'accessibilityHazard">unknown' in opf
    with zipfile.ZipFile(out) as zf:
        assert zf.read("OEBPS/images/item_001.png") == original.read_bytes()
    assert "GIF" not in read_entry(out, "OEBPS/pages/item_001.xhtml")


def test_animated_png_becomes_video_on_request(tmp_path: Path, build) -> None:
    src = tmp_path / "in"
    src.mkdir()
    make_apng(src / "anim.png")
    rc, out = build(src, "--type", "image", "--animated-as-video")
    assert rc == 0
    assert "OEBPS/videos/item_001.mp4" in entry_names(out)
    assert "<video" in read_entry(out, "OEBPS/pages/item_001.xhtml")


def test_oversized_animated_png_is_resized_and_stays_animated(tmp_path: Path, build) -> None:
    src = tmp_path / "in"
    src.mkdir()
    make_apng(src / "wide.png", width=3400, height=40)  # wider than Android's 3200px edge
    rc, out = build(src, "--type", "image", "--target", "android")
    assert rc == 0
    probe = probe_image(_extract(out, "OEBPS/images/item_001.png", tmp_path / "x.png"))
    assert probe.width <= 3200 and probe.is_animated


# --- HDR video --------------------------------------------------------------------------------

def test_probe_reports_hdr(tmp_path: Path) -> None:
    assert probe_video(make_hdr_mp4(tmp_path / "hdr.mp4")).is_hdr
    assert not probe_video(make_mp4(tmp_path / "sdr.mp4")).is_hdr


def test_hdr_video_is_tone_mapped_to_sdr(tmp_path: Path, build, capsys: pytest.CaptureFixture[str]) -> None:
    src = tmp_path / "in"
    src.mkdir()
    make_hdr_mp4(src / "hdr.mp4")
    rc, out = build(src)
    assert rc == 0
    assert "tone-mapped" in capsys.readouterr().out
    probe = probe_video(_extract(out, "OEBPS/videos/item_001.mp4", tmp_path / "x.mp4"))
    assert (probe.pix_fmt, probe.color_transfer, probe.is_hdr) == ("yuv420p", "bt709", False)


def test_hdr_without_zscale_filter_warns(
    tmp_path: Path, build, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(media, "_ffmpeg_has_filter", lambda name: False)
    src = tmp_path / "in"
    src.mkdir()
    make_hdr_mp4(src / "hdr.mp4")
    rc, _out = build(src)
    out = capsys.readouterr().out
    assert rc == 0
    assert "hdr.mp4" in out and "without tone mapping" in out


# --- Cache pruning ----------------------------------------------------------------------------

DAY = 86400


def _aged(path: Path, days: float) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * 10)
    old = time.time() - days * DAY
    os.utime(path, (old, old))
    return path


def test_prune_removes_only_stale_files_in_managed_folders(tmp_path: Path) -> None:
    cache = tmp_path / "cache"
    stale = _aged(cache / "videos" / "old.mp4", 40)
    fresh = _aged(cache / "videos" / "new.mp4", 2)
    used = _aged(cache / "images" / "old_but_used.jpg", 40)
    foreign = _aged(cache / "notes.txt", 400)
    foreign_dir = _aged(cache / "my_stuff" / "keep.mp4", 400)
    record_use(cache, [used])
    removed, freed = prune_cache(cache, max_age_days=30)
    assert (removed, freed) == (1, 10)
    assert not stale.exists()
    assert all(p.exists() for p in (fresh, used, foreign, foreign_dir))


def test_record_use_does_not_change_file_times(tmp_path: Path) -> None:
    cache = tmp_path / "cache"
    f = _aged(cache / "videos" / "a.mp4", 40)
    before = f.stat().st_mtime_ns
    record_use(cache, [f, tmp_path / "outside.mp4"])
    assert f.stat().st_mtime_ns == before
    index = json.loads((cache / "last_used.json").read_text())
    assert list(index) == ["videos/a.mp4"]


def test_prune_forgets_index_entries_for_missing_files(tmp_path: Path) -> None:
    cache = tmp_path / "cache"
    f = _aged(cache / "audio" / "a.mp3", 1)
    record_use(cache, [f])
    f.unlink()
    prune_cache(cache, max_age_days=30)
    assert json.loads((cache / "last_used.json").read_text()) == {}


def test_clear_cache_empties_managed_folders_only(tmp_path: Path) -> None:
    cache = tmp_path / "cache"
    gone = _aged(cache / "thumbnails" / "t.jpg", 0)
    kept = _aged(cache / "notes.txt", 0)
    assert clear_cache(cache) == (1, 10)
    assert not gone.exists() and kept.exists()


def test_build_prunes_stale_cache_files_but_keeps_what_it_used(tmp_path: Path, build) -> None:
    src = tmp_path / "in"
    src.mkdir()
    make_mp4(src / "clip.mp4")
    cache = tmp_path / "cache"
    stale = _aged(cache / "videos" / "leftover.mp4", 40)
    rc, _out = build(src)
    assert rc == 0 and not stale.exists()
    posters = list((cache / "posters").iterdir())
    assert len(posters) == 1
    # A poster last used long ago survives because this build used it again.
    old = time.time() - 40 * DAY
    os.utime(posters[0], (old, old))
    (cache / "last_used.json").write_text(json.dumps({f"posters/{posters[0].name}": old}))
    rc, _out = build(src)
    assert rc == 0 and posters[0].exists()


def test_cache_max_age_zero_disables_pruning(tmp_path: Path, build) -> None:
    src = tmp_path / "in"
    src.mkdir()
    (src / "a.md").write_text("x", encoding="utf-8")
    stale = _aged(tmp_path / "cache" / "videos" / "leftover.mp4", 400)
    rc, _out = build(src, "--type", "text", "--cache-max-age-days", "0")
    assert rc == 0 and stale.exists()


def test_clear_cache_flag_wipes_before_building(tmp_path: Path, build) -> None:
    src = tmp_path / "in"
    src.mkdir()
    (src / "a.md").write_text("x", encoding="utf-8")
    recent = _aged(tmp_path / "cache" / "videos" / "recent.mp4", 0)
    rc, _out = build(src, "--type", "text", "--clear-cache")
    assert rc == 0 and not recent.exists()
