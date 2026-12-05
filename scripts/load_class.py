#!/usr/bin/env python3
"""Reproducible live-class load test (MCK-231).

Seeds a private data dir with one MCF3M class of N students in a live run,
starts gunicorn with the production flags (3 workers x 8 threads, timeout
120, backlog 64; only the bind changes), then drives it for ``--minutes``:

* every student holds the LiveNewsWire SSE stream (25 s holds, reconnect),
  polls ``/api/student/state`` every 4 s, ``/api/student/board/mine``
  every 20 s and reloads ``/student/home`` every 60 s;
* the teacher polls ``/api/live-sessions/<sid>/state`` every 2 s and
  reloads ``/staff/class/<id>`` every 30 s;
* every ``--round-minutes`` the teacher moves the page and publishes the
  next rank question (take turns), and each team places its options;
* about once a minute the teacher adds a question to the deck (a mid-class
  edit, which changes ``class_deck_revision`` for every worker);
* a sampler records RSS per worker every 15 s and notices worker restarts.

Outputs (in ``--out``): ``samples.csv`` (time, pid, rss_mb), ``requests.csv``
(time, kind, status, ms), ``summary.json`` and ``summary.md``.

The 1 GB limit is checked, not enforced: the box has no cgroup scope, so
the summary flags any sample where the sum of worker + master RSS > 1024 MB.

Usage::

    python scripts/load_class.py --minutes 60 --students 30 --out lc-qa/load-class/run1

The deploy gate runs a shorter smoke on the CI runner, never against
production. Two classes of 15 students is 30 seats on one gunicorn::

    python scripts/load_class.py --minutes 1 --classes 2 --students 15 \\
        --items 2 --gate --max-p95-ms 250 --min-classes 2 \\
        --out /tmp/load-smoke

Pass ``--tracemalloc`` to dump the top allocation growth per worker every
5 minutes (slows the server; profiling only). Needs Postgres for live
presence at ``--presence-url`` (default local lloves_live), like prod.
The presence host must be loopback. ``--gate`` exits non-zero unless
there are 0 errors, HTTP p95 is under the limit, and 0 workers restarted.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import random
import shlex
import signal
import statistics
import string
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

REPO = Path(__file__).resolve().parents[1]
LMS = REPO / "lms"

SECRET = "load-class-secret-not-for-prod-0123456789abcdef"
DEFAULT_PRESENCE = "postgresql://lloves:lloves@127.0.0.1:5432/lloves_live"
RANK_ITEMS = 16
_LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


def class_codenames(index: int, students: int) -> list[str]:
    """Codenames for one class, disjoint from every other class index.

    Args:
        index: Zero-based class number, 0 through 25.
        students: How many names to build.

    Returns:
        Names such as ``A00`` and ``A01``.
    """
    if index < 0 or index > 25:
        raise ValueError("class index must be 0..25")
    if students < 1:
        raise ValueError("students must be at least 1")
    letter = string.ascii_uppercase[index]
    return [f"{letter}{n:02d}" for n in range(students)]


def presence_is_local(url: str) -> bool:
    """True when a Postgres URL is on this machine, not production.

    Args:
        url: ``--presence-url`` value.

    Returns:
        Whether the host is loopback.
    """
    host = (urlparse(url).hostname or "").lower().strip("[]")
    if "mckenzian.com" in host or host.endswith(".fly.dev"):
        return False
    return host in _LOCAL_HOSTS


def smoke_gate_errors(
    summary: dict[str, Any],
    *,
    max_p95_ms: float,
    min_workers: int,
    min_classes: int,
) -> list[str]:
    """Return deploy-gate failures. An empty list means the smoke passed.

    Ops limits: 0 HTTP/SSE errors, HTTP p95 strictly under ``max_p95_ms``,
    and 0 worker restarts. The sampler must also have seen every gunicorn
    worker, and the run must have opened ``min_classes`` classes.

    Args:
        summary: ``summarize`` output.
        max_p95_ms: HTTP p95 must be strictly below this.
        min_workers: How many gunicorn workers the sampler must have seen.
        min_classes: How many concurrent classes the run must have driven.

    Returns:
        Human-readable failure lines.
    """
    errors: list[str] = []
    kinds = summary.get("kinds") or {}
    http_n = sum(int(v["n"]) for k, v in kinds.items() if not str(k).startswith("sse"))
    if int(summary.get("requests") or 0) < 1 or http_n < 1:
        errors.append("no HTTP requests recorded")
    errors_5xx = int(summary.get("errors_5xx") or 0)
    if errors_5xx != 0:
        errors.append(f"errors_5xx={errors_5xx}, want 0")
    p95 = float(summary.get("http_p95_ms") or 0)
    if p95 >= float(max_p95_ms):
        errors.append(f"http_p95_ms={p95}, want < {max_p95_ms}")
    restarts = int(summary.get("worker_restarts") or 0)
    if restarts != 0:
        errors.append(f"worker_restarts={restarts}, want 0")
    for key in ("log_worker_timeouts", "log_autorestarts"):
        count = int(summary.get(key) or 0)
        if count != 0:
            errors.append(f"{key}={count}, want 0")
    seen = int(summary.get("max_workers") or 0)
    if seen < int(min_workers):
        errors.append(f"max_workers={seen}, want at least {min_workers}")
    classes = int(summary.get("classes") or 0)
    if classes < int(min_classes):
        errors.append(f"classes={classes}, want at least {min_classes}")
    return errors


_SUMMARY_LINE_KEYS = (
    "state_p95_ms",
    "http_p95_ms",
    "state_shed",
    "errors_5xx",
    "slide_reload_peak",
)


def format_load_summary_line(summary: dict[str, Any] | None) -> str:
    """One line of load metrics for the CI log.

    Missing metrics are ``n/a``. The line has no names, emails, or codes.

    Args:
        summary: ``summarize`` output, or None when the run stopped early.

    Returns:
        A single line beginning with ``load-summary``.
    """
    data = summary or {}

    def field(key: str) -> str:
        if key not in data or data[key] is None:
            return "n/a"
        return str(data[key])

    parts = " ".join(f"{key}={field(key)}" for key in _SUMMARY_LINE_KEYS)
    return f"load-summary {parts}"


def _error_status_counts(summary: dict[str, Any]) -> dict[int, int]:
    """Count recorded statuses at or above 500, keyed by status code.

    Args:
        summary: ``summarize`` output. Per-kind ``status`` maps hold the counts.

    Returns:
        Status code to request count. Empty when the summary has no 5xx rows.
    """
    counts: dict[int, int] = {}
    kinds = summary.get("kinds") or {}
    if not isinstance(kinds, dict):
        return counts
    for row in kinds.values():
        if not isinstance(row, dict):
            continue
        status = row.get("status") or {}
        if not isinstance(status, dict):
            continue
        for code, count in status.items():
            try:
                icode = int(code)
                inum = int(count)
            except (TypeError, ValueError):
                continue
            if icode >= 500 and inum > 0:
                counts[icode] = counts.get(icode, 0) + inum
    return counts


def client_timeout_retry(summary: dict[str, Any] | None, failures: list[str]) -> dict[str, Any]:
    """Decide whether a smoke gate failure may be run once more.

    The only retryable failure is a gate that names ``errors_5xx`` and
    nothing else, where every recorded status at or above 500 is the
    client-timeout code 599. A 500-504, any other 5xx, a latency miss, a
    worker or class miss, a database setup error (no summary), or a passed
    gate is not retryable. Slide-forward failures must not be passed here.

    Args:
        summary: ``summarize`` output including per-kind status counts.
        failures: Lines from ``smoke_gate_errors``.

    Returns:
        ``retry`` and a one-line ``reason`` with no names or secrets.
    """
    if not summary or not failures:
        return {"retry": False, "reason": "gate passed or summary missing"}
    others = [item for item in failures if not str(item).startswith("errors_5xx=")]
    if others:
        return {"retry": False, "reason": "gate failed for more than client timeouts"}
    try:
        errors_5xx = int(summary.get("errors_5xx") or 0)
    except (TypeError, ValueError):
        return {"retry": False, "reason": "errors_5xx is not a count"}
    counts = _error_status_counts(summary)
    if errors_5xx < 1 or not counts or sum(counts.values()) != errors_5xx:
        return {"retry": False, "reason": "5xx statuses are missing or do not match errors_5xx"}
    if set(counts) != {599}:
        codes = ",".join(str(code) for code in sorted(counts))
        return {"retry": False, "reason": f"status {codes} is not a client timeout"}
    return {"retry": True, "reason": f"{errors_5xx} client-timeout 599s and no other gate failure"}


def _write_retry_file(out: Path, decision: dict[str, Any]) -> None:
    """Write ``retry.json`` next to the smoke summary.

    Args:
        out: Run directory.
        decision: ``client_timeout_retry`` output.
    """
    (out / "retry.json").write_text(json.dumps(decision) + "\n", encoding="utf-8")


# --------------------------------------------------------------------------- setup
def seed(
    data: Path,
    students: int,
    presence_url: str | None,
    *,
    classes: int = 1,
    items: int = RANK_ITEMS,
        include_mc: bool = False,
        retain: bool = False,
        slide_pages: int = 0,
    ) -> list[dict[str, Any]] | tuple[list[dict[str, Any]], Any]:
    """Build concurrent live classes in one sqlite file.

    Each class has its own teacher, because one staff user can run only one
    live class at a time. The load client drives them together on one
    gunicorn, which is how the one Fly machine serves a school. Each class
    gets its own roster, live session, and rank items.

    Args:
        data: Private data directory (sqlite and uploads).
        students: Roster size of each class.
        presence_url: Postgres URL for live presence. Loopback only.
            ``None`` keeps presence on sqlite.
        classes: How many classes to open at once. At least 1.
        items: Rank questions prepared on each class.
        include_mc: Also prepare one group multiple-choice item, published first.
        retain: Keep the app and test clients open and return ``(fixtures, app)``.
        slide_pages: When positive, attach that many slide pages and publish the first.

    Returns:
        One fixture dict per class, or ``(fixtures, app)`` when ``retain`` is set.
    """
    if classes < 1:
        raise ValueError("classes must be at least 1")
    if items < 1:
        raise ValueError("items must be at least 1")
    sys.path.insert(0, str(LMS))
    sys.path.insert(0, str(REPO))
    os.environ["ALLOW_DEV_VERIFICATION_CODE"] = "1"
    os.environ["FLASK_SECRET_KEY"] = SECRET
    from app import create_app  # noqa: PLC0415

    app = create_app(
        db_path=data / "lloves.sqlite",
        data_dir=data,
        testing=True,
        live_database_url=presence_url,
    )
    school = app.config["SCHOOL_DB"]
    school.activate_from_semester_json()
    fixtures: list[dict[str, Any]] = []
    for index in range(classes):
        # One live class per teacher. Two concurrent classes are two staff
        # sessions on the same machine, which is what the product allows.
        email = f"teacher{index}@gmail.com"
        teacher = school.register_staff(email)
        offering = school.assign_course(teacher_user_id=int(teacher["id"]), ontario_code="MCF3M")
        staff = app.test_client()
        staff.get("/auth/google?portal=staff")
        staff.get(f"/auth/google/callback?email={email}&name=T{index}")
        code = school.get_user_by_email(email)["verification_code"]
        staff.post("/verify-email", data={"code": code})
        staff_cookie = staff.get_cookie("session").value
        names = class_codenames(index, students)
        class_id = int(
            school.game.create_class(
                year="2026/27",
                semester="Semester 1",
                course_code="MCF3M",
                days_preset="M/W/F",
                time_label="2:00pm",
                codenames=names,
                offering_id=int(offering["id"]),
                teacher_user_id=int(teacher["id"]),
            )["id"]
        )
        live = school.start_live_class_session(class_id, int(teacher["id"]))
        sid = int(live["id"])
        staff.post(
            f"/api/live-sessions/{sid}/teacher-state",
            json={"live_module": "M1", "live_slot": "C2", "stage": "round", "page_id": "round_1"},
        )
        school.game.begin_game(class_id)
        rows = school.game.conn.execute(
            "SELECT id, codename FROM students WHERE class_id = ? ORDER BY id", (class_id,)
        ).fetchall()
        ids = {str(r["codename"]): int(r["id"]) for r in rows}
        cookies: dict[str, str] = {}
        rejoins: dict[str, str] = {}
        phones: dict[str, Any] = {}
        for name in names:
            client = app.test_client()
            rv = client.post(
                "/auth/student-code",
                data={"code": str(live["session_code"]), "name": name},
            )
            assert rv.status_code == 302, rv.get_data(as_text=True)[:300]
            client.post("/student/mood", data={"mood": "good"})
            cookies[name] = client.get_cookie("session").value
            rejoin = client.get_cookie("lloves_live_rejoin")
            rejoins[name] = rejoin.value if rejoin is not None else ""
            if retain:
                phones[name] = client
        n_teams = max(2, students // 4)
        order = [ids[n] for n in names]
        school.setup_live_session_groups(
            sid,
            n_teams=n_teams,
            mode="manual",
            present_ids=order,
            assignments=[{"student_id": s, "team_index": i % n_teams} for i, s in enumerate(order)],
        )
        school.ensure_live_session_items(sid)
        prepared: list[dict[str, Any]] = []
        for k in range(items):
            rv = staff.post(
                f"/api/staff/class/{class_id}/live-lessons/M1/C2/add-question",
                json={
                    "page_number": 5,
                    "stage": "round",
                    "type": "rank",
                    "text": f"Rank these representations ({index}-{k}).",
                    "options": ["Two points", "A graph", "An equation", "A table"],
                },
            )
            assert rv.status_code == 200, rv.get_data(as_text=True)[:300]
            item_id = rv.get_json()["placement"]["item"]["id"]
            row = next(r for r in school.list_live_session_items(sid) if r["item_id"] == item_id)
            staff.patch(
                f"/api/live-sessions/{sid}/items/{row['id']}/settings",
                json={"group_rank_mode": "turns"},
            )
            live_item = school.get_live_session_item(sid, int(row["id"]))
            raw = [o["id"] for o in school._rank_option_rows(live_item)]
            aliases = school.student_rank_aliases(live_item)
            opts = [aliases.out(o) for o in raw] if aliases is not None else raw
            prepared.append(
                {"live_item_id": int(row["id"]), "options": opts, "kind": "rank"}
            )
        whiteboard_id = 0
        for row in school.list_live_session_items(sid):
            if str(row.get("kind") or "") == "whiteboard":
                whiteboard_id = int(row["id"])
                break
        if not whiteboard_id:
            raise RuntimeError("live class has no whiteboard")
        mc_rv = staff.post(
            f"/api/staff/class/{class_id}/live-lessons/M1/C2/add-question",
            json={
                "page_number": 5,
                "stage": "round",
                "type": "mc",
                "text": f"Which representation ({index})?",
                "options": ["Graph", "Table", "Equation", "Points"],
                "correct_index": 0,
            },
        )
        assert mc_rv.status_code == 200, mc_rv.get_data(as_text=True)[:300]
        mc_item_id = mc_rv.get_json()["placement"]["item"]["id"]
        mc_row = next(r for r in school.list_live_session_items(sid) if r["item_id"] == mc_item_id)
        mc_live = school.get_live_session_item(sid, int(mc_row["id"]))
        mc_labels = school._mc_option_labels(mc_live)
        group_mc = {
            "live_item_id": int(mc_row["id"]),
            "choice": mc_labels[0] if mc_labels else "Graph",
        }
        if include_mc:
            prepared.insert(0, {"options": [], "kind": "mc", **group_mc})
        slide_count = 0
        if int(slide_pages) > 0:
            slide_count = _attach_load_deck(school, sid, int(slide_pages))
        fixtures.append(
            {
                "session_id": sid,
                "class_id": class_id,
                "staff_cookie": staff_cookie,
                "students": [
                    {
                        "name": n,
                        "id": ids[n],
                        "cookie": cookies[n],
                        "rejoin": rejoins.get(n, ""),
                        "team": i % n_teams,
                        **({"client": phones[n]} if retain else {}),
                    }
                    for i, n in enumerate(names)
                ],
                "items": prepared,
                "group_mc": group_mc,
                "whiteboard_id": whiteboard_id,
                "slide_count": slide_count,
                **({"staff_client": staff} if retain else {}),
            }
        )
    if retain:
        return fixtures, app
    school.close()
    return fixtures


# --------------------------------------------------------------------------- server
GUNICORN_HOOKS = '''
import os, threading, time, tracemalloc
OUT = os.environ["LOAD_OUT"]
def post_fork(server, worker):
    if os.environ.get("LOAD_TRACEMALLOC") != "1":
        return
    tracemalloc.start(15)
    def dump():
        base = None
        n = 0
        while True:
            time.sleep(300)
            snap = tracemalloc.take_snapshot()
            path = os.path.join(OUT, f"tracemalloc-{os.getpid()}.txt")
            with open(path, "a") as fh:
                fh.write(f"\\n===== t+{(n+1)*5} min pid {os.getpid()} =====\\n")
                stats = snap.compare_to(base, "traceback") if base else snap.statistics("traceback")
                for st in stats[:15]:
                    fh.write(f"{st}\\n")
                    for line in st.traceback.format()[-8:]:
                        fh.write(f"    {line}\\n")
            if base is None:
                base = snap
            n += 1
    threading.Thread(target=dump, daemon=True).start()
'''


def gunicorn_argv(port: int, hooks: Path, strip_max_requests: bool = False) -> list[str]:
    sys.path.insert(0, str(LMS))
    import serve_capacity  # noqa: PLC0415

    cmd = serve_capacity.image_gunicorn_command().split()
    if strip_max_requests:
        for flag in ("--max-requests", "--max-requests-jitter"):
            while flag in cmd:
                i = cmd.index(flag)
                del cmd[i : i + 2]
    cmd = [c.replace("0.0.0.0:8080", f"127.0.0.1:{port}") for c in cmd]
    # Extra hooks for the sampler only; keep any -c the image command carries.
    return [sys.executable, "-m", *cmd[:1], "-c", str(hooks), *cmd[1:]] if "-c" not in cmd and "--config" not in cmd else [
        sys.executable, "-m", *cmd
    ]


def cpu_max_spec(percent: float) -> str:
    """cgroup v2 ``cpu.max`` for a share of one core.

    6.25 is the shared-CPU baseline: 5 ms every 80 ms, written ``5000 80000``.

    Args:
        percent: Percent of one core, such as 6.25 or 25.

    Returns:
        The ``quota period`` pair, in microseconds.
    """
    period = 80000
    quota = int(round(period * float(percent) / 100.0))
    return f"{max(1000, quota)} {period}"


def wrap_cpu_quota_out(
    argv: list[str], percent: float, cwd: Path, out: Path
) -> tuple[list[str], str]:
    """Run argv inside a cgroup v2 cpu.max, pinned to one core.

    ``systemd-run --user`` has no session bus here, so this writes
    ``cpu.max``, moves the shell into that cgroup, then ``setpriv`` drops
    back to the invoking user before exec. Workers inherit the cgroup.
    The gunicorn pid is recorded at ``out/server.pid``.

    Args:
        argv: gunicorn command.
        percent: Percent of one core.
        cwd: Directory the server should start in.
        out: Run directory that receives ``server.pid``.
    """
    spec = cpu_max_spec(percent)
    path = "/sys/fs/cgroup/mck283load"
    inner = " ".join(shlex.quote(part) for part in argv)
    pid_file = out / "server.pid"
    uid = os.getuid()
    gid = os.getgid()
    # setpriv keeps this pid, so server.pid is the gunicorn master and the
    # sampler can read it as the invoking user. The cgroup stays attached.
    script = (
        f"mkdir -p {path} && echo {shlex.quote(spec)} > {path}/cpu.max && "
        f"cd {shlex.quote(str(cwd))} && echo $$ > {shlex.quote(str(pid_file))} && "
        f"echo $$ > {path}/cgroup.procs && "
        f"exec setpriv --reuid {uid} --regid {gid} --init-groups --inh-caps=-all "
        f"taskset -c 0 {inner}"
    )
    return ["sudo", "-E", "sh", "-c", script], f"cgroup v2 cpu.max {spec} + taskset -c 0"


def pin_cpu_quota(master_pid: int, percent: float) -> str:
    """Move a running gunicorn into ``cpu.max`` and pin it to core 0.

    Boot stays uncapped. Three workers cannot finish ``create_app`` inside a
    hard 6.25% share, and this cgroup has no CPU burst. The cap is on
    before any load client starts.

    Args:
        master_pid: gunicorn master pid.
        percent: Percent of one core, such as 6.25.

    Returns:
        A short label stored on the run summary.
    """
    import psutil  # noqa: PLC0415

    spec = cpu_max_spec(percent)
    path = "/sys/fs/cgroup/mck283load"
    master = psutil.Process(int(master_pid))
    pids = [int(master_pid), *[int(child.pid) for child in master.children()]]
    moves = " && ".join(
        f"echo {pid} > {path}/cgroup.procs && taskset -cp 0 {pid} >/dev/null"
        for pid in pids
    )
    script = f"mkdir -p {path} && echo {shlex.quote(spec)} > {path}/cpu.max && {moves}"
    subprocess.check_call(["sudo", "sh", "-c", script])
    return f"cgroup v2 cpu.max {spec} after boot + taskset -c 0"


# --------------------------------------------------------------------------- clients
class Recorder:
    def __init__(self, path: Path) -> None:
        self.lock = threading.Lock()
        self.fh = path.open("w", newline="")
        self.w = csv.writer(self.fh)
        self.w.writerow(["t", "kind", "status", "ms"])
        self.rows: list[tuple[float, str, int, float]] = []
        self.scoped: list[tuple[float, str, str, int, float]] = []

    def add(self, kind: str, status: int, ms: float, scope: str = "") -> None:
        """Record one sample. ``scope`` tags a class without changing the CSV kind.

        Args:
            kind: Request name, such as ``student_state_build``.
            status: HTTP status.
            ms: Elapsed milliseconds.
            scope: Class session id, used only for the per-class reload check.
        """
        t = time.time()
        with self.lock:
            self.rows.append((t, kind, status, ms))
            if scope:
                self.scoped.append((t, kind, str(scope), int(status), float(ms)))
            self.w.writerow([f"{t:.3f}", kind, status, f"{ms:.1f}"])


_PHONE_LIGHT = frozenset(
    {
        "state_seq",
        "stage",
        "slide",
        "active_media",
        "flags",
        "prompt",
        "response_landed",
        "flag_work",
    }
)


#: MCK-627: kinds a /state snapshot covers (live_push_apply.js SNAPSHOT_KINDS).
_SNAPSHOT_KINDS = frozenset(_PHONE_LIGHT - {"flag_work"} | {"group_state", "results_view", "surface_show"})
#: The phone's PUSH_VALVE_MS: a phone that only swapped parts rebuilds once.
PUSH_VALVE_S = 180.0


def swap_stamp_part(st: dict[str, Any], part: int, pair: Any) -> bool:
    """Swap one stamp part from a push, as live_push_apply.js does.

    Args:
        st: A phone with ``parts`` (class, group, self) from its last /state.
        part: 0 class, 1 group.
        pair: ``{"prev", "next"}`` from the postcard or the tap reply.

    Returns:
        False only for a gap (the phone missed a postcard).
    """
    parts = st.get("parts")
    if not isinstance(pair, dict) or not parts:
        return True
    if parts[part] == pair.get("next"):
        return True
    if parts[part] != pair.get("prev"):
        return False
    parts[part] = str(pair.get("next"))
    st["swapped"] = True
    return True


def _group_postcard(raw: str) -> bool:
    """True for a group ``response_landed`` that names one team.

    Only that team's phones receive it, so the builds it causes are that
    team's tap, not a class-wide reload.

    Args:
        raw: SSE ``data`` text.
    """
    try:
        body = json.loads(raw)
    except (TypeError, ValueError):
        return False
    return (
        isinstance(body, dict)
        and body.get("scope") == "group"
        and body.get("team_id") not in (None, "")
    )


def _attach_load_deck(school: Any, session_id: int, pages: int) -> int:
    """Attach a small deck and publish its first page.

    Args:
        school: Open ``SchoolDB``.
        session_id: ``live_class_sessions.id``.
        pages: How many pages to store.

    Returns:
        Page count stored on the session.
    """
    import fitz

    pngs: list[bytes] = []
    document = fitz.open()
    try:
        for index in range(int(pages)):
            page = document.new_page(width=64, height=36)
            page.insert_text((8, 24), str(index + 1))
            pngs.append(page.get_pixmap(alpha=False).tobytes("png"))
    finally:
        document.close()
    deck = school.import_google_slides_pages(
        int(session_id),
        presentation_id=f"LoadDeck{int(pages)}",
        page_pngs=pngs,
        default_published=False,
        title="Load deck",
        # Class start freezes the lesson page list. This harness is the
        # teacher's confirm for the synthetic deck. Production import
        # without this flag still raises SlideCountMismatch.
        confirm_page_loss=True,
    )
    school.publish_google_slide_page(int(session_id), 0)
    stored = deck.get("pages") if isinstance(deck, dict) else None
    return len(stored) if isinstance(stored, list) else 0


def slide_state_p95_ms(
    rows: list[tuple[float, str, int, float]],
    *,
    after_s: float = 0,
) -> float:
    """Nearest-rank p95 of student and staff ``/state`` samples.

    ``after_s`` drops the opening snapshot. Forwards begin at 20 seconds,
    so the pass line uses the window where the teacher is already moving
    slides and phones already hold a snapshot.

    Args:
        rows: Recorder rows ``(time, kind, status, ms)``.
        after_s: Ignore samples earlier than this many seconds from the first row.
    """
    kinds = {"student_state_build", "student_state_unchanged", "staff_state"}
    timed = [(t, kind, status, ms) for t, kind, status, ms in rows if kind in kinds and status < 500]
    if after_s > 0 and timed:
        start = min(t for t, *_rest in timed) + float(after_s)
        timed = [row for row in timed if row[0] >= start]
    return pct([ms for _t, _kind, _status, ms in timed], 95)


def slide_staff_max_ms(rows: list[tuple[float, str, int, float]]) -> float:
    """Slowest staff ``/state`` sample, including failures.

    Args:
        rows: Recorder rows ``(time, kind, status, ms)``.
    """
    samples = [ms for _t, kind, _status, ms in rows if kind == "staff_state"]
    return max(samples) if samples else 0.0


def slide_reload_peak(
    rows: list[tuple[float, str, int, float]],
    scoped: list[tuple[float, str, str, int, float]] | None = None,
    *,
    window_s: float = 1.0,
    after_s: float = 20,
    count_team_taps: bool = False,
) -> int:
    """Most full ``/state`` builds in one class in the second after a Forward.

    Forwards in the first ``after_s`` seconds are ignored so the opening
    snapshot is not counted as a slide reload. When samples are tagged
    with a session, classes are counted separately.

    A build tagged ``student_state_build_team`` came from a teammate's tap
    postcard (or the tapper's own resync), not from the Forward. Three
    teams tapping in the same second rebuild three teams; that is three
    taps, not one class-wide reload, so those builds are left out unless
    ``count_team_taps`` is set (MCK-441). Any build the Forward itself
    asks for, plus every safety poll in the window, still counts.

    Args:
        rows: Untagged recorder rows, used when ``scoped`` is empty.
        scoped: ``(time, kind, session, status, ms)`` rows.
        window_s: How long after each forward to count builds.
        after_s: Ignore forwards earlier than this many seconds from the first sample.
    """
    peak = 0
    if scoped:
        origin = min(row[0] for row in scoped)
        sessions = {row[2] for row in scoped}
        for session in sessions:
            forwards = [
                row[0]
                for row in scoped
                if row[2] == session
                and row[1] == "slide_forward"
                and row[3] < 400
                and row[0] >= origin + after_s
            ]
            builds = [
                row[0]
                for row in scoped
                if row[2] == session and row[1] == "student_state_build" and row[3] < 500
            ]
            team = [
                row[0]
                for row in scoped
                if not count_team_taps
                and row[2] == session
                and row[1] == "student_state_build_team"
                and row[3] < 500
            ]
            for moment in forwards:
                count = sum(1 for built in builds if moment <= built <= moment + window_s)
                count -= sum(1 for built in team if moment <= built <= moment + window_s)
                if count > peak:
                    peak = count
        return peak
    origin = min((row[0] for row in rows), default=0)
    forwards = [
        t
        for t, kind, status, _ms in rows
        if kind == "slide_forward" and status < 400 and t >= origin + after_s
    ]
    builds = [
        t
        for t, kind, status, _ms in rows
        if kind == "student_state_build" and status < 500
    ]
    for moment in forwards:
        count = sum(1 for built in builds if moment <= built <= moment + window_s)
        if count > peak:
            peak = count
    return peak


def _slide_forward_gate_errors(
    summary: dict[str, Any],
    rows: list[tuple[float, str, int, float]],
    *,
    students_per_class: int,
    classes: int,
    scoped: list[tuple[float, str, str, int, float]] | None = None,
) -> list[str]:
    """Failures for a Forward load. An empty list means the run passed.

    ``/state`` p95 must stay under 800 ms. No staff poll may take longer
    than 4 s. A Forward must not rebuild every phone in that class.

    Args:
        summary: ``summarize`` output. Slide metrics are written onto it.
        rows: Recorder rows.
        students_per_class: Roster size of one class.
        classes: How many classes were driven.
        scoped: Per-session samples for the reload check.
    """
    state_p95_all = slide_state_p95_ms(rows)
    state_p95 = slide_state_p95_ms(rows, after_s=15)
    staff_max = slide_staff_max_ms(rows)
    peak = slide_reload_peak(rows, scoped or [])
    kinds = summary.get("kinds") or {}
    forwards = int((kinds.get("slide_forward") or {}).get("n") or 0)
    staff_errors = int((kinds.get("staff_state") or {}).get("errors_5xx") or 0)
    summary["state_p95_all_ms"] = round(state_p95_all, 1)
    summary["state_p95_ms"] = round(state_p95, 1)
    summary["staff_state_max_ms"] = round(staff_max, 1)
    summary["slide_reload_peak"] = peak
    summary["slide_reload_peak_with_team_taps"] = slide_reload_peak(
        rows, scoped or [], count_team_taps=True
    )
    summary["slide_forwards"] = forwards
    errors: list[str] = []
    if int(summary.get("errors_5xx") or 0) != 0:
        errors.append(f"errors_5xx={summary.get('errors_5xx')}, want 0")
    if staff_errors != 0:
        errors.append(f"staff_state 5xx={staff_errors}, want 0")
    if state_p95 >= 800:
        errors.append(f"state p95 {state_p95:.1f} ms, want < 800")
    if staff_max > 4000:
        errors.append(f"staff poll max {staff_max:.1f} ms, want <= 4000")
    if forwards < int(classes):
        errors.append(f"slide_forwards={forwards}, want at least {classes}")
    if peak >= int(students_per_class):
        errors.append(
            f"slide reload peak {peak}, want < {students_per_class} (no class-wide /state)"
        )
    return errors


def builds_per_tap(builds: int, taps: int) -> float | None:
    """Full ``/state`` builds divided by successful rank-turn taps.

    Args:
        builds: Responses that were not ``unchanged`` and not shed.
        taps: HTTP 200 rank-turn posts.

    Returns:
        The ratio, or ``None`` when there were no successful taps.
    """
    if int(taps) < 1:
        return None
    return int(builds) / int(taps)


def state_rebuild_budget() -> int:
    """Most full ``/state`` builds one tap may cause (MCK-627).

    Phones apply the tap's push (``group_state``, or the tapper's reply)
    and poll ``unchanged``, so only the teacher poll builds. Before
    MCK-627 the whole tapping team rebuilt (team size plus one).

    Returns:
        Hard cap: the teacher poll.
    """
    return 1


def tap_over_budget(builds: int) -> bool:
    """True when a tap rebuilt more states than the teacher poll.

    Args:
        builds: Full ``/state`` responses counted for that tap.
    """
    return int(builds) > state_rebuild_budget()


def _phone_can_place(payload: dict[str, Any] | None, item_id: int) -> bool:
    """True when this student's last full payload says it is their turn.

    Args:
        payload: Last full ``/api/student/state`` body.
        item_id: ``live_session_items.id`` currently open.
    """
    if not isinstance(payload, dict):
        return False
    for pool in ("active_questions", "live_items"):
        for row in payload.get(pool) or []:
            if not isinstance(row, dict):
                continue
            if int(row.get("id") or 0) != int(item_id):
                continue
            turns = (row.get("group_submit") or {}).get("turns") or {}
            return bool(turns.get("can_place"))
    return False


def phone_checkin_model() -> dict[str, float]:
    """Phone check-in pace, read from the client files in this checkout.

    The harness stands in for the phone, so it follows the JS: the safety
    poll, the heartbeat, and (when the client has them) the quiet backoff
    and the beat that a fresh ``/state`` replaces. A checkout without the
    backoff constants gets the old fixed pace.

    Returns:
        Seconds and counts; ``backoff_after`` of 0 means no backoff.
    """
    import re

    def consts(path: Path) -> dict[str, float]:
        text = path.read_text(encoding="utf-8")
        return {
            m.group(1): float(m.group(2))
            for m in re.finditer(r"(?:export const|var) ([A-Z_]+) = ([0-9.]+);", text)
        }

    wire = consts(LMS / "static" / "live_news_wire.js")
    beat = consts(LMS / "static" / "student-live-session.js")
    return {
        "stream_s": wire.get("FALLBACK_POLL_MS", 20000) / 1000,
        "no_stream_s": wire.get("NO_STREAM_POLL_MS", 4000) / 1000,
        "jitter": 0.2 if "QUIET_POLLS_BEFORE_BACKOFF" in wire else 0.0,
        "backoff_after": wire.get("QUIET_POLLS_BEFORE_BACKOFF", 0),
        "growth": wire.get("QUIET_POLL_GROWTH", 1.0),
        "cap_stream_s": wire.get("QUIET_POLL_CAP_STREAM_MS", 20000) / 1000,
        "cap_no_stream_s": wire.get("QUIET_POLL_CAP_NO_STREAM_MS", 4000) / 1000,
        "beat_s": beat.get("HEARTBEAT_MS", 10000) / 1000,
        "beat_skip_s": beat.get("SKIP_BEAT_AFTER_STATE_MS", 0) / 1000,
    }


def phone_poll_gap_s(model: dict[str, float], stream_up: bool, quiet: int) -> float:
    """Seconds until the next safety poll, mirroring ``studentFallbackPollMs``."""
    base = model["stream_s"] if stream_up else model["no_stream_s"]
    cap = model["cap_stream_s"] if stream_up else model["cap_no_stream_s"]
    extra = max(0, quiet - int(model["backoff_after"])) if model["backoff_after"] else 0
    if extra:
        base = min(max(base, cap), round(base * model["growth"] ** extra, 3))
    return base * (1 + random.random() * model["jitter"])


def start_phone_threads(
    base: str,
    fx: dict[str, Any],
    stop_at: float,
    rec: Recorder,
    round_minutes: float,
    call: Any,
    mk: Any,
) -> list[threading.Thread]:
    """Drive one class the way a phone does during a group question.

    Each student holds the SSE stream and fetches ``/state`` on a postcard
    (40 ms debounce, one in flight plus one queued), with a 20 s fallback
    while the stream is open and a 4 s poll while it is not. A heartbeat
    goes out every 10 s unless the previous one is still in flight. Each
    team places one rank item every 3–5 s. The tapping phone clears its
    stamp and fetches ``/state`` again 1.2 s later.

    Args:
        base: Loopback origin.
        fx: One seeded class.
        stop_at: ``time.monotonic`` deadline.
        rec: Shared request log.
        round_minutes: Gap between teacher publishes.
        call: ``run_load`` request helper.
        mk: Session factory.

    Returns:
        Threads the caller starts and joins.
    """
    sid = fx["session_id"]
    state: dict[str, Any] = {"item": -1}

    def student_session(st: dict[str, Any]) -> Any:
        """Session cookie plus the rejoin cookie the heartbeat route requires."""
        sess = mk(st["cookie"])
        rejoin = str(st.get("rejoin") or "")
        if rejoin:
            sess.headers["Cookie"] = f"session={st['cookie']}; lloves_live_rejoin={rejoin}"
        return sess

    teams: dict[int, list[dict[str, Any]]] = {}
    for student in fx["students"]:
        teams.setdefault(int(student.get("team") or 0), []).append(student)

    def fetch_state(sess: Any, st: dict[str, Any]) -> None:
        """One ``/state``. Full builds, unchanged, and shed are separate kinds."""
        params: dict[str, Any] = {}
        if st.get("seq") is not None:
            params["seq"] = st["seq"]
        valve = bool(st.get("swapped")) and time.monotonic() - float(st.get("full_at") or 0) >= PUSH_VALVE_S
        if st.get("stamp") and not valve:
            params["stamp"] = st["stamp"]
            if st.get("parts"):
                params["parts"] = ".".join(st["parts"])
        if valve:
            rec.add("student_valve", 200, 0.0, scope=str(sid))
        prior_ch = str(st.get("prefetch_ch") or "").strip()
        if prior_ch:
            params["prefetch_ch"] = prior_ch
        t0 = time.perf_counter()
        try:
            rv = sess.get(base + "/api/student/state", params=params, timeout=60)
        except Exception:  # noqa: BLE001
            rec.add("student_state_error", 599, (time.perf_counter() - t0) * 1000)
            return
        ms = (time.perf_counter() - t0) * 1000
        if rv.status_code >= 500:
            rec.add("student_state_error", rv.status_code, ms)
            return
        try:
            body = rv.json()
        except Exception:  # noqa: BLE001
            rec.add("student_state_error", rv.status_code, ms)
            return
        if not isinstance(body, dict):
            rec.add("student_state_error", rv.status_code, ms)
            return
        st["news_tip"] = max(int(st.get("news_tip") or 0), int(body.get("news_tip") or 0))
        if body.get("stamp_parts"):
            st["parts"] = str(body["stamp_parts"]).split(".")
        if body.get("unchanged"):
            rec.add("student_state_unchanged", rv.status_code, ms)
            st["quiet"] = int(st.get("quiet", 0)) + 1
            st["state_ok_at"] = time.monotonic()
            return
        if body.get("retry") or body.get("error") == "state unavailable":
            rec.add("student_state_shed", rv.status_code, ms)
            return
        rec.add("student_state_build", rv.status_code, ms, scope=str(sid))
        st["swapped"] = False
        st["full_at"] = time.monotonic()
        st["quiet"] = 0
        st["state_ok_at"] = time.monotonic()
        if st.get("cause") == "team":
            # A teammate's tap (or this phone's own post-tap resync). The
            # Forward did not ask for this build (MCK-441).
            rec.add("student_state_build_team", rv.status_code, ms, scope=str(sid))
        if body.get("state_seq") is not None:
            st["seq"] = body.get("state_seq")
        if body.get("stamp"):
            st["stamp"] = str(body["stamp"])
        new_ch = str(body.get("prefetch_ch") or "").strip()
        if new_ch and new_ch != prior_ch:
            st["prefetch_ch"] = new_ch
            t1 = time.perf_counter()
            try:
                pr = sess.get(base + "/api/student/prefetch-cards", timeout=60)
                rec.add(
                    "student_prefetch_cards",
                    pr.status_code,
                    (time.perf_counter() - t1) * 1000,
                    scope=str(sid),
                )
            except Exception:  # noqa: BLE001
                rec.add(
                    "student_prefetch_cards_error",
                    599,
                    (time.perf_counter() - t1) * 1000,
                    scope=str(sid),
                )
        st["payload"] = body
        _note_change_visible(st, body)

    def _note_change_visible(st: dict[str, Any], body: dict[str, Any]) -> None:
        """Record teacher-tap to phone time once per phone per published item."""
        starts = state.get("publish_started") or {}
        if not starts:
            return
        item_k = max(starts)
        started = starts[item_k]
        seen = st.setdefault("seen_items", set())
        if item_k in seen:
            return
        item_id = int(fx["items"][item_k]["live_item_id"])
        for pool in ("active_questions", "live_items"):
            for row in body.get(pool) or []:
                if isinstance(row, dict) and int(row.get("id") or 0) == item_id:
                    seen.add(item_k)
                    rec.add(
                        "change_visible",
                        200,
                        (time.monotonic() - started) * 1000,
                        scope=str(sid),
                    )
                    return

    def _apply_push(st: dict[str, Any], etype: str, raw: str) -> None:
        """Paint a postcard without /state; one jittered /state on a gap."""
        try:
            body = json.loads(raw)
        except (TypeError, ValueError):
            body = {}
        if etype == "group_state":
            started = (state.get("tap_at") or {}).get(int(st.get("team") or 0))
            if started:
                rec.add("push_to_screen", 200, (time.monotonic() - started) * 1000, scope=str(sid))
            ok = swap_stamp_part(st, 1, body.get("stamp_group"))
        else:
            ok = swap_stamp_part(st, 0, body.get("stamp_class"))
        if not ok and not st.get("want"):
            rec.add("student_push_gap", 200, 0.0, scope=str(sid))
            st["want"] = True
            st["want_at"] = time.monotonic() + 0.04

    def phone_stream(st: dict[str, Any]) -> None:
        """Hold SSE and arm a debounced ``/state`` on each light postcard."""
        sess = student_session(st)
        last = None
        while time.monotonic() < stop_at:
            st["stream_up"] = False
            t0 = time.perf_counter()
            headers = {"Last-Event-ID": last} if last else {}
            try:
                with sess.get(
                    base + f"/api/live/session/{sid}/events",
                    stream=True,
                    timeout=(10, 40),
                    headers=headers,
                ) as rv:
                    rec.add(
                        "sse_first_byte",
                        rv.status_code,
                        (time.perf_counter() - t0) * 1000,
                    )
                    if rv.status_code != 200:
                        time.sleep(1)
                        continue
                    st["stream_up"] = True
                    etype = ""
                    data = ""
                    for line in rv.iter_lines(decode_unicode=True):
                        if time.monotonic() >= stop_at:
                            break
                        if line is None:
                            continue
                        if line == "":
                            # A slide postcard is the image only. A light
                            # event still asks for /state. Parsing has to
                            # stay inside this loop; a handler after the
                            # read never sees the event, and every phone
                            # then falls back together.
                            if etype in _SNAPSHOT_KINDS and last and int(last) <= int(st.get("news_tip") or 0):
                                pass  # MCK-627: a replay this phone's /state holds
                            elif etype == "google_slide" and data:
                                _fetch_slide_image(sess, data)
                            elif etype in ("group_state", "results_view", "surface_show"):
                                _apply_push(st, etype, data)
                            elif etype == "hello" and '"resync": 1' in data.replace('"resync":1', '"resync": 1'):
                                st["want"] = True
                                st["want_at"] = time.monotonic() + 0.04
                            elif etype in _PHONE_LIGHT:
                                if etype != "response_landed" or not _group_postcard(data):
                                    st["want_class"] = True
                                if not st.get("want"):
                                    st["want"] = True
                                    st["want_at"] = time.monotonic() + 0.04
                            etype = ""
                            data = ""
                            continue
                        if line.startswith("id:"):
                            last = line[3:].strip()
                        elif line.startswith("event:"):
                            etype = line[6:].strip()
                        elif line.startswith("data:"):
                            data += line[5:].strip()
            except Exception:  # noqa: BLE001
                rec.add("sse_first_byte", 599, (time.perf_counter() - t0) * 1000)
                time.sleep(1)
            st["stream_up"] = False
            time.sleep(1)

    def phone_state(st: dict[str, Any]) -> None:
        """Debounced ``/state``, the safety poll, the post-tap resync, heartbeats."""
        sess = student_session(st)
        # Spread the safety poll across the interval. A 0–1 s offset
        # keeps every phone in one second, so a Forward that lands there
        # looks like a class-wide /state even when the postcard did not
        # ask for one.
        pace = phone_checkin_model()
        adaptive = bool(pace["backoff_after"])
        next_fallback = time.monotonic() + random.uniform(0, pace["stream_s"])
        next_hb = time.monotonic() + random.random() * 2
        hb_out = False
        fetch_state(sess, st)
        while time.monotonic() < stop_at:
            now = time.monotonic()
            do = False
            if st.get("resync_at") and now >= float(st["resync_at"]):
                st["resync_at"] = 0
                st["stamp"] = ""
                st["cause"] = "team"
                do = True
            elif st.get("want") and now >= float(st.get("want_at") or 0):
                st["want"] = False
                st["cause"] = "class" if st.pop("want_class", False) else "team"
                do = True
            elif now >= next_fallback:
                if not adaptive:
                    next_fallback = now + (20 if st.get("stream_up") else 4)
                st["cause"] = "fallback"
                do = True
            if do:
                if adaptive and st["cause"] in ("class", "team"):
                    st["quiet"] = 0
                fetch_state(sess, st)
                if st.get("want"):
                    st["want"] = False
                    st["cause"] = "class" if st.pop("want_class", False) else "team"
                    st["quiet"] = 0
                    fetch_state(sess, st)
                st["cause"] = ""
                if adaptive:
                    next_fallback = time.monotonic() + phone_poll_gap_s(
                        pace, bool(st.get("stream_up")), int(st.get("quiet", 0))
                    )
            if now >= next_hb and not hb_out:
                next_hb = now + pace["beat_s"]
                if pace["beat_skip_s"] and now - float(st.get("state_ok_at", 0)) < pace["beat_skip_s"]:
                    # A /state landed inside the window. It refreshed presence.
                    time.sleep(0.02)
                    continue
                hb_out = True

                def beat(flag: dict[str, bool] = {"on": True}) -> None:
                    """One heartbeat. A slow beat blocks the next one."""
                    del flag
                    try:
                        call(sess, "heartbeat", "POST", "/api/student/heartbeat", json={})
                    finally:
                        nonlocal hb_out
                        hb_out = False

                threading.Thread(target=beat, daemon=True).start()
            time.sleep(0.02)

    def team_tap(members: list[dict[str, Any]], team_index: int) -> None:
        """One tap every 3–5 s for this team, on the open rank or MC item."""
        seen_mc: set[int] = set()
        cursor = 0
        while time.monotonic() < stop_at:
            k = int(state["item"])
            if k < 0 or k >= len(fx["items"]):
                time.sleep(0.2)
                continue
            item = fx["items"][k]
            if item.get("kind") == "mc":
                if team_index in seen_mc:
                    time.sleep(0.4)
                    continue
                member = members[0]
                sess = student_session(member)
                rv = call(
                    sess,
                    "group_pick",
                    "POST",
                    f"/api/student/live-items/{item['live_item_id']}/group-pick",
                    json={"choice": item.get("choice") or "Graph"},
                )
                if rv is not None and rv.status_code == 200:
                    seen_mc.add(team_index)
                    call(
                        sess,
                        "group_submit",
                        "POST",
                        f"/api/student/live-items/{item['live_item_id']}/group-submit",
                        json={
                            "choice": item.get("choice") or "Graph",
                            "why": "It matches the graph.",
                        },
                    )
                else:
                    time.sleep(1)
                continue
            time.sleep(random.uniform(3, 5))
            if time.monotonic() >= stop_at:
                break
            chosen = None
            for member in members:
                if _phone_can_place(member.get("payload"), int(item["live_item_id"])):
                    chosen = member
                    break
            if chosen is None:
                chosen = members[cursor % len(members)]
                cursor += 1
            opt = random.choice(item["options"])
            state.setdefault("tap_at", {})[team_index] = time.monotonic()
            rv = call(
                student_session(chosen),
                "rank_turn",
                "POST",
                f"/api/student/live-items/{item['live_item_id']}/rank-turn",
                json={"option_id": opt},
            )
            if rv is not None and rv.status_code == 200:
                # MCK-627: the reply carries the team's stamp part; a phone
                # that holds the part it replaces needs no resync.
                try:
                    reply = rv.json()
                except ValueError:
                    reply = {}
                if not swap_stamp_part(chosen, 1, reply.get("stamp_group")):
                    chosen["resync_at"] = time.monotonic() + 1.2

    def _fetch_slide_image(sess: Any, raw: str) -> None:
        """GET one shared slide image. A slide postcard does not fetch ``/state``."""
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            return
        if not isinstance(payload, dict):
            return
        url = str(payload.get("image_url") or "")
        if not url.startswith("/api/classes/") or "/live-question-images/" not in url:
            return
        call(sess, "slide_image", "GET", url)

    def teacher() -> None:
        """Publish the next item, close the previous one, and time the course page."""
        sess = mk(fx["staff_cookie"])
        next_round = time.monotonic()
        next_slide = time.monotonic() + 20
        slide_index = 0
        slide_count = int(fx.get("slide_count") or 0)
        page = 1
        while time.monotonic() < stop_at:
            call(sess, "staff_state", "GET", f"/api/live-sessions/{sid}/state")
            ticks = state.setdefault("ticks", 0)
            state["ticks"] = ticks + 1
            if ticks % 15 == 0:
                call(sess, "staff_class_page", "GET", f"/staff/class/{fx['class_id']}")
            if time.monotonic() >= next_round and state["item"] + 1 < len(fx["items"]):
                page += 1
                current = int(state["item"])
                if current >= 0:
                    call(
                        sess,
                        "close_item",
                        "POST",
                        f"/api/live-sessions/{sid}/items/{fx['items'][current]['live_item_id']}/close",
                    )
                call(
                    sess,
                    "teacher_state",
                    "POST",
                    f"/api/live-sessions/{sid}/teacher-state",
                    json={
                        "live_module": "M1",
                        "live_slot": "C2",
                        "stage": "round",
                        "page_id": f"round_{page}",
                    },
                )
                k = current + 1
                state.setdefault("publish_started", {})[k] = time.monotonic()
                call(
                    sess,
                    "publish",
                    "POST",
                    f"/api/live-sessions/{sid}/items/{fx['items'][k]['live_item_id']}/publish",
                    json={"publish_mode": "group_submit"},
                )
                call(sess, "static_js", "GET", "/static/student-portal.js")
                call(sess, "static_svg", "GET", "/static/mood/good.svg")
                state["item"] = k
                next_round = time.monotonic() + round_minutes * 60
            if slide_count > 1 and time.monotonic() >= next_slide:
                slide_index = (slide_index + 1) % slide_count
                call(
                    sess,
                    "slide_forward",
                    "POST",
                    f"/api/live-sessions/{sid}/google-slides/current",
                    json={"index": slide_index},
                    scope=str(sid),
                )
                next_slide = time.monotonic() + 10
            time.sleep(2)

    def static_sampler() -> None:
        """Keep a static-file sample in flight through the round, not only at publish."""
        sess = mk(fx["staff_cookie"])
        while time.monotonic() < stop_at:
            call(sess, "static_js", "GET", "/static/student-portal.js")
            call(sess, "static_svg", "GET", "/static/mood/good.svg")
            time.sleep(5)

    threads = [
        threading.Thread(target=teacher, daemon=True),
        threading.Thread(target=static_sampler, daemon=True),
    ]
    for student in fx["students"]:
        threads.append(threading.Thread(target=phone_stream, args=(student,), daemon=True))
        threads.append(threading.Thread(target=phone_state, args=(student,), daemon=True))
    for index, members in teams.items():
        threads.append(
            threading.Thread(target=team_tap, args=(members, index), daemon=True)
        )
    return threads


def run_load(
    base: str,
    fixtures: list[dict[str, Any]],
    minutes: float,
    round_minutes: float,
    rec: Recorder,
    *,
    phone: bool = False,
) -> None:
    """Drive every class at once against one local gunicorn.

    Args:
        base: Loopback origin, always ``http://127.0.0.1:<port>``.
        fixtures: One seed dict per concurrent class.
        minutes: How long the clients run.
        round_minutes: Gap between teacher publishes.
        rec: Shared request log.
        phone: When true, students follow postcard ``/state`` fetches and
            one tap per team instead of the fixed 4 s poll. The default
            path is the deploy smoke.
    """
    import requests  # noqa: PLC0415

    stop = time.monotonic() + minutes * 60

    def call(sess: Any, kind: str, method: str, url: str, scope: str = "", **kw: Any) -> Any:
        t0 = time.perf_counter()
        try:
            rv = sess.request(method, base + url, timeout=60, **kw)
            rec.add(kind, rv.status_code, (time.perf_counter() - t0) * 1000, scope=scope)
            return rv
        except Exception:  # noqa: BLE001
            rec.add(kind, 599, (time.perf_counter() - t0) * 1000, scope=scope)
            time.sleep(1)
            return None

    def mk(cookie: str) -> Any:
        s = requests.Session()
        s.headers["Cookie"] = f"session={cookie}"
        return s

    def drive(fx: dict[str, Any]) -> list[threading.Thread]:
        """Start one class's teacher and students. ``fx`` is bound per call."""
        if phone:
            return start_phone_threads(
                base, fx, stop, rec, round_minutes, call, mk
            )
        sid = fx["session_id"]
        state: dict[str, Any] = {"item": -1}

        def student_poll(st: dict[str, Any]) -> None:
            s = mk(st["cookie"])
            time.sleep(random.random() * 4)
            n = 0
            while time.monotonic() < stop:
                call(s, "student_state", "GET", "/api/student/state")
                if n % 5 == 0:
                    call(s, "board_mine", "GET", "/api/student/board/mine")
                if n % 15 == 0:
                    call(s, "student_home", "GET", "/student/home")
                n += 1
                time.sleep(4)

        def student_sse(st: dict[str, Any]) -> None:
            s = mk(st["cookie"])
            last = None
            while time.monotonic() < stop:
                t0 = time.perf_counter()
                hdr = {"Last-Event-ID": last} if last else {}
                try:
                    with s.get(
                        base + f"/api/live/session/{sid}/events",
                        stream=True,
                        timeout=60,
                        headers=hdr,
                    ) as rv:
                        first = None
                        busy = False
                        for line in rv.iter_lines(decode_unicode=True):
                            if first is None:
                                first = (time.perf_counter() - t0) * 1000
                            if line.startswith("id:"):
                                last = line[3:].strip()
                            if '"busy"' in line:
                                busy = True
                            if time.monotonic() >= stop:
                                break
                        rec.add("sse_busy" if busy else "sse_first_byte", rv.status_code, first or 0.0)
                        if busy:
                            time.sleep(20)
                except Exception:  # noqa: BLE001
                    rec.add("sse_first_byte", 599, (time.perf_counter() - t0) * 1000)
                    time.sleep(1)
                time.sleep(1)

        def student_rank(st: dict[str, Any]) -> None:
            s = mk(st["cookie"])
            seen = -1
            while time.monotonic() < stop:
                k = state["item"]
                if k >= 0 and k != seen:
                    item = fx["items"][k]
                    for _ in range(12):
                        if time.monotonic() >= stop:
                            break
                        opt = random.choice(item["options"])
                        rv = call(
                            s,
                            "rank_turn",
                            "POST",
                            f"/api/student/live-items/{item['live_item_id']}/rank-turn",
                            json={"option_id": opt},
                        )
                        time.sleep(random.uniform(2, 6))
                        if rv is not None and rv.status_code == 200:
                            body = rv.json().get("group_submit") or {}
                            if (body.get("turns") or {}).get("done"):
                                break
                    seen = k
                time.sleep(1)

        def teacher() -> None:
            s = mk(fx["staff_cookie"])
            mc = fx.get("group_mc") if isinstance(fx.get("group_mc"), dict) else None
            if mc:
                call(
                    s,
                    "publish",
                    "POST",
                    f"/api/live-sessions/{sid}/items/{mc['live_item_id']}/publish",
                    json={"publish_mode": "group_submit"},
                )
                caller = mk(fx["students"][0]["cookie"])
                call(
                    caller,
                    "group_pick",
                    "POST",
                    f"/api/student/live-items/{mc['live_item_id']}/group-pick",
                    json={"choice": mc.get("choice") or "Graph"},
                )
                call(
                    s,
                    "close",
                    "POST",
                    f"/api/live-sessions/{sid}/items/{mc['live_item_id']}/close",
                )
            board_id = int(fx.get("whiteboard_id") or 0)
            if board_id:
                call(
                    s,
                    "publish",
                    "POST",
                    f"/api/live-sessions/{sid}/items/{board_id}/publish",
                    json={"publish_mode": "group_shared"},
                )
                gallery = call(
                    s,
                    "board_gallery",
                    "GET",
                    f"/api/live-sessions/{sid}/whiteboard-gallery",
                )
                run_key = ""
                if gallery is not None and gallery.status_code == 200:
                    run_key = str((gallery.json() or {}).get("run_key") or "")
                drawer = mk(fx["students"][0]["cookie"])
                call(
                    drawer,
                    "board_draw",
                    "POST",
                    "/api/student/canvas-presence",
                    json={
                        "x": 0.2,
                        "y": 0.3,
                        "points": [[0.2, 0.3], [0.4, 0.5]],
                        "stroke_id": "load-pen",
                        "ended": True,
                        "run_key": run_key,
                    },
                )
                call(
                    s,
                    "board_clear",
                    "POST",
                    f"/api/live-sessions/{sid}/whiteboard-gallery/team:0/clear",
                )
                call(
                    s,
                    "board_show",
                    "POST",
                    f"/api/live-sessions/{sid}/whiteboard-gallery/team:0/show",
                )
            next_round = time.monotonic()
            page = 1
            while time.monotonic() < stop:
                call(s, "staff_state", "GET", f"/api/live-sessions/{sid}/state")
                ticks = state.setdefault("ticks", 0)
                state["ticks"] = ticks + 1
                if ticks % 15 == 0:
                    call(s, "staff_class_page", "GET", f"/staff/class/{fx['class_id']}")
                if time.monotonic() >= next_round and state["item"] + 1 < len(fx["items"]):
                    page += 1
                    call(
                        s,
                        "teacher_state",
                        "POST",
                        f"/api/live-sessions/{sid}/teacher-state",
                        json={
                            "live_module": "M1",
                            "live_slot": "C2",
                            "stage": "round",
                            "page_id": f"round_{page}",
                        },
                    )
                    k = state["item"] + 1
                    call(
                        s,
                        "publish",
                        "POST",
                        f"/api/live-sessions/{sid}/items/{fx['items'][k]['live_item_id']}/publish",
                        json={"publish_mode": "group_submit"},
                    )
                    state["item"] = k
                    next_round = time.monotonic() + round_minutes * 60
                if ticks % 30 == 15:
                    # Mid-class deck edit (teacher adds a question), about once a
                    # minute. Bumps class_deck_revision, which every worker sees.
                    edits = state.setdefault("edits", 0)
                    state["edits"] = edits + 1
                    call(
                        s,
                        "add_question",
                        "POST",
                        f"/api/staff/class/{fx['class_id']}/live-lessons/M1/C2/add-question",
                        json={
                            "page_number": 6,
                            "stage": "round",
                            "type": "rank",
                            "text": f"Extra rank {edits}",
                            "options": ["w", "x", "y", "z"],
                        },
                    )
                time.sleep(2)

        threads = [threading.Thread(target=teacher, daemon=True)]
        for st in fx["students"]:
            for fn in (student_poll, student_sse, student_rank):
                threads.append(threading.Thread(target=fn, args=(st,), daemon=True))
        return threads

    threads: list[threading.Thread] = []
    for fx in fixtures:
        threads.extend(drive(fx))
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=max(1.0, stop - time.monotonic() + 90))


# --------------------------------------------------------------------------- sampler
def sampler(
    master_pid: int,
    out: Path,
    stop_evt: threading.Event,
    info: dict[str, Any],
    expected_workers: int,
) -> None:
    """Sample RSS and count a worker pid that appears after the full set is up.

    A worker that forks during boot is not a restart. Once ``expected_workers``
    children have been seen together, a new pid is a replacement.

    Args:
        master_pid: gunicorn master.
        out: Directory for ``samples.csv``.
        stop_evt: Set when the load clients finish.
        info: Mutated with ``restarts``, ``max_total_mb``, and ``max_workers``.
        expected_workers: gunicorn ``--workers`` count.
    """
    import psutil  # noqa: PLC0415

    master = psutil.Process(master_pid)
    seen: set[int] = set()
    armed = False
    with (out / "samples.csv").open("w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["t", "pid", "rss_mb", "total_mb"])
        while not stop_evt.is_set():
            try:
                kids = master.children()
                procs = [master, *kids]
                rss = {p.pid: p.memory_info().rss / 1e6 for p in procs}
            except psutil.Error:
                break
            total = sum(rss.values())
            now = time.time()
            for pid, mb in rss.items():
                w.writerow([f"{now:.0f}", pid, f"{mb:.1f}", f"{total:.1f}"])
            fh.flush()
            pids = {p.pid for p in kids}
            info["max_workers"] = max(int(info.get("max_workers", 0)), len(pids))
            if not armed:
                if len(pids) >= expected_workers:
                    seen = set(pids)
                    armed = True
            else:
                info["restarts"] += len(pids - seen)
                seen |= pids
            info["max_total_mb"] = max(info["max_total_mb"], total)
            stop_evt.wait(15)


# --------------------------------------------------------------------------- summary
def pct(vals: list[float], p: float) -> float:
    if not vals:
        return 0.0
    vals = sorted(vals)
    return vals[min(len(vals) - 1, int(round(p / 100 * (len(vals) - 1))))]


def summarize(
    out: Path,
    rec: Recorder,
    info: dict[str, Any],
    minutes: float,
    server_log: Path,
    meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    by: dict[str, list[tuple[int, float]]] = {}
    for _, kind, status, ms in rec.rows:
        by.setdefault(kind, []).append((status, ms))
    kinds = {}
    for kind, vals in sorted(by.items()):
        ms = [m for s, m in vals if s < 500]
        kinds[kind] = {
            "n": len(vals),
            "p50_ms": round(pct(ms, 50), 1),
            "p95_ms": round(pct(ms, 95), 1),
            "max_ms": round(max(ms) if ms else 0, 1),
            "errors_5xx": sum(1 for s, _ in vals if s >= 500),
            "status": {str(s): sum(1 for x, _ in vals if x == s) for s in sorted({x for x, _ in vals})},
        }
    http = [m for _, k, s, m in rec.rows if not k.startswith("sse") and s < 500]
    # RSS: per-pid first/last 10 min medians.
    rows = list(csv.DictReader((out / "samples.csv").open()))
    per: dict[str, list[tuple[float, float]]] = {}
    for r in rows:
        per.setdefault(r["pid"], []).append((float(r["t"]), float(r["rss_mb"])))
    growth = {}
    for pid, pts in per.items():
        if len(pts) < 8:
            continue
        t0 = pts[0][0]
        early = [m for t, m in pts if 300 <= t - t0 <= 900] or [pts[0][1]]
        late = [m for t, m in pts if t - t0 >= (pts[-1][0] - t0) - 600]
        growth[pid] = {
            "start_mb": round(pts[0][1], 1),
            "early_median_mb": round(statistics.median(early), 1),
            "late_median_mb": round(statistics.median(late), 1),
            "max_mb": round(max(m for _, m in pts), 1),
            "growth_mb_per_hour": round(
                (statistics.median(late) - statistics.median(early))
                / max(1e-6, ((pts[-1][0] - t0) - 600) / 3600 - 0.1)
                if len(pts) > 40 else 0.0,
                1,
            ),
        }
    log = server_log.read_text(errors="replace") if server_log.exists() else ""
    summary = {
        "minutes": minutes,
        "requests": len(rec.rows),
        "http_p50_ms": round(pct(http, 50), 1),
        "http_p95_ms": round(pct(http, 95), 1),
        "errors_5xx": sum(1 for _, _, s, _ in rec.rows if s >= 500),
        "worker_restarts": info["restarts"],
        "log_worker_timeouts": log.count("WORKER TIMEOUT"),
        "log_autorestarts": log.count("Autorestarting worker"),
        "log_oom_or_sigkill": log.count("SIGKILL") + log.count("Out of memory"),
        "max_total_rss_mb": round(info["max_total_mb"], 1),
        "over_1gb": info["max_total_mb"] > 1024,
        "max_workers": int(info.get("max_workers", 0)),
        "kinds": kinds,
        "rss": growth,
    }
    if "student_state_build" in kinds or "static_js" in kinds:
        builds = int(kinds.get("student_state_build", {}).get("n") or 0)
        taps = int((kinds.get("rank_turn", {}).get("status") or {}).get("200") or 0)
        ratio = builds_per_tap(builds, taps)
        static_ms = [
            m
            for _, kind, status, m in rec.rows
            if kind in {"static_js", "static_svg"} and status < 500
        ]
        summary["state_builds"] = builds
        summary["rank_taps_200"] = taps
        summary["builds_per_tap"] = None if ratio is None else round(ratio, 2)
        summary["state_unchanged"] = int(kinds.get("student_state_unchanged", {}).get("n") or 0)
        summary["state_shed"] = int(kinds.get("student_state_shed", {}).get("n") or 0)
        summary["static_p95_ms"] = round(pct(static_ms, 95), 1)
        summary["staff_class_p95_ms"] = (kinds.get("staff_class_page") or {}).get("p95_ms", 0)
        summary["group_pick_200"] = int((kinds.get("group_pick", {}).get("status") or {}).get("200") or 0)
        # MCK-627: full builds per student or teacher action, and how often
        # each phone talks to the server.
        actions = taps + summary["group_pick_200"] + sum(
            int((kinds.get(k, {}).get("status") or {}).get("200") or 0)
            for k in ("publish", "close_item", "teacher_state")
        )
        summary["builds_per_interaction"] = None if not actions else round(builds / actions, 2)
        summary["valve_builds"] = int(kinds.get("student_valve", {}).get("n") or 0)
        summary["group_state_applied"] = int(kinds.get("push_to_screen", {}).get("n") or 0)
        students = int((meta or {}).get("students_total") or 0)
        phone_kinds = {k for k in kinds if k.startswith(("student_", "sse", "heartbeat", "rank_turn", "group_"))}
        phone_reqs = sum(int(kinds[k]["n"]) for k in phone_kinds)
        if students and minutes:
            summary["req_per_phone_min"] = round(phone_reqs / students / float(minutes), 2)
    if meta:
        summary.update(meta)
    (out / "summary.json").write_text(json.dumps(summary, indent=2))
    md = [f"# load_class.py — {minutes:g} min", "", "| metric | value |", "|---|---|"]
    for key in (
        "classes",
        "students_per_class",
        "students_total",
        "requests",
        "http_p50_ms",
        "http_p95_ms",
        "errors_5xx",
        "worker_restarts",
        "log_worker_timeouts",
        "log_autorestarts",
        "max_workers",
        "max_total_rss_mb",
        "over_1gb",
        "state_builds",
        "rank_taps_200",
        "builds_per_tap",
        "state_unchanged",
        "state_shed",
        "static_p95_ms",
        "staff_class_p95_ms",
        "group_pick_200",
        "builds_per_interaction",
        "req_per_phone_min",
        "valve_builds",
        "group_state_applied",
        "cpu_quota",
        "code_root",
    ):
        if key in summary:
            md.append(f"| {key} | {summary[key]} |")
    md += ["", "| kind | n | p50 ms | p95 ms | max ms | 5xx |", "|---|---|---|---|---|---|"]
    for k, v in kinds.items():
        md.append(f"| {k} | {v['n']} | {v['p50_ms']} | {v['p95_ms']} | {v['max_ms']} | {v['errors_5xx']} |")
    md += ["", "| pid | start MB | 5–15 min MB | last 10 min MB | max MB | MB/h |", "|---|---|---|---|---|---|"]
    for pid, g in growth.items():
        md.append(f"| {pid} | {g['start_mb']} | {g['early_median_mb']} | {g['late_median_mb']} | {g['max_mb']} | {g['growth_mb_per_hour']} |")
    (out / "summary.md").write_text("\n".join(md) + "\n")
    return summary


def _budget_attach_slide_deck(school: Any, fx: dict[str, Any], pages: int = 22) -> None:
    """Attach a small deck before the tap budget.

    Every page is the same tiny PNG, so the image store keeps one file.
    The course still has ``pages`` rows. Names and codes are not logged.

    Args:
        school: ``SchoolDB``.
        fx: Retained class fixture.
        pages: Page rows to store.
    """
    import fitz

    document = fitz.open()
    try:
        document.new_page(width=32, height=18)
        png = document[0].get_pixmap(alpha=False).tobytes("png")
    finally:
        document.close()
    school.import_google_slides_pages(
        int(fx["session_id"]),
        presentation_id="LoadBudgetDeck",
        page_pngs=[png] * int(pages),
        default_published=False,
        title="Load deck",
        # Class start freezes the lesson page list. This harness is the
        # teacher's confirm so the budget can attach its synthetic deck.
        confirm_page_loss=True,
    )


def _budget_state_p95_ms(fx: dict[str, Any]) -> float:
    """Full ``/state`` nearest-rank p95, in milliseconds.

    Args:
        fx: Retained class fixture with student clients and a staff client.
    """
    samples: list[float] = []
    for student in fx["students"]:
        started = time.perf_counter()
        rv = student["client"].get("/api/student/state")
        samples.append((time.perf_counter() - started) * 1000)
        if int(rv.status_code) != 200:
            samples.append(10_000.0)
    started = time.perf_counter()
    staff = fx["staff_client"].get(f"/api/live-sessions/{fx['session_id']}/state")
    samples.append((time.perf_counter() - started) * 1000)
    if int(staff.status_code) != 200:
        samples.append(10_000.0)
    ordered = sorted(samples)
    if not ordered:
        return 0.0
    index = min(len(ordered) - 1, max(0, ((len(ordered) * 95 + 99) // 100) - 1))
    return float(ordered[index])


def _budget_track_http(
    student: dict[str, Any], *, kind: str, status: int, nbytes: int
) -> None:
    """Accumulate per-seat HTTP counters for budget reports."""
    student[f"{kind}_requests"] = int(student.get(f"{kind}_requests") or 0) + 1
    student[f"{kind}_bytes"] = int(student.get(f"{kind}_bytes") or 0) + int(nbytes)


def _budget_maybe_prefetch(student: dict[str, Any], body: dict[str, Any]) -> None:
    """GET ``/api/student/prefetch-cards`` when ``prefetch_ch`` moves (real phones)."""
    prior = str(student.get("prefetch_ch") or "").strip()
    new_ch = str(body.get("prefetch_ch") or "").strip()
    if not new_ch or new_ch == prior:
        return
    student["prefetch_ch"] = new_ch
    rv = student["client"].get("/api/student/prefetch-cards")
    _budget_track_http(student, kind="prefetch", status=int(rv.status_code), nbytes=len(rv.get_data() or b""))


def _budget_student_poll(student: dict[str, Any]) -> int:
    """One ``/state`` poll plus prefetch when the channel changes.

    Returns:
        ``1`` when the poll rebuilt, else ``0``.
    """
    query: dict[str, Any] = {}
    if student.get("seq") is not None:
        query["seq"] = student["seq"]
    if student.get("stamp"):
        query["stamp"] = student["stamp"]
        if student.get("parts"):
            query["parts"] = ".".join(student["parts"])
    prior_ch = str(student.get("prefetch_ch") or "").strip()
    if prior_ch:
        query["prefetch_ch"] = prior_ch
    rv = student["client"].get("/api/student/state", query_string=query)
    body = rv.get_json(silent=True) or {}
    _budget_track_http(
        student, kind="state", status=int(rv.status_code), nbytes=len(rv.get_data() or b"")
    )
    if body.get("state_seq") is not None:
        student["seq"] = body.get("state_seq")
    if body.get("stamp"):
        student["stamp"] = str(body["stamp"])
    if not body.get("unchanged"):
        student["parts"] = str(body.get("stamp_parts") or "").split(".") if body.get("stamp_parts") else None
        student["news_id"] = int(body.get("news_tip") or 0)
    _budget_maybe_prefetch(student, body)
    student["payload"] = body
    return 0 if body.get("unchanged") else 1


def _budget_apply_pushes(student: dict[str, Any], sid: int) -> None:
    """Read this phone's postcards since its last /state and swap stamp parts.

    The test app holds a stream for 0.2 s, so one GET returns the resume.
    A gap leaves the parts alone, and the next poll rebuilds.
    """
    if not student.get("parts"):
        return
    rv = student["client"].get(
        f"/api/live/session/{sid}/events",
        headers={"Last-Event-ID": str(int(student.get("news_id") or 0))},
    )
    for frame in rv.get_data(as_text=True).split("\n\n"):
        etype, news_id, data = "", 0, ""
        for line in frame.splitlines():
            if line.startswith("id:"):
                news_id = int(line[3:].strip() or 0)
            elif line.startswith("event:"):
                etype = line[6:].strip()
            elif line.startswith("data:"):
                data += line[5:].strip()
        if not news_id or etype not in ("group_state", "results_view", "surface_show"):
            continue
        student["news_id"] = max(int(student.get("news_id") or 0), news_id)
        try:
            body = json.loads(data)
        except ValueError:
            continue
        if etype == "group_state":
            swap_stamp_part(student, 1, body.get("stamp_group"))
        else:
            swap_stamp_part(student, 0, body.get("stamp_class"))


def _budget_warmup(fx: dict[str, Any]) -> None:
    """Store each phone's seq, stamp, and prefetch channel like a real poll.

    Args:
        fx: One retained class fixture.
    """
    for student in fx["students"]:
        _budget_student_poll(student)


def _budget_rebuilds(fx: dict[str, Any]) -> int:
    """Count student polls that rebuilt, plus the teacher poll.

    Args:
        fx: One retained class fixture with seq and stamp stored.
    """
    for student in fx["students"]:
        _budget_apply_pushes(student, fx["session_id"])
    builds = sum(_budget_student_poll(student) for student in fx["students"])
    fx["staff_client"].get(f"/api/live-sessions/{fx['session_id']}/state")
    return builds + 1


def _budget_per_seat_http(fx: dict[str, Any]) -> dict[str, float]:
    """Average student ``/state`` and prefetch traffic per joined seat."""
    students = fx.get("students") or []
    n = max(1, len(students))
    state_req = sum(int(row.get("state_requests") or 0) for row in students)
    prefetch_req = sum(int(row.get("prefetch_requests") or 0) for row in students)
    state_bytes = sum(int(row.get("state_bytes") or 0) for row in students)
    prefetch_bytes = sum(int(row.get("prefetch_bytes") or 0) for row in students)
    total_req = state_req + prefetch_req
    total_bytes = state_bytes + prefetch_bytes
    return {
        "per_seat_state_requests": round(state_req / n, 2),
        "per_seat_prefetch_requests": round(prefetch_req / n, 2),
        "per_seat_requests": round(total_req / n, 2),
        "per_seat_state_bytes": round(state_bytes / n, 1),
        "per_seat_prefetch_bytes": round(prefetch_bytes / n, 1),
        "per_seat_bytes": round(total_bytes / n, 1),
    }


def _budget_reset_phone_http(fx: dict[str, Any]) -> None:
    """Clear per-seat HTTP counters before a measured segment."""
    for student in fx.get("students") or []:
        for key in (
            "state_requests",
            "prefetch_requests",
            "state_bytes",
            "prefetch_bytes",
        ):
            student.pop(key, None)


def _budget_publish_close_cycle_traffic(
    fx: dict[str, Any], item: dict[str, Any]
) -> dict[str, float]:
    """Measure one publish plus close for each phone (state + prefetch)."""
    _budget_reset_phone_http(fx)
    _budget_warmup(fx)
    _budget_publish(fx, item)
    for student in fx["students"]:
        _budget_student_poll(student)
    _budget_close(fx, item)
    for student in fx["students"]:
        _budget_student_poll(student)
    return _budget_per_seat_http(fx)


def _budget_show_prepared_page(school: Any, fx: dict[str, Any]) -> None:
    """Open the teacher on the page the prepared questions already use.

    Students build a take-turns card only for the page on screen. The
    seed adds questions on a later page than the opening rail page.
    Rewriting those rows would make the next tap stamp every placement
    and rebuild every phone, so the rail moves instead.

    Args:
        school: Open school database.
        fx: One retained class fixture.
    """
    session_id = int(fx["session_id"])
    wanted: int | None = None
    for item in fx["items"]:
        row = school.get_live_session_item(
            session_id, int(item["live_item_id"]), sync="skip"
        )
        raw = row.get("page_number")
        if raw in (None, ""):
            continue
        try:
            wanted = int(raw)
        except (TypeError, ValueError):
            continue
        break
    if wanted is None or school._current_student_page_number(session_id) == wanted:
        return
    meta = school.live_class_metadata_for_session(session_id)
    teacher = school.live_session_teacher_state_payload(session_id)
    match: dict[str, Any] | None = None
    for page in meta.get("pages") or []:
        if not isinstance(page, dict) or not str(page.get("id") or "").strip():
            continue
        raw = page.get("page_number")
        try:
            number = int(raw) if raw not in (None, "") else None
        except (TypeError, ValueError):
            number = None
        if number == wanted:
            match = page
            break
    if match is None:
        return
    fx["staff_client"].post(
        f"/api/live-sessions/{session_id}/teacher-state",
        json={
            "live_module": teacher.get("live_module"),
            "live_slot": teacher.get("live_slot"),
            "stage": str(match.get("stage") or teacher.get("stage") or ""),
            "page_id": str(match["id"]),
        },
    )


# Push-to-visible budget. The postcard card is the question on screen.
# Full ``/state`` is not on this path. 300 ms covers the write, the wake,
# and the 40 ms client debounce with room for a slow CI runner.
PUSH_TO_VISIBLE_MS = 300
CLIENT_DEBOUNCE_MS = 40
_CARD_SECRET_KEYS = frozenset(
    {
        "correct_answer",
        "correct_index",
        "rank_key",
        "key",
        "name",
        "email",
        "codename",
    }
)


def _card_secret_key(node: Any) -> str | None:
    """Return a forbidden key if a push card carries an answer or a person.

    Args:
        node: Postcard ``card`` object.
    """
    if isinstance(node, dict):
        for key, value in node.items():
            if str(key).lower() in _CARD_SECRET_KEYS:
                return str(key)
            found = _card_secret_key(value)
            if found:
                return found
    elif isinstance(node, list):
        for item in node:
            found = _card_secret_key(item)
            if found:
                return found
    return None


def _latest_prompt_card(school: Any, session_id: int) -> dict[str, Any] | None:
    """Return the newest prompt card on the tape, or ``None``.

    Args:
        school: Open school database. Only ``data_dir`` is read.
        session_id: ``live_class_sessions.id``.
    """
    from live_news_wire import log_for  # noqa: PLC0415

    rows = log_for(school.data_dir).since(int(session_id), 0)
    card = None
    for event in rows:
        if event.get("type") == "prompt" and isinstance(event.get("card"), dict):
            card = event["card"]
    return card


def _budget_publish_timed(
    school: Any, fx: dict[str, Any], item: dict[str, Any]
) -> dict[str, Any]:
    """Publish one item and time the postcard to every seat.

    Listeners are armed before the POST. This does not fetch ``/state``.
    The visible question is the card on the wire plus the client debounce.

    Args:
        school: Open school database.
        fx: One retained class fixture.
        item: Prepared item from ``seed``.

    Returns:
        Stage timings and how many seats received a card.
    """
    from live_news_wire import (  # noqa: PLC0415
        collect_push_cards,
        last_push_stages,
        log_for,
        open_push_watch,
        reset_push_stages,
    )

    reset_push_stages()
    seats = open_push_watch(
        log_for(school.data_dir), int(fx["session_id"]), len(fx["students"])
    )
    started = time.perf_counter()
    status = _budget_publish(fx, item)
    handler_ms = (time.perf_counter() - started) * 1000
    heard = collect_push_cards(seats, 2.0)
    tail_ms = heard.get("all_ms")
    push_to_card = None if tail_ms is None else round(handler_ms + float(tail_ms), 1)
    visible = None if push_to_card is None else round(push_to_card + CLIENT_DEBOUNCE_MS, 1)
    card = _latest_prompt_card(school, int(fx["session_id"]))
    # One phone's full snapshot, after the card is already queued. This is
    # the background refresh, not the moment the question becomes visible.
    state_started = time.perf_counter()
    state_rv = fx["students"][0]["client"].get("/api/student/state")
    stages = {
        "status": status,
        "handler_ms": round(handler_ms, 1),
        "sse_first_ms": heard.get("first_ms"),
        "sse_all_ms": heard.get("all_ms"),
        "push_to_card_ms": push_to_card,
        "client_debounce_ms": CLIENT_DEBOUNCE_MS,
        "push_to_visible_ms": visible,
        "cards": heard.get("cards"),
        "seats": heard.get("seats"),
        "card_secret": _card_secret_key(card) if isinstance(card, dict) else "missing",
        "visible_without_state": bool(card),
        "background_state_ms": round((time.perf_counter() - state_started) * 1000, 1),
        "background_state_status": int(state_rv.status_code),
    }
    stages.update(last_push_stages())
    return stages


def _push_latency_errors(label: str, stages: dict[str, Any], students: int) -> list[str]:
    """Failures for one timed publish. Empty means the push was fast enough.

    Args:
        label: ``mc`` or ``rank``.
        stages: ``_budget_publish_timed`` output.
        students: How many seats had to see the card.
    """
    errors: list[str] = []
    if int(stages.get("status") or 0) != 200:
        errors.append(f"{label} question did not publish")
        return errors
    cards = int(stages.get("cards") or 0)
    if cards != int(students):
        errors.append(f"{label} push card reached {cards} of {students} seats")
    secret = stages.get("card_secret")
    if secret:
        errors.append(f"{label} push card is not public ({secret})")
    visible = stages.get("push_to_visible_ms")
    if visible is None or float(visible) >= PUSH_TO_VISIBLE_MS:
        errors.append(
            f"{label} push_to_visible_ms={visible}, want < {PUSH_TO_VISIBLE_MS}"
        )
    return errors


def _budget_publish(fx: dict[str, Any], item: dict[str, Any]) -> int:
    """Publish one prepared item to the group. Returns the HTTP status.

    Args:
        fx: One retained class fixture.
        item: Prepared item from ``seed``.
    """
    rv = fx["staff_client"].post(
        f"/api/live-sessions/{fx['session_id']}/items/{item['live_item_id']}/publish",
        json={"publish_mode": "group_submit"},
    )
    return int(rv.status_code)


def _budget_close(fx: dict[str, Any], item: dict[str, Any]) -> None:
    """Close one item so the next tap is the only open question.

    Args:
        fx: One retained class fixture.
        item: Prepared item from ``seed``.
    """
    fx["staff_client"].post(
        f"/api/live-sessions/{fx['session_id']}/items/{item['live_item_id']}/close"
    )


def _budget_enable_sentry() -> Any:
    """Install production Sentry options with traces forced off.

    Polls are already unsampled. This gate also forces every other route
    to 0 so a 5% transaction roll cannot fail the run. The load signal is
    how many ``/state`` payloads a tap rebuilds, with the client active.

    Returns:
        A transport with ``events`` and ``logs`` counters. Transactions
        are not counted.
    """
    import sentry_sdk
    from sentry_sdk.transport import Transport
    from sentry_wire import sentry_init_options

    class _CountingTransport(Transport):
        """Keep envelopes in memory and count errors and logs."""

        def __init__(self, options: Any = None) -> None:
            """Start the counters at zero."""
            super().__init__(options)
            self.events = 0
            self.logs = 0

        def capture_envelope(self, envelope: Any) -> None:
            """Count error events and log items. Do not send them."""
            for item in envelope.items:
                kind = item.headers.get("type")
                if kind == "event":
                    self.events += 1
                elif kind == "log":
                    self.logs += 1

    transport = _CountingTransport()
    options = sentry_init_options("https://public@o0.ingest.sentry.io/1")
    options["traces_sampler"] = lambda _sampling_context: 0.0
    sentry_sdk.init(transport=transport, **options)
    return transport


def _budget_sentry_mark(transport: Any) -> tuple[int, int]:
    """Flush and return the current event and log counts.

    Args:
        transport: Counter installed for this budget run.
    """
    import sentry_sdk

    sentry_sdk.flush(timeout=2)
    return transport.events, transport.logs


def _budget_sentry_delta(
    transport: Any, before: tuple[int, int], label: str
) -> str | None:
    """Return an error string when the tap emitted a Sentry event or log.

    Args:
        transport: Counter installed for this budget run.
        before: Counts from :func:`_budget_sentry_mark` before the tap.
        label: ``group pick`` or ``rank tap``.
    """
    import sentry_sdk

    sentry_sdk.flush(timeout=2)
    event_delta = transport.events - before[0]
    log_delta = transport.logs - before[1]
    if event_delta or log_delta:
        return (
            f"sentry per-tap load on {label}: "
            f"events {event_delta} logs {log_delta}"
        )
    return None


def _budget_news_tip(school: Any, session_id: int) -> int:
    """Highest postcard id for one session, or 0.

    Args:
        school: Open school database. Only ``data_dir`` is read.
        session_id: ``live_class_sessions.id``.
    """
    from live_news_wire import log_for  # noqa: PLC0415

    rows = log_for(school.data_dir).since(int(session_id), 0)
    if not rows:
        return 0
    return int(rows[-1]["id"])


def _budget_state_burst(school: Any, session_id: int, after: int, students: int) -> int:
    """How many phones one write would send to ``/state`` inside 40ms.

    A student-visible ``state_seq``, ``stage``, ``slide``, or
    ``active_media`` postcard is that burst. ``surface_show`` is not.

    Args:
        school: Open school database.
        session_id: ``live_class_sessions.id``.
        after: Postcard id already seen.
        students: Joined phones.
    """
    from live_news_wire import NewsAudience, event_visible, log_for  # noqa: PLC0415

    immediate = {"state_seq", "stage", "slide", "active_media"}
    audience = NewsAudience("student", student_id=1)
    for row in log_for(school.data_dir).since(int(session_id), int(after)):
        if row.get("type") in immediate and event_visible(row, audience):
            return int(students)
    return 0


def _budget_student_audiences(school: Any, fx: dict[str, Any]) -> list[Any]:
    """One news audience per joined student, with that student's real teams.

    A postcard is a reload for the class if any of these phones would
    receive it, so a postcard aimed at one team is not missed by looking
    at one student only.

    Args:
        school: Open school database.
        fx: One retained class fixture.
    """
    from live_news_wire import NewsAudience  # noqa: PLC0415

    sid = int(fx["session_id"])
    audiences = []
    for student in fx["students"]:
        try:
            teams = school.student_open_group_team_ids(sid, int(student["id"]))
        except Exception:  # noqa: BLE001
            teams = frozenset()
        audiences.append(
            NewsAudience("student", student_id=int(student["id"]), team_ids=teams)
        )
    return audiences


def _budget_slide_forwards(
    school: Any,
    fx: dict[str, Any],
    forwards: int = 8,
    *,
    after_forward: Any = None,
) -> dict[str, Any]:
    """Forward the shared slide and count what each phone would reload.

    One Forward must reach phones as one ``google_slide`` postcard only.
    No postcard that makes a phone fetch ``/state`` may reach any student
    on any team, and every phone's ``/state`` with its stored seq and
    stamp must still answer unchanged (MCK-283, MCK-441).

    Args:
        school: Open school database.
        fx: One retained class fixture with the slide deck attached.
        forwards: How many Forward taps to make.
        after_forward: Test hook ``(index) -> None`` run right after each
            Forward POST, before the checks. Used to inject faults.

    Returns:
        ``forwards``, ``reload_peak`` (most phones rebuilt by one
        Forward), ``light_postcards`` (reload postcards, counted once per
        student phone that would receive one), and ``p95_ms`` for the
        teacher POST.
    """
    from live_news_wire import event_visible, log_for  # noqa: PLC0415

    sid = int(fx["session_id"])
    staff = fx["staff_client"]
    staff.post(f"/api/live-sessions/{sid}/google-slides/pages/0/publish")
    _budget_warmup(fx)
    audiences = _budget_student_audiences(school, fx)
    peak = 0
    light = 0
    done = 0
    times: list[float] = []
    for index in range(1, int(forwards) + 1):
        after = _budget_news_tip(school, sid)
        started = time.perf_counter()
        rv = staff.post(
            f"/api/live-sessions/{sid}/google-slides/current",
            json={"index": index},
        )
        times.append((time.perf_counter() - started) * 1000)
        if after_forward is not None:
            after_forward(index)
        if int(getattr(rv, "status_code", 0) or 0) != 200:
            continue
        done += 1
        for row in log_for(school.data_dir).since(sid, int(after)):
            # Paint-in-place postcards (google_slide, surface_show, board_*)
            # do not fetch /state. Any phone light type does.
            if row.get("type") not in _PHONE_LIGHT:
                continue
            light += sum(1 for aud in audiences if event_visible(row, aud))
        rebuilt = _budget_rebuilds(fx) - 1
        peak = max(peak, rebuilt)
        if rebuilt:
            _budget_warmup(fx)
    times.sort()
    p95 = times[min(len(times) - 1, max(0, ((len(times) * 95 + 99) // 100) - 1))] if times else 0.0
    return {
        "forwards": done,
        "reload_peak": int(peak),
        "light_postcards": int(light),
        "p95_ms": round(float(p95), 1),
    }


def slide_forward_errors(slides: dict[str, Any], forwards: int = 8) -> list[str]:
    """Failures for the in-process Forward check. Empty means it passed.

    Args:
        slides: ``_budget_slide_forwards`` result.
        forwards: Forwards the check asked for.
    """
    errors: list[str] = []
    if int(slides["forwards"]) < int(forwards):
        errors.append(f"slide forwards {slides['forwards']}, want {forwards}")
    if int(slides["reload_peak"]) > 0:
        errors.append(f"slide forward rebuilt {slides['reload_peak']} phones, want 0")
    if int(slides["light_postcards"]) > 0:
        errors.append(
            f"slide forward sent {slides['light_postcards']} /state postcards, want 0"
        )
    return errors


def _budget_teacher_writes(school: Any, fx: dict[str, Any]) -> dict[str, Any]:
    """Time repeated show/hide taps plus one add and one remove.

    Args:
        school: Open school database.
        fx: One retained class fixture.

    Returns:
        ``p95_ms``, ``burst_max``, and one row per write. No roster text.
    """
    sid = int(fx["session_id"])
    staff = fx["staff_client"]
    students = len(fx["students"])
    staff.post(
        f"/api/live-sessions/{sid}/teacher-state",
        json={"stage": "play", "page_id": "play"},
    )
    view = {"questions": "none", "media": "none", "canvas": "none", "slides": "none"}
    rows: list[dict[str, Any]] = []

    def one(kind: str, call: Any) -> Any:
        """Time one teacher write and count the /state burst it would cause."""
        after = _budget_news_tip(school, sid)
        started = time.perf_counter()
        rv = call()
        ms = (time.perf_counter() - started) * 1000
        status = int(getattr(rv, "status_code", 0) or 0)
        burst = _budget_state_burst(school, sid, after, students)
        rows.append({"kind": kind, "ms": round(ms, 1), "status": status, "burst": burst})
        return rv

    for index in range(8):
        nxt = dict(view)
        nxt["questions"] = "student" if index % 2 == 0 else "none"
        nxt["canvas"] = "student" if index % 2 else "none"

        def post(body: dict[str, str] = nxt) -> Any:
            """Post one surface toggle."""
            return staff.post(
                f"/api/live-sessions/{sid}/teacher-state",
                json={"student_view": body},
            )

        one("toggle", post)
    added = one(
        "add",
        lambda: staff.post(
            f"/api/staff/class/{int(fx['class_id'])}/live-lessons/M1/C2/add-question",
            json={
                "page_number": 6,
                "stage": "play",
                "type": "mc",
                "text": "Load check",
                "options": ["A", "B", "C", "D"],
                "correct_index": 0,
            },
        ),
    )
    item_id = ""
    body = added.get_json(silent=True) if hasattr(added, "get_json") else {}
    if isinstance(body, dict):
        placement = body.get("placement") if isinstance(body.get("placement"), dict) else {}
        item = placement.get("item") if isinstance(placement.get("item"), dict) else {}
        item_id = str(item.get("id") or placement.get("item_id") or "")
    if item_id:
        one(
            "remove",
            lambda: staff.post(
                f"/api/staff/class/{int(fx['class_id'])}/live-lessons/M1/C2/playlist-item",
                json={"action": "remove", "item_id": item_id},
            ),
        )
    ok = [float(row["ms"]) for row in rows if int(row["status"]) == 200]
    ok.sort()
    if not ok:
        p95 = 0.0
    else:
        index = min(len(ok) - 1, max(0, ((len(ok) * 95 + 99) // 100) - 1))
        p95 = float(ok[index])
    return {
        "p95_ms": round(p95, 1),
        "burst_max": max((int(row["burst"]) for row in rows), default=0),
        "rows": rows,
    }


def run_sqlite_budget(students: int, out: Path) -> int:
    """Group multiple-choice pick and one rank tap on sqlite.

    No Postgres and no gunicorn. After a warmup, each tap may rebuild at
    most that team plus the teacher. A tap that does not land also fails.
    Each publish must put a public card on every seat, and the card must
    be queued within ``PUSH_TO_VISIBLE_MS`` of the teacher POST, including
    the client debounce. That path does not fetch ``/state``.

    Args:
        students: Roster size.
        out: Directory for the one-line summary.

    Returns:
        0 when both taps stay inside the cap and Sentry emitted nothing
        for either tap, 1 otherwise.
    """
    data = Path(tempfile.mkdtemp(prefix="load-budget-"))
    out.mkdir(parents=True, exist_ok=True)
    fixtures, app = seed(
        data,
        students,
        None,
        classes=1,
        items=1,
        include_mc=True,
        retain=True,
    )
    errors: list[str] = []
    summary: dict[str, Any] = {
        "students": int(students),
        "sentry_enabled": True,
        "sentry_traces": "forced_off",
        "sentry_tap_events": 0,
        "sentry_tap_logs": 0,
    }
    transport = _budget_enable_sentry()
    try:
        fx = fixtures[0]
        school = app.config["SCHOOL_DB"]
        roster = len(fx["students"])
        _budget_show_prepared_page(school, fx)
        _budget_attach_slide_deck(school, fx, 22)
        mc = next(item for item in fx["items"] if item.get("kind") == "mc")
        rank = next(item for item in fx["items"] if item.get("kind") == "rank")
        _budget_reset_phone_http(fx)
        mc_stages = _budget_publish_timed(school, fx, mc)
        errors.extend(_push_latency_errors("mc", mc_stages, roster))
        if int(mc_stages.get("status") or 0) == 200:
            _budget_warmup(fx)
            team = int(fx["students"][0]["team"])
            members = [row for row in fx["students"] if int(row["team"]) == team]
            before_sentry = _budget_sentry_mark(transport)
            rv = members[0]["client"].post(
                f"/api/student/live-items/{mc['live_item_id']}/group-pick",
                json={"choice": mc.get("choice") or "Graph"},
            )
            if rv.status_code != 200:
                errors.append(f"group pick status {rv.status_code}")
            else:
                builds = _budget_rebuilds(fx)
                summary["group_pick_builds"] = builds
                summary["group_pick_budget"] = state_rebuild_budget()
                if tap_over_budget(builds):
                    errors.append(
                        f"group pick rebuilt {builds}, budget {summary['group_pick_budget']}"
                    )
            shed = _budget_sentry_delta(transport, before_sentry, "group pick")
            if shed:
                errors.append(shed)
            summary["sentry_tap_events"] += transport.events - before_sentry[0]
            summary["sentry_tap_logs"] += transport.logs - before_sentry[1]
        _budget_close(fx, mc)
        for student in fx["students"]:
            _budget_student_poll(student)
        summary["mc_publish_close_traffic"] = _budget_per_seat_http(fx)
        rank_stages = _budget_publish_timed(school, fx, rank)
        summary["push_latency"] = {"mc": mc_stages, "rank": rank_stages}
        errors.extend(_push_latency_errors("rank", rank_stages, roster))
        if int(rank_stages.get("status") or 0) == 200:
            _budget_warmup(fx)
            actor = None
            for row in fx["students"]:
                if _phone_can_place(row.get("payload"), int(rank["live_item_id"])):
                    actor = row
                    break
            if actor is None:
                errors.append("rank tap found no turn")
            else:
                team = int(actor["team"])
                members = [row for row in fx["students"] if int(row["team"]) == team]
                before_sentry = _budget_sentry_mark(transport)
                rv = actor["client"].post(
                    f"/api/student/live-items/{rank['live_item_id']}/rank-turn",
                    json={"option_id": rank["options"][0]},
                )
                if rv.status_code != 200:
                    errors.append(f"rank tap status {rv.status_code}")
                else:
                    swap_stamp_part(actor, 1, (rv.get_json(silent=True) or {}).get("stamp_group"))
                    builds = _budget_rebuilds(fx)
                    summary["rank_builds"] = builds
                    summary["rank_budget"] = state_rebuild_budget()
                    if tap_over_budget(builds):
                        errors.append(
                            f"rank tap rebuilt {builds}, budget {summary['rank_budget']}"
                        )
                shed = _budget_sentry_delta(transport, before_sentry, "rank tap")
                if shed:
                    errors.append(shed)
                summary["sentry_tap_events"] += transport.events - before_sentry[0]
                summary["sentry_tap_logs"] += transport.logs - before_sentry[1]
        writes = _budget_teacher_writes(school, fx)
        summary["teacher_write_p95_ms"] = writes["p95_ms"]
        summary["teacher_write_burst_max"] = writes["burst_max"]
        summary["teacher_writes"] = writes["rows"]
        if int(writes["burst_max"]) > 0:
            errors.append(
                f"teacher write /state burst {writes['burst_max']}, want 0"
            )
        if float(writes["p95_ms"]) >= 300:
            errors.append(
                f"teacher write p95 {writes['p95_ms']:.1f} ms, want < 300"
            )
        # After the show/hide checks: a shown slide changes what a toggle
        # writes, and those checks start from a class with no slide shown.
        slides = _budget_slide_forwards(school, fx, 8)
        summary["slide_forwards"] = slides["forwards"]
        summary["slide_forward_reload_peak"] = slides["reload_peak"]
        summary["slide_forward_light_postcards"] = slides["light_postcards"]
        summary["slide_forward_p95_ms"] = slides["p95_ms"]
        errors.extend(slide_forward_errors(slides, 8))
        state_p95 = _budget_state_p95_ms(fx)
        summary["state_p95_ms"] = round(state_p95, 1)
        if state_p95 >= 800:
            errors.append(f"state p95 {state_p95:.1f} ms, want < 800")
        try:
            from probe_imgcycle import image_deck_budget_probe
        except ImportError:
            from scripts.probe_imgcycle import image_deck_budget_probe

        probe_dir = Path(tempfile.mkdtemp(prefix="load-img-probe-"))
        probe_fixtures, probe_app = seed(
            probe_dir,
            min(4, int(students)),
            None,
            classes=1,
            items=1,
            include_mc=True,
            retain=True,
        )
        try:
            probe_school = probe_app.config["SCHOOL_DB"]
            probe_fx = probe_fixtures[0]
            _budget_show_prepared_page(probe_school, probe_fx)
            img_probe = image_deck_budget_probe(probe_school, probe_fx)
            summary["image_deck_probe"] = img_probe
            errors.extend(img_probe.get("errors") or [])
        finally:
            probe_app.config["SCHOOL_DB"].close()
        summary.update(_budget_per_seat_http(fx))
        summary["ok"] = not errors
        summary["errors"] = errors
        (out / "summary.json").write_text(json.dumps(summary, indent=2))
        if errors:
            print("\n".join(errors), file=sys.stderr)
            return 1
        latency = summary.get("push_latency") or {}
        print(
            f"sqlite budget ok pick={summary.get('group_pick_builds')}"
            f"/{summary.get('group_pick_budget')}"
            f" rank={summary.get('rank_builds')}/{summary.get('rank_budget')}"
            f" push_to_visible_ms mc={latency.get('mc', {}).get('push_to_visible_ms')}"
            f" rank={latency.get('rank', {}).get('push_to_visible_ms')}"
            f" state_p95_ms={summary.get('state_p95_ms')}"
            f" teacher_write_p95_ms={summary.get('teacher_write_p95_ms')}"
            f" teacher_write_burst_max={summary.get('teacher_write_burst_max')}"
            f" slide_forward_reload_peak={summary.get('slide_forward_reload_peak')}"
            f" slide_forward_light_postcards={summary.get('slide_forward_light_postcards')}"
            f" sentry_tap_events={summary.get('sentry_tap_events')}"
            f" per_seat_requests={summary.get('per_seat_requests')}"
            f" per_seat_prefetch_requests={summary.get('per_seat_prefetch_requests')}"
            f" per_seat_bytes={summary.get('per_seat_bytes')}"
            f" per_seat_prefetch_bytes={summary.get('per_seat_prefetch_bytes')}"
            f" mc_publish_close_per_seat_requests={summary.get('mc_publish_close_traffic', {}).get('per_seat_requests')}"
            f" mc_publish_close_per_seat_bytes={summary.get('mc_publish_close_traffic', {}).get('per_seat_bytes')}"
            f" image_deck_per_seat_requests={summary.get('image_deck_probe', {}).get('per_seat_requests')}"
            f" image_deck_per_seat_bytes={summary.get('image_deck_probe', {}).get('per_seat_bytes')}"
            f" sentry_tap_logs={summary.get('sentry_tap_logs')}"
        )
        return 0
    finally:
        try:
            import sentry_sdk

            sentry_sdk.get_client().close()
        except Exception:  # noqa: BLE001
            pass
        app.config["SCHOOL_DB"].close()


def main() -> int:
    """Seed local classes, run gunicorn, and optionally fail the deploy gate.

    The HTTP target is always ``127.0.0.1``. A non-loopback presence URL is
    refused so this cannot be pointed at production.

    Returns:
        0 when the run finished and, with ``--gate``, the limits passed.
        1 when ``--gate`` limits failed. 2 when setup or boot failed.
    """
    ap = argparse.ArgumentParser()
    ap.add_argument("--minutes", type=float, default=60)
    ap.add_argument("--students", type=int, default=30)
    ap.add_argument("--classes", type=int, default=1, help="Concurrent classes on one gunicorn.")
    ap.add_argument("--items", type=int, default=RANK_ITEMS, help="Rank questions seeded per class.")
    ap.add_argument("--round-minutes", type=float, default=4)
    ap.add_argument("--port", type=int, default=18791)
    ap.add_argument("--out", type=Path, default=REPO / "lc-qa" / "load-class" / time.strftime("%Y%m%d-%H%M"))
    ap.add_argument("--presence-url", default=os.environ.get("LIVE_PRESENCE_TEST_URL", DEFAULT_PRESENCE))
    ap.add_argument("--tracemalloc", action="store_true")
    ap.add_argument("--strip-max-requests", action="store_true",
                    help="Drop --max-requests from the image command (baseline leak runs).")
    ap.add_argument("--gate", action="store_true",
                    help="Exit 1 unless errors, p95, and worker restarts are within limits.")
    ap.add_argument("--max-p95-ms", type=float, default=250.0)
    ap.add_argument("--min-classes", type=int, default=1)
    ap.add_argument(
        "--phone",
        action="store_true",
        help="Postcard /state fetches and one team tap every few seconds.",
    )
    ap.add_argument(
        "--sqlite-budget",
        action="store_true",
        help="In-process sqlite group pick and rank tap. Fail above team size plus the teacher.",
    )
    ap.add_argument(
        "--slide-forward",
        action="store_true",
        help=(
            "13-page deck, teacher Forward every 10s, students tap group MC and rank. "
            "Gate: /state p95 < 800ms, no staff poll over 4s, no class-wide /state reload."
        ),
    )
    ap.add_argument(
        "--cpu-quota",
        type=float,
        default=0,
        help="Percent of one core for gunicorn (cgroup cpu.max). 0 is uncapped.",
    )
    ap.add_argument(
        "--code-root",
        type=Path,
        default=None,
        help="Checkout gunicorn imports. Default is this script's repo.",
    )
    args = ap.parse_args()
    if args.sqlite_budget:
        return run_sqlite_budget(args.students, args.out.resolve())
    if not presence_is_local(args.presence_url):
        print("refusing non-local presence URL; this smoke never targets production", file=sys.stderr)
        return 2
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    # Fresh presence schema per run so attendees from old runs are not counted.
    # Loopback check first, then CREATE DATABASE; the db is dropped on exit.
    dbname = f"load_{int(time.time())}_{os.getpid()}"
    presence = args.presence_url.rsplit("/", 1)[0] + "/" + dbname
    if not presence_is_local(presence):
        print("refusing non-local presence database", file=sys.stderr)
        return 2
    import psycopg  # noqa: PLC0415
    with psycopg.connect(args.presence_url, autocommit=True) as conn:
        conn.execute(f'CREATE DATABASE "{dbname}"')
    try:
        return _run(args, out, presence)
    finally:
        drop_presence_db(args.presence_url, dbname)


def drop_presence_db(admin_url: str, dbname: str) -> None:
    """Drop the per-run presence database. Never raises."""
    if not dbname.startswith("load_") or not presence_is_local(admin_url):
        return
    try:
        import psycopg  # noqa: PLC0415
        with psycopg.connect(admin_url, autocommit=True) as conn:
            conn.execute(f'DROP DATABASE IF EXISTS "{dbname}" WITH (FORCE)')
    except Exception as exc:  # noqa: BLE001
        print(f"could not drop presence db {dbname}: {exc}", file=sys.stderr)


def _run(args: argparse.Namespace, out: Path, presence: str) -> int:
    """Seed, boot gunicorn, drive load, and apply the gate. See ``main``."""
    data = Path(tempfile.mkdtemp(prefix="load-class-"))
    code_root = Path(args.code_root).resolve() if args.code_root else REPO
    if not (code_root / "lms" / "app.py").is_file():
        print("code root has no lms/app.py:", code_root, file=sys.stderr)
        return 2
    phone = bool(args.phone or args.slide_forward)
    fixtures = seed(
        data,
        args.students,
        presence,
        classes=args.classes,
        items=args.items,
        include_mc=phone,
        slide_pages=13 if args.slide_forward else 0,
    )
    public = [
        {k: v for k, v in fx.items() if k not in ("students", "staff_cookie")}
        for fx in fixtures
    ]
    (out / "fixture.json").write_text(json.dumps(public, indent=2))
    hooks = out / "gunicorn_hooks.py"
    hooks.write_text(GUNICORN_HOOKS)
    env = {
        **os.environ,
        "FLASK_ENV": "production",
        "FLASK_SECRET_KEY": SECRET,
        "LLOVES_DB": str(data / "lloves.sqlite"),
        "LLOVES_DATA_DIR": str(data),
        "LIVE_DATABASE_URL": presence,
        "LOAD_OUT": str(out),
        "LOAD_TRACEMALLOC": "1" if args.tracemalloc else "0",
        "SENTRY_DSN": "",
        "PYTHONPATH": str(code_root),
        "PYTHONUNBUFFERED": "1",
    }
    env.pop("LOCAL_DEV_LOGIN", None)
    server_log = out / "server.log"
    argv = gunicorn_argv(args.port, hooks, args.strip_max_requests)
    quota = float(args.cpu_quota or 0)
    quota_label = ""
    (out / "command.txt").write_text(" ".join(argv) + "\n")
    proc = subprocess.Popen(
        argv, cwd=code_root, env=env, stdout=server_log.open("w"), stderr=subprocess.STDOUT
    )
    import requests  # noqa: PLC0415
    import serve_capacity  # noqa: PLC0415

    base = f"http://127.0.0.1:{args.port}"
    if not base.startswith("http://127.0.0.1:"):
        print("refusing non-local HTTP target", file=sys.stderr)
        proc.terminate()
        return 2
    ready = False
    for _ in range(120):
        if proc.poll() is not None:
            break
        try:
            if requests.get(base + "/health", timeout=2).status_code == 200:
                ready = True
                break
        except Exception:  # noqa: BLE001
            pass
        time.sleep(1)
    if not ready:
        if proc.poll() is None:
            proc.terminate()
        print("server did not come up; see", server_log)
        return 2
    time.sleep(10)  # let every worker finish create_app()
    master_pid = proc.pid
    if quota > 0:
        try:
            quota_label = pin_cpu_quota(master_pid, quota)
        except (OSError, subprocess.CalledProcessError) as exc:
            print("could not apply cpu quota:", exc, file=sys.stderr)
            proc.terminate()
            return 2
        (out / "command.txt").write_text(
            (out / "command.txt").read_text() + quota_label + "\n"
        )
    info = {"restarts": 0, "max_total_mb": 0.0, "max_workers": 0}
    stop_evt = threading.Event()
    smp = threading.Thread(
        target=sampler,
        args=(master_pid, out, stop_evt, info, serve_capacity.WORKERS),
        daemon=True,
    )
    smp.start()
    rec = Recorder(out / "requests.csv")
    try:
        run_load(
            base,
            fixtures,
            args.minutes,
            args.round_minutes,
            rec,
            phone=phone,
        )
    finally:
        stop_evt.set()
        smp.join(timeout=20)
        rec.fh.close()
        try:
            os.kill(master_pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        try:
            proc.wait(timeout=40)
        except subprocess.TimeoutExpired:
            proc.kill()
    summary = summarize(
        out,
        rec,
        info,
        args.minutes,
        server_log,
        meta={
            "classes": args.classes,
            "students_per_class": args.students,
            "students_total": args.classes * args.students,
            "target": base,
            "phone": phone,
            "cpu_quota": quota_label or "uncapped",
            "code_root": code_root.name,
        },
    )
    if args.slide_forward:
        _slide_forward_gate_errors(
            summary,
            rec.rows,
            students_per_class=args.students,
            classes=args.classes,
            scoped=rec.scoped,
        )
    print(json.dumps({k: v for k, v in summary.items() if k not in ("kinds", "rss")}, indent=2))
    print("results:", out)
    print(format_load_summary_line(summary), flush=True)
    if not args.gate:
        return 0
    if args.slide_forward:
        failures = _slide_forward_gate_errors(
            summary,
            rec.rows,
            students_per_class=args.students,
            classes=args.classes,
            scoped=rec.scoped,
        )
        if failures:
            for line in failures:
                print("gate:", line, file=sys.stderr)
            return 1
        print("gate: passed")
        print(
            "slide-forward"
            f" state_p95_ms={summary.get('state_p95_ms')}"
            f" staff_state_max_ms={summary.get('staff_state_max_ms')}"
            f" slide_reload_peak={summary.get('slide_reload_peak')}"
            f" slide_reload_peak_with_team_taps={summary.get('slide_reload_peak_with_team_taps')}"
            f" slide_forwards={summary.get('slide_forwards')}"
        )
        return 0
    failures = smoke_gate_errors(
        summary,
        max_p95_ms=args.max_p95_ms,
        min_workers=serve_capacity.WORKERS,
        min_classes=args.min_classes,
    )
    decision = client_timeout_retry(summary, failures)
    _write_retry_file(out, decision)
    if failures:
        print(f"retry: {decision['reason']}", flush=True)
        for line in failures:
            print("gate:", line, file=sys.stderr)
        return 1
    print("gate: passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
