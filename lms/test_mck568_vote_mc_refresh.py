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


    def _student_post_response(self, student_id: int, prompt_id: int, response: dict):
        """POST a live response as one roster student through the HTTP API."""
        with self.school._lock:
            offering_id = self.school.conn.execute(
                "SELECT offering_id FROM classes WHERE id = ?",
                (self.class_id,),
            ).fetchone()[0]
        with self.client.session_transaction() as sess:
            sess["student_offering_id"] = int(offering_id)
            sess["student_class_id"] = self.class_id
            sess["student_id"] = int(student_id)
            sess["student_live_session_id"] = self.session_id
        return self.client.post(
            "/api/student/live-prompt/response",
            json={"prompt_id": int(prompt_id), "response": response},
        )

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

        meta = self.school.live_class_metadata_for_session(self.session_id)
        vote_row = self.school.get_live_session_item(self.session_id, vote_live_id)
        vote_item_id = str((vote_row.get("item") or {}).get("item_id") or "")
        stale = dict(meta)
        keep_rows = []
        for row in stale.get("questions") or []:
            if not isinstance(row, dict):
                continue
            token = str(row.get("item_id") or row.get("id") or "")
            if token and token == vote_item_id:
                continue
            keep_rows.append(row)
        if not keep_rows:
            keep_rows = [
                {"id": built["source_item_id"], "item_id": built["source_item_id"]}
            ]
        stale["questions"] = keep_rows
        real_meta = self.school.live_class_metadata_for_session
        self.school.live_class_metadata_for_session = (
            lambda sid: stale if int(sid) == int(self.session_id) else real_meta(sid)
        )
        try:
            first = self.school.student_live_items_payload(self.session_id, self.ids[0])
        finally:
            self.school.live_class_metadata_for_session = real_meta
        card = self._vote_card(first, vote_live_id)
        self.assertEqual(
            ((card.get("my_response") or {}).get("response") or {}).get("choice"),
            "A",
        )
        self.assertFalse(card.get("can_submit"))

        self.school.live_class_metadata_for_session = (
            lambda sid: stale if int(sid) == int(self.session_id) else real_meta(sid)
        )
        try:
            second = self.school.student_live_items_payload(self.session_id, self.ids[0])
        finally:
            self.school.live_class_metadata_for_session = real_meta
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



    def test_v1_snapshot_digest_accepted_and_served(self) -> None:
        """Legacy v1 digests still authorize and serve board snapshot tiles."""
        from board_snapshot import (
            render_board_png,
            resolve_snapshot_file,
            snapshot_belongs_to_prompt,
            snapshot_id_v1,
            snapshot_path,
            snapshot_url,
        )
        from question_board import question_run_key

        self._add(
            {
                "type": "poll",
                "text": "Board vote",
                "answer_with": "board",
                "votable": True,
            }
        )
        prompt_id, _item_id = self._publish("Board vote")
        sid = self.ids[0]
        self.school.append_question_board_ops(self.session_id, prompt_id, sid, _stroke("v1"))
        self.school.submit_question_board(self.session_id, prompt_id, sid, "")
        with self.school._lock:
            run = self.school.conn.execute(
                "SELECT run_key FROM live_class_sessions WHERE id = ?",
                (self.session_id,),
            ).fetchone()
        run_key = question_run_key(str(run["run_key"] or ""), int(prompt_id))
        board_key = f"solo:{sid}"
        v1 = snapshot_id_v1(run_key, board_key)
        blob = render_board_png(
            [{"color": "#111827", "points": [[0.2, 0.2], [0.8, 0.8]]}]
        )
        path = snapshot_path(self.school, self.class_id, v1)
        self.assertIsNotNone(path)
        assert path is not None
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(blob)
        self.assertTrue(
            snapshot_belongs_to_prompt(self.school, self.session_id, prompt_id, v1)
        )
        resolved = resolve_snapshot_file(
            self.school, self.class_id, self.session_id, prompt_id, v1
        )
        self.assertIsNotNone(resolved)
        url = snapshot_url(self.session_id, prompt_id, v1)
        with self.app.test_client() as client:
            with self.school._lock:
                offering_id = self.school.conn.execute(
                    "SELECT offering_id FROM classes WHERE id = ?",
                    (self.class_id,),
                ).fetchone()[0]
            with client.session_transaction() as sess:
                sess["student_offering_id"] = int(offering_id)
                sess["student_class_id"] = self.class_id
                sess["student_id"] = sid
                sess["student_live_session_id"] = self.session_id
            resp = client.get(url)
            self.assertEqual(resp.status_code, 200, resp.status_code)
            self.assertTrue(resp.get_data().startswith(b"\x89PNG"))

    def test_load_snapshot_background_static_url(self) -> None:
        """Static SVG backgrounds load via URL and composite under ink in snapshots."""
        from board_snapshot import (
            SNAPSHOT_HEIGHT,
            SNAPSHOT_WIDTH,
            _load_snapshot_background,
            render_board_png,
        )

        static_url = "/static/bank-graphs/parabola-grid.svg"
        blob = _load_snapshot_background(self.school, self.class_id, static_url)
        self.assertTrue(blob)
        self.assertIn(b"svg", blob[:300].lower())
        stroke = [{"color": "#111827", "points": [[0.45, 0.45], [0.55, 0.55]]}]
        png = render_board_png(stroke, background=blob)
        plain = render_board_png(stroke)
        self.assertTrue(png and plain)

        def _non_white_count(data: bytes) -> int:
            img = Image.open(io.BytesIO(data)).convert("RGB")
            return sum(1 for r, g, b in img.getdata() if r + g + b < 750)

        self.assertGreater(_non_white_count(png), _non_white_count(plain) + 500)
        img = Image.open(io.BytesIO(png)).convert("RGB")
        near_x = int(0.44 * SNAPSHOT_WIDTH)
        near_y = int(0.44 * SNAPSHOT_HEIGHT)
        under = img.getpixel((near_x, near_y))
        self.assertLess(sum(under), 3 * 250, under)


    def test_refused_live_question_image_urls_use_neutral_canvas(self) -> None:
        """Path traversal and foreign class folders refuse loads and paint neutral."""
        from pathlib import Path

        from board_snapshot import (
            _NEUTRAL_BACKGROUND_RGB,
            _background_bytes_for_url,
            _load_snapshot_background,
            render_board_png,
        )

        root = Path(self.school.data_dir)
        trap = root / "lloves.sqlite"
        trap.write_bytes(b"not-a-png")
        other = int(self.class_id) + 901
        other_dir = root / "live-question-images" / str(other)
        other_dir.mkdir(parents=True, exist_ok=True)
        (other_dir / "stolen.png").write_bytes(
            b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01"
        )
        good_dir = root / "live-question-images" / str(self.class_id)
        good_dir.mkdir(parents=True, exist_ok=True)
        (good_dir / "ok.png").write_bytes(
            b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01"
        )
        stroke = [{"color": "#111827", "points": [[0.2, 0.2], [0.3, 0.3]]}]
        refused = [
            f"/live-question-images/{self.class_id}/../lloves.sqlite",
            f"/live-question-images/{self.class_id}/../../lloves.sqlite",
            f"/live-question-images/{other}/stolen.png",
            "/live-question-images//etc/passwd",
            f"/live-question-images/{self.class_id}//absolute.png",
        ]
        for url in refused:
            self.assertIsNone(
                _load_snapshot_background(self.school, self.class_id, url), url
            )
            bg = _background_bytes_for_url(self.school, self.class_id, url)
            png = render_board_png(stroke, background=bg)
            img = Image.open(io.BytesIO(png)).convert("RGB")
            self.assertEqual(img.getpixel((0, 0)), _NEUTRAL_BACKGROUND_RGB, url)
        ok_url = f"/live-question-images/{self.class_id}/ok.png"
        self.assertIsNotNone(_load_snapshot_background(self.school, self.class_id, ok_url))


    def test_quit_clears_submit_time_vote_bonus_rows(self) -> None:
        """Quit saves nothing: submit-time vote bonuses are dropped with the run."""
        self._use_real_session()
        built = self._build_colour_vote(texts=["blue", "red"], keep=["blue", "red"])
        self.school.submit_live_prompt_response(
            built["vote_prompt"], self.ids[0], {"choice": "A"}
        )
        self.assertEqual(len(self._bonus_rows("vote_bonus")), 1)
        self.assertAlmostEqual(
            vote_bonus_adjustment(
                self.school, self.class_id, "M1", self.ids[0], counted_runs_only=False
            ),
            0.25,
            places=2,
        )
        self.school.wipe_live_sessions_for_class(
            self.class_id, session_ids=[self.session_id], purge_kept=True
        )
        self.assertEqual(self._bonus_rows(), [])
        self.assertEqual(
            vote_bonus_adjustment(
                self.school, self.class_id, "M1", self.ids[0], counted_runs_only=False
            ),
            0.0,
        )

    def test_http_409_after_vote_close_lock(self) -> None:
        """A closed vote MC rejects a second HTTP submit with 409."""
        built = self._build_colour_vote(texts=["blue", "red"], keep=["blue", "red"])
        self.school.submit_live_prompt_response(
            built["vote_prompt"], self.ids[0], {"choice": "A"}
        )
        self.school.close_live_session_item(self.session_id, built["vote_live_id"])
        late = self._student_post_response(
            self.ids[1], built["vote_prompt"], {"choice": "B"}
        )
        self.assertEqual(late.status_code, 409, late.get_json())

    def test_end_without_close_keeps_submit_vote_bonus_only(self) -> None:
        """Submit writes 0.25 even when the vote never closes before End Class."""
        self._use_real_session()
        built = self._build_colour_vote(texts=["blue", "red"], keep=["blue", "red"])
        self.school.submit_live_prompt_response(
            built["vote_prompt"], self.ids[0], {"choice": "A"}
        )
        self.assertEqual(len(self._bonus_rows("vote_bonus")), 1)
        self.assertEqual(len(self._bonus_rows("win_bonus")), 0)
        self.assertAlmostEqual(
            vote_bonus_adjustment(
                self.school, self.class_id, "M1", self.ids[0], counted_runs_only=False
            ),
            0.25,
            places=2,
        )
        self.school.end_live_class_session(self.session_id, record_participation=False)
        self.assertAlmostEqual(
            vote_bonus_adjustment(self.school, self.class_id, "M1", self.ids[0], counted_runs_only=False),
            0.25,
            places=2,
        )

    def test_reopen_reclose_swaps_win_bonus_winner(self) -> None:
        """A reopened vote can crown a new winner without stacking bonuses."""
        built = self._build_colour_vote(
            texts=["blue", "red", "green"], keep=["blue", "red", "green"]
        )
        letters = {
            row["text"].casefold(): "ABC"[index] for index, row in enumerate(built["options"])
        }
        blue = letters["blue"]
        red = letters["red"]
        self.school.submit_live_prompt_response(
            built["vote_prompt"], self.ids[0], {"choice": blue}
        )
        self.school.submit_live_prompt_response(
            built["vote_prompt"], self.ids[1], {"choice": blue}
        )
        self.school.close_live_session_item(self.session_id, built["vote_live_id"])
        winners = {row["student_id"] for row in self._bonus_rows("win_bonus")}
        self.assertEqual(winners, {self.ids[0]})

        self._reopen_item(built["vote_live_id"])
        self.school.submit_live_prompt_response(
            built["vote_prompt"], self.ids[0], {"choice": red}
        )
        self.school.submit_live_prompt_response(
            built["vote_prompt"], self.ids[1], {"choice": red}
        )
        self.school.close_live_session_item(self.session_id, built["vote_live_id"])
        winners = {row["student_id"] for row in self._bonus_rows("win_bonus")}
        self.assertEqual(winners, {self.ids[1]})
        self.assertEqual(len(self._bonus_rows("vote_bonus")), 2)
        self.assertEqual(len(self._bonus_rows("win_bonus")), 1)

    def test_late_joiner_and_second_tab_see_answered_state(self) -> None:
        """Submitters stay answered across reads; peers who have not voted may still submit."""
        built = self._build_colour_vote(texts=["blue", "red"], keep=["blue", "red"])
        self.school.submit_live_prompt_response(
            built["vote_prompt"], self.ids[0], {"choice": "A"}
        )
        first = self.school.student_live_items_payload(self.session_id, self.ids[0])
        second = self.school.student_live_items_payload(self.session_id, self.ids[0])
        for payload in (first, second):
            card = self._vote_card(payload, built["vote_live_id"])
            self.assertEqual(
                ((card.get("my_response") or {}).get("response") or {}).get("choice"),
                "A",
            )
            self.assertFalse(card.get("can_submit"))
        peer = self.school.student_live_items_payload(self.session_id, self.ids[1])
        peer_card = self._vote_card(peer, built["vote_live_id"])
        self.assertIsNone((peer_card.get("my_response") or {}).get("response"))
        self.assertTrue(peer_card.get("can_submit"))

    def test_tied_top_answers_each_get_win_bonus_once(self) -> None:
        """Every tied top answer author earns one winning bonus row."""
        built = self._build_colour_vote(
            texts=["blue", "red", "green"], keep=["blue", "red", "green"]
        )
        letters = {
            row["text"].casefold(): "ABC"[index] for index, row in enumerate(built["options"])
        }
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

    def test_parabola_grid_svg_is_safe_and_composites(self) -> None:
        """Real static parabola SVG keeps xmlns and composites under ink."""
        from pathlib import Path

        from board_snapshot import (
            SNAPSHOT_HEIGHT,
            SNAPSHOT_WIDTH,
            _load_snapshot_background,
            _rasterize_background_fitz,
            _svg_is_safe_to_rasterize,
            render_board_png,
        )

        static_url = "/static/bank-graphs/parabola-grid.svg"
        blob = _load_snapshot_background(self.school, self.class_id, static_url)
        self.assertTrue(blob)
        self.assertTrue(_svg_is_safe_to_rasterize(blob))
        self.assertIsNotNone(_rasterize_background_fitz(blob, 64, 64))
        stroke = [{"color": "#111827", "points": [[0.45, 0.45], [0.55, 0.55]]}]
        png = render_board_png(stroke, background=blob)
        plain = render_board_png(stroke)
        self.assertTrue(png and plain)

        def _non_white_count(data: bytes) -> int:
            img = Image.open(io.BytesIO(data)).convert("RGB")
            return sum(1 for r, g, b in img.getdata() if r + g + b < 750)

        self.assertGreater(_non_white_count(png), _non_white_count(plain) + 500)
        img = Image.open(io.BytesIO(png)).convert("RGB")
        under = img.getpixel((int(0.44 * SNAPSHOT_WIDTH), int(0.44 * SNAPSHOT_HEIGHT)))
        self.assertLess(sum(under), 3 * 250, under)

    def _assert_unsafe_svg_renders_neutral(self, svg: bytes, label: str) -> None:
        from board_snapshot import (
            _NEUTRAL_BACKGROUND_RGB,
            _svg_is_safe_to_rasterize,
            render_board_png,
        )

        self.assertFalse(_svg_is_safe_to_rasterize(svg), label)
        stroke = [{"color": "#111827", "points": [[0.25, 0.25], [0.35, 0.35]]}]
        png = render_board_png(stroke, background=svg)
        img = Image.open(io.BytesIO(png)).convert("RGB")
        self.assertEqual(img.getpixel((0, 0)), _NEUTRAL_BACKGROUND_RGB, label)

    def test_unsafe_svg_doctype_system_renders_neutral(self) -> None:
        svg = (
            b'<!DOCTYPE svg PUBLIC "-//W3C//DTD SVG 1.1//EN" '
            b'"/data/lloves/evil.dtd"><svg xmlns="http://www.w3.org/2000/svg"></svg>'
        )
        self._assert_unsafe_svg_renders_neutral(svg, "doctype")

    def test_unsafe_svg_entity_renders_neutral(self) -> None:
        svg = (
            b'<!ENTITY xxe SYSTEM "/data/lloves.sqlite">'
            b'<svg xmlns="http://www.w3.org/2000/svg"><text>&xxe;</text></svg>'
        )
        self._assert_unsafe_svg_renders_neutral(svg, "entity")

    def test_unsafe_svg_css_url_data_path_renders_neutral(self) -> None:
        svg = (
            b'<svg xmlns="http://www.w3.org/2000/svg">'
            b'<style>rect { fill: url(/data/secret.png); }</style></svg>'
        )
        self._assert_unsafe_svg_renders_neutral(svg, "css-url")

    def test_unsafe_svg_css_import_renders_neutral(self) -> None:
        svg = (
            b'<svg xmlns="http://www.w3.org/2000/svg">'
            b'<style>@import "/data/evil.css";</style></svg>'
        )
        self._assert_unsafe_svg_renders_neutral(svg, "import")

    def test_unsafe_svg_file_href_renders_neutral(self) -> None:
        svg = (
            b'<svg xmlns="http://www.w3.org/2000/svg">'
            b'<image href="file:///data/secret.png"/></svg>'
        )
        self._assert_unsafe_svg_renders_neutral(svg, "file-href")

    def test_unsafe_svg_http_href_renders_neutral(self) -> None:
        svg = (
            b'<svg xmlns="http://www.w3.org/2000/svg">'
            b'<image href="https://evil.test/x.png"/></svg>'
        )
        self._assert_unsafe_svg_renders_neutral(svg, "http-href")



    def test_unsafe_svg_over_max_chars_renders_neutral(self) -> None:
        """Oversize SVGs are refused entirely so padded external hrefs cannot hide past 64KB."""
        pad = (
            b'<svg xmlns="http://www.w3.org/2000/svg">'
            + (b" " * 70000)
            + b'<image href="https://evil.test/padded.png"/></svg>'
        )
        self._assert_unsafe_svg_renders_neutral(pad, "oversize-padded-href")

    def test_unsafe_svg_unquoted_src_renders_neutral(self) -> None:
        svg = (
            b'<svg xmlns="http://www.w3.org/2000/svg">'
            b'<image src=/data/secret.png /></svg>'
        )
        self._assert_unsafe_svg_renders_neutral(svg, "unquoted-src")

    def test_resolve_snapshot_file_stays_confined(self) -> None:
        """On-disk snapshot paths must resolve inside the class snapshot directory."""
        from pathlib import Path

        from board_snapshot import _confined_snapshot_path, SNAPSHOT_DIR

        root = Path(self.school.data_dir)
        outside = root / "outside-snapshot.png"
        outside.write_bytes(b"png")
        self.assertIsNone(_confined_snapshot_path(self.school, self.class_id, outside))
        allowed_root = (root / SNAPSHOT_DIR / str(self.class_id)).resolve()
        inside = allowed_root / "abc.png"
        inside.parent.mkdir(parents=True, exist_ok=True)
        inside.write_bytes(b"png")
        confined = _confined_snapshot_path(self.school, self.class_id, inside)
        self.assertIsNotNone(confined)
        assert confined is not None
        confined.relative_to(allowed_root)

if __name__ == "__main__":
    unittest.main()