"""Student ``/state`` build memo (MCK-599) and shared-slice LRU (MCK-594).

While a student snapshot is assembling, ``live_session_teacher_state_payload``
and ``game.game_state`` are each computed at most once per key on this thread.
Game state is keyed by ``(class_id, game_id)``; the open-game slot never aliases
a cached ended game.

Per-worker LRU: class-wide slices (media, teacher chrome, allow-listed groups,
metadata, boards) and the class question rows (MCK-628 ``class_items``) keyed
by poll stamp, session status, and ``(game_id, game_status)``. Never caches
per-student fields or gamification.
"""

from __future__ import annotations

import copy
import json
import sys
import threading
import time
from collections import OrderedDict
from types import MappingProxyType
from typing import Any, Callable, Mapping

_local = threading.local()
_MISS_TEACHER = 0
_MISS_GAME = 0
_MISS_LOCK = threading.Lock()
_OPEN_GAME_KEY: object = object()

# Bumped on any session/attendee write so a memo on another thread misses.
_MEMO_GEN = 0
_MEMO_GEN_LOCK = threading.Lock()


def current_session_memo_gen() -> int:
    """Return the current session/attendee memo generation."""
    with _MEMO_GEN_LOCK:
        return _MEMO_GEN


def _memo_gen() -> int:
    """Return the current session/attendee memo generation."""
    return current_session_memo_gen()


def _bump_memo_gen() -> int:
    """Invalidate every thread's session and attendee memos."""
    global _MEMO_GEN
    with _MEMO_GEN_LOCK:
        _MEMO_GEN += 1
        return _MEMO_GEN


#: Entries per worker. MCK-628: sized for 10 classes; one class can hold a
#: few keys inside the TTL while its stamp moves (>= 2 x classes + margin).
SHARED_CACHE_MAX = 32
#: JSON-byte cap per worker. Thawed entries sit at about 2.4x this, so 6 MiB
#: is about 14 MiB resident (~43 MiB across 3 workers on the 1 GB VM).
SHARED_CACHE_MAX_BYTES = 6 * 1024 * 1024
SHARED_CACHE_TTL_S = 1.0

_cache_lock = threading.Lock()
_shared_cache: OrderedDict[tuple[Any, ...], tuple[float, Mapping[str, Any], int]] = (
    OrderedDict()
)

_SHARED_KEYS = frozenset(
    {
        "active_media",
        "teacher_state",
        "google_slide",
        "groups",
        "group_controls",
        "live_metadata",
        # MCK-628: built by ``SchoolDB.student_class_items`` (no student args).
        "class_items",
    }
)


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


def _ensure_thread_session_rows() -> dict[int, dict[str, Any]]:
    """Return the thread-local parsed session-row memo, creating it if needed."""
    memo = getattr(_local, "live_session_rows", None)
    if memo is None:
        memo = {}
        _local.live_session_rows = memo
    return memo


def _session_row_memo() -> dict[int, Any] | None:
    """Return the request or in-build session memo, or ``None`` to skip.

    Thread-local reuse is only armed while a student snapshot is assembling
    outside a Flask request. Otherwise a later SchoolDB in this thread
    (tests, or a worker reuse) could see another database's row.
    """
    try:
        from flask import g, has_request_context

        if has_request_context():
            memo = getattr(g, "_mck620_live_session_rows", None)
            if memo is None:
                memo = {}
                g._mck620_live_session_rows = memo
            return memo
    except Exception:  # noqa: BLE001 - not in a Flask request
        pass
    if _active_frame() is None:
        return None
    return _ensure_thread_session_rows()


_JSON_ATOMS = (str, int, float, bool, type(None))


def _copy_row(value: Any) -> Any:
    """Copy a JSON-shaped session row. Anything else falls back to deepcopy.

    A parsed session row is dicts, lists and scalars. A recursive comprehension
    copies that several times faster than ``copy.deepcopy`` and still gives the
    caller private containers.
    """
    kind = type(value)
    if kind is dict:
        return {k: _copy_row(v) for k, v in value.items()}
    if kind is list:
        return [_copy_row(v) for v in value]
    if kind in _JSON_ATOMS:
        return value
    return copy.deepcopy(value)


def get_memoized_live_session_row(session_id: int) -> dict[str, Any] | None:
    """Return a private copy of a memoized session row, or ``None`` on miss."""
    memo = _session_row_memo()
    if memo is None:
        return None
    hit = memo.get(int(session_id))
    if hit is None:
        return None
    gen, row = hit
    if gen != _memo_gen():
        memo.pop(int(session_id), None)
        return None
    return _copy_row(row)


def store_memoized_live_session_row(
    session_id: int,
    row: dict[str, Any],
    *,
    gen: int | None = None,
) -> bool:
    """Keep one parsed session row if no write has landed since ``gen``.

    Returns:
        True when the row was stored.
    """
    current = _memo_gen()
    if gen is not None and gen != current:
        return False
    memo = _session_row_memo()
    if memo is None:
        return False
    memo[int(session_id)] = (current, _copy_row(row))
    return True


def clear_live_session_row_memo(session_id: int | None = None) -> None:
    """Drop memoized session rows after a write, or all rows when unscoped."""
    _bump_memo_gen()
    memos = [_ensure_thread_session_rows()]
    try:
        from flask import g, has_request_context

        if has_request_context():
            memo = getattr(g, "_mck620_live_session_rows", None)
            if memo is not None:
                memos.append(memo)
    except Exception:  # noqa: BLE001 - flask may be unavailable
        pass
    for memo in memos:
        if session_id is None:
            memo.clear()
        else:
            memo.pop(int(session_id), None)



def _ensure_thread_attendee_lists() -> dict[tuple[int, bool], list[dict[str, Any]]]:
    """Return the thread-local attendee memo, creating it if needed."""
    memo = getattr(_local, "attendee_lists", None)
    if memo is None:
        memo = {}
        _local.attendee_lists = memo
    return memo


def _attendee_list_memo() -> dict[tuple[int, bool], Any] | None:
    """Return the request or in-build attendee memo, or ``None`` to skip."""
    try:
        from flask import g, has_request_context

        if has_request_context():
            memo = getattr(g, "_mck620_attendee_lists", None)
            if memo is None:
                memo = {}
                g._mck620_attendee_lists = memo
            return memo
    except Exception:  # noqa: BLE001 - not in a Flask request
        pass
    if _active_frame() is None:
        return None
    return _ensure_thread_attendee_lists()


def get_memoized_attendee_list(
    session_id: int, *, present_only: bool = False
) -> list[dict[str, Any]] | None:
    """Return a copy of a memoized attendee list, or ``None`` on miss."""
    memo = _attendee_list_memo()
    if memo is None:
        return None
    sid = int(session_id)
    current = _memo_gen()

    def _rows(hit: object) -> list[dict[str, Any]] | None:
        if hit is None:
            return None
        gen, stored = hit
        if gen != current:
            return None
        return [dict(row) for row in stored]

    hit = _rows(memo.get((sid, False)))
    if hit is not None:
        if present_only:
            return [row for row in hit if not row.get("left_at")]
        return hit
    if not present_only:
        return None
    hit = _rows(memo.get((sid, True)))
    if hit is None:
        return None
    return hit


def store_memoized_attendee_list(
    session_id: int,
    rows: list[dict[str, Any]],
    *,
    present_only: bool = False,
    gen: int | None = None,
) -> bool:
    """Keep one attendee list if no write has landed since ``gen``.

    Returns:
        True when the list was stored.
    """
    current = _memo_gen()
    if gen is not None and gen != current:
        return False
    memo = _attendee_list_memo()
    if memo is None:
        return False
    memo[(int(session_id), bool(present_only))] = (
        current,
        [dict(row) for row in rows],
    )
    return True


def clear_live_attendee_list_memo(session_id: int | None = None) -> None:
    """Drop memoized attendee lists after a join, leave, or session write."""
    # Session-row clears already bump; bump again is harmless if only
    # attendees changed (join/leave).
    _bump_memo_gen()
    memos = [_ensure_thread_attendee_lists()]
    try:
        from flask import g, has_request_context

        if has_request_context():
            memo = getattr(g, "_mck620_attendee_lists", None)
            if memo is not None:
                memos.append(memo)
    except Exception:  # noqa: BLE001 - flask may be unavailable
        pass
    for memo in memos:
        if session_id is None:
            memo.clear()
            continue
        sid = int(session_id)
        memo.pop((sid, False), None)
        memo.pop((sid, True), None)


def begin_student_live_build(session_id: int, class_id: int) -> None:
    """Open a memo scope for one ``assemble_student_live_*`` build on this thread.

    Args:
        session_id: ``live_class_sessions.id`` for this snapshot.
        class_id: Game-show ``classes.id`` for this snapshot.
    """
    # Thread-local session/attendee memos must not leak into the next
    # request on this worker thread when there is no Flask ``g``.
    if not _stack():
        _ensure_thread_session_rows().clear()
        _ensure_thread_attendee_lists().clear()
    _stack().append(
        {
            "session_id": int(session_id),
            "class_id": int(class_id),
            "teacher": None,
            "game_states": {},
            "shared_cache_dirty": False,
        }
    )


def end_student_live_build() -> None:
    """Close the innermost student snapshot memo scope on this thread."""
    stack = _stack()
    if stack:
        stack.pop()
    if not stack:
        _ensure_thread_session_rows().clear()
        _ensure_thread_attendee_lists().clear()


def _active_frame() -> dict[str, Any] | None:
    """Return the innermost build frame when a student snapshot is assembling."""
    stack = _stack()
    return stack[-1] if stack else None


def allow_build_frame_shared_bundle() -> None:
    """Let this ``/state`` build share one class bundle (MCK-628)."""
    frame = _active_frame()
    if frame is not None:
        frame["shared_ok"] = True


def build_frame_class_id(session_id: int) -> int | None:
    """Class id of the active ``/state`` build for this session, if it may share."""
    frame = _active_frame()
    if frame is None or not frame.get("shared_ok"):
        return None
    if int(frame["session_id"]) != int(session_id):
        return None
    return int(frame["class_id"])


def build_frame_shared_bundle(session_id: int) -> dict[str, Any] | None:
    """The class bundle this build already loaded for ``session_id``."""
    frame = _active_frame()
    if frame is None or int(frame["session_id"]) != int(session_id):
        return None
    return frame.get("shared_bundle")


def set_build_frame_shared_bundle(bundle: dict[str, Any]) -> None:
    """Keep the loaded class bundle for the rest of this build."""
    frame = _active_frame()
    if frame is not None:
        frame["shared_bundle"] = bundle


def mark_student_shared_cache_dirty() -> None:
    """Flag the active student build so a shared LRU hit is bypassed."""
    frame = _active_frame()
    if frame is not None:
        frame["shared_cache_dirty"] = True


def shared_cache_dirty_for_active_build() -> bool:
    """True when a write during this student build invalidated shared cache."""
    frame = _active_frame()
    return bool(frame is not None and frame.get("shared_cache_dirty"))


def invalidate_teacher_state(session_id: int) -> None:
    """Drop the cached teacher blob for this session in the active student build."""
    clear_live_session_row_memo(int(session_id))
    clear_live_attendee_list_memo(int(session_id))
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
    """Return a caller-safe teacher view without a full-tree copy per hit."""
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


def _deep_freeze(value: Any) -> Any:
    """Return an immutable tree (``MappingProxyType`` / tuples)."""
    if isinstance(value, dict):
        return MappingProxyType(
            {str(k): _deep_freeze(v) for k, v in value.items()}
        )
    if isinstance(value, list):
        return tuple(_deep_freeze(v) for v in value)
    return value


def _deep_thaw(value: Any) -> Any:
    """Deep-copy a frozen tree back into plain dicts and lists."""
    if isinstance(value, MappingProxyType):
        return {k: _deep_thaw(v) for k, v in value.items()}
    if isinstance(value, tuple):
        return [_deep_thaw(v) for v in value]
    if isinstance(value, dict):
        return {k: _deep_thaw(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_deep_thaw(v) for v in value]
    return value


def freeze_student_shared_slices(slices: dict[str, Any]) -> Mapping[str, Any]:
    """Validate and deep-freeze one shared slice bundle for the LRU."""
    extra = set(slices) - _SHARED_KEYS
    if extra:
        raise ValueError(f"student shared cache rejects keys: {sorted(extra)}")
    return _deep_freeze({k: slices[k] for k in _SHARED_KEYS if k in slices})


def thaw_student_shared_slices(frozen: Mapping[str, Any]) -> dict[str, Any]:
    """Return a mutable deep copy of frozen shared slices for merging."""
    return _deep_thaw(dict(frozen))


def shared_slice_entry_bytes(frozen: Mapping[str, Any]) -> int:
    """Approximate serialized size of one cache entry (for VM memory budgeting)."""
    try:
        return len(
            json.dumps(_deep_thaw(dict(frozen)), separators=(",", ":"), default=str)
        )
    except (TypeError, ValueError):
        return sys.getsizeof(frozen)


def make_shared_cache_key(
    *,
    class_id: int,
    session_id: int,
    class_poll_stamp: str,
    state_seq: int,
    status: str,
    run_key: str,
    game_id: int,
    game_status: str,
    shared_slice_rev: str,
) -> tuple[int, int, str, int, str, str, int, str, str]:
    """Build the LRU key for one class-wide student shared snapshot."""
    return (
        int(class_id),
        int(session_id),
        str(class_poll_stamp or ""),
        int(state_seq),
        str(status or ""),
        str(run_key or ""),
        int(game_id),
        str(game_status or ""),
        str(shared_slice_rev or ""),
    )


def _prune_expired_locked(now: float) -> None:
    """Drop expired rows; caller must hold ``_cache_lock``."""
    drop = [k for k, (ts, _, _) in _shared_cache.items() if now - ts > SHARED_CACHE_TTL_S]
    for key in drop:
        _shared_cache.pop(key, None)


def get_student_shared_slices(
    key: tuple[Any, ...],
) -> tuple[dict[str, Any] | None, int]:
    """Return a thawed shared bundle and its byte size, or ``(None, 0)`` on miss."""
    now = time.monotonic()
    with _cache_lock:
        _prune_expired_locked(now)
        row = _shared_cache.get(key)
        if row is None:
            return None, 0
        stored_at, frozen, entry_bytes = row
        if now - stored_at > SHARED_CACHE_TTL_S:
            _shared_cache.pop(key, None)
            return None, 0
        _shared_cache.move_to_end(key)
        return thaw_student_shared_slices(frozen), entry_bytes


def put_student_shared_slices(
    key: tuple[Any, ...], slices: dict[str, Any]
) -> int:
    """Store frozen shared slices; returns approximate entry bytes."""
    frozen = freeze_student_shared_slices(slices)
    entry_bytes = shared_slice_entry_bytes(frozen)
    now = time.monotonic()
    with _cache_lock:
        _prune_expired_locked(now)
        _shared_cache[key] = (now, frozen, entry_bytes)
        _shared_cache.move_to_end(key)
        while len(_shared_cache) > SHARED_CACHE_MAX or (
            len(_shared_cache) > 1
            and sum(row[2] for row in _shared_cache.values()) > SHARED_CACHE_MAX_BYTES
        ):
            _shared_cache.popitem(last=False)
    return entry_bytes


def invalidate_student_shared_cache(
    *,
    class_id: int | None = None,
    session_id: int | None = None,
    mark_dirty: bool = True,
) -> int:
    """Drop LRU rows for a class and/or session after a write invalidates them."""
    if session_id is not None:
        clear_live_session_row_memo(int(session_id))
        clear_live_attendee_list_memo(int(session_id))
    elif class_id is not None:
        clear_live_session_row_memo()
        clear_live_attendee_list_memo()
    if class_id is None and session_id is None:
        return 0
    cid = int(class_id) if class_id is not None else None
    sid = int(session_id) if session_id is not None else None
    removed = 0
    with _cache_lock:
        for key in list(_shared_cache):
            if cid is not None and key[0] != cid:
                continue
            if sid is not None and key[1] != sid:
                continue
            _shared_cache.pop(key, None)
            removed += 1
    if mark_dirty:
        frame = _active_frame()
        if frame is not None and (
            session_id is None or int(session_id) == int(frame["session_id"])
        ):
            mark_student_shared_cache_dirty()
    return removed


def note_student_shared_cache_write(
    *,
    class_id: int | None = None,
    session_id: int | None = None,
) -> int:
    """Invalidate LRU rows and bypass cache for the in-flight student build."""
    if session_id is not None:
        clear_live_session_row_memo(int(session_id))
        clear_live_attendee_list_memo(int(session_id))
    else:
        clear_live_session_row_memo()
        clear_live_attendee_list_memo()
    return invalidate_student_shared_cache(
        class_id=class_id, session_id=session_id, mark_dirty=True
    )


def clear_student_shared_cache() -> None:
    """Empty the LRU (tests only)."""
    with _cache_lock:
        _shared_cache.clear()


def shared_cache_stats() -> list[dict[str, Any]]:
    """Return per-entry metadata for diagnostics and tests."""
    now = time.monotonic()
    with _cache_lock:
        rows = [
            {
                "key": key,
                "age_s": now - stored_at,
                "entry_bytes": entry_bytes,
            }
            for key, (stored_at, _, entry_bytes) in _shared_cache.items()
        ]
    return rows