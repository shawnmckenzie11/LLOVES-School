"""MCK-558 and MCK-559: board snapshot vote options and live engagement bonuses."""

from __future__ import annotations

import json
import unittest

from board_snapshot import render_board_png, snapshot_is_usable, snapshot_path
from test_mck556_votable_picker import VotePickerFixture, _stroke
from vote_build import vote_bonus_adjustment


class VoteSnapshotAndBonusTests(VotePickerFixture):
    """New MCK-558 / MCK-559 cases. Shared fixture uses demo seats S1–S4."""

    def test_syw_vote_stores_snapshot_references_not_image_data(self) -> None:
        """A Show Your Work vote points at board snapshots. Options have no names."""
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
        listing = self._options(item_id)
        self.assertEqual(listing.status_code, 200, listing.get_data(as_text=True))
        options = listing.get_json()["options"]
        self.assertEqual(len(options), 2)
        kept = [row["id"] for row in options]
        rv = self._build(item_id, kept)
        self.assertEqual(rv.status_code, 200, rv.get_data(as_text=True))
        item = rv.get_json()["placement"]["item"]
        urls = item.get("options_image_urls") or []
        self.assertEqual(len(urls), 2)
        blob = json.dumps(item)
        self.assertNotIn("data:image", blob)
        self.assertNotIn("live-question-images", blob)
        for url in urls:
            self.assertTrue(url.startswith("/api/live-sessions/"))
            self.assertIn("/board-snapshots/", url)
            self.assertNotIn(":", url.split("/board-snapshots/", 1)[1])
            digest = url.rsplit("/", 1)[-1].removesuffix(".png")
            path = snapshot_path(self.school, self.class_id, digest)
            self.assertIsNotNone(path)
            assert path is not None
            self.assertTrue(path.is_file())
            self.assertTrue(snapshot_is_usable(path.read_bytes()))
            image = self.client.get(url)
            try:
                self.assertEqual(image.status_code, 200, image.get_data()[:80])
                self.assertIn("image/png", image.headers.get("Content-Type", ""))
                self.assertTrue(snapshot_is_usable(image.get_data()))
            finally:
                if hasattr(image, "close"):
                    image.close()
        cleaned = self.school._student_public_item_payload(item)
        self.assertNotIn("vote_option_sources", cleaned)
        self.assertEqual(cleaned.get("options_image_urls"), urls)
        for name in ("S1", "S2", "S3", "S4"):
            self.assertNotIn(name, json.dumps(cleaned))

    def test_blank_board_without_ink_is_refused(self) -> None:
        """A board with no ink cannot become a vote option image."""
        from board_snapshot import ensure_board_snapshot

        self._add(
            {
                "type": "poll",
                "text": "Show the graph",
                "answer_with": "board",
                "votable": True,
            }
        )
        prompt_id, _item_id = self._publish("Show the graph")
        with self.school._lock:
            run = self.school.conn.execute(
                "SELECT run_key FROM live_class_sessions WHERE id = ?",
                (self.session_id,),
            ).fetchone()
        from question_board import question_run_key

        run_key = question_run_key(str(run["run_key"] or ""), int(prompt_id))
        with self.assertRaises(ValueError):
            ensure_board_snapshot(
                self.school,
                class_id=self.class_id,
                session_id=self.session_id,
                prompt_id=int(prompt_id),
                run_key=run_key,
                board_key=f"solo:{self.ids[0]}",
            )

    def test_bonus_appears_in_me_engagement_after_close_and_stays_after_end(self) -> None:
        """Close writes bonus rows. The live chip reads them. End does not double-count."""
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
        for sid in self.ids:
            self.school.submit_live_prompt_response(mc_prompt, sid, {"choice": "D"})
        self.school.close_live_session_item(self.session_id, mc_live)
        before = self.school.student_live_engagement_fields(
            self.class_id, self.session_id, self.ids[0]
        )
        self.assertRegex(str(before.get("tier1") or ""), r"^\d+/\d+$")
        built = self._build_colour_vote(texts=["blue", "red"], keep=["blue", "red"])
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
        after_close = self.school.student_live_engagement_fields(
            self.class_id, self.session_id, self.ids[0]
        )
        voter = self.school.student_live_engagement_fields(
            self.class_id, self.session_id, self.ids[1]
        )
        silent = self.school.student_live_engagement_fields(
            self.class_id, self.session_id, self.ids[2]
        )
        # ids[0] answered the MC, the source poll, and the vote, then won.
        # ids[1] voted but did not author the winning card. ids[2] only
        # answered the MC.
        winner_expected = "3.75/3"
        self.assertEqual(after_close.get("tier1"), winner_expected)
        self.assertEqual(voter.get("tier1"), "3.25/3")
        self.assertEqual(silent.get("tier1"), "1/3")
        self.assertEqual(
            vote_bonus_adjustment(
                self.school,
                self.class_id,
                "M1",
                self.ids[0],
                counted_runs_only=False,
            ),
            0.75,
        )
        with self.school._lock:
            run_row = self.school.conn.execute(
                "SELECT run_key FROM live_class_sessions WHERE id = ?",
                (self.session_id,),
            ).fetchone()
        run_key = str(run_row["run_key"] or "")
        first_rows = len(self._bonus_rows())
        # A second close is idempotent, and End awards again without stacking.
        self._reopen_item(built["vote_live_id"])
        self.school.close_live_session_item(self.session_id, built["vote_live_id"])
        self.assertEqual(len(self._bonus_rows()), first_rows)
        again = self.school.student_live_engagement_fields(
            self.class_id, self.session_id, self.ids[0]
        )
        self.assertEqual(again.get("tier1"), winner_expected)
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
            me = (state.get_json() or {}).get("me") or {}
            self.assertEqual(me.get("engagement"), winner_expected)
            blob = json.dumps(state.get_json() or {})
            self.assertNotIn("vote_option_sources", blob)
        self.school.end_live_class_session(self.session_id, record_participation=True)
        self.assertEqual(len(self._bonus_rows()), first_rows)
        after_end = self.school.student_live_engagement_fields(
            self.class_id, self.session_id, self.ids[0]
        )
        self.assertEqual(after_end.get("tier1"), winner_expected)
        self.assertEqual(
            vote_bonus_adjustment(
                self.school, self.class_id, "M1", self.ids[0]
            ),
            0.75,
        )
        self.assertEqual(
            vote_bonus_adjustment(
                self.school, self.class_id, "", self.ids[0], run_key=run_key
            ),
            0.75,
        )

    def test_portal_accepts_fractional_engagement_and_tiles(self) -> None:
        """The chip regex keeps tenths, and the student card uses image tiles."""
        from pathlib import Path

        lms = Path(__file__).resolve().parent
        portal = (lms / "static" / "student-portal.js").read_text(encoding="utf-8")
        self.assertIn(r"/^\d+(?:\.\d+)?\/\d+$/", portal)
        self.assertIn("flashEngagementBonus", portal)
        self.assertNotIn(r"/^\d+\/\d+$/", portal.replace(r"/^\d+(?:\.\d+)?\/\d+$/", ""))
        card = (lms / "static" / "live_question_card.js").read_text(encoding="utf-8")
        self.assertIn("voteOptionTilesHtml", card)
        self.assertIn("vote-option-tile-letter", card)
        css = (lms / "static" / "student-portal.css").read_text(encoding="utf-8")
        self.assertIn(".vote-option-tiles", css)
        tile_css = css.split("/* MCK-558:")[-1]
        self.assertNotIn("inset: 0;", tile_css)
        self.assertNotIn("inset:0;", tile_css)

    def test_render_rejects_a_blank_canvas(self) -> None:
        """An empty board does not produce a usable snapshot."""
        self.assertFalse(snapshot_is_usable(b""))
        self.assertFalse(snapshot_is_usable(render_board_png([])))
        painted = render_board_png(
            [{"color": "#111827", "points": [[0.2, 0.2], [0.8, 0.8]]}]
        )
        self.assertTrue(snapshot_is_usable(painted))


    def test_snapshot_from_another_prompt_is_not_served(self) -> None:
        """A digest that is not one of this prompt's boards is 404."""
        from board_snapshot import ensure_board_snapshot, snapshot_path
        from question_board import question_run_key

        self._add(
            {
                "type": "poll",
                "text": "Show the graph",
                "answer_with": "board",
                "votable": True,
            }
        )
        prompt_a, _item_id = self._publish("Show the graph")
        self.school.append_question_board_ops(
            self.session_id, prompt_a, self.ids[0], _stroke("a")
        )
        self.school.submit_question_board(self.session_id, prompt_a, self.ids[0], "")
        with self.school._lock:
            run = self.school.conn.execute(
                "SELECT run_key FROM live_class_sessions WHERE id = ?",
                (self.session_id,),
            ).fetchone()
        run_key = question_run_key(str(run["run_key"] or ""), int(prompt_a))
        url = ensure_board_snapshot(
            self.school,
            class_id=self.class_id,
            session_id=self.session_id,
            prompt_id=int(prompt_a),
            run_key=run_key,
            board_key=f"solo:{self.ids[0]}",
        )
        digest = url.rsplit("/", 1)[-1].removesuffix(".png")
        ok = self.client.get(url)
        try:
            self.assertEqual(ok.status_code, 200)
            self.assertTrue(ok.get_data().startswith(b"\x89PNG"))
        finally:
            if hasattr(ok, "close"):
                ok.close()
        self._add(
            {
                "type": "mc",
                "text": "2+2",
                "options": ["1", "2", "3", "4"],
                "correct_index": 3,
            }
        )
        prompt_b, _ = self._publish("2+2")
        wrong = url.replace(f"/questions/{prompt_a}/", f"/questions/{prompt_b}/")
        denied = self.client.get(wrong)
        try:
            self.assertEqual(denied.status_code, 404, denied.get_data()[:80])
        finally:
            if hasattr(denied, "close"):
                denied.close()
        path = snapshot_path(self.school, self.class_id, digest)
        self.assertIsNotNone(path)
        assert path is not None
        self.assertTrue(path.is_file())

    def test_rank_submit_after_vote_bonus_does_not_double_count(self) -> None:
        """A later rank Submit keeps the vote bonus once, matching a no-bonus delta."""
        from vote_build import vote_bonus_adjustment

        self._use_real_session()
        built = self._build_colour_vote(texts=["blue", "red"], keep=["blue", "red"])
        letters = {
            row["text"].casefold(): "AB"[index]
            for index, row in enumerate(built["options"])
        }
        self.school.submit_live_prompt_response(
            built["vote_prompt"], self.ids[0], {"choice": letters["blue"]}
        )
        self.school.submit_live_prompt_response(
            built["vote_prompt"], self.ids[1], {"choice": letters["blue"]}
        )
        self.school.close_live_session_item(self.session_id, built["vote_live_id"])
        winner_before = self.school.student_live_engagement_fields(
            self.class_id, self.session_id, self.ids[0]
        )
        silent_before = self.school.student_live_engagement_fields(
            self.class_id, self.session_id, self.ids[2]
        )
        bonus = vote_bonus_adjustment(
            self.school,
            self.class_id,
            "M1",
            self.ids[0],
            counted_runs_only=False,
        )
        self.assertGreater(bonus, 0)
        self.assertEqual(
            vote_bonus_adjustment(
                self.school,
                self.class_id,
                "M1",
                self.ids[2],
                counted_runs_only=False,
            ),
            0.0,
        )
        rows_before = len(self._bonus_rows())
        placed = self.school.add_staff_question_to_class_playlist(
            self.class_id,
            "M1",
            "C2",
            question_type="rank",
            text="Rank these",
            page_number=1,
            options=["wifi", "socks", "chewing"],
        )
        option_ids = [row["id"] for row in (placed.get("item") or {}).get("rank_options") or []]
        self.assertEqual(len(option_ids), 3)
        self.school.ensure_live_session_items(self.session_id)
        live_item = next(
            row
            for row in self.school.list_live_session_items(self.session_id)
            if str((row.get("item") or {}).get("text") or "") == "Rank these"
        )
        published = self.school.publish_live_session_item(
            self.session_id, int(live_item["id"]), publish_mode="individual"
        )
        prompt_id = int(published["prompt_id"])

        def numerator(text: object) -> float:
            return float(str(text or "0/0").split("/", 1)[0])

        winner_reply = self.school.submit_live_prompt_response(
            prompt_id, self.ids[0], {"order": option_ids}
        )
        silent_reply = self.school.submit_live_prompt_response(
            prompt_id, self.ids[2], {"order": list(reversed(option_ids))}
        )
        winner_after = self.school.student_live_engagement_fields(
            self.class_id, self.session_id, self.ids[0]
        )
        silent_after = self.school.student_live_engagement_fields(
            self.class_id, self.session_id, self.ids[2]
        )
        self.assertEqual(winner_reply.get("engagement"), winner_after.get("tier1"))
        self.assertEqual(silent_reply.get("engagement"), silent_after.get("tier1"))
        self.assertEqual(len(self._bonus_rows()), rows_before)
        self.assertEqual(
            vote_bonus_adjustment(
                self.school,
                self.class_id,
                "M1",
                self.ids[0],
                counted_runs_only=False,
            ),
            bonus,
        )
        winner_delta = numerator(winner_after.get("tier1")) - numerator(
            winner_before.get("tier1")
        )
        silent_delta = numerator(silent_after.get("tier1")) - numerator(
            silent_before.get("tier1")
        )
        self.assertGreater(winner_delta, 0)
        self.assertEqual(winner_delta, silent_delta)
        # A second bonus folded into the rank reply would stretch the winner only.
        self.assertNotEqual(winner_delta, bonus)


if __name__ == "__main__":
    unittest.main()
