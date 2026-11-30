"""MCK-573 / MCK-574: board images and edit-after-submit."""

from __future__ import annotations

import io
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

LMS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(LMS_DIR))

os.environ.setdefault("ALLOW_DEV_VERIFICATION_CODE", "1")

from board_student_images import (  # noqa: E402
    can_read_board_image,
    purge_board_images_for_run,
    store_student_board_image,
)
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

        class Stub:
            data_dir = tmp.name

        school = Stub()
        with self.assertRaises(ValueError):
            store_student_board_image(school, 1, "rk", b"<svg></svg>")
        out = store_student_board_image(school, 1, "rk", _tiny_jpeg())
        self.assertIn("board-images", out["image_url"])
        self.assertTrue(out["filename"].endswith(".jpg"))

    def test_purge_run_deletes_folder(self) -> None:
        tmp = tempfile.TemporaryDirectory()

        class Stub:
            data_dir = tmp.name

        school = Stub()
        store_student_board_image(school, 3, "abc", _tiny_jpeg())
        root = Path(tmp.name) / "board-images" / "3"
        self.assertTrue(any(root.rglob("*.jpg")))
        purge_board_images_for_run(school, 3, "abc")
        self.assertFalse(any(root.glob("*")))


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


if __name__ == "__main__":
    suite = unittest.TestSuite()
    suite.addTests(unittest.TestLoader().loadTestsFromTestCase(BoardStudentImageTests))
    suite.addTests(unittest.TestLoader().loadTestsFromTestCase(EditAfterSubmitTests))
    unittest.TextTestRunner().run(suite)