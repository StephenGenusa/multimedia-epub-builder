"""Shared fixtures: tiny generated media files and CLI/EPUB helpers."""

from __future__ import annotations

import subprocess
import zipfile
from pathlib import Path
from typing import Callable

import pytest

from epub_builder.cli import main as cli_main


def ffmpeg(*args: str) -> None:
    subprocess.run(
        ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", *args],
        check=True, stdin=subprocess.DEVNULL, capture_output=True,
    )


def make_image(path: Path, width: int = 64, height: int = 48) -> Path:
    ffmpeg("-f", "lavfi", "-i", f"color=c=red:s={width}x{height}", "-frames:v", "1", str(path))
    return path


def make_mp3(path: Path, title: str = "") -> Path:
    args = ["-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100:duration=1"]
    if title:
        args += ["-metadata", f"title={title}"]
    ffmpeg(*args, "-c:a", "libmp3lame", "-b:a", "64k", str(path))
    return path


def make_mp4(path: Path) -> Path:
    ffmpeg("-f", "lavfi", "-i", "testsrc2=size=160x90:rate=12:duration=1",
           "-c:v", "libx264", "-pix_fmt", "yuv420p", "-an", "-movflags", "+faststart", str(path))
    return path


def make_gif(path: Path) -> Path:
    ffmpeg("-f", "lavfi", "-i", "testsrc2=size=80x60:rate=5:duration=1", str(path))
    return path


@pytest.fixture
def build(tmp_path: Path) -> Callable[..., tuple[int, Path]]:
    """Run the CLI on a source folder; returns (exit code, output path)."""

    def _build(src: Path, *extra: str, cover: bool = False) -> tuple[int, Path]:
        out = tmp_path / "out.epub"
        args = [str(src), "-o", str(out), "--cache-dir", str(tmp_path / "cache"), *extra]
        if not cover:
            args.append("--no-generated-cover")
        return cli_main(args), out

    return _build


def read_entry(epub: Path, name: str) -> str:
    with zipfile.ZipFile(epub) as zf:
        return zf.read(name).decode("utf-8")


def entry_names(epub: Path) -> list[str]:
    with zipfile.ZipFile(epub) as zf:
        return zf.namelist()


def make_apng(path: Path, width: int = 80, height: int = 60) -> Path:
    ffmpeg("-f", "lavfi", "-i", f"testsrc2=size={width}x{height}:rate=5:duration=0.6",
           "-f", "apng", "-plays", "0", str(path))
    return path


def make_hdr_mp4(path: Path) -> Path:
    """A one-second HDR10-tagged 10-bit HEVC clip."""
    ffmpeg("-f", "lavfi", "-i", "testsrc2=size=160x90:rate=12:duration=1",
           "-c:v", "libx265", "-pix_fmt", "yuv420p10le",
           "-x265-params", "log-level=error:colorprim=bt2020:transfer=smpte2084:colormatrix=bt2020nc",
           "-color_primaries", "bt2020", "-color_trc", "smpte2084", "-colorspace", "bt2020nc",
           "-tag:v", "hvc1", "-an", str(path))
    return path


def make_mixed_book(src: Path) -> Path:
    """A folder with one of everything: video+subtitles, audio+transcript, images, Markdown, HTML."""
    (src / "part one").mkdir(parents=True)
    (src / "part two").mkdir()
    make_mp4(src / "part one" / "01_clip.mp4")
    (src / "part one" / "01_clip.en.srt").write_text("1\n00:00:00,000 --> 00:00:01,000\nHello\n")
    (src / "part one" / "01_clip.txt").write_text("A caption.\n\n" + "word " * 80)
    make_mp3(src / "part one" / "02_talk.mp3", title="The Talk")
    (src / "part one" / "02_talk.md").write_text("# Transcript\n\n" + "\n\n".join("para " * 60 for _ in range(12)))
    make_image(src / "part two" / "03_pic.png", 320, 240)
    make_gif(src / "part two" / "04_loop.gif")
    make_image(src / "part two" / "inline.png")
    (src / "part two" / "05_notes.md").write_text(
        "# Notes\n\n![pic](inline.png)\n\n| a | b |\n|---|---|\n| 1 | 2 |\n\n- a\n  - b\n\n"
        + "\n\n".join("text " * 70 for _ in range(15))
    )
    (src / "part two" / "06_page.html").write_text(
        "<html><head><title>Web Page</title><body><h2>Hi</h2><p>one<p>two "
        "<a href='https://example.com'>x</a><img src='inline.png'><ul><li>a<li>b</ul></body></html>"
    )
    (src / "about.md").write_text("About **me**.")
    (src / "contact.md").write_text("Mail hello@example.com or https://example.com")
    return src
