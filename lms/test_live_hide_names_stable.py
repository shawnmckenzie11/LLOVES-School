#!/usr/bin/env python3
"""MCK-111 / MCK-610: Hide names JSON still blanks names; the dialog is gone.

The GET .../responses?hide_names=1 API and POST award routes stay
registered. Client paint helpers for the Responses dialog were removed.
"""

from __future__ import annotations

import unittest

import test_live_shell as shell
from test_live_hide_names import COURSE_HTML, STAFF_JS


class StableLabelTests(unittest.TestCase):
    """The Responses dialog and its label-book helpers are no longer in the shell."""

    def test_dialog_helpers_are_gone(self) -> None:
        html = COURSE_HTML.read_text(encoding="utf-8")
        self.assertNotIn('id="live-responses-dialog"', html)
        js = STAFF_JS.read_text(encoding="utf-8")
        for name in (
            "paintQuestionResponses",
            "openQuestionResponses",
            "hiddenLabelHash",
            "assignHiddenLabels",
            "syncHiddenNamesBackdrop",
        ):
            self.assertNotIn(f"function {name}(", js)
        sv = (STAFF_JS.parent / "student_view.js").read_text(encoding="utf-8")
        self.assertIn('addEventListener?.("storage"', sv)


class HideNamesJsonTests(shell.LiveShellTests):
    """Reuse the live-shell fixture. Only the tests below run here."""

    def _prompt_with_aspen(self) -> tuple[int, int, int]:
        """A live mc prompt Aspen answered. Returns ``(sid, prompt_id, aspen)``."""
        sid, aspen = self._open_live_with_aspen_answers()
        prompt = self.school.set_live_session_prompt(
            sid,
            slide_index=902,
            kind="mc",
            payload={"question": "Pick one", "choices": ["A", "B"], "correct_answer": "A"},
            activate=False,
        )
        self.school.submit_live_prompt_response(int(prompt["id"]), aspen, {"choice": "A"})
        return sid, int(prompt["id"]), aspen

    def _open_game(self, student_id: int) -> None:
        """Open a live game with this student present (Award needs one)."""
        game = self.school.game
        with game._lock:
            roster = [
                int(row["id"])
                for row in game.conn.execute(
                    "SELECT id FROM students WHERE class_id = ? ORDER BY id",
                    (self.class_id,),
                )
            ]
        other = next(x for x in roster if x != int(student_id))
        game.begin_game(self.class_id)
        game.save_attendance(self.class_id, [student_id, other])
        teams = game.assign_teams(
            self.class_id,
            2,
            "manual",
            assignments=[
                {"student_id": student_id, "team_index": 0},
                {"student_id": other, "team_index": 1},
            ],
        )
        game.rename_teams(
            self.class_id,
            [{"id": team["id"], "name": team["name"]} for team in teams["teams"]],
        )

    def test_hidden_reply_has_no_names_and_carries_the_run(self) -> None:
        """``?hide_names=1`` blanks names; the plain reply is unchanged."""
        sid, prompt_id, aspen = self._prompt_with_aspen()
        url = f"/api/live-sessions/{sid}/questions/{prompt_id}/responses"
        plain = self.client.get(url).get_json()
        self.assertTrue(any(r.get("name") == "Aspen" for r in plain["responses"]), plain)
        hidden = self.client.get(url, query_string={"hide_names": "1"})
        self.assertEqual(hidden.status_code, 200)
        body = hidden.get_json()
        self.assertNotIn("Aspen", hidden.get_data(as_text=True))
        self.assertEqual(
            body["run_key"], self.school.get_live_session(sid)["run_key"]
        )
        ids = [r["student_id"] for r in body["responses"]]
        self.assertIn(aspen, ids)

    def test_hidden_award_reply_has_no_response_names(self) -> None:
        """Award with ``hide_names`` credits the id and leaves names out of rows."""
        sid, prompt_id, aspen = self._prompt_with_aspen()
        self._open_game(aspen)
        url = f"/api/live-sessions/{sid}/questions/{prompt_id}/responses"
        resp = self.client.post(
            url,
            json={
                "mode": "manual",
                "student_ids": [aspen],
                "amount": 1,
                "replace": True,
                "hide_names": True,
            },
        )
        self.assertEqual(resp.status_code, 200, resp.get_json())
        rows = resp.get_json().get("responses") or []
        mine = [r for r in rows if r.get("student_id") == aspen]
        self.assertTrue(mine, rows)
        self.assertEqual(mine[0]["name"], "")
        self.assertTrue(mine[0].get("awarded_points"))


def load_tests(
    loader: unittest.TestLoader, _tests: Any, _pattern: Any
) -> unittest.TestSuite:
    """Run the label tests and only this file's HTTP tests."""
    suite = unittest.TestSuite(loader.loadTestsFromTestCase(StableLabelTests))
    names = [
        name
        for name, value in vars(HideNamesJsonTests).items()
        if name.startswith("test_") and callable(value)
    ]
    suite.addTests(HideNamesJsonTests(name) for name in sorted(names))
    return suite


if __name__ == "__main__":
    unittest.main()
