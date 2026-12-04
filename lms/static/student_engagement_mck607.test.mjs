/**
 * MCK-607: student ``/state`` retry abort, 10s cap, and engagement epoch guard.
 */

import assert from "node:assert/strict";
import { createEngagementEpochGuard, STUDENT_STATE_FETCH_MS } from "./student_engagement_epoch.js";
import { createStudentStatePoller, STUDENT_RETRY_FLOOR_MS } from "./student_state_poll_mck607.js";

assert.equal(STUDENT_STATE_FETCH_MS, 10000);

const guard = createEngagementEpochGuard();
guard.noteEngagementEpoch({
  live_session_id: 10,
  live_run_key: "run-a",
  me: { engagement_epoch: "5|1/1", engagement_rev: 5 },
});
assert.equal(
  guard.engagementEpochAdvances({
    live_session_id: 10,
    live_run_key: "run-a",
    me: { engagement_epoch: "5|1/1" },
  }),
  false
);
// Stale older-rev reply on the same session must not paint.
assert.equal(
  guard.engagementEpochAdvances({
    live_session_id: 10,
    live_run_key: "run-a",
    me: { engagement_epoch: "4|0/1", engagement_rev: 4 },
  }),
  false
);
// Same rev, different tier1 (server correction) still paints.
assert.equal(
  guard.engagementEpochAdvances({
    live_session_id: 10,
    live_run_key: "run-a",
    me: { engagement_epoch: "5|0/1", engagement_rev: 5 },
  }),
  true
);
// Higher rev with a lower tier1 (cleared vote) paints.
assert.equal(
  guard.engagementEpochAdvances({
    live_session_id: 10,
    live_run_key: "run-a",
    me: { engagement_epoch: "6|0/1", engagement_rev: 6 },
  }),
  true
);
// A new session (or rerun) at rev 1 is not blocked by the old higher rev.
assert.equal(
  guard.engagementEpochAdvances({
    live_session_id: 11,
    live_run_key: "run-b",
    me: { engagement_epoch: "1|0/0", engagement_rev: 1 },
  }),
  true
);
guard.noteEngagementEpoch({
  live_session_id: 11,
  live_run_key: "run-b",
  me: { engagement_epoch: "1|0/0", engagement_rev: 1 },
});
assert.equal(guard.snapshot().epoch, "1|0/0");
assert.equal(guard.snapshot().rev, 1);

// A news-wire push uses the same guard as /state (top-level postcard fields).
const pushGuard = createEngagementEpochGuard();
pushGuard.noteEngagementEpoch({
  live_session_id: 10,
  live_run_key: "run-a",
  me: { engagement_epoch: "5|1/1", engagement_rev: 5 },
});
assert.equal(
  pushGuard.engagementEpochAdvances({
    type: "engagement_self",
    student_id: 1,
    engagement: "0/1",
    group_engagement: "0/0",
    engagement_epoch: "4|0/1",
    engagement_rev: 4,
    live_session_id: 10,
    live_run_key: "run-a",
  }),
  false
);
assert.equal(
  pushGuard.engagementEpochAdvances({
    type: "engagement_self",
    student_id: 1,
    engagement: "1/1",
    group_engagement: "0/0",
    engagement_epoch: "6|1/1",
    engagement_rev: 6,
    live_session_id: 10,
    live_run_key: "run-a",
  }),
  true
);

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


assert.equal(STUDENT_RETRY_FLOOR_MS, 2000);

let retryFetches = 0;
let retryNow = 0;
const retryStarted = Date.now();
const retryPoller = createStudentStatePoller({
  fetchState() {
    retryFetches += 1;
    return Promise.resolve({
      ok: true,
      json: async () => ({}),
    });
  },
  onJson() {},
  noteBusy() {},
  getBackoffMs: () => 0,
  now: () => retryNow,
});
retryPoller.setBackoffMs(3000);
retryPoller.reissueOnce(); // t=0
await new Promise((r) => setTimeout(r, 20));
assert.equal(retryFetches, 1);
assert.ok(Date.now() - retryStarted < 200, "Retry must fetch immediately");
assert.equal(retryPoller.getBackoffMs(), 0);

retryNow = 500;
retryPoller.reissueOnce();
await new Promise((r) => setTimeout(r, 20));
assert.equal(retryFetches, 1, "Retry inside the 2s floor must not fetch again");

retryNow = 2100;
retryPoller.reissueOnce();
await new Promise((r) => setTimeout(r, 20));
assert.equal(retryFetches, 2, "Retry after the 2s floor must fetch once more");

console.log("ok");