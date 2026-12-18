"""Per-question whiteboard answers (MCK-31).

A poll can be answered by typing, by a board, or by both. Each published
question gets its own board run key so two questions in one class never
share ink. Submit stores one compact, name-free copy and points every
student row at it. Existing tables are not altered and old rows are not
rewritten. ``answer_with`` lives in the question JSON.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

COPY_CAP_BYTES = 65536
TEXT_CAP = 500
DRAFT_MIN_SECONDS = 2
SIZE_LINE = "Your board is too full to submit. Erase a little and try again."
DOWN_LINE = "That didn't go through. Your drawing is safe, so press Submit again."
CLOSED_LINE = "This question is closed."
EMPTY_LINE = "Add an answer before submitting."
GATE_LINE = "Everyone on the team adds something to the board before Submit."
LOCKED_LINE = "This board is submitted."
SUBMITTED_LINE = "Submitted ✓"
CATCHUP_SUBMITTED_LINE = SUBMITTED_LINE
TEXT_LINE = "That text is too long."
FEEDBACK_CAP = 500
ROUND_DIGITS = 3

_CATCHUP_RE = re.compile(r"^(?P<base>[^~]+)~cu~q(?P<n>[0-9]+)$")
_CATCHUP_GROUP_RE = re.compile(r"^(?P<base>[^~]+)~cu~g~(?P<key>.+)$")
_QUESTION_RE = re.compile(r"^(?P<base>[^~]+)~q(?P<n>[0-9]+)$")
_FRESH_RE = re.compile(r"^(?P<base>[^~]+)~g(?P<n>[0-9]+)$")
_ANSWER_WITH = frozenset({"text", "board", "both"})


class QuestionBoardError(Exception):
    """A question-board request the server refused.

    ``status`` is the HTTP status. ``message`` is the line the student
    sees. No size and no code is included.

    Args:
        message: Calm line for the phone or the teacher.
        status: HTTP status. Default 400.
    """

    def __init__(self, message: str, status: int = 400, *, stale_run: bool = False) -> None:
        """Record the line and the HTTP status.

        Args:
            message: Calm line.
            status: HTTP status.
            stale_run: True when the client named a run this class has left.
        """
        super().__init__(message)
        self.status = int(status)
        self.stale_run = bool(stale_run)


@dataclass(frozen=True)
class BoardRunKey:
    """One parsed board run key.

    Attributes:
        base: Session or catch-up link run key, with no suffix.
        kind: ``session``, ``fresh``, ``question``, ``catchup``,
            or ``catchup_group``.
        n: Generation, prompt id, or participation item id.
        tag: Group catch-up ``question_key`` when kind is
            ``catchup_group``.
    """

    base: str
    kind: str
    n: int | None
    tag: str | None = None


def parse_board_run_key(raw: Any) -> BoardRunKey:
    """Parse a board run key into base, kind, and suffix number.

    Recognised forms are the bare session key, ``<base>~g<n>``,
    ``<base>~q<prompt id>``, ``<base>~cu~q<item id>``, and
    ``<base>~cu~g~<question key>``. Anything else is refused. ``~g``
    and ``~q`` never combine.

    Args:
        raw: Client or stored run key.

    Returns:
        The parsed key.

    Raises:
        ValueError: The key is empty or uses an unknown suffix.
    """
    token = str(raw or "").strip()
    if not token:
        raise ValueError("missing board run key")
    if "~" not in token:
        return BoardRunKey(token, "session", None)
    match = _CATCHUP_RE.match(token)
    if match:
        return BoardRunKey(match.group("base"), "catchup", int(match.group("n")))
    match = _CATCHUP_GROUP_RE.match(token)
    if match:
        return BoardRunKey(match.group("base"), "catchup_group", None, match.group("key"))
    match = _QUESTION_RE.match(token)
    if match:
        return BoardRunKey(match.group("base"), "question", int(match.group("n")))
    match = _FRESH_RE.match(token)
    if match:
        return BoardRunKey(match.group("base"), "fresh", int(match.group("n")))
    raise ValueError("unrecognised board run key")


def assert_board_run_key(raw: Any) -> str:
    """Return a recognised run key, or raise ``ValueError``.

    Args:
        raw: Candidate run key.

    Returns:
        The stripped key.
    """
    parsed = parse_board_run_key(raw)
    if parsed.kind == "session":
        return parsed.base
    if parsed.kind == "fresh":
        return f"{parsed.base}~g{int(parsed.n or 0)}"
    if parsed.kind == "question":
        return f"{parsed.base}~q{int(parsed.n or 0)}"
    if parsed.kind == "catchup_group":
        return f"{parsed.base}~cu~g~{str(parsed.tag or '').strip()}"
    return f"{parsed.base}~cu~q{int(parsed.n or 0)}"


def session_lock_key(raw: Any) -> str:
    """Return the ``board_sessions`` row a write must lock.

    A question board locks the live session's base key. A catch-up
    board locks ``<link run key>~cu``. Fresh boards and the session
    board lock themselves. ``~q`` keys never get their own session row.

    Args:
        raw: Run key the write will be stored under.

    Returns:
        The key to lock.
    """
    parsed = parse_board_run_key(raw)
    if parsed.kind == "question":
        return parsed.base
    if parsed.kind in {"catchup", "catchup_group"}:
        return f"{parsed.base}~cu"
    if parsed.kind == "fresh":
        return f"{parsed.base}~g{int(parsed.n or 0)}"
    return parsed.base


def question_run_key(base: str, prompt_id: int) -> str:
    """Build the live question board key.

    Args:
        base: Session run key without a suffix.
        prompt_id: ``live_session_prompts.id``.

    Returns:
        ``<base>~q<prompt id>``.
    """
    return f"{str(base).strip()}~q{int(prompt_id)}"


def catchup_run_key(link_run_key: str, item_id: int) -> str:
    """Build the catch-up question board key.

    Args:
        link_run_key: Catch-up link run key.
        item_id: ``participation_items.id``.

    Returns:
        ``<link run key>~cu~q<item id>``.
    """
    return f"{str(link_run_key).strip()}~cu~q{int(item_id)}"




def _append_board_ops_keeping_images(
    school: Any,
    class_id: int,
    run_key: str,
    board_key: str,
    owner: str,
    ops: list[dict[str, Any]],
    client_batch_id: str | None,
) -> dict[str, Any]:
    """Append ops, refuse a missing image, and prune with the grace window.

    Args:
        school: Open school database.
        class_id: ``classes.id``.
        run_key: Board run key.
        board_key: Destination board.
        owner: Writer stored on each row.
        ops: Client ops.
        client_batch_id: Retry token.

    Returns:
        The board store's append result.

    Raises:
        QuestionBoardError: The image file is gone (404) or the board store is down.
    """
    boards = getattr(school, "boards", None)
    if boards is None:
        raise QuestionBoardError(DOWN_LINE, 503)
    try:
        from board_student_images import BoardImageMissing, finish_board_image_ops
    except ImportError:
        from lms.board_student_images import BoardImageMissing, finish_board_image_ops

    def _append() -> dict[str, Any]:
        return boards.append_ops(
            run_key,
            board_key,
            owner=str(owner),
            ops=ops,
            client_batch_id=client_batch_id,
            class_id=int(class_id),
        )

    try:
        return finish_board_image_ops(
            school, int(class_id), str(run_key), str(board_key), list(ops), _append
        )
    except BoardImageMissing as exc:
        raise QuestionBoardError(str(exc), 404) from exc


def _retain_submitted_board_images(
    school: Any,
    class_id: int,
    run_key: str,
    board_key: str,
    ops: list[dict[str, Any]],
) -> None:
    """Drop replaced JPEGs after an image op is stored.

    Args:
        school: Open school database.
        class_id: ``classes.id``.
        run_key: Board run key.
        board_key: Destination board.
        ops: Ops just accepted.
    """
    if not any(
        isinstance(op, dict)
        and str(op.get("type") or "") in {"board_image_set", "board_image_remove"}
        for op in ops
    ):
        return
    try:
        from board_student_images import retain_board_images
    except ImportError:
        from lms.board_student_images import retain_board_images
    retain_board_images(school, int(class_id), str(run_key), str(board_key))


def store_catchup_board_image(
    school: Any,
    token: str,
    student_id: int,
    item_id: int,
    uploaded: Any,
) -> dict[str, str]:
    """Store one student upload on this catch-up question board.

    Same ownership and lock checks as catch-up ink. The file is confined
    to this class, run, and board.

    Args:
        school: Open school database.
        token: Catch-up link token. Not logged.
        student_id: Roster id.
        item_id: ``participation_items.id``.
        uploaded: Flask upload or raw bytes.

    Returns:
        ``image_url`` and ``filename``.
    """
    from catchup_landing import link_still_open

    link = school.get_catchup_link(str(token or ""))
    if link is None or not link_still_open(school, {**link, "class_id": int(link["class_id"])}):
        raise QuestionBoardError(CLOSED_LINE, 409)
    with school._lock:
        item = school.conn.execute(
            """
            SELECT question_key FROM participation_items
            WHERE id = ? AND class_id = ? AND run_key = ?
            """,
            (int(item_id), int(link["class_id"]), str(link["run_key"])),
        ).fetchone()
        existing = None
        if item is not None:
            existing = school.conn.execute(
                """
                SELECT source FROM participation_answers
                WHERE class_id = ? AND run_key = ? AND question_key = ? AND student_id = ?
                """,
                (
                    int(link["class_id"]),
                    str(link["run_key"]),
                    str(item["question_key"]),
                    int(student_id),
                ),
            ).fetchone()
    if item is None:
        raise QuestionBoardError("Question not found", 404)
    if existing is not None and str(existing["source"] or "") == "live":
        raise QuestionBoardError("That answer was saved in class.", 409)
    run_key = catchup_run_key(str(link["run_key"]), int(item_id))
    board_key = f"solo:{int(student_id)}"
    if _copy_is_submitted(school, int(link["class_id"]), run_key, board_key):
        raise QuestionBoardError(LOCKED_LINE, 409)
    try:
        from board_student_images import store_student_board_image
    except ImportError:
        from lms.board_student_images import store_student_board_image
    return store_student_board_image(
        school, int(link["class_id"]), run_key, board_key, uploaded
    )


def catchup_group_board_run_key(link_run_key: str, question_key: str) -> str:
    """Build the catch-up run key for a Group Show Your Work board.

    Args:
        link_run_key: Catch-up link run key.
        question_key: ``group_engagement_items.question_key``.

    Returns:
        ``<link run key>~cu~g~<question key>``.
    """
    return f"{str(link_run_key).strip()}~cu~g~{str(question_key).strip()}"


def purge_like_params(base: str) -> tuple[str, str, str, str]:
    """Bound values for ``= base`` and the ``~g`` / ``~q`` / ``~cu`` likes.

    Args:
        base: Session run key without a suffix.

    Returns:
        Four copies of the base, one per comparison.
    """
    token = str(base or "").strip()
    return (token, token, token, token)


def run_key_match_sql(column: str = "run_key") -> str:
    """SQL fragment matching a base key and its recognised suffixes.

    Args:
        column: Column name. Callers pass a fixed identifier.

    Returns:
        A parenthesised predicate with four ``?`` placeholders.
    """
    col = column
    return (
        f"({col} = ? OR {col} LIKE ? || '~g%' "
        f"OR {col} LIKE ? || '~q%' OR {col} LIKE ? || '~cu%')"
    )


def answer_with_of(payload: Any) -> str:
    """Return ``text``, ``board``, or ``both``.

    A missing or unknown value is ``text``, which is how every poll
    already on disk behaves.

    Args:
        payload: Question JSON, or anything else.

    Returns:
        The stored answer mode.
    """
    if not isinstance(payload, dict):
        return "text"
    raw = str(payload.get("answer_with") or "").strip().lower()
    if raw in _ANSWER_WITH:
        return raw
    return "text"


def uses_board(payload: Any) -> bool:
    """True when this question collects a drawing.

    Args:
        payload: Question JSON.
    """
    return answer_with_of(payload) in {"board", "both"}


def image_is_background(payload: Any) -> bool:
    """True when the question image is locked under the ink.

    The default is on once an image and a board are both set. An
    explicit false stays off.

    Args:
        payload: Question JSON.
    """
    if not isinstance(payload, dict) or not uses_board(payload):
        return False
    if not str(payload.get("image_url") or "").strip():
        return False
    flag = payload.get("image_as_board_background")
    if flag is None:
        return True
    return bool(flag)


_MAX_BOARD_IMAGE_URL = 500


def public_board_image_url(raw: Any) -> str:
    """A background image reference that is safe to send to phones.

    Only a site path (``/static/...``) or an ``https://`` link is kept.
    Inline ``data:`` images and anything long are dropped, so image
    bytes never ride on a board payload or postcard.

    Args:
        raw: Stored ``image_url``.

    Returns:
        The reference, or an empty string.
    """
    url = str(raw or "").strip()
    if not url or len(url) > _MAX_BOARD_IMAGE_URL:
        return ""
    if url.startswith("//"):
        return ""
    if url.startswith("/") or url.lower().startswith("https://"):
        return url
    return ""


def question_board_image_url(school: Any, session_id: int, prompt_id: int) -> str:
    """Background image reference for one question board, or blank.

    Reads the question the board belongs to. Nothing is written. MCK-514:
    Show on Board paints this under the student's marks.

    Args:
        school: Open school database.
        session_id: ``live_class_sessions.id``.
        prompt_id: ``live_session_prompts.id`` from the board run key.
    """
    try:
        prompt, item = _question_item(school, int(session_id), int(prompt_id))
    except QuestionBoardError:
        return ""
    payload = prompt.get("payload") if isinstance(prompt.get("payload"), dict) else {}
    if not uses_board(payload):
        payload = item.get("item") if isinstance(item.get("item"), dict) else payload
    if not image_is_background(payload):
        return ""
    return public_board_image_url(payload.get("image_url"))


def _round_coord(value: Any) -> float | None:
    """Round one 0–1 coordinate, or return None when it is not a number.

    Args:
        value: A coordinate from a stored point.
    """
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number:  # NaN
        return None
    return round(number, ROUND_DIGITS)


def _round_points(points: Any) -> list[list[float]]:
    """Round points and drop consecutive duplicates.

    Args:
        points: Stored ``[x, y]`` pairs.
    """
    if not isinstance(points, list):
        return []
    out: list[list[float]] = []
    for item in points:
        if not isinstance(item, (list, tuple)) or len(item) < 2:
            continue
        x = _round_coord(item[0])
        y = _round_coord(item[1])
        if x is None or y is None:
            continue
        pair = [x, y]
        if out and out[-1] == pair:
            continue
        out.append(pair)
    return out


def _op_of(row: dict[str, Any]) -> dict[str, Any]:
    """Decode one stored board row's op.

    Args:
        row: A ``board_ops`` row.
    """
    raw = row.get("op")
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


def compact_saved_copy(rows: list[dict[str, Any]], board_seq: int) -> dict[str, Any]:
    """Compact finished student ink into the saved-copy shape.

    Points are rounded and consecutive duplicates dropped. Name keys are
    removed. Cursors and unfinished strokes are left out. Label text is
    kept exactly as written. Teacher ink is not part of the copy.

    Args:
        rows: Board rows for one board, any order.
        board_seq: Highest sequence included. Later rows are ignored.

    Returns:
        ``{strokes, texts}`` ready to store.
    """
    from board_ops import fold_one_board
    from formative_live_board import scrub_op

    limit = int(board_seq)
    kept: list[dict[str, Any]] = []
    finished: set[str] = set()
    for row in rows:
        try:
            seq = int(row.get("board_seq") or 0)
        except (TypeError, ValueError):
            seq = 0
        if seq > limit:
            continue
        kept.append(row)
        op = _op_of(row)
        if str(op.get("type") or "") != "stroke_end":
            continue
        sid = str(op.get("id") or row.get("stroke_id") or "").strip()
        if sid:
            finished.add(sid)
    view = fold_one_board(kept, include_feedback=True)
    strokes: list[dict[str, Any]] = []
    for index, stroke in enumerate(view.get("strokes") or []):
        if not isinstance(stroke, dict):
            continue
        if str(stroke.get("owner") or "") == "teacher":
            continue
        sid = str(stroke.get("id") or "")
        if sid not in finished:
            continue
        points = _round_points(stroke.get("points"))
        if not points:
            continue
        item = scrub_op({"id": f"c{index}", "points": points, "color": stroke.get("color") or ""})
        item.pop("owner", None)
        item.pop("name", None)
        item.pop("codename", None)
        if not str(item.get("color") or "").strip():
            item.pop("color", None)
        strokes.append(item)
    texts: list[dict[str, Any]] = []
    for index, label in enumerate(view.get("texts") or []):
        if not isinstance(label, dict):
            continue
        if str(label.get("owner") or "") == "teacher":
            continue
        body = str(label.get("text") or "")
        if not body:
            continue
        x = _round_coord(label.get("x"))
        y = _round_coord(label.get("y"))
        item = scrub_op(
            {
                "id": f"t{index}",
                "text": body,
                "x": 0 if x is None else x,
                "y": 0 if y is None else y,
                "color": label.get("color") or "",
            }
        )
        item.pop("owner", None)
        item.pop("name", None)
        item.pop("codename", None)
        texts.append(item)
    image = view.get("board_image")
    if isinstance(image, dict) and str(image.get("url") or "").strip():
        try:
            from board_student_images import normalize_board_image_rect
        except ImportError:
            from lms.board_student_images import normalize_board_image_rect
        rect = normalize_board_image_rect(image)
        if rect is not None:
            return {
                "strokes": strokes,
                "texts": texts,
                "board_image": {"url": str(image.get("url") or ""), **rect},
            }
    return {"strokes": strokes, "texts": texts}


def copy_json(copy: dict[str, Any]) -> str:
    """Serialize a compact copy with stable, short JSON.

    Args:
        copy: Compact ``{strokes, texts}``.

    Returns:
        UTF-8 JSON text.
    """
    return json.dumps(copy, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def copy_byte_size(copy: dict[str, Any]) -> int:
    """UTF-8 length of a compact copy.

    Args:
        copy: Compact ``{strokes, texts}``.
    """
    return len(copy_json(copy).encode("utf-8"))


def answer_pointer(
    *,
    answer_with: str,
    text: str,
    board_key: str,
    board_seq: int,
    stroke_count: int,
    submitted_by: int | None,
    copy_run_key: str,
    copy_board_key: str,
) -> dict[str, Any]:
    """Build the answer JSON. Ids only. No strokes and no names.

    Args:
        answer_with: ``text``, ``board``, or ``both``.
        text: Typed part, already capped.
        board_key: ``solo:<id>`` or ``team:<n>``.
        board_seq: Sequence the copy was taken from.
        stroke_count: Finished student strokes in the copy.
        submitted_by: Roster id of the student who pressed Submit.
        copy_run_key: Question or catch-up run key of the one copy.
        copy_board_key: Board key of that copy.

    Returns:
        The object stored in ``response_json`` and ``answer_json``.
    """
    who: int | None
    try:
        who = int(submitted_by) if submitted_by not in (None, "") else None
    except (TypeError, ValueError):
        who = None
    return {
        "answer_with": answer_with if answer_with in _ANSWER_WITH else "text",
        "text": str(text or ""),
        "board_key": str(board_key or ""),
        "board_seq": int(board_seq),
        "stroke_count": int(stroke_count),
        "submitted_by": who,
        "copy_run_key": str(copy_run_key or ""),
        "copy_board_key": str(copy_board_key or ""),
    }


def _loads(raw: Any) -> dict[str, Any]:
    """Parse a JSON object, or return an empty object.

    Args:
        raw: Stored JSON text or dict.
    """
    if isinstance(raw, dict):
        return raw
    try:
        parsed = json.loads(raw or "{}")
    except (TypeError, json.JSONDecodeError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _begin_immediate(school: Any) -> bool:
    """Open a write transaction unless the caller already holds one.

    Committing a caller's transaction breaks migrations that wrap several
    steps in one ``BEGIN``. A nested call joins that transaction instead.

    Args:
        school: Open school database.

    Returns:
        True when this call opened the transaction and must finish it.
    """
    if school.conn.in_transaction:
        return False
    school.conn.execute("BEGIN IMMEDIATE")
    return True


def _finish_write(school: Any, started: bool) -> None:
    """Commit a transaction this call opened.

    Args:
        school: Open school database.
        started: True when ``_begin_immediate`` opened the transaction.
    """
    if started and school.conn.in_transaction:
        school.conn.execute("COMMIT")


def _abort_write(school: Any, started: bool) -> None:
    """Roll back a transaction this call opened.

    Args:
        school: Open school database.
        started: True when ``_begin_immediate`` opened the transaction.
    """
    if started and school.conn.in_transaction:
        school.conn.execute("ROLLBACK")


def _now_stamp(school: Any) -> str:
    """Current timestamp from the school module.

    Args:
        school: Open school database. Unused; kept so callers read clearly.
    """
    del school
    from school_db import _now

    return _now()


def _session_base(school: Any, session_id: int) -> tuple[dict[str, Any], str]:
    """Return the session row and its unsuffixed run key.

    Args:
        school: Open school database.
        session_id: ``live_class_sessions.id``.

    Raises:
        QuestionBoardError: The session is missing or has no run key.
    """
    row = school.get_live_session(int(session_id))
    if row is None:
        raise QuestionBoardError("Session not found", 404)
    try:
        base, _gen = school._live_board_base_run_key(int(session_id))
    except Exception as exc:  # noqa: BLE001 - KeyError or a closed run
        raise QuestionBoardError("Session not found", 404) from exc
    token = str(base or "").strip()
    if not token:
        raise QuestionBoardError("Session not found", 404)
    return row, token


def _question_item(school: Any, session_id: int, prompt_id: int) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return the prompt dict and the lifecycle row for one question.

    Args:
        school: Open school database.
        session_id: ``live_class_sessions.id``.
        prompt_id: ``live_session_prompts.id``.

    Raises:
        QuestionBoardError: The prompt is not in this session.
    """
    with school._lock:
        prompt = school.conn.execute(
            "SELECT * FROM live_session_prompts WHERE id = ? AND live_session_id = ?",
            (int(prompt_id), int(session_id)),
        ).fetchone()
        item = school.conn.execute(
            """
            SELECT * FROM live_session_items
            WHERE live_session_id = ? AND prompt_id = ?
            ORDER BY id ASC LIMIT 1
            """,
            (int(session_id), int(prompt_id)),
        ).fetchone()
    if prompt is None or item is None:
        raise QuestionBoardError("Question not found", 404)
    prompt_body = dict(prompt)
    prompt_body["payload"] = _loads(prompt_body.get("payload"))
    item_body = dict(item)
    item_body["item"] = _loads(item_body.get("item_json"))
    return prompt_body, item_body


def _require_open_item(item: dict[str, Any]) -> None:
    """Refuse a write when the question is not published and open.

    Args:
        item: Lifecycle row.

    Raises:
        QuestionBoardError: The question is closed or not published.
    """
    status = str(item.get("status") or "")
    if status == "active":
        return
    if status == "closed":
        raise QuestionBoardError(CLOSED_LINE, 409)
    raise QuestionBoardError(CLOSED_LINE, 409)


def _copy_field(row: Any, name: str, index: int) -> Any:
    """Read one column from a sqlite row or a plain sequence.

    Args:
        row: Driver row or dict.
        name: Column name when the row has keys.
        index: Position when the row is a sequence.
    """
    if isinstance(row, dict) or hasattr(row, "keys"):
        return row[name]
    return row[index]


def submitted_copy_covers(rows: Any, board_key: str, owner: str) -> bool:
    """True when a submitted copy on this run covers the writer.

    An exact board key matches that tile. A group Submit stores the copy
    under the team key and lists the members, so a later write that the
    canvas routes onto ``solo:<id>`` is the same question.

    Args:
        rows: Copy rows with ``board_key``, ``member_ids_json``, and
            ``submitted_at``.
        board_key: Key the write would land on.
        owner: Writer. A numeric roster id is matched to members.
    """
    owner_s = str(owner or "").strip()
    owner_id = int(owner_s) if owner_s.isdigit() else None
    wanted = str(board_key or "")
    for row in rows:
        submitted = _copy_field(row, "submitted_at", 2)
        if not str(submitted or "").strip():
            continue
        unlocked = _copy_field(row, "student_edit_unlocked", 3)
        try:
            if int(unlocked or 0):
                continue
        except (TypeError, ValueError):
            pass
        key = str(_copy_field(row, "board_key", 0) or "")
        if key == wanted or (owner_s and key == f"solo:{owner_s}"):
            return True
        if owner_id is None:
            continue
        raw = _copy_field(row, "member_ids_json", 1)
        try:
            members = json.loads(raw or "[]")
        except (TypeError, ValueError):
            members = []
        if not isinstance(members, list):
            continue
        for member in members:
            try:
                if int(member) == owner_id:
                    return True
            except (TypeError, ValueError):
                continue
    return False


def refuse_submitted_student_ink(
    exec_: Any,
    run_key: str,
    board_key: str,
    owner: str,
    *,
    message: str = LOCKED_LINE,
) -> None:
    """Refuse a student write when this question run is already submitted.

    The SELECT uses ``exec_`` so it joins the transaction that will insert
    the ops. The match is the run, not only the key the writer computed:
    a team copy covers every member. Teacher writes, including Clear, are
    allowed. A run key that is not a live or catch-up question (the deck
    board or a fresh board) is ignored. A store that has no copy table
    is not a submitted board.

    Args:
        exec_: ``execute(sql, params)`` for the open board transaction.
        run_key: Run key the ops will be stored under.
        board_key: Board the ops will land on.
        owner: Writer. ``teacher`` is never refused.
        message: Line raised when the copy is submitted.

    Raises:
        BoardSessionClosed: Student ink after Submit. ``submitted`` is true.
    """
    from board_ops import BoardSessionClosed

    if str(owner or "").strip() == "teacher":
        return
    try:
        parsed = parse_board_run_key(run_key)
    except ValueError:
        return
    if parsed.kind not in {"question", "catchup", "catchup_group"}:
        return
    try:
        cursor = exec_(
            """
            SELECT board_key, member_ids_json, submitted_at, student_edit_unlocked
            FROM board_answer_copies
            WHERE run_key = ?
            """,
            (str(run_key),),
        )
    except Exception as exc:  # noqa: BLE001 - a private board db has no copies
        if "no such table" not in str(exc).lower():
            raise
        return
    if submitted_copy_covers(cursor.fetchall(), board_key, owner):
        raise BoardSessionClosed(message, submitted=True)


def _copy_is_submitted(school: Any, class_id: int, run_key: str, board_key: str) -> bool:
    """True when this question board already has a submitted copy.

    Student strokes, text, undo, clear, drafts, and a second submit stop
    here. Teacher ink does not call this, so the gallery can still mark
    the board the class already sent.

    Args:
        school: Open school database.
        class_id: ``classes.id``.
        run_key: Question run key.
        board_key: ``solo:`` or ``team:`` key.
    """
    with school._lock:
        row = school.conn.execute(
            """
            SELECT submitted_at FROM board_answer_copies
            WHERE class_id = ? AND run_key = ? AND board_key = ?
            """,
            (int(class_id), run_key, board_key),
        ).fetchone()
    return bool(row and str(row["submitted_at"] or "").strip())


def _board_rows(school: Any, run_key: str, board_key: str) -> tuple[list[dict[str, Any]], int]:
    """Read one board's fold source. A store failure is a 503.

    Args:
        school: Open school database.
        run_key: Question or catch-up run key.
        board_key: ``solo:`` or ``team:`` key.

    Returns:
        Rows and the highest sequence, or 0 when the board is empty.
    """
    boards = getattr(school, "boards", None)
    if boards is None:
        raise QuestionBoardError(DOWN_LINE, 503)
    try:
        rows = list(boards.load_keys(str(run_key), [str(board_key)]))
    except Exception as exc:  # noqa: BLE001 - Postgres down or a closed pool
        raise QuestionBoardError(DOWN_LINE, 503) from exc
    seq = 0
    for row in rows:
        try:
            seq = max(seq, int(row.get("board_seq") or 0))
        except (TypeError, ValueError):
            continue
    return rows, seq


def _board_rows_held(
    school: Any, run_key: str, board_key: str
) -> tuple[list[dict[str, Any]], int]:
    """Read one board's ops from the store that holds the ink.

    Caller holds the school lock and its write transaction. ``load_keys``
    on sqlite would take that lock again, so this uses ``load_keys_held``.
    When live presence is Postgres, the rows come from that store. The
    open school transaction keeps a stroke from committing until the
    copy is written.

    Args:
        school: Open school database. Caller holds its lock.
        run_key: Question run key.
        board_key: ``solo:`` or ``team:`` key.

    Returns:
        Rows and the highest sequence, or 0 when the board is empty.
    """
    boards = getattr(school, "boards", None)
    if boards is None:
        raise QuestionBoardError(DOWN_LINE, 503)
    reader = getattr(boards, "load_keys_held", None)
    try:
        if reader is None:
            rows = list(boards.load_keys(str(run_key), [str(board_key)]))
        else:
            rows = list(reader(str(run_key), [str(board_key)]))
    except Exception as exc:  # noqa: BLE001 - Postgres down or a closed pool
        raise QuestionBoardError(DOWN_LINE, 503) from exc
    rows = [dict(row) for row in rows]
    seq = 0
    for row in rows:
        try:
            seq = max(seq, int(row.get("board_seq") or 0))
        except (TypeError, ValueError):
            continue
    return rows, seq


def _activity(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Summarise student ink versus teacher ink on one board.

    Args:
        rows: Stored rows for one board.
    """
    finished: set[str] = set()
    student_points: set[str] = set()
    label = False
    teacher_seq = 0
    for row in rows:
        op = _op_of(row)
        owner = str(row.get("owner") or op.get("owner") or "")
        try:
            seq = int(row.get("board_seq") or 0)
        except (TypeError, ValueError):
            seq = 0
        kind = str(op.get("type") or "")
        sid = str(op.get("id") or row.get("stroke_id") or "")
        if owner == "teacher":
            if kind in {"stroke_add", "pts_append", "text_upsert", "stroke_end"}:
                teacher_seq = max(teacher_seq, seq)
            continue
        if kind == "stroke_end" and sid:
            finished.add(sid)
        elif kind in {"stroke_add", "pts_append"} and sid:
            student_points.add(sid)
        elif kind == "text_upsert" and str(op.get("text") or "").strip():
            label = True
    return {
        "finished": bool(finished & student_points) or bool(finished),
        "label": label,
        "teacher_seq": teacher_seq,
    }


def _status(
    *,
    activity: dict[str, Any],
    submitted_at: str | None,
    board_seq: int,
    draft_text: str,
) -> str:
    """Return Not started, Drawing, Submitted, or Teacher wrote.

    Teacher ink after the latest submit is Teacher wrote. A later
    resubmit moves the stored sequence forward and returns to Submitted.
    Teacher ink alone never counts as Drawing.

    Args:
        activity: Output of ``_activity``.
        submitted_at: Copy timestamp, or None when nobody has submitted.
        board_seq: Sequence stored on the copy.
        draft_text: Unsent typed text for a team box.
    """
    if submitted_at:
        if int(activity.get("teacher_seq") or 0) > int(board_seq or 0):
            return "Teacher wrote"
        return "Submitted"
    started = bool(activity.get("finished") or activity.get("label") or str(draft_text or "").strip())
    if started:
        return "Drawing"
    return "Not started"


def _cap_text(raw: Any) -> str:
    """Return typed text, or refuse anything over 500 characters.

    Args:
        raw: Client text.

    Raises:
        QuestionBoardError: The text is longer than 500 characters.
    """
    text = str(raw or "")
    if len(text) > TEXT_CAP:
        raise QuestionBoardError(TEXT_LINE, 400)
    return text


def contributor_ids(rows: list[dict[str, Any]], *, board_key: str = "") -> set[int]:
    """Roster ids with visible student ink on one board.

    Teacher ink does not count. Strokes, text, and equations count.
    Board pictures are not included (same as main).

    Args:
        rows: Stored rows for one board.
        board_key: Optional ``team:`` or ``solo:`` hint for callers.
    """
    from board_contribution import folded_contributor_ids
    from board_ops import fold_one_board

    view = fold_one_board(rows, include_feedback=False)
    key = str(board_key or "").strip()
    if not key:
        for row in rows:
            candidate = str(row.get("board_key") or "").strip()
            if candidate:
                key = candidate
                break
    return folded_contributor_ids(view, key)


def team_id_for_sort(school: Any, session_id: int, sort_order: int) -> int | None:
    """Game team id whose board key is ``team:<sort_order>``.

    Args:
        school: Open school database.
        session_id: ``live_class_sessions.id``.
        sort_order: Board suffix, including ``0``.
    """
    session = school.get_live_session(int(session_id)) or {}
    class_id = int(session.get("class_id") or 0)
    if not class_id:
        return None
    orders = school._open_game_team_sort_orders(class_id)
    for team_id, sort in orders.items():
        try:
            if int(sort) == int(sort_order):
                return int(team_id)
        except (TypeError, ValueError):
            continue
    return None


def _rows_without_relock(school: Any, run_key: str, board_key: str) -> list[dict[str, Any]]:
    """Read one board without taking the school lock twice.

    Skip already holds ``school._lock`` inside ``BEGIN IMMEDIATE``.
    The board store uses that same lock, so a nested read would stall.

    Args:
        school: Open school database.
        run_key: Question run key.
        board_key: ``team:`` or ``solo:`` key.
    """

    def work() -> list[dict[str, Any]]:
        """Fetch stored ops for one board."""
        fetched = school.conn.execute(
            """
            SELECT board_key, board_seq, op, owner, created_at, stroke_id
            FROM board_ops
            WHERE run_key = ? AND board_key = ?
            ORDER BY board_seq ASC
            """,
            (str(run_key), str(board_key)),
        ).fetchall()
        return [dict(row) for row in fetched]

    if school.conn.in_transaction:
        return work()
    with school._lock:
        return work()


def group_board_blocked(
    school: Any, session_id: int, item: dict[str, Any], team_id: int
) -> list[int]:
    """Present teammates who have not added to this team's board.

    Skipped students are left out. A submitted copy blocks nobody.

    Args:
        school: Open school database.
        session_id: ``live_class_sessions.id``.
        item: Lifecycle row.
        team_id: ``game_teams.id``.
    """
    if team_copy_submitted(school, item, int(team_id)):
        return []
    prompt_id = int(item.get("prompt_id") or 0)
    if not prompt_id:
        return []
    try:
        session, base = _base_run_sharing_lock(school, int(session_id))
    except QuestionBoardError:
        return []
    orders = school._open_game_team_sort_orders(int(session["class_id"]))
    sort = orders.get(int(team_id))
    try:
        sort_n = int(sort) if sort is not None else None
    except (TypeError, ValueError):
        sort_n = None
    if sort_n is None:
        return []
    run_key = question_run_key(base, prompt_id)
    sort = sort_n
    try:
        rows = _rows_without_relock(school, run_key, f"team:{int(sort)}")
    except Exception:  # noqa: BLE001 - a missing table should not stall Skip
        return []
    board_key = f"team:{int(sort)}"
    contributed = contributor_ids(rows, board_key=board_key)
    return [
        sid
        for sid in school._present_without_skips(item, int(team_id))
        if int(sid) not in contributed
    ]


def _base_run_sharing_lock(school: Any, session_id: int) -> tuple[dict[str, Any], str]:
    """Session row and run key without locking again inside a write.

    Args:
        school: Open school database.
        session_id: ``live_class_sessions.id``.

    Raises:
        QuestionBoardError: The session is missing or has no run key.
    """

    def work() -> tuple[dict[str, Any], str]:
        """Read the session on the caller's transaction."""
        row = school.conn.execute(
            "SELECT * FROM live_class_sessions WHERE id = ?",
            (int(session_id),),
        ).fetchone()
        if row is None:
            raise QuestionBoardError("Session not found", 404)
        item = dict(row)
        token = str(item.get("run_key") or "").strip()
        if not token:
            raise QuestionBoardError("Session not found", 404)
        return item, token

    if school.conn.in_transaction:
        return work()
    with school._lock:
        return work()


def team_copy_submitted(school: Any, item: dict[str, Any], team_id: int) -> bool:
    """True when this team's question board has been submitted.

    Args:
        school: Open school database.
        item: Lifecycle row.
        team_id: ``game_teams.id``.
    """
    session_id = int(item.get("live_session_id") or 0)
    prompt_id = int(item.get("prompt_id") or 0)
    if not session_id or not prompt_id:
        return False
    try:
        session, base = _base_run_sharing_lock(school, session_id)
    except QuestionBoardError:
        return False
    orders = school._open_game_team_sort_orders(int(session["class_id"]))
    sort = orders.get(int(team_id))
    try:
        sort_n = int(sort) if sort is not None else None
    except (TypeError, ValueError):
        sort_n = None
    if sort_n is None:
        return False
    run_key = question_run_key(base, prompt_id)
    sort = sort_n

    def work() -> bool:
        """True when this team's copy has been submitted."""
        row = school.conn.execute(
            """
            SELECT submitted_at FROM board_answer_copies
            WHERE class_id = ? AND run_key = ? AND board_key = ?
            """,
            (int(session["class_id"]), run_key, f"team:{int(sort)}"),
        ).fetchone()
        return bool(row and str(row["submitted_at"] or "").strip())

    if school.conn.in_transaction:
        return work()
    with school._lock:
        return work()


def _present_roster_ids(school: Any, session_id: int) -> set[int]:
    """Roster ids still in the live class.

    A teammate with ``left_at`` set is absent. Group questions wait on
    present members only, and the board gate uses that same set.

    Args:
        school: Open school database.
        session_id: ``live_class_sessions.id``.
    """
    present: set[int] = set()
    for row in school.list_live_session_attendees(int(session_id), present_only=True):
        if row.get("student_id") in (None, ""):
            continue
        try:
            present.add(int(row["student_id"]))
        except (TypeError, ValueError):
            continue
    return present


def _live_award_ids(
    school: Any, item: dict[str, Any], member_ids: list[int]
) -> list[int]:
    """Roster ids who receive a live answer.

    A skipped teammate, and a teammate who has left, finish the question
    alone in catch-up. Writing either a live row would make that catch-up
    a 409. Absent teammates are the same present-member set the gate uses.

    Args:
        school: Open school database.
        item: Lifecycle row.
        member_ids: Roster ids on the board at submit time.
    """
    skipped = school._skipped_ids_for_live_item(item)
    mode = str(item.get("response_mode") or item.get("publish_mode") or "")
    group = mode == "group_shared" or str(item.get("publish_mode") or "") == "group_shared"
    session_id = int(item.get("live_session_id") or 0)
    present = _present_roster_ids(school, session_id) if session_id and group else None
    awarded = []
    for sid in member_ids:
        if int(sid) in skipped:
            continue
        if present is not None and int(sid) not in present:
            continue
        awarded.append(int(sid))
    return awarded


def _gate_members(
    school: Any,
    item: dict[str, Any],
    member_ids: list[int],
    rows: list[dict[str, Any]],
    *,
    board_key: str,
) -> list[int]:
    """Members who still block Submit. Skipped and absent members do not.

    Args:
        school: Open school database.
        item: Lifecycle row.
        member_ids: Roster ids on this board.
        rows: Stored ink for the board.
        board_key: Board key for contribution rules.
    """
    skipped = school._skipped_ids_for_live_item(item)
    session_id = int(item.get("live_session_id") or 0)
    present = _present_roster_ids(school, session_id) if session_id else None
    contributed = contributor_ids(rows, board_key=str(board_key))
    blocked = []
    for sid in member_ids:
        if present is not None and int(sid) not in present:
            continue
        if int(sid) in skipped:
            continue
        if int(sid) not in contributed:
            blocked.append(int(sid))
    return blocked


def _member_ids(school: Any, session_id: int, *, group: bool, student_id: int, board_key: str) -> list[int]:
    """Roster ids who share this board at submit time.

    Args:
        school: Open school database.
        session_id: ``live_class_sessions.id``.
        group: True for one shared team board.
        student_id: The student who pressed Submit.
        board_key: ``team:<n>`` when ``group`` is true.
    """
    if not group:
        return [int(student_id)]
    try:
        order = int(str(board_key).split(":", 1)[1])
    except (IndexError, ValueError) as exc:
        raise QuestionBoardError("Pick a team before submitting.", 400) from exc
    rows = school.list_live_session_team_members(int(session_id), order)
    ids = []
    for row in rows:
        try:
            ids.append(int(row["student_id"]))
        except (KeyError, TypeError, ValueError):
            continue
    if int(student_id) not in ids:
        ids.append(int(student_id))
    return ids


def _resolve_board_key(
    school: Any,
    session_id: int,
    student_id: int,
    item: dict[str, Any],
    *,
    catchup: bool = False,
) -> tuple[str, bool]:
    """Return ``(board_key, group)`` for this student and question.

    Catch-up is always a solo board. Guests have no roster id and cannot
    submit. A group question uses ``team:<sort order>``.

    Args:
        school: Open school database.
        session_id: Live session, ignored for the catch-up key itself.
        student_id: Roster id.
        item: Lifecycle row.
        catchup: Force a solo board.

    Raises:
        QuestionBoardError: The student has no board.
    """
    del session_id
    if student_id in (None, ""):
        raise QuestionBoardError("Join with your class name before submitting.", 403)
    try:
        sid = int(student_id)
    except (TypeError, ValueError) as exc:
        raise QuestionBoardError("Join with your class name before submitting.", 403) from exc
    if catchup:
        return f"solo:{sid}", False
    mode = str(item.get("response_mode") or item.get("publish_mode") or "")
    group = mode == "group_shared" or str(item.get("publish_mode") or "") == "group_shared"
    if not group:
        return f"solo:{sid}", False
    rows = school.list_live_session_team_members(int(item["live_session_id"]), None)
    order = None
    for row in rows:
        try:
            if int(row["student_id"]) != sid:
                continue
        except (KeyError, TypeError, ValueError):
            continue
        if row.get("team_sort_order") is not None:
            order = int(row["team_sort_order"])
            break
    if order is None:
        raise QuestionBoardError("Join a team before submitting.", 400)
    return f"team:{order}", True


def _upsert_copy(
    school: Any,
    *,
    class_id: int,
    run_key: str,
    board_key: str,
    strokes_json: str,
    byte_size: int,
    board_seq: int,
    text: str,
    submitted_by: int,
    member_ids: list[int],
    now: str,
) -> bool:
    """Insert or replace one copy when the new sequence is not older.

    The statement is an atomic upsert. A slower request whose fold is
    behind the stored sequence does not replace the ink. Caller holds
    the write transaction.

    Args:
        school: Open school database.
        class_id: Game-show ``classes.id``.
        run_key: Question or catch-up run key.
        board_key: ``solo:`` or ``team:`` key.
        strokes_json: Compact JSON.
        byte_size: UTF-8 length of that JSON.
        board_seq: Sequence the fold reached.
        text: Typed part.
        submitted_by: Roster id.
        member_ids: Roster ids on the board at submit time.
        now: Timestamp.

    Returns:
        True when this request's sequence is the one now stored.
    """
    school.conn.execute(
        """
        INSERT INTO board_answer_copies (
            class_id, run_key, board_key, strokes_json, byte_size, board_seq,
            text, draft_text, submitted_by, member_ids_json, submitted_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, '', ?, ?, ?, ?)
        ON CONFLICT(class_id, run_key, board_key) DO UPDATE SET
            strokes_json = excluded.strokes_json,
            byte_size = excluded.byte_size,
            board_seq = excluded.board_seq,
            text = excluded.text,
            submitted_by = excluded.submitted_by,
            member_ids_json = excluded.member_ids_json,
            submitted_at = COALESCE(board_answer_copies.submitted_at, excluded.submitted_at),
            updated_at = excluded.updated_at
        WHERE excluded.board_seq >= board_answer_copies.board_seq
        """,
        (
            int(class_id),
            str(run_key),
            str(board_key),
            strokes_json,
            int(byte_size),
            int(board_seq),
            str(text or ""),
            int(submitted_by),
            json.dumps([int(sid) for sid in member_ids]),
            now,
            now,
        ),
    )
    row = school.conn.execute(
        """
        SELECT board_seq FROM board_answer_copies
        WHERE class_id = ? AND run_key = ? AND board_key = ?
        """,
        (int(class_id), str(run_key), str(board_key)),
    ).fetchone()
    if row is None:
        return False
    return int(row["board_seq"] or 0) == int(board_seq)


def _write_response_rows(
    school: Any,
    *,
    prompt_id: int,
    pointer: dict[str, Any],
    member_ids: list[int],
    now: str,
) -> None:
    """Upsert one live response per teammate. Caller holds the transaction.

    Args:
        school: Open school database.
        prompt_id: ``live_session_prompts.id``.
        pointer: Answer JSON. The same object for every teammate.
        member_ids: Roster ids who receive a row.
        now: Timestamp.
    """
    body = json.dumps(pointer)
    for sid in member_ids:
        existing = school.conn.execute(
            """
            SELECT id FROM live_session_responses
            WHERE prompt_id = ? AND student_id = ?
            """,
            (int(prompt_id), int(sid)),
        ).fetchone()
        if existing is None:
            school.conn.execute(
                """
                INSERT INTO live_session_responses (
                    prompt_id, student_id, participant_uuid, response_json,
                    awarded_points, created_at, updated_at
                ) VALUES (?, ?, NULL, ?, NULL, ?, ?)
                """,
                (int(prompt_id), int(sid), body, now, now),
            )
        else:
            school.conn.execute(
                """
                UPDATE live_session_responses
                SET response_json = ?, updated_at = ?
                WHERE id = ?
                """,
                (body, now, int(existing["id"])),
            )


def submit_live_board(
    school: Any,
    session_id: int,
    prompt_id: int,
    student_id: int,
    text: Any = "",
) -> dict[str, Any]:
    """Submit one question board and write a row for every student on it.

    Order: read the fold, compact, strip names, check the cap, then write
    the copy and the answer rows in one transaction. An older fold cannot
    replace a newer copy. A closed question changes nothing. Any error
    after the write transaction opens rolls it back, including a failed
    read of the ink store.

    Args:
        school: Open school database.
        session_id: ``live_class_sessions.id``.
        prompt_id: ``live_session_prompts.id``.
        student_id: Roster id of the student who pressed Submit.
        text: Typed part. Empty for a board-only question.

    Returns:
        Pointer JSON plus ``updated`` and ``group``.

    Raises:
        QuestionBoardError: Closed, empty, over the cap, or the store is down.
    """
    _session, base = _session_base(school, int(session_id))
    if str(_session.get("status") or "") != "active":
        raise QuestionBoardError(CLOSED_LINE, 409)
    _prompt, item = _question_item(school, int(session_id), int(prompt_id))
    payload = _prompt.get("payload") if isinstance(_prompt.get("payload"), dict) else {}
    if not payload:
        payload = item.get("item") if isinstance(item.get("item"), dict) else {}
    if not uses_board(payload):
        raise QuestionBoardError("This question does not use a board.", 400)
    _require_open_item(item)
    typed = _cap_text(text)
    run_key = question_run_key(base, int(prompt_id))
    board_key, group = _resolve_board_key(
        school, int(session_id), int(student_id), item
    )
    gate_rows, _gate_seq = _board_rows(school, run_key, board_key)
    members = _member_ids(
        school, int(session_id), group=group, student_id=int(student_id), board_key=board_key
    )
    if group and _gate_members(school, item, members, gate_rows, board_key=board_key):
        raise QuestionBoardError(GATE_LINE, 409)
    mode = answer_with_of(payload)
    now = _now_stamp(school)
    prior = None
    boards = getattr(school, "boards", None)
    # Postgres boards expose board_write_guard; the SQLite store does not.
    pg_guard = getattr(boards, "board_write_guard", None)
    if not callable(pg_guard):
        pg_guard = None
    try:
        from board_contribution import board_rows_meet_submit_requirements
    except ImportError:
        from lms.board_contribution import board_rows_meet_submit_requirements

    # MCK-652: when boards live on Postgres, serialize with ink writes from
    # every worker via board_write_guard and read the board snapshot BEFORE
    # taking school._lock or SQLite BEGIN IMMEDIATE so a slow Postgres read
    # never locks SQLite.
    from contextlib import nullcontext

    pg_rows: list[dict[str, Any]] | None = None
    pg_seq = 0
    pg_copy: dict[str, Any] | None = None
    pg_size = 0
    try:
        with (pg_guard() if pg_guard is not None else nullcontext()):
            if pg_guard is not None:
                pg_rows, pg_seq = _board_rows_held(school, run_key, board_key)
                pg_copy = compact_saved_copy(pg_rows, pg_seq)
                pg_size = copy_byte_size(pg_copy)
                if pg_size > COPY_CAP_BYTES:
                    raise QuestionBoardError(SIZE_LINE, 413)
                if not board_rows_meet_submit_requirements(
                    pg_rows,
                    board_key,
                    pg_seq,
                    pg_copy,
                    typed_text=typed,
                    answer_with=mode,
                ):
                    raise QuestionBoardError(EMPTY_LINE, 400)
            with school._lock:
                started = _begin_immediate(school)
                try:
                    fresh = school.conn.execute(
                        "SELECT status FROM live_session_items WHERE id = ?",
                        (int(item["id"]),),
                    ).fetchone()
                    if fresh is None or str(fresh["status"] or "") != "active":
                        raise QuestionBoardError(CLOSED_LINE, 409)
                    if pg_copy is not None and pg_rows is not None:
                        rows, seq, copy, size = pg_rows, pg_seq, pg_copy, pg_size
                    else:
                        rows, seq = _board_rows_held(school, run_key, board_key)
                        copy = compact_saved_copy(rows, seq)
                        size = copy_byte_size(copy)
                        if size > COPY_CAP_BYTES:
                            raise QuestionBoardError(SIZE_LINE, 413)
                        if not board_rows_meet_submit_requirements(
                            rows,
                            board_key,
                            seq,
                            copy,
                            typed_text=typed,
                            answer_with=mode,
                        ):
                            raise QuestionBoardError(EMPTY_LINE, 400)
                    strokes = copy.get("strokes") or []
                    prior = school.conn.execute(
                        """
                        SELECT submitted_at, board_seq, student_edit_unlocked
                        FROM board_answer_copies
                        WHERE class_id = ? AND run_key = ? AND board_key = ?
                        """,
                        (int(_session["class_id"]), run_key, board_key),
                    ).fetchone()
                    if prior is not None and str(prior["submitted_at"] or "").strip():
                        try:
                            unlocked = int(prior["student_edit_unlocked"] or 0)
                        except (TypeError, ValueError, KeyError):
                            unlocked = 0
                        if not unlocked:
                            raise QuestionBoardError(LOCKED_LINE, 409)
                    blob = copy_json(copy)
                    landed = _upsert_copy(
                        school,
                        class_id=int(_session["class_id"]),
                        run_key=run_key,
                        board_key=board_key,
                        strokes_json=blob,
                        byte_size=size,
                        board_seq=seq,
                        text=typed,
                        submitted_by=int(student_id),
                        member_ids=members,
                        now=now,
                    )
                    if landed:
                        school.conn.execute(
                            """
                            UPDATE board_answer_copies
                            SET student_edit_unlocked = 0
                            WHERE class_id = ? AND run_key = ? AND board_key = ?
                            """,
                            (int(_session["class_id"]), run_key, board_key),
                        )
                    pointer = answer_pointer(
                        answer_with=mode,
                        text=typed,
                        board_key=board_key,
                        board_seq=seq,
                        stroke_count=len(strokes),
                        submitted_by=int(student_id),
                        copy_run_key=run_key,
                        copy_board_key=board_key,
                    )
                    if landed:
                        _write_response_rows(
                            school,
                            prompt_id=int(prompt_id),
                            pointer=pointer,
                            member_ids=_live_award_ids(school, item, members),
                            now=now,
                        )
                        first_submit = prior is None or not str(
                            (prior["submitted_at"] if prior else "") or ""
                        ).strip()
                        if not group and first_submit:
                            credit = getattr(school, "_credit_participation_on_submit", None)
                            if callable(credit):
                                credit(
                                    int(session_id),
                                    student_id=int(student_id),
                                    prompt_id=int(prompt_id),
                                )
                    _finish_write(school, started)
                finally:
                    # A committed write is not in a transaction, so this is a no-op
                    # on success. Every error, including a 503 from the ink snapshot,
                    # rolls back the school transaction this call opened.
                    _abort_write(school, started)
    except QuestionBoardError:
        raise
    except Exception as exc:
        try:
            from live_presence import LivePresenceUnavailable
        except ImportError:
            from lms.live_presence import LivePresenceUnavailable
        if not isinstance(exc, LivePresenceUnavailable):
            raise
        raise QuestionBoardError(DOWN_LINE, 503) from exc
    if group and landed:
        present = _present_roster_ids(school, int(session_id))
        drew = contributor_ids(gate_rows, board_key=board_key)
        awarded = [sid for sid in drew if sid in present]
        if typed.strip() and int(student_id) in present and int(student_id) not in awarded:
            awarded.append(int(student_id))
        from board_poll_score import credit_group_whiteboard

        credit_group_whiteboard(school, int(session_id), item, awarded)
    updated = bool(prior and str(prior["submitted_at"] or "").strip())
    if landed:
        _retain_submitted_board_images(
            school,
            int(_session["class_id"]),
            run_key,
            board_key,
            [{"type": "board_image_set"}],
        )
    return {
        "ok": True,
        "updated": updated and landed,
        "landed": landed,
        "group": group,
        "answer": pointer,
        "submitted_by": int(student_id),
        "status_line": SUBMITTED_LINE,
        "editing_locked": True,
    }


def save_team_draft(
    school: Any,
    session_id: int,
    prompt_id: int,
    student_id: int,
    text: Any,
) -> dict[str, Any]:
    """Store the shared team text box, at most once every two seconds.

    An empty question that was never submitted keeps ``submitted_at``
    null so End and Quit can drop the draft. Over-long text is refused
    and the stored draft is left as it was.

    Args:
        school: Open school database.
        session_id: ``live_class_sessions.id``.
        prompt_id: ``live_session_prompts.id``.
        student_id: Roster id of the typist.
        text: Current text box.
    """
    from datetime import datetime

    session, base = _session_base(school, int(session_id))
    _prompt, item = _question_item(school, int(session_id), int(prompt_id))
    _require_open_item(item)
    typed = _cap_text(text)
    board_key, group = _resolve_board_key(
        school, int(session_id), int(student_id), item
    )
    if not group:
        return {"ok": True, "saved": False}
    run_key = question_run_key(base, int(prompt_id))
    now = _now_stamp(school)
    with school._lock:
        row = school.conn.execute(
            """
            SELECT id, updated_at, submitted_at FROM board_answer_copies
            WHERE class_id = ? AND run_key = ? AND board_key = ?
            """,
            (int(session["class_id"]), run_key, board_key),
        ).fetchone()
        if row is not None and str(row["submitted_at"] or "").strip():
            raise QuestionBoardError(LOCKED_LINE, 409)
        if row is not None and not str(row["submitted_at"] or "").strip():
            try:
                previous = datetime.fromisoformat(str(row["updated_at"] or ""))
                current = datetime.fromisoformat(now)
                if (current - previous).total_seconds() < DRAFT_MIN_SECONDS:
                    return {"ok": True, "saved": False}
            except ValueError:
                pass
        if row is None:
            school.conn.execute(
                """
                INSERT INTO board_answer_copies (
                    class_id, run_key, board_key, strokes_json, byte_size, board_seq,
                    text, draft_text, submitted_by, member_ids_json, submitted_at, updated_at
                ) VALUES (?, ?, ?, '{}', 0, 0, '', ?, NULL, '[]', NULL, ?)
                """,
                (int(session["class_id"]), run_key, board_key, typed, now),
            )
        else:
            school.conn.execute(
                """
                UPDATE board_answer_copies
                SET draft_text = ?, updated_at = ?
                WHERE id = ?
                """,
                (typed, now, int(row["id"])),
            )
    return {"ok": True, "saved": True}


def _cards_for_question(
    school: Any, session_id: int, item: dict[str, Any]
) -> list[dict[str, Any]]:
    """One tile per joined student, or one tile per team with a member.

    Guests (no roster id) are omitted. Away students who joined stay.
    The test student stays. Names come from the roster at render time.

    Args:
        school: Open school database.
        session_id: ``live_class_sessions.id``.
        item: Lifecycle row.
    """
    session = school.get_live_session(int(session_id)) or {}
    class_id = int(session.get("class_id") or 0)
    names = school._student_display_names(class_id)
    group = str(item.get("response_mode") or "") == "group_shared" or str(
        item.get("publish_mode") or ""
    ) == "group_shared"
    attendees = [
        row
        for row in school._formative_attendees(int(session_id))
        if row.get("student_id") not in (None, "")
    ]
    joined = {int(row["student_id"]) for row in attendees}
    if not group:
        cards = []
        for row in attendees:
            sid = int(row["student_id"])
            cards.append(
                {
                    "board_key": f"solo:{sid}",
                    "name": names.get(sid, ""),
                    "member_names": [],
                    "student_ids": [sid],
                    "away": bool(str(row.get("left_at") or "").strip()),
                }
            )
        return cards
    team_names = school._team_display_names(class_id)
    buckets: dict[int, list[dict[str, Any]]] = {}
    for row in school.list_live_session_team_members(int(session_id), None):
        if row.get("team_sort_order") is None:
            continue
        try:
            sid = int(row["student_id"])
        except (KeyError, TypeError, ValueError):
            continue
        if sid not in joined:
            continue
        buckets.setdefault(int(row["team_sort_order"]), []).append(row)
    cards = []
    for order in sorted(buckets):
        members = buckets[order]
        member_ids = [int(row["student_id"]) for row in members]
        cards.append(
            {
                "board_key": f"team:{order}",
                "name": team_names.get(order, ""),
                "member_names": [names.get(sid, "") for sid in member_ids],
                "student_ids": member_ids,
                "team_sort_order": order,
                "away": all(bool(str(row.get("left_at") or "").strip()) for row in members),
            }
        )
    return cards


def question_board_legend(
    school: Any, session_id: int, card: dict[str, Any]
) -> list[dict[str, str]]:
    """Colour chips for one question tile.

    Names stay here. MCK-280 strips them on the student projection and
    keeps them on the teacher panel.

    Args:
        school: Open school database.
        session_id: ``live_class_sessions.id``.
        card: Tile from ``_cards_for_question``.
    """
    from formative_live_board import legend_entries

    return legend_entries(
        school,
        int(session_id),
        {
            "board_key": str(card.get("board_key") or ""),
            "team_sort_order": card.get("team_sort_order"),
            "student_ids": list(card.get("student_ids") or []),
        },
    )


def question_dashboard(
    school: Any,
    session_id: int,
    prompt_id: int,
    cursors: dict[str, int] | None = None,
) -> dict[str, Any]:
    """Teacher tile list for one published board question.

    Tiles use the live gallery's since-seq shape so the existing teacher
    board can paint them. Status counts stay on the tile.

    Args:
        school: Open school database.
        session_id: ``live_class_sessions.id``.
        prompt_id: ``live_session_prompts.id``.
        cursors: Board key to the last sequence the gallery has applied.

    Returns:
        Header counts, filter counts, and one tile per board.
    """
    from formative_live_board import build_gallery_tile

    session, base = _session_base(school, int(session_id))
    if str(session.get("status") or "") != "active":
        return {"ok": True, "ended": True, "visible": False, "tiles": []}
    prompt, item = _question_item(school, int(session_id), int(prompt_id))
    payload = prompt.get("payload") if isinstance(prompt.get("payload"), dict) else {}
    if not uses_board(payload):
        payload = item.get("item") if isinstance(item.get("item"), dict) else payload
    if not uses_board(payload):
        raise QuestionBoardError("This question does not use a board.", 400)
    mode = answer_with_of(payload)
    run_key = question_run_key(base, int(prompt_id))
    cards = _cards_for_question(school, int(session_id), item)
    keys = [str(card["board_key"]) for card in cards]
    supplied = cursors or {}
    query = {key: int(supplied.get(key) or 0) for key in keys}
    try:
        deltas = school._formative_deltas(
            int(session_id), query, include_feedback=True, run_key=run_key
        )
    except Exception as exc:  # noqa: BLE001
        raise QuestionBoardError(DOWN_LINE, 503) from exc
    by_key: dict[str, list[dict[str, Any]]] = {}
    if keys:
        try:
            for row in school.boards.load_keys(run_key, keys):
                by_key.setdefault(str(row.get("board_key") or ""), []).append(row)
        except Exception as exc:  # noqa: BLE001
            raise QuestionBoardError(DOWN_LINE, 503) from exc
    names = school._student_display_names(int(session["class_id"]))
    copies: dict[str, dict[str, Any]] = {}
    with school._lock:
        stored = school.conn.execute(
            """
            SELECT * FROM board_answer_copies
            WHERE class_id = ? AND run_key = ?
            """,
            (int(session["class_id"]), run_key),
        ).fetchall()
    for row in stored:
        copies[str(row["board_key"])] = dict(row)
    tiles = []
    for card in cards:
        key = str(card["board_key"])
        activity = _activity(by_key.get(key) or [])
        copy = copies.get(key) or {}
        submitted_at = str(copy.get("submitted_at") or "").strip() or None
        draft = str(copy.get("draft_text") or "")
        if submitted_at:
            draft = ""
        status = _status(
            activity=activity,
            submitted_at=submitted_at,
            board_seq=int(copy.get("board_seq") or 0),
            draft_text=draft,
        )
        who = copy.get("submitted_by")
        try:
            who_id = int(who) if who not in (None, "") else None
        except (TypeError, ValueError):
            who_id = None
        text = str(copy.get("text") or "")
        if not submitted_at:
            text = draft
        tile = build_gallery_tile(
            board_key=key,
            name=str(card.get("name") or ""),
            team_sort_order=card.get("team_sort_order"),
            away=bool(card.get("away")),
            delta=deltas.get(key),
            student_ids=list(card.get("student_ids") or []),
        )
        tile["status"] = status
        tile["text"] = text
        tile["member_names"] = list(card.get("member_names") or [])
        tile["submitted_by"] = who_id
        tile["submitted_by_name"] = names.get(who_id, "") if who_id is not None else ""
        tile["teacher_wrote"] = status == "Teacher wrote"
        tile["feedback"] = str(copy.get("feedback_text") or "")
        tile["run_key"] = run_key
        sort_order = card.get("team_sort_order")
        if sort_order is not None:
            team_id = team_id_for_sort(school, int(session_id), int(sort_order))
            if team_id is not None:
                tile["question_waits"] = school._question_wait_rows(
                    item, int(team_id), int(session["class_id"])
                )
                tile["live_item_id"] = int(item["id"])
                tile["team_id"] = int(team_id)
        tiles.append(tile)
    order = {"Not started": 0, "Drawing": 1, "Submitted": 2, "Teacher wrote": 3}
    tiles.sort(key=lambda tile: (order.get(str(tile["status"]), 9), str(tile["name"]).casefold()))
    counts = {"Not started": 0, "Drawing": 0, "Submitted": 0, "Teacher wrote": 0}
    for tile in tiles:
        counts[str(tile["status"])] = counts.get(str(tile["status"]), 0) + 1
    label = "Show Your Work" if mode in {"board", "both"} else "Poll"
    stem = str(payload.get("text") or payload.get("prompt") or "").strip()
    submitted = counts["Submitted"] + counts["Teacher wrote"]
    teacher = school.live_session_teacher_state_payload(int(session_id))
    projected = ""
    run = str(teacher.get("whiteboard_projected_run") or "").strip()
    if not run:
        run = school._projected_run_raw(int(session_id))
    if run == run_key:
        projected = str(teacher.get("whiteboard_projected_board") or "")
    projected_all = bool(teacher.get("whiteboard_projected_all")) and run == run_key
    if projected_all:
        projected = ""
    from board_poll_score import attach_participation

    attach_participation(school, int(session_id), int(prompt_id), tiles)
    return {
        "ok": True,
        "visible": True,
        "ended": False,
        "run_key": run_key,
        "answer_with": mode,
        "label": label,
        "stem": stem,
        "context": stem,
        "total": len(tiles),
        "submitted": submitted,
        "drawing": counts["Drawing"],
        "summary": f"{submitted} of {len(tiles)} submitted · {counts['Drawing']} drawing",
        "projected_board": projected,
        "projected_all": projected_all,
        "tiles": tiles,
        "image_url": str(payload.get("image_url") or "") if image_is_background(payload) else "",
    }


def _legend_card(board_key: str, student_id: int) -> dict[str, Any]:
    """Card shape ``question_board_legend`` reads for one board key.

    Args:
        board_key: ``solo:<id>`` or ``team:<n>``.
        student_id: Roster id of the viewer. Used for a solo card.
    """
    key = str(board_key or "")
    if key.startswith("team:"):
        try:
            order = int(key.split(":", 1)[1])
        except (TypeError, ValueError):
            order = None
        return {"board_key": key, "team_sort_order": order, "student_ids": []}
    return {"board_key": key, "team_sort_order": None, "student_ids": [int(student_id)]}


def _since_view(
    school: Any, run_key: str, board_key: str, since: int, view: dict[str, Any]
) -> dict[str, Any]:
    """Since-seq fields for one board, using the folded view on a snapshot.

    Args:
        school: Open school database.
        run_key: Question or catch-up run key.
        board_key: Board the caller may read.
        since: Last sequence the caller has applied.
        view: Full fold, used when the gap is a snapshot.
    """
    delta = school.boards.since(run_key, board_key, int(since))
    snapshot = bool(delta.get("snapshot")) or int(since) <= 0
    body = {
        "board_seq": int(delta.get("board_seq") or 0),
        "snapshot": snapshot,
        "ops": [] if snapshot else list(delta.get("ops") or []),
    }
    if snapshot:
        body["canvas_view"] = view
    return body


def reopen_student_question_board(
    school: Any,
    session_id: int,
    prompt_id: int,
    student_id: int,
) -> dict[str, Any]:
    """Unlock a submitted board while the question is still open.

    Any teammate may reopen a team board. Reopening clears teacher
  feedback and sets ``student_edit_unlocked`` so ink is accepted again.
  """
    session, base = _session_base(school, int(session_id))
    _prompt, item = _question_item(school, int(session_id), int(prompt_id))
    _require_open_item(item)
    board_key, group = _resolve_board_key(
        school, int(session_id), int(student_id), item
    )
    run_key = question_run_key(base, int(prompt_id))
    now = _now_stamp(school)
    with school._lock:
        started = _begin_immediate(school)
        try:
            fresh = school.conn.execute(
                "SELECT status FROM live_session_items WHERE id = ?",
                (int(item["id"]),),
            ).fetchone()
            if fresh is None or str(fresh["status"] or "") != "active":
                raise QuestionBoardError(CLOSED_LINE, 409)
            row = school.conn.execute(
                """
                SELECT submitted_at, member_ids_json
                FROM board_answer_copies
                WHERE class_id = ? AND run_key = ? AND board_key = ?
                """,
                (int(session["class_id"]), run_key, board_key),
            ).fetchone()
            if row is None or not str(row["submitted_at"] or "").strip():
                raise QuestionBoardError("Nothing submitted yet.", 400)
            if group:
                try:
                    members = json.loads(row["member_ids_json"] or "[]")
                except (TypeError, ValueError):
                    members = []
                allowed = {int(student_id)}
                for member in members if isinstance(members, list) else []:
                    try:
                        allowed.add(int(member))
                    except (TypeError, ValueError):
                        continue
                if int(student_id) not in allowed:
                    raise QuestionBoardError(LOCKED_LINE, 403)
            elif board_key != f"solo:{int(student_id)}":
                raise QuestionBoardError(LOCKED_LINE, 403)
            school.conn.execute(
                """
                UPDATE board_answer_copies
                SET student_edit_unlocked = 1,
                    feedback_text = '',
                    updated_at = ?
                WHERE class_id = ? AND run_key = ? AND board_key = ?
                """,
                (now, int(session["class_id"]), run_key, board_key),
            )
            _finish_write(school, started)
        finally:
            _abort_write(school, started)
    return {"ok": True, "editing_locked": False, "feedback": ""}


def read_student_question_board(
    school: Any,
    session_id: int,
    prompt_id: int,
    student_id: int,
    since: int | None = None,
) -> dict[str, Any]:
    """Whole board for one student, including their own ink.

    After Close the phone is read-only and shows the saved copy when one
    exists. After Submit, ``editing_locked`` is true: the drawing stays
    visible and student edits stop. Teacher ink is included immediately.
    ``since`` selects the same since-seq shape the live whiteboard poll uses.

    Args:
        school: Open school database.
        session_id: ``live_class_sessions.id``.
        prompt_id: ``live_session_prompts.id``.
        student_id: Roster id.
        since: Last sequence the phone has applied. Omit for a snapshot.
    """
    from board_ops import fold_one_board

    session, base = _session_base(school, int(session_id))
    prompt, item = _question_item(school, int(session_id), int(prompt_id))
    payload = prompt.get("payload") if isinstance(prompt.get("payload"), dict) else {}
    board_key, group = _resolve_board_key(
        school, int(session_id), int(student_id), item
    )
    run_key = question_run_key(base, int(prompt_id))
    closed = str(item.get("status") or "") != "active"
    rows, seq = _board_rows(school, run_key, board_key)
    view = fold_one_board(rows, include_feedback=True)
    with school._lock:
        copy = school.conn.execute(
            """
            SELECT * FROM board_answer_copies
            WHERE class_id = ? AND run_key = ? AND board_key = ?
            """,
            (int(session["class_id"]), run_key, board_key),
        ).fetchone()
    saved = dict(copy) if copy is not None else {}
    submitted_at = str(saved.get("submitted_at") or "").strip()
    try:
        edit_unlocked = int(saved.get("student_edit_unlocked") or 0)
    except (TypeError, ValueError):
        edit_unlocked = 0
    if closed and submitted_at:
        view = _loads(saved.get("strokes_json"))
        if "strokes" not in view:
            view = {"strokes": [], "texts": []}
    names = school._student_display_names(int(session["class_id"]))
    who = saved.get("submitted_by")
    try:
        who_id = int(who) if who not in (None, "") else None
    except (TypeError, ValueError):
        who_id = None
    who_name = names.get(who_id, "") if who_id is not None else ""
    line = ""
    if submitted_at and group and who_name:
        line = f"Submitted by {who_name}."
    elif submitted_at:
        line = SUBMITTED_LINE
    body = {
        "ok": True,
        "run_key": run_key,
        "board_key": board_key,
        "board_seq": seq,
        "snapshot": True,
        "canvas_view": view,
        "read_only": closed or str(session.get("status") or "") != "active",
        "editing_locked": bool(submitted_at) and not edit_unlocked,
        "group": group,
        "viewer_id": int(student_id),
        "answer_with": answer_with_of(payload),
        "text": str(saved.get("text") or saved.get("draft_text") or ""),
        "status_line": line,
        "image_url": str(payload.get("image_url") or "") if image_is_background(payload) else "",
        "stem": str(payload.get("text") or payload.get("prompt") or ""),
        "feedback": str(saved.get("feedback_text") or ""),
        "submit_ready": (not group)
        or not _gate_members(
            school,
            item,
            _member_ids(
                school,
                int(session_id),
                group=True,
                student_id=int(student_id),
                board_key=board_key,
            ),
            rows,
            board_key=board_key,
        ),
        "formative": {
            "members": question_board_legend(
                school, int(session_id), _legend_card(board_key, int(student_id))
            ),
            "always_show_names": False,
        },
    }
    if since is not None and not (closed and submitted_at):
        body.update(_since_view(school, run_key, board_key, int(since), view))
    return body


def append_question_board_ops(
    school: Any,
    session_id: int,
    prompt_id: int,
    student_id: int,
    ops: list[dict[str, Any]],
    *,
    client_batch_id: str | None = None,
    owner: str = "",
    board_key: str = "",
) -> dict[str, Any]:
    """Append ink on this question's board and nowhere else.

    The server chooses a student's board key. A teacher passes the tile
    key. A closed question is a 409 and stores nothing. A submitted
    board refuses student ops and still accepts teacher ink.

    Args:
        school: Open school database.
        session_id: ``live_class_sessions.id``.
        prompt_id: ``live_session_prompts.id``.
        student_id: Roster id. Unused when ``owner`` is ``teacher``.
        ops: Client ops. Names are stripped before they are stored.
        client_batch_id: Retry token.
        owner: ``teacher`` or a roster id string.
        board_key: Tile key for a teacher write.
    """
    from formative_live_board import scrub_op

    _session, base = _session_base(school, int(session_id))
    _prompt, item = _question_item(school, int(session_id), int(prompt_id))
    _require_open_item(item)
    if owner == "teacher":
        if not str(board_key).startswith(("solo:", "team:")):
            raise QuestionBoardError("Board not found", 404)
    else:
        # Team lookup reads school.conn. Hold the school lock for that
        # read only. append_live_board_ops may then take the board-image
        # lock, and that lock must not be taken while this one is held.
        with school._lock:
            board_key, _group = _resolve_board_key(
                school, int(session_id), int(student_id), item
            )
    run_key = question_run_key(base, int(prompt_id))
    scrubbed: list[dict[str, Any]] = []
    for op in ops:
        if not isinstance(op, dict):
            continue
        item_op = scrub_op(op)
        item_op.pop("layer", None)
        scrubbed.append(item_op)
    try:
        from board_contribution import refuse_team_board_image_writes
    except ImportError:
        from lms.board_contribution import refuse_team_board_image_writes
    try:
        who_gate = "teacher" if owner == "teacher" else str(int(student_id))
        refuse_team_board_image_writes(str(board_key), scrubbed, owner=who_gate)
    except ValueError as exc:
        raise QuestionBoardError(str(exc), 400) from exc
    try:
        from board_student_images import BoardImageMissing, sanitize_board_image_ops
    except ImportError:
        from lms.board_student_images import BoardImageMissing, sanitize_board_image_ops
    who = "teacher" if owner == "teacher" else str(int(student_id))
    cleaned = sanitize_board_image_ops(
        scrubbed, int(_session["class_id"]), str(run_key), str(board_key), owner=who
    )
    try:
        saved = school.append_live_board_ops(
            int(session_id),
            board_key,
            owner=who,
            ops=cleaned,
            client_batch_id=client_batch_id,
            claimed_run_key=run_key,
        )
    except BoardImageMissing as exc:
        raise QuestionBoardError(str(exc), 404) from exc
    except Exception as exc:
        try:
            from live_presence import LivePresenceCircuitOpen, LivePresenceUnavailable
        except ImportError:
            from lms.live_presence import LivePresenceCircuitOpen, LivePresenceUnavailable

        if isinstance(exc, (LivePresenceUnavailable, LivePresenceCircuitOpen)):
            raise QuestionBoardError("Board is busy — try again.", 503) from exc
        raise
    if owner != "teacher" and _ops_award_participation(cleaned, board_key):
        from board_poll_score import note_contribution

        note_contribution(school, int(session_id), int(prompt_id), int(student_id))
    return saved


def _ops_award_participation(ops: list[dict[str, Any]], board_key: str) -> bool:
    """True when a student batch is visible board content, not only erase.

    Args:
        ops: Cleaned board ops.
        board_key: Destination board key.
    """
    from board_contribution import op_counts_as_student_contribution

    for op in ops:
        if op_counts_as_student_contribution(op, board_key):
            return True
    return False


def _presence_awards_participation(body: dict[str, Any], board_key: str) -> bool:
    """True when a phone presence write is visible student board content.

    Args:
        body: Presence JSON from the phone.
        board_key: Destination board key.
    """
    from board_contribution import presence_body_counts_as_student_contribution

    return presence_body_counts_as_student_contribution(body, board_key)


def body_is_presence(body: Any) -> bool:
    """True when a write is a live-whiteboard presence batch, not an op list.

    The gallery posts ``ops``. Phones post points, text, an equation,
    wipe, unwipe, or stroke_remove, the same body
    ``/api/student/canvas-presence`` accepts. A Clear or Undo body has
    no ``ops`` list, so it must match here or the route stores nothing.

    Args:
        body: JSON object from the client.
    """
    if not isinstance(body, dict):
        return False
    ops = body.get("ops")
    if isinstance(ops, list) and ops:
        return False
    if str(body.get("text_id") or "").strip():
        return True
    if str(body.get("equation_id") or "").strip():
        return True
    kind = str(body.get("op") or body.get("type") or "")
    if kind in {
        "stroke_remove",
        "board_wipe",
        "board_unwipe",
        "board_image_set",
        "board_image_remove",
    }:
        return True
    return isinstance(body.get("points"), list)


def _require_claimed_run(claimed: Any, current: str) -> str:
    """Refuse a run key that is not the board the server is writing.

    Args:
        claimed: Run key from the client. Empty means the current key.
        current: Run key this write belongs on.

    Returns:
        ``current``.

    Raises:
        QuestionBoardError: The client named a different run. Status 409.
    """
    token = str(claimed or "").strip()
    if token and token != current:
        raise QuestionBoardError("That board was restarted.", 409, stale_run=True)
    return current


def _presence_delta(
    school: Any, run_key: str, board_key: str, since: Any
) -> dict[str, Any]:
    """Since-seq reply after a presence write.

    Args:
        school: Open school database.
        run_key: Generation the write landed on.
        board_key: Board that was written.
        since: Cursor from the client. Missing means a snapshot.
    """
    from board_ops import fold_one_board

    if since in (None, ""):
        rows = list(school.boards.load_keys(run_key, [board_key]))
        view = fold_one_board(rows, include_feedback=True)
        seq = 0
        for row in rows:
            try:
                seq = max(seq, int(row.get("board_seq") or 0))
            except (TypeError, ValueError):
                continue
        return {
            "ok": True,
            "run_key": run_key,
            "board_key": board_key,
            "board_seq": seq,
            "snapshot": True,
            "canvas_view": view,
            "ops_since": [],
        }
    try:
        cursor = int(since)
    except (TypeError, ValueError):
        cursor = 0
    delta = school.boards.since(run_key, board_key, cursor)
    snapshot = bool(delta.get("snapshot"))
    view = None
    if snapshot:
        rows = list(school.boards.load_keys(run_key, [board_key]))
        view = fold_one_board(rows, include_feedback=True)
    return {
        "ok": True,
        "run_key": run_key,
        "board_key": board_key,
        "board_seq": int(delta.get("board_seq") or 0),
        "snapshot": snapshot,
        "canvas_view": view,
        "ops_since": [] if snapshot else list(delta.get("ops") or []),
    }


def apply_question_presence(
    school: Any,
    session_id: int,
    prompt_id: int,
    student_id: int,
    body: dict[str, Any],
) -> dict[str, Any]:
    """Store one presence batch on this question's board.

    Points, text, and undo use the same board store as the live
    whiteboard. The question run key keeps this ink off the deck board.
    Names are not copied onto the stroke. A submitted board stores nothing.

    Args:
        school: Open school database.
        session_id: ``live_class_sessions.id``.
        prompt_id: ``live_session_prompts.id``.
        student_id: Roster id.
        body: Presence JSON.
    """
    from board_ops import BoardOpRejected, BoardSessionClosed

    _session, base = _session_base(school, int(session_id))
    _prompt, item = _question_item(school, int(session_id), int(prompt_id))
    _require_open_item(item)
    board_key, _group = _resolve_board_key(
        school, int(session_id), int(student_id), item
    )
    run_key = _require_claimed_run(body.get("run_key"), question_run_key(base, int(prompt_id)))
    op_kind = str(body.get("op") or body.get("type") or "").strip()
    if op_kind in {"board_image_set", "board_image_remove"}:
        return append_question_board_ops(
            school,
            int(session_id),
            int(prompt_id),
            int(student_id),
            [body],
            client_batch_id=str(body.get("client_batch_id") or "").strip() or None,
        )
    boards = getattr(school, "boards", None)
    if boards is None:
        raise QuestionBoardError(DOWN_LINE, 503)
    who = str(int(student_id))
    color = school.ink_color_for_new_stroke(int(session_id), board_key, who)
    batch = str(body.get("client_batch_id") or "").strip() or None
    try:
        text_id = str(body.get("text_id") or "").strip()
        equation_id = str(body.get("equation_id") or "").strip()
        op_kind = str(body.get("op") or body.get("type") or "").strip()
        if text_id:
            boards.append_text(
                run_key,
                board_key,
                owner=who,
                name="",
                text_id=text_id,
                text=str(body.get("text") if body.get("text") is not None else ""),
                x=body.get("x"),
                y=body.get("y"),
                color=color,
                team_id=None,
                client_batch_id=batch,
                bold=bool(body.get("bold")) if "bold" in body else None,
                underline=bool(body.get("underline")) if "underline" in body else None,
                script=str(body.get("script") or "").strip() or None,
                size=body.get("size"),
                runs=body.get("runs") if isinstance(body.get("runs"), list) else None,
            )
        elif equation_id:
            boards.append_equation(
                run_key,
                board_key,
                owner=who,
                name="",
                equation_id=equation_id,
                latex=str(body.get("latex") if body.get("latex") is not None else ""),
                x=body.get("x"),
                y=body.get("y"),
                color=color,
                team_id=None,
                client_batch_id=batch,
            )
        elif op_kind == "board_wipe":
            boards.append_wipe(
                run_key,
                board_key,
                owner=who,
                wipe_id=str(body.get("wipe_id") or body.get("id") or ""),
                client_batch_id=batch,
            )
        elif op_kind == "board_unwipe":
            boards.append_unwipe(
                run_key,
                board_key,
                owner=who,
                unwipe_id=str(body.get("unwipe_id") or body.get("id") or ""),
                wipe_id=str(body.get("wipe_id") or body.get("wipe") or ""),
                client_batch_id=batch,
            )
        elif op_kind == "stroke_remove":
            boards.append_remove(
                run_key,
                board_key,
                owner=who,
                stroke_id=str(body.get("stroke_id") or body.get("id") or ""),
                client_batch_id=batch,
            )
        else:
            points = body.get("points") if isinstance(body.get("points"), list) else None
            boards.append_ink(
                run_key,
                board_key,
                owner=who,
                name="",
                color=color,
                team_id=None,
                stroke_id=str(body.get("stroke_id") or "") or None,
                points=points,
                point=body.get("point"),
                ended=bool(body.get("ended")),
                batched=isinstance(points, list),
                x=body.get("x"),
                y=body.get("y"),
                client_batch_id=batch,
            )
    except BoardSessionClosed as exc:
        if getattr(exc, "submitted", False):
            raise QuestionBoardError(LOCKED_LINE, 409) from exc
        raise QuestionBoardError(CLOSED_LINE, 409) from exc
    except BoardOpRejected as exc:
        raise QuestionBoardError("That stroke is not yours.", 403) from exc
    except QuestionBoardError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise QuestionBoardError(DOWN_LINE, 503) from exc
    if _presence_awards_participation(body, board_key):
        from board_poll_score import note_contribution

        note_contribution(school, int(session_id), int(prompt_id), int(student_id))
    return _presence_delta(school, run_key, board_key, body.get("since"))


def question_open_board(
    school: Any, session_id: int, prompt_id: int, board_key: str, *, since: int = 0
) -> dict[str, Any]:
    """Teacher side panel for one question board.

    The payload matches the live gallery panel: name, legend, and a
    since-seq delta. Names stay here. The student projection strips them.

    Args:
        school: Open school database.
        session_id: ``live_class_sessions.id``.
        prompt_id: ``live_session_prompts.id``.
        board_key: ``solo:<id>`` or ``team:<n>``.
        since: Last sequence the panel has applied.
    """
    from board_ops import fold_one_board
    from formative_live_board import gallery_board_key, public_board_payload

    _session, base = _session_base(school, int(session_id))
    _prompt, item = _question_item(school, int(session_id), int(prompt_id))
    try:
        key = gallery_board_key(board_key)
    except ValueError as exc:
        raise QuestionBoardError("Board not found", 404) from exc
    card = next(
        (row for row in _cards_for_question(school, int(session_id), item) if str(row.get("board_key") or "") == key),
        None,
    )
    if card is None:
        raise QuestionBoardError("Board not found", 404)
    run_key = question_run_key(base, int(prompt_id))
    rows = list(school.boards.load_keys(run_key, [key]))
    view = fold_one_board(rows, include_feedback=True)
    delta = school.boards.since(run_key, key, int(since))
    snapshot = bool(delta.get("snapshot")) or int(since) <= 0
    if snapshot and not delta.get("canvas_view"):
        delta_view = view
    else:
        delta_view = delta.get("canvas_view") if isinstance(delta.get("canvas_view"), dict) else view
    return public_board_payload(
        {
            "ok": True,
            "board_key": key,
            "name": str(card.get("name") or ""),
            "run_key": run_key,
            "board_seq": int(delta.get("board_seq") or 0),
            "snapshot": snapshot,
            "ops": [] if snapshot else list(delta.get("ops") or []),
            "canvas_view": delta_view if snapshot else None,
            "legend": question_board_legend(school, int(session_id), card),
        }
    )


def clear_question_board(
    school: Any, session_id: int, prompt_id: int, board_key: str
) -> dict[str, Any]:
    """Clear student ink on one question board. Teacher ink stays.

    Args:
        school: Open school database.
        session_id: ``live_class_sessions.id``.
        prompt_id: ``live_session_prompts.id``.
        board_key: Tile key.
    """
    from formative_live_board import gallery_board_key

    _session, base = _session_base(school, int(session_id))
    _prompt, item = _question_item(school, int(session_id), int(prompt_id))
    _require_open_item(item)
    try:
        key = gallery_board_key(board_key)
    except ValueError as exc:
        raise QuestionBoardError("Board not found", 404) from exc
    found = any(
        str(row.get("board_key") or "") == key
        for row in _cards_for_question(school, int(session_id), item)
    )
    if not found:
        raise QuestionBoardError("Board not found", 404)
    return school.clear_whiteboard_board(
        int(session_id), key, run_key=question_run_key(base, int(prompt_id))
    )


def _board_write(school: Any, work) -> None:
    """Run board SQL without ending a school transaction on the shared connection.

    Sqlite keeps board rows on the school connection. Starting a board
    transaction there commits the caller's ``BEGIN``. When that transaction
    is already open, the statements join it. Postgres uses its own
    connection and can keep its own transaction.

    Args:
        school: Open school database.
        work: Callable taking an ``execute(sql, params)`` function.

    Raises:
        QuestionBoardError: The board store is missing or the write failed.
    """
    boards = getattr(school, "boards", None)
    if boards is None:
        raise QuestionBoardError("Couldn't update that board. Try again.", 503)
    shared = getattr(boards, "conn", None) is school.conn
    try:
        if shared and school.conn.in_transaction:
            work(school.conn.execute)
            return
        if not shared:
            from board_student_images import _refuse_school_lock_held

            _refuse_school_lock_held(school)
        boards._transaction(lambda exec_: work(exec_))
    except QuestionBoardError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise QuestionBoardError("Couldn't update that board. Try again.", 503) from exc


def _purge_prefix_sql(exec_: Any, base: str) -> None:
    """Close ``base`` and delete ``<base>~q`` ink. Caller owns the transaction.

    Args:
        exec_: ``execute(sql, params)`` for the board connection.
        base: Session run key or a catch-up lock key.
    """
    sid = str(base)
    pattern = sid + "~q%"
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


def lock_question_board_edits_for_prompt(
    school: Any, session_id: int, prompt_id: int
) -> None:
    """Clear reopen flags for one question while the item is closing.

    Args:
        school: Open school database.
        session_id: ``live_class_sessions.id``.
        prompt_id: ``live_session_prompts.id``.
    """
    try:
        session, base = _session_base(school, int(session_id))
    except QuestionBoardError:
        return
    run_key = question_run_key(base, int(prompt_id))
    with school._lock:
        school.conn.execute(
            """
            UPDATE board_answer_copies
            SET student_edit_unlocked = 0
            WHERE class_id = ? AND run_key = ?
            """,
            (int(session["class_id"]), str(run_key)),
        )


def lock_question_board_edits_for_session(school: Any, session_id: int) -> None:
    """Clear every reopen flag for boards on this live session.

    Args:
        school: Open school database.
        session_id: ``live_class_sessions.id``.
    """
    try:
        session, base = _session_base(school, int(session_id))
    except QuestionBoardError:
        return
    clause = run_key_match_sql("run_key")
    with school._lock:
        school.conn.execute(
            f"""
            UPDATE board_answer_copies
            SET student_edit_unlocked = 0
            WHERE class_id = ? AND {clause}
            """,
            [int(session["class_id"]), *purge_like_params(base)],
        )


def delete_question_ink_rows(school: Any, base: str, prompt_id: int) -> str:
    """Delete one question's ink rows and return its run key.

    Does not delete image files. Safe while the caller already holds
    ``school._lock``: the board write joins that transaction, and the
    file purge stays outside it.

    Args:
        school: Open school database.
        base: Session run key.
        prompt_id: ``live_session_prompts.id``.

    Returns:
        The question run key.

    Raises:
        QuestionBoardError: The board store could not delete the ink.
    """
    run_key = question_run_key(base, int(prompt_id))
    boards = getattr(school, "boards", None)
    if boards is None:
        raise QuestionBoardError(
            "Couldn't remove that question's board. Try again.", 503
        )
    shared = getattr(boards, "conn", None) is school.conn

    def work(exec_: Any) -> None:
        """Delete this question's ink without leaving a session row."""
        exec_("DELETE FROM board_ops WHERE run_key = ?", (run_key,))
        exec_("DELETE FROM board_counters WHERE run_key = ?", (run_key,))
        exec_("DELETE FROM board_batches WHERE run_key = ?", (run_key,))
        exec_("DELETE FROM board_sessions WHERE run_key = ?", (run_key,))

    try:
        if shared:
            with school._lock:
                work(school.conn.execute)
        else:
            from board_student_images import _refuse_school_lock_held

            _refuse_school_lock_held(school)
            boards.purge_exact_question(run_key)
    except QuestionBoardError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise QuestionBoardError(
            "Couldn't remove that question's board. Try again.", 503
        ) from exc
    return run_key


def purge_question_ink(school: Any, base: str, prompt_id: int) -> None:
    """Delete one question's ink on both stores. Copies are separate.

    A store failure raises so the caller can refuse the removal instead
    of reusing the prompt id over leftover ink. Image files are removed
    only after ``school._lock`` is released.

    Args:
        school: Open school database.
        base: Session run key.
        prompt_id: ``live_session_prompts.id``.

    Raises:
        QuestionBoardError: The board store could not delete the ink.
    """
    run_key = delete_question_ink_rows(school, base, int(prompt_id))
    class_id: int | None = None
    with school._lock:
        session = school.conn.execute(
            """
            SELECT class_id FROM live_session_prompts AS p
            JOIN live_class_sessions AS s ON s.id = p.live_session_id
            WHERE p.id = ?
            """,
            (int(prompt_id),),
        ).fetchone()
        if session is not None:
            class_id = int(session["class_id"])
    if class_id is None:
        return
    try:
        from board_student_images import purge_board_images_for_run
    except ImportError:
        from lms.board_student_images import purge_board_images_for_run
    purge_board_images_for_run(school, class_id, run_key)


def delete_question_copies(school: Any, class_id: int, run_key: str) -> None:
    """Delete saved copies and drafts for one question run key.

    Args:
        school: Open school database.
        class_id: Game-show ``classes.id``.
        run_key: Exact question or catch-up run key.
    """
    with school._lock:
        school.conn.execute(
            """
            DELETE FROM board_answer_copies
            WHERE class_id = ? AND run_key = ?
            """,
            (int(class_id), str(run_key)),
        )
    try:
        from board_student_images import purge_board_images_for_run
    except ImportError:
        from lms.board_student_images import purge_board_images_for_run
    purge_board_images_for_run(school, int(class_id), str(run_key))


def purge_run_copies(school: Any, session_id: int, *, keep_submitted: bool) -> None:
    """Delete this run's copies. End keeps submitted rows and drops drafts.

    Args:
        school: Open school database.
        session_id: ``live_class_sessions.id``.
        keep_submitted: True on End. False on Quit and test-class delete.
    """
    try:
        session, base = _session_base(school, int(session_id))
    except QuestionBoardError:
        return
    clause = run_key_match_sql("run_key")
    params = purge_like_params(base)
    sql = f"DELETE FROM board_answer_copies WHERE class_id = ? AND {clause}"
    values: list[Any] = [int(session["class_id"]), *params]
    if keep_submitted:
        sql += " AND submitted_at IS NULL AND TRIM(COALESCE(feedback_text, '')) = ''"
    with school._lock:
        school.conn.execute(sql, values)
    if not keep_submitted:
        try:
            from board_student_images import purge_board_images_for_run_family
        except ImportError:
            from lms.board_student_images import purge_board_images_for_run_family
        purge_board_images_for_run_family(school, int(session["class_id"]), str(base))


def count_run_copies(school: Any, class_id: int, base: str) -> int:
    """Count copies and drafts still stored for one session run key.

    Args:
        school: Open school database.
        class_id: Game-show ``classes.id``.
        base: Session run key.
    """
    clause = run_key_match_sql("run_key")
    with school._lock:
        row = school.conn.execute(
            f"SELECT COUNT(*) AS n FROM board_answer_copies WHERE class_id = ? AND {clause}",
            (int(class_id), *purge_like_params(base)),
        ).fetchone()
    return int(row["n"] or 0) if row is not None else 0


def sync_catchup_board_gate(school: Any, link_run_key: str, *, open_board: bool) -> None:
    """Open or close the catch-up board lock, and purge ink on close.

    Saved copies stay. The board starts empty when the link is opened
    again because the ink was purged.

    Args:
        school: Open school database.
        link_run_key: Catch-up link run key.
        open_board: True to mark ``<run key>~cu`` open.
    """
    lock = f"{str(link_run_key).strip()}~cu"

    def work(exec_: Any) -> None:
        """Open the catch-up lock, or purge its question ink and close it."""
        if open_board:
            exec_(
                """
                INSERT INTO board_sessions (run_key, closed)
                VALUES (?, 0)
                ON CONFLICT (run_key) DO UPDATE SET closed = 0
                """,
                (lock,),
            )
            return
        _purge_prefix_sql(exec_, lock)

    try:
        _board_write(school, work)
    except QuestionBoardError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise QuestionBoardError(
            "Couldn't update that catch-up board. Try again.", 503
        ) from exc


def discard_catchup_boards(school: Any, class_id: int, link_run_key: str) -> None:
    """Remove catch-up ink, copies, and catch-up answer rows for one link.

    Live answers are not updated. Only rows whose JSON points at a
    ``~cu`` copy are removed.

    Args:
        school: Open school database.
        class_id: Game-show ``classes.id``.
        link_run_key: Catch-up link run key.
    """
    token = str(link_run_key or "").strip()
    if not token:
        return
    lock = f"{token}~cu"

    def work(exec_: Any) -> None:
        """Drop catch-up ink and the lock row."""
        _purge_prefix_sql(exec_, lock)
        exec_("DELETE FROM board_sessions WHERE run_key = ?", (lock,))

    try:
        _board_write(school, work)
    except QuestionBoardError as exc:
        if getattr(school, "boards", None) is not None:
            raise
        del exc
    with school._lock:
        school.conn.execute(
            """
            DELETE FROM board_answer_copies
            WHERE class_id = ? AND run_key LIKE ? || '~cu%'
            """,
            (int(class_id), token),
        )
        school.conn.execute(
            """
            DELETE FROM participation_answers
            WHERE class_id = ? AND run_key = ? AND source = 'catchup'
              AND answer_json LIKE '%~cu~q%'
            """,
            (int(class_id), token),
        )
        school.conn.execute(
            """
            DELETE FROM participation_record_answers
            WHERE class_id = ? AND run_key = ? AND source = 'catchup'
              AND answer_json LIKE '%~cu~q%'
            """,
            (int(class_id), token),
        )


def submit_catchup_board(
    school: Any,
    token: str,
    student_id: int,
    item_id: int,
    text: Any = "",
) -> dict[str, Any]:
    """Submit a solo catch-up board without touching a live answer.

    Args:
        school: Open school database.
        token: Catch-up link token. Not logged.
        student_id: Roster id from the catch-up login.
        item_id: ``participation_items.id``.
        text: Typed part.

    Raises:
        QuestionBoardError: The link is closed, the answer was given live,
            or the drawing is over the cap.
    """
    from catchup_landing import link_still_open

    link = school.get_catchup_link(str(token or ""))
    if link is None or not link_still_open(school, {**link, "class_id": int(link["class_id"])}):
        raise QuestionBoardError(CLOSED_LINE, 409)
    typed = _cap_text(text)
    with school._lock:
        item = school.conn.execute(
            """
            SELECT * FROM participation_items
            WHERE id = ? AND class_id = ? AND run_key = ?
            """,
            (int(item_id), int(link["class_id"]), str(link["run_key"])),
        ).fetchone()
    if item is None:
        raise QuestionBoardError("Question not found", 404)
    payload = _loads(item["item_json"])
    if not uses_board(payload):
        raise QuestionBoardError("This question does not use a board.", 400)
    question_key = str(item["question_key"])
    with school._lock:
        existing = school.conn.execute(
            """
            SELECT id, source, answer_json FROM participation_answers
            WHERE class_id = ? AND run_key = ? AND question_key = ? AND student_id = ?
            """,
            (int(link["class_id"]), str(link["run_key"]), question_key, int(student_id)),
        ).fetchone()
    if existing is not None and str(existing["source"] or "") == "live":
        raise QuestionBoardError("That answer was saved in class.", 409)
    run_key = catchup_run_key(str(link["run_key"]), int(item_id))
    board_key = f"solo:{int(student_id)}"
    rows, seq = _board_rows(school, run_key, board_key)
    copy = compact_saved_copy(rows, seq)
    size = copy_byte_size(copy)
    if size > COPY_CAP_BYTES:
        raise QuestionBoardError(SIZE_LINE, 413)
    if _copy_is_submitted(school, int(link["class_id"]), run_key, board_key):
        raise QuestionBoardError(LOCKED_LINE, 409)
    try:
        from board_contribution import board_rows_meet_submit_requirements
    except ImportError:
        from lms.board_contribution import board_rows_meet_submit_requirements
    mode = answer_with_of(payload)
    if not board_rows_meet_submit_requirements(
        rows,
        board_key,
        seq,
        copy,
        typed_text=typed,
        answer_with=mode,
        include_board_image=False,
    ):
        raise QuestionBoardError(EMPTY_LINE, 400)
    strokes = copy.get("strokes") or []
    now = _now_stamp(school)
    pointer = answer_pointer(
        answer_with=mode,
        text=typed,
        board_key=board_key,
        board_seq=seq,
        stroke_count=len(strokes),
        submitted_by=int(student_id),
        copy_run_key=run_key,
        copy_board_key=board_key,
    )
    body = json.dumps(pointer)
    with school._lock:
        started = _begin_immediate(school)
        try:
            again = school.conn.execute(
                """
                SELECT id, source FROM participation_answers
                WHERE class_id = ? AND run_key = ? AND question_key = ? AND student_id = ?
                """,
                (int(link["class_id"]), str(link["run_key"]), question_key, int(student_id)),
            ).fetchone()
            if again is not None and str(again["source"] or "") == "live":
                _abort_write(school, started)
                raise QuestionBoardError("That answer was saved in class.", 409)
            landed = _upsert_copy(
                school,
                class_id=int(link["class_id"]),
                run_key=run_key,
                board_key=board_key,
                strokes_json=copy_json(copy),
                byte_size=size,
                board_seq=seq,
                text=typed,
                submitted_by=int(student_id),
                member_ids=[int(student_id)],
                now=now,
            )
            if landed:
                if again is None:
                    school.conn.execute(
                        """
                        INSERT INTO participation_answers (
                            class_id, run_key, live_module, question_key, student_id,
                            source, answer_json, answered_at
                        ) VALUES (?, ?, ?, ?, ?, 'catchup', ?, ?)
                        """,
                        (
                            int(link["class_id"]),
                            str(link["run_key"]),
                            str(link["live_module"] or ""),
                            question_key,
                            int(student_id),
                            body,
                            now,
                        ),
                    )
                else:
                    school.conn.execute(
                        """
                        UPDATE participation_answers
                        SET answer_json = ?, answered_at = ?, source = 'catchup'
                        WHERE id = ? AND source = 'catchup'
                        """,
                        (body, now, int(again["id"])),
                    )
                _mark_catchup_formative_pending(
                    school, item, payload, str(link["run_key"]), int(student_id)
                )
            _finish_write(school, started)
        except QuestionBoardError:
            raise
        except Exception:
            _abort_write(school, started)
            raise
    return {
        "ok": True,
        "answer": pointer,
        "status_line": CATCHUP_SUBMITTED_LINE,
        "editing_locked": True,
        "read_only": True,
    }


def _mark_catchup_formative_pending(
    school: Any, item: Any, payload: dict[str, Any], link_run_key: str, student_id: int
) -> None:
    """Catch-up submit on a Formative: completed with earned 0 until approved.

    The credit row uses ``-participation_items.id`` as its prompt id, so it
    never meets a live prompt. Caller holds ``school._lock``.

    Args:
        school: Open school database.
        item: ``participation_items`` row.
        payload: Its question JSON.
        link_run_key: Catch-up link run key.
        student_id: Roster id.
    """
    try:
        from formative_item import is_formative, mark_pending
        from participation_weight import board_poll_worth
    except ImportError:
        from lms.formative_item import is_formative, mark_pending
        from lms.participation_weight import board_poll_worth

    if not is_formative(payload):
        return
    worth = board_poll_worth(str(item["prompt_kind"] or ""), payload) or 1
    mark_pending(
        school,
        run_key=str(link_run_key),
        credit_prompt_id=-int(item["id"]),
        student_id=int(student_id),
        question_key=str(item["question_key"]),
        worth=int(worth),
    )


def _group_catchup_board_item(
    school: Any, link: dict[str, Any], question_key: str
) -> dict[str, Any] | None:
    """Load a Group catalogue board, or None. No names or keys are added.

    Args:
        school: Open school database.
        link: Catch-up link row.
        question_key: ``group_engagement_items.question_key``.
    """
    with school._lock:
        row = school.conn.execute(
            """
            SELECT item_json, prompt_kind, live_module
            FROM group_engagement_items
            WHERE class_id = ? AND run_key = ? AND question_key = ?
            """,
            (int(link["class_id"]), str(link["run_key"]), str(question_key)),
        ).fetchone()
    if row is None:
        return None
    kind = str(row["prompt_kind"] or "")
    payload = _loads(row["item_json"])
    if kind != "board" and not uses_board(payload):
        return None
    return {
        "item_json": row["item_json"],
        "prompt_kind": kind,
        "live_module": row["live_module"],
        "payload": payload if isinstance(payload, dict) else {},
    }


def submit_group_catchup_board(
    school: Any,
    token: str,
    student_id: int,
    question_key: str,
    text: Any = "",
) -> dict[str, Any]:
    """Submit a solo Group catch-up board. No live or team rows are touched.

    After the ink copy is saved, ``_write_group_catchup_score_row``
    writes the 1/1 ``source='catchup'`` cap. ``live_group_responses``
    and team rows stay as they were.

    Args:
        school: Open school database.
        token: Catch-up link token. Not logged.
        student_id: Roster id from the catch-up login.
        question_key: ``group_engagement_items.question_key``.
        text: Typed part.
    """
    from catchup_landing import link_still_open

    link = school.get_catchup_link(str(token or ""))
    if link is None or not link_still_open(school, {**link, "class_id": int(link["class_id"])}):
        raise QuestionBoardError(CLOSED_LINE, 409)
    item = _group_catchup_board_item(school, link, str(question_key))
    if item is None:
        raise QuestionBoardError("Question not found", 404)
    typed = _cap_text(text)
    run_key = catchup_group_board_run_key(str(link["run_key"]), str(question_key))
    board_key = f"solo:{int(student_id)}"
    if _copy_is_submitted(school, int(link["class_id"]), run_key, board_key):
        raise QuestionBoardError(LOCKED_LINE, 409)
    rows, seq = _board_rows(school, run_key, board_key)
    copy = compact_saved_copy(rows, seq)
    size = copy_byte_size(copy)
    if size > COPY_CAP_BYTES:
        raise QuestionBoardError(SIZE_LINE, 413)
    try:
        from board_contribution import board_rows_meet_submit_requirements
    except ImportError:
        from lms.board_contribution import board_rows_meet_submit_requirements
    payload = item.get("payload") if isinstance(item.get("payload"), dict) else {}
    mode = answer_with_of(payload) if payload else str(item.get("prompt_kind") or "board")
    if not board_rows_meet_submit_requirements(
        rows,
        board_key,
        seq,
        copy,
        typed_text=typed,
        answer_with=mode,
        include_board_image=False,
    ):
        raise QuestionBoardError(EMPTY_LINE, 400)
    now = _now_stamp(school)
    with school._lock:
        started = _begin_immediate(school)
        try:
            landed = _upsert_copy(
                school,
                class_id=int(link["class_id"]),
                run_key=run_key,
                board_key=board_key,
                strokes_json=copy_json(copy),
                byte_size=size,
                board_seq=seq,
                text=typed,
                submitted_by=int(student_id),
                member_ids=[int(student_id)],
                now=now,
            )
            _finish_write(school, started)
        except QuestionBoardError:
            raise
        except Exception:
            _abort_write(school, started)
            raise
    if landed:
        school._write_group_catchup_score_row(link, int(student_id), str(question_key))
    return {
        "ok": True,
        "status_line": CATCHUP_SUBMITTED_LINE,
        "editing_locked": True,
        "read_only": True,
    }


def read_group_catchup_board(
    school: Any,
    token: str,
    student_id: int,
    question_key: str,
    since: int | None = None,
) -> dict[str, Any]:
    """Solo Group catch-up board. Other students' ink is not included.

    Args:
        school: Open school database.
        token: Catch-up link token. Not logged.
        student_id: Roster id.
        question_key: ``group_engagement_items.question_key``.
        since: Last sequence the phone has applied. Omit for a snapshot.
    """
    from board_ops import fold_one_board
    from catchup_landing import link_still_open

    link = school.get_catchup_link(str(token or ""))
    if link is None or not link_still_open(school, {**link, "class_id": int(link["class_id"])}):
        raise QuestionBoardError(CLOSED_LINE, 409)
    item = _group_catchup_board_item(school, link, str(question_key))
    if item is None:
        raise QuestionBoardError("Question not found", 404)
    payload = item["payload"]
    run_key = catchup_group_board_run_key(str(link["run_key"]), str(question_key))
    board_key = f"solo:{int(student_id)}"
    submitted = _copy_is_submitted(school, int(link["class_id"]), run_key, board_key)
    rows, seq = _board_rows(school, run_key, board_key)
    view = fold_one_board(rows, include_feedback=False)
    phone = _solo_phone(int(student_id))
    return {
        "ok": True,
        "run_key": run_key,
        "board_key": board_key,
        "board_seq": seq,
        "snapshot": since is None,
        "canvas_view": view,
        "read_only": submitted,
        "editing_locked": submitted,
        "group": False,
        "answer_with": answer_with_of(payload),
        "status_line": CATCHUP_SUBMITTED_LINE if submitted else "",
        "image_url": str(payload.get("image_url") or "") if image_is_background(payload) else "",
        "stem": str(payload.get("text") or payload.get("prompt") or ""),
        "submit_ready": True,
        **phone,
    }


def append_group_catchup_board_ops(
    school: Any,
    token: str,
    student_id: int,
    question_key: str,
    ops: list[dict[str, Any]],
    *,
    client_batch_id: str | None = None,
) -> dict[str, Any]:
    """Append ink on this student's Group catch-up board only.

    Args:
        school: Open school database.
        token: Catch-up link token. Not logged.
        student_id: Roster id.
        question_key: ``group_engagement_items.question_key``.
        ops: Client ops.
        client_batch_id: Retry token.
    """
    from catchup_landing import link_still_open
    from formative_live_board import scrub_op

    link = school.get_catchup_link(str(token or ""))
    if link is None or not link_still_open(school, {**link, "class_id": int(link["class_id"])}):
        raise QuestionBoardError(CLOSED_LINE, 409)
    item = _group_catchup_board_item(school, link, str(question_key))
    if item is None:
        raise QuestionBoardError("Question not found", 404)
    run_key = catchup_group_board_run_key(str(link["run_key"]), str(question_key))
    board_key = f"solo:{int(student_id)}"
    if _copy_is_submitted(school, int(link["class_id"]), run_key, board_key):
        raise QuestionBoardError(LOCKED_LINE, 409)
    cleaned = [scrub_op(op) for op in ops if isinstance(op, dict)]
    boards = getattr(school, "boards", None)
    if boards is None:
        raise QuestionBoardError(DOWN_LINE, 503)
    from board_ops import BoardSessionClosed

    try:
        assert_board_run_key(run_key)
        return _append_board_ops_keeping_images(
            school,
            int(link["class_id"]),
            run_key,
            board_key,
            str(int(student_id)),
            cleaned,
            client_batch_id,
        )
    except QuestionBoardError:
        raise
    except BoardSessionClosed as exc:
        raise QuestionBoardError(CLOSED_LINE, 409) from exc
    except Exception as exc:  # noqa: BLE001
        raise QuestionBoardError(DOWN_LINE, 503) from exc


def apply_group_catchup_presence(
    school: Any,
    token: str,
    student_id: int,
    question_key: str,
    body: dict[str, Any],
) -> dict[str, Any]:
    """Store one presence batch on a Group catch-up board.

    The board is ``solo:<id>`` under the ``~cu~g~`` key. Text, equations,
    Clear (``board_wipe``), Undo (``board_unwipe``), and ink are stored
    the same way as an individual catch-up board. Participation and
    score rows are not written. A submitted board is refused. Names
    are not stored.

    Args:
        school: Open school database.
        token: Catch-up link token. Not logged.
        student_id: Roster id.
        question_key: ``group_engagement_items.question_key``.
        body: Presence JSON.
    """
    from board_ops import BoardOpRejected, BoardSessionClosed
    from catchup_landing import link_still_open
    from live_canvas import cursor_color_for

    link = school.get_catchup_link(str(token or ""))
    if link is None or not link_still_open(school, {**link, "class_id": int(link["class_id"])}):
        raise QuestionBoardError(CLOSED_LINE, 409)
    item = _group_catchup_board_item(school, link, str(question_key))
    if item is None:
        raise QuestionBoardError("Question not found", 404)
    run_key = _require_claimed_run(
        body.get("run_key"),
        catchup_group_board_run_key(str(link["run_key"]), str(question_key)),
    )
    board_key = f"solo:{int(student_id)}"
    if _copy_is_submitted(school, int(link["class_id"]), run_key, board_key):
        raise QuestionBoardError(LOCKED_LINE, 409)
    boards = getattr(school, "boards", None)
    if boards is None:
        raise QuestionBoardError(DOWN_LINE, 503)
    who = str(int(student_id))
    color = cursor_color_for(who)
    batch = str(body.get("client_batch_id") or "").strip() or None
    try:
        assert_board_run_key(run_key)
        text_id = str(body.get("text_id") or "").strip()
        equation_id = str(body.get("equation_id") or "").strip()
        op_kind = str(body.get("op") or body.get("type") or "").strip()
        if text_id:
            boards.append_text(
                run_key,
                board_key,
                owner=who,
                name="",
                text_id=text_id,
                text=str(body.get("text") if body.get("text") is not None else ""),
                x=body.get("x"),
                y=body.get("y"),
                color=color,
                team_id=None,
                client_batch_id=batch,
                bold=bool(body.get("bold")) if "bold" in body else None,
                underline=bool(body.get("underline")) if "underline" in body else None,
                script=str(body.get("script") or "").strip() or None,
                size=body.get("size"),
                runs=body.get("runs") if isinstance(body.get("runs"), list) else None,
            )
        elif equation_id:
            boards.append_equation(
                run_key,
                board_key,
                owner=who,
                name="",
                equation_id=equation_id,
                latex=str(body.get("latex") if body.get("latex") is not None else ""),
                x=body.get("x"),
                y=body.get("y"),
                color=color,
                team_id=None,
                client_batch_id=batch,
            )
        elif op_kind == "board_wipe":
            boards.append_wipe(
                run_key,
                board_key,
                owner=who,
                wipe_id=str(body.get("wipe_id") or body.get("id") or ""),
                client_batch_id=batch,
            )
        elif op_kind == "board_unwipe":
            boards.append_unwipe(
                run_key,
                board_key,
                owner=who,
                unwipe_id=str(body.get("unwipe_id") or body.get("id") or ""),
                wipe_id=str(body.get("wipe_id") or body.get("wipe") or ""),
                client_batch_id=batch,
            )
        elif op_kind == "stroke_remove":
            boards.append_remove(
                run_key,
                board_key,
                owner=who,
                stroke_id=str(body.get("stroke_id") or body.get("id") or ""),
                client_batch_id=batch,
            )
        else:
            points = body.get("points") if isinstance(body.get("points"), list) else None
            boards.append_ink(
                run_key,
                board_key,
                owner=who,
                name="",
                color=color,
                team_id=None,
                stroke_id=str(body.get("stroke_id") or "") or None,
                points=points,
                point=body.get("point"),
                ended=bool(body.get("ended")),
                batched=isinstance(points, list),
                x=body.get("x"),
                y=body.get("y"),
                client_batch_id=batch,
            )
    except BoardSessionClosed as exc:
        if getattr(exc, "submitted", False):
            raise QuestionBoardError(LOCKED_LINE, 409) from exc
        raise QuestionBoardError(CLOSED_LINE, 409) from exc
    except BoardOpRejected as exc:
        raise QuestionBoardError("That stroke is not yours.", 403) from exc
    except QuestionBoardError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise QuestionBoardError(DOWN_LINE, 503) from exc
    return _presence_delta(school, run_key, board_key, body.get("since"))


def _solo_phone(student_id: int) -> dict[str, Any]:
    """Viewer id and a nameless colour chip for one solo phone.

    Args:
        student_id: Roster id.
    """
    from live_canvas import cursor_color_for

    who = str(int(student_id))
    return {
        "viewer_id": int(student_id),
        "formative": {
            "members": [{"id": who, "name": "", "color": cursor_color_for(who)}],
            "always_show_names": False,
        },
    }


def read_catchup_board(
    school: Any,
    token: str,
    student_id: int,
    item_id: int,
    since: int | None = None,
) -> dict[str, Any]:
    """Solo catch-up board, or the saved live drawing when one exists.

    Args:
        school: Open school database.
        token: Catch-up link token. Not logged.
        student_id: Roster id.
        item_id: ``participation_items.id``.
        since: Last sequence the phone has applied. Omit for a snapshot.
    """
    from board_ops import fold_one_board
    from catchup_landing import link_still_open

    link = school.get_catchup_link(str(token or ""))
    if link is None:
        raise QuestionBoardError("Question not found", 404)
    with school._lock:
        item = school.conn.execute(
            """
            SELECT * FROM participation_items
            WHERE id = ? AND class_id = ? AND run_key = ?
            """,
            (int(item_id), int(link["class_id"]), str(link["run_key"])),
        ).fetchone()
        existing = None
        if item is not None:
            existing = school.conn.execute(
                """
                SELECT source, answer_json FROM participation_answers
                WHERE class_id = ? AND run_key = ? AND question_key = ? AND student_id = ?
                """,
                (
                    int(link["class_id"]),
                    str(link["run_key"]),
                    str(item["question_key"]),
                    int(student_id),
                ),
            ).fetchone()
    if item is None:
        raise QuestionBoardError("Question not found", 404)
    open_link = link_still_open(school, {**dict(link), "class_id": int(link["class_id"])})
    live = existing is not None and str(existing["source"] or "") == "live"
    if live:
        pointer = _loads(existing["answer_json"])
        copy_run = str(pointer.get("copy_run_key") or "")
        copy_board = str(pointer.get("copy_board_key") or "")
        with school._lock:
            copy = school.conn.execute(
                """
                SELECT strokes_json, text, feedback_text FROM board_answer_copies
                WHERE class_id = ? AND run_key = ? AND board_key = ?
                """,
                (int(link["class_id"]), copy_run, copy_board),
            ).fetchone()
        view = _loads(copy["strokes_json"]) if copy is not None else {"strokes": [], "texts": []}
        return {
            "ok": True,
            "read_only": True,
            "snapshot": True,
            "canvas_view": view,
            "text": str(pointer.get("text") or ""),
            "feedback": str(copy["feedback_text"] or "") if copy is not None else "",
            "status_line": "",
            "run_key": copy_run,
            "board_key": f"solo:{int(student_id)}",
            **_solo_phone(int(student_id)),
        }
    run_key = catchup_run_key(str(link["run_key"]), int(item_id))
    board_key = f"solo:{int(student_id)}"
    if not open_link:
        with school._lock:
            copy = school.conn.execute(
                """
                SELECT strokes_json, text, feedback_text, submitted_at FROM board_answer_copies
                WHERE class_id = ? AND run_key = ? AND board_key = ?
                """,
                (int(link["class_id"]), run_key, board_key),
            ).fetchone()
        view = _loads(copy["strokes_json"]) if copy is not None else {"strokes": [], "texts": []}
        submitted = copy is not None and str(copy["submitted_at"] or "").strip()
        return {
            "ok": True,
            "read_only": True,
            "editing_locked": True,
            "snapshot": True,
            "canvas_view": view,
            "text": str(copy["text"] or "") if copy is not None else "",
            "feedback": str(copy["feedback_text"] or "") if copy is not None else "",
            "status_line": CATCHUP_SUBMITTED_LINE if submitted else "",
            "run_key": run_key,
            "board_key": board_key,
            **_solo_phone(int(student_id)),
        }
    rows, seq = _board_rows(school, run_key, board_key)
    with school._lock:
        copy = school.conn.execute(
            """
            SELECT text, submitted_at, feedback_text FROM board_answer_copies
            WHERE class_id = ? AND run_key = ? AND board_key = ?
            """,
            (int(link["class_id"]), run_key, board_key),
        ).fetchone()
    submitted = copy is not None and str(copy["submitted_at"] or "").strip()
    view = fold_one_board(rows, include_feedback=False)
    body = {
        "ok": True,
        "read_only": bool(submitted),
        "editing_locked": bool(submitted),
        "snapshot": True,
        "canvas_view": view,
        "board_seq": seq,
        "text": str(copy["text"] or "") if submitted else "",
        "feedback": str(copy["feedback_text"] or "") if copy is not None else "",
        "status_line": CATCHUP_SUBMITTED_LINE if submitted else "",
        "run_key": run_key,
        "board_key": board_key,
        **_solo_phone(int(student_id)),
    }
    if since is not None:
        body.update(_since_view(school, run_key, board_key, int(since), view))
    return body


def append_catchup_board_ops(
    school: Any,
    token: str,
    student_id: int,
    item_id: int,
    ops: list[dict[str, Any]],
    *,
    client_batch_id: str | None = None,
) -> dict[str, Any]:
    """Append ink on this student's catch-up board only.

    The key is forced to ``solo:<id>`` under ``<link>~cu~q<item id>``.
    A closed link stores nothing.

    Args:
        school: Open school database.
        token: Catch-up link token. Not logged.
        student_id: Roster id.
        item_id: ``participation_items.id``.
        ops: Client ops.
        client_batch_id: Retry token.
    """
    from catchup_landing import link_still_open
    from formative_live_board import scrub_op

    link = school.get_catchup_link(str(token or ""))
    if link is None or not link_still_open(school, {**link, "class_id": int(link["class_id"])}):
        raise QuestionBoardError(CLOSED_LINE, 409)
    with school._lock:
        item = school.conn.execute(
            """
            SELECT question_key FROM participation_items
            WHERE id = ? AND class_id = ? AND run_key = ?
            """,
            (int(item_id), int(link["class_id"]), str(link["run_key"])),
        ).fetchone()
        existing = None
        if item is not None:
            existing = school.conn.execute(
                """
                SELECT source FROM participation_answers
                WHERE class_id = ? AND run_key = ? AND question_key = ? AND student_id = ?
                """,
                (
                    int(link["class_id"]),
                    str(link["run_key"]),
                    str(item["question_key"]),
                    int(student_id),
                ),
            ).fetchone()
    if existing is not None and str(existing["source"] or "") == "live":
        raise QuestionBoardError("That answer was saved in class.", 409)
    run_key = catchup_run_key(str(link["run_key"]), int(item_id))
    board_key = f"solo:{int(student_id)}"
    if _copy_is_submitted(school, int(link["class_id"]), run_key, board_key):
        raise QuestionBoardError(LOCKED_LINE, 409)
    cleaned = [scrub_op(op) for op in ops if isinstance(op, dict)]
    boards = getattr(school, "boards", None)
    if boards is None:
        raise QuestionBoardError(DOWN_LINE, 503)
    from board_ops import BoardSessionClosed

    try:
        assert_board_run_key(run_key)
        return _append_board_ops_keeping_images(
            school,
            int(link["class_id"]),
            run_key,
            board_key,
            str(int(student_id)),
            cleaned,
            client_batch_id,
        )
    except QuestionBoardError:
        raise
    except BoardSessionClosed as exc:
        if getattr(exc, "submitted", False):
            raise QuestionBoardError(LOCKED_LINE, 409) from exc
        raise QuestionBoardError(CLOSED_LINE, 409) from exc
    except Exception as exc:  # noqa: BLE001
        raise QuestionBoardError(DOWN_LINE, 503) from exc


def apply_catchup_presence(
    school: Any,
    token: str,
    student_id: int,
    item_id: int,
    body: dict[str, Any],
) -> dict[str, Any]:
    """Store one presence batch on a catch-up board.

    The board is ``solo:<id>`` under the ``~cu`` key. Text, equations,
    Clear (``board_wipe``), Undo (``board_unwipe``), and ink are stored
    the same way as a live question board. A live answer and
    participation rows are left untouched. A submitted board is
    refused. Names are not stored.

    Args:
        school: Open school database.
        token: Catch-up link token. Not logged.
        student_id: Roster id.
        item_id: ``participation_items.id``.
        body: Presence JSON.
    """
    from board_ops import BoardOpRejected, BoardSessionClosed
    from catchup_landing import link_still_open
    from live_canvas import cursor_color_for

    link = school.get_catchup_link(str(token or ""))
    if link is None or not link_still_open(school, {**link, "class_id": int(link["class_id"])}):
        raise QuestionBoardError(CLOSED_LINE, 409)
    with school._lock:
        item = school.conn.execute(
            """
            SELECT question_key FROM participation_items
            WHERE id = ? AND class_id = ? AND run_key = ?
            """,
            (int(item_id), int(link["class_id"]), str(link["run_key"])),
        ).fetchone()
        existing = None
        if item is not None:
            existing = school.conn.execute(
                """
                SELECT source FROM participation_answers
                WHERE class_id = ? AND run_key = ? AND question_key = ? AND student_id = ?
                """,
                (
                    int(link["class_id"]),
                    str(link["run_key"]),
                    str(item["question_key"]),
                    int(student_id),
                ),
            ).fetchone()
    if item is None:
        raise QuestionBoardError("Question not found", 404)
    if existing is not None and str(existing["source"] or "") == "live":
        raise QuestionBoardError("That answer was saved in class.", 409)
    run_key = _require_claimed_run(
        body.get("run_key"), catchup_run_key(str(link["run_key"]), int(item_id))
    )
    board_key = f"solo:{int(student_id)}"
    boards = getattr(school, "boards", None)
    if boards is None:
        raise QuestionBoardError(DOWN_LINE, 503)
    who = str(int(student_id))
    color = cursor_color_for(who)
    batch = str(body.get("client_batch_id") or "").strip() or None
    try:
        assert_board_run_key(run_key)
        text_id = str(body.get("text_id") or "").strip()
        equation_id = str(body.get("equation_id") or "").strip()
        op_kind = str(body.get("op") or body.get("type") or "").strip()
        if text_id:
            boards.append_text(
                run_key,
                board_key,
                owner=who,
                name="",
                text_id=text_id,
                text=str(body.get("text") if body.get("text") is not None else ""),
                x=body.get("x"),
                y=body.get("y"),
                color=color,
                team_id=None,
                client_batch_id=batch,
                bold=bool(body.get("bold")) if "bold" in body else None,
                underline=bool(body.get("underline")) if "underline" in body else None,
                script=str(body.get("script") or "").strip() or None,
                size=body.get("size"),
                runs=body.get("runs") if isinstance(body.get("runs"), list) else None,
            )
        elif equation_id:
            boards.append_equation(
                run_key,
                board_key,
                owner=who,
                name="",
                equation_id=equation_id,
                latex=str(body.get("latex") if body.get("latex") is not None else ""),
                x=body.get("x"),
                y=body.get("y"),
                color=color,
                team_id=None,
                client_batch_id=batch,
            )
        elif op_kind == "board_wipe":
            boards.append_wipe(
                run_key,
                board_key,
                owner=who,
                wipe_id=str(body.get("wipe_id") or body.get("id") or ""),
                client_batch_id=batch,
            )
        elif op_kind == "board_unwipe":
            boards.append_unwipe(
                run_key,
                board_key,
                owner=who,
                unwipe_id=str(body.get("unwipe_id") or body.get("id") or ""),
                wipe_id=str(body.get("wipe_id") or body.get("wipe") or ""),
                client_batch_id=batch,
            )
        elif op_kind == "stroke_remove":
            boards.append_remove(
                run_key,
                board_key,
                owner=who,
                stroke_id=str(body.get("stroke_id") or body.get("id") or ""),
                client_batch_id=batch,
            )
        else:
            points = body.get("points") if isinstance(body.get("points"), list) else None
            boards.append_ink(
                run_key,
                board_key,
                owner=who,
                name="",
                color=color,
                team_id=None,
                stroke_id=str(body.get("stroke_id") or "") or None,
                points=points,
                point=body.get("point"),
                ended=bool(body.get("ended")),
                batched=isinstance(points, list),
                x=body.get("x"),
                y=body.get("y"),
                client_batch_id=batch,
            )
    except BoardSessionClosed as exc:
        if getattr(exc, "submitted", False):
            raise QuestionBoardError(LOCKED_LINE, 409) from exc
        raise QuestionBoardError(CLOSED_LINE, 409) from exc
    except BoardOpRejected as exc:
        raise QuestionBoardError("That stroke is not yours.", 403) from exc
    except QuestionBoardError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise QuestionBoardError(DOWN_LINE, 503) from exc
    return _presence_delta(school, run_key, board_key, body.get("since"))


def copy_group_participation(school: Any, session_id: int) -> None:
    """Copy group board-poll answers into participation. Caller holds the lock.

    Individual board answers already receive their response pointer in the
    End INSERT. This adds group-shared board polls, which End used to skip,
    and copies the live response pointer onto any individual board row that
    still needs it.

    Args:
        school: Open school database.
        session_id: ``live_class_sessions.id``.
    """
    session = school.conn.execute(
        "SELECT * FROM live_class_sessions WHERE id = ?",
        (int(session_id),),
    ).fetchone()
    if session is None:
        return
    run_key = str(session["run_key"] or "")
    if not run_key:
        return
    class_id = int(session["class_id"])
    module = ""
    try:
        teacher = json.loads(session["teacher_state_json"] or "{}")
    except (TypeError, ValueError):
        teacher = {}
    if isinstance(teacher, dict):
        module = str(teacher.get("live_module") or "")
    now = _now_stamp(school)
    school.conn.execute(
        """
        INSERT OR IGNORE INTO participation_items (
            class_id, run_key, live_module, live_slot, question_key, item_json,
            prompt_kind, offered_at
        )
        SELECT ?, ?, ?, ?, 'item:' || i.placement_key,
               CASE WHEN TRIM(COALESCE(pr.payload, '')) NOT IN ('', '{}')
                    THEN pr.payload ELSE i.item_json END,
               COALESCE(pr.kind, ''), COALESCE(i.published_at, ?)
        FROM live_session_items i
        LEFT JOIN live_session_prompts pr ON pr.id = i.prompt_id
        WHERE i.live_session_id = ? AND i.published_at IS NOT NULL
          AND i.response_mode = 'group_shared'
          AND (
            CASE WHEN json_valid(pr.payload)
                 THEN json_extract(pr.payload, '$.answer_with')
            END IN ('board', 'both')
            OR CASE WHEN json_valid(i.item_json)
                    THEN json_extract(i.item_json, '$.answer_with')
            END IN ('board', 'both')
          )
          AND EXISTS (
            SELECT 1 FROM live_session_responses r
            WHERE r.prompt_id = i.prompt_id AND r.student_id IS NOT NULL
          )
        """,
        (
            class_id,
            run_key,
            module,
            str(teacher.get("live_slot") or "") if isinstance(teacher, dict) else "",
            now,
            int(session_id),
        ),
    )
    school.conn.execute(
        """
        INSERT OR IGNORE INTO participation_answers (
            class_id, run_key, live_module, question_key, student_id, source,
            answer_json, answered_at
        )
        SELECT ?, ?, ?, 'item:' || i.placement_key, r.student_id, 'live',
               CASE WHEN json_valid(r.response_json) THEN r.response_json ELSE '{}' END,
               r.updated_at
        FROM live_session_responses r
        INNER JOIN live_session_items i ON i.prompt_id = r.prompt_id
        LEFT JOIN live_session_prompts pr ON pr.id = i.prompt_id
        WHERE i.live_session_id = ? AND r.student_id IS NOT NULL
          AND i.response_mode = 'group_shared'
          AND (
            CASE WHEN json_valid(pr.payload)
                 THEN json_extract(pr.payload, '$.answer_with')
            END IN ('board', 'both')
            OR CASE WHEN json_valid(i.item_json)
                    THEN json_extract(i.item_json, '$.answer_with')
            END IN ('board', 'both')
          )
          AND NOT EXISTS (
            SELECT 1 FROM live_question_skips s
            WHERE s.live_session_id = i.live_session_id
              AND s.student_id = r.student_id
              AND s.question_key = ('item:' || i.placement_key)
          )
        """,
        (class_id, run_key, module, int(session_id)),
    )
    school.conn.execute(
        """
        UPDATE participation_answers
        SET answer_json = (
            SELECT CASE WHEN json_valid(r.response_json) THEN r.response_json ELSE '{}' END
            FROM live_session_responses r
            INNER JOIN live_session_items i ON i.prompt_id = r.prompt_id
            LEFT JOIN live_session_prompts pr ON pr.id = i.prompt_id
            WHERE i.live_session_id = ?
              AND r.student_id = participation_answers.student_id
              AND ('item:' || i.placement_key) = participation_answers.question_key
              AND (
                CASE WHEN json_valid(pr.payload)
                     THEN json_extract(pr.payload, '$.answer_with')
                END IN ('board', 'both')
                OR CASE WHEN json_valid(i.item_json)
                        THEN json_extract(i.item_json, '$.answer_with')
                END IN ('board', 'both')
              )
            LIMIT 1
        )
        WHERE class_id = ? AND run_key = ? AND source = 'live'
          AND EXISTS (
            SELECT 1
            FROM live_session_responses r
            INNER JOIN live_session_items i ON i.prompt_id = r.prompt_id
            LEFT JOIN live_session_prompts pr ON pr.id = i.prompt_id
            WHERE i.live_session_id = ?
              AND r.student_id = participation_answers.student_id
              AND ('item:' || i.placement_key) = participation_answers.question_key
              AND (
                CASE WHEN json_valid(pr.payload)
                     THEN json_extract(pr.payload, '$.answer_with')
                END IN ('board', 'both')
                OR CASE WHEN json_valid(i.item_json)
                        THEN json_extract(i.item_json, '$.answer_with')
                END IN ('board', 'both')
              )
          AND NOT EXISTS (
            SELECT 1 FROM live_question_skips s
            WHERE s.live_session_id = i.live_session_id
              AND s.student_id = r.student_id
              AND s.question_key = ('item:' || i.placement_key)
          )
          )
        """,
        (int(session_id), class_id, run_key, int(session_id)),
    )


def drop_unreferenced_copies(school: Any) -> None:
    """Delete submitted copies nothing still points at.

    Used after the snapshot retention prune. A copy stays while a live
    response, a snapshot, or a participation row names its run key.

    Args:
        school: Open school database.
    """
    with school._lock:
        school.conn.execute(
            """
            DELETE FROM board_answer_copies
            WHERE submitted_at IS NOT NULL
              AND NOT EXISTS (
                SELECT 1 FROM live_session_responses r
                WHERE r.response_json LIKE '%' || board_answer_copies.run_key || '%'
              )
              AND NOT EXISTS (
                SELECT 1 FROM live_result_snapshots s
                WHERE s.class_id = board_answer_copies.class_id
                  AND s.answer_json LIKE '%' || board_answer_copies.run_key || '%'
              )
              AND NOT EXISTS (
                SELECT 1 FROM participation_answers a
                WHERE a.class_id = board_answer_copies.class_id
                  AND a.answer_json LIKE '%' || board_answer_copies.run_key || '%'
              )
            """
        )


def _cap_feedback(raw: Any) -> str:
    """Return a teacher note, or refuse anything over 500 characters.

    Args:
        raw: Note from the teacher panel.

    Raises:
        QuestionBoardError: The note is longer than 500 characters.
    """
    text = str(raw or "")
    if len(text) > FEEDBACK_CAP:
        raise QuestionBoardError(TEXT_LINE, 400)
    return text


def save_copy_feedback(
    school: Any, class_id: int, run_key: str, board_key: str, text: Any
) -> dict[str, Any]:
    """Store one teacher note on the compact copy for a board.

    The drawing is unchanged. A missing copy gets an empty stroke row so
    the note has a place to live. End keeps that row. Quit still deletes it.

    Args:
        school: Open school database.
        class_id: Game-show ``classes.id``.
        run_key: Question or catch-up copy run key.
        board_key: ``solo:`` or ``team:`` key.
        text: Teacher note. Empty clears it.
    """
    note = _cap_feedback(text)
    key = str(board_key or "")
    if not key.startswith(("solo:", "team:")):
        raise QuestionBoardError("Question not found", 404)
    try:
        assert_board_run_key(run_key)
    except ValueError as exc:
        raise QuestionBoardError("Question not found", 404) from exc
    now = _now_stamp(school)
    with school._lock:
        row = school.conn.execute(
            """
            SELECT id FROM board_answer_copies
            WHERE class_id = ? AND run_key = ? AND board_key = ?
            """,
            (int(class_id), str(run_key), key),
        ).fetchone()
        if row is None:
            school.conn.execute(
                """
                INSERT INTO board_answer_copies (
                    class_id, run_key, board_key, strokes_json, byte_size, board_seq,
                    text, draft_text, submitted_by, member_ids_json, submitted_at,
                    updated_at, feedback_text
                ) VALUES (?, ?, ?, '{}', 2, 0, '', '', NULL, '[]', NULL, ?, ?)
                """,
                (int(class_id), str(run_key), key, now, note),
            )
        else:
            school.conn.execute(
                """
                UPDATE board_answer_copies
                SET feedback_text = ?, updated_at = ?
                WHERE id = ?
                """,
                (note, now, int(row["id"])),
            )
        if school.conn.in_transaction:
            school.conn.commit()
    return {"ok": True, "feedback": note}


def student_live_feedback(
    school: Any, session_id: int, prompt_id: int, student_id: int
) -> str:
    """Teacher note for the board this student is on, or empty.

    Args:
        school: Open school database.
        session_id: ``live_class_sessions.id``.
        prompt_id: ``live_session_prompts.id``.
        student_id: Roster id.
    """
    try:
        session, base = _session_base(school, int(session_id))
        _prompt, item = _question_item(school, int(session_id), int(prompt_id))
        board_key, _group = _resolve_board_key(
            school, int(session_id), int(student_id), item
        )
    except QuestionBoardError:
        return ""
    run_key = question_run_key(base, int(prompt_id))
    with school._lock:
        row = school.conn.execute(
            """
            SELECT feedback_text FROM board_answer_copies
            WHERE class_id = ? AND run_key = ? AND board_key = ?
            """,
            (int(session["class_id"]), run_key, board_key),
        ).fetchone()
    if row is None:
        return ""
    return str(row["feedback_text"] or "")


def _archive_tile(
    school: Any,
    *,
    class_id: int,
    copy_run: str,
    board_key: str,
    names: dict[int, str],
    source: str,
) -> dict[str, Any] | None:
    """One read-only gallery tile from a stored copy.

    Args:
        school: Open school database.
        class_id: Game-show ``classes.id``.
        copy_run: Run key of the copy.
        board_key: ``solo:`` or ``team:`` key.
        names: Roster id to codename.
        source: ``live`` or ``catchup``.
    """
    with school._lock:
        row = school.conn.execute(
            """
            SELECT * FROM board_answer_copies
            WHERE class_id = ? AND run_key = ? AND board_key = ?
            """,
            (int(class_id), str(copy_run), str(board_key)),
        ).fetchone()
    if row is None:
        return None
    view = _loads(row["strokes_json"])
    if "strokes" not in view:
        view = {"strokes": [], "texts": []}
    label = ""
    student_ids: list[int] = []
    if str(board_key).startswith("solo:"):
        try:
            sid = int(str(board_key).split(":", 1)[1])
        except (TypeError, ValueError):
            sid = 0
        if sid:
            student_ids = [sid]
            label = names.get(sid, "")
    else:
        try:
            members = json.loads(row["member_ids_json"] or "[]")
        except (TypeError, ValueError):
            members = []
        if isinstance(members, list):
            for sid in members:
                try:
                    student_ids.append(int(sid))
                except (TypeError, ValueError):
                    continue
        label = ", ".join(names.get(sid, "") for sid in student_ids if names.get(sid, ""))
    gallery_key = f"{copy_run}|{board_key}"
    return {
        "board_key": gallery_key,
        "copy_run_key": str(copy_run),
        "copy_board_key": str(board_key),
        "name": label,
        "away": False,
        "drawing": False,
        "status": "Submitted" if str(row["submitted_at"] or "").strip() else "Drawing",
        "text": str(row["text"] or ""),
        "feedback": str(row["feedback_text"] or ""),
        "source": source,
        "student_ids": student_ids,
        "board_seq": int(row["board_seq"] or 0),
        "snapshot": True,
        "ops": [],
        "canvas_view": view,
        "team_sort_order": None,
        "team_label": "",
    }


def lesson_submission_gallery(
    school: Any, class_id: int, run_key: str, question_key: str
) -> dict[str, Any]:
    """Submitted boards for one class question, including catch-up copies.

    Tiles use the live gallery shape so ``mountTeacherGrid`` can paint
    them. The drawing is the compact copy, not a raster image.

    Args:
        school: Open school database.
        class_id: Game-show ``classes.id``.
        run_key: Participation run key, with no ``~q`` suffix.
        question_key: ``item:`` key.
    """
    key = str(run_key or "").strip()
    qkey = str(question_key or "").strip()
    with school._lock:
        item = school.conn.execute(
            """
            SELECT id, item_json FROM participation_items
            WHERE class_id = ? AND run_key = ? AND question_key = ?
            """,
            (int(class_id), key, qkey),
        ).fetchone()
        answers = []
        if item is not None:
            answers = school.conn.execute(
                """
                SELECT student_id, source, answer_json FROM participation_answers
                WHERE class_id = ? AND run_key = ? AND question_key = ?
                """,
                (int(class_id), key, qkey),
            ).fetchall()
    if item is None:
        raise QuestionBoardError("Question not found", 404)
    payload = _loads(item["item_json"])
    if not uses_board(payload):
        raise QuestionBoardError("This question does not use a board.", 400)
    names = school._student_display_names(int(class_id))
    seen: set[tuple[str, str]] = set()
    tiles: list[dict[str, Any]] = []
    for answer in answers:
        pointer = _loads(answer["answer_json"])
        copy_run = str(pointer.get("copy_run_key") or "")
        copy_board = str(pointer.get("copy_board_key") or pointer.get("board_key") or "")
        if not copy_run or not copy_board:
            continue
        pair = (copy_run, copy_board)
        if pair in seen:
            continue
        seen.add(pair)
        tile = _archive_tile(
            school,
            class_id=int(class_id),
            copy_run=copy_run,
            board_key=copy_board,
            names=names,
            source=str(answer["source"] or ""),
        )
        if tile is not None:
            tiles.append(tile)
    stem = str(payload.get("text") or payload.get("prompt") or "").strip()
    return {
        "ok": True,
        "visible": True,
        "ended": False,
        "archive": True,
        "read_only": True,
        "run_key": key,
        "question_key": qkey,
        "context": stem,
        "summary": f"{len(tiles)} submitted",
        "tiles": tiles,
        "projected_board": "",
        "projected_all": False,
    }


def lesson_submission_board(
    school: Any, class_id: int, gallery_key: str
) -> dict[str, Any]:
    """One stored board for the Lesson Slides side panel.

    Args:
        school: Open school database.
        class_id: Game-show ``classes.id``.
        gallery_key: ``<copy run key>|<board key>`` from the tile.
    """
    token = str(gallery_key or "")
    if "|" not in token:
        raise QuestionBoardError("Question not found", 404)
    copy_run, board_key = token.split("|", 1)
    names = school._student_display_names(int(class_id))
    tile = _archive_tile(
        school,
        class_id=int(class_id),
        copy_run=copy_run,
        board_key=board_key,
        names=names,
        source="",
    )
    if tile is None:
        raise QuestionBoardError("Question not found", 404)
    return {
        "ok": True,
        "read_only": True,
        "snapshot": True,
        "board_key": tile["board_key"],
        "name": tile["name"],
        "run_key": copy_run,
        "board_seq": tile["board_seq"],
        "canvas_view": tile["canvas_view"],
        "feedback": tile["feedback"],
        "ops": [],
    }


def split_gallery_key(raw: str) -> tuple[str, str]:
    """Split a Lesson Slides tile key into copy run key and board key.

    Args:
        raw: ``<copy run key>|<board key>``.

    Returns:
        ``(copy_run_key, board_key)``.

    Raises:
        QuestionBoardError: The key is not a stored board.
    """
    token = str(raw or "")
    if "|" not in token:
        raise QuestionBoardError("Question not found", 404)
    copy_run, board_key = token.split("|", 1)
    if not copy_run or not board_key.startswith(("solo:", "team:")):
        raise QuestionBoardError("Question not found", 404)
    return copy_run, board_key
