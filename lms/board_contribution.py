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


def folded_contributor_ids(view: dict[str, Any], board_key: str) -> set[int]:
    """Roster ids with visible ink on one folded board view.

    Teacher ink does not count. On solo boards a visible student picture
    counts; team boards ignore pictures for gates and credit.

    Args:
        view: Output of ``fold_one_board``.
        board_key: ``team:`` or ``solo:`` key for image counting rules.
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
    if not is_team_board_key(board_key):
        image = view.get("board_image")
        if isinstance(image, dict) and str(image.get("url") or "").strip():
            sid = _owner_roster_id(image.get("owner"))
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
    if kind == "board_image_set" and not is_team_board_key(board_key):
        url = str(op.get("url") or "").strip()
        return bool(url)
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
    if str(body.get("op") or body.get("type") or "") == "board_image_set":
        return not is_team_board_key(board_key) and bool(str(body.get("url") or "").strip())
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


def refuse_team_board_image_writes(board_key: str, ops: list[Any]) -> None:
    """Refuse image uploads or board_image ops on shared team boards.

    Args:
        board_key: Destination board.
        ops: Client ops about to be stored.

    Raises:
        ValueError: A team board received a picture write.
    """
    if not is_team_board_key(board_key):
        return
    if ops_request_team_board_image(ops):
        raise ValueError(TEAM_BOARD_IMAGE_LINE)