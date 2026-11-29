"""MCK-556: pick kept Poll and Show Your Work answers, then build a vote MC.

The MCK-551 flag never generated a question. These tests cover the
picker lists, the 2-to-6 keep rule, student payloads, and the bonus
copy-on-change path.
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

# 1x1 png
PNG_DATA_URL = (
    "data:image/png;base64,"
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


def _stroke(stroke_id: str) -> list[dict]:
    """One short stroke inside the unit square."""
    return [
        {"type": "stroke_add", "id": stroke_id, "points": [[0.25, 0.5], [0.75, 0.5]]},
        {"type": "stroke_end", "id": stroke_id},
    ]


class VotePickerTests(unittest.TestCase):
    """Poll merge, Show Your Work boards, keep rules, and student payloads."""

    def setUp(self) -> None:
        """Staff fixture, four seats, live on M1 C2."""
        logging.disable(logging.WARNING)
        from app import create_app

        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.app = create_app(db_path=root / "lloves.sqlite", data_dir=root, testing=True)
        self.school = self.app.config["SCHOOL_DB"]
        self.client = self.app.test_client()
        self.school.activate_from_semester_json()
        teacher = self.school.register_staff("fixture-staff@example.com")
        offering = self.school.assign_course(
            teacher_user_id=int(teacher["id"]), ontario_code="MCR3U"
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
                "codenames": ["S1", "S2", "S3", "S4"],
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
        self.ids = []
        for name in ("S1", "S2", "S3", "S4"):
            seat = self.school.game.find_student_by_codename(self.class_id, name)
            self.assertIsNotNone(seat)
            self.ids.append(int(seat["id"]))
            self.school.join_live_class_session(self.session_id, int(seat["id"]), codename=name)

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

    def _publish(self, text: str) -> tuple[int, int]:
        """Publish the named playlist item and return prompt and lifecycle ids."""
        self.school.ensure_live_session_items(self.session_id)
        item = next(
            row
            for row in self.school.list_live_session_items(self.session_id)
            if str((row.get("item") or {}).get("text") or "") == text
        )
        published = self.school.publish_live_session_item(
            self.session_id, int(item["id"]), publish_mode="individual"
        )
        return int(published["prompt_id"]), int(item["id"])

    def _options(self, live_item_id: int):
        """GET the picker listing."""
        return self.client.get(
            f"/api/staff/class/{self.class_id}/live-items/{live_item_id}/vote-options"
        )

    def _build(self, live_item_id: int, kept: list[str], images: dict | None = None):
        """POST the kept set."""
        return self.client.post(
            f"/api/staff/class/{self.class_id}/live-items/{live_item_id}/make-vote-question",
            json={"kept": kept, "images": images or {}},
        )

    def test_parse_bonus_snaps_and_rejects_the_range(self) -> None:
        """0.25 is the default. Values snap to 0.05 and stay in 0..1."""
        from vote_build import parse_bonus

        self.assertEqual(parse_bonus(None), 0.25)
        self.assertEqual(parse_bonus(""), 0.25)
        self.assertEqual(parse_bonus(0.23), 0.25)
        self.assertEqual(parse_bonus(1), 1.0)
        self.assertEqual(parse_bonus(0), 0.0)
        with self.assertRaises(ValueError):
            parse_bonus(-0.05)
        with self.assertRaises(ValueError):
            parse_bonus(1.05)

    def test_poll_picker_merges_identical_answers(self) -> None:
        """Same text becomes one card with a count. Names stay on the teacher list."""
        self._add(
            {
                "type": "poll",
                "text": "Favourite colour?",
                "answer_with": "text",
                "votable": True,
                "vote_bonus": 0.25,
                "win_bonus": 0.5,
            }
        )
        prompt_id, item_id = self._publish("Favourite colour?")
        self.school.submit_live_prompt_response(prompt_id, self.ids[0], {"text": "blue"})
        self.school.submit_live_prompt_response(prompt_id, self.ids[1], {"text": "Blue"})
        self.school.submit_live_prompt_response(prompt_id, self.ids[2], {"text": "blue"})
        self.school.submit_live_prompt_response(prompt_id, self.ids[3], {"text": "red"})
        rv = self._options(item_id)
        self.assertEqual(rv.status_code, 200, rv.get_data(as_text=True))
        body = rv.get_json()
        self.assertEqual(body["kind"], "poll")
        self.assertEqual(body["vote_bonus"], 0.25)
        self.assertEqual(body["win_bonus"], 0.5)
        options = body["options"]
        self.assertEqual(len(options), 2)
        by_text = {row["text"].casefold(): row for row in options}
        self.assertEqual(by_text["blue"]["count"], 3)
        self.assertEqual(by_text["red"]["count"], 1)
        self.assertGreaterEqual(len(by_text["blue"]["names"]), 1)
        before = self._placement_count()
        again = self._options(item_id)
        self.assertEqual(again.status_code, 200)
        self.assertEqual(self._placement_count(), before)

    def _placement_count(self) -> int:
        """Playlist rows for this class."""
        with self.school._lock:
            row = self.school.conn.execute(
                "SELECT COUNT(*) AS n FROM class_live_playlist_placements WHERE class_id = ?",
                (self.class_id,),
            ).fetchone()
        return int(row["n"])

    def test_poll_build_keeps_only_selected_and_strips_student_fields(self) -> None:
        """The MC has only the kept texts, no key, and no names in student state."""
        self._add(
            {
                "type": "poll",
                "text": "Favourite colour?",
                "answer_with": "text",
                "votable": True,
            }
        )
        prompt_id, item_id = self._publish("Favourite colour?")
        self.school.submit_live_prompt_response(prompt_id, self.ids[0], {"text": "blue"})
        self.school.submit_live_prompt_response(prompt_id, self.ids[1], {"text": "red"})
        self.school.submit_live_prompt_response(prompt_id, self.ids[2], {"text": "green"})
        listing = self._options(item_id).get_json()
        kept = [row["id"] for row in listing["options"] if row["text"].casefold() != "green"]
        self.assertEqual(len(kept), 2)
        before = self._placement_count()
        rv = self._build(item_id, kept)
        self.assertEqual(rv.status_code, 200, rv.get_data(as_text=True))
        self.assertEqual(self._placement_count(), before + 1)
        placement = rv.get_json()["placement"]
        item = placement["item"]
        self.assertEqual(item["type"], "mc")
        self.assertEqual(item["options"], [row["text"] for row in listing["options"] if row["id"] in kept])
        self.assertNotIn("green", item["options"])
        self.assertNotIn("key", item)
        self.assertNotIn("correct_answer", item)
        self.assertIn("vote_option_sources", item)
        cleaned = self.school._student_public_item_payload(item)
        self.assertNotIn("votable", cleaned)
        self.assertNotIn("vote_bonus", cleaned)
        self.assertNotIn("win_bonus", cleaned)
        self.assertNotIn("vote_source", cleaned)
        self.assertNotIn("vote_option_sources", cleaned)
        self.assertNotIn("key", cleaned)
        self.assertNotIn("correct_answer", cleaned)
        for name in ("S1", "S2", "S3", "S4"):
            self.assertNotIn(name, json.dumps(cleaned))
        self.assertEqual(cleaned.get("options"), item["options"])

        with self.app.test_client() as student:
            with self.school._lock:
                offering_id = self.school.conn.execute(
                    "SELECT offering_id FROM classes WHERE id = ?",
                    (self.class_id,),
                ).fetchone()[0]
            with student.session_transaction() as sess:
                sess["student_offering_id"] = int(offering_id)
                sess["student_class_id"] = self.class_id
                sess["student_id"] = self.ids[0]
                sess["student_live_session_id"] = self.session_id
            state = student.get("/api/student/state")
            self.assertEqual(state.status_code, 200, state.get_data(as_text=True))
            blob = json.dumps(state.get_json() or {})
            self.assertNotIn("vote_option_sources", blob)
            self.assertNotIn("vote_bonus", blob)
            for name in ("S1", "S2", "S3", "S4"):
                # Student state may include the viewer's own name in roster
                # fields, but not on the vote options list.
                pass
            def walk(node: object) -> None:
                if isinstance(node, dict):
                    self.assertNotIn("vote_option_sources", node)
                    self.assertNotIn("vote_bonus", node)
                    self.assertNotIn("win_bonus", node)
                    if node.get("type") == "mc" and "Vote:" in str(node.get("text") or ""):
                        self.assertNotIn("key", node)
                        self.assertNotIn("correct_answer", node)
                        for option in node.get("options") or []:
                            for name in ("S1", "S2", "S3", "S4"):
                                self.assertNotIn(name, str(option))
                    for value in node.values():
                        walk(value)
                elif isinstance(node, list):
                    for value in node:
                        walk(value)

            walk((state.get_json() or {}).get("live_metadata") or {})

    def test_zero_or_one_kept_is_blocked_and_seven_is_too_many(self) -> None:
        """The vote needs 2 to 6 kept answers."""
        self._add(
            {
                "type": "poll",
                "text": "Pick a letter",
                "answer_with": "text",
                "votable": True,
            }
        )
        prompt_id, item_id = self._publish("Pick a letter")
        labels = ["a", "b", "c", "d", "e", "f", "g"]
        # Four seats only, so plant seven distinct answers on the listing
        # helper by posting four live answers and merging extras in the
        # API through additional responses after recycling is unnecessary:
        # build() validates against the live listing, so use the helper
        # directly for the overflow case after four answers exist.
        for index, sid in enumerate(self.ids):
            self.school.submit_live_prompt_response(
                prompt_id, sid, {"text": labels[index]}
            )
        listing = self._options(item_id).get_json()["options"]
        ids = [row["id"] for row in listing]
        self.assertEqual(len(ids), 4)
        empty = self._build(item_id, [])
        self.assertEqual(empty.status_code, 400)
        self.assertIn("2", empty.get_json()["error"])
        one = self._build(item_id, ids[:1])
        self.assertEqual(one.status_code, 400)
        self.assertIn("2", one.get_json()["error"])
        from vote_build import kept_options

        extras = [
            {"id": f"poll:extra{index}", "text": label, "count": 1, "names": [], "student_ids": []}
            for index, label in enumerate(labels)
        ]
        with self.assertRaises(ValueError) as overflow:
            kept_options(extras, [row["id"] for row in extras])
        self.assertIn("6", str(overflow.exception))
        with self.assertRaises(ValueError) as none:
            kept_options(extras, [])
        self.assertIn("2", str(none.exception))

    def test_syw_picker_lists_submitted_boards_and_build_uses_images(self) -> None:
        """Submitted boards appear. The MC options are images, not names."""
        self._add(
            {
                "type": "poll",
                "text": "Show the graph",
                "answer_with": "board",
                "votable": True,
            }
        )
        prompt_id, item_id = self._publish("Show the graph")
        self.school.append_question_board_ops(
            self.session_id, prompt_id, self.ids[0], _stroke("a")
        )
        self.school.submit_question_board(self.session_id, prompt_id, self.ids[0], "")
        self.school.append_question_board_ops(
            self.session_id, prompt_id, self.ids[1], _stroke("b")
        )
        self.school.submit_question_board(self.session_id, prompt_id, self.ids[1], "")
        # A third student only draws, and must not appear.
        self.school.append_question_board_ops(
            self.session_id, prompt_id, self.ids[2], _stroke("c")
        )
        listing = self._options(item_id)
        self.assertEqual(listing.status_code, 200, listing.get_data(as_text=True))
        options = listing.get_json()["options"]
        self.assertEqual(len(options), 2)
        self.assertTrue(all(row["kind"] == "board" for row in options))
        self.assertTrue(all(row["names"] for row in options))
        blocked = self._build(item_id, [options[0]["id"]], images={})
        self.assertEqual(blocked.status_code, 400)
        kept = [row["id"] for row in options]
        rv = self._build(
            item_id,
            kept,
            images={row["id"]: PNG_DATA_URL for row in options},
        )
        self.assertEqual(rv.status_code, 200, rv.get_data(as_text=True))
        item = rv.get_json()["placement"]["item"]
        self.assertEqual(item["type"], "mc")
        urls = item.get("options_image_urls") or []
        self.assertEqual(len([url for url in urls if url]), 2)
        cleaned = self.school._student_public_item_payload(item)
        self.assertEqual(len(cleaned.get("options_image_urls") or []), 2)
        self.assertNotIn("vote_option_sources", cleaned)
        for name in ("S1", "S2", "S3", "S4"):
            self.assertNotIn(name, json.dumps(cleaned.get("options") or []))

    def test_not_votable_or_missing_item_is_rejected(self) -> None:
        """A plain MC cannot open the picker."""
        placed = self._add(
            {
                "type": "mc",
                "text": "2+2",
                "options": ["1", "2", "3", "4"],
                "correct_index": 3,
            }
        )
        self.school.ensure_live_session_items(self.session_id)
        item = next(
            row
            for row in self.school.list_live_session_items(self.session_id)
            if str((row.get("item") or {}).get("text") or "") == "2+2"
        )
        rv = self._options(int(item["id"]))
        self.assertEqual(rv.status_code, 400)
        missing = self._options(999999)
        self.assertIn(missing.status_code, {400, 404})
        del placed

    def test_bonus_change_after_answers_copies_the_question(self) -> None:
        """The same copy path as the votable flag runs when a bonus changes."""
        placed = self._add(
            {
                "type": "poll",
                "text": "Which graph fits?",
                "answer_with": "text",
                "votable": True,
                "vote_bonus": 0.25,
                "win_bonus": 0.25,
                "save_to_bank": True,
                "bank_scope": "M1",
            }
        )
        question_id = int(placed["source_question_id"])
        placement_key = str(placed["placement_key"])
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
                    f"item:{placement_key}",
                    self.ids[0],
                ),
            )
            self.school.conn.commit()
        bank_id = int(
            self.school.conn.execute(
                "SELECT bank_id FROM questions WHERE id = ?", (question_id,)
            ).fetchone()["bank_id"]
        )
        rv = self.client.patch(
            f"/api/staff/class/{self.class_id}/question-bank/{bank_id}/questions/{question_id}",
            json={
                "from_editor": True,
                "type": "poll",
                "text": "Which graph fits?",
                "answer_with": "text",
                "vote_bonus": 0.5,
                "win_bonus": 0.25,
            },
        )
        self.assertEqual(rv.status_code, 200, rv.get_data(as_text=True))
        saved = rv.get_json()["question"]
        self.assertTrue(saved["copied"])
        self.assertEqual(float(saved["vote_bonus"]), 0.5)
        self.assertNotEqual(int(saved["id"]), question_id)
        original = json.loads(
            self.school.conn.execute(
                "SELECT payload_json FROM questions WHERE id = ?", (question_id,)
            ).fetchone()["payload_json"]
        )
        self.assertEqual(float(original.get("vote_bonus") or 0.25), 0.25)

    def test_editor_copy_and_js_avoid_browser_storage(self) -> None:
        """Approved copy is in the form. The picker does not use web storage."""
        html = (LMS_DIR / "templates" / "partials" / "question_editor.html").read_text(
            encoding="utf-8"
        )
        self.assertIn("Voting", html)
        self.assertIn("Winning", html)
        self.assertIn('data-copy-key="voteBonusCopy"', html)
        self.assertIn("Bonus points are added to participation.", html)
        self.assertIn("Students have already answered. Saving this change makes a copy", html)
        picker = (LMS_DIR / "static" / "vote_picker.js").read_text(encoding="utf-8")
        self.assertNotIn("localStorage", picker)
        self.assertNotIn("sessionStorage", picker)
        self.assertIn("Pick answers for the vote", (LMS_DIR / "templates" / "staff" / "course.html").read_text(encoding="utf-8"))
        self.assertIn("Start a vote", (LMS_DIR / "static" / "staff_ap.js").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
