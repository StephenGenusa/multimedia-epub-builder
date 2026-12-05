"""Cover generator: renders the template's cover SVG and rasterizes it to PNG."""

from __future__ import annotations

import datetime as dt
import base64
import hashlib
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Optional

from .design import Design, design_for, render_template
from .fonts import fontconfig_file
from .models import BookConfig


def _format_total_runtime(total_seconds: float) -> str:
    total = max(int(round(total_seconds)), 0)
    hours, rem = divmod(total, 3600)
    mins, secs = divmod(rem, 60)
    if hours:
        return f"{hours}H {mins:02d}M"
    if mins:
        return f"{mins}M {secs:02d}S"
    return f"{secs}S"


def _book_type_labels(config: BookConfig) -> tuple[str, str]:
    """Return (kicker_prefix, count_and_runtime_meta) tailored to book_type."""
    count = len(config.items)
    bt = config.book_type

    kicker_map = {
        "video": "VIDEO EDITION",
        "audio": "AUDIOBOOK",
        "image": "VISUAL EDITION",
        "text": "DIGITAL EDITION",
        "mixed": "MULTIMEDIA EDITION",
    }
    noun_map = {
        "video": ("VIDEO", "VIDEOS"),
        "audio": ("TRACK", "TRACKS"),
        "image": ("IMAGE", "IMAGES"),
        "text": ("CHAPTER", "CHAPTERS"),
        "mixed": ("ITEM", "ITEMS"),
    }
    sing, plur = noun_map.get(bt, ("ITEM", "ITEMS"))
    count_label = f"{count:02d} {sing}" if count == 1 else f"{count:02d} {plur}"

    total_sec = sum(
        (it.final_probe.duration if it.final_probe and it.kind in ("video", "audio") else 0.0)
        for it in config.items
    )
    if total_sec > 0:
        meta_right = f"{count_label}  ·  {_format_total_runtime(total_sec)}"
    elif bt == "text":
        total_words = sum((it.final_probe.word_count if it.final_probe else 0) for it in config.items)
        meta_right = f"{count_label}  ·  {total_words:,} WORDS" if total_words > 0 else count_label
    else:
        meta_right = count_label

    return kicker_map.get(bt, "DIGITAL EDITION"), meta_right


def cover_context(config: BookConfig, design: Design, photos: Optional[list[str]] = None) -> dict[str, Any]:
    """Everything a cover template may use."""
    colors = design.palette.colors(design.cover_mode, config.book_type)
    kicker_prefix, meta_right = _book_type_labels(config)
    year_match = re.match(r"\d{4}", config.date or "")
    year = year_match.group(0) if year_match else str(dt.datetime.now().year)
    if config.collection_position is not None and config.volume_total and config.volume_total > 1:
        kicker = f"VOLUME {config.collection_position} OF {config.volume_total}  ·  {year}"
    elif config.collection_position is not None:
        kicker = f"VOLUME {config.collection_position}  ·  {year}"
    else:
        kicker = f"{kicker_prefix}  ·  {year}"
    landscape = config.layout == "fixed"
    return {
        "w": 1280 if landscape else 1200,
        "h": 720 if landscape else 1600,
        "c": colors,
        "k": colors["cover"],
        "mode": design.cover_mode,
        "template": design.template,
        "title": " ".join(config.title.split()) or "Digital Edition",
        "subtitle": " ".join(config.subtitle.split()),
        "author": config.author,
        "kicker": kicker,
        "kicker_prefix": kicker_prefix,
        "year": year,
        "meta_left": config.author.upper() if config.author else "CURATED EDITION",
        "meta_right": meta_right,
        "book_type": config.book_type,
        # Templates draw four emblems; a mixed book shares the video one.
        "emblem_type": config.book_type if config.book_type in ("audio", "image", "text") else "video",
        "count": len(config.items),
        "photos": list(photos or []),
    }


def render_cover_svg(config: BookConfig, photos: Optional[list[str]] = None) -> str:
    """Render the cover SVG from the book's template, palette and mode.

    `photos` are image data: URIs for templates' photo slots (see --photo-cover).
    """
    design = design_for(config)
    orientation = "landscape" if config.layout == "fixed" else "portrait"
    return render_template(
        f"{design.template.name}/cover_{orientation}.svg.j2", **cover_context(config, design, photos)
    ).lstrip()


def cover_photo_uris(sources: list[Path], cache_dir: Path, limit: int = 4) -> list[str]:
    """Turn pictures into JPEG data: URIs (longest edge 1200px) for a template's photo slots.

    Files that are missing or cannot be decoded are skipped.
    """
    out_dir = cache_dir / "covers"
    out_dir.mkdir(parents=True, exist_ok=True)
    uris: list[str] = []
    for source in sources:
        if len(uris) >= limit:
            break
        if not source.is_file():
            continue
        stat = source.stat()
        key = hashlib.sha256(f"{source.resolve()}|{stat.st_size}|{stat.st_mtime_ns}".encode()).hexdigest()[:16]
        jpg = out_dir / f"photo_{key}.jpg"
        if not (jpg.is_file() and jpg.stat().st_size > 0):
            res = subprocess.run(
                [
                    "ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", str(source),
                    "-frames:v", "1",
                    "-vf", "scale=w='if(gte(iw,ih),min(1200,iw),-2)':h='if(gte(iw,ih),-2,min(1200,ih))'",
                    "-q:v", "3", str(jpg),
                ],
                capture_output=True, text=True, stdin=subprocess.DEVNULL,
            )
            if res.returncode != 0 or not jpg.is_file():
                continue
        uris.append("data:image/jpeg;base64," + base64.b64encode(jpg.read_bytes()).decode("ascii"))
    return uris


def cover_photo_sources(config: BookConfig) -> list[Path]:
    """Pictures for a photo cover: the chosen photo, else the items' own images and posters."""
    if config.cover_photo is not None:
        return [config.cover_photo]
    sources: list[Path] = []
    for item in config.items:
        full = item.processed_path
        if item.kind == "image" and full and full.suffix.lower() in (".jpg", ".jpeg", ".png", ".webp"):
            sources.append(full)
        elif item.thumbnail_path and item.thumbnail_path.suffix.lower() != ".svg":
            sources.append(item.thumbnail_path)
    return sources


def rasterize_svg(svg_text: str, png_path: Path, cache_dir: Path, width: Optional[int] = None) -> Path:
    """Render SVG text to a PNG with rsvg-convert, with the bundled fonts available."""
    rsvg = shutil.which("rsvg-convert")
    if rsvg is None:
        raise RuntimeError(
            "Cannot generate raster cover image: 'rsvg-convert' not found on PATH. "
            "Install librsvg or pass --no-generated-cover / --cover <image>."
        )
    png_path.parent.mkdir(parents=True, exist_ok=True)
    svg_tmp = png_path.with_name(f".{png_path.stem}.svg")
    png_tmp = png_path.with_name(f".{png_path.stem}.tmp.png")
    svg_tmp.write_text(svg_text, encoding="utf-8")
    env = {**os.environ, "FONTCONFIG_FILE": str(fontconfig_file(cache_dir / "fontconfig"))}
    size_args = ["-w", str(width)] if width else []
    try:
        res = subprocess.run(
            [rsvg, "--unlimited", *size_args, "-f", "png", "-o", str(png_tmp), str(svg_tmp)],
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            env=env,
        )
        if res.returncode != 0 or not png_tmp.is_file() or png_tmp.stat().st_size == 0:
            raise RuntimeError(f"rsvg-convert failed: {res.stderr.strip()}")
        png_tmp.replace(png_path)
    finally:
        svg_tmp.unlink(missing_ok=True)
        png_tmp.unlink(missing_ok=True)
    return png_path


def generate_cover_image(
    config: BookConfig, cache_dir: Path, use_cache: bool = True, photos: Optional[list[str]] = None
) -> Path:
    """Render the cover SVG to a PNG with rsvg-convert, using the bundled fonts (cached)."""
    svg_text = render_cover_svg(config, photos)
    digest = hashlib.sha256(svg_text.encode("utf-8")).hexdigest()[:16]
    covers_dir = cache_dir / "covers"
    covers_dir.mkdir(parents=True, exist_ok=True)
    design = design_for(config)
    png_path = covers_dir / f"cover_{design.template.name}_{config.book_type}_{config.layout}_{digest}.png"

    if use_cache and png_path.is_file() and png_path.stat().st_size > 0:
        return png_path

    rasterize_svg(svg_text, png_path, cache_dir)
    return png_path
