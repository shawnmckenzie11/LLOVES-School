#!/usr/bin/env python3
"""MCK-199: teacher Student view (client-side mask for screen sharing)."""

from __future__ import annotations

import subprocess
import unittest
from pathlib import Path

LMS_DIR = Path(__file__).resolve().parent


class StudentViewTests(unittest.TestCase):
    """Markup, wiring and the node harness."""

    def test_node_harness(self) -> None:
        """Masking, stable numbering and persistence."""
        node = LMS_DIR / "static" / "student_view.test.mjs"
        result = subprocess.run(
            ["node", str(node)], cwd=str(node.parent),
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
        self.assertIn("ok", result.stdout)

    def test_toggle_next_to_eyes_up(self) -> None:
        html = (LMS_DIR / "templates" / "staff" / "course.html").read_text(encoding="utf-8")
        eyes = html.index('id="live-eyes-up"')
        sv = html.index('id="live-student-view"')
        self.assertLess(eyes, sv)
        self.assertLess(sv - eyes, 900)
        self.assertIn('title="Hide names and points so you can share your screen"', html)
        self.assertIn("Student view</button>", html)
        self.assertIn('class="student-view-icon"', html)

    def test_hide_names_checkbox_removed(self) -> None:
        html = (LMS_DIR / "templates" / "staff" / "course.html").read_text(encoding="utf-8")
        self.assertNotIn('id="live-hide-names"', html)
        self.assertNotIn("<span>Hide names</span>", html)
        js = (LMS_DIR / "static" / "staff_ap.js").read_text(encoding="utf-8")
        self.assertIn("let hideResponseNames = false;", js)
        self.assertIn(
            'import { mountStudentView, studentViewOn } from "/static/student_view.js";',
            js,
        )
        self.assertIn("roster: () => lastClassListFull", js)

    def test_client_side_only(self) -> None:
        """No request and no student-facing code."""
        js = (LMS_DIR / "static" / "student_view.js").read_text(encoding="utf-8")
        for token in ("fetch(", "XMLHttpRequest", "api(", "WebSocket"):
            self.assertNotIn(token, js)
        portal = (LMS_DIR / "static" / "student-portal.js").read_text(encoding="utf-8")
        self.assertNotIn("student_view.js", portal)
        self.assertIn('STUDENT_VIEW_KEY = "lloves-student-view"', js)

    def test_exit_link_contrast_and_size(self) -> None:
        """Gate MED: Exit is forced white over the page link colour, 24px tall."""
        css = (LMS_DIR / "static" / "staff-shell.css").read_text(encoding="utf-8")
        rule = css[css.index("body.staff-shell .student-view-banner a#student-view-exit,"):]
        rule = rule[: rule.index("}")]
        self.assertIn("color: #fff !important", rule)
        self.assertIn("min-height: 24px", rule)

    def test_class_list_plus_chips_fade_while_on(self) -> None:
        """MCK-199 follow-up: Class List +1 chips fade and stay clickable."""
        css = (LMS_DIR / "static" / "staff-shell.css").read_text(encoding="utf-8")
        rule = css[css.index("body.staff-shell.is-student-view #class-list-pane .ap-att-plus,"):]
        rule = rule[: rule.index("}")]
        self.assertIn(".ap-att-plus.is-student-view-muted", rule)
        self.assertIn("opacity: 0.35", rule)
        self.assertNotIn("pointer-events", rule)
        js = (LMS_DIR / "static" / "student_view.js").read_text(encoding="utf-8")
        self.assertIn("export function mutePlusChips", js)
        self.assertIn("mutePlusChips(root, true)", js)
        self.assertIn("mutePlusChips(null, false)", js)

    def test_points_and_name_selectors(self) -> None:
        """Gate HIGH/LOW: COURSE/GAME are masked; names only in name elements."""
        js = (LMS_DIR / "static" / "student_view.js").read_text(encoding="utf-8")
        for sel in ('".ap-att-course"', '".ap-att-part"', '".ap-att-score"', '".live-response-points"'):
            self.assertIn(sel, js)
        self.assertIn("export const NAME_SELECTOR", js)
        self.assertNotIn("createTreeWalker(root", js)


if __name__ == "__main__":
    unittest.main()
