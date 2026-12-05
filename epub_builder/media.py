"""Multi-media probing and target-aware ffmpeg processing (video, audio, image, text/HTML)."""

from __future__ import annotations

import functools
import hashlib
import json
import math
import re
import shutil
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Optional

from .html_ingest import make_image_rewriter, normalize_html_chapter
from .markdown import markdown_to_xhtml
from .models import (
    BundledAsset,
    CompressionSettings,
    MediaItem,
    ProbeInfo,
    SubtitleTrack,
)
from .targets import TargetProfile


def require_ffmpeg_tools() -> None:
    """Ensure ffmpeg and ffprobe are available on PATH."""
    missing = [tool for tool in ("ffmpeg", "ffprobe") if shutil.which(tool) is None]
    if missing:
        raise RuntimeError(f"Required media tool(s) not found on PATH: {', '.join(missing)}")


def _run_cmd(cmd: list[str]) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(cmd, capture_output=True, text=True, stdin=subprocess.DEVNULL)
    if result.returncode != 0:
        raise RuntimeError(
            f"Command failed (exit {result.returncode}): {' '.join(cmd)}\n"
            f"{result.stderr.strip()}"
        )
    return result


@functools.lru_cache(maxsize=None)
def _ffmpeg_has_filter(name: str) -> bool:
    """Whether this ffmpeg build includes the named filter."""
    result = subprocess.run(
        ["ffmpeg", "-hide_banner", "-filters"], capture_output=True, text=True, stdin=subprocess.DEVNULL
    )
    return any(line.split()[1:2] == [name] for line in result.stdout.splitlines())


# HDR (PQ/HLG, BT.2020) -> SDR BT.709: linearize, tone-map with the Hable curve, re-encode.
_TONEMAP_FILTER = (
    "zscale=t=linear:npl=100,format=gbrpf32le,zscale=p=bt709,"
    "tonemap=tonemap=hable:desat=0,zscale=t=bt709:m=bt709:r=tv,format=yuv420p"
)


def _cache_key(path: Path, extra: dict[str, object]) -> str:
    st = path.stat()
    payload = {
        "path": str(path.resolve()),
        "size": st.st_size,
        "mtime_ns": st.st_mtime_ns,
        **extra,
    }
    raw = json.dumps(payload, sort_keys=True).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]


def mime_for_path(path: Path) -> str:
    ext = path.suffix.lower()
    mapping = {
        ".mp4": "video/mp4",
        ".m4v": "video/mp4",
        ".mp3": "audio/mpeg",
        ".m4a": "audio/mp4",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".png": "image/png",
        ".gif": "image/gif",
        ".webp": "image/webp",
        ".svg": "image/svg+xml",
    }
    return mapping.get(ext, "application/octet-stream")


# ---------------------------------------------------------------------------
# Probing
# ---------------------------------------------------------------------------

def probe_video(path: Path) -> ProbeInfo:
    """Inspect a video file via ffprobe."""
    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        str(path),
    ]
    data = json.loads(_run_cmd(cmd).stdout)
    streams = data.get("streams", [])
    fmt = data.get("format", {})

    video_stream = next((s for s in streams if s.get("codec_type") == "video"), None)
    if video_stream is None:
        raise ValueError(f"No video stream found in {path}")
    audio_stream = next((s for s in streams if s.get("codec_type") == "audio"), None)

    duration_raw = fmt.get("duration") or video_stream.get("duration") or "0"
    try:
        duration = max(float(duration_raw), 0.0)
    except ValueError:
        duration = 0.0

    return ProbeInfo(
        media_kind="video",
        width=int(video_stream.get("width") or 0),
        height=int(video_stream.get("height") or 0),
        duration=duration,
        video_codec=str(video_stream.get("codec_name") or "unknown").lower(),
        pix_fmt=str(video_stream.get("pix_fmt") or "unknown").lower(),
        color_transfer=str(video_stream.get("color_transfer") or "").lower(),
        has_audio=audio_stream is not None,
        audio_codec=str(audio_stream.get("codec_name")).lower() if audio_stream else None,
        sample_rate=int(audio_stream.get("sample_rate") or 0) if audio_stream else 0,
        channels=int(audio_stream.get("channels") or 0) if audio_stream else 0,
        size_bytes=path.stat().st_size,
    )


def probe_audio(path: Path) -> ProbeInfo:
    """Inspect an audio file via ffprobe (codec, duration, sample rate, embedded cover art)."""
    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        str(path),
    ]
    data = json.loads(_run_cmd(cmd).stdout)
    streams = data.get("streams", [])
    fmt = data.get("format", {})
    tags = {k.lower(): str(v) for k, v in (fmt.get("tags") or {}).items()}

    audio_stream = next((s for s in streams if s.get("codec_type") == "audio"), None)
    if audio_stream is None:
        raise ValueError(f"No audio stream found in {path}")

    has_art = any(
        s.get("codec_type") == "video"
        and (s.get("disposition", {}).get("attached_pic") == 1 or s.get("codec_name") in ("mjpeg", "png"))
        for s in streams
    )

    duration_raw = fmt.get("duration") or audio_stream.get("duration") or "0"
    try:
        duration = max(float(duration_raw), 0.0)
    except ValueError:
        duration = 0.0

    return ProbeInfo(
        media_kind="audio",
        duration=duration,
        has_audio=True,
        audio_codec=str(audio_stream.get("codec_name") or "unknown").lower(),
        sample_rate=int(audio_stream.get("sample_rate") or 0),
        channels=int(audio_stream.get("channels") or 0),
        has_embedded_art=has_art,
        tag_title=tags.get("title", "").strip(),
        tag_artist=tags.get("artist", "").strip(),
        size_bytes=path.stat().st_size,
    )


def _webp_is_animated(path: Path) -> bool:
    """Read the animation bit of the VP8X header; only extended WebP files can be animated."""
    with path.open("rb") as fh:
        header = fh.read(21)
    if len(header) < 21 or header[:4] != b"RIFF" or header[8:16] != b"WEBPVP8X":
        return False
    return bool(header[20] & 0x02)


def _png_is_animated(path: Path) -> bool:
    """True for an APNG: an acTL chunk announcing more than one frame precedes the image data."""
    with path.open("rb") as fh:
        if fh.read(8) != b"\x89PNG\r\n\x1a\n":
            return False
        while True:
            header = fh.read(8)
            if len(header) < 8:
                return False
            length = int.from_bytes(header[:4], "big")
            chunk = header[4:]
            if chunk == b"acTL":
                return int.from_bytes(fh.read(4), "big") > 1
            if chunk in (b"IDAT", b"IEND"):
                return False
            fh.seek(length + 4, 1)


def _probe_svg(path: Path) -> ProbeInfo:
    width, height = 0, 0
    try:
        root = ET.fromstring(path.read_text(encoding="utf-8", errors="replace"))
        vb = root.attrib.get("viewBox")
        if vb:
            parts = re.split(r"[\s,]+", vb.strip())
            if len(parts) == 4:
                width = int(round(float(parts[2])))
                height = int(round(float(parts[3])))
        if not width and root.attrib.get("width"):
            m = re.match(r"(\d+(?:\.\d+)?)", root.attrib["width"])
            if m:
                width = int(round(float(m.group(1))))
        if not height and root.attrib.get("height"):
            m = re.match(r"(\d+(?:\.\d+)?)", root.attrib["height"])
            if m:
                height = int(round(float(m.group(1))))
    except (ET.ParseError, ValueError):
        pass
    return ProbeInfo(
        media_kind="image",
        width=width,
        height=height,
        video_codec="svg",
        frame_count=1,
        has_alpha=True,
        size_bytes=path.stat().st_size,
    )


def probe_image(path: Path) -> ProbeInfo:
    """Inspect a raster or SVG image, detecting dimensions, alpha, and animation."""
    ext = path.suffix.lower()
    if ext == ".svg":
        return _probe_svg(path)

    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
    ]
    if ext in (".gif", ".webp"):
        cmd.append("-count_packets")
    cmd.append(str(path))

    data = json.loads(_run_cmd(cmd).stdout)
    streams = data.get("streams", [])
    v = next((s for s in streams if s.get("codec_type") == "video"), None)
    if v is None:
        raise ValueError(f"Could not inspect image {path}")

    pix_fmt = str(v.get("pix_fmt") or "unknown").lower()
    has_alpha = any(tok in pix_fmt for tok in ("rgba", "bgra", "yuva", "ya8", "ya16", "argb", "abgr", "pal8"))

    frames = 1
    if (ext == ".webp" and _webp_is_animated(path)) or (ext == ".png" and _png_is_animated(path)):
        frames = 2
    else:
        for key in ("nb_read_packets", "nb_frames"):
            raw_f = v.get(key)
            if raw_f and str(raw_f).isdigit():
                frames = max(frames, int(raw_f))

    return ProbeInfo(
        media_kind="image",
        width=int(v.get("width") or 0),
        height=int(v.get("height") or 0),
        video_codec=str(v.get("codec_name") or "unknown").lower(),
        pix_fmt=pix_fmt,
        frame_count=frames,
        has_alpha=has_alpha,
        size_bytes=path.stat().st_size,
    )


# ---------------------------------------------------------------------------
# Helpers: Video, Subtitles, Posters, Audio, Images
# ---------------------------------------------------------------------------

def _build_video_scale_filter(max_height: Optional[int]) -> str:
    if max_height is not None:
        return (
            f"scale=w='max(2\\,trunc(iw*min(1\\,{max_height}/ih)/2)*2)'"
            f":h='max(2\\,trunc(ih*min(1\\,{max_height}/ih)/2)*2)'"
        )
    return "scale=w='max(2\\,trunc(iw/2)*2)':h='max(2\\,trunc(ih/2)*2)'"


def extract_poster(
    video_path: Path,
    probe: ProbeInfo,
    cache_dir: Path,
    poster_time: Optional[float] = None,
    use_cache: bool = True,
) -> Path:
    """Extract a crisp JPEG poster image from a video."""
    if poster_time is not None:
        ts = max(0.0, min(poster_time, max(probe.duration - 0.05, 0.0)))
    elif probe.duration > 1.0:
        ts = min(max(probe.duration * 0.15, 0.5), max(probe.duration - 0.2, 0.0))
    else:
        ts = 0.0

    key = _cache_key(video_path, {"kind": "poster", "ts": round(ts, 3)})
    posters_dir = cache_dir / "posters"
    posters_dir.mkdir(parents=True, exist_ok=True)
    out_path = posters_dir / f"{video_path.stem}_{key}.jpg"

    if use_cache and out_path.is_file() and out_path.stat().st_size > 0:
        return out_path

    def _run_extract(seek_sec: float) -> None:
        cmd = [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-ss",
            f"{seek_sec:.3f}",
            "-i",
            str(video_path),
            "-map",
            "0:v:0",
            "-frames:v",
            "1",
            "-vf",
            "scale=w='min(1280\\,iw)':h=-2",
            "-q:v",
            "3",
            str(out_path),
        ]
        _run_cmd(cmd)

    _run_extract(ts)
    if (not out_path.is_file() or out_path.stat().st_size == 0) and ts > 0:
        _run_extract(0.0)
    if not out_path.is_file() or out_path.stat().st_size == 0:
        raise RuntimeError(f"Failed to extract poster frame from {video_path}")
    return out_path


def prepare_subtitle(
    track: SubtitleTrack,
    cache_dir: Path,
    use_cache: bool = True,
) -> Path:
    """Return a WebVTT (.vtt) path, converting .srt via ffmpeg if needed."""
    src = track.source_path
    if not src.is_file():
        raise FileNotFoundError(f"Subtitle file not found: {src}")
    if src.suffix.lower() == ".vtt":
        track.processed_vtt_path = src
        return src

    key = _cache_key(src, {"kind": "vtt"})
    subs_dir = cache_dir / "subtitles"
    subs_dir.mkdir(parents=True, exist_ok=True)
    out_path = subs_dir / f"{src.stem}_{key}.vtt"

    if use_cache and out_path.is_file() and out_path.stat().st_size > 0:
        track.processed_vtt_path = out_path
        return out_path

    tmp_path = subs_dir / f".{src.stem}_{key}.tmp.vtt"
    _run_cmd([
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-i", str(src), "-f", "webvtt", str(tmp_path),
    ])
    tmp_path.replace(out_path)
    track.processed_vtt_path = out_path
    return out_path


def _compute_image_target_dims(
    width: int,
    height: int,
    max_edge: Optional[int],
    max_pixels: Optional[int],
) -> tuple[int, int]:
    """Compute target image (w, h) respecting both max_edge and max_pixels without upscaling."""
    if width <= 0 or height <= 0:
        return width, height
    scale = 1.0
    if max_edge and max(width, height) > max_edge:
        scale = min(scale, max_edge / max(width, height))
    if max_pixels and (width * height) > max_pixels:
        scale = min(scale, math.sqrt(max_pixels / (width * height)))
    if scale >= 1.0:
        return width, height
    new_w = max(2, int(width * scale) // 2 * 2)
    new_h = max(2, int(height * scale) // 2 * 2)
    return new_w, new_h


def _make_image_thumbnail(
    image_path: Path,
    probe: ProbeInfo,
    cache_dir: Path,
    use_cache: bool = True,
) -> Path:
    """Create a lightweight JPEG thumbnail (<= 640px wide) for visual TOC grids."""
    if image_path.suffix.lower() == ".svg":
        rsvg = shutil.which("rsvg-convert")
        if rsvg is None:
            return image_path
        key = _cache_key(image_path, {"kind": "svg_thumb"})
        thumbs = cache_dir / "thumbnails"
        thumbs.mkdir(parents=True, exist_ok=True)
        out_png = thumbs / f"{image_path.stem}_{key}.png"
        if use_cache and out_png.is_file() and out_png.stat().st_size > 0:
            return out_png
        _run_cmd([rsvg, "-w", "640", "-f", "png", "-o", str(out_png), str(image_path)])
        return out_png

    key = _cache_key(image_path, {"kind": "img_thumb"})
    thumbs = cache_dir / "thumbnails"
    thumbs.mkdir(parents=True, exist_ok=True)
    out_jpg = thumbs / f"{image_path.stem}_{key}.jpg"
    if use_cache and out_jpg.is_file() and out_jpg.stat().st_size > 0:
        return out_jpg

    _run_cmd([
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-i", str(image_path),
        "-frames:v", "1",
        "-vf", "scale=w='min(640\\,iw)':h=-2",
        "-q:v", "4",
        str(out_jpg),
    ])
    return out_jpg


def _convert_animated_to_mp4(
    source: Path,
    src_probe: ProbeInfo,
    settings: CompressionSettings,
    target: TargetProfile,
    cache_dir: Path,
) -> tuple[Path, ProbeInfo, bool]:
    """Convert an animated GIF or animated WebP cleanly into a looping H.264 MP4."""
    eff_crf = settings.crf if settings.crf is not None else 23
    eff_max_h = settings.max_height or (1080 if target.max_image_edge is None else min(1080, target.max_image_edge))
    key = _cache_key(
        source,
        {"kind": "anim_mp4", "crf": eff_crf, "max_h": eff_max_h},
    )
    vdir = cache_dir / "videos"
    vdir.mkdir(parents=True, exist_ok=True)
    out_mp4 = vdir / f"{source.stem}_{key}.mp4"
    if settings.use_cache and out_mp4.is_file() and out_mp4.stat().st_size > 0:
        return out_mp4, probe_video(out_mp4), True

    tmp_mp4 = vdir / f".{source.stem}_{key}.tmp.mp4"
    ffmpeg_input = source
    bridge_gif: Optional[Path] = None
    if source.suffix.lower() == ".webp":
        # ffmpeg's built-in webp decoder does not decode multi-frame ANMF animated WebP;
        # coalesce via ImageMagick convert to a temporary GIF preserving frame timing.
        convert_bin = shutil.which("convert") or shutil.which("magick")
        if convert_bin is None:
            raise RuntimeError(
                f"Cannot convert animated WebP '{source.name}': ffmpeg cannot decode animated WebP "
                "and ImageMagick ('convert'/'magick') was not found on PATH."
            )
        bridge_gif = vdir / f".{source.stem}_{key}.bridge.gif"
        _run_cmd([convert_bin, str(source), "-coalesce", str(bridge_gif)])
        ffmpeg_input = bridge_gif

    input_format = ["-f", "apng"] if ffmpeg_input.suffix.lower() == ".png" else []
    try:
        _run_cmd([
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            *input_format, "-i", str(ffmpeg_input),
            "-vf", _build_video_scale_filter(eff_max_h),
            "-c:v", "libx264", "-preset", "medium", "-crf", str(eff_crf),
            "-pix_fmt", "yuv420p", "-profile:v", "high",
            "-an", "-movflags", "+faststart",
            str(tmp_mp4),
        ])
    finally:
        if bridge_gif is not None:
            bridge_gif.unlink(missing_ok=True)
    tmp_mp4.replace(out_mp4)
    return out_mp4, probe_video(out_mp4), False


def process_standalone_image(
    source: Path,
    settings: CompressionSettings,
    target: TargetProfile,
    cache_dir: Path,
) -> tuple[Path, ProbeInfo, str]:
    """Convert/resize a static image (e.g. inline HTML <img>) for the target device profile."""
    src_probe = probe_image(source)
    ext = source.suffix.lower()
    if ext == ".svg":
        return source, src_probe, "pass-through (svg)"

    needs_conv, reason = target.needs_image_conversion(source, src_probe)
    eff_max_edge = target.max_image_edge
    if settings.enabled and settings.image_max_edge:
        eff_max_edge = (
            min(eff_max_edge, settings.image_max_edge) if eff_max_edge else settings.image_max_edge
        )
    new_w, new_h = _compute_image_target_dims(
        src_probe.width, src_probe.height, eff_max_edge, target.max_image_pixels
    )
    needs_resize = (new_w != src_probe.width or new_h != src_probe.height)
    should_process = needs_conv or needs_resize or settings.enabled

    if not should_process:
        return source, src_probe, "pass-through"

    out_ext = ".png" if (src_probe.has_alpha and ext in (".png", ".webp", ".tiff", ".tif", ".gif")) else ".jpg"
    q_val = settings.image_quality if settings.image_quality is not None else 3
    key = _cache_key(
        source,
        {"kind": "img", "ext": out_ext, "w": new_w, "h": new_h, "q": q_val},
    )
    idir = cache_dir / "images"
    idir.mkdir(parents=True, exist_ok=True)
    out_path = idir / f"{source.stem}_{key}{out_ext}"

    if settings.use_cache and out_path.is_file() and out_path.stat().st_size > 0:
        return out_path, probe_image(out_path), "cached image"

    tmp_path = idir / f".{source.stem}_{key}.tmp{out_ext}"
    cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", str(source), "-frames:v", "1"]
    if needs_resize and new_w > 0 and new_h > 0:
        cmd.extend(["-vf", f"scale={new_w}:{new_h}"])
    if out_ext == ".jpg":
        cmd.extend(["-q:v", str(q_val)])
    cmd.append(str(tmp_path))
    _run_cmd(cmd)
    tmp_path.replace(out_path)
    final_probe = probe_image(out_path)

    # Size guard if original was already target-compatible and didn't need resize
    if not needs_conv and not needs_resize and not settings.force_reencode and final_probe.size_bytes >= src_probe.size_bytes:
        return source, src_probe, "kept original (already smaller)"

    action = f"converted ({reason})" if reason else f"compressed ({settings.preset})"
    return out_path, final_probe, action


# ---------------------------------------------------------------------------
# Per-Kind Media Processors
# ---------------------------------------------------------------------------

def _process_video_item(
    item: MediaItem,
    settings: CompressionSettings,
    target: TargetProfile,
    cache_dir: Path,
) -> list[str]:
    warnings: list[str] = []
    source = item.source_path
    src_probe = probe_video(source)
    item.source_probe = src_probe

    needs_compat = target.needs_video_conversion(source, src_probe)
    min_bytes = int(settings.min_size_mb * 1024 * 1024)
    should_transcode = needs_compat or (
        settings.enabled and (settings.force_reencode or src_probe.size_bytes >= min_bytes)
    )

    if not should_transcode:
        item.processed_path = source
        item.final_probe = src_probe
        item.mime_type = "video/mp4"
        item.action = "pass-through" if not settings.enabled else f"skipped (< {settings.min_size_mb:g} MB)"
    else:
        eff_crf = settings.crf if settings.crf is not None else 22
        eff_max_height = settings.max_height
        eff_audio = settings.audio_bitrate or "128k"
        tone_map = src_probe.is_hdr and _ffmpeg_has_filter("zscale") and _ffmpeg_has_filter("tonemap")
        if src_probe.is_hdr and not tone_map:
            warnings.append(
                f"{source.name}: HDR video converted without tone mapping (this ffmpeg build "
                "has no zscale/tonemap filter); colours may look washed out."
            )
        key = _cache_key(
            source,
            {
                "kind": "video",
                "tone_map": tone_map,
                "crf": eff_crf,
                "max_height": eff_max_height,
                "audio_bitrate": eff_audio,
                "fps": settings.fps,
            },
        )
        vdir = cache_dir / "videos"
        vdir.mkdir(parents=True, exist_ok=True)
        encoded_path = vdir / f"{source.stem}_{key}.mp4"

        if settings.use_cache and encoded_path.is_file() and encoded_path.stat().st_size > 0:
            enc_probe = probe_video(encoded_path)
            cache_hit = True
        else:
            tmp_path = vdir / f".{source.stem}_{key}.tmp.mp4"
            cmd = [
                "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                "-i", str(source),
                "-map", "0:v:0", "-map", "0:a:0?", "-sn", "-dn",
                "-vf", (f"{_TONEMAP_FILTER}," if tone_map else "") + _build_video_scale_filter(eff_max_height),
                "-c:v", "libx264", "-preset", "medium", "-crf", str(eff_crf),
                "-pix_fmt", "yuv420p", "-profile:v", "high",
                "-movflags", "+faststart",
            ]
            if tone_map:
                cmd.extend(["-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709"])
            if settings.fps is not None:
                cmd.extend(["-r", f"{settings.fps:g}"])
            if src_probe.has_audio:
                cmd.extend(["-c:a", "aac", "-b:a", eff_audio, "-ar", "44100", "-ac", "2"])
            else:
                cmd.append("-an")
            cmd.append(str(tmp_path))
            _run_cmd(cmd)
            tmp_path.replace(encoded_path)
            enc_probe = probe_video(encoded_path)
            cache_hit = False

        if (
            not needs_compat
            and not settings.force_reencode
            and enc_probe.size_bytes >= src_probe.size_bytes
        ):
            item.processed_path = source
            item.final_probe = src_probe
            item.action = "kept original (already smaller)"
        else:
            item.processed_path = encoded_path
            item.final_probe = enc_probe
            if cache_hit:
                item.action = "cached transcode"
            elif needs_compat and not settings.enabled:
                hdr_note = ", HDR tone-mapped" if tone_map else ""
                item.action = (
                    f"auto-converted H.264 (from {src_probe.video_codec}/{source.suffix.lstrip('.')}{hdr_note})"
                )
            else:
                item.action = f"resampled ({settings.preset})"
        item.mime_type = "video/mp4"

    assert item.processed_path is not None and item.final_probe is not None
    item.thumbnail_path = extract_poster(
        video_path=item.processed_path,
        probe=item.final_probe,
        cache_dir=cache_dir,
        poster_time=item.poster_time,
        use_cache=settings.use_cache,
    )
    for track in item.subtitles:
        prepare_subtitle(track, cache_dir=cache_dir, use_cache=settings.use_cache)
    return warnings


def _extract_audio_art(source: Path, has_embedded_art: bool, cache_dir: Path, use_cache: bool) -> Optional[Path]:
    """Return album art no wider than 800px: embedded art, else a companion <stem>.jpg/.png."""
    art_dir = cache_dir / "thumbnails"
    candidates: list[tuple[Path, str]] = []
    if has_embedded_art:
        candidates.append((source, "audio_art"))
    for ext in (".jpg", ".jpeg", ".png"):
        cand = source.with_suffix(ext)
        if cand.is_file():
            candidates.append((cand.resolve(), "audio_art_file"))
            break

    for art_source, kind in candidates:
        key = _cache_key(art_source, {"kind": kind})
        art_dir.mkdir(parents=True, exist_ok=True)
        out_jpg = art_dir / f"{art_source.stem}_{key}.jpg"
        if use_cache and out_jpg.is_file() and out_jpg.stat().st_size > 0:
            return out_jpg
        try:
            _run_cmd([
                "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                "-i", str(art_source), "-an", "-map", "0:v:0",
                "-frames:v", "1", "-vf", "scale=w='min(800\\,iw)':h=-2",
                "-q:v", "3", str(out_jpg),
            ])
        except RuntimeError:
            continue
        if out_jpg.is_file() and out_jpg.stat().st_size > 0:
            return out_jpg
    return None


def prepare_cover_image(
    cover: Path,
    settings: CompressionSettings,
    target: TargetProfile,
    cache_dir: Path,
) -> Path:
    """Convert or downscale a custom cover so it meets the target's image limits."""
    out_path, _probe, _action = process_standalone_image(cover, settings, target, cache_dir)
    return out_path


def _process_audio_item(
    item: MediaItem,
    settings: CompressionSettings,
    target: TargetProfile,
    cache_dir: Path,
) -> list[str]:
    warnings: list[str] = []
    source = item.source_path
    src_probe = probe_audio(source)
    item.source_probe = src_probe
    if item.title_is_auto and src_probe.tag_title:
        item.title = src_probe.tag_title

    needs_compat = target.needs_audio_conversion(source, src_probe)
    min_bytes = int(settings.min_size_mb * 1024 * 1024)
    should_transcode = needs_compat or (
        settings.enabled and (settings.force_reencode or src_probe.size_bytes >= min_bytes)
    )

    if not should_transcode:
        item.processed_path = source
        item.final_probe = src_probe
        item.mime_type = mime_for_path(source)
        item.action = "pass-through" if not settings.enabled else f"skipped (< {settings.min_size_mb:g} MB)"
    else:
        # Keep native ext when compressing native mp3/m4a; use target's preferred ext when converting
        out_ext = (
            source.suffix.lower()
            if (not needs_compat and source.suffix.lower() in target.native_audio_exts)
            else target.preferred_audio_ext
        )
        eff_bitrate = settings.audio_bitrate or "128k"
        eff_channels = settings.audio_channels or min(src_probe.channels or 2, 2)
        key = _cache_key(
            source,
            {"kind": "audio", "ext": out_ext, "br": eff_bitrate, "ch": eff_channels},
        )
        adir = cache_dir / "audio"
        adir.mkdir(parents=True, exist_ok=True)
        out_path = adir / f"{source.stem}_{key}{out_ext}"

        if settings.use_cache and out_path.is_file() and out_path.stat().st_size > 0:
            enc_probe = probe_audio(out_path)
            cache_hit = True
        else:
            tmp_path = adir / f".{source.stem}_{key}.tmp{out_ext}"
            cmd = [
                "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                "-i", str(source), "-vn", "-sn", "-dn",
                "-ar", "44100", "-ac", str(eff_channels), "-b:a", eff_bitrate,
            ]
            if out_ext == ".mp3":
                cmd.extend(["-c:a", "libmp3lame"])
            else:
                cmd.extend(["-c:a", "aac", "-movflags", "+faststart"])
            cmd.append(str(tmp_path))
            _run_cmd(cmd)
            tmp_path.replace(out_path)
            enc_probe = probe_audio(out_path)
            cache_hit = False

        if (
            not needs_compat
            and not settings.force_reencode
            and enc_probe.size_bytes >= src_probe.size_bytes
        ):
            item.processed_path = source
            item.final_probe = src_probe
            item.mime_type = mime_for_path(source)
            item.action = "kept original (already smaller)"
        else:
            item.processed_path = out_path
            item.final_probe = enc_probe
            item.mime_type = mime_for_path(out_path)
            if cache_hit:
                item.action = "cached audio"
            elif needs_compat and not settings.enabled:
                item.action = f"auto-converted {out_ext.lstrip('.')} (from {src_probe.audio_codec})"
            else:
                item.action = f"compressed audio ({settings.preset}, {eff_bitrate})"

    item.thumbnail_path = _extract_audio_art(
        source, src_probe.has_embedded_art, cache_dir, use_cache=settings.use_cache
    )
    return warnings


def _process_image_item(
    item: MediaItem,
    settings: CompressionSettings,
    target: TargetProfile,
    cache_dir: Path,
) -> list[str]:
    warnings: list[str] = []
    source = item.source_path
    src_probe = probe_image(source)
    item.source_probe = src_probe
    ext = source.suffix.lower()

    if src_probe.is_animated:
        # Animated WebP (inconsistent across Apple/Android) OR Animated GIF with --animated-as-video:
        # convert cleanly to a looping H.264 MP4 rather than exploding into frames!
        if ext == ".webp" or target.animated_as_video or not target.allow_animated_gif:
            out_mp4, vid_probe, cached = _convert_animated_to_mp4(
                source, src_probe, settings, target, cache_dir
            )
            item.kind = "video"
            item.is_animated_loop = True
            item.processed_path = out_mp4
            item.final_probe = vid_probe
            item.mime_type = "video/mp4"
            item.thumbnail_path = extract_poster(
                out_mp4, vid_probe, cache_dir, poster_time=0.0, use_cache=settings.use_cache
            )
            item.action = (
                "cached animated MP4"
                if cached
                else f"animated {ext.lstrip('.')} -> looping MP4"
            )
            return warnings

        # Keep an animated GIF or PNG animated; only resize it when it exceeds the target's limits.
        kind_label = "PNG" if ext == ".png" else "GIF"
        needs_conv, reason = target.needs_image_conversion(source, src_probe)
        if not needs_conv:
            item.processed_path = source
            item.final_probe = src_probe
            item.action = f"pass-through (animated {kind_label})"
            if "android" in target.targets:
                warnings.append(
                    f"{source.name}: animated {kind_label} kept intact; some Android readers show only "
                    "the first frame (pass --animated-as-video to convert it to a looping MP4)."
                )
        else:
            new_w, new_h = _compute_image_target_dims(
                src_probe.width, src_probe.height, target.max_image_edge, target.max_image_pixels
            )
            key = _cache_key(source, {"kind": "anim_image", "w": new_w, "h": new_h})
            idir = cache_dir / "images"
            idir.mkdir(parents=True, exist_ok=True)
            out_anim = idir / f"{source.stem}_{key}{ext}"
            if settings.use_cache and out_anim.is_file() and out_anim.stat().st_size > 0:
                item.action = f"cached resized animated {kind_label}"
            else:
                tmp_anim = idir / f".{source.stem}_{key}.tmp{ext}"
                scale = f"scale={new_w}:{new_h}:flags=lanczos"
                if ext == ".png":
                    io_args = ["-f", "apng", "-i", str(source), "-vf", scale, "-f", "apng", "-plays", "0"]
                else:
                    palette = f"{scale},split[s0][s1];[s0]palettegen[p];[s1][p]paletteuse"
                    io_args = ["-i", str(source), "-vf", palette]
                _run_cmd(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", *io_args, str(tmp_anim)])
                tmp_anim.replace(out_anim)
                item.action = f"resized animated {kind_label} ({reason})"
            item.processed_path = out_anim
            item.final_probe = probe_image(out_anim)
        item.mime_type = mime_for_path(item.processed_path)

        assert item.processed_path is not None and item.final_probe is not None
        item.thumbnail_path = _make_image_thumbnail(
            item.processed_path, item.final_probe, cache_dir, use_cache=settings.use_cache
        )
        return warnings

    # Static raster image or SVG
    out_path, final_probe, action = process_standalone_image(source, settings, target, cache_dir)
    item.processed_path = out_path
    item.final_probe = final_probe
    item.mime_type = mime_for_path(out_path)
    item.action = action
    item.thumbnail_path = _make_image_thumbnail(
        out_path, final_probe, cache_dir, use_cache=settings.use_cache
    )
    return warnings


def _process_text_item(
    item: MediaItem,
    settings: CompressionSettings,
    target: TargetProfile,
    cache_dir: Path,
) -> list[str]:
    source = item.source_path
    ext = source.suffix.lower()
    size_bytes = source.stat().st_size

    asset_counter = 0
    seen_assets: dict[Path, str] = {}

    def _resolve_local_img(abs_img: Path) -> Optional[str]:
        nonlocal asset_counter
        if abs_img in seen_assets:
            return seen_assets[abs_img]
        out_img, _probe, _act = process_standalone_image(abs_img, settings, target, cache_dir)
        asset_counter += 1
        out_ext = out_img.suffix.lower() or ".jpg"
        zip_href = f"assets/item_{item.index:03d}_img_{asset_counter:02d}{out_ext}"
        rel_from_page = f"../{zip_href}"
        seen_assets[abs_img] = rel_from_page
        item.bundled_assets.append(
            BundledAsset(
                source_path=abs_img,
                processed_path=out_img,
                zip_href=zip_href,
                mime_type=mime_for_path(out_img),
            )
        )
        return rel_from_page

    asset_root = item.asset_root or source.parent
    warnings: list[str] = []

    if ext in (".html", ".htm", ".xhtml"):
        chapter = normalize_html_chapter(
            source, image_resolver=_resolve_local_img, asset_root=asset_root
        )
        warnings = chapter.warnings
        word_count = chapter.word_count
        if chapter.title and item.title_is_auto:
            item.title = chapter.title
        item.html_body = chapter.body
        item.mime_type = "application/xhtml+xml"
        kind_label = "HTML -> XHTML5"
    else:
        raw_text = source.read_text(encoding="utf-8-sig", errors="replace").strip()
        word_count = len(raw_text.split())

        def _warn(msg: str) -> None:
            full = f"{source.name}: {msg}"
            if full not in warnings:
                warnings.append(full)

        item.text_content = raw_text
        item.html_body = markdown_to_xhtml(
            raw_text,
            image_rewriter=make_image_rewriter(source.parent, asset_root, _resolve_local_img, _warn),
            warn=_warn,
        )
        item.mime_type = "text/markdown" if ext == ".md" else "text/plain"
        kind_label = f"{ext.lstrip('.')} chapter"

    probe = ProbeInfo(media_kind="text", word_count=word_count, size_bytes=size_bytes)
    item.source_probe = probe
    item.final_probe = probe
    item.processed_path = source
    asset_note = f", {len(item.bundled_assets)} local images bundled" if item.bundled_assets else ""
    item.action = f"{kind_label} ({word_count} words{asset_note})"
    return warnings


def process_media_item(
    item: MediaItem,
    settings: CompressionSettings,
    target: TargetProfile,
    cache_dir: Path,
) -> list[str]:
    """Dispatch media probing and target-aware processing based on item.kind."""
    if item.kind == "video":
        return _process_video_item(item, settings, target, cache_dir)
    if item.kind == "audio":
        return _process_audio_item(item, settings, target, cache_dir)
    if item.kind == "image":
        return _process_image_item(item, settings, target, cache_dir)
    if item.kind == "text":
        return _process_text_item(item, settings, target, cache_dir)
    raise ValueError(f"Unsupported media kind: {item.kind}")
