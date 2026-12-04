import assert from "node:assert/strict";
import {
  answeredStackAriaLabel,
  finalizeAnsweredStack,
  itemCountsTowardStack,
  leftoverMinimizedBars,
  partitionAnsweredStack,
} from "./student_answered_stack.js";

const hasAnswered = (row) => Boolean(row?.my_response);
const reopened = new Set();

const items = [
  { id: 1, status: "active", my_response: { response: { choice: "A" } } },
  { id: 2, status: "active", students_minimized: true },
  { id: 3, status: "active" },
  { id: 4, status: "closed", my_response: { response: { choice: "B" } } },
];

assert.equal(itemCountsTowardStack(items[0], hasAnswered), true);
assert.equal(itemCountsTowardStack(items[3], hasAnswered), true);

const split = partitionAnsweredStack(items, 3, hasAnswered, reopened);
assert.deepEqual(
  split.onScreen.map((row) => row.id),
  [3]
);
assert.deepEqual(
  split.stack.map((row) => row.id),
  [1, 2, 4]
);
assert.equal(split.openMinimizedUnanswered, true);
assert.equal(answeredStackAriaLabel(3, false), "Show 3 answered questions");
assert.equal(answeredStackAriaLabel(1, true), "Hide answered questions");

// A lone answered MC stays in the pill; it is not pulled back on screen.
const loneAnswered = [{ id: 1, status: "active", my_response: { response: { choice: "C" } } }];
const loneSplit = partitionAnsweredStack(loneAnswered, 0, hasAnswered, reopened);
assert.deepEqual(loneSplit.onScreen.map((row) => row.id), []);
assert.deepEqual(loneSplit.stack.map((row) => row.id), [1]);
const loneFinal = finalizeAnsweredStack(loneSplit, { hasAnswered });
assert.deepEqual(loneFinal.onScreen.map((row) => row.id), []);
assert.deepEqual(loneFinal.stack.map((row) => row.id), [1]);

// Teacher-minimized answered MC also stays in the pill, with no leftover bar.
const minimizedAnswered = [
  {
    id: 1,
    status: "active",
    students_minimized: true,
    my_response: { response: { choice: "C" } },
  },
];
const minSplit = partitionAnsweredStack(minimizedAnswered, 0, hasAnswered, reopened);
const minFinal = finalizeAnsweredStack(minSplit, { hasAnswered });
assert.deepEqual(minFinal.stack.map((row) => row.id), [1]);
assert.deepEqual(minFinal.onScreen.map((row) => row.id), []);
const hiddenIds = new Set([...minFinal.stack, ...minFinal.onScreen].map((row) => String(row.id)));
assert.deepEqual(leftoverMinimizedBars(minimizedAnswered, hiddenIds).map((row) => row.id), []);

// Recover the focus row when partition left on-screen empty.
const recovered = finalizeAnsweredStack(
  { onScreen: [], stack: [items[2], items[0]], openMinimizedUnanswered: false },
  { hasAnswered, focusId: 3 }
);
assert.deepEqual(recovered.onScreen.map((row) => row.id), [3]);
assert.deepEqual(recovered.stack.map((row) => row.id), [1]);

// A lone closed board may stay on screen so Show-your-work ink remains visible.
const closedBoard = [{ id: 9, status: "closed", content: { answer_with: "board" } }];
const boardSplit = partitionAnsweredStack(closedBoard, 0, hasAnswered, reopened);
const boardFinal = finalizeAnsweredStack(boardSplit, {
  hasAnswered,
  keepOnScreen: (item) => String(item?.status || "") === "closed" && item?.content?.answer_with === "board",
});
assert.deepEqual(boardFinal.onScreen.map((row) => row.id), [9]);
assert.deepEqual(boardFinal.stack.map((row) => row.id), []);

console.log("ok");
