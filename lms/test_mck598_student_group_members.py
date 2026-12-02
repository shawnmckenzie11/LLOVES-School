#!/usr/bin/env python3
"""MCK-598: student /state groups[*].members omit points and moods."""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

LMS_DIR = Path(__file__).resolve().parent
REPO_ROOT = LMS_DIR.parent
sys.path.insert(0, str(LMS_DIR))
sys.path.insert(0, str(REPO_ROOT))

os.environ.pop("GOOGLE_CLIENT_ID", None)
os.environ.setdefault("ALLOW_DEV_VERIFICATION_CODE", "1")

from test_live_class_backend_state import LiveBackendStateTests  # noqa: E402

_ALLOWED_MEMBER_KEYS = frozenset({"id", "codename", "character_key"})
_LEAKED_MEMBER_KEYS = frozenset(
    {
        "first_name",
        "last_display",
        "mood",
        "pin_set_by",
        "class_id",
        "is_test_student",
        "session_points",
        "points_r1",
        "points_r2",
        "points_r3",
        "career_total",
    }
)


class Mck598StudentGroupMembersTests(LiveBackendStateTests):
    """Student group snapshots must not echo full game_state member rows."""

    def test_student_state_groups_members_are_allowlisted(self) -> None:
        """Run as Group: every teammate row is id, codename, and character_key only."""
        self._begin_and_join(4)
        self._setup_groups()
        teacher = self.school.live_session_teacher_state_payload(self.session_id)
        self.assertTrue(teacher.get("run_as_group"))

        student_id = int(self.student_ids[0])
        payload = self.school.assemble_student_live_payload(
            self.session_id,
            self.class_id,
            student_id,
        )
        groups = payload.get("groups") or []
        self.assertGreaterEqual(len(groups), 2)
        member_count = 0
        for team in groups:
            members = team.get("members") or []
            member_count += len(members)
            for row in members:
                self.assertEqual(set(row), _ALLOWED_MEMBER_KEYS)
                for leaked in _LEAKED_MEMBER_KEYS:
                    self.assertNotIn(leaked, row)
                self.assertTrue(str(row.get("codename") or "").strip())
        self.assertGreaterEqual(member_count, 3)

    def test_staff_groups_projection_still_has_full_member_rows(self) -> None:
        """Staff /state groups continue to use full game_state member dicts."""
        self._begin_and_join(4)
        self._setup_groups()
        staff_groups = self.school.live_group_projection(self.session_id)
        self.assertGreaterEqual(len(staff_groups), 2)
        full = next(
            row
            for team in staff_groups
            for row in (team.get("members") or [])
            if "session_points" in row or "mood" in row or "first_name" in row
        )
        self.assertIn("id", full)
        self.assertTrue(
            "session_points" in full
            or "career_total" in full
            or "mood" in full
            or "first_name" in full
        )


if __name__ == "__main__":
    unittest.main()