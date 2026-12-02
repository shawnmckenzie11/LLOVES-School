"""Dead-session polls, poll budget, and the 1 GB gunicorn cap.

Alc hung with ~1000 ESTABLISHED sockets on one gunicorn worker (2 threads,
timeout 600) so ``/health`` returned zero bytes. Restarting that 1×2
command re-flooded. A later soft restart of 4×8 with timeout 120 wedged
``/health`` again because the listen socket accepted the poll backlog
before workers served. These tests lock the tip fix: 3 workers, 8 threads,
timeout 120, a bounded listen backlog, an 8s boot shed for ``/state``,
gone Meets return ended JSON without a traceback per field, and ``/health``
does not ping presence.
"""

from __future__ import annotations

import json
import logging
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

LMS_DIR = Path(__file__).resolve().parent
REPO_ROOT = LMS_DIR.parent
if str(LMS_DIR) not in sys.path:
    sys.path.insert(0, str(LMS_DIR))

os.environ.setdefault("ALLOW_DEV_VERIFICATION_CODE", "1")

import gunicorn_conf  # noqa: E402
import serve_capacity as cap  # noqa: E402
from app import create_app  # noqa: E402
from live_presence import LivePresenceStore  # noqa: E402
from school_db import live_state_field  # noqa: E402
from serve_capacity import (  # noqa: E402
    POLL_IN_FLIGHT,
    THREADS,
    WORKER_CONNECTIONS,
    WORKERS,
    PollBudgetExceeded,
    is_live_state_poll,
    poll_slot,
)


class ServeCapacityTests(unittest.TestCase):
    """The image stays 3 workers × 8 threads on the one 1 GB machine."""

    def test_three_workers_eight_threads_timeout_120(self) -> None:
        """The alc tourniquet: 3×8 on one machine, worker timeout 120."""
        self.assertEqual(WORKERS, 3)
        self.assertEqual(THREADS, 8)
        self.assertEqual(gunicorn_conf.workers, 3)
        self.assertEqual(gunicorn_conf.threads, 8)
        self.assertEqual(gunicorn_conf.worker_class, "gthread")
        self.assertLess(POLL_IN_FLIGHT, THREADS)
        self.assertEqual(gunicorn_conf.timeout, 120)
        self.assertEqual(cap.WORKER_TIMEOUT_SECONDS, 120)

    def test_keepalive_and_connections_are_bounded(self) -> None:
        """Dead clients cannot accumulate gunicorn's default 1000 sockets."""
        self.assertLessEqual(WORKER_CONNECTIONS, 64)
        self.assertEqual(gunicorn_conf.worker_connections, WORKER_CONNECTIONS)
        self.assertGreater(WORKER_CONNECTIONS, THREADS)
        self.assertEqual(gunicorn_conf.keepalive, 0)
        self.assertEqual(cap.KEEPALIVE_SECONDS, 0)
        self.assertEqual(gunicorn_conf.keepalive, cap.KEEPALIVE_SECONDS)
        self.assertIn("--keep-alive 0", cap.image_gunicorn_command())
        self.assertLessEqual(gunicorn_conf.backlog, 128)
        command = cap.image_gunicorn_command()
        self.assertIn("--workers 3", command)
        self.assertIn("--threads 8", command)
        self.assertIn("--timeout 120", command)
        # MCK-231: workers must not recycle mid-class.
        self.assertNotIn("--max-requests", command)
        self.assertGreaterEqual(cap.PRESENCE_POOL_SIZE, cap.THREADS)
        self.assertNotIn("--timeout 600", command)
        self.assertNotIn("--workers 1", command)
        dockerfile = (LMS_DIR / "Dockerfile").read_text(encoding="utf-8")
        fly = (REPO_ROOT / "fly.toml").read_text(encoding="utf-8")
        self.assertIn(command, fly)
        for token in command.split():
            self.assertIn(json.dumps(token), dockerfile)
        self.assertNotIn("max-requests", dockerfile)
        self.assertNotIn("max-requests", fly)
        self.assertNotIn('"--threads", "2"', dockerfile)
        self.assertNotIn('"--workers", "1"', dockerfile)
        self.assertNotIn('"--timeout", "600"', dockerfile)
        self.assertIn("--backlog 64", command)
        self.assertLessEqual(gunicorn_conf.backlog, 64)

    def test_boot_warmup_sheds_only_while_armed(self) -> None:
        """The boot window is off until gunicorn arms it, then it expires."""
        cap.clear_worker_warmup()
        self.assertFalse(cap.worker_warmup_active())
        self.assertFalse(cap.running_under_gunicorn())
        previous = os.environ.get("SERVER_SOFTWARE")
        os.environ["SERVER_SOFTWARE"] = "gunicorn/26.2.0"
        try:
            self.assertTrue(cap.running_under_gunicorn())
            cap.maybe_arm_worker_warmup(testing=True)
            self.assertFalse(cap.worker_warmup_active())
            cap.maybe_arm_worker_warmup(testing=False)
            self.assertTrue(cap.worker_warmup_active())
        finally:
            if previous is None:
                os.environ.pop("SERVER_SOFTWARE", None)
            else:
                os.environ["SERVER_SOFTWARE"] = previous
            cap.clear_worker_warmup()
        deadline = cap.arm_worker_warmup(now=time.monotonic() - 30)
        try:
            self.assertLess(deadline, time.monotonic())
            self.assertFalse(cap.worker_warmup_active())
        finally:
            cap.clear_worker_warmup()

    def test_poll_paths_and_budget_helpers(self) -> None:
        """Only the live ``/state`` polls close the socket."""
        self.assertTrue(is_live_state_poll("/api/student/state"))
        self.assertTrue(is_live_state_poll("/api/live-sessions/20/state"))
        self.assertFalse(is_live_state_poll("/health"))
        self.assertFalse(is_live_state_poll("/api/live-sessions/20/prompts"))
        self.assertFalse(cap.poll_budget_expired())
        cap._poll_budget.deadline = time.monotonic() - 1
        try:
            self.assertTrue(cap.poll_budget_expired())
            with self.assertRaises(PollBudgetExceeded):
                cap.ensure_poll_budget()
        finally:
            cap._poll_budget.deadline = None

    def test_poll_slot_sheds_when_full(self) -> None:
        """A full cap refuses another heavy poll without blocking."""
        held = 0
        try:
            for _ in range(POLL_IN_FLIGHT):
                self.assertTrue(cap._POLL_SLOTS.acquire(blocking=False))
                held += 1
            with poll_slot(enabled=True) as extra:
                self.assertFalse(extra)
            with poll_slot(enabled=False) as always:
                self.assertTrue(always)
        finally:
            for _ in range(held):
                cap._POLL_SLOTS.release()

    def test_field_reraises_gone_session_without_traceback(self) -> None:
        """``KeyError: live session`` aborts the field. It does not log a stack."""

        def boom() -> list[object]:
            """The builder the pre-v189 logs showed on canvas and groups."""
            raise KeyError("live session 20")

        with self.assertNoLogs("school_db", level="WARNING"):
            with self.assertRaises(KeyError) as caught:
                live_state_field(20, "groups", boom, [])
        self.assertIn("live session", str(caught.exception))

    def test_field_failure_logs_once_and_returns_default(self) -> None:
        """A real builder bug degrades that slice and does not stack per poll."""

        def boom() -> list[object]:
            """Non-session failure."""
            raise RuntimeError("cards exploded")

        with self.assertLogs("school_db", level="WARNING") as caught:
            first = live_state_field(91, "cards", boom, [])
            second = live_state_field(91, "cards", boom, [])
        self.assertEqual(first, [])
        self.assertEqual(second, [])
        self.assertEqual(len(caught.records), 1)
        self.assertFalse(any(record.exc_info for record in caught.records))

    def test_field_skips_builder_after_budget(self) -> None:
        """A spent poll budget does not start another slice."""
        called: list[int] = []

        def boom() -> int:
            """Must not run."""
            called.append(1)
            return 1

        cap._poll_budget.deadline = time.monotonic() - 1
        try:
            self.assertEqual(live_state_field(3, "groups", boom, []), [])
        finally:
            cap._poll_budget.deadline = None
        self.assertEqual(called, [])

    def test_cached_presence_label_does_not_need_a_ping(self) -> None:
        """Checkout notes flip the health label. No ``SELECT 1``."""
        store = LivePresenceStore.__new__(LivePresenceStore)
        store._ping_at = 0.0
        store._ping_ok = False
        store._breaker_lock = threading.Lock()
        store._breaker_open = False
        store._breaker_open_until = 0.0
        store._probe_in_flight = False
        store._probe_owner = None
        store._probe_lease_until = 0.0
        store._consecutive_connect_fails = 0
        store._recent_connect_fail_at = []
        store._last_connect_fail_at = 0.0
        self.assertEqual(store.cached_label(), "postgres")
        store._note_checkout(ok=False)
        self.assertEqual(store.cached_label(), "postgres-down")
        store._note_checkout(ok=True)
        self.assertEqual(store.cached_label(), "postgres")


class LivePollHardenTests(unittest.TestCase):
    """Staff and student ``/state`` when the Meet row disappears."""

    def setUp(self) -> None:
        """One teacher, one student, one active live session."""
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
            offering_id=int(self.offering["id"]),
            teacher_user_id=int(self.teacher["id"]),
        )
        self.class_id = int(created["id"])
        live = self.school.start_live_class_session(
            self.class_id, int(self.teacher["id"])
        )
        self.session_id = int(live["id"])
        self.student = self.app.test_client()
        joined = self.student.post(
            "/auth/student-code",
            data={"code": live["session_code"], "name": "Maple"},
            follow_redirects=False,
        )
        self.assertEqual(joined.status_code, 302, joined.get_data(as_text=True)[:300])
        self.student.post("/student/mood", data={"mood": "good"})
        self.student.post("/student/character", data={"character": "fox"})

    def tearDown(self) -> None:
        """Close sqlite and drop a leftover poll budget on this thread."""
        cap._poll_budget.deadline = None
        cap.clear_worker_warmup()
        school = getattr(self, "school", None)
        if school is not None:
            school.close()
        tmp = getattr(self, "tmp", None)
        if tmp is not None:
            tmp.cleanup()

    def test_warmup_sheds_state_and_still_serves_health(self) -> None:
        """A boot backlog poll is retry JSON. ``/health`` is not shed."""
        cap.arm_worker_warmup()
        try:
            state = self.staff.get(f"/api/live-sessions/{self.session_id}/state")
            self.assertEqual(state.status_code, 200)
            body = state.get_json()
            self.assertTrue(body["retry"])
            self.assertEqual(body["error"], "state unavailable")
            self.assertNotIn("attendees", body)
            self.assertEqual(state.headers.get("Connection"), "close")
            missing = self.staff.get("/api/live-sessions/99999/state")
            self.assertTrue(missing.get_json()["retry"])
            health = self.staff.get("/health")
            self.assertEqual(health.status_code, 200)
            self.assertTrue(health.get_json()["ok"])
            self.assertNotEqual(health.headers.get("Connection"), "close")
            other = self.staff.get("/api/live-sessions/99999/prompts")
            self.assertNotEqual(other.status_code, 200)
        finally:
            cap.clear_worker_warmup()
        built = self.staff.get(f"/api/live-sessions/{self.session_id}/state")
        self.assertEqual(built.status_code, 200)
        self.assertNotIn("retry", built.get_json())

    def test_health_does_not_ping_presence(self) -> None:
        """``/health`` reads the cached label and stays off the presence pool."""

        class _LabelOnly:
            """Presence stand-in whose ping must not run."""

            def ping(self) -> bool:
                """Fail the test if liveness queries Postgres."""
                raise AssertionError("health pinged presence")

            def cached_label(self) -> str:
                """Cached mode with no query."""
                return "postgres-down"

            def close(self) -> None:
                """Match the real store."""

        self.school.presence = _LabelOnly()
        try:
            health = self.staff.get("/health")
        finally:
            self.school.presence = None
        self.assertEqual(health.status_code, 200)
        body = health.get_json()
        self.assertEqual(body["school"], "LLOVES")
        self.assertEqual(body["live_presence"], "postgres-down")
        self.assertNotEqual(health.headers.get("Connection"), "close")

    def test_gone_session_state_is_ended_json(self) -> None:
        """A deleted Meet is HTTP 200 ended JSON for staff and the student."""
        with self.school._lock:
            self.school.conn.execute(
                "DELETE FROM live_class_sessions WHERE id = ?",
                (self.session_id,),
            )
        with self.assertNoLogs("school_db", level="ERROR"):
            staff = self.staff.get(
                f"/api/live-sessions/{self.session_id}/state?light=1"
            )
            student = self.student.get("/api/student/state")
        for rv in (staff, student):
            text = rv.get_data(as_text=True)
            self.assertEqual(rv.status_code, 200, text[:400])
            self.assertIn("application/json", rv.content_type)
            self.assertNotIn("Internal Server Error", text)
            self.assertNotIn("<html", text.lower())
            self.assertEqual(rv.headers.get("Connection"), "close")
            body = rv.get_json()
            self.assertEqual(body.get("phase") or body.get("status"), "ended")

    def test_field_keyerror_while_session_vanishes_is_ended_json(self) -> None:
        """canvas/group ``KeyError: live session`` does not 500 or traceback."""

        def vanish(_session_id: int) -> list[dict]:
            """Drop the row the way End Live can, then raise the old KeyError."""
            with self.school._lock:
                self.school.conn.execute(
                    "DELETE FROM live_class_sessions WHERE id = ?",
                    (self.session_id,),
                )
            raise KeyError(f"live session {self.session_id}")

        self.school.live_group_projection = vanish  # type: ignore[method-assign]
        with self.assertNoLogs("school_db", level="ERROR"):
            rv = self.staff.get(f"/api/live-sessions/{self.session_id}/state?light=1")
        text = rv.get_data(as_text=True)
        self.assertEqual(rv.status_code, 200, text[:500])
        self.assertNotIn("Internal Server Error", text)
        self.assertNotIn("Traceback", text)
        body = rv.get_json()
        self.assertEqual(body.get("phase"), "ended")
        self.assertEqual(rv.headers.get("Connection"), "close")

    def test_student_budget_returns_retry_json(self) -> None:
        """A spent student budget is retry JSON, not an HTML 500."""
        cap._poll_budget.deadline = time.monotonic() - 1
        try:
            with self.assertNoLogs("app", level="ERROR"):
                rv = self.student.get("/api/student/state")
        finally:
            cap._poll_budget.deadline = None
        text = rv.get_data(as_text=True)
        self.assertEqual(rv.status_code, 200, text[:400])
        self.assertNotIn("Internal Server Error", text)
        body = rv.get_json()
        self.assertEqual(body.get("error"), "state unavailable")
        self.assertTrue(body.get("retry"))
        self.assertEqual(rv.headers.get("Connection"), "close")

    def test_full_poll_cap_sheds_without_touching_health(self) -> None:
        """When every poll slot is taken, ``/state`` retries and ``/health`` answers."""
        self.app.config["TESTING"] = False
        held = 0
        try:
            for _ in range(POLL_IN_FLIGHT):
                self.assertTrue(cap._POLL_SLOTS.acquire(blocking=False))
                held += 1
            rv = self.staff.get(f"/api/live-sessions/{self.session_id}/state?light=1")
            text = rv.get_data(as_text=True)
            self.assertEqual(rv.status_code, 200, text[:400])
            self.assertTrue(rv.get_json().get("retry"))
            self.assertEqual(rv.headers.get("Connection"), "close")
            health = self.staff.get("/health")
            self.assertEqual(health.status_code, 200)
            self.assertEqual(health.get_json()["ok"], True)
            self.assertNotEqual(health.headers.get("Connection"), "close")
        finally:
            self.app.config["TESTING"] = True
            for _ in range(held):
                cap._POLL_SLOTS.release()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    unittest.main()


class RunOncePerBootTests(unittest.TestCase):
    """MCK-231: boot-time migration runs in one worker per machine boot."""

    def test_runs_once_per_master_pid_under_gunicorn(self) -> None:
        import tempfile as _tempfile
        from unittest import mock as _mock

        calls: list[int] = []
        with _tempfile.TemporaryDirectory() as tmp, _mock.patch.dict(
            os.environ, {"SERVER_SOFTWARE": "gunicorn/26.2.0"}
        ):
            with _mock.patch("os.getppid", return_value=4242):
                self.assertTrue(cap.run_once_per_boot("t", lambda: calls.append(1), lock_dir=tmp))
                self.assertFalse(cap.run_once_per_boot("t", lambda: calls.append(2), lock_dir=tmp))
            with _mock.patch("os.getppid", return_value=4343):
                self.assertTrue(cap.run_once_per_boot("t", lambda: calls.append(3), lock_dir=tmp))
        self.assertEqual(calls, [1, 3])

    def test_always_runs_outside_gunicorn(self) -> None:
        from unittest import mock as _mock

        calls: list[int] = []
        with _mock.patch.dict(os.environ, {"SERVER_SOFTWARE": ""}):
            cap.run_once_per_boot("t", lambda: calls.append(1))
            cap.run_once_per_boot("t", lambda: calls.append(1))
        self.assertEqual(calls, [1, 1])

    def test_warmup_is_short(self) -> None:
        self.assertLessEqual(cap.WORKER_WARMUP_SECONDS, 3.0)


class LiveMetadataCacheBoundTests(unittest.TestCase):
    """MCK-231: one cached revision per lesson deck, bounded overall."""

    def test_new_revision_replaces_old_and_cache_is_capped(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        app = create_app(
            db_path=Path(tmp.name) / "lloves.sqlite",
            data_dir=Path(tmp.name),
            testing=True,
            live_database_url="",
        )
        school = app.config["SCHOOL_DB"]
        self.addCleanup(school.close)
        school._live_metadata_cache.clear()
        for rev in range(5):
            school._store_live_metadata_cache(
                (1, "MCF3M", "M1", "C2", f"r{rev}", True), {"rev": rev}
            )
        self.assertEqual(
            list(school._live_metadata_cache),
            [(1, "MCF3M", "M1", "C2", "r4", True)],
        )
        for cid in range(school.LIVE_METADATA_CACHE_MAX + 10):
            school._store_live_metadata_cache(
                (cid + 10, "MCF3M", "M1", "C2", "r", True), {}
            )
        self.assertEqual(len(school._live_metadata_cache), school.LIVE_METADATA_CACHE_MAX)

    def test_artifact_slider_previews_are_bounded(self) -> None:
        import school_db as sdb

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        app = create_app(
            db_path=Path(tmp.name) / "lloves.sqlite",
            data_dir=Path(tmp.name),
            testing=True,
            live_database_url="",
        )
        school = app.config["SCHOOL_DB"]
        self.addCleanup(school.close)
        previous = sdb.ARTIFACT_SLIDER_PREVIEWS_MAX
        sdb.ARTIFACT_SLIDER_PREVIEWS_MAX = 50
        try:
            for sid in range(200):
                school.record_artifact_slider_preview(sid, 1, 1, {"a": 1})
        finally:
            sdb.ARTIFACT_SLIDER_PREVIEWS_MAX = previous
        self.assertEqual(len(school._artifact_slider_previews), 50)
        self.assertIn((199, 1, 1), school._artifact_slider_previews)
