#!/usr/bin/env python3
"""MCK-552: quit, wipe, restore, and class delete clear that run's skips.

Skip rows are removed with the answers they belong to. Another run, and
another class, keep their rows. A reused live session id is not a delete key.
"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

LMS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(LMS_DIR))
sys.path.insert(0, str(LMS_DIR.parent))
os.environ.pop("GOOGLE_CLIENT_ID", None)
os.environ.pop("GOOGLE_CLIENT_SECRET", None)
os.environ.setdefault("ALLOW_DEV_VERIFICATION_CODE", "1")

from app import create_app  # noqa: E402
from lesson_slides_restore import restore_lesson_slides_session  # noqa: E402


class ClearQuestionSkipTests(unittest.TestCase):
    """Each cleanup removes one run's skips and leaves the others."""

    def setUp(self) -> None:
        """Isolated school file with two classes and no roster names."""
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.app = create_app(db_path=root / "lloves.sqlite", data_dir=root, testing=True)
        self.school = self.app.config["SCHOOL_DB"]
        self.school.activate_from_semester_json()
        self._seq = 1
        self.it_id = self._user("it")
        self.teacher_id = self._user("staff")
        self.other_teacher_id = self._user("staff")
        self.class_id = self._class(self.teacher_id)
        self.other_class_id = self._class(self.other_teacher_id)

    def tearDown(self) -> None:
        """Close the database and remove the temp dir."""
        self.school.close()
        self.tmp.cleanup()

    def _user(self, role: str) -> int:
        """Insert one account. The label is a role plus a counter, not an address.

        Args:
            role: ``staff`` or ``it``.
        """
        label = f"{role}-{self._seq}"
        self._seq += 1
        tenant_id = int(self.school.default_tenant_id())
        cur = self.school.conn.execute(
            """
            INSERT INTO users (email, display_name, role, tenant_id, created_at, verified_at)
            VALUES (?, '', ?, ?, '2026-11-01T00:00:00', '2026-11-01T00:00:00')
            """,
            (label, role, tenant_id),
        )
        self.school.conn.commit()
        return int(cur.lastrowid)

    def _class(self, teacher_id: int) -> int:
        """One offering and class for this teacher.

        Args:
            teacher_id: Staff ``users.id``.
        """
        offering = self.school.assign_course(
            teacher_user_id=int(teacher_id), ontario_code="MCR3U"
        )
        self.school.set_offering_schedule(
            int(offering["id"]),
            live_days="M/W/F",
            live_time="9:15am",
            live_end_time="10:30am",
        )
        created = self.school.game.create_class(
            year="2026/27",
            semester="Semester 1",
            course_code="MCR3U",
            days_preset="M/W/F",
            time_label="2:00pm",
            codenames=["101", "102"],
            offering_id=int(offering["id"]),
            teacher_user_id=int(teacher_id),
        )
        return int(created["id"])

    def _start(self, class_id: int, teacher_id: int, *, is_test: bool = False) -> int:
        """Start one live session and return its id.

        Args:
            class_id: Game-show ``classes.id``.
            teacher_id: Staff ``users.id``.
            is_test: True for a rehearsal.
        """
        live = self.school.start_live_class_session(
            int(class_id),
            int(teacher_id),
            live_module="M1",
            live_slot="C1",
            is_test=is_test,
        )
        return int(live["id"])

    def _run_key(self, session_id: int) -> str:
        """Stored run key for one session.

        Args:
            session_id: ``live_class_sessions.id``.
        """
        row = self.school.conn.execute(
            "SELECT run_key FROM live_class_sessions WHERE id = ?",
            (int(session_id),),
        ).fetchone()
        return str(row["run_key"] or "")

    def _insert_skip(
        self,
        *,
        class_id: int,
        session_id: int,
        run_key: str,
        student_id: int,
        question_key: str,
    ) -> None:
        """Store one skip row. Ids are fake and are not roster names.

        Args:
            class_id: Game-show ``classes.id``.
            session_id: Value stored in ``live_session_id``.
            run_key: Run the row belongs to.
            student_id: Fake roster id.
            question_key: Question key, unique inside the session.
        """
        self.school.conn.execute(
            """
            INSERT INTO live_question_skips (
                live_session_id, question_key, student_id, class_id, run_key,
                live_item_id, team_id, prompt_kind, item_json, created_at
            ) VALUES (?, ?, ?, ?, ?, 1, 1, '', '{}', '2026-11-01T00:00:00')
            """,
            (
                int(session_id),
                question_key,
                int(student_id),
                int(class_id),
                str(run_key),
            ),
        )
        self.school.conn.commit()

    def _count(self, class_id: int, run_key: str) -> int:
        """Skip rows for one class and run.

        Args:
            class_id: Game-show ``classes.id``.
            run_key: Run key.
        """
        row = self.school.conn.execute(
            """
            SELECT COUNT(*) AS n FROM live_question_skips
            WHERE class_id = ? AND run_key = ?
            """,
            (int(class_id), str(run_key)),
        ).fetchone()
        return int(row["n"] or 0)

    def test_quit_clears_that_run_and_leaves_the_other(self) -> None:
        """Quit drops the active run's skips, including a test run.

        A skip that only shares the live session id stays. An ended run
        of the same class stays.
        """
        ended = self._start(self.class_id, self.teacher_id)
        ended_key = self._run_key(ended)
        self._insert_skip(
            class_id=self.class_id,
            session_id=ended,
            run_key=ended_key,
            student_id=501,
            question_key="ended",
        )
        self.school.end_live_class_session(ended, record_participation=False)
        self.assertEqual(self._count(self.class_id, ended_key), 1)

        active = self._start(self.class_id, self.teacher_id)
        active_key = self._run_key(active)
        self._insert_skip(
            class_id=self.class_id,
            session_id=active,
            run_key=active_key,
            student_id=501,
            question_key="active",
        )
        self._insert_skip(
            class_id=self.other_class_id,
            session_id=active,
            run_key="other-run",
            student_id=502,
            question_key="shared-session",
        )
        self.school.finish_live_class(self.class_id, persist=False, celebrate=False)
        self.assertEqual(self._count(self.class_id, active_key), 0)
        self.assertEqual(self._count(self.class_id, ended_key), 1)
        self.assertEqual(self._count(self.other_class_id, "other-run"), 1)

        rehearsal = self._start(self.class_id, self.teacher_id, is_test=True)
        rehearsal_key = self._run_key(rehearsal)
        self._insert_skip(
            class_id=self.class_id,
            session_id=rehearsal,
            run_key=rehearsal_key,
            student_id=503,
            question_key="rehearsal",
        )
        self.school.finish_live_class(self.class_id, persist=False, celebrate=False)
        self.assertEqual(self._count(self.class_id, rehearsal_key), 0)
        self.assertEqual(self._count(self.class_id, ended_key), 1)
        self.assertEqual(self._count(self.other_class_id, "other-run"), 1)

    def test_wipe_clears_the_class_and_leaves_the_other_class(self) -> None:
        """A whole-class wipe removes every skip for that class."""
        first = self._start(self.class_id, self.teacher_id)
        first_key = self._run_key(first)
        self._insert_skip(
            class_id=self.class_id,
            session_id=first,
            run_key=first_key,
            student_id=501,
            question_key="first",
        )
        self.school.end_live_class_session(first, record_participation=False)
        second = self._start(self.class_id, self.teacher_id)
        second_key = self._run_key(second)
        self._insert_skip(
            class_id=self.class_id,
            session_id=second,
            run_key=second_key,
            student_id=502,
            question_key="second",
        )
        self._insert_skip(
            class_id=self.class_id,
            session_id=second,
            run_key="orphan-run",
            student_id=504,
            question_key="orphan",
        )
        self._insert_skip(
            class_id=self.other_class_id,
            session_id=second,
            run_key="kept-run",
            student_id=505,
            question_key="kept",
        )
        self.school.wipe_live_sessions_for_class(self.class_id)
        self.assertEqual(self._count(self.class_id, first_key), 0)
        self.assertEqual(self._count(self.class_id, second_key), 0)
        self.assertEqual(self._count(self.class_id, "orphan-run"), 0)
        self.assertEqual(self._count(self.other_class_id, "kept-run"), 1)

    def test_instance_delete_clears_that_run_only(self) -> None:
        """Lesson Slides delete removes skips for that class and run key."""
        kept = self._start(self.class_id, self.teacher_id)
        kept_key = self._run_key(kept)
        self._insert_skip(
            class_id=self.class_id,
            session_id=kept,
            run_key=kept_key,
            student_id=501,
            question_key="kept",
        )
        self.school.end_live_class_session(kept, record_participation=True)
        removed = self._start(self.class_id, self.teacher_id)
        removed_key = self._run_key(removed)
        self._insert_skip(
            class_id=self.class_id,
            session_id=removed,
            run_key=removed_key,
            student_id=502,
            question_key="removed",
        )
        self._insert_skip(
            class_id=self.other_class_id,
            session_id=removed,
            run_key="other-run",
            student_id=503,
            question_key="other",
        )
        self.school.end_live_class_session(removed, record_participation=True)
        self.school.delete_lesson_slides_entry(
            self.class_id, "M1", "C1", False, removed_key
        )
        self.assertEqual(self._count(self.class_id, removed_key), 0)
        self.assertEqual(self._count(self.class_id, kept_key), 1)
        self.assertEqual(self._count(self.other_class_id, "other-run"), 1)

    def test_test_class_delete_does_not_use_session_id_alone(self) -> None:
        """Deleting a test class removes its run and leaves a shared session id."""
        rehearsal = self._start(self.class_id, self.teacher_id, is_test=True)
        rehearsal_key = self._run_key(rehearsal)
        self._insert_skip(
            class_id=self.class_id,
            session_id=rehearsal,
            run_key=rehearsal_key,
            student_id=501,
            question_key="rehearsal",
        )
        self._insert_skip(
            class_id=self.other_class_id,
            session_id=rehearsal,
            run_key="other-run",
            student_id=502,
            question_key="shared-session",
        )
        self.school.delete_test_live_class(self.class_id, rehearsal)
        self.assertEqual(self._count(self.class_id, rehearsal_key), 0)
        self.assertEqual(self._count(self.other_class_id, "other-run"), 1)

    def test_restore_clears_that_run_and_leaves_the_other(self) -> None:
        """Restore drops skips for the run it writes back."""
        restored = self._start(self.class_id, self.teacher_id)
        restored_key = self._run_key(restored)
        self.school.end_live_class_session(restored, record_participation=False)
        self._insert_skip(
            class_id=self.class_id,
            session_id=restored,
            run_key=restored_key,
            student_id=501,
            question_key="restored",
        )
        self._insert_skip(
            class_id=self.other_class_id,
            session_id=restored,
            run_key="other-run",
            student_id=502,
            question_key="other",
        )
        restore_lesson_slides_session(self.school, restored, apply=True)
        self.assertEqual(self._count(self.class_id, restored_key), 0)
        self.assertEqual(self._count(self.other_class_id, "other-run"), 1)

    def test_class_delete_and_roster_delete_leave_other_rows(self) -> None:
        """Deleting a class, or one roster id, does not take the other class."""
        owned = self._start(self.class_id, self.teacher_id)
        owned_key = self._run_key(owned)
        self._insert_skip(
            class_id=self.class_id,
            session_id=owned,
            run_key=owned_key,
            student_id=501,
            question_key="owned-a",
        )
        self._insert_skip(
            class_id=self.class_id,
            session_id=owned,
            run_key=owned_key,
            student_id=502,
            question_key="owned-b",
        )
        other = self._start(self.other_class_id, self.other_teacher_id)
        other_key = self._run_key(other)
        self._insert_skip(
            class_id=self.other_class_id,
            session_id=other,
            run_key=other_key,
            student_id=501,
            question_key="other",
        )
        self.school.end_live_class_session(owned, record_participation=False)
        self.school.end_live_class_session(other, record_participation=False)
        self.school.delete_student_live_result_snapshots(self.class_id, [501])
        self.assertEqual(
            self.school.conn.execute(
                """
                SELECT COUNT(*) AS n FROM live_question_skips
                WHERE class_id = ? AND student_id = ?
                """,
                (self.class_id, 501),
            ).fetchone()["n"],
            0,
        )
        self.assertEqual(
            self.school.conn.execute(
                """
                SELECT COUNT(*) AS n FROM live_question_skips
                WHERE class_id = ? AND student_id = ?
                """,
                (self.class_id, 502),
            ).fetchone()["n"],
            1,
        )
        self.assertEqual(self._count(self.other_class_id, other_key), 1)
        self.school.delete_staff_permanently(self.teacher_id, self.it_id)
        self.assertEqual(self._count(self.class_id, owned_key), 0)
        self.assertEqual(self._count(self.other_class_id, other_key), 1)


if __name__ == "__main__":
    unittest.main()
