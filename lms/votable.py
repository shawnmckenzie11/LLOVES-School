"""Per-question votable flag for Poll and Show Your Work (MCK-551).

The flag only marks a question for a later vote. It does not score,
change participation, or store votes. Turning it on or off after
students have answered copies the question. The original row keeps
the old flag and the answers.
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime
from typing import Any

_TRUE = {"1", "true", "yes", "on"}
_FALSE = {"0", "false", "no", "off"}


def parse_votable(body: dict[str, Any]) -> bool | None:
    """Read ``votable`` when the body includes it.

    Args:
        body: JSON from Add New or the question editor.

    Returns:
        ``None`` when the key is omitted. Otherwise the boolean.

    Raises:
        ValueError: The key is present and is not a boolean.
    """
    if "votable" not in body:
        return None
    raw = body.get("votable")
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        return bool(int(raw))
    token = str(raw or "").strip().lower()
    if token in _TRUE:
        return True
    if token in _FALSE:
        return False
    raise ValueError("votable must be true or false")


def accepts_votable(kind: str, answer_with: str | None = None) -> bool:
    """True for a Poll or a Show Your Work question.

    Show Your Work is stored as a poll whose ``answer_with`` is ``board``
    or ``both``. A text poll uses ``text``.

    Args:
        kind: Question type token.
        answer_with: How students answer a poll.
    """
    token = str(kind or "").strip().lower()
    if token in {"show_your_work", "whiteboard"}:
        return True
    if token != "poll":
        return False
    mode = str(answer_with or "text").strip().lower()
    return mode in {"", "text", "board", "both"}


def stored_votable(school: Any, question_id: int) -> bool:
    """Return the column flag for one bank question.

    Args:
        school: School database.
        question_id: ``questions.id``.
    """
    with school._lock:
        row = school.conn.execute(
            "SELECT votable FROM questions WHERE id = ?",
            (int(question_id),),
        ).fetchone()
    if row is None:
        return False
    try:
        return bool(int(row["votable"] or 0))
    except (KeyError, TypeError, ValueError):
        return False


def question_has_answers(school: Any, question_id: int) -> bool:
    """True when any student answer is still attached to this question.

    Answers stay on the placement key (``item:<placement>``) and on the
    live prompt for that placement. A copied question has a new key, so
    those rows do not move.

    Args:
        school: School database.
        question_id: ``questions.id`` stored as ``source_question_id``.
    """
    qid = int(question_id)
    with school._lock:
        row = school.conn.execute(
            """
            SELECT
              (
                SELECT COUNT(*) FROM participation_answers
                WHERE question_key IN (
                  SELECT 'item:' || placement_key
                  FROM class_live_playlist_placements
                  WHERE source_question_id = ?
                )
              )
              +
              (
                SELECT COUNT(*) FROM live_session_responses r
                JOIN live_session_items i ON i.prompt_id = r.prompt_id
                WHERE i.placement_key IN (
                  SELECT placement_key FROM class_live_playlist_placements
                  WHERE source_question_id = ?
                )
              ) AS n
            """,
            (qid, qid),
        ).fetchone()
    return int(row["n"] or 0) > 0


def set_votable_column(
    school: Any, library_id: int, question_id: int, flag: bool
) -> None:
    """Write ``questions.votable`` for one library question.

    Args:
        school: School database.
        library_id: ``content_libraries.id``.
        question_id: ``questions.id``.
        flag: Stored as 1 or 0.
    """
    with school._lock:
        school.conn.execute(
            """
            UPDATE questions
            SET votable = ?
            WHERE id = ?
              AND bank_id IN (
                SELECT id FROM question_banks WHERE library_id = ?
              )
            """,
            (1 if flag else 0, int(question_id), int(library_id)),
        )
        school.conn.commit()


def _stamp() -> str:
    """Local ISO timestamp without microseconds, matching school rows."""
    return datetime.now().replace(microsecond=0).isoformat()


def _load_json(raw: Any) -> dict[str, Any]:
    """Parse a stored JSON object. Bad text becomes an empty object."""
    try:
        parsed = json.loads(raw or "{}")
    except (TypeError, json.JSONDecodeError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def rewrite_placement_flags(school: Any, question_id: int, flag: bool) -> None:
    """Set ``votable`` on placements that still point at this question.

    Used when the question has no answers, so the same row can change.
    Live copies of those placements are updated too.

    Args:
        school: School database.
        question_id: ``questions.id``.
        flag: New flag.
    """
    qid = int(question_id)
    with school._lock:
        rows = school.conn.execute(
            """
            SELECT id, class_id, placement_key, item_json
            FROM class_live_playlist_placements
            WHERE source_question_id = ?
            """,
            (qid,),
        ).fetchall()
        class_ids: set[int] = set()
        for row in rows:
            item = _load_json(row["item_json"])
            item["votable"] = bool(flag)
            school.conn.execute(
                "UPDATE class_live_playlist_placements SET item_json = ? WHERE id = ?",
                (json.dumps(item), int(row["id"])),
            )
            _stamp_live_item(school, str(row["placement_key"] or ""), bool(flag))
            class_ids.add(int(row["class_id"]))
        school.conn.commit()
    for class_id in class_ids:
        school.invalidate_live_metadata_cache(class_id=class_id)


def _stamp_live_item(school: Any, placement_key: str, flag: bool) -> None:
    """Write the flag onto live items that share one placement key.

    Caller holds ``school._lock``.

    Args:
        school: School database.
        placement_key: Playlist placement key.
        flag: New flag.
    """
    key = str(placement_key or "").strip()
    if not key:
        return
    rows = school.conn.execute(
        "SELECT id, item_json FROM live_session_items WHERE placement_key = ?",
        (key,),
    ).fetchall()
    for row in rows:
        item = _load_json(row["item_json"])
        item["votable"] = bool(flag)
        school.conn.execute(
            "UPDATE live_session_items SET item_json = ? WHERE id = ?",
            (json.dumps(item), int(row["id"])),
        )


def copy_answered_question(
    school: Any,
    *,
    library_id: int,
    question_id: int,
    payload: dict[str, Any],
    title: str,
    flag: bool,
    class_id: int | None,
) -> int:
    """Insert a new question with ``flag`` and leave the original in place.

    Placements in ``class_id`` are copied onto the new question with new
    keys. Answers stay on the original keys. Other classes are not given
    a second card.

    Args:
        school: School database.
        library_id: ``content_libraries.id``.
        question_id: Original ``questions.id``.
        payload: Editor payload for the new row, including the new flag.
        title: Short title for the new row.
        flag: Votable value stored on the copy.
        class_id: Class whose deck gains the new card. ``None`` copies
            only the bank row.

    Returns:
        New ``questions.id``.
    """
    stored = dict(payload)
    stored["votable"] = bool(flag)
    with school._lock:
        row = school.conn.execute(
            """
            SELECT q.bank_id, q.item_type, q.live_response_mode,
                   q.live_show_results, q.live_points, q.bank_scope
            FROM questions q
            JOIN question_banks b ON b.id = q.bank_id
            WHERE q.id = ? AND b.library_id = ?
            """,
            (int(question_id), int(library_id)),
        ).fetchone()
        if row is None:
            raise KeyError(f"question {question_id}")
        cur = school.conn.execute(
            """
            INSERT INTO questions (
                bank_id, import_key, item_type, title, payload_json, created_at,
                live_response_mode, live_show_results, live_points, bank_scope,
                votable
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                int(row["bank_id"]),
                f"staff-q-{uuid.uuid4().hex}",
                str(row["item_type"] or ""),
                (str(title or "Question")[:120] or "Question"),
                json.dumps(stored),
                _stamp(),
                row["live_response_mode"],
                row["live_show_results"],
                row["live_points"],
                row["bank_scope"],
                1 if flag else 0,
            ),
        )
        new_id = int(cur.lastrowid)
        if class_id not in (None, ""):
            _copy_class_placements(
                school,
                int(class_id),
                int(question_id),
                new_id,
                bool(flag),
            )
        school.conn.commit()
    school.invalidate_module_bank_mc_cache(int(library_id))
    if class_id not in (None, ""):
        school.invalidate_live_metadata_cache(class_id=int(class_id))
    return new_id


def _copy_class_placements(
    school: Any,
    class_id: int,
    old_question_id: int,
    new_question_id: int,
    flag: bool,
) -> None:
    """Copy one class's placements onto a new question. Caller holds the lock.

    Args:
        school: School database.
        class_id: Game-show ``classes.id``.
        old_question_id: Original ``questions.id``.
        new_question_id: Copied ``questions.id``.
        flag: Flag stored on the new cards.
    """
    rows = school.conn.execute(
        """
        SELECT module, slot, page_number, stage, sort_order, item_json
        FROM class_live_playlist_placements
        WHERE class_id = ? AND source_question_id = ?
        ORDER BY id
        """,
        (int(class_id), int(old_question_id)),
    ).fetchall()
    for row in rows:
        item = _load_json(row["item_json"])
        item_id = f"staff-q-{uuid.uuid4().hex}"
        placement_key = f"class:{int(class_id)}:staff:{uuid.uuid4().hex}"
        item["votable"] = bool(flag)
        item["source_question_id"] = int(new_question_id)
        item["id"] = item_id
        item["item_id"] = item_id
        item["placement_key"] = placement_key
        school.conn.execute(
            """
            INSERT INTO class_live_playlist_placements (
                class_id, module, slot, page_number, stage, sort_order,
                placement_key, item_id, item_json, source_question_id, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                int(class_id),
                str(row["module"] or ""),
                str(row["slot"] or ""),
                int(row["page_number"] or 1),
                str(row["stage"] or "round"),
                int(row["sort_order"] or 0) + 1,
                placement_key,
                item_id,
                json.dumps(item),
                int(new_question_id),
                _stamp(),
            ),
        )
