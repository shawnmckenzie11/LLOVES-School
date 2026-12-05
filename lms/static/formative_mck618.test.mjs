/**
 * MCK-618 Formative: teacher tile badges, next-unreviewed order, and the
 * student row tag before and after approval.
 */
import { formativeTileBadge, nextUnreviewed } from "./formative_review.js";
import { approvedFormativeCount, formativeRowTag } from "./student_answered_stack.js";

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

eq(formativeRowTag({}), "", "plain question has no tag");
const waiting = formativeRowTag({ formative: { state: "waiting", possible: 3 } });
if (!waiting.includes("Waiting for feedback") || !waiting.includes("–/3")) fail(`waiting tag: ${waiting}`);
const approved = formativeRowTag({ formative: { state: "approved", possible: 3, earned: 2 } });
if (!approved.includes("2/3") || approved.includes("Waiting")) fail(`approved tag: ${approved}`);
const junk = formativeRowTag({ formative: { state: "approved", possible: "<b>", earned: "<i>" } });
if (junk.includes("<b>") || junk.includes("<i>")) fail(`numbers only: ${junk}`);
eq(
  approvedFormativeCount([{ formative: { state: "approved" } }, { formative: { state: "waiting" } }, {}]),
  1,
  "approved count"
);

console.log("formative_mck618 ok");
