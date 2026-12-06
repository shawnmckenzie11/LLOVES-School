#!/usr/bin/env python3
"""MCK-634: Explore edits on Show Your Work with live partial credit (a 2-of-3 board).

Uses the MCK-65 real-End fixture so the chip, weekly report and module total
all read the same seeded run. Nothing here reads production.
"""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from unittest import mock

LMS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(LMS_DIR))
sys.path.insert(0, str(LMS_DIR.parent))
os.environ.pop("GOOGLE_CLIENT_ID", None)
os.environ.setdefault("ALLOW_DEV_VERIFICATION_CODE", "1")

import engagement_report_data as ERD  # noqa: E402
import lesson_slides_explore as EX  # noqa: E402
from test_engagement_report_mck65 import LoaderFixture  # noqa: E402

SYW = {"text": "Show it", "type": "poll", "answer_with": "board", "live_points": 3}
KEY = "item:q5"


class PartialCreditTests(LoaderFixture, unittest.TestCase):
    """Aspen has MC, Numeric and Ranking (1 each) plus a 3-point board with 2 earned live."""

    def setUp(self) -> None:
        super().setUp()
        self._item(self.run_a, KEY, "poll", SYW)
        self._answer(self.run_a, KEY, self.aspen, "live", "2026-12-01T15:05:00")
        self._sql(
            "INSERT INTO board_poll_credit (run_key, prompt_id, student_id, question_key, worth, "
            "completed, delta, updated_at) VALUES (?, 1, ?, ?, 3, 1, -1, '2026-12-01T14:59:00')",
            (self.run_a, self.aspen, KEY),
        )
        self._run_row(self.run_a)
        self._sql(
            "INSERT INTO catchup_links (token, class_id, run_key, live_module, live_slot, "
            "created_at, updated_at) VALUES ('tok634', ?, ?, 'M1', 'C1', ?, ?)",
            (self.cid, self.run_a, "2026-12-01T15:00:00", "2026-12-01T15:00:00"),
        )

    def _set(self, student: int, participated: bool) -> dict:
        return EX.set_cell_change(
            self.school, self.cid, self.run_a, KEY, student,
            participated=participated, correct=None, changed_by=int(self.teacher["id"]),
        )

    def _undo(self, student: int) -> None:
        EX.clear_cell_change(self.school, self.cid, self.run_a, KEY, student)

    def _official(self, student: int | None = None) -> tuple[float, int]:
        return EX.official_run_participation(
            self.school, self.cid, self.run_a, student or self.aspen
        )

    def _module(self) -> float:
        return self.school.participation_student_module_answered(self.cid, "M1", self.aspen)

    def _gradebook(self) -> float:
        grid = self.school.class_participation(self.cid)
        row = next(r for r in grid["students"] if r["student_id"] == self.aspen)
        return row["modules"]["M1"]["answered"]

    def _weekly(self) -> dict:
        return self._report(self.aspen)["quick"]["individual"]["official"]

    def _live_chip(self, earned: float = 5.0, offered: int = 7):
        """Stand in for the in-class chip with MC, Numeric and Ranking (3) plus the board's 2 live."""
        return mock.patch.object(
            EX, "run_chip_participation_totals", return_value=(earned, offered)
        )

    def test_cell_carries_the_live_earned_credit(self) -> None:
        """The cell exposes 2 of 3 live as a top-level read-only field."""
        cell = EX.read_run_cells(self.school, self.cid, self.run_a, student_ids=[self.aspen])[
            (self.aspen, KEY)
        ]
        self.assertEqual(cell["live_earned"], 2)
        payload = EX.explore_payload(self.school, self.cid, self.run_a)
        row = next(s for s in payload["students"] if s["student_id"] == self.aspen)
        out = next(c for c in row["cells"] if c["question_key"] == KEY)
        self.assertEqual((out["live_earned"], out["live_possible"]), (2, 3))

    def test_off_removes_only_the_live_earned_credit_in_the_official_total(self) -> None:
        """2 of 3 live then Participated off: -2 (not -3); siblings keep their 3; undo restores."""
        with self._live_chip():
            self.assertEqual(self._official(), (5.0, 7))
            week_before = self._weekly()
            self._set(self.aspen, False)
            self.assertEqual(self._official(), (3.0, 7))
            week_after = self._weekly()
            self.assertEqual(week_before["answered"] - week_after["answered"], 2)
            self.assertEqual(week_before["offered"], week_after["offered"])
            self._undo(self.aspen)
            self.assertEqual(self._official(), (5.0, 7))

    def test_off_never_goes_negative_on_the_real_chip(self) -> None:
        """The seeded chip carries only the board's 2 credit; off lands on 0, not below."""
        self.assertEqual(self._official(), (2.0, 0))
        self._set(self.aspen, False)
        self.assertEqual(self._official(), (0.0, 0))
        self.assertEqual(self._weekly(), {"answered": 0.0, "offered": 0})

    def test_report_path_without_live_credit_drops_the_board_weight(self) -> None:
        """With no chip the report base counts the board at its full weight; off removes 3."""
        with mock.patch.object(EX, "run_chip_participation_totals", return_value=None):
            before = self._official()
            self._set(self.aspen, False)
            after = self._official()
        self.assertEqual((before[0] - after[0], before[1] - after[1]), (3.0, 0))

    def test_module_and_gradebook_totals_drop_the_item_and_its_nudge(self) -> None:
        """Module total 3+3 answered, -1 nudge = 5; off removes the board and its nudge: 3."""
        self.assertEqual((self._module(), self._gradebook()), (5, 5))
        self._set(self.aspen, False)
        self.assertEqual((self._module(), self._gradebook()), (3, 3))
        self._undo(self.aspen)
        self.assertEqual((self._module(), self._gradebook()), (5, 5))

    def test_module_total_is_floored_at_zero(self) -> None:
        """A student with only a negative nudge shows 0, never below."""
        self.assertEqual(self.school.participation_student_module_answered(self.cid, "M1", self.cedar), 0)
        self._sql(
            "INSERT INTO board_poll_credit (run_key, prompt_id, student_id, question_key, worth, "
            "completed, delta, updated_at) VALUES (?, 1, ?, ?, 3, 0, -2, '2026-12-01T14:59:00')",
            (self.run_a, self.cedar, KEY),
        )
        self.assertEqual(self.school.participation_student_module_answered(self.cid, "M1", self.cedar), 0)

    def test_participated_on_cannot_raise_a_partial_board_to_full(self) -> None:
        """Turning on a 2/3 cell changes nothing and bulk full participation skips it."""
        with self._live_chip():
            self._set(self.aspen, True)
            self.assertEqual(self._official(), (5.0, 7))
            self._undo(self.aspen)
            EX.give_full_participation(
                self.school, self.cid, self.run_a, changed_by=None, student_ids=[self.aspen]
            )
            # Bulk fills the one missed item (the unanswered MC) and leaves the 2/3 board.
            self.assertEqual(self._official(), (6.0, 7))
        with self.school._lock:
            rows = self.school.conn.execute(
                "SELECT 1 FROM participation_cell_changes WHERE question_key = ? AND student_id = ?",
                (KEY, self.aspen),
            ).fetchall()
        self.assertEqual(rows, [])

    def test_offered_never_moves_on_a_cell_edit(self) -> None:
        """On for a student with no live response, and off for one with credit: offered holds."""
        before = {s: self._official(s)[1] for s in (self.aspen, self.cedar)}
        self._set(self.cedar, True)
        self._set(self.aspen, False)
        after = {s: self._official(s)[1] for s in (self.aspen, self.cedar)}
        self.assertEqual(before, after)
        with self.school._lock:
            offered = self.school.participation_run_offered(
                self.cid, self.run_a, include_individual=True, include_group=False
            )
        self._undo(self.cedar)
        with self.school._lock:
            again = self.school.participation_run_offered(
                self.cid, self.run_a, include_individual=True, include_group=False
            )
        self.assertEqual(offered, again)

    def test_off_when_the_item_is_not_in_the_chip_base_floors_over_sibling_credit(self) -> None:
        """Catch-up answers have no live_earned, so off subtracts the full weight.

        A chip base of 2 (sibling credit) minus this 3-point board floors at 0,
        wiping that sibling credit. Same as main for a catch-up MC. Pinned,
        not changed (MCK-634).
        """
        self._answer(self.run_a, KEY, self.cedar, "catchup", "2026-12-02T16:00:00")
        with mock.patch.object(EX, "run_chip_participation_totals", return_value=(2.0, 7)):
            self.assertEqual(self._official(self.cedar), (2.0, 7))
            self._set(self.cedar, False)
            self.assertEqual(self._official(self.cedar), (0.0, 7))


if __name__ == "__main__":
    unittest.main()
