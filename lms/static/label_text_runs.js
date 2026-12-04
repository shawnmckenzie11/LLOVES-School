/**
 * Highlight runs on whiteboard text labels: storage helpers and one shared painter.
 */

/** Canvas font sizes. Letters are S/M/L. Integers 1–4 are older text ops. */
const TEXT_SIZE_PX = { S: 18, M: 26, L: 36, 1: 12, 2: 16, 3: 20, 4: 24 };

/**
 * @param {unknown} raw
 * @returns {"S"|"M"|"L"}
 */
export function textSizeToken(raw) {
  const token = String(raw ?? "").trim().toUpperCase();
  if (token === "S" || token === "M" || token === "L") return token;
  const n = Number(raw);
  if (n === 1) return "S";
  if (n === 3 || n === 4) return "L";
  return "M";
}

/**
 * @param {unknown} raw
 * @returns {"S"|"M"|"L"|number}
 */
export function textSizeForStore(raw) {
  const token = String(raw ?? "").trim().toUpperCase();
  if (token === "S" || token === "M" || token === "L") return token;
  const n = Number(raw);
  if (n === 1 || n === 2 || n === 3 || n === 4) return n;
  return "M";
}

/**
 * @param {unknown} raw
 * @param {number} [boardHeight]
 * @returns {number}
 */
export function textSizePx(raw, boardHeight = 360) {
  const scale = (Number(boardHeight) > 0 ? Number(boardHeight) : 360) / 360;
  const token = String(raw ?? "").trim().toUpperCase();
  let base = TEXT_SIZE_PX.M;
  if (token === "S" || token === "M" || token === "L") base = TEXT_SIZE_PX[token];
  else {
    const n = Number(raw);
    if (n === 1 || n === 2 || n === 3 || n === 4) base = TEXT_SIZE_PX[n];
  }
  return Math.max(8, Math.round(base * scale));
}

const STYLE_KEYS = ["bold", "underline", "script", "size"];

/**
 * @param {Record<string, unknown>} a
 * @param {Record<string, unknown>} b
 * @returns {boolean}
 */
function sameRunStyle(a, b) {
  for (const key of STYLE_KEYS) {
    const av = key === "size" ? textSizeToken(a[key]) : a[key];
    const bv = key === "size" ? textSizeToken(b[key]) : b[key];
    if (Boolean(av) !== Boolean(bv)) return false;
    if (av && bv && String(av) !== String(bv)) return false;
  }
  return true;
}

/**
 * Merge adjacent runs that share the same style.
 *
 * @param {{len: number, bold?: boolean, underline?: boolean, script?: string, size?: unknown}[]} runs
 * @returns {typeof runs}
 */
export function coalesceRuns(runs) {
  /** @type {typeof runs} */
  const out = [];
  for (const run of runs || []) {
    const len = Math.max(0, Math.floor(Number(run?.len) || 0));
    if (len < 1) continue;
    const row = { len };
    if (run?.bold) row.bold = true;
    if (run?.underline) row.underline = true;
    const script = String(run?.script || "").toLowerCase();
    if (script === "super" || script === "sub") row.script = script;
    const size = textSizeForStore(run?.size);
    if (textSizeToken(size) !== "M") row.size = textSizeToken(size);
    const prev = out[out.length - 1];
    if (prev && sameRunStyle(prev, row)) prev.len += row.len;
    else out.push(row);
  }
  return out;
}

/**
 * Normalize client runs for one label body.
 *
 * @param {unknown} raw
 * @param {string} text
 * @returns {{len: number, bold?: boolean, underline?: boolean, script?: string, size?: string}[]|null}
 */
export function normalizeRunsForText(raw, text) {
  if (!Array.isArray(raw) || !raw.length) return null;
  const body = String(text || "");
  if (!body) return null;
  /** @type {{len: number, bold?: boolean, underline?: boolean, script?: string, size?: string}[]} */
  const parsed = [];
  for (const row of raw) {
    if (!row || typeof row !== "object") return null;
    const len = Math.floor(Number(row.len) || 0);
    if (len < 1) return null;
    const item = { len };
    if (row.bold) item.bold = true;
    if (row.underline) item.underline = true;
    const script = String(row.script || "").toLowerCase();
    if (script === "super" || script === "sub") item.script = script;
    if (row.size != null && String(row.size).trim()) {
      item.size = textSizeToken(row.size);
    }
    parsed.push(item);
  }
  const merged = coalesceRuns(parsed);
  const total = merged.reduce((sum, run) => sum + run.len, 0);
  if (total !== body.length) return null;
  return merged;
}

/**
 * Build run-length segments from legacy whole-label fields.
 *
 * @param {string} text
 * @param {Record<string, unknown>} label
 * @returns {{len: number, bold?: boolean, underline?: boolean, script?: string, size?: string}[]}
 */
export function legacyRunsForLabel(text, label) {
  const body = String(text || "");
  if (!body) return [];
  const run = { len: body.length };
  if (label?.bold) run.bold = true;
  if (label?.underline) run.underline = true;
  const script = String(label?.script || "").toLowerCase();
  if (script === "super" || script === "sub") run.script = script;
  const size = textSizeToken(label?.size);
  if (size !== "M") run.size = size;
  return [run];
}

/**
 * Runs used to paint or edit one label.
 *
 * @param {Record<string, unknown>} label
 * @returns {{len: number, bold?: boolean, underline?: boolean, script?: string, size?: string}[]}
 */
export function runsForLabel(label) {
  const text = String(label?.text || "");
  if (!text) return [];
  const stored = normalizeRunsForText(label?.runs, text);
  if (stored) return stored;
  return legacyRunsForLabel(text, label);
}

/**
 * @param {{len: number, bold?: boolean, underline?: boolean, script?: string, size?: string}} run
 * @returns {Record<string, unknown>}
 */
function runStyle(run) {
  const style = {};
  if (run.bold) style.bold = true;
  if (run.underline) style.underline = true;
  if (run.script === "super" || run.script === "sub") style.script = run.script;
  const size = textSizeToken(run.size);
  if (size !== "M") style.size = size;
  return style;
}

/**
 * Runs ready for a ``text_upsert`` when highlight formatting is present.
 *
 * @param {string} text
 * @param {{len: number}[]} runs
 * @returns {unknown[]|undefined}
 */
export function runsForStore(text, runs) {
  const body = String(text || "");
  if (!body) return undefined;
  const norm = normalizeRunsForText(runs, body);
  if (!norm || norm.length < 2) return undefined;
  return norm.map((run) => {
    const row = { len: run.len };
    Object.assign(row, runStyle(run));
    return row;
  });
}

/**
 * @param {{len: number}[]} runs
 * @param {number} index
 * @returns {[{len: number}[], number]}
 */
function splitRunsAt(runs, index) {
  const pos = Math.max(0, Math.min(index, runs.reduce((n, r) => n + r.len, 0)));
  /** @type {typeof runs} */
  const left = [];
  /** @type {typeof runs} */
  const right = [];
  let cursor = 0;
  for (const run of runs) {
    const start = cursor;
    const end = cursor + run.len;
    cursor = end;
    if (end <= pos) {
      left.push({ ...run });
      continue;
    }
    if (start >= pos) {
      right.push({ ...run });
      continue;
    }
    const leftLen = pos - start;
    const rightLen = run.len - leftLen;
    if (leftLen > 0) left.push({ ...run, len: leftLen });
    if (rightLen > 0) right.push({ ...run, len: rightLen });
  }
  return [left, right];
}

/**
 * Apply a style change to a character range. Empty range updates typing style only.
 *
 * @param {{len: number}[]} runs
 * @param {number} start
 * @param {number} end
 * @param {Record<string, unknown>} patch
 * @param {Record<string, unknown>} typingStyle
 * @returns {{runs: typeof runs, typingStyle: typeof typingStyle}}
 */
export function applyFormatPatch(runs, start, end, patch, typingStyle = {}) {
  const total = runs.reduce((n, r) => n + r.len, 0);
  let a = Math.max(0, Math.min(start, total));
  let b = Math.max(0, Math.min(end, total));
  if (a > b) [a, b] = [b, a];
  if (a === b) {
    return { runs: coalesceRuns(runs), typingStyle: { ...typingStyle, ...patch } };
  }
  const [left, rest] = splitRunsAt(runs, a);
  const [, right] = splitRunsAt(rest, b - a);
  const midLen = b - a;
  /** @type {typeof runs} */
  const middle = midLen > 0 ? [{ len: midLen, ...patch }] : [];
  return { runs: coalesceRuns([...left, ...middle, ...right]), typingStyle: { ...typingStyle } };
}

/**
 * Toggle one boolean format key across a range, or set typing style when collapsed.
 *
 * @param {{len: number}[]} runs
 * @param {number} start
 * @param {number} end
 * @param {string} key
 * @param {Record<string, unknown>} typingStyle
 * @returns {{runs: typeof runs, typingStyle: typeof typingStyle}}
 */
export function toggleFormatKey(runs, start, end, key, typingStyle = {}) {
  const total = runs.reduce((n, r) => n + r.len, 0);
  let a = Math.max(0, Math.min(start, total));
  let b = Math.max(0, Math.min(end, total));
  if (a > b) [a, b] = [b, a];
  if (a === b) {
    const on = !typingStyle[key];
    const next = { ...typingStyle };
    if (on) next[key] = true;
    else delete next[key];
    return { runs: coalesceRuns(runs), typingStyle: next };
  }
  let allOn = true;
  let cursor = 0;
  for (const run of runs) {
    const runStart = cursor;
    const runEnd = cursor + run.len;
    cursor = runEnd;
    if (runEnd <= a || runStart >= b) continue;
    if (!run[key]) allOn = false;
  }
  const patch = {};
  if (allOn) patch[key] = false;
  else patch[key] = true;
  const applied = applyFormatPatch(runs, a, b, patch, typingStyle);
  /** @type {typeof runs} */
  const cleaned = applied.runs.map((run) => {
    const row = { ...run };
    if (row[key] === false) delete row[key];
    return row;
  });
  return { runs: coalesceRuns(cleaned), typingStyle: applied.typingStyle };
}

/**
 * Toggle superscript/subscript across a range.
 *
 * @param {{len: number}[]} runs
 * @param {number} start
 * @param {number} end
 * @param {"super"|"sub"} kind
 * @param {Record<string, unknown>} typingStyle
 */
export function toggleScriptKey(runs, start, end, kind, typingStyle = {}) {
  const total = runs.reduce((n, r) => n + r.len, 0);
  let a = Math.max(0, Math.min(start, total));
  let b = Math.max(0, Math.min(end, total));
  if (a > b) [a, b] = [b, a];
  if (a === b) {
    const next = { ...typingStyle };
    if (next.script === kind) delete next.script;
    else next.script = kind;
    delete next.sub;
    delete next.super;
    return { runs: coalesceRuns(runs), typingStyle: next };
  }
  let allOn = true;
  let cursor = 0;
  for (const run of runs) {
    const runStart = cursor;
    const runEnd = cursor + run.len;
    cursor = runEnd;
    if (runEnd <= a || runStart >= b) continue;
    if (run.script !== kind) allOn = false;
  }
  const patch = allOn ? { script: "" } : { script: kind };
  const applied = applyFormatPatch(runs, a, b, patch, typingStyle);
  const cleaned = applied.runs.map((run) => {
    const row = { ...run };
    if (!row.script) delete row.script;
    return row;
  });
  return { runs: coalesceRuns(cleaned), typingStyle: applied.typingStyle };
}

/**
 * Format toolbar state for one selection.
 *
 * @param {{len: number}[]} runs
 * @param {number} start
 * @param {number} end
 * @param {Record<string, unknown>} typingStyle
 */
export function selectionFormatState(runs, start, end, typingStyle = {}) {
  const total = runs.reduce((n, r) => n + r.len, 0);
  let a = Math.max(0, Math.min(start, total));
  let b = Math.max(0, Math.min(end, total));
  if (a > b) [a, b] = [b, a];
  if (a === b) {
    return {
      bold: Boolean(typingStyle.bold),
      underline: Boolean(typingStyle.underline),
      script: typingStyle.script === "super" || typingStyle.script === "sub" ? typingStyle.script : "",
      size: textSizeToken(typingStyle.size),
      mixed: { bold: false, underline: false, script: false, size: false },
    };
  }
  const flags = {
    bold: { on: true, off: true },
    underline: { on: true, off: true },
    script: new Set(),
    size: new Set(),
  };
  let cursor = 0;
  for (const run of runs) {
    const runStart = cursor;
    const runEnd = cursor + run.len;
    cursor = runEnd;
    if (runEnd <= a || runStart >= b) continue;
    if (run.bold) flags.bold.off = false;
    else flags.bold.on = false;
    if (run.underline) flags.underline.off = false;
    else flags.underline.on = false;
    flags.script.add(run.script || "");
    flags.size.add(textSizeToken(run.size));
  }
  return {
    bold: flags.bold.on && !flags.bold.off,
    underline: flags.underline.on && !flags.underline.off,
    script:
      flags.script.size === 1 && flags.script.has("super")
        ? "super"
        : flags.script.size === 1 && flags.script.has("sub")
          ? "sub"
          : "",
    size: flags.size.size === 1 ? [...flags.size][0] : "M",
    mixed: {
      bold: flags.bold.on && flags.bold.off,
      underline: flags.underline.on && flags.underline.off,
      script: flags.script.size > 1,
      size: flags.size.size > 1,
    },
  };
}

/**
 * Keep runs aligned after a textarea edit (insert, delete, or replace).
 *
 * @param {string} prevText
 * @param {{len: number}[]} prevRuns
 * @param {string} nextText
 * @param {Record<string, unknown>} typingStyle
 * @returns {{len: number}[]}
 */
export function syncRunsAfterEdit(prevText, prevRuns, nextText, typingStyle = {}) {
  const oldBody = String(prevText || "");
  const newBody = String(nextText || "");
  if (!newBody) return [];
  const oldRuns = coalesceRuns(prevRuns?.length ? prevRuns : legacyRunsForLabel(oldBody, {}));
  if (oldBody === newBody) return oldRuns;
  let prefix = 0;
  while (
    prefix < oldBody.length &&
    prefix < newBody.length &&
    oldBody.charCodeAt(prefix) === newBody.charCodeAt(prefix)
  ) {
    prefix += 1;
  }
  let oldSuffix = oldBody.length;
  let newSuffix = newBody.length;
  while (
    oldSuffix > prefix &&
    newSuffix > prefix &&
    oldBody.charCodeAt(oldSuffix - 1) === newBody.charCodeAt(newSuffix - 1)
  ) {
    oldSuffix -= 1;
    newSuffix -= 1;
  }
  const [left] = splitRunsAt(oldRuns, prefix);
  const [, oldTail] = splitRunsAt(oldRuns, oldSuffix);
  const inserted = newBody.slice(prefix, newSuffix);
  /** @type {typeof oldRuns} */
  const insertRuns = [];
  if (inserted.length) {
    const style = {};
    if (typingStyle.bold) style.bold = true;
    if (typingStyle.underline) style.underline = true;
    if (typingStyle.script === "super" || typingStyle.script === "sub") style.script = typingStyle.script;
    const size = textSizeToken(typingStyle.size);
    if (size !== "M") style.size = size;
    insertRuns.push({ len: inserted.length, ...style });
  }
  return coalesceRuns([...left, ...insertRuns, ...oldTail]);
}

/**
 * Paint one label with per-run styles on a 2D canvas.
 *
 * @param {CanvasRenderingContext2D} ctx
 * @param {object} opts
 * @param {string} opts.text
 * @param {{len: number}[]} [opts.runs]
 * @param {Record<string, unknown>} [opts.label] Legacy whole-label fields.
 * @param {number} opts.x Starting x in backing-store pixels.
 * @param {number} opts.y Starting y in backing-store pixels.
 * @param {number} [opts.boardHeight] Logical board height (360 on full boards).
 * @param {string} [opts.color] Ink colour.
 * @param {number} [opts.scaleX]
 * @param {number} [opts.scaleY]
 * @param {(line: string, maxWidth: number) => string[]} [opts.wrapLine]
 * @param {number} [opts.maxWidth] Max line width in backing-store pixels.
 */
export function paintLabelRuns(ctx, opts) {
  const text = String(opts.text || "");
  if (!text) return;
  const runs = opts.runs?.length ? coalesceRuns(opts.runs) : runsForLabel({ text, ...(opts.label || {}) });
  const color = String(opts.color || "#12202e");
  const boardHeight = Number(opts.boardHeight) > 0 ? Number(opts.boardHeight) : 360;
  const scaleX = Number(opts.scaleX) > 0 ? Number(opts.scaleX) : 1;
  const scaleY = Number(opts.scaleY) > 0 ? Number(opts.scaleY) : 1;
  const wrapLine = typeof opts.wrapLine === "function" ? opts.wrapLine : null;
  const maxWidth = Number(opts.maxWidth) > 0 ? Number(opts.maxWidth) : 0;

  let runIndex = 0;
  let runOffset = 0;
  let bodyIndex = 0;
  /**
   * @param {number} count
   * @returns {{char: string, bold: boolean, underline: boolean, script: string, size: string}[]}
   */
  const takeChars = (count) => {
    /** @type {ReturnType<typeof takeChars>} */
    const out = [];
    let need = count;
    while (need > 0 && runIndex < runs.length) {
      const run = runs[runIndex];
      const available = run.len - runOffset;
      const take = Math.min(need, available);
      const size = textSizeToken(run.size);
      const script = run.script === "super" || run.script === "sub" ? run.script : "";
      for (let i = 0; i < take; i += 1) {
        out.push({
          char: text[bodyIndex] ?? "",
          bold: Boolean(run.bold),
          underline: Boolean(run.underline),
          script,
          size,
        });
        bodyIndex += 1;
      }
      runOffset += take;
      need -= take;
      if (runOffset >= run.len) {
        runIndex += 1;
        runOffset = 0;
      }
    }
    return out;
  };

  /** @type {{char: string, bold: boolean, underline: boolean, script: string, size: string}[]} */
  const styled = [];
  for (let i = 0; i < text.length; i += 1) {
    const piece = takeChars(1);
    if (!piece.length) break;
    styled.push(piece[0]);
  }

  /**
   * @param {{char: string}[]} row
   */
  const paintLine = (row) => {
    if (!row.length) {
      yCursor += textSizePx("M", boardHeight) * scaleY * 1.35;
      return;
    }
    let maxPx = textSizePx("M", boardHeight) * scaleY;
    for (const ch of row) maxPx = Math.max(maxPx, textSizePx(ch.size, boardHeight) * scaleY);
    const lineHeight = maxPx * 1.35;
    let xCursor = opts.x;
    for (const ch of row) {
      const px = Math.max(1, Math.round(textSizePx(ch.size, boardHeight) * scaleY));
      const scriptScale = ch.script ? 0.7 : 1;
      const fontPx = Math.max(1, Math.round(px * scriptScale));
      ctx.font = `${ch.bold ? "bold " : ""}${fontPx}px sans-serif`;
      ctx.fillStyle = color;
      let drawY = yCursor;
      if (ch.script === "super") drawY -= fontPx * 0.35;
      if (ch.script === "sub") drawY += fontPx * 0.35;
      ctx.fillText(ch.char, xCursor, drawY);
      const advance = ctx.measureText(ch.char).width;
      if (ch.underline) {
        const underlineY = drawY + fontPx + Math.max(1, scaleY);
        const thickness = Math.max(1, Math.round(fontPx * 0.08));
        ctx.beginPath();
        ctx.moveTo(xCursor, underlineY);
        ctx.lineTo(xCursor + advance, underlineY);
        ctx.lineWidth = thickness;
        ctx.strokeStyle = color;
        ctx.stroke();
      }
      xCursor += advance;
    }
    yCursor += lineHeight;
  };

  let yCursor = opts.y;
  ctx.save();
  ctx.textBaseline = "top";
  let index = 0;
  while (index < styled.length) {
    let end = index;
    while (end < styled.length && styled[end].char !== "\n") end += 1;
    const slice = styled.slice(index, end);
    const plain = slice.map((ch) => ch.char).join("");
    const lines = wrapLine && maxWidth > 0 && plain ? wrapLine(plain, maxWidth) : [plain];
    let offset = 0;
    for (const line of lines) {
      paintLine(slice.slice(offset, offset + line.length));
      offset += line.length;
    }
    index = end < styled.length ? end + 1 : styled.length;
  }
  ctx.restore();
}