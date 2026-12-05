"""MCK-543: read one student's week from the school database.

``weekly_report_for_student`` gathers plain values for
``engagement_report.build_weekly_report`` and returns the report. It only
reads. Nothing is stored, and no report row exists.

Sources, all existing:

* Runs: ``lesson_slides_latest`` (the Lesson Slides kept runs), kept only
  when ``participation_runs`` says real and not discarded, and when the end
  falls inside the Toronto week. A run with no published individual items is
  still a run. A Quit leaves no such row, so it never appears. Catch-up run
  keys (``~cu``) are never runs.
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

from datetime import datetime
from typing import Any

try:
    from engagement_report import (
        FEATURE_KEY,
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
    """The end instant of one Lesson Slides row, Toronto, or ``None``."""
    stamp = str(row.get("ended_at") or "").strip()
    if int(row.get("ended_at_inferred") or 0) and str(
        row.get("inferred_ended_at") or ""
    ).strip():
        stamp = str(row["inferred_ended_at"]).strip()
    return toronto_datetime_from_ended_at(stamp)


def _kept_runs(school: Any, class_id: int, window: Any) -> list[dict[str, Any]]:
    """Kept Lesson Slides runs that ended inside the week, oldest first."""
    kept: dict[str, dict[str, Any]] = {}
    for row in school.list_lesson_slides_latest(int(class_id)):
        run_key = str(row.get("run_key") or "").strip()
        if not run_key or "~cu" in run_key:
            continue
        ended = _run_end(row)
        if ended is None or not (window.start <= ended < window.end):
            continue
        if not school.participation_run_counts_in_tab(int(class_id), run_key):
            continue
        kept[run_key] = {**row, "_ended": ended}
    return sorted(kept.values(), key=lambda r: (r["_ended"], str(r["run_key"])))


def _attended(school: Any, class_id: int, run_key: str, student_id: int) -> bool | None:
    """Present flag from the run's End Class column, or ``None``."""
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
        score = game.conn.execute(
            "SELECT present FROM session_scores WHERE session_id = ? AND student_id = ?",
            (column, int(student_id)),
        ).fetchone()
    return bool(score is not None and int(score["present"] or 0))


def _answers(
    school: Any, class_id: int, run_key: str, student_id: int, deck: list[dict[str, Any]], counted: frozenset[str]
) -> tuple[int, int]:
    """Counted individual answers ``(live, catchup)`` for one student and run."""
    with school._lock:
        rows = school.conn.execute(
            """
            SELECT question_key, source FROM participation_answers
            WHERE class_id = ? AND run_key = ? AND student_id = ?
            """,
            (int(class_id), run_key, int(student_id)),
        ).fetchall()
    live_keys = {str(r["question_key"]) for r in rows if str(r["source"] or "live") != "catchup"}
    catchup_keys = {str(r["question_key"]) for r in rows if str(r["source"] or "") == "catchup"}

    def _count(keys: set[str]) -> int:
        """Counted opportunities in ``keys``, as the Participation tab counts them."""
        return count_student_answered_opportunities(
            deck,
            keys,
            include_individual=True,
            include_group=False,
            counted_live_keys=counted,
        )

    return _count(live_keys), _count(catchup_keys)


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


def _skips(school: Any, class_id: int, run_key: str, student_id: int) -> int:
    """Questions the teacher skipped this student on, for one run."""
    with school._lock:
        row = school.conn.execute(
            """
            SELECT COUNT(*) AS n FROM live_question_skips
            WHERE class_id = ? AND run_key = ? AND student_id = ?
            """,
            (int(class_id), run_key, int(student_id)),
        ).fetchone()
    return int(row["n"] or 0)


def _catchup_completed_in_week(
    school: Any, class_id: int, student_id: int, window: Any
) -> int:
    """Catch-up answers the student finished inside the week, on any counted run."""
    with school._lock:
        rows = school.conn.execute(
            """
            SELECT run_key, answered_at FROM participation_answers
            WHERE class_id = ? AND student_id = ? AND source = 'catchup'
            """,
            (int(class_id), int(student_id)),
        ).fetchall()
    counted: dict[str, bool] = {}
    total = 0
    for row in rows:
        if not in_window(row["answered_at"], window):
            continue
        key = str(row["run_key"] or "")
        if key not in counted:
            counted[key] = bool(school.participation_run_counts_in_tab(int(class_id), key))
        if counted[key]:
            total += 1
    return total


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
        The report, or ``None`` when the student is not on that class roster.

    Raises:
        WeeklyReportUnavailable: The class teacher is not on a plan with the
            weekly report.
        ValueError: ``week`` is not a date.
    """
    cid, sid = int(class_id), int(student_id)
    if enforce_plan and not weekly_report_enabled(school, cid):
        raise WeeklyReportUnavailable(FEATURE_KEY)
    names = {
        int(k): str(v or "")
        for k, v in school.class_codenames(cid, include_test_students=True).items()
    }
    if sid not in names:
        return None
    window = week_window(week, now=now)
    runs: list[RunInput] = []
    for index, row in enumerate(_kept_runs(school, cid, window), start=1):
        run_key = str(row["run_key"])
        deck = school.participation_deck_items_for_run(cid, run_key)
        counted = school.participation_run_live_answered_keys(cid, run_key)
        live_n, catchup_n = _answers(school, cid, run_key, sid, deck, counted)
        rollup = [
            r
            for r in school.list_engagement_rollup(cid, run_key=run_key)
            if str(r.get("scope") or "") == "student" and int(r.get("student_id") or 0) == sid
        ]
        module = str(row.get("live_module") or "").strip().upper()
        slot = str(row.get("live_slot") or "").strip().upper()
        runs.append(
            RunInput(
                ref=f"r{index}",
                label=f"{module}{slot}",
                ended_on=row["_ended"].date().isoformat(),
                attended=_attended(school, cid, run_key, sid),
                rollup_rows=rollup,
                individual_offered=school.participation_run_offered(
                    cid, run_key, include_individual=True, include_group=False
                ),
                live_answered=live_n,
                catchup_answered=catchup_n,
                skipped=_skips(school, cid, run_key, sid),
                keyed=_keyed_counts(deck, counted),
            )
        )
    stamp = (now or datetime.now(window.start.tzinfo)).isoformat(timespec="seconds")
    return build_weekly_report(
        WeekInput(
            class_id=cid,
            student_id=sid,
            name=names[sid],
            window=window,
            runs=runs,
            catchup_in_window=_catchup_completed_in_week(school, cid, sid, window),
            generated_at=stamp,
        )
    )
