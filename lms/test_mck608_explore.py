#!/usr/bin/env python3
"""MCK-608 (Explore PR): record tables, purge, chip-aligned Explore totals."""

from __future__ import annotations

import json
import unittest

import lesson_slides_explore as explore
from test_mck556_votable_picker import VotePickerFixture


def _tier_parts(text: str) -> tuple[float, float]:
    raw = str(text or "0/0")
    if "/" not in raw:
        return 0.0, 0.0
    left, right = raw.split("/", 1)
    try:
        return float(left), float(right)
    except ValueError:
        return 0.0, 0.0


class Mck608ExploreTests(VotePickerFixture):
    """Explore participation matches the in-class chip plus teacher cell edits."""

    def _run_key(self) -> str:
        row = self.school.get_live_session(self.session_id)
        return str(row["run_key"])

    def test_purge_clears_record_tables(self) -> None:
        """Instance metric purge removes vote record rows with other participation."""
        key = self._run_key()
        cid = self.class_id
        with self.school._lock:
            self.school.conn.execute(
                """
                INSERT INTO participation_record_items (
                    class_id, run_key, live_module, live_slot, question_key,
                    item_json, prompt_kind, offered_at
                ) VALUES (?, ?, 'M1', 'C2', 'item:vote-x', '{}', 'mc', ?)
                """,
                (cid, key, "2026-01-01T00:00:00"),
            )
            self.school.conn.execute(
                """
                INSERT INTO participation_record_answers (
                    class_id, run_key, live_module, question_key, student_id,
                    source, answer_json, answered_at
                ) VALUES (?, ?, 'M1', 'item:vote-x', ?, 'live', '{}', ?)
                """,
                (cid, key, self.ids[0], "2026-01-01T00:00:00"),
            )
            self.school.conn.commit()
        self.school.conn.execute("BEGIN IMMEDIATE")
        try:
            self.school._purge_instance_metrics_unlocked(cid, key)
            self.school.conn.commit()
        except Exception:
            self.school.conn.rollback()
            raise
        for table in ("participation_record_items", "participation_record_answers"):
            left = self.school.conn.execute(
                f"SELECT COUNT(*) AS n FROM {table} WHERE class_id = ? AND run_key = ?",
                (cid, key),
            ).fetchone()["n"]
            self.assertEqual(int(left or 0), 0, table)

    def test_vote_rows_land_in_record_tables_only(self) -> None:
        """Vote MC capture does not add rows that ``_participation_counts`` would see."""
        self._use_real_session()
        built = self._build_colour_vote(texts=["blue", "red"], keep=["blue", "red"])
        self.school.submit_live_prompt_response(
            built["vote_prompt"], self.ids[0], {"choice": "A"}
        )
        self.school.close_live_session_item(self.session_id, built["vote_live_id"])
        self.school.end_live_class_session(self.session_id, record_participation=True)
        key = self._run_key()
        records = [
            str(r["question_key"])
            for r in self.school.conn.execute(
                "SELECT question_key FROM participation_record_items WHERE class_id = ? AND run_key = ?",
                (self.class_id, key),
            )
        ]
        self.assertTrue(records, "expected at least one vote record item")
        for qkey in records:
            graded = self.school.conn.execute(
                "SELECT 1 FROM participation_items WHERE class_id = ? AND run_key = ? AND question_key = ?",
                (self.class_id, key, qkey),
            ).fetchone()
            self.assertIsNone(graded, qkey)

    def test_explore_participation_matches_weekly_module_counts(self) -> None:
        """Explore run totals match the weekly module numerator (bonuses included)."""
        self._use_real_session()
        built = self._build_colour_vote(texts=["blue", "red"], keep=["blue", "red"])
        self.school.submit_live_prompt_response(
            built["vote_prompt"], self.ids[0], {"choice": "A"}
        )
        self.school.close_live_session_item(self.session_id, built["vote_live_id"])
        self.school.end_live_class_session(self.session_id, record_participation=True)
        key = self._run_key()
        sid = self.ids[0]
        weekly_n = float(
            self.school.participation_student_module_answered(self.class_id, "M1", sid)
        )
        weekly_o = int(
            self.school.participation_module_offered(
                self.class_id, "M1", include_individual=True, include_group=False
            )
        )
        payload = explore.explore_payload(self.school, self.class_id, key)
        row = next(s for s in payload["students"] if s["student_id"] == sid)
        self.assertAlmostEqual(float(row["participation"]["n"]), weekly_n, places=2)
        self.assertEqual(int(row["participation"]["of"]), weekly_o)

    def test_teacher_cell_edit_adjusts_chip_based_total(self) -> None:
        """Graded Explore edits add weighted delta on top of the chip numerator."""
        cells = {
            (1, "item:a"): {
                "raw": {"participated": True, "correct": True},
                "adjusted": {"participated": False, "correct": False},
            }
        }
        questions = [{"question_key": "item:a", "weight": 2}]
        delta = explore.run_graded_cell_participation_delta(cells, questions, 1)
        self.assertEqual(delta, -2.0)
        chip_earned, chip_offered = 1.25, 1
        total_n = chip_earned + delta
        self.assertAlmostEqual(total_n, -0.75)



    def test_explore_parity_weekly_report_and_module_card(self) -> None:
        """Ended run: Explore totals match weekly participation and the module card."""
        self._use_real_session()
        self._add(
            {
                "type": "mc",
                "text": "2+2",
                "options": ["1", "2", "3", "4"],
                "correct_index": 3,
            }
        )
        mc_prompt, mc_live = self._publish("2+2")
        self.school.submit_live_prompt_response(mc_prompt, self.ids[0], {"choice": "D"})
        self.school.close_live_session_item(self.session_id, mc_live)
        built = self._build_colour_vote(texts=["blue", "red"], keep=["blue", "red"])
        letters = {
            row["text"].casefold(): "AB"[i] for i, row in enumerate(built["options"])
        }
        self.school.submit_live_prompt_response(
            built["vote_prompt"], self.ids[0], {"choice": letters["blue"]}
        )
        self.school.submit_live_prompt_response(
            built["vote_prompt"], self.ids[1], {"choice": letters["blue"]}
        )
        self.school.close_live_session_item(self.session_id, built["vote_live_id"])
        self.school.end_live_class_session(self.session_id, record_participation=True)
        key = self._run_key()
        sid = self.ids[0]
        mod = "M1"
        payload = explore.explore_payload(self.school, self.class_id, key)
        row = next(s for s in payload["students"] if s["student_id"] == sid)
        explore_n = float(row["participation"]["n"])
        explore_of = float(row["participation"]["of"])
        weekly_n = float(self.school.participation_student_module_answered(self.class_id, mod, sid))
        weekly_o = int(
            self.school.participation_module_offered(
                self.class_id, mod, include_individual=True, include_group=False
            )
        )
        report = self.school.class_participation(self.class_id)
        rep_row = next(s for s in report["students"] if s["student_id"] == sid)
        rep_cell = rep_row["modules"][mod]
        module_card = self.school.student_module_participation(self.class_id, sid, mod)
        self.assertAlmostEqual(explore_n, weekly_n, places=2)
        self.assertAlmostEqual(explore_n, float(rep_cell["answered"]), places=2)
        self.assertAlmostEqual(explore_n, float(module_card["answered"]), places=2)
        self.assertEqual(int(explore_of), weekly_o)
        self.assertEqual(int(explore_of), int(rep_cell["offered"]))
        self.assertGreaterEqual(explore_n, float(explore_of))

    def test_run_chip_combines_every_live_session_row(self) -> None:
        """A newer empty session row must not hide an older session's chip."""
        self._use_real_session()
        built = self._build_colour_vote(texts=["blue", "red"], keep=["blue", "red"])
        self.school.submit_live_prompt_response(
            built["vote_prompt"], self.ids[0], {"choice": "A"}
        )
        self.school.close_live_session_item(self.session_id, built["vote_live_id"])
        self.school.end_live_class_session(self.session_id, record_participation=True)
        key = self._run_key()
        sid = self.ids[0]
        single = explore.run_chip_participation_totals(self.school, self.class_id, key, sid)
        self.assertIsNotNone(single)
        with self.school._lock:
            base = self.school.conn.execute(
                "SELECT * FROM live_class_sessions WHERE id = ?",
                (self.session_id,),
            ).fetchone()
            self.school.conn.execute(
                """
                INSERT INTO live_class_sessions (
                    class_id, offering_id, teacher_user_id, run_key, status,
                    started_at, ended_at, is_test, session_code
                ) VALUES (?, ?, ?, ?, 'ended', ?, ?, ?, ?)
                """,
                (
                    int(base["class_id"]),
                    int(base["offering_id"]),
                    int(base["teacher_user_id"]),
                    str(base["run_key"]),
                    str(base["ended_at"] or base["started_at"]),
                    str(base["ended_at"] or base["started_at"]),
                    int(base["is_test"] or 0),
                    "dup-same-run",
                ),
            )
            self.school.conn.commit()
        combined = explore.run_chip_participation_totals(self.school, self.class_id, key, sid)
        self.assertIsNotNone(combined)
        self.assertAlmostEqual(combined[0], single[0], places=2)
        self.assertEqual(combined[1], single[1])

if __name__ == "__main__":
    unittest.main()