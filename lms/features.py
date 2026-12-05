"""Per-teacher feature switches (MCK-345).

The registry says which keys a basic-plan teacher has. A ``pro`` plan
turns every registry key on. ``user_features`` stores a per-teacher
override. ``has_feature`` reads the override first and otherwise the plan
default. Students have no accounts: a live session uses the teacher who
owns it.

Gate tickets call :func:`feature_required` on the routes they own.
Students have no accounts, so a signed-out request follows the teacher
who owns the live session.
"""

from __future__ import annotations

import logging
from datetime import datetime
from functools import wraps
from typing import Any, Callable

logger = logging.getLogger(__name__)

PLAN_BASIC = "basic"
PLAN_PRO = "pro"

#: One registry. True means on for a basic-plan teacher.
#: Anything absent from this map is off. ``pro`` turns every listed key on.
FEATURE_REGISTRY: dict[str, bool] = {
    # Individual and group multiple choice.
    "mc_questions": True,
    # Individual and group ranking.
    "rank_questions": True,
    # Individual numeric answers.
    "numeric_questions": True,
    # Individual essay answers.
    "essay_questions": True,
    # Built-in live lesson decks.
    "live_slides": True,
    # Most recent class only.
    "catchup_links": True,
    # All past classes.
    "catchup_full": False,
    "celebrations": True,
    # Automated gradebook, attendance, and participation.
    "gradebook_tracking": True,
    # Rank game show, the public scoreboard, and celebrations.
    "game_show": True,
    # Google Slides / PowerPoint import.
    "slides_import": False,
    # Individual draw-and-submit. The teacher overview refreshes on tap
    # or a timer of 30 seconds or more, and is never streamed.
    "whiteboard_submit": True,
    # Real-time team whiteboards plus a live overview (pro).
    "whiteboard": False,
    "media": False,
    "team_draw": False,
    "group_draw": False,
    "portfolio_gdoc": False,
    "news_wire_extras": False,
    # Weekly student engagement report (MCK-543). Pro only.
    "weekly_engagement_report": False,
}

#: Registry keys with no teacher-facing screen yet. They gate code and show in
#: the IT console, but the teacher Settings plan table leaves them out until
#: the feature ships. Drop a key from this set in the PR that adds its screen.
UNRELEASED_FEATURE_KEYS: frozenset[str] = frozenset({"weekly_engagement_report"})

FEATURE_KEYS: tuple[str, ...] = tuple(FEATURE_REGISTRY)
BASIC_ON: tuple[str, ...] = tuple(
    key for key, enabled in FEATURE_REGISTRY.items() if enabled
)
BASIC_OFF: tuple[str, ...] = tuple(
    key for key, enabled in FEATURE_REGISTRY.items() if not enabled
)

#: Teacher Settings and admin plan tables (Wonder v1 labels for listed keys).
FEATURE_DISPLAY_LABELS: dict[str, str] = {
    "mc_questions": "Multiple choice",
    "rank_questions": "Ranking",
    "numeric_questions": "Numeric",
    "essay_questions": "Written response",
    "live_slides": "Live slides",
    "catchup_links": "Catch-up (last class)",
    "catchup_full": "Catch-up (all classes)",
    "celebrations": "Celebrations",
    "gradebook_tracking": "Attendance & participation",
    "game_show": "Rank game show",
    "slides_import": "Import Google Slides or PowerPoint",
    "whiteboard_submit": "Show Your Work",
    "whiteboard": "Whiteboards",
    "media": "Media",
    "team_draw": "Team draw",
    "group_draw": "Group draw",
    "portfolio_gdoc": "Portfolio to Google Doc",
    "news_wire_extras": "News wire extras",
    "weekly_engagement_report": "Weekly engagement report",
}

# school_settings key. Set after the first grant so a later boot does not
# turn every feature on for teachers who joined in between.
GRANDFATHER_MARKER = "mck345_feature_grandfather_v1"

USER_PLAN_DDL = "ALTER TABLE users ADD COLUMN plan TEXT NOT NULL DEFAULT 'basic'"

USER_FEATURES_DDL = """
CREATE TABLE IF NOT EXISTS user_features (
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    feature_key TEXT NOT NULL,
    enabled INTEGER NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (user_id, feature_key)
)
"""

TEACHER_FEATURE_AUDIT_DDL = """
CREATE TABLE IF NOT EXISTS teacher_feature_audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    admin_user_id INTEGER NOT NULL,
    teacher_user_id INTEGER NOT NULL,
    key TEXT NOT NULL,
    old_value TEXT,
    new_value TEXT,
    created_at TEXT NOT NULL
)
"""

TEACHER_FEATURE_AUDIT_INDEX_DDL = """
CREATE INDEX IF NOT EXISTS idx_teacher_feature_audit_teacher_created
ON teacher_feature_audit(teacher_user_id, created_at)
"""

TEACHER_FEATURE_AUDIT_NO_UPDATE = """
CREATE TRIGGER IF NOT EXISTS teacher_feature_audit_no_update
BEFORE UPDATE ON teacher_feature_audit
BEGIN
    SELECT RAISE(ABORT, 'teacher_feature_audit is append-only');
END
"""

TEACHER_FEATURE_AUDIT_NO_DELETE = """
CREATE TRIGGER IF NOT EXISTS teacher_feature_audit_no_delete
BEFORE DELETE ON teacher_feature_audit
BEGIN
    SELECT RAISE(ABORT, 'teacher_feature_audit is append-only');
END
"""

OVERRIDE_ON = "on"
OVERRIDE_OFF = "off"
OVERRIDE_PLAN = "plan"


def _now() -> str:
    """Local ISO timestamp without microseconds, matching ``school_db._now``."""
    return datetime.now().replace(microsecond=0).isoformat()


def feature_display_label(key: str) -> str:
    """Return the teacher-facing label for a registry key.

    Unknown keys fall back to the raw key so new flags still render.

    Args:
        key: Feature key in ``FEATURE_REGISTRY``.

    Returns:
        Wonder label when defined, else ``key``.
    """
    name = str(key or "").strip()
    return FEATURE_DISPLAY_LABELS.get(name, name)


def plan_comparison_rows() -> list[dict[str, Any]]:
    """Read-only Basic vs Pro rows derived from ``FEATURE_REGISTRY``.

    Pro includes every registry key. Basic follows each registry boolean.
    Keys in ``UNRELEASED_FEATURE_KEYS`` are left out.
    Prefer :func:`teacher_plan_comparison_rows` on the Settings page.

    Returns:
        Dicts with ``key``, ``label``, ``basic_included``, ``pro_only``.
    """
    rows: list[dict[str, Any]] = []
    for key in FEATURE_KEYS:
        if key in UNRELEASED_FEATURE_KEYS:
            continue
        basic_on = bool(FEATURE_REGISTRY.get(key, False))
        rows.append(
            {
                "key": key,
                "label": feature_display_label(key),
                "basic_included": basic_on,
                "pro_only": not basic_on,
            }
        )
    return rows


OVERRIDE_NOTE_SUMMARY_THRESHOLD = 4


def _teacher_plan_label(plan: str) -> str:
    """Capitalized plan word for override summary copy."""
    normalized = str(plan or PLAN_BASIC).strip().lower()
    if normalized == PLAN_PRO:
        return "Pro"
    return "Basic"


def teacher_plan_comparison_rows(
    user: Any, feature_flags: dict[str, bool] | None = None
) -> list[dict[str, Any]]:
    """Basic vs Pro plan table plus this teacher's effective access.

    ``effective_included`` follows :func:`has_feature` unless ``feature_flags``
    is supplied (preferred from :func:`feature_map` inside a request).

    Args:
        user: Signed-in staff user row.
        feature_flags: Optional precomputed map from :func:`feature_map`.

    Returns:
        Row dicts for ``staff/settings.html``.
    """
    flags = feature_flags if feature_flags is not None else feature_map(user)
    rows: list[dict[str, Any]] = []
    for key in FEATURE_KEYS:
        if key in UNRELEASED_FEATURE_KEYS:
            continue
        basic_on = bool(FEATURE_REGISTRY.get(key, False))
        effective = bool(flags.get(key, False))
        rows.append(
            {
                "key": key,
                "label": feature_display_label(key),
                "basic_included": basic_on,
                "pro_included": True,
                "effective_included": effective,
                "show_pro_badge": not basic_on and not effective,
            }
        )
    return rows


def feature_override_notes(school: Any, user: Any) -> list[str]:
    """Short lines for ``user_features`` rows that differ from the plan default.

    Grandfathered accounts with many matching-on rows get one summary instead
    of a long per-feature list.

    Args:
        school: Open school database.
        user: Signed-in teacher row.

    Returns:
        Summary or per-feature notes, empty when there are no diffs.
    """
    row = _as_user(user)
    if row is None:
        return []
    uid = int(row["id"])
    plan = str(row.get("plan") or PLAN_BASIC).strip().lower()
    if not plan:
        with school._lock:
            stored = school.conn.execute(
                "SELECT plan FROM users WHERE id = ?",
                (uid,),
            ).fetchone()
            plan = str(stored["plan"] or PLAN_BASIC).strip().lower() if stored else PLAN_BASIC
    diffs: list[tuple[str, bool]] = []
    with school._lock:
        overrides = school.conn.execute(
            """
            SELECT feature_key, enabled FROM user_features
            WHERE user_id = ?
            ORDER BY feature_key
            """,
            (uid,),
        ).fetchall()
    for item in overrides:
        key = str(item["feature_key"])
        if key not in FEATURE_REGISTRY:
            continue
        enabled = int(item["enabled"]) != 0
        if enabled == plan_default(plan, key):
            continue
        diffs.append((feature_display_label(key), enabled))
    if not diffs:
        return []
    plan_word = _teacher_plan_label(plan)
    if len(diffs) >= OVERRIDE_NOTE_SUMMARY_THRESHOLD:
        extra_on = sum(1 for _, on in diffs if on)
        extra_off = len(diffs) - extra_on
        if extra_off == 0:
            return [
                f"Your admin turned on {extra_on} features beyond your {plan_word} plan defaults."
            ]
        if extra_on == 0:
            return [
                f"Your admin turned off {extra_off} features from your {plan_word} plan defaults."
            ]
        return [
            "Your admin adjusted "
            f"{len(diffs)} features away from your {plan_word} plan defaults."
        ]
    notes: list[str] = []
    for label, enabled in diffs:
        if enabled:
            notes.append(f"{label} is on for your account")
        else:
            notes.append(f"{label} is off for your account")
    return notes


def plan_default(plan: str | None, key: str) -> bool:
    """Return the plan default for ``key``.

    ``basic`` uses the registry flag. ``pro`` turns on every registry key.
    A missing plan is basic. Unknown keys and any other plan are off.
    A per-teacher row still wins over this default.

    Args:
        plan: ``users.plan``, or None when the column is empty.
        key: Feature key.

    Returns:
        True when a teacher on this plan has the feature with no override.
    """
    normalized = (plan or PLAN_BASIC).strip().lower()
    name = str(key or "")
    if normalized == PLAN_PRO:
        return name in FEATURE_REGISTRY
    if normalized != PLAN_BASIC:
        return False
    return bool(FEATURE_REGISTRY.get(name, False))


def ensure_feature_schema(conn: Any) -> None:
    """Create ``user_features`` and add ``users.plan`` when it is missing.

    Safe to call on every boot. A second call does not rewrite the column.
    Also ensures the append-only teacher plan/override audit table and its
    triggers on the school sqlite connection.

    Args:
        conn: sqlite connection. The caller holds the boot lock.
    """
    conn.execute(USER_FEATURES_DDL)
    cols = {str(row[1]) for row in conn.execute("PRAGMA table_info(users)")}
    if "plan" not in cols:
        conn.execute(USER_PLAN_DDL)
    conn.execute(TEACHER_FEATURE_AUDIT_DDL)
    conn.execute(TEACHER_FEATURE_AUDIT_INDEX_DDL)
    conn.execute(TEACHER_FEATURE_AUDIT_NO_UPDATE)
    conn.execute(TEACHER_FEATURE_AUDIT_NO_DELETE)


def _it_allowlist() -> set[str]:
    """Emails allowed on the IT portal, lower-cased.

    Imported inside the call so this module can load during schema boot
    without an import cycle through auth.
    """
    try:
        from auth import it_emails
    except ImportError:
        from lms.auth import it_emails
    return {str(email).strip().lower() for email in it_emails() if str(email).strip()}


def _eligible_user_ids(conn: Any, allowlist: set[str]) -> list[int]:
    """User ids who keep every feature: staff, IT, allowlist, test invites.

    Args:
        conn: sqlite connection.
        allowlist: Lower-cased IT portal emails.

    Returns:
        Distinct ``users.id`` values, ascending.
    """
    emails = sorted(allowlist)
    email_sql = ""
    params: list[Any] = []
    if emails:
        marks = ",".join("?" * len(emails))
        email_sql = f"OR lower(u.email) IN ({marks})"
        params.extend(emails)
    rows = conn.execute(
        f"""
        SELECT DISTINCT u.id
        FROM users u
        LEFT JOIN staff_invites i
            ON i.user_id = u.id AND lower(i.kind) = 'test'
        WHERE lower(u.role) IN ('staff', 'it')
           OR COALESCE(u.is_test, 0) = 1
           OR i.id IS NOT NULL
           {email_sql}
        ORDER BY u.id
        """,
        params,
    ).fetchall()
    return [int(row["id"]) for row in rows]


def _grant_all_features_locked(conn: Any, allowlist: set[str]) -> dict[str, int]:
    """Upsert ``enabled = 1`` for every registry key on the launch cohort.

    A row that is already on is not rewritten, so ``updated_at`` stays.
    The caller holds ``school._lock``.

    Args:
        conn: sqlite connection.
        allowlist: Lower-cased IT portal emails.

    Returns:
        ``users`` in the cohort and ``rows_written`` (inserts and flips).
    """
    user_ids = _eligible_user_ids(conn, allowlist)
    stamp = _now()
    written = 0
    for user_id in user_ids:
        for key in FEATURE_KEYS:
            before = int(conn.total_changes)
            conn.execute(
                """
                INSERT INTO user_features (user_id, feature_key, enabled, updated_at)
                VALUES (?, ?, 1, ?)
                ON CONFLICT(user_id, feature_key) DO UPDATE SET
                    enabled = 1,
                    updated_at = excluded.updated_at
                WHERE user_features.enabled != 1
                """,
                (int(user_id), key, stamp),
            )
            if int(conn.total_changes) != before:
                written += 1
    return {"users": len(user_ids), "rows_written": written}


def migrate_existing_feature_access(school: Any) -> dict[str, int]:
    """Turn every registry feature on for the current launch cohort.

    Eligible accounts are staff, IT, the IT email allowlist, and
    test-invite accounts (``users.is_test`` or a test invite). Rows that
    are already on stay as they are, including ``updated_at``. A second
    call on the same cohort writes nothing.

    Args:
        school: Open ``SchoolDB`` or ``LovesDB``.

    Returns:
        ``users`` counted and ``rows_written``.
    """
    with school._lock:
        result = _grant_all_features_locked(school.conn, _it_allowlist())
    logger.info(
        "feature access migration users=%s rows_written=%s",
        result["users"],
        result["rows_written"],
    )
    return result


def grandfather_features_once(school: Any) -> dict[str, int]:
    """Grant the launch cohort once, then leave later teachers on basic.

    The marker lives in ``school_settings``. A second call writes no
    ``user_features`` rows and does not refresh the marker.

    Args:
        school: Open school database, after invite schema and any local seed.

    Returns:
        Migration counts plus ``applied`` (1 the first time, else 0).
    """
    with school._lock:
        school.conn.execute(
            """
            CREATE TABLE IF NOT EXISTS school_settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        existing = school.conn.execute(
            "SELECT value FROM school_settings WHERE key = ?",
            (GRANDFATHER_MARKER,),
        ).fetchone()
        if existing is not None:
            return {"applied": 0, "users": 0, "rows_written": 0}
        result = _grant_all_features_locked(school.conn, _it_allowlist())
        school.conn.execute(
            """
            INSERT OR IGNORE INTO school_settings (key, value, updated_at)
            VALUES (?, '1', ?)
            """,
            (GRANDFATHER_MARKER, _now()),
        )
    logger.info(
        "feature grandfather applied users=%s rows_written=%s",
        result["users"],
        result["rows_written"],
    )
    return {"applied": 1, **result}


def _school():
    """Return the Flask process school database.

    Imported lazily so schema boot does not cycle through auth.
    """
    try:
        from auth import school_db
    except ImportError:
        from lms.auth import school_db
    return school_db()


def _as_user(user: Any) -> dict[str, Any] | None:
    """Copy a user row into a dict, or None when there is no id."""
    if user is None:
        return None
    data = user if isinstance(user, dict) else dict(user)
    if data.get("id") in (None, ""):
        return None
    return data


def has_feature(user: Any, key: str) -> bool:
    """True when this teacher may use ``key``.

    A ``user_features`` row wins, including an override that turns a
    basic-on key off. With no row, the plan default applies. Unknown
    keys are off unless an override turns them on. A missing user is off.

    Args:
        user: Staff or IT user row (``users.id`` required).
        key: Feature key.

    Returns:
        Whether the feature is on for this teacher.
    """
    row = _as_user(user)
    if row is None:
        return False
    school = _school()
    with school._lock:
        override = school.conn.execute(
            """
            SELECT enabled FROM user_features
            WHERE user_id = ? AND feature_key = ?
            """,
            (int(row["id"]), str(key)),
        ).fetchone()
        if override is not None:
            return int(override["enabled"]) != 0
        plan = row.get("plan")
        if not plan:
            stored = school.conn.execute(
                "SELECT plan FROM users WHERE id = ?",
                (int(row["id"]),),
            ).fetchone()
            plan = stored["plan"] if stored is not None else PLAN_BASIC
    return plan_default(str(plan or PLAN_BASIC), str(key))


def set_feature_override(school: Any, user_id: int, key: str, enabled: bool) -> None:
    """Upsert one per-teacher override.

    Args:
        school: Open school database.
        user_id: ``users.id``.
        key: Feature key. Unknown keys are allowed so a later flag can
            be stored before it joins the registry.
        enabled: True turns the feature on for this teacher.
    """
    flag = 1 if enabled else 0
    with school._lock:
        school.conn.execute(
            """
            INSERT INTO user_features (user_id, feature_key, enabled, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(user_id, feature_key) DO UPDATE SET
                enabled = excluded.enabled,
                updated_at = excluded.updated_at
            """,
            (int(user_id), str(key), flag, _now()),
        )


def _session_teacher(session_id: int) -> dict[str, Any] | None:
    """The teacher who owns this live session, or None.

    The id is the server row. A student-supplied teacher id is never read.

    Args:
        session_id: ``live_class_sessions.id``.
    """
    try:
        sid = int(session_id)
    except (TypeError, ValueError):
        return None
    school = _school()
    with school._lock:
        row = school.conn.execute(
            "SELECT teacher_user_id FROM live_class_sessions WHERE id = ?",
            (sid,),
        ).fetchone()
    if row is None or row["teacher_user_id"] in (None, ""):
        return None
    teacher = school.get_user(int(row["teacher_user_id"]))
    return teacher or None


def feature_for_session(session_id: int, key: str) -> bool:
    """The owning teacher's flag for this live session.

    Students have no accounts and always follow that teacher. A missing
    session, or a session with no teacher, is off.

    Args:
        session_id: ``live_class_sessions.id``.
        key: Feature key.

    Returns:
        Whether the session's teacher has the feature.
    """
    teacher = _session_teacher(session_id)
    if not teacher:
        return False
    return has_feature(teacher, key)


def feature_map_for_session(session_id: int) -> dict[str, bool]:
    """Every registry flag for the teacher who owns this live session.

    Students have no accounts. The id is the server session row, not a
    teacher id from the phone. A missing session is all off.

    Args:
        session_id: ``live_class_sessions.id``.

    Returns:
        ``feature_key`` to whether it is on.
    """
    teacher = _session_teacher(session_id)
    if not teacher:
        return {key: False for key in FEATURE_KEYS}
    return feature_map(teacher)


def _positive_int(raw: Any) -> int | None:
    """Parse a session id, or None when it is not a positive integer."""
    if raw in (None, ""):
        return None
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return None
    if value <= 0:
        return None
    return value


def _session_id_from_request(kwargs: dict[str, Any]) -> int | None:
    """Live session id from the view kwargs, the request, or the student cookie.

    Students do not sign in as staff. Their live session id is stored on
    the Flask session after they join. A view that puts ``session_id``
    in the URL still wins over that cookie.

    Args:
        kwargs: Keyword arguments bound for the view.
    """
    for name in ("session_id", "live_session_id"):
        found = _positive_int(kwargs.get(name))
        if found is not None:
            return found
    try:
        from flask import has_request_context, request, session
    except ImportError:
        return None
    if not has_request_context():
        return None
    sources: list[Any] = [request.view_args or {}, request.args, request.form]
    payload = request.get_json(silent=True)
    if isinstance(payload, dict):
        sources.append(payload)
    for source in sources:
        if not source:
            continue
        for name in ("session_id", "live_session_id"):
            found = _positive_int(source.get(name))
            if found is not None:
                return found
    return _positive_int(session.get("student_live_session_id"))


def _owner_for_class(school: Any, class_id: int) -> dict[str, Any] | None:
    """The teacher stored on this class, or on its offering.

    Args:
        school: Open school database.
        class_id: Game-show ``classes.id``.
    """
    try:
        cls = school.game.get_class(int(class_id)) or {}
    except Exception:
        return None
    owner_id = cls.get("teacher_user_id")
    if owner_id in (None, "") and cls.get("offering_id"):
        try:
            offering = school.get_offering(int(cls["offering_id"])) or {}
        except Exception:
            offering = {}
        owner_id = offering.get("teacher_user_id")
    if owner_id in (None, ""):
        return None
    return school.get_user(int(owner_id))


def feature_map_for_catchup_token(token: str) -> dict[str, bool]:
    """Registry flags for the teacher who owns this catch-up's saved run.

    The token is the server catch-up row. A signed-in teacher is not
    consulted, and the token is not logged. The live session with this
    class and run key supplies the teacher. If that session is gone, the
    class owner is used. No owner is all off.

    Args:
        token: ``catchup_links.token``.

    Returns:
        ``feature_key`` to whether it is on.
    """
    flags = {key: False for key in FEATURE_KEYS}
    secret = str(token or "").strip()[:80]
    if not secret:
        return flags
    school = _school()
    with school._lock:
        link = school.conn.execute(
            "SELECT class_id, run_key FROM catchup_links WHERE token = ?",
            (secret,),
        ).fetchone()
    if link is None:
        return flags
    class_id = int(link["class_id"])
    run_key = str(link["run_key"] or "")
    teacher = None
    if run_key:
        with school._lock:
            session_row = school.conn.execute(
                """
                SELECT teacher_user_id FROM live_class_sessions
                WHERE class_id = ? AND run_key = ?
                ORDER BY id DESC LIMIT 1
                """,
                (class_id, run_key),
            ).fetchone()
        if session_row is not None and session_row["teacher_user_id"] not in (None, ""):
            teacher = school.get_user(int(session_row["teacher_user_id"]))
    if not teacher:
        teacher = _owner_for_class(school, class_id)
    if not teacher:
        return flags
    return feature_map(teacher)


def _catchup_surface() -> bool:
    """True when this request is a catch-up page or catch-up board API.

    Catch-up students have no account. The page and its board routes
    must not use a staff login that happens to share the browser.
    """
    try:
        from flask import has_request_context, request
    except ImportError:
        return False
    if not has_request_context():
        return False
    path = str(getattr(request, "path", "") or "")
    return path.startswith("/catchup/") or path.startswith("/api/catchup/")


def _catchup_token_from_request() -> str:
    """Token from the catch-up path. The query string is ignored.

    Canonical and legacy page URLs both end in the token. Board API
    paths keep it in ``/api/catchup/<token>/``.
    """
    try:
        from flask import has_request_context, request
    except ImportError:
        return ""
    if not has_request_context():
        return ""
    parts = [part for part in str(request.path or "").split("/") if part]
    if len(parts) >= 3 and parts[0] == "api" and parts[1] == "catchup":
        return str(parts[2])[:80]
    if len(parts) < 2 or parts[0] != "catchup":
        return ""
    return str(parts[-1])[:80]


def _student_surface() -> bool:
    """True when this request is a student page or a student API.

    Staff routes keep the signed-in teacher. A student has no account,
    so a staff login in the same browser must not decide their flags.
    """
    try:
        from flask import has_request_context, request
    except ImportError:
        return False
    if not has_request_context():
        return False
    path = str(getattr(request, "path", "") or "")
    if path.startswith("/student") or path.startswith("/api/student"):
        return True
    endpoint = str(getattr(request, "endpoint", "") or "")
    return endpoint.startswith("student_")


def _student_owner_session_id(kwargs: dict[str, Any]) -> int | None:
    """Live session the server stored when this student joined.

    The join cookie wins. A session id in the query string or body is
    ignored, so a phone cannot point at another teacher's room. View
    kwargs are used only when the cookie is empty and the view already
    resolved the join.

    Args:
        kwargs: View or ``deny_unless`` keyword arguments.
    """
    try:
        from flask import has_request_context, session
    except ImportError:
        return _positive_int(kwargs.get("session_id")) or _positive_int(
            kwargs.get("live_session_id")
        )
    if has_request_context():
        found = _positive_int(session.get("student_live_session_id"))
        if found is not None:
            return found
        try:
            from student_portal import visit_token_from_request
        except ImportError:
            from lms.student_portal import visit_token_from_request

        token = visit_token_from_request()
        if token:
            try:
                from auth import resolve_student_visit_token_for_request

                resolved = resolve_student_visit_token_for_request(
                    _school(), token, allow_left=True
                )
            except Exception:
                resolved = None
            if resolved is not None:
                visit_session = _positive_int(resolved.get("live_session_id"))
                if visit_session is not None:
                    return visit_session
    for name in ("session_id", "live_session_id"):
        found = _positive_int(kwargs.get(name))
        if found is not None:
            return found
    return None


def _caller_has_feature(key: str, kwargs: dict[str, Any]) -> bool:
    """Resolve the flag for this request.

    Student pages and student APIs follow the live session's owning
    teacher, even when a different staff user is signed in. Staff routes
    use the signed-in teacher, then a live session id on the request.

    Args:
        key: Feature key.
        kwargs: View keyword arguments, used to find a live session.
    """
    if _catchup_surface():
        return bool(feature_map_for_catchup_token(_catchup_token_from_request()).get(str(key)))
    if _student_surface():
        session_id = _student_owner_session_id(kwargs)
        if session_id is None:
            return False
        return feature_for_session(session_id, key)
    try:
        from auth import current_user
    except ImportError:
        from lms.auth import current_user
    try:
        user = current_user()
    except RuntimeError:
        user = None
    if user is not None:
        return has_feature(user, key)
    session_id = _session_id_from_request(kwargs)
    if session_id is None:
        return False
    return feature_for_session(session_id, key)


def features_for_page() -> dict[str, bool]:
    """Registry flags for the template on this request.

    Student pages use the live session's owning teacher. Catch-up pages
    use the teacher who owns that saved run. Staff pages use the
    signed-in teacher. A lookup failure is all off, so pro-only
    controls stay out of the HTML.

    Returns:
        ``feature_key`` to whether it is on. Booleans only.
    """
    flags = {key: False for key in FEATURE_KEYS}
    try:
        from flask import has_request_context
    except ImportError:
        return flags
    if not has_request_context():
        return flags
    try:
        if _catchup_surface():
            return feature_map_for_catchup_token(_catchup_token_from_request())
        if _student_surface():
            session_id = _student_owner_session_id({})
            if session_id is None:
                return flags
            return feature_map_for_session(session_id)
        try:
            from auth import current_user
        except ImportError:
            from lms.auth import current_user
        try:
            user = current_user()
        except RuntimeError:
            user = None
        if user is None:
            return flags
        return feature_map(user)
    except Exception:
        logger.exception("feature flags for this page failed")
        return flags


def feature_required(key: str) -> Callable:
    """Decorate a view so a missing feature answers 404.

    Staff and IT are checked with :func:`has_feature`. A student page
    or student API follows the live session's owning teacher, including
    when a different staff user is signed in on the same browser. A
    signed-out staff route uses :func:`feature_for_session` when the
    view names a live session. Off is 404, not 403.

    Args:
        key: Feature key that must be on.

    Returns:
        A decorator for a Flask view.
    """

    def decorator(view: Callable) -> Callable:
        """Attach the feature check to ``view``."""

        @wraps(view)
        def wrapped(*args: Any, **kwargs: Any):
            """Return 404 when ``key`` is off for this caller."""
            if not _caller_has_feature(key, kwargs):
                from flask import abort

                abort(404)
            return view(*args, **kwargs)

        return wrapped

    return decorator


def feature_required_any(*keys: str) -> Callable:
    """Decorate a view so it runs when any listed key is on.

    Off for every listed key is 404. The same caller rules as
    :func:`feature_required` apply. An empty key list is always off.

    Args:
        keys: Feature keys. One on-key is enough.

    Returns:
        A decorator for a Flask view.
    """

    def decorator(view: Callable) -> Callable:
        """Attach the any-key check to ``view``."""

        @wraps(view)
        def wrapped(*args: Any, **kwargs: Any):
            """Return 404 when every listed key is off for this caller."""
            if not any(_caller_has_feature(key, kwargs) for key in keys):
                from flask import abort

                abort(404)
            return view(*args, **kwargs)

        return wrapped

    return decorator


def deny_unless(key: str, **kwargs: Any) -> None:
    """Abort 404 when the current caller does not have ``key``.

    Use this inside one branch of a view that also serves an ungated
    method. ``kwargs`` are the view arguments, used to find a live session
    when nobody is signed in.

    Args:
        key: Feature key that must be on.
        kwargs: View keyword arguments.
    """
    if _caller_has_feature(key, kwargs):
        return
    from flask import abort

    abort(404)


def feature_map(user: Any) -> dict[str, bool]:
    """Every registry flag for ``user``.

    Missing users are all off. The map is booleans only.

    Args:
        user: Staff or IT user row.

    Returns:
        ``feature_key`` to whether it is on.
    """
    return {key: has_feature(user, key) for key in FEATURE_KEYS}


def limits_apply(user: Any) -> bool:
    """True when this teacher is on the free caps.

    A ``pro`` plan is not capped. The launch grant turns ``catchup_full``
    on, and that grant is the same "keep everything" mark, so those
    teachers are not capped either. A missing user is capped.

    Args:
        user: Staff or IT user row.
    """
    row = _as_user(user)
    if row is None:
        return True
    if str(row.get("plan") or PLAN_BASIC).strip().lower() == PLAN_PRO:
        return False
    return not has_feature(row, "catchup_full")


def grant_testing_login(user: Any) -> None:
    """Turn every registry key on after a staff login in a Flask test app.

    The launch grant runs at boot, before a test calls ``register_staff``.
    Existing suites then sign in through the mock Google callback and
    expect the full product. Production leaves this function unused
    because ``TESTING`` is off. A second login does not rewrite rows that
    are already on.

    Args:
        user: User row. Roles other than staff and IT are ignored.
    """
    try:
        from flask import current_app, has_app_context
    except ImportError:
        return
    if not has_app_context() or not current_app.config.get("TESTING"):
        return
    row = _as_user(user)
    if row is None:
        return
    if str(row.get("role") or "").strip().lower() not in {"staff", "it"}:
        return
    school = _school()
    with school._lock:
        stamp = _now()
        for key in FEATURE_KEYS:
            school.conn.execute(
                """
                INSERT INTO user_features (user_id, feature_key, enabled, updated_at)
                VALUES (?, ?, 1, ?)
                ON CONFLICT(user_id, feature_key) DO UPDATE SET
                    enabled = 1,
                    updated_at = excluded.updated_at
                WHERE user_features.enabled != 1
                """,
                (int(row["id"]), key, stamp),
            )
        school.conn.commit()
