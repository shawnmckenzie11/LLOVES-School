#!/usr/bin/env python3
"""MCK-555: a live-submitted Show Your Work board still shows after End.

Synthetic roster labels only. Assertions do not print names, emails, or join codes.
"""

from __future__ import annotations

import json
import os
import sys
import unittest
from pathlib import Path

LMS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(LMS_DIR))
sys.path.insert(0, str(LMS_DIR.parent))
os.environ.pop("GOOGLE_CLIENT_ID", None)
os.environ.setdefault("ALLOW_DEV_VERIFICATION_CODE", "1")

import lesson_slides_explore as ex  # noqa: E402
from test_participation_mck198 import Base  # noqa: E402

def _stroke(stroke_id: str, salt: int = 0) -> list[dict]:
    """One finished stroke inside the unit square."""
    points = []
    for i in range(4):
        points.append([round(((i * 3 + salt) % 90) / 100, 3), round(((i * 5 + salt) % 90) / 100, 3)])
    return [
        {"type": "stroke_add", "id": stroke_id, "points": points},
        {"type": "stroke_end", "id": stroke_id},
    ]


RUN = "run-555"
QKEY = "item:syw"
COPY_RUN = f"{RUN}~q9"
STROKES = {
    "strokes": [{"id": "s1", "points": [{"x": 8, "y": 8}, {"x": 40, "y": 24}], "color": "#111", "width": 2}],
    "texts": [],
}
SYW = {"text": "Show it", "type": "poll", "answer_with": "board", "live_points": 1}


class EndedRunSnapshotBoardTests(Base):
    """Already-ended run: participation row is empty, the snapshot still points at the copy."""

    def setUp(self) -> None:
        super().setUp()
        sid = int(self.students[0])
        pointer = {
            "answer_with": "board",
            "text": "",
            "board_key": f"solo:{sid}",
            "board_seq": 1,
            "stroke_count": 1,
            "submitted_by": sid,
            "copy_run_key": COPY_RUN,
            "copy_board_key": f"solo:{sid}",
        }
        blob = json.dumps(STROKES)
        c = self.school.conn
        c.execute(
            "INSERT INTO participation_runs (class_id, run_key, is_real, auto_is_real) VALUES (?, ?, 1, 1)",
            (self.class_id, RUN),
        )
        c.execute(
            "INSERT INTO participation_items (class_id, run_key, live_module, live_slot, "
            "question_key, item_json, prompt_kind, offered_at) VALUES (?, ?, 'M6', 'C1', ?, ?, 'poll', ?)",
            (self.class_id, RUN, QKEY, json.dumps(SYW), "2026-11-01T14:00:00"),
        )
        c.execute(
            "INSERT INTO participation_answers (class_id, run_key, live_module, question_key, "
            "student_id, source, answer_json, answered_at) VALUES (?, ?, 'M6', ?, ?, 'live', '{}', ?)",
            (self.class_id, RUN, QKEY, sid, "2026-11-01T14:10:00"),
        )
        c.execute(
            """
            INSERT INTO live_result_snapshots (
                live_session_id, class_id, session_code, run_key, live_module, live_slot,
                source, question_key, question_json, student_id, answer_json,
                answered_at, snapshot_at
            ) VALUES (0, ?, '', ?, 'M6', 'C1', 'prompt', ?, ?, ?, ?, ?, ?)
            """,
            (
                self.class_id,
                RUN,
                QKEY,
                json.dumps(SYW),
                sid,
                json.dumps(pointer),
                "2026-11-01T14:10:00",
                "2026-11-01T14:20:00",
            ),
        )
        c.execute(
            """
            INSERT INTO board_answer_copies (
                class_id, run_key, board_key, strokes_json, byte_size, board_seq,
                submitted_by, submitted_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, 1, ?, ?, ?)
            """,
            (
                self.class_id,
                COPY_RUN,
                f"solo:{sid}",
                blob,
                len(blob.encode("utf-8")),
                sid,
                "2026-11-01T14:10:00",
                "2026-11-01T14:10:00",
            ),
        )
        c.commit()
        self.student_id = sid
        self.pointer = pointer

    def test_explore_recovers_the_board_from_the_snapshot(self) -> None:
        """A live-submitted board still appears when the participation row is empty JSON."""
        payload = ex.explore_payload(self.school, self.class_id, RUN)
        student = next(s for s in payload["students"] if s["student_id"] == self.student_id)
        cell = next(c for c in student["cells"] if c["question_key"] == QKEY)
        expected = f"{COPY_RUN}|{self.pointer['copy_board_key']}"
        self.assertEqual(cell["board_key"], expected)
        self.assertTrue(cell["participated"])
        client = self.app.test_client()
        client.get("/auth/google?portal=staff")
        client.get("/auth/google/callback?email=teacher@gmail.com&name=T")
        code = self.school.get_user_by_email("teacher@gmail.com")["verification_code"]
        client.post("/verify-email", data={"code": code})
        shown = client.get(
            f"/api/classes/{self.class_id}/lesson-slides/boards/{expected}"
        )
        self.assertEqual(shown.status_code, 200, shown.get_json())
        body = shown.get_json()
        strokes = (body.get("canvas_view") or {}).get("strokes") or []
        self.assertTrue(strokes)
        self.assertEqual(len(strokes), 1)


class EndClassWritesBoardPointerTests(Base):
    """A fresh End stores the response pointer on the participation row."""

    def setUp(self) -> None:
        super().setUp()
        self.client = self.app.test_client()
        self.client.get("/auth/google?portal=staff")
        self.client.get("/auth/google/callback?email=teacher@gmail.com&name=T")
        code = self.school.get_user_by_email("teacher@gmail.com")["verification_code"]
        self.client.post("/verify-email", data={"code": code})
        live = self.school.start_live_class_session(
            self.class_id, int(self.teacher["id"]), is_test=True
        )
        self.session_id = int(live["id"])
        self.client.post(
            f"/api/live-sessions/{self.session_id}/teacher-state",
            json={"live_module": "M1", "live_slot": "C1", "stage": "round", "page_number": 1},
        )
        for sid in self.students:
            self.school.join_live_class_session(self.session_id, int(sid), codename=f"S{sid}")

    def _add_board(self, text: str) -> int:
        """Publish one individual Show Your Work question and return its prompt id."""
        body = {
            "type": "poll",
            "text": text,
            "page_number": 1,
            "stage": "round",
            "answer_with": "board",
            "save_to_bank": False,
        }
        rv = self.client.post(
            f"/api/staff/class/{self.class_id}/live-lessons/M1/C1/add-question",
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
            self.session_id, int(item["id"]), publish_mode="individual"
        )
        prompt_id = published.get("prompt_id")
        self.assertIsNotNone(prompt_id)
        return int(prompt_id)

    def test_end_stores_the_pointer_and_explore_shows_the_board(self) -> None:
        """Submit a live board, end the class, and the review payload still has it."""
        prompt_id = self._add_board("Board kept")
        student_id = int(self.students[0])
        self.school.append_question_board_ops(
            self.session_id, prompt_id, student_id, _stroke("kept")
        )
        self.school.submit_question_board(self.session_id, prompt_id, student_id, "")
        self.school.end_live_class_session(self.session_id, record_participation=True)
        with self.school._lock:
            row = self.school.conn.execute(
                """
                SELECT run_key, question_key, answer_json
                FROM participation_answers
                WHERE class_id = ? AND student_id = ? AND source = 'live'
                """,
                (self.class_id, student_id),
            ).fetchone()
        self.assertIsNotNone(row)
        pointer = json.loads(row["answer_json"] or "{}")
        self.assertTrue(pointer.get("copy_run_key"))
        self.assertTrue(pointer.get("copy_board_key") or pointer.get("board_key"))
        payload = ex.explore_payload(self.school, self.class_id, row["run_key"])
        student = next(s for s in payload["students"] if s["student_id"] == student_id)
        cell = next(c for c in student["cells"] if c["question_key"] == row["question_key"])
        self.assertTrue(cell["board_key"])
        shown = self.client.get(
            f"/api/classes/{self.class_id}/lesson-slides/boards/{cell['board_key']}"
        )
        self.assertEqual(shown.status_code, 200, shown.get_json())
        strokes = (shown.get_json().get("canvas_view") or {}).get("strokes") or []
        self.assertTrue(strokes)


class EndClassWritesPointerForBoardsOnlyTests(Base):
    """End writes a board pointer and leaves every other item as empty JSON."""

    def setUp(self) -> None:
        super().setUp()
        self.student_id = int(self.students[0])
        live = self.school.start_live_class_session(
            self.class_id, int(self.teacher["id"]), is_test=False
        )
        self.session_id = int(live["id"])
        self.school.set_live_session_teacher_state(
            self.session_id,
            live_module="M1",
            live_slot="C1",
            stage="round",
            page_number=1,
        )
        self.school.join_live_class_session(
            self.session_id, self.student_id, codename=f"S{self.student_id}"
        )
        self.mc_payload = {
            "type": "mc",
            "text": "Pick one",
            "options": ["Alpha", "Beta"],
            "correct_answer": "A",
        }
        self.board_pointer = {
            "answer_with": "board",
            "text": "",
            "board_key": f"solo:{self.student_id}",
            "copy_run_key": "run-555-end~q9",
            "copy_board_key": f"solo:{self.student_id}",
        }
        self._seed_item("mc1", "mc", self.mc_payload, {"value": "A"}, slide_index=1)
        self._seed_item("syw", "poll", SYW, self.board_pointer, slide_index=2)
        self.school.end_live_class_session(self.session_id, record_participation=True)
        with self.school._lock:
            row = self.school.conn.execute(
                "SELECT run_key FROM live_class_sessions WHERE id = ?",
                (self.session_id,),
            ).fetchone()
        self.run_key = str(row["run_key"])

    def _seed_item(
        self,
        placement: str,
        kind: str,
        payload: dict,
        response: dict,
        *,
        slide_index: int,
    ) -> None:
        """Publish one individual item and store a live response. Seeded only."""
        now = "2026-11-29T12:00:00"
        blob = json.dumps(payload)
        with self.school._lock:
            cur = self.school.conn.execute(
                """
                INSERT INTO live_session_prompts (
                    live_session_id, slide_index, kind, payload, active,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, 1, ?, ?)
                """,
                (self.session_id, int(slide_index), kind, blob, now, now),
            )
            prompt_id = int(cur.lastrowid)
            self.school.conn.execute(
                """
                INSERT INTO live_session_items (
                    live_session_id, placement_key, item_id, stage, page_number,
                    sort_order, kind, item_json, prompt_id, status, publish_mode,
                    response_mode, published_at, created_at, updated_at
                ) VALUES (?, ?, ?, 'round', 1, 1, ?, ?, ?, 'published',
                          'individual', 'individual', ?, ?, ?)
                """,
                (
                    self.session_id,
                    placement,
                    f"seed-{placement}",
                    kind,
                    blob,
                    prompt_id,
                    now,
                    now,
                    now,
                ),
            )
            self.school.conn.execute(
                """
                INSERT INTO live_session_responses (
                    prompt_id, student_id, response_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (
                    prompt_id,
                    self.student_id,
                    json.dumps(response),
                    now,
                    now,
                ),
            )
            self.school.conn.commit()

    def _stored_answer(self, question_key: str) -> dict:
        """Return the participation answer JSON for one seeded item."""
        with self.school._lock:
            row = self.school.conn.execute(
                """
                SELECT answer_json FROM participation_answers
                WHERE class_id = ? AND run_key = ? AND question_key = ?
                  AND student_id = ? AND source = 'live'
                """,
                (self.class_id, self.run_key, question_key, self.student_id),
            ).fetchone()
        self.assertIsNotNone(row)
        body = json.loads(row["answer_json"] or "{}")
        self.assertIsInstance(body, dict)
        return body

    def test_end_keeps_a_non_board_answer_as_empty_json(self) -> None:
        """An MC live answer is stored as empty JSON, so catch-up and preload stay as before."""
        self.assertEqual(self._stored_answer("item:mc1"), {})
        link = next(
            row
            for row in self.school.list_catchup_links(self.class_id)
            if str(row.get("run_key") or "") == self.run_key
        )
        tiers = self.school.catchup_landing_tier_cells(
            self.class_id, self.student_id, link
        )
        self.assertEqual(tiers["t3"], "0%")
        with self.school._lock:
            self.school.conn.execute(
                """
                UPDATE participation_answers
                SET answer_json = ?
                WHERE class_id = ? AND run_key = ? AND question_key = ?
                  AND student_id = ?
                """,
                (
                    json.dumps({"value": "A"}),
                    self.class_id,
                    self.run_key,
                    "item:mc1",
                    self.student_id,
                ),
            )
            self.school.conn.commit()
        leaked = self.school.catchup_landing_tier_cells(
            self.class_id, self.student_id, link
        )
        self.assertEqual(leaked["t3"], "100%")
        with self.school._lock:
            self.school.conn.execute(
                """
                UPDATE participation_answers
                SET answer_json = '{}'
                WHERE class_id = ? AND run_key = ? AND question_key = ?
                  AND student_id = ?
                """,
                (self.class_id, self.run_key, "item:mc1", self.student_id),
            )
            self.school.conn.commit()

        later = self.school.start_live_class_session(
            self.class_id, int(self.teacher["id"]), is_test=False
        )
        later_id = int(later["id"])
        now = "2026-11-29T12:30:00"
        with self.school._lock:
            self.school.conn.execute(
                "UPDATE live_class_sessions SET run_key = ? WHERE id = ?",
                (self.run_key, later_id),
            )
            cur = self.school.conn.execute(
                """
                INSERT INTO live_session_prompts (
                    live_session_id, slide_index, kind, payload, active,
                    created_at, updated_at
                ) VALUES (?, 1, 'mc', ?, 1, ?, ?)
                """,
                (later_id, json.dumps(self.mc_payload), now, now),
            )
            prompt_id = int(cur.lastrowid)
            self.school.conn.execute(
                """
                INSERT INTO live_session_items (
                    live_session_id, placement_key, item_id, stage, page_number,
                    sort_order, kind, item_json, prompt_id, status, publish_mode,
                    response_mode, published_at, created_at, updated_at
                ) VALUES (?, 'mc1', 'seed-mc1-later', 'round', 1, 1, 'mc', ?, ?,
                          'published', 'individual', 'individual', ?, ?, ?)
                """,
                (later_id, json.dumps(self.mc_payload), prompt_id, now, now, now),
            )
            self.school.conn.commit()
        _prompts, responses = self.school._preload_student_prompt_reads(
            [{"prompt_id": prompt_id, "placement_key": "mc1"}],
            self.student_id,
            "",
            session_id=later_id,
        )
        self.assertNotIn(prompt_id, responses)

    def test_end_still_stores_the_board_pointer(self) -> None:
        """A Show Your Work live submit still lands as the copy pointer."""
        pointer = self._stored_answer("item:syw")
        self.assertEqual(pointer.get("copy_run_key"), self.board_pointer["copy_run_key"])
        self.assertEqual(pointer.get("copy_board_key"), self.board_pointer["copy_board_key"])
        self.assertEqual(pointer.get("board_key"), self.board_pointer["board_key"])

class EndClassSurvivesMalformedItemJsonTests(Base):
    """A bad item payload or board response must not abort End Class."""

    def _begin(self) -> tuple[int, int]:
        """Start a real live session and join the first roster student."""
        student_id = int(self.students[0])
        live = self.school.start_live_class_session(
            self.class_id, int(self.teacher["id"]), is_test=False
        )
        session_id = int(live["id"])
        self.school.set_live_session_teacher_state(
            session_id,
            live_module="M1",
            live_slot="C1",
            stage="round",
            page_number=1,
        )
        self.school.join_live_class_session(
            session_id, student_id, codename=f"S{student_id}"
        )
        return session_id, student_id

    def _seed_published(
        self,
        session_id: int,
        student_id: int,
        *,
        placement: str,
        kind: str,
        payload: str,
        item_json: str,
        response_json: str,
        slide_index: int = 1,
    ) -> None:
        """Insert one published individual item and a live response. Seeded only."""
        now = "2026-11-29T12:00:00"
        with self.school._lock:
            cur = self.school.conn.execute(
                """
                INSERT INTO live_session_prompts (
                    live_session_id, slide_index, kind, payload, active,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, 1, ?, ?)
                """,
                (session_id, slide_index, kind, payload, now, now),
            )
            prompt_id = int(cur.lastrowid)
            self.school.conn.execute(
                """
                INSERT INTO live_session_items (
                    live_session_id, placement_key, item_id, stage, page_number,
                    sort_order, kind, item_json, prompt_id, status, publish_mode,
                    response_mode, published_at, created_at, updated_at
                ) VALUES (?, ?, ?, 'round', 1, 1, ?, ?, ?, 'published',
                          'individual', 'individual', ?, ?, ?)
                """,
                (
                    session_id,
                    placement,
                    f"seed-{placement}",
                    kind,
                    item_json,
                    prompt_id,
                    now,
                    now,
                    now,
                ),
            )
            self.school.conn.execute(
                """
                INSERT INTO live_session_responses (
                    prompt_id, student_id, response_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (prompt_id, student_id, response_json, now, now),
            )
            self.school.conn.commit()

    def _ended_participation(self, session_id: int, student_id: int, question_key: str):
        """Return the ended session row, participation answer, attendee, and run."""
        self.school.end_live_class_session(session_id, record_participation=True)
        with self.school._lock:
            session = self.school.conn.execute(
                "SELECT status, run_key FROM live_class_sessions WHERE id = ?",
                (session_id,),
            ).fetchone()
            answer = self.school.conn.execute(
                """
                SELECT answer_json FROM participation_answers
                WHERE class_id = ? AND run_key = ? AND question_key = ?
                  AND student_id = ? AND source = 'live'
                """,
                (self.class_id, session["run_key"], question_key, student_id),
            ).fetchone()
            attendee = self.school.conn.execute(
                """
                SELECT 1 FROM live_session_attendees
                WHERE live_session_id = ? AND student_id = ?
                """,
                (session_id, student_id),
            ).fetchone()
            run = self.school.conn.execute(
                """
                SELECT 1 FROM participation_runs
                WHERE class_id = ? AND run_key = ?
                """,
                (self.class_id, session["run_key"]),
            ).fetchone()
        return session, answer, attendee, run

    def test_end_completes_and_writes_empty_json_when_item_json_is_malformed(self) -> None:
        """Malformed item_json still saves attendance and participation, with empty JSON."""
        session_id, student_id = self._begin()
        self._seed_published(
            session_id,
            student_id,
            placement="bad-json",
            kind="mc",
            payload="not-json{",
            item_json="not-json{",
            response_json='{"value": "A"}',
        )
        session, answer, attendee, run = self._ended_participation(
            session_id, student_id, "item:bad-json"
        )
        self.assertEqual(session["status"], "ended")
        self.assertIsNotNone(attendee)
        self.assertIsNotNone(run)
        self.assertIsNotNone(answer)
        self.assertEqual(answer["answer_json"], "{}")

    def test_end_stores_empty_json_when_board_response_is_malformed(self) -> None:
        """A malformed Show Your Work response is stored as empty JSON, not raw text."""
        session_id, student_id = self._begin()
        self._seed_published(
            session_id,
            student_id,
            placement="bad-board",
            kind="poll",
            payload=json.dumps(SYW),
            item_json=json.dumps(SYW),
            response_json="not-json{",
        )
        session, answer, attendee, run = self._ended_participation(
            session_id, student_id, "item:bad-board"
        )
        self.assertEqual(session["status"], "ended")
        self.assertIsNotNone(attendee)
        self.assertIsNotNone(run)
        self.assertIsNotNone(answer)
        self.assertEqual(answer["answer_json"], "{}")



if __name__ == "__main__":
    unittest.main()
