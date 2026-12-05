/**
 * MCK-627: apply a postcard on the phone instead of reloading /state.
 *
 * Pure rules, no DOM. student-portal.js owns the payload and the paint;
 * this module decides whether a push may paint, whether the phone may
 * swap one stamp part, and when the 180 s valve forces a full build.
 * The server stays the authority: a phone never computes correctness,
 * points, or a card the server did not send.
 */

/** A phone that only applied pushes takes one full /state after this long. */
export const PUSH_VALVE_MS = 180000;

/**
 * Every news kind, and how a student phone handles it after MCK-627.
 * ``apply``: painted from the postcard, no /state.
 * ``refetch:<reason>``: one jittered /state, with the reason it stays.
 * ``none``: not a screen change.
 * ``deny``: never reaches a student stream.
 */
export const POSTCARD_INVENTORY = Object.freeze({
  hello: "none",
  ping: "none",
  busy: "none",
  group_state: "apply",
  results_view: "apply",
  surface_show: "apply",
  google_slide: "apply",
  engagement_self: "apply",
  board_ink: "apply",
  board_show: "apply",
  prompt: "refetch:card_then_full_question",
  state_seq: "refetch:teacher_state_changed",
  stage: "refetch:stage_body_too_large",
  slide: "refetch:slide_body_too_large",
  active_media: "refetch:artifact_mount_rules",
  flags: "refetch:flag_body_not_on_wire",
  response_landed: "refetch:id_only_tap",
  flag_work: "deny",
});

/**
 * Kinds a ``/state`` snapshot fully covers. A fresh stream replays the
 * ring; one of these at or below the snapshot's ``news_tip`` is skipped
 * (no repaint over newer data, no extra /state). Board ink, slides, and
 * engagement have their own channels and are not in this list.
 */
export const SNAPSHOT_KINDS = new Set([
  "group_state",
  "results_view",
  "surface_show",
  "prompt",
  "response_landed",
  "state_seq",
  "stage",
  "slide",
  "active_media",
  "flags",
]);

/**
 * Inventory entry for one kind. Unknown kinds refetch once.
 * @param {string} kind
 * @returns {string}
 */
export function postcardHandling(kind) {
  return POSTCARD_INVENTORY[String(kind || "")] || "refetch:unknown_kind";
}

/**
 * Applied vs fallback counts per postcard kind.
 * @returns {{applied: (kind: string) => void, fallback: (kind: string, reason: string) => void, snapshot: () => any}}
 */
export function createPushCounts() {
  /** @type {Record<string, {applied: number, fallback: Record<string, number>}>} */
  const rows = {};
  const row = (kind) => {
    const key = String(kind || "unknown");
    if (!rows[key]) rows[key] = { applied: 0, fallback: {} };
    return rows[key];
  };
  return {
    applied(kind) {
      row(kind).applied += 1;
    },
    fallback(kind, reason) {
      const r = row(kind);
      const why = String(reason || "unknown");
      r.fallback[why] = (r.fallback[why] || 0) + 1;
    },
    snapshot() {
      return JSON.parse(JSON.stringify(rows));
    },
  };
}

/**
 * Split ``class.group.self`` from /state. Anything else is no parts.
 * @param {unknown} text
 * @returns {{c: string, g: string, s: string} | null}
 */
export function parseStampParts(text) {
  const raw = String(text || "");
  const bits = raw.split(".");
  if (bits.length !== 3 || !bits.every((b) => /^[0-9a-f]{16}$/.test(b))) return null;
  return { c: bits[0], g: bits[1], s: bits[2] };
}

/**
 * The phone's stamp parts and the rules for swapping one from a push.
 *
 * A part is swapped only while the stream has been continuous since the
 * last full /state, nothing is waiting on a refetch, and the phone holds
 * exactly the part the push replaces. Any break drops swapped parts, so
 * the next poll sends the plain stamp and the server rebuilds.
 */
export function createStampChain() {
  /** @type {{c: string, g: string, s: string} | null} */
  let parts = null;
  let continuous = false;
  let swapped = false;
  let refetchPending = false;
  let lastFullAt = 0;
  let valveBuilds = 0;
  let valveDue = false;
  /** Newest postcard id this phone's screen already holds. */
  let seenNews = 0;
  return {
    /**
     * A real /state landed (full or unchanged).
     * @param {unknown} stampParts ``stamp_parts`` from the reply.
     * @param {boolean} streamOpen Whether the news stream is open now.
     * @param {number} now ms clock.
     * @param {boolean} full A rebuilt payload (not ``unchanged``).
     * @param {unknown} [newsTip] ``news_tip``: newest postcard id read
     *   before the server answered.
     */
    noteState(stampParts, streamOpen, now, full, newsTip) {
      const next = parseStampParts(stampParts);
      // An unchanged reply omits the parts: they match what the phone sent.
      if (next || full) parts = next;
      refetchPending = false;
      const tip = Number(newsTip) || 0;
      if (tip > seenNews) seenNews = tip;
      if (full) {
        swapped = false;
        valveDue = false;
        lastFullAt = now;
        continuous = Boolean(streamOpen) && Boolean(next);
      } else if (!streamOpen) {
        continuous = false;
      }
    },
    /**
     * A new stream with no Last-Event-ID. It replays the ring, so nothing
     * after this phone's last /state is lost unless the ring already
     * pruned past it (``floor``).
     * @param {unknown} floor ``hello.floor`` (0 when nothing was pruned).
     * @returns {boolean} True when the phone stays continuous.
     */
    freshStream(floor) {
      if (parts && seenNews >= (Number(floor) || 0)) {
        continuous = true;
        return true;
      }
      this.breakContinuity();
      return false;
    },
    /**
     * A replayed postcard this phone's screen already holds.
     * @param {unknown} newsId SSE id of the postcard.
     */
    isCovered(newsId) {
      const id = Number(newsId) || 0;
      return id > 0 && id <= seenNews;
    },
    /** @param {unknown} newsId SSE id of a postcard just painted. */
    noteApplied(newsId) {
      const id = Number(newsId) || 0;
      if (id > seenNews) seenNews = id;
    },
    /** The stream broke (resync, busy, error without resume). */
    breakContinuity() {
      continuous = false;
      if (swapped) parts = null;
      swapped = false;
    },
    /** A postcard needs a /state; do not swap until it lands. */
    markRefetch() {
      refetchPending = true;
    },
    /**
     * Swap one part from a push.
     * @param {"c"|"g"} which Class or group part. The self part never travels.
     * @param {{prev?: string, next?: string} | null | undefined} pair
     * @returns {boolean} True when swapped.
     */
    trySwap(which, pair) {
      return this.swap(which, pair) === "swapped";
    },
    /**
     * Swap one part and say why not when it does not.
     * @param {"c"|"g"} which
     * @param {{prev?: string, next?: string} | null | undefined} pair
     * @returns {"swapped"|"off"|"gap"} ``off``: no chain right now (the
     * next poll rebuilds anyway). ``gap``: this phone missed a postcard.
     */
    swap(which, pair) {
      if (which !== "c" && which !== "g") return "off";
      if (!parts || !continuous || refetchPending || !pair) return "off";
      const prev = String(pair.prev || "");
      const next = String(pair.next || "");
      if (!/^[0-9a-f]{16}$/.test(prev) || !/^[0-9a-f]{16}$/.test(next)) return "off";
      if (parts[which] === next) return "swapped";
      if (parts[which] !== prev) return "gap";
      parts = { ...parts, [which]: next };
      swapped = true;
      return "swapped";
    },
    /**
     * Query fields for the next poll. Past the valve with swapped parts,
     * the stamp is left off once (one full build), and the count goes up.
     * @param {string} stamp Combined stamp from the last /state.
     * @param {number} now ms clock.
     * @returns {{stamp?: string, parts?: string, valve: boolean}}
     */
    pollFields(stamp, now) {
      if (swapped && now - lastFullAt >= PUSH_VALVE_MS) {
        valveBuilds += 1;
        valveDue = true;
        return { valve: true };
      }
      /** @type {{stamp?: string, parts?: string, valve: boolean}} */
      const out = { valve: false };
      if (stamp) out.stamp = stamp;
      if (stamp && parts) out.parts = `${parts.c}.${parts.g}.${parts.s}`;
      return out;
    },
    snapshot() {
      return { parts, continuous, swapped, refetchPending, lastFullAt, valveBuilds, valveDue, seenNews };
    },
  };
}

/**
 * Whether a ``group_state`` may paint this item's card.
 * @param {any} event The postcard (``item_id``, ``group_rev``, ``card``).
 * @param {{row: any, closed: boolean, lastRev: number, inflight: boolean}} ctx
 * @returns {string} ``apply``, ``ignore:<why>``, ``buffer``, or ``refetch:<why>``.
 */
export function groupStateDecision(event, ctx) {
  const card = event && typeof event === "object" ? event.card : null;
  const rev = Number(event && event.group_rev) || 0;
  if (!card || typeof card !== "object" || !rev) return "refetch:bad_card";
  if (ctx.closed) return "ignore:closed";
  if (!ctx.row) return "refetch:no_row";
  if (String(ctx.row.status || "") === "closed") return "ignore:closed";
  if (rev <= (Number(ctx.lastRev) || 0)) return "ignore:older";
  if (ctx.inflight) return "buffer";
  return "apply";
}

/**
 * A reveal moves this phone's own score. The score comes from the
 * server, so the phone takes one jittered /state and paints the reveal
 * with it (class tallies never show before the own score).
 * @param {any} item Lifecycle row on this phone.
 * @param {any} event ``results_view`` postcard.
 * @returns {boolean}
 */
export function revealWaitsForServerScore(item, event) {
  if (!item || !event) return false;
  const reveal = Number(event.reveal) === 1 || event.reveal === true;
  if (!reveal || item.show_answer) return false;
  return Boolean(item.my_response || item.group_submit);
}
