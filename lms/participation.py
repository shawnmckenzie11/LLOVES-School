"""MCK-198 (MCK-52 Phase 1): individual participation level + catch-up copy.

Pure functions only. Storage lives in ``school_db``.

Participation % for one student in one module = distinct individual
questions they answered (in class or on the catch-up link) / distinct
individual questions offered in that module's live classes. Group
questions are never counted. Correctness is Phase 3 and is not read here.
"""

from __future__ import annotations

import hashlib
import hmac
import math
import re
import secrets
from typing import Any

# School rubric bands, lowest percent for each level.
BANDS: tuple[tuple[int, int], ...] = ((4, 80), (3, 70), (2, 60), (1, 50))
MIN_OFFERED_FOR_LINE = 3
PIN_MAX_ATTEMPTS = 5
CATCHUP_PIN_STUDENT_ALERT = 5
CATCHUP_PIN_STUDENT_SOFT_CAP = 15
PIN_WINDOW_S = 15 * 60
# Wrong PINs from one client (MCK-120 ``ip:`` key) across every student and link.
CATCHUP_PIN_IP_LIMIT = 20
CATCHUP_PIN_IP_PREFIX = "catchup-pin|"
CATCHUP_SESSION_S = 30 * 60
SOURCES = ("live", "catchup")
FORBIDDEN_PINS = frozenset({"0000", "1234"})
PIN_SET_BY_DEFAULT = "default"
PIN_SET_BY_STUDENT = "student"
PIN_SET_BY_TEACHER = "teacher"

# Wonder copy, verbatim.
COPY_L4 = "{a}/{o} completed \u00b7 Level 4"
COPY_LEVEL = "{a}/{o} completed \u00b7 Level {n} \u00b7 {k} more"
COPY_START = "{a}/{o} completed \u00b7 {k} more"
COPY_CATCHUP_TAG = "Answered after class"
COPY_CATCHUP_COUNTS = "{a}/{o} completed"
CATCHUP_TAB_IDS = ("individual", "group", "formative")
COPY_CLOSED = "This catch-up is closed. Ask your teacher if you need it reopened."
COPY_WRONG_PIN = "That PIN didn't match. Try again or ask your teacher to reset it."

_PIN = re.compile(r"^[0-9]{4}$")

# Copy keys with fallbacks until Wonder's final copy lands.
KEY_PIN_LABEL = "pin.label"
KEY_PIN_LOOKS_LIKE_JOIN_CODE = "pin.looks_like_join_code"
KEY_PIN_LOCKED = "pin.locked"
KEY_NAME_UNKNOWN = "name.unknown"
KEY_PIN_WRONG = "pin.wrong"
KEY_PIN_HELP = "pin.help"
KEY_PIN_NOT_SET = "pin.not_set"
KEY_PIN_IP_LOCKED = "pin.ip_locked"
KEY_PIN_TRY_LATER = "pin.try_later"
KEY_PIN_STUDENT_SOFT = "pin.student_soft"
KEY_PIN_CURRENT_REQUIRED = "pin.current_required"
KEY_PIN_SIGN_IN_AGAIN = "pin.sign_in_again"
COPY_FALLBACKS = {
    KEY_PIN_NOT_SET: "Your teacher hasn't set your PIN yet. Ask your teacher.",
    KEY_PIN_IP_LOCKED: "Too many tries from this device. Wait 15 minutes and try again.",
    KEY_PIN_TRY_LATER: "Wait a moment and try your PIN again.",
    KEY_PIN_STUDENT_SOFT: "Too many PIN tries. Ask your teacher to unlock catch-up sign-in.",
    KEY_PIN_CURRENT_REQUIRED: "Enter your current catch-up PIN (on your teacher's slip—not the live join code).",
    KEY_PIN_LABEL: "Your 4-digit PIN",
    KEY_PIN_LOOKS_LIKE_JOIN_CODE: "That's your join code. Enter your 4-digit PIN instead.",
    KEY_PIN_HELP: "Not the join code. Ask your teacher if you forgot it.",
    KEY_PIN_LOCKED: "Too many tries. Wait 15 minutes or ask your teacher to reset your PIN.",
    KEY_NAME_UNKNOWN: "We couldn't find that name. Pick your name from the list.",
    KEY_PIN_WRONG: COPY_WRONG_PIN,
    KEY_PIN_SIGN_IN_AGAIN: (
        "Sign in again with your catch-up PIN. Your teacher may have reset it."
    ),
}


def copy(key: str) -> dict[str, str]:
    """``{key, text}`` for a template: the key for later swaps, the fallback to show."""
    return {"key": key, "text": COPY_FALLBACKS.get(key, key)}


def looks_like_join_code(raw: Any, active_codes: Any = ()) -> bool:
    """True when a PIN entry is really a join code.

    Join codes are uppercase from ``codes.SESSION_CODE_ALPHABET`` (no 0, 1,
    I, L, O), 4-6 characters for a live session or 8 for a durable join code. A
    typed code with a letter in it, or any exact current code, is refused
    as a PIN without counting as a failed attempt.
    """
    from codes import LIVE_ACCESS_CODE_LENGTHS, SESSION_CODE_ALPHABET

    text = str(raw or "").strip().upper()
    if not text:
        return False
    if text in {str(c or "").strip().upper() for c in active_codes if c}:
        return True
    return (
        len(text) in LIVE_ACCESS_CODE_LENGTHS
        and all(ch in SESSION_CODE_ALPHABET for ch in text)
        and any(ch.isalpha() for ch in text)
    )


def percent(answered: int, offered: int) -> float | None:
    """Participation percent, or None when nothing was offered."""
    if offered <= 0:
        return None
    return 100.0 * min(max(answered, 0), offered) / offered


def level_for(pct: float | None) -> int | None:
    """Rubric level 1-4, 0 for below Level 1, None when nothing was offered."""
    if pct is None:
        return None
    for level, floor in BANDS:
        if pct >= floor:
            return level
    return 0


def more_to_next(answered: int, offered: int) -> int | None:
    """Fewest more answers to reach the next band, from questions offered so far.

    Returns None at Level 4 or when nothing was offered.
    """
    level = level_for(percent(answered, offered))
    if level is None or level >= 4:
        return None
    floor = dict(BANDS)[level + 1]
    need = math.ceil(floor * offered / 100.0 - 1e-9) - answered
    return max(1, min(need, offered - answered))


def level_line(answered: int, offered: int) -> str | None:
    """The student's own level line, hidden until 3 questions were offered."""
    if offered < MIN_OFFERED_FOR_LINE:
        return None
    level = level_for(percent(answered, offered))
    a = min(max(answered, 0), offered)
    if level == 4:
        return COPY_L4.format(a=a, o=offered)
    k = more_to_next(answered, offered)
    if level == 0:
        return COPY_START.format(a=a, o=offered, k=k)
    return COPY_LEVEL.format(a=a, o=offered, n=level, k=k)


def catchup_question_tab(question: dict[str, Any] | None) -> str:
    """Tab id for one catch-up card. Matches the student page's grouping.

    Group boards and group ranks land on Group. Anything else uses the
    stored category, or Individual when that category is missing.

    Args:
        question: One row from ``catchup_questions``.

    Returns:
        ``individual``, ``group``, or ``formative``.
    """
    row = question if isinstance(question, dict) else {}
    if row.get("group_item") or row.get("group_rank"):
        return "group"
    token = str(row.get("category") or "individual").strip().lower()
    if token in CATCHUP_TAB_IDS:
        return token
    return "individual"


def catchup_session_progress(questions: list[dict[str, Any]] | None) -> dict[str, Any]:
    """Progress and tab counts for this class's catch-up items only.

    This reads the already-built question list. It does not change or
    delete stored answers or tier rows.

    Args:
        questions: Rows from ``SchoolDB.catchup_questions``.

    Returns:
        ``answered``, ``offered``, ``line``, and ``tabs`` (each
        ``"{answered}/{offered}"``). The header line and the tab
        counts always come from this same list.
    """
    rows = list(questions or [])
    tabs = {key: [0, 0] for key in CATCHUP_TAB_IDS}
    for row in rows:
        tab = catchup_question_tab(row)
        tabs[tab][1] += 1
        if row.get("answered"):
            tabs[tab][0] += 1
    answered = sum(pair[0] for pair in tabs.values())
    offered = sum(pair[1] for pair in tabs.values())
    if offered <= 0:
        line = None
    elif offered < MIN_OFFERED_FOR_LINE:
        line = COPY_CATCHUP_COUNTS.format(a=answered, o=offered)
    else:
        line = level_line(answered, offered)
    return {
        "answered": answered,
        "offered": offered,
        "line": line,
        "tabs": {key: f"{pair[0]}/{pair[1]}" for key, pair in tabs.items()},
    }


def catchup_submit_refresh_payload(
    school: Any,
    token: str,
    student_id: int,
    class_id: int,
    *,
    home_url: str,
) -> dict[str, Any]:
    """Re-read catch-up progress and engagement after a submit commits.

    The write path is not changed here. Counts come from the database,
    never from adding to a previous number.

    Args:
        school: Open school database.
        token: Catch-up link token. Not logged.
        student_id: Roster id.
        class_id: Class id for the dashboard engagement read.
        home_url: Student dashboard URL returned when the set is done.

    Returns:
        ``line``, ``tabs``, ``answered``, ``offered``, ``complete``,
        ``home_url``, ``engagement``, and ``group_engagement``.
    """
    questions = school.catchup_questions(token, int(student_id))
    progress = catchup_session_progress(questions)
    dash = school.student_dashboard_payload(int(class_id), int(student_id))
    remaining = sum(1 for question in questions if not question.get("answered"))
    return {
        "line": progress.get("line"),
        "tabs": progress.get("tabs") or {},
        "answered": int(progress.get("answered") or 0),
        "offered": int(progress.get("offered") or 0),
        "complete": remaining == 0,
        "home_url": home_url,
        "engagement": dash.get("individual_engagement"),
        "group_engagement": dash.get("group_engagement"),
    }


def summary(answered: int, offered: int) -> dict[str, Any]:
    """Teacher cell: counts, percent, level."""
    pct = percent(answered, offered)
    return {
        "answered": answered,
        "offered": offered,
        "percent": None if pct is None else round(pct),
        "level": level_for(pct),
    }


def valid_pin(pin: Any) -> bool:
    return bool(_PIN.match(str(pin or "")))


def catchup_lesson_slug(live_module: str, live_slot: str) -> str:
    """URL slug ``m2-c1`` for a live module and class slot (MCK-207)."""
    mod = str(live_module or "").strip().upper()
    slot = str(live_slot or "").strip().upper()
    mod_n = re.sub(r"^M", "", mod)
    slot_n = re.sub(r"^C", "", slot)
    if not mod_n.isdigit() or not slot_n.isdigit():
        return ""
    return f"m{int(mod_n)}-c{int(slot_n)}"


def catchup_canonical_path(
    course_code: str, live_module: str, live_slot: str, token: str
) -> str:
    """Canonical catch-up path ``/catchup/MCF3M/m2-c1/<token>``."""
    course = str(course_code or "").strip().upper()
    slug = catchup_lesson_slug(live_module, live_slot)
    safe = str(token or "").strip()
    return f"/catchup/{course}/{slug}/{safe}"


def catchup_header_kicker(course_code: str, live_module: str, live_slot: str) -> str:
    """Small-caps header line, e.g. ``MCF3M · MODULE 2 · CLASS 1``."""
    course = str(course_code or "").strip().upper()
    mod = str(live_module or "").strip().upper()
    slot = str(live_slot or "").strip().upper()
    mod_n = int(re.sub(r"^M", "", mod)) if re.sub(r"^M", "", mod).isdigit() else 0
    slot_n = int(re.sub(r"^C", "", slot)) if re.sub(r"^C", "", slot).isdigit() else 0
    return f"{course} · MODULE {mod_n} · CLASS {slot_n}"


def validate_chosen_pin(pin: str, *, active_join_codes: Any = ()) -> None:
    """Reject weak or join-code PINs when a student or teacher sets a PIN.

    Raises:
        ValueError: The PIN is not acceptable.
    """
    text = str(pin or "").strip()
    if not valid_pin(text):
        raise ValueError("PIN must be 4 digits.")
    if text in FORBIDDEN_PINS:
        raise ValueError("Choose a PIN that is not 0000 or 1234.")
    if looks_like_join_code(text, active_join_codes):
        raise ValueError("That matches a join code. Pick a different PIN.")


def hash_pin(pin: str, salt: str | None = None) -> str:
    """``salt$hex`` PBKDF2-SHA256 hash of a 4-digit PIN."""
    salt = salt or secrets.token_hex(8)
    digest = hashlib.pbkdf2_hmac("sha256", pin.encode(), salt.encode(), 60000).hex()
    return f"{salt}${digest}"


def check_pin(pin: str, stored: str) -> bool:
    if not stored or "$" not in stored:
        return False
    salt = stored.split("$", 1)[0]
    return hmac.compare_digest(hash_pin(str(pin), salt), stored)


def pin_stamp(stored: str) -> str:
    """Short fingerprint of a stored PIN hash, kept in the catch-up session.

    A reset makes a new salt, so the stamp changes and every catch-up
    session signed in with the old PIN ends. Empty when no PIN is set.
    """
    if not stored:
        return ""
    return hashlib.sha256(stored.encode()).hexdigest()[:16]


def catchup_ip_limit_key(ip_key: str) -> str:
    """Limiter row key for catch-up PIN failures from one MCK-120 ``ip:`` key.

    Kept apart from the bare ``ip:`` rows so catch-up tries never spend the
    live-join budget or trip the site-wide ``ip:`` count.
    """
    return f"{CATCHUP_PIN_IP_PREFIX}{ip_key}"


def catchup_pin_student_limit_key(class_id: int, student_id: int) -> str:
    """Limiter key for wrong PIN tries attributed to one roster student."""
    return f"{CATCHUP_PIN_IP_PREFIX}student:{int(class_id)}:{int(student_id)}"


def catchup_pin_progressive_delay_s(failure_count: int) -> int:
    """Seconds to wait before another PIN try after repeated failures."""
    n = max(0, int(failure_count) - 3)
    if n <= 0:
        return 0
    return min(30, 2 ** min(n, 4))


def catchup_link_ip_limit_key(token: str, ip_key: str) -> str:
    """Limiter key for wrong PINs on one catch-up link from one client (MCK-206).

    Wrong tries are counted per link and IP so someone with the URL cannot
    lock out a student on another device.
    """
    safe_token = str(token or "").strip()[:80]
    return f"{CATCHUP_PIN_IP_PREFIX}link:{safe_token}|{ip_key}"


def new_token() -> str:
    """Unguessable catch-up link token."""
    return secrets.token_urlsafe(24)
