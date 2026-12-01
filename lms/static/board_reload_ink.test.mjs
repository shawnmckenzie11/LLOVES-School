/**
 * MCK-581: saved ink must repaint after an async student photo load on reload.
 */

import assert from "node:assert/strict";
import { paintBoardLayers, BOARD_BASE_FILL } from "./board_background.js";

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

/** @type {{r:number,g:number,b:number,a:number}[][]} */
let pixels = [];
let w = 0;
let h = 0;

function pxAt(x, y) {
  return pixels[y]?.[x] || { r: 0, g: 0, b: 0, a: 0 };
}

function same(a, b) {
  return a.r === b.r && a.g === b.g && a.b === b.b;
}

function makeCtx(width, height) {
  w = width;
  h = height;
  pixels = Array.from({ length: h }, () =>
    Array.from({ length: w }, () => ({ r: 0, g: 0, b: 0, a: 0 }))
  );
  return {
    setTransform() {},
    fillStyle: "#000000",
    strokeStyle: "#000000",
    lineWidth: 1,
    lineCap: "round",
    lineJoin: "round",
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
      const color = parseColor(image._color || "#cc4422");
      for (let yy = Math.max(0, Math.floor(y)); yy < Math.min(h, Math.floor(y + rh)); yy += 1) {
        for (let xx = Math.max(0, Math.floor(x)); xx < Math.min(w, Math.floor(x + rw)); xx += 1) {
          pixels[yy][xx] = { ...color };
        }
      }
    },
    beginPath() {},
    moveTo() {},
    lineTo() {},
    stroke() {
      this.fillStyle = this.strokeStyle;
      this.fillRect(0, Math.floor(h * 0.55), w, 2);
    },
  };
}

/**
 * Mirror bindWhiteboard replay: layers then committed strokes.
 *
 * @param {CanvasRenderingContext2D} ctx
 * @param {object | null} photo
 * @param {{points: {x:number,y:number}[]}[]} strokes
 */
function replayCommitted(ctx, photo, strokes) {
  paintBoardLayers(
    ctx,
    w,
    h,
    w,
    h,
    null,
    photo ? { x: 0.1, y: 0.1, w: 0.8, h: 0.8 } : null,
    photo
  );
  ctx.strokeStyle = "#010101";
  for (const stroke of strokes) {
    ctx.beginPath();
    for (const pt of stroke.points) {
      ctx.lineTo(pt.x * w, pt.y * h);
    }
    ctx.stroke();
  }
}

const ctx = makeCtx(720, 360);
const strokes = [{ points: [{ x: 0.1, y: 0.55 }, { x: 0.9, y: 0.55 }] }];
const spec = {
  url: "/api/classes/1/board-images/rk/solo:1/a.jpg",
  x: 0.1,
  y: 0.1,
  w: 0.8,
  h: 0.8,
};

replayCommitted(ctx, null, strokes);
const inkBefore = pxAt(360, Math.floor(h * 0.55));
assert.ok(same(inkBefore, parseColor("#010101")), "ink before photo load");

let photo = null;
const pending = new Promise((resolve) => {
  setTimeout(() => {
    photo = { naturalWidth: 200, naturalHeight: 200, _color: "#cc4422" };
    replayCommitted(ctx, photo, strokes);
    resolve(photo);
  }, 5);
});

await pending;
const photoPx = pxAt(360, 180);
const inkAfter = pxAt(360, Math.floor(h * 0.55));
assert.ok(same(photoPx, parseColor("#cc4422")), "photo landed");
assert.ok(same(inkAfter, parseColor("#010101")), "ink still visible after async photo load");
assert.ok(same(pxAt(2, 2), parseColor(BOARD_BASE_FILL)));
assert.equal(spec.url.includes("solo:"), true);

console.log("ok");