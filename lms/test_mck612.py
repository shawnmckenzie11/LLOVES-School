#!/usr/bin/env python3
"""MCK-612: highlight-only text formatting on whiteboard labels."""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys
import tempfile
import threading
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


def _configured_shoot_base() -> str | None:
    """Return an explicit loopback base URL from the environment, if set."""
    raw = (os.environ.get("SHOOT_BASE") or os.environ.get("LMS_SHOOT_BASE") or "").strip()
    if not raw:
        return None
    if "://" not in raw:
        raw = f"http://{raw}"
    return raw.rstrip("/")


@unittest.skipUnless(_shoot_ready(), "Chrome and Playwright are required for shoot mck612")
class Mck612HighlightFormatShootTests(unittest.TestCase):
    """Headless capture mixed highlight runs on teacher and student boards."""

    def setUp(self) -> None:
        """Start a throwaway LMS unless ``SHOOT_BASE`` already points at one."""
        logging.disable(logging.WARNING)
        self._tmpdir = tempfile.TemporaryDirectory(prefix="mck612-lms-")
        root = Path(self._tmpdir.name)
        self.db_path = root / "lloves.sqlite"
        self.data_dir = root / "data"
        self.data_dir.mkdir(parents=True, exist_ok=True)
        os.environ["ALLOW_DEV_VERIFICATION_CODE"] = "1"
        os.environ["LOCAL_DEV_LOGIN"] = "1"
        os.environ["LLOVES_DB"] = str(self.db_path)
        from app import create_app
        from local_dev_seed import seed_local_dev_school

        self.app = create_app(
            db_path=self.db_path, data_dir=self.data_dir, testing=True
        )
        seed_local_dev_school(self.app.config["SCHOOL_DB"])
        explicit = _configured_shoot_base()
        if explicit:
            self.base = explicit
            self.server = None
            return
        from werkzeug.serving import make_server

        self.server = make_server("127.0.0.1", 0, self.app, threaded=True)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.server.server_port}"

    def tearDown(self) -> None:
        """Stop the embedded dev server and remove temp storage."""
        try:
            if getattr(self, "server", None) is not None:
                self.server.shutdown()
                self.server.server_close()
            if getattr(self, "app", None) is not None:
                self.app.config["SCHOOL_DB"].close()
        finally:
            logging.disable(logging.NOTSET)
            self._tmpdir.cleanup()

    def test_highlight_runs_paint_desktop_and_phone(self) -> None:
        """The shared shoot script saves teacher and student board screenshots."""
        out = Path(tempfile.mkdtemp(prefix="mck612-shoot-"))
        try:
            env = {
                **os.environ,
                "ALLOW_DEV_VERIFICATION_CODE": "1",
                "LOCAL_DEV_LOGIN": "1",
                "LLOVES_DB": str(self.db_path),
            }
            node_path = os.environ.get("LLOVES_E2E_NODE_PATH", "").strip()
            if node_path:
                env["NODE_PATH"] = node_path
            result = subprocess.run(
                [
                    sys.executable,
                    str(_SHOOT),
                    "--base",
                    self.base,
                    "--out",
                    str(out),
                    "--scenario",
                    "mck612",
                ],
                cwd=str(REPO_ROOT),
                env=env,
                capture_output=True,
                text=True,
                timeout=300,
                check=False,
            )
            self.assertEqual(
                result.returncode,
                0,
                result.stderr or result.stdout or "shoot mck612 failed",
            )
            teacher = out / "mck612-text-format-teacher-desktop.png"
            desktop = out / "mck612-text-format-desktop.png"
            phone = out / "mck612-text-format-phone.png"
            self.assertTrue(teacher.is_file(), "teacher screenshot missing")
            self.assertTrue(desktop.is_file(), "desktop screenshot missing")
            self.assertTrue(phone.is_file(), "phone screenshot missing")
        finally:
            shutil.rmtree(out, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()