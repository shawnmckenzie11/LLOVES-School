#!/usr/bin/env python3
"""MCK-29 / MCK-610: the teacher Responses dialog is gone from the client.

The GET .../responses and POST .../points routes stay registered for a
follow-up cleanup ticket. Student view now masks names and marks.
"""

from __future__ import annotations

import unittest
from pathlib import Path

LMS_DIR = Path(__file__).resolve().parent
STAFF_JS = LMS_DIR / "static" / "staff_ap.js"
COURSE_HTML = LMS_DIR / "templates" / "staff" / "course.html"


class HideNamesTests(unittest.TestCase):
    """The Responses dialog and its Hide names switch are no longer in the shell."""

    def test_responses_dialog_markup_and_js_are_gone(self) -> None:
        html = COURSE_HTML.read_text(encoding="utf-8")
        self.assertNotIn('id="live-responses-dialog"', html)
        self.assertIn('id="rank-score-dialog"', html)
        js = STAFF_JS.read_text(encoding="utf-8")
        self.assertNotIn("function paintQuestionResponses(", js)
        self.assertNotIn("async function openQuestionResponses(", js)
        self.assertNotIn("function applyQuestionResponseSelection(", js)
        self.assertNotIn("async function setHideResponseNames(", js)
        self.assertIn("let hideResponseNames = false;", js)

    def test_switch_removed_for_student_view(self) -> None:
        """MCK-199: the dialog switch is gone; Student view hides names instead."""
        html = COURSE_HTML.read_text(encoding="utf-8")
        self.assertNotIn('id="live-hide-names"', html)
        self.assertNotIn(">Hide names<", html)
        js = STAFF_JS.read_text(encoding="utf-8")
        self.assertIn("let hideResponseNames = false;", js)
        self.assertNotIn("setHideResponseNames(toggle.checked, { store: true })", js)


if __name__ == "__main__":
    unittest.main()
