#!/usr/bin/env python3
"""MCK-657: versioned JS/CSS may be cached; every other static request stays no-cache."""

from __future__ import annotations

import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

LMS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(LMS_DIR))

os.environ.setdefault("ALLOW_DEV_VERIFICATION_CODE", "1")

import sentry_wire  # noqa: E402
from app import create_app  # noqa: E402

LONG = "public, max-age=31536000, immutable"


class StaticCacheTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        env = mock.patch.dict(os.environ, {"GH_SHA": "abc1234def", "SENTRY_RELEASE": ""})
        env.start()
        self.addCleanup(env.stop)
        self.app = create_app(db_path=root / "t.sqlite", data_dir=root, testing=True, live_database_url="")
        self.client = self.app.test_client()
        self.version = sentry_wire.static_asset_version()

    def cc(self, path: str) -> str:
        rv = self.client.get(path)
        self.assertEqual(rv.status_code, 200, path)
        return rv.headers.get("Cache-Control", "")

    def test_version_is_the_release(self) -> None:
        self.assertEqual(self.version, "abc1234def")

    def test_versioned_js_and_css_get_long_cache(self) -> None:
        self.assertEqual(self.cc(f"/static/student-portal.js?v={self.version}"), LONG)
        self.assertEqual(self.cc(f"/static/lloves.css?v={self.version}"), LONG)

    def test_unversioned_stays_no_cache(self) -> None:
        self.assertEqual(self.cc("/static/student-portal.js"), "no-cache")
        self.assertEqual(self.cc("/static/live_whiteboard.js"), "no-cache")
        self.assertEqual(self.cc("/static/lloves.css?v="), "no-cache")

    def test_mismatched_version_stays_no_cache(self) -> None:
        self.assertEqual(self.cc("/static/student-portal.js?v=oldrelease"), "no-cache")
        self.assertEqual(self.cc(f"/static/lloves.css?v={self.version}x"), "no-cache")

    def test_versioned_non_js_css_stays_no_cache(self) -> None:
        self.assertEqual(self.cc(f"/static/mood/ok.svg?v={self.version}"), "no-cache")

    def test_template_urls_carry_the_version(self) -> None:
        html = self.client.get("/").get_data(as_text=True)
        refs = re.findall(r'(?:src|href)="(/static/[^"]+\.(?:js|css)[^"]*)"', html)
        self.assertTrue(refs, "landing page loads no static JS/CSS")
        for ref in refs:
            self.assertTrue(ref.endswith(f"?v={self.version}"), ref)

    def test_fallback_version_is_not_empty(self) -> None:
        with mock.patch.dict(os.environ, {"GH_SHA": "", "SENTRY_RELEASE": ""}):
            self.assertTrue(sentry_wire.static_asset_version())


class StaticVaryTests(unittest.TestCase):
    """With Sentry active, request tagging must not make static responses vary on Cookie."""

    def test_static_has_no_vary_cookie_when_sentry_is_active(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        with mock.patch.dict(os.environ, {"SENTRY_DSN": "https://public@localhost:9/1"}):
            app = create_app(db_path=root / "t.sqlite", data_dir=root, testing=False, live_database_url="")
        import sentry_sdk

        if not sentry_sdk.get_client().is_active():
            self.skipTest("sentry-sdk did not start")
        self.addCleanup(sentry_sdk.get_client().close)
        client = app.test_client()
        static = client.get("/static/lloves.css")
        self.assertEqual(static.status_code, 200)
        self.assertNotIn("Cookie", static.headers.get("Vary", ""))
        self.assertIn("Cookie", client.get("/").headers.get("Vary", ""))


if __name__ == "__main__":
    unittest.main()
