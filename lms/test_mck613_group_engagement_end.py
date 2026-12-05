#!/usr/bin/env python3
"""MCK-613: group engagement End/Explore parity, skip-after-send, late credit."""

from __future__ import annotations

import json
import sys
import unittest
from datetime import datetime, timedelta
from unittest.mock import patch
from pathlib import Path
from typing import Any

LMS_DIR = Path(__file__).resolve().parent
if str(LMS_DIR) not in sys.path:
    sys.path.insert(0, str(LMS_DIR))

import lesson_slides_explore as explore
from board_poll_score import credit_live_participation_on_submit
from test_rank_challenge_mck171 import ChallengeHarness

TEAM_A = ("Ava", "Cy", "Eli")
TEAM_B = ("Ben", "Dee", "Fay")
MOD = "M1"


class McK613EndParityTests(ChallengeHarness):
    """End, Explore, weekly, and group_engagement upgrade behaviour."""

    def _ids(self, names: tuple[str, ...]) -> list[int]:
        return [self.ids[name] for name in names]

    def _mc(self) -> dict[str, Any]:
        row = self._add(
            {
                "type": "mc",
                "text": "Group slope?",
                "options": ["2", "1", "-2", "0"],
                "correct_index": 0,
            }
        )
        return self._publish(row)

    def _numeric_group(self) -> dict[str, Any]:
        row = self._add(
            {
                "type": "numeric",
                "text": "Sides on a square?",
                "correct_answer": "4",
                "integer_only": True,
            }
        )
        rv = self.client.post(
            f"/api/live-sessions/{self.session_id}/items/{row['id']}/publish",
            json={"publish_mode": "group_submit"},
        )
        self.assertEqual(rv.status_code, 200, rv.get_data(as_text=True)[:200])
        return rv.get_json()["item"]

    def _question_key(self, item: dict[str, Any]) -> str:
        placement = str(item.get("placement_key") or "").strip() or str(item["id"])
        return f"item:{placement}"

    def _rows(self) -> dict[tuple[int, str], tuple[int, int, str]]:
        with self.school._lock:
            found = self.school.conn.execute(
                """
                SELECT student_id, question_key, earned, possible, source
                FROM group_engagement WHERE class_id = ?
                """,
                (self.class_id,),
            ).fetchall()
        return {
            (int(row["student_id"]), str(row["question_key"])): (
                int(row["earned"]),
                int(row["possible"]),
                str(row["source"]),
            )
            for row in found
        }

    def _submit_team_mc(self, item: dict[str, Any]) -> None:
        self._post("Ava", item, "group-pick", {"choice": "2"})
        self._post("Cy", item, "group-pick", {"choice": "2"})
        self._post("Eli", item, "group-pick", {"choice": "2"})
        sent = self._post("Ava", item, "group-submit", {"choice": "2", "why": ""})
        self.assertEqual(sent.status_code, 200, sent.get_data(as_text=True)[:240])

    def _submit_team_numeric(self, item: dict[str, Any]) -> None:
        for name in TEAM_A:
            self._post(name, item, "group-pick", {"choice": "4"})
        sent = self._post("Ava", item, "group-submit", {"choice": "4", "why": ""})
        self.assertEqual(sent.status_code, 200, sent.get_data(as_text=True)[:240])

    def _skip(self, item: dict[str, Any], name: str):
        return self.client.post(
            f"/api/live-sessions/{self.session_id}/items/{item['id']}/question-skip",
            json={"student_id": self.ids[name]},
        )

    def _unskip(self, item: dict[str, Any], name: str) -> None:
        with self.school._lock:
            self.school.conn.execute(
                """
                DELETE FROM live_question_skips
                WHERE class_id = ? AND live_item_id = ? AND student_id = ?
                """,
                (self.class_id, int(item["id"]), self.ids[name]),
            )
            self.school.conn.commit()

    def _end(self) -> None:
        self.school.close_live_class_for_celebration(self.class_id)

    def _run_key(self) -> str:
        with self.school._lock:
            row = self.school.conn.execute(
                "SELECT run_key FROM live_class_sessions WHERE id = ?",
                (self.session_id,),
            ).fetchone()
        return str(row["run_key"] or "")

    def _chip_and_explore(self, sid: int) -> tuple[float, int, float, int]:
        key = self._run_key()
        payload = explore.explore_payload(self.school, self.class_id, key)
        row = next(s for s in payload["students"] if s["student_id"] == sid)
        card = self.school._live_student_card(self.class_id, self.session_id, sid)
        chip_n, chip_of = explore._parse_tier1_parts(str(card.get("tier1") or "0/0"))
        if card.get("group_activity"):
            ge_n, ge_of = explore._parse_tier1_parts(str(card.get("group_engagement") or "0/0"))
            chip_n += ge_n
            chip_of += ge_of
        ex_n = float(row["participation"]["n"])
        ex_of = int(row["participation"]["of"])
        return chip_n, chip_of, ex_n, ex_of

    def _weekly(self, sid: int) -> float:
        return float(self.school.participation_student_module_answered(self.class_id, MOD, sid))

    def test_live_map_explore_weekly_agree_on_no_submit_zero_of_one(self) -> None:
        item = self._mc()
        sid = self.ids["Ava"]
        self.assertEqual(self.school._live_group_engagement_totals(self.session_id, sid), (0, 1))
        key = self._question_key(item)
        self._end()
        for name in TEAM_A + TEAM_B:
            row = self._rows().get((self.ids[name], key))
            self.assertEqual(row[:2], (0, 1), name)
        chip_n, chip_of, ex_n, ex_of = self._chip_and_explore(sid)
        self.assertAlmostEqual(chip_n, 0.0, places=2)
        self.assertEqual(chip_of, 1)
        self.assertAlmostEqual(ex_n, chip_n, places=2)
        self.assertEqual(ex_of, chip_of)
        frac = self.school.group_engagement_fractions(
            self.class_id, run_key=self._run_key()
        ).get(sid)
        self.assertEqual(frac, "0/1")

    def test_late_group_engagement_upsert_after_end(self) -> None:
        """After End, a late send credit writes nothing and never lowers a row."""
        item = self._mc()
        self._submit_team_mc(item)
        key = self._question_key(item)
        self._assert_key_rows(key, TEAM_A, 1, source="live_submit")
        self._end()
        self._assert_key_rows(key, TEAM_A, 1, source="live")
        with self.school._lock:
            self.school.conn.execute(
                """
                UPDATE group_engagement
                SET earned = 0, recorded_at = '2026-11-27T18:00:00Z'
                WHERE class_id = ? AND question_key = ? AND student_id = ?
                """,
                (self.class_id, key, self.ids["Ava"]),
            )
            self.school.conn.commit()
        credit_live_participation_on_submit(
            self.school, self.session_id, live_item_id=int(item["id"])
        )
        # Send credit cannot fire after End (group rows are gone), so a late
        # call is a no-op: the stored row and its recorded_at are untouched.
        with self.school._lock:
            row = self.school.conn.execute(
                """
                SELECT earned, possible, source, recorded_at FROM group_engagement
                WHERE class_id = ? AND question_key = ? AND student_id = ?
                """,
                (self.class_id, key, self.ids["Ava"]),
            ).fetchone()
        self.assertEqual(
            tuple(row), (0, 1, "live", "2026-11-27T18:00:00Z")
        )
        for name in ("Cy", "Eli"):
            self.assertEqual(self._rows()[(self.ids[name], key)], (1, 1, "live"), name)

    def test_post_end_board_poll_credit_leaves_chip_and_explore(self) -> None:
        """MCK-608: post-End board_poll_credit moves weekly only."""
        row = self._add(
            {
                "type": "mc",
                "text": "Solo 2+2",
                "options": ["1", "2", "3", "4"],
                "correct_index": 3,
            }
        )
        rv = self.client.post(
            f"/api/live-sessions/{self.session_id}/items/{row['id']}/publish",
            json={"publish_mode": "individual"},
        )
        self.assertEqual(rv.status_code, 200)
        item = rv.get_json()["item"]
        prompt_id = int(rv.get_json().get("prompt_id") or item.get("prompt_id") or 0)
        if not prompt_id:
            with self.school._lock:
                prompt_id = int(
                    self.school.conn.execute(
                        "SELECT id FROM live_session_prompts WHERE live_session_id = ? ORDER BY id DESC LIMIT 1",
                        (self.session_id,),
                    ).fetchone()["id"]
                )
        self.school.submit_live_prompt_response(prompt_id, self.ids["Ava"], {"choice": "D"})
        qkey = self._question_key(item)
        self._end()
        sid = self.ids["Ava"]
        chip_n, chip_of, ex_n, ex_of = self._chip_and_explore(sid)
        weekly_before = self._weekly(sid)
        report_before = float(
            self.school.class_participation(self.class_id)["students"][0]["modules"][MOD]["answered"]
        )
        ended = str(self.school.get_live_session(self.session_id)["ended_at"])
        later = (datetime.fromisoformat(ended) + timedelta(seconds=1)).replace(microsecond=0).isoformat()
        with self.school._lock:
            prompt = self.school.conn.execute(
                "SELECT id FROM live_session_prompts WHERE live_session_id = ? LIMIT 1",
                (self.session_id,),
            ).fetchone()
            self.school.conn.execute(
                """
                INSERT INTO board_poll_credit (
                    run_key, question_key, prompt_id, student_id, worth, delta, completed, updated_at
                ) VALUES (?, ?, ?, ?, 1, 1, 1, ?)
                """,
                (self._run_key(), qkey, int(prompt["id"]), sid, later),
            )
            self.school.conn.commit()
        self.school.bump_live_card_cache()
        chip2_n, chip2_of, ex2_n, ex2_of = self._chip_and_explore(sid)
        self.assertAlmostEqual(chip2_n, chip_n, places=2)
        self.assertEqual(chip2_of, chip_of)
        self.assertAlmostEqual(ex2_n, ex_n, places=2)
        self.assertEqual(ex2_of, ex_of)
        self.assertGreater(self._weekly(sid), weekly_before)
        report_after = float(
            next(s for s in self.school.class_participation(self.class_id)["students"] if s["student_id"] == sid)["modules"][MOD]["answered"]
        )
        self.assertGreater(report_after, report_before)

    def test_skip_before_send_stays_zero_unskip_catchup_upgrades(self) -> None:
        item = self._mc()
        self.assertEqual(self._skip(item, "Eli").status_code, 200)
        self._submit_team_mc(item)
        key = self._question_key(item)
        eli = self.ids["Eli"]
        self.assertEqual(self.school._live_group_engagement_totals(self.session_id, eli), (0, 1))
        self._unskip(item, "Eli")
        self.assertEqual(self.school._live_group_engagement_totals(self.session_id, eli), (0, 1))
        self._end()
        self.assertEqual(self._rows().get((eli, key)), (0, 1, "live"))
        with self.school._lock:
            link = self.school.conn.execute(
                "SELECT token FROM catchup_links WHERE class_id = ? LIMIT 1",
                (self.class_id,),
            ).fetchone()
        self.assertIsNotNone(link)
        self.school._write_group_catchup_score_row(
            {"class_id": self.class_id, "run_key": self._run_key()},
            eli,
            key,
        )
        self.assertEqual(self._rows()[(eli, key)], (1, 1, "catchup"))

    def test_skip_after_team_send_keeps_one_of_one_everywhere(self) -> None:
        item = self._mc()
        self._submit_team_mc(item)
        eli = self.ids["Eli"]
        with self.school._lock:
            row = self.school.conn.execute(
                "SELECT run_key, class_id FROM live_class_sessions WHERE id = ?",
                (self.session_id,),
            ).fetchone()
            team_id = int(self._card("Eli", item)["team_id"])
            self.school.conn.execute(
                """
                INSERT OR IGNORE INTO live_question_skips (
                    live_session_id, question_key, student_id, class_id, run_key,
                    live_item_id, team_id, prompt_kind, item_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'mc', '{}', '2026-11-27T18:00:00Z')
                """,
                (
                    self.session_id,
                    self._question_key(item),
                    eli,
                    int(row["class_id"]),
                    str(row["run_key"]),
                    int(item["id"]),
                    team_id,
                ),
            )
            self.school.conn.commit()
        self.assertEqual(self.school._live_group_engagement_totals(self.session_id, eli), (1, 1))
        key = self._question_key(item)
        self._assert_key_rows(key, ("Eli",), 1, source="live_submit")
        self._end()
        self._assert_key_rows(key, ("Eli",), 1, source="live")
        chip_n, chip_of, ex_n, ex_of = self._chip_and_explore(eli)
        self.assertAlmostEqual(chip_n, 1.0, places=2)
        self.assertEqual(chip_of, 1)
        self.assertAlmostEqual(ex_n, chip_n, places=2)
        frac = self.school.group_engagement_fractions(
            self.class_id, run_key=self._run_key()
        ).get(eli)
        self.assertEqual(frac, "1/1")

    def test_group_numeric_submit_end_no_double_rows_or_individual_answers(self) -> None:
        item = self._numeric_group()
        self._submit_team_numeric(item)
        key = self._question_key(item)
        self._end()
        self._assert_key_rows(key, TEAM_A, 1, source="live")
        with self.school._lock:
            dup = self.school.conn.execute(
                """
                SELECT COUNT(*) AS n FROM group_engagement
                WHERE class_id = ? AND question_key = ? AND student_id = ?
                """,
                (self.class_id, key, self.ids["Ava"]),
            ).fetchone()
            indiv = self.school.conn.execute(
                """
                SELECT COUNT(*) AS n FROM participation_answers
                WHERE class_id = ? AND run_key = ?
                """,
                (self.class_id, self._run_key()),
            ).fetchone()
        self.assertEqual(int(dup["n"]), 1)
        self.assertEqual(int(indiv["n"]), 0)


    def test_group_numeric_pick_rejects_non_integer(self) -> None:
        item = self._numeric_group()
        bad = self._post("Ava", item, "group-pick", {"choice": "4.5"})
        self.assertEqual(bad.status_code, 400, bad.get_data(as_text=True)[:200])

    def test_empty_engagement_snapshot_roster_fallback_one_of_one(self) -> None:
        """Default '[]' snapshot must not zero out team engagement (1/1)."""
        item = self._mc()
        self._submit_team_mc(item)
        key = self._question_key(item)
        with self.school._lock:
            self.school.conn.execute(
                """
                UPDATE live_group_responses
                SET engagement_member_ids_json = '[]'
                WHERE live_item_id = ?
                """,
                (int(item["id"]),),
            )
            self.school.conn.commit()
            live_map = self.school._live_group_engagement_map(self.session_id)
        for name in TEAM_A:
            self.assertEqual(live_map.get(self.ids[name]), (1, 1), name)
        self._end()
        self._assert_key_rows(key, TEAM_A, 1, source="live")
        sid = self.ids["Ava"]
        chip_n, chip_of, ex_n, ex_of = self._chip_and_explore(sid)
        self.assertEqual(chip_n, 1.0)
        self.assertEqual(chip_of, 1)
        self.assertEqual(ex_n, 1.0)
        self.assertEqual(ex_of, 1)

    def test_repeat_live_credit_emits_nothing_when_unchanged(self) -> None:
        """Idempotent UPSERT must not fan out engagement_self on retries."""
        item = self._mc()
        self._submit_team_mc(item)
        emits: list[int] = []

        def _capture(_school: Any, _session: int, student_id: int) -> None:
            emits.append(int(student_id))

        with patch("board_poll_score._emit_engagement_self", side_effect=_capture):
            credit_live_participation_on_submit(
                self.school, self.session_id, live_item_id=int(item["id"])
            )
            credit_live_participation_on_submit(
                self.school, self.session_id, live_item_id=int(item["id"])
            )
        self.assertEqual(emits, [])

    # --- Numeric group pick parse (Decimal, finite, 15 significant digits) ---

    def _numeric_group_flag(self, integer_only: bool) -> dict[str, Any]:
        row = self._add(
            {
                "type": "numeric",
                "text": "Value?",
                "correct_answer": "3.14",
                "integer_only": integer_only,
            }
        )
        rv = self.client.post(
            f"/api/live-sessions/{self.session_id}/items/{row['id']}/publish",
            json={"publish_mode": "group_submit"},
        )
        self.assertEqual(rv.status_code, 200, rv.get_data(as_text=True)[:200])
        return rv.get_json()["item"]

    def _stored_pick(self, item: dict[str, Any], name: str) -> Any:
        with self.school._lock:
            row = self.school.conn.execute(
                """
                SELECT response_json FROM live_group_votes
                WHERE live_item_id = ? AND student_id = ?
                """,
                (int(item["id"]), self.ids[name]),
            ).fetchone()
        return None if row is None else json.loads(row["response_json"])["value"]

    def test_group_numeric_pick_rejects_non_finite_and_long_flag_off(self) -> None:
        item = self._numeric_group_flag(False)
        for bad in ("nan", "inf", "-Infinity", "1e999", "1e400", "1" * 40, "7" * 400):
            with self.subTest(choice=bad[:20]):
                rv = self._post("Ava", item, "group-pick", {"choice": bad})
                self.assertEqual(rv.status_code, 400, rv.get_data(as_text=True)[:200])
                self.assertIsNone(self._stored_pick(item, "Ava"))

    def test_group_numeric_pick_rejects_tiny_values_without_formatting(self) -> None:
        for flag in (False, True):
            item = self._numeric_group_flag(flag)
            for bad in ("1e-50000", "1e-999999999", "1e-16", "0.00000000000000000001", "1.5e-30"):
                with self.subTest(flag=flag, choice=bad):
                    rv = self._post("Ava", item, "group-pick", {"choice": bad})
                    self.assertEqual(rv.status_code, 400, rv.get_data(as_text=True)[:200])
                    self.assertIsNone(self._stored_pick(item, "Ava"))

    def test_group_numeric_pick_accepts_one_e_minus_fifteen(self) -> None:
        item = self._numeric_group_flag(False)
        rv = self._post("Ava", item, "group-pick", {"choice": "0.000000000000001"})
        self.assertEqual(rv.status_code, 200, rv.get_data(as_text=True)[:200])
        self.assertEqual(self._stored_pick(item, "Ava"), "0.000000000000001")

    def test_group_numeric_pick_zero_forms_store_zero(self) -> None:
        for flag in (False, True):
            item = self._numeric_group_flag(flag)
            for zero in ("0", "0.0", "0e-999999999", "-0"):
                with self.subTest(flag=flag, choice=zero):
                    rv = self._post("Ava", item, "group-pick", {"choice": zero})
                    self.assertEqual(rv.status_code, 200, rv.get_data(as_text=True)[:200])
                    self.assertEqual(self._stored_pick(item, "Ava"), "0")

    def test_group_numeric_pick_rejects_sixty_digit_integer_flag_on(self) -> None:
        item = self._numeric_group_flag(True)
        rv = self._post("Ava", item, "group-pick", {"choice": "9" * 60})
        self.assertEqual(rv.status_code, 400, rv.get_data(as_text=True)[:200])
        self.assertIsNone(self._stored_pick(item, "Ava"))

    def test_group_numeric_pick_flag_off_accepts_decimal_exactly(self) -> None:
        item = self._numeric_group_flag(False)
        rv = self._post("Ava", item, "group-pick", {"choice": "3.14"})
        self.assertEqual(rv.status_code, 200, rv.get_data(as_text=True)[:200])
        self.assertEqual(self._stored_pick(item, "Ava"), "3.14")

    def test_group_numeric_pick_flag_on_accepts_exact_integer_text(self) -> None:
        item = self._numeric_group_flag(True)
        rv = self._post("Ava", item, "group-pick", {"choice": "42"})
        self.assertEqual(rv.status_code, 200, rv.get_data(as_text=True)[:200])
        self.assertEqual(self._stored_pick(item, "Ava"), "42")
        big = "9" * 15
        rv = self._post("Cy", item, "group-pick", {"choice": big})
        self.assertEqual(rv.status_code, 200, rv.get_data(as_text=True)[:200])
        self.assertEqual(self._stored_pick(item, "Cy"), big)
        bad = self._post("Eli", item, "group-pick", {"choice": "4.5"})
        self.assertEqual(bad.status_code, 400, bad.get_data(as_text=True)[:200])

    # --- End re-run keeps recorded_at; gen retry cap ---

    def test_double_end_keeps_recorded_at_on_live_and_catchup_rows(self) -> None:
        item = self._mc()
        self._submit_team_mc(item)
        key = self._question_key(item)
        ava, cy = self.ids["Ava"], self.ids["Cy"]
        with self.school._lock:
            self.school._capture_group_engagement_unlocked(self.session_id)
            self.school.conn.execute(
                """
                UPDATE group_engagement SET recorded_at = '2026-01-01T00:00:00Z'
                WHERE class_id = ? AND question_key = ? AND student_id = ?
                """,
                (self.class_id, key, ava),
            )
            self.school.conn.execute(
                """
                UPDATE group_engagement
                SET source = 'catchup', recorded_at = '2026-01-02T00:00:00Z'
                WHERE class_id = ? AND question_key = ? AND student_id = ?
                """,
                (self.class_id, key, cy),
            )
            self.school.conn.commit()
        self._end()
        with self.school._lock:
            rows = {
                int(r["student_id"]): (str(r["source"]), str(r["recorded_at"]))
                for r in self.school.conn.execute(
                    """
                    SELECT student_id, source, recorded_at FROM group_engagement
                    WHERE class_id = ? AND question_key = ?
                    """,
                    (self.class_id, key),
                ).fetchall()
            }
        self.assertEqual(rows[ava], ("live", "2026-01-01T00:00:00Z"))
        self.assertEqual(rows[cy], ("catchup", "2026-01-02T00:00:00Z"))

    def test_live_card_gen_retry_cap_returns_fresh_card(self) -> None:
        self._mc()
        sid = self.ids["Ava"]
        calls: list[int] = []

        def _build(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
            calls.append(1)
            self.school._live_card_gen = int(getattr(self.school, "_live_card_gen", 0)) + 1
            return {"build": len(calls)}

        with patch.object(self.school, "_live_student_card_locked", side_effect=_build):
            card = self.school._live_student_card(self.class_id, self.session_id, sid)
        self.assertEqual(len(calls), 3)
        self.assertEqual(card, {"build": 3})


    def _assert_key_rows(
        self,
        question_key: str,
        names: tuple[str, ...],
        earned: int,
        possible: int = 1,
        source: str = "live",
    ) -> None:
        rows = self._rows()
        for name in names:
            sid = self.ids[name]
            self.assertEqual(rows.get((sid, question_key)), (earned, possible, source), name)


if __name__ == "__main__":
    unittest.main()
