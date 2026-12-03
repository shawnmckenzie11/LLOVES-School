#!/usr/bin/env python3
"""The poll stamp's ``lloves_md5`` must not freeze a gthread worker.

``lloves_md5`` is a Python SQL function. Inside ``sqlite3_step`` it needs
the GIL while SQLite holds the connection mutex. On the shared
``SchoolDB.conn`` a second thread can hold the GIL and wait on that mutex,
and the whole worker freezes (the deploy 30-seat load smoke 599s).
"""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import unittest
from pathlib import Path

LMS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(LMS_DIR))
sys.path.insert(0, str(LMS_DIR.parent))

os.environ.pop("GOOGLE_CLIENT_ID", None)
os.environ.setdefault("ALLOW_DEV_VERIFICATION_CODE", "1")

import test_live_class_backend_state as _live_fixture  # noqa: E402

_HAMMER = r"""
import sqlite3, sys, threading, time
sys.path.insert(0, sys.argv[1])
from test_live_class_backend_state import LiveBackendStateTests

class Fixture(LiveBackendStateTests):
    def runTest(self):
        pass

fx = Fixture()
fx.setUp()
fx._begin_and_join(4)
school = fx.school
stop = time.monotonic() + float(sys.argv[2])

def stamp(i):
    while time.monotonic() < stop:
        school.live_student_poll_stamp(
            fx.session_id, fx.class_id, fx.student_ids[i % 4]
        )

def reader(_i):
    while time.monotonic() < stop:
        try:
            school.conn.execute(
                "SELECT id, class_id FROM live_class_sessions WHERE id = ?",
                (fx.session_id,),
            ).fetchall()
        except sqlite3.InterfaceError:
            pass

threads = [
    threading.Thread(target=stamp if i % 2 == 0 else reader, args=(i,), daemon=True)
    for i in range(8)
]
for t in threads:
    t.start()
for t in threads:
    t.join()
print("done", flush=True)
"""


class StampDigestConnectionTests(unittest.TestCase):
    """``lloves_md5`` statements run on a connection only this thread uses."""

    # The live-class fixture only; the base suite's tests are not rerun here.
    setUp = _live_fixture.LiveBackendStateTests.setUp
    tearDown = _live_fixture.LiveBackendStateTests.tearDown
    _begin_and_join = _live_fixture.LiveBackendStateTests._begin_and_join

    def test_poll_stamp_runs_no_python_function_on_shared_connection(self) -> None:
        self._begin_and_join(4)
        seen: list[str] = []
        self.school.conn.set_trace_callback(seen.append)
        try:
            scoped = self.school.live_student_poll_stamp(
                self.session_id, self.class_id, self.student_ids[0]
            )
            wide = self.school.live_student_poll_stamp(
                self.session_id, self.class_id, None
            )
        finally:
            self.school.conn.set_trace_callback(None)
        self.assertTrue(seen)
        self.assertFalse([sql for sql in seen if "lloves_md5" in sql])
        other: list[str] = []
        worker = threading.Thread(
            target=lambda: other.append(
                self.school.live_student_poll_stamp(
                    self.session_id, self.class_id, self.student_ids[0]
                )
            )
        )
        worker.start()
        worker.join()
        self.assertEqual(other, [scoped])
        self.assertTrue(wide)

    def test_stamp_beside_shared_reads_does_not_freeze_the_process(self) -> None:
        proc = subprocess.run(
            [sys.executable, "-c", _HAMMER, str(LMS_DIR), "3"],
            cwd=str(LMS_DIR),
            capture_output=True,
            text=True,
            timeout=None if os.environ.get("NO_HAMMER_TIMEOUT") else 90,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr[-2000:])
        self.assertIn("done", proc.stdout)


if __name__ == "__main__":
    unittest.main()
