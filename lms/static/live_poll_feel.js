/**
 * Soft chrome for a live /state poll that is slow, shed, or locked.
 *
 * Busy JSON is not a navigation event. Callers keep the last calm frame
 * and must not reload, remount, or reset the poll delay to 0.
 */

/** Show "Reconnecting…" only after the poll has already waited this long. */
export const RECONNECT_PENDING_MS = 2000;
/** User-tap Retry appears only after the outage has lasted this long. */
export const RECONNECT_STUCK_MS = 4000;
/** First automatic delay after a busy/503 response. Never zero. */
export const POLL_BACKOFF_BASE_MS = 2000;
/** Cap so a long lock does not wait forever between calm retries. */
export const POLL_BACKOFF_MAX_MS = 16000;
/**
 * A /state round trip longer than this backs off even on HTTP 200 (MCK-596).
 * Sits between the pending chrome delay and the 4 s shed poll interval.
 */
export const POLL_SLOW_RESPONSE_MS = 1500;
/** Two consecutive polls faster than this restore the healthy interval. */
export const POLL_FAST_RESPONSE_MS = 500;
/** Student neutral reconnect pill after this much staleness without a fresh frame. */
export const STUDENT_STALENESS_PILL_MS = 8000;
/** Teacher muted delay note after this much staleness (not on the projector overlay). */
export const TEACHER_DELAY_NOTE_MS = 5000;
/** ``Retry-After`` is honoured but never above this (MCK-596). */
export const RETRY_AFTER_MAX_MS = POLL_BACKOFF_MAX_MS;

export const TEACHER_DELAY_NOTE_COPY = "Live data delayed";
/** Keep staleness pill / delay note visible at least this long (MCK-596). */
export const STALE_INDICATOR_MIN_VISIBLE_MS = 2000;
export const STUDENT_RECONNECT_BASE_COPY = "Reconnecting…";
export const STUDENT_RECONNECT_SAVED_COPY =
  "Reconnecting… Saved answers stay saved.";
export const STUDENT_RECONNECT_QUEUED_COPY =
  "Reconnecting… We'll send your answer when you're back.";
// TODO(wonder): Wonder owns final student reconnect pill copy.
/** @deprecated Prefer {@link studentStalePillCopy} with submit/queue context. */
export const STUDENT_RECONNECT_PILL_COPY = STUDENT_RECONNECT_SAVED_COPY;

/**
 * True when a /state body is a shed, lock, or 503-class retry.
 *
 * An ended Meet is not busy. The caller stops polling on ``phase`` /
 * ``status`` ended and may show that fault as a single calm line.
 *
 * @param {any} payload
 * @returns {boolean}
 */
export function isLiveStateBusy(payload) {
  if (!payload || typeof payload !== "object") return false;
  const phase = String(payload.phase || "");
  const status = String(payload.status || payload.session?.status || "");
  if (phase === "ended" || status === "ended") return false;
  if (payload.retry === true) return true;
  if (payload.error === "state unavailable") return true;
  return /busy/i.test(String(payload.fault || ""));
}

/**
 * Parse ``Retry-After`` (delta-seconds or HTTP-date) to milliseconds.
 *
 * @param {string|null|undefined} header
 * @param {number} [now] Epoch ms for date form.
 * @returns {number} Zero when missing or unparsable.
 */
export function parseRetryAfterMs(header, now = Date.now()) {
  const raw = String(header || "").trim();
  if (!raw) return 0;
  const secs = Number(raw);
  if (Number.isFinite(secs) && secs >= 0) return Math.round(secs * 1000);
  const when = Date.parse(raw);
  if (!Number.isFinite(when)) return 0;
  return Math.max(0, when - Number(now));
}

/**
 * Next automatic poll delay after busy/503. The result is never 0.
 *
 * @param {number} current Current backoff, or 0 when the poll was healthy.
 * @param {number} [floor] Minimum delay per backoff step (default 2 s).
 * @returns {number}
 */
export function nextPollBackoffMs(current, floor = POLL_BACKOFF_BASE_MS) {
  const min = Math.max(POLL_BACKOFF_BASE_MS, Number(floor) || 0);
  const prev = Number(current) || 0;
  if (prev <= 0) return min;
  return Math.min(POLL_BACKOFF_MAX_MS, Math.max(min, prev * 2));
}

/**
 * Merge exponential backoff with an optional ``Retry-After`` floor (capped).
 *
 * @param {number} currentMs
 * @param {{ retryAfterMs?: number, floorMs?: number }} [options]
 * @returns {number}
 */
export function mergePollBackoffMs(currentMs, options = {}) {
  const floor = Math.max(
    POLL_BACKOFF_BASE_MS,
    Number(options.floorMs) || POLL_BACKOFF_BASE_MS
  );
  const doubled = nextPollBackoffMs(currentMs, floor);
  const retry = Math.min(
    RETRY_AFTER_MAX_MS,
    Math.max(0, Number(options.retryAfterMs) || 0)
  );
  if (retry <= 0) return doubled;
  return Math.min(POLL_BACKOFF_MAX_MS, Math.max(doubled, Math.max(floor, retry)));
}

/**
 * Spread a backoff delay by ±20% so clients do not retry in lockstep.
 *
 * @param {number} ms
 * @param {number} [rand] Unit interval. Defaults to ``Math.random``.
 * @returns {number}
 */
export function jitterPollDelay(ms, rand = Math.random()) {
  const base = Math.max(0, Number(ms) || 0);
  const spread = Math.round(base * 0.2);
  const unit = Math.min(1, Math.max(0, Number(rand)));
  const delta = Math.round((unit * 2 - 1) * spread);
  return Math.max(250, base + delta);
}

/**
 * Read ``Retry-After`` from a fetch ``Response`` or header map.
 *
 * @param {Response|{headers?: {get?: (name: string) => string|null}}} res
 * @param {number} [now]
 * @returns {number}
 */
export function retryAfterMsFromResponse(res, now = Date.now()) {
  try {
    const getter =
      res && typeof res.headers?.get === "function"
        ? res.headers.get.bind(res.headers)
        : null;
    if (!getter) return 0;
    const raw =
      getter("Retry-After") ||
      getter("retry-after") ||
      getter("Retry-after");
    return parseRetryAfterMs(raw, now);
  } catch (_err) {
    return 0;
  }
}

/**
 * Bump backoff after busy/503 (optional ``Retry-After`` floor).
 *
 * @param {number} currentMs
 * @param {number} [retryAfterMs]
 * @returns {number}
 */
export function notePollBusyBackoff(currentMs, retryAfterMs = 0) {
  return mergePollBackoffMs(currentMs, { retryAfterMs });
}

/**
 * Adjust backoff from a successful poll round-trip time.
 *
 * @param {number} backoffMs
 * @param {number} fastStreak
 * @param {number} rttMs
 * @returns {{ backoffMs: number, fastStreak: number, slowStep: boolean, resetBackoff: boolean }}
 */
export function applyPollRtt(backoffMs, fastStreak, rttMs) {
  const rtt = Math.max(0, Number(rttMs) || 0);
  let nextBackoff = Number(backoffMs) || 0;
  let streak = Number(fastStreak) || 0;
  let slowStep = false;
  let resetBackoff = false;
  if (rtt > POLL_SLOW_RESPONSE_MS) {
    nextBackoff = mergePollBackoffMs(nextBackoff, {});
    streak = 0;
    slowStep = true;
  } else if (rtt > 0 && rtt < POLL_FAST_RESPONSE_MS) {
    streak += 1;
    if (streak >= 2) {
      nextBackoff = 0;
      streak = 0;
      resetBackoff = true;
    }
  } else if (rtt > 0) {
    streak = 0;
  }
  return { backoffMs: nextBackoff, fastStreak: streak, slowStep, resetBackoff };
}

/**
 * Next scheduled poll delay: healthy cadence or jittered backoff.
 *
 * @param {number} backoffMs
 * @param {number} healthyMs
 * @param {number} [rand]
 * @returns {number}
 */
export function scheduledPollDelayMs(backoffMs, healthyMs, rand = Math.random()) {
  const backoff = Number(backoffMs) || 0;
  if (backoff > 0) return jitterPollDelay(backoff, rand);
  return Math.max(0, Number(healthyMs) || 0);
}

/**
 * One calm strip line. Retry is named only on the stuck line.
 *
 * @param {"ok"|"pending"|"busy"|"stuck"} mode
 * @returns {string}
 */
export function reconnectCopy(mode) {
  if (mode === "pending") return "Reconnecting…";
  if (mode === "busy") return "Live class is busy";
  if (mode === "stuck") return "Still reconnecting — Retry";
  return "";
}

/**
 * Which soft strip to paint for an outage that began at ``startedAt``.
 *
 * ``inflight`` stays blank until the pending delay, then "Reconnecting…".
 * ``busy`` shows the busy line immediately, then Retry after 4s.
 *
 * @param {number} startedAt Epoch ms, or 0 when there is no outage.
 * @param {number} now
 * @param {"ok"|"inflight"|"busy"} kind
 * @param {number} [pendingMs] Override pending threshold (students use 8s staleness).
 * @returns {"ok"|"pending"|"busy"|"stuck"}
 */
/**
 * Student stale-data pill timing (no stuck/retry branch).
 *
 * @param {number} startedAt
 * @param {number} now
 * @returns {"ok"|"pending"}
 */

/**
 * Student stale pill copy from confirmed submit vs queued unsent answer.
 *
 * @param {{submittedConfirmed?: boolean, queuedUnsent?: boolean}} ctx
 * @returns {string}
 */
export function studentStalePillCopy(ctx = {}) {
  if (ctx.queuedUnsent) return STUDENT_RECONNECT_QUEUED_COPY;
  if (ctx.submittedConfirmed) return STUDENT_RECONNECT_SAVED_COPY;
  return STUDENT_RECONNECT_BASE_COPY;
}

/**
 * Start (or keep) the staleness clock when live data stopped advancing.
 *
 * @param {number} staleSince
 * @param {number} now
 * @returns {number}
 */
export function markLiveDataStale(staleSince, now) {
  const t = Number(now) || Date.now();
  return staleSince > 0 ? staleSince : t;
}

/**
 * True when the neutral pill / delay note may show (threshold elapsed).
 *
 * @param {number} staleSince
 * @param {number} now
 * @param {number} thresholdMs
 * @returns {boolean}
 */
export function staleIndicatorShouldShow(staleSince, now, thresholdMs) {
  if (!staleSince) return false;
  return Math.max(0, Number(now) - Number(staleSince)) >= thresholdMs;
}

/**
 * Whether a fresh frame can hide the staleness indicator now.
 *
 * @param {number} pillShownAt Epoch ms when the indicator was painted, or 0.
 * @param {number} now
 * @param {number} [minVisibleMs]
 * @returns {{hideNow: boolean, deferMs: number}}
 */
export function staleIndicatorHidePlan(
  pillShownAt,
  now,
  minVisibleMs = STALE_INDICATOR_MIN_VISIBLE_MS,
) {
  if (!pillShownAt) return { hideNow: true, deferMs: 0 };
  const elapsed = Math.max(0, Number(now) - Number(pillShownAt));
  if (elapsed >= minVisibleMs) return { hideNow: true, deferMs: 0 };
  return { hideNow: false, deferMs: minVisibleMs - elapsed };
}

/**
 * Teacher delay note with optional age suffix.
 *
 * @param {number} staleSince
 * @param {number} now
 * @returns {string}
 */
export function teacherDelayNoteCopy(staleSince, now) {
  if (!staleSince) return TEACHER_DELAY_NOTE_COPY;
  const ageSec = Math.max(0, Math.floor((Number(now) - Number(staleSince)) / 1000));
  if (ageSec <= 0) return TEACHER_DELAY_NOTE_COPY;
  return `${TEACHER_DELAY_NOTE_COPY} · ${ageSec}s`;
}

export function studentStaleReconnectMode(startedAt, now) {
  if (!startedAt) return "ok";
  const elapsed = Math.max(0, Number(now) - Number(startedAt));
  if (elapsed >= STUDENT_STALENESS_PILL_MS) return "pending";
  return "ok";
}

export function reconnectMode(startedAt, now, kind, pendingMs = RECONNECT_PENDING_MS) {
  if (kind === "ok" || !startedAt) return "ok";
  const elapsed = Math.max(0, Number(now) - Number(startedAt));
  const pending = Math.max(0, Number(pendingMs) || RECONNECT_PENDING_MS);
  if (elapsed >= RECONNECT_STUCK_MS) return "stuck";
  if (kind === "busy") return "busy";
  if (elapsed >= pending) return "pending";
  return "ok";
}

/**
 * True when a snapshot may replace the last calm frame.
 *
 * Busy bodies never apply. An older ``state_seq`` is ignored so a lagged
 * worker cannot wipe a newer question stack.
 *
 * @param {any} payload
 * @param {number} lastGoodSeq Last applied sequence. ``0`` accepts the first frame.
 * @returns {boolean}
 */
export function shouldApplyLiveSnapshot(payload, lastGoodSeq) {
  if (isLiveStateBusy(payload)) return false;
  const raw = payload?.state_seq ?? payload?.teacher_state?.state_seq;
  if (raw == null || raw === "") return true;
  const seq = Number(raw);
  if (!Number.isFinite(seq)) return true;
  const last = Number(lastGoodSeq) || 0;
  return seq >= last;
}

/**
 * Path identity for an Artifact document.
 *
 * Absolute and relative URLs, and ``?role=teacher``, are the same ref.
 *
 * @param {unknown} raw
 * @returns {string}
 */
export function mediaRefPath(raw) {
  const text = String(raw || "").trim();
  if (!text) return "";
  try {
    const url = new URL(text, "https://lloves.local");
    return url.pathname || text.split("?")[0].split("#")[0];
  } catch (_err) {
    return text.split("#")[0].split("?")[0];
  }
}

/**
 * Mount key for one Artifact iframe.
 *
 * Polls may repeat the payload. The iframe stays up unless ``media_version``
 * or the ref path changes. A version that only repeats the path does not
 * count as a change, so adding the field cannot remount a live frame.
 *
 * @param {any} media
 * @param {string} [role] ``teacher`` or ``student`` for this iframe only.
 * @returns {string} Empty when there is no document to mount.
 */
export function mediaMountKey(media, role = "") {
  if (!media || typeof media !== "object") return "";
  const ref = mediaRefPath(
    media.ref || media.active_media_ref || media.url || media.file || ""
  );
  const versionRaw = media.media_version;
  const version =
    versionRaw == null || versionRaw === "" ? "" : String(versionRaw);
  if (!ref && !version) return "";
  const versionToken = !version || version === ref ? "" : version;
  return `${versionToken}|${ref}|${String(role || "")}`;
}

/**
 * Whether a poll or a teacher clear may touch the Artifact iframe.
 *
 * An empty next key keeps the mounted document. Callers pass
 * ``explicitClear`` only for a teacher clear, not for a poll that omitted
 * media. A different non-empty key is the only remount.
 *
 * @param {string} mountedKey Key of the document currently in the iframe.
 * @param {string} nextKey Key from this payload.
 * @param {boolean} [explicitClear] Teacher clear/unpublish, not a poll.
 * @returns {"keep"|"mount"|"clear"}
 */
export function artifactMountAction(mountedKey, nextKey, explicitClear = false) {
  const mounted = String(mountedKey || "");
  const next = String(nextKey || "");
  if (!next) {
    if (explicitClear && mounted) return "clear";
    return "keep";
  }
  if (next === mounted) return "keep";
  return "mount";
}