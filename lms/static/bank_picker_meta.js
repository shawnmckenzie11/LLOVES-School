/**
 * MCK-483: Import from bank row meta and Hide key helpers.
 * Kept free of other imports so node can test them on their own.
 */

/** Same store as staff_ap.js Hide key (this browser only). */
export const HIDE_KEY_STORE = "lloves.live.hideKey";

/**
 * Whether the teacher Hide key toggle is on.
 * @param {{getItem?: (key: string) => string|null}|null} [storage]
 * @returns {boolean}
 */
export function bankPickerHideKeyOn(storage) {
  try {
    const store = storage || globalThis.localStorage;
    return store?.getItem?.(HIDE_KEY_STORE) === "1";
  } catch {
    return false;
  }
}

/**
 * MC row meta: "Answer B · 1 pt", or only "1 pt" when Hide key is on.
 * When hidden, the answer letter is omitted so it never reaches the DOM.
 * @param {Record<string, unknown>} item
 * @param {boolean} hideKey
 * @returns {string}
 */
export function bankPickerAnswerMeta(item, hideKey) {
  const points = Number(item?.points || 1);
  const pt = `${points} pt`;
  if (hideKey) return pt;
  const answer = String(item?.correct_answer || "?").trim() || "?";
  return `Answer ${answer} · ${pt}`;
}

/**
 * True when HTML includes an MC answer letter such as "Answer B".
 * "Answer order" (rank chip) does not count.
 * @param {unknown} html
 * @returns {boolean}
 */
export function bankPickerHtmlHasAnswerKey(html) {
  return /\bAnswer\s+(?:[A-Da-d]|[?]|\d+)\b/.test(String(html || ""));
}

/**
 * Selection-bar labels and the Remove button state.
 * @param {number} count
 * @returns {{label: string, removeDisabled: boolean, removeTitle: string}}
 */
export function bankPickerSelectionBar(count) {
  const n = Number(count) || 0;
  return {
    label: `${n} selected`,
    removeDisabled: n === 0,
    removeTitle: n === 0 ? "Select questions to remove" : "",
  };
}

/**
 * One MC meta line as it is written into the picker list.
 * @param {Record<string, unknown>} item
 * @param {boolean} hideKey
 * @returns {string}
 */
export function bankPickerRowMetaHtml(item, hideKey) {
  const meta = bankPickerAnswerMeta(item, hideKey);
  return `<p class="hint compact" data-bank-mc-meta>${meta}</p>`;
}
