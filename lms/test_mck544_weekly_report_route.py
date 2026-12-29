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

import engagement_report as ER  # noqa: E402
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

    # Monday after the fixture week, so Nov 30–Dec 6 is the latest completed
    # week and ?week=2026-11-30 is served instead of clamped.

    def setUp(self) -> None:
        super().setUp()
        from datetime import datetime

        frozen = datetime(2026, 12, 7, 12, 0, tzinfo=ER.TORONTO)
        real = ER.week_window

        def wrapped(anchor=None, *, now=None):
            if anchor is None and now is None:
                now = frozen
            return real(anchor, now=now)

        self._week_clock = patch.object(ER, "week_window", side_effect=wrapped)
        self._week_clock.start()
        self.addCleanup(self._week_clock.stop)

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
        self.assertIn("ap-subtabs", html)
        self.assertIn("ap-weekly-report-link on", html)
        self.assertIn("Suggested level", html)
        self.assertNotIn("Draft level", html)
        self.assertNotIn("(draft level)", html)

    def test_owner_sees_next_steps_skills_and_rubric(self) -> None:
        """MCK-545: the three sections render on the teacher page only."""
        html = self.client.get(self.url()).get_data(as_text=True)
        self.assertEqual(html.count('data-testid="weekly-feedback"'), 3)
        self.assertEqual(html.count('data-testid="learning-skills"'), 3)
        self.assertEqual(html.count('data-testid="participation-rubric"'), 3)
        self.assertEqual(html.count('data-highlighted="true"'), 1)
        for skill in ("Responsibility", "Organization", "Independent Work",
                      "Collaboration", "Initiative", "Self-regulation"):
            self.assertIn(skill, html)
        self.assertIn("Does not feed course marks.", html)
        self.assertIn('data-rule="S0"', html)
        self.assertIn('data-rule="S3"', html)
        self.assertIn("your group could not finish until the teacher skipped you", html)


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

    def _assert_plain_404(self, res, *, label: str) -> None:
        """A 404 that does not admit the class or the Pro feature exists."""
        self.assertEqual(res.status_code, 404, label)
        html = res.get_data(as_text=True)
        self.assertNotIn("comes with Pro", html, label)
        self.assertNotIn("See plans", html, label)
        self.assertNotIn("Ask your admin to upgrade", html, label)
        for name in ("Aspen", "Birch", "Cedar"):
            self.assertNotIn(name, html, label)
        self.assertNotIn("ap-subtabs", html, label)

    def test_other_teacher_gets_404(self) -> None:
        self.school.register_staff("other@example.com")
        other = self._login("other@example.com")
        self._assert_plain_404(other.get(self.url()), label="other teacher")

    def test_it_user_who_is_not_the_owner_gets_404(self) -> None:
        self.school.register_staff("it-admin@example.com")
        self._sql("UPDATE users SET role = 'it' WHERE email = ?", ("it-admin@example.com",))
        admin = self._login("it-admin@example.com")
        self._assert_plain_404(admin.get(self.url()), label="IT non-owner")

    def test_unknown_class_gets_404(self) -> None:
        self._assert_plain_404(self.client.get(self.url(cid=987654)), label="unknown class")

    def test_signed_out_is_sent_to_sign_in(self) -> None:
        anon = self.app.test_client()
        res = anon.get(self.url())
        self.assertEqual(res.status_code, 302)
        self.assertIn("/auth/google", res.headers.get("Location") or "")
        self.assertNotIn("Aspen", res.get_data(as_text=True))
        self.assertNotIn("comes with Pro", res.get_data(as_text=True))

    def test_student_portal_is_forbidden(self) -> None:
        with self.client.session_transaction() as sess:
            sess["portal"] = "student"
        res = self.client.get(self.url())
        self.assertEqual(res.status_code, 403)
        html = res.get_data(as_text=True)
        self.assertNotIn("Aspen", html)
        self.assertNotIn("comes with Pro", html)
        self.assertNotIn("Suggested level", html)

    def test_non_owner_404_body_equals_a_plain_404(self) -> None:
        """A non-owner sees the same bytes as any other plain abort(404)."""
        self.school.register_staff("other@example.com")
        other = self._login("other@example.com")
        plain = other.get("/staff/no-such-page")
        res = other.get(self.url())
        self.assertEqual(plain.status_code, 404)
        self.assertEqual(res.status_code, 404)
        self.assertEqual(res.get_data(), plain.get_data())
        self.assertNotIn(b"comes with Pro", res.get_data())

    def test_basic_owner_gets_a_styled_plan_404(self) -> None:
        """The class owner, with the feature off, sees the shell and a Pro card."""
        self._set_plan(PLAN_BASIC)
        with patch.object(ERD, "weekly_report_for_class") as spy:
            res = self.client.get(self.url())
        spy.assert_not_called()
        self.assertEqual(res.status_code, 404)
        html = res.get_data(as_text=True)
        self.assertIn("The weekly engagement report comes with Pro. Ask your admin to upgrade.", html)
        self.assertIn("See plans", html)
        self.assertIn("/staff/settings?section=plan", html)
        self.assertIn("ap-subtabs", html)
        self.assertIn("ap-weekly-report-link on", html)
        self.assertIn("staff-top-menu", html)
        self.assertIn("data-testid=\"pro-feature-card\"", html)
        for name in ("Aspen", "Birch", "Cedar"):
            self.assertNotIn(name, html)
        self.assertNotIn("of 4 points", html)

    def test_override_off_gets_404_and_override_on_gets_the_page(self) -> None:
        set_feature_override(self.school, int(self.teacher["id"]), KEY, False)
        res = self.client.get(self.url())
        self.assertEqual(res.status_code, 404)
        self.assertIn("comes with Pro", res.get_data(as_text=True))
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
        html = self.client.get(self.url("2026-11-29")).get_data(as_text=True)
        self.assertIn("Nov 23–29, 2026", html)

    def test_in_progress_or_future_week_clamps_to_the_latest_completed_week(self) -> None:
        """An unfinished or future ?week= redirects to the latest completed week."""
        from datetime import timedelta

        latest = (ER.week_window(None).start - timedelta(days=7)).date()
        in_progress = ER.week_window(None).start.date().isoformat()
        later_in_week = (ER.week_window(None).start.date() + timedelta(days=3)).isoformat()
        future = (ER.week_window(None).start.date() + timedelta(days=21)).isoformat()
        target = f"week={latest.isoformat()}"
        for raw in (in_progress, later_in_week, future):
            res = self.client.get(self.url(raw))
            self.assertEqual(res.status_code, 302, raw)
            self.assertIn(target, res.headers.get("Location") or "")
        stayed = self.client.get(self.url(latest.isoformat()), follow_redirects=False)
        self.assertEqual(stayed.status_code, 200)
        html = stayed.get_data(as_text=True)
        self.assertIn(ER.week_window(latest).label, html)
        self.assertNotIn("Next week →", html)

    def test_default_week_is_the_latest_completed_toronto_week(self) -> None:
        """No ?week= opens last week, and Next week is disabled there."""
        import engagement_report as ER
        from datetime import timedelta

        latest = (ER.week_window(None).start - timedelta(days=7)).date()
        current = ER.week_window(None).start.date()
        html = self.client.get(self.url(None)).get_data(as_text=True)
        self.assertIn(ER.week_window(latest).label, html)
        self.assertNotIn("(this week)", html)
        self.assertIn("Next week's report isn't ready yet.", html)
        self.assertIn("data-testid=\"next-week-disabled\"", html)
        self.assertNotIn(f"week={current.isoformat()}", html)
        earlier = (latest - timedelta(days=7)).isoformat()
        past = self.client.get(self.url(earlier)).get_data(as_text=True)
        self.assertIn(f"week={latest.isoformat()}", past)
        self.assertNotIn("next-week-disabled", past)
        self.assertIn("week=" + (latest - timedelta(days=14)).isoformat(), past)

    def test_attendance_caveat_banner_is_gone(self) -> None:
        html = self.client.get(self.url()).get_data(as_text=True)
        self.assertNotIn("Attendance since Oct 21 may be too high", html)
        self.assertNotIn('data-testid="attendance-caveat"', html)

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


    def test_owner_gets_styled_404_when_plan_checks_disagree(self) -> None:
        """If has_feature is on but the loader's plan check is off, no 500."""
        self.assertTrue(ERD.weekly_report_enabled(self.school, self.cid))
        with patch.object(ERD, "weekly_report_enabled", return_value=False):
            res = self.client.get(self.url())
        self.assertEqual(res.status_code, 404)
        html = res.get_data(as_text=True)
        self.assertIn("The weekly engagement report comes with Pro. Ask your admin to upgrade.", html)
        self.assertIn("See plans", html)
        for name in ("Aspen", "Birch", "Cedar"):
            self.assertNotIn(name, html)
        self.assertNotIn("Internal Server Error", html)
        self.assertNotIn("500", html[:200])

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


    def test_participation_shows_official_points_or_a_dash(self) -> None:
        """No raw answered/offered fallback; official 0 is a dash and 'not recorded'."""
        html = self.client.get(self.url()).get_data(as_text=True)
        body = html[html.find("<tbody>"):html.find("</tbody>")]
        # MCK-545 adds a separate rubric section; this checks the summary rows.
        body = re.sub(r'<tr class="wr-feedback-row".*?</tr>', "", body, flags=re.S)
        self.assertNotIn("/4 answered", html)
        self.assertNotIn("/3 answered", html)
        self.assertIsNone(
            __import__("re").search(r"\d+ answered(?! in catch-up)", body)
        )
        self.assertIn("&ndash;", body)
        self.assertIn("not recorded", html)
        self.assertNotIn("points", body)

        real = ERD.weekly_report_for_class

        def with_official(*args, **kwargs):
            reports = real(*args, **kwargs)
            reports[0]["quick"]["individual"]["official"] = {"answered": 4.25, "offered": 4}
            reports[0]["quick"]["individual"]["level"] = 2
            reports[0]["quick"]["individual"]["label"] = "Engagement L2 (draft level)"
            reports[0]["quick"]["individual"]["answered"] = 3
            reports[0]["quick"]["individual"]["offered"] = 4
            for run in reports[0]["detail"]["per_run"]:
                run["individual"]["official"] = {"answered": 2, "offered": 3}
                run["individual"]["answered"] = 2
            reports[0]["detail"]["live_vs_catchup"]["catchup_answered"] = 3
            return reports

        with patch.object(ERD, "weekly_report_for_class", side_effect=with_official):
            scored = self.client.get(self.url()).get_data(as_text=True)
        self.assertIn("4.25 of 4 points", scored)
        self.assertIn("incl. 0.25 bonus", scored)
        self.assertIn("2 of 3 points, 2 answered", scored)
        self.assertIn("3 answered in catch-up", scored)
        self.assertIn("Catch-up board points are not included in this score.", scored)
        self.assertNotIn("3 after class", scored)
        self.assertNotIn("3/4 answered", scored)
        self.assertIn('title="Level 2"', scored)
        self.assertIn(">L2<", scored)
        self.assertNotIn("Engagement L2 (draft level)", scored)
        self.assertIn("Suggested level", scored)
        self.assertIn("at or above the L2 threshold (0.52) and below L3 (0.68)", scored)

        def with_bonus(*args, **kwargs):
            reports = real(*args, **kwargs)
            reports[0]["quick"]["individual"]["official"] = {"answered": 7, "offered": 6}
            reports[0]["quick"]["individual"]["level"] = 1
            reports[0]["quick"]["individual"]["score"] = 0.38
            reports[0]["quick"]["individual"]["status"] = "scored"
            reports[0]["detail"]["per_run"][0]["individual"]["official"] = {
                "answered": 4, "offered": 3
            }
            return reports

        with patch.object(ERD, "weekly_report_for_class", side_effect=with_bonus):
            over = self.client.get(self.url()).get_data(as_text=True)
        self.assertIn("7 of 6 points", over)
        self.assertIn("incl. 1 bonus", over)
        self.assertIn("4 of 3 points, incl. 1 bonus", over)
        self.assertIn(
            "The suggested level is L1 because the week's score (0.38) "
            "is below the L2 threshold (0.52).",
            over,
        )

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
