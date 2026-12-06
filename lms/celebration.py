"""Staff and public celebration helpers for ``alc.mckenzian.com#celebrations``.

Ranking and the teacher-picked Shoutout setting live here. The public page
asks ``public_celebration_board`` for filled cards only.

Cards:

* **Shoutout** — teacher-picked Codename (school setting)
* **Most Engaged** — one card per class in ``ENGAGED_COURSES``: most
  distinct class days present, then participation points; ties list every
  tied student

MCK-118 freeze: while ``celebrations_frozen()`` is True (env
``CELEBRATIONS_FROZEN``, default on) the public Most Engaged cards freeze
*who* won, not their names. The snapshot (school setting
``SETTING_PUBLIC_SNAPSHOT``) stores each winner's ``class_id``,
``student_id`` and a fingerprint of the roster row. Names are looked up
live on every read, so a Codename change or a roster delete still reaches
the public page within the 60 s memo. The ranking code is unchanged.

The fingerprint is an HMAC keyed by the app secret (``FLASK_SECRET_KEY``),
so a copy of the database alone cannot be used to guess a deleted
student's Codename. Refs that no longer resolve to a live student are
pruned from the stored snapshot; a card whose winners are all gone stays
as an empty placeholder so it is not refilled with a new winner.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import time
import unicodedata
import uuid
from datetime import date, datetime, timedelta, timezone
from threading import Lock
from typing import Any

try:
    import celebration_periods as award_periods
except ImportError:  # ``lms`` package import
    from lms import celebration_periods as award_periods

try:
    from gradebook import session_meeting_date
except ImportError:  # ``lms`` package import
    from lms.gradebook import session_meeting_date

SETTING_FEATURED_AWARD = "celebration_featured_award"
# MCK-116: identity of the current Shoutout, ``{class_id, student_id, fp,
# featured_at}``. Its own setting, so a rollback build that rewrites
# SETTING_FEATURED_AWARD without these keys cannot drop them (the same
# Shoutout keeps one reward key), and ``fp`` stops a reused ``students.id``
# from inheriting the Shoutout.
SETTING_FEATURED_AWARD_ID = "celebration_featured_award_id"
# Section codes (``section_code``) that each get their own Most Engaged card.
ENGAGED_COURSES: tuple[str, ...] = ("MCR3U", "MCR3U-2", "MCF3M")
PUBLIC_BOARD_TTL_SECONDS = 60.0

# MCK-118: the one switch for the public board is the env var
# ``CELEBRATIONS_FROZEN``. Unset (the default) or any value other than
# 0/false/no/off keeps Most Engaged frozen. ``CELEBRATIONS_FROZEN=0`` serves
# the live ranking, as before the freeze. Turning it off marks the stored
# snapshot stale, so turning it back on takes a fresh one.
CELEBRATIONS_FROZEN_ENV = "CELEBRATIONS_FROZEN"
CELEBRATIONS_FROZEN_DEFAULT = True
# JSON ``{"version", "semester_id", "epoch", "kid", "taken_at", "cards"}``.
# Each card keeps every tied winner as ``{class_id, student_id, fp}``. No
# names. ``fp`` is an HMAC under the app secret; ``kid`` identifies that key
# (an HMAC of a constant, not the key). A snapshot is only used for the
# semester, freeze epoch, and key it was taken with.
SETTING_PUBLIC_SNAPSHOT = "celebration_public_snapshot"
# Freeze epoch. Changes each time the board is seen unfrozen.
SETTING_FREEZE_EPOCH = "celebration_freeze_epoch"
# v3: keyed HMAC fingerprints plus ``kid``. v2 rows (unsalted sha256) and
# older are retaken like any other old format.
SNAPSHOT_VERSION = 3
# Same env var and dev default as ``create_app``'s ``app.secret_key``. Used
# only when no app bound its secret (scripts that open SchoolDB directly).
SECRET_KEY_ENV = "FLASK_SECRET_KEY"
SECRET_KEY_DEV_DEFAULT = "lloves-dev-secret-change-me"
# Domain separation: the fingerprint key is derived, never the raw secret.
_FP_KEY_CONTEXT = b"lloves:celebration-fp:v1"
_KID_MESSAGE = b"lloves:celebration-fp:key-id"

# Every user-visible celebrations string. Wonder replaces these placeholders.
WONDER_COPY: dict[str, str] = {
    "page_title": "Celebrations",  # Wonder copy slot
    # MCK-78 Wonder copy for the three keys #178 kept. Copy pending Shawn.
    "empty_board": "No shout-outs yet. The first one's up for grabs.",  # Wonder copy slot
    "coming_soon_line": "Shout-outs are on their way.",  # Wonder copy slot
    "coming_soon_sub": "Good work deserves a spotlight. We're still setting up the lights.",  # Wonder copy slot
    "award_title": "Shoutout",  # Wonder copy slot
    "engaged_title": "Most Engaged",  # Wonder copy slot
    # MCK-133 award timeframe on each Most Engaged card (Wonder v1 format:
    # "Sep 8 – Oct 1, 2026" closed, "Since Oct 2" current).
    "period_range": "{start} – {end}",  # Wonder copy slot
    "period_since": "Since {start}",  # Wonder copy slot (no year, Wonder v1)
    "period_through": "Through {end}",  # Wonder copy slot (no semester day 1)
    "period_unknown": "This semester",  # Wonder copy slot (last-resort label)
    "period_day": "{day}",  # Wonder copy slot (a one-day period)
}

# MCK-133 staff-only strings (kept out of the public ``copy`` payload).
STAFF_COPY: dict[str, str] = {
    # Per-class award period line on the staff page, in Wonder v1 style
    # (Wonder's file has no line for it). Same dates as the public card:
    # when the course's card is from the class's current period, the line
    # uses the card's own label (MCK-160 LOW-12).
    "staff_period_first": "{label}",  # Wonder copy slot
    "staff_period_first_ended": "{label}. Ended. Announce winners to count new classes.",  # Wonder copy slot
    "staff_period_new": "{since}",  # Wonder copy slot
    "staff_period_new_board": "{since}. The board shows {board} until there's a new winner.",  # Wonder copy slot
    # Appended (after the line's own text) for a course whose card also
    # covers another teacher's class: Start fresh is not offered (MED-4).
    "staff_period_shared": "{line}. Announce isn't available for courses shared with another teacher.",  # Wonder copy slot
    # Start fresh refused: the course card covers another teacher's class.
    "start_fresh_shared": "Couldn't announce winners. {courses} is shared with another teacher's class. Nothing changed.",  # Wonder copy slot
    "start_fresh_shared_many": "Couldn't announce winners. {courses} are shared with other teachers' classes. Nothing changed.",  # Wonder copy slot
    # MCK-160 LOW-10: every course this teacher has is shared.
    "start_fresh_all_shared": "Announce isn't available: all your courses are shared with another teacher.",  # Wonder copy slot
    # MCK-160 LOW-11: an unexpected server error (always sent as JSON).
    "start_fresh_failed": "Couldn't start fresh. Try again.",  # Wonder copy slot
    # MCK-579: monthly announce (Wonder placeholder copy).
    "staff_announced_panel": "On the public board until you announce next month.",  # Wonder copy slot
    "staff_period_running": "{since} — attendance counts toward the next announce.",  # Wonder copy slot
    "announce_stale": "Another announce finished while this one was loading. Refresh the page and try again.",  # Wonder copy slot
    "announce_failed": "Couldn't announce winners. Try again.",  # Wonder copy slot
}

ANNOUNCE_FAILED = STAFF_COPY["announce_failed"]
START_FRESH_FAILED = ANNOUNCE_FAILED



def course_list(courses: list[str]) -> str:
    """``MCR3U``, ``MCR3U and SBI3U``, ``MCF3M, MCR3U and SBI3U``."""
    names = [str(c) for c in courses if str(c)]
    if len(names) <= 1:
        return "".join(names)
    return f"{', '.join(names[:-1])} and {names[-1]}"


def shared_refusal(courses: list[str]) -> str:
    """The 409 text for shared courses, singular or plural (MCK-160)."""
    key = "start_fresh_shared" if len(courses) <= 1 else "start_fresh_shared_many"
    return STAFF_COPY[key].format(courses=course_list(courses))

_public_board_lock = Lock()
_public_board_memo: dict[str, Any] = {
    "school_id": None,
    "at": 0.0,
    "payload": None,
}


def student_public_name(row: dict[str, Any]) -> str:
    """Codename first; never a legal last name on the public board.

    Args:
        row: Game-show ``students`` row.

    Returns:
        Display string for the celebration cards.
    """
    for key in ("codename", "first_name"):
        value = str(row.get(key) or "").strip()
        if value:
            return value
    return "Student"


def public_student_label(row: dict[str, Any], course: str) -> str:
    """Public card name: Codename, else first name, else a course placeholder.

    Matches ``student_public_name`` when a Codename or first name is set.
    A blank Codename and a blank first name become ``A student in <course>``.
    Last names are never read.

    Args:
        row: Game-show ``students`` row.
        course: Section code used only for the blank-name placeholder.

    Returns:
        Name safe to show on the public board.
    """
    if str(row.get("codename") or "").strip() or str(row.get("first_name") or "").strip():
        return student_public_name(row)
    course_code = str(course or "").strip()
    if course_code:
        return f"A student in {course_code}"
    return "A student"


# Letters NFKD does not split into base + accent.
_FOLD_EXTRA = str.maketrans(
    {"đ": "d", "ð": "d", "ł": "l", "ø": "o", "æ": "ae", "œ": "oe", "ħ": "h", "ı": "i", "þ": "th"}
)
# Apostrophe look-alikes typed by phones and word processors. Folded to
# ``'`` before NFKD (which would turn ``´`` into a space plus an accent).
_FOLD_APOSTROPHES = str.maketrans(
    {
        "\u2019": "'",  # ’ right single quotation mark (iOS/macOS smart quote)
        "\u2018": "'",  # ‘ left single quotation mark
        "\u201b": "'",  # ‛ single high-reversed-9 quotation mark
        "\u02bc": "'",  # ʼ modifier letter apostrophe
        "\u02bb": "'",  # ʻ modifier letter turned comma (ʻokina)
        "\u2032": "'",  # ′ prime
        "\u00b4": "'",  # ´ acute accent used as an apostrophe
        "\u0060": "'",  # ` grave accent used as an apostrophe
        "\uff07": "'",  # ＇ fullwidth apostrophe
    }
)


def name_sort_key(name: str) -> tuple[str, str]:
    """Sort key that files accented names with their base letter.

    "Élodie" sorts among the Es and "Łukasz" among the Ls: casefold, fold
    apostrophe look-alikes (``’``, ``ʼ``, ``´``...) to ``'`` so "O’Brien"
    sorts with "O'Brien", NFKD, drop combining marks, then map the few
    letters NFKD leaves alone.

    Args:
        name: Display name.

    Returns:
        ``(folded, casefolded)``; the second part breaks folded ties.
    """
    text = str(name or "").casefold()
    folded = "".join(
        ch
        for ch in unicodedata.normalize("NFKD", text.translate(_FOLD_APOSTROPHES))
        if not unicodedata.combining(ch)
    ).translate(_FOLD_EXTRA)
    return folded, text


def _empty_card(key: str, title: str, kicker: str, waiting: str) -> dict[str, Any]:
    """Return a card payload with no winner yet."""
    return {
        "key": key,
        "title": title,
        "kicker": kicker,
        "waiting": waiting,
        "name": "",
        "detail": "",
        "course": "",
    }


def _active_class_rows(school: Any) -> list[dict[str, Any]]:
    """Populated class ids in the active semester."""
    semester = school.get_active_semester()
    if not semester:
        return []
    offerings = school.list_offerings(
        semester_id=int(semester["id"]),
        include_archived=False,
    )
    rows: list[dict[str, Any]] = []
    for offering in offerings:
        course = str(
            offering.get("section_code") or offering.get("ontario_code") or ""
        ).strip()
        teacher = offering.get("teacher_user_id")
        for cls in offering.get("classes") or []:
            rows.append(
                {
                    "class_id": int(cls["id"]),
                    "course": course,
                    "teacher_user_id": int(teacher) if teacher is not None else None,
                }
            )
    return rows


# MCK-125: only these game ``sessions.status`` values feed Most Engaged.
# ``ended`` is written only when attendance is saved (finalize, End live
# scoring). ``active`` is a class still running: its ``present`` flags are
# provisional joins that End-without-save resets (status back to
# ``template``). Templates are empty grid columns.
COUNTED_SESSION_STATUSES = frozenset({"ended"})

_PUBLIC_TIE_NAME_CAP = 6
_POINTS_MATCH_EPSILON = 1e-6


def session_explore_points_delta(
    school: Any, class_id: int, student_id: int, run_key: str
) -> float:
    """Explore-weighted participation delta for one run (MCK-548), one student.

    Args:
        school: ``SchoolDB`` instance.
        class_id: Game-show ``classes.id``.
        student_id: Roster id.
        run_key: Live run tied to the session column.

    Returns:
        Net weight added or removed by teacher cell changes in that run.
        Uses :func:`lesson_slides_explore.run_graded_cell_participation_delta`
        with ``credit_in_base`` set the same way as official totals (chip
        path vs weekly-report path).
    """
    run = str(run_key or "").strip()
    if not run:
        return 0.0
    try:
        from lesson_slides_explore import (
            class_has_changes,
            read_run_cells,
            run_chip_participation_totals,
            run_graded_cell_participation_delta,
            run_questions,
        )
    except ImportError:
        from lms.lesson_slides_explore import (  # type: ignore
            class_has_changes,
            read_run_cells,
            run_chip_participation_totals,
            run_graded_cell_participation_delta,
            run_questions,
        )

    if not class_has_changes(school, int(class_id)):
        return 0.0
    questions = run_questions(school, int(class_id), run)
    if not questions:
        return 0.0
    cells = read_run_cells(
        school,
        int(class_id),
        run,
        student_ids=[int(student_id)],
        questions=questions,
    )
    # Same helper and chip-vs-report credit_in_base as official_run_participation.
    credit_in_base = (
        run_chip_participation_totals(school, int(class_id), run, int(student_id))
        is not None
    )
    return run_graded_cell_participation_delta(
        cells, questions, int(student_id), credit_in_base=credit_in_base
    )


def session_ranking_participation_points(
    school: Any,
    class_id: int,
    student_id: int,
    session_id: int,
    *,
    dashboard_cell_points: float,
    session_score_points: float,
    run_key: str | None,
    live_module: str | None,
) -> float:
    """Participation points for Most Engaged ranking in one session column.

    Uses the dashboard cell ``points`` value. When it still matches the raw
    ``session_scores`` points, adds vote bonuses and Explore-weighted deltas so
    ranking agrees with the Participation tab.

    Args:
        school: ``SchoolDB`` instance.
        class_id: Game-show ``classes.id``.
        student_id: Roster id.
        session_id: Tracker session id (unused; kept for tracing).
        dashboard_cell_points: ``game.dashboard`` cell points.
        session_score_points: Raw ``session_scores.points``.
        run_key: Participation run for the column, if known.
        live_module: Module label for vote bonus rollup.

    Returns:
        Adjusted points for this session column.
    """
    _ = session_id
    cell_pts = float(dashboard_cell_points or 0)
    raw_pts = float(session_score_points or 0)
    if abs(cell_pts - raw_pts) > _POINTS_MATCH_EPSILON:
        return round(cell_pts, 2)
    try:
        from vote_build import vote_bonus_adjustment
    except ImportError:
        from lms.vote_build import vote_bonus_adjustment  # type: ignore

    mod = str(live_module or "").strip().upper()
    run = str(run_key or "").strip() or None
    bonus = float(
        vote_bonus_adjustment(
            school,
            int(class_id),
            mod,
            int(student_id),
            run,
            counted_runs_only=True,
        )
        or 0
    )
    explore = session_explore_points_delta(school, int(class_id), int(student_id), run or "")
    return round(cell_pts + bonus + explore, 2)


def _gather_stats(school: Any) -> list[dict[str, Any]]:
    """Per-student attendance and points, scoped to one class at a time.

    ``session_scores`` holds one row per (session, student), but a class can
    log several sessions on the same meeting day (a second attendance pass,
    an extra game ``_2``/``_3``). Attendance therefore counts distinct
    meeting days with ``present`` set, matching the staff Attendance grid
    (``gradebook.build_attendance_week_grid``): template columns are
    skipped. Points sum the scored rows of those same sessions.

    Only sessions with saved attendance count (``COUNTED_SESSION_STATUSES``,
    MCK-125). A class still running (``active``) never reaches the board,
    so a mid-class read cannot freeze provisional joins.

    Students are ``students`` rows owned by one ``class_id``, so a learner
    rostered in two sections gets two separate entries, never a merged one.

    MCK-133: only sessions scheduled at or after the class's current award
    period start count (``celebration_periods``). In the first period (no
    Start fresh yet) only classes that met on or before
    ``FIRST_AWARD_PERIOD_END`` count; later classes count toward no award
    until Start fresh opens a new period. Nothing is deleted, so course
    views still show every session.

    Args:
        school: ``SchoolDB`` instance.

    Returns:
        One stats row per (class, student) in the active semester.
    """
    stats: list[dict[str, Any]] = []
    game = school.game
    seen_classes: set[int] = set()
    # MCK-133: one query for every class's current award period.
    periods = award_periods.current_periods(school, _active_semester_id(school))
    # First period (no Start fresh yet): only classes that met on or before
    # FIRST_AWARD_PERIOD_END count (Shawn, Oct 2). None = no cut-off.
    try:
        semester_day_1 = award_periods.semester_first_day(school.get_active_semester())
    except Exception:  # noqa: BLE001 - keep the cut-off (constant) on a bad read
        semester_day_1 = None
    first_end = award_periods.first_period_end(school, semester_day_1)
    for cls in _active_class_rows(school):
        class_id = int(cls["class_id"])
        if class_id in seen_classes:
            continue
        seen_classes.add(class_id)
        period = periods.get(class_id) or {}
        period_start = period.get("starts_at")
        with game._lock:
            students = [
                dict(row)
                for row in game.conn.execute(
                    "SELECT * FROM students WHERE class_id = ?",
                    (class_id,),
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
                    (class_id,),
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
                    (class_id,),
                )
            ]
        if not students:
            continue
        # Meeting day per non-template session in this class.
        session_days: dict[int, str] = {}
        counted: set[int] = set()
        for session in sessions:
            if str(session.get("status") or "") not in COUNTED_SESSION_STATUSES:
                continue
            # MCK-133: only sessions in the class's current award period,
            # by scheduled slot or by when Begin was actually pressed (MED-2).
            if not award_periods.session_in_period(
                session.get("starts_at"),
                period_start,
                award_periods.server_local_to_school(session.get("begun_at")),
            ):
                continue
            if (
                not period
                and first_end is not None
                and not award_periods.met_on_or_before(session.get("starts_at"), first_end)
            ):
                continue
            counted.add(int(session["id"]))
            meeting = session_meeting_date(session.get("starts_at"))
            if meeting is None:
                continue
            session_days[int(session["id"])] = meeting.isoformat()
        try:
            test_ids = school.test_mgs_session_ids(class_id)
        except Exception:  # noqa: BLE001 — celebrations must still render
            test_ids = set()
        counted -= set(test_ids)
        for sid in test_ids:
            session_days.pop(int(sid), None)
        present_days: dict[int, set[str]] = {}
        points_by_student: dict[int, float] = {}
        for row in score_rows:
            if str(row.get("session_status") or "") not in COUNTED_SESSION_STATUSES:
                continue
            if int(row["session_id"]) not in counted:
                continue
            stid = int(row["student_id"])
            points_by_student[stid] = points_by_student.get(stid, 0.0) + float(
                row.get("points") or 0
            )
            day = session_days.get(int(row["session_id"]))
            if day is not None and int(row.get("present") or 0) == 1:
                present_days.setdefault(stid, set()).add(day)
        held_days = set(session_days.values())
        for student in students:
            if int(student.get("is_test_student") or 0):
                continue
            stid = int(student["id"])
            stats.append(
                {
                    "class_id": class_id,
                    "student_id": stid,
                    "name": student_public_name(student),
                    "course": cls["course"],
                    "present": len(present_days.get(stid, set())),
                    "session_count": len(held_days),
                    "points": round(points_by_student.get(stid, 0.0), 1),
                    "period_id": int(period.get("id") or 0),
                    "period_start": str(period_start or ""),
                }
            )
    return stats


def _top_tied(stats: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Every student tied for most presents, then most points.

    Args:
        stats: ``_gather_stats`` rows for one class.

    Returns:
        Tied leaders sorted by name, or an empty list when nobody has
        attended or scored yet.
    """
    pool = [s for s in stats if s["present"] > 0 or s["points"] > 0]
    if not pool:
        return []
    best = max((s["present"], s["points"]) for s in pool)
    leaders = [s for s in pool if (s["present"], s["points"]) == best]
    return sorted(
        leaders, key=lambda s: (name_sort_key(s["name"]), int(s["student_id"]))
    )


def _engaged_card(course: str, leaders: list[dict[str, Any]]) -> dict[str, Any]:
    """Most Engaged card for one class, listing every tied leader.

    Args:
        course: Section code shown on the card (``MCR3U-2``).
        leaders: ``_top_tied`` rows; empty leaves the card waiting.

    Returns:
        Card payload with ``students`` ids for the public name lookup.
    """
    card = _empty_card(
        "engaged",
        WONDER_COPY["engaged_title"],
        "",
        "Waiting on the first attendance.",
    )
    card["course"] = course
    if not leaders:
        return card
    top = leaders[0]
    detail = f"{top['present']} class{'es' if top['present'] != 1 else ''} present"
    if top["points"]:
        detail += f" · {top['points']:g} pts"
    card["name"] = ", ".join(s["name"] for s in leaders)
    card["names"] = [s["name"] for s in leaders]
    card["detail"] = detail
    card["students"] = [
        {"class_id": int(s["class_id"]), "student_id": int(s["student_id"])}
        for s in leaders
    ]
    return card


def _featured_card(school: Any) -> dict[str, Any]:
    """Resolve the teacher-picked Shoutout against the live roster."""
    card = _empty_card(
        "award",
        WONDER_COPY["award_title"],
        "",
        "A teacher will feature someone here.",
    )
    award = _award_payload(school)
    if award is None:
        return card
    class_id = award["class_id"]
    student_id = award["student_id"]
    blurb = str(award.get("blurb") or "").strip()
    # MCK-116 MED-2: a stale pointer (id reused by a new student) shows nobody.
    student = _award_owner_row(school, award)
    if not student:
        return card
    course = ""
    try:
        cls = school.game.get_class(class_id)
        offering_id = cls.get("offering_id")
        if offering_id:
            offering = school.get_offering(int(offering_id))
            course = str(
                offering.get("section_code") or offering.get("ontario_code") or ""
            )
    except (KeyError, TypeError):
        course = ""
    card["name"] = student_public_name(student)
    card["course"] = course
    card["detail"] = blurb or "Featured by their teacher."
    card["class_id"] = class_id
    card["student_id"] = student_id
    return card


def build_celebration_board(school: Any) -> dict[str, Any]:
    """Assemble the Shoutout card and one Most Engaged card per class.

    Args:
        school: ``SchoolDB`` instance.

    Returns:
        ``{cards: [...]}`` in display order.
    """
    stats = _gather_stats(school)
    cards = [_featured_card(school)]
    for course in ENGAGED_COURSES:
        in_course = [
            s for s in stats if str(s.get("course") or "").upper() == course
        ]
        card = _engaged_card(course, _top_tied(in_course))
        card.update(_course_period(in_course))
        cards.append(card)
    return {"cards": cards}


def _course_period(in_course: list[dict[str, Any]]) -> dict[str, Any]:
    """Award period of one course's card (MCK-133).

    ``period_id`` is the newest period id among the course's classes (0 for
    the first period). ``period_start`` is the earliest period start date
    (school date ISO), "" when any class is still in its first period
    (semester day 1).
    """
    ids = [int(s.get("period_id") or 0) for s in in_course]
    starts = [str(s.get("period_start") or "") for s in in_course]
    first = (not starts) or any(not start for start in starts)
    start_day = None if first else min(
        (d for d in (award_periods.school_date(x) for x in starts) if d is not None),
        default=None,
    )
    return {
        "period_id": max(ids) if ids else 0,
        "period_start": start_day.isoformat() if start_day else "",
    }


def _period_fields(
    school: Any, card: dict[str, Any], snapshot_end: Any = None
) -> dict[str, Any]:
    """Public timeframe fields for a Most Engaged card (MCK-133).

    * Start: the card's ``period_start``; "" (first period) is semester
      day 1 from the active semester.
    * First period (``period_id`` 0): ends at the stored snapshot's date
      when there is one, but never after ``FIRST_AWARD_PERIOD_END``
      (Oct 1, 2026, or the setting). No stored snapshot (freeze off, or a
      read that stored nothing) ends at ``FIRST_AWARD_PERIOD_END``.
    * Later periods: end at the stored snapshot's date; with no stored
      snapshot the period is still open ("Since …").

    Never raises and never returns an empty label.

    Args:
        school: ``SchoolDB`` instance.
        card: Live or snapshot card (``period_id``, ``period_start``).
        snapshot_end: School date (or ISO text) the stored snapshot froze
            this card, or None when no stored snapshot backs it.

    Returns:
        ``period_start`` / ``period_end`` (ISO date or None) and the
        placeholder ``period_label``.
    """
    start = end = None
    try:
        start = award_periods.school_date(card.get("period_start"))
        if start is None:
            start = award_periods.semester_first_day(school.get_active_semester())
        end = award_periods.school_date(snapshot_end) if snapshot_end else None
        if not int(card.get("period_id") or 0):
            defined = award_periods.first_period_end(school, start)
            if defined is not None:
                end = defined if end is None else min(end, defined)
        label = award_periods.period_label(start, end, WONDER_COPY)
    except Exception:  # noqa: BLE001 - a label must never break the board
        start = end = None
        label = WONDER_COPY["period_unknown"]
    return {
        "period_start": start.isoformat() if start else None,
        "period_end": end.isoformat() if end else None,
        "period_label": label or WONDER_COPY["period_unknown"],
    }


def celebrations_frozen() -> bool:
    """True while the public Most Engaged cards are frozen.

    Reads env ``CELEBRATIONS_FROZEN`` on every call. Unset means
    ``CELEBRATIONS_FROZEN_DEFAULT`` (frozen).
    """
    raw = os.environ.get(CELEBRATIONS_FROZEN_ENV)
    if raw is None or not raw.strip():
        return CELEBRATIONS_FROZEN_DEFAULT
    return raw.strip().lower() not in {"0", "false", "no", "off"}


def bind_celebration_secret(school: Any, secret: Any) -> None:
    """Key this school's snapshot fingerprints to the app secret.

    ``create_app`` calls this with ``app.secret_key``. A changed secret
    changes the key id, so the next read retakes the snapshot instead of
    failing every fingerprint.

    Args:
        school: ``SchoolDB`` instance.
        secret: App secret (str or bytes). Empty falls back to the env.
    """
    school._celebration_fp_secret = secret


def _fp_key(school: Any) -> bytes:
    """Derived HMAC key for snapshot fingerprints.

    The app's bound secret, else ``FLASK_SECRET_KEY`` with the same dev
    default ``create_app`` uses. Never the raw secret: an HMAC of a fixed
    context string under it.
    """
    secret = getattr(school, "_celebration_fp_secret", None)
    if secret in (None, "", b""):
        secret = os.environ.get(SECRET_KEY_ENV) or SECRET_KEY_DEV_DEFAULT
    if isinstance(secret, str):
        secret = secret.encode("utf-8")
    return hmac.new(bytes(secret), _FP_KEY_CONTEXT, hashlib.sha256).digest()


def _key_id(school: Any) -> str:
    """Short id of the current fingerprint key, stored as ``kid``."""
    return hmac.new(_fp_key(school), _KID_MESSAGE, hashlib.sha256).hexdigest()[:16]


def _roster_token(row: Any) -> str:
    """Stable per-row token mixed into a celebration fingerprint.

    ``row_uid`` is set once at insert and is not a name. Renames keep it.
    A file whose legacy column has not been dropped yet falls back to that
    column so a later migration can still match the stored fingerprint.

    Args:
        row: A ``students`` mapping or sqlite row, or None.
    """
    if row is None:
        return ""
    keys = row.keys() if hasattr(row, "keys") else []
    if "row_uid" in keys and row["row_uid"]:
        return str(row["row_uid"])
    if "canvas_id" in keys and row["canvas_id"]:
        return str(row["canvas_id"])
    return ""


def _student_fp(school: Any, class_id: int, student_id: int, row_uid: Any) -> str:
    """Keyed fingerprint of one roster row: class, id, and its never-changing uid.

    ``students.id`` can be reused after a delete. ``row_uid`` is set once
    at insert and never updated (renames keep it), so a reused id on a
    different student gives a different fingerprint. HMAC-SHA256 under the
    app secret, so the snapshot holds no external id, uid, or Codename, and
    a DB copy without the secret cannot test name guesses against it.

    Args:
        school: ``SchoolDB`` instance.
        class_id: ``classes.id``.
        student_id: ``students.id``.
        row_uid: ``students.row_uid`` for this row.
    """
    raw = f"{int(class_id)}:{int(student_id)}:{row_uid or ''}"
    return hmac.new(_fp_key(school), raw.encode("utf-8"), hashlib.sha256).hexdigest()[:20]


def _roster_row(school: Any, class_id: Any, student_id: Any) -> dict[str, Any] | None:
    """Live ``students`` row, or None when it is gone or the ids are bad."""
    try:
        return school.game.get_student(int(class_id), int(student_id))
    except (KeyError, TypeError, ValueError):
        return None


def _resolve_ref(school: Any, ref: Any) -> dict[str, Any] | None:
    """Live roster row for a frozen winner, or None.

    None when the student was deleted, moved off the class, or the id now
    belongs to someone else (fingerprint mismatch).
    """
    if not isinstance(ref, dict):
        return None
    row = _roster_row(school, ref.get("class_id"), ref.get("student_id"))
    if row is None:
        return None
    want = str(ref.get("fp") or "")
    have = _student_fp(
        school, int(ref["class_id"]), int(ref["student_id"]), _roster_token(row)
    )
    return row if want and hmac.compare_digest(want, have) else None


def _sorted_labels(labels: list[str]) -> list[str]:
    """Public names in tie order (accent-folded, see ``name_sort_key``)."""
    return sorted(labels, key=name_sort_key)


def _public_labels(school: Any, card: dict[str, Any]) -> list[tuple[dict[str, int], str]]:
    """Public name for every student on a live card, in card order.

    Args:
        school: ``SchoolDB`` instance.
        card: Internal board card with ``students`` ids, or a Shoutout card
            with ``class_id`` and ``student_id``.

    Returns:
        ``(ids, label)`` pairs. Students missing from the roster are skipped.
    """
    course = str(card.get("course") or "").strip()
    refs = list(card.get("students") or [])
    if not refs and card.get("class_id") is not None and card.get("student_id") is not None:
        refs = [{"class_id": card["class_id"], "student_id": card["student_id"]}]
    out: list[tuple[dict[str, int], str]] = []
    for ids in refs:
        row = _roster_row(school, ids.get("class_id"), ids.get("student_id"))
        if row is not None:
            out.append(
                (
                    {"class_id": int(ids["class_id"]), "student_id": int(ids["student_id"])},
                    public_student_label(row, course),
                )
            )
    return out


def _public_shape(card: dict[str, Any], names: list[str]) -> dict[str, Any] | None:
    """Public JSON card: no roster ids; ties show up to six names.

    Args:
        card: Internal or snapshot card (``key``, ``course``, ``detail``...).
        names: Public names in display order (already tie-sorted).

    Returns:
        ``key``, ``name`` (joined, with "and N more" past six), ``names`` (up
        to six), ``course``, ``detail``, ``title``, and ``kicker``, or None
        when no name is left.
    """
    names = [str(n).strip() for n in names if str(n or "").strip()]
    if not names:
        return None
    shown = names[:_PUBLIC_TIE_NAME_CAP]
    extra = len(names) - len(shown)
    window_label = str(card.get("window_label") or "").strip()
    period_label = str(card.get("period_label") or "").strip()
    if extra > 0:
        display_name = f"{', '.join(shown)}, and {extra} more"
    else:
        display_name = ", ".join(names)
    out = {
        "key": str(card.get("key") or ""),
        "name": display_name,
        "names": shown,
        "course": str(card.get("course") or "").strip(),
        "detail": str(card.get("detail") or ""),
        "title": str(card.get("title") or ""),
        "kicker": str(card.get("kicker") or ""),
    }
    if window_label:
        out["window_label"] = window_label
    if period_label:
        out["period_label"] = period_label
    return out


def _public_card(school: Any, card: dict[str, Any]) -> dict[str, Any] | None:
    """One public card from the live board, or None when it has no winner.

    Args:
        school: ``SchoolDB`` instance.
        card: Internal board card, including roster ids.

    Returns:
        ``_public_shape`` output, or None when ``name`` is empty.
    """
    if not str(card.get("name") or "").strip():
        return None
    labels = [label for _ids, label in _public_labels(school, card)]
    return _public_shape(card, _sorted_labels(labels))


def _frozen_public_card(school: Any, card: dict[str, Any]) -> dict[str, Any] | None:
    """One public card from the snapshot, names looked up now.

    Winners no longer on the roster are left out. A card with no winner
    left is dropped.
    """
    course = str(card.get("course") or "").strip()
    labels = []
    for ref in card.get("students") or []:
        row = _resolve_ref(school, ref)
        if row is not None:
            labels.append(public_student_label(row, course))
    return _public_shape(card, _sorted_labels(labels))


def _engaged_snapshot_cards(
    school: Any, courses: tuple[str, ...] | list[str] | None = None
) -> list[dict[str, Any]]:
    """Most Engaged cards with a winner, in the snapshot's id-only form.

    Args:
        school: ``SchoolDB`` instance.
        courses: Only these section codes; None means every course.

    Returns:
        One dict per course with ``students: [{class_id, student_id, fp}]``
        for every tied leader. No names.
    """
    out: list[dict[str, Any]] = []
    for card in build_celebration_board(school).get("cards") or []:
        if card.get("key") != "engaged" or not str(card.get("name") or "").strip():
            continue
        if courses is not None and card.get("course") not in courses:
            continue
        refs = []
        for ids in card.get("students") or []:
            row = _roster_row(school, ids.get("class_id"), ids.get("student_id"))
            if row is None:
                continue
            class_id, student_id = int(ids["class_id"]), int(ids["student_id"])
            refs.append(
                {
                    "class_id": class_id,
                    "student_id": student_id,
                    "fp": _student_fp(school, class_id, student_id, _roster_token(row)),
                }
            )
        if not refs:
            continue
        out.append(
            {
                "key": "engaged",
                "title": str(card.get("title") or ""),
                "kicker": str(card.get("kicker") or ""),
                "course": str(card.get("course") or ""),
                "detail": str(card.get("detail") or ""),
                "students": refs,
                # MCK-133: the award period this card covers. ``through``
                # is the school date the tally was frozen.
                "period_id": int(card.get("period_id") or 0),
                "period_start": str(card.get("period_start") or ""),
                "through": award_periods.school_now().date().isoformat(),
            }
        )
    return out


def _winners_for_course(school: Any, course: str) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    """Latest closed period and winner rows for one section code."""
    semester_id = _active_semester_id(school)
    if semester_id is None:
        return None, []
    class_ids = [
        int(r["class_id"])
        for r in _active_class_rows(school)
        if str(r.get("course") or "").upper() == course.upper()
    ]
    if not class_ids:
        return None, []
    try:
        with school._lock:
            row = school.conn.execute(
                """
                SELECT p.*
                FROM celebration_award_periods p
                WHERE p.semester_id = ? AND p.class_id IN ({})
                  AND p.closed_at IS NOT NULL
                  AND EXISTS (
                      SELECT 1 FROM celebration_period_winners w
                      WHERE w.period_id = p.id AND w.award_key = 'engaged'
                  )
                ORDER BY p.id DESC
                LIMIT 1
                """.format(",".join("?" * len(class_ids))),
                (int(semester_id), *class_ids),
            ).fetchone()
            if row is None:
                return None, []
            winners = [
                dict(w)
                for w in school.conn.execute(
                    """
                    SELECT * FROM celebration_period_winners
                    WHERE period_id = ? AND award_key = 'engaged'
                    ORDER BY rank, student_id
                    """,
                    (int(row["id"]),),
                )
            ]
    except Exception:  # noqa: BLE001
        return None, []
    return dict(row), winners



def _last_closed_award_period(
    school: Any, semester_id: int, class_id: int
) -> dict[str, Any] | None:
    """Newest closed award period for one class, if any."""
    try:
        with school._lock:
            row = school.conn.execute(
                """
                SELECT id, class_id, starts_at, created_at, closed_at, window_end,
                       closed_by_user_id
                FROM celebration_award_periods
                WHERE semester_id = ? AND class_id = ? AND closed_at IS NOT NULL
                ORDER BY id DESC
                LIMIT 1
                """,
                (int(semester_id), int(class_id)),
            ).fetchone()
    except sqlite3.OperationalError:
        return None
    return dict(row) if row else None


def _winners_for_period(school: Any, period_id: int) -> list[dict[str, Any]]:
    """Winner rows for one closed period, names sorted for display."""
    try:
        with school._lock:
            rows = [
                dict(w)
                for w in school.conn.execute(
                    """
                    SELECT * FROM celebration_period_winners
                    WHERE period_id = ? AND award_key = 'engaged'
                    ORDER BY rank, student_id
                    """,
                    (int(period_id),),
                )
            ]
    except sqlite3.OperationalError:
        return []
    out: list[dict[str, Any]] = []
    for win in rows:
        row = _roster_row(school, win["class_id"], win["student_id"])
        if row is None:
            continue
        out.append(
            {
                **win,
                "name": student_public_name(row),
            }
        )
    out.sort(key=lambda w: str(w.get("name") or "").lower())
    return out


def staff_announced_panel_rows(school: Any, teacher_user_id: int) -> list[dict[str, Any]]:
    """Last announced Most Engaged row per staff class for the home panel.

    School-wide roster linking across courses is a later follow-up; each row
  is scoped to one class roster.
    """
    semester_id = _active_semester_id(school)
    if semester_id is None:
        return []
    rows: list[dict[str, Any]] = []
    for cls in _classes_on_dashboard(school, int(teacher_user_id)):
        class_id = int(cls["id"])
        course = teacher_course_title(school, cls)
        period = _last_closed_award_period(school, int(semester_id), class_id)
        if period is None:
            continue
        start = award_periods.school_date(period.get("starts_at"))
        end = award_periods.school_date(period.get("window_end") or period.get("closed_at"))
        window_label = award_periods.period_label(start, end, WONDER_COPY)
        winners = _winners_for_period(school, int(period["id"]))
        names = [str(w.get("name") or "").strip() for w in winners if str(w.get("name") or "").strip()]
        rows.append(
            {
                "class_id": class_id,
                "course": course,
                "window_label": window_label,
                "names": names,
                "tied": len(names) > 1,
                "empty": not names,
            }
        )
    return rows


def _engaged_snapshot_card(
    school: Any,
    *,
    course: str,
    class_id: int,
    period: dict[str, Any],
    winner_rows: list[dict[str, Any]],
) -> dict[str, Any] | None:
    """Ids-only Most Engaged card for snapshot storage (names resolved live)."""
    refs: list[dict[str, Any]] = []
    for win in winner_rows:
        cid = int(win.get("class_id") or class_id)
        sid = int(win.get("student_id") or 0)
        if sid <= 0:
            continue
        row = _roster_row(school, cid, sid)
        if row is None:
            continue
        fp = str(win.get("fp") or "") or _student_fp(
            school, cid, sid, _roster_token(row)
        )
        refs.append({"class_id": cid, "student_id": sid, "fp": fp})
    if not refs:
        return None
    start = award_periods.school_date(period.get("starts_at"))
    end = award_periods.school_date(period.get("window_end") or period.get("closed_at"))
    label = award_periods.period_label(start, end, WONDER_COPY)
    return {
        "key": "engaged",
        "title": WONDER_COPY["engaged_title"],
        "kicker": "",
        "course": str(course or "").strip(),
        "class_id": int(class_id),
        "students": refs,
        "period_id": int(period.get("id") or 0),
        "period_start": start.isoformat() if start else str(period.get("starts_at") or ""),
        "through": end.isoformat() if end else "",
        "window_label": label,
        "period_label": label,
    }


def _card_from_announced_period(
    school: Any, course: str, period: dict[str, Any], winners: list[dict[str, Any]]
) -> dict[str, Any] | None:
    """Snapshot-shaped Most Engaged card from stored winner rows."""
    if not winners:
        return None
    class_id = int(winners[0].get("class_id") or period.get("class_id") or 0)
    return _engaged_snapshot_card(
        school,
        course=course,
        class_id=class_id,
        period=period,
        winner_rows=winners,
    )


def _write_announced_snapshot_cards(school: Any, previews: Any) -> None:
    """Replace announced courses' public snapshot cards after a successful click.

    Args:
        school: ``SchoolDB`` instance.
        previews: Iterable of ``ClassPreview`` rows from ``celebration_mck579``.
    """
    semester_id = _active_semester_id(school)
    if semester_id is None:
        return
    epoch = _freeze_epoch(school)
    cards_by_course: dict[str, dict[str, Any]] = {}
    for preview in previews:
        if getattr(preview, "empty", False) or not getattr(preview, "period_id", 0):
            continue
        period, winners = _winners_for_course(school, preview.course)
        if period is None or not winners:
            continue
        card = _card_from_announced_period(school, preview.course, period, winners)
        if card is not None:
            cards_by_course[preview.course] = card
    if not cards_by_course:
        return
    raw, saved = _usable_snapshot(school)
    if saved is None:
        saved = {
            "version": SNAPSHOT_VERSION,
            "semester_id": semester_id,
            "epoch": epoch,
            "kid": _key_id(school),
            "taken_at": award_periods.school_now().date().isoformat(),
            "cards": [],
        }
    kept = [c for c in saved.get("cards") or [] if c.get("course") not in cards_by_course]
    merged = sorted(
        kept + list(cards_by_course.values()),
        key=_course_order,
    )
    text = json.dumps({**saved, "cards": merged})
    if raw is None:
        school.add_school_setting_if_missing(SETTING_PUBLIC_SNAPSHOT, text)
    else:
        school.compare_and_set_school_setting(SETTING_PUBLIC_SNAPSHOT, raw, text)


def _parse_snapshot(raw: str | None) -> dict[str, Any] | None:
    """Snapshot dict, or None when blank, corrupt, or an older format."""
    if not str(raw or "").strip():
        return None
    try:
        payload = json.loads(str(raw))
    except json.JSONDecodeError:
        return None
    if not isinstance(payload, dict) or not isinstance(payload.get("cards"), list):
        return None
    if payload.get("version") != SNAPSHOT_VERSION:
        return None
    return payload


def _live_class_running(school: Any) -> bool:
    """True while any live class session is active (MCK-125).

    A failed check counts as running, so an error never stores a snapshot.
    """
    check = getattr(school, "has_active_live_sessions", None)
    if check is None:
        return False
    try:
        return bool(check())
    except Exception:  # noqa: BLE001 - fail closed: do not persist
        return True


def _freeze_epoch(school: Any) -> str:
    """Current freeze epoch marker ("" until the board is first unfrozen)."""
    return str(school.get_school_setting(SETTING_FREEZE_EPOCH, "") or "")


def _active_semester_id(school: Any) -> int | None:
    """Active semester id, or None."""
    semester = school.get_active_semester()
    if not semester:
        return None
    try:
        return int(semester["id"])
    except (KeyError, TypeError, ValueError):
        return None


def _new_snapshot(school: Any, semester_id: int, epoch: str) -> dict[str, Any]:
    """Build a snapshot payload from the live ranking right now."""
    return {
        "version": SNAPSHOT_VERSION,
        "semester_id": int(semester_id),
        "epoch": epoch,
        "kid": _key_id(school),
        "taken_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        "cards": _engaged_snapshot_cards(school),
    }


def _store_snapshot(school: Any, old_raw: str | None, payload: dict[str, Any]) -> dict[str, Any]:
    """Write ``payload`` only if the row still holds ``old_raw``; return the winner.

    Workers racing on the same read both build a payload. The insert (or
    compare-and-set) lets exactly one land; everyone then serves that row.
    """
    text = json.dumps(payload)
    if old_raw is None:
        school.add_school_setting_if_missing(SETTING_PUBLIC_SNAPSHOT, text)
    else:
        school.compare_and_set_school_setting(SETTING_PUBLIC_SNAPSHOT, old_raw, text)
    stored = _parse_snapshot(school.get_school_setting(SETTING_PUBLIC_SNAPSHOT, None))
    if (
        stored is not None
        and stored.get("semester_id") == payload["semester_id"]
        and stored.get("epoch") == payload["epoch"]
        and stored.get("kid") == payload.get("kid")
    ):
        return stored
    return payload


def _prune_cards(school: Any, cards: list[Any]) -> tuple[list[dict[str, Any]], bool]:
    """Drop frozen refs that no longer resolve to a live student.

    A deleted student, a student moved off the class, or an id now held by
    someone else (fingerprint mismatch) is removed from the stored row, so
    the snapshot stops carrying their fingerprint. The card itself is kept,
    even with no students left: an empty card is not shown, and keeping it
    stops the missing-course path from refilling it with a new winner.

    Args:
        school: ``SchoolDB`` instance.
        cards: Stored snapshot cards.

    Returns:
        ``(cards, changed)``. ``changed`` is True when any ref was removed.
    """
    out: list[dict[str, Any]] = []
    changed = False
    for card in cards:
        if not isinstance(card, dict):
            changed = True
            continue
        refs = list(card.get("students") or [])
        kept = [ref for ref in refs if _resolve_ref(school, ref) is not None]
        if len(kept) != len(refs):
            changed = True
            card = {**card, "students": kept}
        out.append(card)
    return out, changed


def frozen_celebration_snapshot(school: Any) -> dict[str, Any]:
    """The Most Engaged snapshot for this semester and freeze epoch.

    * No active semester, or nobody has attended yet: nothing is stored and
      the next read tries again.
    * A stored snapshot from another semester or epoch, taken under another
      app secret (``kid``), a blank or corrupt value, or an older format
      (v1 names, v2 unsalted fingerprints) is replaced (compare-and-set).
    * Refs that no longer resolve to a live student are pruned from the
      stored row. A card left with nobody stays as an empty placeholder,
      so it is hidden and not refilled.
    * A course with no card yet is added the first time it has a winner,
      then stays frozen.
    * While any live class is running no snapshot is taken and no course
      is added; only pruning may write (MCK-125). Rankings only count sessions with saved attendance.

    Args:
        school: ``SchoolDB`` instance.

    Returns:
        Snapshot dict with ``cards`` (possibly empty, then not stored).
    """
    semester_id = _active_semester_id(school)
    if semester_id is None:
        return {"cards": []}
    epoch = _freeze_epoch(school)
    raw = school.get_school_setting(SETTING_PUBLIC_SNAPSHOT, None)
    saved = _parse_snapshot(raw)
    # MCK-125: never take or extend the snapshot while any live class is
    # running. Serve the stored one (pruning gone students still applies);
    # with nothing usable stored, serve the ended-sessions view unstored.
    live = _live_class_running(school)
    if (
        saved is not None
        and saved.get("semester_id") == semester_id
        and saved.get("epoch") == epoch
        and saved.get("kid") == _key_id(school)
        and saved["cards"]
    ):
        cards, changed = _prune_cards(school, saved["cards"])
        # MCK-133: a card retired by Start fresh stays on show until its
        # course's new period has a winner, then the new card replaces it.
        have = {str(card.get("course") or "") for card in cards if not card.get("retired")}
        missing = [] if live else [c for c in ENGAGED_COURSES if c not in have]
        extra = _engaged_snapshot_cards(school, missing) if missing else []
        if not changed and not extra:
            return saved
        replaced = {str(card.get("course") or "") for card in extra}
        cards = [
            card
            for card in cards
            if not (card.get("retired") and str(card.get("course") or "") in replaced)
        ]
        merged = dict(saved)
        merged["cards"] = sorted(
            cards + extra,
            key=lambda c: (
                ENGAGED_COURSES.index(c["course"]) if c.get("course") in ENGAGED_COURSES else 99
            ),
        )
        return _store_snapshot(school, raw, merged)
    fresh = _new_snapshot(school, semester_id, epoch)
    if not fresh["cards"] or live:
        # Served, not stored (MCK-133: no snapshot date for the label).
        return {**fresh, "unsaved": True}
    return _store_snapshot(school, raw, fresh)


def note_celebrations_unfrozen(school: Any) -> None:
    """Retire the stored snapshot while the board is unfrozen.

    Bumps ``SETTING_FREEZE_EPOCH`` once per off period, so turning the flag
    back on takes a fresh snapshot instead of reviving the old one. Called
    at app start and on every unfrozen public read. No-op while frozen.
    """
    if celebrations_frozen():
        return
    saved = _parse_snapshot(school.get_school_setting(SETTING_PUBLIC_SNAPSHOT, None))
    if saved is not None and saved.get("epoch") == _freeze_epoch(school):
        school.set_school_setting(SETTING_FREEZE_EPOCH, uuid.uuid4().hex)


def refresh_public_celebration_snapshot(school: Any) -> dict[str, Any]:
    """Replace the frozen snapshot with the live ranking right now.

    Not wired to any route. Clears only this process's memo; other workers
    pick it up within ``PUBLIC_BOARD_TTL_SECONDS``.

    Args:
        school: ``SchoolDB`` instance.

    Returns:
        The new snapshot payload (not stored when it has no cards).
    """
    semester_id = _active_semester_id(school)
    if semester_id is None:
        return {"cards": []}
    fresh = _new_snapshot(school, semester_id, _freeze_epoch(school))
    if fresh["cards"]:
        school.set_school_setting(SETTING_PUBLIC_SNAPSHOT, json.dumps(fresh))
    clear_public_celebration_memo()
    return fresh


class AwardTallyBusy(RuntimeError):
    """Start fresh refused: a class in scope is running right now."""


class AwardTallyStale(RuntimeError):
    """Open award period changed while announce was in flight."""


class AwardTallyShared(RuntimeError):
    """Start fresh refused: the course card also covers another teacher's class."""


# MCK-133 HIGH-1: cards a Start fresh retired while no stored snapshot held
# them (prod has none yet; also CELEBRATIONS_FROZEN=0). JSON
# ``{"version", "semester_id", "kid", "cards"}``; each card is in snapshot
# form (``students: [{class_id, student_id, fp}]``, ``period_id``,
# ``period_start``, ``through``, ``retired: True``). A held card shows for
# its course until the board has a card of its own for that course (the new
# period's first winner), then it is dropped.
SETTING_HELD_CARDS = "celebration_held_cards"
HELD_CARDS_VERSION = 1


def _held_payload(school: Any) -> tuple[str | None, dict[str, Any] | None]:
    """Raw setting and the parsed held cards for this semester and key."""
    raw = school.get_school_setting(SETTING_HELD_CARDS, None)
    if not str(raw or "").strip():
        return raw, None
    try:
        payload = json.loads(str(raw))
    except json.JSONDecodeError:
        return raw, None
    if (
        not isinstance(payload, dict)
        or payload.get("version") != HELD_CARDS_VERSION
        or not isinstance(payload.get("cards"), list)
        or payload.get("semester_id") != _active_semester_id(school)
        or payload.get("kid") != _key_id(school)
    ):
        return raw, None
    return raw, payload


def _write_held(school: Any, old_raw: str | None, cards: list[dict[str, Any]]) -> bool:
    """Compare-and-set the held cards (empty list clears them)."""
    text = json.dumps(
        {
            "version": HELD_CARDS_VERSION,
            "semester_id": _active_semester_id(school),
            "kid": _key_id(school),
            "cards": cards,
        }
    )
    if old_raw is None:
        school.add_school_setting_if_missing(SETTING_HELD_CARDS, text)
        return school.get_school_setting(SETTING_HELD_CARDS, None) == text
    return bool(school.compare_and_set_school_setting(SETTING_HELD_CARDS, old_raw, text))


def _held_cards(school: Any, shown: set[str]) -> list[dict[str, Any]]:
    """Held cards for courses the board has no card for (``shown``).

    Held cards whose course now has a card of its own are dropped, and refs
    that no longer resolve are pruned (same rule as the snapshot), in one
    compare-and-set write. Never raises.
    """
    try:
        raw, payload = _held_payload(school)
        if payload is None:
            return []
        stored = [c for c in payload["cards"] if isinstance(c, dict)]
        kept, changed = _prune_cards(
            school, [c for c in stored if str(c.get("course") or "") not in shown]
        )
        if changed or len(kept) != len(stored):
            _write_held(school, raw, kept)
        return kept
    except Exception:  # noqa: BLE001 - a held card must never break the board
        return []


def _course_order(card: dict[str, Any]) -> int:
    course = card.get("course")
    return ENGAGED_COURSES.index(course) if course in ENGAGED_COURSES else 99


def _engaged_display(school: Any) -> list[dict[str, Any]]:
    """Most Engaged cards the public board shows, in course order.

    Each entry is ``{"card", "form", "through"}``: ``form`` is "snapshot"
    (ids + fingerprints, resolved now) or "live" (board form);
    ``through`` is the stored date the card's tally ends, or None.

    MCK-579: announced winners stay on the board until the next announce;
    mid-month live leaders never replace them. Before the first announce in
    a semester, the first-period snapshot or live ranking still applies.
    """
    announced_by_course: dict[str, dict[str, Any]] = {}
    for course in ENGAGED_COURSES:
        period, winners = _winners_for_course(school, course)
        if period is None:
            continue
        card = _card_from_announced_period(school, course, period, winners)
        if card is not None:
            through = card.get("through") or period.get("window_end")
            announced_by_course[course] = {
                "card": card,
                "form": "snapshot",
                "through": through,
            }
    out: list[dict[str, Any]] = []
    if celebrations_frozen():
        snapshot = frozen_celebration_snapshot(school)
        for card in snapshot.get("cards") or []:
            if not isinstance(card, dict):
                continue
            through = None
            if not snapshot.get("unsaved"):
                # Pre-MCK-133 snapshots have no ``through``: taken_at.
                through = card.get("through") or snapshot.get("taken_at")
            out.append({"card": card, "form": "snapshot", "through": through})
        shown = {str(e["card"].get("course") or "") for e in out}
    else:
        note_celebrations_unfrozen(school)
        for card in build_celebration_board(school).get("cards") or []:
            if card.get("key") == "engaged" and str(card.get("name") or "").strip():
                out.append({"card": card, "form": "live", "through": None})
        shown = {str(e["card"].get("course") or "") for e in out}
    for card in _held_cards(school, shown):
        out.append({"card": card, "form": "snapshot", "through": card.get("through")})
    if announced_by_course:
        out = [
            entry
            for entry in out
            if str(entry.get("card", {}).get("course") or "") not in announced_by_course
        ]
        out.extend(announced_by_course.values())
    return sorted(out, key=lambda e: _course_order(e["card"]))


def _first_period_closed(school: Any) -> bool:
    """True once today (school date) is past the first period's defined end."""
    try:
        first_day = award_periods.semester_first_day(school.get_active_semester())
        end = award_periods.first_period_end(school, first_day)
    except Exception:  # noqa: BLE001
        return False
    return end is not None and award_periods.school_now().date() > end


def _classes_on_dashboard(school: Any, teacher_user_id: int) -> list[dict[str, Any]]:
    """Staff classes that still have a card on the teacher dashboard.

    Archived offerings keep their class row. The dashboard hides those
    cards, so Celebrate and Start fresh skip them too. The course label
    is the card title from ``teacher_course_title`` (display rank), not
    the stored section index.

    Args:
        school: ``SchoolDB`` instance.
        teacher_user_id: Staff user id.

    Returns:
        ``list_staff_classes`` rows for non-archived offerings, same order.
    """
    rows: list[dict[str, Any]] = []
    for cls in school.list_staff_classes(int(teacher_user_id)):
        offering_id = cls.get("offering_id")
        if offering_id in (None, ""):
            continue
        try:
            offering = school.get_offering(int(offering_id))
        except (KeyError, TypeError, ValueError):
            continue
        if offering.get("archived_at"):
            continue
        rows.append(cls)
    return rows


def staff_award_periods(school: Any, teacher_user_id: int) -> list[dict[str, Any]]:
    """This teacher's classes with their current award period (MCK-133).

    Args:
        school: ``SchoolDB`` instance.
        teacher_user_id: Staff user id.

    Returns:
        ``{class_id, course, period_id, period_start, period_started_at,
        period_end, period_label, board_label, status_line, closing_label,
        shared}``
        rows in
        ``list_staff_classes`` order. Dates are school date ISO; the first
        period runs from semester day 1 to ``FIRST_AWARD_PERIOD_END``, a
        later one is open (``period_end`` None). ``board_label`` is the
        timeframe the public card for the course shows now (None when it
        has no card); ``status_line`` says both when they differ (LOW-6).
    """
    semester = school.get_active_semester()
    semester_id = _active_semester_id(school)
    periods = award_periods.current_periods(school, semester_id)
    first_day = award_periods.semester_first_day(semester)
    first_end = award_periods.first_period_end(school, first_day)
    closed = _first_period_closed(school)
    today = award_periods.school_now().date()
    classes = _classes_on_dashboard(school, int(teacher_user_id))
    try:
        shared = {
            c.upper()
            for c in _shared_courses(school, int(teacher_user_id), [int(c["id"]) for c in classes])
        }
    except Exception:  # noqa: BLE001 - the staff page must still load
        shared = set()
    try:
        board = {
            str(c.get("course") or ""): c
            for c in public_celebration_board(school).get("cards") or []
            if c.get("key") == "engaged"
        }
    except Exception:  # noqa: BLE001 - the staff page must still load
        board = {}
    out: list[dict[str, Any]] = []
    for cls in classes:
        class_id = int(cls["id"])
        course = teacher_course_title(school, cls)
        is_shared = course.upper() in shared
        period = periods.get(class_id) or {}
        start = award_periods.school_date(period.get("starts_at")) or first_day
        end = None if period else first_end
        label = award_periods.period_label(start, end, WONDER_COPY)
        # MCK-579: confirm names the window that would close on announce.
        last_closed = award_periods.last_closed_period(school, semester_id or 0, class_id)
        if period:
            close_start = award_periods.school_date(period.get("starts_at")) or first_day
        elif last_closed and last_closed.get("window_end"):
            last_day = award_periods.school_date(last_closed["window_end"])
            close_start = (last_day + timedelta(days=1)) if last_day else date(2026, 10, 2)
        elif closed:
            close_start = date(2026, 10, 2)
        else:
            close_start = first_day
        closing_end = today
        card = board.get(course)
        board_label = card.get("period_label") if card else None
        card_start = award_periods.school_date(card.get("period_start")) if card else None
        # LOW-12: the card is this period's own card (frozen: a stored
        # "through" date; freeze off: the same label we would build).
        card_is_current = bool(
            card and board_label and card_start is not None and start is not None
            and card_start >= start
        )
        if not period:
            key = "staff_period_first_ended" if closed and not is_shared else "staff_period_first"
            status = STAFF_COPY[key].format(label=board_label if card_is_current else label)
        else:
            since = award_periods.period_label(start, None, WONDER_COPY)
            if card_is_current:
                status = STAFF_COPY["staff_period_new"].format(since=board_label)
            elif card:
                status = STAFF_COPY["staff_period_new_board"].format(
                    since=since, board=board_label
                )
            else:
                status = STAFF_COPY["staff_period_new"].format(since=since)
        if is_shared:
            status = STAFF_COPY["staff_period_shared"].format(line=status.rstrip("."))
        out.append(
            {
                "class_id": class_id,
                "course": course,
                "period_id": int(period.get("id") or 0),
                "period_start": start.isoformat() if start else None,
                "period_started_at": str(period.get("starts_at") or "") or None,
                "period_end": end.isoformat() if end else None,
                "period_label": label,
                "board_label": board_label,
                "status_line": status,
                "closing_label": award_periods.period_label(start, closing_end, WONDER_COPY),
                "shared": is_shared,
            }
        )
    return out


def _class_running(school: Any, class_id: int) -> bool:
    """True while a live class or an unsaved game session is open.

    A failed check counts as running (fail closed).
    """
    try:
        if school.get_active_live_session_for_class(int(class_id)):
            return True
        with school.game._lock:
            row = school.game.conn.execute(
                "SELECT 1 FROM sessions WHERE class_id = ? AND status = 'active' LIMIT 1",
                (int(class_id),),
            ).fetchone()
        return row is not None
    except Exception:  # noqa: BLE001 - fail closed
        return True


def _usable_snapshot(school: Any) -> tuple[str | None, dict[str, Any] | None]:
    """Raw value and stored snapshot when it is the one the frozen board uses."""
    raw = school.get_school_setting(SETTING_PUBLIC_SNAPSHOT, None)
    saved = _parse_snapshot(raw)
    if (
        saved is None
        or saved.get("semester_id") != _active_semester_id(school)
        or saved.get("epoch") != _freeze_epoch(school)
        or saved.get("kid") != _key_id(school)
    ):
        return raw, None
    return raw, saved


def _retire_snapshot_courses(school: Any, courses: set[str]) -> set[str]:
    """Mark these courses' stored frozen cards as retired (MCK-133).

    A retired card stays on show with its old timeframe until the course's
    new period has a winner; ``frozen_celebration_snapshot`` then swaps it
    for the new card. Other courses stay frozen as they are. Compare-and-set
    so a racing snapshot write is not lost.

    Returns:
        Courses the usable stored snapshot already has a card for (retired
        now or before). Only used while frozen.
    """
    if not courses or not celebrations_frozen():
        return set()
    for _attempt in range(5):
        raw, saved = _usable_snapshot(school)
        if saved is None:
            return set()
        covered: set[str] = set()
        changed = False
        cards = []
        for card in saved["cards"]:
            course = str(card.get("course") or "") if isinstance(card, dict) else ""
            if course in courses:
                covered.add(course)
                if not card.get("retired"):
                    card = {**card, "retired": True}
                    changed = True
            cards.append(card)
        if not changed:
            return covered
        text = json.dumps({**saved, "cards": cards})
        if school.compare_and_set_school_setting(SETTING_PUBLIC_SNAPSHOT, raw, text):
            return covered
    return covered


def _hold_cards(school: Any, pre: list[dict[str, Any]], courses: set[str]) -> None:
    """Save the pre-click cards of ``courses`` as held cards (HIGH-1).

    ``pre`` are the courses' cards as the board showed them just before the
    click (snapshot form). A course with no pre-click winner keeps a held
    card it already had (a second Start fresh before a new winner).
    """
    if not courses:
        return
    fresh = {
        str(c.get("course") or ""): {**c, "retired": True}
        for c in pre
        if str(c.get("course") or "") in courses
    }
    if not fresh:
        return
    for _attempt in range(5):
        raw, payload = _held_payload(school)
        cards = [
            c
            for c in (payload or {}).get("cards") or []
            if isinstance(c, dict) and str(c.get("course") or "") not in fresh
        ]
        cards = sorted(cards + list(fresh.values()), key=_course_order)
        if _write_held(school, raw, cards):
            return


def _shared_courses(school: Any, teacher_user_id: int, class_ids: list[int]) -> list[str]:
    """Board courses of ``class_ids`` that also hold another teacher's class (MED-4)."""
    rows = _active_class_rows(school)
    by_class = {int(r["class_id"]): r for r in rows}
    shared: set[str] = set()
    for cid in class_ids:
        course = str((by_class.get(int(cid)) or {}).get("course") or "")
        if course.upper() not in ENGAGED_COURSES:
            continue
        for row in rows:
            if (
                str(row.get("course") or "").upper() == course.upper()
                and row.get("teacher_user_id") is not None
                and int(row["teacher_user_id"]) != int(teacher_user_id)
            ):
                shared.add(course)
    return sorted(shared)


def start_fresh_award_tally(
    school: Any,
    *,
    teacher_user_id: int,
    class_id: int | None = None,
) -> dict[str, Any]:
    """Announce Most Engaged winners and start a new award period (MCK-579).

    Delegates to ``celebration_mck579.announce_award_winners`` (replaces the
    MCK-133 Start fresh tally-only flow). The POST route keeps the same path
    for backward-compatible staff JS.

    Raises:
        ValueError, PermissionError, AwardTallyBusy, AwardTallyShared — same
        as ``announce_award_winners``.
    """
    try:
        from celebration_mck579 import announce_award_winners
    except ImportError:
        from lms.celebration_mck579 import announce_award_winners

    out = announce_award_winners(
        school, teacher_user_id=int(teacher_user_id), class_id=class_id
    )
    return {
        "periods": out.get("periods") or [],
        "skipped": out.get("skipped") or [],
        "previews": out.get("previews") or [],
        "classes": out.get("classes") or staff_award_periods(school, int(teacher_user_id)),
    }


def _assemble_public_board(school: Any) -> dict[str, Any]:
    """Build the public card list.

    The Shoutout card always follows the teacher's current pick. Most
    Engaged comes from ``_engaged_display`` (snapshot while frozen, else the
    live ranking, plus held cards). Names are always looked up now.

    Args:
        school: ``SchoolDB`` instance.

    Returns:
        ``{cards: [...]}`` with ids removed and empty cards dropped.
    """
    cards = []
    award = _public_card(school, _featured_card(school))
    if award is not None:
        cards.append(award)
    for entry in _engaged_display(school):
        card = entry["card"]
        if entry["form"] == "snapshot":
            public = _frozen_public_card(school, card)
        else:
            public = _public_card(school, card)
        if public is not None:
            public.update(_period_fields(school, card, entry["through"]))
            cards.append(public)
    return {"cards": cards}


def celebrated_students(school: Any) -> list[dict[str, Any]]:
    """Students the public board is celebrating right now, with roster ids.

    For the reward pop-up (pick an avatar on next login). One row per
    (card, student): a tie gives one row per tied student, and a student on
    two cards appears twice. Ids are game-show ``students`` rows, which are
    per class, so the same learner in two sections has two different ids.
    While frozen, a winner whose id now belongs to someone else (deleted,
    id reused) is skipped by the fingerprint check.

    Args:
        school: ``SchoolDB`` instance.

    Returns:
        ``{card, course, class_id, student_id, name}`` rows in board order.
        Most Engaged rows also carry ``period`` (MCK-133 award period id,
        0 for the first period) so a new period is a new appearance.
    """
    rows: list[dict[str, Any]] = []
    award = _featured_card(school)
    if award.get("name"):
        for ids, label in _public_labels(school, award):
            rows.append(
                {"card": "award", "course": str(award.get("course") or ""), **ids, "name": label}
            )
    for entry in _engaged_display(school):
        card = entry["card"]
        course = str(card.get("course") or "")
        period = int(card.get("period_id") or 0)
        if entry["form"] == "live":
            for ids, label in _public_labels(school, card):
                rows.append(
                    {"card": "engaged", "course": course, **ids, "name": label, "period": period}
                )
            continue
        found = []
        for ref in card.get("students") or []:
            row = _resolve_ref(school, ref)
            if row is not None:
                found.append(
                    {
                        "card": "engaged",
                        "course": course,
                        "class_id": int(ref["class_id"]),
                        "student_id": int(ref["student_id"]),
                        "name": public_student_label(row, course),
                        "period": period,
                    }
                )
        rows.extend(sorted(found, key=lambda r: name_sort_key(r["name"])))
    return rows


def clear_public_celebration_memo() -> None:
    """Drop the in-process public board memo.

    Tests call this when a new ``SchoolDB`` replaces the previous one so a
    reused ``id()`` cannot serve another school's cards.
    """
    with _public_board_lock:
        _public_board_memo["school_id"] = None
        _public_board_memo["at"] = 0.0
        _public_board_memo["payload"] = None


def _copy_public_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Return a detached copy so callers cannot mutate the memo.

    Args:
        payload: Cached ``{cards: [...]}``.

    Returns:
        Shallow copy of the payload and each card.
    """
    cards = []
    for card in payload.get("cards") or []:
        copied = dict(card)
        if isinstance(copied.get("names"), list):
            copied["names"] = list(copied["names"])
        cards.append(copied)
    return {"cards": cards}


def public_celebration_board(
    school: Any,
    *,
    now: float | None = None,
) -> dict[str, Any]:
    """Public celebration cards, memoized for about 60 seconds.

    Only cards with a winner are returned. ``class_id`` and ``student_id``
    are stripped. Names follow ``public_student_label``: Codename, else
    first name, else ``A student in <course>``. Each card lists every tied
    student in ``names``; ``name`` is the same list joined with ", ".
    While ``celebrations_frozen()``, Most Engaged winners come from the
    saved snapshot (see ``frozen_celebration_snapshot``); names are looked
    up on every rebuild.

    Args:
        school: ``SchoolDB`` instance.
        now: Monotonic timestamp for tests. Production omits it.

    Returns:
        ``{cards: [...]}`` safe to send to the public landing page.
    """
    stamp = time.monotonic() if now is None else float(now)
    school_id = id(school)
    with _public_board_lock:
        cached = _public_board_memo
        payload = cached.get("payload")
        if (
            cached.get("school_id") == school_id
            and isinstance(payload, dict)
            and stamp - float(cached.get("at") or 0.0) < PUBLIC_BOARD_TTL_SECONDS
        ):
            return _copy_public_payload(payload)
    fresh = _assemble_public_board(school)
    with _public_board_lock:
        _public_board_memo["school_id"] = school_id
        _public_board_memo["at"] = stamp
        _public_board_memo["payload"] = fresh
    return _copy_public_payload(fresh)


def teacher_course_title(school: Any, cls: dict[str, Any]) -> str:
    """Course title shown on the teacher's dashboard card.

    The card uses the offering's display section code (``MCR3U``,
    ``MCR3U-2``, ``MCF3M``). That rank ignores archived sections. The
    stored ``section_index`` is a different code and is not used here.

    Args:
        school: ``SchoolDB`` instance.
        cls: One ``list_staff_classes`` row, including ``offering_id``.

    Returns:
        The teacher-facing course title, or an empty string.
    """
    offering_id = cls.get("offering_id")
    if offering_id not in (None, ""):
        try:
            offering = school.get_offering(int(offering_id))
        except (KeyError, TypeError, ValueError):
            offering = None
        if offering:
            title = str(offering.get("section_code") or "").strip()
            if title:
                return title
    return str(cls.get("section_code") or cls.get("course_code") or "").strip()


def celebration_candidates(school: Any, teacher_user_id: int) -> list[dict[str, Any]]:
    """Codenames this teacher can feature on the Shoutout card.

    Args:
        school: ``SchoolDB`` instance.
        teacher_user_id: Staff user id.

    Returns:
        Sorted ``{class_id, student_id, name, course}`` rows.
    """
    out: list[dict[str, Any]] = []
    for cls in _classes_on_dashboard(school, int(teacher_user_id)):
        class_id = int(cls["id"])
        course = teacher_course_title(school, cls)
        with school.game._lock:
            students = [
                dict(row)
                for row in school.game.conn.execute(
                    "SELECT * FROM students WHERE class_id = ? ORDER BY first_name",
                    (class_id,),
                )
            ]
        for student in students:
            if int(student.get("is_test_student") or 0):
                continue
            out.append(
                {
                    "class_id": class_id,
                    "student_id": int(student["id"]),
                    "name": student_public_name(student),
                    "course": course,
                }
            )
    out.sort(key=lambda row: (row["course"], row["name"].lower()))
    return out


def set_featured_award(
    school: Any,
    *,
    teacher_user_id: int,
    class_id: int | None,
    student_id: int | None,
    blurb: str = "",
) -> dict[str, Any]:
    """Save or clear the teacher-picked Shoutout student.

    Args:
        school: ``SchoolDB`` instance.
        teacher_user_id: Acting staff user.
        class_id: Class of the featured student, or None to clear.
        student_id: Featured student, or None to clear.
        blurb: Optional one-line celebration.

    Returns:
        Updated featured card.

    Raises:
        ValueError: Unknown student or class the teacher does not own.
    """
    if class_id is None or student_id is None:
        school.set_school_setting(SETTING_FEATURED_AWARD, "")
        school.set_school_setting(SETTING_FEATURED_AWARD_ID, "")
        return _featured_card(school)
    if not school.teacher_owns_class(int(teacher_user_id), int(class_id)):
        raise ValueError("That class is not yours to celebrate.")
    with school.game._lock:
        row = school.game.conn.execute(
            "SELECT * FROM students WHERE id = ? AND class_id = ?",
            (int(student_id), int(class_id)),
        ).fetchone()
    if row is None:
        raise ValueError("That Name is not on this roster.")
    payload = {
        "class_id": int(class_id),
        "student_id": int(student_id),
        "blurb": str(blurb or "").strip()[:240],
        "fp": _student_fp(school, int(class_id), int(student_id), _roster_token(row)),
    }
    # MCK-116: ``featured_at`` marks one featured appearance for the avatar
    # reward. Re-saving the same student (a new blurb) keeps it, so it never
    # re-grants; featuring someone new (or a new student on a reused id)
    # starts a new appearance.
    previous = _award_payload(school)
    if previous and _same_award_student(previous, payload):
        if previous.get("featured_at"):
            payload["featured_at"] = previous["featured_at"]
    else:
        payload["featured_at"] = datetime.now(timezone.utc).isoformat(timespec="microseconds")
    school.set_school_setting(SETTING_FEATURED_AWARD, json.dumps(payload))
    _set_award_identity(school, payload)
    return _featured_card(school)


def _setting_ids(school: Any, key: str) -> dict[str, Any] | None:
    """One JSON setting with int ``class_id`` / ``student_id``, or None."""
    raw = school.get_school_setting(key, "") or ""
    if not str(raw).strip():
        return None
    try:
        payload = json.loads(raw)
        if not isinstance(payload, dict):
            return None
        return {
            **payload,
            "class_id": int(payload.get("class_id")),
            "student_id": int(payload.get("student_id")),
        }
    except (json.JSONDecodeError, TypeError, ValueError):
        return None


def _same_award_student(a: dict[str, Any], b: dict[str, Any]) -> bool:
    """Same roster row: same ids and, when both carry one, the same ``fp``."""
    if (a["class_id"], a["student_id"]) != (b["class_id"], b["student_id"]):
        return False
    fa, fb = str(a.get("fp") or ""), str(b.get("fp") or "")
    return not (fa and fb) or hmac.compare_digest(fa, fb)


def _set_award_identity(school: Any, award: dict[str, Any]) -> None:
    """Store the Shoutout identity (MCK-116) beside the Shoutout setting."""
    ident = {
        "class_id": int(award["class_id"]),
        "student_id": int(award["student_id"]),
        "fp": str(award.get("fp") or ""),
    }
    if award.get("featured_at"):
        ident["featured_at"] = str(award["featured_at"])
    school.set_school_setting(SETTING_FEATURED_AWARD_ID, json.dumps(ident))


def _award_payload(school: Any) -> dict[str, Any] | None:
    """The stored Shoutout with int ids, or None when unset or bad.

    MCK-116: ``fp`` and ``featured_at`` come from the identity setting when
    the Shoutout setting lost them (rewritten by a rollback build) and the
    identity names the same student, so one Shoutout keeps one reward key.
    """
    award = _setting_ids(school, SETTING_FEATURED_AWARD)
    if award is None:
        return None
    ident = _setting_ids(school, SETTING_FEATURED_AWARD_ID)
    if ident is not None and _same_award_student(ident, award):
        for key in ("fp", "featured_at"):
            if not award.get(key) and ident.get(key):
                award[key] = ident[key]
    return award


def _award_owner_row(school: Any, award: dict[str, Any]) -> dict[str, Any] | None:
    """Live roster row the Shoutout points at, or None when it is stale.

    None when the student was deleted or moved, or (MCK-116 MED-2) the id
    now belongs to someone else: ``fp`` (``_student_fp``, the #212 frozen
    board check) no longer matches the row's never-changing ``row_uid``.
    """
    row = _roster_row(school, award.get("class_id"), award.get("student_id"))
    if row is None or int(row.get("class_id") or 0) != int(award["class_id"]):
        return None
    want = str(award.get("fp") or "")
    if want:
        have = _student_fp(
            school, int(award["class_id"]), int(award["student_id"]), _roster_token(row)
        )
        if not hmac.compare_digest(want, have):
            return None
    return row


def forget_featured_students(school: Any, class_id: int, student_ids: Any) -> bool:
    """Clear the Shoutout when its roster row is deleted or replaced (MED-2).

    ``students.id`` can be reused, so a pointer left behind would hand the
    Shoutout (and its avatar reward) to the next new student on that id.

    Args:
        school: ``SchoolDB`` instance.
        class_id: Class the rows were removed from.
        student_ids: Removed ``students.id`` values.

    Returns:
        True when the Shoutout pointed at one of them and was cleared.
    """
    ids = {int(x) for x in student_ids or []}
    award = _setting_ids(school, SETTING_FEATURED_AWARD)
    ident = _setting_ids(school, SETTING_FEATURED_AWARD_ID)
    hit = False
    for key, row in ((SETTING_FEATURED_AWARD, award), (SETTING_FEATURED_AWARD_ID, ident)):
        if row is not None and row["class_id"] == int(class_id) and row["student_id"] in ids:
            school.set_school_setting(key, "")
            hit = True
    if hit:
        clear_public_celebration_memo()
    return hit




def _engaged_grant_exists(
    school: Any, class_id: int, student_id: int, source_ref: str
) -> bool:
    """True when this student already has an engaged grant under ``source_ref``."""
    try:
        with school._lock:
            row = school.conn.execute(
                """
                SELECT 1 FROM avatar_reward_grants
                WHERE class_id = ? AND student_id = ? AND source = 'engaged'
                  AND source_ref = ?
                LIMIT 1
                """,
                (int(class_id), int(student_id), str(source_ref)),
            ).fetchone()
        return row is not None
    except Exception:  # noqa: BLE001
        return False


def reward_appearances(school: Any) -> list[dict[str, Any]]:
    """Featured appearances that earn a Celebrations avatar reward (MCK-116 S1).

    Built on ``celebrated_students``, so it is exactly who the public board
    features right now: the Shoutout, plus every tied Most Engaged winner per
    course (frozen snapshot while frozen). Each row names its appearance:

    * Most Engaged: ``engaged:<semester>:<freeze epoch>:<course>``, plus
      ``:p<period>`` once the class has had a Start fresh (MCK-133 award
      period id; the first period, 0, keeps the bare key so grants made
      before MCK-133 are never repeated). A login, a reload or a re-taken
      snapshot in the same epoch and period is the same appearance; a new
      epoch (board unfrozen and frozen again) or a new award period is a
      new one.
    * Shoutout: ``shoutout:<featured_at>`` (set when a teacher features a new
      student; a blurb edit keeps it, and so does a rollback build's rewrite,
      via the identity setting). An older setting without ``featured_at``
      uses ``shoutout:c<class>:s<student>``; ``sync_avatar_reward_grants``
      never lets both keys grant the same Shoutout (LOW-4). The Shoutout
      only counts while its ``fp`` still matches the roster row (MED-2).

    Args:
        school: ``SchoolDB`` instance.

    Returns:
        ``{class_id, student_id, source, source_ref, award_title}`` rows.
    """
    rows = celebrated_students(school)
    if not rows:
        return []
    semester_id = _active_semester_id(school)
    epoch = _freeze_epoch(school) or "-"
    award = _award_payload(school)
    if award is not None and not award.get("fp"):
        # A pre-#221 Shoutout has no fingerprint: pin the row it names now so
        # a later id reuse cannot inherit it.
        owner = _award_owner_row(school, award)
        if owner is not None:
            award["fp"] = _student_fp(
                school, award["class_id"], award["student_id"], _roster_token(owner)
            )
            _set_award_identity(school, award)
    out: list[dict[str, Any]] = []
    for row in rows:
        ids = {"class_id": int(row["class_id"]), "student_id": int(row["student_id"])}
        if row.get("card") == "award":
            if award is None or (award["class_id"], award["student_id"]) != (
                ids["class_id"], ids["student_id"]
            ):
                continue
            if _award_owner_row(school, award) is None:
                continue
            featured_at = str(award.get("featured_at") or "")
            if featured_at:
                ref = f"shoutout:{featured_at}"
            else:
                ref = shoutout_fallback_ref(ids["class_id"], ids["student_id"])
            out.append(
                {**ids, "source": "shoutout", "source_ref": ref,
                 "featured_at": featured_at or None,
                 "award_title": WONDER_COPY["award_title"]}
            )
        elif row.get("card") == "engaged":
            course = str(row.get("course") or "")
            if not course or semester_id is None:
                continue
            # MCK-133: a new award period is a new appearance.
            period = int(row.get("period") or 0)
            bare_ref = f"engaged:{semester_id}:{epoch}:{course}"
            if (
                period
                and _engaged_grant_exists(
                    school, ids["class_id"], ids["student_id"], bare_ref
                )
                and not _engaged_grant_exists(
                    school,
                    ids["class_id"],
                    ids["student_id"],
                    f"{bare_ref}:p{period}",
                )
            ):
                period = 0
            suffix = f":p{period}" if period else ""
            out.append(
                {**ids, "source": "engaged",
                 "source_ref": f"{bare_ref}{suffix}",
                 "award_title": WONDER_COPY["engaged_title"]}
            )
    return out


def shoutout_fallback_ref(class_id: int, student_id: int) -> str:
    """Reward key of a Shoutout saved without ``featured_at`` (pre-#221)."""
    return f"shoutout:c{int(class_id)}:s{int(student_id)}"


def reward_title(source: str) -> str:
    """Board card title for a grant source, as the board shows it (Wonder copy)."""
    return WONDER_COPY["award_title"] if source == "shoutout" else WONDER_COPY["engaged_title"]
