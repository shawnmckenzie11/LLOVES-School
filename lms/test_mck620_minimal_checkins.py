#!/usr/bin/env python3
"""MCK-620 minimal phone check-ins: quiet backoff, snap back, quiet beats."""

from __future__ import annotations

import json
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

LMS_DIR = Path(__file__).resolve().parent
REPO_ROOT = LMS_DIR.parent
sys.path.insert(0, str(LMS_DIR))
sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(REPO_ROOT / "scripts"))

os.environ.pop("GOOGLE_CLIENT_ID", None)
os.environ.setdefault("ALLOW_DEV_VERIFICATION_CODE", "1")

WIRE = LMS_DIR / "static" / "live_news_wire.js"
SESSION_JS = LMS_DIR / "static" / "student-live-session.js"


def _node(script: str, *, module: bool = True) -> dict:
    node = shutil.which("node")
    if node is None:
        raise unittest.SkipTest("node is not installed")
    args = [node, "--input-type=module", "-e", script] if module else [node, "-e", script]
    done = subprocess.run(args, capture_output=True, text=True, timeout=60, check=False)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout.strip().splitlines()[-1])


class QuietBackoffTests(unittest.TestCase):
    """The safety poll stretches while nothing changes and snaps back."""

    def _curve(self) -> dict:
        wire = json.dumps(WIRE.resolve().as_uri())
        return _node(
            f"""
import * as w from {wire};
const open = {{ hasStream: () => true }};
const shed = {{ hasStream: () => false }};
const at = (wire, over, streak, rand = 0) => w.studentFallbackPollMs(wire, over, rand, streak);
console.log(JSON.stringify({{
  open: [0, 1, 2, 3, 4, 5, 9, 99].map((n) => at(open, false, n)),
  shed: [0, 1, 2, 3, 4, 5, 99].map((n) => at(shed, false, n)),
  over: [0, 2, 3, 4, 99].map((n) => at(open, true, n)),
  openMax: at(open, false, 99, 1),
  shedMax: at(shed, false, 99, 1),
  legacy: [at(open, false, 0), at(shed, false, 0), at(shed, true, 0)],
  defaultArg: w.studentFallbackPollMs(shed, false, 0),
  base: {{ stream: w.FALLBACK_POLL_MS, noStream: w.NO_STREAM_POLL_MS, ended: w.ENDED_POLL_MS }},
  capStream: w.QUIET_POLL_CAP_STREAM_MS,
  capNoStream: w.QUIET_POLL_CAP_NO_STREAM_MS,
}}));
"""
        )

    def test_stream_tab_stretches_to_a_minute_then_holds(self) -> None:
        got = self._curve()
        self.assertEqual(got["open"], [20000, 20000, 20000, 30000, 45000, 60000, 60000, 60000])

    def test_snap_back_is_the_base_pace(self) -> None:
        """Streak 0 (a change happened) returns the old base gaps exactly."""
        got = self._curve()
        self.assertEqual(got["legacy"], [20000, 4000, 30000])
        self.assertEqual(got["defaultArg"], 4000)

    def test_tab_without_a_stream_stays_near_the_old_pace(self) -> None:
        """No stream hears no postcard, so its quiet cap is 8 s, not a minute."""
        got = self._curve()
        self.assertEqual(got["shed"], [4000, 4000, 4000, 6000, 8000, 8000, 8000])

    def test_ended_class_stretches_to_a_minute(self) -> None:
        got = self._curve()
        self.assertEqual(got["over"], [30000, 30000, 45000, 60000, 60000])

    def test_jitter_still_only_adds_time(self) -> None:
        got = self._curve()
        self.assertEqual(got["openMax"], round(got["capStream"] * 1.2))
        self.assertEqual(got["shedMax"], round(got["capNoStream"] * 1.2))


class QuietStreakWiringTests(unittest.TestCase):
    """A change resets the streak; only an unchanged poll adds to it."""

    def test_counter_snaps_back_on_change(self) -> None:
        wire = json.dumps(WIRE.resolve().as_uri())
        got = _node(
            f"""
import {{ createQuietStreak }} from {wire};
const q = createQuietStreak();
const seen = [];
q.quiet(); q.quiet(); q.quiet(); seen.push(q.count);
q.change(); seen.push(q.count);
q.quiet(); seen.push(q.count);
console.log(JSON.stringify(seen));
"""
        )
        self.assertEqual(got, [3, 0, 1])

    def test_portal_resets_the_streak_on_every_change_path(self) -> None:
        """Postcard, manual Retry and a full build call ``change``; unchanged calls ``quiet``."""
        text = (LMS_DIR / "static" / "student-portal.js").read_text(encoding="utf-8")

        def body(start: str, end: str) -> str:
            head = text.index(start)
            return text[head : text.index(end, head)]

        self.assertIn("studentQuiet.change()", body("function scheduleNewsState()", "\n}\n"))
        self.assertIn("studentQuiet.change()", body("function reissueStudentStateOnce()", "\n}\n"))
        self.assertIn("studentQuiet.quiet()", body("if (data.unchanged) {", "studentNewsTries = 0;"))
        self.assertIn(
            "studentQuiet.change()",
            body("seedTallyTouchOptIn(data);", "studentSessionIsOver = "),
        )
        self.assertIn("studentQuiet.count", body("function scheduleStudentPoll()", "\n}\n"))
        self.assertIn(
            "window.__llovesLastStateOkAt = Date.now()",
            body("const data = await res.json();", "if (data.unchanged) {"),
        )


class HarnessFollowsTheClientTests(unittest.TestCase):
    """The load harness reads its pace from the checked-in client files."""

    def test_model_matches_the_js_constants(self) -> None:
        from load_class import phone_checkin_model

        model = phone_checkin_model()
        wire = json.dumps(WIRE.resolve().as_uri())
        js = _node(
            f"""
import * as w from {wire};
console.log(JSON.stringify({{
  after: w.QUIET_POLLS_BEFORE_BACKOFF, growth: w.QUIET_POLL_GROWTH,
  capStream: w.QUIET_POLL_CAP_STREAM_MS, capNoStream: w.QUIET_POLL_CAP_NO_STREAM_MS,
  stream: w.FALLBACK_POLL_MS, noStream: w.NO_STREAM_POLL_MS,
}}));
"""
        )
        self.assertEqual(model["backoff_after"], js["after"])
        self.assertEqual(model["growth"], js["growth"])
        self.assertEqual(model["cap_stream_s"] * 1000, js["capStream"])
        self.assertEqual(model["cap_no_stream_s"] * 1000, js["capNoStream"])
        self.assertEqual(model["stream_s"] * 1000, js["stream"])
        self.assertEqual(model["no_stream_s"] * 1000, js["noStream"])
        self.assertEqual(model["beat_s"], 20)
        self.assertEqual(model["beat_skip_s"], 10)

    def test_poll_gap_matches_the_js_curve(self) -> None:
        from load_class import phone_checkin_model, phone_poll_gap_s

        model = phone_checkin_model()
        with mock.patch.object(random, "random", return_value=0.0):
            stream = [phone_poll_gap_s(model, True, n) for n in (0, 2, 3, 4, 5, 99)]
            shed = [phone_poll_gap_s(model, False, n) for n in (0, 2, 3, 4, 99)]
        self.assertEqual(stream, [20, 20, 30, 45, 60, 60])
        self.assertEqual(shed, [4, 4, 6, 8, 8])


class QuietBeatTests(unittest.TestCase):
    """The timer heartbeat skips a beat that a fresh /state covered."""

    def _run(self, last_state_ago_ms: int | None) -> dict:
        src = json.dumps(SESSION_JS.read_text(encoding="utf-8"))
        ago = "null" if last_state_ago_ms is None else str(last_state_ago_ms)
        return _node(
            f"""
const vm = await import("node:vm");
const sent = [];
const timers = [];
const listeners = {{}};
const ctx = {{
  console, Date,
  document: {{
    body: {{ classList: {{ contains: () => true }} }},
    visibilityState: "visible",
    addEventListener: (t, f) => {{ listeners[t] = f; }},
    dispatchEvent: () => true,
  }},
  CustomEvent: class {{ constructor(t, o) {{ this.type = t; this.detail = o && o.detail; }} }},
  navigator: {{}},
  fetch: (url) => {{ sent.push(url); return Promise.resolve({{ ok: true }}); }},
  Blob: class {{}},
}};
ctx.window = {{
  setInterval: (fn, ms) => {{ timers.push({{ fn, ms }}); return 1; }},
  addEventListener: () => {{}},
  getStudentVisitToken: () => "tok",
}};
if ({ago} !== null) ctx.window.__llovesLastStateOkAt = Date.now() - {ago};
vm.createContext(ctx);
vm.runInContext({src}, ctx);
const first = sent.length;
await new Promise((r) => setTimeout(r, 5));
const afterFirst = sent.length;
timers[0].fn();
await new Promise((r) => setTimeout(r, 5));
const afterTimer = sent.length;
listeners["lloves-live-retry"]();
await new Promise((r) => setTimeout(r, 5));
console.log(JSON.stringify({{
  intervalMs: timers[0].ms, afterFirst, afterTimer, afterRetry: sent.length,
}}));
""",
            module=True,
        )

    def test_timer_beat_is_skipped_after_a_fresh_state(self) -> None:
        got = self._run(last_state_ago_ms=5000)
        self.assertEqual(got["intervalMs"], 20000)
        self.assertEqual(got["afterFirst"], 1)
        self.assertEqual(got["afterTimer"], 1, "a /state 5 s ago covers the timer beat")

    def test_timer_beat_goes_out_when_no_state_landed(self) -> None:
        got = self._run(last_state_ago_ms=None)
        self.assertEqual(got["afterTimer"], 2)

    def test_timer_beat_goes_out_after_the_window(self) -> None:
        got = self._run(last_state_ago_ms=11000)
        self.assertEqual(got["afterTimer"], 2)

    def test_retry_event_always_beats(self) -> None:
        got = self._run(last_state_ago_ms=5000)
        self.assertEqual(got["afterRetry"], 2)


class PresenceMarginTests(unittest.TestCase):
    """One lost beat must not push a connected phone past the gone cutoff."""

    @staticmethod
    def _beat_constants() -> tuple[float, float]:
        src = SESSION_JS.read_text(encoding="utf-8")
        beat = int(re.search(r"var HEARTBEAT_MS = (\d+);", src).group(1))
        skip = int(re.search(r"var SKIP_BEAT_AFTER_STATE_MS = (\d+);", src).group(1))
        return beat / 1000, skip / 1000

    def _worst_gap_s(self, dropped: bool) -> float:
        """Longest stretch between presence writes for one quiet phone.

        Sweeps every phase between the timer beat and the /state polls, at
        the pace the quiet backoff allows. A /state reply inside the skip
        window covers a timer beat. The server writes presence only when the
        last write is at least ``LIVE_HEARTBEAT_WRITE_SECONDS`` old, so a
        touch inside that window is no help. With ``dropped``, one sent beat
        never arrives.
        """
        import bisect

        import school_db

        beat_s, skip_s = self._beat_constants()
        write_s = school_db.LIVE_HEARTBEAT_WRITE_SECONDS
        horizon = 700.0
        worst = 0.0
        for poll in (20, 24, 30, 36, 45, 54, 60, 66, 72, 73.5):
            for step in range(int(poll * 2)):
                for beat_lag, state_lag in ((0, 0), (1, 0), (0, 1), (1, 1)):
                    for drop_nth in range(10, 18) if dropped else (None,):
                        states = []
                        at = step * 0.5
                        while at < horizon:
                            states.append(at + state_lag)
                            at += poll
                        touches = list(states)
                        sent = 0
                        at = 0.0
                        while at < horizon:
                            i = bisect.bisect_right(states, at) - 1
                            if i < 0 or at - states[i] >= skip_s:
                                if sent != drop_nth:
                                    touches.append(at + beat_lag)
                                sent += 1
                            at += beat_s
                        last = None
                        for touch in sorted(touches):
                            if touch < 200 or touch > horizon - 50:
                                continue
                            if last is None:
                                last = touch
                            elif touch - last >= write_s:
                                worst = max(worst, touch - last)
                                last = touch
        return worst

    def test_one_lost_beat_keeps_the_student_present(self) -> None:
        import school_db

        stale = school_db.LIVE_HEARTBEAT_STALE_SECONDS
        self.assertLess(self._worst_gap_s(dropped=False), stale)
        worst = self._worst_gap_s(dropped=True)
        self.assertLess(worst, stale, f"one beat lost: {worst:.1f} s without a presence write")

    def test_stale_cutoff_is_unchanged(self) -> None:
        import school_db

        self.assertEqual(school_db.LIVE_HEARTBEAT_STALE_SECONDS, 90)


class StateRefreshesPresenceTests(unittest.TestCase):
    """The reason a beat can be skipped: /state refreshes presence itself."""

    def test_unchanged_state_poll_touches_the_heartbeat(self) -> None:
        from load_class import seed

        data = Path(tempfile.mkdtemp(prefix="mck620-presence-"))
        fixtures, app = seed(
            data, students=2, presence_url=None, classes=1, items=2, include_mc=True, retain=True
        )
        client = fixtures[0]["students"][0]["client"]
        school = app.config["SCHOOL_DB"]
        full = client.get("/api/student/state").get_json()
        params = {"seq": full.get("state_seq"), "stamp": full.get("stamp")}
        calls: list[str] = []
        real = school.touch_live_session_heartbeat

        def spy(token: str, **kwargs):
            calls.append(token)
            return real(token, **kwargs)

        school.touch_live_session_heartbeat = spy  # type: ignore[method-assign]
        try:
            again = client.get("/api/student/state", query_string=params).get_json()
        finally:
            del school.touch_live_session_heartbeat
        self.assertTrue(again.get("unchanged"), again)
        self.assertGreaterEqual(len(calls), 1)


if __name__ == "__main__":
    unittest.main()
