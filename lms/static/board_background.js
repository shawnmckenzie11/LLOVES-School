/**
 * Paint a question image under whiteboard ink on canvases and tiles.
 */

/** @type {Map<string, Promise<HTMLImageElement | null>>} */
const loaded = new Map();

/** Longest image reference kept on a board. Matches the server cap. */
const MAX_BOARD_IMAGE_URL = 500;

/** Confined student upload path served from ``board-images/``. */
const BOARD_STUDENT_IMAGE_PATH =
  /^\/api\/classes\/\d+\/board-images\/[A-Za-z0-9._~-]+\/[A-Za-z0-9._~-]+\/[a-f0-9]{64}\.jpg$/i;

/**
 * A background image reference safe to paint under ink.
 *
 * A site path or an ``https`` link is kept. ``javascript:``, ``data:``,
 * ``http:``, and protocol-relative URLs are dropped so image bytes and
 * script URLs never ride on a board.
 *
 * @param {unknown} raw Stored ``image_url``.
 * @returns {string} The reference, or an empty string.
 */
export function safeBoardImageUrl(raw) {
  const url = String(raw || "").trim();
  if (!url || url.length > MAX_BOARD_IMAGE_URL) return "";
  const lower = url.toLowerCase();
  if (lower.startsWith("javascript:") || lower.startsWith("data:") || lower.startsWith("http:")) {
    return "";
  }
  if (url.startsWith("//")) return "";
  if (url.startsWith("/") || lower.startsWith("https://")) return url;
  return "";
}

/**
 * Confined student-upload URL. Question art and other backgrounds use
 * ``safeBoardImageUrl`` instead.
 *
 * @param {unknown} raw Stored student ``board_image`` url.
 * @returns {string} The reference, or an empty string.
 */
export function safeStudentBoardImageUrl(raw) {
  const url = String(raw || "").trim();
  if (!url || url.length > MAX_BOARD_IMAGE_URL) return "";
  if (!url.startsWith("/")) return "";
  if (BOARD_STUDENT_IMAGE_PATH.test(url)) return url;
  return "";
}

/**
 * CSS background for a live board canvas (student or teacher panel).
 *
 * @param {HTMLCanvasElement} canvas Target canvas.
 * @param {string} imageUrl Public image URL, or blank to clear.
 */
export function applyCanvasBoardBackground(canvas, imageUrl) {
  if (!(canvas instanceof HTMLCanvasElement)) return;
  const url = String(imageUrl || "").trim();
  if (!url) {
    canvas.style.backgroundImage = "";
    return;
  }
  const safe = url.replace(/\\/g, "\\\\").replace(/"/g, '\\"');
  canvas.style.backgroundImage = `url("${safe}")`;
  canvas.style.backgroundSize = "contain";
  canvas.style.backgroundRepeat = "no-repeat";
  canvas.style.backgroundPosition = "center";
}

/**
 * Load one board background image with a simple in-memory cache.
 *
 * @param {string} imageUrl
 * @returns {Promise<HTMLImageElement | null>}
 */
export function loadBoardBackgroundImage(imageUrl) {
  const url = safeBoardImageUrl(imageUrl);
  if (!url) return Promise.resolve(null);
  const existing = loaded.get(url);
  if (existing) return existing;
  const pending = new Promise((resolve) => {
    const img = new Image();
    img.decoding = "async";
    img.onload = () => resolve(img);
    img.onerror = () => resolve(null);
    img.src = url;
  });
  loaded.set(url, pending);
  return pending;
}

/**
 * Draw a fitted background bitmap, then leave the context ready for ink.
 *
 * @param {CanvasRenderingContext2D} ctx
 * @param {number} width Pixel width of the canvas backing store.
 * @param {number} height Pixel height of the canvas backing store.
 * @param {HTMLImageElement | null} image Loaded background image.
 */
export function drawFittedBoardBackground(ctx, width, height, image) {
  ctx.setTransform(1, 0, 0, 1, 0, 0);
  ctx.fillStyle = "#ffffff";
  ctx.fillRect(0, 0, width, height);
  if (!image || !image.naturalWidth || !image.naturalHeight) return;
  const rect = fittedImageRect(width, height, image.naturalWidth, image.naturalHeight);
  if (!rect) return;
  ctx.drawImage(image, rect.x, rect.y, rect.w, rect.h);
}

/**
 * Where a background image sits on a board: scaled to fit, centred.
 *
 * This is the same rule as CSS ``background-size: contain`` with
 * ``background-position: center`` on the phone canvas. Every board is
 * 2:1 and ink is stored as 0–1 of the board, so a mark at one spot on
 * the image lands on that spot at any board size.
 *
 * @param {number} width Board width.
 * @param {number} height Board height.
 * @param {number} imageW Image natural width.
 * @param {number} imageH Image natural height.
 * @returns {{x: number, y: number, w: number, h: number} | null}
 */
export function fittedImageRect(width, height, imageW, imageH) {
  const bw = Number(width);
  const bh = Number(height);
  const iw = Number(imageW);
  const ih = Number(imageH);
  if (!(bw > 0 && bh > 0 && iw > 0 && ih > 0)) return null;
  const scale = Math.min(bw / iw, bh / ih);
  const w = iw * scale;
  const h = ih * scale;
  return { x: (bw - w) / 2, y: (bh - h) / 2, w, h };
}

/**
 * Fitted picture as fractions of the logical board.
 *
 * Upload stores these fractions. Paint uses the same fractions, so the
 * fit box and the draw box are the logical board, not the CSS box.
 *
 * @param {number} boardW Logical board width.
 * @param {number} boardH Logical board height.
 * @param {number} imageW Image width.
 * @param {number} imageH Image height.
 * @returns {{x: number, y: number, w: number, h: number} | null}
 */
export function normalizedFittedBoardImage(boardW, boardH, imageW, imageH) {
  const bw = Number(boardW);
  const bh = Number(boardH);
  const rect = fittedImageRect(bw, bh, imageW, imageH);
  if (!rect || !(bw > 0 && bh > 0)) return null;
  return {
    x: rect.x / bw,
    y: rect.y / bh,
    w: rect.w / bw,
    h: rect.h / bh,
  };
}

/**
 * Where a stored picture is drawn on a destination bitmap.
 *
 * The logical board is contain-fitted into the destination with one
 * scale on both axes, then the stored fractions are applied. A phone
 * canvas that is not 2:1 still draws the source aspect.
 *
 * @param {number} destW Destination bitmap width.
 * @param {number} destH Destination bitmap height.
 * @param {number} boardW Logical board width.
 * @param {number} boardH Logical board height.
 * @param {{x?: number, y?: number, w?: number, h?: number} | null} spec Stored fractions.
 * @returns {{x: number, y: number, w: number, h: number} | null}
 */
export function drawnBoardImageRect(destW, destH, boardW, boardH, spec) {
  const dw = Number(destW);
  const dh = Number(destH);
  const bw = Number(boardW);
  const bh = Number(boardH);
  const sx = Number(spec && spec.x);
  const sy = Number(spec && spec.y);
  const sw = Number(spec && spec.w);
  const sh = Number(spec && spec.h);
  if (!(dw > 0 && dh > 0 && bw > 0 && bh > 0 && sw > 0 && sh > 0)) return null;
  const scale = Math.min(dw / bw, dh / bh);
  const ox = (dw - bw * scale) / 2;
  const oy = (dh - bh * scale) / 2;
  return {
    x: ox + sx * bw * scale,
    y: oy + sy * bh * scale,
    w: sw * bw * scale,
    h: sh * bh * scale,
  };
}

/**
 * True when a question payload uses its image only as the board background.
 *
 * @param {any} content Student- or staff-facing question payload.
 * @returns {boolean}
 */
export function questionImageIsBoardBackground(content) {
  const body = content && typeof content === "object" ? content : {};
  const mode = String(body.answer_with || "").toLowerCase();
  if (mode !== "board" && mode !== "both") return false;
  if (!String(body.image_url || "").trim()) return false;
  return body.image_as_board_background !== false;
}