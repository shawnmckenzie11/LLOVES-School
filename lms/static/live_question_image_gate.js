/**
 * MCK-569: image paint tracking and optional Submit hold until images load.
 */

export const IMAGE_SUBMIT_FALLBACK_MS = 4000;

const QUESTION_IMAGE_SELECTOR =
  ".live-question-image, .live-q-figures img, .live-question-html img, .prompt-choice img";

/**
 * Mark one image painted for the fade-in CSS.
 * @param {HTMLImageElement} img
 */
export function markQuestionImagePainted(img) {
  if (img instanceof HTMLImageElement) img.classList.add("is-painted");
}

/**
 * True when this card has paintable question imagery (not text-only).
 * @param {HTMLElement} card
 * @returns {boolean}
 */
export function cardDependsOnImages(card) {
  if (!(card instanceof HTMLElement)) return false;
  const imgs = card.querySelectorAll(QUESTION_IMAGE_SELECTOR);
  for (const node of imgs) {
    if (node instanceof HTMLImageElement && String(node.getAttribute("src") || "").trim()) {
      return true;
    }
  }
  return false;
}

/**
 * Apply fade-in paint tracking for every question image under ``root``.
 * @param {ParentNode} root
 */
export function syncQuestionImagePaint(root) {
  if (!root || typeof root.querySelectorAll !== "function") return;
  for (const node of root.querySelectorAll(QUESTION_IMAGE_SELECTOR)) {
    if (!(node instanceof HTMLImageElement)) continue;
    const src = String(node.getAttribute("src") || "").trim();
    if (!src) continue;
    if (node.complete) {
      markQuestionImagePainted(node);
      continue;
    }
    if (node.dataset.imagePaintBound === "1") continue;
    node.dataset.imagePaintBound = "1";
    node.addEventListener(
      "load",
      () => markQuestionImagePainted(node),
      { once: true }
    );
    node.addEventListener(
      "error",
      () => markQuestionImagePainted(node),
      { once: true }
    );
  }
}

/**
 * Reconcile Submit enabled state after the image gate releases its hold.
 * @param {HTMLElement} card
 * @param {HTMLButtonElement} submit
 */
function refreshSubmitAfterImageGate(card, submit) {
  const rankInput = card.querySelector("[data-rank-input]");
  if (rankInput instanceof HTMLElement) {
    const n = Number(rankInput.dataset.rankN) || 0;
    const order = [...card.querySelectorAll("[data-rank-id]")].map(
      (row) => row.getAttribute("data-rank-id") || ""
    );
    const ready = order.length === n && n > 0;
    submit.disabled = !ready;
    submit.setAttribute("aria-disabled", ready ? "false" : "true");
    return;
  }
  const selected = card.querySelector("[data-live-choice].is-selected");
  const numeric = card.querySelector("[data-live-value]");
  const numericReady =
    numeric instanceof HTMLInputElement && numeric.value.trim() !== "";
  const ready = Boolean(selected) || numericReady;
  submit.disabled = !ready;
  submit.setAttribute("aria-disabled", ready ? "false" : "true");
}

/**
 * Hold Submit while images load when a button is present; never enable Submit alone.
 * @param {HTMLElement} card
 */
export function bindQuestionImageSubmitGate(card) {
  if (!(card instanceof HTMLElement) || !cardDependsOnImages(card)) return;
  const submit = card.querySelector("[data-live-submit]");
  if (!(submit instanceof HTMLButtonElement)) return;
  if (submit.dataset.imageGate === "1") return;
  submit.dataset.imageGate = "1";
  const images = [...card.querySelectorAll("img")].filter(
    (img) => img instanceof HTMLImageElement && String(img.getAttribute("src") || "").trim()
  );
  if (!images.length) return;

  let open = true;
  const release = () => {
    if (!open) return;
    open = false;
    delete submit.dataset.imageGateHold;
    refreshSubmitAfterImageGate(card, submit);
    images.forEach(markQuestionImagePainted);
  };

  submit.dataset.imageGateHold = "1";
  if (!submit.disabled) {
    submit.disabled = true;
    submit.setAttribute("aria-disabled", "true");
  }

  syncQuestionImagePaint(card);
  let pending = 0;
  for (const img of images) {
    if (img.complete) {
      markQuestionImagePainted(img);
      continue;
    }
    pending += 1;
    img.addEventListener(
      "load",
      () => {
        markQuestionImagePainted(img);
        pending -= 1;
        if (pending <= 0) release();
      },
      { once: true }
    );
    img.addEventListener(
      "error",
      () => {
        markQuestionImagePainted(img);
        pending -= 1;
        if (pending <= 0) release();
      },
      { once: true }
    );
  }
  if (pending <= 0) {
    release();
    return;
  }
  window.setTimeout(release, IMAGE_SUBMIT_FALLBACK_MS);
}

/**
 * Bind gates and paint tracking for cards under a root.
 * @param {ParentNode} root
 */
export function syncQuestionImageSubmitGates(root) {
  if (!root || typeof root.querySelectorAll !== "function") return;
  syncQuestionImagePaint(root);
  root.querySelectorAll(".student-live-card").forEach((card) => {
    if (card instanceof HTMLElement) bindQuestionImageSubmitGate(card);
  });
}
