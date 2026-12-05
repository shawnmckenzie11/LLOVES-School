/**
 * Answered / minimized question list on the student score card (MCK-609).
 *
 * Copy strings are drafts pending Wonder. Keep them here so they are
 * easy to change in one place.
 */

const STACK_OPEN_KEY = "lloves-student-answered-stack-open";

/** Draft copy for the score-card row and list (pending Wonder). */
export const ANSWERED_COPY = {
  rowLabel: "Answered questions",
  stillOpenLine: (n) => {
    const count = Math.max(0, Number(n) || 0);
    return `${count} still open`;
  },
  stillOpenChip: "Still open",
  answeredChip: "Answered",
  closedChip: "Closed",
};

/**
 * sessionStorage key for one live run. A new class uses a new run key,
 * so a previous open state does not carry over.
 *
 * @param {string} [runKey]
 * @returns {string}
 */
export function answeredStackStorageKey(runKey) {
  const run = String(runKey || "").trim();
  return run ? `${STACK_OPEN_KEY}:${run}` : STACK_OPEN_KEY;
}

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
    onScreen.push(item);
  }
  return { onScreen, stack, openMinimizedUnanswered };
}

/**
 * @param {number} count
 * @param {boolean} expanded
 * @param {number} [stillOpen]
 * @returns {string}
 */
export function answeredStackAriaLabel(count, expanded, stillOpen) {
  const label = ANSWERED_COPY.rowLabel;
  if (expanded) return label;
  const open = Math.max(0, Number(stillOpen) || 0);
  if (open) return `${label}, ${ANSWERED_COPY.stillOpenLine(open)}`;
  const n = Math.max(0, Number(count) || 0);
  return n ? label : label;
}

/**
 * @param {string} [runKey]
 * @returns {boolean}
 */
export function readAnsweredStackExpanded(runKey) {
  try {
    return sessionStorage.getItem(answeredStackStorageKey(runKey)) === "1";
  } catch (_err) {
    return false;
  }
}

/**
 * @param {boolean} open
 * @param {string} [runKey]
 */
export function writeAnsweredStackExpanded(open, runKey) {
  try {
    sessionStorage.setItem(answeredStackStorageKey(runKey), open ? "1" : "0");
  } catch (_err) {
    /* ignore */
  }
}

/**
 * After partition, keep answered and minimized rows in the list.
 *
 * A live open board stays on screen. A lone answered MC is not pulled back.
 * Closed Show-your-work boards may stay on screen so the ink remains visible.
 * An open board does not pull answered, closed, or still-minimized items back.
 *
 * @param {{onScreen: any[], stack: any[], openMinimizedUnanswered: boolean}} split
 * @param {{liveBoardOpen?: boolean, visibleOpen?: any[], focusId?: number, hasAnswered?: (row: any) => boolean, keepOnScreen?: (row: any) => boolean, reopenedMinimized?: Set<string>}} [options]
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
  const reopened = options.reopenedMinimized instanceof Set ? options.reopenedMinimized : new Set();
  const belongsInList = (item) => {
    const minimized =
      Boolean(item?.students_minimized) &&
      !reopened.has(String(item?.id || ""));
    const answered = hasAnswered(item);
    const status = String(item?.status || "active");
    return minimized || answered || status === "closed";
  };
  if (liveBoardOpen) {
    // Keep the open board (and other open unanswered cards) up, but do
    // not pull answered, closed, or still-minimized items back on screen.
    stacked = visibleOpen.filter((item) => !belongsInList(item));
    const onScreenIds = new Set(stacked.map((item) => String(item?.id || "")));
    const reserved = new Set(stackForPill.map((item) => String(item?.id || "")));
    stackForPill = [
      ...stackForPill.filter((item) => !onScreenIds.has(String(item?.id || ""))),
      ...visibleOpen.filter((item) => {
        const id = String(item?.id || "");
        return Boolean(id) && belongsInList(item) && !onScreenIds.has(id) && !reserved.has(id);
      }),
    ];
  } else if (!stacked.length && stackForPill.length) {
    const hasOpenUnanswered = stackForPill.some(
      (item) => String(item?.status || "") !== "closed" && !hasAnswered(item)
    );
    if (hasOpenUnanswered) {
      const focusRow = stackForPill.find((item) => (Number(item.id) || 0) === focusId);
      const stillMinimized =
        Boolean(focusRow?.students_minimized) &&
        !reopened.has(String(focusRow?.id || ""));
      if (focusRow && !stillMinimized) {
        stacked = [focusRow];
        stackForPill = stackForPill.filter((item) => item !== focusRow);
      }
    } else {
      // Closed cards the caller wants visible (just-closed results, or a
      // closed board with ink) stay on screen. Other answered rows stay
      // in the list. Do not require every list row to be keepOnScreen.
      const stay = stackForPill.filter((item) => keepOnScreen(item));
      if (stay.length) {
        const stayIds = new Set(stay.map((item) => String(item?.id || "")));
        stacked = stay;
        stackForPill = stackForPill.filter((item) => !stayIds.has(String(item?.id || "")));
      }
    }
  }
  return {
    onScreen: stacked,
    stack: stackForPill,
    openMinimizedUnanswered: Boolean(split?.openMinimizedUnanswered),
  };
}

/**
 * Minimized bars only for rows that are not already in the list or on screen.
 * While the list is collapsed, leftover bars are never painted.
 *
 * @param {any[]} minimizedCards
 * @param {Set<string>|string[]} hiddenIds
 * @param {boolean} [expanded]
 * @returns {any[]}
 */
export function leftoverMinimizedBars(minimizedCards, hiddenIds, expanded) {
  if (!expanded) return [];
  const hidden =
    hiddenIds instanceof Set
      ? hiddenIds
      : new Set((Array.isArray(hiddenIds) ? hiddenIds : []).map((id) => String(id || "")));
  return (Array.isArray(minimizedCards) ? minimizedCards : []).filter(
    (item) => !hidden.has(String(item?.id || ""))
  );
}

/**
 * Sentence-case type label for a list row title.
 *
 * @param {unknown} kind
 * @returns {string}
 */
export function answeredKindLabel(kind) {
  const token = String(kind || "").toLowerCase();
  if (token === "mc" || token === "multiple_choice") return "Multiple choice";
  if (token === "numeric") return "Numeric";
  if (token === "poll" || token === "share") return "Poll";
  if (token === "rank") return "Rank";
  if (token === "team_draw") return "Draw";
  return "Question";
}

/**
 * @param {any} item
 * @returns {boolean}
 */
export function isGroupQuestion(item) {
  const mode = String(item?.response_mode || "");
  return mode === "group_consensus" || mode === "group_submit";
}

/**
 * @param {any} item
 * @param {(row: any) => boolean} hasAnswered
 * @returns {"open"|"answered"|"closed"}
 */
export function answeredRowStatus(item, hasAnswered) {
  const status = String(item?.status || "active");
  if (status === "closed") return "closed";
  if (typeof hasAnswered === "function" ? hasAnswered(item) : Boolean(item?.my_response)) {
    return "answered";
  }
  return "open";
}

/**
 * Build the shared list row model: {id, n, kind, isGroup, status}.
 *
 * @param {any} item
 * @param {number} n Push-order number (Q1 → 1).
 * @param {(row: any) => boolean} hasAnswered
 * @returns {{id: number, n: number, kind: string, isGroup: boolean, status: "open"|"answered"|"closed"}}
 */
export function toAnsweredListRow(item, n, hasAnswered) {
  const kindToken =
    item?.content?.type ||
    item?.content?.item_type ||
    item?.prompt?.kind ||
    item?.prompt?.payload?.type ||
    "";
  return {
    id: Number(item?.id) || 0,
    n: Math.max(0, Number(n) || 0),
    kind: answeredKindLabel(kindToken),
    isGroup: isGroupQuestion(item),
    status: answeredRowStatus(item, hasAnswered),
  };
}

/**
 * Visible title, e.g. "Q3 · Multiple choice".
 *
 * @param {{n: number, kind: string}} row
 * @returns {string}
 */
export function answeredRowTitle(row) {
  const n = Math.max(0, Number(row?.n) || 0);
  return `Q${n} · ${row?.kind || "Question"}`;
}

/**
 * @param {{status: string}} row
 * @returns {string}
 */
export function answeredRowChip(row) {
  const status = String(row?.status || "");
  if (status === "open") return ANSWERED_COPY.stillOpenChip;
  if (status === "closed") return ANSWERED_COPY.closedChip;
  return ANSWERED_COPY.answeredChip;
}

/**
 * Still-open rows first, then answered/closed newest first.
 *
 * @param {{n: number, status: string, id: number}[]} rows
 * @returns {typeof rows}
 */
export function sortAnsweredListRows(rows) {
  const list = Array.isArray(rows) ? rows.slice() : [];
  const open = list.filter((row) => row.status === "open");
  const rest = list
    .filter((row) => row.status !== "open")
    .sort((a, b) => (Number(b.n) || Number(b.id) || 0) - (Number(a.n) || Number(a.id) || 0));
  return [...open, ...rest];
}

/**
 * @param {{status: string}[]} rows
 * @returns {number}
 */
export function stillOpenCount(rows) {
  return (Array.isArray(rows) ? rows : []).filter((row) => row.status === "open").length;
}

/**
 * Auto-collapse when a newly published question id appears.
 *
 * @param {Iterable<string|number>} previousIds
 * @param {Iterable<string|number>} nextIds
 * @returns {boolean}
 */
export function shouldAutoCollapseAnsweredList(previousIds, nextIds) {
  const prev = new Set([...previousIds || []].map((id) => String(id || "")).filter(Boolean));
  if (!prev.size) return false;
  for (const id of nextIds || []) {
    const token = String(id || "");
    if (token && !prev.has(token)) return true;
  }
  return false;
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

