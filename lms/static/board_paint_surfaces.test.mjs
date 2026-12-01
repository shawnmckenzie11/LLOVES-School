/**
 * MCK-581: real served question art paints on every SYW surface.
 */

import assert from "node:assert/strict";
import http from "node:http";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { paintBoardLayers, fittedImageRect } from "./board_background.js";
import { paintBoardView, paintTile, BOARD_LOGICAL } from "./formative_live_board.js";

const here = path.dirname(fileURLToPath(import.meta.url));
const fixturePath = path.join(here, "test-fixtures", "mck581-question-bg.png");
const fixtureBytes = fs.readFileSync(fixturePath);

/**
 * @param {string} baseUrl
 * @returns {Promise<{naturalWidth: number, naturalHeight: number, _color: string}>}
 */
async function fetchQuestionBitmap(baseUrl) {
  const res = await fetch(`${baseUrl}/mck581-question-bg.png`);
  assert.equal(res.status, 200);
  const buf = Buffer.from(await res.arrayBuffer());
  assert.equal(buf.compare(fixtureBytes), 0, "fetched bytes must match fixture file");
  const iw = buf.readUInt32BE(16);
  const ih = buf.readUInt32BE(20);
  return { naturalWidth: iw, naturalHeight: ih, _color: "#00aa55" };
}

function parseColor(css) {
  const hex = String(css || "").trim();
  return {
    r: parseInt(hex.slice(1, 3), 16),
    g: parseInt(hex.slice(3, 5), 16),
    b: parseInt(hex.slice(5, 7), 16),
    a: 255,
  };
}

function same(a, b) {
  return a.r === b.r && a.g === b.g && a.b === b.b;
}

/**
 * @param {number} w
 * @param {number} h
 */
function makeCtx(w, h) {
  /** @type {{r:number,g:number,b:number,a:number}[][]} */
  const pixels = Array.from({ length: h }, () =>
    Array.from({ length: w }, () => ({ r: 0, g: 0, b: 0, a: 0 }))
  );
  const ctx = {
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
      const color = parseColor(image._color || "#000000");
      for (let yy = Math.max(0, Math.floor(y)); yy < Math.min(h, Math.floor(y + rh)); yy += 1) {
        for (let xx = Math.max(0, Math.floor(x)); xx < Math.min(w, Math.floor(x + rw)); xx += 1) {
          pixels[yy][xx] = { ...color };
        }
      }
    },
    beginPath() {},
    moveTo() {},
    lineTo() {},
    stroke() {},
    fillText() {},
    font: "12px sans-serif",
    textBaseline: "top",
    measureText: () => ({ width: 0 }),
  };
  const canvas = {
    width: w,
    height: h,
    getContext() {
      return ctx;
    },
  };
  return {
    ctx,
    pxAt(x, y) {
      return pixels[y]?.[x] || { r: 0, g: 0, b: 0, a: 0 };
    },
    canvas,
  };
}

/**
 * @param {ReturnType<typeof makeCtx>} surface
 * @param {{naturalWidth:number,naturalHeight:number,_color:string}} question
 */
function assertQuestionVisible(surface, question) {
  const rect = fittedImageRect(surface.canvas.width, surface.canvas.height, question.naturalWidth, question.naturalHeight);
  assert.ok(rect);
  const sample = surface.pxAt(Math.floor(rect.x + rect.w / 2), Math.floor(rect.y + rect.h / 2));
  assert.ok(same(sample, parseColor("#00aa55")), "question art visible on surface");
}

const server = http.createServer((req, res) => {
  if (!req.url?.endsWith("mck581-question-bg.png")) {
    res.writeHead(404);
    res.end();
    return;
  }
  res.writeHead(200, { "Content-Type": "image/png" });
  res.end(fixtureBytes);
});

await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
const port = /** @type {import('node:net').AddressInfo} */ (server.address()).port;
const baseUrl = `http://127.0.0.1:${port}`;
const question = await fetchQuestionBitmap(baseUrl);

const student = makeCtx(720, 360);
paintBoardLayers(student.ctx, 720, 360, 720, 360, question, null, null);
assertQuestionVisible(student, question);

const teacherOpen = makeCtx(720, 360);
paintBoardLayers(teacherOpen.ctx, 720, 360, 720, 360, question, null, null);
assertQuestionVisible(teacherOpen, question);

const grid = makeCtx(320, 160);
paintTile(grid.canvas, {}, {}, "#2563eb", question, {}, null, null);
assertQuestionVisible(grid, question);

const review = makeCtx(320, 160);
paintBoardView(review.canvas, { strokes: [], texts: [], equations: [] }, question, null);
assertQuestionVisible(review, question);
assert.equal(BOARD_LOGICAL.width, 720);

server.close();
console.log("ok");