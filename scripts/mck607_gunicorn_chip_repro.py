#!/usr/bin/env python3
"""MCK-607: prove cross-worker participation chip via real gunicorn (3×8, keep-alive 0)."""

from __future__ import annotations

import argparse
import json
import logging
import os
import signal
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parent.parent
LMS = REPO / "lms"
sys.path.insert(0, str(LMS))

os.environ.setdefault("ALLOW_DEV_VERIFICATION_CODE", "1")
os.environ.pop("GOOGLE_CLIENT_ID", None)

WORKER_PIDS_NEEDED = 3


def _opener_for_visit(base: str, visit: str) -> urllib.request.OpenerDirector:
    """Open student visit URL and return a cookie-aware opener."""
    jar = urllib.request.HTTPCookieProcessor()
    opener = urllib.request.build_opener(jar)
    opener.open(
        urllib.request.Request(
            f"{base}/student/s/{visit}",
            headers={"Accept": "text/html"},
            method="GET",
        ),
        timeout=15,
    )
    return opener


def _request_json(
    opener: urllib.request.OpenerDirector,
    url: str,
    *,
    visit: str,
    method: str = "GET",
    body: dict[str, Any] | None = None,
    timeout: float = 15.0,
) -> tuple[dict[str, Any], dict[str, str], int]:
    """HTTP JSON helper with visit-token header."""
    headers = {"Accept": "application/json", "X-Student-Visit-Token": visit}
    payload_bytes = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        payload_bytes = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(url, headers=headers, data=payload_bytes, method=method)
    try:
        with opener.open(req, timeout=timeout) as resp:
            raw = resp.read()
            hdrs = {k.lower(): v for k, v in resp.headers.items()}
            parsed: dict[str, Any] = {}
            if raw:
                try:
                    parsed = json.loads(raw.decode("utf-8"))
                except json.JSONDecodeError:
                    parsed = {
                        "error": "non-json",
                        "body": raw[:160].decode("utf-8", "replace"),
                    }
            return parsed, hdrs, int(resp.status)
    except urllib.error.HTTPError as err:
        raw = err.read()
        hdrs = {k.lower(): v for k, v in err.headers.items()}
        parsed = json.loads(raw.decode("utf-8") or "{}") if raw else {}
        return parsed, hdrs, int(err.code)


def _tier1(payload: dict[str, Any]) -> str:
    """Extract tier-1 engagement fraction from a ``/state`` body."""
    if payload.get("retry") or payload.get("error") == "state unavailable":
        return "busy"
    me = payload.get("me") or {}
    return str(me.get("engagement") or me.get("engagement_label") or "")


def _poll_state(base: str, visit: str, codename: str) -> tuple[dict[str, str], str]:
    """One ``/state`` poll returning a table row and worker pid."""
    opener = _opener_for_visit(base, visit)
    start = time.perf_counter()
    data, headers, _status = _request_json(
        opener, f"{base}/api/student/state", visit=visit
    )
    ms = int((time.perf_counter() - start) * 1000)
    pid = str(headers.get("x-lloves-worker-pid") or "")
    row = {
        "phase": "",
        "student": codename,
        "submit_pid": "",
        "serve_pid": pid,
        "ms": str(ms),
        "tier1": _tier1(data),
    }
    return row, pid


def _warm_all_workers(
    base: str,
    visits: list[tuple[int, str, str]],
) -> tuple[bool, list[dict[str, str]], set[str]]:
    """(a) Warm until each student was served by three worker pids at 0/1."""
    seen_per_student: dict[str, set[str]] = {name: set() for _, name, _ in visits}
    all_pids: set[str] = set()
    samples: list[dict[str, str]] = []
    deadline = time.time() + 90.0
    while time.time() < deadline:
        work = [(name, visit) for _, name, visit in visits for _ in range(6)]
        with ThreadPoolExecutor(max_workers=18) as pool:
            hits = list(pool.map(lambda t: _poll_state(base, t[1], t[0]), work))
        for row, pid in hits:
            if not pid:
                continue
            all_pids.add(pid)
            if row["tier1"] == "0/1":
                seen_per_student[row["student"]].add(pid)
        warmed = all(
            len(seen_per_student[name]) >= WORKER_PIDS_NEEDED for _, name, _ in visits
        )
        if warmed and len(all_pids) >= WORKER_PIDS_NEEDED:
            for _, name, visit in visits:
                row, _pid = _poll_state(base, visit, name)
                row["phase"] = "warm"
                if row["tier1"] != "0/1":
                    warmed = False
                    break
                samples.append(row)
            if warmed:
                return True, samples, all_pids
        time.sleep(0.05)
    return False, samples, all_pids


def _submit_choice(
    base: str, visit: str, codename: str, prompt_id: int
) -> tuple[str, dict[str, str]]:
    """(b) HTTP submit; return submit worker pid."""
    opener = _opener_for_visit(base, visit)
    start = time.perf_counter()
    data, headers, status = _request_json(
        opener,
        f"{base}/api/student/live-prompt/response",
        visit=visit,
        method="POST",
        body={"prompt_id": prompt_id, "response": {"choice": "A"}},
    )
    ms = int((time.perf_counter() - start) * 1000)
    pid = str(headers.get("x-lloves-worker-pid") or "")
    engagement = ""
    if isinstance(data.get("engagement"), str):
        engagement = str(data["engagement"])
    elif isinstance(data, dict) and isinstance(data.get("me"), dict):
        engagement = str(data["me"].get("engagement") or "")
    if status >= 400 or data.get("ok") is False:
        raise SystemExit(f"submit failed: status={status} body={data!r}")
    row = {
        "phase": "submit",
        "student": codename,
        "submit_pid": pid,
        "serve_pid": pid,
        "ms": str(ms),
        "tier1": engagement or "submitted",
    }
    return pid, row


def _burst_poll(
    base: str, visit: str, codename: str, *, n: int = 24
) -> list[tuple[dict[str, str], str]]:
    """Parallel ``/state`` slice used as one student poll interval."""
    with ThreadPoolExecutor(max_workers=min(24, n)) as pool:
        return list(pool.map(lambda _: _poll_state(base, visit, codename), range(n)))


def _tiers_by_pid(
    burst: list[tuple[dict[str, str], str]], submit_pid: str
) -> dict[str, str]:
    """Last tier1 seen per worker pid in a burst."""
    tiers: dict[str, str] = {}
    for row, pid in burst:
        if pid:
            tiers[pid] = str(row.get("tier1") or "")
    if submit_pid:
        tiers.setdefault(submit_pid, "")
    return tiers


def _table_sample_burst(
    burst: list[tuple[dict[str, str], str]],
    *,
    phase: str,
    submit_pid: str,
) -> list[dict[str, str]]:
    """One representative row per serve pid (for PR tables)."""
    chosen: dict[str, dict[str, str]] = {}
    for row, pid in burst:
        if not pid:
            continue
        tagged = dict(row)
        tagged["phase"] = phase
        tagged["submit_pid"] = submit_pid
        chosen[pid] = tagged
    return [chosen[p] for p in sorted(chosen)]


def _aspen_cross_worker_prove(
    base: str,
    visit: str,
    codename: str,
    submit_pid: str,
    worker_pids: set[str],
) -> tuple[bool, list[dict[str, str]]]:
    """(c) Within one poll burst, non-submit workers must show Aspen 1/1."""
    others = {p for p in worker_pids if p and p != submit_pid}
    deadline = time.time() + 5.0
    samples: list[dict[str, str]] = []
    while time.time() < deadline:
        burst = _burst_poll(base, visit, codename)
        tiers = _tiers_by_pid(burst, submit_pid)
        samples = _table_sample_burst(
            burst, phase="post-submit", submit_pid=submit_pid
        )
        if tiers.get(submit_pid) != "1/1":
            time.sleep(0.04)
            continue
        if others.issubset(tiers) and all(tiers[p] == "1/1" for p in others):
            return True, samples
        time.sleep(0.04)
    return False, samples


def _aspen_peer_stale_after_submit(
    base: str,
    visit: str,
    codename: str,
    submit_pid: str,
    worker_pids: set[str],
) -> tuple[bool, list[dict[str, str]]]:
    """(c) Baseline: a peer worker still paints 0/1 right after submit."""
    others = {p for p in worker_pids if p and p != submit_pid}
    burst = _burst_poll(base, visit, codename)
    tiers = _tiers_by_pid(burst, submit_pid)
    samples = _table_sample_burst(
        burst, phase="post-submit", submit_pid=submit_pid
    )
    stale = any(tiers.get(pid) == "0/1" for pid in others if pid in tiers)
    return stale, samples


def _clear_submit_engagement(
    db_path: Path, data_dir: Path, session_id: int, student_id: int
) -> None:
    """Delete Aspen's tier-1 submit row and bump live-card cache (cleared vote)."""
    from school_db import SchoolDB  # noqa: WPS433

    school = SchoolDB(db_path, data_dir, live_database_url="")
    run_key = str(school.get_live_session(session_id)["run_key"])
    with school.engagement.lock:
        school.engagement.conn.execute(
            """
            DELETE FROM engagement_events
            WHERE run_key = ? AND kind = ? AND student_id = ?
            """,
            (run_key, "answer.submit", int(student_id)),
        )
        if school.engagement.conn.in_transaction:
            school.engagement.conn.commit()
    bump = getattr(school, "bump_live_card_cache", None)
    if callable(bump):
        try:
            bump(session_id=int(session_id), tier1=True)
        except TypeError:
            bump()
    flush = getattr(school, "flush_engagement_rev_bumps", None)
    if callable(flush):
        flush()
    school.close()


def _assert_drop_all_workers(
    base: str,
    visits: list[tuple[int, str, str]],
    submit_pid: str,
) -> tuple[bool, list[dict[str, str]]]:
    """(d) After cleared vote, every worker should paint 0/1 for Aspen."""
    table: list[dict[str, str]] = []
    deadline = time.time() + 60.0
    aspen_visit = next(v for _s, n, v in visits if n == "Aspen")
    while time.time() < deadline:
        with ThreadPoolExecutor(max_workers=16) as pool:
            burst = list(
                pool.map(lambda _: _poll_state(base, aspen_visit, "Aspen"), range(16))
            )
        tiers_by_pid: dict[str, str] = {}
        for row, pid in burst:
            row["phase"] = "cleared"
            row["submit_pid"] = submit_pid
            table.append(row)
            if pid:
                tiers_by_pid[pid] = row["tier1"]
        if len(tiers_by_pid) >= 2 and all(t == "0/1" for t in tiers_by_pid.values()):
            return True, table[-8:]
        time.sleep(0.06)
    return False, table[-8:]


def _build_fixture() -> tuple[int, int, int, list[tuple[int, str, str]], Path, Path]:
    """Seed sqlite and publish q-one without submitting over HTTP."""
    from app import create_app  # noqa: WPS433
    from test_live_class_backend_state import metadata_fixture  # noqa: WPS433

    root = Path(tempfile.mkdtemp(prefix="mck607-repro-"))
    app = create_app(db_path=root / "lloves.sqlite", data_dir=root, testing=True)
    school = app.config["SCHOOL_DB"]
    school.activate_from_semester_json()
    teacher = school.register_staff("teacher@gmail.com")
    offering = school.assign_course(
        teacher_user_id=int(teacher["id"]), ontario_code="MCF3M"
    )
    created = school.game.create_class(
        year="2026/27",
        semester="Semester 1",
        course_code="MCF3M",
        days_preset="M/W/F",
        time_label="2:00pm",
        codenames=["Aspen", "Birch", "Cedar"],
        offering_id=int(offering["id"]),
        teacher_user_id=int(teacher["id"]),
    )
    class_id = int(created["id"])
    live = school.start_live_class_session(class_id, int(teacher["id"]))
    session_id = int(live["id"])
    school.live_class_metadata_for_session = lambda _session_id: metadata_fixture()  # type: ignore[method-assign]
    student_ids = [
        int(r[0])
        for r in school.game.conn.execute(
            "SELECT id FROM students WHERE class_id = ? ORDER BY id", (class_id,)
        ).fetchall()
    ]
    school.game.begin_game(class_id)
    for sid in student_ids:
        codename = str(
            school.game.conn.execute(
                "SELECT codename FROM students WHERE id = ?", (int(sid),)
            ).fetchone()[0]
        )
        school.join_live_class_session(session_id, int(sid), codename=codename)
    items = school.ensure_live_session_items(session_id)
    q1 = next(row for row in items if row["item_id"] == "q-one")
    published = school.publish_live_session_item(
        session_id, int(q1["id"]), publish_mode="individual"
    )
    prompt = school._prompt_for_live_item(published)
    assert prompt is not None
    prompt_id = int(prompt["id"])
    aspen_id = int(student_ids[0])
    attendees = school.list_live_session_attendees(session_id)
    visits = [
        (
            int(r["student_id"]),
            str(r.get("codename") or ""),
            str(r.get("visit_token") or ""),
        )
        for r in attendees[:3]
    ]
    db_path = Path(school.db_path)
    data_dir = Path(school.data_dir)
    school.close()
    return session_id, prompt_id, aspen_id, visits, db_path, data_dir


def run_repro(*, expect_pass: bool, port: int) -> tuple[list[dict[str, str]], bool, str]:
    """Run warm → submit → cross-worker prove → cleared decrease."""
    logging.disable(logging.WARNING)
    proc: subprocess.Popen[str] | None = None
    try:
        session_id, prompt_id, aspen_id, visits, db_path, data_dir = _build_fixture()
        aspen_visit = next(v for _s, n, v in visits if n == "Aspen")
        from serve_capacity import image_gunicorn_command  # noqa: WPS433

        env = os.environ.copy()
        env["LLOVES_DB"] = str(db_path)
        env["LLOVES_DATA"] = str(data_dir)
        env["LOCAL_DEV_LOGIN"] = "1"
        cmd = image_gunicorn_command().split()
        for i, part in enumerate(cmd):
            if part == "--bind" and i + 1 < len(cmd):
                cmd[i + 1] = f"127.0.0.1:{port}"
        proc = subprocess.Popen(
            cmd,
            cwd=str(REPO),
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        base = f"http://127.0.0.1:{port}"
        for _ in range(240):
            try:
                if urllib.request.urlopen(f"{base}/health", timeout=2).status == 200:
                    break
            except Exception:
                time.sleep(0.25)
        else:
            raise SystemExit("gunicorn health timeout")
        time.sleep(10)

        table: list[dict[str, str]] = []
        warm_ok, warm_rows, worker_pids = _warm_all_workers(base, visits)
        table.extend(warm_rows)
        if not warm_ok:
            return table, False, "FAIL: worker warm-up incomplete"

        submit_pid, submit_row = _submit_choice(base, aspen_visit, "Aspen", prompt_id)
        table.append(submit_row)

        if expect_pass:
            chip_ok, post_rows = _aspen_cross_worker_prove(
                base, aspen_visit, "Aspen", submit_pid, worker_pids
            )
        else:
            chip_ok, post_rows = _aspen_peer_stale_after_submit(
                base, aspen_visit, "Aspen", submit_pid, worker_pids
            )
        table.extend(post_rows)

        drop_ok = True
        drop_rows: list[dict[str, str]] = []
        if expect_pass:
            _clear_submit_engagement(db_path, data_dir, session_id, aspen_id)
            drop_ok, drop_rows = _assert_drop_all_workers(base, visits, submit_pid)
            table.extend(drop_rows)

        if expect_pass:
            passed = warm_ok and chip_ok and drop_ok
            verdict = "PASS (branch): cross-worker 1/1 and cleared 0/1" if passed else "FAIL (branch)"
        else:
            passed = warm_ok and chip_ok
            verdict = (
                "FAIL on main as expected (stale chip)"
                if passed
                else "unexpected PASS on main"
            )
        return table, passed, verdict
    finally:
        if proc is not None and proc.poll() is None:
            proc.send_signal(signal.SIGTERM)
            try:
                proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                proc.kill()
        logging.disable(logging.NOTSET)


def _print_table(rows: list[dict[str, str]]) -> None:
    """Emit markdown table for PR paste."""
    print("| phase | student | submit_pid | serve_pid | ms | tier1 |")
    print("|---|---|---|---|---:|---|")
    for row in rows:
        print(
            f"| {row.get('phase','')} | {row.get('student','')} | {row.get('submit_pid','')} "
            f"| {row.get('serve_pid','')} | {row.get('ms','')} | {row.get('tier1','')} |"
        )


def main() -> None:
    """CLI entry."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8805)
    parser.add_argument(
        "--expect-fail",
        action="store_true",
        help="Baseline mode: stale chip on main before engagement_rev.",
    )
    args = parser.parse_args()
    rows, ok, verdict = run_repro(expect_pass=not args.expect_fail, port=args.port)
    _print_table(rows)
    print(verdict)
    if not ok:
        raise SystemExit("MCK-607 gunicorn chip repro failed")
    print("MCK-607 gunicorn chip repro finished OK")


if __name__ == "__main__":
    main()