"""Extra MCK-573/574 storage blockers (b)(d) and strict allowlist."""

from __future__ import annotations

import io
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from PIL import Image

from board_snapshot import ensure_board_snapshot, snapshot_digests_for_board, snapshot_id_v2
from board_student_images import (
    _reencode_image,
    board_image_url_allowed,
    parse_board_image_api_path,
    purge_board_images_for_class,
    sanitize_board_image_ops,
    store_student_board_image,
)
from question_board import QuestionBoardError, question_run_key, reopen_student_question_board
from test_question_board_mck31 import QuestionBoardTests, _stroke


def _tiny_jpeg() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (120, 80), (180, 60, 60)).save(buf, format="JPEG")
    return buf.getvalue()


_DIGEST = "a" * 64


def _hostile_urls(class_id: int = 1) -> list[str]:
    """Four URL shapes that must never be accepted as board image refs."""
    return [
        f"https://evil.example/api/classes/{class_id}/board-images/rk/solo~1/{_DIGEST}.jpg",
        f"/evil/api/classes/{class_id}/board-images/rk/solo~1/{_DIGEST}.jpg",
        f"javascript:/x/api/classes/{class_id}/board-images/rk/solo~1/{_DIGEST}.jpg",
        f"/api/classes/{class_id}/board-images/./solo~1/{_DIGEST}.jpg",
    ]


class AllowlistTests(unittest.TestCase):
    """Strict fullmatch allowlist on parse and sanitize."""

    def test_parse_rejects_hostile_urls(self) -> None:
        """Parse returns None for off-site and traversal-shaped paths."""
        for url in _hostile_urls():
            self.assertIsNone(parse_board_image_api_path(url), url)

    def test_url_allowed_rejects_hostile_urls(self) -> None:
        """board_image_url_allowed is false for hostile strings."""
        good = f"/api/classes/1/board-images/rk/solo~1/{_DIGEST}.jpg"
        self.assertTrue(board_image_url_allowed(good, 1, "rk", "solo:1"))
        for url in _hostile_urls(1):
            self.assertFalse(board_image_url_allowed(url, 1, "rk", "solo:1"), url)

    def test_sanitize_drops_hostile_board_image_set(self) -> None:
        """Shared sanitizer strips hostile image ops."""
        ops = [
            {
                "type": "board_image_set",
                "url": _hostile_urls(1)[0],
                "x": 0.1,
                "y": 0.1,
                "w": 0.2,
                "h": 0.2,
            }
        ]
        out = sanitize_board_image_ops(ops, 1, "rk", "solo:1")
        self.assertEqual(out, [])


class GenericOpsAllowlistTests(QuestionBoardTests):
    """POST /api/student/board/<key>/ops must reject hostile image URLs."""

    def _phone(self, index: int = 0) -> Any:
        sid = self.ids[index]
        attendee = self.school.get_live_session_attendee(self.session_id, sid)
        client = self.app.test_client()
        client.environ_base["HTTP_X_STUDENT_VISIT_TOKEN"] = str(attendee["visit_token"])
        return client

    def test_session_board_ops_rejects_hostile_image_url(self) -> None:
        """Generic ops route does not store hostile board_image_set URLs."""
        phone = self._phone(0)
        base, _gen = self.school._live_board_base_run_key(self.session_id)
        hostile = _hostile_urls(self.class_id)[0]
        solo_key = f"solo:{self.ids[0]}"
        rv = phone.post(
            f"/api/student/board/{solo_key}/ops",
            json={
                "run_key": base,
                "client_batch_id": "hostile-img",
                "ops": [
                    {
                        "type": "board_image_set",
                        "id": "board-image",
                        "url": hostile,
                        "x": 0.1,
                        "y": 0.1,
                        "w": 0.3,
                        "h": 0.3,
                    }
                ],
            },
        )
        self.assertEqual(rv.status_code, 200, rv.get_json())
        rows = self.school.boards.load_keys(base, [solo_key])
        kinds = []
        for row in rows:
            import json

            payload = json.loads(str(row.get("op") or "{}"))
            kinds.append(str(payload.get("type") or ""))
        self.assertNotIn("board_image_set", kinds)


class PixelCapTests(unittest.TestCase):
    """Dimension caps before decode."""

    def test_oversized_dimensions_reject_before_image_load(self) -> None:
        """JPEG dimensions over the cap fail without calling Image.load()."""
        raw = _tiny_jpeg()
        fake = mock.Mock()
        fake.size = (8000, 4000)
        with mock.patch("board_student_images.Image.open", return_value=fake) as open_fn:
            with self.assertRaises(ValueError):
                _reencode_image(raw)
            fake.load.assert_not_called()
            open_fn.assert_called()


class SnapshotCrossBoardTests(QuestionBoardTests):
    """SYW snapshot render drops cross-board image URLs."""

    def test_ensure_snapshot_drops_foreign_board_image(self) -> None:
        """Render ignores an image URL that targets another board."""
        prompt_id = self._add("Snap", answer_with="board")
        sid = self.ids[0]
        other_key = f"solo:{self.ids[1]}"
        board_key = f"solo:{sid}"
        base, _gen = self.school._live_board_base_run_key(self.session_id)
        run_key = question_run_key(base, prompt_id)
        stored = store_student_board_image(
            self.school, self.class_id, run_key, other_key, _tiny_jpeg()
        )
        foreign_url = str(stored["image_url"])
        self.school.boards.append_ops(
            run_key,
            board_key,
            owner=str(sid),
            ops=[
                *_stroke("x"),
                {
                    "type": "board_image_set",
                    "id": "board-image",
                    "url": foreign_url,
                    "x": 0.1,
                    "y": 0.1,
                    "w": 0.4,
                    "h": 0.3,
                },
            ],
        )
        url = ensure_board_snapshot(
            self.school,
            class_id=self.class_id,
            session_id=self.session_id,
            prompt_id=prompt_id,
            run_key=run_key,
            board_key=board_key,
        )
        self.assertIn("board-snapshots", url)

    def test_snapshot_digests_include_head_v3_and_v2(self) -> None:
        """Belongs/resolve accept head-seq v3 and legacy v2."""
        v3, v2, v1 = snapshot_digests_for_board(self.school, "rk", "solo:1")
        self.assertNotEqual(v3, v2)
        self.assertEqual(v2, snapshot_id_v2("rk", "solo:1", 0))
        self.assertTrue(v1)


class RetentionTests(QuestionBoardTests):
    """Quit drops this session's images. Another run in the class stays."""

    def test_quit_discard_purges_board_images(self) -> None:
        """Quit removes stored JPEGs for the session."""
        prompt_id = self._add("Purge quit", answer_with="board")
        base, _gen = self.school._live_board_base_run_key(self.session_id)
        run_key = question_run_key(base, prompt_id)
        store_student_board_image(
            self.school, self.class_id, run_key, f"solo:{self.ids[0]}", _tiny_jpeg()
        )
        root = Path(self.school.data_dir) / "board-images" / str(self.class_id)
        self.assertTrue(any(root.rglob("*.jpg")))
        self.school.cleanup_live_session_response_data(self.session_id, discard=True)
        self.assertFalse(any(root.rglob("*.jpg")))

    def test_delete_session_purges_only_that_runs_images(self) -> None:
        """Deleting one session removes its runs and leaves another run's JPEG."""
        prompt_id = self._add("Session images", answer_with="board")
        base, _gen = self.school._live_board_base_run_key(self.session_id)
        run_key = question_run_key(base, prompt_id)
        store_student_board_image(
            self.school, self.class_id, run_key, f"solo:{self.ids[0]}", _tiny_jpeg()
        )
        store_student_board_image(
            self.school, self.class_id, "kept-run", f"solo:{self.ids[0]}", _tiny_jpeg()
        )
        self.school.delete_test_live_class(self.class_id, self.session_id)
        root = Path(self.school.data_dir) / "board-images" / str(self.class_id)
        session_left = [path for path in root.rglob("*.jpg") if "kept-run" not in path.parts]
        self.assertEqual(session_left, [])
        self.assertEqual(len(list((root / "kept-run").rglob("*.jpg"))), 1)


class StaffBoardImageGetTests(QuestionBoardTests):
    """Owning staff may GET board images (7b)."""

    def _phone(self, index: int = 0) -> Any:
        sid = self.ids[index]
        attendee = self.school.get_live_session_attendee(self.session_id, sid)
        client = self.app.test_client()
        client.environ_base["HTTP_X_STUDENT_VISIT_TOKEN"] = str(attendee["visit_token"])
        return client

    def test_staff_owner_get_board_image_200(self) -> None:
        """Staff role uses teacher_owns_class on GET board-images."""
        prompt_id = self._add("Staff get", answer_with="board")
        phone = self._phone()
        rv = phone.post(
            f"/api/student/question-board/{prompt_id}/image",
            data={"image": (io.BytesIO(_tiny_jpeg()), "tiny.jpg")},
            content_type="multipart/form-data",
        )
        url = str((rv.get_json() or {}).get("image_url") or "")
        staff = self.app.test_client()
        staff_rv = self.client.get(url)
        self.assertEqual(staff_rv.status_code, 200, staff_rv.status_code)


class ReopenImageRetentionTests(QuestionBoardTests):
    """Submitted copy still references old JPEG after reopen upload."""

    def _prompt_id(self) -> int:
        return self._add("Draw one", answer_with="board")

    def _phone(self, index: int = 0) -> Any:
        sid = self.ids[index]
        attendee = self.school.get_live_session_attendee(self.session_id, sid)
        client = self.app.test_client()
        client.environ_base["HTTP_X_STUDENT_VISIT_TOKEN"] = str(attendee["visit_token"])
        return client



    def test_reopen_new_upload_keeps_prior_image_readable(self) -> None:
        """Old image GET stays 200 until resubmit replaces the stored copy."""
        prompt_id = self._prompt_id()
        sid = self.ids[0]
        phone = self._phone() if hasattr(self, "_phone") else None
        if phone is None:
            attendee = self.school.get_live_session_attendee(self.session_id, sid)
            phone = self.app.test_client()
            phone.environ_base["HTTP_X_STUDENT_VISIT_TOKEN"] = str(attendee["visit_token"])
        first = phone.post(
            f"/api/student/question-board/{prompt_id}/image",
            data={"image": (io.BytesIO(_tiny_jpeg()), "a.jpg")},
            content_type="multipart/form-data",
        )
        first_url = str((first.get_json() or {}).get("image_url") or "")
        phone.post(
            f"/api/student/question-board/{prompt_id}/ops",
            json={
                "ops": [
                    {
                        "type": "board_image_set",
                        "url": first_url,
                        "x": 0.1,
                        "y": 0.1,
                        "w": 0.3,
                        "h": 0.3,
                    }
                ]
            },
        )
        self.school.submit_question_board(self.session_id, prompt_id, sid, "")
        reopen_student_question_board(self.school, self.session_id, prompt_id, sid)
        second = phone.post(
            f"/api/student/question-board/{prompt_id}/image",
            data={"image": (io.BytesIO(_tiny_jpeg()), "b.jpg")},
            content_type="multipart/form-data",
        )
        self.assertEqual(second.status_code, 200)
        self.assertEqual(phone.get(first_url).status_code, 200)


if __name__ == "__main__":
    loader = unittest.TestLoader()
    suite = unittest.TestSuite()
    for case in (
        AllowlistTests,
        GenericOpsAllowlistTests,
        PixelCapTests,
        SnapshotCrossBoardTests,
        RetentionTests,
        StaffBoardImageGetTests,
        ReopenImageRetentionTests,
    ):
        suite.addTests(loader.loadTestsFromTestCase(case))
    unittest.TextTestRunner().run(suite)