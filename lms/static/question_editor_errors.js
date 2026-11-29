/**
 * Exact-match mapping from a failed-save server string to Wonder's copy.
 *
 * Only a message that matches a key exactly is shown. Anything else,
 * including HTTP status text, HTML bodies, and network errors, falls back.
 */

/** @type {Readonly<Record<string, string>>} */
export const SAVE_ERROR_COPY = Object.freeze({
  "question text required": "Add the question text.",
  "stem_text required": "Add the question text.",
  "multiple choice needs four options": "Fill in all four choices.",
  "at least two options required": "Fill in all four choices.",
  "mark the correct option": "Pick the correct answer.",
  "correct answer required": "Add the correct answer.",
  "correct_answer required": "Add the correct answer.",
  "correct answer must be a number": "Enter a number.",
  "tolerance must be a number": "Margin must be 0 or more.",
  "tolerance cannot be negative": "Margin must be 0 or more.",
  "rank needs 3 to 6 options": "Use 3 to 6 options.",
  "options must be unique": "Each option needs to be different.",
  "answer order must list every option once": "Finish the answer order.",
  "image required": "Add an image.",
  "image is too large (4 MB max)": "That image is too big. Use one under 4 MB.",
  "image must be png, jpg, gif, or webp": "Use a PNG, JPG, GIF or WebP image.",
});

export const SAVE_FALLBACK = "Couldn't save. Try again.";
export const REMOVE_FALLBACK = "Couldn't remove. Try again.";

/**
 * Return Wonder's copy for a failed save, or the fallback.
 *
 * @param {unknown} error A thrown Error, or a raw string.
 * @returns {string}
 */
export function messageForFailedSave(error) {
  const raw = error instanceof Error ? error.message : typeof error === "string" ? error : "";
  return Object.prototype.hasOwnProperty.call(SAVE_ERROR_COPY, raw) ? SAVE_ERROR_COPY[raw] : SAVE_FALLBACK;
}

/**
 * Return the fallback for a failed remove. The server string is never shown.
 *
 * @param {unknown} _error A thrown Error, or anything else.
 * @returns {string}
 */
export function messageForFailedRemove(_error) {
  return REMOVE_FALLBACK;
}
