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

    def test_explore_participation_matches_live_chip(self) -> None:
        """Explore run total matches the tier-1 chip (bonuses included)."""
        self._use_real_session()
        built = self._build_colour_vote(texts=["blue", "red"], keep=["blue", "red"])
        self.school.submit_live_prompt_response(
            built["vote_prompt"], self.ids[0], {"choice": "A"}
        )
        self.school.close_live_session_item(self.session_id, built["vote_live_id"])
        self.school.end_live_class_session(self.session_id, record_participation=True)
        key = self._run_key()
        sid = self.ids[0]
        chip = self.school.student_live_engagement_fields(
            self.class_id, self.session_id, sid
        )["tier1"]
        earned, offered = _tier_parts(chip)
        payload = explore.explore_payload(self.school, self.class_id, key)
        row = next(s for s in payload["students"] if s["student_id"] == sid)
        self.assertAlmostEqual(float(row["participation"]["n"]), earned, places=2)
        self.assertEqual(int(row["participation"]["of"]), int(offered))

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


if __name__ == "__main__":
    unittest.main()