/**
 * MCK-618 Formative: teacher tile badges, next-unreviewed order, and the
 * student row tag before and after approval.
 */
import {
  formativeApproveButton,
  formativeStatusLine,
  formativeTileBadge,
  isTeacherBoardKey,
  needsReviewCount,
  nextUnreviewed,
  SUGGESTED_FEEDBACK_HINT,
} from "./formative_review.js";
import {
  approvedFormativeCount,
  formativeRowTag,
  waitingFeedbackNote,
} from "./student_answered_stack.js";
import { liveQuestionTypeLabel } from "./live_question_card.js";

function fail(message) {
  console.error(message);
  process.exit(1);
}

function eq(actual, expected, label) {
  if (JSON.stringify(actual) !== JSON.stringify(expected)) {
    fail(`${label}: expected ${JSON.stringify(expected)}, got ${JSON.stringify(actual)}`);
  }
}

eq(formativeTileBadge({ state: "none" }), { cls: "is-none", label: "" }, "grey tile");
eq(formativeTileBadge({ state: "draft" }), { cls: "is-draft", label: "Draft ready" }, "amber tile");
eq(
  formativeTileBadge({ state: "approved", final_points: 2, possible: 3 }),
  { cls: "is-approved", label: "✓ 2/3" },
  "green tile"
);

const boards = { a: { state: "approved" }, b: { state: "draft" }, c: { state: "none" }, d: { state: "draft" } };
const order = ["a", "b", "c", "d"];
eq(nextUnreviewed(order, boards, "b"), "c", "next after b");
eq(nextUnreviewed(order, boards, "d"), "b", "wraps past approved a");
eq(nextUnreviewed(order, { a: { state: "approved" } }, "a"), "", "nothing left");

eq(isTeacherBoardKey("teacher"), true, "teacher key");
eq(isTeacherBoardKey("solo:teacher"), true, "solo teacher key");
eq(isTeacherBoardKey("run|solo:teacher"), true, "lesson teacher key");
eq(isTeacherBoardKey("solo:12"), false, "student key");
const reviewMap = {
  "solo:1": { state: "draft" },
  "solo:2": { state: "none" },
  teacher: { state: "none" },
  "solo:teacher": { state: "draft" },
};
eq(needsReviewCount(reviewMap), 2, "starts at unreviewed student submissions");
eq(
  needsReviewCount({ ...reviewMap, "solo:1": { state: "approved" } }),
  1,
  "drops on approve, still ignores teacher"
);
eq(
  needsReviewCount({ "solo:1": { state: "approved" }, "solo:2": { state: "approved" } }),
  0,
  "zero when all approved"
);
eq(
  needsReviewCount({ "solo:1": { state: "draft" }, "solo:99": { state: "draft" } }, { teacherKeys: ["solo:99"] }),
  1,
  "teacherKeys option"
);

eq(formativeRowTag({}), "", "plain question has no tag");
const waiting = formativeRowTag({ formative: { state: "waiting", possible: 3 } });
if (waiting.includes("Formative") || !waiting.includes("Waiting for feedback") || !waiting.includes("–/3")) fail(`waiting tag: ${waiting}`);
const approved = formativeRowTag({ formative: { state: "approved", possible: 3, earned: 2 } });
if (!approved.includes("Formative") || !approved.includes("2/3") || approved.includes("Waiting")) fail(`approved tag: ${approved}`);
const junk = formativeRowTag({ formative: { state: "approved", possible: "<b>", earned: "<i>" } });
if (junk.includes("<b>") || junk.includes("<i>")) fail(`numbers only: ${junk}`);
eq(
  approvedFormativeCount([{ formative: { state: "approved" } }, { formative: { state: "waiting" } }, {}]),
  1,
  "approved count"
);

eq(formativeStatusLine({ state: "approved", final_points: 2 }, 3), "Approved · 2/3", "status line");
eq(formativeApproveButton({ state: "approved", final_text: "ok", final_points: 2 }, { text: "ok", points: 2 }), { label: "Sent ✓", disabled: true }, "sent");
eq(formativeApproveButton({ state: "approved", final_text: "ok", final_points: 2 }, { text: "edited", points: 2 }), { label: "Update", disabled: false }, "update after edit");
eq(formativeApproveButton({ state: "draft" }, {}), { label: "Approve & send", disabled: false }, "draft button");
if (!SUGGESTED_FEEDBACK_HINT.includes("Edit before you send")) fail(`hint: ${SUGGESTED_FEEDBACK_HINT}`);
eq(waitingFeedbackNote([{ formative: { state: "waiting" } }, { formative: { state: "approved" } }]), "1 waiting for feedback", "waiting note");
eq(waitingFeedbackNote([{ formative: { state: "approved" } }]), "", "no waiting note");
eq(liveQuestionTypeLabel({ formative_item: true, type: "poll" }, "poll"), "Formative", "type label");
eq(liveQuestionTypeLabel({ type: "poll" }, "poll"), "POLL", "plain poll label");

console.log("formative_mck618 ok");
