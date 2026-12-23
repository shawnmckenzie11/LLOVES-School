#!/usr/bin/env python3
"""MCK-662: HTML pages with no cache policy of their own get Cache-Control: no-cache."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

LMS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(LMS_DIR))

os.environ.setdefault("ALLOW_DEV_VERIFICATION_CODE", "1")

import sentry_wire  # noqa: E402
from app import create_app  # noqa: E402

SHA = "0123456789abcdef0123456789abcdef01234567"


class HtmlNoCacheTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        env = mock.patch.dict(os.environ, {"GH_SHA": SHA, "SENTRY_RELEASE": ""})
        env.start()
        self.addCleanup(env.stop)
        self.app = create_app(db_path=root / "t.sqlite", data_dir=root, testing=True, live_database_url="")
        school = self.app.config["SCHOOL_DB"]
        school.activate_from_semester_json()
        teacher = school.register_staff("teacher@gmail.com")
        offering = school.assign_course(teacher_user_id=int(teacher["id"]), ontario_code="MCF3M")
        self.staff = self.app.test_client()
        with self.staff.session_transaction() as sess:
            sess["logged_in"] = True
            sess["user_id"] = int(teacher["id"])
            sess["portal"] = "staff"
            sess.permanent = True
        created = self.staff.post(
            "/api/staff/classes",
            json={"offering_id": int(offering["id"]), "days": "M/W/F", "time": "2:00pm", "codenames": ["Maple"]},
        )
        self.class_id = int(created.get_json()["class"]["id"])
        live = school.start_live_class_session(self.class_id, int(teacher["id"]))
        self.session_id = int(live["id"])
        school.game.begin_game(self.class_id)
        maple = school.game.find_student_by_codename(self.class_id, "Maple")
        school.join_live_class_session(self.session_id, int(maple["id"]), codename="Maple")
        token = school.conn.execute(
            "SELECT visit_token FROM live_session_attendees WHERE live_session_id = ? AND student_id = ?",
            (self.session_id, int(maple["id"])),
        ).fetchone()[0]
        self.student = self.app.test_client()
        self.student.get(f"/student/s/{token}", follow_redirects=True)
        self.student.post("/student/mood", data={"mood": "good"}, follow_redirects=True)
        self.anon = self.app.test_client()

    def get(self, client, path: str, status: int | None = 200):
        rv = client.get(path)
        if status is not None:
            self.assertEqual(rv.status_code, status, path)
        return rv

    def test_pages_without_a_policy_get_no_cache(self) -> None:
        pages = [
            (self.anon, "/"),
            (self.anon, "/privacy"),
            (self.staff, "/staff"),
            (self.staff, f"/staff/class/{self.class_id}"),
            (self.student, "/student/character"),
        ]
        for client, path in pages:
            rv = self.get(client, path)
            self.assertEqual(rv.mimetype, "text/html", path)
            self.assertEqual(rv.headers.get("Cache-Control"), "no-cache", path)

    def test_pages_with_their_own_policy_keep_it(self) -> None:
        kept = [
            (self.staff, f"/class/{self.class_id}/game", "no-cache"),
            (self.staff, f"/staff/class/{self.class_id}?tab=ap&view=roster", "no-store"),
            (self.staff, f"/api/staff/class/{self.class_id}/roster-pins", "no-store"),
        ]
        for client, path, policy in kept:
            rv = self.get(client, path)
            self.assertEqual(rv.mimetype, "text/html", path)
            self.assertEqual(rv.headers.get("Cache-Control"), policy, path)

    def test_html_error_pages_get_no_cache(self) -> None:
        for client, path, status in ((self.anon, "/nope-404", 404), (self.staff, "/it", 403)):
            rv = self.get(client, path, status)
            self.assertEqual(rv.mimetype, "text/html", path)
            self.assertEqual(rv.headers.get("Cache-Control"), "no-cache", path)

    def test_redirects_are_unchanged(self) -> None:
        plain = self.get(self.anon, "/logout", 302)
        self.assertIsNone(plain.headers.get("Cache-Control"))
        stored = self.get(self.anon, "/student/home", 302)
        self.assertEqual(stored.headers.get("Cache-Control"), "no-store")

    def test_non_html_responses_are_unchanged(self) -> None:
        version = sentry_wire.static_asset_version()
        cases = [
            (self.anon, "/health", None),
            (self.student, "/api/student/state", None),
            (self.anon, "/api/celebrations", "max-age=60"),
            (self.anon, f"/static/lloves.css?v={version}", "public, max-age=31536000, immutable"),
            (self.anon, "/static/lloves.css", "no-cache"),
            (self.anon, f"/static/test-fixtures/mck581-question-bg.png?v={version}", "no-cache"),
            (self.anon, "/static/live-media/jigsawable-class-size.html", "no-cache"),
            (self.anon, "/static/nope.js", None),
            (self.staff, f"/staff/class/{self.class_id}/results.csv", "no-store"),
        ]
        for client, path, policy in cases:
            rv = client.get(path)
            self.assertLess(rv.status_code, 500, path)
            if not path.startswith("/static/"):
                self.assertNotEqual(rv.mimetype, "text/html", path)
            self.assertEqual(rv.headers.get("Cache-Control"), policy, path)

    def test_stream_is_unchanged(self) -> None:
        rv = self.staff.get(f"/api/live/session/{self.session_id}/events", buffered=False)
        self.addCleanup(rv.close)
        self.assertEqual(rv.status_code, 200)
        self.assertEqual(rv.mimetype, "text/event-stream")
        self.assertEqual(rv.headers.get("Cache-Control"), "no-cache")

    def test_page_still_refreshes_the_session_cookie_and_varies_on_cookie(self) -> None:
        rv = self.get(self.staff, "/staff")
        self.assertTrue(any(c.startswith("session=") for c in rv.headers.getlist("Set-Cookie")))
        self.assertIn("Cookie", rv.headers.get("Vary", ""))
        static = self.get(self.staff, f"/static/lloves.css?v={SHA}")
        self.assertEqual(static.headers.getlist("Set-Cookie"), [])


if __name__ == "__main__":
    unittest.main()
