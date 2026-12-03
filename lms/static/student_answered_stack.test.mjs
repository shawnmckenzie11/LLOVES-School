import assert from "node:assert/strict";
import {
  answeredStackAriaLabel,
  itemCountsTowardStack,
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

console.log("ok");