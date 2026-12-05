#!/usr/bin/env python3
"""CLI pipeline to package media directories into offline EPUB 3 ebooks."""

from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path
from typing import Optional

import yaml

from . import __version__
from .cache import clear_cache, prune_cache, record_use
from .color import HARMONIES
from .cover import cover_photo_sources, cover_photo_uris, generate_cover_image
from .design import VALID_MODES, design_for, list_palettes, list_templates, load_template
from .discovery import discover_book
from .epubcheck import find_epubcheck, run_epubcheck
from .media import prepare_cover_image, process_media_item, require_ffmpeg_tools
from .models import (
    COMPRESSION_PRESETS,
    CompressionSettings,
    VALID_BOOK_TYPES,
    VALID_LAYOUTS,
    VALID_THEMES,
    VALID_TOC_STYLES,
)
from .packager import build_epub, split_into_volumes
from .preview import render_contact_sheet
from .targets import VALID_TARGETS, resolve_target_profile
from .validator import ValidationReport, validate_epub


def _fmt_mb(size_bytes: int) -> str:
    return f"{size_bytes / (1024 * 1024):.2f} MB"


def _volume_output_path(base_output: Path, vol_index: int, total_vols: int) -> Path:
    if total_vols <= 1:
        return base_output
    suffix = base_output.suffix or ".epub"
    return base_output.with_name(f"{base_output.stem}_vol{vol_index}{suffix}")


def build_parser() -> argparse.ArgumentParser:
    preset_help = "; ".join(
        f"{name}: {spec.description}" for name, spec in COMPRESSION_PRESETS.items()
    )
    parser = argparse.ArgumentParser(
        prog="build-epub",
        description=(
            "Build an offline EPUB 3 ebook (video, audiobook, image/GIF gallery, text/HTML, or mixed) "
            "with target-device automatic format conversion."
        ),
    )
    parser.add_argument(
        "input_dir",
        nargs="?",
        type=Path,
        help="Directory containing media files (and optional book.yaml / sidecars).",
    )
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        default=Path("book.epub"),
        help="Output EPUB file path (default: book.epub).",
    )
    parser.add_argument(
        "--validate-only",
        type=Path,
        metavar="EPUB_PATH",
        help="Validate an existing .epub file and exit.",
    )
    parser.add_argument(
        "--epubcheck",
        action="store_true",
        help=(
            "Also validate with EPUBCheck, the W3C reference validator (needs Java; found via "
            "the EPUBCHECK_JAR environment variable or an 'epubcheck' command on PATH)."
        ),
    )

    # Book type, explicit inclusion, and target devices
    type_grp = parser.add_argument_group("Ebook type, explicit media inclusion, and device targets")
    type_grp.add_argument(
        "--type",
        dest="book_type",
        choices=VALID_BOOK_TYPES,
        default=None,
        help=(
            "Ebook type: video (default, .mp4), audio (.mp3/.m4a), image (.jpg/.png/.gif), "
            "text (.md/.txt), or mixed (requires --include)."
        ),
    )
    type_grp.add_argument(
        "--include",
        action="append",
        help=(
            "Explicitly include media extensions or categories (repeatable or comma-separated, "
            "e.g. --include mp3,m4a,wav or --include mp4,jpg,gif,html or --include audio,text)."
        ),
    )
    type_grp.add_argument(
        "--target",
        action="append",
        dest="targets",
        help=(
            f"Target device profile(s) ({', '.join(VALID_TARGETS)}; comma-separated or repeatable; "
            "default: apple). Incompatible formats are automatically converted for all selected targets."
        ),
    )
    type_grp.add_argument(
        "--smil",
        action=argparse.BooleanOptionalAction,
        default=None,
        help=(
            "Generate EPUB 3 Media Overlays (.smil) for audio tracks to enable continuous/background "
            "playback in Apple Books (default: on)."
        ),
    )
    type_grp.add_argument(
        "--animated-as-video",
        action=argparse.BooleanOptionalAction,
        default=None,
        help=(
            "Convert animated GIFs into looping H.264 MP4 videos instead of keeping .gif "
            "(useful for Android readers that freeze GIFs; default: off)."
        ),
    )

    # Discovery & structure
    struct_grp = parser.add_argument_group("Discovery, sections, and pages")
    struct_grp.add_argument(
        "-c",
        "--config",
        type=Path,
        help="Optional YAML manifest (auto-detected if book.yaml exists in input_dir).",
    )
    struct_grp.add_argument(
        "-r",
        "--recursive",
        "--include-subdirs",
        dest="recursive",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Include subdirectories as named book sections with nested TOC and dividers (default: off).",
    )
    struct_grp.add_argument(
        "--about",
        type=Path,
        metavar="FILE",
        help="Optional Markdown/text file for an About / Bio front-matter page (also auto-detects about.md).",
    )
    struct_grp.add_argument(
        "--contact",
        type=Path,
        metavar="FILE",
        help="Optional Markdown/text file for a Contact back-matter page (also auto-detects contact.md).",
    )
    struct_grp.add_argument(
        "--max-epub-mb",
        type=float,
        default=0.0,
        help=(
            "Automatically split large books into several EPUB 3 volumes tagged as one series, "
            "capped near this size in MB (e.g., 1500 to stay safely under Apple Books' 2 GB limit)."
        ),
    )

    # Appearance & navigation
    meta_grp = parser.add_argument_group("Appearance, navigation, and cover")
    meta_grp.add_argument(
        "--theme",
        choices=VALID_THEMES,
        default=None,
        help=(
            "Shorthand from earlier versions for the classic template: cinema (dark, default), "
            "full (light), editorial (warm paper), auto (follows the reader's light/dark setting). "
            "--template, --palette and --mode override it."
        ),
    )
    meta_grp.add_argument(
        "--template",
        choices=list_templates(),
        default=None,
        help="Book design: layout, typography and cover style (default: classic). See --list-designs.",
    )
    meta_grp.add_argument(
        "--palette",
        choices=list(list_palettes()),
        default=None,
        help="Colour set (default: the template's own). See --list-designs.",
    )
    meta_grp.add_argument(
        "--accent",
        metavar="#RRGGBB",
        help="Derive a custom palette from this colour instead of using a named --palette.",
    )
    meta_grp.add_argument(
        "--harmony",
        choices=list(HARMONIES),
        default=None,
        help="How the second accent colour relates to the first (default: the palette's own, or analogous).",
    )
    meta_grp.add_argument(
        "--mode",
        choices=VALID_MODES,
        default=None,
        help="light, dark, or auto (light pages that turn dark with the reader's setting).",
    )
    meta_grp.add_argument(
        "--layout",
        choices=VALID_LAYOUTS,
        default=None,
        help=(
            "EPUB layout mode: reflowable (default, Apple Books-safe block layout) "
            "or fixed (1280x720 16:9 pre-paginated single-sheet pages)."
        ),
    )
    meta_grp.add_argument(
        "--toc-style",
        choices=VALID_TOC_STYLES,
        default=None,
        help="Contents page style: grid (2-column thumbnails), list (thumbnail rows), or text (auto-picked per --type).",
    )
    meta_grp.add_argument(
        "--no-toc-page",
        action="store_true",
        help="Omit the visible Contents page from the spine (reader TOC drawer still works).",
    )
    meta_grp.add_argument(
        "--in-page-nav",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Show subtle '← Previous · Contents · Next →' navigation bar on chapter pages (default: on).",
    )
    meta_grp.add_argument(
        "--embed-fonts",
        action=argparse.BooleanOptionalAction,
        default=None,
        help=(
            "Embed the template's fonts in the EPUB, subset to the characters used (default: on; "
            "the classic template has none). With --no-embed-fonts the reader's own fonts are used."
        ),
    )
    meta_grp.add_argument(
        "--photo-cover",
        action=argparse.BooleanOptionalAction,
        default=None,
        help=(
            "Put a picture on the generated cover in place of the template's artwork: --cover-photo "
            "if given, else the first item's image or video poster (default: off)."
        ),
    )
    meta_grp.add_argument(
        "--cover-photo", type=Path, metavar="FILE",
        help="Picture for the generated cover's photo area (implies --photo-cover).",
    )
    meta_grp.add_argument(
        "--preview-designs", type=Path, metavar="PNG",
        help=(
            "Write a contact sheet of every template's cover to this PNG and exit. Uses --type, "
            "--layout, --mode, --title, --subtitle, --author; --palette adds a comparison column."
        ),
    )
    meta_grp.add_argument("--cover", type=Path, help="Optional custom cover image (.jpg/.png/.webp).")
    meta_grp.add_argument(
        "--generated-cover",
        action=argparse.BooleanOptionalAction,
        default=None,
        help=(
            "Automatically generate a styled generic cover image tailored to --type (default: on; "
            "disable with --no-generated-cover to fall back to the first item's thumbnail)."
        ),
    )

    # Library metadata
    lib_grp = parser.add_argument_group("Library & bibliographic metadata")
    lib_grp.add_argument("--title", help="Book title (overrides manifest / folder name).")
    lib_grp.add_argument("--author", help="Author / creator name.")
    lib_grp.add_argument("--subtitle", help="Optional subtitle shown on the cover.")
    lib_grp.add_argument("--language", default=None, help="BCP-47 language tag (default: en).")
    lib_grp.add_argument(
        "--subject",
        action="append",
        dest="subjects",
        help="Subject/category tag (repeatable or comma-separated, e.g. --subject 'Audio,Design').",
    )
    lib_grp.add_argument("--rights", help="Copyright / rights statement (dc:rights).")
    lib_grp.add_argument("--date", help="Publication date or year (dc:date, e.g. 2026-11-29).")
    lib_grp.add_argument("--publisher", help="Publisher or studio name (dc:publisher).")
    lib_grp.add_argument(
        "--identifier",
        help=(
            "Book identifier (dc:identifier), e.g. urn:isbn:... (default: a UUID derived from "
            "title, author and language, so rebuilding replaces the book in a reader library)."
        ),
    )
    lib_grp.add_argument("--series", help="EPUB 3 series/collection name (belongs-to-collection).")
    lib_grp.add_argument("--series-position", type=int, help="Numeric position in the series (group-position).")

    # Compression & resampling
    comp_grp = parser.add_argument_group("Media compression & resampling")
    comp_grp.add_argument(
        "--compression",
        choices=list(COMPRESSION_PRESETS.keys()),
        default="none",
        help=f"Compression preset (default: none). Options — {preset_help}",
    )
    comp_grp.add_argument("--crf", type=int, help="Override H.264 CRF quality (0-51; lower = higher quality).")
    comp_grp.add_argument("--max-height", type=int, help="Cap video vertical resolution in pixels (e.g. 1080, 720).")
    comp_grp.add_argument("--fps", type=float, help="Optional video framerate cap (e.g. 30).")
    comp_grp.add_argument("--audio-bitrate", help="Override audio bitrate (e.g. 192k, 128k, 96k, 64k).")
    comp_grp.add_argument(
        "--min-size-mb",
        type=float,
        default=0.0,
        help="Only compress target-compatible files at or above this size in MB (default: 0).",
    )
    comp_grp.add_argument(
        "--force-reencode",
        action="store_true",
        help="Always use transcoded output even if the original file is smaller.",
    )
    comp_grp.add_argument(
        "--cache-dir",
        type=Path,
        default=Path(".epub_cache"),
        help="Directory for caching processed media, thumbnails, subtitles, and covers (default: .epub_cache).",
    )
    comp_grp.add_argument("--no-cache", action="store_true", help="Bypass cache and regenerate media fresh.")
    comp_grp.add_argument(
        "--cache-max-age-days",
        type=float,
        default=30.0,
        metavar="DAYS",
        help=(
            "After a successful build, delete cache files that no build has used for this many "
            "days (default: 30; 0 keeps everything)."
        ),
    )
    comp_grp.add_argument(
        "--clear-cache",
        action="store_true",
        help="Empty the cache before building.",
    )
    parser.add_argument(
        "--list-designs", action="store_true", help="List the available templates and palettes, then exit."
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    """Run the CLI. Returns 0 on success, 1 when validation fails, 2 on a usage or input error."""
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.max_epub_mb < 0:
        parser.error("--max-epub-mb must be 0 (off) or a positive size in MB.")
    try:
        return _run(parser, args)
    except (ValueError, OSError, RuntimeError, yaml.YAMLError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("\ninterrupted", file=sys.stderr)
        return 130


def _apply_epubcheck(report: ValidationReport) -> None:
    """Run EPUBCheck on the report's EPUB and merge its findings into the report."""
    result = run_epubcheck(report.epub_path)
    label = f"EPUBCheck {result.version}".strip()
    report.errors.extend(f"{label}: {e}" for e in result.errors)
    report.warnings.extend(f"{label}: {w}" for w in result.warnings)
    if result.ok and not result.warnings:
        print(f"  {label}: no errors or warnings ({report.epub_path.name})")


def _run(parser: argparse.ArgumentParser, args: argparse.Namespace) -> int:

    if args.list_designs:
        print("Templates (--template):")
        for name in list_templates():
            tmpl = load_template(name)
            print(f"  {name:<10} {tmpl.description} [default palette: {tmpl.default_palette}, {tmpl.default_mode}]")
        print("\nPalettes (--palette), each in light, dark or auto (--mode):")
        for name, label in list_palettes().items():
            print(f"  {name:<10} {label}")
        print("\nOr derive a palette from any colour: --accent '#rrggbb' [--harmony NAME]")
        return 0

    if args.preview_designs is not None:
        if shutil.which("rsvg-convert") is None:
            raise RuntimeError("'rsvg-convert' (librsvg) is needed to render the preview.")
        sheet = render_contact_sheet(
            args.preview_designs.resolve(),
            args.cache_dir.resolve(),
            book_type=args.book_type or "video",
            layout=args.layout or "reflowable",
            palettes=[args.palette] if args.palette else None,
            mode=args.mode,
            **{k: v for k, v in (("title", args.title), ("subtitle", args.subtitle), ("author", args.author)) if v},
        )
        print(f"Wrote {sheet}")
        return 0

    if args.validate_only is not None:
        report = validate_epub(args.validate_only)
        if args.epubcheck and report.ok:
            _apply_epubcheck(report)
        for w in report.warnings:
            print(f"WARNING: {w}", file=sys.stderr)
        if report.ok:
            print(
                f"VALID: {report.epub_path} "
                f"(videos={report.video_count}, audio={report.audio_count}, "
                f"images={report.image_count}, smil={report.smil_count}, pages={report.page_count})"
            )
            return 0
        print(f"INVALID: {report.epub_path}", file=sys.stderr)
        for err in report.errors:
            print(f"  - {err}", file=sys.stderr)
        return 1

    if args.input_dir is None:
        parser.error("input_dir is required unless --validate-only is specified.")

    settings = CompressionSettings.resolve(
        preset=args.compression,
        crf=args.crf,
        max_height=args.max_height,
        audio_bitrate=args.audio_bitrate,
        fps=args.fps,
        min_size_mb=args.min_size_mb,
        force_reencode=args.force_reencode,
        use_cache=not args.no_cache,
    )

    config = discover_book(
        input_dir=args.input_dir,
        config_path=args.config,
        book_type=args.book_type,
        include=args.include,
        targets=args.targets,
        title=args.title,
        author=args.author,
        subtitle=args.subtitle,
        language=args.language,
        theme=args.theme,
        template=args.template,
        palette=args.palette,
        mode=args.mode,
        accent=args.accent,
        harmony=args.harmony,
        embed_fonts=args.embed_fonts,
        photo_cover=args.photo_cover,
        cover_photo=args.cover_photo,
        layout=args.layout,
        toc_style=args.toc_style,
        in_page_nav=args.in_page_nav,
        enable_smil=args.smil,
        animated_as_video=args.animated_as_video,
        cover_image=args.cover,
        generate_cover=args.generated_cover,
        include_toc_page=not args.no_toc_page,
        recursive=args.recursive,
        about_path=args.about,
        contact_path=args.contact,
        subjects=args.subjects,
        rights=args.rights,
        date=args.date,
        publisher=args.publisher,
        collection_name=args.series,
        collection_position=args.series_position,
        identifier=args.identifier,
    )

    target_profile = resolve_target_profile(
        list(config.targets), animated_as_video=config.animated_as_video
    )

    if any(it.kind != "text" for it in config.items) or any(
        it.source_path.suffix.lower() in (".html", ".htm", ".xhtml") for it in config.items
    ):
        require_ffmpeg_tools()
    if args.epubcheck and find_epubcheck() is None:
        run_epubcheck(args.output)  # raises with install instructions before any processing
    needs_generated_cover = config.cover_image is None and config.generate_cover
    if needs_generated_cover and shutil.which("rsvg-convert") is None:
        raise RuntimeError(
            "'rsvg-convert' (librsvg) is needed to generate the cover but was not found on PATH. "
            "Install it, or pass --cover IMAGE or --no-generated-cover."
        )

    design = design_for(config)
    print(f"Building EPUB 3 ebook: {config.title!r}")
    print(
        f"  Type: {config.book_type} | Items: {len(config.items)} | Target: {target_profile.label} | "
        f"Layout: {config.layout} | Design: {design.template.name}/{design.palette.name}/{design.mode} | "
        f"TOC: {config.toc_style if config.include_toc_page else 'drawer-only'} | "
        f"Compression: {settings.preset}"
    )

    cache_dir = args.cache_dir.resolve()
    if args.clear_cache:
        cleared, cleared_bytes = clear_cache(cache_dir)
        print(f"  Cache cleared: {cleared} file(s), {_fmt_mb(cleared_bytes)}")
    used_cache_files: list[Optional[Path]] = []
    total_src = 0
    total_final = 0
    all_warnings: list[str] = []

    if config.cover_image is not None:
        config.cover_image = prepare_cover_image(
            config.cover_image, settings, target_profile, cache_dir
        )
        used_cache_files.append(config.cover_image)

    for item in config.items:
        # Name the item before the work starts: a large transcode can take minutes.
        print(
            f"  [{item.index:02d}/{len(config.items):02d}] {item.source_path.name} ",
            end="",
            flush=True,
        )
        warnings = process_media_item(item, settings, target_profile, cache_dir)
        all_warnings.extend(warnings)
        used_cache_files.extend([item.processed_path, item.thumbnail_path])
        used_cache_files.extend(track.processed_vtt_path for track in item.subtitles)
        used_cache_files.extend(asset.processed_path for asset in item.bundled_assets)
        assert item.source_probe is not None and item.final_probe is not None
        src_sz = item.source_probe.size_bytes
        fin_sz = item.final_probe.size_bytes
        total_src += src_sz
        total_final += fin_sz
        delta = ((fin_sz - src_sz) / src_sz * 100.0) if src_sz > 0 else 0.0

        extras: list[str] = [item.kind]
        if item.final_probe.width > 0 and item.final_probe.height > 0:
            extras.append(f"{item.final_probe.width}x{item.final_probe.height}")
        if item.section:
            extras.append(f"section={item.section}")
        if item.subtitles:
            extras.append(f"subs={len(item.subtitles)}")
        print(
            f"-> {_fmt_mb(src_sz)} -> {_fmt_mb(fin_sz)} ({delta:+.1f}%) | "
            f"{' | '.join(extras)} | {item.action}"
        )

    volumes = (
        split_into_volumes(config, args.max_epub_mb, warnings=all_warnings)
        if args.max_epub_mb > 0
        else [config]
    )
    built_paths: list[tuple[Path, int]] = []

    for vol_idx, vol_cfg in enumerate(volumes, start=1):
        vol_out = _volume_output_path(args.output, vol_idx, len(volumes))
        generated_cover_path: Optional[Path] = None
        if vol_cfg.cover_image is None and vol_cfg.generate_cover:
            photos: list[str] = []
            if vol_cfg.photo_cover:
                photos = cover_photo_uris(cover_photo_sources(vol_cfg), cache_dir, limit=4)
                if not photos:
                    all_warnings.append(
                        "--photo-cover: no picture was available (pass --cover-photo FILE); "
                        "the template's own cover artwork was used."
                    )
            generated_cover_path = generate_cover_image(
                vol_cfg, cache_dir=cache_dir, use_cache=settings.use_cache, photos=photos
            )

            used_cache_files.append(generated_cover_path)

        out_path = build_epub(vol_cfg, vol_out, generated_cover_path=generated_cover_path)
        report = validate_epub(out_path, warn_gib=target_profile.warn_epub_gib)
        if args.epubcheck and report.ok:
            _apply_epubcheck(report)
        all_warnings.extend(report.warnings)
        if not report.ok:
            print(f"\nERROR: Generated EPUB failed validation ({out_path}):", file=sys.stderr)
            for err in report.errors:
                print(f"  - {err}", file=sys.stderr)
            return 1
        built_paths.append((out_path, len(vol_cfg.items)))

    record_use(cache_dir, used_cache_files)
    pruned, pruned_bytes = prune_cache(cache_dir, args.cache_max_age_days)
    if pruned:
        print(
            f"\nCache: removed {pruned} file(s) unused for {args.cache_max_age_days:g} days "
            f"({_fmt_mb(pruned_bytes)})."
        )

    if all_warnings:
        print("\nWarnings:")
        for w in all_warnings:
            print(f"  ! {w}")

    if len(built_paths) == 1:
        out_path, _count = built_paths[0]
        print(
            f"\nDone! Wrote {out_path} ({_fmt_mb(out_path.stat().st_size)}; "
            f"source {_fmt_mb(total_src)} -> {_fmt_mb(total_final)}) — validated OK."
        )
    else:
        print(
            f"\nDone! Split into {len(built_paths)} EPUB 3 series volumes "
            f"(source {_fmt_mb(total_src)} -> {_fmt_mb(total_final)}):"
        )
        for p, cnt in built_paths:
            print(f"  - {p} ({_fmt_mb(p.stat().st_size)}, {cnt} items) — validated OK.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
