"""Probe live-class question image dimensions and enrich student payloads."""

from __future__ import annotations

from collections import OrderedDict

import re
import struct
from pathlib import Path
from typing import Any

from board_snapshot import _confined_file

_PROBE_HEADER_BYTES = 65_536

_SHA256_FILE = re.compile(
    r"^/api/classes/(\d+)/live-question-images/([a-f0-9]{64})\.[a-z0-9]+$"
)
_CURRICULUM = re.compile(r"^/curriculum-bank-images/[^/]+/(.+)$")


def probe_image_size_bytes(raw: bytes) -> tuple[int, int] | None:
    """Return width and height from PNG or JPEG bytes without loading PIL.

    Args:
        raw: File contents.

    Returns:
        ``(width, height)`` or ``None`` when the format is unknown.
    """
    if raw.startswith(b"\x89PNG\r\n\x1a\n") and len(raw) >= 24:
        try:
            width, height = struct.unpack(">II", raw[16:24])
            if width > 0 and height > 0:
                return int(width), int(height)
        except struct.error:
            return None
    if raw.startswith(b"\xff\xd8\xff"):
        offset = 2
        limit = min(len(raw), 512_000)
        while offset + 9 < limit:
            if raw[offset] != 0xFF:
                break
            marker = raw[offset + 1]
            if marker in (0xD8, 0x01):
                offset += 2
                continue
            if marker == 0xD9:
                break
            seg_len = struct.unpack(">H", raw[offset + 2 : offset + 4])[0]
            if seg_len < 2:
                break
            if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                height, width = struct.unpack(">HH", raw[offset + 5 : offset + 9])
                if width > 0 and height > 0:
                    return int(width), int(height)
                return None
            offset += 2 + seg_len
    if raw.startswith(b"RIFF") and len(raw) >= 30 and raw[8:12] == b"WEBP":
        try:
            width = 1 + int.from_bytes(raw[26:28], "little")
            height = 1 + int.from_bytes(raw[28:30], "little")
            if width > 1 and height > 1:
                return width, height
        except (IndexError, ValueError):
            return None
    return None


def _resolve_image_path(
    url: str,
    *,
    class_id: int | None,
    data_dir: Path,
    curriculum_root: Path | None,
) -> Path | None:
    """Map one student image URL to a readable file path.

    Args:
        url: Same-origin image URL from a student card.
        class_id: Owning class when the URL is class-scoped.
        data_dir: Fly ``/data`` root for live-question-images.
        curriculum_root: Optional ``.local-data/curriculum`` root.

    Returns:
        Existing file path, or ``None``.
    """
    path = str(url or "").strip()
    if not path.startswith("/"):
        return None
    live = _SHA256_FILE.match(path)
    if live and class_id is not None:
        try:
            owner = int(live.group(1))
        except (TypeError, ValueError):
            return None
        if owner != int(class_id):
            return None
        name = Path(path).name
        if not is_content_addressed_live_image(name):
            return None
        root = data_dir / "live-question-images" / str(owner)
        candidate = root / name
        try:
            return _confined_file(candidate, root)
        except (OSError, ValueError):
            return None
    cur = _CURRICULUM.match(path)
    if cur and curriculum_root is not None:
        rel = Path(cur.group(1))
        if rel.is_absolute() or ".." in rel.parts:
            return None
        return _confined_file(curriculum_root / rel, curriculum_root)
    return None


def _dimension_cache_key(url: str) -> str:
    """Stable memo key; live images use the SHA-256 digest only."""
    live = _SHA256_FILE.match(str(url or "").strip())
    if live:
        return f"live:{live.group(2)}"
    return f"url:{url}"


def _probe_image_header(path: Path) -> tuple[int, int] | None:
    """Read only a prefix of ``path`` and return image dimensions when known."""
    try:
        with path.open("rb") as handle:
            prefix = handle.read(_PROBE_HEADER_BYTES)
    except OSError:
        return None
    return probe_image_size_bytes(prefix)


_DIMENSION_CACHE: OrderedDict[str, tuple[int, int]] = OrderedDict()
_DIMENSION_CACHE_MAXSIZE = 2048


def _probed_dimensions_for_path(resolved_path: str) -> tuple[int, int] | None:
    """Probe one confined file path; only successful reads are memoized."""
    cached = _DIMENSION_CACHE.get(resolved_path)
    if cached is not None:
        _DIMENSION_CACHE.move_to_end(resolved_path)
        return cached
    path = Path(resolved_path)
    if not path.is_file():
        return None
    dims = _probe_image_header(path)
    if dims is None:
        return None
    _DIMENSION_CACHE[resolved_path] = dims
    _DIMENSION_CACHE.move_to_end(resolved_path)
    if len(_DIMENSION_CACHE) > _DIMENSION_CACHE_MAXSIZE:
        _DIMENSION_CACHE.popitem(last=False)
    return dims


def _cached_image_dimensions(url: str, path: Path | None) -> tuple[int, int] | None:
    """Return dimensions for ``url``, memoized by digest for live image URLs."""
    if path is None:
        return None
    try:
        confined = _confined_file(path, path.parent)
    except (OSError, ValueError):
        return None
    if not confined.is_file():
        return None
    return _probed_dimensions_for_path(str(confined.resolve()))


def reset_image_dimension_cache_for_tests() -> None:
    """Clear the in-process dimension memo (unit tests only)."""
    _DIMENSION_CACHE.clear()


def enrich_student_image_figures(
    payload: dict[str, Any],
    *,
    class_id: int | None,
    data_dir: Path,
    curriculum_root: Path | None = None,
) -> dict[str, Any]:
    """Attach width and height to stem ``image_urls`` when dimensions are known.

    Mutates a copy of ``payload`` only. ``image_url`` stays a string for
  legacy callers; ``image_urls`` becomes records with ``url``, ``width``,
  and ``height`` when a file can be read.

    Args:
        payload: Student-safe question body after image rewrite.
        class_id: Class whose files may be stat'd.
        data_dir: School data directory.
        curriculum_root: Curriculum cache on disk, if present.

    Returns:
        A display copy with figure sizes when available.
    """
    if not isinstance(payload, dict):
        return {}
    out = dict(payload)
    urls = _collect_image_urls(out)
    if not urls:
        return out
    def dims_for(url: str) -> tuple[int, int] | None:
        path = _resolve_image_path(
            url,
            class_id=class_id,
            data_dir=data_dir,
            curriculum_root=curriculum_root,
        )
        return _cached_image_dimensions(url, path)

    figures = []
    for url in urls:
        size = dims_for(url)
        row: dict[str, Any] = {"url": url}
        if size:
            row["width"], row["height"] = int(size[0]), int(size[1])
        figures.append({k: row[k] for k in ("url", "width", "height") if k in row})
    if figures:
        out["image_urls"] = figures
        if figures[0].get("url"):
            out["image_url"] = str(figures[0]["url"])
    return out


def _collect_image_urls(payload: dict[str, Any]) -> list[str]:
    """Gather distinct stem image URLs from a student question payload."""
    urls: list[str] = []
    seen: set[str] = set()

    def add(raw: Any) -> None:
        if isinstance(raw, dict):
            url = str(raw.get("url") or raw.get("src") or "").strip()
        else:
            url = str(raw or "").strip()
        if url and url not in seen:
            seen.add(url)
            urls.append(url)

    listed = payload.get("image_urls")
    if isinstance(listed, list):
        for row in listed:
            add(row)
    add(payload.get("image_url"))
    return urls


def is_content_addressed_live_image(filename: str) -> bool:
    """True when a stored live filename is a SHA-256 digest plus an extension."""
    return bool(re.fullmatch(r"[a-f0-9]{64}\.[a-z]{3,4}", str(filename or "").strip(), re.I))