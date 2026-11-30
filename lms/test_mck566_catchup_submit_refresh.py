#!/usr/bin/env python3
"""MCK-566: catch-up Submit returns re-read counts and goes home when done."""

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

from test_participation_mck198 import (  # noqa: E402
    Base,
    catchup_data,
)


JSON_HEADERS = {
    "Accept": "application/json",
    "X-Requested-With": "XMLHttpRequest",
}


class CatchupSubmitRefreshTests(Base):
    """Submit JSON carries re-read counts; finishing returns to catch-up home."""

    def setUp(self) -> None:
        super().setUp()
        self.run_class("M1", "C1", individual=2, group=0, answers={}, ensure_data_indices=(0, 1))
        self.token = self.school.list_catchup_links(self.class_id)[0]["token"]
        self.school.set_student_pin(self.class_id, self.students[0], "4321")

    def _open_questions(self, unanswered: int = 2) -> tuple:
        client = self.app.test_client()
        html = self.sign_in(client)
        data = catchup_data(html)
        open_keys = [q["question_key"] for q in data["questions"] if not q.get("answered")]
        self.assertGreaterEqual(len(open_keys), unanswered)
        return client, data, open_keys

    def _post_json(self, client, question_key: str, answer: str = "A"):
        return client.post(
            self.catchup_url(self.token) + "?play=1",
            data={"question_key": question_key, "answer": answer},
            headers=JSON_HEADERS,
        )

    def test_submit_json_carries_updated_counts(self) -> None:
        """After Submit, the JSON has counts re-read from the database."""
        client, data, keys = self._open_questions(2)
        self.assertEqual(data["tabs"]["individual"], "0/2")
        first = self._post_json(client, keys[0])
        self.assertEqual(first.status_code, 200)
        body = first.get_json()
        self.assertTrue(body["ok"])
        self.assertEqual(body["tabs"]["individual"], "1/2")
        self.assertEqual(body["tabs"]["group"], "0/0")
        self.assertEqual(body["tabs"]["formative"], "0/0")
        self.assertEqual(body["line"], "1/2 completed")
        self.assertEqual((body["answered"], body["offered"]), (1, 2))
        self.assertFalse(body["complete"])
        self.assertIn("/student/dashboard", body["home_url"])
        self.assertTrue(body.get("engagement"))
        self.assertIn("/", str(body.get("engagement")))
        # The JSON is counts and routes only: no roster names.
        blob = first.get_data(as_text=True)
        self.assertNotIn("Avalanche", blob)
        self.assertNotIn("Ava", blob)
        self.assertNotIn("Ben", blob)

    def test_double_submit_returns_the_same_counts(self) -> None:
        """A second POST of the same answer re-reads the same counts."""
        client, _data, keys = self._open_questions(2)
        first = self._post_json(client, keys[0]).get_json()
        second = self._post_json(client, keys[0]).get_json()
        self.assertEqual(second["tabs"], first["tabs"])
        self.assertEqual(second["line"], first["line"])
        self.assertEqual(second["answered"], first["answered"])
        self.assertEqual(second["offered"], first["offered"])
        self.assertEqual(second["engagement"], first["engagement"])
        self.assertEqual(second["group_engagement"], first["group_engagement"])
        self.assertFalse(second["complete"])
        rows = self.school.conn.execute(
            "SELECT COUNT(*) FROM participation_answers WHERE student_id = ? AND source = 'catchup'",
            (self.students[0],),
        ).fetchone()[0]
        self.assertEqual(int(rows), 1)

    def test_completion_redirects_to_catchup_home(self) -> None:
        """Finishing the last question returns the student to catch-up home."""
        client, _data, keys = self._open_questions(2)
        mid = self._post_json(client, keys[0]).get_json()
        self.assertFalse(mid["complete"])

        done = self._post_json(client, keys[1])
        body = done.get_json()
        self.assertTrue(body["ok"])
        self.assertTrue(body["complete"])
        self.assertEqual(body["tabs"]["individual"], "2/2")
        self.assertEqual(body["line"], "2/2 completed")
        self.assertIn("/student/dashboard", body["home_url"])

        html_post = client.post(
            self.catchup_url(self.token) + "?play=1",
            data={"question_key": keys[1], "answer": "A"},
            follow_redirects=False,
        )
        self.assertIn(html_post.status_code, (302, 303))
        self.assertIn("/student/dashboard", html_post.headers.get("Location") or "")

        home = client.get("/student/dashboard")
        self.assertEqual(home.status_code, 200)
        page = home.get_data(as_text=True)
        self.assertIn("sd-individual-engagement", page)
        self.assertNotIn("You're all caught up on catch-up questions for this link.", page)


if __name__ == "__main__":
    unittest.main()
