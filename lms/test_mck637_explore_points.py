#!/usr/bin/env python3
"""MCK-637: Explore correctness is whole points from 0 to the question's point value."""

from __future__ import annotations

import json
import sys
import unittest

import lesson_slides_explore as ex
from test_mck548_explore import RUN, ExploreTests


class ExplorePointsTests(ExploreTests):
    """Same seeded run as MCK-548: MC and Numeric are 1 point each (unmarked)."""

    def _stamp_points(self, key: str, points: int) -> None:
        """Publish-time point value (MCK-635 marker) on one counted item."""
        row = self.school.conn.execute(
            "SELECT item_json FROM participation_items WHERE class_id = ? AND run_key = ? "
            "AND question_key = ?",
            (self.class_id, RUN, key),
        ).fetchone()
        body = json.loads(row[0])
        body.update({"live_points": points, "points_set_at_publish": points})
        self.school.conn.execute(
            "UPDATE participation_items SET item_json = ? WHERE class_id = ? AND run_key = ? "
            "AND question_key = ?",
            (json.dumps(body), self.class_id, RUN, key),
        )
        self.school.conn.commit()

    def _edit(self, key: str, sid: int, **kw):
        return ex.set_cell_change(
            self.school, self.class_id, RUN, key, sid,
            participated=True, correct=None, changed_by=None, **kw,
        )

    def _post(self, key: str, sid: int, points):
        client = self._teacher_client()
        body = {"run_key": RUN, "question_key": key, "student_id": sid,
                "participated": True, "points": points}
        return client.post(f"/api/classes/{self.class_id}/lesson-slides/explore/cell", json=body)

    def test_points_clamp_to_the_published_value_and_score_adds_them(self) -> None:
        self._stamp_points("item:mc", 4)
        ben = self.students[1]
        payload = ex.explore_payload(self.school, self.class_id, RUN)
        mc = next(q for q in payload["questions"] if q["question_key"] == "item:mc")
        self.assertEqual((mc["weight"], mc["max_points"]), (4, 4))
        out = self._edit("item:mc", ben, points=3)
        self.assertEqual((out["points"], out["max_points"], out["correct"]), (3, 4, False))
        self.assertEqual(self._edit("item:mc", ben, points=4)["correct"], True)
        self._edit("item:mc", ben, points=3)
        payload = ex.explore_payload(self.school, self.class_id, RUN)
        self.assertEqual(self._student(payload, ben)["score"], {"n": 3, "of": 4 + 1})

    def test_out_of_range_and_junk_points_are_a_400_and_nothing_is_written(self) -> None:
        ben = self.students[1]
        for bad in (2, -1, 1.5, "x", True):  # item:mc is 1 point
            res = self._post("item:mc", ben, bad)
            self.assertEqual(res.status_code, 400, bad)
        self.assertEqual(self._rows(), [])
        self.assertEqual(self._post("item:mc", ben, 0).status_code, 200)
        self.assertEqual(self._post("item:mc", ben, "1").status_code, 200)

    def test_poll_and_board_have_no_points_field(self) -> None:
        with self.assertRaises(ex.ExploreError):
            self._edit("item:poll", self.students[1], points=1)
        self.assertEqual(self._post("item:syw", self.students[1], 1).status_code, 400)

    def test_old_toggle_values_map_to_full_points_or_zero(self) -> None:
        self._stamp_points("item:num", 3)
        ava, ben = self.students
        self.school.conn.executemany(
            "INSERT INTO participation_cell_changes (class_id, run_key, question_key, student_id, "
            "participated, correct, changed_at) VALUES (?, ?, 'item:num', ?, 1, ?, 'x')",
            [(self.class_id, RUN, ava, 0), (self.class_id, RUN, ben, 1)],
        )
        self.school.conn.commit()
        cells = ex.read_run_cells(self.school, self.class_id, RUN, student_ids=[ava, ben])
        self.assertEqual(cells[(ava, "item:num")]["points"], 0)
        self.assertEqual(cells[(ben, "item:num")]["points"], 3)
        legacy = ex.set_cell_change(
            self.school, self.class_id, RUN, "item:num", ava,
            participated=True, correct=True, changed_by=None,
        )
        self.assertEqual(legacy["points"], 3)

    def test_edit_keeps_offered_and_session_scores(self) -> None:
        ava = self.students[0]
        scores = "SELECT * FROM session_scores ORDER BY rowid"
        before = ([tuple(r) for r in self.school.conn.execute(scores)],
                  ex.explore_payload(self.school, self.class_id, RUN)["students"][0]["participation"])
        self._edit("item:mc", ava, points=0)
        after = ([tuple(r) for r in self.school.conn.execute(scores)],
                 ex.explore_payload(self.school, self.class_id, RUN)["students"][0]["participation"])
        self.assertEqual(before, after)

    def test_old_database_gets_the_column_once(self) -> None:
        import sqlite3

        conn = sqlite3.connect(":memory:")
        conn.executescript(ex.SCHEMA.replace("    correct_points INTEGER,\n", ""))
        for _ in range(2):
            ex.ensure_schema(conn)
        names = [r[1] for r in conn.execute("PRAGMA table_info(participation_cell_changes)")]
        self.assertEqual(names.count("correct_points"), 1)


def load_tests(loader, tests, pattern):
    """Run only this file's tests, not the MCK-548 tests the fixture class carries."""
    own = [n for n in vars(ExplorePointsTests) if n.startswith("test_")]
    return unittest.TestSuite(ExplorePointsTests(n) for n in own)


if __name__ == "__main__":
    unittest.main()
