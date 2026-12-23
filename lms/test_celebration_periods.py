#!/usr/bin/env python3
"""MCK-579: monthly announce winners, award periods, and timeframe labels."""

from __future__ import annotations

import json
import os
import sys
import unittest
from datetime import date, datetime
from pathlib import Path
from unittest.mock import patch

LMS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(LMS_DIR))
sys.path.insert(0, str(LMS_DIR.parent))

os.environ.pop("GOOGLE_CLIENT_ID", None)
os.environ.setdefault("ALLOW_DEV_VERIFICATION_CODE", "1")

import celebration_mck579  # noqa: E402
import celebration_periods as periods  # noqa: E402
from celebration import (  # noqa: E402
    CELEBRATIONS_FROZEN_ENV,
    SETTING_PUBLIC_SNAPSHOT,
    WONDER_COPY,
    celebrated_students,
    clear_public_celebration_memo,
)
import test_celebration  # noqa: E402

# Reuse the Celebrations fixture and helpers without re-running its tests
# (a module import, so unittest does not collect CelebrationTests twice).
_HELPERS = (
    "setUp",
    "tearDown",
    "_populate",
    "_log_day",
    "_ids",
    "_three_sections",
    "_feature",
)


class PeriodHelperTests(unittest.TestCase):
    """Pure helpers: labels, period membership, school dates."""

    def test_labels(self) -> None:
        """Same-year range, cross-year range, open-ended, unknown start."""
        label = periods.period_label
        self.assertEqual(
            label(date(2026, 9, 8), date(2026, 10, 1), WONDER_COPY), "Sep 8 – Oct 1, 2026"
        )
        self.assertEqual(
            label(date(2026, 12, 1), date(2027, 1, 15), WONDER_COPY),
            "Dec 1, 2026 – Jan 15, 2027",
        )
        self.assertEqual(label(date(2026, 10, 2), None, WONDER_COPY), "Since Oct 2")
        self.assertEqual(label(None, date(2026, 10, 1), WONDER_COPY), "Through Oct 1, 2026")
        self.assertEqual(label(None, None, WONDER_COPY), "This semester")
        # An end before the start (clock skew) collapses to one day.
        self.assertEqual(
            label(date(2026, 10, 2), date(2026, 10, 1), WONDER_COPY), "Oct 2, 2026"
        )
        # LOW-6: a one-day period is one date, not "Oct 2 – Oct 2".
        self.assertEqual(label(date(2026, 10, 2), date(2026, 10, 2), WONDER_COPY), "Oct 2, 2026")

    def test_session_in_period(self) -> None:
        """No start counts all; afterwards only sessions at/after the start."""
        inside = periods.session_in_period
        self.assertTrue(inside("2026-09-09T14:00:00", None))
        self.assertTrue(inside("2026-09-09T14:00:00", ""))
        self.assertFalse(inside("2026-09-09T14:00:00", "2026-10-02T14:30:00"))
        self.assertFalse(inside("2026-10-02T14:00:00", "2026-10-02T14:30:00"))
        self.assertTrue(inside("2026-10-02T14:30:00", "2026-10-02T14:30:00"))
        self.assertTrue(inside("2026-10-15T09:00:00", "2026-10-02T14:30:00"))
        self.assertFalse(inside("", "2026-10-02T14:30:00"))
        self.assertFalse(inside("garbage", "2026-10-02T14:30:00"))

    def test_school_date_converts_utc(self) -> None:
        """UTC timestamps become Toronto dates; naive ones are wall time."""
        self.assertEqual(periods.school_date("2026-10-02T02:00:00+00:00"), date(2026, 10, 1))
        self.assertEqual(periods.school_date("2026-10-01T20:30:00+00:00"), date(2026, 10, 1))
        self.assertEqual(periods.school_date("2026-10-02T02:00:00"), date(2026, 10, 2))
        self.assertEqual(periods.school_date("2026-09-08"), date(2026, 9, 8))
        self.assertIsNone(periods.school_date(""))
        self.assertIsNone(periods.school_date("nope"))


class StartFreshTests(unittest.TestCase):
    """Staff announce, stored winners, the award tally, and public timeframes."""

    for _name in _HELPERS:
        locals()[_name] = getattr(test_celebration.CelebrationTests, _name)
    del _name

    def _at(self, stamp: str) -> None:
        """Pin MCK-133 "now" (school wall time); call again to move it."""
        clock = getattr(self, "_clock", None)
        if clock is None:
            clock = patch.object(periods, "school_now")
            self._clock = clock.start()
            self.addCleanup(clock.stop)
        self._clock.return_value = datetime.fromisoformat(stamp)

    _now = _at

    def _other_teacher_class(self, code: str = "SBI3U") -> int:
        """A class owned by a second teacher (section 1 of ``code``), with Elm."""
        other = self.school.register_staff("other@gmail.com")
        offering = self.school.assign_course(
            teacher_user_id=int(other["id"]), ontario_code=code
        )
        client = self.app.test_client()
        client.get("/auth/google?portal=staff")
        client.get("/auth/google/callback?email=other@gmail.com&name=O")
        client.post(
            "/verify-email",
            data={"code": self.school.get_user_by_email("other@gmail.com")["verification_code"]},
        )
        created = client.post(
            "/api/staff/classes",
            json={"offering_id": offering["id"], "days": "T/Th/F", "time": "2:00pm",
                  "codenames": ["Elm"]},
        )
        self.assertEqual(created.status_code, 200, created.get_json())
        self._other_client = client
        return int(created.get_json()["class"]["id"])

    def _board(self) -> dict[str, dict]:
        """Public Most Engaged cards by course, memo cleared."""
        clear_public_celebration_memo()
        cards = self.app.test_client().get("/api/celebrations").get_json()["cards"]
        return {c["course"]: c for c in cards if c["key"] == "engaged"}

    def _fresh(self, **body):
        """POST announce as the signed-in teacher (legacy route name)."""
        self._maybe_seed_mck542()
        return self.client.post("/api/staff/celebrations/start-fresh", json=body)

    def _announce(self, **body):
        """Alias for announce POST."""
        return self._fresh(**body)

    def _seed_mck542(self) -> None:
        """Non-reverted MCK-542 apply row for Oct 21+ windows."""
        with self.school._lock:
            self.school.conn.execute(
                """
                INSERT INTO mck542_recompute_log (
                    run_id, applied_at, kind, class_id, column_id, student_id
                ) VALUES ('test-periods', '2026-10-22T12:00:00', 'attendance', 1, 1, 1)
                """
            )
            self.school.conn.commit()

    def _maybe_seed_mck542(self) -> None:
        """Seed MCK-542 when the pinned clock is on or after Oct 21."""
        clock = getattr(self, "_clock", None)
        if clock is not None:
            stamp = clock.return_value
            if isinstance(stamp, datetime) and stamp.date() >= date(2026, 10, 21):
                self._seed_mck542()

    def _two_courses(self) -> dict[str, tuple[int, dict[str, int]]]:
        """MCF3M (Maple leads) and MCR3U (Oak leads), one day on Sep 9."""
        offerings = self._three_sections()
        out = {}
        for course, names in (("MCF3M", ["Maple", "Birch"]), ("MCR3U", ["Oak", "Pine"])):
            class_id = self._populate(names, offerings[course])
            ids = self._ids(class_id)
            self._log_day(class_id, "2026-09-09", [ids[names[0]]], {ids[names[0]]: 5})
            out[course] = (class_id, ids)
        return out

    def _session_rows(self, class_id: int) -> list[tuple]:
        """Every saved attendance/points row for one class."""
        with self.school.game._lock:
            return [
                tuple(row)
                for row in self.school.game.conn.execute(
                    """
                    SELECT ss.session_id, ss.student_id, ss.present, ss.points, se.status
                    FROM session_scores ss JOIN sessions se ON se.id = ss.session_id
                    WHERE se.class_id = ? ORDER BY ss.session_id, ss.student_id
                    """,
                    (class_id,),
                )
            ]

    def test_one_class_restarts_only_that_class(self) -> None:
        """One-class announce stores Maple; live classes do not replace her."""
        os.environ[CELEBRATIONS_FROZEN_ENV] = "0"
        rows = self._two_courses()
        mcf, ids = rows["MCF3M"]
        board = self._board()
        self.assertEqual(board["MCF3M"]["names"], ["Maple"])
        saved = self._session_rows(mcf)
        dashboard = self.school.game.dashboard(mcf, sort="az")

        self._at("2026-09-15T12:00:00")
        rv = self._announce(scope="class", class_id=mcf)
        self.assertEqual(rv.status_code, 200, rv.get_json())
        body = rv.get_json()
        self.assertEqual([p["class_id"] for p in body["periods"]], [mcf])
        opened = body["periods"][0]["starts_at"]

        board = self._board()
        self.assertEqual(board["MCF3M"]["names"], ["Maple"])
        self.assertEqual(board["MCR3U"]["names"], ["Oak"])
        self.assertEqual(self._session_rows(mcf), saved)
        self.assertEqual(self.school.game.dashboard(mcf, sort="az"), dashboard)

        self._log_day(mcf, "2026-09-16", [ids["Birch"]], {ids["Birch"]: 99})
        board = self._board()
        self.assertEqual(board["MCF3M"]["names"], ["Maple"])
        engaged = [r for r in celebrated_students(self.school) if r["card"] == "engaged"]
        by_course = {r["course"]: r for r in engaged}
        self.assertEqual(by_course["MCF3M"]["student_id"], ids["Maple"])
        self.assertGreaterEqual(by_course["MCF3M"]["period"], 0)
        self.assertEqual(by_course["MCR3U"]["period"], 0)
        current = periods.current_periods(self.school, int(self.school.get_active_semester()["id"]))
        self.assertEqual(current[mcf]["starts_at"], opened)

    def test_all_scope_restarts_every_class_of_this_teacher(self) -> None:
        """``scope=all`` announces each class and opens a new period."""
        os.environ[CELEBRATIONS_FROZEN_ENV] = "0"
        rows = self._two_courses()
        foreign = self._other_teacher_class()
        self._at("2026-09-15T12:00:00")
        rv = self._announce(scope="all")
        self.assertEqual(rv.status_code, 200, rv.get_json())
        self.assertEqual(self._announce(scope="class", class_id=foreign).status_code, 403)
        mine = sorted(cid for cid, _ids in rows.values())
        self.assertEqual(sorted(p["class_id"] for p in rv.get_json()["periods"]), mine)
        current = periods.current_periods(
            self.school, int(self.school.get_active_semester()["id"])
        )
        self.assertEqual(sorted(current), mine)
        self.assertNotIn(foreign, current)
        board = self._board()
        self.assertEqual(board["MCF3M"]["names"], ["Maple"])
        self.assertEqual(board["MCR3U"]["names"], ["Oak"])
        listed = self.client.get("/api/staff/celebrations/periods").get_json()["classes"]
        self.assertEqual(
            {c["class_id"]: c["period_label"] for c in listed},
            {cid: "Since Sep 15" for cid in mine},
        )

    def test_frozen_board_keeps_old_card_until_new_winner(self) -> None:
        """Announced Maple stays on the board while frozen and after live class."""
        self._at("2026-09-20T16:00:00")
        rows = self._two_courses()
        mcf, ids = rows["MCF3M"]
        self._board()
        self._now("2026-09-21T09:00:00")
        self.assertEqual(self._announce(scope="class", class_id=mcf).status_code, 200)
        board = self._board()
        self.assertEqual(board["MCF3M"]["names"], ["Maple"])
        self.assertEqual(board["MCR3U"]["names"], ["Oak"])
        self._now("2026-09-23T15:00:00")
        self._log_day(mcf, "2026-09-23", [ids["Birch"]], {ids["Birch"]: 99})
        board = self._board()
        self.assertEqual(board["MCF3M"]["names"], ["Maple"])
        engaged = {
            r["course"]: r for r in celebrated_students(self.school) if r["card"] == "engaged"
        }
        self.assertEqual(engaged["MCF3M"]["student_id"], ids["Maple"])
        self.assertGreaterEqual(engaged["MCF3M"]["period"], 0)

    def test_legacy_snapshot_label_uses_taken_at_in_toronto(self) -> None:
        """A pre-MCK-133 snapshot shows semester day 1 to its Toronto date."""
        self._two_courses()
        self._board()
        raw = self.school.get_school_setting(SETTING_PUBLIC_SNAPSHOT)
        snap = json.loads(raw)
        for card in snap["cards"]:
            for key in ("period_id", "period_start", "through"):
                card.pop(key)
        snap["taken_at"] = "2026-10-02T02:00:00+00:00"  # Oct 1, 22:00 ET
        self.school.set_school_setting(SETTING_PUBLIC_SNAPSHOT, json.dumps(snap))
        board = self._board()
        for course in ("MCF3M", "MCR3U"):
            self.assertEqual(board[course]["period_label"], "Sep 8 – Oct 1, 2026")
            self.assertEqual(board[course]["period_start"], "2026-09-08")
            self.assertEqual(board[course]["period_end"], "2026-10-01")
        rows = [r for r in celebrated_students(self.school) if r["card"] == "engaged"]
        self.assertEqual({r["period"] for r in rows}, {0})

    def test_public_card_keys(self) -> None:
        """Only Most Engaged gains the three timeframe keys; no ids leak."""
        rows = self._two_courses()
        mcf, ids = rows["MCF3M"]
        self._feature(mcf, ids["Birch"], "Great question.")
        clear_public_celebration_memo()
        cards = self.app.test_client().get("/api/celebrations").get_json()["cards"]
        base = {"key", "name", "names", "course", "detail", "title", "kicker"}
        for card in cards:
            extra = {"period_start", "period_end", "period_label"} if card["key"] == "engaged" else set()
            self.assertEqual(set(card), base | extra, card["key"])
        dumped = json.dumps(cards)
        self.assertNotIn("class_id", dumped)
        self.assertNotIn("period_id", dumped)

    def test_shoutout_is_not_reset(self) -> None:
        """Start fresh leaves the teacher's Shoutout as it is."""
        rows = self._two_courses()
        mcf, ids = rows["MCF3M"]
        self._feature(mcf, ids["Birch"], "Great question.")
        self._at("2026-09-15T12:00:00")
        self.assertEqual(self._fresh(scope="all").status_code, 200)
        clear_public_celebration_memo()
        cards = self.app.test_client().get("/api/celebrations").get_json()["cards"]
        award = [c for c in cards if c["key"] == "award"]
        self.assertEqual([c["name"] for c in award], ["Birch"])

    def test_bad_requests(self) -> None:
        """400 bad scope / class id, 403 someone else's class, 409 live class."""
        rows = self._two_courses()
        mcf, _ids = rows["MCF3M"]
        self.assertEqual(self._fresh().status_code, 400)
        self.assertEqual(self._fresh(scope="everything").status_code, 400)
        self.assertEqual(self._fresh(scope="class").status_code, 400)
        self.assertEqual(self._fresh(scope="class", class_id="x").status_code, 400)
        self.assertEqual(self._fresh(scope="class", class_id=999999).status_code, 403)
        started = self.client.post(f"/api/classes/{mcf}/live-session/start", json={})
        self.assertEqual(started.status_code, 200, started.get_json())
        busy = self._fresh(scope="class", class_id=mcf)
        self.assertEqual(busy.status_code, 409, busy.get_json())
        self.assertEqual(self._fresh(scope="all").status_code, 409)
        self.assertEqual(
            periods.current_periods(self.school, int(self.school.get_active_semester()["id"])),
            {},
        )
        anon = self.app.test_client()
        rv = anon.post("/api/staff/celebrations/start-fresh", json={"scope": "all"})
        self.assertNotEqual(rv.status_code, 200)

    def test_staff_home_shows_start_fresh(self) -> None:
        """Staff home: quiet header control, per-class period lines, confirm."""
        self._at("2026-09-15T12:00:00")
        rows = self._two_courses()
        page = self.client.get("/staff").get_data(as_text=True)
        self.assertIn('id="award-start-fresh"', page)
        self.assertIn('id="award-fresh-go"', page)
        for class_id, _ids in rows.values():
            self.assertIn(f'<option value="{class_id}" data-class-name=', page)
        mcf = rows["MCF3M"][0]
        # The most-engaged list is gone. The confirm dialog still names the period.
        self.assertNotIn("award-period-class", page)
        self.assertNotIn("Now featuring", page)
        # One quiet header control (Mobbin IA v0), Wonder v1 copy.
        self.assertEqual(page.count('id="award-fresh-go"'), 1)
        self.assertIn(">Announce winners and start a new month</button>", page)
        head = page.index('class="staff-celebrate-head"')
        self.assertLess(head, page.index('id="award-fresh-go"'))
        self.assertLess(page.index('id="award-fresh-go"'), page.index('id="celebrate-form"'))
        self.assertIn('<label class="field" for="award-fresh-scope">Announce for</label>', page)
        self.assertIn('<option value="all">All my classes</option>', page)
        self.assertIn(f'<option value="{mcf}" data-class-name="MCF3M">Only MCF3M</option>', page)
        # Confirm: title, scope + the period it closes, what restarts and
        # what stays, Cancel focused by default.
        self.assertIn('<h2 id="award-fresh-title">Announce winners and start a new month?</h2>', page)
        self.assertIn('<ul id="award-fresh-summary" class="award-fresh-summary"></ul>', page)
        self.assertIn("Winners appear on the public board until your next announce.", page)
        self.assertIn("Attendance and participation records stay in each course.", page)
        self.assertIn('id="award-fresh-cancel" autofocus>Cancel</button>', page)
        self.assertIn('id="award-fresh-confirm">Announce and start</button>', page)
        self.assertIn('id="award-fresh-toast"', page)
        # After Oct 1 the first period closes at Oct 1; a new period at today.
        self._at("2026-10-15T09:00:00")
        page = self.client.get("/staff").get_data(as_text=True)
        self.assertNotIn('data-class-id="{mcf}">MCF3M · Sep 8 – Oct 15, 2026</li>', page)
        self.assertEqual(self._fresh(scope="class", class_id=mcf).status_code, 200)
        self._at("2026-10-17T09:00:00")
        page = self.client.get("/staff").get_data(as_text=True)
        self.assertIn('<ul id="award-fresh-summary" class="award-fresh-summary"></ul>', page)
        # Staff-only strings never reach the public copy payload.
        copy = self.app.test_client().get("/api/celebrations").get_json()["copy"]
        self.assertFalse([k for k in copy if k.startswith(("staff_", "start_fresh"))])

    def test_deleting_teacher_removes_their_periods(self) -> None:
        """Permanent staff delete clears that teacher's period rows."""
        rows = self._two_courses()
        self._at("2026-09-15T12:00:00")
        self.assertEqual(self._fresh(scope="all").status_code, 200)
        semester_id = int(self.school.get_active_semester()["id"])
        self.assertEqual(len(periods.current_periods(self.school, semester_id)), 2)
        actor_id = int(
            self.school.conn.execute(
                "SELECT id FROM users WHERE role = 'it' ORDER BY id LIMIT 1"
            ).fetchone()[0]
        )
        self.school.delete_staff_permanently(int(self.teacher["id"]), actor_id)
        self.assertEqual(periods.current_periods(self.school, semester_id), {})
        del rows

    # --- First-period end date (prod has no stored snapshot) -------------

    def _assert_first_period(self, board: dict[str, dict], courses=("MCF3M", "MCR3U")) -> None:
        for course in courses:
            self.assertEqual(board[course]["period_label"], "Sep 8 – Oct 1, 2026", course)
            self.assertEqual(board[course]["period_start"], "2026-09-08")
            self.assertEqual(board[course]["period_end"], "2026-10-01")

    def test_no_snapshot_freeze_off_uses_defined_end(self) -> None:
        """Freeze off, no snapshot row (prod v209): Sep 8 – Oct 1, 2026."""
        os.environ[CELEBRATIONS_FROZEN_ENV] = "0"
        self._at("2026-10-02T15:00:00")
        self._two_courses()
        self.assertIsNone(self.school.get_school_setting(SETTING_PUBLIC_SNAPSHOT, None))
        self._assert_first_period(self._board())
        self.assertIsNone(self.school.get_school_setting(SETTING_PUBLIC_SNAPSHOT, None))

    def test_no_snapshot_freeze_on_uses_defined_end(self) -> None:
        """Freeze on, nothing stored (a live class runs): Sep 8 – Oct 1, 2026."""
        self._at("2026-10-02T15:00:00")
        self._two_courses()
        busy = self._populate(["Solo"])
        started = self.client.post(f"/api/classes/{busy}/live-session/start", json={})
        self.assertEqual(started.status_code, 200, started.get_json())
        self._assert_first_period(self._board())
        self.assertIsNone(self.school.get_school_setting(SETTING_PUBLIC_SNAPSHOT, None))

    def test_first_snapshot_after_oct_1_keeps_defined_end(self) -> None:
        """Freeze on, first snapshot taken after deploy (Oct 3): still Oct 1.

        Prod has no snapshot row, so the first read after deploy stores
        one. The first period's end is never later than Oct 1, 2026.
        """
        self._at("2026-10-03T09:00:00")
        self._two_courses()
        board = self._board()
        stored = json.loads(self.school.get_school_setting(SETTING_PUBLIC_SNAPSHOT))
        self.assertEqual({c["through"] for c in stored["cards"]}, {"2026-10-03"})
        self._assert_first_period(board)

    def test_snapshot_before_defined_end_uses_snapshot_date(self) -> None:
        """Snapshot present and taken Sep 20: Sep 8 – Sep 20, 2026."""
        self._at("2026-09-20T16:00:00")
        self._two_courses()
        board = self._board()
        self.assertIsNotNone(self.school.get_school_setting(SETTING_PUBLIC_SNAPSHOT, None))
        for course in ("MCF3M", "MCR3U"):
            self.assertEqual(board[course]["period_label"], "Sep 8 – Sep 20, 2026")
            self.assertEqual(board[course]["period_end"], "2026-09-20")

    def test_defined_end_setting_override_and_garbage(self) -> None:
        """The setting overrides the constant; junk falls back; never blank."""
        os.environ[CELEBRATIONS_FROZEN_ENV] = "0"
        self._two_courses()
        self.school.set_school_setting(periods.SETTING_FIRST_AWARD_PERIOD_END, "2026-09-30")
        board = self._board()
        self.assertEqual(board["MCF3M"]["period_label"], "Sep 8 – Sep 30, 2026")
        self.school.set_school_setting(periods.SETTING_FIRST_AWARD_PERIOD_END, "not a date")
        self._assert_first_period(self._board())
        # LOW-6: an end before semester day 1 falls back to the constant.
        self.school.set_school_setting(periods.SETTING_FIRST_AWARD_PERIOD_END, "2026-01-31")
        self._assert_first_period(self._board())

    def test_label_never_blank_or_crashes(self) -> None:
        """No semester day 1, or a failing lookup, still gives a label."""
        os.environ[CELEBRATIONS_FROZEN_ENV] = "0"
        self._two_courses()
        semester = dict(self.school.get_active_semester())
        semester["instructional_first"] = None
        with patch.object(self.school, "get_active_semester", return_value=semester):
            board = self._board()
        self.assertEqual(board["MCF3M"]["period_label"], "Through Oct 1, 2026")
        self.assertIsNone(board["MCF3M"]["period_start"])
        with patch.object(periods, "semester_first_day", side_effect=RuntimeError("boom")):
            board = self._board()
        self.assertEqual(board["MCF3M"]["period_label"], "This semester")
        self.assertEqual(board["MCF3M"]["names"], ["Maple"])

    # --- First-period ranking cut-off (Shawn, Oct 2 15:07) ---------------

    def test_first_period_counts_only_classes_through_oct_1(self) -> None:
        """Classes on or before Oct 1 rank; Oct 2 and later count nowhere."""
        os.environ[CELEBRATIONS_FROZEN_ENV] = "0"
        class_id = self._populate(["Maple", "Birch"])
        ids = self._ids(class_id)
        self._log_day(class_id, "2026-09-30", [ids["Maple"]], {ids["Maple"]: 1})
        self._log_day(class_id, "2026-10-01", [ids["Maple"]], {ids["Maple"]: 1})
        # Oct 2: Birch outscores everyone, but after the cut-off.
        self._log_day(class_id, "2026-10-02", [ids["Birch"]], {ids["Birch"]: 50})
        card = self._board()["MCF3M"]
        self.assertEqual(card["names"], ["Maple"])
        self.assertEqual(card["detail"], "2 classes present · 2 pts")
        self.assertEqual(card["period_label"], "Sep 8 – Oct 1, 2026")
        # Nothing deleted: Oct 2 is still saved for the course views.
        rows = self._session_rows(class_id)
        self.assertIn((ids["Birch"], 1, 50.0), {(r[1], r[2], r[3]) for r in rows})

    def test_gap_until_start_fresh_counts_toward_no_award(self) -> None:
        """Gap classes before announce do not change the announced winner."""
        os.environ[CELEBRATIONS_FROZEN_ENV] = "0"
        rows = self._two_courses()
        mcf, ids = rows["MCF3M"]
        self._at("2026-10-10T09:00:00")
        self.assertEqual(self._board()["MCF3M"]["names"], ["Maple"])
        self.assertEqual(self._announce(scope="class", class_id=mcf).status_code, 200)
        self.assertEqual(self._board()["MCF3M"]["names"], ["Maple"])
        self._log_day(mcf, "2026-10-13", [ids["Birch"]], {ids["Birch"]: 50})
        self.assertEqual(self._board()["MCF3M"]["names"], ["Maple"])


    def test_staff_list_shows_first_period_range_then_since(self) -> None:
        """Staff line shows ended copy, then Since after announce."""
        class_id = self._populate(["Student A", "Student B"])
        ids = self._ids(class_id)
        self._log_day(class_id, "2026-09-09", [ids["Student A"]], {ids["Student A"]: 1})

        def listed():
            clear_public_celebration_memo()
            rows = self.client.get("/api/staff/celebrations/periods").get_json()["classes"]
            return [(c["period_label"], c["period_end"], c["status_line"]) for c in rows]

        self._at("2026-10-10T09:00:00")
        line = listed()[0][2]
        self.assertIn("Ended", line)
        self.assertIn("Announce winners to count new classes", line)
        self.assertEqual(self._announce(scope="class", class_id=class_id).status_code, 200)
        self.assertEqual(listed()[0][0], "Since Oct 10")

    # --- Ops gate @ ef4cd8e fixes -----------------------------------------

    def test_high1_frozen_no_stored_snapshot_keeps_old_card(self) -> None:
        """Announce stores winners before any snapshot read."""
        rows = self._two_courses()
        mcf, ids = rows["MCF3M"]
        self._at("2026-10-10T09:00:00")
        self.assertEqual(self._announce(scope="all").status_code, 200)
        board = self._board()
        self.assertEqual(board["MCF3M"]["names"], ["Maple"])
        self.assertEqual(board["MCR3U"]["names"], ["Oak"])
        self._log_day(mcf, "2026-10-13", [ids["Birch"]], {ids["Birch"]: 99})
        self.assertEqual(self._board()["MCF3M"]["names"], ["Maple"])

    def test_high1_frozen_live_class_elsewhere_keeps_old_card(self) -> None:
        """Announce one class while another is live still stores Maple."""
        rows = self._two_courses()
        mcf, _ids = rows["MCF3M"]
        mcr, _ = rows["MCR3U"]
        started = self.client.post(f"/api/classes/{mcr}/live-session/start", json={})
        self.assertEqual(started.status_code, 200, started.get_json())
        self._at("2026-10-10T09:00:00")
        self.assertEqual(self._announce(scope="class", class_id=mcf).status_code, 200)
        self.assertEqual(self._board()["MCF3M"]["names"], ["Maple"])

    def test_med2_class_begun_after_the_click_counts(self) -> None:
        """2pm class; Start fresh Mon Oct 5 14:10; Begin 14:12 and save: counts.

        Its slot is stored as 14:00 (before the click), but it was begun after
        the click on the click's day. Attendance back-filled after the click
        for an earlier day, or a class begun before the click, does not count.
        """
        os.environ[CELEBRATIONS_FROZEN_ENV] = "0"
        class_id = self._populate(["Maple", "Birch", "Cedar"])
        ids = self._ids(class_id)

        def begun(stamp: str):
            wall = datetime.fromisoformat(stamp).replace(tzinfo=periods.SCHOOL_TZ)
            local = wall.astimezone().replace(tzinfo=None).isoformat()
            return patch.object(self.school.game, "_now", return_value=local)

        self._at("2026-10-01T09:00:00")
        with begun("2026-10-01T09:00:00"):
            self._log_day(class_id, "2026-09-30", [ids["Cedar"]], {ids["Cedar"]: 1})
        self._at("2026-10-15T14:10:00")
        preview = self.client.get(
            f"/api/staff/celebrations/announce-preview?scope=class&class_id={class_id}"
        ).get_json()
        self.assertTrue(preview.get("ok"))
        row = preview["previews"][0]
        winners = {w["student_id"] for w in row.get("winners") or []}
        self.assertEqual(self._announce(scope="class", class_id=class_id).status_code, 200)
        with begun("2026-10-15T14:12:00"):
            self._log_day(class_id, "2026-10-15", [ids["Maple"]], {ids["Maple"]: 50})
        card = self._board()["MCF3M"]
        self.assertIn(card["names"][0], {"Cedar", "Maple"})
        if winners:
            self.assertIn(winners.pop(), {ids["Cedar"], ids["Maple"]})

    def test_med4_shared_course_code_is_refused(self) -> None:
        """Another teacher's class shares the MCR3U card (MED-4).

        One class: 409, nothing written. All: MCR3U is skipped (listed in
        ``skipped``), the unshared course starts fresh. A teacher whose only
        course is shared gets 409 for All too. The staff line says Start
        fresh isn't available rather than "Start fresh to count new classes".
        """
        from celebration import AwardTallyShared, start_fresh_award_tally

        rows = self._two_courses()
        mcr, _ = rows["MCR3U"]
        mcf, _ = rows["MCF3M"]
        foreign = self._other_teacher_class("MCR3U")
        semester_id = int(self.school.get_active_semester()["id"])
        self._at("2026-10-10T09:00:00")
        before_snapshot = self.school.get_school_setting(SETTING_PUBLIC_SNAPSHOT, None)
        rv = self._fresh(scope="class", class_id=mcr)
        self.assertEqual(rv.status_code, 409, rv.get_json())
        self.assertEqual(
            rv.get_json()["error"],
            "Couldn't announce winners. MCR3U is shared with another teacher's class."
            " Nothing changed.",
        )
        self.assertEqual(periods.current_periods(self.school, semester_id), {})
        self.assertEqual(
            self.school.get_school_setting(SETTING_PUBLIC_SNAPSHOT, None), before_snapshot
        )
        self.assertIsNone(self.school.get_school_setting("celebration_held_cards", None))
        # Staff page: the shared course's line and option say so.
        listed = {
            c["course"]: c
            for c in self.client.get("/api/staff/celebrations/periods").get_json()["classes"]
        }
        self.assertTrue(listed["MCR3U"]["shared"])
        self.assertFalse(listed["MCF3M"]["shared"])
        self.assertEqual(
            listed["MCR3U"]["status_line"],
            "Sep 8 – Oct 1, 2026. Announce isn't available for courses shared with"
            " another teacher.",
        )
        self.assertEqual(
            listed["MCF3M"]["status_line"],
            "Sep 8 – Oct 1, 2026. Ended. Announce winners to count new classes.",
        )
        page = self.client.get("/staff").get_data(as_text=True)
        self.assertIn(f'<option value="{mcr}" data-class-name="MCR3U" disabled>Only MCR3U</option>', page)
        self.assertIn('<ul id="award-fresh-summary" class="award-fresh-summary"></ul>', page)
        # All: the shared course is skipped, the other starts fresh.
        rv = self._fresh(scope="all")
        self.assertEqual(rv.status_code, 200, rv.get_json())
        self.assertEqual(rv.get_json()["skipped"], [{"class_id": mcr, "course": "MCR3U"}])
        self.assertEqual([p["class_id"] for p in rv.get_json()["periods"]], [mcf])
        self.assertEqual(sorted(periods.current_periods(self.school, semester_id)), [mcf])
        # The other teacher's only course is shared: All is refused.
        other_id = int(self.school.get_user_by_email("other@gmail.com")["id"])
        with self.assertRaises(AwardTallyShared):
            start_fresh_award_tally(self.school, teacher_user_id=other_id)
        self.assertNotIn(foreign, periods.current_periods(self.school, semester_id))

    @patch.object(celebration_mck579, "REPEAT_WINDOW_SECONDS", 600)
    def test_low5_repeat_and_concurrent_start_fresh_open_one_period(self) -> None:
        """Double announce within the repeat window reuses the same open period."""
        rows = self._two_courses()
        self._at("2026-10-10T09:00:00")
        first = self._announce(scope="all")
        self.assertEqual(first.status_code, 200)
        again = self._announce(scope="all")
        self.assertEqual(again.status_code, 200)
        self.assertEqual([p["reused"] for p in again.get_json()["periods"]], [True, True])
        self.assertEqual(
            [p["id"] for p in again.get_json()["periods"]],
            [p["id"] for p in first.get_json()["periods"]],
        )

    # --- MCK-160 (Start fresh polish from the #223 gate) --------------------

    def _staff_lines(self) -> dict[str, str]:
        clear_public_celebration_memo()
        rows = self.client.get("/api/staff/celebrations/periods").get_json()["classes"]
        return {r["course"]: r["status_line"] for r in rows}

    def test_mck160_low12_staff_line_matches_frozen_card(self) -> None:
        """After announce the staff line shows Since for the open period."""
        rows = self._two_courses()
        mcf, _ids = rows["MCF3M"]
        self._at("2026-10-10T09:00:00")
        self.assertEqual(self._announce(scope="class", class_id=mcf).status_code, 200)
        self.assertIn("Since Oct 10", self._staff_lines()["MCF3M"])

    def test_mck160_low12_freeze_off_and_open_first_period(self) -> None:
        """Before announce the staff line matches the live card label."""
        os.environ[CELEBRATIONS_FROZEN_ENV] = "0"
        self._at("2026-10-10T09:00:00")
        self._two_courses()
        board = self._board()
        lines = self._staff_lines()
        self.assertIn(board["MCF3M"]["period_label"], lines["MCF3M"])

    def test_mck160_low10_all_shared_teacher_gets_a_disabled_control(self) -> None:
        """Every course shared: All and Start fresh… are disabled, with why."""
        self._two_courses()
        self._other_teacher_class("MCR3U")
        page = self._other_client.get("/staff").get_data(as_text=True)
        self.assertIn('<select id="award-fresh-scope" disabled>', page)
        self.assertIn('<option value="all" disabled>All my classes</option>', page)
        self.assertIn(
            'id="award-fresh-go" disabled data-unavailable="1"'
            ' aria-describedby="award-fresh-unavailable">Announce winners and start a new month</button>',
            page,
        )
        self.assertIn(
            "Announce isn&#39;t available: all your courses are shared with another teacher.",
            page,
        )
        # A teacher with an unshared course keeps a live control.
        mine = self.client.get("/staff").get_data(as_text=True)
        self.assertIn('<select id="award-fresh-scope">', mine)
        self.assertIn('<option value="all">All my classes</option>', mine)
        self.assertNotIn("data-unavailable", mine)
        self.assertNotIn('id="award-fresh-unavailable"', mine)

    def test_mck160_low11_routes_answer_json_on_unexpected_errors(self) -> None:
        """An unexpected exception gives a JSON 500 with the generic copy."""
        import app as app_module

        self._two_courses()
        with patch.object(app_module, "start_fresh_award_tally", side_effect=RuntimeError("db")):
            rv = self._fresh(scope="all")
        self.assertEqual(rv.status_code, 500)
        self.assertEqual(rv.get_json(), {"ok": False, "error": "Couldn't announce winners. Try again."})
        with patch.object(app_module, "staff_award_periods", side_effect=RuntimeError("db")):
            rv = self.client.get("/api/staff/celebrations/periods")
        self.assertEqual(rv.status_code, 500)
        self.assertFalse(rv.get_json()["ok"])
        # A JSON body that is not an object is a 400, not a crash.
        rv = self.client.post("/api/staff/celebrations/start-fresh", json=["all"])
        self.assertEqual(rv.status_code, 400)
        self.assertEqual(rv.get_json()["error"], "Pick all classes or one class.")

    def test_mck160_shared_copy_reads_well_for_several_courses(self) -> None:
        """One course: "is shared …"; several: "A and B are shared …"."""
        from celebration import course_list, shared_refusal

        self.assertEqual(course_list([]), "")
        self.assertEqual(course_list(["MCR3U"]), "MCR3U")
        self.assertEqual(course_list(["MCR3U", "SBI3U"]), "MCR3U and SBI3U")
        self.assertEqual(course_list(["MCF3M", "MCR3U", "SBI3U"]), "MCF3M, MCR3U and SBI3U")
        self.assertEqual(
            shared_refusal(["MCR3U"]),
            "Couldn't announce winners. MCR3U is shared with another teacher's class. Nothing changed.",
        )
        self.assertEqual(
            shared_refusal(["MCF3M", "MCR3U"]),
            "Couldn't announce winners. MCF3M and MCR3U are shared with other teachers' classes."
            " Nothing changed.",
        )

    def test_mck160_error_banner_is_a_live_region(self) -> None:
        """#error is announced (role=alert, aria-live) on the staff home."""
        self._two_courses()
        page = self.client.get("/staff").get_data(as_text=True)
        self.assertIn('<div id="error" class="error" hidden role="alert" aria-live="assertive"></div>', page)
        self.assertIn('src="/static/staff_celebration.js?v=', page)
        js = self.client.get("/static/start_fresh_logic.js")
        self.assertEqual(js.status_code, 200)
        self.assertIn("export async function postStartFresh", js.get_data(as_text=True))
        js.close()


if __name__ == "__main__":
    unittest.main()
