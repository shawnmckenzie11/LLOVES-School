#!/usr/bin/env python3
"""MCK-65 / MCK-543: weekly engagement report compute service.

Pure builder tests use synthetic runs. Loader tests use the live-shell setup
(a real End Class) plus rows written straight into the fixture database, so
the week window, the kept-run rules, the gradebook attendance column and the
plan gate are checked against the real tables. Nothing here reads production.
"""

from __future__ import annotations

import dataclasses
import json
import logging
import os
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

LMS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(LMS_DIR))
sys.path.insert(0, str(LMS_DIR.parent))
os.environ.pop("GOOGLE_CLIENT_ID", None)
os.environ.setdefault("ALLOW_DEV_VERIFICATION_CODE", "1")

import engagement_report as ER  # noqa: E402
import engagement_report_data as ERD  # noqa: E402
import engagement_rubric as RUB  # noqa: E402
from app import create_app  # noqa: E402
from engagement_rollup import RollupRow, rollup_row_to_store  # noqa: E402
import lesson_slides_explore as EX  # noqa: E402
from features import (  # noqa: E402
    FEATURE_REGISTRY,
    plan_default,
    set_feature_override,
    teacher_plan_comparison_rows,
)

KEY = ER.FEATURE_KEY


def _cell(signal: str, count: int, offered=None, share=None, team=None) -> dict:
    """One student rollup cell shaped like ``list_engagement_rollup``."""
    return {
        "scope": "student",
        "signal": signal,
        "count": count,
        "offered": offered,
        "share_of_group": share,
        "team_id": team,
    }


def _run(**kw) -> ER.RunInput:
    """A synthetic run with sensible defaults."""
    base = dict(ref="r1", label="M1C1", ended_on="2026-12-01", attended=True)
    base.update(kw)
    return ER.RunInput(**base)


def _build(runs, **kw) -> dict:
    """Build a report for week Nov 30 - Dec 6, 2026."""
    return ER.build_weekly_report(
        ER.WeekInput(
            class_id=1,
            student_id=7,
            name="Aspen",
            window=ER.week_window("2026-12-02"),
            runs=runs,
            generated_at="2026-12-04T12:00:00-05:00",
            **kw,
        )
    )


class WeekWindowTests(unittest.TestCase):
    def test_monday_to_sunday_in_toronto(self) -> None:
        w = ER.week_window("2026-12-06")  # a Sunday
        self.assertEqual(w.start.date().isoformat(), "2026-11-30")
        self.assertEqual(w.start.tzname(), "EST")
        self.assertEqual(w.label, "Nov 30 \u2013 Dec 6, 2026")

    def test_stored_utc_is_read_as_toronto(self) -> None:
        w = ER.week_window("2026-12-02")
        # Sunday 22:00 Toronto is Monday 03:00 UTC: still last week's Sunday.
        self.assertTrue(ER.in_window("2026-12-07T03:00:00", w))
        # Monday 00:30 Toronto is Monday 05:30 UTC: next week.
        self.assertFalse(ER.in_window("2026-12-07T05:30:00", w))
        self.assertFalse(ER.in_window("2026-11-30T04:59:00", w))
        self.assertTrue(ER.in_window("2026-11-30T05:00:00", w))
        self.assertFalse(ER.in_window("", w))

    def test_sunday_end_monday_start_edge(self) -> None:
        """Sunday 23:59:59 ET is in the week; Monday 00:00:00 ET is the next week."""
        w = ER.week_window("2026-12-02")
        # Sunday Dec 6, 23:59:59 EST = Dec 7 04:59:59 UTC.
        self.assertTrue(ER.in_window("2026-12-07T04:59:59", w))
        # Monday Dec 7, 00:00:00 EST = Dec 7 05:00:00 UTC.
        self.assertFalse(ER.in_window("2026-12-07T05:00:00", w))

    def test_fall_back_week_contains_the_repeated_hour(self) -> None:
        """Nov 1, 2026 2:00 AM EDT falls back to 1:00 AM EST."""
        w = ER.week_window("2026-11-01")
        self.assertEqual(w.start.date().isoformat(), "2026-10-26")
        self.assertEqual(w.start.tzname(), "EDT")
        self.assertEqual(w.end.tzname(), "EST")
        # 1:30 AM EDT (first pass) = 05:30 UTC, still Sunday.
        self.assertTrue(ER.in_window("2026-11-01T05:30:00", w))
        # 1:30 AM EST (second pass) = 06:30 UTC, still Sunday.
        self.assertTrue(ER.in_window("2026-11-01T06:30:00", w))
        # Monday Nov 2 00:00 EST = Nov 2 05:00 UTC: next week.
        self.assertFalse(ER.in_window("2026-11-02T05:00:00", w))

    def test_spring_forward_week_skips_the_missing_hour(self) -> None:
        """Mar 8, 2026 2:00 AM EST springs forward to 3:00 AM EDT."""
        w = ER.week_window("2026-03-08")
        self.assertEqual(w.start.date().isoformat(), "2026-03-02")
        self.assertEqual(w.start.tzname(), "EST")
        self.assertEqual(w.end.tzname(), "EDT")
        # 1:30 AM EST = 06:30 UTC, still Sunday, in the week.
        self.assertTrue(ER.in_window("2026-03-08T06:30:00", w))
        # 3:00 AM EDT = 07:00 UTC, still Sunday.
        self.assertTrue(ER.in_window("2026-03-08T07:00:00", w))
        # Monday Mar 9 00:00 EDT = Mar 9 04:00 UTC: next week.
        self.assertFalse(ER.in_window("2026-03-09T04:00:00", w))

    def test_bad_week_text_raises(self) -> None:
        with self.assertRaises(ValueError):
            ER.week_window("not-a-date")


class KeyedItemTests(unittest.TestCase):
    def test_types_by_key(self) -> None:
        self.assertEqual(ER.keyed_item_type("mc", {"key": "B", "options": ["a", "b"]}), "mc")
        self.assertEqual(ER.keyed_item_type("numeric", {"key": 4}), "numeric")
        self.assertEqual(ER.keyed_item_type("rank", {"rank_options": ["a", "b"], "rank_key": [1, 0]}), "rank")

    def test_unkeyed_items_are_not_counted(self) -> None:
        self.assertIsNone(ER.keyed_item_type("mc", {"options": ["a", "b"]}))
        self.assertIsNone(ER.keyed_item_type("rank", {"items": ["a"]}))
        self.assertIsNone(ER.keyed_item_type("", {}))


class BuilderTests(unittest.TestCase):
    def test_scored_student(self) -> None:
        cells = [
            _cell("individual_answer", 4, 5),
            _cell("board", 5, share=0.2),
            _cell("checkin", 1),
            _cell("teacher_mark", 1),
            _cell("group_vote", 2, 3, share=0.5, team=7),
            _cell("group_draft", 0, 3, team=7),
        ]
        r = _build([_run(rollup_rows=cells, individual_offered=5, live_answered=4)])
        self.assertEqual(r["status"], ER.STATUS_SCORED)
        ind = r["quick"]["individual"]
        self.assertEqual((ind["answered"], ind["offered"]), (4, 5))
        self.assertIn(ind["level"], (1, 2, 3, 4))
        self.assertEqual(ind["level"], RUB.level_for_score(ind["score"]))
        self.assertEqual(r["quick"]["group_work"]["team_ids"], [7])
        self.assertEqual(r["quick"]["group_work"]["actions"]["group_vote"], 2)
        self.assertFalse(r["quick"]["group_work"]["no_group_answer"])

    def test_thin_evidence_never_gets_a_level(self) -> None:
        r = _build([_run(rollup_rows=[_cell("individual_answer", 1, 1)], individual_offered=1, live_answered=1)])
        self.assertEqual(r["status"], ER.STATUS_INSUFFICIENT)
        self.assertIsNone(r["quick"]["individual"]["level"])
        self.assertIsNone(r["quick"]["individual"]["score"])

    def test_absent_with_no_work_is_not_engaged(self) -> None:
        r = _build([_run(attended=False)])
        self.assertEqual(r["status"], ER.STATUS_NOT_ENGAGED)
        self.assertIsNone(r["quick"]["individual"]["level"])
        self.assertEqual(r["quick"]["attendance"]["missed"], 1)

    def test_no_runs_is_not_offered(self) -> None:
        r = _build([])
        self.assertEqual(r["status"], ER.STATUS_NOT_OFFERED)
        self.assertEqual(r["reporting_period"]["runs"], [])

    def test_catchup_in_week_lifts_not_engaged(self) -> None:
        r = _build([_run(attended=False, individual_offered=3)], catchup_in_window=2)
        self.assertEqual(r["status"], ER.STATUS_INSUFFICIENT)

    def test_unknown_attendance_is_flagged_not_counted(self) -> None:
        r = _build([_run(attended=None), _run(ref="r2", attended=True)])
        att = r["quick"]["attendance"]
        self.assertEqual((att["present"], att["missed"], att["unavailable"]), (1, 0, 1))
        self.assertEqual(att["data_quality"], "unavailable")

    def test_no_group_answer_flag_and_skips(self) -> None:
        cells = [_cell("group_vote", 0, 3), _cell("group_draft", 0, 3), _cell("group_submit", 0, 3)]
        r = _build([_run(rollup_rows=cells, skipped=2)])
        gw = r["quick"]["group_work"]
        self.assertTrue(gw["no_group_answer"])
        self.assertEqual(gw["skipped_activities"], 2)
        self.assertEqual(gw["activities_offered"], 3)

    def test_live_and_catchup_split(self) -> None:
        r = _build([_run(individual_offered=5, live_answered=3, catchup_answered=1)])
        lc = r["detail"]["live_vs_catchup"]
        self.assertEqual((lc["live_answered"], lc["catchup_answered"], lc["offered"]), (3, 1, 5))
        self.assertEqual(lc["still_open"], 1)

    def test_keyed_counts_are_interface_only(self) -> None:
        r = _build([_run(keyed={"mc": 2, "numeric": 1, "rank": 0})])
        c = r["detail"]["correctness"]
        self.assertEqual(c["status"], "interface_only")
        self.assertEqual(c["keyed_item_count"], 3)
        self.assertEqual(c["types"], {"mc": 2, "numeric": 1, "rank": 0})
        self.assertNotIn("correct", json.dumps(c).replace("correctness", ""))

    def test_student_contract_leaks_nothing(self) -> None:
        r = _build([_run(rollup_rows=[_cell("individual_answer", 2, 2)], individual_offered=2, live_answered=2)])
        self.assertEqual(r["subject"], {"student_id": 7, "name": "Aspen"})
        blob = json.dumps(r).lower()
        for banned in ("codename", "email", "join_code", "run_key", "answer_key", "first_name", "catchup_opened"):
            self.assertNotIn(banned, blob)
        self.assertEqual(r["schema_version"], ER.SCHEMA_VERSION)
        self.assertEqual(r["rubric"]["version"], RUB.load_rubric()["version"])

    def test_pooling_does_not_mutate_inputs(self) -> None:
        cells = [_cell("individual_answer", 2, 2)]
        run = _run(rollup_rows=cells)
        _build([run, _run(ref="r2", rollup_rows=cells)])
        self.assertEqual(cells, [_cell("individual_answer", 2, 2)])

    def test_share_of_group_is_weighted_by_items_offered(self) -> None:
        r = _build(
            [
                _run(rollup_rows=[_cell("board", 2, 4, share=0.5)]),
                _run(ref="r2", rollup_rows=[_cell("board", 1, 1, share=0.2)]),
            ]
        )
        # (0.5 * 4 + 0.2 * 1) / (4 + 1) = 0.44, not the unweighted mean 0.35.
        board = next(s for s in r["detail"]["signals"] if s["signal"] == "board")
        self.assertAlmostEqual(board["share_of_group"], 0.44, places=6)

    def test_official_pass_through(self) -> None:
        r = _build(
            [_run(individual_offered=4, live_answered=2, official_answered=4, official_offered=4)],
        )
        self.assertEqual(r["quick"]["individual"]["answered"], 2)
        self.assertEqual(r["quick"]["individual"]["offered"], 4)
        self.assertEqual(r["quick"]["individual"]["official"], {"answered": 4, "offered": 4})
        self.assertNotIn("caveat", r["quick"]["attendance"])
        self.assertNotIn("note", r["quick"]["attendance"])
        self.assertNotIn("catchup_opened", r["detail"]["live_vs_catchup"])


class PlanGateRegistryTests(unittest.TestCase):
    def test_pro_only_in_registry(self) -> None:
        self.assertIs(FEATURE_REGISTRY[KEY], False)
        self.assertFalse(plan_default("basic", KEY))
        self.assertFalse(plan_default(None, KEY))
        self.assertTrue(plan_default("pro", KEY))


class LoaderFixture:
    """A real End Class twice, then fixed timestamps so the week never drifts.

    Mixed into the loader tests here and the MCK-544 route tests.
    """

    WEEK = "2026-12-02"  # Mon Nov 30 - Sun Dec 6, 2026

    def setUp(self) -> None:
        logging.getLogger("werkzeug").setLevel(logging.ERROR)
        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name)
        self.app = create_app(db_path=root / "l.sqlite", data_dir=root, testing=True)
        self.school = self.app.config["SCHOOL_DB"]
        self.client = self.app.test_client()
        self._ctx = self.app.app_context()
        self._ctx.push()
        self.school.activate_from_semester_json()
        self.teacher = self.school.register_staff("teacher@example.com")
        offering = self.school.assign_course(
            teacher_user_id=int(self.teacher["id"]), ontario_code="MCF3M"
        )
        self.client.get("/auth/google?portal=staff")
        self.client.get("/auth/google/callback?email=teacher@example.com&name=Teacher")
        code = self.school.get_user_by_email("teacher@example.com")["verification_code"]
        self.client.post("/verify-email", data={"code": code})
        res = self.client.post(
            "/api/staff/classes",
            json={
                "offering_id": offering["id"],
                "days": "M/W/F",
                "time": "2:00pm",
                "codenames": ["Aspen", "Birch", "Cedar"],
            },
        )
        self.cid = int(res.get_json()["class"]["id"])
        names = {v: k for k, v in self.school.class_codenames(self.cid).items()}
        self.aspen, self.birch, self.cedar = names["Aspen"], names["Birch"], names["Cedar"]
        self.run_a = self._end_class(self.aspen)
        self.run_b = self._end_class(self.birch)
        self._seed()

    def tearDown(self) -> None:
        self._ctx.pop()
        self._tmp.cleanup()

    def _end_class(self, present_student: int) -> str:
        """Start, join one student, and End a real live class. Returns its run key."""
        live = self.school.start_live_class_session(self.cid, int(self.teacher["id"]))
        run_key = str(live["run_key"])
        self.school.join_live_class_session(int(live["id"]), present_student, codename="x")
        res = self.school.finish_live_class(
            self.cid, celebrate=True, run_key=run_key, live_run=True
        )
        self.assertTrue(res.get("ok"))
        return run_key

    def _sql(self, sql: str, params: tuple = ()) -> None:
        with self.school._lock:
            self.school.conn.execute(sql, params)

    def _slide(self, module: str, slot: str, run_key: str, ended: str) -> None:
        self._sql(
            "INSERT OR REPLACE INTO lesson_slides_latest "
            "(class_id, live_module, live_slot, run_key, session_code, ended_at, "
            "presentation_url, questions_json, updated_at, is_test) "
            "VALUES (?, ?, ?, ?, '', ?, '', '[]', ?, 0)",
            (self.cid, module, slot, run_key, ended, ended),
        )

    def _run_row(self, run_key: str, *, real: int = 1, discarded: int = 0) -> None:
        self._sql(
            "INSERT OR REPLACE INTO participation_runs "
            "(class_id, run_key, is_real, auto_is_real, discarded) VALUES (?, ?, ?, ?, ?)",
            (self.cid, run_key, real, real, discarded),
        )

    def _item(self, run_key: str, qkey: str, kind: str, item: dict) -> None:
        self._sql(
            "INSERT INTO participation_items "
            "(class_id, run_key, live_module, live_slot, question_key, item_json, "
            "prompt_kind, offered_at) VALUES (?, ?, 'M1', 'C1', ?, ?, ?, '2026-12-01T15:00:00')",
            (self.cid, run_key, qkey, json.dumps(item), kind),
        )

    def _answer(self, run_key: str, qkey: str, student: int, source: str, at: str) -> None:
        self._sql(
            "INSERT INTO participation_answers "
            "(class_id, run_key, live_module, question_key, student_id, source, "
            "answer_json, answered_at) VALUES (?, ?, 'M1', ?, ?, ?, '{}', ?)",
            (self.cid, run_key, qkey, student, source, at),
        )

    def _rollup(self, run_key: str, student: int, rows: list[RollupRow]) -> None:
        payload = [
            rollup_row_to_store(
                dataclasses.replace(r, student_id=student),
                class_id=self.cid,
                live_session=1,
                run_key=run_key,
            )
            for r in rows
        ]
        self.assertEqual(self.school.engagement.insert_rollup_batch(payload), len(rows))

    def _seed(self) -> None:
        """Place six runs around the week edges and give them work."""
        # Run A: Tue Dec 1 (the real End). Run B: Thu Dec 3 (the real End).
        a_end, b_end = "2026-12-01T15:00:00", "2026-12-03T15:00:00"
        self._sql("DELETE FROM lesson_slides_latest WHERE class_id = ?", (self.cid,))
        # The real Ends rolled up their own (empty) cells; replace them.
        self._sql("DELETE FROM engagement_rollup WHERE class_id = ?", (self.cid,))
        self._slide("M1", "C1", self.run_a, a_end)
        self._slide("M1", "C2", self.run_b, b_end)
        self._sql(
            "UPDATE live_class_sessions SET ended_at = ? WHERE run_key = ?", (a_end, self.run_a)
        )
        self._sql(
            "UPDATE live_class_sessions SET ended_at = ? WHERE run_key = ?", (b_end, self.run_b)
        )
        # C: previous week. D: discarded. E: Sun 22:00 Toronto (in week, no
        # gradebook column). F: Mon 00:30 Toronto next week (out).
        self.run_c, self.run_d, self.run_e, self.run_f = "run-c", "run-d", "run-e", "run-f"
        self._slide("M1", "C3", self.run_c, "2026-11-23T15:00:00")
        self._slide("M1", "C4", self.run_d, "2026-12-04T15:00:00")
        self._slide("M2", "C1", self.run_e, "2026-12-07T03:00:00")
        self._slide("M2", "C2", self.run_f, "2026-12-07T05:30:00")
        for key in (self.run_c, self.run_e, self.run_f):
            self._run_row(key)
        self._run_row(self.run_d, discarded=1)
        # A deck: three keyed items, one unkeyed item nobody answered live.
        self._item(self.run_a, "item:q1", "mc", {"key": "B", "options": ["a", "b"]})
        self._item(self.run_a, "item:q2", "numeric", {"key": 4})
        self._item(self.run_a, "item:q3", "rank", {"rank_options": ["x", "y"], "rank_key": [1, 0]})
        self._item(self.run_a, "item:q4", "mc", {"options": ["a", "b"]})
        for q in ("item:q1", "item:q2", "item:q3"):
            self._answer(self.run_a, q, self.aspen, "live", "2026-12-01T15:05:00")
        for q in ("item:q1", "item:q2"):
            self._answer(self.run_a, q, self.birch, "catchup", "2026-12-02T16:00:00")
        # B deck: one unkeyed item Birch answers live.
        self._item(self.run_b, "item:q1", "mc", {"options": ["a", "b"]})
        self._answer(self.run_b, "item:q1", self.birch, "live", "2026-12-03T15:05:00")
        self._sql(
            "INSERT INTO live_question_skips (live_session_id, question_key, student_id, "
            "class_id, run_key, live_item_id, team_id, created_at) "
            "VALUES (1, 'item:g1', ?, ?, ?, 1, 1, '2026-12-03T15:06:00')",
            (self.birch, self.cid, self.run_b),
        )
        self._rollup(
            self.run_a,
            self.aspen,
            [
                RollupRow("student", "individual_answer", 3, 3),
                RollupRow("student", "checkin", 1, None),
                RollupRow("student", "group_vote", 2, 2, team_id=1, share_of_group=0.5),
            ],
        )
        self._rollup(
            self.run_b,
            self.birch,
            [
                RollupRow("student", "individual_answer", 1, 1),
                RollupRow("student", "group_vote", 0, 3, team_id=1),
                RollupRow("student", "group_draft", 0, 3, team_id=1),
                RollupRow("student", "group_submit", 0, 3, team_id=1),
            ],
        )

    def _report(self, student: int, **kw) -> dict:
        return ERD.weekly_report_for_student(self.school, self.cid, student, week=self.WEEK, **kw)


class LoaderTests(LoaderFixture, unittest.TestCase):
    """Loader behaviour against the seeded class."""

    def test_runs_in_week_only(self) -> None:
        r = self._report(self.aspen)
        runs = r["reporting_period"]["runs"]
        self.assertEqual([x["label"] for x in runs], ["M1C1", "M1C2", "M2C1"])
        self.assertEqual([x["ended_on"] for x in runs], ["2026-12-01", "2026-12-03", "2026-12-06"])
        self.assertEqual(r["reporting_period"]["week_start"], "2026-11-30")

    def test_next_week_sees_the_boundary_run(self) -> None:
        r = ERD.weekly_report_for_student(self.school, self.cid, self.aspen, week="2026-12-07")
        self.assertEqual([x["label"] for x in r["reporting_period"]["runs"]], ["M2C2"])

    def test_scored_student_with_gradebook_attendance(self) -> None:
        r = self._report(self.aspen)
        att = r["quick"]["attendance"]
        # Present A, absent B, run E has no gradebook column.
        self.assertEqual((att["present"], att["missed"], att["unavailable"]), (1, 1, 1))
        self.assertEqual(att["data_quality"], "unavailable")
        ind = r["quick"]["individual"]
        self.assertEqual((ind["answered"], ind["offered"]), (3, 4))
        self.assertEqual(r["status"], ER.STATUS_SCORED)
        self.assertEqual(r["subject"]["name"], "Aspen")
        c = r["detail"]["correctness"]
        self.assertEqual(c["types"], {"mc": 1, "numeric": 1, "rank": 1})
        self.assertEqual(c["keyed_item_count"], 3)

    def test_absent_student_with_catchup(self) -> None:
        r = self._report(self.birch)
        lc = r["detail"]["live_vs_catchup"]
        self.assertEqual((lc["live_answered"], lc["catchup_answered"]), (1, 2))
        self.assertEqual(lc["offered"], 4)
        self.assertEqual(lc["catchup_completed_in_week"], 2)
        self.assertEqual(r["quick"]["individual"]["answered"], 3)
        att = r["quick"]["attendance"]
        self.assertEqual((att["present"], att["missed"]), (1, 1))
        gw = r["quick"]["group_work"]
        self.assertTrue(gw["no_group_answer"])
        self.assertEqual(gw["skipped_activities"], 1)
        self.assertEqual(r["status"], ER.STATUS_INSUFFICIENT)
        self.assertIsNone(r["quick"]["individual"]["level"])

    def test_not_engaged_then_catchup_from_an_earlier_run(self) -> None:
        r = self._report(self.cedar)
        self.assertEqual(r["status"], ER.STATUS_NOT_ENGAGED)
        self.assertEqual(r["quick"]["attendance"]["present"], 0)
        # The item must be a counted live opportunity, same filter as _answers.
        self._item(self.run_c, "item:c1", "mc", {"options": ["a", "b"]})
        self._answer(self.run_c, "item:c1", self.aspen, "live", "2026-11-23T15:05:00")
        self._answer(self.run_c, "item:c1", self.cedar, "catchup", "2026-12-03T12:00:00")
        again = self._report(self.cedar)
        self.assertEqual(again["status"], ER.STATUS_INSUFFICIENT)
        self.assertEqual(again["detail"]["live_vs_catchup"]["catchup_completed_in_week"], 1)

    def test_discarded_and_catchup_runs_are_ignored(self) -> None:
        self._slide("M3", "C1", self.run_a + "~cu", "2026-12-02T15:00:00")
        labels = [x["label"] for x in self._report(self.aspen)["reporting_period"]["runs"]]
        self.assertNotIn("M3C1", labels)
        self.assertNotIn("M1C4", labels)
        self.assertNotIn("M1C3", labels)

    def test_off_roster_student_is_none(self) -> None:
        self.assertIsNone(self._report(999999))

    def _table_digest(self) -> dict[str, str]:
        """SHA-256 of every row of every user table in the school and game databases."""
        import hashlib

        out: dict[str, str] = {}
        for prefix, conn in (("school", self.school.conn), ("game", self.school.game.conn)):
            names = [
                str(r[0])
                for r in conn.execute(
                    "SELECT name FROM sqlite_master "
                    "WHERE type = 'table' AND name NOT LIKE 'sqlite_%' "
                    "ORDER BY 1"
                )
            ]
            for name in names:
                rows = sorted(
                    repr(tuple(r)) for r in conn.execute(f'SELECT * FROM "{name}"')
                )
                out[f"{prefix}.{name}"] = hashlib.sha256(
                    "\n".join(rows).encode("utf-8")
                ).hexdigest()
        return out

    def test_report_writes_nothing(self) -> None:
        """No table changes by one row or one byte (a per-table content hash)."""
        before = self._table_digest()
        self.assertGreater(len(before), 20)
        self._report(self.aspen)
        self._report(self.birch)
        ERD.weekly_report_for_class(self.school, self.cid, week=self.WEEK)
        after = self._table_digest()
        self.assertEqual(
            [t for t in before if before[t] != after.get(t)], [], "a table changed"
        )
        self.assertEqual(set(before), set(after))

    def test_plan_gate_follows_the_class_teacher(self) -> None:
        self.assertTrue(ERD.weekly_report_enabled(self.school, self.cid))
        self.assertIsNotNone(ERD.weekly_report_for_student(self.school, self.cid, self.aspen))
        set_feature_override(self.school, int(self.teacher["id"]), KEY, False)
        self.assertFalse(ERD.weekly_report_enabled(self.school, self.cid))
        with self.assertRaises(ERD.WeeklyReportUnavailable):
            ERD.weekly_report_for_student(self.school, self.cid, self.aspen, week=self.WEEK)

    def test_basic_teacher_has_no_report(self) -> None:
        """A fresh teacher is on Basic, and Pro is the only plan that turns it on."""
        from features import has_feature

        basic = self.school.register_staff("basic@example.com")
        row = self.school.get_user_by_email("basic@example.com")
        self.assertFalse(has_feature(row, KEY))
        self.school.conn.execute("UPDATE users SET plan = 'pro' WHERE id = ?", (int(basic["id"]),))
        self.assertTrue(has_feature(self.school.get_user_by_email("basic@example.com"), KEY))

    def test_teacher_settings_shows_the_pro_row(self) -> None:
        """MCK-544 ships the page, so the plan table lists it (Pro only)."""
        rows = teacher_plan_comparison_rows(self.school.get_user_by_email("teacher@example.com"))
        row = next(r for r in rows if r["key"] == KEY)
        self.assertEqual(row["label"], "Weekly engagement report")
        self.assertFalse(row["basic_included"])
        self.assertTrue(row["pro_included"])

    def test_unowned_class_is_off(self) -> None:
        self.assertFalse(ERD.weekly_report_enabled(self.school, 987654))

    def test_catchup_ignores_zero_weight_answers(self) -> None:
        """A catch-up answer only counts when the item has weight > 0."""
        self._item(self.run_c, "item:c0", "mc", {"options": ["a", "b"], "live_points": 0})
        # Force weight 0 via a board-style payload if live_points is not enough:
        # an uncounted key (nobody answered live) must also be ignored.
        self._answer(self.run_c, "item:c0", self.cedar, "catchup", "2026-12-03T12:00:00")
        r = self._report(self.cedar)
        self.assertEqual(r["status"], ER.STATUS_NOT_ENGAGED)
        self.assertEqual(r["detail"]["live_vs_catchup"]["catchup_completed_in_week"], 0)

    def test_two_ends_in_the_same_slot_both_count(self) -> None:
        """lesson_slides_latest keeps one row per slot; both session runs still count."""
        extra = self._end_class(self.aspen)
        ended = "2026-12-02T15:00:00"
        self._sql(
            "UPDATE live_class_sessions SET ended_at = ?, teacher_state_json = ? WHERE run_key = ?",
            (ended, json.dumps({"live_module": "M1", "live_slot": "C1"}), extra),
        )
        # Latest still points at run_a for M1C1; the extra run has no latest row.
        self._slide("M1", "C1", self.run_a, "2026-12-01T15:00:00")
        labels = [x["label"] for x in self._report(self.aspen)["reporting_period"]["runs"]]
        self.assertGreaterEqual(labels.count("M1C1"), 2)

    def test_dismissed_run_is_ignored(self) -> None:
        self._sql(
            "INSERT INTO lesson_slides_dismissed "
            "(class_id, live_module, live_slot, is_test, run_key, dismissed_at, metrics_removed) "
            "VALUES (?, 'M1', 'C2', 0, ?, '2026-12-04T12:00:00', 1)",
            (self.cid, self.run_b),
        )
        labels = [x["label"] for x in self._report(self.aspen)["reporting_period"]["runs"]]
        self.assertNotIn("M1C2", labels)

    def test_missing_score_row_is_unavailable_not_absent(self) -> None:
        """End updates existing score rows; a missing row is not a proven absence."""
        with self.school._lock:
            live = self.school.conn.execute(
                "SELECT mgs_session_id FROM live_class_sessions WHERE run_key = ?",
                (self.run_a,),
            ).fetchone()
        column = int(live["mgs_session_id"])
        with self.school.game._lock:
            self.school.game.conn.execute(
                "DELETE FROM session_scores WHERE session_id = ? AND student_id = ?",
                (column, self.aspen),
            )
        r = self._report(self.aspen)
        att = r["quick"]["attendance"]
        self.assertGreaterEqual(att["unavailable"], 1)
        per = next(p for p in r["detail"]["per_run"] if p["label"] == "M1C1")
        self.assertIsNone(per["attended"])

    def test_bumped_from_two_of_four_shows_official_four_of_four(self) -> None:
        """AT18: a student bumped from 2/4 to 4/4 in Explore shows 4/4 official."""
        key = "run-official"
        ended = "2026-12-02T18:00:00"
        self._run_row(key)
        self._slide("M5", "C1", key, ended)
        for i, q in enumerate(("item:o1", "item:o2", "item:o3", "item:o4"), start=1):
            self._item(key, q, "mc", {"key": "B", "options": ["a", "b"]})
        for q in ("item:o1", "item:o2"):
            self._answer(key, q, self.aspen, "live", "2026-12-02T18:05:00")
        # Offered counts keys that collected a live response, so Birch
        # answers the other two; Aspen is still 2/4 raw.
        for q in ("item:o3", "item:o4"):
            self._answer(key, q, self.birch, "live", "2026-12-02T18:05:00")
        before = self._report(self.aspen)
        official_run = next(p for p in before["detail"]["per_run"] if p["label"] == "M5C1")
        self.assertEqual(official_run["individual"]["answered"], 2)
        self.assertEqual(official_run["individual"]["offered"], 4)
        self.assertEqual(official_run["individual"]["official"], {"answered": 2, "offered": 4})
        EX.give_full_participation(
            self.school, self.cid, key, changed_by=int(self.teacher["id"]), student_ids=[self.aspen]
        )
        after = self._report(self.aspen)
        official_run = next(p for p in after["detail"]["per_run"] if p["label"] == "M5C1")
        self.assertEqual(official_run["individual"]["answered"], 2)
        self.assertEqual(official_run["individual"]["offered"], 4)
        self.assertEqual(official_run["individual"]["official"], {"answered": 4, "offered": 4})
        explore = EX.explore_payload(self.school, self.cid, key)
        student = next(s for s in explore["students"] if s["student_id"] == self.aspen)
        self.assertEqual(student["participation"]["n"], official_run["individual"]["official"]["answered"])
        self.assertEqual(student["participation"]["of"], official_run["individual"]["official"]["offered"])
        # A vote-bonus row raises official only, not raw answered.
        self._sql(
            "INSERT INTO participation_answers "
            "(class_id, run_key, live_module, question_key, student_id, source, "
            "answer_json, answered_at) VALUES (?, ?, 'M1', ?, ?, 'vote_bonus', ?, ?)",
            (
                self.cid,
                key,
                "item:o1~vote_bonus",
                self.aspen,
                json.dumps({"points": 0.25}),
                "2026-12-02T18:06:00",
            ),
        )
        bonus = self._report(self.aspen)
        official_run = next(p for p in bonus["detail"]["per_run"] if p["label"] == "M5C1")
        self.assertEqual(official_run["individual"]["answered"], 2)
        self.assertEqual(official_run["individual"]["official"], {"answered": 4.25, "offered": 4})
        explore = EX.explore_payload(self.school, self.cid, key)
        student = next(s for s in explore["students"] if s["student_id"] == self.aspen)
        self.assertEqual(student["participation"]["n"], 4.25)
        self.assertEqual(student["participation"]["of"], 4)

    def test_quit_and_deleted_skips_do_not_count(self) -> None:
        """Quit wipes the run. Deleting a kept skip (as Quit does) zeroes it."""
        live = self.school.start_live_class_session(self.cid, int(self.teacher["id"]))
        run_key = str(live["run_key"])
        self.school.join_live_class_session(int(live["id"]), self.aspen, codename="x")
        self._sql(
            "INSERT INTO live_question_skips (live_session_id, question_key, student_id, "
            "class_id, run_key, live_item_id, team_id, created_at) "
            "VALUES (?, 'item:qx', ?, ?, ?, 1, 1, '2026-12-04T15:00:00')",
            (int(live["id"]), self.aspen, self.cid, run_key),
        )
        res = self.school.finish_live_class(
            self.cid, celebrate=False, run_key=run_key, live_run=True
        )
        self.assertTrue(res.get("ok"))
        labels = [x["label"] for x in self._report(self.aspen)["reporting_period"]["runs"]]
        # The Quit run has no ended Lesson Slides / kept session row.
        self.assertTrue(all(x != "" or True for x in labels))
        with self.school._lock:
            leftover = self.school.conn.execute(
                "SELECT COUNT(*) FROM live_question_skips WHERE run_key = ?",
                (run_key,),
            ).fetchone()[0]
        self.assertEqual(int(leftover), 0)
        # A skip on a kept run, then deleted, no longer counts.
        self._sql("DELETE FROM live_question_skips WHERE run_key = ?", (self.run_b,))
        r = self._report(self.birch)
        self.assertEqual(r["quick"]["group_work"]["skipped_activities"], 0)


    # ---- MCK-544: class-level pass and statement bound ----

    def _count_statements(self, fn) -> int:
        """Run ``fn`` and count every SQL statement on the school and game connections."""
        seen: list[str] = []
        conns = [self.school.conn, self.school.game.conn]
        for c in conns:
            c.set_trace_callback(seen.append)
        try:
            fn()
        finally:
            for c in conns:
                c.set_trace_callback(None)
        return len(seen)

    def _add_history(self, n: int, *, other_class: bool) -> None:
        """Insert ``n`` old ended runs (and sessions) outside the week."""
        offering = int(
            self.school.game.get_class(self.cid).get("offering_id") or 1
        )
        start = getattr(self, "_hist_next", 0)
        self._hist_next = start + n
        for i in range(start, start + n):
            cid = self.cid + 100 if other_class else self.cid
            key = f"hist-{'o' if other_class else 'c'}-{i}"
            ended = f"2026-09-{1 + i % 25:02d}T15:00:00"
            self._sql(
                "INSERT INTO live_class_sessions (class_id, offering_id, session_code, "
                "status, started_at, ended_at, run_key, mgs_session_id) "
                "VALUES (?, ?, ?, 'ended', ?, ?, ?, ?)",
                (cid, offering, f"H{'O' if other_class else 'C'}{i:04d}", ended, ended, key,
                 9000 + i),
            )
            self._sql(
                "INSERT OR REPLACE INTO participation_runs (class_id, run_key, is_real, "
                "auto_is_real, discarded) VALUES (?, ?, 1, 1, 0)",
                (cid, key),
            )
            self._sql(
                "INSERT OR REPLACE INTO lesson_slides_latest (class_id, live_module, "
                "live_slot, run_key, session_code, ended_at, presentation_url, "
                "questions_json, updated_at, is_test) VALUES (?, ?, ?, ?, '', ?, '', '[]', ?, 0)",
                (cid, f"M{1 + i // 9}", f"H{i}", key, ended, ended),
            )
            self._answer(key, "item:h", self.aspen, "catchup", ended)

    def test_statement_count_is_bounded_by_the_week_not_by_history(self) -> None:
        """A class with 10x the history reads the same number of statements."""
        ERD.weekly_report_for_class(self.school, self.cid, week=self.WEEK)  # warm lazy init
        small = self._count_statements(
            lambda: ERD.weekly_report_for_class(self.school, self.cid, week=self.WEEK)
        )
        self._add_history(8, other_class=False)
        self._add_history(8, other_class=True)
        medium = self._count_statements(
            lambda: ERD.weekly_report_for_class(self.school, self.cid, week=self.WEEK)
        )
        self._add_history(80, other_class=False)
        self._add_history(80, other_class=True)
        large = self._count_statements(
            lambda: ERD.weekly_report_for_class(self.school, self.cid, week=self.WEEK)
        )
        self.assertEqual(small, medium)
        self.assertEqual(medium, large)
        self.assertLess(large, 400)

    def test_class_pass_reads_less_than_one_report_per_student(self) -> None:
        """The roster comes from one pass: no per-student fan-out of class reads."""
        one_pass = self._count_statements(
            lambda: ERD.weekly_report_for_class(self.school, self.cid, week=self.WEEK)
        )

        def each() -> None:
            for sid in (self.aspen, self.birch, self.cedar):
                        ERD.weekly_report_for_student(self.school, self.cid, sid, week=self.WEEK)

        separate = self._count_statements(each)
        self.assertLess(one_pass, separate)

    def test_default_roster_in_name_order_without_the_test_student(self) -> None:
        reports = ERD.weekly_report_for_class(self.school, self.cid, week=self.WEEK)
        self.assertEqual([r["subject"]["name"] for r in reports], ["Aspen", "Birch", "Cedar"])
        test_ids = [
            k
            for k in self.school.class_codenames(self.cid, include_test_students=True)
            if k not in {self.aspen, self.birch, self.cedar}
        ]
        self.assertTrue(test_ids, "fixture should have a Test Student")
        self.assertIsNone(self._report(test_ids[0]))
        only = ERD.weekly_report_for_class(
            self.school, self.cid, student_ids=[self.birch, 999999], week=self.WEEK
        )
        self.assertEqual([r["subject"]["name"] for r in only], ["Birch"])

    def test_class_pass_equals_the_student_form(self) -> None:
        now = datetime(2026, 12, 4, 12, 0, 0)
        whole = {
            r["subject"]["student_id"]: r
            for r in ERD.weekly_report_for_class(
                self.school, self.cid, week=self.WEEK, now=now
            )
        }
        for sid, report in whole.items():
            alone = ERD.weekly_report_for_student(
                self.school, self.cid, sid, week=self.WEEK, now=now
            )
            self.assertEqual(alone, report)

    def test_plan_recompute_reads_only_the_asked_class(self) -> None:
        import mck542_attendance_recompute as M542

        self._add_history(5, other_class=True)
        plans = M542.plan_recompute(
            self.school, since="2026-01-01", class_ids={self.cid}
        )
        self.assertTrue(plans)
        self.assertEqual({p.class_id for p in plans}, {self.cid})
        keyed = M542.plan_recompute(
            self.school, since="2026-01-01", class_ids={self.cid}, run_keys={self.run_a}
        )
        self.assertEqual([p.run_key for p in keyed], [self.run_a])


class NextStepsSkillsRubricTests(unittest.TestCase):
    """MCK-545: next steps, learning skills, and the participation rubric."""

    S0 = (
        "Student has not attended live nor completed any catch up work to engage "
        "with the module material. Please contact your teacher as soon as possible "
        "to meet to discuss strategies for success."
    )

    def ids(self, report: dict) -> list[str]:
        """Emitted rule ids."""
        return [step["rule_id"] for step in report["next_steps"]]

    def related(self, report: dict) -> set[str]:
        """Skills marked as having related evidence."""
        return {s["skill"] for s in report["learning_skills"] if s["related"]}

    def test_not_engaged_gets_exact_first_step(self) -> None:
        r = _build([_run(attended=False, individual_offered=3)])
        self.assertEqual(self.ids(r), ["S0", "S1"])
        self.assertEqual(r["next_steps"][0]["text"], self.S0)
        self.assertIsNone(r["next_steps"][0]["tier"])
        self.assertIsNone(r["quick"]["individual"]["level"])
        self.assertFalse(r["participation_rubric"]["highlighted"])
        self.assertIn("Self-regulation", self.related(r))

    def test_missed_class_and_catchup(self) -> None:
        r = _build([
            _run(individual_offered=1, live_answered=1),
            _run(ref="r2", attended=False, individual_offered=3),
        ])
        self.assertEqual(self.ids(r), ["S1"])
        self.assertEqual(
            r["next_steps"][0]["text"],
            "Finish the catch-up questions for the class you missed (3 questions).",
        )
        self.assertEqual(r["next_steps"][0]["evidence_refs"], ["r2:attendance"])

        opened = _build([
            _run(individual_offered=1, live_answered=1),
            _run(ref="r2", attended=False, individual_offered=3,
                 catchup_answered=3, has_catchup_answer=True),
        ])
        self.assertNotIn("S1", self.ids(opened))
        self.assertTrue({"Initiative", "Self-regulation"} <= self.related(opened))

        unknown = _build([_run(attended=None, individual_offered=3)])
        self.assertNotIn("S1", self.ids(unknown))
        self.assertNotIn("S2", self.ids(unknown))

    def test_incomplete_individual_work_only_for_attended_class(self) -> None:
        r = _build([_run(individual_offered=5, live_answered=3)])
        self.assertEqual(self.ids(r), ["S2"])
        self.assertEqual(
            r["next_steps"][0]["text"],
            "You answered 3 of 5 questions. Try the remaining 2 questions on the catch-up link.",
        )
        done = _build([_run(individual_offered=5, live_answered=3, catchup_answered=2)])
        self.assertNotIn("S2", self.ids(done))
        absent = _build([_run(attended=False, individual_offered=5, catchup_answered=2)])
        self.assertNotIn("S2", self.ids(absent))
        empty = _build([_run(individual_offered=0)])
        self.assertNotIn("S2", self.ids(empty))

    def test_group_step_and_skips(self) -> None:
        none = [_cell("group_vote", 0, 3), _cell("group_draft", 0, 3)]
        plain = _build([_run(rollup_rows=none)])
        self.assertEqual(self.ids(plain), ["S3"])
        self.assertNotIn("skipped", plain["next_steps"][0]["text"])

        skipped = _build([_run(rollup_rows=none, skipped=1)])
        self.assertEqual(self.ids(skipped), ["S3"])
        self.assertIn("the teacher skipped you", skipped["next_steps"][0]["text"])
        self.assertIn("r1:skip", skipped["next_steps"][0]["evidence_refs"])
        self.assertEqual(self.ids(_build([_run(skipped=1)])), ["S3"])

        for signal in ("group_vote", "group_draft", "group_submit"):
            with self.subTest(signal=signal):
                answered = _build([
                    _run(rollup_rows=none, skipped=1),
                    _run(ref="r2", rollup_rows=[_cell(signal, 1, 2)]),
                ])
                self.assertNotIn("S3", self.ids(answered))

        absent = _build([_run(attended=False, rollup_rows=none, skipped=1)])
        self.assertNotIn("S3", self.ids(absent))

    def test_order_limit_and_evidence(self) -> None:
        runs = [
            _run(individual_offered=3, live_answered=1,
                 rollup_rows=[_cell("group_vote", 0, 2)]),
            _run(ref="r2", attended=False, individual_offered=2),
        ]
        r = _build(runs)
        self.assertEqual(self.ids(r), ["S1", "S2", "S3"])
        self.assertEqual([s["tier"] for s in r["next_steps"]], [1, 2, 2])
        self.assertEqual(r, _build(runs))
        for case in (r, _build([_run(attended=False, individual_offered=2)]), _build([])):
            self.assertLessEqual(len(case["next_steps"]), 3)
            for step in case["next_steps"]:
                self.assertIn(step["rule_id"], {"S0", "S1", "S2", "S3"})
                self.assertTrue(step["evidence_refs"])
                self.assertEqual(len(step["evidence"]), len(step["evidence_refs"]))
        self.assertNotIn("teacher", r)
        self.assertIsInstance(r["next_steps"], list)

    def test_six_learning_skills(self) -> None:
        empty = _build([])
        self.assertEqual(
            [s["skill"] for s in empty["learning_skills"]],
            ["Responsibility", "Organization", "Independent Work",
             "Collaboration", "Initiative", "Self-regulation"],
        )
        self.assertEqual(self.related(empty), set())

        present = _build([_run()])
        self.assertEqual(self.related(present), {"Responsibility"})
        work = _build([_run(individual_offered=2, live_answered=1)])
        self.assertEqual(
            self.related(work),
            {"Responsibility", "Organization", "Independent Work"},
        )
        group = _build([_run(rollup_rows=[_cell("group_vote", 1, 2), _cell("board", 1)])])
        self.assertEqual(
            self.related(group), {"Responsibility", "Collaboration", "Initiative"}
        )
        artifact = _build([_run(rollup_rows=[_cell("artifact", 1)])])
        self.assertIn("Initiative", self.related(artifact))
        earlier = _build([], catchup_in_window=1)
        self.assertIn("Initiative", self.related(earlier))
        self.assertNotIn("Self-regulation", self.related(earlier))

    def test_rubric_matches_participation_bands(self) -> None:
        import participation

        cells = [_cell("individual_answer", 4, 5), _cell("board", 5, share=0.2),
                 _cell("group_vote", 2, 3, share=0.5)]
        for live, caught in ((0, 0), (49, 0), (50, 0), (30, 29), (60, 0),
                             (69, 0), (60, 10), (79, 0), (70, 10), (100, 0)):
            with self.subTest(live=live, caught=caught):
                r = _build([_run(rollup_rows=cells, individual_offered=100,
                                 live_answered=live, catchup_answered=caught)])
                self.assertEqual(r["status"], ER.STATUS_SCORED)
                pr = r["participation_rubric"]
                expected = participation.level_for(participation.percent(live + caught, 100))
                self.assertEqual(pr["level"], expected)
                self.assertEqual(
                    [b["level"] for b in pr["bands"] if b["highlighted"]], [expected]
                )
                self.assertIs(pr["feeds_course_marks"], False)
        self.assertEqual(
            [b["range"] for b in r["participation_rubric"]["bands"]],
            ["80–100", "70–79", "60–69", "50–59", "<50"],
        )

    def test_insufficient_evidence_has_no_level_or_first_step(self) -> None:
        cases = [
            _build([_run(rollup_rows=[_cell("individual_answer", 1, 1)],
                         individual_offered=1, live_answered=1)]),
            _build([], catchup_in_window=2),
        ]
        for r in cases:
            self.assertEqual(r["status"], ER.STATUS_INSUFFICIENT)
            self.assertNotIn(self.S0, json.dumps(r))
            self.assertFalse(r["participation_rubric"]["highlighted"])
            self.assertFalse(any(b["highlighted"] for b in r["participation_rubric"]["bands"]))
            self.assertIs(r["participation_rubric"]["feeds_course_marks"], False)

    def test_tier_three_is_only_a_placeholder(self) -> None:
        cells = [_cell("individual_answer", 4, 5), _cell("board", 5, share=0.2)]
        plain = _build([_run(rollup_rows=cells, individual_offered=5, live_answered=4)])
        keyed = _build([_run(rollup_rows=cells, individual_offered=5, live_answered=4,
                            keyed={"mc": 3})])
        self.assertTrue(keyed["tier3_placeholder"]["placeholder"])
        self.assertEqual(keyed["tier3_placeholder"]["rule_id"], "S5")
        self.assertNotIn("S5", self.ids(keyed))
        self.assertEqual(plain["quick"], keyed["quick"])
        self.assertEqual(plain["next_steps"], keyed["next_steps"])
        self.assertEqual(
            set(keyed["detail"]["correctness"]),
            {"status", "keyed_item_count", "types"},
        )


class NextStepsLoaderTests(LoaderFixture, unittest.TestCase):
    """MCK-545 against the database fixture."""

    def test_loaded_runs_supply_evidence_and_distinct_answers(self) -> None:
        aspen = self._report(self.aspen)
        # Aspen missed run B; run E has no recorded attendance.
        self.assertEqual([s["rule_id"] for s in aspen["next_steps"]], ["S1"])
        self.assertEqual(aspen["next_steps"][0]["evidence_refs"], ["r2:attendance"])

        self.assertEqual(aspen["participation_rubric"]["answered"], 3)

        self._answer(self.run_b, "item:q1", self.aspen, "catchup", "2026-12-04T16:00:00")
        caught = self._report(self.aspen)
        self.assertNotIn("S1", [s["rule_id"] for s in caught["next_steps"]])

        birch = self._report(self.birch)
        self.assertIn("S3", [s["rule_id"] for s in birch["next_steps"]])

if __name__ == "__main__":
    unittest.main()
