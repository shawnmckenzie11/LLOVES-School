#!/usr/bin/env python3
"""MCK-635: the teacher sets a point value at Publish.

The live card's pre-publish strip sends whole points 1–5. The server stamps
``points_set_at_publish`` (and ``live_points``) on this run's copy only. A
stamped question weighs the picked points everywhere, enters the class-level
offered denominator once someone has credit on it, and earned never goes
above offered. Questions without the marker keep the older rules.

Synthetic roster only. Assertions do not print names, emails, or PINs.
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

LMS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(LMS_DIR))
sys.path.insert(0, str(LMS_DIR.parent))
os.environ.pop("GOOGLE_CLIENT_ID", None)
os.environ.setdefault("ALLOW_DEV_VERIFICATION_CODE", "1")

import lesson_slides_explore as EX  # noqa: E402
from participation_weight import (  # noqa: E402
    POINTS_SET_AT_PUBLISH_KEY,
    item_participation_weight,
    publish_points_apply,
    published_points,
)
from test_engagement_report_mck65 import LoaderFixture  # noqa: E402

MC = {"type": "mc", "options": ["A", "B", "C", "D"], "correct_index": 0}


def _staff_key(n: int = 0) -> str:
    """Synthetic staff login. Not a real account."""
    return f"fixture-staff{n}" + "@" + "example.com"


class MarkerTests(unittest.TestCase):
    """The marker is the only thing that moves a weight."""

    def test_marker_reads_whole_points_one_to_five_only(self) -> None:
        """Bools, 0, 6, floats and text read as no marker; no points fallback."""
        for raw in (True, 0, 6, 2.5, "3", None):
            self.assertIsNone(published_points({POINTS_SET_AT_PUBLISH_KEY: raw}), raw)
        self.assertIsNone(published_points({"points": 4, "points_possible": 4, "live_points": 4}))
        self.assertEqual(published_points(json.dumps({POINTS_SET_AT_PUBLISH_KEY: 5})), 5)

    def test_marker_weighs_individual_types_and_never_group_or_vote(self) -> None:
        """SYW, Ranking, Poll, MC, Numeric take the pick; group and vote stay 0."""
        stamp = {POINTS_SET_AT_PUBLISH_KEY: 4, "live_points": 4}
        board = {"type": "poll", "answer_with": "board", **stamp}
        for kind, item in (("mc", stamp), ("numeric", stamp), ("rank", stamp), ("poll", stamp), ("share", board)):
            self.assertEqual(item_participation_weight(kind, item_json=item), 4, kind)
        self.assertEqual(
            item_participation_weight("share", publish_mode="group_shared", item_json=board), 0
        )
        vote = {"type": "mc", "vote_source": {"prompt_id": 1}, **stamp}
        self.assertEqual(item_participation_weight("mc", item_json=vote), 0)

    def test_picker_types(self) -> None:
        """Formative, team draw and vote MCs never take the picker."""
        self.assertTrue(publish_points_apply("mc", MC))
        self.assertTrue(publish_points_apply("poll", {"type": "poll", "answer_with": "board"}))
        self.assertFalse(
            publish_points_apply("poll", {"type": "poll", "answer_with": "board", "formative_item": True})
        )
        self.assertFalse(publish_points_apply("team_draw", {"type": "team_draw"}))
        self.assertFalse(publish_points_apply("mc", {**MC, "vote_source": {"prompt_id": 1}}))
        self.assertFalse(publish_points_apply("whiteboard", {"type": "whiteboard"}))


class PublishLiveTests(unittest.TestCase):
    """One real live class, two synthetic students, publishes through the route."""

    def setUp(self) -> None:
        from app import create_app

        logging.disable(logging.WARNING)
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.app = create_app(db_path=root / "l.sqlite", data_dir=root, testing=True)
        self.school = self.app.config["SCHOOL_DB"]
        self.client = self.app.test_client()
        self.school.activate_from_semester_json()
        self.teacher = self._login(self.client, 0)
        offering = self.school.assign_course(
            teacher_user_id=int(self.teacher["id"]), ontario_code="MCR3U"
        )
        created = self.client.post(
            "/api/staff/classes",
            json={"offering_id": int(offering["id"]), "days": "M/W/F", "time": "2:00pm",
                  "codenames": ["P1", "P2"]},
        )
        self.class_id = int(created.get_json()["class"]["id"])
        live = self.school.start_live_class_session(self.class_id, int(self.teacher["id"]))
        self.session_id = int(live["id"])
        self.client.post(
            f"/api/live-sessions/{self.session_id}/teacher-state",
            json={"live_module": "M1", "live_slot": "C2", "stage": "round"},
        )
        self.school.game.begin_game(self.class_id)
        self.ids: list[int] = []
        for codename in ("P1", "P2"):
            row = self.school.game.find_student_by_codename(self.class_id, codename)
            self.ids.append(int(row["id"]))
            self.school.join_live_class_session(self.session_id, int(row["id"]), codename=codename)

    def tearDown(self) -> None:
        logging.disable(logging.NOTSET)
        self.school.close()
        self.tmp.cleanup()

    def _login(self, client, n: int) -> dict:
        staff = _staff_key(n)
        row = self.school.register_staff(staff)
        client.get("/auth/google?portal=staff")
        client.get(f"/auth/google/callback?email={staff}&name=T")
        code = self.school.get_user_by_email(staff)["verification_code"]
        client.post("/verify-email", data={"code": code})
        return row

    def _add(self, text: str, body: dict) -> dict:
        posted = self.client.post(
            f"/api/staff/class/{self.class_id}/live-lessons/M1/C2/add-question",
            json={"text": text, "page_number": 1, "stage": "round", "save_to_bank": False, **body},
        )
        self.assertLess(posted.status_code, 400, posted.get_json())
        self.school.ensure_live_session_items(self.session_id)
        return self._item(text)

    def _item(self, text: str) -> dict:
        for row in self.school.list_live_session_items(self.session_id):
            if str((row.get("item") or {}).get("text") or "") == text:
                return row
        self.fail("question missing")
        return {}

    def _publish(self, item: dict, points, client=None):
        return (client or self.client).post(
            f"/api/live-sessions/{self.session_id}/items/{int(item['id'])}/publish",
            json={"publish_mode": "individual", "points": points},
        )

    def _chip(self, sid: int) -> str:
        payload = {"me": {}}
        self.school.apply_student_live_engagement(payload, self.session_id, self.class_id, sid)
        return str(payload["me"]["engagement"])

    def _scores(self) -> list[tuple]:
        game = self.school.game
        with game._lock:
            return [tuple(r) for r in game.conn.execute("SELECT * FROM session_scores ORDER BY rowid")]

    def _pin_session_scores(self) -> None:
        """Keep a session_scores row so a points write at End would be visible."""
        if self._scores():
            return
        game = self.school.game
        with game._lock:
            sess = game.conn.execute("SELECT id FROM sessions ORDER BY id DESC LIMIT 1").fetchone()
            if sess is None:
                self.fail("no game session to pin scores on")
            game.conn.execute(
                "INSERT INTO session_scores (session_id, student_id, present, points) VALUES (?, ?, 1, 0)",
                (int(sess["id"]), int(self.ids[0])),
            )
            game.conn.commit()
        self.assertTrue(self._scores())

    def _participation_counts(self) -> tuple[int, int]:
        with self.school._lock:
            items = int(self.school.conn.execute(
                "SELECT COUNT(*) AS n FROM participation_items WHERE class_id = ?",
                (self.class_id,),
            ).fetchone()["n"])
            answers = int(self.school.conn.execute(
                "SELECT COUNT(*) AS n FROM participation_answers WHERE class_id = ?",
                (self.class_id,),
            ).fetchone()["n"])
        return items, answers

    def _run_key(self) -> str:
        with self.school._lock:
            row = self.school.conn.execute(
                "SELECT run_key FROM participation_items WHERE class_id = ? LIMIT 1",
                (self.class_id,),
            ).fetchone()
        self.assertIsNotNone(row)
        return str(row["run_key"])

    def test_publish_stamps_the_run_copy_and_survives_a_deck_refresh(self) -> None:
        """Points 3 lands on item_json, the prompt payload and the push card."""
        item = self._add("Stamp", MC)
        published = self._publish(item, 3)
        self.assertEqual(published.status_code, 200, published.get_json())
        self.school.ensure_live_session_items(self.session_id)
        body = self._item("Stamp")["item"]
        self.assertEqual((body[POINTS_SET_AT_PUBLISH_KEY], body["live_points"]), (3, 3))
        with self.school._lock:
            raw = self.school.conn.execute(
                "SELECT payload FROM live_session_prompts WHERE id = ?",
                (int(self._item("Stamp")["prompt_id"]),),
            ).fetchone()["payload"]
        self.assertEqual(json.loads(raw)[POINTS_SET_AT_PUBLISH_KEY], 3)
        card = self.school.public_push_card(self._item("Stamp"))
        self.assertEqual(card[POINTS_SET_AT_PUBLISH_KEY], 3)

    def test_points_outside_one_to_five_are_refused_and_nothing_publishes(self) -> None:
        """0, 6, 2.5, text and true get a 400; the item stays inactive and unstamped."""
        item = self._add("Clamp", MC)
        for raw in (0, 6, 2.5, "x", True):
            res = self._publish(item, raw)
            self.assertEqual(res.status_code, 400, raw)
            self.assertIn("whole number from 1 to 5", res.get_json()["error"])
        row = self._item("Clamp")
        self.assertEqual(row["status"], "inactive")
        self.assertNotIn(POINTS_SET_AT_PUBLISH_KEY, row["item"])

    def test_another_teacher_cannot_publish_or_stamp(self) -> None:
        """Authz stays on _active_owned_live_session: 403 and no marker."""
        item = self._add("Owner", MC)
        other = self.app.test_client()
        self._login(other, 1)
        res = self._publish(item, 4, client=other)
        self.assertEqual(res.status_code, 403)
        self.assertNotIn(POINTS_SET_AT_PUBLISH_KEY, self._item("Owner")["item"])

    def test_offer_and_answer_carry_the_picked_worth_on_the_chip(self) -> None:
        """A 3-point MC and a 2-point MC: the answerer reads 3/5, the other 0/5."""
        answered = self._add("Answered", MC)
        unanswered = self._add("Unanswered", MC)
        self._publish(answered, 3)
        self._publish(unanswered, 2)
        prompt_id = int(self._item("Answered")["prompt_id"])
        self.school.submit_live_prompt_response(prompt_id, self.ids[0], {"choice": "A"})
        self.assertEqual((self._chip(self.ids[0]), self._chip(self.ids[1])), ("3/5", "0/5"))

    def test_formative_keeps_its_own_points(self) -> None:
        """Points sent with a Formative publish are ignored."""
        item = self._add("Formative", {"type": "poll", "answer_with": "board",
                                       "live_points": 2, "formative_item": True})
        res = self._publish(item, 5)
        self.assertEqual(res.status_code, 200, res.get_json())
        body = self._item("Formative")["item"]
        self.assertNotIn(POINTS_SET_AT_PUBLISH_KEY, body)
        self.assertEqual(float(body["live_points"]), 2.0)

    def test_group_publish_and_reopen_never_stamp(self) -> None:
        """Only a first, individual publish stamps."""
        item = self._add("Group", MC)
        self.assertIsNone(self.school._publish_points_pick(item, "group_submit", 4))
        self.assertIsNone(self.school._publish_points_pick({**item, "status": "closed"}, "individual", 4))
        self.assertEqual(self.school._publish_points_pick(item, "individual", "4"), 4)

    def test_reopened_board_keeps_its_first_points(self) -> None:
        """A closed board republished with another pick keeps the first one."""
        item = self._add("Board", {"type": "poll", "answer_with": "board"})
        self._publish(item, 4)
        self.client.post(f"/api/live-sessions/{self.session_id}/items/{int(item['id'])}/close", json={})
        res = self._publish(item, 1)
        self.assertEqual(res.status_code, 200, res.get_json())
        self.assertEqual(self._item("Board")["item"][POINTS_SET_AT_PUBLISH_KEY], 4)

    def test_untouched_zero_point_syw_stays_practice(self) -> None:
        """An old 0-point Show Your Work board published with no pick stays Practice."""
        board = {"type": "poll", "answer_with": "board", "live_points": 0}
        item = self._add("Practice", board)
        res = self.client.post(
            f"/api/live-sessions/{self.session_id}/items/{int(item['id'])}/publish",
            json={"publish_mode": "individual"},
        )
        self.assertEqual(res.status_code, 200, res.get_json())
        body = self._item("Practice")["item"]
        self.assertNotIn(POINTS_SET_AT_PUBLISH_KEY, body)
        self.assertNotIn("board_worth_floor", body)
        self.assertEqual(float(body["live_points"]), 0.0)
        self.assertEqual(item_participation_weight("poll", item_json=body), 0)
        picked = self._add("Now four", board)
        stamped = self._publish(picked, 4)
        self.assertEqual(stamped.status_code, 200, stamped.get_json())
        body = self._item("Now four")["item"]
        self.assertEqual((body[POINTS_SET_AT_PUBLISH_KEY], int(body["live_points"])), (4, 4))
        self.assertEqual(item_participation_weight("poll", item_json=body), 4)

    def test_end_and_explore_never_write_session_points(self) -> None:
        """MCK-72: End captures once and never writes session_scores.points."""
        item = self._add("Ended", MC)
        self._publish(item, 3)
        self.school.submit_live_prompt_response(
            int(self._item("Ended")["prompt_id"]), self.ids[0], {"choice": "A"}
        )
        self._pin_session_scores()
        before = self._scores()
        self.school.end_live_class_session(self.session_id, record_participation=True)
        self.assertEqual(self._scores(), before)
        first = self._participation_counts()
        self.assertEqual(first[0], 1)
        self.assertEqual(first[1], 1)
        self.school.end_live_class_session(self.session_id, record_participation=True)
        self.assertEqual(self._scores(), before)
        self.assertEqual(self._participation_counts(), first)
        run = self._run_key()
        with self.school._lock:
            key = self.school.conn.execute(
                "SELECT question_key FROM participation_items WHERE class_id = ?",
                (self.class_id,),
            ).fetchone()["question_key"]
        with self.app.app_context():
            EX.set_cell_change(
                self.school, self.class_id, run, key, self.ids[1],
                participated=True, correct=None, changed_by=int(self.teacher["id"]),
            )
        self.assertEqual(self._scores(), before)

    def test_quit_saves_nothing(self) -> None:
        """Quit drops the live run and writes no participation or session_scores.points."""
        item = self._add("Quit", MC)
        self._publish(item, 3)
        self.school.submit_live_prompt_response(
            int(self._item("Quit")["prompt_id"]), self.ids[0], {"choice": "A"}
        )
        self._pin_session_scores()
        before = self._scores()
        self.school.wipe_live_sessions_for_class(
            self.class_id, session_ids=[self.session_id], purge_kept=True
        )
        self.assertEqual(self._participation_counts(), (0, 0))
        self.assertEqual(self._scores(), before)

    def test_earned_never_exceeds_offered_on_the_real_chip_path(self) -> None:
        """Official chip path (not mocked off): earned stays <= offered after End and Explore."""
        self._add("Answered", MC)
        self._add("Unanswered", MC)
        self._publish(self._item("Answered"), 5)
        self._publish(self._item("Unanswered"), 4)
        self.school.submit_live_prompt_response(
            int(self._item("Answered")["prompt_id"]), self.ids[0], {"choice": "A"}
        )
        self.assertEqual((self._chip(self.ids[0]), self._chip(self.ids[1])), ("5/9", "0/9"))
        self.school.end_live_class_session(self.session_id, record_participation=True)
        run = self._run_key()
        with self.app.app_context():
            for sid in self.ids:
                earned, offered = EX.official_run_participation(
                    self.school, self.class_id, run, sid
                )
                self.assertLessEqual(earned, offered, sid)
                self.assertIsNotNone(
                    EX.run_chip_participation_totals(self.school, self.class_id, run, sid)
                )
        with self.school._lock:
            rows = list(self.school.conn.execute(
                "SELECT question_key, item_json FROM participation_items WHERE class_id = ?",
                (self.class_id,),
            ))
        unanswered_key = next(
            str(r["question_key"]) for r in rows if "Unanswered" in str(r["item_json"] or "")
        )
        with self.app.app_context():
            EX.set_cell_change(
                self.school, self.class_id, run, unanswered_key, self.ids[1],
                participated=True, correct=None, changed_by=int(self.teacher["id"]),
            )
            for sid in self.ids:
                earned, offered = EX.official_run_participation(
                    self.school, self.class_id, run, sid
                )
                self.assertLessEqual(earned, offered, sid)


class OfferedTests(LoaderFixture, unittest.TestCase):
    """Report path on the MCK-65 seeded run: one class-level offered function."""

    KEY = "item:pts"

    def setUp(self) -> None:
        super().setUp()
        self._run_row(self.run_a)
        # Same column link the MCK-634 fixture adds, so M1 C1 reads run A.
        self._sql(
            "INSERT INTO catchup_links (token, class_id, run_key, live_module, live_slot, "
            "created_at, updated_at) VALUES ('tok635', ?, ?, 'M1', 'C1', ?, ?)",
            (self.cid, self.run_a, "2026-12-01T15:00:00", "2026-12-01T15:00:00"),
        )

    def _stamped(self, points: int = 3, **extra) -> None:
        self._item(self.run_a, self.KEY, "mc",
                   {**MC, "text": "Picked", "live_points": points,
                    POINTS_SET_AT_PUBLISH_KEY: points, **extra})

    def _set(self, student: int, on: bool | None) -> None:
        if on is None:
            EX.clear_cell_change(self.school, self.cid, self.run_a, self.KEY, student)
            return
        EX.set_cell_change(self.school, self.cid, self.run_a, self.KEY, student,
                           participated=on, correct=None, changed_by=int(self.teacher["id"]))

    def _offered(self) -> int:
        return self.school.participation_run_offered(
            self.cid, self.run_a, include_individual=True, include_group=False
        )

    def _official(self, student: int) -> tuple[float, int]:
        return EX.official_run_participation(self.school, self.cid, self.run_a, student)

    def _students(self) -> list[int]:
        return [int(s["student_id"]) for s in EX.run_students(self.school, self.cid, self.run_a)]

    def test_unanswered_stamped_item_enters_offered_only_with_credit(self) -> None:
        """No credit: not offered. Explore on: +3 offered for the class. Undo: back."""
        base = self._offered()
        self._stamped(3)
        self.assertEqual(self._offered(), base)
        self._set(self.aspen, True)
        self.assertEqual(self._offered(), base + 3)
        self._set(self.aspen, None)
        self.assertEqual(self._offered(), base)

    def test_explore_toggle_off_does_not_add_offered(self) -> None:
        """An Explore off edit on an unanswered stamped item does not move offered."""
        base = self._offered()
        self._stamped(3)
        self._set(self.aspen, False)
        self.assertEqual(self._offered(), base)

    def test_catchup_credit_on_a_marked_item_enters_offered(self) -> None:
        """A catch-up answer on an unanswered stamped item adds it to offered once."""
        base = self._offered()
        self._stamped(3)
        self._answer(self.run_a, self.KEY, self.cedar, "catchup", "2026-12-02T15:00:00")
        self.assertEqual(self._offered(), base + 3)
        self._answer(self.run_a, self.KEY, self.birch, "catchup", "2026-12-02T16:00:00")
        self.assertEqual(self._offered(), base + 3)

    def test_unmarked_item_keeps_the_611_rule(self) -> None:
        """Without a valid marker an Explore edit still never moves offered.

        A marker that is not a whole number 1–5 (here the text "3") counts
        as no marker.
        """
        base = self._offered()
        self._item(self.run_a, self.KEY, "poll",
                   {"type": "poll", "answer_with": "board", "live_points": 3, "text": "Old",
                    POINTS_SET_AT_PUBLISH_KEY: "3"})
        self._set(self.aspen, True)
        self.assertEqual(self._offered(), base)

    def test_earned_never_exceeds_offered_for_a_stamped_item(self) -> None:
        """Explore on, a catch-up answer and a live answer all keep earned <= offered."""
        self._stamped(3)
        with unittest.mock.patch.object(EX, "run_chip_participation_totals", return_value=None):
            for step in ("explore", "catchup", "live"):
                if step == "explore":
                    self._set(self.aspen, True)
                elif step == "catchup":
                    self._answer(self.run_a, self.KEY, self.cedar, "catchup", "2026-12-02T15:00:00")
                else:
                    self._answer(self.run_a, self.KEY, self.birch, "live", "2026-12-01T15:01:00")
                for sid in self._students():
                    earned, offered = self._official(sid)
                    self.assertLessEqual(earned, offered, (step, sid))

    def _weekly(self, sid: int) -> tuple[float, int]:
        row = self._report(sid)["quick"]["individual"]["official"]
        return float(row["answered"]), int(row["offered"])

    def _official_week(self, sid: int) -> tuple[float, int]:
        """Sum of official_run_participation over the three in-week runs."""
        total_e, total_o = 0.0, 0
        for run in (self.run_a, self.run_b, self.run_e):
            e, o = EX.official_run_participation(self.school, self.cid, run, sid)
            total_e += e
            total_o += o
        return total_e, total_o

    def test_weekly_report_matches_official_on_the_report_path(self) -> None:
        """ERTA parity with no chip: weekly equals official; an edit moves both by the weight."""
        self._stamped(4)
        with unittest.mock.patch.object(EX, "run_chip_participation_totals", return_value=None):
            before = self._weekly(self.aspen)
            self.assertEqual(before, self._official_week(self.aspen))
            self._set(self.aspen, True)
            after = self._weekly(self.aspen)
            self.assertEqual(after, self._official_week(self.aspen))
        self.assertEqual((after[0] - before[0], after[1] - before[1]), (4.0, 4))

    def test_weekly_report_matches_official_on_the_chip_path(self) -> None:
        """ERTA parity with the real chip, for every student, before and after an edit."""
        self._stamped(2)
        for sid in (self.aspen, self.birch, self.cedar):
            self.assertEqual(self._weekly(sid), self._official_week(sid), sid)
        self._set(self.birch, True)
        for sid in (self.aspen, self.birch, self.cedar):
            self.assertEqual(self._weekly(sid), self._official_week(sid), sid)

    def test_module_total_counts_the_stamped_weight_once(self) -> None:
        """Module card: Explore on adds the picked 3 to answered and offered."""
        self._stamped(3)
        grid = lambda: next(  # noqa: E731
            r for r in self.school.class_participation(self.cid)["students"]
            if r["student_id"] == self.aspen
        )["modules"]["M1"]
        before = grid()
        self._set(self.aspen, True)
        after = grid()
        self.assertEqual(
            (after["answered"] - before["answered"], after["offered"] - before["offered"]), (3, 3)
        )


class ClientTests(unittest.TestCase):
    """Node checks for the strip control and the phone chip."""

    def test_publish_points_module(self) -> None:
        proc = subprocess.run(
            ["node", str(LMS_DIR / "static" / "publish_points.test.mjs")],
            cwd=str(LMS_DIR), capture_output=True, text=True, check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)

    def test_publish_sends_points_only_for_individual(self) -> None:
        js = (LMS_DIR / "static" / "staff_ap.js").read_text(encoding="utf-8")
        block = js.split("async function publishLifecycleItem(")[1].split("\nasync function ")[0]
        self.assertIn("selectedPublishPoints(liveItemId)", block)
        self.assertIn('points && publishMode === "individual"', block)


if __name__ == "__main__":
    unittest.main()
