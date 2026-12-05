#!/usr/bin/env python3
"""MCK-620: cheaper teacher live tab and memoized student /state reads."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from collections import Counter
from pathlib import Path
from typing import Any

LMS_DIR = Path(__file__).resolve().parent
REPO_ROOT = LMS_DIR.parent
sys.path.insert(0, str(LMS_DIR))
sys.path.insert(0, str(REPO_ROOT))

os.environ.setdefault("ALLOW_DEV_VERIFICATION_CODE", "1")

from app import create_app  # noqa: E402
from live_class_packs import (  # noqa: E402
    clear_live_class_registry_cache,
    live_class_registry,
)
from student_live_build_cache import (  # noqa: E402
    begin_student_live_build,
    clear_live_session_row_memo,
    end_student_live_build,
    clear_student_shared_cache,
    get_memoized_live_session_row,
    shared_cache_stats,
)


class Mck620LiveCpuTests(unittest.TestCase):
    """Registry cache, session-row memo, attendee reuse, and live-tab skips."""

    def setUp(self) -> None:
        """Open one live MCF3M class with a published group rank item."""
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
        self.staff = self.app.test_client()
        self.teacher = self.school.register_staff("teacher@gmail.com")
        offering = self.school.assign_course(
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
        created = self.staff.post(
            "/api/staff/classes",
            json={
                "offering_id": int(offering["id"]),
                "days": "M/W/F",
                "time": "2:00pm",
                "codenames": ["Maple", "Cedar", "Pine", "Aspen"],
            },
        )
        self.class_id = int(created.get_json()["class"]["id"])
        live = self.school.start_live_class_session(
            self.class_id, int(self.teacher["id"])
        )
        self.session_id = int(live["id"])
        self.staff.post(
            f"/api/live-sessions/{self.session_id}/teacher-state",
            json={
                "live_module": "M1",
                "live_slot": "C2",
                "stage": "round",
                "page_id": "round_1",
                "class_set": True,
            },
        )
        self.school.game.begin_game(self.class_id)
        names = ["Maple", "Cedar", "Pine", "Aspen"]
        self.phones: dict[str, Any] = {}
        for name in names:
            client = self.app.test_client()
            rv = client.post(
                "/auth/student-code",
                data={"code": str(live["session_code"]), "name": name},
            )
            self.assertEqual(rv.status_code, 302)
            client.post("/student/mood", data={"mood": "good"})
            self.phones[name] = client
        clear_live_session_row_memo()

    def tearDown(self) -> None:
        """Close sqlite and drop the temp dir."""
        clear_live_session_row_memo()
        self.school.close()
        self.tmp.cleanup()

    def _sql_counts(self, fn) -> Counter:
        """Count sqlite statements while ``fn`` runs on the school connection."""
        counts: Counter = Counter()

        def tracer(sql: str) -> None:
            counts[" ".join(sql.split())] += 1

        conn = self.school.conn
        conn.set_trace_callback(tracer)
        try:
            fn()
        finally:
            conn.set_trace_callback(None)
        return counts

    def test_live_class_registry_is_cached(self) -> None:
        """A second registry read for the same course does not glob metadata."""
        clear_live_class_registry_cache()
        first = live_class_registry("MCF3M")
        calls = {"n": 0}
        orig = Path.glob

        def wrapped(self, pattern):  # noqa: ANN001
            if "C*.json" in str(pattern) or str(pattern) == "M*/C*.json":
                calls["n"] += 1
            return orig(self, pattern)

        Path.glob = wrapped  # type: ignore[method-assign]
        try:
            second = live_class_registry("MCF3M")
        finally:
            Path.glob = orig  # type: ignore[method-assign]
        self.assertEqual(first["modules"], second["modules"])
        self.assertEqual(first["slots_by_module"], second["slots_by_module"])
        self.assertEqual(calls["n"], 0)
        clear_live_class_registry_cache()
        Path.glob = wrapped  # type: ignore[method-assign]
        try:
            live_class_registry("MCF3M")
        finally:
            Path.glob = orig  # type: ignore[method-assign]
        self.assertGreater(calls["n"], 0)

    def test_get_live_session_reuses_one_parse_per_request(self) -> None:
        """One /state build queries live_class_sessions once, not per slice."""
        student = self.phones["Maple"]

        def once() -> None:
            student.get("/api/student/state")

        counts = self._sql_counts(once)
        session_selects = sum(
            n
            for sql, n in counts.items()
            if "FROM live_class_sessions WHERE id" in sql and "SELECT *" in sql
        )
        self.assertEqual(session_selects, 1)

    def test_attendees_are_listed_once_per_state_build(self) -> None:
        """assemble_student_live_payload loads the attendee list once."""
        student = self.phones["Maple"]

        def once() -> None:
            student.get("/api/student/state")

        counts = self._sql_counts(once)
        attendee_selects = sum(
            n
            for sql, n in counts.items()
            if "FROM live_session_attendees WHERE live_session_id" in sql
            and "student_id" not in sql
        )
        self.assertEqual(attendee_selects, 1)

    def test_session_write_invalidates_row_memo(self) -> None:
        """A teacher-state write is visible to the next get_live_session.

        The session-row memo is only armed inside a request (or a student
        build). This test primes that memo first, so a missing invalidation
        hook would keep serving the pre-write stage.
        """
        with self.app.test_request_context(f"/staff/class/{self.class_id}"):
            first = self.school.get_live_session(self.session_id)
            assert first is not None
            self.assertIsNotNone(get_memoized_live_session_row(self.session_id))
            self.assertNotEqual(
                (first.get("teacher_state") or {}).get("stage"), "play"
            )
            self.school.set_live_session_teacher_state(
                self.session_id, stage="play", page_id="play_1"
            )
            second = self.school.get_live_session(self.session_id)
            assert second is not None
            self.assertEqual((second.get("teacher_state") or {}).get("stage"), "play")

    def test_teacher_state_write_clears_the_student_build_teacher_memo(self) -> None:
        """_write_teacher_state drops the in-build teacher blob (MCK-599 memo).

        ``invalidate_student_live_shared_slices`` clears the session-row and
        attendee memos too, but only ``invalidate_teacher_state`` resets the
        teacher blob held by an open student build. Prime that blob, write,
        and read again: a stale blob would keep the old stage.
        """
        begin_student_live_build(self.session_id, self.class_id)
        try:
            primed = self.school.live_session_teacher_state_payload(self.session_id)
            self.assertNotEqual(primed.get("stage"), "play")
            stored = dict(self.school._stored_teacher_state_dict(self.session_id))
            stored["stage"] = "play"
            self.school._write_teacher_state(self.session_id, stored)
            fresh = self.school.live_session_teacher_state_payload(self.session_id)
            self.assertEqual(fresh.get("stage"), "play")
        finally:
            end_student_live_build()

    def _class_view_audit_count(self) -> int:
        """How many student.record.view rows this teacher has for the class."""
        return int(
            self.school.conn.execute(
                """
                SELECT COUNT(*) AS n
                FROM access_audit_log
                WHERE action = 'student.record.view'
                  AND resource_type = 'class'
                  AND resource_id = ?
                  AND actor_user_id = ?
                """,
                (str(self.class_id), int(self.teacher["id"])),
            ).fetchone()["n"]
        )

    def test_live_tab_logs_one_audit_row_per_window(self) -> None:
        """The first live-tab open logs one row; a repeat in the window logs none."""
        before = self._class_view_audit_count()
        first = self.staff.get(f"/staff/class/{self.class_id}")
        self.assertEqual(first.status_code, 200)
        self.assertEqual(self._class_view_audit_count(), before + 1)
        repeat = self.staff.get(f"/staff/class/{self.class_id}")
        self.assertEqual(repeat.status_code, 200)
        self.assertEqual(self._class_view_audit_count(), before + 1)
        tagged = self.staff.get(f"/staff/class/{self.class_id}?tab=live")
        self.assertEqual(tagged.status_code, 200)
        self.assertEqual(self._class_view_audit_count(), before + 1)
        ap = self.staff.get(f"/staff/class/{self.class_id}?tab=ap")
        self.assertEqual(ap.status_code, 200)
        self.assertGreater(self._class_view_audit_count(), before + 1)

    def test_live_tab_warm_path_runs_no_audit_query(self) -> None:
        """After the first open, a live-tab reload neither selects from nor writes the audit table."""
        self.assertEqual(self.staff.get(f"/staff/class/{self.class_id}").status_code, 200)
        seen: list[str] = []
        conn = self.school.conn
        conn.set_trace_callback(lambda sql: seen.append(" ".join(sql.split())))
        try:
            warm = self.staff.get(f"/staff/class/{self.class_id}")
        finally:
            conn.set_trace_callback(None)
        self.assertEqual(warm.status_code, 200)
        touched = [s for s in seen if "access_audit_log" in s]
        self.assertEqual(touched, [])

    def test_live_tab_logs_again_after_the_window(self) -> None:
        """Once the window has passed, the next live-tab open logs a new row."""
        self.assertEqual(self.staff.get(f"/staff/class/{self.class_id}").status_code, 200)
        before = self._class_view_audit_count()
        self.school.STUDENT_RECORD_VIEW_AUDIT_WINDOW_S = 0
        try:
            self.assertEqual(self.staff.get(f"/staff/class/{self.class_id}").status_code, 200)
        finally:
            del self.school.STUDENT_RECORD_VIEW_AUDIT_WINDOW_S
        self.assertEqual(self._class_view_audit_count(), before + 1)

    def test_failed_audit_write_does_not_start_the_window(self) -> None:
        """If the audit INSERT fails, the next live-tab open still tries to write."""
        before = self._class_view_audit_count()
        real = self.school.record_access_event
        calls: list[str] = []

        def boom(**kwargs):
            calls.append(kwargs.get("action", ""))
            raise RuntimeError("audit insert failed")

        self.school.record_access_event = boom
        try:
            failed = self.staff.get(f"/staff/class/{self.class_id}")
        finally:
            del self.school.record_access_event
        self.assertEqual(failed.status_code, 200)
        self.assertEqual(calls, ["student.record.view"])
        self.assertEqual(self._class_view_audit_count(), before)
        retry = self.staff.get(f"/staff/class/{self.class_id}")
        self.assertEqual(retry.status_code, 200)
        self.assertEqual(self._class_view_audit_count(), before + 1)

    def test_record_view_throttle_dict_stays_bounded(self) -> None:
        """The in-memory throttle never grows past its cap."""
        cap = self.school._RECORD_VIEW_THROTTLE_MAX
        for cid in range(cap + 50):
            self.school.claim_student_record_view_audit(actor_user_id=1, class_id=cid)
        self.assertLessEqual(len(self.school._record_view_logged_at), cap)

    def test_live_tab_logs_audit_when_no_live_session(self) -> None:
        """A live-tab open still logs student.record.view with no live session."""
        ended = self.school.end_live_class_session(
            self.session_id, record_participation=False
        )
        assert ended is not None
        self.assertEqual(ended.get("status"), "ended")
        before = self._class_view_audit_count()
        opened = self.staff.get(f"/staff/class/{self.class_id}")
        self.assertEqual(opened.status_code, 200)
        self.assertEqual(self._class_view_audit_count(), before + 1)

    def test_live_tab_skips_expectations(self) -> None:
        """Live-tab opens do not load expectations unless that tab is open."""
        calls = {"expectations": 0}
        orig = self.school.list_expectations

        def wrapped(code: str):
            calls["expectations"] += 1
            return orig(code)

        self.school.list_expectations = wrapped  # type: ignore[method-assign]
        live = self.staff.get(f"/staff/class/{self.class_id}")
        self.assertEqual(live.status_code, 200)
        self.assertEqual(calls["expectations"], 0)
        expect = self.staff.get(f"/staff/class/{self.class_id}?tab=expectations")
        self.assertEqual(expect.status_code, 200)
        self.assertGreater(calls["expectations"], 0)

    def test_attendee_leave_is_visible_in_the_same_request(self) -> None:
        """A leave then a list in one request context returns the fresh roster."""
        with self.app.test_request_context(f"/staff/class/{self.class_id}"):
            before = self.school.list_live_session_attendees(
                self.session_id, present_only=True
            )
            present = [
                int(row["student_id"])
                for row in before
                if row.get("student_id") not in (None, "")
            ]
            self.assertGreaterEqual(len(present), 2)
            leaver = present[0]
            self.school.mark_live_session_attendee_left(
                self.session_id, student_id=leaver
            )
            after = self.school.list_live_session_attendees(
                self.session_id, present_only=True
            )
            after_ids = [
                int(row["student_id"])
                for row in after
                if row.get("student_id") not in (None, "")
            ]
            self.assertIn(leaver, present)
            self.assertNotIn(leaver, after_ids)

    def test_attendee_join_is_visible_in_the_same_request(self) -> None:
        """A join then a list in one request context includes the new attendee."""
        rows = self.school.list_live_session_attendees(self.session_id)
        student_id = next(
            int(row["student_id"])
            for row in rows
            if row.get("student_id") not in (None, "")
        )
        codename = next(
            str(row.get("codename") or "Maple")
            for row in rows
            if row.get("student_id") not in (None, "")
            and int(row["student_id"]) == student_id
        )
        self.school.mark_live_session_attendee_left(
            self.session_id, student_id=student_id
        )
        with self.app.test_request_context(f"/staff/class/{self.class_id}"):
            before = self.school.list_live_session_attendees(
                self.session_id, present_only=True
            )
            before_ids = [
                int(row["student_id"])
                for row in before
                if row.get("student_id") not in (None, "")
            ]
            self.assertNotIn(student_id, before_ids)
            self.school.join_live_class_session(
                self.session_id, student_id, codename=codename
            )
            after = self.school.list_live_session_attendees(
                self.session_id, present_only=True
            )
            after_ids = [
                int(row["student_id"])
                for row in after
                if row.get("student_id") not in (None, "")
            ]
            self.assertIn(student_id, after_ids)

    def test_end_class_invalidates_session_row_memo(self) -> None:
        """Ending a class drops the session memo and shared LRU (eyes already off).

        A primed request memo would otherwise keep serving status=active
        because the row still exists after the UPDATE. The End Class hook
        must also drop any MCK-594 shared slices for this session.
        """
        student_id = next(
            int(row["student_id"])
            for row in self.school.list_live_session_attendees(self.session_id)
            if row.get("student_id") not in (None, "")
        )
        clear_student_shared_cache()
        with self.app.test_request_context(f"/staff/class/{self.class_id}"):
            first = self.school.get_live_session(self.session_id)
            assert first is not None
            self.assertEqual(first.get("status"), "active")
            teacher = first.get("teacher_state") or {}
            self.assertFalse(bool(teacher.get("eyes_up")))
            self.assertIsNotNone(get_memoized_live_session_row(self.session_id))
            self.school.assemble_student_live_payload(
                self.session_id, self.class_id, student_id
            )
            self.assertTrue(shared_cache_stats())
            ended = self.school.end_live_class_session(
                self.session_id, record_participation=False
            )
            assert ended is not None
            self.assertEqual(ended.get("status"), "ended")
            second = self.school.get_live_session(self.session_id)
            assert second is not None
            self.assertEqual(second.get("status"), "ended")
            self.assertEqual(shared_cache_stats(), [])


if __name__ == "__main__":
    unittest.main()
