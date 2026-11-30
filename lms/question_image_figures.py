"""Probe live-class question image dimensions and enrich student payloads."""

from __future__ import annotations

import re
import struct
from pathlib import Path
from typing import Any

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
        candidate = (
            data_dir / "live-question-images" / str(owner) / Path(live.group(2)).name
        )
        return candidate if candidate.is_file() else None
    cur = _CURRICULUM.match(path)
    if cur and curriculum_root is not None:
        candidate = curriculum_root / cur.group(1)
        return candidate if candidate.is_file() else None
    return None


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
    size_cache: dict[str, tuple[int, int] | None] = {}

    def dims_for(url: str) -> tuple[int, int] | None:
        if url not in size_cache:
            path = _resolve_image_path(
                url,
                class_id=class_id,
                data_dir=data_dir,
                curriculum_root=curriculum_root,
            )
            if path is None:
                size_cache[url] = None
            else:
                try:
                    size_cache[url] = probe_image_size_bytes(path.read_bytes())
                except OSError:
                    size_cache[url] = None
        return size_cache[url]

    figures = []
    for url in urls:
        size = dims_for(url)
        row: dict[str, Any] = {"url": url}
        if size:
            row["width"], row["height"] = size
        figures.append(row)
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