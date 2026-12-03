#!/usr/bin/env python3
"""MCK-608 (cap PR): vote bonus cap, exact awards, clear vote, chip double-count."""

from __future__ import annotations

import json
import unittest

from test_mck556_votable_picker import VotePickerFixture
from vote_build import BONUS_MAX, parse_bonus, stored_bonuses, vote_bonus_adjustment


def _tier1_parts(text: str) -> tuple[float, float]:
    raw = str(text or "0/0")
    if "/" not in raw:
        return 0.0, 0.0
    left, right = raw.split("/", 1)
    try:
        return float(left), float(right)
    except ValueError:
        return 0.0, 0.0


class Mck608BonusCapTests(VotePickerFixture):
    """Vote bonus cap and idempotent award rows."""

    def _build_vote_with_bonuses(
        self,
        *,
        texts: list[str],
        vote_bonus: float,
        win_bonus: float,
        keep: list[str] | None = None,
    ):
        """Like ``_build_colour_vote`` but with explicit bonus amounts on the source."""
        self._add(
            {
                "type": "poll",
                "text": "Favourite colour?",
                "answer_with": "text",
                "votable": True,
                "vote_bonus": vote_bonus,
                "win_bonus": win_bonus,
            }
        )
        source_prompt, source_live_id = self._publish("Favourite colour?")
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
            "vote_prompt": vote_prompt,
            "vote_live_id": vote_live_id,
            "options": [row for row in options if row["id"] in kept],
        }

    def test_bonus_cap_clamps_to_three(self) -> None:
        """Values above 3 clamp silently on the 0.05 grid."""
        self.assertEqual(BONUS_MAX, 3.0)
        self.assertEqual(parse_bonus(10), 3.0)
        self.assertEqual(parse_bonus("2.55"), 2.55)

    def test_stored_bonuses_clamps_without_raising(self) -> None:
        """Legacy stored amounts above the cap clamp at read time."""
        payload = {"vote_bonus": 10, "win_bonus": 5}
        got = stored_bonuses(payload)
        self.assertEqual(got["vote_bonus"], 3.0)
        self.assertEqual(got["win_bonus"], 3.0)

    def test_exact_vote_and_win_bonuses_once(self) -> None:
        """Each voter gets vote_bonus once; each winner gets win_bonus once."""
        self._use_real_session()
        vote_bonus = 2.0
        win_bonus = 1.5
        built = self._build_vote_with_bonuses(
            texts=["blue", "red"],
            vote_bonus=vote_bonus,
            win_bonus=win_bonus,
            keep=["blue", "red"],
        )
        letters = {
            row["text"].casefold(): "AB"[index] for index, row in enumerate(built["options"])
        }
        self.school.submit_live_prompt_response(
            built["vote_prompt"], self.ids[0], {"choice": letters["blue"]}
        )
        self.school.submit_live_prompt_response(
            built["vote_prompt"], self.ids[1], {"choice": letters["blue"]}
        )
        self.school.close_live_session_item(self.session_id, built["vote_live_id"])
        by_student: dict[int, list[tuple[str, float]]] = {}
        for row in self._bonus_rows():
            payload = json.loads(row["answer_json"] or "{}")
            by_student.setdefault(int(row["student_id"]), []).append(
                (row["source"], float(payload.get("points") or 0))
            )
        self.assertEqual(
            by_student[self.ids[0]],
            [("vote_bonus", vote_bonus), ("win_bonus", win_bonus)],
        )
        self.assertEqual(by_student[self.ids[1]], [("vote_bonus", vote_bonus)])

    def test_clear_vote_removes_vote_bonus_row(self) -> None:
        """Changing a vote to blank drops the submit-time vote bonus row."""
        self._use_real_session()
        built = self._build_colour_vote(texts=["blue", "red"], keep=["blue", "red"])
        self.school.submit_live_prompt_response(
            built["vote_prompt"], self.ids[0], {"choice": "A"}
        )
        self.assertEqual(len(self._bonus_rows("vote_bonus")), 1)
        self.school.submit_live_prompt_response(
            built["vote_prompt"], self.ids[0], {"choice": ""}
        )
        self.assertEqual(len(self._bonus_rows("vote_bonus")), 0)

    def test_voter_bonus_not_doubled_in_chip(self) -> None:
        """Voting adds bonus only; the vote MC does not score like a normal MC."""
        self._use_real_session()
        built = self._build_colour_vote(texts=["blue", "red"], keep=["blue", "red"])
        before = _tier1_parts(
            self.school.student_live_engagement_fields(
                self.class_id, self.session_id, self.ids[1]
            ).get("tier1")
        )
        self.school.submit_live_prompt_response(
            built["vote_prompt"], self.ids[1], {"choice": "A"}
        )
        after = _tier1_parts(
            self.school.student_live_engagement_fields(
                self.class_id, self.session_id, self.ids[1]
            ).get("tier1")
        )
        self.school.close_live_session_item(self.session_id, built["vote_live_id"])
        self.assertEqual(before[1], after[1])
        self.assertAlmostEqual(after[0] - before[0], 0.25, places=2)


if __name__ == "__main__":
    unittest.main()