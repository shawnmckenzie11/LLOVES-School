"""MCK-573/574 follow-up: store isolation, retention, v2 links, catch-up upload."""

from __future__ import annotations

import ast
import hashlib
import io
import json
import multiprocessing
import os
import sqlite3
import subprocess
import threading
import time
import unittest
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any

from PIL import Image

from board_ops import SqliteBoardOps
from board_snapshot import resolve_snapshot_file, snapshot_id_v2, snapshot_path
import board_student_images as board_images
from board_student_images import MAX_UNREFERENCED_BOARD_IMAGES, store_student_board_image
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
    except ValueError as exc:
        return 400, str(exc)
    except Exception as exc:  # noqa: BLE001 - the test records the 500
        return 500, f"{type(exc).__name__}: {exc}"
    finally:
        conn.close()
    return 200, str(saved.get("image_url") or "")


def _marked_jpeg(index: int) -> bytes:
    """One JPEG whose pixels stay distinct after re-encoding.

    Args:
        index: Sequence number painted into the corner.
    """
    img = Image.new("RGB", (64, 64), ((index * 37) % 256, (index * 91) % 256, (index * 17) % 256))
    img.putpixel((0, 0), (index % 256, 255, 0))
    img.putpixel((1, 0), (0, index % 256, 255))
    img.putpixel((2, 0), (255, 0, index % 256))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=95)
    return buf.getvalue()


def _parallel_upload_and_attach(
    payload: tuple[str, str, int, str, str, str, bytes],
) -> tuple[int, str]:
    """Upload a JPEG and attach it from a separate process.

    Attach goes through ``finish_board_image_ops``, the same lock that
    checks the file and prunes with the grace window.

    Args:
        payload: Database path, data dir, class id, run key, board key,
            owner, and JPEG bytes.

    Returns:
        Status and the image URL, or the error text.
    """
    images = board_images
    db_path, data_dir, class_id, run_key, board_key, owner, jpeg = payload
    conn = sqlite3.connect(db_path, timeout=30)
    conn.isolation_level = None
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=30000")

    class _BoardSchool:
        """School stand-in with its own sqlite connection."""

    school = _BoardSchool()
    school.conn = conn
    school.data_dir = Path(data_dir)
    school.db_path = Path(db_path)
    school._lock = threading.Lock()
    school.boards = SqliteBoardOps(conn, school._lock)
    try:
        saved = images.store_student_board_image(
            school, int(class_id), run_key, board_key, jpeg
        )
        url = str(saved.get("image_url") or "")
        op = _image_op(url)

        def _append() -> dict[str, Any]:
            """Store this worker's board_image_set."""
            return school.boards.append_ops(
                run_key,
                board_key,
                owner=str(owner),
                ops=[op],
                class_id=int(class_id),
            )

        try:
            images.finish_board_image_ops(
                school, int(class_id), run_key, board_key, [op], _append
            )
        except images.BoardImageMissing as exc:
            return 404, str(exc)
        return 200, url
    except ValueError as exc:
        return 400, str(exc)
    except Exception as exc:  # noqa: BLE001 - the test records the 500
        return 500, f"{type(exc).__name__}: {exc}"
    finally:
        conn.close()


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
    """Referenced images stay. Recent unattached uploads stay until the grace window."""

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

    def _jpeg_cap(self) -> int:
        """Unreferenced JPEGs one board may keep."""
        return int(MAX_UNREFERENCED_BOARD_IMAGES)

    def _age_image(self, url: str, seconds: float = 121) -> None:
        """Move one stored JPEG's mtime earlier than the grace window.

        Args:
            url: Board image URL returned by an upload.
            seconds: How far back to set the mtime.
        """
        name = url.rstrip("/").split("/")[-1]
        root = Path(self.school.data_dir) / "board-images" / str(self.class_id)
        matches = list(root.rglob(name))
        self.assertEqual(len(matches), 1, name)
        old = time.time() - seconds
        os.utime(matches[0], (old, old))

    def _board_image_urls(self, run_key: str, board_key: str) -> list[str]:
        """Stored board_image_set URLs that are still the current image.

        Args:
            run_key: Question run key.
            board_key: Board the ops were written to.
        """
        rows = self.school.boards.load_keys(run_key, [board_key])
        latest = ""
        ordered = sorted(rows or [], key=lambda row: int(row["board_seq"] or 0))
        for row in ordered:
            payload = json.loads(str(row["op"] or "{}"))
            kind = str(payload.get("type") or "")
            if kind == "board_image_remove":
                latest = ""
            elif kind == "board_image_set":
                latest = str(payload.get("url") or "")
        return [latest] if latest else []

    def test_replaced_upload_deletes_previous_file(self) -> None:
        """A board_image_set removes the JPEG it replaced after the grace window."""
        prompt_id = self._add("Replace", answer_with="board")
        phone = self._phone(0)
        first = self._upload(phone, prompt_id, (10, 20, 30))
        self._set_image(phone, prompt_id, first)
        second = self._upload(phone, prompt_id, (40, 50, 60))
        self._age_image(first)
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
        self._age_image(first)
        self.school.submit_question_board(self.session_id, prompt_id, sid, "")
        root = Path(self.school.data_dir) / "board-images" / str(self.class_id)
        self.assertEqual(len(list(root.rglob("*.jpg"))), 1)
        self.assertEqual(phone.get(first).status_code, 404)
        self.assertEqual(phone.get(second).status_code, 200)

    def test_parallel_team_uploads_keep_every_ok_file(self) -> None:
        """Simultaneous uploads to one team board keep every file that saved.

        Each upload runs in its own process, the way gunicorn workers share
        a board folder. A team board allows ten never-attached uploads, so
        the probe and these six all save. A later attach keeps every file
        that was never attached.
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
        self.assertTrue(all(status == 200 for status, _url in results), results)
        urls = [url for status, url in results if status == 200 and url.startswith("/")]
        self.assertEqual(len(urls), 6, results)
        self.assertEqual(len(urls), len(set(urls)))
        for url in urls:
            self.assertEqual(phone.get(url).status_code, 200, url)
        self.assertLessEqual(
            len(list((Path(self.school.data_dir) / "board-images" / str(self.class_id)).rglob("*.jpg"))),
            10,
        )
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
        self._set_image(phone, prompt_id, urls[0] if len(urls) == 1 else urls[1])
        kept = [probe, *urls]
        for url in kept:
            self.assertEqual(phone.get(url).status_code, 200, url)


    def test_thirty_uploads_without_an_image_op_stay_within_cap(self) -> None:
        """Thirty uploads and no image op leave at most the unreferenced cap."""
        prompt_id = self._add("Cap uploads", answer_with="board")
        phone = self._phone(0)
        statuses = []
        message = ""
        for index in range(30):
            rv = phone.post(
                f"/api/student/question-board/{prompt_id}/image",
                data={"image": (io.BytesIO(_marked_jpeg(index)), "pic.jpg")},
                content_type="multipart/form-data",
            )
            statuses.append(rv.status_code)
            if rv.status_code == 400 and not message:
                message = str((rv.get_json() or {}).get("error") or "")
        root = Path(self.school.data_dir) / "board-images" / str(self.class_id)
        files = list(root.rglob("*.jpg"))
        self.assertLessEqual(len(files), self._jpeg_cap(), statuses)
        self.assertIn(400, statuses)
        self.assertTrue(all(code in (200, 400) for code in statuses), statuses)
        self.assertEqual(message, "You just added a few pictures. Try again in a minute.")

    def test_end_class_without_quit_leaves_at_most_the_cap(self) -> None:
        """Close and End Class leave the capped uploads. Quit is not required."""
        prompt_id = self._add("End bound", answer_with="board")
        phone = self._phone(0)
        for index in range(30):
            phone.post(
                f"/api/student/question-board/{prompt_id}/image",
                data={"image": (io.BytesIO(_marked_jpeg(index + 40)), "pic.jpg")},
                content_type="multipart/form-data",
            )
        item = self._item_by_text("End bound")
        self.school.close_live_session_item(self.session_id, int(item["id"]))
        self.school.end_live_class_session(self.session_id)
        root = Path(self.school.data_dir) / "board-images" / str(self.class_id)
        files = list(root.rglob("*.jpg"))
        self.assertGreaterEqual(len(files), 1)
        self.assertLessEqual(len(files), self._jpeg_cap())

    def test_set_inside_grace_keeps_the_other_upload(self) -> None:
        """Setting the second image inside the grace window keeps the first file."""
        prompt_id = self._add("Grace keep", answer_with="board")
        phone = self._phone(0)
        first = self._upload(phone, prompt_id, (255, 0, 0))
        second = self._upload(phone, prompt_id, (0, 255, 0))
        self._set_image(phone, prompt_id, second)
        self.assertEqual(phone.get(first).status_code, 200)
        self.assertEqual(phone.get(second).status_code, 200)

    def test_teammate_attach_keeps_the_other_upload(self) -> None:
        """A uploads, B uploads, B attaches, A attaches, and A's file still resolves."""
        prompt_id = self._add("Teammate attach", answer_with="board", group=True)
        phone_a = self._phone(0)
        phone_b = self._phone(1)
        url_a = self._upload(phone_a, prompt_id, (255, 0, 0))
        url_b = self._upload(phone_b, prompt_id, (0, 0, 255))
        self._set_image(phone_b, prompt_id, url_b)
        self.assertEqual(phone_a.get(url_a).status_code, 200, url_a)
        self._set_image(phone_a, prompt_id, url_a)
        self.assertEqual(phone_a.get(url_a).status_code, 200, url_a)
        base, _gen = self.school._live_board_base_run_key(self.session_id)
        run_key = question_run_key(base, prompt_id)
        board_key = url_a.rstrip("/").split("/")[-2].replace("~", ":", 1)
        current = self._board_image_urls(run_key, board_key)
        self.assertEqual(current, [url_a])
        self.assertEqual(phone_a.get(url_a).status_code, 200)

    def test_attach_missing_file_is_not_200(self) -> None:
        """Attaching a deleted JPEG is a 404 and does not become the current image."""
        prompt_id = self._add("Missing attach", answer_with="board")
        phone = self._phone(0)
        url = self._upload(phone, prompt_id, (255, 255, 0))
        self._age_image(url, seconds=0)
        name = url.rstrip("/").split("/")[-1]
        root = Path(self.school.data_dir) / "board-images" / str(self.class_id)
        matches = list(root.rglob(name))
        self.assertEqual(len(matches), 1)
        matches[0].unlink()
        rv = phone.post(
            f"/api/student/question-board/{prompt_id}/ops",
            json={"ops": [_image_op(url)]},
        )
        self.assertIn(rv.status_code, (404, 409), rv.get_json())
        base, _gen = self.school._live_board_base_run_key(self.session_id)
        run_key = question_run_key(base, prompt_id)
        board_key = f"solo:{self.ids[0]}"
        self.assertEqual(self._board_image_urls(run_key, board_key), [])

    def test_parallel_upload_and_attach_final_image_resolves(self) -> None:
        """Six parallel attaches all succeed. Only the current image and the unattached probe stay."""
        prompt_id = self._add("Parallel attach", answer_with="board", group=True)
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
                str(self.ids[0]),
                _jpeg(color),
            )
            for color in colors
        ]
        context = multiprocessing.get_context("spawn")
        with ProcessPoolExecutor(max_workers=6, mp_context=context) as pool:
            results = list(pool.map(_parallel_upload_and_attach, payloads))
        self.assertTrue(all(status == 200 for status, _url in results), results)
        ok_urls = [url for status, url in results if status == 200 and str(url).startswith("/")]
        self.assertEqual(len(ok_urls), 6, results)
        current = self._board_image_urls(run_key, board_key)
        self.assertEqual(len(current), 1, results)
        self.assertIn(current[0], ok_urls)
        self.assertEqual(phone.get(current[0]).status_code, 200, (current, results))
        self.assertEqual(phone.get(probe).status_code, 200, probe)
        for url in ok_urls:
            if url == current[0]:
                continue
            self.assertEqual(phone.get(url).status_code, 404, (url, current))
        root = Path(self.school.data_dir) / "board-images" / str(self.class_id)
        self.assertGreater(len(list(root.rglob("*.jpg"))), 0)

    def _post_marked(self, phone: Any, prompt_id: int, index: int) -> Any:
        """Upload one distinct JPEG and return the response.

        Args:
            phone: Student test client.
            prompt_id: Open question.
            index: Pixel mark so the re-encoded file is unique.
        """
        return phone.post(
            f"/api/student/question-board/{prompt_id}/image",
            data={"image": (io.BytesIO(_marked_jpeg(index)), "pic.jpg")},
            content_type="multipart/form-data",
        )

    def test_reupload_of_replaced_picture_stays_pending(self) -> None:
        """A content-named re-upload is pending again until it is attached.

        A attaches X, then Y, which deletes X. A stores X again. B's upload
        runs retention and must leave that new X in place so A can attach it.
        """
        prompt_id = self._add("Reuse picture", answer_with="board", group=True)
        phone_a = self._phone(0)
        phone_b = self._phone(1)
        first = self._post_marked(phone_a, prompt_id, 7)
        self.assertEqual(first.status_code, 200, first.get_data(as_text=True)[:300])
        url_x = str((first.get_json() or {}).get("image_url") or "")
        self._set_image(phone_a, prompt_id, url_x)
        second = self._post_marked(phone_a, prompt_id, 8)
        self.assertEqual(second.status_code, 200, second.get_data(as_text=True)[:300])
        url_y = str((second.get_json() or {}).get("image_url") or "")
        self._set_image(phone_a, prompt_id, url_y)
        self.assertEqual(phone_a.get(url_x).status_code, 404)
        again = self._post_marked(phone_a, prompt_id, 7)
        self.assertEqual(again.status_code, 200, again.get_data(as_text=True)[:300])
        url_again = str((again.get_json() or {}).get("image_url") or "")
        self.assertEqual(url_again, url_x)
        self.assertEqual(phone_a.get(url_x).status_code, 200)
        other = self._post_marked(phone_b, prompt_id, 9)
        self.assertEqual(other.status_code, 200, other.get_data(as_text=True)[:300])
        self.assertEqual(phone_a.get(url_x).status_code, 200, "re-upload was pruned")
        self._set_image(phone_a, prompt_id, url_x)
        self.assertEqual(phone_a.get(url_x).status_code, 200)

    def test_eight_swaps_leave_only_the_current_image(self) -> None:
        """Eight upload-and-set swaps in 30s keep the current JPEG only."""
        prompt_id = self._add("Eight swaps", answer_with="board", group=True)
        phone = self._phone(0)
        started = time.monotonic()
        urls: list[str] = []
        for index in range(8):
            rv = self._post_marked(phone, prompt_id, index + 1)
            self.assertEqual(rv.status_code, 200, rv.get_data(as_text=True)[:300])
            url = str((rv.get_json() or {}).get("image_url") or "")
            self._set_image(phone, prompt_id, url)
            urls.append(url)
        self.assertLess(time.monotonic() - started, 30)
        root = Path(self.school.data_dir) / "board-images" / str(self.class_id)
        files = list(root.rglob("*.jpg"))
        self.assertEqual(len(files), 1, [path.name for path in files])
        self.assertEqual(phone.get(urls[-1]).status_code, 200)
        for url in urls[:-1]:
            self.assertEqual(phone.get(url).status_code, 404, url)

    def test_team_pending_cap_is_ten(self) -> None:
        """A team board keeps ten never-attached uploads and refuses the eleventh calmly."""
        prompt_id = self._add("Team cap", answer_with="board", group=True)
        phone = self._phone(0)
        statuses: list[int] = []
        message = ""
        for index in range(11):
            rv = self._post_marked(phone, prompt_id, index + 20)
            statuses.append(rv.status_code)
            if rv.status_code == 400:
                message = str((rv.get_json() or {}).get("error") or "")
        self.assertEqual(statuses, [200] * 10 + [400], statuses)
        self.assertEqual(
            message,
            "Your team just added a few pictures. Try again in a minute.",
        )
        root = Path(self.school.data_dir) / "board-images" / str(self.class_id)
        self.assertEqual(len(list(root.rglob("*.jpg"))), 10)

    def test_seven_swaps_and_parallel_attaches_are_not_refused(self) -> None:
        """Seven swaps, then six rounds of six attaches, never return 400."""
        prompt_id = self._add("Qa repro", answer_with="board", group=True)
        phone = self._phone(0)
        started = time.monotonic()
        for index in range(7):
            rv = self._post_marked(phone, prompt_id, index + 40)
            self.assertEqual(rv.status_code, 200, rv.get_data(as_text=True)[:300])
            url = str((rv.get_json() or {}).get("image_url") or "")
            self._set_image(phone, prompt_id, url)
        self.assertLess(time.monotonic() - started, 120)
        probe = self._post_marked(phone, prompt_id, 90)
        self.assertEqual(probe.status_code, 200, probe.get_data(as_text=True)[:300])
        board_key = str((probe.get_json() or {}).get("image_url") or "")
        board_key = board_key.rstrip("/").split("/")[-2].replace("~", ":", 1)
        base, _gen = self.school._live_board_base_run_key(self.session_id)
        run_key = question_run_key(base, prompt_id)
        context = multiprocessing.get_context("spawn")
        for round_index in range(6):
            payloads = [
                (
                    str(self.school.db_path),
                    str(self.school.data_dir),
                    int(self.class_id),
                    run_key,
                    board_key,
                    str(self.ids[0]),
                    _marked_jpeg(100 + round_index * 6 + offset),
                )
                for offset in range(6)
            ]
            with ProcessPoolExecutor(max_workers=6, mp_context=context) as pool:
                results = list(pool.map(_parallel_upload_and_attach, payloads))
            self.assertTrue(all(status == 200 for status, _url in results), results)
        current = self._board_image_urls(run_key, board_key)
        self.assertEqual(len(current), 1, current)
        self.assertEqual(phone.get(current[0]).status_code, 200, current)


def _lock_order_race(removal_first: bool) -> None:
    """Run one lock-order race in this process.

    A deadlock sticks the process-wide board lock. The caller runs this in
    a child process so a hang cannot block the rest of the suite.

    Args:
        removal_first: Start playlist removal before the upload.
    """
    case = LockOrderTests("test_upload_then_playlist_removal_finishes")
    QuestionBoardTests.setUp(case)
    try:
        case._race(removal_first)
    finally:
        if not getattr(case, "_stuck", False):
            QuestionBoardTests.tearDown(case)


class LockOrderTests(QuestionBoardTests):
    """Playlist removal must not take the board lock while holding the school lock."""

    def setUp(self) -> None:
        """The race builds its own database in a child process."""
        return

    def tearDown(self) -> None:
        """Nothing to close in the parent process."""
        return

    def _race(self, removal_first: bool) -> None:
        """Run one upload against playlist removal and require both to finish.

        The upload holds the board lock, then waits until removal is inside
        the file purge. Removal waits until the upload holds that lock.
        On the inverted order those two waits deadlock.

        Args:
            removal_first: Start playlist removal before the upload.
        """
        prompt_id = self._add("Lock order", answer_with="board", group=True)
        base, _gen = self.school._live_board_base_run_key(self.session_id)
        run_key = question_run_key(base, prompt_id)
        # A file has to exist or purge returns before it takes the board lock.
        store_student_board_image(
            self.school, int(self.class_id), run_key, "team:0", _marked_jpeg(4)
        )
        board_held = threading.Event()
        removal_in_purge = threading.Event()
        errors: list[BaseException] = []
        real_class = board_images._class_still_stored
        real_purge = board_images.purge_board_images_for_run

        def slow_class(school: Any, class_id: int) -> bool:
            """Signal that the board lock is held, then do the real check."""
            board_held.set()
            if not removal_in_purge.wait(5):
                errors.append(RuntimeError("removal did not reach the file purge"))
            return real_class(school, class_id)

        def slow_purge(school: Any, class_id: int, key: str) -> None:
            """Signal that purge has started, then delete after the upload is in the lock."""
            removal_in_purge.set()
            if not board_held.wait(5):
                errors.append(RuntimeError("upload did not take the board lock"))
            time.sleep(0.05)
            real_purge(school, class_id, key)

        def upload() -> None:
            """Store one JPEG, which takes the board lock and then the school lock."""
            try:
                store_student_board_image(
                    self.school,
                    int(self.class_id),
                    run_key,
                    "team:0",
                    _marked_jpeg(7),
                )
            except BaseException as exc:  # noqa: BLE001 - the race records it
                errors.append(exc)

        def removal() -> None:
            """Drop every playlist question, which purges that question's images."""
            try:
                self.school._expected_live_item_placement_keys = lambda _session_id: set()
                self.school._sync_playlist_change(int(self.class_id), "M1", "C2")
            except BaseException as exc:  # noqa: BLE001 - the race records it
                errors.append(exc)

        board_images._class_still_stored = slow_class
        board_images.purge_board_images_for_run = slow_purge
        first = threading.Thread(
            target=removal if removal_first else upload, daemon=True
        )
        second = threading.Thread(
            target=upload if removal_first else removal, daemon=True
        )
        try:
            first.start()
            time.sleep(0.05)
            second.start()
            first.join(6)
            second.join(6)
            self._stuck = first.is_alive() or second.is_alive()
            self.assertFalse(first.is_alive(), "first thread still running")
            self.assertFalse(second.is_alive(), "second thread still running")
            self.assertEqual(errors, [])
        finally:
            board_images._class_still_stored = real_class
            board_images.purge_board_images_for_run = real_purge

    def _run_race(self, removal_first: bool) -> None:
        """Fail if that order is still running after the child timeout.

        Args:
            removal_first: Start playlist removal before the upload.
        """
        context = multiprocessing.get_context("spawn")
        proc = context.Process(target=_lock_order_race, args=(removal_first,))
        proc.start()
        proc.join(20)
        if proc.is_alive():
            proc.kill()
            proc.join(5)
            self.fail("upload and playlist removal deadlocked")
        self.assertEqual(proc.exitcode, 0)

    def test_upload_then_playlist_removal_finishes(self) -> None:
        """An upload already in the board lock still finishes when a question is removed."""
        self._run_race(False)

    def test_playlist_removal_then_upload_finishes(self) -> None:
        """Question removal already in the school lock still finishes when an upload starts."""
        self._run_race(True)

    def test_board_lock_refuses_a_held_school_lock(self) -> None:
        """Taking the board lock while this thread holds the school lock raises."""
        QuestionBoardTests.setUp(self)
        try:
            self.school._lock.acquire()
            try:
                with self.assertRaises(RuntimeError):
                    with board_images.board_image_lock(self.school, int(self.class_id), "solo:1"):
                        pass
            finally:
                self.school._lock.release()
        finally:
            QuestionBoardTests.tearDown(self)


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
        locks = Path(self.school.data_dir) / "board-image-locks" / str(self.class_id)
        self.assertTrue(locks.is_dir())
        self.school.delete_staff_permanently(int(self.teacher["id"]), it_id)
        self.assertFalse(root.exists())
        self.assertFalse(locks.exists())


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

    def test_cap_banner_is_calm_and_toolbar_clears_the_image(self) -> None:
        """The waiting-picture line is not the red error banner, and the phone toolbar sits off the canvas."""
        ui = (LMS_DIR / "static" / "question_board_ui.js").read_text(encoding="utf-8")
        css = (LMS_DIR / "static" / "student-portal.css").read_text(encoding="utf-8")
        self.assertIn(
            "Your team just added a few pictures. Try again in a minute.",
            ui,
        )
        self.assertIn(
            "You just added a few pictures. Try again in a minute.",
            ui,
        )
        self.assertIn('tone === "notice"', ui)
        self.assertIn("normalizedFittedBoardImage", ui)
        self.assertIn("padding-left: 56px", css)
        self.assertIn("padding-bottom: 56px", css)

    def test_state_and_slide_forward_skip_board_image_locks(self) -> None:
        """Live state and slide forward do not take the upload, attach, or image lock path."""
        school = (LMS_DIR / "school_db.py").read_text(encoding="utf-8")
        routes = (LMS_DIR / "routes_live.py").read_text(encoding="utf-8")
        needles = (
            "board_image_lock",
            "finish_board_image_ops",
            "store_student_board_image",
            "retain_board_images",
            "board_student_images",
        )

        def body(source: str, name: str) -> str:
            """Return one method body, from its def through the next method."""
            start = source.index(f"def {name}(")
            nxt = source.index("\n    def ", start + 1)
            return source[start:nxt]

        for name in (
            "get_live_session_state",
            "_assemble_live_session_state",
            "set_google_slides_current",
            "publish_google_slide_page",
        ):
            chunk = body(school, name)
            for needle in needles:
                self.assertNotIn(needle, chunk, f"{name} mentions {needle}")
        for name in ("student_state", "api_live_session_state"):
            chunk = body(routes, name)
            for needle in needles:
                self.assertNotIn(needle, chunk, f"{name} mentions {needle}")

    def test_drawn_board_image_keeps_source_aspect(self) -> None:
        """Phone, desktop, and projector draws keep the source aspect."""
        script = LMS_DIR / "static" / "board_image_aspect.test.mjs"
        proc = subprocess.run(
            ["node", str(script)],
            cwd=str(LMS_DIR / "static"),
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)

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
        "test_thirty_uploads_without_an_image_op_stay_within_cap",
        "test_end_class_without_quit_leaves_at_most_the_cap",
        "test_set_inside_grace_keeps_the_other_upload",
        "test_teammate_attach_keeps_the_other_upload",
        "test_attach_missing_file_is_not_200",
        "test_parallel_upload_and_attach_final_image_resolves",
        "test_reupload_of_replaced_picture_stays_pending",
        "test_eight_swaps_leave_only_the_current_image",
        "test_team_pending_cap_is_ten",
        "test_seven_swaps_and_parallel_attaches_are_not_refused",
    },
    LockOrderTests: {
        "test_upload_then_playlist_removal_finishes",
        "test_playlist_removal_then_upload_finishes",
        "test_board_lock_refuses_a_held_school_lock",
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
