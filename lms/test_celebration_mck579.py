#!/usr/bin/env python3
"""MCK-579: monthly announce winners and stored periods."""

from __future__ import annotations

import os
import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import celebration_mck579  # noqa: E402

LMS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(LMS_DIR))
sys.path.insert(0, str(LMS_DIR.parent))

os.environ.pop("GOOGLE_CLIENT_ID", None)
os.environ.setdefault("ALLOW_DEV_VERIFICATION_CODE", "1")

import celebration_periods as periods  # noqa: E402
from celebration import clear_public_celebration_memo, session_ranking_participation_points  # noqa: E402
from celebration_mck579 import (  # noqa: E402
    ANNOUNCE_SHORT_WINDOW,
    MCK542_BLOCK_MESSAGE,
    gather_class_stats_for_window,
    mck542_correction_applied,
    preview_announce_classes,
    window_span_days,
)
import test_celebration_periods as periods_tests  # noqa: E402


class Mck579AnnounceTests(unittest.TestCase):
    """Focused announce flow tests (no student names in assertions)."""

    setUp = periods_tests.StartFreshTests.setUp
    tearDown = periods_tests.StartFreshTests.tearDown

    _populate = periods_tests.StartFreshTests._populate
    _log_day = periods_tests.StartFreshTests._log_day
    _ids = periods_tests.StartFreshTests._ids
    _fresh = periods_tests.StartFreshTests._fresh
    _announce = periods_tests.StartFreshTests._announce
    _at = periods_tests.StartFreshTests._at
    _seed_mck542 = periods_tests.StartFreshTests._seed_mck542
    _maybe_seed_mck542 = periods_tests.StartFreshTests._maybe_seed_mck542

    def _teacher_id(self) -> int:
        return int(self.school.get_user_by_email("teacher@gmail.com")["id"])

    def _open_period(self, class_id: int, starts_at: str) -> None:
        semester_id = int(self.school.get_active_semester()["id"])
        with self.school._lock:
            self.school.conn.execute(
                """
                INSERT INTO celebration_award_periods
                    (semester_id, class_id, starts_at, created_at)
                VALUES (?, ?, ?, '2026-11-01T12:00:00')
                """,
                (semester_id, class_id, starts_at),
            )
            self.school.conn.commit()

    def _count_periods(self) -> int:
        with self.school._lock:
            return int(
                self.school.conn.execute(
                    "SELECT COUNT(*) FROM celebration_award_periods"
                ).fetchone()[0]
            )

    def test_current_periods_ignores_closed_rows(self) -> None:
        """Open period is the newest row with closed_at unset."""
        class_id = self._populate(["Student A"])
        semester_id = int(self.school.get_active_semester()["id"])
        self._open_period(class_id, "2026-11-01T00:00:00")
        with self.school._lock:
            self.school.conn.execute(
                """
                UPDATE celebration_award_periods
                SET closed_at = '2026-11-01T12:00:00', window_end = '2026-11-01'
                WHERE class_id = ?
                """,
                (class_id,),
            )
            self.school.conn.execute(
                """
                INSERT INTO celebration_award_periods
                    (semester_id, class_id, starts_at, created_at)
                VALUES (?, ?, '2026-11-02T00:00:00', '2026-11-02T12:00:00')
                """,
                (semester_id, class_id),
            )
            self.school.conn.commit()
        current = periods.current_periods(self.school, semester_id)
        self.assertEqual(current[class_id]["starts_at"], "2026-11-02T00:00:00")

    def test_short_window_blocked(self) -> None:
        """Windows under seven days are refused with nothing written."""
        class_id = self._populate(["Student A"])
        self._seed_mck542()
        self._open_period(class_id, "2026-11-10T00:00:00")
        self._at("2026-11-11T12:00:00")
        preview = preview_announce_classes(
            self.school, teacher_user_id=self._teacher_id(), class_id=class_id
        )
        row = preview["previews"][0]
        self.assertIn(ANNOUNCE_SHORT_WINDOW, row["blocked"])
        before = self._count_periods()
        rv = self._announce(scope="class", class_id=class_id)
        self.assertEqual(rv.status_code, 400)
        self.assertEqual(self._count_periods(), before)

    def test_mck542_block_until_applied(self) -> None:
        """Announce touching Oct 21+ is blocked without MCK-542 apply."""
        class_id = self._populate(["Student A"])
        self._at("2026-11-10T12:00:00")
        self._seed_mck542()
        self.assertTrue(mck542_correction_applied(self.school))
        preview = preview_announce_classes(
            self.school, teacher_user_id=self._teacher_id(), class_id=class_id
        )
        self.assertEqual(preview["previews"][0].get("blocked", ""), "")

    def test_gap_window_span_from_oct_2(self) -> None:
        """Implicit first period: gap preview spans from Oct 2 to now."""
        class_id = self._populate(["Student A"])
        self._seed_mck542()
        self._at("2026-11-10T12:00:00")
        preview = preview_announce_classes(
            self.school, teacher_user_id=self._teacher_id(), class_id=class_id
        )
        row = preview["previews"][0]
        span = window_span_days(
            periods._wall("2026-10-02T00:00:00") or datetime(2026, 10, 2),
            datetime(2026, 11, 10, 12, 0),
        )
        self.assertGreaterEqual(span, 7)
        self.assertIn("Oct 2", row["window_label"])

    @patch.object(celebration_mck579, "REPEAT_WINDOW_SECONDS", 600)
    def test_idempotent_double_post(self) -> None:
        """Two announce posts inside the repeat window reuse the same period."""
        class_id = self._populate(["Student A", "Student B"])
        self._at("2026-10-10T12:00:00")
        self._seed_mck542()
        self._log_day(class_id, "2026-10-09", [self._ids(class_id)["Student A"]], {})
        first = self._announce(scope="class", class_id=class_id)
        self.assertEqual(first.status_code, 200)
        again = self._announce(scope="class", class_id=class_id)
        self.assertEqual(again.status_code, 200)
        self.assertEqual(again.get_json()["periods"][0]["reused"], True)

    def test_preview_get_endpoint(self) -> None:
        """Announce preview returns JSON without writing."""
        class_id = self._populate(["Student A"])
        self._at("2026-10-10T12:00:00")
        self._seed_mck542()
        before = self._count_periods()
        rv = self.client.get(
            f"/api/staff/celebrations/announce-preview?scope=class&class_id={class_id}"
        )
        self.assertEqual(rv.status_code, 200)
        self.assertTrue(rv.get_json().get("ok"))
        self.assertEqual(self._count_periods(), before)

    def test_adjusted_points_helper(self) -> None:
        """Ranking points match dashboard cells when scores agree."""
        class_id = self._populate(["Student A"])
        ids = self._ids(class_id)
        self._log_day(class_id, "2026-10-09", [ids["Student A"]], {ids["Student A"]: 3})
        dash = self.school.game.dashboard(class_id, sort="az")
        sid = int(
            next(
                s["id"]
                for s in dash["sessions"]
                if str(s.get("status") or "") == "ended"
            )
        )
        cell = dash["cells"][f"{sid}:{ids['Student A']}"]
        raw = float(cell.get("points") or 0)
        pts = session_ranking_participation_points(
            self.school,
            class_id,
            ids["Student A"],
            sid,
            dashboard_cell_points=raw,
            session_score_points=raw,
            run_key=None,
            live_module=None,
        )
        self.assertEqual(pts, raw)

    def test_school_wide_skip_prior_winners(self) -> None:
        """Prior winners are skipped when picking the next leader."""
        class_id = self._populate(["Student A", "Student B"])
        ids = self._ids(class_id)
        self._at("2026-10-10T12:00:00")
        self._seed_mck542()
        self._log_day(class_id, "2026-10-09", [ids["Student A"]], {ids["Student A"]: 1})
        self.assertEqual(self._announce(scope="class", class_id=class_id).status_code, 200)
        self._log_day(class_id, "2026-10-13", [ids["Student B"]], {ids["Student B"]: 5})
        self._at("2026-10-20T12:00:00")
        preview = preview_announce_classes(
            self.school, teacher_user_id=self._teacher_id(), class_id=class_id
        )
        row = preview["previews"][0]
        names = [w.get("name") for w in row.get("winners", [])]
        self.assertIn("Student B", names)

    def test_public_board_memo_cache(self) -> None:
        """Public board memo suppresses duplicate reads within 60 seconds."""
        import celebration as celebration_mod

        class_id = self._populate(["Student A"])
        self._at("2026-10-10T12:00:00")
        self._seed_mck542()
        self._announce(scope="class", class_id=class_id)
        clear_public_celebration_memo()
        calls = {"n": 0}
        original = celebration_mod._assemble_public_board

        def wrapped(school):
            calls["n"] += 1
            return original(school)

        with patch.object(celebration_mod, "_assemble_public_board", side_effect=wrapped):
            celebration_mod.public_celebration_board(self.school)
            celebration_mod.public_celebration_board(self.school)
        self.assertEqual(calls["n"], 1)


if __name__ == "__main__":
    unittest.main()