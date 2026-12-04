#!/usr/bin/env python3
"""MCK-615: waiting-room line, stale group cards, close lock, teacher results keying."""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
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


class Mck615LiveCardFixTests(unittest.TestCase):
    """Dec 3 class follow-ups: student chrome and teacher empty state."""

    def setUp(self) -> None:
        logging.disable(logging.WARNING)
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.app = create_app(db_path=root / "lloves.sqlite", data_dir=root, testing=True)
        self.school = self.app.config["SCHOOL_DB"]
        self.client = self.app.test_client()
        self.school.activate_from_semester_json()
        teacher = self.school.register_staff("teacher-mck615@example.com")
        offering = self.school.assign_course(
            teacher_user_id=int(teacher["id"]), ontario_code="MCR3U"
        )
        self.class_id = int(
            self.school.game.create_class(
                year="2026/27",
                semester="Semester 1",
                course_code="MCR3U",
                days_preset="M/W/F",
                time_label="2:00pm",
                codenames=["Ava", "Ben", "Cy", "Dee"],
                offering_id=int(offering["id"]),
                teacher_user_id=int(teacher["id"]),
            )["id"]
        )
        self.client.get("/auth/google?portal=staff")
        self.client.get("/auth/google/callback?email=teacher-mck615@example.com&name=T")
        code = self.school.get_user_by_email("teacher-mck615@example.com")["verification_code"]
        self.client.post("/verify-email", data={"code": code})
        self.session_id = int(
            self.school.start_live_class_session(self.class_id, int(teacher["id"]))["id"]
        )
        self.client.post(
            f"/api/live-sessions/{self.session_id}/teacher-state",
            json={"live_module": "M1", "live_slot": "C2", "stage": "round", "page_id": "round_1"},
        )
        with self.school.game._lock:
            self.student_ids = [
                int(row["id"])
                for row in self.school.game.conn.execute(
                    "SELECT id FROM students WHERE class_id = ? ORDER BY id",
                    (self.class_id,),
                ).fetchall()
            ]
        self.school.game.begin_game(self.class_id)
        for sid in self.student_ids:
            self.school.join_live_class_session(self.session_id, sid)
        self.school.setup_live_session_groups(
            self.session_id,
            n_teams=2,
            mode="manual",
            present_ids=self.student_ids,
            assignments=[
                {"student_id": sid, "team_index": index % 2}
                for index, sid in enumerate(self.student_ids)
            ],
        )
        self.school.ensure_live_session_items(self.session_id)

    def tearDown(self) -> None:
        logging.disable(logging.NOTSET)
        self.school.close()
        self.tmp.cleanup()

    def test_waiting_room_line_hides_when_prompt_or_lifecycle_question(self) -> None:
        """Item 8: any lifecycle question hides the waiting-room copy."""
        node = LMS_DIR / "static" / "live_waiting_room.test.mjs"
        result = subprocess.run(
            ["node", str(node)],
            cwd=str(node.parent),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)

    def test_group_flow_stale_submit_guard(self) -> None:
        """Item 1b repro: older /state cannot beat a locked group_submit."""
        node = LMS_DIR / "static" / "group_flows.test.mjs"
        result = subprocess.run(
            ["node", str(node)],
            cwd=str(node.parent),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
        self.assertIn("ok", result.stdout)
        portal = (LMS_DIR / "static" / "student-portal.js").read_text(encoding="utf-8")
        self.assertIn("rememberGroupSubmitFloor", portal)
        self.assertIn("applyGroupSubmitFloors", portal)

    def test_close_postcard_locks_rank_submit_gate(self) -> None:
        """Item 3: closed cards cannot re-enable rank Submit locally."""
        node = LMS_DIR / "static" / "live_close_lock.test.mjs"
        result = subprocess.run(
            ["node", str(node)],
            cwd=str(node.parent),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)

    def _publish_mc(self, text: str, options: list[str]) -> tuple[dict[str, Any], dict[str, Any]]:
        """Add and publish one group MC; return (lifecycle row, placement)."""
        rv = self.client.post(
            f"/api/staff/class/{self.class_id}/live-lessons/M1/C2/add-question",
            json={
                "type": "mc",
                "text": text,
                "options": options,
                "correct_index": 0,
                "page_number": 3,
                "stage": "round",
            },
        )
        self.assertEqual(rv.status_code, 200, rv.get_data(as_text=True))
        placement = rv.get_json()["placement"]
        row = next(
            item
            for item in self.school.list_live_session_items(self.session_id)
            if str(item.get("item_id") or "") == str(placement["item"]["id"])
        )
        pub = self.client.post(
            f"/api/live-sessions/{self.session_id}/items/{row['id']}/publish",
            json={"publish_mode": "group_submit"},
        )
        self.assertEqual(pub.status_code, 200, pub.get_data(as_text=True))
        return pub.get_json()["item"], placement

    def _send_group_mc(self, item: dict[str, Any], sender_index: int, choice: str) -> None:
        """Every teammate picks the same label, then one member sends."""
        team = sender_index % 2
        for index, sid in enumerate(self.student_ids):
            if index % 2 != team:
                continue
            self.school.submit_group_mc_pick(
                self.session_id, int(item["id"]), sid, choice=choice
            )
        self.school.submit_group_mc_answer(
            self.session_id,
            int(item["id"]),
            self.student_ids[sender_index],
            choice=choice,
            why="team pick",
        )

    def test_new_inactive_group_mc_has_empty_teacher_view(self) -> None:
        """Item 7a: Q2 on deck does not show Q1 results or skips."""
        item1, placement1 = self._publish_mc("Group test 1", ["a", "b", "c", "d"])
        self._send_group_mc(item1, 0, "a")
        view1 = self.school.group_submit_teacher_view(self.session_id, item1)
        self.assertGreaterEqual(int(view1.get("response_count") or 0), 1, view1)

        rv = self.client.post(
            f"/api/staff/class/{self.class_id}/live-lessons/M1/C2/add-question",
            json={
                "type": "mc",
                "text": "Group test 2",
                "options": ["w", "x", "y", "z"],
                "correct_index": 0,
                "page_number": 3,
                "stage": "round",
            },
        )
        self.assertEqual(rv.status_code, 200, rv.get_data(as_text=True))
        placement2 = rv.get_json()["placement"]
        row2 = next(
            item
            for item in self.school.list_live_session_items(self.session_id)
            if str(item.get("item_id") or "") == str(placement2["item"]["id"])
        )
        self.assertNotEqual(
            str(placement1.get("placement_key") or row2.get("placement_key") or ""),
            str(placement2.get("placement_key") or row2.get("placement_key") or ""),
        )
        view2 = self.school.group_submit_teacher_view(self.session_id, row2)
        self.assertEqual(int(view2.get("response_count") or 0), 0, view2)
        waits = [
            w
            for row in view2.get("status_board") or []
            for w in (row.get("question_waits") or [])
        ]
        self.assertFalse(any(w.get("skipped") for w in waits), waits)

    def test_recycled_live_item_id_does_not_inherit_skips(self) -> None:
        """Item 7b: skips keyed by placement, not sqlite row id alone."""
        live_item_id = 4242
        old_key = "item:class:1:staff:old-placement"
        new_item = {
            "id": live_item_id,
            "placement_key": "class:1:staff:new-placement",
            "live_session_id": self.session_id,
        }
        run_key = self.school._session_run_key(
            self.school.get_live_session(self.session_id) or {}
        )
        now = "2026-12-04T00:00:00"
        with self.school._lock:
            self.school.conn.execute(
                """
                INSERT INTO live_question_skips (
                    live_session_id, question_key, student_id, class_id, run_key,
                    live_item_id, team_id, prompt_kind, item_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    self.session_id,
                    old_key,
                    int(self.student_ids[0]),
                    self.class_id,
                    run_key,
                    live_item_id,
                    1,
                    "mc",
                    "{}",
                    now,
                ),
            )
            self.school.conn.commit()
        skipped = self.school._skipped_ids_for_live_item(new_item)
        self.assertEqual(skipped, set())
        waits = self.school._question_wait_rows(new_item, 1, self.class_id)
        self.assertEqual(waits, [])


    def test_recycled_live_item_id_skip_stamp_is_zero(self) -> None:
        """Fan-out digest: stale skip rows do not count after id recycle."""
        item1, _placement1 = self._publish_mc("Recycle skip stamp", ["a", "b", "c", "d"])
        live_item_id = int(item1["id"])
        run_key = self.school._session_run_key(
            self.school.get_live_session(self.session_id) or {}
        )
        stale_key = "item:placement-before-sqlite-recycle"
        now = "2026-12-04T12:00:00"
        with self.school._lock:
            self.school.conn.execute(
                """
                INSERT INTO live_question_skips (
                    live_session_id, question_key, student_id, class_id, run_key,
                    live_item_id, team_id, prompt_kind, item_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    self.session_id,
                    stale_key,
                    int(self.student_ids[0]),
                    self.class_id,
                    run_key,
                    live_item_id,
                    1,
                    "mc",
                    "{}",
                    now,
                ),
            )
            item_row = self.school.conn.execute(
                "SELECT * FROM live_session_items WHERE id = ?",
                (live_item_id,),
            ).fetchone()
            members = self.school.conn.execute(
                """
                SELECT team_id, student_id, joined_at FROM live_group_members
                WHERE live_item_id = ?
                """,
                (live_item_id,),
            ).fetchall()
            responses = self.school.conn.execute(
                "SELECT * FROM live_group_responses WHERE live_item_id = ?",
                (live_item_id,),
            ).fetchall()
            self.school.conn.execute(
                "DELETE FROM live_session_items WHERE id = ?",
                (live_item_id,),
            )
            cols = [c for c in item_row.keys() if c != "id"]
            placeholders = ", ".join("?" for _ in cols)
            col_names = ", ".join(cols)
            new_placement = "mck615-reinserted-placement-key"
            values = [item_row[c] for c in cols]
            idx = cols.index("placement_key")
            values[idx] = new_placement
            self.school.conn.execute(
                f"INSERT INTO live_session_items (id, {col_names}) VALUES (?, {placeholders})",
                (live_item_id, *values),
            )
            for member in members:
                self.school.conn.execute(
                    """
                    INSERT OR IGNORE INTO live_group_members (
                        live_item_id, team_id, student_id, joined_at
                    ) VALUES (?, ?, ?, ?)
                    """,
                    (
                        live_item_id,
                        int(member["team_id"]),
                        int(member["student_id"]),
                        str(member["joined_at"]),
                    ),
                )
            for response in responses:
                self.school.conn.execute(
                    """
                    INSERT INTO live_group_responses (
                        live_item_id, team_id, status, vote_summary_json,
                        proposed_answer_json, final_answer_json, finalizer_student_id,
                        awarded_points, voting_ended_at, finalized_at, why_text,
                        submit_count, last_submitter_student_id, submitter_ids_json,
                        last_editor_student_id, editor_ids_json, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        live_item_id,
                        int(response["team_id"]),
                        str(response["status"]),
                        str(response["vote_summary_json"]),
                        response["proposed_answer_json"],
                        response["final_answer_json"],
                        response["finalizer_student_id"],
                        response["awarded_points"],
                        response["voting_ended_at"],
                        response["finalized_at"],
                        str(response["why_text"]),
                        int(response["submit_count"]),
                        response["last_submitter_student_id"],
                        str(response["submitter_ids_json"]),
                        response["last_editor_student_id"],
                        str(response["editor_ids_json"]),
                        str(response["created_at"]),
                        str(response["updated_at"]),
                    ),
                )
            self.school.conn.commit()
        rev = self.school._team_group_response_rev(
            self.session_id, int(self.student_ids[0]), self.class_id
        )
        skip_total = sum(int(match) for match in re.findall(r"\|k(\d+)\|", rev or ""))
        self.assertEqual(skip_total, 0, rev)

    def test_teacher_results_cache_uses_placement_key(self) -> None:
        """Item 7: staff results cache keys by placement_key, not sqlite id alone."""
        node = LMS_DIR / "static" / "staff_lifecycle_cache.test.mjs"
        result = subprocess.run(
            ["node", str(node)],
            cwd=str(node.parent),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)



    def _rank_order_from_item(self, item: dict[str, Any]) -> list[str]:
        """Return rank option ids from one lifecycle row."""
        content = item.get("content") or item.get("item") or {}
        rows = content.get("rank_options") or []
        return [str(row["id"]) for row in rows]

    def _publish_group_rank(self) -> dict[str, Any]:
        """Publish one group rank question."""
        rv = self.client.post(
            f"/api/staff/class/{self.class_id}/live-lessons/M1/C2/add-question",
            json={
                "type": "rank",
                "text": "Team order",
                "options": ["Two points", "A graph", "An equation", "A table"],
                "page_number": 3,
                "stage": "round",
            },
        )
        self.assertEqual(rv.status_code, 200, rv.get_data(as_text=True))
        placement = rv.get_json()["placement"]
        row = next(
            item
            for item in self.school.list_live_session_items(self.session_id)
            if str(item.get("item_id") or "") == str(placement["item"]["id"])
        )
        pub = self.client.post(
            f"/api/live-sessions/{self.session_id}/items/{row['id']}/publish",
            json={"publish_mode": "group_submit"},
        )
        self.assertEqual(pub.status_code, 200, pub.get_data(as_text=True))
        return pub.get_json()["item"]

    def test_server_rejects_individual_rank_after_close(self) -> None:
        """Item 3: close rejects a late individual rank submit."""
        row = self.client.post(
            f"/api/staff/class/{self.class_id}/live-lessons/M1/C2/add-question",
            json={
                "type": "rank",
                "text": "Order these",
                "options": ["Two points", "A graph", "An equation", "A table"],
                "page_number": 3,
                "stage": "round",
            },
        )
        self.assertEqual(row.status_code, 200, row.get_data(as_text=True))
        placement = row.get_json()["placement"]
        lifecycle = next(
            item
            for item in self.school.list_live_session_items(self.session_id)
            if str(item.get("item_id") or "") == str(placement["item"]["id"])
        )
        published = self.school.publish_live_session_item(
            self.session_id, int(lifecycle["id"]), publish_mode="individual"
        )
        live_id = int(published["id"])
        full = self.school.get_live_session_item(self.session_id, live_id)
        prompt_id = int(full["prompt_id"])
        self.school.close_live_session_item(self.session_id, live_id)
        with self.assertRaises(ValueError) as exc:
            self.school.submit_live_prompt_response(
                prompt_id,
                self.student_ids[0],
                {"order": self._rank_order_from_item(full)},
            )
        self.assertIn("not accepting", str(exc.exception).lower())

    def test_server_rejects_group_rank_after_close(self) -> None:
        """Item 3: close rejects a late group rank submit."""
        item = self._publish_group_rank()
        live_id = int(item["id"])
        self.school.close_live_session_item(self.session_id, live_id)
        with self.assertRaises(ValueError) as exc:
            self.school.submit_group_mc_answer(
                self.session_id,
                live_id,
                self.student_ids[0],
                choice=None,
                why=None,
                order=self._rank_order_from_item(item),
            )
        self.assertIn("not accepting", str(exc.exception).lower())

if __name__ == "__main__":
    unittest.main()