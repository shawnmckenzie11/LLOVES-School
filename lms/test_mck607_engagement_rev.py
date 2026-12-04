#!/usr/bin/env python3
"""MCK-607: cross-worker ``engagement_rev``, tier-1 chip guards, and poll limits."""

from __future__ import annotations

import logging
import threading
import time
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock
LMS_DIR = Path(__file__).resolve().parent
REPO = LMS_DIR.parent
sys.path.insert(0, str(LMS_DIR))
sys.path.insert(0, str(REPO))

os.environ.pop("GOOGLE_CLIENT_ID", None)
os.environ.setdefault("ALLOW_DEV_VERIFICATION_CODE", "1")

from app import create_app  # noqa: E402
from engagement_events import now_iso  # noqa: E402
from live_engagement_rev import (  # noqa: E402
    live_card_engagement_epoch,
    read_session_engagement_rev,
)
from live_news_wire import _clean_event  # noqa: E402
from school_db import SchoolDB  # noqa: E402
from test_live_class_backend_state import metadata_fixture  # noqa: E402
from test_mck556_votable_picker import VotePickerFixture  # noqa: E402
from vote_build import vote_bonus_adjustment  # noqa: E402

# Fan-out guard: digest subselects (15) + scoped tail SQL budget (42) = 57.
STAMP_DIGEST_SUBQUERY_COUNT = 15
POLL_STAMP_RUNTIME_BUDGET = 42
POLL_STAMP_STATEMENT_BUDGET = STAMP_DIGEST_SUBQUERY_COUNT + POLL_STAMP_RUNTIME_BUDGET


def _stamp_function_sources() -> tuple[str, str]:
    """Return ``live_student_poll_stamp`` and ``_live_student_card`` source text."""
    mod = Path(LMS_DIR / "school_db.py").read_text(encoding="utf-8")
    poll_start = mod.find("def live_student_poll_stamp")
    poll_end = mod.find("def _session_timer_stamp_token", poll_start)
    poll_body = mod[poll_start:poll_end]
    card_start = mod.find("def _live_student_card")
    card_end = mod.find("def student_group_engagement_display", card_start)
    card_body = mod[card_start:card_end]
    return poll_body, card_body


def _stamp_digest_subquery_count() -> int:
    """Count scalar ``SELECT`` arms inside the stamp digest SQL."""
    poll_body, _ = _stamp_function_sources()
    match = re.search(
        r'_stamp_digest_conn\(\)\.execute\(\s*"""(.*?)"""',
        poll_body,
        re.DOTALL,
    )
    if match is None:
        return 0
    return len(re.findall(r"\bSELECT\b", match.group(1), re.IGNORECASE))


def poll_stamp_statement_count(
    school: Any, session_id: int, class_id: int, student_id: int
) -> int:
    """Count sqlite statements for one scoped student poll stamp."""
    counts: list[str] = []

    def trace(sql: str) -> None:
        if sql.strip():
            counts.append(sql)

    conns = [school.conn, school.game.conn, school._stamp_digest_conn()]
    eng = getattr(school, "engagement", None)
    if eng is not None and hasattr(eng, "conn"):
        conns.append(eng.conn)
    for conn in conns:
        conn.set_trace_callback(trace)
    try:
        school.live_student_poll_stamp(session_id, class_id, student_id)
    finally:
        for conn in conns:
            conn.set_trace_callback(None)
    return len(counts)


def assert_engagement_rev_partition(test: unittest.TestCase) -> None:
    """``engagement_rev`` belongs on the live card bundle, not the poll stamp."""
    poll_body, card_body = _stamp_function_sources()
    test.assertNotIn("engagement_rev", poll_body)
    test.assertIn("engagement_rev", card_body)
    test.assertEqual(_stamp_digest_subquery_count(), STAMP_DIGEST_SUBQUERY_COUNT)
    test.assertEqual(POLL_STAMP_STATEMENT_BUDGET, 57)


class Mck607LiveFixture(unittest.TestCase):
    """Minimal live session fixture (avoids importing whole backend suites)."""

    def setUp(self) -> None:
        logging.disable(logging.WARNING)
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.app = create_app(
            db_path=root / "lloves.sqlite",
            data_dir=root,
            testing=True,
        )
        self.school = self.app.config["SCHOOL_DB"]
        self.school.activate_from_semester_json()
        self.teacher = self.school.register_staff("teacher@gmail.com")
        self.offering = self.school.assign_course(
            teacher_user_id=int(self.teacher["id"]), ontario_code="MCF3M"
        )
        created = self.school.game.create_class(
            year="2026/27",
            semester="Semester 1",
            course_code="MCF3M",
            days_preset="M/W/F",
            time_label="2:00pm",
            codenames=["Aspen", "Birch", "Cedar", "Maple"],
            offering_id=int(self.offering["id"]),
            teacher_user_id=int(self.teacher["id"]),
        )
        self.class_id = int(created["id"])
        live = self.school.start_live_class_session(
            self.class_id, int(self.teacher["id"])
        )
        self.session_id = int(live["id"])
        with self.school.game._lock:
            self.student_ids = [
                int(row[0])
                for row in self.school.game.conn.execute(
                    "SELECT id FROM students WHERE class_id = ? ORDER BY id",
                    (self.class_id,),
                ).fetchall()
            ]
        self.school.live_class_metadata_for_session = lambda _session_id: (
            metadata_fixture()
        )

    def tearDown(self) -> None:
        logging.disable(logging.NOTSET)
        self.school.close()
        self.tmp.cleanup()

    def _begin_and_join(self, count: int = 2) -> None:
        """Mark attendance and join students."""
        self.school.game.begin_game(self.class_id)
        for student_id in self.student_ids[:count]:
            self.school.join_live_class_session(
                self.session_id,
                int(student_id),
                codename=str(
                    self.school.game.conn.execute(
                        "SELECT codename FROM students WHERE id = ?",
                        (int(student_id),),
                    ).fetchone()[0]
                ),
            )


class Mck607CrossWorkerPollTests(Mck607LiveFixture):
    """Two SchoolDB handles: write on one, read tier-1 on the other."""

    def _peer(self) -> SchoolDB:
        return SchoolDB(
            self.school.db_path,
            self.school.data_dir,
            live_database_url="",
        )

    def _publish_q_one(self) -> dict[str, Any]:
        items = self.school.ensure_live_session_items(self.session_id)
        q1 = next(row for row in items if row["item_id"] == "q-one")
        return self.school.publish_live_session_item(
            self.session_id, int(q1["id"]), publish_mode="individual"
        )

    def test_answer_on_worker_a_shows_one_of_one_on_worker_b(self) -> None:
        """Student A submits on worker A; worker B reads 1/1 for A."""
        self._begin_and_join(2)
        published = self._publish_q_one()
        prompt = self.school._prompt_for_live_item(published)
        assert prompt is not None
        a_id = int(self.student_ids[0])
        worker_a = self.school
        worker_b = self._peer()
        worker_a.submit_live_prompt_response(
            int(prompt["id"]), a_id, {"choice": "A"}
        )
        worker_a.flush_engagement_rev_bumps()
        fields = worker_b.student_live_engagement_fields(
            self.class_id, self.session_id, a_id
        )
        self.assertEqual(str(fields.get("tier1") or ""), "1/1")
        worker_b.close()

    def test_unchanged_poll_returns_engagement_patch_when_rev_moves(self) -> None:
        """Stamp steady + higher ``engagement_rev`` yields a tier-1 patch."""
        self._begin_and_join(2)
        published = self._publish_q_one()
        prompt = self.school._prompt_for_live_item(published)
        assert prompt is not None
        sid = int(self.student_ids[0])
        before = self.school.assemble_student_live_payload(
            self.session_id, self.class_id, sid
        )
        seq = int(before.get("state_seq") or 0)
        stamp = str(before.get("stamp") or "")
        old_rev = int(before.get("engagement_rev") or 0)
        self.school.submit_live_prompt_response(
            int(prompt["id"]), sid, {"choice": "B"}
        )
        self.school.flush_engagement_rev_bumps()
        short = self.school.student_live_poll_unchanged(
            self.session_id,
            self.class_id,
            seq,
            stamp,
            student_id=sid,
            engagement_rev=old_rev,
        )
        self.assertIsNone(short)
        patch = self.school.student_live_engagement_poll_patch(
            self.class_id, self.session_id, sid
        )
        self.assertGreater(int(patch.get("engagement_rev") or 0), old_rev)
        self.assertIn("/", str((patch.get("me") or {}).get("engagement") or ""))


class Mck607EndReconcileTests(Mck607LiveFixture):
    """Student End / celebrate payloads carry the live card's final tier1."""

    def _publish_q_one(self) -> dict[str, Any]:
        items = self.school.ensure_live_session_items(self.session_id)
        q1 = next(row for row in items if row["item_id"] == "q-one")
        return self.school.publish_live_session_item(
            self.session_id, int(q1["id"]), publish_mode="individual"
        )

    def _submit_one(self) -> int:
        self._begin_and_join(1)
        published = self._publish_q_one()
        prompt = self.school._prompt_for_live_item(published)
        assert prompt is not None
        sid = int(self.student_ids[0])
        self.school.submit_live_prompt_response(
            int(prompt["id"]), sid, {"choice": "A"}
        )
        self.school.flush_engagement_rev_bumps()
        return sid

    def _assert_payload_matches_card(self, sid: int) -> None:
        card = self.school._live_student_card(
            self.class_id, self.session_id, sid
        )
        payload = self.school.assemble_student_live_payload(
            self.session_id, self.class_id, sid
        )
        card_tier = str(card.get("tier1") or "")
        me = payload.get("me") or {}
        payload_tier = str(me.get("engagement") or "")
        self.assertEqual(payload_tier, card_tier)
        self.assertIn("/", card_tier)
        rev = int(payload.get("engagement_rev") if payload.get("engagement_rev") is not None else me.get("engagement_rev") or 0)
        epoch = str(me.get("engagement_epoch") or payload.get("engagement_epoch") or "")
        self.assertEqual(epoch, live_card_engagement_epoch(rev, payload_tier))
        # Explore n/of matching the chip lands in #582 (MCK-608), not this
        # branch's lesson_slides_explore.explore_payload, so it is skipped.

    def test_end_live_class_session_payload_matches_live_card(self) -> None:
        """After end_live_class_session, the student payload matches the card."""
        sid = self._submit_one()
        self.school.end_live_class_session(
            self.session_id, record_participation=True
        )
        self.school.flush_engagement_rev_bumps()
        self._assert_payload_matches_card(sid)

    def test_celebrate_end_payload_matches_live_card(self) -> None:
        """End Class celebration keeps the final tier1 on the student payload."""
        sid = self._submit_one()
        self.school.close_live_class_for_celebration(self.class_id)
        self.school.flush_engagement_rev_bumps()
        payload = self.school.assemble_student_live_payload(
            self.session_id, self.class_id, sid
        )
        self.assertTrue(payload.get("celebrate"))
        self._assert_payload_matches_card(sid)


class Mck607CardRevStampTests(Mck607LiveFixture):
    """Payload engagement_rev is the rev the card was built with."""

    def _publish_q_one(self) -> dict[str, Any]:
        items = self.school.ensure_live_session_items(self.session_id)
        q1 = next(row for row in items if row["item_id"] == "q-one")
        return self.school.publish_live_session_item(
            self.session_id, int(q1["id"]), publish_mode="individual"
        )

    def test_interleaved_rev_bump_keeps_card_rev_with_tier(self) -> None:
        """A bump after events are read must not stamp a newer rev on that tier."""
        self._begin_and_join(1)
        published = self._publish_q_one()
        prompt = self.school._prompt_for_live_item(published)
        assert prompt is not None
        sid = int(self.student_ids[0])
        self.school.submit_live_prompt_response(
            int(prompt["id"]), sid, {"choice": "A"}
        )
        self.school.flush_engagement_rev_bumps()
        # Warm the bundle so the next build is a real rebuild.
        self.school._live_student_card(self.class_id, self.session_id, sid)
        built_revs: list[int] = []
        real_list = self.school.list_engagement_events

        def wrapped(*args: Any, **kwargs: Any) -> Any:
            events = real_list(*args, **kwargs)
            built_revs.append(read_session_engagement_rev(self.school, self.session_id))
            try:
                from live_engagement_rev import queue_engagement_rev_bump
            except ImportError:
                from lms.live_engagement_rev import queue_engagement_rev_bump
            queue_engagement_rev_bump(self.school, self.session_id)
            self.school.flush_engagement_rev_bumps()
            return events

        self.school.bump_live_card_cache(session_id=self.session_id, tier1=False)
        with mock.patch.object(self.school, "list_engagement_events", wrapped):
            payload = self.school.assemble_student_live_payload(
                self.session_id, self.class_id, sid
            )
        self.assertTrue(built_revs)
        card_rev = built_revs[0]
        db_rev = read_session_engagement_rev(self.school, self.session_id)
        self.assertGreater(db_rev, card_rev)
        me = payload.get("me") or {}
        payload_rev = int(
            payload.get("engagement_rev")
            if payload.get("engagement_rev") is not None
            else me.get("engagement_rev") or 0
        )
        tier = str(me.get("engagement") or "")
        self.assertEqual(payload_rev, card_rev)
        self.assertEqual(
            str(me.get("engagement_epoch") or payload.get("engagement_epoch") or ""),
            live_card_engagement_epoch(payload_rev, tier),
        )


class Mck607CardAdoptFlightTests(Mck607LiveFixture):
    """Foreign engagement_rev adoption is throttled and single-flight."""

    def _foreign_bump(self) -> int:
        with self.school._lock:
            self.school.conn.execute(
                """
                UPDATE live_class_sessions
                SET engagement_rev = COALESCE(engagement_rev, 0) + 1
                WHERE id = ?
                """,
                (self.session_id,),
            )
            self.school.conn.commit()
        return read_session_engagement_rev(self.school, self.session_id)

    def test_sixteen_threads_after_one_foreign_bump_rebuild_once(self) -> None:
        """One foreign bump, 16 concurrent readers, one rebuild."""
        self._begin_and_join(1)
        sid = int(self.student_ids[0])
        self.school._live_student_card(self.class_id, self.session_id, sid)
        self.school._live_card_rebuilds = 0
        self._foreign_bump()
        errors: list[BaseException] = []

        def worker() -> None:
            try:
                self.school._live_student_card(self.class_id, self.session_id, sid)
            except BaseException as exc:  # noqa: BLE001 — collect for the parent
                errors.append(exc)

        threads = [threading.Thread(target=worker) for _ in range(16)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(errors, [])
        self.assertEqual(int(getattr(self.school, "_live_card_rebuilds", 0)), 1)

    def test_five_foreign_bumps_in_quarter_second_rebuild_once(self) -> None:
        """The 1s adopt throttle keeps five close bumps to one rebuild."""
        self._begin_and_join(1)
        sid = int(self.student_ids[0])
        self.school._live_student_card(self.class_id, self.session_id, sid)
        self.school._live_card_rebuilds = 0
        started = time.monotonic()
        for _ in range(5):
            self._foreign_bump()
            self.school._live_student_card(self.class_id, self.session_id, sid)
        elapsed = time.monotonic() - started
        self.assertLess(elapsed, 1.0)
        self.assertEqual(int(getattr(self.school, "_live_card_rebuilds", 0)), 1)

    def test_local_cache_bump_rebuilds_inside_adopt_window(self) -> None:
        """A same-process score write is not throttled as a foreign adopt."""
        self._begin_and_join(1)
        sid = int(self.student_ids[0])
        self.school._live_student_card(self.class_id, self.session_id, sid)
        self.school._live_card_rebuilds = 0
        self.school.bump_live_card_cache(session_id=self.session_id, tier1=True)
        self.school.flush_engagement_rev_bumps()
        self.school._live_student_card(self.class_id, self.session_id, sid)
        self.assertEqual(int(getattr(self.school, "_live_card_rebuilds", 0)), 1)


class Mck607EngagementEpochTests(unittest.TestCase):
    """Client/server epoch guards for downward tier-1 paint."""

    def test_live_card_engagement_epoch_tracks_rev_and_tier(self) -> None:
        """A rev or tier change produces a new opaque epoch."""
        high = live_card_engagement_epoch(2, "1/1")
        low = live_card_engagement_epoch(3, "0/1")
        self.assertNotEqual(high, low)
        self.assertEqual(live_card_engagement_epoch(3, "0/1"), "3|0/1")

    def test_cleared_vote_lowers_tier_and_bumps_rev(self) -> None:
        """Removing a tier-1 row drops the fraction and bumps ``engagement_rev``."""
        logging.disable(logging.WARNING)
        tmp = tempfile.TemporaryDirectory()
        root = Path(tmp.name)
        app = create_app(db_path=root / "l.sqlite", data_dir=root, testing=True)
        school = app.config["SCHOOL_DB"]
        school.activate_from_semester_json()
        teacher = school.register_staff("teacher@gmail.com")
        offering = school.assign_course(
            teacher_user_id=int(teacher["id"]), ontario_code="MCF3M"
        )
        class_id = int(
            school.game.create_class(
                year="2026/27",
                semester="Semester 1",
                course_code="MCF3M",
                days_preset="M/W/F",
                time_label="2:00pm",
                codenames=["S1"],
                offering_id=int(offering["id"]),
                teacher_user_id=int(teacher["id"]),
            )["id"]
        )
        stu = int(
            school.game.conn.execute(
                "SELECT id FROM students WHERE class_id = ? LIMIT 1", (class_id,)
            ).fetchone()[0]
        )
        live = school.start_live_class_session(class_id, int(teacher["id"]))
        session_id = int(live["id"])
        school.game.begin_game(class_id)
        school.join_live_class_session(session_id, stu, codename="S1")
        run_key = str(school.get_live_session(session_id)["run_key"])
        school.record_engagement_event(
            "item.offered",
            session_id=session_id,
            class_id=class_id,
            student_id=None,
            item_ref="mc-1",
        )
        school.record_engagement_event(
            "answer.submit",
            session_id=session_id,
            class_id=class_id,
            student_id=stu,
            item_ref="mc-1",
        )
        school.flush_engagement_rev_bumps()
        before_rev = read_session_engagement_rev(school, session_id)
        before = school.student_live_engagement_fields(class_id, session_id, stu)
        self.assertEqual(str(before.get("tier1") or ""), "1/1")
        with school.engagement.lock:
            school.engagement.conn.execute(
                "DELETE FROM engagement_events WHERE run_key = ? AND kind = ?",
                (run_key, "answer.submit"),
            )
            if school.engagement.conn.in_transaction:
                school.engagement.conn.commit()
        school.bump_live_card_cache(session_id=session_id, tier1=True)
        school.flush_engagement_rev_bumps()
        after = school.student_live_engagement_fields(class_id, session_id, stu)
        after_rev = read_session_engagement_rev(school, session_id)
        self.assertEqual(str(after.get("tier1") or ""), "0/1")
        self.assertGreater(after_rev, before_rev)
        epoch_before = live_card_engagement_epoch(before_rev, str(before.get("tier1")))
        epoch_after = live_card_engagement_epoch(after_rev, str(after.get("tier1")))
        self.assertNotEqual(epoch_before, epoch_after)
        school.close()
        logging.disable(logging.NOTSET)
        tmp.cleanup()


class Mck607ListForClassTests(Mck607LiveFixture):
    """``list_for_class`` recent cap keeps newest tier-1 rows."""

    def test_recent_list_keeps_newest_tier1_rows_and_logs_at_limit(self) -> None:
        """>2000 tier-1 events return the newest window and warn once."""
        self._begin_and_join(1)
        session = self.school.get_live_session(self.session_id)
        assert session is not None
        run_key = str(session["run_key"])
        store = self.school.engagement
        base = {
            "class_id": self.class_id,
            "live_session": self.session_id,
            "run_key": run_key,
            "student_id": int(self.student_ids[0]),
            "first_name": "Aspen",
            "team_id": None,
            "ts": now_iso(),
            "payload": {},
        }
        kinds = ("present.join", "answer.submit")
        for index in range(2100):
            store.append(
                {
                    **base,
                    "kind": kinds[index % 2],
                    "item_ref": f"ref-{index}",
                }
            )
        import engagement_events as engagement_mod  # noqa: WPS433

        with mock.patch.object(engagement_mod.logger, "warning") as warned:
            rows = store.list_for_class(
                self.class_id,
                live_session=self.session_id,
                run_key=run_key,
                kinds=kinds,
                recent=True,
                limit=2000,
            )
        self.assertEqual(len(rows), 2000)
        self.assertEqual(int(rows[-1]["item_ref"].split("-")[-1]), 2099)
        warned.assert_called_once()
        self.assertIn("hit limit", str(warned.call_args))


class Mck607EngagementSelfWireTests(unittest.TestCase):
    """News-wire engagement_self keeps the chip paint guard fields."""

    def test_cleaned_engagement_self_keeps_rev_and_epoch(self) -> None:
        """_clean_event must not strip engagement_rev or engagement_epoch."""
        event = _clean_event(
            {
                "type": "engagement_self",
                "student_id": 7,
                "engagement": "1/1",
                "group_engagement": "0/0",
                "engagement_rev": 5,
                "engagement_epoch": "5|1/1",
                "live_session_id": 99,
                "live_run_key": "run-a",
                "codename": "Aspen",
                "email": "hidden@example.com",
            }
        )
        assert event is not None
        self.assertEqual(event["type"], "engagement_self")
        self.assertEqual(int(event["student_id"]), 7)
        self.assertEqual(event["engagement"], "1/1")
        self.assertEqual(event["engagement_rev"], 5)
        self.assertEqual(event["engagement_epoch"], "5|1/1")
        self.assertEqual(int(event["live_session_id"]), 99)
        self.assertEqual(event["live_run_key"], "run-a")
        self.assertNotIn("codename", event)
        self.assertNotIn("email", event)


class Mck607StudentPortalSourceTests(unittest.TestCase):
    """Static guards on student ``/state`` polling and retry."""

    def test_student_portal_poll_timeout_and_abort(self) -> None:
        """Portal uses AbortController, 10s fetch cap, and retry abort."""
        js = (LMS_DIR / "static" / "student-portal.js").read_text(encoding="utf-8")
        self.assertIn("AbortController", js)
        self.assertIn("student_engagement_epoch.js", js)
        self.assertIn("student_state_poll_mck607.js", js)
        self.assertIn("STUDENT_STATE_FETCH_MS", js)
        self.assertIn("createEngagementEpochGuard", js)
        self.assertIn("armStudentStateAbort", js)
        reissue = js.split("function reissueStudentStateOnce()")[1].split(
            "if (window.__llovesLiveLinkOk"
        )[0]
        self.assertIn("studentPollInFlight", reissue)
        self.assertIn("studentStateAbort.abort()", reissue)
        self.assertIn("studentBackoffMs = 0", reissue)
        self.assertIn("STUDENT_RETRY_FLOOR_MS", reissue)
        tick = js.split("async function tick()")[1].split(
            'document.getElementById("live-response")'
        )[0]
        self.assertIn("studentPollInFlight = true", tick)
        self.assertIn("engagement_rev", tick)


class Mck607VoteBonusCrossWorkerTests(VotePickerFixture):
    """Vote MC submit bonus visible on a second worker immediately."""

    def test_vote_bonus_tier1_on_peer_after_submit(self) -> None:
        """Submit credits 0.25; peer ``student_live_engagement_fields`` sees it."""
        built = self._build_colour_vote(texts=["blue", "red"], keep=["blue", "red"])
        worker_a = self.school
        worker_b = SchoolDB(
            self.school.db_path, self.school.data_dir, live_database_url=""
        )
        before = worker_b.student_live_engagement_fields(
            self.class_id, self.session_id, self.ids[0]
        )
        worker_a.submit_live_prompt_response(
            built["vote_prompt"], self.ids[0], {"choice": "A"}
        )
        worker_a.flush_engagement_rev_bumps()
        bonus = vote_bonus_adjustment(
            worker_b, self.class_id, "M1", self.ids[0], counted_runs_only=False
        )
        after = worker_b.student_live_engagement_fields(
            self.class_id, self.session_id, self.ids[0]
        )
        self.assertAlmostEqual(bonus, 0.25, places=2)
        self.assertNotEqual(after.get("tier1"), before.get("tier1"))
        worker_b.close()


class Mck607ClientNodeTests(unittest.TestCase):
    """Node client tests for retry, timeout, and epoch guard."""

    def test_student_engagement_mck607_mjs(self) -> None:
        node = LMS_DIR / "static" / "student_engagement_mck607.test.mjs"
        import subprocess

        result = subprocess.run(
            ["node", str(node)],
            cwd=str(node.parent),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
        self.assertIn("ok", result.stdout)


class Mck607GunicornReproTests(unittest.TestCase):
    """Three-worker gunicorn table repro (opt-in via ``MCK607_GUNICORN=1``)."""

    def test_gunicorn_chip_repro_script(self) -> None:
        if os.environ.get("MCK607_GUNICORN") != "1":
            self.skipTest("Set MCK607_GUNICORN=1 to run the gunicorn repro")
        import subprocess

        script = REPO / "scripts" / "mck607_gunicorn_chip_repro.py"
        result = subprocess.run(
            [sys.executable, str(script)],
            cwd=str(REPO),
            capture_output=True,
            text=True,
            check=False,
            timeout=180,
        )
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
        self.assertIn("finished OK", result.stdout)


class Mck607PollStampPartitionTests(unittest.TestCase):
    """Source-level partition between stamp and live card cache."""

    def test_engagement_rev_not_in_poll_stamp_sql_budget(self) -> None:
        """Poll stamp SQL budget stays at 57 without ``engagement_rev``."""
        assert_engagement_rev_partition(self)


if __name__ == "__main__":
    unittest.main()