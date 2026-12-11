#!/usr/bin/env python3
"""MCK-550: Add New picks a type first and drops Live defaults, Show results, Points.

The controls come off the form only. Nothing that scores a question reads
them for a new question, and stored bank values keep working, so there is
no migration.
"""

from __future__ import annotations

import json
import subprocess
import sys
import unittest
from pathlib import Path

LMS_DIR = Path(__file__).resolve().parent
REPO_ROOT = LMS_DIR.parent
sys.path.insert(0, str(LMS_DIR))
sys.path.insert(0, str(REPO_ROOT))

from live_defaults import parse_live_defaults  # noqa: E402
from participation_weight import board_poll_worth, item_participation_weight  # noqa: E402
from rank_challenge import BASE_PER_SPOT, score_default, team_points  # noqa: E402

PARTIAL = (LMS_DIR / "templates" / "partials" / "question_editor.html").read_text(encoding="utf-8")
EDITOR_JS = (LMS_DIR / "static" / "question_editor.js").read_text(encoding="utf-8")


class AddNewFormTests(unittest.TestCase):
    """The shared dialog and its type menu."""

    def test_menu_lists_the_five_types_in_order(self) -> None:
        """"Choose a type" offers MC, Numeric, Poll, Show Your Work, Ranking."""
        menu = PARTIAL[PARTIAL.index('id="live-add-type-menu"') :]
        menu = menu[: menu.index("</div>")]
        self.assertIn("Choose a type", menu)
        labels = [f"<b>{name}</b>" for name in ("MC", "Numeric", "Poll", "Show Your Work", "Ranking")]
        positions = [menu.index(label) for label in labels]
        self.assertEqual(positions, sorted(positions))

    def test_header_has_a_type_pill_and_no_type_chips(self) -> None:
        """The pill replaces the chip row, and the type lives in one hidden field."""
        self.assertIn('id="live-add-q-type-pill"', PARTIAL)
        self.assertIn('id="live-add-q-type" value="mc"', PARTIAL)
        self.assertNotIn("live-add-type-chip", PARTIAL)

    def test_live_defaults_show_results_and_points_are_gone(self) -> None:
        """No form control writes the three live defaults any more."""
        for gone in (
            "Live defaults",
            "Show results",
            'id="live-add-q-points"',
            'name="live-add-q-response"',
            'id="live-add-q-show-results"',
        ):
            self.assertNotIn(gone, PARTIAL)
        self.assertNotIn("defaultsDirty", EDITOR_JS)
        self.assertNotIn("live_response_mode", EDITOR_JS)

    def test_save_to_bank_is_the_last_block_of_the_form(self) -> None:
        """Save to bank, with Kind and scope, sits below the type fields."""
        save = PARTIAL.index('id="live-add-q-save-bank"')
        for earlier in ('id="live-add-q-text"', 'id="live-add-q-mc-fields"', 'id="live-add-q-equation"', 'id="live-add-q-image"'):
            self.assertLess(PARTIAL.index(earlier), save)
        self.assertLess(save, PARTIAL.index('id="live-add-q-bank-kind"'))
        self.assertLess(save, PARTIAL.index('id="live-add-q-bank-scope-select"'))
        self.assertLess(PARTIAL.index('id="live-add-q-bank-scope-select"'), PARTIAL.index('id="live-add-q-submit"'))

    def test_wonder_copy_is_used_as_written(self) -> None:
        """Discard confirm and the validation messages match the approved copy."""
        for copy in (
            "Discard this question?",
            ">Discard</button>",
            ">Keep editing</button>",
            "Students answer by typing.",
        ):
            self.assertIn(copy, PARTIAL)
        for copy in (
            "Add the question text.",
            "Fill in all four choices.",
            "Pick the correct answer.",
            "Enter a number.",
            "Margin must be 0 or more.",
            "Fill in at least 3 options.",
            "Finish the answer order.",
        ):
            self.assertIn(f'"{copy}"', EDITOR_JS)

    def test_new_question_is_written_with_one_point_and_results_shown(self) -> None:
        """Add mode posts 1 point and results shown. Edit mode posts neither."""
        self.assertIn("const NEW_QUESTION_POINTS = 1;", EDITOR_JS)
        start = EDITOR_JS.index('  if (mode === "add") {\n    body.live_points')
        block = EDITOR_JS[start : EDITOR_JS.index("}", EDITOR_JS.index("body.live_show_results", start))]
        # MCK-618: a Formative add posts its 1-5 control instead of the fixed 1.
        self.assertIn(
            "body.live_points = pickerIsFormative(picker) ? formativePoints : NEW_QUESTION_POINTS;",
            block,
        )
        self.assertIn('body.live_show_results = !(kind === "poll" && pickerIsShowYourWork(picker));', block)
        # The second write is a Formative edit that changed its points (MCK-618).
        self.assertEqual(EDITOR_JS.count("body.live_points"), 2)

    def test_the_server_accepts_that_body(self) -> None:
        """1 point and results shown parse as written. An edit that omits them stores nothing."""
        self.assertEqual(
            parse_live_defaults({"live_points": 1, "live_show_results": True}),
            {"live_points": 1.0, "live_show_results": True},
        )
        self.assertEqual(parse_live_defaults({"type": "mc", "text": "Edit with no defaults"}), {})


class RemovingPointsKeepsScoringTests(unittest.TestCase):
    """Removing the Points field changes no score."""

    def test_team_challenge_points_are_fixed_in_rank_challenge(self) -> None:
        """Team challenge pays 2 per right spot and never reads live_points."""
        self.assertEqual(BASE_PER_SPOT, 2)
        self.assertEqual([team_points(n) for n in (0, 1, 3)], [0, 2, 6])
        self.assertEqual(score_default(4), 8)
        source = (LMS_DIR / "rank_challenge.py").read_text(encoding="utf-8")
        self.assertNotIn("live_points", source)

    def test_counted_questions_weigh_one_whatever_live_points_says(self) -> None:
        """MC, Numeric, Ranking and text Poll are weight 1 with or without live_points.

        MCK-635 changed this on purpose: only the ``points_set_at_publish``
        marker the teacher's Publish pick stamps moves the weight. A bare
        ``live_points`` (or ``points``) still does not.
        """
        for kind in ("mc", "numeric", "rank", "poll"):
            for item in ({}, {"live_points": 1}, {"live_points": 7}, {"points": 4}):
                self.assertEqual(item_participation_weight(kind, item_json=item), 1, (kind, item))
            stamped = {"live_points": 3, "points_set_at_publish": 3}
            self.assertEqual(item_participation_weight(kind, item_json=stamped), 3, kind)

    def test_board_poll_worth_falls_back_to_one(self) -> None:
        """A Show Your Work poll without live_points is 1. A stored value still wins."""
        board = {"type": "poll", "answer_with": "board"}
        self.assertEqual(board_poll_worth("poll", board), 1)
        self.assertEqual(board_poll_worth("poll", {**board, "live_points": 1}), 1)
        self.assertEqual(board_poll_worth("poll", {**board, "live_points": 4}), 4)
        self.assertEqual(item_participation_weight("poll", item_json=board), 1)

    def test_group_boards_stay_zero(self) -> None:
        """A group Show Your Work board is not weighted by points."""
        board = {"type": "poll", "answer_with": "board", "live_points": 3}
        self.assertEqual(
            item_participation_weight("poll", publish_mode="group_submit", item_json=board), 0
        )


class FailedSaveCopyTests(unittest.TestCase):
    """A failed save shows Wonder's copy only for an exact allowed server string."""

    ERRORS_JS = LMS_DIR / "static" / "question_editor_errors.js"
    EDITOR_JS = LMS_DIR / "static" / "question_editor.js"

    def _eval(self, expr: str) -> str:
        """Run one mapper call in Node and return stdout."""
        script = f"""
import {{ messageForFailedSave, messageForFailedRemove, SAVE_ERROR_COPY, SAVE_FALLBACK, REMOVE_FALLBACK }} from {self.ERRORS_JS.resolve().as_uri()!r};
const out = {expr};
process.stdout.write(typeof out === "string" ? out : JSON.stringify(out));
"""
        result = subprocess.run(
            ["node", "--input-type=module", "-e", script],
            check=True,
            capture_output=True,
            text=True,
        )
        return result.stdout

    def test_editor_uses_the_mapper(self) -> None:
        """The save catch maps the error; the remove catch never shows the server string."""
        editor = self.EDITOR_JS.read_text(encoding="utf-8")
        self.assertIn('from "/static/question_editor_errors.js"', editor)
        self.assertIn("err.textContent = messageForFailedSave(error);", editor)
        self.assertIn("err.textContent = messageForFailedRemove(error);", editor)
        self.assertNotIn(
            "err.textContent = (error instanceof Error && error.message) || MSG.save;",
            editor,
        )
        start = editor.index('$("live-add-q-remove")')
        remove = editor[start : editor.index("document.addEventListener", start)]
        self.assertNotIn("error.message", remove)
        self.assertNotIn("String(error)", remove)

    def test_each_allowed_string_maps_to_wonder_copy(self) -> None:
        """Every approved server string maps to the exact Wonder line."""
        expected = {
            "question text required": "Add the question text.",
            "stem_text required": "Add the question text.",
            "multiple choice needs four options": "Fill in all four choices.",
            "at least two options required": "Fill in all four choices.",
            "mark the correct option": "Pick the correct answer.",
            "correct answer required": "Add the correct answer.",
            "correct_answer required": "Add the correct answer.",
            "correct answer must be a number": "Enter a number.",
            "tolerance must be a number": "Enter a number.",
            "tolerance cannot be negative": "Margin must be 0 or more.",
            "rank needs 3 to 6 options": "Use 3 to 6 options.",
            "options must be unique": "Each option needs to be different.",
            "answer order must list every option once": "Finish the answer order.",
            "image required": "Add an image.",
            "image is too large (4 MB max)": "That image is too big. Use one under 4 MB.",
            "image must be png, jpg, gif, or webp": "Use a PNG, JPG, GIF or WebP image.",
        }
        raw = self._eval("SAVE_ERROR_COPY")
        self.assertEqual(json.loads(raw), expected)
        for server, copy in expected.items():
            self.assertEqual(self._eval(f"messageForFailedSave({server!r})"), copy)
            self.assertEqual(
                self._eval(f"messageForFailedSave(new Error({server!r}))"), copy
            )

    def test_html_and_http_500_fall_back(self) -> None:
        """HTML bodies, HTTP 500, network errors, auth and near-misses use the save fallback."""
        fallback = "Couldn't save. Try again."
        self.assertEqual(self._eval("SAVE_FALLBACK"), fallback)
        for raw in (
            "HTTP 500",
            "HTTP 413",
            "<!doctype html>\n<html lang=en>\n<title>500 Internal Server Error</title>\n<h1>Internal Server Error</h1>\n<p>The server encountered an internal error and was unable to complete your request. Either the server is overloaded or there is an error in the application.</p>",
            "Failed to fetch",
            "NetworkError when attempting to fetch resource.",
            "Load failed",
            "Forbidden",
            "Authentication required.",
            "Ask Admin to grant access.",
            "No course library yet.",
            "No module pack",
            "Could not import module content: disk full",
            "Question not found",
            "Bank not found",
            "Question is not in a bank.",
            "Save to bank is not available.",
            "Add question is not available.",
            "Class is not loaded.",
            "tolerance_kind must be absolute or percent",
            "question text required.",
            "Question text required",
            " question text required",
            "live_points must be a number",
            "",
        ):
            self.assertEqual(self._eval(f"messageForFailedSave({raw!r})"), fallback, raw)
            self.assertEqual(
                self._eval(f"messageForFailedSave(new Error({raw!r}))"), fallback, raw
            )
        self.assertEqual(self._eval("messageForFailedSave(undefined)"), fallback)
        self.assertEqual(self._eval("messageForFailedSave(500)"), fallback)

    def test_remove_always_falls_back(self) -> None:
        """A failed remove never shows the server string."""
        fallback = "Couldn't remove. Try again."
        self.assertEqual(self._eval("REMOVE_FALLBACK"), fallback)
        for raw in (
            "Question not found",
            "Forbidden",
            "HTTP 500",
            "<!doctype html><title>500 Internal Server Error</title>",
            "Failed to fetch",
            "question text required",
        ):
            self.assertEqual(self._eval(f"messageForFailedRemove({raw!r})"), fallback, raw)
            self.assertEqual(
                self._eval(f"messageForFailedRemove(new Error({raw!r}))"), fallback, raw
            )
        self.assertEqual(self._eval("messageForFailedRemove(undefined)"), fallback)


if __name__ == "__main__":
    unittest.main()


