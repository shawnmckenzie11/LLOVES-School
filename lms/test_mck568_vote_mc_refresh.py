"""MCK-568: vote MC behaves like a normal MC — refresh, letters, submit bonuses."""

from __future__ import annotations

import io
import json
import unittest

from PIL import Image

from test_mck556_votable_picker import VotePickerFixture, _stroke
from vote_build import _choice_letter, normalize_vote_mc_response, vote_bonus_adjustment


class Mck568VoteMcTests(VotePickerFixture):
    """Vote persistence, letter choices, submit-time bonuses, and refresh."""

    def _vote_card(self, payload: dict, vote_live_id: int) -> dict:
        """Find the vote lifecycle row in a student payload."""
        for pool in ("active_questions", "closed_results", "saved_cards"):
            for row in payload.get(pool) or []:
                if int(row.get("id") or 0) == int(vote_live_id):
                    return row
        stems = [
            str((r.get("item") or {}).get("text") or "")
            for pool in ("active_questions", "closed_results")
            for r in (payload.get(pool) or [])
        ]
        self.fail(f"vote item {vote_live_id} missing; stems={stems}")

    def test_choice_letter_maps_blue_to_a_not_b(self) -> None:
        """Text votes tally by option index, not the first character."""
        payload = {
            "options": ["blue", "red", "green"],
            "vote_option_letters": ["A", "B", "C"],
        }
        self.assertEqual(
            _choice_letter(
                {"choice": "blue"},
                payload["options"],
                letters=payload["vote_option_letters"],
            ),
            "A",
        )
        self.assertEqual(_choice_letter({"choice": "A"}, letters=payload["vote_option_letters"]), "A")
        normalized = normalize_vote_mc_response({"choice": "blue"}, payload)
        self.assertEqual(normalized.get("choice"), "A")

    def test_submit_stores_letter_and_refresh_locks(self) -> None:
        """After vote submit, my_response is letter A and can_submit is false."""
        built = self._build_colour_vote(texts=["blue", "red"], keep=["blue", "red"])
        vote_prompt = built["vote_prompt"]
        vote_live_id = built["vote_live_id"]
        result = self.school.submit_live_prompt_response(
            vote_prompt, self.ids[0], {"choice": "blue"}
        )
        stored = (result or {}).get("response") or {}
        self.assertEqual(stored.get("choice"), "A")

        first = self.school.student_live_items_payload(self.session_id, self.ids[0])
        card = self._vote_card(first, vote_live_id)
        self.assertEqual(
            ((card.get("my_response") or {}).get("response") or {}).get("choice"),
            "A",
        )
        self.assertFalse(card.get("can_submit"))

        second = self.school.student_live_items_payload(self.session_id, self.ids[0])
        card2 = self._vote_card(second, vote_live_id)
        self.assertEqual(
            ((card2.get("my_response") or {}).get("response") or {}).get("choice"),
            "A",
        )
        self.assertFalse(card2.get("can_submit"))

    def test_submit_reply_carries_engagement_before_close(self) -> None:
        """Voting bonus appears on the submit reply without a refresh."""
        self._use_real_session()
        built = self._build_colour_vote(texts=["blue", "red"], keep=["blue", "red"])
        before_fields = self.school.student_live_engagement_fields(
            self.class_id, self.session_id, self.ids[0]
        )
        before_bonus = vote_bonus_adjustment(
            self.school, self.class_id, "M1", self.ids[0], counted_runs_only=False
        )
        result = self.school.submit_live_prompt_response(
            built["vote_prompt"], self.ids[0], {"choice": "A"}
        )
        self.assertIn("engagement", result or {})
        after_fields = self.school.student_live_engagement_fields(
            self.class_id, self.session_id, self.ids[0]
        )
        after_bonus = vote_bonus_adjustment(
            self.school, self.class_id, "M1", self.ids[0], counted_runs_only=False
        )
        self.assertAlmostEqual(after_bonus - before_bonus, 0.25, places=2)
        self.assertNotEqual(after_fields.get("tier1"), before_fields.get("tier1"))

    def test_vote_bonus_at_submit_not_stacked_on_reclose(self) -> None:
        """Submit writes 0.25 once; double close still leaves one row."""
        built = self._build_colour_vote(texts=["blue", "red"], keep=["blue", "red"])
        self.school.submit_live_prompt_response(
            built["vote_prompt"], self.ids[0], {"choice": "A"}
        )
        on_submit = len(self._bonus_rows("vote_bonus"))
        self.assertEqual(on_submit, 1)
        self.school.close_live_session_item(self.session_id, built["vote_live_id"])
        after_close = len(self._bonus_rows("vote_bonus"))
        self.assertEqual(after_close, 1)
        self._reopen_item(built["vote_live_id"])
        self.school.close_live_session_item(self.session_id, built["vote_live_id"])
        self.assertEqual(len(self._bonus_rows("vote_bonus")), 1)

    def test_closed_vote_stays_locked_with_results(self) -> None:
        """Closed vote keeps can_submit false and remains in closed_results."""
        built = self._build_colour_vote(texts=["blue", "red"], keep=["blue", "red"])
        self.school.submit_live_prompt_response(
            built["vote_prompt"], self.ids[0], {"choice": "A"}
        )
        self.school.close_live_session_item(self.session_id, built["vote_live_id"])
        payload = self.school.student_live_items_payload(self.session_id, self.ids[0])
        closed = [
            row
            for row in (payload.get("closed_results") or [])
            if int(row.get("id") or 0) == int(built["vote_live_id"])
        ]
        self.assertEqual(len(closed), 1)
        self.assertFalse(closed[0].get("can_submit"))
        with self.assertRaises(ValueError):
            self.school.submit_live_prompt_response(
                built["vote_prompt"], self.ids[1], {"choice": "B"}
            )

    def test_build_excludes_deselected_options(self) -> None:
        """Only checked picker cards appear in the built MC."""
        self._add(
            {
                "type": "poll",
                "text": "Pick one",
                "answer_with": "text",
                "votable": True,
            }
        )
        prompt_id, item_id = self._publish("Pick one")
        for sid, text in zip(self.ids, ("alpha", "beta", "gamma", "delta")):
            self.school.submit_live_prompt_response(prompt_id, sid, {"text": text})
        listing = self._options(item_id).get_json()
        all_ids = [row["id"] for row in listing["options"]]
        kept = [row["id"] for row in listing["options"] if row["text"] != "gamma"]
        rv = self._build(item_id, kept)
        self.assertEqual(rv.status_code, 200, rv.get_data(as_text=True))
        options = rv.get_json()["placement"]["item"]["options"]
        self.assertNotIn("gamma", options)
        self.assertEqual(len(options), len(kept))

    def test_render_board_png_composites_background(self) -> None:
        """Snapshot ink is painted over a non-white background when provided."""
        from board_snapshot import render_board_png

        buf = io.BytesIO()
        Image.new("RGB", (80, 60), (200, 40, 40)).save(buf, format="PNG")
        background = buf.getvalue()
        blob = render_board_png(
            [{"color": "#111827", "points": [[0.1, 0.1], [0.2, 0.2]]}],
            background=background,
        )
        self.assertTrue(blob)
        img = Image.open(io.BytesIO(blob)).convert("RGB")
        # A corner away from the stroke should still show the red wash.
        r, g, b = img.getpixel((img.width - 4, img.height - 4))
        self.assertGreater(r, 150)
        self.assertLess(g, 80)


if __name__ == "__main__":
    unittest.main()