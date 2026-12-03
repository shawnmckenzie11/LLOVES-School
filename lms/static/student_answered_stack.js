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