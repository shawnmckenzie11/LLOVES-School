"""Interim live-class pack registry from catalogue briefs.

Does not invent a CMS. Discovers ``{CODE}-M*-C*-stem-and-slide.md`` and
``{CODE}-M*-C*-minds-on-student.md`` under
``content-builder/catalogue/challenges/module-briefs/``. Wired runtime
packs today are MCF3M Module 1 · C1/C2/C3 (Minds-On, TC, CONS).
"""

from __future__ import annotations

import copy
import re
import threading
import time
from pathlib import Path
from typing import Any

try:
    from live_class_metadata import metadata_root
except ImportError:  # ``python3 lms/app.py`` package import
    from lms.live_class_metadata import metadata_root

DEFAULT_LIVE_MODULE = "M1"
DEFAULT_COURSE = "MCF3M"
MODULE_RE = re.compile(r"^M\d+$")
SLOT_RE = re.compile(r"^C\d+$")
STEM_NAME = re.compile(
    r"^(?P<course>[A-Z]{3,}\d[A-Z]?)-(?P<module>M\d+)-(?P<slot>C\d+)-stem-and-slide\.md$"
)
MINDS_ON_NAME = re.compile(
    r"^(?P<course>[A-Z]{3,}\d[A-Z]?)-(?P<module>M\d+)-(?P<slot>C\d+)-minds-on-student\.md$"
)


_REPO_ROOT: Path | None = None
_REGISTRY_LOCK = threading.Lock()
_REGISTRY_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_REGISTRY_TTL_S = 30.0


def _repo_root() -> Path:
    """Return the repository root that holds ``content-builder/``."""
    global _REPO_ROOT
    if _REPO_ROOT is not None:
        return _REPO_ROOT
    here = Path(__file__).resolve()
    found = here.parents[1]
    for parent in here.parents:
        if (parent / "content-builder" / "catalogue").is_dir():
            found = parent
            break
    _REPO_ROOT = found
    return found


def clear_live_class_registry_cache() -> None:
    """Drop the in-process pack registry cache (tests and pack edits)."""
    with _REGISTRY_LOCK:
        _REGISTRY_CACHE.clear()


def briefs_root() -> Path:
    """Return ``content-builder/catalogue/challenges/module-briefs``."""
    return (
        _repo_root()
        / "content-builder"
        / "catalogue"
        / "challenges"
        / "module-briefs"
    )


def normalize_live_module(raw: Any) -> str:
    """Return ``M1``, ``M2``, … Unknown values fall back to M1.

    Args:
        raw: Posted or stored module id.
    """
    text = str(raw or "").strip().upper()
    if MODULE_RE.fullmatch(text):
        return text
    return DEFAULT_LIVE_MODULE


def normalize_course_code(raw: Any) -> str:
    """Return an Ontario course code, defaulting to MCF3M.

    Args:
        raw: Offering ``ontario_code``.
    """
    text = str(raw or "").strip().upper()
    return text or DEFAULT_COURSE


def minds_on_brief_relpath(course: str, module: str, slot: str) -> str:
    """Catalogue-relative path for one Minds-On student brief.

    Args:
        course: Ontario code, e.g. ``MCF3M``.
        module: ``M1``.
        slot: ``C1``.
    """
    return (
        "catalogue/challenges/module-briefs/minds-on/"
        f"{normalize_course_code(course)}-{normalize_live_module(module)}-"
        f"{str(slot or 'C1').strip().upper()}-minds-on-student.md"
    )


def live_class_registry(course: Any = None) -> dict[str, Any]:
    """Discover modules and four live-class slots from LMS metadata files.

    Args:
        course: Ontario code to filter. Empty uses MCF3M.

    Returns:
        ``{course, modules, slots_by_module, packs}``.
    """
    code = normalize_course_code(course)
    now = time.monotonic()
    with _REGISTRY_LOCK:
        hit = _REGISTRY_CACHE.get(code)
        if hit is not None and now - hit[0] < _REGISTRY_TTL_S:
            return copy.deepcopy(hit[1])
    scanned = _scan_live_class_registry(code)
    with _REGISTRY_LOCK:
        _REGISTRY_CACHE[code] = (time.monotonic(), scanned)
    return copy.deepcopy(scanned)


def _scan_live_class_registry(code: str) -> dict[str, Any]:
    """Walk metadata files once for ``live_class_registry``."""
    root = metadata_root() / code
    found: dict[tuple[str, str], dict[str, Any]] = {}
    if root.is_dir():
        for path in root.glob("M*/C*.json"):
            module = path.parent.name
            slot = path.stem
            if not MODULE_RE.fullmatch(module) or not SLOT_RE.fullmatch(slot):
                continue
            key = (module, slot)
            found[key] = {
                "course": code,
                "module": module,
                "slot": slot,
                "metadata_path": str(path.relative_to(_repo_root())),
                "stem_path": "",
                "minds_on_path": minds_on_brief_relpath(code, module, slot),
            }
    if not found and code == DEFAULT_COURSE:
        for slot in ("C1", "C2", "C3", "C4"):
            found[("M1", slot)] = {
                "course": code,
                "module": "M1",
                "slot": slot,
                "metadata_path": "",
                "stem_path": "",
                "minds_on_path": minds_on_brief_relpath(code, "M1", slot),
            }
    modules = sorted({key[0] for key in found}, key=lambda m: int(m[1:] or 0))
    slots_by_module: dict[str, list[str]] = {}
    for module, slot in sorted(found, key=lambda pair: (int(pair[0][1:] or 0), int(pair[1][1:] or 0))):
        slots_by_module.setdefault(module, []).append(slot)
    packs = [found[key] for key in sorted(found, key=lambda pair: (int(pair[0][1:] or 0), int(pair[1][1:] or 0)))]
    try:
        from artifact import live_media_catalog
    except ImportError:
        from lms.artifact import live_media_catalog
    catalog = live_media_catalog()
    for row in packs:
        media = catalog.get(row["slot"]) or {}
        if media.get("url"):
            row["media_url"] = media["url"]
            row["media_title"] = media.get("title") or ""
    return {
        "course": code,
        "modules": modules or [DEFAULT_LIVE_MODULE],
        "slots_by_module": slots_by_module
        or {DEFAULT_LIVE_MODULE: ["C1", "C2", "C3", "C4"]},
        "packs": packs,
        "interim": False,
    }
