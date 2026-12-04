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

/** Everything on a card that can change an answer or light Submit. */
const ANSWER_INPUTS =
  "[data-rank-id], [data-live-choice], [data-rank-clear], [data-rank-change], " +
  "[data-live-submit], .rank-input, .student-live-answer-controls, .student-group-card";

/**
 * Make every answer input on a closed card dead to taps, keys, and screen
 * readers. Safe to call on every paint: a rebuilt card is locked again.
 * Leaves the Minimize button and the results alone.
 * @param {HTMLElement} card
 */
export function inertLiveCardInputs(card) {
  if (!(card instanceof HTMLElement)) return;
  card.dataset.liveInputsLocked = "1";
  card.querySelectorAll(ANSWER_INPUTS).forEach((node) => {
    if (!(node instanceof HTMLElement)) return;
    node.inert = true;
    node.setAttribute("aria-disabled", "true");
    node.style.pointerEvents = "none";
    if (node.hasAttribute("tabindex")) node.setAttribute("tabindex", "-1");
    if ("disabled" in node) node.disabled = true;
    node
      .querySelectorAll("button, input, textarea, select")
      .forEach((field) => {
        if ("disabled" in field) field.disabled = true;
      });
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