/**
 * Staff question-bank tools on the bank tab and during a live class.
 *
 * Fetches only when a teacher opens or clicks a control. It is not part of
 * the student poll.
 */
import { api, escapeHtml } from "/static/common.js";
import { bankDraftCardHtml } from "/static/bank_picker_meta.js";

/** Last painted drafts, so Hide key can re-render without a second fetch. */
const paintedDrafts = new WeakMap();

/**
 * Wire Generate ranking and Recently removed on the question-bank tab.
 * @param {{classId: number, getScope: () => string, getType: () => string, getKind: () => string, getSelection: () => {any: boolean, ids: number[]}, onChanged: () => void, showMessage: (text: string) => void}} opts
 */
export function bindQuestionBankBot(opts) {
  const run = () => {
    generateRanking(opts.classId, selectionBody(opts), opts.showMessage, () => {
      opts.onChanged?.();
    }).catch((error) => opts.showMessage(errorText(error)));
  };
  document.getElementById("qbank-generate")?.addEventListener("click", run);
  document.getElementById("qbank-bulk-generate")?.addEventListener("click", run);
  document.getElementById("qbank-removed")?.addEventListener("click", () => {
    const host = document.getElementById("qbank-bot-removed");
    const panel = document.getElementById("qbank-bot");
    if (panel instanceof HTMLElement) panel.hidden = false;
    const title = document.getElementById("qbank-bot-title");
    if (title) title.textContent = "Recently removed";
    loadRemoved(opts.classId, host, opts.showMessage, () => opts.onChanged?.()).catch((error) =>
      opts.showMessage(errorText(error))
    );
  });
}

/**
 * @param {{getScope: () => string, getType: () => string, getKind: () => string, getSelection: () => {any: boolean, ids: number[]}, showMessage: (text: string) => void}} opts
 * @returns {Record<string, unknown>|null}
 */
export function selectionBody(opts) {
  const picked = opts.getSelection();
  if (picked.any && !picked.ids.length) {
    opts.showMessage("Select multiple-choice questions.");
    return null;
  }
  if (picked.ids.length) {
    return { question_ids: picked.ids, bank_scope: opts.getScope() };
  }
  const type = String(opts.getType() || "");
  if (type && type !== "mc") {
    opts.showMessage("Choose Multiple choice, or select multiple-choice questions.");
    return null;
  }
  return {
    bank_scope: opts.getScope() || "M1",
    question_type: "mc",
    kind: opts.getKind() || "",
  };
}

/**
 * Ask for drafts, then paint them. A missing key is explained and not retried.
 * @param {number} classId
 * @param {Record<string, unknown>|null} body
 * @param {(text: string) => void} showMessage
 * @param {() => void} onChanged
 * @param {{panel?: HTMLElement|null, removedHosts?: Iterable<Element>}} [hosts]
 * @returns {Promise<void>}
 */
export async function generateRanking(classId, body, showMessage, onChanged, hosts) {
  if (!body) return;
  const removedHosts = hosts?.removedHosts
    ?? document.querySelectorAll("#qbank-bot-removed, [data-bank-bot-removed]");
  removedHosts.forEach((node) => {
    node.innerHTML = "";
  });
  const panel = hosts?.panel ?? openPanel();
  const payload = await api(`/api/staff/class/${classId}/bank-bot/generate`, {
    method: "POST",
    body: JSON.stringify(body),
  });
  const note = payload.truncated
    ? "Drafts use the first multiple-choice questions in this filter. They stay out of the bank until you add them."
    : "These drafts are not in the bank until you add them.";
  showMessage(note);
  const status = panel?.querySelector("[data-bank-bot-status]");
  if (status) status.textContent = note;
  const hideKey = Boolean(hosts?.hideKeyOn?.());
  paintDrafts(panel?.querySelector("[data-bank-bot-drafts]"), payload.drafts || [], classId, showMessage, onChanged, hideKey);
}

/**
 * Show the question-bank tab panel.
 * @returns {HTMLElement|null}
 */
function openPanel() {
  const bank = document.getElementById("qbank-bot");
  if (bank instanceof HTMLElement && document.getElementById("qbank-generate")) {
    bank.hidden = false;
    const title = document.getElementById("qbank-bot-title");
    if (title) title.textContent = "Ranking drafts";
    return bank;
  }
  return null;
}

/**
 * @param {number} classId
 * @param {HTMLElement|null} host
 * @param {(text: string) => void} showMessage
 * @param {() => void} onChanged
 * @returns {Promise<void>}
 */
export async function loadRemoved(classId, host, showMessage, onChanged) {
  if (!(host instanceof HTMLElement)) return;
  const payload = await api(`/api/staff/class/${classId}/bank-bot/removed`);
  const rows = Array.isArray(payload.questions) ? payload.questions : [];
  if (!rows.length) {
    host.innerHTML = `<p class="hint">No recently removed questions.</p>`;
    return;
  }
  host.innerHTML = `<ul class="bank-bot-list">${rows
    .map(
      (row) => `<li class="bank-bot-row">
        <span>${escapeHtml(row.stem || "Question")}</span>
        <button type="button" data-bank-bot-undo="${Number(row.question_id)}">Undo</button>
      </li>`
    )
    .join("")}</ul>`;
  host.querySelectorAll("[data-bank-bot-undo]").forEach((button) => {
    button.addEventListener("click", () => {
      const questionId = Number(button.getAttribute("data-bank-bot-undo"));
      restoreQuestions(classId, [questionId], showMessage, onChanged)
        .then(() => loadRemoved(classId, host, showMessage, onChanged))
        .catch((error) => showMessage(errorText(error)));
    });
  });
}

/**
 * @param {number} classId
 * @param {number[]} questionIds
 * @param {(text: string) => void} showMessage
 * @param {() => void} onChanged
 * @returns {Promise<void>}
 */
async function restoreQuestions(classId, questionIds, showMessage, onChanged) {
  await api(`/api/staff/class/${classId}/bank-bot/restore`, {
    method: "POST",
    body: JSON.stringify({ question_ids: questionIds }),
  });
  showMessage("Restored to the bank.");
  onChanged?.();
}

/**
 * @param {Element|null|undefined} host
 * @param {Array<Record<string, unknown>>} drafts
 * @param {number} classId
 * @param {(text: string) => void} showMessage
 * @param {() => void} onChanged
 */
export function paintDrafts(host, drafts, classId, showMessage, onChanged, hideKey) {
  if (!(host instanceof HTMLElement)) return;
  const hidden = hideKey === true;
  paintedDrafts.set(host, { drafts, classId, showMessage, onChanged });
  if (!drafts.length) {
    host.innerHTML = "";
    return;
  }
  host.innerHTML = drafts.map((draft) => bankDraftCardHtml(draft, hidden)).join("");
  host.querySelectorAll("[data-bank-bot-draft]").forEach((card) => {
    if (!(card instanceof HTMLElement)) return;
    const draftId = Number(card.dataset.bankBotDraft);
    const source = drafts.find((row) => Number(row.id) === draftId);
    card.querySelector("[data-bank-bot-approve]")?.addEventListener("click", () => {
      approveDraft(classId, draftId, readDraft(card, source), showMessage, onChanged)
        .then(() => {
          card.remove();
          if (!host.contains(document.activeElement)) {
            if (!host.hasAttribute("tabindex")) host.tabIndex = -1;
            host.focus();
          }
        })
        .catch((error) => showMessage(errorText(error)));
    });
    card.querySelector("[data-bank-bot-save]")?.addEventListener("click", () => {
      api(`/api/staff/class/${classId}/bank-bot/drafts/${draftId}`, {
        method: "PATCH",
        body: JSON.stringify(readDraft(card, source)),
      })
        .then(() => showMessage("Draft saved. It is not in the bank yet."))
        .catch((error) => showMessage(errorText(error)));
    });
    card.querySelector("[data-bank-bot-discard]")?.addEventListener("click", () => {
      api(`/api/staff/class/${classId}/bank-bot/drafts/${draftId}/discard`, { method: "POST" })
        .then(() => card.remove())
        .catch((error) => showMessage(errorText(error)));
    });
  });
}

/**
 * Re-paint stored drafts when Hide key changes. The key stays in memory only.
 * @param {Element|null|undefined} host
 * @param {boolean} hideKey
 */
export function applyHideKeyToDrafts(host, hideKey) {
  if (!(host instanceof HTMLElement)) return;
  const state = paintedDrafts.get(host);
  if (!state) return;
  paintDrafts(host, state.drafts, state.classId, state.showMessage, state.onChanged, hideKey);
}

/**
 * @param {HTMLElement} card
 * @param {Record<string, unknown>|undefined} source
 * @returns {{stem: string, options: string[], rank_key: number[]}}
 */
function readDraft(card, source) {
  const stem = card.querySelector("[data-draft-stem]");
  const options = [...card.querySelectorAll("[data-draft-option]")].map((input) =>
    input instanceof HTMLInputElement ? input.value.trim() : ""
  );
  const selects = [...card.querySelectorAll("[data-draft-order]")];
  const rankKey = selects.length
    ? selects.map((select) => (select instanceof HTMLSelectElement ? Number(select.value) : 0))
    : Array.isArray(source?.rank_key)
      ? source.rank_key.map((value) => Number(value))
      : [];
  return {
    stem: stem instanceof HTMLTextAreaElement ? stem.value.trim() : "",
    options,
    rank_key: rankKey,
  };
}

/**
 * @param {number} classId
 * @param {number} draftId
 * @param {{stem: string, options: string[], rank_key: number[]}} body
 * @param {(text: string) => void} showMessage
 * @param {() => void} onChanged
 * @returns {Promise<void>}
 */
async function approveDraft(classId, draftId, body, showMessage, onChanged) {
  await api(`/api/staff/class/${classId}/bank-bot/drafts/${draftId}/approve`, {
    method: "POST",
    body: JSON.stringify(body),
  });
  showMessage("Added to the bank.");
  onChanged?.();
}

/**
 * @param {unknown} error
 * @returns {string}
 */
export function errorText(error) {
  return error instanceof Error ? error.message : String(error);
}
