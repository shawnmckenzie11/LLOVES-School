/** A stored board picture keeps the source aspect on every surface. */
import { drawnBoardImageRect, normalizedFittedBoardImage } from "./board_background.js";

function fail(message) {
  console.error(message);
  process.exit(1);
}

const sourceW = 600;
const sourceH = 1200;
const sourceAspect = sourceW / sourceH;
const logicalW = 720;
const logicalH = 360;
const spec = normalizedFittedBoardImage(logicalW, logicalH, sourceW, sourceH);
if (!spec) fail("fit produced no rect");

const boxes = [
  ["phone", 306, 192],
  ["phone-2-1", 306, 153],
  ["desktop", 800, 400],
  ["projector", 320, 160],
];
for (const [name, width, height] of boxes) {
  const drawn = drawnBoardImageRect(width, height, logicalW, logicalH, spec);
  if (!drawn) fail(`${name} produced no rect`);
  const aspect = drawn.w / drawn.h;
  const drift = Math.abs(aspect - sourceAspect) / sourceAspect;
  if (drift > 0.02) {
    fail(`${name} drew ${aspect} for source ${sourceAspect}`);
  }
}

const onBoard = drawnBoardImageRect(logicalW, logicalH, logicalW, logicalH, spec);
if (!onBoard) fail("logical draw missing");
if (Math.abs(onBoard.w / onBoard.h - sourceAspect) / sourceAspect > 0.02) {
  fail("logical board stretched the picture");
}

console.log("ok");
