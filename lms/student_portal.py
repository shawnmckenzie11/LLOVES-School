"""Student live-class portal: mood, character, and home boards."""

from __future__ import annotations

import logging
import os
from typing import Any

from db import EARNED_CHARACTERS, STUDENT_CHARACTERS

# Faces shown on /student/mood (one row). Other stored mood keys stay valid in the DB.
CHECKIN_MOODS = ("good", "ok", "low")

MOOD_LABELS = {
    "good": "Good",
    "ok": "Okay",
    "low": "Not great",
    "tired": "Tired",
    "energetic": "Energetic",
    "focused": "Focused",
    "anxious": "Anxious",
    "confused": "Confused",
    "excited": "Excited",
}

CHARACTER_AVATARS = {
    "fox": {"label": "Fox", "emoji": "🦊"},
    "panda": {"label": "Panda", "emoji": "🐼"},
    "unicorn": {"label": "Unicorn", "emoji": "🦄"},
    "octopus": {"label": "Octopus", "emoji": "🐙"},
    "dragon": {"label": "Dragon", "emoji": "🐲"},
    "owl": {"label": "Owl", "emoji": "🦉"},
}

# MCK-116 Celebrations reward avatars: key -> name. The name is also the alt text.
# Keys match EARNED_CHARACTERS (db.py), EARNED_AVATAR_KEYS (student_avatars.js)
# and the file lms/static/avatars/earned/<key>.svg.
EARNED_AVATARS = {
    "fox_scarf": "Fox in a scarf",
    "owl_glasses": "Owl in round glasses",
    "penguin_beanie": "Penguin in a beanie",
    "frog_crown": "Frog in a tiny crown",
    "panda_leaf_crown": "Panda in a leaf crown",
    "unicorn_ribbon": "Unicorn with a ribbon",
    "octopus_star": "Octopus holding a star",
    "dragon_lantern": "Dragon with a lantern",
    "cat_bow_tie": "Cat in a bow tie",
    "bear_medal": "Bear with a medal",
    "rabbit_headphones": "Rabbit in headphones",
    "hedgehog_acorn": "Hedgehog with an acorn",
    "koala_pencil": "Koala with a pencil",
    "lion_cub_laurel": "Lion cub in a laurel",
    "turtle_star_shell": "Turtle with a star shell",
    "axolotl_seashell": "Axolotl with a seashell",
    "raccoon_backpack": "Raccoon with a backpack",
    "whale_star_spout": "Whale with a star spout",
    "phoenix_chick_spark": "Phoenix chick with a spark",
    "narwhal_star_horn": "Narwhal with a star horn",
}

EARNED_AVATAR_SRC = "/static/avatars/earned/{key}.svg"

EXIT_FEEDBACK_SESSION_KEY = "student_exit_feedback_token"
HOW_WAS_CLASS = "How was class?"

# Flask session keys owned by the student-code join path.
STUDENT_SESSION_KEYS = (
    "student_offering_id",
    "student_live_code",
    "student_course",
    "student_class_id",
    "student_id",
    "student_codename",
    "student_live_session_id",
    "student_visit_token",
    "student_participant_uuid",
    "student_unmatched",
    "student_mood_done",
)

# Live join keys cleared when class ends; PIN portal keys stay (MCK-208).
LIVE_STUDENT_SESSION_KEYS = (
    "student_live_session_id",
    "student_visit_token",
    "student_participant_uuid",
    "student_mood_done",
)

# httpOnly auto-resume cookie while a live session stays active.
REJOIN_COOKIE_NAME = "lloves_live_rejoin"
REJOIN_COOKIE_MAX_AGE = 8 * 60 * 60


def _rejoin_cookie_secure() -> bool:
    """True when the rejoin cookie should be marked Secure."""
    from flask import current_app

    testing = bool(current_app.config.get("TESTING"))
    production = (os.getenv("FLASK_ENV") or "").lower() == "production"
    return production and not testing


def set_rejoin_cookie(response: Any, token: str) -> None:
    """Attach the httpOnly live-session rejoin cookie.

    Args:
        response: Flask response.
        token: Stable ``visit_token`` for this attendee.
    """
    cleaned = (token or "").strip()
    if not cleaned:
        return
    response.set_cookie(
        REJOIN_COOKIE_NAME,
        cleaned,
        httponly=True,
        samesite="Lax",
        secure=_rejoin_cookie_secure(),
        max_age=REJOIN_COOKIE_MAX_AGE,
        path="/",
    )


def clear_rejoin_cookie(response: Any) -> None:
    """Expire the live-session rejoin cookie.

    Args:
        response: Flask response.
    """
    response.delete_cookie(REJOIN_COOKIE_NAME, path="/")


def rejoin_token_from_cookie(req: Any | None = None) -> str:
    """Read the httpOnly auto-resume cookie.

    Args:
        req: Flask ``request``; defaults to the active request when omitted.

    Returns:
        Token string, or ``""``.
    """
    from flask import request as flask_request

    req = req or flask_request
    return str(req.cookies.get(REJOIN_COOKIE_NAME) or "").strip()


def explicit_visit_token_from_request(req: Any | None = None) -> str:
    """Read a visit token the page sent, ignoring the rejoin cookie.

    Done rotates the stored token. A later request that still carries the
    old token in the URL, header, form, or JSON must be refused even after
    the cookie is gone. The token is not logged.

    Args:
        req: Flask ``request``; defaults to the active request when omitted.

    Returns:
        Trimmed token, or ``""`` when this request did not send one.
    """
    from flask import request as flask_request

    req = req or flask_request
    token = (req.args.get("v") or req.headers.get("X-Student-Visit-Token") or "").strip()
    if token:
        return token
    if req.form:
        token = (req.form.get("visit_token") or "").strip()
        if token:
            return token
    payload = req.get_json(silent=True) or {}
    if isinstance(payload, dict):
        token = str(payload.get("visit_token") or "").strip()
        if token:
            return token
    return ""


def visit_token_from_request(req: Any | None = None) -> str:
    """Read opaque visit token from query, form, header, JSON, or cookie.

    Args:
        req: Flask ``request``; defaults to the active request when omitted.

    Returns:
        Trimmed token string, or ``""`` when absent.
    """
    token = explicit_visit_token_from_request(req)
    if token:
        return token
    return rejoin_token_from_cookie(req)


def resolve_student_live_context(
    school: Any,
    session: Any,
    req: Any | None = None,
) -> dict[str, Any] | None:
    """Resolve student live context from visit token (preferred) or Flask session.

    Visit tokens let multiple student tabs share one browser cookie without
    cross-talk: each tab sends its opaque ``v`` token on requests.

    Args:
        school: SchoolDB instance.
        session: Flask session mapping.
        req: Flask ``request``; defaults to the active request when omitted.

    Returns:
        Dict with ``offering``, ``class_id``, ``student_id``, ``live_session_id``,
        ``visit_token``, and ``codename``; or ``None`` when unresolved.
    """
    token = visit_token_from_request(req)
    if token:
        from auth import resolve_student_visit_token_for_request

        resolved = resolve_student_visit_token_for_request(
            school, token, allow_left=True
        )
        if resolved is not None:
            attendee = resolved["attendee"]
            session_row = resolved["session"]
            raw_class = resolved.get("class_id")
            if raw_class in (None, ""):
                row_map = session_row if isinstance(session_row, dict) else {}
                raw_class = row_map.get("class_id")
            if raw_class in (None, ""):
                raw_class = session.get("student_class_id")
            try:
                class_id = int(raw_class)
            except (TypeError, ValueError):
                return None
            if class_id <= 0:
                return None
            student_id = resolved.get("student_id")
            live_session_id = int(resolved["live_session_id"])
            unmatched = bool(resolved.get("unmatched")) or student_id in (
                None,
                "",
            )
            try:
                school.game.get_class(class_id)
                offering = school.get_offering(int(session_row["offering_id"]))
            except (KeyError, TypeError):
                return None
            student = None
            if not unmatched and student_id not in (None, ""):
                try:
                    student = school.game.get_student(class_id, int(student_id))
                except (KeyError, TypeError):
                    return None
            from school_db import roster_shown_name

            codename = roster_shown_name(student) or str(
                attendee.get("codename") or ""
            )
            return {
                "offering": offering,
                "class_id": class_id,
                "student_id": int(student_id) if student_id not in (None, "") else None,
                "live_session_id": live_session_id,
                "visit_token": token,
                "participant_uuid": str(
                    resolved.get("participant_uuid")
                    or attendee.get("participant_uuid")
                    or ""
                ),
                "codename": codename,
                "unmatched": unmatched,
            }
    offering_id = session.get("student_offering_id")
    class_id = session.get("student_class_id")
    student_id = session.get("student_id")
    unmatched = bool(session.get("student_unmatched"))
    if not offering_id or not class_id:
        return None
    if not unmatched and not student_id:
        return None
    try:
        offering = school.get_offering(int(offering_id))
    except KeyError:
        return None
    live_session_id = session.get("student_live_session_id")
    from school_db import roster_shown_name

    roster_name = ""
    if not unmatched and student_id not in (None, ""):
        try:
            roster_name = roster_shown_name(
                school.game.get_student(int(class_id), int(student_id))
            )
        except (KeyError, TypeError, ValueError):
            roster_name = ""
    return {
        "offering": offering,
        "class_id": int(class_id),
        "student_id": int(student_id) if student_id not in (None, "") else None,
        "live_session_id": int(live_session_id) if live_session_id else 0,
        "visit_token": str(session.get("student_visit_token") or ""),
        "participant_uuid": str(session.get("student_participant_uuid") or ""),
        "codename": roster_name or str(session.get("student_codename") or ""),
        "unmatched": unmatched,
    }


def student_url_with_token(endpoint: str, token: str, **kwargs: Any) -> str:
    """Build a student route URL scoped to a visit token.

    Args:
        endpoint: Flask endpoint name (for example ``student_home``).
        token: Opaque ``live_session_attendees.visit_token``.
        **kwargs: Extra ``url_for`` keyword arguments.

    Returns:
        Relative URL, with ``?v=`` appended when ``token`` is non-empty.
    """
    from flask import url_for

    cleaned = (token or "").strip()
    if cleaned:
        kwargs["v"] = cleaned
    return url_for(endpoint, **kwargs)


def clear_student_session_keys(session: Any) -> None:
    """Remove student-code keys without wiping a same-browser staff login.

    Args:
        session: Flask session mapping.
    """
    for key in STUDENT_SESSION_KEYS:
        session.pop(key, None)
    if session.get("role") == "student":
        session.pop("role", None)


def clear_live_student_session_keys(session: Any) -> None:
    """Drop live-class join keys while keeping PIN portal binding (MCK-208).

    Args:
        session: Flask session mapping.
    """
    for key in LIVE_STUDENT_SESSION_KEYS:
        session.pop(key, None)


def bind_student_session(
    session: Any,
    offering: dict[str, Any],
    cls: dict[str, Any],
    student: dict[str, Any] | None,
    *,
    live_session_id: int | None = None,
    session_code: str | None = None,
    visit_token: str | None = None,
    participant_uuid: str | None = None,
    unmatched: bool = False,
) -> None:
    """Store a student-code session (rostered or unmatched guest).

    Preserves an existing staff/IT Google login in the same browser cookie so
    a teacher testing student join in another tab does not lose Mark Attendance
    API auth (Begin Class Tracking).

    Student keys are non-permanent: access is gated on an active live
    attendee row, and ending the live session clears them on the next request.

    Args:
        session: Flask session mapping.
        offering: Course offering row.
        cls: Class section row.
        student: Roster row, or a synthetic dict with ``codename`` for guests.
        live_session_id: Active ``live_class_sessions.id`` when joining live.
        session_code: Ephemeral join code for this meeting (preferred over
            the durable offering code when provided).
        visit_token: Opaque attendee token for ``/student/s/<token>``.
        participant_uuid: Stable live-session person key.
        unmatched: True when the name is not on the class roster.
    """
    from school_db import first_name_only

    clear_student_session_keys(session)
    student = student or {}
    session["student_offering_id"] = int(offering["id"])
    session["student_live_code"] = (
        (session_code or "").strip().upper()
        or offering["live_access_code"]
    )
    session["student_course"] = offering["ontario_code"]
    session["student_class_id"] = int(cls["id"])
    sid = student.get("id")
    if sid not in (None, ""):
        session["student_id"] = int(sid)
    session["student_codename"] = first_name_only(
        str(student.get("codename") or student.get("first_name") or "")
    )
    session["student_unmatched"] = bool(unmatched or sid in (None, ""))
    if live_session_id is not None:
        session["student_live_session_id"] = int(live_session_id)
    token = (visit_token or "").strip()
    if token:
        session["student_visit_token"] = token
    pid = (participant_uuid or "").strip()
    if pid:
        session["student_participant_uuid"] = pid
    if not session.get("logged_in"):
        session["role"] = "student"
    # Live student access must not outlive the browser session as a permanent
    # cookie; the active-attendee gate clears keys when class ends.
    session.permanent = False


def next_student_endpoint(
    school: Any,
    class_id: int,
    student_id: int | None = None,
    *,
    visit_token: str = "",
    unmatched: bool = False,
) -> str:
    """Return the Flask endpoint after join / mood / character / legacy redirects.

    Order is mood (optional) → character (required) → home. After pick/skip
    (``student_mood_done``) or when a mood is already stored, continue to
    character. A stored ``character_key`` means the join flow is done, even
    when mood was skipped. Unmatched guests skip mood and character (no
    roster row to store a face or avatar on).

    When ``visit_token`` is set (multi-tab testing), cookie ``student_mood_done``
    from another tab is ignored unless it matches this visit token.

    Args:
        school: SchoolDB.
        class_id: Class primary key.
        student_id: Students primary key, or ``None`` for guests.
        visit_token: Opaque attendee token when routing a token-scoped visit.
        unmatched: True when this join is an unmatched guest.

    Returns:
        ``student_mood``, ``student_character``, or ``student_home``.
    """
    from flask import session

    if unmatched or student_id in (None, ""):
        return "student_home"
    student = school.game.get_student(class_id, int(student_id))
    if (student.get("character_key") or "").strip():
        return "student_home"
    if student.get("mood"):
        if not visit_token:
            session["student_mood_done"] = True
        return "student_character"
    session_token = str(session.get("student_visit_token") or "")
    if session.get("student_mood_done") and (
        not visit_token or visit_token == session_token
    ):
        return "student_character"
    return "student_mood"


def earned_avatar_keys(school: Any, class_id: int, student_id: int) -> tuple[str, ...]:
    """Reward avatars this roster row has earned (MCK-116).

    Reads the claimed rows of ``avatar_reward_grants`` (S1). A pick is a
    permanent unlock: nothing here ever removes one. The filter drops unknown
    keys and returns them in grid order. A school without the store (or a
    failed read) owns nothing, so the picker falls back to the six emoji.

    Args:
        school: ``SchoolDB`` for the request.
        class_id: Classes primary key of the roster row.
        student_id: Students primary key (one roster row per class).

    Returns:
        Owned keys from ``EARNED_CHARACTERS``, in grid order.
    """
    reader = getattr(school, "earned_avatar_keys", None)
    owned: set[str] = set()
    if callable(reader):
        try:
            owned = set(reader(int(class_id), int(student_id)))
        except Exception:  # noqa: BLE001 - the join flow must not break
            logging.getLogger(__name__).exception("earned avatar read failed")
            owned = set()
    return tuple(key for key in EARNED_CHARACTERS if key in owned)


def character_choices(earned_keys: tuple[str, ...] | list[str] = ()) -> list[dict[str, Any]]:
    """Avatars for the join screen: six emoji, then this student's earned SVGs.

    Args:
        earned_keys: Reward avatar keys the student owns (``earned_avatar_keys``).

    Returns:
        One dict per tile. Earned tiles carry ``earned: True`` and an ``img`` path.
    """
    choices: list[dict[str, Any]] = [
        {
            "key": key,
            "label": CHARACTER_AVATARS[key]["label"],
            "emoji": CHARACTER_AVATARS[key]["emoji"],
            "earned": False,
        }
        for key in STUDENT_CHARACTERS
    ]
    owned = set(earned_keys or ())
    choices.extend(
        {
            "key": key,
            "label": EARNED_AVATARS[key],
            "img": EARNED_AVATAR_SRC.format(key=key),
            "earned": True,
        }
        for key in EARNED_CHARACTERS
        if key in owned
    )
    return choices


def mood_choices() -> list[dict[str, str]]:
    """Top-row mood faces for the check-in screen (good / okay / not great)."""
    return [{"key": key, "label": MOOD_LABELS[key]} for key in CHECKIN_MOODS]


def mood_reselect_requested(value: str | None) -> bool:
    """True when the avatar screen sent the student back to mood.

    Args:
        value: The ``change`` query parameter.

    Returns:
        True for ``1``, ``true``, or ``yes``.
    """
    return (value or "").strip().lower() in {"1", "true", "yes"}




DASHBOARD_FOCUS_CATCHUP_KEY = "student_dashboard_focus_catchup"


def set_dashboard_focus_catchup(session: Any, catchup_token: str) -> None:
    """Remember which catch-up row to highlight after redirect (token stays server-side)."""
    cleaned = str(catchup_token or "").strip()[:80]
    if cleaned:
        session[DASHBOARD_FOCUS_CATCHUP_KEY] = cleaned


def pop_dashboard_focus_catchup(session: Any) -> str:
    """One-shot catch-up row focus token for the dashboard template."""
    return str(session.pop(DASHBOARD_FOCUS_CATCHUP_KEY, "") or "").strip()[:80]


def bind_pin_portal_session(
    session: Any,
    school: Any,
    class_id: int,
    student_id: int,
) -> None:
    """Sync Flask student keys from a catch-up portal session (MCK-207 / MCK-208).

    Catch-up sign-in stores ``catchup:<link_id>``; ``authorize_student_pin_change``
    and the dashboard both trust ``SchoolDB.catchup_portal_session_valid``. This
    helper only mirrors roster ids into the student-code keys ``student_required``
    expects. Does not clear staff login or store the raw PIN.

    Raises:
        PermissionError: No valid catch-up portal session for this student.
    """
    cid = int(class_id)
    sid = int(student_id)
    school.authorize_student_pin_change(cid, sid, session)
    from catchup_session import bind_global_student_session

    bind_global_student_session(session, school, cid, sid)


def resolve_pin_portal_context(school: Any, session: Any) -> dict[str, Any] | None:
    """Return class and student ids for a valid catch-up portal session (MCK-207)."""
    from catchup_session import peek_catchup_identity

    ident = peek_catchup_identity(session, school)
    if ident is None:
        return None
    try:
        class_id = int(ident.get("class_id"))
        student_id = int(ident.get("student_id"))
    except (TypeError, ValueError):
        return None
    if class_id <= 0 or student_id <= 0:
        return None
    return {"class_id": class_id, "student_id": student_id}
