#!/usr/bin/env python3
"""MCK-597: manual Postgres and sqlite db spans without SQL integrations."""

from __future__ import annotations

import json
import sqlite3
import os
import re
import sys
import tempfile
import time
import unittest
import uuid
from pathlib import Path
from typing import Any
from unittest import mock

LMS_DIR = Path(__file__).resolve().parent
REPO_ROOT = LMS_DIR.parent
sys.path.insert(0, str(LMS_DIR))
sys.path.insert(0, str(REPO_ROOT))

os.environ.pop("GOOGLE_CLIENT_ID", None)
os.environ.setdefault("ALLOW_DEV_VERIFICATION_CODE", "1")

import sentry_sdk  # noqa: E402
from sentry_sdk.transport import Transport  # noqa: E402

import psycopg  # noqa: E402

import sentry_db_trace  # noqa: E402
import sentry_wire  # noqa: E402
from live_presence import LivePresenceStore, LivePresenceUnavailable  # noqa: E402
from test_live_presence_pool import _bare_store  # noqa: E402
from test_sentry_ingest_mck527 import (  # noqa: E402
    _envelope_bytes,
    validate_transaction_envelope,
)

SQLISH = re.compile(r"\b(SELECT|INSERT|UPDATE|DELETE|FROM|WHERE|PRAGMA)\b", re.I)


class LivePresenceCircuitOpen(Exception):
    """Stand-in for the pool circuit exception (#567); tracing must not wrap it."""


class _Capture(Transport):
    """Collect transaction payloads in memory."""

    events: list[dict] = []

    def capture_envelope(self, envelope) -> None:
        """Store each transaction item."""
        for item in envelope.items:
            if item.type == "transaction":
                _Capture.events.append(item.payload.json)


class DbSpanScrubTests(unittest.TestCase):
    """Db child spans survive ``before_send_transaction`` without SQL or secrets."""

    def test_db_transaction_scrubs_sql_and_keeps_wire_fields(self) -> None:
        """Spans carry static labels only; ids and timestamps stay valid."""
        secret_sql = "SELECT codename FROM students WHERE visit_token = 'super-secret'"
        trace_id = uuid.uuid4().hex
        root_span_id = uuid.uuid4().hex[:16]
        event = {
            "event_id": uuid.uuid4().hex,
            "type": "transaction",
            "transaction": "GET /api/student/state",
            "start_timestamp": "2026-12-02T19:00:01.000000Z",
            "timestamp": "2026-12-02T19:00:01.500000Z",
            "platform": "python",
            "release": "lloves@test",
            "sdk": {"name": "sentry.python.flask", "version": "2.77.0", "packages": []},
            "contexts": {
                "trace": {
                    "trace_id": trace_id,
                    "span_id": root_span_id,
                    "op": "http.server",
                }
            },
            "request": {"url": "https://alc.mckenzian.com/api/student/state?v=visit-token"},
            "spans": [
                {
                    "trace_id": trace_id,
                    "span_id": uuid.uuid4().hex[:16],
                    "parent_span_id": root_span_id,
                    "op": "db",
                    "description": "db.sqlite.school.execute",
                    "start_timestamp": "2026-12-02T19:00:01.100000Z",
                    "timestamp": "2026-12-02T19:00:01.130000Z",
                    "data": {"db.duration_ms": 12.5},
                },
                {
                    "trace_id": trace_id,
                    "span_id": uuid.uuid4().hex[:16],
                    "parent_span_id": root_span_id,
                    "op": "db",
                    "description": "db.pg.presence.execute",
                    "start_timestamp": "2026-12-02T19:00:01.200000Z",
                    "timestamp": "2026-12-02T19:00:01.250000Z",
                    "data": {"db.duration_ms": 8.1},
                },
            ],
            "extra": {"note": secret_sql},
        }
        scrubbed = sentry_wire.before_send_transaction(dict(event))
        assert scrubbed is not None
        spans_json = json.dumps(scrubbed["spans"])
        self.assertNotIn("super-secret", spans_json)
        self.assertNotIn(secret_sql, spans_json)
        self.assertNotIn("visit-token", scrubbed["request"]["url"])
        self.assertNotIn("postgresql://", json.dumps(scrubbed))
        self.assertNotIn("@o0.ingest", json.dumps(scrubbed))
        for span in scrubbed["spans"]:
            data = span.get("data") or {}
            self.assertNotIn("db.params", data)
            self.assertNotIn("db.statement", data)
            desc = str(span.get("description") or "")
            self.assertFalse(SQLISH.search(desc), desc)
            self.assertIn("db.", desc)
        validate_transaction_envelope(_envelope_bytes(scrubbed))


class IntegrationRegistrationTests(unittest.TestCase):
    """Production init must not register SQL driver integrations."""

    def test_no_sql_integrations_on_init(self) -> None:
        """Psycopg and sqlite3 integrations are absent in sentry-sdk 2.x here."""
        _Capture.events = []
        options = sentry_wire.sentry_init_options("https://key@o0.ingest.sentry.io/1")
        options["transport"] = _Capture
        sentry_sdk.init(**options)
        self.addCleanup(lambda: sentry_sdk.init())
        client = sentry_sdk.get_client()
        names = sorted(client.integrations.keys())
        for banned in ("psycopg", "psycopg2", "sqlite3", "sqlalchemy"):
            self.assertNotIn(banned, names)
        with self.assertRaises(ImportError):
            from sentry_sdk.integrations.psycopg import PsycopgIntegration  # noqa: F401
        with self.assertRaises(ImportError):
            from sentry_sdk.integrations.sqlite3 import Sqlite3Integration  # noqa: F401


class DbOverheadMicrobenchTests(unittest.TestCase):
    """Without a sampled transaction, db tracing stays near zero cost."""

    def test_many_sqlite_calls_no_sentry_work(self) -> None:
        """100+ executes without Sentry do not open spans or touch transaction data."""
        conn = sentry_db_trace.school_sqlite_connection_factory()(":memory:")
        with mock.patch("sentry_db_trace.live_transaction_data") as data:
            with mock.patch("sentry_db_trace.live_trace_span") as span:
                with mock.patch("sentry_db_trace._db_trace_enabled", return_value=False):
                    for idx in range(120):
                        conn.execute("CREATE TABLE IF NOT EXISTS t (id INTEGER)")
                        conn.execute("INSERT INTO t VALUES (?)", (idx,))
                data.assert_not_called()
                span.assert_not_called()


class TransactionBucketTests(unittest.TestCase):
    """Aggregates key off the root transaction, not the active child span."""

    def test_query_count_with_nested_spans(self) -> None:
        """Nine executes across root + child share one query_count on the root."""
        _Capture.events = []
        options = sentry_wire.sentry_init_options("https://key@o0.ingest.sentry.io/1")
        options["transport"] = _Capture
        sentry_sdk.init(**options)
        self.addCleanup(lambda: sentry_sdk.init())

        records: list[dict[str, Any]] = []
        conn = sentry_db_trace.school_sqlite_connection_factory()(":memory:")
        with mock.patch(
            "sentry_db_trace.live_transaction_data",
            side_effect=lambda **kw: records.append(dict(kw)),
        ):
            with sentry_sdk.start_transaction(op="http.server", name="GET /state", sampled=True):
                with sentry_sdk.start_span(op="live.state", name="live.state.build"):
                    for idx in range(4):
                        conn.execute("SELECT ?", (idx,))
                for idx in range(5):
                    conn.execute("SELECT ?", (idx + 10,))
        self.assertGreaterEqual(len(records), 1)
        last = records[-1]
        self.assertEqual(last.get("db.sqlite.school.query_count"), 9)
        self.assertGreater(last.get("db.sqlite.school.query_ms", 0), 0)


class PgTraceWrapperTests(unittest.TestCase):
    """Postgres helpers pass exceptions through unchanged."""

    def test_trace_pg_call_reraises_circuit_open(self) -> None:
        """``LivePresenceCircuitOpen`` is not swallowed by timing wrappers."""

        def boom() -> None:
            raise LivePresenceCircuitOpen("circuit open")

        with self.assertRaises(LivePresenceCircuitOpen):
            sentry_db_trace.trace_pg_call("db.pg.presence", "execute", boom)

    def test_traced_pg_execute_unavailable_keeps_cause(self) -> None:
        """Driver errors surface with their original exception as ``__cause__``."""
        cause = psycopg.OperationalError("client_idle_timeout exceeded")

        class Raw:
            """Minimal psycopg stand-in."""

            def execute(self, _sql: str, _params: Any = None, **_kwargs: Any) -> None:
                raise cause

        with self.assertRaises(psycopg.OperationalError) as ctx:
            sentry_db_trace.traced_pg_execute("db.pg.presence", Raw(), "SELECT 1")
        self.assertIs(ctx.exception, cause)

    def test_presence_unavailable_wraps_db_error_with_cause(self) -> None:
        """``_conn`` still chains ``LivePresenceUnavailable`` from driver faults."""
        cause = psycopg.OperationalError("client_idle_timeout")

        class Raw:
            """Fails the first execute like a dropped pooler socket."""

            autocommit = True

            def execute(self, _sql: str, _params: Any = None, **_kwargs: Any) -> None:
                raise cause

        store = _bare_store(lambda: Raw())
        with mock.patch("live_presence._is_reconnectable", return_value=False):
            with self.assertRaises(LivePresenceUnavailable) as ctx:
                with store._conn() as wrapped:
                    wrapped.execute("SELECT 1")
        self.assertIs(ctx.exception.__cause__, cause)


class SqliteParityTests(unittest.TestCase):
    """Game-show factory matches school tracing; ``cursor()`` stays cold."""

    def test_gameshow_factory_traces_execute(self) -> None:
        """Game-show sqlite uses the same execute wrapper as school."""
        conn = sentry_db_trace.gameshow_sqlite_connection_factory()(":memory:")
        with mock.patch("sentry_db_trace._db_trace_enabled", return_value=True):
            with mock.patch("sentry_db_trace.live_transaction_data") as data:
                conn.execute("SELECT 1")
                data.assert_called()
                kwargs = data.call_args.kwargs
                self.assertIn("db.sqlite.gameshow.query_count", kwargs)

    def test_school_cursor_execute_untraced(self) -> None:
        """``cursor().execute`` is intentionally not wrapped (MCK-597 gap)."""
        conn = sentry_db_trace.school_sqlite_connection_factory()(":memory:")
        with mock.patch("sentry_db_trace._db_trace_enabled", return_value=True):
            with mock.patch("sentry_db_trace.live_transaction_data") as data:
                conn.cursor().execute("SELECT 1")
                data.assert_not_called()


class DeleteSessionTreeTransactionTests(unittest.TestCase):
    """Manual transactions must not use the reconnect-retry wrapper."""

    def test_mid_transaction_drop_rolls_back_like_main(self) -> None:
        """A pooler drop on statement 4 leaves both tables unchanged."""
        sid = 7
        state = {"attendees": 2, "sessions": 1}
        effects = {"committed": False, "rolled_back": False, "executes": 0}

        class Result:
            """Scripted ``fetchone`` row."""

            def __init__(self, n: int) -> None:
                self._n = n

            def fetchone(self) -> dict[str, int]:
                return {"n": self._n}

        class RawConn:
            """Applies deletes on ``commit`` only when ``autocommit`` is false."""

            def __init__(self) -> None:
                self.autocommit = True
                self._pending_attendee = False
                self._pending_session = False

            def execute(self, query: str, params: Any = None, **_kwargs: Any) -> Result:
                effects["executes"] += 1
                if query.lstrip().startswith("DELETE FROM live_presence_sessions WHERE id"):
                    raise psycopg.OperationalError("client_idle_timeout")
                if "COUNT" in query and "live_presence_attendees" in query:
                    return Result(state["attendees"])
                if "COUNT" in query and "live_presence_sessions" in query:
                    return Result(state["sessions"])
                if "DELETE FROM live_presence_attendees" in query:
                    if self.autocommit:
                        state["attendees"] = 0
                    else:
                        self._pending_attendee = True
                elif "DELETE FROM live_presence_sessions" in query:
                    if self.autocommit:
                        state["sessions"] = 0
                    else:
                        self._pending_session = True
                return Result(0)

            def commit(self) -> None:
                effects["committed"] = True
                if self._pending_attendee:
                    state["attendees"] = 0
                if self._pending_session:
                    state["sessions"] = 0

            def rollback(self) -> None:
                effects["rolled_back"] = True
                self._pending_attendee = False
                self._pending_session = False

        store = _bare_store(lambda: RawConn())
        with self.assertRaises(LivePresenceUnavailable):
            store.delete_session_tree(sid)

        self.assertEqual(state["attendees"], 2)
        self.assertEqual(state["sessions"], 1)
        self.assertFalse(effects["committed"])
        self.assertTrue(effects["rolled_back"])




class UnsampledFastPathTests(unittest.TestCase):
    """Unsampled and Sentry-off paths avoid tracing wrappers."""

    def test_factory_returns_plain_connection_when_sentry_off(self) -> None:
        """SchoolDB gets a stock ``sqlite3.Connection`` when Sentry is inactive."""
        with mock.patch("sentry_db_trace._sentry_client_active", return_value=False):
            self.assertIs(
                sentry_db_trace.school_sqlite_connection_factory(),
                sqlite3.Connection,
            )

    def test_unsampled_sqlite_probes_scope_once_per_transaction(self) -> None:
        """Unsampled roots cache the false decision; scope is read once per 150 executes."""
        scope_calls = 0

        class FakeRoot:
            """Unsampled HTTP root span."""

            span_id = "aaaaaaaaaaaaaaaa"
            trace_id = "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
            sampled = False

        class FakeScope:
            """Scope carrying one root span."""

            root_span = FakeRoot()
            transaction = None

        def get_scope() -> FakeScope:
            nonlocal scope_calls
            scope_calls += 1
            return FakeScope()

        fake_sdk = mock.MagicMock()
        fake_sdk.get_client.return_value.is_active.return_value = True
        fake_sdk.get_current_scope = get_scope
        fake_sdk.get_current_span.return_value = FakeRoot()
        with mock.patch("sentry_db_trace._sentry_client_active", return_value=True):
            with mock.patch("sentry_db_trace._sentry_sdk", return_value=fake_sdk):
                conn = sentry_db_trace.school_sqlite_connection_factory()(":memory:")
                with mock.patch("sentry_db_trace.live_transaction_data") as data:
                    with mock.patch("sentry_db_trace.live_trace_span") as span:
                        for _ in range(150):
                            conn.execute("SELECT 1")
        self.assertEqual(scope_calls, 1)
        data.assert_not_called()
        span.assert_not_called()


class SlowSpanCapTests(unittest.TestCase):
    """Slow-query child spans are capped per transaction."""

    def test_slow_spans_cap_at_fifty(self) -> None:
        """Extra slow queries increment ``db.slow_spans_suppressed`` only."""
        with mock.patch("sentry_db_trace._db_trace_enabled", return_value=True):
            with mock.patch("sentry_db_trace._reset_buckets_if_needed"):
                with mock.patch(
                    "sentry_db_trace.live_trace_span",
                    side_effect=lambda *a, **k: mock.MagicMock(__enter__=lambda s: None, __exit__=lambda *e: None),
                ) as span:
                    with mock.patch("sentry_db_trace.live_transaction_data") as data:
                        for _ in range(60):
                            sentry_db_trace._record_db_timing(
                                "db.sqlite.school", "execute", 10.0
                            )
                        self.assertEqual(span.call_count, 50)
                        self.assertEqual(sentry_db_trace._Tls.slow_spans_suppressed, 10)
                        last_payload = data.call_args_list[-1].kwargs
                        self.assertEqual(last_payload.get("db.slow_spans_suppressed"), 10)


class LiveDbSpanCaptureTests(unittest.TestCase):
    """Sampled request records sqlite aggregates and optional slow spans."""

    def test_sampled_sqlite_query_aggregates_on_transaction(self) -> None:
        """Manual wrapper attaches db span metadata on a sampled transaction."""
        _Capture.events = []
        options = sentry_wire.sentry_init_options("https://key@o0.ingest.sentry.io/1")
        options["transport"] = _Capture
        sentry_sdk.init(**options)
        self.addCleanup(lambda: sentry_sdk.init())

        conn = sentry_db_trace.school_sqlite_connection_factory()(":memory:")
        with sentry_sdk.start_transaction(op="http.server", name="GET /health", sampled=True):
            conn.execute("CREATE TABLE ping (n INTEGER)")
            conn.execute("SELECT 1")
            time.sleep(0.006)
            conn.execute("SELECT 2")
        sentry_sdk.flush()
        self.assertGreaterEqual(len(_Capture.events), 1)
        event = _Capture.events[-1]
        scrubbed = sentry_wire.before_send_transaction(dict(event))
        assert scrubbed is not None
        self.assertIn("db.sqlite.school.query_count", json.dumps(scrubbed))
        validate_transaction_envelope(_envelope_bytes(scrubbed))


if __name__ == "__main__":
    unittest.main()