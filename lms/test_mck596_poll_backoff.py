"""MCK-596: live /state poll backoff honours Retry-After and slow 200s."""

from __future__ import annotations

import subprocess
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
LMS_DIR = REPO_ROOT / "lms"


class Mck596PollBackoffTests(unittest.TestCase):
    """Shared backoff math plus student/staff wiring."""

    def test_live_poll_feel_node_suite(self) -> None:
        """Node suite covers Retry-After, slow step, fast reset, and UX thresholds."""
        node = LMS_DIR / "static" / "live_poll_feel.test.mjs"
        result = subprocess.run(
            ["node", str(node)],
            cwd=str(node.parent),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
        self.assertIn("ok", result.stdout)

    def test_student_floor_is_two_second_backoff_not_twenty(self) -> None:
        """Busy student delay must not start at the 20s healthy interval."""
        student = (LMS_DIR / "static" / "student-portal.js").read_text(encoding="utf-8")
        self.assertNotIn("STUDENT_POLL_BASE_MS", student)
        self.assertNotIn("nextPollBackoffMs(studentBackoffMs, STUDENT_POLL_BASE_MS)", student)
        self.assertIn("notePollBusyBackoff", student)
        self.assertIn("retryAfterMsFromResponse", student)
        self.assertIn("noteStudentPollRtt", student)
        self.assertIn("STUDENT_STALENESS_PILL_MS", student)
        self.assertIn("markStudentLiveFrameFresh", student)
        self.assertIn("studentStalePillCopy", student)

    def test_staff_honours_retry_after_and_delay_note(self) -> None:
        """Staff polls read headers and arm the muted delay note."""
        staff = (LMS_DIR / "static" / "staff_ap.js").read_text(encoding="utf-8")
        self.assertIn("fetchStaffLiveState", staff)
        self.assertIn("noteStaffPollRtt", staff)
        self.assertIn("live-data-delay", staff)
        self.assertIn("TEACHER_DELAY_NOTE_MS", staff)
        self.assertIn("scheduledPollDelayMs", staff)
        course = (LMS_DIR / "templates" / "staff" / "course.html").read_text(
            encoding="utf-8"
        )
        self.assertIn('id="live-data-delay"', course)
        self.assertNotIn('live-data-delay" class="live-data-delay" hidden role="status"', course)
        self.assertIn("teacherDelayNoteCopy", staff)

    def test_shed_response_sets_retry_after(self) -> None:
        """Poll shed JSON carries Retry-After for clients."""
        app = (LMS_DIR / "app.py").read_text(encoding="utf-8")
        self.assertIn('response.headers["Retry-After"]', app)
        self.assertIn("_poll_shed_response", app)


if __name__ == "__main__":
    unittest.main()