#!/usr/bin/env python3
"""MCK-547: Lesson Slides dashboard shows only run classes, type counts, Attended."""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

LMS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(LMS_DIR))
sys.path.insert(0, str(LMS_DIR.parent))
os.environ.pop("GOOGLE_CLIENT_ID", None)
os.environ.setdefault("ALLOW_DEV_VERIFICATION_CODE", "1")

from lesson_slides_table import (  # noqa: E402
    ATTENDANCE_CAVEAT,
    attended_count,
    build_lesson_slides_runs,
    build_lesson_slides_table,
    lesson_slide_run_counts,
    lesson_slide_type_bucket,
)
from test_mck207_real_vs_test_runs import RealVsTestFlowTests  # noqa: E402


class TypeBucketTests(unittest.TestCase):
    """Each question lands in exactly one count column."""

    def test_buckets(self) -> None:
        """MC, true/false, numeric, ranking, poll and Show Your Work."""
        cases = [
            ({"type": "mc"}, "mc"),
            ({"type": "true_false"}, "mc"),
            ({"type": "numeric"}, "numeric"),
            ({"type": "rank"}, "ranking"),
            ({"type": "team_rank"}, "ranking"),
            ({"type": "poll"}, "poll"),
            ({"type": "poll", "answer_with": "text"}, "poll"),
            ({"type": "poll", "answer_with": "board"}, "syw"),
            ({"type": "share", "answer_with": "both"}, "syw"),
            ({"type": "short_answer"}, "other"),
            # A non-poll that merely carries answer_with is not Show Your Work.
            ({"type": "mc", "answer_with": "board"}, "mc"),
        ]
        for question, want in cases:
            with self.subTest(question=question):
                self.assertEqual(lesson_slide_type_bucket(question), want)

    def test_run_counts_list_show_your_work_questions(self) -> None:
        """Counts add up and Submissions gets the Show Your Work keys."""
        out = lesson_slide_run_counts(
            [
                {"type": "mc", "question_key": "a", "page": 1},
                {"type": "mc", "question_key": "b", "page": 2},
                {"type": "poll", "answer_with": "board", "question_key": "c", "page": 3},
            ]
        )
        self.assertEqual(out["type_counts"]["mc"], 2)
        self.assertEqual(out["type_counts"]["syw"], 1)
        self.assertEqual(out["type_counts"]["poll"], 0)
        self.assertEqual(out["syw_questions"], [{"question_key": "c", "page": 3}])


class LessonSlidesRunsTests(RealVsTestFlowTests):
    """Payload and route: placeholders hidden, never deleted."""

    def _teacher_client(self):
        client = self.app.test_client()
        client.get("/auth/google?portal=staff")
        client.get("/auth/google/callback?email=teacher@gmail.com&name=T")
        code = self.school.get_user_by_email("teacher@gmail.com")["verification_code"]
        client.post("/verify-email", data={"code": code})
        return client

    def test_only_run_classes_and_placeholders_stay_stored(self) -> None:
        """The dashboard payload drops has_run=false rows; the table still has them."""
        self._end_run("M1", "C1", ended_iso="2026-10-28T14:30:00")
        table = build_lesson_slides_table(self.school, self.class_id)
        runs = build_lesson_slides_runs(self.school, self.class_id)
        self.assertTrue(any(not r["has_run"] for r in table["rows"]))
        self.assertEqual(
            [r["label"] for r in runs["rows"]],
            [r["label"] for r in table["rows"] if r["has_run"]],
        )
        self.assertEqual([r["label"] for r in runs["rows"]], ["M1C1"])
        row = runs["rows"][0]
        self.assertNotIn("questions", row)
        self.assertEqual(sum(row["type_counts"].values()), 1)
        self.assertEqual(row["type_counts"]["mc"], 1)

    def test_oct_21_caveat_only_for_runs_since_oct_21(self) -> None:
        """The attendance caveat shows only when a shown run is on or after Oct 21."""
        self._end_run("M1", "C1", ended_iso="2026-10-14T14:30:00")
        self.assertEqual(build_lesson_slides_runs(self.school, self.class_id)["attendance_caveat"], "")
        self._end_run("M1", "C2", ended_iso="2026-10-28T14:30:00")
        self.assertEqual(
            build_lesson_slides_runs(self.school, self.class_id)["attendance_caveat"],
            ATTENDANCE_CAVEAT,
        )

    def test_route_runs_only_and_default(self) -> None:
        """runs_only=1 returns run classes; the default route keeps every row."""
        self._end_run("M1", "C1", ended_iso="2026-10-28T14:30:00")
        client = self._teacher_client()
        base = f"/api/classes/{self.class_id}/lesson-slides/table"
        full = client.get(base).get_json()["rows"]
        runs = client.get(base + "?runs_only=1").get_json()
        self.assertTrue(any(not r["has_run"] for r in full))
        self.assertTrue(runs["rows"])
        self.assertTrue(all(r["has_run"] for r in runs["rows"]))
        self.assertIn("attended_count", runs["rows"][0])
        self.assertNotIn("token", str(runs["rows"][0].get("catchup_url", "")))

    def test_wiped_run_attended_is_none_not_zero(self) -> None:
        """No session or no attendee rows at all means None, which paints a dash."""
        run_key = self._end_run("M1", "C1", ended_iso="2026-10-28T14:30:00")
        self.assertIsNone(attended_count(self.school, self.class_id, run_key))
        row = build_lesson_slides_runs(self.school, self.class_id)["rows"][0]
        self.assertIsNone(row["attended_count"])

    def _session_with_attendees(self, run_key: str, student_ids: list[int]) -> int:
        """Insert an ended session for ``run_key`` with these roster attendees."""
        live = self.school.start_live_class_session(self.class_id, int(self.teacher["id"]))
        sid = int(live["id"])
        c = self.school.conn
        c.execute(
            "UPDATE live_class_sessions SET run_key = ?, ended_at = ?, status = 'ended' WHERE id = ?",
            (run_key, "2026-10-28T14:30:00", sid),
        )
        for index, student_id in enumerate(student_ids):
            c.execute(
                "INSERT INTO live_session_attendees (live_session_id, student_id, "
                "participant_uuid, joined_at) VALUES (?, ?, ?, ?)",
                (sid, int(student_id), f"p-{sid}-{index}", "2026-10-28T14:00:00"),
            )
        c.commit()
        return sid

    def test_attended_counts_only_this_run(self) -> None:
        """Another run's attendees never count, even in the same class."""
        self._session_with_attendees("run-a", [self.students[0], self.students[1]])
        self._session_with_attendees("run-b", [self.students[0]])
        self.assertEqual(attended_count(self.school, self.class_id, "run-a"), 2)
        self.assertEqual(attended_count(self.school, self.class_id, "run-b"), 1)
        self.assertIsNone(attended_count(self.school, self.class_id, "run-c"))

    def test_session_without_attendee_rows_is_none(self) -> None:
        """A session whose attendee rows were cleaned up shows a dash."""
        self._session_with_attendees("run-empty", [])
        self.assertIsNone(attended_count(self.school, self.class_id, "run-empty"))

    def test_page_script_is_the_new_table(self) -> None:
        """No expand, no filter chips, the new copy and the Reopen/Close column."""
        js = (LMS_DIR / "static" / "staff_lesson_slides.js").read_text(encoding="utf-8")
        page = (LMS_DIR / "templates" / "staff" / "course.html").read_text(encoding="utf-8")
        start = page.index('id="lesson-slides-root"')
        html = page[start : page.index("tab == 'ap'", start)]
        for gone in ("<details", "questionsDetailRow", "data-ls-filter", "ls-filter-bar"):
            self.assertNotIn(gone, js)
            self.assertNotIn(gone, html)
        self.assertIn("runs_only=1", js)
        self.assertIn("No classes yet. Run a class and it shows up here.", js)
        self.assertIn("One row for each class you ran.", html)
        # MCK-548 added the Explore button, so Wonder's second sentence is on.
        self.assertIn(
            "One row for each class you ran. Open Explore to see every student's answers.",
            html,
        )
        self.assertIn('"Explore"', js)
        self.assertNotIn("CU", js.replace("CUR", ""))
        # Two-tier header: top row, then the sub-columns under Questions and Catch-up.
        for headers in (
            ["Class", "Last run", "Join code", "Attended", "Questions", "Deck", "Catch-up"],
            ["MC", "Numeric", "Poll", "Ranking", "Show Your Work", "Status"],
        ):
            positions = [html.index(f">{name}<") for name in headers]
            self.assertEqual(positions, sorted(positions))


if __name__ == "__main__":
    unittest.main()
