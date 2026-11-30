/**
 * MCK-573: portrait uploads letterbox on a 2:1 board (contain-fit, not stretch).
 */
import { fittedImageRect } from "./board_background.js";

function fail(message) {
  console.error(message);
  process.exit(1);
}

const close = (a, b) => Math.abs(a - b) < 1e-6;
const boardW = 720;
const boardH = 360;
const imgW = 300;
const imgH = 900;

const rect = fittedImageRect(boardW, boardH, imgW, imgH);
if (!rect) fail("portrait rect missing");

const normW = rect.w / boardW;
const normH = rect.h / boardH;
if (!(normW < 1)) fail(`portrait fit must letterbox width: normW=${normW}`);

const imageAspect = imgW / imgH;
const drawnAspect = rect.w / rect.h;
if (!close(imageAspect, drawnAspect)) {
  fail(`aspect ratio not preserved: image ${imageAspect}, drawn ${drawnAspect}`);
}

if (!close(rect.h, boardH) || !close(rect.y, 0)) {
  fail(`portrait should fit by height on a 2:1 board: ${JSON.stringify(rect)}`);
}

for (const [label, phoneW, phoneH, imgW2, imgH2] of [
  ["portrait-phone", 390, 844, 600, 900],
  ["landscape-phone", 844, 390, 900, 600],
]) {
  const phoneRect = fittedImageRect(phoneW, phoneH, imgW2, imgH2);
  if (!phoneRect) fail(`${label}: no rect`);
  const scaleW = phoneRect.w / imgW2;
  const scaleH = phoneRect.h / imgH2;
  if (Math.abs(scaleW - scaleH) > 0.001) {
    fail(`${label}: unstretched scales must match (${scaleW} vs ${scaleH})`);
  }
}

console.log("ok");
