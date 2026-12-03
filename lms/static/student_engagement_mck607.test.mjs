/**
 * MCK-607: student ``/state`` retry abort, 10s cap, and engagement epoch guard.
 */

import assert from "node:assert/strict";
import { createEngagementEpochGuard, STUDENT_STATE_FETCH_MS } from "./student_engagement_epoch.js";
import { createStudentStatePoller } from "./student_state_poll_mck607.js";

assert.equal(STUDENT_STATE_FETCH_MS, 10000);

const guard = createEngagementEpochGuard();
guard.noteEngagementEpoch({ me: { engagement_epoch: "3|0.5", engagement_rev: 3 } });
assert.equal(guard.engagementEpochAdvances({ me: { engagement_epoch: "3|0.5" } }), false);
assert.equal(
  guard.engagementEpochAdvances({ me: { engagement_epoch: "2|0.25", engagement_rev: 2 } }),
  true
);
guard.noteEngagementEpoch({ me: { engagement_epoch: "2|0.25", engagement_rev: 2 } });
assert.equal(guard.snapshot().epoch, "2|0.25");

let fetches = 0;
let aborts = 0;

const poller = createStudentStatePoller({
  fetchState(signal) {
    fetches += 1;
    if (fetches === 1) {
      return new Promise((_resolve, reject) => {
        signal?.addEventListener?.("abort", () => {
          aborts += 1;
          reject(new DOMException("aborted", "AbortError"));
        });
      });
    }
    return Promise.resolve({
      ok: true,
      json: async () => ({ me: { engagement: "1/1" } }),
    });
  },
  onJson() {},
  noteBusy() {},
  getBackoffMs: () => 1200,
});

poller.setBackoffMs(1200);
void poller.runOnce();
assert.equal(poller.inFlight, true);
poller.reissueOnce();
await new Promise((r) => setTimeout(r, 20));
assert.equal(aborts, 1);
assert.ok(fetches >= 2, `expected replacement fetch, got ${fetches}`);
assert.equal(poller.getBackoffMs(), 1200);

let hungAborts = 0;
let busyCalls = 0;
const hangPoller = createStudentStatePoller({
  fetchState(signal) {
    return new Promise((_resolve, reject) => {
      signal?.addEventListener?.("abort", () => {
        hungAborts += 1;
        reject(new DOMException("aborted", "AbortError"));
      });
    });
  },
  onJson() {},
  noteBusy() {
    busyCalls += 1;
  },
  getBackoffMs: () => 0,
});
hangPoller.setBackoffMs(900);
void hangPoller.runOnce();
await new Promise((r) => setTimeout(r, STUDENT_STATE_FETCH_MS + 80));
assert.equal(hungAborts, 1);
assert.ok(busyCalls >= 1);

console.log("ok");