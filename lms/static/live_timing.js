/**
 * MCK-522 / MCK-571: measure how long live-class updates take to reach a
 * student's screen. Measurement only. Nothing here changes what is fetched,
 * cached, or painted.
 *
 * Spans go through the existing browser Sentry (``sentry-live.js``), named
 * ``live.client.*`` so its sampler applies ``SENTRY_LIVE_TRACES_SAMPLE_RATE``.
 * Attributes are normalized in ``live_span_attrs.js`` for Sentry ingest.
 *
 * Clock skew: ``/api/student/state`` replies carry ``server_ms``. Each poll
 * gives one offset sample, ``server_ms - midpoint(send, receive)``, and the
 * sample with the smallest round trip wins.
 *
 * Spans:
 * - ``live.client.publish_to_paint``: publish stamp to stem plus images ready.
 * - ``live.client.close_to_paint``: close stamp to the closed card painted.
 * - ``live.client.minimize_to_paint``: minimize stamp to the dock painted.
 * - ``live.client.tally_update``: classmate answer to results repaint.
 * - ``live.client.submit_to_paint``: submit tap to answer repaint.
 * - ``live.client.portal_probe``: once per tab, SDK / DSN / sample diagnostic.
 */

import { sentrySpanAttributes } from "./live_span_attrs.js";

/** Longest offset sample we keep trusting, in ms. */
export const CLOCK_SAMPLE_MAX_AGE_MS = 10 * 60 * 1000;
/** Round trips slower than this give a useless offset, in ms. */
export const CLOCK_RTT_MAX_MS = 5000;
/** A card first seen later than this after its stamp is not a live arrival. */
export const MEASURE_MAX_AGE_MS = 120 * 1000;
/** Give up waiting for the snapshot and images after this long, in ms. */
export const READY_TIMEOUT_MS = 20 * 1000;
/** Same-answer window: a tally change this soon after our own submit is ours. */
export const OWN_SUBMIT_WINDOW_MS = 2000;
/** Most publishes tracked at once. */
export const PENDING_MAX = 40;
/** A measured span longer than this is a clock fault, not a delay. */
export const SPAN_MAX_MS = 10 * 60 * 1000;

/**
 * Find the ``<img>`` elements inside one lifecycle card.
 * @param {number} itemId
 * @returns {Array<{complete?: boolean, addEventListener?: Function}>}
 */
function defaultFindImages(itemId) {
  if (typeof document === "undefined") return [];
  return Array.from(
    document.querySelectorAll(`[data-live-card-id="${Number(itemId)}"] img`)
  );
}

/**
 * Run ``fn`` after the next animation frame, or soon if frames are unavailable.
 * @param {() => void} fn
 */
function defaultNextFrame(fn) {
  if (typeof requestAnimationFrame === "function") {
    requestAnimationFrame(() => fn());
    return;
  }
  setTimeout(fn, 0);
}

/**
 * Build one timing recorder. Tests inject the clock, Sentry, and DOM.
 * @param {{
 *   now?: () => number,
 *   sentry?: () => any,
 *   findImages?: (itemId: number) => any[],
 *   nextFrame?: (fn: () => void) => void,
 *   setTimer?: (fn: () => void, ms: number) => any,
 *   clearTimer?: (id: any) => void,
 *   isHidden?: () => boolean,
 * }} [deps]
 */
export function createLiveTiming(deps = {}) {
  const now = deps.now || (() => Date.now());
  const sentry = deps.sentry || (() => globalThis.Sentry);
  const findImages = deps.findImages || defaultFindImages;
  const nextFrame = deps.nextFrame || defaultNextFrame;
  const setTimer = deps.setTimer || ((fn, ms) => setTimeout(fn, ms));
  const clearTimer = deps.clearTimer || ((id) => clearTimeout(id));
  const isHidden =
    deps.isHidden ||
    (() => typeof document !== "undefined" && document.visibilityState === "hidden");

  /** @type {{offsetMs: number, rttMs: number, at: number}|null} */
  let clock = null;
  /** @type {Map<number, any>} */
  const pending = new Map();
  /** @type {Set<number>} */
  const done = new Set();
  /** @type {Map<number, any>} */
  const pendingClose = new Map();
  /** @type {Set<number>} */
  const closeDone = new Set();
  /** @type {Map<number, any>} */
  const pendingMinimize = new Map();
  /** @type {Set<number>} */
  const minimizeDone = new Set();
  /** @type {Map<number, string>} */
  const lastStatus = new Map();
  /** @type {Map<number, boolean>} */
  const lastMinimized = new Map();
  let snapshotSeen = false;
  let ownSubmitServerMs = 0;
  let lastTallyLandedMs = 0;
  let portalProbeSent = false;
  /** @type {Record<string, number>} */
  const skipCounts = {};
  /** @type {Array<{name: string, start: number, end: number, attrs: any}>} */
  const sent = [];

  /**
   * Count one skipped publish measurement with a fixed reason token.
   * @param {string} reason
   */
  function bumpSkip(reason) {
    const key = String(reason || "other").slice(0, 32);
    skipCounts[key] = (skipCounts[key] || 0) + 1;
  }

  /**
   * Record one clock-offset sample from a ``/state`` reply.
   * @param {number} sentAt Local ms just before the request.
   * @param {number} receivedAt Local ms when the reply arrived.
   * @param {number} serverMs ``server_ms`` from the reply body.
   */
  function noteClock(sentAt, receivedAt, serverMs) {
    try {
      const server = Number(serverMs);
      const rtt = Number(receivedAt) - Number(sentAt);
      if (!Number.isFinite(server) || server <= 0) return;
      if (!Number.isFinite(rtt) || rtt < 0 || rtt > CLOCK_RTT_MAX_MS) return;
      const offset = server - (Number(sentAt) + Number(receivedAt)) / 2;
      const stale = clock && Number(receivedAt) - clock.at > CLOCK_SAMPLE_MAX_AGE_MS;
      if (!clock || stale || rtt <= clock.rttMs) {
        clock = { offsetMs: offset, rttMs: rtt, at: Number(receivedAt) };
      }
    } catch (_err) {
      /* telemetry never breaks the page */
    }
  }

  /**
   * Map a server epoch ms onto this phone's clock.
   * @param {number} serverMs
   * @returns {number}
   */
  function toLocal(serverMs) {
    return clock ? serverMs - clock.offsetMs : serverMs;
  }

  /**
   * Apply attrs on a span when the SDK exposes setters.
   * @param {any} span
   * @param {Record<string, number|string|boolean>} attrs
   */
  function applySpanAttributes(span, attrs) {
    if (!span || !attrs) return;
    if (typeof span.setAttributes === "function") {
      span.setAttributes(attrs);
      return;
    }
    if (typeof span.setAttribute === "function") {
      for (const [key, value] of Object.entries(attrs)) {
        span.setAttribute(key, value);
      }
    }
  }

  /**
   * Send one span through Sentry when the SDK is present.
   * @param {string} name
   * @param {number} startMs Local epoch ms.
   * @param {number} endMs Local epoch ms.
   * @param {Record<string, number|string|boolean>} attrs
   * @returns {boolean}
   */
  function emit(name, startMs, endMs, attrs) {
    try {
      let end = Number(endMs);
      const start = Number(startMs);
      if (!Number.isFinite(start) || !Number.isFinite(end)) return false;
      const attributes = { ...attrs };
      if (end < start) {
        attributes["live.clamped"] = true;
        end = start;
      }
      if (end - start > SPAN_MAX_MS) {
        bumpSkip("span_too_long");
        return false;
      }
      attributes["live.skew_known"] = Boolean(clock);
      if (clock) {
        attributes["live.skew_ms"] = Math.round(clock.offsetMs);
        attributes["live.skew_rtt_ms"] = Math.round(clock.rttMs);
      }
      const payload = sentrySpanAttributes(attributes);
      sent.push({ name, start, end, attrs: payload });
      if (sent.length > 200) sent.shift();
      const client = sentry();
      if (!client || typeof client.startInactiveSpan !== "function") {
        bumpSkip("no_sdk");
        return false;
      }
      const span = client.startInactiveSpan({
        name,
        op: "live.client",
        startTime: start / 1000,
        forceTransaction: true,
        parentSpan: null,
        attributes: payload,
      });
      if (!span || typeof span.end !== "function") return false;
      applySpanAttributes(span, payload);
      span.end(end / 1000);
      return true;
    } catch (_err) {
      bumpSkip("emit_error");
      return false;
    }
  }

  /**
   * Start tracking one published item.
   * @param {number} itemId
   * @param {number} publishedServerMs
   * @param {"push"|"state"} via
   * @param {string} kind
   */
  function register(itemId, publishedServerMs, via, kind) {
    if (!itemId || done.has(itemId) || pending.has(itemId)) {
      if (itemId) bumpSkip("duplicate_publish");
      return;
    }
    if (!(publishedServerMs > 0)) {
      done.add(itemId);
      bumpSkip("missing_stamp");
      return;
    }
    const age = now() - toLocal(publishedServerMs);
    if (age > MEASURE_MAX_AGE_MS) {
      done.add(itemId);
      bumpSkip("stale_publish");
      return;
    }
    if (isHidden()) {
      done.add(itemId);
      bumpSkip("hidden_tab");
      return;
    }
    if (pending.size >= PENDING_MAX) {
      const oldest = pending.keys().next().value;
      finishItem(oldest, true);
      bumpSkip("evicted");
    }
    const entry = {
      itemId,
      publishedServerMs,
      via,
      kind: String(kind || ""),
      paintedAt: now(),
      frameAt: 0,
      sawSnapshot: via === "state",
      timedOut: false,
      timer: null,
      listening: new WeakSet(),
    };
    entry.timer = setTimer(() => {
      entry.timedOut = true;
      checkItem(itemId);
    }, READY_TIMEOUT_MS);
    pending.set(itemId, entry);
    nextFrame(() => {
      entry.frameAt = now();
      checkItem(itemId);
    });
  }

  /**
   * Track close-to-paint for one item.
   * @param {number} itemId
   * @param {number} closedServerMs
   * @param {"push"|"state"} via
   */
  function registerClose(itemId, closedServerMs, via) {
    if (!itemId || closeDone.has(itemId) || pendingClose.has(itemId)) return;
    if (!(closedServerMs > 0)) {
      bumpSkip("close_missing_stamp");
      return;
    }
    const age = now() - toLocal(closedServerMs);
    if (age > MEASURE_MAX_AGE_MS) {
      closeDone.add(itemId);
      bumpSkip("close_stale");
      return;
    }
    if (isHidden()) {
      closeDone.add(itemId);
      bumpSkip("close_hidden");
      return;
    }
    pendingClose.set(itemId, {
      itemId,
      stampServerMs: closedServerMs,
      via,
      paintedAt: 0,
    });
    nextFrame(() => {
      const entry = pendingClose.get(itemId);
      if (!entry) return;
      entry.paintedAt = now();
      finishClose(itemId);
    });
  }

  /**
   * Track minimize-to-paint for one item.
   * @param {number} itemId
   * @param {number} eventServerMs
   * @param {"push"|"state"} via
   */
  function registerMinimize(itemId, eventServerMs, via) {
    if (!itemId || minimizeDone.has(itemId) || pendingMinimize.has(itemId)) return;
    if (!(eventServerMs > 0)) {
      bumpSkip("minimize_missing_stamp");
      return;
    }
    const age = now() - toLocal(eventServerMs);
    if (age > MEASURE_MAX_AGE_MS) {
      minimizeDone.add(itemId);
      bumpSkip("minimize_stale");
      return;
    }
    if (isHidden()) {
      minimizeDone.add(itemId);
      bumpSkip("minimize_hidden");
      return;
    }
    pendingMinimize.set(itemId, {
      itemId,
      stampServerMs: eventServerMs,
      via,
      paintedAt: 0,
    });
    nextFrame(() => {
      const entry = pendingMinimize.get(itemId);
      if (!entry) return;
      entry.paintedAt = now();
      finishMinimize(itemId);
    });
  }

  /**
   * Finish one item when its snapshot and images are in, or on timeout.
   * @param {number} itemId
   */
  function checkItem(itemId) {
    try {
      const entry = pending.get(itemId);
      if (!entry || !entry.frameAt) return;
      if (!entry.sawSnapshot && !entry.timedOut) return;
      const images = findImages(itemId) || [];
      const unsettled = images.filter((img) => !img.complete);
      if (unsettled.length && !entry.timedOut) {
        for (const img of unsettled) {
          if (entry.listening.has(img) || typeof img.addEventListener !== "function") continue;
          entry.listening.add(img);
          img.addEventListener("load", () => checkItem(itemId), { once: true });
          img.addEventListener("error", () => checkItem(itemId), { once: true });
        }
        return;
      }
      finishItem(itemId, false);
    } catch (_err) {
      pending.delete(itemId);
    }
  }

  /**
   * Emit the publish-to-paint span for one item and stop tracking it.
   * @param {number} itemId
   * @param {boolean} dropped True when evicted unfinished.
   */
  function finishItem(itemId, dropped) {
    const entry = pending.get(itemId);
    if (!entry) return;
    pending.delete(itemId);
    done.add(itemId);
    if (entry.timer) clearTimer(entry.timer);
    if (dropped) return;
    const images = findImages(itemId) || [];
    const loaded = images.filter((img) => img.complete).length;
    const start = toLocal(entry.publishedServerMs);
    const textAt = entry.frameAt || entry.paintedAt;
    const readyAt = now();
    const attrs = {
      "live.item_id": itemId,
      "live.via": entry.via,
      "live.kind": entry.kind,
      "live.text_ms": Math.round(textAt - start),
      "live.images": images.length,
      "live.images_loaded": loaded,
      "live.timed_out": entry.timedOut,
    };
    if (!entry.timedOut) attrs["live.ready_ms"] = Math.round(readyAt - start);
    emit("live.client.publish_to_paint", start, entry.timedOut ? textAt : readyAt, attrs);
  }

  /**
   * Emit close-to-paint for one item.
   * @param {number} itemId
   */
  function finishClose(itemId) {
    const entry = pendingClose.get(itemId);
    if (!entry || !entry.paintedAt) return;
    pendingClose.delete(itemId);
    closeDone.add(itemId);
    const start = toLocal(entry.stampServerMs);
    const end = entry.paintedAt;
    emit("live.client.close_to_paint", start, end, {
      "live.item_id": itemId,
      "live.via": entry.via,
      "live.paint_ms": Math.round(end - start),
    });
  }

  /**
   * Emit minimize-to-paint for one item.
   * @param {number} itemId
   */
  function finishMinimize(itemId) {
    const entry = pendingMinimize.get(itemId);
    if (!entry || !entry.paintedAt) return;
    pendingMinimize.delete(itemId);
    minimizeDone.add(itemId);
    const start = toLocal(entry.stampServerMs);
    const end = entry.paintedAt;
    emit("live.client.minimize_to_paint", start, end, {
      "live.item_id": itemId,
      "live.via": entry.via,
      "live.paint_ms": Math.round(end - start),
    });
  }

  /**
   * Walk lifecycle rows for close and minimize transitions.
   * @param {any[]} items
   */
  function noteLifecycleTransitions(items) {
    if (!Array.isArray(items)) return;
    for (const item of items) {
      const id = Number(item && item.id) || 0;
      if (!id) continue;
      const status = String(item.status || "active");
      const prev = lastStatus.get(id);
      lastStatus.set(id, status);
      if (status === "closed" && prev === "active") {
        registerClose(id, Number(item.closed_ms) || 0, "state");
      }
      const minimized = Boolean(item.students_minimized);
      const wasMin = lastMinimized.get(id);
      lastMinimized.set(id, minimized);
      if (minimized && wasMin === false) {
        const stamp =
          Number(item.settings_ms) ||
          Number(item.updated_ms) ||
          Number(item.closed_ms) ||
          0;
        registerMinimize(id, stamp, "state");
      }
    }
  }

  /**
   * A pushed question card was painted from the news postcard.
   * @param {{item_id?: number, published_ms?: number, kind?: string}} card
   */
  function notePush(card) {
    try {
      const itemId = Number(card && card.item_id) || 0;
      const published = Number(card && card.published_ms) || 0;
      if (!itemId) return;
      if (!published) {
        bumpSkip("missing_stamp");
        return;
      }
      register(itemId, published, "push", card.kind);
    } catch (_err) {
      /* ignore */
    }
  }

  /**
   * A full ``/state`` snapshot was painted.
   * @param {any} payload
   */
  function noteSnapshot(payload) {
    try {
      const items = Array.isArray(payload && payload.active_questions)
        ? payload.active_questions
        : [];
      const closed = Array.isArray(payload && payload.closed_results)
        ? payload.closed_results
        : [];
      const all = items.concat(closed);
      if (!snapshotSeen) {
        snapshotSeen = true;
        for (const item of all) {
          const id = Number(item && item.id) || 0;
          if (!id) continue;
          const status = String(item.status || "active");
          done.add(id);
          if (status === "closed") closeDone.add(id);
          if (item.students_minimized) minimizeDone.add(id);
          lastStatus.set(id, status);
          lastMinimized.set(id, Boolean(item.students_minimized));
        }
        bumpSkip("seed_snapshot");
        return;
      }
      for (const item of items) {
        const id = Number(item && item.id) || 0;
        if (!id || String(item.status || "active") !== "active") continue;
        if (pending.has(id)) {
          pending.get(id).sawSnapshot = true;
          checkItem(id);
          continue;
        }
        const kind = item.content && item.content.type ? item.content.type : "";
        register(id, Number(item.published_ms) || 0, "state", kind);
      }
      noteLifecycleTransitions(all);
    } catch (_err) {
      /* ignore */
    }
  }

  /**
   * Teacher minimize or show/hide from a ``results_view`` postcard.
   * @param {{item_id?: number| string, minimized?: number|boolean, event_ms?: number}} event
   */
  function noteResultsView(event) {
    try {
      if (!event) return;
      const itemId = Number(event.item_id) || 0;
      if (!itemId) return;
      if (Object.prototype.hasOwnProperty.call(event, "closed")) {
        const closed = Number(event.closed) === 1 || event.closed === true;
        if (closed) {
          const closeStamp = Number(event.event_ms) || 0;
          if (closeStamp > 0) registerClose(itemId, closeStamp, "push");
        }
      }
      if (!Object.prototype.hasOwnProperty.call(event, "minimized")) return;
      const minimized = Number(event.minimized) === 1 || event.minimized === true;
      if (!minimized) return;
      const stamp = Number(event.event_ms) || 0;
      if (stamp > 0) registerMinimize(itemId, stamp, "push");
    } catch (_err) {
      /* ignore */
    }
  }

  /**
   * An unchanged poll brought a thin results patch that was just painted.
   * @param {{tally_at_ms?: number}} body
   */
  function noteTallyPatch(body) {
    try {
      const landed = Number(body && body.tally_at_ms) || 0;
      if (!landed || landed === lastTallyLandedMs) return;
      lastTallyLandedMs = landed;
      if (ownSubmitServerMs && landed <= ownSubmitServerMs + OWN_SUBMIT_WINDOW_MS) return;
      nextFrame(() => {
        const start = toLocal(landed);
        const end = now();
        emit("live.client.tally_update", start, end, {
          "live.update_ms": Math.round(end - start),
          "live.resolution_s": 1,
        });
      });
    } catch (_err) {
      /* ignore */
    }
  }

  /**
   * This student's own submit was acknowledged.
   * @param {{startedAt: number, ackedAt: number, paintedAt: number, status: number, action: string}} info
   */
  function noteSubmit(info) {
    try {
      ownSubmitServerMs = clock ? info.ackedAt + clock.offsetMs : info.ackedAt;
      emit("live.client.submit_to_paint", info.startedAt, info.paintedAt, {
        "live.action": String(info.action || "individual"),
        "live.status": Number(info.status) || 0,
        "live.rtt_ms": Math.round(info.ackedAt - info.startedAt),
        "live.paint_ms": Math.round(info.paintedAt - info.ackedAt),
      });
    } catch (_err) {
      /* ignore */
    }
  }

  /**
   * Once per tab: record whether Sentry can emit ``live.client`` spans.
   * @param {{hasSdk?: boolean, hasDsn?: boolean, liveRate?: number}} probe
   */
  function notePortalProbe(probe) {
    try {
      if (portalProbeSent) return;
      portalProbeSent = true;
      const at = now();
      const rate = Number(probe && probe.liveRate);
      const attrs = {
        "probe.sdk": probe && probe.hasSdk ? 1 : 0,
        "probe.dsn": probe && probe.hasDsn ? 1 : 0,
        "probe.sample_known": Number.isFinite(rate) && rate >= 0 ? 1 : 0,
      };
      if (Number.isFinite(rate) && rate >= 0) attrs["probe.sample"] = rate;
      for (const [key, count] of Object.entries(skipCounts)) {
        if (count > 0) attrs[`skip_${key}`] = count;
      }
      emit("live.client.portal_probe", at, at, attrs);
    } catch (_err) {
      /* ignore */
    }
  }

  /**
   * Drop all state. Tests and a new live session use this.
   */
  function reset() {
    for (const entry of pending.values()) {
      if (entry.timer) clearTimer(entry.timer);
    }
    pending.clear();
    done.clear();
    pendingClose.clear();
    closeDone.clear();
    pendingMinimize.clear();
    minimizeDone.clear();
    lastStatus.clear();
    lastMinimized.clear();
    clock = null;
    snapshotSeen = false;
    ownSubmitServerMs = 0;
    lastTallyLandedMs = 0;
    portalProbeSent = false;
    Object.keys(skipCounts).forEach((key) => delete skipCounts[key]);
    sent.length = 0;
  }

  return {
    noteClock,
    notePush,
    noteSnapshot,
    noteResultsView,
    noteTallyPatch,
    noteSubmit,
    notePortalProbe,
    reset,
    toLocal,
    /** @returns {Record<string, number>} Skipped publish reasons seen this tab. */
    skipCounts: () => ({ ...skipCounts }),
    /** @returns {Array<any>} Spans handed to Sentry, newest last. */
    emitted: () => sent.slice(),
    /** @returns {number} Items still waiting on a snapshot or images. */
    pendingCount: () => pending.size,
  };
}

/** The recorder the student portal uses. */
export const liveTiming = createLiveTiming();