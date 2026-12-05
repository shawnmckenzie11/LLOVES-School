"""MCK-618: the Formative question type.

A Formative question is an individual Show Your Work board (a poll with
``answer_with`` ``board``) carrying ``formative_item: true``. It adds:

* catch-up always offers it once published, on the Formative tab;
* the teacher sets whole points 1 to 5 (``live_points``, frozen at publish);
* each answer gets feedback the teacher approves before the student sees it.

Points count only after approval. The first stroke writes the usual
``board_poll_credit`` row with ``delta = -worth`` so earned is 0, and
approval rewrites ``delta`` so earned equals the approved points. Every
total (live chip, Explore, Attendance & Participation, weekly) already
reads that row, so no view recomputes anything.

Drafts live in ``formative_feedback`` and never reach a student: student
reads filter on ``status IN ('approved', 'edited')`` and the approved text
is copied into ``board_answer_copies.feedback_text``, which students read.
The row stores roster ids only. Phase 2 (learning from teacher
corrections) can read ``draft_text``/``draft_points`` against
``final_text``/``final_points`` until approval clears the draft text;
``draft_points`` stays, so the score correction survives.

Rules (Shawn, Dec 4 2026, final): an answer counts 0 until approved and
shows "Waiting for feedback"; a points change after End updates the class
row as a correction; Formative is individual only. Approved rows are kept
(phase 2 keeps corrections 2 years; this phase never prunes them), and only
untouched drafts expire after ``DRAFT_TTL_DAYS``.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Protocol

FORMATIVE_FLAG = "formative_item"
POINTS_MIN = 1
POINTS_MAX = 5
STUDENT_STATUSES = ("approved", "edited")
DRAFT_TTL_DAYS = 30
FEEDBACK_CAP = 500
WAITING_LABEL = "Waiting for feedback"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS formative_feedback (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    class_id INTEGER NOT NULL,
    live_session_id INTEGER NOT NULL,
    question_key TEXT NOT NULL,
    student_id INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'draft',
    draft_text TEXT NOT NULL DEFAULT '',
    draft_points INTEGER,
    final_text TEXT NOT NULL DEFAULT '',
    final_points INTEGER,
    points_possible_snapshot INTEGER NOT NULL DEFAULT 1,
    approved_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (class_id, live_session_id, question_key, student_id)
);
"""


def ensure_schema(conn: Any) -> None:
    """Create the feedback table. Safe on every boot.

    Args:
        conn: Open school sqlite connection.
    """
    conn.executescript(_SCHEMA)
    # Prefix of the unique index; drop if an earlier unreleased schema created it.
    conn.execute("DROP INDEX IF EXISTS idx_formative_feedback_question")


def _loads(raw: Any) -> dict[str, Any]:
    """Dict from JSON text or a mapping; anything else is empty."""
    if isinstance(raw, dict):
        return raw
    try:
        parsed = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _now() -> str:
    """Local ISO time without microseconds, like other school rows."""
    return datetime.now().replace(microsecond=0).isoformat()


def is_formative(payload: Any) -> bool:
    """True when this question JSON is a Formative board.

    Args:
        payload: Question JSON text or mapping.
    """
    body = _loads(payload)
    if not body.get(FORMATIVE_FLAG):
        return False
    return str(body.get("answer_with") or "").strip().lower() in {"board", "both"}


def parse_points(raw: Any) -> int:
    """Whole points 1 to 5 for a Formative question.

    Args:
        raw: Value from the editor or API.

    Raises:
        ValueError: Not a whole number from 1 to 5 (0, 6, 2.5, "x", True).
    """
    if isinstance(raw, bool) or raw in (None, ""):
        raise ValueError("Points must be a whole number from 1 to 5.")
    if isinstance(raw, float):
        if not raw.is_integer():
            raise ValueError("Points must be a whole number from 1 to 5.")
        raw = int(raw)
    text = str(raw).strip()
    if not re.fullmatch(r"[0-9]+", text):
        raise ValueError("Points must be a whole number from 1 to 5.")
    value = int(text)
    if value < POINTS_MIN or value > POINTS_MAX:
        raise ValueError("Points must be a whole number from 1 to 5.")
    return value


def clamp_award(raw: Any, possible: int) -> int:
    """Earned points for one answer. Must be a whole number in ``0..possible``.

    Out-of-range values and junk are rejected, not clamped. Whitespace
    around a whole number is allowed (``" 2 "`` is 2). ``1e1`` is not.

    Args:
        raw: Points from the teacher or the bot.
        possible: The question's frozen points.

    Raises:
        ValueError: Not a whole number in range.
    """
    if isinstance(raw, bool) or raw in (None, ""):
        raise ValueError("Points must be a whole number from 0 to the maximum.")
    if isinstance(raw, float):
        if not raw.is_integer():
            raise ValueError("Points must be a whole number from 0 to the maximum.")
        raw = int(raw)
    text = str(raw).strip()
    if not re.fullmatch(r"-?[0-9]+", text):
        raise ValueError("Points must be a whole number from 0 to the maximum.")
    value = int(text)
    cap = max(0, int(possible))
    if value < 0 or value > cap:
        raise ValueError("Points must be a whole number from 0 to the maximum.")
    return value


# Bot draft ---------------------------------------------------------------


@dataclass(frozen=True)
class DraftRequest:
    """What the drafter sees. No student id, name, class name or code.

    ``handle`` is an opaque label such as ``Student 3``.
    """

    handle: str
    question: str
    answer_text: str
    image_png: bytes | None
    points_possible: int


@dataclass(frozen=True)
class Draft:
    """A suggested note and score. Never shown to a student as is."""

    text: str
    points: int


class Drafter(Protocol):
    """Anything that turns a ``DraftRequest`` into a ``Draft``."""

    def draft(self, request: DraftRequest) -> Draft:
        """Return a suggestion for one answer."""


class StubDrafter:
    """Free placeholder: an empty note and full points.

    There is no free in-app vision model yet (the only LLM path,
    ``bank_bot.request_claude``, is paid and text only), so the teacher
    writes the note. Swap in a real drafter by assigning ``DRAFTER``.
    """

    def draft(self, request: DraftRequest) -> Draft:
        """Empty note, full points."""
        return Draft(text="", points=int(request.points_possible))


DRAFTER: Drafter = StubDrafter()


def bot_enabled() -> bool:
    """Kill switch. ``LLOVES_FORMATIVE_BOT=0`` leaves the teacher writing alone."""
    return os.environ.get("LLOVES_FORMATIVE_BOT", "1").strip().lower() not in {
        "0",
        "false",
        "no",
        "off",
    }


_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_PHONE = re.compile(r"(?:\+?\d[\s().-]?){7,}\d")


def scrub_text(text: Any, names: list[str]) -> str:
    """Remove roster names, emails and phone numbers before a bot sees text.

    Args:
        text: Student-typed answer or question text.
        names: This class's displayed names and first names.
    """
    out = _EMAIL.sub("[email]", str(text or ""))
    out = _PHONE.sub("[phone]", out)
    for name in sorted({str(n).strip() for n in names if str(n or "").strip()}, key=len, reverse=True):
        out = re.sub(rf"(?i)\b{re.escape(name)}\b", "[name]", out)
    return out


def roster_names(school: Any, class_id: int) -> list[str]:
    """Displayed names and first names for one class, for ``scrub_text``."""
    with school._lock:
        rows = school.conn.execute(
            "SELECT * FROM students WHERE class_id = ?", (int(class_id),)
        ).fetchall()
    names: list[str] = []
    for row in rows:
        keys = row.keys()
        for col in ("codename", "first_name", "name", "display_name"):
            if col in keys and row[col]:
                names.append(str(row[col]))
                names.append(str(row[col]).split()[0])
    return names


def build_draft(
    *, handle: str, question: str, answer_text: str, names: list[str], possible: int
) -> Draft | None:
    """Run the drafter off any lock. A failure or the kill switch gives None.

    Args:
        handle: Opaque label (``Student N``).
        question: Question stem.
        answer_text: Typed part of the answer.
        names: Roster names to scrub.
        possible: Frozen points.
    """
    if not bot_enabled():
        return None
    request = DraftRequest(
        handle=str(handle),
        question=scrub_text(question, names),
        answer_text=scrub_text(answer_text, names),
        image_png=None,
        points_possible=int(possible),
    )
    try:
        got = DRAFTER.draft(request)
        return Draft(
            text=str(got.text or "")[:FEEDBACK_CAP],
            points=clamp_award(got.points, possible),
        )
    except Exception:  # noqa: BLE001 - a broken bot must not break the batch
        return None


# Rows ---------------------------------------------------------------------


def _row(school: Any, class_id: int, session_id: int, question_key: str, student_id: int) -> Any:
    """The feedback row for one answer, or None."""
    with school._lock:
        return school.conn.execute(
            """
            SELECT * FROM formative_feedback
            WHERE class_id = ? AND live_session_id = ? AND question_key = ? AND student_id = ?
            """,
            (int(class_id), int(session_id), str(question_key), int(student_id)),
        ).fetchone()


def store_draft(
    school: Any,
    *,
    class_id: int,
    session_id: int,
    question_key: str,
    student_id: int,
    possible: int,
    draft: Draft | None,
) -> None:
    """Insert a draft row once. An existing row is never replaced.

    Args:
        school: Open school database.
        class_id: Game-show ``classes.id``.
        session_id: ``live_class_sessions.id`` of the run.
        question_key: ``item:<placement>``.
        student_id: Roster id.
        possible: Frozen points.
        draft: Bot output, or None for an empty draft.
    """
    now = _now()
    with school._lock:
        school.conn.execute(
            """
            INSERT INTO formative_feedback (
                class_id, live_session_id, question_key, student_id, status,
                draft_text, draft_points, points_possible_snapshot, created_at, updated_at
            ) VALUES (?, ?, ?, ?, 'draft', ?, ?, ?, ?, ?)
            ON CONFLICT(class_id, live_session_id, question_key, student_id) DO NOTHING
            """,
            (
                int(class_id),
                int(session_id),
                str(question_key),
                int(student_id),
                draft.text if draft else "",
                draft.points if draft else None,
                int(possible),
                now,
                now,
            ),
        )
        if school.conn.in_transaction:
            school.conn.commit()


def teacher_view(school: Any, class_id: int, session_id: int, question_key: str) -> dict[int, dict[str, Any]]:
    """Review state per student for one question. Teacher only.

    Returns:
        Roster id to ``state`` (``none``, ``draft`` or ``approved``),
        ``draft_text``, ``draft_points``, ``final_text``, ``final_points``,
        ``possible``.
    """
    with school._lock:
        rows = school.conn.execute(
            """
            SELECT * FROM formative_feedback
            WHERE class_id = ? AND live_session_id = ? AND question_key = ?
            """,
            (int(class_id), int(session_id), str(question_key)),
        ).fetchall()
    out: dict[int, dict[str, Any]] = {}
    for row in rows:
        approved = str(row["status"]) in STUDENT_STATUSES
        out[int(row["student_id"])] = {
            "state": "approved" if approved else "draft",
            "draft_text": str(row["draft_text"] or ""),
            "draft_points": row["draft_points"],
            "final_text": str(row["final_text"] or ""),
            "final_points": row["final_points"],
            "possible": int(row["points_possible_snapshot"] or 1),
        }
    return out


def student_view(
    school: Any, class_id: int, session_id: int, question_key: str, student_id: int
) -> dict[str, Any]:
    """What this student may see: approved feedback and points, or waiting.

    Drafts never leave this function.
    """
    with school._lock:
        row = school.conn.execute(
            f"""
            SELECT final_text, final_points, points_possible_snapshot
            FROM formative_feedback
            WHERE class_id = ? AND live_session_id = ? AND question_key = ? AND student_id = ?
              AND status IN ({",".join("?" * len(STUDENT_STATUSES))})
            """,
            (int(class_id), int(session_id), str(question_key), int(student_id), *STUDENT_STATUSES),
        ).fetchone()
    if row is None:
        return {"state": "waiting", "label": WAITING_LABEL}
    return {
        "state": "approved",
        "feedback": str(row["final_text"] or ""),
        "earned": int(row["final_points"] or 0),
        "possible": int(row["points_possible_snapshot"] or 1),
    }


def _set_credit(
    school: Any,
    *,
    run_key: str,
    credit_prompt_id: int,
    student_id: int,
    question_key: str,
    worth: int,
    earned: int | None,
    keep_stamp: bool,
) -> None:
    """Own write path for Formative points. Sets earned exactly, up or down.

    ``earned=None`` writes the pending 0 (``delta = -worth``). The stored
    ``worth`` is kept once written, so the max is frozen. With
    ``keep_stamp`` an existing row keeps its ``updated_at`` so an
    after-End approval still lands on the ended class chip as a correction.
    Caller holds ``school._lock``.
    """
    prior = school.conn.execute(
        """
        SELECT worth FROM board_poll_credit
        WHERE run_key = ? AND prompt_id = ? AND student_id = ?
        """,
        (str(run_key), int(credit_prompt_id), int(student_id)),
    ).fetchone()
    frozen = int(prior["worth"]) if prior is not None else int(worth)
    value = 0 if earned is None else max(0, min(frozen, int(earned)))
    delta = value - frozen
    now = _now()
    school.conn.execute(
        """
        INSERT INTO board_poll_credit (
            run_key, prompt_id, student_id, question_key, worth,
            completed, delta, updated_at
        ) VALUES (?, ?, ?, ?, ?, 1, ?, ?)
        ON CONFLICT(run_key, prompt_id, student_id) DO UPDATE SET
            completed = 1,
            delta = excluded.delta,
            question_key = CASE
                WHEN board_poll_credit.question_key = '' THEN excluded.question_key
                ELSE board_poll_credit.question_key
            END,
            updated_at = CASE WHEN ? = 1 THEN board_poll_credit.updated_at
                              ELSE excluded.updated_at END
        """,
        (str(run_key), int(credit_prompt_id), int(student_id), str(question_key),
         frozen, delta, now, 1 if keep_stamp else 0),
    )


def mark_pending(
    school: Any,
    *,
    run_key: str,
    credit_prompt_id: int,
    student_id: int,
    question_key: str,
    worth: int,
) -> None:
    """First contribution on a Formative board: completed, earned 0.

    An approved answer keeps its points. Caller holds ``school._lock``.
    """
    prior = school.conn.execute(
        """
        SELECT completed FROM board_poll_credit
        WHERE run_key = ? AND prompt_id = ? AND student_id = ?
        """,
        (str(run_key), int(credit_prompt_id), int(student_id)),
    ).fetchone()
    if prior is not None and int(prior["completed"] or 0):
        return
    _set_credit(
        school,
        run_key=run_key,
        credit_prompt_id=credit_prompt_id,
        student_id=student_id,
        question_key=question_key,
        worth=worth,
        earned=None,
        keep_stamp=False,
    )


def approve(
    school: Any,
    *,
    class_id: int,
    session_id: int,
    run_key: str,
    question_key: str,
    student_id: int,
    credit_prompt_id: int,
    worth: int,
    copy_run: str,
    text: Any,
    points: Any,
    after_end: bool,
) -> dict[str, Any]:
    """Approve (or edit and approve) one answer's feedback and points.

    The note goes to ``board_answer_copies.feedback_text`` for the student.
    The draft text is dropped; ``draft_points`` stays for phase 2.

    Args:
        school: Open school database.
        class_id: Game-show ``classes.id``.
        session_id: ``live_class_sessions.id`` of the run.
        run_key: Participation run key (``board_poll_credit.run_key``).
        question_key: ``item:<placement>``.
        student_id: Roster id.
        credit_prompt_id: Live prompt id, or ``-participation_items.id``
            for a catch-up answer.
        worth: Points the question offered at publish.
        copy_run: Board copy run key that holds the student's drawing.
        text: Approved note (500 characters at most).
        points: Approved points, clamped to ``0..worth``.
        after_end: True when the class already ended.

    Raises:
        ValueError: Note too long or points not a whole number.
    """
    try:
        from question_board import save_copy_feedback
    except ImportError:
        from lms.question_board import save_copy_feedback

    note = str(text or "")
    if len(note) > FEEDBACK_CAP:
        raise ValueError("Feedback is 500 characters at most.")
    prior = _row(school, class_id, session_id, question_key, student_id)
    with school._lock:
        credit = school.conn.execute(
            "SELECT worth FROM board_poll_credit WHERE run_key = ? AND prompt_id = ? AND student_id = ?",
            (str(run_key), int(credit_prompt_id), int(student_id)),
        ).fetchone()
    possible = int(credit["worth"]) if credit is not None else int(worth)
    earned = clamp_award(points, possible)
    edited = prior is None or (
        str(prior["draft_text"] or "") != note or prior["draft_points"] != earned
    )
    status = "edited" if edited else "approved"
    now = _now()
    save_copy_feedback(school, int(class_id), str(copy_run), f"solo:{int(student_id)}", note)
    with school._lock:
        school.conn.execute(
            """
            INSERT INTO formative_feedback (
                class_id, live_session_id, question_key, student_id, status,
                draft_text, final_text, final_points, points_possible_snapshot,
                approved_at, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, '', ?, ?, ?, ?, ?, ?)
            ON CONFLICT(class_id, live_session_id, question_key, student_id) DO UPDATE SET
                status = excluded.status,
                draft_text = '',
                final_text = excluded.final_text,
                final_points = excluded.final_points,
                approved_at = excluded.approved_at,
                updated_at = excluded.updated_at
            """,
            (int(class_id), int(session_id), str(question_key), int(student_id), status,
             note, earned, possible, now, now, now),
        )
        _set_credit(
            school,
            run_key=run_key,
            credit_prompt_id=credit_prompt_id,
            student_id=student_id,
            question_key=question_key,
            worth=possible,
            earned=earned,
            keep_stamp=bool(after_end),
        )
        if school.conn.in_transaction:
            school.conn.commit()
    _invalidate_live_memos(school, int(session_id))
    return {"ok": True, "state": "approved", "earned": earned, "possible": possible, "feedback": note}


def _invalidate_live_memos(school: Any, session_id: int) -> None:
    """Drop MCK-620 session memos and MCK-594 shared slices after a Formative write.

    Approve updates ``formative_feedback``, ``board_poll_credit``, and
    copy feedback that student ``/state`` and the teacher live tab read.
    The session row itself is unchanged, but the same invalidation hook
    used after other session-scoped writes clears memos and the shared
    LRU so a stale in-flight build cannot keep pre-approve slices.
    """
    hook = getattr(school, "_invalidate_teacher_state_caches_after_raw_write", None)
    if callable(hook):
        hook(int(session_id))


def purge_students(conn: Any, class_id: int, student_ids: list[int]) -> None:
    """Delete removed students' feedback rows. Caller owns the transaction."""
    ids = sorted({int(x) for x in student_ids})
    if not ids:
        return
    conn.execute(
        f"DELETE FROM formative_feedback WHERE class_id = ? AND student_id IN ({','.join('?' * len(ids))})",
        (int(class_id), *ids),
    )


def prune_stale_drafts(school: Any, class_id: int, *, now: datetime | None = None) -> int:
    """Delete this class's drafts nobody touched for 30 days. Approved rows stay.

    Caller should not hold ``school._lock``. Only ``class_id`` is swept.

    Args:
        school: Open school database.
        class_id: Game-show ``classes.id``.
        now: Clock, for tests.

    Returns:
        Number of draft rows deleted.
    """
    cutoff = ((now or datetime.now()) - timedelta(days=DRAFT_TTL_DAYS)).replace(microsecond=0)
    with school._lock:
        cur = school.conn.execute(
            """
            DELETE FROM formative_feedback
            WHERE class_id = ? AND status = 'draft' AND updated_at < ?
            """,
            (int(class_id), cutoff.isoformat()),
        )
        if school.conn.in_transaction:
            school.conn.commit()
    return int(cur.rowcount or 0)


def apply_to_payload(payload: dict[str, Any], raw_points: Any) -> int:
    """Mark a question payload Formative with validated points.

    Formative is an individual Show Your Work board only (no group mode).

    Args:
        payload: Question JSON being saved. Changed in place.
        raw_points: Points from the editor (1 to 5). Missing or None is an error.

    Returns:
        The validated points.

    Raises:
        ValueError: Points are not a whole number from 1 to 5.
    """
    points = parse_points(raw_points)
    payload[FORMATIVE_FLAG] = True
    payload["type"] = "poll"
    if str(payload.get("answer_with") or "") not in {"board", "both"}:
        payload["answer_with"] = "board"
    payload["live_points"] = points
    payload["points_possible"] = points
    payload["publish_modes"] = ["individual"]
    payload["response_mode"] = "individual"
    payload["live_response_mode"] = "individual"
    payload["show_live_results"] = False
    payload["live_show_results"] = False
    payload.pop("votable", None)
    return points


def wants_formative(body: Any) -> bool:
    """True when an editor body asks for the Formative type."""
    if not isinstance(body, dict):
        return False
    raw = body.get(FORMATIVE_FLAG, body.get("formativeItem"))
    if isinstance(raw, str):
        return raw.strip().lower() in {"1", "true", "yes"}
    return bool(raw)


# Teacher review --------------------------------------------------------------


def _question_stem(payload: dict[str, Any]) -> str:
    """Plain question text for the drafter."""
    return str(payload.get("text") or payload.get("prompt") or "")


def _draft_missing(
    school: Any,
    *,
    class_id: int,
    session_id: int,
    question_key: str,
    stem: str,
    possible: int,
    answers: list[tuple[int, str]],
) -> None:
    """Build and store drafts for answers with no row. Holds no lock while drafting.

    Args:
        answers: ``(student_id, copy_run)`` pairs needing a draft.
    """
    names = roster_names(school, class_id)
    for index, (student_id, copy_run) in enumerate(answers, start=1):
        with school._lock:
            copy = school.conn.execute(
                "SELECT text FROM board_answer_copies WHERE class_id = ? AND run_key = ? AND board_key = ?",
                (int(class_id), str(copy_run), f"solo:{int(student_id)}"),
            ).fetchone()
        draft = build_draft(
            handle=f"Student {index}",
            question=stem,
            answer_text=str(copy["text"] or "") if copy is not None else "",
            names=names,
            possible=possible,
        )
        store_draft(
            school,
            class_id=class_id,
            session_id=session_id,
            question_key=question_key,
            student_id=student_id,
            possible=possible,
            draft=draft,
        )


_DRAFT_POOL = None
_DRAFT_INFLIGHT: set[tuple[int, int, str]] = set()
_DRAFT_LOCK = None


def _draft_pool():
    """A two-worker pool shared by every Formative review poll."""
    global _DRAFT_POOL, _DRAFT_LOCK
    import threading
    from concurrent.futures import ThreadPoolExecutor

    if _DRAFT_LOCK is None:
        _DRAFT_LOCK = threading.Lock()
    if _DRAFT_POOL is None:
        _DRAFT_POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="formative-draft")
    return _DRAFT_POOL


def start_drafts(school: Any, **kwargs: Any) -> None:
    """Draft off the request path. One in-flight job per question.

    Repeated review polls for the same ``(class, session, question)`` do
    not start another job. At most two draft jobs run at once.
    """
    import threading

    if not kwargs.get("answers"):
        return
    global _DRAFT_LOCK
    if _DRAFT_LOCK is None:
        _DRAFT_LOCK = threading.Lock()
    key = (
        int(kwargs["class_id"]),
        int(kwargs["session_id"]),
        str(kwargs["question_key"]),
    )
    with _DRAFT_LOCK:
        if key in _DRAFT_INFLIGHT:
            return
        _DRAFT_INFLIGHT.add(key)

    def run() -> None:
        try:
            _draft_missing(school, **kwargs)
        except Exception:  # noqa: BLE001 - drafts are best effort
            import logging

            logging.getLogger(__name__).exception("formative drafts failed")
        finally:
            with _DRAFT_LOCK:
                _DRAFT_INFLIGHT.discard(key)

    _draft_pool().submit(run)


def _live_context(school: Any, session_id: int, prompt_id: int) -> dict[str, Any]:
    """Keys for one live Formative question. Raises ValueError otherwise."""
    try:
        from board_poll_score import question_key_for
        from participation_weight import board_poll_worth
        from question_board import _question_item, _session_base, question_run_key
    except ImportError:
        from lms.board_poll_score import question_key_for
        from lms.participation_weight import board_poll_worth
        from lms.question_board import _question_item, _session_base, question_run_key

    session, base = _session_base(school, int(session_id))
    prompt, item = _question_item(school, int(session_id), int(prompt_id))
    payload = prompt.get("payload") if prompt.get("payload") else item.get("item")
    if not is_formative(payload):
        raise ValueError("This question is not Formative.")
    return {
        "class_id": int(session["class_id"]),
        "session_id": int(session_id),
        "run_key": str(session.get("run_key") or ""),
        "question_key": question_key_for(item),
        "copy_run": question_run_key(base, int(prompt_id)),
        "possible": int(board_poll_worth("poll", payload) or 1),
        "stem": _question_stem(payload),
        "after_end": str(session.get("status") or "") == "ended",
    }


def live_review(school: Any, session_id: int, prompt_id: int) -> dict[str, Any]:
    """Teacher review state for one live Formative question, by board key.

    Answers with no draft yet start drafting in the background and come
    back as ``none`` until the next read.
    """
    ctx = _live_context(school, session_id, prompt_id)
    with school._lock:
        rows = school.conn.execute(
            """
            SELECT student_id FROM board_poll_credit
            WHERE run_key = ? AND prompt_id = ? AND completed = 1
            ORDER BY student_id
            """,
            (ctx["run_key"], int(prompt_id)),
        ).fetchall()
    answered = [int(row["student_id"]) for row in rows]
    states = teacher_view(school, ctx["class_id"], ctx["session_id"], ctx["question_key"])
    start_drafts(
        school,
        class_id=ctx["class_id"],
        session_id=ctx["session_id"],
        question_key=ctx["question_key"],
        stem=ctx["stem"],
        possible=ctx["possible"],
        answers=[(sid, ctx["copy_run"]) for sid in answered if sid not in states],
    )
    boards = {
        f"solo:{sid}": states.get(sid, {"state": "none", "possible": ctx["possible"]})
        for sid in answered
    }
    pending = sum(1 for view in boards.values() if view["state"] != "approved")
    return {
        "ok": True,
        "possible": ctx["possible"],
        "bot": bot_enabled(),
        "needs_review": pending,
        "boards": boards,
    }


def live_approve(
    school: Any, session_id: int, prompt_id: int, board_key: str, text: Any, points: Any
) -> dict[str, Any]:
    """Approve one live answer. Pushes only to that student."""
    ctx = _live_context(school, session_id, prompt_id)
    key = str(board_key or "")
    if not key.startswith("solo:"):
        raise ValueError("Formative is individual only.")
    try:
        student_id = int(key.split(":", 1)[1])
    except (TypeError, ValueError) as exc:
        raise ValueError("Board not found.") from exc
    with school._lock:
        answered = school.conn.execute(
            "SELECT 1 FROM board_poll_credit WHERE run_key = ? AND prompt_id = ? AND student_id = ? AND completed = 1",
            (ctx["run_key"], int(prompt_id), student_id),
        ).fetchone()
    if answered is None:
        raise ValueError("This student has not answered yet.")
    reply = approve(
        school,
        class_id=ctx["class_id"],
        session_id=ctx["session_id"],
        run_key=ctx["run_key"],
        question_key=ctx["question_key"],
        student_id=student_id,
        credit_prompt_id=int(prompt_id),
        worth=ctx["possible"],
        copy_run=ctx["copy_run"],
        text=text,
        points=points,
        after_end=ctx["after_end"],
    )
    try:
        from board_poll_score import _emit_engagement_self
    except ImportError:
        from lms.board_poll_score import _emit_engagement_self
    if not ctx["after_end"]:
        _emit_engagement_self(school, int(session_id), student_id)
    reply["board_key"] = key
    return reply


def lesson_approve(
    school: Any,
    class_id: int,
    run_key: str,
    question_key: str,
    gallery_key: str,
    text: Any,
    points: Any,
) -> dict[str, Any]:
    """Approve a stored live or catch-up answer after class (Lesson Slides panel)."""
    try:
        from participation_weight import board_poll_worth
        from question_board import catchup_run_key, split_gallery_key
    except ImportError:
        from lms.participation_weight import board_poll_worth
        from lms.question_board import catchup_run_key, split_gallery_key

    copy_run, board_key = split_gallery_key(str(gallery_key))
    if not board_key.startswith("solo:"):
        raise ValueError("Formative is individual only.")
    student_id = int(board_key.split(":", 1)[1])
    with school._lock:
        item = school.conn.execute(
            "SELECT id, item_json, prompt_kind FROM participation_items WHERE class_id = ? AND run_key = ? AND question_key = ?",
            (int(class_id), str(run_key), str(question_key)),
        ).fetchone()
        answer = school.conn.execute(
            "SELECT answer_json FROM participation_answers WHERE class_id = ? AND run_key = ? AND question_key = ? AND student_id = ?",
            (int(class_id), str(run_key), str(question_key), student_id),
        ).fetchone()
        session = school.conn.execute(
            "SELECT id FROM live_class_sessions WHERE class_id = ? AND run_key = ? ORDER BY id DESC LIMIT 1",
            (int(class_id), str(run_key)),
        ).fetchone()
    if item is None or answer is None or session is None or not is_formative(item["item_json"]):
        raise ValueError("Board not found.")
    pointer = _loads(answer["answer_json"])
    if str(pointer.get("copy_run_key") or "") != copy_run:
        raise ValueError("Board not found.")
    if copy_run == catchup_run_key(str(run_key), int(item["id"])):
        credit_prompt_id = -int(item["id"])
    else:
        match = re.search(r"~q(\d+)$", copy_run)
        if match is None:
            raise ValueError("Board not found.")
        credit_prompt_id = int(match.group(1))
    reply = approve(
        school,
        class_id=int(class_id),
        session_id=int(session["id"]),
        run_key=str(run_key),
        question_key=str(question_key),
        student_id=student_id,
        credit_prompt_id=credit_prompt_id,
        worth=int(board_poll_worth(str(item["prompt_kind"] or ""), item["item_json"]) or 1),
        copy_run=copy_run,
        text=text,
        points=points,
        after_end=True,
    )
    reply["board_key"] = str(gallery_key)
    return reply


def lesson_review(school: Any, class_id: int, run_key: str, question_key: str) -> dict[str, Any]:
    """Review state for a stored Formative question, by Lesson Slides tile key."""
    try:
        from participation_weight import board_poll_worth
    except ImportError:
        from lms.participation_weight import board_poll_worth

    with school._lock:
        item = school.conn.execute(
            "SELECT item_json, prompt_kind FROM participation_items WHERE class_id = ? AND run_key = ? AND question_key = ?",
            (int(class_id), str(run_key), str(question_key)),
        ).fetchone()
        answers = school.conn.execute(
            "SELECT student_id, answer_json FROM participation_answers WHERE class_id = ? AND run_key = ? AND question_key = ? ORDER BY student_id",
            (int(class_id), str(run_key), str(question_key)),
        ).fetchall()
        session = school.conn.execute(
            "SELECT id FROM live_class_sessions WHERE class_id = ? AND run_key = ? ORDER BY id DESC LIMIT 1",
            (int(class_id), str(run_key)),
        ).fetchone()
    if item is None or session is None or not is_formative(item["item_json"]):
        raise ValueError("This question is not Formative.")
    payload = _loads(item["item_json"])
    possible = int(board_poll_worth(str(item["prompt_kind"] or ""), payload) or 1)
    states = teacher_view(school, int(class_id), int(session["id"]), str(question_key))
    tiles: dict[str, Any] = {}
    missing: list[tuple[int, str]] = []
    for row in answers:
        pointer = _loads(row["answer_json"])
        copy_run = str(pointer.get("copy_run_key") or "")
        if not copy_run:
            continue
        sid = int(row["student_id"])
        tiles[f"{copy_run}|solo:{sid}"] = states.get(sid, {"state": "none", "possible": possible})
        if sid not in states:
            missing.append((sid, copy_run))
    start_drafts(
        school,
        class_id=int(class_id),
        session_id=int(session["id"]),
        question_key=str(question_key),
        stem=_question_stem(payload),
        possible=possible,
        answers=missing,
    )
    return {
        "ok": True,
        "possible": possible,
        "bot": bot_enabled(),
        "needs_review": sum(1 for v in tiles.values() if v["state"] != "approved"),
        "boards": tiles,
    }
