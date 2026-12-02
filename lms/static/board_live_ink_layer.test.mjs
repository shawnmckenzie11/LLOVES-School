/**
 * MCK-581: live ink sits above the committed student canvas.
 */

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import path from "node:path";

const here = path.dirname(fileURLToPath(import.meta.url));
const css = readFileSync(path.join(here, "whiteboard_formative.css"), "utf8");
const live = readFileSync(path.join(here, "live_whiteboard.js"), "utf8");

assert.match(
  css,
  /\.live-canvas-stage\s*>\s*canvas\.live-canvas-ink\s*\{[^}]*z-index:\s*2/m,
  "live ink canvas must stack above student-canvas"
);

assert.match(live, /scheduleCommittedReplay/, "poll repaints must defer during an open stroke");
assert.match(
  live,
  /if \(drawing \|\| lining \|\| current\.length\) return;/,
  "scheduleCommittedReplay must skip mid-stroke"
);

console.log("board_live_ink_layer.test.mjs: ok");