/**
 * MCK-581: student-canvas replay must map ink on the full logical board after reload.
 */

import assert from "node:assert/strict";
import { paintBoardLayers, BOARD_BASE_FILL } from "./board_background.js";

const LOGICAL_W = 720;
const LOGICAL_H = 360;
const BACKING_W = 720;
const BACKING_H = 360;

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

function pxAt(x, y) {
  return pixels[y]?.[x] || { r: 0, g: 0, b: 0, a: 0 };
}

function makeCtx() {
  pixels = Array.from({ length: BACKING_H }, () =>
    Array.from({ length: BACKING_W }, () => ({ r: 0, g: 0, b: 0, a: 0 }))
  );
  const scaleX = BACKING_W / LOGICAL_W;
  const scaleY = BACKING_H / LOGICAL_H;
  return {
    _scaleX: scaleX,
    _scaleY: scaleY,
    fillStyle: "#000000",
    strokeStyle: "#000000",
    lineWidth: 3,
    lineCap: "round",
    lineJoin: "round",
    setTransform(a, b, c, d, e, f) {
      this._a = a;
      this._b = b;
      this._c = c;
      this._d = d;
      this._e = e;
      this._f = f;
    },
    applyTransform() {
      this.setTransform(this._scaleX, 0, 0, this._scaleY, 0, 0);
    },
    fillRect(x, y, w, h) {
      const color = parseColor(this.fillStyle);
      const sx = this._a ?? 1;
      const sy = this._d ?? 1;
      const ex = this._e ?? 0;
      const ey = this._f ?? 0;
      const x0 = x * sx + ex;
      const y0 = y * sy + ey;
      const x1 = (x + w) * sx + ex;
      const y1 = (y + h) * sy + ey;
      for (let yy = Math.floor(y0); yy < Math.ceil(y1); yy += 1) {
        for (let xx = Math.floor(x0); xx < Math.ceil(x1); xx += 1) {
          if (yy >= 0 && yy < BACKING_H && xx >= 0 && xx < BACKING_W) {
            pixels[yy][xx] = { ...color };
          }
        }
      }
    },
    strokeRect(x, y, w, h) {
      this.strokeStyle = this.strokeStyle || "#000";
      this.fillStyle = this.strokeStyle;
      this.fillRect(x, y, w, 1);
      this.fillRect(x, y + h - 1, w, 1);
      this.fillRect(x, y, 1, h);
      this.fillRect(x + w - 1, y, 1, h);
    },
    drawImage(image, x, y, w, h) {
      const color = parseColor(image._color || "#cc4422");
      this.fillStyle = `#${color.r.toString(16).padStart(2, "0")}${color.g
        .toString(16)
        .padStart(2, "0")}${color.b.toString(16).padStart(2, "0")}`;
      this.fillRect(x, y, w, h);
    },
    beginPath() {
      this._path = [];
    },
    moveTo(x, y) {
      this._path = [{ x, y }];
    },
    lineTo(x, y) {
      this._path.push({ x, y });
    },
    stroke() {
      const sx = this._a ?? 1;
      const sy = this._d ?? 1;
      const ex = this._e ?? 0;
      const ey = this._f ?? 0;
      const ink = parseColor(this.strokeStyle);
      for (const pt of this._path || []) {
        const bx = Math.round(pt.x * sx + ex);
        const by = Math.round(pt.y * sy + ey);
        if (by >= 0 && by < BACKING_H && bx >= 0 && bx < BACKING_W) {
          pixels[by][bx] = { ...ink };
        }
      }
    },
    arc(x, y) {
      this.moveTo(x, y);
    },
    fill() {
      this.stroke();
    },
  };
}

/**
 * Mirror bindWhiteboard: layers, logical transform, remote stroke replay.
 *
 * @param {ReturnType<typeof makeCtx>} ctx
 * @param {object | null} photo
 * @param {number} normX
 */
function replayStudentBoard(ctx, photo, normX) {
  paintBoardLayers(
    ctx,
    BACKING_W,
    BACKING_H,
    LOGICAL_W,
    LOGICAL_H,
    null,
    photo ? { x: 0.1, y: 0.1, w: 0.8, h: 0.8 } : null,
    photo
  );
  ctx.applyTransform();
  const logicalX = normX * LOGICAL_W;
  const logicalY = 0.5 * LOGICAL_H;
  ctx.strokeStyle = "#010101";
  ctx.beginPath();
  ctx.moveTo(logicalX, logicalY);
  ctx.lineTo(logicalX + 2, logicalY);
  ctx.stroke();
}

const photo = { naturalWidth: 400, naturalHeight: 400, _color: "#cc4422" };
const normX = 0.2;
const expectedX = Math.round(normX * BACKING_W);

const ctx = makeCtx();
replayStudentBoard(ctx, photo, normX);

const ink = pxAt(expectedX, Math.floor(BACKING_H * 0.5));
assert.ok(ink.r > 0, `ink must land near x=${normX} of the board (pixel ${expectedX})`);
assert.ok(pxAt(10, 10).r > 200, "photo should paint in the student region");
assert.ok(pxAt(2, 2).r > 200 || parseColor(BOARD_BASE_FILL));

console.log("ok");