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

    def _roster_student_id(self) -> int:
        """First roster student on this class."""
        row = self.school.conn.execute(
            "SELECT id FROM students WHERE class_id = ? ORDER BY id LIMIT 1",
            (int(self.class_id),),
        ).fetchone()
        if row is None:
            raise AssertionError("expected a roster student")
        return int(row["id"])

    def _leave_one_answer(self, sid: int, *, at: str = "2026-11-05T20:00:00") -> None:
        """Publish one answered individual item so End captures Lesson Slides."""
        student_id = self._roster_student_id()
        payload = {
            "text": "q0",
            "type": "mc",
            "options": [{"text": "A"}],
            "correct_answer": "A",
            "key": "A",
        }
        with self.school._lock:
            pid = self.school.conn.execute(
                """
                INSERT INTO live_session_prompts (
                    live_session_id, slide_index, kind, payload, created_at, updated_at
                ) VALUES (?, 1, 'poll', ?, ?, ?)
                """,
                (int(sid), __import__("json").dumps(payload), at, at),
            ).lastrowid
            self.school.conn.execute(
                """
                INSERT INTO live_session_items (
                    live_session_id, placement_key, item_id, stage, kind, item_json,
                    prompt_id, status, publish_mode, response_mode, published_at,
                    created_at, updated_at
                ) VALUES (?, 'q0', 'q0', 'round', 'poll', ?, ?, 'closed',
                          'individual', 'individual', ?, ?, ?)
                """,
                (
                    int(sid),
                    __import__("json").dumps(payload),
                    int(pid),
                    at,
                    at,
                    at,
                ),
            )
            self.school.conn.execute(
                """
                INSERT INTO live_session_responses (
                    prompt_id, student_id, response_json, created_at, updated_at
                ) VALUES (?, ?, '{}', ?, ?)
                """,
                (int(pid), student_id, at, at),
            )
            self.school.conn.commit()

    def _open_scoring_game(self) -> None:
        """Open the scoring game so ``/game/end`` is valid."""
        self.school.game.begin_game(self.class_id)
        self.school.game.conn.execute(
            """
            UPDATE games
            SET status = 'live'
            WHERE class_id = ? AND status != 'ended'
            """,
            (self.class_id,),
        )
        self.school.game.conn.commit()


    def _clear_replace_confirmations(self, sid: int) -> None:
        """Drop server replace confirms (simulates public /state omitting the list)."""
        stored = self.school._stored_teacher_state_dict(int(sid))
        stored.pop("replace_saved_slots", None)
        with self.school._lock:
            import json
            self.school.conn.execute(
                "UPDATE live_class_sessions SET teacher_state_json = ? WHERE id = ?",
                (json.dumps(stored), int(sid)),
            )
            self.school.conn.commit()

    def _stored_teacher(self, sid: int) -> dict:
        """Persisted teacher JSON (includes server-side replace confirms)."""
        return self.school._stored_teacher_state_dict(sid)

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


class RunLiveReplaceEndClassTests(_Mck586Fixture):
    """QA: replace confirm must persist when the session mints before class_set."""

    def test_start_replace_class_set_then_end_empty_body_updates_row(self) -> None:
        """HTTP Start confirm + class_set (no flag) + scoring End updates the saved row."""
        self._save_real_class("M1", "C1", "2026-11-04T20:00:00", "run-m1c1-old")
        start = self.client.post(
            f"/api/classes/{self.class_id}/live-session/start",
            json={
                "live_module": "M1",
                "live_slot": "C1",
                "replace_saved": True,
            },
        )
        self.assertEqual(start.status_code, 200, start.get_data(as_text=True))
        sid = int(start.get_json()["live_session_id"])
        patch = self.client.post(
            f"/api/live-sessions/{sid}/teacher-state",
            json={"class_set": True},
        )
        self.assertEqual(patch.status_code, 200, patch.get_data(as_text=True))
        stored = self._stored_teacher(sid)
        self.assertTrue(
            self.school._replace_saved_confirmed_for_slot(stored, "M1", "C1")
        )
        self._leave_one_answer(sid)
        self._open_scoring_game()
        run_key = str(self.school.get_live_session(sid).get("run_key") or "")
        ended = self.client.post(f"/api/classes/{self.class_id}/game/end", json={})
        self.assertEqual(ended.status_code, 200, ended.get_data(as_text=True))
        after = dict(
            self.school.conn.execute(
                "SELECT run_key FROM lesson_slides_latest WHERE class_id=? AND live_module=? AND live_slot=?",
                (self.class_id, "M1", "C1"),
            ).fetchone()
        )
        self.assertEqual(after["run_key"], run_key)
        self.assertNotEqual(after["run_key"], "run-m1c1-old")

    def test_start_replace_begin_module_class_set_then_end_empty_body(self) -> None:
        """Begin-module mint, replace on class_set, then End without resending replace."""
        self._save_real_class("M1", "C1", "2026-11-04T20:00:00", "run-m1c1-old")
        start = self.client.post(
            f"/api/classes/{self.class_id}/live-session/start",
            json={
                "live_module": "M1",
                "live_slot": "C3",
                "begin_module": True,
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
        follow = self.client.post(
            f"/api/live-sessions/{sid}/teacher-state",
            json={"class_set": True},
        )
        self.assertEqual(follow.status_code, 200, follow.get_data(as_text=True))
        stored = self._stored_teacher(sid)
        self.assertTrue(
            self.school._replace_saved_confirmed_for_slot(stored, "M1", "C1")
        )
        self._leave_one_answer(sid)
        self._open_scoring_game()
        run_key = str(self.school.get_live_session(sid).get("run_key") or "")
        ended = self.client.post(f"/api/classes/{self.class_id}/game/end", json={})
        self.assertEqual(ended.status_code, 200, ended.get_data(as_text=True))
        after = dict(
            self.school.conn.execute(
                "SELECT run_key FROM lesson_slides_latest WHERE class_id=? AND live_module=? AND live_slot=?",
                (self.class_id, "M1", "C1"),
            ).fetchone()
        )
        self.assertEqual(after["run_key"], run_key)

    def test_client_json_true_rejects_yes(self) -> None:
        """Strict replace_saved parsing rejects yes strings."""
        from school_db import client_json_true

        self.assertFalse(client_json_true("yes"))
        self.assertTrue(client_json_true(True))
        self.assertFalse(client_json_true("true"))



class EndClassKeepOpenTests(_Mck586Fixture):
    """MCK-586: failed End keeps the session active and allows retry."""

    def _open_scoring_game(self) -> None:
        """Open the scoring game so ``/game/end`` is valid."""
        self.school.game.begin_game(self.class_id)
        self.school.game.conn.execute(
            """
            UPDATE games
            SET status = 'live'
            WHERE class_id = ? AND status != 'ended'
            """,
            (self.class_id,),
        )
        self.school.game.conn.commit()

    def _roster_student_id(self) -> int:
        """First roster student on this class."""
        row = self.school.conn.execute(
            "SELECT id FROM students WHERE class_id = ? ORDER BY id LIMIT 1",
            (int(self.class_id),),
        ).fetchone()
        if row is None:
            raise AssertionError("expected a roster student")
        return int(row["id"])

    def _leave_one_answer(self, sid: int, *, at: str = "2026-11-05T20:00:00") -> None:
        """Publish one answered individual item so End captures Lesson Slides."""
        student_id = self._roster_student_id()
        payload = {
            "text": "q0",
            "type": "mc",
            "options": [{"text": "A"}],
            "correct_answer": "A",
            "key": "A",
        }
        with self.school._lock:
            pid = self.school.conn.execute(
                """
                INSERT INTO live_session_prompts (
                    live_session_id, slide_index, kind, payload, created_at, updated_at
                ) VALUES (?, 1, 'poll', ?, ?, ?)
                """,
                (int(sid), __import__("json").dumps(payload), at, at),
            ).lastrowid
            self.school.conn.execute(
                """
                INSERT INTO live_session_items (
                    live_session_id, placement_key, item_id, stage, kind, item_json,
                    prompt_id, status, publish_mode, response_mode, published_at,
                    created_at, updated_at
                ) VALUES (?, 'q0', 'q0', 'round', 'poll', ?, ?, 'closed',
                          'individual', 'individual', ?, ?, ?)
                """,
                (
                    int(sid),
                    __import__("json").dumps(payload),
                    int(pid),
                    at,
                    at,
                    at,
                ),
            )
            self.school.conn.execute(
                """
                INSERT INTO live_session_responses (
                    prompt_id, student_id, response_json, created_at, updated_at
                ) VALUES (?, ?, '{}', ?, ?)
                """,
                (int(pid), student_id, at, at),
            )
            self.school.conn.commit()

    def test_game_end_without_confirm_stays_active(self) -> None:
        """Scoring-panel End returns 409 and leaves status active."""
        self._save_real_class("M1", "C1", "2026-11-04T20:00:00", "run-m1c1-old")
        live = self.school.start_live_class_session(
            int(self.class_id),
            int(self.teacher["id"]),
            live_module="M1",
            live_slot="C1",
            replace_saved=True,
        )
        sid = int(live["id"])
        with self.school._lock:
            self.school.conn.execute(
                "UPDATE lesson_slides_latest SET updated_at=? WHERE class_id=? AND live_module=? AND live_slot=?",
                ("2099-01-01T00:00:00", self.class_id, "M1", "C1"),
            )
            self.school.conn.commit()
        self._clear_replace_confirmations(sid)
        self._leave_one_answer(sid)
        self._open_scoring_game()
        res = self.client.post(f"/api/classes/{self.class_id}/game/end", json={})
        self.assertEqual(res.status_code, 409, res.get_data(as_text=True))
        self.assertTrue(res.get_json().get("needs_confirm"))
        row = self.school.get_live_session(sid)
        self.assertEqual(row.get("status"), "active")
        after = dict(
            self.school.conn.execute(
                "SELECT run_key FROM lesson_slides_latest WHERE class_id=? AND live_module=? AND live_slot=?",
                (self.class_id, "M1", "C1"),
            ).fetchone()
        )
        self.assertEqual(after["run_key"], "run-m1c1-old")

    def test_game_end_retry_after_replace_saves_and_closes(self) -> None:
        """A second End with replace_saved writes the row and ends the session."""
        self._save_real_class("M1", "C1", "2026-11-04T20:00:00", "run-m1c1-old")
        live = self.school.start_live_class_session(
            int(self.class_id),
            int(self.teacher["id"]),
            live_module="M1",
            live_slot="C1",
            replace_saved=True,
        )
        sid = int(live["id"])
        run_key = str(live.get("run_key") or "")
        with self.school._lock:
            self.school.conn.execute(
                "UPDATE lesson_slides_latest SET updated_at=? WHERE class_id=? AND live_module=? AND live_slot=?",
                ("2099-01-01T00:00:00", self.class_id, "M1", "C1"),
            )
            self.school.conn.commit()
        self._leave_one_answer(sid)
        self._clear_replace_confirmations(sid)
        self._open_scoring_game()
        first = self.client.post(f"/api/classes/{self.class_id}/game/end", json={})
        self.assertEqual(first.status_code, 409)
        self._open_scoring_game()
        second = self.client.post(
            f"/api/classes/{self.class_id}/game/end", json={"replace_saved": True}
        )
        self.assertEqual(second.status_code, 200, second.get_data(as_text=True))
        row = self.school.get_live_session(sid)
        self.assertEqual(row.get("status"), "ended")
        saved = dict(
            self.school.conn.execute(
                "SELECT run_key FROM lesson_slides_latest WHERE class_id=? AND live_module=? AND live_slot=?",
                (self.class_id, "M1", "C1"),
            ).fetchone()
        )
        self.assertEqual(saved["run_key"], run_key)

    def test_end_race_after_other_save_requires_confirm(self) -> None:
        """Another session saving the slot after start is blocked at End."""
        self._save_real_class("M1", "C1", "2026-11-04T20:00:00", "run-m1c1-old")
        live = self.school.start_live_class_session(
            int(self.class_id),
            int(self.teacher["id"]),
            live_module="M1",
            live_slot="C3",
            replace_saved=False,
        )
        sid = int(live["id"])
        started = str(self.school.get_live_session(sid).get("started_at") or "")
        self._save_real_class("M1", "C1", "2026-11-06T21:00:00", "run-other-tab")
        with self.school._lock:
            self.school.conn.execute(
                "UPDATE lesson_slides_latest SET updated_at=? WHERE class_id=? AND live_module=? AND live_slot=?",
                ("2099-01-01T00:00:00", self.class_id, "M1", "C1"),
            )
            self.school.conn.commit()
        self.school.set_live_session_teacher_state(
            sid, live_module="M1", live_slot="C1", replace_saved=True
        )
        cleared = self.school.live_session_teacher_state_payload(sid)
        cleared.pop("replace_saved_slots", None)
        self.school._write_teacher_state(sid, cleared)
        self._leave_one_answer(sid, at=started or "2026-11-05T20:00:00")
        self._open_scoring_game()
        res = self.client.post(
            f"/api/classes/{self.class_id}/game/end", json={"replace_saved": False}
        )
        self.assertEqual(res.status_code, 409, res.get_data(as_text=True))
        self.assertEqual(self.school.get_live_session(sid).get("status"), "active")

    def test_staff_end_live_blocked_returns_html_not_500(self) -> None:
        """Header End Class returns 409 HTML while the session stays active."""
        self._save_real_class("M1", "C1", "2026-11-04T20:00:00", "run-m1c1-old")
        live = self.school.start_live_class_session(
            int(self.class_id),
            int(self.teacher["id"]),
            live_module="M1",
            live_slot="C1",
            replace_saved=True,
        )
        sid = int(live["id"])
        with self.school._lock:
            self.school.conn.execute(
                "UPDATE lesson_slides_latest SET updated_at=? WHERE class_id=? AND live_module=? AND live_slot=?",
                ("2099-01-01T00:00:00", self.class_id, "M1", "C1"),
            )
            self.school.conn.commit()
        self._clear_replace_confirmations(sid)
        self._leave_one_answer(sid)
        self.school.game.begin_game(self.class_id)
        res = self.client.post(f"/staff/class/{self.class_id}/end-live")
        self.assertEqual(res.status_code, 409, res.get_data(as_text=True))
        self.assertIn(b"still open", res.data)
        self.assertEqual(self.school.get_live_session(sid).get("status"), "active")


class GameEndRetryAfterBlockTests(_Mck586Fixture):
    """MCK-586: scoring End keeps the game open when capture is blocked."""

    def test_game_end_409_retry_empty_body_succeeds(self) -> None:
        """First /game/end 409 leaves the game live; the retry closes without reopening."""
        self._save_real_class("M1", "C1", "2026-11-04T20:00:00", "run-m1c1-old")
        start = self.client.post(
            f"/api/classes/{self.class_id}/live-session/start",
            json={"live_module": "M1", "live_slot": "C1", "replace_saved": True},
        )
        self.assertEqual(start.status_code, 200)
        sid = int(start.get_json()["live_session_id"])
        with self.school._lock:
            self.school.conn.execute(
                "UPDATE lesson_slides_latest SET updated_at=? WHERE class_id=? AND live_module=? AND live_slot=?",
                ("2099-01-01T00:00:00", self.class_id, "M1", "C1"),
            )
            self.school.conn.commit()
        self._clear_replace_confirmations(sid)
        self._leave_one_answer(sid)
        self._open_scoring_game()
        first = self.client.post(f"/api/classes/{self.class_id}/game/end", json={})
        self.assertEqual(first.status_code, 409, first.get_data(as_text=True))
        self.assertEqual(self.school.get_live_session(sid).get("status"), "active")
        self.school.game.conn.execute(
            "SELECT status FROM games WHERE class_id=?", (self.class_id,)
        ).fetchone()
        row = self.school.game.conn.execute(
            "SELECT status FROM games WHERE class_id=?", (self.class_id,)
        ).fetchone()
        self.assertEqual(str(row[0]), "live")
        second = self.client.post(
            f"/api/classes/{self.class_id}/game/end",
            json={"replace_saved": True},
        )
        self.assertEqual(second.status_code, 200, second.get_data(as_text=True))
        self.assertEqual(self.school.get_live_session(sid).get("status"), "ended")


class StaffEndLiveFormReplaceTests(_Mck586Fixture):
    """Header End Class form posts replace_saved=true."""

    def test_staff_end_live_form_replace_true_succeeds(self) -> None:
        """HTML form replace_saved=true is accepted on staff end-live only."""
        self._save_real_class("M1", "C1", "2026-11-04T20:00:00", "run-m1c1-old")
        start = self.client.post(
            f"/api/classes/{self.class_id}/live-session/start",
            json={"live_module": "M1", "live_slot": "C1", "replace_saved": True},
        )
        sid = int(start.get_json()["live_session_id"])
        with self.school._lock:
            self.school.conn.execute(
                "UPDATE lesson_slides_latest SET updated_at=? WHERE class_id=? AND live_module=? AND live_slot=?",
                ("2099-01-01T00:00:00", self.class_id, "M1", "C1"),
            )
            self.school.conn.commit()
        self._leave_one_answer(sid)
        self._clear_replace_confirmations(sid)
        self.school.game.begin_game(self.class_id)
        blocked = self.client.post(f"/staff/class/{self.class_id}/end-live")
        self.assertEqual(blocked.status_code, 409)
        self.assertEqual(self.school.get_live_session(sid).get("status"), "active")
        ok = self.client.post(
            f"/staff/class/{self.class_id}/end-live",
            data={"replace_saved": "true"},
        )
        self.assertEqual(ok.status_code, 302, ok.get_data(as_text=True))
        self.assertEqual(self.school.get_live_session(sid).get("status"), "ended")

if __name__ == "__main__":
    unittest.main()
