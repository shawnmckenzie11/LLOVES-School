import { strict as assert } from "node:assert";
import {
  liveCardInputsLocked,
  rankSubmitReadyWhenUnlocked,
} from "./live_close_lock.js";

assert.equal(liveCardInputsLocked({ dataset: { liveCardStatus: "closed" } }), true);
assert.equal(liveCardInputsLocked({ dataset: { liveInputsLocked: "1" } }), true);
assert.equal(liveCardInputsLocked({ dataset: { liveCardStatus: "active" } }), false);
assert.equal(rankSubmitReadyWhenUnlocked({ dataset: { liveCardStatus: "closed" } }, true), false);
assert.equal(rankSubmitReadyWhenUnlocked({ dataset: { liveCardStatus: "active" } }, true), true);

console.log("live_close_lock.test.mjs ok");