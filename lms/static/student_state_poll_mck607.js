/**
 * Minimal student ``/state`` poller hooks for MCK-607 client tests.
 */

import { STUDENT_STATE_FETCH_MS } from "./student_engagement_epoch.js";

/** Ignore a second manual Retry inside this window (ms). */
export const STUDENT_RETRY_FLOOR_MS = 2000;

/**
 * Abort one in-flight ``/state`` after the shared fetch cap.
 * @param {AbortController | null} controller
 * @returns {number} timer id, or 0
 */
export function armStudentStateAbort(controller) {
  if (!controller) return 0;
  return setTimeout(() => {
    try {
      controller.abort();
    } catch (_err) {
      /* finished */
    }
  }, STUDENT_STATE_FETCH_MS);
}

/**
 * One tab's student state fetch loop with retry abort and backoff.
 *
 * @param {{fetchState: (signal: AbortSignal) => Promise<Response>, onJson: (data: unknown) => void, noteBusy: (retryAfterMs?: number) => void, getBackoffMs: () => number}} deps
 */
export function createStudentStatePoller(deps) {
  let inFlight = false;
  let reissueQueued = false;
  let manualRetry = false;
  /** @type {AbortController | null} */
  let abort = null;
  let timer = 0;
  let backoffMs = 0;
  let lastManualRetryAt = -1;

  /**
   * @param {number} [retryAfterMs]
   */
  function noteBusy(retryAfterMs = 0) {
    const next = Math.max(backoffMs, Number(retryAfterMs) || 0, 800);
    backoffMs = next;
    deps.noteBusy(next);
  }

  async function runOnce() {
    if (inFlight) return Promise.resolve();
    inFlight = true;
    abort = typeof AbortController === "function" ? new AbortController() : null;
    const abortTimer = armStudentStateAbort(abort);
  try {
      const res = await deps.fetchState(abort?.signal);
      if (abort?.signal?.aborted) {
        if (!manualRetry) noteBusy(0);
        return;
      }
      if (!res.ok) {
        noteBusy(0);
        return;
      }
      const data = await res.json();
      deps.onJson(data);
      backoffMs = 0;
    } catch (_err) {
      if (abort?.signal?.aborted && !manualRetry) noteBusy(0);
    } finally {
      if (abortTimer) clearTimeout(abortTimer);
      abort = null;
      inFlight = false;
      if (reissueQueued) {
        reissueQueued = false;
        manualRetry = false;
        void runOnce();
      } else {
        manualRetry = false;
      }
    }
  }

  /**
   * Manual Retry: reset backoff to 0 and fetch now.
   * If a poll is in flight, abort it and send exactly one replacement.
   * A second tap inside ``STUDENT_RETRY_FLOOR_MS`` is ignored.
   */
  function reissueOnce() {
    const now = typeof deps.now === "function" ? Number(deps.now()) || 0 : Date.now();
    if (lastManualRetryAt >= 0 && now - lastManualRetryAt < STUDENT_RETRY_FLOOR_MS) {
      return;
    }
    lastManualRetryAt = now;
    backoffMs = 0;
    manualRetry = true;
    if (typeof deps.onManualRetry === "function") deps.onManualRetry();
    if (inFlight && abort) {
      reissueQueued = true;
      try {
        abort.abort();
      } catch (_err) {
        /* noop */
      }
      return;
    }
    if (timer) {
      clearTimeout(timer);
      timer = 0;
    }
    void runOnce();
  }

  function getBackoffMs() {
    return Math.max(backoffMs, deps.getBackoffMs());
  }

  return {
    runOnce,
    reissueOnce,
    get inFlight() {
      return inFlight;
    },
    getBackoffMs,
    setBackoffMs(value) {
      backoffMs = Math.max(0, Number(value) || 0);
    },
  };
}