"""Lesson Slides staff table: one row per live class (MCK-229)."""

from __future__ import annotations

import json
import re
from typing import Any

from bank_question_types import TYPE_LABELS, bank_question_type
from participation_weight import count_participation_opportunities, item_participation_weight

_GROUP_PUBLISH = frozenset({"group_consensus", "group_shared", "group"})
_GROUP_ENGAGEMENT_MODES = _GROUP_PUBLISH | frozenset({"group_submit", "team_draw"})
_RANK_TYPE_TOKENS = frozenset({"rank", "ranking", "team_rank"})
_MC_TYPE_TOKENS = frozenset({"mc", "poll", "multiple_choice", "multiple_choice_question"})
_DRAW_TYPE_TOKENS = frozenset({"team_draw", "draw"})
# Lesson Slides shows the 1-point rank scale. 2/1 is the no-check maximum.
RANK_WEIGHT_LABEL = "2/1"
RANK_CATCHUP_LABEL = "max 1/1"
MC_WEIGHT_LABEL = "1/1"


def lesson_slide_engagement_kind(question: dict[str, Any]) -> str:
    """Return ``rank``, ``mc``, or ``""`` for one Lesson Slides question.

    ``team_rank`` is a group rank even when an older row left the mode as
    individual. A plain ``group`` mode with a rank or multiple-choice type
    is that group question. An individual rank stays empty so its
    participation weight is unchanged. Team draw is not group MC.

    Args:
        question: One Lesson Slides question dict.
    """
    type_token = str(question.get("type") or question.get("kind") or "").strip().lower()
    if type_token in _DRAW_TYPE_TOKENS:
        return ""
    mode = str(question.get("mode") or "").strip().lower()
    publish = str(question.get("publish_mode") or "").strip().lower()
    response = str(question.get("response_mode") or "").strip().lower()
    groupish = (
        mode == "group"
        or publish in _GROUP_ENGAGEMENT_MODES
        or response in _GROUP_ENGAGEMENT_MODES
    )
    if type_token == "team_rank" or (type_token in _RANK_TYPE_TOKENS and groupish):
        return "rank"
    if type_token in {"numeric", "integer_only"} and groupish:
        return "numeric"
    if type_token in _MC_TYPE_TOKENS and groupish:
        return "mc"
    return ""


def apply_lesson_slide_engagement_labels(
    question: dict[str, Any],
    *,
    kind: str,
    catchup_available: bool,
    catchup_completed: int,
) -> None:
    """Fill weight and catch-up display fields. Does not write storage.

    Group rank weight reads ``2/1``. When that rank was captured, catch-up
    reads ``max 1/1`` and ``catchup_completed`` is how many students saved
    a catch-up completion. Group MC weight reads ``1/1`` and is not a
    catch-up question. Numeric ``weight`` stays 1, the 1-point scale.

    Args:
        question: Lesson Slides question, updated in place.
        kind: ``rank`` or ``mc``.
        catchup_available: True when a group-rank item was captured.
        catchup_completed: Students who saved a catch-up completion.
    """
    token = str(kind or "").strip().lower()
    if token not in {"rank", "mc", "numeric"}:
        return
    question["mode"] = "group"
    question["weight"] = 1
    if token == "rank":
        question["weight_label"] = RANK_WEIGHT_LABEL
        if catchup_available:
            question["in_catchup"] = True
            question["catchup_label"] = RANK_CATCHUP_LABEL
            question["catchup_completed"] = max(int(catchup_completed), 0)
        else:
            question["in_catchup"] = False
            question["catchup_label"] = "no"
            question["catchup_completed"] = 0
        return
    question["weight_label"] = MC_WEIGHT_LABEL
    question["in_catchup"] = False
    question["catchup_label"] = "no"


def _publish_mode_label(publish_mode: str) -> str:
    """Map live publish_mode to individual vs group for filters."""
    pub = str(publish_mode or "individual").strip().lower()
    return "group" if pub in _GROUP_PUBLISH else "individual"


_SLOT_RE = re.compile(r"^C(\d+)$", re.I)
_MODULE_RE = re.compile(r"^M(\d+)$", re.I)

_TYPE_LABELS = {
    **TYPE_LABELS,
    "board": "Board",
    "team_rank": "Team rank",
    "rank": "Rank",
    "whiteboard": "Whiteboard",
}


def _type_label(item: dict[str, Any]) -> str:
    """Human type label for one live question."""
    explicit = str(item.get("type") or item.get("kind") or "").strip().lower()
    if explicit == "team_rank":
        return _TYPE_LABELS["team_rank"]
    try:
        token = bank_question_type(
            item,
            item_type=str(item.get("item_type") or ""),
            payload=item,
        )
    except Exception:  # noqa: BLE001
        token = str(item.get("type") or "open").strip().lower()
    return _TYPE_LABELS.get(token, token.replace("_", " ").title() or "Question")


def _stem(item: dict[str, Any]) -> str:
    """First line of stem text for display."""
    for key in ("text", "prompt", "title", "stem"):
        raw = str(item.get(key) or "").strip()
        if raw:
            return raw
    return str(item.get("id") or item.get("placement_key") or "").strip()


def _bank_question_id(item: dict[str, Any]) -> int | None:
    """Resolve a bank question id from a playlist item when possible."""
    for key in ("question_id", "bank_question_id"):
        try:
            val = int(item.get(key) or 0)
        except (TypeError, ValueError):
            val = 0
        if val > 0:
            return val
    ref = str(item.get("ref") or item.get("item_ref") or item.get("id") or "")
    match = re.search(r"(?:bank|question)[/:](\d+)", ref, re.I)
    if match:
        return int(match.group(1))
    return None


def _summary_counts(questions: list[dict[str, Any]]) -> dict[str, Any]:
    """Aggregate mode/type counts and total weight for the summary strip."""
    by_mode = {"individual": 0, "group": 0}
    by_type: dict[str, int] = {}
    for row in questions:
        mode = str(row.get("mode") or "individual").lower()
        if mode == "group":
            by_mode["group"] += 1
        else:
            by_mode["individual"] += 1
        label = str(row.get("type_label") or row.get("type") or "Question")
        by_type[label] = by_type.get(label, 0) + 1
    return {
        "by_mode": by_mode,
        "by_type": by_type,
        "total_weight": sum(int(q.get("weight") or 0) for q in questions),
        "total_questions": len(questions),
    }


def _question_summary_text(summary: dict[str, Any]) -> str:
    """One-line question summary for the table row."""
    parts = [
        f"{summary['by_mode']['individual']} individual",
        f"{summary['by_mode']['group']} group",
    ]
    mc = summary["by_type"].get("Multiple choice") or summary["by_type"].get("mc") or 0
    if mc:
        parts.append(f"{mc} MC")
    parts.append(f"weight {summary['total_weight']}")
    return " · ".join(parts)


from catchup_landing import catchup_access_view
from lesson_slides_run_policy import display_ended_at_from_latest, effective_run_is_real
from live_class_run import parse_ended_at
from participation_real_students import exclude_participation_answer_student_ids
from set_class import (
    format_slide_day,
    is_open_office_slot,
    next_class_after_last_run,
    open_office_label,
)


def catchup_run_visible_for_staff(
    school: Any, class_id: int, catchup: dict[str, Any] | None
) -> bool:
    """Staff Lesson Slides: only surface catch-up runs that are real and not discarded."""
    if not catchup:
        return False
    if bool(catchup.get("discarded")):
        return False
    run_key = str(catchup.get("run_key") or "").strip()
    if not run_key:
        return False
    return effective_run_is_real(school, int(class_id), run_key)


def _slot_pair(module: Any, slot: Any) -> tuple[str, str]:
    """Upper-case module and slot tokens.

    Args:
        module: Stored module such as ``M1``.
        slot: Stored slot such as ``C2`` or ``O1``.
    """
    return str(module or "").strip().upper(), str(slot or "").strip().upper()


def _teacher_slot(raw: Any) -> tuple[str, str]:
    """Module and slot from a session's teacher-state JSON.

    Blank values stay blank. They are not rewritten to M1 C1.

    Args:
        raw: ``teacher_state_json`` text.
    """
    try:
        teacher = json.loads(raw or "{}")
    except (TypeError, ValueError):
        teacher = {}
    if not isinstance(teacher, dict):
        teacher = {}
    return _slot_pair(teacher.get("live_module"), teacher.get("live_slot"))


def _ended_sort_key(iso: str) -> tuple[int, str]:
    """Order key for an end timestamp. Empty times sort first.

    Args:
        iso: Stored end time.
    """
    text = str(iso or "").strip()
    if not text:
        return (0, "")
    try:
        return (1, parse_ended_at(text).isoformat())
    except (TypeError, ValueError):
        return (1, text)


def _run_kept_for_lesson_slides(is_real: Any, discarded: Any) -> bool:
    """True when a participation row may fill Lesson Slides.

    A real End always stores ``participation_runs`` with ``is_real`` 1.
    A session closed without End (IT force-end, cancel, or closing the
    attendance card) has no such row. A missing run is not a class.
    An explicit test or discarded run is not a real class either.

    Args:
        is_real: ``participation_runs.is_real``, or ``None`` when no run exists.
        discarded: ``participation_runs.discarded``, or ``None``.
    """
    if is_real is None:
        return False
    if discarded is not None and int(discarded or 0):
        return False
    return bool(int(is_real or 0))


def _remember_run(
    found: dict[tuple[str, str], dict[str, Any]],
    module: str,
    slot: str,
    candidate: dict[str, Any],
) -> None:
    """Keep the newer run for one slot.

    Args:
        found: Slot → candidate, updated in place.
        module: Module token.
        slot: Slot token.
        candidate: Run fields. ``session_code`` may be present and is not logged.
    """
    mod, sl = _slot_pair(module, slot)
    if not mod or not sl:
        return
    key = (mod, sl)
    current = found.get(key)
    if current is None:
        found[key] = candidate
        return
    new_key = _ended_sort_key(str(candidate.get("ended_at") or ""))
    old_key = _ended_sort_key(str(current.get("ended_at") or ""))
    if new_key < old_key:
        return
    if new_key == old_key and str(current.get("run_key") or "") != str(candidate.get("run_key") or ""):
        if current.get("session_code") and not candidate.get("session_code"):
            return
    merged = dict(candidate)
    if not str(merged.get("session_code") or "").strip() and current.get("session_code"):
        if str(current.get("run_key") or "") == str(merged.get("run_key") or ""):
            merged["session_code"] = current["session_code"]
    if not merged.get("live_session_id") and current.get("live_session_id"):
        if str(current.get("run_key") or "") == str(merged.get("run_key") or ""):
            merged["live_session_id"] = current["live_session_id"]
    found[key] = merged


def _real_runs_outside_latest(school: Any, class_id: int) -> dict[tuple[str, str], dict[str, Any]]:
    """Ended real runs that may be missing from ``lesson_slides_latest``.

    Quit deletes the session and writes no run, so it is absent. A
    session ended without a real participation run is absent too: IT
    force-end, cancel, and closing the attendance card do not write one.
    Test Ends are stored on their own row and are not rebuilt here, so
    deleting that row stays gone. Live and Open Office real Ends are
    included, including when no question was published, unless the
    teacher dismissed that run. The result is not written back.

    Args:
        school: ``SchoolDB`` instance.
        class_id: Game-show ``classes.id``.
    """
    cid = int(class_id)
    found: dict[tuple[str, str], dict[str, Any]] = {}
    with school._lock:
        sessions = school.conn.execute(
            """
            SELECT s.id AS live_session_id, s.run_key, s.session_code, s.ended_at,
                   s.teacher_state_json, r.is_real, r.discarded
            FROM live_class_sessions s
            JOIN participation_runs r
              ON r.class_id = s.class_id AND r.run_key = s.run_key
            WHERE s.class_id = ? AND s.status = 'ended' AND COALESCE(s.is_test, 0) = 0
              AND TRIM(COALESCE(s.run_key, '')) <> ''
              AND COALESCE(r.is_real, 0) = 1
              AND COALESCE(r.discarded, 0) = 0
            """,
            (cid,),
        ).fetchall()
        items = school.conn.execute(
            """
            SELECT i.run_key, i.live_module, i.live_slot, r.ended_at,
                   s.id AS live_session_id, s.session_code
            FROM participation_items i
            JOIN participation_runs r
              ON r.class_id = i.class_id AND r.run_key = i.run_key
            LEFT JOIN live_class_sessions s
              ON s.class_id = i.class_id AND s.run_key = i.run_key
                 AND COALESCE(s.is_test, 0) = 0
            WHERE i.class_id = ?
              AND COALESCE(r.is_real, 0) = 1
              AND COALESCE(r.discarded, 0) = 0
              AND NOT EXISTS (
                SELECT 1 FROM live_class_sessions t
                WHERE t.class_id = i.class_id AND t.run_key = i.run_key
                  AND COALESCE(t.is_test, 0) = 1
              )
            """,
            (cid,),
        ).fetchall()
        snaps = school.conn.execute(
            """
            SELECT snap.run_key,
                   UPPER(snap.live_module) AS live_module,
                   UPPER(snap.live_slot) AS live_slot,
                   MAX(snap.snapshot_at) AS ended_at,
                   MAX(snap.live_session_id) AS live_session_id
            FROM live_result_snapshots snap
            JOIN participation_runs r
              ON r.class_id = snap.class_id AND r.run_key = snap.run_key
            WHERE snap.class_id = ?
              AND COALESCE(r.is_real, 0) = 1
              AND COALESCE(r.discarded, 0) = 0
              AND NOT EXISTS (
                SELECT 1 FROM live_class_sessions t
                WHERE t.class_id = snap.class_id AND t.run_key = snap.run_key
                  AND COALESCE(t.is_test, 0) = 1
              )
            GROUP BY snap.run_key, UPPER(snap.live_module), UPPER(snap.live_slot)
            """,
            (cid,),
        ).fetchall()
    for row in sessions:
        if not _run_kept_for_lesson_slides(row["is_real"], row["discarded"]):
            continue
        module, slot = _teacher_slot(row["teacher_state_json"])
        run_key = str(row["run_key"] or "").strip()
        if (not module or not slot) and run_key:
            placed = next(
                (
                    item
                    for item in items
                    if str(item["run_key"] or "") == run_key
                    and str(item["live_module"] or "").strip()
                    and str(item["live_slot"] or "").strip()
                ),
                None,
            )
            if placed is not None:
                module, slot = _slot_pair(placed["live_module"], placed["live_slot"])
        sid = int(row["live_session_id"] or 0)
        _remember_run(
            found,
            module,
            slot,
            {
                "run_key": run_key or f"session:{sid}",
                "ended_at": str(row["ended_at"] or ""),
                "live_session_id": sid or None,
                "session_code": str(row["session_code"] or ""),
            },
        )
    for row in items:
        _remember_run(
            found,
            str(row["live_module"] or ""),
            str(row["live_slot"] or ""),
            {
                "run_key": str(row["run_key"] or ""),
                "ended_at": str(row["ended_at"] or ""),
                "live_session_id": row["live_session_id"],
                "session_code": str(row["session_code"] or ""),
            },
        )
    for row in snaps:
        _remember_run(
            found,
            str(row["live_module"] or ""),
            str(row["live_slot"] or ""),
            {
                "run_key": str(row["run_key"] or ""),
                "ended_at": str(row["ended_at"] or ""),
                "live_session_id": row["live_session_id"],
                "session_code": "",
            },
        )
    return found


def _candidate_replaces_latest(candidate: dict[str, Any], latest: dict[str, Any] | None) -> bool:
    """True when an ended run should stand in for a missing or older row.

    The same run keeps the stored row, which already has the question list.

    Args:
        candidate: One entry from ``_real_runs_outside_latest``.
        latest: Stored ``lesson_slides_latest`` row, or ``None``.
    """
    if latest is None:
        return True
    if str(latest.get("run_key") or "") == str(candidate.get("run_key") or ""):
        return False
    return _ended_sort_key(str(candidate.get("ended_at") or "")) > _ended_sort_key(
        display_ended_at_from_latest(latest)
    )


def _latest_from_run(school: Any, class_id: int, run: dict[str, Any], module: str, slot: str) -> dict[str, Any]:
    """Shape one ended run like a ``lesson_slides_latest`` row. Read-only.

    Args:
        school: ``SchoolDB`` instance.
        class_id: Game-show ``classes.id``.
        run: Candidate from ``_real_runs_outside_latest``.
        module: Slot module.
        slot: Slot token.
    """
    run_key = str(run.get("run_key") or "")
    questions = school.lesson_slides_questions_for_session(
        run.get("live_session_id"), int(class_id), run_key
    )
    return {
        "live_module": module,
        "live_slot": slot,
        "run_key": run_key,
        "session_code": str(run.get("session_code") or ""),
        "ended_at": str(run.get("ended_at") or ""),
        "ended_at_inferred": 0,
        "inferred_ended_at": "",
        "presentation_url": "",
        "questions": questions,
        "is_test": 0,
        "live_session_id": run.get("live_session_id"),
    }


def _display_latest_by_slot(
    school: Any, class_id: int, stored: dict[tuple[str, str], dict[str, Any]]
) -> dict[tuple[str, str], dict[str, Any]]:
    """Stored rows plus newer ended runs that never got a stored row.

    A run the teacher deleted from Lesson Slides stays hidden. A later
    End with a different run key still appears. Nothing is written.

    Args:
        school: ``SchoolDB`` instance.
        class_id: Game-show ``classes.id``.
        stored: Real ``lesson_slides_latest`` rows keyed by module and slot.
    """
    dismissed = school.lesson_slides_dismissed_keys(int(class_id))
    display: dict[tuple[str, str], dict[str, Any]] = {}
    for key, row in stored.items():
        token = (key[0], key[1], 0, str(row.get("run_key") or ""))
        if token in dismissed:
            continue
        display[key] = row
    for key, run in _real_runs_outside_latest(school, int(class_id)).items():
        token = (key[0], key[1], 0, str(run.get("run_key") or ""))
        if token in dismissed:
            continue
        if _candidate_replaces_latest(run, display.get(key)):
            display[key] = _latest_from_run(school, int(class_id), run, key[0], key[1])
    return display


def build_lesson_slides_table(school: Any, class_id: int) -> dict[str, Any]:
    """Build the Lesson Slides table payload for one class.

    Args:
        school: ``SchoolDB`` instance.
        class_id: Game-show ``classes.id``.

    Returns:
        ``{ok, rows, course}`` where each row is one live class slot.
    """
    try:
        from live_class_metadata import list_live_lesson_summaries, parse_live_lesson_code
    except ImportError:
        from lms.live_class_metadata import list_live_lesson_summaries, parse_live_lesson_code

    cid = int(class_id)
    cls = school.enrich_class(school.game.get_class(cid))
    offering = school.get_offering(int(cls["offering_id"])) if cls.get("offering_id") else None
    course = str((offering or {}).get("ontario_code") or cls.get("course_code") or "MCF3M").upper()

    def merged_lesson(module: str, slot: str) -> dict | None:
        try:
            return school.live_class_metadata_for_class_lesson(
                cid, module, slot, fresh=True, inherit_authored_seed=False
            )
        except KeyError:
            return None

    lessons = list_live_lesson_summaries(course, metadata_for=merged_lesson)
    decks = {
        (int(d["module_number"]), int(d["live_index"])): d
        for d in school.list_lesson_slide_decks(cid)
    }
    catchup_by_slot = {
        (str(l.get("live_module") or "").upper(), str(l.get("live_slot") or "").upper()): l
        for l in school.list_catchup_links(cid)
    }
    latest_rows = school.list_lesson_slides_latest(cid)
    real_latest = [row for row in latest_rows if not int(row.get("is_test") or 0)]
    test_latest = [row for row in latest_rows if int(row.get("is_test") or 0)]
    dismissed = school.lesson_slides_dismissed_keys(cid)
    test_latest = [
        row
        for row in test_latest
        if (
            str(row.get("live_module") or "").upper(),
            str(row.get("live_slot") or "").upper(),
            1,
            str(row.get("run_key") or ""),
        )
        not in dismissed
    ]
    stored_latest = {
        (str(r["live_module"]).upper(), str(r["live_slot"]).upper()): r
        for r in real_latest
    }
    latest_by_slot = _display_latest_by_slot(school, cid, stored_latest)
    test_ids = exclude_participation_answer_student_ids(cid, school)

    rows: list[dict[str, Any]] = []
    for lesson in lessons:
        module = str(lesson.get("module") or "").upper()
        slot = str(lesson.get("live_class") or "").upper()
        mod_match = _MODULE_RE.match(module)
        slot_match = _SLOT_RE.match(slot)
        deck = decks.get((int(mod_match.group(1)), int(slot_match.group(1)))) if (
            mod_match and slot_match
        ) else None
        latest = latest_by_slot.get((module, slot))
        catchup = catchup_by_slot.get((module, slot))
        run_key = ""
        if latest and str(latest.get("run_key") or "").strip():
            run_key = str(latest["run_key"])
        elif catchup_run_visible_for_staff(school, cid, catchup):
            candidate = str(catchup.get("run_key") or "")
            if (module, slot, 0, candidate) not in dismissed:
                run_key = candidate
        if run_key and (module, slot, 0, run_key) in dismissed:
            run_key = ""
            latest = None
        has_run = bool(run_key)
        questions = school.lesson_slides_question_rows(
            cid,
            module,
            slot,
            latest=latest if has_run else None,
            excluded_student_ids=test_ids,
        )
        summary = _summary_counts(questions)
        deck_url = ""
        if latest and str(latest.get("presentation_url") or "").strip():
            deck_url = str(latest["presentation_url"])
        elif deck and str(deck.get("presentation_url") or "").strip():
            deck_url = str(deck["presentation_url"])
        portal_code = ""
        if catchup and has_run:
            portal_code = str(
                catchup.get("portal_join_code") or catchup.get("token") or ""
            ).strip()
        session_code = (
            str(latest.get("session_code") or "").strip() if latest else ""
        )
        join_code = portal_code or session_code
        last_run_at = display_ended_at_from_latest(latest) if latest else ""
        if not last_run_at and has_run and run_key:
            last_run_at = school.ended_at_for_participation_run(cid, run_key)
        rows.append(
            {
                "module": module,
                "slot": slot,
                "label": f"{module}{slot}",
                "line_label": f"{module} {slot}",
                "office_code": "",
                "not_in_template": False,
                "last_run_at": last_run_at,
                "join_code": join_code if has_run else "",
                "has_run": has_run,
                "question_summary": _question_summary_text(summary) if questions else "—",
                "summary": summary,
                "questions": questions,
                "deck_url": deck_url,
                "catchup_url": "",
                "catchup_enabled": has_run and bool(catchup),
                "run_key": run_key,
                "is_test": False,
                "can_delete": bool(run_key),
                "live_session_id": latest.get("live_session_id") if latest else None,
                **catchup_access_view(school, catchup if has_run else None),
            }
        )
    seen = {(str(row["module"]), str(row["slot"])) for row in rows}
    for (module, slot), latest in latest_by_slot.items():
        if (module, slot) in seen:
            continue
        office = is_open_office_slot(slot)
        questions = school.lesson_slides_question_rows(
            cid,
            module,
            slot,
            latest=latest,
            excluded_student_ids=test_ids,
        )
        summary = _summary_counts(questions)
        run_key = str(latest.get("run_key") or "").strip()
        has_run = bool(run_key)
        last_run_at = display_ended_at_from_latest(latest)
        deck_url = str(latest.get("presentation_url") or "").strip()
        rows.append(
            {
                "module": module,
                "slot": slot,
                "label": f"{module}{slot}",
                "line_label": (
                    f"{open_office_label(module, slot)} · Open office"
                    if office
                    else f"{module} {slot}"
                ),
                "office_code": open_office_label(module, slot) if office else "",
                "not_in_template": True,
                "last_run_at": last_run_at,
                "join_code": str(latest.get("session_code") or "").strip() if has_run else "",
                "has_run": has_run,
                "question_summary": _question_summary_text(summary) if questions else "—",
                "summary": summary,
                "questions": questions,
                "deck_url": deck_url,
                "catchup_url": "",
                "catchup_enabled": False,
                "run_key": run_key,
                "is_test": False,
                "can_delete": bool(run_key),
                "live_session_id": latest.get("live_session_id"),
                **catchup_access_view(school, None),
            }
        )
    try:
        from live_class_test_labels import (
            format_test_lesson_slides_label,
            test_same_day_indices as same_day_test_indices,
        )
    except ImportError:
        from lms.live_class_test_labels import (
            format_test_lesson_slides_label,
            test_same_day_indices as same_day_test_indices,
        )
    test_index_rows = [
        {
            "live_session_id": latest.get("live_session_id"),
            "ended_at": latest.get("ended_at"),
        }
        for latest in test_latest
    ]
    test_day_index = same_day_test_indices(test_index_rows)
    for latest in test_latest:
        module = str(latest.get("live_module") or "").upper()
        slot = str(latest.get("live_slot") or "").upper()
        run_key = str(latest.get("run_key") or "").strip()
        link = _test_catchup_for_run(school, cid, run_key, latest.get("live_session_id"))
        join_code = ""
        if link:
            join_code = str(
                link.get("portal_join_code") or link.get("token") or ""
            ).strip()
        if not join_code:
            join_code = str(latest.get("session_code") or "").strip()
        questions = school.lesson_slides_question_rows(
            cid,
            module,
            slot,
            latest=latest,
            excluded_student_ids=test_ids,
        )
        summary = _summary_counts(questions)
        live_sid = latest.get("live_session_id")
        day_index = int(test_day_index.get(int(live_sid or 0), 1))
        ended_for_label = str(latest.get("ended_at") or "")
        test_line = format_test_lesson_slides_label(
            ended_for_label, same_day_index=day_index
        )
        rows.append(
            {
                "module": module,
                "slot": slot,
                "label": test_line,
                "line_label": test_line,
                "office_code": "",
                "not_in_template": True,
                "last_run_at": display_ended_at_from_latest(latest),
                "join_code": join_code,
                "has_run": True,
                "question_summary": _question_summary_text(summary) if questions else "—",
                "summary": summary,
                "questions": questions,
                "deck_url": str(latest.get("presentation_url") or "").strip(),
                "catchup_url": "",
                "catchup_enabled": bool(link),
                "run_key": run_key,
                "is_test": True,
                "can_delete": bool(run_key),
                "live_session_id": latest.get("live_session_id"),
                "status": "test",
                "status_label": "Test",
                **catchup_access_view(school, link),
            }
        )
    rows.sort(key=_lesson_row_sort_key)
    _stamp_lesson_slide_status(rows)
    return {
        "ok": True,
        "course": course,
        "catchup_auto_close_days": school.catchup_auto_close_days(cid),
        "rows": rows,
    }


# Attendance counts from this date on may be too high until the MCK-542 apply runs.
ATTENDANCE_CAVEAT_SINCE = "2026-10-21"
ATTENDANCE_CAVEAT = "Attendance since Oct 21 may be too high. A fix is coming."
_BOARD_ANSWER_WITH = frozenset({"board", "both"})
_POLL_TYPE_TOKENS = frozenset({"poll", "share", "open", "open_ended"})
_RANKING_TYPE_TOKENS = frozenset({"rank", "ranking", "team_rank"})


def lesson_slide_type_bucket(question: dict[str, Any]) -> str:
    """Dashboard count column for one question.

    Returns ``syw`` (Show Your Work: a poll answered on a board), ``poll``,
    ``mc`` (multiple choice or true/false), ``numeric``, ``ranking``, or
    ``other``. Does not reuse ``_MC_TYPE_TOKENS``, which counts a poll as MC
    for group engagement.

    Args:
        question: One Lesson Slides question dict.
    """
    token = str(question.get("type") or question.get("kind") or "").strip().lower()
    if token in _RANKING_TYPE_TOKENS:
        return "ranking"
    if token in _POLL_TYPE_TOKENS:
        board = str(question.get("answer_with") or "").strip().lower() in _BOARD_ANSWER_WITH
        return "syw" if board else "poll"
    try:
        kind = bank_question_type(question, payload=question)
    except Exception:  # noqa: BLE001
        kind = token
    if kind == "rank":
        return "ranking"
    if kind in {"mc", "true_false"}:
        return "mc"
    if kind == "numeric":
        return "numeric"
    return "other"


def lesson_slide_run_counts(questions: list[dict[str, Any]]) -> dict[str, Any]:
    """Per-type question counts and the Show Your Work questions of one run.

    Args:
        questions: Question dicts from ``lesson_slides_question_rows``.

    Returns:
        ``type_counts`` (mc, numeric, poll, ranking, syw, other) and
        ``syw_questions`` (``question_key`` and ``page`` of each Show Your Work).
    """
    counts = {"mc": 0, "numeric": 0, "poll": 0, "ranking": 0, "syw": 0, "other": 0}
    syw: list[dict[str, Any]] = []
    for question in questions:
        bucket = lesson_slide_type_bucket(question)
        counts[bucket] += 1
        key = str(question.get("question_key") or "")
        if bucket == "syw" and key:
            syw.append({"question_key": key, "page": question.get("page")})
    return {"type_counts": counts, "syw_questions": syw}


def attended_count(school: Any, class_id: int, run_key: str) -> int | None:
    """Students present in one run, or ``None`` when its attendance is gone.

    Counts through ``present_student_ids_for_live_class`` with the run key
    (MCK-541), never by ``live_session_id`` alone. A run whose session has
    no attendee rows at all (wiped, quit, restored) returns ``None`` so the
    page shows a dash instead of 0.

    Args:
        school: ``SchoolDB`` instance.
        class_id: Game-show ``classes.id``.
        run_key: Participation run key of the row.
    """
    cid = int(class_id)
    key = str(run_key or "").strip()
    session_ids = school._live_session_ids_for_run(cid, run_key=key) if key else []
    if not session_ids:
        return None
    marks = ",".join("?" * len(session_ids))
    with school._lock:
        has_rows = school.conn.execute(
            f"SELECT 1 FROM live_session_attendees WHERE live_session_id IN ({marks}) LIMIT 1",
            session_ids,
        ).fetchone()
    if has_rows is None:
        return None
    return len(school.present_student_ids_for_live_class(cid, run_key=key))


def build_lesson_slides_runs(school: Any, class_id: int) -> dict[str, Any]:
    """Lesson Slides dashboard payload: only classes that were run.

    Uses the ``has_run`` flag ``build_lesson_slides_table`` already stamps, so
    the class count matches the engagement report. Placeholder rows are only
    hidden here; the stored rows stay for restore and backfill. Each row gets
    ``type_counts``, ``syw_questions`` and ``attended_count`` and drops its
    ``questions`` list.

    Args:
        school: ``SchoolDB`` instance.
        class_id: Game-show ``classes.id``.
    """
    payload = build_lesson_slides_table(school, class_id)
    rows = []
    for row in payload["rows"]:
        if not row.get("has_run"):
            continue
        row = dict(row)
        row.update(lesson_slide_run_counts(row.pop("questions", [])))
        row["attended_count"] = attended_count(school, class_id, str(row.get("run_key") or ""))
        rows.append(row)
    payload["rows"] = rows
    payload["attendance_caveat"] = (
        ATTENDANCE_CAVEAT
        if any(str(r.get("last_run_at") or "") >= ATTENDANCE_CAVEAT_SINCE for r in rows)
        else ""
    )
    return payload


def _test_catchup_for_run(
    school: Any, class_id: int, run_key: str, live_session_id: Any
) -> dict[str, Any] | None:
    """Return the test catch-up row for one run, without logging its code.

    Args:
        school: ``SchoolDB`` instance.
        class_id: Game-show ``classes.id``.
        run_key: Participation run key.
        live_session_id: ``live_class_sessions.id`` when the row stored one.
    """
    key = str(run_key or "").strip()
    sid = int(live_session_id) if live_session_id not in (None, "") else 0
    with school._lock:
        if sid:
            row = school.conn.execute(
                """
                SELECT * FROM catchup_links
                WHERE live_session_id = ? AND COALESCE(is_test, 0) = 1
                LIMIT 1
                """,
                (sid,),
            ).fetchone()
            if row is not None:
                return dict(row)
        if not key:
            return None
        row = school.conn.execute(
            """
            SELECT * FROM catchup_links
            WHERE class_id = ? AND run_key = ? AND COALESCE(is_test, 0) = 1
            LIMIT 1
            """,
            (int(class_id), key),
        ).fetchone()
    return dict(row) if row is not None else None


def _lesson_row_sort_key(row: dict[str, Any]) -> tuple[int, int, int]:
    """Order template classes before open office inside each module.

    Args:
        row: One Lesson Slides table row.
    """

    module = str(row.get("module") or "")
    slot = str(row.get("slot") or "").upper()
    module_number = int(_MODULE_RE.match(module).group(1)) if _MODULE_RE.match(module) else 0
    if slot.startswith("C") and slot[1:].isdigit():
        return (module_number, 0, int(slot[1:]))
    if slot.startswith("O") and slot[1:].isdigit():
        return (module_number, 1, int(slot[1:]))
    return (module_number, 2, 0)


def _stamp_lesson_slide_status(rows: list[dict[str, Any]]) -> None:
    """Mark Delivered, Next, and Not in template on Lesson Slides rows.

    Args:
        rows: Table rows for one class. Updated in place.
    """

    catalogue = [
        (str(row["module"]), str(row["slot"]))
        for row in rows
        if not row.get("not_in_template")
    ]
    last_pair: tuple[str, str] | None = None
    last_at = ""
    for row in rows:
        if row.get("is_test") or row.get("not_in_template") or not row.get("has_run"):
            continue
        ended = str(row.get("last_run_at") or "")
        if ended and ended >= last_at:
            last_at = ended
            last_pair = (str(row["module"]), str(row["slot"]))
    upcoming = next_class_after_last_run(catalogue, last_pair if last_at else None)
    for row in rows:
        row["day_label"] = format_slide_day(row.get("last_run_at") or "")
        if row.get("is_test"):
            row["status"] = "test"
            row["status_label"] = "Test"
            continue
        if row.get("not_in_template"):
            row["status"] = "not_in_template"
            row["status_label"] = "Not in template"
            continue
        if row.get("has_run"):
            row["status"] = "delivered"
            row["status_label"] = "Delivered"
            continue
        if upcoming and (str(row["module"]), str(row["slot"])) == upcoming:
            row["status"] = "next"
            row["status_label"] = "Next"
            continue
        row["status"] = ""
        row["status_label"] = ""


def filter_questions(
    questions: list[dict[str, Any]],
    filter_mode: str,
) -> list[dict[str, Any]]:
    """Apply All / individual / group / weighted filter to question rows."""
    token = str(filter_mode or "all").strip().lower()
    if token in {"", "all"}:
        return list(questions)
    if token == "individual":
        return [q for q in questions if str(q.get("mode") or "").lower() == "individual"]
    if token == "group":
        return [q for q in questions if str(q.get("mode") or "").lower() == "group"]
    if token in {"weighted", "weighted_only", "weight"}:
        return [q for q in questions if int(q.get("weight") or 0) > 0]
    return list(questions)
