#!/usr/bin/env python3
"""MCK-594: per-worker LRU for class-wide student ``/state`` slices."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
import unittest
from types import MappingProxyType
from pathlib import Path
from typing import Any
from unittest import mock

LMS_DIR = Path(__file__).resolve().parent
REPO_ROOT = LMS_DIR.parent
sys.path.insert(0, str(LMS_DIR))
sys.path.insert(0, str(REPO_ROOT))

os.environ.pop("GOOGLE_CLIENT_ID", None)
os.environ.setdefault("ALLOW_DEV_VERIFICATION_CODE", "1")

from app import create_app  # noqa: E402
from student_live_build_cache import (  # noqa: E402
    begin_student_live_build,
    end_student_live_build,
    SHARED_CACHE_TTL_S,
    clear_student_shared_cache,
    freeze_student_shared_slices,
    get_student_shared_slices,
    make_shared_cache_key,
    put_student_shared_slices,
    shared_cache_stats,
)
from test_live_class_backend_state import LiveBackendStateTests  # noqa: E402

_LEAKED = frozenset({"session_points", "points_r1", "first_name", "mood"})


def _canonical(payload: dict[str, Any]) -> str:
    """Stable JSON for byte comparison."""
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)


def _shared_subset(payload: dict[str, Any]) -> dict[str, Any]:
    """Pull class-wide fields students share within one poll generation."""
    keys = (
        "active_media",
        "teacher_state",
        "google_slide",
        "groups",
        "group_controls",
        "live_metadata",
    )
    return {k: payload.get(k) for k in keys}


class Mck594SharedCacheTests(LiveBackendStateTests):
    """Shared LRU behavior and isolation."""

    def setUp(self) -> None:
        super().setUp()
        clear_student_shared_cache()

    def tearDown(self) -> None:
        clear_student_shared_cache()
        super().tearDown()

    def _baseline(self, student_id: int) -> dict[str, Any]:
        """One uncached-equivalent build (fresh LRU)."""
        clear_student_shared_cache()
        return self.school.assemble_student_live_payload(
            self.session_id, self.class_id, student_id
        )

    def test_two_students_share_one_shared_build(self) -> None:
        self._begin_and_join(4)
        self._setup_groups()
        build_calls = 0
        real = self.school._build_student_shared_live_slices

        def counted(*args: Any, **kwargs: Any) -> dict[str, Any]:
            nonlocal build_calls
            build_calls += 1
            return real(*args, **kwargs)

        self.school._build_student_shared_live_slices = counted  # type: ignore[method-assign]
        ids = [int(s) for s in self.student_ids[:2]]
        self.school.assemble_student_live_payload(
            self.session_id, self.class_id, ids[0]
        )
        self.school.assemble_student_live_payload(
            self.session_id, self.class_id, ids[1]
        )
        self.assertEqual(build_calls, 1)

    def test_byte_identical_shared_slices_versus_no_cache(self) -> None:
        self._begin_and_join(4)
        self._setup_groups()
        sid = int(self.student_ids[0])
        ref = self._baseline(sid)
        clear_student_shared_cache()
        cached = self.school.assemble_student_live_payload(
            self.session_id, self.class_id, sid
        )
        self.assertEqual(_canonical(_shared_subset(ref)), _canonical(_shared_subset(cached)))
        self.assertEqual(_canonical(ref), _canonical(cached))

    def test_no_cross_student_leak(self) -> None:
        self._begin_and_join(4)
        self._setup_groups()
        a_id = int(self.student_ids[0])
        b_id = int(self.student_ids[1])
        a = self.school.assemble_student_live_payload(
            self.session_id, self.class_id, a_id
        )
        b = self.school.assemble_student_live_payload(
            self.session_id, self.class_id, b_id
        )
        self.assertNotEqual(a.get("me"), b.get("me"))
        for leaked in _LEAKED:
            blob = json.dumps(b.get("groups") or [])
            self.assertNotIn(leaked, blob)
        for row in a.get("live_items") or []:
            if "my_answer" in row:
                self.assertIsNotNone(row.get("my_answer"))

    def test_stamp_race_skips_cache_store(self) -> None:
        """A stamp bump mid-build must not leave a shared LRU row for the old stamp."""
        self._begin_and_join(2)
        sid = int(self.student_ids[0])
        clear_student_shared_cache()
        stamps = iter(["stamp-before", "stamp-after"])

        def rolling_stamp(*_args: Any, **_kwargs: Any) -> str:
            return next(stamps)

        with mock.patch.object(
            self.school, "live_student_poll_stamp", side_effect=rolling_stamp
        ):
            self.school.assemble_student_live_payload(
                self.session_id, self.class_id, sid
            )
        self.assertEqual(shared_cache_stats(), [])

    def test_mutation_of_returned_slice_does_not_poison_cache(self) -> None:
        self._begin_and_join(3)
        first = int(self.student_ids[0])
        second = int(self.student_ids[1])
        one = self.school.assemble_student_live_payload(
            self.session_id, self.class_id, first
        )
        one["teacher_state"]["eyes_up"] = True
        two = self.school.assemble_student_live_payload(
            self.session_id, self.class_id, second
        )
        self.assertNotEqual(two["teacher_state"].get("eyes_up"), True)

    def test_freeze_rejects_gamification(self) -> None:
        with self.assertRaises(ValueError):
            freeze_student_shared_slices({"gamification": {"x": 1}})

    def test_entry_size_reported_under_budget(self) -> None:
        self._begin_and_join(4)
        self._setup_groups()
        sid = int(self.student_ids[0])
        self.school.assemble_student_live_payload(self.session_id, self.class_id, sid)
        stats = shared_cache_stats()
        self.assertEqual(len(stats), 1)
        entry_bytes = int(stats[0]["entry_bytes"])
        self.assertGreater(entry_bytes, 0)
        self.assertLess(entry_bytes, 512_000, "shared slice entry should stay small on 1 GB VM")

    def test_teacher_state_write_invalidates_class_cache(self) -> None:
        self._begin_and_join(2)
        sid = int(self.student_ids[0])
        self.school.assemble_student_live_payload(self.session_id, self.class_id, sid)
        self.assertEqual(len(shared_cache_stats()), 1)
        self.school.set_live_session_teacher_state(
            self.session_id, stage="round", live_module="M1", live_slot="C2"
        )
        self.assertEqual(shared_cache_stats(), [])

    def test_close_answers_not_skipped_by_shared_cache_build(self) -> None:
        """Timer close belongs on the poll route; LRU build must not call it."""
        self._begin_and_join(2)
        sid = int(self.student_ids[0])
        self.school.assemble_student_live_payload(self.session_id, self.class_id, sid)
        with mock.patch.object(
            self.school,
            "close_answers_if_timer_due",
            wraps=self.school.close_answers_if_timer_due,
        ) as closer:
            self.school.assemble_student_live_payload(self.session_id, self.class_id, sid)
            closer.assert_not_called()

    def test_sweep_not_inside_student_shared_cache_path(self) -> None:
        """Stale attendee sweep runs on staff ``/state``, not student shared LRU."""
        self._begin_and_join(2)
        sid = int(self.student_ids[0])
        with mock.patch.object(
            self.school, "sweep_stale_live_attendees", wraps=self.school.sweep_stale_live_attendees
        ) as sweep:
            self.school.assemble_student_live_payload(self.session_id, self.class_id, sid)
            sweep.assert_not_called()
        with mock.patch.object(
            self.school, "sweep_stale_live_attendees", wraps=self.school.sweep_stale_live_attendees
        ) as sweep:
            self.school.get_live_session_state(self.session_id)
            sweep.assert_called_once()

    def test_staff_path_never_reads_student_shared_cache(self) -> None:
        self._begin_and_join(2)
        before = len(shared_cache_stats())
        self.school.get_live_session_state(self.session_id)
        self.assertEqual(len(shared_cache_stats()), before)

    def test_ended_game_student_groups_empty(self) -> None:
        """Ended games key separately; student ``groups`` must not reuse live teams."""
        self._begin_and_join(4)
        self._setup_groups()
        sid = int(self.student_ids[0])
        _, open_status = self.school._student_shared_game_key(self.class_id)
        self.assertNotIn(open_status, ("ended", "none"))
        self.school.assemble_student_live_payload(self.session_id, self.class_id, sid)
        live_entries = len(shared_cache_stats())
        with self.school.game._lock:
            self.school.game.conn.execute(
                "UPDATE games SET status = 'ended' WHERE class_id = ? AND status != 'ended'",
                (int(self.class_id),),
            )
            self.school.game.conn.commit()
        _, ended_status = self.school._student_shared_game_key(self.class_id)
        self.assertEqual(ended_status, "ended")
        after = self.school.assemble_student_live_payload(
            self.session_id, self.class_id, sid
        )
        self.assertEqual(after.get("groups"), [])
        self.assertGreater(len(shared_cache_stats()), live_entries)

    def test_ended_live_session_student_groups_empty(self) -> None:
        """When the Meet ends, student shared groups must clear."""
        self._begin_and_join(4)
        self._setup_groups()
        sid = int(self.student_ids[0])
        self.school.assemble_student_live_payload(self.session_id, self.class_id, sid)
        self.school.end_live_class_session(self.session_id)
        payload = self.school.assemble_student_live_payload(
            self.session_id, self.class_id, sid
        )
        self.assertEqual(payload.get("groups"), [])

    def test_dirty_build_skips_cache_store(self) -> None:
        """Side effects during a build must not leave a shared LRU entry."""
        self._begin_and_join(2)
        sid = int(self.student_ids[0])
        clear_student_shared_cache()
        real = self.school._build_student_shared_live_slices

        def build_then_invalidate(*args: Any, **kwargs: Any) -> dict[str, Any]:
            slices = real(*args, **kwargs)
            self.school._note_student_shared_cache_write(self.session_id)
            return slices

        self.school._build_student_shared_live_slices = build_then_invalidate  # type: ignore[method-assign]
        self.school.assemble_student_live_payload(self.session_id, self.class_id, sid)
        self.assertEqual(shared_cache_stats(), [])

    def test_cache_hit_bypassed_when_prompt_path_wrote(self) -> None:
        """An expiry write before shared merge must ignore the LRU hit."""
        self._begin_and_join(2)
        sid = int(self.student_ids[0])
        clear_student_shared_cache()
        self.school.assemble_student_live_payload(self.session_id, self.class_id, sid)
        self.assertEqual(len(shared_cache_stats()), 1)
        builds = 0
        real = self.school._build_student_shared_live_slices
        prompt = self.school.student_live_prompt_payload

        def prompt_then_invalidate(*args: Any, **kwargs: Any) -> dict[str, Any]:
            self.school._note_student_shared_cache_write(self.session_id)
            return prompt(*args, **kwargs)

        def count_shared(*args: Any, **kwargs: Any) -> dict[str, Any]:
            nonlocal builds
            builds += 1
            return real(*args, **kwargs)

        self.school.student_live_prompt_payload = prompt_then_invalidate  # type: ignore[method-assign]
        self.school._build_student_shared_live_slices = count_shared  # type: ignore[method-assign]
        self.school.assemble_student_live_payload(self.session_id, self.class_id, sid)
        self.assertEqual(builds, 1)


class Mck594CrossClassIsolationTests(unittest.TestCase):
    """Cache keys must not bleed across classes."""

    def setUp(self) -> None:
        clear_student_shared_cache()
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

    def tearDown(self) -> None:
        clear_student_shared_cache()
        self.school.close()
        self.tmp.cleanup()

    def test_no_cross_class_cache_hit(self) -> None:
        teacher_a = self.school.register_staff("mck594-crossclass-a@example.com")
        teacher_b = self.school.register_staff("mck594-crossclass-b@example.com")
        offering_a = self.school.assign_course(
            teacher_user_id=int(teacher_a["id"]), ontario_code="MCF3M"
        )
        offering_b = self.school.assign_course(
            teacher_user_id=int(teacher_b["id"]), ontario_code="MCF3M"
        )
        class_a = int(
            self.school.game.create_class(
                year="2026/27",
                semester="Semester 1",
                course_code="MCF3M",
                days_preset="M/W/F",
                time_label="9:15am",
                codenames=["Maple"],
                offering_id=int(offering_a["id"]),
                teacher_user_id=int(teacher_a["id"]),
            )["id"]
        )
        class_b = int(
            self.school.game.create_class(
                year="2026/27",
                semester="Semester 1",
                course_code="MCF3M",
                days_preset="T/Th/F",
                time_label="10:40am",
                codenames=["Cedar"],
                offering_id=int(offering_b["id"]),
                teacher_user_id=int(teacher_b["id"]),
            )["id"]
        )
        live_a = self.school.start_live_class_session(class_a, int(teacher_a["id"]))
        live_b = self.school.start_live_class_session(class_b, int(teacher_b["id"]))
        maple_a = self.school.game.find_student_by_codename(class_a, "Maple")
        cedar_b = self.school.game.find_student_by_codename(class_b, "Cedar")
        assert maple_a is not None and cedar_b is not None
        self.school.join_live_class_session(
            int(live_a["id"]), int(maple_a["id"]), codename="Maple"
        )
        self.school.join_live_class_session(
            int(live_b["id"]), int(cedar_b["id"]), codename="Cedar"
        )
        builds = {"n": 0}
        real = self.school._build_student_shared_live_slices

        def count(*args: Any, **kwargs: Any) -> dict[str, Any]:
            builds["n"] += 1
            return real(*args, **kwargs)

        self.school._build_student_shared_live_slices = count  # type: ignore[method-assign]
        self.school.assemble_student_live_payload(
            int(live_a["id"]), class_a, int(maple_a["id"])
        )
        self.school.assemble_student_live_payload(
            int(live_b["id"]), class_b, int(cedar_b["id"])
        )
        self.assertEqual(builds["n"], 2)


class Mck594ImmutabilityUnitTests(unittest.TestCase):
    """Deep-freeze must block cache mutation."""

    def setUp(self) -> None:
        clear_student_shared_cache()

    def tearDown(self) -> None:
        clear_student_shared_cache()

    def test_mapping_proxy_blocks_top_level_mutation(self) -> None:
        frozen = freeze_student_shared_slices(
            {"teacher_state": {"eyes_up": False}, "groups": []}
        )
        self.assertIsInstance(frozen, MappingProxyType)
        with self.assertRaises(TypeError):
            frozen["teacher_state"] = {}  # type: ignore[index]

    def test_second_get_unaffected_after_caller_mutation(self) -> None:
        key = make_shared_cache_key(
            class_id=1,
            session_id=1,
            class_poll_stamp="0",
            state_seq=0,
            status="active",
            run_key="r",
            game_id=1,
            game_status="live",
            shared_slice_rev="a",
        )
        put_student_shared_slices(
            key,
            {"teacher_state": {"eyes_up": False}, "groups": []},
        )
        hit, _ = get_student_shared_slices(key)
        assert hit is not None
        hit["teacher_state"]["eyes_up"] = True
        hit2, _ = get_student_shared_slices(key)
        assert hit2 is not None
        self.assertFalse(hit2["teacher_state"].get("eyes_up"))



class Mck594RawSqlTeacherInvalidationTests(LiveBackendStateTests):
    """Raw SQL teacher_state writers must bust MCK-599 memo and MCK-594 LRU."""

    def test_release_eyes_up_clears_stale_teacher_memo(self) -> None:
        """``release_eyes_up`` after commit matches sqlite on the next memo read."""
        payload = dict(
            self.school._build_live_session_teacher_state_payload(self.session_id)
        )
        payload["eyes_up"] = True
        payload["state_seq"] = int(payload.get("state_seq") or 0) + 1
        with self.school._lock:
            self.school.conn.execute(
                "UPDATE live_class_sessions SET teacher_state_json = ? WHERE id = ?",
                (json.dumps(payload), int(self.session_id)),
            )
            self.school.conn.commit()
        begin_student_live_build(self.session_id, self.class_id)
        try:
            first = self.school.live_session_teacher_state_payload(self.session_id)
            first["eyes_up"] = True
            self.school.release_eyes_up(self.session_id)
            memo = self.school.live_session_teacher_state_payload(self.session_id)
            db = self.school._build_live_session_teacher_state_payload(self.session_id)
            self.assertEqual(memo.get("eyes_up"), db.get("eyes_up"))
            self.assertFalse(memo.get("eyes_up"))
        finally:
            end_student_live_build()

    def test_dismiss_ended_celebrations_clears_stale_teacher_memo(self) -> None:
        """Ended-session celebrate clear busts teacher memo."""
        self.school.close_live_class_for_celebration(int(self.class_id))
        sid = int(self.session_id)
        begin_student_live_build(sid, self.class_id)
        try:
            first = self.school.live_session_teacher_state_payload(sid)
            first["celebrate"] = True
            self.school.dismiss_ended_celebrations(int(self.class_id), [sid])
            memo = self.school.live_session_teacher_state_payload(sid)
            db = self.school._build_live_session_teacher_state_payload(sid)
            self.assertEqual(memo.get("celebrate"), db.get("celebrate"))
            self.assertFalse(memo.get("celebrate"))
        finally:
            end_student_live_build()

    def test_lesson_slides_relabel_clears_stale_teacher_memo(self) -> None:
        """``_relabel_run_rows`` commit path busts teacher memo for touched sessions."""
        from lesson_slides_restore import _relabel_run_rows

        session = self.school.get_live_session(self.session_id)
        assert session is not None
        run_key = str(session.get("run_key") or "")
        module = str(session.get("live_module") or "M1")
        slot = str(session.get("live_slot") or "C2")
        begin_student_live_build(self.session_id, self.class_id)
        try:
            self.school.live_session_teacher_state_payload(self.session_id)
            with self.school._lock:
                self.school.conn.execute("BEGIN IMMEDIATE")
                _counts, teacher_session_ids = _relabel_run_rows(
                    self.school,
                    int(self.class_id),
                    run_key,
                    module,
                    slot,
                    "M1",
                    "C1",
                    "",
                    apply=True,
                )
                self.school.conn.execute("COMMIT")
            for relabel_sid in teacher_session_ids:
                self.school._invalidate_teacher_state_caches_after_raw_write(
                    int(relabel_sid)
                )
            memo = self.school.live_session_teacher_state_payload(self.session_id)
            db = self.school._build_live_session_teacher_state_payload(self.session_id)
            self.assertEqual(memo.get("live_slot"), db.get("live_slot"))
            self.assertEqual(memo.get("live_slot"), "C1")
        finally:
            end_student_live_build()



class Mck594SharedSliceRevisionTests(LiveBackendStateTests):
    """Shared LRU keys must track non-``state_seq`` sqlite columns."""

    def test_shared_slice_revision_tracks_active_media_json(self) -> None:
        before = self.school._student_shared_slice_revision(self.session_id)
        self.school.set_live_session_active_media(
            self.session_id,
            url="/static/lms/media/tests/slice-rev-a.html",
            title="A",
        )
        after = self.school._student_shared_slice_revision(self.session_id)
        self.assertNotEqual(before, after)

    def test_shared_slice_revision_tracks_google_slides_json(self) -> None:
        before = self.school._student_shared_slice_revision(self.session_id)
        self.school._write_google_slides(
            self.session_id,
            {
                "kind": "google_slides",
                "rev": 99,
                "current_index": 0,
                "pages": [
                    {
                        "index": 0,
                        "image_url": "/api/classes/1/slides/test.png",
                        "published": True,
                    }
                ],
            },
        )
        after = self.school._student_shared_slice_revision(self.session_id)
        self.assertNotEqual(before, after)

    def test_active_media_change_gets_fresh_student_payload(self) -> None:
        """A new media revision must not reuse the prior LRU row."""
        self._begin_and_join(2)
        sid = int(self.student_ids[0])
        clear_student_shared_cache()
        self.school.set_live_session_active_media(
            self.session_id,
            url="/static/lms/media/tests/cross-a.html",
            title="A",
        )
        first = self.school.assemble_student_live_payload(
            self.session_id, self.class_id, sid
        )
        url_a = (first.get("active_media") or {}).get("url")
        self.school.set_live_session_active_media(
            self.session_id,
            url="/static/lms/media/tests/cross-b.html",
            title="B",
        )
        second = self.school.assemble_student_live_payload(
            self.session_id, self.class_id, sid
        )
        url_b = (second.get("active_media") or {}).get("url")
        self.assertNotEqual(url_a, url_b)
        self.assertIn("cross-b.html", str(url_b or ""))

    def test_cross_thread_media_write_during_build_does_not_strand_old_media(self) -> None:
        """Another thread can change media while a build is in the shared slice."""
        self._begin_and_join(2)
        sid = int(self.student_ids[0])
        clear_student_shared_cache()
        self.school.set_live_session_active_media(
            self.session_id,
            url="/static/lms/media/tests/thread-old.html",
            title="old",
        )
        built = threading.Event()
        writer_done = threading.Event()
        errors: list[BaseException] = []
        original = self.school._build_student_shared_live_slices

        def slow_build(*args: Any, **kwargs: Any) -> dict[str, Any]:
            slices = original(*args, **kwargs)
            built.set()
            writer_done.wait(timeout=5)
            return slices

        self.school._build_student_shared_live_slices = slow_build  # type: ignore[method-assign]

        def reader() -> None:
            try:
                payload = self.school.assemble_student_live_payload(
                    self.session_id, self.class_id, sid
                )
                url = str((payload.get("active_media") or {}).get("url") or "")
                if "thread-new.html" not in url:
                    errors.append(
                        AssertionError(f"expected thread-new.html, got {url!r}")
                    )
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)

        def writer() -> None:
            built.wait(timeout=5)
            self.school.set_live_session_active_media(
                self.session_id,
                url="/static/lms/media/tests/thread-new.html",
                title="new",
            )
            writer_done.set()

        t1 = threading.Thread(target=reader)
        t2 = threading.Thread(target=writer)
        t1.start()
        t2.start()
        t1.join(timeout=30)
        t2.join(timeout=30)
        self.school._build_student_shared_live_slices = original  # type: ignore[method-assign]
        if errors:
            raise errors[0]
        self.assertFalse(t1.is_alive())
        self.assertFalse(t2.is_alive())


if __name__ == "__main__":
    unittest.main()

class Mck594PollStampCrossWorkerTests(LiveBackendStateTests):
    """Poll stamp must bust ``student_live_poll_unchanged`` across workers."""

    def _peer_worker(self) -> Any:
        from school_db import SchoolDB

        return SchoolDB(
            self.school.db_path,
            self.school.data_dir,
            live_database_url="",
        )

    def _capture_stamp(self, worker: Any, student_id: int) -> tuple[int, str]:
        teacher = worker.live_session_teacher_state_payload(self.session_id)
        seq = int(teacher.get("state_seq") or 0)
        stamp = worker.live_student_poll_stamp(
            self.session_id, self.class_id, student_id
        )
        return seq, stamp

    def test_media_write_on_peer_worker_busts_unchanged_stamp(self) -> None:
        self._begin_and_join(2)
        sid = int(self.student_ids[0])
        worker_a = self.school
        worker_b = self._peer_worker()
        seq, old_stamp = self._capture_stamp(worker_a, sid)
        worker_a.set_live_session_active_media(
            self.session_id,
            url="/static/lms/media/tests/stamp-media-b.html",
            title="B",
        )
        new_stamp = worker_b.live_student_poll_stamp(
            self.session_id, self.class_id, sid
        )
        self.assertNotEqual(old_stamp, new_stamp)
        short = worker_b.student_live_poll_unchanged(
            self.session_id, self.class_id, seq, old_stamp, student_id=sid
        )
        self.assertIsNone(short)

    def test_lesson_slides_relabel_on_peer_worker_busts_unchanged_stamp(self) -> None:
        from lesson_slides_restore import _relabel_run_rows

        self._begin_and_join(2)
        sid = int(self.student_ids[0])
        worker_a = self.school
        worker_b = self._peer_worker()
        session = worker_a.get_live_session(self.session_id)
        assert session is not None
        run_key = str(session.get("run_key") or "rk")
        with worker_a._lock:
            payload = worker_a._build_live_session_teacher_state_payload(
                self.session_id
            )
            payload["live_module"] = "M1"
            payload["live_slot"] = "C2"
            worker_a.conn.execute(
                "UPDATE live_class_sessions SET teacher_state_json = ? WHERE id = ?",
                (json.dumps(payload), int(self.session_id)),
            )
            worker_a.conn.commit()
        seq, old_stamp = self._capture_stamp(worker_a, sid)
        with worker_a._lock:
            worker_a.conn.execute("BEGIN IMMEDIATE")
            _relabel_run_rows(
                worker_a,
                int(self.class_id),
                run_key,
                "M1",
                "C2",
                "M1",
                "C1",
                "",
                apply=True,
            )
            worker_a.conn.execute("COMMIT")
        worker_a._invalidate_teacher_state_caches_after_raw_write(self.session_id)
        new_stamp = worker_b.live_student_poll_stamp(
            self.session_id, self.class_id, sid
        )
        self.assertNotEqual(old_stamp, new_stamp)
        short = worker_b.student_live_poll_unchanged(
            self.session_id, self.class_id, seq, old_stamp, student_id=sid
        )
        self.assertIsNone(short)

    def test_slides_json_write_on_peer_worker_busts_unchanged_stamp(self) -> None:
        self._begin_and_join(2)
        sid = int(self.student_ids[0])
        worker_a = self.school
        worker_b = self._peer_worker()
        seq, old_stamp = self._capture_stamp(worker_a, sid)
        worker_a.set_live_session_slides(
            self.session_id,
            meeting_date="2026-10-20",
            presentation_id="stamp-lesson",
            presentation_url="/preview/stamp-lesson",
            slides_json={"problem_ids": ["p1"], "rev": 2},
        )
        new_stamp = worker_b.live_student_poll_stamp(
            self.session_id, self.class_id, sid
        )
        self.assertNotEqual(old_stamp, new_stamp)
        short = worker_b.student_live_poll_unchanged(
            self.session_id, self.class_id, seq, old_stamp, student_id=sid
        )
        self.assertIsNone(short)
