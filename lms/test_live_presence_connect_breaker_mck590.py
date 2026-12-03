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
    _POOL_WAIT_SECONDS,
    LivePresenceCircuitOpen,
    LivePresenceDialInFlight,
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
    store._probe_owner = None
    store._probe_lease_until = 0.0
    store._consecutive_connect_fails = 0
    store._recent_connect_fail_at = []
    store._dial_lock = __import__('threading').Lock()
    store._last_connect_fail_at = 0.0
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


    def test_connect_failure_cooldown_blocks_redial(self) -> None:
        """No new dials within connect_timeout after the last failure."""
        with self.store._idle_lock:
            self.store._idle.clear()
        self.store._last_connect_fail_at = time.monotonic()
        with mock.patch("psycopg.connect") as connect:
            with self.assertRaises(LivePresenceDialInFlight):
                with self.store._conn():
                    pass
            connect.assert_not_called()

    def test_half_open_probe_may_dial_within_connect_cooldown(self) -> None:
        """The half-open probe is not blocked by the post-failure cooldown."""
        now = time.monotonic()
        with self.store._breaker_lock:
            self.store._breaker_open = True
            self.store._breaker_open_until = now - 1.0
            self.store._last_connect_fail_at = now
        with mock.patch(
            "psycopg.connect", return_value=_Conn("live")
        ) as connect:
            with self.store._conn():
                pass
        connect.assert_called()

    def test_dial_in_flight_retry_after_is_short(self) -> None:
        """Dial-in-flight responses use a 1–2 s Retry-After, not breaker cooldown."""
        from live_presence import (
            presence_dial_in_flight_retry_after_seconds,
            presence_unavailable_retry_after_seconds,
        )

        for _ in range(20):
            value = presence_dial_in_flight_retry_after_seconds()
            self.assertIn(value, (1, 2))
        short = presence_unavailable_retry_after_seconds(
            LivePresenceDialInFlight("dial in flight")
        )
        self.assertIn(short, (1, 2))
        with mock.patch(
            "live_presence.presence_retry_after_seconds", return_value=20
        ):
            from live_presence import presence_unavailable_retry_after_seconds as retry

            long = retry(LivePresenceCircuitOpen("circuit open"))
        self.assertEqual(long, 20)


    def test_stale_probe_lease_does_not_wedge_circuit(self) -> None:
        """An expired half-open probe must not block recovery forever."""
        with self.store._breaker_lock:
            self.store._breaker_open = False
            self.store._probe_in_flight = True
            self.store._probe_owner = threading.get_ident() + 999
            self.store._probe_lease_until = time.monotonic() - 0.1
        self.assertFalse(connect_breaker_is_open(self.store))

    def test_recovery_bursts_after_outage_complete_under_timeout(self) -> None:
        """After outage and recovery, concurrent bursts always return promptly."""
        fail_phase = {"down": True}
        wall_cap = presence_connect_timeout_seconds() + _POOL_WAIT_SECONDS + 1.0

        def flapping_connect(*_a: Any, **_k: Any) -> _Conn:
            if fail_phase["down"]:
                raise psycopg.OperationalError("down")
            return _Conn("live")

        for cycle in range(3):
            with self.store._idle_lock:
                self.store._idle.clear()
            reset_connect_breaker_for_tests(self.store)
            fail_phase["down"] = True
            with mock.patch("psycopg.connect", side_effect=flapping_connect):
                for attempt in range(2):
                    try:
                        with self.store._conn():
                            pass
                    except (
                        LivePresenceDialInFlight,
                        LivePresenceCircuitOpen,
                        LivePresenceUnavailable,
                    ):
                        pass
                    if attempt == 0:
                        time.sleep(presence_connect_timeout_seconds() + 0.05)
            fail_phase["down"] = False
            reset_connect_breaker_for_tests(self.store)
            latencies: list[float] = []
            gate = threading.Barrier(8)

            def worker() -> None:
                gate.wait()
                start = time.monotonic()
                with self.store._conn() as conn:
                    conn.execute("SELECT 1")
                latencies.append(time.monotonic() - start)

            with mock.patch("psycopg.connect", side_effect=flapping_connect):
                threads = [threading.Thread(target=worker) for _ in range(8)]
                for thread in threads:
                    thread.start()
                for thread in threads:
                    thread.join(timeout=wall_cap + 2)
            self.assertEqual(len(latencies), 8, f"cycle {cycle} hung")
            self.assertLess(max(latencies), wall_cap, latencies)

    def test_connect_timeout_minimum_two(self) -> None:
        """``LIVE_PG_CONNECT_TIMEOUT`` defaults to 2; values below 2 floor at 2."""
        os.environ.pop("LIVE_PG_CONNECT_TIMEOUT", None)
        self.assertEqual(presence_connect_timeout_seconds(), 2)
        os.environ["LIVE_PG_CONNECT_TIMEOUT"] = "1"
        self.assertEqual(presence_connect_timeout_seconds(), 2)
        with mock.patch("psycopg.connect") as connect:
            connect.return_value = _Conn("live")
            self.store._dial_postgres()
        self.assertEqual(connect.call_args.kwargs["connect_timeout"], 2)

    def test_healthy_empty_pool_concurrent_dials(self) -> None:
        """Cold pool with live Postgres may dial concurrently."""
        self.store._pool_size = 8
        self.store._sem = threading.BoundedSemaphore(8)
        with self.store._idle_lock:
            self.store._idle.clear()
        calls = {"n": 0}
        dial_sync = threading.Barrier(6)

        def live_connect(*_a: Any, **_k: Any) -> _Conn:
            calls["n"] += 1
            dial_sync.wait(timeout=5)
            return _Conn(f"c{calls['n']}")

        circuits: list[LivePresenceCircuitOpen] = []
        ok: list[int] = []
        gate = threading.Barrier(6)

        def worker() -> None:
            gate.wait()
            try:
                with self.store._conn() as conn:
                    conn.execute("SELECT 1")
                ok.append(1)
            except LivePresenceCircuitOpen as exc:
                circuits.append(exc)

        with mock.patch("psycopg.connect", live_connect):
            threads = [threading.Thread(target=worker) for _ in range(6)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=10)
        self.assertEqual(circuits, [])
        self.assertEqual(len(ok), 6)
        self.assertEqual(calls["n"], 6)

    def test_single_flight_dial_while_one_connect_in_flight(self) -> None:
        """Only one thread dials; peers fail fast like the breaker-open path."""
        self.store._pool_size = 8
        self.store._sem = threading.BoundedSemaphore(8)
        with self.store._breaker_lock:
            self.store._consecutive_connect_fails = 1
            self.store._recent_connect_fail_at.append(time.monotonic())
        hold = threading.Event()
        release = threading.Event()
        calls = {"n": 0}

        def slow_connect(*_a: Any, **_k: Any) -> _Conn:
            calls["n"] += 1
            hold.set()
            release.wait(timeout=5)
            raise psycopg.OperationalError("down")

        fast: list[float] = []
        gate = threading.Barrier(6)

        def worker() -> None:
            gate.wait()
            start = time.monotonic()
            try:
                with self.store._conn():
                    pass
            except (LivePresenceDialInFlight, LivePresenceCircuitOpen, LivePresenceUnavailable):
                fast.append(time.monotonic() - start)

        with mock.patch("psycopg.connect", slow_connect):
            threads = [threading.Thread(target=worker) for _ in range(6)]
            for thread in threads:
                thread.start()
            if not hold.wait(timeout=2):
                raise AssertionError("dial never started")
            self.assertEqual(calls["n"], 1)
            release.set()
            for thread in threads:
                thread.join(timeout=10)
        self.assertGreaterEqual(len(fast), 5)
        self.assertLess(max(fast), 0.5, f"slow peers waited: {fast}")


    def test_dial_in_flight_does_not_flip_health_label_or_circuit_log(self) -> None:
        """Single-flight losers must not look like a Postgres outage."""
        with self.store._idle_lock:
            self.store._idle.clear()
        self.store._pool_size = 8
        self.store._sem = threading.BoundedSemaphore(8)
        with self.store._breaker_lock:
            self.store._consecutive_connect_fails = 1
            self.store._recent_connect_fail_at.append(time.monotonic())
        self.store._ping_ok = True
        self.store._ping_at = time.monotonic()
        self.assertEqual(self.store.cached_label(), "postgres")
        dialing = threading.Event()
        release = threading.Event()
        held: dict[str, Any] = {"loser": None}

        def slow_connect(*_a: Any, **_k: Any) -> _Conn:
            dialing.set()
            release.wait(timeout=5)
            return _Conn("live")

        def winner() -> None:
            with self.store._conn() as conn:
                conn.execute("SELECT 1")

        def loser() -> None:
            try:
                with self.store._conn():
                    pass
            except LivePresenceDialInFlight as exc:
                held["loser"] = exc

        with mock.patch("psycopg.connect", slow_connect):
            t_winner = threading.Thread(target=winner)
            t_winner.start()
            self.assertTrue(dialing.wait(timeout=2))
            t_loser = threading.Thread(target=loser)
            t_loser.start()
            t_loser.join(timeout=2)
            release.set()
            t_winner.join(timeout=5)
        self.assertIsInstance(held["loser"], LivePresenceDialInFlight)
        self.assertEqual(self.store.cached_label(), "postgres")
        with mock.patch("live_presence.note_presence_blip") as blip:
            with mock.patch("app.jsonify") as jsonify:
                response = mock.Mock()
                response.headers = {}
                jsonify.return_value = response
                from app import live_presence_board_retry

                live_presence_board_retry(
                    LivePresenceDialInFlight("dial in flight")
                )
            blip.assert_not_called()

    def test_trips_after_two_failures_within_ten_seconds(self) -> None:
        """Two dial failures inside the window open the circuit."""
        with mock.patch(
            "psycopg.connect",
            side_effect=psycopg.OperationalError("down"),
        ):
            for attempt in range(2):
                with self.assertRaises(LivePresenceUnavailable):
                    with self.store._conn():
                        pass
                if attempt == 0:
                    time.sleep(presence_connect_timeout_seconds() + 0.05)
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
            for attempt in range(3):
                with self.assertRaises(
                    (LivePresenceUnavailable, LivePresenceCircuitOpen)
                ):
                    with self.store._conn():
                        pass
                if attempt < 2:
                    time.sleep(presence_connect_timeout_seconds() + 0.05)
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
        self.store._pool_size = 3
        self.store._sem = threading.BoundedSemaphore(3)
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
        calls["n"] = 0
        results: list[bool] = []
        gate = threading.Barrier(3)

        def worker() -> None:
            gate.wait()
            try:
                with self.store._conn():
                    results.append(True)
            except (LivePresenceCircuitOpen, LivePresenceDialInFlight):
                results.append(False)

        with mock.patch("psycopg.connect", fake_connect):
            threads = [threading.Thread(target=worker) for _ in range(3)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=5)
        self.assertEqual(calls["n"], 1)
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


class EndLiveClassSessionOrderTests(unittest.TestCase):
    """Sqlite End always runs; Postgres mark is overlay only."""

    def setUp(self) -> None:
        """One joined student on sqlite."""
        import tempfile
        from pathlib import Path

        from app import create_app

        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.app = create_app(
            db_path=root / "lloves.sqlite",
            data_dir=root,
            testing=True,
            live_database_url="",
        )
        self.school = self.app.config["SCHOOL_DB"]
        self.school.activate_from_semester_json()
        teacher = self.school.register_staff("teacher@gmail.com")
        offering = self.school.assign_course(
            teacher_user_id=int(teacher["id"]), ontario_code="MCF3M"
        )
        created = self.school.game.create_class(
            year="2026/27",
            semester="Semester 1",
            course_code="MCF3M",
            days_preset="M/W/F",
            time_label="2:00pm",
            codenames=["Maple"],
            offering_id=int(offering["id"]),
            teacher_user_id=int(teacher["id"]),
        )
        self.class_id = int(created["id"])
        live = self.school.start_live_class_session(
            self.class_id, int(teacher["id"])
        )
        self.session_id = int(live["id"])
        client = self.app.test_client()
        joined = client.post(
            "/auth/student-code",
            data={"code": live["session_code"], "name": "Maple"},
            follow_redirects=False,
        )
        self.assertEqual(joined.status_code, 302, joined.get_data(as_text=True)[:200])
        with self.school._lock:
            self.school.conn.execute(
                "UPDATE live_class_sessions SET is_test = 1 WHERE id = ?",
                (self.session_id,),
            )
            self.school.conn.commit()

    def tearDown(self) -> None:
        """Close sqlite."""
        tmp = getattr(self, "tmp", None)
        school = getattr(self, "school", None)
        if school is not None:
            school.close()
        if tmp is not None:
            tmp.cleanup()

    def _ended_sqlite_state(self) -> tuple[int, int]:
        """Return catch-up link count and open attendee count."""
        with self.school._lock:
            links = self.school.conn.execute(
                "SELECT id FROM catchup_links WHERE class_id = ?",
                (self.class_id,),
            ).fetchall()
            open_rows = self.school.conn.execute(
                """
                SELECT id FROM live_session_attendees
                WHERE live_session_id = ? AND left_at IS NULL
                """,
                (self.session_id,),
            ).fetchall()
        return len(links), len(open_rows)

    def test_end_without_presence_overlay(self) -> None:
        """Sqlite End with no Postgres store still creates catch-up."""
        self.school.presence = None
        ended = self.school.end_live_class_session(
            self.session_id, record_participation=True
        )
        self.assertEqual(ended["status"], "ended")
        links, open_attendees = self._ended_sqlite_state()
        self.assertEqual(links, 1)
        self.assertEqual(open_attendees, 0)

    def test_end_sqlite_before_presence_mark(self) -> None:
        """With Postgres attached, sqlite ends before ``mark_session_ended``."""
        sqlite_status: list[str] = []

        presence = mock.Mock()

        def mark_ended(session_id: int, ended_at: str) -> None:
            row = self.school.get_live_session(int(session_id))
            sqlite_status.append(str(row.get("status")))

        presence.mark_session_ended.side_effect = mark_ended
        self.school.presence = presence
        ended = self.school.end_live_class_session(
            self.session_id, record_participation=True
        )
        self.assertEqual(ended["status"], "ended")
        self.assertEqual(sqlite_status, ["ended"])
        links, open_attendees = self._ended_sqlite_state()
        self.assertEqual(links, 1)
        self.assertEqual(open_attendees, 0)
        presence.mark_session_ended.assert_called_once()

    def test_end_sqlite_commits_when_presence_mark_fails(self) -> None:
        """A PG outage after sqlite End still leaves sqlite ended for retry."""
        presence = mock.Mock()
        presence.mark_session_ended.side_effect = LivePresenceCircuitOpen("circuit open")
        self.school.presence = presence
        with self.assertRaises(LivePresenceCircuitOpen):
            self.school.end_live_class_session(
                self.session_id, record_participation=True
            )
        row = self.school.get_live_session(self.session_id)
        self.assertEqual(row["status"], "ended")
        links, open_attendees = self._ended_sqlite_state()
        self.assertEqual(links, 1)
        self.assertEqual(open_attendees, 0)


class BoardWriteForceOpenTests(unittest.TestCase):
    """Board ink POST routes return 503 retry when the breaker is forced open."""

    def setUp(self) -> None:
        """Joined student, staff, and postgres presence with FORCE_OPEN."""
        import tempfile
        from pathlib import Path

        from app import create_app
        from board_ops import PostgresBoardOps
        from engagement_events import PostgresEngagementEvents

        self._env = mock.patch.dict(
            os.environ,
            {
                "LIVE_PG_BREAKER_ENABLED": "1",
                "ALLOW_DEV_VERIFICATION_CODE": "1",
            },
            clear=False,
        )
        self._env.start()
        self._forget = mock.patch.object(
            PostgresBoardOps, "forget_closed_runs", lambda self: None
        )
        self._forget.start()
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.app = create_app(
            db_path=root / "lloves.sqlite",
            data_dir=root,
            testing=True,
            live_database_url="",
        )
        self.app.config["PROPAGATE_EXCEPTIONS"] = False
        self.school = self.app.config["SCHOOL_DB"]
        self.school.presence = _store(pool_size=4)
        import school_db as school_db_mod

        with (
            mock.patch.object(PostgresBoardOps, "ensure_schema", lambda self: None),
            mock.patch.object(PostgresEngagementEvents, "ensure_schema", lambda self: None),
            mock.patch.object(
                school_db_mod.SchoolDB, "_migrate_mck272_whiteboard", lambda self: None
            ),
        ):
            self.school._install_postgres_board_ops(self.school.presence)
        self.staff = self.app.test_client()
        self.school.activate_from_semester_json()
        teacher = self.school.register_staff("teacher@gmail.com")
        offering = self.school.assign_course(
            teacher_user_id=int(teacher["id"]), ontario_code="MCF3M"
        )
        self.staff.get("/auth/google?portal=staff")
        self.staff.get("/auth/google/callback?email=teacher@gmail.com&name=T")
        self.staff.post(
            "/verify-email",
            data={
                "code": self.school.get_user_by_email("teacher@gmail.com")[
                    "verification_code"
                ]
            },
        )
        created = self.school.game.create_class(
            year="2026/27",
            semester="Semester 1",
            course_code="MCF3M",
            days_preset="M/W/F",
            time_label="2:00pm",
            codenames=["Maple"],
            offering_id=int(offering["id"]),
            teacher_user_id=int(teacher["id"]),
        )
        self.class_id = int(created["id"])
        live = self.school.start_live_class_session(
            self.class_id, int(teacher["id"])
        )
        self.session_id = int(live["id"])
        self.run_key = str(live.get("run_key") or "")
        self.student = self.app.test_client()
        joined = self.student.post(
            "/auth/student-code",
            data={"code": live["session_code"], "name": "Maple"},
            follow_redirects=False,
        )
        self.assertEqual(joined.status_code, 302, joined.get_data(as_text=True)[:200])
        os.environ["LIVE_PG_FORCE_OPEN"] = "1"

    def tearDown(self) -> None:
        """Close clients and env patches."""
        self._forget.stop()
        os.environ.pop("LIVE_PG_FORCE_OPEN", None)
        self._env.stop()
        school = getattr(self, "school", None)
        if school is not None:
            school.close()
        tmp = getattr(self, "tmp", None)
        if tmp is not None:
            tmp.cleanup()

    def _assert_board_retry(self, rv: Any) -> None:
        """One board write response is JSON 503 with retry."""
        body_text = rv.get_data(as_text=True)
        self.assertEqual(rv.status_code, 503, body_text[:400])
        self.assertIn("application/json", rv.content_type)
        self.assertNotIn("Internal Server Error", body_text)
        self.assertTrue(rv.get_json().get("retry"))
        self.assertIn("Retry-After", rv.headers)

    def test_student_board_ops_force_open(self) -> None:
        """Student canvas ops shed as 503 while the breaker is forced open."""
        rv = self.student.post(
            "/api/student/board/mine/ops",
            json={"ops": [], "run_key": self.run_key},
        )
        self._assert_board_retry(rv)

    def test_staff_teacher_board_ops_force_open(self) -> None:
        """Teacher board ops shed as 503 while the breaker is forced open."""
        rv = self.staff.post(
            f"/api/live-sessions/{self.session_id}/board/teacher/ops",
            json={"ops": [], "run_key": self.run_key},
        )
        self._assert_board_retry(rv)

    def test_session_student_board_ops_force_open(self) -> None:
        """Student session-scoped board ops shed as 503."""
        with self.school._lock:
            row = self.school.conn.execute(
                """
                SELECT student_id FROM live_session_attendees
                WHERE live_session_id = ? AND student_id IS NOT NULL
                LIMIT 1
                """,
                (self.session_id,),
            ).fetchone()
        self.assertIsNotNone(row)
        access = self.school.student_board_access(
            self.session_id, int(row["student_id"])
        )
        key = access["collab_key"]
        rv = self.student.post(
            f"/api/live-sessions/{self.session_id}/board/{key}/ops",
            json={"ops": [], "run_key": self.run_key},
        )
        self._assert_board_retry(rv)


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