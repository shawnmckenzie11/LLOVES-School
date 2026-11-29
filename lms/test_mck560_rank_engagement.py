#!/usr/bin/env python3
"""MCK-560: ranking engagement updates on Submit, not after a stale emit."""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

LMS_DIR = Path(__file__).resolve().parent
REPO_ROOT = LMS_DIR.parent
sys.path.insert(0, str(LMS_DIR))
sys.path.insert(0, str(REPO_ROOT))

os.environ.pop("GOOGLE_CLIENT_ID", None)
os.environ.setdefault("ALLOW_DEV_VERIFICATION_CODE", "1")

import board_poll_score as bps  # noqa: E402
import test_live_rank as _rank  # noqa: E402


class RankSubmitEngagementTests(unittest.TestCase):
    """Individual rank Submit records the event before engagement_self."""

    def setUp(self) -> None:
        """Reuse the isolated rank live-session harness."""
        self.host = _rank.RankLiveSessionTests("setUp")
        self.host.setUp()
        self.school = self.host.school
        self.class_id = self.host.class_id
        self.session_id = self.host.session_id
        self.student_ids = self.host.student_ids

    def tearDown(self) -> None:
        """Close the temporary school database."""
        self.host.tearDown()

    def test_rank_submit_returns_fresh_fraction_and_records_event_first(self) -> None:
        """The reply carries the new fraction, and emit already sees the event."""
        self.host._join(1)
        published = self.host._publish_rank("individual")
        prompt = self.school._prompt_for_live_item(published)
        assert prompt is not None
        prompt_id = int(prompt["id"])
        sid = self.student_ids[0]
        before = self.school.student_live_engagement_fields(
            self.class_id, self.session_id, sid
        )["tier1"]
        seen: list[dict[str, object]] = []
        original = bps._emit_engagement_self

        def wrapper(school, session_id, student_id):
            run = school.conn.execute(
                "SELECT run_key FROM live_class_sessions WHERE id = ?",
                (int(session_id),),
            ).fetchone()
            store = getattr(school, "engagement", None)
            has_event = bool(
                store is not None
                and run is not None
                and store.has_event(
                    str(run["run_key"] or ""),
                    int(student_id),
                    prompt_id,
                    ("answer.submit", "answer.change"),
                )
            )
            fields = school.student_live_engagement_fields(
                self.class_id, int(session_id), int(student_id)
            )
            seen.append({"has_event": has_event, "tier1": str(fields.get("tier1") or "")})
            return original(school, session_id, student_id)

        with patch.object(bps, "_emit_engagement_self", side_effect=wrapper):
            result = self.school.submit_live_prompt_response(
                prompt_id,
                sid,
                {"order": ["o1", "o3", "o2"]},
            )

        self.assertIsInstance(result, dict)
        result.pop("_answer_event_recorded", None)
        after = self.school.student_live_engagement_fields(
            self.class_id, self.session_id, sid
        )["tier1"]
        self.assertRegex(str(result.get("engagement") or ""), r"^\d+/\d+$")
        self.assertEqual(result["engagement"], after)
        self.assertNotEqual(result["engagement"], before)
        self.assertTrue(seen, "engagement_self should emit on Submit")
        self.assertTrue(seen[0]["has_event"])
        self.assertEqual(seen[0]["tier1"], result["engagement"])

        with self.school._lock:
            run = self.school.conn.execute(
                "SELECT run_key FROM live_class_sessions WHERE id = ?",
                (self.session_id,),
            ).fetchone()
        store = self.school.engagement
        self.assertTrue(
            store.has_event(
                str(run["run_key"] or ""),
                sid,
                prompt_id,
                ("answer.submit",),
            )
        )
        self.assertFalse(
            store.has_event(
                str(run["run_key"] or ""),
                sid,
                prompt_id,
                ("answer.change",),
            )
        )


if __name__ == "__main__":
    unittest.main()
