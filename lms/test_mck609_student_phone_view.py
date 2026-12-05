#!/usr/bin/env python3
"""MCK-609: student phone End screen, closed SYW, answered stack pill."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

LMS_DIR = Path(__file__).resolve().parent
ROOT = LMS_DIR.parent
sys.path.insert(0, str(LMS_DIR))

os.environ.pop("GOOGLE_CLIENT_ID", None)
os.environ.setdefault("ALLOW_DEV_VERIFICATION_CODE", "1")

from test_participation_mck198 import Base  # noqa: E402


class Mck609StudentPhoneViewTests(unittest.TestCase):
    """Static wiring for celebrate gating, stack pill, and board lock."""

    def test_answered_stack_module(self) -> None:
        """Partition keeps the newest open question on screen only."""
        node = LMS_DIR / "static" / "student_answered_stack.test.mjs"
        result = subprocess.run(
            ["node", str(node)],
            cwd=str(node.parent),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
        self.assertIn("ok", result.stdout)

    def test_celebrate_gates_paint_functions(self) -> None:
        """End Class paints only the celebration card, not the live stack."""
        portal = (LMS_DIR / "static" / "student-portal.js").read_text(encoding="utf-8")
        self.assertIn("function studentCelebrateOnly(", portal)
        paint = portal.split("function paintLifecycleQuestionStack(")[1].split(
            "function lifecycleAnswerFromCard("
        )[0]
        self.assertIn("studentCelebrateOnly(payload)", paint)
        self.assertIn("function paintAnsweredStackChrome(", portal)
        tick = portal.split("if (data.celebrate) {")[1].split("} else {")[0]
        self.assertIn("liveQuestionStack.hidden", tick)
        self.assertIn("canvas-pane", tick)
        dock = portal.split("function paintQuestionDock(")[1].split(
            "function promptAsLifecycleItem("
        )[0]
        self.assertIn("studentCelebrateOnly(payload)", dock)
        me = portal.split("function paintMe(")[1].split("function paintMyTeam(")[0]
        self.assertIn("studentCelebrateOnly(payload)", me)

    def test_answered_stack_dom(self) -> None:
        """Score-card toggle and list live under Group engagement."""
        html = (LMS_DIR / "templates" / "student" / "home.html").read_text(encoding="utf-8")
        self.assertIn('class="answered-toggle"', html)
        self.assertIn('id="answered-toggle"', html)
        self.assertIn('id="answered-list"', html)
        self.assertIn('aria-controls="answered-list"', html)
        self.assertIn("Answered questions", html)
        self.assertNotIn('id="answered-stack-pill"', html)
        self.assertIn(">Send</button>", html)
        self.assertNotIn(">Done</button>", html)

    def test_answered_list_stays_in_student_chrome(self) -> None:
        """The expanded list lives in the sidebar chrome, not under the live card.

        Production c22f1737 moved #answered-stack-panel-wrap into
        #live-response (MCK-618). Desktop .live-question-stack is
        position:absolute and covers that panel, so expand and
        minimize look broken in every class. The score-card list
        must stay inside the header and out of the live response.
        """
        html = (LMS_DIR / "templates" / "student" / "home.html").read_text(encoding="utf-8")
        header, after = html.split("</header>", 1)
        self.assertIn('id="answered-toggle"', header)
        self.assertIn('id="answered-list"', header)
        self.assertIn('id="live-response"', after)
        self.assertNotIn('id="answered-list"', after)
        self.assertNotIn('id="answered-stack-panel-wrap"', html)
        self.assertNotIn('id="answered-stack-panel"', html)
        css = (LMS_DIR / "static" / "student-portal.css").read_text(encoding="utf-8")
        self.assertIn(".live-question-stack {", css)
        stack = css.split(".live-question-stack {")[1].split("}", 1)[0]
        self.assertIn("position: absolute", stack)
        self.assertNotIn("student-live-response > .answered-stack-panel-wrap", css)
        self.assertNotIn("body.student-home > .answered-stack-panel-wrap", css)

    def test_closed_board_snapshot_get_count(self) -> None:
        """Closed mounts dedupe to one question-board GET; open boards add none."""
        node = LMS_DIR / "static" / "question_board_closed_snapshot_mck609.test.mjs"
        result = subprocess.run(
            ["node", str(node)],
            cwd=str(node.parent),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
        self.assertIn("ok", result.stdout)

    def test_answered_stack_hidden_css(self) -> None:
        """[hidden] on stack chrome wins over flex display rules."""
        css = (LMS_DIR / "static" / "student-portal.css").read_text(encoding="utf-8")
        self.assertIn("#answered-toggle[hidden]", css)
        self.assertIn("#answered-list[hidden]", css)
        self.assertIn(".me-answered-stack[hidden]", css)
        self.assertIn("var(--warn", css)
        self.assertIn("min-height: 44px", css)
        self.assertIn("max-height: 55vh", css)
        block = css.split("#answered-toggle[hidden]")[1].split("}", 1)[0]
        self.assertIn("display: none", block)

    def test_board_close_hook_and_mck587(self) -> None:
        """Close tick locks boards; thawPhone uses the text field."""
        ui = (LMS_DIR / "static" / "question_board_ui.js").read_text(encoding="utf-8")
        self.assertIn("export async function lockStudentQuestionBoardClosed", ui)
        self.assertIn("ensureClosedBoardSnapshotOnce", ui)
        self.assertIn("closedBoardSnapshotDone", ui)
        thaw = ui.split("function thawPhone(")[1].split("const queue = createPresenceQueue")[0]
        self.assertIn("allowChange: !readOnly", ui)
        self.assertIn("text.readOnly = false", thaw)
        self.assertNotIn("typed.readOnly", thaw)
        portal = (LMS_DIR / "static" / "student-portal.js").read_text(encoding="utf-8")
        self.assertIn("lockStudentQuestionBoardClosed", portal)
        self.assertIn('displayBadge = boardClosed ? "Closed"', portal)

    def test_celebration_done_accepts_celebrating_session(self) -> None:
        """Send works after End even when celebration teacher state is set."""
        routes = (LMS_DIR / "routes_live.py").read_text(encoding="utf-8")
        done = routes.split("def student_celebration_done")[1].split("@bp.route")[0]
        self.assertIn("session_is_celebrating", done)
        self.assertIn("celebrating =", done)
        state = routes.split("def student_state():")[1].split("@bp.route", 1)[0]
        self.assertNotIn("session_is_celebrating", state)


    def test_closed_board_hides_change_answer(self) -> None:
        """Closed SYW must not show Change answer on the phone board."""
        css = (LMS_DIR / "static" / "student-portal.css").read_text(encoding="utf-8")
        self.assertIn('[data-qboard-readonly="1"] .qboard-change', css)
        self.assertIn("display: none !important", css)

    def test_celebrate_fetch_send_status(self) -> None:
        """Card Send posts celebration-done and thanks live inside the card."""
        portal = (LMS_DIR / "static" / "student-portal.js").read_text(encoding="utf-8")
        block = portal.split("async function submitCelebrationSend()")[1].split(
            'document.addEventListener("submit"'
        )[0]
        self.assertIn("Thanks! See you next class.", block)
        self.assertIn("showCelebrationThanksInCard", block)
        self.assertIn("fetch(doneForm.action", block)
        html = (LMS_DIR / "templates" / "student" / "home.html").read_text(encoding="utf-8")
        celebrate = html.split('id="celebration-done"')[1].split("</form>")[0]
        self.assertNotIn("<button", celebrate)

    def test_stack_pill_metadata(self) -> None:
        """Toggle uses sessionStorage, Wonder copy, and still-open count."""
        portal = (LMS_DIR / "static" / "student-portal.js").read_text(encoding="utf-8")
        stack_fn = portal.split("function paintAnsweredStackChrome(")[1].split(
            "function paintLifecycleQuestionStack("
        )[0]
        self.assertIn("answeredStackAriaLabel", stack_fn)
        self.assertIn("readAnsweredStackExpanded", stack_fn)
        self.assertIn("ANSWERED_COPY", stack_fn)
        self.assertIn("answered-open", stack_fn)
        self.assertIn("partitionAnsweredStack", portal)
        self.assertIn("answeredStackCardRenderer", portal)
        self.assertIn("shouldAutoCollapseAnsweredList", portal)
        self.assertIn("cueAnsweredMinimize", portal)
        self.assertIn('event.key !== "Escape"', portal)


class Mck609AcceptanceTests(Base):
    """QA acceptance: End screen, celebration Send, stack, and /state shape."""

    def setUp(self) -> None:
        super().setUp()
        self.client = self.app.test_client()
        self.client.get("/auth/google?portal=staff")
        self.client.get("/auth/google/callback?email=teacher@gmail.com&name=T")
        code = self.school.get_user_by_email("teacher@gmail.com")["verification_code"]
        self.client.post("/verify-email", data={"code": code})

    def _student_client(self, student_id: int) -> object:
        """Open a signed-in student browser for one roster row."""
        live = self.school.start_live_class_session(
            self.class_id, int(self.teacher["id"]), is_test=True
        )
        sid = int(live["id"])
        self.school.conn.execute(
            """
            UPDATE live_class_sessions
            SET teacher_state_json = ?
            WHERE id = ?
            """,
            (json.dumps({"live_module": "M1", "live_slot": "C1"}), sid),
        )
        self.school.conn.commit()
        self.school.game.set_character(self.class_id, int(student_id), "fox")
        self.school.join_live_class_session(sid, int(student_id), codename="Ava")
        row = self.school.conn.execute(
            """
            SELECT visit_token FROM live_session_attendees
            WHERE live_session_id = ? AND student_id = ?
            """,
            (sid, int(student_id)),
        ).fetchone()
        token = str(row["visit_token"] or "")
        client = self.app.test_client()
        client.get(f"/student/s/{token}", follow_redirects=True)
        client.post("/student/mood", data={"mood": "good"}, follow_redirects=True)
        client.get("/student/character", follow_redirects=True)
        home = client.get("/student/home", follow_redirects=True)
        self.assertEqual(home.status_code, 200)
        return client, sid, token

    def test_state_route_unmodified_by_mck609(self) -> None:
        """Student /state handler is unchanged aside from celebration-done."""
        routes = (LMS_DIR / "routes_live.py").read_text(encoding="utf-8")
        state = routes.split("def student_state():")[1].split("@bp.route", 1)[0]
        self.assertIn("student_live_poll_unchanged", state)
        self.assertNotIn("answered_stack", state)
        self.assertNotIn("stack_pill", state)

    def test_celebrate_home_hides_live_chrome(self) -> None:
        """After End, celebration HTML has How was class and hides stack surfaces."""
        client, _sid, _token = self._student_client(int(self.students[0]))
        self.school.close_live_class_for_celebration(self.class_id)
        state = client.get("/api/student/state").get_json()
        self.assertTrue(state.get("celebrate"))
        html = client.get("/student/home").get_data(as_text=True)
        self.assertIn("How was class?", html)
        self.assertIn('id="celebration-done"', html)
        self.assertIn(">Send</button>", html)
        main = html.split("<main")[1].split("</main>")[0]
        self.assertNotIn("student-live-card", main)
        portal = (LMS_DIR / "static" / "student-portal.js").read_text(encoding="utf-8")
        self.assertIn("if (data.celebrate)", portal)

    def test_celebration_done_after_end_not_mid_class(self) -> None:
        """POST succeeds when celebrating; active class still returns 403."""
        live = self.school.start_live_class_session(
            self.class_id, int(self.teacher["id"]), is_test=True
        )
        sid = int(live["id"])
        self.school.game.set_character(self.class_id, int(self.students[0]), "fox")
        self.school.join_live_class_session(sid, int(self.students[0]), codename="Ava")
        token_a = str(
            self.school.conn.execute(
                """
                SELECT visit_token FROM live_session_attendees
                WHERE live_session_id = ? AND student_id = ?
                """,
                (sid, int(self.students[0])),
            ).fetchone()["visit_token"]
        )
        client_a = self.app.test_client()
        client_a.get(f"/student/s/{token_a}", follow_redirects=True)
        client_a.post("/student/mood", data={"mood": "good"}, follow_redirects=True)
        client_a.get("/student/home", follow_redirects=True)
        self.assertEqual(
            client_a.post("/student/celebration-done", follow_redirects=False).status_code, 403
        )
        self.assertIsNotNone(self.school.resolve_student_visit_token(token_a, allow_left=True))
        if len(self.students) > 1:
            self.school.game.set_character(self.class_id, int(self.students[1]), "owl")
            self.school.join_live_class_session(sid, int(self.students[1]), codename="Ben")
            token_b = str(
                self.school.conn.execute(
                    """
                    SELECT visit_token FROM live_session_attendees
                    WHERE live_session_id = ? AND student_id = ?
                    """,
                    (sid, int(self.students[1])),
                ).fetchone()["visit_token"]
            )
        else:
            token_b = ""
        self.school.close_live_class_for_celebration(self.class_id)
        done_a = client_a.post("/student/celebration-done", follow_redirects=False)
        self.assertEqual(done_a.status_code, 302)
        self.assertIsNone(self.school.resolve_student_visit_token(token_a, allow_left=True))
        if token_b:
            self.assertIsNotNone(self.school.resolve_student_visit_token(token_b, allow_left=True))

    def test_stack_partition_excludes_active_open(self) -> None:
        """Answered rows collapse; the lone open question stays on-screen in JS."""
        portal = (LMS_DIR / "static" / "student-portal.js").read_text(encoding="utf-8")
        self.assertIn("finalizeAnsweredStack(stackSplit", portal)
        self.assertIn("leftoverMinimizedBars(minimizedCards", portal)
        self.assertIn("paintAnsweredStackChrome(stackForPill", portal)
        self.assertNotIn("stacked = stackForPill.slice();", portal)
        stack_js = (LMS_DIR / "static" / "student_answered_stack.js").read_text(encoding="utf-8")
        self.assertIn("openMinimizedUnanswered", stack_js)
        self.assertIn("export function finalizeAnsweredStack(", stack_js)

    def test_minimized_answered_mc_joins_pill(self) -> None:
        """Teacher-minimized cards enter the list; leftover bars stay empty when collapsed."""
        portal = (LMS_DIR / "static" / "student-portal.js").read_text(encoding="utf-8")
        paint = portal.split("function paintLifecycleQuestionStack(")[1].split(
            "function lifecycleAnswerFromCard("
        )[0]
        self.assertIn("openCards.push(item);", paint)
        self.assertIn("leftoverMinimizedBars", paint)
        self.assertIn("listExpanded", paint)
        self.assertIn("Include minimized cards so partition can tuck them behind the list.", paint)
        stack_js = (LMS_DIR / "static" / "student_answered_stack.js").read_text(encoding="utf-8")
        self.assertIn("export const ANSWERED_COPY", stack_js)
        self.assertIn('rowLabel: "Answered questions"', stack_js)
        self.assertIn("if (!expanded) return [];", stack_js)


    def test_closed_board_read_returns_strokes(self) -> None:
        """Closed SYW GET still returns saved canvas strokes for the student."""
        client, sid, _token = self._student_client(int(self.students[0]))
        student_id = int(self.students[0])
        placement = self.school.add_staff_question_to_class_playlist(
            self.class_id,
            "M1",
            "C1",
            question_type="poll",
            text="Reload ink",
            page_number=9,
            stage="round",
            extra_item={"answer_with": "board"},
        )
        self.school.ensure_live_session_items(sid)
        item = next(
            row
            for row in self.school.list_live_session_items(sid)
            if str(row.get("item_id") or "") == str(placement.get("item_id") or "")
        )
        published = self.school.publish_live_session_item(
            sid, int(item["id"]), publish_mode="individual"
        )
        prompt_id = int(published["prompt_id"])
        self.school.append_question_board_ops(
            sid,
            prompt_id,
            student_id,
            [
                {
                    "type": "stroke_add",
                    "id": "mck609-reload",
                    "points": [[0.1, 0.2], [0.4, 0.5]],
                },
                {"type": "stroke_end", "id": "mck609-reload"},
            ],
        )
        self.school.submit_question_board(sid, prompt_id, student_id, "")
        self.school.close_live_session_item(sid, int(item["id"]))
        res = client.get(f"/api/student/question-board/{prompt_id}")
        self.assertEqual(res.status_code, 200, res.get_json())
        body = res.get_json() or {}
        strokes = (body.get("canvas_view") or {}).get("strokes") or []
        self.assertGreater(len(strokes), 0)
        self.assertTrue(body.get("read_only") or body.get("editing_locked"))


if __name__ == "__main__":
    unittest.main()