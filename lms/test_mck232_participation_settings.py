#!/usr/bin/env python3
"""MCK-232: class group participation switch, run stamps, and official totals."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

LMS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(LMS_DIR))
sys.path.insert(0, str(LMS_DIR.parent))
os.environ.pop("GOOGLE_CLIENT_ID", None)
os.environ.setdefault("ALLOW_DEV_VERIFICATION_CODE", "1")

from app import create_app  # noqa: E402
import lesson_slides_explore as explore  # noqa: E402
from local_dev_seed import LOCAL_DEV_SHAWN_EMAIL, seed_local_dev_school  # noqa: E402
from participation_class_settings import ensure_schema  # noqa: E402
from test_participation_mck198 import Base  # noqa: E402
from test_rank_challenge_mck171 import ChallengeHarness  # noqa: E402


class ParticipationSettingsSchemaTests(unittest.TestCase):
    def test_schema_idempotent(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        app = create_app(db_path=Path(tmp.name) / "x.sqlite", data_dir=Path(tmp.name))
        school = app.config["SCHOOL_DB"]
        with school._lock:
            ensure_schema(school.conn)
            ensure_schema(school.conn)
            school.conn.commit()
        school.close()


class ParticipationSettingsApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.env = mock.patch.dict(
            os.environ,
            {"LOCAL_DEV_LOGIN": "1", "FLASK_ENV": "development"},
            clear=False,
        )
        self.env.start()
        self.app = create_app(db_path=root / "lloves.sqlite", data_dir=root)
        self.school = self.app.config["SCHOOL_DB"]
        first = seed_local_dev_school(self.school)
        self.class_id = int(first["class_id"])
        self.client = self.app.test_client()
        self.client.get(
            f"/auth/google/callback?portal=staff&email={LOCAL_DEV_SHAWN_EMAIL}&name=Shawn",
            follow_redirects=False,
        )

    def tearDown(self) -> None:
        self.school.close()
        self.env.stop()
        self.tmp.cleanup()

    def test_default_group_counts_on_with_no_settings_row(self) -> None:
        self.assertTrue(self.school.class_participation_group_counts(self.class_id))

    def test_save_strict_boolean_and_owner(self) -> None:
        ok = self.client.post(
            f"/api/classes/{self.class_id}/lesson-slides/participation-group-counts",
            json={"group_counts": False},
        )
        self.assertEqual(ok.status_code, 200, ok.get_json())
        self.assertFalse(self.school.class_participation_group_counts(self.class_id))
        bad = self.client.post(
            f"/api/classes/{self.class_id}/lesson-slides/participation-group-counts",
            json={"group_counts": "yes"},
        )
        self.assertEqual(bad.status_code, 400)
        extra = self.client.post(
            f"/api/classes/{self.class_id}/lesson-slides/participation-group-counts",
            json={"group_counts": True, "manual": True},
        )
        self.assertEqual(extra.status_code, 400)


    def test_group_filter_follows_unstamped_runs_not_class_switch(self) -> None:
        teacher_id = int(self.school.get_user_by_email(LOCAL_DEV_SHAWN_EMAIL)["id"])
        live = self.school.start_live_class_session(self.class_id, teacher_id)
        run_key = str(live["run_key"])
        self.school.end_live_class_session(int(live["id"]))
        self.school.conn.execute(
            "DELETE FROM participation_run_settings WHERE class_id = ? AND run_key = ?",
            (self.class_id, run_key),
        )
        self.school.conn.commit()
        self.school.set_class_participation_group_counts(
            self.class_id, False, user_id=teacher_id
        )
        grid = self.school.participation_week_grid(self.class_id)
        self.assertFalse(grid["participation_group_counts"])
        self.assertTrue(grid["participation_group_filter_enabled"])

    def test_lesson_slides_page_has_switch(self) -> None:
        html = self.client.get(
            f"/staff/class/{self.class_id}?tab=lesson-slides"
        ).get_data(as_text=True)
        self.assertIn('id="ls-participation-group-counts"', html)
        self.assertIn("Show rules", html)


class UnstampedLegacyGoldenTests(Base):
    """Ended runs without stamps keep main-era chip math (group credit included)."""

    def _strip_run_stamp(self, run_key: str) -> None:
        self.school.conn.execute(
            "DELETE FROM participation_run_settings WHERE class_id = ? AND run_key = ?",
            (self.class_id, run_key),
        )
        self.school.conn.commit()

    def _session_id(self, run_key: str) -> int:
        row = self.school.conn.execute(
            "SELECT id FROM live_class_sessions WHERE class_id = ? AND run_key = ? ORDER BY id DESC LIMIT 1",
            (self.class_id, run_key),
        ).fetchone()
        return int(row["id"])

    def _seed_group_activity(self, run_key: str, student_id: int) -> None:
        """Group MC plus a ranking row stored as 2/1 (bonus within group cap)."""
        session_id = self._session_id(run_key)
        stamp = "2026-10-13T09:30:00"
        self.school.record_engagement_event(
            "item.offered",
            session_id=session_id,
            class_id=self.class_id,
            item_ref="group-mc",
            payload={"mode": "group"},
        )
        rows = (
            ("item:group-mc", 1.0, 1, "group_mc"),
            ("item:group-rank", 2.0, 1, "group_rank"),
        )
        for qkey, earned, possible, kind in rows:
            self.school.conn.execute(
                """
                INSERT INTO group_engagement (
                    class_id, run_key, question_key, student_id, earned, possible,
                    source, recorded_at
                ) VALUES (?, ?, ?, ?, ?, ?, 'live', ?)
                """,
                (self.class_id, run_key, qkey, student_id, earned, possible, stamp),
            )
            self.school.conn.execute(
                """
                INSERT INTO group_engagement_items (
                    class_id, run_key, question_key, live_module, live_slot,
                    item_json, prompt_kind, offered_at
                ) VALUES (?, ?, ?, 'M1', 'C1', '{}', ?, ?)
                """,
                (self.class_id, run_key, qkey, kind, stamp),
            )
        self.school.conn.commit()

    def test_unstamped_run_matches_chip_explore_and_weekly(self) -> None:
        from features import set_feature_override

        set_feature_override(
            self.school, int(self.teacher["id"]), "weekly_engagement_report", True
        )
        run_key = self.run_class(
            "M1",
            "C1",
            individual=1,
            group=1,
            answers={self.students[0]: 1},
            wipe=False,
            ended_iso="2026-10-13T10:00:00",
        )
        sid = self.students[0]
        self._seed_group_activity(run_key, sid)
        self._strip_run_stamp(run_key)
        self.school.set_class_participation_group_counts(
            self.class_id, False, user_id=int(self.teacher["id"])
        )
        self.assertIsNone(self.school.run_participation_include_group(self.class_id, run_key))

        chip = explore.run_chip_participation_totals(self.school, self.class_id, run_key, sid)
        self.assertIsNotNone(chip)
        earned, offered = chip
        self.assertGreaterEqual(float(earned), 2.0)
        self.assertGreaterEqual(int(offered), 2)

        official = explore.official_run_participation(self.school, self.class_id, run_key, sid)
        self.assertEqual(official, chip)

        payload = explore.explore_payload(self.school, self.class_id, run_key)
        student = next(s for s in payload["students"] if s["student_id"] == sid)
        self.assertEqual(float(student["participation"]["n"]), float(earned))
        self.assertEqual(int(student["participation"]["of"]), int(offered))

        from engagement_report_data import weekly_report_for_student

        with self.app.app_context():
            report = weekly_report_for_student(
                self.school,
                self.class_id,
                sid,
                week="2026-10-13",
                enforce_plan=False,
            )
        self.assertIsNotNone(report)
        per_run = report["detail"]["per_run"]
        self.assertTrue(per_run)
        run_row = per_run[0]
        official_block = run_row["individual"]["official"]
        self.assertEqual(float(official_block["answered"]), float(earned))
        self.assertEqual(int(official_block["offered"]), int(offered))


    def test_unstamped_wiped_session_counts_individual_only(self) -> None:
        """Legacy run with no live session row: report path stays individual-only."""
        import json

        run_key = "run-wiped-legacy"
        sid = self.students[0]
        at = "2026-10-13T10:00:00"
        c = self.school.conn
        c.execute(
            "INSERT INTO participation_runs (class_id, run_key, is_real, auto_is_real, discarded) "
            "VALUES (?, ?, 1, 1, 0)",
            (self.class_id, run_key),
        )
        for qkey in ("item:o1", "item:o2"):
            c.execute(
                """
                INSERT INTO participation_items (
                    class_id, run_key, live_module, live_slot, question_key,
                    item_json, prompt_kind, offered_at
                ) VALUES (?, ?, 'M1', 'C1', ?, ?, 'mc', ?)
                """,
                (self.class_id, run_key, qkey, json.dumps({"key": "B"}), at),
            )
            c.execute(
                """
                INSERT INTO participation_answers (
                    class_id, run_key, live_module, question_key, student_id,
                    source, answer_json, answered_at
                ) VALUES (?, ?, 'M1', ?, ?, 'live', '{}', ?)
                """,
                (self.class_id, run_key, qkey, sid, at),
            )
        c.execute(
            """
            INSERT INTO group_engagement (
                class_id, run_key, question_key, student_id, earned, possible,
                source, recorded_at
            ) VALUES (?, ?, 'item:group-mc', ?, 1, 1, 'live', ?)
            """,
            (self.class_id, run_key, sid, at),
        )
        c.execute(
            """
            INSERT INTO group_engagement_items (
                class_id, run_key, question_key, live_module, live_slot,
                item_json, prompt_kind, offered_at
            ) VALUES (?, ?, 'item:group-mc', 'M1', 'C1', '{}', 'group_mc', ?)
            """,
            (self.class_id, run_key, at),
        )
        c.commit()
        self.school.set_class_participation_group_counts(
            self.class_id, False, user_id=int(self.teacher["id"])
        )
        self.assertIsNone(self.school.run_participation_include_group(self.class_id, run_key))
        self.assertIsNone(explore.run_chip_participation_totals(self.school, self.class_id, run_key, sid))

        official = explore.official_run_participation(self.school, self.class_id, run_key, sid)
        self.assertEqual(official, (2.0, 2))
        report = explore.run_report_participation_totals(
            self.school, self.class_id, run_key, sid, include_group=False
        )
        self.assertEqual(official, report)

    def test_schema_boot_does_not_change_unstamped_totals(self) -> None:
        run_key = self.run_class(
            "M2",
            "C1",
            individual=1,
            group=1,
            answers={self.students[0]: 1},
            wipe=False,
            ended_iso="2026-10-14T10:00:00",
        )
        self._seed_group_activity(run_key, self.students[0])
        self._strip_run_stamp(run_key)
        sid = self.students[0]
        before = explore.official_run_participation(
            self.school, self.class_id, run_key, sid
        )
        self.school._ensure_participation_class_settings_schema()
        after = explore.official_run_participation(
            self.school, self.class_id, run_key, sid
        )
        self.assertEqual(before, after)


class RunStampTests(ChallengeHarness):
    def _teacher_id(self) -> int:
        row = self.school.get_user_by_email("teacher@gmail.com")
        return int(row["id"])

    def _session_run_key(self) -> str:
        with self.school._lock:
            row = self.school.conn.execute(
                "SELECT run_key FROM live_class_sessions WHERE id = ?",
                (self.session_id,),
            ).fetchone()
        return str(row["run_key"] or "").strip()

    def test_start_stamp_persists_after_setting_toggle(self) -> None:
        key = self._session_run_key()
        self.assertTrue(key)
        stamp = self.school.participation_run_settings_json(self.class_id, key)
        self.assertIsNotNone(stamp)
        self.assertTrue(self.school.run_participation_include_group(self.class_id, key))
        self.school.set_class_participation_group_counts(
            self.class_id, False, user_id=self._teacher_id()
        )
        self.assertTrue(self.school.run_participation_include_group(self.class_id, key))

    def test_stamp_differs_when_classes_start_around_save(self) -> None:
        tid = self._teacher_id()
        self.school.close_live_class_for_celebration(self.class_id)
        self.school.set_class_participation_group_counts(self.class_id, True, user_id=tid)
        live_on = self.school.start_live_class_session(
            self.class_id, tid, live_module="M2", live_slot="C1"
        )
        self.school.end_live_class_session(int(live_on["id"]))
        key_on = str(live_on["run_key"])
        self.school.set_class_participation_group_counts(self.class_id, False, user_id=tid)
        live_off = self.school.start_live_class_session(
            self.class_id, tid, live_module="M3", live_slot="C1"
        )
        self.school.end_live_class_session(int(live_off["id"]))
        key_off = str(live_off["run_key"])
        self.assertTrue(self.school.run_participation_include_group(self.class_id, key_on))
        self.assertFalse(self.school.run_participation_include_group(self.class_id, key_off))


class ClassDeleteSettingsTests(unittest.TestCase):
    def test_class_delete_removes_settings_rows(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        root = Path(tmp.name)
        app = create_app(db_path=root / "x.sqlite", data_dir=root, testing=True)
        school = app.config["SCHOOL_DB"]
        school.activate_from_semester_json()
        teacher = school.register_staff("t@example.com")
        offering = school.assign_course(teacher_user_id=int(teacher["id"]), ontario_code="MCR3U")
        school.set_offering_schedule(
            int(offering["id"]),
            live_days="M/W/F",
            live_time="9:15am",
            live_end_time="10:30am",
        )
        cid = int(
            school.game.create_class(
                year="2026/27",
                semester="Semester 1",
                course_code="MCR3U",
                days_preset="M/W/F",
                time_label="2:00pm",
                codenames=["Ava", "Ben"],
                offering_id=int(offering["id"]),
                teacher_user_id=int(teacher["id"]),
            )["id"]
        )
        school.set_class_participation_group_counts(cid, False, user_id=int(teacher["id"]))
        live = school.start_live_class_session(cid, int(teacher["id"]))
        school.end_live_class_session(int(live["id"]))
        present = set(school._sqlite_table_names())
        with school._lock:
            school._delete_class_owned_rows([cid], present)
            school.conn.commit()
        with school._lock:
            n = school.conn.execute(
                "SELECT COUNT(*) AS n FROM class_participation_settings WHERE class_id = ?",
                (cid,),
            ).fetchone()["n"]
            m = school.conn.execute(
                "SELECT COUNT(*) AS n FROM participation_run_settings WHERE class_id = ?",
                (cid,),
            ).fetchone()["n"]
        self.assertEqual(int(n), 0)
        self.assertEqual(int(m), 0)
        school.close()
        tmp.cleanup()


if __name__ == "__main__":
    unittest.main()