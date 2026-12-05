import assert from "node:assert/strict";
import {
  ANSWERED_COPY,
  answeredKindLabel,
  answeredRowChip,
  answeredRowTitle,
  answeredStackAriaLabel,
  answeredStackStorageKey,
  finalizeAnsweredStack,
  itemCountsTowardStack,
  leftoverMinimizedBars,
  partitionAnsweredStack,
  shouldAutoCollapseAnsweredList,
  sortAnsweredListRows,
  stillOpenCount,
  toAnsweredListRow,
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
assert.equal(ANSWERED_COPY.rowLabel, "Answered questions");
assert.equal(ANSWERED_COPY.stillOpenLine(2), "2 still open");
assert.equal(ANSWERED_COPY.stillOpenChip, "Still open");
assert.equal(ANSWERED_COPY.answeredChip, "Answered");
assert.equal(ANSWERED_COPY.closedChip, "Closed");
assert.equal(answeredStackAriaLabel(3, false, 1), "Answered questions, 1 still open");
assert.equal(answeredStackAriaLabel(3, true, 1), "Answered questions");

assert.equal(answeredKindLabel("mc"), "Multiple choice");
assert.equal(answeredRowTitle({ n: 3, kind: "Multiple choice" }), "Q3 · Multiple choice");

const loneAnswered = [{ id: 1, status: "active", content: { type: "mc" }, my_response: { response: { choice: "C" } } }];
const loneSplit = partitionAnsweredStack(loneAnswered, 0, hasAnswered, reopened);
const loneFinal = finalizeAnsweredStack(loneSplit, { hasAnswered });
assert.deepEqual(loneFinal.onScreen.map((row) => row.id), []);
assert.deepEqual(loneFinal.stack.map((row) => row.id), [1]);

const minimizedAnswered = [
  {
    id: 1,
    status: "active",
    students_minimized: true,
    content: { type: "mc" },
    my_response: { response: { choice: "C" } },
  },
];
const minSplit = partitionAnsweredStack(minimizedAnswered, 0, hasAnswered, reopened);
const minFinal = finalizeAnsweredStack(minSplit, { hasAnswered });
const hiddenIds = new Set(minFinal.stack.map((row) => String(row.id)));
assert.deepEqual(leftoverMinimizedBars(minimizedAnswered, hiddenIds, false), []);
assert.deepEqual(leftoverMinimizedBars(minimizedAnswered, hiddenIds, true), []);

const recovered = finalizeAnsweredStack(
  { onScreen: [], stack: [items[2], items[0]], openMinimizedUnanswered: false },
  { hasAnswered, focusId: 3 }
);
assert.deepEqual(recovered.onScreen.map((row) => row.id), [3]);
assert.deepEqual(recovered.stack.map((row) => row.id), [1]);

const closedBoard = [{ id: 9, status: "closed", content: { answer_with: "board" } }];
const boardSplit = partitionAnsweredStack(closedBoard, 0, hasAnswered, reopened);
const boardFinal = finalizeAnsweredStack(boardSplit, {
  hasAnswered,
  keepOnScreen: (item) => String(item?.status || "") === "closed" && item?.content?.answer_with === "board",
});
assert.deepEqual(boardFinal.onScreen.map((row) => row.id), [9]);

// A just-closed MC stays on screen when keepOnScreen says so, so Close can lock it.
const closedMc = [{ id: 8, status: "closed", content: { type: "mc" } }];
const closedMcSplit = partitionAnsweredStack(closedMc, 0, hasAnswered, reopened);
const closedMcFinal = finalizeAnsweredStack(closedMcSplit, {
  hasAnswered,
  keepOnScreen: (item) => String(item?.status || "") === "closed",
});
assert.deepEqual(closedMcFinal.onScreen.map((row) => row.id), [8]);
assert.deepEqual(closedMcFinal.stack.map((row) => row.id), []);

// Older answered rows stay in the list while the just-closed card stays up.
const closedPlusAnswered = [
  { id: 1, status: "active", content: { type: "mc" }, my_response: { response: { choice: "C" } } },
  { id: 8, status: "closed", content: { type: "mc" } },
];
const capSplit = partitionAnsweredStack(closedPlusAnswered, 0, hasAnswered, reopened);
const capFinal = finalizeAnsweredStack(capSplit, {
  hasAnswered,
  keepOnScreen: (item) => Number(item?.id) === 8,
});
assert.deepEqual(capFinal.onScreen.map((row) => row.id), [8]);
assert.deepEqual(capFinal.stack.map((row) => row.id), [1]);

// A closed board stays on screen even when an answered MC is also in the list.
const boardPlusAnswered = [
  { id: 1, status: "active", content: { type: "mc" }, my_response: { response: { choice: "C" } } },
  { id: 9, status: "closed", content: { answer_with: "board" } },
];
const bpaSplit = partitionAnsweredStack(boardPlusAnswered, 0, hasAnswered, reopened);
const bpaFinal = finalizeAnsweredStack(bpaSplit, {
  hasAnswered,
  keepOnScreen: (item) => String(item?.status || "") === "closed" && item?.content?.answer_with === "board",
});
assert.deepEqual(bpaFinal.onScreen.map((row) => row.id), [9]);
assert.deepEqual(bpaFinal.stack.map((row) => row.id), [1]);

const rows = [
  toAnsweredListRow(
    { id: 1, status: "active", content: { type: "mc" }, my_response: { response: { choice: "A" } } },
    1,
    hasAnswered
  ),
  toAnsweredListRow(
    { id: 2, status: "active", content: { type: "numeric" }, students_minimized: true },
    2,
    hasAnswered
  ),
  toAnsweredListRow(
    { id: 3, status: "closed", content: { type: "poll" }, response_mode: "group_submit" },
    3,
    hasAnswered
  ),
];
assert.deepEqual(rows.map((row) => row.status), ["answered", "open", "closed"]);
assert.equal(rows[2].isGroup, true);
assert.equal(answeredRowChip(rows[1]), "Still open");
assert.equal(answeredRowChip(rows[0]), "Answered");
assert.equal(answeredRowChip(rows[2]), "Closed");
assert.equal(stillOpenCount(rows), 1);
const ordered = sortAnsweredListRows(rows);
assert.deepEqual(ordered.map((row) => row.id), [2, 3, 1]);
assert.equal(answeredRowTitle(ordered[1]), "Q3 · Poll");

assert.equal(answeredStackStorageKey("run-a"), "lloves-student-answered-stack-open:run-a");
assert.notEqual(answeredStackStorageKey("run-a"), answeredStackStorageKey("run-b"));

assert.equal(shouldAutoCollapseAnsweredList([], [1]), false);
assert.equal(shouldAutoCollapseAnsweredList([1], [1]), false);
assert.equal(shouldAutoCollapseAnsweredList([1], [1, 2]), true);


// A minimized unanswered question stays in the list, even if it is the newest id.
const mixed = [
  { id: 1, status: "active", content: { type: "mc" }, my_response: { response: { choice: "C" } } },
  { id: 2, status: "active", content: { type: "mc" }, students_minimized: true },
];
const mixedSplit = partitionAnsweredStack(mixed, 2, hasAnswered, reopened);
const mixedFinal = finalizeAnsweredStack(mixedSplit, { hasAnswered, focusId: 2, reopenedMinimized: reopened });
assert.deepEqual(mixedFinal.onScreen.map((row) => row.id), []);
assert.deepEqual(mixedFinal.stack.map((row) => row.id).sort(), [1, 2]);
assert.equal(mixedSplit.openMinimizedUnanswered, true);


// Two open unanswered questions stay on screen; only answered / minimized go in the list.
const twoOpen = [
  { id: 1, status: "active", content: { type: "mc" } },
  { id: 2, status: "active", content: { type: "numeric" } },
];
const twoSplit = partitionAnsweredStack(twoOpen, 2, hasAnswered, reopened);
assert.deepEqual(twoSplit.onScreen.map((row) => row.id), [1, 2]);
assert.deepEqual(twoSplit.stack.map((row) => row.id), []);
assert.equal(twoSplit.openMinimizedUnanswered, false);

// An open board must stay up, but a teacher-minimized MC still goes in the list.
const boardPlusMinimized = [
  { id: 1, status: "active", content: { type: "mc" }, students_minimized: true },
  { id: 2, status: "active", content: { answer_with: "board" } },
];
const boardLiveSplit = partitionAnsweredStack(boardPlusMinimized, 2, hasAnswered, reopened);
const boardLiveFinal = finalizeAnsweredStack(boardLiveSplit, {
  hasAnswered,
  liveBoardOpen: true,
  visibleOpen: boardPlusMinimized,
  focusId: 2,
  reopenedMinimized: reopened,
});
assert.deepEqual(boardLiveFinal.onScreen.map((row) => row.id), [2]);
assert.deepEqual(boardLiveFinal.stack.map((row) => row.id), [1]);

console.log("ok");
