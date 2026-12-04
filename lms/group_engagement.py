"""Participation points for a completed group question (MCK-442).

A real live class records one row per student when the class ends.
A keyed rank sent all correct, without Check our ranking, stores 2
on a question whose maximum is 1 (shown 2/1). Every other rank
completion stores 1 (shown 1/1). An unsent rank is 0 and is not a
completion. Catch-up stores at most 1. Rows already stored on the
doubled scale (possible 2, earned 0, 2, or 4) stay as written.
Teacher totals show those rows in the same 1-point terms: 4/2 as
2/1, 2/2 as 1/1, and 0/2 as 0/1. Nothing in this module rewrites a
row. A group multiple-choice send is 1 on a question whose maximum
is 1.

This module is pure. It does not read the database or the answer order.
"""

from __future__ import annotations

import json
import logging
from typing import Any

_FRACTION_LOGGER = logging.getLogger(__name__)

# Ranking questions are worth 1. A no-check all-correct send earns 2.
RANK_POSSIBLE = 1
RANK_EARNED_BASE = 1
RANK_EARNED_BONUS = 2
# MCK-301 stored the same ratios with both numbers doubled. Those rows
# stay in the database. Display halves them; writers do not.
RANK_DOUBLED_POSSIBLE = 2
# A matching group multiple-choice send is one engagement point.
MC_POSSIBLE = 1
MC_EARNED = 1

GROUP_ENGAGEMENT_SOURCE_LIVE = "live"
GROUP_ENGAGEMENT_SOURCE_LIVE_SUBMIT = "live_submit"


def format_fraction(
    earned: int,
    possible: int,
    *,
    clamp_to_offered: bool = False,
) -> str:
    """Return ``earned/possible``, including ``0/0``, ``1/1``, and ``2/1``.

    Args:
        earned: Points recorded for the student.
        possible: Points offered. A ranking question offers 1. A group
            multiple-choice question offers 1. A no-check rank can earn 2.
        clamp_to_offered: When True, never show earned above possible and log
            a warning when clamping (student dashboard guard).
    """
    e = int(earned)
    p = int(possible)
    if clamp_to_offered and p >= 0 and e > p:
        _FRACTION_LOGGER.warning(
            "format_fraction would exceed offered (%s/%s); displaying %s/%s",
            e,
            p,
            p,
            p,
        )
        e = p
    return f"{e}/{p}"


SKIP_OFFERED = 1


def member_ids_from_json(raw: Any) -> list[int]:
    """Parse a send-time roster snapshot. Bad JSON is an empty list.

    Args:
        raw: ``engagement_member_ids_json`` text or an already-parsed list.
    """
    if isinstance(raw, list):
        parsed = raw
    else:
        try:
            parsed = json.loads(raw or "[]")
        except (TypeError, ValueError):
            return []
    if not isinstance(parsed, list):
        return []
    out: list[int] = []
    for item in parsed:
        try:
            out.append(int(item))
        except (TypeError, ValueError):
            continue
    return sorted(set(out))


def team_member_engagement_rows(
    *,
    team_member_ids: list[int],
    skipped_ids: set[int],
    engaged_member_ids: list[int],
    submitted: bool,
    earned: int,
    possible: int,
) -> list[tuple[int, int, int]]:
    """Per-student earned and possible for one team on one group question.

    Students skipped before any send count ``0`` on ``SKIP_OFFERED`` (0/1).
    A student on the send snapshot still earns ``earned`` / ``possible`` even
    if they were skipped later (earned never goes down). Non-skipped members
    who were not on the snapshot but the team sent get zero with full offered. An unsubmitted team
    offers ``possible`` with zero earned for every member still on the roster.

    Args:
        team_member_ids: Roster ids on this team for the item.
        skipped_ids: Students skipped on this question.
        engaged_member_ids: Send-time snapshot when ``submitted`` is true.
        submitted: Whether this team row has a final send.
        earned: Points from ``_group_engagement_points`` for this send.
        possible: Maximum from ``_group_engagement_points`` for this send.
    """
    engaged = {int(raw) for raw in engaged_member_ids}
    members = sorted({int(raw) for raw in team_member_ids} | (engaged if submitted else set()))
    offered = int(possible if possible else MC_POSSIBLE)
    rows: list[tuple[int, int, int]] = []
    for sid in members:
        if sid in skipped_ids and not (submitted and sid in engaged):
            rows.append((sid, 0, SKIP_OFFERED))
            continue
        if not submitted:
            rows.append((sid, 0, offered))
            continue
        if sid in engaged:
            rows.append((sid, int(earned), offered))
        else:
            rows.append((sid, 0, offered))
    return rows


def check_message(right: int, total: int) -> str:
    """Count-only check chip. Names no item and no spot.

    Args:
        right: Spots that match the answer order.
        total: Spots in the answer order.
    """
    return f"Checked: {int(right)} of {int(total)} in the right spot"


def send_earned(*, keyed: bool, all_correct: bool, check_used: bool) -> int:
    """Points for one completed group rank. The question maximum is 1.

    A keyed rank sent all correct, without a check, is 2. Every other
    completion is 1. An unsent question is not passed here.

    Args:
        keyed: The question has an answer order.
        all_correct: The sent order matches that answer order in every spot.
        check_used: The team already used Check our ranking.
    """
    if keyed and all_correct and not check_used:
        return RANK_EARNED_BONUS
    return RANK_EARNED_BASE


def catchup_earned(current: int | None) -> int:
    """Catch-up completion for a group rank. The saved cap is 1.

    A student who already earned 1 or more keeps that value, including a
    no-check bonus of 2 or a doubled-scale 4. Anyone else earns 1.
    Catch-up never writes the no-check bonus. This does not see
    ``possible``. A doubled-scale completion is left stored by the caller.

    Args:
        current: Points already stored for this question, if any.
    """
    if current is not None and int(current) >= RANK_EARNED_BASE:
        return int(current)
    return RANK_EARNED_BASE


def group_catchup_score(current_earned: int | None) -> tuple[int, int]:
    """Score one group catch-up answer. The cap is 1/1.

    Shawn decided in C Suite on Nov 27, 2026 that every Group catch-up
    answer — rank, MC, Numeric, Poll, and Show Your Work — uses the
    same cap as rank catch-up. This reuses ``catchup_earned`` so a
    live 2/1 or a doubled-scale row is not reduced. Catch-up never
    writes the no-check bonus. Callers write ``source='catchup'`` and
    must not touch ``live_group_responses`` or team rows.

    Args:
        current_earned: Points already stored for this student and
            question, if any.
    """
    return catchup_earned(current_earned), RANK_POSSIBLE


def legacy_doubled_rank(possible: int | None, kind: str) -> bool:
    """True when a rank row is stored on the doubled MCK-301 scale.

    Those rows use possible 2. Earned 4, 2, and 0 are the doubled forms
    of 2/1, 1/1, and 0/1. They are not rewritten. The forward scale is
    possible 1, so a new rank is not this row. Multiple choice is also
    possible 1 and is not this scale.

    Args:
        possible: Stored ``group_engagement.possible``, if a row exists.
        kind: ``group_engagement_items.prompt_kind``.
    """
    if str(kind or "") != "rank" or possible is None:
        return False
    return int(possible) == RANK_DOUBLED_POSSIBLE


def display_points(earned: int, possible: int, kind: str) -> tuple[int, int]:
    """Normalize one stored row for teacher totals. Does not write.

    A doubled rank (possible 2) is shown in 1-point terms. Earned 4
    displays as 2, earned 2 as 1, and earned 0 as 0, each with 1
    possible, so 4/2 and 2/1 stay the same ratio. The forward scale
    (possible 1) and multiple choice pass through. An unrecognized
    earned value on the doubled scale is shown unchanged so a bad row
    is not given a new meaning.

    Args:
        earned: Stored points for this question.
        possible: Stored maximum for this question.
        kind: ``group_engagement_items.prompt_kind``.

    Returns:
        ``(earned, possible)`` to add into a displayed total.
    """
    if legacy_doubled_rank(possible, kind):
        stored = int(earned)
        shown = {0: 0, 2: RANK_EARNED_BASE, 4: RANK_EARNED_BONUS}.get(stored)
        if shown is None:
            return stored, int(possible)
        return shown, RANK_POSSIBLE
    return int(earned), int(possible)


def match_tally(picks: list[str], total: int) -> dict[str, Any]:
    """How many present members currently share one multiple-choice pick.

    ``matched`` is the size of the largest identical pick. ``ready`` is
    true only when every present member has that same pick. ``choice``
    is that pick when ready, otherwise empty.

    Args:
        picks: Pick text for present members, empty when someone has
            not picked yet.
        total: Present members. Absent members are not included.
    """
    filled = [str(pick).strip() for pick in picks if str(pick).strip()]
    best = 0
    if filled:
        counts: dict[str, int] = {}
        for pick in filled:
            counts[pick] = counts.get(pick, 0) + 1
        best = max(counts.values())
    size = max(int(total), 0)
    ready = bool(size) and best == size and len(set(filled)) == 1 and len(filled) == size
    shared = filled[0] if ready else ""
    return {"matched": best, "total": size, "ready": ready, "choice": shared}


def match_reason(matched: int, total: int) -> str:
    """Disabled-send line until every present member has the same pick.

    Args:
        matched: Members who currently share the largest pick.
        total: Present members.
    """
    return f"Everyone needs the same pick ({int(matched)} of {int(total)} match)"

def prefer_persisted_group_rows(rows: list) -> list:
    """Keep one row per student and question, preferring saved live over Submit staging.

    Submit-time rows use ``live_submit`` until End promotes a ``live`` row.
    A legacy or teacher ``live`` insert must win over staging for display totals.

    Args:
        rows: Query rows with ``run_key``, ``student_id``, ``question_key``, and ``source``.

    Returns:
        Rows with at most one entry per ``(run_key, student_id, question_key)``.
    """
    priority = {
        GROUP_ENGAGEMENT_SOURCE_LIVE: 3,
        "catchup": 2,
        GROUP_ENGAGEMENT_SOURCE_LIVE_SUBMIT: 1,
    }
    best: dict[tuple[str, int, str], tuple[int, object]] = {}
    for row in rows:
        run_key = str(row["run_key"] if "run_key" in row.keys() else "")
        student_id = int(row["student_id"])
        question_key = str(row["question_key"])
        source = str(row["source"] if "source" in row.keys() else "live")
        rank = priority.get(source, 0)
        dedupe_key = (run_key, student_id, question_key)
        current = best.get(dedupe_key)
        if current is None or rank > current[0]:
            best[dedupe_key] = (rank, row)
    kept = [pair[1] for pair in best.values()]
    runs_with_live_for_student: set[tuple[str, int]] = {
        (str(row["run_key"] if "run_key" in row.keys() else ""), int(row["student_id"]))
        for row in kept
        if str(row["source"] or "") == GROUP_ENGAGEMENT_SOURCE_LIVE
    }
    if not runs_with_live_for_student:
        return kept
    return [
        row
        for row in kept
        if not (
            (str(row["run_key"] if "run_key" in row.keys() else ""), int(row["student_id"]))
            in runs_with_live_for_student
            and str(row["source"] or "") == GROUP_ENGAGEMENT_SOURCE_LIVE_SUBMIT
        )
    ]

