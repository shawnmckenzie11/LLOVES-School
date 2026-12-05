#!/usr/bin/env python3
"""MCK-627: the push path paints the same screen as /state, at 390px.

Two teammate phones in headless Chrome on a real local server:
take-turns rank (teammate push), multiple-choice close and reveal,
hide/show, and a ring-gap resync with a half-typed answer. Each phase
compares the pushed screen with a fresh load of the same student.
Synthetic roster labels only; nothing prints names, emails, or codes.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import unittest
from pathlib import Path
from typing import Any

import test_mck615_close_lock_dom as mck615
from test_mck615_close_lock_dom import REPO_ROOT, _chrome, _node_env, _playwright_ready

LMS_DIR = Path(__file__).resolve().parent
SCRIPT = LMS_DIR / "e2e" / "push_apply_mck627.mjs"


@unittest.skipUnless(_playwright_ready(), "node + Chrome + playwright-core are required")
class PushApplyDomTests(unittest.TestCase):
    """One browser run over four phases; the MCK-615 class fixture."""

    setUp = mck615.CloseLockDomTests.setUp
    tearDown = mck615.CloseLockDomTests.tearDown

    def _sign_in(self, name: str) -> tuple[dict[str, str], str]:
        student = self.app.test_client()
        joined = student.post("/auth/student-code", data={"code": self.session_code, "name": name})
        self.assertIn(joined.status_code, (302, 303))
        visit = re.search(r"[?&]v=([^&]+)", joined.headers.get("Location", "")).group(1)
        student.post("/student/mood", data={"visit_token": visit, "skip": "1"})
        page = student.get(f"/student/character?v={visit}").get_data(as_text=True)
        pick = re.search(r'name="character" value="([^"]+)"', page)
        if pick:
            student.post("/student/character", data={"visit_token": visit, "character": pick.group(1)})
        return {ck.key: ck.value for ck in student._cookies.values()}, f"/student/home?v={visit}"

    def _add_row(self, body: dict[str, Any]) -> int:
        payload = {"page_number": 3, "stage": "round", "save_to_bank": False, **body}
        rv = self.client.post(
            f"/api/staff/class/{self.class_id}/live-lessons/M1/C2/add-question", json=payload
        )
        self.assertLess(rv.status_code, 400, rv.get_json())
        item_id = str(rv.get_json()["placement"]["item"]["id"])
        self.school.ensure_live_session_items(self.session_id)
        return next(
            int(row["id"])
            for row in self.school.list_live_session_items(self.session_id)
            if str(row.get("item_id") or "") == item_id
        )

    def _report(self) -> dict[str, Any]:
        from werkzeug.serving import make_server
        import threading

        phones = {}
        for name in ("S1", "S2"):
            cookies, path = self._sign_in(name)
            phones[name] = {"cookies": cookies, "path": path}
        ids = [int(self.school.game.find_student_by_codename(self.class_id, n)["id"]) for n in ("S1", "S2", "S3", "S4")]
        self.school.setup_live_session_groups(
            self.session_id,
            n_teams=2,
            mode="manual",
            present_ids=ids,
            assignments=[{"student_id": sid, "team_index": index // 2} for index, sid in enumerate(ids)],
        )
        base_path = f"/api/live-sessions/{self.session_id}/items"
        rank = self._add_row(
            {"type": "rank", "text": "Push rank", "options": ["Two points", "A graph", "An equation", "A table"]}
        )
        self.client.patch(f"{base_path}/{rank}/settings", json={"group_rank_mode": "turns"})
        pub = self.client.post(f"{base_path}/{rank}/publish", json={"publish_mode": "group_submit"})
        self.assertEqual(pub.status_code, 200, pub.get_data(as_text=True)[:300])
        mc = self._mc_id = self._add_row({"type": "mc", "text": "Push mc", "options": ["Red", "Blue", "Green", "Gold"], "correct_index": 0})
        num = self._add_row({"type": "numeric", "text": "Push numeric", "correct_answer": "4"})
        self.app.config["TESTING"] = False
        self.server = make_server("127.0.0.1", 0, self.app, threaded=True)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        teacher = "; ".join(f"{ck.key}={ck.value}" for ck in self.client._cookies.values())
        cfg = {
            "base": f"http://127.0.0.1:{self.server.server_port}",
            "chrome": _chrome(),
            "phones": phones,
            "teacherCookie": teacher,
            "rankClosePath": f"{base_path}/{rank}/close",
            "mcPublishPath": f"{base_path}/{mc}/publish",
            "mcClosePath": f"{base_path}/{mc}/close",
            "mcSettingsPath": f"{base_path}/{mc}/settings",
            "mcId": mc,
            "numPublishPath": f"{base_path}/{num}/publish",
            "teacherStatePath": f"/api/live-sessions/{self.session_id}/teacher-state",
            "ringBurst": 210,
            "shotDir": os.environ.get("LLOVES_SHOT_DIR", ""),
        }
        cfg_path = Path(self.tmp.name) / "e2e.json"
        cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
        proc = subprocess.Popen(
            ["node", str(SCRIPT), str(cfg_path)],
            cwd=str(REPO_ROOT),
            env=_node_env(),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        lines: list[str] = []
        assert proc.stdout is not None and proc.stdin is not None
        for line in proc.stdout:
            if line.strip() == "BURST":
                # Staff-only postcards push the ring past the dropped phone.
                from live_news_wire import RING_PER_SESSION, log_for

                log = log_for(self.school.data_dir)
                for _ in range(RING_PER_SESSION + 10):
                    log.append(self.session_id, [{"type": "flag_work", "student_id": 1, "kind": "work"}])
                proc.stdin.write("go\n")
                proc.stdin.flush()
            elif line.startswith("{"):
                lines.append(line)
        proc.wait(timeout=240)
        self.assertTrue(lines, (proc.stderr.read() if proc.stderr else "")[-2000:])
        out = json.loads(lines[-1])
        if os.environ.get("LLOVES_E2E_REPORT"):
            Path(os.environ["LLOVES_E2E_REPORT"]).write_text(json.dumps(out, indent=1), encoding="utf-8")
        return out

    def test_push_path_matches_state_path_at_390(self) -> None:
        out = self._report()
        mc_id = self._mc_id
        self.assertEqual(out["errors"], [], out["errors"])
        self.assertGreater(out.get("turnButtonsLive", 0), 0, "turn buttons greyed on load")
        turns = out["phases"]["turns"]
        # A teammate's tap paints the other phone with no /state call.
        self.assertEqual(turns["stateCalls"]["watcher"], 0, turns["stateCalls"])
        self.assertEqual(turns["stateCalls"]["mover"], 0, turns["stateCalls"])
        self.assertLess(turns["ms"], 1500)
        self.assertEqual(turns["pushed"]["watcher"], turns["fresh"]["watcher"])
        self.assertEqual(turns["pushed"]["mover"], turns["fresh"]["mover"])

        mc = out["phases"]["mc"]
        self.assertEqual((mc["closeStatus"], mc["revealStatus"]), (200, 200))
        # Close locks both phones from the push alone (MCK-615 stays).
        self.assertEqual(mc["afterClose"], {"a": 0, "b": 0}, mc)
        # test_reveal_own_score_matches_state: the phone that answered takes
        # its result from one /state; the one that did not paints the push.
        # (A phone's own slow poll may land in the window: at most one.)
        self.assertLessEqual(mc["stateCalls"]["b"], 1, mc["stateCalls"])
        self.assertGreaterEqual(mc["stateCalls"]["a"], 1, mc["stateCalls"])
        # The answered phone's screen is the server's own result.
        self.assertEqual(mc["pushed"]["a"], mc["rebuilt"]["a"])
        # The other phone is locked and closed from the push; the class
        # tallies arrive with its next poll (close/reveal carry no class
        # part, so that poll rebuilds).
        mine = [c for c in mc["pushed"]["b"] if c["id"] == str(mc_id)]
        self.assertTrue(mine and mine[0]["status"] == "closed" and mine[0]["locked"] == "1", mine)
        # Never a frame with the class answer and no own result: every
        # sample is the closed screen or the final one.
        final = [c["text"] for c in mc["rebuilt"]["a"]]
        for sample in mc["samples"]:
            self.assertIn(sample, (mc["samples"][0], final))

        minimize = out["phases"]["minimize"]
        self.assertEqual(minimize["status"], 200)
        self.assertIsNotNone(minimize["ms"])
        self.assertLessEqual(max(minimize["stateCalls"].values()), 1, minimize["chain"])
        self.assertEqual(minimize["pushed"], minimize["rebuilt"])

        # Show/hide: the pushed screen matches a rebuild. (Calls are
        # reported, not asserted: a phone's own slow poll or a stream
        # reconnect can land in the window. test_fanout_guard pins the
        # zero-/state rule for a chained show/hide.)
        for step in ("hide", "show"):
            phase = out["phases"]["hide"][step]
            self.assertEqual(phase["pushed"], phase["rebuilt"], step)

        resync = out["phases"]["resync"]
        self.assertEqual(resync["typed"], {"value": "42", "focused": True})
        self.assertGreater(resync["aborted"], 0)
        self.assertTrue(resync["shown"], resync)
        self.assertTrue(resync["gone"], resync)
        self.assertEqual(resync["mid"], {"value": "42", "focused": True})
        self.assertEqual(resync["after"]["value"], "42")
        self.assertTrue(resync["after"]["focused"])
        fallback = (resync["after"]["counts"] or {}).get("hello", {}).get("fallback", {})
        self.assertEqual(fallback.get("refetch:ring_gap_resync"), 1, resync["after"]["counts"])


if __name__ == "__main__":
    unittest.main()
