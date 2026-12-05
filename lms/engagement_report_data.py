"""MCK-543 / MCK-544: read a class's week from the school database.

``weekly_report_for_class`` builds every default-roster student's report in
one pass: the runs, decks, rollup rows, answers, skips and the Oct 21
attendance caveat are read once per class-week, not once per student.
``weekly_report_for_student`` is the one-student form of the same code. Both
only read. Nothing is stored, and no report row exists.

Sources, all existing:

* Runs: each ended ``live_class_sessions`` row (so two Ends in the same
  class, module, and slot in one week both count). ``lesson_slides_latest``
  is only a fallback for a kept run that has no session row; that table
  keeps only the later run per slot. A run counts when
  ``participation_runs`` says real and not discarded, it is not dismissed
  from Lesson Slides, and the end falls inside the Toronto week. A run
  with no published individual items is still a run. A Quit wipes the
  session, so it never appears. Catch-up run keys (``~cu``) are never runs.
* Attendance: the End Class gradebook column that
  ``live_class_sessions.mgs_session_id`` points at, the same cells MCK-541
  writes and MCK-542 corrected. A run with no usable column is
  ``unavailable``; it is never guessed from other sessions.
* Engagement: ``engagement_rollup`` rows for the run.
* Individual participation: ``participation_answers`` counted with the same
  helpers as the Participation tab, split by ``source``.
* Group skips: ``live_question_skips``.
"""

from __future__ import annotations

import json
import threading
import time
from datetime import date, datetime, timedelta
from typing import Any, Iterable

try:
    from engagement_report import (
        FEATURE_KEY,
        MCK542_ATTENDANCE_CAVEAT,
        MCK542_SINCE,
        RunInput,
        WeekInput,
        build_weekly_report,
        in_window,
        keyed_item_type,
        week_window,
    )
    from feature_gates import class_owner
    from features import has_feature
    from participation_exclusion import toronto_datetime_from_ended_at
    from participation_weight import (
        count_student_answered_opportunities,
        item_matches_scope,
        item_participation_weight,
        participation_question_key,
    )
except ImportError:  # pragma: no cover - package-style import
    from lms.engagement_report import (
        FEATURE_KEY,
        MCK542_ATTENDANCE_CAVEAT,
        MCK542_SINCE,
        RunInput,
        WeekInput,
        build_weekly_report,
        in_window,
        keyed_item_type,
        week_window,
    )
    from lms.feature_gates import class_owner
    from lms.features import has_feature
    from lms.participation_exclusion import toronto_datetime_from_ended_at
    from lms.participation_weight import (
        count_student_answered_opportunities,
        item_matches_scope,
        item_participation_weight,
        participation_question_key,
    )


class WeeklyReportUnavailable(Exception):
    """The class teacher's plan does not include the weekly report."""


def weekly_report_enabled(school: Any, class_id: int) -> bool:
    """True when the class teacher has the weekly report (Pro only).

    Students have no accounts, so they follow the teacher who owns the class.
    A class with no owner is off.

    Args:
        school: Open ``SchoolDB``.
        class_id: Game-show ``classes.id``.
    """
    owner = class_owner(school, int(class_id))
    return owner is not None and has_feature(owner, FEATURE_KEY)


def _run_end(row: dict[str, Any]) -> Any:
    """The end instant of one run, Toronto, or ``None``."""
    stamp = str(row.get("ended_at") or "").strip()
    if int(row.get("ended_at_inferred") or 0) and str(
        row.get("inferred_ended_at") or ""
    ).strip():
        stamp = str(row["inferred_ended_at"]).strip()
    return toronto_datetime_from_ended_at(stamp)


def _module_slot(
    school: Any, class_id: int, run_key: str, row: dict[str, Any]
) -> tuple[str, str]:
    """Best module and slot labels for a run, without using a later overwrite."""
    with school._lock:
        latest = school.conn.execute(
            """
            SELECT live_module, live_slot FROM lesson_slides_latest
            WHERE class_id = ? AND run_key = ? LIMIT 1
            """,
            (int(class_id), run_key),
        ).fetchone()
    if latest is not None:
        module = str(latest["live_module"] or "").strip().upper()
        slot = str(latest["live_slot"] or "").strip().upper()
        if module or slot:
            return module, slot
    module = str(row.get("live_module") or "").strip().upper()
    slot = str(row.get("live_slot") or "").strip().upper()
    if module and slot:
        return module, slot
    state = row.get("teacher_state") or {}
    if not isinstance(state, dict):
        state = {}
    module = module or str(state.get("live_module") or "").strip().upper()
    slot = slot or str(state.get("live_slot") or "").strip().upper()
    if module and slot:
        return module, slot
    with school._lock:
        snap = school.conn.execute(
            """
            SELECT MIN(live_module) AS live_module, MIN(live_slot) AS live_slot
            FROM live_result_snapshots
            WHERE class_id = ? AND run_key = ?
            """,
            (int(class_id), run_key),
        ).fetchone()
        if snap is not None:
            module = module or str(snap["live_module"] or "").strip().upper()
            slot = slot or str(snap["live_slot"] or "").strip().upper()
        if not (module and slot):
            item = school.conn.execute(
                """
                SELECT live_module, live_slot FROM participation_items
                WHERE class_id = ? AND run_key = ?
                ORDER BY offered_at, id LIMIT 1
                """,
                (int(class_id), run_key),
            ).fetchone()
            if item is not None:
                module = module or str(item["live_module"] or "").strip().upper()
                slot = slot or str(item["live_slot"] or "").strip().upper()
    return module, slot


def _dismissed_run_keys(school: Any, class_id: int) -> set[str]:
    """Run keys the teacher dismissed from Lesson Slides."""
    return {key for *_, key in school.lesson_slides_dismissed_keys(int(class_id)) if key}


def _parse_teacher_state(raw: Any) -> dict[str, Any]:
    """``teacher_state_json`` as a dict."""
    if isinstance(raw, dict):
        return raw
    text = str(raw or "").strip()
    if not text:
        return {}
    try:
        parsed = json.loads(text)
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


_CAVEAT_TTL_S = 120.0
_CAVEAT_MAX = 512
_caveat_cache: dict[tuple[int, str, tuple[str, ...]], tuple[float, bool]] = {}
_caveat_lock = threading.Lock()


def clear_caveat_cache() -> None:
    """Forget every cached Oct 21 caveat answer (tests, and after an apply)."""
    with _caveat_lock:
        _caveat_cache.clear()


def _kept_runs(school: Any, class_id: int, window: Any) -> list[dict[str, Any]]:
    """Kept ended runs in the week, oldest first.

    ``live_class_sessions`` is the per-run source, so two Ends that share a
    class, module, and slot both count. ``lesson_slides_latest`` only keeps
    the later of those two; it is used when a kept run has no session row.
    The session read is bounded by the week in SQL (a one-day margin, then
    the exact Toronto check), and the per-run policy reads run only for runs
    inside the week, so the statement count does not grow with history.
    """
    cid = int(class_id)
    dismissed = _dismissed_run_keys(school, cid)
    lo = (window.start - timedelta(days=1)).date().isoformat()
    hi = (window.end + timedelta(days=1)).date().isoformat()
    kept: dict[str, dict[str, Any]] = {}
    with school._lock:
        sessions = [
            dict(r)
            for r in school.conn.execute(
                """
                SELECT id, run_key, ended_at, started_at, session_code,
                       COALESCE(is_test, 0) AS is_test, status,
                       teacher_state_json, mgs_session_id
                FROM live_class_sessions
                WHERE class_id = ?
                  AND run_key IS NOT NULL AND TRIM(run_key) != ''
                  AND status != 'active'
                  AND substr(ended_at, 1, 10) BETWEEN ? AND ?
                """,
                (cid, lo, hi),
            ).fetchall()
        ]
    for row in sessions:
        run_key = str(row.get("run_key") or "").strip()
        if not run_key or "~cu" in run_key or run_key in dismissed:
            continue
        ended = _run_end(row)
        if ended is None or not (window.start <= ended < window.end):
            continue
        if not school.participation_run_counts_in_tab(cid, run_key):
            continue
        state = _parse_teacher_state(row.get("teacher_state_json"))
        module, slot = _module_slot(
            school, cid, run_key, {**row, "teacher_state": state}
        )
        kept[run_key] = {
            **row,
            "live_module": module,
            "live_slot": slot,
            "_ended": ended,
        }
    for row in school.list_lesson_slides_latest(cid):
        run_key = str(row.get("run_key") or "").strip()
        if (
            not run_key
            or "~cu" in run_key
            or run_key in dismissed
            or run_key in kept
        ):
            continue
        ended = _run_end(row)
        if ended is None or not (window.start <= ended < window.end):
            continue
        if not school.participation_run_counts_in_tab(cid, run_key):
            continue
        module, slot = _module_slot(school, cid, run_key, row)
        kept[run_key] = {**row, "live_module": module, "live_slot": slot, "_ended": ended}
    return sorted(kept.values(), key=lambda r: (r["_ended"], str(r["run_key"])))


def _attendance_by_student(
    school: Any, class_id: int, run_key: str
) -> dict[int, bool] | None:
    """Present flags from the run's End Class column, or ``None``.

    ``None`` means the run has no usable column. A student with no score row
    is simply missing from the map: End Class only UPDATEs existing
    ``session_scores`` rows for non-test roster students, so a missing row is
    ``unavailable`` for that student, not absent.

    Args:
        school: Open ``SchoolDB``.
        class_id: Game-show ``classes.id``.
        run_key: Run key.

    Returns:
        ``{student_id: present}`` or ``None``.
    """
    with school._lock:
        live = school.conn.execute(
            """
            SELECT mgs_session_id FROM live_class_sessions
            WHERE class_id = ? AND run_key = ? AND mgs_session_id IS NOT NULL
            ORDER BY id DESC LIMIT 1
            """,
            (int(class_id), run_key),
        ).fetchone()
    if live is None:
        return None
    column = int(live["mgs_session_id"])
    game = school.game
    with game._lock:
        sess = game.conn.execute(
            "SELECT 1 FROM sessions WHERE id = ? AND class_id = ?",
            (column, int(class_id)),
        ).fetchone()
        if sess is None:
            return None
        rows = game.conn.execute(
            "SELECT student_id, present FROM session_scores WHERE session_id = ?",
            (column,),
        ).fetchall()
    return {int(r["student_id"]): bool(int(r["present"] or 0)) for r in rows}


def _answer_keys_by_student(
    school: Any, class_id: int, run_key: str
) -> dict[int, tuple[set[str], set[str]]]:
    """``{student_id: (live keys, catch-up keys)}`` for one run, in one read."""
    with school._lock:
        rows = school.conn.execute(
            """
            SELECT student_id, question_key, source FROM participation_answers
            WHERE class_id = ? AND run_key = ? AND student_id IS NOT NULL
            """,
            (int(class_id), run_key),
        ).fetchall()
    out: dict[int, tuple[set[str], set[str]]] = {}
    for r in rows:
        live, catchup = out.setdefault(int(r["student_id"]), (set(), set()))
        key = str(r["question_key"])
        if str(r["source"] or "live") == "catchup":
            catchup.add(key)
        else:
            live.add(key)
    return out


def _count_keys(
    deck: list[dict[str, Any]], keys: set[str], counted: frozenset[str]
) -> int:
    """Counted individual opportunities in ``keys``, as the Participation tab counts them."""
    return count_student_answered_opportunities(
        deck,
        keys,
        include_individual=True,
        include_group=False,
        counted_live_keys=counted,
    )


def _keyed_counts(deck: list[dict[str, Any]], counted: frozenset[str]) -> dict[str, int]:
    """Keyed MC / numeric / rank item counts among the counted individual items."""
    out = {"mc": 0, "numeric": 0, "rank": 0}
    for row in deck:
        publish = str(row.get("publish_mode") or "individual")
        if not item_matches_scope(publish, include_individual=True, include_group=False):
            continue
        qkey = participation_question_key(row)
        if not qkey or qkey not in counted:
            continue
        if item_participation_weight(
            str(row.get("prompt_kind") or ""),
            publish_mode=publish,
            item_json=row.get("item_json"),
        ) <= 0:
            continue
        kind = keyed_item_type(str(row.get("prompt_kind") or ""), row.get("item_json"))
        if kind:
            out[kind] += 1
    return out


def _skips_by_student(school: Any, class_id: int, run_key: str) -> dict[int, int]:
    """Questions the teacher skipped each student on, for one run, in one read."""
    with school._lock:
        rows = school.conn.execute(
            """
            SELECT student_id, COUNT(*) AS n FROM live_question_skips
            WHERE class_id = ? AND run_key = ?
            GROUP BY student_id
            """,
            (int(class_id), run_key),
        ).fetchall()
    return {int(r["student_id"]): int(r["n"] or 0) for r in rows}


def _catchup_in_week_by_student(
    school: Any,
    class_id: int,
    window: Any,
    wanted: Iterable[int],
    run_cache: dict[str, tuple[list[dict[str, Any]], frozenset[str]] | None],
) -> dict[int, int]:
    """Catch-up answers each student finished inside the week, on any counted run.

    Uses the same counted-key and weight filter as the live counts: only
    individual items with weight above 0 that the run offered live. One read
    for the class, with ``class_id`` in the WHERE clause.

    Args:
        school: Open ``SchoolDB``.
        class_id: Game-show ``classes.id``.
        window: The week.
        wanted: Roster ids to report.
        run_cache: ``run_key -> (deck, counted)`` shared with the caller;
            ``None`` marks a run that does not count.
    """
    cid = int(class_id)
    roster = {int(x) for x in wanted}
    with school._lock:
        rows = school.conn.execute(
            """
            SELECT student_id, run_key, question_key, answered_at
            FROM participation_answers
            WHERE class_id = ? AND source = 'catchup' AND student_id IS NOT NULL
            """,
            (cid,),
        ).fetchall()
    by_student_run: dict[tuple[int, str], set[str]] = {}
    for row in rows:
        sid = int(row["student_id"])
        if sid not in roster or not in_window(row["answered_at"], window):
            continue
        key, qkey = str(row["run_key"] or ""), str(row["question_key"] or "")
        if key and qkey:
            by_student_run.setdefault((sid, key), set()).add(qkey)
    totals: dict[int, int] = {}
    for (sid, key), keys in by_student_run.items():
        if key not in run_cache:
            if school.participation_run_counts_in_tab(cid, key):
                run_cache[key] = (
                    school.participation_deck_items_for_run(cid, key),
                    school.participation_run_live_answered_keys(cid, key),
                )
            else:
                run_cache[key] = None
        entry = run_cache[key]
        if entry is None:
            continue
        deck, counted = entry
        totals[sid] = totals.get(sid, 0) + _count_keys(deck, keys, counted)
    return totals


def _week_has_attendance_caveat(
    school: Any, class_id: int, window: Any, run_keys: list[str]
) -> bool:
    """True when this class-week touches a column MCK-542 skipped or still needs.

    Relies on :data:`MCK542_ATTENDANCE_CAVEAT`: flip it to False once the
    production apply is verified and this returns False for every week.

    The plan is read for this class only and only for the week's runs, from
    the week start (never earlier than Oct 21, when the overcount began, so a
    week wholly before that date reads nothing). The answer is cached per
    class-week for a short time, so reopening the page does not re-plan.

    Args:
        school: Open ``SchoolDB``.
        class_id: Game-show ``classes.id``.
        window: The week.
        run_keys: Run keys kept for the week.
    """
    if not MCK542_ATTENDANCE_CAVEAT or not run_keys:
        return False
    since = max(
        (window.start - timedelta(days=1)).date().isoformat(), MCK542_SINCE
    )
    if window.end.date().isoformat() <= MCK542_SINCE:
        return False
    cache_key = (int(class_id), window.start.date().isoformat(), tuple(sorted(run_keys)))
    now = time.monotonic()
    with _caveat_lock:
        hit = _caveat_cache.get(cache_key)
        if hit is not None and hit[0] > now:
            return hit[1]
    try:
        from mck542_attendance_recompute import plan_recompute
    except ImportError:  # pragma: no cover - package-style import
        from lms.mck542_attendance_recompute import plan_recompute

    plans = plan_recompute(
        school, since=since, class_ids={int(class_id)}, run_keys=set(run_keys)
    )
    needs = any(p.skip or p.conflicts or p.to_absent for p in plans)
    with _caveat_lock:
        if len(_caveat_cache) >= _CAVEAT_MAX:
            _caveat_cache.clear()
        _caveat_cache[cache_key] = (now + _CAVEAT_TTL_S, needs)
    return needs


def weekly_report_for_class(
    school: Any,
    class_id: int,
    *,
    student_ids: Iterable[int] | None = None,
    week: Any = None,
    now: datetime | None = None,
    enforce_plan: bool = True,
) -> list[dict[str, Any]]:
    """Compute the weekly report of every default-roster student. Reads only.

    The roster is the default one: the class Test Student is not in it. All
    class-level reads happen once; only answers, skips and the official score
    differ per student.

    Args:
        school: Open ``SchoolDB``.
        class_id: Game-show ``classes.id``.
        student_ids: Limit to these roster ids (ids not on the roster are
            dropped). ``None`` is the whole default roster, in name order.
        week: Any date (or ``YYYY-MM-DD`` text) inside the wanted week.
            ``None`` is the week that holds ``now``.
        now: Clock, for tests. Naive means UTC.
        enforce_plan: Check the class teacher's plan. Leave on outside tests.

    Returns:
        One report per student, in roster name order.

    Raises:
        WeeklyReportUnavailable: The class teacher is not on a plan with the
            weekly report.
        ValueError: ``week`` is not a date.
    """
    try:
        from lesson_slides_explore import official_run_participation, read_run_cells, run_questions
    except ImportError:  # pragma: no cover - package-style import
        from lms.lesson_slides_explore import (
            official_run_participation,
            read_run_cells,
            run_questions,
        )

    cid = int(class_id)
    if enforce_plan and not weekly_report_enabled(school, cid):
        raise WeeklyReportUnavailable(FEATURE_KEY)
    names = {
        int(k): str(v or "") for k, v in school.class_codenames(cid).items()
    }
    if student_ids is not None:
        wanted = {int(x) for x in student_ids}
        names = {k: v for k, v in names.items() if k in wanted}
    window = week_window(week, now=now)
    kept = _kept_runs(school, cid, window)
    roster = list(names)
    run_cache: dict[str, tuple[list[dict[str, Any]], frozenset[str]] | None] = {}
    per_run: list[dict[str, Any]] = []
    for index, row in enumerate(kept, start=1):
        run_key = str(row["run_key"])
        deck = school.participation_deck_items_for_run(cid, run_key)
        counted = school.participation_run_live_answered_keys(cid, run_key)
        run_cache[run_key] = (deck, counted)
        rollup: dict[int, list[dict[str, Any]]] = {}
        for r in school.list_engagement_rollup(cid, run_key=run_key):
            if str(r.get("scope") or "") == "student" and r.get("student_id"):
                rollup.setdefault(int(r["student_id"]), []).append(r)
        qs = run_questions(school, cid, run_key)
        per_run.append(
            {
                "row": row,
                "ref": f"r{index}",
                "run_key": run_key,
                "deck": deck,
                "counted": counted,
                "rollup": rollup,
                "offered": school.participation_run_offered(
                    cid, run_key, include_individual=True, include_group=False
                ),
                "keyed": _keyed_counts(deck, counted),
                "attendance": _attendance_by_student(school, cid, run_key),
                "answers": _answer_keys_by_student(school, cid, run_key),
                "skips": _skips_by_student(school, cid, run_key),
                "questions": qs,
                "cells": read_run_cells(
                    school, cid, run_key, student_ids=roster, questions=qs
                ),
            }
        )
    catchup = _catchup_in_week_by_student(school, cid, window, roster, run_cache)
    caveat = _week_has_attendance_caveat(
        school, cid, window, [str(row["run_key"]) for row in kept]
    )
    stamp = (now or datetime.now(window.start.tzinfo)).isoformat(timespec="seconds")
    reports: list[dict[str, Any]] = []
    for sid, name in names.items():
        runs: list[RunInput] = []
        for ctx in per_run:
            row = ctx["row"]
            live_keys, catchup_keys = ctx["answers"].get(sid, (set(), set()))
            official_n, official_of = official_run_participation(
                school,
                cid,
                ctx["run_key"],
                sid,
                cells=ctx["cells"],
                questions=ctx["questions"],
            )
            present = ctx["attendance"]
            runs.append(
                RunInput(
                    ref=ctx["ref"],
                    label=f"{row['live_module']}{row['live_slot']}",
                    ended_on=row["_ended"].date().isoformat(),
                    attended=None if present is None else present.get(sid),
                    rollup_rows=ctx["rollup"].get(sid, []),
                    individual_offered=ctx["offered"],
                    live_answered=_count_keys(ctx["deck"], live_keys, ctx["counted"]),
                    catchup_answered=_count_keys(ctx["deck"], catchup_keys, ctx["counted"]),
                    skipped=ctx["skips"].get(sid, 0),
                    keyed=ctx["keyed"],
                    official_answered=official_n,
                    official_offered=official_of,
                )
            )
        reports.append(
            build_weekly_report(
                WeekInput(
                    class_id=cid,
                    student_id=sid,
                    name=name,
                    window=window,
                    runs=runs,
                    catchup_in_window=catchup.get(sid, 0),
                    attendance_caveat=caveat,
                    generated_at=stamp,
                )
            )
        )
    return reports


def weekly_report_for_student(
    school: Any,
    class_id: int,
    student_id: int,
    *,
    week: Any = None,
    now: datetime | None = None,
    enforce_plan: bool = True,
) -> dict[str, Any] | None:
    """Compute one student's weekly report. Reads only.

    Args:
        school: Open ``SchoolDB``.
        class_id: Game-show ``classes.id``.
        student_id: Roster id. The caller proves the student is who they say;
            a student must only ever ask for their own id.
        week: Any date (or ``YYYY-MM-DD`` text) inside the wanted week.
            ``None`` is the week that holds ``now``.
        now: Clock, for tests. Naive means UTC.
        enforce_plan: Check the class teacher's plan. Leave on outside tests.

    Returns:
        The report, or ``None`` when the student is not on the default roster
        of that class (the Test Student is not on it).

    Raises:
        WeeklyReportUnavailable: The class teacher is not on a plan with the
            weekly report.
        ValueError: ``week`` is not a date.
    """
    out = weekly_report_for_class(
        school,
        class_id,
        student_ids=[int(student_id)],
        week=week,
        now=now,
        enforce_plan=enforce_plan,
    )
    return out[0] if out else None
