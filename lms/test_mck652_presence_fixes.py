#!/usr/bin/env python3
"""MCK-652: diagnostics, warm pool, fast skip, lock decoupling, and locked team lookup."""

from __future__ import annotations

import contextlib
import json
import logging
import os
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Iterator
from unittest.mock import patch

LMS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(LMS_DIR))

os.environ.setdefault("ALLOW_DEV_VERIFICATION_CODE", "1")
os.environ.pop("GOOGLE_CLIENT_ID", None)

import presence_diag
import sentry_wire
from app import create_app
from board_ops import PostgresBoardOps
from live_presence import LivePresenceStore, LivePresenceUnavailable
from question_board import submit_live_board


class _StubConn:
    def __init__(self, name: str = "c") -> None:
        self.name = name
        self.closed = False
        self.queries: list[str] = []

    def execute(self, sql: str, params: Any = None, **_kw: Any) -> Any:
        self.queries.append(sql)
        return SimpleNamespace(fetchone=lambda: {"ok": 1}, fetchall=lambda: [])

    def close(self) -> None:
        self.closed = True


def _make_bare_store(connect_fn: Any, *, pool_size: int = 4) -> LivePresenceStore:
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
    store._ping_at = time.monotonic()
    store._ping_ok = True
    store._closed = False
    store._breaker_lock = threading.Lock()
    store._breaker_open = False
    store._breaker_open_until = 0.0
    store._probe_in_flight = False
    store._probe_owner = None
    store._probe_lease_until = 0.0
    store._consecutive_connect_fails = 0
    store._recent_connect_fail_at = []
    store._last_connect_fail_at = 0.0
    store._dial_lock = threading.Lock()
    store._stop_event = threading.Event()
    store._warm_thread = None
    store._connect = lambda *_a, **_kw: connect_fn()  # type: ignore[method-assign]
    return store


class DiagnosticsTests(unittest.TestCase):
    """Always-on counters and Sentry WARNING log survival."""

    def test_counters_and_summary_survive_before_send_log(self) -> None:
        presence_diag.snapshot_and_reset()
        presence_diag.record_pool_wait(1.5, busy=False)
        presence_diag.record_pool_wait(2000.0, busy=True)
        presence_diag.record_dial(12.0, outcome="ok")
        presence_diag.record_dial(2001.0, outcome="timeout")
        presence_diag.record_dial(5.0, outcome="err")
        presence_diag.record_query(3.4)
        presence_diag.record_breaker_open()
        presence_diag.record_fast_skip()
        presence_diag.record_loop_lag(7.2)

        with self.assertLogs("presence_diag", level="WARNING") as logs:
            snap = presence_diag.emit_summary(only_if_active=True)
        self.assertIsNotNone(snap)
        assert snap is not None
        self.assertEqual(snap["wait_n"], 2)
        self.assertEqual(snap["pool_busy"], 1)
        self.assertEqual(snap["dial_n"], 3)
        self.assertEqual(snap["dial_ok"], 1)
        self.assertEqual(snap["dial_timeout"], 1)
        self.assertEqual(snap["dial_err"], 1)
        self.assertEqual(snap["query_n"], 1)
        self.assertEqual(snap["breaker_opens"], 1)
        self.assertEqual(snap["fast_skips"], 1)
        self.assertGreaterEqual(snap["lag_max_ms"], 7.0)
        line = logs.output[0]
        self.assertIn("live presence diag", line)
        self.assertIn("breaker_opens=1", line)

        # Verify before_send_log keeps this WARNING line (no drop).
        sentry_log = {
            "severity_text": "warn",
            "severity_number": 13,
            "body": line,
            "attributes": {"logger.name": "presence_diag"},
        }
        kept = sentry_wire.before_send_log(dict(sentry_log))
        self.assertIsNotNone(kept)
        assert kept is not None
        self.assertIn("live presence diag", kept["body"])


class WarmPoolTests(unittest.TestCase):
    """Fix 1: keep ~2 idle presence connections warm before 15s expiry."""

    def test_warm_keepalive_refreshes_aging_connections_and_tops_up(self) -> None:
        opened: list[_StubConn] = []

        def connect() -> _StubConn:
            c = _StubConn(f"c{len(opened)}")
            opened.append(c)
            return c

        store = _make_bare_store(connect, pool_size=4)
        aging = _StubConn("aging")
        store._idle.append((aging, time.monotonic() - 10.5))
        warmed = store.warm_keepalive_tick()
        self.assertEqual(warmed, 2)  # 1 refreshed + 1 topped up to _WARM_MIN_IDLE=2
        self.assertIn("SELECT 1", aging.queries)
        self.assertFalse(aging.closed)
        self.assertEqual(len(store._idle), 2)
        self.assertEqual(len(opened), 1)

    def test_warm_keepalive_skips_when_breaker_open(self) -> None:
        opened: list[str] = []
        store = _make_bare_store(lambda: opened.append("dial"), pool_size=4)
        store._breaker_open = True
        store._breaker_open_until = time.monotonic() + 30.0
        self.assertEqual(store.warm_keepalive_tick(), 0)
        self.assertEqual(opened, [])


class FastSkipAndStaleFallbackTests(unittest.TestCase):
    """Fix 2: fast skip on breaker open serves cached/sqlite presence, 0 500s."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.app = create_app(
            db_path=root / "lloves.sqlite",
            data_dir=root,
            testing=True,
            live_database_url="",
        )
        self.school = self.app.config["SCHOOL_DB"]
        self.staff = self.app.test_client()
        self.school.activate_from_semester_json()
        self.teacher = self.school.register_staff("teacher@gmail.com")
        self.offering = self.school.assign_course(
            teacher_user_id=int(self.teacher["id"]), ontario_code="MCF3M"
        )
        self.staff.get("/auth/google?portal=staff")
        self.staff.get("/auth/google/callback?email=teacher@gmail.com&name=T")
        self.staff.post(
            "/verify-email",
            data={"code": self.school.get_user_by_email("teacher@gmail.com")["verification_code"]},
        )
        created = self.school.game.create_class(
            year="2026/27",
            semester="Semester 1",
            course_code="MCF3M",
            days_preset="M/W/F",
            time_label="2:00pm",
            codenames=["Maple", "Birch"],
            offering_id=int(self.offering["id"]),
            teacher_user_id=int(self.teacher["id"]),
        )
        self.class_id = int(created["id"])
        live = self.school.start_live_class_session(self.class_id, int(self.teacher["id"]))
        self.session_id = int(live["id"])
        self.student = self.app.test_client()
        joined = self.student.post(
            "/auth/student-code",
            data={"code": live["session_code"], "name": "Maple"},
            follow_redirects=False,
        )
        self.assertEqual(joined.status_code, 302)
        self.student.post("/student/mood", data={"mood": "good"})
        self.student.post("/student/character", data={"character": "fox"})

    def tearDown(self) -> None:
        self.school.presence = None
        self.school.close()
        self.tmp.cleanup()

    def test_student_state_fast_skips_when_breaker_open_heartbeat_stays_503(self) -> None:
        calls = {"dial": 0}

        def slow_fail() -> Any:
            calls["dial"] += 1
            raise LivePresenceUnavailable("should not dial when breaker open")

        store = _make_bare_store(slow_fail)
        store._breaker_open = True
        store._breaker_open_until = time.monotonic() + 30.0
        self.school.presence = store

        # Seed cached overlay for attendee
        with self.school._lock:
            att = dict(self.school.conn.execute("SELECT * FROM live_session_attendees LIMIT 1").fetchone())
        cached_row = dict(att)
        cached_row["session_status"] = "active"
        self.school._cache_presence_row(cached_row)

        t0 = time.monotonic()
        rv = self.student.get("/api/student/state")
        elapsed = time.monotonic() - t0
        self.assertEqual(rv.status_code, 200)
        self.assertLess(elapsed, 0.5)
        body = rv.get_json()
        self.assertTrue(body.get("ok"))
        self.assertNotEqual(body.get("error"), "state unavailable")
        self.assertEqual(calls["dial"], 0)

        # Heartbeat write still returns 503 retry when breaker is open
        hb = self.student.post("/api/student/heartbeat")
        self.assertEqual(hb.status_code, 503)
        self.assertEqual(hb.get_json().get("retry"), True)


class NoSqliteLockAcrossPostgresTests(unittest.TestCase):
    """Fix 3: neither ink writes nor Submit hold SQLite BEGIN IMMEDIATE across Postgres."""

    def test_ink_write_does_not_hold_sqlite_write_or_school_lock_across_pg(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        db_path = Path(tmp.name) / "school.sqlite"
        conn1 = sqlite3.connect(db_path, timeout=0.2, isolation_level=None, check_same_thread=False)
        conn2 = sqlite3.connect(db_path, timeout=0.2, isolation_level=None, check_same_thread=False)
        self.addCleanup(conn1.close)
        self.addCleanup(conn2.close)
        conn1.execute("PRAGMA journal_mode=WAL")
        conn1.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, v TEXT)")

        pg_entered = threading.Event()
        pg_release = threading.Event()

        class _SlowPgConn:
            @contextlib.contextmanager
            def transaction(self) -> Iterator["_SlowPgConn"]:
                yield self

            def execute(self, sql: str, params: Any = ()) -> Any:
                _ = (sql, params)
                return None

        class _Pres:
            @contextlib.contextmanager
            def _conn(self) -> Iterator[Any]:
                yield SimpleNamespace(connection=_SlowPgConn())

        school_lock = threading.RLock()
        store = PostgresBoardOps(_Pres())
        store.write_lock = school_lock
        store.reserve_school = lambda: conn1.execute("BEGIN IMMEDIATE")
        store.release_school = lambda *, commit: conn1.execute("COMMIT" if commit else "ROLLBACK") if conn1.in_transaction else None

        errors: list[BaseException] = []

        def run_ink() -> None:
            try:
                def work(_exec: Any) -> str:
                    pg_entered.set()
                    pg_release.wait(timeout=5)
                    return "ok"
                store._transaction(work)
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)

        t = threading.Thread(target=run_ink)
        t.start()
        self.assertTrue(pg_entered.wait(timeout=3))
        # While Postgres transaction is in flight, both school_lock and SQLite BEGIN IMMEDIATE must be free!
        self.assertTrue(school_lock.acquire(timeout=0.2))
        school_lock.release()
        conn2.execute("BEGIN IMMEDIATE")
        conn2.execute("INSERT INTO t (v) VALUES (?)", ("concurrent",))
        conn2.execute("COMMIT")
        pg_release.set()
        t.join(timeout=5)
        self.assertEqual(errors, [])

    def test_submit_does_not_hold_sqlite_write_or_school_lock_across_pg_read(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        app = create_app(db_path=root / "lloves.sqlite", data_dir=root, testing=True, live_database_url="")
        school = app.config["SCHOOL_DB"]
        self.addCleanup(school.close)
        school.activate_from_semester_json()
        teacher = school.register_staff("t@gmail.com")
        offering = school.assign_course(teacher_user_id=int(teacher["id"]), ontario_code="MCF3M")
        created = school.game.create_class(
            year="2026/27", semester="Semester 1", course_code="MCF3M",
            days_preset="M/W/F", time_label="2:00pm", codenames=["Maple"],
            offering_id=int(offering["id"]), teacher_user_id=int(teacher["id"]),
        )
        class_id = int(created["id"])
        live = school.start_live_class_session(class_id, int(teacher["id"]))
        session_id = int(live["id"])
        staff = app.test_client()
        staff.get("/auth/google?portal=staff")
        staff.get("/auth/google/callback?email=t@gmail.com&name=T")
        staff.post("/verify-email", data={"code": school.get_user_by_email("t@gmail.com")["verification_code"]})
        staff.post(
            f"/api/live-sessions/{session_id}/teacher-state",
            json={"live_module": "M1", "live_slot": "C2", "stage": "round", "page_number": 1},
        )
        student_row = school.game.find_student_by_codename(class_id, "Maple")
        student_id = int(student_row["id"])
        school.join_live_class_session(session_id, student_id, codename="Maple")
        rv = staff.post(
            f"/api/staff/class/{class_id}/live-lessons/M1/C2/add-question",
            json={
                "type": "poll",
                "text": "Draw y=x",
                "page_number": 1,
                "stage": "round",
                "answer_with": "board",
                "save_to_bank": False,
                "live_response_mode": "individual",
            },
        )
        self.assertLess(rv.status_code, 400, rv.get_json())
        school.ensure_live_session_items(session_id)
        item = next(
            row for row in school.list_live_session_items(session_id)
            if str((row.get("item") or {}).get("text") or "") == "Draw y=x"
        )
        published = school.publish_live_session_item(session_id, int(item["id"]), publish_mode="individual")
        prompt_id = int(published["prompt_id"])

        pg_read_entered = threading.Event()
        pg_read_release = threading.Event()
        call_count = {"n": 0}

        from test_question_board_mck468 import _stroke
        school.append_question_board_ops(
            session_id,
            prompt_id,
            student_id,
            _stroke("one"),
        )
        real_boards = school.boards

        class _FakePgBoards:
            def __init__(self) -> None:
                self._lock = threading.RLock()

            @contextlib.contextmanager
            def board_write_guard(self) -> Iterator[None]:
                with self._lock:
                    yield

            def load_keys(self, rk: str, keys: list[str]) -> list[dict[str, Any]]:
                call_count["n"] += 1
                rows = real_boards.load_keys(rk, keys)
                if call_count["n"] >= 1:
                    pg_read_entered.set()
                    pg_read_release.wait(timeout=5)
                return rows

        school.boards = _FakePgBoards()  # type: ignore[assignment]
        conn2 = sqlite3.connect(root / "lloves.sqlite", timeout=0.2, isolation_level=None, check_same_thread=False)
        self.addCleanup(conn2.close)
        errors: list[BaseException] = []

        def run_submit() -> None:
            try:
                submit_live_board(school, session_id, prompt_id, student_id, text="y = x")
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)

        t = threading.Thread(target=run_submit)
        t.start()
        self.assertTrue(pg_read_entered.wait(timeout=3))
        # While Submit is waiting on Postgres load_keys, school._lock AND SQLite write lock must be free!
        self.assertTrue(school._lock.acquire(timeout=0.2))
        school._lock.release()
        conn2.execute("BEGIN IMMEDIATE")
        conn2.execute("COMMIT")
        pg_read_release.set()
        t.join(timeout=5)
        self.assertEqual(errors, [])


class LockedTeamLookupConcurrencyTests(unittest.TestCase):
    """Fix 4: list_live_session_team_members holds self._lock across assignment_sort_orders."""

    def test_concurrent_writes_and_team_lookups_no_interface_error(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        app = create_app(db_path=root / "lloves.sqlite", data_dir=root, testing=True, live_database_url="")
        school = app.config["SCHOOL_DB"]
        self.addCleanup(school.close)
        school.activate_from_semester_json()
        teacher = school.register_staff("t2@gmail.com")
        offering = school.assign_course(teacher_user_id=int(teacher["id"]), ontario_code="MCF3M")
        created = school.game.create_class(
            year="2026/27", semester="Semester 1", course_code="MCF3M",
            days_preset="M/W/F", time_label="2:00pm", codenames=["Maple", "Birch", "Cedar", "Oak"],
            offering_id=int(offering["id"]), teacher_user_id=int(teacher["id"]),
        )
        class_id = int(created["id"])
        live = school.start_live_class_session(class_id, int(teacher["id"]))
        session_id = int(live["id"])
        school.game.begin_game(class_id)
        sids = []
        for name in ("Maple", "Birch", "Cedar", "Oak"):
            srow = school.game.find_student_by_codename(class_id, name)
            sid = int(srow["id"])
            sids.append(sid)
            school.join_live_class_session(session_id, sid, codename=name)
        school.setup_live_session_groups(
            session_id,
            n_teams=2,
            mode="manual",
            present_ids=sids,
            assignments=[
                {"student_id": sids[0], "team_index": 0},
                {"student_id": sids[1], "team_index": 0},
                {"student_id": sids[2], "team_index": 1},
                {"student_id": sids[3], "team_index": 1},
            ],
        )

        stop = threading.Event()
        errors: list[BaseException] = []
        empty_team_reads = 0

        def writer() -> None:
            i = 0
            while not stop.is_set():
                try:
                    with school._lock:
                        school.conn.execute("BEGIN IMMEDIATE")
                        school.conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table'").fetchall()
                        school.conn.execute("COMMIT")
                    i += 1
                except BaseException as exc:  # noqa: BLE001
                    errors.append(exc)
                    return

        def reader() -> None:
            nonlocal empty_team_reads
            for _ in range(150):
                try:
                    rows = school.list_live_session_team_members(session_id, None)
                    if not rows or any(r.get("team_sort_order") is None for r in rows):
                        empty_team_reads += 1
                except BaseException as exc:  # noqa: BLE001
                    errors.append(exc)
                    return

        w = threading.Thread(target=writer)
        readers = [threading.Thread(target=reader) for _ in range(4)]
        w.start()
        for r in readers:
            r.start()
        for r in readers:
            r.join(timeout=15)
        stop.set()
        w.join(timeout=5)
        self.assertEqual(errors, [])
        self.assertEqual(empty_team_reads, 0)


if __name__ == "__main__":
    unittest.main()
