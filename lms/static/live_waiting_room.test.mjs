import { strict as assert } from "node:assert";
import { shouldHideStudentWaitLine } from "./live_waiting_room.js";

assert.equal(
  shouldHideStudentWaitLine({
    celebrating: false,
    welcomeOn: false,
    hasPrompt: false,
    hasLifecycleQuestion: true,
    waitingRoom: true,
    hasMedia: false,
    meetOn: false,
  }),
  true
);
assert.equal(
  shouldHideStudentWaitLine({
    celebrating: false,
    welcomeOn: false,
    hasPrompt: false,
    hasLifecycleQuestion: false,
    waitingRoom: true,
    hasMedia: false,
    meetOn: false,
  }),
  false
);

console.log("live_waiting_room.test.mjs ok");