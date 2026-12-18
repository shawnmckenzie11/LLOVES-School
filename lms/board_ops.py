"""Append-only whiteboard ops for one live session.

Ink used to live in one JSON blob rewritten on every POST. That
read-modify-write lost points across gunicorn workers. A board is now a
sequence of ops. ``board_seq`` is a per-board counter advanced with
``UPDATE … RETURNING`` inside the same transaction as the inserts, so
three workers cannot hand out the same sequence number.

Postgres is the store when live presence is attached. Sqlite is the
fallback for local dev and CI. Schema creation takes a Postgres advisory
lock and ignores a duplicate-table race so three workers can boot together.
"""

from __future__ import annotations

import copy
import json
import logging
import re
import contextlib
import sqlite3
import threading
import time
from datetime import datetime
from typing import Any, Callable, Iterator

logger = logging.getLogger(__name__)

from live_canvas import (
    MAX_POINTS,
    _batch_points,
    _clean_point,
    cursor_color_for,
    default_canvas_sync,
    read_text_size,
    stored_text_size,
)

# Ops returned by a since-seq read. A wider gap is a snapshot instead.
MAX_DELTA_OPS = 200
# One write cannot carry an unbounded op list.
MAX_OPS_PER_BATCH = 32
MAX_EQUATIONS = 40
MAX_LATEX_LEN = 240
# Stored whiteboard label body. Matches ``question_board.TEXT_CAP``.
MAX_TEXT_BODY_LEN = 500
# Highlight runs are omitted when a label exceeds either cap.
MAX_TEXT_RUNS = 32
MAX_TEXT_RUNS_JSON_BYTES = 2048
# Stable lock id for board_ops DDL. Not a presence-table lock.
_BOARD_DDL_LOCK = 87421301
# Session advisory lock serializing board writes and Submit snapshots across workers.
_BOARD_WRITE_LOCK = 87421303
_BOARD_KEY = re.compile(
    r"^(teacher|shared|team:[0-9]+|solo:[A-Za-z0-9_-]{1,80})$"
)
# MCK-272: the duplicate per-student board used these prefixes.
_REMOVED_BOARD_PREFIXES = ("student:", "fb:")
_OP_TYPES = frozenset(
    {
        "stroke_add",
        "pts_append",
        "stroke_end",
        "stroke_remove",
        "text_upsert",
        "equation_upsert",
        "board_wipe",
        "board_unwipe",
        "feedback_release",
        "board_image_set",
        "board_image_remove",
    }
)

_SQLITE_DDL = """
CREATE TABLE IF NOT EXISTS board_ops (
    run_key TEXT NOT NULL,
    board_key TEXT NOT NULL,
    board_seq INTEGER NOT NULL,
    op TEXT NOT NULL,
    owner TEXT NOT NULL,
    created_at TEXT NOT NULL,
    client_batch_id TEXT,
    stroke_id TEXT,
    PRIMARY KEY (run_key, board_key, board_seq)
);
CREATE INDEX IF NOT EXISTS board_ops_session_key_seq
    ON board_ops (run_key, board_key, board_seq);
CREATE INDEX IF NOT EXISTS board_ops_stroke
    ON board_ops (run_key, board_key, stroke_id);
CREATE TABLE IF NOT EXISTS board_counters (
    run_key TEXT NOT NULL,
    board_key TEXT NOT NULL,
    next_seq INTEGER NOT NULL,
    PRIMARY KEY (run_key, board_key)
);
CREATE TABLE IF NOT EXISTS board_batches (
    run_key TEXT NOT NULL,
    board_key TEXT NOT NULL,
    owner TEXT NOT NULL,
    client_batch_id TEXT NOT NULL,
    first_seq INTEGER NOT NULL,
    last_seq INTEGER NOT NULL,
    PRIMARY KEY (run_key, board_key, owner, client_batch_id)
);
CREATE TABLE IF NOT EXISTS board_sessions (
    run_key TEXT PRIMARY KEY,
    closed INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS board_flags (
    name TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""

_POSTGRES_DDL = """
CREATE TABLE IF NOT EXISTS board_ops (
    run_key TEXT NOT NULL,
    board_key TEXT NOT NULL,
    board_seq BIGINT NOT NULL,
    op TEXT NOT NULL,
    owner TEXT NOT NULL,
    created_at TEXT NOT NULL,
    client_batch_id TEXT,
    stroke_id TEXT,
    PRIMARY KEY (run_key, board_key, board_seq)
);
CREATE INDEX IF NOT EXISTS board_ops_session_key_seq
    ON board_ops (run_key, board_key, board_seq);
CREATE INDEX IF NOT EXISTS board_ops_stroke
    ON board_ops (run_key, board_key, stroke_id);
CREATE TABLE IF NOT EXISTS board_counters (
    run_key TEXT NOT NULL,
    board_key TEXT NOT NULL,
    next_seq BIGINT NOT NULL,
    PRIMARY KEY (run_key, board_key)
);
CREATE TABLE IF NOT EXISTS board_batches (
    run_key TEXT NOT NULL,
    board_key TEXT NOT NULL,
    owner TEXT NOT NULL,
    client_batch_id TEXT NOT NULL,
    first_seq BIGINT NOT NULL,
    last_seq BIGINT NOT NULL,
    PRIMARY KEY (run_key, board_key, owner, client_batch_id)
);
CREATE TABLE IF NOT EXISTS board_sessions (
    run_key TEXT PRIMARY KEY,
    closed BIGINT NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS board_flags (
    name TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""

Exec = Callable[[str, tuple[Any, ...]], Any]

def _run_key(value: Any) -> str:
    """Return the board partition key for one live run.

    Live session ids are reused after a row is deleted. Ops, the sequence
    counter, and the close flag are stored under the run key minted when
    that run started.

    Args:
        value: Run key. An int is accepted for tests that used a stand-in.

    Returns:
        The stripped key.

    Raises:
        ValueError: The key is empty.
    """
    token = str(value if value is not None else "").strip()
    if not token:
        raise ValueError("missing board run key")
    return token[:80]




class BoardOpRejected(Exception):
    """The caller cannot apply this op to the board.

    Raised when a ``stroke_remove`` names a stroke owned by someone else,
    or a stroke that is not on this board.
    """


class BoardSessionClosed(Exception):
    """A board write was rejected and must not be stored.

    ``stale_run`` is true when the caller's run key is missing or belongs
    to a different live run. An ended session leaves it false.
    ``submitted`` is true when a student write hits a question board that
    has already been submitted. Teacher writes are not this case.

    Args:
        message: Short reason stored on the exception.
        stale_run: True when the run key does not match the live run.
        question_closed: True when a question board was closed. The class
            itself has not ended.
        submitted: True when the question copy is already submitted.
    """

    def __init__(
        self,
        message: str = "session has ended",
        *,
        stale_run: bool = False,
        question_closed: bool = False,
        submitted: bool = False,
    ) -> None:
        """Record whether the rejection is a stale run rather than an end.

        Args:
            message: Short reason.
            stale_run: True when the run key is missing or not current.
            question_closed: True when a question board was closed. The
                class itself has not ended.
            submitted: True when student ink arrives after Submit.
        """
        super().__init__(message)
        self.stale_run = bool(stale_run)
        self.question_closed = bool(question_closed)
        self.submitted = bool(submitted)


def normalize_board_key(raw: Any) -> str:
    """Return a canonical board key, or raise ``ValueError``.

    Args:
        raw: ``teacher``, ``shared``, ``team:<id>``, ``solo:<owner>``,
            or the route alias ``mine`` (resolved by the caller).

    Returns:
        The key with surrounding space removed.

    Raises:
        ValueError: The token is not a board key this store will write.
    """
    text = str(raw or "").strip()
    if not _BOARD_KEY.fullmatch(text):
        raise ValueError("Unknown board.")
    return text


def schema_race(exc: BaseException) -> bool:
    """True when DDL lost a create race against another worker.

    Postgres can raise ``UniqueViolation`` on ``pg_type`` while two
    sessions run ``CREATE TABLE IF NOT EXISTS`` together. The loser
    should continue; the table is already there.

    Args:
        exc: The driver exception from a DDL statement.
    """
    name = type(exc).__name__
    if name in {"UniqueViolation", "DuplicateTable", "DuplicateObject"}:
        return True
    code = getattr(exc, "sqlstate", None) or getattr(exc, "pgcode", None)
    return str(code or "") in {"23505", "42P07", "42710"}


def _now() -> str:
    """ISO timestamp stored beside each op."""
    return datetime.now().replace(microsecond=0).isoformat()


def _loads(raw: Any) -> dict[str, Any] | None:
    """Parse one stored op object.

    Args:
        raw: JSON text from ``board_ops.op``.

    Returns:
        The object, or ``None`` when the row is not a JSON object.
    """
    if isinstance(raw, dict):
        return raw
    try:
        parsed = json.loads(str(raw or ""))
    except (TypeError, ValueError, json.JSONDecodeError):
        return None
    if not isinstance(parsed, dict):
        return None
    return parsed


def _row_dict(row: Any) -> dict[str, Any]:
    """Copy a sqlite or Postgres row into a plain dict.

    Args:
        row: Driver row. ``None`` stays empty.
    """
    if row is None:
        return {}
    if isinstance(row, dict):
        return dict(row)
    return dict(row)


def _public_op(row: dict[str, Any]) -> dict[str, Any] | None:
    """Shape one stored row for a since-seq reply.

    Args:
        row: ``board_ops`` mapping including ``op`` JSON.

    Returns:
        Op fields plus ``board_seq``, ``board_key``, and ``owner``.
    """
    op = _loads(row.get("op"))
    if op is None:
        return None
    body = dict(op)
    body["board_seq"] = int(row.get("board_seq") or 0)
    body["board_key"] = str(row.get("board_key") or body.get("board_key") or "")
    body["owner"] = str(row.get("owner") or body.get("owner") or "")
    return body


def fold_to_public_blob(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Replay ops into the canvas blob shape viewers already understand.

    Strokes are not trimmed to the old 80-stroke cap. A ``stroke_remove``
    drops that stroke. Text with an empty body is deleted. The latest
    cursor on an op wins for that owner.

    Args:
        rows: Stored rows (``board_key``, ``board_seq``, ``op``, ``owner``)
            in any order.

    Returns:
        ``{strokes: {teacher, teams}, cursors, texts}``.
    """
    blob = default_canvas_sync()
    grouped: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        key = str(row.get("board_key") or "")
        grouped.setdefault(key, []).append(row)
    for key, items in grouped.items():
        items.sort(key=lambda item: int(item.get("board_seq") or 0))
        strokes, texts, equations, cursors, _board_image = _fold_board(items)
        if key == "teacher":
            blob["strokes"]["teacher"].extend(strokes)
        elif key == "shared" or key.startswith("team:"):
            team_key = "shared" if key == "shared" else key.split(":", 1)[1]
            bucket = blob["strokes"]["teams"].setdefault(team_key, [])
            bucket.extend(strokes)
        elif key.startswith("solo:"):
            solos = blob["strokes"].setdefault("solos", {})
            solos.setdefault(key, []).extend(strokes)
        blob["texts"].extend(texts)
        if equations:
            blob.setdefault("equations", []).extend(equations)
        for owner, cursor in cursors.items():
            blob["cursors"][owner] = cursor
    return blob


def fold_one_board(
    rows: list[dict[str, Any]], *, include_feedback: bool | None = None
) -> dict[str, Any]:
    """Replay one board's rows into strokes and texts.

    Args:
        rows: Stored rows for a single board, any order.
        include_feedback: True shows teacher feedback ink. False hides it.
            None shows it only after a ``feedback_release`` op on this board.

    Returns:
        ``{strokes, texts}`` in the shape the whiteboard paints.
    """
    ordered = sorted(rows, key=lambda item: int(item.get("board_seq") or 0))
    strokes, texts, equations, _cursors, board_image = _fold_board(
        ordered, include_feedback=include_feedback
    )
    view = {"strokes": strokes, "texts": texts}
    if equations:
        view["equations"] = equations
    if board_image:
        view["board_image"] = board_image
    return view


def feedback_released(rows: list[dict[str, Any]]) -> bool:
    """True when this board has a teacher feedback release op.

    Args:
        rows: Stored rows for one board, any order. Each row's ``op`` is
            a JSON string or an already-decoded dict.
    """
    for row in rows:
        raw = row.get("op") if isinstance(row, dict) else None
        op = raw if isinstance(raw, dict) else _loads(raw)
        if not isinstance(op, dict) and isinstance(row, dict) and row.get("type"):
            op = row
        if isinstance(op, dict) and str(op.get("type") or "") == "feedback_release":
            return True
    return False


def _stored_text_body(raw: Any) -> str:
    """Strip and cap one label body for storage on ``text_upsert``.

    Args:
        raw: Client or folded text.

    Returns:
        At most ``MAX_TEXT_BODY_LEN`` characters.
    """
    return str(raw or "").strip()[:MAX_TEXT_BODY_LEN]


def _clip_runs_list(raw: list[Any], target_chars: int) -> list[dict[str, Any]]:
    """Trim run-length segments to ``target_chars`` code units.

    Args:
        raw: Client ``runs`` list.
        target_chars: Stored label length the runs must cover after clipping.

    Returns:
        Parsed segments, possibly shorter than ``raw``.
    """
    if target_chars < 1:
        return []
    cleaned: list[dict[str, Any]] = []
    remaining = int(target_chars)
    for row in raw:
        if remaining < 1:
            break
        if not isinstance(row, dict):
            return []
        try:
            length = int(row.get("len") or 0)
        except (TypeError, ValueError):
            return []
        if length < 1:
            return []
        take = min(length, remaining)
        item: dict[str, Any] = {"len": take}
        if bool(row.get("bold")):
            item["bold"] = True
        if bool(row.get("underline")):
            item["underline"] = True
        script = str(row.get("script") or "").strip().lower()
        if script in {"super", "sub"}:
            item["script"] = script
        if "size" in row:
            stored = stored_text_size(row.get("size"))
            if stored is not None:
                item["size"] = stored
        if cleaned and _runs_same_style(cleaned[-1], item):
            cleaned[-1]["len"] += take
        else:
            cleaned.append(item)
        remaining -= take
    if remaining != 0:
        return []
    return cleaned


def _runs_same_style(left: dict[str, Any], right: dict[str, Any]) -> bool:
    """True when two run dicts carry the same optional style keys."""
    for key in ("bold", "underline", "script", "size"):
        if bool(left.get(key)) != bool(right.get(key)):
            return False
        if left.get(key) and right.get(key) and str(left.get(key)) != str(right.get(key)):
            return False
    return True


def _text_runs_field(op: dict[str, Any], stored_text: str) -> dict[str, Any]:
    """Normalize optional highlight ``runs`` for one stored label body.

    Runs are stored only when there are at least two styled segments that
    cover ``stored_text``. A missing, invalid, or over-cap list is omitted so
    older rows are never rewritten on read.

    Args:
        op: One ``text_upsert`` object.
        stored_text: Label body after strip and ``MAX_TEXT_BODY_LEN`` cap.
    """
    raw = op.get("runs")
    if not isinstance(raw, list) or len(raw) < 2:
        return {}
    body = str(stored_text or "")
    if not body:
        return {}
    cleaned = _clip_runs_list(raw, len(body))
    if len(cleaned) < 2:
        return {}
    if len(cleaned) > MAX_TEXT_RUNS:
        return {}
    encoded = json.dumps(cleaned, separators=(",", ":"), ensure_ascii=True)
    if len(encoded.encode("utf-8")) > MAX_TEXT_RUNS_JSON_BYTES:
        return {}
    return {"runs": cleaned}


def _finalize_text_upsert_fields(
    text_op: dict[str, Any], *, runs_source: dict[str, Any] | None = None
) -> None:
    """Cap label text and normalize highlight runs on one ``text_upsert`` op.

    Args:
        text_op: Op dict mutated in place.
        runs_source: Object carrying ``runs`` when it is not already on ``text_op``.
    """
    stored = _stored_text_body(text_op.get("text"))
    text_op["text"] = stored
    source = runs_source if runs_source is not None else text_op
    text_op.update(_text_style_fields(source))
    runs_patch = _text_runs_field(source, stored)
    if runs_patch:
        text_op.update(runs_patch)
    else:
        text_op.pop("runs", None)


def _text_style_fields(op: dict[str, Any]) -> dict[str, Any]:
    """Normalize optional text-format fields from a ``text_upsert`` op.

    ``size`` is written only when the op already has ``S``, ``M``, ``L``,
    or a legacy integer. A missing field is left off so the stored row is
    not rewritten; readers treat that as M.

    Args:
        op: One ``text_upsert`` object.
    """
    style: dict[str, Any] = {}
    if bool(op.get("bold")):
        style["bold"] = True
    if bool(op.get("underline")):
        style["underline"] = True
    script = str(op.get("script") or "").strip().lower()
    if script in {"super", "sub"}:
        style["script"] = script
    if "size" in op:
        stored = stored_text_size(op.get("size"))
        if stored is not None:
            style["size"] = stored
    return style


def _board_wipe_owner(exec_: Exec, run_key: str, board_key: str, wipe_id: str) -> str | None:
    """Return the owner recorded on one ``board_wipe`` op, if present."""
    cursor = exec_(
        """
        SELECT op, owner FROM board_ops
        WHERE run_key = ? AND board_key = ? AND stroke_id = ?
        ORDER BY board_seq DESC
        LIMIT 4
        """,
        (run_key, board_key, wipe_id),
    )
    for row in cursor.fetchall():
        item = _row_dict(row)
        op = _loads(item.get("op"))
        if (
            isinstance(op, dict)
            and str(op.get("type") or "") == "board_wipe"
            and str(op.get("id") or "") == wipe_id
        ):
            return str(item.get("owner") or op.get("owner") or "").strip() or None
    cursor = exec_(
        """
        SELECT op FROM board_ops
        WHERE run_key = ? AND board_key = ?
        ORDER BY board_seq
        """,
        (run_key, board_key),
    )
    for row in cursor.fetchall():
        op = _loads(_row_dict(row).get("op"))
        if (
            isinstance(op, dict)
            and str(op.get("type") or "") == "board_wipe"
            and str(op.get("id") or "") == wipe_id
        ):
            return str(op.get("owner") or "").strip() or None
    return None


def _unwipe_for_wipe_exists(exec_: Exec, run_key: str, board_key: str, wipe_id: str) -> bool:
    """True when an unwipe already cancelled this wipe."""
    cursor = exec_(
        """
        SELECT op FROM board_ops
        WHERE run_key = ? AND board_key = ?
        ORDER BY board_seq
        """,
        (run_key, board_key),
    )
    for row in cursor.fetchall():
        op = _loads(_row_dict(row).get("op"))
        if (
            isinstance(op, dict)
            and str(op.get("type") or "") == "board_unwipe"
            and str(op.get("wipe_id") or "") == wipe_id
        ):
            return True
    return False


def _assert_unwipe_allowed(
    exec_: Exec, run_key: str, board_key: str, owner: str, wipe_id: str
) -> None:
    """Reject an unwipe that cannot safely cancel one wipe."""
    wipe_owner = _board_wipe_owner(exec_, run_key, board_key, wipe_id)
    if not wipe_owner:
        raise BoardOpRejected("wipe undo target is missing")
    if wipe_owner != owner:
        raise BoardOpRejected("wipe undo target belongs to another writer")
    if _unwipe_for_wipe_exists(exec_, run_key, board_key, wipe_id):
        raise BoardOpRejected("wipe was already undone")


def _wipe_owner_ink(
    strokes: dict[str, dict[str, Any]],
    order: list[str],
    texts: dict[str, dict[str, Any]],
    text_order: list[str],
    equations: dict[str, dict[str, Any]],
    equation_order: list[str],
    owner: str,
) -> None:
    """Remove every stroke, text, and equation owned by ``owner``."""
    who = str(owner or "").strip()
    if not who:
        return
    drop_strokes = [sid for sid, row in strokes.items() if str(row.get("owner") or "") == who]
    for sid in drop_strokes:
        strokes.pop(sid, None)
    order[:] = [sid for sid in order if sid in strokes]
    drop_texts = [sid for sid, row in texts.items() if str(row.get("owner") or "") == who]
    for sid in drop_texts:
        texts.pop(sid, None)
    text_order[:] = [sid for sid in text_order if sid in texts]
    drop_eq = [sid for sid, row in equations.items() if str(row.get("owner") or "") == who]
    for sid in drop_eq:
        equations.pop(sid, None)
    equation_order[:] = [sid for sid in equation_order if sid in equations]


def _capture_owner_ink(
    strokes: dict[str, dict[str, Any]],
    order: list[str],
    texts: dict[str, dict[str, Any]],
    text_order: list[str],
    equations: dict[str, dict[str, Any]],
    equation_order: list[str],
    owner: str,
) -> dict[str, Any]:
    """Copy strokes, texts, and equations owned by ``owner`` before one wipe."""
    who = str(owner or "").strip()
    stroke_rows: list[dict[str, Any]] = []
    for sid in order:
        row = strokes.get(sid)
        if not row or str(row.get("owner") or "") != who:
            continue
        stroke_rows.append(copy.deepcopy(row))
    text_rows: list[dict[str, Any]] = []
    for sid in text_order:
        row = texts.get(sid)
        if not row or str(row.get("owner") or "") != who:
            continue
        text_rows.append(copy.deepcopy(row))
    equation_rows: list[dict[str, Any]] = []
    for sid in equation_order:
        row = equations.get(sid)
        if not row or str(row.get("owner") or "") != who:
            continue
        equation_rows.append(copy.deepcopy(row))
    return {"strokes": stroke_rows, "texts": text_rows, "equations": equation_rows}


def _restore_captured_ink(
    strokes: dict[str, dict[str, Any]],
    order: list[str],
    texts: dict[str, dict[str, Any]],
    text_order: list[str],
    equations: dict[str, dict[str, Any]],
    equation_order: list[str],
    snapshot: dict[str, Any],
    owner: str,
) -> None:
    """Put one owner's ink back from a server-captured wipe archive."""
    who = str(owner or "").strip()
    if not who:
        return
    for raw in snapshot.get("strokes") if isinstance(snapshot.get("strokes"), list) else []:
        if not isinstance(raw, dict):
            continue
        sid = str(raw.get("id") or "").strip()[:80]
        if not sid or sid in strokes:
            continue
        points = _batch_points(raw.get("points"))
        if not points:
            continue
        strokes[sid] = {
            "id": sid,
            "owner": who,
            "team_id": raw.get("team_id"),
            "color": str(raw.get("color") or "").strip() or cursor_color_for(who),
            "points": points[:MAX_POINTS],
        }
        order.append(sid)
    for raw in snapshot.get("texts") if isinstance(snapshot.get("texts"), list) else []:
        if not isinstance(raw, dict):
            continue
        sid = str(raw.get("id") or "").strip()[:80]
        if not sid or sid in texts:
            continue
        _fold_text(texts, text_order, {**raw, "type": "text_upsert", "owner": who})
    for raw in snapshot.get("equations") if isinstance(snapshot.get("equations"), list) else []:
        if not isinstance(raw, dict):
            continue
        sid = str(raw.get("id") or "").strip()[:80]
        if not sid or sid in equations:
            continue
        _fold_equation(equations, equation_order, {**raw, "type": "equation_upsert", "owner": who})


def _fold_board_image(op: dict[str, Any], owner: str) -> dict[str, Any] | None:
    """Build one student board image record from a ``board_image_set`` op.

    Args:
        op: Stored op.
        owner: Row owner when the op omits one.
    """
    try:
        from board_student_images import normalize_board_image_rect
    except ImportError:
        from lms.board_student_images import normalize_board_image_rect
    url = str(op.get("url") or "").strip()
    if not url:
        return None
    rect = normalize_board_image_rect(op)
    if rect is None:
        return None
    who = str(op.get("owner") or owner or "").strip()
    return {"url": url, **rect, "owner": who}


def _fold_board(
    items: list[dict[str, Any]],
    *,
    include_feedback: bool | None = None,
) -> tuple[
    list[dict[str, Any]],
    list[dict[str, Any]],
    list[dict[str, Any]],
    dict[str, dict[str, Any]],
    dict[str, Any] | None,
]:
    """Replay one board's ops into strokes, texts, equations, and cursors.

    Args:
        items: Rows for a single ``board_key``, oldest sequence first.
        include_feedback: True keeps feedback-layer ink. False drops it.
            None keeps it only after ``feedback_release``.

    Returns:
        Stroke list, text list, equation list, and cursors keyed by owner.
    """
    show_feedback = (
        feedback_released(items) if include_feedback is None else bool(include_feedback)
    )
    strokes: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    texts: dict[str, dict[str, Any]] = {}
    text_order: list[str] = []
    equations: dict[str, dict[str, Any]] = {}
    equation_order: list[str] = []
    cursors: dict[str, dict[str, Any]] = {}
    wipe_archives: dict[str, dict[str, Any]] = {}
    undone_wipes: set[str] = set()
    board_image: dict[str, Any] | None = None
    for row in items:
        op = _loads(row.get("op"))
        if op is None:
            continue
        if str(op.get("type") or "") == "feedback_release":
            continue
        if str(op.get("layer") or "") == "feedback" and not show_feedback:
            continue
        _note_cursor(cursors, op, str(row.get("owner") or ""))
        kind = str(op.get("type") or "")
        sid = str(op.get("id") or "")
        who = str(op.get("owner") or row.get("owner") or "").strip()
        if kind == "board_wipe":
            wid = str(sid or "").strip()
            if wid:
                wipe_archives[wid] = _capture_owner_ink(
                    strokes, order, texts, text_order, equations, equation_order, who
                )
            _wipe_owner_ink(strokes, order, texts, text_order, equations, equation_order, who)
            continue
        if kind == "board_unwipe":
            wid = str(op.get("wipe_id") or "").strip()
            if wid and wid in wipe_archives and wid not in undone_wipes:
                _restore_captured_ink(
                    strokes,
                    order,
                    texts,
                    text_order,
                    equations,
                    equation_order,
                    wipe_archives[wid],
                    who,
                )
                undone_wipes.add(wid)
            continue
        if kind == "stroke_remove":
            if sid in strokes:
                del strokes[sid]
                order = [item for item in order if item != sid]
            continue
        if kind == "text_upsert":
            _fold_text(texts, text_order, op)
            continue
        if kind == "equation_upsert":
            _fold_equation(equations, equation_order, op)
            continue
        if kind == "board_image_set":
            row_image = _fold_board_image(op, who)
            if row_image is not None:
                board_image = row_image
            continue
        if kind == "board_image_remove":
            if board_image is not None:
                remove_id = str(op.get("id") or "board-image").strip()[:80] or "board-image"
                image_id = str(board_image.get("id") or "board-image").strip()[:80] or "board-image"
                if remove_id == image_id and (
                    who == "teacher"
                    or not who
                    or str(board_image.get("owner") or "") == who
                ):
                    board_image = None
            continue
        if kind not in {"stroke_add", "pts_append", "stroke_end"} or not sid:
            continue
        _fold_stroke(strokes, order, op, sid)
    painted = [strokes[sid] for sid in order if sid in strokes and strokes[sid]["points"]]
    labels = [texts[sid] for sid in text_order if sid in texts]
    eqs = [equations[sid] for sid in equation_order if sid in equations]
    return painted, labels, eqs, cursors, board_image


def _note_cursor(cursors: dict[str, dict[str, Any]], op: dict[str, Any], owner: str) -> None:
    """Keep the latest cursor carried on an op.

    Args:
        cursors: Owner to cursor, mutated.
        op: One op object. No cursor fields means no change.
        owner: Row owner, used when the op omits one.
    """
    point = _clean_point([op.get("x"), op.get("y")])
    if point is None:
        return
    who = str(op.get("owner") or owner or "").strip()
    if not who:
        return
    team_id = op.get("team_id")
    try:
        team_n = int(team_id) if team_id not in (None, "") else None
    except (TypeError, ValueError):
        team_n = None
    cursors[who] = {
        "owner": who,
        "name": str(op.get("name") or who).strip() or who,
        "color": str(op.get("color") or "").strip() or cursor_color_for(who),
        "x": point[0],
        "y": point[1],
        "team_id": team_n,
    }


def _fold_text(
    texts: dict[str, dict[str, Any]],
    order: list[str],
    op: dict[str, Any],
) -> None:
    """Insert, replace, or delete one text label.

    Args:
        texts: Id to label, mutated.
        order: First-seen ids, mutated.
        op: ``text_upsert`` object. An empty body deletes.
    """
    sid = str(op.get("id") or "").strip()
    if not sid:
        return
    body = _stored_text_body(op.get("text"))
    if not body:
        texts.pop(sid, None)
        return
    point = _clean_point([op.get("x"), op.get("y")])
    if point is None:
        return
    if sid not in texts:
        order.append(sid)
    team_id = op.get("team_id")
    try:
        team_n = int(team_id) if team_id not in (None, "") else None
    except (TypeError, ValueError):
        team_n = None
    owner = str(op.get("owner") or "").strip() or "teacher"
    row = {
        "id": sid[:80],
        "owner": owner,
        "name": str(op.get("name") or owner).strip() or owner,
        "color": str(op.get("color") or "").strip() or cursor_color_for(owner),
        "x": point[0],
        "y": point[1],
        "team_id": team_n,
        "text": body,
    }
    row.update(_text_style_fields(op))
    row.update(_text_runs_field(op, body))
    if "size" not in row:
        row["size"] = read_text_size(None, present=False)
    texts[sid] = row


def _fold_equation(
    equations: dict[str, dict[str, Any]],
    order: list[str],
    op: dict[str, Any],
) -> None:
    """Insert, replace, or delete one equation object.

    Args:
        equations: Id to equation, mutated.
        order: First-seen ids, mutated.
        op: ``equation_upsert`` object. Empty ``latex`` deletes.
    """
    sid = str(op.get("id") or "").strip()
    if not sid:
        return
    latex = str(op.get("latex") or "").strip()
    if not latex:
        equations.pop(sid, None)
        return
    point = _clean_point([op.get("x"), op.get("y")])
    if point is None:
        return
    if sid not in equations:
        order.append(sid)
    team_id = op.get("team_id")
    try:
        team_n = int(team_id) if team_id not in (None, "") else None
    except (TypeError, ValueError):
        team_n = None
    owner = str(op.get("owner") or "").strip() or "teacher"
    equations[sid] = {
        "id": sid[:80],
        "owner": owner,
        "name": str(op.get("name") or owner).strip() or owner,
        "color": str(op.get("color") or "").strip() or cursor_color_for(owner),
        "x": point[0],
        "y": point[1],
        "team_id": team_n,
        "latex": latex[:MAX_LATEX_LEN],
    }


def _fold_stroke(
    strokes: dict[str, dict[str, Any]],
    order: list[str],
    op: dict[str, Any],
    sid: str,
) -> None:
    """Create or extend one stroke. ``stroke_end`` does not add points.

    Args:
        strokes: Id to stroke, mutated.
        order: First-seen ids, mutated.
        op: Stroke op.
        sid: Stroke id.
    """
    incoming = op.get("points") if isinstance(op.get("points"), list) else []
    cleaned = _batch_points(incoming) if incoming else []
    current = strokes.get(sid)
    if current is None:
        if str(op.get("type") or "") == "stroke_end" or not cleaned:
            return
        owner = str(op.get("owner") or "").strip() or "teacher"
        team_id = op.get("team_id")
        try:
            team_n = int(team_id) if team_id not in (None, "") else None
        except (TypeError, ValueError):
            team_n = None
        strokes[sid] = {
            "id": sid,
            "owner": owner,
            "team_id": team_n,
            "color": str(op.get("color") or "").strip() or cursor_color_for(owner),
            "points": cleaned[:MAX_POINTS],
        }
        order.append(sid)
        return
    if str(op.get("type") or "") == "stroke_end":
        return
    for point in cleaned:
        if len(current["points"]) >= MAX_POINTS:
            break
        if current["points"] and current["points"][-1] == point:
            continue
        current["points"].append(point)


def _stroke_state(exec_: Exec, run_key: str, board_key: str, stroke_id: str) -> dict[str, Any] | None:
    """Replay one stroke's ops into owner, life, and point count.

    Args:
        exec_: Transaction statement runner.
        run_key: Key minted when this live run started.
        board_key: Board the stroke lives on.
        stroke_id: Client stroke id.

    Returns:
        ``{owner, alive, npoints, last}``, or ``None`` when the id was
        never added on this board.
    """
    cursor = exec_(
        """
        SELECT op, owner FROM board_ops
        WHERE run_key = ? AND board_key = ? AND stroke_id = ?
        ORDER BY board_seq ASC
        """,
        (_run_key(run_key), board_key, stroke_id),
    )
    owner = ""
    alive = False
    seen = False
    points: list[list[float]] = []
    for row in cursor.fetchall():
        item = _row_dict(row)
        op = _loads(item.get("op"))
        if op is None:
            continue
        kind = str(op.get("type") or "")
        if kind == "stroke_remove":
            alive = False
            points = []
            seen = True
            continue
        if kind == "text_upsert":
            seen = True
            owner = str(item.get("owner") or op.get("owner") or owner)
            alive = bool(str(op.get("text") or "").strip())
            continue
        if kind not in {"stroke_add", "pts_append", "stroke_end"}:
            continue
        seen = True
        if not owner:
            owner = str(item.get("owner") or op.get("owner") or "")
        if kind == "stroke_end":
            alive = True
            continue
        if not alive and kind == "stroke_add":
            points = []
        alive = True
        for point in _batch_points(op.get("points") if isinstance(op.get("points"), list) else []):
            if len(points) >= MAX_POINTS:
                break
            if points and points[-1] == point:
                continue
            points.append(point)
    if not seen:
        return None
    return {
        "owner": owner,
        "alive": alive,
        "npoints": len(points),
        "last": points[-1] if points else None,
    }


def _equation_owner(exec_: Exec, run_key: str, board_key: str, equation_id: str) -> str | None:
    """Return the current owner of an equation object, if one is still visible."""
    cursor = exec_(
        """
        SELECT op, owner FROM board_ops
        WHERE run_key = ? AND board_key = ? AND stroke_id = ?
        ORDER BY board_seq ASC
        """,
        (_run_key(run_key), board_key, equation_id),
    )
    owner = ""
    alive = False
    for row in cursor.fetchall():
        item = _row_dict(row)
        op = _loads(item.get("op"))
        if not isinstance(op, dict) or str(op.get("type") or "") != "equation_upsert":
            continue
        owner = str(item.get("owner") or op.get("owner") or owner)
        alive = bool(str(op.get("latex") or "").strip())
    return owner if alive else None


def _text_owner(exec_: Exec, run_key: str, board_key: str, text_id: str) -> str | None:
    """Return the current owner of a text label, if one is still visible.

    Args:
        exec_: Transaction statement runner.
        run_key: Key minted when this live run started.
        board_key: Board the label lives on.
        text_id: Client text id.
    """
    state = _stroke_state(exec_, run_key, board_key, text_id)
    if state is None or not state.get("alive"):
        return None
    return str(state.get("owner") or "") or None


class _BoardStore:
    """Shared append, read, and fold logic for sqlite and Postgres.

    Subclasses open the transaction and run ``ensure_schema``.
    ``on_committed`` runs after a transaction that stored new ops.
    """

    on_committed: Callable[[str, str], None] | None = None

    def append_ink(
        self,
        run_key: str,
        board_key: str,
        *,
        owner: str,
        name: str,
        color: str | None,
        team_id: int | None,
        stroke_id: str | None,
        points: Any = None,
        point: Any = None,
        ended: bool = False,
        batched: bool = False,
        x: Any = None,
        y: Any = None,
        client_batch_id: str | None = None,
    ) -> dict[str, Any]:
        """Turn one presence POST into stroke ops and append them.

        A legacy lift (``ended`` without a ``points`` list) does not add
        samples. A new stroke is ``stroke_add``; a later batch is
        ``pts_append``. The per-stroke point cap still applies.

        Args:
            run_key: Key minted when this live run started.
            board_key: ``teacher``, ``team:<id>``, ``shared``, or ``solo:<id>``.
            owner: Writer id. ``teacher`` or a roster id string.
            name: Cursor label.
            color: Optional hex colour.
            team_id: Team stamped on the cursor and stroke.
            stroke_id: Stable id while the pointer is down.
            points: Batch of ``[x, y]`` pairs. Wins over ``point``.
            point: Legacy single sample.
            ended: True on the last batch of a stroke.
            batched: True when the client sent a ``points`` list, even empty.
            x: Cursor x in 0–1.
            y: Cursor y in 0–1.
            client_batch_id: Retry token. A repeat returns the first result.

        Returns:
            ``{board_key, board_seq, ops, duplicate}``.
        """
        key = normalize_board_key(board_key)
        who = str(owner or "").strip() or "teacher"
        sid = str(stroke_id or "").strip()[:80]
        tint = (color or "").strip() or cursor_color_for(who)
        label = str(name or who).strip() or who

        def work(exec_: Exec) -> dict[str, Any]:
            ops = self._ink_ops(
                exec_,
                run_key,
                key,
                owner=who,
                name=label,
                color=tint,
                team_id=team_id,
                stroke_id=sid,
                points=points,
                point=point,
                ended=ended,
                batched=batched,
                x=x,
                y=y,
            )
            return self._insert_ops(
                exec_,
                _run_key(run_key),
                key,
                who,
                ops,
                client_batch_id,
            )

        return self._run(work, run_key, key, who, client_batch_id)

    def append_equation(
        self,
        run_key: str,
        board_key: str,
        *,
        owner: str,
        name: str,
        equation_id: str,
        latex: str,
        x: Any,
        y: Any,
        color: str | None,
        team_id: int | None,
        client_batch_id: str | None = None,
    ) -> dict[str, Any]:
        """Append one ``equation_upsert``. Another owner's equation is left as-is."""
        key = normalize_board_key(board_key)
        who = str(owner or "").strip() or "teacher"
        sid = str(equation_id or "").strip()[:80]

        def work(exec_: Exec) -> dict[str, Any]:
            ops: list[dict[str, Any]] = []
            if sid:
                current = _equation_owner(exec_, _run_key(run_key), key, sid)
                if current is None or current == who:
                    ops = [
                        {
                            "type": "equation_upsert",
                            "id": sid,
                            "owner": who,
                            "name": str(name or who).strip() or who,
                            "latex": str(latex or ""),
                            "x": x,
                            "y": y,
                            "color": (color or "").strip() or cursor_color_for(who),
                            "team_id": team_id,
                        }
                    ]
            return self._insert_ops(
                exec_,
                _run_key(run_key),
                key,
                who,
                ops,
                client_batch_id,
            )

        return self._run(work, run_key, key, who, client_batch_id)

    def append_wipe(
        self,
        run_key: str,
        board_key: str,
        *,
        owner: str,
        wipe_id: str,
        client_batch_id: str | None = None,
    ) -> dict[str, Any]:
        """Append ``board_wipe`` for one owner on this board."""
        key = normalize_board_key(board_key)
        who = str(owner or "").strip() or "teacher"
        wid = str(wipe_id or "").strip()[:80] or f"wipe-{who}"
        op = {"type": "board_wipe", "id": wid, "owner": who}

        def work(exec_: Exec) -> dict[str, Any]:
            return self._insert_ops(
                exec_,
                _run_key(run_key),
                key,
                who,
                [op],
                client_batch_id,
            )

        return self._run(work, run_key, key, who, client_batch_id)

    def append_unwipe(
        self,
        run_key: str,
        board_key: str,
        *,
        owner: str,
        unwipe_id: str,
        wipe_id: str,
        client_batch_id: str | None = None,
    ) -> dict[str, Any]:
        """Append ``board_unwipe`` that cancels one prior ``board_wipe`` by id."""
        key = normalize_board_key(board_key)
        who = str(owner or "").strip() or "teacher"
        uid = str(unwipe_id or "").strip()[:80] or f"unwipe-{who}"
        wid = str(wipe_id or "").strip()[:80]
        if not wid:
            raise BoardOpRejected("wipe undo needs a wipe id")
        op = {"type": "board_unwipe", "id": uid, "owner": who, "wipe_id": wid}

        def work(exec_: Exec) -> dict[str, Any]:
            _assert_unwipe_allowed(exec_, _run_key(run_key), key, who, wid)
            return self._insert_ops(
                exec_,
                _run_key(run_key),
                key,
                who,
                [op],
                client_batch_id,
            )

        return self._run(work, run_key, key, who, client_batch_id)

    def append_text(
        self,
        run_key: str,
        board_key: str,
        *,
        owner: str,
        name: str,
        text_id: str,
        text: str,
        x: Any,
        y: Any,
        color: str | None,
        team_id: int | None,
        client_batch_id: str | None = None,
        bold: bool | None = None,
        underline: bool | None = None,
        script: str | None = None,
        size: str | int | None = None,
        runs: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Append one ``text_upsert``. Another owner's label is left as-is.

        ``size`` is ``S``, ``M``, or ``L`` on the same text op. A missing
        size is not written. Legacy integers 1–4 are still accepted.
        ``runs`` holds highlight-only styles when at least two segments apply.

        Args:
            run_key: Key minted when this live run started.
            board_key: Board the label belongs on.
            owner: Writer id.
            name: Display name stored with the label.
            text_id: Stable client id.
            text: Label body. Empty deletes.
            x: Normalized x in 0–1.
            y: Normalized y in 0–1.
            color: Optional hex colour.
            team_id: Team id when the board is shared.
            client_batch_id: Retry token.

        Returns:
            ``{board_key, board_seq, ops, duplicate}``.
        """
        key = normalize_board_key(board_key)
        who = str(owner or "").strip() or "teacher"
        sid = str(text_id or "").strip()[:80]

        def work(exec_: Exec) -> dict[str, Any]:
            ops: list[dict[str, Any]] = []
            if sid:
                current = _text_owner(exec_, _run_key(run_key), key, sid)
                if current is not None and current != who:
                    ops = []
                else:
                    text_op: dict[str, Any] = {
                        "type": "text_upsert",
                        "id": sid,
                        "owner": who,
                        "name": str(name or who).strip() or who,
                        "text": str(text or ""),
                        "x": x,
                        "y": y,
                        "color": (color or "").strip() or cursor_color_for(who),
                        "team_id": team_id,
                    }
                    style_seed: dict[str, Any] = {
                        "bold": bold,
                        "underline": underline,
                        "script": script,
                        "size": size,
                    }
                    if isinstance(runs, list):
                        style_seed["runs"] = runs
                    _finalize_text_upsert_fields(text_op, runs_source=style_seed)
                    ops = [text_op]
            return self._insert_ops(
                exec_,
                _run_key(run_key),
                key,
                who,
                ops,
                client_batch_id,
            )

        return self._run(work, run_key, key, who, client_batch_id)

    def append_remove(
        self,
        run_key: str,
        board_key: str,
        *,
        owner: str,
        stroke_id: str,
        client_batch_id: str | None = None,
    ) -> dict[str, Any]:
        """Append ``stroke_remove`` for a stroke this owner drew.

        Args:
            run_key: Key minted when this live run started.
            board_key: Board the stroke was written to.
            owner: Caller. Must match the stroke's owner.
            stroke_id: Stroke to drop.
            client_batch_id: Retry token.

        Returns:
            ``{board_key, board_seq, ops, duplicate}``.

        Raises:
            BoardOpRejected: The stroke is missing or owned by someone else.
        """
        key = normalize_board_key(board_key)
        who = str(owner or "").strip() or "teacher"
        sid = str(stroke_id or "").strip()[:80]
        op = {"type": "stroke_remove", "id": sid, "owner": who}
        return self.append_ops(
            _run_key(run_key),
            key,
            owner=who,
            ops=[op],
            client_batch_id=client_batch_id,
        )

    def append_ops(
        self,
        run_key: str,
        board_key: str,
        *,
        owner: str,
        ops: list[dict[str, Any]],
        client_batch_id: str | None = None,
        class_id: int | None = None,
    ) -> dict[str, Any]:
        """Append a caller-built op list after owner checks.

        ``stroke_remove`` must name this owner's live stroke. A repeated
        ``client_batch_id`` returns the original rows.

        Args:
            run_key: Key minted when this live run started.
            board_key: Destination board.
            owner: Authenticated writer. Client-supplied owners are ignored.
            ops: Op objects. Unknown types are dropped.
            client_batch_id: Retry token.
            class_id: School class id for board-image allowlisting. When it
                is missing, every ``board_image_*`` op is dropped. This
                store does not read school tables.

        Returns:
            ``{board_key, board_seq, ops, duplicate}``.

        Raises:
            BoardOpRejected: A remove targets a stroke this owner does not hold.
            ValueError: The batch is larger than ``MAX_OPS_PER_BATCH``.
        """
        key = normalize_board_key(board_key)
        who = str(owner or "").strip() or "teacher"
        if len(ops) > MAX_OPS_PER_BATCH:
            raise ValueError("Too many board ops in one batch.")
        from question_board import assert_board_run_key

        stored_run = assert_board_run_key(run_key)

        def work(exec_: Exec) -> dict[str, Any]:
            prepared = self._prepare_client_ops(exec_, _run_key(stored_run), key, who, ops, class_id)
            return self._insert_ops(
                exec_,
                _run_key(stored_run),
                key,
                who,
                prepared,
                client_batch_id,
            )

        return self._run(work, run_key, key, who, client_batch_id)

    def since(
        self, run_key: str, board_key: str, since_seq: int
    ) -> dict[str, Any]:
        """Return ops with ``since_seq < board_seq <=`` the head read first.

        The head is the counter value at the start of this read. Rows
        committed after that read are left for the next poll, so a reply
        never contains a sequence past the ``board_seq`` it reports. A gap
        wider than ``MAX_DELTA_OPS`` sets ``snapshot`` and returns no op
        list. ``since_seq`` equal to the current sequence is empty. A
        ``since_seq`` past the head is also a snapshot: the caller is on
        a stale cursor, and an empty delta would keep old ink on screen.

        Args:
            run_key: Key minted when this live run started.
            board_key: One board.
            since_seq: Last sequence the caller already applied.

        Returns:
            ``{board_key, board_seq, since, ops, snapshot}``.
        """
        key = normalize_board_key(board_key)
        since_n = max(0, int(since_seq))

        def work(exec_: Exec) -> dict[str, Any]:
            current = self._current_seq(exec_, _run_key(run_key), key)
            # A cursor past this board's head is a previous generation or a
            # purged board. Return the current picture instead of an empty
            # delta that would leave the caller painting stale ink.
            if since_n > current:
                return {
                    "board_key": key,
                    "board_seq": current,
                    "since": since_n,
                    "ops": [],
                    "snapshot": True,
                }
            if current - since_n > MAX_DELTA_OPS:
                return {
                    "board_key": key,
                    "board_seq": current,
                    "since": since_n,
                    "ops": [],
                    "snapshot": True,
                }
            cursor = exec_(
                """
                SELECT board_key, board_seq, op, owner
                FROM board_ops
                WHERE run_key = ? AND board_key = ? AND board_seq > ? AND board_seq <= ?
                ORDER BY board_seq ASC
                LIMIT ?
                """,
                (_run_key(run_key), key, since_n, current, MAX_DELTA_OPS + 1),
            )
            rows = [_row_dict(row) for row in cursor.fetchall()]
            if len(rows) > MAX_DELTA_OPS:
                return {
                    "board_key": key,
                    "board_seq": current,
                    "since": since_n,
                    "ops": [],
                    "snapshot": True,
                }
            ops = [op for op in (_public_op(row) for row in rows) if op is not None]
            return {
                "board_key": key,
                "board_seq": current,
                "since": since_n,
                "ops": ops,
                "snapshot": False,
            }

        return self._read(work)

    def since_many(
        self, run_key: str, cursors: dict[str, int]
    ) -> dict[str, dict[str, Any]]:
        """Return since-seq deltas for many boards in one query.

        Each cursor is that board's last applied sequence. A gap wider
        than ``MAX_DELTA_OPS`` sets ``snapshot`` and returns no op list.
        A cursor past the head does too, so a fresh generation does not
        keep the previous board's ink. Boards with no counter still come
        back at sequence 0. The counter stores the last assigned
        sequence, the same value ``since`` reports as ``board_seq``.

        Args:
            run_key: Key minted when this live run started.
            cursors: ``board_key`` to last sequence. An empty map reads
                nothing.

        Returns:
            ``board_key`` to ``{board_key, board_seq, since, ops, snapshot, last_at}``.
        """
        cleaned: dict[str, int] = {}
        for raw_key, raw_since in (cursors or {}).items():
            key = normalize_board_key(raw_key)
            cleaned[key] = max(0, int(raw_since))
        if not cleaned:
            return {}
        run = _run_key(run_key)
        keys = list(cleaned)

        def work(exec_: Exec) -> dict[str, dict[str, Any]]:
            """Read heads, new ops, and last touch in one statement."""
            head_marks = ",".join("?" for _ in keys)
            op_clauses: list[str] = []
            op_params: list[Any] = [run]
            for key in keys:
                since_n = cleaned[key]
                op_clauses.append(
                    """
                    (
                        board_key = ? AND board_seq > ?
                        AND COALESCE((
                            SELECT c.next_seq FROM board_counters c
                            WHERE c.run_key = board_ops.run_key
                              AND c.board_key = board_ops.board_key
                        ), 0) - ? <= ?
                    )
                    """
                )
                op_params.extend([key, since_n, since_n, MAX_DELTA_OPS])
            touch_marks = ",".join("?" for _ in keys)
            sql = f"""
                SELECT kind, board_key, board_seq, op, owner, touch FROM (
                    SELECT 'head' AS kind, board_key,
                           next_seq AS board_seq,
                           '' AS op, '' AS owner, '' AS touch
                    FROM board_counters
                    WHERE run_key = ? AND board_key IN ({head_marks})
                    UNION ALL
                    SELECT 'op', board_key, board_seq, op, owner, ''
                    FROM board_ops
                    WHERE run_key = ? AND ({' OR '.join(op_clauses)})
                    UNION ALL
                    SELECT 'touch', board_key, 0, '', '', MAX(created_at)
                    FROM board_ops
                    WHERE run_key = ? AND board_key IN ({touch_marks})
                    GROUP BY board_key
                ) board_delta
                ORDER BY board_key ASC, kind ASC, board_seq ASC
            """
            params: tuple[Any, ...] = (
                run,
                *keys,
                *op_params,
                run,
                *keys,
            )
            cursor = exec_(sql, params)
            out: dict[str, dict[str, Any]] = {
                key: {
                    "board_key": key,
                    "board_seq": 0,
                    "since": cleaned[key],
                    "ops": [],
                    "snapshot": False,
                    "last_at": "",
                }
                for key in keys
            }
            for row in cursor.fetchall():
                item = _row_dict(row)
                key = str(item.get("board_key") or "")
                slot = out.get(key)
                if slot is None:
                    continue
                kind = str(item.get("kind") or "")
                if kind == "head":
                    slot["board_seq"] = int(item.get("board_seq") or 0)
                elif kind == "touch":
                    slot["last_at"] = str(item.get("touch") or "")
                elif kind == "op":
                    op = _public_op(item)
                    if op is not None:
                        slot["ops"].append(op)
            for key, slot in out.items():
                gap = int(slot["board_seq"]) - int(slot["since"])
                if int(slot["since"]) > int(slot["board_seq"]) or gap > MAX_DELTA_OPS:
                    slot["ops"] = []
                    slot["snapshot"] = True
            return out

        return self._read(work)

    def count_run_ops(self, run_key: str) -> int:
        """Count ``board_ops`` rows stored for one run key.

        Args:
            run_key: Key minted when this live run started.

        Returns:
            Row count. ``0`` when the key is empty or the run has no ink.
        """
        token = str(run_key or "").strip()
        if not token:
            return 0

        def work(exec_: Exec) -> int:
            """Count rows for this run."""
            cursor = exec_(
                "SELECT COUNT(*) AS n FROM board_ops WHERE run_key = ?",
                (_run_key(token),),
            )
            row = _row_dict(cursor.fetchone())
            return int(row.get("n") or 0)

        return int(self._read(work))

    def current_seq(self, run_key: str, board_key: str) -> int:
        """Return the latest sequence on one board, or 0.

        Args:
            run_key: Key minted when this live run started.
            board_key: One board.
        """
        key = normalize_board_key(board_key)

        def work(exec_: Exec) -> int:
            return self._current_seq(exec_, _run_key(run_key), key)

        return int(self._read(work))

    def keys_with_owner(
        self, run_key: str, keys: list[str], owner: str
    ) -> set[str]:
        """Board keys among ``keys`` that have at least one row for ``owner``.

        One query. Callers use it for the Teacher wrote chip so a
        since-seq delta cannot flicker the chip off.

        Args:
            run_key: Key minted when this live run started.
            keys: Candidate board keys. An empty list returns an empty set.
            owner: Stored ``board_ops.owner``, such as ``teacher``.

        Returns:
            Distinct board keys that have a matching row.
        """
        token = str(run_key or "").strip()
        who = str(owner or "").strip()
        cleaned = [normalize_board_key(key) for key in keys if str(key or "").strip()]
        if not token or not who or not cleaned:
            return set()

        def work(exec_: Exec) -> set[str]:
            """Select the distinct matching board keys."""
            marks = ",".join("?" for _ in cleaned)
            cursor = exec_(
                f"""
                SELECT DISTINCT board_key FROM board_ops
                WHERE run_key = ? AND owner = ? AND board_key IN ({marks})
                """,
                (_run_key(token), who, *cleaned),
            )
            found: set[str] = set()
            for row in cursor.fetchall():
                item = _row_dict(row)
                key = str(item.get("board_key") or "")
                if key:
                    found.add(key)
            return found

        return set(self._read(work))

    def head_seqs(
        self, run_key: str, keys: list[str] | tuple[str, ...]
    ) -> dict[str, int]:
        """Read the latest counter for each board. One query, no stroke fold.

        Args:
            run_key: Key minted when this live run started.
            keys: Board keys.

        Returns:
            Map from normalized board key to ``next_seq`` (0 when missing).
        """
        cleaned = [normalize_board_key(key) for key in keys if str(key or "").strip()]
        if not cleaned:
            return {}
        run = _run_key(run_key)

        def work(exec_: Exec) -> dict[str, int]:
            """Select counters for the requested boards."""
            marks = ",".join("?" for _ in cleaned)
            cursor = exec_(
                f"""
                SELECT board_key, next_seq FROM board_counters
                WHERE run_key = ? AND board_key IN ({marks})
                """,
                (run, *cleaned),
            )
            found: dict[str, int] = {}
            for row in cursor.fetchall():
                item = _row_dict(row)
                key = str(item.get("board_key") or "")
                if key:
                    found[key] = int(item.get("next_seq") or 0)
            return {key: found.get(key, 0) for key in cleaned}

        return self._read(work)

    def load_keys(
        self, run_key: str, keys: list[str] | None
    ) -> list[dict[str, Any]]:
        """Load stored rows for a session, optionally limited to board keys.

        Args:
            run_key: Key minted when this live run started.
            keys: Board keys. ``None`` loads every board in the session.
                An empty list loads nothing.

        Returns:
            Rows ordered by board key then sequence.
        """
        query = self._keys_query(run_key, keys)
        if query is None:
            return []
        return self._read(query)

    def load_keys_held(
        self, run_key: str, keys: list[str] | None
    ) -> list[dict[str, Any]]:
        """Load rows while the caller already holds the write lock.

        Submit holds the school lock for the snapshot and the copy write.
        Sqlite ``load_keys`` would take that lock again and deadlock.
        Postgres ``_read`` does not take ``write_lock``, so this read
        stays inside the lock Submit and the ink writers share.

        Args:
            run_key: Key minted when this live run started.
            keys: Board keys. ``None`` loads every board in the session.
                An empty list loads nothing.

        Returns:
            Rows ordered by board key then sequence.
        """
        query = self._keys_query(run_key, keys)
        if query is None:
            return []
        return self._read_unlocked(query)

    def _keys_query(
        self, run_key: str, keys: list[str] | None
    ) -> Callable[[Exec], list[dict[str, Any]]] | None:
        """Build the SELECT used by ``load_keys``.

        Args:
            run_key: Key minted when this live run started.
            keys: Board keys. ``None`` loads every board. An empty list
                loads nothing.

        Returns:
            A statement callable, or ``None`` when there is nothing to read.
        """
        if keys is not None and not keys:
            return None
        cleaned = [normalize_board_key(key) for key in keys] if keys is not None else None

        def work(exec_: Exec) -> list[dict[str, Any]]:
            """Read the requested board rows.

            Args:
                exec_: Statement runner for the open connection.
            """
            if cleaned is None:
                cursor = exec_(
                    """
                    SELECT board_key, board_seq, op, owner, created_at, stroke_id
                    FROM board_ops
                    WHERE run_key = ?
                    ORDER BY board_key ASC, board_seq ASC
                    """,
                    (_run_key(run_key),),
                )
            else:
                marks = ",".join("?" for _ in cleaned)
                cursor = exec_(
                    f"""
                    SELECT board_key, board_seq, op, owner, created_at, stroke_id
                    FROM board_ops
                    WHERE run_key = ? AND board_key IN ({marks})
                    ORDER BY board_key ASC, board_seq ASC
                    """,
                    (_run_key(run_key), *cleaned),
                )
            return [_row_dict(row) for row in cursor.fetchall()]

        return work

    def _read_unlocked(self, work: Callable[[Exec], Any]) -> Any:
        """Run a read without taking the write lock again.

        Postgres does not lock inside ``_read``. Sqlite overrides this
        so a caller that already holds ``self.lock`` does not deadlock.

        Args:
            work: Statement body.
        """
        return self._read(work)

    def purge_board_key(self, run_key: str, board_key: str) -> None:
        """Delete ops and the seq counter for one board within a live run.

        Args:
            run_key: Key minted when this live run started.
            board_key: ``team:<id>``, ``solo:<owner>``, etc.
        """
        sid = _run_key(run_key)
        key = str(board_key or "").strip()

        def work(exec_: Exec) -> None:
            exec_(
                "DELETE FROM board_ops WHERE run_key = ? AND board_key = ?",
                (sid, key),
            )
            exec_(
                "DELETE FROM board_counters WHERE run_key = ? AND board_key = ?",
                (sid, key),
            )

        self._transaction(work)


    def drop_removed_board_keys(self) -> None:
        """Delete ops left by the removed per-student whiteboard, once.

        ``student:`` and ``fb:`` keys belonged to the duplicate board.
        Team, solo, shared, and teacher boards stay. The patterns are
        bound values. A literal percent sign in the SQL is a Postgres
        placeholder and crashes boot. ``board_flags`` is created with
        the other board tables. The first run records that this delete
        has run. Later boots see that row and do not scan again.
        """
        if self._removed_board_keys_dropped():
            return

        def work(exec_: Exec) -> None:
            for table in ("board_ops", "board_counters", "board_batches"):
                exec_(
                    f"DELETE FROM {table} WHERE board_key LIKE ? "
                    "OR board_key LIKE ?",
                    ("student:%", "fb:%"),
                )
            exec_(
                "INSERT INTO board_flags (name, value) VALUES (?, ?) "
                "ON CONFLICT(name) DO UPDATE SET value = excluded.value",
                ("mck272_removed_keys", "1"),
            )

        self._transaction(work)

    def _removed_board_keys_dropped(self) -> bool:
        """True after this store has already deleted ``student:`` and ``fb:`` keys."""

        def read(exec_: Exec) -> bool:
            row = exec_(
                "SELECT value FROM board_flags WHERE name = ?",
                ("mck272_removed_keys",),
            ).fetchone()
            if row is None:
                return False
            value = row["value"] if hasattr(row, "keys") else row[0]
            return str(value) == "1"

        return bool(self._read(read))

    def count_generation_ops(self, run_key: str) -> int:
        """Count Fresh-board ink stored beside one run key.

        Fresh board keeps earlier ink under ``run_key~g<n>``. The pattern
        is a bound value so this count works on sqlite and Postgres.

        Args:
            run_key: Base run key, without a generation suffix.

        Returns:
            Rows whose ``run_key`` matches that key plus ``~g``.
        """
        token = str(run_key or "").strip()
        if not token:
            return 0

        def work(exec_: Exec) -> int:
            """Count generation rows for this base key."""
            cursor = exec_(
                "SELECT COUNT(*) AS n FROM board_ops WHERE run_key LIKE ?",
                (token + "~g%",),
            )
            row = _row_dict(cursor.fetchone())
            return int(row.get("n") or 0)

        return int(self._read(work))

    def count_pattern_ops(self, like_pattern: str) -> int:
        """Count ``board_ops`` rows whose run key matches a bound LIKE.

        Args:
            like_pattern: Bound pattern such as ``<base>~q%``.

        Returns:
            Row count. ``0`` when the pattern is empty.
        """
        token = str(like_pattern or "").strip()
        if not token:
            return 0

        def work(exec_: Exec) -> int:
            """Count matching op rows."""
            cursor = exec_(
                "SELECT COUNT(*) AS n FROM board_ops WHERE run_key LIKE ?",
                (token,),
            )
            row = _row_dict(cursor.fetchone())
            return int(row.get("n") or 0)

        return int(self._read(work))

    def count_pattern_sessions(self, like_pattern: str) -> int:
        """Count ``board_sessions`` rows whose run key matches a bound LIKE.

        Args:
            like_pattern: Bound pattern such as ``<base>~q%``.
        """
        token = str(like_pattern or "").strip()
        if not token:
            return 0

        def work(exec_: Exec) -> int:
            """Count matching session rows."""
            cursor = exec_(
                "SELECT COUNT(*) AS n FROM board_sessions WHERE run_key LIKE ?",
                (token,),
            )
            row = _row_dict(cursor.fetchone())
            return int(row.get("n") or 0)

        return int(self._read(work))

    def list_run_keys(self, like_pattern: str) -> list[str]:
        """Distinct run keys in ops, counters, or batches for a bound LIKE.

        Args:
            like_pattern: Bound pattern such as ``<base>~q%``.

        Returns:
            Keys in alphabetical order.
        """
        token = str(like_pattern or "").strip()
        if not token:
            return []

        def work(exec_: Exec) -> list[str]:
            """Collect keys from the three ink tables."""
            found: set[str] = set()
            for table in ("board_ops", "board_counters", "board_batches"):
                cursor = exec_(
                    f"SELECT DISTINCT run_key FROM {table} WHERE run_key LIKE ?",
                    (token,),
                )
                for row in cursor.fetchall():
                    item = _row_dict(row)
                    key = str(item.get("run_key") or "")
                    if key:
                        found.add(key)
            return sorted(found)

        return list(self._read(work))

    def purge_exact_question(self, run_key: str) -> None:
        """Delete one question board's ink without opening a session row.

        ``purge`` would insert a closed ``board_sessions`` row for this
        key. Question boards must not have one.

        Args:
            run_key: ``<base>~q<prompt id>``.
        """
        sid = _run_key(run_key)

        def work(exec_: Exec) -> None:
            """Delete ink and any session row for this exact key."""
            exec_("DELETE FROM board_ops WHERE run_key = ?", (sid,))
            exec_("DELETE FROM board_counters WHERE run_key = ?", (sid,))
            exec_("DELETE FROM board_batches WHERE run_key = ?", (sid,))
            exec_("DELETE FROM board_sessions WHERE run_key = ?", (sid,))

        self._transaction(work)

    def purge_prefix(self, base: str) -> None:
        """Close ``base`` and delete every ``<base>~q`` question board.

        Catch-up passes ``<link run key>~cu``, which closes that lock and
        deletes ``<link>~cu~q`` ink. No ``~q`` session row is created.

        Args:
            base: Session run key, or a catch-up lock key ending in ``~cu``.
        """
        sid = _run_key(base)
        pattern = sid + "~q%"

        def work(exec_: Exec) -> None:
            """Close the lock row and delete question-board ink."""
            exec_(
                """
                INSERT INTO board_sessions (run_key, closed)
                VALUES (?, 1)
                ON CONFLICT (run_key) DO UPDATE SET closed = 1
                """,
                (sid,),
            )
            exec_("DELETE FROM board_ops WHERE run_key LIKE ?", (pattern,))
            exec_("DELETE FROM board_counters WHERE run_key LIKE ?", (pattern,))
            exec_("DELETE FROM board_batches WHERE run_key LIKE ?", (pattern,))
            exec_("DELETE FROM board_sessions WHERE run_key LIKE ?", (pattern,))

        self._transaction(work)

    def delete_session_row(self, run_key: str) -> None:
        """Remove one board-session lock row.

        Args:
            run_key: Exact lock key, such as ``<link run key>~cu``.
        """
        sid = _run_key(run_key)

        def work(exec_: Exec) -> None:
            """Delete the lock row."""
            exec_("DELETE FROM board_sessions WHERE run_key = ?", (sid,))

        self._transaction(work)

    def set_session_closed(self, run_key: str, closed: bool) -> None:
        """Mark one board-session lock open or closed.

        Args:
            run_key: Lock key, such as ``<link run key>~cu``.
            closed: True to refuse writes.
        """
        sid = _run_key(run_key)
        flag = 1 if closed else 0

        def work(exec_: Exec) -> None:
            """Upsert the lock flag."""
            exec_(
                """
                INSERT INTO board_sessions (run_key, closed)
                VALUES (?, ?)
                ON CONFLICT (run_key) DO UPDATE SET closed = excluded.closed
                """,
                (sid, flag),
            )

        self._transaction(work)

    def purge(self, run_key: str) -> None:
        """Close the session and delete its ops, counters, and batches.

        The closed flag and the deletes share one transaction and the
        same ``board_sessions`` row a writer locks before inserting. A
        write that races this purge either commits before the delete or
        sees the session closed and inserts nothing, so sequence 1 cannot
        be reused against an orphan row.

        Args:
            run_key: Key minted when this live run started.
        """
        sid = _run_key(run_key)

        def work(exec_: Exec) -> None:
            exec_(
                """
                INSERT INTO board_sessions (run_key, closed)
                VALUES (?, 1)
                ON CONFLICT (run_key) DO UPDATE SET closed = 1
                """,
                (sid,),
            )
            exec_("DELETE FROM board_ops WHERE run_key = ?", (sid,))
            exec_("DELETE FROM board_counters WHERE run_key = ?", (sid,))
            exec_("DELETE FROM board_batches WHERE run_key = ?", (sid,))

        self._transaction(work)

    def forget_closed_runs(self) -> None:
        """Delete close-flag rows left behind by ended runs.

        The flag stays through the purge transaction so a writer racing
        End still sees the run closed. The next live run drops those rows.
        A stale write is rejected because its run key does not match, not
        because one of these rows is still present.

        """
        def work(exec_: Exec) -> None:
            """Remove every closed-run marker."""
            exec_("DELETE FROM board_sessions WHERE closed = 1")

        self._transaction(work)

    def _run(
        self,
        work: Callable[[Exec], dict[str, Any]],
        run_key: str,
        board_key: str,
        owner: str,
        client_batch_id: str | None,
    ) -> dict[str, Any]:
        """Run one append, returning the original batch when the id collides.

        Args:
            work: Transaction body.
            run_key: Key minted when this live run started.
            board_key: Board key.
            owner: Writer.
            client_batch_id: Retry token, or ``None``.

        Returns:
            The append result. ``duplicate`` is true when the batch id
            was already stored.
        """
        try:
            result = self._transaction(work)
        except Exception as exc:
            if not _is_integrity(exc) or not client_batch_id:
                raise
            existing = self._read_batch(_run_key(run_key), board_key, owner, client_batch_id)
            if existing is None:
                raise
            existing["duplicate"] = True
            return existing
        self._notify_committed(run_key, board_key, result)
        return result

    def _notify_committed(
        self,
        run_key: str,
        board_key: str,
        result: dict[str, Any],
    ) -> None:
        """Tap listeners after new ops commit. Duplicates and empty batches do not.

        Args:
            run_key: Key minted when this live run started.
            board_key: Board the batch was aimed at.
            result: Append result. ``duplicate`` and empty ``ops`` are quiet.
        """
        if not isinstance(result, dict) or result.get("duplicate") or not result.get("ops"):
            return
        callback = self.on_committed
        if callback is None:
            return
        try:
            callback(str(run_key), str(result.get("board_key") or board_key))
        except Exception:
            logger.warning("board ink tap failed", exc_info=True)

    def _read_batch(
        self,
        run_key: str,
        board_key: str,
        owner: str,
        client_batch_id: str,
    ) -> dict[str, Any] | None:
        """Return the ops already stored for one client batch.

        Args:
            run_key: Key minted when this live run started.
            board_key: Board key.
            owner: Writer.
            client_batch_id: Retry token.

        Returns:
            The original append result, or ``None`` when the id is new.
        """

        def work(exec_: Exec) -> dict[str, Any] | None:
            return self._batch_result(exec_, run_key, board_key, owner, client_batch_id)

        return self._read(work)

    def _ink_ops(
        self,
        exec_: Exec,
        run_key: str,
        board_key: str,
        *,
        owner: str,
        name: str,
        color: str,
        team_id: int | None,
        stroke_id: str,
        points: Any,
        point: Any,
        ended: bool,
        batched: bool,
        x: Any,
        y: Any,
    ) -> list[dict[str, Any]]:
        """Build stroke ops for one presence body without inserting them.

        Args:
            exec_: Transaction statement runner.
            run_key: Key minted when this live run started.
            board_key: Destination board.
            owner: Writer.
            name: Cursor label.
            color: Stroke colour.
            team_id: Team id stamped on the op.
            stroke_id: Stroke id. Blank yields no stroke op.
            points: Batch of samples, or ``None``.
            point: Legacy single sample.
            ended: Pointer lift.
            batched: True when ``points`` was a list.
            x: Cursor x.
            y: Cursor y.

        Returns:
            Zero, one, or two ops (stroke body, then optional ``stroke_end``).
        """
        incoming = _batch_points(points) if batched and isinstance(points, list) else []
        if not incoming and not batched:
            one = _clean_point(point)
            if one is not None:
                incoming = [one]
        legacy_end = bool(ended) and not batched
        cursor = _clean_point([x, y])
        if cursor is None and incoming:
            cursor = incoming[-1]
        base: dict[str, Any] = {
            "owner": owner,
            "name": name,
            "color": color,
            "team_id": team_id,
        }
        if cursor is not None:
            base["x"] = cursor[0]
            base["y"] = cursor[1]
        if not stroke_id:
            return []
        state = _stroke_state(exec_, _run_key(run_key), board_key, stroke_id)
        if legacy_end or not incoming:
            if state is not None and state.get("alive") and ended:
                return [{**base, "type": "stroke_end", "id": stroke_id}]
            return []
        if state is not None and state.get("alive") and state.get("owner") not in ("", owner):
            raise BoardOpRejected("only the owner can extend a stroke")
        alive = state is not None and bool(state.get("alive"))
        room = MAX_POINTS - (int(state["npoints"]) if alive and state is not None else 0)
        last = state.get("last") if alive and state is not None else None
        kept: list[list[float]] = []
        for sample in incoming:
            if len(kept) >= max(0, room):
                break
            if last == sample:
                continue
            kept.append(sample)
            last = sample
        ops: list[dict[str, Any]] = []
        if not alive:
            if not kept:
                return []
            ops.append({**base, "type": "stroke_add", "id": stroke_id, "points": kept})
        elif kept:
            ops.append({**base, "type": "pts_append", "id": stroke_id, "points": kept})
        if ended and (ops or alive):
            ops.append({**base, "type": "stroke_end", "id": stroke_id})
        return ops

    def _prepare_client_ops(
        self,
        exec_: Exec,
        run_key: str,
        board_key: str,
        owner: str,
        ops: list[dict[str, Any]],
        class_id: int | None = None,
    ) -> list[dict[str, Any]]:
        """Check ownership and copy client ops onto this writer.

        Args:
            exec_: Transaction statement runner.
            run_key: Key minted when this live run started.
            board_key: Destination board.
            owner: Authenticated writer.
            ops: Posted op objects.
            class_id: School class for image allowlisting, or None to drop
                every board-image op. Never read from ``exec_``.

        Returns:
            Ops safe to insert. Foreign text edits are dropped.

        Raises:
            BoardOpRejected: A remove or append targets someone else's stroke.
        """
        try:
            from board_student_images import sanitize_board_image_ops
        except ImportError:
            from lms.board_student_images import sanitize_board_image_ops
        if class_id is None:
            ops = [
                op
                for op in ops
                if not (
                    isinstance(op, dict)
                    and str(op.get("type") or "").strip()
                    in {"board_image_set", "board_image_remove"}
                )
            ]
        else:
            ops = sanitize_board_image_ops(
                list(ops), int(class_id), str(run_key), str(board_key), owner=str(owner or "")
            )
        prepared: list[dict[str, Any]] = []
        for raw in ops:
            if not isinstance(raw, dict):
                continue
            kind = str(raw.get("type") or "").strip()
            if kind not in _OP_TYPES:
                continue
            if kind == "board_image_set":
                url = str(raw.get("url") or "").strip()
                if not url:
                    continue
                image_id = str(raw.get("id") or "board-image").strip()[:80] or "board-image"
                image_op = {
                    "type": "board_image_set",
                    "id": image_id,
                    "owner": owner,
                    "url": url,
                    "x": raw.get("x"),
                    "y": raw.get("y"),
                    "w": raw.get("w"),
                    "h": raw.get("h"),
                }
                prepared.append(image_op)
                continue
            if kind == "board_image_remove":
                image_id = str(raw.get("id") or "board-image").strip()[:80] or "board-image"
                prepared.append(
                    {"type": "board_image_remove", "id": image_id, "owner": owner}
                )
                continue
            sid = str(raw.get("id") or raw.get("stroke_id") or "").strip()[:80]
            if not sid:
                continue
            if kind == "stroke_remove":
                state = _stroke_state(exec_, run_key, board_key, sid)
                if state is None:
                    raise BoardOpRejected("stroke is not on this board")
                if str(state.get("owner") or "") != owner:
                    raise BoardOpRejected("only the owner can remove a stroke")
                if not state.get("alive"):
                    continue
                prepared.append({"type": "stroke_remove", "id": sid, "owner": owner})
                continue
            if kind == "feedback_release":
                if owner != "teacher":
                    continue
                prepared.append(
                    {"type": "feedback_release", "id": sid, "owner": owner}
                )
                continue
            layer = "feedback" if owner == "teacher" and str(raw.get("layer") or "") == "feedback" else ""
            if kind == "board_wipe":
                prepared.append({"type": "board_wipe", "id": sid, "owner": owner})
                continue
            if kind == "board_unwipe":
                wipe_id = str(raw.get("wipe_id") or "").strip()[:80]
                if not wipe_id:
                    raise BoardOpRejected("wipe undo needs a wipe id")
                _assert_unwipe_allowed(exec_, run_key, board_key, owner, wipe_id)
                prepared.append(
                    {
                        "type": "board_unwipe",
                        "id": sid,
                        "owner": owner,
                        "wipe_id": wipe_id,
                    }
                )
                continue
            if kind == "text_upsert":
                current = _text_owner(exec_, run_key, board_key, sid)
                if current is not None and current != owner:
                    continue
                text_op = {
                    "type": "text_upsert",
                    "id": sid,
                    "owner": owner,
                    "name": str(raw.get("name") or owner),
                    "text": str(raw.get("text") or ""),
                    "x": raw.get("x"),
                    "y": raw.get("y"),
                    "color": str(raw.get("color") or "") or cursor_color_for(owner),
                    "team_id": raw.get("team_id"),
                }
                _finalize_text_upsert_fields(text_op, runs_source=raw)
                if layer:
                    text_op["layer"] = layer
                prepared.append(text_op)
                continue
            if kind == "equation_upsert":
                current = _equation_owner(exec_, run_key, board_key, sid)
                if current is not None and current != owner:
                    continue
                eq_op = {
                    "type": "equation_upsert",
                    "id": sid,
                    "owner": owner,
                    "name": str(raw.get("name") or owner),
                    "latex": str(raw.get("latex") or ""),
                    "x": raw.get("x"),
                    "y": raw.get("y"),
                    "color": str(raw.get("color") or "") or cursor_color_for(owner),
                    "team_id": raw.get("team_id"),
                }
                if layer:
                    eq_op["layer"] = layer
                prepared.append(eq_op)
                continue
            state = _stroke_state(exec_, run_key, board_key, sid)
            if state is not None and state.get("alive") and str(state.get("owner") or "") != owner:
                raise BoardOpRejected("only the owner can extend a stroke")
            points = raw.get("points") if isinstance(raw.get("points"), list) else []
            stroke_op = {
                "type": kind,
                "id": sid,
                "owner": owner,
                "name": str(raw.get("name") or owner),
                "color": str(raw.get("color") or "") or cursor_color_for(owner),
                "team_id": raw.get("team_id"),
                "points": _batch_points(points),
                "x": raw.get("x"),
                "y": raw.get("y"),
            }
            if layer:
                stroke_op["layer"] = layer
            prepared.append(stroke_op)
        return prepared

    def _session_closed(self, exec_: Exec, run_key: str) -> bool:
        """Lock this session's board row and report whether writes are closed.

        The upsert sets ``closed`` to its current value so the row stays
        locked until the surrounding transaction ends. A purge that wants
        the same row waits. This write then either commits its ops or sees
        ``closed`` and inserts nothing.

        Args:
            exec_: Statement runner for the open transaction.
            run_key: Key minted when this live run started.

        Returns:
            True when new ops must be rejected.
        """
        cursor = exec_(
            """
            INSERT INTO board_sessions (run_key, closed)
            VALUES (?, 0)
            ON CONFLICT (run_key) DO UPDATE
                SET closed = board_sessions.closed
            RETURNING closed
            """,
            (_run_key(run_key),),
        )
        row = _row_dict(cursor.fetchone())
        return bool(int(row.get("closed") or 0))

    def _insert_ops(
        self,
        exec_: Exec,
        run_key: str,
        board_key: str,
        owner: str,
        ops: list[dict[str, Any]],
        client_batch_id: str | None,
    ) -> dict[str, Any]:
        """Allocate sequence numbers and insert ops in the open transaction.

        Args:
            exec_: Transaction statement runner.
            run_key: Key minted when this live run started.
            board_key: Destination board.
            owner: Writer stored on each row.
            ops: Prepared op objects. Empty leaves the sequence unchanged.
            client_batch_id: Retry token.

        Returns:
            ``{board_key, board_seq, ops, duplicate}``.

        Raises:
            BoardSessionClosed: The session is ending or has ended.
        """
        from question_board import session_lock_key

        # Question boards lock the base session. Catch-up locks ``~cu``.
        # Neither form inserts its own ``board_sessions`` row here.
        if self._session_closed(exec_, session_lock_key(run_key)):
            raise BoardSessionClosed("session has ended")
        batch = str(client_batch_id or "").strip()[:80]
        if batch:
            existing = self._batch_result(exec_, run_key, board_key, owner, batch)
            if existing is not None:
                existing["duplicate"] = True
                return existing
        self._refuse_submitted_student(exec_, run_key, board_key, owner)
        current = self._current_seq(exec_, run_key, board_key)
        if not ops:
            return {
                "board_key": board_key,
                "board_seq": current,
                "ops": [],
                "duplicate": False,
            }
        count = len(ops)
        exec_(
            """
            INSERT INTO board_counters (run_key, board_key, next_seq)
            VALUES (?, ?, 0)
            ON CONFLICT (run_key, board_key) DO NOTHING
            """,
            (run_key, board_key),
        )
        cursor = exec_(
            """
            UPDATE board_counters
            SET next_seq = next_seq + ?
            WHERE run_key = ? AND board_key = ?
            RETURNING next_seq
            """,
            (count, run_key, board_key),
        )
        updated = _row_dict(cursor.fetchone())
        high = int(updated.get("next_seq") or 0)
        if high <= 0:
            raise RuntimeError("board sequence was not allocated")
        first = high - count + 1
        stamp = _now()
        stored: list[dict[str, Any]] = []
        for offset, op in enumerate(ops):
            seq = first + offset
            sid = str(op.get("id") or "")[:80] or None
            payload = dict(op)
            payload["owner"] = owner
            exec_(
                """
                INSERT INTO board_ops (
                    run_key, board_key, board_seq, op, owner,
                    created_at, client_batch_id, stroke_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_key,
                    board_key,
                    seq,
                    json.dumps(payload, separators=(",", ":")),
                    owner,
                    stamp,
                    batch or None,
                    sid,
                ),
            )
            row = {
                "board_key": board_key,
                "board_seq": seq,
                "op": payload,
                "owner": owner,
            }
            public = _public_op(row)
            if public is not None:
                stored.append(public)
        if batch:
            exec_(
                """
                INSERT INTO board_batches (
                    run_key, board_key, owner, client_batch_id, first_seq, last_seq
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (run_key, board_key, owner, batch, first, high),
            )
        return {
            "board_key": board_key,
            "board_seq": high,
            "ops": stored,
            "duplicate": False,
        }

    def _batch_result(
        self,
        exec_: Exec,
        run_key: str,
        board_key: str,
        owner: str,
        client_batch_id: str,
    ) -> dict[str, Any] | None:
        """Load a previously stored batch, or ``None``.

        Args:
            exec_: Statement runner.
            run_key: Key minted when this live run started.
            board_key: Board key.
            owner: Writer.
            client_batch_id: Retry token.
        """
        cursor = exec_(
            """
            SELECT first_seq, last_seq FROM board_batches
            WHERE run_key = ? AND board_key = ? AND owner = ? AND client_batch_id = ?
            """,
            (run_key, board_key, owner, client_batch_id),
        )
        found = _row_dict(cursor.fetchone())
        if not found:
            return None
        first = int(found["first_seq"])
        last = int(found["last_seq"])
        ops_cur = exec_(
            """
            SELECT board_key, board_seq, op, owner FROM board_ops
            WHERE run_key = ? AND board_key = ? AND board_seq >= ? AND board_seq <= ?
            ORDER BY board_seq ASC
            """,
            (run_key, board_key, first, last),
        )
        ops = [op for op in (_public_op(_row_dict(row)) for row in ops_cur.fetchall()) if op]
        return {
            "board_key": board_key,
            "board_seq": last,
            "ops": ops,
            "duplicate": True,
        }

    def _current_seq(self, exec_: Exec, run_key: str, board_key: str) -> int:
        """Read the counter for one board.

        Args:
            exec_: Statement runner.
            run_key: Key minted when this live run started.
            board_key: Board key.
        """
        cursor = exec_(
            """
            SELECT next_seq FROM board_counters
            WHERE run_key = ? AND board_key = ?
            """,
            (run_key, board_key),
        )
        row = _row_dict(cursor.fetchone())
        if not row:
            return 0
        return int(row.get("next_seq") or 0)

    def _refuse_submitted_student(
        self,
        exec_: Exec,
        run_key: str,
        board_key: str,
        owner: str,
    ) -> None:
        """Reject student ink on a submitted question board.

        The check uses ``exec_`` so it joins the insert transaction. A
        teacher write, including Clear, is allowed. Deck and catch-up
        run keys are not question copies.

        Args:
            exec_: Open transaction statement runner.
            run_key: Run key the ops will be stored under.
            board_key: Board the ops will land on.
            owner: Writer. ``teacher`` is never refused.

        Raises:
            BoardSessionClosed: The question copy is already submitted.
                ``submitted`` is true.
        """
        from question_board import LOCKED_LINE, refuse_submitted_student_ink

        refuse_submitted_student_ink(
            exec_, run_key, board_key, owner, message=LOCKED_LINE
        )

    def _transaction(self, work: Callable[[Exec], Any]) -> Any:
        """Run ``work`` inside one write transaction.

        Args:
            work: Receives a statement runner and returns the call result.
        """
        raise NotImplementedError

    def _read(self, work: Callable[[Exec], Any]) -> Any:
        """Run ``work`` on a connection that only reads.

        Args:
            work: Receives a statement runner.
        """
        raise NotImplementedError


def _is_integrity(exc: BaseException) -> bool:
    """True when an insert lost a uniqueness race.

    Args:
        exc: Exception from a write transaction.
    """
    if isinstance(exc, (BoardOpRejected, BoardSessionClosed)):
        return False
    if isinstance(exc, sqlite3.IntegrityError):
        return True
    return type(exc).__name__ in {"UniqueViolation", "IntegrityError"}


class SqliteBoardOps(_BoardStore):
    """Board ops on the catalogue sqlite connection, or a private one.

    Writes use ``BEGIN IMMEDIATE`` so concurrent connections take sequence
    numbers in order. The optional lock serializes threads that share one
    connection.
    """

    def __init__(self, conn: sqlite3.Connection, lock: threading.Lock | None = None) -> None:
        """Bind one sqlite connection.

        Args:
            conn: Connection with a row factory. The caller owns its lifetime.
            lock: Mutex for a shared connection. Private connections can
                pass their own lock.
        """
        self.conn = conn
        self.lock = lock or threading.Lock()

    def ensure_schema(self) -> None:
        """Create the sqlite board tables if they are not there yet.

        A table still keyed by the reusable session id is dropped first.
        Board rows are ephemeral, so the rebuild does not keep them.
        Running this twice leaves the run-key schema in place.
        """
        with self.lock:
            cols = [
                str(row[1])
                for row in self.conn.execute("PRAGMA table_info(board_ops)")
            ]
            if cols and "run_key" not in cols:
                self.conn.executescript(
                    """
                    DROP TABLE IF EXISTS board_ops;
                    DROP TABLE IF EXISTS board_counters;
                    DROP TABLE IF EXISTS board_batches;
                    DROP TABLE IF EXISTS board_sessions;
                    """
                )
            self.conn.executescript(_SQLITE_DDL)
            self.conn.commit()

    def _transaction(self, work: Callable[[Exec], Any]) -> Any:
        """Run ``work`` under ``BEGIN IMMEDIATE``.

        Args:
            work: Statement body.
        """
        with self.lock:
            self._begin()
            try:
                result = work(self._exec)
                self._end(commit=True)
                return result
            except Exception:
                self._end(commit=False)
                raise

    def _read(self, work: Callable[[Exec], Any]) -> Any:
        """Run a read on the sqlite connection.

        Args:
            work: Statement body.
        """
        with self.lock:
            return work(self._exec)

    def _read_unlocked(self, work: Callable[[Exec], Any]) -> Any:
        """Run a read without taking ``self.lock``.

        Submit already holds that lock. Taking it again deadlocks.

        Args:
            work: Statement body.
        """
        return work(self._exec)

    def _begin(self) -> None:
        """Start a reserved write transaction, closing one already open.

        The school connection runs in autocommit mode. ``Connection.commit``
        does not finish an explicit ``BEGIN`` there, so a later write would
        raise ``cannot start a transaction within a transaction``. SQL
        ``COMMIT`` closes that transaction.
        """
        if self.conn.in_transaction:
            self.conn.execute("COMMIT")
        self.conn.execute("BEGIN IMMEDIATE")

    def _end(self, *, commit: bool) -> None:
        """Finish the write transaction with SQL, not ``Connection.commit``.

        Args:
            commit: True keeps the rows. False rolls them back.
        """
        if not self.conn.in_transaction:
            return
        self.conn.execute("COMMIT" if commit else "ROLLBACK")

    def _exec(self, sql: str, params: tuple[Any, ...] = ()) -> sqlite3.Cursor:
        """Run one sqlite statement.

        Args:
            sql: SQL with ``?`` placeholders.
            params: Bind values.
        """
        return self.conn.execute(sql, params)


class PostgresBoardOps(_BoardStore):
    """Board ops on the live-presence Postgres pool.

    Sequence allocation and inserts share one transaction. DDL takes
    ``pg_advisory_xact_lock`` so concurrent workers do not collide on
    ``pg_type``. Running setup twice changes nothing.
    """

    def __init__(self, presence: Any) -> None:
        """Bind the presence store whose pool this board log borrows.

        Args:
            presence: ``LivePresenceStore``. Connections stay autocommit
                outside an explicit transaction.
        """
        self.presence = presence
        self._pg_write_lock = threading.RLock()
        self._guard_local = threading.local()

    def ensure_schema(self) -> None:
        """Create board tables under the same transaction advisory lock as presence.

        A legacy table keyed by the reusable session id is dropped in that
        same locked transaction, then created again with ``run_key``. A
        second call does not change an existing run-key schema.
        """
        from live_presence import ddl_race

        try:
            from sentry_db_trace import traced_pg_execute
        except ImportError:
            from lms.sentry_db_trace import traced_pg_execute

        board_exec = traced_pg_execute
        statements = [part.strip() for part in _POSTGRES_DDL.split(";") if part.strip()]
        with self.presence._conn(bypass_breaker=True) as wrapped:
            raw = wrapped.connection
            with raw.transaction():
                board_exec("db.pg.board", raw, "SELECT pg_advisory_xact_lock(%s)", (_BOARD_DDL_LOCK,))
                found = board_exec(
                    "db.pg.board",
                    raw,
                    """
                    SELECT column_name
                    FROM information_schema.columns
                    WHERE table_schema = current_schema()
                      AND table_name = 'board_ops'
                    """,
                ).fetchall()
                names = set()
                for row in found:
                    if isinstance(row, dict):
                        names.add(str(row.get("column_name") or ""))
                    else:
                        names.add(str(row[0]))
                if names and "run_key" not in names:
                    for table in (
                        "board_ops",
                        "board_counters",
                        "board_batches",
                        "board_sessions",
                    ):
                        board_exec("db.pg.board", raw, f"DROP TABLE IF EXISTS {table}")
                for statement in statements:
                    sql = statement.strip().rstrip(";")
                    if not sql:
                        continue
                    board_exec("db.pg.board", raw, "SAVEPOINT ddl_step")
                    try:
                        board_exec("db.pg.board", raw, sql)
                    except Exception as exc:
                        board_exec("db.pg.board", raw, "ROLLBACK TO SAVEPOINT ddl_step")
                        if not ddl_race(exc):
                            raise
                    else:
                        board_exec("db.pg.board", raw, "RELEASE SAVEPOINT ddl_step")

    def _refuse_submitted_student(
        self,
        exec_: Exec,
        run_key: str,
        board_key: str,
        owner: str,
    ) -> None:
        """Reject student ink using the school lookup, not this connection.

        Question copies live on the school database. This connection does
        not have that table, so a SQL check here would abort the Postgres
        transaction. ``write_lock`` is held around the whole transaction
        by ``_transaction``, the same lock Submit holds while it commits.

        Args:
            exec_: Unused Postgres statement runner.
            run_key: Run key the ops will be stored under.
            board_key: Board the ops will land on.
            owner: Writer. ``teacher`` is never refused.

        Raises:
            BoardSessionClosed: The question copy is already submitted.
        """
        _ = exec_
        lookup = getattr(self, "submitted_lookup", None)
        if lookup is None or not lookup(run_key, board_key, owner):
            return
        raise BoardSessionClosed("This board is submitted.", submitted=True)

    def _transaction(self, work: Callable[[Exec], Any]) -> Any:
        """Run ``work`` in one Postgres transaction on a pooled connection.

        MCK-652: never hold school._lock or SQLite BEGIN IMMEDIATE across a
        Postgres transaction. Ink writes serialize with Submit across gunicorn
        workers through the session advisory lock ``_BOARD_WRITE_LOCK`` (and
        in-process through ``_pg_write_lock``). ``submitted_lookup`` takes the
        school lock only for its local SQLite SELECT, after the advisory lock,
        the same order Submit uses.

        Args:
            work: Statement body.
        """

        def locked_body(wrapped: Any) -> Any:
            """Take the cross-worker board lock, then write."""
            raw = wrapped.connection
            execute = _pg_exec(raw)
            execute("SELECT pg_advisory_lock(?)", (_BOARD_WRITE_LOCK,))
            try:
                with raw.transaction():
                    return work(execute)
            finally:
                self._unlock_board_writes(raw)

        with self.presence._conn() as wrapped:
            with self._pg_write_lock:
                return locked_body(wrapped)

    def _unlock_board_writes(self, raw: Any) -> None:
        """Release the session advisory lock, closing the socket if that fails."""
        try:
            _pg_exec(raw)("SELECT pg_advisory_unlock(?)", (_BOARD_WRITE_LOCK,))
        except Exception:  # noqa: BLE001 - a closed socket releases its locks
            self.presence._close_quietly(raw)

    @contextlib.contextmanager
    def board_write_guard(self) -> Iterator[None]:
        """Hold the cross-worker board write lock for a Submit snapshot.

        Submit reads the board on this locked connection (see ``_read``) and
        keeps the lock until its SQLite copy commits, so no ink write from any
        worker lands between the snapshot and ``submitted_at``. Waiting for the
        lock or a pooled connection happens before SQLite is locked.
        """
        with self.presence._conn() as wrapped:
            with self._pg_write_lock:
                raw = wrapped.connection
                _pg_exec(raw)("SELECT pg_advisory_lock(?)", (_BOARD_WRITE_LOCK,))
                self._guard_local.conn = raw
                try:
                    yield
                finally:
                    self._guard_local.conn = None
                    self._unlock_board_writes(raw)

    def _read(self, work: Callable[[Exec], Any]) -> Any:
        """Run a read on a pooled autocommit connection.

        Inside ``board_write_guard`` on this thread, reuse its locked
        connection instead of checking out a second one.

        Args:
            work: Statement body.
        """
        held = getattr(self._guard_local, "conn", None)
        if held is not None:
            return work(_pg_exec(held))
        with self.presence._conn() as wrapped:
            return work(_pg_exec(wrapped.connection))


def _pg_exec(raw: Any) -> Exec:
    """Build a ``?``-placeholder runner for one psycopg connection.

    Args:
        raw: psycopg connection.
    """

    try:
        from sentry_db_trace import trace_pg_call
    except ImportError:
        from lms.sentry_db_trace import trace_pg_call

    def exec_(sql: str, params: tuple[Any, ...] = ()) -> Any:
        """Run one statement, translating sqlite placeholders.

        Args:
            sql: SQL with ``?`` placeholders.
            params: Bind values.
        """
        statement = sql.replace("?", "%s")

        try:
            from presence_diag import record_query
        except ImportError:
            from lms.presence_diag import record_query

        def run() -> Any:
            """Execute on the board Postgres connection."""
            t0 = time.perf_counter()
            try:
                return raw.execute(statement, params)
            finally:
                record_query((time.perf_counter() - t0) * 1000.0)

        return trace_pg_call("db.pg.board", "execute", run)

    return exec_
