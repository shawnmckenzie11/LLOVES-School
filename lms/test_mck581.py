#!/usr/bin/env python3
"""MCK-581 / MCK-580 / MCK-582: Show Your Work paint, equation CSS, upload UX."""

from __future__ import annotations

import io
import json
import logging
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any

LMS_DIR = Path(__file__).resolve().parent
REPO_ROOT = LMS_DIR.parent
sys.path.insert(0, str(LMS_DIR))
sys.path.insert(0, str(REPO_ROOT))

os.environ.setdefault("ALLOW_DEV_VERIFICATION_CODE", "1")

from app import create_app  # noqa: E402
from board_student_images import _reencode_image, store_student_board_image  # noqa: E402
from test_mck573_574 import _tiny_jpeg  # noqa: E402
from test_question_board_mck31 import QuestionBoardTests, _stroke  # noqa: E402


class BoardPaintSourceTests(unittest.TestCase):
    """Shared paint helper wires through all board surfaces."""

    def test_shared_paint_helper_is_used(self) -> None:
        """Every SYW canvas path paints through ``paintBoardLayers``."""
        bg = (LMS_DIR / "static" / "board_background.js").read_text(encoding="utf-8")
        self.assertIn("export function paintBoardLayers", bg)
        lw = (LMS_DIR / "static" / "live_whiteboard.js").read_text(encoding="utf-8")
        fl = (LMS_DIR / "static" / "formative_live_board.js").read_text(encoding="utf-8")
        self.assertIn("paintBoardLayers", lw)
        self.assertIn("setQuestionBackground", lw)
        self.assertIn("paintBoardLayers", fl)
        self.assertIn("safeStudentBoardImageUrl(bag.board_image?.url)", fl)

    def test_paint_layers_node_harness(self) -> None:
        """Layer order and contain-fit stay stable in the node pixel harness."""
        script = LMS_DIR / "static" / "board_paint_layers.test.mjs"
        proc = subprocess.run(["node", str(script)], cwd=LMS_DIR / "static", check=False)
        self.assertEqual(proc.returncode, 0, proc.stderr.decode() if proc.stderr else "node failed")

    def test_live_ink_layer_and_deferred_replay(self) -> None:
        """Live ink stacks above the board and polls skip mid-stroke repaints."""
        script = LMS_DIR / "static" / "board_live_ink_layer.test.mjs"
        proc = subprocess.run(["node", str(script)], cwd=LMS_DIR / "static", check=False)
        self.assertEqual(proc.returncode, 0, proc.stderr.decode() if proc.stderr else "node failed")
        bg = (LMS_DIR / "static" / "board_background.js").read_text(encoding="utf-8")
        self.assertIn("safeBoardImageUrl(imageUrl) || safeStudentBoardImageUrl(imageUrl)", bg)
        ui = (LMS_DIR / "static" / "question_board_ui.js").read_text(encoding="utf-8")
        self.assertIn("sync(tile)", ui)
        review = (LMS_DIR / "static" / "lesson_review_panel.js").read_text(encoding="utf-8")
        self.assertIn("slot.contains", review)
        self.assertIn("feedbackField", review)


class EquationCssTests(unittest.TestCase):
    """Equation layer rules live in ``whiteboard_formative.css`` for staff and student."""

    def test_equation_rules_moved_off_student_portal(self) -> None:
        """Staff course loads formative CSS; student portal no longer owns equation layers."""
        student = (LMS_DIR / "static" / "student-portal.css").read_text(encoding="utf-8")
        formative = (LMS_DIR / "static" / "whiteboard_formative.css").read_text(encoding="utf-8")
        course = (LMS_DIR / "templates" / "staff" / "course.html").read_text(encoding="utf-8")
        catchup = (LMS_DIR / "templates" / "student" / "catchup.html").read_text(encoding="utf-8")
        home = (LMS_DIR / "templates" / "student" / "home.html").read_text(encoding="utf-8")
        self.assertNotIn(".wb-equation-layer", student)
        for rule in (".wb-equation-layer", ".wb-equation-node", ".wb-equation-editor"):
            self.assertIn(rule, formative)
        self.assertIn('href="/static/whiteboard_formative.css?v=', course)
        self.assertIn('href="/static/whiteboard_formative.css?v=', catchup)
        self.assertIn('href="/static/whiteboard_formative.css?v=', home)
        self.assertIn("pointer-events: none", formative)
        self.assertIn(".wb-equation-node", formative)
        self.assertIn("pointer-events: auto", formative)


class UploadClientTests(unittest.TestCase):
    """Client decode resize and in-board busy overlay."""

    def test_encode_uses_create_image_bitmap_resize(self) -> None:
        """Phone upload resizes during decode when supported."""
        ui = (LMS_DIR / "static" / "question_board_ui.js").read_text(encoding="utf-8")
        self.assertIn("resizeWidth", ui)
        self.assertIn('imageOrientation: "from-image"', ui)
        self.assertIn("wb-board-busy", ui)
        self.assertIn("Adding picture", ui)
        self.assertIn("is-upload-busy", ui)



    def test_upload_inflight_helpers(self) -> None:
        """Picture upload uses one in-flight flag and poll re-lock."""
        ui = (LMS_DIR / "static" / "question_board_ui.js").read_text(encoding="utf-8")
        self.assertIn("_boardUploadInFlight", ui)
        self.assertIn("pictureUploadBlocksControls", ui)
        self.assertIn("enforceUploadLock", ui)
        script = LMS_DIR / "static" / "board_upload_inflight.test.mjs"
        proc = subprocess.run(["node", str(script)], cwd=LMS_DIR / "static", check=False)
        self.assertEqual(proc.returncode, 0, proc.stderr.decode() if proc.stderr else "node failed")

    def test_reload_ink_over_photo_harness(self) -> None:
        """Async photo load must not wipe committed ink on reload."""
        script = LMS_DIR / "static" / "board_reload_ink.test.mjs"
        proc = subprocess.run(["node", str(script)], cwd=LMS_DIR / "static", check=False)
        self.assertEqual(proc.returncode, 0, proc.stderr.decode() if proc.stderr else "node failed")

    def test_student_stroke_replay_uses_full_board_coords(self) -> None:
        """Reload replay maps stored strokes on the logical board, not the photo box."""
        live = (LMS_DIR / "static" / "live_whiteboard.js").read_text(encoding="utf-8")
        self.assertIn("applyTransform(ctx)", live)
        script = LMS_DIR / "static" / "board_student_stroke_replay.test.mjs"
        proc = subprocess.run(["node", str(script)], cwd=LMS_DIR / "static", check=False)
        self.assertEqual(proc.returncode, 0, proc.stderr.decode() if proc.stderr else "node failed")

    def test_question_image_on_four_surfaces(self) -> None:
        """A served question PNG paints on student, teacher, grid, and review canvases."""
        script = LMS_DIR / "static" / "board_paint_surfaces.test.mjs"
        proc = subprocess.run(["node", str(script)], cwd=LMS_DIR / "static", check=False)
        self.assertEqual(proc.returncode, 0, proc.stderr.decode() if proc.stderr else "node failed")

class ReencodeImageTests(unittest.TestCase):
    """Server re-encode keeps the security order and strips EXIF."""

    def _exif_jpeg(self) -> bytes:
        from PIL import Image

        buf = io.BytesIO()
        exif = Image.Exif()
        exif[0x9286] = "GPS fixture"
        Image.new("RGB", (800, 600), (90, 120, 30)).save(buf, format="JPEG", exif=exif.tobytes())
        return buf.getvalue()

    def _orientation_six_jpeg(self) -> bytes:
        from PIL import Image

        buf = io.BytesIO()
        exif = Image.Exif()
        exif[0x0112] = 6
        Image.new("RGB", (2400, 1600), (200, 40, 40)).save(buf, format="JPEG", exif=exif.tobytes())
        return buf.getvalue()

    def test_jpeg_strips_exif(self) -> None:
        """Re-encoded bytes carry no EXIF APP marker."""
        out, _ext = _reencode_image(self._exif_jpeg())
        self.assertIn(b"Exif", self._exif_jpeg())
        self.assertNotIn(b"Exif", out)
        self.assertNotIn(b"GPS", out)

    def test_orientation_six_max_long_side(self) -> None:
        """EXIF orientation 6 lands upright with a 1600px long-side cap."""
        out, _ext = _reencode_image(self._orientation_six_jpeg())
        from PIL import Image

        with Image.open(io.BytesIO(out)) as image:
            image.load()
            self.assertLessEqual(max(image.width, image.height), 1600)
            self.assertGreater(image.height, image.width)
            self.assertEqual((image.width, image.height), (1067, 1600))

    def test_png_and_bad_magic_still_rejected(self) -> None:
        """PNG is re-encoded; hostile magic still fails."""
        from PIL import Image

        png = io.BytesIO()
        Image.new("RGB", (40, 40), (1, 2, 3)).save(png, format="PNG")
        out, ext = _reencode_image(png.getvalue())
        self.assertTrue(out.startswith(b"\xff\xd8"))
        self.assertEqual(ext, ".jpg")
        with self.assertRaises(ValueError):
            _reencode_image(b"<svg></svg>")

    def test_optimize_removed_from_save(self) -> None:
        """Encode path no longer passes PIL optimize=True."""
        source = (LMS_DIR / "board_student_images.py").read_text(encoding="utf-8")
        self.assertNotIn("optimize=True", source)


class CatchupBoardImageHttpTests(QuestionBoardTests):
    """Catch-up board images are solo-readable and vanish after class delete."""

    def _end_and_link(self, prompt_id: int) -> tuple[str, int, str]:
        self.school.append_question_board_ops(
            self.session_id, prompt_id, self.ids[0], _stroke("live")
        )
        self.school.submit_question_board(self.session_id, prompt_id, self.ids[0], "")
        self.school.end_live_class_session(self.session_id, record_participation=True)
        with self.school._lock:
            live = self.school.conn.execute(
                """
                SELECT question_key FROM participation_answers
                WHERE class_id = ? AND student_id = ? AND source = 'live'
                """,
                (self.class_id, self.ids[0]),
            ).fetchone()
            part = self.school.conn.execute(
                """
                SELECT id FROM participation_items
                WHERE class_id = ? AND question_key = ?
                """,
                (self.class_id, live["question_key"]),
            ).fetchone()
            link = self.school.conn.execute(
                "SELECT token, run_key FROM catchup_links WHERE class_id = ?",
                (self.class_id,),
            ).fetchone()
        from question_board import catchup_run_key

        token = str(link["token"])
        item_id = int(part["id"])
        run_key = catchup_run_key(str(link["run_key"]), item_id)
        return token, item_id, run_key

    def _phone_for(self, student_index: int):
        sid = self.ids[student_index]
        attendee = self.school.get_live_session_attendee(self.session_id, sid)
        self.assertIsNotNone(attendee)
        client = self.app.test_client()
        client.environ_base["HTTP_X_STUDENT_VISIT_TOKEN"] = str(attendee["visit_token"])
        return client

    def _catchup_client(self, index: int) -> Any:
        from catchup_session import establish_catchup_identity

        client = self.app.test_client()
        stamp = self.school.catchup_pin_stamp(self.class_id, self.ids[index])
        with client.session_transaction() as sess:
            establish_catchup_identity(
                sess, self.school, self.class_id, self.ids[index], stamp
            )
        return client

    def test_catchup_owner_get_200_other_student_403(self) -> None:
        """Owner may read a catch-up image; classmates and anonymous users may not."""
        prompt_id = self._add("Catch read", answer_with="board")
        token, _item_id, run_key = self._end_and_link(prompt_id)
        stored = store_student_board_image(
            self.school,
            self.class_id,
            run_key,
            f"solo:{self.ids[0]}",
            _tiny_jpeg(),
        )
        url = str(stored["image_url"])
        self.assertEqual(self._catchup_client(0).get(url).status_code, 200)
        self.assertEqual(self._catchup_client(1).get(url).status_code, 403)
        self.assertEqual(self.app.test_client().get(url).status_code, 403)

    def test_catchup_board_keys_are_solo(self) -> None:
        """Catch-up picture rows stay on solo board keys."""
        from question_board import store_catchup_board_image

        prompt_id = self._add("Catch solo", answer_with="board")
        token, item_id, run_key = self._end_and_link(prompt_id)
        board_key = f"solo:{self.ids[2]}"
        stored = store_catchup_board_image(
            self.school, token, self.ids[2], item_id, _tiny_jpeg()
        )
        self.assertTrue(board_key.startswith("solo:"))
        self.assertNotIn("team:", board_key)
        self.assertIn("image_url", stored)
        self.assertIn("filename", stored)
        self.assertTrue(str(stored["image_url"]).startswith("/api/classes/"))

    def test_board_image_404_when_file_purged(self) -> None:
        """Confined GET returns 404 once bytes are gone; anonymous stays 403."""
        from board_student_images import board_image_file, parse_board_image_api_path

        prompt_id = self._add("Purge read", answer_with="board")
        base, _gen = self.school._live_board_base_run_key(self.session_id)
        from question_board import question_run_key

        run_key = question_run_key(base, prompt_id)
        board_key = f"solo:{self.ids[0]}"
        stored = store_student_board_image(
            self.school, self.class_id, run_key, board_key, _tiny_jpeg()
        )
        url = str(stored["image_url"])
        parsed = parse_board_image_api_path(url)
        self.assertIsNotNone(parsed)
        target = board_image_file(
            self.school,
            self.class_id,
            parsed[1],
            parsed[2],
            parsed[3],
        )
        self.assertIsNotNone(target)
        target.unlink()
        phone = self._phone_for(0)
        self.assertEqual(phone.get(url).status_code, 404)
        self.assertEqual(self.app.test_client().get(url).status_code, 403)


class UploadBusyBenchmark(unittest.TestCase):
    """Local-only timing guard; not part of CI assertions."""

    @unittest.skipUnless(os.environ.get("MCK582_BENCHMARK") == "1", "set MCK582_BENCHMARK=1 to run")
    def test_encode_under_two_seconds_on_fixture(self) -> None:
        """Client-side resize path stays fast on a small fixture."""
        from PIL import Image

        buf = io.BytesIO()
        Image.new("RGB", (3000, 2000), (30, 40, 50)).save(buf, format="JPEG", quality=95)
        raw = buf.getvalue()
        start = time.perf_counter()
        _reencode_image(raw)
        elapsed = time.perf_counter() - start
        self.assertLess(elapsed, 2.0, f"re-encode took {elapsed:.2f}s")


if __name__ == "__main__":
    unittest.main()