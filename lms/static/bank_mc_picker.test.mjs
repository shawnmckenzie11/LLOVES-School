/**
 * MCK-483: Import from bank tools, button states, and Hide key.
 * No answer letter may reach the row HTML while Hide key is on.
 */
import assert from "node:assert/strict";
import {
  bankPickerAnswerMeta,
  bankPickerHideKeyOn,
  bankPickerHtmlHasAnswerKey,
  bankPickerRowMetaHtml,
  bankPickerSelectionBar,
  HIDE_KEY_STORE,
} from "./bank_picker_meta.js";

let failures = 0;
let checks = 0;
function check(name, fn) {
  checks += 1;
  try {
    fn();
  } catch (err) {
    failures += 1;
    console.error(`FAIL ${name}: ${err.message}`);
  }
}

const item = { correct_answer: "B", points: 1 };

check("meta: key visible is Answer B · 1 pt", () => {
  assert.equal(bankPickerAnswerMeta(item, false), "Answer B · 1 pt");
});

check("meta: Hide key drops the letter and keeps only the points", () => {
  assert.equal(bankPickerAnswerMeta(item, true), "1 pt");
  assert.equal(bankPickerAnswerMeta({ correct_answer: "A", points: 2 }, true), "2 pt");
});

check("html: visible key is detected", () => {
  const html = bankPickerRowMetaHtml(item, false);
  assert.equal(bankPickerHtmlHasAnswerKey(html), true);
  assert.match(html, /Answer B/);
});

check("html: no answer key reaches the DOM while Hide key is on", () => {
  const html = [
    bankPickerRowMetaHtml({ correct_answer: "B", points: 1 }, true),
    bankPickerRowMetaHtml({ correct_answer: "A", points: 1 }, true),
    bankPickerRowMetaHtml({ correct_answer: "C", points: 3 }, true),
  ].join("");
  assert.equal(bankPickerHtmlHasAnswerKey(html), false);
  assert.doesNotMatch(html, /Answer\s+[A-D]/);
  assert.doesNotMatch(html, /\b[ABC]\b/);
  assert.match(html, /1 pt/);
  assert.match(html, /3 pt/);
});

check("html: Answer order is not treated as an answer key", () => {
  assert.equal(bankPickerHtmlHasAnswerKey("Answer order, first to last"), false);
});

check("hide key store: on only when the flag is 1", () => {
  const mem = new Map([[HIDE_KEY_STORE, "1"]]);
  const storage = { getItem: (key) => (mem.has(key) ? mem.get(key) : null) };
  assert.equal(bankPickerHideKeyOn(storage), true);
  mem.set(HIDE_KEY_STORE, "0");
  assert.equal(bankPickerHideKeyOn(storage), false);
  assert.equal(bankPickerHideKeyOn({ getItem: () => { throw new Error("blocked"); } }), false);
});

check("selection bar: Remove is disabled until a row is checked", () => {
  assert.deepEqual(bankPickerSelectionBar(0), {
    label: "0 selected",
    removeDisabled: true,
    removeTitle: "Select questions to remove",
  });
  assert.deepEqual(bankPickerSelectionBar(2), {
    label: "2 selected",
    removeDisabled: false,
    removeTitle: "",
  });
});

if (failures) {
  console.error(`${failures}/${checks} failed`);
  process.exit(1);
}
console.log(`bank_mc_picker ok (${checks})`);
