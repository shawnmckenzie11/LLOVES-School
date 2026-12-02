"""Per-build memo for student ``/state`` and home-shell snapshots (MCK-599).

While a student snapshot is assembling, ``live_session_teacher_state_payload``
and ``game.game_state`` are each computed at most once per key on this thread.
Teacher reads return a shallow ``dict`` shell so the cached blob stays intact;
callers that mutate nested fields must copy first. Game state is keyed by
``(class_id, game_id)``; ``game_id=None`` is the open-game slot and never
aliases a cached ended game.
"""

from __future__ import annotations

import copy
import threading
from typing import Any, Callable

_local = threading.local()
_MISS_TEACHER = 0
_MISS_GAME = 0
_MISS_LOCK = threading.Lock()
_OPEN_GAME_KEY: object = object()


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
            "game_states": {},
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


def invalidate_teacher_state(session_id: int) -> None:
    """Drop the cached teacher blob for this session in the active student build."""
    frame = _active_frame()
    if frame is not None and int(frame["session_id"]) == int(session_id):
        frame["teacher"] = None


def invalidate_game_state(class_id: int, game_id: int | None = None) -> None:
    """Drop cached game payloads for this class in the active student build."""
    frame = _active_frame()
    if frame is None or int(frame["class_id"]) != int(class_id):
        return
    states = frame.get("game_states")
    if not isinstance(states, dict) or not states:
        return
    if game_id is None:
        frame["game_states"] = {}
        return
    states.pop(int(game_id), None)
    states.pop(_OPEN_GAME_KEY, None)


def _game_state_key(game_id: int | None) -> int | object:
    """Map ``game_id`` to a memo key (``None`` is the open-game slot)."""
    return int(game_id) if game_id is not None else _OPEN_GAME_KEY


def _game_is_ended(state: dict[str, Any]) -> bool:
    """Return True when the memo payload is a closed game."""
    game = state.get("game")
    if not isinstance(game, dict):
        return False
    return str(game.get("status") or "") == "ended"


def _lookup_cached_game_state(
    states: dict[int | object, dict[str, Any]],
    game_id: int | None,
) -> dict[str, Any] | None:
    """Return a cached game payload for this lookup, or None on miss."""
    key = _game_state_key(game_id)
    cached = states.get(key)
    if cached is not None:
        if key is _OPEN_GAME_KEY and _game_is_ended(cached):
            states.pop(_OPEN_GAME_KEY, None)
            return None
        return cached
    if game_id is not None:
        return None
    for alt_key, payload in list(states.items()):
        if alt_key is _OPEN_GAME_KEY:
            continue
        if not _game_is_ended(payload):
            states[_OPEN_GAME_KEY] = payload
            return payload
    return None


def _store_cached_game_state(
    states: dict[int | object, dict[str, Any]],
    game_id: int | None,
    payload: dict[str, Any],
) -> None:
    """Store a computed game payload under the requested key."""
    key = _game_state_key(game_id)
    states[key] = payload
    if game_id is not None and not _game_is_ended(payload):
        states[_OPEN_GAME_KEY] = payload




def _teacher_read_shell(cached: dict[str, Any]) -> dict[str, Any]:
    """Return a caller-safe teacher view without a full-tree copy per hit.

    The cache stores a deep snapshot once per build. Each read gets a fresh
    top-level dict and shallow clones of nested dict/list values so in-place
    edits (for example ``round_flags``) do not affect later reads.
    """
    out: dict[str, Any] = {}
    for key, value in cached.items():
        if isinstance(value, dict):
            out[key] = dict(value)
        elif isinstance(value, list):
            out[key] = list(value)
        else:
            out[key] = value
    return out

def memoized_teacher_state(
    session_id: int, compute: Callable[[], dict[str, Any]]
) -> dict[str, Any]:
    """Return teacher state, reusing one build per live session when memoized.

    Args:
        session_id: ``live_class_sessions.id``.
        compute: Callable that loads public teacher state from sqlite.

    Returns:
        A read-only view for student builds: shallow clones of nested dict/list
        values. Do not mutate nested blobs in place; top-level keys may be
        replaced on a copy without affecting the cache.
    """
    frame = _active_frame()
    sid = int(session_id)
    if frame is None or sid != int(frame["session_id"]):
        return compute()
    if frame["teacher"] is None:
        global _MISS_TEACHER
        with _MISS_LOCK:
            _MISS_TEACHER += 1
        frame["teacher"] = copy.deepcopy(compute())
    return _teacher_read_shell(frame["teacher"])


def memoized_game_state(
    class_id: int,
    game_id: int | None,
    compute: Callable[[], dict[str, Any]],
) -> dict[str, Any]:
    """Reuse ``game_state`` payloads per ``(class_id, game_id)`` in one student build.

    Args:
        class_id: Game-show ``classes.id``.
        game_id: Optional game row; ``None`` is the open-game lookup only.
        compute: Callable that runs the real ``game_state`` implementation.

    Returns:
        Cached game-state dict by reference on memo hits. Callers must not
        mutate the payload or nested structures in place during a student build.
    """
    frame = _active_frame()
    cid = int(class_id)
    if frame is None or cid != int(frame["class_id"]):
        return compute()
    states = frame.setdefault("game_states", {})
    hit = _lookup_cached_game_state(states, game_id)
    if hit is not None:
        return hit
    global _MISS_GAME
    with _MISS_LOCK:
        _MISS_GAME += 1
    payload = compute()
    _store_cached_game_state(states, game_id, payload)
    return payload
