/**
 * MCK-556: teacher picker for building a vote MC from kept answers.
 *
 * State lives in memory only. Nothing is written until Make vote question.
 */

const VOTE_MIN = 2;
const VOTE_MAX = 6;

/** @type {null | {
 *   classId: () => number,
 *   api: (url: string, opts?: RequestInit) => Promise<any>,
 *   onBuilt: (payload: any) => void,
 *   escapeHtml: (value: string) => string,
 * }} */
let hooks = null;

/** @type {any} */
let listing = null;
/** @type {Set<string>} */
let kept = new Set();

/**
 * Wire class id, API, and the refresh to run after a vote is built.
 * @param {typeof hooks} next
 */
export function configureVotePicker(next) {
  hooks = next;
  bindPicker();
}

function $(id) {
  return document.getElementById(id);
}

function bindPicker() {
  const root = $("live-vote-picker");
  if (!(root instanceof HTMLElement) || root.dataset.bound === "1") return;
  root.dataset.bound = "1";
  $("live-vote-picker-cancel")?.addEventListener("click", closeVotePicker);
  $("live-vote-picker-build")?.addEventListener("click", () => {
    void buildVote();
  });
  $("live-vote-picker-grid")?.addEventListener("click", (event) => {
    const card = event.target instanceof Element ? event.target.closest("[data-vote-option]") : null;
    if (!(card instanceof HTMLElement)) return;
    const id = card.getAttribute("data-vote-option") || "";
    if (!id) return;
    if (kept.has(id)) kept.delete(id);
    else kept.add(id);
    paintFooter();
    card.classList.toggle("is-kept", kept.has(id));
    card.setAttribute("aria-pressed", kept.has(id) ? "true" : "false");
  });
  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape") return;
    const picker = $("live-vote-picker");
    if (picker instanceof HTMLElement && !picker.hidden) {
      event.preventDefault();
      closeVotePicker();
    }
  });
  document.addEventListener("click", (event) => {
    const button = event.target instanceof Element ? event.target.closest("button[data-start-vote]") : null;
    if (!(button instanceof HTMLButtonElement)) return;
    event.preventDefault();
    void openVotePicker(Number(button.dataset.startVote) || 0);
  });
}

/**
 * Close the overlay. The source question is untouched because nothing
 * was saved.
 */
export function closeVotePicker() {
  const picker = $("live-vote-picker");
  if (picker instanceof HTMLElement) picker.hidden = true;
  listing = null;
  kept = new Set();
}

function cardHtml(row, escapeHtml) {
  const id = String(row.id || "");
  const names = Array.isArray(row.names) ? row.names.filter((name) => String(name || "").trim()) : [];
  const count = Number(row.count) || 1;
  const thumb =
    row.kind === "board"
      ? `<div class="live-vote-card-thumb">${
          row.image_url
            ? `<img src="${escapeHtml(String(row.image_url))}" alt="">`
            : `<canvas data-vote-board="${escapeHtml(String(row.board_key || ""))}" width="320" height="240"></canvas>`
        }</div>`
      : "";
  const text = row.kind === "board" ? "" : `<p class="live-vote-card-text">${escapeHtml(String(row.text || ""))}</p>`;
  const tally = count > 1 ? `<p class="live-vote-card-count">×${count}</p>` : "";
  const who = names.length
    ? `<p class="live-vote-card-names">${escapeHtml(names.join(", "))}</p>`
    : "";
  return `<button type="button" class="live-vote-card is-kept" data-vote-option="${escapeHtml(
    id
  )}" aria-pressed="true">${thumb}${text}${tally}${who}</button>`;
}

function paintFooter() {
  const n = kept.size;
  const count = $("live-vote-picker-count");
  const limit = $("live-vote-picker-limit");
  const build = $("live-vote-picker-build");
  if (count instanceof HTMLElement) count.textContent = `${n} picked`;
  let message = "";
  let ok = n >= VOTE_MIN && n <= VOTE_MAX;
  if (n < VOTE_MIN) message = "Keep at least 2 answers.";
  else if (n > VOTE_MAX) message = "Pick 6 answers or fewer.";
  if (limit instanceof HTMLElement) {
    limit.hidden = !message;
    limit.textContent = message;
  }
  if (build instanceof HTMLButtonElement) {
    build.disabled = !ok;
    build.textContent = ok ? `Make vote question (${n})` : message || `Make vote question (${n})`;
  }
}

/**
 * Open the picker over the Content area for one votable question.
 * @param {number} liveItemId
 */
export async function openVotePicker(liveItemId) {
  if (!hooks || !liveItemId) return;
  const classId = Number(hooks.classId()) || 0;
  if (!classId) return;
  const data = await hooks.api(`/api/staff/class/${classId}/live-items/${liveItemId}/vote-options`);
  listing = data;
  kept = new Set((data.options || []).map((row) => String(row.id)));
  const grid = $("live-vote-picker-grid");
  if (grid instanceof HTMLElement) {
    grid.innerHTML = (data.options || []).map((row) => cardHtml(row, hooks.escapeHtml)).join("");
    copyBoardThumbs(grid);
  }
  paintFooter();
  const picker = $("live-vote-picker");
  if (picker instanceof HTMLElement) {
    picker.hidden = false;
    $("live-vote-picker-cancel")?.focus();
  }
}

/**
 * Reuse an already-painted teacher board thumbnail when one exists.
 * @param {HTMLElement} grid
 */
function copyBoardThumbs(grid) {
  grid.querySelectorAll("canvas[data-vote-board]").forEach((canvas) => {
    if (!(canvas instanceof HTMLCanvasElement)) return;
    const key = canvas.getAttribute("data-vote-board") || "";
    if (!key) return;
    const source = document.querySelector(`[data-qboard-key="${CSS.escape(key)}"] canvas, canvas[data-board-key="${CSS.escape(key)}"]`);
    if (source instanceof HTMLCanvasElement && source.width && source.height) {
      canvas.width = source.width;
      canvas.height = source.height;
      const ctx = canvas.getContext("2d");
      ctx?.drawImage(source, 0, 0);
    }
  });
}

/**
 * Snapshot a picker board card to a PNG data URL when we can.
 * @param {string} optionId
 * @returns {string}
 */
function snapshotFor(optionId) {
  const card = document.querySelector(`[data-vote-option="${CSS.escape(optionId)}"]`);
  if (!card) return "";
  const image = card.querySelector("img");
  if (image instanceof HTMLImageElement && image.src && !image.src.startsWith("blob:")) {
    // Already a stored URL; send that path if it is same-origin.
    try {
      const url = new URL(image.src, window.location.origin);
      if (url.origin === window.location.origin) return url.pathname;
    } catch {
      return "";
    }
  }
  const canvas = card.querySelector("canvas");
  if (canvas instanceof HTMLCanvasElement) {
    try {
      return canvas.toDataURL("image/png");
    } catch {
      return "";
    }
  }
  return "";
}

async function buildVote() {
  if (!hooks || !listing) return;
  const n = kept.size;
  if (n < VOTE_MIN || n > VOTE_MAX) return;
  const classId = Number(hooks.classId()) || 0;
  const liveItemId = Number(listing.live_item_id) || 0;
  const order = (listing.options || [])
    .map((row) => String(row.id))
    .filter((id) => kept.has(id));
  const images = {};
  for (const id of order) {
    const shot = snapshotFor(id);
    if (shot) images[id] = shot;
  }
  const payload = await hooks.api(
    `/api/staff/class/${classId}/live-items/${liveItemId}/make-vote-question`,
    { method: "POST", body: JSON.stringify({ kept: order, images }) }
  );
  closeVotePicker();
  hooks.onBuilt(payload);
}
