#!/usr/bin/env python3
"""MCK-618: the Formative question type.

Synthetic roster only. Assertions do not print names, emails, or codes.
"""

from __future__ import annotations

import json
import logging
import os
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path

LMS_DIR = Path(__file__).resolve().parent
REPO_ROOT = LMS_DIR.parent
sys.path.insert(0, str(LMS_DIR))
sys.path.insert(0, str(REPO_ROOT))

os.environ.pop("GOOGLE_CLIENT_ID", None)
os.environ.setdefault("ALLOW_DEV_VERIFICATION_CODE", "1")

import formative_item  # noqa: E402
from formative_item import (  # noqa: E402
    Draft,
    build_draft,
    clamp_award,
    parse_points,
    scrub_text,
    store_draft,
)
from student_live_build_cache import get_memoized_live_session_row  # noqa: E402

SECRET = "BOTDRAFT-7f3a"


def _stroke(stroke_id: str) -> list[dict]:
    """One short stroke inside the unit square."""
    return [
        {"type": "stroke_add", "id": stroke_id, "points": [[0.2, 0.2], [0.4, 0.5]]},
        {"type": "stroke_end", "id": stroke_id},
    ]


def _staff_key() -> str:
    """Synthetic staff login. Not a real account."""
    return "fixture-staff" + "@" + "example.com"


class PointsAndScrubTests(unittest.TestCase):
    """Pure helpers: points, clamping, scrubbing, the kill switch."""

    def test_points_are_whole_numbers_one_to_five(self) -> None:
        """1..5 pass. 0, 6, decimals, 1e1 and junk raise. Spaces around a digit are OK."""
        for good, want in ((1, 1), ("5", 5), (3.0, 3), (" 2 ", 2)):
            self.assertEqual(parse_points(good), want)
        for bad in (0, 6, 2.5, "2.5", "x", "", None, True, False, -1, "1e1"):
            with self.assertRaises(ValueError):
                parse_points(bad)

    def test_award_rejects_out_of_range_and_junk(self) -> None:
        """Earned must be a whole number in 0..possible; nothing is clamped."""
        self.assertEqual(clamp_award(0, 3), 0)
        self.assertEqual(clamp_award(3, 3), 3)
        self.assertEqual(clamp_award(" 2 ", 3), 2)
        for bad in (9, -1, -2, 1.5, "1e1", "x", "", None, True, False):
            with self.assertRaises(ValueError):
                clamp_award(bad, 3)

    def test_scrub_strips_names_emails_and_phones(self) -> None:
        """The bot never sees a roster name, email, or phone number."""
        out = scrub_text("Pat here, pat@example.com, 416 555 0199, Patty", ["Pat"])
        self.assertNotIn("Pat ", out)
        self.assertNotIn("example.com", out)
        self.assertNotIn("555", out)
        self.assertIn("Patty", out)

    def test_kill_switch_and_failing_bot_give_no_draft(self) -> None:
        """LLOVES_FORMATIVE_BOT=0 or a bot that raises leaves the teacher writing."""

        class Broken:
            def draft(self, request):  # noqa: D401 - test double
                raise RuntimeError("down")

        saved = formative_item.DRAFTER
        try:
            formative_item.DRAFTER = Broken()
            self.assertIsNone(
                build_draft(handle="Student 1", question="q", answer_text="", names=[], possible=3)
            )
        finally:
            formative_item.DRAFTER = saved
        os.environ["LLOVES_FORMATIVE_BOT"] = "0"
        try:
            self.assertIsNone(
                build_draft(handle="Student 1", question="q", answer_text="", names=[], possible=3)
            )
        finally:
            os.environ.pop("LLOVES_FORMATIVE_BOT", None)
        got = build_draft(handle="Student 1", question="q", answer_text="", names=[], possible=3)
        self.assertEqual(got, Draft(text="", points=3))


class _LiveBase(unittest.TestCase):
    """A real (non-test) live class with synthetic students. No tests here."""

    CODENAMES: tuple[str, ...] = ("P1", "P2")

    def setUp(self) -> None:
        """One staff fixture, ``CODENAMES`` students, a real live class on M1 C2."""
        from app import create_app

        logging.disable(logging.WARNING)
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.app = create_app(db_path=root / "lloves.sqlite", data_dir=root, testing=True)
        self.school = self.app.config["SCHOOL_DB"]
        self.client = self.app.test_client()
        self.school.activate_from_semester_json()
        staff = _staff_key()
        self.teacher = self.school.register_staff(staff)
        offering = self.school.assign_course(
            teacher_user_id=int(self.teacher["id"]), ontario_code="MCR3U"
        )
        self.client.get("/auth/google?portal=staff")
        self.client.get(f"/auth/google/callback?email={staff}&name=T")
        code = self.school.get_user_by_email(staff)["verification_code"]
        self.client.post("/verify-email", data={"code": code})
        created = self.client.post(
            "/api/staff/classes",
            json={
                "offering_id": int(offering["id"]),
                "days": "M/W/F",
                "time": "2:00pm",
                "codenames": list(self.CODENAMES),
            },
        )
        self.class_id = int(created.get_json()["class"]["id"])
        live = self.school.start_live_class_session(self.class_id, int(self.teacher["id"]))
        self.session_id = int(live["id"])
        self.client.post(
            f"/api/live-sessions/{self.session_id}/teacher-state",
            json={"live_module": "M1", "live_slot": "C2", "stage": "round"},
        )
        self.school.game.begin_game(self.class_id)
        self.ids = []
        for codename in self.CODENAMES:
            row = self.school.game.find_student_by_codename(self.class_id, codename)
            self.ids.append(int(row["id"]))
            self.school.join_live_class_session(self.session_id, int(row["id"]), codename=codename)

    def tearDown(self) -> None:
        """Close the temp database."""
        logging.disable(logging.NOTSET)
        self.school.close()
        self.tmp.cleanup()

    # helpers ---------------------------------------------------------------

    def _post_add(self, text: str, points, *, formative: bool = True, save_to_bank: bool = False):
        """POST Add New for a Show Your Work board, Formative or not."""
        body = {
            "type": "poll",
            "text": text,
            "page_number": 1,
            "stage": "round",
            "answer_with": "board",
            "save_to_bank": save_to_bank,
            "live_points": points,
        }
        if formative:
            body["formative_item"] = True
        return self.client.post(
            f"/api/staff/class/{self.class_id}/live-lessons/M1/C2/add-question", json=body
        )

    def _add(self, text: str, points: int = 3, *, formative: bool = True) -> dict:
        """Add and publish one question. Returns its lifecycle row."""
        posted = self._post_add(text, points, formative=formative)
        self.assertLess(posted.status_code, 400, posted.get_json())
        self.school.ensure_live_session_items(self.session_id)
        item = self._item(text)
        self.school.publish_live_session_item(
            self.session_id, int(item["id"]), publish_mode="individual"
        )
        return self._item(text)

    def _item(self, text: str) -> dict:
        """Lifecycle row whose stem is ``text``."""
        for row in self.school.list_live_session_items(self.session_id):
            body = row.get("item") if isinstance(row.get("item"), dict) else {}
            if str(body.get("text") or "") == text:
                return row
        self.fail("question missing")
        return {}

    def _engagement(self, student_id: int) -> str:
        """Live card fraction for one roster id."""
        payload = {"me": {}}
        self.school.apply_student_live_engagement(
            payload, self.session_id, self.class_id, student_id
        )
        return str(payload["me"]["engagement"])

    def _approve(self, item: dict, student_id: int, text: str, points):
        """Teacher Approve & send for one student."""
        return self.client.post(
            f"/api/live-sessions/{self.session_id}/questions/{int(item['prompt_id'])}"
            f"/boards/solo:{student_id}/formative-approve",
            json={"text": text, "points": points},
        )

    def _qkey(self, item: dict) -> str:
        """Participation key for a lifecycle row."""
        return f"item:{item['placement_key']}"

    def _end(self) -> None:
        """End and save, like a real class."""
        self.school.end_live_class_session(self.session_id, record_participation=True)

    def _token(self) -> str:
        """Real catch-up token for this class. Not printed."""
        with self.school._lock:
            row = self.school.conn.execute(
                "SELECT token FROM catchup_links WHERE class_id = ? AND COALESCE(is_test, 0) = 0",
                (self.class_id,),
            ).fetchone()
        self.assertIsNotNone(row, "catch-up link missing")
        return str(row["token"])



class FormativeLiveTests(_LiveBase):
    """Formative behaviour with two synthetic students."""

    def test_add_validates_points_and_stores_the_flag(self) -> None:
        """0, 6, 2.5 and junk are 400. A good value is stored, individual only."""
        for bad in (0, 6, 2.5, "x", "1e1", True, False, None):
            got = self._post_add(f"Bad {bad}", bad)
            self.assertEqual(got.status_code, 400, bad)
        missing = {
            "type": "poll",
            "text": "Missing max",
            "page_number": 1,
            "stage": "round",
            "answer_with": "board",
            "formative_item": True,
        }
        got = self.client.post(
            f"/api/staff/class/{self.class_id}/live-lessons/M1/C2/add-question",
            json=missing,
        )
        self.assertEqual(got.status_code, 400, got.get_json())
        spaced = self._post_add("Spaced two", " 2 ")
        self.assertLess(spaced.status_code, 400, spaced.get_json())
        item = self._add("Good", 4)
        body = item["item"]
        self.assertTrue(body["formative_item"])
        self.assertEqual(body["answer_with"], "board")
        self.assertEqual(int(body["live_points"]), 4)
        self.assertEqual(body["publish_modes"], ["individual"])

    def test_points_count_only_after_approval(self) -> None:
        """A stroke is 0/N. Approve sets earned in range; out of range is 400. Possible stays."""
        item = self._add("Show it", 3)
        pid = int(item["prompt_id"])
        self.assertEqual(self._engagement(self.ids[0]), "0/3")
        self.school.append_question_board_ops(self.session_id, pid, self.ids[0], _stroke("a"))
        self.assertEqual(self._engagement(self.ids[0]), "0/3")
        state = self.school.student_live_items_payload(self.session_id, self.ids[0])
        card = next(q for q in state["active_questions"] if int(q["prompt"]["id"]) == pid)
        self.assertEqual(card["formative"]["state"], "waiting")
        self.assertEqual(card["formative"]["possible"], 3)
        ok = self._approve(item, self.ids[0], "Nice slope.", 2)
        self.assertEqual(ok.status_code, 200, ok.get_json())
        self.assertEqual(self._engagement(self.ids[0]), "2/3")
        too_high = self._approve(item, self.ids[0], "Nice slope.", 9)
        self.assertEqual(too_high.status_code, 400)
        self.assertEqual(self._engagement(self.ids[0]), "2/3")
        sci = self._approve(item, self.ids[0], "Nice slope.", "1e1")
        self.assertEqual(sci.status_code, 400)
        self.assertEqual(self._engagement(self.ids[0]), "2/3")
        for bad in (True, False, None):
            got = self._approve(item, self.ids[0], "Nice slope.", bad)
            self.assertEqual(got.status_code, 400, bad)
        self.assertEqual(self._engagement(self.ids[0]), "2/3")
        self._approve(item, self.ids[0], "Check step 2.", 1)
        self.assertEqual(self._engagement(self.ids[0]), "1/3")
        self.assertEqual(self._engagement(self.ids[1]), "0/3")
        unanswered = self._approve(item, self.ids[1], "x", 1)
        self.assertEqual(unanswered.status_code, 400)
        step = self.client.post(
            f"/api/live-sessions/{self.session_id}/questions/{pid}/participation",
            json={"student_id": self.ids[0], "delta": 1},
        )
        self.assertEqual(step.status_code, 400)
        self.assertEqual(self._engagement(self.ids[0]), "1/3")
        state = self.school.student_live_items_payload(self.session_id, self.ids[0])
        card = next(q for q in state["active_questions"] if int(q["prompt"]["id"]) == pid)
        self.assertEqual(card["formative"], {"state": "approved", "earned": 1, "possible": 3})
        self.assertEqual(card["board_feedback"], "Check step 2.")

    def test_draft_never_reaches_a_student(self) -> None:
        """A stored draft is absent from live state, catch-up data and HTML."""
        item = self._add("Secret", 2)
        pid = int(item["prompt_id"])
        self.school.append_question_board_ops(self.session_id, pid, self.ids[0], _stroke("s"))
        store_draft(
            self.school,
            class_id=self.class_id,
            session_id=self.session_id,
            question_key=self._qkey(item),
            student_id=self.ids[0],
            possible=2,
            draft=Draft(text=SECRET, points=1),
        )
        review = self.client.get(
            f"/api/live-sessions/{self.session_id}/questions/{pid}/formative-review"
        ).get_json()
        self.assertEqual(review["boards"][f"solo:{self.ids[0]}"]["draft_text"], SECRET)
        state = self.school.student_live_items_payload(self.session_id, self.ids[0])
        self.assertNotIn(SECRET, json.dumps(state))
        board = self.school.read_student_question_board(self.session_id, pid, self.ids[0])
        self.assertNotIn(SECRET, json.dumps(board))
        self._end()
        token = self._token()
        cards = self.school.catchup_questions(token, self.ids[0])
        self.assertNotIn(SECRET, json.dumps(cards))
        page = self.app.test_client().get(f"/catchup/{token}")
        self.assertNotIn(SECRET, page.get_data(as_text=True))

    def test_catchup_offers_formative_with_no_live_answers(self) -> None:
        """Published, nobody answers, End: a catch-up link on the Formative tab, in the denominator."""
        item = self._add("Nobody", 3)
        self._end()
        token = self._token()
        cards = self.school.catchup_questions(token, self.ids[0])
        mine = [c for c in cards if c["question_key"] == self._qkey(item)]
        self.assertEqual(len(mine), 1)
        self.assertEqual(mine[0]["category"], "formative")
        self.assertEqual(mine[0]["formative"], {"state": "unanswered"})
        with self.school._lock:
            run_key = self.school.conn.execute(
                "SELECT run_key FROM live_class_sessions WHERE id = ?", (self.session_id,)
            ).fetchone()["run_key"]
        keys = self.school.participation_run_live_answered_keys(self.class_id, run_key)
        self.assertIn(self._qkey(item), keys)

    def test_catchup_submit_waits_then_approval_counts(self) -> None:
        """A catch-up submit is pending at 0. Lesson approve lifts earned, never possible."""
        item = self._add("Later", 3)
        self._end()
        token = self._token()
        card = next(
            c for c in self.school.catchup_questions(token, self.ids[1])
            if c["question_key"] == self._qkey(item)
        )
        run_key = self.school.get_catchup_link(token)["run_key"]
        from question_board import catchup_run_key

        copy_run = catchup_run_key(run_key, card["item_id"])
        self.school.append_catchup_board_ops(token, self.ids[1], card["item_id"], _stroke("c"))
        sent = self.school.submit_catchup_board(token, self.ids[1], card["item_id"], "x = 3")
        self.assertTrue(sent["ok"])
        again = self.school.catchup_questions(token, self.ids[1])
        mine = next(c for c in again if c["question_key"] == self._qkey(item))
        self.assertEqual(mine["formative"]["state"], "waiting")
        with self.school._lock:
            credit = self.school.conn.execute(
                "SELECT worth, completed, delta FROM board_poll_credit WHERE prompt_id = ?",
                (-int(card["item_id"]),),
            ).fetchone()
        self.assertEqual((credit["worth"], credit["completed"], credit["delta"]), (3, 1, -3))
        rv = self.client.post(
            f"/api/classes/{self.class_id}/lesson-slides/formative-review",
            json={
                "run_key": run_key,
                "question_key": self._qkey(item),
                "board_key": f"{copy_run}|solo:{self.ids[1]}",
                "text": "Good.",
                "points": 2,
            },
        )
        self.assertEqual(rv.status_code, 200, rv.get_json())
        mine = next(
            c for c in self.school.catchup_questions(token, self.ids[1])
            if c["question_key"] == self._qkey(item)
        )
        self.assertEqual(mine["formative"]["state"], "approved")
        self.assertEqual(mine["formative"]["earned"], 2)
        self.assertEqual(mine["board_feedback"], "Good.")

    def test_slow_bot_does_not_block_review(self) -> None:
        """Drafting runs in a thread. A 2s bot leaves the review read fast."""

        class Slow:
            def draft(self, request):  # noqa: D401 - test double
                time.sleep(2)
                return Draft(text="ok", points=request.points_possible)

        item = self._add("Slow", 2)
        pid = int(item["prompt_id"])
        self.school.append_question_board_ops(self.session_id, pid, self.ids[0], _stroke("z"))
        saved = formative_item.DRAFTER
        formative_item.DRAFTER = Slow()
        try:
            started = time.monotonic()
            got = self.client.get(
                f"/api/live-sessions/{self.session_id}/questions/{pid}/formative-review"
            )
            self.assertLess(time.monotonic() - started, 1.0)
            self.assertEqual(got.get_json()["boards"][f"solo:{self.ids[0]}"]["state"], "none")
            started = time.monotonic()
            self.school.student_live_items_payload(self.session_id, self.ids[1])
            self.assertLess(time.monotonic() - started, 1.0)
        finally:
            time.sleep(2.2)
            formative_item.DRAFTER = saved

    def test_delete_student_purges_feedback_and_old_drafts_expire(self) -> None:
        """Roster delete removes rows. Untouched drafts go after 30 days."""
        item = self._add("Purge", 2)
        for sid in self.ids:
            store_draft(
                self.school,
                class_id=self.class_id,
                session_id=self.session_id,
                question_key=self._qkey(item),
                student_id=sid,
                possible=2,
                draft=None,
            )
        self.school.delete_student_live_result_snapshots(self.class_id, [self.ids[0]])
        with self.school._lock:
            left = [
                int(r["student_id"])
                for r in self.school.conn.execute("SELECT student_id FROM formative_feedback")
            ]
        self.assertEqual(left, [self.ids[1]])
        removed = formative_item.prune_stale_drafts(
            self.school, self.class_id, now=datetime.now() + timedelta(days=31)
        )
        self.assertEqual(removed, 1)

    def _module(self, student_id: int) -> dict:
        """Attendance & Participation M1 cell for one student."""
        data = self.school.class_participation(self.class_id, include_test_students=True)
        by_id = {row["student_id"]: row for row in data["students"]}
        return by_id[student_id]["modules"]["M1"]

    def test_end_totals_pending_zero_then_after_end_approval_corrects(self) -> None:
        """End: pending is 0/N for the answerer and 0/N for the rest. A later approval corrects it."""
        item = self._add("Totals", 3)
        pid = int(item["prompt_id"])
        self.school.append_question_board_ops(self.session_id, pid, self.ids[0], _stroke("t"))
        self._end()
        self.assertEqual((self._module(self.ids[0])["answered"], self._module(self.ids[0])["offered"]), (0, 3))
        self.assertEqual((self._module(self.ids[1])["answered"], self._module(self.ids[1])["offered"]), (0, 3))
        ok = self._approve(item, self.ids[0], "Good.", 2)
        self.assertEqual(ok.status_code, 200, ok.get_json())
        self.assertEqual(self._module(self.ids[0])["answered"], 2)
        self.assertEqual(self._module(self.ids[0])["offered"], 3)
        self.assertEqual(self._engagement(self.ids[0]), "2/3")

    def test_zero_partial_and_all_submitted_offer_the_same_denominator(self) -> None:
        """Catch-up offers it to everyone. Possible is 3 for every student either way."""
        item = self._add("Zero", 3)
        self._end()
        for sid in self.ids:
            self.assertEqual(self._module(sid)["offered"], 3)
        token = self._token()
        for sid in self.ids:
            card = next(
                c for c in self.school.catchup_questions(token, sid)
                if c["question_key"] == self._qkey(item)
            )
            self.school.append_catchup_board_ops(token, sid, card["item_id"], _stroke(f"c{sid}"))
            self.school.submit_catchup_board(token, sid, card["item_id"], "")
            self.assertEqual(self._module(sid)["offered"], 3)
            self.assertEqual(self._module(sid)["answered"], 0)
        from question_board import QuestionBoardError

        card = next(
            c for c in self.school.catchup_questions(token, self.ids[0])
            if c["question_key"] == self._qkey(item)
        )
        with self.assertRaises(QuestionBoardError):
            self.school.submit_catchup_board(token, self.ids[0], card["item_id"], "")

    def test_live_answer_cannot_be_resubmitted_in_catchup(self) -> None:
        """Answered live: catch-up shows it read-only and refuses a second submit."""
        item = self._add("Twice", 2)
        pid = int(item["prompt_id"])
        self.school.append_question_board_ops(self.session_id, pid, self.ids[0], _stroke("l"))
        self.school.submit_question_board(self.session_id, pid, self.ids[0], "")
        self._end()
        token = self._token()
        card = next(
            c for c in self.school.catchup_questions(token, self.ids[0])
            if c["question_key"] == self._qkey(item)
        )
        self.assertTrue(card["read_only"])
        self.assertEqual(card["formative"]["state"], "waiting")
        from question_board import QuestionBoardError

        with self.assertRaises(QuestionBoardError):
            self.school.submit_catchup_board(token, self.ids[0], card["item_id"], "")

    def test_approve_tells_only_that_student(self) -> None:
        """Approve writes one engagement_self for the student and no class-wide refresh."""
        from live_news_wire import log_for

        item = self._add("Fan", 2)
        pid = int(item["prompt_id"])
        self.school.append_question_board_ops(self.session_id, pid, self.ids[0], _stroke("f"))
        rows = log_for(self.school.data_dir).since(self.session_id, 0)
        tip = int(rows[-1]["id"]) if rows else 0
        self._approve(item, self.ids[0], "ok", 1)
        news = log_for(self.school.data_dir).since(self.session_id, tip)
        self.assertTrue(news, "no push")
        for row in news:
            self.assertEqual(row.get("type"), "engagement_self", row.get("type"))
            self.assertEqual(int(row.get("student_id")), self.ids[0])

    def test_approve_is_visible_after_session_row_memo(self) -> None:
        """MCK-620: Approve clears the primed session memo and is visible on /state.

        Approve does not rewrite the session row, so a request-scoped memo
        would otherwise stay armed. The hook must drop it.
        """
        item = self._add("Memo approve", 3)
        pid = int(item["prompt_id"])
        self.school.append_question_board_ops(
            self.session_id, pid, self.ids[0], _stroke("m")
        )
        with self.app.test_request_context(f"/staff/class/{self.class_id}"):
            from flask import g

            primed = self.school.get_live_session(self.session_id)
            assert primed is not None
            self.assertEqual(primed.get("status"), "active")
            self.assertIsNotNone(get_memoized_live_session_row(self.session_id))
            gen, stored = g._mck620_live_session_rows[int(self.session_id)]
            stored["status"] = "poisoned"
            ok = self._approve(item, self.ids[0], "Clear work.", 2)
            self.assertEqual(ok.status_code, 200, ok.get_json())
            again_in_request = self.school.get_live_session(self.session_id)
            assert again_in_request is not None
            self.assertEqual(again_in_request.get("status"), "active")
            self.assertNotEqual(again_in_request.get("status"), "poisoned")
            state = self.school.student_live_items_payload(
                self.session_id, self.ids[0]
            )
            card = next(
                q for q in state["active_questions"] if int(q["prompt"]["id"]) == pid
            )
            self.assertEqual(card["formative"]["state"], "approved")
            self.assertEqual(int(card["formative"]["earned"]), 2)
            again = self.school.get_live_session(self.session_id)
            assert again is not None
            self.assertEqual(again.get("status"), "active")

    def test_quit_drops_formative_rows(self) -> None:
        """Quit saves nothing: drafts and approvals for the session go."""
        item = self._add("Quit", 2)
        pid = int(item["prompt_id"])
        self.school.append_question_board_ops(self.session_id, pid, self.ids[0], _stroke("q"))
        self._approve(item, self.ids[0], "ok", 1)
        got = self.client.post(f"/staff/class/{self.class_id}/quit-live", follow_redirects=False)
        self.assertEqual(got.status_code, 302)
        with self.school._lock:
            left = self.school.conn.execute("SELECT COUNT(*) AS n FROM formative_feedback").fetchone()["n"]
        self.assertEqual(left, 0)

    def test_points_change_blocked_after_answers(self) -> None:
        """Editing the max of an answered Formative is refused; unanswered is fine."""
        import bank_edit

        def bank_id(payload: dict, stem: str) -> int:
            placement = payload.get("placement") if isinstance(payload.get("placement"), dict) else {}
            item = payload.get("item") if isinstance(payload.get("item"), dict) else {}
            qid = int(
                placement.get("source_question_id")
                or payload.get("source_question_id")
                or item.get("source_question_id")
                or 0
            )
            if qid:
                return qid
            row = self._item(stem)
            body = row.get("item") if isinstance(row.get("item"), dict) else {}
            return int(body.get("source_question_id") or row.get("source_question_id") or 0)

        posted = self._post_add("Freeze after answers", 3, save_to_bank=True)
        self.assertLess(posted.status_code, 400, posted.get_json())
        qid = bank_id(posted.get_json() or {}, "Freeze after answers")
        self.assertGreater(qid, 0)
        stored = {"type": "poll", "answer_with": "board", "formative_item": True, "live_points": 3}
        self.school.ensure_live_session_items(self.session_id)
        item = self._item("Freeze after answers")
        self.school.publish_live_session_item(
            self.session_id, int(item["id"]), publish_mode="individual"
        )
        item = self._item("Freeze after answers")
        pid = int(item["prompt_id"])
        self.school.append_question_board_ops(self.session_id, pid, self.ids[0], _stroke("z"))
        self.school.submit_question_board(self.session_id, pid, self.ids[0], "")
        with self.assertRaises(ValueError):
            bank_edit._apply_formative_edit(self.school, qid, stored, dict(stored), {"live_points": 4})
        same = dict(stored)
        bank_edit._apply_formative_edit(self.school, qid, stored, same, {"live_points": 3})
        self.assertEqual(same["live_points"], 3)

        unanswered = self._post_add("Freeze unanswered", 3, save_to_bank=True)
        self.assertLess(unanswered.status_code, 400, unanswered.get_json())
        uqid = bank_id(unanswered.get_json() or {}, "Freeze unanswered")
        self.assertGreater(uqid, 0)
        moved = dict(stored)
        bank_edit._apply_formative_edit(self.school, uqid, stored, moved, {"live_points": 5})
        self.assertEqual(moved["live_points"], 5)
        with self.assertRaises(ValueError):
            bank_edit._apply_formative_edit(self.school, uqid, stored, dict(stored), {"live_points": 0})
        for bad in (None, True, False):
            with self.assertRaises(ValueError):
                bank_edit._apply_formative_edit(
                    self.school, uqid, stored, dict(stored), {"live_points": bad}
                )
        omitted = dict(stored)
        bank_edit._apply_formative_edit(self.school, uqid, stored, omitted, {"text": "same"})
        self.assertEqual(omitted["live_points"], 3)
        bare = {"type": "poll", "answer_with": "board", "formative_item": True}
        with self.assertRaises(ValueError):
            bank_edit._apply_formative_edit(self.school, uqid, bare, dict(bare), {})

    def test_show_your_work_is_unchanged(self) -> None:
        """A plain Show Your Work board still earns its points on the first stroke."""
        item = self._add("Plain", 2, formative=False)
        self.assertNotIn("formative_item", item["item"])
        pid = int(item["prompt_id"])
        self.school.append_question_board_ops(self.session_id, pid, self.ids[0], _stroke("p"))
        self.assertEqual(self._engagement(self.ids[0]), "2/2")

    def test_explore_pending_zero_then_two_of_three_after_approval(self) -> None:
        """Explore shows 0/3 while pending and 2/3 after approval (chip rule).

        A pending cell is not participated=1. A grid edit is refused, so
        Approve stays the only points path. Catch-up / course-column credit
        is unchanged (MCK-608).
        """
        import lesson_slides_explore as explore

        item = self._add("Explore board", 3)
        pid = int(item["prompt_id"])
        self.school.append_question_board_ops(self.session_id, pid, self.ids[0], _stroke("e"))
        self.school.submit_question_board(self.session_id, pid, self.ids[0], "")
        self._end()
        key = self.school.get_live_session(self.session_id)["run_key"]
        qkey = self._qkey(item)
        payload = explore.explore_payload(self.school, self.class_id, key)
        row = next(s for s in payload["students"] if s["student_id"] == self.ids[0])
        self.assertEqual(int(row["participation"]["of"]), 3)
        self.assertEqual(float(row["participation"]["n"]), 0.0)
        cell = next(c for c in row["cells"] if c["question_key"] == qkey)
        self.assertTrue(cell["pending"])
        self.assertFalse(cell["participated"])
        self.assertEqual(int(cell["earned"]), 0)
        self.assertEqual(int(cell["possible"]), 3)
        question = next(q for q in payload["questions"] if q["question_key"] == qkey)
        self.assertTrue(question["formative"])
        self.assertFalse(question["editable"])
        with self.assertRaises(explore.ExploreError) as raised:
            explore.set_cell_change(
                self.school,
                self.class_id,
                key,
                qkey,
                self.ids[0],
                participated=True,
                correct=None,
                changed_by=int(self.teacher["id"]),
            )
        self.assertIn("Approve", str(raised.exception))
        got = self._approve(item, self.ids[0], "Check step 2.", 2)
        self.assertEqual(got.status_code, 200, got.get_json())
        payload = explore.explore_payload(self.school, self.class_id, key)
        row = next(s for s in payload["students"] if s["student_id"] == self.ids[0])
        self.assertEqual(int(row["participation"]["of"]), 3)
        self.assertEqual(float(row["participation"]["n"]), 2.0)
        cell = next(c for c in row["cells"] if c["question_key"] == qkey)
        self.assertFalse(cell["pending"])
        self.assertTrue(cell["participated"])
        self.assertEqual(int(cell["earned"]), 2)
        self.assertEqual(int(cell["possible"]), 3)

    def test_weekly_report_pending_zero_then_two_of_three_after_approval(self) -> None:
        """weekly_report_for_student is 0/3 while pending and 2/3 after approval."""
        import engagement_report_data as ERD

        item = self._add("Weekly board", 3)
        pid = int(item["prompt_id"])
        self.school.append_question_board_ops(self.session_id, pid, self.ids[0], _stroke("w"))
        self.school.submit_question_board(self.session_id, pid, self.ids[0], "")
        self._end()
        report = ERD.weekly_report_for_student(
            self.school, self.class_id, self.ids[0], enforce_plan=False
        )
        self.assertIsNotNone(report)
        official = report["quick"]["individual"]["official"]
        self.assertEqual(int(official["offered"]), 3)
        self.assertEqual(float(official["answered"]), 0.0)
        got = self._approve(item, self.ids[0], "Check step 2.", 2)
        self.assertEqual(got.status_code, 200, got.get_json())
        report = ERD.weekly_report_for_student(
            self.school, self.class_id, self.ids[0], enforce_plan=False
        )
        official = report["quick"]["individual"]["official"]
        self.assertEqual(int(official["offered"]), 3)
        self.assertEqual(float(official["answered"]), 2.0)

    def test_publish_stays_individual_when_group_mode_is_requested(self) -> None:
        """POST publish with group_submit must not become group_shared."""
        item = self._add("No groups", 2)
        got = self.client.post(
            f"/api/live-sessions/{self.session_id}/items/{int(item['id'])}/publish",
            json={"publish_mode": "group_submit"},
        )
        self.assertLess(got.status_code, 400, got.get_data(as_text=True))
        row = self.school.get_live_session_item(self.session_id, int(item["id"]))
        self.assertEqual(row.get("publish_mode"), "individual")
        self.assertEqual(row.get("response_mode"), "individual")

    def test_end_prunes_stale_drafts_and_keeps_approved(self) -> None:
        """End drops untouched 31-day drafts and leaves approved rows."""
        import formative_item
        from datetime import datetime, timedelta

        item = self._add("Prune at end", 2)
        qkey = self._qkey(item)
        pid = int(item["prompt_id"])
        self.school.append_question_board_ops(self.session_id, pid, self.ids[0], _stroke("p"))
        self.school.append_question_board_ops(self.session_id, pid, self.ids[1], _stroke("q"))
        formative_item.store_draft(
            self.school,
            class_id=self.class_id,
            session_id=self.session_id,
            question_key=qkey,
            student_id=self.ids[0],
            possible=2,
            draft=formative_item.Draft(text="old", points=2),
        )
        self._approve(item, self.ids[1], "Keep this.", 2)
        stale = (datetime.now() - timedelta(days=31)).replace(microsecond=0).isoformat()
        with self.school._lock:
            self.school.conn.execute(
                "UPDATE formative_feedback SET updated_at = ? WHERE student_id = ? AND status = 'draft'",
                (stale, self.ids[0]),
            )
            self.school.conn.commit()
        self._end()
        with self.school._lock:
            rows = list(self.school.conn.execute(
                "SELECT student_id, status FROM formative_feedback WHERE question_key = ?",
                (qkey,),
            ))
        statuses = {int(r["student_id"]): str(r["status"]) for r in rows}
        self.assertNotIn(self.ids[0], statuses)
        self.assertIn(statuses.get(self.ids[1]), {"approved", "edited"})

    def test_end_live_route_prunes_stale_drafts_for_that_class_only(self) -> None:
        """POST /end-live prunes this class's stale drafts and keeps approved rows."""
        import formative_item
        from datetime import datetime, timedelta

        item = self._add("Prune via end-live", 2)
        qkey = self._qkey(item)
        pid = int(item["prompt_id"])
        self.school.append_question_board_ops(self.session_id, pid, self.ids[0], _stroke("p"))
        self.school.append_question_board_ops(self.session_id, pid, self.ids[1], _stroke("q"))
        formative_item.store_draft(
            self.school,
            class_id=self.class_id,
            session_id=self.session_id,
            question_key=qkey,
            student_id=self.ids[0],
            possible=2,
            draft=formative_item.Draft(text="old", points=2),
        )
        self._approve(item, self.ids[1], "Keep this.", 2)
        other = self.client.post(
            "/api/staff/classes",
            json={
                "offering_id": int(self.school.get_live_session(self.session_id)["offering_id"]),
                "days": "M/W/F",
                "time": "3:15pm",
                "codenames": ["Z1"],
            },
        )
        self.assertLess(other.status_code, 400, other.get_json())
        other_id = int(other.get_json()["class"]["id"])
        stale = (datetime.now() - timedelta(days=31)).replace(microsecond=0).isoformat()
        with self.school._lock:
            self.school.conn.execute(
                "UPDATE formative_feedback SET updated_at = ? WHERE student_id = ? AND status = 'draft'",
                (stale, self.ids[0]),
            )
            self.school.conn.execute(
                """
                INSERT INTO formative_feedback (
                    class_id, live_session_id, question_key, student_id, status,
                    draft_text, draft_points, points_possible_snapshot, created_at, updated_at
                ) VALUES (?, 0, 'other', 0, 'draft', 'keep', 1, 1, ?, ?)
                """,
                (other_id, stale, stale),
            )
            self.school.conn.commit()
        got = self.client.post(f"/staff/class/{self.class_id}/end-live")
        self.assertLess(got.status_code, 400, got.get_data(as_text=True)[:500])
        with self.school._lock:
            ours = list(
                self.school.conn.execute(
                    "SELECT student_id, status FROM formative_feedback WHERE class_id = ?",
                    (self.class_id,),
                )
            )
            other_rows = list(
                self.school.conn.execute(
                    "SELECT status FROM formative_feedback WHERE class_id = ?",
                    (other_id,),
                )
            )
        statuses = {int(r["student_id"]): str(r["status"]) for r in ours}
        self.assertNotIn(self.ids[0], statuses)
        self.assertIn(statuses.get(self.ids[1]), {"approved", "edited"})
        self.assertEqual([str(r["status"]) for r in other_rows], ["draft"])

    def test_deleting_the_class_purges_formative_feedback(self) -> None:
        """The staff-delete class sweep removes formative_feedback rows."""
        import formative_item

        item = self._add("Class purge", 2)
        formative_item.store_draft(
            self.school,
            class_id=self.class_id,
            session_id=self.session_id,
            question_key=self._qkey(item),
            student_id=self.ids[0],
            possible=2,
            draft=formative_item.Draft(text="x", points=1),
        )
        present = set(self.school._sqlite_table_names())
        with self.school._lock:
            self.school._delete_class_owned_rows([self.class_id], present)
            self.school.conn.commit()
        with self.school._lock:
            left = self.school.conn.execute(
                "SELECT COUNT(*) AS n FROM formative_feedback WHERE class_id = ?",
                (self.class_id,),
            ).fetchone()["n"]
        self.assertEqual(int(left), 0)

    def test_wipe_removed_question_drops_formative_rows(self) -> None:
        """Removing a deck question also deletes its formative_feedback rows."""
        from board_poll_score import wipe_removed_question
        import formative_item

        item = self._add("Wipe me", 2)
        qkey = self._qkey(item)
        formative_item.store_draft(
            self.school,
            class_id=self.class_id,
            session_id=self.session_id,
            question_key=qkey,
            student_id=self.ids[0],
            possible=2,
            draft=formative_item.Draft(text="x", points=1),
        )
        token = str(item.get("item_id") or item.get("placement_key") or "")
        wipe_removed_question(self.school, self.class_id, token)
        with self.school._lock:
            left = self.school.conn.execute(
                "SELECT COUNT(*) AS n FROM formative_feedback WHERE question_key = ?",
                (qkey,),
            ).fetchone()["n"]
        self.assertEqual(int(left), 0)

    def test_bad_bot_score_skips_one_answer(self) -> None:
        """A drafter that returns junk points does not abort the rest of the batch."""
        import formative_item

        class BadThenGood:
            def __init__(self) -> None:
                self.n = 0

            def draft(self, request):
                self.n += 1
                if self.n == 1:
                    return formative_item.Draft(text="bad", points="1e1")
                return formative_item.Draft(text="ok", points=request.points_possible)

        bot = BadThenGood()
        saved = formative_item.DRAFTER
        formative_item.DRAFTER = bot
        try:
            first = formative_item.build_draft(
                handle="Student 1", question="q", answer_text="", names=[], possible=3
            )
            second = formative_item.build_draft(
                handle="Student 2", question="q", answer_text="", names=[], possible=3
            )
        finally:
            formative_item.DRAFTER = saved
        self.assertIsNone(first)
        self.assertEqual(second, formative_item.Draft(text="ok", points=3))

    def test_second_review_poll_does_not_start_another_draft_job(self) -> None:
        """Two start_drafts calls for the same question share one in-flight job."""
        import formative_item
        import time

        started = []

        class Slow:
            def draft(self, request):
                started.append(request.handle)
                time.sleep(0.25)
                return formative_item.Draft(text="", points=request.points_possible)

        saved = formative_item.DRAFTER
        formative_item.DRAFTER = Slow()
        answers = [(self.ids[0], "run-a")]
        kwargs = dict(
            class_id=self.class_id,
            session_id=self.session_id,
            question_key="item:inflight",
            stem="q",
            possible=2,
            answers=answers,
        )
        try:
            formative_item.start_drafts(self.school, **kwargs)
            formative_item.start_drafts(self.school, **kwargs)
            time.sleep(0.6)
        finally:
            formative_item.DRAFTER = saved
        self.assertEqual(len(started), 1)


class FormativeSeat30Tests(_LiveBase):
    """30 seats: Formative submits and approvals next to an open MC."""

    CODENAMES = tuple(f"S{n}" for n in range(1, 31))

    def test_thirty_submits_and_approvals_stay_per_student(self) -> None:
        item = self._add("Seat 30 board", 3)
        pid = int(item["prompt_id"])
        posted = self.client.post(
            f"/api/staff/class/{self.class_id}/live-lessons/M1/C2/add-question",
            json={
                "type": "mc",
                "text": "Seat 30 mc",
                "page_number": 1,
                "stage": "round",
                "options": ["a", "b", "c", "d"],
                "correct_index": 0,
                "save_to_bank": False,
            },
        )
        self.assertLess(posted.status_code, 400, posted.get_json())
        self.school.ensure_live_session_items(self.session_id)
        group = self._item("Seat 30 mc")
        self.school.publish_live_session_item(
            self.session_id, int(group["id"]), publish_mode="individual"
        )
        from live_news_wire import log_for

        started = time.monotonic()
        for sid in self.ids:
            self.school.append_question_board_ops(
                self.session_id,
                pid,
                sid,
                [
                    {"type": "stroke_add", "id": f"s{sid}", "points": [[0.1, 0.1], [0.4, 0.4]]},
                    {"type": "stroke_end", "id": f"s{sid}"},
                ],
            )
            self.school.submit_question_board(self.session_id, pid, sid, "")
        rows = log_for(self.school.data_dir).since(self.session_id, 0)
        tip = int(rows[-1]["id"]) if rows else 0
        for n, sid in enumerate(self.ids):
            got = self._approve(item, sid, "Check step 2.", n % 4)
            self.assertEqual(got.status_code, 200, got.get_json())
        news = log_for(self.school.data_dir).since(self.session_id, tip)
        self.assertLess(time.monotonic() - started, 60.0)
        for n, sid in enumerate(self.ids):
            self.assertEqual(self._engagement(sid).split("/")[0], str(n % 4))
        # Every push names one student: their engagement or their own solo board.
        solo = {f"solo:{sid}" for sid in self.ids}
        for row in news:
            if row.get("type") == "board_ink":
                self.assertIn(row.get("board_key"), solo)
            else:
                self.assertEqual(row.get("type"), "engagement_self", row)
        selfs = {int(row["student_id"]) for row in news if row.get("type") == "engagement_self"}
        self.assertEqual(selfs, set(self.ids))



class FormativeUiTests(unittest.TestCase):
    """Teacher tile badges and the student row tag (node suite)."""

    def test_formative_node_suite(self) -> None:
        import subprocess

        node = Path(__file__).resolve().parent / "static" / "formative_mck618.test.mjs"
        result = subprocess.run(
            ["node", str(node)], cwd=str(node.parent), capture_output=True, text=True, check=False
        )
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
        self.assertIn("formative_mck618 ok", result.stdout)



if __name__ == "__main__":
    unittest.main()
