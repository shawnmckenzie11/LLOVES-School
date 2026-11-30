/**
 * MCK-569: gate Submit until stem/choice images paint; 4s fallback.
 */

export const IMAGE_SUBMIT_FALLBACK_MS = 4000;

/**
 * True when this card has paintable question imagery (not text-only).
 * @param {HTMLElement} card
 * @returns {boolean}
 */
export function cardDependsOnImages(card) {
  if (!(card instanceof HTMLElement)) return false;
  const imgs = card.querySelectorAll(
    ".live-q-figures img, .live-question-html img, .prompt-choice img, .live-question-image"
  );
  for (const node of imgs) {
    if (node instanceof HTMLImageElement && String(node.getAttribute("src") || "").trim()) {
      return true;
    }
  }
  return false;
}

/**
 * Disable Submit until images load, with a timeout fallback.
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

  const markPainted = (img) => {
    if (img instanceof HTMLImageElement) img.classList.add("is-painted");
  };

  let open = true;
  const release = () => {
    if (!open) return;
    open = false;
    submit.disabled = false;
    submit.removeAttribute("aria-disabled");
    images.forEach(markPainted);
  };

  submit.disabled = true;
  submit.setAttribute("aria-disabled", "true");

  let pending = 0;
  for (const img of images) {
    if (img.complete) {
      markPainted(img);
      continue;
    }
    pending += 1;
    img.addEventListener(
      "load",
      () => {
        markPainted(img);
        pending -= 1;
        if (pending <= 0) release();
      },
      { once: true }
    );
    img.addEventListener(
      "error",
      () => {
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
 * Bind gates for every open question card under a root.
 * @param {ParentNode} root
 */
export function syncQuestionImageSubmitGates(root) {
  if (!root || typeof root.querySelectorAll !== "function") return;
  root.querySelectorAll(".student-live-card.is-open-focus, .student-live-card.is-open-extra").forEach(
    (card) => {
      if (card instanceof HTMLElement) bindQuestionImageSubmitGate(card);
    }
  );
}