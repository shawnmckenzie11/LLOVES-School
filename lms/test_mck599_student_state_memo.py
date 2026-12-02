#!/usr/bin/env python3
"""MCK-599: memoize teacher state and game state for one student /state build."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import Any

LMS_DIR = Path(__file__).resolve().parent
REPO_ROOT = LMS_DIR.parent
sys.path.insert(0, str(LMS_DIR))
sys.path.insert(0, str(REPO_ROOT))

os.environ.setdefault("ALLOW_DEV_VERIFICATION_CODE", "1")

from app import create_app  # noqa: E402
from live_teacher_state import PUBLISHED_HERE_KEY  # noqa: E402
from student_live_build_cache import (  # noqa: E402
    begin_student_live_build,
    end_student_live_build,
    miss_counters,
    reset_miss_counters,
)


def _canonical_json(payload: dict[str, Any]) -> str:
    """Serialize a payload with stable key order for byte comparison."""
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)


class Mck599StudentStateMemoTests(unittest.TestCase):
    """One student poll loads teacher state and game state once."""

    def setUp(self) -> None:
        """Live MCF3M class with groups, a published whiteboard, and round stage."""
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.app = create_app(
            db_path=root / "lloves.sqlite",
            data_dir=root,
            testing=True,
            live_database_url="",
        )
        self.school = self.app.config["SCHOOL_DB"]
        self.school.activate_from_semester_json()
        self.staff = self.app.test_client()
        self.teacher = self.school.register_staff("teacher@gmail.com")
        offering = self.school.assign_course(
            teacher_user_id=int(self.teacher["id"]), ontario_code="MCF3M"
        )
        self.staff.get("/auth/google?portal=staff")
        self.staff.get("/auth/google/callback?email=teacher@gmail.com&name=T")
        self.staff.post(
            "/verify-email",
            data={
                "code": self.school.get_user_by_email("teacher@gmail.com")[
                    "verification_code"
                ]
            },
        )
        created = self.staff.post(
            "/api/staff/classes",
            json={
                "offering_id": int(offering["id"]),
                "days": "M/W/F",
                "time": "2:00pm",
                "codenames": ["Maple", "Cedar", "Pine"],
            },
        )
        self.class_id = int(created.get_json()["class"]["id"])
        live = self.school.start_live_class_session(
            self.class_id, int(self.teacher["id"])
        )
        self.session_id = int(live["id"])
        maple = self.school.game.find_student_by_codename(self.class_id, "Maple")
        cedar = self.school.game.find_student_by_codename(self.class_id, "Cedar")
        pine = self.school.game.find_student_by_codename(self.class_id, "Pine")
        assert maple is not None and cedar is not None and pine is not None
        self.student_id = int(maple["id"])
        self.school.game.begin_game(self.class_id)
        for row in (maple, cedar, pine):
            self.school.join_live_class_session(
                self.session_id, int(row["id"]), codename=str(row["codename"])
            )
        self.school.setup_live_session_groups(
            self.session_id,
            n_teams=2,
            mode="manual",
            present_ids=[int(maple["id"]), int(cedar["id"]), int(pine["id"])],
            assignments=[
                {"student_id": int(maple["id"]), "team_index": 0},
                {"student_id": int(cedar["id"]), "team_index": 0},
                {"student_id": int(pine["id"]), "team_index": 1},
            ],
        )
        self.school.ensure_live_session_items(self.session_id)
        wb = next(
            row
            for row in self.school.list_live_session_items(self.session_id)
            if str(row.get("kind") or "") == "whiteboard"
        )
        self.school.publish_live_session_item(
            self.session_id, int(wb["id"]), publish_mode="group_shared"
        )
        self.school.set_live_session_teacher_state(
            self.session_id,
            stage="round",
            live_module="M1",
            live_slot="C2",
            page_id="round_1",
            run_as_group=True,
            groups_configured=True,
            scoreboard_visible=True,
            canvas_align="team",
        )

        self.teacher_hook_calls = 0
        original_teacher = self.school._build_live_session_teacher_state_payload

        def count_teacher(session_id: int) -> dict[str, Any]:
            self.teacher_hook_calls += 1
            return original_teacher(session_id)

        self.school._build_live_session_teacher_state_payload = count_teacher  # type: ignore[method-assign]

    def tearDown(self) -> None:
        self.school.close()
        self.tmp.cleanup()

    def test_assemble_student_live_payload_once_per_build(self) -> None:
        """Teacher-state and game-state each load once; output matches the baseline."""
        baseline = self.school.assemble_student_live_payload(
            self.session_id, self.class_id, self.student_id
        )
        baseline_blob = _canonical_json(baseline)

        reset_miss_counters()
        self.teacher_hook_calls = 0
        t0 = time.perf_counter()
        payload = self.school.assemble_student_live_payload(
            self.session_id, self.class_id, self.student_id
        )
        build_ms = (time.perf_counter() - t0) * 1000
        teacher_miss, game_miss = miss_counters()

        self.assertEqual(teacher_miss, 1)
        self.assertEqual(game_miss, 1)
        self.assertEqual(self.teacher_hook_calls, 1)
        self.assertEqual(_canonical_json(payload), baseline_blob)

        begin_student_live_build(self.session_id, self.class_id)
        try:
            first = self.school.live_session_teacher_state_payload(self.session_id)
            first["eyes_up"] = True
            second = self.school.live_session_teacher_state_payload(self.session_id)
            self.assertNotEqual(second.get("eyes_up"), True)
        finally:
            end_student_live_build()

        self.assertLess(build_ms, 5000.0, "smoke timing guard for local runs")

    def test_two_threads_never_share_memo(self) -> None:
        """Concurrent builds on one shared SchoolDB each run their own uncached load."""
        cedar_id = int(
            self.school.game.find_student_by_codename(self.class_id, "Cedar")["id"]
        )
        barrier = threading.Barrier(2)
        errors: list[BaseException] = []
        build_counts: dict[int, int] = {}
        gate = threading.Lock()
        original = self.school._build_live_session_teacher_state_payload

        def counting_build(session_id: int) -> dict[str, Any]:
            """Record uncached teacher-state reads per thread."""
            thread_id = threading.get_ident()
            with gate:
                build_counts[thread_id] = build_counts.get(thread_id, 0) + 1
            return original(session_id)

        self.school._build_live_session_teacher_state_payload = counting_build  # type: ignore[method-assign]

        def build(student_id: int) -> None:
            """Run one assemble after the barrier."""
            try:
                barrier.wait(timeout=30)
                self.school.assemble_student_live_payload(
                    self.session_id, self.class_id, student_id
                )
            except BaseException as exc:  # pragma: no cover - thread harness
                errors.append(exc)

        threads = [
            threading.Thread(
                target=build, args=(self.student_id,), name="mck599-a"
            ),
            threading.Thread(target=build, args=(cedar_id,), name="mck599-b"),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=120)
        if errors:
            raise errors[0]
        self.assertEqual(len(build_counts), 2)
        self.assertEqual(sum(build_counts.values()), 2)
        for count in build_counts.values():
            self.assertEqual(count, 1)



    def _go_live_for_end_game(self) -> None:
        """Move the setup game into live scoring so End Game is allowed."""
        state = self.school.game.game_state(self.class_id)
        names = [
            {"id": int(team["id"]), "name": str(team["name"])}
            for team in state.get("teams") or []
            if str(team.get("name") or "") != "Class"
        ]
        self.school.game.rename_teams(self.class_id, names, go_live=True)

    def _payload_groups_len(self, student_id: int | None, *, unmatched: bool = False) -> int:
        """Return len(groups) for one assemble_student_live_payload call."""
        payload = self.school.assemble_student_live_payload(
            self.session_id,
            self.class_id,
            student_id,
            unmatched=unmatched,
        )
        return len(payload.get("groups") or [])

    def test_groups_empty_after_end_game_pinned_scoreboard(self) -> None:
        """Ended pinned scoreboard must not leak named teams into groups."""
        self._go_live_for_end_game()
        self.school.game.end_game(self.class_id)
        rostered = self._payload_groups_len(self.student_id)
        guest = self._payload_groups_len(None, unmatched=True)
        self.assertEqual(rostered, 0)
        self.assertEqual(guest, 0)

    def test_groups_empty_after_end_live_session(self) -> None:
        """Ended live session keeps groups empty for rostered and guest."""
        self._go_live_for_end_game()
        self.school.game.end_game(self.class_id)
        self.school.end_live_class_session(self.session_id)
        rostered = self._payload_groups_len(self.student_id)
        guest = self._payload_groups_len(None, unmatched=True)
        self.assertEqual(rostered, 0)
        self.assertEqual(guest, 0)

    def test_set_teacher_state_does_not_revert_eyes_up_during_build(self) -> None:
        """Timer-close style patches must read fresh teacher state, not memo."""
        begin_student_live_build(self.session_id, self.class_id)
        try:
            self.school.live_session_teacher_state_payload(self.session_id)
            fresh = dict(
                self.school._build_live_session_teacher_state_payload(self.session_id)
            )
            fresh["eyes_up"] = True
            self.school._write_teacher_state(self.session_id, fresh)
            self.school.set_live_session_teacher_state(
                self.session_id, student_view={"canvas": "none"}
            )
            stored = self.school._build_live_session_teacher_state_payload(
                self.session_id
            )
            self.assertTrue(stored.get("eyes_up"))
        finally:
            end_student_live_build()

    def test_game_award_refreshes_memo_after_write(self) -> None:
        """Game mutations invalidate memo so the next read sees new points."""
        maple = self.school.game.find_student_by_codename(self.class_id, "Maple")
        assert maple is not None
        begin_student_live_build(self.session_id, self.class_id)
        try:
            before = self.school.game.game_state(self.class_id)
            base = int(
                next(
                    m["session_points"]
                    for t in before["teams"]
                    for m in t["members"]
                    if int(m["id"]) == int(maple["id"])
                )
            )
            self.school.game.award_points(
                self.class_id,
                kind="student",
                target_id=int(maple["id"]),
                amount=3,
            )
            after = self.school.game.game_state(self.class_id)
            points = int(
                next(
                    m["session_points"]
                    for t in after["teams"]
                    for m in t["members"]
                    if int(m["id"]) == int(maple["id"])
                )
            )
            self.assertEqual(points, base + 3)
        finally:
            end_student_live_build()


    def test_round_flags_mutation_does_not_leak_across_reads(self) -> None:
        """Nested teacher fields are isolated across memo hits in one build."""
        begin_student_live_build(self.session_id, self.class_id)
        try:
            first = self.school.live_session_teacher_state_payload(self.session_id)
            flags = first.setdefault("round_flags", {})
            if isinstance(flags, dict):
                flags["action"] = not bool(flags.get("action"))
            second = self.school.live_session_teacher_state_payload(self.session_id)
            cached_flags = (
                self.school._build_live_session_teacher_state_payload(self.session_id).get(
                    "round_flags"
                )
                or {}
            )
            second_flags = second.get("round_flags") or {}
            if isinstance(cached_flags, dict) and isinstance(second_flags, dict):
                self.assertEqual(
                    bool(second_flags.get("action")),
                    bool(cached_flags.get("action")),
                )
        finally:
            end_student_live_build()

    def test_published_here_memo_matches_db_after_note(self) -> None:
        """After _note_published_here, memoized teacher state must match sqlite."""
        added = self.staff.post(
            f"/api/staff/class/{self.class_id}/live-lessons/M1/C2/add-question",
            json={
                "page_number": 1,
                "stage": "round",
                "save_to_bank": False,
                "type": "mc",
                "text": "Memo probe",
                "options": ["A", "B", "C", "D"],
                "correct_index": 0,
            },
        )
        self.assertLess(added.status_code, 400, added.get_json())
        placement_id = str(added.get_json()["placement"]["item"]["id"])
        self.school.ensure_live_session_items(self.session_id)
        pending = next(
            row
            for row in self.school.list_live_session_items(self.session_id)
            if str(row.get("item_id") or "") == placement_id
        )
        begin_student_live_build(self.session_id, self.class_id)
        try:
            self.school.live_session_teacher_state_payload(self.session_id)
            published = self.school.publish_live_session_item(
                self.session_id, int(pending["id"])
            )
            memo = self.school.live_session_teacher_state_payload(self.session_id)
            db = self.school._build_live_session_teacher_state_payload(self.session_id)
            self.assertEqual(
                memo.get(PUBLISHED_HERE_KEY), db.get(PUBLISHED_HERE_KEY)
            )
            self.assertIn(
                int(published["id"]), list(memo.get(PUBLISHED_HERE_KEY) or [])
            )
        finally:
            end_student_live_build()

if __name__ == "__main__":
    unittest.main()