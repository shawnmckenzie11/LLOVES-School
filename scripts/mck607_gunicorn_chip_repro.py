#!/usr/bin/env python3
"""MCK-607: three-worker gunicorn chip repro (pid, ms, tier1 table)."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parent.parent
LMS = REPO / "lms"
sys.path.insert(0, str(LMS))

os.environ.setdefault("ALLOW_DEV_VERIFICATION_CODE", "1")
os.environ.pop("GOOGLE_CLIENT_ID", None)


def _opener_for_visit(base: str, visit: str) -> urllib.request.OpenerDirector:
    """Cookie jar scoped to one student visit."""
    jar = urllib.request.HTTPCookieProcessor()
    opener = urllib.request.build_opener(jar)
    seed = urllib.request.Request(
        f"{base}/student/s/{visit}",
        headers={"Accept": "text/html"},
        method="GET",
    )
    opener.open(seed, timeout=15)
    return opener


def _http_json(
    opener: urllib.request.OpenerDirector,
    url: str,
    *,
    visit: str,
    timeout: float = 15.0,
) -> tuple[dict[str, Any], dict[str, str]]:
    """GET JSON and return body plus response headers."""
    req = urllib.request.Request(
        url,
        headers={
            "Accept": "application/json",
            "X-Student-Visit-Token": visit,
        },
        method="GET",
    )
    try:
        with opener.open(req, timeout=timeout) as resp:
            raw = resp.read()
            headers = {k.lower(): v for k, v in resp.headers.items()}
            if not raw:
                return {}, headers
            try:
                return json.loads(raw.decode("utf-8")), headers
            except json.JSONDecodeError:
                return {
                    "error": "non-json",
                    "body": raw[:120].decode("utf-8", "replace"),
                }, headers
    except urllib.error.HTTPError as err:
        raw = err.read()
        headers = {k.lower(): v for k, v in err.headers.items()}
        body = json.loads(raw.decode("utf-8") or "{}") if raw else {}
        return body, headers


def _tier1(payload: dict[str, Any]) -> str:
    if payload.get("retry") or payload.get("error") == "state unavailable":
        return "busy"
    me = payload.get("me") or {}
    eng = me.get("engagement") or me.get("engagement_label") or ""
    return str(eng)




def _poll_one(base: str, student_id: int, codename: str, visit: str, submitter_id: int) -> tuple[dict[str, str], str]:
    opener = _opener_for_visit(base, visit)
    start = time.perf_counter()
    data, headers = _http_json(opener, f"{base}/api/student/state", visit=visit)
    ms = int((time.perf_counter() - start) * 1000)
    pid = str(headers.get("x-lloves-worker-pid") or "")
    tier1 = _tier1(data)
    row = {"student": codename or str(student_id), "pid": pid, "ms": str(ms), "tier1": tier1}
    return row, pid


def _run_repro(port: int = 8805) -> tuple[list[dict[str, str]], bool]:
    """Boot gunicorn, submit once, poll three students; return table rows."""
    from serve_capacity import image_gunicorn_command  # noqa: WPS433
    from test_mck607_engagement_rev import Mck607LiveFixture  # noqa: WPS433

    class _Fx(Mck607LiveFixture):
        pass

    fx = _Fx()
    fx.setUp()
    proc: subprocess.Popen[str] | None = None
    try:
        fx._begin_and_join(3)
        items = fx.school.ensure_live_session_items(fx.session_id)
        q1 = next(row for row in items if row["item_id"] == "q-one")
        published = fx.school.publish_live_session_item(
            fx.session_id, int(q1["id"]), publish_mode="individual"
        )
        prompt = fx.school._prompt_for_live_item(published)
        assert prompt is not None
        submitter_id = int(fx.student_ids[0])
        fx.school.submit_live_prompt_response(
            int(prompt["id"]), submitter_id, {"choice": "A"}
        )
        fx.school.flush_engagement_rev_bumps()
        fx.school.conn.commit()
        db_path = Path(fx.school.db_path)
        data_dir = Path(fx.school.data_dir)

        attendees = fx.school.list_live_session_attendees(fx.session_id)
        visits: list[tuple[int, str, str]] = []
        for row in attendees[:3]:
            visits.append(
                (
                    int(row["student_id"]),
                    str(row.get("codename") or ""),
                    str(row.get("visit_token") or ""),
                )
            )
        fx.school.close()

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
        deadline = time.time() + 60.0
        while time.time() < deadline:
            try:
                with urllib.request.urlopen(f"{base}/health", timeout=2) as resp:
                    if resp.status == 200:
                        break
            except Exception:
                time.sleep(0.25)
        else:
            raise SystemExit("gunicorn never became healthy")
        time.sleep(10)

        rows: list[dict[str, str]] = []
        pids: set[str] = set()
        submitter_hits: list[str] = []
        poll_deadline = time.time() + 30.0
        ok = False
        from concurrent.futures import ThreadPoolExecutor

        while time.time() < poll_deadline:
            rows = []
            pids = set()
            submitter_hits = []
            all_one = True
            tasks = [(sid, name, visit) for sid, name, visit in visits]
            tasks *= 3
            with ThreadPoolExecutor(max_workers=9) as pool:
                for row, pid in pool.map(
                    lambda args: _poll_one(base, args[0], args[1], args[2], submitter_id),
                    tasks,
                ):
                    if pid:
                        pids.add(pid)
            for student_id, codename, visit in visits:
                row, pid = _poll_one(base, student_id, codename, visit, submitter_id)
                rows.append(row)
                if pid:
                    pids.add(pid)
                if student_id == submitter_id:
                    submitter_hits.append(row["tier1"])
                if row["tier1"] != "1/1" and student_id == submitter_id:
                    all_one = False
                if row["tier1"] not in ("0/1", "1/1") and student_id != submitter_id:
                    all_one = False
            if submitter_hits and submitter_hits[-1] == "1/1" and len(pids) >= 2:
                ok = True
                break
            time.sleep(0.1)

        if submitter_hits and submitter_hits[-1] != "1/1":
            ok = False
        return rows, ok
    finally:
        if proc is not None and proc.poll() is None:
            proc.send_signal(signal.SIGTERM)
            try:
                proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                proc.kill()
        fx.tearDown()


def main() -> None:
    """Print the repro table and exit non-zero on failure."""
    rows, ok = _run_repro()
    print("| student | pid | ms | tier1 |")
    print("|---|---:|---:|---|")
    for row in rows:
        print(f"| {row['student']} | {row['pid']} | {row['ms']} | {row['tier1']} |")
    if not ok:
        raise SystemExit("MCK-607 gunicorn chip repro failed")
    print("MCK-607 gunicorn chip repro passed")


if __name__ == "__main__":
    main()

