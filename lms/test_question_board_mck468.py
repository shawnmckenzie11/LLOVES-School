#!/usr/bin/env python3
"""MCK-468: submit docking, group gate, catch-up credit, feedback, submissions.

Synthetic roster labels only. Assertions do not print names, emails, or join codes.
"""

from __future__ import annotations

import json
import logging
import os
import sys
import tempfile
import unittest
from pathlib import Path

LMS_DIR = Path(__file__).resolve().parent
REPO_ROOT = LMS_DIR.parent
sys.path.insert(0, str(LMS_DIR))
sys.path.insert(0, str(REPO_ROOT))

os.environ.pop("GOOGLE_CLIENT_ID", None)
os.environ.setdefault("ALLOW_DEV_VERIFICATION_CODE", "1")

from app import create_app  # noqa: E402
from participation_weight import participation_fraction  # noqa: E402


def _equation(eq_id: str = "eq-a", *, latex: str = r"a+b") -> list[dict]:
    """One visible equation on the board.

    Args:
        eq_id: Client equation id.
        latex: Non-empty math text.
    """
    return [{"type": "equation_upsert", "id": eq_id, "latex": latex, "x": 0.25, "y": 0.35}]


def _stroke(stroke_id: str, salt: int = 0) -> list[dict]:
    """One finished stroke inside the unit square.

    Args:
        stroke_id: Client stroke id.
        salt: Shifts the polyline so two strokes are not identical.
    """
    points = []
    for i in range(4):
        points.append([round(((i * 3 + salt) % 90) / 100, 3), round(((i * 5 + salt) % 90) / 100, 3)])
    return [
        {"type": "stroke_add", "id": stroke_id, "points": points},
        {"type": "stroke_end", "id": stroke_id},
    ]


class QuestionBoardFollowupTests(unittest.TestCase):
    """The five follow-ups on the existing question-board path."""

    def setUp(self) -> None:
        """One staff fixture, three synthetic students, a test live class."""
        logging.disable(logging.WARNING)
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.app = create_app(db_path=root / "lloves.sqlite", data_dir=root, testing=True)
        self.school = self.app.config["SCHOOL_DB"]
        self.client = self.app.test_client()
        self.school.activate_from_semester_json()
        self.teacher = self.school.register_staff("fixture-staff@example.com")
        offering = self.school.assign_course(
            teacher_user_id=int(self.teacher["id"]), ontario_code="MCR3U"
        )
        self.client.get("/auth/google?portal=staff")
        self.client.get("/auth/google/callback?email=fixture-staff@example.com&name=T")
        code = self.school.get_user_by_email("fixture-staff@example.com")["verification_code"]
        self.client.post("/verify-email", data={"code": code})
        created = self.client.post(
            "/api/staff/classes",
            json={
                "offering_id": int(offering["id"]),
                "days": "M/W/F",
                "time": "2:00pm",
                "codenames": ["S1", "S2", "S3"],
            },
        )
        self.class_id = int(created.get_json()["class"]["id"])
        live = self.school.start_live_class_session(
            self.class_id, int(self.teacher["id"]), is_test=True
        )
        self.session_id = int(live["id"])
        self.client.post(
            f"/api/live-sessions/{self.session_id}/teacher-state",
            json={"live_module": "M1", "live_slot": "C2", "stage": "round", "page_number": 1},
        )
        self.school.game.begin_game(self.class_id)
        self.ids = []
        for codename in ("S1", "S2", "S3"):
            row = self.school.game.find_student_by_codename(self.class_id, codename)
            self.assertIsNotNone(row)
            self.ids.append(int(row["id"]))
            self.school.join_live_class_session(self.session_id, int(row["id"]), codename=codename)
        self.school.setup_live_session_groups(
            self.session_id,
            n_teams=2,
            mode="manual",
            present_ids=self.ids,
            assignments=[
                {"student_id": self.ids[0], "team_index": 0},
                {"student_id": self.ids[1], "team_index": 0},
                {"student_id": self.ids[2], "team_index": 1},
            ],
        )
        self.school.set_live_session_teacher_state(
            self.session_id, groups_configured=True, run_as_group=True
        )

    def tearDown(self) -> None:
        """Close the temp database."""
        logging.disable(logging.NOTSET)
        self.school.close()
        self.tmp.cleanup()

    def _add(self, text: str, *, group: bool = False) -> tuple[int, int]:
        """Publish a board poll and return ``(prompt id, live item id)``.

        Args:
            text: Stem.
            group: One shared team board.
        """
        body = {
            "type": "poll",
            "text": text,
            "page_number": 1,
            "stage": "round",
            "answer_with": "board",
            "save_to_bank": False,
        }
        if group:
            body["live_response_mode"] = "group"
        rv = self.client.post(
            f"/api/staff/class/{self.class_id}/live-lessons/M1/C2/add-question",
            json=body,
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
            self.session_id,
            int(item["id"]),
            publish_mode="group_shared" if group else "individual",
        )
        self.assertIsNotNone(published.get("prompt_id"))
        return int(published["prompt_id"]), int(item["id"])

    def _cell(self, student_id: int) -> dict:
        """Participation cell for one student in M1."""
        data = self.school.class_participation(self.class_id, include_test_students=True)
        match = next(row for row in data["students"] if row["student_id"] == student_id)
        return match["modules"]["M1"]

    def test_group_submit_stays_shut_until_each_member_or_a_skip(self) -> None:
        """One teammate's ink does not unlock Submit. Skip does."""
        prompt_id, item_id = self._add("Board gate", group=True)
        self.school.append_question_board_ops(
            self.session_id, prompt_id, self.ids[0], _stroke("only-one")
        )
        with self.assertRaises(Exception) as caught:
            self.school.submit_question_board(self.session_id, prompt_id, self.ids[0], "")
        self.assertEqual(getattr(caught.exception, "status", 0), 409)
        phone = self.school.read_student_question_board(self.session_id, prompt_id, self.ids[0])
        self.assertFalse(phone["submit_ready"])
        dash = self.school.question_dashboard(self.session_id, prompt_id)
        waiting_ids = [
            int(row["student_id"])
            for tile in dash["tiles"]
            for row in tile.get("question_waits") or []
            if not row.get("skipped")
        ]
        self.assertIn(self.ids[1], waiting_ids)
        skipped = self.school.skip_question_for_student(self.session_id, item_id, self.ids[1])
        self.assertFalse(skipped["repeated"])
        phone = self.school.read_student_question_board(self.session_id, prompt_id, self.ids[0])
        self.assertTrue(phone["submit_ready"])
        sent = self.school.submit_question_board(self.session_id, prompt_id, self.ids[0], "")
        self.assertTrue(sent["ok"])
        self.assertTrue(sent["group"])

    def test_catchup_board_records_one_of_one(self) -> None:
        """A ~cu board submit is 1/1 once the question has a live answer.

        The stored prompt kind is share, so the deck used to give the
        question weight 0 and the catch-up row never entered the fraction.
        """
        prompt_id, _item_id = self._add("Board credit")
        self.school.append_question_board_ops(
            self.session_id, prompt_id, self.ids[0], _stroke("live")
        )
        self.school.submit_question_board(self.session_id, prompt_id, self.ids[0], "")
        self.school.end_live_class_session(self.session_id, record_participation=True)
        with self.school._lock:
            live = self.school.conn.execute(
                """
                SELECT question_key, answer_json FROM participation_answers
                WHERE class_id = ? AND student_id = ? AND source = 'live'
                """,
                (self.class_id, self.ids[0]),
            ).fetchone()
            part = self.school.conn.execute(
                """
                SELECT id FROM participation_items
                WHERE class_id = ? AND question_key = ?
                """,
                (self.class_id, live["question_key"]),
            ).fetchone()
            link = self.school.conn.execute(
                "SELECT token, run_key FROM catchup_links WHERE class_id = ?",
                (self.class_id,),
            ).fetchone()
        with self.school._lock:
            self.school.conn.execute(
                """
                UPDATE participation_runs
                SET is_real = 1, discarded = 0, teacher_kind_set = 1
                WHERE class_id = ? AND run_key = ?
                """,
                (self.class_id, str(link["run_key"])),
            )
            self.school.conn.commit()
        run_key = f"{link['run_key']}~cu~q{int(part['id'])}"
        self.school.boards.append_ops(
            run_key,
            f"solo:{self.ids[1]}",
            owner=str(self.ids[1]),
            ops=_stroke("cu"),
        )
        from catchup_session import establish_catchup_identity

        phone = self.app.test_client()
        stamp = self.school.catchup_pin_stamp(self.class_id, self.ids[1])
        with phone.session_transaction() as sess:
            establish_catchup_identity(sess, self.school, self.class_id, self.ids[1], stamp)
        submitted = phone.post(
            f"/api/catchup/{link['token']}/questions/{int(part['id'])}/board/submit",
            json={"text": ""},
        )
        self.assertEqual(submitted.status_code, 200, submitted.get_json())
        caught = self._cell(self.ids[1])
        self.assertEqual(
            participation_fraction(caught["answered"], caught["offered"]),
            "1/1",
        )
        live_cell = self._cell(self.ids[0])
        self.assertEqual(
            participation_fraction(live_cell["answered"], live_cell["offered"]),
            "1/1",
        )
        with self.school._lock:
            stored = self.school.conn.execute(
                """
                SELECT source FROM participation_answers
                WHERE class_id = ? AND student_id = ? AND question_key = ?
                """,
                (self.class_id, self.ids[1], live["question_key"]),
            ).fetchone()
        self.assertEqual(stored["source"], "catchup")

    def test_teacher_note_sits_on_the_copy_and_the_student_card(self) -> None:
        """Feedback is text on the compact copy, for one student or one team."""
        prompt_id, _item_id = self._add("Board note")
        self.school.append_question_board_ops(
            self.session_id, prompt_id, self.ids[0], _stroke("ink")
        )
        self.school.submit_question_board(self.session_id, prompt_id, self.ids[0], "")
        key = f"solo:{self.ids[0]}"
        saved = self.client.post(
            f"/api/live-sessions/{self.session_id}/questions/{prompt_id}/boards/{key}/note",
            json={"text": "Look at the intercept."},
        )
        self.assertEqual(saved.status_code, 200, saved.get_json())
        phone = self.school.read_student_question_board(self.session_id, prompt_id, self.ids[0])
        self.assertEqual(phone["feedback"], "Look at the intercept.")
        from question_board import student_live_feedback

        self.assertEqual(
            student_live_feedback(self.school, self.session_id, prompt_id, self.ids[0]),
            "Look at the intercept.",
        )
        state = self.school.student_live_items_payload(self.session_id, self.ids[0])
        prompt_ids = [
            int((row.get("prompt") or {}).get("id") or 0)
            for row in (state.get("live_items") or [])
        ]
        self.assertIn(prompt_id, prompt_ids)
        cards = [
            row
            for row in state.get("live_items") or []
            if int((row.get("prompt") or {}).get("id") or 0) == prompt_id
        ]
        self.assertEqual(cards[0].get("board_feedback"), "Look at the intercept.")
        other = self.school.read_student_question_board(self.session_id, prompt_id, self.ids[2])
        self.assertEqual(other.get("feedback") or "", "")

    def test_lesson_slides_dashboard_reads_the_copy_and_saves_a_note(self) -> None:
        """Catch-up submissions are the same gallery, and a note sticks."""
        prompt_id, _item_id = self._add("Board archive")
        self.school.append_question_board_ops(
            self.session_id, prompt_id, self.ids[0], _stroke("kept")
        )
        self.school.submit_question_board(self.session_id, prompt_id, self.ids[0], "")
        self.school.end_live_class_session(self.session_id, record_participation=True)
        with self.school._lock:
            live = self.school.conn.execute(
                """
                SELECT question_key, answer_json FROM participation_answers
                WHERE class_id = ? AND student_id = ? AND source = 'live'
                """,
                (self.class_id, self.ids[0]),
            ).fetchone()
            part = self.school.conn.execute(
                "SELECT id FROM participation_items WHERE class_id = ? AND question_key = ?",
                (self.class_id, live["question_key"]),
            ).fetchone()
            link = self.school.conn.execute(
                "SELECT token, run_key FROM catchup_links WHERE class_id = ?",
                (self.class_id,),
            ).fetchone()
        run_key = f"{link['run_key']}~cu~q{int(part['id'])}"
        self.school.boards.append_ops(
            run_key,
            f"solo:{self.ids[2]}",
            owner=str(self.ids[2]),
            ops=_stroke("later"),
        )
        from catchup_session import establish_catchup_identity

        phone = self.app.test_client()
        stamp = self.school.catchup_pin_stamp(self.class_id, self.ids[2])
        with phone.session_transaction() as sess:
            establish_catchup_identity(sess, self.school, self.class_id, self.ids[2], stamp)
        submitted = phone.post(
            f"/api/catchup/{link['token']}/questions/{int(part['id'])}/board/submit",
            json={"text": ""},
        )
        self.assertEqual(submitted.status_code, 200, submitted.get_json())
        gallery = self.client.get(
            f"/api/classes/{self.class_id}/lesson-slides/boards"
            f"?run_key={link['run_key']}&question_key={live['question_key']}"
        )
        self.assertEqual(gallery.status_code, 200, gallery.get_json())
        body = gallery.get_json()
        self.assertTrue(body["visible"])
        self.assertTrue(body["read_only"])
        sources = {str(tile.get("source") or "") for tile in body["tiles"]}
        self.assertIn("live", sources)
        self.assertIn("catchup", sources)
        catch = next(tile for tile in body["tiles"] if tile.get("source") == "catchup")
        strokes = (catch.get("canvas_view") or {}).get("strokes") or []
        self.assertTrue(strokes)
        noted = self.client.post(
            f"/api/classes/{self.class_id}/lesson-slides/boards/{catch['board_key']}",
            json={"text": "Finish the last step."},
        )
        self.assertEqual(noted.status_code, 200, noted.get_json())
        again = self.client.get(
            f"/api/classes/{self.class_id}/lesson-slides/boards/{catch['board_key']}"
        )
        self.assertEqual(again.status_code, 200)
        self.assertEqual(again.get_json().get("feedback"), "Finish the last step.")

    def test_pages_reuse_the_dock_skip_and_gallery(self) -> None:
        """Submit docks, Skip is the existing button, Lesson Slides mounts the gallery."""
        portal = (LMS_DIR / "static" / "student-portal.js").read_text(encoding="utf-8")
        board = (LMS_DIR / "static" / "question_board_ui.js").read_text(encoding="utf-8")
        slides = (LMS_DIR / "static" / "staff_lesson_slides.js").read_text(encoding="utf-8")
        self.assertIn("lloves-question-board-submitted", portal)
        self.assertIn('kind: "question"', portal)
        self.assertIn("boardFeedbackHtml", portal)
        self.assertIn("submit_ready", board)
        self.assertIn("dataset.questionSkip", board)
        self.assertIn("Skip for this question", board)
        self.assertIn("mountTeacherGrid", board)
        self.assertNotIn("ls-submissions", slides)
        self.assertNotIn("openSubmissionDialog", slides)

    def test_explore_syw_column_opens_the_shared_panel(self) -> None:
        """MCK-554: Explore SYW header and cell open the shared panel.

        Runs ``openExplore`` in node with a small fake DOM: the SYW header
        tooltip is exact, a header click starts at the first student, a cell
        click opens that student, and Back to Explore returns to the grid.
        Lesson Slides no longer wires a Submissions button.
        """
        import shutil
        import subprocess

        node = shutil.which("node")
        if not node:
            self.skipTest("node is required")
        result = subprocess.run(
            [
                node,
                str(LMS_DIR / "fixtures" / "explore_syw_panel_check.mjs"),
                str(LMS_DIR / "fixtures" / "fake_dom.mjs"),
                str(LMS_DIR / "static" / "staff_lesson_explore.js"),
                str(LMS_DIR / "static" / "staff_lesson_slides.js"),
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
        self.assertTrue(result.stdout.startswith("ok"), result.stdout)
        rule = next(
            r for r in self.app.url_map.iter_rules()
            if r.rule == "/api/classes/<int:class_id>/lesson-slides/boards/<path:gallery_key>"
        )
        self.assertIn("POST", rule.methods)


    def _fraction(self, student_id: int) -> str:
        """Participation fraction for one student in M1.

        A missing module is an em dash. That is not 0/1.

        Args:
            student_id: Roster id.
        """
        data = self.school.class_participation(
            self.class_id, include_test_students=True
        )
        match = next(row for row in data["students"] if row["student_id"] == student_id)
        cell = (match.get("modules") or {}).get("M1")
        if not cell:
            return "—"
        return participation_fraction(cell["answered"], cell["offered"])

    def _mark_real(self) -> str:
        """Count this ended test run on the participation tab.

        Returns:
            The participation run key.
        """
        with self.school._lock:
            link = self.school.conn.execute(
                "SELECT run_key FROM catchup_links WHERE class_id = ?",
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
        return str(link["run_key"])

    def test_group_board_is_not_an_individual_zero(self) -> None:
        """A group board does not show 0/1 for the submitter or a skip.

        The board weight is for an individual poll. A group board stays
        out of that numerator and that denominator.
        """
        prompt_id, item_id = self._add("Group board credit", group=True)
        self.school.skip_question_for_student(self.session_id, item_id, self.ids[1])
        self.school.append_question_board_ops(
            self.session_id, prompt_id, self.ids[0], _stroke("group-live")
        )
        sent = self.school.submit_question_board(self.session_id, prompt_id, self.ids[0], "")
        self.assertTrue(sent["ok"])
        self.school.end_live_class_session(self.session_id, record_participation=True)
        self._mark_real()
        self.assertNotEqual(self._fraction(self.ids[0]), "0/1")
        self.assertNotEqual(self._fraction(self.ids[1]), "0/1")
        with self.school._lock:
            live = self.school.conn.execute(
                """
                SELECT student_id FROM participation_answers
                WHERE class_id = ? AND source = 'live'
                """,
                (self.class_id,),
            ).fetchall()
        live_ids = {int(row["student_id"]) for row in live}
        self.assertIn(self.ids[0], live_ids)
        self.assertNotIn(self.ids[1], live_ids)

    def test_skipped_teammate_catchup_is_one_of_one(self) -> None:
        """A skip is not a live answer. Catch-up then counts 1/1."""
        prompt_id, item_id = self._add("Skipped board", group=True)
        self.school.skip_question_for_student(self.session_id, item_id, self.ids[1])
        self.school.append_question_board_ops(
            self.session_id, prompt_id, self.ids[0], _stroke("team-ink")
        )
        self.school.submit_question_board(self.session_id, prompt_id, self.ids[0], "")
        self.school.end_live_class_session(self.session_id, record_participation=True)
        run_key = self._mark_real()
        with self.school._lock:
            part = self.school.conn.execute(
                """
                SELECT id, question_key FROM participation_items
                WHERE class_id = ? AND run_key = ?
                """,
                (self.class_id, run_key),
            ).fetchone()
            link = self.school.conn.execute(
                "SELECT token FROM catchup_links WHERE class_id = ?",
                (self.class_id,),
            ).fetchone()
        self.assertNotEqual(self._fraction(self.ids[0]), "0/1")
        self.assertNotEqual(self._fraction(self.ids[1]), "0/1")
        board_run = f"{run_key}~cu~q{int(part['id'])}"
        self.school.boards.append_ops(
            board_run,
            f"solo:{self.ids[1]}",
            owner=str(self.ids[1]),
            ops=_stroke("alone"),
        )
        from catchup_session import establish_catchup_identity

        phone = self.app.test_client()
        stamp = self.school.catchup_pin_stamp(self.class_id, self.ids[1])
        with phone.session_transaction() as sess:
            establish_catchup_identity(sess, self.school, self.class_id, self.ids[1], stamp)
        submitted = phone.post(
            f"/api/catchup/{link['token']}/questions/{int(part['id'])}/board/submit",
            json={"text": ""},
        )
        self.assertEqual(submitted.status_code, 200, submitted.get_json())
        self.assertEqual(self._fraction(self.ids[1]), "1/1")
        self.assertNotEqual(self._fraction(self.ids[0]), "0/1")
        with self.school._lock:
            stored = self.school.conn.execute(
                """
                SELECT source FROM participation_answers
                WHERE class_id = ? AND student_id = ? AND question_key = ?
                """,
                (self.class_id, self.ids[1], part["question_key"]),
            ).fetchone()
        self.assertEqual(stored["source"], "catchup")

    def test_left_teammate_does_not_block_group_submit(self) -> None:
        """A teammate who has left is not a reason Submit stays shut."""
        prompt_id, _item_id = self._add("Left teammate", group=True)
        self.school.append_question_board_ops(
            self.session_id, prompt_id, self.ids[0], _stroke("still-here")
        )
        with self.school._lock:
            self.school.conn.execute(
                """
                UPDATE live_session_attendees
                SET left_at = '2026-11-10T12:00:00'
                WHERE live_session_id = ? AND student_id = ?
                """,
                (self.session_id, self.ids[1]),
            )
            self.school.conn.commit()
        phone = self.school.read_student_question_board(
            self.session_id, prompt_id, self.ids[0]
        )
        self.assertTrue(phone["submit_ready"])
        sent = self.school.submit_question_board(
            self.session_id, prompt_id, self.ids[0], ""
        )
        self.assertTrue(sent["ok"])

    def test_lesson_slides_boards_stay_dark_without_the_whiteboard_flags(self) -> None:
        """The Lesson Slides board routes use the same gate as a live note."""
        from features import set_feature_override

        teacher_id = int(self.teacher["id"])
        set_feature_override(self.school, teacher_id, "whiteboard", False)
        set_feature_override(self.school, teacher_id, "whiteboard_submit", False)
        listing = self.client.get(
            f"/api/classes/{self.class_id}/lesson-slides/boards"
        )
        self.assertEqual(listing.status_code, 404)
        one = self.client.get(
            f"/api/classes/{self.class_id}/lesson-slides/boards/solo:1"
        )
        self.assertEqual(one.status_code, 404)
        note = self.client.post(
            f"/api/classes/{self.class_id}/lesson-slides/boards/solo:1",
            json={"text": "A note"},
        )
        self.assertEqual(note.status_code, 404)

    def _offered(self, student_id: int) -> int:
        """Offered count on the M1 participation cell.

        A missing module is zero. That is the em dash, not 0/1.

        Args:
            student_id: Roster id.
        """
        data = self.school.class_participation(
            self.class_id, include_test_students=True
        )
        match = next(row for row in data["students"] if row["student_id"] == student_id)
        cell = (match.get("modules") or {}).get("M1")
        if not cell:
            return 0
        return int(cell["offered"])

    def _publish_mc(self, text: str) -> int:
        """Publish an individual multiple-choice question.

        Args:
            text: Stem.

        Returns:
            The live item id.
        """
        rv = self.client.post(
            f"/api/staff/class/{self.class_id}/live-lessons/M1/C2/add-question",
            json={
                "type": "mc",
                "text": text,
                "page_number": 1,
                "stage": "round",
                "options": ["A", "B", "C", "D"],
                "correct_index": 0,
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
        self.school.publish_live_session_item(
            self.session_id, int(item["id"]), publish_mode="individual"
        )
        return int(item["id"])

    def test_unanswered_individual_board_stays_unoffered(self) -> None:
        """An individual board nobody answered is not 0/1."""
        self._add("Unanswered board")
        self.school.end_live_class_session(self.session_id, record_participation=True)
        self._mark_real()
        with self.school._lock:
            answers = self.school.conn.execute(
                "SELECT COUNT(*) AS n FROM participation_answers WHERE class_id = ?",
                (self.class_id,),
            ).fetchone()
        self.assertEqual(int(answers["n"]), 0)
        self.assertEqual(self._offered(self.ids[0]), 0)
        self.assertEqual(self._fraction(self.ids[0]), "—")

    def test_unanswered_mc_stays_unoffered(self) -> None:
        """An individual multiple-choice question nobody answered is not 0/1."""
        self._publish_mc("Unanswered choice")
        self.school.end_live_class_session(self.session_id, record_participation=True)
        self._mark_real()
        with self.school._lock:
            answers = self.school.conn.execute(
                "SELECT COUNT(*) AS n FROM participation_answers WHERE class_id = ?",
                (self.class_id,),
            ).fetchone()
        self.assertEqual(int(answers["n"]), 0)
        self.assertEqual(self._offered(self.ids[0]), 0)
        self.assertEqual(self._fraction(self.ids[0]), "—")

    def test_left_teammate_catchup_is_one_of_one(self) -> None:
        """A teammate who has left inherits no live answer and catch-up is 1/1."""
        prompt_id, _item_id = self._add("Left board", group=True)
        self.school.append_question_board_ops(
            self.session_id, prompt_id, self.ids[0], _stroke("present-ink")
        )
        with self.school._lock:
            self.school.conn.execute(
                """
                UPDATE live_session_attendees
                SET left_at = '2026-11-10T12:00:00'
                WHERE live_session_id = ? AND student_id = ?
                """,
                (self.session_id, self.ids[1]),
            )
            self.school.conn.commit()
        sent = self.school.submit_question_board(
            self.session_id, prompt_id, self.ids[0], ""
        )
        self.assertTrue(sent["ok"])
        with self.school._lock:
            live_now = self.school.conn.execute(
                """
                SELECT student_id FROM live_session_responses
                WHERE prompt_id = ? AND student_id = ?
                """,
                (prompt_id, self.ids[1]),
            ).fetchone()
        self.assertIsNone(live_now)
        self.school.end_live_class_session(self.session_id, record_participation=True)
        run_key = self._mark_real()
        with self.school._lock:
            part = self.school.conn.execute(
                """
                SELECT id, question_key FROM participation_items
                WHERE class_id = ? AND run_key = ?
                """,
                (self.class_id, run_key),
            ).fetchone()
            copied = self.school.conn.execute(
                """
                SELECT source FROM participation_answers
                WHERE class_id = ? AND student_id = ? AND question_key = ?
                """,
                (self.class_id, self.ids[1], part["question_key"]),
            ).fetchone()
            link = self.school.conn.execute(
                "SELECT token FROM catchup_links WHERE class_id = ?",
                (self.class_id,),
            ).fetchone()
        self.assertIsNone(copied)
        board_run = f"{run_key}~cu~q{int(part['id'])}"
        self.school.boards.append_ops(
            board_run,
            f"solo:{self.ids[1]}",
            owner=str(self.ids[1]),
            ops=_stroke("came-back"),
        )
        from catchup_session import establish_catchup_identity

        phone = self.app.test_client()
        stamp = self.school.catchup_pin_stamp(self.class_id, self.ids[1])
        with phone.session_transaction() as sess:
            establish_catchup_identity(sess, self.school, self.class_id, self.ids[1], stamp)
        submitted = phone.post(
            f"/api/catchup/{link['token']}/questions/{int(part['id'])}/board/submit",
            json={"text": ""},
        )
        self.assertEqual(submitted.status_code, 200, submitted.get_json())
        self.assertEqual(self._fraction(self.ids[1]), "1/1")
        self.assertNotEqual(self._fraction(self.ids[0]), "0/1")

    def test_group_submit_unlocks_when_teammate_added_only_equation(self) -> None:
        """A teammate who only inserts an equation counts toward the Submit gate (MCK-611)."""
        prompt_id, _item_id = self._add("Equation gate", group=True)
        self.school.append_question_board_ops(
            self.session_id, prompt_id, self.ids[0], _stroke("stroke-a")
        )
        self.school.append_question_board_ops(
            self.session_id, prompt_id, self.ids[1], _equation("eq-b")
        )
        phone = self.school.read_student_question_board(self.session_id, prompt_id, self.ids[0])
        self.assertTrue(phone["submit_ready"])
        sent = self.school.submit_question_board(self.session_id, prompt_id, self.ids[0], "")
        self.assertTrue(sent["ok"])
        earned = self.school.conn.execute(
            """
            SELECT earned FROM group_engagement
            WHERE student_id = ? AND question_key != ''
            """,
            (self.ids[1],),
        ).fetchall()
        self.assertTrue(any(int(row["earned"]) == 1 for row in earned))

    def test_solo_equation_ops_award_board_poll_credit(self) -> None:
        """An equation-only solo board note counts as a contribution (MCK-611)."""
        prompt_id, _item_id = self._add("Equation credit")
        self.school.append_question_board_ops(
            self.session_id, prompt_id, self.ids[0], _equation()
        )
        row = self.school.conn.execute(
            """
            SELECT completed FROM board_poll_credit
            WHERE prompt_id = ? AND student_id = ?
            """,
            (prompt_id, self.ids[0]),
        ).fetchone()
        self.assertIsNotNone(row)
        self.assertEqual(int(row["completed"]), 1)


    def test_live_solo_submit_equation_only_no_strokes(self) -> None:
        """Equation-only solo boards submit and keep 1/1 credit (MCK-611 QA)."""
        prompt_id, _item_id = self._add("Equation solo submit")
        self.school.append_question_board_ops(
            self.session_id, prompt_id, self.ids[0], _equation()
        )
        sent = self.school.submit_question_board(self.session_id, prompt_id, self.ids[0], "")
        self.assertTrue(sent["ok"])
        self.school.end_live_class_session(self.session_id, record_participation=True)
        self._mark_real()
        self.assertEqual(self._fraction(self.ids[0]), "1/1")

    def test_live_group_submit_equation_only_no_strokes(self) -> None:
        """Equation-only teammate ink lets Submit succeed without strokes (MCK-611 QA)."""
        prompt_id, _item_id = self._add("Equation group submit", group=True)
        self.school.append_question_board_ops(
            self.session_id, prompt_id, self.ids[0], _equation("eq-a")
        )
        self.school.append_question_board_ops(
            self.session_id, prompt_id, self.ids[1], _equation("eq-b", latex=r"x^2")
        )
        sent = self.school.submit_question_board(self.session_id, prompt_id, self.ids[0], "")
        self.assertTrue(sent["ok"])
        self.assertTrue(sent["group"])

    def test_catchup_board_submit_equation_only_no_strokes(self) -> None:
        """Catch-up board submit accepts equation-only ink (MCK-611 QA)."""
        prompt_id, _item_id = self._add("Equation catchup")
        self.school.append_question_board_ops(
            self.session_id, prompt_id, self.ids[0], _equation()
        )
        self.school.submit_question_board(self.session_id, prompt_id, self.ids[0], "")
        self.school.end_live_class_session(self.session_id, record_participation=True)
        with self.school._lock:
            live = self.school.conn.execute(
                """
                SELECT question_key FROM participation_answers
                WHERE class_id = ? AND student_id = ? AND source = 'live'
                """,
                (self.class_id, self.ids[0]),
            ).fetchone()
            part = self.school.conn.execute(
                """
                SELECT id FROM participation_items
                WHERE class_id = ? AND question_key = ?
                """,
                (self.class_id, live["question_key"]),
            ).fetchone()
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
        run_key = f"{link['run_key']}~cu~q{int(part['id'])}"
        self.school.boards.append_ops(
            run_key,
            f"solo:{self.ids[1]}",
            owner=str(self.ids[1]),
            ops=_equation("cu-eq"),
        )
        from catchup_session import establish_catchup_identity

        phone = self.app.test_client()
        stamp = self.school.catchup_pin_stamp(self.class_id, self.ids[1])
        with phone.session_transaction() as sess:
            establish_catchup_identity(sess, self.school, self.class_id, self.ids[1], stamp)
        submitted = phone.post(
            f"/api/catchup/{link['token']}/questions/{int(part['id'])}/board/submit",
            json={"text": ""},
        )
        self.assertEqual(submitted.status_code, 200, submitted.get_json())
        self.assertEqual(self._fraction(self.ids[1]), "1/1")


    def test_solo_board_image_ops_do_not_award_poll_credit(self) -> None:
        """Solo board_image_set must not count as participation ink (MCK-611 scope)."""
        from board_contribution import op_counts_as_student_contribution
        op = {
            "type": "board_image_set",
            "id": "board-image",
            "url": "https://example.test/board/x.jpg",
        }
        self.assertFalse(op_counts_as_student_contribution(op, f"solo:{self.ids[0]}"))
        prompt_id, _item_id = self._add("Image ops path")
        self.school.append_question_board_ops(
            self.session_id,
            prompt_id,
            self.ids[0],
            [op],
        )
        row = self.school.conn.execute(
            """
            SELECT completed FROM board_poll_credit
            WHERE prompt_id = ? AND student_id = ?
            """,
            (prompt_id, self.ids[0]),
        ).fetchone()
        self.assertIsNone(row)

    def test_contributor_ids_without_board_key_ignores_pictures(self) -> None:
        """Missing board_key must not treat solo pictures as contributions."""
        from board_ops import fold_one_board
        from question_board import contributor_ids

        rows = [
            {
                "board_seq": 1,
                "op": {
                    "type": "board_image_set",
                    "id": "board-image",
                    "owner": str(self.ids[0]),
                    "url": "/fake/image.jpg",
                    "x": 0.1,
                    "y": 0.1,
                    "w": 0.2,
                    "h": 0.2,
                },
            }
        ]
        self.assertEqual(contributor_ids(rows), set())
        view = fold_one_board(rows, include_feedback=False)
        from board_contribution import folded_contributor_ids

        self.assertEqual(folded_contributor_ids(view, ""), set())

    def test_whitespace_only_latex_does_not_count_as_contribution(self) -> None:
        """Spaces-only equation text does not open Submit or award credit (MCK-611 QA)."""
        from board_contribution import board_rows_meet_submit_requirements, folded_contributor_ids
        from board_ops import fold_one_board

        ops = _equation(latex="   ")
        view = fold_one_board(
            [{"board_seq": 1, "op": json.dumps({**ops[0], "owner": str(self.ids[0])})}],
            include_feedback=False,
        )
        self.assertEqual(folded_contributor_ids(view, f"solo:{self.ids[0]}"), set())
        rows = [{"board_seq": 1, "op": json.dumps(ops[0])}]
        copy = {"strokes": [], "texts": []}
        self.assertFalse(
            board_rows_meet_submit_requirements(
                rows,
                f"solo:{self.ids[0]}",
                1,
                copy,
                typed_text="",
                answer_with="board",
            )
        )



    def test_catchup_picture_only_submit_returns_empty(self) -> None:
        """Catch-up submit ignores pictures for the empty check (main parity)."""
        import io

        from question_board import EMPTY_LINE
        from test_mck573_574 import _tiny_jpeg

        prompt_id, _item_id = self._add("Catchup picture only")
        phone = self.app.test_client()
        attendee = self.school.get_live_session_attendee(self.session_id, self.ids[1])
        phone.environ_base["HTTP_X_STUDENT_VISIT_TOKEN"] = str(attendee["visit_token"])
        uploaded = phone.post(
            f"/api/student/question-board/{prompt_id}/image",
            data={"image": (io.BytesIO(_tiny_jpeg()), "tiny.jpg")},
            content_type="multipart/form-data",
        )
        self.assertEqual(uploaded.status_code, 200, uploaded.get_json())
        url = str((uploaded.get_json() or {}).get("image_url") or "")
        self.school.append_question_board_ops(
            self.session_id, prompt_id, self.ids[0], _stroke("live-ink")
        )
        self.school.submit_question_board(self.session_id, prompt_id, self.ids[0], "")
        self.school.end_live_class_session(self.session_id, record_participation=True)
        with self.school._lock:
            live = self.school.conn.execute(
                """
                SELECT question_key FROM participation_answers
                WHERE class_id = ? AND student_id = ? AND source = 'live'
                """,
                (self.class_id, self.ids[0]),
            ).fetchone()
            part = self.school.conn.execute(
                """
                SELECT id FROM participation_items
                WHERE class_id = ? AND question_key = ?
                """,
                (self.class_id, live["question_key"]),
            ).fetchone()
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
        run_key = f"{link['run_key']}~cu~q{int(part['id'])}"
        self.school.boards.append_ops(
            run_key,
            f"solo:{self.ids[1]}",
            owner=str(self.ids[1]),
            ops=[
                {
                    "type": "board_image_set",
                    "id": "board-image",
                    "url": url,
                    "x": 0.1,
                    "y": 0.1,
                    "w": 0.3,
                    "h": 0.2,
                }
            ],
        )
        from catchup_session import establish_catchup_identity

        stamp = self.school.catchup_pin_stamp(self.class_id, self.ids[1])
        with phone.session_transaction() as sess:
            establish_catchup_identity(sess, self.school, self.class_id, self.ids[1], stamp)
        submitted = phone.post(
            f"/api/catchup/{link['token']}/questions/{int(part['id'])}/board/submit",
            json={"text": ""},
        )
        self.assertEqual(submitted.status_code, 400, submitted.get_json())
        self.assertEqual((submitted.get_json() or {}).get("error"), EMPTY_LINE)
        with self.school._lock:
            row = self.school.conn.execute(
                """
                SELECT id FROM participation_answers
                WHERE class_id = ? AND student_id = ? AND source = 'catchup'
                """,
                (self.class_id, self.ids[1]),
            ).fetchone()
        self.assertIsNone(row)


if __name__ == "__main__":
    unittest.main()
