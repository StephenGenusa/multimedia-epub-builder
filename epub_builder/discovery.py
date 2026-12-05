"""Explicit-inclusion media discovery and optional book.yaml / sidecar metadata loading."""

from __future__ import annotations

import datetime as dt
import re
from pathlib import Path
from typing import Any, Optional

import yaml

from .models import (
    ALL_KNOWN_EXTS,
    BookConfig,
    CATEGORY_ALIASES,
    DEFAULT_EXTS_BY_BOOK_TYPE,
    MediaItem,
    SubtitleTrack,
    VALID_BOOK_TYPES,
    VALID_LAYOUTS,
    VALID_THEMES,
    VALID_TOC_STYLES,
)
from .design import design_for
from .targets import resolve_target_profile

_NATURAL_SPLIT_RE = re.compile(r"(\d+)")
_LEADING_INDEX_RE = re.compile(r"^\d+[\s._-]+")
_SEPARATOR_RE = re.compile(r"[_-]+")
_VIDEO_ID = r"[A-Za-z0-9_-]{11}"
_BRACKETED_ID_RE = re.compile(rf"\s*\[{_VIDEO_ID}\]$")
_TRAILING_ID_RE = re.compile(rf"_({_VIDEO_ID})$")

_SPECIAL_META_FILES = frozenset({
    "about.md",
    "about.txt",
    "bio.md",
    "contact.md",
    "contact.txt",
    "book.yaml",
    "book.yml",
    "portfolio.yaml",
    "portfolio.yml",
})

_LANG_LABELS: dict[str, str] = {
    "en": "English",
    "es": "Español",
    "fr": "Français",
    "de": "Deutsch",
    "it": "Italiano",
    "pt": "Português",
    "ja": "日本語",
    "ko": "한국어",
    "zh": "中文",
}


def natural_sort_key(path: Path) -> list[Any]:
    """Sort filenames naturally so '2_clip.mp4' comes before '10_clip.mp4'."""
    parts = _NATURAL_SPLIT_RE.split(path.name.lower())
    return [int(p) if p.isdigit() else p for p in parts]


def title_from_filename(path: Path) -> str:
    """Derive a clean human-readable title from a filename or folder name."""
    stem = path.stem if path.suffix.lower() in ALL_KNOWN_EXTS else path.name
    stem = _strip_video_id(stem)
    cleaned = _LEADING_INDEX_RE.sub("", stem).strip()
    if not cleaned:
        cleaned = stem
    words = _SEPARATOR_RE.sub(" ", cleaned).split()
    # Only all-lowercase words are capitalized, so "LLMs", "LeCun" and "iPhone" survive.
    return " ".join(w.capitalize() if w.islower() else w for w in words)


def _strip_video_id(stem: str) -> str:
    """Drop a downloader's trailing video ID: 'Title [dQw4w9WgXcQ]' or 'Some title_N09C6oUQX5M'."""
    bracketed = _BRACKETED_ID_RE.search(stem)
    if bracketed:
        return stem[: bracketed.start()]
    trailing = _TRAILING_ID_RE.search(stem)
    if trailing and re.search(r"\s", stem[: trailing.start()]):
        token = trailing.group(1)
        if "-" in token or any(c.isdigit() for c in token) or any(c.isupper() for c in token[1:]):
            return stem[: trailing.start()]
    return stem


def resolve_include_extensions(
    book_type: str,
    raw_include: Optional[list[str]] = None,
) -> tuple[str, ...]:
    """Resolve the explicit set of allowed file extensions from --type and --include."""
    if book_type not in VALID_BOOK_TYPES:
        raise ValueError(
            f"Unknown book type '{book_type}'. Choose from: {', '.join(VALID_BOOK_TYPES)}."
        )

    if not raw_include:
        defaults = DEFAULT_EXTS_BY_BOOK_TYPE[book_type]
        if not defaults:
            raise ValueError(
                "--type mixed requires explicit media types via --include "
                "(e.g., --include mp4,jpg,md or --include audio,text)."
            )
        return defaults

    resolved: list[str] = []
    for raw in raw_include:
        for tok in raw.split(","):
            t = tok.strip().lower()
            if not t:
                continue
            if t in CATEGORY_ALIASES:
                for ext in CATEGORY_ALIASES[t]:
                    if ext not in resolved:
                        resolved.append(ext)
                continue
            ext = t if t.startswith(".") else f".{t}"
            if ext not in ALL_KNOWN_EXTS:
                raise ValueError(
                    f"Unsupported media format '{tok}' in --include. "
                    f"Supported: {', '.join(sorted(e.lstrip('.') for e in ALL_KNOWN_EXTS))} "
                    f"or aliases: {', '.join(sorted(CATEGORY_ALIASES))}."
                )
            if ext not in resolved:
                resolved.append(ext)

    if not resolved:
        raise ValueError("--include did not specify any valid file extensions.")
    return tuple(resolved)


def _read_sidecar_text(media_path: Path) -> str:
    """Read an optional <stem>.md or <stem>.txt sidecar file placed next to a media file."""
    for ext in (".md", ".txt"):
        sidecar = media_path.with_suffix(ext)
        if sidecar.is_file() and sidecar.name.lower() not in _SPECIAL_META_FILES:
            return sidecar.read_text(encoding="utf-8", errors="replace").strip()
    return ""


def _label_for_lang(lang: str) -> str:
    base = lang.lower().split("-", 1)[0]
    return _LANG_LABELS.get(base, lang.upper())


def discover_subtitles(video_path: Path, default_lang: str = "en") -> list[SubtitleTrack]:
    """Find matching .vtt or .srt subtitle sidecars next to video_path."""
    parent = video_path.parent
    stem = video_path.stem
    found: dict[str, SubtitleTrack] = {}

    for ext in (".vtt", ".srt"):
        cand = parent / f"{stem}{ext}"
        if cand.is_file():
            found.setdefault(
                default_lang.lower(),
                SubtitleTrack(
                    source_path=cand.resolve(),
                    lang=default_lang,
                    label=_label_for_lang(default_lang),
                ),
            )

    prefix = f"{stem}."
    candidates = sorted(
        (
            p
            for p in parent.iterdir()
            if p.is_file()
            and p.suffix.lower() in (".vtt", ".srt")
            and p.name.startswith(prefix)
            and p.stem != stem
        ),
        key=lambda p: (0 if p.suffix.lower() == ".vtt" else 1, p.name.lower()),
    )
    for cand in candidates:
        mid = cand.stem[len(prefix) :].strip()
        if not mid or len(mid) > 12 or not re.match(r"^[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,4})?$", mid):
            continue
        lang_key = mid.lower()
        found.setdefault(
            lang_key,
            SubtitleTrack(
                source_path=cand.resolve(),
                lang=lang_key,
                label=_label_for_lang(lang_key),
            ),
        )

    return list(found.values())


def _load_yaml_manifest(manifest_path: Path) -> dict[str, Any]:
    data = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ValueError(f"Manifest {manifest_path} must be a YAML mapping at the top level.")
    return data


def _resolve_manifest_file(rel: str, manifest_dir: Path, input_dir: Path, what: str) -> Path:
    """Resolve a manifest path against the manifest folder, then the input folder."""
    for base in (manifest_dir, input_dir):
        cand = (base / rel).resolve()
        if cand.is_file():
            return cand
    raise FileNotFoundError(f"{what} referenced in manifest not found: {rel}")


def _resolve_markdown_field(
    cli_path: Optional[Path],
    manifest_val: Any,
    input_dir: Path,
    manifest_dir: Path,
    auto_names: tuple[str, ...],
) -> str:
    if cli_path is not None:
        resolved = cli_path.resolve()
        if not resolved.is_file():
            raise FileNotFoundError(f"Markdown/text file not found: {resolved}")
        return resolved.read_text(encoding="utf-8").strip()

    if manifest_val is not None:
        if isinstance(manifest_val, bool):
            return ""
        if isinstance(manifest_val, dict):
            parts: list[str] = []
            if manifest_val.get("heading"):
                parts.append(f"# {manifest_val['heading']}")
            if manifest_val.get("text"):
                parts.append(str(manifest_val["text"]).strip())
            if manifest_val.get("email"):
                email = str(manifest_val["email"]).strip()
                parts.append(f"- **Email:** [{email}](mailto:{email})")
            if manifest_val.get("website"):
                url = str(manifest_val["website"]).strip()
                parts.append(f"- **Website:** [{url}]({url})")
            links = manifest_val.get("links")
            if isinstance(links, list):
                for lnk in links:
                    if isinstance(lnk, dict) and lnk.get("url"):
                        lbl = str(lnk.get("label") or lnk["url"])
                        parts.append(f"- [{lbl}]({lnk['url']})")
                    elif isinstance(lnk, str):
                        parts.append(f"- {lnk}")
            return "\n\n".join(parts).strip()

        raw_str = str(manifest_val).strip()
        if not raw_str:
            return ""
        if "\n" not in raw_str:
            for base in (manifest_dir, input_dir):
                cand = (base / raw_str).resolve()
                if cand.is_file():
                    return cand.read_text(encoding="utf-8").strip()
        return raw_str

    for fname in auto_names:
        cand = input_dir / fname
        if cand.is_file():
            return cand.read_text(encoding="utf-8").strip()
    return ""


def _scan_media_files(
    input_dir: Path,
    allowed_exts: tuple[str, ...],
    recursive: bool,
) -> list[tuple[Path, Optional[str]]]:
    """Discover files matching allowed_exts in natural order, skipping special meta files."""
    ext_set = set(allowed_exts)
    raw_entries: list[tuple[Path, Optional[str]]] = []

    top_files = sorted(
        (
            p
            for p in input_dir.iterdir()
            if p.is_file()
            and p.suffix.lower() in ext_set
            and p.name.lower() not in _SPECIAL_META_FILES
        ),
        key=natural_sort_key,
    )
    for p in top_files:
        raw_entries.append((p.resolve(), None))

    if recursive:
        subdirs = sorted(
            (d for d in input_dir.iterdir() if d.is_dir() and not d.name.startswith(".")),
            key=natural_sort_key,
        )
        for sub in subdirs:
            section_name = title_from_filename(sub)
            nested = sorted(
                (
                    p
                    for p in sub.rglob("*")
                    if p.is_file()
                    and p.suffix.lower() in ext_set
                    and p.name.lower() not in _SPECIAL_META_FILES
                ),
                key=lambda p: [natural_sort_key(Path(part)) for part in p.relative_to(sub).parts],
            )
            for p in nested:
                raw_entries.append((p.resolve(), section_name))

    # Sidecar deduplication: if a .txt/.md shares stem+dir with a discovered video/audio/image,
    # let it attach as that item's companion notes/transcript instead of creating a duplicate page.
    non_text_stems: set[tuple[Path, str]] = {
        (p.parent, p.stem.lower())
        for p, _sec in raw_entries
        if ALL_KNOWN_EXTS.get(p.suffix.lower()) in ("video", "audio", "image")
    }
    filtered: list[tuple[Path, Optional[str]]] = []
    for p, sec in raw_entries:
        if p.suffix.lower() in (".txt", ".md") and (p.parent, p.stem.lower()) in non_text_stems:
            continue
        filtered.append((p, sec))
    return filtered


class _Settings:
    """Resolve each book setting as: CLI argument, else manifest value, else default."""

    def __init__(self, manifest: dict[str, Any]) -> None:
        self._manifest = manifest

    def _manifest_value(self, keys: tuple[str, ...]) -> Any:
        for key in keys:
            value = self._manifest.get(key)
            if value is not None and value != "":
                return value
        return None

    def text(self, cli: Optional[str], *keys: str, default: str = "", empty_cli_counts: bool = True) -> str:
        """A string setting. With empty_cli_counts=False, an empty CLI value is ignored."""
        if cli is not None and (cli or empty_cli_counts):
            return cli
        value = self._manifest_value(keys)
        return default if value is None else str(value)

    def flag(self, cli: Optional[bool], key: str, default: bool) -> bool:
        if cli is not None:
            return cli
        return bool(self._manifest[key]) if key in self._manifest else default

    def choice(self, cli: Optional[str], key: str, default: str, valid: tuple[str, ...]) -> str:
        value = self.text(cli, key, default=default, empty_cli_counts=False)
        if value not in valid:
            raise ValueError(f"Unknown {key} '{value}'. Choose from: {', '.join(valid)}.")
        return value

    def number(self, cli: Optional[int], key: str) -> Optional[int]:
        if cli is not None:
            return cli
        value = self._manifest.get(key)
        return int(value) if value is not None else None

    def str_list(self, cli: Optional[list[str]], key: str) -> Optional[list[str]]:
        """A list setting as given (not yet split on commas); None when unset."""
        if cli is not None:
            return cli
        value = self._manifest.get(key)
        if value is None:
            return None
        return [str(v) for v in value] if isinstance(value, list) else [str(value)]


def _split_commas(values: Optional[list[str]]) -> list[str]:
    return [part.strip() for value in values or [] for part in value.split(",") if part.strip()]


def _default_toc_style_for_type(book_type: str) -> str:
    if book_type == "audio":
        return "list"
    if book_type == "text":
        return "text"
    return "grid"


def discover_book(
    input_dir: Path,
    config_path: Optional[Path] = None,
    book_type: Optional[str] = None,
    include: Optional[list[str]] = None,
    targets: Optional[list[str]] = None,
    title: Optional[str] = None,
    author: Optional[str] = None,
    subtitle: Optional[str] = None,
    language: Optional[str] = None,
    theme: Optional[str] = None,
    layout: Optional[str] = None,
    toc_style: Optional[str] = None,
    in_page_nav: Optional[bool] = None,
    enable_smil: Optional[bool] = None,
    animated_as_video: Optional[bool] = None,
    cover_image: Optional[Path] = None,
    generate_cover: Optional[bool] = None,
    include_toc_page: bool = True,
    recursive: Optional[bool] = None,
    about_path: Optional[Path] = None,
    contact_path: Optional[Path] = None,
    subjects: Optional[list[str]] = None,
    rights: Optional[str] = None,
    date: Optional[str] = None,
    publisher: Optional[str] = None,
    collection_name: Optional[str] = None,
    collection_position: Optional[int] = None,
    identifier: Optional[str] = None,
    template: Optional[str] = None,
    palette: Optional[str] = None,
    mode: Optional[str] = None,
    accent: Optional[str] = None,
    harmony: Optional[str] = None,
    embed_fonts: Optional[bool] = None,
    photo_cover: Optional[bool] = None,
    cover_photo: Optional[Path] = None,
) -> BookConfig:
    """Scan input_dir for explicitly included media files and merge optional book.yaml metadata."""
    input_dir = input_dir.resolve()
    if not input_dir.is_dir():
        raise FileNotFoundError(f"Input directory does not exist: {input_dir}")

    manifest: dict[str, Any] = {}
    manifest_dir = input_dir
    if config_path is not None:
        resolved_cfg = config_path.resolve()
        if not resolved_cfg.is_file():
            raise FileNotFoundError(f"Config file not found: {resolved_cfg}")
        manifest = _load_yaml_manifest(resolved_cfg)
        manifest_dir = resolved_cfg.parent
    else:
        for candidate in ("book.yaml", "book.yml", "portfolio.yaml", "portfolio.yml"):
            auto_cfg = input_dir / candidate
            if auto_cfg.is_file():
                manifest = _load_yaml_manifest(auto_cfg)
                manifest_dir = input_dir
                break

    pick = _Settings(manifest)
    resolved_book_type = pick.text(book_type, "type", default="video", empty_cli_counts=False).lower()
    allowed_exts = resolve_include_extensions(resolved_book_type, pick.str_list(include, "include"))
    resolved_animated_as_video = pick.flag(animated_as_video, "animated_as_video", False)
    target_profile = resolve_target_profile(
        pick.str_list(targets, "target"), animated_as_video=resolved_animated_as_video
    )
    resolved_language = pick.text(language, "language", default="en", empty_cli_counts=False)
    resolved_recursive = pick.flag(recursive, "recursive", False)

    discovered = _scan_media_files(input_dir, allowed_exts=allowed_exts, recursive=resolved_recursive)
    ordered_items: list[MediaItem] = []
    seen_paths: set[Path] = set()

    # Manifest explicit list supports generic 'items' or legacy 'videos' key.
    manifest_items = manifest.get("items")
    if manifest_items is None:
        manifest_items = manifest.get("videos")

    if isinstance(manifest_items, list):
        for entry in manifest_items:
            if isinstance(entry, str):
                entry_dict: dict[str, Any] = {"file": entry}
            elif isinstance(entry, dict):
                entry_dict = entry
            else:
                raise ValueError(f"Invalid item entry in manifest: {entry!r}")

            rel_file = entry_dict.get("file")
            if not rel_file:
                raise ValueError(f"Manifest item entry is missing 'file': {entry_dict!r}")

            candidate_path = (manifest_dir / rel_file).resolve()
            if not candidate_path.is_file():
                candidate_path = (input_dir / rel_file).resolve()
            if not candidate_path.is_file():
                raise FileNotFoundError(f"Media file referenced in manifest not found: {rel_file}")

            kind = ALL_KNOWN_EXTS.get(candidate_path.suffix.lower())
            if kind is None:
                raise ValueError(f"Unsupported file extension in manifest: {candidate_path.name}")

            seen_paths.add(candidate_path)
            raw_desc = entry_dict.get("description")
            description = (
                str(raw_desc).strip()
                if raw_desc is not None
                else (_read_sidecar_text(candidate_path) if kind != "text" else "")
            )
            poster_time = entry_dict.get("poster_time")
            section_val = entry_dict.get("section")
            section_str = str(section_val).strip() if section_val else None

            subs = (
                discover_subtitles(candidate_path, default_lang=resolved_language)
                if kind == "video"
                else []
            )
            if kind == "video" and isinstance(entry_dict.get("subtitles"), list):
                explicit_subs: list[SubtitleTrack] = []
                for sub_e in entry_dict["subtitles"]:
                    if isinstance(sub_e, str):
                        sub_e = {"file": sub_e}
                    if not isinstance(sub_e, dict) or not sub_e.get("file"):
                        raise ValueError(f"Invalid subtitle entry in manifest: {sub_e!r}")
                    sub_p = _resolve_manifest_file(
                        str(sub_e["file"]), manifest_dir, input_dir, "Subtitle file"
                    )
                    if sub_p.suffix.lower() not in (".vtt", ".srt"):
                        raise ValueError(
                            f"Subtitle file must be .vtt or .srt: {sub_e['file']}"
                        )
                    sub_lang = str(sub_e.get("lang") or resolved_language)
                    sub_label = str(sub_e.get("label") or _label_for_lang(sub_lang))
                    explicit_subs.append(
                        SubtitleTrack(source_path=sub_p, lang=sub_lang, label=sub_label)
                    )
                if explicit_subs:
                    subs = explicit_subs

            ordered_items.append(
                MediaItem(
                    index=len(ordered_items) + 1,
                    source_path=candidate_path,
                    kind=kind,
                    title=str(entry_dict.get("title") or title_from_filename(candidate_path)),
                    title_is_auto=not entry_dict.get("title"),
                    asset_root=input_dir,
                    description=description,
                    section=section_str,
                    poster_time=float(poster_time) if poster_time is not None else None,
                    subtitles=subs,
                )
            )

    include_unlisted = bool(manifest.get("include_unlisted", True))
    if include_unlisted or not ordered_items:
        for path, section_name in discovered:
            if path in seen_paths:
                continue
            kind = ALL_KNOWN_EXTS[path.suffix.lower()]
            seen_paths.add(path)
            ordered_items.append(
                MediaItem(
                    index=len(ordered_items) + 1,
                    source_path=path,
                    kind=kind,
                    title=title_from_filename(path),
                    title_is_auto=True,
                    asset_root=input_dir,
                    description=_read_sidecar_text(path) if kind != "text" else "",
                    section=section_name,
                    subtitles=(
                        discover_subtitles(path, default_lang=resolved_language)
                        if kind == "video"
                        else []
                    ),
                )
            )

    if not ordered_items:
        ext_list = ", ".join(allowed_exts)
        raise ValueError(
            f"No matching media files ({ext_list}) found in {input_dir}. "
            f"Use --type or --include to select other media formats."
        )

    resolved_cover: Optional[Path] = None
    if cover_image is not None:
        resolved_cover = cover_image.resolve()
        if not resolved_cover.is_file():
            raise FileNotFoundError(f"Cover image not found: {resolved_cover}")
    elif manifest.get("cover"):
        resolved_cover = _resolve_manifest_file(
            str(manifest["cover"]), manifest_dir, input_dir, "Cover image"
        )

    about_md = _resolve_markdown_field(
        cli_path=about_path,
        manifest_val=manifest.get("about"),
        input_dir=input_dir,
        manifest_dir=manifest_dir,
        auto_names=("about.md", "about.txt", "bio.md"),
    )
    contact_md = _resolve_markdown_field(
        cli_path=contact_path,
        manifest_val=manifest.get("contact"),
        input_dir=input_dir,
        manifest_dir=manifest_dir,
        auto_names=("contact.md", "contact.txt"),
    )

    resolved_cover_photo: Optional[Path] = None
    if cover_photo is not None:
        resolved_cover_photo = cover_photo.resolve()
        if not resolved_cover_photo.is_file():
            raise FileNotFoundError(f"Cover photo not found: {resolved_cover_photo}")
    elif manifest.get("cover_photo"):
        resolved_cover_photo = _resolve_manifest_file(
            str(manifest["cover_photo"]), manifest_dir, input_dir, "Cover photo"
        )

    today = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")
    config = BookConfig(
        title=pick.text(title, "title", empty_cli_counts=False) or title_from_filename(input_dir),
        identifier=pick.text(identifier, "identifier").strip(),
        book_type=resolved_book_type,
        targets=target_profile.targets,
        include_extensions=allowed_exts,
        author=pick.text(author, "author"),
        subtitle=pick.text(subtitle, "subtitle"),
        language=resolved_language,
        theme=pick.choice(theme, "theme", "cinema", VALID_THEMES),
        template=pick.text(template, "template", empty_cli_counts=False),
        palette=pick.text(palette, "palette", empty_cli_counts=False),
        mode=pick.text(mode, "mode", empty_cli_counts=False),
        accent=pick.text(accent, "accent", empty_cli_counts=False),
        harmony=pick.text(harmony, "harmony", empty_cli_counts=False),
        embed_fonts=pick.flag(embed_fonts, "embed_fonts", True),
        # Naming a photo is itself a request for a photo cover.
        photo_cover=pick.flag(photo_cover, "photo_cover", False) or resolved_cover_photo is not None,
        cover_photo=resolved_cover_photo,
        layout=pick.choice(layout, "layout", "reflowable", VALID_LAYOUTS),
        # --no-toc-page always wins; otherwise the manifest may turn the page off.
        include_toc_page=pick.flag(None if include_toc_page else False, "include_toc_page", True),
        toc_style=pick.choice(
            toc_style, "toc_style", _default_toc_style_for_type(resolved_book_type), VALID_TOC_STYLES
        ),
        in_page_nav=pick.flag(in_page_nav, "in_page_nav", True),
        enable_smil=pick.flag(enable_smil, "smil", True),
        animated_as_video=resolved_animated_as_video,
        generate_cover=pick.flag(generate_cover, "generate_cover", True),
        cover_image=resolved_cover,
        about_markdown=about_md,
        contact_markdown=contact_md,
        subjects=_split_commas(pick.str_list(subjects or None, "subjects")),
        rights=pick.text(rights, "rights"),
        date=pick.text(date, "date", default=today),
        publisher=pick.text(publisher, "publisher"),
        collection_name=pick.text(collection_name, "series", "collection"),
        collection_position=pick.number(collection_position, "series_position"),
        items=ordered_items,
    )
    design_for(config)  # reject an unknown template, palette, mode or colour now
    return config
