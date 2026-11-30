"""MCK-572: bank MC graphs render inline on student cards at display time."""

from __future__ import annotations

import json
import os
import re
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

os.environ.pop("GOOGLE_CLIENT_ID", None)
os.environ.setdefault("ALLOW_DEV_VERIFICATION_CODE", "1")

from curriculum_bank_images import (  # noqa: E402
    _safe_stem_img_tag,
    describe_question_images,
    prepare_student_question_images,
)

_M6_SEED = LMS_DIR / "seeds" / "mcf3m_m567_banks" / "M6.json"
_M6_SMART_ID = "g4a8958e4413fffac40fc8bea6e011764"
_IMG_RE = re.compile(r"<img\b", re.IGNORECASE)
_SHOOT = REPO_ROOT / "scripts" / "shoot.py"
_OFFSITE = "https://evil.example/not-a-bank.png"


def _m6_graph_item() -> dict:
    """Return one committed M6 cartridge graph MC from the seed bank."""
    items = json.loads(_M6_SEED.read_text(encoding="utf-8"))["items"]
    return next(item for item in items if item.get("smart_id") == _M6_SMART_ID)


def _img_count(payload: dict) -> int:
    """Count ``<img>`` tags across student stem HTML fields."""
    total = 0
    for key in ("stem_html", "text_html"):
        total += len(_IMG_RE.findall(str(payload.get(key) or "")))
    return total


class Mck572StemFigureTests(unittest.TestCase):
    """Orphan bank figures inject into stem HTML once, with no gallery duplicate."""

    def test_m6_cartridge_graph_injects_one_img_at_placeholder(self) -> None:
        """The M6 amplitude item keeps exactly one stem ``<img>``."""
        original = _m6_graph_item()
        snapshot = json.dumps(original)
        staff, missing = describe_question_images("MCF3M", 6, original)
        student, _ = prepare_student_question_images("MCF3M", 6, original)
        self.assertEqual(json.dumps(original), snapshot)
        self.assertEqual(missing, [])
        self.assertEqual(_img_count(staff), 0)
        self.assertTrue(str(staff.get("image_url") or staff.get("image_urls") or ""))
        self.assertEqual(_img_count(student), 1)
        self.assertIn("live-question-stem-figure", str(student.get("stem_html") or ""))
        self.assertNotIn("<strong></strong>", student.get("stem_html") or "")
        urls = student.get("image_urls")
        self.assertIsInstance(urls, list)
        self.assertTrue(str(urls[0] if urls else "").startswith("/curriculum-bank-images/"))

    def test_stem_without_placeholder_appends_one_img(self) -> None:
        """When the empty ``<strong>`` is absent, the figure lands after the stem."""
        item = _m6_graph_item()
        item = dict(item)
        item["stem_html"] = (
            "<div><p>Consider the graph below:</p><p>The amplitude is:</p></div>"
        )
        student, missing = prepare_student_question_images("MCF3M", 6, item)
        self.assertEqual(missing, [])
        self.assertEqual(_img_count(student), 1)
        self.assertIn("live-question-stem-figure", student["stem_html"])
        self.assertTrue(student.get("image_urls"))

    def test_student_payload_keeps_image_urls_after_stem_inline(self) -> None:
        """Student copy retains image_urls for prefetch after inline stem injection."""
        original = _m6_graph_item()
        staff, _ = describe_question_images("MCF3M", 6, original)
        student, _ = prepare_student_question_images("MCF3M", 6, original)
        self.assertEqual(_img_count(student), 1)
        self.assertEqual(student.get("image_urls"), staff.get("image_urls"))
        self.assertEqual(student.get("image_url"), staff.get("image_url"))

    def test_hostile_url_is_not_injected(self) -> None:
        """Off-site ``image_url`` values stay refused and never appear in stem HTML."""
        item = _m6_graph_item()
        item = dict(item)
        item["image_paths"] = []
        item["image_urls"] = [_OFFSITE]
        item["image_url"] = _OFFSITE
        staff, missing = describe_question_images("MCF3M", 6, item)
        student, _ = prepare_student_question_images("MCF3M", 6, item)
        self.assertEqual(_img_count(student), 0)
        self.assertIn(
            (_OFFSITE, "off-site image link refused"),
            {(row["ref"], row["reason"]) for row in missing},
        )
        self.assertEqual(_safe_stem_img_tag(_OFFSITE), "")
        self.assertEqual(_safe_stem_img_tag(_OFFSITE, alt='"><script>'), "")
        for key in ("stem_html", "text_html"):
            stem = str(student.get(key) or "")
            self.assertNotIn(_OFFSITE, stem)
            self.assertNotIn("<script>", stem)

    def test_traversal_static_urls_never_inject(self) -> None:
        """Raw ``/static`` paths with traversal never reach stem HTML."""
        base = _m6_graph_item()
        placeholders = (
            "/static/../secrets.png",
            "/static/../../etc/passwd",
            "/static/%2e%2e/secrets.png",
        )
        for attack in placeholders:
            with self.subTest(attack=attack):
                item = dict(base)
                item["image_paths"] = []
                item["image_urls"] = [attack]
                item["image_url"] = attack
                shown, _missing = prepare_student_question_images("MCF3M", 6, item)
                self.assertEqual(_img_count(shown), 0)
                self.assertEqual(_safe_stem_img_tag(attack), "")
                self.assertNotIn(attack, str(shown.get("stem_html") or ""))
                self.assertNotIn("secrets.png", str(shown.get("stem_html") or ""))



    def test_malformed_percent_encoding_skips_without_raising(self) -> None:
        """Invalid percent bytes in a static URL are skipped, not propagated."""
        bad = "/static/a%ffb.png"
        item = dict(_m6_graph_item())
        item["image_paths"] = []
        item["image_urls"] = [bad]
        item["image_url"] = bad
        shown, _missing = describe_question_images("MCF3M", 6, item)
        self.assertEqual(_img_count(shown), 0)
        self.assertEqual(_safe_stem_img_tag(bad), "")
        self.assertNotIn("%ffb", str(shown.get("stem_html") or ""))

    def test_staff_bank_row_keeps_gallery_without_inline_stem(self) -> None:
        """Teacher bank search still exposes image_urls and no inline stem img."""
        original = _m6_graph_item()
        staff, _missing = describe_question_images("MCF3M", 6, original)
        self.assertEqual(_img_count(staff), 0)
        urls = staff.get("image_urls")
        self.assertIsInstance(urls, list)
        self.assertTrue(str(urls[0] if urls else "").startswith("/curriculum-bank-images/"))

    def test_malformed_percent_sequences_reject_direct_safe_tag(self) -> None:
        """Invalid and double-encoded percent sequences never build a tag."""
        for bad in (
            "/static/a%ffb.png",
            "/static/%252e%252e/secrets.png",
            "/curriculum-bank-images/MCF3M/cartridge/%zz.jpg",
        ):
            with self.subTest(bad=bad):
                self.assertEqual(_safe_stem_img_tag(bad), "")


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


@unittest.skipUnless(_shoot_ready(), "Chrome and Playwright are required for shoot mck572")
class Mck572PhoneViewportTests(unittest.TestCase):
    """Headless phone card keeps a visible figure region at 390x844."""

    def test_phone_figure_box_has_non_zero_height(self) -> None:
        """The shared shoot scenario paints a non-zero inline stem figure on phone."""
        out = Path(tempfile.mkdtemp(prefix="mck572-shoot-"))
        try:
            env = {**os.environ, "ALLOW_DEV_VERIFICATION_CODE": "1"}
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
                    "mck572",
                ],
                cwd=str(REPO_ROOT),
                env=env,
                capture_output=True,
                text=True,
                timeout=180,
                check=False,
            )
            self.assertEqual(
                result.returncode,
                0,
                result.stderr or result.stdout or "shoot mck572 failed",
            )
            after = out / "mck572-student-phone-after.png"
            self.assertTrue(after.is_file(), "after screenshot missing")
            before = out / "mck572-student-phone-before.png"
            self.assertTrue(before.is_file(), "before screenshot missing")
        finally:
            shutil.rmtree(out, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
