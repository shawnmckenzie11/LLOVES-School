
/**
 * Phone-first student live-class home: Live response shell + chrome boards.
 */
import { formatQuestionHtml, renderLiveQuestionMath } from "/static/common.js";
import {
  contentFromPushedQuestionCard,
  escapeText,
  lifecycleAnswerKind,
  lifecyclePromptHtml,
  liveAnswerControlsHtml,
  liveChoiceLabels,
  liveQuestionHeadHtml,
  mountQuestionLightbox,
  newestOpenQuestionId,
  newQuestionScrollPlan,
  questionCardLayout,
  STUDENT_BOARD_FEEDBACK_LEAD,
  syncQuestionLightbox,
} from "/static/live_question_card.js";
import { mcResultsGraphHtml, numericResultsGraphHtml } from "/static/mc_results_graph.js";
import { compareQuestionPushOrder, questionPushLabel } from "/static/student_question_order.js";
import { cardOwnsLivePrompt } from "/static/live_prompt_once.js";
import { phonePointsChipHtml } from "/static/publish_points.js";
import { liveTiming } from "/static/live_timing.js";
import {
  SNAPSHOT_KINDS,
  createPushCounts,
  createStampChain,
  groupStateDecision,
  postcardHandling,
  revealWaitsForServerScore,
} from "/static/live_push_apply.js";
import { applyLivePrefetch, clearLiveQuestionHttpCache, fetchLivePrefetchCards, registerLiveCacheClearOnUnload } from "/static/live_prefetch.js";
import {
  registerLiveSubmitRefreshAfterImageGate,
  syncQuestionImagePaint,
  syncQuestionImageSubmitGates,
} from "/static/live_question_image_gate.js";
import {
  paintSubmitDisabled,
  questionImagesReady,
  submitReadyWithImages,
} from "/static/live_submit_readiness.js";
import {
  inertLiveCardInputs,
  liveCardInputsLocked,
  rankSubmitReadyWhenUnlocked,
} from "/static/live_close_lock.js";
import { shouldHideStudentWaitLine } from "/static/live_waiting_room.js";
import { paintEyesUp } from "/static/eyes_up.js";
import { noteBoardShow, noteBoardShowAll, syncPollFromPayload, syncShownBoards } from "/static/poll_board_show.js";
import {
  POLL_BACKOFF_BASE_MS,
  RECONNECT_PENDING_MS,
  RECONNECT_STUCK_MS,
  STUDENT_STALENESS_PILL_MS,
  applyPollRtt,
  artifactMountAction,
  isLiveStateBusy,
  mediaMountKey,
  markLiveDataStale,
  notePollBusyBackoff,
  reconnectCopy,
  reconnectMode,
  retryAfterMsFromResponse,
  staleIndicatorHidePlan,
  staleIndicatorShouldShow,
  studentStalePillCopy,
  scheduledPollDelayMs,
  shouldApplyLiveSnapshot,
} from "/static/live_poll_feel.js";
import { draftFailureNote, groupFlowReplySkipsResync } from "/static/phone_save.js";
import {
  CATCHING_UP_COPY,
  connectLiveNewsWire,
  createQuietStreak,
  newsStateDelayMs,
  newsStreamOpen,
  studentFallbackPollMs,
  studentSessionOver,
} from "/static/live_news_wire.js";
import {
  kickQuestionBoardPolls,
  lockStudentQuestionBoardClosed,
  mountStudentQuestionBoards,
  paintBoardFeedback,
} from "/static/question_board_ui.js";
import {
  createEngagementEpochGuard,
  STUDENT_STATE_FETCH_MS,
} from "/static/student_engagement_epoch.js";
import { armStudentStateAbort, STUDENT_RETRY_FLOOR_MS } from "/static/student_state_poll_mck607.js";
import {
  ANSWERED_COPY,
  answeredRowChip,
  answeredRowTitle,
  approvedFormativeCount,
  formativeRowTag,
  waitingFeedbackNote,
  answeredStackAriaLabel,
  finalizeAnsweredStack,
  leftoverMinimizedBars,
  partitionAnsweredStack,
  readAnsweredStackExpanded,
  shouldAutoCollapseAnsweredList,
  sortAnsweredListRows,
  stillOpenCount,
  toAnsweredListRow,
  writeAnsweredStackExpanded,
} from "/static/student_answered_stack.js";
import {
  bindWhiteboard,
  boardAuthLost,
  boardWriteRejected,
  createBoardDeltaPoll,
  createPresenceQueue,
  cursorAfterOps,
  normalizeBoardPoint,
  noteBoardRun,
  clearBoardRefreshCue,
  isFreshBoardRunKey,
  isQuestionBoardRunKey,
  opsAboveCursor,
  showBoardRefreshCue,
  snapshotReplacesInk,
} from "/static/live_whiteboard.js";
import { classBoardPaintMode, studentShownMembers } from "/static/whiteboard_formative.js";
import {
  canvasToPngDataUrl,
  drawSubmitVisible,
  isDrawQuestion,
} from "/static/team_draw.js";
import { featureOn } from "/static/teacher_features.js";
import { nameWithAvatar, paintAvatar } from "/static/student_avatars.js";
import { rankStackHtml } from "/static/rank_stack.js";
import {
  lockButtonHtml,
  showLockButton,
  undoButtonHtml,
  phoneCueHtml,
  phoneResultsHtml,
  readOnlyOrderHtml,
  raceDisplayOptions,
} from "/static/rank_challenge_phone.js";
import { fullOrderHtml } from "/static/rank_full_order.js";
import {
  GROUP_INSTRUCTION_COPY,
  consensusWaitHtml,
  groupInstructionHtml,
} from "/static/group_instructions.js";
import {
  RANK_ORDER_CHANGED_NOTE,
  liveRankCardHtml,
  mcFlowStep,
  mcLockedHtml,
  mcMatchHtml,
  groupSubmitCardIsStale,
  mergeGroupSubmitState,
  turnsCardIsStale,
} from "/static/group_flows.js";
import {
  UNSENT_ANSWER_COPY,
  classifyUnsentFailure,
  clearUnsentAnswers,
  forgetUnsentAnswer,
  listUnsentAnswers,
  markUnsentClosed,
  pruneUnsentAnswers,
  rememberUnsentAnswer,
  unsentResendDecision,
  unsentStudentKey,
} from "/static/unsent_answer.js";

/** Owner flags for this live room. Off features must not fetch or listen. */
const mediaFeature = featureOn("media");
const whiteboardFeature = featureOn("whiteboard");
const boardFeature =
  whiteboardFeature || featureOn("team_draw") || featureOn("group_draw");
const slidesImportFeature = featureOn("slides_import");
const drawFeature = featureOn("team_draw") || featureOn("group_draw");

const waitEl = document.getElementById("student-wait");
const gameShowWelcomeEl = document.getElementById("game-show-welcome");
const promptPollTotals = document.getElementById("prompt-poll-totals");
const displayTimeEl = document.getElementById("me-display-time");
const meEl = document.getElementById("me-board");
const boardEl = document.getElementById("class-board");
const roundBannerEl = document.getElementById("student-round-banner");
const promptShell = document.getElementById("prompt-shell");
const questionFrame = document.getElementById("question-frame");
const liveQuestionStack = document.getElementById("live-question-stack");
const liveQuestionStackBody = document.getElementById("live-question-stack-body");
const newQuestionPill = document.getElementById("new-question-pill");
/** Card id waiting behind the "New question ↓" pill. */
let pendingNewQuestionId = "";
const studentQuestionDock = document.getElementById("student-question-dock");
const answeredStackHost = document.getElementById("me-answered-stack");
const answeredToggle = document.getElementById("answered-toggle");
const answeredList = document.getElementById("answered-list");
let answeredStackExpandedRowId = "";
/** MCK-618: approved Formative cards already seen (-1 before the first paint). */
let answeredStackApprovedSeen = -1;
/** @type {any[]|null} */
let answeredStackLastItems = null;
/** @type {string[]} */
let answeredStackSeenIds = [];
let answeredStackUiReady = false;
/** @type {Set<string>} */
let answeredListQuestionIds = new Set();
/** @type {string[]} */
let answeredStackPrevOnScreenIds = [];
/** @type {((item: any, session: any[]) => string) | null} */
let answeredStackCardRenderer = null;
const promptFeedback = document.getElementById("prompt-feedback");
const promptFeedbackLead = document.getElementById("prompt-feedback-lead");
const promptFeedbackWhy = document.getElementById("prompt-feedback-why");
const promptFeedbackHelper = document.getElementById("prompt-feedback-helper");
const promptFeedbackClose = document.getElementById("prompt-feedback-close");
const promptDismiss = document.getElementById("prompt-dismiss");
const promptAck = document.getElementById("prompt-ack");
const mediaPane = document.getElementById("media-pane");
const mediaFrame = document.getElementById("media-frame");
const mediaLock = document.getElementById("media-lock");
const canvasPane = document.getElementById("canvas-pane");
const teamDrawPhone = document.getElementById("team-draw-phone");
const teamDrawMystery = document.getElementById("team-draw-mystery");
const teamDrawStep4Banner = document.getElementById("team-draw-step4-banner");
const teamDrawTurnPill = document.getElementById("team-draw-turn-pill");
const teamDrawSubmit = document.getElementById("team-draw-submit");
const canvasLock = document.getElementById("canvas-lock");
const studentCanvas = document.getElementById("student-canvas");
const canvasCursors = document.getElementById("canvas-cursors");
const slidesPane = document.getElementById("slides-pane");
const slidesFrame = document.getElementById("slides-frame");
const slidesEmpty = document.getElementById("slides-empty");
const SLIDES_EMPTY_COPY = "No slides are connected yet.";
const SLIDES_WAITING_COPY = "Teacher hasn't shared this slide yet";
const mediaStem = document.getElementById("media-stem");
const mediaChip = document.getElementById("media-chip");
const mediaCaption = document.getElementById("media-caption");
const mediaToast = document.getElementById("media-toast");
const mediaAnswers = document.getElementById("media-answers");
const mediaEncore = document.getElementById("media-encore");
const mediaEncoreLink = document.getElementById("media-encore-link");
const meAvatarEl = document.getElementById("me-avatar");
const meNameEl = document.getElementById("me-name");
const meChipEl = document.getElementById("me-meet-chip");
const meEngagementEl = document.getElementById("me-engagement");
const meEngagementFlashEl = document.getElementById("me-engagement-flash");
const meGroupEngagementEl = document.getElementById("me-group-engagement");
const meRankEl = document.getElementById("me-rank");
const meRankValueEl = document.getElementById("me-rank-value");
const meRankOfEl = document.getElementById("me-rank-of");
const saveWorkBtn = document.getElementById("save-work");
const saveWorkToast = document.getElementById("save-work-toast");
if (document.documentElement) {
  document.documentElement.classList.add("js-live-image-fade");
}
const body = document.body;
const SAVE_WORK_OK = "Saved to your downloads.";
/** @type {string} */
let lastWelcomeKey = "";
const SAVE_WORK_EMPTY = "Nothing to save yet.";
/** @type {number} */
let saveWorkToastTimer = 0;

/** @type {number | null} */
let lastPromptId = null;
/** @type {string} */
let lastMediaUrl = "";
/** Mount key of the student Artifact iframe. Polls must not assign ``src`` again. */
let lastMediaMountKey = "";
/** @type {string} */
let lastMediaSig = "";
/** @type {string} */
let lastToastKey = "";
/** @type {string} */
let lastCueId = "";
/** @type {string} */
let lastMeetSig = "";
/** @type {string} */
let lastFeedbackKey = "";
/** @type {boolean} */
let feedbackDismissed = false;
/** True after a keyed waiting-room submit until the student hits Close. */
let holdJoinFeedback = false;
/** Prompt ids explicitly dismissed after submission. */
const dismissedPromptIds = new Set();
/** Question cards and surfaces minimized into the right-hand dock. */
const dockedLiveCardKeys = new Set();
/** Cards this phone reopened after the teacher's Minimize. Not stored. */
const studentReopenedMinimized = new Set();
/** sessionStorage prefix for minimized questions, one entry per student and run. */
const DOCKED_QUESTION_STORE = "lloves.dockedQuestions";
/** ``student:run`` scope restored this page load. Empty before that. */
let dockedQuestionsLoadedFor = "";
/** Floating panes currently following a held pointer. Do not remount or hide. */
const activePaneDrags = new Set();
/** Original parent/sibling so Reset can put a reparented card back. */
const paneHomes = new WeakMap();
/** Unsaved per-card answers preserved across state polls. */
const liveCardDrafts = new Map();

/**
 * A card closed (for example at 0:00, MCK-27) while this student still had
 * an unsent answer typed. Say so and show what they typed, instead of the
 * text silently disappearing.
 * @param {any} item Lifecycle item from /state.
 * @returns {string}
 */
function unsentDraftNoteHtml(item) {
  if (String(item?.status || "") !== "closed" || item?.my_response) return "";
  const draft = liveCardDrafts.get(`${Number(item?.id)}:individual`);
  if (!draft || typeof draft !== "object") return "";
  const typed = String(draft.text ?? draft.value ?? draft.choice ?? "").trim();
  if (!typed) return "";
  return `<p class="student-live-unsent" role="status">Answers closed before yours was sent. You typed: <q>${escapeText(
    typed.slice(0, 300)
  )}</q></p>`;
}

/**
 * localStorage for unsent answers, or null when the browser blocks it.
 * @returns {Storage|null}
 */
function unsentStore() {
  try {
    return window.localStorage;
  } catch (_err) {
    return null;
  }
}

/**
 * Drop stale outbox rows (TTL, other or ended session). Safe to call often.
 * @param {any} [payload] Latest /state body; null on load prunes by TTL only.
 */
function pruneUnsentOutbox(payload) {
  try {
    pruneUnsentAnswers(unsentStore(), {
      liveSessionId: payload?.live_session_id,
      sessionEnded: Boolean(payload && (payload.status === "ended" || payload.celebrate)),
    });
  } catch (err) {
    window.llovesSentryReport?.(err, "unsent-answer-prune");
  }
}

/** Roster id the outbox last saw. A different student on this tab clears it. */
let unsentOwnerStudentId = 0;

/**
 * Clear the outbox when this tab now belongs to a different student.
 * @param {any} payload
 */
function noteUnsentOwner(payload) {
  const id = Number(payload?.me?.id) || 0;
  if (!id) return;
  if (unsentOwnerStudentId && unsentOwnerStudentId !== id) clearUnsentAnswers(unsentStore());
  unsentOwnerStudentId = id;
}

// On load: TTL and legacy raw-token rows go before anything reads them.
pruneUnsentOutbox(null);

/**
 * Person key for the outbox: roster id, else this tab's visit token.
 * @returns {{studentId: number, visitToken: string, studentKey: string}}
 */
function currentUnsentIdentity() {
  const studentId = Number(lastStudentPayload?.me?.id) || 0;
  const visitToken = String(document.body?.dataset?.visitToken || "").trim();
  return {
    studentId,
    visitToken,
    studentKey: unsentStudentKey({ studentId, visitToken }),
  };
}

/**
 * Lifecycle item id for a prompt, when the latest state still has the card.
 * @param {number} promptId
 * @returns {number}
 */
function itemIdForPrompt(promptId) {
  const pools = []
    .concat(lastStudentPayload?.active_questions || [])
    .concat(lastStudentPayload?.closed_results || [])
    .concat(lastStudentPayload?.saved_cards || []);
  const row = pools.find((item) => Number(item?.prompt?.id) === Number(promptId));
  return Number(row?.id) || 0;
}

/**
 * Outbox rows for this student, including ones we will not send.
 * @returns {any[]}
 */
function heldUnsentRows() {
  return listUnsentAnswers(unsentStore(), currentUnsentIdentity(), { includeHeld: true });
}

/**
 * Stored answer for one card, if this student still has one.
 * @param {any} item
 * @returns {any|null}
 */
function heldUnsentForItem(item) {
  const promptId = Number(item?.prompt?.id) || 0;
  const itemId = Number(item?.id) || 0;
  return (
    heldUnsentRows().find((row) => {
      const pid = Number(row?.promptId) || 0;
      const iid = Number(row?.itemId) || 0;
      return (promptId && pid === promptId) || (itemId && iid === itemId);
    }) || null
  );
}

/**
 * Calm line while this card's answer is waiting to send.
 * @param {any} item
 * @returns {string}
 */
function unsentPendingNoteHtml(item) {
  if (String(item?.status || "") === "closed" || item?.my_response) return "";
  const row = heldUnsentForItem(item);
  if (!row || row.doNotSend) return "";
  return `<p class="student-live-unsent-pending" role="status">${escapeText(
    UNSENT_ANSWER_COPY
  )}</p>`;
}

/**
 * Copy a failed-outbox answer back into the in-memory draft for display only.
 */
function hydrateUnsentDrafts() {
  heldUnsentRows().forEach((row) => {
    const response = row?.response;
    if (!response || typeof response !== "object") return;
    const itemId = Number(row.itemId) || itemIdForPrompt(Number(row.promptId) || 0);
    if (!itemId) return;
    const key = `${itemId}:${row.action || "individual"}`;
    if (!liveCardDrafts.has(key)) liveCardDrafts.set(key, response);
  });
}

/**
 * Whether this lifecycle card already has a stored individual answer.
 * @param {any} item
 * @returns {boolean}
 */
function hasStoredIndividualAnswer(item) {
  const response = item?.my_response?.response;
  if (!response || typeof response !== "object") return false;
  if (String(response.kind || "") === "team_draw") return true;
  if (Array.isArray(response.order) && response.order.length) return true;
  const token = String(response.choice ?? response.value ?? response.text ?? "").trim();
  if (/^[A-Za-z]$/.test(token)) return true;
  return Boolean(token);
}

/**
 * Paint in-memory drafts from server ``my_response`` only (read-only; no POST).
 * @param {any} payload Latest ``/api/student/state`` body.
 */
function hydrateServerSavedAnswers(payload) {
  if (!payload || typeof payload !== "object") return;
  const pools = []
    .concat(payload.active_questions || [])
    .concat(payload.closed_results || [])
    .concat(payload.saved_cards || []);
  pools.forEach((item) => {
    const itemId = Number(item?.id) || 0;
    if (!itemId) return;
    const response = item?.my_response?.response;
    if (response && typeof response === "object") {
      const mode = String(item?.response_mode || "individual");
      const base =
        mode === "group_consensus"
          ? "vote"
          : mode === "group_submit"
            ? "group"
            : "individual";
      const key = `${itemId}:${base}`;
      if (!liveCardDrafts.has(key)) liveCardDrafts.set(key, response);
    }
    const group = item?.group_submit;
    if (group && typeof group === "object") {
      const pickKey = `${itemId}:group-pick`;
      if (group.my_pick && !liveCardDrafts.has(pickKey)) {
        liveCardDrafts.set(pickKey, { choice: String(group.my_pick) });
      }
      const groupKey = `${itemId}:group`;
      if (!liveCardDrafts.has(groupKey)) {
        liveCardDrafts.set(groupKey, {
          choice: String(group.choice || group.submitted_choice || ""),
        });
      }
    }
    const vote = item?.group_consensus?.my_vote;
    if (vote && typeof vote === "object") {
      const voteKey = `${itemId}:vote`;
      if (!liveCardDrafts.has(voteKey)) liveCardDrafts.set(voteKey, vote);
    }
  });
  const top = payload.my_response?.response;
  const promptId = Number(payload.prompt?.id) || 0;
  if (top && typeof top === "object" && promptId) {
    const itemId = itemIdForPrompt(promptId);
    if (itemId) {
      const key = `${itemId}:individual`;
      if (!liveCardDrafts.has(key)) liveCardDrafts.set(key, top);
    }
  }
}

/**
 * Keep a failed submit and return the calm error, or null when it must not retry.
 * @param {{promptId?: number, itemId?: number, action?: string, url?: string, body?: any, response?: any}} details
 * @param {{message?: string, error?: string, status?: number, pollClosed?: boolean}} failure
 * @returns {Error|null}
 */
function holdUnsentLiveAnswer(details, failure) {
  if (classifyUnsentFailure(failure) !== "offline") return null;
  const identity = currentUnsentIdentity();
  if (!identity.studentKey) return null;
  const promptId = Number(details.promptId) || 0;
  if (!promptId) return null;
  const response =
    details.response && typeof details.response === "object" ? details.response : {};
  const itemId = Number(details.itemId) || itemIdForPrompt(promptId);
  rememberUnsentAnswer(unsentStore(), {
    studentKey: identity.studentKey,
    studentId: identity.studentId,
    visitToken: identity.visitToken,
    promptId,
    itemId,
    sessionId: Number(lastStudentPayload?.live_session_id) || 0,
    action: details.action || "individual",
    url: details.url || "/api/student/live-prompt/response",
    body: details.body || { prompt_id: promptId, response },
    response,
  });
  if (itemId) liveCardDrafts.set(`${itemId}:${details.action || "individual"}`, response);
  const held = new Error(UNSENT_ANSWER_COPY);
  held.unsentHeld = true;
  window.queueMicrotask(() => {
    void flushUnsentAnswers();
  });
  return held;
}

/** One reconnect flush at a time. */
let unsentFlushPromise = null;

/**
 * POST one stored answer. Does not write the outbox.
 * @param {any} row
 * @returns {Promise<"sent"|"closed"|"forget"|"offline">}
 */
async function postOneUnsent(row) {
  let res;
  try {
    res = await fetch(
      row.url || "/api/student/live-prompt/response",
      visitFetchInit({
        method: "POST",
        headers: { "Content-Type": "application/json" },
        credentials: "same-origin",
        body: JSON.stringify(row.body || {}),
      })
    );
  } catch (_err) {
    return "offline";
  }
  let data = {};
  try {
    data = await res.json();
  } catch (_err) {
    return "offline";
  }
  if (res.ok && data.ok !== false) {
    const promptId = Number(row.promptId) || 0;
    const itemId = Number(row.itemId) || itemIdForPrompt(promptId);
    const pools = []
      .concat(lastStudentPayload?.active_questions || [])
      .concat(lastStudentPayload?.closed_results || []);
    const item = pools.find(
      (card) => Number(card?.prompt?.id) === promptId || Number(card?.id) === itemId
    );
    if (item && lastStudentPayload) {
      lastStudentPayload = mergeLifecycleSubmitResponse(lastStudentPayload, item, data);
      seedTallyTouchOptIn(lastStudentPayload, item);
    } else if (data.my_response && lastStudentPayload) {
      lastStudentPayload = { ...lastStudentPayload, my_response: data.my_response };
      seedTallyTouchOptIn(lastStudentPayload);
    }
    return "sent";
  }
  const kind = classifyUnsentFailure({
    message: data.error || "",
    error: data.error || "",
    status: res.status,
    pollClosed: data.poll_closed,
  });
  if (kind === "closed") return "closed";
  if (kind === "rejected") return "forget";
  return "offline";
}

/**
 * Send stored answers once the question is still open. Skip a closed one.
 * @returns {Promise<void>}
 */
async function flushUnsentAnswers() {
  if (typeof navigator !== "undefined" && navigator.onLine === false) return;
  if (studentOutageStartedAt) return;
  const previous = unsentFlushPromise || Promise.resolve();
  const run = previous.catch(() => {}).then(() => flushUnsentAnswersNow());
  unsentFlushPromise = run.finally(() => {
    if (unsentFlushPromise === run) unsentFlushPromise = null;
  });
  return unsentFlushPromise;
}

/**
 * Walk the outbox once. Closed questions stay on the device as a note.
 * @returns {Promise<void>}
 */
async function flushUnsentAnswersNow() {
  if (typeof navigator !== "undefined" && navigator.onLine === false) return;
  if (studentOutageStartedAt) return;
  noteUnsentOwner(lastStudentPayload);
  pruneUnsentOutbox(lastStudentPayload);
  const identity = currentUnsentIdentity();
  const rows = listUnsentAnswers(unsentStore(), identity);
  let changed = false;
  for (const row of rows) {
    const decision = unsentResendDecision(lastStudentPayload, row);
    if (decision === "wait") continue;
    if (decision === "send") {
      const outcome = await postOneUnsent(row);
      if (outcome === "offline") continue;
      if (outcome === "closed") markUnsentClosed(unsentStore(), row);
      else forgetUnsentAnswer(unsentStore(), row);
      changed = true;
      continue;
    }
    if (decision === "closed") markUnsentClosed(unsentStore(), row);
    else forgetUnsentAnswer(unsentStore(), row);
    changed = true;
  }
  pruneUnsentOutbox(lastStudentPayload);
  if (!changed || !lastStudentPayload) return;
  try {
    hydrateUnsentDrafts();
    paintLifecycleQuestionStack(lastStudentPayload);
    paintPrompt(lastStudentPayload);
  } catch (err) {
    window.llovesSentryReport?.(err, "unsent-answer-paint");
  }
}

/** In-flight lifecycle submit keys (`itemId:action`) to block double posts. */
const liveSubmitInFlight = new Set();
/** @type {number} */
let lastStateSeq = -1;
let lastPollStamp = "";
const engagementGuard = createEngagementEpochGuard();
function engagementEpochAdvances(data) {
  return engagementGuard.engagementEpochAdvances(data);
}
function noteEngagementEpoch(data) {
  engagementGuard.noteEngagementEpoch(data);
}
function adoptPolledEngagementRev(data) {
  engagementGuard.adoptPolledRev(data);
}
/** @type {AbortController | null} */
let studentStateAbort = null;
let lastPrefetchCh = "";
let lastTallyTouch = "";
let lastSlideRev = null;
/** One student /state at a time. A second tick waits until it finishes. */
let studentPollInFlight = false;
/** True when the in-flight /state abort came from a manual Retry. */
let studentManualRetry = false;
/** Epoch ms of the last accepted manual Retry. */
let lastStudentManualRetryAt = -1;
/**
 * One coalesced follow-up. A healthy overlap may run it once.
 * Busy / 503 keeps the backoff timer instead of firing immediately.
 */
let studentPollQueued = false;
let studentPollTimer = 0;
/** Automatic delay after busy/503. ``0`` keeps the slow fallback poll. */
let studentBackoffMs = 0;
/** Unchanged /state polls in a row (MCK-620). Any change resets it. */
const studentQuiet = createQuietStreak();
/** Consecutive fast /state polls for MCK-596 reset. */
let studentFastStreak = 0;
/** Epoch ms when live data went stale (backoff/slow/busy). ``0`` when fresh. */
let studentStaleSince = 0;
/** Epoch ms when the 8s pill became visible (MCK-596 min visible). */
let studentStalePillShownAt = 0;
let studentStaleHideTimer = 0;
/** Last applied ``/state`` frame (new seq or OK unchanged). */
let studentLastFreshFrameAt = 0;
/** News-driven /state. Pending copy says Catching up… and does not reload. */
let studentNewsFetch = false;
// MCK-627: postcards that carry the change. The chain decides when a
// pushed stamp part may replace this phone's; counts are per kind.
const stampChain = createStampChain();
const pushCounts = createPushCounts();
window.__llovesPushCounts = pushCounts;
window.__llovesStampChain = stampChain;
/** @type {Map<number, number>} item id -> newest applied group_rev */
const groupRevs = new Map();
/** @type {Set<number>} items with a team tap POST in flight */
const groupTapsInFlight = new Set();
/** @type {Map<number, any>} newest group_state held while that POST is out */
const groupBuffered = new Map();
/** @type {Set<string>} items closed by a push; late pushes never reopen them */
const pushClosedItems = new Set();
let studentResyncLabelTimer = 0;
/** Quiet retries after a pushed-question ``/state`` was shed. Not the 20s net. */
let studentNewsTries = 0;
/** One jittered full snapshot after a push card. A second postcard waits. */
let studentNewsTimer = 0;
/** @type {{stop: () => void, noteSeq: (seq: number) => void, sessionId: number}|null} */
let studentNewsWire = null;
/** Epoch ms when the current outage started. ``0`` when the frame is calm. */
let studentOutageStartedAt = 0;
let studentPendingTimer = 0;
let studentStuckTimer = 0;
/**
 * True once a full /state says ended or celebrate. The healthy poll then
 * slows to ``ENDED_POLL_MS`` (MCK-88 M1). ``unchanged`` bodies keep it.
 */
let studentSessionIsOver = false;
/** @type {any} */
let lastStudentPayload = null;
/** @type {string} */
let lastSummarySig = "";
/** @type {number} */
let toastHideTimer = 0;
/** @type {Record<string, number|string>} */
let lastArtifactSliders = { a: 1, h: 0, k: 0 };
const MEET_CUES = new Set(["cue.meet_open", "cue.meet_clear"]);
const MEET_CUE_COPY = {
  "cue.meet_open": "Meet your team",
  "cue.meet_clear": "Meet cleared",
};
const TEAMS_SPARK_CUES = new Set(["cue.teams_spark"]);
const TEAMS_SPARK_CUE_COPY = {
  "cue.teams_spark": "Shared spark",
};
const TEXT_RIDE_CUES = new Set(["cue.freeze", "cue.cons_unlock"]);
const TEXT_RIDE_CUE_COPY = {
  "cue.freeze": "Pause exploring. Answer from what you already see.",
  "cue.cons_unlock": "Now say what this graph shows must be true.",
};

/** Open Question waiting copy shown on the Phone during that round. */
const OPEN_QUESTION_WAIT_HTML = `
  <div class="student-wait-copy">
    <p>Use this time to ask any questions you have to make sure you're clear on the key ideas and skills from the module. Your questions could be about:</p>
    <ul>
      <li>module lessons you've completed independently</li>
      <li>team challenge questions from past classes</li>
      <li>formatives or my feedback on past questions you've attempted</li>
    </ul>
    <p>Honest, relevant questions about the math or the problem solving process earn points for you — and your team — by showing that you've made an effort to understand. Bonus points for answering peers' questions or asking ones when you don't normally speak up!</p>
  </div>
`;

/**
 * Fetch init with per-tab visit token header when available.
 * @param {RequestInit} [init]
 * @returns {RequestInit}
 */
function visitFetchInit(init) {
  if (typeof window.studentVisitFetchInit === "function") {
    return window.studentVisitFetchInit(init);
  }
  return init || {};
}

/**
 * Set a distinctive tab title for multi-tab testing.
 * @param {string} codename
 */
function setTabTitle(codename) {
  const name = (codename || "").trim();
  if (!name) return;
  document.title = `${name} · Class`;
}

/**
 * Format seconds as m:ss for the reserved display-time slot.
 * @param {unknown} value
 * @returns {string}
 */
function formatDisplayClock(value) {
  const n = Math.max(0, Math.floor(Number(value) || 0));
  return `${Math.floor(n / 60)}:${String(n % 60).padStart(2, "0")}`;
}

/** Teacher SessionTimer deadline (epoch ms), or 0 when idle/paused. */
let displayEndsAtMs = 0;

/**
 * Paint the reserved display-time slot above the student name.
 * Text only — never remounts chrome or toggles hidden.
 * @param {any} payload
 */
function paintDisplayTime(payload) {
  if (!displayTimeEl) return;
  const dt = payload && payload.display_time ? payload.display_time : {};
  if (teamChallengeOpen(payload)) {
    // MCK-171: no countdown on phones during a Team challenge (no rushing).
    displayEndsAtMs = 0;
    displayTimeEl.textContent = "—";
    displayTimeEl.dataset.state = "idle";
    return;
  }
  if (dt.running && dt.ends_at_ms) {
    displayEndsAtMs = Number(dt.ends_at_ms) || 0;
    const rem = displayEndsAtMs
      ? Math.max(0, Math.ceil((displayEndsAtMs - Date.now()) / 1000))
      : Number(dt.remaining_sec) || 0;
    displayTimeEl.textContent = formatDisplayClock(rem);
    displayTimeEl.dataset.state = "running";
    return;
  }
  displayEndsAtMs = 0;
  if (dt.paused) {
    displayTimeEl.textContent = formatDisplayClock(dt.remaining_sec);
    displayTimeEl.dataset.state = "paused";
    return;
  }
  const idleLabel = dt.label ? String(dt.label) : "";
  displayTimeEl.textContent = idleLabel === "—" ? "" : idleLabel;
  displayTimeEl.dataset.state = "idle";
}

/**
 * MCK-171: true while an open Team challenge is on this phone.
 * @param {any} payload
 * @returns {boolean}
 */
function teamChallengeOpen(payload) {
  const pools = [payload?.active_questions, payload?.live_items];
  return pools.some(
    (pool) =>
      Array.isArray(pool) &&
      pool.some((row) => String(row?.status || "") === "active" && row?.group_submit?.race)
  );
}

/**
 * Tick the reserved display-time slot while the teacher timer is running.
 */
function tickDisplayTime() {
  if (!displayTimeEl || displayTimeEl.dataset.state !== "running") return;
  if (!displayEndsAtMs) return;
  displayTimeEl.textContent = formatDisplayClock(
    Math.max(0, Math.ceil((displayEndsAtMs - Date.now()) / 1000))
  );
}

/**
 * Format a points value for the student boards.
 * @param {unknown} value
 * @returns {string}
 */
function pts(value) {
  const n = Number(value);
  if (!Number.isFinite(n)) return "0";
  return String(Math.round(n * 10) / 10);
}

/**
 * Paint private stats (points, team, optional rank).
 * Updates identity + stats nodes only — never remounts Save View.
 * @param {any} payload
 */
/** @type {string} */
let lastEngagementText = "";
/** @type {number} */
let engagementFlashTimer = 0;

/**
 * Numerator of an ``earned/possible`` label, including tenths.
 * @param {unknown} value
 * @returns {number | null}
 */
function engagementNumerator(value) {
  const text = String(value || "");
  const left = text.split("/")[0];
  const number = Number(left);
  return Number.isFinite(number) ? number : null;
}

/**
 * True when a live engagement label is a valid fraction, including decimals.
 * @param {unknown} value
 * @returns {boolean}
 */
function isEngagementFraction(value) {
  return /^\d+(?:\.\d+)?\/\d+$/.test(String(value || ""));
}

/**
 * Briefly show the awarded bonus next to the engagement total.
 * @param {number} delta
 */
function flashEngagementBonus(delta) {
  if (!meEngagementFlashEl || !(delta > 0)) return;
  const shown = Number(delta.toFixed(2));
  meEngagementFlashEl.textContent = `+${String(shown)}`;
  meEngagementFlashEl.hidden = false;
  if (engagementFlashTimer) window.clearTimeout(engagementFlashTimer);
  engagementFlashTimer = window.setTimeout(() => {
    meEngagementFlashEl.hidden = true;
    meEngagementFlashEl.textContent = "";
  }, 1400);
}

/**
 * Paint the engagement chip, flashing a bonus when the numerator gains a fraction.
 * @param {unknown} next
 */
function paintEngagementChip(next, epochData) {
  if (!meEngagementEl) return;
  if (epochData && !engagementEpochAdvances(epochData)) return;
  const text = String(next || "0/0");
  const prevN = engagementNumerator(lastEngagementText);
  const nextN = engagementNumerator(text);
  meEngagementEl.textContent = text;
  if (
    lastEngagementText &&
    prevN != null &&
    nextN != null &&
    nextN > prevN + 1e-9
  ) {
    const delta = Math.round((nextN - prevN) * 100) / 100;
    if (Math.abs(delta - Math.round(delta)) > 1e-9) {
      flashEngagementBonus(delta);
    }
  }
  lastEngagementText = text;
  if (epochData) noteEngagementEpoch(epochData);
}

/**
 * True when End Class left only the How-was-class celebration UI.
 * @param {any} payload
 * @returns {boolean}
 */
function studentCelebrateOnly(payload) {
  return Boolean(payload?.celebrate);
}


/**
 * Small note beside the score when Formative answers are waiting for feedback.
 * Copy goes to Wonder. Does not change the earned/possible numbers.
 * @param {any} payload
 */
function paintWaitingFeedbackNote(payload) {
  const note = document.getElementById("me-engagement-waiting");
  if (!(note instanceof HTMLElement)) return;
  const text = studentCelebrateOnly(payload) ? "" : waitingFeedbackNote(payload?.live_items);
  note.textContent = text;
  note.hidden = !text;
}

function paintMe(payload) {
  if (!meEl) return;
  const me = payload.me || {};
  if (engagementEpochAdvances(payload)) {
    paintEngagementChip(me.engagement || "0/0", payload);
    if (meGroupEngagementEl && !studentCelebrateOnly(payload)) {
      meGroupEngagementEl.textContent = String(me.group_engagement || "0/0");
    }
    noteEngagementEpoch(payload);
  }
  paintWaitingFeedbackNote(payload);
  if (studentCelebrateOnly(payload)) {
    meEl.hidden = true;
    if (answeredStackHost) answeredStackHost.hidden = true;
    if (answeredList instanceof HTMLElement) {
      answeredList.hidden = true;
      answeredList.replaceChildren();
    }
    return;
  }
  meEl.hidden = false;
  if (meAvatarEl) {
    meAvatarEl.hidden = !paintAvatar(meAvatarEl, me.character);
  }
  if (meNameEl) meNameEl.textContent = String(me.codename || "Student");
  const chip = String(payload.meet_chip || "").trim();
  if (meChipEl) {
    meChipEl.textContent = chip;
    meChipEl.hidden = !chip;
    if (chip) meChipEl.title = "Meet window only";
    else meChipEl.removeAttribute("title");
  }
  if (meRankEl) meRankEl.hidden = true;
  setTabTitle(String(me.codename || ""));
}

/**
 * Paint this student's team under the name/points/Save View card.
 * Names and avatars only — never scores or moods.
 * @param {any} payload
 */
function paintMyTeam(payload) {
  const list = document.getElementById("me-team-list");
  if (!list) return;
  if (studentCelebrateOnly(payload)) {
    list.hidden = true;
    list.innerHTML = "";
    return;
  }
  const team = payload && payload.my_team;
  const members = team && Array.isArray(team.members) ? team.members : [];
  if (!members.length) {
    list.innerHTML = "";
    list.hidden = true;
    return;
  }
  const title = escapeText(team.name || "Your team");
  list.hidden = false;
  list.innerHTML = `<p class="me-team-kicker">${title}</p><ul class="me-team-people">${members
    .map((row) => {
      const name = row.codename || row.first_name || "Student";
      return `<li>${nameWithAvatar(name, row.character)}</li>`;
    })
    .join("")}</ul>`;
}

/**
 * Show a short Save View status under the name row.
 * @param {string} text
 */
function showSaveWorkToast(text) {
  if (!saveWorkToast) return;
  saveWorkToast.textContent = text;
  saveWorkToast.hidden = false;
  if (saveWorkToastTimer) window.clearTimeout(saveWorkToastTimer);
  saveWorkToastTimer = window.setTimeout(() => {
    saveWorkToast.hidden = true;
  }, 2400);
}

/**
 * True when a live pane is mounted (not hidden / unchecked).
 * @param {HTMLElement | null} pane
 * @returns {boolean}
 */
function paneIsMounted(pane) {
  return Boolean(pane && !pane.hidden);
}

/**
 * Snapshot a canvas as a PNG data URL, or null.
 * @param {HTMLCanvasElement | null} canvas
 * @returns {string | null}
 */
function canvasPngDataUrl(canvas) {
  // Iframe canvases fail `instanceof HTMLCanvasElement` in the parent window.
  if (!canvas || canvas.nodeName !== "CANVAS" || !canvas.width || !canvas.height) {
    return null;
  }
  try {
    return canvas.toDataURL("image/png");
  } catch (_err) {
    return null;
  }
}

/**
 * Capture the first drawable canvas inside a same-origin media iframe.
 * @param {HTMLIFrameElement | null} iframe
 * @returns {{dataUrl: string, width: number, height: number} | null}
 */
function captureMediaFrame(iframe) {
  if (!(iframe instanceof HTMLIFrameElement) || !iframe.src) return null;
  try {
    const doc = iframe.contentDocument;
    if (!doc) return null;
    const canvases = Array.from(doc.querySelectorAll("canvas"));
    for (const canvas of canvases) {
      const dataUrl = canvasPngDataUrl(canvas);
      if (dataUrl) {
        return { dataUrl, width: canvas.width, height: canvas.height };
      }
    }
  } catch (_err) {
    return null;
  }
  return null;
}

/**
 * Load a data URL into an Image.
 * @param {string} dataUrl
 * @returns {Promise<HTMLImageElement>}
 */
function loadPngImage(dataUrl) {
  return new Promise((resolve, reject) => {
    const img = new Image();
    img.onload = () => resolve(img);
    img.onerror = () => reject(new Error("png"));
    img.src = dataUrl;
  });
}

/**
 * Download a PNG data URL to the student device.
 * @param {string} dataUrl
 * @param {string} filename
 */
function downloadPng(dataUrl, filename) {
  const link = document.createElement("a");
  link.href = dataUrl;
  link.download = filename;
  link.rel = "noopener";
  document.body.appendChild(link);
  link.click();
  link.remove();
}

/**
 * Collect same-origin stylesheet text for an SVG foreignObject snapshot.
 * @returns {string}
 */
function pageCssText() {
  let css = "";
  for (const sheet of document.styleSheets) {
    try {
      for (const rule of sheet.cssRules) css += `${rule.cssText}\n`;
    } catch (_err) {
      /* cross-origin sheets stay out */
    }
  }
  return css;
}

/**
 * Screenshot the student view and blit same-origin media / whiteboard canvases.
 * @returns {Promise<string>}
 */
async function captureEntireStudentView() {
  const root = document.querySelector(".student-home") || document.body;
  const width = Math.max(root.scrollWidth, window.innerWidth, 1);
  const height = Math.max(root.scrollHeight, window.innerHeight, 1);
  const layers = collectViewCanvases(root);
  const clone = root.cloneNode(true);
  if (clone instanceof HTMLElement) {
    clone.querySelectorAll("script, iframe").forEach((el) => el.remove());
    clone.style.width = `${width}px`;
    clone.style.minHeight = `${height}px`;
  }
  const wrap = document.createElement("div");
  wrap.setAttribute("xmlns", "http://www.w3.org/1999/xhtml");
  const style = document.createElement("style");
  style.textContent = pageCssText();
  wrap.appendChild(style);
  wrap.appendChild(clone);
  const serialized = new XMLSerializer().serializeToString(wrap);
  const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="${width}" height="${height}"><foreignObject width="100%" height="100%">${serialized}</foreignObject></svg>`;
  const url = `data:image/svg+xml;charset=utf-8,${encodeURIComponent(svg)}`;
  const img = await loadPngImage(url);
  const out = document.createElement("canvas");
  out.width = width;
  out.height = height;
  const ctx = out.getContext("2d");
  if (!ctx) throw new Error("png");
  ctx.fillStyle = "#0b1020";
  ctx.fillRect(0, 0, width, height);
  ctx.drawImage(img, 0, 0, width, height);
  for (const layer of layers) {
    try {
      const shot = await loadPngImage(layer.dataUrl);
      ctx.drawImage(shot, layer.x, layer.y, layer.w, layer.h);
    } catch (_err) {
      /* skip a tainted layer */
    }
  }
  return out.toDataURL("image/png");
}

/**
 * Media iframe + student whiteboard canvases, positioned in page pixels.
 * @param {Element} root
 * @returns {Array<{dataUrl: string, x: number, y: number, w: number, h: number}>}
 */
function collectViewCanvases(root) {
  const rootRect = root.getBoundingClientRect();
  const layers = [];
  const push = (dataUrl, el, fallbackW, fallbackH) => {
    if (!dataUrl || !(el instanceof Element)) return;
    const rect = el.getBoundingClientRect();
    if (rect.width < 2 || rect.height < 2) return;
    layers.push({
      dataUrl,
      x: rect.left - rootRect.left + root.scrollLeft,
      y: rect.top - rootRect.top + root.scrollTop,
      w: rect.width,
      h: rect.height || fallbackH || rect.width,
    });
  };
  if (paneIsMounted(mediaPane)) {
    const shot = captureMediaFrame(mediaFrame);
    if (shot) push(shot.dataUrl, mediaFrame, shot.width, shot.height);
  }
  if (paneIsMounted(canvasPane) && studentCanvas instanceof HTMLCanvasElement) {
    push(canvasPngDataUrl(studentCanvas), studentCanvas, studentCanvas.width, studentCanvas.height);
  }
  return layers;
}

/**
 * Save a PNG of the student view, including live media. No gradebook write.
 */
async function saveStudentWork() {
  try {
    const dataUrl = await captureEntireStudentView();
    downloadPng(dataUrl, "live-class-view.png");
    showSaveWorkToast(SAVE_WORK_OK);
  } catch (_err) {
    showSaveWorkToast(SAVE_WORK_EMPTY);
  }
}

/**
 * Named teams for the student scoreboard, from the board or group snapshot.
 * @param {any} payload
 * @returns {Array<{name:string,color?:string,score?:number}>}
 */
function namedScoreboardTeams(payload) {
  const fromBoard = ((payload?.scoreboard || {}).teams || []).filter(
    (team) => team && team.name !== "Class"
  );
  if (fromBoard.length) return fromBoard;
  return ((payload?.groups || []).filter((team) => team && team.name !== "Class"));
}

/**
 * Paint the public team scoreboard strip.
 * @param {any} payload
 */
function paintBoard(payload) {
  if (!boardEl) return;
  if (studentCelebrateOnly(payload)) {
    boardEl.hidden = true;
    boardEl.innerHTML = "";
    return;
  }
  const visible = Boolean((payload?.teacher_state || {}).scoreboard_visible);
  const teams = visible ? namedScoreboardTeams(payload) : [];
  if (!teams.length) {
    boardEl.innerHTML = "";
    boardEl.hidden = true;
    return;
  }
  boardEl.hidden = false;
  boardEl.innerHTML = `
    <p class="sb-kicker">Scores</p>
    <div class="sb-espn-board">
      ${teams
        .map(
          (team) =>
            `<div class="sb-espn" style="--team:${escapeText(team.color || "#0f766e")}">
              <span class="sb-espn-swatch" aria-hidden="true"></span>
              <div class="sb-espn-meta">
                <span class="sb-espn-name">${escapeText(team.name)}</span>
                <span class="sb-espn-score">${escapeText(pts(team.score))}</span>
              </div>
            </div>`
        )
        .join("")}
    </div>`;
}

/**
 * Show the active round label while scoring and clear it otherwise.
 * @param {any} payload
 */
function paintRoundBanner(payload) {
  if (!roundBannerEl) return;
  const label = payload.scoring ? String(payload.round_label || "").trim() : "";
  roundBannerEl.textContent = label;
  roundBannerEl.hidden = !label;
}

/** Wonder waiting-room line (pre–Generate teams / pre–Team Challenge). */
const WAITING_ROOM_WAIT_LINE = "Waiting room — class is about to begin.";

/**
 * Return one active published non-question lifecycle item.
 * @param {any} payload
 * @param {string} itemType
 * @returns {any|null}
 */
/**
 * Return the public item type for one student live-item row.
 * @param {any} row
 * @returns {string}
 */
function publishedItemType(row) {
  return String(
    row?.content?.item_type || row?.kind || row?.item?.item_type || ""
  ).toLowerCase();
}

function activePublishedItem(payload, itemType) {
  const wanted = String(itemType || "").toLowerCase();
  return (
    (payload?.live_items || []).find(
      (row) => row?.status === "active" && publishedItemType(row) === wanted
    ) || null
  );
}

/**
 * Student frame projection from LiveTeacherState.
 * @param {any} payload
 * @returns {{stage: string, seq: number, questions: boolean, media: boolean, canvas: boolean, slides: boolean, unlockMedia: boolean, unlockCanvas: boolean}}
 */
function studentProjection(payload) {
  const ts = (payload && payload.teacher_state) || {};
  const view = ts.student_view || {};
  const frames = ts.student_frames || {};
  const unlocks = ts.unlocks || {};
  const stage = String(ts.stage || "join");
  const seq = Number(ts.state_seq);
  const hasLifecycleQuestions = [
    ...(payload?.active_questions || []),
    ...(payload?.closed_results || []),
  ].some((row) => {
    const kind = String(
      row?.content?.item_type || row?.item_type || row?.kind || row?.prompt?.kind || "question"
    ).toLowerCase();
    return !["media", "whiteboard", "slides"].includes(kind);
  });
  const questionsMode = String(
    payload && payload.surface_questions_mode
      ? payload.surface_questions_mode
      : hasLifecycleQuestions
      ? "student"
      : view.questions || payload.question_view || (frames.questions === false ? "none" : "student")
  );
  const mediaItem = activePublishedItem(payload, "media");
  const whiteboardItem = activePublishedItem(payload, "whiteboard");
  const slidesItem = activePublishedItem(payload, "slides");
  const mediaMode = mediaItem
    ? mediaItem.publish_mode === "group_shared" ? "team" : "student"
    : String(view.media || (unlocks.media ? "student" : "none"));
  const canvasMode = payload && payload.surface_canvas_mode
    ? String(payload.surface_canvas_mode)
    : whiteboardItem
    ? whiteboardItem.publish_mode === "group_shared" ? "team" : "student"
    : String(view.canvas || (unlocks.canvas ? "student" : "none"));
  const slidesMode = slidesItem
    ? "student"
    : String(view.slides || (unlocks.slides ? "student" : "none"));
  const canvasAlign =
    canvasMode === "team" ? "team" : canvasMode === "student" ? "student" : "teacher";
  return {
    stage,
    seq: Number.isFinite(seq) ? seq : 0,
    questions: questionsMode !== "none",
    media: mediaMode !== "none",
    canvas: canvasMode !== "none",
    slides: slidesMode !== "none",
    unlockMedia: mediaMode !== "none",
    unlockCanvas: canvasMode !== "none",
    canvasAlign,
    questionsMode,
    mediaMode,
    canvasMode,
    slidesMode,
  };
}

/**
 * Unmount the student media iframe (no opacity flicker).
 */
function unmountStudentMedia() {
  if (!mediaFrame) return;
  mediaFrame.removeAttribute("src");
  lastMediaUrl = "";
  lastMediaMountKey = "";
  lastMediaSig = "";
}

/**
 * Apply student_frames / unlocks when state_seq changes or on first paint.
 * @param {any} payload
 * @returns {{media: boolean, canvas: boolean, unlockMedia: boolean}}
 */
/** True while the student board is the shared group board. */
let studentPresenceCollab = false;
/** True while the teacher is showing a board to the class. */
let classBoardHeld = false;
/** Board key this tab is drawing on. A shown copy of it stays writable. */
let studentOwnBoardKey = "";

/** @type {ReturnType<typeof createPresenceQueue> | null} */
let studentPresence = null;

/**
 * True after an ink write came back signed out (302 / 401). Queued strokes
 * are dropped and nothing more is posted until a /state succeeds (MCK-75).
 */
let studentBoardSignedOut = false;

/**
 * Stop posting ink for a signed-out tab: drop queued strokes, stop the
 * board poll, and paint the calm Reconnecting… strip. Never reloads.
 */
function noteStudentBoardSignedOut() {
  studentBoardSignedOut = true;
  studentPresenceQueue().drop();
  if (studentBoardPoll) studentBoardPoll.stop();
  setStudentReconnectBanner(true);
}

/** Last applied sequence on this student's team board. */
let studentBoardSince = 0;

/**
 * MCK-174 reopen cue lines (copy: Wonder, word for word).
 * wb.student.last / wb.student.fresh
 */
const WB_STUDENT_REOPEN_CUE = Object.freeze({
  last: "The board is back. Keep going.",
  fresh: "Fresh board. Start again here.",
});

/** Reopen cue showing under the board, or "" when none is. */
let studentReopenCue = "";
/**
 * MCK-181: the last reopen marker this page saw was Fresh board. It
 * outlives the cue line (a stroke clears that), so a board refetch that
 * fails right after a Fresh reopen still says Fresh, not "new class".
 */
let studentSawFreshReopen = false;

/**
 * True once this tab has loaded its own stored text labels for an
 * Individual board. They live on ``solo:<roster id>``, which the team
 * poll never reads, so a reload used to lose them on screen.
 */
let studentSoloLabelsLoaded = false;
let studentSoloLabelsLoading = false;

/** Run key of the live class this tab is drawing in. */
const studentBoardRun = { key: "" };

let studentBoardRefresh = null;

/** Last applied sequence on the teacher board. */
let studentTeacherSince = 0;

/** @type {ReturnType<typeof createBoardDeltaPoll> | null} */
let studentBoardPoll = null;

/**
 * One presence POST at a time for this student tab.
 * @returns {ReturnType<typeof createPresenceQueue>}
 */
function studentPresenceQueue() {
  if (studentPresence) return studentPresence;
  studentPresence = createPresenceQueue({
    /**
     * @param {Record<string, any>} body
     * @returns {Promise<any>}
     */
    send(body) {
      if (studentBoardSignedOut) return Promise.resolve(null);
      const payload = {
        ...body,
        since: studentBoardSince,
        teacher_since: studentTeacherSince,
        run_key: studentBoardRun.key || "",
      };
      if (!payload.client_batch_id) {
        payload.client_batch_id = `b-${Date.now().toString(16)}-${Math.random().toString(16).slice(2, 10)}`;
      }
      return fetch(
        "/api/student/canvas-presence",
        visitFetchInit({
          method: "POST",
          headers: { "Content-Type": "application/json" },
          credentials: "same-origin",
          body: JSON.stringify(payload),
        })
      ).then(async (res) => {
        // Logged out: the gate answers 302 (followed to the login page) or 401.
        if (boardAuthLost(res)) {
          noteStudentBoardSignedOut();
          return null;
        }
        let data = null;
        try {
          data = await res.json();
        } catch (_err) {
          data = null;
        }
        if (boardWriteRejected(res.status, data)) {
          await refreshStudentBoard();
          return null;
        }
        if (!res.ok) return null;
        if (noteBoardRun(studentBoardRun, data && data.run_key) === "changed") {
          await refreshStudentBoard();
          return null;
        }
        return data;
      });
    },
    /**
     * @param {any} data
     */
    onReply(data) {
      if (!data) return;
      const classMode = syncClassBoard(data);
      if (classMode === "show-class" || classMode === "keep-class") {
        bindStudentCanvas.setViewOnly?.(true);
        applyStudentBoardFeedback(data);
        return;
      }
      if (classMode === "clear-class") {
        bindStudentCanvas.setViewOnly?.(false);
        refreshStudentBoard();
        return;
      }
      if (data.snapshot) {
        applyStudentBoardSnapshot(data);
        if (classMode !== "show-own") applyStudentBoardFormative(data.formative);
        applyStudentBoardFeedback(data);
        return;
      }
      const teamOps = opsAboveCursor(data.ops_since, studentBoardSince);
      const teacherOps = opsAboveCursor(data.teacher_ops, studentTeacherSince);
      studentBoardSince = cursorAfterOps(studentBoardSince, teamOps);
      studentTeacherSince = cursorAfterOps(studentTeacherSince, teacherOps);
      if (
        (teamOps.length || teacherOps.length) &&
        typeof bindStudentCanvas.applyDelta === "function"
      ) {
        bindStudentCanvas.applyDelta({ ops_since: teamOps, teacher_ops: teacherOps });
        if (classMode !== "show-own") applyStudentBoardFormative(data.formative);
        applyStudentBoardFeedback(data);
        return;
      }
      if (classMode !== "show-own") applyStudentBoardFormative(data.formative);
      applyStudentBoardFeedback(data);
      const view = data?.canvas_view || data?.canvas_sync;
      if (view && typeof bindStudentCanvas.importRemote === "function") {
        bindStudentCanvas.importRemote(view, studentPresenceCollab);
      }
    },
  });
  return studentPresence;
}

/**
 * Queue a student stroke batch or text label.
 *
 * Hover cursors are not posted. A cursor rides on the drawing batch.
 * One request is in flight; further points wait for the next batch.
 * @param {{x: number, y: number} | {x: number, y: number}[]} p
 * @param {{ended?: boolean, strokeId?: string, text?: {id: string, text: string}, cursorOnly?: boolean, align?: string}} extra
 */
function postStudentCanvas(p, extra) {
  if (!(studentCanvas instanceof HTMLCanvasElement)) return;
  if (studentBoardSignedOut) return;
  const align = String(extra.align || "student");
  const text = extra.text;
  if (extra.cursorOnly) return;
  if (text) {
    const row = {
      text_id: text.id,
      text: text.text,
      x: text.x,
      y: text.y,
    };
    if (text.bold) row.bold = true;
    if (text.underline) row.underline = true;
    if (text.script === "super" || text.script === "sub") row.script = text.script;
    if (text.size != null && text.size !== "") {
      const token = String(text.size).trim().toUpperCase();
      row.size = token === "S" || token === "M" || token === "L" ? token : Number(text.size) || 2;
    }
    studentPresenceQueue().push(row);
    return;
  }
  if (extra.equation) {
    const eq = extra.equation;
    studentPresenceQueue().push({
      equation_id: eq.id,
      latex: eq.latex,
      x: eq.x,
      y: eq.y,
    });
    return;
  }
  if (extra.wipe) {
    studentPresenceQueue().push({
      op: "board_wipe",
      wipe_id: extra.wipe.wipe_id,
      id: extra.wipe.wipe_id,
    });
    return;
  }
  if (extra.unwipe) {
    studentPresenceQueue().push({
      op: "board_unwipe",
      unwipe_id: extra.unwipe.unwipe_id,
      id: extra.unwipe.unwipe_id,
      wipe_id: extra.unwipe.wipe_id,
    });
    return;
  }
  if (align !== "team" && align !== "student") return;
  const samples = Array.isArray(p) ? p : [p];
  const points = [];
  for (const sample of samples) {
    const norm = normalizeBoardPoint(studentCanvas, sample);
    if (norm) points.push([norm.x, norm.y]);
  }
  if (!points.length) return;
  const tail = points[points.length - 1];
  studentPresenceQueue().push({
    x: tail[0],
    y: tail[1],
    points,
    stroke_id: extra.strokeId || undefined,
    ended: Boolean(extra.ended),
  });
}

/**
 * Bind drawing, the Text tool, and group collab posts.
 */

/**
 * Push formative roster metadata from a board poll onto the live canvas.
 * @param {any} meta
 */
function applyStudentBoardFormative(meta) {
  if (!meta || typeof bindStudentCanvas.applyFormativePatch !== "function") return;
  bindStudentCanvas.applyFormativePatch(meta);
}

/**
 * @param {any} data Board poll or presence body.
 */
function applyStudentBoardFeedback(data) {
  if (data && typeof data.feedback === "string") paintStudentCanvasFeedback(data.feedback);
}

/**
 * Board this student is drawing on.
 *
 * A projected copy of that board must not replace the open stroke.
 * @param {any} data
 * @returns {string}
 */
function viewerBoardKey(data) {
  const mine = data && data.board_key ? String(data.board_key) : "";
  if (mine && mine !== "teacher") {
    studentOwnBoardKey = mine;
    return mine;
  }
  if (studentOwnBoardKey) return studentOwnBoardKey;
  const me = Number(data?.me?.id || lastStudentPayload?.me?.id) || 0;
  return me > 0 ? `solo:${me}` : "";
}

/**
 * Paint or clear the board the teacher is showing.
 *
 * A missing ``class_board`` key keeps the current board. ``null`` clears
 * it. The owner's own board keeps the open stroke and leaves Pen, Text,
 * Pen, Line, and Text stay usable. Another team's board is view only.
 * @param {any} data
 * @returns {"show-class" | "show-own" | "keep-class" | "clear-class" | "own"}
 */
function syncClassBoard(data) {
  const gridOn = syncShownBoards(document, data);
  syncPollFromPayload(document, data);
  if (gridOn) {
    if (classBoardHeld) {
      classBoardHeld = false;
      document.getElementById("canvas-pane")?.classList.remove("is-class-board");
      return "clear-class";
    }
    return "own";
  }
  if (!data || !Object.prototype.hasOwnProperty.call(data, "class_board")) {
    return classBoardHeld ? "keep-class" : "own";
  }
  const board = data.class_board;
  if (board && board.poll === true) {
    if (classBoardHeld) {
      classBoardHeld = false;
      document.getElementById("canvas-pane")?.classList.remove("is-class-board");
      return "clear-class";
    }
    return "own";
  }
  if (board && typeof board === "object" && board.canvas_view) {
    const legend = studentShownMembers(Array.isArray(board.legend) ? board.legend : []);
    if (typeof bindStudentCanvas.applyFormativePatch === "function") {
      bindStudentCanvas.applyFormativePatch({
        members: legend,
        always_show_names: false,
        projector_show_names: false,
      });
    }
    if (classBoardPaintMode(viewerBoardKey(data), board.board_key) === "show-own") {
      classBoardHeld = false;
      document.getElementById("canvas-pane")?.classList.remove("is-class-board");
      return "show-own";
    }
    classBoardHeld = true;
    if (typeof bindStudentCanvas.resetRun === "function") {
      bindStudentCanvas.resetRun(board.canvas_view);
    }
    document.getElementById("canvas-pane")?.classList.add("is-class-board");
    return "show-class";
  }
  const wasHeld = classBoardHeld;
  classBoardHeld = false;
  document.getElementById("canvas-pane")?.classList.remove("is-class-board");
  return wasHeld ? "clear-class" : "own";
}

function bindStudentCanvas() {
  if (!(studentCanvas instanceof HTMLCanvasElement)) return;
  let lastAlign = "student";
  const board = bindWhiteboard(studentCanvas, {
    penBtn: document.getElementById("student-canvas-pen"),
    lineBtn: document.getElementById("student-canvas-line"),
    equationBtn: document.getElementById("student-canvas-equation"),
    clearBtn: document.getElementById("student-canvas-clear"),
    undoBtn: document.getElementById("student-canvas-undo"),
    textBtn: document.getElementById("student-canvas-text"),
    color: "#12202e",
    fixedInkColor: true,
    cursorLayer: canvasCursors,
    formative: {
      enabled: false,
      members: [],
      isTeacher: false,
      isPhone: typeof window.matchMedia === "function" && window.matchMedia("(max-width: 480px)").matches,
      alwaysShowNames: false,
      projectorShowNames: false,
    },
    owner: () => {
      const id = lastStudentPayload?.me?.id;
      return id != null && id !== "" ? String(id) : "student";
    },
    canDraw: () => lastAlign !== "teacher" && !(canvasLock && !canvasLock.hidden),
    onText: (label) => postStudentCanvas(label, { text: label, align: lastAlign }),
    onEquation: (eq) => postStudentCanvas(eq, { equation: eq, align: lastAlign }),
    onWipe: (payload) => postStudentCanvas(null, { wipe: payload, align: lastAlign }),
    onUnwipe: (payload) => postStudentCanvas(null, { unwipe: payload, align: lastAlign }),
    onPoints: (points, ended, strokeId) => {
      if (studentReopenCue) clearStudentReopenCue();
      postStudentCanvas(points, { ended, strokeId, align: lastAlign });
    },
    onUndo: (stroke) => {
      studentPresenceQueue().push({
        op: "stroke_remove",
        stroke_id: stroke.id,
      });
    },
    onClear: (gone) => {
      for (const stroke of gone || []) {
        if (!stroke || !stroke.mine || !stroke.id) continue;
        studentPresenceQueue().push({
          op: "stroke_remove",
          stroke_id: stroke.id,
        });
      }
    },
    onRedo: (stroke) => {
      postStudentCanvas(stroke.points, {
        ended: true,
        strokeId: stroke.id,
        align: lastAlign,
      });
    },
  });
  bindStudentCanvas.setAlign = (align) => {
    lastAlign = String(align || "student");
    studentPresenceCollab = lastAlign === "team";
    board.setEnabled(lastAlign !== "teacher");
    board.setCollab(studentPresenceCollab);
  };
  /**
   * Freeze drawing while a class board is on screen.
   * @param {boolean} on
   */
  bindStudentCanvas.setViewOnly = (on) => {
    board.setEnabled(!on && lastAlign !== "teacher");
  };
  /**
   * @param {any} view
   * @param {boolean} collab
   */
  bindStudentCanvas.importRemote = (view, collab) => {
    board.importRemote(view, { collab });
  };
  bindStudentCanvas.applyDelta = (delta) => {
    board.applyDelta(delta);
  };
  /**
   * Paint one server view and drop this tab's open stroke.
   * @param {any} view
   */
  bindStudentCanvas.resetRun = (view) => {
    if (typeof board.resetRun === "function") board.resetRun(view);
  };
  bindStudentCanvas.applyFormativePatch = (meta) => {
    if (!meta || typeof board.setFormative !== "function") return;
    board.setFormative({
      members: meta.members || [],
      alwaysShowNames: Boolean(meta.always_show_names),
      projectorShowNames: Boolean(meta.projector_show_names),
    });
    board.refreshFormative?.();
  };
  ensureStudentBoardPoll();
}

/**
 * Poll teammate and teacher ink on every tab that is showing the board.
 *
 * One request is in flight, including tabs that hold a LiveNewsWire
 * stream. The poll stops while the whiteboard is hidden or the session
 * has ended.
 */

/**
 * Drop queued ink and paint the board for the run the server is on.
 *
 * Pending ops are not sent again. A 409 from an open Tip A tab never
 * reaches this function; that tab's queue already drops a non-OK body.
 */
function refreshStudentBoard() {
  if (!boardFeature) return Promise.resolve();
  if (studentBoardRefresh) return studentBoardRefresh;
  // The reset below drops text labels; reload this student's own ones.
  studentSoloLabelsLoaded = false;
  studentBoardRefresh = (async () => {
    const empty = { strokes: [], texts: [], cursors: [] };
    studentPresenceQueue().drop();
    studentBoardSince = 0;
    studentTeacherSince = 0;
    // End the open stroke before the refetch so later flushes cannot
    // re-post it once this tab learns the new run key.
    if (typeof bindStudentCanvas.resetRun === "function") {
      bindStudentCanvas.resetRun(empty);
    }
    const params = new URLSearchParams();
    params.set("since", "0");
    params.set("teacher_since", "0");
    let data = null;
    try {
      const res = await fetch(
        `/api/student/board/mine?${params}`,
        visitFetchInit()
      );
      data = await res.json();
    } catch (_err) {
      data = null;
    }
    // A flush that landed in the queue during the refetch is still the old run.
    studentPresenceQueue().drop();
    if (!data || data.ended) {
      if (data && data.ended && typeof bindStudentCanvas.resetRun === "function") {
        bindStudentCanvas.resetRun(empty);
      }
      if (studentCanvas instanceof HTMLCanvasElement) {
        // MCK-181 LOW-1: the refetch itself failed. If this run change is
        // a reopen (a cue is up, the last marker was Fresh, or the key is
        // a ~g<n> Fresh key), keep the reopen line, not the new-class one.
        showBoardRefreshCue(
          studentCanvas,
          data ? undefined : failedBoardFetchCue()
        );
      }
      return;
    }
    noteBoardRun(studentBoardRun, data.run_key);
    const classMode = syncClassBoard(data);
    if (classMode === "show-class" || classMode === "keep-class") {
      bindStudentCanvas.setViewOnly?.(true);
      studentBoardSince = Number(data.board_seq) || 0;
      studentTeacherSince = Number(data.teacher_board_seq) || 0;
      applyStudentBoardFeedback(data);
      return;
    }
    if (typeof bindStudentCanvas.resetRun === "function") {
      if (data.snapshot && data.canvas_view) {
        bindStudentCanvas.resetRun(data.canvas_view);
      } else {
        bindStudentCanvas.resetRun(empty);
        if (typeof bindStudentCanvas.applyDelta === "function") {
          bindStudentCanvas.applyDelta({
            ops: data.ops || [],
            teacher_ops: data.teacher_ops || [],
          });
        }
      }
    }
    studentBoardSince = Number(data.board_seq) || 0;
    studentTeacherSince = Number(data.teacher_board_seq) || 0;
    if (classMode !== "show-own") applyStudentBoardFormative(data.formative);
    applyStudentBoardFeedback(data);
    if (studentCanvas instanceof HTMLCanvasElement && !isQuestionBoardRunKey(data.run_key)) {
      // MCK-174: a Fresh board reopen also changes the run key. Keep the
      // reopen line instead of the new-class line.
      // A run change onto a ~g<n> key without the /state cue (a frozen tab,
      // or a page left open across a deploy) is still a Fresh board.
      const freshKey = isFreshBoardRunKey(data.run_key);
      if (!freshKey && !studentReopenCue) studentSawFreshReopen = false;
      showBoardRefreshCue(
        studentCanvas,
        studentReopenCue || (freshKey ? WB_STUDENT_REOPEN_CUE.fresh : undefined)
      );
    }
  })().finally(() => {
    studentBoardRefresh = null;
  });
  return studentBoardRefresh;
}

/**
 * Cue line for a board refetch that failed (MCK-181 LOW-1).
 *
 * ``undefined`` keeps the default new-class line: with no reopen signal
 * and no Fresh key, a failed refetch cannot tell a new class apart.
 * @returns {string | undefined}
 */
function failedBoardFetchCue() {
  if (studentReopenCue) return studentReopenCue;
  if (studentSawFreshReopen || isFreshBoardRunKey(studentBoardRun.key)) {
    return WB_STUDENT_REOPEN_CUE.fresh;
  }
  return undefined;
}

/**
 * Pull the board read forward.
 *
 * ``force`` reads even when the canvas pane is hidden, so Clear and
 * Show reach this phone without a ``/state`` rebuild.
 * @param {boolean} [force]
 */
function kickStudentBoardDelta(force) {
  if (!boardFeature) return;
  ensureStudentBoardPoll();
  if (studentBoardPoll && typeof studentBoardPoll.kick === "function") {
    studentBoardPoll.kick(Boolean(force));
  }
  kickQuestionBoardPolls(Boolean(force));
}

/**
 * Read a shown board when the postcard could not carry the drawing.
 *
 * Each phone waits a different slice of one second, so thirty seats do
 * not hit the board route in the same instant. This does not reload
 * ``/state``.
 */
let boardShowTimer = 0;
function scheduleBoardShowFetch() {
  if (boardShowTimer) window.clearTimeout(boardShowTimer);
  const wait = Math.floor(Math.random() * 1000);
  boardShowTimer = window.setTimeout(() => {
    boardShowTimer = 0;
    kickStudentBoardDelta(true);
  }, wait);
}

/**
 * Paint a board snapshot, replacing local ink when the head moved backwards.
 *
 * Clear purges the shared copy and starts the sequence again. A merge
 * would leave this tab's old strokes on screen.
 * @param {any} data
 */
function applyStudentBoardSnapshot(data) {
  const replace = snapshotReplacesInk(
    data && data.board_seq,
    data && data.since,
    studentBoardSince
  );
  if (typeof data.board_seq === "number" && (replace || data.board_seq >= studentBoardSince)) {
    studentBoardSince = data.board_seq;
  }
  if (
    typeof data.teacher_board_seq === "number" &&
    data.teacher_board_seq >= studentTeacherSince
  ) {
    studentTeacherSince = data.teacher_board_seq;
  }
  if (replace) {
    studentPresenceQueue().drop();
    const view = data.canvas_view || { strokes: [], texts: [], cursors: [] };
    if (typeof bindStudentCanvas.resetRun === "function") {
      bindStudentCanvas.resetRun(view);
    }
    return;
  }
  if (typeof bindStudentCanvas.applyDelta === "function") {
    bindStudentCanvas.applyDelta(data);
  }
}

function ensureStudentBoardPoll() {
  if (!boardFeature || studentBoardPoll) return;
  studentBoardPoll = createBoardDeltaPoll({
    /**
     * @returns {boolean}
     */
    isShown() {
      const pane = document.getElementById("canvas-pane");
      return pane instanceof HTMLElement && !pane.hidden;
    },
    /**
     * @returns {Promise<any>}
     */
    poll() {
      const params = new URLSearchParams();
      params.set("since", String(studentBoardSince));
      params.set("teacher_since", String(studentTeacherSince));
      return fetch(`/api/student/board/mine?${params}`, visitFetchInit()).then(async (res) => {
        const status = Number(res.status) || 0;
        let contentType = "";
        try {
          contentType = String(res.headers?.get?.("content-type") || "");
        } catch (_err) {
          contentType = "";
        }
        // A logged-out tab is sent to the login page. Stop this poll.
        const loggedOut =
          status === 302 ||
          status === 401 ||
          Boolean(res.redirected) ||
          res.type === "opaqueredirect";
        if (loggedOut && studentBoardPoll) {
          studentBoardPoll.stop();
          return { status: status || 302 };
        }
        if (status === 429 || status === 503 || status >= 500) {
          return {
            status,
            busy: true,
            retryAfterMs: retryAfterMsFromResponse(res, Date.now()),
          };
        }
        let data = null;
        try {
          data = await res.json();
        } catch (_err) {
          if (contentType.includes("text/html")) {
            if (studentBoardPoll) studentBoardPoll.stop();
            return { status };
          }
          data = null;
        }
        if (!res.ok) return { status, busy: status >= 500 };
        return { ...(data || {}), status };
      });
    },
    /**
     * @param {any} data
     */
    onDelta(data) {
      if (data && data.ended) {
        refreshStudentBoard();
        return;
      }
      if (noteBoardRun(studentBoardRun, data && data.run_key) === "changed") {
        refreshStudentBoard();
        return;
      }
      const classMode = syncClassBoard(data);
      if (classMode === "show-class" || classMode === "keep-class") {
        bindStudentCanvas.setViewOnly?.(true);
        applyStudentBoardFeedback(data);
        return;
      }
      if (classMode === "clear-class") {
        bindStudentCanvas.setViewOnly?.(false);
        refreshStudentBoard();
        return;
      }
      if (data.snapshot) {
        applyStudentBoardSnapshot(data);
        if (classMode !== "show-own") applyStudentBoardFormative(data.formative);
        applyStudentBoardFeedback(data);
        return;
      }
      const teamOps = opsAboveCursor(data.ops || data.ops_since, studentBoardSince);
      const teacherOps = opsAboveCursor(data.teacher_ops, studentTeacherSince);
      studentBoardSince = cursorAfterOps(studentBoardSince, teamOps);
      studentTeacherSince = cursorAfterOps(studentTeacherSince, teacherOps);
      if (typeof bindStudentCanvas.applyDelta === "function") {
        bindStudentCanvas.applyDelta({
          ops: teamOps,
          ops_since: teamOps,
          teacher_ops: teacherOps,
        });
      }
      if (classMode !== "show-own") applyStudentBoardFormative(data.formative);
      applyStudentBoardFeedback(data);
    },
  });
}

/**
 * Drop the MCK-174 reopen cue (first stroke, or the next Close).
 */
function clearStudentReopenCue() {
  if (!studentReopenCue) return;
  studentReopenCue = "";
  if (studentCanvas instanceof HTMLCanvasElement) clearBoardRefreshCue(studentCanvas);
}

/**
 * Read one sessionStorage value without throwing in private mode.
 * @param {string} key
 * @returns {string | null}
 */
function readSessionValue(key) {
  try {
    return window.sessionStorage.getItem(key);
  } catch (_err) {
    return null;
  }
}

/**
 * @param {string} key
 * @param {string} value
 */
function writeSessionValue(key, value) {
  try {
    window.sessionStorage.setItem(key, value);
  } catch (_err) {
    /* private mode: the cue just may not show */
  }
}

/**
 * Remove one sessionStorage value without throwing in private mode.
 * @param {string} key
 */
function removeSessionValue(key) {
  try {
    window.sessionStorage.removeItem(key);
  } catch (_err) {
    /* private mode: nothing was stored */
  }
}

/**
 * MCK-174: one calm cue line after the teacher reopens the whiteboard.
 *
 * Only a tab that saw this whiteboard before the Close gets the cue
 * (``wbseen:<item id>`` holds the reopen count it last saw). A late
 * joiner just sees the board. Fresh board also re-hydrates the board
 * now, through the same run-change path a restarted class uses, so the
 * old ink leaves without a reload.
 * @param {any} payload
 */
function paintWhiteboardReopenCue(payload) {
  const boards = (payload?.live_items || []).filter(
    (item) => publishedItemType(item) === "whiteboard"
  );
  const row =
    boards.find((item) => String(item?.status || "") === "active") || boards[0];
  if (!row) return;
  const id = Number(row.id) || 0;
  if (!id) return;
  const status = String(row.status || "");
  if (status === "closed") {
    clearStudentReopenCue();
    return;
  }
  if (status !== "active") return;
  const marker = row.reopen && typeof row.reopen === "object" ? row.reopen : null;
  const count = marker ? Number(marker.n) || 0 : 0;
  const key = `wbseen:${id}`;
  const seen = readSessionValue(key);
  if (seen === null) {
    writeSessionValue(key, String(count));
    return;
  }
  if (!marker || count <= (Number(seen) || 0)) return;
  writeSessionValue(key, String(count));
  const fresh = String(marker.start || "") === "fresh";
  studentSawFreshReopen = fresh;
  studentReopenCue = fresh ? WB_STUDENT_REOPEN_CUE.fresh : WB_STUDENT_REOPEN_CUE.last;
  if (studentCanvas instanceof HTMLCanvasElement) {
    showBoardRefreshCue(studentCanvas, studentReopenCue);
  }
  if (fresh) void refreshStudentBoard();
}

/**
 * Load this student's stored text labels on an Individual board.
 *
 * One read per page (and after a run change). Pen ink is not touched:
 * only ``text_upsert`` ops from ``solo:<id>`` are applied. A tab that
 * has no run key yet adopts the one in the reply, so its next label
 * post is not refused as stale.
 */
async function loadStudentSoloLabels() {
  if (!boardFeature || studentSoloLabelsLoaded || studentSoloLabelsLoading) return;
  const meId = Number(lastStudentPayload?.me?.id) || 0;
  if (!meId || typeof bindStudentCanvas.applyDelta !== "function") return;
  studentSoloLabelsLoading = true;
  try {
    const key = encodeURIComponent(`solo:${meId}`);
    const res = await fetch(`/api/student/board/${key}?since=0`, visitFetchInit());
    if (!res.ok) return;
    const data = await res.json();
    if (!data || data.ended) return;
    if (!studentBoardRun.key && data.run_key) noteBoardRun(studentBoardRun, data.run_key);
    else if (data.run_key && data.run_key !== studentBoardRun.key) {
      // Mid run change: the refresh path reloads labels after it re-keys.
      studentSoloLabelsLoaded = true;
      return;
    }
    const view = data.snapshot ? data.canvas_view : null;
    const ops = view
      ? (view.texts || []).map((label) => ({ ...label, type: "text_upsert" }))
      : (data.ops || []).filter((op) => op && op.type === "text_upsert");
    if (ops.length) bindStudentCanvas.applyDelta({ ops });
    studentSoloLabelsLoaded = true;
  } catch (_err) {
    /* stay quiet; the next /state tries again */
  } finally {
    studentSoloLabelsLoading = false;
  }
}

/**
 * Paint student canvas from teacher unlocks + canvas_sync view.
 *
 * ``/state`` imports ink into the canvas node bound at startup. It does
 * not rebuild or replace that node.
 * @param {any} payload
 */
function paintStudentCanvas(payload) {
  const node = document.getElementById("student-canvas");
  if (node !== studentCanvas) return;
  if (studentCelebrateOnly(payload)) {
    const pane = document.getElementById("canvas-pane");
    if (pane instanceof HTMLElement) pane.hidden = true;
    return;
  }
  const classMode = syncClassBoard(payload);
  const proj = studentProjection(payload);
  if (typeof bindStudentCanvas.setAlign === "function") {
    bindStudentCanvas.setAlign(proj.canvasAlign);
  }
  if (classMode === "show-class" || classMode === "keep-class") {
    bindStudentCanvas.setViewOnly?.(true);
    if (classMode === "show-class") kickStudentBoardDelta();
    return;
  }
  bindStudentCanvas.setViewOnly?.(false);
  if (typeof bindStudentCanvas.importRemote !== "function") return;
  const view = payload.canvas_sync || payload.canvas_view || {};
  bindStudentCanvas.importRemote(view, proj.canvasAlign === "team");
  if (proj.canvas && proj.canvasAlign === "student") void loadStudentSoloLabels();
}

/**
 * Shared Google Slide card, or null when this class has no attached deck.
 * @param {any} payload
 * @returns {any}
 */
function googleSlideCard(payload) {
  const card = payload?.google_slide;
  if (!card || card.attached !== true) return null;
  return card;
}

/**
 * Hide the full-size slide image without touching a metadata iframe deck.
 */
function clearStudentGoogleSlide() {
  const image = document.getElementById("slides-card");
  if (image instanceof HTMLImageElement) {
    image.hidden = true;
    image.removeAttribute("src");
  }
  slidesPane?.classList.remove("is-google-slide");
}

/**
 * Paint the shared slide card, or the metadata deck when no Google deck is attached.
 * @param {any} payload
 */
/**
 * Paint one shared slide card and remember its rev for the next poll.
 * @param {any} card
 */
/**
 * Show the unpublished-slide line instead of an empty white image.
 */
function showUnsharedSlidePlaceholder() {
  clearStudentGoogleSlide();
  if (slidesFrame instanceof HTMLIFrameElement) {
    slidesFrame.hidden = true;
    slidesFrame.removeAttribute("src");
  }
  if (slidesPane && !paneIsBeingGrabbed(slidesPane)) slidesPane.hidden = false;
  if (slidesEmpty) {
    slidesEmpty.textContent = SLIDES_WAITING_COPY;
    slidesEmpty.hidden = false;
  }
}

function applyStudentGoogleSlide(card) {
  if (!slidesImportFeature) return;
  if (!card || card.attached !== true) return;
  if (card.rev != null) lastSlideRev = Number(card.rev) || 0;
  const docked = dockedLiveCardKeys.has("surface:slides");
  const url = String(card.image_url || "");
  if (!url) {
    showUnsharedSlidePlaceholder();
    if (docked && slidesPane && !paneIsBeingGrabbed(slidesPane)) {
      slidesPane.hidden = true;
    }
    return;
  }
  const show = !docked;
  if (slidesPane && !paneIsBeingGrabbed(slidesPane)) slidesPane.hidden = !show;
  if (show) paintStudentSlides({ google_slide: card });
  else clearStudentGoogleSlide();
}

function paintStudentSlides(payload) {
  const card = slidesImportFeature ? googleSlideCard(payload) : null;
  const image = document.getElementById("slides-card");
  if (card && card.rev != null) lastSlideRev = Number(card.rev) || 0;
  if (card) {
    const url = String(card.image_url || "");
    if (!url) {
      showUnsharedSlidePlaceholder();
      return;
    }
    if (slidesFrame instanceof HTMLIFrameElement) {
      slidesFrame.hidden = true;
      slidesFrame.removeAttribute("src");
    }
    if (slidesEmpty) {
      slidesEmpty.textContent = SLIDES_EMPTY_COPY;
      slidesEmpty.hidden = true;
    }
    if (image instanceof HTMLImageElement && url) {
      if (image.getAttribute("src") !== url) image.src = url;
      image.alt = `Slide ${Number(card.page_number) || 1}`;
      image.hidden = false;
      slidesPane?.classList.add("is-google-slide");
    } else {
      clearStudentGoogleSlide();
    }
    return;
  }
  clearStudentGoogleSlide();
  const published = activePublishedItem(payload, "slides");
  const deckRef = String(
    published?.content?.deck_ref || payload?.live_metadata?.slides?.deck_ref || ""
  ).trim();
  const safe = /^https?:\/\//i.test(deckRef);
  if (slidesEmpty) {
    slidesEmpty.textContent = SLIDES_EMPTY_COPY;
    slidesEmpty.hidden = safe;
  }
  if (!(slidesFrame instanceof HTMLIFrameElement)) return;
  if (!safe) {
    slidesFrame.hidden = true;
    slidesFrame.removeAttribute("src");
    return;
  }
  if (slidesFrame.src !== deckRef) slidesFrame.src = deckRef;
  slidesFrame.hidden = false;
}

/**
 * True while a pane is pinned to a held pointer.
 * @param {HTMLElement | null} pane
 * @returns {boolean}
 */
function paneIsBeingGrabbed(pane) {
  return pane instanceof HTMLElement && activePaneDrags.has(pane);
}

/**
 * Remember where a card lived before it was lifted onto the workspace.
 * @param {HTMLElement} pane
 */
function rememberPaneHome(pane) {
  if (paneHomes.has(pane)) return;
  paneHomes.set(pane, { parent: pane.parentElement, next: pane.nextSibling });
}

/**
 * Put a Reset pane back in the question stack (or wherever it started).
 * @param {HTMLElement} pane
 */
function restorePaneHome(pane) {
  const home = paneHomes.get(pane);
  paneHomes.delete(pane);
  if (!home?.parent || home.parent === pane.parentElement) return;
  if (home.next && home.next.parentNode === home.parent) {
    home.parent.insertBefore(pane, home.next);
  } else {
    home.parent.appendChild(pane);
  }
}

/**
 * Clamp a floated box so it stays inside the student workspace.
 * @param {DOMRect} hostRect
 * @param {number} left
 * @param {number} top
 * @param {number} width
 * @param {number} height
 * @returns {{left: number, top: number}}
 */
function clampPaneToHost(hostRect, left, top, width, height) {
  const maxLeft = Math.max(0, hostRect.width - Math.min(width, hostRect.width));
  const maxTop = Math.max(0, hostRect.height - Math.min(height, hostRect.height));
  return {
    left: Math.max(0, Math.min(maxLeft, left)),
    top: Math.max(0, Math.min(maxTop, top)),
  };
}

/**
 * Float a projected pane at its current position inside the student workspace.
 *
 * Question cards live in a narrow absolute stack. Reparent onto `#live-response`
 * so left/top match the host and the card cannot jump off-workspace.
 *
 * @param {HTMLElement} pane
 * @param {HTMLElement} host
 * @returns {{hostRect: DOMRect, paneRect: DOMRect}}
 */
function floatPaneAtCurrentPosition(pane, host) {
  const hostRect = host.getBoundingClientRect();
  const paneRect = pane.getBoundingClientRect();
  const width = Math.max(1, paneRect.width);
  const height = Math.max(1, paneRect.height);
  if (pane.parentElement !== host) {
    rememberPaneHome(pane);
    host.appendChild(pane);
  }
  pane.hidden = false;
  pane.classList.add("is-floating");
  const placed = clampPaneToHost(
    hostRect,
    paneRect.left - hostRect.left,
    paneRect.top - hostRect.top,
    width,
    height
  );
  pane.style.left = `${placed.left}px`;
  pane.style.top = `${placed.top}px`;
  pane.style.width = `${width}px`;
  pane.style.height = `${height}px`;
  return { hostRect, paneRect };
}

/** @type {WeakMap<HTMLElement, () => void>} Dock-back for each bound pane. */
const paneResets = new WeakMap();
let paneResizeBound = false;

/**
 * Make one projected pane draggable and visibly resizable inside the workspace.
 * @param {HTMLElement | null} pane
 */
function bindFloatingPane(pane) {
  if (!(pane instanceof HTMLElement)) return;
  if (pane.dataset.paneBound === "1") return;
  const host = document.getElementById("live-response");
  const handle = pane.querySelector("[data-pane-drag]");
  const resizeHandle = pane.querySelector("[data-pane-resize]");
  const reset = pane.querySelector("[data-pane-reset]");
  if (!(host instanceof HTMLElement) || !(handle instanceof HTMLElement)) return;
  pane.dataset.paneBound = "1";
  let drag = null;
  let resizeDrag = null;
  const resetPane = () => {
    activePaneDrags.delete(pane);
    pane.classList.remove("is-floating", "is-pane-dragging");
    for (const prop of ["left", "top", "width", "height"]) {
      pane.style.removeProperty(prop);
    }
    restorePaneHome(pane);
  };
  reset?.addEventListener("click", (event) => {
    event.stopPropagation();
    resetPane();
  });
  handle.addEventListener("pointerdown", (event) => {
    if (window.innerWidth < 720 || event.target.closest("button")) return;
    event.preventDefault();
    event.stopPropagation();
    const paneRect = pane.getBoundingClientRect();
    drag = {
      pointerId: event.pointerId,
      x: event.clientX,
      y: event.clientY,
      grabX: event.clientX - paneRect.left,
      grabY: event.clientY - paneRect.top,
      pending: true,
    };
    handle.setPointerCapture(event.pointerId);
  });
  /**
   * Follow the pointer once the grab clears the ~4px click threshold.
   * @param {PointerEvent} event
   */
  const onPanePointerMove = (event) => {
    if (!drag || event.pointerId !== drag.pointerId) return;
    if (drag.pending) {
      if (Math.hypot(event.clientX - drag.x, event.clientY - drag.y) < 4) return;
      floatPaneAtCurrentPosition(pane, host);
      drag.pending = false;
      pane.classList.add("is-pane-dragging");
      activePaneDrags.add(pane);
    }
    const hostRect = host.getBoundingClientRect();
    const width = Math.max(1, pane.offsetWidth || pane.getBoundingClientRect().width);
    const height = Math.max(1, pane.offsetHeight || pane.getBoundingClientRect().height);
    const placed = clampPaneToHost(
      hostRect,
      event.clientX - hostRect.left - drag.grabX,
      event.clientY - hostRect.top - drag.grabY,
      width,
      height
    );
    pane.hidden = false;
    pane.style.left = `${placed.left}px`;
    pane.style.top = `${placed.top}px`;
  };
  handle.addEventListener("pointermove", onPanePointerMove);
  /**
   * Drop the grab. A click (still pending) must not undock, hide, or float.
   * pointercancel also keeps the pane visible.
   * @param {PointerEvent} event
   */
  const endDrag = (event) => {
    if (!drag || event.pointerId !== drag.pointerId) return;
    const wasPending = drag.pending;
    drag = null;
    pane.classList.remove("is-pane-dragging");
    activePaneDrags.delete(pane);
    if (handle.hasPointerCapture(event.pointerId)) {
      handle.releasePointerCapture(event.pointerId);
    }
    if (wasPending) return;
    pane.hidden = false;
  };
  handle.addEventListener("pointerup", endDrag);
  handle.addEventListener("pointercancel", endDrag);
  resizeHandle?.addEventListener("pointerdown", (event) => {
    // MCK-184: never on a phone (the pill is hidden there too). One touch
    // used to lift a question card, and a lifted card stopped repainting.
    if (window.innerWidth < 720) return;
    event.preventDefault();
    event.stopPropagation();
    resizeDrag = { pointerId: event.pointerId, x: event.clientX, y: event.clientY, pending: true };
    resizeHandle.setPointerCapture(event.pointerId);
  });
  resizeHandle?.addEventListener("pointermove", (event) => {
    if (!resizeDrag || event.pointerId !== resizeDrag.pointerId) return;
    if (resizeDrag.pending) {
      // MCK-184: lift only once the pointer really moves (~4px), like the
      // title-bar drag; a tap or a resting thumb leaves the card docked.
      if (Math.hypot(event.clientX - resizeDrag.x, event.clientY - resizeDrag.y) < 4) return;
      const { hostRect, paneRect } = floatPaneAtCurrentPosition(pane, host);
      resizeDrag = {
        ...resizeDrag,
        pending: false,
        width: paneRect.width,
        height: paneRect.height,
        left: paneRect.left - hostRect.left,
        top: paneRect.top - hostRect.top,
      };
      // Paint skips rebuilding this card mid-resize only.
      pane.classList.add("is-pane-resizing");
    }
    const hostRect = host.getBoundingClientRect();
    const maxWidth = Math.max(1, hostRect.width - resizeDrag.left);
    const maxHeight = Math.max(1, hostRect.height - resizeDrag.top);
    const minWidth = Math.min(288, maxWidth);
    const minHeight = Math.min(192, maxHeight);
    const width = Math.max(
      minWidth,
      Math.min(maxWidth, resizeDrag.width + event.clientX - resizeDrag.x)
    );
    const height = Math.max(
      minHeight,
      Math.min(maxHeight, resizeDrag.height + event.clientY - resizeDrag.y)
    );
    pane.style.width = `${width}px`;
    pane.style.height = `${height}px`;
  });
  /** End a pointer resize and release its capture. */
  const endResize = (event) => {
    if (!resizeDrag) return;
    resizeDrag = null;
    pane.classList.remove("is-pane-resizing");
    if (resizeHandle?.hasPointerCapture(event.pointerId)) {
      resizeHandle.releasePointerCapture(event.pointerId);
    }
  };
  resizeHandle?.addEventListener("pointerup", endResize);
  resizeHandle?.addEventListener("pointercancel", endResize);
  resizeHandle?.addEventListener("lostpointercapture", endResize);
  paneResets.set(pane, resetPane);
  bindPaneResizeOnce();
}

/**
 * MCK-186: one window ``resize`` listener for every bound pane. Each
 * rebuilt question card used to add its own, so listeners piled up over a
 * long class. Panes are looked up in the document on each resize, so a
 * card that was rebuilt away is simply gone (the WeakMap lets it go).
 */
function bindPaneResizeOnce() {
  if (paneResizeBound) return;
  paneResizeBound = true;
  window.addEventListener("resize", () => {
    if (window.innerWidth >= 720) return;
    for (const pane of document.querySelectorAll('[data-pane-bound="1"]')) {
      paneResets.get(pane)?.();
    }
  });
}

/**
 * True when the jigsawable state machine is peeled and students should
 * see ArtifactViewer. Round 1 keeps the generic media checkbox off; this
 * fill still syncs from active media.
 * @param {any} payload
 * @returns {boolean}
 */
function stateMachineMediaLive(payload) {
  const media = payload?.active_media;
  if (!media || media.artifact_kind !== "state_machine") return false;
  if (media.fill_id !== "jigsawable-class-size") return false;
  return Boolean(String(media.state_event || "").trim());
}

function applyTeacherProjection(payload) {
  const proj = studentProjection(payload);
  const artifactLive = stateMachineMediaLive(payload);
  const welcomeOn = hasGameShowWelcome(payload);
  if (proj.seq !== lastStateSeq) {
    lastStateSeq = proj.seq;
  }
  if (questionFrame) {
    const promptId = Number(payload?.prompt?.id) || 0;
    const dismissed =
      Boolean(payload?.my_response) && dismissedPromptIds.has(promptId);
    questionFrame.hidden = !proj.questions || dismissed;
  }
  if (canvasPane) {
    const docked = dockedLiveCardKeys.has("surface:canvas");
    if (!paneIsBeingGrabbed(canvasPane)) {
      canvasPane.hidden = !proj.canvas || docked;
    }
    canvasPane.classList.toggle("is-readonly", proj.canvas && proj.canvasAlign === "teacher");
    canvasPane.classList.toggle(
      "is-group-whiteboard",
      Boolean(proj.canvas && proj.canvasAlign === "team")
    );
    if (canvasLock) canvasLock.hidden = true;
  }
  if (mediaPane) {
    mediaPane.classList.remove("is-locked");
    if (mediaLock) mediaLock.hidden = true;
    if (
      !paneIsBeingGrabbed(mediaPane) &&
      (!proj.media || dockedLiveCardKeys.has("surface:media")) &&
      !artifactLive
    ) {
      // Hide the pane. Leave the iframe mounted until the ref changes.
      mediaPane.hidden = true;
    } else if (artifactLive && !paneIsBeingGrabbed(mediaPane) && !dockedLiveCardKeys.has("surface:media")) {
      mediaPane.hidden = false;
    }
  }
  if (slidesPane) {
    const card = googleSlideCard(payload);
    if (card) {
      const docked = dockedLiveCardKeys.has("surface:slides");
      const url = String(card.image_url || "");
      if (!url) {
        // Unpublished current slide: waiting line, not a blank iframe.
        showUnsharedSlidePlaceholder();
        if (docked && !paneIsBeingGrabbed(slidesPane)) slidesPane.hidden = true;
      } else {
        const show = !docked;
        if (!paneIsBeingGrabbed(slidesPane)) slidesPane.hidden = !show;
        if (show) paintStudentSlides(payload);
        else clearStudentGoogleSlide();
      }
    } else {
      slidesPane.classList.remove("is-google-slide");
      if (!paneIsBeingGrabbed(slidesPane)) {
        slidesPane.hidden = !proj.slides || dockedLiveCardKeys.has("surface:slides");
      }
      if (proj.slides && !dockedLiveCardKeys.has("surface:slides")) paintStudentSlides(payload);
    }
  }
  syncTeamDrawChrome(payload, proj);
  return proj;
}

/**
 * Mystery-rule turn chrome, and Submit on a team or individual draw question.
 *
 * A plain whiteboard stays the board. Draw questions show Submit and never
 * a title box. Submit sends the drawing.
 * @param {any} payload
 * @param {ReturnType<typeof studentProjection>} proj
 */
function syncTeamDrawChrome(payload, proj) {
  if (!drawFeature) return;
  const item = findActiveDrawItem(payload);
  const state = item?.group_submit || null;
  const on = Boolean(item && proj.canvas && proj.canvasAlign === "team");
  const mystery =
    Boolean(state?.mystery_rule) ||
    String(state?.team_draw_prompt_id || "") === "mystery_rule";
  const steps = Array.isArray(state?.mystery_steps) ? state.mystery_steps : [];
  const showMystery = on && mystery && steps.length === 3;
  const turn = state?.pass_turn;
  const showTurn =
    showMystery &&
    !state?.submitted &&
    turn &&
    typeof turn === "object" &&
    Number(turn.turn_total) >= 2 &&
    String(turn.holder_name || "").trim();
  const canvasVisible = Boolean(
    proj.canvas && canvasPane instanceof HTMLElement && !canvasPane.hidden
  );
  const showSubmit = drawSubmitVisible(item, canvasVisible);
  if (teamDrawSubmit instanceof HTMLButtonElement) {
    teamDrawSubmit.hidden = !showSubmit;
    teamDrawSubmit.disabled = !showSubmit;
  }
  if (teamDrawPhone instanceof HTMLElement) {
    teamDrawPhone.hidden = !showTurn && !showSubmit;
    teamDrawPhone.classList.toggle("is-mystery-rule", showMystery);
  }
  if (teamDrawTurnPill instanceof HTMLElement) {
    teamDrawTurnPill.hidden = !showTurn;
    if (showTurn) {
      const name = String(turn.holder_name || "").trim();
      const index = Number(turn.turn_index) || 1;
      const total = Number(turn.turn_total) || 1;
      teamDrawTurnPill.textContent = `${name}'s turn (${index} of ${total})`;
    }
  }
  if (teamDrawMystery instanceof HTMLElement) {
    teamDrawMystery.hidden = !showMystery;
    if (showMystery) {
      teamDrawMystery.innerHTML = `<div class="team-draw-mystery-strip" role="list" aria-label="Locked steps">
        ${steps
          .map(
            (step, index) =>
              `<div class="team-draw-mystery-chip is-locked" role="listitem">
                <span class="team-draw-mystery-chip-num">${index + 1}</span>
                <span class="team-draw-mystery-chip-text">${escapeText(String(step || ""))}</span>
              </div>`
          )
          .join("")}
      </div>`;
    } else {
      teamDrawMystery.innerHTML = "";
    }
  }
  if (teamDrawStep4Banner instanceof HTMLElement) {
    teamDrawStep4Banner.hidden = !showMystery;
  }
  if (canvasPane instanceof HTMLElement) {
    canvasPane.classList.toggle("is-mystery-rule", showMystery);
    if (on && !canvasPane.hidden) {
      canvasPane.classList.add("is-team-draw");
    } else {
      canvasPane.classList.remove("is-team-draw");
    }
  }
  const mysteryFocus = showMystery && on && canvasPane instanceof HTMLElement && !canvasPane.hidden;
  document.body.classList.toggle("is-team-draw-mystery-focus", mysteryFocus);
  if (liveQuestionStackBody instanceof HTMLElement) {
    liveQuestionStackBody.querySelectorAll(".student-live-card").forEach((card) => {
      if (card instanceof HTMLElement) {
        card.classList.toggle("is-mystery-collapsed", mysteryFocus);
      }
    });
  }
}

/**
 * @param {any} payload
 * @returns {any|null}
 */
function findActiveDrawItem(payload) {
  const pool = [
    ...(Array.isArray(payload?.active_questions) ? payload.active_questions : []),
    ...(Array.isArray(payload?.live_items) ? payload.live_items : []),
  ];
  return (
    pool.find((row) => String(row?.status || "") === "active" && isDrawQuestion(row)) ||
    null
  );
}

if (drawFeature && teamDrawSubmit instanceof HTMLButtonElement) {
  teamDrawSubmit.addEventListener("click", async () => {
    const payload = lastStudentPayload;
    const item = payload ? findActiveDrawItem(payload) : null;
    const liveItemId = Number(item?.id) || 0;
    const image = canvasToPngDataUrl(
      studentCanvas instanceof HTMLCanvasElement ? studentCanvas : null
    );
    if (!liveItemId || !image) return;
    teamDrawSubmit.disabled = true;
    try {
      const res = await fetch(`/api/student/live-items/${liveItemId}/team-draw`, {
        ...visitFetchInit(),
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ image }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data?.error || "Submit failed");
      if (payload && data?.team_draw && item) {
        if (String(item.response_mode || "") === "team_draw") {
          item.group_submit = { ...(item.group_submit || {}), ...data.team_draw };
        } else {
          item.my_response = { response: { kind: "team_draw" } };
          item.can_submit = false;
        }
        syncTeamDrawChrome(payload, studentProjection(payload));
      }
      if (typeof bindStudentCanvas?.resetRun === "function") {
        bindStudentCanvas.resetRun({ strokes: [], texts: [] });
      }
    } catch (_err) {
      teamDrawSubmit.disabled = false;
    }
  });
}

function isWaitingRoom(payload) {
  if (typeof payload.waiting_room === "boolean") {
    return payload.waiting_room;
  }
  const proj = studentProjection(payload);
  const publishedMedia = activePublishedItem(payload, "media");
  const hasMedia =
    stateMachineMediaLive(payload) ||
    (proj.media &&
    Boolean(
      payload.active_media?.url ||
      publishedMedia?.content?.file ||
      publishedMedia?.content?.url
    ));
  return !payload.scoring && !hasMedia;
}

/**
 * Waiting / guidance copy for the live response shell.
 * @param {any} payload
 * @returns {{html?: string, text?: string}}
 */
function waitCopyFor(payload) {
  if (isWaitingRoom(payload)) {
    return { text: WAITING_ROOM_WAIT_LINE };
  }
  const kind = String(payload.round_kind || "").toLowerCase();
  if (kind === "break") {
    return { text: "Scoring paused" };
  }
  if (kind === "open") {
    return { html: OPEN_QUESTION_WAIT_HTML };
  }
  return { text: "Waiting for the next question…" };
}

/**
 * Apply live vs waiting layout for the response shell chrome.
 * @param {any} payload
 */
function applyLayout(payload) {
  const live = Boolean(payload.scoring) && !payload.celebrate;
  const proj = studentProjection(payload);
  const publishedMedia = activePublishedItem(payload, "media");
  const hasMedia =
    stateMachineMediaLive(payload) ||
    (proj.media &&
    Boolean(
      payload.active_media?.url ||
      publishedMedia?.content?.file ||
      publishedMedia?.content?.url
    ));
  const waitingRoom = isWaitingRoom(payload);
  const welcomeOn = Boolean(payload.game_show_welcome);
  const celebrating = Boolean(payload.celebrate);
  const ts = (payload && payload.teacher_state) || {};
  const meetOn = proj.stage === "meet" && Boolean(ts.meet_chain);
  body.classList.toggle("is-live", live);
  body.classList.toggle("has-media", hasMedia);
  body.classList.toggle("is-waiting-room", waitingRoom && !welcomeOn);
  body.classList.toggle("is-game-show-welcome", welcomeOn);
  // MCK-116 MED-1: a pushed question or TEAMS shuts the avatar reward pop-up.
  if (typeof payload.reward_window === "boolean") {
    body.classList.toggle("is-reward-shut", !payload.reward_window);
  }
  const hasPrompt = Boolean(payload.prompt && payload.prompt.kind && payload.prompt.kind !== "idle");
  const hasLifecycleQuestion =
    Array.isArray(payload.active_questions) && payload.active_questions.length > 0;
  if (waitEl) {
    // Hide the waiting-room line whenever a question card is on screen (Minds-On
    // included). Keep it for idle pre-class when no question is showing.
    // MEET hides leftover scoring-wait chrome — the Question frame holds the chain.
    // TEAMS swaps the whole live-response face for the VLC welcome card.
    if (
      shouldHideStudentWaitLine({
        celebrating,
        welcomeOn,
        hasPrompt,
        hasLifecycleQuestion,
        waitingRoom,
        hasMedia,
        meetOn,
      })
    ) {
      waitEl.hidden = true;
      waitEl.textContent = "";
      waitEl.innerHTML = "";
    } else {
      waitEl.hidden = false;
      const copy = waitCopyFor(payload);
      waitEl.classList.remove("is-paused", "is-plain");
      if (copy.html) {
        waitEl.innerHTML = copy.html;
      } else {
        waitEl.textContent = copy.text || "";
        const kind = String(payload.round_kind || "").toLowerCase();
        if (kind === "break") waitEl.classList.add("is-paused");
        else if (payload.scoring) waitEl.classList.add("is-plain");
      }
    }
  }
}

/**
 * Same-origin /static/ path the iframe is allowed to load.
 * @param {unknown} raw
 * @returns {string}
 */
function safeMediaUrl(raw) {
  const text = String(raw || "").trim();
  if (!text.startsWith("/static/")) return "";
  if (text.includes("..")) return "";
  return text;
}

/**
 * Push teacher control-state into the Real-slice iframe without a reload.
 * @param {any} media
 */
function postMediaState(media) {
  if (!mediaFrame || !mediaFrame.contentWindow || !media) return;
  try {
    mediaFrame.contentWindow.postMessage(
      {
        source: "lloves-student-home",
        type: "live-media-state",
        student_controls_unlocked: Boolean(media.student_controls_unlocked),
        param_push: media.param_push || { a: false, b: false, c: false },
        param_frozen: media.param_frozen || { a: true, b: true, c: true },
        reveal_axes: Boolean(media.reveal_axes),
        reveal_lateral: Boolean(media.reveal_lateral),
        allow_3d_limited: Boolean(media.allow_3d_limited),
        show_z_axis: Boolean(media.show_z_axis),
        student_zoom: Number(media.student_zoom ?? 0),
        freeze_zoom: Boolean(media.freeze_zoom),
        surface_transparency: Number(media.surface_transparency ?? 0.75),
        freeze_surface: Boolean(media.freeze_surface),
        student_yaw_range: Number(media.student_yaw_range ?? 0),
        freeze_yaw: Boolean(media.freeze_yaw),
        frozen: Boolean(media.frozen),
        unlock_flags: media.unlock_flags || {},
        params: media.params || { a: 1, b: 0, c: 0 },
        artifact: media.artifact || null,
        student_play: Boolean(media.artifact),
        artifact_kind: media.artifact_kind || "",
        fill_id: media.fill_id || "",
        state_event: media.state_event || "",
        class_size: media.class_size ?? null,
        g: media.g ?? null,
        n: media.n ?? null,
        centre: media.centre ?? null,
        reveal_armed: Boolean(media.reveal_armed),
        prediction_hold: Boolean(media.prediction_hold),
        wonder_cue: media.wonder_cue || "",
        layout: media.layout || "",
        stem: media.stem || "",
        caption: media.caption || "",
        entry_chip: media.chip || media.entry_chip || "",
        answers: media.answers || [],
      },
      window.location.origin
    );
  } catch (_err) {
    /* keep last frame */
  }
}

if (mediaFeature) window.addEventListener("message", (event) => {
  if (event.origin !== window.location.origin) return;
  const data = event.data;
  if (!data || data.type !== "artifact-ready" || data.source !== "lloves-jigsawable") return;
  if (!mediaFrame || !lastStudentMedia) return;
  postMediaState(lastStudentMedia);
});

/** @type {any} */
let lastStudentMedia = null;

/**
 * Show or hide the student iframe pane from /api/student/state.
 * @param {any} payload
 */
function paintMedia(payload) {
  if (studentCelebrateOnly(payload)) {
    if (mediaPane instanceof HTMLElement) mediaPane.hidden = true;
    if (mediaChip) mediaChip.hidden = true;
    return;
  }
  if (!mediaFeature) return;
  const proj = applyTeacherProjection(payload);
  const artifactLive = stateMachineMediaLive(payload);
  if (payload.game_show_welcome) {
    if (mediaChip) mediaChip.hidden = true;
    if (mediaStem) mediaStem.hidden = true;
    if (mediaCaption) mediaCaption.hidden = true;
    if (mediaAnswers) mediaAnswers.hidden = true;
    if (mediaEncore) mediaEncore.hidden = true;
    if (!proj.media) return;
  }
  if (!proj.media && !artifactLive) {
    if (mediaChip) mediaChip.hidden = true;
    if (mediaStem) mediaStem.hidden = true;
    if (mediaCaption) mediaCaption.hidden = true;
    if (mediaAnswers) mediaAnswers.hidden = true;
    if (mediaEncore) mediaEncore.hidden = true;
    return;
  }
  const published = activePublishedItem(payload, "media");
  const media =
    payload.active_media ||
    (published
      ? {
          ...published.content,
          url: published.content?.file || published.content?.url || "",
        }
      : null);
  lastStudentMedia = media;
  const url = media ? safeMediaUrl(media.url) : "";
  if (mediaChip) {
    const chip = String(
      (media && (media.chip || media.entry_chip)) || ""
    ).trim();
    mediaChip.textContent = chip;
    mediaChip.hidden = !chip;
  }
  if (mediaStem) {
    const stem = String((media && media.stem) || "").trim();
    mediaStem.textContent = stem;
    mediaStem.hidden = !stem;
  }
  if (mediaCaption) {
    const caption = String((media && media.caption) || "").trim();
    mediaCaption.textContent = caption;
    mediaCaption.hidden = !caption;
  }
  paintMediaToast(media);
  if (mediaAnswers) {
    const answers = Array.isArray(media && media.answers) ? media.answers : [];
    mediaAnswers.innerHTML = "";
    if (!answers.length) {
      mediaAnswers.hidden = true;
    } else {
      mediaAnswers.hidden = false;
      answers.forEach((item) => {
        const li = document.createElement("li");
        li.textContent = String(item);
        mediaAnswers.appendChild(li);
      });
    }
  }
  if (mediaEncore && mediaEncoreLink) {
    const frozen = Boolean(media && media.frozen);
    const encoreUrl = String((media && media.encore_url) || "").trim();
    const encoreLabel = String((media && media.encore_label) || "").trim();
    const youtubeOk =
      encoreUrl.startsWith("https://www.youtube.com/watch?") ||
      encoreUrl.startsWith("https://youtu.be/");
    if (frozen && youtubeOk && encoreLabel) {
      mediaEncoreLink.href = encoreUrl;
      mediaEncoreLink.textContent = encoreLabel;
      mediaEncore.hidden = false;
    } else {
      mediaEncore.hidden = true;
      mediaEncoreLink.removeAttribute("href");
      mediaEncoreLink.textContent = "";
    }
  }
  if (!mediaPane || !mediaFrame) return;
  if (dockedLiveCardKeys.has("surface:media") && !paneIsBeingGrabbed(mediaPane)) {
    mediaPane.hidden = true;
    return;
  }
  const mountKey = url ? mediaMountKey({ ...media, url }, "student") : "";
  const action = artifactMountAction(lastMediaMountKey, mountKey, !mountKey);
  if (action === "clear") {
    unmountStudentMedia();
    lastToastKey = "";
    if (mediaToast) {
      mediaToast.hidden = true;
      mediaToast.textContent = "";
    }
    mediaPane.hidden = false;
    mediaPane.classList.add("is-empty");
    return;
  }
  if (!url) return;
  mediaPane.classList.remove("is-empty");
  mediaPane.hidden = false;
  const sig = JSON.stringify({
    url,
    param_push: media.param_push || { a: false, b: false, c: false },
    param_frozen: media.param_frozen || { a: true, b: true, c: true },
    unlocked: Boolean(media.student_controls_unlocked),
    reveal_axes: Boolean(media.reveal_axes),
    reveal_lateral: Boolean(media.reveal_lateral),
    allow_3d_limited: Boolean(media.allow_3d_limited),
    show_z_axis: Boolean(media.show_z_axis),
    student_zoom: Number(media.student_zoom ?? 0),
    freeze_zoom: Boolean(media.freeze_zoom),
    surface_transparency: Number(media.surface_transparency ?? 0.75),
    freeze_surface: Boolean(media.freeze_surface),
    student_yaw_range: Number(media.student_yaw_range ?? 0),
    freeze_yaw: Boolean(media.freeze_yaw),
    frozen: Boolean(media.frozen),
    unlock_flags: media.unlock_flags || {},
    answers: media.answers || [],
    params: media.params || {},
    artifact: media.artifact || null,
    entry_chip: media.entry_chip || "",
    chip: media.chip || "",
    caption: media.caption || "",
    toast_key: media.toast_key || "",
    cons_item: media.cons_item || "",
    state_event: media.state_event || "",
    layout: media.layout || "",
    g: media.g ?? null,
    n: media.n ?? null,
    centre: media.centre ?? null,
    reveal_armed: Boolean(media.reveal_armed),
    wonder_cue: media.wonder_cue || "",
  });
  if (action === "mount") {
    lastMediaMountKey = mountKey;
    lastMediaUrl = url;
    lastMediaSig = sig;
    mediaFrame.onload = () => postMediaState(media);
    mediaFrame.src = url;
    return;
  }
  if (sig !== lastMediaSig) {
    lastMediaSig = sig;
    postMediaState(media);
  }
}

/**
 * Show an ephemeral Wonder toast when peel identity changes.
 * @param {any} media
 */
function paintMediaToast(media) {
  if (!mediaToast) return;
  const key = String((media && media.toast_key) || "");
  const line = String((media && media.toast) || "").trim();
  if (!key || key === lastToastKey) {
    return;
  }
  lastToastKey = key;
  window.clearTimeout(toastHideTimer);
  if (!line) {
    mediaToast.hidden = true;
    mediaToast.textContent = "";
    return;
  }
  mediaToast.textContent = line;
  mediaToast.hidden = false;
  toastHideTimer = window.setTimeout(() => {
    mediaToast.hidden = true;
  }, 4200);
}

/**
 * One-beat Wonder cue on MEET enter/exit only. No meet_a / meet_c / meet_b.
 * @param {any} payload
 */
function paintMeetCue(payload) {
  if (!mediaToast) return;
  const ts = (payload && payload.teacher_state) || {};
  const ride = ts.text_ride || {};
  const rideKey = String(ride.toast_key || "").trim();
  const rideLine = String(ride.toast || "").trim();
  if (rideKey && rideKey !== lastToastKey && rideLine) {
    lastToastKey = rideKey;
    window.clearTimeout(toastHideTimer);
    mediaToast.textContent = rideLine;
    mediaToast.hidden = false;
    toastHideTimer = window.setTimeout(() => {
      mediaToast.hidden = true;
    }, 4200);
  }
  const cue = String(ts.cue_id || "").trim();
  if (!cue || cue === lastCueId) return;
  lastCueId = cue;
  const line = MEET_CUE_COPY[cue] || TEXT_RIDE_CUE_COPY[cue] || TEAMS_SPARK_CUE_COPY[cue] || rideLine;
  if (!MEET_CUES.has(cue) && !TEXT_RIDE_CUES.has(cue)) return;
  window.clearTimeout(toastHideTimer);
  if (!line) {
    mediaToast.hidden = true;
    mediaToast.textContent = "";
    return;
  }
  mediaToast.textContent = line;
  mediaToast.hidden = false;
  toastHideTimer = window.setTimeout(() => {
    mediaToast.hidden = true;
  }, MEET_CUES.has(cue) ? 2200 : 4200);
}

/**
 * Shared class MC tally when the teacher has Revealed to students.
 * @param {any} payload
 * @returns {any | null}
 */
function studentMcSummary(payload) {
  const tally = payload && payload.mc_tally;
  const ui = ((payload && payload.teacher_state) || {}).mc_ui || {};
  if (!tally || !Array.isArray(tally.choices) || !tally.choices.length) return null;
  if (payload.my_response) return tally;
  if (!ui.reveal || !ui.reveal_to_students) return null;
  return tally;
}

/**
 * True when JOIN Reveal (or an explicit flag) has closed the poll.
 * @param {any} payload
 * @returns {boolean}
 */
function studentPollClosed(payload) {
  return Boolean(payload && payload.poll_closed);
}

/**
 * Bind key so JOIN Reveal re-paints bars without remounting chrome.
 * @param {any} payload
 * @returns {string}
 */
function studentSummarySig(payload) {
  const tally = studentMcSummary(payload);
  if (!tally) return studentPollClosed(payload) ? "closed" : "";
  return [
    tally.prompt_ref || "",
    tally.response_seq ?? "",
    tally.response_count ?? "",
    "reveal",
  ].join("|");
}

/**
 * Bars / % / labels — same optimal MC distribution as the teacher Reveal slot.
 * @param {any} tally
 * @returns {string}
 */
function mcRevealBarsHtml(tally) {
  const rows = (tally && tally.choices) || [];
  return `<div class="mc-reveal-bars" id="student-mc-reveal-bars">${rows
    .map((row) => {
      const pct = Math.max(0, Math.min(100, Number(row.pct) || 0));
      const label = escapeText(row.label || "");
      const id = escapeText(row.id || "");
      const correct = row.correct ? " is-correct" : "";
      const mark = row.correct ? '<span class="mc-reveal-correct">Correct</span>' : "";
      return `<div class="mc-reveal-row${correct}"><span class="mc-reveal-letter">${id}</span><p class="mc-reveal-label">${label}</p><span class="mc-reveal-meta">${escapeText(
        String(row.count ?? 0)
      )} · ${pct}%${mark}</span><span class="mc-reveal-track"><span class="mc-reveal-fill" style="width:${pct}%"></span></span></div>`;
    })
    .join("")}</div>`;
}

/**
 * True when the student Question face is still the JOIN Minds-On MC.
 * @param {any} payload
 * @returns {boolean}
 */
function isJoinMindsOnPrompt(payload) {
  const data = (payload && payload.prompt && payload.prompt.payload) || {};
  return String(data.ride || "") === "minds_on" || String(data.item_id || "") === "minds_on";
}

/**
 * True when the student Question face is the TEAMS shared spark.
 * @param {any} payload
 * @returns {boolean}
 */
function isTeamsSparkPrompt(payload) {
  const data =
    (payload && payload.prompt && payload.prompt.payload) ||
    (payload && payload.payload) ||
    {};
  return (
    String(data.source || "") === "teams_spark" ||
    String(data.item_id || "") === "teams-spark" ||
    String(data.pack || "") === "teams-spark"
  );
}

/**
 * True when the teams spark prompt is not an active published question.
 * Welcome used to paint "Type the integer…" from payload.prompt alone
 * after the teacher closed it or left that page.
 * @param {any} payload
 * @returns {boolean}
 */
function unpublishedTeamsSparkPrompt(payload) {
  if (!isTeamsSparkPrompt(payload)) return false;
  const promptId = Number(payload?.prompt?.id) || 0;
  return !(payload?.active_questions || []).some(
    (item) =>
      Number(item?.prompt?.id) === promptId &&
      String(item?.status || "active").toLowerCase() === "active"
  );
}

/**
 * Render placeholder widgets for mc / numeric / share prompts.
 * Waiting-room Minds-On paints the single MC on payload.prompt / choices.
 * JOIN→TEAMS unbinds Minds-On and binds the shared spark instead.
 * @param {any} payload
 */
/**
 * Hide the submitted question stem and controls.
 */
function hideQuestionBody() {
  if (!promptShell) return;
  promptShell.hidden = true;
  promptShell.innerHTML = "";
}

/**
 * Show class poll totals immediately after a student submits.
 * @param {any} payload
 */
function paintPollIfQuestionsVisible(payload) {
  const item =
    (payload?.active_questions || []).find(
      (row) => Number(row?.prompt?.id) === Number(payload?.prompt?.id)
    ) || null;
  if (item && item.show_live_results === false) {
    hidePollTotals();
    return;
  }
  paintPollTotalsBelowFeedback(payload);
}

/**
 * Hide class totals for keyed MC feedback.
 */
function hidePollTotals() {
  if (!promptPollTotals) return;
  promptPollTotals.hidden = true;
  promptPollTotals.innerHTML = "";
}

/**
 * Local dismissal key for one lifecycle card phase.
 * @param {any} item
 * @returns {string}
 */
function liveCardKey(item) {
  return `${Number(item?.id) || 0}:${String(item?.status || "active")}`;
}

/**
 * Stable per-question dock key so two cards never share one chip.
 * @param {any} item
 * @returns {string}
 */
function liveCardDockKey(item) {
  const liveId = Number(item?.id) || 0;
  const promptId = Number(item?.prompt?.id) || 0;
  const itemId = String(item?.item_id || item?.placement_key || item?.content?.item_id || "");
  return `card:${liveId}:${promptId}:${itemId}:${liveCardKey(item)}`;
}

/**
 * Display a normalized individual/group answer.
 * @param {any} answer
 * @returns {string}
 */
/** Status after a rank submit. Wonder owns the final copy. */
const RANK_CUE_WAITING = "Submitted — waiting.";

/** @type {Set<number>} */
const rankEditing = new Set();
/** Local rank order while this student is changing a submitted team order. */
/** @type {Map<number, string[]>} */
const rankLocalDrafts = new Map();

/**
 * Badges to paint for a group rank card.
 *
 * While this student is changing the order, their local draft wins over
 * the poll, including a cleared list. Teammates are not editing, so they
 * keep the shared server draft.
 *
 * @param {{editing?: boolean, localDraft?: string[]|null, serverOrder?: string[]}} input
 * @returns {string[]}
 */
function rankEditDisplayOrder(input) {
  const body = input && typeof input === "object" ? input : {};
  if (body.editing && Array.isArray(body.localDraft)) {
    return body.localDraft.map((id) => String(id));
  }
  const server = Array.isArray(body.serverOrder) ? body.serverOrder : [];
  return server.map((id) => String(id));
}

function liveAnswerLabel(answer) {
  if (typeof answer === "string" && answer.trim()) return answer.trim();
  if (!answer || typeof answer !== "object") return "—";
  if (Array.isArray(answer.order) && answer.order.length) {
    return answer.order.map((id, index) => `${index + 1} ${id}`).join(" · ");
  }
  return String(answer.value ?? answer.choice ?? answer.text ?? "—");
}

/**
 * Authored rank options in stable id order. No shuffle.
 * @param {any} content
 * @returns {{id: string, label: string}[]}
 */
function rankOptionsFromContent(content) {
  const raw =
    Array.isArray(content?.rank_options) && content.rank_options.length
      ? content.rank_options
      : Array.isArray(content?.options)
        ? content.options
        : [];
  return raw
    .slice(0, 6)
    .map((row, index) => {
      if (row && typeof row === "object") {
        return {
          id: String(row.id || `o${index + 1}`),
          label: String(row.label || row.text || "").trim(),
        };
      }
      return { id: `o${index + 1}`, label: String(row || "").trim() };
    })
    .filter((row) => row.label);
}

/**
 * Tap assigns the next number. Tap again removes it and closes the gap.
 * @param {string[]} order
 * @param {string} optionId
 * @returns {string[]}
 */
function toggleRankIds(order, optionId) {
  const next = order.filter((item) => item !== optionId);
  if (next.length === order.length) next.push(optionId);
  return next;
}

/**
 * @param {HTMLElement} card
 * @returns {string[]}
 */
function rankOrderFromCard(card) {
  const rows = [...card.querySelectorAll("[data-rank-id]")];
  return rows
    .map((row) => ({
      id: row.getAttribute("data-rank-id") || "",
      place: Number(row.getAttribute("data-rank-place") || 0),
    }))
    .filter((row) => row.place > 0)
    .sort((a, b) => a.place - b.place)
    .map((row) => row.id);
}

/**
 * The order Lock in our order should send.
 *
 * Take-turns spots are not rank rows. Reading only ``data-rank-id`` posted
 * an empty list and the server answered that the order had changed.
 *
 * @param {HTMLElement} card
 * @returns {string[]}
 */
function lockOrderFromCard(card) {
  const spots = [...card.querySelectorAll("[data-rank-spot]")]
    .map((el) => el.getAttribute("data-rank-spot") || "")
    .filter(Boolean);
  if (spots.length) return spots;
  return rankOrderFromCard(card);
}

/**
 * One-off note for a ranking card. A locked or sent order drops the
 * order-changed line so every teammate stops seeing it.
 *
 * @param {number} itemId
 * @param {any} group
 * @returns {string}
 */
function rankFlowNote(itemId, group) {
  const note = groupFlowNotes.get(itemId) || "";
  if (
    note === RANK_ORDER_CHANGED_NOTE &&
    (group?.race?.locked || group?.submitted)
  ) {
    groupFlowNotes.delete(itemId);
    return "";
  }
  return note;
}

/**
 * Rank rows. Badges stay contiguous. Submit stays off until n/n.
 *
 * The gate is the disabled control. No instructional sentence and no
 * k/n counter — the numbered badges already show the order.
 *
 * @param {{id: string, label: string}[]} options
 * @param {string[]} order
 * @param {string} action
 * @returns {string}
 */
function rankInputHtml(options, order, action, opts = {}) {
  if (opts.locked) return rankReadonlyHtml(options, order);
  const n = options.length;
  const complete = n > 0 && order.length === n;
  const prefix = action === "group" ? "Submit for team" : "Submit";
  // MCK-171: a Team challenge locks by I agree, so it has no Submit.
  const submit = opts.noSubmit
    ? ""
    : `<button type="button" class="prompt-submit" data-live-submit="${escapeText(action)}"${
        complete ? "" : " disabled"
      } aria-disabled="${complete ? "false" : "true"}">${prefix}</button>`;
  return `<div class="rank-input" data-rank-input="1" data-rank-n="${n}">
    <div class="rank-option-list" role="list">${options
      .map((opt) => {
        const place = order.indexOf(opt.id);
        const numbered = place >= 0;
        const badge = numbered ? String(place + 1) : "";
        return `<div class="rank-option-row${numbered ? " is-numbered" : ""}" role="button" tabindex="0" aria-pressed="${
          numbered ? "true" : "false"
        }" data-rank-id="${escapeText(opt.id)}" data-rank-place="${numbered ? place + 1 : 0}">
          <span class="rank-badge" aria-label="${numbered ? `rank ${place + 1}` : "unranked"}">${badge}</span>
          <span class="rank-label">${escapeText(opt.label)}</span>
        </div>`;
      })
      .join("")}</div>
    <p class="rank-live" aria-live="polite" data-rank-live></p>
    <div class="rank-actions">
      <button type="button" class="rank-clear" data-rank-clear>Clear</button>
      ${submit}
    </div>
  </div>`;
}

/**
 * @param {{id: string, label: string}[]} options
 * @param {string[]} order
 * @param {string} changeLabel
 * @returns {string}
 */
function rankWaitingHtml(options, order, changeLabel) {
  const labels = new Map(options.map((row) => [row.id, row.label]));
  const line = order
    .map((id, index) => `${index + 1} ${labels.get(id) || id}`)
    .join(" · ");
  return `<div class="rank-waiting">
    <p>Your order: ${escapeText(line)}</p>
    <p>${RANK_CUE_WAITING}</p>
    <button type="button" class="secondary" data-rank-change>${escapeText(changeLabel)}</button>
  </div>`;
}

/**
 * MCK-154 S1: a closed card's own order, once, when results are hidden.
 * No waiting cue and no Change button (nothing can change after Close).
 * @param {{id: string, label: string}[]} options
 * @param {string[]} order
 * @returns {string}
 */
function rankClosedOwnOrderHtml(options, order) {
  if (!Array.isArray(order) || !order.length) return "";
  const labels = new Map(options.map((row) => [row.id, row.label]));
  const line = order.map((id, index) => `${index + 1} ${labels.get(id) || id}`).join(" · ");
  return `<p class="student-live-own-answer rank-closed-own">Your order: ${escapeText(line)}</p>`;
}

/**
 * Read-only rank rows after Close (no taps, no Submit).
 * @param {{id: string, label: string}[]} options
 * @param {string[]} order
 * @returns {string}
 */
function rankReadonlyHtml(options, order) {
  const n = options.length;
  return `<div class="rank-input is-locked" data-rank-input="1" data-rank-locked="1" data-rank-n="${n}" inert>
    <div class="rank-option-list" role="list">${options
      .map((opt) => {
        const place = order.indexOf(opt.id);
        const numbered = place >= 0;
        const badge = numbered ? String(place + 1) : "";
        return `<div class="rank-option-row is-input-locked${numbered ? " is-numbered" : ""}" role="listitem" aria-disabled="true" data-rank-id="${escapeText(opt.id)}" data-rank-place="${numbered ? place + 1 : 0}">
          <span class="rank-badge" aria-label="${numbered ? `rank ${place + 1}` : "unranked"}">${badge}</span>
          <span class="rank-label">${escapeText(opt.label)}</span>
        </div>`;
      })
      .join("")}</div>
  </div>`;
}


/**
 * Paint rank badges in authored-row order. Position in ``order`` is the rank.
 * @param {HTMLElement} card
 * @param {string[]} order
 */
function paintRankOrder(card, order) {
  card.querySelectorAll("[data-rank-id]").forEach((row) => {
    const id = row.getAttribute("data-rank-id") || "";
    const place = order.indexOf(id);
    const numbered = place >= 0;
    row.classList.toggle("is-numbered", numbered);
    row.setAttribute("aria-pressed", numbered ? "true" : "false");
    row.setAttribute("data-rank-place", numbered ? String(place + 1) : "0");
    const badge = row.querySelector(".rank-badge");
    if (badge) {
      badge.textContent = numbered ? String(place + 1) : "";
      badge.setAttribute("aria-label", numbered ? `rank ${place + 1}` : "unranked");
    }
  });
}

/**
 * Send one shared rank edit. The server applies taps under its lock.
 * @param {HTMLElement} card
 * @param {{tap?: string, clear?: boolean, order?: string[]}} body
 */
async function postRankDraft(card, body) {
  const itemId = Number(card.dataset.liveCardId) || 0;
  if (!itemId) return;
  let res = null;
  let data = {};
  try {
    res = await fetch(
      `/api/student/live-items/${itemId}/group-draft`,
      visitFetchInit({
        method: "POST",
        headers: { "Content-Type": "application/json" },
        credentials: "same-origin",
        body: JSON.stringify(body),
      })
    );
    data = await res.json().catch(() => ({}));
  } catch (_err) {
    res = null;
  }
  if (!res || !res.ok) {
    // The Take turns 400 is the server sentence. Any other text might name
    // a teammate, so the card gets the calm line instead.
    groupFlowNotes.set(itemId, draftFailureNote(res ? res.status : 0, data.error));
    try {
      if (lastStudentPayload) paintLifecycleQuestionStack(lastStudentPayload);
    } catch (_paint) {
      /* the next /state repaints the order */
    }
    queueGroupFlowResync();
    return;
  }
  groupFlowNotes.delete(itemId);
  const active = lastStudentPayload?.active_questions;
  if (data.group_submit && Array.isArray(active)) {
    const row = active.find((item) => Number(item.id) === itemId);
    if (row) row.group_submit = data.group_submit;
  }
}

/**
 * Enable Submit only when every option is numbered.
 *
 * The button carries ``disabled`` and ``aria-disabled``. There is no
 * hint sentence.
 *
 * @param {HTMLElement} card
 */
function syncRankGate(card) {
  const input = card.querySelector("[data-rank-input]");
  if (!(input instanceof HTMLElement)) return;
  const n = Number(input.dataset.rankN) || 0;
  const order = rankOrderFromCard(card);
  const submit = card.querySelector("[data-live-submit]");
  if (submit instanceof HTMLButtonElement) {
    const logicReady = order.length === n && n > 0;
  paintSubmitDisabled(
      submit,
      submitReadyWithImages(
        card,
        rankSubmitReadyWhenUnlocked(card, logicReady)
      )
    );
  }
  const lockBtn = card.querySelector('[data-race-lock="1"]');
  if (lockBtn instanceof HTMLButtonElement) {
    const ready = order.length === n && n > 0;
    lockBtn.disabled = !ready;
    lockBtn.setAttribute("aria-disabled", ready ? "false" : "true");
  }
}

/**
 * MCK-171 Team challenge card (IA v0.2 F3, mock v1 §5). One cue line per
 * state; no countdown, no rank or score before the reveal.
 * @param {any} item
 * @returns {string}
 */
function rankChallengeCardHtml(item) {
  const status = String(item?.status || "active");
  const content = item?.content || item?.prompt?.payload || {};
  const group = item?.group_submit || {};
  const race = group.race || {};
  // MCK-176 hook: show the server's display order; drafts stay on ids.
  const options = raceDisplayOptions(rankOptionsFromContent(content), race);
  const itemId = Number(item.id) || 0;
  const order = Array.isArray(group.order) ? group.order.map(String) : [];
  const locked = Boolean(race.locked);
  // R6: after Close, with results on, the phone shows its own results.
  if (status === "closed" && race.results) return phoneResultsHtml(group);
  if (race.mode === "turns" && status !== "closed") {
    const lockRow = showLockButton(group)
      ? `<div class="race-phone-actions">${lockButtonHtml(group)}</div>`
      : "";
    return liveRankCardHtml(group, {
      options,
      itemId,
      note: rankFlowNote(itemId, group),
      lockRow,
      race: true,
    });
  }
  if (locked || status === "closed") {
    const shown = locked && Array.isArray(group.submitted_order) && group.submitted_order.length
      ? group.submitted_order.map(String)
      : order;
    return `<div class="student-group-card race-phone is-readonly" data-live-action="group" data-race-card="1">
      ${phoneCueHtml(group, status)}
      ${readOnlyOrderHtml(options, shown)}
    </div>`;
  }
  // One shared order: always the server's (a teammate's move shows here).
  const shown = order;
  const note = rankFlowNote(itemId, group);
  return `<div class="student-group-card race-phone" data-live-action="group" data-rank-shared="1" data-race-card="1">
    ${phoneCueHtml(group, status)}
    ${rankInputHtml(options, shown, "group", { noSubmit: true })}
    <div class="race-phone-actions">${undoButtonHtml(group)}${lockButtonHtml(group)}</div>
    ${note ? `<p class="rank-turn-note" role="status">${escapeText(note)}</p>` : ""}
  </div>`;
}

/**
 * Render governed answer distribution bars.
 *
 * Multiple choice and numeric reuse the teacher bar graph. ``showKey``
 * is the teacher's Show answer toggle. Rank keeps the class-order stack.
 *
 * @param {any} results
 * @param {{showKey?: boolean, order?: "default"|"ranked"}} [graph]
 * @returns {string}
 */
function lifecycleResultsHtml(results, graph = {}) {
  const rankRows = Array.isArray(results?.rows)
    ? results.rows
    : Array.isArray(results?.class_order)
      ? results.class_order
      : results?.kind === "rank" && Array.isArray(results?.rank?.class_order)
        ? results.rank.class_order
        : [];
  if ((results?.kind === "rank" || Array.isArray(results?.class_order)) && rankRows.length) {
    // MCK-154 S1: the same vertical stack as the teacher, place + option
    // only (no score on student screens).
    return `<section class="student-live-results" aria-label="Class order">
      ${rankStackHtml(
        { ...(results?.rank || {}), ...results, unit: "student", class_order: rankRows },
        { audience: "student", rows: rankRows, showStatus: false }
      )}
    </section>`;
  }
  const choices = Array.isArray(results?.choices) ? results.choices : [];
  if (!choices.length) return "";
  const graphOpts = {
    order: graph.order === "ranked" ? "ranked" : "default",
    showKey: Boolean(graph.showKey),
    controls: false,
    keyMark: "check",
  };
  if (graphOpts.showKey && String(results?.kind || "") === "numeric") {
    graphOpts.correctValue = results.correct_value;
    graphOpts.tolerance = results.tolerance;
    graphOpts.toleranceKind = results.tolerance_kind;
  }
  const graphHtml =
    String(results?.kind || "") === "numeric"
      ? numericResultsGraphHtml(results, graphOpts)
      : mcResultsGraphHtml(results, graphOpts);
  if (!graphHtml) return "";
  return `<section class="student-live-results" aria-label="Class results">${graphHtml}</section>`;
}

/**
 * Render canonical team-answer distribution without exposing private votes.
 * @param {any} results
 * @returns {string}
 */
function lifecycleClassConsensusHtml(results) {
  const rows = Array.isArray(results?.class_distribution)
    ? results.class_distribution
    : [];
  if (!rows.length) return "";
  const total = rows.reduce((sum, row) => sum + Number(row.count || 0), 0);
  return `<section class="student-live-results" aria-label="Class team answers">
    <p class="student-live-card-kicker">Class team answers</p>
    ${mcRevealBarsHtml({
      choices: rows.map((row, index) => ({
        id: String(index + 1),
        label: liveAnswerLabel(row.answer),
        count: Number(row.count) || 0,
        pct: total ? Math.round((100 * Number(row.count || 0)) / total) : 0,
      })),
    })}
  </section>`;
}

/**
 * Compact parent-function radios for the MCR3U C3 Artifact card.
 * @param {any} content
 * @param {string} groupId
 * @returns {string}
 */
function parentChoiceRadiosHtml(content, groupId) {
  const choices = Array.isArray(content?.parent_choices) ? content.parent_choices : [];
  if (!choices.length) return "";
  const picked = String(
    lastArtifactSliders.parent || content.parent?.kind || choices[0]?.kind || ""
  );
  const name = `artifact-parent-${escapeText(groupId)}`;
  const labelId = `${name}-label`;
  return `<div class="artifact-parents-block">
    <p class="artifact-parents-label" id="${labelId}">Parent function</p>
    <div class="artifact-parents" role="radiogroup" aria-labelledby="${labelId}">${choices
    .map((row) => {
      const kind = String(row?.kind || "");
      const label = String(row?.label || kind);
      const on = kind === picked;
      return `<label class="artifact-parent${on ? " is-on" : ""}">
        <input type="radio" name="${name}" data-artifact-parent="${escapeText(kind)}"${
          on ? " checked" : ""
        }>
        <span>${escapeText(label)}</span>
      </label>`;
    })
    .join("")}</div>
  </div>`;
}

/**
 * Return answer controls for a lifecycle question.
 * @param {any} item
 * @param {"individual"|"vote"|"team"} action
 * @param {any} [initial]
 * @returns {string}
 */
/**
 * Board polls collect ink instead of the usual choice controls.
 * @param {any} content
 * @returns {"" | "board" | "both"}
 */
function questionBoardMode(content) {
  const mode = String(content?.answer_with || "");
  return mode === "board" || mode === "both" ? mode : "";
}

/**
 * Host the per-question board. The canvas is mounted after the card paints.
 * @param {any} item
 * @param {any} content
 * @returns {string}
 */
function questionBoardSlot(item, content) {
  const mode = questionBoardMode(content);
  if (!mode) return "";
  const promptId = Number(item?.prompt?.id) || 0;
  if (!promptId) return "";
  const team = String(item?.response_mode || "") === "group_shared" ? "1" : "0";
  const image =
    content?.image_as_board_background !== false && content?.image_url
      ? String(content.image_url)
      : "";
  const note = String(item?.board_feedback || "");
  return `<div class="qboard-slot" data-qboard-prompt="${promptId}" data-qboard-mode="${mode}" data-qboard-team="${team}" data-qboard-image="${escapeText(image)}" data-qboard-initial-feedback="${escapeText(note)}"></div>`;
}

function lifecycleAnswerControls(item, action, initial = null) {
  const prompt = item?.prompt || {};
  const content = item?.content || prompt.payload || {};
  const kind = lifecycleAnswerKind(item);
  const current = liveAnswerLabel(initial);
  const prefix = action === "team" ? GROUP_INSTRUCTION_COPY.send : "Submit Answer";
  if (kind === "rank") {
    const options = rankOptionsFromContent(content);
    const stored = Array.isArray(initial?.order) ? initial.order.map((id) => String(id)) : [];
    return rankInputHtml(options, stored, action);
  }
  if (kind === "artifact") {
    const mode = String(content.target_mode || "graph");
    const equation = String(content.equation || "").trim();
    const keys = Array.isArray(content.slider_keys) ? content.slider_keys : ["a", "h", "k"];
    const snapshot = content.snapshot && typeof content.snapshot === "object" ? content.snapshot : {};
    const showMeters = Boolean(content.hot_cold_visible);
    const accuracyMargin = artifactAccuracyMargin(content);
    const meters = showMeters
      ? keys
          .map((key) => {
            const target = Number(snapshot[key] ?? 0);
            return `<div class="hot-cold-row" data-meter="${escapeText(key)}" data-target="${escapeText(target)}" data-accuracy-margin="${accuracyMargin}">
          <span class="hot-cold-key">${escapeText(key)}</span>
          <span class="hot-cold-track"><span class="hot-cold-fill"></span></span>
        </div>`;
          })
          .join("")
      : "";
    const eqBlock =
      mode === "equation" && equation
        ? `<p class="artifact-equation">${escapeText(equation)}</p>`
        : "";
    const locked = artifactGroupQLocked(content, lastStudentPayload, item);
    return `<div class="student-live-answer-controls" data-live-action="${action}" data-artifact-kind="1" data-group-q="1">
      ${eqBlock}
      ${parentChoiceRadiosHtml(content, `${Number(item.id)}:${action}`)}
      ${showMeters ? `<div class="hot-cold-meters">${meters}</div>` : ""}
      <button type="button" class="prompt-submit" data-live-submit="${action}"${
        locked ? " disabled" : ""
      }>${prefix}</button>
    </div>`;
  }
  return liveAnswerControlsHtml(kind, content, action, current, prefix);
}

/**
 * Expand anonymous teammate answers for the discussion list.
 * @param {any} group
 * @returns {string[]}
 */
function lifecycleMemberAnswerValues(group) {
  if (Array.isArray(group?.member_answers) && group.member_answers.length) {
    return group.member_answers.map((value) => String(value));
  }
  const expanded = [];
  for (const row of group?.vote_summary || []) {
    const label = liveAnswerLabel(row.answer);
    const count = Number(row.count) || 0;
    for (let index = 0; index < count; index += 1) {
      expanded.push(label);
    }
  }
  return expanded;
}

/**
 * Render one student's private-response and group-answer consensus state.
 * @param {any} item
 * @returns {string}
 */
function lifecycleConsensusHtml(item) {
  const group = item?.group_consensus || {};
  if (!group.eligible) {
    return `<p class="student-live-note">You joined after voting closed for this question.</p>`;
  }
  if (group.status === "collecting_votes") {
    // MCK-155 S5: everyone writes first. Once I've answered, Send group
    // answer stays disabled with its reason and who is still writing.
    const controls = group.can_vote
      ? lifecycleAnswerControls(
          item,
          "vote",
          liveCardDrafts.get(`${Number(item.id)}:vote`) || group.my_vote
        )
      : "";
    return `${controls}${group.has_voted ? consensusWaitHtml(group, Number(item.id)) : ""}`;
  }
  const answers = lifecycleMemberAnswerValues(group);
  const responseList = answers
    .map((value) => `<li>${escapeText(value)}</li>`)
    .join("");
  const discussion = `<section class="student-team-distribution">
    <p class="student-live-card-kicker">TEAM RESPONSES</p>
    <ul>${responseList || "<li>No responses recorded</li>"}</ul>
    <p class="student-live-proposal">Discuss: What should your team's answer be?</p>
  </section>`;
  if (group.status === "finalized") {
    return `${discussion}<p class="student-live-final">GROUP ANSWER SENT<br><strong>${escapeText(
      liveAnswerLabel(group.final_answer)
    )}</strong></p>`;
  }
  return `<p class="student-group-ready" aria-live="polite">${escapeText(
    GROUP_INSTRUCTION_COPY.ready
  )}</p>${discussion}${
    group.can_finalize
      ? lifecycleAnswerControls(
          item,
          "team",
          liveCardDrafts.get(`${Number(item.id)}:team`)
        )
      : `<p class="student-live-note">Waiting for a teammate to submit the group answer.</p>`
  }`;
}

/**
 * Teacher note under a question card. Uses the feedback lead and why styles.
 * @param {string} text
 * @returns {string}
 */
function boardFeedbackHtml(text) {
  const note = String(text || "").trim();
  if (!note) return "";
  return `<div class="prompt-feedback qboard-feedback student-board-feedback-strip" role="note">
    <p class="student-board-feedback-line"><span class="prompt-feedback-lead">${escapeText(
      STUDENT_BOARD_FEEDBACK_LEAD
    )}</span> ${escapeText(note)}</p>
  </div>`;
}

/**
 * Show or hide teacher feedback above the live whiteboard pane.
 *
 * @param {string} text Already-stored note. Blank hides the slot.
 */
function paintStudentCanvasFeedback(text) {
  const slot = document.getElementById("student-canvas-feedback");
  if (!(slot instanceof HTMLElement)) return;
  const note = String(text || "").trim();
  if (!note) {
    slot.hidden = true;
    slot.replaceChildren();
    return;
  }
  const html = boardFeedbackHtml(note);
  if (slot.innerHTML !== html) {
    slot.innerHTML = html;
  }
  slot.hidden = false;
}

/**
 * Opaque student part of the dock scope. Roster id, or the visit token
 * for a guest. Never the display name.
 * @param {any} payload Student /state body.
 * @returns {string}
 */
function dockedQuestionStudentPart(payload) {
  const studentId = Number(payload?.me?.id) || 0;
  if (studentId) return `s${studentId}`;
  const visit = String(document.body?.dataset?.visitToken || "").trim();
  return visit ? `v${visit}` : "";
}

/**
 * Dock scope for this student and this run.
 * The run nonce is ``live_run_key`` (the session run key, or its start
 * time). A later run that reuses the session id does not match.
 * @param {any} payload Student /state body.
 * @returns {string} Empty until both parts are known.
 */
function dockedQuestionScope(payload) {
  const student = dockedQuestionStudentPart(payload);
  const run = String(payload?.live_run_key || "").trim();
  if (!student || !run) return "";
  return `${student}:${run}`;
}

/**
 * Storage key for one student on one live run.
 * @param {string} scope From {@link dockedQuestionScope}.
 * @returns {string} Empty when the scope is unknown.
 */
function dockedQuestionStoreKey(scope) {
  const token = String(scope || "");
  return token ? `${DOCKED_QUESTION_STORE}:${token}` : "";
}

/**
 * Read minimized question keys for one student on one run.
 * A missing or blocked sessionStorage returns an empty list.
 * @param {string} scope
 * @returns {string[]}
 */
function readDockedQuestionKeys(scope) {
  const storeKey = dockedQuestionStoreKey(scope);
  if (!storeKey) return [];
  const raw = readSessionValue(storeKey);
  if (!raw) return [];
  try {
    const parsed = JSON.parse(raw);
    if (!Array.isArray(parsed)) return [];
    return parsed.map((item) => String(item || "")).filter((item) => item.startsWith("card:"));
  } catch (_err) {
    return [];
  }
}

/**
 * Persist the current minimized question keys for this student and run.
 * An empty list removes the entry. Private mode is ignored.
 * @param {any} payload Student /state body.
 */
function writeDockedQuestionKeys(payload) {
  const storeKey = dockedQuestionStoreKey(dockedQuestionScope(payload));
  if (!storeKey) return;
  const keys = [...dockedLiveCardKeys].filter((token) => String(token).startsWith("card:"));
  if (!keys.length) {
    removeSessionValue(storeKey);
    return;
  }
  writeSessionValue(storeKey, JSON.stringify(keys));
}

/**
 * Forget every minimized-question entry in this tab.
 * Logout, Quit, session end, and Done all use this so the next person
 * or the next run cannot inherit a dock.
 */
function clearAllDockedQuestionKeys() {
  for (const token of [...dockedLiveCardKeys]) {
    if (String(token).startsWith("card:")) dockedLiveCardKeys.delete(token);
  }
  dockedQuestionsLoadedFor = "";
  try {
    const storage = window.sessionStorage;
    const drop = [];
    for (let i = 0; i < storage.length; i += 1) {
      const key = storage.key(i);
      if (key && key.startsWith(DOCKED_QUESTION_STORE)) drop.push(key);
    }
    for (const key of drop) storage.removeItem(key);
  } catch (_err) {
    /* private mode: nothing was stored */
  }
}

/**
 * Live-item id encoded in a question dock key, or 0.
 * @param {string} token
 * @returns {number}
 */
function dockedQuestionLiveId(token) {
  const parts = String(token || "").split(":");
  if (parts[0] !== "card") return 0;
  return Number(parts[1]) || 0;
}

/**
 * Put this tab's saved dock back before the question stack paints.
 * Keys whose question is gone are dropped. A status change keeps the
 * question docked under its current key.
 * @param {any} payload Student /state body.
 * @param {any[]} items Questions about to be painted.
 */
function restoreDockedQuestions(payload, items) {
  if (studentSessionOver(payload)) {
    clearAllDockedQuestionKeys();
    return;
  }
  const scope = dockedQuestionScope(payload);
  if (!scope) return;
  if (dockedQuestionsLoadedFor !== scope) {
    for (const token of [...dockedLiveCardKeys]) {
      if (String(token).startsWith("card:")) dockedLiveCardKeys.delete(token);
    }
    dockedQuestionsLoadedFor = scope;
    for (const token of readDockedQuestionKeys(scope)) {
      dockedLiveCardKeys.add(token);
    }
  }
  const listsPresent = ["active_questions", "closed_results", "saved_cards"].some(
    (name) => Array.isArray(payload?.[name])
  );
  if (!listsPresent) return;
  const current = new Map();
  for (const item of Array.isArray(items) ? items : []) {
    const liveId = Number(item?.id) || 0;
    if (!liveId) continue;
    current.set(liveId, liveCardDockKey(item));
  }
  const kept = [];
  for (const token of dockedLiveCardKeys) {
    if (!String(token).startsWith("card:")) continue;
    const fresh = current.get(dockedQuestionLiveId(token));
    if (fresh) kept.push(fresh);
  }
  for (const token of [...dockedLiveCardKeys]) {
    if (String(token).startsWith("card:")) dockedLiveCardKeys.delete(token);
  }
  for (const token of kept) dockedLiveCardKeys.add(token);
  writeDockedQuestionKeys(payload);
}

/**
 * Minimize one question into the right-hand dock without dropping its results.
 * The key is stored for this student and run so a reload keeps it minimized.
 * @param {string} key Dock key from the question card.
 */
function minimizeLiveQuestion(key) {
  const token = String(key || "");
  if (!token) return;
  dockedLiveCardKeys.add(token);
  writeDockedQuestionKeys(lastStudentPayload);
}

/**
 * Render dock chips for media, whiteboard, slides, and minimized questions.
 * Closing a question with × parks it here and keeps its results.
 * A submitted poll board docks here the same way.
 * @param {any[]} items
 * @param {any} payload
 */
function paintQuestionDock(items, payload) {
  if (!studentQuestionDock) return;
  if (studentCelebrateOnly(payload)) {
    studentQuestionDock.hidden = true;
    studentQuestionDock.innerHTML = "";
    return;
  }
  const proj = studentProjection(payload);
  const surfaces = [];
  if (proj.media && dockedLiveCardKeys.has("surface:media")) {
    surfaces.push({ key: "surface:media", kind: "media", label: "Media", qLabel: "", feedback: "" });
  }
  if (proj.canvas && dockedLiveCardKeys.has("surface:canvas")) {
    surfaces.push({ key: "surface:canvas", kind: "whiteboard", label: "Whiteboard", qLabel: "", feedback: "" });
  }
  if (proj.slides && dockedLiveCardKeys.has("surface:slides")) {
    surfaces.push({ key: "surface:slides", kind: "slides", label: "Slides", qLabel: "", feedback: "" });
  }
  const session = Array.isArray(items) ? items : [];
  const dockedQuestions = session
    .filter((item) => dockedLiveCardKeys.has(liveCardDockKey(item)))
    .filter((item) => !answeredListQuestionIds.has(String(item?.id || "")))
    .slice()
    .sort(compareQuestionPushOrder);
  for (const item of dockedQuestions) {
    const key = liveCardDockKey(item);
    const content = item?.content || item?.prompt?.payload || {};
    const stem = String(content.text || content.prompt || "Question").trim();
    surfaces.push({
      key,
      kind: "question",
      label: stem.slice(0, 42) || "Question",
      qLabel: questionPushLabel(item, session),
      feedback: String(item?.board_feedback || ""),
    });
  }
  const chips = surfaces.map(
    (row) => `<div class="student-question-dock-chip is-${row.kind}" data-dock-key="${escapeText(row.key)}" data-q-label="${escapeText(row.qLabel || "")}">
        <span class="student-question-dock-copy">
          <span class="student-question-dock-kind">${escapeText(row.kind === "question" ? row.qLabel || "Question" : row.label)}</span>
          ${row.kind === "question" ? `<span class="student-question-dock-label">${escapeText(row.label)}</span>` : ""}
          ${row.feedback ? `<p class="qboard-feedback-line">${escapeText(row.feedback)}</p>` : ""}
        </span>
        <button type="button" class="student-question-dock-pop" data-undock-live-card="${escapeText(row.key)}" aria-label="Pop ${escapeText(row.label)} back out">↗</button>
      </div>`
  );
  studentQuestionDock.hidden = chips.length === 0;
  studentQuestionDock.innerHTML = chips.join("");
}

/**
 * Wrap the legacy published prompt as a lifecycle card when needed.
 * @param {any} payload
 * @returns {any|null}
 */
function promptAsLifecycleItem(payload) {
  const prompt = payload?.prompt;
  if (!prompt || !prompt.kind || prompt.kind === "idle") return null;
  const body = prompt.payload || {};
  const published = (payload?.active_questions || []).find(
    (row) => Number(row?.prompt?.id) === Number(prompt.id)
  );
  const itemId = String(body.item_id || body.pack || "").toLowerCase();
  const inferredStage = itemId.includes("teams-spark")
    ? "teams"
    : itemId.includes("minds_on") || itemId.includes("minds-on")
      ? "join"
      : itemId.includes("meet")
        ? "meet"
        : String(payload?.teacher_state?.stage || "");
  return {
    id: Number(prompt.id) || 0,
    item_id: body.item_id || body.pack || "",
    stage: inferredStage,
    status: "active",
    content: {
      type: prompt.kind,
      text: body.text || body.prompt || body.question || prompt.stem || "",
      ...body,
    },
    prompt,
    can_submit: !payload.my_response,
    my_response: payload.my_response || null,
    response_mode: "individual",
    show_live_results: Boolean(published?.show_live_results),
    results: published?.results || null,
  };
}

/**
 * True when leftover waiting-room minds-on must not intercept a join MC.
 * @param {any} item
 * @param {string} stage
 * @param {boolean} hasPublishedJoinCatalogue
 * @returns {boolean}
 */

/**
 * True when a published join-stage catalogue MC should supersede waiting-room minds-on.
 * @param {any} payload
 * @returns {boolean}
 */
function publishedJoinCatalogueActive(payload) {
  const stage = String(payload?.teacher_state?.stage || "").toLowerCase();
  if (stage !== "join") return false;
  return [...(payload?.active_questions || []), ...(payload?.closed_results || [])].some((item) => {
    const itemId = String(item?.item_id || item?.content?.item_id || "")
      .toLowerCase()
      .replace(/_/g, "-");
    const itemStage = String(item?.stage || item?.content?.stage || "").toLowerCase();
    return itemId && itemId !== "minds-on" && (!itemStage || itemStage === "join");
  });
}

function isLeftoverJoinMindsOnCard(item, stage, hasPublishedJoinCatalogue) {
  const itemId = String(item?.item_id || item?.content?.item_id || "")
    .toLowerCase()
    .replace(/_/g, "-");
  if (itemId !== "minds-on") return false;
  return stage !== "join" || hasPublishedJoinCatalogue;
}

/**
 * True when a lifecycle row is a minted Artifact match challenge.
 * Those cards stay visible even if the stored stage lags the rail page.
 * @param {any} item
 * @returns {boolean}
 */
function isArtifactLifecycleItem(item) {
  const itemId = String(item?.item_id || item?.content?.item_id || "")
    .toLowerCase()
    .replace(/_/g, "-");
  if (itemId.startsWith("artifact-match-")) return true;
  return lifecycleAnswerKind(item) === "artifact";
}

/**
 * Write a submitted answer onto the card once the controls have closed.
 *
 * A parked question has ``can_submit`` false. The choice buttons are gone,
 * so the answer has to stay on the card itself. Rank already prints
 * "Your order".
 *
 * @param {any} item
 * @returns {string}
 */
function studentOwnAnswerHtml(item) {
  const response = item?.my_response?.response;
  if (!response || typeof response !== "object") return "";
  if (lifecycleAnswerKind(item) === "rank") return "";
  const label = liveAnswerLabel(response);
  if (!label || label === "—") return "";
  return `<p class="student-live-own-answer">${escapeText(label)}</p>`;
}

/**
 * Badge for one student question card.
 * A still-published question parked off the live page reads Saved, not Active.
 * @param {any} item
 * @returns {string}
 */
function studentLiveCardBadge(item) {
  const status = String(item?.status || "active").toLowerCase();
  if (status === "closed") return "Results";
  if (item?.my_response) return "Submitted";
  if (item?.parked) return "Saved";
  return "Active";
}

/**
 * Card beat inside Open: idle, drafting, ready, or submitted.
 * Submitted holds only while the draft still matches the last submit.
 * @param {string} choice
 * @param {{submitted?: boolean, submittedChoice?: string}} snapshot
 * @returns {"idle"|"drafting"|"ready"|"submitted"}
 */
function groupSubmitPhase(choice, snapshot) {
  const picked = String(choice || "").trim();
  const matches =
    Boolean(snapshot?.submitted) &&
    Boolean(picked) &&
    picked === String(snapshot.submittedChoice || "");
  if (matches) return "submitted";
  if (picked) return "ready";
  return "idle";
}

/**
 * Calm label for one group-submit beat. Waiting copy has no tick delight.
 * @param {"idle"|"drafting"|"ready"|"submitted"} phase
 * @returns {string}
 */
function groupSubmitPhaseLabel(phase) {
  if (phase === "submitted") return "Submitted — waiting for other teams";
  if (phase === "ready") return "Ready";
  if (phase === "drafting") return "Drafting";
  return "";
}

/**
 * One result for a closed group rank card (MCK-154 S1).
 *
 * One stack: a row per option in class order and a place column per
 * group, the student's own group first as "You". A group that never sent
 * shows "·". No score on student screens. Falls back to the older
 * Group | Order table when the payload has no class order.
 *
 * @param {any} results Closed-card ``results`` (``rank`` and ``reveal``).
 * @param {number} [ownTeamId] This student's team.
 * @returns {string}
 */
function rankGroupRevealHtml(results, ownTeamId) {
  const rank = results?.rank;
  if (rank && Array.isArray(rank.class_order) && rank.class_order.length) {
    return rankStackHtml(rank, { audience: "student", ownTeamId });
  }
  const list = Array.isArray(results?.reveal) ? results.reveal : [];
  if (!list.length) return "";
  return `<table class="group-reveal-board">
      <caption>Teams</caption>
      <thead><tr><th>Group</th><th>Order</th></tr></thead>
      <tbody>${list
        .map((row) => {
          const missed = Boolean(row.missed);
          return `<tr class="${missed ? "is-missed" : ""}">
            <th>${escapeText(row.team_name || "Group")}</th>
            <td>${missed ? "" : escapeText(row.answer || "")}</td>
          </tr>`;
        })
        .join("")}</tbody>
    </table>`;
}

/**
 * Shared MC card: team strip, Ready-gate, and a calm waiting beat.
 *
 * Closed group rank uses ``rankGroupRevealHtml`` only. Borda class order
 * stays on the staff strip.
 *
 * @param {any} item
 * @returns {string}
 */
function studentGroupCardHtml(item) {
  const html = studentGroupCardBodyHtml(item);
  // MCK-185: the class-wide "put every item in the right order" line, at
  // the very bottom under the answer area (server decides when; names only).
  const notice = fullOrderHtml(item?.group_submit?.full_order);
  return notice ? `${html}${notice}` : html;
}

/**
 * The group card itself (see ``studentGroupCardHtml``).
 * @param {any} item
 * @returns {string}
 */
function studentGroupCardBodyHtml(item) {
  const status = String(item?.status || "active");
  const content = item?.content || item?.prompt?.payload || {};
  const rank = String(content.type || content.kind || "").toLowerCase() === "rank";
  if (rank && item?.group_submit?.race) return rankChallengeCardHtml(item);
  if (status === "closed" && rank) {
    // MCK-154 S1: a closed card is final. No "Submitted — waiting." and
    // no Change button; the stack already shows this group's column.
    const stack = rankGroupRevealHtml(item?.results, item?.group_submit?.team_id);
    if (stack) return stack;
    const own = Array.isArray(item?.group_submit?.submitted_order)
      ? item.group_submit.submitted_order
      : [];
    return rankClosedOwnOrderHtml(rankOptionsFromContent(content), own.map(String));
  }
  if (status === "closed") {
    const rows = Array.isArray(item?.results?.reveal) ? item.results.reveal : [];
    if (!rows.length) return "";
    return `<table class="group-reveal-board">
      <caption>Group answers</caption>
      <thead><tr><th>Group</th><th>Answer</th></tr></thead>
      <tbody>${rows
        .map((row) => {
          const missed = Boolean(row.missed);
          // MCK-155 S3: the server sends ``correct`` only after Close,
          // only with results on, and only on this student's own row.
          const mark =
            row.correct === true
              ? ' <span class="group-reveal-mark is-correct"><span aria-hidden="true">✓</span> Correct</span>'
              : row.correct === false
                ? ' <span class="group-reveal-mark is-incorrect"><span aria-hidden="true">✗</span> Incorrect</span>'
                : "";
          return `<tr class="${missed ? "is-missed" : ""}">
            <th>${escapeText(row.team_name || "Group")}</th>
            <td>${missed ? "" : `${escapeText(row.answer || "")}${mark}`}</td>
          </tr>`;
        })
        .join("")}</tbody>
    </table>`;
  }
  const group = item?.group_submit || {};
  if (rank && String(group.rank_mode || "") === "turns") {
    // MCK-155 PR C: Take turns. The server decides whose turn it is.
    const members = Array.isArray(group.members)
      ? group.members.map((name) => String(name || "").trim()).filter(Boolean)
      : [];
    const strip = [String(group.team_name || "").trim(), ...members].filter(Boolean).join(" · ");
    const itemId = Number(item.id) || 0;
    return liveRankCardHtml(group, {
      options: rankOptionsFromContent(content),
      itemId,
      note: rankFlowNote(itemId, group),
      strip,
      race: false,
    });
  }
  if (rank) {
    const options = rankOptionsFromContent(content);
    const order = Array.isArray(group.order) ? group.order.map((id) => String(id)) : [];
    const members = Array.isArray(group.members)
      ? group.members.map((name) => String(name || "").trim()).filter(Boolean)
      : [];
    const teamName = String(group.team_name || "").trim();
    const strip = [teamName, ...members].filter(Boolean).join(" · ");
    const last = String(group.last_submitter || "").trim();
    const itemId = Number(item.id) || 0;
    const editing = rankEditing.has(itemId);
    const shown = rankEditDisplayOrder({
      editing,
      localDraft: editing && rankLocalDrafts.has(itemId) ? rankLocalDrafts.get(itemId) : null,
      serverOrder: order,
    });
    const body =
      group.phase === "submitted" && !editing
        ? rankWaitingHtml(options, (group.submitted_order || order).map(String), "Change team order")
        : rankInputHtml(options, shown, "group");
    const note = rankFlowNote(itemId, group);
    return `<div class="student-group-card" data-live-action="group" data-rank-shared="1">
      ${strip ? `<p class="student-group-strip">${escapeText(strip)}</p>` : ""}
      ${body}
      ${last ? `<p class="group-submit-last">Last submitter: ${escapeText(last)}</p>` : ""}
      ${note ? `<p class="rank-turn-note" role="status">${escapeText(note)}</p>` : ""}
    </div>`;
  }
  const choices = liveChoiceLabels(content);
  const optionsHtml = Array.isArray(content.options_html) ? content.options_html : [];
  const draft = liveCardDrafts.get(`${Number(item.id)}:group`) || {};
  const choice = draft.choice != null ? String(draft.choice) : String(group.choice || "");
  const flowStep = mcFlowStep(group);
  if (flowStep) {
    // MCK-155 PR C option B: pick alone, then agree; sending locks it.
    // No team label on the question. Students talk to match.
    const itemId = Number(item.id) || 0;
    const pickDraft = liveCardDrafts.get(`${itemId}:group-pick`) || {};
    const body =
      flowStep === "locked"
        ? mcLockedHtml(group)
        : mcMatchHtml(
            {
              ...group,
              my_pick: String(group.my_pick || pickDraft.choice || ""),
            },
            { choices, optionsHtml, itemId }
          );
    const note = rankFlowNote(itemId, group);
    return `<div class="student-group-card" data-live-action="group" data-mc-flow="${escapeText(flowStep)}"
        data-group-submitted="${group.submitted ? "1" : "0"}"
        data-submitted-choice="${escapeText(group.submitted_choice || "")}">
      ${body}
      ${note ? `<p class="rank-turn-note" role="status">${escapeText(note)}</p>` : ""}
    </div>`;
  }
  const phase = groupSubmitPhase(choice, {
    submitted: Boolean(group.submitted),
    submittedChoice: String(group.submitted_choice || ""),
  });
  const last = String(group.last_submitter || "").trim();
  return `<div class="student-group-card" data-live-action="group"
      data-group-submitted="${group.submitted ? "1" : "0"}"
      data-submitted-choice="${escapeText(group.submitted_choice || "")}">
    <p class="student-group-phase" data-group-phase>${groupSubmitPhaseLabel(phase)}</p>
    <div class="student-live-answer-controls" data-live-action="group">
      ${choices
        .map((label, index) => {
          const optionBody = String(optionsHtml[index] || "").trim()
            ? `<span class="live-question-html">${optionsHtml[index]}</span>`
            : escapeText(label);
          return `<button type="button" class="prompt-choice${
            String(label) === choice ? " is-selected" : ""
          }" data-live-choice="${escapeText(label)}">${optionBody}</button>`;
        })
        .join("")}
      <button type="button" class="prompt-submit" data-live-submit="group"${
        phase === "ready" ? "" : " disabled"
      }>Submit for team</button>
    </div>
    ${last ? `<p class="group-submit-last">Last submitter: ${escapeText(last)}</p>` : ""}
    ${rankFlowNote(Number(item.id) || 0, group) ? `<p class="rank-turn-note" role="status">${escapeText(rankFlowNote(Number(item.id) || 0, group))}</p>` : ""}
  </div>`;
}

/**
 * Enable Submit only at Ready. An unchanged submit stays in Waiting.
 * @param {HTMLElement} card
 */

function lifecycleCardClosedForInput(card) {
  if (!(card instanceof HTMLElement)) return false;
  if (liveCardInputsLocked(card)) return true;
  const itemId = Number(card.dataset.liveCardId) || 0;
  const pools = [
    lastStudentPayload?.active_questions,
    lastStudentPayload?.closed_results,
    lastStudentPayload?.live_items,
  ];
  for (const pool of pools) {
    if (!Array.isArray(pool)) continue;
    const row = pool.find((item) => Number(item?.id) === itemId);
    if (row && String(row.status || "") === "closed") return true;
  }
  return false;
}

function syncGroupSubmitGate(card) {
  if (liveCardInputsLocked(card)) {
    const locked = card.querySelector('[data-live-submit="group"]');
    if (locked instanceof HTMLButtonElement) paintSubmitDisabled(locked, false);
    return;
  }
  const shell = card.querySelector(".student-group-card") || card;
  const choice = card.querySelector("[data-live-choice].is-selected");
  const choiceText =
    choice instanceof HTMLButtonElement
      ? choice.getAttribute("data-live-choice") || ""
      : "";
  const phase = groupSubmitPhase(choiceText, {
    submitted: shell.dataset.groupSubmitted === "1",
    submittedChoice: shell.dataset.submittedChoice || "",
  });
  const phaseEl = card.querySelector("[data-group-phase]");
  if (phaseEl) phaseEl.textContent = groupSubmitPhaseLabel(phase);
  const submit = card.querySelector('[data-live-submit="group"]');
  if (submit instanceof HTMLButtonElement) {
    paintSubmitDisabled(submit, submitReadyWithImages(card, phase === "ready"));
  }
}


/**
 * Reconcile Submit after the MCK-569 image gate releases (no gate-local rules).
 * @param {HTMLElement} card
 */
function syncLifecycleSubmitAfterImageGate(card) {
  if (!(card instanceof HTMLElement)) return;
  if (card.querySelector("[data-rank-input]")) {
    syncRankGate(card);
    return;
  }
  if (card.querySelector('[data-live-submit="group"]') || card.querySelector(".student-group-card")) {
    syncGroupSubmitGate(card);
    return;
  }
  syncIndividualLifecycleSubmitGate(card);
}

/**
 * Individual lifecycle Submit: MC, numeric, short answer, Artifact (no gate on disabled).
 * @param {HTMLElement} card
 */
function syncIndividualLifecycleSubmitGate(card) {
  if (!(card instanceof HTMLElement)) return;
  const submit = card.querySelector("[data-live-submit]");
  if (!(submit instanceof HTMLButtonElement)) return;
  if (liveCardInputsLocked(card)) {
    paintSubmitDisabled(submit, false);
    return;
  }
  if (card.querySelector(".qboard-slot")) {
    paintSubmitDisabled(submit, false);
    return;
  }
  const itemId = Number(card.dataset.liveCardId) || 0;
  const pools = [lastStudentPayload?.active_questions, lastStudentPayload?.live_items];
  let item = null;
  for (const pool of pools) {
    if (!Array.isArray(pool)) continue;
    item = pool.find((row) => Number(row?.id) === itemId) || null;
    if (item) break;
  }
  const content = item?.content || item?.prompt?.payload || {};
  let logicReady = false;
  const textarea = card.querySelector("textarea[data-live-text]");
  if (textarea instanceof HTMLTextAreaElement) {
    logicReady = textarea.value.trim() !== "";
  } else {
    const numeric = card.querySelector("[data-live-value]");
    if (numeric instanceof HTMLInputElement) {
      logicReady = numeric.value.trim() !== "";
    } else if (card.querySelector("[data-artifact-kind]")) {
      logicReady = !artifactGroupQLocked(content, lastStudentPayload, item);
    } else {
      logicReady = Boolean(card.querySelector("[data-live-choice].is-selected"));
    }
  }
  paintSubmitDisabled(submit, submitReadyWithImages(card, logicReady));
}

registerLiveSubmitRefreshAfterImageGate(syncLifecycleSubmitAfterImageGate);

/**
 * One-off server lines per item (a 409 conflict on a take-turns pick).
 * Cleared on the next successful write.
 * @type {Map<number, string>}
 */
const groupFlowNotes = new Map();

/** Locally confirmed group_submit rows that beat an older /state. */
/** @type {Map<number, any>} */
const groupSubmitFloors = new Map();

/**
 * Remember a submit this phone will not roll back on a stale resync.
 * @param {number} itemId
 * @param {any} groupSubmit
 */
function rememberGroupSubmitFloor(itemId, groupSubmit) {
  const id = Number(itemId) || 0;
  if (!id || !groupSubmit || typeof groupSubmit !== "object") return;
  if (!groupSubmit.submitted && !groupSubmit.locked) return;
  const prev = groupSubmitFloors.get(id);
  groupSubmitFloors.set(id, mergeGroupSubmitState(prev, groupSubmit));
}

/**
 * Merge one lifecycle row's group_submit against this phone's floor.
 * @param {any} row
 * @returns {any}
 */
function applyGroupSubmitFloorToRow(row) {
  if (!row || typeof row !== "object") return row;
  const id = Number(row.id) || 0;
  const incoming = row.group_submit;
  if (!id || !incoming) return row;
  const merged = mergeGroupSubmitState(groupSubmitFloors.get(id), incoming);
  if (merged === incoming) return row;
  return { ...row, group_submit: merged };
}

/**
 * Apply group_submit floors across every lifecycle pool on a payload.
 * @param {any} payload
 * @returns {any}
 */
function applyGroupSubmitFloors(payload) {
  if (!payload || typeof payload !== "object") return payload;
  let touched = false;
  const touch = (rows) => {
    if (!Array.isArray(rows)) return rows;
    let poolTouched = false;
    const next = rows.map((row) => {
      const patched = applyGroupSubmitFloorToRow(row);
      if (patched !== row) poolTouched = true;
      return patched;
    });
    if (poolTouched) touched = true;
    return poolTouched ? next : rows;
  };
  const active = touch(payload.active_questions);
  const closed = touch(payload.closed_results);
  const live = touch(payload.live_items);
  if (!touched) return payload;
  return { ...payload, active_questions: active, closed_results: closed, live_items: live };
}

/**
 * MCK-155 PR C: POST a pick / turn and repaint from the returned card.
 * A 409 carries the fresh card and a calm line; it is not an error toast.
 * @param {HTMLElement} card
 * @param {string} path ``group-pick`` or ``rank-turn``
 * @param {Record<string, unknown>} body
 */
async function postGroupFlow(card, path, body) {
  const itemId = Number(card.dataset.liveCardId) || 0;
  if (!itemId) return;
  groupTapsInFlight.add(itemId);
  // MCK-184: whatever happens below (lost reply, bad JSON, a paint that
  // throws), this phone must not keep the greyed-out buttons. The finally
  // repaints from what we have and asks the server once for the truth.
  // A 409 that already carries the card is fresh, so that path skips the
  // extra /state.
  let skipResync = false;
  try {
    let res = null;
    let data = {};
    try {
      res = await fetch(
        `/api/student/live-items/${itemId}/${path}`,
        visitFetchInit({
          method: "POST",
          headers: { "Content-Type": "application/json" },
          credentials: "same-origin",
          body: JSON.stringify(body),
        })
      );
      data = await res.json().catch(() => ({}));
    } catch (_err) {
      res = null;
    }
    if (data.group_submit && lastStudentPayload) {
      for (const pool of [lastStudentPayload.active_questions, lastStudentPayload.live_items]) {
        if (!Array.isArray(pool)) continue;
        const row = pool.find((row) => Number(row.id) === itemId);
        // MCK-184: a slow reply must not repaint over a newer turn.
        if (row) {
          row.group_submit = mergeGroupSubmitState(row.group_submit, data.group_submit);
          rememberGroupSubmitFloor(itemId, row.group_submit);
        }
      }
    }
    // MCK-627: the reply is the team card at ``group_rev``. When its stamp
    // part swaps in, the tap needs no /state to heal.
    const replyRev = Number(data.group_rev) || 0;
    if (replyRev) {
      groupRevs.set(itemId, Math.max(groupRevs.get(itemId) || 0, replyRev));
      if (!data.stamp_group || stampChain.swap("g", data.stamp_group) !== "gap") {
        skipResync = true;
        pushCounts.applied("group_tap_reply");
      } else {
        pushCounts.fallback("group_tap_reply", "chain_gap");
      }
    }
    const lockedNow = Boolean(
      data.locked || data.group_submit?.race?.locked || data.group_submit?.submitted
    );
    if ((res && res.ok && data.ok !== false) || lockedNow) {
      groupFlowNotes.delete(itemId);
      if (res && res.ok) liveCardDrafts.delete(`${itemId}:group-pick`);
    } else if (groupFlowReplySkipsResync(res && res.status, data)) {
      const message = String(data.error || "");
      if (message !== RANK_ORDER_CHANGED_NOTE || !lockedNow) {
        groupFlowNotes.set(itemId, message);
      }
      skipResync = true;
    } else {
      groupFlowNotes.set(itemId, draftFailureNote(res ? res.status : 0, data.error));
    }
  } finally {
    groupTapsInFlight.delete(itemId);
    const held = groupBuffered.get(itemId);
    groupBuffered.delete(itemId);
    try {
      if (lastStudentPayload) paintLifecycleQuestionStack(lastStudentPayload);
    } finally {
      reenableTurnButtons(itemId);
      if (!skipResync) queueGroupFlowResync();
      // A teammate's newer card that landed while this tap was out.
      if (held) applyGroupStatePush(held);
    }
  }
}

/**
 * MCK-184: the card for ``itemId`` was not rebuilt (the paint threw or
 * was skipped), so the block the tap greyed out is still on screen. Give
 * its buttons back; the server still decides whose turn it is and
 * answers an out-of-turn tap with a 409 and the fresh card.
 * @param {number} itemId
 */
function reenableTurnButtons(itemId) {
  document
    .querySelectorAll(`[data-live-card-id="${Number(itemId) || 0}"] [data-rank-turns][data-turn-pending]`)
    .forEach((block) => {
      if (!(block instanceof HTMLElement)) return;
      delete block.dataset.turnPending;
      block.querySelectorAll("[data-rank-turn], [data-rank-turn-undo], [data-rank-check]").forEach((button) => {
        if (button instanceof HTMLButtonElement) button.disabled = false;
      });
    });
}

let groupFlowResyncTimer = 0;

/**
 * MCK-184: one cheap re-sync after a pick, turn or Undo. The next
 * /state rebuilds (no "unchanged" against a stamp newer than what this
 * phone painted), so the card heals from server state even when the
 * reply was lost. Coalesced: a burst of taps sends one /state.
 */
function queueGroupFlowResync() {
  lastPollStamp = "";
  lastTallyTouch = "";
  if (groupFlowResyncTimer) window.clearTimeout(groupFlowResyncTimer);
  groupFlowResyncTimer = window.setTimeout(() => {
    groupFlowResyncTimer = 0;
    void tick();
  }, 1200);
}

/** @type {Map<number, number>} */
const groupDraftTimers = new Map();

/**
 * Persist the shared draft without a submit acknowledgement.
 * @param {HTMLElement} card
 */
async function postGroupDraft(card) {
  const itemId = Number(card.dataset.liveCardId) || 0;
  if (!itemId) return;
  const selected = card.querySelector("[data-live-choice].is-selected");
  let res = null;
  let data = {};
  try {
    res = await fetch(
      `/api/student/live-items/${itemId}/group-draft`,
      visitFetchInit({
        method: "POST",
        headers: { "Content-Type": "application/json" },
        credentials: "same-origin",
        body: JSON.stringify({
          choice: selected instanceof HTMLButtonElement ? selected.getAttribute("data-live-choice") || "" : "",
        }),
      })
    );
    data = await res.json().catch(() => ({}));
  } catch (_err) {
    res = null;
  }
  if (!res || !res.ok) {
    groupFlowNotes.set(itemId, draftFailureNote(res ? res.status : 0, data.error));
    try {
      if (lastStudentPayload) paintLifecycleQuestionStack(lastStudentPayload);
    } catch (_paint) {
      /* the next /state repaints the card */
    }
    queueGroupFlowResync();
    return;
  }
  groupFlowNotes.delete(itemId);
}

/**
 * Debounce shared-draft writes while the team is still editing.
 * @param {HTMLElement} card
 */
function queueGroupDraft(card) {
  const itemId = Number(card.dataset.liveCardId) || 0;
  const prev = groupDraftTimers.get(itemId);
  if (prev) window.clearTimeout(prev);
  groupDraftTimers.set(
    itemId,
    window.setTimeout(() => {
      void postGroupDraft(card);
    }, 250)
  );
}

/**
 * MCK-184: swap a lifted (floating) card for freshly rendered markup while
 * keeping its place, size and home on the stack.
 * @param {HTMLElement} card Current floating card.
 * @param {string} html One ``<article class="student-live-card">``.
 * @returns {HTMLElement} The card now in the DOM.
 */
function refreshFloatingCard(card, html) {
  const tpl = document.createElement("template");
  tpl.innerHTML = String(html || "").trim();
  const fresh = tpl.content.firstElementChild;
  if (!(fresh instanceof HTMLElement)) return card;
  fresh.classList.add("is-floating");
  fresh.style.cssText = card.style.cssText;
  fresh.hidden = card.hidden;
  const home = paneHomes.get(card);
  if (home) paneHomes.set(fresh, home);
  // The old node's listeners (window resize -> reset) must not put it back.
  paneHomes.delete(card);
  card.replaceWith(fresh);
  return fresh;
}

/**
 * Catalogue id shared by a slide item and a catch-up pin of that question.
 * Hyphens and underscores match. A positional key peels to the item id.
 * @param {any} item
 * @returns {string}
 */
function catalogueItemAlias(item) {
  const content = item?.content && typeof item.content === "object" ? item.content : {};
  const promptBody = item?.prompt?.payload && typeof item.prompt.payload === "object" ? item.prompt.payload : {};
  const raw = String(
    item?.item_id || content.item_id || content.id || promptBody.item_id || promptBody.pack || ""
  ).trim();
  const parts = raw.split(":");
  const token = parts.length >= 4 && /^\d+$/.test(parts[1]) ? parts.slice(3).join(":") : raw;
  return token.toLowerCase().replaceAll("-", "_");
}

/**
 * True for Meet, Teams Spark, and the other rides that keep two cards.
 * @param {string} alias
 * @returns {boolean}
 */
function engineRideAlias(alias) {
  return (
    alias === "minds_on" ||
    alias === "teams_spark" ||
    alias === "meet_team" ||
    alias === "meet_a" ||
    alias === "meet_b" ||
    alias === "meet_c" ||
    alias === "team_challenge"
  );
}

/**
 * True when two cards are the same catalogue question.
 * Engine rides stay separate. A shared prompt id also matches.
 * @param {any} item
 * @param {number} promptId
 * @param {string} alias
 * @returns {boolean}
 */
function sameCatalogueQuestion(item, promptId, alias) {
  const itemAlias = catalogueItemAlias(item);
  if (engineRideAlias(itemAlias) || engineRideAlias(alias)) return false;
  if (promptId && Number(item?.prompt?.id || item?.id) === promptId) return true;
  return Boolean(alias) && itemAlias === alias;
}

/**
 * Short type name for the minimized bar.
 * @param {unknown} kind Question type token.
 * @returns {string}
 */
function questionKindLabel(kind) {
  const token = String(kind || "").toLowerCase();
  if (token === "mc" || token === "multiple_choice") return "Multiple choice";
  if (token === "numeric") return "Numeric";
  if (token === "poll" || token === "share") return "Poll";
  if (token === "rank") return "Rank";
  if (token === "team_draw") return "Draw";
  return "Question";
}

/**
 * One slim bar: push-order label, question type, and title.
 * Tapping it reopens the card.
 * @param {any} item Lifecycle question.
 * @param {string} qLabel Q1, Q2, … from session push order.
 * @returns {string}
 */
function minimizedBarHtml(item, qLabel) {
  const content = item?.content || item?.prompt?.payload || {};
  const kind = questionKindLabel(content.type || item?.prompt?.kind || "");
  const mark = qLabel ? `${qLabel} · ${kind}` : kind;
  const title = String(content.text || content.prompt || content.question || "Question").trim() || "Question";
  return `<button type="button" class="student-minimized-bar" data-restore-minimized="${escapeText(item?.id || "")}" data-q-label="${escapeText(qLabel || "")}">
    <span class="student-minimized-kind">${escapeText(mark)}</span>
    <span class="student-minimized-title">${escapeText(title)}</span>
  </button>`;
}

/**
 * Park teacher-minimized questions in the side panel (chrome-top dock).
 * @param {any[]} items Questions the teacher minimized.
 * @param {any[]} [sessionItems] Every pushed question, used for Q numbers.
 */
function paintStudentMinimizedBars(items, sessionItems) {
  const host = document.getElementById("student-minimized-host");
  if (!host) return;
  if (studentCelebrateOnly(lastStudentPayload)) {
    host.hidden = true;
    host.innerHTML = "";
    return;
  }
  const session = Array.isArray(sessionItems) ? sessionItems : items;
  const rows = (Array.isArray(items) ? items : []).slice().sort(compareQuestionPushOrder);
  host.hidden = rows.length === 0;
  host.innerHTML = rows
    .map((item) => minimizedBarHtml(item, questionPushLabel(item, session)))
    .join("");
}

/**
 * True when this student is typing or drawing, so a new question must not scroll them.
 * @returns {boolean}
 */
function studentIsComposing() {
  if (document.querySelector(".canvas-text-editor:not([hidden]), .wb-equation-editor:not([hidden]), canvas.student-canvas.is-stroke-down")) {
    return true;
  }
  const active = document.activeElement;
  if (!(active instanceof HTMLElement)) return false;
  if (!active.closest("#live-question-stack, #canvas-pane, .qboard-slot")) return false;
  return active.matches("textarea, input");
}

/**
 * Show or hide the pill and move the panel only when the student is free.
 * @param {{keepScroll: boolean, showPill: boolean, targetId: string, scrollTop: number}} plan
 * @param {string[]} nextIds Cards now on the panel.
 */
function applyNewQuestionScroll(plan, nextIds) {
  const body = liveQuestionStackBody;
  if (!(body instanceof HTMLElement)) return;
  if (plan.showPill && plan.targetId) pendingNewQuestionId = plan.targetId;
  if (!plan.showPill && plan.targetId && !plan.keepScroll) pendingNewQuestionId = "";
  if (pendingNewQuestionId && !nextIds.includes(pendingNewQuestionId)) pendingNewQuestionId = "";
  if (plan.keepScroll) body.scrollTop = plan.scrollTop;
  else if (plan.targetId) {
    const card = body.querySelector(`[data-live-card-id="${CSS.escape(plan.targetId)}"]`);
    if (card instanceof HTMLElement && typeof card.scrollIntoView === "function") {
      card.scrollIntoView({ block: "nearest" });
    }
  }
  if (newQuestionPill instanceof HTMLButtonElement) {
    newQuestionPill.hidden = !pendingNewQuestionId;
    newQuestionPill.dataset.targetId = pendingNewQuestionId;
  }
}

if (newQuestionPill instanceof HTMLButtonElement) {
  newQuestionPill.addEventListener("click", () => {
    const id = newQuestionPill.dataset.targetId || "";
    const card = id
      ? liveQuestionStackBody?.querySelector(`[data-live-card-id="${CSS.escape(id)}"]`)
      : null;
    if (card instanceof HTMLElement && typeof card.scrollIntoView === "function") {
      card.scrollIntoView({ block: "start" });
    }
    pendingNewQuestionId = "";
    newQuestionPill.hidden = true;
  });
}

let pendingLifecycleStackPayload = null;
/** MCK-639: card HTML of the last stack paint. */
let lastLifecycleStackHtml = null;
let lifecycleStackPaintHoldGen = 0;
let lifecycleStackPaintArmed = false;
let lifecycleStackHeldAnchorKey = "";

/**
 * True while a student finger or pointer is mid-stroke on a board.
 * @returns {boolean}
 */

// MCK-639: paint the held stack once the whiteboard text box closes.
document.addEventListener(
  "focusout",
  (event) => {
    const target = event.target;
    if (!(target instanceof HTMLElement)) return;
    if (!target.matches(".canvas-text-editor, .wb-equation-editor")) return;
    window.setTimeout(() => {
      if (studentBoardTextIsOpen() || studentBoardStrokeIsDown()) return;
      const pending = pendingLifecycleStackPayload;
      if (pending == null) return;
      pendingLifecycleStackPayload = null;
      paintLifecycleQuestionStack(pending);
    }, 0);
  },
  true
);

function studentBoardTextIsOpen() {
  return Boolean(
    document.querySelector(".canvas-text-editor:not([hidden]), .wb-equation-editor:not([hidden])")
  );
}

function studentBoardStrokeIsDown() {
  return Boolean(document.querySelector("canvas.student-canvas.is-stroke-down"));
}

/**
 * Card to keep still across a stack rebuild (MCK-533).
 * @param {HTMLElement} body
 * @returns {HTMLElement|null}
 */
function lifecycleStackAnchorCard(body) {
  if (!(body instanceof HTMLElement)) return null;
  const cards = [...body.querySelectorAll(":scope > .student-live-card")];
  if (lifecycleStackHeldAnchorKey) {
    const held = cards.find(
      (card) => card.getAttribute("data-live-card-key") === lifecycleStackHeldAnchorKey
    );
    if (held) return held;
  }
  const stroke = cards.find((card) =>
    card.querySelector("canvas.student-canvas.is-stroke-down")
  );
  if (stroke) return stroke;
  const active = document.activeElement;
  if (active instanceof HTMLElement) {
    const focused = active.closest(".student-live-card");
    if (focused instanceof HTMLElement && cards.includes(focused)) return focused;
  }
  const view = body.getBoundingClientRect();
  return (
    cards.find((card) => {
      const box = card.getBoundingClientRect();
      return box.bottom > view.top && box.top < view.bottom;
    }) ||
    cards[0] ||
    null
  );
}

/**
 * Run a held stack paint once, after the in-progress stroke ends.
 */
function armHeldLifecycleStackPaint() {
  if (lifecycleStackPaintArmed) return;
  lifecycleStackPaintArmed = true;
  const gen = ++lifecycleStackPaintHoldGen;
  const release = () => {
    if (gen !== lifecycleStackPaintHoldGen) return;
    lifecycleStackPaintArmed = false;
    lifecycleStackPaintHoldGen += 1;
    for (const name of ["pointerup", "pointercancel", "mouseup", "lostpointercapture"]) {
      document.removeEventListener(name, release, true);
      window.removeEventListener(name, release, true);
    }
    queueMicrotask(() => {
      const pending = pendingLifecycleStackPayload;
      pendingLifecycleStackPayload = null;
      if (pending != null) paintLifecycleQuestionStack(pending);
    });
  };
  for (const name of ["pointerup", "pointercancel", "mouseup", "lostpointercapture"]) {
    document.addEventListener(name, release, true);
    window.addEventListener(name, release, true);
  }
}

/**
 * Live run key used to scope the answered-list open state.
 * @param {any} payload
 * @returns {string}
 */
function answeredListRunKey(payload) {
  return String(payload?.live_run_key || "").trim();
}

/**
 * First tappable control on a restored question card.
 * @param {HTMLElement} card
 * @returns {HTMLElement|null}
 */
function firstQuestionControl(card) {
  if (!(card instanceof HTMLElement)) return null;
  const node = card.querySelector(
    "button:not([disabled]), input:not([disabled]), textarea:not([disabled]), select:not([disabled]), [tabindex]:not([tabindex='-1'])"
  );
  return node instanceof HTMLElement ? node : card;
}

/**
 * Animate a leaving card toward the score-card row and pulse the count.
 * prefers-reduced-motion keeps only the 1s count pulse.
 * @param {Element|null} fromEl
 */
function cueAnsweredMinimize(fromEl) {
  const count = answeredToggle?.querySelector(".answered-toggle-count");
  if (count instanceof HTMLElement) {
    count.classList.remove("is-pulse");
    void count.offsetWidth;
    count.classList.add("is-pulse");
    window.setTimeout(() => count.classList.remove("is-pulse"), 1100);
  }
  const reduce = Boolean(window.matchMedia?.("(prefers-reduced-motion: reduce)")?.matches);
  const dest = answeredToggle instanceof HTMLElement ? answeredToggle : null;
  if (reduce || !(fromEl instanceof HTMLElement) || !dest) return;
  const from = fromEl.getBoundingClientRect();
  const to = dest.getBoundingClientRect();
  if (!from.width || !to.width) return;
  const ghost = fromEl.cloneNode(true);
  if (!(ghost instanceof HTMLElement)) return;
  ghost.classList.add("answered-minimize-fly");
  ghost.style.left = `${from.left}px`;
  ghost.style.top = `${from.top}px`;
  ghost.style.width = `${from.width}px`;
  ghost.style.height = `${from.height}px`;
  ghost.style.margin = "0";
  document.body.appendChild(ghost);
  const dx = to.left + to.width / 2 - (from.left + from.width / 2);
  const dy = to.top + to.height / 2 - (from.top + from.height / 2);
  const sx = Math.max(0.12, Math.min(1, to.width / from.width));
  const sy = Math.max(0.12, Math.min(1, to.height / from.height));
  window.requestAnimationFrame(() => {
    ghost.style.transform = `translate(${dx}px, ${dy}px) scale(${sx}, ${sy})`;
    ghost.style.opacity = "0";
  });
  window.setTimeout(() => ghost.remove(), 500);
}

const ANSWERED_GROUP_ICON =
  '<svg class="answered-list-group" viewBox="0 0 16 16" aria-hidden="true"><path fill="currentColor" d="M5 7a2.2 2.2 0 1 0 0-4.4A2.2 2.2 0 0 0 5 7zm6 0a2.2 2.2 0 1 0 0-4.4A2.2 2.2 0 0 0 11 7zM5 8.2c-1.9 0-3.5 1.1-3.5 2.5V12h7v-1.3c0-1.4-1.6-2.5-3.5-2.5zm6 .4c-.3 0-.7 0-1 .1.8.5 1.3 1.2 1.3 2V12H15v-1c0-1.2-1.5-2.3-4-2.4z"/></svg>';

/**
 * Ensure toggle / list listeners exist once.
 */
function ensureAnsweredStackUi() {
  if (answeredStackUiReady) return;
  answeredStackUiReady = true;
  answeredToggle?.addEventListener("click", () => {
    if (!(answeredToggle instanceof HTMLButtonElement)) return;
    const open = answeredToggle.getAttribute("aria-expanded") !== "true";
    writeAnsweredStackExpanded(open, answeredListRunKey(lastStudentPayload));
    if (lastStudentPayload) {
      paintLifecycleQuestionStack(lastStudentPayload);
    } else {
      paintAnsweredStackChrome(answeredStackLastItems || [], [], lastStudentPayload || {});
    }
    if (open) answeredToggle.focus();
  });
  answeredList?.addEventListener("click", (event) => {
    const row = event.target instanceof Element ? event.target.closest("[data-answered-id]") : null;
    if (!(row instanceof HTMLElement)) return;
    const action = event.target instanceof Element
      ? event.target.closest("[data-answered-action]")
      : null;
    if (!(action instanceof HTMLElement)) return;
    const id = row.getAttribute("data-answered-id") || "";
    const kind = action.getAttribute("data-answered-action") || "";
    if (kind === "restore") {
      if (id) {
        studentReopenedMinimized.add(id);
        const dockToken = [...dockedLiveCardKeys].find(
          (token) => dockedQuestionLiveId(token) === (Number(id) || 0)
        );
        if (dockToken) dockedLiveCardKeys.delete(dockToken);
        writeDockedQuestionKeys(lastStudentPayload);
      }
      writeAnsweredStackExpanded(false, answeredListRunKey(lastStudentPayload));
      answeredStackExpandedRowId = "";
      if (lastStudentPayload) paintLifecycleQuestionStack(lastStudentPayload);
      window.requestAnimationFrame(() => {
        const card = liveQuestionStackBody?.querySelector(
          `[data-live-card-id="${CSS.escape(id)}"]`
        );
        firstQuestionControl(card instanceof HTMLElement ? card : null)?.focus?.();
      });
      return;
    }
    answeredStackExpandedRowId = answeredStackExpandedRowId === id ? "" : id;
    if (lastStudentPayload) {
      paintLifecycleQuestionStack(lastStudentPayload);
    } else {
      paintAnsweredStackChrome(answeredStackLastItems || [], [], lastStudentPayload || {});
    }
  });
  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape") return;
    if (!(answeredToggle instanceof HTMLButtonElement)) return;
    if (answeredToggle.getAttribute("aria-expanded") !== "true") return;
    writeAnsweredStackExpanded(false, answeredListRunKey(lastStudentPayload));
    if (lastStudentPayload) paintLifecycleQuestionStack(lastStudentPayload);
    else paintAnsweredStackChrome(answeredStackLastItems || [], [], lastStudentPayload || {});
    answeredToggle.focus();
  });
}

/**
 * Paint the answered-questions row and list on the score card (MCK-609).
 * @param {any[]} stackItems Rows behind the toggle.
 * @param {any[]} sessionAll Full push-order session, used for Q numbers.
 * @param {any} payload Live student snapshot.
 */
function paintAnsweredStackChrome(stackItems, sessionAll, payload) {
  ensureAnsweredStackUi();
  if (!(answeredStackHost instanceof HTMLElement) || !(answeredToggle instanceof HTMLButtonElement)) {
    return;
  }
  const runKey = answeredListRunKey(payload);
  if (studentCelebrateOnly(payload)) {
    writeAnsweredStackExpanded(false, runKey);
    answeredStackExpandedRowId = "";
    answeredStackHost.hidden = true;
    answeredToggle.hidden = true;
    if (answeredList instanceof HTMLElement) {
      answeredList.hidden = true;
      answeredList.innerHTML = "";
    }
    answeredStackLastItems = null;
    return;
  }
  const items = Array.isArray(stackItems) ? stackItems : [];
  const session = Array.isArray(sessionAll) && sessionAll.length ? sessionAll : items;
  const hasAnswered = hasStoredIndividualAnswer;
  const models = items.map((item) => {
    const label = questionPushLabel(item, session);
    const n = Number(String(label || "").replace(/^Q/i, "")) || 0;
    return { item, row: toAnsweredListRow(item, n, hasAnswered) };
  });
  const ordered = sortAnsweredListRows(models.map((entry) => entry.row));
  const byId = new Map(models.map((entry) => [String(entry.row.id), entry]));
  answeredStackLastItems = ordered
    .map((row) => byId.get(String(row.id))?.item)
    .filter(Boolean);
  const count = ordered.length;
  const openCount = stillOpenCount(ordered);
  answeredStackHost.hidden = count === 0;
  answeredToggle.hidden = count === 0;
  if (!count) {
    if (answeredList instanceof HTMLElement) {
      answeredList.hidden = true;
      answeredList.innerHTML = "";
    }
    answeredToggle.setAttribute("aria-expanded", "false");
    answeredStackExpandedRowId = "";
    return;
  }
  const expanded = readAnsweredStackExpanded(runKey);
  answeredToggle.setAttribute("aria-expanded", expanded ? "true" : "false");
  answeredToggle.setAttribute("aria-label", answeredStackAriaLabel(count, expanded, openCount));
  const stillOpenLine = openCount
    ? `<span class="answered-open"><span class="answered-open-dot" aria-hidden="true"></span>${escapeText(
        ANSWERED_COPY.stillOpenLine(openCount)
      )}</span>`
    : "";
  const approved = approvedFormativeCount(answeredStackLastItems);
  const newFeedback = answeredStackApprovedSeen >= 0 && approved > answeredStackApprovedSeen;
  answeredStackApprovedSeen = approved;
  answeredToggle.innerHTML = `<span class="answered-toggle-copy"><span class="answered-toggle-label">${escapeText(
    ANSWERED_COPY.rowLabel
  )}</span>${stillOpenLine}</span><span class="answered-toggle-meta"><span class="answered-toggle-count${
    newFeedback ? " is-pulse" : ""
  }">${count}</span><span class="answered-toggle-chevron" aria-hidden="true">▾</span></span>`;
  if (!(answeredList instanceof HTMLElement)) return;
  if (!expanded) {
    answeredList.hidden = true;
    answeredList.innerHTML = "";
    answeredStackExpandedRowId = "";
    return;
  }
  answeredList.hidden = false;
  answeredList.innerHTML = ordered
    .map((row) => {
      const expandedRow = String(row.id) === answeredStackExpandedRowId && row.status !== "open";
      const action = row.status === "open" ? "restore" : "expand";
      const item = byId.get(String(row.id))?.item;
      return `<li class="answered-list-item is-${escapeText(row.status)}${
        expandedRow ? " is-expanded" : ""
      }" data-answered-id="${escapeText(row.id)}" data-answered-status="${escapeText(row.status)}">
        <button type="button" class="answered-list-row" data-answered-action="${action}">
          <span class="answered-list-title">${escapeText(answeredRowTitle(row))}</span>
          ${row.isGroup ? ANSWERED_GROUP_ICON : ""}
          ${formativeRowTag(item)}
          <span class="answered-list-chip">${escapeText(answeredRowChip(row))}</span>
        </button>
        <div class="answered-list-body"${expandedRow ? "" : " hidden"}></div>
      </li>`;
    })
    .join("");
  if (answeredStackCardRenderer && answeredStackExpandedRowId) {
    const item = byId.get(String(answeredStackExpandedRowId))?.item;
    const row = answeredList.querySelector(
      `[data-answered-id="${CSS.escape(answeredStackExpandedRowId)}"]`
    );
    const body = row instanceof HTMLElement ? row.querySelector(".answered-list-body") : null;
    if (item && body instanceof HTMLElement) {
      body.hidden = false;
      body.innerHTML = answeredStackCardRenderer(item, session);
      void renderLiveQuestionMath(body);
      mountStudentQuestionBoards();
    }
  }
}

/**
 * MCK-627 M3: a repaint (a resync, a pushed card) keeps the field the
 * student is typing in focused, with the caret where it was.
 * @param {any} payload
 */
function paintLifecycleQuestionStack(payload) {
  const active = document.activeElement;
  const card = active instanceof HTMLElement ? active.closest(".student-live-card") : null;
  const keep =
    card instanceof HTMLElement && (active instanceof HTMLInputElement || active instanceof HTMLTextAreaElement)
      ? {
          id: card.getAttribute("data-live-card-id") || "",
          index: [...card.querySelectorAll("input, textarea")].indexOf(active),
          start: safeSelection(active, "selectionStart"),
          end: safeSelection(active, "selectionEnd"),
        }
      : null;
  paintLifecycleQuestionStackBody(payload);
  if (!keep || !keep.id || keep.index < 0 || document.activeElement === active) return;
  const next = document.querySelector(`.student-live-card[data-live-card-id="${CSS.escape(keep.id)}"]`);
  const field = next ? next.querySelectorAll("input, textarea")[keep.index] : null;
  if (!(field instanceof HTMLInputElement || field instanceof HTMLTextAreaElement) || field.disabled) return;
  field.focus({ preventScroll: true });
  if (keep.start != null && keep.end != null) {
    try {
      field.setSelectionRange(keep.start, keep.end);
    } catch (_err) {
      // number inputs do not take a selection
    }
  }
}

/**
 * Read a selection offset; number inputs throw.
 * @param {HTMLInputElement | HTMLTextAreaElement} field
 * @param {"selectionStart" | "selectionEnd"} key
 * @returns {number | null}
 */
function safeSelection(field, key) {
  try {
    return field[key];
  } catch (_err) {
    return null;
  }
}

function paintLifecycleQuestionStackBody(payload) {
  if (!liveQuestionStack) return;
  if (studentCelebrateOnly(payload)) {
    liveQuestionStack.hidden = true;
    paintAnsweredStackChrome([], [], payload);
    return;
  }
  // MCK-533: do not rebuild under a stroke; one paint of the latest
  // payload runs after pointerup / pointercancel.
  // MCK-639: an open whiteboard text box is held the same way as a stroke.
  // A stack rebuild detaches the board, which blurs the text box, and blur
  // commits and closes it. One paint of the latest payload runs when it closes.
  if (studentBoardStrokeIsDown() || studentBoardTextIsOpen()) {
    pendingLifecycleStackPayload = payload;
    const strokeCard = document
      .querySelector("canvas.student-canvas.is-stroke-down")
      ?.closest(".student-live-card");
    if (strokeCard instanceof HTMLElement) {
      lifecycleStackHeldAnchorKey =
        strokeCard.getAttribute("data-live-card-key") || lifecycleStackHeldAnchorKey;
    }
    armHeldLifecycleStackPaint();
    return;
  }
  if (lifecycleStackPaintArmed) {
    lifecycleStackPaintHoldGen += 1;
    lifecycleStackPaintArmed = false;
    pendingLifecycleStackPayload = null;
  }
  hydrateServerSavedAnswers(payload);
  hydrateUnsentDrafts();
  const grabbedCard = [...activePaneDrags].find((el) =>
    el instanceof HTMLElement && el.classList.contains("student-live-card")
  );
  if (grabbedCard) {
    liveQuestionStack.hidden = false;
    return;
  }
  let active = Array.isArray(payload?.active_questions)
    ? payload.active_questions
    : [];
  const closed = Array.isArray(payload?.closed_results)
    ? payload.closed_results
    : [];
  const saved = Array.isArray(payload?.saved_cards) ? payload.saved_cards : [];
  const legacy = promptAsLifecycleItem(payload);
  const welcomeOn = hasGameShowWelcome(payload);
  const legacyPromptId = Number(legacy?.prompt?.id) || 0;
  const legacyAlias = catalogueItemAlias(legacy);
  if (
    legacy &&
    !unpublishedTeamsSparkPrompt(payload) &&
    (welcomeOn || !active.length) &&
    ![...active, ...closed, ...saved].some((item) =>
      sameCatalogueQuestion(item, legacyPromptId, legacyAlias)
    )
  ) {
    active = [legacy, ...active];
  }
  const seenCardIds = new Set();
  const seenQuestionAliases = new Set();
  const all = [...active, ...closed, ...saved].filter((item) => {
    const cardId = Number(item?.id) || 0;
    if (cardId && seenCardIds.has(cardId)) return false;
    if (cardId) seenCardIds.add(cardId);
    const kind = String(
      item?.content?.item_type || item?.item_type || item?.kind || ""
    ).toLowerCase();
    if (["media", "whiteboard", "slides"].includes(kind)) return false;
    const alias = catalogueItemAlias(item);
    if (alias && !engineRideAlias(alias)) {
      if (seenQuestionAliases.has(alias)) return false;
      seenQuestionAliases.add(alias);
    }
    return true;
  }).sort(compareQuestionPushOrder);
  restoreDockedQuestions(payload, all);
  const sessionCardIds = all.map((item) => String(item?.id || "")).filter(Boolean);
  if (shouldAutoCollapseAnsweredList(answeredStackSeenIds, sessionCardIds)) {
    writeAnsweredStackExpanded(false, answeredListRunKey(payload));
  }
  answeredStackSeenIds = sessionCardIds;
  const visible = all.filter((item) => !dockedLiveCardKeys.has(liveCardDockKey(item)));
  const dockedQuestions = all.filter((item) => dockedLiveCardKeys.has(liveCardDockKey(item)));
  const openCards = [];
  const minimizedCards = [];
  for (const item of visible) {
    const id = String(item?.id || "");
    if (item?.students_minimized && id && !studentReopenedMinimized.has(id)) {
      minimizedCards.push(item);
    }
    // Include minimized cards so partition can tuck them behind the list.
    openCards.push(item);
  }
  const anchorCard = lifecycleStackAnchorCard(liveQuestionStackBody);
  const anchorKey =
    anchorCard instanceof HTMLElement
      ? anchorCard.getAttribute("data-live-card-key") || ""
      : "";
  const anchorCanvas =
    anchorCard instanceof HTMLElement
      ? anchorCard.querySelector("canvas.student-canvas")
      : null;
  const anchorTop =
    anchorCanvas instanceof HTMLElement
      ? anchorCanvas.getBoundingClientRect().top
      : anchorCard instanceof HTMLElement
        ? anchorCard.getBoundingClientRect().top
        : null;
  const floatingCards = new Map();
  document.querySelectorAll(".student-live-card.is-floating").forEach((card) => {
    const key = card instanceof HTMLElement ? card.dataset.liveCardKey || "" : "";
    if (key) floatingCards.set(key, card);
  });
  const visibleKeys = new Set(openCards.map((item) => liveCardDockKey(item)));
  floatingCards.forEach((card, key) => {
    if (!visibleKeys.has(key) && !paneIsBeingGrabbed(card)) {
      card.remove();
      floatingCards.delete(key);
    }
  });
  const visibleOpen = openCards.filter((item) => !floatingCards.has(liveCardDockKey(item)));
  const focusId = newestOpenQuestionId(visibleOpen);
  const liveBoardOpen = visibleOpen.some((item) => {
    const content = item?.content || item?.prompt?.payload || {};
    return (
      questionBoardMode(content) && String(item?.status || "") !== "closed"
    );
  });
  const stackSplit = partitionAnsweredStack(
    visibleOpen,
    focusId,
    hasStoredIndividualAnswer,
    studentReopenedMinimized
  );
  const finalized = finalizeAnsweredStack(stackSplit, {
    liveBoardOpen,
    visibleOpen,
    focusId,
    hasAnswered: hasStoredIndividualAnswer,
    reopenedMinimized: studentReopenedMinimized,
    keepOnScreen: (item) => {
      const content = item?.content || item?.prompt?.payload || {};
      const status = String(item?.status || "");
      if (status !== "closed") return false;
      const id = String(item?.id || "");
      const minimized =
        Boolean(item?.students_minimized) && !studentReopenedMinimized.has(id);
      if (minimized) return false;
      // Closed boards keep their ink on screen. A just-closed card that
      // was already up stays up and inert (MCK-615) until the student
      // minimizes it or a new open question arrives.
      if (questionBoardMode(content)) return true;
      return answeredStackPrevOnScreenIds.includes(id);
    },
  });
  let stackForPill = finalized.stack.slice();
  const stacked = finalized.onScreen;
  const stackedIds = new Set(
    [...stackForPill, ...stacked].map((item) => String(item?.id || ""))
  );
  for (const item of dockedQuestions) {
    const id = String(item?.id || "");
    if (!id || stackedIds.has(id)) continue;
    stackForPill.push(item);
    stackedIds.add(id);
  }
  answeredListQuestionIds = new Set(stackForPill.map((item) => String(item?.id || "")).filter(Boolean));
  const listExpanded = readAnsweredStackExpanded(answeredListRunKey(payload));
  paintQuestionDock(all, payload);
  paintStudentMinimizedBars(
    leftoverMinimizedBars(minimizedCards, stackedIds, listExpanded),
    all
  );
  const leavingIds = answeredStackPrevOnScreenIds.filter(
    (id) => id && !stacked.some((item) => String(item?.id || "") === id) && stackedIds.has(id)
  );
  paintAnsweredStackChrome(stackForPill, all, payload);
  for (const id of leavingIds) {
    const card = liveQuestionStackBody?.querySelector(
      `[data-live-card-id="${CSS.escape(id)}"]`
    );
    if (card instanceof HTMLElement) cueAnsweredMinimize(card);
  }
  answeredStackPrevOnScreenIds = stacked.map((item) => String(item?.id || "")).filter(Boolean);
  const renderLiveCard = (item) => {
      const content = item.content || item.prompt?.payload || {};
      const status = String(item.status || "active");
      const groupMode = item.response_mode === "group_consensus";
      const groupSubmit = item.response_mode === "group_submit";
      const rankKind = lifecycleAnswerKind(item) === "rank";
      const drawQuestion = isDrawQuestion(item);
      const rankEdit = rankEditing.has(Number(item.id) || 0);
      // MCK-154 S1: a closed rank card never says "Submitted — waiting."
      // and never offers Change answer; the class-order stack is the result.
      const individualControls = drawQuestion
        ? ""
        : !groupMode && !groupSubmit && rankKind && status === "closed"
          ? item.results
            ? ""
            : rankClosedOwnOrderHtml(
                rankOptionsFromContent(content),
                Array.isArray(item.my_response?.response?.order)
                  ? item.my_response.response.order.map((id) => String(id))
                  : []
              ) ||
              rankReadonlyHtml(rankOptionsFromContent(content), [])
          : !groupMode && !groupSubmit && rankKind && item.my_response && !rankEdit
          ? rankWaitingHtml(
              rankOptionsFromContent(content),
              Array.isArray(item.my_response.response?.order)
                ? item.my_response.response.order.map((id) => String(id))
                : [],
              "Change answer"
            )
          : !groupMode &&
              !groupSubmit &&
              ((item.can_submit && !hasStoredIndividualAnswer(item)) || (rankKind && rankEdit))
            ? lifecycleAnswerControls(
                item,
                "individual",
                rankEdit
                  ? item.my_response?.response
                  : liveCardDrafts.get(`${Number(item.id)}:individual`) ||
                    item.my_response?.response
              )
            : "";
      const ownLabel = !groupMode && !groupSubmit
        ? item.my_response
          ? liveAnswerLabel(item.my_response.response)
          : String(payload?.meet_chip || "").trim()
        : "";
      const showResults =
        status === "closed" ||
        (Boolean(item.show_live_results) &&
          Boolean(
            item.my_response ||
              (ownLabel && ownLabel !== "—") ||
              item.group_consensus?.has_voted
          ));
      // MCK-155 S4: one calm instruction line on an open group card.
      // MCK-155 gate LOW-4: one line only. Once everyone is in (discussion /
      // awaiting the team answer) "Everyone's in" replaces the open line.
      const groupInstruction =
        (groupSubmit || groupMode) &&
        !["finalized", "discussion", "awaiting_team_answer"].includes(
          String(item.group_consensus?.status || "")
        ) &&
        !(groupSubmit && item.group_submit?.submitted) &&
        // MCK-171: a Rank together Team challenge has its own cue line.
        item.group_submit?.race?.mode !== "together"
          ? groupInstructionHtml(item, content)
          : "";
      const groupControls = groupSubmit
        ? studentGroupCardHtml(item)
        : groupMode
          ? lifecycleConsensusHtml(item)
          : "";
      const answerControls =
        groupSubmit || groupMode
          ? groupControls
            ? `${groupInstruction}${groupControls}`
            : ""
          : individualControls;
      const ownAnswer = answerControls ? "" : studentOwnAnswerHtml(item);
      const results =
        questionBoardMode(content)
          ? ""
          : groupSubmit
          ? ""
          : !showResults
            ? ""
            : groupMode
              ? lifecycleClassConsensusHtml(item.results)
              : lifecycleResultsHtml(item.results, {
                  showKey: Boolean(item.show_answer),
                  order: item.results_order === "ranked" ? "ranked" : "default",
                });
      const dockKey = liveCardDockKey(item);
      const badge = studentLiveCardBadge(item);
      const boardClosed = questionBoardMode(content) && status === "closed";
      const displayBadge = boardClosed ? "Closed" : badge;
      const shown =
        badge === "Saved"
          ? "saved"
          : badge === "Results"
          ? "closed"
          : badge === "Submitted"
          ? "submitted"
          : status;
      const qLabel = questionPushLabel(item, all);
      const minimizeControl =
        `<button type="button" class="student-live-dismiss" data-dismiss-live-card="${escapeText(dockKey)}" aria-label="Minimize">×</button>`;
      const layout = questionCardLayout(item, focusId);
      return `<article class="student-live-card ${layout} is-${escapeText(shown)}" data-live-card-id="${Number(
        item.id
      )}" data-live-prompt-id="${Number(item.prompt?.id) || 0}" data-live-card-status="${escapeText(shown)}" data-live-card-key="${escapeText(dockKey)}" data-q-label="${escapeText(qLabel)}">
        <div class="student-pane-bar">
          <span class="student-live-qnum">${escapeText(qLabel)}</span>
          ${phonePointsChipHtml({
            content,
            closed: status === "closed",
            answered: hasStoredIndividualAnswer(item),
            board: questionBoardMode(content),
          })}
          <span class="student-live-card-status">${escapeText(displayBadge)}</span>
          ${minimizeControl}
        </div>
        ${liveQuestionHeadHtml(content, item.prompt?.kind, formatQuestionHtml)}
        ${questionBoardSlot(item, content)}
        ${questionBoardMode(content) ? "" : answerControls}
        ${ownAnswer}
        ${unsentDraftNoteHtml(item)}
        ${unsentPendingNoteHtml(item)}
        ${results}
      </article>`;
  };
  answeredStackCardRenderer = (item, sessionAll) => renderLiveCard(item);
  const previousIds = [...liveQuestionStackBody.querySelectorAll("[data-live-card-id]")].map((card) =>
    card.getAttribute("data-live-card-id") || ""
  );
  const heldScroll = liveQuestionStackBody.scrollTop;
  const composing = studentIsComposing();
  const stackHtml = stacked.map(renderLiveCard).join("");
  // MCK-639: an unchanged stack is not rebuilt. Rebuilding detaches every
  // question board and puts it back, which flashes the board.
  const stackSame =
    lastLifecycleStackHtml === stackHtml &&
    floatingCards.size === 0 &&
    liveQuestionStackBody.querySelector("[data-live-card-id]") !== null;
  if (!stackSame) liveQuestionStackBody.innerHTML = stackHtml;
  lastLifecycleStackHtml = stackHtml;
  const nextIds = stacked.map((item) => String(Number(item.id) || ""));
  const scrollPlan = newQuestionScrollPlan({
      busy: composing,
      scrollTop: heldScroll,
      previousIds,
      nextIds,
    });
  applyNewQuestionScroll(scrollPlan, nextIds);
  safeSyncQuestionLightbox(liveQuestionStackBody);
  // MCK-184: a card the student lifted (phone resize pill, desktop drag)
  // used to keep its old DOM forever: a Take turns pick greyed the
  // buttons, the server took it, and that phone never showed it or any
  // later turn. Rebuild lifted cards in place, keeping where they sit.
  floatingCards.forEach((card, key) => {
    if (!visibleKeys.has(key) || paneIsBeingGrabbed(card) || card.classList.contains("is-pane-resizing")) {
      return;
    }
    const item = visible.find((row) => liveCardDockKey(row) === key);
    if (item) floatingCards.set(key, refreshFloatingCard(card, renderLiveCard(item)));
  });
  // After the card HTML, so a lifted card is not replaced out from under the board.
  mountStudentQuestionBoards();
  // Every paint of a closed card is dead to taps, so no re-render or poll can revive it.
  document.querySelectorAll(".student-live-card").forEach((card) => {
    if (card instanceof HTMLElement && liveCardInputsLocked(card)) inertLiveCardInputs(card);
  });
  const lockClosedQuestionBoards = () => {
    for (const item of all) {
      if (String(item?.status || "") !== "closed") continue;
      const content = item?.content || item?.prompt?.payload || {};
      if (!questionBoardMode(content)) continue;
      const promptId = Number(item?.prompt?.id) || 0;
      if (promptId) void lockStudentQuestionBoardClosed(promptId);
    }
  };
  lockClosedQuestionBoards();
  window.requestAnimationFrame(() => {
    lockClosedQuestionBoards();
    window.setTimeout(lockClosedQuestionBoards, 0);
  });
  // MCK-533: restore place by the anchor card's screen top, not raw scrollTop.
  liveQuestionStackBody.style.paddingTop = "";
  const pinLifecycleStackAnchor = () => {
    if (!scrollPlan.keepScroll || !anchorKey || typeof anchorTop !== "number") return;
    const nextAnchor = liveQuestionStackBody.querySelector(
      `[data-live-card-key="${CSS.escape(anchorKey)}"]`
    );
    if (!(nextAnchor instanceof HTMLElement)) return;
    const pinEl =
      nextAnchor.querySelector("canvas.student-canvas") || nextAnchor;
    liveQuestionStackBody.scrollTop +=
      pinEl.getBoundingClientRect().top - anchorTop;
    const leftover = pinEl.getBoundingClientRect().top - anchorTop;
    if (leftover < -0.5) {
      // The scroller is already at 0; pad the top so the card stays put.
      const pad = parseFloat(liveQuestionStackBody.style.paddingTop) || 0;
      liveQuestionStackBody.style.paddingTop = `${pad - leftover}px`;
    }
  };
  pinLifecycleStackAnchor();
  lifecycleStackHeldAnchorKey = "";
  void renderLiveQuestionMath(liveQuestionStackBody);
  floatingCards.forEach((card) => void renderLiveQuestionMath(card));
  openCards.forEach((item, index) => {
    const key = liveCardDockKey(item);
    const card =
      floatingCards.get(key) ||
      liveQuestionStackBody.querySelector(
        `[data-live-card-key="${CSS.escape(key)}"]`
      );
    if (card instanceof HTMLElement) {
      card.style.setProperty("--live-card-offset", String(index));
    }
  });
  liveQuestionStack.hidden = openCards.length === 0;
  liveQuestionStack.dataset.hasLifecycle = all.length ? "1" : "0";
  const shownPromptId = Number(payload?.prompt?.id) || 0;
  const shownAlias = catalogueItemAlias({
    item_id: payload?.prompt?.payload?.item_id || payload?.prompt?.payload?.pack || "",
    prompt: payload?.prompt,
  });
  const lifecycleOwnsLegacy = all.some((item) =>
    sameCatalogueQuestion(item, shownPromptId, shownAlias)
  );
  if (questionFrame && (lifecycleOwnsLegacy || (welcomeOn && visible.length))) {
    questionFrame.hidden = true;
  }
  syncArtifactGroupQLock();
  pinLifecycleStackAnchor();
  requestAnimationFrame(pinLifecycleStackAnchor);
  syncQuestionImagePaint(liveQuestionStackBody);
  syncQuestionImageSubmitGates(liveQuestionStackBody);
  floatingCards.forEach((card) => {
    syncQuestionImagePaint(card);
    syncQuestionImageSubmitGates(card);
  });
}

/**
 * Read a selected/input answer from one lifecycle card.
 * @param {HTMLElement} card
 * @returns {Record<string, unknown>|null}
 */
function lifecycleAnswerFromCard(card) {
  const rank = card.querySelector("[data-rank-input]");
  if (rank instanceof HTMLElement) {
    const order = rankOrderFromCard(card);
    const n = Number(rank.dataset.rankN) || 0;
    if (!n || order.length !== n) return null;
    return { order };
  }
  if (card.querySelector("[data-artifact-kind]")) {
    return { params: { ...lastArtifactSliders } };
  }
  const selected = card.querySelector("[data-live-choice].is-selected");
  if (selected) return { choice: selected.getAttribute("data-live-choice") || "" };
  const numeric = card.querySelector("[data-live-value]");
  if (numeric instanceof HTMLInputElement && numeric.value.trim() !== "") {
    const value = Number(numeric.value);
    if (Number.isFinite(value)) return { value };
  }
  const text = card.querySelector("[data-live-text]");
  if (text instanceof HTMLTextAreaElement && text.value.trim()) {
    return { text: text.value.trim() };
  }
  return null;
}

/**
 * Apply a successful lifecycle submit onto the cached student payload.
 * @param {any} payload
 * @param {any} item
 * @param {any} data
 * @returns {any}
 */
/**
 * Start the tally_touch opt-in once this student can see a live tally.
 * A sentinel of "0" mismatches the server stamp, so the next unchanged
 * poll returns patches and the real touch. Non-submitters still get
 * nothing if they send this value (MCK-521).
 * @param {any} [payload]
 * @param {any} [submittedItem]
 */
function seedTallyTouchOptIn(payload, submittedItem) {
  if (lastTallyTouch) return;
  const isLiveTallyItem = (row) =>
    Boolean(row) &&
    row.show_live_results !== false &&
    String(row.status || "") !== "closed";
  const hasAnswered = (row) =>
    Boolean(row?.my_response) || hasStoredIndividualAnswer(row);
  if (submittedItem && isLiveTallyItem(submittedItem)) {
    lastTallyTouch = "0";
    return;
  }
  const items = Array.isArray(payload?.active_questions)
    ? payload.active_questions
    : [];
  if (items.some((row) => isLiveTallyItem(row) && hasAnswered(row))) {
    lastTallyTouch = "0";
  }
}

/**
 * Merge thin tally-only patches from an unchanged poll.
 * @param {any} payload
 * @param {any[]} patches
 * @returns {any}
 */
function mergeActiveTallyPatches(payload, patches) {
  if (!payload || !Array.isArray(patches) || !patches.length) return payload;
  const byId = new Map(
    patches.map((row) => [Number(row?.id) || 0, row]).filter(([id]) => id > 0),
  );
  if (!byId.size) return payload;
  const touch = (rows) =>
  (Array.isArray(rows) ? rows : []).map((row) => {
    const patch = byId.get(Number(row?.id) || 0);
    if (!patch) return row;
    return {
      ...row,
      results: patch.results ?? row.results,
      results_phase: patch.results_phase ?? row.results_phase,
    };
  });
  return {
    ...payload,
    active_questions: touch(payload.active_questions),
  };
}

function mergeLifecycleSubmitResponse(payload, item, data) {
  if (!payload || !item || !data) return payload;
  const promptId = Number(item.prompt?.id) || 0;
  const itemId = Number(item.id) || 0;
  const myResponse = data.my_response || null;
  const allowTally =
    String(item.status || "") === "closed" || item.show_live_results !== false;
  const tally = allowTally ? data.mc_tally : null;
  const active = Array.isArray(payload.active_questions)
    ? payload.active_questions.slice()
    : [];
  let touched = false;
  const activeQuestions = active.map((row) => {
    const rowPromptId = Number(row?.prompt?.id) || 0;
    const rowItemId = Number(row.id) || 0;
    if (rowPromptId !== promptId && rowItemId !== itemId) return row;
    touched = true;
    const results =
      tally && Array.isArray(tally.choices) && tally.choices.length
        ? { kind: tally.kind || "mc", choices: tally.choices }
        : row.results;
    const groupSubmit = mergeGroupSubmitState(
      row.group_submit,
      data.group_submit || row.group_submit
    );
    rememberGroupSubmitFloor(rowItemId, groupSubmit);
    return {
      ...row,
      my_response: myResponse || row.my_response,
      group_submit: groupSubmit,
      can_submit: groupSubmit ? Boolean(groupSubmit.can_submit) : false,
      results: results || row.results,
    };
  });
  if (!touched) return payload;
  return {
    ...payload,
    my_response: myResponse || payload.my_response,
    mc_tally: tally || payload.mc_tally,
    active_questions: activeQuestions,
  };
}


/**
 * Submit an individual response, private vote, or canonical Team Answer.
 * @param {HTMLElement} card
 * @param {"individual"|"vote"|"team"} action
 */
async function submitLifecycleAnswer(card, action) {
  const itemId = Number(card.dataset.liveCardId) || 0;
  const flightKey = `${itemId}:${action}`;
  if (liveSubmitInFlight.has(flightKey)) return;
  liveSubmitInFlight.add(flightKey);
  if (lifecycleCardClosedForInput(card)) {
    liveSubmitInFlight.delete(flightKey);
    const lockedSubmit = card.querySelector("[data-live-submit]");
    if (lockedSubmit instanceof HTMLButtonElement) paintSubmitDisabled(lockedSubmit, false);
    return;
  }
  const promptIdFromCard = Number(card.dataset.livePromptId) || 0;
  const pools = [
    lastStudentPayload?.active_questions,
    lastStudentPayload?.closed_results,
    lastStudentPayload?.saved_cards,
    lastStudentPayload?.live_items,
  ];
  let item = null;
  for (const pool of pools) {
    if (item || !Array.isArray(pool)) continue;
    item =
      pool.find((row) => Number(row.id) === itemId) ||
      pool.find((row) => Number(row?.prompt?.id) === promptIdFromCard) ||
      null;
  }
  if (!item && Number(lastStudentPayload?.prompt?.id) === itemId) {
    item = promptAsLifecycleItem(lastStudentPayload);
  }
  const response = lifecycleAnswerFromCard(card);
  const turnsSend = action === "group" && Boolean(card.querySelector("[data-rank-turns]"));
  const matchSend = action === "group" && Boolean(card.querySelector("[data-mc-match]"));
  try {
    if (!response && !turnsSend && !matchSend) {
      const numeric = card.querySelector("[data-live-value]");
      throw new Error(
        numeric
          ? "Enter a number before submitting."
          : "Choose an answer before submitting."
      );
    }
    if (!item) {
      const promptId = promptIdFromCard || Number(lastStudentPayload?.prompt?.id) || itemId;
      if (!promptId) {
        throw new Error("This question is not open for answers.");
      }
      await submitResponse(promptId, response);
      return;
    }
    let url = "/api/student/live-prompt/response";
    let body = { prompt_id: Number(item.prompt?.id) || promptIdFromCard || 0, response };
    if (action === "vote") {
      url = `/api/student/live-items/${itemId}/vote`;
      body = { response };
    } else if (action === "team") {
      url = `/api/student/live-items/${itemId}/team-answer`;
      body = { response };
    } else if (action === "group") {
      url = `/api/student/live-items/${itemId}/group-submit`;
      if (turnsSend) {
        body = {};
      } else if (card.querySelector("[data-rank-input]")) {
        body = { order: response.order };
      } else if (matchSend) {
        body = { choice: response?.choice || "" };
      } else {
        body = { choice: response.choice };
      }
    }
    const promptId = Number(item.prompt?.id) || promptIdFromCard || 0;
    const holdDetails = { promptId, itemId, action, url, body, response };
    let res;
    let data = {};
    let networkFailed = false;
    const submitStartedAt = Date.now();
    try {
      res = await fetch(
        url,
        visitFetchInit({
          method: "POST",
          headers: { "Content-Type": "application/json" },
          credentials: "same-origin",
          body: JSON.stringify(body),
        })
      );
    } catch (_err) {
      networkFailed = true;
    }
    if (!networkFailed && res) {
      try {
        data = await res.json();
      } catch (_err) {
        networkFailed = true;
      }
    }
    const submitAckedAt = Date.now();
    if (networkFailed) {
      const held = holdUnsentLiveAnswer(holdDetails, {
        message: "Could not submit that answer.",
        status: res && res.status ? res.status : 0,
      });
      if (held) throw held;
      throw new Error("Could not submit that answer.");
    }
    if (res.status === 409 && data.locked && data.group_submit && lastStudentPayload) {
      // MCK-155 option B: a teammate sent first. Show the locked answer.
      liveCardDrafts.delete(`${itemId}:${action}`);
      lastStudentPayload = mergeLifecycleSubmitResponse(lastStudentPayload, item, data);
      paintLifecycleQuestionStack(lastStudentPayload);
      return;
    }
    if (!res.ok || data.ok === false) {
      const held = holdUnsentLiveAnswer(holdDetails, {
        message: data.error || "Could not submit that answer.",
        error: data.error,
        status: res.status,
        pollClosed: data.poll_closed,
      });
      if (held) throw held;
      throw new Error(data.error || "Could not submit that answer.");
    }
    forgetUnsentAnswer(unsentStore(), { ...currentUnsentIdentity(), promptId });
    liveCardDrafts.delete(`${itemId}:${action}`);
    rankEditing.delete(itemId);
    rankLocalDrafts.delete(itemId);
    applySelfEngagement(data);
    if (lastStudentPayload) {
      lastStudentPayload = mergeLifecycleSubmitResponse(lastStudentPayload, item, data);
      seedTallyTouchOptIn(lastStudentPayload, item);
      paintLifecycleQuestionStack(lastStudentPayload);
    } else {
      seedTallyTouchOptIn(null, item);
    }
    // MCK-522: submit tap to the answer card repainted (ack then paint).
    liveTiming.noteSubmit({
      startedAt: submitStartedAt,
      ackedAt: submitAckedAt,
      paintedAt: Date.now(),
      status: res.status,
      action,
    });
    await tick();
  } finally {
    liveSubmitInFlight.delete(flightKey);
  }
}

function paintPrompt(payload) {
  if (!promptShell) return;
  if (unpublishedTeamsSparkPrompt(payload)) {
    payload = { ...payload, prompt: null };
  }
  const welcomeOnly =
    Boolean(payload.game_show_welcome) &&
    !(payload.prompt && payload.prompt.kind && payload.prompt.kind !== "idle");
  if (welcomeOnly) {
    promptShell.hidden = true;
    promptShell.innerHTML = "";
    lastPromptId = null;
    lastMeetSig = "";
    lastFeedbackKey = "";
    lastSummarySig = "";
    feedbackDismissed = false;
    holdJoinFeedback = false;
    hideFeedbackPanel();
    if (promptPollTotals) {
      promptPollTotals.hidden = true;
      promptPollTotals.innerHTML = "";
    }
    hidePromptAck();
    if (promptDismiss) promptDismiss.hidden = true;
    return;
  }
  const prompt = payload.prompt;
  if (cardOwnsLivePrompt(payload)) {
    // The side-panel card is this question. The full-width "NUMERIC · slide"
    // shell is a second copy, so it is not painted.
    if (promptShell) {
      promptShell.hidden = true;
      promptShell.innerHTML = "";
    }
    if (questionFrame) questionFrame.hidden = true;
    lastPromptId = Number(prompt?.id) || null;
    return;
  }
  const data = (prompt && prompt.payload) || {};
  const isMeet = String(data.ride || "") === "meet_team" || String(data.pack || "") === "meet-team";
  const isSpark = isTeamsSparkPrompt(payload);
  const answered = Boolean(payload.my_response);
  const promptId = Number(prompt?.id) || 0;
  if (answered && promptId && dismissedPromptIds.has(promptId)) {
    hideQuestionBody();
    hideFeedbackPanel();
    if (promptPollTotals) promptPollTotals.hidden = true;
    if (promptDismiss) promptDismiss.hidden = true;
    if (questionFrame) questionFrame.hidden = true;
    lastPromptId = promptId;
    return;
  }
  if (holdJoinFeedback && !isJoinMindsOnPrompt(payload)) {
    return;
  }
  if (isJoinMindsOnPrompt(payload) && publishedJoinCatalogueActive(payload)) {
    if (questionFrame) questionFrame.hidden = true;
    if (promptShell) {
      promptShell.hidden = true;
      promptShell.innerHTML = "";
    }
    lastPromptId = null;
    return;
  }
  const summary = studentMcSummary(payload);
  const closedFacing = studentPollClosed(payload);
  if (
    closedFacing &&
    summary &&
    prompt &&
    prompt.kind &&
    prompt.kind !== "idle" &&
    !answered
  ) {
    hideFeedbackPanel();
    if (promptAck) {
      promptAck.hidden = true;
      promptAck.classList.remove("is-feedback");
    }
    renderPromptBody(prompt, data, payload, true);
    lastFeedbackKey = "";
    lastSummarySig = studentSummarySig(payload);
    if (promptDismiss) promptDismiss.hidden = true;
    return;
  }
  if (!prompt || !prompt.kind || prompt.kind === "idle") {
    promptShell.hidden = true;
    promptShell.innerHTML = "";
    lastPromptId = null;
    lastMeetSig = "";
    lastFeedbackKey = "";
    lastSummarySig = "";
    feedbackDismissed = false;
    holdJoinFeedback = false;
    hideFeedbackPanel();
    if (promptPollTotals) {
      promptPollTotals.hidden = true;
      promptPollTotals.innerHTML = "";
    }
    if (promptAck) {
      promptAck.hidden = true;
      promptAck.classList.remove("is-feedback");
    }
    if (promptDismiss) promptDismiss.hidden = true;
    return;
  }
  if (questionFrame) {
    questionFrame.hidden = !studentProjection(payload).questions;
  }
  if (answered) {
    const fb = !isMeet && !isSpark ? feedbackObject(payload.my_response) : null;
    const key = `${prompt.id}:${(fb && fb.lead) || ""}:${(fb && fb.text) || ""}`;
    hideQuestionBody();
    hidePromptAck();
    lastPromptId = Number(prompt.id);
    lastMeetSig = `${prompt.id}:${data.step || ""}:${data.chain_index || ""}`;
    lastSummarySig = studentSummarySig(payload);
    if (promptDismiss) {
      promptDismiss.hidden = String(prompt.kind || "") !== "mc";
    }
    if (fb && !feedbackDismissed) {
      if (key !== lastFeedbackKey || (promptFeedback && promptFeedback.hidden)) {
        showFeedbackPanel(fb);
        lastFeedbackKey = key;
      }
      hidePollTotals();
      return;
    }
    hideFeedbackPanel();
    lastFeedbackKey = key;
    paintPollIfQuestionsVisible(payload);
    return;
  }
  hideFeedbackPanel();
  lastFeedbackKey = "";
  feedbackDismissed = false;
  holdJoinFeedback = false;
  hidePromptAck();
  if (promptDismiss) promptDismiss.hidden = true;
  renderPromptBody(prompt, data, payload, false);
  if (promptPollTotals) {
    promptPollTotals.hidden = true;
    promptPollTotals.innerHTML = "";
  }
}

/**
 * Paint the Question-frame stem + controls without remounting chrome.
 * @param {any} prompt
 * @param {any} data
 * @param {any} payload
 * @param {boolean} lockChoices
 */
function renderPromptBody(prompt, data, payload, lockChoices) {
  const kind = String(prompt.kind);
  const mintedTitle = String(data.title || "").trim();
  const title = mintedTitle
    ? formatQuestionHtml(mintedTitle)
    : lifecyclePromptHtml(data, formatQuestionHtml);
  const mintedStem =
    mintedTitle &&
    String(data.stem || data.prompt || "").trim() &&
    String(data.stem || data.prompt || "").trim() !== mintedTitle
      ? `<p class="student-live-stem">${formatQuestionHtml(
          data.stem || data.prompt
        )}</p>`
      : "";
  const picked = String(
    (payload.my_response && payload.my_response.response && payload.my_response.response.choice) ||
      (payload.group_draft && payload.group_draft.choice) ||
      ""
  ).trim();
  let controls = "";
  const isMeet = String(data.ride || "") === "meet_team" || String(data.pack || "") === "meet-team";
  const groupQuestion = String(payload.question_view || "") === "team";
  const groupNote = groupQuestion
    ? `<p class="prompt-group-note">Note: This is a one-response-per-group question. Make sure you discuss before clicking Submit Answer.</p>`
    : "";
  if (kind === "mc") {
    const summary = studentMcSummary(payload);
    const closed = studentPollClosed(payload) || lockChoices;
    if (summary && !picked && lockChoices) {
      controls = mcRevealBarsHtml(summary);
    } else {
      const choices = Array.isArray(data.choices) ? data.choices : ["A", "B", "C", "D"];
      controls = choices
        .map((choice, index) => {
          const label = typeof choice === "string" ? choice : `Option ${index + 1}`;
          const on = picked && label === picked ? " is-selected" : "";
          const optionHtml = Array.isArray(data.options_html) && data.options_html[index]
            ? `<span class="live-question-html">${String(data.options_html[index])}</span>`
            : formatQuestionHtml(label);
          return `<button type="button" class="prompt-choice${on}" data-choice="${escapeText(choice)}"${
            picked && lockChoices ? " disabled" : ""
          }>${optionHtml}</button>`;
        })
        .join("");
      if (!lockChoices && !closed) {
        controls += `<button type="button" class="prompt-submit" id="prompt-mc-submit">Submit Answer</button>`;
      }
    }
    const sparkLine = String(data.student_feedback_after_reveal || "").trim();
    if (sparkLine && isTeamsSparkPrompt({ prompt })) {
      controls += `<p class="prompt-spark-feedback">${escapeText(sparkLine)}</p>`;
    }
  } else if (kind === "numeric") {
    const integerOnly = Boolean(data.integer_only);
    const prior = payload.my_response && payload.my_response.response;
    const priorValue =
      prior && prior.value != null
        ? String(prior.value)
        : prior && prior.choice != null
          ? String(prior.choice)
          : "";
    const numericPlaceholder = escapeText(
      data.placeholder || (integerOnly ? "Enter an integer…" : "Enter a number")
    );
    controls = `
      <label class="prompt-numeric">
        <span>${integerOnly ? "Enter an integer…" : "Your answer"}</span>
        <input type="number" inputmode="${integerOnly ? "numeric" : "decimal"}" step="${
          integerOnly ? "1" : "any"
        }" id="prompt-numeric-input" placeholder="${numericPlaceholder}" ${lockChoices ? "disabled" : ""} value="${escapeText(priorValue)}" />
      </label>
      <button type="button" class="prompt-submit" id="prompt-numeric-submit"${
        lockChoices ? " disabled" : ""
      }>Submit Answer</button>
    `;
  } else if (kind === "artifact") {
    const mode = String(data.target_mode || "graph");
    const equation = String(data.equation || "").trim();
    const keys = Array.isArray(data.slider_keys) ? data.slider_keys : ["a", "h", "k"];
    const snapshot = data.snapshot && typeof data.snapshot === "object" ? data.snapshot : {};
    const showMeters = Boolean(data.hot_cold_visible);
    const accuracyMargin = artifactAccuracyMargin(data);
    const meters = showMeters
      ? keys
          .map((key) => {
            const target = Number(snapshot[key] ?? 0);
            return `<div class="hot-cold-row" data-meter="${escapeText(key)}" data-target="${escapeText(target)}" data-accuracy-margin="${accuracyMargin}">
          <span class="hot-cold-key">${escapeText(key)}</span>
          <span class="hot-cold-track"><span class="hot-cold-fill"></span></span>
        </div>`;
          })
          .join("")
      : "";
    const eqBlock =
      mode === "equation" && equation
        ? `<p class="artifact-equation">${escapeText(equation)}</p>`
        : "";
    const artifactItem = (payload.active_questions || []).find(
      (row) => Number(row?.prompt?.id) === Number(prompt.id)
    );
    const locked = lockChoices || artifactGroupQLocked(data, payload, artifactItem);
    controls = `
      <div data-artifact-kind="1" data-group-q="1">
      ${eqBlock}
      ${parentChoiceRadiosHtml(data, "prompt")}
      ${showMeters ? `<div class="hot-cold-meters" id="artifact-meters">${meters}</div>` : ""}
      <button type="button" class="prompt-submit" id="prompt-artifact-submit"${
        locked ? " disabled" : ""
      }>Submit Answer</button>
      </div>
    `;
  } else if (kind === "share" || kind === "draw") {
    const isTeamChallenge =
      data.ride === "action" || data.item_id === "team-challenge" || data.pack === "team-challenge";
    if (isTeamChallenge) {
      controls = "";
    } else {
    const placeholder = escapeText(data.placeholder || "Type a short note…");
    const shared = escapeText(
      (payload.my_response && payload.my_response.response && payload.my_response.response.text) ||
        ""
    );
    controls = `
      <label class="prompt-share">
        <span>${kind === "draw" ? "Mark and name" : "Share your work"}</span>
        <textarea id="prompt-share-input" rows="3" maxlength="2000" placeholder="${placeholder}"${
          lockChoices ? " disabled" : ""
        }>${shared}</textarea>
      </label>
      <button type="button" class="prompt-submit" id="prompt-share-submit"${
        lockChoices ? " disabled" : ""
      }>Submit Answer</button>
    `;
    }
  } else {
    controls = `<p class="prompt-idle">Unsupported prompt kind.</p>`;
  }
  controls = groupNote + controls;
  const itemId = String(data.item_id || "").trim();
  const label = String(data.label || data.title || "").trim();
  const kindLine = label
    ? label
    : itemId
    ? itemId
    : `${kind.toUpperCase()} · slide ${escapeText(prompt.slide_index)}`;
  promptShell.hidden = false;
  promptShell.innerHTML = `
    <p class="prompt-kind">${escapeText(kindLine)}</p>
    <h2 class="prompt-title">${title}</h2>
    ${mintedStem}
    <div class="prompt-controls" data-prompt-id="${escapeText(prompt.id)}">${controls}</div>
  `;
  lastPromptId = Number(prompt.id);
  lastMeetSig = `${prompt.id}:${data.step || ""}:${data.chain_index || ""}`;
  lastSummarySig = studentSummarySig(payload);
  if (!lockChoices && !studentPollClosed(payload)) {
    wirePromptControls(prompt);
  }
  void renderLiveQuestionMath(promptShell);
  if (promptShell) safeSyncQuestionLightbox(promptShell);
  restorePromptShellUnsent(payload);
  if (kind === "artifact") {
    applyArtifactPreview(lastArtifactSliders);
    syncArtifactGroupQLock();
  }
}

/**
 * Bind placeholder submit handlers for the active prompt widgets.
 * @param {any} prompt
 */
function wirePromptControls(prompt) {
  const root = promptShell && promptShell.querySelector(".prompt-controls");
  if (!root) return;
  const payload = lastStudentPayload || {};
  const groupQuestion = String(payload.question_view || "") === "team";
  const data = (prompt && prompt.payload) || {};
  const integerOnly = Boolean(data.integer_only) || isTeamsSparkPrompt({ prompt });
  root.querySelectorAll(".prompt-choice").forEach((btn) => {
    btn.addEventListener("click", () => {
      root.querySelectorAll(".prompt-choice").forEach((other) => {
        other.classList.toggle("is-selected", other === btn);
      });
      const choice = btn.getAttribute("data-choice") || "";
      if (groupQuestion && choice) {
        submitResponse(prompt.id, { choice }, { draft: true });
      }
    });
  });
  root.dataset.promptId = String(prompt?.id || "");
  root.dataset.integerOnly = integerOnly ? "1" : "";
  root.querySelectorAll("[data-artifact-parent]").forEach((radio) => {
    radio.addEventListener("change", () => {
      if (!(radio instanceof HTMLInputElement) || !radio.checked) return;
      lastArtifactSliders = {
        ...lastArtifactSliders,
        parent: radio.getAttribute("data-artifact-parent") || "",
      };
      radio
        .closest(".artifact-parents")
        ?.querySelectorAll(".artifact-parent")
        .forEach((label) => {
          label.classList.toggle("is-on", label.contains(radio));
        });
    });
  });
}

/**
 * Artifact match band from a minted payload. Only 10% or 20%.
 * @param {any} content
 * @returns {number}
 */
function artifactAccuracyMargin(content) {
  const raw = content && typeof content === "object" ? content.accuracy_margin : 0.1;
  const number = Number(raw);
  return Math.abs(number - 0.2) < 0.001 ? 0.2 : 0.1;
}

/**
 * Live hot/cold chrome for one Artifact slider. Silent — no chatter.
 * @param {string} key
 * @param {number} student
 * @param {number} target
 * @param {number} [margin]
 */
function paintHotColdMeter(key, student, target, margin) {
  const host = document.getElementById("live-response");
  const roots = host ? [host] : [promptShell, liveQuestionStack].filter(Boolean);
  for (const root of roots) {
    root.querySelectorAll(`[data-meter="${key}"]`).forEach((row) => {
      const fill = row.querySelector(".hot-cold-fill");
      if (!(fill instanceof HTMLElement)) return;
      const rowMargin = Number(row.getAttribute("data-accuracy-margin") || margin || 0.1);
      const allowed =
        (Math.abs(rowMargin - 0.2) < 0.001 ? 0.2 : 0.1) * Math.max(Math.abs(target), 1);
      const err = Math.abs(Number(student) - Number(target));
      row.classList.remove(
        "is-cold",
        "is-hot",
        "is-hc-cold",
        "is-hc-near",
        "is-hc-very",
        "is-hc-hot"
      );
      let band = "is-hc-cold";
      if (err <= allowed) band = "is-hc-hot";
      else if (err <= allowed * 2.5) band = "is-hc-very";
      else if (err <= allowed * 5) band = "is-hc-near";
      row.classList.add(band);
      const heat = Math.max(0, Math.min(1, 1 - err / (allowed * 6)));
      fill.style.width = `${Math.round(heat * 100)}%`;
    });
  }
}

/**
 * True when the live class is running questions as groups.
 * @param {any} payload
 * @returns {boolean}
 */
function artifactGroupsRunning(payload) {
  const bag = payload && typeof payload === "object" ? payload : {};
  if (String(bag.question_view || "") === "team") return true;
  const teacher = bag.teacher_state;
  return Boolean(teacher && teacher.run_as_group);
}

/**
 * True when Group Q submit must wait for every teammate to match.
 * @param {any} content
 * @param {any} payload
 * @param {any} [item]
 * @returns {boolean}
 */
function artifactGroupQLocked(content, payload, item) {
  const body = content && typeof content === "object" ? content : {};
  if (!body.group_q) return false;
  if (!artifactGroupsRunning(payload)) return false;
  if (item && typeof item.group_q_ready === "boolean") {
    return !item.group_q_ready;
  }
  const bag = payload && typeof payload === "object" ? payload : {};
  return !bag.group_q_ready;
}

/**
 * Disable Artifact Submit Answer until every teammate matches.
 */
function syncArtifactGroupQLock() {
  const payload = lastStudentPayload || {};
  const questions = Array.isArray(payload.active_questions)
    ? payload.active_questions
    : [];
  const shellBtn = document.querySelector("#prompt-artifact-submit");
  if (shellBtn instanceof HTMLButtonElement) {
    const content =
      payload.prompt && typeof payload.prompt.payload === "object"
        ? payload.prompt.payload
        : {};
    const item = questions.find(
      (row) => Number(row?.prompt?.id) === Number(payload.prompt?.id)
    );
    const shellCard = shellBtn.closest("[data-live-card-id]");
    shellBtn.disabled =
      artifactGroupQLocked(content, payload, item) ||
      !(shellCard instanceof HTMLElement ? questionImagesReady(shellCard) : true);
  }
  document.querySelectorAll("[data-artifact-kind][data-group-q]").forEach((root) => {
    const card = root.closest("[data-live-card-id]");
    const cardId = Number(card instanceof HTMLElement ? card.dataset.liveCardId : 0);
    const promptId = Number(
      card instanceof HTMLElement ? card.dataset.livePromptId : 0
    );
    const item =
      questions.find((row) => Number(row?.id) === cardId) ||
      questions.find((row) => Number(row?.prompt?.id) === promptId);
    const content =
      item?.content ||
      item?.prompt?.payload ||
      (payload.prompt && payload.prompt.payload) ||
      {};
    const btn = root.querySelector("#prompt-artifact-submit, [data-live-submit], .prompt-submit");
    if (btn instanceof HTMLButtonElement) {
      const cardReady = card instanceof HTMLElement ? questionImagesReady(card) : true;
      btn.disabled = artifactGroupQLocked(content, payload, item) || !cardReady;
    }
  });
}

/**
 * POST live Artifact sliders so Group Q can see this student's match.
 * @param {Record<string, unknown>} sliders
 */
function postArtifactSliderPreview(sliders) {
  const questions = lastStudentPayload?.active_questions || [];
  const artifactCard = questions.find(
    (row) =>
      String(row?.content?.kind || row?.prompt?.kind || row?.prompt?.payload?.kind || "") ===
      "artifact"
  );
  const promptId =
    Number(artifactCard?.prompt?.id) || Number(lastStudentPayload?.prompt?.id) || 0;
  if (!promptId) return;
  fetch(
    "/api/student/live-prompt/artifact-preview",
    visitFetchInit({
      method: "POST",
      headers: { "Content-Type": "application/json" },
      credentials: "same-origin",
      body: JSON.stringify({ prompt_id: promptId, params: sliders }),
    })
  )
    .then((res) => res.json())
    .then((data) => {
      if (data && data.ok && lastStudentPayload) {
        lastStudentPayload.group_q_ready = Boolean(data.group_q_ready);
        (lastStudentPayload.active_questions || []).forEach((row) => {
          if (Number(row?.prompt?.id) === promptId) {
            row.group_q_ready = Boolean(data.group_q_ready);
          }
        });
      }
      syncArtifactGroupQLock();
    })
    .catch(() => {});
}

/**
 * Apply a student slider preview to the meters under the question.
 * @param {Record<string, unknown>} sliders
 */
function applyArtifactPreview(sliders) {
  if (!sliders || typeof sliders !== "object") return;
  const next = { ...lastArtifactSliders };
  Object.entries(sliders).forEach(([key, value]) => {
    if (key === "parent") {
      next.parent = String(value || "");
      return;
    }
    const number = Number(value);
    if (Number.isFinite(number)) next[key] = number;
  });
  lastArtifactSliders = next;
  postArtifactSliderPreview(lastArtifactSliders);
  const host = document.getElementById("live-response");
  const roots = host ? [host] : [promptShell, liveQuestionStack].filter(Boolean);
  if (!roots.length) return;
  roots.forEach((root) => {
    root.querySelectorAll("[data-meter]").forEach((row) => {
      const key = row.getAttribute("data-meter") || "";
      const target = Number(row.getAttribute("data-target") || 0);
      if (!key) return;
      paintHotColdMeter(key, Number(lastArtifactSliders[key] ?? 0), target);
    });
  });
}

/**
 * Student-safe feedback object from submit JSON or my_response.
 * Leftover keyed miss/hit payloads stay hidden; cards never paint lead/why.
 * @param {any} data
 * @returns {{text: string, lead: string, source: string, match?: boolean} | null}
 */
function feedbackObject(data) {
  const top = data && data.feedback;
  const mine = data && data.my_response && data.my_response.feedback;
  const fb = top && top.text ? top : mine && mine.text ? mine : top || mine;
  if (!fb || typeof fb !== "object") return null;
  const text = String(fb.text || "").trim();
  const lead = String(fb.lead || "").trim();
  if (!text && !lead) return null;
  return null;
}

/**
 * One short why line from submit JSON or my_response.
 * @param {any} data
 * @returns {string}
 */
function feedbackLine(data) {
  const fb = feedbackObject(data);
  return fb ? fb.text : "";
}

/**
 * Show the post-submit beat: one calm line, or the generic ack.
 * @param {string} line
 */
function showPromptAck(line) {
  if (!promptAck) return;
  const text = String(line || "").trim();
  promptAck.hidden = false;
  promptAck.textContent = text || "Response received.";
  promptAck.classList.toggle("is-feedback", Boolean(text));
}

/**
 * Mount one lead + why + Close overlay inside the Question frame.
 * @param {{text?: string, lead?: string}} fragment
 */
/**
 * Show live class (and Meet team) totals under personal feedback.
 * @param {any} payload
 */
function paintPollTotalsBelowFeedback(payload) {
  if (!promptPollTotals) return;
  const item =
    (payload?.active_questions || []).find(
      (row) => Number(row?.prompt?.id) === Number(payload?.prompt?.id)
    ) || null;
  if (item && item.show_live_results === false) {
    promptPollTotals.hidden = true;
    promptPollTotals.innerHTML = "";
    return;
  }
  const meet = studentMeetPollsHtml(payload);
  const tally = studentMcSummary(payload);
  if (!meet && !tally) {
    promptPollTotals.hidden = true;
    promptPollTotals.innerHTML = "";
    return;
  }
  promptPollTotals.hidden = false;
  promptPollTotals.innerHTML = meet || `<section class="prompt-poll-card"><p class="meet-poll-kicker">Class results</p>${mcRevealBarsHtml(tally)}</section>`;
}

/**
 * Turn a choice-count map into the shared poll-bar markup.
 * @param {Record<string, number>} counts
 * @param {string[]} [labels]
 * @returns {string}
 */
function countsToTallyHtml(counts, labels) {
  const keys = Array.isArray(labels) && labels.length ? labels : Object.keys(counts || {});
  const total = keys.reduce((sum, key) => sum + Number((counts || {})[key] || 0), 0);
  const letters = "ABCDEFGH";
  return mcRevealBarsHtml({
    choices: keys.map((label, index) => {
      const count = Number((counts || {})[label] || 0);
      return {
        id: letters[index] || String(index + 1),
        label,
        count,
        pct: total ? Math.round((100 * count) / total) : 0,
      };
    }),
  });
}

/**
 * Team-specific poll and class-wide poll as two separate result cards.
 * @param {any} payload
 * @returns {string}
 */
function studentMeetPollsHtml(payload) {
  const item =
    (payload?.active_questions || []).find((row) => {
      const id = String(row?.item_id || row?.content?.id || "").replace(/_/g, "-");
      return id === "meet-team" || Number(row?.prompt?.id) === Number(payload?.prompt?.id);
    }) || null;
  if (item && item.show_live_results === false) return "";
  const ts = (payload && payload.teacher_state) || {};
  if (String(ts.stage || "") !== "meet") return "";
  const tally = (item && item.results) || payload?.mc_tally;
  if (!tally) return "";
  const labels = [];
  const classCounts = {};
  (tally.choices || []).forEach((row) => {
    const label = typeof row === "string" ? row : String(row.label || row.text || "");
    if (!label) return;
    labels.push(label);
    classCounts[label] = Number(row.count || row.n || 0);
  });
  if (!labels.length) return "";
  return `<section class="prompt-poll-card prompt-poll-class"><p class="meet-poll-kicker">Class results</p>${countsToTallyHtml(
    classCounts,
    labels
  )}</section>`;
}

function showFeedbackPanel(fragment) {
  if (!promptFeedback || !fragment) return;
  const lead = String(fragment.lead || "").trim();
  const why = String(fragment.text || "").trim();
  if (!lead && !why) return;
  hidePromptAck();
  if (promptFeedbackLead) promptFeedbackLead.textContent = lead || "Good work.";
  if (promptFeedbackWhy) promptFeedbackWhy.textContent = why;
  promptFeedback.hidden = false;
  if (questionFrame) questionFrame.classList.add("is-feedback");
  feedbackDismissed = false;
  if (promptFeedbackClose) {
    promptFeedbackClose.focus();
  } else {
    promptFeedback.focus();
  }
}

/**
 * Hide the generic one-line ack.
 */
function hidePromptAck() {
  if (!promptAck) return;
  promptAck.hidden = true;
  promptAck.classList.remove("is-feedback");
}

/**
 * Close a submitted MC/poll, including its compact feedback or result card.
 */
function dismissFeedbackPanel() {
  hideFeedbackPanel();
  holdJoinFeedback = false;
  feedbackDismissed = true;
  const promptId = Number(lastStudentPayload?.prompt?.id || lastPromptId) || 0;
  if (promptId) dismissedPromptIds.add(promptId);
  if (promptPollTotals) {
    promptPollTotals.hidden = true;
    promptPollTotals.innerHTML = "";
  }
  if (promptDismiss) promptDismiss.hidden = true;
  if (questionFrame) questionFrame.hidden = true;
  tick();
}

/**
 * Hide the overlay without treating it as an explicit Close.
 */
function hideFeedbackPanel() {
  if (promptFeedback) {
    promptFeedback.hidden = true;
    if (promptFeedbackLead) promptFeedbackLead.textContent = "";
    if (promptFeedbackWhy) promptFeedbackWhy.textContent = "";
  }
  if (questionFrame) questionFrame.classList.remove("is-feedback");
}

/**
 * POST a student response for the active prompt.
 * @param {number} promptId
 * @param {Record<string, unknown>} response
 */
/**
 * Show a submit failure, or the calm held-answer line, on the legacy prompt shell.
 * @param {string} message
 * @param {{held?: boolean}} [opts]
 */
function showPromptSubmitError(message, opts = {}) {
  const root = promptShell?.querySelector(".prompt-controls") || promptShell;
  if (!(root instanceof HTMLElement)) return;
  const held = Boolean(opts.held) || message === UNSENT_ANSWER_COPY;
  let note = root.querySelector(".student-live-submit-error, .student-live-unsent-pending");
  if (!(note instanceof HTMLElement)) {
    note = document.createElement("p");
    root.appendChild(note);
  }
  note.className = held ? "student-live-unsent-pending" : "student-live-submit-error";
  note.setAttribute("role", "status");
  note.textContent = held ? UNSENT_ANSWER_COPY : message;
}

/**
 * Put a stored shell answer back into the inputs and show the calm line.
 * @param {any} payload
 */
function restorePromptShellUnsent(payload) {
  const promptId = Number(payload?.prompt?.id) || 0;
  if (!promptId || !promptShell) return;
  const row = heldUnsentRows().find(
    (item) => Number(item?.promptId) === promptId && !item.doNotSend
  );
  if (!row) return;
  const root = promptShell.querySelector(".prompt-controls");
  if (!(root instanceof HTMLElement)) return;
  const response = row.response || {};
  if (response.choice) {
    root.querySelectorAll(".prompt-choice").forEach((button) => {
      button.classList.toggle(
        "is-selected",
        button.getAttribute("data-choice") === String(response.choice)
      );
    });
  }
  const numeric = root.querySelector("#prompt-numeric-input");
  if (
    numeric instanceof HTMLInputElement &&
    response.value != null &&
    numeric.value === ""
  ) {
    numeric.value = String(response.value);
  }
  const share = root.querySelector("#prompt-share-input");
  if (share instanceof HTMLTextAreaElement && response.text && share.value === "") {
    share.value = String(response.text);
  }
  showPromptSubmitError(UNSENT_ANSWER_COPY, { held: true });
}

/**
 * Read the legacy prompt shell and POST its answer.
 * @param {HTMLButtonElement} button
 */
async function submitPromptShellAnswer(button) {
  const root = button.closest(".prompt-controls");
  const promptId = Number(root?.dataset.promptId || lastStudentPayload?.prompt?.id) || 0;
  if (!promptId) {
    throw new Error("This question is not open for answers.");
  }
  if (button.id === "prompt-mc-submit") {
    const selected = root?.querySelector(".prompt-choice.is-selected");
    const choice = selected && selected.getAttribute("data-choice");
    if (!choice) throw new Error("Choose an answer before submitting.");
    await submitResponse(promptId, { choice });
    return;
  }
  if (button.id === "prompt-numeric-submit") {
    const input = root?.querySelector("#prompt-numeric-input");
    const raw = input && "value" in input ? String(input.value).trim() : "";
    if (raw === "") throw new Error("Enter a number before submitting.");
    const number = Number(raw);
    if (!Number.isFinite(number)) throw new Error("Enter a number before submitting.");
    const integerOnly = root?.dataset.integerOnly === "1";
    if (integerOnly && !Number.isInteger(number)) {
      throw new Error("Enter a whole number before submitting.");
    }
    await submitResponse(promptId, { value: integerOnly ? Math.trunc(number) : number });
    return;
  }
  if (button.id === "prompt-share-submit") {
    const input = root?.querySelector("#prompt-share-input");
    const text = input && "value" in input ? String(input.value) : "";
    await submitResponse(promptId, { text });
    return;
  }
  if (button.id === "prompt-artifact-submit") {
    await submitResponse(promptId, { params: { ...lastArtifactSliders } });
  }
}

async function submitResponse(promptId, response, { draft = false } = {}) {
  const holdDetails = {
    promptId,
    action: "individual",
    url: "/api/student/live-prompt/response",
    body: { prompt_id: promptId, response },
    response,
  };
  try {
    let res;
    try {
      res = await fetch(
        "/api/student/live-prompt/response",
        visitFetchInit({
          method: "POST",
          headers: { "Content-Type": "application/json" },
          credentials: "same-origin",
          body: JSON.stringify({ prompt_id: promptId, response, draft }),
        })
      );
    } catch (_err) {
      if (draft) return;
      const held = holdUnsentLiveAnswer(holdDetails, {
        message: "Could not submit that answer.",
        status: 0,
      });
      if (held) throw held;
      throw new Error("Could not submit that answer.");
    }
    let data = {};
    try {
      data = await res.json();
    } catch (_err) {
      if (draft) return;
      const held = holdUnsentLiveAnswer(holdDetails, {
        message: "Could not submit that answer.",
        status: res.status || 0,
      });
      if (held) throw held;
      throw new Error("Could not submit that answer.");
    }
    if (data.redirect) {
      location.href = data.redirect;
      return;
    }
    if (!res.ok || data.ok === false) {
      if (draft) return;
      const held = holdUnsentLiveAnswer(holdDetails, {
        message: data.error || "Could not submit that answer.",
        error: data.error,
        status: res.status,
        pollClosed: data.poll_closed,
      });
      if (held) throw held;
      throw new Error(data.error || "Could not submit that answer.");
    }
    if (!draft) {
      forgetUnsentAnswer(unsentStore(), { ...currentUnsentIdentity(), promptId });
    }
    if (data.ok && data.draft) {
      return;
    }
    if (data.ok && data.ack) {
      applySelfEngagement(data);
      hideQuestionBody();
      hidePromptAck();
      const fb = feedbackObject(data);
      if (fb) {
        const key = `${promptId}:${fb.lead}:${fb.text}`;
        lastFeedbackKey = key;
        if (isJoinMindsOnPrompt(lastStudentPayload)) {
          holdJoinFeedback = true;
        }
        showFeedbackPanel(fb);
        hidePollTotals();
        tick();
        return;
      }
      hideFeedbackPanel();
      await tick();
    }
  } catch (err) {
    if (draft) return;
    throw err;
  }
}

let lastScoreSig = "";
let celebratePainted = false;

/**
 * Bounce a name off the student scoreboard for five seconds.
 * @param {string} name
 */
function spawnScorePop(name) {
  const layer = document.getElementById("score-pop-layer");
  if (!(layer instanceof HTMLElement)) return;
  const chip = document.createElement("p");
  chip.className = "score-pop-chip";
  chip.textContent = `+1 ${String(name || "").trim() || "Point"}`;
  layer.appendChild(chip);
  window.setTimeout(() => chip.remove(), 5000);
}

/**
 * When a team or personal score rises, pop that name from the board.
 * @param {any} payload
 */
function maybeScorePops(payload) {
  const teams = ((payload.scoreboard && payload.scoreboard.teams) || []).filter(
    (team) => String(team.name || "") !== "Class"
  );
  const mePts = Number((payload.me && (payload.me.session_points ?? payload.me.points)) || 0);
  const sig = `${teams.map((team) => `${team.id}:${team.score}`).join("|")}|me:${mePts}`;
  if (lastScoreSig && sig !== lastScoreSig) {
    const prev = Object.fromEntries(
      lastScoreSig
        .split("|")
        .filter((part) => part && !part.startsWith("me:"))
        .map((part) => {
          const idx = part.lastIndexOf(":");
          return [part.slice(0, idx), Number(part.slice(idx + 1))];
        })
    );
    teams.forEach((team) => {
      const before = Number(prev[String(team.id)] || 0);
      const after = Number(team.score || 0);
      if (after > before) spawnScorePop(team.name);
    });
    const prevMe = Number(String(lastScoreSig.split("|").find((part) => part.startsWith("me:")) || "me:0").slice(3));
    if (mePts > prevMe) {
      const meName = String((payload.me && (payload.me.codename || payload.me.name)) || "You");
      spawnScorePop(meName);
    }
  }
  lastScoreSig = sig;
}

/**
 * Copy placeholder for one Winner-page key.
 * @param {any} page
 * @param {string} key
 */
function winnerCopy(page, key) {
  const text = page && page.copy ? page.copy[key] : "";
  return text ? String(text) : key;
}

/**
 * Paint the optional Winner page: codenames, scoreboard, and the MVP poll.
 * @param {any} payload
 */
function paintGamificationWinner(payload) {
  const host = document.getElementById("gamification-winner");
  if (!(host instanceof HTMLElement)) return;
  const page = payload && payload.gamification;
  if (!page || !page.on) {
    host.hidden = true;
    host.innerHTML = "";
    return;
  }
  const teams = Array.isArray(page.scoreboard) ? page.scoreboard : [];
  const board = teams
    .map((team) => {
      const names = Array.isArray(team.codenames) ? team.codenames.filter(Boolean) : [];
      return `<li>
        <span data-copy-key="winner.scoreboard_label">${escapeText(team.name || "")}</span>
        <span>${escapeText(String(team.score ?? 0))}</span>
        <span>${escapeText(winnerCopy(page, "winner.points_label"))}</span>
        <span>${escapeText(names.join(" · "))}</span>
      </li>`;
    })
    .join("");
  let extra = "";
  if (page.mvp && page.mvp.codename) {
    extra = `<p data-copy-key="winner.mvp_kicker">${escapeText(winnerCopy(page, "winner.mvp_kicker"))}</p>
      <p>${escapeText(page.mvp.codename)}</p>
      <p data-copy-key="winner.mvp_reward">${escapeText(winnerCopy(page, "winner.mvp_reward"))}</p>`;
  } else if (page.tie && Array.isArray(page.tie.codenames) && page.tie.codenames.length) {
    extra = `<p data-copy-key="winner.mvp_tie">${escapeText(winnerCopy(page, "winner.mvp_tie"))}</p>
      <p>${escapeText(page.tie.codenames.join(" · "))}</p>`;
  } else if (page.poll && page.poll.voted) {
    extra = `<p data-copy-key="winner.poll_thanks">${escapeText(winnerCopy(page, "winner.poll_thanks"))}</p>`;
  } else if (page.poll && page.poll.open && Array.isArray(page.poll.options)) {
    const buttons = page.poll.options
      .map(
        (name) =>
          `<button type="button" data-mvp-codename="${escapeText(name)}">${escapeText(name)}</button>`
      )
      .join("");
    extra = `<p data-copy-key="winner.poll_prompt">${escapeText(winnerCopy(page, "winner.poll_prompt"))}</p>
      <div class="winner-poll-options">${buttons}</div>
      <p class="winner-poll-error" data-copy-key="winner.poll_error" hidden></p>`;
  } else if (page.winner_name && page.poll && !page.poll.eligible) {
    extra = `<p data-copy-key="winner.not_voting">${escapeText(winnerCopy(page, "winner.not_voting"))}</p>`;
  } else if (!page.winner_name && teams.length > 1) {
    extra = `<p data-copy-key="winner.tie">${escapeText(winnerCopy(page, "winner.tie"))}</p>`;
  } else if (!teams.length) {
    extra = `<p data-copy-key="winner.empty">${escapeText(winnerCopy(page, "winner.empty"))}</p>`;
  } else {
    extra = `<p data-copy-key="winner.waiting">${escapeText(winnerCopy(page, "winner.waiting"))}</p>`;
  }
  const title = page.winner_name
    ? escapeText(page.winner_name)
    : escapeText(winnerCopy(page, "winner.kicker"));
  host.innerHTML = `<p class="gs-kicker" data-copy-key="winner.kicker">${escapeText(winnerCopy(page, "winner.kicker"))}</p>
    <h2 class="gs-title">${title}</h2>
    <p data-copy-key="winner.scoreboard_label">${escapeText(winnerCopy(page, "winner.scoreboard_label"))}</p>
    <ul>${board}</ul>
    ${extra}`;
  host.hidden = false;
}

/**
 * POST one MVP ballot. The stored choice is not kept on this page.
 * @param {string} codename
 */
async function submitMvpVote(codename) {
  const host = document.getElementById("gamification-winner");
  const error = host instanceof HTMLElement ? host.querySelector(".winner-poll-error") : null;
  try {
    const res = await fetch(
      "/api/student/mvp-vote",
      visitFetchInit({
        method: "POST",
        headers: { "Content-Type": "application/json" },
        credentials: "same-origin",
        body: JSON.stringify({ nominee_codename: codename }),
      })
    );
    const data = await res.json();
    if (data && data.ok && lastStudentPayload && lastStudentPayload.gamification) {
      lastStudentPayload.gamification.poll = {
        ...(lastStudentPayload.gamification.poll || {}),
        open: false,
        voted: true,
        options: [],
      };
      paintGamificationWinner(lastStudentPayload);
      return;
    }
    if (error instanceof HTMLElement) {
      error.hidden = false;
      error.textContent = winnerCopy(
        lastStudentPayload && lastStudentPayload.gamification,
        "winner.poll_error"
      );
    }
  } catch (_err) {
    if (error instanceof HTMLElement) {
      error.hidden = false;
      error.textContent = winnerCopy(
        lastStudentPayload && lastStudentPayload.gamification,
        "winner.poll_error"
      );
    }
  }
}

/**
 * Show or remove Done. It exists only after the class has ended.
 * @param {boolean} show
 */
/**
 * Hidden field so Done can resolve this student from the page token alone.
 * @returns {HTMLInputElement}
 */
function celebrationVisitTokenInput() {
  const input = document.createElement("input");
  input.type = "hidden";
  input.name = "visit_token";
  const body = document.body;
  input.value = body && body.dataset ? body.dataset.visitToken || "" : "";
  return input;
}

/**
 * Add the visit-token field when a polled celebration builds Done itself.
 * @param {HTMLElement} form
 */
function ensureCelebrationVisitToken(form) {
  if (!(form instanceof HTMLElement)) return;
  if (form.querySelector('input[name="visit_token"]')) return;
  form.appendChild(celebrationVisitTokenInput());
}

/**
 * Hidden POST target for celebration sign-out (no visible chrome).
 * @param {boolean} show
 */
function syncCelebrationDone(show) {
  const host = document.getElementById("student-celebrate");
  if (!(host instanceof HTMLElement)) return;
  const existing = document.getElementById("celebration-done");
  if (!show) {
    if (existing instanceof HTMLElement) {
      existing.hidden = true;
    }
    return;
  }
  if (existing instanceof HTMLFormElement) {
    existing.hidden = true;
    ensureCelebrationVisitToken(existing);
    return;
  }
  const form = document.createElement("form");
  form.id = "celebration-done";
  form.className = "celebration-done";
  form.method = "post";
  form.hidden = true;
  form.action = host.getAttribute("data-done-action") || "/student/celebration-done";
  form.appendChild(celebrationVisitTokenInput());
  host.appendChild(form);
}

/**
 * Replace the How-was-class card with the farewell line only.
 * @param {string} message
 */
function showCelebrationThanksInCard(message) {
  const section = document.getElementById("how-was-class");
  if (!(section instanceof HTMLElement)) return;
  const line = String(message || "").trim() || "Thanks! See you next class.";
  section.hidden = false;
  section.classList.add("is-celebration-thanks-only");
  section.innerHTML = `<h2>How was class?</h2><p class="celebration-thanks" role="status">${escapeText(line)}</p>`;
  syncCelebrationDone(false);
  const doneForm = document.getElementById("celebration-done");
  if (doneForm instanceof HTMLElement) doneForm.hidden = true;
}

/**
 * After End Class, show only the How-was-class dialog (MCK-561).
 * Mid-class summary can still show the winner banner. Done signs this
 * browser out once the class has ended. A live summary winner does not
 * get that button.
 * @param {any} payload
 */
function paintCelebrate(payload) {
  const host = document.getElementById("student-celebrate");
  const graffiti = document.getElementById("student-graffiti");
  const form = document.getElementById("how-was-class");
  if (!(host instanceof HTMLElement)) return;
  const winnerBanner = document.getElementById("student-winner-banner");
  const winnerNameEl = document.getElementById("student-winner-name");
  if (saveWorkBtn) saveWorkBtn.hidden = Boolean(payload.celebrate);
  const summaryOn = String((payload.teacher_state || {}).stage || "") === "summary";
  const ended = Boolean(payload.celebrate);
  // MCK-561: End Class keeps only How-was-class. Mid-class summary still
  // uses the winner banner when that stage is showing.
  const showSummaryWinner = !ended && (summaryOn || Boolean(payload.summary_winner));
  const winnerPlayersEl = document.getElementById("student-winner-players");
  if (!ended && !showSummaryWinner) {
    host.hidden = true;
    celebratePainted = false;
    if (graffiti) graffiti.innerHTML = "";
    if (form) form.hidden = true;
    if (winnerBanner) winnerBanner.hidden = true;
    if (winnerNameEl) winnerNameEl.textContent = "";
    if (winnerPlayersEl) winnerPlayersEl.textContent = "";
    document.body.classList.remove("is-celebrating", "is-summary-winner");
    syncCelebrationDone(false);
    return;
  }
  host.hidden = false;
  document.body.classList.toggle("is-celebrating", ended);
  document.body.classList.toggle("is-summary-winner", showSummaryWinner);
  const feedbackPending = Boolean(payload.exit_feedback && payload.exit_feedback.pending);
  if (form) {
    form.hidden = !ended && !feedbackPending;
    form.dataset.token = (payload.exit_feedback && payload.exit_feedback.token) || "";
    const moodRow = form.querySelector(".mood-row");
    const comment = document.getElementById("exit-comment");
    const skipBtn = document.getElementById("exit-feedback-skip");
    const sendFeedback = document.getElementById("exit-feedback-send");
    const showFields = ended || feedbackPending;
    if (moodRow instanceof HTMLElement) moodRow.hidden = !showFields;
    if (comment instanceof HTMLElement) comment.hidden = !showFields;
    if (skipBtn instanceof HTMLElement) skipBtn.hidden = !feedbackPending || ended;
    if (sendFeedback instanceof HTMLElement) {
      sendFeedback.hidden = !showFields;
      if (ended && sendFeedback instanceof HTMLButtonElement) {
        sendFeedback.textContent = "Send";
      }
    }
  }
  syncCelebrationDone(ended);
  if (ended) {
    if (winnerBanner) winnerBanner.hidden = true;
    if (winnerNameEl) winnerNameEl.textContent = "";
    if (winnerPlayersEl) winnerPlayersEl.textContent = "";
    if (graffiti) graffiti.innerHTML = "";
    celebratePainted = false;
    return;
  }
  const teamName = String((payload.winner && payload.winner.name) || "").trim();
  if (winnerNameEl) winnerNameEl.textContent = teamName || "Winner";
  if (winnerPlayersEl) {
    const players = Array.isArray(payload.winner && payload.winner.players)
      ? payload.winner.players
      : [];
    const names = players
      .map((row) => String((row && (row.codename || row.first_name || row.name)) || "").trim())
      .filter(Boolean);
    winnerPlayersEl.textContent = names.join(" · ");
  }
  if (winnerBanner) winnerBanner.hidden = false;
  if (celebratePainted || !(graffiti instanceof HTMLElement)) return;
  celebratePainted = true;
  graffiti.innerHTML = "";
  const colors = ["#f5c518", "#ef4444", "#3d7eff", "#9dffb0"];
  for (let i = 0; i < 8; i += 1) {
    const drip = document.createElement("span");
    drip.className = "live-overlay-graffiti-drip";
    drip.style.setProperty("--c", colors[i % colors.length]);
    drip.style.setProperty("--delay", `${(0.2 + Math.random() * 0.8).toFixed(2)}s`);
    drip.style.setProperty("--h", `${24 + Math.random() * 56}px`);
    drip.style.left = `${18 + Math.random() * 64}%`;
    drip.style.top = `${42 + Math.random() * 18}%`;
    graffiti.appendChild(drip);
  }
}

/**
 * POST How-was-class from the celebrating overlay.
 * @param {{skip?: boolean}} [opts]
 */
async function submitExitFeedback(opts = {}) {
  const form = document.getElementById("how-was-class");
  if (!(form instanceof HTMLElement)) return;
  const picked = form.querySelector('input[name="exit-mood"]:checked');
  const comment = document.getElementById("exit-comment");
  const body = {
    token: form.dataset.token || "",
    mood: picked && "value" in picked ? picked.value : "",
    comment: comment && "value" in comment ? comment.value : "",
    skip: opts.skip ? "1" : "",
  };
  try {
    const res = await fetch(
      "/api/student/exit-feedback",
      visitFetchInit({
        method: "POST",
        headers: { "Content-Type": "application/json" },
        credentials: "same-origin",
        body: JSON.stringify(body),
      })
    );
    const data = await res.json();
    if (data && data.redirect) {
      window.location.assign(data.redirect);
      return;
    }
    if (data && data.ok) {
      form.hidden = true;
    }
  } catch (_err) {
    /* keep the form */
  }
}

/**
 * Optional exit feedback, then POST celebration-done (one card Send).
 * @returns {Promise<void>}
 */
async function submitCelebrationSend() {
  const hwc = document.getElementById("how-was-class");
  if (!(hwc instanceof HTMLElement)) return;
  const token = String(hwc.dataset.token || "").trim();
  if (token) {
    const picked = hwc.querySelector('input[name="exit-mood"]:checked');
    const comment = document.getElementById("exit-comment");
    const body = {
      token,
      mood: picked && "value" in picked ? picked.value : "",
      comment: comment && "value" in comment ? comment.value : "",
      skip: !picked ? "1" : "",
    };
    try {
      await fetch(
        "/api/student/exit-feedback",
        visitFetchInit({
          method: "POST",
          headers: { "Content-Type": "application/json" },
          credentials: "same-origin",
          body: JSON.stringify(body),
        })
      );
    } catch (_err) {
      /* sign-out still runs */
    }
  }
  const host = document.getElementById("student-celebrate");
  let doneForm = document.getElementById("celebration-done");
  if (!(doneForm instanceof HTMLFormElement)) {
    syncCelebrationDone(true);
    doneForm = document.getElementById("celebration-done");
  }
  if (!(doneForm instanceof HTMLFormElement)) return;
  clearAllDockedQuestionKeys();
  ensureCelebrationVisitToken(doneForm);
  const thanks = "Thanks! See you next class.";
  try {
    const res = await fetch(doneForm.action, {
      method: "POST",
      credentials: "same-origin",
      body: new FormData(doneForm),
      redirect: "manual",
    });
    if (res.status === 302 || res.type === "opaqueredirect") {
      showCelebrationThanksInCard(thanks);
      const target = res.headers.get("Location") || "/";
      window.setTimeout(() => {
        window.location.assign(target);
      }, 450);
      return;
    }
    if (res.ok) {
      showCelebrationThanksInCard(thanks);
      return;
    }
    const line = await res.text();
    showCelebrationThanksInCard(
      line.trim() || "Could not sign you out. Try again."
    );
    const thanksEl = hwc.querySelector(".celebration-thanks");
    if (thanksEl instanceof HTMLElement) {
      thanksEl.classList.add("is-error");
    }
  } catch (_err) {
    showCelebrationThanksInCard("Could not sign you out. Try again.");
    const thanksEl = hwc.querySelector(".celebration-thanks");
    if (thanksEl instanceof HTMLElement) {
      thanksEl.classList.add("is-error");
    }
  }
}

document.addEventListener("submit", (event) => {
  const form = event.target;
  if (!(form instanceof HTMLFormElement) || form.id !== "celebration-done") return;
  event.preventDefault();
});
document.addEventListener("click", (event) => {
  const target = event.target;
  const link = target instanceof Element ? target.closest("a[href]") : null;
  if (!(link instanceof HTMLAnchorElement)) return;
  let path = "";
  try {
    path = new URL(link.href, window.location.href).pathname;
  } catch (_err) {
    return;
  }
  if (path === "/logout") clearAllDockedQuestionKeys();
});

document.getElementById("exit-feedback-send")?.addEventListener("click", () => {
  if (document.body.classList.contains("is-celebrating")) {
    void submitCelebrationSend();
    return;
  }
  submitExitFeedback();
});
document.getElementById("exit-feedback-skip")?.addEventListener("click", () => {
  submitExitFeedback({ skip: true });
});

/**
 * True when the student should see the TEAMS VLC welcome card.
 * @param {any} payload
 * @returns {boolean}
 */
function hasGameShowWelcome(payload) {
  return Boolean(payload && payload.game_show_welcome);
}

/**
 * Paint the TEAMS VLC Math Game Show welcome (title, codes, rounds, avatars).
 * @param {any} payload
 */
function paintGameShowWelcome(payload) {
  if (!gameShowWelcomeEl) return;
  const welcome = payload && payload.game_show_welcome;
  if (!welcome) {
    lastWelcomeKey = "";
    gameShowWelcomeEl.hidden = true;
    gameShowWelcomeEl.innerHTML = "";
    return;
  }
  const people = Array.isArray(welcome.participants) ? welcome.participants : [];
  const key = [
    welcome.class_code || "",
    welcome.lesson_code || "",
    people.map((row) => `${row.codename || ""}:${row.character || ""}`).join("|"),
    (welcome.rounds || [])
      .map((row) => `${row.title || ""}:${row.blurb || ""}`)
      .join("|"),
  ].join("::");
  if (key === lastWelcomeKey && !gameShowWelcomeEl.hidden) return;
  lastWelcomeKey = key;
  const title = escapeText(welcome.title || "VLC Math Game Show");
  const classCode = escapeText(welcome.class_code || "—");
  const lessonCode = escapeText(welcome.lesson_code || "—");
  const rounds = Array.isArray(welcome.rounds) ? welcome.rounds : [];
  const roundHtml = rounds
    .map((row, index) => {
      const n = String(index + 1).padStart(2, "0");
      return `<li class="gs-round gs-round-${escapeText(row.kind || "open")}">
        <span class="gs-round-n" aria-hidden="true">${n}</span>
        <div class="gs-round-copy">
          <p class="gs-round-title">${escapeText(row.title || "")}</p>
          <p class="gs-round-blurb">${escapeText(row.blurb || "")}</p>
        </div>
      </li>`;
    })
    .join("");
  const orbit = people.length > 0 && people.length <= 12;
  const castHtml = people
    .map((row, index) => {
      const face = nameWithAvatar(row.codename || "Student", row.character);
      return `<li class="gs-cast-chip" style="--i:${index};--n:${people.length}">${face}</li>`;
    })
    .join("");
  gameShowWelcomeEl.innerHTML = `
    <div class="gs-banner" role="heading" aria-level="1">
      <p class="gs-kicker">Welcome to the</p>
      <h2 class="gs-title">${title}</h2>
    </div>
    <p class="gs-subtitle">
      <span class="gs-code"><span class="gs-code-label">Class</span> ${classCode}</span>
      <span class="gs-code"><span class="gs-code-label">Lesson</span> ${lessonCode}</span>
    </p>
    <ol class="gs-rounds">${roundHtml}</ol>
    <div class="gs-cast ${orbit ? "is-orbit" : "is-marquee"}" aria-label="Who is here">
      <p class="gs-cast-kicker">${people.length ? "In the room" : "Waiting for classmates…"}</p>
      <ul class="gs-cast-list">${castHtml || `<li class="gs-cast-empty">Avatars appear as students join.</li>`}</ul>
    </div>`;
  gameShowWelcomeEl.hidden = false;
}

/**
 * Show or hide Retry. Global ``button`` CSS overrides the hidden attribute.
 * @param {boolean} visible
 */
function setStudentRetryVisible(visible) {
  const retry = document.getElementById("student-reconnect-retry");
  if (!(retry instanceof HTMLElement)) return;
  retry.hidden = !visible;
  retry.classList.toggle("hidden", !visible);
}

/**
 * Paint the one student strip. Does not clear the question stack or navigate.
 * @param {"ok"|"pending"|"busy"|"stuck"} mode
 */
function paintStudentReconnect(mode) {
  const el = document.getElementById("student-reconnect");
  const copy = el?.querySelector(".live-reconnect-copy");
  if (mode === "ok") {
    if (el instanceof HTMLElement) {
      el.hidden = true;
      el.classList.remove("is-stale-pill");
    }
    if (copy) copy.textContent = "Reconnecting…";
    setStudentRetryVisible(false);
    return;
  }
  if (el instanceof HTMLElement) {
    el.hidden = false;
    el.classList.toggle(
      "is-stale-pill",
      mode === "pending" && !studentNewsFetch
    );
  }
  if (copy) {
    copy.textContent =
      mode === "pending" && studentNewsFetch
        ? CATCHING_UP_COPY
        : mode === "pending"
          ? studentStalePillCopy(studentStalePillContext())
          : reconnectCopy(mode);
  }
  setStudentRetryVisible(mode === "stuck");
}

/**
 * Clear soft-strip timers without scheduling a poll.
 */
function clearStudentFeelTimers() {
  if (studentPendingTimer) window.clearTimeout(studentPendingTimer);
  if (studentStuckTimer) window.clearTimeout(studentStuckTimer);
  studentPendingTimer = 0;
  studentStuckTimer = 0;
}

/**
 * Show user-tap Retry once the outage has lasted ~4s.
 */
function armStudentStuckTimer() {
  if (studentStuckTimer) window.clearTimeout(studentStuckTimer);
  if (!studentOutageStartedAt) return;
  const wait = Math.max(0, RECONNECT_STUCK_MS - (Date.now() - studentOutageStartedAt));
  studentStuckTimer = window.setTimeout(() => {
    studentStuckTimer = 0;
    if (!studentOutageStartedAt) return;
    paintStudentReconnect("stuck");
  }, wait);
}

/**
 * Hide the strip and let the next poll use the healthy interval.
 */
/**
 * Clear reconnect chrome. Backoff resets only after two fast polls (MCK-596).
 * @param {{resetBackoff?: boolean}} [opts]
 */
function clearStudentOutage(opts = {}) {
  // A good /state means the visit is signed in again; ink may post (MCK-75).
  studentBoardSignedOut = false;
  studentOutageStartedAt = 0;
  if (opts.resetBackoff) {
    studentBackoffMs = 0;
    studentFastStreak = 0;
  }
  studentNewsFetch = false;
  clearStudentFeelTimers();
  syncStudentStalePill();
  if (!studentStaleSince) studentStalePillShownAt = 0;
  void flushUnsentAnswers();
}

/**
 * Whether the student already has a server-confirmed answer on the open question.
 * @returns {boolean}
 */
function studentSubmittedCurrentQuestion() {
  const payload = lastStudentPayload;
  if (!payload || typeof payload !== "object") return false;
  if (payload.my_response) return true;
  const cards = Array.isArray(payload.active_questions) ? payload.active_questions : [];
  for (const card of cards) {
    if (card?.my_response) return true;
    const gs = card?.group_submit;
    if (gs && (gs.submitted || gs.submitted_choice || gs.submitted_order)) return true;
  }
  return false;
}

/**
 * True when an unsent draft is queued for the current question.
 * @returns {boolean}
 */
function studentHasQueuedUnsentAnswer() {
  const payload = lastStudentPayload;
  const identity = currentUnsentIdentity();
  const rows = listUnsentAnswers(unsentStore(), identity, { includeHeld: true });
  for (const row of rows) {
    if (unsentResendDecision(payload, row) === "send") return true;
  }
  return false;
}

/** @returns {{submittedConfirmed: boolean, queuedUnsent: boolean}} */
function studentStalePillContext() {
  return {
    submittedConfirmed: studentSubmittedCurrentQuestion(),
    queuedUnsent: studentHasQueuedUnsentAnswer(),
  };
}

/**
 * Begin staleness UI clock when live data stops advancing (busy/error/missed).
 * @param {number} [now]
 */
function markStudentLiveDataStale(now = Date.now()) {
  studentStaleSince = markLiveDataStale(studentStaleSince, now);
  syncStudentStalePill(now);
}

/**
 * Fresh ``/state`` applied — hide staleness (respect ~2s min visible).
 * @param {number} [now]
 */
function markStudentLiveFrameFresh(now = Date.now()) {
  studentLastFreshFrameAt = now;
  if (!studentStaleSince) return;
  const plan = staleIndicatorHidePlan(studentStalePillShownAt, now);
  const clearStale = () => {
    if (studentStaleHideTimer) window.clearTimeout(studentStaleHideTimer);
    studentStaleHideTimer = 0;
    studentStaleSince = 0;
    studentStalePillShownAt = 0;
    syncStudentStalePill(now);
  };
  if (plan.hideNow) clearStale();
  else {
    studentStaleHideTimer = window.setTimeout(clearStale, plan.deferMs);
  }
}

/**
 * Paint the neutral pill after ``STUDENT_STALENESS_PILL_MS`` without blocking input.
 */
function syncStudentStalePill(now = Date.now()) {
  const show = staleIndicatorShouldShow(
    studentStaleSince,
    now,
    STUDENT_STALENESS_PILL_MS,
  );
  if (!show) {
    if (!studentOutageStartedAt) paintStudentReconnect("ok");
    else {
      const mode = reconnectMode(studentOutageStartedAt, now, "busy");
      paintStudentReconnect(mode === "stuck" ? "stuck" : "busy");
    }
    return;
  }
  if (!studentStalePillShownAt) studentStalePillShownAt = now;
  const el = document.getElementById("student-reconnect");
  const copy = el?.querySelector(".live-reconnect-copy");
  if (el instanceof HTMLElement) {
    el.hidden = false;
    el.classList.add("is-stale-pill");
  }
  if (copy) copy.textContent = studentStalePillCopy(studentStalePillContext());
  setStudentRetryVisible(false);
  if (studentOutageStartedAt) armStudentStuckTimer();
}

/**
 * Record a successful poll RTT and update backoff (MCK-596).
 * @param {number} rttMs
 */
function noteStudentPollRtt(rttMs) {
  const health = applyPollRtt(studentBackoffMs, studentFastStreak, rttMs);
  studentBackoffMs = health.backoffMs;
  studentFastStreak = health.fastStreak;
  clearStudentOutage({ resetBackoff: health.resetBackoff });
  if (health.slowStep || studentBackoffMs > 0) scheduleStudentPoll();
}

/**
 * Paint a pushed question from the postcard, before ``/state`` returns.
 * The card is the shared stem and choices. Names and answer keys are not
 * on it. The jittered snapshot replaces this frame with team state.
 * @param {any} card
 */
function applyPushedQuestionCard(card) {
  if (!card || typeof card !== "object") return;
  const itemId = Number(card.item_id) || 0;
  if (!itemId) return;
  const content = contentFromPushedQuestionCard(card);
  if (!content) return;
  const kind = String(content.type || card.kind || "mc");
  const promptId = Number(card.prompt_id) || 0;
  const mode = String(card.mode || "individual");
  /** @type {any} */
  const item = {
    id: itemId,
    status: "active",
    kind: "question",
    response_mode: mode,
    prompt: { id: promptId, kind, payload: content },
    content,
    can_submit: mode === "individual",
  };
  if (mode === "group_submit") {
    item.group_submit = { choice: "", why: "", my_pick: "" };
    if (String(card.flow || "") === "pick_then_agree") {
      item.group_submit.flow = "pick_then_agree";
      item.group_submit.pick_step = true;
    }
    if (kind === "rank" && card.rank_mode) {
      item.group_submit.rank_mode = String(card.rank_mode);
    }
  }
  const prior =
    lastStudentPayload && typeof lastStudentPayload === "object"
      ? lastStudentPayload
      : {};
  const active = Array.isArray(prior.active_questions)
    ? prior.active_questions.filter((row) => Number(row?.id) !== itemId)
    : [];
  const payload = {
    ...prior,
    active_questions: [item, ...active],
    prompt: item.prompt,
  };
  lastStudentPayload = payload;
  paintLifecycleQuestionStack(payload);
  paintPrompt(payload);
  // MCK-522: publish-to-paint timing starts at the postcard's server stamp.
  liveTiming.notePush(card);
}

/**
 * Paint a question or whiteboard show/hide from the postcard.
 * Does not fetch ``/state``. A later full snapshot drops the override.
 * @param {any} event
 */
/**
 * True when a revealed answer is this bar.
 *
 * Letters, labels, and nearby numeric values all count. A short answer
 * is never treated as a different bar.
 * @param {any} choice
 * @param {string} answer
 * @returns {boolean}
 */
function choiceMatchesRevealedAnswer(choice, answer) {
  const wanted = String(answer || "").trim();
  if (!wanted) return false;
  const label = String(choice?.label ?? "").trim();
  const id = String(choice?.id ?? "").trim();
  if (label === wanted || id === wanted) return true;
  if (label.toUpperCase() === wanted.toUpperCase() || id.toUpperCase() === wanted.toUpperCase()) {
    return true;
  }
  const left = Number(wanted);
  const right = Number(String(label).replace(/^≈/, ""));
  if (!Number.isFinite(left) || !Number.isFinite(right)) return false;
  return Math.abs(left - right) <= Math.max(0.05, Math.abs(left) * 0.02);
}

/**
 * Mark or clear the correct bar on a tally the phone already has.
 *
 * Does not fetch results. Hiding removes every key field.
 * @param {any} results
 * @param {boolean} reveal
 * @param {string} answer
 */
function applyResultsViewToTally(results, reveal, answer) {
  if (!results || typeof results !== "object") return;
  const choices = Array.isArray(results.choices) ? results.choices : [];
  if (!reveal) {
    for (const choice of choices) {
      if (choice && typeof choice === "object") delete choice.correct;
    }
    delete results.correct;
    delete results.correct_answer;
    delete results.correct_value;
    delete results.correct_ids;
    delete results.key;
    delete results.answer_key;
    delete results.tolerance;
    delete results.tolerance_kind;
    return;
  }
  // An order change while the answer is already showing does not repeat it.
  if (!answer) return;
  for (const choice of choices) {
    if (!choice || typeof choice !== "object") continue;
    choice.correct = choiceMatchesRevealedAnswer(choice, answer);
  }
  if (String(results.kind || "") === "numeric") results.correct_value = answer;
}

/**
 * Move one lifecycle row from active to closed without dropping the card.
 *
 * @param {any} payload
 * @param {string} itemId
 */
function promoteStudentItemToClosed(payload, itemId) {
  if (!payload || !itemId) return;
  let subject = null;
  const active = Array.isArray(payload.active_questions)
    ? payload.active_questions
    : [];
  payload.active_questions = active.filter((row) => {
    if (String(row?.id || "") !== itemId) return true;
    subject = row;
    return false;
  });
  if (!subject) return;
  subject.status = "closed";
  subject.can_submit = false;
  if (!Array.isArray(payload.closed_results)) payload.closed_results = [];
  if (
    !payload.closed_results.some((row) => String(row?.id || "") === itemId)
  ) {
    payload.closed_results.push(subject);
  }
}

/**
 * Apply one class-wide Show answer, order, Minimize, or Close postcard in place.
 *
 * The event is the order mode and the reveal flag. The answer is used
 * only when this postcard includes it. ``minimized`` is applied only when
 * this postcard includes it. ``closed`` locks the card on the same
 * surface without a ``/state`` refetch.
 * @param {any} event
 */
function applyResultsView(event) {
  if (!lastStudentPayload || !event) return;
  const itemId = String(event.item_id || "");
  if (!itemId) return;
  const reveal = Number(event.reveal) === 1 || event.reveal === true;
  const order = event.order === "ranked" ? "ranked" : "default";
  const answer = reveal ? String(event.answer || "") : "";
  const hasMinimized = Object.prototype.hasOwnProperty.call(event, "minimized");
  const minimized = Number(event.minimized) === 1 || event.minimized === true;
  const isClosed =
    Number(event.closed) === 1 || event.closed === true;
  if (hasMinimized) studentReopenedMinimized.delete(itemId);
  for (const key of ["active_questions", "closed_results", "live_items"]) {
    const rows = lastStudentPayload[key];
    if (!Array.isArray(rows)) continue;
    for (const item of rows) {
      if (String(item?.id || "") !== itemId) continue;
      item.show_answer = reveal;
      item.results_order = order;
      if (hasMinimized) item.students_minimized = minimized;
      if (isClosed) {
        item.status = "closed";
        item.can_submit = false;
        const closedId = Number(item.id) || 0;
        if (closedId) {
          rankEditing.delete(closedId);
          rankLocalDrafts.delete(closedId);
          liveCardDrafts.delete(`${closedId}:individual`);
          liveCardDrafts.delete(`${closedId}:group`);
          liveCardDrafts.delete(`${closedId}:group-pick`);
          groupSubmitFloors.delete(closedId);
        }
      }
      applyResultsViewToTally(item.results, reveal, answer);
    }
  }
  if (isClosed) {
    promoteStudentItemToClosed(lastStudentPayload, itemId);
    const rows = [
      ...(lastStudentPayload.active_questions || []),
      ...(lastStudentPayload.closed_results || []),
    ];
    const closedItem = rows.find((row) => String(row?.id || "") === itemId);
    const promptId = Number(closedItem?.prompt?.id) || 0;
    if (promptId) void lockStudentQuestionBoardClosed(promptId);
  }
  paintLifecycleQuestionStack(lastStudentPayload);
  liveTiming.noteResultsView(event);
}

function applySurfaceShow(event) {
  const surface = String(event?.surface || "");
  const mode = String(event?.mode || "none");
  const itemId = String(event?.item_id || "");
  if (surface !== "questions" && surface !== "canvas") return;
  const prior =
    lastStudentPayload && typeof lastStudentPayload === "object"
      ? lastStudentPayload
      : {};
  /** @type {any} */
  const next = { ...prior };
  const teacher = { ...(prior.teacher_state || {}) };
  const view = { ...(teacher.student_view || {}) };
  if (!itemId) view[surface] = mode;
  teacher.student_view = view;
  next.teacher_state = teacher;
  if (surface === "questions") {
    if (!itemId) next.surface_questions_mode = mode;
    if (itemId && mode === "none") {
      const active = Array.isArray(prior.active_questions) ? prior.active_questions : [];
      next.active_questions = active.filter((row) => {
        const id = String(row?.id || "");
        const key = String(row?.item_id || row?.payload?.item_id || "");
        return id !== itemId && key !== itemId;
      });
      if (!next.active_questions.length) next.surface_questions_mode = "none";
    }
  }
  if (surface === "canvas") next.surface_canvas_mode = mode;
  lastStudentPayload = next;
  applyTeacherProjection(next);
  if (surface === "canvas" && boardFeature) kickStudentBoardDelta(true);
}

/**
 * Full ``/state`` after a push, in this tab's bucket.
 * Thirty phones do not share one instant. A timer already waiting is kept.
 */
function scheduleNewsState() {
  studentQuiet.change();
  if (studentNewsTimer) return;
  studentNewsTimer = window.setTimeout(() => {
    studentNewsTimer = 0;
    studentNewsFetch = true;
    void tick();
  }, newsStateDelayMs());
}

/**
 * Paint this student's engagement chip from a submit reply or news event.
 * Leaves paintMe alone so a live poll cannot overwrite a just-submitted score
 * with a stale fraction. Tenths are kept so a vote bonus can flash.
 * @param {{engagement?: string, group_engagement?: string}} data
 */
function applySelfEngagement(data) {
  if (!engagementEpochAdvances(data)) return;
  if (isEngagementFraction(data?.engagement)) {
    paintEngagementChip(data.engagement, data);
    if (lastStudentPayload?.me) {
      lastStudentPayload.me.engagement = String(data.engagement);
      if (data.engagement_epoch) {
        lastStudentPayload.me.engagement_epoch = String(data.engagement_epoch);
      }
      if (data.engagement_rev != null) {
        lastStudentPayload.me.engagement_rev = Number(data.engagement_rev);
      }
    }
  }
  if (isEngagementFraction(data?.group_engagement) && meGroupEngagementEl) {
    meGroupEngagementEl.textContent = String(data.group_engagement);
    if (lastStudentPayload?.me) {
      lastStudentPayload.me.group_engagement = String(data.group_engagement);
    }
  }
  noteEngagementEpoch(data);
}

/**
 * Open the student SSE tap once the hydrate names the session.
 * Busy paints the soft strip. The wire never reloads the page.
 * @param {number} sessionId
 */
function ensureStudentNewsWire(sessionId) {
  const sid = Number(sessionId) || 0;
  if (!sid) return;
  if (studentNewsWire && studentNewsWire.sessionId === sid) return;
  if (studentNewsWire) studentNewsWire.stop();
  studentNewsWire = connectLiveNewsWire(sid, {
    onNews(event) {
      // MCK-627: a fresh stream replays the ring. A postcard this screen
      // already holds (at or below the last /state's tip) is not painted
      // again. Ids arrive in order, so each one moves the floor up.
      const replayed =
        SNAPSHOT_KINDS.has(String(event?.type || "")) && stampChain.isCovered(event?.news_id);
      stampChain.noteApplied(event?.news_id);
      if (replayed) return;
      if (event && event.type === "google_slide") {
        if (!slidesImportFeature) return;
        applyStudentGoogleSlide({
          attached: true,
          shared: Number(event.shared) === 1,
          index: Number(event.index) || 0,
          page_number: (Number(event.index) || 0) + 1,
          page_count: Number(event.page_count) || 0,
          image_url: Number(event.shared) === 1 ? String(event.image_url || "") : "",
          rev: Number(event.rev) || 0,
        });
        return;
      }
      if (event && event.type === "engagement_self") {
        const meId = Number(lastStudentPayload?.me?.id) || 0;
        if (Number(event.student_id) !== meId) return;
        applySelfEngagement({
          ...event,
          live_session_id: event.live_session_id ?? lastStudentPayload?.live_session_id,
          live_run_key: event.live_run_key ?? lastStudentPayload?.live_run_key,
        });
        return;
      }
      if (event && (event.type === "board_ink" || event.type === "board_show")) {
        if (event.type === "board_show") {
          const shownKey = String(event.board_key || "");
          if (shownKey === "all") {
            noteBoardShow("");
            noteBoardShowAll(true);
            scheduleBoardShowFetch();
            return;
          }
          noteBoardShowAll(false);
          noteBoardShow(shownKey);
          if (Object.prototype.hasOwnProperty.call(event, "board")) {
            syncPollFromPayload(document, { class_board: event.board });
            syncClassBoard({ class_board: event.board });
          } else if (shownKey) {
            scheduleBoardShowFetch();
          }
          return;
        }
        if (boardFeature) kickStudentBoardDelta(true);
        return;
      }
      if (event && event.type === "group_state") {
        applyGroupStatePush(event);
        return;
      }
      if (event && event.type === "results_view") {
        applyResultsViewPush(event);
        return;
      }
      if (event && event.type === "surface_show") {
        // Show/hide is a class stamp field. A whole-surface postcard carries
        // the class part; one question's hide does not, so that phone
        // rebuilds on its next poll and a missed hide never sticks.
        applySurfaceShow(event);
        pushCounts.applied("surface_show");
        swapClassPartOrRefetch(event);
        return;
      }
      // The postcard already has the stem. Full /state is spread so one
      // push does not rebuild every phone in the same instant (MCK-283).
      if (event && event.type === "prompt" && event.card) {
        if (!pushClosedItems.has(String(event.card.item_id || ""))) {
          applyPushedQuestionCard(event.card);
        }
        noteNewsRefetch("prompt");
        scheduleNewsState();
        return;
      }
      // Class-wide structural postcards wait in this tab's 0–3s bucket
      // instead of every phone calling /state inside the 40ms debounce.
      const spread = String(event?.type || "");
      if (
        spread === "state_seq" ||
        spread === "stage" ||
        spread === "slide" ||
        spread === "active_media" ||
        spread === "flags"
      ) {
        noteNewsRefetch(spread);
        scheduleNewsState();
        return;
      }
      pushCounts.fallback(spread, postcardHandling(spread));
      stampChain.markRefetch();
      studentNewsFetch = true;
      void tick();
    },
    onHello(event) {
      if (Number(event?.resync) === 1) {
        // Postcards after this tab's last id were pruned: one full reload.
        stampChain.breakContinuity();
        lastPollStamp = "";
        noteNewsRefetch("hello", true);
        scheduleNewsState();
        return;
      }
      if (Number(event?.resume) !== 1) stampChain.freshStream(event?.floor);
    },
    onBusy() {
      stampChain.breakContinuity();
      setStudentReconnectBanner(true);
    },
  });
}

/**
 * Count a postcard that cannot paint by itself; the caller schedules
 * one jittered /state.
 * @param {string} kind Postcard type, for the per-kind fallback count.
 * @param {boolean} [resync] Show "Updating…" if it takes over ~2 s.
 */
function noteNewsRefetch(kind, resync = false) {
  pushCounts.fallback(kind, resync ? "refetch:ring_gap_resync" : postcardHandling(kind));
  stampChain.markRefetch();
  if (resync) armStudentResyncLabel();
}

/**
 * MCK-627 M5: a resync keeps the last frame and inputs live. Past ~2 s a
 * muted "Updating…" sits by the class header until a /state lands.
 */
function armStudentResyncLabel() {
  if (studentResyncLabelTimer) return;
  studentResyncLabelTimer = window.setTimeout(() => {
    studentResyncLabelTimer = 0;
    const el = document.getElementById("student-updating");
    if (el instanceof HTMLElement) el.hidden = false;
  }, 2000);
}

function hideStudentResyncLabel() {
  if (studentResyncLabelTimer) window.clearTimeout(studentResyncLabelTimer);
  studentResyncLabelTimer = 0;
  const el = document.getElementById("student-updating");
  if (el instanceof HTMLElement) el.hidden = true;
}

/**
 * Forget push-closed items the server shows open again (a re-publish).
 * @param {any} data Full /state payload.
 */
function noteFullStateItems(data) {
  const rows = Array.isArray(data?.active_questions) ? data.active_questions : [];
  for (const row of rows) {
    if (String(row?.status || "") === "active") pushClosedItems.delete(String(row?.id || ""));
  }
}

/**
 * Lifecycle row for one item id on this phone, or null.
 * @param {number} itemId
 * @returns {any}
 */
function studentLifecycleRow(itemId) {
  if (!lastStudentPayload) return null;
  for (const pool of [lastStudentPayload.active_questions, lastStudentPayload.live_items, lastStudentPayload.closed_results]) {
    if (!Array.isArray(pool)) continue;
    const row = pool.find((r) => Number(r?.id) === Number(itemId));
    if (row) return row;
  }
  return null;
}

/**
 * Paint one team's card from ``group_state`` (MCK-627). The card was
 * built and projected by the server for this student; the phone only
 * places it, never computes it.
 * @param {any} event
 */
function applyGroupStatePush(event) {
  const itemId = Number(event?.item_id) || 0;
  const decision = groupStateDecision(event, {
    row: studentLifecycleRow(itemId),
    closed: pushClosedItems.has(String(itemId)),
    lastRev: groupRevs.get(itemId) || 0,
    inflight: groupTapsInFlight.has(itemId),
  });
  if (decision === "buffer") {
    const held = groupBuffered.get(itemId);
    if (!held || Number(held.group_rev) < Number(event.group_rev)) groupBuffered.set(itemId, event);
    return;
  }
  if (decision.startsWith("ignore:")) {
    pushCounts.fallback("group_state", decision);
    return;
  }
  if (decision.startsWith("refetch:")) {
    pushCounts.fallback("group_state", decision);
    stampChain.markRefetch();
    scheduleNewsState();
    return;
  }
  paintGroupCard(itemId, event.card, Number(event.group_rev) || 0);
  pushCounts.applied("group_state");
  if (event.stamp_group && stampChain.swap("g", event.stamp_group) === "gap") {
    // This phone missed a team postcard: one refetch.
    pushCounts.fallback("group_state", "chain_gap");
    stampChain.markRefetch();
    scheduleNewsState();
  }
}

/**
 * Place a server-built ``group_submit`` card on the row and repaint.
 * @param {number} itemId
 * @param {any} card
 * @param {number} rev
 */
function paintGroupCard(itemId, card, rev) {
  if (!lastStudentPayload) return;
  for (const pool of [lastStudentPayload.active_questions, lastStudentPayload.live_items]) {
    if (!Array.isArray(pool)) continue;
    const row = pool.find((r) => Number(r?.id) === itemId);
    if (row) {
      row.group_submit = mergeGroupSubmitState(row.group_submit, card);
      rememberGroupSubmitFloor(itemId, row.group_submit);
    }
  }
  if (rev) groupRevs.set(itemId, Math.max(groupRevs.get(itemId) || 0, rev));
  paintLifecycleQuestionStack(lastStudentPayload);
}

/**
 * Close, Show answer, order, or Minimize from the push (MCK-627).
 * A reveal that moves this phone's own score waits for one jittered
 * /state, so class tallies never show before the server's own score.
 * @param {any} event
 */
function applyResultsViewPush(event) {
  const itemId = String(event?.item_id || "");
  const row = studentLifecycleRow(Number(itemId));
  if (revealWaitsForServerScore(row, event)) {
    if (Number(event.closed) === 1) {
      // Close still locks this instant (MCK-615); the reveal waits.
      pushClosedItems.add(itemId);
      applyResultsView({ ...event, reveal: 0, answer: "" });
    }
    pushCounts.fallback("results_view", "reveal_own_score_from_server");
    stampChain.markRefetch();
    scheduleNewsState();
    return;
  }
  if (Number(event?.closed) === 1) pushClosedItems.add(itemId);
  applyResultsView(event);
  pushCounts.applied("results_view");
  swapClassPartOrRefetch(event);
}

/**
 * Swap the class stamp part a painted postcard carries. If this phone
 * does not hold the part it replaces (a missed postcard), one jittered
 * /state instead.
 * @param {any} event ``results_view`` or ``surface_show``.
 */
function swapClassPartOrRefetch(event) {
  if (!event?.stamp_class || stampChain.swap("c", event.stamp_class) !== "gap") return;
  pushCounts.fallback(String(event.type || ""), "chain_gap");
  stampChain.markRefetch();
  scheduleNewsState();
}

/**
 * Show or hide the calm Reconnecting… strip without wiping the last frame.
 * Busy / presence loss never reloads the page.
 * @param {boolean} visible
 */
function setStudentReconnectBanner(visible) {
  if (!visible) {
    clearStudentOutage();
    return;
  }
  if (!studentOutageStartedAt) studentOutageStartedAt = Date.now();
  const mode = reconnectMode(studentOutageStartedAt, Date.now(), "busy");
  paintStudentReconnect(mode);
  armStudentStuckTimer();
}

/**
 * True when this tab has no open news stream.
 * A slow poll while the stream is up is not a reconnect.
 * @returns {boolean}
 */
function studentStreamIsDown() {
  return !newsStreamOpen(studentNewsWire);
}

function armStudentPendingFeel() {
  if (studentPendingTimer) window.clearTimeout(studentPendingTimer);
  studentPendingTimer = 0;
  if (studentOutageStartedAt) armStudentStuckTimer();
  // MCK-596: in-flight slow polls do not paint the strip before 8s staleness.
}

/**
 * Lengthen the next automatic /state after busy/503. Never uses delay 0.
 */
/**
 * Lengthen the next automatic /state after busy/503 (MCK-596).
 * @param {number} [retryAfterMs]
 */
function noteStudentPollBusy(retryAfterMs = 0) {
  studentBackoffMs = notePollBusyBackoff(studentBackoffMs, retryAfterMs);
  markStudentLiveDataStale();
  studentFastStreak = 0;
  setStudentReconnectBanner(true);
  scheduleStudentPoll();
}

/**
 * Schedule one student /state. A pending timer is replaced by the current delay.
 */
function scheduleStudentPoll() {
  if (studentPollTimer) window.clearTimeout(studentPollTimer);
  // A tab without an open stream (shed at the stream cap, or reconnecting)
  // hears no publish postcard, so it must not wait the slow 20s net.
  // After End / celebrate nothing can publish, so the poll slows right down.
  // Healthy delays are jittered so shed tabs do not re-align (MCK-88).
  const ms = scheduledPollDelayMs(
    studentBackoffMs,
    studentFallbackPollMs(studentNewsWire, studentSessionIsOver, Math.random(), studentQuiet.count)
  );
  studentPollTimer = window.setTimeout(() => {
    studentPollTimer = 0;
    void tick();
  }, ms);
}

/**
 * User Retry: reset busy backoff to 0 and fetch /state now.
 * If a poll is in flight, abort it and send exactly one replacement.
 * A second tap inside ``STUDENT_RETRY_FLOOR_MS`` is ignored.
 * Does not reload.
 */
function reissueStudentStateOnce() {
  const now = Date.now();
  if (lastStudentManualRetryAt >= 0 && now - lastStudentManualRetryAt < STUDENT_RETRY_FLOOR_MS) {
    return;
  }
  lastStudentManualRetryAt = now;
  studentBackoffMs = 0;
  studentQuiet.change();
  studentManualRetry = true;
  if (studentPollInFlight) {
    if (studentStateAbort) {
      try {
        studentStateAbort.abort();
      } catch (_err) {
        /* already finished */
      }
    }
    studentPollQueued = true;
  }
  if (studentPollTimer) {
    window.clearTimeout(studentPollTimer);
    studentPollTimer = 0;
  }
  document.dispatchEvent(new CustomEvent("lloves-live-retry"));
  if (!studentPollInFlight) void tick();
}

if (window.__llovesLiveLinkOk === false) setStudentReconnectBanner(true);
document.addEventListener("lloves-live-link", (event) => {
  const ok = Boolean(event.detail && event.detail.ok);
  if (ok && studentBackoffMs > 0) return;
  setStudentReconnectBanner(!ok);
});

let liveTimingPortalProbeSent = false;

/**
 * Once per tab, tell live timing whether Sentry can emit client spans.
 */
function maybeNoteLivePortalProbe() {
  if (liveTimingPortalProbeSent) return;
  liveTimingPortalProbeSent = true;
  const dsn = document.querySelector('meta[name="lloves-sentry-dsn"]')?.getAttribute?.("content")?.trim();
  const rateRaw = document
    .querySelector('meta[name="lloves-sentry-live-rate"]')
    ?.getAttribute?.("content")
    ?.trim();
  const rate = rateRaw === "" || rateRaw == null ? NaN : Number(rateRaw);
  liveTiming.notePortalProbe({
    hasSdk: typeof globalThis.Sentry?.startInactiveSpan === "function",
    hasDsn: Boolean(dsn),
    liveRate: rate,
  });
}

/**
 * Fetch and paint /api/student/state.
 * One poll is in flight. A fallback tick that overlaps it coalesces.
 * Busy / shed JSON keeps the last frame, backs off, and does not navigate.
 * LiveNewsWire calls this for a light catch-up. It does not reload.
 */
/**
 * Warm HTTP cache when the prefetch channel changes.
 * @param {string} channel
 */
async function maybeRefreshLivePrefetch(channel) {
  const token = String(channel || "").trim();
  if (!token || token === lastPrefetchCh) return;
  lastPrefetchCh = token;
  await fetchLivePrefetchCards();
}

async function tick() {
  if (studentPollInFlight) {
    studentPollQueued = true;
    return;
  }
  studentPollInFlight = true;
  armStudentPendingFeel();
  // MCK-183: a throw after the response parsed is a paint bug, not a
  // network blip. It still shows the reconnect strip, and it now reports.
  let statePainting = false;
  try {
    const params = new URLSearchParams();
    if (lastStateSeq >= 0) params.set("seq", String(lastStateSeq));
    const stampFields = stampChain.pollFields(lastPollStamp, Date.now());
    if (stampFields.stamp) params.set("stamp", stampFields.stamp);
    if (stampFields.parts) params.set("parts", stampFields.parts);
    if (stampFields.valve) pushCounts.fallback("valve", "valve_180s");
    if (lastPrefetchCh) params.set("prefetch_ch", lastPrefetchCh);
    if (lastTallyTouch) params.set("tally_touch", lastTallyTouch);
    if (lastSlideRev != null) params.set("slide_rev", String(lastSlideRev));
    if (engagementGuard.snapshot().rev >= 0) params.set("engagement_rev", String(engagementGuard.snapshot().rev));
    const qs = params.toString() ? `?${params}` : "";
    const pollSentAt = Date.now();
    studentStateAbort = typeof AbortController === "function" ? new AbortController() : null;
    const fetchInit = visitFetchInit(
      studentStateAbort ? { signal: studentStateAbort.signal } : {}
    );
    const abortTimer = armStudentStateAbort(studentStateAbort);
    let res;
    try {
      res = await fetch(`/api/student/state${qs}`, fetchInit);
    } catch (err) {
      if (studentStateAbort?.signal?.aborted) {
        if (!studentManualRetry) noteStudentPollBusy(0);
        return;
      }
      throw err;
    } finally {
      if (abortTimer) window.clearTimeout(abortTimer);
      studentStateAbort = null;
    }
    const pollReceivedAt = Date.now();
    const pollRttMs = pollReceivedAt - pollSentAt;
    const retryAfterMs = retryAfterMsFromResponse(res, pollReceivedAt);
    if (!res.ok) {
      setStudentReconnectBanner(true);
      noteStudentPollBusy(retryAfterMs);
      return;
    }
    const data = await res.json();
    // MCK-522: one clock-offset sample per poll, for publish-to-paint timing.
    liveTiming.noteClock(pollSentAt, pollReceivedAt, data && data.server_ms);
    statePainting = true;
    if (data && (data.error === "state unavailable" || isLiveStateBusy(data))) {
      // A pushed question is already painted. Retry the snapshot in this
      // tab's bucket instead of the 20s safety net, a few times, then
      // fall back. That retry is not a class-wide instant reload.
      if (studentNewsFetch && studentNewsTries < 4) {
        studentNewsTries += 1;
        if (studentNewsTimer) window.clearTimeout(studentNewsTimer);
        studentNewsTimer = 0;
        scheduleNewsState();
        return;
      }
      setStudentReconnectBanner(true);
      noteStudentPollBusy(retryAfterMs);
      return;
    }
    // The state route also refreshes presence, so the heartbeat can skip a
    // beat that a fresh /state already covered (student-live-session.js).
    window.__llovesLastStateOkAt = Date.now();
    if (!shouldApplyLiveSnapshot(data, lastStateSeq < 0 ? 0 : lastStateSeq)) {
      noteStudentPollRtt(pollRttMs);
      markStudentLiveFrameFresh();
      setStudentReconnectBanner(false);
      return;
    }
    hideStudentResyncLabel();
    if (data.unchanged) {
      studentQuiet.quiet();
      studentNewsTries = 0;
      if (data.stamp) lastPollStamp = String(data.stamp);
      stampChain.noteState(data.stamp_parts, newsStreamOpen(studentNewsWire), Date.now(), false, data.news_tip);
      if (data.engagement_rev != null) adoptPolledEngagementRev(data);
      if (data.prefetch_ch) void maybeRefreshLivePrefetch(String(data.prefetch_ch));
      if (data.state_seq != null) lastStateSeq = Number(data.state_seq);
      const nextTally = data.tally_touch ? String(data.tally_touch) : lastTallyTouch;
      if (
        nextTally &&
        nextTally !== lastTallyTouch &&
        Array.isArray(data.active_questions) &&
        data.active_questions.length &&
        lastStudentPayload
      ) {
        lastTallyTouch = nextTally;
        lastStudentPayload = mergeActiveTallyPatches(
          lastStudentPayload,
          data.active_questions,
        );
        paintPollTotalsBelowFeedback(lastStudentPayload);
        paintLifecycleQuestionStack(lastStudentPayload);
        // MCK-522: classmate's answer landing to this table repainting.
        liveTiming.noteTallyPatch(data);
      } else if (data.tally_touch) {
        lastTallyTouch = String(data.tally_touch);
      }
      if (data.google_slide) applyStudentGoogleSlide(data.google_slide);
      if (data.live_session_id && data.status !== "ended") {
        ensureStudentNewsWire(data.live_session_id);
      }
      if (data.me && engagementEpochAdvances(data)) {
        applySelfEngagement({
          engagement: data.me.engagement,
          group_engagement: data.me.group_engagement,
          engagement_rev: data.engagement_rev,
          engagement_epoch: data.me.engagement_epoch || data.engagement_epoch,
          live_session_id: data.live_session_id,
          live_run_key: data.live_run_key,
        });
      }
      studentNewsWire?.noteSeq(lastStateSeq);
      noteStudentPollRtt(pollRttMs);
      markStudentLiveFrameFresh();
      setStudentReconnectBanner(false);
      return;
    }
    if (data.stamp) lastPollStamp = String(data.stamp);
    stampChain.noteState(data.stamp_parts, newsStreamOpen(studentNewsWire), Date.now(), true, data.news_tip);
    noteFullStateItems(data);
    if (data.engagement_rev != null) adoptPolledEngagementRev(data);
    if (data.tally_touch != null) lastTallyTouch = String(data.tally_touch);
    seedTallyTouchOptIn(data);
    studentNewsTries = 0;
    studentQuiet.change();
    studentSessionIsOver = studentSessionOver(data);
    if (data.live_session_id && data.status !== "ended") {
      ensureStudentNewsWire(data.live_session_id);
    }
    if (
      (data.status === "ended" || data.status === "waiting")
      && !data.celebrate
    ) {
      paintCelebrate({ celebrate: false });
    }
    if (studentSessionOver(data) || data.status === "ended") {
      clearAllDockedQuestionKeys();
    }
    if (
      data.redirect &&
      data.redirect !== "/student/home" &&
      !data.celebrate &&
      !data.retry &&
      !isLiveStateBusy(data)
    ) {
      if (data.status === "ended" || studentSessionOver(data)) {
        document.documentElement.dataset.liveClearCache = "1";
        void clearLiveQuestionHttpCache();
      }
      location.href = data.redirect;
      return;
    }
    const prevSeq = lastStateSeq;
    if (data.live_run_key) {
      document.documentElement.dataset.liveRunKey = String(data.live_run_key);
    }
    if (data.live_session_id) {
      document.documentElement.dataset.liveSessionId = String(data.live_session_id);
    }
    lastStudentPayload = applyGroupSubmitFloors(data);
    applyTeacherProjection(lastStudentPayload);
    studentNewsWire?.noteSeq(lastStateSeq);
    applyLayout(data);
    paintCelebrate(data);
    if (data.celebrate) {
      // MCK-607: reconcile the chip from the server's final tier1 at End.
      paintMe(data);
      paintAnsweredStackChrome([], [], data);
      if (liveQuestionStack instanceof HTMLElement) {
        liveQuestionStack.hidden = true;
        if (liveQuestionStackBody instanceof HTMLElement) {
          liveQuestionStackBody.innerHTML = "";
        }
      }
      if (studentQuestionDock instanceof HTMLElement) {
        studentQuestionDock.hidden = true;
        studentQuestionDock.innerHTML = "";
      }
      const minimized = document.getElementById("student-minimized-host");
      if (minimized instanceof HTMLElement) {
        minimized.hidden = true;
        minimized.innerHTML = "";
      }
      if (promptShell instanceof HTMLElement) {
        promptShell.hidden = true;
        promptShell.innerHTML = "";
      }
      if (questionFrame instanceof HTMLElement) questionFrame.hidden = true;
      for (const paneId of ["media-pane", "canvas-pane", "slides-pane", "game-show-welcome"]) {
        const pane = document.getElementById(paneId);
        if (pane instanceof HTMLElement) pane.hidden = true;
      }
      if (data.prefetch_ch) void maybeRefreshLivePrefetch(String(data.prefetch_ch));
      if (data.status === "ended" || data.celebrate) {
        document.documentElement.dataset.liveClearCache = "1";
        void clearLiveQuestionHttpCache();
      }
      maybeNoteLivePortalProbe();
      noteStudentPollRtt(pollRttMs);
      markStudentLiveFrameFresh();
      setStudentReconnectBanner(false);
    } else {
    paintGameShowWelcome(data);
    paintStudentCanvas(data);
    paintWhiteboardReopenCue(data);
    paintDisplayTime(data);
    paintMe(data);
    paintMyTeam(data);
    paintBoard(data);
    maybeScorePops(data);
    paintGamificationWinner(data);
    paintRoundBanner(data);
    paintMedia(data);
    paintMeetCue(data);
    // MCK-26: teacher "Eyes up" pause rides the same teacher_state.
    paintEyesUp(data);
    const promptId = data.prompt && data.prompt.id != null ? Number(data.prompt.id) : null;
    const meetSig = data.prompt
      ? `${promptId}:${(data.prompt.payload && data.prompt.payload.step) || ""}:${
          (data.prompt.payload && data.prompt.payload.chain_index) || ""
        }`
      : "";
    const seqChanged = lastStateSeq !== prevSeq;
    const summarySig = studentSummarySig(data);
    if (
      seqChanged ||
      promptId !== lastPromptId ||
      meetSig !== lastMeetSig ||
      summarySig !== lastSummarySig ||
      (data.my_response && promptShell && !promptShell.hidden)
    ) {
      paintPrompt(data);
    } else if (!data.prompt) {
      paintPrompt(data);
    }
    if (![...activePaneDrags].some((el) => el.classList.contains("student-live-card"))) {
      paintLifecycleQuestionStack(data);
    }
    // MCK-522: a full snapshot is painted; finish any publish waiting on it.
    liveTiming.noteSnapshot(data);
    if (data.prefetch_ch) void maybeRefreshLivePrefetch(String(data.prefetch_ch));
    if (data.status === "ended" || data.celebrate) {
      document.documentElement.dataset.liveClearCache = "1";
      void clearLiveQuestionHttpCache();
    }
    maybeNoteLivePortalProbe();
    noteStudentPollRtt(pollRttMs);
      markStudentLiveFrameFresh();
      setStudentReconnectBanner(false);
    }
  } catch (_err) {
    if (statePainting) window.llovesSentryReport?.(_err, "student-state-paint");
    setStudentReconnectBanner(true);
    noteStudentPollBusy(0);
  } finally {
    studentPollInFlight = false;
    studentNewsFetch = false;
    const queued = studentPollQueued;
    studentPollQueued = false;
    studentManualRetry = false;
    // Busy already scheduled the next poll. Do not stampede another /state.
    // A manual Retry has backoff 0, so the one replacement runs now.
    if (queued && studentBackoffMs <= 0) return tick();
    if (!studentPollTimer) scheduleStudentPoll();
  }
}

document.getElementById("student-reconnect-retry")?.addEventListener("click", () => {
  reissueStudentStateOnce();
});

window.addEventListener("online", () => {
  // A Wi-Fi return should send the stored answer now. Waiting for the
  // backed-off /state poll left the calm line up after the link was back.
  studentOutageStartedAt = 0;
  void flushUnsentAnswers();
  reissueStudentStateOnce();
});

document.addEventListener("visibilitychange", () => {
  if (document.visibilityState !== "visible" || studentPollInFlight) return;
  if (studentBackoffMs > 0 || studentStaleSince) reissueStudentStateOnce();
});
document.getElementById("live-response")?.addEventListener(
  "pointerdown",
  () => {
    if (studentPollInFlight) return;
    if (studentBackoffMs > 0 || studentStaleSince) reissueStudentStateOnce();
  },
  { passive: true }
);

document.getElementById("live-response")?.addEventListener("keydown", (event) => {
  const row = event.target instanceof Element ? event.target.closest("[data-rank-id]") : null;
  if (!(row instanceof HTMLElement)) return;
  const card = row.closest("[data-live-card-id]");
  if (!(card instanceof HTMLElement)) return;
  const list = row.parentElement;
  if (event.key === "Enter") {
    event.preventDefault();
    row.click();
    return;
  }
  if (event.key === "Escape" && row.dataset.rankGrabbed === "1") {
    event.preventDefault();
    const domIds = String(card.dataset.rankDomSnapshot || "").split(",").filter(Boolean);
    const badgeIds = String(card.dataset.rankOrderSnapshot || "").split(",").filter(Boolean);
    if (list) {
      domIds.forEach((id) => {
        const node = list.querySelector(`[data-rank-id="${CSS.escape(id)}"]`);
        if (node) list.appendChild(node);
      });
    }
    paintRankOrder(card, badgeIds);
    syncRankGate(card);
    row.dataset.rankGrabbed = "0";
    row.classList.remove("is-grabbed");
    return;
  }
  if (event.key === " ") {
    event.preventDefault();
    if (row.dataset.rankGrabbed === "1") {
      row.dataset.rankGrabbed = "0";
      row.classList.remove("is-grabbed");
      const visual = [...card.querySelectorAll("[data-rank-id]")].map(
        (el) => el.getAttribute("data-rank-id") || ""
      );
      paintRankOrder(card, visual);
      syncRankGate(card);
      if (card.querySelector("[data-rank-shared]")) {
        const itemId = Number(card.dataset.liveCardId) || 0;
        if (itemId) rankLocalDrafts.set(itemId, visual.map((id) => String(id)));
        void postRankDraft(card, { order: visual });
      }
      return;
    }
    card.dataset.rankDomSnapshot = [...card.querySelectorAll("[data-rank-id]")]
      .map((el) => el.getAttribute("data-rank-id") || "")
      .join(",");
    card.dataset.rankOrderSnapshot = rankOrderFromCard(card).join(",");
    row.dataset.rankGrabbed = "1";
    row.classList.add("is-grabbed");
    return;
  }
  if ((event.key === "ArrowUp" || event.key === "ArrowDown") && row.dataset.rankGrabbed === "1" && list) {
    event.preventDefault();
    const sibling = event.key === "ArrowUp" ? row.previousElementSibling : row.nextElementSibling;
    if (!(sibling instanceof HTMLElement) || !sibling.hasAttribute("data-rank-id")) return;
    if (event.key === "ArrowUp") list.insertBefore(row, sibling);
    else list.insertBefore(sibling, row);
  }
});

const minimizedLayoutQuery =
  typeof window.matchMedia === "function"
    ? window.matchMedia("(max-width: 719.98px)")
    : null;
minimizedLayoutQuery?.addEventListener?.("change", () => {
  if (lastStudentPayload) paintLifecycleQuestionStack(lastStudentPayload);
});

document.getElementById("live-response")?.addEventListener("click", (event) => {
  const dismissSurface = event.target.closest("[data-dismiss-surface]");
  if (dismissSurface instanceof HTMLButtonElement) {
    event.preventDefault();
    dockedLiveCardKeys.add(`surface:${dismissSurface.dataset.dismissSurface || ""}`);
    if (lastStudentPayload) {
      applyTeacherProjection(lastStudentPayload);
      paintMedia(lastStudentPayload);
      paintLifecycleQuestionStack(lastStudentPayload);
    }
    return;
  }
  if (
    event.target.closest("[data-pane-drag]") &&
    !event.target.closest("button")
  ) {
    event.preventDefault();
    return;
  }
  const helpButton = event.target.closest("[data-group-help]");
  if (helpButton instanceof HTMLButtonElement) {
    event.preventDefault();
    const popId = helpButton.getAttribute("aria-controls") || "";
    const pop = popId ? document.getElementById(popId) : null;
    const open = helpButton.getAttribute("aria-expanded") !== "true";
    helpButton.setAttribute("aria-expanded", open ? "true" : "false");
    if (pop instanceof HTMLElement) pop.hidden = !open;
    return;
  }
  const rankChange = event.target.closest("[data-rank-change]");
  if (rankChange instanceof HTMLButtonElement) {
    const card = rankChange.closest("[data-live-card-id]");
    if (card instanceof HTMLElement && !lifecycleCardClosedForInput(card)) {
      const itemId = Number(card.dataset.liveCardId) || 0;
      rankEditing.add(itemId);
      if (itemId && !rankLocalDrafts.has(itemId)) {
        const pools = [
          lastStudentPayload?.active_questions,
          lastStudentPayload?.live_items,
        ];
        let group = {};
        for (const pool of pools) {
          if (!Array.isArray(pool)) continue;
          const row = pool.find((item) => Number(item?.id) === itemId);
          if (row) {
            group = row.group_submit || {};
            break;
          }
        }
        const seed = Array.isArray(group.order) && group.order.length
          ? group.order
          : group.submitted_order || [];
        rankLocalDrafts.set(itemId, seed.map((id) => String(id)));
      }
      if (lastStudentPayload) paintLifecycleQuestionStack(lastStudentPayload);
    }
    return;
  }
  const raceLock = event.target.closest("[data-race-lock]");
  if (raceLock instanceof HTMLButtonElement) {
    const card = raceLock.closest("[data-live-card-id]");
    if (card instanceof HTMLElement && !raceLock.disabled) {
      raceLock.disabled = true;
      const itemId = Number(card.dataset.liveCardId) || 0;
      const order = lockOrderFromCard(card);
      if (itemId) rankLocalDrafts.delete(itemId);
      void postGroupFlow(card, "rank-agree", { agree: true, order });
    }
    return;
  }
  const raceUndo = event.target.closest("[data-race-undo]");
  if (raceUndo instanceof HTMLButtonElement) {
    const card = raceUndo.closest("[data-live-card-id]");
    if (card instanceof HTMLElement) {
      raceUndo.disabled = true;
      void postGroupFlow(card, "group-draft", { undo_last: true });
    }
    return;
  }
  const pickSend = event.target.closest("[data-group-pick-send]");
  if (pickSend instanceof HTMLButtonElement) {
    const card = pickSend.closest("[data-live-card-id]");
    const selected = card?.querySelector('[data-live-action="group-pick"] [data-live-choice].is-selected');
    if (card instanceof HTMLElement && selected instanceof HTMLButtonElement && !pickSend.disabled) {
      pickSend.disabled = true;
      void postGroupFlow(card, "group-pick", { choice: selected.getAttribute("data-live-choice") || "" });
    }
    return;
  }
  const turnPick = event.target.closest("[data-rank-turn]");
  if (turnPick instanceof HTMLButtonElement) {
    const card = turnPick.closest("[data-live-card-id]");
    if (card instanceof HTMLElement && !turnPick.disabled) {
      card.querySelectorAll("[data-rank-turn]").forEach((button) => {
        if (button instanceof HTMLButtonElement) button.disabled = true;
      });
      const block = turnPick.closest("[data-rank-turns]");
      if (block instanceof HTMLElement) block.dataset.turnPending = "1";
      void postGroupFlow(card, "rank-turn", { option_id: turnPick.getAttribute("data-rank-turn") || "" });
    }
    return;
  }
  const rankCheck = event.target.closest("[data-rank-check]");
  if (rankCheck instanceof HTMLButtonElement) {
    const card = rankCheck.closest("[data-live-card-id]");
    if (card instanceof HTMLElement && !rankCheck.disabled) {
      rankCheck.disabled = true;
      const block = rankCheck.closest("[data-rank-turns]");
      if (block instanceof HTMLElement) block.dataset.turnPending = "1";
      void postGroupFlow(card, "rank-check", {});
    }
    return;
  }
  const turnUndo = event.target.closest("[data-rank-turn-undo]");
  if (turnUndo instanceof HTMLButtonElement) {
    const card = turnUndo.closest("[data-live-card-id]");
    if (card instanceof HTMLElement) {
      turnUndo.disabled = true;
      const block = turnUndo.closest("[data-rank-turns]");
      if (block instanceof HTMLElement) block.dataset.turnPending = "1";
      void postGroupFlow(card, "rank-turn", { undo: true });
    }
    return;
  }
  const rankClear = event.target.closest("[data-rank-clear]");
  if (rankClear instanceof HTMLButtonElement) {
    const card = rankClear.closest("[data-live-card-id]");
    if (card instanceof HTMLElement && !lifecycleCardClosedForInput(card)) {
      card.querySelectorAll("[data-rank-id]").forEach((row) => {
        row.classList.remove("is-numbered");
        row.setAttribute("aria-pressed", "false");
        row.setAttribute("data-rank-place", "0");
        const badge = row.querySelector(".rank-badge");
        if (badge) {
          badge.textContent = "";
          badge.setAttribute("aria-label", "unranked");
        }
      });
      syncRankGate(card);
      if (card.querySelector("[data-rank-shared]")) {
        const itemId = Number(card.dataset.liveCardId) || 0;
        if (itemId) rankLocalDrafts.set(itemId, []);
        void postRankDraft(card, { clear: true });
      }
    }
    return;
  }
  const rankRow = event.target.closest("[data-rank-id]");
  if (rankRow instanceof HTMLElement && !event.target.closest("[data-rank-clear], [data-live-submit]")) {
    const card = rankRow.closest("[data-live-card-id]");
    if (card instanceof HTMLElement && !lifecycleCardClosedForInput(card)) {
      const id = rankRow.getAttribute("data-rank-id") || "";
      const order = toggleRankIds(rankOrderFromCard(card), id);
      paintRankOrder(card, order);
      syncRankGate(card);
      const itemId = Number(card.dataset.liveCardId) || 0;
      if (itemId && card.querySelector("[data-rank-shared]")) {
        rankLocalDrafts.set(itemId, order.map((optId) => String(optId)));
      }
      const label = rankRow.querySelector(".rank-label")?.textContent || "";
      const place = order.indexOf(id);
      const live = card.querySelector("[data-rank-live]");
      if (live) {
        live.textContent = place >= 0 ? `${label}, rank ${place + 1} of ${order.length}` : `${label}, removed`;
      }
      if (card.querySelector("[data-rank-shared]")) {
        void postRankDraft(card, { tap: id });
      }
    }
    return;
  }
  const choice = event.target.closest("[data-live-choice]");
  if (choice instanceof HTMLButtonElement) {
    const controls = choice.closest(".student-live-answer-controls");
    const choiceCard = choice.closest("[data-live-card-id]");
    if (choiceCard instanceof HTMLElement && lifecycleCardClosedForInput(choiceCard)) {
      return;
    }
    controls?.querySelectorAll("[data-live-choice]").forEach((button) => {
      button.classList.toggle("is-selected", button === choice);
    });
    const card = choice.closest("[data-live-card-id]");
    const action = controls?.getAttribute("data-live-action") || "individual";
    if (card instanceof HTMLElement) {
      const next = {
        choice: choice.getAttribute("data-live-choice") || "",
      };
      if (action === "group") {
        liveCardDrafts.set(`${Number(card.dataset.liveCardId)}:group`, next);
        syncGroupSubmitGate(card);
        queueGroupDraft(card);
      } else {
        liveCardDrafts.set(`${Number(card.dataset.liveCardId)}:${action}`, next);
        if (action === "individual") {
          syncIndividualLifecycleSubmitGate(card);
        }
        if (action === "group-pick") {
          const send = card.querySelector("[data-group-pick-send]");
          if (send instanceof HTMLButtonElement) send.disabled = false;
          if (card.querySelector("[data-mc-match]")) {
            void postGroupFlow(card, "group-pick", { choice: next.choice });
          }
        }
      }
    }
    return;
  }
  const restoreMinimized = event.target.closest("[data-restore-minimized]");
  if (restoreMinimized instanceof HTMLElement) {
    const id = String(restoreMinimized.getAttribute("data-restore-minimized") || "");
    if (id) {
      studentReopenedMinimized.add(id);
      paintLifecycleQuestionStack(lastStudentPayload || {});
    }
    return;
  }
  const dismissCard = event.target.closest("[data-dismiss-live-card]");
  if (dismissCard instanceof HTMLButtonElement) {
    event.stopPropagation();
    const floating = dismissCard.closest(".student-live-card");
    if (!(floating instanceof HTMLElement)) {
      return;
    }
    minimizeLiveQuestion(dismissCard.dataset.dismissLiveCard || "");
    if (floating.classList.contains("is-floating")) {
      floating.remove();
    }
    paintLifecycleQuestionStack(lastStudentPayload || {});
    return;
  }
  const parentPick = event.target.closest("[data-artifact-parent]");
  if (parentPick instanceof HTMLInputElement) {
    lastArtifactSliders = {
      ...lastArtifactSliders,
      parent: parentPick.getAttribute("data-artifact-parent") || "",
    };
    parentPick
      .closest(".artifact-parents")
      ?.querySelectorAll(".artifact-parent")
      .forEach((label) => {
        label.classList.toggle("is-on", label.contains(parentPick));
      });
    return;
  }
  const promptSubmit = event.target.closest(
    "#prompt-mc-submit, #prompt-numeric-submit, #prompt-share-submit, #prompt-artifact-submit"
  );
  if (promptSubmit instanceof HTMLButtonElement) {
    event.preventDefault();
    if (promptSubmit.disabled) return;
    promptSubmit.disabled = true;
    submitPromptShellAnswer(promptSubmit)
      .catch((err) => {
        const held = Boolean(err && err.unsentHeld);
        showPromptSubmitError(err instanceof Error ? err.message : "Could not submit.", { held });
        promptSubmit.disabled = false;
      });
    return;
  }
  const submit = event.target.closest("[data-live-submit]");
  const card = submit?.closest("[data-live-card-id]");
  if (!(submit instanceof HTMLButtonElement) || !(card instanceof HTMLElement)) return;
  if (submit.disabled) return;
  submit.disabled = true;
  submitLifecycleAnswer(card, submit.dataset.liveSubmit || "individual")
    .catch((err) => {
      const held = Boolean(err && err.unsentHeld);
      let note = card.querySelector(".student-live-submit-error, .student-live-unsent-pending");
      if (!note) {
        note = document.createElement("p");
        card.appendChild(note);
      }
      note.className = held ? "student-live-unsent-pending" : "student-live-submit-error";
      note.setAttribute("role", "status");
      note.textContent = held
        ? UNSENT_ANSWER_COPY
        : err instanceof Error
          ? err.message
          : "Could not submit.";
      submit.disabled = false;
    });
});
document.getElementById("live-response")?.addEventListener("input", (event) => {
  const field = event.target;
  const card = field.closest?.("[data-live-card-id]");
  const controls = field.closest?.("[data-live-action]");
  if (!(card instanceof HTMLElement) || !(controls instanceof HTMLElement)) return;
  const key = `${Number(card.dataset.liveCardId)}:${
    controls.dataset.liveAction || "individual"
  }`;
  if (field instanceof HTMLInputElement) {
    liveCardDrafts.set(key, { value: field.value });
  } else if (field instanceof HTMLTextAreaElement) {
    liveCardDrafts.set(key, { text: field.value });
    syncIndividualLifecycleSubmitGate(card);
  }
  if (field instanceof HTMLInputElement && field.hasAttribute("data-live-value")) {
    syncIndividualLifecycleSubmitGate(card);
  }
});

// MCK-514: Submit on a board question repaints the stack but never docks
// (minimizes) the card. The student keeps seeing their work; only the
// student's own minimize or the teacher's minimize docks it (MCK-509).
window.addEventListener("lloves-question-board-submitted", (event) => {
  const promptId = Number(event.detail?.promptId) || 0;
  if (!promptId || !lastStudentPayload) return;
  paintLifecycleQuestionStack(lastStudentPayload);
});

window.addEventListener("lloves-question-board-note", (event) => {
  const promptId = Number(event.detail?.promptId) || 0;
  const text = String(event.detail?.feedback || "");
  if (!promptId || !lastStudentPayload) return;
  const pools = [
    lastStudentPayload.active_questions,
    lastStudentPayload.closed_results,
    lastStudentPayload.saved_cards,
  ];
  let found = false;
  for (const pool of pools) {
    if (!Array.isArray(pool)) continue;
    for (const item of pool) {
      if (Number(item?.prompt?.id) !== promptId) continue;
      item.board_feedback = text;
      found = true;
    }
  }
  if (!found) return;
  const open = document.querySelector(`[data-live-prompt-id="${promptId}"]`);
  if (open instanceof HTMLElement) {
    syncOpenCardBoardFeedback(open, text);
    return;
  }
  paintLifecycleQuestionStack(lastStudentPayload);
});

/**
 * Paint teacher board feedback on an open question card without rebuilding.
 *
 * @param {HTMLElement} card Live question card.
 * @param {string} text Stored note; blank clears the strip.
 */
function syncOpenCardBoardFeedback(card, text) {
  const slot = card.querySelector(".qboard-slot");
  if (slot instanceof HTMLElement) paintBoardFeedback(slot, text);
}

if (studentQuestionDock) {
  studentQuestionDock.addEventListener("click", (event) => {
    const undock = event.target.closest("[data-undock-live-card]");
    if (!(undock instanceof HTMLButtonElement)) return;
    dockedLiveCardKeys.delete(undock.dataset.undockLiveCard || "");
    writeDockedQuestionKeys(lastStudentPayload);
    if (lastStudentPayload) {
      applyTeacherProjection(lastStudentPayload);
      paintMedia(lastStudentPayload);
      paintLifecycleQuestionStack(lastStudentPayload);
    }
  });
}

if (promptFeedbackClose) {
  promptFeedbackClose.addEventListener("click", dismissFeedbackPanel);
}
if (promptDismiss) {
  promptDismiss.addEventListener("click", dismissFeedbackPanel);
}
if (promptFeedback) {
  promptFeedback.addEventListener("keydown", (event) => {
    if (event.key === "Escape") {
      event.preventDefault();
      dismissFeedbackPanel();
    }
  });
}

if (saveWorkBtn) {
  saveWorkBtn.addEventListener("click", () => {
    saveStudentWork();
  });
}

if (mediaFeature) window.addEventListener("message", (event) => {
  if (event.origin !== window.location.origin) return;
  const data = event.data;
  const artifactSources = new Set([
    "lloves-m1c2-transforms",
    "lloves-mcr3u-m1c3-parents",
  ]);
  if (!data || !artifactSources.has(data.source)) return;
  if (data.type === "artifact-preview") {
    applyArtifactPreview(data.sliders || {});
  }
});

if (boardFeature) bindStudentCanvas();
bindFloatingPane(mediaPane);
bindFloatingPane(canvasPane);
bindFloatingPane(slidesPane);
void tick();
setInterval(tickDisplayTime, 250);

const bootCodename = body && body.dataset ? body.dataset.codename : "";
if (bootCodename) {
  setTabTitle(bootCodename);
}
registerLiveCacheClearOnUnload();


document.getElementById("gamification-winner")?.addEventListener("click", (event) => {
  const target = event.target;
  if (!(target instanceof Element)) return;
  const button = target.closest("[data-mvp-codename]");
  if (!(button instanceof HTMLButtonElement)) return;
  const codename = button.getAttribute("data-mvp-codename") || "";
  if (!codename) return;
  button.disabled = true;
  void submitMvpVote(codename);
});

/**
 * MCK-531: image enlarge is decoration. A throw there must never stop the
 * card paint, the unsent-answer restore, or the rest of the repaint.
 * @param {Element|null} root
 */
function safeSyncQuestionLightbox(root) {
  if (!root) return;
  try {
    mountQuestionLightbox(document);
    syncQuestionLightbox(root);
  } catch (err) {
    window.llovesSentryReport?.(err, "question-lightbox");
  }
}
