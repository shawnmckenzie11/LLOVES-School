"""Always-on per-worker live presence, CPU, and loop-lag diagnostics (MCK-652).

Records pool wait, dial/connect, and query timings plus breaker opens and fast
skips without SQL text or student PII. Emits one WARNING summary line every
60 seconds via the app logger so Sentry Logs captures it (before_send_log
keeps WARNING and above) even when no sampled transaction is active.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Any

logger = logging.getLogger(__name__)

SUMMARY_INTERVAL_S = 60.0
_LAG_TICK_S = 1.0
_MAX_SAMPLES = 2048


def _percentile(values: list[float], pct: float) -> float:
    """Return the nearest-rank percentile for a non-empty list, else 0.0."""
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = int(round((pct / 100.0) * (len(ordered) - 1)))
    idx = max(0, min(len(ordered) - 1, idx))
    return ordered[idx]


class _PresenceDiag:
    """Thread-safe per-worker metrics bucket reset on each summary emit."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._wait_ms: list[float] = []
        self._dial_ms: list[float] = []
        self._query_ms: list[float] = []
        self._lag_ms: list[float] = []
        self._pool_busy = 0
        self._dial_ok = 0
        self._dial_timeout = 0
        self._dial_err = 0
        self._breaker_opens = 0
        self._fast_skips = 0
        self._window_start = time.monotonic()
        self._cpu_start = time.process_time()
        self._sampler_thread: threading.Thread | None = None
        self._stop_event = threading.Event()

    def _append_bounded(self, bucket: list[float], value: float) -> None:
        if len(bucket) < _MAX_SAMPLES:
            bucket.append(max(0.0, float(value)))

    def record_pool_wait(self, duration_ms: float, *, busy: bool = False) -> None:
        with self._lock:
            self._append_bounded(self._wait_ms, duration_ms)
            if busy:
                self._pool_busy += 1

    def record_dial(self, duration_ms: float, *, outcome: str) -> None:
        with self._lock:
            self._append_bounded(self._dial_ms, duration_ms)
            if outcome == "ok":
                self._dial_ok += 1
            elif outcome == "timeout":
                self._dial_timeout += 1
            else:
                self._dial_err += 1

    def record_query(self, duration_ms: float) -> None:
        with self._lock:
            self._append_bounded(self._query_ms, duration_ms)

    def record_breaker_open(self) -> None:
        with self._lock:
            self._breaker_opens += 1

    def record_fast_skip(self) -> None:
        with self._lock:
            self._fast_skips += 1

    def record_loop_lag(self, lag_ms: float) -> None:
        with self._lock:
            self._append_bounded(self._lag_ms, lag_ms)

    def snapshot_and_reset(self) -> dict[str, Any]:
        now = time.monotonic()
        cpu_now = time.process_time()
        with self._lock:
            wait = self._wait_ms
            dial = self._dial_ms
            query = self._query_ms
            lag = self._lag_ms
            snap: dict[str, Any] = {
                "window_s": round(max(0.0, now - self._window_start), 2),
                "cpu_s": round(max(0.0, cpu_now - self._cpu_start), 3),
                "lag_p95_ms": round(_percentile(lag, 95.0), 2),
                "lag_max_ms": round(max(lag) if lag else 0.0, 2),
                "wait_n": len(wait),
                "wait_p95_ms": round(_percentile(wait, 95.0), 2),
                "wait_max_ms": round(max(wait) if wait else 0.0, 2),
                "pool_busy": self._pool_busy,
                "dial_n": len(dial),
                "dial_ok": self._dial_ok,
                "dial_timeout": self._dial_timeout,
                "dial_err": self._dial_err,
                "dial_p95_ms": round(_percentile(dial, 95.0), 2),
                "dial_max_ms": round(max(dial) if dial else 0.0, 2),
                "query_n": len(query),
                "query_p95_ms": round(_percentile(query, 95.0), 2),
                "query_max_ms": round(max(query) if query else 0.0, 2),
                "breaker_opens": self._breaker_opens,
                "fast_skips": self._fast_skips,
            }
            self._wait_ms = []
            self._dial_ms = []
            self._query_ms = []
            self._lag_ms = []
            self._pool_busy = 0
            self._dial_ok = 0
            self._dial_timeout = 0
            self._dial_err = 0
            self._breaker_opens = 0
            self._fast_skips = 0
            self._window_start = now
            self._cpu_start = cpu_now
            return snap

    def emit_summary(self, *, only_if_active: bool = True) -> dict[str, Any] | None:
        snap = self.snapshot_and_reset()
        active = (
            snap["wait_n"] > 0
            or snap["dial_n"] > 0
            or snap["query_n"] > 0
            or snap["pool_busy"] > 0
            or snap["breaker_opens"] > 0
            or snap["fast_skips"] > 0
        )
        if only_if_active and not active:
            return None
        logger.warning(
            "live presence diag window_s=%s cpu_s=%s lag_p95_ms=%s lag_max_ms=%s "
            "wait_n=%s wait_p95_ms=%s wait_max_ms=%s pool_busy=%s "
            "dial_n=%s dial_ok=%s dial_timeout=%s dial_err=%s dial_p95_ms=%s dial_max_ms=%s "
            "query_n=%s query_p95_ms=%s query_max_ms=%s breaker_opens=%s fast_skips=%s",
            snap["window_s"],
            snap["cpu_s"],
            snap["lag_p95_ms"],
            snap["lag_max_ms"],
            snap["wait_n"],
            snap["wait_p95_ms"],
            snap["wait_max_ms"],
            snap["pool_busy"],
            snap["dial_n"],
            snap["dial_ok"],
            snap["dial_timeout"],
            snap["dial_err"],
            snap["dial_p95_ms"],
            snap["dial_max_ms"],
            snap["query_n"],
            snap["query_p95_ms"],
            snap["query_max_ms"],
            snap["breaker_opens"],
            snap["fast_skips"],
        )
        return snap

    def start_sampler(self, interval_s: float = SUMMARY_INTERVAL_S) -> None:
        with self._lock:
            if self._sampler_thread is not None and self._sampler_thread.is_alive():
                return
            self._stop_event.clear()
            t = threading.Thread(
                target=self._run_sampler,
                args=(max(1.0, float(interval_s)),),
                name="presence-diag-sampler",
                daemon=True,
            )
            self._sampler_thread = t
            t.start()

    def _run_sampler(self, interval_s: float) -> None:
        next_emit = time.monotonic() + interval_s
        while not self._stop_event.is_set():
            tick = min(_LAG_TICK_S, max(0.05, next_emit - time.monotonic()))
            t0 = time.monotonic()
            if self._stop_event.wait(tick):
                return
            overshoot_ms = max(0.0, (time.monotonic() - t0 - tick) * 1000.0)
            self.record_loop_lag(overshoot_ms)
            if time.monotonic() >= next_emit:
                try:
                    self.emit_summary(only_if_active=True)
                except Exception:  # noqa: BLE001
                    pass
                next_emit = time.monotonic() + interval_s


_DIAG = _PresenceDiag()


def record_pool_wait(duration_ms: float, *, busy: bool = False) -> None:
    _DIAG.record_pool_wait(duration_ms, busy=busy)


def record_dial(duration_ms: float, *, outcome: str) -> None:
    _DIAG.record_dial(duration_ms, outcome=outcome)


def record_query(duration_ms: float) -> None:
    _DIAG.record_query(duration_ms)


def record_breaker_open() -> None:
    _DIAG.record_breaker_open()


def record_fast_skip() -> None:
    _DIAG.record_fast_skip()


def record_loop_lag(lag_ms: float) -> None:
    _DIAG.record_loop_lag(lag_ms)


def snapshot_and_reset() -> dict[str, Any]:
    return _DIAG.snapshot_and_reset()


def emit_summary(*, only_if_active: bool = True) -> dict[str, Any] | None:
    return _DIAG.emit_summary(only_if_active=only_if_active)


def start_sampler(interval_s: float = SUMMARY_INTERVAL_S) -> None:
    _DIAG.start_sampler(interval_s=interval_s)
