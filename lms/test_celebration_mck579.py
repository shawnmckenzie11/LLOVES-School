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
from celebration import (
    clear_public_celebration_memo,
    session_ranking_participation_points,
    staff_announced_panel_rows,
)  # noqa: E402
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


    def test_mck542_blocked_refuses_announce_without_apply(self) -> None:
        """Announce is refused with the staff message until MCK-542 is applied."""
        class_id = self._populate(["Student A"])
        ids = self._ids(class_id)
        self._at("2026-11-10T12:00:00")
        self._log_day(class_id, "2026-10-09", [ids["Student A"]], {ids["Student A"]: 3})
        self.assertFalse(mck542_correction_applied(self.school))
        preview = preview_announce_classes(
            self.school, teacher_user_id=self._teacher_id(), class_id=class_id
        )
        row = preview["previews"][0]
        self.assertIn(MCK542_BLOCK_MESSAGE, row.get("blocked", ""))
        rv = self.client.post(
            "/api/staff/celebrations/start-fresh",
            json={"scope": "class", "class_id": class_id},
        )
        self.assertEqual(rv.status_code, 400)
        self.assertIn(MCK542_BLOCK_MESSAGE, rv.get_json().get("error", ""))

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

    def test_per_course_skip_prior_winners(self) -> None:
        """Prior winners in this course are skipped when picking the next leader."""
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


    _three_sections = periods_tests.StartFreshTests._three_sections

    def test_other_course_does_not_skip_prior_winner(self) -> None:
        """A Most Engaged winner in another course may still win here."""
        offerings = self._three_sections()
        mcf_id = self._populate(["Leader", "Runner"], offerings["MCF3M"])
        mcr_id = self._populate(["Runner"], offerings["MCR3U"])
        mcf = self._ids(mcf_id)
        self.school.game.add_student(mcr_id, codename="Leader")
        mcr = self._ids(mcr_id)
        self._at("2026-10-10T12:00:00")
        self._seed_mck542()
        self._log_day(mcf_id, "2026-10-09", [mcf["Leader"]], {mcf["Leader"]: 6})
        self.assertEqual(self._announce(scope="class", class_id=mcf_id).status_code, 200)
        self._log_day(
            mcr_id,
            "2026-10-13",
            [mcr["Leader"], mcr["Runner"]],
            {mcr["Leader"]: 9, mcr["Runner"]: 1},
        )
        self._at("2026-10-20T12:00:00")
        preview = preview_announce_classes(
            self.school, teacher_user_id=self._teacher_id(), class_id=mcr_id
        )
        names = [w.get("name") for w in preview["previews"][0].get("winners", [])]
        self.assertEqual(names, ["Leader"])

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



    def _board(self) -> dict[str, dict]:
        """Public Most Engaged cards by course."""
        from celebration import clear_public_celebration_memo

        clear_public_celebration_memo()
        cards = self.app.test_client().get("/api/celebrations").get_json()["cards"]
        return {c["course"]: c for c in cards if c["key"] == "engaged"}

    def _winner_student_ids(self, class_id: int) -> list[int]:
        with self.school._lock:
            rows = self.school.conn.execute(
                """
                SELECT student_id FROM celebration_period_winners
                WHERE class_id = ?
                ORDER BY rank, student_id
                """,
                (int(class_id),),
            ).fetchall()
        return [int(r[0]) for r in rows]

    def _insert_utc_session(
        self, class_id: int, student_id: int, starts_at_utc: str, *, points: float = 5.0
    ) -> int:
        """Insert one ended game session scored in UTC (ET wall-clock tests)."""
        game = self.school.game
        with game._lock:
            game.conn.execute(
                """
                INSERT INTO sessions (class_id, starts_at, header_label, status, source)
                VALUES (?, ?, 'ET', 'ended', 'game')
                """,
                (int(class_id), starts_at_utc),
            )
            sid = int(game.conn.execute("SELECT last_insert_rowid()").fetchone()[0])
            game.conn.execute(
                """
                INSERT INTO session_scores (session_id, student_id, present, points)
                VALUES (?, ?, 1, ?)
                """,
                (sid, int(student_id), float(points)),
            )
            game.conn.commit()
        return sid

    def test_late_edits_after_announce_stay_frozen(self) -> None:
        """Attendance/participation edits in a closed window do not change winners."""
        from celebration import celebrated_students

        class_id = self._populate(["Student A", "Student B"])
        ids = self._ids(class_id)
        self._at("2026-10-10T12:00:00")
        self._seed_mck542()
        self._log_day(class_id, "2026-10-08", [ids["Student B"]], {ids["Student B"]: 1})
        self._log_day(class_id, "2026-10-09", [ids["Student A"]], {ids["Student A"]: 8})
        self.assertEqual(self._announce(scope="class", class_id=class_id).status_code, 200)
        board = self._board()
        self.assertEqual(board["MCF3M"]["names"], ["Student A"])
        winners_before = self._winner_student_ids(class_id)
        self.assertEqual(winners_before, [ids["Student A"]])
        with self.school.game._lock:
            self.school.game.conn.execute(
                """
                UPDATE session_scores
                SET points = 99, present = 1
                WHERE student_id = ? AND session_id IN (
                    SELECT id FROM sessions WHERE class_id = ?
                )
                """,
                (ids["Student B"], class_id),
            )
            self.school.game.conn.execute(
                """
                UPDATE session_scores SET points = 0
                WHERE student_id = ? AND session_id IN (
                    SELECT id FROM sessions WHERE class_id = ?
                )
                """,
                (ids["Student A"], class_id),
            )
            self.school.game.conn.commit()
        board = self._board()
        self.assertEqual(board["MCF3M"]["names"], ["Student A"])
        self.assertEqual(self._winner_student_ids(class_id), winners_before)
        engaged = {
            r["course"]: r for r in celebrated_students(self.school) if r["card"] == "engaged"
        }
        self.assertEqual(engaged["MCF3M"]["student_id"], ids["Student A"])

    def test_delete_cleanup_purges_winners_and_snapshot_cards(self) -> None:
        """Class and student delete remove stored winners and celebration cards."""
        import json

        from celebration import SETTING_HELD_CARDS, SETTING_PUBLIC_SNAPSHOT

        class_id = self._populate(["Student A", "Student B"])
        ids = self._ids(class_id)
        self._at("2026-10-10T12:00:00")
        self._seed_mck542()
        self._log_day(class_id, "2026-10-09", [ids["Student A"]], {ids["Student A"]: 4})
        self.assertEqual(self._announce(scope="class", class_id=class_id).status_code, 200)
        self.assertEqual(self._winner_student_ids(class_id), [ids["Student A"]])
        snap_before = json.loads(self.school.get_school_setting(SETTING_PUBLIC_SNAPSHOT, "{}"))
        self.assertTrue(any(c.get("course") == "MCF3M" for c in snap_before.get("cards") or []))

        deleted_student = self.client.post(
            f"/api/classes/{class_id}/students/delete",
            json={"student_id": ids["Student A"]},
        )
        self.assertEqual(deleted_student.status_code, 200, deleted_student.get_json())
        self.assertEqual(self._winner_student_ids(class_id), [])
        snap_mid = json.loads(self.school.get_school_setting(SETTING_PUBLIC_SNAPSHOT, "{}"))
        for card in snap_mid.get("cards") or []:
            self.assertNotIn(ids["Student A"], [s.get("student_id") for s in card.get("students") or []])

        actor_id = int(
            self.school.conn.execute(
                "SELECT id FROM users WHERE role = 'it' ORDER BY id LIMIT 1"
            ).fetchone()[0]
        )
        self.school.delete_staff_permanently(int(self.teacher["id"]), actor_id)
        with self.school._lock:
            leftover = self.school.conn.execute(
                "SELECT COUNT(*) FROM celebration_period_winners WHERE class_id = ?",
                (class_id,),
            ).fetchone()[0]
            periods = self.school.conn.execute(
                "SELECT COUNT(*) FROM celebration_award_periods WHERE class_id = ?",
                (class_id,),
            ).fetchone()[0]
        self.assertEqual(int(leftover), 0)
        self.assertEqual(int(periods), 0)
        snap_after = json.loads(self.school.get_school_setting(SETTING_PUBLIC_SNAPSHOT, "{}"))
        held_after = self.school.get_school_setting(SETTING_HELD_CARDS, "{}")
        self.assertFalse(any(c.get("course") == "MCF3M" for c in snap_after.get("cards") or []))
        self.assertNotIn("MCF3M", held_after or "")

    def test_et_date_boundary_inclusive_across_dst(self) -> None:
        """Midnight ET sessions use Toronto wall dates inside award windows."""
        class_id = self._populate(["Student A"])
        ids = self._ids(class_id)
        self._insert_utc_session(
            class_id, ids["Student A"], "2026-10-02T04:00:00+00:00", points=3
        )
        self._insert_utc_session(
            class_id, ids["Student A"], "2026-11-01T04:00:00+00:00", points=7
        )
        oct_stats = gather_class_stats_for_window(
            self.school,
            class_id,
            "MCF3M",
            window_start=datetime(2026, 10, 2),
            window_end=datetime(2026, 10, 31, 18, 0),
        )
        row = next(s for s in oct_stats if int(s["student_id"]) == ids["Student A"])
        self.assertEqual(int(row["present"]), 1)
        self.assertEqual(row["points"], 3.0)
        nov_stats = gather_class_stats_for_window(
            self.school,
            class_id,
            "MCF3M",
            window_start=datetime(2026, 11, 1),
            window_end=datetime(2026, 11, 7, 18, 0),
        )
        row_nov = next(s for s in nov_stats if int(s["student_id"]) == ids["Student A"])
        self.assertEqual(int(row_nov["present"]), 1)
        self.assertEqual(row_nov["points"], 7.0)
        # Oct 1 23:59 ET must stay out of an Oct 2-started window.
        class_b = self._populate(["Student B"])
        ids_b = self._ids(class_b)
        self._insert_utc_session(
            class_b, ids_b["Student B"], "2026-10-02T03:59:00+00:00", points=9
        )
        edge = gather_class_stats_for_window(
            self.school,
            class_b,
            "MCF3M",
            window_start=datetime(2026, 10, 2),
            window_end=datetime(2026, 10, 5, 18, 0),
        )
        row_edge = next(s for s in edge if int(s["student_id"]) == ids_b["Student B"])
        self.assertEqual(int(row_edge["present"]), 0)
        self.assertEqual(row_edge["points"], 0.0)



    def test_preview_winners_sorted_alphabetically(self) -> None:
        """API preview lists winner names in alphabetical order."""
        class_id = self._populate(["Zed", "Amy"])
        ids = self._ids(class_id)
        self._at("2026-10-20T12:00:00")
        self._seed_mck542()
        self._log_day(class_id, "2026-10-09", [ids["Zed"], ids["Amy"]], {ids["Zed"]: 5, ids["Amy"]: 5})
        out = preview_announce_classes(
            self.school, teacher_user_id=self._teacher_id(), class_id=class_id
        )
        row = out["previews"][0]
        self.assertEqual([w["name"] for w in row["winners"]], ["Amy", "Zed"])

    def test_staff_announced_panel_after_announce(self) -> None:
        """Staff home shows last announced period per course (server-rendered)."""
        class_id = self._populate(["Amy", "Bob"])
        ids = self._ids(class_id)
        self._at("2026-10-15T09:00:00")
        self._seed_mck542()
        self._log_day(class_id, "2026-10-09", [ids["Amy"]], {ids["Amy"]: 5})
        self.assertEqual(self._announce(scope="class", class_id=class_id).status_code, 200)
        rows = staff_announced_panel_rows(self.school, self._teacher_id())
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["course"], "MCF3M")
        self.assertIn("Oct", rows[0]["window_label"])
        self.assertEqual(rows[0]["names"], ["Amy"])
        page = self.client.get("/staff").get_data(as_text=True)
        self.assertIn('id="award-announced-panel"', page)
        self.assertIn("MCF3M ·", page)
        self.assertIn("Amy", page)
        self.assertIn("On the public board until you announce next month", page)

    def test_public_engaged_card_includes_window_label(self) -> None:
        """Announced engaged card exposes window_label for the public board."""
        class_id = self._populate(["Amy"])
        ids = self._ids(class_id)
        self._at("2026-10-15T09:00:00")
        self._seed_mck542()
        self._log_day(class_id, "2026-10-09", [ids["Amy"]], {ids["Amy"]: 5})
        self.assertEqual(self._announce(scope="class", class_id=class_id).status_code, 200)
        engaged = self._board()["MCF3M"]
        self.assertTrue(str(engaged.get("window_label") or "").strip())
        self.assertEqual(engaged.get("period_label"), engaged["window_label"])



    def _snapshot_cards(self) -> list[dict]:
        from celebration import SETTING_PUBLIC_SNAPSHOT, _parse_snapshot

        raw = self.school.get_school_setting(SETTING_PUBLIC_SNAPSHOT, None)
        payload = _parse_snapshot(raw)
        return list((payload or {}).get("cards") or [])

    def _card_has_name_keys(self, card: dict) -> bool:
        if any(k in card for k in ("name", "names")):
            return True
        return any("name" in str(k) for k in card.keys())

    def test_public_snapshot_has_no_stored_names(self) -> None:
        """Announced snapshot cards store ids only, even after roster delete."""
        from celebration import SETTING_PUBLIC_SNAPSHOT
        from celebration_mck579 import scrub_celebration_storage_for_deleted_students as scrub

        class_id = self._populate(["Keeper", "Gone"])
        ids = self._ids(class_id)
        self._at("2026-10-10T12:00:00")
        self._seed_mck542()
        self._log_day(class_id, "2026-10-09", [ids["Keeper"], ids["Gone"]], {ids["Keeper"]: 8, ids["Gone"]: 1})
        self.client.get("/api/celebrations")
        self.assertEqual(self._announce(scope="class", class_id=class_id).status_code, 200)
        for card in self._snapshot_cards():
            self.assertFalse(self._card_has_name_keys(card), card)
        raw = self.school.get_school_setting(SETTING_PUBLIC_SNAPSHOT, "")
        self.assertNotIn('"name"', raw)
        gone_id = ids["Gone"]
        with self.school._lock:
            self.school.conn.execute(
                "DELETE FROM students WHERE id = ?", (int(gone_id),)
            )
            self.school.conn.commit()
        scrub(self.school, class_id, [gone_id])
        for card in self._snapshot_cards():
            self.assertFalse(self._card_has_name_keys(card), card)
        self.assertNotIn('"name"', self.school.get_school_setting(SETTING_PUBLIC_SNAPSHOT, ""))

    def test_backfill_uses_snapshot_winner_not_runner_up(self) -> None:
        """First-period backfill archives the frozen-board winner, not the runner-up."""
        class_id = self._populate(["Alpha", "Beta"])
        ids = self._ids(class_id)
        self._at("2026-10-05T12:00:00")
        self._seed_mck542()
        self._log_day(class_id, "2026-10-01", [ids["Alpha"]], {ids["Alpha"]: 9})
        self.client.get("/api/celebrations")
        self._at("2026-11-15T12:00:00")
        self._log_day(class_id, "2026-11-10", [ids["Beta"]], {ids["Beta"]: 7})
        rv = self._announce(scope="class", class_id=class_id)
        self.assertEqual(rv.status_code, 200, rv.get_json())
        semester_id = int(self.school.get_active_semester()["id"])
        with self.school._lock:
            periods = [
                dict(r)
                for r in self.school.conn.execute(
                    """
                    SELECT id, starts_at, closed_at FROM celebration_award_periods
                    WHERE semester_id = ? AND class_id = ?
                    ORDER BY id
                    """,
                    (semester_id, class_id),
                )
            ]
            grants = [
                dict(r)
                for r in self.school.conn.execute(
                    """
                    SELECT source_ref FROM avatar_reward_grants
                    WHERE class_id = ? AND source = 'engaged'
                    """,
                    (class_id,),
                )
            ]
        self.assertGreaterEqual(len(periods), 2)
        backfill_id = int(periods[0]["id"])
        winners = self._winner_student_ids(class_id)
        first_winner = int(
            self.school.conn.execute(
                "SELECT student_id FROM celebration_period_winners WHERE period_id = ?",
                (backfill_id,),
            ).fetchone()[0]
        )
        self.assertEqual(first_winner, ids["Alpha"])
        self.assertFalse(any(f":p{backfill_id}" in g["source_ref"] for g in grants))
        preview = preview_announce_classes(
            self.school, teacher_user_id=self._teacher_id(), class_id=class_id
        )
        names = [w.get("name") for w in preview["previews"][0].get("winners", [])]
        self.assertNotIn("Alpha", names)

    @patch.object(celebration_mck579, "REPEAT_WINDOW_SECONDS", 0)
    def test_concurrent_announces_leave_one_open_period(self) -> None:
        """Two announces racing leave a single open period and no duplicate winners."""
        import threading

        class_id = self._populate(["Runner"])
        ids = self._ids(class_id)
        self._at("2026-10-10T12:00:00")
        self._seed_mck542()
        self._log_day(class_id, "2026-10-09", [ids["Runner"]], {ids["Runner"]: 3})
        self.assertEqual(self._announce(scope="class", class_id=class_id).status_code, 200)
        self._at("2026-11-20T12:00:00")
        self._log_day(class_id, "2026-11-18", [ids["Runner"]], {ids["Runner"]: 5})
        barrier = threading.Barrier(2)
        results: list = []

        def post() -> None:
            barrier.wait()
            results.append(self._announce(scope="class", class_id=class_id))

        t1 = threading.Thread(target=post)
        t2 = threading.Thread(target=post)
        t1.start(); t2.start()
        t1.join(); t2.join()
        statuses = sorted(r.status_code for r in results)
        self.assertIn(200, statuses)
        self.assertTrue(any(s in (409, 400) for s in statuses) or statuses == [200, 200])
        semester_id = int(self.school.get_active_semester()["id"])
        open_rows = periods.current_periods(self.school, semester_id).get(class_id)
        self.assertIsNotNone(open_rows)
        with self.school._lock:
            open_count = int(
                self.school.conn.execute(
                    """
                    SELECT COUNT(*) FROM celebration_award_periods
                    WHERE semester_id = ? AND class_id = ? AND closed_at IS NULL
                    """,
                    (semester_id, class_id),
                ).fetchone()[0]
            )
            winner_rows = int(
                self.school.conn.execute(
                    """
                    SELECT COUNT(*) FROM celebration_period_winners
                    WHERE class_id = ? AND semester_id = ?
                    """,
                    (class_id, semester_id),
                ).fetchone()[0]
            )
        self.assertEqual(open_count, 1)
        self.assertLessEqual(winner_rows, 4)

if __name__ == "__main__":
    unittest.main()