/**
 * MCK-615: lock lifecycle question inputs when a results_view close lands.
 * Imported by student-portal.js and behaviour tests.
 */

/**
 * @param {{ dataset?: Record<string, string> } | null | undefined} card
 * @returns {boolean}
 */
export function liveCardInputsLocked(card) {
  if (!card || typeof card !== "object") return false;
  const dataset = card.dataset || {};
  if (dataset.liveInputsLocked === "1") return true;
  const status = String(dataset.liveCardStatus || "");
  return status === "closed" || status === "saved";
}

/**
 * Disable every control that can change an answer or re-enable Submit.
 * @param {HTMLElement} card
 */
export function inertLiveCardInputs(card) {
  if (!(card instanceof HTMLElement)) return;
  card.dataset.liveInputsLocked = "1";
  card.querySelectorAll("[data-rank-id]").forEach((row) => {
    if (!(row instanceof HTMLElement)) return;
    row.classList.add("is-input-locked");
    row.setAttribute("aria-disabled", "true");
    row.removeAttribute("tabindex");
    row.style.pointerEvents = "none";
  });
  card.querySelectorAll("button, input, textarea, select").forEach((node) => {
    if (
      node instanceof HTMLButtonElement ||
      node instanceof HTMLInputElement ||
      node instanceof HTMLTextAreaElement ||
      node instanceof HTMLSelectElement
    ) {
      node.disabled = true;
      node.setAttribute("aria-disabled", "true");
    }
  });
}

/**
 * @param {{ dataset?: Record<string, string> }} card
 * @param {boolean} logicReady
 * @returns {boolean}
 */
export function rankSubmitReadyWhenUnlocked(card, logicReady) {
  if (liveCardInputsLocked(card)) return false;
  return Boolean(logicReady);
}