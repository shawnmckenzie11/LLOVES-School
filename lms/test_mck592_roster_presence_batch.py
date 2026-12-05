"""MCK-592: roster presence overlay uses one Postgres round trip per list."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

LMS_DIR = Path(__file__).resolve().parent
if str(LMS_DIR) not in sys.path:
    sys.path.insert(0, str(LMS_DIR))

os.environ.setdefault("ALLOW_DEV_VERIFICATION_CODE", "1")

from app import create_app  # noqa: E402
from live_presence import LivePresenceUnavailable  # noqa: E402
from test_rank_challenge_mck171 import ChallengeHarness  # noqa: E402


class _OverlayPresence:
    """Counts batch fetches and serves overlays from an in-memory map."""

    def __init__(self, by_id: dict[int, dict[str, Any]]) -> None:
        """Store mirrored attendee rows.

        Args:
            by_id: Postgres-shaped attendee mappings keyed by id.
        """
        self.by_id = by_id
        self.get_by_id_calls = 0
        self.get_by_ids_calls = 0
        self.query_round_trips = 0

    def get_by_id(self, attendee_id: int) -> dict[str, Any] | None:
        """Return one overlay row.

        Args:
            attendee_id: ``live_session_attendees.id``.
        """
        self.get_by_id_calls += 1
        found = self.by_id.get(int(attendee_id))
        return dict(found) if found else None

    def get_by_ids(
        self, attendee_ids: list[int] | tuple[int, ...]
    ) -> dict[int, dict[str, Any]]:
        """Return overlays for many ids in one logical query.

        Args:
            attendee_ids: Attendee primary keys.
        """
        self.get_by_ids_calls += 1
        self.query_round_trips += 1
        out: dict[int, dict[str, Any]] = {}
        for aid in attendee_ids:
            found = self.by_id.get(int(aid))
            if found is not None:
                out[int(aid)] = dict(found)
        return out

    def get_by_token(self, token: str) -> dict[str, Any] | None:
        """Return one attendee row for heartbeat writes.

        Args:
            token: ``live_session_attendees.visit_token``.
        """
        cleaned = (token or "").strip()
        for row in self.by_id.values():
            if str(row.get("visit_token") or "") == cleaned:
                item = dict(row)
                item["session_status"] = "active"
                return item
        return None

    def resume_if_stale(self, attendee: dict[str, Any], **_: object) -> dict[str, Any]:
        """Pretend the heartbeat write succeeded.

        Args:
            attendee: Current presence row.
        """
        return dict(attendee)

    def sweep(self, session_id: int, **_kwargs: object) -> int:
        """No-op heartbeat sweep for roster tests.

        Args:
            session_id: ``live_class_sessions.id``.
        """
        _ = session_id
        return 0

    def close(self) -> None:
        """Match ``SchoolDB.close`` teardown."""


class _DownOverlayPresence:
    """Presence store that fails every read."""

    def get_by_id(self, attendee_id: int) -> dict[str, Any] | None:
        """Always fail the single-id path.

        Args:
            attendee_id: Ignored attendee id.
        """
        _ = attendee_id
        raise LivePresenceUnavailable("live presence store unavailable")

    def get_by_ids(
        self, attendee_ids: list[int] | tuple[int, ...]
    ) -> dict[int, dict[str, Any]]:
        """Always fail the roster batch path.

        Args:
            attendee_ids: Ignored attendee ids.
        """
        _ = attendee_ids
        raise LivePresenceUnavailable("live presence store unavailable")

    def sweep(self, session_id: int, **_kwargs: object) -> int:
        """Pretend sweep succeeded.

        Args:
            session_id: ``live_class_sessions.id``.
        """
        _ = session_id
        return 0

    def close(self) -> None:
        """Match ``SchoolDB.close`` teardown."""


class RosterPresenceBatchTests(unittest.TestCase):
    """``list_live_session_attendees`` batches Postgres overlays."""

    def setUp(self) -> None:
        """One live session with thirty joined guests."""
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.app = create_app(
            db_path=root / "lloves.sqlite",
            data_dir=root,
            testing=True,
            live_database_url="",
        )
        self.app.config["PROPAGATE_EXCEPTIONS"] = False
        self.school = self.app.config["SCHOOL_DB"]
        self.staff = self.app.test_client()
        self.school.activate_from_semester_json()
        teacher = self.school.register_staff("teacher@gmail.com")
        offering = self.school.assign_course(
            teacher_user_id=int(teacher["id"]), ontario_code="MCF3M"
        )
        self.staff.get("/auth/google?portal=staff")
        self.staff.get("/auth/google/callback?email=teacher@gmail.com&name=T")
        code = self.school.get_user_by_email("teacher@gmail.com")[
            "verification_code"
        ]
        self.staff.post("/verify-email", data={"code": code})
        created = self.school.game.create_class(
            year="2026/27",
            semester="Semester 1",
            course_code="MCF3M",
            days_preset="M/W/F",
            time_label="2:00pm",
            codenames=["Maple"],
            offering_id=int(offering["id"]),
            teacher_user_id=int(teacher["id"]),
        )
        self.class_id = int(created["id"])
        live = self.school.start_live_class_session(
            self.class_id, int(teacher["id"])
        )
        self.session_id = int(live["id"])
        for index in range(30):
            self.school.join_live_class_session(
                self.session_id,
                None,
                codename=f"Guest{index}",
                visit_token=f"visit-{index}",
                unmatched=True,
            )

    def tearDown(self) -> None:
        """Drop presence and close sqlite."""
        self.school.presence = None
        self.school.close()
        self.tmp.cleanup()

    def _presence_overlays(self) -> dict[int, dict[str, Any]]:
        """Build Postgres overlays that differ from sqlite for every attendee."""
        overlays: dict[int, dict[str, Any]] = {}
        for row in self.school.list_live_session_attendees(self.session_id):
            aid = int(row["id"])
            overlays[aid] = {
                **row,
                "last_heartbeat_at": "2099-01-01T12:00:00",
                "visit_token": f"pg-{aid}",
                "codename": f"PG{aid}",
                "participant_uuid": f"uuid-{aid}",
                "unmatched": 1,
            }
        return overlays

    def test_thirty_attendee_roster_uses_one_presence_query(self) -> None:
        """Thirty roster rows must not open thirty Postgres checkouts."""
        presence = _OverlayPresence(self._presence_overlays())
        self.school.presence = presence
        people = self.school.list_live_session_attendees(self.session_id)
        self.assertEqual(len(people), 30)
        self.assertEqual(presence.get_by_ids_calls, 1)
        self.assertEqual(presence.query_round_trips, 1)
        self.assertEqual(presence.get_by_id_calls, 0)

    def test_batch_overlay_matches_per_attendee_path(self) -> None:
        """``list_live_session_attendees`` matches the old per-row overlay."""
        sqlite_rows = self.school.conn.execute(
            """
            SELECT * FROM live_session_attendees
            WHERE live_session_id = ?
            ORDER BY joined_at ASC, id ASC
            """,
            (self.session_id,),
        ).fetchall()
        presence = _OverlayPresence(self._presence_overlays())
        self.school.presence = presence

        legacy = [
            self.school._apply_presence(dict(row)) for row in sqlite_rows
        ]
        presence.get_by_ids_calls = 0
        batch = self.school.list_live_session_attendees(self.session_id)
        self.assertEqual(batch, legacy)
        self.assertEqual(presence.get_by_ids_calls, 1)

    def test_left_sqlite_rows_still_overlay_for_identical_output(self) -> None:
        """Sqlite-left rows still batch-overlay when PG heartbeat fields differ."""
        rows = self.school.list_live_session_attendees(self.session_id)
        self.assertGreaterEqual(len(rows), 3)
        left_row = rows[0]
        self.school.mark_live_session_attendee_left(
            self.session_id, attendee_id=int(left_row["id"])
        )
        overlays = self._presence_overlays()
        overlays[int(left_row["id"])]["last_heartbeat_at"] = "2098-06-01T09:00:00"
        presence = _OverlayPresence(overlays)
        self.school.presence = presence
        refreshed = dict(
            self.school.conn.execute(
                "SELECT * FROM live_session_attendees WHERE id = ?",
                (int(left_row["id"]),),
            ).fetchone()
        )
        legacy = self.school._apply_presence(refreshed)
        presence.get_by_ids_calls = 0
        listed = self.school.list_live_session_attendees(self.session_id)
        found = next(row for row in listed if int(row["id"]) == int(left_row["id"]))
        self.assertEqual(found, legacy)
        self.assertEqual(found["last_heartbeat_at"], "2098-06-01T09:00:00")

    def test_assemble_live_session_state_one_presence_query(self) -> None:
        """``/state`` builds a 30-seat roster with one presence batch query."""
        presence = _OverlayPresence(self._presence_overlays())
        self.school.presence = presence
        state = self.school.get_live_session_state(self.session_id)
        self.assertGreaterEqual(len(state.get("attendees") or []), 30)
        self.assertEqual(presence.get_by_ids_calls, 1)
        self.assertEqual(presence.get_by_id_calls, 0)

    def test_presence_failure_degrades_without_500(self) -> None:
        """Staff roster state stays JSON 200 when Postgres overlay fails."""
        self.school.presence = _DownOverlayPresence()
        people = self.school.list_live_session_attendees(self.session_id)
        self.assertEqual(len(people), 30)
        self.assertTrue(all(row.get("visit_token") for row in people))
        rv = self.staff.get(f"/api/live-sessions/{self.session_id}/state")
        body_text = rv.get_data(as_text=True)
        self.assertEqual(rv.status_code, 200, body_text[:400])
        self.assertNotIn("Internal Server Error", body_text)
        body = rv.get_json()
        self.assertTrue(body.get("ok"), body)
        self.assertGreaterEqual(int(body.get("count") or 0), 30)


class StudentPollPresenceBatchTests(ChallengeHarness):
    """Student ``/api/student/state`` batches roster presence per list call."""

    def setUp(self) -> None:
        """Six students, two teams, and a published group rank item."""
        super().setUp()
        self._list_calls = 0
        self._overlay = _OverlayPresence({})
        self._populate_overlays()
        self.school.presence = self._overlay
        _orig_list = self.school.list_live_session_attendees

        def counting_list(
            session_id: int, *, present_only: bool = False
        ) -> list[dict[str, Any]]:
            """Count roster lists and delegate to ``SchoolDB``."""
            self._list_calls += 1
            return _orig_list(session_id, present_only=present_only)

        self.school.list_live_session_attendees = counting_list  # type: ignore[method-assign]
        self._challenge(mode="together")

    def _populate_overlays(self) -> None:
        """Build in-memory Postgres overlays from sqlite attendees."""
        saved = self.school.presence
        self.school.presence = None
        try:
            for row in self.school.list_live_session_attendees(self.session_id):
                self._overlay.by_id[int(row["id"])] = dict(row)
        finally:
            self.school.presence = saved

    def test_student_full_poll_batches_each_attendee_list(self) -> None:
        """Each ``list_live_session_attendees`` in the payload uses one batch."""
        self._overlay.get_by_ids_calls = 0
        self._list_calls = 0
        rv = self.students["Ava"].get("/api/student/state")
        body_text = rv.get_data(as_text=True)
        self.assertEqual(rv.status_code, 200, body_text[:400])
        self.assertGreater(self._list_calls, 0)
        # One Postgres roster batch; later lists in this /state reuse it.
        self.assertEqual(self._overlay.get_by_ids_calls, 1)

    def test_visit_token_resolved_once_per_student_poll(self) -> None:
        """Visit-token lookup memoizes to one ``resolve`` per HTTP request."""
        calls: list[int] = []
        real = self.school.resolve_student_visit_token

        def counting_resolve(
            token: str, *, allow_left: bool = False
        ) -> dict[str, Any] | None:
            """Count underlying resolve calls through the request memo."""
            calls.append(1)
            return real(token, allow_left=allow_left)

        self.school.resolve_student_visit_token = counting_resolve  # type: ignore[method-assign]
        rv = self.students["Ava"].get("/api/student/state")
        self.assertEqual(rv.status_code, 200, rv.get_data(as_text=True)[:300])
        self.assertEqual(len(calls), 1)


if __name__ == "__main__":
    unittest.main()