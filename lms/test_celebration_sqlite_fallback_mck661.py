#!/usr/bin/env python3
"""MCK-661: celebration helpers fall back quietly when their query fails."""

from __future__ import annotations

import sqlite3
import sys
import threading
import unittest
from pathlib import Path
from typing import Any

LMS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(LMS_DIR))

import celebration  # noqa: E402


class _FailingConn:
    def execute(self, *_args: Any, **_kwargs: Any) -> Any:
        raise sqlite3.OperationalError("no such table")


class _FakeSchool:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.conn = _FailingConn()


class CelebrationSqliteFallbackTests(unittest.TestCase):
    def test_last_closed_award_period_returns_none_when_query_fails(self) -> None:
        self.assertIsNone(celebration._last_closed_award_period(_FakeSchool(), 1, 1))

    def test_winners_for_period_returns_empty_when_query_fails(self) -> None:
        self.assertEqual(celebration._winners_for_period(_FakeSchool(), 1), [])


if __name__ == "__main__":
    unittest.main()
