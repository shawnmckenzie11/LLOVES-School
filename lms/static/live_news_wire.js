/**
 * LiveNewsWire client. One EventSource per tab.
 *
 * The server taps stage, media version, and answer-landed. This module
 * does not reload, does not remount an Artifact, and does not invent a
 * second poll. Callers light-fetch the slice they already paint.
 */

import { artifactMountAction, mediaMountKey } from "./live_poll_feel.js";

/** Slow /state safety net when the wire is quiet or down. */
export const FALLBACK_POLL_MS = 20000;
/**
 * /state pace for a tab with no open stream: shed because this worker is
 * past a full class (30 students + the teacher, plus the reconnect
 * overlap), still connecting, or reconnecting. That tab hears no
 * postcards, so the slow 20s net would leave a published question or a
 * new joiner up to 20s late. This is the pre-wire student pace (#166
 * moved every tab to 20s).
 */
export const NO_STREAM_POLL_MS = 4000;

/**
 * True when this tab's news stream is open.
 *
 * The reconnect strip uses this. The shared board poll does not: a shown
 * board keeps polling whether or not a stream is open.
 * @param {{hasStream?: () => boolean}|null|undefined} wire
 * @returns {boolean}
 */
export function newsStreamOpen(wire) {
  return Boolean(wire) && typeof wire.hasStream === "function" && wire.hasStream();
}

/**
 * Fallback /state delay for one tab.
 * A tab holding an open stream is told about every change, so it polls
 * on the slow safety net. Any other tab polls at ``NO_STREAM_POLL_MS``.
 * @param {{hasStream?: () => boolean}|null|undefined} wire
 * @returns {number}
 */
export function fallbackPollMs(wire) {
  return newsStreamOpen(wire) ? FALLBACK_POLL_MS : NO_STREAM_POLL_MS;
}

/**
 * Student /state pace once End Live Class has run: the session is ended,
 * or the tab is on the celebrate screen (200 ``{celebrate: true, status:
 * "waiting"}``). No question can publish after End, so the tab only needs
 * a slow check for Quit / the next class instead of 4s forever (MCK-88 M1).
 */
export const ENDED_POLL_MS = 30000;

/**
 * True when a full student /state body says the class is over.
 * The tiny ``unchanged`` body carries neither field; callers keep the last value.
 * @param {any} payload
 * @returns {boolean}
 */
export function studentSessionOver(payload) {
  if (!payload || typeof payload !== "object") return false;
  return Boolean(payload.celebrate) || String(payload.status || "") === "ended";
}

/** Upward-only spread on the healthy student poll: base to base +20%. */
export const STUDENT_POLL_JITTER = 0.2;

/**
 * Minimal check-ins (MCK-620). While nothing changes, the safety poll
 * stretches: after ``QUIET_POLLS_BEFORE_BACKOFF`` unchanged polls in a row
 * each gap grows 1.5x up to a cap. Any change snaps it back to the base
 * pace: a full build, a pushed postcard, a manual Retry. A tab with an open
 * stream hears every change, so its cap is a minute. A tab with no stream
 * hears nothing, so its cap stays near the old pace.
 */
export const QUIET_POLLS_BEFORE_BACKOFF = 2;
export const QUIET_POLL_GROWTH = 1.5;
export const QUIET_POLL_CAP_STREAM_MS = 60000;
export const QUIET_POLL_CAP_NO_STREAM_MS = 8000;
export const QUIET_POLL_CAP_OVER_MS = 60000;

/**
 * Counter for unchanged polls in a row. ``quiet`` adds one; ``change``
 * (a full build, a postcard, a manual Retry) snaps it back to zero.
 * @returns {{readonly count: number, quiet: () => void, change: () => void}}
 */
export function createQuietStreak() {
  let count = 0;
  return {
    get count() {
      return count;
    },
    quiet() {
      count += 1;
    },
    change() {
      count = 0;
    },
  };
}

/**
 * Base poll gap after ``streak`` unchanged polls in a row.
 * @param {number} base Healthy gap before any backoff (ms).
 * @param {number} cap Longest allowed base gap (ms).
 * @param {number} streak Unchanged polls since the last change.
 * @returns {number}
 */
export function quietPollBaseMs(base, cap, streak) {
  const extra = Math.max(0, Math.floor(Number(streak) || 0) - QUIET_POLLS_BEFORE_BACKOFF);
  if (extra === 0) return base;
  return Math.min(Math.max(base, cap), Math.round(base * QUIET_POLL_GROWTH ** extra));
}

/**
 * Healthy student fallback delay, jittered so shed tabs that stalled
 * together do not re-align into bursts (MCK-88 L1).
 * Over: ``ENDED_POLL_MS``. Otherwise the stream-aware ``fallbackPollMs``.
 *
 * The jitter only adds time: ``base`` to ``base * 1.2`` (4–4.8 s shed,
 * 20–24 s streaming, 30–36 s over). The healthy poll never runs faster
 * than its base, so the 4 s shed floor holds. #186's ±20% reached 3.2 s
 * (Ops wave 9e22188: p5 3.3 s). Backoff keeps ``jitterPollDelay``.
 * @param {{hasStream?: () => boolean}|null|undefined} wire
 * @param {boolean} over ``studentSessionOver`` of the last full body.
 * @param {number} [rand] ``Math.random()`` stand-in for tests.
 * @param {number} [streak] Unchanged polls in a row; 0 keeps the base pace.
 * @returns {number}
 */
export function studentFallbackPollMs(wire, over, rand = Math.random(), streak = 0) {
  const cap = over
    ? QUIET_POLL_CAP_OVER_MS
    : newsStreamOpen(wire)
      ? QUIET_POLL_CAP_STREAM_MS
      : QUIET_POLL_CAP_NO_STREAM_MS;
  const base = quietPollBaseMs(over ? ENDED_POLL_MS : fallbackPollMs(wire), cap, streak);
  const unit = Math.min(1, Math.max(0, Number(rand) || 0));
  return base + Math.round(unit * base * STUDENT_POLL_JITTER);
}

/**
 * How far a class-wide ``/state`` after a pushed question is spread.
 * Thirty phones land in different 50 ms buckets instead of one instant.
 * The question itself is already on the postcard; this delay is only the
 * full snapshot (team turn, drafts).
 */
export const NEWS_STATE_SPREAD_MS = 3000;

/**
 * Delay before one tab's full ``/state`` after a push postcard.
 * ``rand`` 0 waits 0 ms. ``rand`` just under 1 waits ``NEWS_STATE_SPREAD_MS``.
 * Thirty phones land in different buckets across 0–3s (MCK-441).
 * Equal inputs stay equal so a test can prove the buckets do not collapse.
 * @param {number} [rand] Unit interval. Defaults to ``Math.random``.
 * @returns {number}
 */
export function newsStateDelayMs(rand = Math.random()) {
  const unit = Math.min(1, Math.max(0, Number(rand) || 0));
  const bucket = Math.min(29, Math.floor(unit * 30));
  return Math.round((bucket * NEWS_STATE_SPREAD_MS) / 29);
}

/** Soft line when a news-driven fetch is still out after ~800ms. */
export const CATCHING_UP_COPY = "Catching up…";

const LIGHT_TYPES = new Set([
  "state_seq",
  "stage",
  "slide",
  "active_media",
  "flags",
  "prompt",
  "response_landed",
  "flag_work",
  "board_ink",
  "board_show",
  "surface_show",
  "results_view",
  "google_slide",
  "engagement_self",
  "group_state",
]);

/**
 * Integer ``state_seq`` on a postcard, or null when the event has none.
 * @param {any} event
 * @returns {number|null}
 */
export function newsStateSeq(event) {
  if (!event || event.state_seq == null || event.state_seq === "") return null;
  const seq = Number(event.state_seq);
  return Number.isFinite(seq) ? seq : null;
}

/**
 * True when the postcard is older than the frame already painted.
 * Equal seq still applies: a response can land without bumping seq.
 * @param {any} event
 * @param {number} lastSeq
 * @returns {boolean}
 */
export function isStaleNews(event, lastSeq) {
  const seq = newsStateSeq(event);
  if (seq == null) return false;
  return seq < (Number(lastSeq) || 0);
}

/**
 * Busy / shed is a soft strip. Callers must not navigate or remount.
 * @param {any} event
 * @returns {boolean}
 */
export function newsSkipsReload(event) {
  if (!event || typeof event !== "object") return false;
  return event.type === "busy" || event.retry === true;
}

/**
 * True when the postcard paints in place and must not be collapsed by
 * the 40ms debounce. A later ``state_seq`` used to drop the question card.
 * @param {any} event
 * @returns {boolean}
 */
export function newsPaintsImmediately(event) {
  const type = String(event?.type || "");
  if (
    type === "board_ink" ||
    type === "board_show" ||
    type === "google_slide" ||
    type === "surface_show" ||
    type === "results_view" ||
    type === "engagement_self" ||
    type === "group_state"
  ) {
    return true;
  }
  return type === "prompt" && event?.card && typeof event.card === "object";
}

/**
 * True when the tab should light-fetch. Ping, hello, and busy do not.
 * @param {any} event
 * @returns {boolean}
 */
export function newsWantsLightFetch(event) {
  if (!event || newsSkipsReload(event)) return false;
  return LIGHT_TYPES.has(String(event.type || ""));
}

/**
 * Teacher board taps paint SubmitterLog / status chips in place.
 * @param {any} event
 * @returns {boolean}
 */
export function newsPaintsBoardInPlace(event) {
  const type = String(event?.type || "");
  return type === "response_landed" || type === "flag_work";
}

/**
 * True when an ``active_media`` postcard names the Artifact already mounted.
 * A different ``media_version`` or ``artifact_id`` is the only remount.
 * @param {any} event
 * @param {string|number|null} mountedVersion
 * @param {string|null} mountedArtifactId
 * @returns {boolean}
 */
export function newsKeepsArtifact(event, mountedVersion, mountedArtifactId) {
  if (!event || event.type !== "active_media") return true;
  const version = String(event.media_version ?? "");
  const artifact = String(event.artifact_id ?? "");
  return (
    version === String(mountedVersion ?? "") &&
    artifact === String(mountedArtifactId ?? "")
  );
}

/**
 * Compose the flicker lock with a news postcard.
 * Same version keeps the iframe. A version bump is a mount. Busy is keep.
 * @param {string} mountedKey
 * @param {any} event
 * @param {string} [role]
 * @returns {"keep"|"mount"|"clear"}
 */
export function newsArtifactAction(mountedKey, event, role = "") {
  if (!event || event.type === "busy" || event.type === "ping") return "keep";
  if (event.type !== "active_media") return "keep";
  const next = mediaMountKey(
    {
      media_version: event.media_version,
      artifact_id: event.artifact_id,
      ref: "",
    },
    role
  );
  if (!next) return "keep";
  return artifactMountAction(mountedKey, next, false);
}

/**
 * Open one SSE stream. Reconnect is the browser's, paced by the server
 * ``retry:`` field. ``stop`` closes it so a quit cannot leave the socket up.
 *
 * @param {number} sessionId
 * @param {{onNews?: (event: any) => void, onBusy?: (event: any) => void, onHello?: (event: any) => void, onUp?: () => void, onDown?: () => void}} handlers
 * @returns {{stop: () => void, noteSeq: (seq: number) => void, sessionId: number}}
 */
export function connectLiveNewsWire(sessionId, handlers) {
  const sid = Number(sessionId) || 0;
  let source = null;
  let stopped = false;
  let lastSeq = 0;
  let debounce = 0;
  /** @type {any} */
  let pending = null;

  /**
   * Parse one SSE message. Stale and busy never become a fetch.
   * @param {MessageEvent} message
   */
  function onFrame(message) {
    if (stopped) return;
    handlers.onUp?.();
    let event = null;
    try {
      event = JSON.parse(String(message.data || ""));
    } catch (_err) {
      return;
    }
    if (!event || typeof event !== "object") return;
    // MCK-627: the SSE id, so a phone can skip a replay its /state holds.
    const newsId = Number(message.lastEventId) || 0;
    if (newsId && event.type !== "hello" && event.type !== "ping") event.news_id = newsId;
    if (newsSkipsReload(event)) {
      pending = null;
      if (debounce) window.clearTimeout(debounce);
      debounce = 0;
      handlers.onBusy?.(event);
      return;
    }
    if (isStaleNews(event, lastSeq)) return;
    const seq = newsStateSeq(event);
    if (seq != null && seq > lastSeq) lastSeq = seq;
    if (event.type === "hello") {
      handlers.onHello?.(event);
      return;
    }
    if (!newsWantsLightFetch(event)) return;
    if (newsPaintsImmediately(event)) {
      handlers.onNews?.(event);
      return;
    }
    pending = event;
    if (debounce) return;
    debounce = window.setTimeout(() => {
      debounce = 0;
      const next = pending;
      pending = null;
      if (next) handlers.onNews?.(next);
    }, 40);
  }

  /**
   * Attach listeners for every catalogue name the server emits.
   * @param {EventSource} stream
   */
  function listen(stream) {
    const names = [
      "hello",
      "state_seq",
      "stage",
      "slide",
      "active_media",
      "flags",
      "prompt",
      "response_landed",
      "flag_work",
      "board_ink",
      "board_show",
      "surface_show",
      "results_view",
      "google_slide",
      "engagement_self",
      "group_state",
      "busy",
      "ping",
    ];
    names.forEach((name) => stream.addEventListener(name, onFrame));
    stream.onerror = () => {
      // The browser reconnects with Last-Event-ID. Do not reload.
      handlers.onDown?.();
    };
  }

  if (sid && typeof EventSource !== "undefined") {
    source = new EventSource(`/api/live/session/${sid}/events`, {
      withCredentials: true,
    });
    listen(source);
  }

  return {
    sessionId: sid,
    /**
     * Remember a seq applied from /state so an older tap is ignored.
     * @param {number} seq
     */
    noteSeq(seq) {
      const next = Number(seq) || 0;
      if (next > lastSeq) lastSeq = next;
    },
    /**
     * True while the EventSource is open.
     *
     * A tab still connecting, or one the server did not give a slot,
     * does not have a stream. Those tabs poll board ops instead.
     * @returns {boolean}
     */
    hasStream() {
      return Boolean(source && source.readyState === 1);
    },
    /** Close the stream. A late frame must not fetch. */
    stop() {
      stopped = true;
      pending = null;
      if (debounce) window.clearTimeout(debounce);
      debounce = 0;
      if (source) {
        source.close();
        source = null;
      }
    },
  };
}
