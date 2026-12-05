"""MCK-544: the teacher weekly engagement report route and page.

Fixtures are the MCK-543 loader fixture (a real End Class twice, fixed week).
Every address here is an example address.
"""

from __future__ import annotations

import logging
import re
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

import engagement_report_data as ERD  # noqa: E402
import test_engagement_report_mck65 as base  # noqa: E402
from features import PLAN_BASIC, set_feature_override  # noqa: E402

KEY = "weekly_engagement_report"


class _Capture(logging.Handler):
    """Collect every record's rendered message."""

    def __init__(self) -> None:
        super().__init__(logging.DEBUG)
        self.lines: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(record.getMessage())


class WeeklyReportRouteTests(base.LoaderFixture, unittest.TestCase):
    """Owner, plan and roster behaviour of ``/staff/classes/<id>/weekly-report``."""

    def url(self, week: str | None = "2026-11-30", cid: int | None = None) -> str:
        """Report URL for the seeded class."""
        out = f"/staff/classes/{cid or self.cid}/weekly-report"
        return f"{out}?week={week}" if week else out

    def _login(self, email: str):
        """A new test client signed in as this staff email."""
        client = self.app.test_client()
        client.get("/auth/google?portal=staff")
        client.get(f"/auth/google/callback?email={email}&name=Other")
        code = self.school.get_user_by_email(email)["verification_code"]
        client.post("/verify-email", data={"code": code})
        return client

    def _set_plan(self, plan: str) -> None:
        """Put the teacher on ``plan`` with no per-teacher rows (the test login adds them)."""
        uid = int(self.teacher["id"])
        self._sql("UPDATE users SET plan = ? WHERE id = ?", (plan, uid))
        self._sql("DELETE FROM user_features WHERE user_id = ?", (uid,))

    def test_owner_sees_the_whole_default_roster(self) -> None:
        res = self.client.get(self.url())
        self.assertEqual(res.status_code, 200)
        html = res.get_data(as_text=True)
        for name in ("Aspen", "Birch", "Cedar"):
            self.assertIn(name, html)
        self.assertLess(html.index("Aspen"), html.index("Birch"))
        self.assertLess(html.index("Birch"), html.index("Cedar"))
        self.assertIn("Nov 30 – Dec 6, 2026", html)
        self.assertNotIn("Test Student", html)
        self.assertEqual(res.headers["Cache-Control"], "no-store")

    def test_page_is_one_server_render_with_no_client_fetch_or_storage(self) -> None:
        html = self.client.get(self.url()).get_data(as_text=True)
        for banned in ("fetch(", "XMLHttpRequest", "localStorage", "sessionStorage", "<script src"):
            self.assertNotIn(banned, html)
        self.assertNotIn("/api/", html)

    def test_page_leaks_no_codes_keys_or_emails(self) -> None:
        html = self.client.get(self.url()).get_data(as_text=True).lower()
        for banned in ("teacher@example.com", "run_key", "join_code", "catchup", "codename"):
            self.assertNotIn(banned, html)
        for key in (self.run_a, self.run_b):
            self.assertNotIn(key.lower(), html)

    def test_other_teacher_gets_404(self) -> None:
        self.school.register_staff("other@example.com")
        other = self._login("other@example.com")
        self.assertEqual(other.get(self.url()).status_code, 404)

    def test_it_user_who_is_not_the_owner_gets_404(self) -> None:
        self.school.register_staff("it-admin@example.com")
        self._sql("UPDATE users SET role = 'it' WHERE email = ?", ("it-admin@example.com",))
        admin = self._login("it-admin@example.com")
        self.assertEqual(admin.get(self.url()).status_code, 404)

    def test_unknown_class_gets_404(self) -> None:
        self.assertEqual(self.client.get(self.url(cid=987654)).status_code, 404)

    def test_signed_out_is_not_served(self) -> None:
        anon = self.app.test_client()
        res = anon.get(self.url())
        self.assertIn(res.status_code, (302, 401, 403))
        self.assertNotIn("Aspen", res.get_data(as_text=True))

    def test_basic_plan_gets_404_on_the_server(self) -> None:
        self._set_plan(PLAN_BASIC)
        self.assertEqual(self.client.get(self.url()).status_code, 404)

    def test_override_off_gets_404_and_override_on_gets_the_page(self) -> None:
        set_feature_override(self.school, int(self.teacher["id"]), KEY, False)
        self.assertEqual(self.client.get(self.url()).status_code, 404)
        self._set_plan(PLAN_BASIC)
        set_feature_override(self.school, int(self.teacher["id"]), KEY, True)
        self.assertEqual(self.client.get(self.url()).status_code, 200)

    def test_route_never_turns_the_plan_gate_off(self) -> None:
        with patch.object(
            ERD, "weekly_report_for_class", wraps=ERD.weekly_report_for_class
        ) as spy:
            self.client.get(self.url())
        self.assertTrue(spy.called)
        self.assertTrue(spy.call_args.kwargs.get("enforce_plan", True))

    def test_bad_week_is_400(self) -> None:
        for bad in ("junk", "2026-13-45", "9999-12-31", "2026-1-5", "1999-01-04", "%27"):
            self.assertEqual(self.client.get(self.url(bad)).status_code, 400, bad)

    def test_any_day_in_the_week_shows_the_toronto_monday_week(self) -> None:
        html = self.client.get(self.url("2026-12-06")).get_data(as_text=True)
        self.assertIn("Nov 30 – Dec 6, 2026", html)
        html = self.client.get(self.url("2026-12-07")).get_data(as_text=True)
        self.assertIn("Dec 7–13, 2026", html)

    def test_week_links_step_by_seven_days_and_no_next_after_this_week(self) -> None:
        past = self.client.get(self.url("2026-11-23")).get_data(as_text=True)
        self.assertIn("week=2026-11-16", past)
        self.assertIn("week=2026-11-30", past)
        now = self.client.get(self.url(None)).get_data(as_text=True)
        self.assertIn("(this week)", now)
        self.assertNotIn("Next week", now)

    def test_caveat_text_shows_only_when_the_loader_says_so(self) -> None:
        import engagement_report as ER

        with patch.object(ERD, "_week_has_attendance_caveat", return_value=True):
            on = self.client.get(self.url()).get_data(as_text=True)
        self.assertIn(ER.ATTENDANCE_CAVEAT_TEXT, on)
        self.assertIn("may be too high", on)
        with patch.object(ERD, "_week_has_attendance_caveat", return_value=False):
            off = self.client.get(self.url()).get_data(as_text=True)
        self.assertNotIn(ER.ATTENDANCE_CAVEAT_TEXT, off)

    def test_module_totals_are_labelled_as_not_this_week(self) -> None:
        html = self.client.get(self.url()).get_data(as_text=True)
        self.assertIn("all-time totals for each module", html)

    def test_nothing_from_the_report_is_logged(self) -> None:
        handler = _Capture()
        root = logging.getLogger()
        old_level = root.level
        root.addHandler(handler)
        root.setLevel(logging.DEBUG)
        try:
            self.assertEqual(self.client.get(self.url()).status_code, 200)
            self.assertEqual(self.client.get(self.url(cid=987654)).status_code, 404)
        finally:
            root.removeHandler(handler)
            root.setLevel(old_level)
        blob = "\n".join(handler.lines)
        for name in ("Aspen", "Birch", "Cedar"):
            self.assertNotIn(name, blob)
        for sid in (self.aspen, self.birch, self.cedar):
            self.assertIsNone(re.search(rf"student[_ ]?id\W+{sid}\b", blob), blob)

    def test_page_costs_a_bounded_number_of_statements(self) -> None:
        """One render reads once per class, not once per student per request."""
        self.client.get(self.url())  # warm lazy init
        n = self._count_statements(lambda: self.client.get(self.url()))
        self.assertLess(n, 400)

    def test_course_page_shows_the_link_to_a_pro_owner_only(self) -> None:
        course = f"/staff/class/{self.cid}?tab=ap&view=participation"
        pro = self.client.get(course).get_data(as_text=True)
        self.assertIn(f"/staff/classes/{self.cid}/weekly-report", pro)
        self._set_plan(PLAN_BASIC)
        basic = self.client.get(course).get_data(as_text=True)
        self.assertNotIn("weekly-report", basic)

    def test_settings_plan_table_lists_the_report(self) -> None:
        """Pro sees it ticked for them; Basic sees the Pro badge and a dash."""
        html = self.client.get("/staff/settings?section=plan").get_data(as_text=True)
        self.assertIn("Weekly engagement report", html)
        self._set_plan(PLAN_BASIC)
        html = self.client.get("/staff/settings?section=plan").get_data(as_text=True)
        row = html[html.index("Weekly engagement report"):][:400]
        self.assertIn("staff-plan-pro-badge", row)

    def _count_statements(self, fn) -> int:
        """Run ``fn`` and count SQL statements on the school and game connections."""
        seen: list[str] = []
        conns = [self.school.conn, self.school.game.conn]
        for c in conns:
            c.set_trace_callback(seen.append)
        try:
            fn()
        finally:
            for c in conns:
                c.set_trace_callback(None)
        return len(seen)


if __name__ == "__main__":
    unittest.main()
