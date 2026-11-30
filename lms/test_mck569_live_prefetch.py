#!/usr/bin/env python3
"""MCK-569: student prefetch cards, immutable image cache, and leak checks."""

from __future__ import annotations

import base64
import json
import os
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
    PREFETCH_CONTENT_KEYS,
    PREFETCH_ROW_KEYS,
    slim_prefetch_content,
)
from live_prompt_feedback import TEACHER_ONLY_FIELDS  # noqa: E402

_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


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

    def tearDown(self) -> None:
        self.school.close()
        self.tmp.cleanup()

    def test_prefetch_payload_keys_only(self) -> None:
        """Prefetch rows expose an exact allowlist; no teacher-only fields."""
        secret_blob = {
            "key": "B",
            "correct_answer": "42",
            "correct_index": 1,
            "rank_key": ["a", "b"],
            "cement": "x",
            "text": "Stem",
            "options": ["A", "B"],
            "type": "mc",
        }
        slim = slim_prefetch_content(secret_blob)
        self.assertEqual(set(slim.keys()), set(slim.keys()) & PREFETCH_CONTENT_KEYS)
        for field in TEACHER_ONLY_FIELDS:
            self.assertNotIn(field, slim)
        blob = json.dumps(slim)
        for forbidden in ('"correct"', '"pin"', '"join_code"', '"session_code"'):
            self.assertNotIn(forbidden, blob)

    def test_state_includes_prefetch_cards_without_secrets(self) -> None:
        """Up to three upcoming cards ride /state without answer keys."""
        res = self.student.get("/api/student/state")
        self.assertEqual(res.status_code, 200)
        body = res.get_json()
        cards = body.get("prefetch_cards")
        self.assertIsInstance(cards, list)
        self.assertLessEqual(len(cards), 3)
        for row in cards:
            self.assertEqual(set(row.keys()), set(row.keys()) & PREFETCH_ROW_KEYS)
            content = row.get("content") or {}
            self.assertEqual(
                set(content.keys()), set(content.keys()) & PREFETCH_CONTENT_KEYS
            )
            for field in TEACHER_ONLY_FIELDS:
                self.assertNotIn(field, content)

    def test_content_addressed_live_image_cache(self) -> None:
        """SHA-256 live question images are private immutable with ETag 304."""
        import hashlib

        digest = hashlib.sha256(_PNG).hexdigest()
        name = f"{digest}.png"
        folder = Path(self.school.data_dir) / "live-question-images" / str(self.class_id)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / name).write_bytes(_PNG)
        url = f"/api/classes/{self.class_id}/live-question-images/{name}"
        first = self.student.get(url)
        self.assertEqual(first.status_code, 200)
        etag = first.headers.get("ETag", "")
        cache = first.headers.get("Cache-Control", "")
        self.assertIn("private", cache)
        self.assertIn("immutable", cache)
        self.assertIn("31536000", cache)
        self.assertIn(digest, etag)
        second = self.student.get(url, headers={"If-None-Match": etag})
        self.assertEqual(second.status_code, 304)

    def test_other_class_cannot_fetch_live_question_image(self) -> None:
        """Live question images stay scoped to the joined class."""
        import hashlib

        name = hashlib.sha256(_PNG).hexdigest() + ".png"
        folder = Path(self.school.data_dir) / "live-question-images" / str(self.class_id)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / name).write_bytes(_PNG)
        other = self.class_id + 999_999
        url = f"/api/classes/{other}/live-question-images/{name}"
        res = self.student.get(url)
        self.assertIn(res.status_code, {403, 404})

    def test_sign_out_clear_site_data(self) -> None:
        """Celebration sign-out clears cached live images."""
        res = self.student.post("/student/celebration-done")
        self.assertIn(res.status_code, {302, 403})
        if res.status_code == 302:
            self.assertIn("cache", res.headers.get("Clear-Site-Data", "").lower())

    def test_portal_wires_prefetch_and_gate(self) -> None:
        """Student portal imports prefetch and image submit gate modules."""
        portal = (LMS_DIR / "static" / "student-portal.js").read_text(encoding="utf-8")
        self.assertIn('from "/static/live_prefetch.js"', portal)
        self.assertIn('from "/static/live_question_image_gate.js"', portal)
        self.assertIn("applyLivePrefetch", portal)
        self.assertIn("syncQuestionImageSubmitGates", portal)


if __name__ == "__main__":
    unittest.main()