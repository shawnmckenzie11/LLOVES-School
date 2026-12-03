"""MCK-556: pick vote-worthy answers and build a no-key MC vote.

MCK-551 only stored a votable flag. This module lists submitted Poll and
Show Your Work answers, lets the teacher keep two or more of them, and places
an unpublished multiple-choice question on the same page. Student-facing
options are A, B, C with no names and no answer key.
"""

from __future__ import annotations

import base64
import logging
import math
import binascii
import hashlib
import json
import re
import string
import uuid
from datetime import datetime
from typing import Any
from urllib.parse import urlparse

try:
    from votable import accepts_votable
except ImportError:
    from lms.votable import accepts_votable

VOTE_MIN = 2
BONUS_DEFAULT = 0.25
BONUS_STEP = 0.05
BONUS_MIN = 0.0
BONUS_MAX = 3.0
TEACHER_VOTE_FIELDS = (
    "vote_bonus",
    "win_bonus",
    "vote_source",
    "vote_option_sources",
    "votable",
    "participation_grade",
)
VOTE_BONUS_SOURCE = "vote_bonus"
WIN_BONUS_SOURCE = "win_bonus"
VOTE_BONUS_KEY_SUFFIX = "~vote_bonus"
WIN_BONUS_KEY_SUFFIX = "~win_bonus"
PARTICIPATION_GRADE_KEY = "participation_grade"
_CHOICE_ALPHA = string.ascii_uppercase

_logger = logging.getLogger(__name__)

_DATA_URL = re.compile(
    r"^data:image/(png|jpeg|jpg|gif|webp);base64,([A-Za-z0-9+/=\s]+)$",
    re.IGNORECASE,
)


def parse_bonus(raw: Any, *, default: float = BONUS_DEFAULT) -> float:
    """Read one bonus value, snap it to 0.05, and clamp it to 0..BONUS_MAX.

    Args:
        raw: Posted number or blank.
        default: Used when the field is omitted or empty.

    Returns:
        A value in 0..BONUS_MAX on the 0.05 grid.

    Raises:
        ValueError: The value is not a number or is below zero.
    """
    if raw in (None, ""):
        return float(default)
    try:
        value = float(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"bonus must be a number from 0 to {BONUS_MAX:g}") from exc
    except OverflowError:
        _logger.warning(
            "vote bonus overflow (max %s); clamping",
            BONUS_MAX,
        )
        value = BONUS_MAX
    if not math.isfinite(value):
        if math.isnan(value):
            raise ValueError(f"bonus must be a number from 0 to {BONUS_MAX:g}")
        _logger.warning(
            "vote bonus non-finite (max %s); clamping",
            BONUS_MAX,
        )
        value = BONUS_MAX if value > 0 else BONUS_MIN
    if value < BONUS_MIN:
        raise ValueError(f"bonus must be a number from 0 to {BONUS_MAX:g}")
    if value > BONUS_MAX:
        _logger.warning(
            "vote bonus above cap (max %s); clamping",
            BONUS_MAX,
        )
    snapped = round(value / BONUS_STEP) * BONUS_STEP
    return round(min(BONUS_MAX, max(BONUS_MIN, snapped)), 2)


def _stored_bonus_value(raw: Any, *, label: str, default: float = BONUS_DEFAULT) -> float:
    """Read one stored bonus, clamping out-of-range values without raising."""
    if raw in (None, ""):
        return float(default)
    try:
        numeric = float(raw)
    except (TypeError, ValueError, OverflowError):
        _logger.warning(
            "stored %s bonus is not numeric; defaulting to zero",
            label,
        )
        return 0.0
    if not math.isfinite(numeric):
        _logger.warning(
            "stored %s bonus is not finite; defaulting to zero",
            label,
        )
        return 0.0
    if numeric < BONUS_MIN:
        _logger.warning(
            "stored %s bonus below floor; clamping to zero",
            label,
        )
        numeric = BONUS_MIN
    if numeric > BONUS_MAX:
        _logger.warning(
            "stored %s bonus above cap (max %s); clamping",
            label,
            BONUS_MAX,
        )
    snapped = round(numeric / BONUS_STEP) * BONUS_STEP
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
        "vote_bonus": _stored_bonus_value(
            data.get("vote_bonus"), label="vote", default=BONUS_DEFAULT
        ),
        "win_bonus": _stored_bonus_value(
            data.get("win_bonus"), label="win", default=BONUS_DEFAULT
        ),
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
    if kind == "board" and prompt_id is not None:
        options = _attach_board_snapshot_urls(
            school,
            class_id=int(class_id),
            session_id=session_id,
            prompt_id=int(prompt_id),
            options=options,
        )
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


def _attach_board_snapshot_urls(
    school: Any,
    *,
    class_id: int,
    session_id: int,
    prompt_id: int,
    options: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Point each board card at the board's own snapshot, when one exists."""
    try:
        from board_snapshot import ensure_board_snapshot
    except ImportError:
        from lms.board_snapshot import ensure_board_snapshot
    try:
        from question_board import question_board_image_url
    except ImportError:
        from lms.question_board import question_board_image_url

    background = question_board_image_url(school, int(session_id), int(prompt_id))

    for row in options:
        if str(row.get("kind") or "") != "board":
            continue
        try:
            row["image_url"] = ensure_board_snapshot(
                school,
                class_id=int(class_id),
                session_id=int(session_id),
                prompt_id=int(prompt_id),
                run_key=str(row.get("run_key") or ""),
                board_key=str(row.get("board_key") or ""),
                background_image_url=background,
            )
        except ValueError:
            row["image_url"] = ""
    return options


def _board_option_image_urls(
    school: Any,
    *,
    class_id: int,
    session_id: int,
    prompt_id: Any,
    options: list[dict[str, Any]],
) -> list[str]:
    """Resolve each kept board's snapshot URL, or refuse a blank set."""
    try:
        from board_snapshot import ensure_board_snapshot
    except ImportError:
        from lms.board_snapshot import ensure_board_snapshot

    if prompt_id in (None, ""):
        raise ValueError("Show Your Work votes need a picture for each kept board.")
    try:
        from question_board import question_board_image_url
    except ImportError:
        from lms.question_board import question_board_image_url

    background = question_board_image_url(
        school, int(session_id), int(prompt_id)
    )
    urls: list[str] = []
    for row in options:
        url = str(row.get("image_url") or "").strip()
        if not url:
            url = ensure_board_snapshot(
                school,
                class_id=int(class_id),
                session_id=int(session_id),
                prompt_id=int(prompt_id),
                run_key=str(row.get("run_key") or ""),
                board_key=str(row.get("board_key") or ""),
                background_image_url=background,
            )
        if not url or url.startswith("data:"):
            raise ValueError("Show Your Work votes need a picture for each kept board.")
        urls.append(url)
    if not urls or not all(urls):
        raise ValueError("Show Your Work votes need a picture for each kept board.")
    return urls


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
    return [by_id[token] for token in wanted]


def option_letter(index: int) -> str:
    """Return A–Z for indices 0–25, then 1-based digits for larger indices."""
    if 0 <= index < len(_CHOICE_ALPHA):
        return _CHOICE_ALPHA[index]
    if index >= 0:
        return str(index + 1)
    return ""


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
    """Insert an unpublished, ungraded no-key MC onto the source question's page."""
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
    vote_option_letters = [option_letter(index) for index in range(len(labels))]
    item_payload: dict[str, Any] = {
        "type": "mc",
        "kind": "mc",
        "text": stem,
        "prompt": stem,
        "options": labels,
        "choices": labels,
        "vote_option_letters": vote_option_letters,
        "options_image_urls": list(image_urls),
        "show_live_results": True,
        "live_show_results": True,
        PARTICIPATION_GRADE_KEY: False,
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
        images: Ignored. Board votes reference the stored board snapshot
            and never keep posted image data.

    Returns:
        Playlist placement for the new MC.

    Raises:
        ValueError: Bad source, or an illegal kept set.
        KeyError: Missing session or item.
    """
    listing = list_vote_options(school, int(class_id), int(live_item_id))
    kept = kept_options(listing["options"], kept_ids)
    session = _session_for_class(school, int(class_id))
    # Board votes reference the existing board snapshot. Posted data URLs
    # and bytes are ignored so the vote never stores image data.
    if listing["kind"] == "board":
        image_urls = _board_option_image_urls(
            school,
            class_id=int(class_id),
            session_id=int(session["id"]),
            prompt_id=listing.get("prompt_id"),
            options=kept,
        )
    else:
        image_urls = [""] * len(kept)
    if images:
        # Posted snapshots stay off the vote on purpose.
        pass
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


def participation_item_key(item: dict[str, Any]) -> str:
    """Return the ``item:<placement>`` key used for one live playlist row."""
    placement = str(item.get("placement_key") or "").strip()
    if not placement:
        payload = _item_payload(item)
        placement = str(payload.get("placement_key") or "").strip()
    if not placement:
        return ""
    if placement.startswith("item:"):
        return placement
    return f"item:{placement}"


def bonus_question_key(base_key: str, source: str) -> str:
    """Return the participation key for one bonus kind on a vote question."""
    token = str(base_key or "").strip()
    if token and not token.startswith("item:"):
        token = f"item:{token}"
    suffix = (
        VOTE_BONUS_KEY_SUFFIX if source == VOTE_BONUS_SOURCE else WIN_BONUS_KEY_SUFFIX
    )
    return f"{token}{suffix}" if token else ""


def is_vote_mc(payload: Any) -> bool:
    """True when this question is the generated vote multiple choice."""
    if not isinstance(payload, dict):
        return False
    if payload.get(PARTICIPATION_GRADE_KEY) is False:
        return True
    return isinstance(payload.get("vote_source"), dict)


def _choice_letter(
    response: Any,
    options: list[Any] | None = None,
    *,
    letters: list[str] | None = None,
) -> str:
    """Resolve a vote MC choice to a single option letter, or blank."""
    if not isinstance(response, dict):
        return ""
    raw = response.get("choice", response.get("value"))
    token = str(raw or "").strip()
    if not token:
        return ""
    upper = token.upper()
    if len(upper) == 1 and upper.isalpha():
        return upper
    if letters:
        for index, letter in enumerate(letters):
            if str(letter or "").strip().upper() == upper:
                return option_letter(index)
    opts = [str(opt or "").strip() for opt in (options or [])]
    if opts:
        folded = token.casefold()
        for index, opt in enumerate(opts):
            if opt.casefold() == folded:
                return option_letter(index)
    if upper.isdigit():
        try:
            index = int(upper) - 1
        except ValueError:
            index = -1
        if 0 <= index < len(opts) or (letters and 0 <= index < len(letters)):
            return option_letter(index)
    return ""


def normalize_vote_mc_response(
    response: dict[str, Any] | None,
    payload: dict[str, Any],
) -> dict[str, Any]:
    """Store vote multiple-choice answers as option letters, not option text."""
    body = dict(response or {})
    options = list(payload.get("options") or payload.get("choices") or [])
    letters = list(payload.get("vote_option_letters") or [])
    letter = _choice_letter(body, options, letters=letters)
    if letter:
        body["choice"] = letter
    return body


def _option_authors(sources: list[Any], letter: str) -> list[int]:
    """Student ids who authored the original answer for one vote option."""
    token = str(letter or "").strip().upper()
    if not token:
        return []
    index: int | None = None
    if len(token) == 1 and token.isalpha():
        index = ord(token) - ord("A")
    elif token.isdigit():
        try:
            index = int(token) - 1
        except ValueError:
            index = None
    if index is None or index < 0 or index >= len(sources):
        return []
    row = sources[index]
    if not isinstance(row, dict):
        return []
    out: list[int] = []
    seen: set[int] = set()
    for raw in row.get("student_ids") or []:
        try:
            sid = int(raw)
        except (TypeError, ValueError):
            continue
        if sid <= 0 or sid in seen:
            continue
        seen.add(sid)
        out.append(sid)
    return out


def revoke_vote_bonus_on_submit(
    school: Any,
    session_id: int,
    student_id: int,
    item: dict[str, Any],
) -> None:
    """Remove the submit-time voting bonus when a student clears their vote."""
    payload = _item_payload(item)
    if not is_vote_mc(payload):
        return
    base_key = participation_item_key(item)
    if not base_key:
        return
    try:
        class_id, run_key, _module = _session_run_and_module(
            school, int(session_id), item
        )
    except KeyError:
        return
    if not run_key:
        return
    vote_key = bonus_question_key(base_key, VOTE_BONUS_SOURCE)
    with school._lock:
        school.conn.execute(
            """
            DELETE FROM participation_answers
            WHERE class_id = ? AND run_key = ? AND question_key = ?
              AND student_id = ? AND source = ?
            """,
            (class_id, run_key, vote_key, int(student_id), VOTE_BONUS_SOURCE),
        )
        school.conn.commit()


def credit_vote_bonus_on_submit(
    school: Any,
    session_id: int,
    student_id: int,
    item: dict[str, Any],
    *,
    answered_at: str,
) -> None:
    """Write the voting bonus row when a student submits a vote MC (idempotent)."""
    payload = _vote_mc_award_payload(school, int(session_id), item)
    if not is_vote_mc(payload):
        return
    bonuses = stored_bonuses(payload)
    if bonuses["vote_bonus"] <= 0:
        return
    base_key = participation_item_key(item)
    if not base_key:
        return
    try:
        class_id, run_key, module = _session_run_and_module(
            school, int(session_id), item
        )
    except KeyError:
        return
    if not run_key:
        return
    vote_key = bonus_question_key(base_key, VOTE_BONUS_SOURCE)
    when = str(answered_at or "").strip() or _stamp()
    allow_update = _live_session_allows_bonus_update(school, int(session_id))
    with school._lock:
        _upsert_vote_bonus_row(
            school.conn,
            class_id=class_id,
            run_key=run_key,
            module=module,
            vote_key=vote_key,
            student_id=int(student_id),
            when=when,
            points=bonuses["vote_bonus"],
            allow_update=allow_update,
        )
        school.conn.commit()


def _vote_mc_award_payload(
    school: Any, session_id: int, item: dict[str, Any]
) -> dict[str, Any]:
    """Teacher vote payload for awarding bonuses, including option author ids."""
    payload = dict(_item_payload(item))
    live_item_id = item.get("id")
    if live_item_id not in (None, ""):
        with school._lock:
            row = school.conn.execute(
                """
                SELECT item_json FROM live_session_items
                WHERE live_session_id = ? AND id = ?
                """,
                (int(session_id), int(live_item_id)),
            ).fetchone()
        if row is not None:
            try:
                stored = json.loads(row["item_json"] or "{}")
            except (TypeError, ValueError, json.JSONDecodeError):
                stored = {}
            if isinstance(stored, dict):
                for key in (
                    "vote_option_sources",
                    "vote_option_letters",
                    "vote_bonus",
                    "win_bonus",
                    "options",
                    "choices",
                ):
                    if key in stored and stored[key] not in (None, "", []):
                        payload[key] = stored[key]
    prompt_id = item.get("prompt_id")
    if prompt_id not in (None, "") and not list(payload.get("vote_option_sources") or []):
        with school._lock:
            row = school.conn.execute(
                "SELECT payload FROM live_session_prompts WHERE id = ?",
                (int(prompt_id),),
            ).fetchone()
        if row is not None:
            try:
                prompt = json.loads(row["payload"] or "{}")
            except (TypeError, ValueError, json.JSONDecodeError):
                prompt = {}
            if isinstance(prompt, dict):
                for key in (
                    "vote_option_sources",
                    "vote_option_letters",
                    "vote_bonus",
                    "win_bonus",
                    "options",
                    "choices",
                ):
                    if key in prompt and prompt[key] not in (None, "", []):
                        payload[key] = prompt[key]
    return payload


def _live_session_allows_bonus_update(school: Any, session_id: int) -> bool:
    """True while the live session is still active (safe to refresh bonus rows)."""
    session = school.get_live_session(int(session_id))
    if session is None:
        return False
    return str(session.get("status") or "") == "active"


def _upsert_vote_bonus_row(
    conn: Any,
    *,
    class_id: int,
    run_key: str,
    module: str,
    vote_key: str,
    student_id: int,
    when: str,
    points: float,
    allow_update: bool,
) -> None:
    """Write one vote-bonus row.

    While the live session is active, refresh points on conflict. After End,
    keep the first row byte-for-byte (``INSERT OR IGNORE``).
    """
    params = (
        int(class_id),
        run_key,
        module,
        vote_key,
        int(student_id),
        VOTE_BONUS_SOURCE,
        json.dumps({"points": float(points), "kind": VOTE_BONUS_SOURCE}),
        when,
    )
    if allow_update:
        conn.execute(
            """
            INSERT INTO participation_answers (
                class_id, run_key, live_module, question_key,
                student_id, source, answer_json, answered_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(class_id, run_key, question_key, student_id) DO UPDATE SET
                source = excluded.source,
                answer_json = excluded.answer_json,
                answered_at = excluded.answered_at
            """,
            params,
        )
        return
    conn.execute(
        """
        INSERT OR IGNORE INTO participation_answers (
            class_id, run_key, live_module, question_key,
            student_id, source, answer_json, answered_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        params,
    )


def _session_run_and_module(
    school: Any, session_id: int, item: dict[str, Any]
) -> tuple[int, str, str]:
    """Class id, run key, and the vote placement's own module."""
    session = school.get_live_session(int(session_id))
    if session is None:
        raise KeyError(f"live session {session_id}")
    class_id = int(session["class_id"])
    run_key = str(session.get("run_key") or "").strip()
    module = str(
        _placement_coords(school, class_id, item).get("module") or ""
    ).strip().upper()
    return class_id, run_key, module


def award_vote_bonuses(school: Any, session_id: int, item: dict[str, Any]) -> None:
    """Write voting and winning bonus rows for one closed vote MC.

    Each bonus is its own ``participation_answers`` row on a key derived
    from the vote question. Source-question rows are left alone. A second
    close or a later End Class call does not stack points. Winning rows
    follow the current top answers, including ties.

    Args:
        school: Open school database.
        session_id: ``live_class_sessions.id``.
        item: Lifecycle row, including ``item`` payload and ``prompt_id``.
    """
    payload = _vote_mc_award_payload(school, int(session_id), item)
    if not is_vote_mc(payload):
        return
    prompt_id = item.get("prompt_id")
    if prompt_id in (None, ""):
        return
    base_key = participation_item_key(item)
    if not base_key:
        return
    bonuses = stored_bonuses(payload)
    class_id, run_key, module = _session_run_and_module(school, int(session_id), item)
    if not run_key:
        return
    vote_key = bonus_question_key(base_key, VOTE_BONUS_SOURCE)
    win_key = bonus_question_key(base_key, WIN_BONUS_SOURCE)
    sources = list(payload.get("vote_option_sources") or [])
    options = list(payload.get("options") or payload.get("choices") or [])
    vote_letters = list(payload.get("vote_option_letters") or [])
    with school._lock:
        rows = school.conn.execute(
            """
            SELECT student_id, response_json, updated_at
            FROM live_session_responses
            WHERE prompt_id = ? AND student_id IS NOT NULL
            """,
            (int(prompt_id),),
        ).fetchall()
        voters: list[tuple[int, str, str]] = []
        tallies: dict[str, int] = {}
        for row in rows:
            try:
                body = json.loads(row["response_json"] or "{}")
            except (TypeError, ValueError, json.JSONDecodeError):
                body = {}
            letter = _choice_letter(
                body if isinstance(body, dict) else {},
                options,
                letters=vote_letters,
            )
            if not letter:
                continue
            try:
                student_id = int(row["student_id"])
            except (TypeError, ValueError):
                continue
            when = str(row["updated_at"] or "") or _stamp()
            voters.append((student_id, letter, when))
            tallies[letter] = tallies.get(letter, 0) + 1
        winners: list[int] = []
        if tallies:
            top = max(tallies.values())
            seen_winners: set[int] = set()
            for letter, count in tallies.items():
                if count != top:
                    continue
                for author in _option_authors(sources, letter):
                    if author in seen_winners:
                        continue
                    seen_winners.add(author)
                    winners.append(author)
        allow_update = _live_session_allows_bonus_update(school, int(session_id))
        own = not school.conn.in_transaction
        if own:
            school.conn.execute("BEGIN IMMEDIATE")
        try:
            voter_ids = {student_id for student_id, _letter, _when in voters}
            if bonuses["vote_bonus"] > 0 and allow_update:
                if voter_ids:
                    placeholders = ",".join("?" * len(voter_ids))
                    school.conn.execute(
                        f"""
                        DELETE FROM participation_answers
                        WHERE class_id = ? AND run_key = ? AND question_key = ?
                          AND source = ? AND student_id NOT IN ({placeholders})
                        """,
                        (
                            class_id,
                            run_key,
                            vote_key,
                            VOTE_BONUS_SOURCE,
                            *sorted(voter_ids),
                        ),
                    )
                else:
                    school.conn.execute(
                        """
                        DELETE FROM participation_answers
                        WHERE class_id = ? AND run_key = ? AND question_key = ?
                          AND source = ?
                        """,
                        (class_id, run_key, vote_key, VOTE_BONUS_SOURCE),
                    )
            if bonuses["vote_bonus"] > 0:
                for student_id, _letter, when in voters:
                    _upsert_vote_bonus_row(
                        school.conn,
                        class_id=class_id,
                        run_key=run_key,
                        module=module,
                        vote_key=vote_key,
                        student_id=student_id,
                        when=when,
                        points=bonuses["vote_bonus"],
                        allow_update=allow_update,
                    )
            if allow_update:
                school.conn.execute(
                    """
                    DELETE FROM participation_answers
                    WHERE class_id = ? AND run_key = ? AND question_key = ?
                      AND source = ?
                    """,
                    (class_id, run_key, win_key, WIN_BONUS_SOURCE),
                )
            if bonuses["win_bonus"] > 0:
                when = _stamp()
                payload_json = json.dumps(
                    {"points": bonuses["win_bonus"], "kind": WIN_BONUS_SOURCE}
                )
                for student_id in winners:
                    school.conn.execute(
                        """
                        INSERT OR IGNORE INTO participation_answers (
                            class_id, run_key, live_module, question_key,
                            student_id, source, answer_json, answered_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            class_id,
                            run_key,
                            module,
                            win_key,
                            student_id,
                            WIN_BONUS_SOURCE,
                            payload_json,
                            when,
                        ),
                    )
        except BaseException:
            if own and school.conn.in_transaction:
                school.conn.execute("ROLLBACK")
            raise
        if own:
            school.conn.execute("COMMIT")
    recipients: list[int] = []
    if bonuses["vote_bonus"] > 0:
        recipients.extend(student_id for student_id, _letter, _when in voters)
    if bonuses["win_bonus"] > 0:
        recipients.extend(winners)
    _emit_vote_engagement(school, int(session_id), recipients)


def _emit_vote_engagement(school: Any, session_id: int, student_ids: list[int]) -> None:
    """Push an updated engagement card after bonus rows are written."""
    seen: set[int] = set()
    try:
        from board_poll_score import _emit_engagement_self
    except ImportError:
        from lms.board_poll_score import _emit_engagement_self
    for student_id in student_ids:
        if student_id in seen:
            continue
        seen.add(student_id)
        try:
            _emit_engagement_self(school, int(session_id), int(student_id))
        except Exception:
            continue


def award_session_vote_bonuses(school: Any, session_id: int) -> None:
    """Award bonuses for every vote MC in a session (idempotent)."""
    items = school.list_live_session_items(int(session_id))
    for item in items:
        if not isinstance(item, dict):
            continue
        award_vote_bonuses(school, int(session_id), item)


def vote_bonus_adjustment(
    school: Any,
    class_id: int,
    live_module: str,
    student_id: int,
    run_key: str | None = None,
    *,
    counted_runs_only: bool = True,
) -> float:
    """Sum voting and winning bonus points from the bonus rows.

    These add to the participation numerator only. The vote itself is
    ungraded and is not an offered question. The total is read from
    the rows each time, so a later End that awards again does not
    double-count.

    Args:
        school: Open school database.
        class_id: Game-show ``classes.id``.
        live_module: Module label. Empty is allowed when ``run_key`` is set.
        student_id: Roster id.
        run_key: When set, only this live run is included.
        counted_runs_only: When True (module totals), skip test and
            discarded runs. The live card passes False so a bonus
            shows as soon as the row is written, before End records
            the run.
    """
    from participation_exclusion import sql_exclude_non_counted_participation_run

    mod = str(live_module or "").strip().upper()
    run = str(run_key or "").strip()
    if not mod and not run:
        return 0.0
    if counted_runs_only:
        real = sql_exclude_non_counted_participation_run("a.class_id", "a.run_key")
    else:
        real = ""
    clauses = ["a.class_id = ?", "a.student_id = ?", "a.source IN (?, ?)"]
    params: list[Any] = [
        int(class_id),
        int(student_id),
        VOTE_BONUS_SOURCE,
        WIN_BONUS_SOURCE,
    ]
    if mod:
        clauses.append("a.live_module = ?")
        params.append(mod)
    if run:
        clauses.append("a.run_key = ?")
        params.append(run)
    where = " AND ".join(clauses)
    with school._lock:
        row = school.conn.execute(
            f"""
            SELECT COALESCE(SUM(CASE WHEN json_valid(a.answer_json)
                                     THEN json_extract(a.answer_json, '$.points') END), 0) AS n
            FROM participation_answers a
            WHERE {where}
              {real}
            """,
            tuple(params),
        ).fetchone()
    try:
        return float(row["n"] or 0) if row else 0.0
    except (TypeError, ValueError):
        return 0.0


def bonus_question_keys_to_wipe(
    school: Any,
    class_id: int,
    token: str,
    placements: set[str],
    refs: set[str],
) -> set[str]:
    """Bonus keys for a removed vote, or for votes built from a removed source.

    Args:
        school: Open school database.
        class_id: Game-show ``classes.id``.
        token: Playlist item id or placement passed to wipe.
        placements: Placement keys already tied to the removed item.
        refs: Lifecycle ids and other refs collected for the removed item.
    """
    keys: set[str] = set()

    def add_for(placement: str) -> None:
        base = participation_item_key({"placement_key": placement})
        if not base:
            return
        keys.add(bonus_question_key(base, VOTE_BONUS_SOURCE))
        keys.add(bonus_question_key(base, WIN_BONUS_SOURCE))

    add_for(str(token or ""))
    for placement in placements:
        add_for(placement)

    needle_placements = {str(p).strip() for p in placements if str(p).strip()}
    bare = str(token or "").strip()
    if bare:
        needle_placements.add(bare)

    needle_refs = {str(r).strip() for r in refs if str(r).strip()}

    def source_matches(payload: dict[str, Any]) -> bool:
        src = payload.get("vote_source")
        if not isinstance(src, dict):
            return False
        src_place = str(src.get("placement_key") or "").strip()
        src_live = str(src.get("live_item_id") or "").strip()
        if src_place and src_place in needle_placements:
            return True
        if src_live and src_live in needle_refs:
            return True
        return False

    with school._lock:
        live_rows = school.conn.execute(
            """
            SELECT i.placement_key, i.item_id, i.id, i.item_json, pr.payload
            FROM live_session_items i
            INNER JOIN live_class_sessions s ON s.id = i.live_session_id
            LEFT JOIN live_session_prompts pr ON pr.id = i.prompt_id
            WHERE s.class_id = ?
            """,
            (int(class_id),),
        ).fetchall()
        place_rows = school.conn.execute(
            """
            SELECT placement_key, item_id, item_json
            FROM class_live_playlist_placements
            WHERE class_id = ?
            """,
            (int(class_id),),
        ).fetchall()
    for row in list(live_rows) + list(place_rows):
        keys_avail = set(row.keys())
        raw = row["item_json"] or ""
        if "payload" in keys_avail and str(row["payload"] or "").strip() not in ("", "{}"):
            raw = row["payload"]
        try:
            payload = json.loads(raw or "{}")
        except (TypeError, ValueError, json.JSONDecodeError):
            payload = {}
        if not isinstance(payload, dict):
            continue
        placement = str(row["placement_key"] or "")
        item_id = str(row["item_id"] or "") if "item_id" in keys_avail else ""
        row_id = str(row["id"] or "") if "id" in keys_avail else ""
        if is_vote_mc(payload) and (
            placement in needle_placements
            or item_id == bare
            or (row_id and row_id in needle_refs)
            or source_matches(payload)
        ):
            add_for(placement)
    keys.discard(VOTE_BONUS_KEY_SUFFIX)
    keys.discard(WIN_BONUS_KEY_SUFFIX)
    keys.discard("item:")
    return keys
