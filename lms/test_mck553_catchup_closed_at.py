#!/usr/bin/env python3
"""MCK-553: closed_at for a manual early catch-up close.

Assertions never print join codes, catch-up tokens, portal codes, or names.
"""

from __future__ import annotations

import os
import sqlite3
import sys
import unittest
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable
from zoneinfo import ZoneInfo

LMS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(LMS_DIR))
sys.path.insert(0, str(LMS_DIR.parent))
os.environ.pop("GOOGLE_CLIENT_ID", None)
os.environ.setdefault("ALLOW_DEV_VERIFICATION_CODE", "1")

from catchup_landing import catchup_access_view, format_month_day  # noqa: E402
from lesson_slides_table import build_lesson_slides_runs  # noqa: E402
from school_db import ensure_catchup_closed_at_column  # noqa: E402
import test_mck275_end_quit as end_quit_helpers  # noqa: E402
from test_participation_mck198 import Base  # noqa: E402

TORONTO = ZoneInfo("America/Toronto")


def _link(closed_at: str | None, open_until: datetime, *, is_open: int = 0) -> dict[str, Any]:
    """One catch-up row for a label check. No token or portal code.

    Args:
        closed_at: Stored manual-close timestamp, or None.
        open_until: Stored deadline.
        is_open: 0 when the row is closed.
    """
    return {
        "is_open": is_open,
        "open_until": open_until.isoformat(),
        "closed_at": closed_at,
        "class_id": 1,
        "run_key": "slot",
    }


class ClosedLabelTests(unittest.TestCase):
    """The three dashboard labels. No database and no secrets."""

    def test_closed_at_shows_that_date_before_the_deadline(self) -> None:
        """An early close reads Closed plus the close date, not a plain Closed."""
        closed_at = datetime(2026, 11, 28, 15, 0, tzinfo=TORONTO).isoformat()
        deadline = datetime(2026, 12, 1, 12, 0, tzinfo=TORONTO)
        view = catchup_access_view(
            object(),
            _link(closed_at, deadline),
            now=datetime(2026, 11, 29, 9, 0, tzinfo=TORONTO),
        )
        self.assertEqual(view["catchup_access"], "closed")
        self.assertEqual(view["catchup_label"], "Closed · Nov 28")
        self.assertNotEqual(view["catchup_label"], "Closed")

    def test_closed_at_wins_after_the_deadline_too(self) -> None:
        """Once closed_at is set, the deadline date does not replace it."""
        closed_at = datetime(2026, 11, 20, 15, 0, tzinfo=TORONTO).isoformat()
        deadline = datetime(2026, 10, 26, 18, 0, tzinfo=TORONTO)
        view = catchup_access_view(
            object(),
            _link(closed_at, deadline),
            now=deadline + timedelta(days=40),
        )
        self.assertEqual(view["catchup_label"], "Closed · Nov 20")

    def test_null_closed_at_after_the_deadline_uses_the_deadline(self) -> None:
        """Old rows past their deadline still show that deadline date."""
        deadline = datetime(2026, 10, 26, 18, 0, tzinfo=TORONTO)
        view = catchup_access_view(
            object(),
            _link(None, deadline),
            now=deadline + timedelta(seconds=1),
        )
        self.assertEqual(view["catchup_access"], "closed")
        self.assertEqual(view["catchup_label"], "Closed · Oct 26")

    def test_null_closed_at_before_the_deadline_stays_plain_closed(self) -> None:
        """Old rows closed before the deadline stay plain Closed."""
        deadline = datetime(2026, 12, 1, 12, 0, tzinfo=TORONTO)
        view = catchup_access_view(
            object(),
            _link(None, deadline),
            now=datetime(2026, 10, 19, 9, 0, tzinfo=TORONTO),
        )
        self.assertEqual(view["catchup_access"], "closed")
        self.assertEqual(view["catchup_label"], "Closed")


class ClosedAtColumnTests(unittest.TestCase):
    """The column add is idempotent and does not backfill."""

    def _sqlite(self, *, with_column: bool) -> sqlite3.Connection:
        """A catch-up table with one closed row and no token selected later.

        Args:
            with_column: True when ``closed_at`` is already in the table.
        """
        conn = sqlite3.connect(":memory:")
        self.addCleanup(conn.close)
        column = ", closed_at TEXT" if with_column else ""
        conn.execute(
            f"""
            CREATE TABLE catchup_links (
                id INTEGER PRIMARY KEY,
                is_open INTEGER NOT NULL,
                updated_at TEXT NOT NULL
                {column}
            )
            """
        )
        if with_column:
            conn.execute(
                """
                INSERT INTO catchup_links (id, is_open, updated_at, closed_at)
                VALUES (1, 0, '2026-10-01T12:00:00', '2026-11-28T15:00:00-05:00')
                """
            )
        else:
            conn.execute(
                """
                INSERT INTO catchup_links (id, is_open, updated_at)
                VALUES (1, 0, '2026-10-01T12:00:00')
                """
            )
        return conn

    def _stored(self, conn: sqlite3.Connection) -> tuple[Any, ...]:
        """is_open, updated_at, and closed_at for the fixture row."""
        return tuple(
            conn.execute(
                "SELECT is_open, updated_at, closed_at FROM catchup_links WHERE id = 1"
            ).fetchone()
        )

    def test_sqlite_add_is_idempotent_and_leaves_old_rows_null(self) -> None:
        """A missing column is added once. The existing close stays NULL."""
        conn = self._sqlite(with_column=False)
        ensure_catchup_closed_at_column(conn)
        ensure_catchup_closed_at_column(conn)
        info = list(conn.execute("PRAGMA table_info(catchup_links)"))
        closed = next(row for row in info if row[1] == "closed_at")
        self.assertEqual(int(closed[3]), 0)
        self.assertIsNone(closed[4])
        self.assertEqual(self._stored(conn), (0, "2026-10-01T12:00:00", None))

    def test_sqlite_second_call_keeps_a_stored_close(self) -> None:
        """Running the add again does not clear a close that is already stored."""
        conn = self._sqlite(with_column=True)
        ensure_catchup_closed_at_column(conn)
        ensure_catchup_closed_at_column(conn)
        self.assertEqual(
            self._stored(conn),
            (0, "2026-10-01T12:00:00", "2026-11-28T15:00:00-05:00"),
        )


def _postgres_url() -> str:
    """Live-presence test URL, or empty when this process has no Postgres."""
    return os.environ.get("LIVE_PRESENCE_TEST_URL", "").strip()


@unittest.skipUnless(_postgres_url(), "LIVE_PRESENCE_TEST_URL is not set")
class PostgresClosedAtColumnTests(unittest.TestCase):
    """The same add on Postgres. A second call does not rewrite the row."""

    def test_postgres_add_is_idempotent_and_leaves_old_rows_null(self) -> None:
        """ADD COLUMN IF NOT EXISTS twice. The fixture close stays NULL."""
        import psycopg

        schema = f"mck553_{uuid.uuid4().hex[:8]}"
        with psycopg.connect(_postgres_url(), autocommit=True) as conn:
            conn.execute(f'CREATE SCHEMA "{schema}"')
            try:
                conn.execute(f'SET search_path TO "{schema}"')
                conn.execute(
                    """
                    CREATE TABLE catchup_links (
                        id INTEGER PRIMARY KEY,
                        is_open INTEGER NOT NULL,
                        updated_at TEXT NOT NULL
                    )
                    """
                )
                conn.execute(
                    """
                    INSERT INTO catchup_links (id, is_open, updated_at)
                    VALUES (1, 0, '2026-10-01T12:00:00')
                    """
                )
                ensure_catchup_closed_at_column(conn)
                ensure_catchup_closed_at_column(conn)
                nullable = conn.execute(
                    """
                    SELECT is_nullable
                    FROM information_schema.columns
                    WHERE table_schema = %s
                      AND table_name = 'catchup_links'
                      AND column_name = 'closed_at'
                    """,
                    (schema,),
                ).fetchone()
                self.assertIsNotNone(nullable)
                self.assertEqual(nullable[0], "YES")
                stored = conn.execute(
                    """
                    SELECT is_open, updated_at, closed_at
                    FROM catchup_links WHERE id = 1
                    """
                ).fetchone()
                self.assertEqual(stored[0], 0)
                self.assertEqual(stored[1], "2026-10-01T12:00:00")
                self.assertIsNone(stored[2])
            finally:
                conn.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')


class ManualCloseTests(Base):
    """Teacher Close and Reopen on the Lesson Slides dashboard."""

    _arm = end_quit_helpers.EndAlwaysSavesTests._arm
    _post_end = end_quit_helpers.EndAlwaysSavesTests._post_end

    def setUp(self) -> None:
        """Signed-in owner on a fresh class. End-class tests are not collected."""
        super().setUp()
        self.client = self.app.test_client()
        self._sign_in(self.client, str(self.teacher["email"]))

    def _sign_in(self, client, email: str) -> None:
        """Staff Google callback plus the emailed code. The code is not logged."""
        client.get("/auth/google?portal=staff")
        client.get(f"/auth/google/callback?email={email}&name=T")
        user = self.school.get_user_by_email(email)
        self.assertIsNotNone(user)
        client.post("/verify-email", data={"code": user["verification_code"]})

    def _post_access(self, *, open_flag: bool):
        """POST the M1 C1 toggle. The body has no token."""
        return self.client.post(
            f"/api/classes/{self.class_id}/lesson-slides/catchup-access",
            json={"module": "M1", "slot": "C1", "is_test": False, "open": open_flag},
        )

    def _state(self) -> sqlite3.Row:
        """is_open and closed_at for M1 C1. The token is not selected."""
        row = self.school.conn.execute(
            """
            SELECT id, is_open, closed_at, open_until
            FROM catchup_links
            WHERE class_id = ? AND live_module = 'M1' AND live_slot = 'C1'
              AND COALESCE(is_test, 0) = 0
            """,
            (self.class_id,),
        ).fetchone()
        self.assertIsNotNone(row)
        return row

    def _dashboard_label(self) -> str:
        """Catch-up label on the Lesson Slides dashboard row for M1 C1."""
        payload = build_lesson_slides_runs(self.school, self.class_id)
        match = [
            row
            for row in payload["rows"]
            if row.get("module") == "M1" and row.get("slot") == "C1"
        ]
        self.assertEqual(len(match), 1)
        return str(match[0]["catchup_label"])

    def _updates(self, action: Callable[[], Any]) -> tuple[Any, list[str]]:
        """Run ``action`` and return UPDATE statements on ``catchup_links``.

        Args:
            action: Callable that writes catch-up state.
        """
        seen: list[str] = []

        def trace(sql: str) -> None:
            """Keep catch-up updates. Other statements are ignored."""
            compact = " ".join(str(sql).split())
            if compact.lower().startswith("update catchup_links"):
                seen.append(compact)

        self.school.conn.set_trace_callback(trace)
        try:
            return action(), seen
        finally:
            self.school.conn.set_trace_callback(None)

    def _end(self) -> None:
        """End M1 C1 so the class has one catch-up row."""
        self._arm(is_test=False, module="M1", slot="C1")
        self._post_end()

    def test_boot_column_survives_a_second_ensure(self) -> None:
        """School boot adds the column. Calling ensure again changes nothing."""
        self.school._ensure_catchup_closed_at()
        self.school._ensure_catchup_closed_at()
        names = {
            str(row[1])
            for row in self.school.conn.execute("PRAGMA table_info(catchup_links)")
        }
        self.assertIn("closed_at", names)

    def test_early_close_sets_closed_at_and_reopen_clears_it_together(self) -> None:
        """Close writes closed_at. Reopen clears it in the same UPDATE."""
        self._end()
        closed, close_sql = self._updates(lambda: self._post_access(open_flag=False))
        self.assertEqual(closed.status_code, 200)
        self.assertEqual(len(close_sql), 1)
        self.assertIn("closed_at", close_sql[0].lower())
        self.assertIn("is_open", close_sql[0].lower())
        state = self._state()
        self.assertEqual(int(state["is_open"]), 0)
        stamp = str(state["closed_at"] or "")
        self.assertTrue(stamp)
        parsed = datetime.fromisoformat(stamp)
        self.assertLess(
            abs((parsed - datetime.now(tz=TORONTO)).total_seconds()),
            120,
        )
        label = f"Closed · {format_month_day(stamp)}"
        self.assertEqual(closed.get_json()["catchup_label"], label)
        self.assertEqual(self._dashboard_label(), label)

        opened, reopen_sql = self._updates(lambda: self._post_access(open_flag=True))
        self.assertEqual(opened.status_code, 200)
        self.assertEqual(len(reopen_sql), 1)
        self.assertIn("closed_at", reopen_sql[0].lower())
        self.assertIn("is_open", reopen_sql[0].lower())
        self.assertIsNone(self._state()["closed_at"])
        self.assertEqual(int(self._state()["is_open"]), 1)
        self.assertTrue(self._dashboard_label().startswith("Open · closes "))

    def test_reopen_link_clears_closed_at_in_one_update(self) -> None:
        """The repair reopen clears closed_at in the same write as is_open."""
        self._end()
        closed = self._post_access(open_flag=False)
        self.assertEqual(closed.status_code, 200)
        link_id = int(self._state()["id"])
        self.assertTrue(str(self._state()["closed_at"] or ""))

        def reopen() -> bool:
            """Reopen by id. The token stays on the server."""
            return self.school.reopen_catchup_link(link_id)

        ok, sql = self._updates(reopen)
        self.assertTrue(ok)
        self.assertEqual(len(sql), 1)
        self.assertIn("closed_at", sql[0].lower())
        self.assertIn("is_open", sql[0].lower())
        self.assertIsNone(self._state()["closed_at"])
        self.assertEqual(int(self._state()["is_open"]), 1)

    def test_close_after_the_deadline_does_not_set_closed_at(self) -> None:
        """A close once the deadline has passed leaves closed_at NULL."""
        self._end()
        past = (datetime.now(tz=TORONTO) - timedelta(days=2)).replace(microsecond=0)
        self.school.conn.execute(
            """
            UPDATE catchup_links
            SET open_until = ?, is_open = 1, closed_at = NULL
            WHERE class_id = ? AND live_module = 'M1' AND live_slot = 'C1'
              AND COALESCE(is_test, 0) = 0
            """,
            (past.isoformat(), self.class_id),
        )
        closed, sql = self._updates(lambda: self._post_access(open_flag=False))
        self.assertEqual(closed.status_code, 200)
        self.assertEqual(len(sql), 1)
        self.assertNotIn("closed_at", sql[0].lower())
        self.assertIsNone(self._state()["closed_at"])
        self.assertEqual(int(self._state()["is_open"]), 0)
        label = f"Closed · {format_month_day(past.isoformat())}"
        self.assertEqual(closed.get_json()["catchup_label"], label)
        self.assertEqual(self._dashboard_label(), label)

    def test_dashboard_keeps_plain_closed_when_closed_at_is_null(self) -> None:
        """A pre-column close, still before its deadline, stays plain Closed."""
        self._end()
        later = (datetime.now(tz=TORONTO) + timedelta(days=10)).replace(microsecond=0)
        self.school.conn.execute(
            """
            UPDATE catchup_links
            SET is_open = 0, open_until = ?, closed_at = NULL
            WHERE class_id = ? AND live_module = 'M1' AND live_slot = 'C1'
              AND COALESCE(is_test, 0) = 0
            """,
            (later.isoformat(), self.class_id),
        )
        self.assertIsNone(self._state()["closed_at"])
        self.assertEqual(self._dashboard_label(), "Closed")


if __name__ == "__main__":
    unittest.main()
