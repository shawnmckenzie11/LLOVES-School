#!/usr/bin/env python3
"""MCK-615 item 3: a real close push makes every live card input inert.

Runs the shipped student-portal.js in headless Chrome at 390px. The teacher
close route emits the real ``results_view`` ``closed:1`` postcard. Synthetic
roster labels only; nothing prints names, emails, or join codes.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from typing import Any

LMS_DIR = Path(__file__).resolve().parent
REPO_ROOT = LMS_DIR.parent
sys.path.insert(0, str(LMS_DIR))
sys.path.insert(0, str(REPO_ROOT))

os.environ.pop("GOOGLE_CLIENT_ID", None)
os.environ.setdefault("ALLOW_DEV_VERIFICATION_CODE", "1")

from app import create_app  # noqa: E402

SCRIPT = LMS_DIR / "e2e" / "live_close_lock_mck615.mjs"


def _chrome() -> str:
    """Return a Chrome binary, or empty when this machine has none."""
    for path in (
        os.environ.get("LLOVES_E2E_CHROME", ""),
        "/usr/bin/google-chrome",
        "/usr/local/bin/google-chrome",
        "/usr/bin/chromium",
    ):
        if path and Path(path).is_file():
            return path
    return ""


def _node_env() -> dict[str, str]:
    """Environment for node, with the optional playwright-core path."""
    env = {**os.environ}
    node_path = os.environ.get("LLOVES_E2E_NODE_PATH", "").strip()
    if node_path:
        env["NODE_PATH"] = node_path
    return env


def _playwright_ready() -> bool:
    """True when node can import playwright-core and Chrome is installed."""
    if not (shutil.which("node") and _chrome()):
        return False
    probe = subprocess.run(
        [
            "node",
            "--input-type=module",
            "-e",
            (
                "import { createRequire } from 'node:module';"
                "createRequire(process.cwd() + '/lms/e2e/live_close_lock_mck615.mjs')"
                ".resolve('playwright-core');"
            ),
        ],
        cwd=str(REPO_ROOT),
        env=_node_env(),
        capture_output=True,
        check=False,
    )
    return probe.returncode == 0


@unittest.skipUnless(_playwright_ready(), "node + Chrome + playwright-core are required")
class CloseLockDomTests(unittest.TestCase):
    """The student page locks a live card the moment its close push lands."""

    def setUp(self) -> None:
        """One staff session, one synthetic student, and a live class."""
        logging.disable(logging.WARNING)
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.app = create_app(db_path=root / "lloves.sqlite", data_dir=root, testing=True)
        self.school = self.app.config["SCHOOL_DB"]
        self.client = self.app.test_client()
        self.school.activate_from_semester_json()
        self.teacher = self.school.register_staff("fixture-staff@example.com")
        offering = self.school.assign_course(
            teacher_user_id=int(self.teacher["id"]), ontario_code="MCR3U"
        )
        self.client.get("/auth/google?portal=staff")
        self.client.get("/auth/google/callback?email=fixture-staff@example.com&name=T")
        code = self.school.get_user_by_email("fixture-staff@example.com")["verification_code"]
        self.client.post("/verify-email", data={"code": code})
        created = self.client.post(
            "/api/staff/classes",
            json={
                "offering_id": int(offering["id"]),
                "days": "M/W/F",
                "time": "2:00pm",
                "codenames": ["S1", "S2", "S3", "S4"],
            },
        )
        self.class_id = int(created.get_json()["class"]["id"])
        live = self.school.start_live_class_session(
            self.class_id, int(self.teacher["id"]), is_test=True
        )
        self.session_id = int(live["id"])
        self.session_code = str(live["session_code"])
        self.client.post(
            f"/api/live-sessions/{self.session_id}/teacher-state",
            json={
                "live_module": "M1",
                "live_slot": "C2",
                "stage": "round",
                "page_id": "round_1",
            },
        )
        self.school.game.begin_game(self.class_id)
        self.school.ensure_live_session_items(self.session_id)
        student = self.school.game.find_student_by_codename(self.class_id, "S1")
        self.student_id = int(student["id"])

    def tearDown(self) -> None:
        """Stop the server and close the temp database."""
        server = getattr(self, "server", None)
        if server is not None:
            server.shutdown()
        logging.disable(logging.NOTSET)
        self.school.close()
        self.tmp.cleanup()

    def _publish(self, body: dict[str, Any], mode: str) -> dict[str, Any]:
        """Add one staff question and publish it.

        Args:
            body: Add-question JSON; page and stage are filled in here.
            mode: ``individual`` or ``group_submit``.

        Returns:
            The published lifecycle row.
        """
        payload = {"page_number": 3, "stage": "round", "save_to_bank": False, **body}
        rv = self.client.post(
            f"/api/staff/class/{self.class_id}/live-lessons/M1/C2/add-question",
            json=payload,
        )
        self.assertLess(rv.status_code, 400, rv.get_json())
        item_id = str(rv.get_json()["placement"]["item"]["id"])
        self.school.ensure_live_session_items(self.session_id)
        row = next(
            item
            for item in self.school.list_live_session_items(self.session_id)
            if str(item.get("item_id") or "") == item_id
        )
        pub = self.client.post(
            f"/api/live-sessions/{self.session_id}/items/{int(row['id'])}/publish",
            json={"publish_mode": mode},
        )
        self.assertEqual(pub.status_code, 200, pub.get_data(as_text=True))
        return pub.get_json()["item"]

    def _serve(self) -> tuple[str, dict[str, str], str]:
        """Serve the app and sign the student in.

        Returns:
            Base URL, student cookies, and the student home path.
        """
        from werkzeug.serving import make_server

        student = self.app.test_client()
        joined = student.post(
            "/auth/student-code", data={"code": self.session_code, "name": "S1"}
        )
        self.assertIn(joined.status_code, (302, 303))
        match = re.search(r"[?&]v=([^&]+)", joined.headers.get("Location", ""))
        self.assertIsNotNone(match)
        visit = match.group(1)
        student.post("/student/mood", data={"visit_token": visit, "skip": "1"})
        page = student.get(f"/student/character?v={visit}").get_data(as_text=True)
        pick = re.search(r'name="character" value="([^"]+)"', page)
        if pick:
            student.post(
                "/student/character",
                data={"visit_token": visit, "character": pick.group(1)},
            )
        # Testing mode ends each news stream after 0.2 s; a real phone holds it
        # open, so the close push must not wait on a reconnect.
        self.app.config["TESTING"] = False
        self.server = make_server("127.0.0.1", 0, self.app, threaded=True)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{self.server.server_port}"
        cookies = {ck.key: ck.value for ck in student._cookies.values()}
        return base, cookies, f"/student/home?v={visit}"

    def _run(self, case: dict[str, Any], **extra: Any) -> dict[str, Any]:
        """Sign the student in, publish one question, and close it in Chrome.

        Args:
            case: ``body`` (add-question JSON) and ``mode`` (publish mode).
            extra: Extra config keys for the script.

        Returns:
            The script's JSON report.
        """
        base, cookies, path = self._serve()
        if case["mode"] == "group_submit":
            ids = [self.student_id] + [
                int(self.school.game.find_student_by_codename(self.class_id, name)["id"])
                for name in ("S2", "S3", "S4")
            ]
            self.school.setup_live_session_groups(
                self.session_id,
                n_teams=2,
                mode="manual",
                present_ids=ids,
                assignments=[
                    {"student_id": sid, "team_index": index // 2}
                    for index, sid in enumerate(ids)
                ],
            )
        row = self._publish(case["body"], case["mode"])
        teacher = "; ".join(f"{ck.key}={ck.value}" for ck in self.client._cookies.values())
        cfg = {
            "base": base,
            "chrome": _chrome(),
            "cookies": cookies,
            "path": path,
            "teacherCookie": teacher,
            "closePath": f"/api/live-sessions/{self.session_id}/items/{int(row['id'])}/close",
            "shotDir": os.environ.get("LLOVES_SHOT_DIR", ""),
            **extra,
        }
        cfg_path = Path(self.tmp.name) / "e2e.json"
        cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
        proc = subprocess.run(
            ["node", str(SCRIPT), str(cfg_path)],
            cwd=str(REPO_ROOT),
            env=_node_env(),
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        lines = [line for line in proc.stdout.splitlines() if line.startswith("{")]
        self.assertTrue(lines, proc.stderr[-1500:])
        return json.loads(lines[-1])

    def _assert_inert(self, case: dict[str, Any], *, inputs: str) -> None:
        """Close one question and expect nothing on the card to answer a tap.

        Args:
            case: Question body and publish mode.
            inputs: Report key counting the controls this kind starts with.
        """
        out = self._run(case)
        self.assertEqual(out["errors"], [], out)
        self.assertEqual(out["closeStatus"], 200, out)
        self.assertGreater(out["before"][inputs], 0, out["before"])
        self.assertTrue(out["afterPush"], out)
        for phase in ("closedState", "tapped", "settled"):
            now = out[phase]
            self.assertTrue(now["card"], (phase, now))
            self.assertEqual(now["status"], "closed", (phase, now))
            self.assertEqual(now["liveRows"], 0, (phase, now))
            self.assertEqual(now["tabbableRows"], 0, (phase, now))
            self.assertEqual(now["liveChoices"], 0, (phase, now))
            self.assertEqual(now["liveFields"], 0, (phase, now))
            self.assertEqual(now["liveBoardTools"], 0, (phase, now))
            submit = now["submit"]
            self.assertTrue(submit is None or submit["disabled"], (phase, now))

    def test_rank_card_is_inert_after_close_push(self) -> None:
        """Rank rows stay dead and Submit stays off after every row is tapped."""
        self._assert_inert(
            {
                "mode": "individual",
                "body": {
                    "type": "rank",
                    "text": "Close lock rank",
                    "options": ["Two points", "A graph", "An equation", "A table"],
                },
            },
            inputs="liveRows",
        )

    def test_mc_card_is_inert_after_close_push(self) -> None:
        """Multiple-choice options stay dead after the close push."""
        self._assert_inert(
            {
                "mode": "individual",
                "body": {
                    "type": "mc",
                    "text": "Close lock mc",
                    "options": ["Red", "Blue", "Green", "Gold"],
                    "correct_index": 0,
                },
            },
            inputs="liveChoices",
        )

    def test_numeric_card_is_inert_after_close_push(self) -> None:
        """The numeric box and Submit stay dead after the close push."""
        self._assert_inert(
            {
                "mode": "individual",
                "body": {"type": "numeric", "text": "Close lock numeric", "correct_answer": "4"},
            },
            inputs="liveFields",
        )

    def test_group_pick_card_is_inert_after_close_push(self) -> None:
        """A team pick card stays dead after the close push."""
        self._assert_inert(
            {
                "mode": "group_submit",
                "body": {
                    "type": "mc",
                    "text": "Close lock team pick",
                    "options": ["Red", "Blue", "Green", "Gold"],
                    "correct_index": 0,
                },
            },
            inputs="liveChoices",
        )

    def test_show_your_work_board_is_inert_after_close_push(self) -> None:
        """Board tools and Submit stay dead after the close push."""
        self._assert_inert(
            {
                "mode": "individual",
                "body": {"type": "poll", "text": "Close lock board", "answer_with": "board"},
            },
            inputs="liveBoardTools",
        )


if __name__ == "__main__":
    unittest.main()
