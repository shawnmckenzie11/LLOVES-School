#!/usr/bin/env python3
"""MCK-569: student prefetch cards, immutable image cache, and leak checks."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

LMS_DIR = Path(__file__).resolve().parent
REPO_ROOT = LMS_DIR.parent
import sys

sys.path.insert(0, str(LMS_DIR))
sys.path.insert(0, str(REPO_ROOT))

os.environ.pop("GOOGLE_CLIENT_ID", None)
os.environ.setdefault("ALLOW_DEV_VERIFICATION_CODE", "1")

from app import create_app  # noqa: E402
from live_prefetch import (  # noqa: E402
    PREFETCH_IMAGE_KEYS,
    PREFETCH_ROW_KEYS,
    build_student_prefetch_cards,
    prefetch_image_body,
)
from live_prompt_feedback import TEACHER_ONLY_FIELDS  # noqa: E402

_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)
_TEXT_PAYLOAD_KEYS = frozenset(
    {
        "text",
        "stem",
        "title",
        "prompt",
        "question",
        "options",
        "choices",
        "options_html",
        "rank_options",
        "text_html",
    }
)
_CACHE_CONTROL_IMMUTABLE = "private, max-age=31536000, immutable"
_CLEAR_SITE_DATA = '"cache"'




def _mck569_allowlist_worker(
    db_path: str,
    data_dir: str,
    session_id: int,
    class_id: int,
    image_name: str,
    label: str,
    seen,
) -> None:
    """Spawn target: build allowlist in an isolated process."""
    from pathlib import Path

    from live_prefetch import build_live_student_image_allowlist
    from school_db import SchoolDB

    school = SchoolDB(Path(db_path), Path(data_dir), live_database_url="")
    try:
        allowed = build_live_student_image_allowlist(school, session_id, class_id)
        seen[label] = image_name.lower() in allowed
    finally:
        school.close()


class Mck569PrefetchTests(unittest.TestCase):
    """Prefetch payload shape and image cache headers."""

    def setUp(self) -> None:
        """One MCF3M live class with a joinable student."""
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.app = create_app(
            db_path=root / "lloves.sqlite",
            data_dir=root / "data",
            testing=True,
        )
        self.school = self.app.config["SCHOOL_DB"]
        self.school.activate_from_semester_json()
        teacher = self.school.register_staff("teacher@gmail.com")
        self.teacher_id = int(teacher["id"])
        offering = self.school.assign_course(
            teacher_user_id=int(teacher["id"]),
            ontario_code="MCF3M",
        )
        library = self.school.create_library("MCF3M", origin="upload")
        self.school.attach_library(int(offering["id"]), int(library["id"]))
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
        self.school.game.begin_game(self.class_id)
        self.live = self.school.start_live_class_session(
            self.class_id, int(teacher["id"])
        )
        self.session_id = int(self.live["id"])
        self.school.ensure_live_session_items(self.session_id)
        self.student = self.app.test_client()
        self.student.post(
            "/auth/student-code",
            data={"code": self.live["session_code"], "name": "Maple"},
        )
        self.student.post("/student/mood", data={"mood": "good"})
        self.student.post("/student/character", data={"character": "fox"})
        from live_prefetch import reset_live_image_allowlist_cache_for_tests
        reset_live_image_allowlist_cache_for_tests()

    def _publish_image_on_item_in_school(self, school, url: str) -> None:
        """Publish one image item on a secondary school handle."""
        self._publish_image_on_item(url, school=school)

    def _publish_image_on_item(self, url: str, school=None) -> None:
        """Mark one session item published with an image URL for access tests."""
        db = school or self.school
        items = db.list_live_session_items(self.session_id)
        self.assertTrue(items, msg="expected seeded lifecycle rows")
        item_id = int(items[0]["id"])
        payload = items[0]
        raw = payload.get("item_json")
        if isinstance(raw, str) and raw.strip():
            body = json.loads(raw)
        elif isinstance(raw, dict):
            body = dict(raw)
        else:
            body = {}
        body["image_url"] = url
        with db._lock:
            db.conn.execute(
                """
                UPDATE live_session_items
                SET item_json = ?, status = 'active', published_at = datetime('now')
                WHERE id = ?
                """,
                (json.dumps(body), item_id),
            )
            db.conn.commit()


    def tearDown(self) -> None:
        self.school.close()
        self.tmp.cleanup()

    def test_prefetch_content_is_image_urls_only(self) -> None:
        """Prefetch ``content`` never carries stem, choices, or other text fields."""
        body = prefetch_image_body(
            {
                "stem": "Secret",
                "choices": [{"label": "A", "correct": True}],
                "image_url": "/api/classes/1/live-question-images/x.png",
                "options_image_urls": ["/api/classes/1/live-question-images/y.png"],
            }
        )
        self.assertEqual(set(body.keys()), set(body.keys()) & PREFETCH_IMAGE_KEYS)
        for field in _TEXT_PAYLOAD_KEYS:
            self.assertNotIn(field, body)
        for field in TEACHER_ONLY_FIELDS:
            self.assertNotIn(field, body)

    def test_state_prefetch_cards_have_no_text_fields(self) -> None:
        """Prefetch endpoint rows expose image URLs only (not embedded in /state)."""
        state = self.student.get("/api/student/state")
        self.assertEqual(state.status_code, 200)
        self.assertNotIn("prefetch_cards", state.get_json() or {})
        res = self.student.get("/api/student/prefetch-cards")
        self.assertEqual(res.status_code, 200)
        cards = (res.get_json() or {}).get("prefetch_cards")
        self.assertIsInstance(cards, list)
        self.assertLessEqual(len(cards), 3)
        for row in cards:
            self.assertEqual(set(row.keys()), set(row.keys()) & PREFETCH_ROW_KEYS)
            content = row.get("content") or {}
            self.assertEqual(set(content.keys()), set(content.keys()) & PREFETCH_IMAGE_KEYS)
            for field in _TEXT_PAYLOAD_KEYS:
                self.assertNotIn(field, content)
            blob = json.dumps(content)
            for forbidden in ('"stem"', '"options"', '"choices"', '"rank_options"'):
                self.assertNotIn(forbidden, blob)

    def test_content_addressed_live_image_cache(self) -> None:
        """SHA-256 live question images are private immutable with ETag 304."""
        digest = hashlib.sha256(_PNG).hexdigest()
        name = f"{digest}.png"
        folder = Path(self.school.data_dir) / "live-question-images" / str(self.class_id)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / name).write_bytes(_PNG)
        url = f"/api/classes/{self.class_id}/live-question-images/{name}"
        self._publish_image_on_item(url)
        first = self.student.get(url)
        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.headers.get("Cache-Control"), _CACHE_CONTROL_IMMUTABLE)
        etag = first.headers.get("ETag", "")
        self.assertIn(digest, etag)
        second = self.student.get(url, headers={"If-None-Match": etag})
        self.assertEqual(second.status_code, 304)

    def test_unpublished_hash_image_denied_until_prefetch(self) -> None:
        """Students cannot fetch arbitrary digests outside published or prefetch."""
        digest = hashlib.sha256(_PNG).hexdigest()
        name = f"{digest}.png"
        folder = Path(self.school.data_dir) / "live-question-images" / str(self.class_id)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / name).write_bytes(_PNG)
        url = f"/api/classes/{self.class_id}/live-question-images/{name}"
        res = self.student.get(url)
        self.assertIn(res.status_code, {403, 404})

    def test_teacher_only_solution_image_not_on_student_allowlist(self) -> None:
        """Stage prefetch allowlist must not admit teacher-only solution images."""
        from live_prefetch import (
            _metadata_row_image_filenames,
            build_live_student_image_allowlist,
            prefetch_live_image_filenames_readonly,
            reset_live_image_allowlist_cache_for_tests,
        )

        reset_live_image_allowlist_cache_for_tests()
        public_bytes = _PNG + b"public"
        secret_bytes = _PNG + b"secret"
        public_name = f"{hashlib.sha256(public_bytes).hexdigest()}.png"
        secret_name = f"{hashlib.sha256(secret_bytes).hexdigest()}.png"
        folder = Path(self.school.data_dir) / "live-question-images" / str(self.class_id)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / public_name).write_bytes(public_bytes)
        (folder / secret_name).write_bytes(secret_bytes)
        public_url = f"/api/classes/{self.class_id}/live-question-images/{public_name}"
        secret_url = f"/api/classes/{self.class_id}/live-question-images/{secret_name}"
        teacher = self.school.live_session_teacher_state_payload(self.session_id) or {}
        stage = str(teacher.get("stage") or "").strip()
        probe_row = {
            "item_id": "mck569:secret-key-img",
            "placement_key": "mck569:secret-key-img",
            "stage": stage,
            "type": "mc",
            "text": "Pick the graph.",
            "options": ["A", "B", "C", "D"],
            "image_url": public_url,
            "key": {"choice": "B", "image_url": secret_url, "text": "solution"},
        }
        self.assertIn(
            secret_name,
            _metadata_row_image_filenames(probe_row, self.class_id),
            msg="raw catalogue row references the teacher-only image",
        )
        original_meta = self.school.live_class_metadata_for_session

        def merged_metadata(session_id: int) -> dict:
            base = original_meta(session_id)
            merged = dict(base)
            merged["questions"] = list(base.get("questions") or []) + [probe_row]
            return merged

        self.school.live_class_metadata_for_session = merged_metadata
        try:
            reset_live_image_allowlist_cache_for_tests()
            readonly = prefetch_live_image_filenames_readonly(
                self.school,
                self.session_id,
                self.class_id,
            )
            lowered = {name.lower() for name in readonly}
            self.assertIn(public_name.lower(), lowered)
            self.assertNotIn(secret_name.lower(), lowered)
            allowed = build_live_student_image_allowlist(
                self.school,
                self.session_id,
                self.class_id,
            )
            self.assertIn(public_name.lower(), {n.lower() for n in allowed})
            self.assertNotIn(secret_name.lower(), {n.lower() for n in allowed})
            self.assertEqual(self.student.get(public_url).status_code, 200)
            self.assertIn(self.student.get(secret_url).status_code, {403, 404})
        finally:
            self.school.live_class_metadata_for_session = original_meta
            reset_live_image_allowlist_cache_for_tests()

    def test_live_image_get_one_public_payload_per_request(self) -> None:
        """Each content-addressed GET runs at most one student-public payload build."""
        from live_prefetch import reset_live_image_allowlist_cache_for_tests

        reset_live_image_allowlist_cache_for_tests()
        public_bytes = _PNG + b"perf-public"
        public_name = f"{hashlib.sha256(public_bytes).hexdigest()}.png"
        folder = Path(self.school.data_dir) / "live-question-images" / str(self.class_id)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / public_name).write_bytes(public_bytes)
        public_url = f"/api/classes/{self.class_id}/live-question-images/{public_name}"
        teacher = self.school.live_session_teacher_state_payload(self.session_id) or {}
        stage = str(teacher.get("stage") or "").strip()
        decoys: list[dict] = []
        for index in range(32):
            other_name = f"{hashlib.sha256(_PNG + bytes([index])).hexdigest()}.png"
            other_url = f"/api/classes/{self.class_id}/live-question-images/{other_name}"
            decoys.append(
                {
                    "item_id": f"mck569:decoy:{index}",
                    "placement_key": f"mck569:decoy:{index}",
                    "stage": stage,
                    "type": "mc",
                    "text": f"Decoy {index}",
                    "options": ["A", "B"],
                    "image_url": other_url,
                }
            )
        probe_row = {
            "item_id": "mck569:perf-public",
            "placement_key": "mck569:perf-public",
            "stage": stage,
            "type": "mc",
            "text": "Target",
            "options": ["A", "B", "C", "D"],
            "image_url": public_url,
        }
        original_meta = self.school.live_class_metadata_for_session

        def merged_metadata(session_id: int) -> dict:
            base = original_meta(session_id)
            merged = dict(base)
            merged["questions"] = list(base.get("questions") or []) + decoys + [probe_row]
            return merged

        original_public = self.school._student_public_item_payload
        builds: list[int] = []

        def counting_public(*args, **kwargs):
            builds.append(1)
            return original_public(*args, **kwargs)

        self.school.live_class_metadata_for_session = merged_metadata
        self.school._student_public_item_payload = counting_public
        try:
            reset_live_image_allowlist_cache_for_tests()
            response = self.student.get(public_url)
            self.assertEqual(response.status_code, 200)
            self.assertLessEqual(len(builds), 1)
            self.assertEqual(len(builds), 1)
        finally:
            self.school.live_class_metadata_for_session = original_meta
            self.school._student_public_item_payload = original_public
            reset_live_image_allowlist_cache_for_tests()


    def test_sign_out_clear_site_data(self) -> None:
        """Celebration sign-out and logout send Clear-Site-Data."""
        done = self.student.post("/student/celebration-done")
        if done.status_code == 302:
            self.assertEqual(done.headers.get("Clear-Site-Data"), _CLEAR_SITE_DATA)
        logout = self.student.get("/logout", follow_redirects=False)
        self.assertIn(logout.status_code, {302, 303})
        self.assertEqual(logout.headers.get("Clear-Site-Data"), _CLEAR_SITE_DATA)

    def test_live_image_enrichment_uses_file_extension(self) -> None:
        """SHA-256 live image URLs resolve to on-disk files and gain dimensions."""
        from question_image_figures import enrich_student_image_figures, reset_image_dimension_cache_for_tests

        reset_image_dimension_cache_for_tests()
        digest = hashlib.sha256(_PNG).hexdigest()
        name = f"{digest}.png"
        folder = Path(self.school.data_dir) / "live-question-images" / str(self.class_id)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / name).write_bytes(_PNG)
        url = f"/api/classes/{self.class_id}/live-question-images/{name}"
        out = enrich_student_image_figures(
            {"image_url": url},
            class_id=self.class_id,
            data_dir=Path(self.school.data_dir),
        )
        figures = out.get("image_urls") or []
        self.assertEqual(figures[0].get("width"), 1)
        self.assertEqual(figures[0].get("height"), 1)

    def test_curriculum_image_path_confined(self) -> None:
        """Curriculum bank URLs cannot escape the cache root via ``..``."""
        from question_image_figures import _resolve_image_path

        root = Path(self.tmp.name) / "curriculum"
        root.mkdir(parents=True, exist_ok=True)
        (root / "safe.png").write_bytes(_PNG)
        outside = Path(self.tmp.name) / "outside.png"
        outside.write_bytes(_PNG)
        ok = _resolve_image_path(
            "/curriculum-bank-images/MCF3M/safe.png",
            class_id=None,
            data_dir=Path(self.school.data_dir),
            curriculum_root=root,
        )
        self.assertIsNotNone(ok)
        escaped = _resolve_image_path(
            "/curriculum-bank-images/MCF3M/../outside.png",
            class_id=None,
            data_dir=Path(self.school.data_dir),
            curriculum_root=root,
        )
        self.assertIsNone(escaped)

    def test_prefetch_cards_reject_mismatched_class_id(self) -> None:
        """Prefetch builder returns nothing when the session class disagrees."""
        cards = build_student_prefetch_cards(
            self.school,
            self.session_id,
            self.class_id + 99_999,
        )
        self.assertEqual(cards, [])

    def test_landing_ended_clear_site_data(self) -> None:
        """Landing after live end clears cached question images."""
        anon = self.app.test_client()
        res = anon.get("/?ended=1")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.headers.get("Clear-Site-Data"), _CLEAR_SITE_DATA)

    def test_catchup_sign_out_clear_site_data(self) -> None:
        """Catch-up sign-out redirect busts HTTP cache before the next student."""
        res = self.student.get("/student/catchup/sign-out", follow_redirects=False)
        self.assertIn(res.status_code, {302, 303})
        self.assertEqual(res.headers.get("Clear-Site-Data"), _CLEAR_SITE_DATA)


    def test_live_image_get_skips_rank_display_writes(self) -> None:
        """Content-addressed image GET uses the readonly allowlist only."""
        from live_prefetch import reset_live_image_allowlist_cache_for_tests

        reset_live_image_allowlist_cache_for_tests()
        digest = hashlib.sha256(_PNG).hexdigest()
        name = f"{digest}.png"
        folder = Path(self.school.data_dir) / "live-question-images" / str(self.class_id)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / name).write_bytes(_PNG)
        url = f"/api/classes/{self.class_id}/live-question-images/{name}"
        self._publish_image_on_item(url)
        list_calls: list[int] = []
        original_list = self.school.list_live_session_items

        def tracking_list(session_id: int):
            list_calls.append(int(session_id))
            return original_list(session_id)

        original_claim = self.school._claim_rank_display_order

        def forbid_claim(*_args, **_kwargs):
            raise AssertionError("rank display claim during image GET")

        self.school.list_live_session_items = tracking_list
        self.school._claim_rank_display_order = forbid_claim
        try:
            first = self.student.get(url)
            second = self.student.get(url)
        finally:
            self.school.list_live_session_items = original_list
            self.school._claim_rank_display_order = original_claim
        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(list_calls, [])

    def test_catchup_only_student_fetches_question_image(self) -> None:
        """Catch-up identity without a live join can load hashes on catch-up cards."""
        from catchup_session import establish_catchup_identity

        digest = hashlib.sha256(_PNG).hexdigest()
        name = f"{digest}.png"
        folder = Path(self.school.data_dir) / "live-question-images" / str(self.class_id)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / name).write_bytes(_PNG)
        url = f"/api/classes/{self.class_id}/live-question-images/{name}"
        self._publish_image_on_item(url)
        session_row = self.school.get_live_session(self.session_id) or {}
        run_key = str(session_row.get("run_key") or "")
        teacher = self.school.live_session_teacher_state_payload(self.session_id) or {}
        module = str(teacher.get("live_module") or "M1")
        slot = str(teacher.get("live_slot") or "C1")
        self.school.invalidate_live_session_code(self.session_id)
        self.school.mint_open_catchup_link(self.class_id, run_key, module, slot)
        with self.school._lock:
            self.school.conn.execute(
                """
                INSERT INTO participation_runs (class_id, run_key, is_real, auto_is_real, discarded)
                VALUES (?, ?, 1, 1, 0)
                """,
                (self.class_id, run_key),
            )
            self.school.conn.execute(
                """
                INSERT INTO participation_items (
                    class_id, run_key, live_module, live_slot, question_key,
                    item_json, prompt_kind, offered_at
                ) VALUES (?, ?, ?, ?, 'mck569-img', ?, 'mc', datetime('now'))
                """,
                (
                    self.class_id,
                    run_key,
                    module,
                    slot,
                    json.dumps({"image_url": url}),
                ),
            )
            self.school.conn.commit()
        rows = self.school.game.conn.execute(
            "SELECT id FROM students WHERE class_id = ? ORDER BY id",
            (self.class_id,),
        ).fetchall()
        student_id = int(rows[0]["id"])
        self.school.set_student_pin(self.class_id, student_id, "8024", pin_set_by="default")
        catchup = self.app.test_client()
        stamp = self.school.catchup_pin_stamp(self.class_id, student_id)
        with catchup.session_transaction() as sess:
            establish_catchup_identity(sess, self.school, self.class_id, student_id, stamp)
            sess.pop("student_live_session_id", None)
        self.assertEqual(catchup.get(url).status_code, 200)

    def test_live_image_path_confined_against_symlink(self) -> None:
        """Live dimension probes cannot follow symlinks outside the class folder."""
        from question_image_figures import _resolve_image_path, reset_image_dimension_cache_for_tests

        reset_image_dimension_cache_for_tests()
        digest = hashlib.sha256(_PNG).hexdigest()
        name = f"{digest}.png"
        root = Path(self.school.data_dir) / "live-question-images" / str(self.class_id)
        root.mkdir(parents=True, exist_ok=True)
        outside = Path(self.school.data_dir) / "live-question-images" / "outside-secret.png"
        outside.write_bytes(_PNG)
        try:
            (root / name).symlink_to(outside)
        except OSError:
            self.skipTest("symlink not supported on this filesystem")
        url = f"/api/classes/{self.class_id}/live-question-images/{name}"
        resolved = _resolve_image_path(
            url,
            class_id=self.class_id,
            data_dir=Path(self.school.data_dir),
            curriculum_root=None,
        )
        self.assertIsNone(resolved)

    def test_image_gate_js(self) -> None:
        """Headless JS covers closed card paint and rank submit after fallback."""
        node = LMS_DIR / "static" / "live_question_image_gate.test.mjs"
        result = subprocess.run(
            ["node", str(node)],
            cwd=str(node.parent),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, msg=result.stderr or result.stdout)
        self.assertIn("ok", result.stdout)




    def test_prefetch_ch_changes_when_upcoming_slice_changes(self) -> None:
        """Prefetch channel moves when stage or the next-3 image slice changes."""
        from live_prefetch import prefetch_channel_token

        before = prefetch_channel_token(self.school, self.session_id, self.class_id)
        meta = self.school.live_class_metadata_for_session(self.session_id)
        stage = str(
            (self.school.live_session_teacher_state_payload(self.session_id) or {}).get(
                "stage"
            )
            or ""
        ).strip()
        alt = ""
        for page in meta.get("pages") or []:
            if not isinstance(page, dict):
                continue
            candidate = str(page.get("stage") or "").strip()
            if candidate and candidate.lower() != stage.lower():
                alt = candidate
                break
        self.assertTrue(alt, msg="expected two stages in seeded metadata")
        staff = self.app.test_client()
        staff.get("/auth/google?portal=staff")
        staff.get("/auth/google/callback?email=teacher@gmail.com&name=Teacher")
        verify = self.school.get_user_by_email("teacher@gmail.com")["verification_code"]
        staff.post("/verify-email", data={"code": verify})
        staff.post(
            f"/api/live-sessions/{self.session_id}/teacher-state",
            json={"stage": alt, "page_id": alt},
        )
        after = prefetch_channel_token(self.school, self.session_id, self.class_id)
        self.assertNotEqual(before, after)
        first = self.student.get("/api/student/state")
        ch = (first.get_json() or {}).get("prefetch_ch")
        self.assertEqual(ch, after)

    def test_prefetch_ch_stable_after_close_on_published_item(self) -> None:
        """Close does not move the channel when the upcoming prefetch slice is unchanged."""
        import importlib.util
        import logging
        import os
        import tempfile

        from live_prefetch import prefetch_channel_token

        logging.disable(logging.WARNING)
        os.environ.setdefault("ALLOW_DEV_VERIFICATION_CODE", "1")
        spec = importlib.util.spec_from_file_location(
            "load_class_script",
            Path(__file__).resolve().parents[1] / "scripts" / "load_class.py",
        )
        mod = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(mod)
        tmp = tempfile.mkdtemp()
        school = None
        try:
            fixtures, app = mod.seed(
                Path(tmp), 4, None, classes=1, items=1, include_mc=True, retain=True
            )
            fx = fixtures[0]
            school = app.config["SCHOOL_DB"]
            mod._budget_show_prepared_page(school, fx)
            mc = next(item for item in fx["items"] if item.get("kind") == "mc")
            self.assertEqual(200, mod._budget_publish(fx, mc))
            after_publish = prefetch_channel_token(
                school, int(fx["session_id"]), int(fx["class_id"])
            )
            mod._budget_close(fx, mc)
            after_close = prefetch_channel_token(
                school, int(fx["session_id"]), int(fx["class_id"])
            )
            self.assertEqual(
                after_publish,
                after_close,
                msg="close should not change prefetch_ch when upcoming slice is stable",
            )
        finally:
            logging.disable(logging.NOTSET)
            if school is not None:
                school.close()

    def test_load_budget_phones_prefetch_on_channel_change(self) -> None:
        """Budget phones GET prefetch-cards only when prefetch_ch changes."""
        import importlib.util
        import logging
        import os
        import tempfile

        from live_prefetch import prefetch_channel_token

        logging.disable(logging.WARNING)
        os.environ.setdefault("ALLOW_DEV_VERIFICATION_CODE", "1")
        spec = importlib.util.spec_from_file_location(
            "load_class_script",
            Path(__file__).resolve().parents[1] / "scripts" / "load_class.py",
        )
        mod = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(mod)
        tmp = tempfile.mkdtemp()
        school = None
        try:
            fixtures, app = mod.seed(
                Path(tmp), 4, None, classes=1, items=1, include_mc=True, retain=True
            )
            fx = fixtures[0]
            school = app.config["SCHOOL_DB"]
            mod._budget_reset_phone_http(fx)
            mod._budget_warmup(fx)
            traffic = mod._budget_per_seat_http(fx)
            self.assertGreaterEqual(traffic["per_seat_prefetch_requests"], 1.0)
            mc = next(item for item in fx["items"] if item.get("kind") == "mc")
            mod._budget_publish(fx, mc)
            for row in fx["students"]:
                mod._budget_student_poll(row)
            after_publish = prefetch_channel_token(
                school, int(fx["session_id"]), int(fx["class_id"])
            )
            prefetch_after_publish = mod._budget_per_seat_http(fx)[
                "per_seat_prefetch_requests"
            ]
            mod._budget_close(fx, mc)
            after_close = prefetch_channel_token(
                school, int(fx["session_id"]), int(fx["class_id"])
            )
            self.assertEqual(after_publish, after_close)
            for row in fx["students"]:
                mod._budget_student_poll(row)
            prefetch_after_close = mod._budget_per_seat_http(fx)[
                "per_seat_prefetch_requests"
            ]
            self.assertEqual(
                prefetch_after_close,
                prefetch_after_publish,
                msg="prefetch GET count should not rise on close when channel is stable",
            )
        finally:
            logging.disable(logging.NOTSET)
            if school is not None:
                school.close()

    def test_image_deck_publish_close_no_prefetch_bump(self) -> None:
        """Stage-wide channel stays stable through publish/close on image decks."""
        import importlib.util
        import logging
        import os
        import tempfile

        logging.disable(logging.WARNING)
        os.environ.setdefault("ALLOW_DEV_VERIFICATION_CODE", "1")
        spec = importlib.util.spec_from_file_location(
            "probe_imgcycle",
            Path(__file__).resolve().parents[1] / "scripts" / "probe_imgcycle.py",
        )
        probe = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(probe)
        spec2 = importlib.util.spec_from_file_location(
            "load_class_script",
            Path(__file__).resolve().parents[1] / "scripts" / "load_class.py",
        )
        load_class = importlib.util.module_from_spec(spec2)
        assert spec2.loader is not None
        spec2.loader.exec_module(load_class)
        tmp = tempfile.mkdtemp()
        try:
            fixtures, app = load_class.seed(
                Path(tmp), 4, None, classes=1, items=1, include_mc=True, retain=True
            )
            fx = fixtures[0]
            school = app.config["SCHOOL_DB"]
            load_class._budget_show_prepared_page(school, fx)
            result = probe.image_deck_budget_probe(school, fx)
            self.assertEqual(result.get("errors"), [], msg=result)
        finally:
            logging.disable(logging.NOTSET)
            school.close()

    def test_steady_poll_unchanged_bytes_budget(self) -> None:
        """Unchanged poll with a matching prefetch_ch stays within the steady size."""
        first = self.student.get("/api/student/state")
        data = first.get_json() or {}
        channel = str(data.get("prefetch_ch") or "")
        self.assertTrue(channel)
        second = self.student.get(
            "/api/student/state",
            query_string={
                "seq": data.get("state_seq"),
                "stamp": data.get("stamp"),
                "prefetch_ch": channel,
            },
        )
        body = second.get_json() or {}
        self.assertTrue(body.get("unchanged"))
        size = len(second.get_data() or b"")
        # MCK-594 stamp tokens; MCK-607 adds engagement_rev/epoch on steady unchanged;
        # MCK-627 adds the 8-character show/hide token.
        self.assertLessEqual(size, 300, msg=f"steady poll {size} B exceeds steady budget")

    def test_prefetch_build_skips_list_live_session_items(self) -> None:
        """Prefetch card build uses readonly lifecycle rows."""
        from live_prefetch import build_student_prefetch_cards

        calls: list[int] = []
        original = self.school.list_live_session_items

        def tracking(session_id: int):
            calls.append(int(session_id))
            return original(session_id)

        self.school.list_live_session_items = tracking
        try:
            build_student_prefetch_cards(self.school, self.session_id, self.class_id)
        finally:
            self.school.list_live_session_items = original
        self.assertEqual(calls, [])

    def test_prefetch_ch_omitted_when_channel_matches(self) -> None:
        """Repeat polls omit prefetch_ch when the client already has the channel."""
        first = self.student.get("/api/student/state")
        data = first.get_json() or {}
        channel = data.get("prefetch_ch")
        self.assertTrue(channel)
        second = self.student.get(f"/api/student/state?prefetch_ch={channel}")
        data2 = second.get_json() or {}
        self.assertNotIn("prefetch_ch", data2)
        self.assertNotIn("prefetch_cards", data2)

    def test_api_student_leave_clear_site_data(self) -> None:
        """Explicit leave clears cached live images."""
        res = self.student.post("/api/student/leave")
        self.assertEqual(res.status_code, 204)
        self.assertEqual(res.headers.get("Clear-Site-Data"), _CLEAR_SITE_DATA)

    def test_it_staff_preview_hash_without_ownership(self) -> None:
        """IT staff may load content-addressed images for classes they do not own."""
        digest = hashlib.sha256(_PNG).hexdigest()
        name = f"{digest}.png"
        folder = Path(self.school.data_dir) / "live-question-images" / str(self.class_id)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / name).write_bytes(_PNG)
        it_user = self.school.register_staff("solutions@mckenzian.com")
        with self.school._lock:
            self.school.conn.execute(
                "UPDATE users SET role = 'it' WHERE id = ?",
                (int(it_user["id"]),),
            )
            self.school.conn.commit()
        it_client = self.app.test_client()
        it_client.get("/auth/google?portal=staff")
        it_client.get(
            "/auth/google/callback?email=solutions@mckenzian.com&name=IT"
        )
        verify = self.school.get_user_by_email("solutions@mckenzian.com")[
            "verification_code"
        ]
        it_client.post("/verify-email", data={"code": verify})
        url = f"/api/classes/{self.class_id}/live-question-images/{name}"
        self.assertEqual(it_client.get(url).status_code, 200)


    def test_per_seat_state_payload_bytes(self) -> None:
        """Full student snapshot stays at or below the main-line 30-seat budget."""
        from app import json_safe

        payload = self.school.assemble_student_live_payload(
            self.session_id, self.class_id, int(self.school.game.conn.execute(
                "SELECT id FROM students WHERE class_id = ? ORDER BY id",
                (self.class_id,),
            ).fetchone()["id"]),
        )
        size = len(
            json.dumps(json_safe(payload), separators=(",", ":"), ensure_ascii=False).encode(
                "utf-8"
            )
        )
        self.assertLessEqual(size, 5090, msg=f"per-seat state {size} B exceeds main budget")



    def test_live_image_allowlist_two_process_read(self) -> None:
        """Each OS process builds allowlists from sqlite (no shared module cache)."""
        import multiprocessing as mp

        from school_db import SchoolDB

        digest = hashlib.sha256(_PNG).hexdigest()
        name = f"{digest}.png"
        folder = Path(self.school.data_dir) / "live-question-images" / str(self.class_id)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / name).write_bytes(_PNG)
        url = f"/api/classes/{self.class_id}/live-question-images/{name}"
        self._publish_image_on_item(url)
        db_path = self.school.db_path
        data_dir = self.school.data_dir
        session_id = self.session_id
        class_id = self.class_id
        manager = mp.Manager()
        seen = manager.dict()

        ctx = mp.get_context("spawn")
        workers = [
            ctx.Process(
                target=_mck569_allowlist_worker,
                args=(str(db_path), str(data_dir), session_id, class_id, name, f"w{i}", seen),
            )
            for i in range(2)
        ]
        for proc in workers:
            proc.start()
        for proc in workers:
            proc.join(timeout=60)
            self.assertEqual(proc.exitcode, 0, msg=f"worker failed with {proc.exitcode}")
        self.assertTrue(seen.get("w0"))
        self.assertTrue(seen.get("w1"))
        self.assertEqual(self.student.get(url).status_code, 200)


if __name__ == "__main__":
    unittest.main()
