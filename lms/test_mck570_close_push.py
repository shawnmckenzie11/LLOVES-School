#!/usr/bin/env python3
"""MCK-570: close pushes results in place; refresh still loads from the DB.

Fixtures only. Assertions do not print names, emails, or join codes.
"""

from __future__ import annotations

import logging
import os
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

LMS_DIR = Path(__file__).resolve().parent
REPO_ROOT = LMS_DIR.parent
sys.path.insert(0, str(LMS_DIR))
sys.path.insert(0, str(REPO_ROOT))

os.environ.pop("GOOGLE_CLIENT_ID", None)
os.environ.setdefault("ALLOW_DEV_VERIFICATION_CODE", "1")

from app import create_app  # noqa: E402
from live_news_wire import (  # noqa: E402
    NewsAudience,
    _clean_event,
    event_visible,
    log_for,
    reset_logs,
)

STAFF = "staff-mck570@example.com"
SEAT = "C0"


class ClosePushTests(unittest.TestCase):
    """Teacher close emits ``results_view``; students paint without ``/state``."""

    def setUp(self) -> None:
        """One live class and a signed-in teacher."""

        logging.disable(logging.WARNING)
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.app = create_app(db_path=root / "lloves.sqlite", data_dir=root, testing=True)
        self.school = self.app.config["SCHOOL_DB"]
        self.client = self.app.test_client()
        self.school.activate_from_semester_json()
        teacher = self.school.register_staff(STAFF)
        offering = self.school.assign_course(
            teacher_user_id=int(teacher["id"]), ontario_code="MCR3U"
        )
        self.client.get("/auth/google?portal=staff")
        self.client.get(f"/auth/google/callback?email={STAFF}&name=T")
        code = self.school.get_user_by_email(STAFF)["verification_code"]
        self.client.post("/verify-email", data={"code": code})
        created = self.client.post(
            "/api/staff/classes",
            json={
                "offering_id": int(offering["id"]),
                "days": "M/W/F",
                "time": "2:00pm",
                "codenames": [SEAT],
            },
        )
        self.class_id = int(created.get_json()["class"]["id"])
        live = self.school.start_live_class_session(self.class_id, int(teacher["id"]))
        self.session_id = int(live["id"])
        self.school.set_live_session_teacher_state(
            self.session_id,
            live_module="M1",
            live_slot="C2",
            stage="round",
            page_number=4,
        )
        self.school.ensure_live_session_items(self.session_id)
        student = self.school.game.find_student_by_codename(self.class_id, SEAT)
        self.assertIsNotNone(student)
        self.student_id = int(student["id"])
        self.school.join_live_class_session(
            self.session_id, self.student_id, codename=SEAT
        )

    def tearDown(self) -> None:
        """Close sqlite and drop the temp news tape."""

        logging.disable(logging.NOTSET)
        reset_logs()
        self.school.close()
        self.tmp.cleanup()

    def _tip(self) -> int:
        """Highest postcard id on the tape, or 0."""

        rows = log_for(self.school.data_dir).since(self.session_id, 0)
        return int(rows[-1]["id"]) if rows else 0

    def _publish_mc(self) -> dict[str, Any]:
        """Publish one individual MC question."""

        placed = self.school.add_staff_question_to_class_playlist(
            self.class_id,
            "M1",
            "C2",
            question_type="mc",
            text="Pick one",
            page_number=4,
            stage="round",
            options=["kite", "128", "moth", "lark"],
            correct_index=0,
        )
        token = str(placed.get("item_id") or "")
        row = next(
            item
            for item in self.school.list_live_session_items(self.session_id)
            if str(item.get("item_id") or "") == token
        )
        return self.school.publish_live_session_item(
            self.session_id, int(row["id"]), publish_mode="individual"
        )

    def test_close_emits_results_view_not_surface_hide(self) -> None:
        """Close pushes ``results_view`` with ``closed`` instead of hiding."""

        published = self._publish_mc()
        live_id = int(published["id"])
        cursor = self._tip()
        closed = self.client.post(
            f"/api/live-sessions/{self.session_id}/items/{live_id}/close"
        )
        self.assertEqual(closed.status_code, 200, closed.get_data(as_text=True)[:200])
        tape = log_for(self.school.data_dir).since(self.session_id, cursor)
        views = [row for row in tape if row.get("type") == "results_view"]
        hides = [row for row in tape if row.get("type") == "surface_show"]
        bumps = [row for row in tape if row.get("type") == "state_seq"]
        self.assertEqual(len(views), 1)
        self.assertEqual(views[0].get("closed"), 1)
        self.assertEqual(views[0].get("item_id"), str(live_id))
        self.assertNotIn("student_id", views[0])
        self.assertEqual(hides, [])
        self.assertEqual(bumps, [])
        audience = NewsAudience("student", student_id=self.student_id)
        self.assertTrue(event_visible(views[0], audience))

    def test_wire_keeps_closed_flag(self) -> None:
        """Sanitizer keeps ``closed`` on a results_view postcard."""

        clean = _clean_event(
            {
                "type": "results_view",
                "item_id": "12",
                "order": "default",
                "reveal": 0,
                "closed": 1,
            }
        )
        self.assertIsNotNone(clean)
        self.assertEqual(clean.get("closed"), 1)

    def test_student_refresh_rebuilds_closed_from_db(self) -> None:
        """The student items payload after close lists the row under ``closed_results``."""

        published = self._publish_mc()
        live_id = int(published["id"])
        closed = self.client.post(
            f"/api/live-sessions/{self.session_id}/items/{live_id}/close"
        )
        self.assertEqual(closed.status_code, 200)
        body = self.school.student_live_items_payload(
            self.session_id, self.student_id
        )
        closed_rows = body.get("closed_results") or []
        self.assertEqual(
            [int(row["id"]) for row in closed_rows if int(row.get("id") or 0) == live_id],
            [live_id],
        )
        active_ids = [int(row.get("id") or 0) for row in body.get("active_questions") or []]
        self.assertNotIn(live_id, active_ids)

    def test_student_handler_does_not_refetch_on_close_postcard(self) -> None:
        """``results_view`` with ``closed`` does not call ``scheduleNewsState`` or ``tick``."""

        portal = (LMS_DIR / "static" / "student-portal.js").read_text(encoding="utf-8")
        handler = portal.split('event.type === "results_view"')[1].split(
            'event.type === "surface_show"'
        )[0]
        self.assertIn("applyResultsViewPush(event)", handler)
        self.assertIn("return;", handler)
        self.assertIn("promoteStudentItemToClosed", portal)
        self.assertNotIn("void tick()", handler)
        self.assertNotIn("scheduleNewsState()", handler)
        # MCK-627: the close paints first. Only a reveal of this phone's own
        # score waits for one /state (the server scores, never the phone).
        push = portal.split("function applyResultsViewPush(event)")[1].split("\nfunction ")[0]
        waits = push.split("revealWaitsForServerScore(row, event)")[1].split("return;")[0]
        self.assertLess(waits.index("applyResultsView("), waits.index("scheduleNewsState()"))
        self.assertIn("applyResultsView(event)", push)


if __name__ == "__main__":
    unittest.main()