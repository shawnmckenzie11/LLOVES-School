"""Per-build memo for student ``/state`` and home-shell snapshots (MCK-599).

While a student snapshot is assembling, ``live_session_teacher_state_payload``
and ``game.game_state`` are each computed at most once for the live session
class on this thread. Teacher reads return a shallow ``dict`` shell so the
cached blob stays intact; callers that mutate nested fields must copy first.
"""

from __future__ import annotations

import threading
from typing import Any, Callable

_local = threading.local()
_MISS_TEACHER = 0
_MISS_GAME = 0
_MISS_LOCK = threading.Lock()


def reset_miss_counters() -> None:
    """Reset test counters for underlying teacher-state and game-state builds."""
    global _MISS_TEACHER, _MISS_GAME
    with _MISS_LOCK:
        _MISS_TEACHER = 0
        _MISS_GAME = 0


def miss_counters() -> tuple[int, int]:
    """Return (teacher_state_builds, game_state_builds) since the last reset."""
    with _MISS_LOCK:
        return _MISS_TEACHER, _MISS_GAME


def _stack() -> list[dict[str, Any]]:
    """Return the per-thread stack of active student snapshot builds."""
    stack = getattr(_local, "student_build_stack", None)
    if stack is None:
        stack = []
        _local.student_build_stack = stack
    return stack


def begin_student_live_build(session_id: int, class_id: int) -> None:
    """Open a memo scope for one ``assemble_student_live_*`` build on this thread.

    Args:
        session_id: ``live_class_sessions.id`` for this snapshot.
        class_id: Game-show ``classes.id`` for this snapshot.
    """
    _stack().append(
        {
            "session_id": int(session_id),
            "class_id": int(class_id),
            "teacher": None,
            "game_state": None,
        }
    )


def end_student_live_build() -> None:
    """Close the innermost student snapshot memo scope on this thread."""
    stack = _stack()
    if stack:
        stack.pop()


def _active_frame() -> dict[str, Any] | None:
    """Return the innermost build frame when a student snapshot is assembling."""
    stack = _stack()
    return stack[-1] if stack else None


def memoized_teacher_state(
    session_id: int, compute: Callable[[], dict[str, Any]]
) -> dict[str, Any]:
    """Return teacher state, reusing one build per live session when memoized.

    Args:
        session_id: ``live_class_sessions.id``.
        compute: Callable that loads public teacher state from sqlite.

    Returns:
        A detached dict safe for callers to mutate.
    """
    frame = _active_frame()
    sid = int(session_id)
    if frame is None or sid != int(frame["session_id"]):
        return compute()
    if frame["teacher"] is None:
        global _MISS_TEACHER
        with _MISS_LOCK:
            _MISS_TEACHER += 1
        frame["teacher"] = compute()
    return dict(frame["teacher"])


def memoized_game_state(
    class_id: int,
    game_id: int | None,
    compute: Callable[[], dict[str, Any]],
) -> dict[str, Any]:
    """Reuse one open ``game_state`` payload per student build on this thread.

    The first load wins (``game_id`` may differ on later calls). Subsequent
  reads return the cached dict; student snapshot paths treat it as read-only.

    Args:
        class_id: Game-show ``classes.id``.
        game_id: Optional game row (ignored after the first load in a build).
        compute: Callable that runs the real ``game_state`` implementation.

    Returns:
        Full game-state dict.
    """
    frame = _active_frame()
    cid = int(class_id)
    if frame is None or cid != int(frame["class_id"]):
        return compute()
    if frame["game_state"] is None:
        global _MISS_GAME
        with _MISS_LOCK:
            _MISS_GAME += 1
        frame["game_state"] = compute()
    return frame["game_state"]