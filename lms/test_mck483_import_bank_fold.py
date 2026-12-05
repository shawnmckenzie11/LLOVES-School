"""MCK-483: fold the live-class Question bank button into Import from bank."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

LMS_DIR = Path(__file__).resolve().parent
REPO_ROOT = LMS_DIR.parent
sys.path.insert(0, str(LMS_DIR))
sys.path.insert(0, str(REPO_ROOT))

os.environ.pop("GOOGLE_CLIENT_ID", None)
os.environ.setdefault("ALLOW_DEV_VERIFICATION_CODE", "1")

from app import create_app  # noqa: E402
from school_db import _now  # noqa: E402


def _staff(school, token: str) -> int:
    """Insert a staff row without an address."""
    cur = school.conn.execute(
        """
        INSERT INTO users (email, display_name, role, tenant_id, created_at)
        VALUES (?, ?, ?, ?, ?)
        """,
        (token, token, "staff", int(school.default_tenant_id()), _now()),
    )
    school.conn.commit()
    return int(cur.lastrowid)


class ImportBankFoldTests(unittest.TestCase):
    """Live header, dead modal, and the Hide-key node suite."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.app = create_app(db_path=root / "lloves.sqlite", data_dir=root, testing=True)
        self.client = self.app.test_client()
        self.school = self.app.config["SCHOOL_DB"]
        self.school.activate_from_semester_json()
        self.owner_id = _staff(self.school, "mck483-staff")
        offering = self.school.assign_course(
            teacher_user_id=self.owner_id, ontario_code="MCF3M"
        )
        created = self.school.game.create_class(
            year="2026/27",
            semester="Semester 1",
            course_code="MCF3M",
            days_preset="M/W/F",
            time_label="2:00pm",
            codenames=["Seat"],
            offering_id=int(offering["id"]),
            teacher_user_id=self.owner_id,
        )
        self.class_id = int(created["id"])
        with self.client.session_transaction() as sess:
            sess.clear()
            sess["logged_in"] = True
            sess["user_id"] = int(self.owner_id)
            sess["portal"] = "staff"

    def tearDown(self) -> None:
        self.school.close()
        self.tmp.cleanup()

    def test_live_header_folds_the_bank_button(self) -> None:
        """Questions head is Add New, Import from bank, Hide key — no extra button."""
        live = self.client.get(f"/staff/class/{self.class_id}?tab=live")
        self.assertEqual(live.status_code, 200)
        html = live.get_data(as_text=True)
        self.assertIn('id="live-import-mc-btn"', html)
        self.assertIn('aria-haspopup="dialog"', html)
        self.assertIn('aria-expanded="false"', html)
        self.assertIn('aria-controls="bank-mc-picker-dialog"', html)
        self.assertNotIn('id="live-bank-bot-btn"', html)
        self.assertNotIn("Question bank</button>", html)
        self.assertNotIn('id="live-bank-bot-dialog"', html)
        self.assertNotIn('id="live-bank-bot-confirm"', html)
        add_at = html.find('id="live-add-question-btn"')
        import_at = html.find('id="live-import-mc-btn"')
        hide_at = html.find('id="live-hide-key-btn"')
        self.assertTrue(0 < add_at < import_at < hide_at)
        btn = html[hide_at : hide_at + 220]
        self.assertIn('aria-pressed="false"', btn)

    def test_question_banks_tab_is_unchanged(self) -> None:
        """The course Question banks tab still has its own tools."""
        bank = self.client.get(f"/staff/class/{self.class_id}?tab=question-banks")
        self.assertEqual(bank.status_code, 200)
        html = bank.get_data(as_text=True)
        self.assertIn('id="qbank-generate"', html)
        self.assertIn('id="qbank-removed"', html)
        self.assertIn("Remove from bank?", html)

    def test_picker_css_is_40rem(self) -> None:
        """The Import from bank dialog is 40rem, not 34rem."""
        css = (LMS_DIR / "static" / "staff-shell.css").read_text(encoding="utf-8")
        self.assertIn("width: min(40rem, 96vw);", css)
        dialog_at = css.find("body.staff-shell .bank-mc-picker-dialog")
        self.assertGreater(dialog_at, 0)
        chunk = css[dialog_at : dialog_at + 400]
        self.assertIn("min(40rem, 96vw)", chunk)
        self.assertNotIn("min(34rem, 96vw)", chunk)

    def test_picker_js_has_hide_key_and_tools(self) -> None:
        """The picker uses the Hide-key helper and existing bank-bot endpoints."""
        picker = (LMS_DIR / "static" / "bank_mc_picker.js").read_text(encoding="utf-8")
        self.assertIn("bankPickerAnswerMeta", picker)
        self.assertIn("bankPickerHideKeyOn", picker)
        self.assertIn("lloves:hide-key", picker)
        self.assertIn("/api/staff/class/${classId}/question-bank/bulk", picker)
        self.assertIn("/static/bank_bot.js", picker)
        self.assertIn("let modalCleanup", picker)
        self.assertNotIn("function bootLiveBankBot", picker)
        bot = (LMS_DIR / "static" / "bank_bot.js").read_text(encoding="utf-8")
        self.assertNotIn("function bootLiveBankBot", bot)
        self.assertNotIn("live-bank-bot-btn", bot)

    def test_polish_tools_order_and_hide_key(self) -> None:
        """Clear stays on one line, draft order is readable, Hide key looks pressed."""
        css = (LMS_DIR / "static" / "staff-shell.css").read_text(encoding="utf-8")
        picker = (LMS_DIR / "static" / "bank_mc_picker.js").read_text(encoding="utf-8")
        bot = (LMS_DIR / "static" / "bank_bot.js").read_text(encoding="utf-8")
        meta = (LMS_DIR / "static" / "bank_picker_meta.js").read_text(encoding="utf-8")
        self.assertIn('class="bank-mc-picker-clear"', picker)
        self.assertIn("flex-wrap: nowrap;", css)
        tools_at = css.find("body.staff-shell .bank-mc-picker-tools {")
        self.assertGreater(tools_at, 0)
        tools = css[tools_at : tools_at + 400]
        self.assertIn("flex-wrap: nowrap;", tools)
        self.assertIn("[data-bank-mc-clear]", css)
        self.assertIn("text-decoration: underline;", css)
        self.assertIn("${optionIndex + 1} · ${escapeDraft(option)}", meta)
        self.assertIn("bank-bot-order", meta)
        order_at = css.find("body.staff-shell .bank-bot-order {")
        self.assertGreater(order_at, 0)
        order = css[order_at : order_at + 350]
        self.assertIn("flex-direction: column;", order)
        self.assertIn("body.staff-shell .bank-bot-order select", css)
        select_at = css.find("body.staff-shell .bank-bot-order select")
        self.assertIn("width: 100%;", css[select_at : select_at + 160])
        self.assertIn('#live-hide-key-btn[aria-pressed="true"]', css)
        hide_at = css.find('#live-hide-key-btn[aria-pressed="true"]')
        hide = css[hide_at : hide_at + 280]
        self.assertIn("background: #0f172a;", hide)
        self.assertIn("color: #f8fafc;", hide)
        self.assertIn("bankDraftCardHtml", bot)
        self.assertIn("applyHideKeyToDrafts", bot)
        self.assertIn("applyHideKeyToDrafts", picker)
        self.assertIn("hideKeyOn:", picker)
        self.assertIn("function bankDraftCardHtml", meta)
        self.assertIn("function bankDraftKeyHits", meta)

    def test_hide_key_node_suite(self) -> None:
        """``node static/bank_mc_picker.test.mjs`` prints ok."""
        node = LMS_DIR / "static" / "bank_mc_picker.test.mjs"
        result = subprocess.run(
            ["node", str(node)],
            cwd=str(node.parent),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
        self.assertIn("bank_mc_picker ok", result.stdout)


if __name__ == "__main__":
    unittest.main()
