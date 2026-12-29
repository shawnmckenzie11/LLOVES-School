"""MCK-548: Explore grid and teacher score changes for one Lesson Slides run.

A teacher change is one row per cell in ``participation_cell_changes``,
keyed on (class, run, question, student). It never touches
``participation_answers``. Explore, the module participation rollup, and
the gradebook participation column read cells through ``read_run_cells``,
which applies changes on top of the auto score. Attendance and the live
credit ledger do not read changes.

"Undo change" deletes the row, so the cell falls back to the auto score.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS participation_cell_changes (
    class_id INTEGER NOT NULL,
    run_key TEXT NOT NULL,
    question_key TEXT NOT NULL,
    student_id INTEGER NOT NULL,
    participated INTEGER CHECK (participated IN (0, 1)),
    correct INTEGER CHECK (correct IN (0, 1)),
    correct_points INTEGER,
    changed_by INTEGER,
    changed_at TEXT NOT NULL,
    PRIMARY KEY (class_id, run_key, question_key, student_id)
);
CREATE INDEX IF NOT EXISTS idx_participation_cell_changes_student
    ON participation_cell_changes (class_id, student_id);
"""

#: Question types a teacher may change (MCK-634 added ranking and syw).
EDITABLE_BUCKETS = frozenset({"mc", "numeric", "poll", "ranking", "syw"})
#: Types that are editable only while the item is counted (weight above 0), so a
#: weight-0 group board keeps the read-only look.
COUNTED_ONLY_BUCKETS = frozenset({"ranking", "syw"})
#: Types with a Correct switch. Poll, Ranking and Show Your Work have none.
CORRECT_BUCKETS = frozenset({"mc", "numeric"})
_MAX_ANSWER_TEXT = 200


class ExploreError(ValueError):
    """A change the server refuses, with the HTTP status to send."""

    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = int(status)


def ensure_schema(conn: sqlite3.Connection) -> None:
    """Create the change table. Safe to run on every boot."""
    conn.executescript(SCHEMA)
    cols = {row[1] for row in conn.execute("PRAGMA table_info(participation_cell_changes)")}
    if "correct_points" not in cols:
        try:
            conn.execute("ALTER TABLE participation_cell_changes ADD COLUMN correct_points INTEGER")
        except sqlite3.OperationalError as exc:
            if "duplicate column" not in str(exc).lower():
                raise


def delete_run_changes(conn: sqlite3.Connection, class_id: int, run_key: str) -> int:
    """Remove every change of one run (discard, entry delete). Caller commits."""
    cur = conn.execute(
        "DELETE FROM participation_cell_changes WHERE class_id = ? AND run_key = ?",
        (int(class_id), str(run_key)),
    )
    return int(cur.rowcount or 0)


def _loads(raw: Any) -> dict[str, Any]:
    try:
        value = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _bucket(payload: dict[str, Any], prompt_kind: str) -> str:
    from lesson_slides_table import lesson_slide_type_bucket

    question = dict(payload)
    if not str(question.get("type") or question.get("kind") or "").strip() and prompt_kind:
        question["type"] = prompt_kind
    return lesson_slide_type_bucket(question)


def _answer_key(payload: dict[str, Any]) -> str:
    return str(
        payload.get("key")
        or payload.get("correct_answer")
        or ((payload.get("correct_ids") or [""])[0])
        or ""
    ).strip()


def _choices(payload: dict[str, Any]) -> list[str]:
    raw = payload.get("choices") or payload.get("options") or []
    out: list[str] = []
    for item in raw if isinstance(raw, list) else []:
        if isinstance(item, dict):
            out.append(str(item.get("text") or item.get("label") or "").strip())
        else:
            out.append(str(item or "").strip())
    return out


def _numeric_match(value: float, expected: float, tolerance: Any, kind: Any) -> bool:
    try:
        window = abs(float(tolerance or 0))
    except (TypeError, ValueError):
        window = 0.0
    if str(kind or "absolute").strip().lower() in {"percent", "percentage", "pct"}:
        if expected == 0:
            return abs(value) <= window
        return abs(value - expected) <= abs(expected) * (window / 100.0)
    return abs(value - expected) <= window


def auto_correct(bucket: str, payload: dict[str, Any], answer: dict[str, Any] | None) -> bool | None:
    """Auto score for one cell: True, False, or None when the question has no key.

    A keyed MC or Numeric question with no answer is False. Polls, Show
    Your Work, ranking, and unkeyed questions are None.

    Args:
        bucket: ``lesson_slide_type_bucket`` value.
        payload: Question JSON from ``participation_items.item_json``.
        answer: Student answer object, or None when they did not answer.
    """
    if bucket not in CORRECT_BUCKETS:
        return None
    raw_key = _answer_key(payload)
    if not raw_key:
        return None
    if not answer:
        return False
    if bucket == "numeric":
        value = answer.get("value", answer.get("text"))
        try:
            return _numeric_match(
                float(str(value).strip()),
                float(raw_key),
                payload.get("tolerance"),
                payload.get("tolerance_kind"),
            )
        except (TypeError, ValueError):
            return str(value or "").strip() == raw_key
    from live_prompt_feedback import choice_letter

    choices = _choices(payload)
    letter = choice_letter(answer, choices)
    key_letter = choice_letter({"choice": raw_key}, choices)
    if letter and key_letter:
        return letter == key_letter
    value = answer.get("choice", answer.get("value", answer.get("text")))
    return str(value or "").strip().casefold() == raw_key.casefold()


def answer_text(bucket: str, payload: dict[str, Any], answer: dict[str, Any] | None) -> str:
    """What the student answered, for the grid cell and the panel middle."""
    if not answer:
        return ""
    if bucket == "syw":
        return str(answer.get("text") or "").strip()[:_MAX_ANSWER_TEXT]
    if bucket == "ranking":
        order = answer.get("order")
        if isinstance(order, list):
            return " > ".join(str(item) for item in order[:6])[:_MAX_ANSWER_TEXT]
    if bucket == "mc":
        from live_prompt_feedback import choice_letter

        choices = _choices(payload)
        letter = choice_letter(answer, choices)
        if letter:
            index = ord(letter) - ord("A")
            label = choices[index] if 0 <= index < len(choices) else ""
            return f"{letter}. {label}".strip(". ").strip()[:_MAX_ANSWER_TEXT] or letter
    for field in ("value", "text", "choice", "share"):
        value = answer.get(field)
        if value not in (None, ""):
            return str(value).strip()[:_MAX_ANSWER_TEXT]
    return ""


def _question_row(
    *,
    question_key: str,
    item_json: str,
    prompt_kind: str,
    offered_at: str,
    record_only: bool,
) -> dict[str, Any]:
    """Build one Explore grid column from stored participation or record JSON."""
    from participation_weight import item_participation_weight

    payload = _loads(item_json)
    bucket = _bucket(payload, str(prompt_kind or ""))
    try:
        from vote_build import is_vote_mc
    except ImportError:
        from lms.vote_build import is_vote_mc

    is_vote = record_only or is_vote_mc(payload)
    try:
        from formative_item import is_formative
    except ImportError:
        from lms.formative_item import is_formative
    formative = is_formative(payload)
    weight = 0 if is_vote else item_participation_weight(
        str(prompt_kind or ""), item_json=item_json
    )
    # Formative points go through Approve & send only — no second Explore path.
    editable = (not record_only) and bucket in EDITABLE_BUCKETS and not is_vote and not formative
    if bucket in COUNTED_ONLY_BUCKETS and int(weight) <= 0:
        editable = False
    return {
        "question_key": str(question_key),
        "bucket": bucket,
        "stem": str(payload.get("text") or payload.get("prompt") or "").strip()[:300],
        "weight": int(weight),
        "max_points": max(1, int(weight)),
        "editable": editable,
        "formative": bool(formative),
        "has_correct": bucket in CORRECT_BUCKETS,
        "record_only": bool(record_only),
        "offered_at": str(offered_at or ""),
        "_payload": payload,
    }


def run_questions(school: Any, class_id: int, run_key: str) -> list[dict[str, Any]]:
    """Graded participation questions plus vote record columns for one run.

    Counted weights come from ``participation_items`` only. Vote MCs captured
    at End in ``participation_record_items`` appear as read-only review cells
    and never enter catch-up or participation denominators.
    """
    cid = int(class_id)
    key = str(run_key)
    graded: list[dict[str, Any]] = []
    with school._lock:
        rows = school.conn.execute(
            """
            SELECT question_key, item_json, prompt_kind, offered_at
            FROM participation_items
            WHERE class_id = ? AND run_key = ?
            ORDER BY offered_at, rowid
            """,
            (cid, key),
        ).fetchall()
        record_rows = school.conn.execute(
            """
            SELECT question_key, item_json, prompt_kind, offered_at
            FROM participation_record_items
            WHERE class_id = ? AND run_key = ?
            ORDER BY offered_at, rowid
            """,
            (cid, key),
        ).fetchall()
    for row in rows:
        graded.append(
            _question_row(
                question_key=str(row["question_key"]),
                item_json=str(row["item_json"] or "{}"),
                prompt_kind=str(row["prompt_kind"] or ""),
                offered_at=str(row["offered_at"] or ""),
                record_only=False,
            )
        )
    seen = {q["question_key"] for q in graded}
    for row in record_rows:
        qkey = str(row["question_key"] or "")
        if not qkey or qkey in seen:
            continue
        graded.append(
            _question_row(
                question_key=qkey,
                item_json=str(row["item_json"] or "{}"),
                prompt_kind=str(row["prompt_kind"] or ""),
                offered_at=str(row["offered_at"] or ""),
                record_only=True,
            )
        )
        seen.add(qkey)
    graded.sort(key=lambda q: (q.get("offered_at") or "", q["question_key"]))
    return graded


def _board_pointer(body: dict[str, Any]) -> dict[str, Any]:
    """Return ``body`` when it names a stored board copy, else ``{}``.

    Args:
        body: Participation or snapshot answer JSON.
    """
    if not isinstance(body, dict):
        return {}
    if body.get("copy_run_key") and (body.get("copy_board_key") or body.get("board_key")):
        return body
    return {}


def _answers_by_cell(
    school: Any, class_id: int, run_key: str
) -> dict[tuple[int, str], dict[str, Any]]:
    """Every stored answer of the run: participation row plus the live snapshot body."""
    cid = int(class_id)
    key = str(run_key)
    with school._lock:
        rows = school.conn.execute(
            """
            SELECT student_id, question_key, source, answer_json
            FROM participation_answers
            WHERE class_id = ? AND run_key = ? AND student_id IS NOT NULL
            ORDER BY CASE source WHEN 'live' THEN 0 ELSE 1 END
            """,
            (cid, key),
        ).fetchall()
        snaps = school.conn.execute(
            """
            SELECT student_id, question_key, answer_json
            FROM live_result_snapshots
            WHERE class_id = ? AND run_key = ? AND source = 'prompt'
              AND student_id IS NOT NULL
            ORDER BY id
            """,
            (cid, key),
        ).fetchall()
    snapshot: dict[tuple[int, str], dict[str, Any]] = {}
    for row in snaps:
        snapshot[(int(row["student_id"]), str(row["question_key"]))] = _loads(row["answer_json"])
    out: dict[tuple[int, str], dict[str, Any]] = {}
    for row in rows:
        cell = (int(row["student_id"]), str(row["question_key"]))
        if cell in out:
            continue
        body = _loads(row["answer_json"])
        snap = snapshot.get(cell) or {}
        # End used to store participation_answers as {}. The board pointer
        # still lives on the End snapshot (and on later End rows once the
        # capture writes response_json). Prefer the participation row, then
        # the snapshot, so already-ended runs show their boards.
        pointer = _board_pointer(body) or _board_pointer(snap)
        answer = snap or {
            k: v for k, v in body.items() if k not in {"copy_board_key", "copy_run_key", "board_key"}
        }
        out[cell] = {"source": str(row["source"] or ""), "answer": answer, "pointer": pointer}
    with school._lock:
        record_rows = school.conn.execute(
            """
            SELECT student_id, question_key, source, answer_json
            FROM participation_record_answers
            WHERE class_id = ? AND run_key = ? AND student_id IS NOT NULL
            """,
            (cid, key),
        ).fetchall()
    for row in record_rows:
        cell = (int(row["student_id"]), str(row["question_key"]))
        if cell in out:
            continue
        body = _loads(row["answer_json"])
        out[cell] = {
            "source": str(row["source"] or "live"),
            "answer": body,
            "pointer": _board_pointer(body),
        }
    return out


def _changes(school: Any, class_id: int, run_key: str) -> dict[tuple[int, str], dict[str, Any]]:
    with school._lock:
        rows = school.conn.execute(
            """
            SELECT student_id, question_key, participated, correct, correct_points, changed_at
            FROM participation_cell_changes
            WHERE class_id = ? AND run_key = ?
            """,
            (int(class_id), str(run_key)),
        ).fetchall()
    return {
        (int(r["student_id"]), str(r["question_key"])): {
            "participated": r["participated"],
            "correct": r["correct"],
            "correct_points": r["correct_points"],
            "changed_at": str(r["changed_at"] or ""),
        }
        for r in rows
    }



def _formative_cell_states(
    school: Any, class_id: int, run_key: str, questions: list[dict[str, Any]]
) -> dict[tuple[int, str], dict[str, Any]]:
    """Approved or pending Formative rows for one run, keyed by student and question.

    Pending answers have earned 0 and are not participated. Approved rows
    carry the teacher's final points. Catch-up credit is unchanged here
    (MCK-608: post-class board credit stays on the course column).
    """
    keys = [str(q["question_key"]) for q in questions if q.get("formative")]
    if not keys:
        return {}
    placeholders = ",".join("?" * len(keys))
    with school._lock:
        rows = school.conn.execute(
            f"""
            SELECT f.student_id, f.question_key, f.status, f.final_points,
                   f.points_possible_snapshot
            FROM formative_feedback f
            JOIN live_class_sessions s ON s.id = f.live_session_id
            WHERE f.class_id = ? AND s.run_key = ? AND f.question_key IN ({placeholders})
            """,
            (int(class_id), str(run_key), *keys),
        ).fetchall()
        credit = school.conn.execute(
            f"""
            SELECT student_id, question_key, worth, delta, completed
            FROM board_poll_credit
            WHERE run_key = ? AND question_key IN ({placeholders})
            """,
            (str(run_key), *keys),
        ).fetchall()
    from formative_item import STUDENT_STATUSES

    out: dict[tuple[int, str], dict[str, Any]] = {}
    for row in credit:
        if not int(row["completed"] or 0):
            continue
        key = (int(row["student_id"]), str(row["question_key"]))
        worth = int(row["worth"] or 0)
        out[key] = {
            "submitted": True,
            "approved": False,
            "earned": 0,
            "possible": worth or 1,
        }
    for row in rows:
        key = (int(row["student_id"]), str(row["question_key"]))
        approved = str(row["status"] or "") in STUDENT_STATUSES
        possible = int(row["points_possible_snapshot"] or (out.get(key) or {}).get("possible") or 1)
        out[key] = {
            "submitted": True,
            "approved": approved,
            "earned": int(row["final_points"] or 0) if approved else 0,
            "possible": possible,
        }
    return out


def _run_ended_at(school: Any, class_id: int, run_key: str) -> str:
    """Latest End stamp of a run's live sessions, or empty while any is still open."""
    with school._lock:
        rows = school.conn.execute(
            "SELECT ended_at FROM live_class_sessions WHERE class_id = ? AND run_key = ?",
            (int(class_id), str(run_key)),
        ).fetchall()
    stamps = [str(r["ended_at"] or "").strip() for r in rows]
    return "" if not stamps or not all(stamps) else max(stamps)


def _live_credit(
    school: Any,
    class_id: int,
    run_key: str,
    questions: list[dict[str, Any]],
    *,
    ended_only: bool,
) -> dict[tuple[int, str], dict[str, int]]:
    """Live board credit (worth, completed, teacher steps) of one run's Show Your Work items.

    The in-class chip counts credit written up to End (``ended_only``); the module
    rollup counts every row. Only counted, non-formative Show Your Work questions
    are read. Read-only.

    Returns:
        ``{(student_id, question_key): {worth, completed, delta}}``.
    """
    keys = [
        str(q["question_key"])
        for q in questions
        if q.get("bucket") == "syw"
        and not q.get("formative")
        and not q.get("record_only")
        and int(q.get("weight") or 0) > 0
    ]
    if not keys:
        return {}
    ended = _run_ended_at(school, class_id, run_key) if ended_only else ""
    marks = ",".join("?" * len(keys))
    try:
        with school._lock:
            rows = school.conn.execute(
                f"""
                SELECT student_id, question_key, worth, completed, delta
                FROM board_poll_credit
                WHERE run_key = ? AND question_key IN ({marks})
                  AND (? = '' OR updated_at <= ?)
                """,
                (str(run_key), *keys, ended, ended),
            ).fetchall()
    except sqlite3.Error:
        return {}
    return {
        (int(r["student_id"]), str(r["question_key"])): {
            "worth": int(r["worth"] or 0),
            "completed": int(r["completed"] or 0),
            "delta": int(r["delta"] or 0),
        }
        for r in rows
    }


def _live_earned(weight: int, answered: bool, credit: dict[str, int] | None) -> int | None:
    """Points a student actually earned live on one item, held to 0..weight.

    None when the item has no credit row (full weight applies when answered).
    """
    if credit is None:
        return None
    base = int(weight) if (answered or credit["completed"]) else 0
    return max(0, min(int(weight), base + int(credit["delta"])))


def read_run_cells(
    school: Any,
    class_id: int,
    run_key: str,
    *,
    student_ids: list[int] | None = None,
    questions: list[dict[str, Any]] | None = None,
) -> dict[tuple[int, str], dict[str, Any]]:
    """THE score read for one run: raw auto score, adjusted score, and a changed flag.

    Every reader of participation or correctness for a run goes through
    here, so a teacher change shows the same way in Explore, the module
    rollup, and the gradebook.

    Args:
        school: Open school database.
        class_id: Game-show ``classes.id``.
        run_key: Participation run key.
        student_ids: Roster ids to read. Defaults to everyone with an answer or change.
        questions: ``run_questions`` output, when the caller already has it.

    Returns:
        ``{(student_id, question_key): {raw, adjusted, changed, source, answer, pointer}}``
        where ``raw`` and ``adjusted`` are ``{participated: bool, correct: bool|None}``.
    """
    qs = questions if questions is not None else run_questions(school, class_id, run_key)
    answers = _answers_by_cell(school, class_id, run_key)
    changes = _changes(school, class_id, run_key)
    formative_cells = _formative_cell_states(school, class_id, run_key, qs)
    credits = _live_credit(school, class_id, run_key, qs, ended_only=True)
    if student_ids is None:
        ids = sorted({sid for sid, _ in answers} | {sid for sid, _ in changes})
    else:
        ids = [int(s) for s in student_ids]
    out: dict[tuple[int, str], dict[str, Any]] = {}
    for sid in ids:
        for q in qs:
            qkey = q["question_key"]
            stored = answers.get((sid, qkey))
            answer = stored["answer"] if stored else None
            raw = {
                "participated": stored is not None,
                "correct": auto_correct(q["bucket"], q["_payload"], answer if stored else None),
            }
            if q.get("formative"):
                fx = formative_cells.get((sid, qkey), {})
                approved = bool(fx.get("approved"))
                submitted = stored is not None or bool(fx.get("submitted"))
                raw = {
                    "participated": approved,
                    "correct": None,
                    "pending": submitted and not approved,
                    "earned": int(fx.get("earned") or 0) if approved else 0,
                    "possible": int(fx.get("possible") or q.get("weight") or 1),
                }
            adjusted = dict(raw)
            change = changes.get((sid, qkey))
            top = int(q["max_points"])
            points = None if raw["correct"] is None else (top if raw["correct"] else 0)
            if change is not None:
                if change["participated"] is not None:
                    adjusted["participated"] = bool(change["participated"])
                if q["has_correct"]:
                    # Old rows hold only the Correct toggle: correct is full points.
                    if change["correct_points"] is not None:
                        points = min(max(int(change["correct_points"]), 0), top)
                        adjusted["correct"] = points >= top
                    elif change["correct"] is not None:
                        points = top if change["correct"] else 0
                        adjusted["correct"] = bool(change["correct"])
            out[(sid, qkey)] = {
                "raw": raw,
                "adjusted": adjusted,
                "live_earned": _live_earned(
                    int(q.get("weight") or 0), stored is not None, credits.get((sid, qkey))
                ),
                "points": points,
                "max_points": top,
                "changed": change is not None,
                "changed_at": change["changed_at"] if change else "",
                "source": stored["source"] if stored else "",
                "answer": answer,
                "pointer": stored["pointer"] if stored else {},
            }
    return out


def class_has_changes(school: Any, class_id: int) -> bool:
    """Fast path: most classes never have a change, so rollups skip the extra read."""
    try:
        with school._lock:
            row = school.conn.execute(
                "SELECT 1 FROM participation_cell_changes WHERE class_id = ? LIMIT 1",
                (int(class_id),),
            ).fetchone()
    except sqlite3.Error:
        return False
    return row is not None


def module_cell_changes(
    school: Any,
    class_id: int,
    student_id: int,
    pairs: set[str],
    slot_runs: dict[str, str],
) -> dict[str, tuple[bool, int]]:
    """Teacher Participated changes on a module's counted questions, for one student.

    Reads through ``read_run_cells`` so the rollup and Explore agree.

    Args:
        school: Open school database.
        class_id: Game-show ``classes.id``.
        student_id: Roster id.
        pairs: Counted ``slot<US>question_key`` pairs of the module.
        slot_runs: Slot to the run key the module counts.

    Returns:
        ``{pair_key: (adjusted participated, weight, credit_delta)}`` for changed
        cells only. ``credit_delta`` is the teacher's live +/- steps on that Show
        Your Work item, which the module total already carries, so turning the
        cell off removes the item's whole earned credit and nothing else.
    """
    by_run: dict[str, dict[str, str]] = {}
    for pair in pairs:
        slot, _, qkey = str(pair).partition("\x1f")
        run = slot_runs.get(slot)
        if run and qkey:
            by_run.setdefault(run, {})[qkey] = pair
    out: dict[str, tuple[bool, int, int]] = {}
    for run, wanted in by_run.items():
        qs = [q for q in run_questions(school, class_id, run) if q["question_key"] in wanted]
        if not qs:
            continue
        cells = read_run_cells(school, class_id, run, student_ids=[int(student_id)], questions=qs)
        credits = _live_credit(school, class_id, run, qs, ended_only=False)
        for q in qs:
            cell = cells.get((int(student_id), q["question_key"]))
            if not cell or not cell["changed"] or q["weight"] <= 0:
                continue
            credit = credits.get((int(student_id), q["question_key"]))
            out[wanted[q["question_key"]]] = (
                bool(cell["adjusted"]["participated"]),
                int(q["weight"]),
                int(credit["delta"]) if credit else 0,
            )
    return out


def _run_open_for_changes(school: Any, class_id: int, run_key: str) -> None:
    kind = school.participation_run_kind(int(class_id), str(run_key))
    if kind is None:
        with school._lock:
            row = school.conn.execute(
                "SELECT 1 FROM participation_items WHERE class_id = ? AND run_key = ? LIMIT 1",
                (int(class_id), str(run_key)),
            ).fetchone()
        if row is None:
            raise ExploreError("Class not found", 404)
        return
    if int(kind.get("discarded") or 0):
        raise ExploreError("This class was discarded.", 409)


def _run_module_slot(school: Any, class_id: int, run_key: str) -> tuple[str, str]:
    """Module and slot labels stored on participation items for one run."""
    with school._lock:
        row = school.conn.execute(
            """
            SELECT live_module, live_slot FROM participation_items
            WHERE class_id = ? AND run_key = ?
            ORDER BY id ASC LIMIT 1
            """,
            (int(class_id), str(run_key)),
        ).fetchone()
    if row is None:
        return "", ""
    return str(row["live_module"] or "").strip().upper(), str(row["live_slot"] or "").strip().upper()


def _clamp_official_participation(earned: float, offered: int) -> tuple[float, int]:
    """Keep earned within ``0..offered`` for one official total."""
    offered_n = max(0, int(offered))
    earned_n = max(0.0, float(earned))
    if offered_n > 0 and earned_n > offered_n:
        earned_n = float(offered_n)
    return earned_n, offered_n


def _group_run_participation_totals(
    school: Any, class_id: int, run_key: str, student_id: int
) -> tuple[float, int]:
    """Persisted group engagement totals for one student on one run."""
    fracs = school.group_engagement_fractions(
        int(class_id), run_key=str(run_key), omit_empty=False
    )
    text = fracs.get(int(student_id), "0/0")
    return _parse_tier1_parts(str(text))


def run_report_participation_totals(
    school: Any,
    class_id: int,
    run_key: str,
    student_id: int,
    *,
    include_group: bool | None = None,
) -> tuple[float | int, int] | None:
    """Weekly-report-style participation for one run (bonuses included).

    Uses ``participation_run_offered`` and the weighted ``participation_*``
    rows for that ``run_key`` so Explore matches the teacher weekly step and
    the student's module card. Returns ``None`` when the run has no offered
    opportunities and no live session rows.
    """
    from participation_exclusion import sql_exclude_non_counted_participation_run
    from participation_weight import item_participation_weight

    try:
        from vote_build import vote_bonus_adjustment
    except ImportError:
        from lms.vote_build import vote_bonus_adjustment

    key = str(run_key or "").strip()
    if not key:
        return None
    cid = int(class_id)
    sid = int(student_id)
    if include_group is None:
        include_group = school.run_participation_include_group(cid, key)
    session_ids = _live_session_ids_for_run(school, cid, key)
    offered = school.participation_run_offered(
        cid, key, include_individual=True, include_group=False
    )
    if offered <= 0 and not session_ids:
        return None
    mod, slot = _run_module_slot(school, cid, key)
    real = sql_exclude_non_counted_participation_run("p.class_id", "p.run_key")
    pair_expr = "UPPER(p.live_slot) || char(31) || p.question_key"
    with school._lock:
        rows = school.conn.execute(
            f"""
            SELECT {pair_expr} AS pair_key, p.prompt_kind, p.item_json, p.live_slot
            FROM participation_answers a
            INNER JOIN participation_items p
                ON p.class_id = a.class_id AND p.run_key = a.run_key
               AND p.question_key = a.question_key
            WHERE p.class_id = ? AND p.run_key = ? AND a.student_id = ?{real}
            """,
            (cid, key, sid),
        ).fetchall()
    total = 0.0
    seen: set[str] = set()
    for row in rows:
        pair_key = str(row["pair_key"] or "")
        if not pair_key or pair_key in seen:
            continue
        weight = item_participation_weight(
            str(row["prompt_kind"] or ""),
            publish_mode="individual",
            item_json=row["item_json"],
        )
        if weight <= 0:
            continue
        seen.add(pair_key)
        total += weight
    total += vote_bonus_adjustment(
        school, cid, mod, sid, run_key=key, counted_runs_only=True
    )
    # Per-run Explore matches the in-class chip: individual engagement and vote
    # bonuses only, not course-column board poll credit (see module card).
    earned = school._as_participation_count(total)
    offered_n = int(offered)
    if include_group:
        ge, go = _group_run_participation_totals(school, cid, key, sid)
        earned = school._as_participation_count(float(earned) + ge)
        offered_n += int(go)
        earned_n, offered_n = _clamp_official_participation(float(earned), offered_n)
        return school._as_participation_count(earned_n), int(offered_n)
    return school._as_participation_count(earned), int(offered_n)


def _parse_tier1_parts(text: str) -> tuple[float, int]:
    """Split an ``earned/offered`` chip label into numeric parts.

    Args:
        text: Tier-1 fraction, such as ``1.25/7``.

    Returns:
        Earned points (float) and offered denominator (int).
    """
    raw = str(text or "0/0")
    if "/" not in raw:
        return 0.0, 0
    left, right = raw.split("/", 1)
    try:
        earned = float(left)
        offered = int(float(right))
    except ValueError:
        return 0.0, 0
    return earned, offered


def _live_session_ids_for_run(school: Any, class_id: int, run_key: str) -> list[int]:
    """Every ``live_class_sessions`` row for one participation run key."""
    key = str(run_key or "").strip()
    if not key:
        return []
    with school._lock:
        rows = school.conn.execute(
            """
            SELECT id FROM live_class_sessions
            WHERE class_id = ? AND run_key = ?
            ORDER BY id ASC
            """,
            (int(class_id), key),
        ).fetchall()
    return [int(row["id"]) for row in rows]


def live_chip_participation_totals(
    school: Any,
    class_id: int,
    live_session_id: int,
    student_id: int,
    *,
    include_group: bool = True,
) -> tuple[float, int]:
    """In-class chip for one student on one live session: individual plus group.

    Args:
        school: Open school database.
        class_id: Game-show ``classes.id``.
        live_session_id: ``live_class_sessions.id``.
        student_id: Roster id.

    Returns:
        ``(earned, offered)`` from the same card the student's phone shows.
    """
    card = school._live_student_card(int(class_id), int(live_session_id), int(student_id))
    earned, offered = _parse_tier1_parts(str(card.get("tier1") or "0/0"))
    if include_group and card.get("group_activity"):
        ge, go = _parse_tier1_parts(str(card.get("group_engagement") or "0/0"))
        earned += ge
        offered += go
        return _clamp_official_participation(earned, offered)
    return earned, offered


def run_chip_participation_totals(
    school: Any, class_id: int, run_key: str, student_id: int
) -> tuple[float, int] | None:
    """Match the in-class tier-1 chip for one ended run, when a session exists.

    Uses the same ``_live_student_card`` path as the student phone, including
    vote bonuses (not module board-poll credit). When more than one session row shares
    the run key, keeps the tier-1 row with the highest offered count, then the
    highest earned count. Returns ``None`` when this run was seeded without a
    live session row (Explore fixtures keep the weighted grid).

    Args:
        school: Open school database.
        class_id: Game-show ``classes.id``.
        run_key: Participation run key.
        student_id: Roster id.

    Returns:
        ``(earned, offered)`` or ``None``.
    """
    session_ids = _live_session_ids_for_run(school, class_id, run_key)
    if not session_ids:
        return None
    sid = int(student_id)
    cid = int(class_id)
    include_group = school.run_participation_include_group(cid, str(run_key))
    best: tuple[float, int] | None = None
    for live_session_id in session_ids:
        earned, offered = live_chip_participation_totals(
            school, cid, live_session_id, sid, include_group=include_group
        )
        if best is None or offered > best[1] or (offered == best[1] and earned > best[0]):
            best = (earned, offered)
    return best if best is not None else (0.0, 0)


def run_graded_cell_participation_delta(
    cells: dict[tuple[int, str], dict[str, Any]],
    questions: list[dict[str, Any]],
    student_id: int,
    *,
    credit_in_base: bool = True,
) -> float:
    """Weighted delta from teacher Explore edits on graded question cells.

    Cell edits apply on top of the base total without rewriting stored answers.
    Turning Participated off removes what the student actually earned on that
    item: the live earned points (for example 2 of a 3-point board after a live
    step down) when the base carries live credit, else the full weight. Turning
    it on never raises partial credit; it only fills an unanswered cell with the
    full weight. Each cell's adjusted credit stays within 0..weight.

    Args:
        cells: ``read_run_cells`` output for the run.
        questions: ``run_questions`` list for the graded grid.
        student_id: Roster id.
        credit_in_base: True when the base total already includes live board
            credit (the in-class chip); False for the weekly-report totals.

    Returns:
        Points added or removed versus the automatic participated score.
    """
    sid = int(student_id)
    delta = 0.0
    for question in questions:
        weight = int(question.get("weight") or 0)
        if weight <= 0:
            continue
        cell = cells.get((sid, str(question.get("question_key") or "")))
        if cell is None:
            continue
        raw_part = bool(cell["raw"]["participated"])
        adj_part = bool(cell["adjusted"]["participated"])
        if raw_part == adj_part:
            continue
        if adj_part:
            delta += weight
            continue
        # When the item is not in the chip base (credit written after End,
        # or a catch-up answer) ``live_earned`` is None, so off removes the
        # full weight. official_run_participation then floors at 0, which
        # can wipe sibling credit already in the chip (for example 2 → 0).
        # Same as main for a catch-up MC; left as is (MCK-634).
        earned = cell.get("live_earned") if credit_in_base else None
        delta -= weight if earned is None else min(weight, max(0, int(earned)))
    return delta


def official_run_participation(
    school: Any,
    class_id: int,
    run_key: str,
    student_id: int,
    *,
    cells: dict[tuple[int, str], dict[str, Any]] | None = None,
    questions: list[dict[str, Any]] | None = None,
) -> tuple[float, int]:
    """Official participation (earned, offered) for one student on one run.

    This is the same number Explore shows: the in-class chip when a live
    session exists, otherwise the weekly-report totals, plus teacher cell
    edits from :func:`read_run_cells`. Vote and win bonuses are in earned.
    The offered denominator is not increased by a bonus.

    Args:
        school: Open school database.
        class_id: Game-show ``classes.id``.
        run_key: Participation run key.
        student_id: Roster id.
        cells: ``read_run_cells`` output, when the caller already has it.
        questions: ``run_questions`` output, when the caller already has it.

    Returns:
        ``(earned, offered)``. Earned is never negative.
    """
    qs = questions if questions is not None else run_questions(school, class_id, run_key)
    sid = int(student_id)
    if cells is None:
        cells = read_run_cells(
            school, class_id, run_key, student_ids=[sid], questions=qs
        )
    include_group = school.run_participation_include_group(int(class_id), str(run_key))
    chip_totals = run_chip_participation_totals(school, class_id, run_key, sid)
    if chip_totals is not None:
        earned, offered = chip_totals
        cell_delta = run_graded_cell_participation_delta(cells, qs, sid)
        # Vote bonuses can push earned above the tier-1 offered count; match the chip.
        return max(0.0, float(earned) + cell_delta), int(offered)
    report = run_report_participation_totals(
        school, class_id, run_key, sid, include_group=include_group
    )
    if report is not None:
        cell_delta = run_graded_cell_participation_delta(cells, qs, sid, credit_in_base=False)
        earned = max(0.0, float(report[0]) + cell_delta)
        offered = int(report[1])
        if include_group:
            earned, offered = _clamp_official_participation(earned, offered)
        return earned, offered
    part_n = 0.0
    part_of = 0
    for q in qs:
        if int(q.get("weight") or 0) <= 0:
            continue
        part_of += int(q["weight"])
        cell = cells.get((sid, str(q.get("question_key") or "")))
        if cell is not None:
            part_n += int(q["weight"]) * int(cell["adjusted"]["participated"])
    return max(0.0, float(part_n)), int(part_of)


def run_students(school: Any, class_id: int, run_key: str) -> list[dict[str, Any]]:
    """Students in the grid: present or answered, minus test students, sorted by name."""
    from participation_real_students import exclude_participation_answer_student_ids

    cid = int(class_id)
    excluded = exclude_participation_answer_student_ids(cid, school)
    ids: set[int] = set()
    try:
        ids |= {int(s) for s in school.present_student_ids_for_live_class(cid, run_key=str(run_key))}
    except Exception:  # noqa: BLE001 - attendance is a hint, answers still list the student
        pass
    with school._lock:
        for row in school.conn.execute(
            "SELECT DISTINCT student_id FROM participation_answers "
            "WHERE class_id = ? AND run_key = ? AND student_id IS NOT NULL",
            (cid, str(run_key)),
        ):
            ids.add(int(row[0]))
        for row in school.conn.execute(
            "SELECT DISTINCT student_id FROM participation_record_answers "
            "WHERE class_id = ? AND run_key = ? AND student_id IS NOT NULL",
            (cid, str(run_key)),
        ):
            ids.add(int(row[0]))
        roster = {
            int(r["id"])
            for r in school.conn.execute("SELECT id FROM students WHERE class_id = ?", (cid,))
        }
    names = school._student_display_names(cid)
    keep = sorted((ids & roster) - set(excluded), key=lambda s: (names.get(s, "").casefold(), s))
    return [{"student_id": sid, "name": names.get(sid, "")} for sid in keep]


def explore_payload(school: Any, class_id: int, run_key: str) -> dict[str, Any]:
    """Student-by-question grid with Participation and Score per student."""
    from question_board import image_is_background, public_board_image_url

    _run_open_for_changes(school, class_id, run_key)
    qs = run_questions(school, class_id, run_key)
    students = run_students(school, class_id, run_key)
    cells = read_run_cells(
        school, class_id, run_key, student_ids=[s["student_id"] for s in students], questions=qs
    )
    rows: list[dict[str, Any]] = []
    for student in students:
        sid = student["student_id"]
        out_cells: list[dict[str, Any]] = []
        score_n = score_of = 0
        for q in qs:
            cell = cells[(sid, q["question_key"])]
            adj = cell["adjusted"]
            if cell["points"] is not None:
                score_of += cell["max_points"]
                score_n += cell["points"]
            pointer = cell["pointer"]
            board = ""
            if pointer.get("copy_run_key") and (pointer.get("copy_board_key") or pointer.get("board_key")):
                board = f"{pointer['copy_run_key']}|{pointer.get('copy_board_key') or pointer.get('board_key')}"
            out_cell = {
                "question_key": q["question_key"],
                "participated": bool(adj["participated"]),
                "correct": adj["correct"],
                "points": cell["points"],
                "auto_participated": bool(cell["raw"]["participated"]),
                "auto_correct": cell["raw"]["correct"],
                "changed": cell["changed"],
                "source": cell["source"],
                "answer": answer_text(q["bucket"], q["_payload"], cell["answer"]),
                "board_key": board,
            }
            earned_live = cell.get("live_earned")
            if earned_live is not None and cell["raw"]["participated"] and earned_live != q["weight"]:
                # Show Your Work with live +/- steps: the panel shows "2 of 3 live", read-only.
                out_cell["live_earned"] = int(earned_live)
                out_cell["live_possible"] = int(q["weight"])
            if q.get("formative"):
                out_cell["pending"] = bool(adj.get("pending"))
                out_cell["earned"] = int(adj.get("earned") or 0)
                out_cell["possible"] = int(adj.get("possible") or q.get("weight") or 1)
            out_cells.append(out_cell)
        # Explore = official_run_participation (chip or report totals
        # + teacher cell edits). Post-class board credit stays on the
        # course column and is not added here.
        part_n, part_of = official_run_participation(
            school, class_id, run_key, sid, cells=cells, questions=qs
        )
        rows.append(
            {
                **student,
                "cells": out_cells,
                "participation": {"n": part_n, "of": part_of},
                "score": {"n": score_n, "of": score_of},
                "missed": sum(
                    1 for q, c in zip(qs, out_cells) if q["weight"] > 0 and not c["participated"]
                ),
            }
        )
    questions = []
    for index, q in enumerate(qs, start=1):
        payload = q["_payload"]
        questions.append(
            {
                "question_key": q["question_key"],
                "number": index,
                "bucket": q["bucket"],
                "stem": q["stem"],
                "editable": q["editable"],
                "formative": bool(q.get("formative")),
                "has_correct": q["has_correct"],
                "counted": q["weight"] > 0,
                "weight": q["weight"],
                "max_points": q["max_points"],
                "board_background": (
                    public_board_image_url(payload.get("image_url"))
                    if image_is_background(payload)
                    else ""
                ),
            }
        )
    return {"ok": True, "run_key": str(run_key), "questions": questions, "students": rows}


def live_closed_questions(school: Any, session_id: int) -> list[dict[str, Any]]:
    """Closed individual graded questions of a live session, oldest first.

    Same picks as the End capture: individual publish and response mode, no
    vote source, and ``participation_grade`` not 0. The payload is the
    prompt's when it has one, else the playlist item's.

    Args:
        school: Open school database.
        session_id: ``live_class_sessions.id``.

    Returns:
        ``_question_row`` dicts, each with ``prompt_id`` added.
    """
    with school._lock:
        rows = school.conn.execute(
            """
            SELECT i.placement_key, i.item_json, i.prompt_id, i.published_at,
                   pr.payload, COALESCE(pr.kind, '') AS kind
            FROM live_session_items i
            LEFT JOIN live_session_prompts pr ON pr.id = i.prompt_id
            WHERE i.live_session_id = ? AND i.status = 'closed'
              AND i.published_at IS NOT NULL AND i.prompt_id IS NOT NULL
              AND COALESCE(NULLIF(TRIM(i.publish_mode), ''), 'individual') = 'individual'
              AND COALESCE(NULLIF(TRIM(i.response_mode), ''), 'individual') = 'individual'
            ORDER BY i.published_at, i.id
            """,
            (int(session_id),),
        ).fetchall()
    out: list[dict[str, Any]] = []
    for row in rows:
        raw = row["payload"] if str(row["payload"] or "").strip() not in ("", "{}") else row["item_json"]
        payload = _loads(raw)
        if isinstance(payload.get("vote_source"), dict):
            continue
        if payload.get("participation_grade", 1) == 0:
            continue
        question = _question_row(
            question_key=f"item:{row['placement_key']}",
            item_json=str(raw or "{}"),
            prompt_kind=str(row["kind"] or ""),
            offered_at=str(row["published_at"] or ""),
            record_only=False,
        )
        question["prompt_id"] = int(row["prompt_id"])
        out.append(question)
    return out


def live_explore_signature(school: Any, session_id: int) -> tuple:
    """Cheap revision of everything the live grid reads, for caching.

    Args:
        school: Open school database.
        session_id: ``live_class_sessions.id``.
    """
    sid = int(session_id)
    with school._lock:
        session = school.conn.execute(
            "SELECT class_id, COALESCE(engagement_rev, 0) AS engagement_rev "
            "FROM live_class_sessions WHERE id = ?",
            (sid,),
        ).fetchone()
        items = school.conn.execute(
            "SELECT COUNT(*), MAX(updated_at) FROM live_session_items "
            "WHERE live_session_id = ? AND status = 'closed'",
            (sid,),
        ).fetchone()
        answers = school.conn.execute(
            """
            SELECT COUNT(*), MAX(r.updated_at) FROM live_session_responses r
            INNER JOIN live_session_items i ON i.prompt_id = r.prompt_id
            WHERE i.live_session_id = ? AND i.status = 'closed'
            """,
            (sid,),
        ).fetchone()
        roster = 0
        rev = 0
        if session is not None:
            rev = int(session["engagement_rev"] or 0)
            row = school.conn.execute(
                "SELECT COUNT(*) AS n FROM students WHERE class_id = ?",
                (int(session["class_id"]),),
            ).fetchone()
            roster = int(row["n"] if row is not None else 0)
    return (
        tuple(items),
        tuple(answers),
        int(getattr(school, "_live_card_gen", 0)),
        rev,
        roster,
    )


def live_explore_payload(school: Any, session_id: int) -> dict[str, Any]:
    """Read-only live version of the Explore grid for one active session.

    Columns are the closed individual questions. Cells, ``auto_correct`` and
    Score use the Explore code on live responses. Participation is the same
    in-class chip Explore shows for the run. Cached by ``live_explore_signature``.

    Args:
        school: Open school database.
        session_id: ``live_class_sessions.id``.

    Returns:
        ``{ok, session_id, questions, students}`` shaped like ``explore_payload``
        without answer text, boards, or edit flags.
    """
    sid = int(session_id)
    sig = live_explore_signature(school, sid)
    cache = school.__dict__.setdefault("_live_explore_cache", {})
    hit = cache.get(sid)
    if hit is not None and hit[0] == sig:
        return hit[1]
    with school._lock:
        session = school.conn.execute(
            "SELECT class_id FROM live_class_sessions WHERE id = ?", (sid,)
        ).fetchone()
    if session is None:
        raise ExploreError("Session not found", 404)
    cid = int(session["class_id"])
    qs = live_closed_questions(school, sid)
    answers: dict[tuple[int, int], dict[str, Any]] = {}
    if qs:
        marks = ",".join("?" * len(qs))
        with school._lock:
            rows = school.conn.execute(
                f"""
                SELECT student_id, prompt_id, response_json FROM live_session_responses
                WHERE prompt_id IN ({marks}) AND student_id IS NOT NULL
                """,
                [q["prompt_id"] for q in qs],
            ).fetchall()
        for row in rows:
            answers[(int(row["student_id"]), int(row["prompt_id"]))] = _loads(row["response_json"])
    ids = set(school.present_student_ids_for_live_class(cid, session_id=sid))
    ids |= {student for student, _ in answers}
    from participation_real_students import exclude_participation_answer_student_ids

    names = school._student_display_names(cid)
    keep = sorted(
        (ids & set(names)) - set(exclude_participation_answer_student_ids(cid, school)),
        key=lambda s: (names.get(s, "").casefold(), s),
    )
    students: list[dict[str, Any]] = []
    for student in keep:
        cells: list[dict[str, Any]] = []
        score_n = score_of = 0
        for q in qs:
            answer = answers.get((student, q["prompt_id"]))
            correct = auto_correct(q["bucket"], q["_payload"], answer)
            if correct is not None:
                score_of += 1
                score_n += int(correct)
            cells.append({"participated": answer is not None, "correct": correct})
        part_n, part_of = live_chip_participation_totals(school, cid, sid, student)
        students.append(
            {
                "student_id": student,
                "cells": cells,
                "participation": {"n": part_n, "of": part_of},
                "score": {"n": score_n, "of": score_of},
            }
        )
    questions = [
        {
            "question_key": q["question_key"],
            "number": number,
            "bucket": q["bucket"],
            "stem": q["stem"],
            "has_correct": q["has_correct"],
        }
        for number, q in enumerate(qs, start=1)
    ]
    payload = {"ok": True, "session_id": sid, "questions": questions, "students": students}
    if len(cache) > 8:
        cache.clear()
    cache[sid] = (sig, payload)
    return payload


def _flag(value: Any) -> int | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, (int, float)) and value in (0, 1):
        return int(value)
    text = str(value).strip().lower()
    if text in {"1", "true", "yes"}:
        return 1
    if text in {"0", "false", "no"}:
        return 0
    raise ExploreError("Use true, false, or empty.")


def _check_cell(
    school: Any, class_id: int, run_key: str, question_key: str, student_id: int
) -> dict[str, Any]:
    _run_open_for_changes(school, class_id, run_key)
    q = next(
        (q for q in run_questions(school, class_id, run_key) if q["question_key"] == question_key),
        None,
    )
    if q is None:
        raise ExploreError("Question not found", 404)
    if q.get("record_only"):
        raise ExploreError("This question type can't be changed here.")
    allowed = {s["student_id"] for s in run_students(school, class_id, run_key)}
    if int(student_id) not in allowed:
        with school._lock:
            row = school.conn.execute(
                "SELECT 1 FROM students WHERE id = ? AND class_id = ?",
                (int(student_id), int(class_id)),
            ).fetchone()
        from participation_real_students import exclude_participation_answer_student_ids

        if row is None or int(student_id) in exclude_participation_answer_student_ids(
            int(class_id), school
        ):
            raise ExploreError("Student not found", 404)
    return q


def _points(value: Any, top: int) -> int | None:
    """Whole points 0..top, or None when empty. Out of range or junk is a 400."""
    if value is None or value == "":
        return None
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    text = str(value).strip()
    if isinstance(value, bool) or not text.isdigit() or int(text) > top:
        raise ExploreError(f"Points must be a whole number from 0 to {top}.")
    return int(text)


def set_cell_change(
    school: Any,
    class_id: int,
    run_key: str,
    question_key: str,
    student_id: int,
    *,
    participated: Any,
    correct: Any,
    changed_by: int | None,
    points: Any = None,
) -> dict[str, Any]:
    """Upsert the one change row of a cell. Polls refuse a Correct value.

    ``points`` is whole points from 0 to the question's point value and wins
    over ``correct``. A bare ``correct`` still means full points or 0.
    """
    from school_db import _now

    q = _check_cell(school, class_id, run_key, question_key, student_id)
    if q.get("formative"):
        raise ExploreError("Set Formative points with Approve & send.")
    if not q["editable"]:
        raise ExploreError("This question type can't be changed here.")
    part = _flag(participated)
    corr = _flag(correct)
    pts = _points(points, q["max_points"])
    if (corr is not None or pts is not None) and not q["has_correct"]:
        raise ExploreError("This question has no Correct switch.")
    if pts is None and corr is not None:
        pts = q["max_points"] if corr else 0
    corr = None if pts is None else int(pts >= q["max_points"])
    if part is None and pts is None:
        return clear_cell_change(school, class_id, run_key, question_key, student_id)
    with school._lock:
        school.conn.execute(
            """
            INSERT INTO participation_cell_changes (
                class_id, run_key, question_key, student_id,
                participated, correct, correct_points, changed_by, changed_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (class_id, run_key, question_key, student_id) DO UPDATE SET
                participated = excluded.participated,
                correct = excluded.correct,
                correct_points = excluded.correct_points,
                changed_by = excluded.changed_by,
                changed_at = excluded.changed_at
            """,
            (int(class_id), str(run_key), str(question_key), int(student_id),
             part, corr, pts, changed_by, _now()),
        )
        school.conn.commit()
    return cell_view(school, class_id, run_key, question_key, student_id)


def clear_cell_change(
    school: Any, class_id: int, run_key: str, question_key: str, student_id: int
) -> dict[str, Any]:
    """Undo change: delete the row, so the cell shows the auto score again."""
    _check_cell(school, class_id, run_key, question_key, student_id)
    with school._lock:
        school.conn.execute(
            """
            DELETE FROM participation_cell_changes
            WHERE class_id = ? AND run_key = ? AND question_key = ? AND student_id = ?
            """,
            (int(class_id), str(run_key), str(question_key), int(student_id)),
        )
        school.conn.commit()
    return cell_view(school, class_id, run_key, question_key, student_id)


def cell_view(
    school: Any, class_id: int, run_key: str, question_key: str, student_id: int
) -> dict[str, Any]:
    """One cell after a write, in the grid's cell shape."""
    qs = [q for q in run_questions(school, class_id, run_key) if q["question_key"] == question_key]
    cell = read_run_cells(school, class_id, run_key, student_ids=[int(student_id)], questions=qs)[
        (int(student_id), str(question_key))
    ]
    part_n, part_of = official_run_participation(school, class_id, run_key, int(student_id))
    return {
        "ok": True,
        "student_id": int(student_id),
        "question_key": str(question_key),
        "participated": bool(cell["adjusted"]["participated"]),
        "correct": cell["adjusted"]["correct"],
        "points": cell["points"],
        "max_points": cell["max_points"],
        "auto_participated": bool(cell["raw"]["participated"]),
        "auto_correct": cell["raw"]["correct"],
        "changed": cell["changed"],
        "participation": {"n": part_n, "of": part_of},
    }


def give_full_participation(
    school: Any,
    class_id: int,
    run_key: str,
    *,
    changed_by: int | None,
    student_ids: list[int],
) -> dict[str, Any]:
    """Bulk: one change per missed question with weight above 0. One transaction.

    Only the selected grid students (test students are never in the grid).
    An empty or missing selection is refused, so this never applies to the
    whole grid by accident. Answered cells and cells already marked
    Participated are left alone. An existing change keeps its Correct
    value. Weight-0 items (a group board) get no row. The cells are read
    inside the same lock as the write.
    """
    from school_db import _now

    if not isinstance(student_ids, (list, tuple)) or not student_ids:
        raise ExploreError("Select at least one student.")
    wanted = {int(s) for s in student_ids}
    now = _now()
    conn = school.conn
    with school._lock:
        # The connection is autocommit (isolation_level=None), so one
        # explicit BEGIN IMMEDIATE holds SQLite's write lock across the read
        # and every insert. Any failure rolls all of them back.
        own = not conn.in_transaction
        if own:
            conn.execute("BEGIN IMMEDIATE")
        try:
            missed = _bulk_missed_unlocked(school, class_id, run_key, wanted)
            for sid, qkey in missed:
                conn.execute(
                    """
                    INSERT INTO participation_cell_changes (
                        class_id, run_key, question_key, student_id,
                        participated, correct, changed_by, changed_at
                    ) VALUES (?, ?, ?, ?, 1, NULL, ?, ?)
                    ON CONFLICT (class_id, run_key, question_key, student_id) DO UPDATE SET
                        participated = 1,
                        changed_by = excluded.changed_by,
                        changed_at = excluded.changed_at
                    """,
                    (int(class_id), str(run_key), qkey, int(sid), changed_by, now),
                )
            if own:
                if not conn.in_transaction:
                    raise RuntimeError("Give full participation lost its transaction.")
                conn.execute("COMMIT")
        except BaseException:
            if own and conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
    return {
        "ok": True,
        "changed": len(missed),
        "students": len({sid for sid, _ in missed}),
    }


def _bulk_missed_unlocked(
    school: Any, class_id: int, run_key: str, wanted: set[int]
) -> list[tuple[int, str]]:
    """Missed weight>0 cells of the selected grid students. Caller holds the transaction."""
    _run_open_for_changes(school, class_id, run_key)
    qs = [q for q in run_questions(school, class_id, run_key) if q["weight"] > 0 and not q.get("formative")]
    students = [s for s in run_students(school, class_id, run_key) if s["student_id"] in wanted]
    cells = read_run_cells(
        school, class_id, run_key, student_ids=[s["student_id"] for s in students], questions=qs
    )
    return [
        (sid, qkey)
        for (sid, qkey), cell in cells.items()
        if not cell["adjusted"]["participated"]
    ]


def missed_summary(school: Any, class_id: int, run_key: str) -> dict[str, int]:
    """How many students and cells the bulk button would change, for its confirm."""
    qs = [q for q in run_questions(school, class_id, run_key) if q["weight"] > 0 and not q.get("formative")]
    students = run_students(school, class_id, run_key)
    cells = read_run_cells(
        school, class_id, run_key, student_ids=[s["student_id"] for s in students], questions=qs
    )
    missed = [k for k, c in cells.items() if not c["adjusted"]["participated"]]
    return {"cells": len(missed), "students": len({sid for sid, _ in missed})}
