#!/usr/bin/env python3
"""Headless screenshots of the local LMS.

Logs in once as the seeded teacher Shawn, saves Playwright storageState,
and reuses that file for every URL. Widths default to a phone (390) and a
desktop (1280). Any host that is not loopback is refused, so this never
opens the live alc site.

Examples:
    LOCAL_DEV_LOGIN=1 python3 scripts/shoot.py --seed \\
        --url http://127.0.0.1:8787/staff/class/1?tab=lesson-slides \\
        --widths 390,1280 --out /opt/cursor/artifacts

    python3 scripts/shoot.py --scenario catchup \\
        --base http://127.0.0.1:8787 --out /opt/cursor/artifacts
"""

from __future__ import annotations

import argparse
import functools
import inspect
import json
import os
import sqlite3
import uuid
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
LMS_DIR = ROOT / "lms"
DEFAULT_DB = LMS_DIR / "data" / "lloves.sqlite"
DEFAULT_BASE = "http://127.0.0.1:8787"
LOOPBACK = frozenset({"127.0.0.1", "localhost", "::1"})
SHAWN_EMAIL = "shawnmckenzie11.sm@gmail.com"
CHROME = os.environ.get("CHROME_PATH", "/usr/local/bin/google-chrome")


def assert_loopback(url: str) -> str:
    """Return ``url`` when its host is loopback.

    Args:
        url: Absolute http(s) URL.

    Raises:
        SystemExit: The host is missing or not loopback.
    """
    host = (urllib.parse.urlparse(url).hostname or "").lower()
    if host not in LOOPBACK:
        raise SystemExit(f"Refusing non-local URL: {url}")
    return url


def db_path() -> Path:
    """Sqlite file the local LMS is using."""
    return Path(os.environ.get("LLOVES_DB") or DEFAULT_DB)



def assert_local_screenshot_db(path: Path) -> Path:
    """Refuse a production database before any screenshot seed writes.

    Uses ``production_reason`` from the MCK-542 script: Fly, production
    Flask, or a path on ``/data`` are refused. Nothing is opened or written.

    Args:
        path: Sqlite path the caller is about to write.

    Returns:
        The same path when it is local.

    Raises:
        SystemExit: The path or environment looks like production.
    """
    scripts_dir = str(ROOT / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    from mck542_recompute_attendance import production_reason

    reason = production_reason(Path(path))
    if reason:
        raise SystemExit(
            f"Refusing screenshot seed ({reason}). Nothing was written."
        )
    return Path(path)


def _local_db_only(fn):
    """Wrap a prepare_* function so it checks the database path first."""

    @functools.wraps(fn)
    def wrapped(*args, **kwargs):
        bound = inspect.signature(fn).bind(*args, **kwargs)
        bound.apply_defaults()
        assert_local_screenshot_db(Path(bound.arguments["path"]))
        return fn(*args, **kwargs)

    return wrapped


def _guard_screenshot_prepares() -> None:
    """Wrap every prepare_* that takes a path, once, at import."""
    for name, fn in list(globals().items()):
        if not name.startswith("prepare_") or not callable(fn):
            continue
        if getattr(fn, "_local_db_guarded", False):
            continue
        if "path" not in inspect.signature(fn).parameters:
            continue
        guarded = _local_db_only(fn)
        guarded._local_db_guarded = True  # type: ignore[attr-defined]
        globals()[name] = guarded


def seed_demo() -> None:
    """Run the idempotent local-dev seed against the local sqlite.

    Requires ``LOCAL_DEV_LOGIN``. Does not talk to Fly or alc.
    """
    assert_local_screenshot_db(db_path())
    env = os.environ.copy()
    env["LOCAL_DEV_LOGIN"] = "1"
    script = LMS_DIR / "local_dev_seed.py"
    subprocess.run([sys.executable, str(script)], cwd=str(ROOT), env=env, check=True)


def staff_shawn_email(path: Path) -> str:
    """Email of the staff user whose display name is Shawn.

    The IT picker account is also named Shawn. This returns the staff row.

    Args:
        path: LMS sqlite path.

    Raises:
        SystemExit: Shawn the teacher is not in the database.
    """
    con = sqlite3.connect(path)
    try:
        row = con.execute(
            """
            SELECT email FROM users
            WHERE role = 'staff' AND display_name = 'Shawn'
            ORDER BY CASE email WHEN ? THEN 0 ELSE 1 END, id
            LIMIT 1
            """,
            (SHAWN_EMAIL,),
        ).fetchone()
    finally:
        con.close()
    if row is None:
        raise SystemExit("No staff user named Shawn. Run with --seed first.")
    return str(row[0])


def shawn_class_id(path: Path) -> int:
    """Class id owned by staff Shawn.

    Args:
        path: LMS sqlite path.

    Raises:
        SystemExit: Shawn has no class.
    """
    con = sqlite3.connect(path)
    try:
        row = con.execute(
            """
            SELECT c.id FROM classes c
            JOIN users u ON u.id = c.teacher_user_id
            WHERE u.email = ?
            ORDER BY c.id
            LIMIT 1
            """,
            (staff_shawn_email(path),),
        ).fetchone()
    finally:
        con.close()
    if row is None:
        raise SystemExit("Shawn has no class. Run with --seed first.")
    return int(row[0])


def _ensure_demo_deck(con: sqlite3.Connection, class_id: int) -> None:
    """Insert one Module 1 Class C1 deck so the card sits under a deck list."""
    found = con.execute(
        """
        SELECT 1 FROM lesson_slide_decks
        WHERE class_id = ? AND module_number = 1 AND live_index = 1
        """,
        (class_id,),
    ).fetchone()
    if found is not None:
        return
    stamp = "2026-10-01T12:00:00"
    con.execute(
        """
        INSERT INTO lesson_slide_decks (
            class_id, module_number, live_index, presentation_id,
            presentation_url, created_at, updated_at
        ) VALUES (?, 1, 1, 'local-demo-m1c1', ?, ?, ?)
        """,
        (class_id, "/staff/class/%s?tab=lesson-slides" % class_id, stamp, stamp),
    )


def prepare_catchup(path: Path, mode: str) -> int:
    """Reset Shawn's catch-up links for an empty or mixed screenshot.

    Args:
        path: LMS sqlite path.
        mode: ``empty`` (grey C1–C4) or ``mixed`` (open, closed, earlier runs).

    Returns:
        Class id that was updated.

    Raises:
        SystemExit: ``mode`` is not empty or mixed.
    """
    if mode not in {"empty", "mixed"}:
        raise SystemExit(f"Unknown catch-up prepare mode: {mode}")
    class_id = shawn_class_id(path)
    con = sqlite3.connect(path)
    try:
        _ensure_demo_deck(con, class_id)
        con.execute("DELETE FROM catchup_links WHERE class_id = ?", (class_id,))
        con.execute("DELETE FROM lesson_slides_latest WHERE class_id = ?", (class_id,))
        if mode == "mixed":
            rows = [
                ("cu-new", "session:3:2026-10-13T09:00:00", "M1", "C1", 1, "2026-10-13T09:00:00", "AB12"),
                ("cu-c2", "session:4:2026-10-02T09:00:00", "M1", "C2", 0, "2026-10-02T09:00:00", "CD34"),
            ]
            sample_questions = json.dumps(
                [
                    {
                        "question_key": "item:q0",
                        "page": 1,
                        "stem": "Which expression is equivalent to $(x+2)^2$?",
                        "type": "mc",
                        "type_label": "Multiple choice",
                        "mode": "individual",
                        "weight": 1,
                        "in_catchup": True,
                    },
                    {
                        "question_key": "item:q1",
                        "page": 2,
                        "stem": "Order the team steps.",
                        "type": "rank",
                        "type_label": "Rank",
                        "mode": "group",
                        "weight": 0,
                        "in_catchup": False,
                    },
                ]
            )
            for token, run_key, module, slot, is_open, created, join_code in rows:
                con.execute(
                    """
                    INSERT INTO catchup_links (
                        token, class_id, run_key, live_module, live_slot, is_open,
                        created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (token, class_id, run_key, module, slot, is_open, created, created),
                )
                con.execute(
                    """
                    INSERT OR REPLACE INTO participation_runs (
                        class_id, run_key, is_real, auto_is_real, discarded
                    ) VALUES (?, ?, 1, 1, 0)
                    """,
                    (class_id, run_key),
                )
                con.execute(
                    """
                    INSERT OR REPLACE INTO lesson_slides_latest (
                        class_id, live_module, live_slot, run_key, session_code, ended_at,
                        presentation_url, questions_json, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        class_id,
                        module,
                        slot,
                        run_key,
                        join_code,
                        created,
                        f"/staff/class/{class_id}?tab=lesson-slides",
                        sample_questions,
                        created,
                    ),
                )
        con.commit()
    finally:
        con.close()
    return class_id


def fresh_state_path() -> Path:
    """Per-run Playwright storageState file (not a fixed shared /tmp path)."""
    fd, name = tempfile.mkstemp(prefix="lloves-shawn-state-", suffix=".json")
    os.close(fd)
    return Path(name)


def slug_for(url: str) -> str:
    """Filesystem slug for a screenshot URL."""
    parsed = urllib.parse.urlparse(url)
    raw = (parsed.path or "/").strip("/").replace("/", "-") or "home"
    if parsed.query:
        raw = f"{raw}-{parsed.query}"
    safe = "".join(ch if ch.isalnum() or ch in "-_" else "-" for ch in raw)
    return safe[:80]


def login_state(base: str, state_path: Path, *, teacher_email: str) -> None:
    """Sign in once as Shawn and write Playwright storageState.

    Args:
        base: Loopback origin, no path.
        state_path: Where to write the storageState JSON.
        teacher_email: Staff Shawn's email.
    """
    from playwright.sync_api import sync_playwright

    origin = assert_loopback(base if "://" in base else f"http://{base}")
    callback = assert_loopback(
        origin.rstrip("/")
        + "/auth/google/callback?"
        + urllib.parse.urlencode(
            {"portal": "staff", "email": teacher_email, "name": "Shawn"}
        )
    )
    state_path.parent.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as playwright:
        browser = _launch(playwright)
        context = browser.new_context(viewport={"width": 1280, "height": 900})
        page = context.new_page()
        page.goto(callback, wait_until="domcontentloaded")
        page.wait_for_url("**/staff**", timeout=15000)
        context.storage_state(path=str(state_path))
        browser.close()


def _launch(playwright: object):
    """Start headless Chrome already installed on the machine.

    Args:
        playwright: ``sync_playwright()`` handle.
    """
    chromium = playwright.chromium  # type: ignore[attr-defined]
    launch_args = {
        "headless": True,
        "args": ["--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu"],
    }
    chrome = Path(CHROME)
    if chrome.is_file():
        launch_args["executable_path"] = str(chrome)
    return chromium.launch(**launch_args)


def shoot_mck219(
    origin: str,
    state_path: Path,
    out_dir: Path,
    widths: list[int],
) -> list[Path]:
    """MCK-219: closed group rank on the teacher card with Score teams (no reveal).

    Runs ``shoot_mck219_prep.py``, lands on the lesson page, and screenshots the
    closed card (no projector reveal or podium).
    """
    import json
    import subprocess

    from playwright.sync_api import sync_playwright

    env = os.environ.copy()
    env["LOCAL_DEV_LOGIN"] = "1"
    env["PYTHONPATH"] = os.pathsep.join([str(ROOT), str(LMS_DIR)])
    env["SHOOT_BASE"] = origin if "://" in origin else f"http://{origin}"
    proc = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "shoot_mck219_prep.py")],
        capture_output=True,
        text=True,
        env=env,
        cwd=str(ROOT),
        check=False,
    )
    if proc.returncode != 0:
        raise SystemExit(proc.stderr or proc.stdout or "shoot_mck219_prep failed")
    lines = [line.strip() for line in proc.stdout.splitlines() if line.strip()]
    if len(lines) < 2:
        raise SystemExit(f"shoot_mck219_prep output missing metadata: {proc.stdout!r}")
    meta = json.loads(lines[1])
    item_id = int(meta["live_item_id"])
    url = str(meta.get("url") or lines[0])
    evidence = str(meta.get("evidence_text") or "")
    card_sel = f'.live-question-card.is-closed[data-live-item-id="{item_id}"]'
    score_sel = f'{card_sel} [data-rank-score-open="{item_id}"]'
    out_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    with sync_playwright() as playwright:
        browser = _launch(playwright)
        for width in widths:
            context = browser.new_context(
                storage_state=str(state_path),
                viewport={"width": int(width), "height": 900},
            )
            page = context.new_page()
            page.goto(url, wait_until="networkidle", timeout=60000)
            for _ in range(12):
                if page.locator(score_sel).count() > 0:
                    break
                if evidence and page.get_by_text(evidence).count() > 0:
                    break
                next_btn = page.locator("#live-stage-next")
                if next_btn.count() == 0 or next_btn.is_disabled():
                    break
                next_btn.click()
                page.wait_for_timeout(400)
            page.locator(score_sel).first.wait_for(state="visible", timeout=45000)
            if page.locator(f"{card_sel} .race-results").count() > 0:
                raise SystemExit("Teacher reveal UI still visible on closed rank card")
            card = page.locator(card_sel).first
            card.scroll_into_view_if_needed()
            dest = out_dir / f"mck219-teacher-score-teams-{width}.png"
            card.screenshot(path=str(dest))
            written.append(dest)
            context.close()
        browser.close()
    return written


def shoot_urls(
    urls: list[str],
    widths: list[int],
    *,
    state_path: Path,
    out_dir: Path,
    click: str = "",
    ready: str = "",
) -> list[Path]:
    """Screenshot each URL at each width, reusing ``state_path``.

    Args:
        urls: Absolute loopback URLs.
        widths: Viewport widths in pixels.
        state_path: storageState from :func:`login_state`.
        out_dir: Directory for PNG files.
        click: Optional CSS selector to click before the shot.
        ready: Optional CSS selector that must be visible first.

    Returns:
        PNG paths written.
    """
    from playwright.sync_api import sync_playwright

    out_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    with sync_playwright() as playwright:
        browser = _launch(playwright)
        for url in urls:
            assert_loopback(url)
            for width in widths:
                context = browser.new_context(
                    storage_state=str(state_path),
                    viewport={"width": int(width), "height": 900},
                )
                page = context.new_page()
                page.goto(url, wait_until="domcontentloaded")
                if ready:
                    page.locator(ready).first.wait_for(state="visible", timeout=30000)
                if click:
                    page.locator(click).first.click()
                name = f"{slug_for(url)}-{width}.png"
                dest = out_dir / name
                page.screenshot(path=str(dest), full_page=True)
                written.append(dest)
                context.close()
        browser.close()
    return written


def shoot_mck249(
    base: str,
    state_path: Path,
    out_dir: Path,
    db: Path,
    widths: list[int],
) -> list[Path]:
    """MCK-249 dashboard, primary tabs, More menu, and masked Roster & PINs.

    Refuses to write a shot when the page HTML contains a PIN slip or a
    roster PIN cell shows digits. The refusal does not print the page.

    Args:
        base: Loopback origin.
        state_path: Shawn storageState.
        out_dir: Directory for PNG files.
        db: LMS sqlite path, used to find Shawn's class.
        widths: Viewport widths. The spec shots are 1280.

    Returns:
        PNG paths written.
    """
    from playwright.sync_api import sync_playwright

    class_id = shawn_class_id(db)
    origin = assert_loopback(base if "://" in base else f"http://{base}").rstrip("/")
    course = f"{origin}/staff/class/{class_id}"
    shots = (
        ("mck-249-dashboard", f"{origin}/staff", ""),
        ("mck-249-course-landing", course, ""),
        ("mck-249-tabs", f"{course}?tab=gradebook", ""),
        ("mck-249-more", f"{course}?tab=gradebook", "summary.course-more-summary"),
        ("mck-249-more-syllabus", f"{course}?tab=syllabus", ""),
        ("mck-249-library", f"{course}?tab=library", ""),
        ("mck-249-library-pages", f"{course}?tab=pages", ""),
        ("mck-249-attendance", f"{course}?tab=ap&view=attendance", ""),
        ("mck-249-roster", f"{course}?tab=ap&view=roster", ""),
    )
    out_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    with sync_playwright() as playwright:
        browser = _launch(playwright)
        for label, url, click in shots:
            assert_loopback(url)
            for width in widths:
                context = browser.new_context(
                    storage_state=str(state_path),
                    viewport={"width": int(width), "height": 900},
                )
                page = context.new_page()
                page.goto(url, wait_until="domcontentloaded", timeout=60000)
                if label == "mck-249-course-landing":
                    page.locator("#course-tabs").wait_for(state="visible", timeout=15000)
                    page.locator(".staff-top-menu").wait_for(state="visible", timeout=15000)
                    page.locator(".topbar").wait_for(state="visible", timeout=15000)
                if "view=roster" in url:
                    page.locator(".ap-roster-table").wait_for(state="visible", timeout=30000)
                if click:
                    page.locator(click).first.click()
                    page.locator(".course-more-menu").wait_for(state="visible", timeout=5000)
                html = page.content()
                if "Your catch-up PIN:" in html:
                    context.close()
                    browser.close()
                    raise SystemExit("Refusing screenshot: page HTML contains a PIN slip")
                if page.locator(".ap-roster-pin").count():
                    for cell in page.locator(".ap-roster-pin").all_inner_texts():
                        if any(ch.isdigit() for ch in cell):
                            context.close()
                            browser.close()
                            raise SystemExit("Refusing screenshot: a PIN cell is unmasked")
                dest = out_dir / f"{label}-{width}.png"
                page.screenshot(path=str(dest), full_page=True)
                written.append(dest)
                context.close()
        browser.close()
    return written


def shoot_mck230(
    base: str,
    state_path: Path,
    out_dir: Path,
    db: Path,
    widths: list[int],
) -> list[Path]:
    """MCK-230: Participation tab with merged Individual/Group filters and fraction view."""
    from playwright.sync_api import sync_playwright

    class_id = shawn_class_id(db)
    origin = assert_loopback(base if "://" in base else f"http://{base}").rstrip("/")
    url = f"{origin}/staff/class/{class_id}?tab=ap&view=participation"
    out_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    with sync_playwright() as playwright:
        browser = _launch(playwright)
        for label, setup in (
            ("mck-230-participation-points", "points"),
            ("mck-230-participation-fraction", "fraction"),
        ):
            for width in widths:
                context = browser.new_context(
                    storage_state=str(state_path),
                    viewport={"width": int(width), "height": 900},
                )
                page = context.new_page()
                page.goto(url, wait_until="networkidle", timeout=60000)
                page.locator("#sheet").wait_for(state="visible", timeout=60000)
                page.locator("#ap-expand-all").wait_for(state="visible", timeout=60000)
                if setup == "fraction":
                    page.locator("[data-display='fraction']").click()
                page.wait_for_function(
                    "() => document.querySelector('.ap-mod-table tbody tr')",
                    timeout=60000,
                )
                dest = out_dir / f"{label}-{width}.png"
                page.screenshot(path=str(dest), full_page=True)
                written.append(dest)
                context.close()
        browser.close()
    return written


def shoot_mck220(
    base: str,
    state_path: Path,
    out_dir: Path,
    db: Path,
    widths: list[int],
) -> list[Path]:
    """MCK-220: Participation tab group grid + individual module columns."""
    from playwright.sync_api import sync_playwright

    class_id = shawn_class_id(db)
    origin = assert_loopback(base if "://" in base else f"http://{base}").rstrip("/")
    url = f"{origin}/staff/class/{class_id}?tab=ap&view=participation"
    out_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    with sync_playwright() as playwright:
        browser = _launch(playwright)
        for label, setup in (
            ("mck-220-participation-group", None),
            ("mck-220-participation-individual-level", "individual"),
        ):
            for width in widths:
                context = browser.new_context(
                    storage_state=str(state_path),
                    viewport={"width": int(width), "height": 900},
                )
                page = context.new_page()
                page.goto(url, wait_until="networkidle", timeout=60000)
                page.locator("#sheet").wait_for(state="visible", timeout=60000)
                if setup == "individual":
                    page.select_option("#ap-data-mode-select", "individual")
                    page.wait_for_function(
                        "() => document.querySelector('table.ap-module-grid th.ap-module-col')"
                        " && document.querySelector('.ap-module-mark')",
                        timeout=60000,
                    )
                    page.wait_for_function(
                        "() => document.body.innerText.includes('M3 (2)')",
                        timeout=60000,
                    )
                else:
                    page.wait_for_function(
                        "() => document.querySelector('.attendance-grid th.live-sub')",
                        timeout=60000,
                    )
                dest = out_dir / f"{label}-{width}.png"
                page.screenshot(path=str(dest), full_page=True)
                written.append(dest)
                context.close()
        browser.close()
    return written


def _ensure_real_participation_run_row(
    con: sqlite3.Connection, class_id: int, run_key: str, ended_at: str
) -> None:
    """Insert a real, undiscarded ``participation_runs`` row when the shoot seed lacks one."""
    exists = con.execute(
        "SELECT 1 FROM participation_runs WHERE class_id = ? AND run_key = ? LIMIT 1",
        (int(class_id), str(run_key)),
    ).fetchone()
    if exists is not None:
        return
    con.execute(
        """
        INSERT INTO participation_runs (
            class_id, run_key, is_real, auto_is_real, discarded, ended_at
        ) VALUES (?, ?, 1, 1, 0, ?)
        """,
        (int(class_id), str(run_key), ended_at),
    )


def prepare_mck207_pin_modal(path: Path) -> tuple[int, str, int]:
    """Ensure one open catch-up link and a student with default PIN (popup)."""
    class_id = shawn_class_id(path)
    demo_run_key = "session:mck207:2026-10-13T09:00:00"
    demo_ended = "2026-10-13T09:00:00"
    con = sqlite3.connect(path)
    try:
        row = con.execute(
            "SELECT token, run_key FROM catchup_links WHERE class_id = ? ORDER BY id DESC LIMIT 1",
            (class_id,),
        ).fetchone()
        if row is None:
            token = "mck207demo"
            con.execute(
                """
                INSERT INTO catchup_links (
                    token, class_id, run_key, live_module, live_slot, is_open,
                    created_at, updated_at
                ) VALUES (?, ?, ?, 'M2', 'C1', 1, ?, ?)
                """,
                (token, class_id, demo_run_key, demo_ended, demo_ended),
            )
            _ensure_real_participation_run_row(con, class_id, demo_run_key, demo_ended)
        else:
            token = str(row[0])
            run_key = str(row[1] or demo_run_key)
            if token == "mck207demo" or run_key == demo_run_key:
                _ensure_real_participation_run_row(
                    con,
                    class_id,
                    run_key,
                    demo_ended,
                )
        sid = con.execute(
            "SELECT id FROM students WHERE class_id = ? ORDER BY id LIMIT 1",
            (class_id,),
        ).fetchone()[0]
        sys.path.insert(0, str(LMS_DIR))
        from participation import hash_pin

        con.execute(
            """
            UPDATE students SET pin_hash = ?, pin_set_by = 'teacher', default_pin_ciphertext = NULL
            WHERE id = ?
            """,
            (hash_pin("5678"), int(sid)),
        )
        con.execute(
            "UPDATE classes SET require_catchup_pin_change = 0 WHERE id = ?",
            (class_id,),
        )
        con.commit()
    finally:
        con.close()
    return class_id, token, int(sid)


def prepare_mck207_run_toggle(path: Path) -> tuple[int, str, int]:
    """Seed one ended live session with a classified real run for the toggle shot."""
    import json

    class_id = shawn_class_id(path)
    con = sqlite3.connect(path)
    try:
        row = con.execute(
            "SELECT offering_id FROM classes WHERE id = ?", (class_id,)
        ).fetchone()
        offering_id = int(row[0]) if row and row[0] is not None else 0
        teacher_id = con.execute(
            "SELECT id FROM users WHERE lower(email) = lower(?) LIMIT 1",
            (SHAWN_EMAIL,),
        ).fetchone()[0]
        now = "2026-10-14T15:10:00"
        run_key = f"session:shoot-mck207:{now}"
        old_keys = [
            str(r[0])
            for r in con.execute(
                "SELECT run_key FROM live_class_sessions WHERE run_key LIKE 'session:shoot-mck207:%'"
            ).fetchall()
        ]
        for key in old_keys:
            con.execute(
                "DELETE FROM participation_items WHERE class_id = ? AND run_key = ?",
                (class_id, key),
            )
            con.execute(
                "DELETE FROM participation_runs WHERE class_id = ? AND run_key = ?",
                (class_id, key),
            )
        con.execute(
            "DELETE FROM live_class_sessions WHERE run_key LIKE 'session:shoot-mck207:%'"
        )
        cur = con.execute(
            """
            INSERT INTO live_class_sessions (
                class_id, offering_id, teacher_user_id, session_code, status, started_at, ended_at,
                run_key, teacher_state_json
            ) VALUES (?, ?, ?, 'SHOOT', 'ended', ?, ?, ?, ?)
            """,
            (
                class_id,
                offering_id,
                int(teacher_id),
                now,
                now,
                run_key,
                json.dumps({"live_module": "M1", "live_slot": "C1"}),
            ),
        )
        sid = int(cur.lastrowid)
        con.execute(
            """
            INSERT INTO participation_items (
                class_id, run_key, live_module, live_slot, question_key, item_json,
                prompt_kind, offered_at
            ) VALUES (?, ?, 'M1', 'C1', 'item:q0', '{}', 'poll', ?)
            ON CONFLICT(class_id, run_key, question_key) DO NOTHING
            """,
            (class_id, run_key, now),
        )
        con.execute(
            """
            INSERT INTO participation_runs (
                class_id, run_key, is_real, auto_is_real, discarded
            ) VALUES (?, ?, 1, 1, 0)
            ON CONFLICT(class_id, run_key) DO UPDATE SET
                is_real = 1, auto_is_real = 1, discarded = 0
            """,
            (class_id, run_key),
        )
        con.commit()
        con.execute("PRAGMA wal_checkpoint(FULL)")
    finally:
        con.close()
    return class_id, run_key, sid


def shoot_mck207_run_toggle(
    base: str, state_path: Path, out_dir: Path, path: Path, widths: list[int]
) -> list[Path]:
    """MCK-207: Real class / Test toggle on the ended live teacher header."""
    origin = assert_loopback(base if "://" in base else f"http://{base}").rstrip("/")
    class_id, _run_key, session_id = prepare_mck207_run_toggle(path)
    url = f"{origin}/staff/class/{class_id}?tab=live&live_session_id={session_id}"
    shots: list[Path] = []
    for width in widths:
        dest = out_dir / f"mck207-run-class-toggle-{width}.png"
        shots.extend(
            shoot_urls(
                [url],
                [width],
                state_path=state_path,
                out_dir=out_dir,
                ready="#run-class-kind:not([hidden])",
            )
        )
        src = out_dir / f"{slug_for(url)}-{width}.png"
        if src.exists() and src != dest:
            src.rename(dest)
            shots.append(dest)
    return shots


def shoot_mck275_end_quit(
    base: str, state_path: Path, out_dir: Path, path: Path
) -> list[Path]:
    """MCK-275: End Class controls and the Quit confirm dialog at 1280x800.

    The join billboard text is blanked before the shot so a class code
    is not stored in the image.
    """
    from playwright.sync_api import sync_playwright

    origin = assert_loopback(base if "://" in base else f"http://{base}").rstrip("/")
    school = _mck208_school(path)
    class_id = shawn_class_id(path)
    teacher = school.get_user_by_email(SHAWN_EMAIL)
    if teacher is None:
        raise SystemExit("Shawn staff user missing. Run with --seed first.")
    _mck208_end_active_live(school, class_id)
    school.start_live_class_session(class_id, int(teacher["id"]))
    url = f"{origin}/staff/class/{class_id}?tab=live"
    out_dir.mkdir(parents=True, exist_ok=True)
    shots: list[Path] = []
    with sync_playwright() as playwright:
        browser = _launch(playwright)
        context = browser.new_context(
            storage_state=str(state_path), viewport={"width": 1280, "height": 800}
        )
        page = context.new_page()
        page.goto(url, wait_until="domcontentloaded")
        page.locator("#live-end-class").wait_for(state="visible", timeout=30000)
        page.evaluate(
            """() => {
              const code = document.querySelector("#ap-join-billboard-code");
              if (code) code.textContent = "····";
            }"""
        )
        controls = out_dir / "mck275-end-class-controls-1280.png"
        page.screenshot(path=str(controls), full_page=False)
        shots.append(controls)
        page.locator("#live-quit-class").click()
        dialog = page.locator("#quit-live-dialog")
        dialog.wait_for(state="visible", timeout=30000)
        page.locator("#quit-live-title", has_text="Quit without saving?").wait_for(
            state="visible", timeout=30000
        )
        confirm = out_dir / "mck275-quit-confirm-1280.png"
        page.screenshot(path=str(confirm), full_page=False)
        shots.append(confirm)
        context.close()
        browser.close()
    return shots


def shoot_mck207(base: str, state_path: Path, out_dir: Path, path: Path, widths: list[int]) -> list[Path]:
    """MCK-207: roster tab, catch-up sign-in, header, PIN pop-up."""
    from playwright.sync_api import sync_playwright

    origin = assert_loopback(base if "://" in base else f"http://{base}").rstrip("/")
    class_id, token, _sid = prepare_mck207_pin_modal(path)
    school = _mck208_school(path)
    link_row = next(
        row for row in school.list_catchup_links(class_id) if str(row["token"]) == token
    )
    canonical = origin + school.catchup_canonical_path_for_link(
        {**link_row, "class_id": class_id, "token": token}
    )
    canonical_play = f"{canonical}?play=1"
    legacy_signin = f"{origin}/catchup/{token}"
    roster = f"{origin}/staff/class/{class_id}?tab=ap&view=roster"
    portal_code, student_name = prepare_mck222_portal_join(path)
    catchup_pin = "5678"
    shots: list[Path] = []
    shots.extend(
        shoot_urls([roster], widths, state_path=state_path, out_dir=out_dir, ready="#roster-root")
    )
    out_dir.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as playwright:
        browser = _launch(playwright)
        for width in widths:
            context = browser.new_context(viewport={"width": int(width), "height": 900})
            page = context.new_page()
            page.goto(f"{origin}/", wait_until="domcontentloaded")
            page.locator("#code").fill(portal_code)
            page.locator("#student-name").fill(student_name)
            page.locator("form#student-code-panel button[type='submit']").click()
            page.wait_for_url("**/student/catchup**", timeout=30000)
            page.goto(legacy_signin, wait_until="domcontentloaded")
            page.locator("h1", has_text="Enter your PIN").wait_for(state="visible", timeout=30000)
            dest_signin = out_dir / f"mck207-catchup-signin-{width}.png"
            page.screenshot(path=str(dest_signin), full_page=True)
            shots.append(dest_signin)

            _catchup_landing_signin_via_portal(
                page, origin, portal_code, student_name, pin=catchup_pin
            )
            page.goto(canonical_play, wait_until="domcontentloaded")
            page.locator("#catchup-data, .kicker").first.wait_for(state="visible", timeout=30000)
            dest_header = out_dir / f"mck207-catchup-header-{width}.png"
            page.screenshot(path=str(dest_header), full_page=True)
            shots.append(dest_header)

            con = sqlite3.connect(path)
            try:
                con.execute(
                    "UPDATE classes SET require_catchup_pin_change = 1 WHERE id = ?",
                    (class_id,),
                )
                con.commit()
            finally:
                con.close()
            page.goto(canonical, wait_until="domcontentloaded")
            page.locator("#catchup-pin-dialog").wait_for(state="visible", timeout=30000)
            dest_popup = out_dir / f"mck207-catchup-pin-popup-{width}.png"
            page.screenshot(path=str(dest_popup), full_page=True)
            shots.append(dest_popup)
            context.close()
        browser.close()
    for w in widths:
        src = out_dir / f"{slug_for(roster)}-{w}.png"
        dest = out_dir / f"mck207-roster-{w}.png"
        if src.exists():
            src.rename(dest)
            shots.append(dest)
    return shots


def mck208_live_home_url(origin: str, path: Path) -> str:
    """Start one live class for Maple and return ``/student/s/<visit_token>``."""
    sys.path.insert(0, str(LMS_DIR))
    os.environ["LLOVES_DB"] = str(path)
    os.environ["LOCAL_DEV_LOGIN"] = "1"
    from app import create_app

    app = create_app(db_path=path, testing=True)
    school = app.config["SCHOOL_DB"]
    class_id = shawn_class_id(path)
    teacher = school.get_user_by_email(SHAWN_EMAIL)
    live = school.start_live_class_session(class_id, int(teacher["id"]))
    cls = school.game.get_class(class_id)
    code = str(live.get("session_code") or cls.get("live_access_code") or "")
    client = app.test_client()
    client.post("/auth/student-code", data={"code": code, "name": "Maple"}, follow_redirects=True)
    client.post("/student/mood", data={"mood": "good"}, follow_redirects=True)
    client.post("/student/character", data={"character": "fox"}, follow_redirects=True)
    attendees = school.list_live_session_attendees(int(live["id"]))
    visit = str(next(row["visit_token"] for row in attendees if row.get("codename") == "Maple"))
    return f"{origin.rstrip('/')}/student/s/{visit}"


def _mck208_school(path: Path):
    """SchoolDB for the same sqlite the running dev server uses."""
    sys.path.insert(0, str(LMS_DIR))
    os.environ["LLOVES_DB"] = str(path)
    os.environ["LOCAL_DEV_LOGIN"] = "1"
    from app import create_app

    return create_app(db_path=path, testing=True).config["SCHOOL_DB"]


def _mck208_signin_url(origin: str, school, class_id: int, token: str) -> str:
    """Canonical catch-up sign-in URL for one link token."""
    link_row = next(
        row for row in school.list_catchup_links(class_id) if str(row["token"]) == token
    )
    return origin + school.catchup_canonical_path_for_link(
        {**link_row, "class_id": class_id, "token": token}
    )


def _catchup_landing_signin_via_portal(
    page,
    origin: str,
    portal_code: str,
    student_name: str,
    *,
    pin: str = "5678",
) -> None:
    """Portal join + landing PIN (MCK-234; catch-up links no longer use a name picker)."""
    page.goto(f"{origin.rstrip('/')}/", wait_until="domcontentloaded")
    page.locator("#code").fill(portal_code)
    page.locator("#student-name").fill(student_name)
    page.locator("form#student-code-panel button[type='submit']").click()
    page.wait_for_url("**/student/catchup**", timeout=30000)
    landing_pin = page.locator("#landing_pin")
    if landing_pin.count():
        landing_pin.fill(pin)
        page.locator(".catchup-landing button.cl-btn-primary").click()
        page.wait_for_url("**/student/catchup**", timeout=30000)


def _mck208_pin_signin(
    page, signin_url: str, path: Path, *, pin: str = "5678"
) -> None:
    """Portal landing PIN, then catch-up doorway PIN when needed."""
    origin = urllib.parse.urljoin(signin_url, "/").rstrip("/")
    portal_code, student_name = prepare_mck222_portal_join(path)
    _catchup_landing_signin_via_portal(
        page, origin, portal_code, student_name, pin=pin
    )
    page.goto(signin_url, wait_until="domcontentloaded")
    pin_field = page.locator("#personal_pin")
    if pin_field.count():
        pin_field.fill(pin)
        with page.expect_navigation(timeout=30000):
            page.locator('button[type="submit"]').first.click()
    if "/student/dashboard" not in page.url:
        page.wait_for_url("**/student/dashboard**", timeout=30000)


def _mck208_ensure_finish_open(school, class_id: int, student_id: int) -> None:
    """Ensure the dashboard shows at least one Finish these row (seed may be caught up)."""
    if school.student_dashboard_payload(int(class_id), int(student_id))["finish_these"]:
        return
    cid, sid = int(class_id), int(student_id)
    for link in school.list_catchup_links(cid):
        if not int(link.get("is_open") or 0):
            continue
        run_key = str(link["run_key"])
        with school._lock:
            school.conn.execute(
                """
                DELETE FROM participation_answers
                WHERE class_id = ? AND student_id = ? AND run_key = ?
                """,
                (cid, sid, run_key),
            )
            school.conn.commit()
        if school.student_dashboard_payload(cid, sid)["finish_these"]:
            return
    raise SystemExit("No open catch-up rows for Maple; cannot shoot finish-open dashboard.")


def _mck208_answer_all_catchup(school, class_id: int, student_id: int) -> None:
    """Clear Finish these by answering every open catch-up question once."""
    for link in school.list_catchup_links(class_id):
        if not int(link.get("is_open") or 0):
            continue
        tok = str(link["token"])
        for question in school.catchup_questions(tok, int(student_id)):
            if question.get("answered"):
                continue
            school.submit_catchup_answer(
                tok, int(student_id), str(question["question_key"]), "A"
            )


def _mck208_ensure_past_modules(school, class_id: int, student_id: int) -> None:
    """Ensure Past modules section is visible for screenshots."""
    cid, sid = int(class_id), int(student_id)
    if school.student_dashboard_payload(cid, sid)["past_modules"]:
        return
    school.set_module_complete(cid, "M1", True)
    with school._lock:
        has_m2 = school.conn.execute(
            "SELECT 1 FROM participation_items WHERE class_id = ? AND live_module = 'M2' LIMIT 1",
            (cid,),
        ).fetchone()
        if not has_m2:
            sample = school.conn.execute(
                """
                SELECT run_key, live_slot, question_key
                FROM participation_items
                WHERE class_id = ? AND live_module = 'M1'
                LIMIT 1
                """,
                (cid,),
            ).fetchone()
            if sample is None:
                raise SystemExit("No M1 participation rows; cannot fabricate M2 for past-modules shot.")
            school.conn.execute(
                """
                INSERT OR IGNORE INTO participation_items (
                    class_id, run_key, live_module, live_slot, question_key,
                    item_json, prompt_kind, offered_at
                ) VALUES (?, ?, 'M2', ?, ?, '{}', 'prompt', datetime('now'))
                """,
                (
                    cid,
                    f"{sample['run_key']}:mck208-past",
                    str(sample["live_slot"] or "C1"),
                    str(sample["question_key"]),
                ),
            )
            school.conn.commit()
    if not school.student_dashboard_payload(cid, sid)["past_modules"]:
        raise SystemExit("No past modules for Maple; cannot shoot past-modules dashboard.")

def _mck208_end_active_live(school, class_id: int) -> None:
    """End any active live session for this class (screenshot prep)."""
    live = school.get_active_live_session_for_class(int(class_id))
    if live is not None:
        school.end_live_class_session(int(live["id"]))


def mck215_maple_visit_url(
    school: object,
    class_id: int,
    teacher_id: int,
    *,
    group_question: bool,
) -> str:
    """Start a fresh live class for Maple and return the visit token (MCK-215)."""
    _mck208_end_active_live(school, class_id)
    live = school.start_live_class_session(int(class_id), int(teacher_id))
    session_id = int(live["id"])
    maple = school.game.find_student_by_codename(class_id, "Maple")
    if maple is None:
        raise SystemExit("No Maple on the demo class. Run with --seed first.")
    maple_id = int(maple["id"])
    school.join_live_class_session(session_id, maple_id, codename="Maple")
    if group_question:
        school.record_engagement_event(
            "item.offered",
            session_id=session_id,
            item_ref="shoot-mck215-group",
            payload={"mode": "group"},
        )
    rows = school.list_live_session_attendees(session_id)
    visit = str(next(row["visit_token"] for row in rows if row.get("codename") == "Maple"))
    return visit


def _mck215_dismiss_catchup_pin(page: object) -> None:
    """Close the first-login catch-up PIN modal via Later (MCK-215 shots)."""
    dialog = page.locator(".catchup-pin-dialog")  # type: ignore[attr-defined]
    try:
        dialog.wait_for(state="visible", timeout=20000)
        later = page.locator("#live-catchup-pin-later")  # type: ignore[attr-defined]
        later.click(timeout=5000)
        dialog.wait_for(state="hidden", timeout=15000)
    except Exception:
        pass


def _mck215_reach_live_home(page: object) -> None:
    """Join flow through mood/character until ``/student/home`` (MCK-215)."""
    page.wait_for_url("**/student/**", timeout=30000)  # type: ignore[attr-defined]
    if "/student/mood" in page.url:  # type: ignore[attr-defined]
        page.get_by_role("button", name="Skip").click()  # type: ignore[attr-defined]
        page.wait_for_url("**/student/character**", timeout=30000)  # type: ignore[attr-defined]
    if "/student/character" in page.url:  # type: ignore[attr-defined]
        page.locator('label:has(input[value="fox"])').click()  # type: ignore[attr-defined]
        page.wait_for_url("**/student/home**", timeout=30000)  # type: ignore[attr-defined]
    page.locator(".student-home, .student-portal.student-home").first.wait_for(  # type: ignore[attr-defined]
        state="visible", timeout=30000
    )


def shoot_mck215(base: str, out_dir: Path, path: Path, widths: list[int]) -> list[Path]:
    """MCK-215: student live engagement card before/after a group question (PIN dismissed)."""
    from playwright.sync_api import sync_playwright

    origin = assert_loopback(base if "://" in base else f"http://{base}").rstrip("/")
    prepare_mck207_pin_modal(path)
    school = _mck208_school(path)
    class_id = shawn_class_id(path)
    teacher = school.get_user_by_email(SHAWN_EMAIL)
    if teacher is None:
        raise SystemExit("Shawn staff user missing. Run with --seed first.")
    teacher_id = int(teacher["id"])
    out_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    shots: tuple[tuple[bool, str], ...] = (
        (False, "mck215-engagement-no-group"),
        (True, "mck215-engagement-with-group"),
    )
    with sync_playwright() as playwright:
        browser = _launch(playwright)
        for group_question, prefix in shots:
            visit = mck215_maple_visit_url(
                school, class_id, teacher_id, group_question=group_question
            )
            url = f"{origin}/student/s/{visit}"
            for width in widths:
                context = browser.new_context(viewport={"width": int(width), "height": 900})
                page = context.new_page()
                page.goto(url, wait_until="domcontentloaded")
                _mck215_reach_live_home(page)
                _mck215_dismiss_catchup_pin(page)
                page.locator("#me-engagement").wait_for(state="visible", timeout=30000)
                page.locator("#me-group-engagement").wait_for(state="visible", timeout=30000)
                dest = out_dir / f"{prefix}-{width}.png"
                page.screenshot(path=str(dest), full_page=True)
                written.append(dest)
                context.close()
        browser.close()
    return written


def shoot_mck208(base: str, out_dir: Path, path: Path, widths: list[int], *, only: str | None = None) -> list[Path]:
    """MCK-208: student dashboard states at 390px (seeded Maple / PIN portal)."""
    from playwright.sync_api import sync_playwright

    origin = assert_loopback(base if "://" in base else f"http://{base}").rstrip("/")
    class_id, token, student_id = prepare_mck207_pin_modal(path)
    school = _mck208_school(path)
    _mck208_end_active_live(school, class_id)
    _mck208_ensure_finish_open(school, class_id, student_id)
    signin_url = _mck208_signin_url(origin, school, class_id, token)
    teacher = school.get_user_by_email(SHAWN_EMAIL)
    dashboard_url = f"{origin}/student/dashboard"
    shots: list[Path] = []
    out_dir.mkdir(parents=True, exist_ok=True)
    use_widths = [w for w in widths if int(w) == 390] or [390]
    with sync_playwright() as playwright:
        browser = _launch(playwright)
        for width in use_widths:
            context = browser.new_context(viewport={"width": int(width), "height": 900})
            page = context.new_page()

            _mck208_pin_signin(page, signin_url, path)
            page.locator(".sd-header").wait_for(state="visible", timeout=30000)
            page.locator(".sd-finish-list").wait_for(state="visible", timeout=30000)
            finish_open = out_dir / f"mck208-dashboard-finish-open-{width}.png"
            page.screenshot(path=str(finish_open), full_page=True)
            shots.append(finish_open)
            if only == "finish-open":
                context.close()
                continue

            live = school.start_live_class_session(class_id, int(teacher["id"]))
            page.goto(dashboard_url, wait_until="domcontentloaded")
            page.locator("#student-live-rejoin-strip", has_text="Rejoin class").wait_for(
                state="visible", timeout=30000
            )
            live_strip = out_dir / f"mck208-dashboard-live-strip-{width}.png"
            page.screenshot(path=str(live_strip), full_page=True)
            shots.append(live_strip)

            page.goto(f"{origin}/student/rejoin-live", wait_until="domcontentloaded")
            if "/student/mood" in page.url:
                page.locator('button[name="skip"]').click()
                page.wait_for_url("**/student/character**", timeout=30000)
            if "/student/character" in page.url:
                page.locator('label:has(input[value="fox"])').click()
                page.wait_for_url("**/student/home**", timeout=30000)
            page.locator(".student-home, .student-portal.student-home").first.wait_for(
                state="visible", timeout=30000
            )
            takeover = out_dir / f"mck208-live-takeover-{width}.png"
            page.screenshot(path=str(takeover), full_page=True)
            shots.append(takeover)

            school.end_live_class_session(int(live["id"]))
            page.goto(dashboard_url, wait_until="domcontentloaded")
            page.locator(".sd-header").wait_for(state="visible", timeout=30000)
            page.locator("#student-live-rejoin-strip").wait_for(state="hidden", timeout=30000)
            page.locator(".sd-finish-list").wait_for(state="visible", timeout=30000)
            after_end = out_dir / f"mck208-dashboard-after-live-end-{width}.png"
            page.screenshot(path=str(after_end), full_page=True)
            shots.append(after_end)

            _mck208_answer_all_catchup(school, class_id, student_id)
            page.goto(dashboard_url, wait_until="domcontentloaded")
            page.locator(".sd-header").wait_for(state="visible", timeout=30000)
            page.get_by_text("All caught up.").wait_for(state="visible", timeout=30000)
            caught_up = out_dir / f"mck208-dashboard-all-caught-up-{width}.png"
            page.screenshot(path=str(caught_up), full_page=True)
            shots.append(caught_up)

            _mck208_ensure_past_modules(school, class_id, student_id)
            page.goto(dashboard_url, wait_until="domcontentloaded")
            page.locator("#sd-past").wait_for(state="visible", timeout=30000)
            past_mod = out_dir / f"mck208-dashboard-past-modules-{width}.png"
            page.screenshot(path=str(past_mod), full_page=True)
            shots.append(past_mod)

            context.close()
        browser.close()
    return shots


def prepare_mck222_portal_join(path: Path) -> tuple[str, str]:
    """Portal join code and a roster first name for the catch-up landing picker.

    Args:
        path: LMS sqlite path.

    Returns:
        ``(portal_join_code, student_first_name)``.

    Raises:
        SystemExit: Seed data is missing a portal code or student.
    """
    class_id = shawn_class_id(path)
    con = sqlite3.connect(path)
    try:
        row = con.execute(
            """
            SELECT cl.portal_join_code, s.first_name
            FROM catchup_links cl
            JOIN students s ON s.class_id = cl.class_id
            WHERE cl.class_id = ?
              AND cl.is_open = 1
              AND cl.portal_join_code IS NOT NULL
              AND TRIM(cl.portal_join_code) <> ''
            ORDER BY cl.id DESC, s.id ASC
            LIMIT 1
            """,
            (class_id,),
        ).fetchone()
    finally:
        con.close()
    if row is None:
        raise SystemExit("No open catch-up link with portal_join_code. Run with --seed.")
    code, name = str(row[0]).strip(), str(row[1] or "").strip()
    if not code or not name:
        raise SystemExit("MCK-222 shoot needs portal_join_code and a student first name.")
    return code, name


def shoot_mck222(base: str, out_dir: Path, path: Path, widths: list[int]) -> list[Path]:
    """Student landing join → landing PIN → catch-up picker with tier cells (MCK-222).

    Args:
        base: Loopback origin.
        out_dir: Artifact directory.
        path: LMS sqlite path.
        widths: Viewport widths in pixels.

    Returns:
        PNG paths written.
    """
    from playwright.sync_api import sync_playwright

    origin = assert_loopback(base if "://" in base else f"http://{base}").rstrip("/")
    prepare_mck207_pin_modal(path)
    portal_code, first_name = prepare_mck222_portal_join(path)
    catchup_pin = "5678"
    out_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    with sync_playwright() as playwright:
        browser = _launch(playwright)
        for width in widths:
            context = browser.new_context(viewport={"width": int(width), "height": 900})
            page = context.new_page()
            page.goto(f"{origin}/", wait_until="domcontentloaded")
            page.locator("#code").fill(portal_code)
            page.locator("#student-name").fill(first_name)
            page.locator("form#student-code-panel button[type='submit']").click()
            page.wait_for_url("**/student/catchup**", timeout=30000)
            page.locator(".catchup-landing").first.wait_for(state="visible", timeout=30000)
            landing_pin = page.locator("#landing_pin")
            if landing_pin.count():
                landing_pin.fill(catchup_pin)
                page.locator(".catchup-landing button.cl-btn-primary").click()
            page.locator(".cl-tier-key", has_text="T1 Individual").first.wait_for(
                state="visible", timeout=30000
            )
            dest = out_dir / f"mck222-catchup-landing-{width}.png"
            page.screenshot(path=str(dest), full_page=True)
            written.append(dest)
            context.close()
        browser.close()
    return written


def shoot_catchup(base: str, state_path: Path, out_dir: Path, path: Path) -> list[Path]:
    """Save empty and mixed catch-up cards at desktop width.

    Args:
        base: Loopback origin.
        state_path: Shawn's storageState.
        out_dir: Artifact directory.
        path: LMS sqlite path.

    Returns:
        PNG paths.
    """
    from playwright.sync_api import sync_playwright

    origin = assert_loopback(base if "://" in base else f"http://{base}").rstrip("/")
    class_id = prepare_catchup(path, "empty")
    url = assert_loopback(f"{origin}/staff/class/{class_id}?tab=lesson-slides")
    out_dir.mkdir(parents=True, exist_ok=True)
    shots = {
        "empty": out_dir / "catchup-empty.png",
        "mixed": out_dir / "catchup-mixed.png",
    }
    with sync_playwright() as playwright:
        browser = _launch(playwright)
        context = browser.new_context(
            storage_state=str(state_path),
            viewport={"width": 1280, "height": 900},
        )
        page = context.new_page()
        page.goto(url, wait_until="domcontentloaded")
        table = page.locator("#ls-run-table")
        table.wait_for(state="visible", timeout=15000)
        page.locator("#ls-run-table-body tr").first.wait_for(state="visible", timeout=15000)
        page.locator(".lesson-slides-table-card").screenshot(path=str(shots["empty"]))

        prepare_catchup(path, "mixed")
        page.reload(wait_until="domcontentloaded")
        table.wait_for(state="visible", timeout=15000)
        page.locator("#ls-run-table-body tr").first.wait_for(state="visible", timeout=15000)
        page.locator(".lesson-slides-table-card").screenshot(path=str(shots["mixed"]))

        context.close()
        browser.close()
    return list(shots.values())


def _pin_mck62_teacher_stage(school, session_id: int) -> None:
    """Put the harness session on the M1 C1 page that shows ``q-one``.

    Args:
        school: ``SchoolDb`` from the live harness.
        session_id: Active live session id.
    """
    school.set_live_session_teacher_state(
        session_id,
        stage="round",
        class_set=True,
        page_id="round:1",
        live_module="M1",
        live_slot="C1",
        scoreboard_visible=False,
    )
    school.set_live_session_active_media(session_id, clear=True)


def _wait_quiet_member_dots(
    page, budget: float = 30.0, *, school=None, session_id: int | None = None
) -> bool:
    """Find the published group card and wait for grey quiet-member dots.

    Args:
        page: Playwright page on Run Live Class (Questions tab).
        budget: Seconds to keep trying page/stage navigation.

    Returns:
        True when at least one ``.quiet-member-dot`` is visible.
    """
    end = time.time() + budget
    prev_clicks = 0
    while time.time() < end:
        if school is not None and session_id:
            school.set_live_session_active_media(int(session_id), clear=True)
        questions = page.locator('.live-content-tab[data-tab="questions"]')
        if questions.count():
            questions.first.click(timeout=2000)
        if page.locator(".quiet-member-dot").count():
            return True
        prev = page.locator("#live-stage-prev")
        if prev.count() and prev_clicks < 12 and prev.is_enabled():
            prev.click(timeout=2000)
            prev_clicks += 1
        page.wait_for_timeout(600)
    return False


def _metadata_with_round_page() -> dict:
    """Deck metadata whose ``round:1`` rail page matches ``q-one`` (page_number 1)."""
    from test_live_class_backend_state import metadata_fixture  # noqa: E402

    meta = metadata_fixture()
    meta["pages"] = [
        {
            "id": "round:1",
            "name": "Round 1",
            "stage": "round",
            "page_number": 1,
        }
    ]
    return meta


def shoot_mck217_student_view(out_dir: Path) -> list[Path]:
    """MCK-217: full teacher shell Questions tab before/after Student view.

    Spins a throwaway live session (group MC with both teams sent), logs in as
    the harness teacher, and saves two 1280×900 viewport PNGs at the same scroll.

    Args:
        out_dir: Artifact directory.

    Returns:
        Paths written.
    """
    sys.path.insert(0, str(LMS_DIR))
    sys.path.insert(0, str(ROOT))
    os.environ.setdefault("LOCAL_DEV_LOGIN", "1")
    os.environ.setdefault("ALLOW_DEV_VERIFICATION_CODE", "1")
    from test_live_class_backend_state import LiveBackendStateTests  # noqa: E402

    harness = LiveBackendStateTests()
    harness.setUp()
    try:
        harness.school.live_class_metadata_for_session = lambda _sid: _metadata_with_round_page()
        harness._begin_and_join(4)
        harness._setup_groups()
        harness.school.set_live_session_teacher_state(
            harness.session_id,
            stage="round",
            class_set=True,
            page_id="round:1",
            live_module="M1",
            live_slot="C1",
            run_as_group=True,
            scoreboard_visible=False,
        )
        items = harness.school.ensure_live_session_items(harness.session_id)
        group_item = next(row for row in items if row["item_id"] == "q-one")
        published = harness.school.publish_live_session_item(
            harness.session_id,
            int(group_item["id"]),
            publish_mode="group_submit",
        )
        harness.school.end_group_mc_pick_step(harness.session_id, int(published["id"]))
        for index, choice in ((0, "A"), (1, "B")):
            harness.school.submit_group_mc_answer(
                harness.session_id,
                int(published["id"]),
                harness.student_ids[index],
                choice=choice,
                why="because the graph rises",
            )
        port = 8766
        origin = f"http://127.0.0.1:{port}"
        assert_loopback(origin)
        url = (
            f"{origin}/staff/class/{harness.class_id}"
            f"?tab=live&live_session_id={harness.session_id}"
        )

        def run_server() -> None:
            harness.app.run(host="127.0.0.1", port=port, threaded=True, use_reloader=False)

        threading.Thread(target=run_server, daemon=True).start()
        time.sleep(1.5)
        state = fresh_state_path()
        login_state(origin, state, teacher_email=str(harness.teacher["email"]))
        out_dir.mkdir(parents=True, exist_ok=True)
        shots = {
            "show-strength": out_dir / "mck217-questions-show-strength-1280.png",
            "student-view": out_dir / "mck217-questions-student-view-1280.png",
        }
        from playwright.sync_api import sync_playwright  # noqa: E402

        with sync_playwright() as playwright:
            browser = _launch(playwright)
            context = browser.new_context(
                storage_state=str(state),
                viewport={"width": 1280, "height": 900},
            )
            page = context.new_page()
            harness.school.set_live_session_active_media(int(harness.session_id), clear=True)
            page.goto(url, wait_until="domcontentloaded", timeout=45000)
            page.locator("body.staff-shell").wait_for(state="attached", timeout=30000)
            page.locator('.live-content-tab[data-tab="questions"]').click(timeout=5000)
            card = page.locator("#live-question-list .live-question-card").first
            card.wait_for(state="visible", timeout=45000)
            page.locator("#live-question-list .group-status-board").first.wait_for(
                state="visible", timeout=30000
            )
            if page.locator("#live-question-list .group-status-board").count() != 1:
                raise SystemExit("expected exactly one group status board on the Questions card")
            page.locator("text=last: Aspen").first.wait_for(state="visible", timeout=15000)
            card.scroll_into_view_if_needed()
            page.wait_for_timeout(400)
            scroll_y = page.evaluate("() => window.scrollY")
            page.screenshot(path=str(shots["show-strength"]), full_page=False)
            page.locator("#live-student-view").click(timeout=10000)
            page.locator("body.is-student-view").wait_for(state="attached", timeout=10000)
            page.locator("#live-question-list .group-status-board").first.wait_for(
                state="visible", timeout=15000
            )
            page.evaluate("(y) => window.scrollTo(0, y)", scroll_y)
            page.wait_for_timeout(400)
            if page.locator("text=Aspen").count():
                raise SystemExit("Student view still shows Aspen on Questions card")
            page.screenshot(path=str(shots["student-view"]), full_page=False)
            context.close()
            browser.close()
        state.unlink(missing_ok=True)
        return list(shots.values())
    finally:
        harness.tearDown()


def shoot_mck62_quiet_dots(out_dir: Path) -> list[Path]:
    """MCK-62: first load, reload, and Student view exit (isolated harness).

    Spins a throwaway live session with a published group MC, logs in as the
    harness teacher, and saves three desktop PNGs under ``out_dir``.

    Args:
        out_dir: Artifact directory.

    Returns:
        Paths written.
    """
    sys.path.insert(0, str(LMS_DIR))
    sys.path.insert(0, str(ROOT))
    os.environ.setdefault("LOCAL_DEV_LOGIN", "1")
    os.environ.setdefault("ALLOW_DEV_VERIFICATION_CODE", "1")
    from test_live_class_backend_state import (  # noqa: E402
        LiveBackendStateTests,
        metadata_fixture,
    )

    harness = LiveBackendStateTests()
    harness.setUp()
    try:
        harness.school.live_class_metadata_for_session = lambda _sid: metadata_fixture()
        harness._begin_and_join(4)
        harness._setup_groups()
        harness.school.set_live_session_teacher_state(
            harness.session_id,
            stage="round",
            class_set=True,
            page_id="round:1",
            live_module="M1",
            live_slot="C1",
        )
        items = harness.school.ensure_live_session_items(harness.session_id)
        group_item = next(row for row in items if row["item_id"] == "q-one")
        harness.school.publish_live_session_item(
            harness.session_id,
            int(group_item["id"]),
            publish_mode="group_submit",
        )
        port = 8765
        origin = f"http://127.0.0.1:{port}"
        assert_loopback(origin)
        url = (
            f"{origin}/staff/class/{harness.class_id}"
            f"?tab=live&live_session_id={harness.session_id}"
        )

        def run_server() -> None:
            harness.app.run(host="127.0.0.1", port=port, threaded=True, use_reloader=False)

        threading.Thread(target=run_server, daemon=True).start()
        time.sleep(1.5)
        state = fresh_state_path()
        login_state(origin, state, teacher_email=str(harness.teacher["email"]))
        out_dir.mkdir(parents=True, exist_ok=True)
        shots = {
            "first-load": out_dir / "mck62-quiet-dots-first-load-1280.png",
            "reload": out_dir / "mck62-quiet-dots-reload-1280.png",
            "student-view-exit": out_dir / "mck62-quiet-dots-student-view-exit-1280.png",
        }
        from playwright.sync_api import sync_playwright  # noqa: E402

        with sync_playwright() as playwright:
            browser = _launch(playwright)
            context = browser.new_context(
                storage_state=str(state),
                viewport={"width": 1280, "height": 900},
            )
            page = context.new_page()

            def ready_for_dots() -> None:
                _pin_mck62_teacher_stage(harness.school, harness.session_id)

            ready_for_dots()
            page.goto(url, wait_until="domcontentloaded", timeout=30000)
            if not _wait_quiet_member_dots(
                page, school=harness.school, session_id=harness.session_id
            ):
                raise SystemExit("quiet dots missing on first load")
            page.screenshot(path=str(shots["first-load"]), full_page=True)
            ready_for_dots()
            page.goto(url, wait_until="domcontentloaded", timeout=30000)
            try:
                page.wait_for_response(
                    lambda r: "/items/" in r.url and "/results" in r.url and r.status == 200,
                    timeout=45000,
                )
            except Exception:
                pass
            if not _wait_quiet_member_dots(
                page, school=harness.school, session_id=harness.session_id
            ):
                raise SystemExit("quiet dots missing after reload")
            page.screenshot(path=str(shots["reload"]), full_page=True)
            ready_for_dots()
            page.locator("#live-student-view").click(timeout=30000)
            page.locator("body.is-student-view").wait_for(state="attached", timeout=30000)
            page.locator("#student-view-exit").click(timeout=30000)
            page.locator("body.is-student-view").wait_for(state="detached", timeout=30000)
            ready_for_dots()
            page.goto(url, wait_until="domcontentloaded", timeout=30000)
            try:
                page.wait_for_response(
                    lambda r: "/items/" in r.url and "/results" in r.url and r.status == 200,
                    timeout=30000,
                )
            except Exception:
                pass
            if not _wait_quiet_member_dots(
                page, school=harness.school, session_id=harness.session_id
            ):
                raise SystemExit("quiet dots missing after Student view exit")
            page.screenshot(path=str(shots["student-view-exit"]), full_page=True)
            context.close()
            browser.close()
        state.unlink(missing_ok=True)
        return list(shots.values())
    finally:
        harness.tearDown()


def shoot_engagement_overrides(
    base: str, state_path: Path, out_dir: Path, *, class_id: int = 1
) -> list[Path]:
    """Save engagement override success for Maple (ungrouped) and Cedar (grouped).

    Args:
        base: Loopback origin.
        state_path: Shawn's storageState.
        out_dir: Artifact directory.
        class_id: Demo class id.

    Returns:
        PNG paths.
    """
    from playwright.sync_api import sync_playwright

    origin = assert_loopback(base if "://" in base else f"http://{base}").rstrip("/")
    url = assert_loopback(f"{origin}/staff/class/{class_id}?tab=ap&view=engagement")
    out_dir.mkdir(parents=True, exist_ok=True)
    shots = {
        "maple": out_dir / "engagement-override-maple-1280.png",
        "cedar": out_dir / "engagement-override-cedar-1280.png",
    }
    with sync_playwright() as playwright:
        browser = _launch(playwright)
        context = browser.new_context(
            storage_state=str(state_path),
            viewport={"width": 1280, "height": 900},
        )
        page = context.new_page()

        def save_override(codename: str, level: str, dest: Path) -> None:
            """Open engagement summary, save one override, screenshot the row."""
            page.goto(url, wait_until="domcontentloaded")
            page.locator("#engagement-summary-card").wait_for(state="visible", timeout=15000)
            row = page.locator(".ap-engagement-student").filter(
                has=page.locator(".ap-engagement-name", has_text=codename)
            ).first
            row.wait_for(state="visible", timeout=15000)
            row.locator('select[name="level"]').select_option(level)
            row.locator('button[type="submit"]').click()
            row.locator(".ap-engagement-level-badge", has_text="Set by teacher").wait_for(
                state="visible", timeout=15000
            )
            row.screenshot(path=str(dest))

        save_override("Maple", "3", shots["maple"])
        save_override("Cedar", "2", shots["cedar"])
        context.close()
        browser.close()
    return list(shots.values())


def _wait_avatar_reward_modal_settled(page) -> None:
    """Wait until the reward dialog fade-in finishes (``rw-fade`` on ``.rw-modal``).

    Args:
        page: Playwright page on ``/student/character`` with the pop-up open.
    """
    modal = page.locator("#avatar-reward:not([hidden]) .rw-modal")
    modal.wait_for(state="visible", timeout=30000)
    page.evaluate(
        """() => new Promise((resolve) => {
          const modal = document.querySelector('#avatar-reward:not([hidden]) .rw-modal');
          if (!modal) {
            resolve();
            return;
          }
          const style = getComputedStyle(modal);
          const animating = style.animationName && style.animationName !== 'none';
          if (!animating) {
            resolve();
            return;
          }
          const finish = () => resolve();
          modal.addEventListener('animationend', finish, { once: true });
          setTimeout(finish, 400);
        })"""
    )
    page.wait_for_timeout(50)


def shoot_avatar_reward_popup(origin: str, out_dir: Path, widths: list[int], path: Path) -> list[Path]:
    """Open the Celebrations avatar reward pop-up on the character picker (JOIN).

    Seeds one Shoutout grant for Maple, starts a live class, joins as Maple,
    and screenshots the auto-opened ``You made Celebrations!`` dialog.

    Args:
        origin: Loopback LMS origin (no path).
        out_dir: Directory for PNG files.
        widths: Viewport widths in pixels.
        path: LMS sqlite path (same file the dev server uses).

    Returns:
        PNG paths written.
    """
    sys.path.insert(0, str(LMS_DIR))
    os.environ["LLOVES_DB"] = str(path)
    os.environ["LOCAL_DEV_LOGIN"] = "1"
    from app import create_app
    from celebration import set_featured_award
    from playwright.sync_api import sync_playwright

    app = create_app(db_path=path, testing=True)
    school = app.config["SCHOOL_DB"]
    class_id = shawn_class_id(path)
    teacher = school.get_user_by_email(SHAWN_EMAIL)
    if teacher is None:
        raise SystemExit("Shawn staff user missing. Run with --seed first.")
    active = school.get_active_live_session_for_class(class_id)
    if active:
        school.end_live_class_session(int(active["id"]))
    maple = school.game.find_student_by_codename(class_id, "Maple")
    if maple is None:
        raise SystemExit("No Maple on the demo class. Run with --seed first.")
    set_featured_award(
        school,
        teacher_user_id=int(teacher["id"]),
        class_id=class_id,
        student_id=int(maple["id"]),
        blurb="",
    )
    live = school.start_live_class_session(class_id, int(teacher["id"]))
    cls = school.game.get_class(class_id)
    code = str(live.get("session_code") or cls.get("live_access_code") or "")
    out_dir.mkdir(parents=True, exist_ok=True)
    base = assert_loopback(origin if "://" in origin else f"http://{origin}")
    written: list[Path] = []
    with sync_playwright() as playwright:
        browser = _launch(playwright)
        for width in widths:
            context = browser.new_context(viewport={"width": int(width), "height": 900})
            page = context.new_page()
            page.goto(base, wait_until="domcontentloaded")
            page.fill("#code", code)
            page.fill("#student-name", "Maple")
            page.locator('#student-code-panel button[type="submit"]').click()
            page.wait_for_url("**/student/mood**", timeout=30000)
            page.get_by_role("button", name="Skip").click()
            page.wait_for_url("**/student/character**", timeout=30000)
            page.locator("#avatar-reward:not([hidden]) #rw-title").wait_for(
                state="visible", timeout=30000
            )
            _wait_avatar_reward_modal_settled(page)
            dest = out_dir / f"student-avatar-reward-{width}.png"
            page.screenshot(path=str(dest), full_page=True)
            written.append(dest)
            context.close()
        browser.close()
    return written


MCK216_OPTIONS = ("Two points", "A graph", "An equation", "A table")
MCK216_RANK_KEY = (2, 0, 3, 1)


def _mck216_key_order(school, session_id: int, live_item_id: int) -> list[str]:
    """Answer-order option ids for the seeded rank key (same labels as MCK-171)."""
    item = school.get_live_session_item(session_id, live_item_id)
    by_label = {row["label"]: row["id"] for row in school._rank_option_rows(item)}
    ordered = [by_label[label] for label in MCK216_OPTIONS]
    return [ordered[index] for index in MCK216_RANK_KEY]


def prepare_mck216_student_live_url(origin: str, path: Path) -> str:
    """Seed one active Team challenge rank (full order, not locked) and return Maple's live URL.

    Ends any active live on Shawn's class, starts a new session with a published
    group rank + ``group_rank_race``, and pre-fills the shared order without locking.

    Args:
        origin: Loopback LMS origin (scheme + host + port).
        path: Sqlite path the dev server uses.

    Returns:
        Absolute ``/student/s/<visit_token>`` URL for Maple.
    """
    sys.path.insert(0, str(LMS_DIR))
    os.environ["LLOVES_DB"] = str(path)
    os.environ["LOCAL_DEV_LOGIN"] = "1"
    from app import create_app

    app = create_app(db_path=path, testing=True)
    school = app.config["SCHOOL_DB"]
    class_id = shawn_class_id(path)
    teacher = school.get_user_by_email(SHAWN_EMAIL)
    if teacher is None:
        raise SystemExit("Shawn staff user missing. Run with --seed first.")
    maple = school.game.find_student_by_codename(class_id, "Maple")
    if maple is None:
        raise SystemExit("No Maple on the demo class. Run with --seed first.")
    _mck208_end_active_live(school, class_id)
    live = school.start_live_class_session(class_id, int(teacher["id"]))
    session_id = int(live["id"])
    school.set_live_session_teacher_state(
        session_id,
        stage="round",
        live_module="M1",
        live_slot="C1",
        page_id="round_1",
        class_set=True,
    )
    school.game.begin_game(class_id)
    present = [int(maple["id"])]
    assignments = [{"student_id": int(maple["id"]), "team_index": 0}]
    cedar = school.game.find_student_by_codename(class_id, "Cedar")
    if cedar is not None:
        present.append(int(cedar["id"]))
        assignments.append({"student_id": int(cedar["id"]), "team_index": 0})
    school.setup_live_session_groups(
        session_id,
        n_teams=1,
        mode="manual",
        present_ids=present,
        assignments=assignments,
    )
    school.ensure_live_session_items(session_id)
    placement = school.add_staff_question_to_class_playlist(
        class_id,
        "M1",
        "C1",
        question_type="rank",
        text="Rank these representations.",
        page_number=4,
        stage="round",
        options=list(MCK216_OPTIONS),
        rank_key=list(MCK216_RANK_KEY),
    )
    items = school.ensure_live_session_items(session_id)
    row = next(r for r in items if r["item_id"] == placement["item_id"])
    live_item_id = int(row["id"])
    school.update_live_session_item_settings(session_id, live_item_id, group_rank_race=True)
    school.publish_live_session_item(session_id, live_item_id, publish_mode="group_submit")
    key_order = _mck216_key_order(school, session_id, live_item_id)
    school.save_group_mc_draft(
        session_id,
        live_item_id,
        int(maple["id"]),
        order=key_order,
        choice=None,
        why=None,
    )
    code = str(
        live.get("session_code")
        or school.game.get_class(class_id).get("live_access_code")
        or ""
    )
    client = app.test_client()
    client.post("/auth/student-code", data={"code": code, "name": "Maple"}, follow_redirects=True)
    client.post("/student/mood", data={"mood": "good"}, follow_redirects=True)
    client.post("/student/character", data={"character": "fox"}, follow_redirects=True)
    attendees = school.list_live_session_attendees(session_id)
    visit = str(next(r["visit_token"] for r in attendees if r.get("codename") == "Maple"))
    base = assert_loopback(origin if "://" in origin else f"http://{origin}").rstrip("/")
    return f"{base}/student/s/{visit}"


def _mck216_wait_ready_to_lock(page) -> None:
    """Wait until the student card shows Undo + enabled Lock in (no strip / agree UI)."""
    lock = page.locator('[data-race-lock="1"]')
    lock.wait_for(state="visible", timeout=30000)
    if lock.is_disabled():
        raise SystemExit("Lock in our order is disabled; expected a complete unlocked order.")
    page.locator('[data-race-undo="1"]').wait_for(state="visible", timeout=15000)
    page.get_by_role("button", name="Lock in our order").wait_for(state="visible", timeout=15000)
    if page.locator(".race-phone-strip").count():
        raise SystemExit("race-phone-strip visible; MCK-216 shots expect no team strip.")
    if page.locator(".race-phone-pips").count():
        raise SystemExit("race-phone-pips visible; MCK-216 shots expect no agree pips.")


# 2×1 RGBA with a clear pixel and one pen-coloured pixel. A 1×1 PNG is a
# single colour, which the ink check rejects.
_MCK242_INKED_PNG_B64 = (
    "iVBORw0KGgoAAAANSUhEUgAAAAIAAAABCAYAAAD0In+KAAAAD0lEQVR4nGNgAAIhBb3/AAIMAWAoJxdbAAAAAElFTkSuQmCC"
)


def prepare_mck242_live(path: Path, origin: str) -> dict[str, int | str]:
    """Publish Team Draw on Shawn's class and return teacher/student live URLs.

    Ends any active live session, starts a fresh one with two teams (Maple + Cedar),
    publishes one built-in Team Draw prompt, and pre-submits Cedar's team so the
    teacher grid shows mixed ``drawing…`` / ``✓ submitted`` rows.

    Args:
        path: Sqlite path the dev server uses.
        origin: Loopback LMS origin.

    Returns:
        Dict with ``class_id``, ``session_id``, ``live_item_id``, ``teacher_url``,
        and ``student_url`` (Maple's visit link).
    """
    school = _mck208_school(path)
    from team_draw import BUILTIN_PROMPTS
    class_id = shawn_class_id(path)
    teacher = school.get_user_by_email(SHAWN_EMAIL)
    if teacher is None:
        raise SystemExit("Shawn staff user missing. Run with --seed first.")
    maple = school.game.find_student_by_codename(class_id, "Maple")
    if maple is None:
        raise SystemExit("No Maple on the demo class. Run with --seed first.")
    cedar = school.game.find_student_by_codename(class_id, "Cedar")
    if cedar is None:
        school.game.add_student(class_id, codename="Cedar")
        cedar = school.game.find_student_by_codename(class_id, "Cedar")
    if cedar is None:
        raise SystemExit("Could not add Cedar for Team Draw demo.")
    _mck208_end_active_live(school, class_id)
    live = school.start_live_class_session(class_id, int(teacher["id"]))
    session_id = int(live["id"])
    school.set_live_session_teacher_state(
        session_id,
        stage="round",
        live_module="M1",
        live_slot="C1",
        page_id="round:1",
        class_set=True,
        run_as_group=True,
        groups_configured=True,
    )
    school.game.begin_game(class_id)
    maple_id = int(maple["id"])
    cedar_id = int(cedar["id"])
    for student_id, codename in ((maple_id, "Maple"), (cedar_id, "Cedar")):
        school.join_live_class_session(session_id, student_id, codename=codename)
    school.setup_live_session_groups(
        session_id,
        n_teams=2,
        mode="manual",
        present_ids=[maple_id, cedar_id],
        assignments=[
            {"student_id": maple_id, "team_index": 0},
            {"student_id": cedar_id, "team_index": 1},
        ],
    )
    school.ensure_live_session_items(session_id)
    mystery = BUILTIN_PROMPTS[1]
    placement = school.add_staff_question_to_class_playlist(
        class_id,
        "M1",
        "C1",
        question_type="team_draw",
        text=mystery["text"],
        page_number=4,
        stage="round",
        extra_item={"team_draw_prompt_id": mystery["id"]},
    )
    items = school.ensure_live_session_items(session_id)
    row = next(r for r in items if r["item_id"] == placement["item_id"])
    live_item_id = int(row["id"])
    school.publish_live_session_item(session_id, live_item_id, publish_mode="group_submit")
    school.submit_team_draw(
        session_id,
        live_item_id,
        cedar_id,
        title="Forest Friends",
        image_b64=_MCK242_INKED_PNG_B64,
    )
    rows = school.list_live_session_attendees(session_id)
    visit = str(next(r["visit_token"] for r in rows if r.get("codename") == "Maple"))
    base = assert_loopback(origin if "://" in origin else f"http://{origin}").rstrip("/")
    teacher_url = f"{base}/staff/class/{class_id}?tab=live&live_session_id={session_id}"
    student_url = f"{base}/student/s/{visit}"
    return {
        "class_id": class_id,
        "session_id": session_id,
        "live_item_id": live_item_id,
        "teacher_url": teacher_url,
        "student_url": student_url,
    }


def shoot_mck242(
    base: str,
    state_path: Path,
    out_dir: Path,
    path: Path,
    widths: list[int],
) -> list[Path]:
    """MCK-242: Team Draw teacher status grid (desktop) and student board (phone).

    Args:
        base: Loopback LMS origin.
        state_path: Shawn's Playwright storageState.
        out_dir: Artifact directory.
        path: LMS sqlite path.
        widths: Viewport widths (typically ``1280`` and ``390``).

    Returns:
        PNG paths ``mck242-teacher-<w>.png`` and ``mck242-student-<w>.png``.
    """
    from playwright.sync_api import sync_playwright

    meta = prepare_mck242_live(path, base)
    teacher_url = str(meta["teacher_url"])
    student_url = str(meta["student_url"])
    out_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    with sync_playwright() as playwright:
        browser = _launch(playwright)
        for width in widths:
            if int(width) >= 768:
                context = browser.new_context(
                    storage_state=str(state_path),
                    viewport={"width": int(width), "height": 900},
                )
                page = context.new_page()
                page.goto(teacher_url, wait_until="domcontentloaded", timeout=60000)
                page.locator("body.staff-shell").wait_for(state="attached", timeout=30000)
                page.locator('.live-content-tab[data-tab="questions"]').click(timeout=10000)
                page.locator(".team-draw-status-board").first.wait_for(state="visible", timeout=60000)
                page.get_by_role("button", name="Show gallery").wait_for(state="visible", timeout=30000)
                dest = out_dir / f"mck242-teacher-{width}.png"
                page.screenshot(path=str(dest), full_page=True)
                written.append(dest)
                context.close()
            else:
                context = browser.new_context(viewport={"width": int(width), "height": 900})
                page = context.new_page()
                page.goto(student_url, wait_until="domcontentloaded", timeout=60000)
                _mck215_reach_live_home(page)
                _mck215_dismiss_catchup_pin(page)
                page.locator(".live-canvas-stage").first.wait_for(state="visible", timeout=60000)
                page.locator("#student-canvas").wait_for(state="visible", timeout=30000)
                dest = out_dir / f"mck242-student-{width}.png"
                page.screenshot(path=str(dest), full_page=True)
                written.append(dest)
                context.close()
        browser.close()
    return written


def shoot_mck216(base: str, out_dir: Path, path: Path, widths: list[int]) -> list[Path]:
    """MCK-216: student Team challenge group rank before and after lock-in (phone).

    Args:
        base: Loopback LMS origin.
        out_dir: Artifact directory.
        path: LMS sqlite path.
        widths: Viewport widths (typically ``390`` only).

    Returns:
        PNG paths: ``mck216-ready-<w>.png`` and ``mck216-locked-<w>.png`` per width.
    """
    from playwright.sync_api import sync_playwright

    out_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    with sync_playwright() as playwright:
        browser = _launch(playwright)
        for width in widths:
            url = prepare_mck216_student_live_url(base, path)
            context = browser.new_context(viewport={"width": int(width), "height": 900})
            page = context.new_page()
            page.goto(url, wait_until="domcontentloaded", timeout=60000)
            _mck216_wait_ready_to_lock(page)
            ready = out_dir / f"mck216-ready-{width}.png"
            page.screenshot(path=str(ready), full_page=True)
            written.append(ready)
            page.locator('[data-race-lock="1"]').click(timeout=15000)
            page.locator('[data-race-phone-state="locked"]').wait_for(state="visible", timeout=30000)
            page.get_by_text("Waiting for the reveal.").wait_for(
                state="visible", timeout=15000
            )
            locked = out_dir / f"mck216-locked-{width}.png"
            page.screenshot(path=str(locked), full_page=True)
            written.append(locked)
            context.close()
        browser.close()
    return written


def prepare_mck218_group_whiteboard(path: Path) -> tuple[int, int, str]:
    """Start a live class with a published group whiteboard and demo ink.

    Args:
        path: LMS sqlite path used by the running dev server.

    Returns:
        ``(class_id, session_id, visit_token)`` for staff/student URLs.
    """
    sys.path.insert(0, str(LMS_DIR))
    os.environ["LLOVES_DB"] = str(path)
    os.environ.setdefault("LOCAL_DEV_LOGIN", "1")
    from app import create_app

    app = create_app(db_path=path, testing=True)
    school = app.config["SCHOOL_DB"]
    class_id = shawn_class_id(path)
    teacher = school.get_user_by_email(staff_shawn_email(path))
    if teacher is None:
        raise SystemExit("Shawn staff user missing. Run with --seed first.")
    _mck208_end_active_live(school, class_id)
    try:
        school.game.end_game(class_id)
    except (KeyError, ValueError):
        pass
    live = school.start_live_class_session(class_id, int(teacher["id"]))
    session_id = int(live["id"])
    maple = school.game.find_student_by_codename(class_id, "Maple")
    if maple is None:
        raise SystemExit("No Maple on the demo class. Run with --seed first.")
    cedar = school.game.find_student_by_codename(class_id, "Cedar")
    if cedar is None:
        school.game.add_student(class_id, codename="Cedar")
        cedar = school.game.find_student_by_codename(class_id, "Cedar")
    pine = school.game.find_student_by_codename(class_id, "Pine")
    if pine is None:
        school.game.add_student(class_id, codename="Pine")
        pine = school.game.find_student_by_codename(class_id, "Pine")
    assert cedar is not None and pine is not None
    school.game.begin_game(class_id)
    school.game.clear_team_lock(class_id)
    for row in (maple, cedar, pine):
        school.join_live_class_session(
            session_id,
            int(row["id"]),
            codename=str(row["codename"]),
        )
    school.setup_live_session_groups(
        session_id,
        n_teams=2,
        mode="manual",
        present_ids=[int(maple["id"]), int(cedar["id"]), int(pine["id"])],
        assignments=[
            {"student_id": int(maple["id"]), "team_index": 0},
            {"student_id": int(cedar["id"]), "team_index": 0},
            {"student_id": int(pine["id"]), "team_index": 1},
        ],
    )
    school.ensure_live_session_items(session_id)
    wb = next(
        row
        for row in school.list_live_session_items(session_id)
        if str(row.get("kind") or "") == "whiteboard"
    )
    school.publish_live_session_item(
        session_id, int(wb["id"]), publish_mode=mode
    )
    grouped = mode == "group_shared"
    school.set_live_session_teacher_state(
        session_id,
        class_set=True,
        run_as_group=grouped,
        groups_configured=True,
        canvas_align="team" if grouped else "student",
        active_tab="canvas",
    )
    team_id = school.student_team_id_for_class(class_id, int(maple["id"]))
    for owner, name, x in (
        (str(int(maple["id"])), "Maple", 0.22),
        (str(int(cedar["id"])), "Cedar", 0.62),
    ):
        school.apply_live_canvas_presence(
            session_id,
            owner=owner,
            name=name,
            team_id=team_id,
            x=x,
            y=0.35,
            stroke_id=f"mck218-{owner}",
            point=[x, 0.35],
            as_teacher=False,
        )
    char_keys = list(school.game.character_keys(class_id).keys())
    if char_keys:
        school.game.set_character(class_id, int(maple["id"]), char_keys[0])
    maple_row = school.conn.execute(
        """
        SELECT visit_token FROM live_session_attendees
        WHERE live_session_id = ? AND student_id = ?
        ORDER BY id DESC LIMIT 1
        """,
        (session_id, int(maple["id"])),
    ).fetchone()
    token = str(maple_row["visit_token"] if maple_row else "")
    return class_id, session_id, token


def shoot_mck218(base: str, out_dir: Path, path: Path, state_path: Path) -> list[Path]:
    """MCK-218 formative whiteboard on real staff/student shells."""
    from playwright.sync_api import sync_playwright

    origin = assert_loopback(base if "://" in base else f"http://{base}").rstrip("/")
    class_id, _session_id, visit_token = prepare_mck218_group_whiteboard(path)
    staff_url = f"{origin}/staff/class/{class_id}?tab=live"
    out_dir.mkdir(parents=True, exist_ok=True)
    shots: list[Path] = []
    with sync_playwright() as playwright:
        browser = _launch(playwright)
        staff_ctx = browser.new_context(
            viewport={"width": 1280, "height": 900},
            storage_state=str(state_path) if state_path.exists() else None,
        )
        staff = staff_ctx.new_page()
        staff.goto(staff_url, wait_until="domcontentloaded")
        staff.locator('.live-content-tab[data-tab="canvas"]').click(timeout=15000)
        staff.locator("#formative-live-board .wb-live-name").first.wait_for(
            state="visible", timeout=60000
        )
        staff.locator("#formative-live-board .wb-live-tile").first.click()
        staff.locator("#wb-live-panel:not([hidden])").wait_for(state="visible", timeout=15000)
        staff.locator("#wb-live-undo").wait_for(state="visible", timeout=15000)
        teacher_path = out_dir / "mck218-teacher-1280.png"
        staff.screenshot(path=str(teacher_path), full_page=True)
        shots.append(teacher_path)
        staff_ctx.close()

        student_ctx = browser.new_context(viewport={"width": 390, "height": 900})
        student = student_ctx.new_page()
        student.goto(f"{origin}/student/s/{visit_token}", wait_until="domcontentloaded")
        for _ in range(12):
            _mck215_dismiss_catchup_pin(student)
            if student.locator("#canvas-pane:not([hidden])").count():
                break
            if "/student/mood" in student.url:
                student.locator('button[name="skip"]').click()
            elif "/student/character" in student.url:
                pick = student.locator('label:has(input[type="radio"])').first
                if pick.count():
                    pick.click()
                    student.wait_for_url("**/student/home**", timeout=30000)
            student.wait_for_timeout(1000)
        _mck215_dismiss_catchup_pin(student)
        student.locator("#canvas-pane:not([hidden])").wait_for(state="visible", timeout=90000)
        student.locator("#student-canvas").wait_for(state="visible", timeout=30000)
        student.evaluate(
            """() => {
              const canvas = document.getElementById('student-canvas');
              const stage = canvas && canvas.closest('.live-canvas-stage');
              if (canvas && stage) {
                window.dispatchEvent(new Event('resize'));
              }
            }"""
        )
        student.wait_for_timeout(1500)
        student_path = out_dir / "mck218-student-390.png"
        student.screenshot(path=str(student_path), full_page=True)
        shots.append(student_path)
        student_ctx.close()
        browser.close()
    return shots


def _mck272_open_student(page: object, origin: str, visit_token: str) -> None:
    """Land a student on the live home. Does not print the visit token."""
    page.goto(f"{origin}/student/s/{visit_token}", wait_until="domcontentloaded")  # type: ignore[attr-defined]
    for _ in range(12):
        _mck215_dismiss_catchup_pin(page)
        if "/student/home" in page.url and page.locator("#live-response").count():  # type: ignore[attr-defined]
            break
        if "/student/mood" in page.url:  # type: ignore[attr-defined]
            page.locator('button[name="skip"]').click()  # type: ignore[attr-defined]
        elif "/student/character" in page.url:  # type: ignore[attr-defined]
            pick = page.locator('label:has(input[type="radio"])').first  # type: ignore[attr-defined]
            if pick.count():
                pick.click()
                page.wait_for_url("**/student/home**", timeout=30000)  # type: ignore[attr-defined]
        page.wait_for_timeout(1000)  # type: ignore[attr-defined]
    _mck215_dismiss_catchup_pin(page)
    page.locator("#live-response").wait_for(state="visible", timeout=90000)  # type: ignore[attr-defined]


def _mck272_box_in_view(page: object, selector: str) -> dict[str, float]:
    """Return a control's box and whether it sits inside the viewport."""
    box = page.locator(selector).bounding_box()  # type: ignore[attr-defined]
    if not box:
        raise SystemExit(f"Missing box for {selector}")
    size = page.viewport_size or {"width": 0, "height": 0}  # type: ignore[attr-defined]
    bottom = float(box["y"] + box["height"])
    right = float(box["x"] + box["width"])
    metrics = {
        "x": float(box["x"]),
        "y": float(box["y"]),
        "width": float(box["width"]),
        "height": float(box["height"]),
        "bottom": bottom,
        "right": right,
        "viewport_width": float(size["width"]),
        "viewport_height": float(size["height"]),
    }
    if box["y"] < -1 or box["x"] < -1 or bottom > size["height"] + 1 or right > size["width"] + 1:
        raise SystemExit(f"{selector} is outside the viewport: {metrics}")
    return metrics


def _mck272_assert_open_panel(page: object, label: str) -> dict[str, float]:
    """Require a tall canvas, Undo in view, and no page scroll.

    The canvas fills the space under the toolbar down to the window.
    Its height stays at least 320px.

    Args:
        page: Playwright page with the teacher panel open.
        label: Viewport label used when a check fails.

    Returns:
        Measured canvas and scroll figures.
    """
    metrics = page.evaluate(  # type: ignore[attr-defined]
        """() => {
          const canvas = document.querySelector('#wb-live-panel-canvas');
          const undo = document.querySelector('#wb-live-undo');
          const slot = document.querySelector('#canvas-zone');
          const c = canvas.getBoundingClientRect();
          const u = undo.getBoundingClientRect();
          const root = document.scrollingElement;
          return {
            canvasH: c.height,
            canvasBottom: c.bottom,
            innerH: window.innerHeight,
            canvasCss: getComputedStyle(canvas).height,
            panelCss: getComputedStyle(canvas.parentElement).height,
            panelPos: getComputedStyle(canvas.parentElement).position,
            undoTop: u.top,
            undoBottom: u.bottom,
            undoH: u.height,
            scrollTop: root ? root.scrollTop : 0,
            docExtra: root ? root.scrollHeight - window.innerHeight : 0,
            slotExtra: slot ? slot.scrollHeight - slot.clientHeight : 0,
          };
        }"""
    )
    print("mck272 panel", label, metrics)
    if float(metrics["canvasH"]) < 320:
        raise SystemExit(f"{label} canvas is shorter than 320px: {metrics}")
    if (
        float(metrics["undoH"]) < 1
        or float(metrics["undoTop"]) < -1
        or float(metrics["undoBottom"]) > float(metrics["innerH"]) + 1
    ):
        raise SystemExit(f"{label} Undo is outside the window: {metrics}")
    if (
        float(metrics["scrollTop"]) > 1
        or float(metrics["docExtra"]) > 2
        or float(metrics["slotExtra"]) > 2
    ):
        raise SystemExit(f"{label} page scrolls: {metrics}")
    gap = float(metrics["innerH"]) - float(metrics["canvasBottom"])
    if gap > 40 or gap < -12:
        raise SystemExit(f"{label} canvas does not meet the window bottom: {metrics}")
    return metrics


def _mck272_draw_and_measure(page: object) -> dict[str, object]:
    """Drag a stroke and report whether live ink sits on the pointer.

    Args:
        page: Playwright page with ``#student-canvas`` visible.

    Returns:
        Rect delta plus the live-layer sample around the pointer.
    """
    canvas = page.locator("#student-canvas")  # type: ignore[attr-defined]
    canvas.wait_for(state="visible", timeout=30000)
    box = canvas.bounding_box()
    if not box or box["height"] < 40 or box["width"] < 40:
        raise SystemExit(f"Student board has no drawable box: {box}")
    x = box["x"] + box["width"] * 0.35
    y = box["y"] + box["height"] * 0.42
    page.mouse.move(x, y)  # type: ignore[attr-defined]
    page.mouse.down()  # type: ignore[attr-defined]
    page.mouse.move(x + min(120, box["width"] * 0.25), y, steps=12)  # type: ignore[attr-defined]
    page.wait_for_timeout(180)  # type: ignore[attr-defined]
    metrics = page.evaluate(  # type: ignore[attr-defined]
        """(pointer) => {
          const canvas = document.getElementById('student-canvas');
          const stage = canvas && canvas.closest('.live-canvas-stage');
          const ink = stage && stage.querySelector('canvas.live-canvas-ink');
          const hit = document.elementFromPoint(pointer.x, pointer.y);
          if (!canvas || !ink) return { error: 'missing ink layer' };
          const crect = canvas.getBoundingClientRect();
          const irect = ink.getBoundingClientRect();
          const countNear = (layer, box) => {
            const ctx = layer.getContext('2d');
            if (!ctx || layer.width < 2 || layer.height < 2) return { n: 0, near: 0 };
            const data = ctx.getImageData(0, 0, layer.width, layer.height).data;
            let n = 0;
            let near = 0;
            const step = 4;
            for (let i = 3; i < data.length; i += 4 * step) {
              if (data[i] < 24) continue;
              n += 1;
              const pixel = (i / 4) | 0;
              const px = pixel % layer.width;
              const py = Math.floor(pixel / layer.width);
              const cssX = box.left + (px / layer.width) * box.width;
              const cssY = box.top + (py / layer.height) * box.height;
              if (Math.abs(cssY - pointer.y) <= 14 && Math.abs(cssX - pointer.x) <= 140) near += 1;
              if (n > 800) break;
            }
            return { n, near };
          };
          const live = countNear(ink, irect);
          const committed = countNear(canvas, crect);
          return {
            deltaX: irect.left - crect.left,
            deltaY: irect.top - crect.top,
            deltaW: irect.width - crect.width,
            deltaH: irect.height - crect.height,
            canvasH: crect.height,
            inkH: irect.height,
            samples: live.n + committed.n,
            near: live.near + committed.near,
            liveNear: live.near,
            pointerY: pointer.y,
            hit: hit ? (hit.id || hit.className || hit.tagName) : '',
          };
        }""",
        {"x": x + min(120, box["width"] * 0.25), "y": y},
    )
    page.mouse.up()  # type: ignore[attr-defined]
    page.wait_for_timeout(200)  # type: ignore[attr-defined]
    if not isinstance(metrics, dict) or metrics.get("error"):
        raise SystemExit(f"Ink probe failed: {metrics}")
    if abs(float(metrics["deltaY"])) > 2 or abs(float(metrics["deltaH"])) > 2:
        raise SystemExit(f"Live ink layer is not pinned to the board: {metrics}")
    if int(metrics["near"]) < 1:
        raise SystemExit(f"Live ink is not under the pointer: {metrics}")
    return metrics


def _mck272_opaque_count(page: object) -> int:
    """Count painted pixels on the student board (committed or live)."""
    count = page.evaluate(  # type: ignore[attr-defined]
        """() => {
          const canvas = document.getElementById('student-canvas');
          const stage = canvas && canvas.closest('.live-canvas-stage');
          const layers = [];
          if (canvas) layers.push(canvas);
          const ink = stage && stage.querySelector('canvas.live-canvas-ink');
          if (ink) layers.push(ink);
          let n = 0;
          for (const layer of layers) {
            const ctx = layer.getContext('2d');
            if (!ctx || layer.width < 2) continue;
            const data = ctx.getImageData(0, 0, layer.width, layer.height).data;
            for (let i = 3; i < data.length; i += 16) {
              if (data[i] > 24) n += 1;
            }
          }
          return n;
        }"""
    )
    return int(count or 0)


def prepare_mck272(path: Path) -> dict[str, object]:
    """Start a live class with two teammates and no whiteboard published yet.

    Visit tokens stay in the returned dict for navigation. Callers must not
    print them.

    Args:
        path: LMS sqlite path used by the running dev server.

    Returns:
        Class id, session id, and visit tokens keyed by roster name.
    """
    sys.path.insert(0, str(LMS_DIR))
    os.environ["LLOVES_DB"] = str(path)
    os.environ.setdefault("LOCAL_DEV_LOGIN", "1")
    from app import create_app

    app = create_app(db_path=path, testing=True)
    school = app.config["SCHOOL_DB"]
    class_id = shawn_class_id(path)
    teacher = school.get_user_by_email(staff_shawn_email(path))
    if teacher is None:
        raise SystemExit("Shawn staff user missing. Run with --seed first.")
    _mck208_end_active_live(school, class_id)
    try:
        school.game.end_game(class_id)
    except (KeyError, ValueError):
        pass
    live = school.start_live_class_session(class_id, int(teacher["id"]))
    session_id = int(live["id"])
    rows = {}
    for name in ("Maple", "Cedar", "Pine"):
        row = school.game.find_student_by_codename(class_id, name)
        if row is None:
            school.game.add_student(class_id, codename=name)
            row = school.game.find_student_by_codename(class_id, name)
        if row is None:
            raise SystemExit(f"Demo roster is missing {name}.")
        rows[name] = row
    school.game.begin_game(class_id)
    school.game.clear_team_lock(class_id)
    for row in rows.values():
        school.join_live_class_session(
            session_id,
            int(row["id"]),
            codename=str(row["codename"]),
        )
    school.setup_live_session_groups(
        session_id,
        n_teams=2,
        mode="manual",
        present_ids=[int(rows[name]["id"]) for name in ("Maple", "Cedar", "Pine")],
        assignments=[
            {"student_id": int(rows["Maple"]["id"]), "team_index": 0},
            {"student_id": int(rows["Cedar"]["id"]), "team_index": 0},
            {"student_id": int(rows["Pine"]["id"]), "team_index": 1},
        ],
    )
    school.ensure_live_session_items(session_id)
    school.set_live_session_teacher_state(
        session_id,
        class_set=True,
        run_as_group=True,
        groups_configured=True,
        active_tab="canvas",
    )
    tokens: dict[str, str] = {}
    for name, row in rows.items():
        found = school.conn.execute(
            """
            SELECT visit_token FROM live_session_attendees
            WHERE live_session_id = ? AND student_id = ?
            ORDER BY id DESC LIMIT 1
            """,
            (session_id, int(row["id"])),
        ).fetchone()
        tokens[name] = str(found["visit_token"] if found else "")
    return {
        "class_id": class_id,
        "session_id": session_id,
        "tokens": tokens,
    }


def publish_mck272_whiteboard(
    path: Path, session_id: int, *, mode: str = "group_shared"
) -> None:
    """Publish the session whiteboard to the group or to each student.

    Args:
        path: LMS sqlite path used by the running dev server.
        session_id: Active live class session.
        mode: ``group_shared`` or ``individual``.
    """
    sys.path.insert(0, str(LMS_DIR))
    os.environ["LLOVES_DB"] = str(path)
    os.environ.setdefault("LOCAL_DEV_LOGIN", "1")
    from app import create_app

    app = create_app(db_path=path, testing=True)
    school = app.config["SCHOOL_DB"]
    wb = next(
        row
        for row in school.list_live_session_items(session_id)
        if str(row.get("kind") or "") == "whiteboard"
    )
    school.publish_live_session_item(
        session_id, int(wb["id"]), publish_mode="group_shared"
    )
    school.set_live_session_teacher_state(
        session_id,
        class_set=True,
        run_as_group=True,
        groups_configured=True,
        canvas_align="team",
        active_tab="canvas",
    )


def mark_second_teammate_drew_and_left(path: Path, session_id: int) -> None:
    """Second student on the first team draws, then leaves.

    The shown legend should still list them. This does not print names
    or visit tokens.

    Args:
        path: LMS sqlite path used by the running dev server.
        session_id: Active live class session.
    """
    sys.path.insert(0, str(LMS_DIR))
    os.environ["LLOVES_DB"] = str(path)
    os.environ.setdefault("LOCAL_DEV_LOGIN", "1")
    from app import create_app

    app = create_app(db_path=path, testing=True)
    school = app.config["SCHOOL_DB"]
    rows = school.list_live_session_team_members(int(session_id), 0)
    ids = [
        int(row["student_id"])
        for row in rows
        if row.get("student_id") not in (None, "")
    ]
    if len(ids) < 2:
        raise SystemExit("The first team needs two students before a leave.")
    leaver = ids[1]
    school.append_live_board_ops(
        int(session_id),
        "team:0",
        owner=str(leaver),
        ops=[
            {
                "type": "text_upsert",
                "id": "kept-ink",
                "text": "kept",
                "x": 0.55,
                "y": 0.62,
            }
        ],
    )
    school.mark_live_session_attendee_left(int(session_id), student_id=leaver)


def shoot_mck272(base: str, out_dir: Path, path: Path, state_path: Path) -> list[Path]:
    """MCK-272: one board, hidden until publish, fitted, named, in sync.

    Args:
        base: Loopback origin.
        out_dir: Directory for PNG files.
        path: LMS sqlite path.
        state_path: Staff storageState.

    Returns:
        Written screenshot paths.
    """
    from playwright.sync_api import sync_playwright

    origin = assert_loopback(base if "://" in base else f"http://{base}").rstrip("/")
    prepared = prepare_mck272(path)
    class_id = int(prepared["class_id"])
    session_id = int(prepared["session_id"])
    tokens = prepared["tokens"]
    if not isinstance(tokens, dict):
        raise SystemExit("Demo visit tokens were not prepared.")
    staff_url = f"{origin}/staff/class/{class_id}?tab=live"
    out_dir.mkdir(parents=True, exist_ok=True)
    shots: list[Path] = []
    gone = (
        "#live-canvas-stub",
        "#live-whiteboard-always-names",
        "#live-whiteboard-projector-names",
        "#wb-live-always-names",
    )
    with sync_playwright() as playwright:
        browser = _launch(playwright)
        staff_ctx = browser.new_context(
            viewport={"width": 1280, "height": 800},
            storage_state=str(state_path) if state_path.exists() else None,
        )
        staff = staff_ctx.new_page()
        staff.goto(staff_url, wait_until="domcontentloaded")
        staff.locator('.live-content-tab[data-tab="canvas"]').click(timeout=15000)
        staff.locator('[data-surface-publish="canvas"]').wait_for(state="visible", timeout=30000)
        staff.wait_for_timeout(2500)
        if staff.locator("#formative-live-board:not([hidden])").count():
            raise SystemExit("Whiteboard is visible before Publish.")
        for selector in gone:
            if staff.locator(selector).count():
                raise SystemExit(f"Removed control is still in the page: {selector}")
        before = out_dir / "mck272-before-publish-1280x800.png"
        staff.screenshot(path=str(before))
        shots.append(before)

        maple_ctx = browser.new_context(viewport={"width": 1280, "height": 800})
        cedar_ctx = browser.new_context(viewport={"width": 1280, "height": 800})
        maple = maple_ctx.new_page()
        cedar = cedar_ctx.new_page()
        _mck272_open_student(maple, origin, str(tokens["Maple"]))
        _mck272_open_student(cedar, origin, str(tokens["Cedar"]))
        maple.wait_for_timeout(1500)
        if maple.locator("#canvas-pane:not([hidden])").count():
            raise SystemExit("Student board is visible before Publish.")
        hidden_student = out_dir / "mck272-student-before-publish-1280x800.png"
        maple.screenshot(path=str(hidden_student))
        shots.append(hidden_student)

        publish_mck272_whiteboard(path, session_id)
        staff.locator("#formative-live-board:not([hidden]) .wb-live-name").first.wait_for(
            state="visible", timeout=30000
        )
        names = staff.locator("#formative-live-board .wb-live-name").all_inner_texts()
        labels = [part.strip() for part in names if part.strip()]
        if labels != ["Team 1", "Team 2"] and sorted(labels) != ["Team 1", "Team 2"]:
            raise SystemExit(f"Gallery labels are not the team names: {labels}")
        for label in labels:
            if label.startswith("Student "):
                raise SystemExit(f"Gallery used a placeholder name: {label}")
        gallery = out_dir / "mck272-gallery-1280x800.png"
        staff.screenshot(path=str(gallery))
        shots.append(gallery)

        opened = False
        for _ in range(4):
            tile = staff.locator("#formative-live-board .wb-live-tile").first
            tile.click(timeout=5000)
            try:
                staff.locator("#wb-live-panel:not([hidden]) #wb-live-undo").wait_for(
                    state="visible", timeout=4000
                )
                opened = True
                break
            except Exception:
                continue
        if not opened:
            raise SystemExit("Opening a gallery card did not show the board tools.")
        for selector in ("#wb-live-pen", "#wb-live-text", "#wb-live-erase", "#wb-live-undo"):
            _mck272_box_in_view(staff, selector)
        _mck272_assert_open_panel(staff, "team-1280x800")
        panel = out_dir / "mck272-panel-1280x800.png"
        staff.screenshot(path=str(panel))
        shots.append(panel)

        staff.set_viewport_size({"width": 1366, "height": 768})
        staff.wait_for_timeout(400)
        for selector in ("#wb-live-pen", "#wb-live-text", "#wb-live-erase", "#wb-live-undo"):
            _mck272_box_in_view(staff, selector)
        _mck272_assert_open_panel(staff, "team-1366x768")
        short = out_dir / "mck272-panel-1366x768.png"
        staff.screenshot(path=str(short))
        shots.append(short)

        maple.locator("#canvas-pane:not([hidden]) #student-canvas").wait_for(
            state="visible", timeout=30000
        )
        cedar.locator("#canvas-pane:not([hidden]) #student-canvas").wait_for(
            state="visible", timeout=30000
        )
        for student, width, height, tag in (
            (maple, 1280, 800, "1280x800"),
            (maple, 1366, 768, "1366x768"),
        ):
            student.set_viewport_size({"width": width, "height": height})
            student.wait_for_timeout(300)
            for selector in (
                "#student-canvas-pen",
                "#student-canvas-line",
                "#student-canvas-text",
                "#student-canvas-undo",
            ):
                _mck272_box_in_view(student, selector)
            if tag == "1366x768":
                fitted = out_dir / f"mck272-student-toolbar-{tag}.png"
                student.screenshot(path=str(fitted))
                shots.append(fitted)
        maple.set_viewport_size({"width": 1280, "height": 800})
        cedar.set_viewport_size({"width": 1280, "height": 800})
        ink = _mck272_draw_and_measure(maple)
        print("mck272 ink", {key: ink[key] for key in ("deltaX", "deltaY", "deltaW", "deltaH", "near", "samples")})
        drawing = out_dir / "mck272-student-ink-1280x800.png"
        maple.screenshot(path=str(drawing))
        shots.append(drawing)
        synced = False
        for _ in range(12):
            if _mck272_opaque_count(cedar) > 0:
                synced = True
                break
            cedar.wait_for_timeout(1000)
        if not synced:
            raise SystemExit("Teammate board did not receive the shared stroke.")
        team = out_dir / "mck272-team-sync-1280x800.png"
        cedar.screenshot(path=str(team))
        shots.append(team)

        _mck272_republish(staff, origin, path, session_id, "individual")
        staff.set_viewport_size({"width": 1280, "height": 800})
        staff.reload(wait_until="domcontentloaded")
        staff.locator('.live-content-tab[data-tab="canvas"]').click(timeout=15000)
        staff.locator("#formative-live-board .wb-live-name").first.wait_for(
            state="visible", timeout=30000
        )
        individual_names = [
            part.strip()
            for part in staff.locator("#formative-live-board .wb-live-name").all_inner_texts()
            if part.strip()
        ]
        print("mck272 individual names", individual_names)
        maple_tile = staff.locator("#formative-live-board .wb-live-tile", has_text="Maple").first
        maple_tile.wait_for(state="visible", timeout=15000)
        maple_tile.click()
        staff.locator("#wb-live-panel:not([hidden]) #wb-live-undo").wait_for(
            state="visible", timeout=15000
        )
        for width, height, tag in ((1280, 800, "1280x800"), (1366, 768, "1366x768")):
            staff.set_viewport_size({"width": width, "height": height})
            staff.wait_for_timeout(400)
            for selector in ("#wb-live-pen", "#wb-live-text", "#wb-live-erase", "#wb-live-undo"):
                _mck272_box_in_view(staff, selector)
            _mck272_assert_open_panel(staff, f"individual-{tag}")
            panel_shot = out_dir / f"mck272-individual-panel-{tag}.png"
            staff.screenshot(path=str(panel_shot))
            shots.append(panel_shot)

        maple.set_viewport_size({"width": 1280, "height": 800})
        _mck272_open_student(maple, origin, str(tokens["Maple"]))
        maple.locator("#canvas-pane:not([hidden]) #student-canvas").wait_for(
            state="visible", timeout=30000
        )
        solo_ink = _mck272_draw_and_measure(maple)
        print(
            "mck272 solo ink",
            {key: solo_ink[key] for key in ("deltaX", "deltaY", "deltaW", "deltaH", "near", "samples")},
        )
        solo_shot = out_dir / "mck272-individual-ink-1280x800.png"
        maple.screenshot(path=str(solo_shot))
        shots.append(solo_shot)
        solo_keys: list[str] = []
        import sqlite3

        for _ in range(12):
            with sqlite3.connect(path) as conn:
                rows = conn.execute(
                    "SELECT DISTINCT board_key FROM board_ops"
                ).fetchall()
            keys = [str(row[0]) for row in rows]
            solo_keys = [key for key in keys if key.startswith("solo:")]
            banned = [key for key in keys if key.startswith("student:") or key.startswith("fb:")]
            if banned:
                raise SystemExit(f"Individual ink used a removed board key: {banned}")
            if solo_keys:
                break
            maple.wait_for_timeout(1000)
        if not solo_keys:
            raise SystemExit("Individual stroke did not save a solo: board key.")
        print("mck272 solo keys", solo_keys)
        staff.set_viewport_size({"width": 1280, "height": 800})
        staff.reload(wait_until="domcontentloaded")
        staff.locator('.live-content-tab[data-tab="canvas"]').click(timeout=15000)
        staff.locator("#formative-live-board .wb-live-tile", has_text="Maple").first.wait_for(
            state="visible", timeout=30000
        )
        staff.wait_for_timeout(1500)
        gallery_shot = out_dir / "mck272-individual-gallery-1280x800.png"
        staff.screenshot(path=str(gallery_shot))
        shots.append(gallery_shot)
        maple_ctx.close()
        cedar_ctx.close()
        staff_ctx.close()
        browser.close()
    catchup_meta = prepare_mck581_catchup(path)
    shots.extend(_mck581_shoot_catchup_board(base, out_dir, path, catchup_meta))
    return shots


def _mck272_republish(page: object, origin: str, path: Path, session_id: int, mode: str) -> None:
    """Ask the running server to publish the whiteboard again.

    A second process writing sqlite does not update the server's copy of
    the live item. This posts to the staff publish route instead.

    Args:
        page: Logged-in staff page. Its request context carries the cookie.
        origin: Loopback origin.
        path: LMS sqlite path.
        session_id: Active live class session.
        mode: ``individual`` or ``group_shared``.
    """
    with sqlite3.connect(path) as conn:
        row = conn.execute(
            """
            SELECT id FROM live_session_items
            WHERE live_session_id = ? AND kind = 'whiteboard'
            ORDER BY id DESC LIMIT 1
            """,
            (int(session_id),),
        ).fetchone()
    if row is None:
        raise SystemExit("Whiteboard item is missing.")
    response = page.request.post(  # type: ignore[attr-defined]
        f"{origin}/api/live-sessions/{int(session_id)}/items/{int(row[0])}/publish",
        data=json.dumps({"publish_mode": mode}),
        headers={"Content-Type": "application/json"},
    )
    if response.status != 200:
        raise SystemExit(f"Republish {mode} failed with status {response.status}.")


def _mck273_publish_one_answer(school, session_id: int, module: str, slot: str, student_id: int) -> None:
    """Publish one individual item and one roster answer. Does not log codes."""
    now = "2026-10-14T13:20:00"
    conn = school.conn
    conn.execute(
        """
        UPDATE live_class_sessions
        SET teacher_state_json = ?
        WHERE id = ?
        """,
        (json.dumps({"live_module": module, "live_slot": slot}), int(session_id)),
    )
    prompt_id = conn.execute(
        """
        INSERT INTO live_session_prompts (
            live_session_id, slide_index, kind, payload, created_at, updated_at
        ) VALUES (?, 1, 'poll', '{}', ?, ?)
        """,
        (int(session_id), now, now),
    ).lastrowid
    conn.execute(
        """
        INSERT INTO live_session_items (
            live_session_id, placement_key, item_id, stage, kind, item_json,
            prompt_id, status, publish_mode, response_mode, published_at,
            created_at, updated_at
        ) VALUES (?, 'q0', 'q0', 'round', 'poll', ?, ?, 'closed',
                  'individual', 'individual', ?, ?, ?)
        """,
        (
            int(session_id),
            json.dumps({"text": "q0", "type": "mc", "options": [{"text": "A"}]}),
            prompt_id,
            now,
            now,
            now,
        ),
    )
    conn.execute(
        """
        INSERT INTO live_session_responses (
            prompt_id, student_id, response_json, created_at, updated_at
        ) VALUES (?, ?, '{}', ?, ?)
        """,
        (int(prompt_id), int(student_id), now, now),
    )
    conn.commit()


def _mck273_end_with_answer(
    school, class_id: int, teacher_id: int, student_id: int, module: str, slot: str, *, is_test: bool
) -> str:
    """Start, publish one answer, and End. Return the live join code."""
    active = school.get_active_live_session_for_class(int(class_id))
    if active is not None:
        school.end_live_class_session(int(active["id"]))
    live = school.start_live_class_session(int(class_id), int(teacher_id), is_test=is_test)
    _mck273_publish_one_answer(school, int(live["id"]), module, slot, student_id)
    join_code = str(live.get("session_code") or "")
    school.finish_live_class(
        int(class_id),
        celebrate=True,
        live_run=True,
    )
    return join_code


def _mck273_stored_code(school, class_id: int, module: str, slot: str, *, is_test: bool) -> str:
    """Catch-up code stored for one slot. Empty when the row is missing."""
    row = school.conn.execute(
        """
        SELECT portal_join_code FROM catchup_links
        WHERE class_id = ? AND live_module = ? AND live_slot = ?
          AND COALESCE(is_test, 0) = ?
        """,
        (int(class_id), module, slot, 1 if is_test else 0),
    ).fetchone()
    if row is None:
        return ""
    return str(row["portal_join_code"] or "")


def _mck273_session_shaped_code() -> str:
    """A structured catch-up code that is also a legal live join code."""
    sys.path.insert(0, str(LMS_DIR))
    from catchup_portal_code import decode_portal_join_code, mint_portal_join_code
    from codes import SESSION_CODE_ALPHABET, is_offensive_code

    for module in ("M2", "M3", "M4", "M5", "M6", "M7", "M8", "M9"):
        for slot in ("C2", "C3", "C4"):
            for _ in range(12):
                code = mint_portal_join_code("MCF3M", module, slot)
                if (
                    decode_portal_join_code(code) is not None
                    and all(ch in SESSION_CODE_ALPHABET for ch in code)
                    and not is_offensive_code(code)
                ):
                    return code
    raise SystemExit("could not mint a session-shaped catch-up code")


def _mck273_course_pin(school, class_id: int, student_id: int, blocked: str) -> str:
    """Set a 4-digit course PIN that is not the join code. Do not log it."""
    import secrets

    sys.path.insert(0, str(LMS_DIR))
    from codes import SESSION_CODE_ALPHABET

    digits = "".join(ch for ch in SESSION_CODE_ALPHABET if ch.isdigit())
    pin = blocked
    while pin == blocked or len(pin) != 4:
        pin = "".join(secrets.choice(digits) for _ in range(4))
    school.set_student_pin(int(class_id), int(student_id), pin, pin_set_by="teacher")
    school.conn.execute(
        "UPDATE classes SET require_catchup_pin_change = 0 WHERE id = ?",
        (int(class_id),),
    )
    school.conn.commit()
    return pin


def shoot_mck273(base: str, out_dir: Path, path: Path, widths: list[int]) -> list[Path]:
    """Start and end a class, then open catch-up with that same join code.

    Also checks rerun, collision, live-before-catch-up, test-class delete,
    and sign-out. Join codes and PINs are not written to the log or filenames.

    Args:
        base: Loopback origin.
        out_dir: Artifact directory.
        path: LMS sqlite path.
        widths: Viewport widths in pixels.

    Returns:
        PNG paths written.
    """
    from playwright.sync_api import sync_playwright

    origin = assert_loopback(base if "://" in base else f"http://{base}").rstrip("/")
    school = _mck208_school(path)
    class_id = shawn_class_id(path)
    teacher = school.get_user_by_email(SHAWN_EMAIL)
    student = school.game.find_student_by_codename(class_id, "Maple")
    if teacher is None or student is None:
        raise SystemExit("MCK-273 shoot needs Shawn's class and Maple. Run with --seed.")
    teacher_id = int(teacher["id"])
    student_id = int(student["id"])
    notes: list[str] = []

    join_code = _mck273_end_with_answer(
        school, class_id, teacher_id, student_id, "M8", "C2", is_test=False
    )
    stored = _mck273_stored_code(school, class_id, "M8", "C2", is_test=False)
    if not join_code or join_code != stored:
        raise SystemExit("catch-up code did not match the live join code")
    notes.append("end stores the live join code")

    pin = _mck273_course_pin(school, class_id, student_id, join_code)
    out_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    width = int(widths[0]) if widths else 1280
    with sync_playwright() as playwright:
        browser = _launch(playwright)
        context = browser.new_context(viewport={"width": width, "height": 900})
        page = context.new_page()

        def _blocked(dialog) -> None:
            """Fail if the join form alerts instead of sending the code."""
            dialog.dismiss()
            raise SystemExit("join form blocked the code before the server saw it")

        page.on("dialog", _blocked)
        page.goto(f"{origin}/", wait_until="domcontentloaded")
        page.locator("#code").fill(join_code)
        page.locator("#student-name").fill("Maple")
        page.locator("form#student-code-panel button[type='submit']").click()
        page.wait_for_url("**/student/catchup**", timeout=30000)
        landing_pin = page.locator("#landing_pin")
        if landing_pin.count():
            landing_pin.fill(pin)
            page.locator(".catchup-landing button.cl-btn-primary").click()
        page.get_by_text("Pick a class to catch up on").wait_for(state="visible", timeout=30000)
        dashboard = out_dir / f"mck273-catchup-dashboard-{width}.png"
        page.screenshot(path=str(dashboard), full_page=True)
        written.append(dashboard)
        notes.append("same code opens the catch-up dashboard")

        page.goto(f"{origin}/student/catchup/sign-out", wait_until="domcontentloaded")
        page.locator("#code").wait_for(state="visible", timeout=30000)
        if "student_code=" in page.url or "code=" in page.url:
            raise SystemExit("sign-out URL still carries a join code")
        if page.locator("#code").input_value().strip():
            raise SystemExit("sign-out left a code in the join field")
        signed_out = out_dir / f"mck273-sign-out-landing-{width}.png"
        page.screenshot(path=str(signed_out), full_page=True)
        written.append(signed_out)
        notes.append("sign-out URL has no join code")
        context.close()

        replacement = _mck273_end_with_answer(
            school, class_id, teacher_id, student_id, "M8", "C2", is_test=False
        )
        stored_again = _mck273_stored_code(school, class_id, "M8", "C2", is_test=False)
        if replacement == join_code or replacement != stored_again:
            raise SystemExit("rerun did not replace the catch-up code")
        if school.resolve_catchup_link_by_portal_code(join_code) is not None:
            raise SystemExit("the replaced catch-up code still resolves")
        notes.append("rerun replaces the catch-up code")

        sys.path.insert(0, str(LMS_DIR))
        from codes import SESSION_CODE_ALPHABET, is_offensive_code, pick_session_code
        import secrets

        calls = {"n": 0}

        def generate(length: int) -> str:
            """Offer the open catch-up code once, then a different code."""
            calls["n"] += 1
            if calls["n"] == 1:
                return stored_again
            while True:
                nxt = "".join(secrets.choice(SESSION_CODE_ALPHABET) for _ in range(int(length)))
                if nxt != stored_again and not is_offensive_code(nxt):
                    return nxt

        minted = pick_session_code(
            lambda candidate: school.catchup_join_code_reserved(candidate)
            or school.active_session_code_taken(candidate)
            or school.class_live_code_taken(candidate),
            school.count_active_live_sessions(),
            generate=generate,
        )
        if minted == stored_again or calls["n"] < 2:
            raise SystemExit("join code collided with an open catch-up code")
        notes.append("open catch-up code is not reissued")

        live = school.start_live_class_session(class_id, teacher_id, is_test=False)
        shaped = _mck273_session_shaped_code()
        school.conn.execute(
            "UPDATE live_class_sessions SET session_code = ? WHERE id = ?",
            (shaped, int(live["id"])),
        )
        school.conn.commit()
        live_context = browser.new_context(viewport={"width": width, "height": 900})
        live_page = live_context.new_page()
        live_page.goto(f"{origin}/", wait_until="domcontentloaded")
        live_page.locator("#code").fill(shaped)
        live_page.locator("#student-name").fill("Maple")
        live_page.locator("form#student-code-panel button[type='submit']").click()
        live_page.wait_for_url("**/student/mood**", timeout=30000)
        if "/student/catchup" in live_page.url:
            raise SystemExit("live join code was treated as catch-up")
        live_page.locator("#mood-form").wait_for(state="visible", timeout=30000)
        mood = out_dir / f"mck273-live-code-wins-{width}.png"
        live_page.screenshot(path=str(mood), full_page=True)
        written.append(mood)
        notes.append("live join code wins at sign-in")
        live_context.close()
        school.end_live_class_session(int(live["id"]))

        test_code = _mck273_end_with_answer(
            school, class_id, teacher_id, student_id, "M8", "C3", is_test=True
        )
        test_stored = _mck273_stored_code(school, class_id, "M8", "C3", is_test=True)
        if not test_code or test_code != test_stored:
            raise SystemExit("test-class catch-up code did not match")
        if school.resolve_catchup_link_by_portal_code(test_code) is None:
            raise SystemExit("test-class code did not resolve")
        session_row = school.conn.execute(
            """
            SELECT id FROM live_class_sessions
            WHERE class_id = ? AND COALESCE(is_test, 0) = 1
            ORDER BY id DESC LIMIT 1
            """,
            (class_id,),
        ).fetchone()
        school.delete_test_live_class(class_id, int(session_row["id"]))
        if school.resolve_catchup_link_by_portal_code(test_code) is not None:
            raise SystemExit("deleting the test class left the code working")
        notes.append("deleting the test class revokes the code")
        browser.close()

    log_path = out_dir / "mck273-checks.log"
    log_path.write_text("\n".join(notes) + "\n", encoding="utf-8")
    written.append(log_path)
    return written


def _mck281_blank_identity(page) -> None:
    """Hide join codes and roster names, and stop the live poll before a shot.

    CSS hides identity text. Timers are cleared so a poll cannot replace the
    card while Playwright is capturing it. The function does not write into
    nodes the poll owns.
    """
    page.evaluate(
        """() => {
          const style = document.createElement("style");
          style.setAttribute("data-mck281-shot", "1");
          style.textContent = [
            "#ap-join-billboard-code, #ap-join-billboard { font-size: 0 !important; color: transparent !important; }",
            ".live-group-setup-teams, #me-name, #me-team-list, .student-group-strip,",
            ".me-team-list, .rank-turn-by, .group-submit-last { display: none !important; }",
            "*, *::before, *::after { animation: none !important; transition: none !important; }",
          ].join("");
          document.head.appendChild(style);
          document.title = "Class";
          const newest = window.setTimeout(() => {}, 0);
          for (let id = 0; id <= newest; id += 1) {
            window.clearTimeout(id);
            window.clearInterval(id);
          }
          window.setTimeout = () => 0;
          window.setInterval = () => 0;
        }"""
    )


def _mck281_shot(locator, path: Path) -> None:
    """Screenshot one locator after the live poll has been stopped.

    Args:
        locator: Playwright locator for the card.
        path: PNG path.
    """
    last = None
    page = locator.page
    for _ in range(4):
        try:
            locator.wait_for(state="visible", timeout=15000)
            locator.evaluate(
                "el => el.scrollIntoView({block: 'center', inline: 'nearest'})"
            )
            page.wait_for_timeout(200)
            box = locator.bounding_box()
            vp = page.viewport_size or {"width": 1280, "height": 900}
            if not box or box["width"] < 8 or box["height"] < 8:
                raise RuntimeError("rank card has no box")
            x = max(0, box["x"])
            y = max(0, box["y"])
            right = min(float(vp["width"]), box["x"] + box["width"])
            bottom = min(float(vp["height"]), box["y"] + box["height"])
            if right - x < 8 or bottom - y < 8:
                raise RuntimeError("rank card is off screen")
            page.screenshot(
                path=str(path),
                clip={"x": x, "y": y, "width": right - x, "height": bottom - y},
            )
            return
        except Exception as exc:
            last = exc
            page.wait_for_timeout(400)
    raise SystemExit("could not capture the rank card") from last


def prepare_mck281_teacher(path: Path, origin: str) -> dict[str, int | str]:
    """Save one unpublished group rank as together and return the teacher URL.

    The stored ``group_rank_mode`` stays ``together``. The questions tab
    should show Take turns with no Rank together control.

    Args:
        path: Sqlite path the dev server uses.
        origin: Loopback LMS origin.

    Returns:
        ``class_id``, ``session_id``, ``live_item_id``, and ``teacher_url``.
    """
    school = _mck208_school(path)
    class_id = shawn_class_id(path)
    teacher = school.get_user_by_email(SHAWN_EMAIL)
    if teacher is None:
        raise SystemExit("Shawn staff user missing. Run with --seed first.")
    maple = school.game.find_student_by_codename(class_id, "Maple")
    cedar = school.game.find_student_by_codename(class_id, "Cedar")
    if maple is None or cedar is None:
        raise SystemExit("Demo roster missing. Run with --seed first.")
    _mck208_end_active_live(school, class_id)
    try:
        school.game.end_game(class_id)
    except (KeyError, ValueError):
        pass
    school.game.clear_team_lock(class_id)
    live = school.start_live_class_session(class_id, int(teacher["id"]))
    session_id = int(live["id"])
    school.set_live_session_teacher_state(
        session_id,
        stage="round",
        live_module="M1",
        live_slot="C1",
        page_id="round_1",
        class_set=True,
    )
    school.game.begin_game(class_id)
    maple_id = int(maple["id"])
    cedar_id = int(cedar["id"])
    school.setup_live_session_groups(
        session_id,
        n_teams=2,
        mode="manual",
        present_ids=[maple_id, cedar_id],
        assignments=[
            {"student_id": maple_id, "team_index": 0},
            {"student_id": cedar_id, "team_index": 1},
        ],
    )
    membership = school.game.team_membership_index(class_id).get("by_student") or {}
    if maple_id not in membership or cedar_id not in membership:
        raise SystemExit("demo roster is not on a team")
    school.ensure_live_session_items(session_id)
    placement = school.add_staff_question_to_class_playlist(
        class_id,
        "M1",
        "C1",
        question_type="rank",
        text="Rank these representations.",
        page_number=4,
        stage="round",
        options=["A graph", "A table", "An equation", "Two points"],
    )
    items = school.ensure_live_session_items(session_id)
    row = next(item for item in items if item["item_id"] == placement["item_id"])
    live_item_id = int(row["id"])
    school.update_live_session_item_settings(
        session_id,
        live_item_id,
        group_rank_mode="together",
        publish_mode="group_submit",
    )
    saved = school.get_live_session_item(session_id, live_item_id)
    if saved["item"].get("group_rank_mode") != "together":
        raise SystemExit("saved rank mode was rewritten before open")
    base = assert_loopback(origin if "://" in origin else f"http://{origin}").rstrip("/")
    return {
        "class_id": class_id,
        "session_id": session_id,
        "live_item_id": live_item_id,
        "teacher_url": f"{base}/staff/class/{class_id}?tab=live&live_session_id={session_id}",
    }


def _mck281_seat_on_team(school, class_id: int) -> None:
    """Seat the demo student on a team after the local-dev seed.

    That seed removes one roster row from ``game_memberships`` on every
    app boot. A group rank card only runs Take turns for a student who
    is on a team.

    Args:
        school: SchoolDB bound to the dev sqlite.
        class_id: Demo class id.
    """
    primary = school.game.find_student_by_codename(class_id, "Maple")
    partner = school.game.find_student_by_codename(class_id, "Cedar")
    if primary is None or partner is None:
        raise SystemExit("Demo roster missing. Run with --seed first.")
    primary_id = int(primary["id"])
    if school.student_team_id_for_class(class_id, primary_id) is not None:
        return
    partner_id = int(partner["id"])
    team_id = school.student_team_id_for_class(class_id, partner_id)
    if team_id is None:
        raise SystemExit("demo roster is not on a team")
    game = school.game
    with game._lock:
        game_row = game.conn.execute(
            "SELECT id FROM games WHERE class_id = ? AND status != 'ended'",
            (int(class_id),),
        ).fetchone()
        if game_row is None:
            raise SystemExit("demo roster is not on a team")
        game.conn.execute(
            """
            INSERT OR IGNORE INTO game_memberships (game_id, team_id, student_id)
            VALUES (?, ?, ?)
            """,
            (int(game_row["id"]), int(team_id), primary_id),
        )
        game.conn.commit()
    cache = getattr(game, "_team_index_cache", None)
    if isinstance(cache, dict):
        cache.pop(int(class_id), None)


def _mck281_student_url(path: Path, origin: str, session_id: int, live_item_id: int) -> str:
    """Publish the saved rank and return one student's live URL.

    Publish leaves the stored together token in place.

    Args:
        path: Sqlite path the dev server uses.
        origin: Loopback LMS origin.
        session_id: Active live session.
        live_item_id: Unpublished rank lifecycle id.
    """
    sys.path.insert(0, str(LMS_DIR))
    os.environ["LLOVES_DB"] = str(path)
    os.environ["LOCAL_DEV_LOGIN"] = "1"
    from app import create_app

    app = create_app(db_path=path, testing=True)
    school = app.config["SCHOOL_DB"]
    class_id = int(school.get_live_session(session_id)["class_id"])
    _mck281_seat_on_team(school, class_id)
    school.publish_live_session_item(session_id, live_item_id, publish_mode="group_submit")
    saved = school.get_live_session_item(session_id, live_item_id)
    if saved["item"].get("group_rank_mode") != "together":
        raise SystemExit("publish rewrote the saved rank mode")
    if school._group_rank_mode(saved) != "turns":
        raise SystemExit("saved rank did not open as take turns")
    class_id = int(school.get_live_session(session_id)["class_id"])
    live = school.get_live_session(session_id)
    student = school.game.find_student_by_codename(class_id, "Maple")
    if student is None or live is None:
        raise SystemExit("Demo roster missing. Run with --seed first.")
    code = str(live.get("session_code") or "")
    client = app.test_client()
    client.post("/auth/student-code", data={"code": code, "name": "Maple"}, follow_redirects=True)
    client.post("/student/mood", data={"mood": "good"}, follow_redirects=True)
    client.post("/student/character", data={"character": "fox"}, follow_redirects=True)
    attendees = school.list_live_session_attendees(session_id)
    visit = str(next(row["visit_token"] for row in attendees if row.get("codename") == "Maple"))
    base = assert_loopback(origin if "://" in origin else f"http://{origin}").rstrip("/")
    return f"{base}/student/s/{visit}"


def shoot_mck281(base: str, state_path: Path, out_dir: Path, path: Path) -> list[Path]:
    """MCK-281: teacher group setup and the student Take turns card.

    A question saved as Rank together is opened as Take turns. The student
    card shows the ranking instruction and Send our ranking. This question
    has no answer order, so Check and its ? stay off. Shots hide roster
    names and the join code.

    Args:
        base: Loopback LMS origin.
        state_path: Shawn's Playwright storageState.
        out_dir: Artifact directory.
        path: LMS sqlite path.

    Returns:
        PNG paths and a short checks log.
    """
    from playwright.sync_api import sync_playwright

    meta = prepare_mck281_teacher(path, base)
    teacher_url = str(meta["teacher_url"])
    out_dir.mkdir(parents=True, exist_ok=True)
    notes = [
        "teacher card shows take-turns style line",
        "teacher card has no Rank together control",
        "student card shows the ranking instruction",
        "student card has no Rank together line",
        "unkeyed card has no Check button",
    ]
    written: list[Path] = []
    with sync_playwright() as playwright:
        browser = _launch(playwright)
        context = browser.new_context(
            storage_state=str(state_path), viewport={"width": 1280, "height": 900}
        )
        page = context.new_page()
        page.goto(teacher_url, wait_until="domcontentloaded", timeout=60000)
        page.locator("body.staff-shell").wait_for(state="attached", timeout=30000)
        page.locator('.live-content-tab[data-tab="questions"]').click(timeout=10000)
        card = page.locator(
            f'.live-question-card[data-live-item-id="{int(meta["live_item_id"])}"]'
        )
        card.wait_for(state="visible", timeout=30000)
        card.locator(".live-group-setup-style").wait_for(state="visible", timeout=15000)
        setup_text = card.inner_text()
        if "Each person places one item, then passes." not in setup_text:
            raise SystemExit("teacher card did not show the take-turns line")
        if "Rank together" in setup_text:
            raise SystemExit("teacher card still shows Rank together")
        _mck281_blank_identity(page)
        page.wait_for_timeout(600)
        teacher_shot = out_dir / "mck281-teacher-setup-1280.png"
        setup = card.locator(".live-q-strip")
        _mck281_shot(setup if setup.count() else card, teacher_shot)
        written.append(teacher_shot)
        context.close()

        student_url = _mck281_student_url(
            path, base, int(meta["session_id"]), int(meta["live_item_id"])
        )
        student = browser.new_context(viewport={"width": 390, "height": 900})
        phone = student.new_page()
        try:
            phone.goto(student_url, wait_until="domcontentloaded", timeout=60000)
            phone.locator(".group-flow-instruction").wait_for(
                state="visible", timeout=30000
            )
            phone.locator("[data-rank-turns-card]").wait_for(state="visible", timeout=15000)
            phone.locator('[data-live-submit="group"]').wait_for(
                state="visible", timeout=15000
            )
        except Exception:
            raise SystemExit("student card did not show the ranking line") from None
        instruction = phone.locator(".group-flow-instruction").inner_text().strip()
        if (
            instruction
            != "Take turns moving the cards. Talk it through, then lock in your ranking together."
        ):
            raise SystemExit("student instruction is not the ranking line")
        phone_text = phone.locator("#live-response").inner_text()
        if "Rank together" in phone_text:
            raise SystemExit("student card still shows Rank together")
        # No answer order, so Check stays off. The ? only sits on that button.
        if phone.locator("[data-rank-check]").count() or phone.locator("[data-group-help]").count():
            raise SystemExit("unkeyed ranking card showed Check")
        if phone.locator('[data-live-submit="group"]').inner_text().strip() != "Send our ranking":
            raise SystemExit("student card did not show Send our ranking")
        _mck281_blank_identity(phone)
        phone.wait_for_timeout(600)
        student_shot = out_dir / "mck281-student-turns-390.png"
        _mck281_shot(phone.locator("#live-response"), student_shot)
        written.append(student_shot)
        student.close()
        browser.close()
    log_path = out_dir / "mck281-checks.log"
    log_path.write_text("\n".join(notes) + "\n", encoding="utf-8")
    written.append(log_path)
    return written


def prepare_mck293(path: Path, origin: str) -> dict[str, int | str]:
    """Save one keyed group rank and return the teacher engagement URL.

    The answer order stays on the server. This does not print join codes
    or roster names.

    Args:
        path: Sqlite path the dev server uses.
        origin: Loopback LMS origin.

    Returns:
        ``class_id``, ``session_id``, ``live_item_id``, and ``teacher_url``.
    """
    school = _mck208_school(path)
    class_id = shawn_class_id(path)
    teacher = school.get_user_by_email(SHAWN_EMAIL)
    if teacher is None:
        raise SystemExit("Shawn staff user missing. Run with --seed first.")
    primary = school.game.find_student_by_codename(class_id, "Maple")
    partner = school.game.find_student_by_codename(class_id, "Cedar")
    if primary is None or partner is None:
        raise SystemExit("Demo roster missing. Run with --seed first.")
    _mck208_end_active_live(school, class_id)
    try:
        school.game.end_game(class_id)
    except (KeyError, ValueError):
        pass
    school.game.clear_team_lock(class_id)
    live = school.start_live_class_session(class_id, int(teacher["id"]))
    session_id = int(live["id"])
    school.set_live_session_teacher_state(
        session_id,
        stage="round",
        live_module="M1",
        live_slot="C1",
        page_id="round_1",
        class_set=True,
    )
    school.game.begin_game(class_id)
    primary_id = int(primary["id"])
    partner_id = int(partner["id"])
    school.setup_live_session_groups(
        session_id,
        n_teams=2,
        mode="manual",
        present_ids=[primary_id, partner_id],
        assignments=[
            {"student_id": primary_id, "team_index": 0},
            {"student_id": partner_id, "team_index": 1},
        ],
    )
    school.ensure_live_session_items(session_id)
    placement = school.add_staff_question_to_class_playlist(
        class_id,
        "M1",
        "C1",
        question_type="rank",
        text="Rank these representations.",
        page_number=4,
        stage="round",
        options=["A graph", "A table", "An equation", "Two points"],
        rank_key=[0, 1, 2, 3],
    )
    items = school.ensure_live_session_items(session_id)
    row = next(item for item in items if item["item_id"] == placement["item_id"])
    live_item_id = int(row["id"])
    school.update_live_session_item_settings(
        session_id,
        live_item_id,
        group_rank_mode="together",
        publish_mode="group_submit",
    )
    base = assert_loopback(origin if "://" in origin else f"http://{origin}").rstrip("/")
    return {
        "class_id": class_id,
        "session_id": session_id,
        "live_item_id": live_item_id,
        "student_id": primary_id,
        "teacher_url": f"{base}/staff/class/{class_id}?tab=ap&view=engagement",
    }


def _mck293_arm(path: Path, origin: str, meta: dict[str, int | str]) -> dict[str, int | str]:
    """Publish the rank, place every spot but the last, and return a visit URL.

    The last spot is left open so Check our ranking scores an unsent draft.
    The visit URL is for the browser only.

    Args:
        path: Sqlite path the dev server uses.
        origin: Loopback LMS origin.
        meta: Ids from :func:`prepare_mck293`.
    """
    sys.path.insert(0, str(LMS_DIR))
    os.environ["LLOVES_DB"] = str(path)
    os.environ["LOCAL_DEV_LOGIN"] = "1"
    from app import create_app

    app = create_app(db_path=path, testing=True)
    school = app.config["SCHOOL_DB"]
    session_id = int(meta["session_id"])
    live_item_id = int(meta["live_item_id"])
    class_id = int(meta["class_id"])
    try:
        _mck281_seat_on_team(school, class_id)
        school.publish_live_session_item(session_id, live_item_id, publish_mode="group_submit")
        item = school.get_live_session_item(session_id, live_item_id)
        order = [str(opt) for opt in (school._rank_race_key(item) or [])]
        if len(order) < 2:
            raise SystemExit("rank question has no answer order")
        student_id = int(meta["student_id"])
        for option_id in order[:-1]:
            school.rank_turn_place(
                session_id, live_item_id, student_id, option_id=option_id
            )
        live = school.get_live_session(session_id)
        student = school.game.find_student_by_codename(class_id, "Maple")
        if student is None or live is None:
            raise SystemExit("Demo roster missing. Run with --seed first.")
        client = app.test_client()
        client.post(
            "/auth/student-code",
            data={"code": str(live.get("session_code") or ""), "name": "Maple"},
            follow_redirects=True,
        )
        client.post("/student/mood", data={"mood": "good"}, follow_redirects=True)
        client.post("/student/character", data={"character": "fox"}, follow_redirects=True)
        attendees = school.list_live_session_attendees(session_id)
        visit = str(next(row["visit_token"] for row in attendees if row.get("codename") == "Maple"))
    finally:
        school.close()
    base = assert_loopback(origin if "://" in origin else f"http://{origin}").rstrip("/")
    return {
        "visit": f"{base}/student/s/{visit}",
        "last_option_id": order[-1],
    }


def _mck293_send(school: Any, session_id: int, live_item_id: int, student_id: int) -> None:
    """Send a group rank after the last card is placed.

    Placing the last card leaves the order unsent. This is the pinned
    send. A checked completion stores 1/1. A correct send with no check
    stores 2/1.

    Args:
        school: School database for this scenario.
        session_id: ``live_class_sessions.id``.
        live_item_id: ``live_session_items.id``.
        student_id: Roster id of the person pressing Send our ranking.
    """
    school.submit_group_mc_answer(
        int(session_id),
        int(live_item_id),
        int(student_id),
        choice="",
        why="",
    )


def _mck293_finish(path: Path, meta: dict[str, int | str], last_option_id: str) -> None:
    """Send the checked rank, send a second rank with no check, then End.

    The checked completion stores 1/1. The second matches the answer
    order with no check, so it stores 2/1. Catch-up is not offered
    the check.

    Args:
        path: Sqlite path the dev server uses.
        meta: Ids from :func:`prepare_mck293`.
        last_option_id: The unsent last spot of the checked rank.
    """
    sys.path.insert(0, str(LMS_DIR))
    os.environ["LLOVES_DB"] = str(path)
    # A fresh app with local-dev login reseeds and takes the student off
    # the team. This helper only writes the send, so leave that seed off.
    os.environ["LOCAL_DEV_LOGIN"] = "0"
    from app import create_app

    app = create_app(db_path=path, testing=True)
    school = app.config["SCHOOL_DB"]
    session_id = int(meta["session_id"])
    class_id = int(meta["class_id"])
    student_id = int(meta["student_id"])
    try:
        _mck281_seat_on_team(school, class_id)
        school.rank_turn_place(
            session_id,
            int(meta["live_item_id"]),
            student_id,
            option_id=last_option_id,
        )
        _mck293_send(school, session_id, int(meta["live_item_id"]), student_id)
        placement = school.add_staff_question_to_class_playlist(
            class_id,
            "M1",
            "C1",
            question_type="rank",
            text="Rank these representations again.",
            page_number=5,
            stage="round",
            options=["A graph", "A table", "An equation", "Two points"],
            rank_key=[0, 1, 2, 3],
        )
        items = school.ensure_live_session_items(session_id)
        row = next(item for item in items if item["item_id"] == placement["item_id"])
        second_id = int(row["id"])
        school.update_live_session_item_settings(
            session_id,
            second_id,
            group_rank_mode="together",
            publish_mode="group_submit",
        )
        school.publish_live_session_item(session_id, second_id, publish_mode="group_submit")
        second = school.get_live_session_item(session_id, second_id)
        order = [str(opt) for opt in (school._rank_race_key(second) or [])]
        if len(order) < 2:
            raise SystemExit("second rank has no answer order")
        for option_id in order:
            school.rank_turn_place(session_id, second_id, student_id, option_id=option_id)
        _mck293_send(school, session_id, second_id, student_id)
        dash = school.student_dashboard_payload(class_id, student_id)
        module = str(dash.get("current_module") or "M1")
        school.set_live_session_teacher_state(
            session_id, live_module=module, live_slot="C1", stage="round"
        )
        school.close_live_class_for_celebration(class_id)
    finally:
        school.close()


def _mck293_hide_people(page) -> None:
    """Hide roster names and the document title before a points screenshot."""
    page.evaluate(
        """() => {
          const style = document.createElement("style");
          style.textContent = [
            ".sd-codename, .ap-engagement-name, #me-name { font-size: 0 !important; color: transparent !important; }",
            ".ap-engagement-override { display: none !important; }",
          ].join("");
          document.head.appendChild(style);
          document.title = "Class";
        }"""
    )


def _mck293_open_dashboard(page, origin: str, path: Path, class_id: int, student_id: int) -> None:
    """PIN sign-in, then the student dashboard for the student who just sent.

    The live visit cookie is not the dashboard session. The PIN is set for
    this shot and is not written to the log.

    Args:
        page: Playwright page that may still be on the live card.
        origin: Loopback LMS origin.
        path: LMS sqlite path.
        class_id: Demo class id.
        student_id: Roster id that should show the points.
    """
    sys.path.insert(0, str(LMS_DIR))
    os.environ["LLOVES_DB"] = str(path)
    os.environ["LOCAL_DEV_LOGIN"] = "0"
    from app import create_app

    app = create_app(db_path=path, testing=True)
    school = app.config["SCHOOL_DB"]
    pin = "2468"
    try:
        with school.game._lock:
            student = school.game.conn.execute(
                "SELECT first_name, codename FROM students WHERE id = ? AND class_id = ?",
                (int(student_id), int(class_id)),
            ).fetchone()
        if student is None:
            raise SystemExit("demo student missing for the dashboard")
        name = str(student["first_name"] or student["codename"] or "").strip()
        school.set_student_pin(int(class_id), int(student_id), pin, pin_set_by="teacher")
        link = school.conn.execute(
            """
            SELECT portal_join_code FROM catchup_links
            WHERE class_id = ? AND COALESCE(is_open, 0) = 1
              AND TRIM(COALESCE(portal_join_code, '')) <> ''
            ORDER BY id DESC LIMIT 1
            """,
            (int(class_id),),
        ).fetchone()
        if link is None or not name:
            raise SystemExit("dashboard sign-in is missing a class code")
        code = str(link["portal_join_code"])
    finally:
        school.close()
    page.context.clear_cookies()
    _catchup_landing_signin_via_portal(page, origin, code, name, pin=pin)
    page.goto(f"{origin}/student/dashboard", wait_until="domcontentloaded", timeout=60000)


def shoot_mck293(base: str, state_path: Path, out_dir: Path, path: Path) -> list[Path]:
    """MCK-293: check count, student group points, teacher group points.

    Shots hide roster names. The check line is a count only.

    Args:
        base: Loopback LMS origin.
        state_path: Shawn's Playwright storageState.
        out_dir: Artifact directory.
        path: LMS sqlite path.

    Returns:
        PNG paths.
    """
    from playwright.sync_api import sync_playwright

    meta = prepare_mck293(path, base)
    armed = _mck293_arm(path, base, meta)
    out_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    origin = assert_loopback(base if "://" in base else f"http://{base}").rstrip("/")
    with sync_playwright() as playwright:
        browser = _launch(playwright)
        student = browser.new_context(viewport={"width": 390, "height": 900})
        phone = student.new_page()
        try:
            phone.goto(str(armed["visit"]), wait_until="domcontentloaded", timeout=60000)
            phone.locator("[data-rank-check]").wait_for(state="visible", timeout=30000)
            phone.locator("[data-rank-check]").click()
            phone.locator(".rank-check-chip").wait_for(state="visible", timeout=15000)
        except Exception:
            raise SystemExit("check feedback did not appear") from None
        feedback = phone.locator(".rank-check-chip").inner_text()
        if "in the right spot" not in feedback:
            raise SystemExit("check feedback was not a count")
        if phone.locator("[data-rank-check]").count():
            raise SystemExit("check stayed available after one use")
        _mck281_blank_identity(phone)
        phone.wait_for_timeout(400)
        check_shot = out_dir / "mck293-check-feedback-390.png"
        _mck281_shot(phone.locator("#live-response"), check_shot)
        written.append(check_shot)

        _mck293_finish(path, meta, str(armed["last_option_id"]))
        try:
            _mck293_open_dashboard(
                phone, origin, path, int(meta["class_id"]), int(meta["student_id"])
            )
            phone.locator("#sd-group-engagement").wait_for(state="visible", timeout=30000)
        except Exception:
            raise SystemExit("student dashboard did not show group points") from None
        points = phone.locator("#sd-group-engagement").inner_text().strip()
        if points in {"", "0/0"}:
            raise SystemExit("student dashboard group points were empty")
        _mck293_hide_people(phone)
        phone.wait_for_timeout(300)
        dash_shot = out_dir / "mck293-student-dashboard-390.png"
        phone.screenshot(path=str(dash_shot), full_page=True)
        written.append(dash_shot)
        student.close()

        context = browser.new_context(
            storage_state=str(state_path), viewport={"width": 1280, "height": 900}
        )
        page = context.new_page()
        try:
            page.goto(str(meta["teacher_url"]), wait_until="domcontentloaded", timeout=60000)
            page.locator("body.staff-shell").wait_for(state="attached", timeout=30000)
            page.get_by_text("Group engagement").first.wait_for(state="visible", timeout=30000)
        except Exception:
            raise SystemExit("teacher engagement view did not show group points") from None
        _mck293_hide_people(page)
        page.wait_for_timeout(300)
        teacher_shot = out_dir / "mck293-teacher-engagement-1280.png"
        page.screenshot(path=str(teacher_shot), full_page=True)
        written.append(teacher_shot)
        context.close()
        browser.close()
    return written


def prepare_mck289(path: Path) -> int:
    """Show one open catch-up, one closed, and unrun rows as none.

    Updates rows by lesson slot. Does not read or print join codes.

    Args:
        path: LMS sqlite path.

    Returns:
        Shawn's class id.
    """
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo

    class_id = shawn_class_id(path)
    future = (
        datetime.now(tz=ZoneInfo("America/Toronto")).replace(microsecond=0)
        + timedelta(days=7)
    ).isoformat(timespec="seconds")
    con = sqlite3.connect(path)
    try:
        con.execute(
            """
            UPDATE catchup_links
            SET is_open = 1, open_until = ?
            WHERE class_id = ? AND live_module = 'M1' AND live_slot = 'C1'
              AND COALESCE(is_test, 0) = 0
            """,
            (future, class_id),
        )
        con.execute(
            """
            UPDATE catchup_links
            SET is_open = 0
            WHERE class_id = ? AND live_module = 'M1' AND live_slot = 'C2'
              AND COALESCE(is_test, 0) = 0
            """,
            (class_id,),
        )
        con.commit()
    finally:
        con.close()
    return class_id


def shoot_mck289(base: str, state_path: Path, out_dir: Path, path: Path, widths: list[int]) -> list[Path]:
    """Screenshot the Lesson Slides catch-up column. Join codes are masked first.

    Args:
        base: Loopback origin.
        state_path: Shawn's storageState.
        out_dir: Artifact directory.
        path: LMS sqlite path.
        widths: Viewport widths.

    Returns:
        PNG paths.
    """
    from playwright.sync_api import sync_playwright

    origin = assert_loopback(base if "://" in base else f"http://{base}").rstrip("/")
    class_id = prepare_mck289(path)
    url = assert_loopback(f"{origin}/staff/class/{class_id}?tab=lesson-slides")
    out_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    with sync_playwright() as playwright:
        browser = _launch(playwright)
        for width in widths:
            context = browser.new_context(
                storage_state=str(state_path),
                viewport={"width": int(width), "height": 900},
            )
            page = context.new_page()
            page.goto(url, wait_until="domcontentloaded")
            page.locator("#ls-catchup-days").wait_for(state="visible", timeout=30000)
            page.locator(".ls-catchup-cell").first.wait_for(state="visible", timeout=30000)
            labels = page.locator(".ls-catchup-cell").all_inner_texts()
            if not any(text.startswith("Open · closes ") for text in labels):
                raise SystemExit("Catch-up column is missing an open row")
            if not any(text.startswith("Closed · ") for text in labels):
                raise SystemExit("Catch-up column is missing a closed row")
            if "None" not in labels:
                raise SystemExit("Catch-up column is missing a none row")
            card = page.locator(".lesson-slides-table-card")
            if int(width) < 800:
                card.locator(".table-wrap").evaluate(
                    "el => { el.scrollLeft = el.scrollWidth; }"
                )
            # Accessible names are "Close catch-up for …", so match the label text.
            card.locator(".ls-catchup-toggle", has_text="Close").first.wait_for(
                state="visible", timeout=15000
            )
            card.locator(".ls-catchup-toggle", has_text="Reopen").first.wait_for(
                state="visible", timeout=15000
            )
            page.locator(".ls-join-code").evaluate_all(
                "nodes => nodes.forEach((node) => { node.textContent = '\\u2014'; })"
            )
            dest = out_dir / f"mck289-lesson-slides-catchup-{width}.png"
            page.locator(".lesson-slides-table-card").screenshot(path=str(dest))
            written.append(dest)
            context.close()
        browser.close()
    return written


def prepare_mck547(path: Path) -> int:
    """Seed eight demo runs for the Lesson Slides dashboard (fake data only).

    Runs M1 C1 to M3 C2 get a mix of question types, catch-up open, closed and
    none, and attendees on the first six. The last two have no session, so
    Attended shows a dash. Join codes are made-up ``FAKE-nn`` values.

    Args:
        path: LMS sqlite path.

    Returns:
        Shawn's class id.
    """
    class_id = shawn_class_id(path)
    con = sqlite3.connect(path)
    try:
        con.row_factory = sqlite3.Row
        _ensure_demo_deck(con, class_id)
        offering_id = int(
            con.execute("SELECT offering_id FROM classes WHERE id = ?", (class_id,)).fetchone()[0]
        )
        roster = [
            int(r[0])
            for r in con.execute(
                "SELECT id FROM students WHERE class_id = ? ORDER BY id", (class_id,)
            ).fetchall()
        ]
        for table in ("catchup_links", "lesson_slides_latest", "participation_runs"):
            con.execute(f"DELETE FROM {table} WHERE class_id = ?", (class_id,))
        con.execute(
            "DELETE FROM live_session_attendees WHERE live_session_id IN "
            "(SELECT id FROM live_class_sessions WHERE class_id = ?)",
            (class_id,),
        )
        con.execute("DELETE FROM live_class_sessions WHERE class_id = ?", (class_id,))

        def q(idx: int, kind: str, **extra: object) -> dict:
            """One demo question dict."""
            return {
                "question_key": f"item:q{idx}",
                "page": idx,
                "stem": f"Demo question {idx}",
                "type": kind,
                "type_label": kind,
                "mode": "individual",
                "weight": 1,
                "in_catchup": True,
                **extra,
            }

        mixes = [
            (6, 2, 1, 0, 0),
            (5, 3, 2, 1, 1),
            (7, 1, 1, 1, 2),
            (4, 2, 0, 2, 0),
            (6, 2, 2, 0, 1),
            (5, 2, 1, 1, 2),
            (8, 1, 0, 0, 0),
            (5, 3, 1, 2, 1),
        ]
        slots = [("M1", "C1"), ("M1", "C2"), ("M1", "C3"), ("M2", "C1"),
                 ("M2", "C2"), ("M2", "C3"), ("M3", "C1"), ("M3", "C2")]
        access = ["closed", "closed", "closed", "closed", "closed", "open", "open", "none"]
        for n, ((module, slot), mix, mode) in enumerate(zip(slots, mixes, access), start=1):
            day = 2 + n * 3
            ended = f"2026-10-{day:02d}T18:10:00"
            run_key = f"demo-run-{n}"
            questions: list[dict] = []
            # Counts are MC, Numeric, Poll, Ranking, then Show Your Work (a poll on a board).
            kinds = ("mc", "numeric", "poll", "rank", "poll")
            for position, (kind, count) in enumerate(zip(kinds, mix)):
                extra = {"answer_with": "board"} if position == 4 else {}
                for _ in range(count):
                    questions.append(q(len(questions) + 1, kind, **extra))
            con.execute(
                "INSERT OR REPLACE INTO participation_runs (class_id, run_key, is_real, "
                "auto_is_real, discarded) VALUES (?, ?, 1, 1, 0)",
                (class_id, run_key),
            )
            con.execute(
                """
                INSERT OR REPLACE INTO lesson_slides_latest (
                    class_id, live_module, live_slot, run_key, session_code, ended_at,
                    presentation_url, questions_json, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (class_id, module, slot, run_key, f"FAKE-{n:02d}", ended,
                 "https://example.invalid/deck" if n != 5 else "", json.dumps(questions), ended),
            )
            if mode != "none":
                # M1 C1 is closed early: deadline still ahead, so the
                # label is plain "Closed". Other closed rows are past
                # their deadline and show "Closed · <date>".
                until = (
                    "2026-12-20T18:00:00-05:00"
                    if mode == "open" or n == 1
                    else f"2026-10-{day + 7:02d}T18:00:00-04:00"
                )
                con.execute(
                    "INSERT INTO catchup_links (token, class_id, run_key, live_module, "
                    "live_slot, is_open, open_until, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (f"demo-token-{n}", class_id, run_key, module, slot,
                     1 if mode == "open" else 0, until, ended, ended),
                )
            if n <= 6:
                cur = con.execute(
                    "INSERT INTO live_class_sessions (class_id, offering_id, session_code, "
                    "status, started_at, ended_at, run_key) VALUES (?, ?, ?, 'ended', ?, ?, ?)",
                    (class_id, offering_id, f"FAKE-{n:02d}", ended, ended, run_key),
                )
                for index, student_id in enumerate(roster[: max(1, len(roster) - n % 3)]):
                    con.execute(
                        "INSERT INTO live_session_attendees (live_session_id, student_id, "
                        "participant_uuid, joined_at) VALUES (?, ?, ?, ?)",
                        (cur.lastrowid, student_id, f"demo-{n}-{index}", ended),
                    )
        con.commit()
    finally:
        con.close()
    return class_id


def shoot_mck547(base: str, state_path: Path, out_dir: Path, path: Path, widths: list[int]) -> list[Path]:
    """Screenshot the Lesson Slides dashboard with seeded demo runs.

    Args:
        base: Loopback origin.
        state_path: Shawn's storageState.
        out_dir: Artifact directory.
        path: LMS sqlite path.
        widths: Viewport widths.

    Returns:
        PNG paths.
    """
    from playwright.sync_api import sync_playwright

    origin = assert_loopback(base if "://" in base else f"http://{base}").rstrip("/")
    class_id = prepare_mck547(path)
    url = assert_loopback(f"{origin}/staff/class/{class_id}?tab=lesson-slides")
    out_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    with sync_playwright() as playwright:
        browser = _launch(playwright)
        for width in widths:
            context = browser.new_context(
                storage_state=str(state_path),
                viewport={"width": int(width), "height": 900},
            )
            page = context.new_page()
            page.goto(url, wait_until="domcontentloaded")
            page.locator("#ls-run-table-body .ls-run-row").first.wait_for(
                state="visible", timeout=30000
            )
            if page.locator("#ls-run-table-body .ls-run-row").count() != 8:
                raise SystemExit("Dashboard should show only the eight run classes")
            card = page.locator(".lesson-slides-table-card")
            if card.locator("details").count() or card.locator("[data-ls-filter]").count():
                raise SystemExit("Expand and filter chips should be gone")
            page.locator(".ls-join-code").evaluate_all(
                "nodes => nodes.forEach((node, i) => { node.textContent = 'FAKE-0' + (i + 1); })"
            )
            dest = out_dir / f"mck547-lesson-slides-dashboard-{width}.png"
            page.locator(".lesson-slides-table-card").screenshot(path=str(dest))
            written.append(dest)
            context.close()
        browser.close()
    return written


def prepare_mck548(path: Path) -> tuple[int, str]:
    """Seed the MCK-547 runs, then one Explore run with answers (fake data only).

    M1 C3 (``demo-run-3``) gets five questions in the mock's order: Q1 MC,
    Q2 Numeric, Q3 Poll, Q4 Show Your Work (a stored demo board), Q5 MC.
    Answers are a fixed fake pattern. One teacher change marks a No answer
    cell participated, so the edited dot shows.

    Args:
        path: LMS sqlite path.

    Returns:
        ``(class_id, run_key)``.
    """
    class_id = prepare_mck547(path)
    run_key = "demo-run-3"
    con = sqlite3.connect(path)
    try:
        con.row_factory = sqlite3.Row
        for n in range(1, 9):
            # Same 32-hex shape as real roster uids, so the uid migration accepts it.
            uid = uuid.uuid5(uuid.NAMESPACE_URL, f"lloves-demo-548-{n}").hex
            if con.execute("SELECT 1 FROM students WHERE row_uid = ?", (uid,)).fetchone() is None:
                con.execute(
                    "INSERT INTO students (class_id, last_display, first_name, row_uid, codename, "
                    "is_test_student) VALUES (?, '', ?, ?, ?, 0)",
                    (class_id, f"Demo{n}", uid, f"Demo {n}"),
                )
        roster = [
            int(r[0])
            for r in con.execute(
                "SELECT id FROM students WHERE class_id = ? AND COALESCE(is_test_student, 0) = 0 "
                "ORDER BY id",
                (class_id,),
            ).fetchall()
        ][:8]
        for table in (
            "participation_items",
            "participation_answers",
            "participation_cell_changes",
            "board_answer_copies",
            "live_result_snapshots",
        ):
            con.execute(f"DELETE FROM {table} WHERE class_id = ? AND run_key = ?", (class_id, run_key))
        items = [
            ("item:q1", {"text": "Example question 1 stem about graphs", "type": "mc",
                         "choices": ["A line", "A curve", "A point", "A circle"], "key": "B"}, "mc"),
            ("item:q2", {"text": "Example question 2 stem, find the value", "type": "numeric",
                         "key": "12.5", "tolerance": 0.1}, "numeric"),
            ("item:q3", {"text": "Example question 3 open prompt", "type": "poll"}, "poll"),
            ("item:q4", {"text": "Example question 4 show your work", "type": "poll",
                         "answer_with": "board"}, "poll"),
            ("item:q5", {"text": "Example question 5 stem about factoring", "type": "mc",
                         "choices": ["(x+1)(x+2)", "(x-1)(x+2)"], "key": "A"}, "mc"),
        ]
        for n, (key, body, kind) in enumerate(items):
            con.execute(
                "INSERT INTO participation_items (class_id, run_key, live_module, live_slot, "
                "question_key, item_json, prompt_kind, offered_at) VALUES (?, ?, 'M1', 'C3', ?, ?, ?, ?)",
                (class_id, run_key, key, json.dumps(body), kind, f"2026-10-11T18:0{n}:00"),
            )
        # Per student: Q1, Q2, Q3, Q4 (board), Q5. None is No answer.
        pattern = [
            ("B", "12.5", "Yes", True, "A"),
            ("A", "11", "Maybe", True, None),
            ("B", "12.5", None, True, "A"),
            ("C", "12.5", None, None, None),
            ("B", "12.5", "No", True, "A"),
            (None, "12.5", None, True, "A"),
            ("D", "12.5", "Yes", True, "B"),
            ("B", None, "Yes", None, "A"),
        ]
        stroke = {"strokes": [{"id": "s1", "color": "#2563eb", "points": [
            [0.1, 0.7], [0.25, 0.4], [0.4, 0.55], [0.6, 0.25], [0.85, 0.3]]}],
            "texts": [{"id": "t1", "x": 0.1, "y": 0.1, "text": "y = 2x + 1", "size": "m"}]}
        when = "2026-10-11T18:12:00"
        for sid, answers in zip(roster, pattern):
            for (key, _body, _kind), value in zip(items, answers):
                if value is None:
                    continue
                if key == "item:q4":
                    board = f"solo:{sid}"
                    con.execute(
                        "INSERT INTO board_answer_copies (class_id, run_key, board_key, strokes_json, "
                        "submitted_by, submitted_at, updated_at, feedback_text) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                        (class_id, run_key, board, json.dumps(stroke), sid, when, when,
                         "Nice slope work." if sid == roster[0] else ""),
                    )
                    answer = {"copy_run_key": run_key, "copy_board_key": board}
                elif key in {"item:q1", "item:q5"}:
                    answer = {"choice": value}
                else:
                    answer = {"value": value}
                con.execute(
                    "INSERT INTO participation_answers (class_id, run_key, live_module, question_key, "
                    "student_id, source, answer_json, answered_at) VALUES (?, ?, 'M1', ?, ?, ?, ?, ?)",
                    (class_id, run_key, key, sid,
                     "catchup" if sid == roster[-1] else "live", json.dumps(answer), when),
                )
        con.execute(
            "INSERT INTO participation_cell_changes (class_id, run_key, question_key, student_id, "
            "participated, correct, changed_by, changed_at) VALUES (?, ?, 'item:q5', ?, 1, NULL, NULL, ?)",
            (class_id, run_key, roster[3], when),
        )
        con.commit()
    finally:
        con.close()
    return class_id, run_key


def _seed_mck544_week(con: sqlite3.Connection, class_id: int) -> None:
    """Give the Oct 5 week of demo runs attendance and logged signals (fake).

    Each of ``demo-run-1..3`` gets a gradebook column, a present flag per
    student (a fixed pattern) and rollup rows, so the report shows a mix of
    levels. Safe to run again: it replaces its own rows.

    Args:
        con: Open sqlite connection to the local demo database.
        class_id: Demo class id.
    """
    label = "MCK-544 demo"
    con.execute(
        "DELETE FROM session_scores WHERE session_id IN "
        "(SELECT id FROM sessions WHERE class_id = ? AND header_label = ?)",
        (class_id, label),
    )
    con.execute("DELETE FROM sessions WHERE class_id = ? AND header_label = ?", (class_id, label))
    con.execute(
        "DELETE FROM engagement_rollup WHERE class_id = ? AND run_key IN "
        "('demo-run-1', 'demo-run-2', 'demo-run-3')",
        (class_id,),
    )
    roster = [
        int(r[0])
        for r in con.execute(
            "SELECT id FROM students WHERE class_id = ? AND COALESCE(is_test_student, 0) = 0 "
            "ORDER BY id",
            (class_id,),
        ).fetchall()
    ]
    days = {"demo-run-1": "2026-10-05", "demo-run-2": "2026-10-08", "demo-run-3": "2026-10-11"}
    for n, (run_key, day) in enumerate(days.items()):
        cur = con.execute(
            "INSERT INTO sessions (class_id, starts_at, header_label, status) "
            "VALUES (?, ?, ?, 'ended')",
            (class_id, day, label),
        )
        column = int(cur.lastrowid)
        con.execute(
            "INSERT OR REPLACE INTO participation_runs "
            "(class_id, run_key, is_real, auto_is_real, discarded) VALUES (?, ?, 1, 1, 0)",
            (class_id, run_key),
        )
        con.execute(
            "UPDATE live_class_sessions SET mgs_session_id = ? WHERE class_id = ? AND run_key = ?",
            (column, class_id, run_key),
        )
        live_row = con.execute(
            "SELECT id FROM live_class_sessions WHERE class_id = ? AND run_key = ?",
            (class_id, run_key),
        ).fetchone()
        live_id = int(live_row[0]) if live_row else None
        if live_id is not None:
            con.execute(
                "DELETE FROM engagement_events WHERE class_id = ? AND run_key = ?",
                (class_id, run_key),
            )
            for q in range(1, 5):
                con.execute(
                    "INSERT INTO engagement_events (class_id, live_session, run_key, first_name, "
                    "item_ref, kind, ts, payload) VALUES (?, ?, ?, '', ?, 'item.offered', ?, "
                    "'{\"mode\":\"individual\"}')",
                    (class_id, live_id, run_key, f"item:q{q}", f"{day}T18:0{q}:00"),
                )
        for i, sid in enumerate(roster):
            present = 0 if (i + n) % 5 == 4 else 1
            con.execute(
                "INSERT INTO session_scores (session_id, student_id, present) VALUES (?, ?, ?)",
                (column, sid, present),
            )
            if not present:
                continue
            answered = (3, 2, 4, 3, 1, 3, 4, 2, 3, 3, 3)[i % 11]
            if live_id is not None:
                for q in range(1, answered + 1):
                    con.execute(
                        "INSERT INTO engagement_events (class_id, live_session, run_key, "
                        "student_id, first_name, item_ref, kind, ts, payload) "
                        "VALUES (?, ?, ?, ?, '', ?, 'answer.submit', ?, '{}')",
                        (class_id, live_id, run_key, sid, f"item:q{q}", f"{day}T18:1{q}:00"),
                    )
            rows = [("individual_answer", answered, 4, None), ("checkin", 1, None, None)]
            if (i + n) % 3:
                rows.append(("group_vote", 1 + (i % 2), 2, 0.5))
            for signal, count, offered, share in rows:
                con.execute(
                    "INSERT INTO engagement_rollup (class_id, live_session, run_key, rolled_at, "
                    "scope, student_id, team_id, signal, count, offered, share_of_group, payload) "
                    "VALUES (?, 1, ?, ?, 'student', ?, ?, ?, ?, ?, ?, '{}')",
                    (class_id, run_key, day + "T18:10:00", sid,
                     1 if signal == "group_vote" else None, signal, count, offered, share),
                )


def prepare_mck544(path: Path, plan: str = "pro") -> int:
    """Seed the MCK-548 demo runs and put the demo teacher on ``plan``.

    ``pro`` leaves the launch grant as it is. ``basic`` drops the teacher's
    per-feature rows so the plan default decides, which is how a Basic
    teacher reads the plan gate. Fake data only.

    Args:
        path: LMS sqlite path.
        plan: ``pro`` or ``basic``.

    Returns:
        Shawn's class id.
    """
    class_id, _run_key = prepare_mck548(path)
    con = sqlite3.connect(path)
    try:
        uid = int(
            con.execute("SELECT teacher_user_id FROM classes WHERE id = ?", (class_id,)).fetchone()[0]
        )
        _seed_mck544_week(con, class_id)
        con.execute("UPDATE users SET plan = ? WHERE id = ?", (plan, uid))
        if plan == "basic":
            con.execute("DELETE FROM user_features WHERE user_id = ?", (uid,))
        else:
            con.execute(
                "INSERT INTO user_features (user_id, feature_key, enabled, updated_at) "
                "VALUES (?, 'weekly_engagement_report', 1, '2026-12-01T00:00:00') "
                "ON CONFLICT(user_id, feature_key) DO UPDATE SET enabled = 1",
                (uid,),
            )
        con.commit()
    finally:
        con.close()
    return class_id


def shoot_mck544(base: str, state_path: Path, out_dir: Path, path: Path, widths: list[int]) -> list[Path]:
    """Weekly report for a Pro teacher, then the Basic-plan 404 and hidden link.

    The server keeps the plan in the database, so this flips the demo
    teacher's plan between the two passes. The URL pins week=2026-10-05, the week the demo runs ended, so the
    table has official points to photograph. The page default, without
    ?week=, is the most recent completed Toronto week. Loopback only.

    Returns:
        PNG paths.
    """
    from playwright.sync_api import sync_playwright

    origin = assert_loopback(base if "://" in base else f"http://{base}").rstrip("/")
    out_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    with sync_playwright() as playwright:
        browser = _launch(playwright)
        for width in widths:
            context = browser.new_context(
                storage_state=str(state_path),
                viewport={"width": int(width), "height": 900},
            )
            page = context.new_page()
            errors: list[str] = []
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            class_id = prepare_mck544(path, "pro")
            report = assert_loopback(
                f"{origin}/staff/classes/{class_id}/weekly-report?week=2026-10-05"
            )
            page.goto(report, wait_until="domcontentloaded")
            page.locator("table.wr-table tbody tr").first.wait_for(state="visible", timeout=30000)
            dest = out_dir / f"mck544-weekly-report-pro-{width}.png"
            page.screenshot(path=str(dest), full_page=True)
            written.append(dest)
            page.goto(
                assert_loopback(f"{origin}/staff/class/{class_id}?tab=ap&view=participation"),
                wait_until="domcontentloaded",
            )
            page.locator("a.ap-weekly-report-link").wait_for(state="visible", timeout=30000)
            dest = out_dir / f"mck544-course-link-pro-{width}.png"
            page.locator("nav.ap-subtabs").first.screenshot(path=str(dest))
            written.append(dest)
            page.goto(
                assert_loopback(f"{origin}/staff/settings?section=plan"),
                wait_until="domcontentloaded",
            )
            dest = out_dir / f"mck544-settings-plan-pro-{width}.png"
            page.screenshot(path=str(dest), full_page=True)
            written.append(dest)

            prepare_mck544(path, "basic")
            response = page.goto(report, wait_until="domcontentloaded")
            status = response.status if response else 0
            dest = out_dir / f"mck544-weekly-report-basic-404-{width}.png"
            page.screenshot(path=str(dest), full_page=True)
            written.append(dest)
            (out_dir / f"mck544-basic-status-{width}.txt").write_text(f"{status}\n")
            page.goto(
                assert_loopback(f"{origin}/staff/class/{class_id}?tab=ap&view=participation"),
                wait_until="domcontentloaded",
            )
            hidden = page.locator("a.ap-weekly-report-link").count() == 0
            dest = out_dir / f"mck544-course-link-basic-{width}.png"
            page.locator("nav.ap-subtabs").first.screenshot(path=str(dest))
            written.append(dest)
            (out_dir / f"mck544-basic-link-hidden-{width}.txt").write_text(f"{hidden}\n")
            page.goto(
                assert_loopback(f"{origin}/staff/settings?section=plan"),
                wait_until="domcontentloaded",
            )
            dest = out_dir / f"mck544-settings-plan-basic-{width}.png"
            page.screenshot(path=str(dest), full_page=True)
            written.append(dest)
            prepare_mck544(path, "pro")
            context.close()
            if errors:
                raise SystemExit("page errors: " + "; ".join(errors))
        browser.close()
    return written


def shoot_mck548(base: str, state_path: Path, out_dir: Path, path: Path, widths: list[int]) -> list[Path]:
    """Explore grid, cell popover, review panel, and Submissions board panel.

    Student names are replaced in the page with ``Student N`` before each shot.

    Returns:
        PNG paths.
    """
    from playwright.sync_api import sync_playwright

    origin = assert_loopback(base if "://" in base else f"http://{base}").rstrip("/")
    class_id, _run_key = prepare_mck548(path)
    url = assert_loopback(f"{origin}/staff/class/{class_id}?tab=lesson-slides")
    out_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    mask = """() => {
      window.__maskNames = window.__maskNames || new Map();
      const names = window.__maskNames;
      const masked = new Set(names.values());
      const label = (text) => {
        const key = String(text || '').trim();
        if (!key || masked.has(key)) return key;
        if (!names.has(key)) names.set(key, 'Student ' + (names.size + 1));
        return names.get(key);
      };
      document.querySelectorAll('.ls-pin-name').forEach((td) => {
        const first = td.firstChild;
        if (first && first.nodeType === 3 && td.tagName === 'TD') first.textContent = label(first.textContent);
      });
      document.querySelectorAll('.ls-review-student span:first-child').forEach((n) => { n.textContent = label(n.textContent); });
      document.querySelectorAll('.ls-review-who').forEach((n) => { n.textContent = label(n.textContent); });
      document.querySelectorAll('.ls-cell-popover h3').forEach((n) => {
        const [who, q] = n.textContent.split(' · ');
        n.textContent = label(who) + ' · ' + q;
      });
      document.querySelectorAll('.ls-join-code').forEach((n, i) => { n.textContent = 'FAKE-0' + (i + 1); });
    }"""
    with sync_playwright() as playwright:
        browser = _launch(playwright)
        for width in widths:
            context = browser.new_context(
                storage_state=str(state_path),
                viewport={"width": int(width), "height": 900},
            )
            page = context.new_page()
            errors: list[str] = []
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            page.goto(url, wait_until="domcontentloaded")
            rows = page.locator("#ls-run-table-body .ls-run-row")
            rows.first.wait_for(state="visible", timeout=30000)
            target = rows.filter(has_text="M1C3").first
            target.locator(".ls-explore").click()
            dialog = page.locator("#ls-explore-dialog")
            dialog.locator("table.ls-explore-table tbody tr").first.wait_for(state="visible", timeout=15000)
            dialog.locator(".ls-filter-chip").click()
            boxes = dialog.locator("tbody .ls-pin-check input")
            for i in range(max(0, boxes.count() - 1)):
                boxes.nth(i).check()
            page.evaluate(mask)
            dest = out_dir / f"mck548-explore-grid-{width}.png"
            dialog.screenshot(path=str(dest))
            written.append(dest)

            dialog.locator("tbody tr").nth(1).locator("button.ls-cell").first.click()
            dialog.locator(".ls-cell-popover:not([hidden]) .ls-save").wait_for(state="visible")
            page.evaluate(mask)
            dest = out_dir / f"mck548-explore-cell-{width}.png"
            dialog.screenshot(path=str(dest))
            written.append(dest)

            dialog.locator(".ls-cell-popover .ls-open").click()
            panel = page.locator("#ls-review-dialog")
            panel.locator(".ls-review-controls .ls-save").wait_for(state="visible")
            page.evaluate(mask)
            dest = out_dir / f"mck548-review-panel-{width}.png"
            panel.screenshot(path=str(dest))
            written.append(dest)
            panel.locator(".ls-review-student").first.click()
            panel.locator(".ls-chip").nth(3).click()
            panel.locator("canvas.ls-review-board").wait_for(state="visible")
            panel.locator(".ls-feedback textarea").wait_for(state="visible")
            panel.locator(".ls-review-body").evaluate("node => { node.scrollTop = 0; }")
            page.evaluate(mask)
            dest = out_dir / f"mck548-review-board-{width}.png"
            panel.screenshot(path=str(dest))
            written.append(dest)
            if errors:
                raise SystemExit(f"Page errors: {errors}")
            context.close()
        browser.close()
    return written



def shoot_mck554(base: str, state_path: Path, out_dir: Path, path: Path, widths: list[int]) -> list[Path]:
    """Lesson Slides without Submissions, Explore SYW header, and the review board.

    Reuses the MCK-548 demo run (fake names only). Student labels are
    replaced with ``Student N`` before each shot.

    Returns:
        PNG paths.
    """
    from playwright.sync_api import sync_playwright

    origin = assert_loopback(base if "://" in base else f"http://{base}").rstrip("/")
    class_id, _run_key = prepare_mck548(path)
    url = assert_loopback(f"{origin}/staff/class/{class_id}?tab=lesson-slides")
    out_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    mask = """() => {
      window.__maskNames = window.__maskNames || new Map();
      const names = window.__maskNames;
      const masked = new Set(names.values());
      const label = (text) => {
        const key = String(text || '').trim();
        if (!key || masked.has(key)) return key;
        if (!names.has(key)) names.set(key, 'Student ' + (names.size + 1));
        return names.get(key);
      };
      document.querySelectorAll('.ls-pin-name').forEach((td) => {
        const first = td.firstChild;
        if (first && first.nodeType === 3 && td.tagName === 'TD') first.textContent = label(first.textContent);
      });
      document.querySelectorAll('.ls-review-student span:first-child').forEach((n) => { n.textContent = label(n.textContent); });
      document.querySelectorAll('.ls-review-who').forEach((n) => { n.textContent = label(n.textContent); });
      document.querySelectorAll('.ls-join-code').forEach((n, i) => { n.textContent = 'FAKE-0' + (i + 1); });
    }"""
    with sync_playwright() as playwright:
        browser = _launch(playwright)
        for width in widths:
            context = browser.new_context(
                storage_state=str(state_path),
                viewport={"width": int(width), "height": 900},
            )
            page = context.new_page()
            errors: list[str] = []
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            page.goto(url, wait_until="domcontentloaded")
            rows = page.locator("#ls-run-table-body .ls-run-row")
            rows.first.wait_for(state="visible", timeout=30000)
            target = rows.filter(has_text="M1C3").first
            if target.locator(".ls-submissions").count():
                raise SystemExit("Submissions button is still on the Lesson Slides row")
            target.locator(".ls-explore").wait_for(state="visible")
            page.evaluate(
                """() => {
                  const btn = document.querySelector(
                    '#ls-run-table-body .ls-run-row .ls-explore'
                  );
                  if (!btn) return;
                  const wrap = btn.closest('.table-wrap, .lesson-slides-table-card');
                  if (wrap) {
                    const r = btn.getBoundingClientRect();
                    const w = wrap.getBoundingClientRect();
                    if (r.right > w.right || r.left < w.left) {
                      wrap.scrollLeft += r.right - w.right + 12;
                    }
                  }
                }"""
            )
            page.evaluate(mask)
            dest = out_dir / f"mck554-lesson-slides-row-{width}.png"
            # The full row is wider than a 390 viewport, so capture the
            # actions cell there (Explore, no Submissions). Wider widths
            # still get the whole row.
            shot = (
                target.locator("td.ls-actions-cell")
                if int(width) < 700
                else target
            )
            shot.screenshot(path=str(dest))
            written.append(dest)

            target.locator(".ls-explore").click()
            dialog = page.locator("#ls-explore-dialog")
            dialog.locator("table.ls-explore-table tbody tr").first.wait_for(state="visible", timeout=15000)
            header = dialog.locator("button.ls-q-head-btn").first
            header.wait_for(state="visible")
            header.hover()
            page.evaluate(mask)
            dest = out_dir / f"mck554-explore-syw-header-{width}.png"
            dialog.screenshot(path=str(dest))
            written.append(dest)

            header.click()
            panel = page.locator("#ls-review-dialog")
            panel.locator("canvas.ls-review-board").wait_for(state="visible", timeout=15000)
            panel.locator(".ls-review-back").wait_for(state="visible")
            page.evaluate(mask)
            dest = out_dir / f"mck554-review-board-{width}.png"
            panel.screenshot(path=str(dest))
            written.append(dest)
            if errors:
                raise SystemExit(f"Page errors: {errors}")
            context.close()
        browser.close()
    return written


def prepare_mck290(path: Path) -> int:
    """Show one ended template class and one deletable test entry.

    The live session has a real participation run and no stored Lesson
    Slides row. The test entry is a stored test row with its own session.
    Placeholder session codes are masked before the screenshot. This does
    not print codes or student names.

    Args:
        path: LMS sqlite path.

    Returns:
        Shawn's class id.
    """
    class_id = shawn_class_id(path)
    con = sqlite3.connect(path)
    try:
        cols = {str(row[1]) for row in con.execute("PRAGMA table_info(live_class_sessions)")}
        owner = con.execute(
            "SELECT offering_id, teacher_user_id FROM classes WHERE id = ?",
            (class_id,),
        ).fetchone()
        if owner is None or owner[0] in (None, ""):
            raise SystemExit("Demo class has no offering.")
        con.execute(
            """
            DELETE FROM lesson_slides_latest
            WHERE class_id = ? AND live_module = 'M1' AND live_slot = 'C4'
              AND COALESCE(is_test, 0) = 0
            """,
            (class_id,),
        )
        if "teacher_state_json" in cols:
            con.execute(
                """
                DELETE FROM live_class_sessions
                WHERE class_id = ? AND status = 'ended'
                  AND json_extract(teacher_state_json, '$.live_module') = 'M1'
                  AND json_extract(teacher_state_json, '$.live_slot') = 'C4'
                """,
                (class_id,),
            )
        fields = [
            "class_id",
            "offering_id",
            "teacher_user_id",
            "session_code",
            "status",
            "started_at",
            "ended_at",
            "is_test",
        ]
        values: list[object] = [
            class_id,
            int(owner[0]),
            int(owner[1]),
            "ended-run",
            "ended",
            "2026-10-19T18:00:00",
            "2026-10-19T19:15:00",
            0,
        ]
        if "teacher_state_json" in cols:
            fields.append("teacher_state_json")
            values.append(json.dumps({"live_module": "M1", "live_slot": "C4"}))
        if "run_key" in cols:
            fields.append("run_key")
            values.append("mck290-ended")
        con.execute(
            f"INSERT INTO live_class_sessions ({', '.join(fields)}) VALUES ({', '.join('?' for _ in fields)})",
            values,
        )
        run_cols = {str(row[1]) for row in con.execute("PRAGMA table_info(participation_runs)")}
        if "run_key" in run_cols and "is_real" in run_cols:
            con.execute(
                "DELETE FROM participation_runs WHERE class_id = ? AND run_key = ?",
                (class_id, "mck290-ended"),
            )
            run_fields = ["class_id", "run_key", "is_real"]
            run_values: list[object] = [class_id, "mck290-ended", 1]
            if "discarded" in run_cols:
                run_fields.append("discarded")
                run_values.append(0)
            if "auto_is_real" in run_cols:
                run_fields.append("auto_is_real")
                run_values.append(1)
            if "ended_at" in run_cols:
                run_fields.append("ended_at")
                run_values.append("2026-10-19T19:15:00")
            con.execute(
                f"INSERT INTO participation_runs ({', '.join(run_fields)}) "
                f"VALUES ({', '.join('?' for _ in run_fields)})",
                run_values,
            )
        if "run_key" in cols:
            con.execute(
                "DELETE FROM live_class_sessions WHERE class_id = ? AND run_key = ?",
                (class_id, "mck290-test"),
            )
        test_fields = [
            "class_id",
            "offering_id",
            "teacher_user_id",
            "session_code",
            "status",
            "started_at",
            "ended_at",
            "is_test",
        ]
        test_values: list[object] = [
            class_id,
            int(owner[0]),
            int(owner[1]),
            "test-entry",
            "ended",
            "2026-10-19T19:16:00",
            "2026-10-19T19:20:00",
            1,
        ]
        if "teacher_state_json" in cols:
            test_fields.append("teacher_state_json")
            test_values.append(json.dumps({"live_module": "M1", "live_slot": "C1"}))
        if "run_key" in cols:
            test_fields.append("run_key")
            test_values.append("mck290-test")
        inserted = con.execute(
            f"INSERT INTO live_class_sessions ({', '.join(test_fields)}) "
            f"VALUES ({', '.join('?' for _ in test_fields)})",
            test_values,
        )
        test_sid = int(inserted.lastrowid)
        slide_cols = {str(row[1]) for row in con.execute("PRAGMA table_info(lesson_slides_latest)")}
        if "is_test" in slide_cols:
            con.execute(
                """
                DELETE FROM lesson_slides_latest
                WHERE class_id = ? AND live_module = 'M1' AND live_slot = 'C1'
                  AND COALESCE(is_test, 0) = 1
                """,
                (class_id,),
            )
        slide_fields = [
            "class_id",
            "live_module",
            "live_slot",
            "run_key",
            "ended_at",
            "questions_json",
            "updated_at",
        ]
        slide_values: list[object] = [
            class_id,
            "M1",
            "C1",
            "mck290-test",
            "2026-10-19T19:20:00",
            "[]",
            "2026-10-19T19:20:00",
        ]
        optional = {
            "session_code": "test-entry",
            "presentation_url": "",
            "is_test": 1,
            "live_session_id": test_sid,
            "ended_at_inferred": 0,
            "inferred_ended_at": "",
        }
        for name, value in optional.items():
            if name in slide_cols:
                slide_fields.append(name)
                slide_values.append(value)
        con.execute(
            f"INSERT INTO lesson_slides_latest ({', '.join(slide_fields)}) "
            f"VALUES ({', '.join('?' for _ in slide_fields)})",
            slide_values,
        )
        con.commit()
    finally:
        con.close()
    return class_id


def shoot_mck290(base: str, state_path: Path, out_dir: Path, path: Path, widths: list[int]) -> list[Path]:
    """Screenshot Lesson Slides with Delete on a live row and a test row.

    Join codes are masked before each shot. The menu shots open Delete
    and do not confirm it. One shot shows the confirm dialog, then cancels.

    Args:
        base: Loopback origin.
        state_path: Shawn's storageState.
        out_dir: Artifact directory.
        path: LMS sqlite path.
        widths: Viewport widths.

    Returns:
        PNG paths.
    """
    from playwright.sync_api import sync_playwright

    origin = assert_loopback(base if "://" in base else f"http://{base}").rstrip("/")
    class_id = prepare_mck290(path)
    url = assert_loopback(f"{origin}/staff/class/{class_id}?tab=lesson-slides")
    out_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    with sync_playwright() as playwright:
        browser = _launch(playwright)
        for width in widths:
            context = browser.new_context(
                storage_state=str(state_path),
                viewport={"width": int(width), "height": 900},
            )
            page = context.new_page()
            page.goto(url, wait_until="domcontentloaded")
            page.locator("#ls-run-table").wait_for(state="visible", timeout=30000)
            row = page.locator(".ls-run-row").filter(
                has=page.locator(".ls-row-name", has_text="M1C4")
            )
            row.first.wait_for(state="visible", timeout=30000)
            ran = row.first.locator("td").nth(1).inner_text()
            if "Not run yet" in ran or "Oct 19" not in ran:
                raise SystemExit("Ended class is missing from Lesson Slides")
            catchup = row.first.locator(".ls-catchup-cell").inner_text()
            if catchup.strip() != "None":
                raise SystemExit("Ended class without answers should show catch-up None")
            page.locator(".ls-join-code").evaluate_all(
                "nodes => nodes.forEach((node) => { node.textContent = '\\u2014'; })"
            )
            dest = out_dir / f"mck290-lesson-slides-ended-{width}.png"
            page.locator(".lesson-slides-table-card").screenshot(path=str(dest))
            written.append(dest)
            if row.first.locator(".ls-row-menu-btn").count() != 1:
                raise SystemExit("Live Lesson Slides row is missing Delete")
            row.first.evaluate("node => node.scrollIntoView({block: 'center'})")
            row.first.locator(".ls-row-menu-btn").click()
            live_delete = row.first.locator(".ls-row-menu-delete")
            live_delete.wait_for(state="visible", timeout=10000)
            if live_delete.inner_text().strip() != "Delete":
                raise SystemExit("Live Lesson Slides delete label is missing")
            page.locator(".ls-join-code").evaluate_all(
                "nodes => nodes.forEach((node) => { node.textContent = '\u2014'; })"
            )
            live_dest = out_dir / f"mck290-lesson-slides-live-delete-{width}.png"
            card_box = page.locator(".lesson-slides-table-card").bounding_box()
            menu_box = live_delete.bounding_box()
            if card_box is None or menu_box is None:
                raise SystemExit("Live Delete menu is outside the Lesson Slides card")
            left = min(card_box["x"], menu_box["x"])
            top = min(card_box["y"], menu_box["y"])
            right = max(card_box["x"] + card_box["width"], menu_box["x"] + menu_box["width"])
            bottom = max(card_box["y"] + card_box["height"], menu_box["y"] + menu_box["height"])
            page.screenshot(
                path=str(live_dest),
                clip={
                    "x": max(0, left),
                    "y": max(0, top),
                    "width": right - max(0, left),
                    "height": bottom - max(0, top) + 8,
                },
            )
            written.append(live_dest)
            live_delete.click()
            dialog = page.locator("#ls-delete-entry-dialog")
            dialog.wait_for(state="visible", timeout=10000)
            if "Lesson Slides" not in dialog.locator("h2").inner_text():
                raise SystemExit("Delete confirm dialog is missing")
            confirm_dest = out_dir / f"mck290-lesson-slides-delete-confirm-{width}.png"
            dialog.screenshot(path=str(confirm_dest))
            written.append(confirm_dest)
            dialog.locator("button[value='cancel']").click()
            test_row = page.locator(".ls-run-row.is-test-run").first
            test_row.wait_for(state="visible", timeout=30000)
            badge = test_row.locator(".badge-test-run")
            if badge.inner_text().strip() != "Test":
                raise SystemExit("Test tag is missing")
            test_row.evaluate("node => node.scrollIntoView({block: 'center'})")
            test_row.locator(".ls-row-menu-btn").click()
            delete_item = test_row.locator(".ls-row-menu-delete")
            delete_item.wait_for(state="visible", timeout=10000)
            if delete_item.inner_text().strip() != "Delete":
                raise SystemExit("Test Lesson Slides delete label is missing")
            page.locator(".ls-join-code").evaluate_all(
                "nodes => nodes.forEach((node) => { node.textContent = '\u2014'; })"
            )
            menu_dest = out_dir / f"mck290-lesson-slides-test-delete-{width}.png"
            card_box = page.locator(".lesson-slides-table-card").bounding_box()
            menu_box = delete_item.bounding_box()
            if card_box is None or menu_box is None:
                raise SystemExit("Test Delete menu is outside the Lesson Slides card")
            left = min(card_box["x"], menu_box["x"])
            top = min(card_box["y"], menu_box["y"])
            right = max(card_box["x"] + card_box["width"], menu_box["x"] + menu_box["width"])
            bottom = max(card_box["y"] + card_box["height"], menu_box["y"] + menu_box["height"])
            page.screenshot(
                path=str(menu_dest),
                clip={
                    "x": max(0, left),
                    "y": max(0, top),
                    "width": right - max(0, left),
                    "height": bottom - max(0, top) + 8,
                },
            )
            written.append(menu_dest)
            context.close()
        browser.close()
    return written


def shoot_mck612(base: str, out_dir: Path, path: Path, state_path: Path) -> list[Path]:
    """MCK-612: highlight runs paint on teacher and student boards.

    Args:
        base: Loopback origin for the running LMS.
        out_dir: Directory for PNG files.
        path: LMS sqlite path.
        state_path: Playwright storage for staff login when capturing the teacher board.

    Returns:
        Written screenshot paths.
    """
    from playwright.sync_api import sync_playwright

    origin = assert_loopback(base if "://" in base else f"http://{base}").rstrip("/")
    prepared = prepare_mck272(path)
    class_id = int(prepared["class_id"])
    session_id = int(prepared["session_id"])
    tokens = prepared["tokens"]
    if not isinstance(tokens, dict):
        raise SystemExit("Demo visit tokens were not prepared.")
    publish_mck272_whiteboard(path, session_id)
    sys.path.insert(0, str(LMS_DIR))
    os.environ["LLOVES_DB"] = str(path)
    os.environ.setdefault("LOCAL_DEV_LOGIN", "1")
    from app import create_app
    from board_ops import fold_one_board

    app = create_app(db_path=path, testing=True)
    school = app.config["SCHOOL_DB"]
    maple = school.game.find_student_by_codename(class_id, "Maple")
    if maple is None:
        raise SystemExit("Maple is missing from the demo roster.")
    session = school.get_live_session(session_id)
    run_key = str(session.get("run_key") or "")
    if not run_key:
        raise SystemExit("Live session is missing a run key.")
    text = "Hello"
    runs = [{"len": 2, "bold": True}, {"len": 3, "underline": True, "size": "L"}]
    school.append_live_board_ops(
        int(session_id),
        "team:0",
        owner=str(int(maple["id"])),
        ops=[
            {
                "type": "text_upsert",
                "id": "mck612",
                "text": text,
                "x": 0.28,
                "y": 0.38,
                "color": "#0b3d91",
                "runs": runs,
            }
        ],
    )
    folded = fold_one_board(school.boards.load_keys(run_key, ["team:0"]))
    labels = folded.get("texts") or []
    match = next((row for row in labels if str(row.get("id") or "") == "mck612"), None)
    if match is None or match.get("runs") != runs:
        raise SystemExit("Fixture label did not store mixed highlight runs on team:0.")
    visit = str(tokens.get("Maple") or "")
    if not visit:
        raise SystemExit("Maple visit token missing.")
    teacher_email = staff_shawn_email(path)
    login_state(origin, state_path, teacher_email=teacher_email)
    staff_url = f"{origin}/staff/class/{class_id}?tab=live"
    out_dir.mkdir(parents=True, exist_ok=True)
    shots: list[Path] = []
    with sync_playwright() as playwright:
        browser = _launch(playwright)
        staff_ctx = browser.new_context(
            viewport={"width": 1280, "height": 800},
            storage_state=str(state_path),
        )
        staff = staff_ctx.new_page()
        staff.goto(staff_url, wait_until="domcontentloaded", timeout=60000)
        canvas_tab = staff.locator('.live-content-tab[data-tab="canvas"]')
        if canvas_tab.count():
            canvas_tab.click(timeout=30000)
        staff.locator("#formative-live-board:not([hidden])").wait_for(
            state="visible", timeout=60000
        )
        staff.locator("#formative-live-board:not([hidden]) .wb-live-tile").first.wait_for(
            state="visible", timeout=60000
        )
        staff.locator("#formative-live-board .wb-live-tile").first.click(timeout=15000)
        staff.locator("#wb-live-panel:not([hidden]) #wb-live-panel-canvas").wait_for(
            state="visible", timeout=45000
        )
        teacher_shot = out_dir / "mck612-text-format-teacher-desktop.png"
        staff.locator("#wb-live-panel").screenshot(path=str(teacher_shot))
        shots.append(teacher_shot)
        staff_ctx.close()
        for label, size in (("desktop", {"width": 1280, "height": 800}), ("phone", {"width": 390, "height": 844})):
            ctx = browser.new_context(viewport=size)
            page = ctx.new_page()
            _mck272_open_student(page, origin, visit)
            page.locator("#canvas-pane:not([hidden]) #student-canvas").wait_for(
                state="visible", timeout=45000
            )
            page.wait_for_timeout(1200)
            dest = out_dir / f"mck612-text-format-{label}.png"
            page.locator(".live-canvas-workspace").first.screenshot(path=str(dest))
            shots.append(dest)
            ctx.close()
        browser.close()
    return shots


def shoot_mck615(base: str, out_dir: Path, path: Path, state_path: Path) -> list[Path]:
    """MCK-615: a close push makes the student's rank card inert.

    One demo student ranks all four rows, the teacher closes the question
    over HTTP (the real ``results_view`` ``closed:1`` push), and ``/state``
    polls are blocked so only the push can lock the card. The shots are
    taken before the close, right after it, and after tapping every row.

    Args:
        base: Loopback origin for the running LMS.
        out_dir: Directory for PNG files.
        path: LMS sqlite path used by the running dev server.
        state_path: Playwright storage for the staff login that closes it.

    Returns:
        Written screenshot paths.

    Raises:
        SystemExit: A row or Submit still answered a tap after the close.
    """
    from playwright.sync_api import sync_playwright

    origin = assert_loopback(base if "://" in base else f"http://{base}").rstrip("/")
    prepared = prepare_mck272(path)
    class_id = int(prepared["class_id"])
    session_id = int(prepared["session_id"])
    visit = str(prepared["tokens"].get("Maple") or "")  # type: ignore[union-attr]
    if not visit:
        raise SystemExit("Maple visit token missing.")
    login_state(origin, state_path, teacher_email=staff_shawn_email(path))
    out_dir.mkdir(parents=True, exist_ok=True)
    shots: list[Path] = []
    probe = """() => {
        const card = document.querySelector('.student-live-card');
        if (!card) return null;
        const rows = [...card.querySelectorAll('[data-rank-id]')];
        const submit = card.querySelector('[data-live-submit]');
        return {
            status: card.dataset.liveCardStatus,
            liveRows: rows.filter((r) => !r.closest('[inert]')
                && getComputedStyle(r).pointerEvents !== 'none').length,
            tabbable: rows.filter((r) => r.getAttribute('tabindex') === '0').length,
            submitOn: Boolean(submit && !submit.disabled),
        };
    }"""
    with sync_playwright() as playwright:
        browser = _launch(playwright)
        staff = browser.new_context(storage_state=str(state_path)).request
        added = staff.post(
            f"{origin}/api/staff/class/{class_id}/live-lessons/M1/C1/add-question",
            data={
                "type": "rank",
                "text": "Order these from least to greatest.",
                "options": ["Two points", "A graph", "An equation", "A table"],
                "page_number": 3,
                "stage": "round",
                "save_to_bank": False,
            },
        )
        if not added.ok:
            raise SystemExit(f"add-question failed: {added.status}")
        item_id = str(added.json()["placement"]["item"]["id"])
        school = _mck208_school(path)
        school.ensure_live_session_items(session_id)
        row = next(
            item
            for item in school.list_live_session_items(session_id)
            if str(item.get("item_id") or "") == item_id
        )
        live_id = int(row["id"])
        published = staff.post(
            f"{origin}/api/live-sessions/{session_id}/items/{live_id}/publish",
            data={"publish_mode": "individual"},
        )
        if not published.ok:
            raise SystemExit(f"publish failed: {published.status}")
        ctx = browser.new_context(
            viewport={"width": 390, "height": 844}, has_touch=True
        )
        page = ctx.new_page()
        _mck272_open_student(page, origin, visit)
        page.locator(".student-live-card [data-rank-id]").first.wait_for(
            state="visible", timeout=60000
        )
        rows = page.locator(".student-live-card [data-rank-id]")
        for index in range(rows.count()):
            rows.nth(index).tap()
            page.wait_for_timeout(200)
        before = out_dir / "mck615-close-lock-before-close-390.png"
        page.screenshot(path=str(before))
        shots.append(before)
        page.route(
            "**/api/student/state*",
            lambda route: route.abort()
            if route.request.method == "GET"
            else route.continue_(),
        )
        closed = staff.post(f"{origin}/api/live-sessions/{session_id}/items/{live_id}/close", data={})
        if not closed.ok:
            raise SystemExit(f"close failed: {closed.status}")
        page.wait_for_timeout(2500)
        after = out_dir / "mck615-close-lock-after-close-push-390.png"
        page.screenshot(path=str(after))
        shots.append(after)
        pushed = page.evaluate(probe)
        rows = page.locator(".student-live-card [data-rank-id]")
        for index in range(rows.count()):
            rows.nth(index).tap(force=True, timeout=1000)
        page.wait_for_timeout(500)
        tapped = page.evaluate(probe)
        tapped_shot = out_dir / "mck615-close-lock-after-taps-390.png"
        page.screenshot(path=str(tapped_shot))
        shots.append(tapped_shot)
        ctx.close()
        browser.close()
    print(f"mck615 after push: {pushed}; after taps: {tapped}")
    for seen in (pushed, tapped):
        if seen and (seen["liveRows"] or seen["tabbable"] or seen["submitOn"]):
            raise SystemExit(f"Card still answers taps after close: {seen}")
    return shots


def shoot_mck280(base: str, out_dir: Path, path: Path, state_path: Path) -> list[Path]:
    """MCK-280: legend colours, no on-board names, show to class, no send.

    Visit tokens are used only to open student pages. This does not print
    them, or student names.

    Args:
        base: Loopback origin.
        out_dir: Directory for PNG files.
        path: LMS sqlite path.
        state_path: Staff storageState.

    Returns:
        Written screenshot paths.
    """
    from playwright.sync_api import sync_playwright

    origin = assert_loopback(base if "://" in base else f"http://{base}").rstrip("/")
    prepared = prepare_mck272(path)
    class_id = int(prepared["class_id"])
    session_id = int(prepared["session_id"])
    tokens = prepared["tokens"]
    if not isinstance(tokens, dict):
        raise SystemExit("Demo visit tokens were not prepared.")
    staff_url = f"{origin}/staff/class/{class_id}?tab=live"
    out_dir.mkdir(parents=True, exist_ok=True)
    shots: list[Path] = []
    with sync_playwright() as playwright:
        browser = _launch(playwright)
        staff_ctx = browser.new_context(
            viewport={"width": 1280, "height": 800},
            storage_state=str(state_path) if state_path.exists() else None,
        )
        staff = staff_ctx.new_page()
        staff.goto(staff_url, wait_until="domcontentloaded")
        staff.locator('.live-content-tab[data-tab="canvas"]').click(timeout=15000)
        staff.locator('[data-surface-publish="canvas"]').wait_for(state="visible", timeout=30000)
        if staff.locator("#wb-live-send").count():
            raise SystemExit("Send feedback is still on the board.")
        publish_mck272_whiteboard(path, session_id)
        mark_second_teammate_drew_and_left(path, session_id)
        staff.locator("#formative-live-board:not([hidden]) .wb-live-tile").first.wait_for(
            state="visible", timeout=30000
        )
        posted = staff.evaluate(
            """async () => {
              const id = document.getElementById('ap-root')?.dataset.liveSessionId || '';
              if (!id) return 'no-session';
              const res = await fetch(`/api/live-sessions/${id}/whiteboard-gallery/team:0/feedback`, {
                method: 'POST',
                credentials: 'same-origin',
                headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({
                  ops: [{type: 'text_upsert', id: 'm280', text: 'marked', x: 0.3, y: 0.4, color: '#dc2626'}],
                }),
              });
              return res.ok ? 'ok' : 'fail';
            }"""
        )
        if posted != "ok":
            raise SystemExit("Teacher ink was not saved.")
        staff.locator("#formative-live-board .wb-live-status").filter(
            has_text="Teacher wrote"
        ).first.wait_for(state="visible", timeout=15000)
        gallery = out_dir / "mck280-gallery-1280x800.png"
        staff.screenshot(path=str(gallery))
        shots.append(gallery)

        staff.locator("#formative-live-board .wb-live-tile").first.click()
        staff.locator("#wb-live-panel:not([hidden]) #wb-live-show").wait_for(
            state="visible", timeout=15000
        )
        staff.locator("#wb-live-legend .wb-legend-chip").nth(1).wait_for(
            state="visible", timeout=15000
        )
        for selector in ("#wb-live-pen", "#wb-live-undo", "#wb-live-show", "#wb-live-prev", "#wb-live-next"):
            staff.locator(selector).scroll_into_view_if_needed()
            if not staff.locator(selector).is_visible():
                raise SystemExit(f"Panel control is not visible: {selector}")
        panel = out_dir / "mck280-panel-1280x800.png"
        staff.locator("#wb-live-panel").screenshot(path=str(panel))
        shots.append(panel)

        maple_ctx = browser.new_context(viewport={"width": 1280, "height": 800})
        pine_ctx = browser.new_context(viewport={"width": 1280, "height": 800})
        maple = maple_ctx.new_page()
        pine = pine_ctx.new_page()
        _mck272_open_student(maple, origin, str(tokens["Maple"]))
        maple.locator("#canvas-pane:not([hidden]) #class-board-legend .wb-legend-chip").first.wait_for(
            state="visible", timeout=30000
        )
        if maple.locator(".name-chip").count():
            raise SystemExit("A name label is still drawn on the student board.")
        own = out_dir / "mck280-student-legend-1280x800.png"
        maple.locator("#canvas-pane").screenshot(path=str(own))
        shots.append(own)

        staff.locator("#wb-live-show").click()
        _mck272_open_student(pine, origin, str(tokens["Pine"]))
        pine.locator("#canvas-pane:not([hidden])").wait_for(state="visible", timeout=30000)
        pine.wait_for_function(
            """async () => {
              const res = await fetch('/api/student/board/mine?since=0&teacher_since=0', {credentials: 'same-origin'});
              if (!res.ok) return false;
              const data = await res.json();
              const board = data && data.class_board;
              if (!board || board.board_key !== 'team:0') return false;
              const legend = Array.isArray(board.legend) ? board.legend : [];
              if (legend.length < 2) return false;
              return JSON.stringify(board).includes('marked');
            }""",
            timeout=30000,
        )
        pine.locator("#class-board-legend .wb-legend-chip").nth(1).wait_for(
            state="visible", timeout=15000
        )
        if pine.locator(".name-chip").count():
            raise SystemExit("A name label is still drawn on the projected board.")
        shown = out_dir / "mck280-class-board-1280x800.png"
        pine.locator("#canvas-pane").screenshot(path=str(shown))
        shots.append(shown)
        browser.close()
    return shots



MCK581_CATCHUP_TOKEN = "mck581-cu"
MCK581_BOARD_STEM = "MCK-581 catch-up board"
MCK581_BG_IMAGE = "/static/test-fixtures/mck581-question-bg.png"


def _mck581_stroke(stroke_id: str) -> list[dict]:
    """One finished board stroke for shoot seeds."""
    return [
        {
            "type": "stroke_add",
            "id": stroke_id,
            "points": [[0.12, 0.22], [0.42, 0.58], [0.86, 0.34]],
        },
        {"type": "stroke_end", "id": stroke_id},
    ]


def _mck581_tiny_jpeg() -> bytes:
    """Distinct JPEG bytes for a seeded student board photo."""
    import io

    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (180, 130), (210, 95, 45)).save(buf, format="JPEG")
    return buf.getvalue()


def _mck581_staff_bundle(path: Path) -> tuple[object, object, object]:
    """Authenticated staff client and school for the shared dev sqlite."""
    sys.path.insert(0, str(LMS_DIR))
    os.environ["LLOVES_DB"] = str(path)
    os.environ.setdefault("LOCAL_DEV_LOGIN", "1")
    from app import create_app

    app = create_app(db_path=path, testing=True)
    school = app.config["SCHOOL_DB"]
    client = app.test_client()
    email = staff_shawn_email(path)
    client.get("/auth/google?portal=staff")
    client.get(f"/auth/google/callback?email={email}&name=Staff")
    return app, client, school


def _mck581_publish_live_board_poll(
    path: Path, class_id: int, session_id: int, *, stem: str = MCK581_BOARD_STEM
) -> tuple[int, int]:
    """Publish one individual Show Your Work poll on M1 C2."""
    _app, staff, school = _mck581_staff_bundle(path)
    del _app
    school.set_live_session_teacher_state(
        int(session_id),
        live_module="M1",
        live_slot="C2",
        stage="round",
        class_set=True,
        page_number=1,
    )
    posted = staff.post(
        f"/api/staff/class/{class_id}/live-lessons/M1/C2/add-question",
        json={
            "type": "poll",
            "text": stem,
            "page_number": 1,
            "stage": "round",
            "answer_with": "board",
            "image_url": MCK581_BG_IMAGE,
            "image_as_board_background": True,
            "save_to_bank": False,
        },
    )
    if posted.status_code >= 400:
        raise SystemExit(f"could not add MCK-581 board poll: {posted.status_code}")
    school.ensure_live_session_items(int(session_id))
    item = next(
        row
        for row in school.list_live_session_items(int(session_id))
        if str((row.get("item") or {}).get("text") or "") == stem
    )
    published = school.publish_live_session_item(
        int(session_id), int(item["id"]), publish_mode="individual"
    )
    return int(published["prompt_id"]), int(item["id"])


def prepare_mck581_catchup(path: Path) -> dict[str, object]:
    """End a fresh M1 C2 run with one SYW board seeded for catch-up shots.

    Maple keeps strokes and a student photo without a live submit. The link
    token is fixed at ``mck581-cu`` so QA can reuse ``/catchup/mck581-cu?play=1``.

    Returns:
        Token, class id, item id, student id, and canonical sign-in URL parts.
    """
    class_id = shawn_class_id(path)
    _app, _staff, school = _mck581_staff_bundle(path)
    del _app, _staff
    _mck208_end_active_live(school, class_id)
    teacher = school.get_user_by_email(staff_shawn_email(path))
    if teacher is None:
        raise SystemExit("Shawn staff user missing. Run with --seed first.")
    maple = school.game.find_student_by_codename(class_id, "Maple")
    if maple is None:
        raise SystemExit("Demo roster missing Maple.")
    maple_id = int(maple["id"])
    live = school.start_live_class_session(class_id, int(teacher["id"]))
    session_id = int(live["id"])
    school.game.begin_game(class_id)
    school.join_live_class_session(session_id, maple_id, codename="Maple")
    prompt_id, _item_id = _mck581_publish_live_board_poll(
        path, class_id, session_id, stem=MCK581_BOARD_STEM
    )
    board_key = f"solo:{maple_id}"
    school.append_question_board_ops(
        session_id, prompt_id, maple_id, _mck581_stroke("mck581-seed")
    )
    base, _gen = school._live_board_base_run_key(session_id)
    try:
        from question_board import question_run_key
    except ImportError:
        from lms.question_board import question_run_key

    run_key = question_run_key(base, prompt_id)
    try:
        from board_student_images import store_student_board_image
    except ImportError:
        from lms.board_student_images import store_student_board_image

    stored = store_student_board_image(
        school, class_id, run_key, board_key, _mck581_tiny_jpeg()
    )
    image_url = str(stored.get("image_url") or "")
    school.append_question_board_ops(
        session_id,
        prompt_id,
        maple_id,
        [
            {
                "type": "board_image_set",
                "id": "board-image",
                "url": image_url,
                "x": 0.08,
                "y": 0.12,
                "w": 0.38,
                "h": 0.42,
            }
        ],
    )
    school.submit_question_board(session_id, prompt_id, maple_id, "")
    school.end_live_class_session(session_id, record_participation=True)
    with school._lock:
        link = school.conn.execute(
            """
            SELECT id, run_key FROM catchup_links
            WHERE class_id = ? AND live_module = 'M1' AND live_slot = 'C2'
              AND COALESCE(is_test, 0) = 0
            """            ,
            (class_id,),
        ).fetchone()
        if link is None:
            sess = school.conn.execute(
                "SELECT run_key FROM live_class_sessions WHERE id = ?",
                (session_id,),
            ).fetchone()
            if sess is None:
                raise SystemExit("catch-up link missing after MCK-581 seed")
            link = school.conn.execute(
                "SELECT id, run_key FROM catchup_links WHERE class_id = ? AND run_key = ?",
                (class_id, str(sess["run_key"])),
            ).fetchone()
        if link is None:
            raise SystemExit("catch-up link missing after MCK-581 seed")
        run_key_row = str(link["run_key"])
        school.conn.execute(
            "DELETE FROM catchup_links WHERE class_id = ? AND token = ? AND id <> ?",
            (class_id, MCK581_CATCHUP_TOKEN, int(link["id"])),
        )
        school.conn.execute(
            """
            UPDATE catchup_links
            SET token = ?, is_open = 1, closed_at = NULL
            WHERE id = ?
            """,
            (MCK581_CATCHUP_TOKEN, int(link["id"])),
        )
        school.conn.execute(
            """
            UPDATE participation_runs
            SET is_real = 1, discarded = 0, teacher_kind_set = 1
            WHERE class_id = ? AND run_key = ?
            """,
            (class_id, run_key_row),
        )
        from participation import hash_pin

        school.conn.execute(
            """
            UPDATE students SET pin_hash = ?, pin_set_by = 'teacher', default_pin_ciphertext = NULL
            WHERE id = ?
            """,
            (hash_pin("5678"), maple_id),
        )
        school.conn.execute(
            "UPDATE classes SET require_catchup_pin_change = 0 WHERE id = ?",
            (class_id,),
        )
        item_row = school.conn.execute(
            """
            SELECT id FROM participation_items
            WHERE class_id = ? AND run_key = ? AND item_json LIKE ?
            ORDER BY id DESC LIMIT 1
            """,
            (class_id, run_key_row, f"%{MCK581_BOARD_STEM}%"),
        ).fetchone()
        school.conn.commit()
    item_id = int(item_row["id"]) if item_row else int(_item_id)
    return {
        "class_id": class_id,
        "token": MCK581_CATCHUP_TOKEN,
        "item_id": item_id,
        "student_id": maple_id,
        "student_codename": "Maple",
    }


def _mck581_assert_catchup_pixels(page: object) -> dict[str, object]:
    """Require ink, teacher background, and student photo on the catch-up board."""
    metrics = page.evaluate(  # type: ignore[attr-defined]
        """() => {
          const canvas = document.querySelector(
            '.qboard-phone .student-canvas, .student-canvas'
          );
          if (!canvas) return { error: 'missing canvas' };
          const ctx = canvas.getContext('2d');
          if (!ctx) return { error: 'missing ctx' };
          const { width, height } = canvas;
          if (width < 16 || height < 16) return { error: 'canvas too small', width, height };
          const data = ctx.getImageData(0, 0, width, height).data;
          let ink = 0;
          let photo = 0;
          let background = 0;
          for (let y = 0; y < height; y += 3) {
            for (let x = 0; x < width; x += 3) {
              const i = (y * width + x) * 4;
              const a = data[i + 3];
              if (a < 24) continue;
              const r = data[i];
              const g = data[i + 1];
              const b = data[i + 2];
              if (r > 200 && g > 85 && g < 150 && b < 90) photo += 1;
              else if (r > 40 && g > 40 && b > 40 && (r + g + b) < 620) ink += 1;
              else if (!(r > 245 && g > 245 && b > 245)) background += 1;
            }
          }
          return { ink, photo, background, width, height };
        }"""
    )
    if metrics.get("error"):
        raise SystemExit(f"catch-up board pixel check failed: {metrics}")
    if int(metrics.get("ink") or 0) < 8:
        raise SystemExit(f"catch-up board missing ink strokes: {metrics}")
    if int(metrics.get("background") or 0) < 12:
        raise SystemExit(f"catch-up board missing teacher background: {metrics}")
    if int(metrics.get("photo") or 0) < 6:
        raise SystemExit(f"catch-up board missing student photo: {metrics}")
    return metrics


def _mck581_shoot_catchup_board(
    base: str,
    out_dir: Path,
    path: Path,
    meta: dict[str, object],
) -> list[Path]:
    """Open the seeded catch-up board as Maple and screenshot both widths."""
    from playwright.sync_api import sync_playwright

    origin = assert_loopback(base if "://" in base else f"http://{base}").rstrip("/")
    school = _mck208_school(path)
    class_id = int(meta["class_id"])
    token = str(meta["token"])
    signin = _mck208_signin_url(origin, school, class_id, token)
    shots: list[Path] = []
    with sync_playwright() as playwright:
        browser = _launch(playwright)
        for label, size in (("390x844", (390, 844)), ("1280x800", (1280, 800))):
            context = browser.new_context(viewport={"width": size[0], "height": size[1]})
            page = context.new_page()
            _mck208_pin_signin(page, signin, path)
            page.goto(f"{origin}/catchup/{token}?play=1", wait_until="domcontentloaded")
            page.locator("#catchup-data, .catchup-questions").first.wait_for(
                state="visible", timeout=30000
            )
            board_slot = page.locator("[data-qboard-catchup]").first
            board_slot.wait_for(state="visible", timeout=30000)
            page.locator(".qboard-phone, .live-canvas-stage").first.wait_for(
                state="visible", timeout=45000
            )
            page.wait_for_timeout(1200)
            _mck581_assert_catchup_pixels(page)
            _mask_demo_identity(page)
            dest = out_dir / f"mck581-catchup-board-{label}.png"
            page.locator(".qboard-phone, .live-canvas-workspace").first.screenshot(path=str(dest))
            shots.append(dest)
            context.close()
        browser.close()
    return shots


def _mck581_verify_upload_submit_unlock(
    page: object,
    path: Path,
    class_id: int,
    session_id: int,
    visit_token: str,
    origin: str,
    *,
    stem: str = "MCK-581 upload lock",
) -> None:
    """Upload on a live board poll clears submit lock after the POST finishes."""
    prompt_id, _item = _mck581_publish_live_board_poll(path, class_id, session_id, stem=stem)
    del prompt_id
    fixture = LMS_DIR / "static" / "test-fixtures" / "mck581-question-bg.png"
    page.goto(f"{origin}/student/s/{visit_token}", wait_until="domcontentloaded")  # type: ignore[attr-defined]
    _mck215_reach_live_home(page)
    _mck215_dismiss_catchup_pin(page)
    card = page.locator(".student-live-card").filter(has_text=stem).first  # type: ignore[attr-defined]
    card.wait_for(state="visible", timeout=60000)
    card.locator(".qboard-phone").wait_for(state="visible", timeout=60000)  # type: ignore[attr-defined]
    file_input = card.locator("input[type='file']")  # type: ignore[attr-defined]
    file_input.set_input_files(str(fixture))
    card.locator(".wb-board-busy").wait_for(state="hidden", timeout=60000)  # type: ignore[attr-defined]
    page.wait_for_function(  # type: ignore[attr-defined]
        """(label) => {
          const card = [...document.querySelectorAll('.student-live-card')].find((node) =>
            node.textContent && node.textContent.includes(label)
          );
          const btn = card?.querySelector('.qboard-phone .prompt-submit');
          return btn && !btn.disabled && !btn.hidden;
        }""",
        arg=stem,
        timeout=60000,
    )

def shoot_mck581(base: str, out_dir: Path, path: Path, state_path: Path) -> list[Path]:
    """MCK-581: live stroke mid-drag, teacher feedback focus, opened board ink.

    Reuses the mck272 seeded board. Adds live upload submit-unlock, then seeds catch-up token ``mck581-cu``.

    Reuses the mck272 seeded board. Visit tokens and roster names are not logged.

    Args:
        base: Loopback LMS origin.
        out_dir: Artifact directory.
        path: LMS sqlite path.
        state_path: Staff Playwright storageState.

    Returns:
        Screenshot paths at 390×844 and 1280×800.
    """
    from playwright.sync_api import sync_playwright

    origin = assert_loopback(base if "://" in base else f"http://{base}").rstrip("/")
    prepared = prepare_mck272(path)
    class_id = int(prepared["class_id"])
    session_id = int(prepared["session_id"])
    tokens = prepared["tokens"]
    if not isinstance(tokens, dict):
        raise SystemExit("Demo visit tokens were not prepared.")
    publish_mck272_whiteboard(path, session_id)
    out_dir.mkdir(parents=True, exist_ok=True)
    shots: list[Path] = []

    def _midstroke_shot(page: object, width: int, height: int, name: str) -> None:
        canvas = page.locator("#student-canvas, .student-canvas").first  # type: ignore[attr-defined]
        canvas.wait_for(state="visible", timeout=30000)
        pen = page.locator('[data-tool="pen"]').first  # type: ignore[attr-defined]
        if pen.count():
            pen.click(timeout=5000)
        box = canvas.bounding_box()
        if not box or box["height"] < 40:
            raise SystemExit("Student board has no drawable area.")
        x = box["x"] + box["width"] * 0.32
        y = box["y"] + box["height"] * 0.45
        page.mouse.move(x, y)  # type: ignore[attr-defined]
        page.mouse.down()  # type: ignore[attr-defined]
        page.mouse.move(x + min(100, box["width"] * 0.22), y + 12, steps=10)  # type: ignore[attr-defined]
        page.wait_for_timeout(200)  # type: ignore[attr-defined]
        metrics = page.evaluate(  # type: ignore[attr-defined]
            """(pointer) => {
              const canvas = document.querySelector('.student-canvas');
              const ink = document.querySelector('canvas.live-canvas-ink');
              if (!canvas || !ink) return { error: 'missing layers' };
              const liveCtx = ink.getContext('2d');
              let near = 0;
              if (liveCtx) {
                const data = liveCtx.getImageData(0, 0, ink.width, ink.height).data;
                for (let i = 3; i < data.length; i += 16) {
                  if (data[i] < 24) continue;
                  const px = ((i / 4) % ink.width) / ink.width;
                  const py = Math.floor((i / 4) / ink.width) / ink.height;
                  const rect = ink.getBoundingClientRect();
                  const cssX = rect.left + px * rect.width;
                  const cssY = rect.top + py * rect.height;
                  if (Math.abs(cssY - pointer.y) < 18 && Math.abs(cssX - pointer.x) < 120) near += 1;
                  if (near > 3) break;
                }
              }
              return { near, z: getComputedStyle(ink).zIndex };
            }""",
            {"x": x + 50, "y": y + 6},
        )
        if metrics.get("error") or int(metrics.get("near") or 0) < 1:
            raise SystemExit(f"Live ink missing during stroke: {metrics}")
        dest = out_dir / name
        page.locator(".live-canvas-stage").first.screenshot(path=str(dest))  # type: ignore[attr-defined]
        shots.append(dest)
        page.mouse.up()  # type: ignore[attr-defined]

    with sync_playwright() as playwright:
        browser = _launch(playwright)
        for label, size in (("390x844", (390, 844)), ("1280x800", (1280, 800))):
            ctx = browser.new_context(viewport={"width": size[0], "height": size[1]})
            student = ctx.new_page()
            _mck272_open_student(student, origin, str(tokens["Maple"]))
            student.locator("#canvas-pane:not([hidden])").wait_for(state="visible", timeout=30000)
            _midstroke_shot(
                student,
                size[0],
                size[1],
                f"mck581-student-midstroke-{label}.png",
            )
            ctx.close()

        try:
            _mck581_publish_live_board_poll(
                path, class_id, session_id, stem="MCK-581 feedback focus"
            )
            staff_ctx = browser.new_context(
                viewport={"width": 1280, "height": 800},
                storage_state=str(state_path) if state_path.exists() else None,
            )
            staff = staff_ctx.new_page()
            staff.goto(f"{origin}/staff/class/{class_id}?tab=live", wait_until="domcontentloaded")
            staff.wait_for_function(
                f"() => Number(document.getElementById('ap-root')?.dataset?.liveSessionId || 0) === {session_id}",
                timeout=45000,
            )
            staff.locator('.live-content-tab[data-tab="questions"]').click(timeout=30000)
            board_card = staff.locator(".live-question-card").filter(
                has_text="MCK-581 feedback focus"
            )
            board_card.first.wait_for(state="visible", timeout=60000)
            board_card.first.click(timeout=10000)
            tile = board_card.locator('.wb-live .wb-live-tile[data-board-key^="solo:"]').first
            tile.wait_for(state="attached", timeout=60000)
            tile.evaluate("(el) => el.click()")
            staff.locator("#wb-live-panel:not([hidden])").wait_for(state="visible", timeout=30000)
            note = staff.locator("#wb-live-panel [data-wb-part='note']")
            note.wait_for(state="visible", timeout=15000)
            note.click()
            note.type("Mid-class note", delay=25)
            staff.wait_for_timeout(2600)
            focused = staff.evaluate(
                "() => document.activeElement && document.activeElement.getAttribute('data-wb-part')"
            )
            if focused != "note":
                raise SystemExit("Teacher feedback field lost focus during poll refresh.")
            focus_shot = out_dir / "mck581-teacher-feedback-focus-1280x800.png"
            staff.locator("#wb-live-feedback").screenshot(path=str(focus_shot))
            shots.append(focus_shot)
            board_shot = out_dir / "mck581-opened-board-1280x800.png"
            staff.locator("#wb-live-panel-canvas").screenshot(path=str(board_shot))
            shots.append(board_shot)
        except Exception as exc:
            print(f"mck581 teacher feedback shot skipped: {exc}")
        finally:
            staff_ctx.close()

        upload_ctx = browser.new_context(viewport={"width": 390, "height": 844})
        upload_page = upload_ctx.new_page()
        _mck581_verify_upload_submit_unlock(
            upload_page,
            path,
            class_id,
            session_id,
            str(tokens["Maple"]),
            origin,
        )
        upload_shot = out_dir / "mck581-live-upload-submit-unlocked-390x844.png"
        upload_page.locator(".student-live-card").filter(has_text="MCK-581 upload lock").locator(".qboard-phone").screenshot(
            path=str(upload_shot)
        )
        shots.append(upload_shot)
        upload_ctx.close()

        browser.close()
    catchup_meta = prepare_mck581_catchup(path)
    shots.extend(_mck581_shoot_catchup_board(base, out_dir, path, catchup_meta))
    return shots


def _mck291_mask_secrets(page: object) -> None:
    """Hide join codes and roster labels before a Set Class screenshot.

    The billboard text is replaced in place and the board is hidden. Roster
    name nodes are cleared by selector. Nothing from the page is printed.

    Args:
        page: Playwright page on Run Live Class setup.
    """
    page.evaluate(  # type: ignore[attr-defined]
        """() => {
          const board = document.querySelector('#ap-join-billboard');
          const codeEl = document.querySelector('#ap-join-billboard-code');
          const raw = (codeEl && codeEl.textContent ? codeEl.textContent : '').trim();
          if (codeEl) codeEl.textContent = '\\u00b7\\u00b7\\u00b7\\u00b7';
          if (board) board.hidden = true;
          const root = document.querySelector('#ap-root');
          if (root) root.removeAttribute('data-live-code');
          const placeholder = '\\u00b7\\u00b7\\u00b7\\u00b7';
          if (raw && raw !== placeholder && raw !== '\\u2014' && raw !== '----') {
            const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
            const nodes = [];
            while (walker.nextNode()) nodes.push(walker.currentNode);
            for (const node of nodes) {
              if (node.textContent && node.textContent.includes(raw)) {
                node.textContent = node.textContent.split(raw).join(placeholder);
              }
            }
          }
          document.querySelectorAll('.ap-att-name, #ap-att-list, .roster-names, .ap-roster-pin').forEach((el) => {
            el.textContent = '';
          });
          document.querySelectorAll('dialog[open]').forEach((dialog) => {
            if (typeof dialog.close === 'function') dialog.close();
          });
          document.querySelectorAll('#onb-tour, #onb-check, #whats-new-dialog').forEach((el) => {
            el.hidden = true;
          });
        }"""
    )


def _mck291_refuse_visible_secrets(page: object) -> None:
    """Stop the shot when a PIN, join code, or catch-up code is still on screen.

    The check reads visible text and does not include that text in the error.

    Args:
        page: Playwright page after masking.

    Raises:
        SystemExit: A secret pattern is still visible.
    """
    leaked = page.evaluate(  # type: ignore[attr-defined]
        """() => {
          const text = document.body ? document.body.innerText : '';
          if (/\\bPIN\\b[^\\n]{0,16}\\d{4}/i.test(text)) return 'pin';
          if (/catch-up code/i.test(text)) return 'catchup';
          const board = document.querySelector('#ap-join-billboard');
          if (board && !board.hidden) {
            const code = (document.querySelector('#ap-join-billboard-code') || {}).textContent || '';
            if (/[A-Za-z0-9]{4,}/.test(code) && !/^\\u00b7+$/.test(code.trim())) return 'join';
          }
          return '';
        }"""
    )
    if leaked:
        raise SystemExit("Refusing screenshot: a code or PIN is still visible")


def _mck291_scroll_calendar(page: object) -> dict[str, object]:
    """Scroll the Set Class day grid into the viewport.

    Args:
        page: Playwright page with the setup calendar rendered.

    Returns:
        Geometry after the scroll. ``ok`` is true when the grid and a day
        cell sit fully inside the viewport.
    """
    return page.evaluate(  # type: ignore[attr-defined]
        """() => {
          const grid = document.querySelector('#ap-day-grid');
          const cell = grid && grid.querySelector('.ap-day-cell');
          const bodyStyle = getComputedStyle(document.body);
          const shell = document.querySelector('.track-live-root');
          const shellStyle = shell ? getComputedStyle(shell) : null;
          if (!grid || !cell) return {ok: false, reason: 'missing'};
          const scroller = document.scrollingElement || document.documentElement;
          const beforeTop = grid.getBoundingClientRect().top;
          const beforeScroll = scroller.scrollTop;
          const needed = beforeTop < -2 || grid.getBoundingClientRect().bottom > window.innerHeight + 2;
          grid.scrollIntoView({block: 'center', inline: 'nearest'});
          const rect = grid.getBoundingClientRect();
          const cellRect = cell.getBoundingClientRect();
          const viewH = window.innerHeight;
          const viewW = window.innerWidth;
          const gridInView = rect.height > 40
            && rect.top >= -1 && rect.bottom <= viewH + 1
            && rect.left >= -1 && rect.right <= viewW + 1;
          const cellInView = cellRect.height > 8
            && cellRect.top >= -1 && cellRect.bottom <= viewH + 1
            && cellRect.left >= -1 && cellRect.right <= viewW + 1;
          const scrolled = Math.abs(scroller.scrollTop - beforeScroll) > 1;
          return {
            ok: gridInView && cellInView && (!needed || scrolled || gridInView),
            needed,
            scrolled,
            scrollTop: scroller.scrollTop,
            scrollHeight: scroller.scrollHeight,
            clientHeight: scroller.clientHeight,
            top: Math.round(rect.top),
            bottom: Math.round(rect.bottom),
            height: Math.round(rect.height),
            viewH,
            viewW,
            bodyOverflowY: bodyStyle.overflowY,
            shellOverflowY: shellStyle ? shellStyle.overflowY : '',
          };
        }"""
    )


def shoot_mck291(base: str, state_path: Path, out_dir: Path, path: Path) -> list[Path]:
    """Screenshot Set Class after scrolling the day calendar into view.

    Viewports are a phone (390x844), a tablet (768x1024), and a short desktop
    (1280x800). Join codes and roster labels are masked before the shot.

    Args:
        base: Loopback origin.
        state_path: Shawn's storageState.
        out_dir: Artifact directory.
        path: LMS sqlite path.

    Returns:
        PNG paths.
    """
    from playwright.sync_api import sync_playwright

    origin = assert_loopback(base if "://" in base else f"http://{base}").rstrip("/")
    class_id = shawn_class_id(path)
    home = assert_loopback(f"{origin}/staff")
    setup = assert_loopback(f"{origin}/staff/class/{class_id}?tab=live&run=1")
    viewports = ((390, 844), (768, 1024), (1280, 800))
    out_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    with sync_playwright() as playwright:
        browser = _launch(playwright)
        for width, height in viewports:
            context = browser.new_context(
                storage_state=str(state_path),
                viewport={"width": width, "height": height},
            )
            page = context.new_page()
            page.goto(home, wait_until="domcontentloaded", timeout=60000)
            link = page.locator("a.course-action-live")
            if link.count():
                link.first.click()
                page.wait_for_url("**tab=live**", timeout=30000)
            else:
                page.goto(setup, wait_until="domcontentloaded", timeout=60000)
            page.locator("#ap-root.is-set-class").wait_for(state="visible", timeout=30000)
            page.locator("#set-class-day-step").wait_for(state="visible", timeout=30000)
            page.locator("#ap-day-grid .ap-day-cell").first.wait_for(state="visible", timeout=30000)
            page.locator("#set-class-kind-live").wait_for(state="visible", timeout=15000)
            page.locator("#set-class-start").wait_for(state="visible", timeout=15000)
            skip = page.locator("[data-tour-skip]")
            if skip.count() and skip.first.is_visible():
                skip.first.click()
            _mck291_mask_secrets(page)
            _mck291_refuse_visible_secrets(page)
            metrics = _mck291_scroll_calendar(page)
            print(
                "mck291",
                f"{width}x{height}",
                {key: metrics.get(key) for key in (
                    "ok", "needed", "scrolled", "scrollTop", "scrollHeight",
                    "clientHeight", "top", "bottom", "height", "viewH",
                    "bodyOverflowY", "shellOverflowY",
                )},
            )
            if not metrics.get("ok"):
                context.close()
                browser.close()
                raise SystemExit(f"Calendar is not in view at {width}x{height}")
            if metrics.get("bodyOverflowY") not in {"auto", "scroll"}:
                context.close()
                browser.close()
                raise SystemExit(f"Set Class page does not scroll at {width}x{height}")
            _mck291_refuse_visible_secrets(page)
            dest = out_dir / f"mck291-set-class-calendar-{width}x{height}.png"
            page.screenshot(path=str(dest), full_page=False)
            written.append(dest)
            context.close()
        browser.close()
    return written


def shoot_mck494(base: str, state_path: Path, out_dir: Path, db: Path) -> list[Path]:
    """MCK-494: Overview tab and the Run Live Class Begin Module dialog.

    Uses the seeded demo class. Refuses the shot when Overview already
    contains a roster PIN cell. The dialog is opened with the Start
    control after the prompt endpoint names the next module.

    Args:
        base: Loopback origin.
        state_path: Staff storageState.
        out_dir: Directory for PNG files.
        db: LMS sqlite path, used to find the demo class.

    Returns:
        PNG paths written.
    """
    from playwright.sync_api import sync_playwright

    class_id = shawn_class_id(db)
    origin = assert_loopback(base if "://" in base else f"http://{base}").rstrip("/")
    out_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    with sync_playwright() as playwright:
        browser = _launch(playwright)
        context = browser.new_context(
            storage_state=str(state_path),
            viewport={"width": 1280, "height": 900},
        )
        page = context.new_page()
        page.goto(
            f"{origin}/staff/class/{class_id}?tab=ap",
            wait_until="domcontentloaded",
            timeout=60000,
        )
        page.locator("#begin-mod-current-table").wait_for(state="visible", timeout=20000)
        page.locator("nav.ap-subtabs").wait_for(state="visible", timeout=10000)
        if page.locator(".ap-roster-pin").count():
            context.close()
            browser.close()
            raise SystemExit("Refusing screenshot: Overview includes roster PIN cells")
        if page.locator("#ap-panel-overview #begin-mod-past").count():
            context.close()
            browser.close()
            raise SystemExit("Refusing screenshot: Past modules table is on Overview")
        if page.locator("#begin-mod-past").is_visible():
            context.close()
            browser.close()
            raise SystemExit("Refusing screenshot: Past modules table is visible on Overview")
        overview = out_dir / "mck-494-ap-overview-1280.png"
        page.screenshot(path=str(overview), full_page=True)
        written.append(overview)

        started = page.request.post(f"{origin}/staff/class/{class_id}/run-live")
        page.goto(started.url, wait_until="domcontentloaded", timeout=60000)
        page.locator("#set-class-start").wait_for(state="visible", timeout=20000)
        module = page.evaluate(
            """async (classId) => {
              const modules = ["M1", "M2", "M3", "M4", "M5", "M6", "M7", "M8"];
              for (const mod of modules) {
                const res = await fetch(
                  `/api/classes/${classId}/live-session/begin-module-prompt?module=${mod}&slot=C1&is_test=0`,
                  { credentials: "same-origin", headers: { Accept: "application/json" } }
                );
                const body = await res.json();
                if (body && body.prompt && body.prompt.title) return mod;
              }
              return "";
            }""",
            class_id,
        )
        if not module:
            context.close()
            browser.close()
            raise SystemExit("Seeded class did not offer Begin Module for M1–M8")
        page.locator("#live-module-select").select_option(str(module))
        page.locator("#set-class-start").click()
        override = page.locator("#set-class-override-dialog")
        try:
            override.wait_for(state="visible", timeout=4000)
            page.locator("#set-class-override-continue").click()
        except Exception:
            pass
        finish = page.locator("#finish-module-dialog")
        try:
            finish.wait_for(state="visible", timeout=4000)
            page.locator('#finish-module-dialog button[value="start"]').click()
        except Exception:
            pass
        dialog_box = page.locator("#begin-live-module-dialog")
        dialog_box.wait_for(state="visible", timeout=15000)
        dialog = out_dir / "mck-494-begin-module-prompt-1280.png"
        dialog_box.screenshot(path=str(dialog))
        written.append(dialog)
        context.close()
        browser.close()
    return written


def _mask_demo_identity(page: object) -> None:
    """Replace on-screen demo names before a shot. Does not print them."""

    page.evaluate(  # type: ignore[attr-defined]
        """() => {
          const name = document.getElementById("me-name");
          if (name) name.textContent = "Student";
          document.querySelectorAll(".sb-espn-name").forEach((el) => {
            el.textContent = "Team";
          });
          const people = document.querySelector(".me-team-people");
          if (people) people.textContent = "";
          const welcome = document.getElementById("game-show-welcome");
          if (welcome) welcome.textContent = "";
        }"""
    )


def _refuse_private_text(page: object, secrets: list[str]) -> None:
    """Stop if the visible page contains an email or a known code.

    Args:
        page: Playwright page.
        secrets: Codes that must not be visible. They are not included in the error.
    """

    text = page.locator("body").inner_text()  # type: ignore[attr-defined]
    if "@" in text:
        raise SystemExit("Refusing screenshot: page text contains an email")
    for secret in secrets:
        token = str(secret or "").strip()
        if token and token in text:
            raise SystemExit("Refusing screenshot: page text contains a code")


def shoot_mck495(base: str, out_dir: Path, path: Path) -> list[Path]:
    """MCK-495: full-width Q1 card, push-order dock, and blue/green bars.

    Uses the seeded demo class. The shots mask the on-screen name and
    refuse to save if an email or a known code is visible.

    Args:
        base: Loopback origin.
        out_dir: Directory for PNG files.
        path: LMS sqlite path.

    Returns:
        PNG paths written.
    """

    from playwright.sync_api import sync_playwright

    origin = assert_loopback(base if "://" in base else f"http://{base}").rstrip("/")
    school = _mck208_school(path)
    class_id = shawn_class_id(path)
    teacher = school.get_user_by_email(SHAWN_EMAIL)
    if teacher is None:
        raise SystemExit("Staff user missing. Run with --seed first.")
    _mck208_end_active_live(school, class_id)
    live = school.start_live_class_session(class_id, int(teacher["id"]), is_test=True)
    session_id = int(live["id"])
    school.set_live_session_teacher_state(
        session_id,
        live_module="M1",
        live_slot="C2",
        stage="round",
        page_number=4,
        page_id="round_1",
    )
    specs = (
        {
            "text": "Which expression equals 2 + 2?",
            "options": ["3", "4", "5", "6"],
            "correct_index": 1,
            "stamp": "2026-11-23T15:01:00",
            "close": False,
            "answer": False,
            "show_answer": False,
        },
        {
            "text": "Which shape has four equal sides?",
            "options": ["circle", "square", "triangle", "hexagon"],
            "correct_index": 1,
            "stamp": "2026-11-23T15:02:00",
            "close": True,
            "answer": True,
            "show_answer": True,
        },
        {
            "text": "Which value is greater than 10?",
            "options": ["4", "7", "12", "9"],
            "correct_index": 2,
            "stamp": "2026-11-23T15:03:00",
            "close": True,
            "answer": False,
            "show_answer": False,
        },
    )
    tokens: list[str] = []
    for spec in specs:
        placed = school.add_staff_question_to_class_playlist(
            class_id,
            "M1",
            "C2",
            page_number=4,
            stage="round",
            question_type="mc",
            text=str(spec["text"]),
            options=list(spec["options"]),
            correct_index=int(spec["correct_index"]),
        )
        tokens.append(str(placed.get("item_id") or ""))
    school.ensure_live_session_items(session_id)
    listed = list(school.list_live_session_items(session_id))
    rows = []
    for token in tokens:
        rows.append(
            next(item for item in listed if str(item.get("item_id") or "") == token)
        )
    student = school.game.find_student_by_codename(class_id, "Maple")
    if student is None:
        raise SystemExit("Demo student missing. Run with --seed first.")
    student_id = int(student["id"])
    for spec, row in zip(specs, rows):
        published = school.publish_live_session_item(
            session_id, int(row["id"]), publish_mode="individual"
        )
        with school._lock:
            school.conn.execute(
                "UPDATE live_session_items SET published_at = ? WHERE id = ?",
                (str(spec["stamp"]), int(row["id"])),
            )
            school.conn.commit()
        if spec["answer"]:
            prompt = school._prompt_for_live_item(published)
            if prompt is None:
                raise SystemExit("Published question has no prompt")
            school.submit_live_prompt_response(
                int(prompt["id"]), student_id, {"choice": "B"}
            )
            # A second roster answer makes the default blue fill visible.
            with school.game._lock:
                other = school.game.conn.execute(
                    "SELECT id FROM students WHERE class_id = ? AND id != ? ORDER BY id LIMIT 1",
                    (class_id, student_id),
                ).fetchone()
            if other is not None:
                school.submit_live_prompt_response(
                    int(prompt["id"]), int(other["id"]), {"choice": "A"}
                )
        if spec["close"]:
            school.close_live_session_item(session_id, int(row["id"]))
        if spec["show_answer"]:
            school.update_live_session_item_settings(
                session_id, int(row["id"]), show_answer=True
            )
    school.join_live_class_session(session_id, student_id, codename="Maple")
    attendees = school.list_live_session_attendees(session_id)
    visit = str(
        next(row["visit_token"] for row in attendees if row.get("codename") == "Maple")
    )
    payload = school.student_live_items_payload(session_id, student_id)
    active_n = len(payload.get("active_questions") or [])
    closed_n = len(payload.get("closed_results") or [])
    if active_n < 1 or closed_n < 2:
        raise SystemExit(f"expected open and closed questions, got {active_n} and {closed_n}")
    url = f"{origin}/student/s/{visit}"
    secrets = [
        str(live.get("session_code") or ""),
        visit,
        "1234",
        "9999",
    ]
    out_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    try:
        with sync_playwright() as playwright:
            browser = _launch(playwright)
            context = browser.new_context(viewport={"width": 1280, "height": 1000})
            page = context.new_page()
            page.goto(url, wait_until="domcontentloaded")
            _mck215_reach_live_home(page)
            _mck215_dismiss_catchup_pin(page)
            page.locator('.student-live-card[data-q-label="Q1"]').wait_for(
                state="visible", timeout=20000
            )
            graph = page.locator('.student-live-card[data-q-label="Q2"] .mc-results-graph')
            graph.wait_for(state="visible", timeout=20000)
            bars = graph.locator(".mc-results-row").evaluate_all(
                """els => els.map((el) => ({
                  correct: el.classList.contains("is-correct"),
                  fill: getComputedStyle(el.querySelector(".mc-results-fill")).backgroundColor
                }))"""
            )
            blue = "rgb(147, 197, 253)"
            green = "rgb(134, 211, 154)"
            correct = [row for row in bars if row.get("correct")]
            plain = [row for row in bars if not row.get("correct")]
            if len(correct) != 1 or correct[0].get("fill") != green:
                raise SystemExit("correct bar is not green")
            if not plain or any(row.get("fill") != blue for row in plain):
                raise SystemExit("default bars are not blue")
            graph_path = out_dir / "mck495-bar-graph-blue-correct-green.png"
            graph.screenshot(path=str(graph_path))
            written.append(graph_path)
            buttons = page.locator('[aria-label="Minimize"]')
            count = buttons.count()
            if count < 2:
                raise SystemExit("closed questions are missing a minimize control")
            for _ in range(count):
                page.locator('[aria-label="Minimize"]').last.click()
                page.locator(".student-question-dock-chip.is-question").first.wait_for(
                    state="visible", timeout=5000
                )
            labels = page.locator(".student-question-dock-chip.is-question").evaluate_all(
                "els => els.map((el) => el.getAttribute('data-q-label'))"
            )
            if labels != ["Q2", "Q3"]:
                raise SystemExit("right panel is not in push order")
            metrics = page.evaluate(
                """() => {
                  const card = document.querySelector(".student-live-card");
                  const main = document.getElementById("live-response");
                  if (!card || !main) return null;
                  const cardBox = card.getBoundingClientRect();
                  const mainBox = main.getBoundingClientRect();
                  return {
                    card: Math.round(cardBox.width),
                    main: Math.round(mainBox.width),
                    q: card.getAttribute("data-q-label"),
                    minimize: card.querySelector('[aria-label="Minimize"]') ? 1 : 0,
                    open: document.querySelectorAll(".student-live-card").length
                  };
                }"""
            )
            if not metrics or metrics.get("q") != "Q1" or metrics.get("minimize") or metrics.get("open") != 1:
                raise SystemExit("open card is not a single full Q1 without minimize")
            if int(metrics["card"]) < int(metrics["main"]) * 0.75:
                raise SystemExit(
                    f"question card is not full width ({metrics['card']} of {metrics['main']})"
                )
            _mask_demo_identity(page)
            _refuse_private_text(page, secrets)
            card_path = out_dir / "mck495-full-width-q1-push-order.png"
            page.screenshot(path=str(card_path), full_page=False)
            written.append(card_path)
            context.close()
            browser.close()
    except SystemExit:
        raise
    except Exception as err:
        message = str(err)
        for secret in secrets:
            token = str(secret or "")
            if token:
                message = message.replace(token, "[redacted]")
        raise SystemExit(message) from None
    return written


def prepare_mck496_teacher(path: Path, origin: str) -> dict[str, int | str]:
    """Publish one multiple-choice question and return the teacher URL.

    The card is active and graph-bearing so the footer can show the order
    toggle, Show answer, Responses & points, Minimize, Close, and (Re)move.
    The stem names no student.

    Args:
        path: Sqlite path the dev server uses.
        origin: Loopback LMS origin.

    Returns:
        ``live_item_id`` and ``teacher_url``.
    """
    school = _mck208_school(path)
    class_id = shawn_class_id(path)
    teacher = school.get_user_by_email(SHAWN_EMAIL)
    if teacher is None:
        raise SystemExit("Staff user missing. Run with --seed first.")
    _mck208_end_active_live(school, class_id)
    live = school.start_live_class_session(class_id, int(teacher["id"]))
    session_id = int(live["id"])
    school.set_live_session_teacher_state(
        session_id,
        stage="round",
        live_module="M1",
        live_slot="C1",
        page_id="round_1",
        class_set=True,
    )
    placement = school.add_staff_question_to_class_playlist(
        class_id,
        "M1",
        "C1",
        question_type="mc",
        text="Which representation is linear?",
        page_number=4,
        stage="round",
        options=["A curve", "A straight line", "A circle", "A point"],
        correct_index=1,
    )
    items = school.ensure_live_session_items(session_id)
    row = next(item for item in items if item["item_id"] == placement["item_id"])
    live_item_id = int(row["id"])
    school.publish_live_session_item(session_id, live_item_id, publish_mode="individual")
    base = assert_loopback(origin if "://" in origin else f"http://{origin}").rstrip("/")
    return {
        "live_item_id": live_item_id,
        "teacher_url": f"{base}/staff/class/{class_id}?tab=live&live_session_id={session_id}",
    }


def shoot_mck496(base: str, state_path: Path, out_dir: Path, path: Path) -> list[Path]:
    """MCK-496: one teacher question card with a single footer button row.

    The shot is the card only, at a desktop width. It refuses a card that
    still has a visibility checkbox, wraps the footer, or clips a button.

    Args:
        base: Loopback LMS origin.
        state_path: Staff Playwright storageState.
        out_dir: Artifact directory.
        path: LMS sqlite path.

    Returns:
        The PNG path.
    """
    from playwright.sync_api import sync_playwright

    meta = prepare_mck496_teacher(path, base)
    item_id = int(meta["live_item_id"])
    out_dir.mkdir(parents=True, exist_ok=True)
    dest = out_dir / "mck496-question-footer-1280.png"
    card_sel = f'.live-question-card[data-live-item-id="{item_id}"]'
    with sync_playwright() as playwright:
        browser = _launch(playwright)
        context = browser.new_context(
            storage_state=str(state_path), viewport={"width": 1280, "height": 900}
        )
        page = context.new_page()
        page.goto(str(meta["teacher_url"]), wait_until="domcontentloaded", timeout=60000)
        page.locator("body.staff-shell").wait_for(state="attached", timeout=30000)
        questions = page.locator('.live-content-tab[data-tab="questions"]')
        if questions.count():
            questions.click(timeout=10000)
        card = page.locator(card_sel)
        for _ in range(8):
            if card.count() and card.is_visible():
                break
            nxt = page.locator("#live-stage-next")
            if nxt.count() == 0 or nxt.is_disabled():
                break
            nxt.click()
            page.wait_for_timeout(400)
        card.wait_for(state="visible", timeout=20000)
        card.locator("[data-live-q-footer]").wait_for(state="visible", timeout=15000)
        card.locator('[data-live-q-footer] button[data-mc-order="default"]').wait_for(
            state="visible", timeout=15000
        )
        if card.locator(".mc-results-graph .mc-results-controls").count():
            raise SystemExit("graph toggles are still inside the results graph")
        if page.locator("[data-live-results-toggle]").count():
            raise SystemExit("visibility checkbox is still on the question card")
        layout = card.locator("[data-live-q-footer]").evaluate(
            """(footer) => {
              const buttons = [...footer.querySelectorAll("button")];
              const boxes = buttons.map((button) => {
                const box = button.getBoundingClientRect();
                return { text: (button.textContent || "").trim(), top: box.top, left: box.left, right: box.right, bottom: box.bottom, width: box.width, height: box.height };
              });
              const footerBox = footer.getBoundingClientRect();
              const tops = boxes.map((box) => box.top);
              return {
                labels: boxes.map((box) => box.text),
                topDelta: tops.length ? Math.max(...tops) - Math.min(...tops) : 0,
                overflow: footer.scrollWidth - footer.clientWidth,
                clipped: boxes.some((box) => box.right > footerBox.right + 1 || box.left < footerBox.left - 1 || box.bottom > footerBox.bottom + 1 || box.width < 8),
              };
            }"""
        )
        expected = [
            "Option order",
            "Most picked",
            "Show answer",
            "Responses & points",
            "Minimize",
            "Close",
            "(Re)move",
        ]
        if layout["labels"] != expected:
            raise SystemExit(f"footer buttons {layout['labels']}")
        if layout["topDelta"] > 2 or layout["overflow"] > 1 or layout["clipped"]:
            raise SystemExit(
                f"footer wrapped or clipped delta={layout['topDelta']} overflow={layout['overflow']} clipped={layout['clipped']}"
            )
        _mck281_blank_identity(page)
        page.wait_for_timeout(200)
        card.screenshot(path=str(dest))
        context.close()
        browser.close()
    return [dest]

def shoot_mck497(out_dir: Path) -> list[Path]:
    """Centered read-only Show on Board overlay for one whiteboard poll.

    Uses a synthetic roster and a line on the board. The shot is the
    student overlay only. It does not print a visit token or an email.

    Args:
        out_dir: Directory for the PNG.

    Returns:
        The PNG path.
    """
    sys.path.insert(0, str(LMS_DIR))
    sys.path.insert(0, str(ROOT))
    os.environ["ALLOW_DEV_VERIFICATION_CODE"] = "1"
    os.environ.pop("GOOGLE_CLIENT_ID", None)
    import logging

    logging.getLogger("werkzeug").setLevel(logging.ERROR)
    logging.getLogger("auth").setLevel(logging.ERROR)
    logging.getLogger("email_service").setLevel(logging.ERROR)
    from app import create_app  # noqa: E402

    tmp = tempfile.TemporaryDirectory()
    root = Path(tmp.name)
    app = create_app(db_path=root / "lloves.sqlite", data_dir=root, testing=True)
    school = app.config["SCHOOL_DB"]
    staff = app.test_client()
    school.activate_from_semester_json()
    email = "fixture-staff" + "@" + "example.com"
    teacher = school.register_staff(email)
    offering = school.assign_course(teacher_user_id=int(teacher["id"]), ontario_code="MCR3U")
    staff.get("/auth/google?portal=staff")
    staff.get(f"/auth/google/callback?email={email}&name=T")
    code = school.get_user_by_email(email)["verification_code"]
    staff.post("/verify-email", data={"code": code})
    created = staff.post(
        "/api/staff/classes",
        json={
            "offering_id": int(offering["id"]),
            "days": "M/W/F",
            "time": "2:00pm",
            "codenames": ["P1"],
        },
    )
    class_id = int(created.get_json()["class"]["id"])
    live = school.start_live_class_session(class_id, int(teacher["id"]), is_test=True)
    session_id = int(live["id"])
    staff.post(
        f"/api/live-sessions/{session_id}/teacher-state",
        json={"live_module": "M1", "live_slot": "C2", "stage": "round"},
    )
    school.game.begin_game(class_id)
    student = school.game.find_student_by_codename(class_id, "P1")
    if student is None:
        raise SystemExit("synthetic roster missing")
    student_id = int(student["id"])
    school.join_live_class_session(session_id, student_id, codename="P1")
    posted = staff.post(
        f"/api/staff/class/{class_id}/live-lessons/M1/C2/add-question",
        json={
            "type": "poll",
            "text": "Sketch",
            "page_number": 1,
            "stage": "round",
            "answer_with": "board",
            "live_points": 1,
            "save_to_bank": False,
        },
    )
    if posted.status_code >= 400:
        raise SystemExit("could not add the whiteboard poll")
    school.ensure_live_session_items(session_id)
    item = None
    for row in school.list_live_session_items(session_id):
        body = row.get("item") if isinstance(row.get("item"), dict) else {}
        if str(body.get("text") or "") == "Sketch":
            item = row
            break
    if item is None:
        raise SystemExit("whiteboard poll missing")
    school.publish_live_session_item(session_id, int(item["id"]), publish_mode="individual")
    fresh = None
    for row in school.list_live_session_items(session_id):
        body = row.get("item") if isinstance(row.get("item"), dict) else {}
        if str(body.get("text") or "") == "Sketch":
            fresh = row
            break
    if fresh is None or fresh.get("prompt_id") in (None, ""):
        raise SystemExit("whiteboard poll was not published")
    prompt_id = int(fresh["prompt_id"])
    school.append_question_board_ops(
        session_id,
        prompt_id,
        student_id,
        [
            {"type": "stroke_add", "id": "line", "points": [[0.15, 0.7], [0.5, 0.25], [0.82, 0.62]]},
            {"type": "stroke_end", "id": "line"},
        ],
    )
    key = f"solo:{student_id}"
    shown = staff.post(
        f"/api/live-sessions/{session_id}/questions/{prompt_id}/boards/{key}/show"
    )
    if shown.status_code != 200 or not (shown.get_json() or {}).get("projected"):
        raise SystemExit("Show on Board did not project")
    token_row = school.conn.execute(
        """
        SELECT visit_token FROM live_session_attendees
        WHERE live_session_id = ? AND student_id = ?
        """,
        (session_id, student_id),
    ).fetchone()
    token = str(token_row["visit_token"] if token_row else "")
    if not token:
        raise SystemExit("student seat missing")
    port = 8797
    origin = f"http://127.0.0.1:{port}"
    assert_loopback(origin)

    def run_server() -> None:
        app.run(host="127.0.0.1", port=port, threaded=True, use_reloader=False)

    threading.Thread(target=run_server, daemon=True).start()
    deadline = time.time() + 20
    up = False
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(origin + "/health", timeout=0.4) as response:
                up = response.status == 200
                if up:
                    break
        except (OSError, urllib.error.URLError):
            time.sleep(0.15)
    if not up:
        raise SystemExit("local LMS did not start")
    dest = out_dir / "mck497-show-on-board.png"
    out_dir.mkdir(parents=True, exist_ok=True)
    from playwright.sync_api import sync_playwright  # noqa: E402

    with sync_playwright() as playwright:
        browser = _launch(playwright)
        context = browser.new_context(viewport={"width": 1280, "height": 900})
        page = context.new_page()
        try:
            page.goto(f"{origin}/student/s/{token}", wait_until="domcontentloaded", timeout=30000)
            _mck215_reach_live_home(page)
            page.locator("#poll-board-overlay:not([hidden])").wait_for(state="visible", timeout=20000)
            _mck215_dismiss_catchup_pin(page)
            page.locator("#poll-board-overlay:not([hidden]) .poll-board-frame").wait_for(
                state="visible", timeout=10000
            )
            box = page.locator("#poll-board-overlay .poll-board-frame").bounding_box()
            if not box:
                raise SystemExit("projected board frame missing")
            page.screenshot(path=str(dest), full_page=False)
        finally:
            browser.close()
    return [dest]

def _mck499_png(path: Path) -> None:
    """Write a nameless solid PNG the question card can load.

    Args:
        path: Destination under the LMS static folder. The caller deletes it.
    """

    import struct
    import zlib

    width, height = 960, 720

    def chunk(tag: bytes, data: bytes) -> bytes:
        """One PNG chunk with its length and checksum."""
        return (
            struct.pack(">I", len(data))
            + tag
            + data
            + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
        )

    row = b"\x00" + bytes([36, 99, 168]) * width
    raw = row * height
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    path.write_bytes(
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(raw, 9))
        + chunk(b"IEND", b"")
    )


def shoot_mck504(base: str, out_dir: Path, path: Path) -> list[Path]:
    """MCK-504: board feedback strip, overlay toolbar, and MC card at 375px.

    Boots an isolated sqlite and local LMS on loopback port 8798 so the
    student page matches the scripted board and MC rows. Shots mask roster
  labels and refuse to save when a visit token or session code shows.

    Args:
        base: Loopback base URL (host check only).
        out_dir: Directory for PNG files.
        path: Unused (keeps ``--scenario`` signature stable).

    Returns:
        PNG paths written.
    """
    del path  # isolated sqlite; do not write the shared dev file.

    sys.path.insert(0, str(LMS_DIR))
    sys.path.insert(0, str(ROOT))
    os.environ["ALLOW_DEV_VERIFICATION_CODE"] = "1"
    os.environ.pop("GOOGLE_CLIENT_ID", None)
    import logging

    logging.getLogger("werkzeug").setLevel(logging.ERROR)
    logging.getLogger("auth").setLevel(logging.ERROR)
    logging.getLogger("email_service").setLevel(logging.ERROR)
    from app import create_app  # noqa: E402
    from playwright.sync_api import sync_playwright

    tmp = tempfile.TemporaryDirectory()
    root = Path(tmp.name)
    app = create_app(db_path=root / "lloves.sqlite", data_dir=root, testing=True)
    school = app.config["SCHOOL_DB"]
    staff = app.test_client()
    school.activate_from_semester_json()
    teacher = school.register_staff("fixture-staff@example.com")
    offering = school.assign_course(teacher_user_id=int(teacher["id"]), ontario_code="MCR3U")
    staff.get("/auth/google?portal=staff")
    staff.get("/auth/google/callback?email=fixture-staff@example.com&name=T")
    code = school.get_user_by_email("fixture-staff@example.com")["verification_code"]
    staff.post("/verify-email", data={"code": code})
    created = staff.post(
        "/api/staff/classes",
        json={
            "offering_id": int(offering["id"]),
            "days": "M/W/F",
            "time": "2:00pm",
            "codenames": ["P1"],
        },
    )
    class_id = int(created.get_json()["class"]["id"])
    live = school.start_live_class_session(class_id, int(teacher["id"]), is_test=True)
    session_id = int(live["id"])
    school.game.begin_game(class_id)
    school.set_live_session_teacher_state(
        session_id,
        live_module="M1",
        live_slot="C2",
        stage="round",
        page_number=4,
        page_id="round_1",
        student_view={"questions": "student"},
    )
    staff.post(
        f"/api/live-sessions/{session_id}/teacher-state",
        json={"live_module": "M1", "live_slot": "C2", "stage": "round", "page_number": 1},
    )
    posted = staff.post(
        f"/api/staff/class/{class_id}/live-lessons/M1/C2/add-question",
        json={
            "type": "poll",
            "text": "Sketch your answer on the board.",
            "page_number": 1,
            "stage": "round",
            "answer_with": "board",
            "save_to_bank": False,
        },
    )
    if posted.status_code >= 400:
        raise SystemExit("could not add the board question")
    school.ensure_live_session_items(session_id)
    board_row = next(
        item
        for item in school.list_live_session_items(session_id)
        if str((item.get("item") or {}).get("text") or "") == "Sketch your answer on the board."
    )
    published_board = school.publish_live_session_item(
        session_id, int(board_row["id"]), publish_mode="individual"
    )
    board_prompt = school._prompt_for_live_item(published_board)
    if board_prompt is None:
        raise SystemExit("Board prompt missing")
    board_prompt_id = int(board_prompt["id"])
    student = school.game.find_student_by_codename(class_id, "P1")
    if student is None:
        raise SystemExit("Synthetic roster missing")
    student_id = int(student["id"])
    school.join_live_class_session(session_id, student_id, codename="P1")
    board_key = f"solo:{student_id}"
    school.save_question_board_feedback(
        session_id, board_prompt_id, board_key, "Strong triangle sketch."
    )
    token_row = school.conn.execute(
        """
        SELECT visit_token FROM live_session_attendees
        WHERE live_session_id = ? AND student_id = ?
        """,
        (session_id, student_id),
    ).fetchone()
    visit = str(token_row["visit_token"] if token_row else "")
    if not visit:
        raise SystemExit("student seat missing")
    port = 8798
    origin = f"http://127.0.0.1:{port}"
    assert_loopback(origin)

    def run_server() -> None:
        app.run(host="127.0.0.1", port=port, threaded=True, use_reloader=False)

    threading.Thread(target=run_server, daemon=True).start()
    deadline = time.time() + 25
    up = False
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(origin + "/health", timeout=0.4) as response:
                up = response.status == 200
                if up:
                    break
        except (OSError, urllib.error.URLError):
            time.sleep(0.15)
    if not up:
        raise SystemExit("local LMS for mck504 did not start")

    out_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    url = f"{origin}/student/s/{visit}"
    viewport = {"width": 375, "height": 667}

    def shot_card(page: object, wait: str, name: str) -> None:
        """Mask the demo name, then crop one live question card."""
        card = page.locator(".student-live-card.is-open-focus").first  # type: ignore[attr-defined]
        card.wait_for(state="visible", timeout=60000)  # type: ignore[attr-defined]
        card.locator(wait).first.wait_for(state="visible", timeout=90000)  # type: ignore[attr-defined]
        _mask_demo_identity(page)
        _refuse_private_text(page, [visit, str(live.get("session_code") or "")])
        dest = out_dir / name
        box = card.bounding_box()
        if not box:
            raise SystemExit("student question card has no box")
        page.screenshot(  # type: ignore[attr-defined]
            path=str(dest),
            clip={
                "x": max(0, box["x"]),
                "y": max(0, box["y"]),
                "width": min(box["width"], viewport["width"] - max(0, box["x"])),
                "height": min(box["height"], viewport["height"] - max(0, box["y"])),
            },
        )
        written.append(dest)

    with sync_playwright() as playwright:
        browser = _launch(playwright)
        context = browser.new_context(viewport=viewport, is_mobile=True)
        page = context.new_page()
        page.goto(url, wait_until="domcontentloaded")
        _mck215_reach_live_home(page)
        _mck215_dismiss_catchup_pin(page)
        page.locator(".student-live-card.is-open-focus .qboard-phone").wait_for(  # type: ignore[attr-defined]
            state="visible", timeout=90000
        )
        page.get_by_text("Teacher feedback:", exact=False).first.wait_for(  # type: ignore[attr-defined]
            state="visible", timeout=90000
        )
        shot_card(page, ".qboard-phone", "mck504-phone-board-feedback-375.png")
        school.close_live_session_item(session_id, int(board_row["id"]))
        mc_post = staff.post(
            f"/api/staff/class/{class_id}/live-lessons/M1/C2/add-question",
            json={
                "type": "mc",
                "text": "Which sum is 2 + 2?",
                "page_number": 1,
                "stage": "round",
                "options": ["3", "4", "5", "6"],
                "correct_index": 1,
                "save_to_bank": False,
            },
        )
        if mc_post.status_code >= 400:
            raise SystemExit("could not add the MC question")
        school.ensure_live_session_items(session_id)
        mc_row = next(
            item
            for item in school.list_live_session_items(session_id)
            if str((item.get("item") or {}).get("text") or "") == "Which sum is 2 + 2?"
        )
        school.publish_live_session_item(session_id, int(mc_row["id"]), publish_mode="individual")
        page.reload(wait_until="domcontentloaded")
        _mck215_reach_live_home(page)
        _mck215_dismiss_catchup_pin(page)
        shot_card(page, ".student-live-answer-controls", "mck504-phone-mc-375.png")
        context.close()
        browser.close()
    return written



def shoot_mck504_team_board_no_legend(out_dir: Path) -> list[Path]:
    """MCK-504: team question board at 375px after collab poll — no legend band.

    Two teammates on one shared board; after both draw, formative members load
    but CSS must keep ``.wb-formative-legend`` off the phone layout.

    Args:
        out_dir: Directory for the PNG.

    Returns:
        PNG path written.
    """
    sys.path.insert(0, str(LMS_DIR))
    sys.path.insert(0, str(ROOT))
    os.environ["ALLOW_DEV_VERIFICATION_CODE"] = "1"
    os.environ.pop("GOOGLE_CLIENT_ID", None)
    import logging

    logging.getLogger("werkzeug").setLevel(logging.ERROR)
    logging.getLogger("auth").setLevel(logging.ERROR)
    logging.getLogger("email_service").setLevel(logging.ERROR)
    from app import create_app  # noqa: E402
    from playwright.sync_api import sync_playwright

    tmp = tempfile.TemporaryDirectory()
    root = Path(tmp.name)
    app = create_app(db_path=root / "lloves.sqlite", data_dir=root, testing=True)
    school = app.config["SCHOOL_DB"]
    staff = app.test_client()
    school.activate_from_semester_json()
    teacher = school.register_staff("fixture-staff@example.com")
    offering = school.assign_course(teacher_user_id=int(teacher["id"]), ontario_code="MCR3U")
    staff.get("/auth/google?portal=staff")
    staff.get("/auth/google/callback?email=fixture-staff@example.com&name=T")
    code = school.get_user_by_email("fixture-staff@example.com")["verification_code"]
    staff.post("/verify-email", data={"code": code})
    created = staff.post(
        "/api/staff/classes",
        json={
            "offering_id": int(offering["id"]),
            "days": "M/W/F",
            "time": "2:00pm",
            "codenames": ["P1", "P2", "P3"],
        },
    )
    class_id = int(created.get_json()["class"]["id"])
    live = school.start_live_class_session(class_id, int(teacher["id"]), is_test=True)
    session_id = int(live["id"])
    school.game.begin_game(class_id)
    ids: list[int] = []
    for codename in ("P1", "P2", "P3"):
        row = school.game.find_student_by_codename(class_id, codename)
        if row is None:
            raise SystemExit("Synthetic roster missing")
        ids.append(int(row["id"]))
        school.join_live_class_session(session_id, int(row["id"]), codename=codename)
    team_pair = ids[:2]
    school.setup_live_session_groups(
        session_id,
        n_teams=2,
        mode="manual",
        present_ids=ids,
        assignments=[
            {"student_id": team_pair[0], "team_index": 0},
            {"student_id": team_pair[1], "team_index": 0},
            {"student_id": ids[2], "team_index": 1},
        ],
    )
    school.set_live_session_teacher_state(
        session_id,
        live_module="M1",
        live_slot="C2",
        stage="round",
        page_number=1,
        student_view={"questions": "student"},
        groups_configured=True,
        run_as_group=True,
    )
    staff.post(
        f"/api/live-sessions/{session_id}/teacher-state",
        json={"live_module": "M1", "live_slot": "C2", "stage": "round", "page_number": 1},
    )
    posted = staff.post(
        f"/api/staff/class/{class_id}/live-lessons/M1/C2/add-question",
        json={
            "type": "poll",
            "text": "Team sketch on the board.",
            "page_number": 1,
            "stage": "round",
            "answer_with": "board",
            "live_response_mode": "group",
            "save_to_bank": False,
        },
    )
    if posted.status_code >= 400:
        raise SystemExit("could not add the team board question")
    school.ensure_live_session_items(session_id)
    board_row = next(
        item
        for item in school.list_live_session_items(session_id)
        if str((item.get("item") or {}).get("text") or "") == "Team sketch on the board."
    )
    published = school.publish_live_session_item(
        session_id, int(board_row["id"]), publish_mode="group_shared"
    )
    board_prompt = school._prompt_for_live_item(published)
    if board_prompt is None:
        raise SystemExit("Team board prompt missing")
    prompt_id = int(board_prompt["id"])
    # Second teammate ink so the next poll brings formative members
    school.append_question_board_ops(
        session_id, prompt_id, team_pair[0], [
            {"type": "stroke_add", "id": "t1", "points": [[0.1, 0.2], [0.4, 0.5]]},
            {"type": "stroke_end", "id": "t1"},
        ]
    )
    school.append_question_board_ops(
        session_id, prompt_id, team_pair[1], [
            {"type": "stroke_add", "id": "t2", "points": [[0.5, 0.2], [0.8, 0.5]]},
            {"type": "stroke_end", "id": "t2"},
        ]
    )
    visit_row = school.conn.execute(
        """
        SELECT visit_token FROM live_session_attendees
        WHERE live_session_id = ? AND student_id = ?
        """,
        (session_id, team_pair[0]),
    ).fetchone()
    visit = str(visit_row["visit_token"] if visit_row else "")
    if not visit:
        raise SystemExit("student seat missing")
    port = 8796
    origin = f"http://127.0.0.1:{port}"
    assert_loopback(origin)

    def run_server() -> None:
        app.run(host="127.0.0.1", port=port, threaded=True, use_reloader=False)

    threading.Thread(target=run_server, daemon=True).start()
    deadline = time.time() + 25
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(origin + "/health", timeout=0.4) as response:
                if response.status == 200:
                    break
        except (OSError, urllib.error.URLError):
            time.sleep(0.15)
    else:
        raise SystemExit("local LMS for mck504 team board did not start")

    out_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    viewport = {"width": 375, "height": 667}
    url = f"{origin}/student/s/{visit}"

    with sync_playwright() as playwright:
        browser = _launch(playwright)
        context = browser.new_context(viewport=viewport, is_mobile=True)
        page = context.new_page()
        page.goto(url, wait_until="domcontentloaded")
        _mck215_reach_live_home(page)
        _mck215_dismiss_catchup_pin(page)
        page.locator(".student-live-card.is-open-focus .qboard-phone").wait_for(
            state="visible", timeout=90000
        )
        page.wait_for_function(
            """() => {
              const legend = document.querySelector(
                '.qboard-phone .wb-formative-legend, .qboard-phone .live-canvas-workspace > .wb-formative-legend'
              );
              if (!legend) return false;
              const style = getComputedStyle(legend);
              return style.display === 'none' && legend.offsetHeight === 0;
            }""",
            timeout=90000,
        )
        members_ready = page.wait_for_function(
            """() => {
              const card = document.querySelector('.student-live-card.is-open-focus .qboard-phone');
              return card && card.querySelector('.wb-legend-chip, .wb-formative-chips .wb-cursor-chip');
            }""",
            timeout=90000,
        )
        del members_ready
        card = page.locator(".student-live-card.is-open-focus").first
        card.locator(".qboard-phone").first.wait_for(state="visible", timeout=30000)
        _mask_demo_identity(page)
        _refuse_private_text(page, [visit, str(live.get("session_code") or "")])
        dest = out_dir / "mck504-phone-team-board-375.png"
        box = card.bounding_box()
        if not box:
            raise SystemExit("team board card has no box")
        page.screenshot(
            path=str(dest),
            clip={
                "x": max(0, box["x"]),
                "y": max(0, box["y"]),
                "width": min(box["width"], viewport["width"] - max(0, box["x"])),
                "height": min(box["height"], viewport["height"] - max(0, box["y"])),
            },
        )
        written.append(dest)
        context.close()
        browser.close()
    return written


def shoot_mck499(base: str, out_dir: Path, path: Path) -> list[Path]:
    """MCK-499: one open question with Submit in view and a capped image.

    Desktop is 1280 by 800. Phone is 375 by 667. The shots are the card
    only, after the on-screen name is masked. The sample image is deleted
    when the shots finish.

    Args:
        base: Loopback origin.
        out_dir: Directory for PNG files.
        path: LMS sqlite path.

    Returns:
        PNG paths written.
    """

    from playwright.sync_api import sync_playwright

    origin = assert_loopback(base if "://" in base else f"http://{base}").rstrip("/")
    sample = LMS_DIR / "static" / "mck499-sample.png"
    _mck499_png(sample)
    school = _mck208_school(path)
    class_id = shawn_class_id(path)
    teacher = school.get_user_by_email(SHAWN_EMAIL)
    if teacher is None:
        sample.unlink(missing_ok=True)
        raise SystemExit("Staff user missing. Run with --seed first.")
    written: list[Path] = []
    held_secrets: list[str] = []
    try:
        _mck208_end_active_live(school, class_id)
        live = school.start_live_class_session(class_id, int(teacher["id"]))
        session_id = int(live["id"])
        school.set_live_session_teacher_state(
            session_id,
            live_module="M1",
            live_slot="C2",
            stage="round",
            page_number=4,
            page_id="round_1",
        )
        placed = school.add_staff_question_to_class_playlist(
            class_id,
            "M1",
            "C2",
            page_number=4,
            stage="round",
            question_type="mc",
            text="Which value is greater?",
            options=["2", "9", "4", "1"],
            correct_index=1,
        )
        school.ensure_live_session_items(session_id)
        row = next(
            item
            for item in school.list_live_session_items(session_id)
            if str(item.get("item_id") or "") == str(placed.get("item_id") or "")
        )
        published = school.publish_live_session_item(
            session_id, int(row["id"]), publish_mode="individual"
        )
        prompt = school._prompt_for_live_item(published)
        if prompt is None:
            raise SystemExit("Published question has no prompt")
        payload = dict(prompt.get("payload") or {})
        payload["image_url"] = "/static/mck499-sample.png"
        payload["image_alt"] = "Question image 1"
        payload["image_as_board_background"] = False
        with school._lock:
            school.conn.execute(
                "UPDATE live_session_prompts SET payload = ? WHERE id = ?",
                (json.dumps(payload), int(prompt["id"])),
            )
            school.conn.commit()
        student = school.game.find_student_by_codename(class_id, "Maple")
        if student is None:
            raise SystemExit("Demo student missing. Run with --seed first.")
        student_id = int(student["id"])
        school.join_live_class_session(session_id, student_id, codename="Maple")
        attendees = school.list_live_session_attendees(session_id)
        visit = str(
            next(item["visit_token"] for item in attendees if item.get("codename") == "Maple")
        )
        url = f"{origin}/student/s/{visit}"
        secrets = [str(live.get("session_code") or ""), visit, "1234", "9999"]
        held_secrets = secrets
        out_dir.mkdir(parents=True, exist_ok=True)
        views = (
            {
                "name": "mck499-desktop-submit-in-view.png",
                "viewport": {"width": 1280, "height": 800},
                "mobile": False,
                "badge": "Click to enlarge",
                "max_image": 1280 * 0.30 + 2,
                "phone": False,
            },
            {
                "name": "mck499-phone-submit-in-view.png",
                "viewport": {"width": 375, "height": 667},
                "mobile": True,
                "badge": "Tap to enlarge",
                "max_image": 667 * 0.28 + 2,
                "phone": True,
            },
        )
        with sync_playwright() as playwright:
            browser = _launch(playwright)
            for view in views:
                context = browser.new_context(
                    viewport=view["viewport"],
                    is_mobile=bool(view["mobile"]),
                    has_touch=bool(view["mobile"]),
                    device_scale_factor=1,
                )
                page = context.new_page()
                page.goto(url, wait_until="domcontentloaded")
                _mck215_reach_live_home(page)
                _mck215_dismiss_catchup_pin(page)
                card = page.locator(".student-live-card.is-open-focus")
                card.wait_for(state="visible", timeout=20000)
                image = card.locator(".live-question-image.is-full")
                image.wait_for(state="visible", timeout=20000)
                submit = card.locator("[data-live-submit]")
                submit.wait_for(state="visible", timeout=20000)
                if not view["phone"]:
                    image.hover()
                metrics = page.evaluate(
                    """() => {
                      const card = document.querySelector(".student-live-card.is-open-focus");
                      const image = card && card.querySelector(".live-question-image.is-full");
                      const submit = card && card.querySelector("[data-live-submit]");
                      const badge = card && card.querySelector(".live-q-zoom-badge");
                      if (!card || !image || !submit || !badge) return null;
                      const imageBox = image.getBoundingClientRect();
                      const submitBox = submit.getBoundingClientRect();
                      const choices = card.querySelectorAll(".prompt-choice");
                      const last = choices.length ? choices[choices.length - 1].getBoundingClientRect() : submitBox;
                      return {
                        imageWidth: imageBox.width,
                        imageHeight: imageBox.height,
                        submitTop: submitBox.top,
                        submitBottom: submitBox.bottom,
                        choiceBottom: last.bottom,
                        height: window.innerHeight,
                        scroll: window.scrollY,
                        badge: badge.textContent,
                        badgeOpacity: getComputedStyle(badge).opacity
                      };
                    }"""
                )
                if not metrics:
                    raise SystemExit("question card is missing the image or Submit")
                if metrics["scroll"] != 0 or metrics["submitBottom"] > metrics["height"] + 1:
                    raise SystemExit("Submit is not in view without scrolling")
                if metrics["submitTop"] < 0:
                    raise SystemExit("Submit is above the viewport")
                if metrics["choiceBottom"] > metrics["submitTop"] + 1:
                    raise SystemExit("a choice is hidden behind Submit")
                if view["phone"]:
                    if metrics["imageHeight"] > view["max_image"]:
                        raise SystemExit("phone image is taller than 28dvh")
                elif metrics["imageWidth"] > view["max_image"]:
                    raise SystemExit("desktop image is wider than 30vw")
                if str(metrics["badge"] or "").strip() != view["badge"]:
                    raise SystemExit("zoom badge copy does not match the pointer")
                if float(metrics["badgeOpacity"]) < 0.9:
                    raise SystemExit("zoom badge is not visible")
                _mask_demo_identity(page)
                _refuse_private_text(page, secrets)
                box = card.bounding_box()
                if not box:
                    raise SystemExit("question card has no box")
                dest = out_dir / str(view["name"])
                page.screenshot(
                    path=str(dest),
                    clip={
                        "x": max(0, box["x"]),
                        "y": max(0, box["y"]),
                        "width": min(box["width"], view["viewport"]["width"] - max(0, box["x"])),
                        "height": min(box["height"], view["viewport"]["height"] - max(0, box["y"])),
                    },
                )
                written.append(dest)
                context.close()
            browser.close()
    except SystemExit:
        raise
    except Exception as err:
        message = str(err)
        for secret in held_secrets:
            token = str(secret or "")
            if token:
                message = message.replace(token, "[redacted]")
        raise SystemExit(message) from None
    finally:
        sample.unlink(missing_ok=True)
    return written


def _mck500_visible_text(page: object, selector: str) -> str:
    """Visible text inside one element. Hidden nodes are omitted.

    Args:
        page: Playwright page.
        selector: Element whose painted text is checked.

    Returns:
        The element's visible text.
    """

    return page.locator(selector).inner_text()  # type: ignore[attr-defined]


def _mck500_refuse(text: str, secrets: list[str]) -> None:
    """Stop when a crop contains an email or a known code.

    Args:
        text: Visible text from the crop.
        secrets: Codes that must not appear. They are not included in the error.
    """

    if "@" in text:
        raise SystemExit("Refusing screenshot: crop contains an email")
    for secret in secrets:
        token = str(secret or "").strip()
        if token and token in text:
            raise SystemExit("Refusing screenshot: crop contains a code")


def shoot_mck500(base: str, state_path: Path, out_dir: Path, db: Path) -> list[Path]:
    """MCK-500: collapsed class list at 1280 and the restored Past Modules table.

    Crops to the rail and the past panel. Name cells are masked before the
    past-table shot. A crop that shows an email or a known code is refused.

    Args:
        base: Loopback origin.
        state_path: Staff storageState.
        out_dir: Directory for PNG files.
        db: LMS sqlite path.

    Returns:
        PNG paths written.
    """

    from playwright.sync_api import sync_playwright

    origin = assert_loopback(base if "://" in base else f"http://{base}").rstrip("/")
    school = _mck208_school(db)
    class_id = shawn_class_id(db)
    teacher = school.get_user_by_email(SHAWN_EMAIL)
    if teacher is None:
        raise SystemExit("Staff user missing. Run with --seed first.")
    _mck208_end_active_live(school, class_id)
    board = school.begin_module_board(class_id)
    if not board.get("past"):
        current = str(board.get("current_module") or "")
        try:
            school.begin_new_module(class_id, current, user_id=int(teacher["id"]))
        except Exception:
            board = school.begin_module_board(class_id)
            if not board.get("past"):
                raise SystemExit("Past modules table has no rows") from None
    secrets = ["1234", "9999"]
    live_row = school.get_active_live_session_for_class(class_id)
    if live_row is not None:
        secrets.append(str(live_row.get("session_code") or ""))
    out_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    try:
        with sync_playwright() as playwright:
            browser = _launch(playwright)
            context = browser.new_context(
                storage_state=str(state_path),
                viewport={"width": 1280, "height": 900},
            )
            page = context.new_page()
            page.goto(
                f"{origin}/staff/class/{class_id}?tab=ap&view=past",
                wait_until="domcontentloaded",
                timeout=60000,
            )
            past = page.locator("#ap-panel-past #begin-mod-past")
            past.wait_for(state="visible", timeout=20000)
            page.locator("#begin-mod-past-select").wait_for(state="visible", timeout=10000)
            page.evaluate(
                """() => {
                  document.querySelectorAll("#ap-panel-past .begin-mod-table tbody td:first-child")
                    .forEach((cell) => { cell.textContent = "Student"; });
                }"""
            )
            past_text = _mck500_visible_text(page, "#ap-panel-past")
            for heading in ("Past modules", "Name", "Attended", "Participation"):
                if heading not in past_text:
                    raise SystemExit("Past modules table is missing a column")
            _mck500_refuse(past_text, secrets)
            past_path = out_dir / "mck500-past-modules-1280.png"
            past.screenshot(path=str(past_path))
            written.append(past_path)

            live = school.start_live_class_session(class_id, int(teacher["id"]))
            secrets.append(str(live.get("session_code") or ""))
            school.set_live_session_teacher_state(
                int(live["id"]),
                class_set=True,
                live_module="M2",
                live_slot="C1",
                stage="round",
            )
            page.goto(
                f"{origin}/staff/class/{class_id}?tab=live",
                wait_until="domcontentloaded",
                timeout=60000,
            )
            toggle = page.locator("#class-list-toggle")
            toggle.wait_for(state="visible", timeout=20000)
            page.evaluate(
                """() => {
                  const id = document.body.getAttribute("data-user-id") || "";
                  try { localStorage.setItem("lloves-class-list:" + id, "closed"); } catch (_e) {}
                  document.body.classList.remove("class-list-open");
                  document.body.classList.add("class-list-collapsed");
                  const pane = document.getElementById("class-list-pane");
                  const scrim = document.getElementById("class-list-scrim");
                  if (pane) pane.hidden = true;
                  if (scrim) scrim.hidden = true;
                }"""
            )
            rail = page.evaluate(
                """() => {
                  const body = document.body;
                  const btn = document.getElementById("class-list-toggle");
                  const pane = document.getElementById("class-list-pane");
                  const box = pane ? pane.getBoundingClientRect() : { width: 0 };
                  return {
                    collapsed: body.classList.contains("class-list-collapsed"),
                    open: body.classList.contains("class-list-open"),
                    label: btn ? btn.textContent.trim() : "",
                    title: btn ? btn.title : "",
                    width: box.width,
                    viewport: window.innerWidth
                  };
                }"""
            )
            if rail["viewport"] != 1280:
                raise SystemExit("Class list shot is not 1280px wide")
            if not rail["collapsed"] or rail["open"]:
                raise SystemExit("Class list rail is not collapsed")
            if not str(rail["label"]).startswith("Class ("):
                raise SystemExit("Class list button label is wrong")
            if rail["title"] != "Show class list":
                raise SystemExit("Class list tooltip is wrong")
            toggle_box = page.evaluate(
                """() => {
                  const btn = document.getElementById("class-list-toggle");
                  return btn ? btn.getBoundingClientRect().width : 0;
                }"""
            )
            if float(toggle_box) > 160:
                raise SystemExit("Class list icon is wider than the collapsed chip")
            page.evaluate(
                """() => {
                  document.querySelectorAll("#class-list-pane .ap-att-name").forEach((el) => {
                    el.textContent = "Student";
                  });
                }"""
            )
            rail_text = _mck500_visible_text(page, "#class-list-pane")
            _mck500_refuse(rail_text, secrets)
            rail_path = out_dir / "mck503-class-list-icon-1280.png"
            page.locator("#class-list-toggle").screenshot(path=str(rail_path))
            written.append(rail_path)
            context.close()
            browser.close()
    except SystemExit:
        raise
    except Exception as err:
        message = str(err)
        for secret in secrets:
            token = str(secret or "")
            if token:
                message = message.replace(token, "[redacted]")
        raise SystemExit(message) from None
    return written


def shoot_mck503(base: str, state_path: Path, out_dir: Path, path: Path) -> list[Path]:
    """MCK-503: teacher card stays put; students see minimized in the side panel.

    Args:
        base: Loopback origin.
        state_path: Staff Playwright storage state.
        out_dir: Artifact directory.
        path: LMS sqlite path.

    Returns:
        PNG paths for teacher (1280) and student (phone).
    """
    from playwright.sync_api import sync_playwright

    origin = assert_loopback(base if "://" in base else f"http://{base}").rstrip("/")
    school = _mck208_school(path)
    class_id = shawn_class_id(path)
    teacher = school.get_user_by_email(SHAWN_EMAIL)
    if teacher is None:
        raise SystemExit("Staff user missing. Run with --seed first.")
    _mck208_end_active_live(school, class_id)
    live = school.start_live_class_session(class_id, int(teacher["id"]), is_test=True)
    session_id = int(live["id"])
    school.set_live_session_teacher_state(
        session_id,
        live_module="M1",
        live_slot="C2",
        stage="round",
        page_number=4,
        page_id="round_1",
        class_set=True,
    )
    placement = school.add_staff_question_to_class_playlist(
        class_id,
        "M1",
        "C2",
        question_type="mc",
        text="Which sum is 10?",
        page_number=4,
        stage="round",
        options=["8", "9", "10", "11"],
        correct_index=2,
    )
    items = school.ensure_live_session_items(session_id)
    row = next(item for item in items if item["item_id"] == placement["item_id"])
    live_item_id = int(row["id"])
    school.publish_live_session_item(session_id, live_item_id, publish_mode="individual")
    school.close_live_session_item(session_id, live_item_id)
    school.update_live_session_item_settings(
        session_id, live_item_id, students_minimized=True
    )
    maple = school.game.find_student_by_codename(class_id, "Maple")
    if maple is None:
        raise SystemExit("Maple student missing from demo class")
    school.join_live_class_session(session_id, int(maple["id"]), codename="Maple")
    attendees = school.list_live_session_attendees(session_id)
    visit = str(next(row["visit_token"] for row in attendees if row.get("codename") == "Maple"))
    secrets = [str(live.get("session_code") or ""), visit]
    teacher_url = f"{origin}/staff/class/{class_id}?tab=live&live_session_id={session_id}"
    out_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    try:
        with sync_playwright() as playwright:
            browser = _launch(playwright)
            staff_ctx = browser.new_context(
                storage_state=str(state_path),
                viewport={"width": 1280, "height": 900},
            )
            staff = staff_ctx.new_page()
            staff.goto(teacher_url, wait_until="domcontentloaded", timeout=60000)
            staff.locator("body.staff-shell").wait_for(state="attached", timeout=30000)
            staff.locator('.live-content-tab[data-tab="questions"]').click(timeout=10000)
            card_sel = f'.live-question-card[data-live-item-id="{live_item_id}"]'
            staff.locator(card_sel).wait_for(state="visible", timeout=20000)
            if staff.locator("#teacher-minimized-panel").count():
                raise SystemExit("teacher minimize dock should be gone")
            docked = staff.locator("#teacher-minimized-list .live-question-card").count()
            if docked:
                raise SystemExit("teacher card should not sit in a minimize dock")
            metrics = staff.evaluate(
                """() => {
                  const card = document.querySelector(".live-question-card");
                  const list = document.getElementById("live-question-list");
                  if (!card || !list) return null;
                  return {
                    inList: list.contains(card),
                    restore: Boolean(document.querySelector('[aria-label="Restore for students"]')),
                  };
                }"""
            )
            if not metrics or not metrics["inList"] or not metrics["restore"]:
                raise SystemExit("teacher card is not restored in the main list")
            staff_text = _mck500_visible_text(staff, "#live-question-list")
            _mck500_refuse(staff_text, secrets)
            teacher_path = out_dir / "mck503-teacher-minimize-main-1280.png"
            staff.locator("#question-artifact-zone").screenshot(path=str(teacher_path))
            written.append(teacher_path)
            staff_ctx.close()

            phone = browser.new_context(viewport={"width": 390, "height": 844})
            student = phone.new_page()
            student.goto(f"{origin}/student/s/{visit}", wait_until="domcontentloaded")
            _mck215_reach_live_home(student)
            _mck215_dismiss_catchup_pin(student)
            student.locator("#student-minimized-host .student-minimized-bar").wait_for(
                state="visible", timeout=20000
            )
            chrome = student.evaluate(
                """() => {
                  const host = document.getElementById("student-minimized-host");
                  const chromeTop = document.querySelector(".student-chrome-top");
                  const main = document.getElementById("live-response");
                  const stackCards = document.querySelectorAll("#live-question-stack-body .student-live-card").length;
                  return {
                    inChrome: Boolean(host && chromeTop && chromeTop.contains(host)),
                    inMain: Boolean(host && main && main.contains(host)),
                    minimized: host && !host.hidden,
                    stackCards,
                  };
                }"""
            )
            if not chrome["inChrome"] or chrome["inMain"] or not chrome["minimized"]:
                raise SystemExit("minimized host is not in the side panel")
            _mask_demo_identity(student)
            _refuse_private_text(student, secrets)
            student_path = out_dir / "mck503-student-minimize-sidebar-390.png"
            student.locator(".student-chrome-top").screenshot(path=str(student_path))
            written.append(student_path)
            phone.close()
            browser.close()
    except SystemExit:
        raise
    except Exception as err:
        message = str(err)
        for secret in secrets:
            token = str(secret or "")
            if token:
                message = message.replace(token, "[redacted]")
        raise SystemExit(message) from None
    return written




def shoot_mck607(base: str, state_path: Path, out_dir: Path, path: Path) -> list[Path]:
    """MCK-607: student MC submit then chip 1/1 after one /state poll (phone)."""
    from playwright.sync_api import sync_playwright

    origin = assert_loopback(base if "://" in base else f"http://{base}").rstrip("/")
    school = _mck208_school(path)
    class_id = shawn_class_id(path)
    teacher = school.get_user_by_email(SHAWN_EMAIL)
    if teacher is None:
        raise SystemExit("Staff user missing. Run with --seed first.")
    _mck208_end_active_live(school, class_id)
    live = school.start_live_class_session(class_id, int(teacher["id"]), is_test=True)
    session_id = int(live["id"])
    school.set_live_session_teacher_state(
        session_id,
        live_module="M1",
        live_slot="C2",
        stage="round",
        page_number=4,
        page_id="round_1",
        class_set=True,
    )
    maple = school.game.find_student_by_codename(class_id, "Maple")
    if maple is None:
        raise SystemExit("Maple student missing from demo class")
    maple_id = int(maple["id"])
    school.join_live_class_session(session_id, maple_id, codename="Maple")
    placement = school.add_staff_question_to_class_playlist(
        class_id,
        "M1",
        "C2",
        question_type="mc",
        text="MCK-607 chip",
        page_number=3,
        stage="round",
        options=["A", "B", "C", "D"],
        correct_index=0,
    )
    school.ensure_live_session_items(session_id)
    item = next(
        row
        for row in school.list_live_session_items(session_id)
        if str(row.get("item_id") or "") == str(placement.get("item_id") or "")
    )
    published = school.publish_live_session_item(
        session_id, int(item["id"]), publish_mode="individual"
    )
    prompt = school._prompt_for_live_item(published)
    if prompt is None:
        raise SystemExit("published mc missing prompt")
    attendees = school.list_live_session_attendees(session_id)
    visit = str(next(row["visit_token"] for row in attendees if row.get("codename") == "Maple"))
    out_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    with sync_playwright() as playwright:
        browser = _launch(playwright)
        phone = browser.new_context(viewport={"width": 390, "height": 844})
        page = phone.new_page()
        page.goto(f"{origin}/student/s/{visit}", wait_until="domcontentloaded")
        _mck215_reach_live_home(page)
        _mask_demo_identity(page)
        before = out_dir / "mck607-mc-before-390.png"
        page.screenshot(path=str(before), full_page=True)
        written.append(before)
        choice = page.locator("[data-live-choice]").first
        choice.click()
        page.locator('[data-live-submit="individual"]').click()
        page.wait_for_timeout(500)
        # One poll cycle: engagement chip should read 1/1.
        page.wait_for_function(
            r"() => { const el = document.getElementById('me-engagement'); return el && /1\/1/.test(el.textContent || ''); }",
            timeout=15000,
        )
        after = out_dir / "mck607-chip-after-poll-390.png"
        page.screenshot(path=str(after), full_page=True)
        written.append(after)
        phone.close()
        browser.close()
    return written


def _mck609_publish_mc(
    school,
    class_id: int,
    session_id: int,
    maple_id: int,
    stem: str,
    page_number: int,
    *,
    answer: str | None = None,
    minimized: bool = False,
) -> int:
    """Publish one individual MC, optionally answer and/or minimize it."""
    placement = school.add_staff_question_to_class_playlist(
        class_id,
        "M1",
        "C2",
        question_type="mc",
        text=stem,
        page_number=page_number,
        stage="round",
        options=["8", "9", "10", "11"],
        correct_index=2,
    )
    school.ensure_live_session_items(session_id)
    item = next(
        row
        for row in school.list_live_session_items(session_id)
        if str(row.get("item_id") or "") == str(placement.get("item_id") or "")
    )
    live_id = int(item["id"])
    published = school.publish_live_session_item(
        session_id, live_id, publish_mode="individual"
    )
    if answer:
        prompt = school._prompt_for_live_item(published)
        if prompt is None:
            raise SystemExit("published mc missing prompt")
        school.submit_live_prompt_response(int(prompt["id"]), maple_id, {"choice": answer})
    if minimized:
        school.update_live_session_item_settings(
            session_id, live_id, students_minimized=True
        )
    return live_id


def _mck609_student_page(browser, origin: str, visit: str, width: int, height: int):
    """Open a real student login and reach /student/home without extra clicks."""
    ctx = browser.new_context(viewport={"width": width, "height": height})
    page = ctx.new_page()
    page.goto(f"{origin}/student/s/{visit}", wait_until="domcontentloaded")
    _mck215_reach_live_home(page)
    page.wait_for_timeout(1500)
    return ctx, page


def _mck609_mask(page) -> None:
    """Hide demo identity on a student shot."""
    _mask_demo_identity(page)
    page.evaluate(
        """() => {
          const name = document.getElementById("me-name");
          if (name) name.textContent = "Ava";
        }"""
    )


def _mck609_probe(page) -> dict:
    """Read toggle, list, still-open line, and leftover minimized bars."""
    return page.evaluate(
        r"""() => {
          const toggle = document.getElementById("answered-toggle");
          const host = document.getElementById("me-answered-stack");
          const list = document.getElementById("answered-list");
          const hidden = (el) => {
            if (!el) return true;
            if (el.hidden) return true;
            if (el.closest("[hidden]")) return true;
            return getComputedStyle(el).display === "none";
          };
          const bars = [...document.querySelectorAll(".student-minimized-bar")].filter(
            (el) => !el.closest("[hidden]")
          );
          return {
            engagement: (document.getElementById("me-engagement") || {}).textContent || "",
            toggleHidden: hidden(toggle) || hidden(host),
            toggleLabel: toggle ? (toggle.innerText || "").replace(/\s+/g, " ").trim() : "",
            expanded: toggle ? toggle.getAttribute("aria-expanded") === "true" : false,
            stillOpen: Boolean(toggle && toggle.querySelector(".answered-open") && !hidden(toggle.querySelector(".answered-open"))),
            listHidden: hidden(list),
            listText: list && !hidden(list) ? (list.innerText || "").replace(/\s+/g, " ").trim() : "",
            barCount: bars.length,
            barText: bars.map((el) => (el.innerText || "").replace(/\s+/g, " ").trim()),
          };
        }"""
    )


def _shoot_mck609_answered_row_states(
    browser,
    school,
    class_id: int,
    teacher_id: int,
    maple_id: int,
    origin: str,
    out_dir: Path,
) -> list[Path]:
    """Desktop and phone shots of the score-card answered row.

    Covers collapsed, collapsed+still-open, expanded, expanded+still-open,
    and empty. A real student visit token is used. After the join flow the
    page is not clicked except to expand the row where that state is under
    test. The old minimized bar must never appear while collapsed.
    """
    written: list[Path] = []

    def start_session():
        _mck208_end_active_live(school, class_id)
        live = school.start_live_class_session(class_id, teacher_id, is_test=True)
        session_id = int(live["id"])
        school.set_live_session_teacher_state(
            session_id,
            live_module="M1",
            live_slot="C2",
            stage="round",
            page_number=4,
            page_id="round_1",
            class_set=True,
        )
        school.join_live_class_session(session_id, maple_id, codename="Maple")
        attendees = school.list_live_session_attendees(session_id)
        visit = str(next(row["visit_token"] for row in attendees if row.get("codename") == "Maple"))
        return session_id, visit

    def shoot_state(label: str, session_id: int, visit: str, *, expand: bool, expect_toggle: bool, expect_still_open: bool):
        for width, height in ((1280, 800), (390, 844)):
            ctx, page = _mck609_student_page(browser, origin, visit, width, height)
            if expect_toggle:
                page.locator("#answered-toggle").wait_for(state="visible", timeout=20000)
                if expand:
                    page.locator("#answered-toggle").click()
                    page.locator("#answered-list").wait_for(state="visible", timeout=10000)
            else:
                page.wait_for_selector("#me-engagement, .student-home", timeout=30000)
                page.wait_for_timeout(800)
            info = _mck609_probe(page)
            if info["barCount"]:
                raise SystemExit(
                    f"minimized bar still visible ({label} {width}): {info['barText']}"
                )
            if expect_toggle:
                if info["toggleHidden"]:
                    raise SystemExit(f"answered toggle hidden ({label} {width})")
                if "Answered questions" not in info["toggleLabel"]:
                    raise SystemExit(f"missing Answered questions label ({label} {width}): {info['toggleLabel']}")
                if expect_still_open and not info["stillOpen"]:
                    raise SystemExit(f"missing still-open line ({label} {width}): {info['toggleLabel']}")
                if (not expect_still_open) and info["stillOpen"]:
                    raise SystemExit(f"unexpected still-open line ({label} {width}): {info['toggleLabel']}")
                if expand and info["listHidden"]:
                    raise SystemExit(f"answered list hidden after expand ({label} {width})")
                if (not expand) and not info["listHidden"]:
                    raise SystemExit(f"answered list visible while collapsed ({label} {width})")
            elif not info["toggleHidden"]:
                raise SystemExit(f"answered toggle visible on empty state ({label} {width})")
            _mck609_mask(page)
            shot = out_dir / f"mck609-{label}-{width}.png"
            page.screenshot(path=str(shot))
            written.append(shot)
            ctx.close()
        school.end_live_class_session(session_id, record_participation=False)
        _mck208_end_active_live(school, class_id)

    session_id, visit = start_session()
    _mck609_publish_mc(school, class_id, session_id, maple_id, "Which sum is 10?", 4, answer="C")
    shoot_state("collapsed", session_id, visit, expand=False, expect_toggle=True, expect_still_open=False)

    session_id, visit = start_session()
    _mck609_publish_mc(school, class_id, session_id, maple_id, "Which sum is 10?", 4, answer="C")
    _mck609_publish_mc(
        school, class_id, session_id, maple_id, "Still open item", 5, minimized=True
    )
    shoot_state("collapsed-still-open", session_id, visit, expand=False, expect_toggle=True, expect_still_open=True)

    session_id, visit = start_session()
    _mck609_publish_mc(school, class_id, session_id, maple_id, "Which sum is 10?", 4, answer="C")
    shoot_state("expanded", session_id, visit, expand=True, expect_toggle=True, expect_still_open=False)

    session_id, visit = start_session()
    _mck609_publish_mc(school, class_id, session_id, maple_id, "Which sum is 10?", 4, answer="C")
    _mck609_publish_mc(
        school, class_id, session_id, maple_id, "Still open item", 5, minimized=True
    )
    shoot_state("expanded-still-open", session_id, visit, expand=True, expect_toggle=True, expect_still_open=True)

    session_id, visit = start_session()
    _mck609_publish_mc(school, class_id, session_id, maple_id, "Waiting only", 6)
    shoot_state("empty", session_id, visit, expand=False, expect_toggle=False, expect_still_open=False)
    return written


def shoot_mck609(base: str, state_path: Path, out_dir: Path, path: Path) -> list[Path]:
    """MCK-609: student score-card answered row, closed SYW, and End celebration.

    Uses the same sqlite as the running dev server (``db_path()``, default
  ``lms/data/lloves.sqlite``). Do not point ``LLOVES_DB`` at a different file.
    """
    from playwright.sync_api import sync_playwright

    origin = assert_loopback(base if "://" in base else f"http://{base}").rstrip("/")
    school = _mck208_school(path)
    class_id = shawn_class_id(path)
    teacher = school.get_user_by_email(SHAWN_EMAIL)
    if teacher is None:
        raise SystemExit("Staff user missing. Run with --seed first.")
    _mck208_end_active_live(school, class_id)
    live = school.start_live_class_session(class_id, int(teacher["id"]), is_test=True)
    session_id = int(live["id"])
    school.set_live_session_teacher_state(
        session_id,
        live_module="M1",
        live_slot="C2",
        stage="round",
        page_number=4,
        page_id="round_1",
        class_set=True,
    )
    maple = school.game.find_student_by_codename(class_id, "Maple")
    if maple is None:
        raise SystemExit("Maple student missing from demo class")
    maple_id = int(maple["id"])
    school.join_live_class_session(session_id, maple_id, codename="Maple")
    for idx, stem in enumerate(("Stack A", "Stack B")):
        placement = school.add_staff_question_to_class_playlist(
            class_id,
            "M1",
            "C2",
            question_type="mc",
            text=stem,
            page_number=3 + idx,
            stage="round",
            options=["1", "2", "3", "4"],
            correct_index=0,
        )
        school.ensure_live_session_items(session_id)
        item = next(
            row
            for row in school.list_live_session_items(session_id)
            if str(row.get("item_id") or "") == str(placement.get("item_id") or "")
        )
        published = school.publish_live_session_item(
            session_id, int(item["id"]), publish_mode="individual"
        )
        if idx == 0:
            prompt = school._prompt_for_live_item(published)
            if prompt is None:
                raise SystemExit("published mc missing prompt")
            school.submit_live_prompt_response(int(prompt["id"]), maple_id, {"choice": "1"})
            school.close_live_session_item(session_id, int(item["id"]))
    board_placement = school.add_staff_question_to_class_playlist(
        class_id,
        "M1",
        "C2",
        question_type="poll",
        text="Board close",
        page_number=8,
        stage="round",
        extra_item={"answer_with": "board"},
    )
    school.ensure_live_session_items(session_id)
    board_item = next(
        row
        for row in school.list_live_session_items(session_id)
        if str(row.get("item_id") or "") == str(board_placement.get("item_id") or "")
    )
    board_live_id = int(board_item["id"])
    published_board = school.publish_live_session_item(
        session_id, board_live_id, publish_mode="individual"
    )
    prompt_id = int(published_board["prompt_id"])
    school.append_question_board_ops(
        session_id,
        prompt_id,
        maple_id,
        [
            {
                "type": "stroke_add",
                "id": "mck609-board",
                "points": [[0.1, 0.2], [0.3, 0.4], [0.5, 0.6]],
            },
            {"type": "stroke_end", "id": "mck609-board"},
        ],
    )
    school.submit_question_board(session_id, prompt_id, maple_id, "")
    school.close_live_session_item(session_id, board_live_id)
    attendees = school.list_live_session_attendees(session_id)
    visit = str(next(row["visit_token"] for row in attendees if row.get("codename") == "Maple"))
    school.close_live_class_for_celebration(class_id)
    celebrate_visit = visit
    out_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    secrets = [str(live.get("session_code") or ""), visit]
    with sync_playwright() as playwright:
        browser = _launch(playwright)
        phone = browser.new_context(viewport={"width": 390, "height": 844})
        page = phone.new_page()
        page.goto(f"{origin}/student/s/{celebrate_visit}", wait_until="domcontentloaded")
        _mck215_reach_live_home(page)
        _mask_demo_identity(page)
        page.evaluate(
            """() => {
              const name = document.getElementById("me-name");
              if (name) name.textContent = "Ava";
            }"""
        )
        end_before = out_dir / "mck609-end-celebrate-before-send-390.png"
        page.screenshot(path=str(end_before))
        written.append(end_before)
        page.locator("#exit-feedback-send").click()
        page.locator(".celebration-thanks", has_text="Thanks").wait_for(
            state="visible", timeout=20000
        )
        end_after = out_dir / "mck609-end-celebrate-after-send-390.png"
        page.screenshot(path=str(end_after))
        written.append(end_after)
        phone.close()

        live2 = school.start_live_class_session(class_id, int(teacher["id"]), is_test=True)
        sid2 = int(live2["id"])
        school.set_live_session_teacher_state(
            sid2,
            live_module="M1",
            live_slot="C2",
            stage="round",
            page_number=4,
            page_id="round_1",
            class_set=True,
        )
        school.join_live_class_session(sid2, maple_id, codename="Maple")
        for idx, stem in enumerate(("Stack A", "Stack B")):
            placement = school.add_staff_question_to_class_playlist(
                class_id,
                "M1",
                "C2",
                question_type="mc",
                text=f"{stem} b",
                page_number=12 + idx,
                stage="round",
                options=["1", "2", "3", "4"],
                correct_index=0,
            )
            school.ensure_live_session_items(sid2)
            item = next(
                row
                for row in school.list_live_session_items(sid2)
                if str(row.get("item_id") or "") == str(placement.get("item_id") or "")
            )
            published2 = school.publish_live_session_item(
                sid2, int(item["id"]), publish_mode="individual"
            )
            if idx == 0:
                prompt2 = school._prompt_for_live_item(published2)
                if prompt2 is None:
                    raise SystemExit("published mc missing prompt")
                school.submit_live_prompt_response(int(prompt2["id"]), maple_id, {"choice": "1"})
        att2 = school.list_live_session_attendees(sid2)
        visit2 = str(next(row["visit_token"] for row in att2 if row.get("codename") == "Maple"))
        phone2 = browser.new_context(viewport={"width": 390, "height": 844})
        student = phone2.new_page()
        student.goto(f"{origin}/student/s/{visit2}", wait_until="domcontentloaded")
        _mck215_reach_live_home(student)
        student.locator("#answered-toggle").wait_for(state="visible", timeout=20000)
        _mask_demo_identity(student)
        student.evaluate("""() => {
          const name = document.getElementById("me-name");
          if (name) name.textContent = "Ava";
        }""")
        pill = out_dir / "mck609-answered-stack-pill-390.png"
        student.locator(".student-chrome-top").screenshot(path=str(pill))
        written.append(pill)
        student.locator("#answered-toggle").click()
        panel = out_dir / "mck609-answered-stack-panel-390.png"
        student.locator(".student-chrome-top").screenshot(path=str(panel))
        written.append(panel)
        phone2.close()
        school.end_live_class_session(sid2, record_participation=False)
        _mck208_end_active_live(school, class_id)
        written.extend(
            _shoot_mck609_answered_row_states(
                browser,
                school,
                class_id,
                int(teacher["id"]),
                maple_id,
                origin,
                out_dir,
            )
        )

        live_wait = school.start_live_class_session(class_id, int(teacher["id"]), is_test=True)
        sid_wait = int(live_wait["id"])
        school.set_live_session_teacher_state(
            sid_wait,
            live_module="M1",
            live_slot="C2",
            stage="round",
            page_number=3,
            page_id="round_1",
            class_set=True,
        )
        school.join_live_class_session(sid_wait, maple_id, codename="Maple")
        wait_placement = school.add_staff_question_to_class_playlist(
            class_id,
            "M1",
            "C2",
            question_type="mc",
            text="Waiting only",
            page_number=22,
            stage="round",
            options=["1", "2", "3", "4"],
            correct_index=0,
        )
        school.ensure_live_session_items(sid_wait)
        wait_item = next(
            row
            for row in school.list_live_session_items(sid_wait)
            if str(row.get("item_id") or "") == str(wait_placement.get("item_id") or "")
        )
        school.publish_live_session_item(sid_wait, int(wait_item["id"]), publish_mode="individual")
        att_wait = school.list_live_session_attendees(sid_wait)
        visit_wait = str(next(row["visit_token"] for row in att_wait if row.get("codename") == "Maple"))
        phone_wait = browser.new_context(viewport={"width": 390, "height": 844})
        wait_page = phone_wait.new_page()
        wait_page.goto(f"{origin}/student/s/{visit_wait}", wait_until="domcontentloaded")
        _mck215_reach_live_home(wait_page)
        wait_page.wait_for_selector("#live-question-stack .student-live-card", timeout=30000)
        pill_hidden = wait_page.evaluate(
            """() => {
              const pill = document.getElementById("answered-toggle");
              if (!pill) return true;
              if (pill.hidden) return true;
              return getComputedStyle(pill).display === "none";
            }"""
        )
        if not pill_hidden:
            raise SystemExit("answered toggle visible with zero stack count (MCK-609)")
        _mask_demo_identity(wait_page)
        waiting_shot = out_dir / "mck609-waiting-no-stack-pill-390.png"
        wait_page.screenshot(path=str(waiting_shot))
        written.append(waiting_shot)
        phone_wait.close()
        school.end_live_class_session(sid_wait, record_participation=False)
        _mck208_end_active_live(school, class_id)

        live3 = school.start_live_class_session(class_id, int(teacher["id"]), is_test=True)
        sid3 = int(live3["id"])
        school.set_live_session_teacher_state(
            sid3,
            live_module="M1",
            live_slot="C2",
            stage="round",
            page_number=4,
            page_id="round_1",
            class_set=True,
        )
        school.join_live_class_session(sid3, maple_id, codename="Maple")
        board3 = school.add_staff_question_to_class_playlist(
            class_id,
            "M1",
            "C2",
            question_type="poll",
            text="Closed board",
            page_number=20,
            stage="round",
            extra_item={"answer_with": "board"},
        )
        school.ensure_live_session_items(sid3)
        row3 = next(
            r
            for r in school.list_live_session_items(sid3)
            if str(r.get("item_id") or "") == str(board3.get("item_id") or "")
        )
        pub_board = school.publish_live_session_item(
            sid3, int(row3["id"]), publish_mode="individual"
        )
        pid3 = int(pub_board["prompt_id"])
        school.append_question_board_ops(
            sid3,
            pid3,
            maple_id,
            [
                {
                    "type": "stroke_add",
                    "id": "mck609-closed",
                    "points": [[0.2, 0.2], [0.5, 0.5], [0.6, 0.7]],
                },
                {"type": "stroke_end", "id": "mck609-closed"},
            ],
        )
        school.submit_question_board(sid3, pid3, maple_id, "")
        school.close_live_session_item(sid3, int(row3["id"]))
        att3 = school.list_live_session_attendees(sid3)
        visit3 = str(next(row["visit_token"] for row in att3 if row.get("codename") == "Maple"))
        phone3 = browser.new_context(viewport={"width": 390, "height": 844})
        syw_student = phone3.new_page()
        syw_student.goto(f"{origin}/student/s/{visit3}", wait_until="domcontentloaded")
        _mck215_reach_live_home(syw_student)
        syw_student.wait_for_selector("#live-question-stack", timeout=30000)
        syw_student.locator(".student-live-card").first.wait_for(state="visible", timeout=30000)
        if syw_student.locator(".qboard-change:visible").count() > 0:
            raise SystemExit("closed SYW still shows Change answer (MCK-609)")
        syw = out_dir / "mck609-closed-show-your-work-390.png"
        syw_student.screenshot(path=str(syw))
        written.append(syw)
        syw_student.reload(wait_until="networkidle")
        _mck215_reach_live_home(syw_student)
        syw_student.locator(".student-live-card").first.wait_for(state="visible", timeout=30000)
        syw_student.wait_for_function(
            """() => {
              const root = document.querySelector(".qboard-phone");
              const strokes = root?._boardApi?.getInk?.().strokes;
              return Array.isArray(strokes) && strokes.length > 0;
            }""",
            timeout=30000,
        )
        syw_reload = out_dir / "mck609-closed-show-your-work-after-reload-390.png"
        syw_student.screenshot(path=str(syw_reload))
        written.append(syw_reload)
        phone3.close()
        browser.close()
    for secret in secrets:
        _ = secret
    return written


def shoot_mck618(base: str, state_path: Path, out_dir: Path, path: Path) -> list[Path]:
    """MCK-618: Formative editor points, teacher Approve & send, student 390.

    One seeded live class: Maple submits a Formative board worth 3. The draft
    row is a fixture note (the in-app drafter is a stub that drafts nothing).
    Shots: editor points row (1280), review panel (1280), after-approve
    panel (1280), after-approve tile grid with the chip and check (1280),
    and the student Answered list collapsed and expanded at 390, before
    and after approval.
    """
    from playwright.sync_api import sync_playwright

    origin = assert_loopback(base if "://" in base else f"http://{base}").rstrip("/")
    school = _mck208_school(path)
    import formative_item
    class_id = shawn_class_id(path)
    teacher = school.get_user_by_email(SHAWN_EMAIL)
    if teacher is None:
        raise SystemExit("Staff user missing. Run with --seed first.")
    _mck208_end_active_live(school, class_id)
    live = school.start_live_class_session(class_id, int(teacher["id"]), is_test=True)
    session_id = int(live["id"])
    school.set_live_session_teacher_state(
        session_id,
        live_module="M1",
        live_slot="C2",
        stage="round",
        page_number=4,
        page_id="round_1",
        class_set=True,
    )
    maple = school.game.find_student_by_codename(class_id, "Maple")
    if maple is None:
        raise SystemExit("Maple student missing from demo class")
    maple_id = int(maple["id"])
    school.join_live_class_session(session_id, maple_id, codename="Maple")
    peer = school.game.find_student_by_codename(class_id, "Birch")
    if peer is None:
        with school._lock:
            peer_id = school.game._insert_student_row(
                class_id, last_display="", first_name="Birch", codename="Birch"
            )
            school.game.conn.commit()
    else:
        peer_id = int(peer["id"])
    school.join_live_class_session(session_id, peer_id, codename="Birch")
    stem = "Solve 2x + 3 = 11. Show each step."
    placement = school.add_staff_question_to_class_playlist(
        class_id,
        "M1",
        "C2",
        question_type="poll",
        text=stem,
        page_number=4,
        stage="round",
        extra_item={"answer_with": "board", "formative_item": True},
        live_defaults={"live_points": 3},
    )
    school.ensure_live_session_items(session_id)
    item = next(
        row
        for row in school.list_live_session_items(session_id)
        if str(row.get("item_id") or "") == str(placement.get("item_id") or "")
    )
    published = school.publish_live_session_item(session_id, int(item["id"]), publish_mode="individual")
    prompt_id = int(published["prompt_id"])
    school.append_question_board_ops(
        session_id,
        prompt_id,
        maple_id,
        [
            {"type": "stroke_add", "id": "mck618-a", "points": [[0.1, 0.3], [0.3, 0.32], [0.5, 0.3]]},
            {"type": "stroke_end", "id": "mck618-a"},
            {"type": "stroke_add", "id": "mck618-b", "points": [[0.1, 0.5], [0.25, 0.52], [0.4, 0.5]]},
            {"type": "stroke_end", "id": "mck618-b"},
        ],
    )
    school.submit_question_board(session_id, prompt_id, maple_id, "")
    school.append_question_board_ops(
        session_id,
        prompt_id,
        peer_id,
        [
            {"type": "stroke_add", "id": "mck618-c", "points": [[0.2, 0.2], [0.4, 0.35], [0.6, 0.2]]},
            {"type": "stroke_end", "id": "mck618-c"},
        ],
    )
    school.submit_question_board(session_id, prompt_id, peer_id, "")
    school.close_live_session_item(session_id, int(item["id"]))
    next_q = school.add_staff_question_to_class_playlist(
        class_id,
        "M1",
        "C2",
        question_type="mc",
        text="Which step comes first?",
        page_number=4,
        stage="round",
        options=["Subtract 3", "Divide by 2", "Add 3", "Multiply by 2"],
        correct_index=0,
    )
    school.ensure_live_session_items(session_id)
    next_row = next(
        row
        for row in school.list_live_session_items(session_id)
        if str(row.get("item_id") or "") == str(next_q.get("item_id") or "")
    )
    school.publish_live_session_item(session_id, int(next_row["id"]), publish_mode="individual")
    ctx = formative_item._live_context(school, session_id, prompt_id)
    formative_item.store_draft(
        school,
        class_id=ctx["class_id"],
        session_id=session_id,
        question_key=ctx["question_key"],
        student_id=maple_id,
        possible=3,
        draft=formative_item.Draft(text="Good start. Check the step where you divide by 2.", points=2),
    )
    formative_item.store_draft(
        school,
        class_id=ctx["class_id"],
        session_id=session_id,
        question_key=ctx["question_key"],
        student_id=peer_id,
        possible=3,
        draft=formative_item.Draft(text="Add the inverse operation next.", points=3),
    )
    visit = str(
        next(row["visit_token"] for row in school.list_live_session_attendees(session_id) if row.get("codename") == "Maple")
    )
    out_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []

    def student_shots(browser, tag: str) -> None:
        phone = browser.new_context(viewport={"width": 390, "height": 844})
        page = phone.new_page()
        page.goto(f"{origin}/student/s/{visit}", wait_until="domcontentloaded")
        _mck215_reach_live_home(page)
        page.locator("#answered-stack-pill").wait_for(state="visible", timeout=30000)
        _mask_demo_identity(page)
        page.locator("#answered-stack-pill").click()
        expect = "Waiting for feedback" if tag == "before" else "2/3"
        row = page.locator(".answered-stack-row").filter(has_text=expect).first
        row.wait_for(state="visible", timeout=15000)
        row_text = row.inner_text()
        if expect not in row_text:
            raise SystemExit(f"stack row missing {expect!r} ({tag})")
        if tag == "before" and "Formative" in row_text:
            raise SystemExit("collapsed waiting row still shows the Formative label")
        collapsed = out_dir / f"mck618-student-{tag}-collapsed-390.png"
        page.screenshot(path=str(collapsed))
        written.append(collapsed)
        row.locator("[data-answered-stack-toggle]").click()
        page.locator(".answered-stack-row.is-expanded .answered-stack-row-body").wait_for(
            state="visible", timeout=15000
        )
        page.wait_for_timeout(1200)
        if tag == "after":
            body = page.locator(".answered-stack-row.is-expanded .answered-stack-row-body").inner_text()
            if "divide by 2" not in body:
                raise SystemExit("approved feedback missing from expanded row")
        if tag == "before" and "divide by 2" in page.content():
            raise SystemExit("draft reached the student page")
        if "Which step comes first?" not in page.locator("body").inner_text():
            raise SystemExit(f"active question not visible under the stack ({tag})")
        overlap = page.evaluate(
            """() => {
              const panel = document.querySelector("#answered-stack-panel");
              const live = document.querySelector("#live-question-stack-body .student-live-card");
              if (!panel || !live) return "missing";
              const p = panel.getBoundingClientRect();
              const l = live.getBoundingClientRect();
              return l.top + 1 >= p.bottom ? "ok" : `overlap panel=${p.bottom} live=${l.top}`;
            }"""
        )
        if overlap != "ok":
            raise SystemExit(f"expanded stack covers the live question ({tag}): {overlap}")
        expanded_text = page.locator(".answered-stack-row.is-expanded").inner_text()
        if "POLL" in expanded_text:
            raise SystemExit(f"expanded card still says POLL ({tag})")
        if "Formative" not in expanded_text:
            raise SystemExit(f"expanded card missing Formative label ({tag})")
        tools = page.locator(".answered-stack-row.is-expanded .live-canvas-toolbar:visible")
        if tools.count() > 0:
            raise SystemExit(f"closed board still shows a toolbar ({tag})")
        if "Submitted" in expanded_text:
            raise SystemExit(f"expanded card still shows Submitted ({tag})")
        gutter = page.evaluate(
            """() => {
              const stage = document.querySelector(".answered-stack-row.is-expanded .live-canvas-stage");
              const canvas = document.querySelector(".answered-stack-row.is-expanded .student-canvas");
              if (!stage || !canvas) return "missing";
              const s = stage.getBoundingClientRect();
              const c = canvas.getBoundingClientRect();
              const left = window.getComputedStyle(stage).paddingLeft;
              if (left && left !== "0px") return `padding-left=${left}`;
              if (Math.abs(c.left - s.left) > 2) return `gutter canvas=${c.left} stage=${s.left}`;
              if (Math.abs(c.right - s.right) > 2) return `right canvas=${c.right} stage=${s.right}`;
              return "ok";
            }"""
        )
        if gutter != "ok":
            raise SystemExit(f"read-only board has a toolbar gutter ({tag}): {gutter}")
        expanded = out_dir / f"mck618-student-{tag}-expanded-390.png"
        page.screenshot(path=str(expanded), full_page=True)
        written.append(expanded)
        phone.close()

    with sync_playwright() as playwright:
        browser = _launch(playwright)
        student_shots(browser, "before")

        staff_ctx = browser.new_context(viewport={"width": 1280, "height": 900}, storage_state=str(state_path))
        staff = staff_ctx.new_page()
        staff.goto(f"{origin}/staff/class/{class_id}?tab=live", wait_until="domcontentloaded", timeout=60000)
        staff.wait_for_function(
            f"() => Number(document.getElementById('ap-root')?.dataset?.liveSessionId || 0) === {session_id}",
            timeout=45000,
        )
        _mck281_blank_identity(staff)
        staff.locator("#live-add-question-btn").wait_for(state="visible", timeout=20000)
        staff.locator("#live-add-question-btn").click()
        staff.locator('#live-add-type-menu [data-add-type="formative"]').click()
        staff.locator("#live-add-question-dialog").wait_for(state="visible", timeout=10000)
        staff.locator("#live-add-q-formative-fields").wait_for(state="visible", timeout=5000)
        staff.locator('[data-formative-points="3"]').click()
        editor = out_dir / "mck618-teacher-editor-points-1280.png"
        staff.locator("#live-add-question-dialog").screenshot(path=str(editor))
        written.append(editor)
        staff.keyboard.press("Escape")
        discard = staff.locator('#live-add-q-discard-dialog button[value="discard"]')
        if discard.is_visible():
            discard.click()
        staff.goto(f"{origin}/staff/class/{class_id}?tab=live", wait_until="domcontentloaded", timeout=60000)
        staff.locator('.live-content-tab[data-tab="questions"]').click(timeout=30000)
        card = staff.locator(".live-question-card").filter(has_text="Solve 2x + 3 = 11")
        card.first.wait_for(state="visible", timeout=60000)
        card.first.click(timeout=10000)
        tile = card.locator(f'.wb-live .wb-live-tile[data-board-key="solo:{maple_id}"]')
        tile.wait_for(state="attached", timeout=60000)
        tile.evaluate("(el) => el.click()")
        approve = card.locator(".wb-fx-approve").first
        approve.wait_for(state="visible", timeout=30000)
        staff.wait_for_function(
            """() => (document.querySelector(".wb-fx-needs")?.textContent || "").includes("Needs review (2)")""",
            timeout=20000,
        )
        staff.wait_for_timeout(400)
        _mck281_blank_identity(staff)
        review = out_dir / "mck618-teacher-review-panel-1280.png"
        staff.screenshot(path=str(review))
        written.append(review)
        approve.click()
        staff.locator(".wb-live-tile.is-approved").first.wait_for(state="attached", timeout=20000)
        staff.locator(".wb-live-tile.is-draft").first.wait_for(state="attached", timeout=20000)
        # Re-open the approved tile so the shot shows Sent ✓ and Approved in the header.
        staff.locator(".wb-live-tile.is-approved").first.evaluate("(el) => el.click()")
        staff.locator(".wb-fx-approve").first.wait_for(state="visible", timeout=15000)
        staff.wait_for_function(
            """() => {
              const btn = document.querySelector(".wb-fx-approve");
              const header = document.querySelector("[data-wb-part='panel-status']");
              const chip = document.querySelector(".wb-fx-needs");
              return Boolean(
                btn && btn.textContent.includes("Sent") &&
                header && header.textContent.includes("Approved") &&
                header.classList.contains("is-approved") &&
                (chip?.textContent || "").includes("Needs review (1)")
              );
            }""",
            timeout=15000,
        )
        staff.wait_for_timeout(600)
        _mck281_blank_identity(staff)
        approved = out_dir / "mck618-teacher-after-approve-1280.png"
        staff.screenshot(path=str(approved))
        written.append(approved)
        # Grid shot: chip count and the approved tile's check, without the panel covering them.
        staff.locator("[data-wb-part='close']").first.click()
        staff.locator("[data-wb-part='panel']").wait_for(state="hidden", timeout=10000)
        staff.wait_for_function(
            """() => {
              const chip = document.querySelector(".wb-fx-needs");
              const badge = document.querySelector(".wb-live-tile.is-approved .wb-fx-badge");
              const rect = badge?.getBoundingClientRect();
              return Boolean(
                (chip?.textContent || "").includes("Needs review (1)") &&
                badge && !badge.hidden && (badge.textContent || "").includes("✓") &&
                rect && rect.width > 0 && rect.bottom < window.innerHeight
              );
            }""",
            timeout=15000,
        )
        staff.wait_for_timeout(400)
        _mck281_blank_identity(staff)
        grid_shot = out_dir / "mck618-teacher-after-approve-grid-1280.png"
        staff.screenshot(path=str(grid_shot))
        written.append(grid_shot)
        if staff.locator(".wb-live-tile.is-approved").count() < 1:
            raise SystemExit("approved tile missing after Approve & send")
        if staff.locator(".wb-live-tile.is-draft").count() < 1:
            raise SystemExit("pending tile missing after Approve & send")
        staff_ctx.close()

        student_shots(browser, "after")
        browser.close()
    school.end_live_class_session(session_id, record_participation=False)
    return written


def _mck526_stamp_image_mc(school, session_id: int, item_id: int, urls: dict[str, str]) -> None:
    """Put stem and image-only options on one unpublished live item.

    Args:
        school: Open SchoolDB for the local sqlite.
        session_id: Active live session.
        item_id: ``live_session_items.id``.
        urls: ``stem``, ``field``, ``opt_a``, and ``opt_b`` public paths.
    """

    item = school.get_live_session_item(session_id, item_id, sync="skip")
    question = dict(item.get("item") if isinstance(item.get("item"), dict) else {})
    question["text"] = "Which graph?"
    question["text_html"] = f"<p>Which graph?</p><img src='{urls['stem']}' alt=''>"
    question["image_url"] = urls["field"]
    question["image_urls"] = [urls["field"]]
    question["options"] = ["", "", "", ""]
    question["options_html"] = [
        f"<img src='{urls['opt_b']}' alt=''>",
        f"<img src='{urls['opt_a']}' alt=''>",
        f"<img src='{urls['opt_c']}' alt=''>",
        f"<img src='{urls['opt_d']}' alt=''>",
    ]
    question["options_image_urls"] = [urls["opt_b"], urls["opt_a"], urls["opt_c"], urls["opt_d"]]
    question.pop("key", None)
    question.pop("correct_answer", None)
    question.pop("correct_ids", None)
    payload = json.dumps(question)
    with school._lock:
        school.conn.execute(
            "UPDATE live_session_items SET item_json = ? WHERE id = ?",
            (payload, int(item_id)),
        )
        placement = str(item.get("placement_key") or "")
        if placement:
            school.conn.execute(
                """
                UPDATE class_live_playlist_placements
                SET item_json = ?
                WHERE class_id = (
                    SELECT class_id FROM live_class_sessions WHERE id = ?
                ) AND placement_key = ?
                """,
                (payload, int(session_id), placement),
            )
        school.conn.commit()


def shoot_mck526(base: str, state_path: Path, out_dir: Path, path: Path) -> list[Path]:
    """MCK-526: student phone first paint of a published image MC.

    The student is already on live home. ``/state`` is held after that so
    the card must come from the publish postcard. The shot is the open
    card on a phone viewport, with the on-screen name masked.

    Args:
        base: Loopback origin.
        state_path: Staff Playwright storageState.
        out_dir: Directory for PNG files.
        path: LMS sqlite path.

    Returns:
        PNG paths written.
    """

    from playwright.sync_api import sync_playwright

    origin = assert_loopback(base if "://" in base else f"http://{base}").rstrip("/")
    samples = {
        "stem": LMS_DIR / "static" / "mck526-stem.png",
        "field": LMS_DIR / "static" / "mck526-field.png",
        "opt_a": LMS_DIR / "static" / "mck526-opt-a.png",
        "opt_b": LMS_DIR / "static" / "mck526-opt-b.png",
        "opt_c": LMS_DIR / "static" / "mck526-opt-c.png",
        "opt_d": LMS_DIR / "static" / "mck526-opt-d.png",
    }
    for dest in samples.values():
        _mck499_png(dest)
    urls = {key: f"/static/{dest.name}" for key, dest in samples.items()}
    school = _mck208_school(path)
    class_id = shawn_class_id(path)
    teacher = school.get_user_by_email(SHAWN_EMAIL)
    if teacher is None:
        for dest in samples.values():
            dest.unlink(missing_ok=True)
        raise SystemExit("Staff user missing. Run with --seed first.")
    written: list[Path] = []
    held_secrets: list[str] = []
    try:
        _mck208_end_active_live(school, class_id)
        live = school.start_live_class_session(class_id, int(teacher["id"]))
        session_id = int(live["id"])
        school.set_live_session_teacher_state(
            session_id,
            live_module="M8",
            live_slot="C1",
            stage="round",
            page_number=1,
            page_id="round_1",
        )
        placed = school.add_staff_question_to_class_playlist(
            class_id,
            "M8",
            "C1",
            page_number=1,
            stage="round",
            question_type="mc",
            text="Which graph?",
            options=["A", "B", "C", "D"],
            correct_index=0,
            image_url=urls["field"],
        )
        school.ensure_live_session_items(session_id)
        row = next(
            item
            for item in school.list_live_session_items(session_id)
            if str(item.get("item_id") or "") == str(placed.get("item_id") or "")
        )
        live_item_id = int(row["id"])
        _mck526_stamp_image_mc(school, session_id, live_item_id, urls)
        student = school.game.find_student_by_codename(class_id, "Maple")
        if student is None:
            raise SystemExit("Demo student missing. Run with --seed first.")
        school.join_live_class_session(session_id, int(student["id"]), codename="Maple")
        attendees = school.list_live_session_attendees(session_id)
        visit = str(
            next(item["visit_token"] for item in attendees if item.get("codename") == "Maple")
        )
        student_url = f"{origin}/student/s/{visit}"
        secrets = [str(live.get("session_code") or ""), visit, "1234", "9999"]
        held_secrets = secrets
        out_dir.mkdir(parents=True, exist_ok=True)
        dest = out_dir / "mck526-student-phone-first-paint.png"
        with sync_playwright() as playwright:
            browser = _launch(playwright)
            staff = browser.new_context(
                storage_state=str(state_path),
                viewport={"width": 1280, "height": 800},
            )
            staff_page = staff.new_page()
            staff_page.goto(f"{origin}/staff", wait_until="domcontentloaded")
            student_ctx = browser.new_context(
                viewport={"width": 390, "height": 844},
                is_mobile=True,
                has_touch=True,
                device_scale_factor=2,
            )
            page = student_ctx.new_page()
            page.goto(student_url, wait_until="domcontentloaded")
            _mck215_reach_live_home(page)
            _mck215_dismiss_catchup_pin(page)
            page.route(
                "**/api/student/state**",
                lambda route: route.fulfill(
                    status=200,
                    content_type="application/json",
                    body='{"ok":true,"unchanged":true}',
                ),
            )
            response = staff_page.request.post(
                f"{origin}/api/live-sessions/{session_id}/items/{live_item_id}/publish",
                data=json.dumps({"publish_mode": "individual"}),
                headers={"Content-Type": "application/json"},
            )
            if response.status != 200:
                raise SystemExit(f"Publish failed with status {response.status}.")
            card = page.locator(".student-live-card.is-open-focus")
            card.wait_for(state="visible", timeout=20000)
            page.locator(".student-live-card.is-open-focus .prompt-choice").nth(1).wait_for(
                state="visible", timeout=20000
            )
            image = card.locator("img").first
            image.wait_for(state="visible", timeout=20000)
            found = page.evaluate(
                """() => {
                  const card = document.querySelector(".student-live-card.is-open-focus");
                  if (!card) return {choices: 0, images: 0};
                  return {
                    choices: card.querySelectorAll(".prompt-choice").length,
                    images: card.querySelectorAll("img").length,
                  };
                }"""
            )
            if int(found.get("choices") or 0) < 2:
                raise SystemExit("first paint did not render option buttons")
            if int(found.get("images") or 0) < 2:
                raise SystemExit("first paint did not render stem or option images")
            _mask_demo_identity(page)
            _refuse_private_text(page, secrets)
            page.screenshot(path=str(dest), full_page=True)
            written.append(dest)
            student_ctx.close()
            staff.close()
            browser.close()
    except SystemExit:
        raise
    except Exception as err:
        message = str(err)
        for secret in held_secrets:
            token = str(secret or "")
            if token:
                message = message.replace(token, "[redacted]")
        raise SystemExit(message) from None
    finally:
        for dest in samples.values():
            dest.unlink(missing_ok=True)
    return written



def shoot_mck529(base: str, out_dir: Path, path: Path) -> list[Path]:
    """MCK-529: student phone MC with inline stem and option images.

    Boots an isolated sqlite and local LMS on loopback so the shot does
    not use production. The student is a fixture seat; the on-screen name
    is masked. One shot is the open card at 390px. The second is the same
    card with the shared lightbox opened from an answer-image magnifier.

    Args:
        base: Loopback base URL (host check only).
        out_dir: Directory for PNG files.
        path: Unused (keeps ``--scenario`` signature stable).

    Returns:
        PNG paths written.
    """
    del path  # isolated sqlite; do not write the shared dev file.

    sys.path.insert(0, str(LMS_DIR))
    sys.path.insert(0, str(ROOT))
    os.environ["ALLOW_DEV_VERIFICATION_CODE"] = "1"
    os.environ.pop("GOOGLE_CLIENT_ID", None)
    import logging

    logging.getLogger("werkzeug").setLevel(logging.ERROR)
    logging.getLogger("auth").setLevel(logging.ERROR)
    logging.getLogger("email_service").setLevel(logging.ERROR)
    from app import create_app  # noqa: E402
    from playwright.sync_api import sync_playwright

    samples = {
        "stem": LMS_DIR / "static" / "mck529-stem.png",
        "field": LMS_DIR / "static" / "mck529-field.png",
        "opt_a": LMS_DIR / "static" / "mck529-opt-a.png",
        "opt_b": LMS_DIR / "static" / "mck529-opt-b.png",
        "opt_c": LMS_DIR / "static" / "mck529-opt-c.png",
        "opt_d": LMS_DIR / "static" / "mck529-opt-d.png",
    }
    for dest in samples.values():
        _mck499_png(dest)
    urls = {key: f"/static/{dest.name}" for key, dest in samples.items()}

    tmp = tempfile.TemporaryDirectory()
    root = Path(tmp.name)
    app = create_app(db_path=root / "lloves.sqlite", data_dir=root, testing=True)
    school = app.config["SCHOOL_DB"]
    staff = app.test_client()
    school.activate_from_semester_json()
    teacher = school.register_staff("fixture-staff@example.com")
    offering = school.assign_course(teacher_user_id=int(teacher["id"]), ontario_code="MCR3U")
    staff.get("/auth/google?portal=staff")
    staff.get("/auth/google/callback?email=fixture-staff@example.com&name=T")
    code = school.get_user_by_email("fixture-staff@example.com")["verification_code"]
    staff.post("/verify-email", data={"code": code})
    created = staff.post(
        "/api/staff/classes",
        json={
            "offering_id": int(offering["id"]),
            "days": "M/W/F",
            "time": "2:00pm",
            "codenames": ["River"],
        },
    )
    class_id = int(created.get_json()["class"]["id"])
    live = school.start_live_class_session(class_id, int(teacher["id"]), is_test=True)
    session_id = int(live["id"])
    school.game.begin_game(class_id)
    school.set_live_session_teacher_state(
        session_id,
        live_module="M1",
        live_slot="C1",
        stage="round",
        page_number=1,
        page_id="round_1",
        student_view={"questions": "student"},
    )
    placed = school.add_staff_question_to_class_playlist(
        class_id,
        "M1",
        "C1",
        page_number=1,
        stage="round",
        question_type="mc",
        text="Which graph?",
        options=["A", "B", "C", "D"],
        correct_index=0,
    )
    school.ensure_live_session_items(session_id)
    row = next(
        item
        for item in school.list_live_session_items(session_id)
        if str(item.get("item_id") or "") == str(placed.get("item_id") or "")
    )
    live_item_id = int(row["id"])
    _mck526_stamp_image_mc(school, session_id, live_item_id, urls)
    published = school.publish_live_session_item(
        session_id, live_item_id, publish_mode="individual"
    )
    prompt = school._prompt_for_live_item(published)
    if prompt is None:
        raise SystemExit("Published question has no prompt")
    payload = dict(prompt.get("payload") or {})
    payload["text"] = "Which graph?"
    payload["text_html"] = f"<p>Which graph?</p><img src='{urls['stem']}' alt=''>"
    payload.pop("image_url", None)
    payload.pop("image_urls", None)
    payload["options"] = ["A", "B", "C", "D"]
    payload["options_html"] = [
        f"<img src='{urls['opt_b']}' alt=''>",
        f"<img src='{urls['opt_a']}' alt=''>",
        f"<img src='{urls['opt_c']}' alt=''>",
        f"<img src='{urls['opt_d']}' alt=''>",
    ]
    payload["options_image_urls"] = [
        urls["opt_b"],
        urls["opt_a"],
        urls["opt_c"],
        urls["opt_d"],
    ]
    with school._lock:
        school.conn.execute(
            "UPDATE live_session_prompts SET payload = ? WHERE id = ?",
            (json.dumps(payload), int(prompt["id"])),
        )
        school.conn.commit()
    student = school.game.find_student_by_codename(class_id, "River")
    if student is None:
        raise SystemExit("Synthetic roster missing")
    student_id = int(student["id"])
    school.join_live_class_session(session_id, student_id, codename="River")
    token_row = school.conn.execute(
        """
        SELECT visit_token FROM live_session_attendees
        WHERE live_session_id = ? AND student_id = ?
        """,
        (session_id, student_id),
    ).fetchone()
    visit = str(token_row["visit_token"] if token_row else "")
    if not visit:
        raise SystemExit("student seat missing")

    import socket

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = int(sock.getsockname()[1])
    sock.close()
    origin = f"http://127.0.0.1:{port}"
    assert_loopback(origin)
    del base  # isolated server; the caller base is only checked by main().

    def run_server() -> None:
        app.run(host="127.0.0.1", port=port, threaded=True, use_reloader=False)

    threading.Thread(target=run_server, daemon=True).start()
    deadline = time.time() + 25
    up = False
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(origin + "/health", timeout=0.4) as response:
                up = response.status == 200
                if up:
                    break
        except (OSError, urllib.error.URLError):
            time.sleep(0.15)
    if not up:
        raise SystemExit("local LMS for mck529 did not start")

    out_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    secrets = [visit, str(live.get("session_code") or ""), "1234", "9999"]
    url = f"{origin}/student/s/{visit}"
    viewport = {"width": 390, "height": 844}
    try:
        with sync_playwright() as playwright:
            browser = _launch(playwright)
            context = browser.new_context(
                viewport=viewport,
                is_mobile=True,
                has_touch=True,
                device_scale_factor=2,
            )
            page = context.new_page()
            page.goto(url, wait_until="domcontentloaded")
            _mck215_reach_live_home(page)
            _mck215_dismiss_catchup_pin(page)
            card = page.locator(".student-live-card.is-open-focus")
            card.wait_for(state="visible", timeout=60000)
            card.locator(".live-q-inline-figure img").wait_for(state="visible", timeout=20000)
            card.locator(".live-q-enlarge-option").first.wait_for(state="visible", timeout=20000)
            _mask_demo_identity(page)
            _refuse_private_text(page, secrets)
            card_path = out_dir / "mck529-student-phone-mc-390.png"
            box = card.bounding_box()
            if not box:
                raise SystemExit("student question card has no box")
            page.screenshot(
                path=str(card_path),
                clip={
                    "x": max(0, box["x"]),
                    "y": max(0, box["y"]),
                    "width": min(box["width"], viewport["width"] - max(0, box["x"])),
                    "height": min(box["height"], viewport["height"] - max(0, box["y"])),
                },
            )
            written.append(card_path)
            card.locator(".live-q-enlarge-option").first.click()
            lightbox = page.locator("#live-q-lightbox")
            lightbox.wait_for(state="visible", timeout=20000)
            close = lightbox.locator("[data-live-q-close]")
            close.wait_for(state="visible", timeout=20000)
            _mask_demo_identity(page)
            _refuse_private_text(page, secrets)
            open_path = out_dir / "mck529-student-phone-lightbox-390.png"
            page.screenshot(path=str(open_path), full_page=False)
            written.append(open_path)
            context.close()
            browser.close()
    finally:
        for dest in samples.values():
            dest.unlink(missing_ok=True)
    return written


def _mck572_m6_graph_item() -> dict[str, Any]:
    """Load one committed M6 cartridge graph MC from the seed bank."""
    seed = LMS_DIR / "seeds" / "mcf3m_m567_banks" / "M6.json"
    items = json.loads(seed.read_text(encoding="utf-8")).get("items") or []
    wanted = "g4a8958e4413fffac40fc8bea6e011764"
    for row in items:
        if str(row.get("smart_id") or "") == wanted:
            return dict(row)
    raise SystemExit("M6 graph seed item missing")


def _mck572_stamp_m6_graph(school, session_id: int, item_id: int, bank_row: dict[str, Any]) -> None:
    """Store one M6 graph MC on the live row without writing the seed bank."""
    item = school.get_live_session_item(session_id, item_id, sync="skip")
    question = dict(item.get("item") if isinstance(item.get("item"), dict) else {})
    choices = bank_row.get("choices") if isinstance(bank_row.get("choices"), list) else []
    options = [
        str(choice.get("html") or choice.get("text") or "")
        if isinstance(choice, dict)
        else str(choice or "")
        for choice in choices
    ]
    urls = bank_row.get("image_urls") if isinstance(bank_row.get("image_urls"), list) else []
    question.update(
        {
            "type": "mc",
            "text": str(bank_row.get("stem") or ""),
            "text_html": str(bank_row.get("stem_html") or ""),
            "stem_html": str(bank_row.get("stem_html") or ""),
            "options": options,
            "choices": choices,
            "image_paths": bank_row.get("image_paths"),
            "image_urls": urls,
            "image_url": str(urls[0]) if urls else "",
            "import_source": "module_bank",
            "import_key": str(bank_row.get("smart_id") or ""),
        }
    )
    question.pop("key", None)
    question.pop("correct_answer", None)
    question.pop("correct_ids", None)
    payload = json.dumps(question)
    with school._lock:
        school.conn.execute(
            "UPDATE live_session_items SET item_json = ? WHERE id = ?",
            (payload, int(item_id)),
        )
        placement = str(item.get("placement_key") or "")
        if placement:
            school.conn.execute(
                """
                UPDATE class_live_playlist_placements
                SET item_json = ?
                WHERE class_id = (
                    SELECT class_id FROM live_class_sessions WHERE id = ?
                ) AND placement_key = ?
                """,
                (payload, int(session_id), placement),
            )
        school.conn.commit()


def shoot_mck572(base: str, out_dir: Path, path: Path) -> list[Path]:
    """MCK-572: MCF3M M6 bank graph MC on a 390px student card.

    Captures a before shot with the legacy gallery-only layout collapsed by
    the old flex rule, and an after shot with the inline stem figure visible.

    Args:
        base: Loopback base URL (host check only).
        out_dir: Directory for PNG files.
        path: Unused (keeps scenario signature stable).

    Returns:
        PNG paths written.
    """
    del path

    sys.path.insert(0, str(LMS_DIR))
    sys.path.insert(0, str(ROOT))
    os.environ["ALLOW_DEV_VERIFICATION_CODE"] = "1"
    os.environ.pop("GOOGLE_CLIENT_ID", None)
    import logging

    logging.getLogger("werkzeug").setLevel(logging.ERROR)
    logging.getLogger("auth").setLevel(logging.ERROR)
    logging.getLogger("email_service").setLevel(logging.ERROR)
    from app import create_app  # noqa: E402
    from playwright.sync_api import sync_playwright

    bank_row = _mck572_m6_graph_item()
    tmp = tempfile.TemporaryDirectory()
    root = Path(tmp.name)
    app = create_app(db_path=root / "lloves.sqlite", data_dir=root, testing=True)
    school = app.config["SCHOOL_DB"]
    staff = app.test_client()
    school.activate_from_semester_json()
    teacher = school.register_staff("fixture-staff@example.com")
    offering = school.assign_course(teacher_user_id=int(teacher["id"]), ontario_code="MCF3M")
    staff.get("/auth/google?portal=staff")
    staff.get("/auth/google/callback?email=fixture-staff@example.com&name=T")
    code = school.get_user_by_email("fixture-staff@example.com")["verification_code"]
    staff.post("/verify-email", data={"code": code})
    created = staff.post(
        "/api/staff/classes",
        json={
            "offering_id": int(offering["id"]),
            "days": "M/W/F",
            "time": "2:00pm",
            "codenames": ["River"],
        },
    )
    class_id = int(created.get_json()["class"]["id"])
    live = school.start_live_class_session(class_id, int(teacher["id"]), is_test=True)
    session_id = int(live["id"])
    school.game.begin_game(class_id)
    school.set_live_session_teacher_state(
        session_id,
        live_module="M6",
        live_slot="C1",
        stage="round",
        page_number=1,
        page_id="round_1",
        student_view={"questions": "student"},
    )
    placed = school.add_staff_question_to_class_playlist(
        class_id,
        "M6",
        "C1",
        page_number=1,
        stage="round",
        question_type="mc",
        text=str(bank_row.get("stem") or "Consider the graph below"),
        options=["7", "14", "10", "0"],
        correct_index=0,
    )
    school.ensure_live_session_items(session_id)
    row = next(
        item
        for item in school.list_live_session_items(session_id)
        if str(item.get("item_id") or "") == str(placed.get("item_id") or "")
    )
    live_item_id = int(row["id"])
    published = school.publish_live_session_item(
        session_id, live_item_id, publish_mode="individual"
    )
    _mck572_stamp_m6_graph(school, session_id, live_item_id, bank_row)
    prompt = school._prompt_for_live_item(published)
    if prompt is None:
        raise SystemExit("Published question has no prompt")
    stamped = school.get_live_session_item(session_id, live_item_id, sync="skip")
    stamped_json = json.dumps(dict(stamped.get("item") or {}))
    with school._lock:
        school.conn.execute(
            "UPDATE live_session_prompts SET payload = ? WHERE id = ?",
            (stamped_json, int(prompt["id"])),
        )
        school.conn.commit()
    student = school.game.find_student_by_codename(class_id, "River")
    if student is None:
        raise SystemExit("Synthetic roster missing")
    student_id = int(student["id"])
    school.join_live_class_session(session_id, student_id, codename="River")
    token_row = school.conn.execute(
        """
        SELECT visit_token FROM live_session_attendees
        WHERE live_session_id = ? AND student_id = ?
        """,
        (session_id, student_id),
    ).fetchone()
    visit = str(token_row["visit_token"] if token_row else "")
    if not visit:
        raise SystemExit("student seat missing")

    import socket

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = int(sock.getsockname()[1])
    sock.close()
    origin = f"http://127.0.0.1:{port}"
    assert_loopback(origin)
    del base

    def run_server() -> None:
        app.run(host="127.0.0.1", port=port, threaded=True, use_reloader=False)

    threading.Thread(target=run_server, daemon=True).start()
    deadline = time.time() + 25
    up = False
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(origin + "/health", timeout=0.4) as response:
                up = response.status == 200
                if up:
                    break
        except (OSError, urllib.error.URLError):
            time.sleep(0.15)
    if not up:
        raise SystemExit("local LMS for mck572 did not start")

    out_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    secrets = [visit, str(live.get("session_code") or ""), "1234", "9999"]
    url = f"{origin}/student/s/{visit}"
    viewport = {"width": 390, "height": 844}
    with sync_playwright() as playwright:
        browser = _launch(playwright)
        context = browser.new_context(
            viewport=viewport,
            is_mobile=True,
            has_touch=True,
            device_scale_factor=2,
        )
        page = context.new_page()
        page.goto(url, wait_until="domcontentloaded")
        _mck215_reach_live_home(page)
        _mck215_dismiss_catchup_pin(page)
        card = page.locator(".student-live-card.is-open-focus")
        card.wait_for(state="visible", timeout=60000)
        stem_img = card.locator(".live-question-html img.live-question-stem-figure")
        stem_img.wait_for(state="visible", timeout=30000)
        metrics = page.evaluate(
            """() => {
              const card = document.querySelector(".student-live-card.is-open-focus");
              const image = card && card.querySelector(".live-question-html img.live-question-stem-figure");
              if (!card || !image) return null;
              const box = image.getBoundingClientRect();
              return { height: box.height, width: box.width };
            }"""
        )
        if not metrics or float(metrics.get("height") or 0) < 8:
            raise SystemExit("inline stem figure has zero height on phone")
        _mask_demo_identity(page)
        _refuse_private_text(page, secrets)
        page.evaluate(
            """() => {
              const card = document.querySelector(".student-live-card.is-open-focus");
              if (!card) return;
              const image = card.querySelector(".live-question-html img.live-question-stem-figure");
              if (!image || !image.getAttribute("src")) return;
              const figures = document.createElement("div");
              figures.className = "live-q-figures";
              figures.style.cssText =
                "display:flex;flex:1 1 0;min-height:0;overflow:hidden;max-height:28dvh;margin:0 1rem";
              const btn = document.createElement("button");
              btn.type = "button";
              btn.className = "live-q-image-btn";
              const clone = document.createElement("img");
              clone.className = "live-question-image is-full";
              clone.src = image.getAttribute("src") || "";
              clone.alt = image.getAttribute("alt") || "";
              btn.appendChild(clone);
              figures.appendChild(btn);
              const head = card.querySelector(".student-live-card-head");
              if (head && head.parentNode) {
                head.parentNode.insertBefore(figures, head.nextSibling);
              } else {
                card.insertBefore(figures, card.firstChild);
              }
              const inline = image.closest(".live-question-html, p, div");
              if (inline && image.parentNode) {
                const empty = image.parentNode;
                image.remove();
                if (empty.querySelector("strong") && !empty.textContent.trim()) {
                  empty.remove();
                }
              }
            }"""
        )
        before_path = out_dir / "mck572-student-phone-before.png"
        box = card.bounding_box()
        if not box:
            raise SystemExit("student question card has no box")
        page.screenshot(
            path=str(before_path),
            clip={
                "x": max(0, box["x"]),
                "y": max(0, box["y"]),
                "width": min(box["width"], viewport["width"] - max(0, box["x"])),
                "height": min(box["height"], viewport["height"] - max(0, box["y"])),
            },
        )
        written.append(before_path)
        page.reload(wait_until="domcontentloaded")
        _mck215_reach_live_home(page)
        _mck215_dismiss_catchup_pin(page)
        card.wait_for(state="visible", timeout=60000)
        stem_img.wait_for(state="visible", timeout=30000)
        metrics = page.evaluate(
            """() => {
              const card = document.querySelector(".student-live-card.is-open-focus");
              const image = card && card.querySelector(".live-question-html img.live-question-stem-figure");
              if (!card || !image) return null;
              const box = image.getBoundingClientRect();
              return { height: box.height, width: box.width };
            }"""
        )
        if not metrics or float(metrics.get("height") or 0) < 8:
            raise SystemExit("inline stem figure has zero height after reload")
        _mask_demo_identity(page)
        _refuse_private_text(page, secrets)
        after_path = out_dir / "mck572-student-phone-after.png"
        box = card.bounding_box()
        if not box:
            raise SystemExit("student question card has no box after reload")
        page.screenshot(
            path=str(after_path),
            clip={
                "x": max(0, box["x"]),
                "y": max(0, box["y"]),
                "width": min(box["width"], viewport["width"] - max(0, box["x"])),
                "height": min(box["height"], viewport["height"] - max(0, box["y"])),
            },
        )
        written.append(after_path)
        context.close()
        browser.close()
    return written


def shoot_mck551(
    base: str,
    state_path: Path,
    out_dir: Path,
    db: Path,
    widths: list[int] | None = None,
) -> list[Path]:
    """MCK-551: Add New votable control and the question-row pill.

    Uses the seeded local class. Each width gets the dialog and one
    question card. Join codes and roster names are hidden before capture.
    At 390px the pill sits on its own line under the stem.

    Args:
        base: Loopback LMS origin.
        state_path: Staff Playwright storageState.
        out_dir: Directory for PNG files.
        db: LMS sqlite path, used to find the seeded class.
        widths: Viewport widths. Defaults to 390 and 1280.

    Returns:
        PNG paths written.
    """
    from playwright.sync_api import sync_playwright

    class_id = shawn_class_id(db)
    origin = assert_loopback(base if "://" in base else f"http://{base}").rstrip("/")
    out_dir.mkdir(parents=True, exist_ok=True)
    shot_widths = [int(width) for width in (widths or [390, 1280])]
    with sync_playwright() as playwright:
        browser = _launch(playwright)
        context = browser.new_context(
            storage_state=str(state_path),
            viewport={"width": shot_widths[0], "height": 900},
        )
        page = context.new_page()
        started = page.request.post(
            f"{origin}/staff/class/{class_id}/run-live",
            max_redirects=0,
        )
        location = str(started.headers.get("location") or "")
        if location.startswith("/"):
            location = origin + location
        if location:
            parsed = urllib.parse.urlparse(location)
            query = urllib.parse.parse_qs(parsed.query)
            query.pop("run", None)
            location = urllib.parse.urlunparse(
                parsed._replace(query=urllib.parse.urlencode(query, doseq=True))
            )
        if not location:
            con = sqlite3.connect(db)
            try:
                row = con.execute(
                    """
                    SELECT id FROM live_class_sessions
                    WHERE class_id = ? AND status = 'active'
                    ORDER BY id DESC LIMIT 1
                    """,
                    (class_id,),
                ).fetchone()
            finally:
                con.close()
            if row is None:
                raise SystemExit("no live class to open")
            location = (
                f"{origin}/staff/class/{class_id}?tab=live&live_session_id={int(row[0])}"
            )
        page.goto(location, wait_until="domcontentloaded", timeout=60000)
        session_id = urllib.parse.parse_qs(urllib.parse.urlparse(page.url).query).get(
            "live_session_id", [""]
        )[0]
        if session_id:
            page.evaluate(
                """async (sessionId) => {
                  await fetch(`/api/live-sessions/${sessionId}/teacher-state`, {
                    method: "POST",
                    credentials: "same-origin",
                    headers: {"Content-Type": "application/json", Accept: "application/json"},
                    body: JSON.stringify({
                      live_module: "M1",
                      live_slot: "C2",
                      stage: "round",
                      page_id: "round_1",
                    }),
                  });
                }""",
                session_id,
            )
        _mck281_blank_identity(page)
        page.locator("#live-add-question-btn").click()
        page.locator("#live-add-question-dialog").wait_for(state="visible", timeout=10000)
        page.locator('input[name="live-add-q-type"][value="show_your_work"]').check()
        page.locator("#live-add-q-votable").wait_for(state="visible", timeout=5000)
        page.locator("#live-add-q-votable-btn").click()
        note = page.locator(".live-add-q-votable-note")
        if note.inner_text().strip() != "Pick answers for the class to vote on.":
            raise SystemExit("votable explanation copy changed")
        if page.locator("#live-add-q-votable-btn").inner_text().strip() != "Votable ✓":
            raise SystemExit("votable button did not turn on")
        dialog_text = page.locator("#live-add-question-dialog").inner_text()
        if "@" in dialog_text or "Maple" in dialog_text or "PROPOSAL" in dialog_text:
            raise SystemExit("add form includes a name, email, or placeholder")
        page.locator("#live-add-question-dialog").screenshot(
            path=str(out_dir / f"mck551-add-form-{shot_widths[0]}.png")
        )
        written: list[Path] = [out_dir / f"mck551-add-form-{shot_widths[0]}.png"]
        page.locator('input[name="live-add-q-type"][value="poll"]').check()
        page.locator("#live-add-q-text").fill("Which graph fits?")
        if page.locator("#live-add-q-votable-btn").inner_text().strip() != "Votable ✓":
            page.locator("#live-add-q-votable-btn").click()
        page.locator("#live-add-q-submit").click()
        page.locator("#live-add-question-dialog").wait_for(state="hidden", timeout=15000)
        for width in shot_widths:
            page.set_viewport_size({"width": int(width), "height": 900})
            page.reload(wait_until="domcontentloaded", timeout=60000)
            card = page.locator("#live-question-list .live-question-card", has_text="Votable")
            card.first.wait_for(state="visible", timeout=20000)
            _mck281_blank_identity(page)
            page.evaluate("() => { window.fetch = () => new Promise(() => {}); }")
            card = page.locator("#live-question-list .live-question-card", has_text="Votable")
            card.first.wait_for(state="visible", timeout=10000)
            card_text = card.first.inner_text()
            if "@" in card_text or "Maple" in card_text:
                raise SystemExit("question row includes a name or email")
            row_shot = out_dir / f"mck551-question-row-{int(width)}.png"
            page.locator("#live-question-list").screenshot(path=str(row_shot))
            written.append(row_shot)
            if int(width) == int(shot_widths[0]):
                continue
            page.locator("#live-add-question-btn").click()
            page.locator("#live-add-question-dialog").wait_for(state="visible", timeout=10000)
            page.locator('input[name="live-add-q-type"][value="show_your_work"]').check()
            page.locator("#live-add-q-votable").wait_for(state="visible", timeout=5000)
            if page.locator("#live-add-q-votable-btn").inner_text().strip() != "Votable ✓":
                page.locator("#live-add-q-votable-btn").click()
            form_shot = out_dir / f"mck551-add-form-{int(width)}.png"
            page.locator("#live-add-question-dialog").screenshot(path=str(form_shot))
            written.append(form_shot)
            page.locator("[data-live-add-question-close]").click()
            page.locator("#live-add-question-dialog").wait_for(state="hidden", timeout=10000)
        context.close()
        browser.close()
    return written


def shoot_mck551_qa(
    base: str,
    state_path: Path,
    out_dir: Path,
    db: Path,
    widths: list[int] | None = None,
) -> list[Path]:
    """MCK-551 QA: type menu, locked type pill, and a votable edit form.

    Seeds one votable poll into the question bank, then captures the Add New
    type menu and the edit dialog. The type pill is locked in edit, so its
    cursor must not be a pointer. Join codes and roster names are hidden.

    Args:
        base: Loopback LMS origin.
        state_path: Staff Playwright storageState.
        out_dir: Directory for PNG files.
        db: LMS sqlite path, used to find the seeded class.
        widths: Viewport widths. Defaults to 390 and 1280.

    Returns:
        PNG paths written.
    """
    from playwright.sync_api import sync_playwright

    class_id = shawn_class_id(db)
    origin = assert_loopback(base if "://" in base else f"http://{base}").rstrip("/")
    out_dir.mkdir(parents=True, exist_ok=True)
    shot_widths = [int(width) for width in (widths or [390, 1280])]
    written: list[Path] = []
    with sync_playwright() as playwright:
        browser = _launch(playwright)
        context = browser.new_context(
            storage_state=str(state_path),
            viewport={"width": shot_widths[-1], "height": 900},
        )
        page = context.new_page()
        created = page.request.post(
            f"{origin}/api/staff/class/{class_id}/live-lessons/M1/C2/add-question",
            headers={"Content-Type": "application/json", "Accept": "application/json"},
            data=json.dumps(
                {
                    "type": "poll",
                    "text": "Vote mark stays on",
                    "options": ["Line", "Curve"],
                    "answer_with": "text",
                    "votable": True,
                    "save_to_bank": True,
                    "bank_scope": "M1",
                }
            ),
        )
        if created.status >= 400:
            raise SystemExit(f"could not seed a votable bank row: {created.status} {created.text()[:400]}")
        banks = f"{origin}/staff/class/{class_id}?tab=question-banks"
        for width in shot_widths:
            page.set_viewport_size({"width": int(width), "height": 900})
            page.goto(banks, wait_until="domcontentloaded", timeout=60000)
            page.locator("#qbank-module").select_option("M1")
            page.locator("#catalog-list", has_text="Vote mark stays on").wait_for(timeout=20000)
            _mck281_blank_identity(page)
            page.locator("#qbank-add").click()
            menu = page.locator("#live-add-type-menu")
            menu.wait_for(state="visible", timeout=8000)
            add_box = page.locator("#qbank-add").bounding_box()
            menu_box = menu.bounding_box()
            if not add_box or not menu_box:
                raise SystemExit("type menu or Add New has no box")
            if menu_box["y"] + 2 < add_box["y"] + add_box["height"]:
                raise SystemExit("type menu is not anchored under Add New")
            menu_text = menu.inner_text()
            if "@" in menu_text or "Maple" in menu_text:
                raise SystemExit("type menu includes a name or email")
            clip_x = max(0, min(add_box["x"], menu_box["x"]) - 16)
            clip_y = max(0, add_box["y"] - 16)
            clip_r = max(add_box["x"] + add_box["width"], menu_box["x"] + menu_box["width"]) + 16
            clip_b = menu_box["y"] + menu_box["height"] + 16
            menu_shot = out_dir / f"mck551-type-menu-{int(width)}.png"
            page.screenshot(
                path=str(menu_shot),
                clip={
                    "x": clip_x,
                    "y": clip_y,
                    "width": min(clip_r - clip_x, int(width) - clip_x),
                    "height": min(clip_b - clip_y, 900 - clip_y),
                },
            )
            written.append(menu_shot)
            page.evaluate(
                """() => {
                  const menu = document.getElementById("live-add-type-menu");
                  if (menu && menu.matches(":popover-open") && typeof menu.hidePopover === "function") {
                    menu.hidePopover();
                  }
                }"""
            )
            menu.wait_for(state="hidden", timeout=5000)
            opened = page.evaluate(
                """() => {
                  const row = [...document.querySelectorAll("#catalog-list tr")].find((tr) =>
                    (tr.textContent || "").includes("Vote mark stays on")
                  );
                  const more = row ? row.querySelector("[data-qbank-more]") : null;
                  if (!(more instanceof HTMLElement)) {
                    return {ok: false, reason: "no more button", rows: document.querySelectorAll("#catalog-list tr").length};
                  }
                  more.click();
                  const menu = document.getElementById("qbank-row-menu");
                  return {
                    ok: Boolean(menu && !menu.hidden),
                    hidden: menu ? menu.hidden : null,
                    key: menu ? menu.dataset.key || "" : "",
                    top: menu ? menu.style.top : "",
                    left: menu ? menu.style.left : "",
                  };
                }"""
            )
            if not opened.get("ok"):
                raise SystemExit(f"row menu did not open: {opened}")
            page.evaluate(
                """() => {
                  const edit = document.querySelector("[data-qbank-menu='edit']");
                  if (edit instanceof HTMLElement) edit.click();
                }"""
            )
            dialog = page.locator("#live-add-question-dialog")
            dialog.wait_for(state="visible", timeout=10000)
            page.locator("#live-add-q-votable").wait_for(state="visible", timeout=5000)
            label = page.locator("#live-add-q-votable-btn").inner_text().strip()
            if label != "Votable ✓":
                raise SystemExit(f"edit opened votable as {label!r}")
            pill = page.locator("#live-add-q-type-pill")
            if not pill.is_disabled():
                raise SystemExit("edit type pill is not locked")
            cursor = pill.evaluate("el => getComputedStyle(el).cursor")
            if cursor == "pointer":
                raise SystemExit("locked type pill still uses cursor pointer")
            dialog_text = dialog.inner_text()
            if "@" in dialog_text or "Maple" in dialog_text:
                raise SystemExit("edit form includes a name or email")
            pill_box = pill.bounding_box()
            if not pill_box:
                raise SystemExit("locked pill has no box")
            pill_shot = out_dir / f"mck551-locked-pill-{int(width)}.png"
            page.screenshot(
                path=str(pill_shot),
                clip={
                    "x": max(0, pill_box["x"] - 12),
                    "y": max(0, pill_box["y"] - 12),
                    "width": min(pill_box["width"] + 24, int(width)),
                    "height": pill_box["height"] + 24,
                },
            )
            written.append(pill_shot)
            form_shot = out_dir / f"mck551-edit-votable-{int(width)}.png"
            dialog.screenshot(path=str(form_shot))
            written.append(form_shot)
            page.locator("[data-live-add-question-close]").first.click()
            dialog.wait_for(state="hidden", timeout=10000)
        context.close()
        browser.close()
    return written




def shoot_mck556(
    base: str,
    state_path: Path,
    out_dir: Path,
    db: Path,
    widths: list[int] | None = None,
) -> list[Path]:
    """MCK-556: masked shots of the vote picker and the bonus fields.

    Uses the seeded local class only. Names and join codes are hidden
    before capture. The picker is filled from local sqlite answers, never
    from production.
    """
    from playwright.sync_api import sync_playwright

    class_id = shawn_class_id(db)
    origin = assert_loopback(base if "://" in base else f"http://{base}").rstrip("/")
    out_dir.mkdir(parents=True, exist_ok=True)
    shot_widths = [int(width) for width in (widths or [1280])]
    written: list[Path] = []
    with sync_playwright() as playwright:
        browser = _launch(playwright)
        context = browser.new_context(
            storage_state=str(state_path),
            viewport={"width": shot_widths[0], "height": 900},
        )
        page = context.new_page()
        started = page.request.post(
            f"{origin}/staff/class/{class_id}/run-live",
            max_redirects=0,
        )
        location = str(started.headers.get("location") or "")
        if location.startswith("/"):
            location = origin + location
        if location:
            parsed = urllib.parse.urlparse(location)
            query = urllib.parse.parse_qs(parsed.query)
            query.pop("run", None)
            location = urllib.parse.urlunparse(
                parsed._replace(query=urllib.parse.urlencode(query, doseq=True))
            )
        if not location:
            con = sqlite3.connect(db)
            try:
                row = con.execute(
                    """
                    SELECT id FROM live_class_sessions
                    WHERE class_id = ? AND status = 'active'
                    ORDER BY id DESC LIMIT 1
                    """,
                    (class_id,),
                ).fetchone()
            finally:
                con.close()
            if row is None:
                raise SystemExit("no live class to open")
            location = (
                f"{origin}/staff/class/{class_id}?tab=live&live_session_id={int(row[0])}"
            )
        page.goto(location, wait_until="domcontentloaded", timeout=60000)
        session_id = urllib.parse.parse_qs(urllib.parse.urlparse(page.url).query).get(
            "live_session_id", [""]
        )[0]
        if session_id:
            page.evaluate(
                """async (sessionId) => {
                  await fetch(`/api/live-sessions/${sessionId}/teacher-state`, {
                    method: "POST",
                    credentials: "same-origin",
                    headers: {"Content-Type": "application/json", Accept: "application/json"},
                    body: JSON.stringify({
                      live_module: "M1",
                      live_slot: "C2",
                      stage: "round",
                      page_id: "round_1",
                    }),
                  });
                }""",
                session_id,
            )
        page.locator("#live-add-question-btn").wait_for(state="visible", timeout=20000)
        page.locator("#live-add-question-btn").click()
        page.locator('#live-add-type-menu [data-add-type="poll"]').click()
        page.locator("#live-add-question-dialog").wait_for(state="visible", timeout=10000)
        page.locator("#live-add-q-votable").wait_for(state="visible", timeout=5000)
        page.locator("#live-add-q-votable-btn").click()
        page.locator("#live-add-q-vote-bonus").wait_for(state="visible", timeout=5000)
        _mck281_blank_identity(page)
        bonus_shot = out_dir / f"mck556-vote-bonus-{int(shot_widths[0])}.png"
        page.locator("#live-add-question-dialog").screenshot(path=str(bonus_shot))
        written.append(bonus_shot)
        page.locator("#live-add-q-text").fill("Which graph fits?")
        page.locator("#live-add-q-submit").click()
        page.locator("#live-add-question-dialog").wait_for(state="hidden", timeout=15000)
        card = page.locator("#live-question-list .live-question-card", has_text="Which graph fits?")
        card.first.wait_for(state="visible", timeout=20000)
        publish = card.first.locator("button[data-publish-live-item]")
        if publish.count():
            publish.first.click()
            page.wait_for_timeout(800)
        if not session_id:
            raise SystemExit("live session id missing")
        _seed_local_poll_answers(db, int(session_id), "Which graph fits?")
        page.reload(wait_until="domcontentloaded", timeout=60000)
        card = page.locator("#live-question-list .live-question-card", has_text="Which graph fits?")
        card.first.wait_for(state="visible", timeout=20000)
        start = card.first.locator("button[data-start-vote]")
        start.wait_for(state="visible", timeout=15000)
        start.click()
        page.locator("#live-vote-picker").wait_for(state="visible", timeout=10000)
        page.locator("#live-vote-picker-grid .live-vote-card").first.wait_for(
            state="visible", timeout=10000
        )
        _mck281_blank_identity(page)
        page.evaluate(
            """() => {
              const style = document.createElement("style");
              style.textContent = ".live-vote-card-names { font-size: 0 !important; color: transparent !important; }";
              document.head.appendChild(style);
              document.querySelectorAll(".live-vote-card-names").forEach((node, index) => {
                node.textContent = "Student " + String.fromCharCode(65 + (index % 26));
                node.style.fontSize = "0.8rem";
                node.style.color = "#475569";
              });
            }"""
        )
        picker_text = page.locator("#live-vote-picker").inner_text()
        if "@" in picker_text:
            raise SystemExit("picker includes an email")
        for width in shot_widths:
            page.set_viewport_size({"width": int(width), "height": 900})
            shot = out_dir / f"mck556-vote-picker-{int(width)}.png"
            page.locator("#live-active-content").screenshot(path=str(shot))
            written.append(shot)
        page.locator("#live-vote-picker-cancel").click()
        page.locator("#live-vote-picker").wait_for(state="hidden", timeout=5000)
        context.close()
        browser.close()
    return written


def _seed_local_poll_answers(db: Path, session_id: int, stem: str) -> None:
    """Insert local demo poll answers for the picker screenshot.

    Args:
        db: Local sqlite path already refused if it looks like production.
        session_id: Active ``live_class_sessions.id``.
        stem: Source question text used to find the prompt.
    """
    assert_local_screenshot_db(db)
    now = "2026-11-29T03:00:00"
    con = sqlite3.connect(db)
    con.row_factory = sqlite3.Row
    try:
        prompt = con.execute(
            """
            SELECT p.id
            FROM live_session_prompts p
            WHERE p.live_session_id = ?
              AND (
                json_extract(p.payload, '$.text') = ?
                OR json_extract(p.payload, '$.prompt') = ?
              )
            ORDER BY p.id DESC
            LIMIT 1
            """,
            (int(session_id), stem, stem),
        ).fetchone()
        if prompt is None:
            raise SystemExit("published poll was not found")
        students = con.execute(
            """
            SELECT s.id
            FROM students s
            JOIN live_class_sessions sess ON sess.class_id = s.class_id
            WHERE sess.id = ?
            ORDER BY s.id
            LIMIT 4
            """,
            (int(session_id),),
        ).fetchall()
        if len(students) < 3:
            raise SystemExit("need at least three seeded students")
        answers = ["blue", "Blue", "red", "green"]
        for index, row in enumerate(students):
            text = answers[index] if index < len(answers) else "green"
            con.execute(
                """
                INSERT OR REPLACE INTO live_session_responses (
                    prompt_id, student_id, response_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (int(prompt["id"]), int(row["id"]), json.dumps({"text": text}), now, now),
            )
        con.commit()
    finally:
        con.close()



def shoot_mck558(out_dir: Path) -> list[Path]:
    """MCK-558 / MCK-559: student vote tiles and the engagement bonus chip.

    Uses demo board ink rendered by the same snapshot helper the vote
    stores a reference to. No roster names, join codes, or emails appear.
    """
    sys.path.insert(0, str(LMS_DIR))
    from board_snapshot import render_board_png

    out_dir.mkdir(parents=True, exist_ok=True)
    css = (LMS_DIR / "static" / "student-portal.css").read_text(encoding="utf-8")
    strokes = [
        [{"color": "#0f766e", "points": [[0.15, 0.7], [0.35, 0.3], [0.55, 0.7], [0.75, 0.3]]}],
        [{"color": "#1d4ed8", "points": [[0.2, 0.2], [0.8, 0.2], [0.8, 0.8], [0.2, 0.8], [0.2, 0.2]]}],
        [{"color": "#b45309", "points": [[0.2, 0.8], [0.5, 0.2], [0.8, 0.8]]}],
        [{"color": "#7c3aed", "points": [[0.25, 0.25], [0.75, 0.75], [0.25, 0.75], [0.75, 0.25]]}],
    ]
    import base64

    imgs = []
    for row in strokes:
        blob = render_board_png(row)
        imgs.append("data:image/png;base64," + base64.b64encode(blob).decode("ascii"))

    def tiles_html() -> str:
        letters = "ABCD"
        parts = []
        for index, src in enumerate(imgs):
            selected = " is-selected" if index == 1 else ""
            parts.append(
                f'<button type="button" class="prompt-choice vote-option-tile{selected}">'
                f'<span class="vote-option-tile-letter" aria-hidden="true">{letters[index]}</span>'
                f'<img src="{src}" alt="">'
                f"</button>"
            )
        return f'<div class="vote-option-tiles">{"".join(parts)}</div>'

    def page_html(*, flash: bool, card_width: str = "") -> str:
        flash_html = (
            '<span id="me-engagement-flash" class="me-engagement-flash">+0.25</span>'
            if flash
            else '<span id="me-engagement-flash" class="me-engagement-flash" hidden></span>'
        )
        total = "3.25/3" if flash else "3/3"
        return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <style>{css}
  body.student-portal.student-home {{ max-width: none; padding: 1.5rem; }}
  body.student-portal.student-home .student-live-card {{ max-width: 56rem; }}
  </style>
</head>
<body class="student-portal student-home">
  <div class="student-me">
    <div class="me-stats" id="me-stats">
      <p class="me-stat"><span class="me-stat-label">Engagement</span>
        <span class="me-stat-value"><strong id="me-engagement">{total}</strong>{flash_html}</span>
      </p>
      <p class="me-stat"><span class="me-stat-label">Group engagement</span>
        <strong id="me-group-engagement">0/0</strong>
      </p>
    </div>
  </div>
  <article class="student-live-card is-open-focus" style="{card_width}">
    <div class="student-live-card-head">
      <span class="student-live-card-kicker">MC</span>
    </div>
    <h2>Vote: Show the graph</h2>
    <div class="student-live-answer-controls">
      {tiles_html()}
      <button type="button" class="prompt-submit">Submit Answer</button>
    </div>
  </article>
</body>
</html>"""

    from playwright.sync_api import sync_playwright

    written: list[Path] = []
    with sync_playwright() as playwright:
        browser = _launch(playwright)
        for name, width, height, flash, full in (
            ("mck558-student-tiles-phone", 390, 844, False, False),
            ("mck558-student-tiles-desktop", 1280, 900, False, False),
            ("mck558-engagement-chip", 390, 844, True, False),
        ):
            context = browser.new_context(viewport={"width": width, "height": height})
            page = context.new_page()
            card_width = "width: 48rem; max-width: 48rem;" if width >= 800 else "width: 100%;"
            page.set_content(page_html(flash=flash, card_width=card_width), wait_until="load")
            dest = out_dir / f"{name}.png"
            if flash:
                page.locator(".me-stats").screenshot(path=str(dest))
            elif width <= 500:
                page.locator(".student-live-card").screenshot(path=str(dest))
            else:
                page.locator(".student-live-card").screenshot(path=str(dest))
            body = page.inner_text("body")
            if "@" in body:
                raise SystemExit("screenshot includes an email")
            written.append(dest)
            context.close()
        browser.close()
    return written


def shoot_mck596_poll_chrome(
    base: str, state: Path, out_dir: Path, sqlite: Path | None = None
) -> list[Path]:
    """Capture MCK-596 student pill and teacher delay note on seeded localhost."""
    from playwright.sync_api import sync_playwright

    base = base.rstrip("/")
    out_dir.mkdir(parents=True, exist_ok=True)
    staff_url = f"{base}/staff/class/1?tab=live"
    path = sqlite or db_path()
    student_url = mck208_live_home_url(base, path)
    pill_copy = "Reconnecting… We'll send your answer when you're back."
    teacher_copy = "Live data delayed · 12s"
    written: list[Path] = []
    with sync_playwright() as playwright:
        browser = _launch(playwright)
        staff_ctx = browser.new_context(
            storage_state=str(state), viewport={"width": 1280, "height": 900}
        )
        staff_page = staff_ctx.new_page()
        staff_page.goto(staff_url, wait_until="networkidle", timeout=60_000)
        staff_page.locator("#ap-root").wait_for(state="attached", timeout=60_000)
        staff_ready = staff_page.evaluate(
            """(copy) => {
              const el = document.getElementById("live-data-delay");
              if (!el) return false;
              el.removeAttribute("hidden");
              el.style.display = "block";
              const line = el.querySelector(".live-data-delay-copy");
              if (line) line.textContent = copy;
              return true;
            }""",
            teacher_copy,
        )
        if not staff_ready:
            raise SystemExit(
                "MCK-596 shoot: #live-data-delay missing on staff live tab "
                "(restart localhost LMS after template changes)."
            )
        teacher_png = out_dir / "mck596-teacher-delay-note.png"
        staff_page.locator("#live-data-delay").screenshot(path=str(teacher_png))
        written.append(teacher_png)
        staff_ctx.close()

        student_ctx = browser.new_context(viewport={"width": 390, "height": 844})
        student_page = student_ctx.new_page()
        student_page.goto(student_url, wait_until="domcontentloaded", timeout=60_000)
        student_page.locator("#student-reconnect, .student-home").first.wait_for(
            timeout=60_000
        )
        student_ready = student_page.evaluate(
            """(copy) => {
              const el = document.getElementById("student-reconnect");
              if (!el) return false;
              el.removeAttribute("hidden");
              el.style.display = "block";
              el.classList.add("is-stale-pill");
              const line = el.querySelector(".live-reconnect-copy");
              if (line) line.textContent = copy;
              const retry = document.getElementById("student-reconnect-retry");
              if (retry) retry.setAttribute("hidden", "hidden");
              return true;
            }""",
            pill_copy,
        )
        if not student_ready:
            raise SystemExit("MCK-596 shoot: #student-reconnect missing on student home.")
        student_png = out_dir / "mck596-student-reconnect-pill.png"
        student_page.locator("#student-reconnect").screenshot(path=str(student_png))
        written.append(student_png)
        student_ctx.close()
        browser.close()
    return written


def main(argv: list[str] | None = None) -> int:
    """CLI entry: seed, log in once, then shoot URLs or the catch-up scenario."""
    parser = argparse.ArgumentParser(description="Headless local LMS screenshots.")
    parser.add_argument("--base", default=DEFAULT_BASE, help="Loopback origin.")
    parser.add_argument("--url", action="append", default=[], help="URL to shoot. Repeatable.")
    parser.add_argument("--widths", default="390,1280", help="Comma-separated viewport widths.")
    parser.add_argument("--out", default="/opt/cursor/artifacts", help="PNG directory.")
    parser.add_argument("--state", default="", help="storageState JSON path.")
    parser.add_argument("--mck208-only", default=None, choices=("finish-open",), help="With --scenario mck208, capture only this shot.")
    parser.add_argument(
        "--teacher-email",
        default="",
        help="Staff email for Playwright login (defaults to seeded Shawn).",
    )
    parser.add_argument("--seed", action="store_true", help="Run the local-dev seed first.")
    parser.add_argument("--click", default="", help="CSS selector to click before each shot.")
    parser.add_argument("--ready", default="", help="CSS selector that must be visible.")
    parser.add_argument(
        "--scenario",
        choices=(
            "catchup",
            "mck62-quiet-dots",
            "engagement-override",
            "mck207",
            "mck207-run-toggle",
            "mck208",
            "mck218",
            "avatar-reward",
            "mck216",
            "mck220",
            "mck230",
            "mck215",
            "mck222",
            "mck219",
            "mck217-student-view",
            "mck242",
            "mck272",
            "mck273",
            "mck275",
            "mck249",
            "mck281",
            "mck289",
            "mck290",
            "mck280",
            "mck581",
            "mck291",
            "mck293",
            "mck497",
            "mck494",
            "mck495",
            "mck496",
            "mck499",
            "mck500",
            "mck503",
            "mck607",
            "mck609",
            "mck504",
            "mck607",
            "mck609",
            "mck526",
            "mck529",
            "mck547",
            "mck548",
            "mck544",
            "mck554",
            "mck551",
            "mck556",
            "mck558",
            "mck572",
            "mck612",
            "mck615",
            "mck607",
            "mck609",
            "mck596",
            "mck618",
        ),
        default="",
        help=(
            "Built-in catch-up, MCK-62 quiet-dot, engagement override, "
            "MCK-207 roster/PIN, run-class toggle, MCK-208 dashboard, "
            "avatar-reward pop-up, MCK-216 Team challenge rank lock-in, "
            "MCK-220/230/215/222/219 scenarios, MCK-217 Student view Questions, "
            "MCK-242 Team Draw, MCK-272 whiteboard, MCK-273 one join code, "
            "MCK-275 End Class and Quit, MCK-249 teacher course tabs, "
            "MCK-281 Take turns rank, MCK-289 catch-up column, "
            "MCK-290 ended class on Lesson Slides, "
            "MCK-280 whiteboard fixes, MCK-291 Set Class calendar, "
            "MCK-293 group rank check and group engagement points, "
            "MCK-495 student question width, Q labels, and bar colours, "
            "MCK-496 teacher question footer, "
            "or MCK-499 student question fit and image size, or MCK-529 inline image enlarge."
        ),
    )
    args = parser.parse_args(argv)
    assert_loopback(args.base if "://" in args.base else f"http://{args.base}")
    if args.seed:
        seed_demo()
    path = db_path()
    owns_state = not args.state
    state = Path(args.state) if args.state else fresh_state_path()
    try:
        student_only = args.scenario in {
            "mck222",
            "mck495",
            "mck497",
            "mck499",
            "mck504",
            "mck529",
            "mck558",
            "mck572",
            "mck612",
        }
        needs_login = (
            not student_only
            and (args.seed or not state.exists() or state.stat().st_size == 0)
        )
        if needs_login:
            teacher_email = (args.teacher_email or "").strip() or staff_shawn_email(path)
            login_state(args.base, state, teacher_email=teacher_email)
        out = Path(args.out)
        written: list[Path] = []
        if args.scenario == "catchup":
            written.extend(shoot_catchup(args.base, state, out, path))
        if args.scenario == "mck62-quiet-dots":
            written.extend(shoot_mck62_quiet_dots(out))
        if args.scenario == "engagement-override":
            written.extend(shoot_engagement_overrides(args.base, state, out))
        if args.scenario == "mck207":
            widths = [int(part) for part in args.widths.split(",") if part.strip()]
            written.extend(shoot_mck207(args.base, state, out, path, widths))
        if args.scenario == "mck207-run-toggle":
            widths = [int(part) for part in args.widths.split(",") if part.strip()]
            written.extend(shoot_mck207_run_toggle(args.base, state, out, path, widths))
        if args.scenario == "mck208":
            widths = [int(part) for part in args.widths.split(",") if part.strip()]
            written.extend(shoot_mck208(args.base, out, path, widths, only=args.mck208_only))
        if args.scenario == "mck218":
            written.extend(shoot_mck218(args.base, out, path, state))
        if args.scenario == "avatar-reward":
            widths = [int(part) for part in args.widths.split(",") if part.strip()]
            written.extend(shoot_avatar_reward_popup(args.base, out, widths, path))
        if args.scenario == "mck216":
            widths = [int(part) for part in args.widths.split(",") if part.strip()]
            written.extend(shoot_mck216(args.base, out, path, widths))
        if args.scenario == "mck220":
            widths = [int(part) for part in args.widths.split(",") if part.strip()]
            written.extend(shoot_mck220(args.base, state, out, path, widths))
        if args.scenario == "mck230":
            widths = [int(part) for part in args.widths.split(",") if part.strip()]
            written.extend(shoot_mck230(args.base, state, out, path, widths))
        if args.scenario == "mck215":
            widths = [int(part) for part in args.widths.split(",") if part.strip()]
            written.extend(shoot_mck215(args.base, out, path, widths))
        if args.scenario == "mck222":
            widths = [int(part) for part in args.widths.split(",") if part.strip()]
            written.extend(shoot_mck222(args.base, out, path, widths))
        if args.scenario == "mck219":
            widths = [int(part) for part in args.widths.split(",") if part.strip()]
            written.extend(shoot_mck219(args.base, state, out, widths))
        if args.scenario == "mck217-student-view":
            written.extend(shoot_mck217_student_view(out))
        if args.scenario == "mck242":
            widths = [int(part) for part in args.widths.split(",") if part.strip()]
            written.extend(shoot_mck242(args.base, state, out, path, widths))
        if args.scenario == "mck272":
            written.extend(shoot_mck272(args.base, out, path, state))
        if args.scenario == "mck273":
            widths = [int(part) for part in args.widths.split(",") if part.strip()]
            written.extend(shoot_mck273(args.base, out, path, widths))
        if args.scenario == "mck275":
            written.extend(shoot_mck275_end_quit(args.base, state, out, path))
        if args.scenario == "mck249":
            widths = [int(part) for part in args.widths.split(",") if part.strip()]
            written.extend(shoot_mck249(args.base, state, out, path, widths))
        if args.scenario == "mck281":
            written.extend(shoot_mck281(args.base, state, out, path))
        if args.scenario == "mck547":
            widths = [int(part) for part in args.widths.split(",") if part.strip()]
            written.extend(shoot_mck547(args.base, state, out, path, widths))
        if args.scenario == "mck548":
            widths = [int(part) for part in args.widths.split(",") if part.strip()]
            written.extend(shoot_mck548(args.base, state, out, path, widths))
        if args.scenario == "mck544":
            widths = [int(part) for part in args.widths.split(",") if part.strip()]
            written.extend(shoot_mck544(args.base, state, out, path, widths))
        if args.scenario == "mck554":
            widths = [int(part) for part in args.widths.split(",") if part.strip()]
            written.extend(shoot_mck554(args.base, state, out, path, widths))
        if args.scenario == "mck289":
            widths = [int(part) for part in args.widths.split(",") if part.strip()]
            written.extend(shoot_mck289(args.base, state, out, path, widths))
        if args.scenario == "mck290":
            widths = [int(part) for part in args.widths.split(",") if part.strip()]
            written.extend(shoot_mck290(args.base, state, out, path, widths))
        if args.scenario == "mck280":
            written.extend(shoot_mck280(args.base, out, path, state))
        if args.scenario == "mck581":
            written.extend(shoot_mck581(args.base, out, path, state))
        if args.scenario == "mck291":
            written.extend(shoot_mck291(args.base, state, out, path))
        if args.scenario == "mck293":
            written.extend(shoot_mck293(args.base, state, out, path))
        if args.scenario == "mck495":
            written.extend(shoot_mck495(args.base, out, path))
        if args.scenario == "mck499":
            written.extend(shoot_mck499(args.base, out, path))
        if args.scenario == "mck504":
            written.extend(shoot_mck504(args.base, out, path))
            written.extend(shoot_mck504_team_board_no_legend(out))
        if args.scenario == "mck526":
            written.extend(shoot_mck526(args.base, state, out, path))
        if args.scenario == "mck529":
            written.extend(shoot_mck529(args.base, out, path))
        if args.scenario == "mck612":
            written.extend(shoot_mck612(args.base, out, path, state))
        if args.scenario == "mck615":
            written.extend(shoot_mck615(args.base, out, path, state))
        if args.scenario == "mck572":
            written.extend(shoot_mck572(args.base, out, path))
        if args.scenario == "mck596":
            written.extend(shoot_mck596_poll_chrome(args.base, state, out, path))
        if args.scenario == "mck551":
            widths = [int(part) for part in args.widths.split(",") if part.strip()]
            written.extend(shoot_mck551_qa(args.base, state, out, path, widths))
        if args.scenario == "mck556":
            widths = [int(part) for part in args.widths.split(",") if part.strip()]
            written.extend(shoot_mck556(args.base, state, out, path, widths))
        if args.scenario == "mck558":
            written.extend(shoot_mck558(out))
        if args.scenario == "mck497":
            written.extend(shoot_mck497(out))
        if args.scenario == "mck494":
            written.extend(shoot_mck494(args.base, state, out, path))
        if args.scenario == "mck500":
            written.extend(shoot_mck500(args.base, state, out, path))
        if args.scenario == "mck503":
            written.extend(shoot_mck503(args.base, state, out, path))
        if args.scenario == "mck607":
            written.extend(shoot_mck607(args.base, state, out, path))
        if args.scenario == "mck609":
            written.extend(shoot_mck609(args.base, state, out, path))
        if args.scenario == "mck618":
            written.extend(shoot_mck618(args.base, state, out, path))
        if args.scenario == "mck496":
            written.extend(shoot_mck496(args.base, state, out, path))
        if args.url:
            widths = [int(part) for part in args.widths.split(",") if part.strip()]
            written.extend(
                shoot_urls(
                    args.url,
                    widths,
                    state_path=state,
                    out_dir=out,
                    click=args.click,
                    ready=args.ready,
                )
            )
        if not written:
            raise SystemExit(
                "Pass --url and/or --scenario "
                "catchup|mck62-quiet-dots|engagement-override|mck207|mck207-run-toggle|"
                "mck208|mck218|avatar-reward|mck216|mck220|mck230|mck215|mck222|mck219|"
                "mck217-student-view|mck242|mck272|mck273|mck275|mck249|mck281|mck289|mck290|mck280|mck291|mck293|mck494|mck495|mck496|mck497|mck499|mck500|mck503|mck504|mck526|mck529."
            )
        for item in written:
            print(item)
        return 0
    finally:
        if owns_state:
            state.unlink(missing_ok=True)


_guard_screenshot_prepares()

if __name__ == "__main__":
    raise SystemExit(main())
