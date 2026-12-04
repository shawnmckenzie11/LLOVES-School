/**
 * MCK-612: shared highlight run painter and storage helpers.
 */
import { readFileSync } from "node:fs";

import {
  legacyRunsForLabel,
  normalizeRunsForText,
  paintLabelRuns,
  runsForLabel,
  runsForStore,
  toggleFormatKey,
} from "./label_text_runs.js";

function fail(message) {
  console.error(message);
  process.exit(1);
}

const mixed = normalizeRunsForText(
  [
    { len: 3, bold: true },
    { len: 5, underline: true },
  ],
  "Hi there"
);
if (!mixed || mixed.length !== 2) fail("normalize mixed runs");

if (runsForStore("ab", [{ len: 2, bold: true }])) fail("single run should not store");
const stored = runsForStore("Hello", [
  { len: 2, bold: true },
  { len: 3, size: "L" },
]);
if (!stored || stored.length !== 2) fail("multi run store");

const legacy = runsForLabel({ text: "x", bold: true, underline: true, script: "super", size: "L" });
if (legacy.length !== 1 || !legacy[0].bold) fail("legacy fallback");

const toggled = toggleFormatKey(legacyRunsForLabel("abc", {}), 0, 1, "bold", {});
if (!toggled.runs[0].bold) fail("toggle bold on range");

const painted = [];
const ctx = {
  textBaseline: "top",
  fillStyle: "#000",
  strokeStyle: "#000",
  lineWidth: 1,
  save() {},
  restore() {},
  fillText(ch, x, y) {
    painted.push({ ch, x, y, font: this.font });
  },
  measureText(ch) {
    return { width: ch.length * 8 };
  },
  beginPath() {},
  moveTo() {},
  lineTo() {},
  stroke() {},
};

paintLabelRuns(ctx, {
  text: "aB",
  runs: [
    { len: 1, underline: true },
    { len: 1, bold: true, script: "super", size: "L" },
  ],
  x: 4,
  y: 10,
  boardHeight: 360,
  color: "#111827",
});

if (painted.length < 2) fail(`expected two glyphs painted, got ${painted.length}`);
if (!String(painted[0].font).includes("sans-serif")) fail("font set");
if (!painted.some((row) => row.font.includes("bold"))) fail("bold glyph");

const live = readFileSync(new URL("./live_whiteboard.js", import.meta.url), "utf8");
const tile = readFileSync(new URL("./formative_live_board.js", import.meta.url), "utf8");
const show = readFileSync(new URL("./poll_board_show.js", import.meta.url), "utf8");
for (const [name, source] of [
  ["live_whiteboard.js", live],
  ["formative_live_board.js", tile],
  ["poll_board_show.js", show],
]) {
  if (!source.includes("paintLabelRuns")) fail(`${name} must paint through paintLabelRuns`);
  if (!source.includes("label_text_runs.js")) fail(`${name} must import label_text_runs.js`);
}

if (!live.includes("holdEditorFocus")) fail("format buttons keep editor focus");

process.exit(0);