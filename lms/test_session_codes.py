#!/usr/bin/env python3
"""MCK-117: 4-character live-session join codes that grow to 5, then 6.

Students type the session code from the projector, so it is short and
drops look-alikes (0/O, 1/I/L). Sessions started before the change keep
their 8-character code until they end, and durable offering codes stay 8.
"""

from __future__ import annotations

import re
import unittest
from pathlib import Path
from html.parser import HTMLParser
from typing import Any
from unittest.mock import patch

import codes
import test_auth
from codes import (
    ALPHABET,
    OFFENSIVE_CODE_PARTS,
    SESSION_CODE_ALPHABET,
    SESSION_CODE_FALLBACK_LENGTH,
    SESSION_CODE_GROW_AT_ACTIVE,
    SESSION_CODE_LENGTHS,
    SESSION_CODE_TRIES_PER_LENGTH,
    SessionCodeUnavailable,
    is_offensive_code,
    normalize_live_access_code,
    pick_session_code,
    session_code_charset_ok,
    session_code_start_length,
)


class SessionCodeUnitTests(unittest.TestCase):
    """Generation, growth, and validation without the app."""

    def test_alphabet_has_no_look_alikes(self) -> None:
        for ch in "0O1IL":
            self.assertNotIn(ch, SESSION_CODE_ALPHABET)
        self.assertEqual(len(SESSION_CODE_ALPHABET), 31)
        self.assertEqual(len(set(SESSION_CODE_ALPHABET)), 31)
        self.assertTrue(set(SESSION_CODE_ALPHABET) <= set(ALPHABET))

    def test_default_pick_is_four_unambiguous_characters(self) -> None:
        picks = {pick_session_code(lambda _c: False) for _ in range(300)}
        for code in picks:
            self.assertEqual(len(code), 4)
            self.assertTrue(session_code_charset_ok(code))
            self.assertTrue(any(ch.isalpha() for ch in code))
            self.assertTrue(set(code) <= set(SESSION_CODE_ALPHABET))
            self.assertEqual(normalize_live_access_code(code), code)
        self.assertGreater(len(picks), 250)

    def test_pick_skips_digits_only_and_lookalikes(self) -> None:
        """A new join code has a letter and skips O, 0, I, L, and 1."""
        for ch in "0O1IL":
            self.assertNotIn(ch, SESSION_CODE_ALPHABET)
            self.assertFalse(session_code_charset_ok("AB" + ch + "C"))
        self.assertFalse(session_code_charset_ok("2345"))
        self.assertFalse(session_code_charset_ok("8888"))
        letter = next(ch for ch in SESSION_CODE_ALPHABET if ch.isalpha())
        digit = next(ch for ch in SESSION_CODE_ALPHABET if ch.isdigit())
        good = letter + digit + letter + digit
        self.assertTrue(session_code_charset_ok(good))
        offered = iter([digit * 4, letter + "0" + digit + letter, good.lower()])
        seen: list[str] = []
        picked = pick_session_code(
            lambda candidate: seen.append(candidate) or False,
            generate=lambda _length: next(offered),
        )
        self.assertEqual(picked, good)
        self.assertEqual(seen, [good])
        self.assertEqual(normalize_live_access_code(good.lower()), good)

    def test_start_length_grows_with_active_sessions(self) -> None:
        self.assertEqual(SESSION_CODE_LENGTHS, (4, 5, 6))
        grow_5 = SESSION_CODE_GROW_AT_ACTIVE[4]
        grow_6 = SESSION_CODE_GROW_AT_ACTIVE[5]
        self.assertEqual(session_code_start_length(0), 4)
        self.assertEqual(session_code_start_length(grow_5 - 1), 4)
        self.assertEqual(session_code_start_length(grow_5), 5)
        self.assertEqual(session_code_start_length(grow_6 - 1), 5)
        self.assertEqual(session_code_start_length(grow_6), 6)
        self.assertEqual(len(pick_session_code(lambda _c: False, grow_5)), 5)
        self.assertEqual(len(pick_session_code(lambda _c: False, grow_6 + 50)), 6)

    def test_collisions_retry_then_grow(self) -> None:
        tried: list[str] = []

        def make(length: int) -> str:
            """One letter-bearing code of the requested length."""
            return "B2" + ("B" * (length - 2))

        def taken(code: str) -> bool:
            tried.append(code)
            return len(code) < 6

        code = pick_session_code(taken, generate=make)
        self.assertEqual(len(code), 6)
        self.assertTrue(any(ch.isalpha() for ch in code))
        lengths = [len(c) for c in tried]
        tries = SESSION_CODE_TRIES_PER_LENGTH
        self.assertEqual(lengths, [4] * tries + [5] * tries + [6])

    def test_one_collision_retries_same_length(self) -> None:
        seen: list[str] = []
        first = iter(["AAAA", "BBBB"])

        def make(length: int) -> str:
            self.assertEqual(length, 4)
            return next(first)

        code = pick_session_code(
            lambda c: seen.append(c) or c == "AAAA", generate=make
        )
        self.assertEqual(code, "BBBB")
        self.assertEqual(seen, ["AAAA", "BBBB"])

    def test_every_length_full_falls_back_then_clean_error(self) -> None:
        """Past 6 characters it tries 8; then a ValueError, never a 500."""
        tried: list[int] = []

        def make(length: int) -> str:
            """One letter-bearing code of the requested length."""
            return "B2" + ("B" * (length - 2))

        def taken(code: str) -> bool:
            tried.append(len(code))
            return len(code) < SESSION_CODE_FALLBACK_LENGTH

        self.assertEqual(len(pick_session_code(taken, generate=make)), 8)
        tries = SESSION_CODE_TRIES_PER_LENGTH
        self.assertEqual(tried, [4] * tries + [5] * tries + [6] * (2 * tries) + [8])
        with self.assertRaises(SessionCodeUnavailable) as caught:
            pick_session_code(lambda _c: True, generate=make)
        self.assertIsInstance(caught.exception, ValueError)
        self.assertIn("Press Start again", str(caught.exception))

    def test_offensive_codes_are_repicked(self) -> None:
        """M1: blocklisted words, KKK runs, and digit look-alikes never ship."""
        for bad in ("FUCK", "KKKK", "KKK7", "CUNT", "TWAT", "FAGS", "DYKE", "SEXY",
                    "ANUS", "5EXY", "FVCK", "N4ZI", "SH7T", "A88B", "HH88", "fuck"):
            self.assertTrue(is_offensive_code(bad), bad)
        for fine in ("AB2C", "QR7K", "MXPW", "Z3RT"):
            self.assertFalse(is_offensive_code(fine), fine)
        picks = iter(["FUCK", "KKK7", "5EXY", "AB2C"])
        seen: list[str] = []
        code = pick_session_code(lambda c: seen.append(c) or False, generate=lambda _n: next(picks))
        self.assertEqual(code, "AB2C")
        self.assertEqual(seen, ["AB2C"])
        for _ in range(3000):
            self.assertFalse(is_offensive_code(pick_session_code(lambda _c: False)))
        self.assertIn("KKK", OFFENSIVE_CODE_PARTS)

    def test_blocklist_extension_from_ops_gate(self) -> None:
        """Ops #213-on-#217 L-M1: more words, as typed and as digit look-alikes."""
        for bad in ("NGGR", "KUNT", "WANK", "W4NK", "BTCH", "B7CH", "PRCK", "GAYX", "G4YQ",
                    "6AYS", "SUCK", "5UCK", "CRAP", "CR4P", "TURD", "7URD", "NUDE", "NUD3",
                    "SEMEN", "S3M3N", "METH", "M37H", "WEED", "W33D", "XH8Q", "H8", "wank",
                    "NGGA", "N66A", "HUMP", "HVMP", "JERK", "J3RK", "SHAG", "5HAG",
                    "DRUG", "DRVG"):
            self.assertTrue(is_offensive_code(bad), bad)
        for fine in ("AB2C", "QR7K", "MXPW", "Z3RT", "HB2C", "GA2Y", "NQGR"):
            self.assertFalse(is_offensive_code(fine), fine)

    def test_additional_blocked_fragments_are_offensive(self) -> None:
        """MCK-127: additional fragments and their look-alike readings."""
        for bad in ("FCUK", "NGGS", "NGGZ", "TRNY", "SPAZ", "GYP", "SKANK", "CUCK",
                    "PERV", "SPUNK", "KUM", "KVM", "N66S", "5PAZ", "fcuk"):
            with self.subTest(code=bad):
                self.assertTrue(is_offensive_code(bad))

    def test_embedded_blocked_words_are_repicked_at_every_length(self) -> None:
        """MCK-127: substring filtering applies to every generated length."""
        cases = {
            4: ["FCUK"],
            5: ["AFCUK", "FCUKA"],
            6: ["XSKANK", "SKANKX", "AFCUKA"],
            8: ["AAFCUKAA", "XXSKANKX"],
        }
        active = {4: 0, 5: SESSION_CODE_GROW_AT_ACTIVE[4], 6: SESSION_CODE_GROW_AT_ACTIVE[5],
                  8: SESSION_CODE_GROW_AT_ACTIVE[5]}
        for length, bad_codes in cases.items():
            for bad in bad_codes:
                with self.subTest(length=length, code=bad):
                    self.assertEqual(len(bad), length)
                    self.assertTrue(session_code_charset_ok(bad))
                    good = "B" * (length - 1) + "2"
                    self.assertFalse(is_offensive_code(good))
                    tried: list[int] = []

                    def make(n: int) -> str:
                        """Block every shorter pick, then reject one pick at the target length."""
                        tried.append(n)
                        if length == 8 and tried.count(8) <= 1 and n == 6:
                            return "AFCUKA"
                        if sum(1 for t in tried if t == length) == 1:
                            return bad
                        return good

                    seen: list[str] = []
                    picked = pick_session_code(
                        lambda c: seen.append(c) or False,
                        active[length],
                        generate=make,
                    )
                    self.assertEqual(picked, good)
                    self.assertEqual(seen, [good])
                    earlier = [6] * (2 * SESSION_CODE_TRIES_PER_LENGTH) if length == 8 else []
                    self.assertEqual(tried, earlier + [length, length])

    def test_normalize_accepts_supported_lengths(self) -> None:
        self.assertEqual(normalize_live_access_code(" ab2c "), "AB2C")
        self.assertEqual(normalize_live_access_code("ab 2c"), "AB2C")
        self.assertEqual(normalize_live_access_code("ab2cd"), "AB2CD")
        self.assertEqual(normalize_live_access_code("ab2cde"), "AB2CDE")
        # Legacy 8-character codes may contain L.
        self.assertEqual(normalize_live_access_code("lmnp2345"), "LMNP2345")
        self.assertEqual(normalize_live_access_code("LMNP 2345"), "LMNP2345")
        for bad in ("", "ab2", "ab2cdef", "ab2cdefgh", "AB0C", "ABOC", "AB1C", "ABIC"):
            with self.assertRaises(ValueError, msg=bad):
                normalize_live_access_code(bad)


class _InputFinder(HTMLParser):
    """Collect attributes of ``<input id="code">``."""

    def __init__(self) -> None:
        super().__init__()
        self.attrs: dict[str, str] = {}

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        found = dict(attrs)
        if tag == "input" and found.get("id") == "code":
            self.attrs = {k: v or "" for k, v in found.items()}


class SessionCodeJoinTests(test_auth.AuthTests):
    """Over HTTP. Only the tests below run here."""

    def setUp(self) -> None:
        super().setUp()
        self.live = self._boot_live_class(["Maple"])

    def _join(self, code: str) -> Any:
        return self.app.test_client().post(
            "/auth/student-code",
            data={"code": code, "name": "Maple"},
            follow_redirects=False,
        )

    def test_started_session_gets_four_character_code(self) -> None:
        code = str(self.live["session_code"])
        self.assertEqual(len(code), 4)
        self.assertTrue(session_code_charset_ok(code))
        self.assertTrue(any(ch.isalpha() for ch in code))
        self.assertTrue(set(code) <= set(SESSION_CODE_ALPHABET))
        offering = self.school.get_offering(int(self.live["offering_id"]))
        self.assertEqual(len(offering["live_access_code"]), 8)

    def test_join_with_four_character_code(self) -> None:
        code = str(self.live["session_code"])
        typed = f" {code[:2].lower()} {code[2:].lower()} "
        rv = self._join(typed)
        self.assertEqual(rv.status_code, 302, rv.get_data(as_text=True)[:300])

    def _assert_joins_with(self, code: str) -> None:
        self._set_code(code)
        rv = self._join(code.lower())
        self.assertEqual(rv.status_code, 302, (code, rv.get_data(as_text=True)[:300]))

    def test_join_with_five_character_code(self) -> None:
        self._assert_joins_with("AB2CD")

    def test_join_with_six_character_code(self) -> None:
        self._assert_joins_with("AB2CDE")

    def test_legacy_eight_character_session_still_joins(self) -> None:
        """A session minted before MCK-117 keeps its 8-character code."""
        self._set_code("LMNP2345")
        found = self.school.get_active_live_session_by_code("lmnp 2345")
        self.assertIsNotNone(found)
        assert found is not None
        self.assertEqual(int(found["id"]), int(self.live["id"]))
        rv = self._join("lmnp2345")
        self.assertEqual(rv.status_code, 302, rv.get_data(as_text=True)[:300])

    def test_wrong_short_code_is_rejected(self) -> None:
        code = str(self.live["session_code"])
        wrong = next(c for c in ("AAAA", "BBBB") if c != code)
        rv = self._join(wrong)
        self.assertEqual(rv.status_code, 401)

    def test_mint_skips_active_code(self) -> None:
        taken = str(self.live["session_code"])
        picks = iter([taken, "ZZ22"])
        with patch.object(
            codes, "generate_live_access_code", side_effect=lambda *_a: next(picks)
        ):
            self.assertEqual(self.school.mint_unique_active_session_code(), "ZZ22")

    def test_insert_repicks_code_taken_by_another_worker(self) -> None:
        """The write-locked insert re-picks a code that went active meanwhile."""
        live = self.live
        with self.school._lock:
            self.school.conn.execute(
                "UPDATE live_class_sessions SET status = 'ended' WHERE id = ?",
                (int(live["id"]),),
            )
            # Another worker's class started with "QR7K" after our pick.
            self.school.conn.execute(
                """
                INSERT INTO live_class_sessions (
                    class_id, offering_id, teacher_user_id, session_code,
                    status, started_at
                ) VALUES (9999, 9999, 9999, 'QR7K', 'active', '2026-10-02T13:00:00Z')
                """
            )
            self.school.conn.commit()
        new_id, clash = self.school._insert_active_live_session(
            int(live["class_id"]),
            int(live["teacher_user_id"]),
            int(live["offering_id"]),
            "QR7K",
            live.get("meeting_date"),
        )
        self.assertIsNone(clash)
        assert new_id is not None
        row = self.school.get_live_session(new_id)
        assert row is not None
        self.assertNotEqual(row["session_code"], "QR7K")
        self.assertEqual(len(row["session_code"]), 4)

    def test_landing_form_accepts_every_length(self) -> None:
        page = self.app.test_client().get("/").get_data(as_text=True)
        finder = _InputFinder()
        finder.feed(page)
        attrs = finder.attrs
        self.assertEqual(attrs.get("type"), "text")
        self.assertEqual(attrs.get("inputmode"), "text")
        self.assertNotEqual(attrs.get("inputmode"), "numeric")
        self.assertEqual(attrs.get("autocapitalize"), "characters")
        self.assertEqual(attrs.get("autocorrect"), "off")
        self.assertEqual(attrs.get("spellcheck"), "false")
        self.assertNotEqual(attrs.get("type"), "number")
        self.assertIn("A-Za-z", attrs["pattern"])
        self.assertNotIn("[0-9]", attrs["pattern"].replace("[A-Za-z0-9]", ""))
        self.assertEqual(attrs.get("minlength"), "4")
        self.assertNotIn("8-character", page)
        self.assertIn("4 to 6", attrs["title"])
        self.assertIn("8", attrs["title"])
        pattern = re.compile(attrs["pattern"])
        maxlength = int(attrs["maxlength"])
        for ok in ("AB2C", "ab2c", "AB2CD", "AB2CDE", "LMNP2345", "AB 2C",
                   "PBQ7 B6FQ", " pbq7 B6FQ ", "a z z q"):
            self.assertIsNotNone(pattern.fullmatch(ok), ok)
            # maxlength must not cut a spaced code short.
            self.assertLessEqual(len(ok), maxlength, ok)
        for bad in ("AB2", "AB-2C", "", "AB2CDEF", "AB2 CDEF", "AB2CDEFGH"):
            self.assertIsNone(pattern.fullmatch(bad), bad)

    def test_start_exhaustion_is_a_clean_error(self) -> None:
        """L1: every candidate taken gives a 400 message, not a 500."""
        self.school.end_live_class_session(int(self.live["id"]))
        teacher = self.app.test_client()
        teacher.get("/auth/google?portal=staff")
        teacher.get("/auth/google/callback?email=teacher@gmail.com&name=T")
        teacher.post(
            "/verify-email",
            data={"code": self.school.get_user_by_email("teacher@gmail.com")["verification_code"]},
        )
        class_id = int(self.live["class_id"])
        with patch.object(self.school, "active_session_code_taken", return_value=True):
            api = teacher.post(f"/api/classes/{class_id}/live-session/start", json={})
            form = teacher.post(f"/staff/class/{class_id}/run-live")
        self.assertEqual(api.status_code, 400, api.get_data(as_text=True)[:300])
        self.assertIn("Press Start again", api.get_json()["error"])
        self.assertEqual(form.status_code, 400)
        self.assertIn("Press Start again", form.get_data(as_text=True))
        self.assertIsNone(self.school.get_active_live_session_for_class(class_id))

    def test_projector_code_is_large(self) -> None:
        """L4: the overlay code reaches 5rem (80px) on a 1080p projector."""
        css = (Path(__file__).resolve().parent.parent / "tools/math-game-show/static/app.css").read_text()
        rule = css.split(".live-overlay-code {", 1)[1].split("}", 1)[0]
        self.assertIn("clamp(1.6rem, min(9vw, 11vh), 5rem)", rule)

    def _set_code(self, code: str) -> None:
        with self.school._lock:
            self.school.conn.execute(
                "UPDATE live_class_sessions SET session_code = ? WHERE id = ?",
                (code, int(self.live["id"])),
            )
            self.school.conn.commit()


def load_tests(
    loader: unittest.TestLoader, _tests: Any, _pattern: Any
) -> unittest.TestSuite:
    """Run this file's tests only, not the inherited auth ones."""
    suite = unittest.TestSuite()
    suite.addTests(loader.loadTestsFromTestCase(SessionCodeUnitTests))
    names = [
        n for n, v in vars(SessionCodeJoinTests).items()
        if n.startswith("test_") and callable(v)
    ]
    suite.addTests(SessionCodeJoinTests(n) for n in sorted(names))
    return suite


if __name__ == "__main__":
    unittest.main()
