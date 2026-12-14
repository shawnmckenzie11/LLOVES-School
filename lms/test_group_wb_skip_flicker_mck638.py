#!/usr/bin/env python3
"""MCK-638 / MCK-639: teacher Skip under the group whiteboard gallery, and no
rebuild of the student stack or legend while the board is unchanged.

Synthetic roster labels only. Assertions do not print names or join codes.
"""

from __future__ import annotations

import logging
import os
import sys
import tempfile
import unittest
from pathlib import Path

LMS_DIR = Path(__file__).resolve().parent
REPO_ROOT = LMS_DIR.parent
sys.path.insert(0, str(LMS_DIR))
sys.path.insert(0, str(REPO_ROOT))

os.environ.pop("GOOGLE_CLIENT_ID", None)
os.environ.setdefault("ALLOW_DEV_VERIFICATION_CODE", "1")

from app import create_app  # noqa: E402
from live_news_wire import NewsAudience, event_visible, log_for  # noqa: E402
from test_question_board_mck468 import _stroke  # noqa: E402

STATIC = LMS_DIR / "static"


class GroupWhiteboardSkipFanoutTests(unittest.TestCase):
    """Skip from the gallery row uses the MCK-467 route and fans out to the team."""

    def setUp(self) -> None:
        """Staff fixture, four synthetic students, two teams of two."""
        logging.disable(logging.WARNING)
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.app = create_app(db_path=root / "lloves.sqlite", data_dir=root, testing=True)
        self.school = self.app.config["SCHOOL_DB"]
        self.client = self.app.test_client()
        self.school.activate_from_semester_json()
        self.teacher = self.school.register_staff("fixture-staff@example.com")
        offering = self.school.assign_course(
            teacher_user_id=int(self.teacher["id"]), ontario_code="MCR3U"
        )
        self.client.get("/auth/google?portal=staff")
        self.client.get("/auth/google/callback?email=fixture-staff@example.com&name=T")
        code = self.school.get_user_by_email("fixture-staff@example.com")["verification_code"]
        self.client.post("/verify-email", data={"code": code})
        names = ("S1", "S2", "S3", "S4")
        created = self.client.post(
            "/api/staff/classes",
            json={
                "offering_id": int(offering["id"]),
                "days": "M/W/F",
                "time": "2:00pm",
                "codenames": list(names),
            },
        )
        self.class_id = int(created.get_json()["class"]["id"])
        live = self.school.start_live_class_session(
            self.class_id, int(self.teacher["id"]), is_test=True
        )
        self.session_id = int(live["id"])
        self.client.post(
            f"/api/live-sessions/{self.session_id}/teacher-state",
            json={"live_module": "M1", "live_slot": "C2", "stage": "round", "page_number": 1},
        )
        self.school.game.begin_game(self.class_id)
        self.ids = {}
        for codename in names:
            row = self.school.game.find_student_by_codename(self.class_id, codename)
            self.ids[codename] = int(row["id"])
            self.school.join_live_class_session(self.session_id, int(row["id"]), codename=codename)
        order = [self.ids[name] for name in names]
        self.school.setup_live_session_groups(
            self.session_id,
            n_teams=2,
            mode="manual",
            present_ids=order,
            assignments=[
                {"student_id": order[0], "team_index": 0},
                {"student_id": order[1], "team_index": 0},
                {"student_id": order[2], "team_index": 1},
                {"student_id": order[3], "team_index": 1},
            ],
        )
        self.school.set_live_session_teacher_state(
            self.session_id, groups_configured=True, run_as_group=True
        )

    def tearDown(self) -> None:
        """Close the temp database."""
        logging.disable(logging.NOTSET)
        self.school.close()
        self.tmp.cleanup()

    def _publish_group_board(self) -> tuple[int, int]:
        """Publish one shared team whiteboard. Returns ``(prompt id, item id)``."""
        rv = self.client.post(
            f"/api/staff/class/{self.class_id}/live-lessons/M1/C2/add-question",
            json={
                "type": "poll",
                "text": "Team board",
                "page_number": 1,
                "stage": "round",
                "answer_with": "board",
                "save_to_bank": False,
                "live_response_mode": "group",
            },
        )
        self.assertLess(rv.status_code, 400, rv.get_json())
        self.school.ensure_live_session_items(self.session_id)
        item = next(
            row
            for row in self.school.list_live_session_items(self.session_id)
            if str((row.get("item") or {}).get("text") or "") == "Team board"
        )
        published = self.school.publish_live_session_item(
            self.session_id, int(item["id"]), publish_mode="group_shared"
        )
        return int(published["prompt_id"]), int(item["id"])

    def _tiles(self, prompt_id: int) -> dict[str, dict]:
        """Teacher gallery tiles by board key, as the gallery poll returns them."""
        rv = self.client.get(f"/api/live-sessions/{self.session_id}/questions/{prompt_id}/boards")
        self.assertEqual(rv.status_code, 200)
        return {str(tile["board_key"]): tile for tile in rv.get_json()["tiles"]}

    def test_gallery_tiles_carry_the_skip_target(self) -> None:
        """Each team tile names its live item and the teammate being waited on."""
        prompt_id, item_id = self._publish_group_board()
        self.school.append_question_board_ops(
            self.session_id, prompt_id, self.ids["S1"], _stroke("one")
        )
        tiles = self._tiles(prompt_id)
        team0 = tiles["team:0"]
        self.assertEqual(int(team0["live_item_id"]), item_id)
        self.assertEqual(
            [(int(w["student_id"]), bool(w["skipped"])) for w in team0["question_waits"]],
            [(self.ids["S2"], False)],
        )

    def test_teacher_skip_fans_out_to_the_team_and_the_teacher_view(self) -> None:
        """Skip S2: team 1 phones and the skipped phone refresh, team 2 does not,
        the teammate can submit, and the gallery tile shows Skipped."""
        prompt_id, item_id = self._publish_group_board()
        self.school.append_question_board_ops(
            self.session_id, prompt_id, self.ids["S1"], _stroke("one")
        )
        self.school.append_question_board_ops(
            self.session_id, prompt_id, self.ids["S3"], _stroke("three")
        )
        phone = self.school.read_student_question_board(self.session_id, prompt_id, self.ids["S1"])
        self.assertFalse(phone["submit_ready"])
        rows = log_for(self.school.data_dir).since(self.session_id, 0)
        tip = int(rows[-1]["id"]) if rows else 0

        rv = self.client.post(
            f"/api/live-sessions/{self.session_id}/items/{item_id}/question-skip",
            json={"student_id": self.ids["S2"]},
        )
        self.assertEqual(rv.status_code, 200, rv.get_json())
        self.assertFalse(rv.get_json()["repeated"])


        phone = self.school.read_student_question_board(self.session_id, prompt_id, self.ids["S1"])
        self.assertTrue(phone["submit_ready"])
        waits = self._tiles(prompt_id)["team:0"]["question_waits"]
        self.assertEqual(
            [(int(w["student_id"]), bool(w["skipped"])) for w in waits],
            [(self.ids["S2"], True)],
        )

        news = [
            row
            for row in log_for(self.school.data_dir).since(self.session_id, tip)
            if row.get("type") == "response_landed"
        ]
        self.assertEqual(len(news), 1)
        self.assertEqual(news[0].get("scope"), "group")
        team_id = int(news[0]["team_id"])
        self.assertTrue(event_visible(news[0], NewsAudience("staff")))
        self.assertTrue(
            event_visible(
                news[0],
                NewsAudience("student", student_id=self.ids["S1"], team_ids={team_id}),
            )
        )
        self.assertFalse(
            event_visible(
                news[0],
                NewsAudience(
                    "student",
                    student_id=self.ids["S3"],
                    team_ids={int(self._tiles(prompt_id)["team:1"]["team_id"])},
                ),
            )
        )

    def test_board_update_reaches_the_teammate_poll(self) -> None:
        """A teammate's stroke shows up on the other member's next board poll."""
        prompt_id, _item_id = self._publish_group_board()
        attendee = self.school.get_live_session_attendee(self.session_id, self.ids["S2"])
        mate = self.app.test_client()
        mate.environ_base["HTTP_X_STUDENT_VISIT_TOKEN"] = str(attendee["visit_token"])
        first = mate.get(f"/api/student/question-board/{prompt_id}")
        self.assertEqual(first.status_code, 200)
        since = int(first.get_json()["board_seq"])
        self.school.append_question_board_ops(
            self.session_id, prompt_id, self.ids["S1"], _stroke("fan")
        )
        rv = mate.get(f"/api/student/question-board/{prompt_id}?since={since}")
        self.assertEqual(rv.status_code, 200, rv.get_json())
        body = rv.get_json()
        ops = body.get("ops") or []
        view = body.get("canvas_view") or {}
        seen = [str(op.get("id") or op.get("stroke_id") or "") for op in ops]
        seen += [str(stroke.get("id") or "") for stroke in view.get("strokes") or []]
        self.assertIn("fan", seen)


class FlickerSourceTests(unittest.TestCase):
    """The unchanged-state paths no longer rebuild DOM around the text box."""

    def test_student_stack_skips_an_unchanged_rebuild(self) -> None:
        js = (STATIC / "student-portal.js").read_text()
        self.assertIn("if (!stackSame) liveQuestionStackBody.innerHTML = stackHtml;", js)
        self.assertNotIn("\n  liveQuestionStackBody.innerHTML = stacked.map(renderLiveCard).join(\"\");", js)

    def test_student_stack_holds_while_the_board_text_box_is_open(self) -> None:
        js = (STATIC / "student-portal.js").read_text()
        self.assertIn("if (studentBoardStrokeIsDown() || studentBoardTextIsOpen()) {", js)
        self.assertIn("function studentBoardTextIsOpen()", js)
        self.assertIn('".canvas-text-editor:not([hidden]), .wb-equation-editor:not([hidden])"', js)

    def test_legend_is_not_rebuilt_when_members_are_unchanged(self) -> None:
        js = (STATIC / "whiteboard_formative.js").read_text()
        start = js.index("function paintLegend() {")
        body = js[start : js.index("function refreshChips() {", start)]
        self.assertIn("if (sig === legendSig && legend.childElementCount === rows.length) return;", body)
        self.assertLess(body.index("return;"), body.index("legend.replaceChildren();"))

    def test_gallery_skip_rows_reuse_the_question_skip_button(self) -> None:
        board = (STATIC / "formative_live_board.js").read_text()
        ui = (STATIC / "question_board_ui.js").read_text()
        staff = (STATIC / "staff_ap.js").read_text()
        self.assertIn('data-wb-part="team-skips"', ui)
        self.assertIn("button.dataset.questionSkip = String(row.itemId);", board)
        self.assertIn("if (!readOnly && !studentViewOn()) {", board)
        self.assertIn('button[data-question-skip]', staff)


if __name__ == "__main__":
    unittest.main()
