"""MCK-573/574 follow-up: store isolation, retention, v2 links, catch-up upload."""

from __future__ import annotations

import ast
import hashlib
import io
import json
import multiprocessing
import sqlite3
import subprocess
import threading
import unittest
from concurrent.futures import ProcessPoolExecutor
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


def _parallel_board_upload(payload: tuple[str, str, int, str, str, bytes]) -> tuple[int, str]:
    """Upload one JPEG to a shared team board from its own process.

    A separate process matches a gunicorn worker: it has its own database
    connection and races the other uploads on the same board folder.

    Args:
        payload: Database path, data dir, class id, run key, board key, JPEG.

    Returns:
        HTTP-style status and the image URL, or the error text.
    """
    db_path, data_dir, class_id, run_key, board_key, jpeg = payload
    conn = sqlite3.connect(db_path, timeout=30)
    conn.row_factory = sqlite3.Row

    class _BoardSchool:
        """Just enough of a school for ``store_student_board_image``."""

    school = _BoardSchool()
    school.conn = conn
    school.data_dir = Path(data_dir)
    school.db_path = Path(db_path)
    school._lock = threading.Lock()
    school.boards = None
    try:
        saved = store_student_board_image(
            school, int(class_id), run_key, board_key, jpeg
        )
    except Exception as exc:  # noqa: BLE001 - the test records the 500
        return 500, f"{type(exc).__name__}: {exc}"
    finally:
        conn.close()
    return 200, str(saved.get("image_url") or "")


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

    def test_parallel_team_uploads_keep_every_ok_file(self) -> None:
        """Six simultaneous uploads to one team board keep every 200 file.

        Each upload runs in its own process, the way gunicorn workers share
        a board folder. Retention then leaves exactly the current image and
        the submitted copy.
        """
        prompt_id = self._add("Parallel team", answer_with="board", group=True)
        phone = self._phone(0)
        probe = self._upload(phone, prompt_id, (9, 9, 9))
        board_seg = probe.rstrip("/").split("/")[-2]
        board_key = board_seg.replace("~", ":", 1)
        base, _gen = self.school._live_board_base_run_key(self.session_id)
        run_key = question_run_key(base, prompt_id)
        colors = (
            (255, 0, 0),
            (0, 255, 0),
            (0, 0, 255),
            (255, 255, 0),
            (0, 255, 255),
            (255, 0, 255),
        )
        payloads = [
            (
                str(self.school.db_path),
                str(self.school.data_dir),
                int(self.class_id),
                run_key,
                board_key,
                _jpeg(color),
            )
            for color in colors
        ]
        context = multiprocessing.get_context("spawn")
        with ProcessPoolExecutor(max_workers=6, mp_context=context) as pool:
            results = list(pool.map(_parallel_board_upload, payloads))
        self.assertEqual([status for status, _url in results], [200] * 6, results)
        urls = [url for _status, url in results]
        self.assertEqual(len(set(urls)), 6)
        for url in urls:
            self.assertEqual(phone.get(url).status_code, 200, url)
        submitted = {
            "strokes": [{"id": "c0", "points": [[0.1, 0.2]]}],
            "texts": [],
            "board_image": {
                "url": urls[0],
                "x": 0.1,
                "y": 0.1,
                "w": 0.4,
                "h": 0.3,
            },
        }
        raw = json.dumps(submitted, separators=(",", ":"), sort_keys=True)
        with self.school._lock:
            self.school.conn.execute(
                """
                INSERT INTO board_answer_copies (
                    class_id, run_key, board_key, strokes_json, byte_size,
                    text, updated_at
                ) VALUES (?, ?, ?, ?, ?, '', ?)
                """,
                (
                    self.class_id,
                    run_key,
                    board_key,
                    raw,
                    len(raw.encode("utf-8")),
                    "2026-11-30T00:00:00+00:00",
                ),
            )
            self.school.conn.commit()
        self._set_image(phone, prompt_id, urls[1])
        root = Path(self.school.data_dir) / "board-images" / str(self.class_id)
        names = sorted(path.name for path in root.rglob("*.jpg"))
        self.assertEqual(
            names,
            sorted(url.rstrip("/").split("/")[-1] for url in urls[:2]),
        )
        self.assertEqual(phone.get(urls[0]).status_code, 200)
        self.assertEqual(phone.get(urls[1]).status_code, 200)
        for url in urls[2:]:
            self.assertEqual(phone.get(url).status_code, 404, url)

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
        """Lesson Slides delete drops dangling image pointers on copy rows.

        An image-only copy for the deleted run is removed. A copy that
        still has ink keeps its row with ``board_image`` cleared. Another
        run's copy and file stay.
        """
        prompt_id = self._add("Slides purge", answer_with="board")
        base, _gen = self.school._live_board_base_run_key(self.session_id)
        run_key = question_run_key(base, prompt_id)
        image_only = store_student_board_image(
            self.school, self.class_id, run_key, "solo:1", _jpeg((7, 8, 9))
        )
        with_ink = store_student_board_image(
            self.school, self.class_id, run_key, "solo:2", _jpeg((8, 7, 6))
        )
        other = store_student_board_image(
            self.school, self.class_id, "other-run", "solo:1", _jpeg((9, 8, 7))
        )

        def _copy(run: str, board: str, url: str, *, strokes: list[dict[str, Any]]) -> None:
            """Insert one saved copy that points at ``url``."""
            blob = {
                "board_image": {"url": url, "x": 0.1, "y": 0.1, "w": 0.4, "h": 0.3},
                "strokes": strokes,
                "texts": [],
            }
            raw = json.dumps(blob, separators=(",", ":"), sort_keys=True)
            self.school.conn.execute(
                """
                INSERT INTO board_answer_copies (
                    class_id, run_key, board_key, strokes_json, byte_size,
                    text, updated_at
                ) VALUES (?, ?, ?, ?, ?, '', ?)
                """,
                (
                    self.class_id,
                    run,
                    board,
                    raw,
                    len(raw.encode("utf-8")),
                    "2026-11-30T00:00:00+00:00",
                ),
            )

        with self.school._lock:
            _copy(run_key, "solo:1", str(image_only["image_url"]), strokes=[])
            _copy(
                run_key,
                "solo:2",
                str(with_ink["image_url"]),
                strokes=[{"id": "c0", "points": [[0.1, 0.2]]}],
            )
            _copy("other-run", "solo:1", str(other["image_url"]), strokes=[])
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
            gone = self.school.conn.execute(
                """
                SELECT id FROM board_answer_copies
                WHERE class_id = ? AND run_key = ? AND board_key = 'solo:1'
                """,
                (self.class_id, run_key),
            ).fetchone()
            kept = self.school.conn.execute(
                """
                SELECT strokes_json FROM board_answer_copies
                WHERE class_id = ? AND run_key = ? AND board_key = 'solo:2'
                """,
                (self.class_id, run_key),
            ).fetchone()
            untouched = self.school.conn.execute(
                """
                SELECT strokes_json FROM board_answer_copies
                WHERE class_id = ? AND run_key = 'other-run' AND board_key = 'solo:1'
                """,
                (self.class_id,),
            ).fetchone()
        self.assertIsNone(gone)
        self.assertIsNotNone(kept)
        kept_blob = json.loads(str(kept["strokes_json"]))
        self.assertNotIn("board_image", kept_blob)
        self.assertEqual(len(kept_blob.get("strokes") or []), 1)
        self.assertIsNotNone(untouched)
        self.assertIn("board_image", json.loads(str(untouched["strokes_json"])))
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
        "test_parallel_team_uploads_keep_every_ok_file",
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
