"""MCK-573/574 follow-up: store isolation, retention, v2 links, catch-up upload."""

from __future__ import annotations

import ast
import hashlib
import io
import json
import sqlite3
import subprocess
import unittest
from pathlib import Path
from typing import Any

from PIL import Image

from board_ops import SqliteBoardOps
from board_snapshot import resolve_snapshot_file, snapshot_id_v2, snapshot_path
from board_student_images import store_student_board_image
from question_board import question_run_key
from test_question_board_mck31 import QuestionBoardTests, _stroke

LMS_DIR = Path(__file__).resolve().parent


def _jpeg(color: tuple[int, int, int]) -> bytes:
    """One small JPEG of ``color`` so each upload hashes differently."""
    buf = io.BytesIO()
    Image.new("RGB", (96, 64), color).save(buf, format="JPEG")
    return buf.getvalue()


def _main_v2(run_key: str, board_key: str) -> str:
    """Digest main stored for render v2: ``v2\\0run\\0board`` and nothing after."""
    raw = f"v2\0{run_key}\0{board_key}".encode()
    return hashlib.sha256(raw).hexdigest()[:32]


def _image_op(url: str) -> dict[str, Any]:
    """One board_image_set payload."""
    return {
        "type": "board_image_set",
        "id": "board-image",
        "url": url,
        "x": 0.1,
        "y": 0.1,
        "w": 0.4,
        "h": 0.3,
    }


class ModuleParseTests(unittest.TestCase):
    """The MCK-573 module must be valid Python when run as a script."""

    def test_mck573_574_module_parses(self) -> None:
        """``test_mck573_574.py`` has no IndentationError under ``__main__``."""
        source = (LMS_DIR / "test_mck573_574.py").read_text(encoding="utf-8")
        ast.parse(source)


class BoardStoreIsolationTests(unittest.TestCase):
    """Board writes must not query school tables on the board connection."""

    def test_isolated_store_appends_stroke_and_drops_image_without_class(self) -> None:
        """A private board DB accepts ink and drops board_image ops when class_id is absent."""
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        store = SqliteBoardOps(conn)
        store.ensure_schema()
        result = store.append_ops(
            "9",
            "solo:1",
            owner="1",
            ops=[
                {"type": "stroke_add", "id": "s1", "points": [[0.1, 0.2]]},
                _image_op("https://evil.example/pic.jpg"),
            ],
        )
        self.assertGreater(int(result["board_seq"]), 0)
        rows = store.load_keys("9", ["solo:1"])
        kinds = []
        for row in rows:
            payload = json.loads(str(row["op"]))
            kinds.append(str(payload.get("type") or ""))
        self.assertIn("stroke_add", kinds)
        self.assertNotIn("board_image_set", kinds)
        conn.close()


class MainV2SnapshotTests(QuestionBoardTests):
    """Links hashed on main as v2 without a sequence still resolve."""

    def test_main_v2_digest_omits_sequence(self) -> None:
        """v2 is ``v2\\0run\\0board``, the same bytes main wrote."""
        self.assertEqual(snapshot_id_v2("rk", "solo:1"), _main_v2("rk", "solo:1"))

    def test_main_v2_snapshot_link_resolves(self) -> None:
        """A file named with the main v2 digest is served for that board."""
        prompt_id = self._add("V2 link", answer_with="board")
        sid = self.ids[0]
        self.school.append_question_board_ops(
            self.session_id, prompt_id, sid, _stroke("ink")
        )
        base, _gen = self.school._live_board_base_run_key(self.session_id)
        run_key = question_run_key(base, prompt_id)
        board_key = f"solo:{sid}"
        digest = _main_v2(run_key, board_key)
        path = snapshot_path(self.school, self.class_id, digest)
        self.assertIsNotNone(path)
        assert path is not None
        path.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (8, 8), (1, 2, 3)).save(path, format="PNG")
        found = resolve_snapshot_file(
            self.school, self.class_id, self.session_id, prompt_id, digest
        )
        self.assertIsNotNone(found)


class ImageRetentionTests(QuestionBoardTests):
    """Only the current image and the submitted copy stay on disk."""

    def _phone(self, index: int = 0) -> Any:
        sid = self.ids[index]
        attendee = self.school.get_live_session_attendee(self.session_id, sid)
        client = self.app.test_client()
        client.environ_base["HTTP_X_STUDENT_VISIT_TOKEN"] = str(attendee["visit_token"])
        return client

    def _upload(self, phone: Any, prompt_id: int, color: tuple[int, int, int]) -> str:
        rv = phone.post(
            f"/api/student/question-board/{prompt_id}/image",
            data={"image": (io.BytesIO(_jpeg(color)), "pic.jpg")},
            content_type="multipart/form-data",
        )
        self.assertEqual(rv.status_code, 200, rv.get_data(as_text=True)[:300])
        return str((rv.get_json() or {}).get("image_url") or "")

    def _set_image(self, phone: Any, prompt_id: int, url: str) -> None:
        rv = phone.post(
            f"/api/student/question-board/{prompt_id}/ops",
            json={"ops": [_image_op(url)]},
        )
        self.assertEqual(rv.status_code, 200, rv.get_json())

    def test_replaced_upload_deletes_previous_file(self) -> None:
        """A new board_image_set removes the JPEG it replaced."""
        prompt_id = self._add("Replace", answer_with="board")
        phone = self._phone(0)
        first = self._upload(phone, prompt_id, (10, 20, 30))
        self._set_image(phone, prompt_id, first)
        second = self._upload(phone, prompt_id, (40, 50, 60))
        self._set_image(phone, prompt_id, second)
        root = Path(self.school.data_dir) / "board-images" / str(self.class_id)
        files = list(root.rglob("*.jpg"))
        self.assertEqual(len(files), 1)
        self.assertEqual(phone.get(first).status_code, 404)
        self.assertEqual(phone.get(second).status_code, 200)

    def test_resubmit_after_reopen_leaves_no_orphan(self) -> None:
        """Reopen, upload, and resubmit keep one JPEG and 404 the old URL."""
        prompt_id = self._add("Resubmit image", answer_with="board")
        phone = self._phone(0)
        sid = self.ids[0]
        first = self._upload(phone, prompt_id, (11, 22, 33))
        self._set_image(phone, prompt_id, first)
        self.school.append_question_board_ops(
            self.session_id, prompt_id, sid, _stroke("keep")
        )
        self.school.submit_question_board(self.session_id, prompt_id, sid, "")
        self.school.reopen_student_question_board(self.session_id, prompt_id, sid)
        second = self._upload(phone, prompt_id, (70, 80, 90))
        self.assertEqual(phone.get(first).status_code, 200)
        self._set_image(phone, prompt_id, second)
        self.school.submit_question_board(self.session_id, prompt_id, sid, "")
        root = Path(self.school.data_dir) / "board-images" / str(self.class_id)
        self.assertEqual(len(list(root.rglob("*.jpg"))), 1)
        self.assertEqual(phone.get(first).status_code, 404)
        self.assertEqual(phone.get(second).status_code, 200)


class ClassImagePurgeTests(QuestionBoardTests):
    """Permanent class delete clears the class folder; a session delete does not."""

    def test_session_delete_keeps_another_runs_image(self) -> None:
        """Deleting one session removes its runs and leaves another run's JPEG."""
        prompt_id = self._add("Session purge", answer_with="board")
        base, _gen = self.school._live_board_base_run_key(self.session_id)
        run_key = question_run_key(base, prompt_id)
        store_student_board_image(
            self.school, self.class_id, run_key, "solo:1", _jpeg((1, 2, 3))
        )
        store_student_board_image(
            self.school, self.class_id, "kept-run", "solo:1", _jpeg((4, 5, 6))
        )
        self.school.delete_test_live_class(self.class_id, self.session_id)
        root = Path(self.school.data_dir) / "board-images" / str(self.class_id)
        kept = list((root / "kept-run").rglob("*.jpg")) if (root / "kept-run").exists() else []
        self.assertEqual(len(kept), 1)
        session_left = [
            path for path in root.rglob("*.jpg") if "kept-run" not in path.parts
        ]
        self.assertEqual(session_left, [])

    def test_lesson_slides_delete_purges_run_images_and_row(self) -> None:
        """Removing a Lesson Slides entry deletes that run's files and the row."""
        prompt_id = self._add("Slides purge", answer_with="board")
        base, _gen = self.school._live_board_base_run_key(self.session_id)
        run_key = question_run_key(base, prompt_id)
        store_student_board_image(
            self.school, self.class_id, run_key, "solo:1", _jpeg((7, 8, 9))
        )
        store_student_board_image(
            self.school, self.class_id, "other-run", "solo:1", _jpeg((9, 8, 7))
        )
        with self.school._lock:
            self.school._upsert_lesson_slides_latest_unlocked(
                self.session_id,
                class_id=self.class_id,
                run_key=base,
                module="M1",
                slot="C2",
                ended_at="2026-11-30T00:00:00+00:00",
                session_code="CODE",
                is_test=True,
            )
            self.school.conn.commit()
        self.school.delete_lesson_slides_entry(self.class_id, "M1", "C2", True, base)
        with self.school._lock:
            row = self.school.conn.execute(
                """
                SELECT 1 FROM lesson_slides_latest
                WHERE class_id = ? AND live_module = 'M1' AND live_slot = 'C2'
                  AND is_test = 1 AND run_key = ?
                """,
                (self.class_id, base),
            ).fetchone()
        self.assertIsNone(row)
        root = Path(self.school.data_dir) / "board-images" / str(self.class_id)
        session_left = [
            path for path in root.rglob("*.jpg") if "other-run" not in path.parts
        ]
        self.assertEqual(session_left, [])
        self.assertEqual(len(list((root / "other-run").rglob("*.jpg"))), 1)

    def test_staff_permanent_delete_purges_class_board_images(self) -> None:
        """After a staff account delete commits, that class's board-images folder is gone."""
        store_student_board_image(
            self.school, self.class_id, "rk", "solo:1", _jpeg((3, 3, 3))
        )
        root = Path(self.school.data_dir) / "board-images" / str(self.class_id)
        self.assertTrue(any(root.rglob("*.jpg")))
        it_id = int(
            self.school.conn.execute(
                "SELECT id FROM users WHERE role = 'it' ORDER BY id LIMIT 1"
            ).fetchone()[0]
        )
        self.school.delete_staff_permanently(int(self.teacher["id"]), it_id)
        self.assertFalse(root.exists())


class CatchupImageTests(QuestionBoardTests):
    """Catch-up insert-image uses the same allowlist as the live board."""

    def _end_and_link(self, prompt_id: int) -> tuple[str, int]:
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
        return str(link["token"]), int(part["id"])

    def _catchup_client(self, index: int, token: str) -> Any:
        from catchup_session import establish_catchup_identity

        client = self.app.test_client()
        stamp = self.school.catchup_pin_stamp(self.class_id, self.ids[index])
        with client.session_transaction() as sess:
            establish_catchup_identity(
                sess, self.school, self.class_id, self.ids[index], stamp
            )
        return client

    def test_catchup_ops_reject_hostile_image_url(self) -> None:
        """An https board_image_set on a catch-up run is not stored."""
        prompt_id = self._add("Catch hostile", answer_with="board")
        token, item_id = self._end_and_link(prompt_id)
        with self.school._lock:
            self.school.conn.execute(
                "UPDATE catchup_links SET run_key = ? WHERE class_id = ?",
                ("orphan-run", self.class_id),
            )
            self.school.conn.execute(
                "UPDATE participation_items SET run_key = ? WHERE id = ?",
                ("orphan-run", item_id),
            )
            self.school.conn.commit()
        client = self._catchup_client(1, token)
        rv = client.post(
            f"/api/catchup/{token}/questions/{item_id}/board/ops",
            json={"ops": [_image_op("https://evil.example/pic.jpg")]},
        )
        self.assertEqual(rv.status_code, 200, rv.get_data(as_text=True)[:400])
        with self.school._lock:
            link = self.school.conn.execute(
                "SELECT run_key FROM catchup_links WHERE class_id = ?",
                (self.class_id,),
            ).fetchone()
        from question_board import catchup_run_key

        run_key = catchup_run_key(str(link["run_key"]), item_id)
        rows = self.school.boards.load_keys(run_key, [f"solo:{self.ids[1]}"])
        kinds = [str(json.loads(str(row["op"])).get("type") or "") for row in rows]
        self.assertNotIn("board_image_set", kinds)

    def test_catchup_board_image_upload_accepts_jpeg(self) -> None:
        """POST /api/catchup/.../board/image stores a confined JPEG."""
        prompt_id = self._add("Catch upload", answer_with="board")
        token, item_id = self._end_and_link(prompt_id)
        client = self._catchup_client(1, token)
        rv = client.post(
            f"/api/catchup/{token}/questions/{item_id}/board/image",
            data={"image": (io.BytesIO(_jpeg((12, 34, 56))), "pic.jpg")},
            content_type="multipart/form-data",
        )
        self.assertEqual(rv.status_code, 200, rv.get_data(as_text=True)[:400])
        url = str((rv.get_json() or {}).get("image_url") or "")
        self.assertIn("/board-images/", url)
        self.assertNotIn("https://", url)


class QuestionBackgroundJsTests(unittest.TestCase):
    """Question pictures stay paintable; student uploads stay confined."""

    def test_question_image_background_url_still_renders(self) -> None:
        """safeBoardImageUrl keeps /static and https question art."""
        script = LMS_DIR / "static" / "board_question_background.test.mjs"
        proc = subprocess.run(
            ["node", str(script)],
            cwd=str(LMS_DIR / "static"),
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)


class ReencodeCapTests(unittest.TestCase):
    """Pixel cap does not assign Pillow's process-wide decoder limit."""

    def test_reencode_does_not_assign_max_image_pixels(self) -> None:
        """``_reencode_image`` never writes Image.MAX_IMAGE_PIXELS."""
        source = (LMS_DIR / "board_student_images.py").read_text(encoding="utf-8")
        start = source.index("def _reencode_image")
        end = source.index("\ndef _referenced_board_image_filenames", start)
        body = source[start:end]
        self.assertNotIn("MAX_IMAGE_PIXELS", body)


_OWN = {
    ModuleParseTests: None,
    BoardStoreIsolationTests: None,
    MainV2SnapshotTests: {
        "test_main_v2_digest_omits_sequence",
        "test_main_v2_snapshot_link_resolves",
    },
    ImageRetentionTests: {
        "test_replaced_upload_deletes_previous_file",
        "test_resubmit_after_reopen_leaves_no_orphan",
    },
    ClassImagePurgeTests: {
        "test_session_delete_keeps_another_runs_image",
        "test_lesson_slides_delete_purges_run_images_and_row",
        "test_staff_permanent_delete_purges_class_board_images",
    },
    CatchupImageTests: {
        "test_catchup_ops_reject_hostile_image_url",
        "test_catchup_board_image_upload_accepts_jpeg",
    },
    QuestionBackgroundJsTests: None,
    ReencodeCapTests: None,
}


def load_tests(loader, tests, pattern):
    """Load only the follow-up cases, not inherited question-board tests."""
    suite = unittest.TestSuite()
    for case, names in _OWN.items():
        if not names:
            suite.addTests(loader.loadTestsFromTestCase(case))
            continue
        for name in names:
            suite.addTest(case(name))
    return suite


if __name__ == "__main__":
    unittest.main()
