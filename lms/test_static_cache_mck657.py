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
SHA = "0123456789abcdef0123456789abcdef01234567"


class StaticCacheTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        env = mock.patch.dict(os.environ, {"GH_SHA": SHA, "SENTRY_RELEASE": ""})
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
        self.assertEqual(self.version, SHA)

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


class StaticVersionUniquenessTests(unittest.TestCase):
    """Long cache only when the version is a full commit SHA or the file digest."""

    def cache_control(self, env: dict[str, str], query_version: str | None = None) -> tuple[str, str]:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        with mock.patch.dict(os.environ, env):
            app = create_app(db_path=root / "t.sqlite", data_dir=root, testing=True, live_database_url="")
            version = sentry_wire.static_asset_version()
            v = version if query_version is None else query_version
            rv = app.test_client().get(f"/static/lloves.css?v={v}")
        self.assertEqual(rv.status_code, 200)
        return version, rv.headers.get("Cache-Control", "")

    def test_full_commit_sha_gets_long_cache(self) -> None:
        version, cc = self.cache_control({"GH_SHA": SHA, "SENTRY_RELEASE": ""})
        self.assertEqual(version, SHA)
        self.assertEqual(cc, LONG)

    def test_file_digest_gets_long_cache(self) -> None:
        version, cc = self.cache_control({"GH_SHA": "", "SENTRY_RELEASE": ""})
        self.assertRegex(version, r"^[0-9a-f]{12}$")
        self.assertEqual(cc, LONG)

    def test_dev_release_stays_no_cache(self) -> None:
        version, cc = self.cache_control({"GH_SHA": "dev", "SENTRY_RELEASE": ""})
        self.assertEqual(version, "dev")
        self.assertEqual(cc, "no-cache")

    def test_short_sha_stays_no_cache(self) -> None:
        _, cc = self.cache_control({"GH_SHA": "0123456", "SENTRY_RELEASE": ""})
        self.assertEqual(cc, "no-cache")

    def test_version_must_match_exactly(self) -> None:
        _, cc = self.cache_control({"GH_SHA": SHA, "SENTRY_RELEASE": ""}, query_version=f"{SHA}%20")
        self.assertEqual(cc, "no-cache")


class PermanentSessionStaticTests(unittest.TestCase):
    """A permanent staff session must not put Set-Cookie or Vary: Cookie on /static/*."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        env = mock.patch.dict(os.environ, {"GH_SHA": SHA, "SENTRY_RELEASE": ""})
        env.start()
        self.addCleanup(env.stop)
        app = create_app(db_path=root / "t.sqlite", data_dir=root, testing=True, live_database_url="")
        self.client = app.test_client()
        with self.client.session_transaction() as sess:
            sess["logged_in"] = True
            sess["role"] = "teacher"
            sess.permanent = True

    def test_static_does_not_resend_the_session_cookie(self) -> None:
        for path in (f"/static/lloves.css?v={SHA}", "/static/lloves.css", "/static/student-portal.js"):
            rv = self.client.get(path)
            self.assertEqual(rv.status_code, 200, path)
            self.assertEqual(rv.headers.getlist("Set-Cookie"), [], path)
            self.assertNotIn("Cookie", rv.headers.get("Vary", ""), path)
        versioned = self.client.get(f"/static/lloves.css?v={SHA}")
        self.assertEqual(versioned.headers.get("Cache-Control"), LONG)

    def test_page_still_refreshes_the_session_cookie(self) -> None:
        rv = self.client.get("/")
        self.assertEqual(rv.status_code, 200)
        self.assertTrue(any(c.startswith("session=") for c in rv.headers.getlist("Set-Cookie")))
        self.assertIn("Cookie", rv.headers.get("Vary", ""))


IMPORT_RE = re.compile(
    r"""(?:^|[\s;{(])(?:import|export)\s[^;'"]*?from\s*['"]([^'"]+)['"]"""
    r"""|import\s*\(\s*['"]([^'"]+)['"]\s*\)"""
    r"""|(?:^|[\s;])import\s*['"]([^'"]+)['"]""",
    re.M,
)
TAG_RE = re.compile(r"""<script([^>]*)\ssrc=["'](/static/[^"'?]+\.js)(\?v=[^"']*)?["']""")
INCLUDE_RE = re.compile(r"""{%-?\s*(?:include|import|from)\s+["']([^"']+)["']""")


def _norm(path: str) -> str:
    parts: list[str] = []
    for seg in path.split("/"):
        if seg == "..":
            if parts:
                parts.pop()
        elif seg not in ("", "."):
            parts.append(seg)
    return "/".join(parts)


class ModuleGraph:
    """Static ES module imports under lms/static, resolved to paths under /static/."""

    def __init__(self) -> None:
        self.deps: dict[str, list[str]] = {}
        static = LMS_DIR / "static"
        for path in static.rglob("*.js"):
            if "vendor" in path.parts:
                continue
            specs = [next(g for g in m.groups() if g) for m in IMPORT_RE.finditer(path.read_text(errors="ignore"))]
            self.deps[str(path.relative_to(static))] = specs

    def resolve(self, frm: str, spec: str) -> str | None:
        spec = spec.split("?")[0]
        if spec.startswith("/static/"):
            return _norm(spec[len("/static/"):])
        if spec.startswith("."):
            return _norm(str(Path(frm).parent / spec))
        return None

    def closure(self, entry: str) -> set[str]:
        seen: set[str] = set()
        todo = [entry]
        while todo:
            f = todo.pop()
            for spec in self.deps.get(f, []):
                r = self.resolve(f, spec)
                if r is not None and r not in seen:
                    seen.add(r)
                    todo.append(r)
        return seen


class VersionedModuleDuplicateTests(unittest.TestCase):
    """A module tagged with ?v= must not also be imported without ?v= on the same page.

    The browser treats the two URLs as different modules and loads the file twice.
    """

    def template_source(self, name: str, depth: int = 0) -> str:
        path = LMS_DIR / "templates" / name
        if not path.exists() or depth > 6:
            return ""
        src = path.read_text()
        return src + "".join(self.template_source(m.group(1), depth + 1) for m in INCLUDE_RE.finditer(src))

    def duplicates(self, src: str, graph: ModuleGraph) -> list[str]:
        tags = [(m.group(2)[len("/static/"):], bool(m.group(3))) for m in TAG_RE.finditer(src)]
        tagged = {name for name, versioned in tags if versioned}
        imported: set[str] = set()
        for name, _ in tags:
            imported |= graph.closure(name)
        for m in IMPORT_RE.finditer(src):
            spec = next(g for g in m.groups() if g)
            if spec.startswith("/static/"):
                resolved = _norm(spec[len("/static/"):].split("?")[0])
                imported.add(resolved)
                imported |= graph.closure(resolved)
        return sorted(tagged & imported)

    def test_no_page_loads_a_versioned_module_twice(self) -> None:
        graph = ModuleGraph()
        self.assertIn("staff_attendance.js", graph.closure("staff_attendance_take.js"))
        self.assertIn("formative_live_board.js", graph.closure("staff_ap.js"))
        checked = 0
        problems = {}
        for path in sorted((LMS_DIR / "templates").rglob("*.html")):
            name = str(path.relative_to(LMS_DIR / "templates"))
            src = self.template_source(name)
            if not TAG_RE.search(src):
                continue
            checked += 1
            bad = self.duplicates(src, graph)
            if bad:
                problems[name] = bad
        self.assertGreater(checked, 10)
        self.assertEqual(problems, {})

    def test_check_catches_a_versioned_tag_that_is_also_imported(self) -> None:
        graph = ModuleGraph()
        src = (
            '<script type="module" src="/static/staff_attendance_take.js?v=x"></script>'
            '<script type="module" src="/static/staff_attendance.js?v=x"></script>'
        )
        self.assertEqual(self.duplicates(src, graph), ["staff_attendance.js"])


if __name__ == "__main__":
    unittest.main()
