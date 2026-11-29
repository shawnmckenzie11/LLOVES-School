#!/usr/bin/env python3
"""scripts/shoot.py stays on loopback and never opens the live alc site."""

from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path
from unittest import mock

_PATH = Path(__file__).resolve().parents[1] / "scripts" / "shoot.py"
_SPEC = importlib.util.spec_from_file_location("lloves_shoot", _PATH)
assert _SPEC is not None and _SPEC.loader is not None
shoot = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(shoot)


class ShootGuardTests(unittest.TestCase):
    """URL guard for the headless screenshot helper."""

    def test_loopback_is_allowed(self) -> None:
        """127.0.0.1 and localhost pass the guard."""
        self.assertTrue(shoot.assert_loopback("http://127.0.0.1:8787/staff").endswith("/staff"))
        self.assertIn("localhost", shoot.assert_loopback("http://localhost:8787/"))

    def test_live_alc_is_refused(self) -> None:
        """The public LMS host is not a screenshot target."""
        with self.assertRaises(SystemExit):
            shoot.assert_loopback("https://alc.mckenzian.com/staff/class/1?tab=lesson-slides")

    def test_slug_keeps_the_lesson_slides_tab(self) -> None:
        """A query string is part of the filename slug."""
        slug = shoot.slug_for("http://127.0.0.1:8787/staff/class/1?tab=lesson-slides")
        self.assertIn("lesson-slides", slug)
        self.assertNotIn("/", slug)


    def test_prepare_mck547_refuses_data_volume_before_delete(self) -> None:
        """A /data path exits before any sqlite write."""
        calls: list[object] = []

        def forbidden(*args, **kwargs):
            calls.append(args[0] if args else kwargs)
            raise AssertionError("sqlite connect must not run for a production path")

        with mock.patch.object(shoot.sqlite3, "connect", side_effect=forbidden):
            with self.assertRaises(SystemExit) as ctx:
                shoot.prepare_mck547(Path("/data/lloves.sqlite"))
        self.assertEqual(calls, [])
        self.assertIn("production volume", str(ctx.exception))
        self.assertIn("Nothing was written", str(ctx.exception))

    def test_seed_demo_refuses_data_volume(self) -> None:
        """The local-dev seed also refuses a /data database."""
        with mock.patch.dict("os.environ", {"LLOVES_DB": "/data/lloves.sqlite"}, clear=False):
            with mock.patch.object(shoot.subprocess, "run") as run:
                with self.assertRaises(SystemExit) as ctx:
                    shoot.seed_demo()
        run.assert_not_called()
        self.assertIn("production volume", str(ctx.exception))

    def test_fresh_state_path_is_not_fixed_tmp(self) -> None:
        """Default session file is a unique tempfile, not a shared /tmp name."""
        first = shoot.fresh_state_path()
        second = shoot.fresh_state_path()
        self.assertNotEqual(first, second)
        self.assertNotEqual(first.name, "lloves-shawn-state.json")
        first.unlink(missing_ok=True)
        second.unlink(missing_ok=True)


if __name__ == "__main__":
    unittest.main()
