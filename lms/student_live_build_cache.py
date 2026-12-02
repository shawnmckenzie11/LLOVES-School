"""Per-build memo for student ``/state`` and home-shell snapshots (MCK-599).

While a student snapshot is assembling, ``live_session_teacher_state_payload``
and ``game.game_state`` are each computed at most once for the live session
class. Callers still receive detached copies so in-place edits cannot leak
across reads in the same build.
"""

from __future__ import annotations

import threading
from copy import deepcopy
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


def begin_student_live_build(
    school: Any, session_id: int, class_id: int
) -> None:
    """Open a memo scope for one ``assemble_student_live_*`` build.

    Args:
        school: ``SchoolDB`` instance whose game DB may be patched.
        session_id: ``live_class_sessions.id`` for this snapshot.
        class_id: Game-show ``classes.id`` for this snapshot.
    """
    frame: dict[str, Any] = {
        "session_id": int(session_id),
        "class_id": int(class_id),
        "teacher": None,
        "game_state": None,
        "game_cleanup": None,
    }
    frame["game_cleanup"] = _install_game_state_memo(school.game, frame)
    _stack().append(frame)


def end_student_live_build() -> None:
    """Close the innermost student snapshot memo scope and restore ``game_state``."""
    stack = _stack()
    if not stack:
        return
    frame = stack.pop()
    cleanup = frame.get("game_cleanup")
    if callable(cleanup):
        cleanup()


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
        return deepcopy(compute())
    if frame["teacher"] is None:
        global _MISS_TEACHER
        with _MISS_LOCK:
            _MISS_TEACHER += 1
        frame["teacher"] = compute()
    return deepcopy(frame["teacher"])


def _install_game_state_memo(game: Any, frame: dict[str, Any]) -> Callable[[], None]:
    """Patch ``game.game_state`` to memoize one full read per student build.

    Args:
        game: ``GameShowDB`` bound to the school.
        frame: Active build frame holding the cached payload.

    Returns:
        Callable that restores the original ``game_state`` method.
    """
    original = game.game_state
    build_class = int(frame["class_id"])

    def wrapped(class_id: int, game_id: int | None = None) -> dict[str, Any]:
        """Memoize ``game_state`` for the student snapshot's class only."""
        active = _active_frame()
        cid = int(class_id)
        if active is not frame or cid != build_class:
            return original(cid, game_id)
        if frame["game_state"] is None:
            global _MISS_GAME
            with _MISS_LOCK:
                _MISS_GAME += 1
            # One canonical open-game read per student poll (``game_id`` varies).
            frame["game_state"] = original(build_class, None)
        return deepcopy(frame["game_state"])

    game.game_state = wrapped  # type: ignore[method-assign]

    def cleanup() -> None:
        """Put the real ``game_state`` back on the game DB."""
        game.game_state = original  # type: ignore[method-assign]

    return cleanup