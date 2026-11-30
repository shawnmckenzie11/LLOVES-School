"""Student-facing prefetch cards for upcoming live questions (MCK-569)."""

from __future__ import annotations

from copy import deepcopy
from typing import Any, TYPE_CHECKING

from live_class_metadata import _placement_sort_key

if TYPE_CHECKING:
    from school_db import SchoolDB

# Keys allowed on the outer prefetch row (tests assert this exact set).
PREFETCH_ROW_KEYS = frozenset({"item_id", "placement_key", "page_number", "stage", "content"})

# Student-safe content keys only: stem, choices, and image references.
PREFETCH_CONTENT_KEYS = frozenset(
    {
        "type",
        "kind",
        "text",
        "title",
        "stem",
        "prompt",
        "question",
        "text_html",
        "equation",
        "equation_latex",
        "options",
        "choices",
        "options_html",
        "options_image_urls",
        "image_url",
        "image_urls",
        "image_alts",
        "image_alt",
        "image_as_board_background",
        "answer_with",
        "item_id",
        "id",
        "placement_key",
        "rank_options",
    }
)

_PREFETCH_SKIP_KINDS = frozenset({"media", "whiteboard", "slides"})


def slim_prefetch_content(content: dict[str, Any]) -> dict[str, Any]:
    """Return only MCK-569 allowlisted keys from one student-safe card body."""
    if not isinstance(content, dict):
        return {}
    return {key: content[key] for key in PREFETCH_CONTENT_KEYS if key in content}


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
    limit: int = 3,
) -> list[dict[str, Any]]:
    """Return the next ``limit`` unpublished deck questions in placement order."""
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
        ref = prefetch_row_ref(row)
        if ref and ref in published_refs:
            continue
        if any(prefetch_row_ref(row) == prefetch_row_ref(existing) for existing in out):
            continue
        out.append(row)
        if len(out) >= max(0, int(limit)):
            break
    return out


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
        Rows with allowlisted ``content`` only. No answer keys or teacher-only
        fields.
    """
    session_row = school.get_live_session(int(session_id))
    if session_row is None or session_row.get("status") != "active":
        return []
    metadata = school.live_class_metadata_for_session(int(session_id))
    module = str((school.live_session_teacher_state_payload(session_id) or {}).get("live_module") or "")
    course = school._section_code_for_class(int(class_id))
    published = published_catalogue_refs(school.list_live_session_items(int(session_id)))
    data_dir = school.data_dir
    try:
        from pathlib import Path

        from question_image_figures import enrich_student_image_figures
    except ImportError:
        from pathlib import Path

        from lms.question_image_figures import enrich_student_image_figures

    curriculum_root = None
    cache = Path(__file__).resolve().parent.parent / ".local-data" / "curriculum" / str(course).split("-")[0]
    if cache.is_dir():
        curriculum_root = cache

    cards: list[dict[str, Any]] = []
    for row in upcoming_prefetch_rows(metadata, published_refs=published, limit=limit):
        public = school._student_public_item_payload(
            row,
            class_id=int(class_id),
            module=module,
            course_code=course,
        )
        public = enrich_student_image_figures(
            public,
            class_id=int(class_id),
            data_dir=Path(str(data_dir)),
            curriculum_root=curriculum_root,
        )
        content = slim_prefetch_content(public)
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