#!/usr/bin/env python3
"""MCK-593: Postgres board writes must not hold the school lock during PG connect."""

from __future__ import annotations

import contextlib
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
LMS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(LMS_DIR))

os.environ.pop("GOOGLE_CLIENT_ID", None)


class _SlowPresence:
    """Fake presence store whose pool checkout sleeps before yielding."""

    def __init__(self, delay_s: float) -> None:
        self.delay_s = delay_s
        self.connect_started = threading.Event()
        self.connect_done = threading.Event()

    def delete_session_tree(self, session_id: int) -> int:
        """Quit wipes presence without a real database."""
        _ = session_id
        return 0

    def mark_session_ended(self, session_id: int, ended_at: str) -> None:
        """End paths may call this after sqlite has committed."""
        _ = (session_id, ended_at)

    def upsert_session(self, row: Any) -> None:
        """Start mirrors the session row without Postgres."""
        _ = row

    @contextlib.contextmanager
    def _conn(self) -> Iterator[Any]:
        """Sleep, then yield a minimal psycopg-shaped connection."""
        self.connect_started.set()
        time.sleep(self.delay_s)
        raw = _FakePgConn()
        yield SimpleNamespace(connection=raw)
        self.connect_done.set()


class _FakePgConn:
    """Enough of psycopg for ``PostgresBoardOps._transaction``."""

    @contextlib.contextmanager
    def transaction(self) -> Iterator[_FakePgConn]:
        """No-op transaction scope."""
        yield self

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> Any:
        """Ignore statements."""
        _ = (sql, params)
        return None


class PostgresSchoolLockDuringConnectTests(unittest.TestCase):
    """Board checkout runs before the school ``write_lock`` is taken."""

    def test_slow_pg_connect_does_not_hold_write_lock(self) -> None:
        """Another thread can take ``write_lock`` while PG connect is slow."""
        from board_ops import BoardSessionClosed, PostgresBoardOps

        school_lock = threading.Lock()
        presence = _SlowPresence(delay_s=2.0)
        store = PostgresBoardOps(presence)
        store.write_lock = school_lock
        store.reserve_school = lambda: None
        store.release_school = lambda *, commit: None

        release_work = threading.Event()
        errors: list[BaseException] = []

        def board_write() -> None:
            """Hold the PG transaction until the test releases it."""
            try:

                def work(_exec: Any) -> str:
                    release_work.wait(timeout=30)
                    return "ok"

                store._transaction(work)
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)

        writer = threading.Thread(target=board_write)
        writer.start()
        self.assertTrue(
            presence.connect_started.wait(timeout=5),
            "board write did not start PG checkout",
        )
        self.assertTrue(
            school_lock.acquire(timeout=0.25),
            "write_lock was still held during slow PG connect",
        )
        school_lock.release()
        release_work.set()
        writer.join(timeout=30)
        self.assertFalse(writer.is_alive())
        self.assertEqual(errors, [])


class PostgresBoardWriteConcurrencyTests(unittest.TestCase):
    """Two Postgres writers still allocate unique increasing sequences."""

    def test_concurrent_postgres_appends(self) -> None:
        """Parallel ``append_ops`` calls do not duplicate sequence numbers."""
        admin = (os.environ.get("LIVE_PRESENCE_TEST_URL") or "").strip()
        if not admin:
            self.skipTest("LIVE_PRESENCE_TEST_URL is not set")
        import uuid
        from urllib.parse import urlsplit, urlunsplit

        import psycopg

        from board_ops import BoardSessionClosed, PostgresBoardOps
        from live_presence import LivePresenceStore

        db_name = f"lloves_mck593_{uuid.uuid4().hex[:8]}"
        with psycopg.connect(admin, autocommit=True) as conn:
            conn.execute(f'CREATE DATABASE "{db_name}"')
        parts = urlsplit(admin)
        dsn = urlunsplit((parts.scheme, parts.netloc, f"/{db_name}", parts.query, ""))

        def drop() -> None:
            with psycopg.connect(admin, autocommit=True) as conn:
                conn.execute(f'DROP DATABASE IF EXISTS "{db_name}" WITH (FORCE)')

        self.addCleanup(drop)
        presence = LivePresenceStore(dsn, pool_size=4)
        store = PostgresBoardOps(presence)
        store.ensure_schema()

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "school.sqlite"
        school_conn = sqlite3.connect(
            path, timeout=30, isolation_level=None, check_same_thread=False
        )
        school_conn.row_factory = sqlite3.Row
        reserved = threading.Lock()

        def reserve() -> None:
            with reserved:
                school_conn.execute("BEGIN IMMEDIATE")

        def release(*, commit: bool) -> None:
            with reserved:
                if school_conn.in_transaction:
                    school_conn.execute("COMMIT" if commit else "ROLLBACK")

        store.write_lock = threading.Lock()
        store.reserve_school = reserve
        store.release_school = release

        workers = 2
        per_worker = 20
        barrier = threading.Barrier(workers)
        seqs: list[int] = []
        seq_lock = threading.Lock()
        errors: list[BaseException] = []

        def worker(index: int) -> None:
            try:
                barrier.wait(timeout=10)
                for turn in range(per_worker):
                    result = store.append_ops(
                        593,
                        "team:1",
                        owner=f"w{index}",
                        client_batch_id=f"w{index}-{turn}",
                        ops=[
                            {
                                "type": "stroke_add",
                                "id": f"w{index}-{turn}",
                                "points": [[0.1, 0.2]],
                                "x": 0.1,
                                "y": 0.2,
                            }
                        ],
                    )
                    with seq_lock:
                        seqs.append(int(result["board_seq"]))
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(workers)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=60)
        presence.close()
        school_conn.close()
        self.assertFalse(any(t.is_alive() for t in threads))
        self.assertEqual(errors, [])
        expected = workers * per_worker
        self.assertEqual(sorted(seqs), list(range(1, expected + 1)))


class QuitInkRaceTests(unittest.TestCase):
    """Quit purges Postgres boards without holding the school lock on pool checkout."""

    def test_quit_purge_leaves_school_lock_free_during_slow_pg_connect(self) -> None:
        """``finish_live_class`` Quit does not block ``school._lock`` on pool wait."""
        import tempfile
        from pathlib import Path
        from unittest import mock

        from app import create_app
        from board_ops import BoardSessionClosed, PostgresBoardOps
        from engagement_events import PostgresEngagementEvents

        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        path = Path(root.name)
        app = create_app(
            db_path=path / "lloves.sqlite",
            data_dir=path,
            testing=True,
            live_database_url="",
        )
        school = app.config["SCHOOL_DB"]
        school.presence = _SlowPresence(delay_s=2.0)
        import school_db as school_db_mod

        with (
            mock.patch.object(PostgresBoardOps, "ensure_schema", lambda self: None),
            mock.patch.object(PostgresEngagementEvents, "ensure_schema", lambda self: None),
            mock.patch.object(
                school_db_mod.SchoolDB, "_migrate_mck272_whiteboard", lambda self: None
            ),
        ):
            school._install_postgres_board_ops(school.presence)
        school.activate_from_semester_json()
        teacher = school.register_staff("teacher@gmail.com")
        offering = school.assign_course(
            teacher_user_id=int(teacher["id"]), ontario_code="MCF3M"
        )
        created = school.game.create_class(
            year="2026/27",
            semester="Semester 1",
            course_code="MCF3M",
            days_preset="M/W/F",
            time_label="2:00pm",
            codenames=["Maple"],
            offering_id=int(offering["id"]),
            teacher_user_id=int(teacher["id"]),
        )
        class_id = int(created["id"])
        live = school.start_live_class_session(class_id, int(teacher["id"]))
        session_id = int(live["id"])
        _ = session_id
        errors: list[BaseException] = []
        started = threading.Event()

        def quit_live() -> None:
            try:
                started.set()
                school.finish_live_class(class_id, persist=False, celebrate=False)
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)

        quitter = threading.Thread(target=quit_live)
        quitter.start()
        self.assertTrue(started.wait(timeout=5))
        self.assertTrue(
            school.presence.connect_started.wait(timeout=5),
            "quit did not start a postgres checkout",
        )
        t0 = time.monotonic()
        self.assertTrue(
            school._lock.acquire(timeout=0.5),
            "school._lock was held during slow postgres checkout on quit",
        )
        school._lock.release()
        elapsed = time.monotonic() - t0
        self.assertLess(elapsed, 1.0, "school lock wait looked like a pool stall")
        quitter.join(timeout=60)
        self.assertFalse(quitter.is_alive())
        self.assertEqual(errors, [])

    def test_quit_racing_ink_burst_leaves_no_resurrected_ops(self) -> None:
        """Concurrent ink and Quit still purge every row for that run."""
        admin = (os.environ.get("LIVE_PRESENCE_TEST_URL") or "").strip()
        if not admin:
            self.skipTest("LIVE_PRESENCE_TEST_URL is not set")
        import tempfile
        import uuid
        from pathlib import Path
        from urllib.parse import urlsplit, urlunsplit
        from unittest import mock

        import psycopg

        from app import create_app
        from live_presence import LivePresenceStore
        from board_ops import BoardSessionClosed, PostgresBoardOps
        from engagement_events import PostgresEngagementEvents

        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        path = Path(root.name)
        app = create_app(
            db_path=path / "lloves.sqlite",
            data_dir=path,
            testing=True,
            live_database_url="",
        )
        db_name = f"lloves_mck593_quit_{uuid.uuid4().hex[:8]}"
        with psycopg.connect(admin, autocommit=True) as conn:
            conn.execute(f'CREATE DATABASE "{db_name}"')
        parts = urlsplit(admin)
        dsn = urlunsplit((parts.scheme, parts.netloc, f"/{db_name}", parts.query, ""))

        def drop_db() -> None:
            with psycopg.connect(admin, autocommit=True) as conn:
                conn.execute(f'DROP DATABASE IF EXISTS "{db_name}" WITH (FORCE)')

        self.addCleanup(drop_db)
        school = app.config["SCHOOL_DB"]
        school.presence = LivePresenceStore(dsn, pool_size=4)
        import school_db as school_db_mod

        with (
            mock.patch.object(
                school_db_mod.SchoolDB, "_migrate_mck272_whiteboard", lambda self: None
            ),
        ):
            school._install_postgres_board_ops(school.presence)
        school.activate_from_semester_json()
        teacher = school.register_staff("teacher@gmail.com")
        offering = school.assign_course(
            teacher_user_id=int(teacher["id"]), ontario_code="MCF3M"
        )
        created = school.game.create_class(
            year="2026/27",
            semester="Semester 1",
            course_code="MCF3M",
            days_preset="M/W/F",
            time_label="2:00pm",
            codenames=["Maple"],
            offering_id=int(offering["id"]),
            teacher_user_id=int(teacher["id"]),
        )
        class_id = int(created["id"])
        live = school.start_live_class_session(class_id, int(teacher["id"]))
        session_id = int(live["id"])
        run_key = school.live_board_run_key(session_id)
        stop = threading.Event()
        ink_errors: list[BaseException] = []
        rejected = 0

        def ink_burst() -> None:
            nonlocal rejected
            turn = 0
            while not stop.is_set():
                try:
                    school.boards.append_ops(
                        run_key,
                        "team:1",
                        owner="burst",
                        client_batch_id=f"burst-{turn}",
                        ops=[
                            {
                                "type": "stroke_add",
                                "id": f"b-{turn}",
                                "points": [[0.1, 0.2]],
                            }
                        ],
                    )
                    turn += 1
                except BoardSessionClosed:
                    rejected += 1
                    continue
                except BaseException as exc:  # noqa: BLE001
                    if not stop.is_set():
                        ink_errors.append(exc)
                    return

        writer = threading.Thread(target=ink_burst)
        writer.start()
        time.sleep(0.1)
        t0 = time.monotonic()
        school.finish_live_class(class_id, persist=False, celebrate=False)
        quit_elapsed = time.monotonic() - t0
        self.assertLess(quit_elapsed, 3.0, "quit appeared to stall on pool checkout")
        stop.set()
        writer.join(timeout=10)
        self.assertEqual(ink_errors, [])
        self.assertEqual(school.boards.count_generation_ops(run_key), 0)
        live2 = school.start_live_class_session(class_id, int(teacher["id"]))
        new_session_id = int(live2["id"])
        new_key = school.live_board_run_key(new_session_id)
        school.boards.append_ops(
            new_key,
            "team:1",
            owner="after",
            ops=[{"type": "stroke_add", "id": "after", "points": [[0.2, 0.2]]}],
        )
        rows = school.boards.load_keys(new_key, ["team:1"])
        ids = {str(row.get("stroke_id") or "") for row in rows}
        self.assertIn("after", ids)
        self.assertTrue(all(not sid.startswith("b-") for sid in ids if sid))
        school.presence.close()


class PresencePoolSizingTests(unittest.TestCase):
    """Production pool must cover every gunicorn thread in one worker."""

    def test_presence_pool_size_covers_gunicorn_threads(self) -> None:
        """``_pool_size`` is at least ``serve_capacity.THREADS`` for board ink."""
        from unittest.mock import patch

        import serve_capacity as cap
        from live_presence import LivePresenceStore

        with patch.object(LivePresenceStore, "ensure_schema", lambda self: None):
            store = LivePresenceStore("postgresql://unused")
        self.assertGreaterEqual(store._pool_size, cap.THREADS)


if __name__ == "__main__":
    unittest.main()