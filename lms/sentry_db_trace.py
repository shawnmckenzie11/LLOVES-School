"""Manual Postgres and SQLite timing for Sentry (MCK-597).

sentry-sdk 2.x has no psycopg3 or sqlite3 integration in this deployment.
These helpers time connect and execute at fixed choke points without
shipping SQL text, bind values, or DSN fragments. Spans use static names
only. Aggregate counts and milliseconds land on the request root span via
``live_transaction_data``.
"""

from __future__ import annotations

import sqlite3
import threading
import time
from collections.abc import Callable
from typing import Any, TypeVar

try:
    from sentry_wire import (
        _sentry_sdk,
        live_trace_span,
        live_transaction_data,
    )
except ImportError:
    from lms.sentry_wire import (  # type: ignore[no-redef]
        _sentry_sdk,
        live_trace_span,
        live_transaction_data,
    )

_DB_OP = "db"
_SLOW_QUERY_MS = 5.0
_SLOW_SPAN_CAP = 50
_Tls = threading.local()
_T = TypeVar("_T")


def _sentry_client_active() -> bool:
    """Return whether this process has an initialised Sentry client."""
    sdk = _sentry_sdk()
    if sdk is None:
        return False
    try:
        return bool(sdk.get_client().is_active())
    except Exception:  # noqa: BLE001
        return False


def _db_trace_enabled() -> bool:
    """Return whether the current root transaction is sampled for db tracing.

    Caches the decision per root span id so unsampled ``/state`` polls avoid
    repeating scope work on every sqlite execute after the first call.
    """
    if not _sentry_client_active():
        return False
    try:
        sdk = _sentry_sdk()
        cached_gen = getattr(_Tls, "db_trace_gen", None)
        if cached_gen is not None and hasattr(sdk, "get_current_span"):
            span = sdk.get_current_span()
            if span is not None:
                generation = str(getattr(span, "span_id", "") or getattr(span, "trace_id", "") or "")
                if generation and generation == cached_gen:
                    return bool(_Tls.db_trace_enabled)
        scope = sdk.get_current_scope()
        root = getattr(scope, "root_span", None) or getattr(scope, "transaction", None)
        if root is None and hasattr(sdk, "get_current_span"):
            root = sdk.get_current_span()
        if root is None:
            return False
        generation = str(getattr(root, "span_id", "") or getattr(root, "trace_id", "") or "")
        if not generation:
            return False
        if generation == cached_gen:
            return bool(_Tls.db_trace_enabled)
        sampled = bool(getattr(root, "sampled", False))
        _Tls.db_trace_gen = generation
        _Tls.db_trace_enabled = sampled
        _Tls.tx_bucket_key = None
        _Tls.buckets = {}
        _Tls.slow_spans_emitted = 0
        _Tls.slow_spans_suppressed = 0
        return sampled
    except Exception:  # noqa: BLE001
        return False


def school_sqlite_connection_factory() -> type[sqlite3.Connection]:
    """Return a ``sqlite3.Connection`` subclass for the school database."""
    if not _sentry_client_active():
        return sqlite3.Connection

    base_name = "db.sqlite.school"

    class SentrySchoolSqliteConnection(sqlite3.Connection):
        """School sqlite connection with sampled execute timing.

        ``cursor().execute`` is not wrapped; those calls are rare on the hot
        path and are still untraced (MCK-597 gap).
        """

        def execute(self, sql: str, parameters: Any = (), /, *args: Any, **kwargs: Any) -> sqlite3.Cursor:
            """Run one traced ``execute`` on the school database."""
            return _trace_sqlite(super().execute, base_name, "execute", sql, parameters, *args, **kwargs)

        def executemany(self, sql: str, parameters: Any, /, *args: Any, **kwargs: Any) -> sqlite3.Cursor:
            """Run one traced ``executemany`` on the school database."""
            return _trace_sqlite(super().executemany, base_name, "executemany", sql, parameters, *args, **kwargs)

        def executescript(self, sql_script: str, /, *args: Any, **kwargs: Any) -> sqlite3.Cursor:
            """Run one traced ``executescript`` on the school database."""
            return _trace_sqlite(
                super().executescript, base_name, "executescript", sql_script, (), *args, **kwargs
            )

    return SentrySchoolSqliteConnection


def gameshow_sqlite_connection_factory() -> type[sqlite3.Connection]:
    """Return a ``sqlite3.Connection`` subclass for the game-show database."""
    if not _sentry_client_active():
        return sqlite3.Connection

    base_name = "db.sqlite.gameshow"

    class SentryGameShowSqliteConnection(sqlite3.Connection):
        """Game-show sqlite connection with sampled execute timing.

        ``cursor().execute`` is not wrapped; same MCK-597 gap as the school
        subclass.
        """

        def execute(self, sql: str, parameters: Any = (), /, *args: Any, **kwargs: Any) -> sqlite3.Cursor:
            """Run one traced ``execute`` on the game-show database."""
            return _trace_sqlite(super().execute, base_name, "execute", sql, parameters, *args, **kwargs)

        def executemany(self, sql: str, parameters: Any, /, *args: Any, **kwargs: Any) -> sqlite3.Cursor:
            """Run one traced ``executemany`` on the game-show database."""
            return _trace_sqlite(super().executemany, base_name, "executemany", sql, parameters, *args, **kwargs)

        def executescript(self, sql_script: str, /, *args: Any, **kwargs: Any) -> sqlite3.Cursor:
            """Run one traced ``executescript`` on the game-show database."""
            return _trace_sqlite(
                super().executescript, base_name, "executescript", sql_script, (), *args, **kwargs
            )

    return SentryGameShowSqliteConnection


def trace_pg_call(
    base_name: str,
    operation: str,
    work: Callable[[], _T],
) -> _T:
    """Time one Postgres connect or execute when a sampled transaction is active.

    Args:
        base_name: Static span label such as ``db.pg.presence``.
        operation: Static operation label such as ``execute`` or ``connect``.
        work: Callable that runs the driver call.

    Returns:
        Whatever ``work`` returns.
    """
    if not _db_trace_enabled():
        return work()
    _reset_buckets_if_needed()
    started = time.perf_counter()
    try:
        return work()
    finally:
        duration_ms = (time.perf_counter() - started) * 1000.0
        _record_db_timing(base_name, operation, duration_ms)


def traced_pg_execute(
    base_name: str,
    raw: Any,
    sql: str,
    params: Any = None,
    **kwargs: Any,
) -> Any:
    """Trace one ``raw.execute`` with a static span label.

    Args:
        base_name: Static span label such as ``db.pg.board``.
        raw: psycopg connection.
        sql: SQL text for the driver only.
        params: Optional bind values for the driver.
        **kwargs: Passed through to psycopg ``execute``.

    Returns:
        The cursor from the driver.
    """

    def run() -> Any:
        """Run the driver execute call."""
        if params is None and not kwargs:
            return raw.execute(sql)
        return raw.execute(sql, params, **kwargs)

    return trace_pg_call(base_name, "execute", run)


def _trace_sqlite(
    method: Callable[..., sqlite3.Cursor],
    base_name: str,
    operation: str,
    sql: str,
    parameters: Any,
    *args: Any,
    **kwargs: Any,
) -> sqlite3.Cursor:
    """Run a sqlite driver method with optional Sentry timing.

    SQL and parameters are never attached to Sentry; they only go to sqlite.

    Args:
        method: Bound ``execute``, ``executemany``, or ``executescript``.
        base_name: Static span label.
        operation: Static operation label.
        sql: Statement text for the driver only.
        parameters: Bind values for the driver only.
        *args: Extra positional args for the driver.
        **kwargs: Extra keyword args for the driver.

    Returns:
        The cursor from the driver.
    """
    if not _db_trace_enabled():
        if operation == "executescript":
            return method(sql, *args, **kwargs)
        return method(sql, parameters, *args, **kwargs)
    _reset_buckets_if_needed()
    started = time.perf_counter()
    try:
        if operation == "executescript":
            return method(sql, *args, **kwargs)
        return method(sql, parameters, *args, **kwargs)
    finally:
        duration_ms = (time.perf_counter() - started) * 1000.0
        _record_db_timing(base_name, operation, duration_ms)


def _transaction_bucket_key() -> str | None:
    """Return a stable id for the sampled root transaction, if any."""
    if not _db_trace_enabled():
        return None
    generation = getattr(_Tls, "db_trace_gen", None)
    return str(generation) if generation else None


def _reset_buckets_if_needed() -> None:
    """Clear per-transaction counters when the root transaction changes."""
    bucket_key = _transaction_bucket_key()
    if bucket_key is None:
        return
    if getattr(_Tls, "tx_bucket_key", None) != bucket_key:
        _Tls.tx_bucket_key = bucket_key
        _Tls.buckets = {}
        _Tls.slow_spans_emitted = 0
        _Tls.slow_spans_suppressed = 0


def _record_db_timing(base_name: str, operation: str, duration_ms: float) -> None:
    """Update aggregate db metrics and maybe emit a slow-query child span.

    Args:
        base_name: Static span label such as ``db.sqlite.school``.
        operation: Static operation label from the call site.
        duration_ms: Wall time for the driver call.
    """
    if not _db_trace_enabled():
        return
    try:
        buckets: dict[str, list[float]] = getattr(_Tls, "buckets", None) or {}
        _Tls.buckets = buckets
        totals = buckets.setdefault(base_name, [0.0, 0.0])
        totals[0] += 1.0
        totals[1] += duration_ms
        count = int(totals[0])
        total_ms = round(totals[1], 3)
        if duration_ms >= _SLOW_QUERY_MS:
            emitted = int(getattr(_Tls, "slow_spans_emitted", 0) or 0)
            if emitted < _SLOW_SPAN_CAP:
                _Tls.slow_spans_emitted = emitted + 1
                span_name = base_name
                if operation:
                    span_name = f"{base_name}.{operation}"
                with live_trace_span(
                    _DB_OP,
                    span_name,
                    {"db.duration_ms": round(duration_ms, 3)},
                ):
                    pass
            else:
                suppressed = int(getattr(_Tls, "slow_spans_suppressed", 0) or 0)
                _Tls.slow_spans_suppressed = suppressed + 1
        suppressed = int(getattr(_Tls, "slow_spans_suppressed", 0) or 0)
        payload: dict[str, Any] = {
            f"{base_name}.query_count": count,
            f"{base_name}.query_ms": total_ms,
        }
        if suppressed:
            payload["db.slow_spans_suppressed"] = suppressed
        live_transaction_data(**payload)
    except Exception:  # noqa: BLE001 - telemetry never blocks a request
        return