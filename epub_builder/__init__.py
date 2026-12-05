"""Multi-media, device-targeted EPUB 3 ebook builder.

Typical library use mirrors the CLI pipeline::

    from epub_builder import (
        CompressionSettings, build_epub, discover_book,
        process_media_item, resolve_target_profile, validate_epub,
    )

    config = discover_book(Path("media"), book_type="video")
    target = resolve_target_profile(list(config.targets))
    settings = CompressionSettings.resolve()
    for item in config.items:
        process_media_item(item, settings, target, Path(".epub_cache"))
    report = validate_epub(build_epub(config, Path("book.epub")))
"""

__version__ = "0.4.0"

from .cover import generate_cover_image, render_cover_svg
from .design import (
    Design, design_for, list_palettes, list_templates, render_css, resolve_design,
)
from .discovery import discover_book
from .epubcheck import EpubcheckResult, find_epubcheck, run_epubcheck
from .media import process_media_item, require_ffmpeg_tools
from .models import (
    BookConfig,
    CompressionSettings,
    MediaItem,
    ProbeInfo,
    SubtitleTrack,
)
from .packager import build_epub, split_into_volumes
from .preview import render_contact_sheet
from .targets import TargetProfile, resolve_target_profile
from .validator import ValidationReport, validate_epub

__all__ = [
    "__version__",
    "BookConfig",
    "CompressionSettings",
    "Design",
    "EpubcheckResult",
    "MediaItem",
    "ProbeInfo",
    "SubtitleTrack",
    "TargetProfile",
    "ValidationReport",
    "build_epub",
    "design_for",
    "discover_book",
    "find_epubcheck",
    "generate_cover_image",
    "list_palettes",
    "list_templates",
    "process_media_item",
    "render_contact_sheet",
    "render_cover_svg",
    "render_css",
    "require_ffmpeg_tools",
    "resolve_design",
    "resolve_target_profile",
    "run_epubcheck",
    "split_into_volumes",
    "validate_epub",
]
