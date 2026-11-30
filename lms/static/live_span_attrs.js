/**
 * MCK-571: map live timing fields to span attribute keys Sentry keeps on ingest.
 * Measurement only. Values stay numbers, booleans, and short fixed labels.
 */

/** @type {Record<string, string>} */
const RENAME = {
  "live.item_id": "live.qid",
  "live.text_ms": "text_ms",
  "live.ready_ms": "ready_ms",
  "live.update_ms": "update_ms",
  "live.rtt_ms": "rtt_ms",
  "live.paint_ms": "paint_ms",
  "live.images": "images",
  "live.images_loaded": "images_loaded",
  "live.timed_out": "timed_out",
  "live.via": "via",
  "live.kind": "kind",
  "live.action": "action",
  "live.status": "submit_status",
  "live.skew_ms": "skew_ms",
  "live.skew_rtt_ms": "skew_rtt_ms",
  "live.skew_known": "skew_known",
  "live.clamped": "clamped",
  "live.resolution_s": "resolution_s",
  "live.qid": "live.qid",
};

/** Prefixes allowed on outbound span attribute keys (privacy tests). */
export const SENTRY_SPAN_ATTR_PREFIXES = ["live.", "text_", "ready_", "via", "kind", "images", "timed_", "skew_", "submit_", "update_", "rtt_", "paint_", "resolution_", "clamped", "probe.", "skip_"];

/**
 * True when a key is an allowed live timing attribute name for Sentry.
 * @param {string} key
 * @returns {boolean}
 */
export function isAllowedSpanAttrKey(key) {
  const name = String(key || "");
  if (name === "via" || name === "kind" || name === "clamped") return true;
  return SENTRY_SPAN_ATTR_PREFIXES.some((prefix) => name.startsWith(prefix));
}

/**
 * Copy timing attrs under keys the live Sentry project accepts.
 * @param {Record<string, number|string|boolean>} attrs
 * @returns {Record<string, number|string|boolean>}
 */
export function sentrySpanAttributes(attrs) {
  /** @type {Record<string, number|string|boolean>} */
  const out = {};
  if (!attrs || typeof attrs !== "object") return out;
  for (const [key, raw] of Object.entries(attrs)) {
    if (raw === undefined || raw === null) continue;
    const dest = RENAME[key] || key;
    if (typeof raw === "number" && !Number.isFinite(raw)) continue;
    if (typeof raw === "string" && raw.length > 64) continue;
    out[dest] = raw;
  }
  return out;
}