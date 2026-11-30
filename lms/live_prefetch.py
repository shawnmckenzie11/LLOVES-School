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

# Cap stage-wide prefetch so a huge deck cannot megabyte the channel.
PREFETCH_STAGE_IMAGE_CAP = 64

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
        slim: list[dict[str, Any]] = []
        for row in public["image_urls"]:
            if isinstance(row, dict):
                entry = {
                    key: row[key]
                    for key in ("url", "width", "height")
                    if key in row and row[key] is not None and row[key] != ""
                }
                if entry.get("url"):
                    slim.append(entry)
            else:
                url = str(row or "").strip()
                if url:
                    slim.append({"url": url})
        if slim:
            out["image_urls"] = slim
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


def prefetch_cards_stamp(cards: list[dict[str, Any]]) -> str:
    """Stable short stamp for a prefetch card list (MCK-569)."""
    import hashlib

    blob = json.dumps(cards, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]

def _metadata_row_image_filenames(row: dict[str, Any], class_id: int) -> tuple[str, ...]:
    """Content-addressed image basenames on a catalogue row (metadata only)."""
    names: set[str] = set()
    blob = json.dumps(row, sort_keys=True, separators=(",", ":"), default=str)
    names |= _live_image_hashes_in_blob(blob, int(class_id))
    for field in ("image_url",):
        name = Path(str(row.get(field) or "").strip()).name
        if _LIVE_IMAGE_NAME.match(name):
            names.add(name.lower())
    for field in ("image_urls", "options_image_urls"):
        listed = row.get(field)
        if not isinstance(listed, list):
            continue
        for entry in listed:
            url = entry.get("url") if isinstance(entry, dict) else entry
            name = Path(str(url or "").strip()).name
            if _LIVE_IMAGE_NAME.match(name):
                names.add(name.lower())
    return tuple(sorted(names))


def stage_prefetch_metadata_rows(
    metadata: dict[str, Any],
    current_stage: str,
    *,
    copy_rows: bool = False,
) -> list[dict[str, Any]]:
    """All prefetchable catalogue rows on the teacher's stage (published or not).

    Args:
        metadata: Live catalogue metadata.
        current_stage: Teacher's active stage key.
        copy_rows: When true, deep-copy each row before returning it.
    """
    stage_key = str(current_stage or "").strip().lower()
    questions = metadata.get("questions") or []
    items = metadata.get("items") or []
    pool: list[dict[str, Any]] = []
    for row in questions:
        if isinstance(row, dict) and prefetchable_metadata_row(row):
            pool.append(row)
    if not pool:
        for row in items:
            if isinstance(row, dict) and prefetchable_metadata_row(row):
                pool.append(row)
    candidates: list[dict[str, Any]] = []
    for row in pool:
        if not isinstance(row, dict):
            continue
        row_stage = str(row.get("stage") or "").strip().lower()
        if stage_key and row_stage and row_stage != stage_key:
            continue
        candidates.append(deepcopy(row) if copy_rows else row)
    candidates.sort(key=_placement_sort_key)
    out: list[dict[str, Any]] = []
    seen_refs: set[str] = set()
    for row in candidates:
        ref = prefetch_row_ref(row)
        if ref and ref in seen_refs:
            continue
        if ref:
            seen_refs.add(ref)
        out.append(row)
    return out


def stage_image_channel_slices(
    metadata: dict[str, Any],
    class_id: int,
    current_stage: str,
    *,
    cap: int = PREFETCH_STAGE_IMAGE_CAP,
) -> list[tuple[str, tuple[str, ...]]]:
    """Ordered placement ref and image basenames for one stage."""
    slices: list[tuple[str, tuple[str, ...]]] = []
    for row in stage_prefetch_metadata_rows(metadata, current_stage, copy_rows=False):
        names = _metadata_row_image_filenames(row, int(class_id))
        if not names:
            continue
        ref = prefetch_row_ref(row)
        if not ref:
            continue
        slices.append((ref, names))
        if len(slices) >= max(1, int(cap)):
            break
    return slices


def prefetch_channel_token(
    school: "SchoolDB",
    session_id: int,
    class_id: int,
    *,
    teacher_state: dict[str, Any] | None = None,
    metadata: dict[str, Any] | None = None,
    item_rows: list[dict[str, Any]] | None = None,
) -> str:
    """Four-char token when stage or the stage image-name set changes.

    Args:
        school: School database.
        session_id: ``live_class_sessions.id``.
        class_id: Game-show ``classes.id``.
        teacher_state: Already loaded teacher state from ``/state`` (optional).
        metadata: Already loaded ``live_metadata`` from ``/state`` (optional).
        item_rows: Unused for the token; callers pass prefetched rows so poll
            code does not open another lifecycle query.
    """
    import hashlib

    _ = item_rows
    session_row = school.get_live_session(int(session_id))
    if session_row is None or session_row.get("status") != "active":
        return ""
    teacher = (
        teacher_state
        if isinstance(teacher_state, dict)
        else school.live_session_teacher_state_payload(int(session_id)) or {}
    )
    stage = str(teacher.get("stage") or "").strip().lower()
    meta = (
        metadata
        if isinstance(metadata, dict)
        else school.live_class_metadata_for_session(int(session_id))
    )
    slices = stage_image_channel_slices(meta, int(class_id), stage)
    parts = [f"{ref}|{','.join(names)}" for ref, names in slices]
    blob = f"{int(class_id)}|{stage}|" + ";".join(parts)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:4]


def build_student_prefetch_cards(
    school: SchoolDB,
    session_id: int,
    class_id: int,
    *,
    limit: int = PREFETCH_STAGE_IMAGE_CAP,
    teacher_state: dict[str, Any] | None = None,
    metadata: dict[str, Any] | None = None,
    item_rows: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Build image-only prefetch rows for every imaged card on the current stage.

    Args:
        school: School database API.
        session_id: ``live_class_sessions.id``.
        class_id: Game-show ``classes.id``.
        limit: Maximum rows (defaults to ``PREFETCH_STAGE_IMAGE_CAP``).
        teacher_state: Already loaded teacher state (optional).
        metadata: Already loaded deck metadata (optional).
        item_rows: Optional lifecycle rows; reserved for callers that already
            read ``live_session_items`` during ``/state``.

    Returns:
        Rows whose ``content`` carries image URLs only (no stem or choices).
    """
    _ = item_rows
    session_row = school.get_live_session(int(session_id))
    if session_row is None or session_row.get("status") != "active":
        return []
    try:
        session_class_id = int(session_row.get("class_id"))
    except (TypeError, ValueError):
        return []
    if session_class_id != int(class_id):
        return []
    teacher = (
        teacher_state
        if isinstance(teacher_state, dict)
        else school.live_session_teacher_state_payload(session_id) or {}
    )
    current_stage = str(teacher.get("stage") or "").strip().lower()
    meta = (
        metadata
        if isinstance(metadata, dict)
        else school.live_class_metadata_for_session(int(session_id))
    )
    module = str(teacher.get("live_module") or "")
    course = school._section_code_for_class(int(class_id))
    cards: list[dict[str, Any]] = []
    for row in stage_prefetch_metadata_rows(meta, current_stage, copy_rows=True):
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
        if len(cards) >= max(1, int(limit)):
            break
    return cards


_LIVE_HASH_IN_JSON = re.compile(
    r"/api/classes/(?P<class>\d+)/live-question-images/(?P<name>[a-f0-9]{64}\.[a-z0-9]+)",
    re.I,
)

def reset_live_image_allowlist_cache_for_tests() -> None:
    """No-op; allowlists are computed per request (multi-worker safe)."""
    return None


def _live_image_hashes_in_blob(blob: str, class_id: int) -> set[str]:
    """Extract content-addressed live image filenames from JSON text."""
    names: set[str] = set()
    owner = int(class_id)
    for match in _LIVE_HASH_IN_JSON.finditer(str(blob or "")):
        try:
            if int(match.group("class")) != owner:
                continue
        except (TypeError, ValueError):
            continue
        name = Path(match.group("name")).name
        if _LIVE_IMAGE_NAME.match(name):
            names.add(name.lower())
    return names


def _readonly_live_session_item_rows(school: SchoolDB, session_id: int) -> list[dict[str, Any]]:
    """Read lifecycle rows for allowlist work without rank-display claims."""
    with school._lock:
        rows = school.conn.execute(
            """
            SELECT item_json, status, published_at, item_id, placement_key
            FROM live_session_items
            WHERE live_session_id = ?
            ORDER BY sort_order ASC, id ASC
            """,
            (int(session_id),),
        ).fetchall()
    out: list[dict[str, Any]] = []
    for row in rows:
        out.append(
            {
                "item_json": row["item_json"],
                "status": row["status"],
                "published_at": row["published_at"],
                "item_id": row["item_id"],
                "placement_key": row["placement_key"],
            }
        )
    return out


def published_catalogue_refs_readonly(rows: list[dict[str, Any]]) -> set[str]:
    """Published placement refs from readonly lifecycle rows."""
    refs: set[str] = set()
    for row in rows:
        status = str(row.get("status") or "").strip().lower()
        if status not in {"active", "closed"} and not row.get("published_at"):
            continue
        for field in ("item_id", "placement_key"):
            token = str(row.get(field) or "").strip()
            if token:
                refs.add(token)
    return refs


def published_live_image_filenames_readonly(
    school: SchoolDB,
    session_id: int,
    class_id: int,
) -> set[str]:
    """Published lifecycle image hashes without ``list_live_session_items`` side effects."""
    names: set[str] = set()
    for row in _readonly_live_session_item_rows(school, session_id):
        status = str(row.get("status") or "").strip().lower()
        if status not in {"active", "closed"} and not row.get("published_at"):
            continue
        blob = str(row.get("item_json") or "")
        if not blob:
            continue
        names |= _live_image_hashes_in_blob(blob, class_id)
    return names


def prefetch_live_image_filenames_readonly(
    school: SchoolDB,
    session_id: int,
    class_id: int,
    *,
    teacher_state: dict[str, Any] | None = None,
    metadata: dict[str, Any] | None = None,
) -> set[str]:
    """Stage image hashes for allowlist work (student-safe, no rank writes)."""
    session_row = school.get_live_session(int(session_id))
    if session_row is None or session_row.get("status") != "active":
        return set()
    try:
        session_class_id = int(session_row.get("class_id"))
    except (TypeError, ValueError):
        return set()
    if session_class_id != int(class_id):
        return set()
    teacher = (
        teacher_state
        if isinstance(teacher_state, dict)
        else school.live_session_teacher_state_payload(session_id) or {}
    )
    current_stage = str(teacher.get("stage") or "").strip().lower()
    meta = (
        metadata
        if isinstance(metadata, dict)
        else school.live_class_metadata_for_session(int(session_id))
    )
    module = str(teacher.get("live_module") or "")
    course = school._section_code_for_class(int(class_id))
    names: set[str] = set()
    for row in stage_prefetch_metadata_rows(meta, current_stage, copy_rows=False):
        if not _metadata_row_image_filenames(row, int(class_id)):
            continue
        for name in _student_safe_image_filenames_from_catalogue_row(
            school,
            row,
            class_id=int(class_id),
            module=module,
            course=course,
        ):
            names.add(name)
        if len(names) >= PREFETCH_STAGE_IMAGE_CAP:
            break
    return names


def _student_safe_image_filenames_from_catalogue_row(
    school: SchoolDB,
    row: dict[str, Any],
    *,
    class_id: int,
    module: str,
    course: str,
) -> tuple[str, ...]:
    """Image basenames visible on the student card (teacher-only fields stripped)."""
    public = school._student_public_item_payload(
        row,
        class_id=int(class_id),
        module=str(module or ""),
        course_code=str(course or ""),
    )
    return tuple(sorted(filenames_from_student_question_content(public)))


def build_live_student_image_allowlist(
    school: SchoolDB,
    session_id: int,
    class_id: int,
) -> frozenset[str]:
    """Published plus prefetch image hashes for one active live session."""
    sid = int(session_id)
    cid = int(class_id)
    allowed = published_live_image_filenames_readonly(school, sid, cid)
    allowed |= prefetch_live_image_filenames_readonly(school, sid, cid)
    return frozenset(allowed)


def student_content_addressed_live_image_allowed(
    school: SchoolDB,
    session_id: int,
    class_id: int,
    filename: str,
    *,
    teacher_state: dict[str, Any] | None = None,
    metadata: dict[str, Any] | None = None,
) -> bool:
    """Return whether one content-addressed hash may be served on a live GET.

    Matches the basename against raw catalogue row hashes first, then runs
    ``_student_public_item_payload`` only on rows that reference the hash so
    teacher-only images (for example in ``key``) are rejected without scanning
    the whole stage with a public build per row.
    """
    safe_name = Path(str(filename or "")).name.lower()
    if not _LIVE_IMAGE_NAME.match(safe_name):
        return False
    sid = int(session_id)
    cid = int(class_id)
    published = published_live_image_filenames_readonly(school, sid, cid)
    if safe_name in {name.lower() for name in published}:
        return True
    session_row = school.get_live_session(sid)
    if session_row is None or session_row.get("status") != "active":
        return False
    try:
        session_class_id = int(session_row.get("class_id"))
    except (TypeError, ValueError):
        return False
    if session_class_id != cid:
        return False
    teacher = (
        teacher_state
        if isinstance(teacher_state, dict)
        else school.live_session_teacher_state_payload(sid) or {}
    )
    current_stage = str(teacher.get("stage") or "").strip().lower()
    meta = (
        metadata
        if isinstance(metadata, dict)
        else school.live_class_metadata_for_session(sid)
    )
    module = str(teacher.get("live_module") or "")
    course = school._section_code_for_class(cid)
    for row in stage_prefetch_metadata_rows(meta, current_stage, copy_rows=False):
        raw = _metadata_row_image_filenames(row, cid)
        if safe_name not in {name.lower() for name in raw}:
            continue
        safe = _student_safe_image_filenames_from_catalogue_row(
            school,
            row,
            class_id=cid,
            module=module,
            course=course,
        )
        if safe_name in {name.lower() for name in safe}:
            return True
    return False


def filenames_from_student_question_content(content: dict[str, Any]) -> set[str]:
    """Content-addressed filenames referenced on one student question body."""
    if not isinstance(content, dict):
        return set()
    body = prefetch_image_body(content)
    if not body:
        body = content
    return prefetch_card_image_filenames([{"content": body}])


def catchup_student_live_image_filenames(
    school: SchoolDB,
    class_id: int,
    student_id: int,
) -> frozenset[str]:
    """Image hashes on this student's open catch-up links (read-only)."""
    cid = int(class_id)
    sid = int(student_id)
    names: set[str] = set()
    for link in school.list_catchup_links(cid):
        token = str(link.get("token") or "").strip()
        if not token:
            continue
        for question in school.catchup_questions(token, sid):
            content = question.get("content")
            if isinstance(content, dict):
                names |= filenames_from_student_question_content(content)
    return frozenset(names)


def published_live_image_filenames(
    school: SchoolDB,
    session_id: int,
    class_id: int,
) -> set[str]:
    """Compatibility wrapper for tests and older callers."""
    return set(published_live_image_filenames_readonly(school, session_id, class_id))


def student_allowed_content_addressed_live_images(
    school: SchoolDB,
    session_id: int,
    class_id: int,
) -> set[str]:
    """Compatibility wrapper returning the cached readonly allowlist."""
    return set(build_live_student_image_allowlist(school, session_id, class_id))
