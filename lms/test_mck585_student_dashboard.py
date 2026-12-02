#!/usr/bin/env python3
"""MCK-585: Finish These open rows + dashboard engagement numerator."""

from __future__ import annotations

import json
import os
import random
import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

LMS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(LMS_DIR))
sys.path.insert(0, str(LMS_DIR.parent))
os.environ.pop("GOOGLE_CLIENT_ID", None)
os.environ.setdefault("ALLOW_DEV_VERIFICATION_CODE", "1")

from app import create_app  # noqa: E402
from catchup_landing import link_still_open  # noqa: E402
from group_engagement import format_fraction  # noqa: E402
import lesson_slides_explore as explore  # noqa: E402
from participation import level_line  # noqa: E402
from test_participation_mck198 import (  # noqa: E402
    Base,
    open_catchup_ended_iso,
)
from vote_build import (  # noqa: E402
    VOTE_BONUS_SOURCE,
    WIN_BONUS_SOURCE,
    bonus_question_key,
)

TORONTO = ZoneInfo("America/Toronto")


def lesson_slides_module_fraction(school: object, class_id: int, module: str, student_id: int) -> str:
    """Module X/Y on the same latest-run, live-response set as the dashboard."""
    mod = str(module or "").strip().upper()
    offered = school.participation_module_offered(
        int(class_id), mod, include_individual=True, include_group=False
    )
    answered = school.student_dashboard_module_answered(int(class_id), mod, int(student_id))
    return format_fraction(int(answered), int(offered), clamp_to_offered=True)


class Mck585AcceptanceTest(Base):
    """8-q M6 C1, 1-q overwrite, 3-q M6 C2 → 4/4 Level 4 on dashboard."""

    def test_dashboard_acceptance_4_of_4(self) -> None:
        sid = self.students[0]
        for _ in range(8):
            self.run_class(
                "M6",
                "C1",
                individual=8,
                group=0,
                answers={sid: 8},
                wipe=False,
            )
        self.run_class("M6", "C1", individual=1, group=0, answers={sid: 1}, wipe=False)
        self.run_class("M6", "C2", individual=3, group=0, answers={sid: 3}, wipe=False)
        dash = self.school.student_dashboard_payload(self.class_id, sid)
        self.assertEqual(dash["individual_engagement"], "4/4")
        self.assertEqual(dash["this_module"]["line"], "4/4 completed · Level 4")
        self.assertEqual(
            lesson_slides_module_fraction(self.school, self.class_id, "M6", sid),
            dash["individual_engagement"],
        )


class Mck585FinishTheseTest(Base):
    def setUp(self) -> None:
        super().setUp()
        self.sid = self.students[0]
        self.run_class("M1", "C1", individual=2, group=0, answers={self.sid: 1})

    def _link(self, module: str = "M1", slot: str = "C1") -> dict:
        for row in self.school.list_catchup_links(self.class_id):
            if row.get("live_module") == module and row.get("live_slot") == slot:
                return {**row, "class_id": self.class_id}
        raise AssertionError(f"missing link {module} {slot}")

    def test_legacy_null_open_until_matches_submit_gate(self) -> None:
        link = self._link()
        with self.school._lock:
            self.school.conn.execute(
                "UPDATE catchup_links SET open_until = NULL WHERE token = ?",
                (str(link["token"]),),
            )
            self.school.conn.commit()
        row = {**link, "class_id": self.class_id, "is_open": 1}
        self.assertTrue(link_still_open(self.school, row))
        dash = self.school.student_dashboard_payload(self.class_id, self.sid)
        tokens = {row["token"] for row in dash["finish_these"]}
        self.assertIn(str(link["token"]), tokens)
        open_q = [
            q
            for q in self.school.catchup_questions(str(link["token"]), self.sid)
            if not q.get("answered") and not q.get("read_only")
        ]
        self.assertTrue(open_q)
        key = str(open_q[0]["question_key"])
        self.assertTrue(
            self.school.submit_catchup_answer(str(link["token"]), self.sid, key, "B")
        )
        past = (datetime.now(TORONTO) - timedelta(days=30)).replace(microsecond=0)
        with self.school._lock:
            self.school.conn.execute(
                """
                UPDATE catchup_links SET open_until = ?, is_open = 1
                WHERE token = ?
                """,
                (past.isoformat(timespec="seconds"), str(link["token"])),
            )
            self.school.conn.execute(
                "UPDATE live_class_sessions SET ended_at = ? WHERE run_key = ?",
                ((past - timedelta(days=7)).replace(tzinfo=None).isoformat(), str(link["run_key"])),
            )
            self.school.conn.commit()
        stale = self.school.get_catchup_link(str(link["token"]))
        self.assertFalse(
            link_still_open(self.school, {**stale, "class_id": self.class_id})
        )
        closed_dash = self.school.student_dashboard_payload(self.class_id, self.sid)
        self.assertNotIn(
            str(link["token"]),
            {r["token"] for r in closed_dash["finish_these"]},
        )
        with self.assertRaises(PermissionError):
            self.school.submit_catchup_answer(str(link["token"]), self.sid, key, "B")

    def test_open_until_dst_crossing_et(self) -> None:
        """Stored deadline remains open inside the window across a DST shift."""
        close = datetime(2025, 11, 9, 9, 0, 0, tzinfo=TORONTO).replace(microsecond=0)
        link = self._link()
        stored = close.isoformat(timespec="seconds")
        row = {
            **link,
            "class_id": self.class_id,
            "open_until": stored,
            "is_open": 1,
        }
        just_before = close - timedelta(seconds=1)
        self.assertTrue(link_still_open(self.school, row, now=just_before))
        self.assertTrue(link_still_open(self.school, row, now=close))
        self.assertFalse(
            link_still_open(self.school, row, now=close + timedelta(seconds=1))
        )

    def test_is_open_flags_respect_deadline(self) -> None:
        link = self._link()
        future = (datetime.now(TORONTO) + timedelta(days=5)).replace(microsecond=0)
        past = (datetime.now(TORONTO) - timedelta(days=1)).replace(microsecond=0)
        with self.school._lock:
            self.school.conn.execute(
                """
                UPDATE catchup_links
                SET is_open = 0, open_until = ?
                WHERE token = ?
                """,
                (future.isoformat(timespec="seconds"), str(link["token"])),
            )
            self.school.conn.commit()
        dash = self.school.student_dashboard_payload(self.class_id, self.sid)
        self.assertFalse(any(r["token"] == link["token"] for r in dash["finish_these"]))
        with self.school._lock:
            self.school.conn.execute(
                """
                UPDATE catchup_links
                SET is_open = 1, open_until = ?
                WHERE token = ?
                """,
                (past.isoformat(timespec="seconds"), str(link["token"])),
            )
            self.school.conn.commit()
        dash_closed = self.school.student_dashboard_payload(self.class_id, self.sid)
        self.assertFalse(any(r["token"] == link["token"] for r in dash_closed["finish_these"]))

    def test_open_until_boundary_et(self) -> None:
        close = (datetime.now(TORONTO) + timedelta(days=3)).replace(microsecond=0)
        link = self._link()
        stored = close.isoformat(timespec="seconds")
        with self.school._lock:
            self.school.conn.execute(
                "UPDATE catchup_links SET open_until = ?, is_open = 1 WHERE token = ?",
                (stored, str(link["token"])),
            )
            self.school.conn.commit()
        row = {**link, "open_until": stored, "is_open": 1}
        self.assertTrue(link_still_open(self.school, row, now=close))
        self.assertFalse(
            link_still_open(self.school, row, now=close + timedelta(seconds=1))
        )
        dash_open = self.school.student_dashboard_payload(self.class_id, self.sid)
        self.assertTrue(any(r["token"] == link["token"] for r in dash_open["finish_these"]))
    def test_finish_these_hidden_after_close_plus_one_second(self) -> None:
        """Dashboard Finish These drops the row one second after the deadline."""
        from unittest.mock import patch

        import catchup_landing as landing

        close = (datetime.now(TORONTO) + timedelta(days=1)).replace(microsecond=0)
        link = self._link()
        stored = close.isoformat(timespec="seconds")
        with self.school._lock:
            self.school.conn.execute(
                "UPDATE catchup_links SET open_until = ?, is_open = 1 WHERE token = ?",
                (stored, str(link["token"])),
            )
            self.school.conn.commit()
        frozen = close + timedelta(seconds=1)
        original_still_open = landing.link_still_open

        def still_open(school, link, *, now=None):
            return original_still_open(school, link, now=frozen)

        with patch.object(landing, "link_still_open", still_open):
            dash = self.school.student_dashboard_payload(self.class_id, self.sid)
        self.assertFalse(any(r["token"] == link["token"] for r in dash["finish_these"]))

    def test_distinct_module_labels(self) -> None:
        self.run_class(
            "M5",
            "C1",
            individual=1,
            group=0,
            answers={self.sid: 0},
            ensure_data_indices=(0,),
            wipe=False,
        )
        self.run_class(
            "M6",
            "C1",
            individual=1,
            group=0,
            answers={self.sid: 0},
            ensure_data_indices=(0,),
            wipe=False,
        )
        dash = self.school.student_dashboard_payload(self.class_id, self.sid)
        labels = [row["finish_row_label"] for row in dash["finish_these"]]
        m5 = [text for text in labels if text.startswith("M5 ·")]
        m6 = [text for text in labels if text.startswith("M6 ·")]
        self.assertEqual(len(m5), 1)
        self.assertEqual(len(m6), 1)
        self.assertNotEqual(m5[0][:12], m6[0][:12])


class Mck585NumeratorTest(Base):
    def test_numerator_never_exceeds_denominator(self) -> None:
        sid = self.students[0]
        for mod, slot, n in (
            ("M6", "C1", 4),
            ("M6", "C1", 1),
            ("M6", "C2", 3),
            ("M6", "C3", 2),
        ):
            self.run_class(
                mod,
                slot,
                individual=n,
                group=0,
                answers={sid: max(0, n - 1)},
                wipe=False,
            )
        dash = self.school.student_dashboard_payload(self.class_id, sid)
        earned_s, offered_s = dash["individual_engagement"].split("/")
        earned, offered = int(earned_s), int(offered_s)
        self.assertLessEqual(earned, offered)
        self.assertEqual(
            dash["individual_engagement"],
            format_fraction(earned, offered, clamp_to_offered=True),
        )
        self.assertEqual(
            dash["individual_engagement"].split("/")[0],
            str(min(earned, offered)),
        )
        if dash["this_module"]["line"]:
            clamped = level_line(earned, offered)
            if clamped:
                self.assertIn(
                    dash["individual_engagement"].split("/")[0],
                    dash["this_module"]["line"],
                )

    def test_superseded_run_answers_do_not_inflate_dashboard(self) -> None:
        sid = self.students[0]
        self.run_class("M6", "C1", individual=5, group=0, answers={sid: 5}, wipe=False)
        self.run_class(
            "M6",
            "C1",
            individual=1,
            group=0,
            answers={sid: 0},
            ensure_data_indices=(0,),
            wipe=False,
        )
        dash = self.school.student_dashboard_payload(self.class_id, sid)
        self.assertEqual(dash["individual_engagement"], "0/1")

    def test_random_sequences_invariant(self) -> None:
        sid = self.students[0]
        rng = random.Random(585)
        for _ in range(12):
            mod = f"M{rng.randint(1, 3)}"
            slot = f"C{rng.randint(1, 2)}"
            n = rng.randint(1, 4)
            self.run_class(
                mod,
                slot,
                individual=n,
                group=0,
                answers={sid: rng.randint(0, n)},
                wipe=False,
            )
        dash = self.school.student_dashboard_payload(self.class_id, sid)
        a_s, o_s = dash["individual_engagement"].split("/")
        self.assertLessEqual(int(a_s), int(o_s))


class Mck585StudentIsolationTest(Base):
    def test_dashboard_scoped_per_student(self) -> None:
        if len(self.students) < 2:
            self.skipTest("needs two students")
        a, b = self.students[0], self.students[1]
        self.run_class("M3", "C1", individual=2, group=0, answers={a: 2, b: 0}, wipe=False)
        dash_a = self.school.student_dashboard_payload(self.class_id, a)
        dash_b = self.school.student_dashboard_payload(self.class_id, b)
        self.assertNotEqual(dash_a["individual_engagement"], dash_b["individual_engagement"])

    def test_two_roster_rows_do_not_double_module_count(self) -> None:
        primary, shadow = self.students[0], self.students[1]
        self.run_class(
            "M3",
            "C2",
            individual=2,
            group=0,
            answers={primary: 2, shadow: 1},
            wipe=False,
        )
        dash_primary = self.school.student_dashboard_payload(self.class_id, primary)
        dash_shadow = self.school.student_dashboard_payload(self.class_id, shadow)
        self.assertEqual(dash_primary["individual_engagement"], "2/2")
        self.assertEqual(dash_shadow["individual_engagement"], "1/2")


class Mck585SectionVisibilityTest(Base):
    def test_hide_finish_section_without_catchup_history(self) -> None:
        dash = self.school.student_dashboard_payload(self.class_id, self.students[0])
        self.assertFalse(dash.get("show_finish_these_section"))


class Mck585CatchupOnlyCreditTest(Base):
    def test_catchup_only_answers_count_on_dashboard(self) -> None:
        sid = self.students[0]
        self.run_class(
            "M2",
            "C1",
            individual=2,
            group=0,
            answers={},
            ensure_data_indices=(0, 1),
            wipe=False,
        )
        link = next(
            x for x in self.school.list_catchup_links(self.class_id) if x["live_module"] == "M2"
        )
        qs = [q for q in self.school.catchup_questions(str(link["token"]), sid) if not q["answered"]]
        self.assertGreaterEqual(len(qs), 1)
        self.school.submit_catchup_answer(
            str(link["token"]),
            sid,
            str(qs[0]["question_key"]),
            {"choice": "B"},
        )
        dash = self.school.student_dashboard_payload(self.class_id, sid)
        earned, offered = (int(x) for x in dash["individual_engagement"].split("/"))
        self.assertGreaterEqual(earned, 1)
        self.assertGreaterEqual(offered, 1)


class Mck585FormatFractionClampTest(unittest.TestCase):
    def test_clamp_displays_offered_cap(self) -> None:
        self.assertEqual(format_fraction(11, 4, clamp_to_offered=True), "4/4")


class Mck585ParticipationHelper(Base):
    def _wire_participation_column(self, run_key: str, answered: int) -> int:
        """Attach a tracker column for one participation run (MCK-230)."""
        student = self.students[0]
        credits = {student: answered} if answered > 0 else {}
        self.school.game.persist_end_class_column(
            self.class_id,
            [student],
            credits,
            include_attendance=True,
            include_participation=bool(credits),
            run_key=run_key,
            create_game=True,
        )
        row = self.school.game.conn.execute(
            "SELECT session_id FROM live_participation_credits WHERE run_key = ?",
            (run_key,),
        ).fetchone()
        self.assertIsNotNone(row)
        return int(row["session_id"])

    def test_two_runs_dashboard_caps_while_first_session_report_unchanged(self) -> None:
        """Dashboard latest slot is N/N; the first run's session cell keeps its answers."""
        sid = self.students[0]
        first = self.run_class("M6", "C1", individual=3, group=0, answers={sid: 3}, wipe=False)
        first_session = self._wire_participation_column(first, 3)
        second = self.run_class(
            "M6",
            "C1",
            individual=1,
            group=0,
            answers={sid: 1},
            wipe=False,
        )
        dash = self.school.student_dashboard_payload(self.class_id, sid)
        earned, offered = (int(x) for x in dash["individual_engagement"].split("/"))
        self.assertLessEqual(earned, offered)
        self.assertEqual(dash["individual_engagement"], "1/1")
        cells = self.school.participation_individual_session_cells(self.class_id)
        self.assertEqual(cells.get(f"{first_session}:{sid}"), 3)
        offered_first = self.school.participation_run_offered(
            self.class_id,
            first,
            include_individual=True,
            include_group=False,
        )
        self.assertEqual(offered_first, 3)
        summary = self.school.engagement_summary_for_run(self.class_id, first)
        self.assertIsNotNone(summary)
        latest_key = self.school._latest_real_run_key_for_slot(self.class_id, "M6", "C1")
        self.assertEqual(latest_key, second)

    def test_test_mode_and_quit_runs_never_latest(self) -> None:
        real = self.run_class("M7", "C1", individual=1, group=0, answers={self.students[0]: 1}, wipe=False)
        test = self.run_class(
            "M7",
            "C1",
            individual=5,
            group=0,
            answers={self.students[0]: 5},
            live_run=False,
            wipe=False,
        )
        self.school.set_participation_run_real(self.class_id, test, False, user_id=int(self.teacher["id"]))
        self.assertEqual(
            self.school._latest_real_run_key_for_slot(self.class_id, "M7", "C1"),
            real,
        )
    def test_explore_on_superseded_run_not_in_dashboard_counts(self) -> None:
        sid = self.students[0]
        old = self.run_class("M8", "C1", individual=2, group=0, answers={sid: 1}, wipe=False)
        new = self.run_class(
            "M8",
            "C1",
            individual=1,
            group=0,
            answers={sid: 0},
            ensure_data_indices=(0,),
            wipe=False,
        )
        qkey = self.school.conn.execute(
            "SELECT question_key FROM participation_items WHERE class_id = ? AND run_key = ?",
            (self.class_id, old),
        ).fetchone()[0]
        explore.set_cell_change(
            self.school,
            self.class_id,
            old,
            str(qkey),
            sid,
            participated=True,
            correct=None,
            changed_by=int(self.teacher["id"]),
        )
        dash = self.school.student_dashboard_payload(self.class_id, sid)
        self.assertEqual(dash["individual_engagement"], "0/1")
        self.assertEqual(
            self.school._latest_real_run_key_for_slot(self.class_id, "M8", "C1"),
            new,
        )

    def test_non_scored_item_excluded_from_dashboard_offered(self) -> None:
        sid = self.students[0]
        run_key = self.run_class(
            "M9",
            "C1",
            individual=1,
            group=0,
            answers={},
            ensure_data_indices=(0,),
            wipe=False,
        )
        with self.school._lock:
            row = self.school.conn.execute(
                "SELECT id, item_json FROM participation_items WHERE class_id = ? AND run_key = ? LIMIT 1",
                (self.class_id, run_key),
            ).fetchone()
            item = json.loads(row["item_json"] or "{}")
            item["participation_grade"] = False
            item["vote_source"] = {"fixture": "mck585"}
            payload = json.dumps(item)
            self.school.conn.execute(
                "UPDATE participation_items SET item_json = ? WHERE id = ?",
                (payload, int(row["id"])),
            )
            self.school.conn.execute(
                """
                UPDATE live_session_items SET item_json = ?
                WHERE live_session_id = (
                    SELECT id FROM live_class_sessions WHERE run_key = ? LIMIT 1
                )
                """,
                (payload, run_key),
            )
            self.school.conn.commit()
        offered = self.school.participation_module_offered(
            self.class_id, "M9", include_individual=True, include_group=False
        )
        self.assertEqual(offered, 0)
        dash = self.school.student_dashboard_payload(self.class_id, sid)
        self.assertEqual(dash["individual_engagement"], "0/0")

    def test_dashboard_matches_lesson_slides_module_fraction(self) -> None:
        sid = self.students[0]
        self.run_class("M4", "C1", individual=2, group=0, answers={sid: 1}, wipe=False)
        self.run_class("M4", "C2", individual=1, group=0, answers={sid: 1}, wipe=False)
        dash = self.school.student_dashboard_payload(self.class_id, sid)
        parity = lesson_slides_module_fraction(self.school, self.class_id, "M4", sid)
        self.assertEqual(dash["individual_engagement"], parity)

    def test_duplicate_answer_rows_do_not_double_dashboard_count(self) -> None:
        sid = self.students[0]
        self.run_class("M4", "C2", individual=5, group=0, answers={sid: 5}, wipe=False)
        self.run_class(
            "M4",
            "C2",
            individual=1,
            group=0,
            answers={sid: 1},
            ensure_data_indices=(0,),
            wipe=False,
        )
        answered = self.school.student_dashboard_module_answered(self.class_id, "M4", sid)
        raw = self.school._participation_counts(self.class_id, "M4", sid)[1].get((sid, "M4"), {}).get("n", 0)
        self.assertGreater(raw, answered)
        dash = self.school.student_dashboard_payload(self.class_id, sid)
        self.assertEqual(dash["individual_engagement"], "1/1")


class Mck585GroupSkipFinishTest(Base):
    def test_group_only_slot_has_no_finish_row(self) -> None:
        sid = self.students[0]
        self.run_class(
            "M2",
            "C1",
            individual=0,
            group=2,
            answers={sid: 2},
            wipe=False,
        )
        dash = self.school.student_dashboard_payload(self.class_id, sid)
        self.assertFalse(
            any(row["live_slot"] == "C1" and row["live_module"] == "M2" for row in dash["finish_these"])
        )


class Mck585LcQaGateTest(Base):
    """LC QA items 4 and 6 on PR #565."""

    def test_done_slot_excludes_finish_these_when_latest_run_complete(self) -> None:
        """QA 6: Done N/N must not show catch-up open for never-live superseded items."""
        sid = self.students[0]
        old_run = self.run_class(
            "M6",
            "C1",
            individual=3,
            group=0,
            answers={sid: 0},
            ensure_data_indices=(0, 1, 2),
            wipe=False,
        )
        self.run_class(
            "M6",
            "C1",
            individual=1,
            group=0,
            answers={sid: 1},
            wipe=False,
        )
        self.assertIsNone(
            self.school.conn.execute(
                """
                SELECT 1 FROM participation_answers
                WHERE class_id = ? AND run_key = ? AND student_id = ? AND source = 'live'
                LIMIT 1
                """,
                (self.class_id, old_run, sid),
            ).fetchone()
        )
        dash = self.school.student_dashboard_payload(self.class_id, sid)
        c1 = next(row for row in dash["this_module"]["slots"] if row["slot"] == "C1")
        self.assertEqual(c1["state"], "done")
        earned, offered = (int(x) for x in dash["individual_engagement"].split("/"))
        self.assertEqual(earned, offered)
        self.assertEqual(dash["individual_engagement"], "1/1")
        m6_c1_rows = [
            row
            for row in dash["finish_these"]
            if row.get("live_module") == "M6" and row.get("live_slot") == "C1"
        ]
        self.assertEqual(m6_c1_rows, [])
        latest_token = next(
            row["token"]
            for row in self.school.list_catchup_links(self.class_id)
            if row.get("live_module") == "M6" and row.get("live_slot") == "C1"
        )
        self.assertEqual(self.school.catchup_submittable_open_count(latest_token, sid), 0)

    def test_earlier_module_open_catchup_stays_after_later_module_runs(self) -> None:
        """QA 4: still-open catch-up from an earlier module keeps its module label."""
        sid = self.students[0]
        self.run_class(
            "M2",
            "C1",
            individual=2,
            group=0,
            answers={sid: 0},
            ensure_data_indices=(0, 1),
            wipe=False,
        )
        for slot in ("C2", "C3", "C4"):
            self.run_class(
                "M2",
                slot,
                individual=1,
                group=0,
                answers={sid: 1},
                wipe=False,
            )
        future = (datetime.now(TORONTO) + timedelta(days=5)).replace(microsecond=0)
        with self.school._lock:
            self.school.conn.execute(
                """
                UPDATE catchup_links
                SET open_until = ?, is_open = 1
                WHERE class_id = ?
                """,
                (future.isoformat(timespec="seconds"), self.class_id),
            )
            self.school.conn.commit()
        self.run_class(
            "M3",
            "C1",
            individual=1,
            group=0,
            answers={sid: 1},
            wipe=False,
        )
        self.assertTrue(self.school.module_complete(self.class_id, "M2"))
        dash = self.school.student_dashboard_payload(self.class_id, sid)
        self.assertEqual(dash["current_module"], "M3")
        m2_rows = [row for row in dash["finish_these"] if row.get("live_module") == "M2"]
        self.assertEqual(len(m2_rows), 1)
        self.assertTrue(m2_rows[0]["finish_row_label"].startswith("M2 ·"))
        self.assertGreater(int(m2_rows[0]["open_count"]), 0)


class Mck585DashboardTeacherStepTest(Base):
    """Board poll teacher steps respect latest-run-per-slot on the dashboard only."""

    def _teacher_board_delta(self, run_key: str, student_id: int, delta: int) -> None:
        """Insert one teacher up/down step on a participation question."""
        row = self.school.conn.execute(
            """
            SELECT question_key
            FROM participation_items
            WHERE class_id = ? AND run_key = ?
            ORDER BY question_key
            LIMIT 1
            """,
            (self.class_id, str(run_key)),
        ).fetchone()
        self.assertIsNotNone(row)
        stamp = "2026-11-17T10:00:00"
        with self.school._lock:
            self.school.conn.execute(
                """
                INSERT INTO board_poll_credit (
                    run_key, prompt_id, student_id, question_key, worth,
                    completed, delta, updated_at
                ) VALUES (?, ?, ?, ?, 1, 0, ?, ?)
                ON CONFLICT(run_key, prompt_id, student_id) DO UPDATE SET
                    delta = delta + excluded.delta,
                    updated_at = excluded.updated_at
                """,
                (
                    str(run_key),
                    58401,
                    int(student_id),
                    str(row["question_key"]),
                    int(delta),
                    stamp,
                ),
            )
            self.school.conn.commit()

    def test_weekly_teacher_step_on_superseded_run_still_counts(self) -> None:
        sid = self.students[0]
        old_run = self.run_class(
            "M6",
            "C1",
            individual=2,
            group=0,
            answers={sid: 0},
            ensure_data_indices=(0, 1),
            wipe=False,
        )
        self.run_class(
            "M6",
            "C1",
            individual=1,
            group=0,
            answers={sid: 0},
            ensure_data_indices=(0,),
            wipe=False,
        )
        self._teacher_board_delta(old_run, sid, 2)
        dash = self.school.student_dashboard_payload(self.class_id, sid)
        weekly = self.school.participation_student_module_answered(self.class_id, "M6", sid)
        self.assertEqual(dash["individual_engagement"], "0/1")
        self.assertGreaterEqual(float(weekly), 2.0)

    def test_superseded_run_teacher_step_ignored_latest_counts(self) -> None:
        sid = self.students[0]
        old_run = self.run_class(
            "M6",
            "C1",
            individual=5,
            group=0,
            answers={sid: 0},
            ensure_data_indices=tuple(range(5)),
            wipe=False,
        )
        new_run = self.run_class(
            "M6",
            "C1",
            individual=1,
            group=0,
            answers={sid: 0},
            ensure_data_indices=(0,),
            wipe=False,
        )
        self._teacher_board_delta(old_run, sid, 1)
        dash = self.school.student_dashboard_payload(self.class_id, sid)
        self.assertEqual(dash["individual_engagement"], "0/1")
        self._teacher_board_delta(new_run, sid, 1)
        dash = self.school.student_dashboard_payload(self.class_id, sid)
        self.assertEqual(dash["individual_engagement"], "1/1")


class Mck585DashboardVoteBonusTest(Base):
    def test_vote_and_win_bonus_keys_do_not_change_dashboard_xy(self) -> None:
        sid = self.students[0]
        run_key = self.run_class(
            "M6",
            "C1",
            individual=2,
            group=0,
            answers={sid: 1},
            wipe=False,
        )
        row = self.school.conn.execute(
            """
            SELECT question_key
            FROM participation_items
            WHERE class_id = ? AND run_key = ?
            ORDER BY question_key
            LIMIT 1
            """,
            (self.class_id, run_key),
        ).fetchone()
        self.assertIsNotNone(row)
        base_key = str(row["question_key"])
        vote_key = bonus_question_key(base_key, VOTE_BONUS_SOURCE)
        win_key = bonus_question_key(base_key, WIN_BONUS_SOURCE)
        dash_before = self.school.student_dashboard_payload(self.class_id, sid)
        answered, _offered = dash_before["individual_engagement"].split("/")
        when = "2026-11-17T10:05:00"
        with self.school._lock:
            for key, source, points in (
                (vote_key, VOTE_BONUS_SOURCE, 0.25),
                (win_key, WIN_BONUS_SOURCE, 0.5),
            ):
                self.school.conn.execute(
                    """
                    INSERT OR IGNORE INTO participation_answers (
                        class_id, run_key, live_module, question_key,
                        student_id, source, answer_json, answered_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        self.class_id,
                        run_key,
                        "M6",
                        key,
                        sid,
                        source,
                        json.dumps({"points": points, "kind": source}),
                        when,
                    ),
                )
            self.school.conn.commit()
        dash_after = self.school.student_dashboard_payload(self.class_id, sid)
        self.assertEqual(dash_before["individual_engagement"], dash_after["individual_engagement"])
        weekly = self.school.participation_student_module_answered(self.class_id, "M6", sid)
        self.assertGreater(float(weekly), float(answered))


class Mck585DedupeFinishRowTest(Base):
    def test_two_m6_c1_runs_yield_one_finish_row(self) -> None:
        sid = self.students[0]
        self.run_class(
            "M6",
            "C1",
            individual=1,
            group=0,
            answers={sid: 0},
            ensure_data_indices=(0,),
            wipe=False,
        )
        self.run_class(
            "M6",
            "C1",
            individual=1,
            group=0,
            answers={sid: 0},
            ensure_data_indices=(0,),
            wipe=False,
        )
        dash = self.school.student_dashboard_payload(self.class_id, sid)
        m6_c1 = [
            row for row in dash["finish_these"] if row["live_module"] == "M6" and row["live_slot"] == "C1"
        ]
        self.assertEqual(len(m6_c1), 1)


if __name__ == "__main__":
    unittest.main()