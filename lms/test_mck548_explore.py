#!/usr/bin/env python3
"""MCK-548/549: Explore grid changes, bulk full participation, shared score read."""

from __future__ import annotations

import json
import os
import sys
import unittest
from pathlib import Path

LMS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(LMS_DIR))
sys.path.insert(0, str(LMS_DIR.parent))
os.environ.pop("GOOGLE_CLIENT_ID", None)
os.environ.setdefault("ALLOW_DEV_VERIFICATION_CODE", "1")

from celebration import session_explore_points_delta  # noqa: E402
import lesson_slides_explore as ex  # noqa: E402
from test_mck207_real_vs_test_runs import RealVsTestFlowTests  # noqa: E402

RUN = "run-548"
MC = {"text": "Pick one", "type": "mc", "choices": ["2", "4"], "key": "B"}
NUM = {"text": "How many", "type": "numeric", "key": "12.5", "tolerance": 0.1}
POLL = {"text": "Your view", "type": "poll"}
SYW = {"text": "Show it", "type": "poll", "answer_with": "board", "live_points": 3}
GROUP_SYW = {"text": "Team board", "type": "poll", "answer_with": "board", "response_mode": "group_submit"}


class ExploreTests(RealVsTestFlowTests):
    """One seeded run: MC, Numeric, Poll, Show Your Work, and a weight-0 group board."""

    def setUp(self) -> None:
        super().setUp()
        c = self.school.conn
        c.execute(
            "INSERT INTO participation_runs (class_id, run_key, is_real, auto_is_real) VALUES (?, ?, 1, 1)",
            (self.class_id, RUN),
        )
        for n, (key, body, kind) in enumerate(
            [
                ("item:mc", MC, "mc"),
                ("item:num", NUM, "numeric"),
                ("item:poll", POLL, "poll"),
                ("item:syw", SYW, "poll"),
                ("item:grp", GROUP_SYW, "poll"),
            ]
        ):
            c.execute(
                "INSERT INTO participation_items (class_id, run_key, live_module, live_slot, "
                "question_key, item_json, prompt_kind, offered_at) VALUES (?, ?, 'M1', 'C1', ?, ?, ?, ?)",
                (self.class_id, RUN, key, json.dumps(body), kind, f"2026-10-28T14:0{n}:00"),
            )
        ava, ben = self.students
        # Ava answers MC right and Numeric right; Ben answers only the poll.
        for sid, key, answer in [
            (ava, "item:mc", {"choice": "B"}),
            (ava, "item:num", {"value": "12.5"}),
            (ben, "item:poll", {"value": "yes"}),
        ]:
            c.execute(
                "INSERT INTO participation_answers (class_id, run_key, live_module, question_key, "
                "student_id, source, answer_json, answered_at) VALUES (?, ?, 'M1', ?, ?, 'catchup', ?, ?)",
                (self.class_id, RUN, key, sid, json.dumps(answer), "2026-10-28T14:10:00"),
            )
        c.commit()

    def _teacher_client(self):
        client = self.app.test_client()
        client.get("/auth/google?portal=staff")
        client.get("/auth/google/callback?email=teacher@gmail.com&name=T")
        code = self.school.get_user_by_email("teacher@gmail.com")["verification_code"]
        client.post("/verify-email", data={"code": code})
        return client

    def _rows(self) -> list[tuple]:
        return [
            tuple(r)
            for r in self.school.conn.execute(
                "SELECT class_id, run_key, question_key, student_id, participated, correct "
                "FROM participation_cell_changes ORDER BY question_key, student_id"
            )
        ]

    def _answers(self) -> list[tuple]:
        return [tuple(r) for r in self.school.conn.execute("SELECT * FROM participation_answers ORDER BY rowid")]

    def _student(self, payload: dict, sid: int) -> dict:
        return next(s for s in payload["students"] if s["student_id"] == sid)

    def test_denominator_is_the_weight_sum(self) -> None:
        """MC 1 + Numeric 1 + Poll 1 + board live_points 3 + group board 0 = 6."""
        payload = ex.explore_payload(self.school, self.class_id, RUN)
        weights = {q["question_key"]: q["weight"] for q in payload["questions"]}
        self.assertEqual(weights["item:grp"], 0)
        self.assertEqual(weights["item:syw"], 3)
        ava = self._student(payload, self.students[0])
        self.assertEqual(ava["participation"], {"n": 2, "of": 6})
        self.assertEqual(ava["score"], {"n": 2, "of": 2})
        self.assertNotIn('"key"', json.dumps(payload))

    def test_change_is_applied_by_the_shared_read_and_answers_stay(self) -> None:
        """A change shows as adjusted, raw stays the answer, participation_answers untouched."""
        before = self._answers()
        ben = self.students[1]
        ex.set_cell_change(
            self.school, self.class_id, RUN, "item:mc", ben,
            participated=True, correct=True, changed_by=int(self.teacher["id"]),
        )
        cells = ex.read_run_cells(self.school, self.class_id, RUN, student_ids=[ben])
        cell = cells[(ben, "item:mc")]
        self.assertEqual(cell["raw"], {"participated": False, "correct": False})
        self.assertEqual(cell["adjusted"], {"participated": True, "correct": True})
        self.assertTrue(cell["changed"])
        self.assertEqual(self._answers(), before)
        payload = ex.explore_payload(self.school, self.class_id, RUN)
        self.assertEqual(self._student(payload, ben)["score"], {"n": 1, "of": 2})

    def test_undo_deletes_the_row(self) -> None:
        """Undo change removes the change row; the cell is automatic again."""
        ava = self.students[0]
        ex.set_cell_change(
            self.school, self.class_id, RUN, "item:num", ava,
            participated=True, correct=False, changed_by=None,
        )
        self.assertEqual(len(self._rows()), 1)
        out = ex.clear_cell_change(self.school, self.class_id, RUN, "item:num", ava)
        self.assertEqual(self._rows(), [])
        self.assertFalse(out["changed"])
        self.assertTrue(out["correct"])

    def test_poll_has_no_correct(self) -> None:
        """A Correct value on a poll is refused; participation alone is fine."""
        ben = self.students[1]
        with self.assertRaises(ex.ExploreError):
            ex.set_cell_change(
                self.school, self.class_id, RUN, "item:poll", ben,
                participated=True, correct=True, changed_by=None,
            )
        payload = ex.explore_payload(self.school, self.class_id, RUN)
        poll = next(q for q in payload["questions"] if q["question_key"] == "item:poll")
        self.assertFalse(poll["has_correct"])

    def test_group_board_without_weight_is_not_editable(self) -> None:
        """A weight-0 group board stays read-only: flag off, direct write refused (MCK-634)."""
        payload = ex.explore_payload(self.school, self.class_id, RUN)
        grp = next(q for q in payload["questions"] if q["question_key"] == "item:grp")
        self.assertEqual((grp["weight"], grp["editable"]), (0, False))
        with self.assertRaises(ex.ExploreError):
            ex.set_cell_change(
                self.school, self.class_id, RUN, "item:grp", self.students[0],
                participated=True, correct=None, changed_by=None,
            )
        client = self._teacher_client()
        body = {"run_key": RUN, "question_key": "item:grp", "student_id": self.students[0],
                "participated": True}
        res = client.post(f"/api/classes/{self.class_id}/lesson-slides/explore/cell", json=body)
        self.assertEqual(res.status_code, 400)
        self.assertEqual(self._rows(), [])
        ex.give_full_participation(
            self.school, self.class_id, RUN, changed_by=None, student_ids=self.students
        )
        self.assertFalse(any(r[2] == "item:grp" for r in self._rows()))

    def test_bulk_fills_only_missed_items_with_weight(self) -> None:
        """One row per missed weight>0 item; answered and weight-0 items get none."""
        ava, ben = self.students
        out = ex.give_full_participation(
            self.school, self.class_id, RUN, changed_by=None, student_ids=[ava, ben]
        )
        rows = self._rows()
        keys = {(r[2], r[3]) for r in rows}
        self.assertEqual(
            keys,
            {("item:poll", ava), ("item:syw", ava), ("item:mc", ben), ("item:num", ben), ("item:syw", ben)},
        )
        self.assertFalse(any(r[2] == "item:grp" for r in rows))
        self.assertTrue(all(r[4] == 1 and r[5] is None for r in rows))
        self.assertEqual(out["changed"], 5)
        payload = ex.explore_payload(self.school, self.class_id, RUN)
        for sid in (ava, ben):
            self.assertEqual(self._student(payload, sid)["participation"], {"n": 6, "of": 6})
        again = ex.give_full_participation(
            self.school, self.class_id, RUN, changed_by=None, student_ids=[ava, ben]
        )
        self.assertEqual(again["changed"], 0)

    def test_bulk_respects_selection(self) -> None:
        """Only the selected students get rows."""
        ava, ben = self.students
        ex.give_full_participation(self.school, self.class_id, RUN, changed_by=None, student_ids=[ben])
        self.assertEqual({r[3] for r in self._rows()}, {ben})

    def test_bulk_needs_a_selection(self) -> None:
        """No list or an empty list is refused (400 on the route); nothing is written."""
        for ids in (None, []):
            with self.assertRaises(ex.ExploreError):
                ex.give_full_participation(
                    self.school, self.class_id, RUN, changed_by=None, student_ids=ids
                )
        client = self._teacher_client()
        url = f"/api/classes/{self.class_id}/lesson-slides/explore/full-participation"
        for body in ({"run_key": RUN}, {"run_key": RUN, "student_ids": []},
                     {"run_key": RUN, "student_ids": "all"}):
            with self.subTest(body=body):
                self.assertEqual(client.post(url, json=body).status_code, 400)
        self.assertEqual(self._rows(), [])
        ok = client.post(url, json={"run_key": RUN, "student_ids": [self.students[1]]})
        self.assertEqual(ok.status_code, 200)
        self.assertEqual({r[3] for r in self._rows()}, {self.students[1]})

    def test_bulk_failure_mid_way_writes_nothing(self) -> None:
        """A failing insert after earlier ones rolls the whole bulk back (0 rows)."""
        import sqlite3

        ava, ben = self.students
        c = self.school.conn
        c.execute(
            f"""
            CREATE TEMP TRIGGER fail_mid_bulk BEFORE INSERT ON participation_cell_changes
            WHEN NEW.student_id = {int(ben)} AND NEW.question_key = 'item:syw'
            BEGIN SELECT RAISE(ABORT, 'forced mid-bulk failure'); END
            """
        )
        try:
            with self.assertRaises(sqlite3.IntegrityError):
                ex.give_full_participation(
                    self.school, self.class_id, RUN, changed_by=None, student_ids=[ava, ben]
                )
            self.assertFalse(c.in_transaction)
            self.assertEqual(self._rows(), [])
        finally:
            c.execute("DROP TRIGGER IF EXISTS fail_mid_bulk")
        out = ex.give_full_participation(
            self.school, self.class_id, RUN, changed_by=None, student_ids=[ava, ben]
        )
        self.assertEqual(out["changed"], 5)

    def test_bulk_overwrites_a_teacher_not_participated(self) -> None:
        """Bulk is an explicit action: a teacher-set 'not participated' becomes participated."""
        ava = self.students[0]
        ex.set_cell_change(
            self.school, self.class_id, RUN, "item:mc", ava,
            participated=False, correct=False, changed_by=None,
        )
        ex.give_full_participation(self.school, self.class_id, RUN, changed_by=None, student_ids=[ava])
        row = next(r for r in self._rows() if r[2] == "item:mc")
        self.assertEqual((row[4], row[5]), (1, 0))

    def test_remove_completely_drops_changes_on_that_question(self) -> None:
        """Remove completely wipes the removed question's changes and keeps the others."""
        from board_poll_score import wipe_removed_question

        ben = self.students[1]
        for key in ("item:mc", "item:num"):
            ex.set_cell_change(
                self.school, self.class_id, RUN, key, ben,
                participated=True, correct=True, changed_by=None,
            )
        wipe_removed_question(self.school, self.class_id, "mc")
        self.assertEqual([r[2] for r in self._rows()], ["item:num"])

    def test_discard_deletes_changes(self) -> None:
        """Discarding the run removes its change rows."""
        ex.give_full_participation(
            self.school, self.class_id, RUN, changed_by=None, student_ids=self.students
        )
        self.assertTrue(self._rows())
        self.school.set_participation_run_discarded(self.class_id, RUN, True)
        self.assertEqual(self._rows(), [])

    def test_mck542_recount_leaves_changes_untouched(self) -> None:
        """The MCK-542 attendance recompute never reads or writes change rows."""
        from mck542_attendance_recompute import apply_recompute, plan_recompute

        ex.give_full_participation(
            self.school, self.class_id, RUN, changed_by=None, student_ids=self.students
        )
        before = self._rows()
        apply_recompute(self.school, plan_recompute(self.school, "2026-01-01"))
        self.assertEqual(self._rows(), before)

    def test_routes_owner_only(self) -> None:
        """Owner reads and writes; another teacher gets 403."""
        client = self._teacher_client()
        base = f"/api/classes/{self.class_id}/lesson-slides/explore"
        got = client.get(f"{base}?run_key={RUN}")
        self.assertEqual(got.status_code, 200)
        body = {"run_key": RUN, "question_key": "item:mc", "student_id": self.students[1],
                "participated": True, "correct": False}
        self.assertEqual(client.post(f"{base}/cell", json=body).status_code, 200)
        self.assertEqual(len(self._rows()), 1)
        self.assertEqual(client.delete(f"{base}/cell", json=body).status_code, 200)
        self.assertEqual(self._rows(), [])

        self.school.register_staff("other@gmail.com")
        other = self.app.test_client()
        other.get("/auth/google?portal=staff")
        other.get("/auth/google/callback?email=other@gmail.com&name=O")
        code = self.school.get_user_by_email("other@gmail.com")["verification_code"]
        other.post("/verify-email", data={"code": code})
        self.assertEqual(other.get(f"{base}?run_key={RUN}").status_code, 403)
        self.assertEqual(other.post(f"{base}/cell", json=body).status_code, 403)
        self.assertEqual(
            other.post(f"{base}/full-participation", json={"run_key": RUN}).status_code, 403
        )
        self.assertEqual(self._rows(), [])

    # --- MCK-634: Ranking and Show Your Work cells are editable (Participated only) ---

    RANK = {"text": "Order these", "type": "ranking", "options": ["a", "b", "c"]}
    FORMATIVE = {"text": "Explain", "type": "poll", "answer_with": "board", "live_points": 3,
                 "formative_item": True}
    VOTE = {"text": "Vote", "type": "mc", "choices": ["x", "y"], "vote_source": {"from": "x"}}

    def _add_item(self, key: str, body: dict, kind: str) -> None:
        """Seed one more graded item on the fixture run."""
        self.school.conn.execute(
            "INSERT INTO participation_items (class_id, run_key, live_module, live_slot, "
            "question_key, item_json, prompt_kind, offered_at) VALUES (?, ?, 'M1', 'C1', ?, ?, ?, ?)",
            (self.class_id, RUN, key, json.dumps(body), kind, "2026-10-28T14:09:00"),
        )
        self.school.conn.commit()

    def _answer(self, sid: int, key: str, answer: dict) -> None:
        """Seed one stored answer on the fixture run."""
        self.school.conn.execute(
            "INSERT INTO participation_answers (class_id, run_key, live_module, question_key, "
            "student_id, source, answer_json, answered_at) VALUES (?, ?, 'M1', ?, ?, 'catchup', ?, ?)",
            (self.class_id, RUN, key, sid, json.dumps(answer), "2026-10-28T14:11:00"),
        )
        self.school.conn.commit()

    def _official(self, sid: int) -> tuple[float, int]:
        """Official participation (earned, offered) the grid, report and chip share."""
        return ex.official_run_participation(self.school, self.class_id, RUN, sid)

    def _question(self, key: str) -> dict:
        payload = ex.explore_payload(self.school, self.class_id, RUN)
        return next(q for q in payload["questions"] if q["question_key"] == key)

    def _set(self, key: str, sid: int, participated: bool, correct=None) -> dict:
        return ex.set_cell_change(
            self.school, self.class_id, RUN, key, sid,
            participated=participated, correct=correct, changed_by=int(self.teacher["id"]),
        )

    def test_syw_participated_moves_official_participation_by_the_weight(self) -> None:
        """Off on an answered board removes its weight (3); on for a miss adds it; Undo restores."""
        ava, ben = self.students
        self._answer(ben, "item:syw", {"text": "my board"})
        answers = self._answers()
        syw = self._question("item:syw")
        self.assertEqual((syw["editable"], syw["has_correct"], syw["weight"]), (True, False, 3))
        self.assertEqual(self._official(ben), (4, 6))
        self.assertEqual(self._official(ava), (2, 6))
        out = self._set("item:syw", ben, False)
        self.assertEqual(self._official(ben), (1, 6))
        self.assertEqual(out["participation"], {"n": 1, "of": 6})
        self._set("item:syw", ava, True)
        self.assertEqual(self._official(ava), (5, 6))
        for sid in (ava, ben):
            with self.assertRaises(ex.ExploreError) as raised:
                self._set("item:syw", sid, True, correct=True)
            self.assertIn("no Correct switch", str(raised.exception))
            self.assertNotIn("Polls", str(raised.exception))
        client = self._teacher_client()
        res = client.post(
            f"/api/classes/{self.class_id}/lesson-slides/explore/cell",
            json={"run_key": RUN, "question_key": "item:syw", "student_id": ava,
                  "participated": True, "correct": True},
        )
        self.assertEqual(res.status_code, 400)
        self.assertIn("no Correct switch", res.get_json().get("error", ""))
        self.assertEqual(self._answers(), answers)
        for sid, before in ((ava, 2), (ben, 4)):
            ex.clear_cell_change(self.school, self.class_id, RUN, "item:syw", sid)
            self.assertEqual(self._official(sid), (before, 6))
        self.assertEqual(self._rows(), [])

    def test_ranking_cell_is_participated_only(self) -> None:
        """Ranking edits move participation by 1, never Score, and refuse Correct."""
        ava, ben = self.students
        self._add_item("item:rank", self.RANK, "ranking")
        self._answer(ben, "item:rank", {"order": ["b", "a", "c"]})
        answers = self._answers()
        rank = self._question("item:rank")
        self.assertEqual((rank["editable"], rank["has_correct"], rank["weight"]), (True, False, 1))
        payload = ex.explore_payload(self.school, self.class_id, RUN)
        cell = next(c for c in self._student(payload, ben)["cells"] if c["question_key"] == "item:rank")
        self.assertEqual(cell["answer"], "b > a > c")
        score = self._student(payload, ben)["score"]
        n0, of = self._official(ben)
        self._set("item:rank", ben, False)
        self.assertEqual(self._official(ben), (n0 - 1, of))
        self._set("item:rank", ava, True)
        self.assertEqual(self._official(ava)[0], 3)
        for sid in (ava, ben):
            with self.assertRaises(ex.ExploreError):
                self._set("item:rank", sid, True, correct=True)
        after = ex.explore_payload(self.school, self.class_id, RUN)
        self.assertEqual(self._student(after, ben)["score"], score)
        self.assertEqual(self._answers(), answers)
        ex.clear_cell_change(self.school, self.class_id, RUN, "item:rank", ben)
        ex.clear_cell_change(self.school, self.class_id, RUN, "item:rank", ava)
        self.assertEqual(self._official(ben), (n0, of))
        self.assertEqual(self._rows(), [])

    def test_cell_edits_never_move_the_denominator(self) -> None:
        """Offered stays 6 on every edit, even Participated on with no live responses."""
        ava, ben = self.students
        self._add_item("item:rank", self.RANK, "ranking")
        offered = self._official(ava)[1]
        for key in ("item:syw", "item:rank"):
            self._set(key, ava, True)
            self.assertEqual(self._official(ava)[1], offered)
            self._set(key, ben, False)
            self.assertEqual(self._official(ben)[1], offered)

    def test_formative_and_vote_stay_refused_by_flag_and_direct_write(self) -> None:
        """Formative stays on Approve & send; a vote MC stays record-only (MCK-618, MCK-608)."""
        self._add_item("item:form", self.FORMATIVE, "poll")
        self._add_item("item:vote", self.VOTE, "mc")
        client = self._teacher_client()
        for key in ("item:form", "item:vote"):
            self.assertFalse(self._question(key)["editable"], key)
            with self.assertRaises(ex.ExploreError):
                self._set(key, self.students[0], True)
            body = {"run_key": RUN, "question_key": key, "student_id": self.students[0],
                    "participated": True}
            res = client.post(f"/api/classes/{self.class_id}/lesson-slides/explore/cell", json=body)
            self.assertEqual(res.status_code, 400, key)
        self.assertEqual(self._rows(), [])

    def test_edit_writes_only_the_change_row(self) -> None:
        """No session_scores.points write (MCK-72), no answers rewrite, one count per edit."""
        ava = self.students[0]
        game = self.school.game
        def scores() -> list[tuple]:
            return [tuple(r) for r in game.conn.execute("SELECT * FROM session_scores ORDER BY rowid")]
        before_scores, before_answers = scores(), self._answers()
        self._set("item:syw", ava, True)
        self._set("item:syw", ava, True)
        self.assertEqual(scores(), before_scores)
        self.assertEqual(self._answers(), before_answers)
        self.assertEqual(len(self._rows()), 1)
        self.assertEqual(self._official(ava), (5, 6))

    def test_other_teacher_cannot_edit_and_students_never_see_edit_flags(self) -> None:
        """Owner-only route, read-only Class List grid, no Score or flags in student payloads."""
        client = self._teacher_client()
        base = f"/api/classes/{self.class_id}/lesson-slides/explore"
        body = {"run_key": RUN, "question_key": "item:syw", "student_id": self.students[0],
                "participated": True}
        self.school.register_staff("other@gmail.com")
        other = self.app.test_client()
        other.get("/auth/google?portal=staff")
        other.get("/auth/google/callback?email=other@gmail.com&name=O")
        code = self.school.get_user_by_email("other@gmail.com")["verification_code"]
        other.post("/verify-email", data={"code": code})
        self.assertEqual(other.post(f"{base}/cell", json=body).status_code, 403)
        self.assertEqual(client.post(f"{base}/cell", json=body).status_code, 200)
        self.assertEqual(other.delete(f"{base}/cell", json=body).status_code, 403)
        self.assertEqual(len(self._rows()), 1)
        dash = self.school.student_dashboard_payload(self.class_id, self.students[0])
        text = json.dumps(dash, default=str)
        for leak in ("editable", "live_earned", "changed_by", "participation_cell_changes"):
            self.assertNotIn(leak, text)

    def test_bulk_fills_a_missed_ranking_cell_and_syw_as_before(self) -> None:
        """Bulk full participation fills a missed Ranking cell the same way it fills Show Your Work."""
        ava, ben = self.students
        self._add_item("item:rank", self.RANK, "ranking")
        self._set("item:rank", ben, False)
        ex.give_full_participation(self.school, self.class_id, RUN, changed_by=None, student_ids=[ava, ben])
        rows = {(r[2], r[3]): r[4] for r in self._rows()}
        self.assertEqual(rows[("item:rank", ava)], 1)
        self.assertEqual(rows[("item:rank", ben)], 1)
        self.assertEqual(rows[("item:syw", ava)], 1)
        self.assertEqual(rows[("item:syw", ben)], 1)


    def test_most_engaged_syw_off_subtracts_the_weight(self) -> None:
        """Participated off on an answered 3-point board removes 3 from Most Engaged, not 0.

        Fails if celebration.py still reads cell["auto"] (read_run_cells stores
        the automatic score under "raw").
        """
        ben = self.students[1]
        self._answer(ben, "item:syw", {"text": "my board"})
        self.assertEqual(session_explore_points_delta(self.school, self.class_id, ben, RUN), 0.0)
        self._set("item:syw", ben, False)
        self.assertEqual(session_explore_points_delta(self.school, self.class_id, ben, RUN), -3.0)

    def test_most_engaged_syw_on_when_already_in_is_zero(self) -> None:
        """Participated on for a board the student already answered adds nothing.

        Fails if celebration.py still reads cell["auto"], which would add +3.
        """
        ben = self.students[1]
        self._answer(ben, "item:syw", {"text": "my board"})
        self._set("item:syw", ben, True)
        self.assertEqual(session_explore_points_delta(self.school, self.class_id, ben, RUN), 0.0)

    def test_most_engaged_correct_only_edit_on_an_answered_mc_is_zero(self) -> None:
        """A Correct-only change on an already-answered MC must not add a Most Engaged point.

        Fails if celebration.py still reads cell["auto"], which would add +1.
        """
        ava = self.students[0]
        self._set("item:mc", ava, True, correct=False)
        self.assertEqual(session_explore_points_delta(self.school, self.class_id, ava, RUN), 0.0)



class ModuleRollupTests(RealVsTestFlowTests):
    """The module report and gradebook column read changes through the shared read."""

    def test_change_counts_in_module_and_gradebook(self) -> None:
        run_key = self._end_run("M1", "C1", ended_iso="2026-10-28T14:30:00")
        ben = self.students[1]
        before = self.school.participation_student_module_answered(self.class_id, "M1", ben)
        qkey = self.school.conn.execute(
            "SELECT question_key FROM participation_items WHERE class_id = ? AND run_key = ?",
            (self.class_id, run_key),
        ).fetchone()[0]
        ex.set_cell_change(
            self.school, self.class_id, run_key, qkey, ben,
            participated=True, correct=None, changed_by=None,
        )
        after = self.school.participation_student_module_answered(self.class_id, "M1", ben)
        self.assertEqual(after, before + 1)
        grid = self.school.class_participation(self.class_id)
        row = next(r for r in grid["students"] if r["student_id"] == ben)
        self.assertEqual(row["modules"]["M1"]["answered"], after)

    def test_student_dashboard_shows_the_adjusted_count(self) -> None:
        """The student's 'this module' card counts the change, with no change details."""
        run_key = self._end_run("M1", "C1", ended_iso="2026-10-28T14:30:00")
        ben = self.students[1]
        before = self.school.student_dashboard_payload(self.class_id, ben)
        qkey = self.school.conn.execute(
            "SELECT question_key FROM participation_items WHERE class_id = ? AND run_key = ?",
            (self.class_id, run_key),
        ).fetchone()[0]
        ex.set_cell_change(
            self.school, self.class_id, run_key, qkey, ben,
            participated=True, correct=None, changed_by=int(self.teacher["id"]),
        )
        after = self.school.student_dashboard_payload(self.class_id, ben)
        self.assertEqual(before["this_module"]["answered"], 0)
        self.assertEqual(after["this_module"]["answered"], 1)
        self.assertEqual(after["individual_engagement"], "1/1")
        text = json.dumps(after, default=str)
        for leak in ("changed_by", "changed_at", "participation_cell_changes", '"changed"'):
            self.assertNotIn(leak, text)


if __name__ == "__main__":
    unittest.main()
