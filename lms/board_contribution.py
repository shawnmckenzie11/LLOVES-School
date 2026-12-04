"""Visible student ink used for team Submit gates and participation credit."""

from __future__ import annotations

from typing import Any

TEAM_BOARD_IMAGE_LINE = "Pictures are not allowed on team boards."


def is_team_board_key(board_key: str) -> bool:
    """True when ``board_key`` is a shared team whiteboard."""
    return str(board_key or "").strip().startswith("team:")


def _owner_roster_id(owner: Any) -> int | None:
    """Parse a numeric roster id from a stroke or label owner."""
    token = str(owner or "").strip()
    if token.isdigit():
        return int(token)
    return None


def folded_contributor_ids(view: dict[str, Any], board_key: str = "") -> set[int]:
    """Roster ids with visible ink on one folded board view.

    Teacher ink does not count. Strokes, text, and equations count.
    Board pictures are not counted here (unchanged from main).

    Args:
        view: Output of ``fold_one_board``.
        board_key: Reserved for callers; pictures are never counted.
    """
    found: set[int] = set()
    for stroke in view.get("strokes") or []:
        if not isinstance(stroke, dict) or not stroke.get("points"):
            continue
        sid = _owner_roster_id(stroke.get("owner"))
        if sid is not None:
            found.add(sid)
    for label in view.get("texts") or []:
        if not isinstance(label, dict) or not str(label.get("text") or "").strip():
            continue
        sid = _owner_roster_id(label.get("owner"))
        if sid is not None:
            found.add(sid)
    for equation in view.get("equations") or []:
        if not isinstance(equation, dict) or not str(equation.get("latex") or "").strip():
            continue
        sid = _owner_roster_id(equation.get("owner"))
        if sid is not None:
            found.add(sid)
    return found


def op_counts_as_student_contribution(op: dict[str, Any], board_key: str) -> bool:
    """True when one stored or cleaned op is visible student board content.

    Args:
        op: One board op or presence fragment.
        board_key: Destination board key.
    """
    if not isinstance(op, dict):
        return False
    kind = str(op.get("type") or op.get("op") or "").strip()
    if kind in {"stroke_remove", "cursor", "board_image_remove"}:
        return False
    if kind in {"stroke_add", "pts_append", "stroke_end"}:
        return True
    if kind == "text_upsert" and str(op.get("text") or "").strip():
        return True
    if kind == "equation_upsert" and str(op.get("latex") or "").strip():
        return True
    points = op.get("points")
    if isinstance(points, list) and points:
        return True
    return False


def presence_body_counts_as_student_contribution(body: dict[str, Any], board_key: str) -> bool:
    """True when a phone presence write is visible student board content.

    Args:
        body: Presence JSON from the phone or question board queue.
        board_key: Destination board key.
    """
    if not isinstance(body, dict):
        return False
    if str(body.get("op") or body.get("type") or "") in {
        "stroke_remove",
        "board_wipe",
        "board_unwipe",
        "board_image_remove",
    }:
        return False
    if str(body.get("text_id") or "").strip() and str(body.get("text") or "").strip():
        return True
    if str(body.get("equation_id") or "").strip() and str(
        body.get("latex") if body.get("latex") is not None else ""
    ).strip():
        return True
    points = body.get("points")
    if isinstance(points, list) and points:
        return True
    return body.get("point") not in (None, "")


def ops_request_team_board_image(ops: list[Any]) -> bool:
    """True when a batch asks to set or remove a board image."""
    for raw in ops:
        if not isinstance(raw, dict):
            continue
        kind = str(raw.get("type") or raw.get("op") or "").strip()
        if kind in {"board_image_set", "board_image_remove"}:
            return True
    return False


def _view_has_student_equations(view: dict[str, Any]) -> bool:
    """True when the fold has a non-empty student equation."""
    for equation in view.get("equations") or []:
        if not isinstance(equation, dict):
            continue
        if str(equation.get("owner") or "") == "teacher":
            continue
        if str(equation.get("latex") or "").strip():
            return True
    return False


def board_rows_meet_submit_requirements(
    rows: list[dict[str, Any]],
    board_key: str,
    board_seq: int,
    compact_copy: dict[str, Any],
    *,
    typed_text: str = "",
    answer_with: str = "",
    include_board_image: bool = True,
) -> bool:
    """True when a board (and optional typed text) may be submitted.

    Strokes, labels, and optional solo pictures come from ``compact_saved_copy``.
    Equations are taken from the fold because the compact copy omits them.

    Args:
        rows: Board rows for one board.
        board_key: ``team:`` or ``solo:`` key.
        board_seq: Highest sequence included.
        compact_copy: Output of ``compact_saved_copy`` for the same rows and seq.
        typed_text: Typed answer text.
        answer_with: Question ``answer_with`` mode (``board`` needs ink).
        include_board_image: When false, pictures do not count (catch-up/main parity).
    """
    from board_ops import fold_one_board

    has_typed = bool(str(typed_text or "").strip())
    strokes = compact_copy.get("strokes") or []
    labels = compact_copy.get("texts") or []
    board_image = compact_copy.get("board_image")
    has_image = (
        include_board_image
        and isinstance(board_image, dict)
        and str(board_image.get("url") or "").strip()
    )
    limit = int(board_seq)
    kept: list[dict[str, Any]] = []
    for row in rows:
        try:
            seq = int(row.get("board_seq") or 0)
        except (TypeError, ValueError):
            seq = 0
        if seq <= limit:
            kept.append(row)
    view = fold_one_board(kept, include_feedback=False)
    has_equations = _view_has_student_equations(view)
    has_ink = bool(strokes or labels or has_image or has_equations)
    if not has_typed and not has_ink:
        return False
    mode = str(answer_with or "").strip().lower()
    if mode == "board" and not has_ink:
        return False
    return True


def refuse_team_board_image_writes(
    board_key: str, ops: list[Any], *, owner: str = ""
) -> None:
    """Refuse student picture writes on shared team boards.

    Teachers may remove a legacy team image; students cannot set, move, or
    remove pictures on ``team:`` boards.

    Args:
        board_key: Destination board.
        ops: Client ops about to be stored.
        owner: ``teacher`` or a roster id string.

    Raises:
        ValueError: A team board received a refused picture write.
    """
    if not is_team_board_key(board_key):
        return
    who = str(owner or "").strip()
    for raw in ops:
        if not isinstance(raw, dict):
            continue
        kind = str(raw.get("type") or raw.get("op") or "").strip()
        if kind == "board_image_set":
            raise ValueError(TEAM_BOARD_IMAGE_LINE)
        if kind == "board_image_remove" and who != "teacher":
            raise ValueError(TEAM_BOARD_IMAGE_LINE)
