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


class VotePickerFixture(unittest.TestCase):
    """Shared staff fixture and helpers for votable picker tests."""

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

    def _bonus_rows(self, source: str | None = None) -> list[dict]:
        """Participation bonus rows for this class, no names."""
        sql = """
            SELECT question_key, student_id, source, answer_json, run_key, live_module
            FROM participation_answers
            WHERE class_id = ? AND source IN ('vote_bonus', 'win_bonus')
        """
        params: list = [self.class_id]
        if source is not None:
            sql += " AND source = ?"
            params.append(source)
        with self.school._lock:
            rows = self.school.conn.execute(sql, params).fetchall()
        return [dict(row) for row in rows]

    def _source_answer_count(self, question_key: str) -> int:
        """How many non-bonus participation rows exist for one question."""
        with self.school._lock:
            row = self.school.conn.execute(
                """
                SELECT COUNT(*) AS n FROM participation_answers
                WHERE class_id = ? AND question_key = ?
                  AND source NOT IN ('vote_bonus', 'win_bonus')
                """,
                (self.class_id, question_key),
            ).fetchone()
        return int(row["n"] or 0)

    def _reopen_item(self, live_item_id: int) -> None:
        """Flip a closed item back to active so it can be closed again."""
        with self.school._lock:
            self.school.conn.execute(
                """
                UPDATE live_session_items
                SET status = 'active', closed_at = NULL, updated_at = updated_at
                WHERE id = ? AND live_session_id = ?
                """,
                (int(live_item_id), self.session_id),
            )
            self.school.conn.commit()

    def _build_colour_vote(
        self, *, texts: list[str], keep: list[str] | None = None, stem: str = "Favourite colour?"
    ):
        """Publish a votable poll, collect answers, and build the vote MC."""
        self._add(
            {
                "type": "poll",
                "text": stem,
                "answer_with": "text",
                "votable": True,
                "vote_bonus": 0.25,
                "win_bonus": 0.5,
            }
        )
        source_prompt, source_live_id = self._publish(stem)
        for sid, text in zip(self.ids, texts):
            self.school.submit_live_prompt_response(source_prompt, sid, {"text": text})
        listing = self._options(source_live_id).get_json()
        options = listing["options"]
        if keep is None:
            kept = [row["id"] for row in options]
        else:
            wanted = {token.casefold() for token in keep}
            kept = [row["id"] for row in options if row["text"].casefold() in wanted]
        rv = self._build(source_live_id, kept)
        self.assertEqual(rv.status_code, 200, rv.get_data(as_text=True))
        placement = rv.get_json()["placement"]
        vote_prompt, vote_live_id = self._publish(placement["item"]["text"])
        return {
            "source_live_id": source_live_id,
            "source_prompt": source_prompt,
            "source_item_id": str(
                (self.school.get_live_session_item(self.session_id, source_live_id).get("item") or {}).get("item_id")
                or (self.school.get_live_session_item(self.session_id, source_live_id).get("item") or {}).get("id")
                or ""
            ),
            "source_placement": str(
                self.school.get_live_session_item(self.session_id, source_live_id).get("placement_key") or ""
            ),
            "vote_prompt": vote_prompt,
            "vote_live_id": vote_live_id,
            "placement": placement,
            "options": [row for row in options if row["id"] in kept],
        }

    def _use_real_session(self) -> None:
        """End the test run and open a counted live class on the same roster."""
        with self.school._lock:
            row = self.school.conn.execute(
                "SELECT teacher_user_id FROM live_class_sessions WHERE id = ?",
                (self.session_id,),
            ).fetchone()
        teacher_id = int(row["teacher_user_id"])
        self.school.end_live_class_session(self.session_id, record_participation=False)
        live = self.school.start_live_class_session(
            self.class_id, teacher_id, is_test=False
        )
        self.session_id = int(live["id"])
        self.client.post(
            f"/api/live-sessions/{self.session_id}/teacher-state",
            json={"live_module": "M1", "live_slot": "C2", "stage": "round"},
        )
        for name, sid in zip(("S1", "S2", "S3", "S4"), self.ids):
            self.school.join_live_class_session(self.session_id, sid, codename=name)

    def _placement_count(self) -> int:
        """Playlist rows for this class."""
        with self.school._lock:
            row = self.school.conn.execute(
                "SELECT COUNT(*) AS n FROM class_live_playlist_placements WHERE class_id = ?",
                (self.class_id,),
            ).fetchone()
        return int(row["n"])


class VotePickerTests(VotePickerFixture):
    """Poll merge, Show Your Work boards, keep rules, and student payloads."""

    def test_vote_close_awards_voting_and_winning_bonuses_once(self) -> None:
        """Voters get 0.25 once. Authors of the top answer get 0.5 once."""
        built = self._build_colour_vote(texts=["blue", "red", "green"], keep=["blue", "red", "green"])
        # Option order follows the picker. Map letters to texts.
        letters = {row["text"].casefold(): "ABC"[index] for index, row in enumerate(built["options"])}
        # Three votes for blue, none for the others, so blue wins.
        blue = letters["blue"]
        self.school.submit_live_prompt_response(built["vote_prompt"], self.ids[0], {"choice": blue})
        self.school.submit_live_prompt_response(built["vote_prompt"], self.ids[1], {"choice": blue})
        self.school.submit_live_prompt_response(built["vote_prompt"], self.ids[2], {"choice": blue})
        closed = self.school.close_live_session_item(self.session_id, built["vote_live_id"])
        self.assertEqual(closed["status"], "closed")
        voting = self._bonus_rows("vote_bonus")
        winning = self._bonus_rows("win_bonus")
        self.assertEqual(len(voting), 3)
        self.assertEqual({row["student_id"] for row in voting}, set(self.ids[:3]))
        self.assertTrue(all(json.loads(row["answer_json"]).get("points") == 0.25 for row in voting))
        # Only the author of the blue card wins. That is ids[0].
        self.assertEqual({row["student_id"] for row in winning}, {self.ids[0]})
        self.assertEqual(json.loads(winning[0]["answer_json"]).get("points"), 0.5)
        vote_keys = {row["question_key"] for row in voting + winning}
        source_key = f"item:{built['source_placement']}"
        self.assertTrue(all(key != source_key and key.startswith("item:") for key in vote_keys))
        # Source-question rows are not written or altered at close.
        self.assertEqual(self._source_answer_count(source_key), 0)
        # Re-close after a reopen and a re-vote must not stack.
        self._reopen_item(built["vote_live_id"])
        self.school.submit_live_prompt_response(built["vote_prompt"], self.ids[0], {"choice": blue})
        self.school.close_live_session_item(self.session_id, built["vote_live_id"])
        self.assertEqual(len(self._bonus_rows("vote_bonus")), 3)
        self.assertEqual(len(self._bonus_rows("win_bonus")), 1)
        self._reopen_item(built["vote_live_id"])
        self.school.close_live_session_item(self.session_id, built["vote_live_id"])
        self.assertEqual(len(self._bonus_rows("vote_bonus")), 3)
        self.assertEqual(len(self._bonus_rows("win_bonus")), 1)

    def test_tied_top_answers_all_win(self) -> None:
        """Every tied top answer counts as a win."""
        built = self._build_colour_vote(texts=["blue", "red", "green"], keep=["blue", "red", "green"])
        letters = {row["text"].casefold(): "ABC"[index] for index, row in enumerate(built["options"])}
        self.school.submit_live_prompt_response(
            built["vote_prompt"], self.ids[0], {"choice": letters["blue"]}
        )
        self.school.submit_live_prompt_response(
            built["vote_prompt"], self.ids[1], {"choice": letters["red"]}
        )
        self.school.close_live_session_item(self.session_id, built["vote_live_id"])
        voting = self._bonus_rows("vote_bonus")
        winning = self._bonus_rows("win_bonus")
        self.assertEqual({row["student_id"] for row in voting}, set(self.ids[:2]))
        self.assertEqual({row["student_id"] for row in winning}, set(self.ids[:2]))
        self.assertEqual(len(voting), 2)
        self.assertEqual(len(winning), 2)

    def test_removing_source_or_vote_wipes_bonus_rows(self) -> None:
        """wipe_removed_question drops bonus rows in the same transaction."""
        from board_poll_score import wipe_removed_question

        built = self._build_colour_vote(texts=["blue", "red"], keep=["blue", "red"])
        letters = {row["text"].casefold(): "AB"[index] for index, row in enumerate(built["options"])}
        self.school.submit_live_prompt_response(
            built["vote_prompt"], self.ids[0], {"choice": letters["blue"]}
        )
        self.school.submit_live_prompt_response(
            built["vote_prompt"], self.ids[1], {"choice": letters["blue"]}
        )
        self.school.close_live_session_item(self.session_id, built["vote_live_id"])
        self.assertGreater(len(self._bonus_rows()), 0)
        vote_item = self.school.get_live_session_item(self.session_id, built["vote_live_id"])
        vote_item_id = str((vote_item.get("item") or {}).get("item_id") or (vote_item.get("item") or {}).get("id") or "")
        # A live-style row on the source must survive wiping the vote.
        source_key = f"item:{built['source_placement']}"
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
                ) VALUES (?, ?, 'M1', ?, ?, 'live', '{"text":"blue"}', '2026-11-29T03:00:00')
                """,
                (self.class_id, str(session["run_key"] or ""), source_key, self.ids[0]),
            )
            self.school.conn.commit()
        wipe_removed_question(self.school, self.class_id, vote_item_id)
        self.assertEqual(self._bonus_rows(), [])
        self.assertEqual(self._source_answer_count(source_key), 1)

        # Rebuild a second vote and prove wiping the source also drops bonuses.
        built2 = self._build_colour_vote(
            texts=["blue", "red"], keep=["blue", "red"], stem="Second colour poll?"
        )
        letters = {row["text"].casefold(): "AB"[index] for index, row in enumerate(built2["options"])}
        self.school.submit_live_prompt_response(
            built2["vote_prompt"], self.ids[0], {"choice": letters["blue"]}
        )
        self.school.submit_live_prompt_response(
            built2["vote_prompt"], self.ids[1], {"choice": letters["red"]}
        )
        self.school.close_live_session_item(self.session_id, built2["vote_live_id"])
        self.assertGreater(len(self._bonus_rows()), 0)
        wipe_removed_question(self.school, self.class_id, built2["source_item_id"])
        self.assertEqual(self._bonus_rows(), [])

    def test_end_class_counts_bonuses_and_catchup_skips_the_vote(self) -> None:
        """Bonuses add to answered after End. The vote is not a catch-up item."""
        from participation_weight import item_counts_for_participation
        from vote_build import vote_bonus_adjustment

        self._use_real_session()
        self._add(
            {
                "type": "mc",
                "text": "2+2",
                "options": ["1", "2", "3", "4"],
                "correct_index": 3,
            }
        )
        mc_prompt, _mc_live = self._publish("2+2")
        for sid in self.ids:
            self.school.submit_live_prompt_response(mc_prompt, sid, {"choice": "D"})
        built = self._build_colour_vote(texts=["blue", "red"], keep=["blue", "red"])
        letters = {row["text"].casefold(): "AB"[index] for index, row in enumerate(built["options"])}
        self.school.submit_live_prompt_response(
            built["vote_prompt"], self.ids[0], {"choice": letters["blue"]}
        )
        self.school.submit_live_prompt_response(
            built["vote_prompt"], self.ids[1], {"choice": letters["blue"]}
        )
        self.school.close_live_session_item(self.session_id, built["vote_live_id"])
        vote_placement = str(built["placement"].get("placement_key") or "")
        before_end = len(self._bonus_rows())
        self.school.end_live_class_session(self.session_id, record_participation=True)
        self.assertEqual(len(self._bonus_rows()), before_end)
        vote_item = built["placement"]["item"]
        self.assertFalse(item_counts_for_participation("mc", vote_item))
        pairs = self.school.participation_module_counted_pairs(self.class_id, "M1")
        vote_key = f"item:{vote_placement}"
        self.assertFalse(any(vote_key in pair for pair in pairs))
        offered = self.school._individual_module_offered(self.class_id, "M1")
        self.assertGreaterEqual(offered, 1)
        self.assertEqual(vote_bonus_adjustment(self.school, self.class_id, "M1", self.ids[0]), 0.75)
        self.assertEqual(vote_bonus_adjustment(self.school, self.class_id, "M1", self.ids[1]), 0.25)
        self.assertEqual(vote_bonus_adjustment(self.school, self.class_id, "M1", self.ids[2]), 0.0)
        winner_answered = self.school.participation_student_module_answered(
            self.class_id, "M1", self.ids[0]
        )
        voter_only = self.school.participation_student_module_answered(
            self.class_id, "M1", self.ids[1]
        )
        silent = self.school.participation_student_module_answered(
            self.class_id, "M1", self.ids[2]
        )
        self.assertEqual(winner_answered, silent + 0.75)
        self.assertEqual(voter_only, silent + 0.25)
        self.assertGreaterEqual(silent, 1)
        links = self.school.list_catchup_links(self.class_id)
        self.assertTrue(links)
        token = str(links[0]["token"])
        for sid in self.ids[:3]:
            questions = self.school.catchup_questions(token, sid)
            stems = [str((q.get("content") or {}).get("text") or "") for q in questions]
            self.assertFalse(any(stem.startswith("Vote:") for stem in stems))
            self.assertFalse(
                any((q.get("content") or {}).get("vote_source") for q in questions)
            )

    def test_end_class_counts_bonuses_on_the_vote_module_not_the_current_one(self) -> None:
        """Vote in M6, then switch to M7: End still counts the bonuses in M6."""
        from vote_build import vote_bonus_adjustment

        self._use_real_session()
        self.client.post(
            f"/api/live-sessions/{self.session_id}/teacher-state",
            json={"live_module": "M6", "live_slot": "C2", "stage": "round"},
        )
        added = self.client.post(
            f"/api/staff/class/{self.class_id}/live-lessons/M6/C2/add-question",
            json={
                "type": "poll",
                "text": "Favourite colour?",
                "answer_with": "text",
                "votable": True,
                "vote_bonus": 0.25,
                "win_bonus": 0.5,
            },
        )
        self.assertLess(added.status_code, 400, added.get_data(as_text=True))
        source_prompt, source_live_id = self._publish("Favourite colour?")
        self.school.submit_live_prompt_response(source_prompt, self.ids[0], {"text": "blue"})
        self.school.submit_live_prompt_response(source_prompt, self.ids[1], {"text": "red"})
        listing = self._options(source_live_id).get_json()
        options = listing["options"]
        kept = [row["id"] for row in options]
        built = self._build(source_live_id, kept)
        self.assertEqual(built.status_code, 200, built.get_data(as_text=True))
        placement = built.get_json()["placement"]
        self.assertEqual(str(placement.get("module") or "").upper(), "M6")
        vote_prompt, vote_live_id = self._publish(placement["item"]["text"])
        letters = {row["text"].casefold(): "AB"[index] for index, row in enumerate(options)}
        self.school.submit_live_prompt_response(
            vote_prompt, self.ids[0], {"choice": letters["blue"]}
        )
        self.school.submit_live_prompt_response(
            vote_prompt, self.ids[1], {"choice": letters["blue"]}
        )
        self.client.post(
            f"/api/live-sessions/{self.session_id}/teacher-state",
            json={"live_module": "M7", "live_slot": "C2", "stage": "round"},
        )
        self.school.end_live_class_session(self.session_id, record_participation=True)
        rows = self._bonus_rows()
        self.assertGreater(len(rows), 0)
        self.assertEqual({str(row["live_module"] or "").upper() for row in rows}, {"M6"})
        self.assertEqual(vote_bonus_adjustment(self.school, self.class_id, "M6", self.ids[0]), 0.75)
        self.assertEqual(vote_bonus_adjustment(self.school, self.class_id, "M6", self.ids[1]), 0.25)
        self.assertEqual(vote_bonus_adjustment(self.school, self.class_id, "M7", self.ids[0]), 0.0)
        self.assertEqual(vote_bonus_adjustment(self.school, self.class_id, "M7", self.ids[1]), 0.0)
        self.assertEqual(
            self.school.participation_student_module_answered(self.class_id, "M6", self.ids[0]),
            self.school.participation_student_module_answered(self.class_id, "M6", self.ids[2]) + 0.75,
        )
        self.assertEqual(
            self.school.participation_student_module_answered(self.class_id, "M7", self.ids[0]),
            self.school.participation_student_module_answered(self.class_id, "M7", self.ids[2]),
        )

    def test_parse_bonus_snaps_and_rejects_the_range(self) -> None:
        """0.25 is the default. Values snap to 0.05 and stay in 0..3."""
        from vote_build import parse_bonus

        self.assertEqual(parse_bonus(None), 0.25)
        self.assertEqual(parse_bonus(""), 0.25)
        self.assertEqual(parse_bonus(0.23), 0.25)
        self.assertEqual(parse_bonus(1), 1.0)
        self.assertEqual(parse_bonus(0), 0.0)
        with self.assertRaises(ValueError):
            parse_bonus(-0.05)
        self.assertEqual(parse_bonus(1.05), 1.05)
        self.assertEqual(parse_bonus(10), 3.0)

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
        self.assertNotIn("participation_grade", cleaned)
        self.assertNotIn("key", cleaned)
        self.assertNotIn("correct_answer", cleaned)
        self.assertFalse(item.get("participation_grade", True))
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
                    self.assertNotIn("participation_grade", node)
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

    def test_zero_or_one_kept_is_blocked_and_many_kept_is_allowed(self) -> None:
        """The vote needs at least two kept answers and allows more than six."""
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
        kept = kept_options(extras, [row["id"] for row in extras])
        self.assertEqual(len(kept), len(extras))
        extras_many = extras + [
            {"id": "poll:extra7", "text": "h", "count": 1, "names": [], "student_ids": []},
            {"id": "poll:extra8", "text": "i", "count": 1, "names": [], "student_ids": []},
            {"id": "poll:extra9", "text": "j", "count": 1, "names": [], "student_ids": []},
        ]
        kept_many = kept_options(extras_many, [row["id"] for row in extras_many])
        self.assertEqual(len(kept_many), len(extras_many))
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
        self.assertTrue(all(str(row.get("image_url") or "").startswith("/api/live-sessions/") for row in options))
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
        for url in urls:
            self.assertIn("/board-snapshots/", url)
            self.assertNotIn("data:", url)
            self.assertNotIn("live-question-images", url)
        payload = json.dumps(item)
        self.assertNotIn("data:image", payload)
        cleaned = self.school._student_public_item_payload(item)
        self.assertEqual(len(cleaned.get("options_image_urls") or []), 2)
        self.assertNotIn("vote_option_sources", cleaned)
        for name in ("S1", "S2", "S3", "S4"):
            self.assertNotIn(name, json.dumps(cleaned))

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
        self.assertIn("Bonus for voting", html)
        self.assertIn("Bonus for winning", html)
        self.assertIn('data-copy-key="voteBonusCopy"', html)
        self.assertIn("These add to participation.", html)
        self.assertIn("If answers tie, each one counts as a win.", html)
        self.assertIn("Students have already answered. Saving this change makes a copy", html)
        js = (LMS_DIR / "static" / "question_editor.js").read_text(encoding="utf-8")
        self.assertIn("These add to participation.", js)
        self.assertIn("If answers tie, each one counts as a win.", js)
        picker = (LMS_DIR / "static" / "vote_picker.js").read_text(encoding="utf-8")
        self.assertNotIn("localStorage", picker)
        self.assertNotIn("sessionStorage", picker)
        self.assertIn("Pick answers for the vote", (LMS_DIR / "templates" / "staff" / "course.html").read_text(encoding="utf-8"))
        self.assertIn("Start a vote", (LMS_DIR / "static" / "staff_ap.js").read_text(encoding="utf-8"))

if __name__ == "__main__":
    unittest.main()
