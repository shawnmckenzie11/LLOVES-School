#!/usr/bin/env python3
"""MCK-610: read-only live Explore grid for the Class List."""

from __future__ import annotations

import subprocess
import sys
import unittest
from pathlib import Path
from typing import Any

LMS_DIR = Path(__file__).resolve().parent
if str(LMS_DIR) not in sys.path:
    sys.path.insert(0, str(LMS_DIR))

import lesson_slides_explore as explore
from test_rank_challenge_mck171 import ChallengeHarness

STATIC = LMS_DIR / "static"


class LiveClassListGridTests(ChallengeHarness):
    """Closed individual questions become columns; scores reuse Explore code."""

    def _individual(self, body: dict[str, Any]) -> dict[str, Any]:
        row = self._add(body)
        rv = self.client.post(
            f"/api/live-sessions/{self.session_id}/items/{row['id']}/publish",
            json={"publish_mode": "individual"},
        )
        self.assertEqual(rv.status_code, 200, rv.get_data(as_text=True)[:200])
        return rv.get_json()["item"]

    def _answer(self, item: dict[str, Any], name: str, choice: str) -> None:
        prompt = self.school._prompt_for_live_item(self._live(item))
        self.school.submit_live_prompt_response(
            int(prompt["id"]), self.ids[name], {"choice": choice}
        )

    def _grid(self):
        return self.client.get(f"/api/live-sessions/{self.session_id}/class-list-grid")

    def _mc(self, text: str) -> dict[str, Any]:
        return self._individual(
            {"type": "mc", "text": text, "options": ["2", "1", "-2", "0"], "correct_index": 0}
        )

    def test_open_question_is_not_a_column_until_it_closes(self) -> None:
        item = self._mc("Slope?")
        self._answer(item, "Ava", "A")
        self.assertEqual(self._grid().get_json()["questions"], [])
        self._close(item)
        grid = self._grid().get_json()
        self.assertEqual([q["number"] for q in grid["questions"]], [1])

    def test_cells_score_and_participation_match_explore_code(self) -> None:
        first = self._mc("Slope?")
        self._answer(first, "Ava", "A")
        self._answer(first, "Ben", "B")
        self._close(first)
        second = self._mc("Slope again?")
        self._answer(second, "Ava", "A")
        self._close(second)
        grid = self._grid().get_json()
        by_id = {row["student_id"]: row for row in grid["students"]}
        ava, ben, cy = (by_id[self.ids[n]] for n in ("Ava", "Ben", "Cy"))
        self.assertEqual(
            [(c["participated"], c["correct"]) for c in ava["cells"]],
            [(True, True), (True, True)],
        )
        self.assertEqual(
            [(c["participated"], c["correct"]) for c in ben["cells"]],
            [(True, False), (False, False)],
        )
        self.assertEqual(ava["score"], {"n": 2, "of": 2})
        self.assertEqual(ben["score"], {"n": 0, "of": 2})
        self.assertEqual(cy["score"], {"n": 0, "of": 2})
        # Participation is the chip Explore shows for the run.
        for name in ("Ava", "Ben", "Cy"):
            row = by_id[self.ids[name]]
            chip = explore.live_chip_participation_totals(
                self.school, self.class_id, self.session_id, self.ids[name]
            )
            self.assertEqual((row["participation"]["n"], row["participation"]["of"]), chip, name)

    def test_unkeyed_and_group_items_do_not_score_or_appear(self) -> None:
        poll = self._individual({"type": "poll", "text": "Fav?", "options": ["a", "b"]})
        self._answer(poll, "Ava", "A")
        self._close(poll)
        group = self._publish(self._add({"type": "mc", "text": "Team?", "options": ["x", "y", "z", "w"], "correct_index": 0}))
        self._close(group)
        grid = self._grid().get_json()
        self.assertEqual(len(grid["questions"]), 1)
        self.assertFalse(grid["questions"][0]["has_correct"])
        ava = next(r for r in grid["students"] if r["student_id"] == self.ids["Ava"])
        self.assertEqual(ava["score"], {"n": 0, "of": 0})
        self.assertEqual(len(ava["cells"]), 1)

    def test_payload_has_no_answers_and_is_cached_by_revision(self) -> None:
        item = self._mc("Slope?")
        self._answer(item, "Ava", "A")
        self._close(item)
        first = self._grid()
        self.assertEqual(first.headers.get("Cache-Control"), "no-store")
        body = first.get_data(as_text=True)
        for banned in ("answer", "correct_index", "response_json", "email", "codename"):
            self.assertNotIn(f'"{banned}"', body)
        before = explore.live_explore_signature(self.school, self.session_id)
        again = explore.live_explore_payload(self.school, self.session_id)
        self.assertIs(again, explore.live_explore_payload(self.school, self.session_id))
        self.assertEqual(before, explore.live_explore_signature(self.school, self.session_id))

    def test_student_cannot_read_grid(self) -> None:
        rv = self.students["Ava"].get(f"/api/live-sessions/{self.session_id}/class-list-grid")
        self.assertIn(rv.status_code, (302, 401, 403))

    def test_signature_includes_engagement_rev_and_roster(self) -> None:
        before = explore.live_explore_signature(self.school, self.session_id)
        self.assertEqual(len(before), 5)
        self.assertGreater(before[4], 0)
        first = explore.live_explore_payload(self.school, self.session_id)
        with self.school._lock:
            self.school.conn.execute(
                "UPDATE live_class_sessions SET engagement_rev = COALESCE(engagement_rev, 0) + 1 WHERE id = ?",
                (self.session_id,),
            )
            self.school.conn.commit()
        self.assertNotEqual(before, explore.live_explore_signature(self.school, self.session_id))
        again = explore.live_explore_payload(self.school, self.session_id)
        self.assertIsNot(first, again)


class ClassListUiSourceTests(unittest.TestCase):
    """The Class List is read-only: no +1, no Team +1, no Responses & points."""

    def setUp(self) -> None:
        self.js = (STATIC / "staff_ap.js").read_text(encoding="utf-8")
        self.html = (LMS_DIR / "templates" / "staff" / "course.html").read_text(encoding="utf-8")

    def test_no_manual_award_buttons(self) -> None:
        self.assertNotIn('class="ap-att-plus"', self.js)
        self.assertNotIn("data-award-consensus", self.js)
        self.assertNotIn("Responses &amp; points", self.js)
        self.assertNotIn('$("ap-att-list")?.addEventListener("click"', self.js)

    def test_columns_replace_game_with_participation_and_score(self) -> None:
        self.assertIn("ap-att-col-part", self.html)
        self.assertIn(">Course<", self.html)
        self.assertIn("ap-att-col-score", self.html)
        self.assertNotIn("ap-att-col-game", self.html)
        self.assertIn("/class-list-grid", self.js)

    def test_grid_fetches_on_close_and_on_open(self) -> None:
        self.assertIn("void syncClassListGrid(true);", self.js)
        adopt = self.js.split("function adoptLiveItemsSnapshot(")[1].split("\nfunction ")[0]
        self.assertIn("void syncClassListGrid();", adopt)
        close = self.js.split("async function closeLifecycleItem(")[1].split(
            "async function endLifecycleVoting("
        )[0]
        self.assertIn("void syncClassListGrid();", close)
        self.assertIn("adoptLiveItem(result?.item)", close)

    def test_student_view_uses_neutral_dots_like_hide_key(self) -> None:
        self.assertIn("hideKeyOn() || studentViewOn()", self.js)
        start = self.js.index("onChange: () => {")
        end = self.js.index("},", start)
        self.assertIn("renderAttendanceList()", self.js[start:end])

    def test_questions_are_newest_first_and_chip_counts_hidden(self) -> None:
        self.assertIn("classListQuestionOrder", self.js)
        self.assertIn("+${count} earlier", self.js)
        self.assertIn("Show ${count} earlier questions", self.js)
        self.assertIn("CLASS_LIST_Q_COL_PX = 56", self.js)
        self.assertIn(">Course<", self.js)

    def test_failed_grid_fetch_does_not_retry_every_tick(self) -> None:
        self.assertIn("classListGrid.sig = sig", self.js)
        node = STATIC / "class_list_grid.test.mjs"
        result = subprocess.run(
            ["node", str(node)],
            cwd=str(STATIC),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
        self.assertIn("ok", result.stdout)

    def test_poll_never_fetches_the_grid(self) -> None:
        start = self.js.index("async function pollLiveSessionAttendees")
        end = self.js.index("\nasync function ", start + 10)
        self.assertNotIn("class-list-grid", self.js[start:end])
        self.assertNotIn("syncClassListGrid", self.js[start:end])

    def test_client_signature_is_closed_item_ids_only(self) -> None:
        sig = self.js.split("function classListGridSignature(")[1].split(
            "\nasync function "
        )[0]
        self.assertIn('status || "") === "closed"', sig)
        self.assertNotIn("engagement_rev", sig)
        self.assertNotIn("roster", sig)
        self.assertIn("function classListChipOverlaysGrid(", self.js)
        self.assertIn("is-chip-in-head", self.js)


if __name__ == "__main__":
    unittest.main()
