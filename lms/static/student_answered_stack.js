/**
 * Answered / minimized question stack behind the header pill (MCK-609).
 */

const STACK_OPEN_KEY = "lloves-student-answered-stack-open";

/**
 * @param {any} item
 * @param {(row: any) => boolean} hasAnswered
 * @returns {boolean}
 */
export function itemCountsTowardStack(item, hasAnswered) {
  const status = String(item?.status || "active");
  if (status === "closed") return true;
  if (hasAnswered(item)) return true;
  if (item?.students_minimized) return true;
  return false;
}

/**
 * Split visible lifecycle cards into the on-screen active row and stack rows.
 *
 * @param {any[]} items Sorted visible question cards.
 * @param {number} focusId Newest open unanswered id.
 * @param {(row: any) => boolean} hasAnswered
 * @param {Set<string>} reopenedMinimized
 * @returns {{onScreen: any[], stack: any[], openMinimizedUnanswered: boolean}}
 */
export function partitionAnsweredStack(items, focusId, hasAnswered, reopenedMinimized) {
  const onScreen = [];
  const stack = [];
  let openMinimizedUnanswered = false;
  for (const item of items || []) {
    const id = Number(item?.id) || 0;
    const minimized =
      Boolean(item?.students_minimized) &&
      !reopenedMinimized.has(String(item?.id || ""));
    const answered = hasAnswered(item);
    const status = String(item?.status || "active");
    const isFocus =
      id > 0 && id === focusId && status !== "closed" && !answered && !minimized;
    if (isFocus) {
      onScreen.push(item);
      continue;
    }
    if (itemCountsTowardStack(item, hasAnswered)) {
      stack.push(item);
      if (minimized && !answered && status !== "closed") {
        openMinimizedUnanswered = true;
      }
      continue;
    }
    if (status !== "closed" && !answered) {
      stack.push(item);
    }
  }
  return { onScreen, stack, openMinimizedUnanswered };
}

/**
 * @param {number} count
 * @param {boolean} expanded
 * @returns {string}
 */
export function answeredStackAriaLabel(count, expanded) {
  if (expanded) return "Hide answered questions";
  const n = Math.max(0, Number(count) || 0);
  return `Show ${n} answered question${n === 1 ? "" : "s"}`;
}

/**
 * @returns {boolean}
 */
export function readAnsweredStackExpanded() {
  try {
    return sessionStorage.getItem(STACK_OPEN_KEY) === "1";
  } catch (_err) {
    return false;
  }
}

/**
 * @param {boolean} open
 */
export function writeAnsweredStackExpanded(open) {
  try {
    sessionStorage.setItem(STACK_OPEN_KEY, open ? "1" : "0");
  } catch (_err) {
    /* ignore */
  }
}

export { STACK_OPEN_KEY };
/**
 * MCK-618: tag and score chip on a Formative stack row.
 * Waiting shows "Waiting for feedback" and "–/N" (no type label, so the
 * title is not truncated). Approved shows the type label and "E/N".
 * Other questions return "".
 *
 * @param {any} item Student lifecycle card.
 * @returns {string} Trusted HTML (numbers and fixed copy only).
 */
export function formativeRowTag(item) {
  const view = item?.formative;
  if (!view || typeof view !== "object") return "";
  const possible = Math.max(0, Number(view.possible) || 0);
  const type = '<span class="answered-stack-type">Formative</span>';
  if (view.state === "approved") {
    const earned = Math.max(0, Number(view.earned) || 0);
    return `${type}<span class="formative-score-chip is-approved">${earned}/${possible}</span>`;
  }
  if (view.state === "waiting") {
    return `<span class="formative-wait-tag">Waiting for feedback</span><span class="formative-score-chip">–/${possible}</span>`;
  }
  return "";
}

/**
 * Count of approved Formative cards, used to pulse the pill once per approval.
 * @param {any[]} items
 * @returns {number}
 */
export function approvedFormativeCount(items) {
  return (items || []).filter((item) => item?.formative?.state === "approved").length;
}


/**
 * Note beside the student score: count of Formative answers still waiting.
 * Copy goes to Wonder. Empty when none are pending.
 *
 * @param {any[]} items Student live items.
 * @returns {string}
 */
export function waitingFeedbackNote(items) {
  const n = (items || []).filter((item) => item?.formative?.state === "waiting").length;
  if (!n) return "";
  return n === 1 ? "1 waiting for feedback" : `${n} waiting for feedback`;
}
