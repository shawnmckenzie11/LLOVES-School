"""MCK-592: thread-local live-state attendee reuse must not leak across threads."""

from __future__ import annotations

import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from typing import Any

LMS_DIR = Path(__file__).resolve().parent
if str(LMS_DIR) not in sys.path:
    sys.path.insert(0, str(LMS_DIR))

os.environ.setdefault("ALLOW_DEV_VERIFICATION_CODE", "1")

from app import create_app  # noqa: E402


class LiveStateReuseRaceTests(unittest.TestCase):
    """Late joins stay visible while another thread builds staff live state."""

    def setUp(self) -> None:
        """One active live session."""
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
        self.class_id = int(created["id"])
        live = self.school.start_live_class_session(
            self.class_id, int(teacher["id"])
        )
        self.session_id = int(live["id"])

    def tearDown(self) -> None:
        """Close sqlite."""
        self.school.close()
        self.tmp.cleanup()

    def test_late_join_visible_during_state_build_on_other_thread(self) -> None:
        """Thread B must not see thread A's pinned attendee snapshot."""
        build_started = threading.Event()
        release_build = threading.Event()
        holder: dict[str, Any] = {}
        errors: list[BaseException] = []

        original = self.school._finish_live_session_state

        def slow_finish(*args: Any, **kwargs: Any) -> dict[str, Any]:
            """Pause mid-build after the reuse frame is set."""
            build_started.set()
            release_build.wait(timeout=10)
            return original(*args, **kwargs)

        self.school._finish_live_session_state = slow_finish  # type: ignore[method-assign]

        def build_state() -> None:
            try:
                self.school.get_live_session_state(self.session_id, light=True)
            except BaseException as exc:
                errors.append(exc)

        def late_join_and_list() -> None:
            try:
                build_started.wait(timeout=10)
                self.school.join_live_class_session(
                    self.session_id,
                    None,
                    codename="LateGuest",
                    visit_token="late-guest-token",
                    unmatched=True,
                )
                names = [
                    str(row.get("codename") or "")
                    for row in self.school.list_live_session_attendees(
                        self.session_id
                    )
                ]
                holder["names"] = names
                count = self.school.open_exit_feedback_for_class(self.class_id)
                holder["exit_feedback_rows"] = count
            except BaseException as exc:
                errors.append(exc)
            finally:
                release_build.set()

        builder = threading.Thread(target=build_state, name="state-build")
        joiner = threading.Thread(target=late_join_and_list, name="late-join")
        builder.start()
        joiner.start()
        builder.join(timeout=30)
        joiner.join(timeout=30)
        self.assertFalse(errors, errors)
        self.assertIn("LateGuest", holder.get("names", []))
        self.assertGreaterEqual(int(holder.get("exit_feedback_rows") or 0), 1)

    def test_nested_list_reuse_does_not_mutate_pinned_snapshot(self) -> None:
        """Callers get copies; mutating a row does not shrink reuse on-thread."""
        first = self.school.join_live_class_session(
            self.session_id,
            None,
            codename="Alpha",
            visit_token="alpha-token",
            unmatched=True,
        )
        self.school._set_live_state_attendee_frame(
            self.session_id,
            self.school.list_live_session_attendees(self.session_id),
        )
        try:
            cached = self.school.list_live_session_attendees(self.session_id)
            self.assertEqual(len(cached), 1)
            cached.append({"codename": "phantom", "id": 99999})
            again = self.school.list_live_session_attendees(self.session_id)
            self.assertEqual(len(again), 1)
            self.assertEqual(int(again[0]["id"]), int(first["attendee"]["id"]))
        finally:
            self.school._clear_live_state_attendee_frame()


if __name__ == "__main__":
    unittest.main()