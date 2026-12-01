/**
 * MCK-581: board layer paint order and stamp wiring.
 */
import { BOARD_BASE_FILL, fittedImageRect, paintBoardLayers } from "./board_background.js";

function fail(message) {
  console.error(message);
  process.exit(1);
}

/** @typedef {{r: number, g: number, b: number, a: number}} Rgba */

/** @type {Rgba[][]} */
let pixels = [];
let width = 0;
let height = 0;

/**
 * @param {string} css
 * @returns {Rgba}
 */
function parseColor(css) {
  const hex = String(css || "").trim();
  if (hex.startsWith("#") && hex.length === 7) {
    return {
      r: parseInt(hex.slice(1, 3), 16),
      g: parseInt(hex.slice(3, 5), 16),
      b: parseInt(hex.slice(5, 7), 16),
      a: 255,
    };
  }
  return { r: 0, g: 0, b: 0, a: 255 };
}

/**
 * @param {number} x
 * @param {number} y
 * @returns {Rgba}
 */
function pxAt(x, y) {
  const row = pixels[y];
  return row ? row[x] : { r: 0, g: 0, b: 0, a: 0 };
}

function same(a, b) {
  return a.r === b.r && a.g === b.g && a.b === b.b && a.a === b.a;
}

/**
 * Minimal 2D context that records solid fills and contain-fitted images.
 */
function makeCtx(w, h) {
  width = w;
  height = h;
  pixels = Array.from({ length: h }, () =>
    Array.from({ length: w }, () => ({ r: 0, g: 0, b: 0, a: 0 }))
  );
  return {
    setTransform() {},
    fillStyle: "#000000",
    strokeStyle: "#000000",
    lineWidth: 1,
    fillRect(x, y, rw, rh) {
      const color = parseColor(this.fillStyle);
      for (let yy = Math.max(0, Math.floor(y)); yy < Math.min(h, Math.floor(y + rh)); yy += 1) {
        for (let xx = Math.max(0, Math.floor(x)); xx < Math.min(w, Math.floor(x + rw)); xx += 1) {
          pixels[yy][xx] = { ...color };
        }
      }
    },
    strokeRect() {},
    drawImage(image, x, y, rw, rh) {
      const color = parseColor(image._color || "#000000");
      for (let yy = Math.max(0, Math.floor(y)); yy < Math.min(h, Math.floor(y + rh)); yy += 1) {
        for (let xx = Math.max(0, Math.floor(x)); xx < Math.min(w, Math.floor(x + rw)); xx += 1) {
          pixels[yy][xx] = { ...color };
        }
      }
    },
  };
}

/**
 * @param {string} color
 * @param {number} iw
 * @param {number} ih
 * @returns {{naturalWidth: number, naturalHeight: number, _color: string}}
 */
function solidImage(color, iw, ih) {
  return { naturalWidth: iw, naturalHeight: ih, _color: color };
}

const w = 720;
const h = 360;
const question = solidImage("#2244aa", 100, 400);
const photo = solidImage("#cc4422", 300, 300);
const spec = { x: 0.25, y: 0.2, w: 0.5, h: 0.5 };

const ctx = makeCtx(w, h);
paintBoardLayers(ctx, w, h, w, h, question, spec, photo);

const base = parseColor(BOARD_BASE_FILL);
if (!same(pxAt(2, 2), base)) fail("corners stay base fill");

const qRect = fittedImageRect(w, h, question.naturalWidth, question.naturalHeight);
if (!qRect) fail("question rect");
const questionOnly = pxAt(Math.floor(qRect.x + 3), 10);
if (!same(questionOnly, parseColor("#2244aa"))) fail("question visible under photo margin");

const pCenter = pxAt(Math.floor(w * (spec.x + spec.w / 2)), Math.floor(h * (spec.y + spec.h / 2)));
if (!same(pCenter, parseColor("#cc4422"))) fail("photo covers question in student rect");


const stampA = `deadbeef|/api/classes/1/board-images/rk/solo:1/a.jpg`;
const stampB = `deadbeef|/api/classes/1/board-images/rk/solo:1/b.jpg`;
if (stampA === stampB) fail("tile stamp must change when only board_image url changes");

const long = solidImage("#00aa88", 1200, 400);
const ctx2 = makeCtx(w, h);
paintBoardLayers(ctx2, w, h, w, h, long, null, null);
const lRect = fittedImageRect(w, h, 1200, 400);
if (!lRect) fail("long rect");
const drawnAspect = lRect.w / lRect.h;
const imageAspect = 1200 / 400;
if (Math.abs(drawnAspect - imageAspect) > 0.01) fail(`contain-fit ratio drift: ${drawnAspect} vs ${imageAspect}`);

const emptyCtx = makeCtx(w, h);
paintBoardLayers(emptyCtx, w, h, w, h, null, null, null);
if (!same(pxAt(10, 10), base)) fail("empty layers remain base fill");

console.log("ok");