"""Data models, book types, and compression presets for the EPUB 3 ebook builder."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, Optional

MediaKind = Literal["video", "audio", "image", "text"]

VALID_BOOK_TYPES = ("video", "audio", "image", "text", "mixed")
VALID_THEMES = ("cinema", "full", "editorial", "auto")
VALID_LAYOUTS = ("reflowable", "fixed")
VALID_TOC_STYLES = ("grid", "list", "text")

# Supported extension groups for explicit CLI inclusion (--type / --include)
VIDEO_EXTS = (".mp4", ".mov", ".mkv", ".webm", ".m4v")
AUDIO_EXTS = (".mp3", ".m4a", ".wav", ".flac", ".ogg", ".opus", ".aac")
IMAGE_EXTS = (".jpg", ".jpeg", ".png", ".gif", ".svg", ".webp", ".bmp", ".tiff", ".tif")
TEXT_EXTS = (".md", ".txt", ".html", ".htm", ".xhtml")

ALL_KNOWN_EXTS: dict[str, MediaKind] = {
    **{ext: "video" for ext in VIDEO_EXTS},
    **{ext: "audio" for ext in AUDIO_EXTS},
    **{ext: "image" for ext in IMAGE_EXTS},
    **{ext: "text" for ext in TEXT_EXTS},
}

DEFAULT_EXTS_BY_BOOK_TYPE: dict[str, tuple[str, ...]] = {
    "video": (".mp4",),
    "audio": (".mp3", ".m4a"),
    "image": (".jpg", ".jpeg", ".png", ".gif"),
    "text": (".md", ".txt"),
    "mixed": (),  # Requires explicit --include
}

CATEGORY_ALIASES: dict[str, tuple[str, ...]] = {
    "video": VIDEO_EXTS,
    "videos": VIDEO_EXTS,
    "audio": AUDIO_EXTS,
    "audiobook": AUDIO_EXTS,
    "image": IMAGE_EXTS,
    "images": IMAGE_EXTS,
    "text": TEXT_EXTS,
    "html": (".html", ".htm", ".xhtml"),
}


@dataclass(frozen=True)
class PresetSpec:
    """Default encoding parameters for a named compression preset."""

    name: str
    crf: Optional[int]
    max_height: Optional[int]
    audio_bitrate: Optional[str]
    audio_channels: Optional[int]
    image_quality: Optional[int]  # ffmpeg -q:v (2=highest .. 10=compact)
    image_max_edge: Optional[int]
    description: str


COMPRESSION_PRESETS: dict[str, PresetSpec] = {
    "none": PresetSpec(
        name="none",
        crf=None,
        max_height=None,
        audio_bitrate=None,
        audio_channels=None,
        image_quality=None,
        image_max_edge=None,
        description="Pass-through target-compatible files untouched (auto-converts incompatible formats).",
    ),
    "high": PresetSpec(
        name="high",
        crf=20,
        max_height=1080,
        audio_bitrate="192k",
        audio_channels=2,
        image_quality=2,
        image_max_edge=2400,
        description="High quality (video CRF 20/1080p, audio 192k, images ≤2400px).",
    ),
    "balanced": PresetSpec(
        name="balanced",
        crf=23,
        max_height=1080,
        audio_bitrate="128k",
        audio_channels=2,
        image_quality=4,
        image_max_edge=1920,
        description="Balanced quality & size (video CRF 23/1080p, audio 128k, images ≤1920px).",
    ),
    "compact": PresetSpec(
        name="compact",
        crf=27,
        max_height=720,
        audio_bitrate="96k",
        audio_channels=2,
        image_quality=6,
        image_max_edge=1440,
        description="Compact sharing size (video CRF 27/720p, audio 96k, images ≤1440px).",
    ),
    "tiny": PresetSpec(
        name="tiny",
        crf=30,
        max_height=540,
        audio_bitrate="64k",
        audio_channels=1,
        image_quality=8,
        image_max_edge=1080,
        description="Maximum compression (video CRF 30/540p, audio 64k mono, images ≤1080px).",
    ),
}


@dataclass(frozen=True)
class CompressionSettings:
    """Resolved media resampling/compression configuration."""

    preset: str = "none"
    crf: Optional[int] = None
    max_height: Optional[int] = None
    audio_bitrate: Optional[str] = None
    audio_channels: Optional[int] = None
    image_quality: Optional[int] = None
    image_max_edge: Optional[int] = None
    fps: Optional[float] = None
    min_size_mb: float = 0.0
    force_reencode: bool = False
    use_cache: bool = True

    @property
    def enabled(self) -> bool:
        """Whether user explicitly requested compression/resampling."""
        return self.preset != "none" or any(
            v is not None for v in (self.crf, self.max_height, self.audio_bitrate, self.fps)
        )

    @classmethod
    def resolve(
        cls,
        preset: str = "none",
        crf: Optional[int] = None,
        max_height: Optional[int] = None,
        audio_bitrate: Optional[str] = None,
        fps: Optional[float] = None,
        min_size_mb: float = 0.0,
        force_reencode: bool = False,
        use_cache: bool = True,
    ) -> "CompressionSettings":
        if preset not in COMPRESSION_PRESETS:
            raise ValueError(
                f"Unknown compression preset '{preset}'. "
                f"Choose from: {', '.join(COMPRESSION_PRESETS)}."
            )

        has_override = any(v is not None for v in (crf, max_height, audio_bitrate, fps))
        effective_preset = "balanced" if (preset == "none" and has_override) else preset
        spec = COMPRESSION_PRESETS[effective_preset]

        resolved_crf = crf if crf is not None else spec.crf
        resolved_max_height = max_height if max_height is not None else spec.max_height
        resolved_audio = audio_bitrate if audio_bitrate is not None else spec.audio_bitrate

        if resolved_crf is not None and not (0 <= resolved_crf <= 51):
            raise ValueError(f"CRF must be between 0 and 51 (got {resolved_crf}).")
        if resolved_max_height is not None and resolved_max_height < 144:
            raise ValueError(f"max_height must be at least 144 (got {resolved_max_height}).")
        if fps is not None and fps <= 0:
            raise ValueError(f"fps must be positive (got {fps}).")
        if min_size_mb < 0:
            raise ValueError(f"min_size_mb must be >= 0 (got {min_size_mb}).")

        return cls(
            preset=effective_preset,
            crf=resolved_crf,
            max_height=resolved_max_height,
            audio_bitrate=resolved_audio,
            audio_channels=spec.audio_channels,
            image_quality=spec.image_quality,
            image_max_edge=spec.image_max_edge,
            fps=fps,
            min_size_mb=min_size_mb,
            force_reencode=force_reencode,
            use_cache=use_cache,
        )


@dataclass
class ProbeInfo:
    """Unified media metadata inspected via ffprobe or text/SVG parsing."""

    media_kind: MediaKind = "video"
    width: int = 0
    height: int = 0
    duration: float = 0.0
    video_codec: str = ""
    pix_fmt: str = ""
    color_transfer: str = ""
    has_audio: bool = False
    audio_codec: Optional[str] = None
    sample_rate: int = 0
    channels: int = 0
    frame_count: int = 1
    has_alpha: bool = False
    has_embedded_art: bool = False
    tag_title: str = ""
    tag_artist: str = ""
    word_count: int = 0
    size_bytes: int = 0

    @property
    def is_animated(self) -> bool:
        return self.media_kind == "image" and self.frame_count > 1

    @property
    def is_hdr(self) -> bool:
        """True for PQ (HDR10, Dolby Vision) or HLG video, which looks washed out as SDR."""
        return self.color_transfer in ("smpte2084", "arib-std-b67")

    @property
    def is_epub_safe_video(self) -> bool:
        video_ok = self.video_codec == "h264" and self.pix_fmt == "yuv420p"
        audio_ok = (not self.has_audio) or (self.audio_codec == "aac")
        return video_ok and audio_ok


@dataclass
class SubtitleTrack:
    """Subtitle/caption sidecar attached to a video MediaItem."""

    source_path: Path
    lang: str = "en"
    label: str = "English"
    processed_vtt_path: Optional[Path] = None


@dataclass
class BundledAsset:
    """Extra local asset referenced inside an HTML chapter (e.g., inline images)."""

    source_path: Path
    processed_path: Path
    zip_href: str  # Relative to OEBPS/, e.g. "assets/item_001_img_01.jpg"
    mime_type: str


@dataclass
class MediaItem:
    """Single chapter/page media item (video, audio, image, or text) and its processed files."""

    index: int
    source_path: Path
    kind: MediaKind
    title: str
    title_is_auto: bool = False
    asset_root: Optional[Path] = None
    description: str = ""
    section: Optional[str] = None
    poster_time: Optional[float] = None
    subtitles: list[SubtitleTrack] = field(default_factory=list)
    processed_path: Optional[Path] = None
    thumbnail_path: Optional[Path] = None
    mime_type: str = ""
    text_content: str = ""
    html_body: str = ""
    bundled_assets: list[BundledAsset] = field(default_factory=list)
    is_animated_loop: bool = False
    source_probe: Optional[ProbeInfo] = None
    final_probe: Optional[ProbeInfo] = None
    action: str = "pending"


@dataclass
class BookConfig:
    """Complete EPUB 3 ebook configuration, metadata, and ordered content items."""

    title: str
    identifier: str = ""
    book_type: str = "video"
    targets: tuple[str, ...] = ("apple",)
    include_extensions: tuple[str, ...] = (".mp4",)
    author: str = ""
    subtitle: str = ""
    language: str = "en"
    theme: str = "cinema"  # legacy shorthand; template/palette/mode below take precedence
    template: str = ""
    palette: str = ""
    mode: str = ""
    accent: str = ""
    harmony: str = ""
    embed_fonts: bool = True
    photo_cover: bool = False
    cover_photo: Optional[Path] = None
    layout: str = "reflowable"
    include_toc_page: bool = True
    toc_style: str = "grid"
    in_page_nav: bool = True
    enable_smil: bool = True
    animated_as_video: bool = False
    generate_cover: bool = True
    cover_image: Optional[Path] = None
    about_markdown: str = ""
    contact_markdown: str = ""
    subjects: list[str] = field(default_factory=list)
    rights: str = ""
    date: str = ""
    publisher: str = ""
    collection_name: str = ""
    collection_position: Optional[int] = None
    volume_total: Optional[int] = None
    items: list[MediaItem] = field(default_factory=list)
