"""Postgres source of truth for live-class presence.

Student ``/state`` and ``/heartbeat`` refresh ``last_heartbeat_at`` while an
Artifact is open. On Fly alc that UPDATE shares ``lloves.sqlite`` with the
Math Game Show connection and raises ``database is locked``. When
``LIVE_DATABASE_URL`` or a postgres ``DATABASE_URL`` is set, heartbeat
writes, stale sweeps, and presence reads for that hot path go here.

Sqlite remains the catalogue (users, rosters, prompts, grades). Machines
without a URL keep the WAL / autocommit path in ``school_db``.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from contextlib import contextmanager
from datetime import datetime
from typing import Any, Iterator

logger = logging.getLogger(__name__)

_SCHEMA_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

# PgBouncer ``client_idle_timeout`` on Fly Managed Postgres closes a client
# that has not issued a query. This pool is LIFO inside each worker.
# Production is 3 gunicorn workers × 8 threads. The pool matches ``THREADS``
# per worker so a board or heartbeat read is not stuck behind a four-seat cap.
# Idle connections are recycled before Fly's pooler ``client_idle_timeout``.
# Recycle anything idle this long before the pooler does.
_MAX_IDLE_SECONDS = 15.0
_WARM_MIN_IDLE = 2
_WARM_REFRESH_AGE_S = 9.0
_WARM_KEEPALIVE_INTERVAL_S = 5.0
# Milliseconds. A silent dead socket must not hold a gunicorn thread until
# the 120s worker timeout.
_TCP_USER_TIMEOUT_MS = 8000
_POOL_WAIT_SECONDS = 2.0
_PRESENCE_LOG_INTERVAL_S = 10.0
_DEFAULT_CONNECT_TIMEOUT_S = 2
_MIN_CONNECT_TIMEOUT_S = 2
_DEFAULT_BREAKER_COOLDOWN_S = 20.0
_MIN_BREAKER_COOLDOWN_S = 15.0
_MAX_BREAKER_COOLDOWN_S = 30.0
_BREAKER_FAIL_WINDOW_S = 10.0
_RECONNECTABLE_ERRORS = frozenset(
    {
        "ProtocolViolation",
        "OperationalError",
        "InterfaceError",
        "AdminShutdown",
        "ConnectionDoesNotExist",
        "ConnectionFailure",
        "ConnectionException",
        "SqlclientUnableToEstablishSqlconnection",
    }
)

_presence_log_at = 0.0
_presence_log_lock = threading.Lock()

_DDL = """
CREATE TABLE IF NOT EXISTS live_presence_sessions (
    id BIGINT PRIMARY KEY,
    class_id BIGINT NOT NULL,
    status TEXT NOT NULL,
    started_at TEXT,
    ended_at TEXT
);

CREATE TABLE IF NOT EXISTS live_presence_attendees (
    id BIGINT PRIMARY KEY,
    live_session_id BIGINT NOT NULL
        REFERENCES live_presence_sessions(id) ON DELETE CASCADE,
    student_id BIGINT,
    participant_uuid TEXT NOT NULL DEFAULT '',
    visit_token TEXT NOT NULL,
    codename TEXT NOT NULL DEFAULT '',
    unmatched INTEGER NOT NULL DEFAULT 0,
    joined_at TEXT NOT NULL,
    left_at TEXT,
    last_heartbeat_at TEXT
);

CREATE UNIQUE INDEX IF NOT EXISTS live_presence_attendees_token
    ON live_presence_attendees (visit_token);
CREATE INDEX IF NOT EXISTS live_presence_attendees_session
    ON live_presence_attendees (live_session_id);
"""


PRESENCE_DDL_LOCK = 87421300
# Distinct from presence DDL and from the board-ops DDL lock (87421301).
PRESENCE_BACKFILL_LOCK = 87421302


def ddl_race(exc: BaseException) -> bool:
    """True when ``CREATE ... IF NOT EXISTS`` lost a type-catalog race.

    Args:
        exc: The driver exception from a DDL statement.
    """
    name = type(exc).__name__
    if name in {"UniqueViolation", "DuplicateTable", "DuplicateObject"}:
        return True
    code = getattr(exc, "sqlstate", None) or getattr(exc, "pgcode", None)
    return str(code or "") in {"23505", "42P07", "42710"}


def apply_locked_ddl(
    raw: Any,
    statements: list[str],
    lock_id: int,
    *,
    trace_base: str = "db.pg.presence",
) -> None:
    """Run DDL under ``pg_advisory_xact_lock``.

    Statements are ``CREATE ... IF NOT EXISTS``, so a second call changes
    nothing. A duplicate-type error rolls back to a savepoint and the rest
    of the transaction still commits.

    Args:
        raw: psycopg connection that supports ``transaction()``.
        statements: SQL statements, one each.
        lock_id: Advisory lock key, distinct per schema.
        trace_base: Static Sentry span label for executes in this DDL pass.
    """
    try:
        from sentry_db_trace import traced_pg_execute
    except ImportError:
        from lms.sentry_db_trace import traced_pg_execute

    execute = traced_pg_execute
    with raw.transaction():
        execute(trace_base, raw, "SELECT pg_advisory_xact_lock(%s)", (int(lock_id),))
        for statement in statements:
            sql = statement.strip().rstrip(";")
            if not sql:
                continue
            execute(trace_base, raw, "SAVEPOINT ddl_step")
            try:
                execute(trace_base, raw, sql)
            except Exception as exc:
                execute(trace_base, raw, "ROLLBACK TO SAVEPOINT ddl_step")
                if not ddl_race(exc):
                    raise
            else:
                execute(trace_base, raw, "RELEASE SAVEPOINT ddl_step")


class LivePresenceUnavailable(Exception):
    """Postgres could not serve a live poll.

    Callers on student ``/state`` and heartbeat turn this into the same
    JSON retry the sqlite lock path already uses, so the browser keeps
    the last Artifact frame.
    """


class LivePresenceCircuitOpen(LivePresenceUnavailable):
    """The per-store connect breaker is open; ``psycopg.connect`` was skipped.

    Another thread may still be dialing; see :class:`LivePresenceDialInFlight`.
    """


class LivePresenceDialInFlight(LivePresenceUnavailable):
    """Outage-onset single-flight: another thread already holds the dial slot.

    Postgres may still be healthy. Callers use the same retry JSON as other
    blips, but this must not mark ``cached_label`` down or log the breaker as open.
    """


def _env_float(name: str, default: float) -> float:
    """Read a positive float from the environment.

    Args:
        name: Variable name.
        default: Value when unset or invalid.

    Returns:
        Parsed seconds or count.
    """
    import os

    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        return default
    return value if value > 0 else default


def _env_int(name: str, default: int) -> int:
    """Read a positive integer from the environment.

    Args:
        name: Variable name.
        default: Value when unset or invalid.

    Returns:
        Parsed whole number.
    """
    import os

    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return value if value > 0 else default


def presence_breaker_enabled() -> bool:
    """Return whether the per-store Postgres connect breaker is active.

    Returns:
        False only when ``LIVE_PG_BREAKER_ENABLED`` is ``0``/``false``/``off``.
    """
    import os

    raw = os.getenv("LIVE_PG_BREAKER_ENABLED", "1").strip().lower()
    return raw not in ("0", "false", "no", "off")


def presence_force_open() -> bool:
    """When set, every ``_connect`` fails fast through the breaker path.

    Returns:
        True when ``LIVE_PG_FORCE_OPEN`` is ``1``/``true``/``on``.
    """
    import os

    raw = os.getenv("LIVE_PG_FORCE_OPEN", "").strip().lower()
    return raw in ("1", "true", "yes", "on")


_CONNECT_TIMEOUT_WARNED = False


def presence_connect_timeout_seconds() -> int:
    """Whole seconds for ``psycopg.connect(connect_timeout=…)``.

    psycopg floors sub-2 values to 2 seconds (libpq ``connect_timeout``).

    Returns:
        ``LIVE_PG_CONNECT_TIMEOUT``, default 2, minimum 2.
    """
    global _CONNECT_TIMEOUT_WARNED
    import os

    raw = os.getenv("LIVE_PG_CONNECT_TIMEOUT", "").strip()
    used = max(
        _MIN_CONNECT_TIMEOUT_S,
        _env_int("LIVE_PG_CONNECT_TIMEOUT", _DEFAULT_CONNECT_TIMEOUT_S),
    )
    if raw and not _CONNECT_TIMEOUT_WARNED:
        warn = False
        try:
            parsed = float(raw)
            if parsed < _MIN_CONNECT_TIMEOUT_S or abs(parsed - used) > 0.001:
                warn = True
        except ValueError:
            warn = True
        if warn:
            logger.warning(
                "LIVE_PG_CONNECT_TIMEOUT=%r uses connect_timeout=%s "
                "(libpq requires a whole number, minimum %s)",
                raw,
                used,
                _MIN_CONNECT_TIMEOUT_S,
            )
        _CONNECT_TIMEOUT_WARNED = True
    return used


def presence_connect_cooldown_seconds() -> float:
    """Open-circuit cooldown after the breaker trips.

    Returns:
        ``LIVE_PG_BREAKER_COOLDOWN_S``, clamped to 15–30, default 20.
    """
    value = _env_float("LIVE_PG_BREAKER_COOLDOWN_S", _DEFAULT_BREAKER_COOLDOWN_S)
    return min(_MAX_BREAKER_COOLDOWN_S, max(_MIN_BREAKER_COOLDOWN_S, value))


def presence_retry_after_seconds() -> int:
    """HTTP ``Retry-After`` hint while the connect breaker is open.

    The value jitters within ±25% of the configured open cooldown so
    clients do not realign on the same second.

    Returns:
        Whole seconds, at least 1.
    """
    import random

    base = max(1, int(round(presence_connect_cooldown_seconds())))
    low = max(1, int(round(base * 0.75)))
    high = max(low, int(round(base * 1.25)))
    return random.randint(low, high)


def presence_dial_in_flight_retry_after_seconds() -> int:
    """HTTP ``Retry-After`` hint after a single-flight or cooldown backoff.

    Returns:
        1 or 2 seconds so clients retry quickly without aligning on the
        long breaker cooldown.
    """
    import random

    return random.randint(1, 2)


def presence_unavailable_retry_after_seconds(
    exc: BaseException | None = None,
) -> int:
    """Pick ``Retry-After`` for a live-presence retry response.

    Args:
        exc: Raised :class:`LivePresenceUnavailable` when known.

    Returns:
        Whole seconds for the response header.
    """
    if isinstance(exc, LivePresenceDialInFlight):
        return presence_dial_in_flight_retry_after_seconds()
    return presence_retry_after_seconds()


def _note_breaker_transition(state: str, detail: str) -> None:
    """Log and breadcrumb a breaker state change once.

    Args:
        state: ``open``, ``half_open``, or ``closed``.
        detail: Short reason with no secrets.
    """
    logger.warning("live presence connect breaker %s: %s", state, detail)
    try:
        import sentry_sdk

        sentry_sdk.add_breadcrumb(
            category="live_presence",
            message=f"connect breaker {state}",
            level="warning",
            data={"detail": detail},
        )
    except Exception:
        return


def reset_connect_breaker_for_tests(store: "LivePresenceStore | None" = None) -> None:
    """Reset a store breaker in tests. Deprecated no-op without a store."""
    if store is not None:
        store.reset_connect_breaker_for_tests()


def connect_breaker_is_open(store: "LivePresenceStore") -> bool:
    """Return whether ``store`` would fail fast on a fresh connect.

    Args:
        store: Live presence pool.
    """
    return store.connect_breaker_is_open()


def _is_connect_phase_error(exc: BaseException) -> bool:
    """True for dial failures that may trip the breaker.

    Args:
        exc: Error raised from ``psycopg.connect`` or its immediate setup.
    """
    name = type(exc).__name__
    if name in {
        "ConnectionTimeout",
        "ConnectionDoesNotExist",
        "ConnectionFailure",
        "ConnectionException",
        "OperationalError",
        "InterfaceError",
        "SqlclientUnableToEstablishSqlconnection",
    }:
        return True
    text = str(exc).lower()
    return "connection refused" in text or "could not connect" in text


def note_presence_blip(detail: str) -> None:
    """Log a presence blip at most once every few seconds.

    A full traceback on every student poll pegged the shared-cpu worker.
    Callers keep the last frame and retry. This records that the blip
    happened without writing a stack per request.

    Args:
        detail: Short reason. No traceback.
    """
    global _presence_log_at
    now = time.monotonic()
    with _presence_log_lock:
        if now - _presence_log_at < _PRESENCE_LOG_INTERVAL_S:
            return
        _presence_log_at = now
    logger.warning("live presence unavailable: %s", detail)


class _PresenceConnection:
    """Checked-out connection that opens a fresh one after an idle drop.

    PgBouncer answers the next query on a killed client with
    ``ProtocolViolation: client_idle_timeout``. One retry uses a new
    connection so the poll succeeds. A second failure propagates.
    """

    def __init__(self, store: "LivePresenceStore", connection: Any) -> None:
        """Wrap one autocommit connection.

        Args:
            store: Pool that can open a replacement.
            connection: psycopg connection.
        """
        self._store = store
        self.connection = connection
        self._retried = False

    def execute(self, query: str, params: Any = None, **kwargs: Any) -> Any:
        """Run one statement, reconnecting once if the pooler dropped us.

        Args:
            query: SQL text.
            params: Bind values, or ``None``.
            **kwargs: Passed to psycopg ``Connection.execute``.

        Returns:
            The cursor from the attempt that ran.

        Raises:
            Exception: The driver error when the fresh connection also fails,
            or when the error is not a dropped connection.
        """
        try:
            from sentry_db_trace import trace_pg_call
        except ImportError:
            from lms.sentry_db_trace import trace_pg_call

        try:
            from presence_diag import record_query
        except ImportError:
            from lms.presence_diag import record_query

        def run() -> Any:
            """Execute on the checked-out connection."""
            t0 = time.perf_counter()
            try:
                return self.connection.execute(query, params, **kwargs)
            finally:
                record_query((time.perf_counter() - t0) * 1000.0)

        try:
            return trace_pg_call("db.pg.presence", "execute", run)
        except Exception as exc:
            if self._retried or not _is_reconnectable(exc):
                raise
            self._retried = True
            note_presence_blip(f"recycled dead connection ({type(exc).__name__})")
            self._store._close_quietly(self.connection)
            self.connection = None
            if self._store.connect_breaker_is_open():
                raise LivePresenceCircuitOpen("circuit open")
            self.connection = self._store._connect()

            def retry() -> Any:
                """Execute on a fresh connection after a pooler drop."""
                t0 = time.perf_counter()
                try:
                    return self.connection.execute(query, params, **kwargs)
                finally:
                    record_query((time.perf_counter() - t0) * 1000.0)

            return trace_pg_call("db.pg.presence", "execute", retry)


def resolve_live_database_url(explicit: str | None = None) -> str:
    """Return the Postgres URL for live presence, or ``""`` when unset.

    An explicit string wins, including ``""`` which forces sqlite even if
    the environment has a URL. Otherwise ``LIVE_DATABASE_URL`` is preferred.
    A generic ``DATABASE_URL`` counts only when it is a postgres URL, which
    is what ``fly postgres attach`` injects.

    Args:
        explicit: Caller override. ``None`` reads the environment.

    Returns:
        Connection string, or empty when the hot path stays on sqlite.
    """
    import os

    if explicit is not None:
        return str(explicit).strip()
    live = os.getenv("LIVE_DATABASE_URL", "").strip()
    if live:
        return live
    generic = os.getenv("DATABASE_URL", "").strip()
    if generic.startswith(("postgres://", "postgresql://")):
        return generic
    return ""


def _parse_iso(raw: Any) -> datetime | None:
    """Parse an ISO timestamp stored beside sqlite ``_now()`` values.

    Args:
        raw: ISO datetime string or blank.

    Returns:
        Naive datetime, or ``None`` when unparseable.
    """
    text = str(raw or "").strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None


def _attendee_payload(row: dict[str, Any]) -> dict[str, Any]:
    """Copy one presence row without the joined session status.

    Args:
        row: ``live_presence_attendees`` mapping, possibly joined.

    Returns:
        Attendee dict shaped like ``live_session_attendees``.
    """
    item = dict(row)
    item.pop("session_status", None)
    sid = item.get("student_id")
    item["student_id"] = int(sid) if sid not in (None, "") else None
    item["id"] = int(item["id"])
    item["live_session_id"] = int(item["live_session_id"])
    item["unmatched"] = int(item.get("unmatched") or 0)
    item["participant_uuid"] = str(item.get("participant_uuid") or "")
    item["visit_token"] = str(item.get("visit_token") or "")
    item["codename"] = str(item.get("codename") or "")
    return item


class LivePresenceStore:
    """Postgres rows for live session status and attendee heartbeats.

    One process checks out a connection per call. Production is three gunicorn
    workers and eight threads each; the pool size matches ``serve_capacity.THREADS``
    per worker. Statements are autocommit so a heartbeat
    does not hold a transaction open across the poll. Idle connections are
    closed before Fly's pooler ``client_idle_timeout`` can turn the next poll
    into a protocol error. Successful and failed checkouts update
    ``cached_label`` for ``/health``, which does not ping.
    """

    def __init__(
        self,
        dsn: str,
        *,
        schema: str | None = None,
        pool_size: int | None = None,
    ) -> None:
        """Open a pool and ensure the presence tables exist.

        Args:
            dsn: Postgres connection string.
            schema: Optional schema (tests). Production uses ``public``.
            pool_size: Max checked-out connections. Defaults to
                ``serve_capacity.PRESENCE_POOL_SIZE`` (gunicorn threads).

        Raises:
            LivePresenceUnavailable: Connect or DDL failed.
            ValueError: ``schema`` is not a plain identifier.
        """
        cleaned = (dsn or "").strip()
        if not cleaned:
            raise ValueError("live presence DSN is empty")
        if schema is not None and not _SCHEMA_NAME.fullmatch(schema):
            raise ValueError(f"invalid presence schema: {schema!r}")
        from serve_capacity import PRESENCE_POOL_SIZE, THREADS

        self.dsn = cleaned
        self.schema = schema
        self.heartbeat_writes = 0
        requested = PRESENCE_POOL_SIZE if pool_size is None else int(pool_size)
        self._pool_size = max(max(1, requested), THREADS)
        self._sem = threading.BoundedSemaphore(self._pool_size)
        self._idle: list[Any] = []
        self._idle_lock = threading.Lock()
        self._sweep_at: dict[int, float] = {}
        self._sweep_lock = threading.Lock()
        self._ping_at = 0.0
        self._ping_ok = False
        self._closed = False
        self._breaker_lock = threading.Lock()
        self._breaker_open = False
        self._breaker_open_until = 0.0
        self._probe_in_flight = False
        self._probe_owner: int | None = None
        self._probe_lease_until = 0.0
        self._consecutive_connect_fails = 0
        self._recent_connect_fail_at: list[float] = []
        self._last_connect_fail_at = 0.0
        self._dial_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._warm_thread: threading.Thread | None = None
        self.ensure_schema()
        self._start_warm_keepalive()
        try:
            from presence_diag import start_sampler
        except ImportError:
            from lms.presence_diag import start_sampler
        start_sampler()

    def connect_breaker_is_open(self) -> bool:
        """Return whether fresh connects would fail fast."""
        if presence_force_open():
            return True
        if not presence_breaker_enabled():
            return False
        now = time.monotonic()
        with self._breaker_lock:
            self._expire_stale_probe_locked(now)
            if self._breaker_open and now < self._breaker_open_until:
                return True
            return self._probe_in_flight

    def reset_connect_breaker_for_tests(self) -> None:
        """Return the store breaker to closed. Tests only."""
        with self._breaker_lock:
            self._breaker_open = False
            self._breaker_open_until = 0.0
            self._probe_in_flight = False
            self._probe_owner = None
            self._probe_lease_until = 0.0
            self._consecutive_connect_fails = 0
            self._recent_connect_fail_at.clear()
            self._last_connect_fail_at = 0.0

    def _breaker_trip_open(self, detail: str) -> None:
        """Open the circuit after trip thresholds are met."""
        now = time.monotonic()
        with self._breaker_lock:
            was_open = self._breaker_open and now < self._breaker_open_until
            self._breaker_open = True
            self._breaker_open_until = now + presence_connect_cooldown_seconds()
            if not was_open:
                _note_breaker_transition("open", detail)
                try:
                    from presence_diag import record_breaker_open
                except ImportError:
                    from lms.presence_diag import record_breaker_open
                record_breaker_open()

    def _breaker_record_connect_failure(self, detail: str) -> None:
        """Count one dial failure and trip when thresholds are met."""
        if not presence_breaker_enabled() or presence_force_open():
            return
        now = time.monotonic()
        with self._breaker_lock:
            self._consecutive_connect_fails += 1
            self._recent_connect_fail_at.append(now)
            cutoff = now - _BREAKER_FAIL_WINDOW_S
            self._recent_connect_fail_at = [
                stamp for stamp in self._recent_connect_fail_at if stamp >= cutoff
            ]
            recent = len(self._recent_connect_fail_at)
            trip = self._consecutive_connect_fails >= 3 or recent >= 2
        if trip:
            self._breaker_trip_open(detail)

    def _connect_failure_cooldown_active(self, *, probe_owner: int | None) -> bool:
        """True when a fresh dial must wait after the last connect failure.

        Half-open probe dials are exempt so the breaker can test recovery.
        """
        if probe_owner is not None:
            return False
        now = time.monotonic()
        with self._breaker_lock:
            if self._last_connect_fail_at <= 0:
                return False
            return (
                now - self._last_connect_fail_at
            ) < presence_connect_timeout_seconds()

    def _dial_singleflight_active(self) -> bool:
        """Return whether fresh dials must be single-flight.

        After a recent connect failure, only one thread may call
        ``psycopg.connect`` at a time so peers fail fast during outage
        onset. A healthy store allows concurrent cold-pool dials.
        """
        if not presence_breaker_enabled() or presence_force_open():
            return False
        now = time.monotonic()
        with self._breaker_lock:
            if self._consecutive_connect_fails > 0:
                return True
            cutoff = now - _BREAKER_FAIL_WINDOW_S
            return any(
                stamp >= cutoff for stamp in self._recent_connect_fail_at
            )

    def _breaker_record_connect_success(self) -> None:
        """Close the circuit after a fresh dial succeeds."""
        if not presence_breaker_enabled():
            return
        with self._breaker_lock:
            was_open = self._breaker_open
            self._consecutive_connect_fails = 0
            self._recent_connect_fail_at.clear()
            self._last_connect_fail_at = 0.0
            self._probe_in_flight = False
            self._probe_owner = None
            self._probe_lease_until = 0.0
            self._breaker_open = False
            self._breaker_open_until = 0.0
            if was_open:
                _note_breaker_transition("closed", "connect ok")

    def _breaker_acquire_probe(self) -> int | None:
        """Reserve the single half-open probe slot.

        Returns:
            Owning thread id when this thread must release in ``finally``,
            else ``None``.
        """
        if not presence_breaker_enabled() or presence_force_open():
            return None
        now = time.monotonic()
        owner = threading.get_ident()
        with self._breaker_lock:
            self._expire_stale_probe_locked(now)
            if not self._breaker_open:
                return None
            if now < self._breaker_open_until:
                raise LivePresenceCircuitOpen("circuit open")
            if self._probe_in_flight:
                raise LivePresenceCircuitOpen("circuit open")
            self._probe_in_flight = True
            self._probe_owner = owner
            self._probe_lease_until = now + presence_connect_timeout_seconds() + 1
            _note_breaker_transition("half_open", "probe dial")
            return owner

    def _expire_stale_probe_locked(self, now: float) -> None:
        """Drop a half-open probe whose lease outlived ``connect_timeout``.

        Callers must hold ``_breaker_lock``.
        """
        if self._probe_in_flight and now > self._probe_lease_until:
            self._probe_in_flight = False
            self._probe_owner = None

    def _breaker_release_probe(self, owner: int | None) -> None:
        """Clear the half-open probe lease when ``owner`` holds it."""
        if owner is None:
            return
        with self._breaker_lock:
            self._expire_stale_probe_locked(time.monotonic())
            if self._probe_owner == owner:
                self._probe_in_flight = False
                self._probe_owner = None

    def _breaker_before_connect(self, *, bypass_breaker: bool) -> int | None:
        """Fail fast or reserve a probe before ``psycopg.connect``.

        Args:
            bypass_breaker: Boot paths skip the breaker entirely.

        Returns:
            Probe owner id when this thread must release in ``finally``.
        """
        if bypass_breaker or not presence_breaker_enabled():
            return None
        if presence_force_open():
            raise LivePresenceCircuitOpen("circuit open")
        return self._breaker_acquire_probe()

    def _has_fresh_idle(self) -> bool:
        """True when at least one non-expired idle connection is parked."""
        now = time.monotonic()
        with self._idle_lock:
            for conn, returned_at in self._idle:
                if not getattr(conn, "closed", False) and (now - returned_at) < _MAX_IDLE_SECONDS:
                    return True
        return False

    def should_fast_skip_read(self) -> bool:
        """True when read callers should skip Postgres and serve cached/sqlite data."""
        skip = False
        if presence_force_open() or self.connect_breaker_is_open():
            skip = True
        elif not self._has_fresh_idle():
            if self._connect_failure_cooldown_active(probe_owner=None):
                skip = True
            elif self._dial_singleflight_active() and self._dial_lock.locked():
                skip = True
        if skip:
            try:
                from presence_diag import record_fast_skip
            except ImportError:
                from lms.presence_diag import record_fast_skip
            record_fast_skip()
        return skip

    def _start_warm_keepalive(self) -> None:
        """Start the background daemon that keeps a few idle sockets warm."""
        t = threading.Thread(
            target=self._warm_keepalive_loop,
            name="presence-warm-pool",
            daemon=True,
        )
        self._warm_thread = t
        t.start()

    def _warm_keepalive_loop(self) -> None:
        stop = getattr(self, "_stop_event", None)
        if stop is None:
            return
        while not stop.wait(_WARM_KEEPALIVE_INTERVAL_S):
            if self._closed:
                return
            try:
                self.warm_keepalive_tick()
            except Exception:  # noqa: BLE001
                pass

    def warm_keepalive_tick(self) -> int:
        """Refresh aging idle connections with SELECT 1 before 15s expiry."""
        if self._closed or presence_force_open() or self.connect_breaker_is_open():
            return 0
        target = min(_WARM_MIN_IDLE, self._pool_size)
        now = time.monotonic()
        stale: list[Any] = []
        to_refresh: list[Any] = []
        with self._idle_lock:
            kept: list[Any] = []
            for conn, returned_at in self._idle:
                if getattr(conn, "closed", False) or (now - returned_at) >= _MAX_IDLE_SECONDS:
                    stale.append(conn)
                    continue
                if len(to_refresh) < target and (now - returned_at) >= _WARM_REFRESH_AGE_S:
                    if self._sem.acquire(blocking=False):
                        to_refresh.append(conn)
                        continue
                kept.append((conn, returned_at))
            self._idle = kept
        for conn in stale:
            self._close_quietly(conn)
        warmed = 0
        for conn in to_refresh:
            try:
                conn.execute("SELECT 1")
                self._park(conn)
                warmed += 1
            except Exception:  # noqa: BLE001
                self._close_quietly(conn)
            finally:
                self._sem.release()
        with self._idle_lock:
            idle_count = len(self._idle)
        need = max(0, target - idle_count)
        if need > 0 and self._ping_ok and not self._dial_singleflight_active():
            for _ in range(need):
                if self._closed or self.connect_breaker_is_open():
                    break
                if not self._sem.acquire(blocking=False):
                    break
                try:
                    raw = self._connect()
                    self._park(raw)
                    warmed += 1
                except Exception:  # noqa: BLE001
                    break
                finally:
                    self._sem.release()
        return warmed

    def close(self) -> None:
        """Close pooled connections."""
        self._closed = True
        stop = getattr(self, "_stop_event", None)
        if stop is not None:
            stop.set()
        with self._idle_lock:
            idle = list(self._idle)
            self._idle.clear()
        for conn, _returned_at in idle:
            self._close_quietly(conn)

    def cached_label(self) -> str:
        """Return ``postgres`` or ``postgres-down`` without a query.

        ``/health`` reads this. A checkout updates it. A store that has not
        checked out yet reports ``postgres`` — boot runs DDL through
        ``_conn`` before the app serves.

        Returns:
            Cached presence mode.
        """
        if self._ping_at and not self._ping_ok:
            return "postgres-down"
        return "postgres"

    def _note_checkout(self, *, ok: bool) -> None:
        """Remember the last checkout for ``cached_label``.

        Args:
            ok: True when the statement finished on a live connection.
        """
        self._ping_ok = bool(ok)
        self._ping_at = time.monotonic()
        if ok and presence_breaker_enabled():
            with self._breaker_lock:
                self._last_connect_fail_at = 0.0

    def ping(self) -> bool:
        """True when ``SELECT 1`` succeeds. Cached for 30 seconds.

        ``/health`` must not call this. Poll traffic and this method share
        ``cached_label``.

        Returns:
            Whether the store answered.
        """
        now = time.monotonic()
        if self._ping_ok and now - self._ping_at < 30:
            return True
        try:
            with self._conn() as conn:
                conn.execute("SELECT 1")
        except LivePresenceUnavailable:
            self._ping_ok = False
        else:
            self._ping_ok = True
        self._ping_at = now
        return self._ping_ok

    def ensure_schema(self) -> None:
        """Create presence tables if this database does not have them yet.

        Workers share one transaction advisory lock so a cold boot cannot
        race ``pg_type``. Running this twice does not change an existing
        schema.
        """
        statements = [part.strip() for part in _DDL.split(";") if part.strip()]
        with self._conn(bypass_breaker=True) as conn:
            apply_locked_ddl(conn.connection, statements, PRESENCE_DDL_LOCK)

    def delete_session_tree(self, session_id: int) -> int:
        """Delete one presence session and its attendees, then verify none remain.

        Attendees are removed first. Both statements share one transaction.
        Nothing about a join code is logged.

        Args:
            session_id: ``live_class_sessions.id``, also the presence session id.

        Returns:
            ``1`` when a presence session or attendee row was stored, else ``0``.

        Raises:
            LivePresenceUnavailable: The database could not finish the delete.
            RuntimeError: A row for this session was still present.
        """
        sid = int(session_id)
        try:
            from sentry_db_trace import traced_pg_execute
        except ImportError:
            from lms.sentry_db_trace import traced_pg_execute

        traced = traced_pg_execute
        with self._conn() as conn:
            raw = conn.connection
            previous = raw.autocommit
            raw.autocommit = False
            try:
                found_attendees = traced(
                    "db.pg.presence",
                    raw,
                    """
                    SELECT COUNT(*) AS n FROM live_presence_attendees
                    WHERE live_session_id = %s
                    """,
                    (sid,),
                ).fetchone()
                found_session = traced(
                    "db.pg.presence",
                    raw,
                    "SELECT COUNT(*) AS n FROM live_presence_sessions WHERE id = %s",
                    (sid,),
                ).fetchone()
                removed = int(
                    int(found_attendees["n"] or 0) or int(found_session["n"] or 0)
                )
                traced(
                    "db.pg.presence",
                    raw,
                    "DELETE FROM live_presence_attendees WHERE live_session_id = %s",
                    (sid,),
                )
                traced(
                    "db.pg.presence",
                    raw,
                    "DELETE FROM live_presence_sessions WHERE id = %s",
                    (sid,),
                )
                left_attendees = traced(
                    "db.pg.presence",
                    raw,
                    """
                    SELECT COUNT(*) AS n FROM live_presence_attendees
                    WHERE live_session_id = %s
                    """,
                    (sid,),
                ).fetchone()
                left_session = traced(
                    "db.pg.presence",
                    raw,
                    "SELECT COUNT(*) AS n FROM live_presence_sessions WHERE id = %s",
                    (sid,),
                ).fetchone()
                if int(left_attendees["n"] or 0) or int(left_session["n"] or 0):
                    raise RuntimeError(f"presence rows remain for session {sid}")
                raw.commit()
                return 1 if removed else 0
            except Exception:
                raw.rollback()
                raise
            finally:
                raw.autocommit = previous

    def delete_sessions_not_in(self, living_ids: Any) -> int:
        """Delete presence sessions whose id is not in ``living_ids``.

        Attendees of those sessions go in the same transaction. An id
        that is still listed is left. An empty list deletes nothing:
        it is not a signal that every presence row is spare. Nothing
        about a join code is logged.

        Args:
            living_ids: ``live_class_sessions.id`` values that still exist.

        Returns:
            How many presence session rows were deleted.

        Raises:
            LivePresenceUnavailable: The database could not finish the delete.
        """
        living = sorted({int(sid) for sid in living_ids})
        if not living:
            return 0
        try:
            from sentry_db_trace import traced_pg_execute
        except ImportError:
            from lms.sentry_db_trace import traced_pg_execute

        traced = traced_pg_execute
        with self._conn() as conn:
            raw = conn.connection
            previous = raw.autocommit
            raw.autocommit = False
            try:
                marks = ",".join(["%s"] * len(living))
                present = traced(
                    "db.pg.presence",
                    raw,
                    f"""
                    SELECT COUNT(*) AS n FROM live_presence_sessions
                    WHERE id NOT IN ({marks})
                    """,
                    living,
                ).fetchone()
                removed = int(present["n"] or 0)
                if removed:
                    traced(
                        "db.pg.presence",
                        raw,
                        f"""
                        DELETE FROM live_presence_attendees
                        WHERE live_session_id NOT IN ({marks})
                        """,
                        living,
                    )
                    traced(
                        "db.pg.presence",
                        raw,
                        f"""
                        DELETE FROM live_presence_sessions
                        WHERE id NOT IN ({marks})
                        """,
                        living,
                    )
                raw.commit()
                return removed
            except Exception:
                raw.rollback()
                raise
            finally:
                raw.autocommit = previous

    def upsert_session(self, session_row: dict[str, Any]) -> None:
        """Insert or update one live session's status.

        Args:
            session_row: ``live_class_sessions`` mapping.
        """
        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO live_presence_sessions (
                    id, class_id, status, started_at, ended_at
                ) VALUES (%s, %s, %s, %s, %s)
                ON CONFLICT (id) DO UPDATE SET
                    class_id = EXCLUDED.class_id,
                    status = EXCLUDED.status,
                    started_at = EXCLUDED.started_at,
                    ended_at = EXCLUDED.ended_at
                """,
                (
                    int(session_row["id"]),
                    int(session_row["class_id"]),
                    str(session_row.get("status") or "active"),
                    session_row.get("started_at"),
                    session_row.get("ended_at"),
                ),
            )

    def upsert_attendee(self, row: dict[str, Any]) -> dict[str, Any]:
        """Insert or replace one attendee presence row.

        A conflict on ``id`` updates that row. A conflict on the unique
        ``visit_token`` index updates the row that already holds the token
        instead of raising, so a duplicate boot copy cannot kill a worker.

        Args:
            row: Attendee mapping (sqlite or presence shaped).

        Returns:
            The stored attendee row.
        """
        with self._conn() as conn:
            stored = self._write_attendee(conn.execute, row, savepoint=False)
        if stored is None:
            raise LivePresenceUnavailable("presence upsert returned no row")
        return _attendee_payload(stored)

    def _write_attendee(
        self,
        execute: Any,
        row: dict[str, Any],
        *,
        savepoint: bool,
    ) -> dict[str, Any] | None:
        """Insert one attendee, updating on an id or visit-token conflict.

        Inside an open transaction a unique violation aborts the statement
        until a savepoint rolls it back. Autocommit callers skip that.

        Args:
            execute: ``execute(sql, params)`` returning a cursor.
            row: Attendee mapping.
            savepoint: True when ``execute`` is already inside a transaction.

        Returns:
            The stored row, or ``None`` when no row came back.

        Raises:
            LivePresenceUnavailable: The attendee has no visit token.
        """
        token = str(row.get("visit_token") or "").strip()
        if not token:
            raise LivePresenceUnavailable("attendee is missing a visit token")
        sid = row.get("student_id")
        student_id = int(sid) if sid not in (None, "") else None
        params = (
            int(row["id"]),
            int(row["live_session_id"]),
            student_id,
            str(row.get("participant_uuid") or ""),
            token,
            str(row.get("codename") or ""),
            1 if int(row.get("unmatched") or 0) else 0,
            str(row.get("joined_at") or ""),
            row.get("left_at"),
            row.get("last_heartbeat_at"),
        )
        insert = """
            INSERT INTO live_presence_attendees (
                id, live_session_id, student_id, participant_uuid,
                visit_token, codename, unmatched, joined_at, left_at,
                last_heartbeat_at
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (id) DO UPDATE SET
                live_session_id = EXCLUDED.live_session_id,
                student_id = EXCLUDED.student_id,
                participant_uuid = EXCLUDED.participant_uuid,
                visit_token = EXCLUDED.visit_token,
                codename = EXCLUDED.codename,
                unmatched = EXCLUDED.unmatched,
                joined_at = EXCLUDED.joined_at,
                left_at = EXCLUDED.left_at,
                last_heartbeat_at = EXCLUDED.last_heartbeat_at
            RETURNING *
        """
        update_token = """
            UPDATE live_presence_attendees SET
                live_session_id = %s,
                student_id = %s,
                participant_uuid = %s,
                codename = %s,
                unmatched = %s,
                joined_at = %s,
                left_at = %s,
                last_heartbeat_at = %s
            WHERE visit_token = %s
            RETURNING *
        """
        token_params = (
            int(row["live_session_id"]),
            student_id,
            str(row.get("participant_uuid") or ""),
            str(row.get("codename") or ""),
            1 if int(row.get("unmatched") or 0) else 0,
            str(row.get("joined_at") or ""),
            row.get("left_at"),
            row.get("last_heartbeat_at"),
            token,
        )
        if savepoint:
            execute("SAVEPOINT attendee_upsert")
        try:
            stored = execute(insert, params).fetchone()
        except Exception as exc:
            if savepoint:
                execute("ROLLBACK TO SAVEPOINT attendee_upsert")
            if not _is_unique_violation(exc):
                raise
            stored = execute(update_token, token_params).fetchone()
        else:
            if savepoint:
                execute("RELEASE SAVEPOINT attendee_upsert")
        return dict(stored) if stored is not None else None

    def get_by_token(self, token: str) -> dict[str, Any] | None:
        """Return one attendee plus ``session_status``, or ``None``.

        Args:
            token: ``visit_token``.
        """
        cleaned = (token or "").strip()
        if not cleaned:
            return None
        with self._conn() as conn:
            row = conn.execute(
                """
                SELECT a.*, s.status AS session_status
                FROM live_presence_attendees a
                JOIN live_presence_sessions s ON s.id = a.live_session_id
                WHERE a.visit_token = %s
                LIMIT 1
                """,
                (cleaned,),
            ).fetchone()
        if row is None:
            return None
        item = _attendee_payload(row)
        item["session_status"] = str(row.get("session_status") or "")
        return item

    def get_by_id(self, attendee_id: int) -> dict[str, Any] | None:
        """Return one attendee by primary key.

        Args:
            attendee_id: ``live_presence_attendees.id``.
        """
        with self._conn() as conn:
            row = conn.execute(
                """
                SELECT * FROM live_presence_attendees
                WHERE id = %s
                """,
                (int(attendee_id),),
            ).fetchone()
        return _attendee_payload(row) if row else None

    def get_by_ids(
        self, attendee_ids: list[int] | tuple[int, ...]
    ) -> dict[int, dict[str, Any]]:
        """Return attendee overlays keyed by ``live_presence_attendees.id``.

        One checkout serves the whole roster instead of one per row (MCK-592).

        Args:
            attendee_ids: ``live_session_attendees.id`` values to load.

        Returns:
            ``{id: attendee_payload}`` for rows Postgres has.
        """
        ids = [int(aid) for aid in attendee_ids if aid not in (None, "")]
        if not ids:
            return {}
        marks = ",".join(["%s"] * len(ids))
        with self._conn() as conn:
            rows = conn.execute(
                f"""
                SELECT * FROM live_presence_attendees
                WHERE id IN ({marks})
                """,
                tuple(ids),
            ).fetchall()
        out: dict[int, dict[str, Any]] = {}
        for row in rows or []:
            item = _attendee_payload(row)
            out[int(item["id"])] = item
        return out

    def present_count(self, session_id: int) -> int:
        """Count attendees with no ``left_at`` in this session.

        Args:
            session_id: ``live_presence_sessions.id``.
        """
        with self._conn() as conn:
            row = conn.execute(
                """
                SELECT COUNT(*) AS count
                FROM live_presence_attendees
                WHERE live_session_id = %s AND left_at IS NULL
                """,
                (int(session_id),),
            ).fetchone()
        return int(row["count"] if row else 0)

    def present_rev(self, session_id: int) -> str:
        """Cheap token that changes whenever the present set changes.

        One query: how many are present, plus two sums over their ids, so a
        leave, a sweep, a join or a rejoin all move it (MCK-184).

        Args:
            session_id: ``live_presence_sessions.id``.
        """
        with self._conn() as conn:
            row = conn.execute(
                """
                SELECT COUNT(*) AS n,
                       COALESCE(SUM(id), 0) AS s1,
                       COALESCE(SUM(id::bigint * id::bigint), 0) AS s2
                FROM live_presence_attendees
                WHERE live_session_id = %s AND left_at IS NULL
                """,
                (int(session_id),),
            ).fetchone()
        if not row:
            return "0"
        return f"{int(row['n'])}.{int(row['s1'])}.{int(row['s2'])}"

    def present_rev_for_students(
        self, session_id: int, student_ids: list[int] | tuple[int, ...]
    ) -> str:
        """Cheap token for the present rows of these roster ids.

        Same shape as :meth:`present_rev` (count, sum of attendee ids, sum
        of squares) but only rows whose ``student_id`` is in
        ``student_ids``. A join on another team does not move this token.

        Args:
            session_id: ``live_presence_sessions.id``.
            student_ids: Roster ids this phone watches.
        """
        ids = [int(sid) for sid in student_ids]
        if not ids:
            return "0.0.0"
        marks = ",".join(["%s"] * len(ids))
        with self._conn() as conn:
            row = conn.execute(
                f"""
                SELECT COUNT(*) AS n,
                       COALESCE(SUM(id), 0) AS s1,
                       COALESCE(SUM(id::bigint * id::bigint), 0) AS s2
                FROM live_presence_attendees
                WHERE live_session_id = %s AND left_at IS NULL
                  AND student_id IN ({marks})
                """,
                (int(session_id), *ids),
            ).fetchone()
        if not row:
            return "0"
        return f"{int(row['n'])}.{int(row['s1'])}.{int(row['s2'])}"

    def resume_if_stale(
        self,
        attendee: dict[str, Any],
        *,
        write_window_s: float,
        stale_s: float,
        sweep_interval_s: float,
    ) -> dict[str, Any]:
        """Write ``last_heartbeat_at`` when the last beat is older than the window.

        Args:
            attendee: Row from ``get_by_token`` (includes session status).
            write_window_s: Skip the write when the last beat is newer.
            stale_s: Heartbeat age that marks someone else left.
            sweep_interval_s: Minimum seconds between sweeps for this session.

        Returns:
            Attendee row after the optional write. ``left_at`` is cleared.
        """
        last = _parse_iso(attendee.get("last_heartbeat_at"))
        fresh = (
            last is not None
            and not attendee.get("left_at")
            and write_window_s > 0
            and (datetime.now() - last).total_seconds() < write_window_s
        )
        if fresh:
            return _attendee_payload(attendee)
        session_id = int(attendee["live_session_id"])
        try:
            self.sweep(
                session_id,
                except_token=str(attendee.get("visit_token") or ""),
                stale_s=stale_s,
                min_interval_s=sweep_interval_s,
            )
        except LivePresenceUnavailable:
            # A Postgres blip is not grounds to mark classmates left.
            pass
        now = datetime.now().replace(microsecond=0).isoformat()
        token = str(attendee.get("visit_token") or "").strip()
        with self._conn() as conn:
            stored = conn.execute(
                """
                UPDATE live_presence_attendees
                SET left_at = NULL,
                    last_heartbeat_at = %s
                WHERE id = %s AND visit_token = %s
                RETURNING *
                """,
                (now, int(attendee["id"]), token),
            ).fetchone()
        self.heartbeat_writes += 1
        if stored is None:
            raise LivePresenceUnavailable("heartbeat update missed the attendee row")
        return _attendee_payload(stored)

    def sweep(
        self,
        session_id: int,
        *,
        except_token: str = "",
        stale_s: float,
        min_interval_s: float,
    ) -> int:
        """Set ``left_at`` when a heartbeat is older than ``stale_s``.

        Args:
            session_id: Live session id.
            except_token: Rejoin token to leave present (the caller).
            stale_s: Age in seconds.
            min_interval_s: Skip when this session was swept recently.

        Returns:
            How many attendees were marked left.
        """
        now_m = time.monotonic()
        with self._sweep_lock:
            last_sweep = self._sweep_at.get(int(session_id), 0.0)
            if now_m - last_sweep < min_interval_s:
                return 0
            self._sweep_at[int(session_id)] = now_m
        skip = (except_token or "").strip()
        stamp = datetime.now().replace(microsecond=0).isoformat()
        now = datetime.now().replace(microsecond=0)
        marked = 0
        try:
            with self._conn() as conn:
                rows = conn.execute(
                    """
                    SELECT id, visit_token, last_heartbeat_at, joined_at
                    FROM live_presence_attendees
                    WHERE live_session_id = %s AND left_at IS NULL
                    """,
                    (int(session_id),),
                ).fetchall()
                for row in rows:
                    token = str(row.get("visit_token") or "")
                    if skip and token == skip:
                        continue
                    last = _parse_iso(row.get("last_heartbeat_at") or row.get("joined_at"))
                    if last is None:
                        continue
                    if (now - last).total_seconds() < stale_s:
                        continue
                    conn.execute(
                        """
                        UPDATE live_presence_attendees
                        SET left_at = %s
                        WHERE id = %s AND left_at IS NULL
                        """,
                        (stamp, int(row["id"])),
                    )
                    marked += 1
        except LivePresenceUnavailable:
            return 0
        return marked

    def mark_left(self, attendee_id: int, left_at: str) -> None:
        """Set ``left_at`` for one attendee (explicit leave).

        Args:
            attendee_id: Presence primary key.
            left_at: ISO timestamp.
        """
        with self._conn() as conn:
            conn.execute(
                """
                UPDATE live_presence_attendees
                SET left_at = %s
                WHERE id = %s AND left_at IS NULL
                """,
                (left_at, int(attendee_id)),
            )

    def mark_session_ended(self, session_id: int, ended_at: str) -> None:
        """Mark the session ended and close still-present attendees.

        Args:
            session_id: Live session id.
            ended_at: ISO timestamp.
        """
        with self._conn() as conn:
            conn.execute(
                """
                UPDATE live_presence_sessions
                SET status = 'ended', ended_at = %s
                WHERE id = %s
                """,
                (ended_at, int(session_id)),
            )
            conn.execute(
                """
                UPDATE live_presence_attendees
                SET left_at = COALESCE(left_at, %s)
                WHERE live_session_id = %s AND left_at IS NULL
                """,
                (ended_at, int(session_id)),
            )

    def backfill_active(self, sqlite_conn: Any) -> tuple[int, int]:
        """Copy active sqlite sessions and their attendees into Postgres.

        Every worker runs this at boot. The copy takes
        ``pg_advisory_xact_lock`` so only one worker writes at a time, and
        each attendee insert treats a duplicate ``visit_token`` as an
        update. A second boot changes nothing and does not raise.
        This is the only boot-time data copy into live Postgres. Schema
        setup uses its own advisory lock and does not insert attendees.

        Args:
            sqlite_conn: Open school sqlite connection.

        Returns:
            ``(sessions, attendees)`` copied.
        """
        sessions = [
            dict(row)
            for row in sqlite_conn.execute(
                """
                SELECT id, class_id, status, started_at, ended_at
                FROM live_class_sessions
                WHERE status = 'active'
                """
            ).fetchall()
        ]
        people: list[dict[str, Any]] = []
        for item in sessions:
            people.extend(
                dict(row)
                for row in sqlite_conn.execute(
                    """
                    SELECT * FROM live_session_attendees
                    WHERE live_session_id = ?
                    """,
                    (int(item["id"]),),
                ).fetchall()
            )
        if not sessions and not people:
            return 0, 0
        with self._conn(bypass_breaker=True) as conn:
            raw = conn.connection
            with raw.transaction():
                raw.execute(
                    "SELECT pg_advisory_xact_lock(%s)",
                    (PRESENCE_BACKFILL_LOCK,),
                )
                for item in sessions:
                    self._upsert_session_on(raw.execute, item)
                for person in people:
                    self._write_attendee(raw.execute, person, savepoint=True)
        logger.info(
            "live presence backfill sessions=%s attendees=%s",
            len(sessions),
            len(people),
        )
        return len(sessions), len(people)

    def _upsert_session_on(self, execute: Any, session_row: dict[str, Any]) -> None:
        """Insert or update one session on a connection that may be in a transaction.

        Args:
            execute: ``execute(sql, params)`` for the locked connection.
            session_row: ``live_class_sessions`` mapping.
        """
        execute(
            """
            INSERT INTO live_presence_sessions (
                id, class_id, status, started_at, ended_at
            ) VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (id) DO UPDATE SET
                class_id = EXCLUDED.class_id,
                status = EXCLUDED.status,
                started_at = EXCLUDED.started_at,
                ended_at = EXCLUDED.ended_at
            """,
            (
                int(session_row["id"]),
                int(session_row["class_id"]),
                str(session_row.get("status") or "active"),
                session_row.get("started_at"),
                session_row.get("ended_at"),
            ),
        )

    @contextmanager
    def _conn(self, *, bypass_breaker: bool = False) -> Iterator[_PresenceConnection]:
        """Check out one autocommit connection.

        A checkout that has been idle past ``_MAX_IDLE_SECONDS`` is closed
        and replaced. The wrapper retries one statement when the pooler has
        already dropped the socket.

        Args:
            bypass_breaker: Boot DDL and backfill skip the connect breaker.

        Yields:
            A connection wrapper with ``execute``.

        Raises:
            LivePresenceUnavailable: Connect, pool wait, or a server error.
        """
        try:
            from presence_diag import record_pool_wait
        except ImportError:
            from lms.presence_diag import record_pool_wait
        wait_t0 = time.perf_counter()
        acquired = self._sem.acquire(timeout=_POOL_WAIT_SECONDS)
        record_pool_wait((time.perf_counter() - wait_t0) * 1000.0, busy=not acquired)
        if not acquired:
            raise LivePresenceUnavailable("live presence pool busy")
        if not bypass_breaker and presence_force_open():
            self._sem.release()
            raise LivePresenceCircuitOpen("circuit open")
        wrapped: _PresenceConnection | None = None
        try:
            raw = self._take_idle()
            if raw is None:
                own_dial = False
                if (
                    not bypass_breaker
                    and self._dial_singleflight_active()
                ):
                    own_dial = self._dial_lock.acquire(blocking=False)
                    if not own_dial:
                        note_presence_blip("dial in flight")
                        raise LivePresenceDialInFlight("dial in flight")
                try:
                    raw = self._connect(bypass_breaker=bypass_breaker)
                finally:
                    if own_dial:
                        self._dial_lock.release()
            wrapped = _PresenceConnection(self, raw)
            try:
                yield wrapped
            except Exception:
                self._close_quietly(wrapped.connection)
                wrapped.connection = None
                raise
            else:
                self._park(wrapped.connection)
                wrapped.connection = None
                self._note_checkout(ok=True)
        except LivePresenceUnavailable as exc:
            # Pool wait is a full semaphore, not a dead server. Constraint
            # failures are converted below and are not marked down either.
            # Dial-in-flight is a peer backing off while another thread dials.
            if (
                "pool busy" not in str(exc)
                and not isinstance(exc, LivePresenceDialInFlight)
            ):
                self._note_checkout(ok=False)
            raise
        except Exception as exc:
            if _is_db_error(exc):
                if _is_reconnectable(exc):
                    self._note_checkout(ok=False)
                raise LivePresenceUnavailable(
                    "live presence store unavailable"
                ) from exc
            raise
        finally:
            self._sem.release()

    def _take_idle(self) -> Any:
        """Return a recently used connection, closing stale siblings.

        Returns:
            A psycopg connection, or ``None`` when the pool needs a new one.
        """
        now = time.monotonic()
        stale: list[Any] = []
        chosen: Any = None
        with self._idle_lock:
            while self._idle:
                conn, returned_at = self._idle.pop()
                if getattr(conn, "closed", False):
                    stale.append(conn)
                    continue
                if now - returned_at >= _MAX_IDLE_SECONDS:
                    stale.append(conn)
                    continue
                chosen = conn
                break
        for conn in stale:
            self._close_quietly(conn)
        return chosen

    def _park(self, conn: Any) -> None:
        """Return a live connection to the idle list.

        Args:
            conn: Connection to keep, or ``None``.
        """
        if conn is None or getattr(conn, "closed", False):
            self._close_quietly(conn)
            return
        with self._idle_lock:
            self._idle.append((conn, time.monotonic()))

    def _connect(self, *, bypass_breaker: bool = False) -> Any:
        """Open one autocommit connection on the presence schema.

        Postgres is dialed only after the pool slot is taken and never while
        ``_idle_lock`` or ``_breaker_lock`` is held.

        Args:
            bypass_breaker: Boot paths call ``psycopg.connect`` without the
                breaker.

        Returns:
            psycopg connection.

        Raises:
            LivePresenceCircuitOpen: The connect breaker is open.
            Exception: Driver errors from ``psycopg.connect``.
        """
        probe_owner: int | None = None
        try:
            probe_owner = self._breaker_before_connect(bypass_breaker=bypass_breaker)
            if (
                not bypass_breaker
                and presence_breaker_enabled()
                and self._connect_failure_cooldown_active(probe_owner=probe_owner)
            ):
                note_presence_blip("connect failure cooldown")
                raise LivePresenceDialInFlight("connect failure cooldown")
            conn = self._dial_postgres()
            if not bypass_breaker and presence_breaker_enabled():
                self._breaker_record_connect_success()
            return conn
        except LivePresenceDialInFlight:
            raise
        except Exception as exc:
            if not bypass_breaker and _is_connect_phase_error(exc):
                with self._breaker_lock:
                    self._last_connect_fail_at = time.monotonic()
                self._breaker_record_connect_failure(type(exc).__name__)
            raise
        finally:
            if probe_owner is not None:
                self._breaker_release_probe(probe_owner)

    def _dial_postgres(self) -> Any:
        """Run ``psycopg.connect`` and set the presence schema.

        Returns:
            psycopg connection.
        """
        import psycopg
        from psycopg.rows import dict_row

        try:
            from sentry_db_trace import trace_pg_call
        except ImportError:
            from lms.sentry_db_trace import trace_pg_call

        timeout = presence_connect_timeout_seconds()

        def open_conn() -> Any:
            """Open one autocommit psycopg connection on the presence DSN."""
            return psycopg.connect(
                self.dsn,
                autocommit=True,
                row_factory=dict_row,
                connect_timeout=timeout,
                # Fly's pooled DATABASE_URL goes through PgBouncer (transaction
                # mode). Prepared statements are not safe on that pool.
                prepare_threshold=None,
                keepalives=1,
                keepalives_idle=30,
                keepalives_interval=5,
                keepalives_count=3,
                tcp_user_timeout=_TCP_USER_TIMEOUT_MS,
            )

        try:
            from presence_diag import record_dial
        except ImportError:
            from lms.presence_diag import record_dial

        def timed_open_conn() -> Any:
            t0 = time.perf_counter()
            try:
                result = open_conn()
            except Exception as exc:
                ms = (time.perf_counter() - t0) * 1000.0
                name = type(exc).__name__
                outcome = "timeout" if ("Timeout" in name or "timeout" in str(exc).lower()) else "err"
                record_dial(ms, outcome=outcome)
                raise
            record_dial((time.perf_counter() - t0) * 1000.0, outcome="ok")
            return result

        conn = trace_pg_call("db.pg.presence", "connect", timed_open_conn)
        if self.schema:
            conn.execute(f'SET search_path TO "{self.schema}"')
        return conn

    @staticmethod
    def _close_quietly(conn: Any) -> None:
        """Close a connection and ignore a second failure.

        Args:
            conn: psycopg connection or ``None``.
        """
        try:
            conn.close()
        except Exception:
            return



def _is_unique_violation(exc: BaseException) -> bool:
    """True when Postgres rejected a duplicate key.

    Args:
        exc: Driver exception from an insert.
    """
    if type(exc).__name__ == "UniqueViolation":
        return True
    code = getattr(exc, "sqlstate", None) or getattr(exc, "pgcode", None)
    return str(code or "") == "23505"


def _is_db_error(exc: BaseException) -> bool:
    """True when ``exc`` is a psycopg or connection failure.

    Args:
        exc: Exception from a presence call.
    """
    try:
        import psycopg
    except ImportError:
        return False
    return isinstance(exc, psycopg.Error)


def _is_reconnectable(exc: BaseException) -> bool:
    """True when a new connection can safely retry this statement.

    Constraint failures stay put. Idle-timeout and dropped sockets do not.

    Args:
        exc: Exception from ``execute``.
    """
    if not _is_db_error(exc):
        return False
    if type(exc).__name__ in _RECONNECTABLE_ERRORS:
        return True
    text = str(exc).lower()
    return (
        "client_idle_timeout" in text
        or "server closed the connection" in text
    )
