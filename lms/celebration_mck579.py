"""MCK-579: one-click announce Most Engaged winners and open the next month.

Closes the class's open award period, ranks attendance in the window, stores
winners in ``celebration_period_winners``, updates the public board, and
opens a new period at ``school_now()``. All writes for one announce run in
one ``BEGIN IMMEDIATE`` transaction per class batch.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Any

try:
    import celebration_periods as award_periods
except ImportError:
    from lms import celebration_periods as award_periods

try:
    from celebration import (
        AwardTallyStale,
        STAFF_COPY,
        COUNTED_SESSION_STATUSES,
        SETTING_HELD_CARDS,
        SETTING_PUBLIC_SNAPSHOT,
        WONDER_COPY,
        AwardTallyBusy,
        AwardTallyShared,
        _active_semester_id,
        _active_class_rows,
        _classes_on_dashboard,
        _class_running,
        _roster_row,
        _roster_token,
        _shared_courses,
        _student_fp,
        _write_announced_snapshot_cards,
        clear_public_celebration_memo,
        session_ranking_participation_points,
        shared_refusal,
        staff_award_periods,
        student_public_name,
        teacher_course_title,
    )
except ImportError:
    from lms.celebration import (  # type: ignore
        AwardTallyStale,
        STAFF_COPY,
        COUNTED_SESSION_STATUSES,
        SETTING_HELD_CARDS,
        SETTING_PUBLIC_SNAPSHOT,
        WONDER_COPY,
        AwardTallyBusy,
        AwardTallyShared,
        _active_semester_id,
        _active_class_rows,
        _classes_on_dashboard,
        _class_running,
        _roster_row,
        _roster_token,
        _shared_courses,
        _student_fp,
        _write_announced_snapshot_cards,
        clear_public_celebration_memo,
        session_ranking_participation_points,
        shared_refusal,
        staff_award_periods,
        student_public_name,
        teacher_course_title,
    )


MCK542_WINDOW_START = date(2026, 10, 21)
MIN_ANNOUNCE_DAYS = 7
ANNOUNCE_SHORT_WINDOW = (
    "This award window is shorter than seven days. Wait until more classes are saved, then try again."
)
MCK542_BLOCK_MESSAGE = (
    "Announce is blocked until attendance has been corrected for classes on or after Oct 21, 2026."
    " Run the MCK-542 fix from IT, then try again."
)
REPEAT_WINDOW_SECONDS = award_periods.REPEAT_WINDOW_SECONDS
GAP_PERIOD_START = datetime(2026, 10, 2)


@dataclass
class ClassPreview:
    """Dry-run or announce outcome for one class."""

    class_id: int
    course: str
    window_label: str
    window_start: str
    window_end: str
    winners: list[dict[str, Any]] = field(default_factory=list)
    tied: bool = False
    skipped_prior: int = 0
    empty: bool = False
    blocked: str = ""
    period_id: int = 0
    open_period_id: int = 0
    last_closed_period_id: int = 0


@dataclass
class _CommitClassWork:
    """Precomputed announce writes for one class (gather runs before the txn)."""

    preview: ClassPreview
    backfill: bool = False
    leaders0: list[dict[str, Any]] | None = None
    leaders_close: list[dict[str, Any]] = field(default_factory=list)


def _leaders_from_winners(winners: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Convert preview winner payloads to ranking rows for inserts."""
    return [
        {
            "class_id": int(w["class_id"]),
            "student_id": int(w["student_id"]),
            "name": str(w.get("name") or ""),
            "rank": int(w.get("rank") or 1),
        }
        for w in winners
    ]


def _class_has_award_periods(school: Any, semester_id: int, class_id: int) -> bool:
    """True when this class already has at least one award period row."""
    with school._lock:
        row = school.conn.execute(
            """
            SELECT 1 FROM celebration_award_periods
            WHERE semester_id = ? AND class_id = ?
            LIMIT 1
            """,
            (int(semester_id), int(class_id)),
        ).fetchone()
    return row is not None




def _snapshot_leaders_for_course(
    school: Any, course: str, class_id: int
) -> list[dict[str, Any]]:
    """Leaders from the frozen snapshot card for one course/class."""
    try:
        from celebration import _held_payload, _parse_snapshot, _resolve_ref  # noqa: PLC0415
    except ImportError:
        from lms.celebration import _held_payload, _parse_snapshot, _resolve_ref  # noqa: PLC0415

    leaders: list[dict[str, Any]] = []
    for payload in (
        _parse_snapshot(school.get_school_setting(SETTING_PUBLIC_SNAPSHOT, None)),
        _held_payload(school)[1],
    ):
        if not payload:
            continue
        for card in payload.get("cards") or []:
            if not isinstance(card, dict) or card.get("key") != "engaged":
                continue
            if str(card.get("course") or "") != str(course or ""):
                continue
            card_cid = int(card.get("class_id") or 0)
            if card_cid not in (0, int(class_id)):
                continue
            for ref in card.get("students") or []:
                if int(ref.get("class_id") or 0) != int(class_id):
                    continue
                row = _resolve_ref(school, ref)
                if row is None:
                    continue
                leaders.append(
                    {
                        "class_id": int(class_id),
                        "student_id": int(ref["student_id"]),
                        "name": student_public_name(row),
                        "rank": 1,
                    }
                )
            if leaders:
                return leaders
    return []


def _leaders_for_first_period_backfill(
    school: Any,
    *,
    semester_id: int,
    class_id: int,
    course: str,
    stats0: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """First synthetic period winners: snapshot/grants, else rank with no skip."""
    leaders = _snapshot_leaders_for_course(school, course, class_id)
    if leaders:
        return _leaders_from_winners(leaders)
    leaders_ranked, _ = rank_with_skip(school, stats0, set(), set())
    if leaders_ranked:
        return leaders_ranked
    return []


def _assert_announce_period_anchor(
    school: Any,
    conn: sqlite3.Connection,
    *,
    semester_id: int,
    class_id: int,
    expected_open_id: int,
    expected_last_closed_id: int,
) -> None:
    """Abort when another announce moved the period rows (MCK-579 concurrency)."""
    row = conn.execute(
        """
        SELECT id FROM celebration_award_periods
        WHERE semester_id = ? AND class_id = ? AND closed_at IS NULL
        ORDER BY id DESC LIMIT 1
        """,
        (int(semester_id), int(class_id)),
    ).fetchone()
    open_id = int(row[0]) if row else 0
    if int(expected_open_id) != open_id:
        raise AwardTallyStale(STAFF_COPY.get("announce_stale") or "Refresh and try again.")
    closed = award_periods.last_closed_period(school, int(semester_id), int(class_id))
    last_id = int(closed["id"]) if closed else 0
    if int(expected_last_closed_id) != last_id:
        raise AwardTallyStale(STAFF_COPY.get("announce_stale") or "Refresh and try again.")

def _prepare_commit_work(
    school: Any,
    *,
    semester_id: int,
    previews: list[ClassPreview],
    course_of: dict[int, str],
    first_day: date | None,
    now: datetime,
) -> list[_CommitClassWork]:
    """Rank and backfill outside ``BEGIN IMMEDIATE`` so game-show reads stay fast."""
    work: list[_CommitClassWork] = []
    for preview in previews:
        if preview.blocked:
            continue
        backfill = not _class_has_award_periods(school, semester_id, preview.class_id)
        leaders_close = _leaders_from_winners(preview.winners)
        leaders0: list[dict[str, Any]] | None = None
        if backfill:
            first_end = _first_period_window_end(school, first_day)
            first_start = (
                datetime.combine(first_day, datetime.min.time())
                if first_day
                else datetime(2026, 9, 8)
            )
            stats0 = gather_class_stats_for_window(
                school,
                preview.class_id,
                course_of.get(preview.class_id, preview.course),
                window_start=first_start,
                window_end=datetime.combine(
                    first_end or date(2026, 10, 1), datetime.max.time()
                ),
                period_id=0,
            )
            leaders0 = _leaders_for_first_period_backfill(
                school,
                semester_id=int(semester_id),
                class_id=int(preview.class_id),
                course=str(course_of.get(preview.class_id, preview.course)),
                stats0=stats0,
            )
        work.append(
            _CommitClassWork(
                preview=preview,
                backfill=backfill,
                leaders0=leaders0,
                leaders_close=leaders_close,
            )
        )
    return work



def mck542_correction_applied(school: Any) -> bool:
    """True when a non-reverted MCK-542 apply row exists."""
    try:
        with school._lock:
            row = school.conn.execute(
                """
                SELECT 1 FROM mck542_recompute_log
                WHERE reverted_at IS NULL
                LIMIT 1
                """
            ).fetchone()
    except sqlite3.OperationalError:
        return False
    return row is not None


def window_end_inclusive(end_dt: datetime) -> date:
    """Last school calendar day included in a window ending at ``end_dt``."""
    return award_periods.school_date(end_dt) or end_dt.date()


def window_span_days(start_dt: datetime, end_dt: datetime) -> int:
    """Inclusive school-day count between two wall-clock ends."""
    start = award_periods.school_date(start_dt) or start_dt.date()
    end = window_end_inclusive(end_dt)
    if end < start:
        return 0
    return (end - start).days + 1


def _catchup_session_ids(school: Any, class_id: int) -> set[int]:
    """Ended game sessions tied to catch-up (``~cu``) live runs for this class."""
    try:
        with school._lock:
            rows = school.conn.execute(
                """
                SELECT mgs_session_id FROM live_class_sessions
                WHERE class_id = ? AND mgs_session_id IS NOT NULL
                  AND run_key LIKE '%~cu%'
                """,
                (int(class_id),),
            ).fetchall()
    except sqlite3.OperationalError:
        return set()
    return {int(r["mgs_session_id"]) for r in rows if r["mgs_session_id"] is not None}


def gather_class_stats_for_window(
    school: Any,
    class_id: int,
    course: str,
    *,
    window_start: datetime,
    window_end: datetime,
    period_id: int = 0,
) -> list[dict[str, Any]]:
    """Rank inputs for one class within an inclusive award window.

    Present days count distinct meeting days with ``present`` on ended
    sessions in the window.     Points use adjusted participation column totals (dashboard cells, vote
    bonuses, Explore deltas). Catch-up runs and test
    sessions are excluded.
    """
    game = school.game
    start_day = award_periods.school_date(window_start) or window_start.date()
    end_day = window_end_inclusive(window_end)
    with game._lock:
        students = [
            dict(row)
            for row in game.conn.execute(
                "SELECT * FROM students WHERE class_id = ?", (int(class_id),)
            )
        ]
        sessions = [
            dict(row)
            for row in game.conn.execute(
                """
                SELECT s.id, s.starts_at, s.status,
                       (SELECT MAX(g.created_at) FROM games g
                        WHERE g.session_id = s.id) AS begun_at
                FROM sessions s
                WHERE s.class_id = ?
                ORDER BY s.starts_at ASC, s.id ASC
                """,
                (int(class_id),),
            )
        ]
        score_rows = [
            dict(row)
            for row in game.conn.execute(
                """
                SELECT ss.session_id, ss.student_id, ss.present, ss.points,
                       se.status AS session_status
                FROM session_scores ss
                JOIN sessions se ON se.id = ss.session_id
                JOIN students st ON st.id = ss.student_id
                WHERE se.class_id = ? AND st.class_id = se.class_id
                """,
                (int(class_id),),
            )
        ]
    try:
        test_ids = school.test_mgs_session_ids(class_id)
    except Exception:  # noqa: BLE001
        test_ids = set()
    catchup_ids = _catchup_session_ids(school, class_id)
    skip_sessions = test_ids | catchup_ids
    dash_cells: dict[str, dict[str, Any]] = {}
    for row in score_rows:
        if str(row.get("session_status") or "") not in COUNTED_SESSION_STATUSES:
            continue
        sid = int(row["session_id"])
        stid = int(row["student_id"])
        dash_cells[f"{sid}:{stid}"] = {
            "present": bool(int(row.get("present") or 0)),
            "points": float(row.get("points") or 0),
        }
    try:
        session_meta = school.participation_session_meta(int(class_id))
    except Exception:  # noqa: BLE001
        session_meta = {}
    session_days: dict[int, str] = {}
    counted: set[int] = set()
    for session in sessions:
        if str(session.get("status") or "") not in COUNTED_SESSION_STATUSES:
            continue
        sid = int(session["id"])
        if sid in skip_sessions:
            continue
        meeting = award_periods.school_date(session.get("starts_at"))
        if meeting is None:
            continue
        if meeting < start_day or meeting > end_day:
            if not award_periods.session_in_period(
                session.get("starts_at"),
                window_start.isoformat(),
                award_periods.server_local_to_school(session.get("begun_at")),
            ):
                continue
            meeting = award_periods.school_date(session.get("starts_at"))
            if meeting is None or meeting < start_day or meeting > end_day:
                continue
        counted.add(sid)
        session_days[sid] = meeting.isoformat()
    present_days: dict[int, set[str]] = {}
    points_by_student: dict[int, float] = {}
    for row in score_rows:
        if str(row.get("session_status") or "") not in COUNTED_SESSION_STATUSES:
            continue
        sid = int(row["session_id"])
        if sid not in counted:
            continue
        stid = int(row["student_id"])
        cell = dash_cells.get(f"{sid}:{stid}") or {}
        meta = session_meta.get(str(sid)) or {}
        pts = session_ranking_participation_points(
            school,
            int(class_id),
            stid,
            sid,
            dashboard_cell_points=float(cell.get("points") or row.get("points") or 0),
            session_score_points=float(row.get("points") or 0),
            run_key=str(meta.get("run_key") or "") or None,
            live_module=str(meta.get("live_module") or "") or None,
        )
        points_by_student[stid] = points_by_student.get(stid, 0.0) + float(pts)
        day = session_days.get(sid)
        if day and int(row.get("present") or 0) == 1:
            present_days.setdefault(stid, set()).add(day)
    stats: list[dict[str, Any]] = []
    for student in students:
        if int(student.get("is_test_student") or 0):
            continue
        stid = int(student["id"])
        stats.append(
            {
                "class_id": int(class_id),
                "student_id": stid,
                "name": student_public_name(student),
                "course": course,
                "present": len(present_days.get(stid, set())),
                "session_count": len({session_days[s] for s in counted if s in session_days}),
                "points": round(points_by_student.get(stid, 0.0), 1),
                "period_id": int(period_id),
                "period_start": window_start.isoformat(),
            }
        )
    return stats


def prior_engaged_for_class(
    school: Any, semester_id: int, class_id: int
) -> tuple[set[int], set[str]]:
    """Student ids and row_uids who already won Most Engaged in this course.

    Winners in other courses are ignored. School-wide roster linking is a
    later follow-up.
    """
    keys: set[tuple[int, int]] = set()
    cid = int(class_id)
    try:
        with school._lock:
            for row in school.conn.execute(
                """
                SELECT w.class_id, w.student_id
                FROM celebration_period_winners w
                WHERE w.semester_id = ? AND w.class_id = ? AND w.award_key = 'engaged'
                """,
                (int(semester_id), cid),
            ):
                keys.add((int(row["class_id"]), int(row["student_id"])))
            prefix = f"engaged:{int(semester_id)}:"
            for row in school.conn.execute(
                """
                SELECT class_id, student_id FROM avatar_reward_grants
                WHERE source = 'engaged' AND class_id = ? AND source_ref LIKE ? || '%'
                """,
                (cid, prefix),
            ):
                keys.add((int(row["class_id"]), int(row["student_id"])))
    except sqlite3.OperationalError:
        pass
    try:
        from celebration import _held_payload, _parse_snapshot, _resolve_ref  # noqa: PLC0415

        raw_snap = school.get_school_setting(SETTING_PUBLIC_SNAPSHOT, None)
        snap = _parse_snapshot(raw_snap)
        for payload in (snap, _held_payload(school)[1]):
            cards = (payload or {}).get("cards") or []
            for card in cards:
                if not isinstance(card, dict) or card.get("key") != "engaged":
                    continue
                if int(card.get("class_id") or 0) not in (0, cid):
                    continue
                for ref in card.get("students") or []:
                    if int(ref.get("class_id") or 0) != cid:
                        continue
                    if _resolve_ref(school, ref) is not None:
                        keys.add((int(ref["class_id"]), int(ref["student_id"])))
    except Exception:  # noqa: BLE001
        pass
    student_ids: set[int] = set()
    row_uids: set[str] = set()
    for key_cid, sid in keys:
        if int(key_cid) != cid:
            continue
        student_ids.add(int(sid))
        row = _roster_row(school, cid, int(sid))
        token = _roster_token(row)
        if token:
            row_uids.add(str(token))
    return student_ids, row_uids


def _stat_is_skipped(
    school: Any, stat: dict[str, Any], skip_ids: set[int], skip_uids: set[str]
) -> bool:
    """True when this roster row already won Most Engaged in this course."""
    sid = int(stat["student_id"])
    if sid in skip_ids:
        return True
    row = _roster_row(school, int(stat["class_id"]), sid)
    token = _roster_token(row)
    return bool(token and token in skip_uids)


def rank_with_skip(
    school: Any,
    stats: list[dict[str, Any]],
    skip_ids: set[int],
    skip_uids: set[str],
) -> tuple[list[dict[str, Any]], int]:
    """Most Engaged leaders, walking down tiers when the top tier is skipped.

    Returns:
        Leaders (possibly tied) and how many prior winners were skipped.
    """
    pool = [s for s in stats if s["present"] > 0 or s["points"] > 0]
    if not pool:
        return [], 0
    skipped = 0
    ranked = sorted(pool, key=lambda s: (-s["present"], -s["points"], s["name"]))
    tier_values = sorted({(s["present"], s["points"]) for s in ranked}, reverse=True)
    for present, points in tier_values:
        tier = [s for s in ranked if (s["present"], s["points"]) == (present, points)]
        kept = [
            s
            for s in tier
            if not _stat_is_skipped(school, s, skip_ids, skip_uids)
        ]
        skipped += len(tier) - len(kept)
        if kept:
            return sorted(
                kept, key=lambda s: (s["name"].lower(), int(s["student_id"]))
            ), skipped
    return [], skipped


def _needs_mck542_block(window_start: datetime, window_end: datetime) -> bool:
    """True when the window touches Oct 21, 2026 or later."""
    start_day = award_periods.school_date(window_start) or window_start.date()
    end_day = window_end_inclusive(window_end)
    return end_day >= MCK542_WINDOW_START or start_day >= MCK542_WINDOW_START


def _backfill_needed(school: Any, semester_id: int, class_id: int) -> bool:
    return not award_periods.all_period_rows(school, semester_id, class_id)


def _window_for_open_row(
    school: Any,
    class_id: int,
    open_row: dict[str, Any] | None,
    *,
    first_day: date | None,
    now: datetime,
) -> tuple[datetime, datetime]:
    """Inclusive ranking window for the period being closed."""
    if open_row:
        start = award_periods._wall(open_row.get("starts_at"))
        if start is None and first_day:
            start = datetime.combine(first_day, datetime.min.time())
        if start is None:
            start = GAP_PERIOD_START
        return start, now
    # Implicit period before any row: first semester slice, or gap after Oct 1.
    now_day = award_periods.school_date(now.isoformat()) or now.date()
    first_end = _first_period_window_end(school, first_day)
    if _backfill_needed(school, _active_semester_id(school) or 0, class_id):
        if first_day and first_end is not None and now_day <= first_end:
            start = datetime.combine(first_day, datetime.min.time())
            return start, now
        return GAP_PERIOD_START, now
    start = datetime.combine(first_day, datetime.min.time()) if first_day else GAP_PERIOD_START
    return start, now


def _first_period_window_end(school: Any, first_day: date | None) -> date | None:
    return award_periods.first_period_end(school, first_day)


def preview_announce_classes(
    school: Any,
    *,
    teacher_user_id: int,
    class_id: int | None = None,
) -> dict[str, Any]:
    """Dry-run the announce click (same ranking, no writes)."""
    return _announce_impl(
        school,
        teacher_user_id=teacher_user_id,
        class_id=class_id,
        dry_run=True,
    )


def announce_award_winners(
    school: Any,
    *,
    teacher_user_id: int,
    class_id: int | None = None,
) -> dict[str, Any]:
    """Close, rank, store winners, and open the next period (MCK-579)."""
    return _announce_impl(
        school,
        teacher_user_id=teacher_user_id,
        class_id=class_id,
        dry_run=False,
    )


def _announce_impl(
    school: Any,
    *,
    teacher_user_id: int,
    class_id: int | None,
    dry_run: bool,
) -> dict[str, Any]:
    semester_id = _active_semester_id(school)
    if semester_id is None:
        raise ValueError("There is no active semester.")
    mine = {int(cls["id"]): cls for cls in _classes_on_dashboard(school, int(teacher_user_id))}
    if class_id is not None:
        if int(class_id) not in mine:
            raise PermissionError("That class is not yours.")
        targets = [int(class_id)]
    else:
        targets = sorted(mine)
    if not targets:
        raise ValueError("You have no classes this semester.")
    course_of = {int(row["class_id"]): str(row["course"]) for row in _active_class_rows(school)}
    shared = _shared_courses(school, int(teacher_user_id), targets)
    skipped: list[dict[str, Any]] = []
    if shared:
        shared_upper = {c.upper() for c in shared}
        keep = [c for c in targets if str(course_of.get(c) or "").upper() not in shared_upper]
        if class_id is not None or not keep:
            raise AwardTallyShared(shared_refusal(list(shared)))
        skipped = [
            {"class_id": c, "course": course_of.get(c) or ""} for c in targets if c not in keep
        ]
        targets = keep
    busy = [cid for cid in targets if _class_running(school, cid)]
    if busy:
        raise AwardTallyBusy("A class is running. Save or end it, then try again.")

    semester = school.get_active_semester()
    first_day = award_periods.semester_first_day(semester)
    now = award_periods.school_now()
    mck542_ok = mck542_correction_applied(school)
    previews: list[ClassPreview] = []
    blocked_any = False

    for cid in targets:
        course = teacher_course_title(school, mine[cid])
        open_row = award_periods.current_periods(school, semester_id).get(cid)
        if not dry_run:
            reuse = _recent_announce_reuse(school, semester_id, cid, now)
            if reuse:
                closed = reuse["closed"]
                win_start = award_periods._wall(closed.get("starts_at")) or GAP_PERIOD_START
                win_end = award_periods._wall(closed.get("closed_at")) or now
                label = award_periods.period_label(
                    award_periods.school_date(win_start.isoformat()),
                    window_end_inclusive(win_end),
                    WONDER_COPY,
                )
                previews.append(
                    ClassPreview(
                        class_id=cid,
                        course=course,
                        window_label=label,
                        window_start=win_start.isoformat(),
                        window_end=win_end.isoformat(),
                        period_id=int(closed.get("id") or 0),
                        open_period_id=int((reuse.get("open") or {}).get("id") or 0),
                        last_closed_period_id=int(closed.get("id") or 0),
                    )
                )
                continue
        win_start, win_end = _window_for_open_row(
            school, cid, open_row, first_day=first_day, now=now
        )
        label = award_periods.period_label(
            award_periods.school_date(win_start.isoformat()),
            window_end_inclusive(win_end),
            WONDER_COPY,
        )
        blocked = ""
        if window_span_days(win_start, win_end) < MIN_ANNOUNCE_DAYS:
            blocked = ANNOUNCE_SHORT_WINDOW
        elif _needs_mck542_block(win_start, win_end) and not mck542_ok:
            blocked = MCK542_BLOCK_MESSAGE
        if blocked:
            blocked_any = True
            previews.append(
                ClassPreview(
                    class_id=cid,
                    course=course,
                    window_label=label,
                    window_start=win_start.isoformat(),
                    window_end=win_end.isoformat(),
                    blocked=blocked,
                )
            )
            continue

        closed_anchor = award_periods.last_closed_period(school, semester_id, cid)
        last_closed_id = int(closed_anchor.get("id") or 0) if closed_anchor else 0
        open_period_id = int(open_row.get("id") or 0) if open_row else 0
        skip_student_ids, skip_row_uids = prior_engaged_for_class(
            school, int(semester_id), cid
        )
        stats = gather_class_stats_for_window(
            school,
            cid,
            str(course_of.get(cid) or course),
            window_start=win_start,
            window_end=win_end,
            period_id=int(open_row.get("id") or 0) if open_row else 0,
        )
        leaders, skipped_n = rank_with_skip(
            school, stats, skip_student_ids, skip_row_uids
        )
        empty = not leaders and not any(s["present"] or s["points"] for s in stats)
        winner_rows = [
            {
                "class_id": int(s["class_id"]),
                "student_id": int(s["student_id"]),
                "name": s["name"],
                "rank": 1,
            }
            for s in leaders
        ]
        previews.append(
            ClassPreview(
                class_id=cid,
                course=course,
                window_label=label,
                window_start=win_start.isoformat(),
                window_end=win_end.isoformat(),
                winners=winner_rows,
                tied=len(leaders) > 1,
                skipped_prior=skipped_n,
                empty=empty,
                open_period_id=open_period_id,
                last_closed_period_id=last_closed_id,
            )
        )

    if dry_run:
        return {
            "previews": [_preview_dict(p) for p in previews],
            "skipped": skipped,
            "blocked": blocked_any,
        }

    if blocked_any:
        raise ValueError(previews[0].blocked or MCK542_BLOCK_MESSAGE)

    written = _commit_announce(
        school,
        semester_id=int(semester_id),
        teacher_user_id=int(teacher_user_id),
        previews=previews,
        course_of=course_of,
        first_day=first_day,
        now=now,
    )
    clear_public_celebration_memo()
    return {
        "previews": [_preview_dict(p) for p in previews],
        "periods": written,
        "skipped": skipped,
        "classes": staff_award_periods(school, int(teacher_user_id)),
    }


def _preview_dict(preview: ClassPreview) -> dict[str, Any]:
    winners = sorted(
        preview.winners,
        key=lambda w: str(w.get("name") or "").lower(),
    )
    return {
        "class_id": preview.class_id,
        "course": preview.course,
        "window_label": preview.window_label,
        "window_start": preview.window_start,
        "window_end": preview.window_end,
        "winners": winners,
        "tied": preview.tied,
        "skipped_prior": preview.skipped_prior,
        "empty": preview.empty,
        "blocked": preview.blocked,
        "period_id": preview.period_id,
    }


def _recent_announce_reuse(
    school: Any, semester_id: int, class_id: int, now: datetime
) -> dict[str, Any] | None:
    """Reuse the last close when it landed inside the repeat window."""
    closed = award_periods.last_closed_period(school, semester_id, class_id)
    open_row = award_periods.current_periods(school, semester_id).get(class_id)
    if not closed or not open_row:
        return None
    try:
        closed_at = datetime.fromisoformat(str(closed.get("closed_at") or ""))
        created = datetime.fromisoformat(str(open_row.get("created_at") or ""))
    except ValueError:
        return None
    if closed_at.tzinfo is None:
        closed_at = closed_at.replace(tzinfo=timezone.utc)
    if created.tzinfo is None:
        created = created.replace(tzinfo=timezone.utc)
    ref = datetime.now(timezone.utc)
    wall_recent = (
        abs((ref - closed_at).total_seconds()) < REPEAT_WINDOW_SECONDS
        and abs((ref - created).total_seconds()) < REPEAT_WINDOW_SECONDS
    )
    open_start = award_periods._wall(open_row.get("starts_at"))
    school_anchor = now.replace(tzinfo=None) if now.tzinfo else now
    school_recent = (
        open_start is not None
        and abs((school_anchor - open_start).total_seconds()) < REPEAT_WINDOW_SECONDS
    )
    if wall_recent and school_recent:
        return {"closed": closed, "open": open_row, "reused": True}
    return None


def _commit_announce(
    school: Any,
    *,
    semester_id: int,
    teacher_user_id: int,
    previews: list[ClassPreview],
    course_of: dict[int, str],
    first_day: date | None,
    now: datetime,) -> list[dict[str, Any]]:
    """Write periods, winners, snapshot cards, and grants in one transaction."""
    stamp = now.replace(microsecond=0).isoformat()
    utc_now = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    opened: list[dict[str, Any]] = []
    commit_work = _prepare_commit_work(
        school,
        semester_id=semester_id,
        previews=previews,
        course_of=course_of,
        first_day=first_day,
        now=now,
    )
    with school._lock:
        conn = school.conn
        began = not conn.in_transaction
        if began:
            conn.execute("BEGIN IMMEDIATE")
        try:
            for item in commit_work:
                preview = item.preview
                reuse = _recent_announce_reuse(
                    school, int(semester_id), int(preview.class_id), now
                )
                if reuse:
                    opened.append({**reuse["open"], "reused": True})
                    preview.period_id = int(reuse["closed"]["id"])
                    continue
                _assert_announce_period_anchor(
                    school,
                    conn,
                    semester_id=int(semester_id),
                    class_id=int(preview.class_id),
                    expected_open_id=int(preview.open_period_id),
                    expected_last_closed_id=int(preview.last_closed_period_id),
                )
                backfill = item.backfill
                leaders0 = item.leaders0 or []
                leaders_close = item.leaders_close
                closed_period_ids: list[int] = []

                if backfill:
                    first_end = _first_period_window_end(school, first_day)
                    first_start = (
                        datetime.combine(first_day, datetime.min.time())
                        if first_day
                        else datetime(2026, 9, 8)
                    )
                    cur = conn.execute(
                        """
                        INSERT INTO celebration_award_periods
                            (semester_id, class_id, starts_at, created_by_user_id, created_at,
                             closed_at, window_end, closed_by_user_id)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            semester_id,
                            preview.class_id,
                            first_start.isoformat(),
                            teacher_user_id,
                            utc_now,
                            utc_now,
                            (first_end or date(2026, 10, 1)).isoformat(),
                            teacher_user_id,
                        ),
                    )
                    pid0 = int(cur.lastrowid)
                    closed_period_ids.append(pid0)
                    _insert_winners(
                        school, conn, pid0, semester_id, preview.class_id, leaders0, utc_now
                    )

                open_row = conn.execute(
                    """
                    SELECT id, starts_at FROM celebration_award_periods
                    WHERE semester_id = ? AND class_id = ? AND closed_at IS NULL
                    ORDER BY id DESC LIMIT 1
                    """,
                    (semester_id, preview.class_id),
                ).fetchone()
                open_row = dict(open_row) if open_row else None
                close_id = int(open_row["id"]) if open_row else None
                if close_id is None and not backfill:
                    win_start = award_periods._wall(preview.window_start) or GAP_PERIOD_START
                    cur = conn.execute(
                        """
                        INSERT INTO celebration_award_periods
                            (semester_id, class_id, starts_at, created_by_user_id, created_at)
                        VALUES (?, ?, ?, ?, ?)
                        """,
                        (
                            semester_id,
                            preview.class_id,
                            win_start.isoformat(),
                            teacher_user_id,
                            utc_now,
                        ),
                    )
                    close_id = int(cur.lastrowid)
                elif close_id is None and backfill:
                    win_start = GAP_PERIOD_START
                    cur = conn.execute(
                        """
                        INSERT INTO celebration_award_periods
                            (semester_id, class_id, starts_at, created_by_user_id, created_at)
                        VALUES (?, ?, ?, ?, ?)
                        """,
                        (
                            semester_id,
                            preview.class_id,
                            win_start.isoformat(),
                            teacher_user_id,
                            utc_now,
                        ),
                    )
                    close_id = int(cur.lastrowid)

                leaders = leaders_close
                conn.execute(
                    """
                    UPDATE celebration_award_periods
                    SET closed_at = ?, window_end = ?, closed_by_user_id = ?
                    WHERE id = ? AND closed_at IS NULL
                    """,
                    (
                        utc_now,
                        window_end_inclusive(now).isoformat(),
                        teacher_user_id,
                        int(close_id),
                    ),
                )
                closed_period_ids.append(int(close_id))
                _insert_winners(
                    school, conn, int(close_id), semester_id, preview.class_id, leaders, utc_now
                )
                preview.period_id = int(close_id)

                cur = conn.execute(
                    """
                    INSERT INTO celebration_award_periods
                        (semester_id, class_id, starts_at, created_by_user_id, created_at)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (semester_id, preview.class_id, stamp, teacher_user_id, utc_now),
                )
                new_row = {
                    "id": int(cur.lastrowid),
                    "class_id": preview.class_id,
                    "starts_at": stamp,
                    "created_at": utc_now,
                    "created_by_user_id": teacher_user_id,
                    "reused": False,
                }
                opened.append(new_row)
                if not backfill:
                    for pid in closed_period_ids:
                        _sync_grants_for_period(
                            school, conn, semester_id, preview.class_id, pid
                        )

            _write_announced_snapshot_cards(school, previews)
            if began:
                conn.execute("COMMIT")
            else:
                conn.commit()
        except BaseException:
            if began and conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
    return opened


def _insert_winners(
    school: Any,
    conn: sqlite3.Connection,
    period_id: int,
    semester_id: int,
    class_id: int,
    leaders: list[dict[str, Any]],
    created_at: str,
) -> None:
    """Persist winner rows for one closed period."""
    for leader in leaders:
        row = _roster_row(school, class_id, leader["student_id"])
        if row is None:
            continue
        fp = _student_fp(
            school, class_id, int(leader["student_id"]), _roster_token(row)
        )
        conn.execute(
            """
            INSERT OR IGNORE INTO celebration_period_winners
                (period_id, class_id, semester_id, student_id, award_key, rank, fp, created_at)
            VALUES (?, ?, ?, ?, 'engaged', ?, ?, ?)
            """,
            (
                int(period_id),
                int(class_id),
                int(semester_id),
                int(leader["student_id"]),
                int(leader.get("rank") or 1),
                fp,
                created_at,
            ),
        )


def _sync_grants_for_period(
    school: Any,
    conn: sqlite3.Connection,
    semester_id: int,
    class_id: int,
    period_id: int,
) -> None:
    """INSERT OR IGNORE engaged grants for announced winners."""
    from celebration import _freeze_epoch  # noqa: PLC0415

    epoch = _freeze_epoch(school) or "-"
    course = ""
    for row in _active_class_rows(school):
        if int(row["class_id"]) == int(class_id):
            course = str(row["course"])
            break
    rows = conn.execute(
        """
        SELECT student_id FROM celebration_period_winners
        WHERE period_id = ? AND award_key = 'engaged'
        """,
        (int(period_id),),
    ).fetchall()
    for row in rows:
        ref = f"engaged:{semester_id}:{epoch}:{course}:p{int(period_id)}"
        conn.execute(
            """
            INSERT OR IGNORE INTO avatar_reward_grants
                (class_id, student_id, source, source_ref, status, avatar_key, created_at)
            VALUES (?, ?, 'engaged', ?, 'pending', NULL, ?)
            """,
            (
                int(class_id),
                int(row["student_id"]),
                ref,
                datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
            ),
        )


def scrub_celebration_storage_for_deleted_students(
    school: Any, class_id: int, student_ids: list[int]
) -> None:
    """Remove deleted students from snapshot and held Most Engaged cards."""
    ids = {int(x) for x in student_ids or [] if int(x) > 0}
    if not ids:
        return
    cid = int(class_id)
    try:
        from celebration import (  # noqa: PLC0415
            SETTING_HELD_CARDS,
            SETTING_PUBLIC_SNAPSHOT,
            _held_payload,
            _parse_snapshot,
            _prune_cards,
            _write_held,
            clear_public_celebration_memo,
        )
    except ImportError:  # ``lms`` package import
        from lms.celebration import (
            SETTING_HELD_CARDS,
            SETTING_PUBLIC_SNAPSHOT,
            _held_payload,
            _parse_snapshot,
            _prune_cards,
            _write_held,
            clear_public_celebration_memo,
        )

    import json  # noqa: PLC0415

    changed = False
    for setting, load in (
        (SETTING_PUBLIC_SNAPSHOT, _parse_snapshot),
        (SETTING_HELD_CARDS, lambda raw: _held_payload(school)[1]),
    ):
        if setting == SETTING_PUBLIC_SNAPSHOT:
            raw = school.get_school_setting(setting, None)
            payload = load(raw)
        else:
            raw, payload = _held_payload(school)
        if not payload:
            continue
        cards = list(payload.get("cards") or [])
        patched: list[dict] = []
        touched = False
        for card in cards:
            if not isinstance(card, dict):
                touched = True
                continue
            refs = list(card.get("students") or [])
            kept = [
                ref
                for ref in refs
                if not (
                    int(ref.get("class_id") or 0) == cid
                    and int(ref.get("student_id") or 0) in ids
                )
            ]
            if len(kept) != len(refs):
                touched = True
                card = {**card, "students": kept}
            patched.append(card)
        pruned, pruned_changed = _prune_cards(school, patched)
        if not touched and not pruned_changed:
            continue
        changed = True
        text = json.dumps({**payload, "cards": pruned})
        if setting == SETTING_HELD_CARDS:
            _write_held(school, raw, pruned)
        elif raw is None:
            school.add_school_setting_if_missing(setting, text)
        else:
            school.compare_and_set_school_setting(setting, raw, text)
    if changed:
        clear_public_celebration_memo()


def purge_class_celebration_settings(school: Any, class_ids: set[int]) -> None:
    """Drop snapshot and held cards for deleted classes (MCK-579)."""
    if not class_ids:
        return
    targets = {int(x) for x in class_ids if int(x) > 0}
    from celebration import _held_payload, _parse_snapshot  # noqa: PLC0415

    def _card_class_id(card: dict) -> int:
        cid = int(card.get("class_id") or 0)
        if cid:
            return cid
        for ref in card.get("students") or []:
            if int(ref.get("class_id") or 0) in targets:
                return int(ref["class_id"])
        return 0

    for setting, parser in (
        (SETTING_PUBLIC_SNAPSHOT, _parse_snapshot),
        (SETTING_HELD_CARDS, lambda raw: (_held_payload(school)[1] if raw else None)),
    ):
        raw = school.get_school_setting(setting, None)
        payload = parser(raw) if setting == SETTING_PUBLIC_SNAPSHOT else _held_payload(school)[1]
        if not payload:
            continue
        kept = []
        changed = False
        for card in payload.get("cards") or []:
            if not isinstance(card, dict):
                changed = True
                continue
            if _card_class_id(card) in targets:
                changed = True
                continue
            kept.append(card)
        if changed:
            import json  # noqa: PLC0415

            school.set_school_setting(setting, json.dumps({**payload, "cards": kept}))