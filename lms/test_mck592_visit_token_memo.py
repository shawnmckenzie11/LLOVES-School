"""MCK-592: visit-token memo lives on request.environ and returns copies."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

LMS_DIR = Path(__file__).resolve().parent
if str(LMS_DIR) not in sys.path:
    sys.path.insert(0, str(LMS_DIR))

os.environ.setdefault("ALLOW_DEV_VERIFICATION_CODE", "1")

from app import create_app  # noqa: E402
from auth import resolve_student_visit_token_for_request  # noqa: E402


class VisitTokenMemoTests(unittest.TestCase):
    """Request memo must not leak across pushed app contexts."""

    def setUp(self) -> None:
        """Minimal app with one joined guest."""
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.app = create_app(
            db_path=root / "lloves.sqlite",
            data_dir=root,
            testing=True,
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
        class_id = int(created["id"])
        live = self.school.start_live_class_session(class_id, int(teacher["id"]))
        session_id = int(live["id"])
        joined = self.school.join_live_class_session(
            session_id,
            None,
            codename="Guest",
            visit_token="memo-test-token",
            unmatched=True,
        )
        self.token = str(joined["attendee"]["visit_token"])
        self.calls = 0
        original = self.school.resolve_student_visit_token

        def counting_resolve(token: str, *, allow_left: bool = False):
            """Count underlying resolve calls."""
            self.calls += 1
            return original(token, allow_left=allow_left)

        self.school.resolve_student_visit_token = counting_resolve  # type: ignore[method-assign]

    def tearDown(self) -> None:
        """Close sqlite."""
        self.school.close()
        self.tmp.cleanup()

    def test_environ_memo_is_isolated_per_request_context(self) -> None:
        """Two ``app.test_request_context`` blocks do not share the memo."""
        with self.app.test_request_context("/api/student/state"):
            first = resolve_student_visit_token_for_request(
                self.school, self.token, allow_left=True
            )
            second = resolve_student_visit_token_for_request(
                self.school, self.token, allow_left=True
            )
        self.assertIsNotNone(first)
        self.assertEqual(first["attendee"]["codename"], second["attendee"]["codename"])
        self.assertEqual(self.calls, 1)
        self.calls = 0
        with self.app.test_request_context("/api/student/state"):
            third = resolve_student_visit_token_for_request(
                self.school, self.token, allow_left=True
            )
        self.assertIsNotNone(third)
        self.assertEqual(self.calls, 1)

    def test_memo_return_is_a_copy(self) -> None:
        """Mutating the returned payload does not alter later resolves."""
        with self.app.test_request_context("/api/student/state"):
            first = resolve_student_visit_token_for_request(
                self.school, self.token, allow_left=True
            )
            assert first is not None
            first["attendee"]["codename"] = "Mutated"
            second = resolve_student_visit_token_for_request(
                self.school, self.token, allow_left=True
            )
        self.assertIsNotNone(second)
        self.assertEqual(second["attendee"]["codename"], "Guest")
        self.assertEqual(self.calls, 1)


if __name__ == "__main__":
    unittest.main()