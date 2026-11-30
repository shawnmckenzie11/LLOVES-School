#!/usr/bin/env python3
"""MCK-567: catch-up whiteboard Submit returns re-read counts and goes home."""

from __future__ import annotations

import logging
import os
import sys
import tempfile
import unittest
from pathlib import Path

LMS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(LMS_DIR))
sys.path.insert(0, str(LMS_DIR.parent))
os.environ.pop("GOOGLE_CLIENT_ID", None)
os.environ.setdefault("ALLOW_DEV_VERIFICATION_CODE", "1")

from app import create_app  # noqa: E402
from catchup_session import establish_catchup_identity  # noqa: E402
from question_board import LOCKED_LINE, catchup_run_key  # noqa: E402


JSON_HEADERS = {
    "Accept": "application/json",
    "X-Requested-With": "XMLHttpRequest",
}

# Catch-up refresh fields must stay off the live whiteboard submit JSON.
CATCHUP_REFRESH_KEYS = (
    "line",
    "tabs",
    "answered",
    "offered",
    "complete",
    "home_url",
    "engagement",
    "group_engagement",
)


def _stroke(stroke_id: str, n: int = 4, salt: int = 0) -> list[dict]:
    """One finished stroke of ``n`` points inside the unit square."""
    points = []
    for i in range(n):
        x = ((i * 3 + salt) % 97) / 100
        y = ((i * 5 + 2 * salt) % 97) / 100
        pair = [round(x, 3), round(y, 3)]
        if points and points[-1] == pair:
            continue
        points.append(pair)
    return [
        {"type": "stroke_add", "id": stroke_id, "points": points},
        {"type": "stroke_end", "id": stroke_id},
    ]


class WhiteboardCatchupSubmitRefreshTests(unittest.TestCase):
    """Catch-up board /submit returns re-read counts; live submit is unchanged."""

    def setUp(self) -> None:
        logging.disable(logging.WARNING)
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.app = create_app(
            db_path=root / "lloves.sqlite", data_dir=root, testing=True
        )
        self.school = self.app.config["SCHOOL_DB"]
        self.client = self.app.test_client()
        self.school.activate_from_semester_json()
        self.teacher = self.school.register_staff("fixture-staff@example.com")
        offering = self.school.assign_course(
            teacher_user_id=int(self.teacher["id"]), ontario_code="MCR3U"
        )
        self.client.get("/auth/google?portal=staff")
        self.client.get(
            "/auth/google/callback?email=fixture-staff@example.com&name=T"
        )
        code = self.school.get_user_by_email("fixture-staff@example.com")[
            "verification_code"
        ]
        self.client.post("/verify-email", data={"code": code})
        created = self.client.post(
            "/api/staff/classes",
            json={
                "offering_id": int(offering["id"]),
                "days": "M/W/F",
                "time": "2:00pm",
                "codenames": ["Student 1", "Student 2"],
            },
        )
        self.class_id = int(created.get_json()["class"]["id"])
        live = self.school.start_live_class_session(
            self.class_id, int(self.teacher["id"]), is_test=True
        )
        self.session_id = int(live["id"])
        self.client.post(
            f"/api/live-sessions/{self.session_id}/teacher-state",
            json={"live_module": "M1", "live_slot": "C2", "stage": "round"},
        )
        self.school.game.begin_game(self.class_id)
        self.ids = []
        for name in ("Student 1", "Student 2"):
            row = self.school.game.find_student_by_codename(self.class_id, name)
            self.assertIsNotNone(row)
            self.ids.append(int(row["id"]))
            self.school.join_live_class_session(
                self.session_id, int(row["id"]), codename=name
            )
        self.prompts = [
            self._add_board("Board one"),
            self._add_board("Board two"),
        ]
        # A peer answers both live so the run records offered items.
        for prompt_id in self.prompts:
            self.school.append_question_board_ops(
                self.session_id, prompt_id, self.ids[1], _stroke("live", salt=prompt_id)
            )
            self.school.submit_question_board(
                self.session_id, prompt_id, self.ids[1], ""
            )
        self.school.end_live_class_session(
            self.session_id, record_participation=True
        )
        with self.school._lock:
            items = self.school.conn.execute(
                """
                SELECT id, question_key
                FROM participation_items
                WHERE class_id = ?
                ORDER BY id
                """,
                (self.class_id,),
            ).fetchall()
            link = self.school.conn.execute(
                "SELECT token, run_key FROM catchup_links WHERE class_id = ?",
                (self.class_id,),
            ).fetchone()
            self.school.conn.execute(
                """
                UPDATE participation_runs
                SET is_real = 1, discarded = 0, teacher_kind_set = 1
                WHERE class_id = ? AND run_key = ?
                """,
                (self.class_id, str(link["run_key"])),
            )
            self.school.conn.commit()
        self.items = [dict(row) for row in items]
        self.token = str(link["token"])
        self.run_key = str(link["run_key"])
        self.assertEqual(len(self.items), 2)

    def tearDown(self) -> None:
        logging.disable(logging.NOTSET)
        self.school.close()
        self.tmp.cleanup()

    def _add_board(self, text: str) -> int:
        """Publish one individual board question and return its prompt id."""
        rv = self.client.post(
            f"/api/staff/class/{self.class_id}/live-lessons/M1/C2/add-question",
            json={
                "type": "poll",
                "text": text,
                "page_number": 1,
                "stage": "round",
                "answer_with": "board",
                "save_to_bank": False,
            },
        )
        self.assertLess(rv.status_code, 400, rv.get_json())
        self.school.ensure_live_session_items(self.session_id)
        item = None
        for row in self.school.list_live_session_items(self.session_id):
            stored = row.get("item") if isinstance(row.get("item"), dict) else {}
            if str(stored.get("text") or "") == text:
                item = row
                break
        self.assertIsNotNone(item)
        published = self.school.publish_live_session_item(
            self.session_id, int(item["id"]), publish_mode="individual"
        )
        self.assertIsNotNone(published.get("prompt_id"))
        return int(published["prompt_id"])

    def _catchup_client(self):
        """Signed-in catch-up client for Student 1."""
        client = self.app.test_client()
        stamp = self.school.catchup_pin_stamp(self.class_id, self.ids[0])
        with client.session_transaction() as sess:
            establish_catchup_identity(
                sess, self.school, self.class_id, self.ids[0], stamp
            )
        return client

    def _ink(self, item_id: int, student_id: int, stroke_id: str, salt: int = 0) -> None:
        """Add catch-up ink on the solo board for this item."""
        board_run = catchup_run_key(self.run_key, int(item_id))
        self.school.boards.append_ops(
            board_run,
            f"solo:{int(student_id)}",
            owner=str(student_id),
            ops=_stroke(stroke_id, salt=salt),
        )

    def _submit(
        self,
        client,
        item_id: int,
        *,
        json_body: bool = True,
        headers: dict | None = None,
    ):
        """POST the catch-up board submit route."""
        url = f"/api/catchup/{self.token}/questions/{int(item_id)}/board/submit"
        if json_body:
            return client.post(url, json={"text": ""}, headers=headers or JSON_HEADERS)
        return client.post(
            url,
            data={"text": ""},
            headers=headers or {},
            follow_redirects=False,
        )

    def _assert_no_roster(self, blob: str) -> None:
        """JSON and HTML must not include roster labels."""
        self.assertNotIn("Student 1", blob)
        self.assertNotIn("Student 2", blob)
        self.assertNotIn("fixture-staff@example.com", blob)

    def test_submit_json_carries_updated_counts(self) -> None:
        """After board Submit, the JSON has counts re-read from the database."""
        client = self._catchup_client()
        first_id = int(self.items[0]["id"])
        self._ink(first_id, self.ids[0], "cu-one")
        first = self._submit(client, first_id)
        self.assertEqual(first.status_code, 200, first.get_json())
        body = first.get_json()
        self.assertTrue(body["ok"])
        self.assertTrue(body.get("editing_locked"))
        self.assertEqual(body["tabs"]["individual"], "1/2")
        self.assertEqual(body["tabs"]["group"], "0/0")
        self.assertEqual(body["tabs"]["formative"], "0/0")
        self.assertEqual(body["line"], "1/2 completed")
        self.assertEqual((body["answered"], body["offered"]), (1, 2))
        self.assertFalse(body["complete"])
        self.assertIn("/student/dashboard", body["home_url"])
        self.assertTrue(body.get("engagement"))
        self.assertIn("/", str(body.get("engagement")))
        self._assert_no_roster(first.get_data(as_text=True))

    def test_double_submit_does_not_change_counts(self) -> None:
        """A second board Submit stays locked and does not add points."""
        client = self._catchup_client()
        first_id = int(self.items[0]["id"])
        self._ink(first_id, self.ids[0], "cu-one")
        first = self._submit(client, first_id).get_json()
        second = self._submit(client, first_id)
        self.assertEqual(second.status_code, 409, second.get_json())
        self.assertEqual((second.get_json() or {}).get("error"), LOCKED_LINE)
        questions = self.school.catchup_questions(self.token, self.ids[0])
        from participation import catchup_session_progress

        progress = catchup_session_progress(questions)
        self.assertEqual(progress["tabs"], first["tabs"])
        self.assertEqual(progress["answered"], first["answered"])
        rows = self.school.conn.execute(
            "SELECT COUNT(*) FROM participation_answers WHERE student_id = ? AND source = 'catchup'",
            (self.ids[0],),
        ).fetchone()[0]
        self.assertEqual(int(rows), 1)

    def test_completion_json_returns_home_url(self) -> None:
        """Finishing the last board returns complete and home_url in JSON."""
        client = self._catchup_client()
        first_id = int(self.items[0]["id"])
        last_id = int(self.items[1]["id"])
        self._ink(first_id, self.ids[0], "cu-one")
        mid = self._submit(client, first_id).get_json()
        self.assertFalse(mid["complete"])

        self._ink(last_id, self.ids[0], "cu-two", salt=3)
        done = self._submit(client, last_id)
        body = done.get_json()
        self.assertEqual(done.status_code, 200, body)
        self.assertTrue(body["ok"])
        self.assertTrue(body["complete"])
        self.assertEqual(body["tabs"]["individual"], "2/2")
        self.assertEqual(body["line"], "2/2 completed")
        self.assertIn("/student/dashboard", body["home_url"])
        self._assert_no_roster(done.get_data(as_text=True))

    def test_html_post_of_last_question_redirects_home(self) -> None:
        """An HTML POST of the last remaining board goes to catch-up home."""
        client = self._catchup_client()
        first_id = int(self.items[0]["id"])
        last_id = int(self.items[1]["id"])
        self._ink(first_id, self.ids[0], "cu-one")
        mid = self._submit(client, first_id)
        self.assertEqual(mid.status_code, 200, mid.get_json())
        self._ink(last_id, self.ids[0], "cu-two", salt=3)
        html_post = self._submit(client, last_id, json_body=False)
        self.assertIn(html_post.status_code, (302, 303))
        self.assertIn("/student/dashboard", html_post.headers.get("Location") or "")

        home = client.get("/student/dashboard")
        self.assertEqual(home.status_code, 200)
        page = home.get_data(as_text=True)
        self.assertIn("sd-individual-engagement", page)
        self.assertIn("2/2", page)
        self.assertNotIn(
            "You're all caught up on catch-up questions for this link.", page
        )

    def test_live_whiteboard_submit_is_unchanged(self) -> None:
        """Live (non-catch-up) board Submit does not grow catch-up fields."""
        live = self.school.start_live_class_session(
            self.class_id, int(self.teacher["id"]), is_test=True
        )
        sid = int(live["id"])
        self.client.post(
            f"/api/live-sessions/{sid}/teacher-state",
            json={"live_module": "M1", "live_slot": "C3", "stage": "round"},
        )
        self.session_id = sid
        self.school.join_live_class_session(
            sid, self.ids[0], codename="Student 1"
        )
        prompt_id = self._add_board("Live board only")
        self.school.append_question_board_ops(
            sid, prompt_id, self.ids[0], _stroke("live-only")
        )
        attendee = self.school.get_live_session_attendee(sid, self.ids[0])
        self.assertIsNotNone(attendee)
        phone = self.app.test_client()
        phone.environ_base["HTTP_X_STUDENT_VISIT_TOKEN"] = str(
            attendee["visit_token"]
        )
        sent = phone.post(
            f"/api/student/question-board/{prompt_id}/submit",
            json={"text": ""},
            headers=JSON_HEADERS,
        )
        self.assertEqual(sent.status_code, 200, sent.get_json())
        body = sent.get_json() or {}
        self.assertTrue(body.get("ok"))
        self.assertTrue(body.get("editing_locked"))
        self.assertIn("status_line", body)
        for key in CATCHUP_REFRESH_KEYS:
            self.assertNotIn(key, body)
        self._assert_no_roster(sent.get_data(as_text=True))

    def test_client_paints_returned_values_and_live_handler_stays_put(self) -> None:
        """Catch-up listens for the board event; the live handler is unchanged."""
        catchup = (LMS_DIR / "static" / "catchup.js").read_text()
        self.assertIn('window.addEventListener("lloves-question-board-submitted"', catchup)
        self.assertIn("paintCatchupProgress(payload)", catchup)
        self.assertIn("payload.complete && payload.home_url", catchup)
        self.assertNotIn("++", catchup.split("paintCatchupProgress")[1].split("mountCatchup")[0])

        board_ui = (LMS_DIR / "static" / "question_board_ui.js").read_text()
        self.assertIn("detail: { promptId, payload }", board_ui)
        self.assertIn('data-qboard-catchup', board_ui.split("lloves-question-board-submitted")[0][-800:])

        portal = (LMS_DIR / "static" / "student-portal.js").read_text()
        handler = portal.split('window.addEventListener("lloves-question-board-submitted"')[1]
        self.assertIn("paintLifecycleQuestionStack(lastStudentPayload)", handler.split("});")[0])
        self.assertNotIn("paintCatchupProgress", handler.split("});")[0])
        self.assertNotIn("home_url", handler.split("});")[0])


if __name__ == "__main__":
    unittest.main()
