"""MCK-230: shared participation opportunity weights for Lesson Slides decks.

Each counted question type (MC, numeric, text, rank, an individual drawing,
and equivalents) counts as one opportunity when it collected at least one
live-class student response from a real (non–Test Student) student; catch-up
answers never add opportunities. An individual whiteboard poll counts as the
points set when the question was created. A submitted individual drawing
scores 1 with no correctness check, in live class and catch-up alike. Group
team draws stay out of this fraction.
Lesson Slides and Attendance & Participation both import this module so
numerators and denominators stay aligned.
"""

from __future__ import annotations

import json
import re
from datetime import date, datetime
from typing import Any

# Live points logged before this date may exceed deck opportunities (legacy).
LEGACY_PERCENT_CAP_BEFORE = date(2026, 10, 14)

_MC_KINDS = frozenset({"mc", "multiple_choice", "multiple_choice_question"})
_COUNTED_PROMPT_KINDS = frozenset(
    {
        *_MC_KINDS,
        "poll",
        "numeric",
        "number",
        "rank",
        "ranking",
        "text",
        "short_answer",
        "open",
        "team_draw",
    }
)
_COUNTED_JSON_TYPES = frozenset(
    {
        *_MC_KINDS,
        "numeric",
        "number",
        "rank",
        "ranking",
        "text",
        "short_answer",
        "multiple_choice",
        "team_draw",
    }
)
_GROUP_PUBLISH = frozenset({"group_consensus", "group_shared"})
_POLL_SHARE = frozenset({"poll", "share"})
_GROUP_ITEM_MODES = frozenset(
    {"group", "group_shared", "group_consensus", "group_submit"}
)
#: MCK-635: marker on a run's copy of a question (``live_session_items``
#: item_json and the prompt payload End copies) holding the whole points
#: the teacher picked at Publish. Items without it keep the older rules.
POINTS_SET_AT_PUBLISH_KEY = "points_set_at_publish"
#: Whole points the Publish picker offers (the Formative range, MCK-618).
PUBLISH_POINTS_MIN = 1
PUBLISH_POINTS_MAX = 5


def _parse_item_json(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError, json.JSONDecodeError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def item_is_multiple_choice(prompt_kind: str, item_json: Any = None) -> bool:
    """True when the live item should count as one MC participation opportunity."""
    kind = str(prompt_kind or "").strip().lower()
    if kind in _MC_KINDS:
        return True
    payload = _parse_item_json(item_json)
    qtype = str(payload.get("type") or payload.get("question_type") or "").strip().lower()
    if qtype in _MC_KINDS or qtype == "multiple_choice":
        return True
    return False


def _payload_modes(payload: dict[str, Any]) -> set[str]:
    """Publish and response tokens stored on one item.

    Args:
        payload: Question JSON.
    """
    modes: set[str] = set()
    for key in ("publish_mode", "response_mode", "live_response_mode"):
        token = str(payload.get(key) or "").strip().lower()
        if token:
            modes.add(token)
    return modes


def _is_poll_or_share(prompt_kind: str, payload: dict[str, Any]) -> bool:
    """True when the stored kind or the JSON type is a poll or a share.

    Args:
        prompt_kind: ``live_session_prompts.kind``.
        payload: Question JSON.
    """
    tokens = {
        str(prompt_kind or "").strip().lower(),
        str(payload.get("type") or "").strip().lower(),
        str(payload.get("question_type") or "").strip().lower(),
        str(payload.get("kind") or "").strip().lower(),
    }
    return bool(tokens & _POLL_SHARE)


def _group_board(payload: dict[str, Any], publish_mode: str = "") -> bool:
    """True when this board was published to a group, not to one student.

    The item's own mode wins over a caller that aliased every row as
    individual. A poll that is not a board is not a group board.

    Args:
        payload: Question JSON.
        publish_mode: Mode the caller passed, if any.
    """
    answer_with = str(payload.get("answer_with") or "").strip().lower()
    if answer_with not in {"board", "both"}:
        return False
    modes = _payload_modes(payload)
    caller = str(publish_mode or "").strip().lower()
    if caller:
        modes.add(caller)
    return bool(modes & _GROUP_ITEM_MODES)


def item_counts_for_participation(prompt_kind: str, item_json: Any = None) -> bool:
    """True when a deck row counts toward Participation numerators/denominators.

    A poll board is stored with prompt kind ``share`` and JSON type
    ``poll``. Neither token is a counted kind by itself. An individually
    published poll or share with ``answer_with`` of ``board`` or ``both``
    is one opportunity, with no correctness check. A group board is not.
    A non-poll that merely carries ``answer_with`` is not counted for
    that flag.
    """
    payload = _parse_item_json(item_json)
    if payload.get("participation_grade") is False or isinstance(payload.get("vote_source"), dict):
        return False
    answer_with = str(payload.get("answer_with") or "").strip().lower()
    kind = str(prompt_kind or "").strip().lower()
    if answer_with in {"board", "both"} and _is_poll_or_share(kind, payload):
        if _group_board(payload):
            return False
        return True
    if kind in _COUNTED_PROMPT_KINDS:
        return True
    qtype = str(payload.get("type") or payload.get("question_type") or "").strip().lower()
    return qtype in _COUNTED_JSON_TYPES


def published_points(item_json: Any = None) -> int | None:
    """Points the teacher picked at Publish (MCK-635), else None.

    Only the marker counts: no ``points`` or ``points_possible`` fallback.
    A value outside 1–5 (or not a whole number) reads as no marker.

    Args:
        item_json: Question JSON, text, or a mapping.
    """
    raw = _parse_item_json(item_json).get(POINTS_SET_AT_PUBLISH_KEY)
    if isinstance(raw, bool) or not isinstance(raw, int):
        return None
    if raw < PUBLISH_POINTS_MIN or raw > PUBLISH_POINTS_MAX:
        return None
    return raw


def publish_points_apply(prompt_kind: str, item_json: Any = None) -> bool:
    """True when an individual publish of this question takes the points picker.

    MC, Numeric, Ranking, text Poll and an individual Show Your Work board
    do. Formative keeps its own points, vote MCs and team draws stay
    record-only, and anything that does not count for participation is out.

    Args:
        prompt_kind: Lifecycle kind or JSON type.
        item_json: Question JSON.
    """
    payload = _parse_item_json(item_json)
    tokens = {
        str(prompt_kind or "").strip().lower(),
        str(payload.get("type") or "").strip().lower(),
    }
    if "team_draw" in tokens:
        return False
    try:
        from formative_item import is_formative
    except ImportError:
        from lms.formative_item import is_formative
    if is_formative(payload):
        return False
    return item_counts_for_participation(prompt_kind, item_json=payload)


def board_poll_worth(prompt_kind: str, item_json: Any = None) -> int | None:
    """Points an individual whiteboard poll is worth, or None when it is not one.

    Text-only polls return None so they keep a flat 1. A missing points
    value is 1, the number Add New starts from. ``live_points`` set when
    the question was created wins, then ``points`` and ``points_possible``.
    A group board is not an individual poll.

    Args:
        prompt_kind: ``live_session_prompts.kind`` or the JSON type.
        item_json: Question JSON, text, or a mapping.

    Returns:
        A whole-point value, or None.
    """
    payload = _parse_item_json(item_json)
    answer_with = str(payload.get("answer_with") or "").strip().lower()
    if answer_with not in {"board", "both"}:
        return None
    if not _is_poll_or_share(prompt_kind, payload):
        return None
    if _group_board(payload):
        return None
    raw = payload.get("live_points")
    if raw in (None, ""):
        raw = payload.get("points", payload.get("points_possible"))
    if raw in (None, ""):
        return 1
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return 1
    if value <= 0:
        return 0
    return int(value + 0.5)


def item_participation_weight(
    prompt_kind: str,
    *,
    publish_mode: str = "individual",
    item_json: Any = None,
) -> int:
    """Return the points a counted question adds, else 0.

    Text, multiple choice, rank, and numeric questions stay 1. An
    individual whiteboard poll uses the points set when it was created.
    A question published with the MCK-635 marker uses the picked points.
    An individual drawing counts as 1 and is not compared to a key.
    ``group_submit`` (a team drawing) stays 0.
    """
    payload = _parse_item_json(item_json)
    mode = str(publish_mode or "individual").strip().lower()
    if _group_board(payload, mode):
        return 0
    if mode not in {"individual", *_GROUP_PUBLISH}:
        return 0
    if not item_counts_for_participation(prompt_kind, item_json=item_json):
        return 0
    picked = published_points(payload)
    if picked is not None and mode == "individual":
        return picked
    answer_with = str(payload.get("answer_with") or "").strip().lower()
    if answer_with in {"board", "both"} and _is_poll_or_share(prompt_kind, payload):
        if mode != "individual":
            return 0
        worth = board_poll_worth(prompt_kind, payload)
        return 1 if worth is None else worth
    return 1


def participation_question_key(row: dict[str, Any]) -> str:
    """Stable ``participation_items.question_key`` for a deck row."""
    explicit = str(row.get("question_key") or "").strip()
    if explicit:
        return explicit
    placement = str(row.get("placement_key") or "").strip()
    if placement:
        return f"item:{placement}"
    return ""


def item_matches_scope(publish_mode: str, *, include_individual: bool, include_group: bool) -> bool:
    """Whether a deck item counts toward the active Individual/Group filters."""
    mode = str(publish_mode or "individual").strip().lower()
    if mode == "individual":
        return include_individual
    if mode in _GROUP_PUBLISH:
        return include_group
    return False


def count_participation_opportunities(
    items: list[dict[str, Any]],
    *,
    include_individual: bool,
    include_group: bool,
    live_answered_keys: frozenset[str] | None = None,
) -> int:
    """Sum in-scope counted questions that had live student responses.

    When ``live_answered_keys`` is omitted, every in-scope counted item counts
    (unit tests for deck shape only). Teacher denominators must pass the set of
    ``question_key`` values with at least one ``source='live'`` answer from a
    real student on a real run.
    """
    total = 0
    for row in items:
        if not item_matches_scope(
            str(row.get("publish_mode") or "individual"),
            include_individual=include_individual,
            include_group=include_group,
        ):
            continue
        qkey = participation_question_key(row)
        if live_answered_keys is not None:
            if not qkey or qkey not in live_answered_keys:
                continue
        total += item_participation_weight(
            str(row.get("prompt_kind") or ""),
            publish_mode=str(row.get("publish_mode") or "individual"),
            item_json=row.get("item_json"),
        )
    return total


def count_student_answered_opportunities(
    deck_items: list[dict[str, Any]],
    answered_keys: set[str] | frozenset[str],
    *,
    include_individual: bool,
    include_group: bool,
    counted_live_keys: frozenset[str] | None = None,
) -> int:
    """Distinct questions a student answered (live or catch-up) that count."""
    allowed = counted_live_keys if counted_live_keys is not None else answered_keys
    total = 0
    seen: set[str] = set()
    deck_by_key = {participation_question_key(row): row for row in deck_items}
    for qkey in answered_keys:
        key = str(qkey or "").strip()
        if not key or key not in allowed or key in seen:
            continue
        row = deck_by_key.get(key)
        if row is None:
            total += 1
            seen.add(key)
            continue
        if not item_matches_scope(
            str(row.get("publish_mode") or "individual"),
            include_individual=include_individual,
            include_group=include_group,
        ):
            continue
        weight = item_participation_weight(
            str(row.get("prompt_kind") or ""),
            publish_mode=str(row.get("publish_mode") or "individual"),
            item_json=row.get("item_json"),
        )
        if weight <= 0:
            continue
        seen.add(key)
        total += weight
    return total


def participation_fraction(score: float, opportunities: int) -> str:
    """Format ``score/opportunities`` or em dash when no opportunities."""
    if opportunities <= 0:
        return "—"
    return f"{_format_score(score)}/{opportunities}"


def participation_percent(
    score: float,
    opportunities: int,
    *,
    session_ended_at: str | None = None,
) -> int | None:
    """Percent for display; legacy sessions cap at 100% when score exceeds opportunities."""
    if opportunities <= 0:
        return None
    raw = 100.0 * float(score) / float(opportunities)
    if _legacy_cap_applies(session_ended_at) and raw > 100.0:
        raw = 100.0
    return int(round(raw))


def format_participation_cell(
    score: float,
    opportunities: int,
    mode: str,
    *,
    session_ended_at: str | None = None,
) -> str:
    """Render one cell as points, fraction, or percent."""
    token = str(mode or "points").strip().lower()
    if token == "fraction":
        return participation_fraction(score, opportunities)
    if token in {"percent", "pct", "%"}:
        pct = participation_percent(score, opportunities, session_ended_at=session_ended_at)
        if pct is None:
            return participation_fraction(score, opportunities)
        return f"{pct}%"
    return _format_score(score)


def module_number(live_module: str) -> int:
    """Parse ``M3`` → 3 for labels."""
    text = str(live_module or "").strip().upper()
    digits = re.sub(r"^M", "", text)
    return int(digits) if digits.isdigit() else 0


def module_finish_label(live_module: str) -> str:
    """Frozen column / button label for a completed module."""
    return f"Module {module_number(live_module)} total"


def _format_score(value: float) -> str:
    n = float(value)
    if abs(n - round(n)) < 1e-9:
        return str(int(round(n)))
    return str(round(n * 10) / 10)


def _legacy_cap_applies(ended_at: str | None) -> bool:
    if not ended_at:
        return False
    text = str(ended_at).strip()
    if not text:
        return False
    try:
        when = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return False
    return when.date() < LEGACY_PERCENT_CAP_BEFORE
