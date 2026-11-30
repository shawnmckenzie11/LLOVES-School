/**
 * MCK-569: image-load hold integrated into lifecycle submit readiness.
 * Imported by student-portal.js and gate tests (gate3 parity).
 */

/**
 * @param {HTMLElement | null | undefined} card
 * @returns {boolean}
 */
export function questionImagesReady(card) {
  if (!(card instanceof HTMLElement)) return true;
  return card.dataset.imageGateHold !== "1";
}

/**
 * @param {HTMLElement} card
 * @param {boolean} logicReady
 * @returns {boolean}
 */
export function submitReadyWithImages(card, logicReady) {
  return Boolean(logicReady) && questionImagesReady(card);
}

/**
 * @param {HTMLButtonElement} submit
 * @param {boolean} ready
 */
export function paintSubmitDisabled(submit, ready) {
  submit.disabled = !ready;
  submit.setAttribute("aria-disabled", ready ? "false" : "true");
}