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

    def test_clear_then_win_keeps_win_bonus_only_at_close(self) -> None:
        """Cleared vote drops vote bonus; winning authorship still earns win bonus."""
        self._use_real_session()
        self._add(
            {
                "type": "poll",
                "text": "Favourite colour?",
                "answer_with": "text",
                "votable": True,
                "vote_bonus": 0.25,
                "win_bonus": 0.25,
            }
        )
        source_prompt, source_live_id = self._publish("Favourite colour?")
        self.school.submit_live_prompt_response(source_prompt, self.ids[0], {"text": "blue"})
        self.school.submit_live_prompt_response(source_prompt, self.ids[1], {"text": "red"})
        listing = self._options(source_live_id).get_json()
        options = listing["options"]
        kept = [row["id"] for row in options]
        rv = self._build(source_live_id, kept)
        self.assertEqual(rv.status_code, 200)
        placement = rv.get_json()["placement"]
        vote_prompt, vote_live_id = self._publish(placement["item"]["text"])
        # Winning author votes, then clears; another vote keeps blue on top.
        self.school.submit_live_prompt_response(vote_prompt, self.ids[0], {"choice": "A"})
        voted = _tier1_parts(
            self.school.student_live_engagement_fields(
                self.class_id, self.session_id, self.ids[0]
            ).get("tier1")
        )
        self.school.submit_live_prompt_response(vote_prompt, self.ids[0], {"choice": ""})
        cleared = _tier1_parts(
            self.school.student_live_engagement_fields(
                self.class_id, self.session_id, self.ids[0]
            ).get("tier1")
        )
        self.assertAlmostEqual(voted[0] - cleared[0], 0.25, places=2)
        self.school.submit_live_prompt_response(vote_prompt, self.ids[1], {"choice": "A"})
        self.school.close_live_session_item(self.session_id, vote_live_id)
        at_close = _tier1_parts(
            self.school.student_live_engagement_fields(
                self.class_id, self.session_id, self.ids[0]
            ).get("tier1")
        )
        self.assertAlmostEqual(at_close[0] - cleared[0], 0.25, places=2)
        self.assertEqual(len(self._bonus_rows("vote_bonus")), 1)
        self.assertEqual(len(self._bonus_rows("win_bonus")), 1)
        for row in self._bonus_rows("win_bonus"):
            self.assertEqual(int(row["student_id"]), self.ids[0])
        self.assertEqual(
            vote_bonus_adjustment(
                self.school,
                self.class_id,
                "M1",
                self.ids[0],
                counted_runs_only=False,
            ),
            0.25,
        )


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



class Mck608BonusStorageTests(VotePickerFixture):
    """Storage-review fixes: End idempotence and clamped stored values."""

    def test_ended_run_bonus_rows_immutable_on_reaward(self) -> None:
        """After End, re-award must not rewrite vote bonus rows."""
        self._use_real_session()
        built = self._build_colour_vote(texts=["blue", "red"], keep=["blue", "red"])
        letters = {
            row["text"].casefold(): "AB"[i] for i, row in enumerate(built["options"])
        }
        self.school.submit_live_prompt_response(
            built["vote_prompt"], self.ids[0], {"choice": letters["blue"]}
        )
        self.school.close_live_session_item(self.session_id, built["vote_live_id"])
        before_end = [dict(row) for row in self._bonus_rows()]

        from vote_build import award_session_vote_bonuses

        self.school.end_live_class_session(self.session_id, record_participation=True)
        after_end = [dict(row) for row in self._bonus_rows()]
        self.assertEqual(len(after_end), len(before_end))

        award_session_vote_bonuses(self.school, self.session_id)
        after_reaward = [dict(row) for row in self._bonus_rows()]
        self.assertEqual(after_reaward, after_end)

    def test_award_session_clamps_stored_above_cap(self) -> None:
        """Legacy stored bonuses above the cap award at 3, not the raw value."""
        self._use_real_session()
        self._add(
            {
                "type": "poll",
                "text": "Cap poll",
                "answer_with": "text",
                "votable": True,
                "vote_bonus": 10,
                "win_bonus": 10,
            }
        )
        source_prompt, source_live = self._publish("Cap poll")
        self.school.submit_live_prompt_response(source_prompt, self.ids[0], {"text": "a"})
        self.school.submit_live_prompt_response(source_prompt, self.ids[1], {"text": "b"})
        listing = self._options(source_live).get_json()
        kept = [row["id"] for row in listing["options"]]
        rv = self._build(source_live, kept)
        self.assertEqual(rv.status_code, 200)
        placement = rv.get_json()["placement"]
        vote_prompt, vote_live = self._publish(placement["item"]["text"])
        self.school.submit_live_prompt_response(
            vote_prompt, self.ids[0], {"choice": "A"}
        )
        from vote_build import award_session_vote_bonuses

        award_session_vote_bonuses(self.school, self.session_id)
        points = []
        for row in self._bonus_rows():
            payload = json.loads(row["answer_json"] or "{}")
            points.append(float(payload.get("points") or 0))
        self.assertTrue(points)
        self.assertTrue(all(p <= 3.0 for p in points))

    def test_stored_negative_and_garbage_bonus_clamp_at_award(self) -> None:
        """Negative or non-numeric stored bonuses award zero without raising."""
        self._use_real_session()
        self._add(
            {
                "type": "poll",
                "text": "Bad bonus poll",
                "answer_with": "text",
                "votable": True,
            }
        )
        source_prompt, source_live = self._publish("Bad bonus poll")
        self.school.submit_live_prompt_response(source_prompt, self.ids[0], {"text": "x"})
        self.school.submit_live_prompt_response(source_prompt, self.ids[1], {"text": "y"})
        listing = self._options(source_live).get_json()
        kept = [row["id"] for row in listing["options"]]
        rv = self._build(source_live, kept)
        vote_prompt, vote_live = self._publish(rv.get_json()["placement"]["item"]["text"])
        with self.school._lock:
            row = self.school.conn.execute(
                "SELECT item_json FROM live_session_items WHERE id = ?",
                (int(vote_live),),
            ).fetchone()
            payload = json.loads(row["item_json"] or "{}")
            payload["vote_bonus"] = -1
            payload["win_bonus"] = "nope"
            self.school.conn.execute(
                "UPDATE live_session_items SET item_json = ? WHERE id = ?",
                (json.dumps(payload), int(vote_live)),
            )
            self.school.conn.commit()
        self.school.submit_live_prompt_response(vote_prompt, self.ids[0], {"choice": "A"})
        from vote_build import award_vote_bonuses

        items = self.school.list_live_session_items(self.session_id)
        vote_item = next(i for i in items if i.get("id") == vote_live)
        award_vote_bonuses(self.school, self.session_id, vote_item)
        vote_rows = self._bonus_rows("vote_bonus")
        self.assertEqual(len(vote_rows), 0)

    def test_parse_bonus_non_finite_does_not_overflow(self) -> None:
        """Huge and infinite inputs clamp or reject without OverflowError."""
        from vote_build import parse_bonus
        import math

        self.assertEqual(parse_bonus("1e999"), 3.0)
        self.assertEqual(parse_bonus(float("inf")), 3.0)
        with self.assertRaises(ValueError):
            parse_bonus(float("nan"))

if __name__ == "__main__":
    unittest.main()