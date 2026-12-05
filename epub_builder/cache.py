"""Housekeeping for the media cache: record what a build used and prune what went stale.

Only files directly inside the cache's own sub-folders are ever deleted, so pointing
--cache-dir at a folder that also holds other files cannot lose them. Use is recorded
in `last_used.json` rather than by touching files, because cache keys include a file's
modification time.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Iterable, Optional

MANAGED_SUBDIRS = ("videos", "audio", "images", "thumbnails", "posters", "subtitles", "covers")
INDEX_NAME = "last_used.json"
_DAY_SECONDS = 86400.0


def _load_index(cache_dir: Path) -> dict[str, float]:
    try:
        data = json.loads((cache_dir / INDEX_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {str(k): float(v) for k, v in data.items() if isinstance(v, (int, float))}


def _save_index(cache_dir: Path, index: dict[str, float]) -> None:
    tmp = cache_dir / f".{INDEX_NAME}.tmp"
    tmp.write_text(json.dumps(index, indent=0, sort_keys=True), encoding="utf-8")
    tmp.replace(cache_dir / INDEX_NAME)


def _managed_files(cache_dir: Path) -> Iterable[Path]:
    for sub in MANAGED_SUBDIRS:
        folder = cache_dir / sub
        if folder.is_dir():
            yield from (p for p in folder.iterdir() if p.is_file() and not p.is_symlink())


def _relative_key(cache_dir: Path, path: Path) -> Optional[str]:
    try:
        rel = path.resolve().relative_to(cache_dir.resolve())
    except ValueError:
        return None
    return rel.as_posix() if len(rel.parts) == 2 and rel.parts[0] in MANAGED_SUBDIRS else None


def record_use(cache_dir: Path, paths: Iterable[Optional[Path]]) -> None:
    """Mark cache files as used now. Paths outside the cache are ignored."""
    keys = [k for k in (_relative_key(cache_dir, p) for p in paths if p is not None) if k]
    if not keys or not cache_dir.is_dir():
        return
    index = _load_index(cache_dir)
    now = time.time()
    index.update((key, now) for key in keys)
    _save_index(cache_dir, index)


def prune_cache(cache_dir: Path, max_age_days: float) -> tuple[int, int]:
    """Delete cache files neither written nor used for `max_age_days`. Returns (files, bytes)."""
    if max_age_days <= 0 or not cache_dir.is_dir():
        return 0, 0
    index = _load_index(cache_dir)
    cutoff = time.time() - max_age_days * _DAY_SECONDS
    removed = freed = 0
    alive: dict[str, float] = {}
    for path in _managed_files(cache_dir):
        key = f"{path.parent.name}/{path.name}"
        stat = path.stat()
        if max(index.get(key, 0.0), stat.st_mtime) < cutoff:
            path.unlink(missing_ok=True)
            removed += 1
            freed += stat.st_size
        elif key in index:
            alive[key] = index[key]
    _save_index(cache_dir, alive)
    return removed, freed


def clear_cache(cache_dir: Path) -> tuple[int, int]:
    """Delete every file in the cache's managed sub-folders. Returns (files, bytes)."""
    if not cache_dir.is_dir():
        return 0, 0
    removed = freed = 0
    for path in _managed_files(cache_dir):
        freed += path.stat().st_size
        path.unlink(missing_ok=True)
        removed += 1
    _save_index(cache_dir, {})
    return removed, freed
