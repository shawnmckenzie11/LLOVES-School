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
 * After partition, keep answered and minimized rows in the pill.
 *
 * A live open board stays on screen. A lone answered MC is not pulled back.
 * Closed Show-your-work boards may stay on screen so the ink remains visible.
 *
 * @param {{onScreen: any[], stack: any[], openMinimizedUnanswered: boolean}} split
 * @param {{liveBoardOpen?: boolean, visibleOpen?: any[], focusId?: number, hasAnswered?: (row: any) => boolean, keepOnScreen?: (row: any) => boolean}} [options]
 * @returns {{onScreen: any[], stack: any[], openMinimizedUnanswered: boolean}}
 */
export function finalizeAnsweredStack(split, options = {}) {
  const liveBoardOpen = Boolean(options.liveBoardOpen);
  const visibleOpen = Array.isArray(options.visibleOpen) ? options.visibleOpen : [];
  const hasAnswered = typeof options.hasAnswered === "function" ? options.hasAnswered : () => false;
  const keepOnScreen = typeof options.keepOnScreen === "function" ? options.keepOnScreen : () => false;
  const focusId = Number(options.focusId) || 0;
  let stacked = Array.isArray(split?.onScreen) ? split.onScreen.slice() : [];
  let stackForPill = Array.isArray(split?.stack) ? split.stack.slice() : [];
  if (liveBoardOpen) {
    stacked = visibleOpen.slice();
    const onScreenIds = new Set(stacked.map((item) => String(item?.id || "")));
    stackForPill = stackForPill.filter((item) => !onScreenIds.has(String(item?.id || "")));
  } else if (!stacked.length && stackForPill.length) {
    const hasOpenUnanswered = stackForPill.some(
      (item) => String(item?.status || "") !== "closed" && !hasAnswered(item)
    );
    if (hasOpenUnanswered) {
      const focusRow = stackForPill.find((item) => (Number(item.id) || 0) === focusId);
      if (focusRow) {
        stacked = [focusRow];
        stackForPill = stackForPill.filter((item) => item !== focusRow);
      }
    } else if (stackForPill.length && stackForPill.every((item) => keepOnScreen(item))) {
      stacked = stackForPill.slice();
      stackForPill = [];
    }
  }
  return {
    onScreen: stacked,
    stack: stackForPill,
    openMinimizedUnanswered: Boolean(split?.openMinimizedUnanswered),
  };
}

/**
 * Minimized bars only for rows that are not already in the pill or on screen.
 *
 * @param {any[]} minimizedCards
 * @param {Set<string>|string[]} hiddenIds
 * @returns {any[]}
 */
export function leftoverMinimizedBars(minimizedCards, hiddenIds) {
  const hidden =
    hiddenIds instanceof Set
      ? hiddenIds
      : new Set((Array.isArray(hiddenIds) ? hiddenIds : []).map((id) => String(id || "")));
  return (Array.isArray(minimizedCards) ? minimizedCards : []).filter(
    (item) => !hidden.has(String(item?.id || ""))
  );
}

