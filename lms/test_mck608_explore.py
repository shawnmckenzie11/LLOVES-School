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

    def test_explore_participation_matches_in_class_chip(self) -> None:
        """Ended run: Explore n/of matches the student's tier-1 chip (bonuses included)."""
        self._use_real_session()
        built = self._build_colour_vote(texts=["blue", "red"], keep=["blue", "red"])
        self.school.submit_live_prompt_response(
            built["vote_prompt"], self.ids[0], {"choice": "A"}
        )
        self.school.close_live_session_item(self.session_id, built["vote_live_id"])
        self.school.end_live_class_session(self.session_id, record_participation=True)
        key = self._run_key()
        sid = self.ids[0]
        payload = explore.explore_payload(self.school, self.class_id, key)
        row = next(s for s in payload["students"] if s["student_id"] == sid)
        card = self.school._live_student_card(self.class_id, self.session_id, sid)
        chip_n, chip_of = explore._parse_tier1_parts(str(card.get("tier1") or "0/0"))
        self.assertAlmostEqual(float(row["participation"]["n"]), chip_n, places=2)
        self.assertEqual(int(row["participation"]["of"]), chip_of)

    def test_teacher_cell_edit_adjusts_chip_based_total(self) -> None:
        """One Explore edit moves n by the weighted delta on chip; weekly matches."""
        from board_poll_score import wipe_removed_question

        self._use_real_session()
        teacher = self.school.get_user_by_email("fixture-staff@example.com")
        teacher_id = int(teacher["id"])
        self._add(
            {
                "type": "mc",
                "text": "2+2",
                "options": ["1", "2", "3", "4"],
                "correct_index": 3,
            }
        )
        mc_prompt, mc_live = self._publish("2+2")
        self.school.submit_live_prompt_response(mc_prompt, self.ids[0], {"choice": "D"})
        self.school.close_live_session_item(self.session_id, mc_live)
        self._add(
            {
                "type": "mc",
                "text": "3+3 skip",
                "options": ["5", "6", "7", "8"],
                "correct_index": 1,
            }
        )
        self._publish("3+3 skip")
        built = self._build_colour_vote(texts=["blue", "red"], keep=["blue", "red"])
        letters = {
            row["text"].casefold(): "AB"[i] for i, row in enumerate(built["options"])
        }
        self.school.submit_live_prompt_response(
            built["vote_prompt"], self.ids[0], {"choice": letters["blue"]}
        )
        self.school.close_live_session_item(self.session_id, built["vote_live_id"])
        self.school.end_live_class_session(self.session_id, record_participation=True)
        key = self._run_key()
        sid = self.ids[0]
        mod = "M1"
        payload = explore.explore_payload(self.school, self.class_id, key)
        row = next(s for s in payload["students"] if s["student_id"] == sid)
        card = self.school._live_student_card(self.class_id, self.session_id, sid)
        chip_n, chip_of = explore._parse_tier1_parts(str(card.get("tier1") or "0/0"))
        weekly_before = float(
            self.school.participation_student_module_answered(self.class_id, mod, sid)
        )
        self.assertAlmostEqual(float(row["participation"]["n"]), chip_n, places=2)
        self.assertEqual(int(row["participation"]["of"]), chip_of)
        mc_key = next(
            q["question_key"]
            for q in payload["questions"]
            if q.get("editable") and q.get("has_correct") and q["stem"].startswith("2+2")
        )
        explore.set_cell_change(
            self.school,
            self.class_id,
            key,
            mc_key,
            sid,
            participated=False,
            correct=False,
            changed_by=teacher_id,
        )
        payload2 = explore.explore_payload(self.school, self.class_id, key)
        row2 = next(s for s in payload2["students"] if s["student_id"] == sid)
        qs = explore.run_questions(self.school, self.class_id, key)
        cells = explore.read_run_cells(
            self.school, self.class_id, key, student_ids=[sid], questions=qs
        )
        delta = explore.run_graded_cell_participation_delta(cells, qs, sid)
        self.assertLess(delta, 0.0)
        expected_n = max(0.0, chip_n + delta)
        weekly_after = float(
            self.school.participation_student_module_answered(self.class_id, mod, sid)
        )
        self.assertAlmostEqual(float(row2["participation"]["n"]), expected_n, places=2)
        self.assertEqual(int(row2["participation"]["of"]), chip_of)
        self.assertAlmostEqual(weekly_after - weekly_before, delta, places=2)
        


    def test_explore_parity_weekly_report_and_module_card(self) -> None:
        """Ended run: chip parity, weekly rollups, teacher cell edit, vote column."""
        from board_poll_score import wipe_removed_question

        self._use_real_session()
        teacher = self.school.get_user_by_email("fixture-staff@example.com")
        teacher_id = int(teacher["id"])
        self._add(
            {
                "type": "mc",
                "text": "2+2",
                "options": ["1", "2", "3", "4"],
                "correct_index": 3,
            }
        )
        mc_prompt, mc_live = self._publish("2+2")
        self.school.submit_live_prompt_response(mc_prompt, self.ids[0], {"choice": "D"})
        self.school.close_live_session_item(self.session_id, mc_live)
        self._add(
            {
                "type": "mc",
                "text": "3+3 skip",
                "options": ["5", "6", "7", "8"],
                "correct_index": 1,
            }
        )
        _, skip_live = self._publish("3+3 skip")
        built = self._build_colour_vote(texts=["blue", "red"], keep=["blue", "red"])
        letters = {
            row["text"].casefold(): "AB"[i] for i, row in enumerate(built["options"])
        }
        self.school.submit_live_prompt_response(
            built["vote_prompt"], self.ids[0], {"choice": letters["blue"]}
        )
        self.school.submit_live_prompt_response(
            built["vote_prompt"], self.ids[1], {"choice": letters["blue"]}
        )
        self.school.close_live_session_item(self.session_id, built["vote_live_id"])
        vote_item = self.school.get_live_session_item(self.session_id, built["vote_live_id"])
        vote_item_id = str(
            (vote_item.get("item") or {}).get("item_id")
            or (vote_item.get("item") or {}).get("id")
            or ""
        )
        self.school.end_live_class_session(self.session_id, record_participation=True)
        key = self._run_key()
        sid = self.ids[0]
        mod = "M1"
        payload = explore.explore_payload(self.school, self.class_id, key)
        row = next(s for s in payload["students"] if s["student_id"] == sid)
        explore_n = float(row["participation"]["n"])
        explore_of = float(row["participation"]["of"])
        card = self.school._live_student_card(self.class_id, self.session_id, sid)
        chip_n, chip_of = explore._parse_tier1_parts(str(card.get("tier1") or "0/0"))
        self.assertAlmostEqual(explore_n, chip_n, places=2)
        self.assertEqual(int(explore_of), chip_of)
        self.assertGreaterEqual(explore_n, 2.5)
        if float(explore_of) <= 2:
            self.assertGreater(explore_n, float(explore_of))
        skip_key = next(q["question_key"] for q in payload["questions"] if q["stem"].startswith("3+3"))
        skip_cell = next(c for c in row["cells"] if c["question_key"] == skip_key)
        self.assertFalse(skip_cell["participated"])
        weekly_before = float(
            self.school.participation_student_module_answered(self.class_id, mod, sid)
        )
        mc_key = next(
            q["question_key"]
            for q in payload["questions"]
            if q.get("editable") and q.get("has_correct") and q["stem"].startswith("2+2")
        )
        explore.set_cell_change(
            self.school,
            self.class_id,
            key,
            mc_key,
            sid,
            participated=False,
            correct=False,
            changed_by=teacher_id,
        )
        payload2 = explore.explore_payload(self.school, self.class_id, key)
        row2 = next(s for s in payload2["students"] if s["student_id"] == sid)
        weekly_n2 = float(self.school.participation_student_module_answered(self.class_id, mod, sid))
        qs = explore.run_questions(self.school, self.class_id, key)
        cells = explore.read_run_cells(
            self.school, self.class_id, key, student_ids=[sid], questions=qs
        )
        delta = explore.run_graded_cell_participation_delta(cells, qs, sid)
        self.assertAlmostEqual(float(row2["participation"]["n"]), max(0.0, chip_n + delta), places=2)
        self.assertAlmostEqual(weekly_n2 - weekly_before, delta, places=2)
        self.assertEqual(int(row2["participation"]["of"]), chip_of)
        report = self.school.class_participation(self.class_id)
        rep_row = next(s for s in report["students"] if s["student_id"] == sid)
        rep_cell = rep_row["modules"][mod]
        module_card = self.school.student_module_participation(self.class_id, sid, mod)
        self.assertAlmostEqual(float(rep_cell["answered"]), weekly_n2, places=2)
        self.assertAlmostEqual(float(module_card["answered"]), weekly_n2, places=2)
        with self.school._lock:
            before = self.school.conn.execute(
                "SELECT COUNT(*) AS n FROM participation_record_items WHERE class_id = ? AND run_key = ?",
                (self.class_id, key),
            ).fetchone()["n"]
        self.assertGreater(int(before or 0), 0)
        wipe_removed_question(self.school, self.class_id, vote_item_id)
        with self.school._lock:
            left = self.school.conn.execute(
                "SELECT COUNT(*) AS n FROM participation_record_items WHERE class_id = ? AND run_key = ?",
                (self.class_id, key),
            ).fetchone()["n"]
        self.assertEqual(int(left or 0), 0)

    def test_vote_mc_appears_in_explore_grid(self) -> None:
        """Vote MCs captured at End show as record-only columns with student choices."""
        self._use_real_session()
        built = self._build_colour_vote(texts=["blue", "red"], keep=["blue", "red"])
        letters = {row["text"].casefold(): "AB"[i] for i, row in enumerate(built["options"])}
        self.school.submit_live_prompt_response(
            built["vote_prompt"], self.ids[0], {"choice": letters["blue"]}
        )
        self.school.close_live_session_item(self.session_id, built["vote_live_id"])
        self.school.end_live_class_session(self.session_id, record_participation=True)
        key = self._run_key()
        sid = self.ids[0]
        payload_pre = explore.explore_payload(self.school, self.class_id, key)
        student_row = next(s for s in payload_pre["students"] if s["student_id"] == sid)
        vote_cols = [q for q in payload_pre["questions"] if q["bucket"] == "mc" and not q["counted"]]
        self.assertEqual(len(vote_cols), 1)
        self.assertFalse(vote_cols[0]["editable"])
        cell = next(
            c for c in student_row["cells"] if c["question_key"] == vote_cols[0]["question_key"]
        )
        self.assertTrue(cell["participated"])
        self.assertIn("A", cell["answer"])
        with self.school._lock:
            self.assertIsNone(
                self.school.conn.execute(
                    "SELECT 1 FROM participation_items WHERE class_id = ? AND run_key = ? AND question_key = ?",
                    (self.class_id, key, vote_cols[0]["question_key"]),
                ).fetchone()
            )

    def test_quit_clears_participation_record_for_run(self) -> None:
        """Quit with purge removes participation_record rows for that session run."""
        self._use_real_session()
        built = self._build_colour_vote(texts=["blue", "red"], keep=["blue", "red"])
        self.school.submit_live_prompt_response(
            built["vote_prompt"], self.ids[0], {"choice": "A"}
        )
        self.school.close_live_session_item(self.session_id, built["vote_live_id"])
        self.school.end_live_class_session(self.session_id, record_participation=True)
        key = self._run_key()
        ended_sid = self.session_id
        with self.school._lock:
            self.assertGreater(
                int(
                    self.school.conn.execute(
                        "SELECT COUNT(*) FROM participation_record_items WHERE class_id = ? AND run_key = ?",
                        (self.class_id, key),
                    ).fetchone()[0]
                    or 0
                ),
                0,
            )
        self.school.wipe_live_sessions_for_class(
            self.class_id, session_ids=[ended_sid], purge_kept=True
        )
        with self.school._lock:
            left = int(
                self.school.conn.execute(
                    "SELECT COUNT(*) FROM participation_record_items WHERE class_id = ? AND run_key = ?",
                    (self.class_id, key),
                ).fetchone()[0]
                or 0
            )
        self.assertEqual(left, 0)

    def _after_ended_at(self) -> str:
        """ISO stamp one second after this session's ended_at."""
        from datetime import datetime, timedelta

        row = self.school.get_live_session(self.session_id)
        ended = str(row["ended_at"] or "").strip()
        end_dt = datetime.fromisoformat(ended)
        return (end_dt + timedelta(seconds=1)).replace(microsecond=0).isoformat()

    def test_in_class_teacher_step_stays_on_ended_chip_and_explore(self) -> None:
        """Explore = chip at End (in-class board credit included) + cell edits.

        A teacher +1 step during the session makes the chip 2/1 at End
        and Explore 2/1.
        """
        from board_poll_score import adjust

        self._use_real_session()
        self._add(
            {
                "type": "poll",
                "text": "Board step",
                "page_number": 1,
                "stage": "round",
                "answer_with": "board",
                "save_to_bank": False,
                "live_points": 1,
            }
        )
        prompt_id, live_id = self._publish("Board step")
        self.school.append_question_board_ops(
            self.session_id,
            prompt_id,
            self.ids[0],
            [
                {"type": "stroke_add", "id": "s1", "points": [[0.2, 0.2], [0.4, 0.5]]},
                {"type": "stroke_end", "id": "s1"},
            ],
        )
        raised = adjust(self.school, self.session_id, prompt_id, self.ids[0], 1)
        self.assertEqual(int(raised["earned"]), 2)
        self.school.close_live_session_item(self.session_id, live_id)
        self.school.end_live_class_session(self.session_id, record_participation=True)
        self.school.bump_live_card_cache()
        key = self._run_key()
        sid = self.ids[0]
        card = self.school._live_student_card(self.class_id, self.session_id, sid)
        chip_n, chip_of = explore._parse_tier1_parts(str(card.get("tier1") or "0/0"))
        self.assertAlmostEqual(chip_n, 2.0, places=2)
        self.assertEqual(chip_of, 1)
        payload = explore.explore_payload(self.school, self.class_id, key)
        row = next(s for s in payload["students"] if s["student_id"] == sid)
        self.assertAlmostEqual(float(row["participation"]["n"]), 2.0, places=2)
        self.assertEqual(int(row["participation"]["of"]), 1)

    def test_post_class_board_credit_stays_on_course_column(self) -> None:
        """Post-class credit is course-column only; the ended chip and Explore stay put.

        QA repro: after End, a +1 board_poll_credit with updated_at after
        ended_at leaves the chip and Explore at 1/1 while weekly and the
        course column move by 1.
        """
        self._use_real_session()
        self._add({"type": "mc", "text": "2+2", "options": ["1", "2", "3", "4"], "correct_index": 3})
        mc_prompt, mc_live = self._publish("2+2")
        self.school.submit_live_prompt_response(mc_prompt, self.ids[0], {"choice": "D"})
        self.school.close_live_session_item(self.session_id, mc_live)
        self.school.end_live_class_session(self.session_id, record_participation=True)
        key = self._run_key()
        sid = self.ids[0]
        card = self.school._live_student_card(self.class_id, self.session_id, sid)
        chip_n, chip_of = explore._parse_tier1_parts(str(card.get("tier1") or "0/0"))
        self.assertAlmostEqual(chip_n, 1.0, places=2)
        self.assertEqual(chip_of, 1)
        later = self._after_ended_at()
        with self.school._lock:
            item = self.school.conn.execute(
                "SELECT question_key FROM participation_items WHERE class_id = ? AND run_key = ? LIMIT 1",
                (self.class_id, key),
            ).fetchone()
            prompt = self.school.conn.execute(
                "SELECT id FROM live_session_prompts WHERE live_session_id = ? LIMIT 1",
                (self.session_id,),
            ).fetchone()
            self.school.conn.execute(
                """
                INSERT INTO board_poll_credit (
                    run_key, question_key, prompt_id, student_id, worth, delta, completed, updated_at
                )
                VALUES (?, ?, ?, ?, 1, 1, 1, ?)
                """,
                (key, str(item["question_key"]), int(prompt["id"]), sid, later),
            )
            self.school.conn.commit()
        self.school.bump_live_card_cache()
        payload = explore.explore_payload(self.school, self.class_id, key)
        row = next(s for s in payload["students"] if s["student_id"] == sid)
        card_after = self.school._live_student_card(self.class_id, self.session_id, sid)
        after_n, after_of = explore._parse_tier1_parts(str(card_after.get("tier1") or "0/0"))
        self.assertAlmostEqual(after_n, 1.0, places=2)
        self.assertEqual(after_of, 1)
        self.assertAlmostEqual(float(row["participation"]["n"]), 1.0, places=2)
        self.assertEqual(int(row["participation"]["of"]), 1)
        weekly = float(self.school.participation_student_module_answered(self.class_id, "M1", sid))
        self.assertAlmostEqual(weekly, 2.0, places=2)
        report = self.school.class_participation(self.class_id)
        course = next(s for s in report["students"] if s["student_id"] == sid)
        self.assertAlmostEqual(float(course["modules"]["M1"]["answered"]), 2.0, places=2)

    def test_run_chip_combines_every_live_session_row(self) -> None:
        """A newer empty session row must not hide an older session's chip."""
        self._use_real_session()
        built = self._build_colour_vote(texts=["blue", "red"], keep=["blue", "red"])
        self.school.submit_live_prompt_response(
            built["vote_prompt"], self.ids[0], {"choice": "A"}
        )
        self.school.close_live_session_item(self.session_id, built["vote_live_id"])
        self.school.end_live_class_session(self.session_id, record_participation=True)
        key = self._run_key()
        sid = self.ids[0]
        single = explore.run_chip_participation_totals(self.school, self.class_id, key, sid)
        self.assertIsNotNone(single)
        with self.school._lock:
            base = self.school.conn.execute(
                "SELECT * FROM live_class_sessions WHERE id = ?",
                (self.session_id,),
            ).fetchone()
            self.school.conn.execute(
                """
                INSERT INTO live_class_sessions (
                    class_id, offering_id, teacher_user_id, run_key, status,
                    started_at, ended_at, is_test, session_code
                ) VALUES (?, ?, ?, ?, 'ended', ?, ?, ?, ?)
                """,
                (
                    int(base["class_id"]),
                    int(base["offering_id"]),
                    int(base["teacher_user_id"]),
                    str(base["run_key"]),
                    str(base["ended_at"] or base["started_at"]),
                    str(base["ended_at"] or base["started_at"]),
                    int(base["is_test"] or 0),
                    "dup-same-run",
                ),
            )
            self.school.conn.commit()
        combined = explore.run_chip_participation_totals(self.school, self.class_id, key, sid)
        self.assertIsNotNone(combined)
        self.assertAlmostEqual(combined[0], single[0], places=2)
        self.assertEqual(combined[1], single[1])

    def test_thirty_student_card_build_statement_count_matches_95106c04(self) -> None:
        """A 30-student card rebuild issues the same school statements as 95106c04.

        ended_at is read once from the session row already loaded for the
        bundle, then passed into live_card_bonus, so the per-student
        live_class_sessions lookup is gone.
        """
        # Counted on 95106c04 with this same 30-seat cold _live_student_card path.
        baseline = 65
        game = self.school.game
        with game._lock:
            have = int(
                game.conn.execute(
                    "SELECT COUNT(*) FROM students WHERE class_id = ?",
                    (self.class_id,),
                ).fetchone()[0]
                or 0
            )
        extra = 1
        while have < 30:
            game.add_student(self.class_id, codename=f"X{extra}")
            have += 1
            extra += 1
        self.assertEqual(have, 30)
        self.school.bump_live_card_cache()
        seen: list[str] = []
        self.school.conn.set_trace_callback(seen.append)
        try:
            self.school._live_student_card(self.class_id, self.session_id, self.ids[0])
        finally:
            self.school.conn.set_trace_callback(None)
        standalone = [
            sql
            for sql in seen
            if "live_class_sessions" in sql.lower()
            and "ended_at" in sql.lower()
            and "run_key" not in sql.lower()
        ]
        self.assertEqual(standalone, [])
        self.assertEqual(len(seen), baseline)


class Mck608StandaloneGameShowDeleteTests(unittest.TestCase):
    """GameShowDB.delete_student must not require LMS record tables."""

    def test_delete_student_without_record_tables(self) -> None:
        """Standalone game-show DB has no participation_record_* tables."""
        import sys
        import tempfile
        from pathlib import Path

        from paths import MGS_DIR

        if str(MGS_DIR) not in sys.path:
            sys.path.insert(0, str(MGS_DIR))
        from db import GameShowDB

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        data_dir = Path(tmp.name)
        game = GameShowDB(data_dir / "app.sqlite", data_dir)
        self.addCleanup(game.close)
        tables = {
            str(row[0])
            for row in game.conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        self.assertNotIn("participation_record_answers", tables)
        self.assertNotIn("participation_record_items", tables)
        cls = game.create_class(
            year="2026/27",
            semester="Semester 1",
            course_code="MCF3M",
            days_preset="M/W/F",
            time_label="2:00pm",
            codenames=["Ada"],
        )
        class_id = int(cls["id"])
        dash = game.dashboard(class_id)
        student_id = int(dash["students"][0]["id"])
        dash = game.delete_student(class_id, student_id)
        self.assertEqual(len(dash["students"]), 0)


if __name__ == "__main__":
    unittest.main()