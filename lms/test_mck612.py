#!/usr/bin/env python3
"""MCK-612: highlight-only text formatting on whiteboard labels."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

LMS_DIR = Path(__file__).resolve().parent
REPO_ROOT = LMS_DIR.parent
sys.path.insert(0, str(LMS_DIR))
sys.path.insert(0, str(REPO_ROOT))

_SHOOT = REPO_ROOT / "scripts" / "shoot.py"


def _shoot_ready() -> bool:
    """True when headless shoot prerequisites exist on this machine."""
    if not _SHOOT.is_file():
        return False
    chrome = shutil.which("google-chrome") or shutil.which("chromium")
    if not chrome:
        return False
    try:
        import playwright.sync_api  # noqa: F401
    except ImportError:
        node = shutil.which("node")
        node_path = os.environ.get("LLOVES_E2E_NODE_PATH", "").strip()
        if not (node and node_path):
            return False
        probe = subprocess.run(
            ["node", "-e", "require.resolve('playwright-core')"],
            env={**os.environ, "NODE_PATH": node_path},
            capture_output=True,
            check=False,
        )
        return probe.returncode == 0
    return True


@unittest.skipUnless(_shoot_ready(), "Chrome and Playwright are required for shoot mck612")
class Mck612HighlightFormatShootTests(unittest.TestCase):
    """Headless desktop and phone capture mixed highlight runs on a board tile."""

    def test_highlight_runs_paint_desktop_and_phone(self) -> None:
        """The shared shoot script saves desktop and phone board screenshots."""
        out = Path(tempfile.mkdtemp(prefix="mck612-shoot-"))
        try:
            env = {**os.environ, "ALLOW_DEV_VERIFICATION_CODE": "1", "LOCAL_DEV_LOGIN": "1"}
            node_path = os.environ.get("LLOVES_E2E_NODE_PATH", "").strip()
            if node_path:
                env["NODE_PATH"] = node_path
            result = subprocess.run(
                [
                    sys.executable,
                    str(_SHOOT),
                    "--base",
                    "http://127.0.0.1:8787",
                    "--out",
                    str(out),
                    "--scenario",
                    "mck612",
                ],
                cwd=str(REPO_ROOT),
                env=env,
                capture_output=True,
                text=True,
                timeout=240,
                check=False,
            )
            self.assertEqual(
                result.returncode,
                0,
                result.stderr or result.stdout or "shoot mck612 failed",
            )
            desktop = out / "mck612-text-format-desktop.png"
            phone = out / "mck612-text-format-phone.png"
            self.assertTrue(desktop.is_file(), "desktop screenshot missing")
            self.assertTrue(phone.is_file(), "phone screenshot missing")
        finally:
            shutil.rmtree(out, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()