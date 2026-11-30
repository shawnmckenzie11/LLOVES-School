/**
 * MCK-571: unit tests for live_span_attrs.js attribute payload shapes.
 */
import { isAllowedSpanAttrKey, sentrySpanAttributes } from "./live_span_attrs.js";

function fail(message) {
  console.error(message);
  process.exit(1);
}

function assert(cond, message) {
  if (!cond) fail(message);
}

const publish = sentrySpanAttributes({
  "live.item_id": 42,
  "live.text_ms": 100,
  "live.ready_ms": 250,
  "live.via": "push",
  "live.kind": "mc",
  "live.images": 2,
  "live.images_loaded": 2,
  "live.timed_out": false,
  "live.skew_known": true,
  "live.skew_ms": 12,
  "live.skew_rtt_ms": 40,
});

assert(publish["live.qid"] === 42, "item id becomes live.qid");
assert(!("live.item_id" in publish), "live.item_id must not be sent");
assert(publish.text_ms === 100 && publish.ready_ms === 250, "timing ms keys");
assert(publish.via === "push" && publish.kind === "mc", "labels");
assert(Object.keys(publish).every(isAllowedSpanAttrKey), "publish keys allowed");

const submit = sentrySpanAttributes({
  "live.action": "individual",
  "live.status": 200,
  "live.rtt_ms": 80,
  "live.paint_ms": 15,
});
assert(submit.action === "individual" && submit.submit_status === 200, "submit fields");

const probe = sentrySpanAttributes({
  "probe.sdk": 1,
  "probe.dsn": 1,
  "probe.sample": 0.25,
});
assert(probe["probe.sdk"] === 1, "probe attrs pass through");

console.log("ok");