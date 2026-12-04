"""MCK-573 / MCK-574: board images and edit-after-submit."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

LMS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(LMS_DIR))

os.environ.setdefault("ALLOW_DEV_VERIFICATION_CODE", "1")

from board_student_images import (  # noqa: E402
    board_image_url_allowed,
    can_read_board_image,
    parse_board_image_api_path,
    purge_board_images_for_run,
    store_student_board_image,
)
from board_ops import fold_one_board  # noqa: E402
from test_team_draw_mck242 import _png_shell, _zero_idat  # noqa: E402
from board_snapshot import snapshot_id  # noqa: E402
from question_board import QuestionBoardError, reopen_student_question_board, submitted_copy_covers  # noqa: E402
from test_question_board_mck31 import QuestionBoardTests, _stroke  # noqa: E402


def _tiny_jpeg() -> bytes:
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (120, 80), (180, 60, 60)).save(buf, format="JPEG")
    return buf.getvalue()


class BoardStudentImageTests(unittest.TestCase):
    """Storage validation for student uploads."""

    def test_portrait_image_contain_fit_letterboxes_width(self) -> None:
        """Portrait uploads use encoded dimensions, not the canvas size (MCK-573)."""
        script = LMS_DIR / "static" / "board_student_image_fit.test.mjs"
        proc = subprocess.run(
            ["node", str(script)],
            cwd=str(LMS_DIR / "static"),
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)

    def test_phone_toolbar_puts_picture_in_more_slot(self) -> None:
        """Insert image is wired for the phone overflow menu (MCK-573)."""
        js = (LMS_DIR / "static" / "question_board_ui.js").read_text(encoding="utf-8")
        css = (LMS_DIR / "static" / "student-portal.css").read_text(encoding="utf-8")
        self.assertIn("wirePhonePictureOverflow", js)
        self.assertIn('data-tool="picture"', js)
        self.assertIn('data-tool="more"', js)
        self.assertIn(".qboard-tool-more-menu", css)

    def test_store_rejects_svg_and_reencodes_jpeg(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        from board_contribution import TEAM_BOARD_IMAGE_LINE

        class Stub:
            data_dir = tmp.name

        school = Stub()
        board_key = "solo:1"
        with self.assertRaises(ValueError):
            store_student_board_image(school, 1, "rk", board_key, b"<svg></svg>")
        with self.assertRaises(ValueError) as team_blocked:
            store_student_board_image(school, 1, "rk", "team:0", _tiny_jpeg())
        self.assertEqual(str(team_blocked.exception), TEAM_BOARD_IMAGE_LINE)
        out = store_student_board_image(school, 1, "rk", board_key, _tiny_jpeg())
        self.assertIn("board-images", out["image_url"])
        self.assertIn("/solo~1/", out["image_url"])
        self.assertTrue(out["filename"].endswith(".jpg"))
        parsed = parse_board_image_api_path(out["image_url"])
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed[3], out["filename"])

    def test_purge_run_deletes_folder(self) -> None:
        tmp = tempfile.TemporaryDirectory()

        class Stub:
            data_dir = tmp.name

        school = Stub()
        store_student_board_image(school, 3, "abc", "solo:2", _tiny_jpeg())
        root = Path(tmp.name) / "board-images" / "3"
        self.assertTrue(any(root.rglob("*.jpg")))
        purge_board_images_for_run(school, 3, "abc")
        self.assertFalse(any(root.rglob("*.jpg")))

    def test_oversized_png_rejects_before_decode(self) -> None:
        """A compressed 13000×13000 PNG is refused from the header (MCK-573)."""
        tmp = tempfile.TemporaryDirectory()

        class Stub:
            data_dir = tmp.name

        school = Stub()
        bomb = _png_shell(13000, 13000, _zero_idat(13000, 13000))
        with self.assertRaises(ValueError):
            store_student_board_image(school, 1, "rk", "solo:1", bomb)

    def test_board_image_url_allowed_requires_board_segment(self) -> None:
        digest = "a" * 64
        good = f"/api/classes/7/board-images/rk/solo~1/{digest}.jpg"
        self.assertFalse(board_image_url_allowed(good, 7, "rk", "solo:2"))
        self.assertTrue(board_image_url_allowed(good, 7, "rk", "solo:1"))
        wrong_class = f"/api/classes/9/board-images/rk/solo~1/{digest}.jpg"
        self.assertFalse(board_image_url_allowed(wrong_class, 7, "rk", "solo:1"))

    def test_safe_board_image_url_rejects_loose_paths(self) -> None:
        """Front-end keeps only confined board-images paths."""
        script = LMS_DIR / "static" / "board_student_image_url.test.mjs"
        proc = subprocess.run(
            ["node", str(script)],
            cwd=str(LMS_DIR / "static"),
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)


class EditAfterSubmitTests(QuestionBoardTests):
    """Reopen, resubmit, and participation."""

    def _prompt_id(self) -> int:
        return self._add("Draw one", answer_with="board")

    def test_reopen_clears_feedback_and_unlocks(self) -> None:
        prompt_id = self._prompt_id()
        sid = self.ids[0]
        self.school.append_question_board_ops(self.session_id, prompt_id, sid, _stroke("a"))
        self.school.submit_question_board(self.session_id, prompt_id, sid, "")
        from question_board import question_run_key

        base, _gen = self.school._live_board_base_run_key(self.session_id)
        run_key = question_run_key(base, prompt_id)
        from question_board import save_copy_feedback

        save_copy_feedback(self.school, self.class_id, run_key, f"solo:{sid}", "Well done")
        reopen_student_question_board(self.school, self.session_id, prompt_id, sid)
        with self.school._lock:
            row = self.school.conn.execute(
                """
                SELECT feedback_text, student_edit_unlocked FROM board_answer_copies
                WHERE class_id = ? AND run_key = ? AND board_key = ?
                """,
                (self.class_id, run_key, f"solo:{sid}"),
            ).fetchone()
        self.assertEqual(str(row["feedback_text"] or ""), "")
        self.assertEqual(int(row["student_edit_unlocked"]), 1)

    def test_resubmit_no_double_participation(self) -> None:
        prompt_id = self._prompt_id()
        sid = self.ids[0]
        credits: list[int] = []
        real = self.school._credit_participation_on_submit

        def wrap(session, **kwargs):
            credits.append(int(kwargs.get("student_id") or 0))
            return real(session, **kwargs)

        self.school._credit_participation_on_submit = wrap  # type: ignore[method-assign]
        self.school.append_question_board_ops(self.session_id, prompt_id, sid, _stroke("a"))
        self.school.submit_question_board(self.session_id, prompt_id, sid, "")
        reopen_student_question_board(self.school, self.session_id, prompt_id, sid)
        self.school.append_question_board_ops(self.session_id, prompt_id, sid, _stroke("b"))
        self.school.submit_question_board(self.session_id, prompt_id, sid, "")
        self.assertEqual(credits, [sid])

    def test_closed_refuses_reopen(self) -> None:
        prompt_id = self._prompt_id()
        sid = self.ids[0]
        self.school.append_question_board_ops(self.session_id, prompt_id, sid, _stroke("a"))
        self.school.submit_question_board(self.session_id, prompt_id, sid, "")
        item = self.school.conn.execute(
            "SELECT id FROM live_session_items WHERE prompt_id = ?",
            (prompt_id,),
        ).fetchone()
        self.school.close_live_session_item(self.session_id, int(item["id"]))
        with self.assertRaises(QuestionBoardError) as exc:
            reopen_student_question_board(self.school, self.session_id, prompt_id, sid)
        self.assertEqual(exc.exception.status, 409)

    def test_submitted_copy_covers_respects_unlock(self) -> None:
        locked = [("solo:1", "[]", "2026-01-01", 0)]
        unlocked = [("solo:1", "[]", "2026-01-01", 1)]
        self.assertTrue(submitted_copy_covers(locked, "solo:1", "1"))
        self.assertFalse(submitted_copy_covers(unlocked, "solo:1", "1"))

    def test_snapshot_digest_tracks_board_seq(self) -> None:
        self.assertNotEqual(snapshot_id("rk", "solo:1", 1), snapshot_id("rk", "solo:1", 2))

    def test_close_resets_student_edit_unlocked(self) -> None:
        prompt_id = self._prompt_id()
        sid = self.ids[0]
        self.school.append_question_board_ops(self.session_id, prompt_id, sid, _stroke("a"))
        self.school.submit_question_board(self.session_id, prompt_id, sid, "")
        reopen_student_question_board(self.school, self.session_id, prompt_id, sid)
        item = self.school.conn.execute(
            "SELECT id FROM live_session_items WHERE prompt_id = ?",
            (prompt_id,),
        ).fetchone()
        self.school.close_live_session_item(self.session_id, int(item["id"]))
        from question_board import question_run_key

        base, _gen = self.school._live_board_base_run_key(self.session_id)
        run_key = question_run_key(base, prompt_id)
        with self.school._lock:
            row = self.school.conn.execute(
                """
                SELECT student_edit_unlocked FROM board_answer_copies
                WHERE class_id = ? AND run_key = ? AND board_key = ?
                """,
                (self.class_id, run_key, f"solo:{sid}"),
            ).fetchone()
        self.assertEqual(int(row["student_edit_unlocked"]), 0)

    def test_board_image_read_access_membership(self) -> None:
        """Uploader and teammate may read; another student may not."""
        prompt_id = self._prompt_id()
        sid = self.ids[0]
        other = self.ids[1]
        self.school.append_question_board_ops(self.session_id, prompt_id, sid, _stroke("a"))
        self.school.submit_question_board(self.session_id, prompt_id, sid, "")
        from question_board import question_run_key

        base, _gen = self.school._live_board_base_run_key(self.session_id)
        run_key = question_run_key(base, prompt_id)
        board_key = f"solo:{sid}"
        self.assertTrue(
            can_read_board_image(self.school, self.class_id, sid, run_key=run_key, board_key=board_key)
        )
        self.assertFalse(
            can_read_board_image(self.school, self.class_id, other, run_key=run_key, board_key=board_key)
        )
        self.assertFalse(can_read_board_image(self.school, self.class_id, None, run_key=run_key, board_key=board_key))


class BoardImageHttpE2ETests(QuestionBoardTests):
    """Flask upload, stored op, GET image/jpeg, and folded snapshot."""

    def _phone(self) -> Any:
        attendee = self.school.get_live_session_attendee(self.session_id, self.ids[0])
        self.assertIsNotNone(attendee)
        client = self.app.test_client()
        client.environ_base["HTTP_X_STUDENT_VISIT_TOKEN"] = str(attendee["visit_token"])
        return client

    def test_upload_op_get_and_snapshot(self) -> None:
        prompt_id = self._add("Upload test", answer_with="board")
        phone = self._phone()
        rv = phone.post(
            f"/api/student/question-board/{prompt_id}/image",
            data={"image": (io.BytesIO(_tiny_jpeg()), "tiny.jpg")},
            content_type="multipart/form-data",
        )
        self.assertEqual(rv.status_code, 200, rv.get_json())
        body = rv.get_json() or {}
        url = str(body.get("image_url") or "")
        self.assertIn("/board-images/", url)
        image_rv = phone.get(url)
        self.assertEqual(image_rv.status_code, 200)
        self.assertIn("image/jpeg", image_rv.content_type or "")
        op_rv = phone.post(
            f"/api/student/question-board/{prompt_id}/ops",
            json={
                "client_batch_id": "img1",
                "ops": [
                    {
                        "type": "board_image_set",
                        "id": "board-image",
                        "url": url,
                        "x": 0.1,
                        "y": 0.2,
                        "w": 0.4,
                        "h": 0.3,
                    }
                ],
            },
        )
        self.assertEqual(op_rv.status_code, 200, op_rv.get_json())
        base, _gen = self.school._live_board_base_run_key(self.session_id)
        from question_board import question_run_key

        run_key = question_run_key(base, prompt_id)
        rows = self.school.boards.load_keys(run_key, [f"solo:{self.ids[0]}"])
        stored = [json.loads(r["op"]) for r in rows if r.get("op")]
        types = {str(op.get("type") or "") for op in stored}
        self.assertIn("board_image_set", types)
        view = fold_one_board(rows, include_feedback=True)
        image = view.get("board_image")
        self.assertIsInstance(image, dict)
        self.assertEqual(str(image.get("url") or ""), url)

    def test_rejected_upload_returns_400_no_file(self) -> None:
        """Invalid uploads return 400 via _json_error(ValueError), not 500."""
        prompt_id = self._add("Reject upload", answer_with="board")
        phone = self._phone()
        before = list(Path(self.school.data_dir).glob("board-images/**/*.jpg"))
        rv = phone.post(
            f"/api/student/question-board/{prompt_id}/image",
            data={"image": (io.BytesIO(b"<svg></svg>"), "bad.svg")},
            content_type="multipart/form-data",
        )
        self.assertEqual(rv.status_code, 400, rv.get_data(as_text=True))
        after = list(Path(self.school.data_dir).glob("board-images/**/*.jpg"))
        self.assertEqual(len(after), len(before))

    def _phone_for(self, student_index: int) -> Any:
        sid = self.ids[student_index]
        attendee = self.school.get_live_session_attendee(self.session_id, sid)
        self.assertIsNotNone(attendee)
        client = self.app.test_client()
        client.environ_base["HTTP_X_STUDENT_VISIT_TOKEN"] = str(attendee["visit_token"])
        return client

    def test_team_board_image_upload_is_rejected_solo_still_allowed(self) -> None:
        """Team boards refuse new pictures; solo boards still accept them (MCK-611)."""
        from board_contribution import TEAM_BOARD_IMAGE_LINE

        group_id = self._add("Team image blocked", answer_with="board", group=True)
        lead = self._phone_for(0)
        blocked = lead.post(
            f"/api/student/question-board/{group_id}/image",
            data={"image": (io.BytesIO(_tiny_jpeg()), "tiny.jpg")},
            content_type="multipart/form-data",
        )
        self.assertEqual(blocked.status_code, 400, blocked.get_json())
        self.assertEqual((blocked.get_json() or {}).get("error"), TEAM_BOARD_IMAGE_LINE)
        solo_id = self._add("Solo image ok", answer_with="board")
        solo = self._phone_for(0)
        ok = solo.post(
            f"/api/student/question-board/{solo_id}/image",
            data={"image": (io.BytesIO(_tiny_jpeg()), "tiny.jpg")},
            content_type="multipart/form-data",
        )
        self.assertEqual(ok.status_code, 200, ok.get_json())


if __name__ == "__main__":
    from test_mck573_storage_blockers import (  # noqa: E402
        AllowlistTests,
        GenericOpsAllowlistTests,
        PixelCapTests,
        ReopenImageRetentionTests,
        RetentionTests,
        SnapshotCrossBoardTests,
        StaffBoardImageGetTests,
    )

    suite = unittest.TestSuite()
    suite.addTests(unittest.TestLoader().loadTestsFromTestCase(BoardStudentImageTests))
    suite.addTests(unittest.TestLoader().loadTestsFromTestCase(EditAfterSubmitTests))
    suite.addTests(unittest.TestLoader().loadTestsFromTestCase(BoardImageHttpE2ETests))
    suite.addTests(unittest.TestLoader().loadTestsFromTestCase(AllowlistTests))
    suite.addTests(unittest.TestLoader().loadTestsFromTestCase(GenericOpsAllowlistTests))
    suite.addTests(unittest.TestLoader().loadTestsFromTestCase(PixelCapTests))
    suite.addTests(unittest.TestLoader().loadTestsFromTestCase(SnapshotCrossBoardTests))
    suite.addTests(unittest.TestLoader().loadTestsFromTestCase(RetentionTests))
    suite.addTests(unittest.TestLoader().loadTestsFromTestCase(StaffBoardImageGetTests))
    suite.addTests(unittest.TestLoader().loadTestsFromTestCase(ReopenImageRetentionTests))
    unittest.TextTestRunner().run(suite)
