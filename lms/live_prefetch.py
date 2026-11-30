"""Student-facing prefetch cards for upcoming live question images (MCK-569)."""

from __future__ import annotations

import json
import re
from copy import deepcopy
from pathlib import Path
from typing import Any, TYPE_CHECKING

from live_class_metadata import _placement_sort_key

if TYPE_CHECKING:
    from school_db import SchoolDB

# Keys allowed on the outer prefetch row (tests assert this exact set).
PREFETCH_ROW_KEYS = frozenset({"item_id", "placement_key", "page_number", "stage", "content"})

# Prefetch ``content`` carries image references only — no stem or choice text.
PREFETCH_IMAGE_KEYS = frozenset({"image_url", "image_urls", "options_image_urls"})

_PREFETCH_SKIP_KINDS = frozenset({"media", "whiteboard", "slides"})
_LIVE_IMAGE_NAME = re.compile(r"^([a-f0-9]{64})\.[a-z0-9]+$", re.I)


def prefetch_row_ref(row: dict[str, Any]) -> str:
    """Stable catalogue ref used to match lifecycle publication."""
    for field in ("placement_key", "item_id", "id", "ref", "item_ref"):
        token = str(row.get(field) or "").strip()
        if token:
            return token
    return ""


def prefetchable_metadata_row(row: dict[str, Any]) -> bool:
    """True when a metadata row is a paintable question card."""
    if not isinstance(row, dict):
        return False
    kind = str(row.get("item_type") or row.get("kind") or "").strip().lower()
    if kind in _PREFETCH_SKIP_KINDS:
        return False
    qtype = str(row.get("type") or row.get("item_type") or "mc").strip().lower()
    if qtype in _PREFETCH_SKIP_KINDS:
        return False
    return bool(
        str(row.get("text") or row.get("title") or row.get("stem") or "").strip()
        or str(row.get("text_html") or "").strip()
        or row.get("options")
        or row.get("choices")
        or row.get("image_url")
        or row.get("image_urls")
    )


def published_catalogue_refs(items: list[dict[str, Any]]) -> set[str]:
    """Refs for lifecycle rows this session already published."""
    refs: set[str] = set()
    for row in items:
        status = str(row.get("status") or "").strip().lower()
        published_at = row.get("published_at")
        if status not in {"active", "closed"} and not published_at:
            continue
        for field in ("item_id", "placement_key"):
            token = str(row.get(field) or "").strip()
            if token:
                refs.add(token)
    return refs


def upcoming_prefetch_rows(
    metadata: dict[str, Any],
    *,
    published_refs: set[str],
    current_stage: str,
    limit: int = 3,
) -> list[dict[str, Any]]:
    """Return the next ``limit`` unpublished deck questions on the current stage."""
    stage_key = str(current_stage or "").strip().lower()
    rows = [
        deepcopy(row)
        for row in metadata.get("questions") or []
        if isinstance(row, dict) and prefetchable_metadata_row(row)
    ]
    if not rows:
        rows = [
            deepcopy(row)
            for row in metadata.get("items") or []
            if isinstance(row, dict) and prefetchable_metadata_row(row)
        ]
    rows.sort(key=_placement_sort_key)
    out: list[dict[str, Any]] = []
    for row in rows:
        if stage_key:
            row_stage = str(row.get("stage") or "").strip().lower()
            if row_stage and row_stage != stage_key:
                continue
        ref = prefetch_row_ref(row)
        if ref and ref in published_refs:
            continue
        if any(prefetch_row_ref(row) == prefetch_row_ref(existing) for existing in out):
            continue
        out.append(row)
        if len(out) >= max(0, int(limit)):
            break
    return out


def prefetch_image_body(public: dict[str, Any]) -> dict[str, Any]:
    """Return only image URL fields from a student-safe question body.

    Args:
        public: Student-safe payload after image rewrite.

    Returns:
        Allowlisted image keys only, or ``{}`` when there is nothing to prefetch.
    """
    if not isinstance(public, dict):
        return {}
    out: dict[str, Any] = {}
    if isinstance(public.get("image_urls"), list) and public.get("image_urls"):
        out["image_urls"] = public["image_urls"]
    url = str(public.get("image_url") or "").strip()
    if url and "image_urls" not in out:
        out["image_url"] = url
    opt = public.get("options_image_urls")
    if isinstance(opt, list) and opt:
        out["options_image_urls"] = opt
    return out if out else {}


def image_urls_from_prefetch_content(content: dict[str, Any]) -> list[str]:
    """Collect same-origin URLs from one prefetch card ``content`` body."""
    urls: list[str] = []
    seen: set[str] = set()

    def add(raw: Any) -> None:
        url = str(raw or "").strip()
        if not url or not url.startswith("/") or url in seen:
            return
        seen.add(url)
        urls.append(url)

    if not isinstance(content, dict):
        return urls
    listed = content.get("image_urls")
    if isinstance(listed, list):
        for row in listed:
            if isinstance(row, dict):
                add(row.get("url") or row.get("src"))
            else:
                add(row)
    add(content.get("image_url"))
    opt = content.get("options_image_urls")
    if isinstance(opt, list):
        for row in opt:
            add(row)
    return urls


def prefetch_card_image_filenames(cards: list[dict[str, Any]]) -> set[str]:
    """Return basenames for images named on prefetch rows."""
    names: set[str] = set()
    for card in cards:
        if not isinstance(card, dict):
            continue
        for url in image_urls_from_prefetch_content(card.get("content") or {}):
            name = Path(url).name
            if _LIVE_IMAGE_NAME.match(name):
                names.add(name.lower())
    return names


def build_student_prefetch_cards(
    school: SchoolDB,
    session_id: int,
    class_id: int,
    *,
    limit: int = 3,
) -> list[dict[str, Any]]:
    """Build up to ``limit`` student prefetch rows for ``/api/student/state``.

    Args:
        school: School database API.
        session_id: ``live_class_sessions.id``.
        class_id: Game-show ``classes.id``.
        limit: Maximum cards (default three).

    Returns:
        Rows whose ``content`` carries image URLs only (no stem or choices).
    """
    session_row = school.get_live_session(int(session_id))
    if session_row is None or session_row.get("status") != "active":
        return []
    try:
        session_class_id = int(session_row.get("class_id"))
    except (TypeError, ValueError):
        return []
    if session_class_id != int(class_id):
        return []
    teacher = school.live_session_teacher_state_payload(session_id) or {}
    current_stage = str(teacher.get("stage") or "").strip().lower()
    metadata = school.live_class_metadata_for_session(int(session_id))
    module = str(teacher.get("live_module") or "")
    course = school._section_code_for_class(int(class_id))
    published = published_catalogue_refs(school.list_live_session_items(int(session_id)))
    cards: list[dict[str, Any]] = []
    for row in upcoming_prefetch_rows(
        metadata,
        published_refs=published,
        current_stage=current_stage,
        limit=limit,
    ):
        public = school._student_public_item_payload(
            row,
            class_id=int(class_id),
            module=module,
            course_code=course,
        )
        content = prefetch_image_body(public)
        if not content:
            continue
        ref = prefetch_row_ref(row)
        item = {
            "item_id": ref,
            "placement_key": str(row.get("placement_key") or ref),
            "page_number": row.get("page_number"),
            "stage": str(row.get("stage") or ""),
            "content": content,
        }
        cards.append({key: item[key] for key in PREFETCH_ROW_KEYS if key in item})
    return cards


def published_live_image_filenames(
    school: SchoolDB,
    session_id: int,
    class_id: int,
) -> set[str]:
    """Content-addressed filenames exposed on published lifecycle rows."""
    prefix = f"/api/classes/{int(class_id)}/live-question-images/"
    names: set[str] = set()
    for row in school.list_live_session_items(int(session_id)):
        status = str(row.get("status") or "").strip().lower()
        if status not in {"active", "closed"} and not row.get("published_at"):
            continue
        blob = json.dumps(row, default=str)
        if prefix not in blob:
            continue
        for token in re.findall(re.escape(prefix) + r"([a-f0-9]{64}\.[a-z0-9]+)", blob, re.I):
            names.add(Path(token).name.lower())
    return names


def student_allowed_content_addressed_live_images(
    school: SchoolDB,
    session_id: int,
    class_id: int,
) -> set[str]:
    """Filenames a student may warm-cache: published rows plus prefetch."""
    allowed = published_live_image_filenames(school, session_id, class_id)
    allowed |= prefetch_card_image_filenames(
        build_student_prefetch_cards(school, session_id, class_id)
    )
    return allowed
