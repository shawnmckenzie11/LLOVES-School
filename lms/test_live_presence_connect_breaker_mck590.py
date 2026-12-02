"""MCK-590: per-store Postgres connect circuit breaker."""

from __future__ import annotations

import os
import sys
import threading
import time
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

LMS_DIR = Path(__file__).resolve().parent
if str(LMS_DIR) not in sys.path:
    sys.path.insert(0, str(LMS_DIR))

os.environ.setdefault("ALLOW_DEV_VERIFICATION_CODE", "1")

import psycopg  # noqa: E402

from live_presence import (  # noqa: E402
    LivePresenceCircuitOpen,
    LivePresenceStore,
    LivePresenceUnavailable,
    connect_breaker_is_open,
    presence_connect_cooldown_seconds,
    presence_connect_timeout_seconds,
    presence_force_open,
    reset_connect_breaker_for_tests,
)
from test_live_presence_pool import _Conn  # noqa: E402


def _store(pool_size: int = 2) -> LivePresenceStore:
    """Bare ``LivePresenceStore`` with the real ``_connect`` path."""
    store = LivePresenceStore.__new__(LivePresenceStore)
    store.dsn = "postgresql://unused"
    store.schema = None
    store.heartbeat_writes = 0
    store._pool_size = pool_size
    store._sem = threading.BoundedSemaphore(pool_size)
    store._idle = []
    store._idle_lock = threading.Lock()
    store._sweep_at = {}
    store._sweep_lock = threading.Lock()
    store._ping_at = 0.0
    store._ping_ok = False
    store._closed = False
    store._breaker_lock = threading.Lock()
    store._breaker_open = False
    store._breaker_open_until = 0.0
    store._probe_in_flight = False
    store._probe_lease_until = 0.0
    store._consecutive_connect_fails = 0
    store._recent_connect_fail_at = []
    return store


class PresenceConnectBreakerTests(unittest.TestCase):
    """Breaker trips, probes once, and fails fast."""

    def setUp(self) -> None:
        self.store = _store()
        reset_connect_breaker_for_tests(self.store)
        self._env = mock.patch.dict(
            os.environ,
            {
                "LIVE_PG_BREAKER_ENABLED": "1",
                "LIVE_PG_CONNECT_TIMEOUT": "2",
                "LIVE_PG_BREAKER_COOLDOWN_S": "0.2",
                "LIVE_PG_FORCE_OPEN": "0",
            },
            clear=False,
        )
        self._env.start()

    def tearDown(self) -> None:
        self._env.stop()

    def test_connect_timeout_minimum_two(self) -> None:
        """``LIVE_PG_CONNECT_TIMEOUT`` is a whole number, floored at 2."""
        os.environ["LIVE_PG_CONNECT_TIMEOUT"] = "1"
        self.assertEqual(presence_connect_timeout_seconds(), 2)
        with mock.patch("psycopg.connect") as connect:
            connect.return_value = _Conn("live")
            self.store._dial_postgres()
        self.assertEqual(connect.call_args.kwargs["connect_timeout"], 2)

    def test_trips_after_two_failures_within_ten_seconds(self) -> None:
        """Two dial failures inside the window open the circuit."""
        with mock.patch(
            "psycopg.connect",
            side_effect=psycopg.OperationalError("down"),
        ):
            for _ in range(2):
                with self.assertRaises(LivePresenceUnavailable):
                    with self.store._conn():
                        pass
        self.assertTrue(connect_breaker_is_open(self.store))
        with self.assertRaises(LivePresenceCircuitOpen):
            with self.store._conn():
                pass

    def test_trips_after_three_consecutive_failures(self) -> None:
        """Three consecutive dials trip the breaker."""
        with mock.patch(
            "psycopg.connect",
            side_effect=psycopg.OperationalError("down"),
        ):
            for _ in range(3):
                with self.assertRaises(
                    (LivePresenceUnavailable, LivePresenceCircuitOpen)
                ):
                    with self.store._conn():
                        pass
        self.assertTrue(connect_breaker_is_open(self.store))

    def test_query_error_does_not_trip(self) -> None:
        """A ``UniqueViolation`` on a query does not open the breaker."""
        bad = _Conn("bad", error=psycopg.errors.UniqueViolation("dup"))
        with mock.patch("psycopg.connect", return_value=bad):
            with self.assertRaises(LivePresenceUnavailable):
                with self.store._conn() as conn:
                    conn.execute("INSERT")
        self.assertFalse(connect_breaker_is_open(self.store))

    def test_one_probe_under_concurrency(self) -> None:
        """Exactly one thread dials after cooldown; others fail fast."""
        calls = {"n": 0}

        def fake_connect(*_a: Any, **_k: Any) -> _Conn:
            calls["n"] += 1
            raise psycopg.OperationalError("down")

        with mock.patch("psycopg.connect", fake_connect):
            for _ in range(2):
                with self.assertRaises(LivePresenceUnavailable):
                    with self.store._conn():
                        pass
        time.sleep(presence_connect_cooldown_seconds() + 0.05)
        results: list[bool] = []
        gate = threading.Barrier(3)

        def worker() -> None:
            gate.wait()
            try:
                with mock.patch("psycopg.connect", fake_connect):
                    with self.store._conn():
                        results.append(True)
            except LivePresenceCircuitOpen:
                results.append(False)

        threads = [threading.Thread(target=worker) for _ in range(3)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=5)
        self.assertEqual(calls["n"], 3)
        self.assertEqual(results.count(False), 2)

    def test_force_open_killswitch(self) -> None:
        """``LIVE_PG_FORCE_OPEN`` skips dials immediately."""
        os.environ["LIVE_PG_FORCE_OPEN"] = "1"
        self.assertTrue(presence_force_open())
        with mock.patch("psycopg.connect") as connect:
            with self.assertRaises(LivePresenceCircuitOpen):
                with self.store._conn():
                    pass
        connect.assert_not_called()

    def test_breaker_disabled_dials_each_time(self) -> None:
        """``LIVE_PG_BREAKER_ENABLED=0`` restores undamped dials."""
        os.environ["LIVE_PG_BREAKER_ENABLED"] = "0"
        calls = {"n": 0}

        def fake_connect(*_a: Any, **_k: Any) -> _Conn:
            calls["n"] += 1
            raise psycopg.OperationalError("down")

        with mock.patch("psycopg.connect", fake_connect):
            for _ in range(3):
                with self.assertRaises(LivePresenceUnavailable):
                    with self.store._conn():
                        pass
        self.assertEqual(calls["n"], 3)


class PresenceOutageGuardsTests(unittest.TestCase):
    """Outage is not absence; Leave still succeeds."""

    def test_apply_presence_fails_open(self) -> None:
        """Sqlite rows stay when the overlay cannot run."""
        from school_db import SchoolDB

        school = SchoolDB.__new__(SchoolDB)
        school.presence = mock.Mock()
        school.presence.get_by_id.side_effect = LivePresenceCircuitOpen("circuit open")
        row = {"id": 1, "left_at": None, "last_heartbeat_at": "2026-01-01"}
        out = school._apply_presence(dict(row))
        self.assertIsNone(out["left_at"])

    def test_present_student_ids_use_sqlite_only(self) -> None:
        """End-class attendance ids are read from sqlite attendees."""
        import inspect
        from school_db import SchoolDB

        source = inspect.getsource(SchoolDB.present_student_ids_for_live_class)
        self.assertIn("live_session_attendees", source)
        self.assertNotIn("self.presence", source)

    def test_mark_left_skips_presence_blip(self) -> None:
        """Explicit Leave succeeds when Postgres cannot mark left."""
        from school_db import SchoolDB

        school = SchoolDB.__new__(SchoolDB)
        school._lock = threading.Lock()
        school.conn = mock.Mock()
        school.conn.execute = mock.Mock()
        school.conn.commit = mock.Mock()
        row = {"id": 9, "live_session_id": 1, "student_id": 2, "left_at": None}
        school.conn.execute.return_value.fetchone.return_value = row
        school.presence = mock.Mock()
        school.presence.mark_left.side_effect = LivePresenceCircuitOpen("circuit open")
        school._apply_presence = lambda stored: stored  # type: ignore[method-assign]
        out = school.mark_live_session_attendee_left(1, student_id=2)
        self.assertIsNotNone(out)


if __name__ == "__main__":
    unittest.main()