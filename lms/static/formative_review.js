/**
 * MCK-618: Formative review inside the MCK-31 board grid and side panel.
 *
 * The panel shows the board large, an editable bot draft, a 0..max points
 * row prefilled with the bot's score, and one "Approve & send" button
 * that becomes a disabled "Sent ✓" after approval (or "Update" if the
 * teacher edits the note or points and resends). The header status reads
 * "Approved · 2/3" in green, replacing "Submitted".
 * Approving jumps to the next unreviewed board. Enter (Ctrl+Enter in the
 * note) approves, J and K move between boards, Esc closes. There is no
 * approve-all. Drafts come from a teacher-only route and never reach a
 * student; only the approved note is stored where students read it.
 */

const POLL_MS = 4000;

/**
 * Tile badge for one review state.
 * @param {{state?: string, final_points?: number|null, possible?: number}|undefined} view
 * @returns {{cls: string, label: string}}
 */
export function formativeTileBadge(view) {
  const state = String(view?.state || "none");
  if (state === "approved") {
    return { cls: "is-approved", label: `✓ ${Number(view?.final_points) || 0}/${Number(view?.possible) || 0}` };
  }
  if (state === "draft") return { cls: "is-draft", label: "Draft ready" };
  return { cls: "is-none", label: "" };
}

/**
 * Board keys still waiting for approval, in grid order, starting after ``from``.
 * @param {string[]} order Tile keys in grid order.
 * @param {Record<string, any>} boards Review map.
 * @param {string} from Key just approved.
 * @returns {string} Next unreviewed key, or "".
 */
export function nextUnreviewed(order, boards, from) {
  const start = Math.max(0, order.indexOf(from) + 1);
  const rotated = [...order.slice(start), ...order.slice(0, start)];
  return (
    rotated.find(
      (key) =>
        key !== from &&
        !isTeacherBoardKey(key) &&
        boards[key] &&
        boards[key].state !== "approved"
    ) || ""
  );
}

/**
 * True when a gallery key is the teacher's own board, not a student submission.
 * @param {string} key
 * @returns {boolean}
 */
export function isTeacherBoardKey(key) {
  const raw = String(key || "");
  const bare = raw.includes("|") ? raw.slice(raw.lastIndexOf("|") + 1) : raw;
  return bare === "teacher" || bare === "solo:teacher" || bare.startsWith("teacher:");
}

/**
 * Unreviewed student submissions. Drops on approve. Never counts the teacher's board.
 * Counts from the review map so the chip is right before tiles paint.
 * @param {Record<string, {state?: string}>|undefined} boards
 * @param {{teacherKeys?: string[]}} [options]
 * @returns {number}
 */
export function needsReviewCount(boards, options = {}) {
  const skip = new Set((options.teacherKeys || []).map(String).filter(Boolean));
  let pending = 0;
  for (const [key, view] of Object.entries(boards || {})) {
    if (!key || isTeacherBoardKey(key) || skip.has(key)) continue;
    if (view && view.state !== "approved") pending += 1;
  }
  return pending;
}

/** Suggested-feedback hint. Copy goes to Wonder. */
export const SUGGESTED_FEEDBACK_HINT = "Suggested feedback. Edit before you send.";

/**
 * Approve button label after a board is reviewed.
 * @param {{state?: string, final_text?: string, final_points?: number}|undefined} view
 * @param {{text?: string, points?: number, dirty?: boolean}} draft
 * @returns {{label: string, disabled: boolean}}
 */
export function formativeApproveButton(view, draft = {}) {
  if (!view) return { label: "Approve & send", disabled: true };
  const approved = view.state === "approved";
  const dirty =
    Boolean(draft.dirty) ||
    (approved &&
      (String(draft.text ?? "") !== String(view.final_text || "") ||
        Number(draft.points) !== Number(view.final_points)));
  if (approved && !dirty) return { label: "Sent ✓", disabled: true };
  if (approved && dirty) return { label: "Update", disabled: false };
  return { label: "Approve & send", disabled: false };
}

/**
 * Green status line after approval.
 * @param {{state?: string, final_points?: number}|undefined} view
 * @param {number} possible
 * @returns {string}
 */
export function formativeStatusLine(view, possible) {
  if (view?.state !== "approved") return "";
  return `Approved · ${Number(view.final_points) || 0}/${Number(possible) || 0}`;
}

/**
 * Wire Formative review onto a mounted gallery root.
 *
 * @param {HTMLElement} root ``.wb-live`` section from ``teacherGalleryHtml``.
 * @param {{reviewUrl: () => string, approve: (key: string, text: string, points: number) => Promise<Response>}} api
 * @returns {{open: (tile: any) => void, stop: () => void}}
 */
export function wireFormativeReview(root, api) {
  root.classList.add("wb-formative-review");
  const panel = root.querySelector("[data-wb-part='feedback']");
  const plainNote = root.querySelector(".qboard-note-label");
  const plainScore = root.querySelector("[data-wb-part='score']");
  if (plainNote instanceof HTMLElement) plainNote.hidden = true;
  if (plainScore instanceof HTMLElement) plainScore.classList.add("wb-fx-hidden");
  const box = document.createElement("div");
  box.className = "wb-fx";
  box.innerHTML = `<p class="wb-fx-label" id="wb-fx-points-label">Points</p>
    <div class="wb-fx-points" role="radiogroup" aria-labelledby="wb-fx-points-label"></div>
    <label class="wb-fx-label">Feedback <span class="wb-fx-source" data-fx="source"></span>
      <textarea data-fx="text" rows="4" maxlength="500" aria-label="Feedback for this board"></textarea>
    </label>
    <button type="button" class="wb-fx-approve" data-fx="approve">Approve &amp; send</button>
    <p class="wb-fx-status" data-fx="status" role="status"></p>`;
  if (panel instanceof HTMLElement) {
    const anchor = panel.querySelector("[data-wb-part='waits']");
    panel.insertBefore(box, anchor || null);
  }
  const chip = document.createElement("button");
  chip.type = "button";
  chip.className = "wb-fx-needs";
  chip.setAttribute("aria-pressed", "false");
  chip.textContent = "Needs review (0)";
  root.querySelector(".wb-live-controls")?.prepend(chip);

  const field = /** @type {HTMLTextAreaElement} */ (box.querySelector("[data-fx='text']"));
  const points = /** @type {HTMLElement} */ (box.querySelector(".wb-fx-points"));
  const status = /** @type {HTMLElement} */ (box.querySelector("[data-fx='status']"));
  const source = /** @type {HTMLElement} */ (box.querySelector("[data-fx='source']"));
  const approveBtn = /** @type {HTMLButtonElement} */ (box.querySelector("[data-fx='approve']"));
  /** @type {Record<string, any>} */
  let boards = {};
  let possible = 1;
  let openKey = "";
  let picked = 0;
  let dirty = false;
  let stopped = false;
  let timer = 0;

  function tileOrder() {
    return [...root.querySelectorAll(".wb-live-tile")].map((tile) => String(tile.dataset.boardKey || ""));
  }

  function paintPoints() {
    points.replaceChildren();
    for (let value = 0; value <= possible; value += 1) {
      const button = document.createElement("button");
      button.type = "button";
      button.setAttribute("role", "radio");
      button.setAttribute("aria-checked", value === picked ? "true" : "false");
      button.dataset.fxPoints = String(value);
      button.textContent = String(value);
      points.appendChild(button);
    }
  }

  function teacherBoardKeys() {
    const keys = [];
    for (const tile of root.querySelectorAll(".wb-live-tile")) {
      if (!(tile instanceof HTMLElement)) continue;
      const key = String(tile.dataset.boardKey || "");
      const name = tile.querySelector(".wb-live-name")?.textContent?.trim() || "";
      if (key && (isTeacherBoardKey(key) || name === "Teacher")) keys.push(key);
    }
    return keys;
  }

  function paintTiles() {
    const skip = teacherBoardKeys();
    for (const tile of root.querySelectorAll(".wb-live-tile")) {
      if (!(tile instanceof HTMLElement)) continue;
      const key = String(tile.dataset.boardKey || "");
      if (skip.includes(key) || isTeacherBoardKey(key)) continue;
      const view = boards[key];
      const badge = formativeTileBadge(view);
      tile.classList.remove("is-approved", "is-draft", "is-none");
      tile.classList.add(badge.cls);
      let mark = tile.querySelector(".wb-fx-badge");
      if (!(mark instanceof HTMLElement)) {
        mark = document.createElement("span");
        mark.className = "wb-fx-badge";
        tile.appendChild(mark);
      }
      mark.textContent = badge.label;
      mark.hidden = !badge.label;
    }
    const pending = needsReviewCount(boards, { teacherKeys: skip });
    chip.textContent = `Needs review (${pending})`;
    chip.classList.toggle("is-zero", pending === 0);
  }

  /**
   * Fill the panel from the review row for the open board.
   * @param {boolean} force Replace text the teacher is typing.
   */
  function setHeaderStatus(line, approved) {
    const header = root.querySelector("[data-wb-part='panel-status']");
    if (!(header instanceof HTMLElement)) return;
    if (approved && line) header.dataset.fxHeader = line;
    else delete header.dataset.fxHeader;
    if (approved && line) {
      header.textContent = line;
      header.hidden = false;
    } else if (!header.dataset.fxHeader && header.textContent.startsWith("Approved")) {
      header.textContent = "Submitted";
      header.hidden = false;
    }
    header.classList.toggle("is-approved", Boolean(approved && line));
  }

  function paintPanel(force) {
    const view = boards[openKey];
    if (!view) {
      status.textContent = openKey ? "Waiting for this student's answer." : "";
      status.classList.remove("is-approved");
      setHeaderStatus("", false);
      syncApproveButton();
      return;
    }
    if (dirty && !force) return;
    const approved = view.state === "approved";
    field.value = approved ? String(view.final_text || "") : String(view.draft_text || "");
    const suggested = approved ? view.final_points : view.draft_points;
    picked = Math.max(0, Math.min(possible, Number(suggested ?? possible)));
    source.textContent = approved ? "" : view.state === "draft" ? SUGGESTED_FEEDBACK_HINT : "";
    // Approved score lives in the panel header; keep this line for send errors only.
    status.textContent = "";
    status.classList.remove("is-approved");
    setHeaderStatus(formativeStatusLine(view, possible), approved);
    paintPoints();
    syncApproveButton();
  }

  function syncApproveButton() {
    const view = boards[openKey];
    const btn = formativeApproveButton(view, { text: field.value, points: picked, dirty });
    approveBtn.textContent = btn.label;
    approveBtn.disabled = btn.disabled;
  }

  async function refresh() {
    if (stopped) return;
    try {
      const response = await fetch(api.reviewUrl(), { credentials: "same-origin", headers: { Accept: "application/json" } });
      const data = await response.json().catch(() => ({}));
      if (response.ok && data && typeof data.boards === "object") {
        boards = data.boards;
        possible = Math.max(1, Number(data.possible) || 1);
        paintTiles();
        paintPanel(false);
      }
    } catch (_err) {
      /* the next poll retries */
    }
    if (!stopped) timer = window.setTimeout(refresh, POLL_MS);
  }

  function openTileByKey(key) {
    const tile = [...root.querySelectorAll(".wb-live-tile")].find((node) => node.dataset.boardKey === key);
    if (tile instanceof HTMLElement) tile.click();
  }

  async function approve() {
    if (!openKey || !boards[openKey] || approveBtn.disabled) return;
    approveBtn.disabled = true;
    status.textContent = "Sending…";
    const key = openKey;
    try {
      const response = await api.approve(key, field.value, picked);
      const data = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(String(data.error || "That didn't send."));
      boards[key] = {
        ...boards[key],
        state: "approved",
        final_text: field.value,
        final_points: Number(data.earned) || 0,
      };
      dirty = false;
      paintTiles();
      const next = nextUnreviewed(tileOrder(), boards, key);
      if (next) openTileByKey(next);
      else paintPanel(true);
    } catch (err) {
      status.textContent = err instanceof Error ? err.message : "That didn't send.";
    } finally {
      syncApproveButton();
    }
  }

  points.addEventListener("click", (event) => {
    const button = event.target instanceof Element ? event.target.closest("[data-fx-points]") : null;
    if (!(button instanceof HTMLElement)) return;
    picked = Number(button.dataset.fxPoints) || 0;
    dirty = true;
    paintPoints();
    syncApproveButton();
  });
  field.addEventListener("input", () => {
    dirty = true;
    syncApproveButton();
  });
  approveBtn.addEventListener("click", () => void approve());
  chip.addEventListener("click", () => {
    const on = chip.getAttribute("aria-pressed") !== "true";
    chip.setAttribute("aria-pressed", on ? "true" : "false");
    root.classList.toggle("wb-fx-filter", on);
  });
  root.addEventListener("keydown", (event) => {
    if (!openKey) return;
    const inNote = event.target === field;
    if (event.key === "Enter" && (!inNote || event.ctrlKey || event.metaKey)) {
      event.preventDefault();
      void approve();
    } else if (!inNote && (event.key === "j" || event.key === "J")) {
      root.querySelector("[data-wb-part='next']")?.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    } else if (!inNote && (event.key === "k" || event.key === "K")) {
      root.querySelector("[data-wb-part='prev']")?.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    } else if (event.key === "Escape") {
      root.querySelector("[data-wb-part='close']")?.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    }
  });
  void refresh();
  return {
    /**
     * @param {any} tile Opened gallery tile.
     */
    open(tile) {
      const key = String(tile?.board_key || "");
      if (key !== openKey) dirty = false;
      openKey = key;
      paintPanel(true);
    },
    stop() {
      stopped = true;
      window.clearTimeout(timer);
    },
  };
}
