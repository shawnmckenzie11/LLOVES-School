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

/** @param {ReturnType<typeof makePaintCtx>} ctx */
function paintedText(ctx) {
  return ctx.painted.map((row) => row.ch).join("");
}

function makePaintCtx() {
  /** @type {{ch: string, x: number, y: number, font: string}[]} */
  const painted = [];
  const ctx = {
    textBaseline: "top",
    fillStyle: "#000",
    strokeStyle: "#000",
    lineWidth: 1,
    font: "16px sans-serif",
    painted,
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
  return ctx;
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

const ctxAb = makePaintCtx();
paintLabelRuns(ctxAb, {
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

if (ctxAb.painted.length !== 2) fail(`expected two glyphs painted, got ${ctxAb.painted.length}`);
if (paintedText(ctxAb) !== "aB") fail(`expected glyphs aB, got ${paintedText(ctxAb)}`);
if (!String(ctxAb.painted[0].font).includes("sans-serif")) fail("font set");
if (!ctxAb.painted.some((row) => row.font.includes("bold"))) fail("bold glyph");

const ctxHello = makePaintCtx();
paintLabelRuns(ctxHello, {
  text: "Hello",
  runs: [
    { len: 2, bold: true },
    { len: 3, underline: true, size: "L" },
  ],
  x: 4,
  y: 10,
  boardHeight: 360,
  color: "#0b3d91",
});
if (paintedText(ctxHello) !== "Hello") {
  fail(`Hello 2+3 runs must paint Hello, got ${paintedText(ctxHello)}`);
}
if (ctxHello.painted.length !== 5) fail(`expected five glyphs for Hello, got ${ctxHello.painted.length}`);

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
