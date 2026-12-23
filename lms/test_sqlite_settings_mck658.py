#!/usr/bin/env python3
"""MCK-658: school sqlite connections keep temp b-trees in memory and a larger cache;
shutdown optimize never blocks or raises."""

from __future__ import annotations

import os
import signal
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

LMS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(LMS_DIR))
os.environ.setdefault("ALLOW_DEV_VERIFICATION_CODE", "1")

import school_db  # noqa: E402
from app import create_app  # noqa: E402


class SqliteSettingsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        app = create_app(db_path=self.root / "t.sqlite", data_dir=self.root, testing=True, live_database_url="")
        self.conn = app.config["SCHOOL_DB"].conn

    def pragma(self, name: str):
        return self.conn.execute(f"PRAGMA {name}").fetchone()[0]

    def test_connection_settings(self) -> None:
        self.assertEqual(self.pragma("temp_store"), 2)
        self.assertEqual(self.pragma("cache_size"), -8000)
        self.assertEqual(self.pragma("journal_mode"), "wal")
        self.assertEqual(self.pragma("foreign_keys"), 1)

    def test_optimize_runs_and_restores_busy_timeout(self) -> None:
        before = self.pragma("busy_timeout")
        self.assertTrue(school_db.optimize_sqlite_on_shutdown(self.conn))
        self.assertEqual(self.pragma("busy_timeout"), before)

    def test_optimize_skips_an_open_transaction(self) -> None:
        self.conn.execute("BEGIN")
        try:
            self.assertFalse(school_db.optimize_sqlite_on_shutdown(self.conn))
            self.assertTrue(self.conn.in_transaction)
        finally:
            self.conn.execute("ROLLBACK")

    def test_optimize_gives_up_quickly_on_a_locked_database(self) -> None:
        other = sqlite3.connect(self.root / "t.sqlite", isolation_level=None)
        self.addCleanup(other.close)
        other.execute("BEGIN EXCLUSIVE")
        try:
            started = time.perf_counter()
            school_db.optimize_sqlite_on_shutdown(self.conn)
            self.assertLess(time.perf_counter() - started, 2.0)
        finally:
            other.execute("ROLLBACK")
        self.assertEqual(self.pragma("busy_timeout"), school_db.SQLITE_BUSY_TIMEOUT_MS)

    def test_optimize_on_a_closed_connection_does_not_raise(self) -> None:
        closed = sqlite3.connect(":memory:")
        closed.close()
        self.assertFalse(school_db.optimize_sqlite_on_shutdown(closed))


class ShutdownHookTests(unittest.TestCase):
    def test_sigterm_chains_then_optimizes(self) -> None:
        calls: list[str] = []
        school = mock.Mock()
        previous = signal.getsignal(signal.SIGTERM)
        self.addCleanup(signal.signal, signal.SIGTERM, previous)
        signal.signal(signal.SIGTERM, lambda s, f: calls.append("previous"))
        with mock.patch("serve_capacity.running_under_gunicorn", return_value=True):
            self.assertTrue(school_db.install_sqlite_optimize_on_shutdown(school))
        with mock.patch.object(school_db, "optimize_sqlite_on_shutdown", side_effect=lambda c: calls.append("optimize")):
            signal.getsignal(signal.SIGTERM)(signal.SIGTERM, None)
        self.assertEqual(calls, ["previous", "optimize"])

    def test_no_hook_outside_gunicorn(self) -> None:
        with mock.patch("serve_capacity.running_under_gunicorn", return_value=False):
            self.assertFalse(school_db.install_sqlite_optimize_on_shutdown(mock.Mock()))


if __name__ == "__main__":
    unittest.main()
