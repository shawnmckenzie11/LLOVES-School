#!/usr/bin/env python3
"""MCK-586: confirm before replacing a saved class or an existing deck."""

from __future__ import annotations

import json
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
from school_db import DeckReplaceNotConfirmed, SavedClassReplaceNotConfirmed  # noqa: E402


class _Mck586Fixture(unittest.TestCase):
    """One teacher, one MCF3M class, isolated sqlite."""

    def setUp(self) -> None:
        """Fresh app and class."""
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.app = create_app(db_path=root / "lloves.sqlite", data_dir=root, testing=True)
        self.school = self.app.config["SCHOOL_DB"]
        self.client = self.app.test_client()
        self.school.activate_from_semester_json()
        self.teacher = self.school.register_staff("teacher@gmail.com")
        offering = self.school.assign_course(
            teacher_user_id=int(self.teacher["id"]), ontario_code="MCF3M"
        )
        self.client.get("/auth/google?portal=staff")
        self.client.get("/auth/google/callback?email=teacher@gmail.com&name=T")
        self.client.post(
            "/verify-email",
            data={"code": self.school.get_user_by_email("teacher@gmail.com")["verification_code"]},
        )
        created = self.client.post(
            "/api/staff/classes",
            json={
                "offering_id": offering["id"],
                "days": "M/W/F",
                "time": "2:00pm",
                "codenames": ["Aspen"],
            },
        )
        self.class_id = int(created.get_json()["class"]["id"])

    def tearDown(self) -> None:
        """Close sqlite."""
        self.school.close()
        self.tmp.cleanup()

    def _save_real_class(self, module: str, slot: str, ended_utc: str, run_key: str) -> None:
        """Store one real Lesson Slides row."""
        with self.school._lock:
            self.school._upsert_lesson_slides_latest_unlocked(
                None,
                class_id=self.class_id,
                run_key=run_key,
                module=module,
                slot=slot,
                ended_at=ended_utc,
                session_code="",
                replace_saved=True,
            )


class SavedSlotServerGuardTests(_Mck586Fixture):
    """QA 1, 9: server refuses starts and upserts without replace_saved."""

    def test_live_session_start_without_flag_is_409(self) -> None:
        """A saved real slot rejects live-session/start until replace_saved."""
        self._save_real_class("M6", "C1", "2026-11-04T20:00:00", "run-m6c1-old")
        before = dict(
            self.school.conn.execute(
                "SELECT run_key FROM lesson_slides_latest WHERE class_id=? AND live_module=? AND live_slot=?",
                (self.class_id, "M6", "C1"),
            ).fetchone()
        )
        res = self.client.post(
            f"/api/classes/{self.class_id}/live-session/start",
            json={"live_module": "M6", "live_slot": "C1"},
        )
        self.assertEqual(res.status_code, 409)
        payload = res.get_json()
        self.assertTrue(payload.get("needs_confirm"))
        after = dict(
            self.school.conn.execute(
                "SELECT run_key FROM lesson_slides_latest WHERE class_id=? AND live_module=? AND live_slot=?",
                (self.class_id, "M6", "C1"),
            ).fetchone()
        )
        self.assertEqual(before["run_key"], after["run_key"])

    def test_live_session_start_with_flag_mints(self) -> None:
        """replace_saved:true is accepted onto a saved slot."""
        self._save_real_class("M6", "C1", "2026-11-04T20:00:00", "run-m6c1-old")
        res = self.client.post(
            f"/api/classes/{self.class_id}/live-session/start",
            json={"live_module": "M6", "live_slot": "C1", "replace_saved": True},
        )
        self.assertEqual(res.status_code, 200, res.get_data(as_text=True))
        self.assertTrue(res.get_json().get("ok"))

    def test_in_class_slot_change_without_replace_is_refused(self) -> None:
        """Patching onto a saved slot without replace_saved raises."""
        self._save_real_class("M6", "C1", "2026-11-05T20:00:00", "run-m6c1-old")
        start = self.client.post(
            f"/api/classes/{self.class_id}/live-session/start",
            json={"live_module": "M6", "live_slot": "C3", "replace_saved": True},
        )
        sid = int(start.get_json()["live_session_id"])
        with self.assertRaises(SavedClassReplaceNotConfirmed):
            self.school.set_live_session_teacher_state(
                sid, live_module="M6", live_slot="C1"
            )

    def test_end_upsert_without_confirm_leaves_row(self) -> None:
        """End Class upsert is refused when replace was not confirmed."""
        self._save_real_class("M6", "C1", "2026-11-05T20:00:00", "run-m6c1-old")
        with self.assertRaises(SavedClassReplaceNotConfirmed):
            with self.school._lock:
                self.school._upsert_lesson_slides_latest_unlocked(
                    None,
                    class_id=self.class_id,
                    run_key="run-new",
                    module="M6",
                    slot="C1",
                    ended_at="2026-11-06T20:00:00",
                    session_code="",
                    replace_saved=False,
                )


class SavedSlotsRefreshApiTests(_Mck586Fixture):
    """QA 5: saved-slots API returns fresh metadata."""

    def test_saved_slots_api_matches_db(self) -> None:
        """GET saved-slots returns when labels and saved_meta."""
        self._save_real_class("M5", "C3", "2026-11-04T20:13:00", "run-m5c3")
        res = self.client.get(f"/api/classes/{self.class_id}/set-class/saved-slots")
        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        self.assertIn("M5C3", data["saved"])
        self.assertIn("M5C3", data["saved_meta"])
        self.assertIn("when", data["saved_meta"]["M5C3"])


class DeckReplacePreviousTests(unittest.TestCase):
    """QA 10: Previous/blank deck copy needs confirm; keep writes nothing."""

    def test_previous_is_behind_deck_replace_guard(self) -> None:
        """apply_class_deck_seed checks previous/blank before writing."""
        text = (LMS_DIR / "school_db.py").read_text(encoding="utf-8")
        anchor = text.index("def apply_class_deck_seed")
        self.assertIn('and choice in {"previous", "course", "blank"}', text)
        self.assertIn("DeckReplaceNotConfirmed", text)

    def test_deck_keep_existing_still_silent(self) -> None:
        """keep_existing short-circuit remains before the replace guard."""
        text = (LMS_DIR / "school_db.py").read_text(encoding="utf-8")
        anchor = text.index("if (\n            choice != \"current\"")
        self.assertLess(anchor, text.index('choice in {"previous", "course", "blank"}'))


class StaffApWiringTests(unittest.TestCase):
    """QA 2–4, 6–8, 11: structure in staff_ap.js and templates."""

    def test_all_start_paths_call_confirm_replace_saved(self) -> None:
        """Footer Start, stage next, and advance call confirmReplaceSaved first."""
        js = (LMS_DIR / "static" / "staff_ap.js").read_text(encoding="utf-8")
        self.assertIn(
            'if (!(await confirmReplaceSaved())) return;\n  const reservedWin = reserveLiveSessionOverlay();',
            js,
        )
        self.assertRegex(
            js,
            r'if \(setupPhase\)[\s\S]{0,120}confirmReplaceSaved',
        )
        advance = js[js.index("function advanceLivePage") : js.index("function paintEyesUpToggle")]
        self.assertIn("confirmReplaceSaved", advance)

    def test_dialog_blocks_mint_while_open(self) -> None:
        """ensureLiveSessionMinted refuses while replaceConfirmDialogOpen."""
        js = (LMS_DIR / "static" / "staff_ap.js").read_text(encoding="utf-8")
        mint = js[js.index("async function ensureLiveSessionMinted") : js.index("async function applyValidateDateChoice")]
        self.assertIn("startValidatePostsBlocked", mint)

    def test_confirm_mutex_and_esc_change(self) -> None:
        """Double-start shares one flight; Escape maps to change not replace."""
        js = (LMS_DIR / "static" / "staff_ap.js").read_text(encoding="utf-8")
        confirm = js[js.index("async function confirmReplaceSaved") : js.index("async function confirmDeckReplaceDialogIfNeeded")]
        self.assertIn("replaceConfirmDialogFlight", confirm)
        self.assertIn('dialog.close("change")', confirm)
        self.assertIn('choice === "replace"', confirm)

    def test_office_live_switch_runs_confirm(self) -> None:
        """chooseSetClassKind returns to live and hits confirm path."""
        js = (LMS_DIR / "static" / "staff_ap.js").read_text(encoding="utf-8")
        self.assertIn("firstUnsavedClassSlot", js)
        choose = js[js.index("function chooseSetClassKind") : js.index("function paintSetClassSlides")]
        self.assertIn("firstUnsavedClassSlot", choose)

    def test_in_class_popover_wiring(self) -> None:
        """applyLivePackChoice checks saved conflict before patch."""
        js = (LMS_DIR / "static" / "staff_ap.js").read_text(encoding="utf-8")
        pack = js[js.index("async function applyLivePackChoice") : js.index("async function applyLivePackChoiceNow")]
        self.assertIn("confirmLiveSlotSwitchPopover", pack)
        self.assertIn("module !== priorModule", pack)
        self.assertIn("refreshSavedSlotsFromServer", pack)
        self.assertIn("replaceSaved", js[js.index("async function applyLivePackChoiceNow") : js.index("async function loadSavedLiveLesson")])

    def test_mobile_dialog_css(self) -> None:
        """Saved-class dialog is styled for narrow viewports."""
        css = (LMS_DIR / "static" / "staff-shell.css").read_text(encoding="utf-8")
        self.assertIn("#set-class-saved-dialog", css)
        self.assertIn("live-slot-switch-popover", css)

    def test_page_includes_saved_meta(self) -> None:
        """Staff course template exposes saved slots + meta on the strip."""
        html = (LMS_DIR / "templates/staff/course.html").read_text(encoding="utf-8")
        self.assertIn("data-saved-meta", html)
        self.assertIn("set-class-saved-change", html)


class SetClassModeCopyTests(unittest.TestCase):
    """QA 7: dialogs name the right module and class."""

    def test_summary_and_deck_dialog_copy(self) -> None:
        """Node check for summary line and deck replace dialog."""
        script = r"""
import {
  setClassSummaryLine,
  deckReplaceDialogCopy,
  savedSlotPrompt,
  savedSlotConflict,
} from "./static/set_class_mode.js";
const failed = [];
function check(cond, msg) { if (!cond) failed.push(msg); }
const line = setClassSummaryLine({ course: "MCF3M", module: "M6", slot: "C3" });
check(line === "Starting Live class · MCF3M · M6 · Class 3", line);
const m5 = savedSlotConflict({ M5C3: "x" }, { M5C3: { when: "x", response_count: 2 } }, { mode: "live", module: "M5", slot: "C3" });
const m6 = savedSlotConflict({ M6C3: "x" }, { M6C3: { when: "x", response_count: 2 } }, { mode: "live", module: "M6", slot: "C3" });
check(m5.module === "M5" && m6.module === "M6", "modules");
const deck = deckReplaceDialogCopy({ module: "M6", slot: "C3", fromLine: "M6 C2", toLine: "M6 C3" });
check(deck.title.includes("M6") && deck.title.includes("Class 3"), deck.title);
if (failed.length) { console.error(failed.join("\n")); process.exit(1); }
"""
        result = subprocess.run(
            ["node", "--input-type=module", "-e", script],
            cwd=LMS_DIR,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)


if __name__ == "__main__":
    unittest.main()

class RunLiveReplaceEndClassTests(_Mck586Fixture):
    """QA: replace confirm must persist when the session mints before class_set."""

    def test_early_session_start_replace_saved_via_class_set(self) -> None:
        """Begin-module start, then class_set with replace_saved, updates the saved row on End."""
        from school_db import client_json_true

        self._save_real_class("M1", "C1", "2026-11-04T20:00:00", "run-m1c1-old")
        start = self.client.post(
            f"/api/classes/{self.class_id}/live-session/start",
            json={
                "live_module": "M1",
                "live_slot": "C3",
                "begin_module": True,
                "is_test": False,
            },
        )
        self.assertEqual(start.status_code, 200, start.get_data(as_text=True))
        sid = int(start.get_json()["live_session_id"])
        patch = self.client.post(
            f"/api/live-sessions/{sid}/teacher-state",
            json={
                "class_set": True,
                "live_module": "M1",
                "live_slot": "C1",
                "replace_saved": True,
            },
        )
        self.assertEqual(patch.status_code, 200, patch.get_data(as_text=True))
        row = self.school.conn.execute(
            "SELECT run_key FROM lesson_slides_latest WHERE class_id=? AND live_module=? AND live_slot=?",
            (self.class_id, "M1", "C1"),
        ).fetchone()
        self.assertEqual(row["run_key"], "run-m1c1-old")
        session = self.school.get_live_session(sid)
        run_key = str(session.get("run_key") or "")
        self.school.finish_live_class(self.class_id, celebrate=True, live_run=True)
        after = dict(
            self.school.conn.execute(
                "SELECT run_key FROM lesson_slides_latest WHERE class_id=? AND live_module=? AND live_slot=?",
                (self.class_id, "M1", "C1"),
            ).fetchone()
        )
        self.assertEqual(after["run_key"], run_key)
        self.assertNotEqual(after["run_key"], "run-m1c1-old")

    def test_client_json_true_rejects_yes(self) -> None:
        """Strict replace_saved parsing rejects yes strings."""
        from school_db import client_json_true

        self.assertFalse(client_json_true("yes"))
        self.assertTrue(client_json_true(True))
        self.assertTrue(client_json_true("true"))

