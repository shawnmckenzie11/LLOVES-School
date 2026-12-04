"""Cross-worker live engagement card revision (MCK-607).

``engagement_rev`` on ``live_class_sessions`` is the cross-worker bust for
``_live_student_card`` bundles only. It is not part of ``live_student_poll_stamp``
or ``state_seq``.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Any

logger = logging.getLogger(__name__)

# Kinds that bump ``engagement_rev`` (one coalesced bump per request).
TIER1_ENGAGEMENT_REV_KINDS = frozenset(
    {
        "present.join",
        "present.leave",
        "present.stale",
        "present.resume",
        "answer.submit",
        "answer.change",
        "item.offered",
        "group.vote",
        "group.submit",
        "group.finalize",
        "points.student",
    }
)

# Event log kinds needed for a live tier-1 card rollup (not staff-only tails).
LIVE_CARD_EVENT_KINDS = frozenset(
    {
        "present.join",
        "present.leave",
        "present.stale",
        "present.resume",
        "item.offered",
        "answer.submit",
        "answer.change",
    }
)

_ADOPT_COALESCE_S = 1.0


def engagement_rev_kind(kind: str) -> bool:
    """Return True when this engagement kind should bump ``engagement_rev``."""
    token = str(kind or "").strip()
    if token in TIER1_ENGAGEMENT_REV_KINDS:
        return True
    return token.startswith("answer.")


def read_session_engagement_rev(school: Any, session_id: int) -> int:
    """Read ``engagement_rev`` once for a live session."""
    with school._lock:
        row = school.conn.execute(
            "SELECT COALESCE(engagement_rev, 0) AS engagement_rev "
            "FROM live_class_sessions WHERE id = ?",
            (int(session_id),),
        ).fetchone()
    if row is None:
        return 0
    try:
        return int(row["engagement_rev"] or 0)
    except (TypeError, ValueError, KeyError):
        return 0


def queue_engagement_rev_bump(school: Any, session_id: int) -> None:
    """Coalesce one ``engagement_rev`` write for this request."""
    sid = int(session_id)
    pending = getattr(school, "_engagement_rev_pending", None)
    if pending is None:
        pending = set()
        school._engagement_rev_pending = pending
    pending.add(sid)


def flush_engagement_rev_bumps(school: Any) -> None:
    """Apply pending ``engagement_rev`` bumps after the request's writes."""
    pending = getattr(school, "_engagement_rev_pending", None)
    if not pending:
        return
    ids = sorted(int(x) for x in pending)
    school._engagement_rev_pending = set()
    for sid in ids:
        try:
            with school._lock:
                school.conn.execute(
                    """
                    UPDATE live_class_sessions
                    SET engagement_rev = COALESCE(engagement_rev, 0) + 1
                    WHERE id = ?
                    """,
                    (sid,),
                )
                if school.conn.in_transaction:
                    school.conn.commit()
        except Exception:  # noqa: BLE001 - bump must never break a route
            logger.exception("engagement_rev bump failed session=%s", sid)


def adopt_foreign_engagement_rev(
    school: Any,
    session_id: int,
    *,
    cached_rev: int,
    live_rev: int,
) -> bool:
    """Return True when this worker should rebuild for a newer ``engagement_rev``.

    At most one adoption per session per :data:`_ADOPT_COALESCE_S` seconds.
  """
    if live_rev <= cached_rev:
        return False
    sid = int(session_id)
    now = time.monotonic()
    last_map = getattr(school, "_live_card_rev_adopted_at", None)
    if last_map is None:
        last_map = {}
        school._live_card_rev_adopted_at = last_map
    lock_map = getattr(school, "_live_card_adopt_locks", None)
    if lock_map is None:
        lock_map = {}
        school._live_card_adopt_locks = lock_map
    lock = lock_map.setdefault(sid, threading.Lock())
    with lock:
        last = float(last_map.get(sid, 0.0))
        if now - last < _ADOPT_COALESCE_S:
            return False
        last_map[sid] = now
        return True


def live_card_engagement_epoch(rev: int, tier1: str) -> str:
    """Opaque client epoch for tier-1 chip paint guards (``rev|tier1``)."""
    return f"{int(rev)}|{str(tier1 or '0/0')}"