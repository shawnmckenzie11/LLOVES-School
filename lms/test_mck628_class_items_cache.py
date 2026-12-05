#!/usr/bin/env python3
"""MCK-628: the class question rows are built once per class key; students add an overlay.

Covers plan v3 PR2 (C2, C3, C5), ELC 9-11, and the QA tests deferred from MCK-627
(two-student overlay diff, class_items builder).
"""

from __future__ import annotations

import inspect
import json
import re
import sqlite3
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

import student_live_build_cache as cache
import test_live_class_backend_state as backend
from live_rank import RANK_DISPLAY_PENDING_FIELD
from school_db import SchoolDB, _now
from student_live_build_cache import (
    SHARED_CACHE_TTL_S,
    clear_student_shared_cache,
    freeze_student_shared_slices,
    get_student_shared_slices,
    put_student_shared_slices,
    shared_cache_stats,
)

LMS_DIR = Path(__file__).resolve().parent

#: Card keys that may differ between two students (ELC 10). Everything else is class-wide.
OVERLAY_KEYS = frozenset(
    {
        "my_response",
        "can_submit",
        "group_consensus",
        "group_submit",
        "results",
        "results_phase",
        "board_feedback",
        "formative",
        "group_q_ready",
        "parked",
    }
)


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)


class Mck628Base(backend.LiveBackendStateTests):
    """Seeded class with two teams of two and both deck questions."""

    def setUp(self) -> None:
        super().setUp()
        clear_student_shared_cache()

    def tearDown(self) -> None:
        clear_student_shared_cache()
        super().tearDown()

    def _class(self) -> list[dict[str, Any]]:
        """Join four students, make two teams, and open the round."""
        self._begin_and_join(4)
        teams = self._setup_groups()
        self.school.set_live_session_teacher_state(
            self.session_id, stage="round", student_view={"questions": "student"}
        )
        return teams

    def _item(self, item_id: str) -> dict[str, Any]:
        items = self.school.ensure_live_session_items(self.session_id)
        return next(row for row in items if row["item_id"] == item_id)

    def _publish(self, item_id: str, mode: str) -> dict[str, Any]:
        return self.school.publish_live_session_item(
            self.session_id, int(self._item(item_id)["id"]), publish_mode=mode
        )

    def _state(self, student_id: int) -> dict[str, Any]:
        return self.school.assemble_student_live_payload(
            self.session_id, self.class_id, int(student_id)
        )

    def _cached_class_items(self) -> dict[str, Any]:
        """The one class_items blob in the LRU (fails if there is not exactly one)."""
        stats = shared_cache_stats()
        self.assertEqual(len(stats), 1, stats)
        bundle, _bytes = get_student_shared_slices(stats[0]["key"])
        self.assertIsNotNone(bundle)
        return bundle["class_items"]

    def _team_of(self, student_id: int) -> int:
        team = self.school.student_team_id_for_class(self.class_id, int(student_id))
        assert team is not None
        return int(team)


# Run only this file's tests, not the backend suite's inherited ones.
for _name in dir(backend.LiveBackendStateTests):
    if _name.startswith("test_"):
        setattr(Mck628Base, _name, None)


class Mck628ClassItemsTests(Mck628Base):
    """E9 + E10: one class build, per-student overlay, no leaks."""

    def test_class_items_builder_takes_no_student_args(self) -> None:
        params = list(inspect.signature(SchoolDB.student_class_items).parameters)
        self.assertEqual(params, ["self", "session_id"])
        self._class()
        with self.assertRaises(TypeError):
            self.school.student_class_items(  # type: ignore[call-arg]
                self.session_id, student_id=self.student_ids[0]
            )

    def test_freeze_takes_class_items_and_rejects_overlay_keys(self) -> None:
        freeze_student_shared_slices({"class_items": {"rows": []}})
        for extra in ("my_response", "can_submit", "gamification", "me"):
            with self.assertRaises(ValueError):
                freeze_student_shared_slices({"class_items": {"rows": []}, extra: 1})

    def test_class_rows_hold_no_overlay_keys(self) -> None:
        self._class()
        published = self._publish("q-one", "individual")
        prompt = self.school._prompt_for_live_item(published)
        self.school.submit_live_prompt_response(
            int(prompt["id"]), self.student_ids[0], {"choice": "A"}
        )
        self._state(self.student_ids[0])
        for entry in self._cached_class_items()["rows"]:
            self.assertFalse(OVERLAY_KEYS & set(entry["row"]), entry["row"])

    def test_two_students_payloads_differ_only_in_overlay_keys(self) -> None:
        self._class()
        published = self._publish("q-one", "individual")
        self._publish("q-two", "group_submit")
        prompt = self.school._prompt_for_live_item(published)
        a_id, b_id = self.student_ids[0], self.student_ids[1]
        self.school.submit_live_prompt_response(int(prompt["id"]), a_id, {"choice": "A"})
        a = self._state(a_id)
        b = self._state(b_id)
        self.assertEqual(len(shared_cache_stats()), 1, "both reads share one class build")
        a_rows = {int(row["id"]): row for row in a["live_items"]}
        b_rows = {int(row["id"]): row for row in b["live_items"]}
        self.assertEqual(set(a_rows), set(b_rows))
        differs: set[str] = set()
        for row_id, a_row in a_rows.items():
            b_row = b_rows[row_id]
            for key in set(a_row) | set(b_row):
                if a_row.get(key) != b_row.get(key):
                    differs.add(key)
        self.assertTrue(differs, "A answered and B did not; something must differ")
        self.assertLessEqual(differs, OVERLAY_KEYS)
        q_one = a_rows[int(published["id"])]
        self.assertEqual(q_one["my_response"]["response"]["choice"], "A")
        self.assertIsNone(b_rows[int(published["id"])]["my_response"])
        self.assertTrue(b_rows[int(published["id"])]["can_submit"])
        self.assertFalse(q_one["can_submit"])

    def test_live_tally_shows_only_to_students_who_answered(self) -> None:
        """Tallies are cached, the include_results gate stays per student."""
        self._class()
        published = self._publish("q-one", "individual")
        prompt = self.school._prompt_for_live_item(published)
        self.school.submit_live_prompt_response(
            int(prompt["id"]), self.student_ids[0], {"choice": "A"}
        )
        answered = {int(r["id"]): r for r in self._state(self.student_ids[0])["live_items"]}
        quiet = {int(r["id"]): r for r in self._state(self.student_ids[1])["live_items"]}
        self.assertIsNotNone(answered[int(published["id"])]["results"])
        self.assertIsNone(quiet[int(published["id"])]["results"])

    def test_shared_class_items_has_no_foreign_student_or_answer_key(self) -> None:
        self._class()
        published = self._publish("q-one", "individual")
        group = self._publish("q-two", "group_submit")
        prompt = self.school._prompt_for_live_item(published)
        for sid in self.student_ids[:3]:
            self.school.submit_live_prompt_response(int(prompt["id"]), sid, {"choice": "A"})
        self._same_group_picks(int(group["id"]), 0, "B")
        self.school.submit_group_mc_answer(
            self.session_id, int(group["id"]), self.student_ids[0], choice="B", why="w"
        )
        self.school.close_live_session_item(self.session_id, int(published["id"]))
        self.school.close_live_session_item(self.session_id, int(group["id"]))
        self._state(self.student_ids[3])
        blob = _canonical(self._cached_class_items())
        for secret in (
            "correct_answer",
            "rank_key",
            "correct_index",
            '"key"',
            '"correct"',
            "my_response",
            "student_id",
            "participant_uuid",
            "pin",
            "email",
        ):
            self.assertNotIn(secret, blob)
        for student in self.students:
            name = str(student.get("codename") or "")
            if name:
                self.assertIsNone(
                    re.search(rf'"{re.escape(name)}"', blob), f"name {name} in class blob"
                )

    def test_group_reveal_correct_only_on_own_team(self) -> None:
        """Cross-team: right/wrong after Close shows on the asker's own team row only."""
        self._class()
        group = self._publish("q-two", "group_submit")
        for index, choice in ((0, "B"), (1, "A")):
            self._same_group_picks(int(group["id"]), index, choice)
            self.school.submit_group_mc_answer(
                self.session_id,
                int(group["id"]),
                self.student_ids[index],
                choice=choice,
                why="w",
            )
        self.school.close_live_session_item(self.session_id, int(group["id"]))
        for sid in self.student_ids[:2]:
            card = next(
                row for row in self._state(sid)["live_items"] if int(row["id"]) == int(group["id"])
            )
            own = self._team_of(sid)
            rows = card["results"]["reveal"]
            self.assertEqual(len(rows), 2)
            for row in rows:
                if int(row["team_id"]) == own:
                    self.assertIn("correct", row)
                else:
                    self.assertNotIn("correct", row)
        self.assertEqual(len(shared_cache_stats()), 1)

    def test_cached_build_matches_uncached_build(self) -> None:
        self._class()
        published = self._publish("q-one", "individual")
        group = self._publish("q-two", "group_submit")
        prompt = self.school._prompt_for_live_item(published)
        self.school.submit_live_prompt_response(
            int(prompt["id"]), self.student_ids[0], {"choice": "A"}
        )
        self._same_group_picks(int(group["id"]), 0, "B")
        for sid in self.student_ids:
            clear_student_shared_cache()
            fresh = self._state(sid)
            warm = self._state(sid)
            self.assertEqual(_canonical(fresh), _canonical(warm))

    def test_steady_group_polls_share_one_class_build(self) -> None:
        """ELC 11 write-on-read: a teammate already on the row writes nothing."""
        self._class()
        self._publish("q-two", "group_submit")
        builds = {"n": 0}
        real = self.school._build_student_shared_live_slices

        def count(*args: Any, **kwargs: Any) -> dict[str, Any]:
            builds["n"] += 1
            return real(*args, **kwargs)

        self.school._build_student_shared_live_slices = count  # type: ignore[method-assign]
        for sid in self.student_ids * 2:
            self._state(sid)
        self.assertEqual(builds["n"], 1)

    def test_late_member_lands_and_skips_the_store(self) -> None:
        """A real late land still writes and keeps that build out of the cache."""
        self._class()
        group = self._publish("q-two", "group_submit")
        late = self.student_ids[0]
        team = self._team_of(late)
        with self.school._lock:
            self.school.conn.execute(
                "DELETE FROM live_group_members WHERE live_item_id = ? AND student_id = ?",
                (int(group["id"]), int(late)),
            )
            self.school.conn.commit()
        clear_student_shared_cache()
        self._state(late)
        with self.school._lock:
            row = self.school.conn.execute(
                "SELECT team_id FROM live_group_members WHERE live_item_id = ? AND student_id = ?",
                (int(group["id"]), int(late)),
            ).fetchone()
        self.assertEqual(int(row["team_id"]), team)
        self.assertEqual(shared_cache_stats(), [])

    def test_late_land_check_is_an_index_search(self) -> None:
        with self.school._lock:
            plan = self.school.conn.execute(
                """
                EXPLAIN QUERY PLAN
                SELECT 1 FROM live_group_members AS m
                JOIN live_group_responses AS r
                  ON r.live_item_id = m.live_item_id AND r.team_id = m.team_id
                WHERE m.live_item_id = ? AND m.team_id = ? AND m.student_id = ?
                """,
                (1, 1, 1),
            ).fetchall()
        details = [str(row["detail"]) for row in plan]
        self.assertTrue(details)
        for detail in details:
            self.assertTrue(detail.startswith("SEARCH"), details)


class Mck628InvalidationTests(Mck628Base):
    """C2 / ELC 11: DB-derived key, hooks as the fast path, TTL <= 1 s as backstop."""

    def test_ttl_is_one_second_or_less(self) -> None:
        self.assertLessEqual(SHARED_CACHE_TTL_S, 1.0)

    def test_tally_change_misses_the_cache(self) -> None:
        self._class()
        published = self._publish("q-one", "individual")
        prompt = self.school._prompt_for_live_item(published)
        self.school.submit_live_prompt_response(
            int(prompt["id"]), self.student_ids[0], {"choice": "A"}
        )
        first = self._state(self.student_ids[0])
        self.school.submit_live_prompt_response(
            int(prompt["id"]), self.student_ids[1], {"choice": "B"}
        )
        second = self._state(self.student_ids[0])

        def tally(payload: dict[str, Any]) -> str:
            row = next(r for r in payload["live_items"] if int(r["id"]) == int(published["id"]))
            return _canonical(row["results"])

        self.assertNotEqual(tally(first), tally(second))
        clear_student_shared_cache()
        self.assertEqual(tally(second), tally(self._state(self.student_ids[0])))

    def _peer_worker(self) -> SchoolDB:
        """A second SchoolDB on the same file, like another gunicorn worker."""
        peer = SchoolDB(self.school.db_path, self.school.data_dir, live_database_url="")
        peer.live_class_metadata_for_session = self.school.live_class_metadata_for_session
        self.addCleanup(peer.close)
        return peer

    def test_version_bump_misses_on_each_worker(self) -> None:
        """A peer's write never reaches this worker's LRU; the DB-derived key still moves."""
        self._class()
        published = self._publish("q-one", "individual")
        self._state(self.student_ids[0])
        before = shared_cache_stats()
        self.assertEqual(len(before), 1)
        peer = self._peer_worker()
        with mock.patch.object(cache, "note_student_shared_cache_write"), mock.patch(
            "school_db.note_student_shared_cache_write"
        ), mock.patch("school_db.invalidate_student_shared_cache"):
            peer.close_live_session_item(self.session_id, int(published["id"]))
        self.assertEqual(len(shared_cache_stats()), 1, "peer write did not touch this LRU")
        after = self._state(self.student_ids[0])
        row = next(r for r in after["live_items"] if int(r["id"]) == int(published["id"]))
        self.assertEqual(row["status"], "closed")
        old_key = tuple(before[0]["key"])
        keys = {tuple(s["key"]) for s in shared_cache_stats()}
        self.assertIn(old_key, keys, "peer write left this worker's old entry")
        self.assertEqual(len(keys), 2, "new key, not a reused one")

    def test_class_items_byte_identical_across_worker_objects(self) -> None:
        """Two worker objects store and thaw the same class_items bytes."""
        self._class()
        self._publish("q-one", "individual")
        self._publish("q-two", "group_submit")
        peer = self._peer_worker()
        self._state(self.student_ids[0])
        mine = _canonical(self._cached_class_items())
        clear_student_shared_cache()
        peer.assemble_student_live_payload(
            self.session_id, self.class_id, int(self.student_ids[0])
        )
        theirs = _canonical(self._cached_class_items())
        self.assertEqual(mine, theirs)

    def test_close_after_a_cached_build_reaches_the_next_build(self) -> None:
        """Sibling of MCK-594's close test: a close never serves the pre-close rows."""
        self._class()
        published = self._publish("q-one", "individual")
        self._state(self.student_ids[0])
        self.school.close_live_session_item(self.session_id, int(published["id"]))
        row = next(
            r
            for r in self._state(self.student_ids[1])["live_items"]
            if int(r["id"]) == int(published["id"])
        )
        self.assertEqual(row["status"], "closed")
        self.assertFalse(row["can_submit"])

    def test_hide_minimize_after_a_cached_build_reaches_the_next_build(self) -> None:
        """Minimize is visible on the next /state, even when the stamp stays put."""
        self._class()
        frozen = "2026-12-05T16:00:00"
        with mock.patch("school_db._now", return_value=frozen):
            published = self._publish("q-one", "individual")
            before = next(
                r
                for r in self._state(self.student_ids[0])["live_items"]
                if int(r["id"]) == int(published["id"])
            )
            self.assertFalse(before["students_minimized"])
            self.school.update_live_session_item_settings(
                self.session_id, int(published["id"]), students_minimized=True
            )
            row = next(
                r
                for r in self._state(self.student_ids[1])["live_items"]
                if int(r["id"]) == int(published["id"])
            )
        self.assertTrue(row["students_minimized"])

    def test_show_results_after_a_cached_build_reaches_the_next_build(self) -> None:
        """show_live_results is also a no-stamp settings write (same function)."""
        self._class()
        frozen = "2026-12-05T16:00:00"
        with mock.patch("school_db._now", return_value=frozen):
            published = self._publish("q-one", "individual")
            before = next(
                r
                for r in self._state(self.student_ids[0])["live_items"]
                if int(r["id"]) == int(published["id"])
            )
            flipped = not bool(before["show_live_results"])
            self.school.update_live_session_item_settings(
                self.session_id, int(published["id"]), show_live_results=flipped
            )
            row = next(
                r
                for r in self._state(self.student_ids[1])["live_items"]
                if int(r["id"]) == int(published["id"])
            )
        self.assertEqual(bool(row["show_live_results"]), flipped)

    def test_timer_close_inside_a_build_skips_the_store(self) -> None:
        """A close that lands mid-build (timer at 0:00) leaves no cache row behind."""
        self._class()
        self._publish("q-two", "group_submit")
        clear_student_shared_cache()
        real = self.school.close_answers_if_timer_expired

        def close_now(session_id: int, **kwargs: Any) -> list[int]:
            self.school._note_class_build_write(session_id=int(session_id))
            return real(session_id, **kwargs)

        with mock.patch.object(self.school, "close_answers_if_timer_expired", side_effect=close_now):
            self._state(self.student_ids[0])
        self.assertEqual(shared_cache_stats(), [])

    def _assert_hook_or_ttl(self, write: Any) -> None:
        """With the hook the entry drops now; without it, it expires within the TTL."""
        self._state(self.student_ids[0])
        self.assertEqual(len(shared_cache_stats()), 1)
        write()
        self.assertEqual(shared_cache_stats(), [], "hook did not drop the class build")
        self._state(self.student_ids[0])
        key = shared_cache_stats()[0]["key"]
        with mock.patch.object(self.school, "_note_class_build_write"):
            write()
        self.assertIsNotNone(get_student_shared_slices(key)[0], "no hook: entry still there")
        base = cache.time.monotonic()
        with mock.patch.object(
            cache.time, "monotonic", return_value=base + SHARED_CACHE_TTL_S + 0.01
        ):
            self.assertIsNone(get_student_shared_slices(key)[0], "stale past the TTL")

    def test_missed_hook_expires_within_ttl_item_settings(self) -> None:
        """C2: a missed settings hook stays cached until the TTL, not after."""
        self._class()
        frozen = "2026-12-05T16:00:00"
        with mock.patch("school_db._now", return_value=frozen):
            published = self._publish("q-one", "individual")

            def write() -> None:
                self.school.update_live_session_item_settings(
                    self.session_id, int(published["id"]), students_minimized=True
                )

            self._assert_hook_or_ttl(write)

    def test_missed_hook_expires_within_ttl_rank_display_pending(self) -> None:
        self._class()
        published = self._publish("q-one", "individual")

        def write() -> None:
            with self.school._lock:
                raw = self.school.conn.execute(
                    "SELECT item_json FROM live_session_items WHERE id = ?",
                    (int(published["id"]),),
                ).fetchone()["item_json"]
                question = json.loads(raw)
                question[RANK_DISPLAY_PENDING_FIELD] = 1
                self.school.conn.execute(
                    "UPDATE live_session_items SET item_json = ? WHERE id = ?",
                    (json.dumps(question), int(published["id"])),
                )
                self.school.conn.commit()
            self.school._clear_rank_display_pending(int(published["id"]))

        self._assert_hook_or_ttl(write)

    def test_missed_hook_expires_within_ttl_keeper_prompt_copy(self) -> None:
        self._class()
        published = self._publish("q-one", "individual")
        counter = {"n": 0}

        def write() -> None:
            counter["n"] += 1
            key = f"dup-{counter['n']}"
            with self.school._lock:
                self.school.conn.execute(
                    """
                    INSERT INTO live_session_items (
                        live_session_id, placement_key, item_id, stage, kind,
                        item_json, status, created_at, updated_at
                    )
                    SELECT live_session_id, ?, item_id, stage, kind, item_json,
                           'inactive', created_at, updated_at
                    FROM live_session_items WHERE id = ?
                    """,
                    (key, int(published["id"])),
                )
                saved = self.school.conn.execute(
                    "SELECT * FROM live_session_items WHERE id = ?", (int(published["id"]),)
                ).fetchone()
                clash = self.school.conn.execute(
                    "SELECT * FROM live_session_items WHERE live_session_id = ? AND placement_key = ?",
                    (self.session_id, key),
                ).fetchone()
                self.school._retarget_lifecycle_placement(
                    saved,
                    placement_key=key,
                    item_id=str(saved["item_id"]),
                    existing_by_key={key: clash},
                    existing_by_item={},
                    now=_now(),
                )
                self.school.conn.commit()

        self._assert_hook_or_ttl(write)

    def test_missed_hook_expires_within_ttl_response_delete(self) -> None:
        self._class()
        published = self._publish("q-one", "individual")
        prompt = self.school._prompt_for_live_item(published)

        def write() -> None:
            self.school.submit_live_prompt_response(
                int(prompt["id"]), self.student_ids[1], {"choice": "B"}
            )
            self._state(self.student_ids[0])
            clear_student_shared_cache()
            self._state(self.student_ids[0])
            with self.school._lock:
                self.school._delete_live_session_response_rows_unlocked(self.session_id)
                self.school.conn.commit()

        self._state(self.student_ids[0])
        write()
        self.assertEqual(shared_cache_stats(), [], "hook did not drop the class build")
        self._state(self.student_ids[0])
        key = shared_cache_stats()[0]["key"]
        with mock.patch.object(self.school, "_note_class_build_write"):
            with self.school._lock:
                self.school._delete_live_session_response_rows_unlocked(self.session_id)
                self.school.conn.commit()
        base = cache.time.monotonic()
        with mock.patch.object(
            cache.time, "monotonic", return_value=base + SHARED_CACHE_TTL_S + 0.01
        ):
            self.assertIsNone(get_student_shared_slices(key)[0])


class Mck628TenClassCacheTests(unittest.TestCase):
    """C3: the per-worker LRU holds 10 classes without thrashing."""

    def setUp(self) -> None:
        clear_student_shared_cache()

    def tearDown(self) -> None:
        clear_student_shared_cache()

    @staticmethod
    def _key(class_id: int, version: int) -> tuple[Any, ...]:
        return cache.make_shared_cache_key(
            class_id=class_id,
            session_id=1000 + class_id,
            class_poll_stamp=f"s{version}",
            state_seq=version,
            status="active",
            run_key="r",
            game_id=1,
            game_status="live",
            shared_slice_rev="x",
        )

    def test_ten_classes_do_not_thrash_the_shared_cache(self) -> None:
        """Round-robin over 10 classes, two live keys each inside the TTL: all hit."""
        # Sized like a real 2-question class_items entry (~5 KiB), not a stub.
        bundle = {
            "class_items": {
                "rows": [{"row": {"id": i, "stem": "x" * 2000}} for i in range(2)]
            }
        }
        keys = [self._key(c, v) for v in (1, 2) for c in range(10)]
        for key in keys:
            put_student_shared_slices(key, bundle)
        stats = shared_cache_stats()
        self.assertEqual(len(stats), 20)
        total = sum(s["entry_bytes"] for s in stats)
        self.assertLessEqual(total, cache.SHARED_CACHE_MAX_BYTES, total)
        for _round in range(3):
            for key in keys:
                self.assertIsNotNone(get_student_shared_slices(key)[0], key)

    def test_byte_cap_evicts_oldest_first(self) -> None:
        big = {"class_items": {"rows": [{"row": {"x": "y" * 4096}}]}}
        with mock.patch.object(cache, "SHARED_CACHE_MAX_BYTES", 3 * 4200):
            for version in range(5):
                put_student_shared_slices(self._key(1, version), big)
            kept = {s["key"][3] for s in shared_cache_stats()}
        self.assertEqual(kept, {2, 3, 4})

    def test_no_cross_class_class_items_hit(self) -> None:
        put_student_shared_slices(self._key(1, 1), {"class_items": {"rows": [{"row": {"id": 11}}]}})
        self.assertIsNone(get_student_shared_slices(self._key(2, 1))[0])
        other = cache.make_shared_cache_key(
            class_id=1,
            session_id=9999,
            class_poll_stamp="s1",
            state_seq=1,
            status="active",
            run_key="r",
            game_id=1,
            game_status="live",
            shared_slice_rev="x",
        )
        self.assertIsNone(get_student_shared_slices(other)[0], "same class, other session")


class Mck628CrossClassBuildTests(Mck628Base):
    """Two live classes on one worker never share question rows."""

    def test_no_cross_class_class_items_hit_end_to_end(self) -> None:
        self._class()
        self._publish("q-one", "individual")
        self._state(self.student_ids[0])
        other = self._second_live_class()
        payload = self.school.assemble_student_live_payload(
            other["session_id"], other["class_id"], other["student_id"]
        )
        mine = {int(r["id"]) for r in self._state(self.student_ids[0])["live_items"]}
        self.assertTrue(mine)
        self.assertFalse(mine & {int(r["id"]) for r in payload.get("live_items") or []})
        classes = {s["key"][0] for s in shared_cache_stats()}
        self.assertEqual(classes, {int(self.class_id), int(other["class_id"])})

    def _second_live_class(self) -> dict[str, int]:
        teacher = self.school.register_staff("mck628-second@example.com")
        offering = self.school.assign_course(
            teacher_user_id=int(teacher["id"]), ontario_code="MCF3M"
        )
        class_id = int(
            self.school.game.create_class(
                year="2026/27",
                semester="Semester 1",
                course_code="MCF3M",
                days_preset="T/Th/F",
                time_label="10:40am",
                codenames=["Cedar"],
                offering_id=int(offering["id"]),
                teacher_user_id=int(teacher["id"]),
            )["id"]
        )
        live = self.school.start_live_class_session(class_id, int(teacher["id"]))
        student = self.school.game.find_student_by_codename(class_id, "Cedar")
        assert student is not None
        self.school.join_live_class_session(int(live["id"]), int(student["id"]), codename="Cedar")
        return {
            "class_id": class_id,
            "session_id": int(live["id"]),
            "student_id": int(student["id"]),
        }


class Mck628CatchupTests(Mck628Base):
    """QA catch-up: catch-up never reads the class_items cache."""

    def test_catchup_paths_do_not_read_class_items_cache(self) -> None:
        for path in sorted(LMS_DIR.glob("catchup_*.py")):
            text = path.read_text()
            for name in (
                "assemble_student_live_payload",
                "student_class_items",
                "get_student_shared_slices",
                "student_live_build_cache",
            ):
                self.assertNotIn(name, text, f"{path.name} reads {name}")
        self._class()
        self._publish("q-one", "individual")
        with mock.patch(
            "school_db.get_student_shared_slices", side_effect=AssertionError("cache read")
        ):
            payload = self.school.student_live_items_payload(
                self.session_id, self.student_ids[0]
            )
        self.assertTrue(payload["live_items"])


if __name__ == "__main__":
    unittest.main()
