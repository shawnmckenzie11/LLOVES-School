"""MCK-543: weekly student engagement report, computed when it is opened.

This module is pure. It takes plain values (``WeekInput``) that
``engagement_report_data`` reads from the school database, and returns one
JSON-safe report dict. It writes nothing, stores nothing, and never touches
the gradebook.

Scope for the first release:

* One student, one calendar week, Monday 00:00 through Sunday 23:59:59 in
  America/Toronto.
* Attendance, the student's own engagement, and the student's own
  participation in group work. There is no team or group level.
* A drill-down of live versus catch-up answers, and a correctness
  *interface*: counts of keyed MC, numeric, and ranking-with-``rank_key``
  items. No item is marked right or wrong and no answer key is returned.
* Next steps, the learning-skills grid, and the rubric highlight belong to
  the next ticket and are not in this payload.

The contract says ``name``. That is the student's roster first name (in
ALC, names and codenames are the same value). The payload never carries a
join code, email, run key, or answer key.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any, Mapping, Sequence
from zoneinfo import ZoneInfo

try:
    from engagement_rollup import GROUP_SHARE_SIGNALS, ITEM_SIGNALS, SIGNALS
    from engagement_rubric import (
        format_engagement_level,
        level_for_score,
        load_rubric,
        weighted_score,
    )
    from participation_exclusion import toronto_datetime_from_ended_at
except ImportError:  # pragma: no cover - package-style import
    from lms.engagement_rollup import GROUP_SHARE_SIGNALS, ITEM_SIGNALS, SIGNALS
    from lms.engagement_rubric import (
        format_engagement_level,
        level_for_score,
        load_rubric,
        weighted_score,
    )
    from lms.participation_exclusion import toronto_datetime_from_ended_at

#: Plan gate. ``FEATURE_REGISTRY`` has this key off, so Pro teachers only.
FEATURE_KEY = "weekly_engagement_report"
SCHEMA_VERSION = 1
TORONTO = ZoneInfo("America/Toronto")

# Flip to False (and drop the branch that reads it) once the MCK-542
# production apply is verified. Until then, a week that touches a
# skipped gradebook column or an affected pre-Oct-21 run carries the
# Lesson Slides caveat line.
MCK542_ATTENDANCE_CAVEAT = True
MCK542_SINCE = "2026-10-21"
ATTENDANCE_CAVEAT_TEXT = "Attendance since Oct 21 may be too high. A fix is coming."

STATUS_SCORED = "scored"
STATUS_INSUFFICIENT = "insufficient_evidence"
STATUS_NOT_ENGAGED = "not_engaged"
STATUS_NOT_OFFERED = "not_offered"

#: Group signals that show a student took part in a group activity.
GROUP_ACTION_SIGNALS: tuple[str, ...] = ("group_vote", "group_draft", "group_submit")

_MC_TOKENS = frozenset({"mc", "multiple_choice", "multiple_choice_question"})
_NUMERIC_TOKENS = frozenset({"numeric", "number"})
_RANK_TOKENS = frozenset({"rank", "ranking", "team_rank"})

_STATUS_LABELS = {
    STATUS_INSUFFICIENT: "Not enough evidence",
    STATUS_NOT_ENGAGED: "Not engaged",
    STATUS_NOT_OFFERED: "Nothing to report",
}


@dataclass(frozen=True)
class WeekWindow:
    """One Monday-to-Sunday week in America/Toronto.

    Attributes:
        start: Monday 00:00, Toronto, inclusive.
        end: The next Monday 00:00, Toronto, exclusive.
    """

    start: datetime
    end: datetime

    @property
    def last_instant(self) -> datetime:
        """Sunday 23:59:59, the last second of the week."""
        return self.end - timedelta(seconds=1)

    @property
    def label(self) -> str:
        """Short label such as ``Nov 23–29, 2026``."""
        first, last = self.start.date(), self.last_instant.date()
        if first.year != last.year:
            return f"{first:%b} {first.day}, {first.year} – {last:%b} {last.day}, {last.year}"
        if first.month != last.month:
            return f"{first:%b} {first.day} – {last:%b} {last.day}, {last.year}"
        return f"{first:%b} {first.day}–{last.day}, {last.year}"


def week_window(
    anchor: date | datetime | str | None = None,
    *,
    now: datetime | None = None,
) -> WeekWindow:
    """The Monday-to-Sunday Toronto week that holds ``anchor``.

    Args:
        anchor: A date, a datetime (read in Toronto, naive means Toronto), or
            ``YYYY-MM-DD`` text. ``None`` uses ``now``.
        now: Clock for the ``None`` case. Naive means UTC, like stored stamps.

    Returns:
        The week window.

    Raises:
        ValueError: When ``anchor`` text is not a date.
    """
    if anchor is None:
        moment = now or datetime.now(TORONTO)
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=ZoneInfo("UTC"))
        day = moment.astimezone(TORONTO).date()
    elif isinstance(anchor, datetime):
        day = (anchor if anchor.tzinfo else anchor.replace(tzinfo=TORONTO)).astimezone(
            TORONTO
        ).date()
    elif isinstance(anchor, date):
        day = anchor
    else:
        day = date.fromisoformat(str(anchor).strip()[:10])
    monday = day - timedelta(days=day.weekday())
    next_monday = monday + timedelta(days=7)
    return WeekWindow(
        start=datetime(monday.year, monday.month, monday.day, tzinfo=TORONTO),
        end=datetime(next_monday.year, next_monday.month, next_monday.day, tzinfo=TORONTO),
    )


def in_window(stored: Any, window: WeekWindow) -> bool:
    """True when a stored timestamp falls inside the week.

    A stored stamp with no zone is UTC, the way every ``ended_at`` and
    ``answered_at`` column is written. A blank or invalid stamp is outside.

    Args:
        stored: ISO text from the database.
        window: The week.
    """
    when = toronto_datetime_from_ended_at(str(stored or ""))
    return when is not None and window.start <= when < window.end


def _payload(raw: Any) -> dict[str, Any]:
    """Item JSON as a dict, or ``{}`` when it is blank or invalid."""
    if isinstance(raw, dict):
        return raw
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _has_text(value: Any) -> bool:
    """True for a non-blank scalar or a list with a non-blank entry."""
    if isinstance(value, list):
        return any(_has_text(item) for item in value)
    return value not in (None, "") and bool(str(value).strip())


def keyed_item_type(prompt_kind: str, item_json: Any) -> str | None:
    """``mc``, ``numeric``, ``rank``, or ``None`` when the item has no key.

    Only the *presence* of a usable key is read. The key itself never leaves
    this function.

    * MC: one authored key (``key``, ``correct_ids``, or ``correct_answer``).
    * Numeric: a finite number in the same fields.
    * Rank: a ``rank_key`` that is a valid order of the item's options.

    Args:
        prompt_kind: ``participation_items.prompt_kind``.
        item_json: ``participation_items.item_json`` (text or dict).
    """
    try:
        from live_mc import authored_answer_key, _numeric_expected
        from live_rank import safe_rank_key, safe_rank_options
    except ImportError:  # pragma: no cover - package-style import
        from lms.live_mc import authored_answer_key, _numeric_expected
        from lms.live_rank import safe_rank_key, safe_rank_options

    payload = _payload(item_json)
    kind = str(prompt_kind or "").strip().lower()
    token = str(payload.get("type") or payload.get("kind") or "").strip().lower()
    if kind in _RANK_TOKENS or token in _RANK_TOKENS:
        options = safe_rank_options(
            payload.get("rank_options") or payload.get("options") or payload.get("choices")
        )
        key = safe_rank_key(payload.get("rank_key"), options) if options else None
        return "rank" if key else None
    if kind in _NUMERIC_TOKENS or token in _NUMERIC_TOKENS or payload.get("integer_only"):
        return "numeric" if _numeric_expected(payload) is not None else None
    if kind in _MC_TOKENS or token in _MC_TOKENS:
        return "mc" if authored_answer_key(payload) else None
    return None


@dataclass(frozen=True)
class RunInput:
    """One kept Lesson Slides run that ended inside the week, for one student.

    Attributes:
        ref: Opaque ``r1``, ``r2``... label. The real run key stays out of
            the report.
        label: Lesson label such as ``M3C1``, or ``""`` when unknown.
        ended_on: Toronto calendar date of the end, ``YYYY-MM-DD``.
        attended: ``True`` present, ``False`` absent, ``None`` when the run
            has no usable attendance column.
        rollup_rows: This student's student-scope ``engagement_rollup`` rows.
        individual_offered: Individual opportunities the run offered.
        live_answered: Counted individual answers given live.
        catchup_answered: Counted individual answers given in catch-up.
        skipped: Questions the teacher skipped this student on.
        keyed: Keyed item counts by type (``mc``, ``numeric``, ``rank``).
        official_answered: Official participation earned (Explore adjusted
            score, including teacher bumps and vote or win bonuses).
        official_offered: Official participation denominator.
    """

    ref: str
    label: str
    ended_on: str
    attended: bool | None
    rollup_rows: Sequence[Mapping[str, Any]] = ()
    individual_offered: int = 0
    live_answered: int = 0
    catchup_answered: int = 0
    skipped: int = 0
    keyed: Mapping[str, int] = field(default_factory=dict)
    official_answered: float = 0.0
    official_offered: int = 0


@dataclass(frozen=True)
class WeekInput:
    """Everything the builder needs. Plain values only.

    Attributes:
        class_id: Game-show class id.
        student_id: Roster id.
        name: The student's display name (the ``name`` field of the report).
        window: The week.
        runs: Kept runs that ended in the week, oldest first.
        catchup_in_window: Catch-up answers the student completed inside the
            week on any counted run, including runs from earlier weeks.
            This is answers given in catch-up, not a separate "opened"
            flag.
        attendance_caveat: True when this week needs the Oct 21 attendance
            caveat (see ``MCK542_ATTENDANCE_CAVEAT``).
        generated_at: Stamp copied into the report, so the same inputs give
            the same report.
    """

    class_id: int
    student_id: int
    name: str
    window: WeekWindow
    runs: Sequence[RunInput]
    catchup_in_window: int = 0
    attendance_caveat: bool = False
    generated_at: str = ""


def pool_cells(
    runs: Sequence[RunInput],
) -> dict[str, dict[str, Any]]:
    """Pool one student's rollup cells across runs, one cell per signal.

    Counts add up. Offered adds up (``None`` when no run offered that
    signal). ``share_of_group`` is the mean of the runs that have one,
    weighted by that run's group items offered; a run with no share is
    left out. The week is then scored once.

    Args:
        runs: Runs in the week.

    Returns:
        Signal to ``{signal, count, offered, share_of_group, team_ids}``.
    """
    counts: dict[str, int] = {}
    offered: dict[str, int | None] = {}
    shares: dict[str, list[tuple[float, int]]] = {}
    seen: set[str] = set()
    for run in runs:
        for row in run.rollup_rows:
            if str(row.get("scope") or "student") != "student":
                continue
            signal = str(row.get("signal") or "")
            if signal not in SIGNALS:
                continue
            seen.add(signal)
            counts[signal] = counts.get(signal, 0) + int(row.get("count") or 0)
            if row.get("offered") is not None:
                offered[signal] = (offered.get(signal) or 0) + int(row["offered"])
            else:
                offered.setdefault(signal, None)
            if row.get("share_of_group") is not None and signal in GROUP_SHARE_SIGNALS:
                weight = int(row["offered"]) if row.get("offered") not in (None, "") else 0
                if weight <= 0:
                    weight = 1
                shares.setdefault(signal, []).append(
                    (float(row["share_of_group"]), weight)
                )
    cells: dict[str, dict[str, Any]] = {}
    for signal in SIGNALS:
        if signal not in seen:
            continue
        share_list = shares.get(signal)
        if share_list:
            total_w = sum(w for _s, w in share_list)
            pooled = (
                sum(share * w for share, w in share_list) / total_w if total_w else None
            )
        else:
            pooled = None
        cells[signal] = {
            "signal": signal,
            "count": counts.get(signal, 0),
            "offered": offered.get(signal),
            "share_of_group": (round(pooled, 6) if pooled is not None else None),
        }
    return cells


def _team_ids(runs: Sequence[RunInput]) -> list[int]:
    """Every team id the student's rollup rows name, sorted."""
    ids: set[int] = set()
    for run in runs:
        for row in run.rollup_rows:
            if row.get("team_id") not in (None, ""):
                ids.add(int(row["team_id"]))
    return sorted(ids)


def _attendance(runs: Sequence[RunInput], *, caveat: bool = False) -> dict[str, Any]:
    """Present, missed, and unavailable run counts, plus an optional caveat."""
    present = sum(1 for run in runs if run.attended is True)
    missed = sum(1 for run in runs if run.attended is False)
    unavailable = sum(1 for run in runs if run.attended is None)
    out: dict[str, Any] = {
        "present": present,
        "missed": missed,
        "held": len(runs),
        "unavailable": unavailable,
        "data_quality": "unavailable" if unavailable else "ok",
        "caveat": bool(caveat),
    }
    if caveat:
        out["note"] = ATTENDANCE_CAVEAT_TEXT
    return out


def _evidence_rows(cells: Mapping[str, Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Compact signal list for the drill-down, in fixed signal order."""
    rows: list[dict[str, Any]] = []
    for signal in SIGNALS:
        cell = cells.get(signal)
        if not cell:
            continue
        count = int(cell.get("count") or 0)
        if count <= 0 and cell.get("offered") in (None, 0):
            continue
        rows.append(
            {
                "signal": signal,
                "count": count,
                "offered": cell.get("offered"),
                "share_of_group": cell.get("share_of_group"),
            }
        )
    return rows


def _official_number(value: float) -> float | int:
    """Round an official earned total, keeping a whole number as an int."""
    rounded = round(float(value), 2)
    return int(rounded) if rounded == int(rounded) else rounded


def build_weekly_report(

    data: WeekInput,
    *,
    rubric: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build one student's weekly report. Same input, same output.

    Status rules, in order:

    1. No kept run ended in the week: ``insufficient_evidence`` when the
       student still did catch-up that week, else ``not_offered``.
    2. No live attendance and no catch-up: ``not_engaged``. No level.
    3. Attended or did catch-up, but nothing individual or group was offered
       while present: ``not_offered``.
    4. Logged evidence below the rubric floor: ``insufficient_evidence``. No
       level, never L1.
    5. Otherwise ``scored`` with a 1-4 draft level.

    Args:
        data: Inputs from ``engagement_report_data`` (or a test).
        rubric: Optional rubric override. Defaults to the shipped config.

    Returns:
        A dict that ``json.dumps`` accepts.
    """
    cfg = rubric or load_rubric()
    runs = list(data.runs)
    cells = pool_cells(runs)
    score, evidence = weighted_score(cells, cfg)
    floor = int(cfg.get("evidence_floor") or 0)

    live_answered = sum(run.live_answered for run in runs)
    catchup_answered = sum(run.catchup_answered for run in runs)
    offered = sum(run.individual_offered for run in runs)
    official_answered = sum(run.official_answered for run in runs)
    official_offered = sum(run.official_offered for run in runs)
    attendance = _attendance(runs, caveat=bool(data.attendance_caveat))
    logged_in_unavailable_run = any(
        run.attended is None
        and any(int(row.get("count") or 0) > 0 for row in run.rollup_rows)
        for run in runs
    )
    attended_any = attendance["present"] > 0 or logged_in_unavailable_run
    catchup_any = catchup_answered > 0 or int(data.catchup_in_window) > 0

    item_offered = sum(
        int(cells[sig]["offered"] or 0) for sig in ITEM_SIGNALS if sig in cells
    )
    group_offered = max(
        (int(cells[sig]["offered"] or 0) for sig in GROUP_ACTION_SIGNALS if sig in cells),
        default=0,
    )
    actions = {
        sig: int(cells[sig]["count"]) if sig in cells else 0 for sig in GROUP_ACTION_SIGNALS
    }
    actions_total = sum(actions.values())

    if not runs:
        status = STATUS_INSUFFICIENT if catchup_any else STATUS_NOT_OFFERED
    elif not attended_any and not catchup_any:
        status = STATUS_NOT_ENGAGED
    elif item_offered <= 0 and offered <= 0:
        status = STATUS_NOT_OFFERED
    elif score is None or (floor > 0 and evidence < floor):
        status = STATUS_INSUFFICIENT
    else:
        status = STATUS_SCORED
    level = level_for_score(score, cfg) if status == STATUS_SCORED else None

    if status == STATUS_SCORED:
        label = format_engagement_level(level, cfg)
        explanation = (
            f"{evidence} logged signal(s) this week, pooled across "
            f"{len(runs)} lesson(s)."
        )
    else:
        label = _STATUS_LABELS[status]
        explanation = {
            STATUS_INSUFFICIENT: (
                f"Only {evidence} logged signal(s) this week. That is below the "
                f"evidence floor ({floor}), so no level is suggested."
            ),
            STATUS_NOT_ENGAGED: "No live attendance and no catch-up work this week.",
            STATUS_NOT_OFFERED: "No questions were offered while the student was present.",
        }[status]

    keyed = {"mc": 0, "numeric": 0, "rank": 0}
    for run in runs:
        for kind in keyed:
            keyed[kind] += int(run.keyed.get(kind, 0))

    return {
        "schema_version": SCHEMA_VERSION,
        "scope": "student",
        "subject": {"student_id": int(data.student_id), "name": str(data.name or "")},
        "reporting_period": {
            "type": "week",
            "class_id": int(data.class_id),
            "week_start": data.window.start.date().isoformat(),
            "starts_at": data.window.start.isoformat(),
            "ends_at": data.window.last_instant.isoformat(),
            "week_label": data.window.label,
            "timezone": "America/Toronto",
            "runs": [
                {"ref": run.ref, "label": run.label, "ended_on": run.ended_on}
                for run in runs
            ],
        },
        "status": status,
        "quick": {
            "attendance": attendance,
            "individual": {
                "answered": live_answered + catchup_answered,
                "offered": offered,
                "official": {
                    "answered": _official_number(official_answered),
                    "offered": int(official_offered),
                },
                "status": status,
                "level": level,
                "label": label,
                "explanation": explanation,
                "score": round(score, 3) if status == STATUS_SCORED and score is not None else None,
                "evidence": evidence,
            },
            "group_work": {
                "team_ids": _team_ids(runs),
                "activities_offered": group_offered,
                "actions": actions,
                "actions_total": actions_total,
                "skipped_activities": sum(run.skipped for run in runs),
                "no_group_answer": group_offered > 0 and actions_total == 0,
            },
        },
        "detail": {
            "live_vs_catchup": {
                "live_answered": live_answered,
                "catchup_answered": catchup_answered,
                "offered": offered,
                "still_open": max(0, offered - live_answered - catchup_answered),
                "catchup_completed_in_week": int(data.catchup_in_window),
            },
            "correctness": {
                "status": "interface_only",
                "keyed_item_count": sum(keyed.values()),
                "types": keyed,
            },
            "signals": _evidence_rows(cells),
            "per_run": [
                {
                    "ref": run.ref,
                    "label": run.label,
                    "ended_on": run.ended_on,
                    "attended": run.attended,
                    "individual": {
                        "answered": run.live_answered + run.catchup_answered,
                        "offered": run.individual_offered,
                        "live_answered": run.live_answered,
                        "catchup_answered": run.catchup_answered,
                        "official": {
                            "answered": _official_number(run.official_answered),
                            "offered": int(run.official_offered),
                        },
                    },
                    "skipped_activities": run.skipped,
                }
                for run in runs
            ],
        },
        "rubric": {
            "version": cfg.get("version"),
            "level_label": cfg.get("level_label"),
            "blind_spots": list(cfg.get("blind_spots") or []),
        },
        "generated_at": str(data.generated_at or ""),
    }
