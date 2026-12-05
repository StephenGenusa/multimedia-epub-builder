"""Target device compatibility profiles for Apple Books, Android, and Universal EPUB 3."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from .models import ProbeInfo

VALID_TARGETS = ("apple", "android", "universal")


@dataclass(frozen=True)
class TargetProfile:
    """Resolved intersection of media compatibility constraints across target devices."""

    targets: tuple[str, ...]
    native_video_exts: frozenset[str]
    native_audio_exts: frozenset[str]
    native_audio_codecs: frozenset[str]
    preferred_audio_ext: str  # ".m4a" or ".mp3"
    native_image_exts: frozenset[str]
    allow_static_webp: bool
    allow_animated_gif: bool
    max_image_pixels: Optional[int]  # e.g., 5_600_000 for Apple Books
    max_image_edge: Optional[int]  # e.g., 3200 for Android / Google Play Books
    animated_as_video: bool
    warn_epub_gib: float

    @property
    def label(self) -> str:
        return "+".join(self.targets)

    def needs_video_conversion(self, source: Path, probe: ProbeInfo) -> bool:
        if source.suffix.lower() not in self.native_video_exts:
            return True
        return not probe.is_epub_safe_video

    def needs_audio_conversion(self, source: Path, probe: ProbeInfo) -> bool:
        ext = source.suffix.lower()
        if ext not in self.native_audio_exts:
            return True
        if probe.audio_codec not in self.native_audio_codecs:
            return True
        return False

    def needs_image_conversion(self, source: Path, probe: ProbeInfo) -> tuple[bool, str]:
        """Return (needs_conversion, reason) for an image file under this target profile."""
        ext = source.suffix.lower()

        if ext == ".svg":
            return False, ""

        if probe.is_animated:
            if ext == ".webp":
                return True, "animated WebP -> looping MP4"
            if ext in (".gif", ".png") and (self.animated_as_video or not self.allow_animated_gif):
                return True, f"animated {ext.lstrip('.').upper()} -> looping MP4"
            if self.max_image_pixels and probe.width * probe.height > self.max_image_pixels:
                return True, f"exceeds {self.max_image_pixels / 1e6:.1f} MP limit"
            if self.max_image_edge and max(probe.width, probe.height) > self.max_image_edge:
                return True, f"exceeds {self.max_image_edge}px edge limit"
            return False, ""

        if ext == ".webp" and not self.allow_static_webp:
            return True, "WebP unsupported on target -> JPG/PNG"
        if ext not in self.native_image_exts:
            return True, f"{ext} unsupported on target -> JPG/PNG"
        if self.max_image_pixels and probe.width * probe.height > self.max_image_pixels:
            return True, f"exceeds {self.max_image_pixels / 1e6:.1f} MP limit"
        if self.max_image_edge and max(probe.width, probe.height) > self.max_image_edge:
            return True, f"exceeds {self.max_image_edge}px edge limit"
        return False, ""


def resolve_target_profile(
    raw_targets: Optional[list[str]] = None,
    animated_as_video: bool = False,
) -> TargetProfile:
    """Resolve one or more target device names into their strictest compatible intersection."""
    expanded: list[str] = []
    for raw in raw_targets or ["apple"]:
        for tok in raw.split(","):
            name = tok.strip().lower()
            if not name:
                continue
            if name not in VALID_TARGETS:
                raise ValueError(
                    f"Unknown target '{name}'. Choose from: {', '.join(VALID_TARGETS)}."
                )
            if name == "universal":
                for sub in ("apple", "android"):
                    if sub not in expanded:
                        expanded.append(sub)
            elif name not in expanded:
                expanded.append(name)

    if not expanded:
        expanded = ["apple"]

    has_apple = "apple" in expanded
    has_android = "android" in expanded

    # Audio: Apple prefers M4A/AAC; Android & Universal prefer MP3 for broadest reader support.
    preferred_audio_ext = ".mp3" if has_android else ".m4a"

    # Images: Apple supports static WebP + enforces 5.6 MP cap;
    # Android/Play Books converts WebP -> JPG/PNG and enforces <= 3200px max edge.
    allow_static_webp = has_apple and not has_android
    native_images = {".jpg", ".jpeg", ".png", ".gif", ".svg"}
    if allow_static_webp:
        native_images.add(".webp")

    max_pixels = 5_600_000 if has_apple else None
    max_edge = 3200 if has_android else None
    warn_gib = 1.5 if has_apple else 2.0

    return TargetProfile(
        targets=tuple(expanded),
        native_video_exts=frozenset({".mp4"}),
        native_audio_exts=frozenset({".mp3", ".m4a"}),
        native_audio_codecs=frozenset({"mp3", "aac"}),
        preferred_audio_ext=preferred_audio_ext,
        native_image_exts=frozenset(native_images),
        allow_static_webp=allow_static_webp,
        allow_animated_gif=True,
        max_image_pixels=max_pixels,
        max_image_edge=max_edge,
        animated_as_video=animated_as_video,
        warn_epub_gib=warn_gib,
    )
