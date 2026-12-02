"""Google OAuth, first-login email 2-step, and student-code sessions."""

from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import json
import os
import secrets
import sqlite3
import threading
import time
import urllib.parse
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo
from functools import wraps
from typing import Any, Callable

import requests
from google.auth.transport import requests as google_auth_requests
from google.oauth2 import id_token as google_id_token
from flask import (
    Flask,
    abort,
    current_app,
    has_request_context,
    jsonify,
    make_response,
    redirect,
    render_template,
    request,
    session,
    url_for,
)

import email_service
from live_class_constants import (
    MOCK_SLIDES_READ_REFRESH_TOKEN,
    MOCK_SLIDES_REFRESH_TOKEN,
    SLIDES_READONLY_SCOPE,
    SLIDES_SCOPES,
    is_slides_operator_email,
    slides_read_scopes_ok,
)
from school_db import (
    STAFF_2FA_DAILY,
    STAFF_2FA_EVERY_SIGN_IN,
    SchoolDB,
    access_campaign_tags,
)
from local_dev_seed import local_dev_login_enabled
from paths import DEFAULT_IT_EMAIL, SCHOOL_NAME, SCHOOL_SHORT, public_brand
from student_portal import (
    bind_student_session,
    clear_rejoin_cookie,
    clear_student_session_keys,
    next_student_endpoint,
    rejoin_token_from_cookie,
    set_rejoin_cookie,
    visit_token_from_request,
)

# MCK-120 Student Code join limiter. Every failed submission counts: a
# wrong code, a name miss, "already in class", a permanent class code, an
# empty name. Successful joins never count. All windows are rolling.
#
# A whole class shares one school IP, so the per-IP limits are sized for
# ~30 students with typos, and a quiet key keeps one safe path: the right
# live code plus a roster-matched name (or the roster picker, or a guest
# name where the teacher allows guests) still joins.
#
# Quiet: every failure gets the same 429 body, so valid and invalid codes
#   look identical. Reached by a key (IP) or by the whole site.
# Blocked: even the safe path is refused. Reached by one IP (gets the 429)
#   or one live session (its code then answers exactly like an invalid
#   code) failing far more than a class could. A visit-token rejoin to the
#   same session still works.
STUDENT_JOIN_WRONG_CODE_WINDOW_S = 600
# Failures from one client IP (IPv6 by /64) before that IP goes quiet.
STUDENT_JOIN_WRONG_CODE_LIMIT = 80
# Failures from one client IP before it is blocked, for an IP with no
# successful join in the window. 30 students x 8 misses.
STUDENT_JOIN_IP_BLOCK_LIMIT = 240
# The block for an IP that has had a successful join in the window: a
# school NAT at the bell (3 classes x 28 x 3 typos = 252) must not lock
# out the students still joining. Still a hard backstop.
STUDENT_JOIN_IP_JOINED_BLOCK_LIMIT = 600
# Failed joins naming one live session's code before new joins to it are
# blocked (name guessing after a code is found). 30 students x 5 misses.
STUDENT_JOIN_SESSION_FAIL_LIMIT = 150
# Most one client IP can add to one run's session count, so a single IP
# (or one school NAT) cannot block a class on its own.
STUDENT_JOIN_SESSION_PER_IP_LIMIT = 50
# Failures across every IP before the whole site goes quiet (spread-out
# guessing). A busy period start is a few hundred.
STUDENT_JOIN_GLOBAL_FAIL_LIMIT = 2000
STUDENT_JOIN_LOCKED_MSG = "Too many attempts. Try again in a few minutes."

VERIFY_RESEND_COOLDOWN_SEC = 90
# Wrong guesses on /verify-email before the code is refused, even if it matches.
VERIFY_MAX_GUESSES = 5
# A staff sign-in code stops working this long after it was issued.
# Re-sign-in reuses a code only inside this window (not the old 15 minutes).
VERIFY_CODE_TTL_SEC = 10 * 60


def _log_slides_oauth_failure(exc: BaseException, *, kind: str) -> None:
    """Log a Slides token exchange failure without codes or tokens.

    The exception text can echo the authorization code or a refresh
    token, so the log keeps the exception type and HTTP status only.

    Args:
        exc: ``requests`` failure from the token endpoint.
        kind: ``read`` for the live-class grant, ``deck`` for lesson decks.
    """
    response = getattr(exc, "response", None)
    status = getattr(response, "status_code", None)
    current_app.logger.error(
        "Google Slides %s token exchange failed (%s status=%s)",
        kind,
        type(exc).__name__,
        status,
    )


def _env_flag(name: str) -> bool:
    """True when an env var is a common truthy string."""
    return (os.getenv(name) or "").strip().lower() in {"1", "true", "yes", "on"}


def privileged_mfa_required() -> bool:
    """True when env forces email 2SV on every staff/IT sign-in.

    Admin Settings own the usual cadence (default: first login). This flag is
    an emergency override; ``FLASK_ENV=production`` no longer implies it.
    """
    return _env_flag("REQUIRE_PRIVILEGED_MFA")


def _toronto_today() -> date:
    """Calendar date in America/Toronto for daily 2FA windows."""
    return datetime.now(ZoneInfo("America/Toronto")).date()


def _stamp_toronto_date(raw: str | None) -> date | None:
    """Parse a stored ISO timestamp into an America/Toronto calendar date.

    Args:
        raw: ``users.last_login_at`` or similar.

    Returns:
        The school-local date, or None when missing/invalid.
    """
    if not raw:
        return None
    try:
        parsed = datetime.fromisoformat(str(raw))
    except ValueError:
        return None
    zone = ZoneInfo("America/Toronto")
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=zone)
    return parsed.astimezone(zone).date()


def staff_2fa_challenge_required(user: dict[str, Any]) -> bool:
    """True when this Google login must complete the Resend email code.

    Args:
        user: Allowlisted staff/IT row.
    """
    if local_dev_login_enabled():
        return False
    if not user.get("verified_at"):
        return True
    if privileged_mfa_required():
        return True
    mode = school_db().staff_2fa_mode()
    if mode == STAFF_2FA_EVERY_SIGN_IN:
        return True
    if mode == STAFF_2FA_DAILY:
        last = _stamp_toronto_date(user.get("last_login_at"))
        return last is None or last < _toronto_today()
    return False


def _valid_ip(raw: str | None) -> str:
    """``raw`` stripped when it parses as an IP address, else ""."""
    text = str(raw or "").strip()
    try:
        ipaddress.ip_address(text)
    except ValueError:
        return ""
    return text


def _socket_peer() -> str:
    """The TCP peer address, before any ``ProxyFix`` rewrite.

    ``ProxyFix`` (production) copies the rightmost ``X-Forwarded-For`` hop
    into ``remote_addr`` and keeps the real peer under
    ``werkzeug.proxy_fix.orig``. Reading the original means no XFF value
    is ever used, even on a host that runs with ``FLASK_ENV=production``
    and no proxy in front.
    """
    orig = request.environ.get("werkzeug.proxy_fix.orig") or {}
    return str(orig.get("REMOTE_ADDR") or request.environ.get("REMOTE_ADDR") or "")[:120]


def trusted_client_ip() -> str:
    """Client IP for the join limiter and audit rows (MCK-120).

    Never reads ``X-Forwarded-For``: its leftmost hop is whatever the
    client sent, and the rightmost is Fly's own anycast IP.

    * On Fly (``FLY_APP_NAME`` set), Fly's proxy sets ``Fly-Client-IP`` to
      the address it accepted the connection from. Production sits behind
      Fly's proxy only (Cloudflare is DNS-only, see DEPLOY.md).
    * Otherwise, or if that header is missing: the TCP socket peer. On the
      box tip hosts and in tests that is the client's own address, so
      clients on different loopback addresses (127.0.0.2, 127.0.0.3...) or
      test-client ``REMOTE_ADDR`` values get separate limiter keys. A
      client-sent ``Fly-Client-IP`` is ignored off Fly.

    Returns:
        IP string (may be "" outside a request).
    """
    try:
        if os.environ.get("FLY_APP_NAME"):
            fly = _valid_ip(request.headers.get("Fly-Client-IP"))
            if fly:
                return fly
        return _socket_peer()
    except RuntimeError:
        return ""


def join_limit_ip_key(ip: str) -> str:
    """Limiter key for one client: IPv4 as is, IPv6 by its /64.

    One home, phone, or school gets a whole IPv6 /64, so keying on the full
    address would let a single client rotate through 2**64 keys.
    """
    text = str(ip or "").strip()
    try:
        addr = ipaddress.ip_address(text)
    except ValueError:
        return f"ip:{text[:120] or 'unknown'}"
    if addr.version == 6:
        mapped = addr.ipv4_mapped
        if mapped is not None:
            return f"ip:{mapped}"
        return f"ip:{ipaddress.ip_network(f'{addr}/64', strict=False)}"
    return f"ip:{addr}"


def join_limit_session_key(session: Any) -> str:
    """Limiter key for failed joins against one live run.

    Keyed on the run, not the row: End then Start can reuse the same
    ``live_class_sessions.id`` with a new code, and the new run must not
    inherit the old run's failures. ``run_key`` is a fresh UUID on every
    Start; rows from before that column fall back to their join code,
    which also rotates on Start.

    Args:
        session: ``live_class_sessions`` row (dict or sqlite Row).

    Returns:
        ``"session:<id>:<run>"``.
    """
    row = dict(session)
    run = str(row.get("run_key") or "").strip()
    if not run:
        run = "code-" + str(row.get("session_code") or "").strip().upper()
    return f"session:{int(row['id'])}:{run}"


def join_limit_ok_key(ip_key: str) -> str:
    """Key counting one IP's successful joins (relaxes its hard block)."""
    return f"ok:{ip_key}"


def join_limit_pair_key(session_key: str, ip_key: str) -> str:
    """Key counting one IP's failures against one run (per-IP session cap)."""
    return f"{session_key}|{ip_key}"


def request_client_ip() -> str:
    """Client IP for audit rows (``trusted_client_ip``, MCK-120)."""
    return trusted_client_ip()


def _verification_age_seconds(user: dict[str, Any]) -> float | None:
    """Seconds since the verification stamp, compared in UTC.

    ``verification_sent_at`` is stored as a UTC ISO timestamp. A stamp with
    no offset is treated as UTC so a local clock cannot stretch the window.

    Args:
        user: Allowlisted user row.
    """
    raw = user.get("verification_sent_at")
    if not raw:
        return None
    try:
        sent = datetime.fromisoformat(str(raw))
    except ValueError:
        return None
    if sent.tzinfo is None:
        sent = sent.replace(tzinfo=timezone.utc)
    else:
        sent = sent.astimezone(timezone.utc)
    return max(0.0, (datetime.now(timezone.utc) - sent).total_seconds())


def _verification_code_expired(user: dict[str, Any]) -> bool:
    """True when the stored sign-in code is missing a stamp or past its TTL.

    Args:
        user: Allowlisted user row.
    """
    age = _verification_age_seconds(user)
    if age is None:
        return True
    return age >= VERIFY_CODE_TTL_SEC


def _secret_equal(stored: object, presented: object) -> bool:
    """Constant-time equality for OAuth state and the staff sign-in code.

    Empty values never match. Both sides are compared with
    ``hmac.compare_digest`` so a mismatch does not stop at the first
    differing character.

    Args:
        stored: Value saved on the session or user row.
        presented: Value from the request.
    """
    left = str(stored or "")
    right = str(presented or "")
    if not left or not right:
        return False
    return hmac.compare_digest(left.encode("utf-8"), right.encode("utf-8"))



def google_client_id() -> str:
    """Return the configured Web OAuth client id, or empty."""
    return (os.getenv("GOOGLE_CLIENT_ID") or "").strip()


def google_client_secret() -> str:
    """Return the configured Web OAuth client secret, or empty."""
    return (os.getenv("GOOGLE_CLIENT_SECRET") or "").strip()


def mock_login_enabled() -> bool:
    """True when the offline account picker replaces real Google OAuth.

    Two cases use it: Flask ``TESTING`` (so unit tests stay offline) and
    ``LOCAL_DEV_LOGIN=1`` in ``lms/.env`` (so a laptop can sign in without
    registering ``127.0.0.1`` as a Google redirect URI). Production never sets
    the flag, so the live site always uses real OAuth.
    """
    if current_app.config.get("TESTING"):
        return True
    return local_dev_login_enabled()


def _local_dev_accounts(portal: str) -> list[dict[str, Any]]:
    """List IT and staff for one-click local sign-in on either portal.

    Args:
        portal: ``it`` or ``staff``. Staff rows on the Admin picker still
            land in the staff shell (they cannot enter ``/it``).

    Returns:
        User dicts, or an empty list if the database is unavailable.
    """
    del portal  # both pickers show the same allowlisted people
    try:
        users = school_db().list_staff()
    except Exception:  # noqa: BLE001 - picker must never break the login page
        return []
    allowed = it_emails()
    out = []
    for user in users:
        email = str(user.get("email") or "").lower()
        is_it = user.get("role") == "it" or email in allowed
        if user.get("role") not in {"staff", "it"} and not is_it:
            continue
        out.append(user)
    return out


def google_credentials_present() -> bool:
    """True when the Web OAuth client id and secret are configured.

    Unlike ``google_oauth_ready``, this ignores ``LOCAL_DEV_LOGIN``. Login can
    stay on the offline picker while Connect Google Slides still talks to
    Google.
    """
    return bool(google_client_id() and google_client_secret())


def google_oauth_ready() -> bool:
    """True when this process should redirect to real Google accounts.

    Flask ``TESTING`` and local dev login always use the mock picker, even
    when ``lms/.env`` carries production credentials.
    """
    if mock_login_enabled():
        return False
    return google_credentials_present()


# Quit still redirects to ``/?ended=1``. The sentence is not rendered on
# the landing page (MCK-516) and must not be copied into a phone payload.
CLASS_ENDED_JOIN_NOTE = (
    "This class has ended. Your teacher will share a new code for the next class."
)


def landing_kwargs(**extra: Any) -> dict[str, Any]:
    """Template context for the public landing page."""
    from celebration import WONDER_COPY

    ctx = {
        **public_brand(),
        "google_client_id": google_client_id() if google_oauth_ready() else "",
        "one_tap_auto": False,
        "student_error": None,
        "oauth_ready": google_oauth_ready(),
        "student_candidates": [],
        "student_code": "",
        "student_name": "",
        "celebration_copy": {
            "page_title": WONDER_COPY["page_title"],
            "coming_soon_line": WONDER_COPY["coming_soon_line"],
            "coming_soon_sub": WONDER_COPY["coming_soon_sub"],
        },
        "access_utm": _landing_access_utm(),
    }
    ctx.update(extra)
    return ctx


def _landing_access_utm() -> dict[str, str]:
    """Campaign tags to keep on the landing request-access links.

    Blank tags are omitted so a visit with no campaign still links to
    ``/request-access``. Unknown query keys are ignored. Values are not logged.

    Returns:
        Non-empty ``utm_*`` tags from the current request, or an empty dict.
    """
    if not has_request_context():
        return {}
    return {
        key: value
        for key, value in access_campaign_tags(request.args).items()
        if value
    }


def it_emails() -> set[str]:
    """Return emails allowed on the IT portal (env ``IT_EMAILS`` plus default)."""
    emails = {DEFAULT_IT_EMAIL.lower()}
    extra = (os.getenv("IT_EMAILS") or "").strip()
    if extra:
        emails.update(part.strip().lower() for part in extra.split(",") if part.strip())
    return emails


def school_db() -> SchoolDB:
    """Return the process SchoolDB attached to the Flask app."""
    from flask import current_app

    db = current_app.config.get("SCHOOL_DB")
    if db is None:
        raise RuntimeError("School database is not initialized")
    return db


def resolve_student_visit_token_for_request(
    school: Any,
    token: str,
    *,
    allow_left: bool = False,
) -> dict[str, Any] | None:
    """Resolve a visit token at most once per HTTP request (MCK-592).

    Student polls hit ``student_required``, ``resolve_student_live_context``,
    and feature gates separately; memoizing here drops duplicate Postgres
    ``resolve`` calls on the same token.

    Args:
        school: Open ``SchoolDB``.
        token: ``live_session_attendees.visit_token``.
        allow_left: When True, include attendees already marked left.

    Returns:
        A read-only copy with the same shape as
        :meth:`SchoolDB.resolve_student_visit_token`.
    """
    from flask import request

    cleaned = (token or "").strip()
    if not cleaned:
        return None
    if not has_request_context():
        return school.resolve_student_visit_token(cleaned, allow_left=allow_left)
    memo_key = "lloves.mck592.visit_token_cache"
    cache = request.environ.get(memo_key)
    if cache is None:
        cache = {}
        request.environ[memo_key] = cache
    key = (cleaned, bool(allow_left))
    if key in cache:
        return _copy_resolved_visit_token(cache[key])
    resolved = school.resolve_student_visit_token(cleaned, allow_left=allow_left)
    cache[key] = resolved
    return _copy_resolved_visit_token(resolved)


def _copy_resolved_visit_token(
    resolved: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """Return a shallow copy so callers cannot mutate the request memo.

    Args:
        resolved: ``resolve_student_visit_token`` payload, or ``None``.
    """
    if resolved is None:
        return None
    attendee = resolved.get("attendee")
    session_row = resolved.get("session")
    item = dict(resolved)
    if isinstance(attendee, dict):
        item["attendee"] = dict(attendee)
    if isinstance(session_row, dict):
        item["session"] = dict(session_row)
    return item


def _tap_staff_class_list(db: SchoolDB, live_session_id: int, student_id: Any) -> None:
    """Wake the staff LiveNewsWire so ClassList repaints on a student join.

    Since LiveNewsWire (#166) the staff tab polls ``/state`` only every
    ``FALLBACK_POLL_MS`` (20s) and otherwise waits for a postcard. A join
    wrote no postcard, so new students sat off the roster until the slow
    poll. This emits one staff-only ``flag_work`` tap (students never see
    it, so a join wave is not a fan-out to every student tab). The staff
    tab light-fetches ``/state`` and paints the attendee.

    Wire faults are swallowed: the join already committed.

    Args:
        db: SchoolDB.
        live_session_id: ``live_class_sessions.id``.
        student_id: Roster id of the joiner, or ``None`` for a guest.
    """
    try:
        from live_news_wire import (
            emit_session_news,
            flag_work_event,
            teacher_state_seq,
        )

        seq = teacher_state_seq(db, live_session_id)
        emit_session_news(
            db,
            live_session_id,
            [flag_work_event("join", seq, student_id=student_id)],
        )
    except Exception:  # noqa: BLE001 - join must not fail on a wire tap
        pass


#: ``next`` may only land on the teacher or Admin portals (#250 gate LOW):
#: never ``/logout``, ``/auth/...`` (Slides consent) or a public page.
_NEXT_PREFIXES = ("/staff", "/it")


def _safe_next_url(next_url: str | None) -> str | None:
    """Return a same-site relative redirect target when safe.

    Only ``/staff…`` and ``/it…`` paths, printable ASCII only (no control
    characters, DEL, spaces, or Unicode look-alikes such as fullwidth
    slashes, U+2028 or U+202E), no ``//host`` and no backslashes.
    """
    if not next_url or not next_url.startswith("/") or next_url.startswith("//"):
        return None
    if any(not (0x21 <= ord(ch) <= 0x7E) for ch in next_url) or "\\" in next_url:
        return None
    path = next_url.split("?", 1)[0].split("#", 1)[0]
    # #269 gate: decode first (repeatedly, so %252e%252e and mixed case are
    # caught), then refuse dot segments, backslashes and empty segments, then
    # allowlist the decoded path.
    decoded = path
    for _ in range(4):
        step = urllib.parse.unquote(decoded)
        if step == decoded:
            break
        decoded = step
    else:
        return None
    if "\\" in decoded or "//" in decoded:
        return None
    if any(not (0x21 <= ord(ch) <= 0x7E) for ch in decoded):
        return None
    if any(seg in {".", ".."} for seg in decoded.split("/")):
        return None
    if not any(decoded == p or decoded.startswith(p + "/") for p in _NEXT_PREFIXES):
        return None
    return next_url


def _clear_session_keeping_next() -> None:
    """``session.clear()`` but keep the saved post-login destination.

    MCK-183: the email-code step and the final sign-in both clear the
    session. Without this, ``/welcome`` (or any ``next=``) was lost and the
    teacher landed on the plain Dashboard.
    """
    saved = _safe_next_url(session.get("google_oauth_next"))
    session.clear()
    if saved:
        session["google_oauth_next"] = saved


def _with_query(path: str, **params: str) -> str:
    """Append query params to a relative path.

    Args:
        path: Same-site path, possibly already with a query string.
        params: Keys to set or replace.

    Returns:
        Path with the extra query pairs.
    """
    parsed = urllib.parse.urlsplit(path)
    query = dict(urllib.parse.parse_qsl(parsed.query, keep_blank_values=True))
    query.update({key: value for key, value in params.items() if value})
    return urllib.parse.urlunsplit(
        (
            parsed.scheme,
            parsed.netloc,
            parsed.path,
            urllib.parse.urlencode(query),
            parsed.fragment,
        )
    )


def slides_connect_uses_mock() -> bool:
    """True when Connect Google Slides should skip accounts.google.com.

    Unit tests stay offline. Local ``LOCAL_DEV_LOGIN`` still uses real Slides
    OAuth when ``GOOGLE_CLIENT_ID`` / ``SECRET`` are set, so Shawn can connect
    Drive without turning off the offline sign-in picker.
    """
    if current_app.config.get("TESTING"):
        return True
    return not google_credentials_present()


def _google_redirect_uri() -> str:
    """OAuth callback URL from env or the current host."""
    configured = (os.getenv("GOOGLE_REDIRECT_URI") or "").strip()
    if configured:
        return configured
    scheme = request.headers.get("X-Forwarded-Proto", request.scheme)
    return f"{scheme}://{request.host}/auth/google/callback"


def _google_slides_redirect_uri() -> str:
    """OAuth callback for incremental Slides/Drive connect (not login)."""
    configured = (os.getenv("GOOGLE_SLIDES_REDIRECT_URI") or "").strip()
    if configured:
        return configured
    scheme = request.headers.get("X-Forwarded-Proto", request.scheme)
    return f"{scheme}://{request.host}/auth/google/slides/callback"


def _google_slides_read_redirect_uri() -> str:
    """OAuth callback for the live-class Slides read-only grant."""
    configured = (os.getenv("GOOGLE_SLIDES_READ_REDIRECT_URI") or "").strip()
    if configured:
        return configured
    scheme = request.headers.get("X-Forwarded-Proto", request.scheme)
    return f"{scheme}://{request.host}/auth/google/slides-read/callback"


def establish_user_session(user: dict[str, Any], *, portal: str) -> None:
    """Persist a logged-in Flask session after Google + (optional) 2SV.

    Args:
        user: ``users`` row.
        portal: ``staff`` or ``it`` — which shell to land in.
    """
    _clear_session_keeping_next()
    session["logged_in"] = True
    session["user_id"] = int(user["id"])
    session["email"] = user["email"]
    session["role"] = user["role"]
    session["portal"] = portal
    session["display_name"] = user.get("display_name") or user["email"]
    session.permanent = True
    db = school_db()
    db.record_login(int(user["id"]))
    try:
        db.record_access_event(
            action="login.success",
            resource_type="session",
            actor_user_id=int(user["id"]),
            actor_role=str(user.get("role") or portal),
            tenant_id=db.tenant_id_of(user),
            resource_id=portal,
            ip=request_client_ip(),
        )
    except Exception:  # noqa: BLE001 - login must not fail if audit write fails
        pass


def begin_pending_2sv(user: dict[str, Any], *, portal: str) -> None:
    """Hold a pending first-login session until the email code matches.

    The saved ``next`` survives, so the code step lands where she was going.
    """
    _clear_session_keeping_next()
    session["pending_2sv"] = True
    session["pending_user_id"] = int(user["id"])
    session["pending_portal"] = portal
    session["email"] = user["email"]
    session.permanent = True


def current_user() -> dict[str, Any] | None:
    """Return the signed-in staff/IT user, or None."""
    if not session.get("logged_in"):
        return None
    user_id = session.get("user_id")
    if not user_id:
        return None
    user = school_db().get_user_by_id(int(user_id))
    if not user:
        session.clear()
        return None
    if user.get("archived_at"):
        session.clear()
        return None
    return user


def _api_auth_error(message: str = "Authentication required.", status: int = 401):
    """Return a JSON auth failure for staff/IT API routes.

    Args:
        message: Error string shown in the UI.
        status: HTTP status (401 or 403).
    """
    return jsonify({"ok": False, "error": message}), status


def login_required(f: Callable) -> Callable:
    """Require a staff/IT Google session."""

    @wraps(f)
    def decorated(*args, **kwargs):
        if current_user() is None:
            if request.path.startswith("/api/"):
                return _api_auth_error()
            return redirect(url_for("landing"))
        return f(*args, **kwargs)

    return decorated


def staff_required(f: Callable) -> Callable:
    """Require Staff portal (IT email may use this portal too)."""

    @wraps(f)
    def decorated(*args, **kwargs):
        user = current_user()
        if user is None:
            if request.path.startswith("/api/"):
                return _api_auth_error()
            # MCK-183: keep where she was going (e.g. /staff/welcome).
            next_url = None
            if request.method == "GET":
                next_url = _safe_next_url(request.full_path.rstrip("?"))
            if next_url and next_url != url_for("staff_home"):
                return redirect(url_for("auth_google", portal="staff", next=next_url))
            return redirect(url_for("auth_google", portal="staff"))
        portal = session.get("portal")
        if portal == "it" and user["role"] == "it":
            # Shawn clicked IT; staff routes still allowed for the IT email.
            return f(*args, **kwargs)
        if portal != "staff" and user["role"] != "it":
            if request.path.startswith("/api/"):
                return _api_auth_error("Ask Admin to grant access.", 403)
            return render_template(
                "forbidden.html",
                message="Ask Admin to grant access.",
            ), 403
        return f(*args, **kwargs)

    return decorated


def it_required(f: Callable) -> Callable:
    """Require the IT portal and an IT role / IT email."""

    @wraps(f)
    def decorated(*args, **kwargs):
        user = current_user()
        if user is None:
            if request.path.startswith("/api/"):
                return _api_auth_error()
            return redirect(url_for("auth_google", portal="it"))
        email = str(user.get("email") or "").lower()
        if user["role"] != "it" and email not in it_emails():
            return render_template(
                "forbidden.html",
                message="Ask Admin to grant access.",
            ), 403
        return f(*args, **kwargs)

    return decorated


def it_admin_404(f: Callable) -> Callable:
    """Require IT admin; everyone else (including staff) gets 404."""

    @wraps(f)
    def decorated(*args, **kwargs):
        user = current_user()
        if user is None:
            abort(404)
        email = str(user.get("email") or "").lower()
        if user["role"] != "it" and email not in it_emails():
            abort(404)
        return f(*args, **kwargs)

    return decorated


def student_required(f: Callable) -> Callable:
    """Require a student-code session (no Google).

    Also allows a valid ``visit_token`` query param,
    ``X-Student-Visit-Token`` header, or the httpOnly rejoin cookie so
    multiple student tabs can coexist and refresh can auto-resume while the
    live session is still active.
    """

    @wraps(f)
    def decorated(*args, **kwargs):
        from student_portal import visit_token_from_request

        token = visit_token_from_request()
        if token:
            try:
                resolved = resolve_student_visit_token_for_request(
                    school_db(), token, allow_left=True
                )
            except Exception as exc:
                from live_presence import LivePresenceUnavailable, note_presence_blip

                if not isinstance(exc, LivePresenceUnavailable):
                    raise
                # The visit-token check runs before the view's retry handler.
                note_presence_blip(f"student gate path={request.path}")
                if request.path.startswith("/api/student/board/"):
                    response = jsonify(
                        {
                            "ok": False,
                            "error": "Board is busy — try again.",
                            "retry": True,
                        }
                    )
                    response.headers["Retry-After"] = "2"
                    return response, 503
                if request.path.startswith("/api/"):
                    from live_presence import (
                        LivePresenceDialInFlight,
                        presence_unavailable_retry_after_seconds,
                    )

                    response = jsonify(
                        {
                            "ok": True,
                            "error": "state unavailable",
                            "status": "waiting",
                            "retry": True,
                        }
                    )
                    response.headers["Retry-After"] = str(presence_unavailable_retry_after_seconds(exc))
                    return response
                resolved = None
            if resolved is not None:
                return f(*args, **kwargs)
        if not session.get("student_offering_id") and not session.get("student_class_id"):
            response = redirect(url_for("landing"))
            if request.path.startswith("/student/home"):
                response.headers["Cache-Control"] = "no-store"
            return response
        return f(*args, **kwargs)

    return decorated


def staff_or_student_scoreboard(f: Callable) -> Callable:
    """Allow staff session or a student-code session scoped to a course."""

    @wraps(f)
    def decorated(*args, **kwargs):
        if current_user() is not None:
            return f(*args, **kwargs)
        if session.get("student_offering_id") or session.get("student_class_id"):
            return f(*args, **kwargs)
        if request.path.startswith("/api/"):
            return _api_auth_error()
        return redirect(url_for("landing"))

    return decorated


def _send_first_login_code(user: dict[str, Any], *, force: bool = False) -> tuple[str, bool]:
    """Generate and store a 6-digit code; email it when delivery is configured.

    Args:
        user: Allowlisted user row.
        force: When True (Resend button), mint a new code unless the
            shorter resend cooldown is still running on a live code.

    Returns:
        ``(code, emailed)``. ``emailed`` is True when Resend/SMTP accepted
        the message, or when an existing code is reused so the verify page
        still says to check email. A code is reused only when it is younger
        than ``VERIFY_CODE_TTL_SEC`` and not locked. Otherwise a new code is
        stored and emailed. Production never puts the code on the verify
        page. New codes are drawn with ``secrets``.
    """
    db = school_db()
    fresh = db.get_user_by_id(int(user["id"])) or user
    existing = str(fresh.get("verification_code") or "")
    age = _verification_age_seconds(fresh)
    locked = int(fresh.get("verification_attempts") or 0) >= VERIFY_MAX_GUESSES
    still_live = (
        bool(existing)
        and age is not None
        and age < VERIFY_CODE_TTL_SEC
        and not locked
    )
    # Resend keeps its short cooldown so a double-click does not mint twice.
    if still_live and (not force or age < VERIFY_RESEND_COOLDOWN_SEC):
        return existing, True
    code = f"{secrets.randbelow(900000) + 100000}"
    db.set_verification_code(int(fresh["id"]), code)
    name = fresh.get("display_name") or fresh["email"].split("@")[0]
    emailed = email_service.send_verification_email(fresh["email"], name, code)
    return code, emailed


# Shown for every credential-path failure so the caller cannot tell which check failed.
_GOOGLE_SIGN_IN_FAILED = "Google One Tap authentication failed."
_GOOGLE_ISSUERS = frozenset(
    {"accounts.google.com", "https://accounts.google.com"}
)
# Inside the 10–30 second window QA asked for. Applied to exp, nbf, and iat.
_GOOGLE_CLOCK_SKEW_SEC = 20
_GOOGLE_CERT_FETCH_TIMEOUT_SEC = 5
_GOOGLE_CERT_CACHE_TTL_SEC = 60 * 60
# One forced refetch per worker when a token's kid is missing from the cache.
_GOOGLE_CERT_REFRESH_INTERVAL_SEC = 60
_GOOGLE_CERTS_URL = google_id_token._GOOGLE_OAUTH2_CERTS_URL
_GOOGLE_TOKEN_SEEN_DDL = """
CREATE TABLE IF NOT EXISTS google_id_token_seen (
    token_key TEXT PRIMARY KEY,
    expires_at INTEGER NOT NULL
)
"""

_cert_cache_lock = threading.Lock()
_cert_cache: dict[str, tuple[float, bytes]] = {}
_cert_refresh_mono = 0.0
_cert_transport: "_CachedGoogleCertRequest | None" = None
_cert_transport_lock = threading.Lock()


class _CachedCertResponse:
    """Signing-key response reused from the in-process cache."""

    def __init__(self, data: bytes) -> None:
        """Store the cert-document bytes.

        Args:
            data: JSON body previously fetched from Google's cert endpoint.
        """
        self.status = 200
        self.data = data

    @property
    def headers(self) -> dict[str, str]:
        """Empty headers. Verification only reads the cert body."""
        return {}


class _CachedGoogleCertRequest(google_auth_requests.Request):
    """Fetch Google signing keys with a short timeout and reuse them.

    A fresh cache entry is returned without a network call. A failed fetch
    propagates so the caller rejects the sign-in.
    """

    def __call__(
        self,
        url,
        method="GET",
        body=None,
        headers=None,
        timeout=_GOOGLE_CERT_FETCH_TIMEOUT_SEC,
        **kwargs,
    ):
        """Return cached signing keys or fetch them with a short timeout.

        Args:
            url: Cert endpoint.
            method: HTTP method. Google's helper uses GET.
            body: Unused for the cert fetch.
            headers: Optional request headers.
            timeout: Ignored. The fetch always uses the short timeout.
            **kwargs: Passed through to the underlying session on a miss.

        Returns:
            A response with ``status`` and ``data``.
        """
        cached = _cached_google_certs(url)
        if cached is not None:
            return cached
        response = super().__call__(
            url,
            method=method,
            body=body,
            headers=headers,
            timeout=_GOOGLE_CERT_FETCH_TIMEOUT_SEC,
            **kwargs,
        )
        if getattr(response, "status", None) == 200:
            data = getattr(response, "data", b"") or b""
            if isinstance(data, str):
                data = data.encode("utf-8")
            _store_google_certs(url, bytes(data))
        return response


def _cached_google_certs(url: str) -> _CachedCertResponse | None:
    """Return a fresh cached cert body, or None when a fetch is required.

    Args:
        url: Cert endpoint used as the cache key.
    """
    now = time.monotonic()
    with _cert_cache_lock:
        row = _cert_cache.get(url)
        if row is None:
            return None
        stored_at, data = row
        if now - stored_at > _GOOGLE_CERT_CACHE_TTL_SEC:
            _cert_cache.pop(url, None)
            return None
        return _CachedCertResponse(data)


def _store_google_certs(url: str, data: bytes) -> None:
    """Remember a successful cert response until the cache window ends.

    Args:
        url: Cert endpoint.
        data: Response body. This is Google's public key document, not a credential.
    """
    with _cert_cache_lock:
        _cert_cache[url] = (time.monotonic(), data)


def _clear_google_cert_cache() -> None:
    """Drop cached signing keys and the per-worker refresh clock.

    Tests call this between cases. A rotation refetch uses
    ``_take_cert_refresh`` so it does not reset the rate limit.
    """
    global _cert_refresh_mono
    with _cert_cache_lock:
        _cert_cache.clear()
        _cert_refresh_mono = 0.0


def _take_cert_refresh() -> bool:
    """Clear cached signing keys if this worker may refetch them.

    At most one rotation refetch is allowed per minute on this process.
    Other workers keep their own clocks.

    Returns:
        True when the cache was cleared and a fetch should run.
    """
    global _cert_refresh_mono
    now = time.monotonic()
    with _cert_cache_lock:
        if now - _cert_refresh_mono < _GOOGLE_CERT_REFRESH_INTERVAL_SEC:
            return False
        _cert_refresh_mono = now
        _cert_cache.clear()
        return True


def _unverified_jwt_header(raw_token: str) -> dict[str, Any] | None:
    """Read a JWT header without trusting the signature.

    Args:
        raw_token: Posted credential.

    Returns:
        Header mapping, or None when the header is not JSON.
    """
    try:
        segment = str(raw_token).split(".", 2)[0]
        padded = segment + "=" * (-len(segment) % 4)
        payload = base64.urlsafe_b64decode(padded.encode("ascii"))
        header = json.loads(payload.decode("utf-8"))
    except (ValueError, UnicodeError, json.JSONDecodeError):
        return None
    if not isinstance(header, dict):
        return None
    return header


def _cert_document_has_kid(data: bytes, kid: str) -> bool | None:
    """Whether a cached cert document lists this key id.

    Args:
        data: JSON body from Google's cert endpoint.
        kid: Key id from the token header.

    Returns:
        True or False for a cert map or JWK set. None when the body is not
        a cert document.
    """
    try:
        document = json.loads(data.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError):
        return None
    if not isinstance(document, dict):
        return None
    keys = document.get("keys")
    if isinstance(keys, list):
        for item in keys:
            if isinstance(item, dict) and item.get("kid") == kid:
                return True
        return False
    return kid in document


def _cached_cert_missing_kid(raw_token: str) -> bool:
    """True when cached signing keys do not include this token's kid.

    Args:
        raw_token: Posted credential.
    """
    header = _unverified_jwt_header(raw_token)
    if header is None:
        return False
    kid = header.get("kid")
    if not isinstance(kid, str) or not kid.strip():
        return False
    with _cert_cache_lock:
        row = _cert_cache.get(_GOOGLE_CERTS_URL)
    if row is None:
        return False
    return _cert_document_has_kid(row[1], kid) is False


def _google_cert_transport() -> _CachedGoogleCertRequest:
    """Return the process-wide cert transport.

    One session is reused so sign-in does not open a new connection every time.
    """
    global _cert_transport
    with _cert_transport_lock:
        if _cert_transport is None:
            _cert_transport = _CachedGoogleCertRequest()
        return _cert_transport


def _unix_claim(value: object) -> float | None:
    """Parse a numeric JWT time claim.

    Args:
        value: Claim value from a verified payload.

    Returns:
        Seconds since the epoch, or None when the value is not numeric.
    """
    if isinstance(value, bool) or value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _google_token_seen_key(raw_token: str, claims: dict[str, Any]) -> str:
    """Return the replay key: a jti, or a hash when the token has no jti.

    The raw credential is never the stored value.

    Args:
        raw_token: Posted credential.
        claims: Verified claims.

    Returns:
        A short primary key for ``google_id_token_seen``.
    """
    jti = claims.get("jti")
    if isinstance(jti, str):
        jti = jti.strip()
        if jti and len(jti) <= 128:
            return "jti:" + jti
    digest = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
    return "h:" + digest


def _abort_google_token_seen(conn: sqlite3.Connection, *, own: bool, started: bool) -> None:
    """Undo only the replay write.

    An outer transaction on the shared connection is left open.

    Args:
        conn: School database connection.
        own: True when this write opened the transaction.
        started: True when a transaction or savepoint was opened.
    """
    if not started:
        return
    try:
        if own:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            return
        conn.execute("ROLLBACK TO google_id_token_seen")
        conn.execute("RELEASE google_id_token_seen")
    except sqlite3.Error:
        return


def _consume_google_id_token(raw_token: str, claims: dict[str, Any]) -> bool:
    """Record this credential until it expires. False when it was already used.

    Expired rows are deleted in the same write so the table stays small.
    The raw credential is not stored. When the shared connection already
    has a transaction open, the write uses a savepoint and does not commit
    that transaction.

    Args:
        raw_token: Posted credential, hashed only when there is no jti.
        claims: Verified claims, including ``exp``.

    Returns:
        True the first time this credential is accepted.
    """
    expires_at = _unix_claim(claims.get("exp"))
    if expires_at is None:
        return False
    keep_until = int(expires_at) + _GOOGLE_CLOCK_SKEW_SEC
    key = _google_token_seen_key(raw_token, claims)
    now = int(datetime.now(timezone.utc).timestamp())
    db = school_db()
    with db._lock:
        conn = db.conn
        own = False
        started = False
        try:
            conn.execute(_GOOGLE_TOKEN_SEEN_DDL)
            own = not conn.in_transaction
            if own:
                conn.execute("BEGIN IMMEDIATE")
            else:
                conn.execute("SAVEPOINT google_id_token_seen")
            started = True
            conn.execute(
                "DELETE FROM google_id_token_seen WHERE expires_at <= ?",
                (now,),
            )
            conn.execute(
                "INSERT INTO google_id_token_seen (token_key, expires_at) VALUES (?, ?)",
                (key, keep_until),
            )
            if own:
                conn.execute("COMMIT")
            else:
                conn.execute("RELEASE google_id_token_seen")
        except sqlite3.IntegrityError:
            _abort_google_token_seen(conn, own=own, started=started)
            return False
        except Exception:  # noqa: BLE001 - a store failure must not open a session
            _abort_google_token_seen(conn, own=own, started=started)
            return False
    return True


def _google_sign_in_failed():
    """Return the generic Google sign-in failure page.

    Signature, claim, cookie, and subject-mismatch failures all use this
    response. Nothing about the token is included.
    """
    return (
        render_template("forbidden.html", message=_GOOGLE_SIGN_IN_FAILED),
        401,
    )


def _google_gis_csrf_ok() -> bool:
    """True when the GIS double-submit cookie matches the posted value.

    Google Identity Services sets ``g_csrf_token`` as a cookie and repeats
    it in the POST body. A missing or different value is a failed sign-in.
    """
    return _secret_equal(
        request.cookies.get("g_csrf_token"),
        request.form.get("g_csrf_token"),
    )


def _google_sub_conflicts(user: dict[str, Any], google_sub: str) -> bool:
    """True when the stored Google subject is present and different.

    An empty stored subject may be linked once. A different subject is a
    failed login and must not replace the stored one.

    Args:
        user: Allowlisted user row.
        google_sub: Subject from the verified Google identity.

    Returns:
        True when the stored subject must be left unchanged.
    """
    stored = str(user.get("google_sub") or "")
    incoming = str(google_sub or "")
    return bool(stored and incoming and stored != incoming)


def _google_time_claims_ok(claims: dict[str, Any], now: float) -> bool:
    """Apply the clock-skew window to exp, nbf, and iat.

    google-auth checks exp and iat when it verifies a signature. It does
    not check nbf, and a test double can return claims without those checks,
    so the window is applied here as well.

    Args:
        claims: Verified claim mapping.
        now: Current time as seconds since the epoch.

    Returns:
        True when exp, nbf, and iat sit inside the skew window.
    """
    skew = _GOOGLE_CLOCK_SKEW_SEC
    issued_at = _unix_claim(claims.get("iat"))
    expires_at = _unix_claim(claims.get("exp"))
    if issued_at is None or expires_at is None:
        return False
    if now < issued_at - skew:
        return False
    if expires_at + skew < now:
        return False
    if "nbf" in claims and claims.get("nbf") is not None:
        not_before = _unix_claim(claims.get("nbf"))
        if not_before is None or not_before > now + skew:
            return False
    return True


def _google_verified_claims(raw_token: str, client_id: str) -> dict[str, Any]:
    """Verify the signature against the current signing-key cache.

    Args:
        raw_token: Posted credential value.
        client_id: Configured Google client id.

    Returns:
        Claim mapping from google-auth.

    Raises:
        Exception: Any verifier or transport failure. Callers fail closed.
    """
    claims = google_id_token.verify_oauth2_token(
        raw_token,
        _google_cert_transport(),
        client_id,
        clock_skew_in_seconds=_GOOGLE_CLOCK_SKEW_SEC,
    )
    if not isinstance(claims, dict):
        raise ValueError("verified claims were not a mapping")
    return claims


def _verify_google_id_token(raw_token: str) -> dict[str, Any] | None:
    """Verify a Google ID token and return its claims.

    google-auth checks the signature against cached signing keys. When the
    token's key id is missing from that cache, the cache is cleared and
    verification runs once more. That refetch is limited to once a minute
    per worker and uses the short cert timeout. A failed fetch rejects the
    sign-in. This function then requires the audience to match the
    configured client id, a Google accounts issuer, exp, nbf, and iat
    inside the clock-skew window, and ``email_verified`` true. A credential
    is accepted once. Any failure returns None. The token is not logged
    or stored.

    Args:
        raw_token: Posted credential value.

    Returns:
        Claim mapping, or None when verification fails.
    """
    client_id = google_client_id()
    if not client_id or not str(raw_token or "").strip():
        return None
    try:
        claims = _google_verified_claims(raw_token, client_id)
    except Exception:  # noqa: BLE001 - fail closed; do not return verifier text
        if not _cached_cert_missing_kid(raw_token) or not _take_cert_refresh():
            return None
        try:
            claims = _google_verified_claims(raw_token, client_id)
        except Exception:  # noqa: BLE001 - second fetch or verify failed closed
            return None
    if claims.get("aud") != client_id:
        return None
    if claims.get("iss") not in _GOOGLE_ISSUERS:
        return None
    now = datetime.now(timezone.utc).timestamp()
    if not _google_time_claims_ok(claims, now):
        return None
    if claims.get("email_verified") is not True:
        return None
    if not _consume_google_id_token(raw_token, claims):
        return None
    return claims


def _finish_google_identity(
    *,
    email: str,
    google_sub: str,
    name: str | None,
    portal: str,
):
    """Allowlist check, optional 2SV, then redirect to the right shell.

    Args:
        email: Google account email.
        google_sub: Google ``sub``.
        name: Display name.
        portal: Requested ``staff`` or ``it``.

    Returns:
        Flask redirect, 403 for an unknown account, or 401 when the Google
        subject does not match the one already stored.
    """
    db = school_db()
    email_key = (email or "").strip().lower()
    # Reject a different subject before invite acceptance or any other write.
    existing = db.get_user_by_google_sub(google_sub) or db.get_user_by_email(email_key)
    if existing is not None and _google_sub_conflicts(existing, google_sub):
        session.pop("google_oauth_next", None)
        return _google_sign_in_failed()

    invite_page = _check_pending_invite(email)
    if invite_page is not None:
        return invite_page
    user = db.get_user_by_google_sub(google_sub) or db.get_user_by_email(email_key)
    if not user:
        session.pop("google_oauth_next", None)
        return render_template(
            "forbidden.html",
            message=(
                "This Google account is not registered with ALC yet. "
                "Request access below and we will get back to you."
            ),
            show_request_access=True,
        ), 403
    if user.get("archived_at"):
        session.clear()
        return redirect(url_for("landing"))
    if _google_sub_conflicts(user, google_sub):
        session.pop("google_oauth_next", None)
        return _google_sign_in_failed()
    stored_sub = str(user.get("google_sub") or "")
    if google_sub and stored_sub != str(google_sub):
        user = db.link_google(int(user["id"]), str(google_sub), name)
    elif name and not user.get("display_name"):
        user = db.link_google(int(user["id"]), stored_sub or str(google_sub), name)

    portal_key = "it" if portal == "it" else "staff"
    email_l = str(user["email"]).lower()
    is_it = user["role"] == "it" or email_l in it_emails()

    if portal_key == "it" and not is_it:
        if local_dev_login_enabled():
            portal_key = "staff"
        else:
            session.pop("google_oauth_next", None)
            return render_template(
                "forbidden.html",
                message="Ask Admin to grant access.",
            ), 403
    if portal_key == "staff" and user["role"] not in {"staff", "it"} and not is_it:
        session.pop("google_oauth_next", None)
        return render_template(
            "forbidden.html",
            message="This Google account is not registered. Ask IT, or request access from the home page.",
        ), 403

    try:
        from features import grant_testing_login
    except ImportError:
        from lms.features import grant_testing_login
    grant_testing_login(user)

    needs_mfa = staff_2fa_challenge_required(user)
    if needs_mfa:
        _code, emailed = _send_first_login_code(user)
        begin_pending_2sv(user, portal=portal_key)
        return redirect(url_for("verify_email", sent="1" if emailed else "0"))

    establish_user_session(user, portal=portal_key)
    return _post_login_redirect(portal_key)


def _check_pending_invite(email: str):
    """MCK-183 I3: match the Google account against an invite link.

    The invite id is in the session from ``/invite/<token>``. A different
    Google account gets the mismatch page and is **not** signed in; the
    invite stays unused. A match marks the invite used (single use) and sets
    the post-login destination to ``/staff/welcome``. A stale invite (used,
    expired or revoked meanwhile) is dropped and sign-in carries on.

    Args:
        email: Google account email.

    Returns:
        A response to show instead of signing in, or ``None`` to continue.
    """
    invite_id = session.get("pending_invite_id")
    if not invite_id:
        return None
    import staff_invites

    db = school_db()
    row = staff_invites.get_invite(db, int(invite_id))
    if row is None or staff_invites.invite_status(row) != "pending":
        session.pop("pending_invite_id", None)
        return None
    google_email = (email or "").strip().lower()
    invite_email = str(row.get("email") or "").strip().lower()
    if google_email != invite_email:
        _invite_audit(
            db,
            action="invite.mismatch",
            resource_type="staff",
            resource_id=row.get("user_id"),
            detail={"invite_id": row.get("id")},
            ip=request.remote_addr,
        )
        return render_template(
            "invite.html",
            state="mismatch",
            invite_email=invite_email,
            google_email=google_email,
            retry_url=url_for(
                "auth_google",
                portal="staff",
                next=url_for("staff_welcome"),
                login_hint=invite_email,
            ),
            school_name=SCHOOL_NAME,
        )
    staff_invites.mark_accepted(db, int(row["id"]))
    _invite_audit(
        db,
        action="invite.accept",
        resource_type="staff",
        actor_user_id=row.get("user_id"),
        actor_role="staff",
        resource_id=row.get("user_id"),
        detail={"invite_id": row.get("id")},
        ip=request.remote_addr,
    )
    session.pop("pending_invite_id", None)
    session["google_oauth_next"] = url_for("staff_welcome")
    return None


def _invite_audit(db: Any, **event: Any) -> None:
    """Audit an invite sign-in step; never block sign-in on the audit log."""
    try:
        db.record_access_event(**event)
    except Exception:  # noqa: BLE001 - audit must not break sign-in
        current_app.logger.warning("invite audit failed", exc_info=True)


def _post_login_redirect(portal: str):
    """Send a fully authenticated user to IT or staff home."""
    next_url = _safe_next_url(session.pop("google_oauth_next", None))
    if next_url:
        return redirect(next_url)
    if portal == "it":
        return redirect(url_for("it_dashboard"))
    return redirect(url_for("staff_home"))


def _disconnect_student_live_if_bound() -> None:
    """Best-effort: mark the bound student left and wipe mood/character.

    No-op when the Flask session is not a live-session student join.
    Explicit Leave / logout still set ``left_at``; tab close does not.
    """
    from student_portal import visit_token_from_request

    token = visit_token_from_request() or session.get("student_visit_token")
    if token:
        try:
            school_db().disconnect_live_session_by_visit_token(
                str(token), clear_mood=True
            )
        except Exception:  # noqa: BLE001 - disconnect must never block logout
            return
        return
    live_session_id = session.get("student_live_session_id")
    student_id = session.get("student_id")
    if not live_session_id or not student_id:
        return
    try:
        school_db().disconnect_live_session_student(
            int(live_session_id),
            int(student_id),
            clear_mood=True,
        )
    except Exception:  # noqa: BLE001 - disconnect must never block logout
        return



def register_auth_routes(app: Flask) -> None:
    """Attach Google, verify, logout, and student-code routes."""
    try:
        from features import feature_required
    except ImportError:
        from lms.features import feature_required

    @app.route("/auth/google")
    def auth_google():
        """Start Google OAuth, or the test mock / setup page when OAuth is off."""
        portal = (request.args.get("portal") or "staff").strip().lower()
        if portal not in {"staff", "it"}:
            portal = "staff"
        session["oauth_portal"] = portal
        next_url = _safe_next_url(request.args.get("next"))
        if next_url:
            session["google_oauth_next"] = next_url
        else:
            # A fresh sign-in without next drops any abandoned one (#250 LOW).
            session.pop("google_oauth_next", None)

        user = current_user()
        if user and user.get("verified_at"):
            email_l = str(user["email"]).lower()
            is_it = user["role"] == "it" or email_l in it_emails()
            if portal == "it" and is_it:
                session["portal"] = "it"
                session.pop("google_oauth_next", None)
                return redirect(url_for("it_dashboard"))
            if portal == "staff" and (user["role"] in {"staff", "it"} or is_it):
                session["portal"] = "staff"
                session.pop("google_oauth_next", None)
                return redirect(next_url or url_for("staff_home"))

        if not google_oauth_ready():
            if mock_login_enabled():
                app.logger.warning(
                    "Local dev login is on; using the offline account picker."
                )
                return render_template(
                    "google_auth.html",
                    portal=portal,
                    school=public_brand()["school_display"],
                    known_accounts=_local_dev_accounts(portal),
                )
            app.logger.warning(
                "GOOGLE_CLIENT_ID / GOOGLE_CLIENT_SECRET are not set; OAuth is off."
            )
            return render_template(
                "google_setup.html",
                portal=portal,
                school=public_brand()["school_display"],
                school_name=SCHOOL_NAME,
                redirect_uri=_google_redirect_uri(),
            ), 503

        state = secrets.token_urlsafe(32)
        session["google_oauth_state"] = state
        params = {
            "client_id": google_client_id(),
            "redirect_uri": _google_redirect_uri(),
            "response_type": "code",
            "scope": "openid email profile",
            "state": state,
            "prompt": "select_account",
        }
        # MCK-183 I3: pre-select the invited Google account.
        hint = (request.args.get("login_hint") or "").strip()
        if hint and "@" in hint and len(hint) <= 200:
            params["login_hint"] = hint
        google_auth_url = (
            "https://accounts.google.com/o/oauth2/v2/auth?"
            + urllib.parse.urlencode(params)
        )
        return redirect(google_auth_url)

    @app.route("/auth/google/callback", methods=["GET", "POST"])
    def auth_google_callback():
        """Complete OAuth, a verified GIS credential, or mock Google login."""
        portal = session.get("oauth_portal") or request.args.get("portal") or "staff"
        client_id = google_client_id()
        client_secret = google_client_secret()
        oauth_ready = google_oauth_ready()

        jwt_token = request.form.get("credential")
        if jwt_token:
            # Cookie check first so a bad post never reaches the verifier.
            payload = (
                _verify_google_id_token(jwt_token) if _google_gis_csrf_ok() else None
            )
            if not payload:
                return _google_sign_in_failed()
            email = payload.get("email")
            google_id = payload.get("sub")
            name = payload.get("name") or payload.get("given_name")
            if not email or not google_id:
                return _google_sign_in_failed()
            return _finish_google_identity(
                email=str(email),
                google_sub=str(google_id),
                name=str(name) if name else None,
                portal=portal,
            )

        if not oauth_ready:
            if not mock_login_enabled():
                return redirect(url_for("auth_google", portal=portal))
            email = request.args.get("email")
            name = request.args.get("name") or (email.split("@")[0] if email else None)
            if not email:
                return redirect(url_for("landing"))
            google_id = f"mock_google_{email.strip().lower()}"
            return _finish_google_identity(
                email=email, google_sub=google_id, name=name, portal=portal
            )

        code = request.args.get("code")
        state = request.args.get("state")
        stored_state = session.pop("google_oauth_state", None)
        if not code or not _secret_equal(stored_state, state):
            return render_template(
                "forbidden.html",
                message="Google authentication failed: state mismatch.",
            ), 401
        try:
            token_resp = requests.post(
                "https://oauth2.googleapis.com/token",
                data={
                    "code": code,
                    "client_id": client_id,
                    "client_secret": client_secret,
                    "redirect_uri": _google_redirect_uri(),
                    "grant_type": "authorization_code",
                },
                timeout=10,
            )
            token_resp.raise_for_status()
            access_token = token_resp.json().get("access_token")
            if not access_token:
                return render_template(
                    "forbidden.html",
                    message="Failed to fetch access token from Google.",
                ), 401
            userinfo_resp = requests.get(
                "https://www.googleapis.com/oauth2/v3/userinfo",
                headers={"Authorization": f"Bearer {access_token}"},
                timeout=10,
            )
            userinfo_resp.raise_for_status()
            info = userinfo_resp.json()
            email = info.get("email")
            google_id = info.get("sub")
            name = info.get("name") or info.get("given_name")
            if not email or not google_id:
                return render_template(
                    "forbidden.html",
                    message="Google profile info missing required fields.",
                ), 401
            return _finish_google_identity(
                email=email, google_sub=str(google_id), name=name, portal=portal
            )
        except requests.RequestException as exc:
            app.logger.exception("Google OAuth token exchange failed")
            return render_template(
                "forbidden.html",
                message=f"Google authentication failed: {exc}",
            ), 401

    @app.route("/verify-email", methods=["GET", "POST"])
    def verify_email():
        """Email 6-digit code: first login, daily, or every sign-in per Admin Settings."""
        if not session.get("pending_2sv"):
            if current_user():
                return _post_login_redirect(session.get("portal") or "staff")
            return redirect(url_for("landing"))
        db = school_db()
        user = db.get_user_by_id(int(session["pending_user_id"]))
        if not user:
            session.clear()
            return redirect(url_for("landing"))
        error = None
        info = None
        if request.method == "POST":
            entered = (request.form.get("code") or "").strip()
            # Count the guess before comparing so parallel posts cannot all
            # read the old total and slip past the cap.
            reserved = db.reserve_verification_attempt(
                int(user["id"]), limit=VERIFY_MAX_GUESSES
            )
            if not reserved:
                error = "Too many attempts. Use Resend code."
            elif _verification_code_expired(user):
                error = "That code has expired. Use Resend code."
            elif _secret_equal(user.get("verification_code"), entered):
                user = db.mark_verified(int(user["id"]))
                portal = session.get("pending_portal") or "staff"
                establish_user_session(user, portal=portal)
                return _post_login_redirect(portal)
            else:
                error = "Invalid verification code. Please try again."
            user = db.get_user_by_id(int(user["id"])) or user

        sent_raw = request.args.get("sent")
        sent = None if sent_raw is None else sent_raw in {"1", "true", "yes"}
        if sent is True:
            info = email_service.delivery_status_message(True)
        elif sent is False:
            error = error or email_service.delivery_status_message(False)

        dev_code = None
        if email_service.show_on_page_verification_code():
            dev_code = user.get("verification_code")

        session_mfa = bool(user.get("verified_at"))
        return render_template(
            "verify.html",
            email=user["email"],
            error=error,
            info=info,
            dev_code=dev_code,
            email_configured=email_service.is_email_delivery_configured(),
            session_mfa=session_mfa,
            staff_2fa_mode=school_db().staff_2fa_mode(),
        )

    @app.route("/resend-verification", methods=["POST"])
    def resend_verification():
        """Email a fresh first-login code for a pending 2SV session."""
        if not session.get("pending_2sv"):
            return redirect(url_for("landing"))
        db = school_db()
        user = db.get_user_by_id(int(session["pending_user_id"]))
        if not user:
            return redirect(url_for("landing"))
        _code, emailed = _send_first_login_code(user, force=True)
        return redirect(url_for("verify_email", sent="1" if emailed else "0"))

    @app.route("/logout")
    def logout():
        """Clear staff, IT, and student sessions."""
        _disconnect_student_live_if_bound()
        session.clear()
        resp = redirect(url_for("landing"))
        resp.headers["Clear-Site-Data"] = '"cache"'
        clear_rejoin_cookie(resp)
        return resp

    @app.route("/auth/google/slides")
    @login_required
    @feature_required("slides_import")
    def auth_google_slides():
        """Start incremental Slides/Drive OAuth for allowlisted Shawn accounts."""
        user = current_user()
        assert user is not None
        if not is_slides_operator_email(user.get("email")):
            return render_template(
                "forbidden.html",
                message="Google Slides connect is limited to ALC admin accounts.",
            ), 403
        next_url = _safe_next_url(request.args.get("next")) or url_for("staff_home")
        session["slides_oauth_next"] = next_url
        if slides_connect_uses_mock():
            school_db().store_google_api_token(
                int(user["id"]),
                refresh_token=MOCK_SLIDES_REFRESH_TOKEN,
                scopes=" ".join(SLIDES_SCOPES),
                access_token="mock-access",
                expires_in=3600,
            )
            return redirect(_with_query(next_url, slides="mock"))
        if not google_credentials_present():
            return render_template(
                "google_setup.html",
                portal=session.get("portal") or "staff",
                school=SCHOOL_SHORT,
                school_name=SCHOOL_NAME,
                redirect_uri=_google_slides_redirect_uri(),
            ), 503
        from live_class_slides import slides_oauth_url

        state = secrets.token_urlsafe(32)
        session["slides_oauth_state"] = state
        return redirect(
            slides_oauth_url(
                client_id=google_client_id(),
                redirect_uri=_google_slides_redirect_uri(),
                state=state,
            )
        )

    @app.route("/auth/google/slides/callback")
    @login_required
    @feature_required("slides_import")
    def auth_google_slides_callback():
        """Store a refresh token for deck creation; does not change login identity."""
        user = current_user()
        assert user is not None
        if not is_slides_operator_email(user.get("email")):
            return render_template(
                "forbidden.html",
                message="Google Slides connect is limited to ALC admin accounts.",
            ), 403
        next_url = _safe_next_url(session.pop("slides_oauth_next", None)) or url_for(
            "staff_home"
        )
        if slides_connect_uses_mock():
            school_db().store_google_api_token(
                int(user["id"]),
                refresh_token=MOCK_SLIDES_REFRESH_TOKEN,
                scopes=" ".join(SLIDES_SCOPES),
            )
            return redirect(_with_query(next_url, slides="mock"))
        code = request.args.get("code")
        state = request.args.get("state")
        stored_state = session.pop("slides_oauth_state", None)
        if not code or not _secret_equal(stored_state, state):
            return render_template(
                "forbidden.html",
                message="Google Slides connect failed: state mismatch.",
            ), 401
        try:
            token_resp = requests.post(
                "https://oauth2.googleapis.com/token",
                data={
                    "code": code,
                    "client_id": google_client_id(),
                    "client_secret": google_client_secret(),
                    "redirect_uri": _google_slides_redirect_uri(),
                    "grant_type": "authorization_code",
                },
                timeout=10,
            )
            token_resp.raise_for_status()
            payload = token_resp.json()
            refresh = payload.get("refresh_token")
            if not refresh:
                existing = school_db().get_google_api_token(int(user["id"]))
                refresh = (existing or {}).get("refresh_token")
            if not refresh:
                return render_template(
                    "forbidden.html",
                    message="Google did not return a refresh token. Reconnect with consent.",
                ), 401
            school_db().store_google_api_token(
                int(user["id"]),
                refresh_token=str(refresh),
                scopes=str(payload.get("scope") or " ".join(SLIDES_SCOPES)),
                access_token=payload.get("access_token"),
                expires_in=int(payload.get("expires_in") or 3500),
            )
            return redirect(_with_query(next_url, slides="connected"))
        except requests.RequestException as exc:
            _log_slides_oauth_failure(exc, kind="deck")
            return render_template(
                "forbidden.html",
                message="Google Slides connect failed. Try again.",
            ), 401


    @app.route("/auth/google/slides-read")
    @login_required
    @feature_required("slides_import")
    def auth_google_slides_read():
        """Start incremental read-only Slides consent for a private deck.

        This does not request Drive and does not replace the lesson-deck token.
        """
        user = current_user()
        assert user is not None
        if not is_slides_operator_email(user.get("email")):
            return render_template(
                "forbidden.html",
                message="Google Slides connect is limited to ALC admin accounts.",
            ), 403
        next_url = _safe_next_url(request.args.get("next")) or url_for("staff_home")
        session["slides_read_oauth_next"] = next_url
        if slides_connect_uses_mock():
            school_db().store_google_slides_read_token(
                int(user["id"]),
                refresh_token=MOCK_SLIDES_READ_REFRESH_TOKEN,
                scopes=SLIDES_READONLY_SCOPE,
                access_token="mock-access",
                expires_in=3600,
            )
            return redirect(_with_query(next_url, slides_read="mock"))
        if not google_credentials_present():
            return render_template(
                "google_setup.html",
                portal=session.get("portal") or "staff",
                school=SCHOOL_SHORT,
                school_name=SCHOOL_NAME,
                redirect_uri=_google_slides_read_redirect_uri(),
            ), 503
        from live_class_slides import slides_read_oauth_url

        state = secrets.token_urlsafe(32)
        session["slides_read_oauth_state"] = state
        return redirect(
            slides_read_oauth_url(
                client_id=google_client_id(),
                redirect_uri=_google_slides_read_redirect_uri(),
                state=state,
            )
        )

    @app.route("/auth/google/slides-read/callback")
    @login_required
    @feature_required("slides_import")
    def auth_google_slides_read_callback():
        """Store a Slides read-only refresh token, apart from the Drive token."""
        user = current_user()
        assert user is not None
        if not is_slides_operator_email(user.get("email")):
            return render_template(
                "forbidden.html",
                message="Google Slides connect is limited to ALC admin accounts.",
            ), 403
        next_url = _safe_next_url(session.pop("slides_read_oauth_next", None)) or url_for(
            "staff_home"
        )
        if slides_connect_uses_mock():
            school_db().store_google_slides_read_token(
                int(user["id"]),
                refresh_token=MOCK_SLIDES_READ_REFRESH_TOKEN,
                scopes=SLIDES_READONLY_SCOPE,
                access_token="mock-access",
                expires_in=3600,
            )
            return redirect(_with_query(next_url, slides_read="mock"))
        code = request.args.get("code")
        state = request.args.get("state")
        stored_state = session.pop("slides_read_oauth_state", None)
        if not code or not _secret_equal(stored_state, state):
            return render_template(
                "forbidden.html",
                message="Google Slides connect failed: state mismatch.",
            ), 401
        try:
            token_resp = requests.post(
                "https://oauth2.googleapis.com/token",
                data={
                    "code": code,
                    "client_id": google_client_id(),
                    "client_secret": google_client_secret(),
                    "redirect_uri": _google_slides_read_redirect_uri(),
                    "grant_type": "authorization_code",
                },
                timeout=10,
            )
            token_resp.raise_for_status()
            payload = token_resp.json()
            scope = str(payload.get("scope") or "")
            if not slides_read_scopes_ok(scope):
                return render_template(
                    "forbidden.html",
                    message=(
                        "That Google grant is not Slides read-only. "
                        "Drive access was not stored."
                    ),
                ), 401
            refresh = payload.get("refresh_token")
            if not refresh:
                existing = school_db().get_google_slides_read_token(int(user["id"]))
                refresh = (existing or {}).get("refresh_token")
            if not refresh:
                return render_template(
                    "forbidden.html",
                    message="Google did not return a refresh token. Reconnect with consent.",
                ), 401
            school_db().store_google_slides_read_token(
                int(user["id"]),
                refresh_token=str(refresh),
                scopes=scope,
                access_token=payload.get("access_token"),
                expires_in=int(payload.get("expires_in") or 3500),
            )
            return redirect(_with_query(next_url, slides_read="connected"))
        except requests.RequestException as exc:
            _log_slides_oauth_failure(exc, kind="read")
            return render_template(
                "forbidden.html",
                message="Google Slides connect failed. Try again.",
            ), 401

    @app.route("/api/auth/slides-status")
    @login_required
    @feature_required("slides_import")
    def api_slides_status():
        """JSON: whether this user can connect and already has a token."""
        user = current_user()
        assert user is not None
        allowed = is_slides_operator_email(user.get("email"))
        token = school_db().get_google_api_token(int(user["id"])) if allowed else None
        return jsonify(
            {
                "ok": True,
                "allowed": allowed,
                "connected": bool(token),
                "mock": mock_login_enabled(),
                "connect_url": url_for(
                    "auth_google_slides", next=request.args.get("next") or ""
                ),
            }
        )

    @app.route("/api/student/live-available")
    def api_student_live_available():
        """Public check: whether any live class session is currently joinable."""
        from flask import jsonify

        active = school_db().has_active_live_sessions()
        return jsonify({"ok": True, "active": active})

    @app.route("/api/student/leave", methods=["POST"])
    def api_student_leave():
        """Explicit student Leave (not tab close / refresh).

        Sets ``left_at`` and wipes mood/character for the bound live session
        attendee. Safe to call with sendBeacon; always returns 204 when the
        cookie session is incomplete.

        When ``visit_token`` is supplied (header or JSON body), only that
        attendee is disconnected so other student tabs in the same browser
        keep their sessions.

        Only clears student session keys when the cookie matches that token
        so a same-browser staff login (used during local testing) is not
        wiped by a student tab close/beacon. Also clears the httpOnly rejoin
        cookie so landing does not auto-resume after an explicit Leave.
        """
        from flask import Response, make_response

        from student_portal import visit_token_from_request

        token = visit_token_from_request()
        cookie_token = rejoin_token_from_cookie()
        if token:
            school_db().disconnect_live_session_by_visit_token(
                token, clear_mood=True
            )
            if session.get("student_visit_token") == token:
                clear_student_session_keys(session)
            resp = make_response("", 204)
            resp.headers["Clear-Site-Data"] = '"cache"'
            if cookie_token == token:
                clear_rejoin_cookie(resp)
            return resp

        _disconnect_student_live_if_bound()
        clear_student_session_keys(session)
        resp = make_response("", 204)
        resp.headers["Clear-Site-Data"] = '"cache"'
        clear_rejoin_cookie(resp)
        return resp

    @app.route("/api/student/heartbeat", methods=["POST"])
    def api_student_heartbeat():
        """Keep a live attendee present (~10s client beat).

        Does not set ``left_at``. Stale attendees are swept on this call and
        on staff overlay polls.
        """
        from flask import jsonify

        from student_portal import visit_token_from_request

        import sqlite3

        token = visit_token_from_request()
        if not token:
            return jsonify({"ok": False, "error": "Missing visit token."}), 401
        try:
            attendee = school_db().touch_live_session_heartbeat(token)
        except sqlite3.OperationalError as exc:
            # Last resort if a writer still holds the file. The student page
            # keeps the last frame and shows Reconnecting… / Retry. It must
            # not receive Flask's HTML 500 ("server overloaded").
            if "locked" not in str(exc).lower():
                raise
            current_app.logger.exception("student heartbeat sqlite lock")
            return jsonify(
                {"ok": False, "error": "Reconnecting…", "retry": True}
            ), 503
        except Exception as exc:
            from live_presence import LivePresenceUnavailable, note_presence_blip

            if not isinstance(exc, LivePresenceUnavailable):
                raise
            # Postgres blip. Same calm degrade as a sqlite lock: last frame
            # stays up, client retries. Login routes do not use this path.
            note_presence_blip("student heartbeat skipped")
            return jsonify(
                {"ok": False, "error": "Reconnecting…", "retry": True}
            ), 503
        if attendee is None:
            return jsonify({"ok": False, "error": "Session ended.", "redirect": url_for("landing")}), 401
        return jsonify({"ok": True, "present": True})

    @app.route("/auth/student-code", methods=["POST"])
    def auth_student_code():
        """Join an active live class session via ephemeral code + roster name.

        Landing Student join is active-session-only: durable offering/class
        codes do not admit students when idle.
        """
        from flask import jsonify

        db = school_db()
        ip = trusted_client_ip()
        ip_key = join_limit_ip_key(ip)
        window = STUDENT_JOIN_WRONG_CODE_WINDOW_S

        payload = request.get_json(silent=True) or {}
        raw = request.form.get("code") or payload.get("code") or ""
        name = (request.form.get("name") or payload.get("name") or "").strip()
        chosen_id_raw = (
            request.form.get("student_id") or payload.get("student_id") or ""
        )
        code = str(raw).strip().upper()
        resume_token = visit_token_from_request() or rejoin_token_from_cookie()
        known_session = db.get_active_live_session_by_code(code) if code else None
        # MCK-273: an active live code wins even when it is also shaped like
        # a catch-up code. A later block may clear known_session; that must
        # not fall through into catch-up for the same code.
        matched_live = known_session is not None

        # MCK-120: every request runs the same counts in the same order, so
        # a quiet key cannot tell a valid code from an invalid one.
        session_key = (
            join_limit_session_key(known_session) if known_session is not None else None
        )
        ip_fails = db.count_join_failures(ip_key, seconds=window)
        site_fails = db.count_join_failures(prefix="ip:", seconds=window)
        session_fails = db.count_join_failures(
            session_key or "session:none", seconds=window
        )
        pair_fails = db.count_join_failures(
            join_limit_pair_key(session_key or "session:none", ip_key), seconds=window
        )
        ip_joins = db.count_join_failures(join_limit_ok_key(ip_key), seconds=window)
        # Only an IP with no successful join in the window gets the 240
        # block; a school NAT with students getting in gets the backstop.
        ip_block_limit = (
            STUDENT_JOIN_IP_BLOCK_LIMIT if ip_joins == 0 else STUDENT_JOIN_IP_JOINED_BLOCK_LIMIT
        )
        quiet = (
            ip_fails >= STUDENT_JOIN_WRONG_CODE_LIMIT
            or site_fails >= STUDENT_JOIN_GLOBAL_FAIL_LIMIT
        )
        blocked = ip_fails >= ip_block_limit or (
            session_key is not None and session_fails >= STUDENT_JOIN_SESSION_FAIL_LIMIT
        )
        failed_session: dict[str, Any] = {"key": session_key}

        def _record_failure() -> None:
            """Count one failed submission for this IP and the named session.

            Stops adding once a key is blocked, so a class that keeps
            retrying is not locked out longer than the window.
            """
            keys = []
            if ip_fails < ip_block_limit:
                keys.append(ip_key)
            fkey = failed_session["key"]
            if fkey:
                pair = join_limit_pair_key(fkey, ip_key)
                if fkey == session_key:
                    run_fails, ip_run_fails = session_fails, pair_fails
                else:  # session found via visit token, not the typed code
                    run_fails = db.count_join_failures(fkey, seconds=window)
                    ip_run_fails = db.count_join_failures(pair, seconds=window)
                # One IP adds at most STUDENT_JOIN_SESSION_PER_IP_LIMIT.
                if (
                    run_fails < STUDENT_JOIN_SESSION_FAIL_LIMIT
                    and ip_run_fails < STUDENT_JOIN_SESSION_PER_IP_LIMIT
                ):
                    keys.extend([fkey, pair])
            if keys:
                db.record_join_failures(keys)

        def _locked():
            """The one quiet/blocked response: same status and body for all."""
            body = {"ok": False, "error": STUDENT_JOIN_LOCKED_MSG}
            if request.is_json:
                return jsonify(body), 429
            return render_template(
                "landing.html", **landing_kwargs(student_error=STUDENT_JOIN_LOCKED_MSG)
            ), 429

        if blocked:
            resumed = (
                resolve_student_visit_token_for_request(
                    db, resume_token, allow_left=True
                )
                if resume_token
                else None
            )
            same_session = resumed is not None and (
                known_session is None
                or int(resumed["session"]["id"]) == int(known_session["id"])
            )
            # A visit-token rejoin to the same session is the one way past a
            # block: the token is unguessable and the student was admitted.
            if not same_session:
                if ip_fails >= ip_block_limit:
                    _record_failure()
                    return _locked()
                # Session block only: answer exactly as for an invalid code,
                # so a blocked session's code is not singled out either.
                known_session = None
                failed_session["key"] = None

        no_session_msg = (
            "No live class is running right now. Ask your teacher to start "
            "class, then try again."
        )
        mismatch_msg = (
            "Double-check the code with your teacher, or make sure your "
            "username matches the roster for this course."
        )
        class_code_msg = (
            "That’s your class code, not the live code. Type the code on "
            "your teacher’s screen."
        )
        pick_msg = "More than one student matches that name. Pick yours."

        def _fail(
            msg: str,
            status: int = 401,
            *,
            candidates: list[dict[str, Any]] | None = None,
        ):
            """Return a join error and count it (MCK-120: every failure counts).

            While quiet, every failure returns ``_locked()`` instead, except
            the roster picker, which needs the right code and a matching
            name, the same knowledge as a successful join.

            Args:
                msg: Student-facing error.
                status: HTTP status.
                candidates: Roster picker rows, if any.
            """
            _record_failure()
            if quiet and not candidates:
                return _locked()
            extra: dict[str, Any] = {}
            if candidates:
                extra["candidates"] = candidates
            if request.is_json:
                body = {"ok": False, "error": msg, **extra}
                return jsonify(body), status
            return render_template(
                "landing.html",
                **landing_kwargs(
                    student_error=msg,
                    student_candidates=candidates or [],
                    student_code=code,
                    student_name=name,
                ),
            ), status

        from catchup_portal_join import try_portal_code_join
        from school_db import first_name_only
        from student_portal import student_url_with_token

        if not matched_live:
            portal_resp = try_portal_code_join(
                db,
                session,
                code=code,
                name=name,
                chosen_id_raw=chosen_id_raw,
                request_is_json=bool(request.is_json),
                landing_kwargs=landing_kwargs,
                render_template=render_template,
                url_for=url_for,
                redirect=redirect,
                jsonify=jsonify,
                join_limit_ip_key=ip_key,
                record_join_failures=lambda keys=None: _record_failure(),
                bind_student_session=bind_student_session,
                next_student_endpoint=next_student_endpoint,
                student_url_with_token=student_url_with_token,
                set_rejoin_cookie=set_rejoin_cookie,
                first_name_only=first_name_only,
            )
            if portal_resp is not None:
                return portal_resp

        if not db.has_active_live_sessions():
            return _fail(no_session_msg)

        if not name and not resume_token:
            if known_session is not None and db.live_session_allows_unmatched_guests(
                int(known_session["id"])
            ):
                return _fail("First name only — then you’re in.")
            return _fail("Enter the name on your class roster.")

        display_name = first_name_only(name)

        live_session = known_session
        if live_session is None and resume_token:
            resolved = resolve_student_visit_token_for_request(
                db, resume_token, allow_left=True
            )
            if resolved is not None:
                live_session = resolved["session"]
                failed_session["key"] = join_limit_session_key(live_session)
                if not display_name:
                    display_name = first_name_only(
                        str(resolved["attendee"].get("codename") or "")
                    )
        if live_session is None:
            typed = code.replace(" ", "")
            if len(typed) == 8 and db.class_live_code_taken(typed):
                return _fail(class_code_msg)
            return _fail(mismatch_msg if name else no_session_msg)

        class_id = int(live_session["class_id"])
        try:
            cls = db.game.get_class(class_id)
        except KeyError:
            return _fail(mismatch_msg)

        offering = None
        if cls.get("offering_id"):
            try:
                offering = db.get_offering(int(cls["offering_id"]))
            except KeyError:
                offering = None
        if offering is None:
            return _fail(mismatch_msg)

        # Full typed name: a multi-word Codename must match as a whole
        # before the first-token fallback (MCK-110).
        matches = db.list_roster_matches_for_live_session(
            int(live_session["id"]), name or display_name
        )
        chosen_id = None
        try:
            if str(chosen_id_raw).strip():
                chosen_id = int(chosen_id_raw)
        except (TypeError, ValueError):
            chosen_id = None
        student = None
        unmatched = False
        if chosen_id is not None:
            student = next(
                (row for row in matches if int(row["id"]) == chosen_id),
                None,
            )
            if student is None:
                return _fail(pick_msg if matches else mismatch_msg)
        elif len(matches) > 1:
            labels = db.disambiguated_roster_labels(matches)
            return _fail(pick_msg, 409, candidates=labels)
        elif len(matches) == 1:
            student = matches[0]
        elif db.live_session_allows_unmatched_guests(int(live_session["id"])):
            unmatched = True
            if not display_name:
                return _fail("First name only — then you’re in.")
        else:
            return _fail(mismatch_msg)

        join_name = first_name_only(
            str((student or {}).get("codename") or display_name)
        )
        try:
            join_result = db.join_live_class_session(
                int(live_session["id"]),
                int(student["id"]) if student is not None else None,
                codename=join_name,
                visit_token=resume_token,
                unmatched=unmatched,
            )
        except ValueError as exc:
            # Only reachable with the right code and a roster-matched name.
            # Counted, and quiet keys get the locked response (MCK-120).
            msg = str(exc) or (
                "That name’s already in class. If it’s you, reopen the "
                "tab that’s still open — or wait a beat and try again."
            )
            return _fail(msg, 409)
        except KeyError:
            # The class vanished between the code check and the insert
            # (MCK-330). That is not a wrong code, so it is not counted.
            if request.is_json:
                return jsonify({"ok": False, "error": no_session_msg}), 409
            return render_template(
                "landing.html",
                **landing_kwargs(student_error=no_session_msg),
            ), 409
        # Same table as failures, under an "ok:" key (MCK-120).
        db.record_join_failures([join_limit_ok_key(ip_key)])
        attendee = join_result.get("attendee") or {}
        visit_token = str(attendee.get("visit_token") or "")
        participant_uuid = str(attendee.get("participant_uuid") or "")
        sid = attendee.get("student_id")
        _tap_staff_class_list(db, int(live_session["id"]), sid)
        try:
            db.record_access_event(
                action="student.join",
                resource_type="live_session",
                actor_role="student",
                tenant_id=db.tenant_id_of(offering),
                resource_id=int(live_session["id"]),
                student_id=int(sid) if sid not in (None, "") else None,
                ip=ip,
            )
        except Exception:  # noqa: BLE001 - join must not fail on audit write
            pass
        guest_student = student or {
            "id": None,
            "codename": join_name,
            "first_name": join_name,
        }
        from catchup_session import clear_catchup_browser_session

        clear_catchup_browser_session(session)
        bind_student_session(
            session,
            offering,
            cls,
            guest_student,
            live_session_id=int(live_session["id"]),
            session_code=str(live_session.get("session_code") or code),
            visit_token=visit_token,
            participant_uuid=participant_uuid,
            unmatched=unmatched or bool(int(attendee.get("unmatched") or 0)),
        )
        from student_portal import student_url_with_token

        endpoint = next_student_endpoint(
            db,
            class_id,
            int(sid) if sid not in (None, "") else None,
            visit_token=visit_token,
            unmatched=unmatched or bool(int(attendee.get("unmatched") or 0)),
        )
        resp = redirect(student_url_with_token(endpoint, visit_token))
        set_rejoin_cookie(resp, visit_token)
        return resp
