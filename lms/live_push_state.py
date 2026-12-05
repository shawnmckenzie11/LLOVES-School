"""MCK-627: postcards that carry the change, so phones skip ``/state``.

Two pushes paint without a reload:

* ``group_state``: one team's shared card after a Take-turns or
  pick-then-agree tap. The tape holds the team view with roster ids
  (``SchoolDB.group_team_view``). Each teammate's stream projects it into
  that teammate's card when the frame is sent, after re-checking the
  ``live_group_members`` row. Nobody else gets it.
* ``results_view`` / ``surface_show``: unchanged bodies, plus
  ``stamp_class`` so a phone that applied them does not rebuild on the
  next poll.

Every push that lets a phone skip a rebuild carries ``{prev, next}`` for
the one stamp part it replaces. A phone swaps the part only when it holds
``prev`` and its stream has been continuous since its last full ``/state``.
The class-wide token's group and self parts never leave the server.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from contextlib import contextmanager
from typing import Any, Iterator

try:
    from live_group_view import VIEW_KEYS, project_group_view, view_student_ids
except ImportError:
    from lms.live_group_view import VIEW_KEYS, project_group_view, view_student_ids

logger = logging.getLogger(__name__)

#: Membership and name lookups are cached per worker this long. A moved
#: student stops getting the old team's card within this window.
MEMBER_TTL_S = 2.0
#: Stored ``group_state`` cap. Bigger views fall back to a refetch.
GROUP_STATE_MAX_BYTES = 2048
_TOKEN = re.compile(r"^[0-9a-f]{16}$")
_PHASES = frozenset({"drafting", "ready", "submitted", "collecting_votes", ""})
_RANK_MODES = frozenset({"turns", "together", ""})
_TEXT_MAX = 80

_cache_lock = threading.Lock()
_member_cache: dict[tuple[int, int, int], tuple[bool, float]] = {}
_names_cache: dict[tuple[int, int, tuple[int, ...]], tuple[Any, float]] = {}


def reset_push_caches() -> None:
    """Forget cached memberships and names (tests, End Class)."""
    with _cache_lock:
        _member_cache.clear()
        _names_cache.clear()


def member_ok(school: Any, item_id: int, team_id: int, student_id: int) -> bool:
    """Whether this exact (item, team, student) membership row exists.

    The pair is matched, not "any team this student is on". A lookup
    failure is a no.

    Args:
        school: SchoolDB.
        item_id: ``live_session_items.id``.
        team_id: Team on that item.
        student_id: Roster id holding the stream.
    """
    key = (int(item_id), int(team_id), int(student_id))
    now = time.monotonic()
    with _cache_lock:
        hit = _member_cache.get(key)
        if hit is not None and now - hit[1] <= MEMBER_TTL_S:
            return hit[0]
    try:
        ok = bool(school.live_group_member_exists(*key))
    except Exception:  # noqa: BLE001 - fail closed
        logger.warning("group_state membership check failed item=%s", key[0])
        return False
    with _cache_lock:
        _member_cache[key] = (ok, now)
    return ok


def _names_for(school: Any, session_id: int, team_id: int, ids: set[int]) -> Any:
    key = (int(session_id), int(team_id), tuple(sorted(ids)))
    now = time.monotonic()
    with _cache_lock:
        hit = _names_cache.get(key)
        if hit is not None and now - hit[1] <= MEMBER_TTL_S:
            return hit[0]
    row = school.get_live_session(int(session_id)) or {}
    names = school.group_view_names(int(row.get("class_id") or 0), ids)
    with _cache_lock:
        if len(_names_cache) > 512:
            _names_cache.clear()
        _names_cache[key] = (names, now)
    return names


def project_frame(
    school: Any, session_id: int, event: dict[str, Any], student_id: int
) -> dict[str, Any] | None:
    """The ``group_state`` frame one teammate receives, or ``None``.

    Args:
        school: SchoolDB.
        session_id: ``live_class_sessions.id``.
        event: Stored ``group_state`` postcard (ids-only view).
        student_id: Roster id holding the stream (membership already checked).
    """
    view = event.get("view")
    if not isinstance(view, dict):
        return None
    try:
        names = _names_for(school, session_id, int(event["team_id"]), view_student_ids(view))
        card = project_group_view(view, int(student_id), names)
    except Exception:  # noqa: BLE001 - a bad view never reaches a phone
        logger.warning("group_state projection failed session=%s", session_id)
        return None
    frame = {
        key: event[key]
        for key in ("type", "item_id", "team_id", "group_rev", "state_seq", "stamp_group")
        if key in event
    }
    frame["card"] = card
    return frame


def _int_list(raw: Any, limit: int = 40) -> list[int] | None:
    if not isinstance(raw, list) or len(raw) > limit:
        return None
    out: list[int] = []
    for value in raw:
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            return None
        out.append(int(value))
    return out


def _token_list(raw: Any, limit: int = 8) -> list[str] | None:
    if not isinstance(raw, list) or len(raw) > limit:
        return None
    out = [str(value)[:_TEXT_MAX] for value in raw]
    return out


def clean_stamp_pair(raw: Any) -> dict[str, str] | None:
    """``{prev, next}`` of 16-hex stamp tokens, else ``None``."""
    if not isinstance(raw, dict):
        return None
    prev = str(raw.get("prev") or "")
    nxt = str(raw.get("next") or "")
    if not (_TOKEN.fullmatch(prev) and _TOKEN.fullmatch(nxt)):
        return None
    return {"prev": prev, "next": nxt}


def clean_group_view(raw: Any) -> dict[str, Any] | None:
    """Coerce one ids-only team view. Any surprise drops the whole view.

    Keys are the allow-list in ``VIEW_KEYS``. Ids are positive ints,
    options are short alias strings, and there is no why text, no answer
    key, no race block and no check score.

    Args:
        raw: View from ``SchoolDB.group_team_view`` (already aliased).
    """
    if not isinstance(raw, dict) or set(raw) - VIEW_KEYS:
        return None
    if str(raw.get("why") or "") or str(raw.get("submitted_why") or ""):
        return None
    check = raw.get("check")
    if check is not None:
        if not isinstance(check, dict) or set(check) - {"available", "used"} or check.get("used"):
            return None
    view: dict[str, Any] = {}
    try:
        view["team_id"] = int(raw["team_id"])
        view["team_name"] = str(raw.get("team_name") or "")[:_TEXT_MAX]
        members = _int_list(raw.get("members") or [])
        if members is None:
            return None
        view["members"] = members
        view["choice"] = str(raw.get("choice") or "")[:_TEXT_MAX]
        view["why"] = ""
        view["submitted_choice"] = str(raw.get("submitted_choice") or "")[:_TEXT_MAX]
        view["submitted_why"] = ""
        phase = str(raw.get("phase") or "")
        if phase not in _PHASES:
            return None
        view["phase"] = phase
        view["submitted"] = bool(raw.get("submitted"))
        last = raw.get("last_submitter")
        view["last_submitter"] = int(last) if last is not None else None
        view["can_submit"] = bool(raw.get("can_submit"))
        if raw.get("flow") is not None:
            if raw.get("flow") != "pick_then_agree":
                return None
            view["flow"] = "pick_then_agree"
            view["pick_step"] = bool(raw.get("pick_step"))
            view["locked"] = bool(raw.get("locked"))
            picks = raw.get("picks") or []
            if not isinstance(picks, list) or len(picks) > 40:
                return None
            view["picks"] = [[int(sid), str(value)[:_TEXT_MAX]] for sid, value in picks]
            match = raw.get("match") or {}
            view["match"] = {
                "matched": int(match.get("matched") or 0),
                "total": int(match.get("total") or 0),
                "ready": bool(match.get("ready")),
                "choice": str(match.get("choice") or "")[:_TEXT_MAX],
            }
            if "waiting" in raw:
                waiting = _int_list(raw.get("waiting") or [])
                if waiting is None:
                    return None
                view["waiting"] = waiting
        if "rank_mode" in raw:
            mode = str(raw.get("rank_mode") or "")
            if mode not in _RANK_MODES:
                return None
            view["rank_mode"] = mode
            order = _token_list(raw.get("order") or [])
            sent = _token_list(raw.get("submitted_order") or [])
            if order is None or sent is None:
                return None
            view["order"] = order
            view["submitted_order"] = sent
            if check is not None:
                view["check"] = {"available": bool(check.get("available")), "used": False}
            if raw.get("full_order"):
                full = raw["full_order"]
                view["full_order"] = {
                    "you": bool(full.get("you")),
                    "slot": int(full.get("slot") or 0),
                    "teams": [
                        {"name": str(t.get("name") or "")[:_TEXT_MAX], "slot": int(t.get("slot") or 0)}
                        for t in (full.get("teams") or [])[:40]
                    ],
                }
            turns = raw.get("turns")
            if turns is not None:
                clean = _clean_turns(turns)
                if clean is None:
                    return None
                view["turns"] = clean
    except (KeyError, TypeError, ValueError):
        return None
    return view


def _clean_turns(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    spots = raw.get("spots") or []
    if not isinstance(spots, list) or len(spots) > 8:
        return None
    nxt = _int_list(raw.get("next") or [])
    recent = _int_list(raw.get("recent") or [])
    can_place = _int_list(raw.get("can_place") or [])
    if nxt is None or recent is None or can_place is None:
        return None
    last = raw.get("last")
    kinds = raw.get("last_kind") or []
    if not isinstance(kinds, list) or len(kinds) > 40:
        return None
    return {
        "spots": [
            {
                "option_id": str(spot["option_id"])[:_TEXT_MAX],
                "label": str(spot.get("label") or "")[:_TEXT_MAX],
                "by": int(spot["by"]),
            }
            for spot in spots
        ],
        "total": int(raw.get("total") or 0),
        "done": bool(raw.get("done")),
        "rev": int(raw.get("rev") or 0),
        "next": nxt,
        "recent": recent,
        "can_place": can_place,
        "last": [int(last[0]), str(last[1])[:8]] if last else None,
        "last_kind": [[int(sid), str(kind)[:8]] for sid, kind in kinds],
        "undo_ok": bool(raw.get("undo_ok")),
    }


def group_state_flow(school: Any, item: dict[str, Any] | None) -> bool:
    """Whether this item's team card can travel as ``group_state``.

    Take turns (no Team challenge) and pick-then-agree multiple choice,
    while the item is open. Every other group flow keeps the refetch.

    Args:
        school: SchoolDB.
        item: Lifecycle row.
    """
    if not isinstance(item, dict) or str(item.get("status") or "") != "active":
        return False
    if str(item.get("response_mode") or "") != "group_submit":
        return False
    if school._question_answer_kind(item) == "rank":
        return school._group_rank_mode(item) == "turns" and not school._rank_race_on(item)
    return bool(school._group_mc_picks_flow(item))


def stamp_parts(school: Any, session_id: int, class_id: int, student_id: int | None) -> Any:
    """PR0 segments for one student (``None``: only ``class_part`` may be used)."""
    return school.live_student_poll_stamp_segments(int(session_id), int(class_id), student_id)


def build_group_state(
    school: Any,
    session_id: int,
    class_id: int,
    item_id: int,
    team_id: int,
    student_id: int,
    prev_group: str,
) -> tuple[dict[str, Any] | None, Any]:
    """Read the team view between two equal stamp reads.

    The stamp is read, then the view, then the stamp again. If anything
    moved in between, there is no push (the phones refetch) because the
    view might not match the stamp part it would claim.

    Args:
        school: SchoolDB.
        session_id: ``live_class_sessions.id``.
        class_id: Game-show class id.
        item_id: Lifecycle id the tap wrote.
        team_id: Tapper's team.
        student_id: Tapper (its group part is the team's group part).
        prev_group: Tapper's group part before the write.

    Returns:
        ``(postcard or None, tapper's segments after the write)``.
    """
    try:
        item = school.get_live_session_item(int(session_id), int(item_id), sync="skip")
    except (KeyError, ValueError):
        item = None
    after = stamp_parts(school, session_id, class_id, student_id)
    if not group_state_flow(school, item):
        return None, after
    viewers = school.live_group_member_ids(int(item_id), int(team_id))
    view = school.group_team_view(item, int(team_id), viewers=viewers, class_id=int(class_id))
    if school._question_answer_kind(item) == "rank":
        view = school._alias_for_student(item, view)
    again = stamp_parts(school, session_id, class_id, student_id)
    if again != after:
        return None, again
    clean = clean_group_view(view)
    if clean is None:
        return None, after
    event = {
        "type": "group_state",
        "item_id": int(item_id),
        "team_id": int(team_id),
        "state_seq": int(school.live_session_teacher_state_payload(int(session_id)).get("state_seq") or 0),
        "view": clean,
    }
    if prev_group and prev_group != after.group_part:
        event["stamp_group"] = {"prev": prev_group, "next": after.group_part}
    return event, after


_chain_local = threading.local()


@contextmanager
def class_push_chain(school: Any, session_id: int, class_id: int) -> Iterator[None]:
    """Let class-wide postcards emitted inside this block carry ``stamp_class``.

    The class part is read on entry (before the write). ``emit_session_news``
    reads it again when the postcards go out and attaches ``{prev, next}``
    to ``results_view`` / whole-surface ``surface_show`` when every
    postcard in that batch paints in place.

    Args:
        school: SchoolDB.
        session_id: ``live_class_sessions.id``.
        class_id: Game-show class id.
    """
    try:
        prev = stamp_parts(school, session_id, class_id, None).class_part
    except Exception:  # noqa: BLE001 - no chain, phones rebuild as before
        prev = ""
    stack = getattr(_chain_local, "stack", None)
    if stack is None:
        stack = []
        _chain_local.stack = stack
    stack.append((int(session_id), int(class_id), prev))
    try:
        yield
    finally:
        stack.pop()


#: Kinds a phone paints in place without ``/state``.
CHAIN_CLASS_KINDS = frozenset({"results_view", "surface_show"})


def attach_class_chain(school: Any, session_id: int, events: list[dict[str, Any]]) -> None:
    """Add ``stamp_class`` to in-place class postcards inside ``class_push_chain``.

    Nothing is added when a postcard in the batch needs a refetch anyway,
    or when the class part did not move.
    """
    stack = getattr(_chain_local, "stack", None)
    if not stack:
        return
    sid, class_id, prev = stack[-1]
    if sid != int(session_id) or not prev:
        return
    kinds = {str(event.get("type") or "") for event in events}
    if not kinds or not kinds <= CHAIN_CLASS_KINDS | {"flag_work"}:
        return
    # One question's show/hide paints differently from /state on a
    # lifecycle row, so it never chains; those phones rebuild.
    if any(event.get("type") == "surface_show" and event.get("item_id") for event in events):
        return
    try:
        nxt = stamp_parts(school, session_id, class_id, None).class_part
    except Exception:  # noqa: BLE001
        return
    if nxt == prev:
        return
    for event in events:
        if event.get("type") in CHAIN_CLASS_KINDS:
            event["stamp_class"] = {"prev": prev, "next": nxt}
    # A second batch in the same block chains from here.
    stack[-1] = (sid, class_id, nxt)
