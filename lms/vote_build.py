"""MCK-556: pick vote-worthy answers and build a no-key MC vote.

MCK-551 only stored a votable flag. This module lists submitted Poll and
Show Your Work answers, lets the teacher keep 2 to 6 of them, and places
an unpublished multiple-choice question on the same page. Student-facing
options are A, B, C with no names and no answer key.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import re
import uuid
from datetime import datetime
from typing import Any
from urllib.parse import urlparse

try:
    from votable import accepts_votable
except ImportError:
    from lms.votable import accepts_votable

VOTE_MIN = 2
VOTE_MAX = 6
BONUS_DEFAULT = 0.25
BONUS_STEP = 0.05
BONUS_MIN = 0.0
BONUS_MAX = 1.0
TEACHER_VOTE_FIELDS = (
    "vote_bonus",
    "win_bonus",
    "vote_source",
    "vote_option_sources",
    "votable",
)

_DATA_URL = re.compile(
    r"^data:image/(png|jpeg|jpg|gif|webp);base64,([A-Za-z0-9+/=\s]+)$",
    re.IGNORECASE,
)


def parse_bonus(raw: Any, *, default: float = BONUS_DEFAULT) -> float:
    """Read one bonus value, snap it to 0.05, and keep it in 0..1.

    Args:
        raw: Posted number or blank.
        default: Used when the field is omitted or empty.

    Returns:
        A value in 0..1 on the 0.05 grid.

    Raises:
        ValueError: The value is not a number or is outside 0..1.
    """
    if raw in (None, ""):
        return float(default)
    try:
        value = float(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError("bonus must be a number from 0 to 1") from exc
    if value < BONUS_MIN or value > BONUS_MAX:
        raise ValueError("bonus must be a number from 0 to 1")
    snapped = round(value / BONUS_STEP) * BONUS_STEP
    return round(min(BONUS_MAX, max(BONUS_MIN, snapped)), 2)


def parse_bonuses(body: dict[str, Any]) -> dict[str, float] | None:
    """Read ``vote_bonus`` and ``win_bonus`` when either key is present.

    Args:
        body: Editor or route JSON.

    Returns:
        Both values, using 0.25 for a missing counterpart, or ``None``
        when neither key was posted.
    """
    has_vote = "vote_bonus" in body or "voteBonus" in body
    has_win = "win_bonus" in body or "winBonus" in body
    if not has_vote and not has_win:
        return None
    return {
        "vote_bonus": parse_bonus(body.get("vote_bonus", body.get("voteBonus"))),
        "win_bonus": parse_bonus(body.get("win_bonus", body.get("winBonus"))),
    }


def stored_bonuses(payload: Any) -> dict[str, float]:
    """Return stored bonuses, defaulting each missing value to 0.25.

    Args:
        payload: Question payload or item JSON.
    """
    data = payload if isinstance(payload, dict) else {}
    return {
        "vote_bonus": parse_bonus(data.get("vote_bonus"), default=BONUS_DEFAULT),
        "win_bonus": parse_bonus(data.get("win_bonus"), default=BONUS_DEFAULT),
    }


def bonuses_changed(payload: Any, bonuses: dict[str, float] | None) -> bool:
    """True when posted bonuses differ from what is already stored.

    Args:
        payload: Current question payload.
        bonuses: Parsed extras from the editor, or ``None`` if omitted.
    """
    if bonuses is None:
        return False
    current = stored_bonuses(payload)
    return (
        current["vote_bonus"] != bonuses["vote_bonus"]
        or current["win_bonus"] != bonuses["win_bonus"]
    )


def normalize_poll_text(raw: Any) -> str:
    """Collapse inner space and trim. Comparison is case-insensitive later."""
    return " ".join(str(raw or "").split()).strip()


def poll_answer_text(answer: Any) -> str:
    """Pull the typed poll text out of a live response body."""
    if not isinstance(answer, dict):
        return normalize_poll_text(answer)
    for key in ("text", "value", "share", "choice", "answer"):
        if key in answer and answer.get(key) not in (None, ""):
            return normalize_poll_text(answer.get(key))
    return ""


def _option_id(prefix: str, token: str) -> str:
    """Stable short id for one picker card."""
    digest = hashlib.sha1(token.encode("utf-8")).hexdigest()[:12]
    return f"{prefix}:{digest}"


def merge_poll_answers(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Group identical poll answers, keeping first-seen spelling.

    Args:
        rows: Roster-like dicts with ``answer``, ``name``, and ``student_id``.

    Returns:
        One option per distinct answer, with ``count`` and teacher names.
    """
    groups: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    for row in rows:
        text = normalize_poll_text(row.get("answer") or row.get("text") or "")
        if not text:
            continue
        key = text.casefold()
        if key not in groups:
            groups[key] = {
                "id": _option_id("poll", key),
                "kind": "poll",
                "text": text,
                "count": 0,
                "names": [],
                "student_ids": [],
            }
            order.append(key)
        group = groups[key]
        group["count"] += 1
        name = str(row.get("name") or "").strip()
        if name and name not in group["names"]:
            group["names"].append(name)
        sid = row.get("student_id")
        if sid not in (None, ""):
            try:
                student_id = int(sid)
            except (TypeError, ValueError):
                student_id = None
            if student_id is not None and student_id not in group["student_ids"]:
                group["student_ids"].append(student_id)
    return [groups[key] for key in order]


def _item_payload(item: dict[str, Any]) -> dict[str, Any]:
    """Lifecycle row or nested ``item`` payload."""
    nested = item.get("item") if isinstance(item.get("item"), dict) else None
    if nested:
        return nested
    return item


def _is_votable_source(payload: dict[str, Any]) -> bool:
    """True for a votable Poll or Show Your Work item."""
    if not payload.get("votable"):
        return False
    kind = str(payload.get("type") or payload.get("kind") or "").strip().lower()
    return accepts_votable(kind, payload.get("answer_with"))


def _is_show_your_work(payload: dict[str, Any]) -> bool:
    """True when students answer on a board."""
    kind = str(payload.get("type") or "").strip().lower()
    if kind in {"show_your_work", "whiteboard"}:
        return True
    mode = str(payload.get("answer_with") or "text").strip().lower()
    return mode in {"board", "both"}


def _stamp() -> str:
    """Local ISO timestamp without microseconds."""
    return datetime.now().replace(microsecond=0).isoformat()


def _session_for_class(school: Any, class_id: int) -> dict[str, Any]:
    """Active live session for this class, or raise."""
    session = school.get_active_live_session_for_class(int(class_id))
    if session is None:
        raise KeyError("no active live class")
    return session


def _live_item(school: Any, session_id: int, live_item_id: int) -> dict[str, Any]:
    """Load one lifecycle row in this session."""
    item = school.get_live_session_item(
        int(session_id), int(live_item_id), sync="skip"
    )
    if int(item.get("live_session_id") or 0) != int(session_id):
        raise KeyError(f"live item {live_item_id}")
    return item


def _prompt_id(item: dict[str, Any]) -> int | None:
    """Published prompt id when the item has one."""
    raw = item.get("prompt_id")
    if raw in (None, ""):
        raw = (_item_payload(item)).get("prompt_id")
    if raw in (None, ""):
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def _find_prompt_id(school: Any, session_id: int, item: dict[str, Any]) -> int | None:
    """Resolve the live prompt for this lifecycle row."""
    found = _prompt_id(item)
    if found:
        return found
    token = str(
        item.get("item_id")
        or _item_payload(item).get("item_id")
        or _item_payload(item).get("id")
        or ""
    ).strip()
    placement = str(
        item.get("placement_key") or _item_payload(item).get("placement_key") or ""
    ).strip()
    for prompt in school._list_live_session_prompts(int(session_id)):
        payload = prompt.get("payload") if isinstance(prompt.get("payload"), dict) else {}
        if placement and str(payload.get("placement_key") or "") == placement:
            return int(prompt["id"])
        if token and str(payload.get("item_id") or payload.get("id") or "") == token:
            return int(prompt["id"])
    return None


def _syw_options(school: Any, session_id: int, prompt_id: int) -> list[dict[str, Any]]:
    """One picker card per submitted board."""
    dash = school.question_dashboard(int(session_id), int(prompt_id))
    options: list[dict[str, Any]] = []
    for tile in dash.get("tiles") or []:
        # Submitted, or teacher ink after a submit. Drafts stay out.
        if str(tile.get("status") or "") not in {"Submitted", "Teacher wrote"}:
            continue
        key = str(tile.get("board_key") or "").strip()
        if not key:
            continue
        names = [str(tile.get("name") or "").strip()]
        names.extend(str(name).strip() for name in (tile.get("member_names") or []))
        names = [name for name in names if name]
        seen: list[str] = []
        for name in names:
            if name not in seen:
                seen.append(name)
        student_ids: list[int] = []
        for raw in tile.get("student_ids") or []:
            try:
                student_ids.append(int(raw))
            except (TypeError, ValueError):
                continue
        options.append(
            {
                "id": f"board:{key}",
                "kind": "board",
                "text": "",
                "count": 1,
                "names": seen,
                "student_ids": student_ids,
                "board_key": key,
                "run_key": str(tile.get("run_key") or ""),
            }
        )
    return options


def list_vote_options(
    school: Any, class_id: int, live_item_id: int
) -> dict[str, Any]:
    """Teacher picker payload for one votable source question.

    Args:
        school: School database.
        class_id: Game-show class id.
        live_item_id: ``live_session_items.id``.

    Returns:
        Stem, kind, bonuses, and option cards (names included).

    Raises:
        KeyError: Missing session or item.
        ValueError: The item is not a votable Poll or Show Your Work.
    """
    session = _session_for_class(school, int(class_id))
    if int(session.get("class_id") or 0) != int(class_id):
        raise KeyError(f"live item {live_item_id}")
    session_id = int(session["id"])
    item = _live_item(school, session_id, int(live_item_id))
    payload = _item_payload(item)
    if not _is_votable_source(payload):
        raise ValueError("Only a votable Poll or Show Your Work can start a vote.")
    kind = "board" if _is_show_your_work(payload) else "poll"
    stem = str(payload.get("text") or payload.get("prompt") or payload.get("title") or "").strip()
    prompt_id = _find_prompt_id(school, session_id, item)
    if kind == "board":
        if prompt_id is None:
            options: list[dict[str, Any]] = []
        else:
            options = _syw_options(school, session_id, prompt_id)
    else:
        options = []
        if prompt_id is not None:
            roster = school.live_prompt_response_roster(session_id, prompt_id)
            options = merge_poll_answers(roster)
    bonuses = stored_bonuses(payload)
    return {
        "ok": True,
        "kind": kind,
        "stem": stem,
        "live_item_id": int(live_item_id),
        "prompt_id": prompt_id,
        "vote_bonus": bonuses["vote_bonus"],
        "win_bonus": bonuses["win_bonus"],
        "options": options,
    }


def kept_options(
    options: list[dict[str, Any]], kept_ids: list[Any]
) -> list[dict[str, Any]]:
    """Return the kept cards in picker order, or raise if the set is invalid.

    Args:
        options: Cards from :func:`list_vote_options`.
        kept_ids: Ids the teacher left checked.

    Raises:
        ValueError: Wrong count, or an id that is not in ``options``.
    """
    wanted = [str(token) for token in kept_ids if str(token or "").strip()]
    if len(set(wanted)) != len(wanted):
        raise ValueError("each kept answer can only be used once")
    by_id = {str(row["id"]): row for row in options}
    missing = [token for token in wanted if token not in by_id]
    if missing:
        raise ValueError("kept answers must come from this question")
    count = len(wanted)
    if count < VOTE_MIN:
        raise ValueError("Keep at least 2 answers.")
    if count > VOTE_MAX:
        raise ValueError("Pick 6 answers or fewer.")
    return [by_id[token] for token in wanted]


def _decode_data_image(raw: str) -> tuple[bytes, str]:
    """Decode a data-URL or reject it.

    Args:
        raw: ``data:image/png;base64,...`` string.

    Returns:
        Image bytes and a filename extension including the dot.

    Raises:
        ValueError: The payload is not a supported image data URL.
    """
    match = _DATA_URL.match(str(raw or "").strip())
    if not match:
        raise ValueError("board snapshot must be a png, jpg, gif, or webp")
    ext = ".jpg" if match.group(1).lower() in {"jpeg", "jpg"} else f".{match.group(1).lower()}"
    try:
        blob = base64.b64decode(re.sub(r"\s+", "", match.group(2)), validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError("board snapshot must be a png, jpg, gif, or webp") from exc
    if not blob:
        raise ValueError("board snapshot must be a png, jpg, gif, or webp")
    return blob, ext


def _public_image_url(raw: Any, class_id: int) -> str:
    """Allow a same-app live question image URL only."""
    text = str(raw or "").strip()
    if not text:
        return ""
    if text.startswith("data:"):
        return ""
    parsed = urlparse(text)
    if parsed.scheme or parsed.netloc:
        path = parsed.path
    else:
        path = text
    allowed = f"/live-question-images/{int(class_id)}/"
    if not path.startswith(allowed) and not path.startswith("/curriculum-bank-images/"):
        raise ValueError("board image must be a stored live question image")
    return path


def store_option_images(
    school: Any,
    class_id: int,
    images: dict[str, Any] | None,
) -> dict[str, str]:
    """Store posted snapshots and return public URLs keyed by option id.

    Args:
        school: School database.
        class_id: Game-show class id.
        images: Option id to a data URL or an already-stored path.
    """
    out: dict[str, str] = {}
    for raw_id, raw in (images or {}).items():
        token = str(raw_id or "").strip()
        if not token:
            continue
        text = str(raw or "").strip()
        if text.startswith("data:"):
            blob, ext = _decode_data_image(text)
            stored = school.store_live_question_image(
                int(class_id), blob, filename=f"vote{ext}"
            )
            out[token] = str(stored.get("image_url") or "")
        else:
            out[token] = _public_image_url(text, int(class_id))
    return out


def student_vote_payload(item: dict[str, Any]) -> dict[str, Any]:
    """Drop teacher-only vote fields, names, and any answer key."""
    cleaned = dict(item)
    for key in TEACHER_VOTE_FIELDS:
        cleaned.pop(key, None)
    cleaned.pop("key", None)
    cleaned.pop("correct_answer", None)
    cleaned.pop("correct_index", None)
    cleaned.pop("correct", None)
    cleaned.pop("correct_ids", None)
    return cleaned


def _placement_coords(school: Any, class_id: int, item: dict[str, Any]) -> dict[str, Any]:
    """Module, slot, page, and stage of the source card."""
    payload = _item_payload(item)
    placement_key = str(item.get("placement_key") or payload.get("placement_key") or "")
    module = str(item.get("module") or payload.get("module") or "").strip().upper()
    slot = str(item.get("slot") or payload.get("slot") or "").strip().upper()
    page = int(item.get("page_number") or payload.get("page_number") or 1)
    stage = str(item.get("stage") or payload.get("stage") or "round")
    if placement_key:
        with school._lock:
            row = school.conn.execute(
                """
                SELECT module, slot, page_number, stage
                FROM class_live_playlist_placements
                WHERE class_id = ? AND placement_key = ?
                """,
                (int(class_id), placement_key),
            ).fetchone()
        if row is not None:
            module = str(row["module"] or module).upper()
            slot = str(row["slot"] or slot).upper()
            page = int(row["page_number"] or page)
            stage = str(row["stage"] or stage)
    return {
        "module": module or "M1",
        "slot": slot or "C1",
        "page": page,
        "stage": stage or "round",
    }


def add_vote_mc(
    school: Any,
    *,
    class_id: int,
    source_item: dict[str, Any],
    stem: str,
    options: list[dict[str, Any]],
    image_urls: list[str],
    bonuses: dict[str, float],
    source_live_item_id: int,
) -> dict[str, Any]:
    """Insert an unpublished no-key MC onto the source question's page."""
    coords = _placement_coords(school, int(class_id), source_item)
    module_key = coords["module"]
    slot_key = coords["slot"]
    page = int(coords["page"])
    stage_key = str(coords["stage"])
    labels = []
    sources = []
    for index, row in enumerate(options):
        label = str(row.get("text") or "").strip()
        if not label and index < len(image_urls) and image_urls[index]:
            label = ""
        labels.append(label)
        sources.append(
            {
                "option_id": str(row.get("id") or ""),
                "student_ids": list(row.get("student_ids") or []),
                "board_key": str(row.get("board_key") or ""),
                "count": int(row.get("count") or 1),
            }
        )
    item_payload: dict[str, Any] = {
        "type": "mc",
        "kind": "mc",
        "text": stem,
        "prompt": stem,
        "options": labels,
        "choices": labels,
        "options_image_urls": list(image_urls),
        "show_live_results": True,
        "live_show_results": True,
        "live_points": 1,
        "vote_bonus": bonuses["vote_bonus"],
        "win_bonus": bonuses["win_bonus"],
        "vote_source": {
            "live_item_id": int(source_live_item_id),
            "placement_key": str(
                source_item.get("placement_key")
                or _item_payload(source_item).get("placement_key")
                or ""
            ),
        },
        "vote_option_sources": sources,
    }
    run_key = school._active_live_run_key_for_class(int(class_id))
    if run_key:
        item_payload["added_live_run_key"] = run_key
    with school._lock:
        existing = school.conn.execute(
            """
            SELECT MAX(sort_order) AS max_order
            FROM class_live_playlist_placements
            WHERE class_id = ? AND module = ? AND slot = ?
              AND stage = ? AND page_number = ?
            """,
            (int(class_id), module_key, slot_key, stage_key, page),
        ).fetchone()
        sort_order = int(existing["max_order"] or 0) + 1 if existing else 1
        item_id = f"staff-q-{uuid.uuid4().hex}"
        placement_key = f"class:{int(class_id)}:staff:{uuid.uuid4().hex}"
        item_payload["id"] = item_id
        item_payload["item_id"] = item_id
        item_payload["order"] = sort_order
        item_payload["placement_key"] = placement_key
        cur = school.conn.execute(
            """
            INSERT INTO class_live_playlist_placements (
                class_id, module, slot, page_number, stage, sort_order,
                placement_key, item_id, item_json, source_question_id,
                created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                int(class_id),
                module_key,
                slot_key,
                page,
                stage_key,
                sort_order,
                placement_key,
                item_id,
                json.dumps(item_payload),
                None,
                _stamp(),
            ),
        )
        school.conn.commit()
        placement_id = int(cur.lastrowid)
        saved = school.conn.execute(
            "SELECT * FROM class_live_playlist_placements WHERE id = ?",
            (placement_id,),
        ).fetchone()
    school.refresh_live_metadata_cache(int(class_id), module_key, slot_key)
    active = school.get_active_live_session_for_class(int(class_id))
    if active is not None:
        teacher = school.live_session_teacher_state_payload(int(active["id"]))
        live_module = str(teacher.get("live_module") or "M1").upper()
        live_slot = str(teacher.get("live_slot") or "C1").upper()
        if live_module == module_key and live_slot == slot_key:
            school.ensure_live_session_items(int(active["id"]))
    placement = dict(saved) if saved else {}
    try:
        parsed_item = json.loads(placement.get("item_json") or "{}")
    except json.JSONDecodeError:
        parsed_item = {}
    placement["item"] = parsed_item if isinstance(parsed_item, dict) else {}
    placement.pop("item_json", None)
    return placement


def build_vote_question(
    school: Any,
    class_id: int,
    live_item_id: int,
    kept_ids: list[Any],
    images: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Create the unpublished MC vote from the kept picker cards.

    Args:
        school: School database.
        class_id: Game-show class id.
        live_item_id: Source lifecycle id.
        kept_ids: Option ids the teacher kept, in display order.
        images: Optional snapshots or stored URLs, keyed by option id.

    Returns:
        Playlist placement for the new MC.

    Raises:
        ValueError: Bad source, or an illegal kept set.
        KeyError: Missing session or item.
    """
    listing = list_vote_options(school, int(class_id), int(live_item_id))
    kept = kept_options(listing["options"], kept_ids)
    stored = store_option_images(school, int(class_id), images)
    image_urls = [stored.get(str(row["id"]), "") for row in kept]
    if listing["kind"] == "board" and not any(image_urls):
        # A board vote still needs pictures. Tests can pass images; a
        # missing set is refused so students never get a blank choice.
        raise ValueError("Show Your Work votes need a picture for each kept board.")
    session = _session_for_class(school, int(class_id))
    item = _live_item(school, int(session["id"]), int(live_item_id))
    source_stem = listing.get("stem") or "the answers"
    stem = f"Vote: {source_stem}"
    bonuses = {
        "vote_bonus": listing["vote_bonus"],
        "win_bonus": listing["win_bonus"],
    }
    return add_vote_mc(
        school,
        class_id=int(class_id),
        source_item=item,
        stem=stem,
        options=kept,
        image_urls=image_urls,
        bonuses=bonuses,
        source_live_item_id=int(live_item_id),
    )


