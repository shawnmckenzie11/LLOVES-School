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
* Next steps, the learning-skills grid, and the rubric highlight are also
  computed here and never feed course marks.

The contract says ``name``. That is the student's roster first name (in
ALC, names and codenames are the same value). The payload never carries a
join code, email, run key, or answer key.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from functools import lru_cache
from pathlib import Path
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
    from participation import BANDS, level_for, percent
    from participation_exclusion import toronto_datetime_from_ended_at
except ImportError:  # pragma: no cover - package-style import
    from lms.engagement_rollup import GROUP_SHARE_SIGNALS, ITEM_SIGNALS, SIGNALS
    from lms.engagement_rubric import (
        format_engagement_level,
        level_for_score,
        load_rubric,
        weighted_score,
    )
    from lms.participation import BANDS, level_for, percent
    from lms.participation_exclusion import toronto_datetime_from_ended_at

#: Plan gate. ``FEATURE_REGISTRY`` has this key off, so Pro teachers only.
FEATURE_KEY = "weekly_engagement_report"
SCHEMA_VERSION = 1
TORONTO = ZoneInfo("America/Toronto")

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
        has_catchup_answer: At least one catch-up answer row exists for this
            run. None uses the counted catch-up answers.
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
    has_catchup_answer: bool | None = None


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
        generated_at: Stamp copied into the report, so the same inputs give
            the same report.
    """

    class_id: int
    student_id: int
    name: str
    window: WeekWindow
    runs: Sequence[RunInput]
    catchup_in_window: int = 0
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


def _attendance(runs: Sequence[RunInput]) -> dict[str, Any]:
    """Present, missed, and unavailable run counts."""
    present = sum(1 for run in runs if run.attended is True)
    missed = sum(1 for run in runs if run.attended is False)
    unavailable = sum(1 for run in runs if run.attended is None)
    return {
        "present": present,
        "missed": missed,
        "held": len(runs),
        "unavailable": unavailable,
        "data_quality": "unavailable" if unavailable else "ok",
    }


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


@lru_cache(maxsize=1)
def load_next_step_templates() -> dict[str, Any]:
    """Versioned next-step templates shipped with the report."""
    path = Path(__file__).with_name("engagement_next_steps.json")
    return json.loads(path.read_text(encoding="utf-8"))


def _completed(run: RunInput) -> int:
    """Individual opportunities answered in one run."""
    return run.live_answered + run.catchup_answered


def _used_catchup(run: RunInput) -> bool:
    """True when the student has a catch-up answer row for this run."""
    if run.has_catchup_answer is not None:
        return run.has_catchup_answer
    return run.catchup_answered > 0


def _questions(n: int) -> str:
    """A count of questions in words."""
    return f"{n} question" if n == 1 else f"{n} questions"


def _feedback(data: WeekInput, status: str) -> dict[str, Any]:
    """Next steps, learning skills, and the participation rubric for one week."""
    cfg = load_next_step_templates()
    rules = cfg["rules"]
    runs = list(data.runs)
    steps: list[dict[str, Any]] = []

    def add(rule_id: str, text: str, refs: list[str]) -> None:
        """Append one evidence-backed step."""
        if refs:
            steps.append({
                "tier": rules[rule_id]["tier"],
                "rule_id": rule_id,
                "text": text,
                "evidence_refs": list(dict.fromkeys(refs)),
            })

    missed_catchup: list[RunInput] = []
    incomplete: list[RunInput] = []
    grouped: list[RunInput] = []
    responsible: list[str] = []
    organized: list[str] = []
    independent: list[str] = []
    collaborative: list[str] = []
    initiative: list[str] = []
    regulated: list[str] = []
    any_group_action = False

    for run in runs:
        caught_up = _used_catchup(run)
        answered = _completed(run)
        rows = [
            row for row in run.rollup_rows
            if str(row.get("scope") or "student") == "student"
        ]
        group_offered = max(
            (int(row.get("offered") or 0) for row in rows
             if row.get("signal") in GROUP_ACTION_SIGNALS),
            default=0,
        )
        group_actions = sum(
            int(row.get("count") or 0) for row in rows
            if row.get("signal") in GROUP_ACTION_SIGNALS
        )
        any_group_action = any_group_action or group_actions > 0

        if run.attended is False and not caught_up:
            missed_catchup.append(run)
        if run.attended is True and run.individual_offered > 0:
            organized.append(f"{run.ref}:individual")
            if answered < run.individual_offered:
                incomplete.append(run)

        if run.attended is not None:
            responsible.append(f"{run.ref}:attendance")
        if caught_up:
            responsible.append(f"{run.ref}:catch-up")
            initiative.append(f"{run.ref}:catch-up")
        if answered > 0 or any(
            row.get("signal") == "individual_answer" and int(row.get("count") or 0) > 0
            for row in rows
        ):
            independent.append(f"{run.ref}:individual")

        # The rollup records group activity only while the student was present.
        present_for_group = run.attended is True or (
            run.attended is None and (group_offered > 0 or run.skipped > 0)
        )
        if present_for_group and (group_offered > 0 or run.skipped > 0):
            grouped.append(run)
            collaborative.append(f"{run.ref}:group")
            if run.skipped > 0:
                collaborative.append(f"{run.ref}:skip")
        elif present_for_group and group_actions > 0:
            collaborative.append(f"{run.ref}:group")

        for signal in ("board", "artifact"):
            if any(
                row.get("signal") == signal and int(row.get("count") or 0) > 0
                for row in rows
            ):
                initiative.append(f"{run.ref}:{signal}")
        if run.attended is False and run.catchup_answered > 0:
            regulated.append(f"{run.ref}:catch-up")

    if int(data.catchup_in_window) > 0:
        responsible.append("week:catch-up")
        initiative.append("week:catch-up")

    if status == STATUS_NOT_ENGAGED:
        refs = [f"{run.ref}:attendance" for run in runs]
        add("S0", rules["S0"]["text"], refs)
        regulated = refs + regulated

    if missed_catchup:
        remaining = sum(
            max(0, run.individual_offered - _completed(run)) for run in missed_catchup
        )
        rule = rules["S1"]
        multiple = len(missed_catchup) > 1
        if remaining:
            template = rule["multiple"] if multiple else rule["text"]
        else:
            template = rule["multiple_no_questions"] if multiple else rule["no_questions"]
        add(
            "S1",
            template.format(questions=_questions(remaining)),
            [f"{run.ref}:attendance" for run in missed_catchup],
        )

    if incomplete:
        attended = [run for run in runs if run.attended is True and run.individual_offered > 0]
        answered = sum(min(_completed(run), run.individual_offered) for run in attended)
        offered = sum(run.individual_offered for run in attended)
        add(
            "S2",
            rules["S2"]["text"].format(
                answered=answered,
                offered=offered,
                remaining=_questions(offered - answered),
            ),
            [f"{run.ref}:individual" for run in incomplete],
        )

    if grouped and not any_group_action:
        skipped = [run for run in grouped if run.skipped > 0]
        rule = rules["S3"]
        add(
            "S3",
            rule["text"].format(skip_clause=rule["skip_clause"] if skipped else ""),
            [f"{run.ref}:group" for run in grouped]
            + [f"{run.ref}:skip" for run in skipped],
        )

    steps = steps[: int(cfg["max_steps"])]
    lessons = {
        run.ref: f"{run.label or 'Lesson'} ({run.ended_on})" for run in runs
    }
    evidence_names = {
        "attendance": "attendance",
        "catch-up": "catch-up",
        "individual": "individual questions",
        "group": "group work",
        "skip": "teacher skip",
    }
    for step in steps:
        step["evidence"] = [
            f"{lessons[ref.split(':')[0]]}: {evidence_names[ref.split(':')[1]]}"
            for ref in step["evidence_refs"]
        ]

    skills = [
        {
            "skill": name,
            "related": bool(refs),
            "evidence_refs": list(dict.fromkeys(refs)),
        }
        for name, refs in (
            ("Responsibility", responsible),
            ("Organization", organized),
            ("Independent Work", independent),
            ("Collaboration", collaborative),
            ("Initiative", initiative),
            ("Self-regulation", regulated),
        )
    ]

    answered = sum(_completed(run) for run in runs)
    offered = sum(run.individual_offered for run in runs)
    pct = percent(answered, offered)
    show = status not in (STATUS_NOT_ENGAGED, STATUS_INSUFFICIENT, STATUS_NOT_OFFERED)
    highlighted = level_for(pct) if show and pct is not None else None
    bands: list[dict[str, Any]] = []
    upper: int | None = None
    for index, (level, floor) in enumerate(BANDS):
        bands.append({
            "level": level,
            "label": f"L{level}",
            "range": f"{floor}–{100 if upper is None else upper}",
            "highlighted": highlighted == level,
        })
        upper = floor - 1
    bands.append({
        "level": 0,
        "label": "Below L1",
        "range": f"<{BANDS[-1][1]}",
        "highlighted": highlighted == 0,
    })

    return {
        "next_steps": steps,
        "next_steps_version": cfg["version"],
        "tier3_placeholder": {
            "tier": 3,
            "rule_id": "S5",
            "placeholder": True,
            "text": rules["S5"]["text"],
        },
        "learning_skills": skills,
        "participation_rubric": {
            "answered": answered,
            "offered": offered,
            "percent": round(pct, 1) if pct is not None else None,
            "level": highlighted,
            "highlighted": highlighted is not None,
            "bands": bands,
            "feeds_course_marks": False,
        },
    }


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
    attendance = _attendance(runs)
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

    report = {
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
    report.update(_feedback(data, status))
    return report
