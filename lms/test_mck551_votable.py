"""MCK-551: mark Poll and Show Your Work questions as votable.

The flag saves and loads. Other types reject it. Changing it after a
student has answered copies the question and leaves the answer on the
original. Scoring does not read the flag.
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

LMS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(LMS_DIR))
os.environ.setdefault("ALLOW_DEV_VERIFICATION_CODE", "1")
os.environ.pop("GOOGLE_CLIENT_ID", None)


class VotableColumnTests(unittest.TestCase):
    """``questions.votable`` is added on sqlite and on postgres."""

    def test_sqlite_column_defaults_off_and_a_second_call_is_a_no_op(self) -> None:
        """An old questions table gains the column. Existing rows stay 0."""
        from live_defaults import ensure_votable_column

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        conn = sqlite3.connect(Path(tmp.name) / "school.sqlite")
        self.addCleanup(conn.close)
        conn.row_factory = sqlite3.Row
        conn.execute(
            """
            CREATE TABLE questions (
                id INTEGER PRIMARY KEY,
                title TEXT NOT NULL DEFAULT ''
            )
            """
        )
        conn.execute("INSERT INTO questions (title) VALUES ('Poll')")
        ensure_votable_column(conn)
        ensure_votable_column(conn)
        row = conn.execute("SELECT votable FROM questions").fetchone()
        self.assertEqual(int(row["votable"]), 0)

    def test_postgres_adds_the_column_once(self) -> None:
        """Postgres uses information_schema, then ADD COLUMN IF NOT EXISTS."""
        from live_defaults import ensure_votable_column

        class Cursor:
            """Rows from one postgres statement."""

            def __init__(self, rows: list[tuple[str, ...]]) -> None:
                self._rows = rows

            def fetchall(self) -> list[tuple[str, ...]]:
                """Return the rows this statement produced."""
                return self._rows

        class Postgres:
            """Records DDL. ``votable`` is absent until the ALTER runs."""

            def __init__(self) -> None:
                self.statements: list[str] = []
                self.columns: set[str] = set()

            def execute(self, sql: str, params: tuple[object, ...] | None = None) -> Cursor:
                """Record ``sql`` and report whether ``votable`` already exists."""
                del params
                text = " ".join(sql.split())
                self.statements.append(text)
                if "information_schema" in text:
                    rows = [("votable",)] if "votable" in self.columns else []
                    return Cursor(rows)
                if text.upper().startswith("ALTER") and "votable" in text:
                    self.columns.add("votable")
                return Cursor([])

        first = Postgres()
        ensure_votable_column(first)
        self.assertTrue(any("ADD COLUMN IF NOT EXISTS" in sql for sql in first.statements))
        second = Postgres()
        second.columns.add("votable")
        ensure_votable_column(second)
        self.assertFalse(any(sql.upper().startswith("ALTER") for sql in second.statements))


class VotableFlagTests(unittest.TestCase):
    """Save, load, reject, and copy through the teacher routes."""

    def setUp(self) -> None:
        """One staff fixture, one seat, live on M1 C2."""
        logging.disable(logging.WARNING)
        from app import create_app

        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.app = create_app(
            db_path=root / "lloves.sqlite", data_dir=root, testing=True
        )
        self.school = self.app.config["SCHOOL_DB"]
        self.client = self.app.test_client()
        self.school.activate_from_semester_json()
        teacher = self.school.register_staff("fixture-staff@example.com")
        offering = self.school.assign_course(
            teacher_user_id=int(teacher["id"]), ontario_code="MCR3U"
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
                "codenames": ["S1"],
            },
        )
        self.class_id = int(created.get_json()["class"]["id"])
        live = self.school.start_live_class_session(
            self.class_id, int(teacher["id"]), is_test=True
        )
        self.session_id = int(live["id"])
        self.client.post(
            f"/api/live-sessions/{self.session_id}/teacher-state",
            json={"live_module": "M1", "live_slot": "C2", "stage": "round"},
        )
        seat = self.school.game.find_student_by_codename(self.class_id, "S1")
        self.assertIsNotNone(seat)
        self.student_id = int(seat["id"])

    def tearDown(self) -> None:
        """Close the temp database."""
        logging.disable(logging.NOTSET)
        self.school.close()
        self.tmp.cleanup()

    def _add(self, body: dict) -> dict:
        """POST Add New and return the placement."""
        rv = self.client.post(
            f"/api/staff/class/{self.class_id}/live-lessons/M1/C2/add-question",
            json=body,
        )
        self.assertLess(rv.status_code, 400, rv.get_data(as_text=True))
        return rv.get_json()["placement"]

    def _question_row(self, question_id: int) -> sqlite3.Row:
        """Bank row for ``question_id``."""
        with self.school._lock:
            row = self.school.conn.execute(
                "SELECT bank_id, votable, payload_json FROM questions WHERE id = ?",
                (int(question_id),),
            ).fetchone()
        self.assertIsNotNone(row)
        return row

    def test_poll_and_show_your_work_save_and_load(self) -> None:
        """The flag is stored on the question and comes back on the placement."""
        poll = self._add(
            {
                "type": "poll",
                "text": "Which graph fits?",
                "answer_with": "text",
                "votable": True,
                "save_to_bank": True,
                "bank_scope": "M1",
            }
        )
        self.assertTrue(poll["item"]["votable"])
        question_id = int(poll["source_question_id"])
        row = self._question_row(question_id)
        self.assertEqual(int(row["votable"]), 1)
        self.assertTrue(json.loads(row["payload_json"])["votable"])
        board = self._add(
            {
                "type": "poll",
                "text": "Show your work on the board.",
                "answer_with": "board",
                "votable": False,
                "save_to_bank": True,
                "bank_scope": "M1",
            }
        )
        self.assertFalse(board["item"]["votable"])
        board_row = self._question_row(int(board["source_question_id"]))
        self.assertEqual(int(board_row["votable"]), 0)

    def test_other_types_reject_the_flag(self) -> None:
        """MC, numeric, and rank do not accept votable."""
        for kind, extra in (
            ("mc", {"options": ["A", "B", "C", "D"], "correct_index": 0}),
            ("numeric", {"correct_answer": "4", "tolerance": 0}),
            ("rank", {"options": ["One", "Two", "Three"]}),
        ):
            rv = self.client.post(
                f"/api/staff/class/{self.class_id}/live-lessons/M1/C2/add-question",
                json={"type": kind, "text": "Not a vote", "votable": True, **extra},
            )
            self.assertEqual(rv.status_code, 400, kind)
            self.assertIn("Poll", rv.get_json()["error"])

    def test_flip_without_answers_updates_the_same_question(self) -> None:
        """No answers: the same row changes and nothing is copied."""
        placed = self._add(
            {
                "type": "poll",
                "text": "Which graph fits?",
                "answer_with": "text",
                "votable": False,
                "save_to_bank": True,
                "bank_scope": "M1",
            }
        )
        question_id = int(placed["source_question_id"])
        bank_id = int(self._question_row(question_id)["bank_id"])
        rv = self.client.patch(
            f"/api/staff/class/{self.class_id}/question-bank/{bank_id}/questions/{question_id}",
            json={
                "from_editor": True,
                "type": "poll",
                "text": "Which graph fits?",
                "answer_with": "text",
                "votable": True,
            },
        )
        self.assertEqual(rv.status_code, 200, rv.get_data(as_text=True))
        body = rv.get_json()["question"]
        self.assertFalse(body.get("copied"))
        self.assertEqual(int(body["id"]), question_id)
        self.assertTrue(body["votable"])
        self.assertEqual(int(self._question_row(question_id)["votable"]), 1)
        with self.school._lock:
            count = self.school.conn.execute(
                "SELECT COUNT(*) AS n FROM questions WHERE bank_id = ?",
                (bank_id,),
            ).fetchone()
        self.assertEqual(int(count["n"]), 1)

    def test_flip_with_answers_copies_and_leaves_the_answer(self) -> None:
        """An answer stays on the original question key."""
        placed = self._add(
            {
                "type": "poll",
                "text": "Which graph fits?",
                "answer_with": "text",
                "votable": False,
                "save_to_bank": True,
                "bank_scope": "M1",
            }
        )
        question_id = int(placed["source_question_id"])
        placement_key = str(placed["placement_key"])
        question_key = f"item:{placement_key}"
        with self.school._lock:
            session = self.school.conn.execute(
                "SELECT run_key FROM live_class_sessions WHERE id = ?",
                (self.session_id,),
            ).fetchone()
            self.school.conn.execute(
                """
                INSERT INTO participation_answers (
                    class_id, run_key, live_module, question_key, student_id,
                    source, answer_json, answered_at
                ) VALUES (?, ?, 'M1', ?, ?, 'live', '{"text":"yes"}', '2026-11-01T12:00:00')
                """,
                (
                    self.class_id,
                    str(session["run_key"] or ""),
                    question_key,
                    self.student_id,
                ),
            )
            self.school.conn.commit()
        bank_id = int(self._question_row(question_id)["bank_id"])
        rv = self.client.patch(
            f"/api/staff/class/{self.class_id}/question-bank/{bank_id}/questions/{question_id}",
            json={
                "from_editor": True,
                "type": "poll",
                "text": "Which graph fits?",
                "answer_with": "text",
                "votable": True,
            },
        )
        self.assertEqual(rv.status_code, 200, rv.get_data(as_text=True))
        saved = rv.get_json()["question"]
        self.assertTrue(saved["copied"])
        self.assertEqual(int(saved["original_id"]), question_id)
        new_id = int(saved["id"])
        self.assertNotEqual(new_id, question_id)
        self.assertEqual(int(self._question_row(question_id)["votable"]), 0)
        self.assertFalse(json.loads(self._question_row(question_id)["payload_json"]).get("votable"))
        self.assertEqual(int(self._question_row(new_id)["votable"]), 1)
        with self.school._lock:
            answer = self.school.conn.execute(
                """
                SELECT question_key FROM participation_answers
                WHERE class_id = ? AND student_id = ?
                """,
                (self.class_id, self.student_id),
            ).fetchone()
            original = self.school.conn.execute(
                """
                SELECT item_json FROM class_live_playlist_placements
                WHERE placement_key = ?
                """,
                (placement_key,),
            ).fetchone()
            copy = self.school.conn.execute(
                """
                SELECT placement_key, item_json FROM class_live_playlist_placements
                WHERE source_question_id = ? AND placement_key != ?
                """,
                (new_id, placement_key),
            ).fetchone()
        self.assertEqual(answer["question_key"], question_key)
        self.assertFalse(json.loads(original["item_json"]).get("votable"))
        self.assertIsNotNone(copy)
        self.assertTrue(json.loads(copy["item_json"])["votable"])
        with self.school._lock:
            moved = self.school.conn.execute(
                """
                SELECT COUNT(*) AS n FROM participation_answers
                WHERE question_key = ?
                """,
                (f"item:{copy['placement_key']}",),
            ).fetchone()
        self.assertEqual(int(moved["n"]), 0)

    def test_scoring_ignores_the_flag(self) -> None:
        """Participation weight and board points stay the same."""
        from participation_weight import board_poll_worth, item_participation_weight

        text = {"type": "poll", "answer_with": "text"}
        text_vote = {**text, "votable": True}
        self.assertEqual(
            item_participation_weight("poll", item_json=text),
            item_participation_weight("poll", item_json=text_vote),
        )
        board = {"type": "poll", "answer_with": "board", "live_points": 1}
        board_vote = {**board, "votable": True}
        self.assertEqual(board_poll_worth("poll", board), board_poll_worth("poll", board_vote))
        self.assertEqual(
            item_participation_weight("poll", publish_mode="individual", item_json=board),
            item_participation_weight(
                "poll", publish_mode="individual", item_json=board_vote
            ),
        )

    def test_students_do_not_receive_the_flag(self) -> None:
        """The student question payload drops votable."""
        cleaned = self.school._student_public_item_payload(
            {"type": "poll", "text": "Which graph fits?", "votable": True}
        )
        self.assertNotIn("votable", cleaned)

    def test_student_state_omits_votable(self) -> None:
        """GET /api/student/state items and questions do not carry votable."""
        self._add(
            {
                "type": "poll",
                "text": "Which graph fits?",
                "answer_with": "text",
                "votable": True,
                "save_to_bank": True,
                "bank_scope": "M1",
            }
        )
        self.school.join_live_class_session(
            self.session_id, self.student_id, codename="S1"
        )
        self.school.ensure_live_session_items(self.session_id)
        with self.school._lock:
            offering_id = self.school.conn.execute(
                "SELECT offering_id FROM classes WHERE id = ?",
                (self.class_id,),
            ).fetchone()[0]
        client = self.app.test_client()
        with client.session_transaction() as sess:
            sess["student_offering_id"] = int(offering_id)
            sess["student_class_id"] = self.class_id
            sess["student_id"] = self.student_id
            sess["student_live_session_id"] = self.session_id
        rv = client.get("/api/student/state")
        self.assertEqual(rv.status_code, 200, rv.get_data(as_text=True))
        body = rv.get_json() or {}
        self.assertNotEqual(body.get("status"), "ended")
        meta = body.get("live_metadata") or {}
        seen = False

        def walk(node: object) -> None:
            nonlocal seen
            if isinstance(node, dict):
                self.assertNotIn("votable", node)
                if "Which graph fits?" in (node.get("text"), node.get("prompt")):
                    seen = True
                for value in node.values():
                    walk(value)
            elif isinstance(node, list):
                for value in node:
                    walk(value)

        for key in ("items", "questions"):
            walk(meta.get(key) or [])
        self.assertTrue(seen, "student state did not include the votable question")

    def test_edit_save_keeps_votable_when_untouched(self) -> None:
        """Saving an open votable bank row without touching the control keeps 1.

        The Question banks list must hand the saved flag to Edit. A save that
        does not mention votable must leave the column and the payload at 1.
        """
        placed = self._add(
            {
                "type": "poll",
                "text": "Keep the vote mark",
                "options": ["A", "B"],
                "answer_with": "text",
                "votable": True,
                "save_to_bank": True,
                "bank_scope": "M1",
            }
        )
        qid = int(placed["source_question_id"])
        search = self.client.get(
            f"/api/staff/class/{self.class_id}/module-banks/M1/mc-search"
            "?staff_types=1"
        )
        self.assertEqual(search.status_code, 200, search.get_data(as_text=True))
        match = [
            row
            for row in (search.get_json() or {}).get("items") or []
            if int(row.get("question_id") or row.get("id") or 0) == qid
        ]
        self.assertEqual(len(match), 1)
        self.assertTrue(match[0].get("votable"))
        bank_id = int(self._question_row(qid)["bank_id"])
        rv = self.client.patch(
            f"/api/staff/class/{self.class_id}/question-bank/{bank_id}/questions/{qid}",
            json={
                "from_editor": True,
                "type": "poll",
                "text": "Keep the vote mark",
                "options": ["A", "B"],
                "answer_with": "text",
            },
        )
        self.assertEqual(rv.status_code, 200, rv.get_data(as_text=True))
        saved = self._question_row(qid)
        self.assertEqual(int(saved["votable"]), 1)
        self.assertTrue(json.loads(saved["payload_json"]).get("votable"))

    def test_editor_copy_names_the_control(self) -> None:
        """The add form uses the approved labels and hides the control by default."""
        html = (LMS_DIR / "templates" / "partials" / "question_editor.html").read_text(
            encoding="utf-8"
        )
        self.assertIn("After this closes", html)
        self.assertIn("Make it votable", html)
        self.assertIn("Pick answers for the class to vote on.", html)
        self.assertIn(
            'id="live-add-q-votable" class="live-add-q-votable" hidden',
            html,
        )
        js = (LMS_DIR / "static" / "question_editor.js").read_text(encoding="utf-8")
        self.assertIn("Votable ✓", js)
        self.assertIn("body.votable = votableOn", js)
