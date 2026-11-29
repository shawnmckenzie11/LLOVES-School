#!/usr/bin/env python3
"""MCK-563/565: catch-up header and tab counts use this class's items."""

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

import participation as P  # noqa: E402
from test_participation_mck198 import (  # noqa: E402
    Base,
    catchup_data,
)


class CatchupSessionProgressTests(unittest.TestCase):
    """Pure counts from a catch-up question list. No database writes."""

    def test_one_item_shows_zero_or_one_of_one(self) -> None:
        """An MCR3U run with one catch-up question is 0/1 or 1/1, not 4/5."""
        empty = P.catchup_session_progress(
            [{"question_key": "item:q0", "answered": False, "category": "individual"}]
        )
        self.assertEqual((empty["answered"], empty["offered"]), (0, 1))
        self.assertEqual(empty["line"], "0/1 completed")
        self.assertEqual(empty["tabs"]["individual"], "0/1")
        self.assertEqual(empty["tabs"]["group"], "0/0")
        self.assertEqual(empty["tabs"]["formative"], "0/0")

        done = P.catchup_session_progress(
            [{"question_key": "item:q0", "answered": True, "category": "individual"}]
        )
        self.assertEqual(done["line"], "1/1 completed")
        self.assertEqual(done["tabs"]["individual"], "1/1")

    def test_tab_counts_sum_to_the_header(self) -> None:
        """Individual, Group, and Formative use the same list as the header."""
        questions = [
            {"question_key": "i1", "answered": True, "category": "individual"},
            {"question_key": "i2", "answered": True, "category": "individual"},
            {"question_key": "i3", "answered": False, "category": "individual"},
            {"question_key": "g1", "answered": False, "group_item": True},
            {"question_key": "f1", "answered": True, "category": "formative"},
        ]
        progress = P.catchup_session_progress(questions)
        self.assertEqual((progress["answered"], progress["offered"]), (3, 5))
        self.assertEqual(progress["tabs"]["individual"], "2/3")
        self.assertEqual(progress["tabs"]["group"], "0/1")
        self.assertEqual(progress["tabs"]["formative"], "1/1")
        self.assertIn("3/5 completed", progress["line"] or "")


class CatchupHeaderRouteTests(Base):
    """The play page header counts this class, not the rest of the module."""

    def test_header_counts_this_class_not_the_module(self) -> None:
        """A later class with one catch-up item shows 0/1, not the module 4/5."""
        self.run_class("M1", "C1", individual=4, group=0, answers={self.students[0]: 4})
        self.run_class(
            "M1",
            "C2",
            individual=1,
            group=0,
            answers={},
            ensure_data_indices=(0,),
        )
        self.school.set_student_pin(self.class_id, self.students[0], "4321")
        module = self.school.student_module_participation(
            self.class_id, self.students[0], "M1"
        )
        self.assertEqual((module["answered"], module["offered"]), (4, 5))
        self.assertIn("4/5", module["line"] or "")

        c2 = next(
            link
            for link in self.school.list_catchup_links(self.class_id)
            if link["live_slot"] == "C2"
        )
        self.token = c2["token"]
        questions = self.school.catchup_questions(self.token, self.students[0])
        self.assertEqual(len(questions), 1)
        self.assertFalse(questions[0]["answered"])

        client = self.app.test_client()
        html = self.sign_in(client, token=self.token)
        self.assertIn("0/1 completed", html)
        self.assertNotIn("4/5 completed", html)
        data = catchup_data(html)
        self.assertEqual(data["tabs"]["individual"], "0/1")
        self.assertEqual(data["tabs"]["group"], "0/0")
        self.assertEqual(data["tabs"]["formative"], "0/0")
        progress = P.catchup_session_progress(data["questions"])
        self.assertEqual(progress["line"], "0/1 completed")
        self.assertEqual(progress["tabs"], data["tabs"])

        key = questions[0]["question_key"]
        self.assertTrue(self.school.submit_catchup_answer(self.token, self.students[0], key, "A"))
        html = client.get(self.catchup_url(self.token) + "?play=1").get_data(as_text=True)
        self.assertIn("1/1 completed", html)
        data = catchup_data(html)
        self.assertEqual(data["tabs"]["individual"], "1/1")
        self.assertEqual(P.catchup_session_progress(data["questions"])["tabs"], data["tabs"])
        # Stored module totals are unchanged by the header fix itself; a
        # catch-up answer still adds one, which is the normal write path.
        module_after = self.school.student_module_participation(
            self.class_id, self.students[0], "M1"
        )
        self.assertEqual((module_after["answered"], module_after["offered"]), (5, 5))


if __name__ == "__main__":
    unittest.main()
