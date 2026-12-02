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
        from board_ops import PostgresBoardOps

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

        from board_ops import PostgresBoardOps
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