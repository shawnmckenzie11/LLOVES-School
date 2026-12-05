#!/usr/bin/env python3
"""MCK-620: the session-row memo hands out private copies."""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

LMS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(LMS_DIR))
sys.path.insert(0, str(LMS_DIR.parent))
os.environ.setdefault("ALLOW_DEV_VERIFICATION_CODE", "1")

import student_live_build_cache as cache  # noqa: E402


class SessionRowCopyTests(unittest.TestCase):
    """The memo hands out private copies, equal to the stored row."""

    def test_hit_is_equal_but_edits_do_not_reach_the_memo(self) -> None:
        row = {
            "id": 7,
            "status": "live",
            "slides_json": [{"title": "a", "tags": ["x"]}],
            "teacher_state": {"stage": {"n": 1}},
            "active_media": None,
        }
        cache.begin_student_live_build(session_id=7, class_id=1)
        try:
            self.assertTrue(cache.store_memoized_live_session_row(7, row))
            row["slides_json"][0]["tags"].append("stored-row-edit")
            first = cache.get_memoized_live_session_row(7)
            self.assertEqual(first["slides_json"][0]["tags"], ["x"])
            first["slides_json"][0]["tags"].append("caller-edit")
            first["teacher_state"]["stage"]["n"] = 99
            second = cache.get_memoized_live_session_row(7)
            self.assertEqual(second["slides_json"][0]["tags"], ["x"])
            self.assertEqual(second["teacher_state"]["stage"]["n"], 1)
        finally:
            cache.end_student_live_build()

    def test_non_json_values_still_copy_deeply(self) -> None:
        inner = {"k": [1, 2]}
        copied = cache._copy_row({"odd": (inner, {3})})
        self.assertEqual(copied, {"odd": (inner, {3})})
        self.assertIsNot(copied["odd"][0], inner)


if __name__ == "__main__":
    unittest.main()
