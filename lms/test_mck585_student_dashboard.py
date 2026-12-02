#!/usr/bin/env python3
"""MCK-585: Finish These open rows + dashboard engagement numerator."""

from __future__ import annotations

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
from participation import level_line  # noqa: E402
from test_participation_mck198 import (  # noqa: E402
    Base,
    open_catchup_ended_iso,
)

TORONTO = ZoneInfo("America/Toronto")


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
        slides = self.school.student_module_participation(self.class_id, sid, "M6")
        self.assertEqual(
            format_fraction(int(slides["answered"]), int(slides["offered"])),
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
        self.assertTrue(link_still_open(self.school, link))
        dash = self.school.student_dashboard_payload(self.class_id, self.sid)
        tokens = {row["token"] for row in dash["finish_these"]}
        self.assertIn(str(link["token"]), tokens)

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


if __name__ == "__main__":
    unittest.main()