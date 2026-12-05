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


/**
 * Escape text for HTML attribute and body content.
 * @param {unknown} value
 * @returns {string}
 */
function escapeDraft(value) {
  return String(value ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

/**
 * Ranking draft card. When Hide key is on, the answer-order block is omitted
 * entirely — it is not rendered and not hidden with CSS, so the key never
 * reaches the DOM, attributes, or in-page JSON.
 * @param {Record<string, unknown>} draft
 * @param {boolean} hideKey
 * @returns {string}
 */
export function bankDraftCardHtml(draft, hideKey) {
  const options = Array.isArray(draft?.options) ? draft.options : [];
  const order = Array.isArray(draft?.rank_key) ? draft.rank_key.map((value) => Number(value)) : [];
  const optionFields = options
    .map(
      (option, index) =>
        `<label>Option ${index + 1}<input data-draft-option value="${escapeDraft(option)}"></label>`
    )
    .join("");
  let orderBlock = "";
  if (!hideKey) {
    const orderFields = options
      .map((_, index) => {
        const selected = order[index];
        const choices = options
          .map((option, optionIndex) => {
            const on = optionIndex === selected ? " selected" : "";
            return `<option value="${optionIndex}"${on}>${optionIndex + 1} · ${escapeDraft(option)}</option>`;
          })
          .join("");
        return `<label>${index + 1}<select data-draft-order>${choices}</select></label>`;
      })
      .join("");
    orderBlock = `<p class="hint">Answer order, first to last.</p>
    <div class="bank-bot-order">${orderFields}</div>`;
  }
  return `<article class="bank-bot-draft card" data-bank-bot-draft="${Number(draft?.id)}">
    <p class="hint">Draft. Not in the bank until you add it.</p>
    <label>Stem<textarea data-draft-stem rows="3">${escapeDraft(draft?.stem || "")}</textarea></label>
    ${optionFields}
    ${orderBlock}
    <div class="row-actions">
      <button type="button" data-bank-bot-save class="secondary">Save draft</button>
      <button type="button" data-bank-bot-approve>Add to bank</button>
      <button type="button" data-bank-bot-discard class="secondary">Discard</button>
    </div>
  </article>`;
}

/**
 * Leak hits for a ranking draft: answer-order copy, order controls, rank_key
 * in attributes or JSON. Option text itself is not the key.
 * @param {unknown} html
 * @param {Record<string, unknown>} [draft]
 * @returns {string[]}
 */
export function bankDraftKeyHits(html, draft) {
  const text = String(html || "");
  const hits = [];
  if (/Answer order,\s*first to last/i.test(text)) hits.push("answer-order-label");
  if (/data-draft-order/.test(text)) hits.push("data-draft-order");
  if (/\bbank-bot-order\b/.test(text)) hits.push("bank-bot-order");
  if (/"rank_key"\s*:|'rank_key'\s*:|\brank_key=/.test(text)) hits.push("rank_key");
  if (/"rankKey"\s*:|'rankKey'\s*:|\brankKey=/.test(text)) hits.push("rankKey");
  const order = Array.isArray(draft?.rank_key) ? draft.rank_key.map((value) => Number(value)) : [];
  if (order.length) {
    const blob = JSON.stringify({ rank_key: order });
    const alt = JSON.stringify({ rankKey: order });
    if (text.includes(blob) || text.includes(alt)) hits.push("rank_key-json");
  }
  return hits;
}
