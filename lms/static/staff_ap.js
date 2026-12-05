/**
 * Run Live Class IA v2 shell: single-line header, OptionsStrip, dual body.
 */
import {
  api,
  displayName as displayNameFn,
  escapeHtml,
  formatQuestionHtml,
  questionFieldHtml,
  questionImageHtml,
  renderLiveQuestionMath,
  formatCountdown,
  formatPoints,
  hideError,
  lockRoundDeadline,
  closeLiveSessionOverlay,
  openLiveSessionOverlay,
  openScoreboardOverlay,
  remainingUntilMs,
  reserveLiveSessionOverlay,
  reserveScoreboardOverlay,
  showError,
  sortStudents,
} from "/static/common.js";
import {
  mcGraphSlot,
  mcResultsBarsMatch,
  mcResultsGraphHtml,
  noResponsesYetHtml,
  numericResultsGraphHtml,
  stripDuplicateOptionTable,
  syncMcResultsBars,
  tallyFromChoiceLabels,
  tallyHasResponses,
} from "/static/mc_results_graph.js";
import { configureQuestionEditor, openQuestionEditor, showTypeMenu } from "/static/question_editor.js";
import { configureVotePicker } from "/static/vote_picker.js";
import { voteOptionTilesHtml } from "/static/live_question_card.js";
import { bankLiveStart } from "/static/live_start.js";
import { withoutRemovedCards } from "/static/deck_card_merge.js";
import {
  bindSchoolDayPicker,
  defaultSchoolDay,
  gridSelectedIso,
  pickerValue,
  renderSemesterDayGrid,
  resolveLogDate,
  suggestedLogDay,
  syncOverlayPickers,
} from "/static/ap_calendar.js";
import { nameWithMood } from "/static/mood_faces.js";
import {
  classListStorageKey,
  classListToggleAriaLabel,
  classListToggleLabel,
  classListToggleTitle,
} from "/static/class_list_rail.js";
import { bindStaffInfoPopovers } from "/static/staff_info_popover.js";
import {
  bindWhiteboard,
  boardWriteRejected,
  createBoardDeltaPoll,
  createPresenceQueue,
  cursorAfterOps,
  normalizeBoardPoint,
  clearBoardRefreshCue,
  isFreshBoardRunKey,
  isQuestionBoardRunKey,
  noteBoardRun,
  opsAboveCursor,
  showBoardRefreshCue,
} from "/static/live_whiteboard.js";
import { teamDrawStatusBoardHtml } from "/static/team_draw.js";
import { mountTeacherQuestionBoards } from "/static/question_board_ui.js";
import { featureOn } from "/static/teacher_features.js";
import {
  RECONNECT_PENDING_MS,
  RECONNECT_STUCK_MS,
  TEACHER_DELAY_NOTE_COPY,
  TEACHER_DELAY_NOTE_MS,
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
  scheduledPollDelayMs,
  shouldApplyLiveSnapshot,
  teacherDelayNoteCopy,
} from "/static/live_poll_feel.js";
import {
  classifyStaffReconnectCause,
  createStaffReconnectLog,
} from "/static/staff_reconnect_log.js";
import {
  CATCHING_UP_COPY,
  FALLBACK_POLL_MS,
  connectLiveNewsWire,
  fallbackPollMs,
  newsPaintsBoardInPlace,
  newsStreamOpen,
} from "/static/live_news_wire.js";
import {
  DECK_COPY_PLACEHOLDER,
  courseDeckChoiceDisabled,
  deckCopyConfirmState,
  deckCopyHelpText,
  deckCopySources,
  deckCopySuccessText,
  deckOptionsBySource,
  deckSeedConfirmMode,
  deckSeedDefaultMode,
  deckSeedHelpText,
  deckSeedResponseIsCurrent,
  defaultCopyDeck,
  defaultCopySource,
} from "/static/deck_seed_help.js";
import {
  deckReplaceDialogCopy,
  deckSeedReplaceWouldBlock,
  liveSlotSwitchPrompt,
  savedSlotConflict,
  savedSlotPrompt,
  setClassPromptsForDeck,
  setClassStartFields,
  setClassSummaryLine,
} from "/static/set_class_mode.js";
import { overlayClassListPresence } from "/static/class_list_presence.js";
import {
  GROUP_SETUP_COPY,
  RANK_DEFAULTS_TO_GROUP,
  artifactGroupQPlan,
  groupModeToken,
  groupPublishConfirmHtml,
  groupPublishToken,
  groupSetupHtml,
  groupSetupOptionsHtml,
  groupStyleFor,
  groupSubmitVariant,
  groupTokenNeedsTeamsShown,
  isGroupModeToken,
  mediaRowPublishMode,
  mintGroupQ,
  rankRaceSettings,
} from "/static/group_setup.js";
import { rankStackHtml } from "/static/rank_stack.js";
import {
  RACE_COPY,
  RESULTS_COPY,
  fill as raceFill,
  lastResultsStep,
  rankAuthoredOptionLabels,
  raceResultsHtml,
  raceStem,
  scoreTeamsButtonHtml,
  scoreTeamsDialogHtml,
  scoreTeamsPending,
  scoreTeamsRows,
  spotsResults,
  teacherSkipsRaceReveal,
} from "/static/rank_challenge_view.js";
import { fullOrderHtml } from "/static/rank_full_order.js";
import { mountStudentView, studentViewOn } from "/static/student_view.js";

const root = document.getElementById("ap-root");
const classId = Number(root?.dataset.classId || 0);
const nameSort = localStorage.getItem(`lloves-sort-${classId}`) === "za" ? "za" : "az";
/** Hide names switch for projecting the Responses list (MCK-29). */
const HIDE_NAMES_KEY = "lloves-hide-names";
// MCK-199: the popup's Hide names switch is gone; Student view masks names
// and points on every live screen (student_view.js), so this stays off.
let hideResponseNames = false;
/** MCK-199 Student view controller (set once the header is wired). */
let studentView = null;
/** Last rows painted, so the switch can repaint without a fetch. */
let lastResponseRows = [];
/** Stable Hide-names labels for the open run (MCK-111). */
let responseLabelBook = null;
const HIDE_LABELS_KEY = `lloves-hide-labels-${classId}`;
const STUDENT_AMOUNTS = [1, 5, 10, -1];
const TEAM_AMOUNTS = [1, 5, 10];
const TEAM_RULES = [
  { id: "each_member", label: "Each member" },
  { id: "split_members", label: "Split across team" },
  { id: "team_only", label: "Team bonus only" },
];

/** Builtin Open Question actions (fallback when profiles API is unavailable). */
const OPEN_QUESTION_ACTIONS = [
  { id: "asks_hwk", label: "Asks Q re: Hwk", amount: 2 },
  { id: "asks_followup", label: "Asks follow-up Q", amount: 1 },
  { id: "asks_prior_group", label: "Asks Q re: Prior Live Class Group Problem", amount: 3 },
  { id: "asks_formative", label: "Asks Q about Teacher’s Formative Question Feedback", amount: 2 },
  { id: "answers_peer", label: "Answers another student’s Q", amount: 2 },
  { id: "asks_first", label: "Asks Q for first time", amount: 1 },
];

/** @type {{open: {active_id: string, profiles: Array<{id: string, name: string, actions: Array<{id: string, label: string, amount: number}>}>}} | null} */
let openProfilesDoc = null;
let openProfilesLoadPromise = null;

let overlayState = null;
let pendingAction = null;
let logContext = null;
let lastAssignMode = "";
/** @type {number[]} */
let lastRandomPreviewIds = [];
let pendingTeam = null;
let roundEndsAtMs = 0;
let liveStamp = "";
let pendingScoreboard = false;
/** @type {Record<string, number>} */
let sessionGamePoints = {};
/**
 * MCK-185 gate LOW-1: game version (game id + award sequence) of the totals
 * in ``sessionGamePoints``. A full ``/state`` that was built before an
 * Assign carries an older version and is ignored, so the Class list never
 * goes backwards after an award.
 * Gate LOW-3 on 2cc6a9e: a new game (Quit + Begin can re-use the old id)
 * has a new ``key``; it is always accepted and its totals start fresh.
 * @type {{game_id: number, key: string, seq: number} | null}
 */
let gamePointsVer = null;
/** @type {Record<string, number>} */
let sessionCareerTotals = {};
let liveSessionId = Number(root?.dataset.liveSessionId || 0) || 0;
/**
 * MCK-163: the New chip compares this minted run key, never the session id.
 * Quit deletes the session row and the next Start can reuse that sqlite id.
 */
let liveRunKey = String(root?.dataset.liveRunKey || "").trim();
let joinBillboardCopyTimer = null;
let sessionPollTimer = null;
let sessionPollMs = 0;
let sessionPollInFlight = false;
/** MCK-192 (b): the in-flight staff /state can be aborted (timeout or Retry). */
let sessionPollAbort = null;
/** A hung staff /state is cut after this long, so polling never freezes. */
const STAFF_STATE_TIMEOUT_MS = 15000;
/** True only while this poll's /state fetch has not returned. */
let staffPollAwaitingNetwork = false;
/** @type {{full?: boolean, force?: boolean}|null} */
let sessionPollQueued = null;
/** Automatic delay after a busy/503. ``0`` means the slow fallback poll. */
let pollBackoffMs = 0;
/** Consecutive fast staff /state polls (MCK-596). */
let staffPollFastStreak = 0;
/** Epoch ms when counts may be stale while the calm frame remains. */
let staffStaleSince = 0;
let staffDelayNoteShownAt = 0;
let staffStaleHideTimer = 0;
let staffLastFreshFrameAt = 0;
let staffDelayNoteTimer = 0;
/** News-driven /state. Pending copy says Catching up…, not a reload. */
let staffNewsFetch = false;
/** @type {{stop: () => void, noteSeq: (seq: number) => void, sessionId: number}|null} */
let staffNewsWire = null;
/** Set when End/Quit stops the loop so a late finally cannot reschedule. */
let sessionPollStopped = true;
/** Epoch ms when the current outage started. ``0`` when the frame is calm. */
let staffOutageStartedAt = 0;
/** Allowlisted cause for the next yellow-strip paint. Empty keeps the open episode. */
let staffReconnectNextCause = "";
/** ``timeout`` when the 15s abort fired, ``retry`` when the teacher cut a hung poll. */
let staffPollAbortReason = "";
/**
 * Set by the stream-drop commit when an open EventSource has just closed.
 * Stays false until that wiring runs, so logging does not invent a drop.
 */
let staffStreamClosedHint = false;
/** Epoch ms when this tab last went to the background. */
let staffHiddenAt = 0;
/** Epoch ms when this tab woke or returned from the back-forward cache. */
let staffResumedAt = 0;
/** How long a wake still explains a strip. */
const STAFF_VISIBILITY_RESUME_MS = 5000;

const staffReconnectLog = createStaffReconnectLog({
  /**
   * Hand the allowlisted episode to the page Sentry hook.
   * @param {{cause: string, duration_ms: number, timestamp: number, class_id: number}} payload
   */
  log(payload) {
    window.llovesSentryStaffReconnect?.(payload);
  },
  /**
   * @returns {number}
   */
  now: () => Date.now(),
  /**
   * @param {number} ms
   * @param {() => void} fn
   * @returns {number}
   */
  after(ms, fn) {
    return window.setTimeout(fn, ms);
  },
  /**
   * @param {number} id
   */
  cancel(id) {
    window.clearTimeout(id);
  },
});
let reconnectPendingTimer = 0;
let reconnectStuckTimer = 0;
/** Last ``state_seq`` that painted. Older snapshots are ignored. */
let lastGoodStateSeq = 0;
let groupPollPendingTimer = 0;
let groupPollFailTimer = 0;
let groupPollFeelShown = false;
/** Soft pending on the consensus strip after this many milliseconds. */
const GROUP_POLL_PENDING_MS = 800;
/** Fail + Retry when a staff /state poll is still out after this. */
const GROUP_POLL_FAIL_MS = 4000;
let staffStateNeedsFull = true;
/**
 * Bumped when the teacher writes the deck. An in-flight /state that
 * started earlier must not paint over the card that just appeared.
 */
let teacherDeckEpoch = 0;

/**
 * After a hard refresh or bfcache restore, refetch full /state and /results
 * so group cards repaint quiet-member strips (MCK-62).
 */
function refetchLiveClassSnapshotAfterNavigation() {
  if (root?.dataset.apView !== "live") return;
  const sessionId = liveSessionId || readLiveSessionId();
  if (!sessionId) return;
  staffStateNeedsFull = true;
  void pollLiveSessionAttendees({ full: true, force: true });
}

/** @type {any} */
let lastMcTally = null;
let lastMcBindKey = "";
/** C3 is text-only (no media). C2 CONS still uses text_ride. */
let textOnlyChallenge = "";
/** C2/C3 CONS ride (freeze + CONS-1…3). */
let textRideSlot = "";
let sessionPresentIds = new Set();
/** Unmatched guests currently present in the live session. */
let sessionGuests = [];
/** @type {Set<number>} */
let sessionLateIds = new Set();
let scoringLocked = false;
let trackMode = null;
let currentStep = "validate";
let draftRound = { kind: "open", minutes: 20, title: "" };
let nextDraftRound = { kind: "open", minutes: 10, title: "" };
let setupRoundNumber = 1;
let mediaPushTimer = 0;
/** Element that opened the rename dialog; focus returns here on close. */
let teamsRenameFocusEl = null;

const SEED_MEDIA_URL = "/static/live-media/m1c1-c1-real-slice.html";
const JIGSAWABLE_FILL_ID = "jigsawable-class-size";
const JIGSAWABLE_MEDIA_URL = "/static/live-media/jigsawable-class-size.html";
const JIGSAWABLE_EVENTS = [
  "seed_16",
  "show_4x4",
  "priya_leaves_pause_15",
  "reveal_5x3",
  "show_algebra",
  "clear",
];
const JIGSAWABLE_EVENT_LABELS = {
  seed_16: "16 seats",
  show_4x4: "4×4",
  priya_leaves_pause_15: "Priya",
  reveal_5x3: "5×3",
  show_algebra: "Algebra",
  clear: "Clear",
};
const SEED_MEDIA_TITLE =
  "Consider the parabola represented by y = ax^2 + bx + c. What do you know about a, b, and c?";
const SEED_MEDIA_STEM = SEED_MEDIA_TITLE;
const MCR3U_M1C1_MEDIA_URL = "/static/live-media/mcr3u-m1c1-sqrt.html";
const MCR3U_M1C1_MEDIA_TITLE = "Nested Square-Root Range";
const MCR3U_M1C1_MEDIA_STEM =
  "Which inputs are allowed? What outputs can you actually get?";
const C2_TRANSFORM_MEDIA_URL = "/static/live-media/m1c2-transforms.html";
const C2_TRANSFORM_MEDIA_TITLE = "C2 Transformations";
let mediaSeedInFlight = false;

const ROUND_KIND_OPTIONS = [
  { kind: "open", label: "Open Question Round", defaultMin: 20 },
  { kind: "challenge", label: "Team Challenge", defaultMin: 10 },
  { kind: "formative", label: "Formative Question Round", defaultMin: 10 },
  { kind: "break", label: "Break", defaultMin: 5 },
];

/** Builtin Team Challenge look-fors (fallback when profiles API is unavailable). */
const TEAM_CHALLENGE_ACTIONS = [
  { id: "represented", label: "represented", amount: 1, lookfor_key: "represented" },
  { id: "connected", label: "connected", amount: 1, lookfor_key: "connected" },
  { id: "noticed_generalized", label: "noticed/generalized", amount: 1, lookfor_key: "noticed_generalized" },
  { id: "justified", label: "justified", amount: 1, lookfor_key: "justified" },
  { id: "checked_revised", label: "checked/revised", amount: 1, lookfor_key: "checked_revised" },
  { id: "transferred_extended", label: "transferred/extended", amount: 1, lookfor_key: "transferred_extended" },
  { id: "mathematical_language", label: "mathematical language", amount: 1, lookfor_key: "mathematical_language" },
];

const $ = (id) => document.getElementById(id);

/**
 * Ask the attendance grid to reload (when the attendance tab is open).
 */
function notifyAttendanceRefresh() {
  window.dispatchEvent(new CustomEvent("lloves-attendance-refresh"));
}

/**
 * Whether the game is in live scoring (locks prior setup actions).
 * @returns {boolean}
 */
function isScoringLive() {
  return scoringLocked || overlayState?.game?.status === "live";
}

const STAGE_BY_STEP = {
  validate: "join",
  att: "join",
  gamify: "teams",
  teams: "teams",
  names: "meet",
  rounds: "round",
  score: "play",
};

const TEACHER_STAGES = ["join", "teams", "meet", "round", "play", "round_3", "summary"];
const DEFAULT_LIVE_PAGES = [
  { id: "join", name: "Join", stage: "join" },
  { id: "welcome", name: "Welcome", stage: "teams" },
  { id: "meet", name: "Meet", stage: "meet" },
  { id: "round_1", name: "Round 1", stage: "round" },
  { id: "round_2", name: "Round 2", stage: "play" },
  { id: "round_3", name: "Round 3", stage: "round_3" },
  { id: "summary", name: "Summary", stage: "summary" },
];
const SETUP_STAGE = "set_class";
/** True on Set Class (date + module + slot) until the teacher confirms Next. */
let setupPhase =
  !root ||
  typeof root.classList?.contains !== "function" ||
  root.classList.contains("is-set-class");
/** Set Class session type: ``live`` (template class) or ``office`` (``O1``, ``O2``, …). */
let setClassKind = "live";
/** Lesson Slides rows for the Set Class card. */
let setClassSlideRows = [];

/**
 * Home / remint Run Live Class (`?run=1`) always re-enters Set Class.
 * @returns {boolean}
 */
function wantsFreshSetClass() {
  return root?.dataset.run === "1";
}

/**
 * Drop leftover ``run=1`` after the live session is already class-set so a
 * hard refresh restores the current teacher view instead of reminting Set Class.
 */
function clearFreshSetClassFromUrl() {
  if (!root) return;
  root.dataset.run = "0";
  const url = new URL(window.location.href);
  if (!url.searchParams.has("run")) return;
  url.searchParams.delete("run");
  window.history.replaceState({}, "", url.toString());
}

/**
 * Whether date + module + live class were already confirmed for this session.
 * In-progress teams/rounds/live continue; leftover join shells do not.
 * @param {string} [gameStatus]
 * @param {{class_set?: boolean}|null} [teacher]
 * @returns {boolean}
 */
function classSetIsComplete(gameStatus, teacher) {
  const status = String(gameStatus || overlayState?.game?.status || "");
  if (["teams", "names", "rounds", "live"].includes(status)) return true;
  const state = teacher || teacherState;
  return Boolean(state?.class_set);
}

/**
 * Show Set Class and hide the join/attendance chrome.
 */
function enterSetClassPhase() {
  setupPhase = true;
  currentStep = "validate";
  lockClassListPane();
  deckSeedMode = "current";
  deckSeedModeChosen = false;
  resetDeckCopyState();
  refreshDeckSeedOptions();
}

/**
 * Leave Set Class after date + module + slot are confirmed.
 */
function exitSetClassPhase() {
  setupPhase = false;
  teacherState.class_set = true;
  clearFreshSetClassFromUrl();
  lockClassListPane();
}

/**
 * Persist Set Class confirmation on the live session teacher state.
 * @returns {Promise<void>}
 */
async function markClassSetComplete() {
  teacherState.class_set = true;
  const module = $("live-module-select")?.value || teacherState.live_module || "M1";
  const slot = $("live-class-select")?.value || teacherState.live_slot || "C1";
  teacherState.live_module = String(module).toUpperCase();
  teacherState.live_slot = String(slot).toUpperCase();
  const sessionId = liveSessionId || readLiveSessionId();
  if (!sessionId) return;
  /** @type {Record<string, unknown>} */
  const classSetBody = {
    class_set: true,
    live_module: teacherState.live_module,
    live_slot: teacherState.live_slot,
  };
  if (pendingReplaceSaved) {
    classSetBody.replace_saved = true;
    pendingReplaceSaved = false;
  }
  await patchTeacherState(classSetBody, { silent: true });
}

/** @type {"previous"|"course"|"current"} */
let deckSeedMode = "current";
/**
 * True only after the teacher clicks a deck chip in this Set Class.
 * An auto-picked mode is worked out again for every module or slot.
 */
let deckSeedModeChosen = false;
/** @type {any} */
let deckSeedCatalog = null;
/** In-memory saved slot labels and metadata (refreshed before replace confirm). */
let savedSlotsMeta = {};
/** POST ``replace_saved: true`` on the next live-session start after Start confirm. */
let pendingReplaceSaved = false;
/** Slot key (``M1C1``) the teacher already confirmed Replace for. */
let replaceSavedDecidedKey = "";

/**
 * Attach ``replace_saved: true`` when the teacher already confirmed Replace.
 * @param {Record<string, unknown>} body
 * @returns {boolean} Whether the flag was attached.
 */
function attachPendingReplaceSaved(body) {
  if (!pendingReplaceSaved) return false;
  body.replace_saved = true;
  return true;
}

/**
 * Persist a confirmed replace onto teacher state when a session already exists.
 * @returns {Promise<void>}
 */
async function flushPendingReplaceSavedToSession() {
  if (!pendingReplaceSaved) return;
  const sessionId = liveSessionId || readLiveSessionId();
  if (!sessionId) return;
  const module = String(
    $("live-module-select")?.value || teacherState.live_module || "M1"
  ).toUpperCase();
  const slot = String($("live-class-select")?.value || teacherState.live_slot || "C1").toUpperCase();
  try {
    await patchTeacherState(
      { live_module: module, live_slot: slot, replace_saved: true },
      { silent: true }
    );
    pendingReplaceSaved = false;
  } catch (err) {
    showError("#ap-overlay-error", err);
    throw err;
  }
}
/** Allow one Previous/blank deck-seed POST with ``replace: true`` after dialog confirm. */
let pendingDeckReplaceSeed = false;
/** True while any MCK-586 replace confirm dialog is open (blocks start/validate POSTs). */
let replaceConfirmDialogOpen = false;
/** @type {Promise<boolean>|null} */
let replaceConfirmDialogFlight = null;
/** In-class slot switches already confirmed this session (``M4C1`` keys). */
const liveSlotSwitchConfirmed = new Set();
/** @type {"ready"|"loading"|"error"} */
let deckSeedPhase = "ready";
/** Latest deck-seed fetch. A smaller number is a late reply. */
let deckSeedFetchSeq = 0;
/** MCK-132: From section the teacher picked (null = use the default). */
let deckCopyFromChosen = null;
/** MCK-132: true once the teacher picks a Source deck themselves. */
let deckCopyDeckChosen = false;
/** @type {"idle"|"copying"|"nudge"|"error"} */
let deckCopyPhase = "idle";
let deckCopyError = "";
/** True after the server answers 409 with needs_confirm. */
let deckCopyNeedsConfirm = false;
/** @type {{text: string}|null} Success line after Copy deck / Replace deck. */
let deckCopyDone = null;

/**
 * Forget the From / Source deck picks and the confirm strip state.
 */
function resetDeckCopyState() {
  deckCopyFromChosen = null;
  deckCopyDeckChosen = false;
  deckCopyPhase = "idle";
  deckCopyError = "";
  deckCopyNeedsConfirm = false;
  deckCopyDone = null;
}

/**
 * Clear the success line and any nudge after a change in the Set Class row.
 */
function clearDeckCopyStatus() {
  deckCopyDone = null;
  if (deckCopyPhase !== "copying") {
    deckCopyPhase = "idle";
    deckCopyError = "";
    deckCopyNeedsConfirm = false;
  }
}

/**
 * Read the Set Class module and challenge currently selected.
 * @returns {{module: string, slot: string}}
 */
function selectedSetClassPack() {
  return {
    module: String($("live-module-select")?.value || teacherState.live_module || "M1").toUpperCase(),
    slot: String($("live-class-select")?.value || teacherState.live_slot || "C1").toUpperCase(),
  };
}

/**
 * Enable or disable one live-deck chip without removing it from the group.
 * @param {string} inputId
 * @param {boolean} disabled
 */
function setDeckSeedChipDisabled(inputId, disabled) {
  const input = $(inputId);
  if (input instanceof HTMLInputElement) {
    input.disabled = disabled;
    input.setAttribute("aria-disabled", disabled ? "true" : "false");
  }
  input?.closest(".live-deck-seed-choice")?.classList.toggle("is-disabled", disabled);
}

/**
 * Write the helper line for the current chip, load, or error state.
 */
function paintDeckSeedHelp() {
  const note = $("live-deck-seed-previous-note");
  if (!note) return;
  const previous = deckSeedCatalog?.previous || {};
  const decks = Array.isArray(deckSeedCatalog?.decks) ? deckSeedCatalog.decks : [];
  note.hidden = false;
  if (deckSeedMode === "course" && deckSeedPhase === "ready") {
    // MCK-132 states F and G: no other current section / chosen section empty.
    const copyNote = deckCopyHelpText({
      sources: deckCopySources(deckSeedCatalog?.sources, decks),
      chosen: String($("live-deck-copy-from")?.value || ""),
      course: String(deckSeedCatalog?.course || ""),
    });
    if (copyNote) {
      note.textContent = copyNote;
      return;
    }
  }
  note.textContent = deckSeedHelpText({
    phase: deckSeedPhase,
    mode: deckSeedMode,
    previousAvailable: Boolean(previous.available),
    previousLabel: String(previous.label || ""),
    previousSlot: previous.slot || "",
    previousModule: String(previous.module || ""),
    courseDeckCount: decks.length,
    currentAvailable: Boolean(deckSeedCatalog?.current?.available),
  });
}

/**
 * Show the course-deck picker only when that choice is selected.
 */
function paintDeckSeedPicker() {
  const picker = $("live-deck-seed-picker");
  if (picker) picker.hidden = deckSeedMode !== "course";
  const from = $("live-deck-copy-from-field");
  if (from) from.hidden = deckSeedMode !== "course";
  paintDeckSeedHelp();
  paintDeckCopyConfirm();
  paintSetClassSummary();
}

/**
 * Mark the chips busy while a deck-seed request is in flight.
 * Use current, Previous, and Course deck wait for the reply.
 */
function markDeckSeedLoading() {
  deckSeedPhase = "loading";
  const field = $("live-deck-seed");
  if (field) field.setAttribute("aria-busy", "true");
  setDeckSeedChipDisabled("live-deck-seed-previous", true);
  setDeckSeedChipDisabled("live-deck-seed-course", true);
  setDeckSeedChipDisabled("live-deck-seed-current", true);
  paintDeckSeedHelp();
}

/**
 * Ignore a deck-seed reply for a class or challenge that is no longer selected.
 * @param {number} seq Fetch token captured when the request started.
 * @param {{classId: number, module: string, slot: string}} requested
 * @param {any} data Server body, or null when the request failed.
 * @returns {boolean}
 */
function deckSeedFetchStillCurrent(seq, requested, data) {
  if (seq !== deckSeedFetchSeq) return false;
  const pack = selectedSetClassPack();
  const selection = { classId, module: pack.module, slot: pack.slot };
  if (!deckSeedResponseIsCurrent(requested, selection)) return false;
  if (!data || (!data.module && !data.slot)) return true;
  return deckSeedResponseIsCurrent(
    { classId: requested.classId, module: data.module, slot: data.slot },
    selection
  );
}

/**
 * Paint previous-challenge availability and the course deck list.
 * @param {any} data
 */
function paintDeckSeedOptions(data) {
  deckSeedCatalog = data || null;
  const field = $("live-deck-seed");
  if (field) field.removeAttribute("aria-busy");
  const previous = data?.previous || {};
  const available = Boolean(previous.available);
  setDeckSeedChipDisabled("live-deck-seed-previous", !available);
  const previousLabel = $("live-deck-seed-previous-label");
  if (previousLabel) {
    const base = "Copy previous challenge deck";
    const label = String(previous.label || "").trim();
    previousLabel.title = available && label ? `${base} (${label})` : base;
  }
  const decks = Array.isArray(data?.decks) ? data.decks : [];
  // MCK-132: two steps, From (section) then Source deck (by module).
  paintDeckCopyFrom();
  paintDeckCopyDecks();
  const currentInfo = data?.current || {};
  const currentAvailable = Boolean(currentInfo.available);
  setDeckSeedChipDisabled("live-deck-seed-current", !currentAvailable);
  const currentLabel = $("live-deck-seed-current-label");
  if (currentLabel) {
    currentLabel.title = currentAvailable
      ? "Keeps the deck already set for this class"
      : "No deck set yet";
  }
  // Isolated empty-list gate. courseDeckChoiceDisabled() returns false to revert.
  const courseDisabled = courseDeckChoiceDisabled(decks.length);
  setDeckSeedChipDisabled("live-deck-seed-course", courseDisabled);
  // An auto pick is not carried to another slot (MCK-77). Only a chip the
  // teacher clicked is kept, and only while that chip can still run.
  deckSeedMode = deckSeedDefaultMode({
    mode: deckSeedMode,
    chosen: deckSeedModeChosen,
    currentAvailable,
    previousAvailable: available,
    courseDeckCount: decks.length,
  });
  const picked = document.querySelector(
    `input[name="live-deck-seed"][value="${deckSeedMode}"]`
  );
  if (picked instanceof HTMLInputElement) picked.checked = true;
  paintDeckSeedPicker();
}

/**
 * Fill the From select (MCK-132): this teacher's current sections of the
 * course, siblings first, then this class. A section the teacher picked is
 * kept while it is still listed; otherwise the default is worked out again.
 * Only this class listed (state F) disables the select.
 */
function paintDeckCopyFrom() {
  const select = $("live-deck-copy-from");
  if (!(select instanceof HTMLSelectElement)) return;
  const decks = Array.isArray(deckSeedCatalog?.decks) ? deckSeedCatalog.decks : [];
  const sources = deckCopySources(deckSeedCatalog?.sources, decks);
  select.replaceChildren();
  for (const src of sources) select.add(new Option(src.label, src.classId));
  const ids = sources.map((src) => src.classId);
  const picked =
    deckCopyFromChosen != null && ids.includes(String(deckCopyFromChosen))
      ? String(deckCopyFromChosen)
      : defaultCopySource(sources, decks, selectedSetClassPack());
  select.value = picked;
  select.disabled = !sources.some((src) => !src.isThisClass);
}

/**
 * Fill the Source deck select for the chosen From section, grouped by
 * module in natural order. Option values stay ``classId:module:slot``.
 * A deck the teacher picked is kept while it is still listed; otherwise the
 * same M·C is preselected, or the "Choose a deck…" placeholder.
 */
function paintDeckCopyDecks() {
  const select = $("live-deck-seed-source");
  if (!(select instanceof HTMLSelectElement)) return;
  const decks = Array.isArray(deckSeedCatalog?.decks) ? deckSeedCatalog.decks : [];
  const pack = selectedSetClassPack();
  const fromId = String($("live-deck-copy-from")?.value || "");
  const currentValue = select.value;
  select.replaceChildren();
  if (!decks.length) {
    const empty = new Option("No other decks in this course", "");
    empty.disabled = true;
    select.add(empty);
    select.disabled = true;
    return;
  }
  const groups = deckOptionsBySource(decks, fromId, pack);
  if (!groups.length) {
    const src = deckCopySources(deckSeedCatalog?.sources, decks).find(
      (row) => row.classId === fromId
    );
    const empty = new Option(`No decks in ${src?.sectionCode || "this section"} yet`, ""); // copy: Wonder
    empty.disabled = true;
    select.add(empty);
    select.disabled = true;
    return;
  }
  select.disabled = false;
  select.add(new Option(DECK_COPY_PLACEHOLDER, ""));
  for (const block of groups) {
    const group = document.createElement("optgroup");
    group.label = block.group;
    for (const opt of block.options) group.append(new Option(opt.label, opt.value));
    select.append(group);
  }
  const values = groups.flatMap((block) => block.options.map((opt) => opt.value));
  select.value =
    deckCopyDeckChosen && values.includes(currentValue)
      ? currentValue
      : defaultCopyDeck(decks, fromId, pack);
}

/**
 * Inputs for ``deckCopyConfirmState`` read from the catalog and the row.
 * @returns {any}
 */
function currentDeckCopyState() {
  const pack = selectedSetClassPack();
  const decks = Array.isArray(deckSeedCatalog?.decks) ? deckSeedCatalog.decks : [];
  const sources = deckCopySources(deckSeedCatalog?.sources, decks);
  const raw = String($("live-deck-seed-source")?.value || "");
  const deckClass = raw.split(":").length >= 3 ? raw.split(":")[0] : "";
  let deck = null;
  if (deckClass) {
    for (const block of deckOptionsBySource(decks, deckClass, pack)) {
      const hit = block.options.find((opt) => opt.value === raw);
      if (hit) deck = hit;
    }
  }
  const own = sources.find((src) => src.isThisClass);
  return {
    mode: deckSeedMode,
    chosen: deckSeedModeChosen,
    deck,
    source: sources.find((src) => src.classId === deckClass) || null,
    target: {
      sectionCode: own?.sectionCode || String(deckSeedCatalog?.course || ""),
      name: `${pack.module} ${pack.slot}`,
    },
    current: deckSeedCatalog?.current || {},
    phase: deckCopyPhase,
    error: deckCopyError,
    needsConfirm: deckCopyNeedsConfirm,
    done: deckCopyDone,
  };
}

/**
 * The confirm strip view for the current row (MCK-132).
 * @returns {ReturnType<typeof deckCopyConfirmState>}
 */
function deckCopyView() {
  return deckCopyConfirmState(currentDeckCopyState());
}

/**
 * Paint the inline confirm / success strip under the Set Class row.
 */
function paintDeckCopyConfirm() {
  const strip = $("live-deck-copy-confirm");
  if (!strip) return;
  const view = deckCopyView();
  strip.hidden = view.hidden;
  strip.setAttribute("aria-busy", view.busy ? "true" : "false");
  if (view.hidden) {
    strip.removeAttribute("data-variant");
  } else {
    strip.setAttribute("data-variant", view.variant);
  }
  const text = $("live-deck-copy-text");
  if (text) {
    const parts = [];
    if (view.route) {
      const route = document.createElement("span");
      route.className = "live-deck-copy-route";
      route.textContent = view.route;
      parts.push(route, document.createTextNode(" "));
    }
    parts.push(document.createTextNode(view.text));
    text.replaceChildren(...(view.hidden ? [] : parts));
  }
  const go = $("live-deck-copy-go");
  if (go) {
    go.hidden = !view.showGo;
    go.textContent = view.goLabel || "Copy deck"; // copy: Wonder
    go.disabled = view.busy;
    // Replace deck stays amber in every variant (replace, nudge, error).
    go.classList.toggle("is-replace", Boolean(view.replace));
  }
  const keep = $("live-deck-copy-keep");
  if (keep) {
    keep.hidden = !view.showKeep;
    keep.disabled = view.busy;
  }
}

/**
 * Copy deck / Replace deck: POST the copy now, without /begin (MCK-132).
 * On success the chip returns to Use current and a success line shows.
 * @returns {Promise<void>}
 */
async function copyDeckNow() {
  const view = deckCopyView();
  if (view.hidden || !view.showGo || view.busy) return;
  const state = currentDeckCopyState();
  const raw = String($("live-deck-seed-source")?.value || "");
  const [sourceClass, sourceModule, sourceSlot] = raw.split(":");
  if (!sourceModule || !sourceSlot || !state.deck) return;
  const pack = selectedSetClassPack();
  /** @type {Record<string, string|boolean>} */
  const body = {
    mode: "course",
    source_module: sourceModule,
    source_slot: sourceSlot,
    source_class_id: sourceClass,
  };
  // Only the Replace deck button may replace an existing deck.
  if (view.replace) body.replace = true;
  deckCopyPhase = "copying";
  deckCopyError = "";
  paintDeckCopyConfirm();
  try {
    await api(
      `/api/staff/class/${classId}/live-lessons/${pack.module}/${pack.slot}/deck-seed`,
      { method: "POST", body: JSON.stringify(body) }
    );
  } catch (err) {
    const message = err instanceof Error ? err.message : String(err || "");
    // needs_confirm, not the sentence: a matching message without the
    // flag stays an error, and a flag with any wording opens Replace / Keep.
    if (err && err.needsConfirm) {
      deckCopyNeedsConfirm = true;
      if (deckSeedCatalog) {
        const current = deckSeedCatalog.current || {};
        deckSeedCatalog.current = { ...current, available: true };
      }
      deckCopyPhase = "nudge";
      deckCopyError = "";
      hideError("#ap-overlay-error");
      paintDeckCopyConfirm();
      $("live-deck-copy-keep")?.focus();
      return;
    }
    deckCopyPhase = "error";
    deckCopyError = message;
    paintDeckCopyConfirm();
    $("live-deck-copy-go")?.focus();
    return;
  }
  deckCopyPhase = "idle";
  deckCopyNeedsConfirm = false;
  deckCopyDone = {
    text: deckCopySuccessText({
      sourceSection: state.source?.sectionCode || "",
      deckName: state.deck.name,
      targetSection: state.target.sectionCode,
      targetName: state.target.name,
      count: state.deck.count,
    }),
  };
  // The slot now has a deck: the row returns to Use current and Next
  // writes nothing (applyDeckSeedChoice returns early on "current").
  deckSeedMode = "current";
  deckSeedModeChosen = false;
  deckCopyFromChosen = null;
  deckCopyDeckChosen = false;
  await refreshDeckSeedOptions();
  paintDeckCopyConfirm();
  $("live-deck-seed-current")?.focus();
}

/**
 * Keep current: leave the target deck alone and hide the strip.
 */
function keepCurrentDeck() {
  const current = $("live-deck-seed-current");
  if (current instanceof HTMLInputElement && !current.disabled) current.checked = true;
  deckSeedMode = "current";
  deckSeedModeChosen = true;
  deckCopyPhase = "idle";
  deckCopyError = "";
  paintDeckSeedPicker();
  $("live-deck-seed-current")?.focus();
}

/**
 * Hold Next while a clicked Course deck would replace a deck (or no deck
 * is picked yet). Paints the nudge and sends nothing (no /begin).
 * @param {{ reservedWin?: Window|null }} [opts]
 * @returns {boolean} true when Next must stop here.
 */
function holdSetClassNextForDeckCopy(opts = {}) {
  if (!setupPhase || !$("live-deck-seed")) return false;
  const view = deckCopyView();
  if (!view.holdsNext) return false;
  deckCopyPhase = "nudge";
  paintDeckCopyConfirm();
  // Focus the safe choice: a second Enter/Space (or key repeat) on Next
  // must never land on Replace deck (MCK-132 gate MED-1).
  const keep = $("live-deck-copy-keep");
  if (keep && !keep.hidden) keep.focus();
  else $("live-deck-seed-source")?.focus();
  if (opts.reservedWin && !opts.reservedWin.closed) {
    try {
      opts.reservedWin.close();
    } catch (_) {
      /* ignore */
    }
  }
  return true;
}

/**
 * Load deck choices for the module and challenge on Set Class.
 * @returns {Promise<void>}
 */
async function refreshDeckSeedOptions() {
  if (!classId || !$("live-deck-seed")) return;
  const pack = selectedSetClassPack();
  const requested = { classId, module: pack.module, slot: pack.slot };
  const seq = ++deckSeedFetchSeq;
  markDeckSeedLoading();
  try {
    const data = await api(
      `/api/staff/class/${classId}/live-lessons/${pack.module}/${pack.slot}/deck-seed-options`
    );
    if (!deckSeedFetchStillCurrent(seq, requested, data)) return;
    deckSeedPhase = "ready";
    paintDeckSeedOptions(data);
  } catch (err) {
    if (!deckSeedFetchStillCurrent(seq, requested, null)) return;
    deckSeedPhase = "error";
    paintDeckSeedOptions({
      previous: {
        available: false,
        slot: null,
        label: "",
        message: err instanceof Error ? err.message : "Could not load decks.",
      },
      decks: [],
      module: requested.module,
      slot: requested.slot,
    });
  }
}

/**
 * Seed the selected challenge deck, then let Set Class continue.
 * Copy is a new working copy. A missing previous deck stops here.
 * @returns {Promise<void>}
 */
async function applyDeckSeedChoice() {
  const pack = selectedSetClassPack();
  const selected = document.querySelector('input[name="live-deck-seed"]:checked');
  const picked = String(selected?.value || deckSeedMode || "current");
  if (selectedRunKind() === "test" && picked !== "previous" && picked !== "course") {
    await api(
      `/api/staff/class/${classId}/live-lessons/${pack.module}/${pack.slot}/deck-seed`,
      {
        method: "POST",
        body: JSON.stringify({ mode: "test_copy" }),
      }
    );
    return;
  }
  const mode = deckSeedConfirmMode({
    selected: String(selected?.value || deckSeedMode || "current"),
    chosen: deckSeedModeChosen,
    catalog: deckSeedCatalog,
    pack,
  });
  if (mode === "current") return;
  /** @type {Record<string, string|boolean>} */
  const body = { mode };
  // The server keeps an existing deck when the mode was not clicked.
  // MCK-193: a blank start (nothing to copy) never replaces a deck either.
  if (!deckSeedModeChosen || mode === "blank") {
    if (!pendingDeckReplaceSeed) body.keep_existing = true;
  }
  if (pendingDeckReplaceSeed && (mode === "previous" || mode === "blank")) {
    body.replace = true;
    pendingDeckReplaceSeed = false;
  }
  if (mode === "previous") {
    const previous = $("live-deck-seed-previous");
    if (previous instanceof HTMLInputElement && previous.disabled) {
      const message =
        deckSeedCatalog?.previous?.message ||
        $("live-deck-seed-previous-note")?.textContent ||
        "No previous challenge deck.";
      throw new Error(String(message).trim() || "No previous challenge deck.");
    }
  }
  if (mode === "course") {
    const raw = String($("live-deck-seed-source")?.value || "");
    const parts = raw.split(":");
    let sourceClass = "";
    let sourceModule = "";
    let sourceSlot = "";
    if (parts.length >= 3) {
      [sourceClass, sourceModule, sourceSlot] = parts;
    } else {
      [sourceModule, sourceSlot] = parts;
    }
    if (!sourceModule || !sourceSlot) {
      throw new Error("Choose a deck from this course.");
    }
    body.source_module = sourceModule;
    body.source_slot = sourceSlot;
    if (sourceClass) body.source_class_id = sourceClass;
  }
  await api(
    `/api/staff/class/${classId}/live-lessons/${pack.module}/${pack.slot}/deck-seed`,
    { method: "POST", body: JSON.stringify(body) }
  );
}

$("live-deck-seed")?.addEventListener("change", (event) => {
  const target = event.target;
  if (target instanceof HTMLInputElement && target.name === "live-deck-seed") {
    deckSeedMode = /** @type {"previous"|"course"|"current"} */ (target.value);
    deckSeedModeChosen = true;
    clearDeckCopyStatus();
    paintDeckSeedPicker();
  }
});
// MCK-132: From repaints the decks for that section; any row change
// clears the success line and the nudge.
$("live-deck-copy-from")?.addEventListener("change", () => {
  deckCopyFromChosen = String($("live-deck-copy-from")?.value || "");
  deckCopyDeckChosen = false;
  clearDeckCopyStatus();
  paintDeckCopyDecks();
  paintDeckSeedPicker();
});
$("live-deck-seed-source")?.addEventListener("change", () => {
  deckCopyDeckChosen = true;
  clearDeckCopyStatus();
  paintDeckCopyConfirm();
});
for (const id of ["live-module-select", "live-class-select"]) {
  $(id)?.addEventListener("change", () => {
    deckCopyFromChosen = null;
    deckCopyDeckChosen = false;
    clearDeckCopyStatus();
    paintDeckCopyConfirm();
  });
}
$("live-deck-copy-go")?.addEventListener("click", () => {
  copyDeckNow();
});
$("live-deck-copy-keep")?.addEventListener("click", () => {
  keepCurrentDeck();
});
$("live-deck-copy-confirm")?.addEventListener("keydown", (event) => {
  if (event.key !== "Escape") return;
  const keep = $("live-deck-copy-keep");
  if (!keep || keep.hidden || keep.disabled) return;
  event.preventDefault();
  keepCurrentDeck();
});
// Clicking the chip that is already auto-selected fires no change event,
// but it is still the teacher's choice.
$("live-deck-seed")?.addEventListener("click", (event) => {
  const target = event.target;
  if (
    target instanceof HTMLInputElement &&
    target.name === "live-deck-seed" &&
    target.checked &&
    !target.disabled
  ) {
    deckSeedMode = /** @type {"previous"|"course"|"current"} */ (target.value);
    deckSeedModeChosen = true;
  }
});
const LAYOUT_PRESETS = {
  media_full: { A: "media" },
  questions_full: { A: "questions" },
  canvas_full: { A: "canvas" },
  slides_full: { A: "slides" },
};

const FLAG_BY_STAGE = {
  join: "question",
  teams: "question",
  meet: "question",
  round: "question",
  play: "question",
  round_3: "question",
  summary: "question",
  challenge: "question",
  freeze: "score",
};

const REACHED_STAGES = new Set(["join"]);

/** MCK-26 Eyes up labels. */
const EYES_UP_LABEL = "Eyes up"; // copy: Wonder
const EYES_UP_RESUME_LABEL = "Resume students"; // copy: Wonder
const EYES_UP_ON_TITLE = "Every student screen is paused. Tap to resume."; // copy: Wonder
const EYES_UP_OFF_TITLE =
  "Pause every student screen so the class looks up. Tap again to resume."; // copy: Wonder
let eyesUpBusy = false;

/** @type {{stage: string, round?: string|null, round_flags?: {minds_on: boolean, action: boolean, consolidation: boolean}, teams_mode: string, groups_configured: boolean, run_as_group: boolean, scoreboard_visible: boolean, gamification_on: boolean, hide_absent: boolean, layout_preset: string, frames: Record<string, string>, active_tab: string, active_media_ref?: string|null, prompt_ref?: string|null, canvas_ephemeral: true, updated_at?: string, cue_id?: string|null, meet_chain?: any, state_seq?: number, student_frames?: Record<string, boolean>, unlocks?: Record<string, boolean>, mc_ui?: {prompt_ref: string, reveal: boolean, reveal_to_students?: boolean, poll_closed?: boolean}}} */
let teacherState = {
  stage: "join",
  round: null,
  round_flags: { minds_on: false, action: false, consolidation: false },
  teams_mode: "individual",
  groups_configured: false,
  run_as_group: false,
  scoreboard_visible: false,
  gamification_on: false,
  hide_absent: false,
  timer_closes_answers: false,
  eyes_up: false,
  layout_preset: "questions_full",
  frames: { A: "questions" },
  active_tab: "questions",
  active_media_ref: null,
  prompt_ref: "minds_on",
  canvas_ephemeral: true,
  updated_at: "",
  cue_id: null,
  meet_chain: null,
  state_seq: 0,
  student_frames: { questions: true, media: false, canvas: false, slides: false },
  unlocks: { media: false, canvas: false, slides: false },
  student_view: { questions: "student", media: "none", canvas: "none", slides: "none" },
  question_views: {},
  canvas_align: "student",
  live_slot: "C1",
  live_module: "M1",
  class_set: false,
  page_id: "",
  text_ride: { frozen: false, cons_item: "", toast: "", toast_key: "" },
};
const setClassBoot = readSetClassDefaultsFromDom();
if (setClassBoot) {
  teacherState.live_module = setClassBoot.module;
  teacherState.live_slot = setClassBoot.slot;
}

/** @type {any} */
let lastTeamsSpark = null;
let lastActivePrompt = null;
/** @type {any} */
let lastJoinPrompt = null;
/** @type {any[]} */
let lastQuestionCards = [];
/** @type {any} */
let lastLiveMetadata = null;
/** @type {any} Attached Google Slides deck for the open live session. */
let lastGoogleSlides = null;
/** @type {any[]} */
let lastLiveItems = [];
/**
 * In-flight per-question settings. Key is ``${lifecycleId}:${field}``.
 * A /state snapshot clears a key only when the server echoes that value.
 * @type {Map<string, boolean|string>}
 */
const teacherSettingHold = new Map();
/** @type {any[]} */
let lastActiveQuestions = [];
/** @type {any[]} */
let lastClassList = [];
/** Full roster so Hide Absent can toggle without waiting for a refetch. */
/** @type {any[]} */
let lastClassListFull = [];
/** @type {any[]} */
let lastGroups = [];
/** @type {any} */
let lastScoreboard = null;
/** @type {Map<string, any>} */
const lifecycleResults = new Map();

/**
 * Stable teacher results key: placement_key when minted, else lifecycle id.
 * @param {number} liveItemId
 * @param {any} [card]
 * @param {any} [lifecycleRow]
 * @returns {string}
 */
function lifecycleResultsCacheKey(liveItemId, card, lifecycleRow) {
  const placement = String(
    card?.placement_key || lifecycleRow?.placement_key || ""
  ).trim();
  if (placement) return `pk:${placement}`;
  const id = Number(liveItemId) || 0;
  if (id) return `id:${id}`;
  return `q:${String(card?.id || card?.item_id || "").trim()}`;
}

/**
 * Read cached teacher results for one card row.
 * @param {number} liveItemId
 * @param {any} [card]
 * @param {any} [lifecycleRow]
 * @returns {any}
 */
function lifecycleResultsForRow(liveItemId, card, lifecycleRow) {
  const key = lifecycleResultsCacheKey(liveItemId, card, lifecycleRow);
  const entry = lifecycleResults.get(key);
  const placement = String(
    card?.placement_key || lifecycleRow?.placement_key || ""
  ).trim();
  if (
    entry &&
    placement &&
    entry.placement_key &&
    String(entry.placement_key) !== placement
  ) {
    lifecycleResults.delete(key);
    return undefined;
  }
  const legacy = lifecycleResults.get(String(Number(liveItemId) || 0));
  if (!entry && legacy) {
    if (
      placement &&
      legacy.placement_key &&
      String(legacy.placement_key) !== placement
    ) {
      return undefined;
    }
    return legacy;
  }
  return entry;
}

/**
 * Write cached teacher results for one lifecycle row.
 * @param {number} liveItemId
 * @param {any} value
 * @param {any} [lifecycleRow]
 */
/**
 * Cached results for one lifecycle id using the latest deck row.
 * @param {number} liveItemId
 * @returns {any}
 */
function lifecycleResultsForLiveItemId(liveItemId) {
  const row = lastLiveItems.find((item) => Number(item?.id) === liveItemId);
  return lifecycleResultsForRow(liveItemId, row?.item, row);
}

function lifecycleResultsStore(liveItemId, value, lifecycleRow) {
  const key = lifecycleResultsCacheKey(
    liveItemId,
    value?.item,
    lifecycleRow || value?.item
  );
  const placement = String(lifecycleRow?.placement_key || value?.item?.placement_key || "").trim();
  const stamped =
    value && typeof value === "object"
      ? { ...value, ...(placement ? { placement_key: placement } : {}) }
      : value;
  lifecycleResults.set(key, stamped);
  const legacyId = String(Number(liveItemId) || 0);
  if (legacyId && legacyId !== key) lifecycleResults.delete(legacyId);
}

/**
 * Teacher-only bar-graph toggles. Default order, answer hidden.
 * Keyed by live item id, or the question id when the row has no item yet.
 * @type {Map<string, {order: "default"|"ranked", showKey: boolean}>}
 */
const mcGraphPrefs = new Map();

/**
 * Stable key for one question's results toggles.
 * @param {number} liveItemId
 * @param {any} card
 * @returns {string}
 */
function mcGraphItemKey(liveItemId, card) {
  const id = Number(liveItemId) || 0;
  if (id) return `item:${id}`;
  return `q:${String(card?.id || card?.item_id || "").trim()}`;
}

/**
 * Saved order and answer-key toggles. Missing cards use the defaults.
 * @param {string} itemKey
 * @returns {{order: "default"|"ranked", showKey: boolean}}
 */
function mcGraphPref(itemKey) {
  const key = String(itemKey || "");
  const saved = mcGraphPrefs.get(key);
  if (saved) {
    return {
      order: saved.order === "ranked" ? "ranked" : "default",
      showKey: Boolean(saved.showKey),
    };
  }
  const liveItemId = key.startsWith("item:") ? Number(key.slice(5)) || 0 : 0;
  const row = liveItemId
    ? lastLiveItems.find((item) => Number(item?.id) === liveItemId)
    : null;
  return {
    order: row?.results_order === "ranked" ? "ranked" : "default",
    showKey: Boolean(row?.show_answer),
  };
}

/**
 * Lifecycle id encoded in a results-graph key, or 0 before publish.
 * @param {string} itemKey
 * @returns {number}
 */
function liveItemIdFromGraphKey(itemKey) {
  const key = String(itemKey || "");
  if (!key.startsWith("item:")) return 0;
  return Number(key.slice(5)) || 0;
}

/**
 * Text button to the left of Close, in the same style as Close.
 *
 * The visible label is Minimize, or Restore while students have the
 * question collapsed. The accessible name says who it is for. The
 * teacher's own card stays open.
 *
 * @param {number} liveItemId
 * @param {unknown} minimized Current class flag.
 * @returns {string}
 */
function studentMinimizeButtonHtml(liveItemId, minimized) {
  const on = Boolean(minimized);
  const text = on ? "Restore" : "Minimize";
  const label = on ? "Restore for students" : "Minimize for students";
  return `<button type="button" class="secondary live-q-btn" data-minimize-live-item="${liveItemId}" aria-pressed="${on ? "true" : "false"}" aria-label="${label}">${text}</button>`;
}

/**
 * Collapse or restore the open question on student screens.
 *
 * One class flag on the existing settings route. Saved responses are not sent.
 * @param {number} liveItemId
 * @param {boolean} minimized
 * @returns {Promise<void>}
 */
async function setStudentsMinimized(liveItemId, minimized) {
  const sessionId = liveSessionId || readLiveSessionId();
  const id = Number(liveItemId) || 0;
  if (!sessionId || !id) return;
  const flag = Boolean(minimized);
  const index = lastLiveItems.findIndex((row) => Number(row.id) === id);
  const previous = index >= 0 ? Boolean(lastLiveItems[index].students_minimized) : false;
  if (index >= 0) {
    lastLiveItems[index] = { ...lastLiveItems[index], students_minimized: flag };
  }
  paintLiveQuestionCards();
  try {
    const result = await api(
      `/api/live-sessions/${sessionId}/items/${id}/settings`,
      {
        method: "PATCH",
        body: JSON.stringify({ students_minimized: flag }),
      }
    );
    adoptLiveItem(result?.item);
  } catch (err) {
    if (index >= 0) {
      lastLiveItems[index] = { ...lastLiveItems[index], students_minimized: previous };
    }
    paintLiveQuestionCards();
    throw err;
  }
}

/**
 * Store Show answer and bar order so student phones match this card.
 * @param {number} liveItemId
 * @param {{order: "default"|"ranked", showKey: boolean}} pref
 * @returns {Promise<void>}
 */
async function persistMcGraphPref(liveItemId, pref) {
  const sessionId = liveSessionId || readLiveSessionId();
  const id = Number(liveItemId) || 0;
  if (!sessionId || !id) return;
  const result = await api(
    `/api/live-sessions/${sessionId}/items/${id}/settings`,
    {
      method: "PATCH",
      body: JSON.stringify({
        show_answer: Boolean(pref.showKey),
        results_order: pref.order === "ranked" ? "ranked" : "default",
      }),
    }
  );
  adoptLiveItem(result?.item);
}

/**
 * Plain option label for stem comparison and a zero tally.
 * @param {unknown} option
 * @returns {string}
 */
function mcOptionLabel(option) {
  if (option && typeof option === "object") {
    return String(option.label || option.text || option.choice || "").trim();
  }
  return String(option ?? "").trim();
}

/**
 * True when a lifecycle row or its last results payload is a rank question.
 * @param {any} row
 * @param {any} prev
 * @returns {boolean}
 */
function lifecycleRowIsRank(row, prev) {
  const nested = row && row.item && typeof row.item === "object" ? row.item : {};
  const type = String(
    nested.type || nested.kind || row?.type || row?.kind || ""
  ).toLowerCase();
  if (type === "rank") return true;
  if (prev && prev.rank) return true;
  return String(prev?.tally?.kind || "") === "rank";
}

/**
 * Merge server-side per-item response counts into lifecycleResults.
 * Rank refetches when the count or rank revision moves. Group MC and
 * Individual-in-Group do not: those cards merge thin ``group_results``
 * and paint in place. Do not refreshLifecycleResults for a group light tick.
 * Class order itself stays on the ~1s hold in rankCollateHtml.
 * @param {Record<string, number>|null|undefined} counts
 * @param {Record<string, string>|null|undefined} [rankRevs]
 * @param {Record<string, any>|null|undefined} [choiceTallies] Bar counts from the same light poll.
 */
function adoptLifecycleResponseCounts(counts, rankRevs, choiceTallies) {
  if (!counts || typeof counts !== "object") return;
  const revs = rankRevs && typeof rankRevs === "object" ? rankRevs : {};
  let refreshGroups = false;
  for (const [id, count] of Object.entries(counts)) {
    const liveItemId = Number(id);
    if (!liveItemId) continue;
    const n = Number(count) || 0;
    const row = lastLiveItems.find((item) => Number(item?.id) === liveItemId);
    const prev = lifecycleResultsForRow(liveItemId, row?.item, row) || {};
    const seen = Object.prototype.hasOwnProperty.call(prev, "response_count");
    const previous = Number(prev.response_count) || 0;
    const rev = Object.prototype.hasOwnProperty.call(revs, id)
      ? String(revs[id] ?? "")
      : null;
    const prevRev = prev.rank_rev == null ? null : String(prev.rank_rev);
    lifecycleResultsStore(liveItemId, {
      ...prev,
      response_count: n,
      ...(rev == null ? {} : { rank_rev: rev }),
      tally: {
        ...(prev.tally && typeof prev.tally === "object" ? prev.tally : {}),
        responded: n,
        response_count: n,
      },
    }, row);
    if (lifecycleRowIsRank(row, prev)) {
      const missingCollate = !prev.rank && String(prev?.tally?.kind || "") !== "rank";
      const revChanged = rev != null && rev !== (prevRev ?? "");
      if (missingCollate || (seen && previous !== n) || revChanged) refreshGroups = true;
      continue;
    }
    const groupMode =
      String(row?.response_mode || prev.response_mode || "") === "group_consensus" ||
      String(row?.response_mode || prev.response_mode || "") === "group_submit" ||
      String(row?.response_mode || prev.response_mode || "") === "team_draw";
    const individualDraw =
      String(row?.item?.type || row?.type || "") === "team_draw" &&
      String(row?.response_mode || "") === "individual";
    if (individualDraw && (!seen || previous !== n)) refreshGroups = true;
    if (groupMode) {
      // Thin group_results paints in place. Do not refreshLifecycleResults on a light tick.
      continue;
    }
    // Individual questions: the count and the bars share this light tick.
    if (!seen || previous !== n) paintLifecycleProgressInPlace(liveItemId);
  }
  if (choiceTallies) adoptLifecycleChoiceTallies(choiceTallies);
  if (refreshGroups) void refreshLifecycleResults();
}

/**
 * Fold one light-poll choice tally into the card cache and repaint bars.
 *
 * Same payload as the answered counter. Does not fetch ``/results``.
 * @param {Record<string, any>|null|undefined} tallies
 */
function adoptLifecycleChoiceTallies(tallies) {
  if (!tallies || typeof tallies !== "object") return;
  for (const [id, tally] of Object.entries(tallies)) {
    const liveItemId = Number(id);
    if (!liveItemId || !tally || typeof tally !== "object") continue;
    const row = lastLiveItems.find((item) => Number(item?.id) === liveItemId);
    const prev = lifecycleResultsForRow(liveItemId, row?.item, row) || {};
    const choices = Array.isArray(tally.choices) ? tally.choices : [];
    lifecycleResultsStore(liveItemId, {
      ...prev,
      response_count: Number(tally.response_count ?? prev.response_count) || 0,
      tally: {
        ...(prev.tally && typeof prev.tally === "object" ? prev.tally : {}),
        ...tally,
        choices,
      },
    }, row);
    paintLifecycleBarsInPlace(liveItemId);
  }
}

/**
 * Host element for teacher question cards in the main list.
 *
 * @returns {HTMLElement[]}
 */
function liveQuestionCardHosts() {
  const host = $("live-question-list");
  return host instanceof HTMLElement ? [host] : [];
}

/**
 * One teacher question card in the main list or minimize dock.
 *
 * @param {number} liveItemId
 * @returns {HTMLElement|null}
 */
function liveQuestionCardForItem(liveItemId) {
  if (!liveItemId) return null;
  const token = `.live-question-card[data-live-item-id="${liveItemId}"]`;
  for (const host of liveQuestionCardHosts()) {
    const card = host.querySelector(token);
    if (card instanceof HTMLElement) return card;
  }
  return null;
}

/**
 * Options for the in-place bar update on one teacher card.
 *
 * @param {number} liveItemId
 * @returns {{order: "default"|"ranked", showKey: boolean, markKey: boolean, controls: boolean, itemKey: string}}
 */
function mcLiveBarOpts(liveItemId) {
  const row = lastLiveItems.find((item) => Number(item?.id) === liveItemId) || {};
  const itemKey = mcGraphItemKey(liveItemId, row);
  const pref = mcGraphPref(itemKey);
  return {
    order: pref.order,
    showKey: pref.showKey,
    markKey: true,
    controls: true,
    itemKey,
  };
}

/**
 * Replace or insert the bar graph on one individual card.
 *
 * A poll that only changes counts updates those bars from their current
 * width. The table is rebuilt when the choice list or the order toggle
 * changed. The teacher highlight stays on. Close is not required.
 * @param {number} liveItemId
 */
function paintLifecycleBarsInPlace(liveItemId) {
  if (!liveItemId) return;
  const card = liveQuestionCardForItem(liveItemId);
  if (!card) return;
  const result = lifecycleResultsForLiveItemId(liveItemId) || {};
  const tally = result.tally;
  if (!tallyHasResponses(tally)) {
    if (card.querySelector(".live-question-empty")) return;
    const graph = card.querySelector(".mc-results-graph");
    if (graph) graph.outerHTML = noResponsesYetHtml();
    return;
  }
  if (!tally || !Array.isArray(tally.choices) || !tally.choices.length) return;
  const row = lastLiveItems.find((item) => Number(item?.id) === liveItemId) || {};
  const opts = mcLiveBarOpts(liveItemId);
  const signature = [
    opts.order,
    opts.showKey ? "1" : "0",
    tally.choices
      .map((choice) => `${choice?.id}:${choice?.count}:${choice?.correct ? 1 : 0}`)
      .join("|"),
  ].join(";");
  const existing = card.querySelector(".mc-results-graph");
  if (existing && existing.getAttribute("data-mc-live") === signature) return;
  if (existing instanceof HTMLElement && syncMcResultsBars(existing, tally, opts).matched) {
    existing.setAttribute("data-mc-live", signature);
    return;
  }
  const question = row.item && typeof row.item === "object" ? row.item : {};
  const html = individualLifecycleResultsHtml(tally, opts.itemKey, {
    correctValue: question.correct_answer ?? question.key,
    tolerance: question.tolerance,
    toleranceKind: question.tolerance_kind,
  });
  if (!html) return;
  if (existing) existing.outerHTML = html;
  else {
    const progress = card.querySelector(".live-question-progress");
    if (progress) progress.insertAdjacentHTML("beforebegin", html);
    else card.querySelector(".live-question-card-main")?.insertAdjacentHTML("beforeend", html);
  }
  const painted = card.querySelector(".mc-results-graph");
  if (painted) painted.setAttribute("data-mc-live", signature);
}

/**
 * Patch one individual card's "N / M answered" line without remounting.
 * Eligible stays from the last full results.
 * @param {number} liveItemId
 */
function paintLifecycleProgressInPlace(liveItemId) {
  if (!liveItemId) return;
  const card = liveQuestionCardForItem(liveItemId);
  if (!card) return;
  const progress = card.querySelector(".live-question-progress");
  if (!progress) return;
  const result = lifecycleResultsForLiveItemId(liveItemId) || {};
  const answered = Number(result.response_count ?? result.tally?.responded ?? 0) || 0;
  const eligible = Number(result.eligible_count ?? result.tally?.present ?? 0) || 0;
  const text = `${answered} / ${Math.max(eligible, answered)} answered`;
  if (progress.textContent !== text) progress.textContent = text;
}

/**
 * Staff-only last submitter name from a thin team or a full log row.
 * @param {any} row
 * @returns {string}
 */
function submitterDisplayName(row) {
  const last = row?.last_submitter;
  if (last && typeof last === "object") return String(last.name || "").trim();
  return String(last || "").trim();
}

/**
 * ISO timestamp for a last submitter, when the thin bag sent one.
 * @param {any} row
 * @returns {string}
 */
function submitterAt(row) {
  const last = row?.last_submitter;
  if (last && typeof last === "object") return String(last.at || "").trim();
  return String(row?.last_submitter_at || "").trim();
}

/**
 * Soft relative age for a submitter timestamp.
 * @param {string} at
 * @returns {string}
 */
function softRelativeTime(at) {
  const then = Date.parse(String(at || ""));
  if (!Number.isFinite(then)) return "";
  const delta = Math.max(0, Math.round((Date.now() - then) / 1000));
  if (delta < 5) return "just now";
  if (delta < 60) return `${delta}s`;
  const minutes = Math.round(delta / 60);
  if (minutes < 60) return `${minutes}m`;
  return `${Math.round(minutes / 60)}h`;
}

/**
 * Awareness line: name and soft age. No re-submit count or ranking cue.
 * @param {any} row
 * @returns {string}
 */
function groupSubmitterLine(row) {
  const name = submitterDisplayName(row);
  if (!name) return "";
  const rel = softRelativeTime(submitterAt(row));
  return rel ? `last: ${name} · ${rel}` : `last: ${name}`;
}

/**
 * MCK-217: Student view and Hide names strip student-specific detail from
 * Questions cards (picks, submitter lines, member answers, custom names).
 * @returns {boolean}
 */
function questionsMaskStudentDetail() {
  return studentViewOn() || hideResponseNames;
}

/**
 * Team label on a Questions card while masking is on.
 * @param {number} index 0-based row index on the card.
 * @param {unknown} name Committed team name.
 * @returns {string}
 */
function maskedGroupLabel(index, name) {
  if (questionsMaskStudentDetail()) return `Group ${Number(index) + 1}`;
  const text = String(name || "").trim();
  return text || "Group";
}

/**
 * True when the teacher is showing something students could see on a projector
 * (MCK-64). The quiet strip is teacher-only and must not appear then.
 * @returns {boolean}
 */
function liveProjectingForQuietStrip() {
  if (Boolean(teacherState.scoreboard_visible)) return true;
  for (const surface of ["media", "canvas", "slides"]) {
    if (surfaceStatus(surface) === "active") return true;
  }
  const responses = $("live-responses-dialog");
  if (responses instanceof HTMLDialogElement && responses.open) return true;
  const rank = $("rank-score-dialog");
  if (rank instanceof HTMLDialogElement && rank.open) return true;
  return false;
}

/** Sync body class so CSS can hide quiet strips without a full group repaint. */
let lastQuietStripSuppressed = null;
function syncQuietStripSuppressed() {
  const on =
    studentViewOn() || hideResponseNames || liveProjectingForQuietStrip();
  document.body?.classList.toggle("is-quiet-strip-suppressed", on);
  if (lastQuietStripSuppressed !== on) {
    lastQuietStripSuppressed = on;
  }
}

/**
 * MCK-62: calm grey member dots under a group card (open = quiet).
 * Hidden while Student view, Hide names, or projecting is on (MCK-64 / MCK-199).
 * @param {boolean[]|null|undefined} dots
 * @returns {string}
 */
function quietMemberStripHtml(dots) {
  syncQuietStripSuppressed();
  if (
    studentViewOn() ||
    hideResponseNames ||
    liveProjectingForQuietStrip() ||
    !Array.isArray(dots) ||
    !dots.length
  ) {
    return "";
  }
  const marks = dots
    .map((open) => `<span class="quiet-member-dot${open ? " is-open" : ""}"></span>`)
    .join("");
  return `<div class="quiet-member-strip" aria-hidden="true">${marks}</div>`;
}

/**
 * Match a status-board row to its submitter log row.
 * @param {any[]} log
 * @param {any} row
 * @returns {any}
 */
function submitterLogRow(log, row) {
  const id = Number(row?.team_id) || 0;
  if (id) {
    const hit = log.find((item) => Number(item?.team_id) === id);
    if (hit) return hit;
  }
  const name = String(row?.team_name || "");
  return log.find((item) => String(item?.team_name || "") === name) || row;
}

/**
 * Lifecycle id stamped on a group results host.
 * @param {any} result
 * @returns {number}
 */
function groupResultsHostId(result, liveItemId) {
  return Number(liveItemId || result?.live_item_id || result?.item?.id) || 0;
}

/** MCK-155 S3: teacher right/wrong copy (Wonder v2 ``mark.*``). */
const MARK_COPY = Object.freeze({
  correct: "Correct",
  incorrect: "Incorrect",
  summary: "{k} of {n} groups correct",
  hideKey: "Hide key",
});

/** Teacher-local Hide key (this browser only; never sent to students). */
const HIDE_KEY_STORE = "lloves.live.hideKey";

/** @returns {boolean} */
function hideKeyOn() {
  try {
    return window.localStorage.getItem(HIDE_KEY_STORE) === "1";
  } catch {
    return false;
  }
}

/**
 * MCK-155 S3: apply Hide key to the Questions list and the toggle.
 * Hides the "Answer X" chips and every right/wrong mark, so the teacher
 * can project the live view without giving the answer away.
 */
function applyHideKey() {
  const on = hideKeyOn();
  const layout = $("live-questions-layout");
  layout?.classList.toggle("is-key-hidden", on);
  $("live-question-list")?.classList.toggle("is-key-hidden", on);
  const btn = $("live-hide-key-btn");
  if (btn) btn.setAttribute("aria-pressed", on ? "true" : "false");
  // MCK-155 gate MED-1: the Responses dialog follows Hide key too. Marks
  // read "Answered" and "+1 Everyone correct" is hidden, so a shared
  // screen never shows who was right.
  const dialog = $("live-responses-dialog");
  dialog?.classList.toggle("is-key-hidden", on);
  const correct = dialog?.querySelector('[data-response-select="correct"]');
  if (correct instanceof HTMLButtonElement) correct.hidden = on;
  if (dialog instanceof HTMLDialogElement && dialog.open) {
    paintQuestionResponses(lastResponseRows, true);
  }
}

$("live-hide-key-btn")?.addEventListener("click", () => {
  try {
    window.localStorage.setItem(HIDE_KEY_STORE, hideKeyOn() ? "0" : "1");
  } catch {
    /* storage off: the toggle simply does not stick */
  }
  applyHideKey();
});
applyHideKey();

/**
 * MCK-155 S3: icon + word mark for one answer. Teacher only.
 * Hidden with the key when "Hide key" is on.
 * @param {boolean|null|undefined} correct
 * @returns {string} Empty when the question has no key.
 */
function answerMarkHtml(correct) {
  if (correct !== true && correct !== false) return "";
  return correct
    ? `<span class="live-mark is-correct" data-key-mark><span aria-hidden="true">✓</span> ${MARK_COPY.correct}</span>`
    : `<span class="live-mark is-incorrect" data-key-mark><span aria-hidden="true">✗</span> ${MARK_COPY.incorrect}</span>`;
}

/**
 * MCK-155 S3: "{k} of {n} groups correct" over groups that sent.
 * @param {any} result
 * @returns {string}
 */
function groupCorrectSummaryHtml(result) {
  if (!result?.answer_key) return "";
  const board = Array.isArray(result?.status_board) ? result.status_board : [];
  const sent = board.filter((row) => row.submitted);
  if (!sent.length) return "";
  const k = sent.filter((row) => row.correct === true).length;
  const text = MARK_COPY.summary.replace("{k}", String(k)).replace("{n}", String(sent.length));
  return `<p class="live-mark-summary" data-key-mark>${escapeHtml(text)}</p>`;
}

/**
 * MCK-155 PR C option B: each member's own pick, staff only, with a small
 * ✓ / ✗ on keyed MC (hidden by Hide key like every other mark).
 * @param {any} row Status-board row with ``picks``.
 * @returns {string}
 */
function groupPicksHtml(row) {
  if (questionsMaskStudentDetail()) return "";
  if (!Array.isArray(row?.picks)) return "";
  const picks = row.picks;
  const total = Math.max(Number(row.member_count) || 0, picks.length);
  const progress = row.pick_step
    ? `<span class="group-picks-progress">${escapeHtml(
        PICKS_COPY.progress.replace("{k}", String(picks.length)).replace("{n}", String(total))
      )}</span>`
    : "";
  const list = picks
    .map((pick) => {
      const mark =
        pick.correct === true
          ? `<span class="live-mark is-correct is-small" data-key-mark><span aria-hidden="true">✓</span><span class="sr-only"> ${MARK_COPY.correct}</span></span>`
          : pick.correct === false
            ? `<span class="live-mark is-incorrect is-small" data-key-mark><span aria-hidden="true">✗</span><span class="sr-only"> ${MARK_COPY.incorrect}</span></span>`
            : "";
      return `<span class="group-pick">${escapeHtml(pick.name || "")} ${escapeHtml(pick.value || "")}${mark}</span>`;
    })
    .join(" · ");
  return `<span class="group-picks" aria-label="${escapeHtml(PICKS_COPY.label)}">${progress}${list}</span>`;
}

/**
 * MCK-171: optimistic Team challenge ticks, by live item id, until the
 * settings PATCH lands.
 * @type {Map<number, {on: boolean}>}
 */
const rankRaceIntent = new Map();

/** MCK-155 PR C teacher copy (NEW strings; listed in the change note). */
const PICKS_COPY = Object.freeze({
  progress: "{k} of {n} picked · ",
  label: "Each student's pick",
  moveOn: "Start group step",
});

/** MCK-155 PR C take-turns teacher copy (Wonder v2 where it exists). */
const TURNS_COPY = Object.freeze({
  progress: "{k} of {n} placed",
  holder: " · {name}'s turn",
  // Gate LOW-1 (NEW, for the Wonder pass): name everyone Skip will pass.
  waitingOn: " · Waiting on {names}",
  skip: "Skip",
  skipLabel: "Skip {names}",
  skipConfirm: "Skip {names}? Each of them loses this turn.",
  skipped: "Skipped {names}.",
  sent: "Sent",
});

/** MCK-467: per student, this question only. */
const QUESTION_SKIP_COPY = Object.freeze({
  action: "Skip for this question",
  status: "Skipped — catch-up required.",
  label: "Skip {name} for this question",
});

/**
 * One row per student the group is waiting on, plus anyone already skipped.
 * Names stay hidden while Student view or Hide names is on.
 * @param {unknown} waits ``[{student_id, name, skipped}]``.
 * @param {number} liveItemId
 * @param {number} teamId
 * @returns {string}
 */
function questionWaitHtml(waits, liveItemId, teamId) {
  if (questionsMaskStudentDetail()) return "";
  const rows = Array.isArray(waits) ? waits : [];
  if (!rows.length) return "";
  const itemId = Number(liveItemId) || 0;
  const groupId = Number(teamId) || 0;
  return `<ul class="question-skip-list">${rows
    .map((row) => {
      const name = String(row?.name || "").trim();
      if (!name) return "";
      if (row?.skipped) {
        return `<li><span class="question-skip-name">${escapeHtml(name)}</span> <span class="question-skip-status">${escapeHtml(
          QUESTION_SKIP_COPY.status
        )}</span></li>`;
      }
      const label = QUESTION_SKIP_COPY.label.replace("{name}", name);
      return `<li><span class="question-skip-name">${escapeHtml(name)}</span> <button type="button" class="secondary live-q-btn" data-question-skip="${itemId}" data-team-id="${groupId}" data-student-id="${
        Number(row?.student_id) || 0
      }" aria-label="${escapeHtml(label)}">${escapeHtml(QUESTION_SKIP_COPY.action)}</button></li>`;
    })
    .join("")}</ul>`;
}

/** Gate LOW-1: last Skip per group, shown until the next placement. */
const turnSkipNotes = new Map();

/**
 * MCK-171: Team challenge items where this teacher left the challenge view
 * (teacher-local, like Hide key). The card then shows the normal stack.
 * @type {Set<number>}
 */
const raceViewOff = new Set();

/**
 * MCK-171: last server step seen per closed challenge (the server owns the
 * step; Next asks for exactly step+1): 0..n rows revealed, n+1 points,
 * n+2 podium.
 * @type {Map<number, number>}
 */
const raceStep = new Map();
/** MCK-171: race items with a Next POST in flight (Next is disabled meanwhile). */
const raceStepInFlight = new Set();

/**
 * MCK-219: keep hand-scored ranks on the question card (Score teams), not
 * the projector reveal the students already have on their phones.
 * @param {number} liveItemId
 * @param {any} entry ``lifecycleResults`` row (group submit view).
 */
function skipTeacherRaceRevealFor(liveItemId, entry) {
  const id = Number(liveItemId) || 0;
  if (!id || !entry || typeof entry !== "object") return;
  if (teacherSkipsRaceReveal(entry?.race?.results)) raceViewOff.add(id);
}

/**
 * @param {number} liveItemId
 * @param {any} race Teacher ``race`` block.
 * @returns {Set<number>}
 */
/**
 * Team-challenge chrome on a group rank card, or "" when the compact
 * stack should show.
 *
 * MCK-274: while the question is open the teacher card is the MCK-154
 * stack. Projector lanes (large type, team shapes) are not that card.
 * After Close, hand-scored ranks still skip the projector reveal
 * (MCK-219) so Score teams (MCK-185) can open.
 * @param {any} result
 * @param {boolean} revealed
 * @param {number} liveItemId
 * @returns {string}
 */
function rankRaceTeacherHtml(result, revealed, liveItemId) {
  const race = result?.race;
  if (!race || typeof race !== "object") return "";
  if (raceViewOff.has(liveItemId)) return "";
  // MCK-274: published team rank stays on the compact stack.
  if (!revealed) return "";
  if (!race.results) return "";
  // MCK-219: hand-scored ranks skip the teacher reveal entirely.
  if (teacherSkipsRaceReveal(race.results)) return "";
  return raceResultsHtml(race.results, liveItemId, {
    step: raceStepFor(liveItemId, race.results),
    stem: raceStem(result?.item),
    busy: raceStepInFlight.has(liveItemId),
    // MCK-185: the full-order line under the results (names only).
    footHtml: fullOrderHtml(result?.full_order),
  });
}

/**
 * MCK-171: "Team challenge view" link back from the normal stack.
 * @param {any} result
 * @param {number} liveItemId
 * @returns {string}
 */
function rankRaceEnterHtml(result, liveItemId) {
  if (!result?.race || !raceViewOff.has(liveItemId)) return "";
  // MCK-219: no link back into a reveal the teacher no longer runs.
  if (teacherSkipsRaceReveal(result.race.results)) return "";
  // MCK-185: the spots results reopen under their own title.
  const label = result.race.challenge === false ? RESULTS_COPY.revealTitle : RACE_COPY.view;
  return `<p class="race-view-enter"><button type="button" class="link-button" data-race-view-toggle="${liveItemId}">${escapeHtml(
    label
  )}</button></p>`;
}

/**
 * MCK-185 "Score teams" pop-up state: which question, the stepper values
 * changed but not yet assigned, the "Give as" rule, and an in-flight flag.
 */
const rankScore = { itemId: 0, drafts: new Map(), rule: "each_member", busy: false, error: "" };

/**
 * True when the teacher may open "Score teams" on the question card
 * (hand-scored group answer-order ranks after Close).
 * @param {any} results Teacher ``race.results``.
 * @param {number} liveItemId
 * @returns {boolean}
 */
function rankScoreReady(results, liveItemId) {
  void liveItemId;
  return Boolean(results) && teacherSkipsRaceReveal(results);
}

/**
 * Paint the pop-up from the cached results (never auto-opened).
 * @param {{focus?: string}} [opts] CSS selector to refocus after painting.
 */
function paintRankScoreDialog(opts = {}) {
  const dialog = $("rank-score-dialog");
  if (!(dialog instanceof HTMLDialogElement) || !rankScore.itemId) return;
  const result = lifecycleResultsForLiveItemId(rankScore.itemId) || {};
  const results = result?.race?.results;
  if (!results) {
    if (dialog.open) dialog.close();
    return;
  }
  dialog.innerHTML = scoreTeamsDialogHtml(results, rankScore.itemId, {
    stem: raceStem(result?.item),
    teamOrder: (overlayState?.teams || []).map((team) => Number(team.id) || 0),
    drafts: rankScore.drafts,
    rule: rankScore.rule,
    busy: rankScore.busy,
  });
  if (rankScore.error) {
    dialog
      .querySelector(".rank-score-help")
      ?.insertAdjacentHTML("afterend", `<p class="field-error rank-score-error" role="alert">${escapeHtml(rankScore.error)}</p>`);
  }
  if (opts.focus) {
    const el = dialog.querySelector(opts.focus);
    if (el instanceof HTMLElement && !el.hasAttribute("disabled")) el.focus();
  }
}

/**
 * Open (or reopen) "Score teams" for one question.
 * @param {number} liveItemId
 */
function openRankScoreDialog(liveItemId) {
  const dialog = $("rank-score-dialog");
  if (!(dialog instanceof HTMLDialogElement) || !liveItemId) return;
  if (rankScore.itemId !== liveItemId) {
    rankScore.drafts = new Map();
    rankScore.rule = "each_member";
  }
  rankScore.itemId = liveItemId;
  rankScore.error = "";
  paintRankScoreDialog();
  if (!dialog.open) dialog.showModal();
}

/**
 * Assign one row, or every new / changed row ("Assign all"). Re-assigning
 * replaces that team's earlier award on this question (server side), so
 * nothing stacks. Then refresh the podium card, the dialog and the tally.
 * @param {number[] | null} teamIds ``null`` for Assign all.
 */
async function assignRankScores(teamIds) {
  const sessionId = liveSessionId || readLiveSessionId();
  const itemId = rankScore.itemId;
  const result = lifecycleResultsForLiveItemId(itemId) || {};
  const results = result?.race?.results;
  if (!sessionId || !itemId || !results || rankScore.busy) return;
  const rows = scoreTeamsRows(results, {
    teamOrder: (overlayState?.teams || []).map((team) => Number(team.id) || 0),
    drafts: rankScore.drafts,
  });
  const pick = teamIds === null ? scoreTeamsPending(rows) : rows.filter((row) => row.sent && teamIds.includes(row.teamId));
  if (!pick.length) return;
  rankScore.busy = true;
  rankScore.error = "";
  paintRankScoreDialog();
  try {
    const payload = await api(`/api/live-sessions/${sessionId}/items/${itemId}/rank-points`, {
      method: "POST",
      body: JSON.stringify({
        awards: pick.map((row) => ({ team_id: row.teamId, points: row.value })),
        team_rule: rankScore.rule,
      }),
    });
    if (payload?.results) {
      const row = lastLiveItems.find((item) => Number(item?.id) === itemId);
      const entry = lifecycleResultsForRow(itemId, row?.item, row) || {};
      lifecycleResultsStore(
        itemId,
        { ...entry, race: { ...(entry.race || {}), results: payload.results } },
        row
      );
    }
    for (const row of pick) rankScore.drafts.delete(row.teamId);
    // Class list and scoring totals from the award reply itself, at once.
    if (payload?.game && typeof payload.game === "object") applyRankScoreGame(payload.game);
  } catch (err) {
    rankScore.error = String(err?.message || err || "Could not assign points");
  } finally {
    rankScore.busy = false;
  }
  paintRankScoreDialog({ focus: teamIds === null ? "[data-score-close]" : `[data-score-team="${pick[0].teamId}"] [data-score-assign]` });
  paintLiveQuestionCards();
  await refreshRaceGamePoints();
  // An attendance poll already in flight when we assigned can land after
  // this with the old game_points; refetch once more so the totals heal.
  window.setTimeout(() => void refreshRaceGamePoints(), 1500);
}

/**
 * MCK-185 gate LOW-1: true when totals at ``ver`` are not older than the
 * ones on screen (then remember ``ver``). Unknown versions are accepted.
 * @param {any} ver ``{game_id, seq}`` from ``/state``, or a game state's
 *   ``game`` block (``{id, event_seq}``).
 * @returns {boolean}
 */
function adoptGamePointsVer(ver) {
  if (!ver || typeof ver !== "object") return true;
  const gameId = Number(ver.game_id ?? ver.id);
  const seq = Number(ver.seq ?? ver.event_seq);
  if (!Number.isFinite(gameId) || !Number.isFinite(seq)) return true;
  const key = gamePointsKey(ver, gameId);
  if (gamePointsVer && gamePointsVer.key === key) {
    if (seq < gamePointsVer.seq) return false;
  } else if (gamePointsVer) {
    // Another game since the totals on screen: drop them, never merge.
    sessionGamePoints = {};
  }
  gamePointsVer = { game_id: gameId, key, seq };
  return true;
}

/**
 * Game identity for ``adoptGamePointsVer``: ``/state`` sends ``game_key``;
 * a game state's ``game`` block has ``id``, ``session_id`` and ``created_at``.
 * @param {any} ver
 * @param {number} gameId
 * @returns {string}
 */
function gamePointsKey(ver, gameId) {
  if (typeof ver.game_key === "string" && ver.game_key) return ver.game_key;
  return `${gameId}|${ver.session_id ?? ""}|${ver.created_at ?? ""}`;
}

/**
 * MCK-185 gate LOW-3: forget the totals' version when a game ends, is
 * quit or a new one begins, so the next game's totals are never ignored.
 */
function resetGamePointsVer() {
  gamePointsVer = null;
}

/**
 * Paint the Class list and the live scoring panel from a game state the
 * server just returned (same as a Class list chip, ``postScoreFromButton``).
 * @param {any} game ``game_state`` payload.
 */
function applyRankScoreGame(game) {
  adoptGamePointsVer(game?.game);
  overlayState = game;
  const nextPoints = { ...sessionGamePoints };
  for (const student of game.students || []) {
    if (student.id == null) continue;
    const pts = Number(student.session_points ?? student.points ?? student.game_points);
    if (Number.isFinite(pts)) nextPoints[String(student.id)] = pts;
  }
  sessionGamePoints = nextPoints;
  liveStamp = "";
  if (isScoringLive()) void openLiveScoring(overlayState, { stayOnScore: true });
  renderAttendanceList();
}

$("rank-score-dialog")?.addEventListener("click", (event) => {
  const target = event.target instanceof Element ? event.target : null;
  if (!target) return;
  const dialog = $("rank-score-dialog");
  if (target.closest("[data-score-close]")) {
    // Closing awards nothing.
    if (dialog instanceof HTMLDialogElement) dialog.close();
    return;
  }
  if (target.closest("[data-score-all]")) {
    void assignRankScores(null);
    return;
  }
  const row = target.closest("[data-score-team]");
  const teamId = Number(row?.getAttribute("data-score-team")) || 0;
  if (!teamId) return;
  const stepBtn = target.closest("[data-score-step]");
  if (stepBtn) {
    const input = row?.querySelector("[data-score-value]");
    const now = Math.max(0, Math.round(Number(input instanceof HTMLInputElement ? input.value : 0) || 0));
    const delta = Number(stepBtn.getAttribute("data-score-step")) || 0;
    rankScore.drafts.set(teamId, Math.min(999, Math.max(0, now + delta)));
    paintRankScoreDialog({ focus: `[data-score-team="${teamId}"] [data-score-step="${delta}"]` });
    return;
  }
  if (target.closest("[data-score-assign]")) void assignRankScores([teamId]);
});

$("rank-score-dialog")?.addEventListener("change", (event) => {
  const target = event.target;
  if (target instanceof HTMLSelectElement && target.matches("[data-score-rule]")) {
    rankScore.rule = target.value;
    return;
  }
  if (target instanceof HTMLInputElement && target.matches("[data-score-value]")) {
    const teamId = Number(target.closest("[data-score-team]")?.getAttribute("data-score-team")) || 0;
    if (!teamId) return;
    rankScore.drafts.set(teamId, Math.min(999, Math.max(0, Math.round(Number(target.value) || 0))));
    paintRankScoreDialog({ focus: `[data-score-team="${teamId}"] [data-score-assign]` });
  }
});

/**
 * MCK-171: teacher "Lock in for {team}" on a Team challenge.
 * @param {number} liveItemId
 * @param {number} teamId
 */
/**
 * MCK-171: reveal step on screen: the furthest of this tab's Next presses
 * and the server's stored step (a reload resumes where the room is).
 * @param {number} liveItemId
 * @param {any} results Teacher ``race.results``.
 * @returns {number}
 */
function raceStepFor(liveItemId, results) {
  // The server's step is the truth (it only moves one screen at a time).
  // The local copy only fills in until the results land.
  const server = Number(results?.step);
  if (Number.isFinite(server) && results && "step" in results) return server;
  return raceStep.get(liveItemId) || 0;
}

/**
 * MCK-171: store the server's step and results for a race item.
 * @param {number} liveItemId
 * @param {any} payload
 */
function applyRankRaceStep(liveItemId, payload) {
  const step = Number(payload?.step);
  if (Number.isFinite(step)) raceStep.set(liveItemId, step);
  const entry = lifecycleResultsForLiveItemId(liveItemId);
  if (payload?.results && entry?.race) {
    lifecycleResultsStore(
      liveItemId,
      {
        ...entry,
        race: { ...entry.race, results: payload.results },
      },
      lastLiveItems.find((item) => Number(item?.id) === liveItemId)
    );
  }
}

/**
 * MCK-171: reload game points after the points step so the class list
 * and scoreboard show the team payout without a page reload.
 */
async function refreshRaceGamePoints() {
  try {
    const state = await api(`/api/classes/${classId}/game`);
    if (!state || typeof state !== "object") return;
    if (!adoptGamePointsVer(state.game)) return;
    overlayState = state;
    const nextPoints = { ...sessionGamePoints };
    for (const student of state.students || []) {
      if (student.id == null) continue;
      const pts = Number(student.session_points ?? student.points ?? student.game_points);
      if (Number.isFinite(pts)) nextPoints[String(student.id)] = pts;
    }
    sessionGamePoints = nextPoints;
    if (isScoringLive()) {
      liveStamp = "";
      void openLiveScoring(overlayState, { stayOnScore: true });
    }
  } catch (_) {
    /* the next attendance poll carries game_points too */
  }
  renderAttendanceList();
}

/**
 * MCK-171: ask the server to move the projector one screen, to ``step``.
 * The server only accepts the exact next step; a 409 (double-click, or
 * another tab got there first) carries the real step, and we resync to it
 * quietly. Phones show points, then the podium, and game points land,
 * only at those steps.
 * @param {number} liveItemId
 * @param {number} step
 */
async function postRankRaceStep(liveItemId, step) {
  const sessionId = liveSessionId || readLiveSessionId();
  if (!sessionId || !liveItemId) return;
  if (raceStepInFlight.has(liveItemId)) return;
  raceStepInFlight.add(liveItemId);
  paintLiveQuestionCards();
  let payload = null;
  try {
    const response = await fetch(
      `/api/live-sessions/${sessionId}/items/${liveItemId}/race-step`,
      {
        method: "POST",
        credentials: "same-origin",
        headers: { Accept: "application/json", "Content-Type": "application/json" },
        body: JSON.stringify({ step }),
      }
    );
    payload = await response.json().catch(() => null);
    if (!response.ok && response.status !== 409) payload = null;
  } catch (_) {
    payload = null;
  } finally {
    raceStepInFlight.delete(liveItemId);
  }
  if (payload) applyRankRaceStep(liveItemId, payload);
  paintLiveQuestionCards();
  // Points screen is n+1 (rank_challenge.points_step). MCK-185: nothing
  // pays at any step unless the MCK-171 payout is switched back on.
  const points = (Number(payload?.results?.total) || 0) + 1;
  if (payload?.ok && payload?.results?.pays === true && Number(payload.step) >= points) {
    await refreshRaceGamePoints();
  }
}

async function lockRankRaceTeam(liveItemId, teamId) {
  const sessionId = liveSessionId || readLiveSessionId();
  if (!sessionId || !liveItemId || !teamId) return;
  const result = await api(`/api/live-sessions/${sessionId}/items/${liveItemId}/rank-lock`, {
    method: "POST",
    body: JSON.stringify({ team_id: teamId }),
  });
  if (result?.view) {
    lifecycleResultsStore(
      liveItemId,
      { ...result.view, live_item_id: liveItemId },
      lastLiveItems.find((item) => Number(item?.id) === liveItemId)
    );
  }
  paintLiveQuestionCards();
}

/**
 * Names joined for the teacher Skip copy ("Eli and Gus", "A, B and C").
 * @param {unknown[]} names
 * @returns {string}
 */
function skipNameList(names) {
  const list = (Array.isArray(names) ? names : []).map((n) => String(n || "").trim()).filter(Boolean);
  if (list.length < 2) return list.join("");
  return `${list.slice(0, -1).join(", ")} and ${list[list.length - 1]}`;
}

/**
 * One progress line per group for a take-turns rank, with Skip.
 * @param {any} result
 * @param {number} liveItemId
 * @returns {string}
 */
function rankTurnsTeacherHtml(result, liveItemId) {
  const rows = Array.isArray(result?.turns) ? result.turns : [];
  if (!rows.length) return "";
  const mask = questionsMaskStudentDetail();
  return `<ul class="rank-turns-teacher" aria-label="Take turns">${rows
    .map((row, index) => {
      const total = Number(row.total) || 0;
      const placed = Math.min(total, Number(row.placed) || 0);
      const dots = `<span class="rank-turn-dots" aria-hidden="true">${"●".repeat(placed)}${"○".repeat(
        Math.max(0, total - placed)
      )}</span>`;
      const names = mask ? [] : Array.isArray(row.next_names) ? row.next_names : [];
      const who = skipNameList(names);
      const holder =
        mask || !names.length
          ? ""
          : names.length === 1
            ? TURNS_COPY.holder.replace("{name}", String(names[0]))
            : names.length > 1 && row.can_skip
              ? TURNS_COPY.waitingOn.replace("{names}", who)
              : "";
      const text = row.done
        ? TURNS_COPY.sent
        : `${TURNS_COPY.progress.replace("{k}", String(placed)).replace("{n}", String(total))}${holder}`;
      const skip =
        !mask && row.can_skip
          ? `<button type="button" class="secondary live-q-btn" data-rank-turn-skip="${Number(liveItemId) || 0}" data-team-id="${Number(row.team_id) || 0}" data-skip-names="${escapeHtml(who)}" data-skip-count="${names.length}"${
              who ? ` aria-label="${escapeHtml(TURNS_COPY.skipLabel.replace("{names}", who))}"` : ""
            }>${TURNS_COPY.skip}</button>`
          : "";
      const noteKey = `${Number(liveItemId) || 0}:${Number(row.team_id) || 0}`;
      const note = turnSkipNotes.get(noteKey);
      if (note && note.placed !== placed) turnSkipNotes.delete(noteKey);
      const noteHtml =
        note && note.placed === placed
          ? `<span class="rank-turn-skip-note" role="status">${escapeHtml(note.text)}</span>`
          : "";
      const questionWaits = questionWaitHtml(row.question_waits, liveItemId, row.team_id);
      const teamLabel = maskedGroupLabel(index, row.team_name);
      return `<li data-turn-team="${Number(row.team_id) || 0}"><span>${escapeHtml(teamLabel)}</span>${dots}<span class="rank-turn-progress">${escapeHtml(text)}</span>${skip}${noteHtml}${questionWaits}</li>`;
    })
    .join("")}</ul>`;
}

/**
 * Waiting / check board with a soft submitter line. Answers stay out.
 * @param {any} result
 * @returns {string}
 */
function groupStatusBoardHtml(result, liveItemId) {
  const board = Array.isArray(result?.status_board) ? result.status_board : [];
  const log = Array.isArray(result?.submitter_log) ? result.submitter_log : [];
  const rows = board.length ? board : log;
  if (!rows.length) {
    return `<p class="hint compact">Groups appear here after publish.</p>`;
  }
  const mask = questionsMaskStudentDetail();
  return `<ul class="group-status-board" aria-label="Group status">${rows
    .map((row, index) => {
      const source = submitterLogRow(log, row);
      const submitted =
        Boolean(row.submitted) || String(row.status || source.status || "") === "submitted";
      const mark = submitted ? "✓" : "Waiting";
      const line = mask ? "" : groupSubmitterLine(source);
      // MCK-155 S3: keyed group MC gets a right/wrong mark once sent.
      const keyMark = submitted ? answerMarkHtml(row.correct) : "";
      const quietStrip = quietMemberStripHtml(row.quiet_dots);
      const teamLabel = maskedGroupLabel(index, row.team_name || source.team_name);
      return `<li>
        <span>${escapeHtml(teamLabel)}</span>
        <span class="group-status-mark">${mark}</span>
        ${keyMark}
        ${line ? `<span class="group-submitter-log">${escapeHtml(line)}</span>` : ""}
        ${groupPicksHtml(row)}
        ${questionWaitHtml(row.question_waits, liveItemId || result?.item?.id, row.team_id)}
        ${quietStrip}
      </li>`;
    })
    .join("")}</ul>`;
}

/**
 * Merge thin light-poll ``group_results`` into lifecycleResults.
 * Diffs ``response_seq`` (vote total, status, submitter time) and skips
 * an unchanged item. Does not call refreshLifecycleResults.
 * @param {Record<string, any>|null|undefined} bag
 * @returns {boolean} True when at least one item changed.
 */
function adoptLightGroupResults(bag) {
  if (!bag || typeof bag !== "object") return false;
  let changed = false;
  for (const [id, entry] of Object.entries(bag)) {
    const liveItemId = Number(id);
    if (!liveItemId || !entry || typeof entry !== "object") continue;
    const teams = Array.isArray(entry.teams) ? entry.teams : [];
    const seq = String(entry.response_seq ?? "");
    const row = lastLiveItems.find((item) => Number(item?.id) === liveItemId);
    const prev = lifecycleResultsForRow(liveItemId, row?.item, row) || {};
    if (seq && seq === String(prev.group_response_seq || "")) continue;
    const mode = String(entry.response_mode || prev.response_mode || "group_submit");
    if (mode === "team_draw") {
      const mysterySteps = Array.isArray(entry.mystery_steps)
        ? entry.mystery_steps
        : prev.mystery_steps;
      lifecycleResultsStore(liveItemId, {
        ...prev,
        live_item_id: liveItemId,
        response_mode: "team_draw",
        group_response_seq: seq,
        prompt: String(entry.prompt || prev.prompt || ""),
        mystery_rule: Boolean(entry.mystery_rule ?? prev.mystery_rule),
        mystery_steps: Array.isArray(mysterySteps) ? mysterySteps : [],
        item: prev.item,
        status_board: teams.map((team) => ({
          team_id: Number(team.team_id) || 0,
          team_name: String(team.team_name || "Team"),
          submitted: team.status === "submitted",
          status_label: team.status === "submitted" ? "✓ submitted" : "drawing…",
          title: String(team.title || "").trim(),
        })),
        response_count: teams.filter((team) => team.status === "submitted").length,
        eligible_count: teams.length,
      }, row);
    } else if (mode === "group_consensus") {
      const prevTeams = new Map(
        (Array.isArray(prev.teams) ? prev.teams : []).map((team) => [
          Number(team?.team_id) || 0,
          team,
        ])
      );
      const keepAnswers = Boolean(prev.answers_revealed);
      lifecycleResultsStore(liveItemId, {
        ...prev,
        live_item_id: liveItemId,
        response_mode: "group_consensus",
        group_response_seq: seq,
        answers_revealed: keepAnswers,
        teams: teams.map((team) => {
          const teamId = Number(team.team_id) || 0;
          const old = prevTeams.get(teamId) || {};
          return {
            team_id: teamId,
            team_name: String(team.team_name || old.team_name || "Team"),
            status: team.status === "submitted" ? "finalized" : "collecting_votes",
            vote_count: Number(team.vote_count) || 0,
            eligible_count: Number(team.eligible_count) || 0,
            last_submitter: team.last_submitter || null,
          ...(Array.isArray(team.quiet_dots) ? { quiet_dots: team.quiet_dots } : {}),
          ...(Array.isArray(team.question_waits) ? { question_waits: team.question_waits } : {}),
          final_answer: keepAnswers ? old.final_answer || null : null,
            member_answers: keepAnswers ? old.member_answers : undefined,
            vote_summary: keepAnswers ? old.vote_summary : undefined,
          };
        }),
      }, row);
    } else {
      const next = {
        ...prev,
        live_item_id: liveItemId,
        response_mode: mode,
        group_response_seq: seq,
        response_count: teams.filter((team) => team.status === "submitted").length,
        eligible_count: teams.length,
        status_board: teams.map((team) => ({
          team_id: Number(team.team_id) || 0,
          team_name: String(team.team_name || "Group"),
          submitted: team.status === "submitted",
          // MCK-155 S3: staff-only right/wrong on keyed group MC.
          ...(typeof team.correct === "boolean" ? { correct: team.correct } : {}),
          // MCK-155 PR C option B: own picks, staff only.
          ...(Array.isArray(team.picks)
            ? { picks: team.picks, pick_step: Boolean(team.pick_step), member_count: Number(team.eligible_count) || 0 }
            : {}),
          // MCK-62: quiet-member strip (bools only; no names).
          ...(Array.isArray(team.quiet_dots) ? { quiet_dots: team.quiet_dots } : {}),
          ...(Array.isArray(team.question_waits) ? { question_waits: team.question_waits } : {}),
        })),
        ...(teams.some((team) => Array.isArray(team.picks))
          ? { any_picking: teams.some((team) => team.pick_step) }
          : {}),
        // MCK-155 PR C take turns: progress rows + Skip ride the light poll.
        ...(Array.isArray(entry.turns) ? { rank_mode: "turns", turns: entry.turns } : {}),
        // MCK-171: Team challenge lanes ride the light poll too.
        ...(entry.race && typeof entry.race === "object" ? { race: entry.race } : {}),
        submitter_log: teams.map((team) => ({
          team_id: Number(team.team_id) || 0,
          team_name: String(team.team_name || "Group"),
          last_submitter: team.last_submitter || null,
        })),
      };
      delete next.reveal;
      lifecycleResultsStore(liveItemId, next, row);
    }
    changed = true;
  }
  if (changed) paintGroupResultsInPlace();
  return changed;
}

/**
 * Patch consensus cards and SubmitterLog without remounting the question list.
 */
function paintGroupResultsInPlace(force = false) {
  const roots = [$("live-question-list")].filter(
    (row) => row instanceof HTMLElement
  );
  if (!roots.length) return;
  roots.forEach((host) => {
  host.querySelectorAll(".live-question-card[data-live-item-id]").forEach((card) => {
    const liveItemId = Number(card.getAttribute("data-live-item-id")) || 0;
    if (!liveItemId) return;
    const result = lifecycleResultsForLiveItemId(liveItemId);
    if (!result) return;
    const mode = String(result.response_mode || "");
    if (mode !== "group_submit" && mode !== "group_consensus" && mode !== "team_draw") return;
    const seq = String(result.group_response_seq || "");
    const current = card.querySelector(`[data-group-results="${liveItemId}"]`);
    const stripMissing =
      !studentViewOn() &&
      (mode === "group_submit"
        ? (Array.isArray(result.status_board) &&
            result.status_board.some((row) => Array.isArray(row.quiet_dots)))
        : (Array.isArray(result.teams) &&
            result.teams.some((team) => Array.isArray(team.quiet_dots)))) &&
      !card.querySelector(".quiet-member-strip");
    if (
      !force &&
      !stripMissing &&
      current &&
      seq &&
      current.getAttribute("data-group-seq") === seq
    ) {
      return;
    }
    const revealed = card.classList.contains("is-closed");
    const html =
      mode === "group_consensus"
        ? groupConsensusResultsHtml(result, revealed, liveItemId)
        : groupSubmitTeacherHtml(result, revealed, liveItemId);
    if (!html) return;
    const temp = document.createElement("div");
    temp.innerHTML = html;
    const next = temp.firstElementChild;
    if (!(next instanceof HTMLElement)) return;
    if (current) current.replaceWith(next);
    else {
      const main = card.querySelector(".live-question-card-main");
      if (main) main.appendChild(next);
    }
    if (mode === "group_submit" || mode === "team_draw") {
      const progress = card.querySelector(".live-question-progress");
      const board = Array.isArray(result.status_board) ? result.status_board : [];
      if (progress && board.length) {
        const done = board.filter((row) => row.submitted).length;
        progress.textContent = `${done} / ${board.length} groups`;
      }
    }
  });
  });
}


let openResponsePromptId = 0;
/** Award amount for the open responses dialog. A stored live default replaces +1. */
let openAwardAmount = 1;

let teacherStateInFlight = false;
let lastTeacherMediaSrc = "";
/** Mount key of the teacher Artifact iframe. Polls must not assign ``src`` again. */
let lastTeacherMountKey = "";
/** True while one Prev/Next POST is waiting. Extra clicks are ignored. */
let pageFlipInFlight = false;
/** True while a slide publish, unpublish, or page POST has not returned. */
let slidePostInFlight = false;
/** True while one media push is waiting. A newer body waits for that ACK. */
let mediaPushInFlight = false;
/** @type {Record<string, unknown> | null} */
let mediaPushQueued = null;
/** True while one Artifact mint is waiting. A second mint is ignored. */
let artifactMintInFlight = false;
let mutationPendingTimer = 0;
let mutationFailTimer = 0;
let mutationSettled = true;
/** Bumps on each arm so an older ACK cannot hide a newer pending line. */
let mutationGeneration = 0;
/** @type {""|"flip"|"push"|"artifact"} */
let mutationFeelKind = "";
/** @type {(() => void) | null} */
let mutationRetry = null;
/** Last active-media blob so Question-tab paints survive calls without media. */
let lastActiveMedia = null;

/**
 * MCK-112: one Individual/Group pick per item before Publish, keyed
 * ``q:<liveItemId>`` for questions and ``s:<surface>`` for Whiteboard and
 * Media. Inactive repaints read this so the choice survives the staff
 * poll. Replaces the old Submission and Publish-mode intent maps.
 * @type {Map<string, "individual"|"group">}
 */
const groupModeIntent = new Map();

/**
 * Pending in-place Publish confirms, keyed ``q:<liveItemId>`` or ``s:<surface>``. Each value
 * resolves the promise ``confirmGroupPublish`` returned.
 * @type {Map<string, (ok: boolean) => void>}
 */
const groupPublishConfirms = new Map();

/** @type {Map<string, string>} Last HTML painted per surface host. */
const groupSetupSurfacePainted = new Map();

/**
 * MCK-112 follow-up: "Wait until teammates match" held with a Group pick
 * on Media that is not published yet (``null`` when nothing is held). It
 * reaches students only after Publish goes out as Group.
 * @type {boolean|null}
 */
let heldArtifactGroupQ = null;

/** True while a Group Q tick waits on the "Show teams and publish" confirm. */
let artifactGroupQPending = false;


/**
 * Map a setup step onto the StageRail id.
 * @param {string} [step]
 * @returns {string}
 */
function stageForStep(step = currentStep) {
  return STAGE_BY_STEP[step === "live" ? "score" : step] || "join";
}

/**
 * Scroll the flagged right panel into view on stacked layouts.
 * @param {HTMLElement|null} [focusEl]
 * @param {ScrollLogicalPosition} [block]
 */
function scrollActiveTrackStepIntoView(focusEl = null, block = "start") {
  const flagged =
    document.querySelector(".live-flag-panel.is-flagged") ||
    document.querySelector(`.ap-panel[data-step="${currentStep}"]`);
  const target = focusEl instanceof HTMLElement ? focusEl : flagged;
  if (!(target instanceof HTMLElement) || target.hidden) return;
  const run = () => {
    try {
      target.scrollIntoView({ behavior: "smooth", block, inline: "nearest" });
    } catch (_) {
      target.scrollIntoView(true);
    }
  };
  requestAnimationFrame(() => requestAnimationFrame(run));
}

/**
 * Apply a server/client teacher-state object without remounting media.
 * @param {any} next
 */
function adoptTeacherState(next) {
  if (!next || typeof next !== "object") return;
  const prevSeq = Number(teacherState.state_seq);
  const localModule = teacherState.live_module;
  const localSlot = teacherState.live_slot;
  const keepLocalPack = !next.class_set && !teacherState.class_set;
  teacherState = {
    ...teacherState,
    ...next,
    frames: next.frames && typeof next.frames === "object" ? { ...next.frames } : teacherState.frames,
    canvas_ephemeral: true,
    class_set: Boolean(next.class_set ?? teacherState.class_set),
  };
  if (next.mc_ui && typeof next.mc_ui === "object") {
    teacherState.mc_ui = { ...next.mc_ui };
  } else {
    delete teacherState.mc_ui;
  }
  if (next.text_ride && typeof next.text_ride === "object") {
    teacherState.text_ride = { ...next.text_ride };
  }
  if (next.round_flags && typeof next.round_flags === "object") {
    teacherState.round_flags = { ...next.round_flags };
  }
  const slot = keepLocalPack
    ? String(localSlot || "C1").toUpperCase()
    : String(next.live_slot || localSlot || "C1").toUpperCase();
  teacherState.live_slot = slot;
  teacherState.live_module = keepLocalPack
    ? String(localModule || "M1").toUpperCase()
    : String(next.live_module || localModule || "M1").toUpperCase();
  paintLiveLessonBadge();
  paintEyesUpToggle();
  textRideSlot = slot === "C2" || slot === "C3" ? slot : "";
  textOnlyChallenge = isTextOnlyLiveSlot(slot) ? slot : "";
  trackMode = teacherState.run_as_group ? "team" : "individual";
  REACHED_STAGES.add(teacherState.stage);
  syncTeacherBoardCollab();
  if (teacherBoard?.setFormative) {
    teacherBoard.setFormative({
      alwaysShowNames: true,
      projectorShowNames: false,
    });
    teacherBoard.refreshFormative?.();
  }
  syncWhiteboardFormativeToggles();
  if (Number(teacherState.state_seq) !== prevSeq) {
    paintTeacherShell();
    paintResultsStrip();
    return;
  }
  paintMcResultsSlot();
}

/**
 * Mark StageRail from thin JSON stage (not the wizard step).
 */
/**
 * Named pages for the current live-lesson file, or the math default.
 * @returns {{id: string, name: string, stage: string, page_number?: number}[]}
 */
/**
 * Seed and overlay pages, numbered from the stored page or their order.
 * Stage is kept so an old deck can still be read. It is not the identity.
 * @returns {{id: string, name: string, stage: string, page_number: number}[]}
 */
function legacyLessonPages() {
  const rows = lastLiveMetadata?.pages;
  if (Array.isArray(rows) && rows.length) {
    return rows
      .filter((row) => row && (row.stage || row.page_number))
      .map((row, index) => {
        const stored = Number(row.page_number);
        return {
          id: String(row.id || row.stage || `page-${index + 1}`),
          name: String(row.name || row.stage || `Page ${index + 1}`),
          stage: String(row.stage || ""),
          page_number: stored > 0 ? stored : index + 1,
        };
      });
  }
  return DEFAULT_LIVE_PAGES.map((row, index) => ({
    ...row,
    page_number: index + 1,
  }));
}

/**
 * Pages for the rail. A frozen slide count, or an attached deck, is 1:1
 * with the slides. Legacy names are read when that page number still has one.
 * @returns {{id: string, name: string, stage: string, page_number: number}[]}
 */
function liveLessonPages() {
  const legacy = legacyLessonPages();
  const fixed = Number(teacherState.fixed_page_count || 0);
  const deck = googleSlidesDeck();
  const count = fixed || (deck ? deck.pages.length : 0);
  if (!count) return legacy;
  const pages = [];
  for (let number = 1; number <= count; number += 1) {
    const prior = legacy.find((row) => Number(row.page_number) === number);
    pages.push({
      id: prior?.id || `page-${number}`,
      name: prior?.name || `Page ${number}`,
      stage: prior?.stage || "",
      page_number: number,
    });
  }
  return pages;
}

/**
 * Index of the teacher's current named page in ``liveLessonPages()``.
 * @returns {number}
 */
/**
 * Named page row for the teacher's current rail position.
 * @returns {{id: string, name: string, stage: string, page_number?: number}|null}
 */
function currentLivePageRow() {
  const pages = liveLessonPages();
  const index = currentLivePageIndex();
  return index >= 0 ? pages[index] : null;
}

/**
 * True when the teacher is on a class-added overlay page with no authored questions.
 * @returns {boolean}
 */
function isBlankOverlayLivePage() {
  const page = currentLivePageRow();
  const token = String(page?.id || teacherState.page_id || "").trim();
  return token.startsWith("custom-");
}

function currentLivePageIndex() {
  const pages = liveLessonPages();
  const number = Number(teacherState.page_number || 0);
  if (number > 0) {
    const byNumber = pages.findIndex((row) => Number(row.page_number) === number);
    if (byNumber >= 0) return byNumber;
  }
  if (!number) {
    const pageId = String(teacherState.page_id || "").trim();
    if (pageId) {
      const byId = pages.findIndex((row) => row.id === pageId);
      if (byId >= 0) return byId;
    }
    const stage = String(teacherState.stage || "");
    const byStage = pages.findIndex((row) => row.stage && row.stage === stage);
    if (byStage >= 0) return byStage;
  }
  return pages.length ? 0 : -1;
}

/**
 * Show the rail title and keep the full string on the tooltip.
 * @param {HTMLElement | null} name
 * @param {string} label
 */
function paintLivePageLabel(name, label) {
  if (!(name instanceof HTMLElement)) return;
  const text = String(label || "");
  name.textContent = text;
  if (text) name.title = text;
  else name.removeAttribute("title");
}

/**
 * Mark the page counter from thin JSON stage + page identity.
 */
function paintStageRail() {
  const stage = setupPhase ? SETUP_STAGE : teacherState.stage || stageForStep();
  if (!setupPhase) REACHED_STAGES.add(stage);
  const pages = liveLessonPages();
  const index = currentLivePageIndex();
  const counter = $("live-page-counter");
  const name = $("live-page-name");
  if (setupPhase) {
    if (counter) counter.textContent = "";
    paintLivePageLabel(name, "Set Class");
  } else {
    const deck = googleSlidesDeck();
    if (deck) {
      const slideIndex = Math.max(
        0,
        Math.min(deck.pages.length - 1, Number(deck.current_index) || 0)
      );
      if (counter) counter.textContent = `${slideIndex + 1} / ${deck.pages.length}`;
      paintLivePageLabel(name, String(deck.title || "Slides"));
    } else {
      if (counter) {
        counter.textContent = index >= 0 ? `${index + 1} / ${pages.length}` : "";
      }
      paintLivePageLabel(name, index >= 0 ? pages[index].name : "");
    }
  }
  const prev = $("live-stage-prev");
  const next = $("live-stage-next");
  if (prev instanceof HTMLButtonElement) {
    prev.disabled = setupPhase || pageFlipInFlight || index <= 0;
  }
  if (next instanceof HTMLButtonElement) {
    next.disabled =
      pageFlipInFlight || (setupPhase ? false : index < 0 || index >= pages.length - 1);
  }
  const addBtn = $("live-add-page");
  const deleteBtn = $("live-delete-page");
  if (addBtn instanceof HTMLButtonElement) addBtn.disabled = setupPhase;
  if (deleteBtn instanceof HTMLButtonElement) {
    deleteBtn.disabled = setupPhase || pages.length <= 1;
  }
  if (setupPhase) holdSetClassForwardActions();
}

/**
 * Keep the old header Start and Advance off while Set Class is open.
 * Choosing live, test, or office must not reveal them. A running class
 * releases the attribute; the legacy clip still hides them as before.
 */
function holdSetClassForwardActions() {
  for (const id of ["live-start", "live-advance"]) {
    const btn = $(id);
    if (!(btn instanceof HTMLElement)) continue;
    btn.classList.add("live-legacy-control");
    btn.hidden = true;
    btn.setAttribute("aria-hidden", "true");
  }
}

/**
 * Restore header Start and Advance to the running-class toolbar.
 * They stay in the legacy clip, which is how the live toolbar ships them.
 */
function releaseSetClassForwardActions() {
  for (const id of ["live-start", "live-advance"]) {
    const btn = $(id);
    if (!(btn instanceof HTMLElement)) continue;
    btn.classList.add("live-legacy-control");
    btn.hidden = false;
    btn.removeAttribute("hidden");
    btn.removeAttribute("aria-hidden");
  }
}

/**
 * Keep ClassListPane mounted and visible on every stage, including Prev.
 * Stage changes only swap OptionsStrip bodies and Active Content bindings.
 */
function lockClassListPane() {
  const stage = setupPhase ? SETUP_STAGE : teacherState.stage || stageForStep();
  if (root) {
    root.dataset.stage = stage;
    root.dataset.setup = setupPhase ? "1" : "0";
    root.classList.toggle("is-set-class", setupPhase);
  }
  if (setupPhase) holdSetClassForwardActions();
  else releaseSetClassForwardActions();
  const hideChrome = setupPhase;
  for (const id of [
    "live-shell-left",
    "session-timer",
    "class-list-pane",
    "live-shell-body",
    "live-shell-right",
    "live-option-card",
  ]) {
    const el = $(id);
    if (!(el instanceof HTMLElement)) continue;
    el.hidden = hideChrome;
    if (hideChrome) el.setAttribute("hidden", "");
    else {
      el.removeAttribute("hidden");
      el.classList.remove("hidden");
    }
  }
  const date = $("ap-panel-validate");
  if (date instanceof HTMLElement) {
    date.hidden = !setupPhase;
    date.classList.toggle("hidden", !setupPhase);
    if (setupPhase) date.classList.add("is-current");
  }
}

/**
 * True when an Options strip body still has a staff-facing control.
 * Hidden leftover wrappers (empty round/play cards) do not count.
 * @param {HTMLElement | null} card
 * @returns {boolean}
 */
function optionCardHasVisibleControls(card) {
  if (!(card instanceof HTMLElement)) return false;
  const controls = card.querySelectorAll("button, select, input, textarea, [role='group']");
  return [...controls].some((node) => {
    if (!(node instanceof HTMLElement)) return false;
    if (node.closest(".live-legacy-control")) return false;
    if (node.hidden || node.closest("[hidden]")) return false;
    return true;
  });
}

/**
 * Swap condensed OptionsStrip bodies. Never rebuild Left|Right chrome.
 * Same hidden-only swap for JOIN, TEAMS, MEET, ROUND, PLAY, and Prev.
 */
function paintOptionCard() {
  const stage = teacherState.stage;
  const card = $("live-option-card");
  const teams = $("teams-option-card");
  const meet = $("meet-option-card");
  const round = $("round-option-card");
  const play = $("play-option-card");
  const teamPane = $("team-assign-pane");
  const rounds = $("round-slide-settings");
  lockClassListPane();
  if (card) {
    card.hidden = false;
    card.removeAttribute("hidden");
  }
  if (teams) {
    const configured = Boolean(teacherState.groups_configured);
    teams.hidden = configured;
    if (configured) teams.setAttribute("hidden", "");
    else teams.removeAttribute("hidden");
  }
  if (meet) meet.hidden = true;
  applySessionTimerStageDefaults();
  applySessionTimerUi();
  const timer = $("session-timer");
  const timerToggle = $("live-timer-toggle");
  const timerRunning =
    Boolean(overlayState?.game?.round_ends_at_ms) ||
    Boolean(overlayState?.game?.timer_paused);
  if (timer) timer.hidden = !timerRunning && !Boolean(timerToggle?.checked);
  if (round) {
    round.hidden = stage !== "round" || !optionCardHasVisibleControls(round);
  }
  if (play) {
    play.hidden = !["play", "round_3", "summary"].includes(stage) || !optionCardHasVisibleControls(play);
  }
  paintGlobalGroupControls();
  paintTeamsStripEnabled();
  if (rounds) {
    rounds.hidden = true;
    rounds.setAttribute("hidden", "");
  }
  paintRoundStrip();
  paintStudentViewControls();
  paintSurfacePublishing();
}

/**
 * Paint one-time setup controls or the persisted group toggles.
 */
function paintGlobalGroupControls() {
  const configured = Boolean(teacherState.groups_configured);
  const setup = $("live-groups-setup");
  const active = $("live-groups-configured");
  if (setup) setup.hidden = configured;
  if (active) active.hidden = !configured;
  const redo = $("live-redo-groups");
  if (redo instanceof HTMLButtonElement) {
    redo.hidden = !Boolean(teacherState.groups_redo_allowed);
  }
  const hideAbsent = $("live-hide-absent");
  if (hideAbsent instanceof HTMLInputElement) {
    hideAbsent.checked = Boolean(teacherState.hide_absent);
  }
  const timerCloses = $("live-timer-closes");
  if (timerCloses instanceof HTMLInputElement) {
    timerCloses.checked = Boolean(teacherState.timer_closes_answers);
  }
  const rename = $("ap-teams-rename");
  if (rename instanceof HTMLButtonElement) {
    rename.hidden = !configured;
    rename.disabled = !configured;
    rename.setAttribute("aria-disabled", configured ? "false" : "true");
  }
}

/**
 * Prefill the groups setup controls from ``teacherState.group_setup``.
 */
function applyStoredGroupSetup() {
  const setup = teacherState.group_setup;
  if (!setup || typeof setup !== "object") return;
  const nTeams = Number(setup.n_teams);
  if (Number.isFinite(nTeams) && nTeams >= 2) {
    setNTeams(nTeams);
  }
  const mode = String(setup.mode || "").trim().toLowerCase();
  if (mode === "balanced" || mode === "random" || mode === "manual") {
    selectAssignMode(mode);
  }
}

/**
 * Clear fixed memberships and reopen the groups setup strip.
 * @returns {Promise<void>}
 */
async function redoLiveGroups() {
  const sessionId = liveSessionId || readLiveSessionId();
  if (!sessionId) return;
  hideTeamsAssignError();
  const res = await api(`/api/live-sessions/${sessionId}/groups/redo`, {
    method: "POST",
    body: JSON.stringify({}),
  });
  if (res?.teacher_state) {
    adoptTeacherState(res.teacher_state);
  }
  if (res?.game) {
    overlayState = res.game;
    lastGroups = (res.game.teams || []).filter((team) => team && team.name !== "Class");
  }
  applyStoredGroupSetup();
  paintOptionCard();
  renderAttendanceList();
}

/**
 * Current student-view modes, falling back to stage defaults.
 * @returns {{media: string, canvas: string, slides: string, questions: string}}
 */
function currentStudentView() {
  const view = teacherState.student_view || {};
  const asMode = (raw, fallback) =>
    raw === "student" || raw === "team" || raw === "none" ? raw : fallback;
  const stage = String(teacherState.stage || "join");
  const questionsDefault = stage === "join" || stage === "meet" ? "student" : "none";
  return {
    media: asMode(view.media, "none"),
    canvas: asMode(view.canvas, "none"),
    slides: asMode(view.slides, "none"),
    questions: asMode(view.questions, questionsDefault),
  };
}

/**
 * MCK-112 S1 LOW: held surface picks (``s:<surface>`` in
 * ``groupModeIntent``) survive a reload. sessionStorage, per live session;
 * nothing reaches students and the pick still only applies at Publish.
 */
const SURFACE_INTENT_STORE = "alc.mck112.surfaceIntent";

/** Session the held surface picks were last loaded for. */
let surfaceIntentLoadedFor = "";

/**
 * Storage key for this tab's live session, or "" before a session exists.
 * @returns {string}
 */
function surfaceIntentStoreKey() {
  const id = liveSessionId || readLiveSessionId();
  return id ? `${SURFACE_INTENT_STORE}:${id}` : "";
}

/**
 * Restore held surface picks after a reload.
 */
function loadSurfaceModeIntent() {
  const key = surfaceIntentStoreKey();
  if (!key || surfaceIntentLoadedFor === key) return;
  surfaceIntentLoadedFor = key;
  try {
    const raw = JSON.parse(window.sessionStorage.getItem(key) || "{}");
    for (const [surface, mode] of Object.entries(raw || {})) {
      if (!["media", "canvas", "slides"].includes(surface)) continue;
      if (mode !== "team" && mode !== "student") continue;
      const intentKey = `s:${surface}`;
      if (!groupModeIntent.has(intentKey)) {
        groupModeIntent.set(intentKey, mode === "team" ? "group" : "individual");
      }
    }
  } catch (_err) {
    // Private mode or bad JSON: the pick just lives in memory.
  }
}

/** Write held surface picks so a reload keeps them. */
function saveSurfaceModeIntent() {
  const key = surfaceIntentStoreKey();
  if (!key) return;
  const held = {};
  for (const [intentKey, pick] of groupModeIntent) {
    if (!intentKey.startsWith("s:")) continue;
    held[intentKey.slice(2)] = pick === "group" ? "team" : "student";
  }
  try {
    if (Object.keys(held).length) {
      window.sessionStorage.setItem(key, JSON.stringify(held));
    } else {
      window.sessionStorage.removeItem(key);
    }
  } catch (_err) {
    // Storage full or blocked: keep the in-memory pick.
  }
}

/**
 * Students work pick for one surface: "team" means Group. An inactive
 * surface reads the teacher's held pick first (MCK-112), so nothing is
 * written to students before Publish; otherwise the lifecycle publish
 * mode, then the projection map.
 * @param {"media"|"canvas"|"slides"} surface
 * @returns {"student"|"team"}
 */
function surfacePublishSelection(surface) {
  const item = lifecycleItemForSurface(surface);
  const id = Number(item?.id) || 0;
  loadSurfaceModeIntent();
  const key = `s:${surface}`;
  if (surfaceStatus(surface) === "inactive" && groupModeIntent.has(key)) {
    return groupModeIntent.get(key) === "group" ? "team" : "student";
  }
  // MCK-112: Media rows always publish ``individual``; artifact Media Group
  // is the projection (``student_view.media = team``), so read that.
  if (surface === "media") return currentStudentView().media === "team" ? "team" : "student";
  const held = id ? teacherSettingHold.get(`${id}:publish_mode`) : undefined;
  const stored = String(held || item?.publish_mode || "");
  if (stored === "group_shared") return "team";
  if (stored === "individual") return "student";
  return currentStudentView()[surface] === "team" ? "team" : "student";
}

/**
 * Sync the surface Students work controls (kept name: callers repaint
 * through this after polls).
 */
function paintStudentViewControls() {
  paintGroupSetupSurfaces();
}

/**
 * Return the lifecycle row for one content surface on the current stage.
 * Canvas remains the compatibility API id for visible Whiteboard controls.
 * @param {"media"|"canvas"|"slides"} surface
 * @returns {any|null}
 */
function lifecycleItemForSurface(surface) {
  const itemType = surface === "canvas" ? "whiteboard" : surface;
  const stage = String(teacherState.stage || "");
  const matches = lastLiveItems.filter((row) => {
    const item = row?.item || {};
    return String(item.item_type || row.kind || "").toLowerCase() === itemType;
  });
  return (
    matches.find((row) => String(row.stage || "") === stage) || matches[0] || null
  );
}

/**
 * Paint Active/Inactive/Closed language for Media, Whiteboard, and Slides.
 */
function paintSurfacePublishing() {
  syncQuietStripSuppressed();
  const view = currentStudentView();
  for (const surface of ["media", "canvas", "slides"]) {
    const item = lifecycleItemForSurface(surface);
    const fallbackActive = view[surface] !== "none";
    const status = String(item?.status || (fallbackActive ? "active" : "inactive"));
    const label = document.querySelector(`[data-surface-status="${surface}"]`);
    if (label) {
      label.textContent = status.charAt(0).toUpperCase() + status.slice(1);
      label.className = `live-status-badge is-${status}`;
    }
    const publish = document.querySelector(`[data-surface-publish="${surface}"]`);
    const close = document.querySelector(`[data-surface-close="${surface}"]`);
    if (publish instanceof HTMLButtonElement) publish.disabled = status !== "inactive";
    if (close instanceof HTMLButtonElement) close.disabled = status !== "active";
    if (surface === "canvas") paintWhiteboardReopenControl(item, status);
  }
  paintGoogleSlidesChrome();
}

/**
 * Publish one content surface and project it to students.
 * @param {"media"|"canvas"|"slides"} surface
 */
async function publishSurface(surface) {
  const sessionId = liveSessionId || readLiveSessionId();
  if (!sessionId) return;
  if (surface === "slides" && googleSlidesDeck()) {
    await postGoogleSlideAction("publish");
  }
  // MCK-112: the surface's Students work pick. Group needs a group style
  // (whiteboard, or media with an artifact) and teams.
  const picked = surfacePublishSelection(surface) === "team";
  const style = groupStyleFor({
    surface,
    artifact: surface === "media" && Boolean(lastActiveMedia && lastActiveMedia.artifact),
  });
  const groupOk = Boolean(style) && Boolean(teacherState.groups_configured);
  let selected = picked && groupOk ? "team" : "student";
  if (
    selected === "team" &&
    groupTokenNeedsTeamsShown(groupModeToken(style), { surface }) &&
    !teacherState.run_as_group
  ) {
    const confirmed = await confirmGroupPublish(`s:${surface}`);
    if (!confirmed) return;
    // Re-read the pick now: it may have changed while the confirm was open.
    if (surfacePublishSelection(surface) !== "team") selected = "student";
    if (selected === "team" && !teacherState.run_as_group) {
      teacherState.run_as_group = true;
      teacherState.teams_mode = "teams";
      await patchTeacherState({ run_as_group: true }, { silent: true });
    }
  }
  groupModeIntent.delete(`s:${surface}`);
  saveSurfaceModeIntent();
  if (surface === "media" && selected !== "team") {
    // Individual Media never keeps "Wait until teammates match" on.
    await clearArtifactGroupQ();
  }
  const item = lifecycleItemForSurface(surface);
  if (item && item.status === "inactive") {
    // MCK-112 follow-up: Media records Group too, so its row shows the mode.
    const publishMode =
      (surface === "canvas" || surface === "media") && selected === "team"
        ? "group_shared"
        : "individual";
    const result = await api(
      `/api/live-sessions/${sessionId}/items/${Number(item.id)}/publish`,
      {
        method: "POST",
        body: JSON.stringify({ publish_mode: publishMode }),
      }
    );
    if (result?.item) {
      lastLiveItems = lastLiveItems.map((row) =>
        Number(row.id) === Number(result.item.id) ? result.item : row
      );
    }
  }
  if (surface === "media") {
    const file = String(item?.item?.file || "").trim();
    if (file) await postActiveMedia({ url: file });
  }
  const next = { ...(teacherState.student_view || {}), [surface]: selected };
  const hasActiveQuestions = lastLiveItems.some(
    (row) =>
      String(row?.item?.item_type || row?.kind || "") === "question" &&
      String(row.status || "") === "active"
  );
  if (hasActiveQuestions && next.questions === "none") {
    next.questions = "student";
  }
  teacherState.student_view = next;
  await patchTeacherState({ student_view: next });
  if (surface === "media") await applyHeldArtifactGroupQ(selected === "team");
  paintSurfacePublishing();
}

/**
 * Close one content surface and remove its student projection.
 * @param {"media"|"canvas"|"slides"} surface
 */
async function closeSurface(surface) {
  const sessionId = liveSessionId || readLiveSessionId();
  if (!sessionId) return;
  if (surface === "slides" && googleSlidesDeck()) {
    await postGoogleSlideAction("unpublish");
    paintSurfacePublishing();
    return;
  }
  const item = lifecycleItemForSurface(surface);
  if (item && item.status === "active") {
    const result = await api(
      `/api/live-sessions/${sessionId}/items/${Number(item.id)}/close`,
      { method: "POST", body: "{}" }
    );
    if (result?.item) {
      lastLiveItems = lastLiveItems.map((row) =>
        Number(row.id) === Number(result.item.id) ? result.item : row
      );
    }
  }
  if (surface === "media") await postActiveMedia({ clear: true });
  const next = { ...(teacherState.student_view || {}), [surface]: "none" };
  teacherState.student_view = next;
  await patchTeacherState({ student_view: next });
  paintSurfacePublishing();
}

/**
 * Map a teacher content tab to the single pane it owns.
 * @param {string} [tab]
 * @returns {"media"|"questions"|"canvas"|"slides"}
 */
function teacherPaneContent(tab) {
  const name = String(tab || teacherState.active_tab || "questions");
  if (name === "questions") return "questions";
  if (name === "canvas") return "canvas";
  if (name === "slides") return "slides";
  return "media";
}

/**
 * Named single-pane preset the teacher-state API already accepts.
 * @param {"media"|"questions"|"canvas"|"slides"} content
 * @returns {string}
 */
function teacherPanePreset(content) {
  if (content === "questions") return "questions_full";
  if (content === "canvas") return "canvas_full";
  if (content === "slides") return "slides_full";
  return "media_full";
}

/**
 * Show one teacher pane (media, questions, or canvas). Never split the body.
 * The media iframe stays mounted so the 3D slice is not recreated.
 */
function paintFrames() {
  let content = teacherPaneContent();
  let shownTab = String(teacherState.active_tab || "questions");
  const frames = $("live-frames");
  if (frames && !frames.querySelector(`[data-content-id="${content}"]`)) {
    content = "questions";
    shownTab = "questions";
  }
  const preset = teacherPanePreset(content) || "canvas_full";
  const host = $("live-frames");
  if (host) {
    host.dataset.preset = preset;
    host.dataset.slots = "A";
    host.dataset.pane = content;
  }
  document.querySelectorAll(".live-content-slot").forEach((el) => {
    const id = el.getAttribute("data-content-id") || "";
    const on = id === content;
    el.setAttribute("data-slot", on ? "A" : "");
    el.classList.toggle("is-parked", !on);
  });
  document.querySelectorAll("#live-preset-row [data-preset]").forEach((btn) => {
    btn.classList.toggle("is-active", btn.getAttribute("data-preset") === preset);
  });
  document.querySelectorAll("#live-content-tabs [data-tab]").forEach((btn) => {
    const on = btn.getAttribute("data-tab") === shownTab;
    btn.classList.toggle("is-active", on);
    if (on) btn.setAttribute("aria-current", "page");
    else btn.removeAttribute("aria-current");
  });
}

/**
 * MCK-174 Reopen board copy (copy: Wonder, word for word).
 */
const WB_REOPEN_COPY = Object.freeze({
  button: "Reopen board", // wb.reopen
  last: "Last board", // wb.reopen.last
  lastHelp: "Brings back all the ink from when you closed it.", // wb.reopen.last.help
  fresh: "Fresh board", // wb.reopen.fresh
  freshHelp: "A blank board. The last one is kept until class ends.", // wb.reopen.fresh.help
  toastLast: "Board reopened with the last ink.", // wb.reopen.toast.last
  toastFresh: "Fresh board is open.", // wb.reopen.toast.fresh
  error: "Couldn't reopen the board. Try again.", // wb.reopen.error
  errorEnded: "This class has ended, so the board can't reopen.", // wb.reopen.error.ended
});

/**
 * Wonder line for a failed reopen, or "" when the tab should stay quiet.
 *
 * The reopen 409 carries a machine-readable ``reason`` (MCK-174):
 * ``already_open`` (not closed, or another tab reopened it first) is
 * quiet, ``class_ended`` gets ``wb.reopen.error.ended``. Network and
 * server failures get ``wb.reopen.error``.
 * @param {{status?: number, reason?: string} | null | undefined} err
 * @returns {string}
 */
function whiteboardReopenErrorLine(err) {
  const reason = String(err?.reason || "");
  if (reason === "already_open") return "";
  if (reason === "class_ended") return WB_REOPEN_COPY.errorEnded;
  return WB_REOPEN_COPY.error;
}

/** True while a reopen POST is in flight (one at a time). */
let whiteboardReopenInFlight = false;

/** MCK-174: a Fresh board reopen refreshes without the new-class cue. */
let teacherBoardQuietRefresh = false;

/**
 * Fresh board needs ink stored on the server. Individual pen ink is
 * still client-only (MCK-174 S3), so Fresh is offered on Group only.
 * @param {any} item Whiteboard lifecycle row.
 * @returns {boolean}
 */
function reopenFreshAllowed(item) {
  return String(item?.publish_mode || "") === "group_shared";
}

/**
 * While the whiteboard is Closed, Publish is swapped for Reopen board.
 * @param {any} item Whiteboard lifecycle row, if any.
 * @param {string} status Painted status.
 */
function paintWhiteboardReopenControl(item, status) {
  const closed = Boolean(item) && status === "closed";
  const publish = document.querySelector('[data-surface-publish="canvas"]');
  const wrap = document.querySelector('[data-surface-reopen-wrap="canvas"]');
  if (publish instanceof HTMLElement) {
    publish.classList.toggle("is-swapped-for-reopen", closed);
  }
  if (wrap instanceof HTMLElement) wrap.hidden = !closed;
  const button = document.querySelector('[data-surface-reopen="canvas"]');
  if (button instanceof HTMLButtonElement) {
    button.textContent = WB_REOPEN_COPY.button;
    button.disabled = whiteboardReopenInFlight;
  }
  if (!closed) closeWhiteboardReopenPopover({ focus: false });
  if (closed) hideWhiteboardReopenToast();
}

/**
 * Two option rows: Last board (default) and, on Group, Fresh board.
 * @param {any} item
 * @returns {string}
 */
function whiteboardReopenOptionsHtml(item) {
  const row = (start, label, help, checked) =>
    `<button type="button" class="live-reopen-opt" role="menuitemradio" aria-checked="${checked ? "true" : "false"}" data-reopen-start="${start}">` +
    `<span class="live-reopen-radio" aria-hidden="true"></span>` +
    `<span class="live-reopen-text"><b>${escapeHtml(label)}</b>` +
    `<span class="live-reopen-help">${escapeHtml(help)}</span></span></button>`;
  let html = row("last", WB_REOPEN_COPY.last, WB_REOPEN_COPY.lastHelp, true);
  if (reopenFreshAllowed(item)) {
    html += row("fresh", WB_REOPEN_COPY.fresh, WB_REOPEN_COPY.freshHelp, false);
  }
  return html;
}

/**
 * Open the Reopen board popover with Last board focused (Enter picks it).
 */
function openWhiteboardReopenPopover() {
  const item = lifecycleItemForSurface("canvas");
  if (!item) return;
  if (String(item.status || "") !== "closed") {
    // MCK-181: this tab already heard the board is open (another tab
    // reopened it) but still showed Closed. Repaint instead of ignoring
    // the click.
    paintSurfacePublishing();
    return;
  }
  const pop = $("live-reopen-pop");
  const button = document.querySelector('[data-surface-reopen="canvas"]');
  if (!(pop instanceof HTMLElement)) return;
  pop.innerHTML = whiteboardReopenOptionsHtml(item);
  pop.hidden = false;
  if (button instanceof HTMLElement) button.setAttribute("aria-expanded", "true");
  const first = pop.querySelector('[data-reopen-start="last"]');
  if (first instanceof HTMLElement) first.focus();
}

/**
 * Close the popover. Esc returns focus to Reopen board.
 * @param {{focus?: boolean}} [opts]
 */
function closeWhiteboardReopenPopover(opts = {}) {
  const pop = $("live-reopen-pop");
  const button = document.querySelector('[data-surface-reopen="canvas"]');
  if (!(pop instanceof HTMLElement) || pop.hidden) return;
  pop.hidden = true;
  pop.innerHTML = "";
  if (button instanceof HTMLElement) {
    button.setAttribute("aria-expanded", "false");
    if (opts.focus) button.focus();
  }
}

/** Pending "next action" listener that clears the reopen hint line. */
let reopenToastClear = null;

/**
 * Hide the reopen hint line and drop its next-action listener.
 */
function hideWhiteboardReopenToast() {
  const el = $("live-canvas-reopen-toast");
  if (el instanceof HTMLElement) {
    el.hidden = true;
    el.textContent = "";
  }
  if (reopenToastClear) {
    document.removeEventListener("pointerdown", reopenToastClear, true);
    document.removeEventListener("keydown", reopenToastClear, true);
    reopenToastClear = null;
  }
}

/**
 * Staff hint line under the Whiteboard controls (same pattern as the
 * mint toast). It stays until the teacher's next action, a click or key
 * anywhere on the page, or the next Close (MCK-174 follow-up), so it
 * never stays up all class.
 * @param {string} line
 */
function showWhiteboardReopenToast(line) {
  const el = $("live-canvas-reopen-toast");
  if (!(el instanceof HTMLElement)) return;
  const text = String(line || "").trim();
  if (!text) return;
  hideWhiteboardReopenToast();
  el.textContent = text;
  el.hidden = false;
  // Arm on the next task so the click or Enter that reopened the board
  // does not clear its own line.
  window.setTimeout(() => {
    if (el.hidden || reopenToastClear) return;
    reopenToastClear = () => hideWhiteboardReopenToast();
    document.addEventListener("pointerdown", reopenToastClear, true);
    document.addEventListener("keydown", reopenToastClear, true);
  }, 0);
}

/**
 * POST the reopen and keep the HTTP status and 409 ``reason``, so an
 * already-open board repaints quietly and an ended class gets its own line.
 * @param {number} sessionId
 * @param {number} itemId
 * @param {"last"|"fresh"} start
 * @returns {Promise<any>}
 */
async function postWhiteboardReopen(sessionId, itemId, start) {
  const res = await fetch(`/api/live-sessions/${sessionId}/items/${itemId}/reopen`, {
    method: "POST",
    credentials: "same-origin",
    headers: { Accept: "application/json", "Content-Type": "application/json" },
    body: JSON.stringify({ start }),
  });
  let data = {};
  try {
    data = await res.json();
  } catch (_err) {
    data = {};
  }
  if (!res.ok || data?.ok === false) {
    const err = new Error(String(data?.error || `HTTP ${res.status}`));
    err.status = res.status;
    err.conflict = res.status === 409 && Boolean(data?.conflict);
    err.reason = res.status === 409 ? String(data?.reason || "") : "";
    throw err;
  }
  return data;
}

/**
 * Reopen the closed whiteboard. One pick covers the teacher board and
 * every group or individual board; the Students work mode is kept.
 * @param {"last"|"fresh"} start
 */
async function reopenWhiteboard(start) {
  const sessionId = liveSessionId || readLiveSessionId();
  if (!sessionId || whiteboardReopenInFlight) return;
  const item = lifecycleItemForSurface("canvas");
  if (!item) return;
  // A retry clears the last failed-reopen line before it tries again.
  hideError("#ap-overlay-error");
  if (String(item.status || "") !== "closed") {
    // Already open: a /state poll has heard another tab's reopen before
    // this pane repainted. Show Active quietly, the same as a 409
    // already_open.
    closeWhiteboardReopenPopover({ focus: false });
    paintSurfacePublishing();
    return;
  }
  const pick = start === "fresh" && reopenFreshAllowed(item) ? "fresh" : "last";
  closeWhiteboardReopenPopover({ focus: false });
  whiteboardReopenInFlight = true;
  paintSurfacePublishing();
  try {
    let result = null;
    try {
      result = await postWhiteboardReopen(sessionId, Number(item.id), pick);
    } catch (err) {
      // Repaint from /state either way, so this tab shows what the server has.
      try {
        await refreshLiveQuestionCards();
      } catch (_repaintErr) {
        // Offline too: the Wonder line below still says what happened.
      }
      const line = whiteboardReopenErrorLine(err);
      if (!line) {
        // Already open (e.g. another teacher tab reopened it): the board
        // is open, which is what this teacher asked for. No error line.
        return;
      }
      throw new Error(line);
    }
    if (result?.item) {
      lastLiveItems = lastLiveItems.map((row) =>
        Number(row.id) === Number(result.item.id) ? result.item : row
      );
    }
    const mode =
      String(result?.item?.publish_mode || item.publish_mode || "") === "group_shared"
        ? "team"
        : "student";
    const next = { ...(teacherState.student_view || {}), canvas: mode };
    teacherState.student_view = next;
    await patchTeacherState({ student_view: next });
    if (pick === "fresh") {
      // New board generation: re-hydrate blank through the run-change path,
      // without the new-class cue line (the toast says what happened).
      teacherBoardQuietRefresh = true;
      try {
        await refreshTeacherBoard();
      } finally {
        teacherBoardQuietRefresh = false;
      }
      const canvas = $("live-canvas-stub");
      if (canvas instanceof HTMLCanvasElement) clearBoardRefreshCue(canvas);
    }
    showWhiteboardReopenToast(
      pick === "fresh" ? WB_REOPEN_COPY.toastFresh : WB_REOPEN_COPY.toastLast
    );
  } finally {
    whiteboardReopenInFlight = false;
    paintSurfacePublishing();
  }
}

/**
 * Paint the Slides pane from the selected live-class metadata.
 */
function paintSlidesMetadata() {
  paintGoogleSlidesChrome();
  const deck = googleSlidesDeck();
  const frame = $("live-slides-preview");
  if (deck) {
    if (frame instanceof HTMLIFrameElement) {
      frame.hidden = true;
      frame.removeAttribute("src");
    }
    paintSlidesEmpty();
    return;
  }
  const deckRef = String(lastLiveMetadata?.slides?.deck_ref || "").trim();
  if (!(frame instanceof HTMLIFrameElement)) {
    paintSlidesEmpty();
    return;
  }
  if (!deckRef || !/^https?:\/\//i.test(deckRef)) {
    frame.hidden = true;
    frame.removeAttribute("src");
    paintSlidesEmpty();
    return;
  }
  frame.src = deckRef;
  frame.hidden = false;
  paintSlidesEmpty();
}

/**
 * Show the Wonder empty line only when no deck is on this pane.
 * The sentence stays in the template so it can be edited in one place.
 */
function paintSlidesEmpty() {
  const empty = $("live-slides-empty");
  if (!(empty instanceof HTMLElement)) return;
  const frame = $("live-slides-preview");
  const iframeOn = frame instanceof HTMLIFrameElement && !frame.hidden;
  empty.hidden = Boolean(googleSlidesDeck()) || iframeOn;
}

/**
 * Attached Google Slides deck, or null when this session has none.
 * @returns {any}
 */
function googleSlidesDeck() {
  if (!featureOn("slides_import")) return null;
  const deck = lastGoogleSlides;
  if (!deck || deck.kind !== "google_slides" || !Array.isArray(deck.pages) || !deck.pages.length) {
    return null;
  }
  return deck;
}

/**
 * Paint the current Google Slide, prev/next, and the share badge.
 * A metadata iframe deck is left to paintSlidesMetadata.
 */
/**
 * True when Back and Forward should move slide pages.
 * @returns {boolean}
 */
/**
 * Kept so older callers can ask. Back and Forward always move the page
 * number, and the slide index follows that number.
 * @returns {boolean}
 */
function slidesRailActive() {
  return false;
}

/**
 * Keep the on-screen slide index aligned with a page number.
 * The server write is the source of truth. This only avoids a stale frame
 * until the next poll. It does not publish the slide.
 * @param {number} pageNumber
 */
function adoptSlideIndexForPage(pageNumber) {
  const deck = googleSlidesDeck();
  if (!deck) return;
  const index = Number(pageNumber) - 1;
  if (index < 0 || index >= deck.pages.length) return;
  lastGoogleSlides = { ...deck, current_index: index };
  paintGoogleSlidesChrome();
}

function paintGoogleSlidesChrome() {
  const deck = googleSlidesDeck();
  const card = $("live-google-slides-card");
  const stage = $("live-google-slides-stage");
  const count = $("live-google-slides-count");
  const close = document.querySelector('[data-surface-close="slides"]');
  if (!deck) {
    if (count) count.hidden = true;
    if (stage instanceof HTMLElement) stage.hidden = true;
    if (card instanceof HTMLImageElement) {
      card.removeAttribute("src");
    }
    if (close instanceof HTMLButtonElement) {
      close.hidden = false;
      close.textContent = "Close";
    }
    const unpublish = $("live-slides-unpublish");
    if (unpublish instanceof HTMLButtonElement) unpublish.hidden = true;
    paintSlidesEmpty();
    return;
  }
  const index = Math.max(0, Math.min(deck.pages.length - 1, Number(deck.current_index) || 0));
  const page = deck.pages[index] || {};
  const shared = Boolean(page.published);
  if (count) {
    const cap = deck.truncated ? " · first 40" : "";
    count.hidden = false;
    count.textContent = `Slide ${index + 1} of ${deck.pages.length}${cap}`;
  }
  if (card instanceof HTMLImageElement) {
    const url = String(page.image_url || "");
    if (url) {
      if (card.getAttribute("src") !== url) card.src = url;
      card.alt = `Slide ${index + 1}`;
      if (stage instanceof HTMLElement) stage.hidden = false;
    } else if (stage instanceof HTMLElement) {
      stage.hidden = true;
      card.removeAttribute("src");
    }
  }
  const label = document.querySelector('[data-surface-status="slides"]');
  if (label) {
    label.textContent = shared ? "Active" : "Inactive";
    label.className = `live-status-badge is-${shared ? "active" : "inactive"}`;
  }
  const publish = document.querySelector('[data-surface-publish="slides"]');
  if (publish instanceof HTMLButtonElement) publish.disabled = shared;
  if (close instanceof HTMLButtonElement) {
    close.hidden = true;
    close.textContent = "Close";
  }
  const unpublish = $("live-slides-unpublish");
  if (unpublish instanceof HTMLButtonElement) {
    unpublish.hidden = false;
    unpublish.disabled = !shared || slidePostInFlight;
  }
  paintSlidesEmpty();
}

/**
 * POST publish, unpublish, or a current-page change for the attached deck.
 * @param {"publish"|"unpublish"|"current"} action
 * @param {number} [index]
 * @returns {Promise<any>}
 */
/**
 * Deck revision already painted, or 0 when no deck is held.
 * @param {any} deck
 * @returns {number}
 */
function googleSlidesRev(deck) {
  const rev = Number(deck?.rev);
  return Number.isFinite(rev) ? rev : 0;
}

/**
 * Keep a polled deck only when it is at least as new as the one on screen.
 * A slow ``/state`` must not rewind a Forward that already landed.
 * @param {any} deck
 */
function adoptPolledGoogleSlides(deck) {
  if (lastGoogleSlides && googleSlidesRev(deck) < googleSlidesRev(lastGoogleSlides)) return;
  lastGoogleSlides = deck;
}

async function postGoogleSlideAction(action, index) {
  const sessionId = liveSessionId || readLiveSessionId();
  const deck = googleSlidesDeck();
  if (!sessionId || !deck) return null;
  const pageIndex = Number.isInteger(index) ? index : Number(deck.current_index) || 0;
  const path =
    action === "current"
      ? `/api/live-sessions/${sessionId}/google-slides/current`
      : `/api/live-sessions/${sessionId}/google-slides/pages/${pageIndex}/${action}`;
  const body = action === "current" ? JSON.stringify({ index: pageIndex }) : "{}";
  slidePostInFlight = true;
  paintStageRail();
  paintGoogleSlidesChrome();
  try {
    const data = await api(path, { method: "POST", body });
    if (data?.google_slides) lastGoogleSlides = data.google_slides;
    paintSlidesMetadata();
    return data;
  } finally {
    slidePostInFlight = false;
    paintStageRail();
  }
}

/**
 * Move the teacher to one slide page. A published page is what students see.
 * @param {number} index
 * @returns {Promise<void>}
 */
async function showGoogleSlideIndex(index) {
  await postGoogleSlideAction("current", index);
  paintSurfacePublishing();
}

/**
 * Hide only the slide on screen. Other pages keep their published flag.
 * @returns {Promise<void>}
 */
async function unpublishCurrentSlide() {
  const deck = googleSlidesDeck();
  if (!deck || slidePostInFlight) return;
  const index = Math.max(
    0,
    Math.min(deck.pages.length - 1, Number(deck.current_index) || 0)
  );
  const page = deck.pages[index] || {};
  if (!page.published) return;
  await postGoogleSlideAction("unpublish", index);
  paintSurfacePublishing();
}

/**
 * Attach a Google Slides share link as one page per slide.
 * @param {Event} event
 * @returns {Promise<void>}
 */
/**
 * Read-only Slides consent URL from an attach error, or "".
 * Only the incremental presentations.readonly route is accepted.
 * @param {unknown} err
 * @returns {string}
 */
function slidesReadConnectUrl(err) {
  if (!err || typeof err !== "object") return "";
  const raw = "connectUrl" in err ? String(err.connectUrl || "") : "";
  if (!raw.startsWith("/auth/google/slides-read")) return "";
  if (raw.startsWith("/auth/google/slides-read/callback")) return "";
  if (raw.includes("://") || raw.includes("\\")) return "";
  return raw;
}

/**
 * Show an attach failure. A private deck links Connect Google Slides
 * at the read-only consent route. The server sentence stays text.
 * @param {HTMLElement} errorEl
 * @param {unknown} err
 */
function paintSlidesAttachError(errorEl, err) {
  const message = err instanceof Error ? err.message : "Could not attach that deck.";
  const connectUrl = slidesReadConnectUrl(err);
  errorEl.replaceChildren();
  if (!connectUrl) {
    errorEl.textContent = message;
    return;
  }
  const label = "Connect Google Slides";
  const at = message.indexOf(label);
  const link = document.createElement("a");
  link.href = connectUrl;
  link.textContent = label;
  if (at < 0) {
    if (message) errorEl.append(document.createTextNode(`${message} `));
    errorEl.append(link);
    return;
  }
  if (at > 0) errorEl.append(document.createTextNode(message.slice(0, at)));
  errorEl.append(link);
  const rest = message.slice(at + label.length);
  if (rest) errorEl.append(document.createTextNode(rest));
}

/**
 * POST a PowerPoint without forcing a JSON content type.
 * @param {string} path
 * @param {File} file
 * @param {Record<string, string>} fields
 * @returns {Promise<any>}
 */

/**
 * Wait for a slide import that returned 202.
 * @param {object} data
 * @returns {Promise<object>}
 */
async function finishSlideImport(data) {
  if (!data || data.status !== "running" || typeof data.job_id !== "string") {
    return data;
  }
  if (!/^[a-f0-9]{32}$/.test(data.job_id)) {
    throw new Error("Could not attach that deck.");
  }
  const deadline = Date.now() + 100000;
  let latest = data;
  while (Date.now() < deadline) {
    await new Promise((resolve) => setTimeout(resolve, 400));
    latest = await api(`/api/slide-imports/${data.job_id}`);
    if (latest.status !== "running") return latest;
  }
  throw new Error("That deck took too long to attach.");
}

async function postSlideUpload(path, file, fields) {
  const body = new FormData();
  body.append("file", file, file.name);
  for (const [key, value] of Object.entries(fields || {})) {
    if (value) body.append(key, value);
  }
  const response = await fetch(path, { method: "POST", body, credentials: "same-origin" });
  const text = await response.text();
  let data = {};
  if (text) {
    try {
      data = JSON.parse(text);
    } catch (_err) {
      throw new Error("Could not attach that deck.");
    }
  }
  if (!response.ok || data.ok === false) {
    const error = new Error(data.error || "Could not attach that deck.");
    if (data.needs_slides_read === true) error.needsSlidesRead = true;
    if (data.needs_page_count_confirm === true) error.needsPageCountConfirm = true;
    if (
      typeof data.connect_url === "string" &&
      data.connect_url.startsWith("/auth/google/slides-read") &&
      !data.connect_url.startsWith("/auth/google/slides-read/callback")
    ) {
      error.connectUrl = data.connect_url;
    }
    throw error;
  }
  return data;
}

let setClassSlidesTitle = "";
let setClassSlidesKey = "";
let setClassSlidesRequest = 0;

/**
 * Load the course deck name for the summary beside Start.
 * @returns {Promise<void>}
 */
async function refreshSetClassSlides() {
  const module = String($("live-module-select")?.value || teacherState.live_module || "M1").toUpperCase();
  const slot = String($("live-class-select")?.value || teacherState.live_slot || "C1").toUpperCase();
  if (setClassKind === "office" || !classId) {
    paintSetClassSummary();
    return;
  }
  const key = `${module}|${slot}`;
  if (key === setClassSlidesKey) {
    paintSetClassSummary();
    return;
  }
  const request = ++setClassSlidesRequest;
  try {
    const data = await api(
      `/api/classes/${classId}/slide-deck?module=${encodeURIComponent(module)}&slot=${encodeURIComponent(slot)}`
    );
    if (request !== setClassSlidesRequest) return;
    setClassSlidesKey = key;
    setClassSlidesTitle = String(data?.deck?.title || "");
  } catch (_err) {
    if (request !== setClassSlidesRequest) return;
    setClassSlidesKey = key;
    setClassSlidesTitle = "";
  }
  syncSetClassSlidesRemove();
  paintSetClassSummary();
}

/**
 * Show Remove slides only when this placement already has a deck.
 */
function syncSetClassSlidesRemove() {
  const button = $("set-class-slides-remove");
  if (!(button instanceof HTMLButtonElement)) return;
  button.hidden = !setClassSlidesTitle;
}

/**
 * Attach a share link or PowerPoint from Set Class step 3.
 * @param {Event} event
 * @returns {Promise<void>}
 */
/**
 * Ask the teacher before a re-pulled deck replaces a different slide count.
 * Keep current leaves the saved deck alone.
 * @param {string} message
 * @returns {Promise<boolean>}
 */
function confirmSlideCountChange(message) {
  const dialog = $("live-slide-count-dialog");
  const text = $("live-slide-count-message");
  if (!(dialog instanceof HTMLDialogElement)) {
    return Promise.resolve(window.confirm(message));
  }
  if (text instanceof HTMLElement) text.textContent = String(message || "");
  return new Promise((resolve) => {
    const keep = $("live-slide-count-keep");
    const form = $("live-slide-count-form");
    const finish = (ok) => {
      if (keep instanceof HTMLButtonElement) keep.onclick = null;
      if (form instanceof HTMLFormElement) form.onsubmit = null;
      if (dialog.open) dialog.close();
      resolve(ok);
    };
    if (keep instanceof HTMLButtonElement) {
      keep.onclick = () => finish(false);
    }
    if (form instanceof HTMLFormElement) {
      form.onsubmit = (event) => {
        event.preventDefault();
        finish(true);
      };
    }
    dialog.addEventListener(
      "cancel",
      (event) => {
        event.preventDefault();
        finish(false);
      },
      { once: true }
    );
    dialog.showModal();
  });
}

async function addSetClassSlides(event) {
  event.preventDefault();
  const error = $("set-class-slides-error");
  const button = $("set-class-slides-add");
  const urlInput = $("set-class-slides-url");
  const fileInput = $("set-class-slides-file");
  const publish = $("set-class-slides-publish");
  const url = urlInput instanceof HTMLInputElement ? urlInput.value.trim() : "";
  const file = fileInput instanceof HTMLInputElement ? fileInput.files?.[0] : null;
  const module = String($("live-module-select")?.value || teacherState.live_module || "M1").toUpperCase();
  const slot = String($("live-class-select")?.value || teacherState.live_slot || "C1").toUpperCase();
  if (error) {
    error.hidden = true;
    error.replaceChildren();
  }
  if (!url && !file) {
    if (error) {
      error.hidden = false;
      error.textContent = "Paste a Google Slides share link or choose a PowerPoint.";
    }
    return;
  }
  if (button instanceof HTMLButtonElement) button.disabled = true;
  let confirmPageLoss = false;
  try {
    const fields = {
      module,
      slot,
      default_published: publish instanceof HTMLInputElement && publish.checked ? "1" : "",
    };
    const postDeck = async () => {
      if (confirmPageLoss) fields.confirm_page_loss = "1";
      return file
        ? await postSlideUpload(`/api/classes/${classId}/slide-deck`, file, fields)
        : await api(`/api/classes/${classId}/slide-deck`, {
            method: "POST",
            body: JSON.stringify({
              url,
              module,
              slot,
              default_published: fields.default_published === "1",
              confirm_page_loss: confirmPageLoss,
            }),
          });
    };
    let started;
    try {
      started = await postDeck();
    } catch (err) {
      if (!(err && err.needsPageCountConfirm) || confirmPageLoss) throw err;
      const accepted = await confirmSlideCountChange(
        err instanceof Error ? err.message : String(err || "")
      );
      if (!accepted) return;
      confirmPageLoss = true;
      started = await postDeck();
    }
    let data;
    try {
      data = await finishSlideImport(started);
    } catch (err) {
      if (!(err && err.needsPageCountConfirm) || confirmPageLoss) throw err;
      const accepted = await confirmSlideCountChange(
        err instanceof Error ? err.message : String(err || "")
      );
      if (!accepted) return;
      confirmPageLoss = true;
      data = await finishSlideImport(await postDeck());
    }
    setClassSlidesTitle = String(data?.deck?.title || "");
    setClassSlidesKey = `${module}|${slot}`;
    syncSetClassSlidesRemove();
    if (data?.google_slides) lastGoogleSlides = data.google_slides;
    if (urlInput instanceof HTMLInputElement) urlInput.value = "";
    if (fileInput instanceof HTMLInputElement) fileInput.value = "";
    paintSetClassSummary();
    paintSlidesMetadata();
  } catch (err) {
    if (error) {
      error.hidden = false;
      paintSlidesAttachError(error, err);
    }
  } finally {
    if (button instanceof HTMLButtonElement) button.disabled = false;
  }
}

/**
 * Remove the course slide deck for the placement Set Class is showing.
 * A live class asks first. Cancel leaves the deck in place.
 * @returns {Promise<void>}
 */
async function removeSetClassSlides() {
  const error = $("set-class-slides-error");
  const button = $("set-class-slides-remove");
  const module = String($("live-module-select")?.value || teacherState.live_module || "M1").toUpperCase();
  const slot = String($("live-class-select")?.value || teacherState.live_slot || "C1").toUpperCase();
  const liveId = liveSessionId || readLiveSessionId();
  const classIsLive = liveId > 0 && String(root?.dataset.liveCode || "").trim().length > 0;
  if (classIsLive && !window.confirm("This class is live. Remove the slide deck for this placement?")) {
    return;
  }
  if (error) {
    error.hidden = true;
    error.replaceChildren();
  }
  if (button instanceof HTMLButtonElement) button.disabled = true;
  try {
    await api(
      `/api/classes/${classId}/slide-deck?module=${encodeURIComponent(module)}&slot=${encodeURIComponent(slot)}`,
      { method: "DELETE" }
    );
    setClassSlidesTitle = "";
    setClassSlidesKey = `${module}|${slot}`;
    lastGoogleSlides = null;
    paintSetClassSummary();
    paintSlidesMetadata();
  } catch (err) {
    if (error) {
      error.hidden = false;
      paintSlidesAttachError(error, err);
    }
  } finally {
    if (button instanceof HTMLButtonElement) button.disabled = false;
    syncSetClassSlidesRemove();
  }
}

/**
 * Flag Active Content; ResultsStrip stays inside TabQuestions only.
 * @param {string} [stage]
 */
function paintRightFlag(stage = teacherState.stage || stageForStep()) {
  const flag = FLAG_BY_STAGE[stage] || "question";
  const right = $("live-shell-right");
  if (right) right.dataset.flag = flag;
  paintResultsStrip();
}

/**
 * Show ResultsStrip when TabQuestions has scoring rows or a live MC tally.
 * MC LIVE/REVEAL is the primary slot; scoring stays a sibling, never a
 * second floating card.
 */
function paintResultsStrip() {
  const results = $("results-strip");
  if (!results) return;
  const questionZone = $("question-artifact-zone");
  const usingLifecycleCards = currentPageQuestionRows().length > 0;
  if (questionZone) {
    questionZone.classList.toggle("has-lifecycle-cards", usingLifecycleCards);
  }
  paintMcResultsSlot();
  if (usingLifecycleCards) {
    results.hidden = true;
    results.classList.remove("is-flagged");
    return;
  }
  const stage = teacherState.stage;
  const list = $("ap-score-list");
  const hasRows = Boolean(list && list.children.length);
  const showScore =
    stage !== "join" &&
    stage !== "teams" &&
    (hasRows || (stage === "play" && isScoringLive()));
  const scorePanel = $("ap-panel-score");
  if (scorePanel) scorePanel.hidden = !showScore;
  results.hidden = !showScore;
  results.classList.toggle("is-flagged", showScore);
}

/**
 * Bind key so tally paints update in place without remounting Questions.
 * @param {any} tally
 * @param {boolean} reveal
 * @returns {string}
 */
function mcBindKey(tally, reveal) {
  if (!tally || typeof tally !== "object") return "";
  return [
    tally.prompt_ref || "",
    tally.prompt_id || "",
    tally.response_seq ?? "",
    tally.response_count ?? "",
    reveal ? "1" : "0",
  ].join("|");
}

/**
 * True when staff Reveal is on for this tally's prompt_ref.
 * @param {any} [tally]
 * @returns {boolean}
 */
function mcRevealOn(tally = lastMcTally) {
  const ui = teacherState.mc_ui;
  if (!ui || !tally) return false;
  return Boolean(ui.reveal) && String(ui.prompt_ref || "") === String(tally.prompt_ref || "");
}

/**
 * True when lifecycle metadata supplies question cards for the current stage.
 * @returns {boolean}
 */
function currentStageHasLifecycleQuestionCards() {
  return currentPageQuestionRows().length > 0;
}

/**
 * Keep the leftover LIVE/REVEAL slot hidden. Results live on lifecycle cards.
 */
function paintMcResultsSlot() {
  const slot = $("mc-results-slot");
  const progress = $("mc-live-progress");
  const bars = $("mc-reveal-bars");
  if (!slot) return;
  slot.hidden = true;
  lastMcBindKey = "";
  if (progress) progress.textContent = "";
  if (bars) {
    bars.hidden = true;
    bars.innerHTML = "";
  }
}

/**
 * Adopt a staff /state mc_tally without remounting Active Content tabs.
 * @param {any} tally
 */
function applyMcTally(tally) {
  const ref = tally && typeof tally === "object" ? String(tally.prompt_ref || "") : "";
  if (!ref) {
    if (teacherState.stage !== "join" && teacherState.stage !== "teams") {
      lastMcTally = null;
      lastMcBindKey = "";
    }
    paintResultsStrip();
    syncLiveSessionPolling();
    return;
  }
  lastMcTally = tally && typeof tally === "object" && tally.prompt_ref ? tally : null;
  paintResultsStrip();
  syncLiveSessionPolling();
}

/**
 * Current MC prompt_ref for a reveal PATCH (source-agnostic).
 * @returns {string}
 */
function currentMcPromptRef() {
  if (String(teacherState.stage || "") === "teams") return "teams-spark";
  return String(lastMcTally?.prompt_ref || teacherState.prompt_ref || "minds_on");
}

/**
 * PATCH mc_ui only. Never sends a Wonder cue_id.
 * JOIN Reveal shares the class summary and closes the poll.
 * @param {boolean} reveal
 */
function patchMcReveal(reveal) {
  const joinShare = Boolean(reveal) && String(teacherState.stage || "") === "join";
  const sparkShare = Boolean(reveal) && String(teacherState.stage || "") === "teams";
  const alreadyClosed = Boolean(teacherState.mc_ui && teacherState.mc_ui.poll_closed);
  patchTeacherState({
    mc_ui: {
      prompt_ref: currentMcPromptRef(),
      reveal: Boolean(reveal),
      reveal_to_students: joinShare || sparkShare,
      poll_closed: joinShare || alreadyClosed,
    },
  });
}

/**
 * Paint rail, OptionsStrip, and CSS slots from teacherState.
 * Prev/Next and every stage keep Left ClassListPane mounted.
 */
function paintTeacherShell() {
  lockClassListPane();
  paintLiveLessonBadge();
  paintStageRail();
  paintOptionCard();
  paintFrames();
  paintRightFlag();
  paintMeetChainChrome();
  paintLiveSlotPicks();
  renderAttendanceList();
}

/**
 * Mirror the meeting date into the persistent header.
 */
function paintHeaderDate() {
  const el = $("live-header-date");
  if (!el) return;
  const iso = String($("ap-meeting-date")?.value || overlayState?.session?.meeting_date || "").trim();
  el.textContent = iso || "Date —";
}

/**
 * Flag Meet universal Q / CONS / QH from existing session fields (no new poll).
 * @param {any} [media]
 */
function slotsByModule() {
  const host = $("live-pack-strip");
  if (!host) return { M1: ["C1", "C2", "C3"] };
  try {
    const raw = JSON.parse(host.getAttribute("data-slots-by-module") || "{}");
    if (raw && typeof raw === "object") return raw;
  } catch (_) {
    /* keep default */
  }
  return { M1: ["C1", "C2", "C3"] };
}

/**
 * Read the server's next-class default from the Set Class strip.
 * @returns {{module: string, slot: string, label: string}|null}
 */
function readSetClassDefaultsFromDom() {
  const host = document.getElementById("live-pack-strip");
  if (!host) return null;
  const module = String(host.getAttribute("data-next-module") || "").toUpperCase();
  const slot = String(host.getAttribute("data-next-slot") || "").toUpperCase();
  if (!module || !slot) return null;
  return {
    module,
    slot,
    label: String(host.getAttribute("data-next-label") || `${module} · ${slot}`),
  };
}

/**
 * Real classes already saved on Lesson Slides, ``M4C1`` → Toronto time.
 * @returns {Record<string, string>}
 */
function savedSlotsMap() {
  const host = document.getElementById("live-pack-strip");
  try {
    const raw = JSON.parse(host?.getAttribute("data-saved-slots") || "{}");
    if (raw && typeof raw === "object") return raw;
  } catch (_) {
    /* keep empty */
  }
  return {};
}

/**
 * Read saved-slot metadata from the Set Class strip or in-memory cache.
 * @returns {Record<string, {when?: string, response_count?: number}>}
 */
function readSavedSlotsMeta() {
  if (savedSlotsMeta && Object.keys(savedSlotsMeta).length) return savedSlotsMeta;
  const host = document.getElementById("live-pack-strip");
  try {
    const raw = JSON.parse(host?.getAttribute("data-saved-meta") || "{}");
    if (raw && typeof raw === "object") return raw;
  } catch (_) {
    /* keep empty */
  }
  return {};
}

/**
 * Pull the latest saved real-class map before a replace confirm (MCK-586).
 * @returns {Promise<void>}
 */
async function refreshSavedSlotsFromServer() {
  if (!classId) throw new Error("Missing class id.");
  const data = await api(`/api/classes/${classId}/set-class/saved-slots`);
  const host = $("live-pack-strip");
  if (data?.saved && typeof data.saved === "object" && host) {
    host.setAttribute("data-saved-slots", JSON.stringify(data.saved));
  }
  if (data?.saved_meta && typeof data.saved_meta === "object") {
    savedSlotsMeta = data.saved_meta;
    host?.setAttribute("data-saved-meta", JSON.stringify(data.saved_meta));
  }
  return data;
}

/**
 * @returns {boolean} True when start/validate POSTs must wait for a dialog.
 */
function startValidatePostsBlocked() {
  return replaceConfirmDialogOpen;
}

/**
 * First class in the module list that does not already have a saved row.
 * @param {string} module
 * @param {string[]} slots
 * @returns {string}
 */
function firstUnsavedClassSlot(module, slots) {
  const saved = savedSlotsMap();
  const mod = String(module || "").toUpperCase();
  const list = Array.isArray(slots) ? slots : [];
  const free = list.find((slot) => !saved[`${mod}${String(slot).toUpperCase()}`]);
  return free || list[0] || "C1";
}

/**
 * Ask before a live start replaces a class already saved for that slot.
 *
 * @param {{mode?: string, module?: string, slot?: string}} pick
 * @returns {Promise<boolean>}
 */
async function confirmReplaceSaved(pick = {}) {
  if (replaceConfirmDialogFlight) return replaceConfirmDialogFlight;
  const run = async () => {
    replaceConfirmDialogOpen = true;
    try {
      const module = String(
        pick.module || $("live-module-select")?.value || teacherState.live_module || "M1"
      ).toUpperCase();
      const slot = String(
        pick.slot || $("live-class-select")?.value || teacherState.live_slot || "C1"
      ).toUpperCase();
      const decidedKey = `${module}${slot}`;
      if (pendingReplaceSaved && replaceSavedDecidedKey === decidedKey) return true;
      const mode = pick.mode || (setClassKind === "office" ? "office" : "live");
      const staleSaved = { ...savedSlotsMap() };
      const staleMeta = { ...readSavedSlotsMeta() };
      let refreshOk = true;
      try {
        await refreshSavedSlotsFromServer();
      } catch {
        refreshOk = false;
      }
      const conflict = refreshOk
        ? savedSlotConflict(savedSlotsMap(), savedSlotsMeta, { mode, module, slot })
        : savedSlotConflict(staleSaved, staleMeta, { mode, module, slot });
      if (!refreshOk && !conflict) {
        showError(
          "#ap-overlay-error",
          new Error("Could not verify saved classes. Check your connection and try again.")
        );
        return false;
      }
      const dialog = $("set-class-saved-dialog");
      if (!conflict || !(dialog instanceof HTMLDialogElement)) return true;
      const copy = savedSlotPrompt(conflict);
      $("set-class-saved-title").textContent = copy.title;
      $("set-class-saved-body").textContent = copy.body;
      $("set-class-saved-change").textContent = copy.change;
      $("set-class-saved-replace").textContent = copy.replace;
      dialog.returnValue = "";
      const onKey = (event) => {
        if (event.key !== "Escape") return;
        event.preventDefault();
        dialog.close("change");
      };
      dialog.addEventListener("keydown", onKey);
      const choice = await new Promise((resolve) => {
        dialog.addEventListener(
          "close",
          () => {
            dialog.removeEventListener("keydown", onKey);
            resolve(dialog.returnValue || "change");
          },
          { once: true }
        );
        dialog.showModal();
      });
      if (choice === "replace") {
        pendingReplaceSaved = true;
        replaceSavedDecidedKey = `${module}${slot}`;
        return true;
      }
      $("live-class-select")?.focus();
      return false;
    } finally {
      replaceConfirmDialogOpen = false;
    }
  };
  replaceConfirmDialogFlight = run().finally(() => {
    replaceConfirmDialogFlight = null;
  });
  return replaceConfirmDialogFlight;
}

/**
 * Modal confirm when Previous/blank would replace an existing deck (MCK-586).
 * @returns {Promise<boolean>}
 */
async function confirmDeckReplaceDialogIfNeeded() {
  if (!setupPhase || !$("live-deck-seed")) return true;
  const pack = selectedSetClassPack();
  const selected = document.querySelector('input[name="live-deck-seed"]:checked');
  const mode = deckSeedConfirmMode({
    selected: String(selected?.value || deckSeedMode || "current"),
    chosen: deckSeedModeChosen,
    catalog: deckSeedCatalog,
    pack,
  });
  if (mode === "course") return true;
  if (
    !deckSeedReplaceWouldBlock({
      mode,
      chosen: deckSeedModeChosen,
      currentAvailable: Boolean(deckSeedCatalog?.current?.available),
    })
  ) {
    return true;
  }
  const dialog = $("set-class-deck-replace-dialog");
  if (!(dialog instanceof HTMLDialogElement)) return false;
  const currentQs = Number(deckSeedCatalog?.current?.question_count ?? 0) || 0;
  const fromLine =
    mode === "previous"
      ? String(deckSeedCatalog?.previous?.label || "Previous challenge deck")
      : "Blank deck";
  const copy = deckReplaceDialogCopy({
    module: pack.module,
    slot: pack.slot,
    fromLine,
    toLine: `Current deck (${currentQs} ${currentQs === 1 ? "question" : "questions"})`,
  });
  $("set-class-deck-replace-title").textContent = copy.title;
  const route = $("set-class-deck-replace-route");
  if (route) route.textContent = copy.route;
  $("set-class-deck-replace-keep").textContent = copy.keep;
  $("set-class-deck-replace-go").textContent = copy.replace;
  dialog.returnValue = "";
  replaceConfirmDialogOpen = true;
  try {
    const choice = await new Promise((resolve) => {
      const onKey = (event) => {
        if (event.key === "Escape") {
          event.preventDefault();
          dialog.close("keep");
        }
      };
      dialog.addEventListener("keydown", onKey);
      dialog.addEventListener(
        "close",
        () => {
          dialog.removeEventListener("keydown", onKey);
          resolve(dialog.returnValue || "keep");
        },
        { once: true }
      );
      dialog.showModal();
    });
    if (choice === "replace") {
      pendingDeckReplaceSeed = true;
      return true;
    }
    const current = $("live-deck-seed-current");
    if (current instanceof HTMLInputElement && !current.disabled) current.checked = true;
    deckSeedMode = "current";
    deckSeedModeChosen = true;
    paintDeckSeedPicker();
    $("live-deck-seed-current")?.focus();
    return false;
  } finally {
    replaceConfirmDialogOpen = false;
  }
}

/**
 * Teacher-only popover before re-pointing a live session onto a saved class.
 * @param {{conflict: object, prior: {module: string, slot: string}}} args
 * @returns {Promise<boolean>}
 */
async function confirmLiveSlotSwitchPopover(args) {
  const pop = $("live-slot-switch-popover");
  if (!pop) return false;
  const copy = liveSlotSwitchPrompt(args.conflict, args.prior);
  $("live-slot-switch-title").textContent = copy.title;
  $("live-slot-switch-body").textContent = copy.body;
  $("live-slot-switch-stay").textContent = copy.stay;
  $("live-slot-switch-replace").textContent = copy.replace;
  pop.hidden = false;
  replaceConfirmDialogOpen = true;
  try {
    return await new Promise((resolve) => {
      const stay = $("live-slot-switch-stay");
      const replace = $("live-slot-switch-replace");
      const finish = (ok) => {
        pop.hidden = true;
        stay?.removeEventListener("click", onStay);
        replace?.removeEventListener("click", onReplace);
        document.removeEventListener("keydown", onKey);
        resolve(ok);
      };
      const onStay = () => finish(false);
      const onReplace = () => finish(true);
      const onKey = (event) => {
        if (event.key === "Escape") {
          event.preventDefault();
          finish(false);
        }
      };
      stay?.addEventListener("click", onStay, { once: true });
      replace?.addEventListener("click", onReplace, { once: true });
      document.addEventListener("keydown", onKey);
      stay?.focus();
    });
  } finally {
    replaceConfirmDialogOpen = false;
  }
}

/** @returns {boolean} */
function teacherLiveControlsActive() {
  if (setupPhase) return false;
  return Boolean(liveSessionId || readLiveSessionId());
}

/**
 * Next open-office slot for each module (``M3`` → ``O1``).
 * @returns {Record<string, string>}
 */
function openOfficeNextMap() {
  const host = document.getElementById("live-pack-strip");
  try {
    const raw = JSON.parse(host?.getAttribute("data-open-office-next") || "{}");
    if (raw && typeof raw === "object") return raw;
  } catch (_) {
    /* keep empty */
  }
  return {};
}

/**
 * Show the class and deck steps for a live or test class, and the open-office
 * line when that start choice is selected.
 */
function paintSetClassNotes() {
  const office = $("set-class-office-note");
  const officeNext = $("set-class-office-next");
  const officeLabel = $("set-class-office-next-label");
  const which = $("set-class-which");
  const deckStep = $("set-class-deck-step");
  const onOffice = setClassKind === "office";
  if (which) which.hidden = onOffice;
  if (deckStep) deckStep.hidden = onOffice;
  if (office) office.hidden = !onOffice;
  if (officeNext) officeNext.hidden = !onOffice;
  if (officeLabel && onOffice) {
    const module = String($("live-module-select")?.value || teacherState.live_module || "M1").toUpperCase();
    const slot = String(openOfficeNextMap()[module] || $("live-class-select")?.value || "O1").toUpperCase();
    officeLabel.textContent = `${module} ${slot}`;
  }
  const title = $("set-class-slides-title");
  const module = String($("live-module-select")?.value || teacherState.live_module || "M1");
  const number = module.replace(/^M/i, "");
  if (title && number) title.textContent = `Lesson Slides · Module ${number}`;
  syncSetClassRunKindUi();
}

/**
 * Footer line for the current start choice, class, and deck chip.
 */
function paintSetClassSummary() {
  const line = $("set-class-summary");
  if (!line) return;
  const host = $("live-pack-strip");
  const course = String(host?.getAttribute("data-course") || "MCF3M").toUpperCase();
  const module = String($("live-module-select")?.value || teacherState.live_module || "M1").toUpperCase();
  const slot = String($("live-class-select")?.value || teacherState.live_slot || "C1").toUpperCase();
  const mode = setClassKind === "office" ? "office" : selectedRunKind() === "test" ? "test" : "live";
  line.textContent = setClassSummaryLine({
    mode,
    course,
    module,
    slot,
  });
}

/**
 * Apply one "What are you starting?" choice onto the existing kind and run.
 * @param {"live"|"test"|"office"} mode
 */
function chooseSetClassStart(mode) {
  const flags = setClassStartFields(mode);
  const testBtn = $("set-class-run-kind-test");
  const wantTest = flags.run === "test";
  testBtn?.classList.toggle("is-on", wantTest);
  testBtn?.setAttribute("aria-pressed", wantTest ? "true" : "false");
  if (setClassKind !== flags.kind) {
    chooseSetClassKind(flags.kind);
  } else {
    paintSetClassNotes();
  }
  const current = gridSelectedIso($("ap-day-grid")) || String($("ap-valid-date")?.value || "");
  showValidateGrid(current);
}

/**
 * Switch Set Class between a template live class and the next open office.
 * @param {"live"|"office"} kind
 */
function chooseSetClassKind(kind) {
  const nextKind = kind === "office" ? "office" : "live";
  if (nextKind === setClassKind) return;
  setClassKind = nextKind;
  const module = String($("live-module-select")?.value || teacherState.live_module || "M1").toUpperCase();
  if (setClassKind === "live") {
    const defaults = readSetClassDefaultsFromDom();
    const slots = slotsByModule()[module] || ["C1"];
    teacherState.live_module = module;
    const want =
      defaults && module === defaults.module && slots.includes(defaults.slot)
        ? defaults.slot
        : firstUnsavedClassSlot(module, slots);
    teacherState.live_slot = slots.includes(want) ? want : firstUnsavedClassSlot(module, slots);
  }
  paintLiveClassOptions(module);
  paintSetClassNotes();
  const slot = $("live-class-select")?.value || teacherState.live_slot || "C1";
  applyLivePackChoice(module, slot);
  paintSetClassSlides();
}

/**
 * Paint the Set Class Lesson Slides card for the selected module.
 */
function paintSetClassSlides() {
  const list = $("set-class-slides-list");
  if (!list) return;
  paintSetClassNotes();
  const module = String($("live-module-select")?.value || teacherState.live_module || "M1").toUpperCase();
  const rows = setClassSlideRows.filter(
    (row) => String(row.module || "").toUpperCase() === module
  );
  list.replaceChildren();
  if (!rows.length) {
    const empty = document.createElement("p");
    empty.className = "hint compact";
    empty.textContent = "No classes in this module yet.";
    list.appendChild(empty);
    return;
  }
  for (const row of rows) {
    const line = document.createElement("div");
    line.className = "set-class-slide-row";
    const name = document.createElement("span");
    name.className = "set-class-slide-name";
    name.textContent = String(row.line_label || `${row.module} ${row.slot}`);
    const day = document.createElement("span");
    day.className = "set-class-slide-day";
    day.textContent = String(row.day_label || "");
    const status = document.createElement("span");
    const key = String(row.status || "plain");
    status.className = `set-class-slide-status is-${key}`;
    status.textContent = String(row.status_label || "");
    line.append(name, day, status);
    list.appendChild(line);
  }
}

/**
 * Load Lesson Slides rows for the Set Class card.
 * @returns {Promise<void>}
 */
async function loadSetClassSlides() {
  if (!classId || !$("set-class-slides-list")) return;
  try {
    const payload = await api(`/api/classes/${classId}/lesson-slides/table`);
    setClassSlideRows = Array.isArray(payload?.rows) ? payload.rows : [];
  } catch (_) {
    setClassSlideRows = [];
  }
  paintSetClassSlides();
}

/**
 * Fill the Live class select for the current catalogue module.
 * @param {string} [moduleId]
 */
function paintLiveClassOptions(moduleId) {
  const select = $("live-class-select");
  if (!select) return;
  const module = String(moduleId || teacherState.live_module || "M1").toUpperCase();
  if (setClassKind === "office") {
    const slot = String(openOfficeNextMap()[module] || "O1").toUpperCase();
    select.innerHTML = `<option value="${slot}" selected>${module} ${slot} · Open office</option>`;
    teacherState.live_module = module;
    teacherState.live_slot = slot;
    return;
  }
  const slots = slotsByModule()[module] || slotsByModule().M1 || ["C1", "C2", "C3"];
  const current = String(teacherState.live_slot || select.value || "C1").toUpperCase();
  const chosen = slots.includes(current) ? current : firstUnsavedClassSlot(module, slots);
  const saved = savedSlotsMap();
  select.innerHTML = slots
    .map((slot) => {
      const token = String(slot).toUpperCase();
      const isSaved = Boolean(saved[`${module}${token}`]);
      const suffix = isSaved ? " · Saved" : "";
      const classes = isSaved ? ' class="is-saved-slot"' : "";
      return `<option value="${slot}"${slot === chosen ? " selected" : ""}${classes}>${module} ${slot}${suffix}</option>`;
    })
    .join("");
  if (chosen) {
    select.value = chosen;
    teacherState.live_slot = chosen;
  }
  const stuckOnSaved =
    chosen === slots[0] && Boolean(saved[`${module}${String(chosen).toUpperCase()}`]);
  select.classList.toggle("is-saved-fallback", stuckOnSaved);
}

/**
 * Sync Module + Live class dropdowns with teacher state.
 */
function paintLivePackStrip() {
  const moduleSelect = $("live-module-select");
  const classSelect = $("live-class-select");
  const module = String(teacherState.live_module || "M1").toUpperCase();
  if (moduleSelect && [...moduleSelect.options].some((opt) => opt.value === module)) {
    moduleSelect.value = module;
  }
  paintLiveClassOptions(module);
  const slot = String(teacherState.live_slot || "C1").toUpperCase();
  if (classSelect && classSelect.value !== slot) {
    classSelect.value = slot;
  }
  paintSetClassNotes();
}

function paintLiveSlotPicks() {
  const slot = String(teacherState.live_slot || textRideSlot || textOnlyChallenge || "C1").toUpperCase();
  document.querySelectorAll("#live-slot-picks [data-live-slot]").forEach((btn) => {
    const on = btn.getAttribute("data-live-slot") === slot;
    btn.classList.toggle("is-active", on);
  });
  paintLivePackStrip();
  const textOnly = isTextOnlyLiveSlot(slot);
  textRideSlot = slot === "C2" || slot === "C3" ? slot : "";
  textOnlyChallenge = textOnly ? slot : "";
  const rideBox = $("text-ride-controls");
  if (rideBox) rideBox.hidden = !(slot === "C2" || slot === "C3");
  const preview = $("ap-media-preview");
  if (preview) {
    const hideMedia = textOnly || (!liveClassSeedMedia() && !lastTeacherMediaSrc);
    preview.hidden = hideMedia;
    if (hideMedia) preview.setAttribute("hidden", "");
    else preview.removeAttribute("hidden");
  }
}

/**
 * Paint the integer warm-up on the Question frame.
 * @param {any} [card]
 * @param {{keepQuestionBody?: boolean}} [opts] When true, leave Q1 stem in place (Join).
 */
function paintTeamsSparkCard(card, opts) {
  const options = opts && typeof opts === "object" ? opts : {};
  const keepQuestionBody = Boolean(options.keepQuestionBody);
  const root = $("teams-spark-card");
  const promptEl = $("teams-spark-prompt");
  const keyEl = $("teams-spark-key");
  const choicesEl = $("teams-spark-choices");
  const labelEl = root && root.querySelector(".teams-spark-label");
  const revealBtn = $("teams-spark-reveal");
  const status = $("question-artifact-status");
  const flag = $("question-artifact-flag");
  if (!root || !promptEl) return;
  const row = card && typeof card === "object" ? card : lastTeamsSpark || {};
  const stem =
    row.prompt || "Type the integer you think most students will answer";
  promptEl.textContent = String(stem);
  if (labelEl) {
    labelEl.textContent = keepQuestionBody ? "Waiting room · 2" : "Shared spark";
  }
  if (choicesEl) {
    choicesEl.hidden = true;
    choicesEl.textContent = "";
  }
  if (keyEl) {
    keyEl.hidden = true;
    keyEl.textContent = "";
  }
  root.hidden = false;
  if (status) {
    status.hidden = true;
    status.textContent = "";
  }
  if (flag && !keepQuestionBody) {
    flag.hidden = false;
    flag.textContent = "Welcome · C2";
  }
  if (!keepQuestionBody) {
    paintLiveQuestionBody(stem, []);
  }
  if (revealBtn) revealBtn.hidden = true;
}

/**
 * Hide the TEAMS spark card when Question is on another ride.
 */
function hideTeamsSparkCard() {
  const root = $("teams-spark-card");
  if (root) root.hidden = true;
}

/**
 * Paint stem + choices into the teacher Question tab body.
 * @param {string} stem
 * @param {string[]} [choices]
 */
function paintLiveQuestionBody(stem, choices) {
  const body = $("live-question-body");
  const stemEl = $("live-question-stem");
  const choicesEl = $("live-question-choices");
  const text = String(stem || "").trim();
  if (stemEl) {
    stemEl.innerHTML = formatQuestionHtml(text);
    void renderLiveQuestionMath(stemEl);
  }
  if (choicesEl) {
    const labels = Array.isArray(choices) ? choices.filter(Boolean) : [];
    choicesEl.textContent = labels.length ? labels.join(" · ") : "";
    choicesEl.hidden = !labels.length;
  }
  if (body) body.hidden = !text;
}

/**
 * Hide the teacher Question-tab stem block.
 */
function hideLiveQuestionBody() {
  const body = $("live-question-body");
  if (body) body.hidden = true;
}

/**
 * Derive the question-binding page number for the current named page.
 * Overlay pages keep a unique stored ``page_number`` so authored bindings
 * do not shift when a page is inserted in the middle of the deck.
 * @returns {number}
 */
function currentLivePageNumber() {
  const pages = liveLessonPages();
  const index = currentLivePageIndex();
  if (index < 0) return 1;
  const stored = Number(pages[index].page_number);
  return stored > 0 ? stored : index + 1;
}

/**
 * Apply add/delete page API payload to local deck and teacher caches.
 * @param {any} payload
 */
function applyLivePageDeckPayload(payload) {
  if (payload?.live_metadata) {
    lastLiveMetadata = payload.live_metadata;
  }
  if (payload?.teacher_state) {
    adoptTeacherState(payload.teacher_state);
  } else if (payload?.land_page && typeof payload.land_page === "object") {
    teacherState = {
      ...teacherState,
      stage: String(payload.land_page.stage || teacherState.stage || "play"),
      page_id: String(payload.land_page.id || ""),
    };
  }
  paintStageRail();
  paintLiveQuestionCards();
  paintQuestionArtifact();
  if (liveClassSeedMedia()) paintActiveMediaStatus(null);
}

/**
 * Show the page-name field only for a blank overlay page.
 */
function syncAddLivePageKindFields() {
  const selected = document.querySelector('input[name="live-add-page-kind"]:checked');
  const kind = String(selected?.value || "blank").toLowerCase();
  const named = kind === "blank";
  const input = $("live-add-page-name");
  const label = $("live-add-page-name-label");
  if (input instanceof HTMLInputElement) {
    input.hidden = !named;
    input.disabled = !named;
    input.required = named;
    if (!named) input.value = "";
  }
  if (label instanceof HTMLElement) {
    label.hidden = !named;
  }
}

/**
 * Prompt for a page kind (and name when blank), then insert after the current page.
 * @returns {Promise<void>}
 */
async function addLiveLessonPage() {
  if (setupPhase) return;
  const dialog = $("live-add-page-dialog");
  const input = $("live-add-page-name");
  const err = $("live-add-page-error");
  const blank = document.querySelector(
    'input[name="live-add-page-kind"][value="blank"]'
  );
  if (err instanceof HTMLElement) {
    err.hidden = true;
    err.textContent = "";
  }
  if (blank instanceof HTMLInputElement) blank.checked = true;
  if (input instanceof HTMLInputElement) {
    input.value = "";
  }
  syncAddLivePageKindFields();
  if (dialog instanceof HTMLDialogElement) dialog.showModal();
  input?.focus();
}

/**
 * Close the add-page dialog without saving.
 */
function closeAddLivePageDialog() {
  const dialog = $("live-add-page-dialog");
  if (dialog instanceof HTMLDialogElement && dialog.open) dialog.close();
}

/**
 * POST a named overlay page after the current page and refresh the rail.
 * @param {string} name
 * @param {string} [kind]
 * @returns {Promise<void>}
 */
async function submitAddLiveLessonPage(name, kind) {
  const pageKind = String(kind || "blank").trim().toLowerCase() || "blank";
  const title = String(name || "").trim();
  if (pageKind === "blank" && !title) throw new Error("Page name required.");
  const module = String(teacherState.live_module || "M1").toUpperCase();
  const slot = String(teacherState.live_slot || "C1").toUpperCase();
  if (!classId) throw new Error("Class is not loaded.");
  const pages = liveLessonPages();
  const index = currentLivePageIndex();
  const afterId = index >= 0 ? pages[index].id : pages[0]?.id || "";
  const payload = await api(
    `/api/staff/class/${classId}/live-lessons/${module}/${slot}/pages`,
    {
      method: "POST",
      body: JSON.stringify({
        name: title,
        after_page_id: afterId,
        kind: pageKind,
      }),
    }
  );
  applyLivePageDeckPayload(payload);
  const land = payload?.land_page;
  if (land && !payload?.teacher_state) {
    await patchTeacherState({
      stage: String(land.stage || "play"),
      page_id: String(land.id || ""),
    });
  } else if (!payload?.live_metadata && !payload?.teacher_state) {
    scheduleQuietTeacherPoll();
  }
}

/**
 * Confirm deletion of the current page, then remove it from the overlay.
 * @returns {Promise<void>}
 */
async function deleteLiveLessonPage() {
  if (setupPhase) return;
  const pages = liveLessonPages();
  if (pages.length <= 1) {
    showError("#ap-overlay-error", new Error("cannot delete the last remaining page"));
    return;
  }
  const index = currentLivePageIndex();
  const page = index >= 0 ? pages[index] : null;
  if (!page) return;
  const dialog = $("live-delete-page-dialog");
  const message = $("live-delete-page-message");
  const err = $("live-delete-page-error");
  if (err instanceof HTMLElement) {
    err.hidden = true;
    err.textContent = "";
  }
  if (message instanceof HTMLElement) {
    message.textContent = `Delete “${page.name}” from this live class?`;
  }
  if (dialog instanceof HTMLDialogElement) dialog.showModal();
}

/**
 * Close the delete-page confirmation dialog.
 */
function closeDeleteLivePageDialog() {
  const dialog = $("live-delete-page-dialog");
  if (dialog instanceof HTMLDialogElement && dialog.open) dialog.close();
}

/**
 * DELETE the current named page and land on the next (or previous) page.
 * @returns {Promise<void>}
 */
async function confirmDeleteLiveLessonPage() {
  const pages = liveLessonPages();
  const index = currentLivePageIndex();
  const page = index >= 0 ? pages[index] : null;
  if (!page) throw new Error("No page to delete.");
  const module = String(teacherState.live_module || "M1").toUpperCase();
  const slot = String(teacherState.live_slot || "C1").toUpperCase();
  if (!classId) throw new Error("Class is not loaded.");
  const payload = await api(
    `/api/staff/class/${classId}/live-lessons/${module}/${slot}/pages/${encodeURIComponent(page.id)}`,
    { method: "DELETE" }
  );
  applyLivePageDeckPayload(payload);
  const land = payload?.land_page;
  if (land && !payload?.teacher_state) {
    await patchTeacherState({
      stage: String(land.stage || teacherState.stage || "play"),
      page_id: String(land.id || ""),
    });
  } else if (!payload?.live_metadata && !payload?.teacher_state) {
    scheduleQuietTeacherPoll();
  }
}

/**
 * Soft line for a push, page flip, or Artifact open that is still out.
 * The last painted frame and ClassList stay mounted.
 *
 * @param {"ok"|"pending"|"fail"} mode
 */
function paintTeacherMutationFeel(mode) {
  const el = $("live-mutation-feel");
  if (!(el instanceof HTMLElement)) return;
  const copy = el.querySelector(".live-mutation-feel-copy");
  const retry = $("live-mutation-retry");
  const lines = {
    flip: ["Updating the page…", "Page did not update."],
    push: ["Updating media…", "Media did not update."],
    artifact: ["Opening the Artifact…", "Artifact did not open."],
  };
  const pair = lines[mutationFeelKind] || ["Updating…", "That did not update."];
  if (mode === "ok") {
    el.hidden = true;
    el.dataset.state = "ok";
    if (copy) copy.textContent = "";
    setRetryControlVisible(retry, false);
    return;
  }
  el.hidden = false;
  el.dataset.state = mode;
  if (copy) copy.textContent = mode === "fail" ? pair[1] : pair[0];
  setRetryControlVisible(retry, mode === "fail");
}

/**
 * Drop the 800ms / 4s timers without hiding a fail line.
 */
function clearTeacherMutationTimers() {
  if (mutationPendingTimer) window.clearTimeout(mutationPendingTimer);
  if (mutationFailTimer) window.clearTimeout(mutationFailTimer);
  mutationPendingTimer = 0;
  mutationFailTimer = 0;
}

/**
 * Arm soft pending at 800ms and fail + Retry at 4s.
 * Does not clear ClassList or the live shell.
 *
 * @param {"flip"|"push"|"artifact"} kind
 * @param {() => void} retry
 * @returns {number} Generation. Pass it to ``settleTeacherMutationFeel``.
 */
function armTeacherMutationFeel(kind, retry) {
  const generation = ++mutationGeneration;
  clearTeacherMutationTimers();
  mutationFeelKind = kind;
  mutationRetry = retry;
  mutationSettled = false;
  paintTeacherMutationFeel("ok");
  mutationPendingTimer = window.setTimeout(() => {
    mutationPendingTimer = 0;
    if (mutationSettled || generation !== mutationGeneration) return;
    paintTeacherMutationFeel("pending");
  }, RECONNECT_PENDING_MS);
  mutationFailTimer = window.setTimeout(() => {
    mutationFailTimer = 0;
    if (mutationSettled || generation !== mutationGeneration) return;
    paintTeacherMutationFeel("fail");
  }, RECONNECT_STUCK_MS);
  return generation;
}

/**
 * Hide the line after ACK, or leave fail + Retry when the write failed.
 * A stale generation does nothing, so an older flip cannot clear a newer push.
 * @param {number} generation Value returned by ``armTeacherMutationFeel``.
 * @param {boolean} ok
 */
function settleTeacherMutationFeel(generation, ok) {
  if (generation !== mutationGeneration) return;
  mutationSettled = true;
  clearTeacherMutationTimers();
  if (ok) {
    mutationRetry = null;
    paintTeacherMutationFeel("ok");
    return;
  }
  paintTeacherMutationFeel("fail");
}

/**
 * User Retry for a failed push, flip, or Artifact open.
 * Ignored while that write is still in flight.
 */
function retryTeacherMutation() {
  if (pageFlipInFlight || mediaPushInFlight || artifactMintInFlight) return;
  const retry = mutationRetry;
  mutationRetry = null;
  paintTeacherMutationFeel("ok");
  if (typeof retry === "function") retry();
}

$("live-mutation-retry")?.addEventListener("click", () => {
  retryTeacherMutation();
});

/**
 * Step one named lesson page forward or back using the merged page list.
 * One flip is in flight. Further Prev/Next clicks wait for that ACK.
 * The painted page stays until the response; a failure does not wipe ClassList.
 * @param {number} delta
 */
function advanceLivePage(delta) {
  if (pageFlipInFlight) return;
  if (setupPhase && Number(delta) > 0) {
    confirmReplaceSaved()
      .then((ok) => {
        if (!ok) return;
        applyValidateDateChoice().catch((err) => showError("#ap-overlay-error", err));
      })
      .catch((err) => showError("#ap-overlay-error", err));
    return;
  }
  const pages = liveLessonPages();
  const index = currentLivePageIndex();
  /** @type {Record<string, unknown>} */
  if (index < 0) return;
  const nextIndex = Math.max(0, Math.min(pages.length - 1, index + Number(delta)));
  const page = pages[nextIndex];
  if (!page || nextIndex === index) return;
  const body = { page_number: Number(page.page_number) || nextIndex + 1 };
  pageFlipInFlight = true;
  paintStageRail();
  const generation = armTeacherMutationFeel("flip", () => {
    advanceLivePage(delta);
  });
  patchTeacherState(body, { flip: true })
    .then(() => {
      adoptSlideIndexForPage(body.page_number);
      settleTeacherMutationFeel(generation, true);
    })
    .catch(() => {
      settleTeacherMutationFeel(generation, false);
    })
    .finally(() => {
      pageFlipInFlight = false;
      paintStageRail();
    });
}

/**
 * Pull merged lesson-deck metadata (seed + bank imports) for the active module/slot.
 *
 * The epoch is captured when the GET starts. A later teacher write bumps
 * ``teacherDeckEpoch``, and this response is dropped so a slow first fetch
 * cannot wipe the question that landed second.
 *
 * @returns {Promise<boolean>} True when the response was applied.
 */
async function refreshLessonDeckMetadata() {
  const module = String(teacherState.live_module || "M1").toUpperCase();
  const slot = String(teacherState.live_slot || "C1").toUpperCase();
  if (!classId) return false;
  const epochAtFetch = teacherDeckEpoch;
  const payload = await api(
    `/api/staff/class/${classId}/live-lessons/${module}/${slot}/deck?fresh=1`
  );
  if (!staffPollMayApplyDeck(epochAtFetch, teacherDeckEpoch)) return false;
  if (payload?.live_metadata) {
    lastLiveMetadata = payload.live_metadata;
    return true;
  }
  return false;
}

/**
 * Apply import-mc API payload to local deck/lifecycle caches.
 * @param {any} payload
 */
function applyLiveMcImportPayload(payload) {
  if (payload?.live_metadata) {
    lastLiveMetadata = payload.live_metadata;
  }
  if (Array.isArray(payload?.live_items)) {
    adoptLiveItemsSnapshot(payload.live_items);
  }
  if (Array.isArray(payload?.question_cards)) {
    lastQuestionCards = questionCardsFromMetadata(payload.question_cards);
  }
}

/**
 * Keep a just-imported bank item on the local deck when the snapshot's
 * question list has not caught the placement row yet.
 * @param {any} payload
 * @returns {void}
 */
function absorbImportedPlacement(payload) {
  const placementItem = payload?.placement?.item;
  if (!placementItem || typeof placementItem !== "object") return;
  const meta = lastLiveMetadata && typeof lastLiveMetadata === "object"
    ? { ...lastLiveMetadata }
    : { questions: [], items: [] };
  const questions = Array.isArray(meta.questions) ? [...meta.questions] : [];
  const items = Array.isArray(meta.items) ? [...meta.items] : [];
  const token = String(placementItem.id || payload.placement?.item_id || "").trim();
  if (!token || questions.some((row) => String(row?.id || "") === token)) return;
  questions.push({ ...placementItem, id: token, item_type: "question" });
  items.push({ ...placementItem, id: token, item_type: "question" });
  meta.questions = questions;
  meta.items = items;
  lastLiveMetadata = meta;
}

/**
 * Whether this staff /state should arm the pending Reconnecting strip.
 *
 * Teacher clicks pass ``quiet: true`` and stay silent for that poll.
 * Interval polls and news-wire polls omit ``quiet`` and still arm the
 * strip after 800ms.
 *
 * @param {{quiet?: boolean}} [opts]
 * @returns {boolean}
 */
function staffPollShowsPendingStrip(opts) {
  return !opts?.quiet;
}

/**
 * Quiet only when this request and every request already waiting are quiet.
 *
 * A later quiet write must not silence a loud forced poll or a news tick
 * that is already in the one queue slot. An empty queue keeps this
 * request's own flag, so a quiet light poll can still carry quiet onto
 * its full follow-up.
 *
 * @param {{quiet?: boolean}} [opts]
 * @param {{quiet?: boolean}|null|undefined} [queued]
 * @returns {boolean}
 */
function staffPollQueueIsQuiet(opts, queued) {
  if (!opts?.quiet) return false;
  if (!queued) return true;
  return Boolean(queued.quiet);
}

/**
 * True when a tick that found a poll already in flight should arm the strip.
 *
 * Interval ticks are dropped and news ticks only queue. Either one must
 * start the ~800ms Reconnecting timer, or a quiet poll that is hung on a
 * down server hides the outage until the 15s abort. A quiet coalesced
 * write stays silent.
 *
 * @param {{quiet?: boolean, fromNews?: boolean, force?: boolean, full?: boolean, retryGesture?: boolean}} [opts]
 * @returns {boolean}
 */
function staffPollCoalesceArmsStrip(opts) {
  if (opts?.quiet) return false;
  if (opts?.retryGesture) return false;
  if (opts?.fromNews) return true;
  return !opts?.force && !opts?.full;
}

/**
 * True when a /state body may replace the deck painted by a teacher write.
 *
 * The epoch is captured when the poll starts. A playlist write that lands
 * while the request is out bumps the epoch, and that older body is ignored
 * for deck fields only. Attendees and other live fields still apply.
 *
 * @param {number} epochAtFetch
 * @param {number} epochNow
 * @returns {boolean}
 */
function staffPollMayApplyDeck(epochAtFetch, epochNow) {
  return epochAtFetch === epochNow;
}

/**
 * Ask for a full teacher /state without blocking the panel.
 *
 * ``quiet`` keeps the pending Reconnecting strip down. This is the staff
 * session poll only. It does not request student /state and does not
 * reload any student tab.
 *
 * @returns {void}
 */
function scheduleQuietTeacherPoll() {
  teacherDeckEpoch += 1;
  staffStateNeedsFull = true;
  const sessionId = liveSessionId || readLiveSessionId();
  if (!sessionId) return;
  void pollLiveSessionAttendees({ full: true, force: true, quiet: true });
}

/**
 * Paint a playlist write from its ``playlist_staff_snapshot`` body.
 * Skips the forced teacher ``/state`` when the deck is already in the response.
 * @param {any} payload
 * @returns {boolean}
 */
function applyPlaylistWriteResponse(payload) {
  if (!payload || typeof payload !== "object" || !payload.live_metadata) return false;
  applyLiveMcImportPayload(payload);
  paintLiveQuestionCards();
  paintQuestionArtifact();
  return true;
}

/**
 * Follow a playlist write with a deck refresh and a teacher poll.
 *
 * The content panel is already painted from the write response. When that
 * response includes ``live_metadata``, the deck GET is skipped (it would
 * rebuild the same deck and run the rank-bank check). Otherwise the deck
 * GET runs in the background and repaints when it returns. The teacher
 * poll is always background and quiet.
 *
 * @param {any} payload
 * @returns {void}
 */
function settleTeacherDeckFollowUp(payload) {
  if (applyPlaylistWriteResponse(payload)) return;
  scheduleQuietTeacherPoll();
  if (!payload?.live_metadata) {
    void refreshLessonDeckMetadata()
      .then((applied) => {
        if (!applied) return;
        paintLiveQuestionCards();
        paintQuestionArtifact();
      })
      .catch(() => {});
  }
}

/**
 * POST one module-bank MC import and paint the content panel at once.
 * @param {Record<string, unknown>} item
 */
async function importLiveMcFromBank(item) {
  const module = String(teacherState.live_module || "M1").toUpperCase();
  const slot = String(teacherState.live_slot || "C1").toUpperCase();
  const questionId = Number(item.question_id || 0);
  if (!classId || !questionId) {
    throw new Error("Choose a question to import.");
  }
  const payload = await api(
    `/api/staff/class/${classId}/live-lessons/${module}/${slot}/import-mc`,
    {
      method: "POST",
      body: JSON.stringify({
        question_id: questionId,
        page_number: currentLivePageNumber(),
        stage: String(teacherState.stage || "round"),
      }),
    }
  );
  applyLiveMcImportPayload(payload);
  absorbImportedPlacement(payload);
  paintLiveQuestionCards();
  paintQuestionArtifact();
  settleTeacherDeckFollowUp(payload);
}

/**
 * MCK-161 INFO-2: plain prompt text (no server HTML) as card HTML. A blank
 * line, like a Contest Question's stem / task break, keeps its paragraphs
 * (``white-space: pre-line`` on ``.is-paragraphs``); one-paragraph text
 * renders exactly as before.
 * @param {unknown} raw
 * @returns {string}
 */
function plainPromptHtml(raw) {
  const text = String(raw ?? "").trim();
  const html = formatQuestionHtml(text);
  return /\n\s*\n/.test(text)
    ? `<span class="live-question-html is-paragraphs">${html}</span>`
    : html;
}

/**
 * MCK-79: import picked Contest Questions (any module) onto the current page.
 * Uses the deck's Add New path server-side (one all-or-nothing batch), then
 * paints from that response. Deck refresh and the teacher poll stay in the background.
 * @param {Array<{question_id: number, module: string}>} picks
 * @returns {Promise<number>} Imported count.
 */
async function importLiveContentQuestions(picks) {
  const module = String(teacherState.live_module || "M1").toUpperCase();
  const slot = String(teacherState.live_slot || "C1").toUpperCase();
  if (!classId || !Array.isArray(picks) || !picks.length) {
    throw new Error("Pick at least one Contest Question.");
  }
  const payload = await api(
    `/api/staff/class/${classId}/live-lessons/${module}/${slot}/import-contest-questions`,
    {
      method: "POST",
      body: JSON.stringify({
        picks,
        page_number: currentLivePageNumber(),
        stage: String(teacherState.stage || "round"),
      }),
    }
  );
  applyLiveMcImportPayload(payload);
  paintLiveQuestionCards();
  paintQuestionArtifact();
  settleTeacherDeckFollowUp(payload);
  return Number(payload?.imported) || picks.length;
}

/**
 * MCK-79: after a failed Contest Questions batch, reload the deck so the
 * cards and on-deck marks match the server (the batch is rolled back).
 * @returns {Promise<void>}
 */
async function refreshLiveDeckAfterContentImportError() {
  try {
    await refreshLessonDeckMetadata();
  } catch {
    /* keep the current cards */
  }
  paintLiveQuestionCards();
  paintQuestionArtifact();
}

/**
 * Open the shared module-bank picker in import mode for the active lesson.
 */
function openLiveMcImportPicker() {
  if (!classId) return;
  refreshLessonDeckMetadata()
    .catch(() => {})
    .finally(() => {
      import("/static/bank_mc_picker.js")
        .then(({ openBankMcPicker }) =>
          openBankMcPicker({
            classId,
            moduleNumber: String(teacherState.live_module || "M1").toUpperCase(),
            mode: "import",
            onSelect: (item) => importLiveMcFromBank(item),
            contentQuestions: {
              load: (module) =>
                api(
                  `/api/staff/class/${classId}/live-lessons/contest-questions?module=${encodeURIComponent(
                    String(module || "")
                  )}`
                ),
              currentModule: String(teacherState.live_module || "M1").toUpperCase(),
              onDeckIds: () =>
                metadataMatchesCurrentPack() && Array.isArray(lastLiveMetadata?.questions)
                  ? lastLiveMetadata.questions
                  : [],
              onImport: (picks) => importLiveContentQuestions(picks),
              onError: () => refreshLiveDeckAfterContentImportError(),
            },
          })
        )
        .catch((err) => showError("#ap-overlay-error", err));
    });
}

/**
 * Build HTML options for moving a question onto any current deck page.
 * Option values are 1-based rail indexes into ``liveLessonPages()``.
 * The current page is included and selected so staff see the full list.
 * @param {number} currentPageIndex
 * @returns {string}
 */
function playlistMovePageOptions(currentPageIndex) {
  const pages = liveLessonPages();
  return pages
    .map((page, index) => {
      const pageIndex = index + 1;
      const name = String(page.name || page.stage || `Page ${pageIndex}`);
      const current = pageIndex === Number(currentPageIndex);
      const selected = current ? " selected" : "";
      return `<option value="${pageIndex}"${selected}>${escapeHtml(
        `${pageIndex}. ${name}`
      )}</option>`;
    })
    .join("");
}

/**
 * Pull a fresh question-card snapshot from the active live session.
 */
async function refreshLiveQuestionCards() {
  const id = liveSessionId || readLiveSessionId();
  if (!id) return;
  try {
    const snapshot = await api(`/api/live-sessions/${id}/state`);
    if (snapshot?.error === "state unavailable" || isLiveStateBusy(snapshot)) {
      staffReconnectNextCause = staffReconnectCause(null, { busy: true });
      setLiveReconnectBanner(true);
      noteStaffPollBusy();
      return;
    }
    if (snapshot?.live_metadata) {
      lastLiveMetadata = snapshot.live_metadata;
    }
    if (Array.isArray(snapshot?.live_items)) {
      adoptLiveItemsSnapshot(snapshot.live_items);
    }
    if (Array.isArray(snapshot?.question_cards)) {
      lastQuestionCards = questionCardsFromMetadata(snapshot.question_cards);
    }
    if (Array.isArray(snapshot?.active_questions)) {
      lastActiveQuestions = snapshot.active_questions;
    }
    paintLiveQuestionCards();
    setLiveReconnectBanner(false);
  } catch (err) {
    staffReconnectNextCause = staffReconnectCause(err, {});
    setLiveReconnectBanner(true);
    noteStaffPollBusy();
  }
}

/**
 * MCK-443: ids removed via (Re)move this page load. The merged deck wins
 * when it lists one again (re-import or re-copy).
 * @type {Set<string>}
 */
const removedDeckItemIds = new Set();

/**
 * Build staff cards from merged deck metadata so dest-page items survive
 * a current-page-only ``/state`` snapshot after a move.
 * @param {any[]} [serverCards]
 * @returns {any[]}
 */
function questionCardsFromMetadata(serverCards) {
  const metaQs =
    metadataMatchesCurrentPack() && Array.isArray(lastLiveMetadata?.questions)
      ? lastLiveMetadata.questions
      : [];
  // MCK-443: live/previous cards must not repaint a just-removed question.
  const incoming = withoutRemovedCards(
    Array.isArray(serverCards) ? serverCards : [],
    removedDeckItemIds,
    metaQs
      .filter((q) => q && !q.removed && !q.hidden)
      .map((q) => String(q.id || q.item_id || ""))
  );
  if (!metaQs.length) return incoming;
  const byId = new Map();
  for (const question of metaQs) {
    if (!question || typeof question !== "object") continue;
    if (question.removed || question.hidden) continue;
    const kind = String(question.item_type || question.kind || question.type || "question")
      .trim()
      .toLowerCase();
    if (kind in { media: 1, whiteboard: 1, slides: 1 }) continue;
    const token = String(question.id || question.item_id || "").trim();
    if (!token) continue;
    const server = incoming.find((row) => {
      const candidate = String(row?.id || row?.item_id || "").trim();
      return candidate === token || liveItemAlias(candidate) === liveItemAlias(token);
    });
    byId.set(token, {
      ...question,
      ...(server || {}),
      id: token,
      item_id: token,
      stage: question.stage || server?.stage,
      page_number: question.page_number ?? server?.page_number,
      text: question.text || question.prompt || server?.text,
      options: question.options || server?.options || [],
      ...teacherFieldsFrom(server),
    });
  }
  for (const card of incoming) {
    const token = String(card?.id || card?.item_id || "").trim();
    if (!token) continue;
    const alias = liveItemAlias(token);
    const already = [...byId.keys()].some(
      (key) => key === token || liveItemAlias(key) === alias
    );
    if (!already) byId.set(token, card);
  }
  return [...byId.values()];
}

/**
 * Apply an immediate local card list change while the server snapshot catches up.
 * @param {string} itemId
 * @param {"remove"|"move"} mode
 */
function applyLocalPlaylistCardChange(itemId, mode = "move") {
  const token = String(itemId || "").trim();
  if (!token) return;
  if (mode === "remove") removedDeckItemIds.add(token);
  const alias = liveItemAlias(token);
  lastQuestionCards = (Array.isArray(lastQuestionCards) ? lastQuestionCards : []).filter(
    (row) => {
      const candidate = String(row?.id || row?.item_id || "");
      return candidate !== token && liveItemAlias(candidate) !== alias;
    }
  );
}

/**
 * PATCH one playlist item remove/move and refresh teacher question cards.
 * @param {string} itemId
 * @param {{action?: string, targetPageIndex?: number}} payload
 */
async function relocatePlaylistItem(itemId, payload) {
  const module = String(teacherState.live_module || "M1").toUpperCase();
  const slot = String(teacherState.live_slot || "C1").toUpperCase();
  const token = String(itemId || "").trim();
  if (!classId) throw new Error("Class is not loaded.");
  if (!token) throw new Error("Question id is missing.");
  const result = await api(
    `/api/staff/class/${classId}/live-lessons/${module}/${slot}/playlist-item`,
    {
      method: "POST",
      body: JSON.stringify({
        item_id: token,
        action: payload.action,
        target_page_index: payload.targetPageIndex,
      }),
    }
  );
  applyLiveMcImportPayload(result);
  if (payload.action === "remove") {
    // MCK-443: a removed card must leave the panel now, not on refresh.
    applyLocalPlaylistCardChange(token, "remove");
  } else if (!result?.live_metadata) {
    applyLocalPlaylistCardChange(token);
  }
  lastQuestionCards = questionCardsFromMetadata(
    Array.isArray(result?.question_cards) ? result.question_cards : lastQuestionCards
  );
  paintLiveQuestionCards();
  paintQuestionArtifact();
  settleTeacherDeckFollowUp(result);
}

/** @type {{ itemId: string, label: string }} */
let pendingRelocate = { itemId: "", label: "" };

/**
 * Return the display label for one destination page index.
 * @param {number} pageIndex
 * @returns {string}
 */
function playlistPageLabel(pageIndex) {
  const pages = liveLessonPages();
  const page = pages[Number(pageIndex) - 1];
  const name = page
    ? String(page.name || page.stage || `Page ${pageIndex}`)
    : `Page ${pageIndex}`;
  return `${pageIndex}. ${name}`;
}

/**
 * True when the item is a built-in engine ride (waiting-room, spark, Meet, challenge).
 * Used for badges and labels; does not block (Re)move.
 * @param {string} itemId
 * @returns {boolean}
 */
function isEngineRideItemId(itemId) {
  const token = String(itemId || "").trim().toLowerCase().replace(/-/g, "_");
  return (
    token === "minds_on" ||
    token === "teams_spark" ||
    token === "meet_team" ||
    token === "team_challenge"
  );
}

/**
 * Open the shared move/remove confirmation dialog for one playlist item.
 * Every question — bank, seed, or engine ride — gets the same rail page list.
 * @param {string} itemId
 * @param {string} label
 */
function openRelocateDialog(itemId, label) {
  const token = String(itemId || "").trim();
  if (!token) return;
  pendingRelocate = { itemId: token, label: String(label || "This question").trim() };
  const dialog = $("live-relocate-dialog");
  const preview = $("live-relocate-preview");
  const select = $("live-relocate-page");
  const err = $("live-relocate-error");
  if (err instanceof HTMLElement) {
    err.hidden = true;
    err.textContent = "";
  }
  if (preview instanceof HTMLElement) {
    preview.textContent = pendingRelocate.label;
  }
  if (select instanceof HTMLSelectElement) {
    select.innerHTML = playlistMovePageOptions(currentLivePageIndex() + 1);
    select.disabled = !select.options.length;
  }
  const moveBtn = $("live-relocate-move");
  if (moveBtn instanceof HTMLButtonElement) {
    moveBtn.disabled = !(
      select instanceof HTMLSelectElement && select.options.length
    );
  }
  const moveSection = select?.closest(".live-relocate-section");
  if (moveSection instanceof HTMLElement) moveSection.hidden = !select?.options?.length;
  if (dialog instanceof HTMLDialogElement) dialog.showModal();
}

/**
 * Close the shared move/remove dialog without applying a change.
 */
function closeRelocateDialog() {
  const dialog = $("live-relocate-dialog");
  if (dialog instanceof HTMLDialogElement && dialog.open) dialog.close();
  pendingRelocate = { itemId: "", label: "" };
}

/**
 * Resolve the playlist item id used by remove/move APIs for one card row.
 * @param {any} card
 * @param {any} [item]
 * @returns {string}
 */
function resolvePlaylistItemId(card, item) {
  const row = card && typeof card === "object" ? card : {};
  const payload = item && typeof item === "object" ? item : {};
  return String(
    payload.id ||
      payload.item_id ||
      row.item_id ||
      row.id ||
      row.prompt_ref ||
      row.placement_key ||
      ""
  ).trim();
}

/**
 * Compare playlist ids that differ only by hyphen vs underscore.
 * @param {unknown} raw
 * @returns {string}
 */
function liveItemAlias(raw) {
  const token = String(raw || "").trim();
  const peeled = token.replace(
    /^(?:join|teams|meet|round_3|round|play|summary):\d+:\d+:/i,
    ""
  );
  return peeled.toLowerCase().replace(/-/g, "_");
}

/**
 * Merge metadata, lifecycle, and server cards into one lesson-deck list.
 * @returns {any[]}
 */
function deckQuestionRows() {
  const lifecycleByItemId = new Map();
  for (const row of Array.isArray(lastLiveItems) ? lastLiveItems : []) {
    const token = String(row?.item_id || "").trim();
    if (!token) continue;
    lifecycleByItemId.set(token, row);
    lifecycleByItemId.set(liveItemAlias(token), row);
  }
  const serverCards = Array.isArray(lastQuestionCards) ? lastQuestionCards : [];
  const metadataQs =
    metadataMatchesCurrentPack() && Array.isArray(lastLiveMetadata?.questions)
      ? lastLiveMetadata.questions
      : [];
  const rows = [];
  const seen = new Set();

  function pushRow(base) {
    if (!base || typeof base !== "object") return;
    const item = base.item && typeof base.item === "object" ? base.item : base;
    const token = resolvePlaylistItemId(base, item);
    if (!token || seen.has(token)) return;
    seen.add(token);
    rows.push({
      ...base,
      id: token,
      item_id: token,
      item,
    });
  }

  for (const question of metadataQs) {
    if (!question || typeof question !== "object") continue;
    const kind = String(question.item_type || question.kind || question.type || "question")
      .trim()
      .toLowerCase();
    if (kind in { media: 1, whiteboard: 1, slides: 1 }) continue;
    if (question.removed || question.hidden) continue;
    const itemId = String(question.id || question.item_id || "").trim();
    const lifecycle =
      lifecycleByItemId.get(itemId) || lifecycleByItemId.get(liveItemAlias(itemId));
    const server = serverCards.find((row) => {
      const token = String(row.id || row.item_id || "").trim();
      return token === itemId || liveItemAlias(token) === liveItemAlias(itemId);
    });
    pushRow({
      ...(server || question),
      ...(lifecycle || {}),
      ...teacherFieldsFrom(lifecycle),
      item: {
        ...question,
        ...(lifecycle?.item || {}),
        ...(server?.item || {}),
        ...teacherFieldsFrom(server),
        ...teacherFieldsFrom(lifecycle),
        id: itemId,
        text:
          (server && (server.text || server.item?.text)) ||
          question.text ||
          question.prompt,
        options:
          (server && (server.options || server.item?.options)) ||
          question.options ||
          [],
      },
      live_item_id: lifecycle?.id || server?.live_item_id || null,
      stage: question.stage || lifecycle?.stage || server?.stage,
      page_number:
        question.page_number ?? lifecycle?.page_number ?? server?.page_number,
      order: question.order ?? server?.order ?? lifecycle?.order,
      text:
        (server && (server.text || server.item?.text)) ||
        question.text ||
        question.prompt,
      // MCK-163 LOW-1: lifecycle status wins after Publish, before reload.
      status: lifecycle?.status || (server || question).status || "inactive",
    });
  }

  for (const card of serverCards) {
    const token = String(card.id || card.item_id || "").trim();
    const lifecycle =
      lifecycleByItemId.get(token) || lifecycleByItemId.get(liveItemAlias(token));
    pushRow({
      ...card,
      item: card.item || card,
      status: lifecycle?.status || card.status || "inactive",
    });
  }
  const joinCard = joinPromptCardRow();
  if (joinCard) pushRow(joinCard);

  return rows.sort((left, right) => {
    const leftPage = Number(left.page_number || 0);
    const rightPage = Number(right.page_number || 0);
    if (leftPage !== rightPage) return leftPage - rightPage;
    return Number(left.order || 0) - Number(right.order || 0);
  });
}

/**
 * True when cached live_metadata belongs to the teacher's current module/slot.
 * @returns {boolean}
 */
function metadataMatchesCurrentPack() {
  const meta = lastLiveMetadata;
  if (!meta || typeof meta !== "object") return false;
  const slot = String(teacherState.live_slot || "C1").toUpperCase();
  const module = String(teacherState.live_module || "M1").toUpperCase();
  const metaSlot = String(meta.live_class || meta.slot || "").toUpperCase();
  const metaModule = String(meta.module || "").toUpperCase();
  if (metaSlot && metaSlot !== slot) return false;
  if (metaModule && metaModule !== module) return false;
  return true;
}

/**
 * Waiting-room prompt as a deck row on the Join page only.
 * @returns {any|null}
 */
function joinPromptCardRow() {
  if (isBlankOverlayLivePage()) return null;
  const page = Number(teacherState.page_number || 0);
  if (page > 1) return null;
  if (!page && String(teacherState.stage || "") !== "join") return null;
  const joinRow = lastJoinPrompt || lastActivePrompt;
  const action = joinRow && joinRow.payload;
  if (!action || !(action.prompt || action.question)) return null;
  const promptSlot = String(action.live_slot || "").toUpperCase();
  const currentSlot = String(teacherState.live_slot || "").toUpperCase();
  if (promptSlot && currentSlot && promptSlot !== currentSlot) return null;
  const token = String(action.item_id || action.pack || "minds_on").trim();
  if (!token) return null;
  const options = Array.isArray(action.choices) ? action.choices : [];
  return {
    id: token,
    item_id: token,
    stage: "join",
    page_number: 1,
    engine_ride: isEngineRideItemId(token),
    ride_label: "Waiting room",
    type: options.length ? "mc" : "open",
    text: String(action.prompt || action.question || "").trim(),
    options,
    item: {
      id: token,
      text: String(action.prompt || action.question || "").trim(),
      options,
      engine_ride: true,
      ride_label: "Waiting room",
    },
    prompt_id: Number(joinRow.id) || 0,
    status: joinRow.active ? "active" : "inactive",
  };
}

/**
 * Questions on the teacher's current lesson page (stored page_number, then stage).
 * Overlay pages still list items bound to that stored page_number.
 * @returns {any[]}
 */
function currentPageQuestionRows() {
  const pageIndex = currentLivePageNumber();
  const blankOverlay = isBlankOverlayLivePage();
  return deckQuestionRows().filter((card) => {
    const cardPage = Number(card.page_number || 0);
    if (pageIndex > 0 && cardPage > 0) return cardPage === pageIndex;
    if (blankOverlay) return false;
    if (Number(teacherState.page_number || 0) > 0) return false;
    return String(card.stage || "") === String(teacherState.stage || "");
  });
}

/**
 * True when a live question is open-ended numeric/text and not a Meet card.
 * @param {any} item
 * @param {any} card
 * @returns {boolean}
 */
/**
 * Render optional LaTeX under a staff question stem.
 * @param {any} item
 * @param {any} card
 * @returns {string}
 */
function liveQuestionEquationHtml(item, card) {
  const latex = String(
    item?.equation_latex || item?.equation || card?.equation_latex || card?.equation || ""
  ).trim();
  if (!latex) return "";
  const raw = latex.replace(/^\$+|\$+$/g, "").trim();
  return `<p class="live-question-equation"><span class="math-latex" data-latex="${escapeHtml(
    raw
  )}"></span></p>`;
}

function liveQuestionIsOpenEnded(item, card) {
  const id = String(item?.id || card?.item_id || card?.id || "")
    .toLowerCase()
    .replace(/_/g, "-");
  if (["meet-team", "meet-a", "meet-b", "meet-c"].includes(id)) return false;
  const type = String(item?.type || card?.type || "").toLowerCase();
  return (
    ["numeric", "text", "open", "share", "poll", "artifact"].includes(type) ||
    Boolean(item?.integer_only || card?.integer_only)
  );
}

/**
 * Teacher fields a deck snapshot must not replace with catalogue defaults.
 * @type {string[]}
 */
const TEACHER_ITEM_FIELDS = [
  "show_live_results",
  "publish_mode",
  "response_mode",
];

/**
 * Keep teacher settings from a server card when catalogue JSON is merged over it.
 * @param {any} row
 * @returns {Record<string, unknown>}
 */
function teacherFieldsFrom(row) {
  if (!row || typeof row !== "object") return {};
  /** @type {Record<string, unknown>} */
  const kept = {};
  for (const key of TEACHER_ITEM_FIELDS) {
    if (row[key] !== undefined && row[key] !== null) kept[key] = row[key];
  }
  return kept;
}

/**
 * Compare one held setting with the value a poll just returned.
 * @param {string} field
 * @param {unknown} held
 * @param {unknown} incoming
 * @returns {boolean}
 */
function teacherSettingMatches(field, held, incoming) {
  if (field === "show_live_results") {
    return Boolean(incoming) === Boolean(held);
  }
  return String(incoming || "") === String(held || "");
}

/**
 * Keep in-flight teacher settings when a poll snapshot is older than the click.
 * @param {any[]} items
 * @returns {any[]}
 */
/**
 * Lifecycle id and status per content surface, to spot a status change.
 * @returns {string}
 */
function surfaceStatusSignature() {
  return ["media", "canvas", "slides"]
    .map((surface) => {
      const item = lifecycleItemForSurface(surface);
      return `${Number(item?.id) || 0}:${String(item?.status || "")}`;
    })
    .join("|");
}

/**
 * Adopt a ``live_items`` snapshot from /state (poll, wire follow-up, or
 * repaint). MCK-181: when a surface's status moved (another teacher tab
 * reopened or closed the whiteboard), repaint Active/Closed and the
 * Reopen control now, not on the next Whiteboard tab click.
 * @param {any[]} items
 */
function adoptLiveItemsSnapshot(items) {
  const before = surfaceStatusSignature();
  lastLiveItems = absorbSaveToCardSnapshot(items);
  if (surfaceStatusSignature() !== before) paintSurfacePublishing();
}

/**
 * MCK-514: questions this tab closed, with the time the Close landed. A
 * /state that left before the Close answered still says ``active``; it
 * must not paint Close back onto the card for a moment.
 * @type {Map<number, number>}
 */
const closedHereAt = new Map();
const CLOSED_HERE_HOLD_MS = 20000;

/**
 * Keep a just-closed question closed against an older /state snapshot.
 * @param {any} row Lifecycle row from /state.
 * @param {number} [now]
 * @returns {any}
 */
function keepClosedHere(row, now = Date.now()) {
  const id = Number(row?.id) || 0;
  const at = closedHereAt.get(id);
  if (!at) return row;
  const status = String(row?.status || "");
  if (status !== "active" || now - at > CLOSED_HERE_HOLD_MS) {
    closedHereAt.delete(id);
    return row;
  }
  return { ...row, status: "closed" };
}

function absorbSaveToCardSnapshot(items) {
  const rows = Array.isArray(items) ? items : [];
  return rows.map((raw) => {
    const row = keepClosedHere(raw);
    const id = Number(row?.id) || 0;
    if (!id) return row;
    const next = { ...row };
    for (const field of TEACHER_ITEM_FIELDS) {
      const key = `${id}:${field}`;
      if (!teacherSettingHold.has(key)) continue;
      const held = teacherSettingHold.get(key);
      if (teacherSettingMatches(field, held, row?.[field])) {
        teacherSettingHold.delete(key);
      } else {
        next[field] = held;
      }
    }
    return next;
  });
}

/**
 * Individual/Group pick shown on one question card.
 * A teacher click wins over the stored/catalogue mode until Publish. Live
 * and closed cards show what they ran as.
 * @param {number} liveItemId
 * @param {any} card Merged lifecycle + deck row.
 * @param {string} status
 * @param {"submit"|"consensus"|"shared"|null} style
 * @returns {"individual"|"group"}
 */
function questionGroupPick(liveItemId, card, status, style) {
  const key = `q:${Number(liveItemId)}`;
  const id = Number(liveItemId) || 0;
  const held = id ? teacherSettingHold.get(`${id}:response_mode`) : undefined;
  const stored = String(held || card?.response_mode || "");
  const storedGroup = isGroupModeToken(stored) ? "group" : "individual";
  if (status === "active" || status === "closed") {
    groupModeIntent.delete(key);
    return storedGroup;
  }
  const pick = groupModeIntent.get(key);
  if (pick === "group" || pick === "individual") return pick;
  // D2 (open for Shawn): spec default is Individual for rank too. The
  // flag restores the old "rank defaults to Group when teams exist".
  if (
    RANK_DEFAULTS_TO_GROUP &&
    style === "submit" &&
    String(card?.type || card?.item?.type || "").toLowerCase() === "rank" &&
    teacherState.groups_configured &&
    storedGroup === "individual"
  ) {
    return "group";
  }
  return storedGroup;
}

/**
 * True for a keyed multiple-choice card. Numeric and open stays off this path.
 * @param {any} item
 * @param {any} card
 * @returns {boolean}
 */
function liveQuestionIsMultipleChoice(item, card) {
  if (liveQuestionIsOpenEnded(item, card)) return false;
  const type = String(item?.type || card?.type || "").toLowerCase();
  return type === "mc";
}

/**
 * True for a rank card. Group submission uses the same switch as MC.
 * @param {any} item
 * @param {any} card
 * @returns {boolean}
 */
function liveQuestionIsRank(item, card) {
  const type = String(item?.type || card?.type || item?.kind || "").toLowerCase();
  return type === "rank";
}

/**
 * MCK-618: a Formative board (Show Your Work with points and approved feedback).
 * @param {any} item
 * @param {any} [card]
 * @returns {boolean}
 */
function liveQuestionIsFormative(item, card) {
  const payload = item?.payload && typeof item.payload === "object" ? item.payload : {};
  const nested = item?.item && typeof item.item === "object" ? item.item : {};
  return Boolean(item?.formative_item || card?.formative_item || payload.formative_item || nested.formative_item);
}

/**
 * Fixed-width type label on a teacher question row.
 * @param {any} item
 * @param {any} card
 * @returns {"MC"|"Numeric"|"Poll"|"Show Your Work"|"Formative"|"Rank"|""}
 */
function liveQuestionTypeLabel(item, card) {
  const answerWith = String(item?.answer_with || card?.answer_with || "").toLowerCase();
  const type = String(item?.type || card?.type || "").toLowerCase();
  if (liveQuestionIsFormative(item, card)) return "Formative";
  if (
    answerWith === "board" ||
    answerWith === "both" ||
    type === "whiteboard" ||
    type === "team_draw" ||
    type === "show_your_work" ||
    type === "draw"
  ) {
    return "Show Your Work";
  }
  if (liveQuestionIsRank(item, card)) return "Rank";
  if (liveQuestionIsMultipleChoice(item, card) || type === "mc") return "MC";
  if (type === "numeric" || Boolean(item?.integer_only || card?.integer_only)) {
    return "Numeric";
  }
  if (type === "poll") return "Poll";
  return "";
}

/**
 * Votable pill for a Poll or Show Your Work row. Other types stay blank.
 * @param {any} item
 * @param {any} [card]
 * @returns {string}
 */
function liveVotablePill(item, card) {
  const payload = item?.payload && typeof item.payload === "object" ? item.payload : {};
  const on = Boolean(item?.votable || card?.votable || payload.votable);
  if (!on) return "";
  const label = liveQuestionTypeLabel(item, card);
  if (label !== "Poll" && label !== "Show Your Work") return "";
  return `<span class="live-votable-pill">Votable ✓</span>`;
}

/** @type {Map<number, {seq: number, rows: any[], at: number}>} */
const rankDisplayHold = new Map();

/**
 * Keep class-order rows still for about a second after a rank change.
 * Reduced motion swaps immediately. Points on a held row still refresh.
 * @param {number} liveItemId
 * @param {any[]} rows
 * @param {number} seq
 * @returns {any[]}
 */
function heldRankRows(liveItemId, rows, seq) {
  const next = Array.isArray(rows) ? rows : [];
  const reduce =
    typeof window.matchMedia === "function" &&
    window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  const prev = rankDisplayHold.get(liveItemId);
  const now = Date.now();
  if (!prev || reduce || prev.seq === seq) {
    rankDisplayHold.set(liveItemId, { seq, rows: next, at: prev?.at || now });
    return next;
  }
  if (now - prev.at < 1000) {
    const byId = new Map(next.map((row) => [String(row.option_id || ""), row]));
    return prev.rows.map((row) => byId.get(String(row.option_id || "")) || row);
  }
  rankDisplayHold.set(liveItemId, { seq, rows: next, at: now });
  return next;
}

/**
 * MCK-154 S1: teacher rank results as one vertical stack.
 *
 * One status line, then one row per option in class order with the score
 * bar and one narrow column per group (that group's place). Individual
 * mode has no group columns. Labels and the count print once.
 * @param {any} rank
 * @param {number} liveItemId
 * @param {any[]} [submitterLog] Group submitter log; "last: name" goes in
 *   the group column header ``title``.
 * @returns {string}
 */
function rankCollateHtml(rank, liveItemId, submitterLog) {
  if (!rank || typeof rank !== "object") return "";
  const rawRows = Array.isArray(rank.class_order) ? rank.class_order : [];
  const rows = heldRankRows(
    liveItemId,
    rawRows,
    Number(rank.seq ?? rank.response_seq) || 0
  );
  const mask = questionsMaskStudentDetail();
  const lastByTeam = mask
    ? new Map()
    : new Map(
        (Array.isArray(submitterLog) ? submitterLog : [])
          .filter((row) => row && String(row.last_submitter || "").trim())
          .map((row) => [Number(row.team_id) || 0, String(row.last_submitter || "").trim()])
      );
  let rankView = rank;
  if (mask && Array.isArray(rank?.teams)) {
    rankView = {
      ...rank,
      teams: rank.teams.map((team, index) => ({
        ...team,
        team_name: maskedGroupLabel(index, team.team_name),
      })),
    };
  }
  const stack = rankStackHtml(rankView, { audience: "teacher", rows, lastByTeam });
  return `<div class="rank-collate" data-rank-seq="${Number(rank.seq) || 0}">${stack}</div>`;
}

/**
 * Teacher status is waiting or a check. Answers stay off until reveal.
 * SubmitterLog is the last name and a soft relative time, staff-only.
 * @param {any} result
 * @param {boolean} revealed
 * @param {number} [liveItemId]
 * @returns {string}
 */
function groupSubmitTeacherHtml(result, revealed, liveItemId) {
  const hostId = groupResultsHostId(result, liveItemId);
  const seq = escapeHtml(String(result?.group_response_seq || ""));
  const open = `<div class="group-submit-teacher" data-group-results="${hostId}" data-group-seq="${seq}">`;
  const drawMode =
    String(result?.response_mode || "") === "team_draw" || Boolean(result?.draw);
  if (drawMode) {
    if (!(featureOn("team_draw") || featureOn("group_draw"))) return "";
    return `${open}${teamDrawStatusBoardHtml(result)}</div>`;
  }
  if (result?.rank) {
    // MCK-274: open team rank is the compact stack. rankRaceTeacherHtml
    // is empty until Close, then Score teams when the reveal is skipped.
    const itemId = Number(result?.item?.id) || hostId;
    const race = rankRaceTeacherHtml(result, revealed, itemId);
    if (race) return `${open}${race}</div>`;
    const notice = fullOrderHtml(result?.full_order);
    // MCK-154 S1: no submitter-log list under the stack. "last: name"
    // moved into each group column header title (and Responses).
    const log = Array.isArray(result?.submitter_log) ? result.submitter_log : [];
    // MCK-155 take-turns rows sit above the #226 stack; the stack carries
    // the submitter names, so no separate list goes under it.
    // MCK-185 / MCK-219: "Score teams" on the question card after Close
    // (hand-scored ranks skip the teacher reveal); full-order under stack.
    const scoreBtn =
      revealed && rankScoreReady(result?.race?.results, itemId)
        ? `<p class="race-score-again">${scoreTeamsButtonHtml(itemId)}</p>`
        : "";
    const rankHtml = `${rankRaceEnterHtml(result, itemId)}${scoreBtn}${rankTurnsTeacherHtml(result, itemId)}${rankCollateHtml(
      result.rank,
      Number(result?.item?.id) || hostId,
      log
    )}${notice}`;
    return `${open}${rankHtml}</div>`;
  }
  const reveal = revealed && Array.isArray(result?.reveal) ? result.reveal : [];
  const mask = questionsMaskStudentDetail();
  const revealHtml =
    !mask && reveal.length
      ? `<table class="group-reveal-board">
        <caption>Group answers</caption>
        <thead><tr><th>Group</th><th>Answer</th></tr></thead>
        <tbody>${reveal
          .map((row, index) => {
            const missed = Boolean(row.missed);
            return `<tr class="${missed ? "is-missed" : ""}">
              <th>${escapeHtml(maskedGroupLabel(index, row.team_name))}</th>
              <td>${missed ? "" : `${escapeHtml(row.answer || "")} ${answerMarkHtml(row.correct)}`}</td>
            </tr>`;
          })
          .join("")}</tbody>
      </table>`
      : "";
  return `${open}${groupCorrectSummaryHtml(result)}${groupStatusBoardHtml(result, liveItemId)}${revealHtml}</div>`;
}

/**
 * Pull teacher graph toggles out of a results graph.
 *
 * The bars stay in the card body. Option order and Show answer move to
 * the question footer so they share one row with the other actions.
 *
 * @param {string} html Graph or other card HTML.
 * @returns {{graph: string, controls: string}}
 */
function splitMcResultsControls(html) {
  const text = String(html || "");
  const open = '<div class="mc-results-controls">';
  const start = text.indexOf(open);
  if (start < 0) return { graph: text, controls: "" };
  let depth = 0;
  let i = start;
  while (i < text.length) {
    const nextOpen = text.indexOf("<div", i);
    const nextClose = text.indexOf("</div>", i);
    if (nextClose < 0) break;
    if (nextOpen >= 0 && nextOpen < nextClose) {
      depth += 1;
      i = nextOpen + 4;
      continue;
    }
    depth -= 1;
    const closeEnd = nextClose + "</div>".length;
    if (depth === 0) {
      return {
        graph: `${text.slice(0, start)}${text.slice(closeEnd)}`,
        controls: text.slice(start, closeEnd),
      };
    }
    i = closeEnd;
  }
  return { graph: text, controls: "" };
}

/**
 * One bottom row of actions on the teacher question card.
 *
 * Graph cards put Option order, Most picked, and Show answer on the
 * left. Responses & points, Minimize while the question is open,
 * Close (Publish before the question is open), and (Re)move sit on
 * the right. Students work stays above that row. Live results stay
 * on; the card has no visibility checkbox.
 *
 * @param {{
 *   liveItemId: number,
 *   card?: any,
 *   status: string,
 *   groupSetupHtml?: string,
 *   groupOptsHtml?: string,
 *   publishHtml: string,
 *   revealHtml: string,
 *   pointsHtml: string,
 *   minimizeHtml?: string,
 *   closeHtml: string,
 *   closedCopy: string,
 *   relocateHtml?: string,
 *   graphControlsHtml?: string,
 * }} parts
 * @returns {string} Strip HTML, or "" when the row has no lifecycle id.
 */
function liveQuestionControlStrip(parts) {
  const liveItemId = Number(parts?.liveItemId) || 0;
  if (!liveItemId) return "";
  const status = String(parts.status || "inactive").toLowerCase();
  const closed = status === "closed";
  const active = status === "active";
  const groupSetup = parts.groupSetupHtml || "";
  const groupOpts = parts.groupOptsHtml || "";
  const publishBlock = String(parts.publishHtml || "");
  const confirming = !active && !closed && publishBlock.includes("data-group-confirm");
  const graphControls = parts.graphControlsHtml || "";
  const points = parts.pointsHtml || "";
  const reveal = active ? parts.revealHtml || "" : "";
  const minimize = closed ? parts.minimizeHtml || "" : "";
  const closeOrPublish = active ? parts.closeHtml || "" : confirming ? "" : closed ? "" : publishBlock;
  const closedLabel = closed ? parts.closedCopy || "" : "";
  const relocate = parts.relocateHtml || "";
  const actions = `${points}${reveal}${minimize}${closeOrPublish}${closedLabel}${relocate}`;
  const above = `${groupSetup}${groupOpts}${confirming ? publishBlock : ""}`;
  const row =
    graphControls || actions
      ? `<div class="live-q-footer" data-live-q-footer="1">${graphControls}<div class="live-q-footer-actions">${actions}</div></div>`
      : "";
  if (!above && !row) return "";
  return `<div class="live-q-strip" data-live-q-strip="1">${above}${row}</div>`;
}

/**
 * MCK-154 S2: true while a question added during this live class waits
 * for Publish. Teacher-only; the server strips the marker for students.
 */
function liveQuestionAddedThisClass(item, card, status) {
  const runKey = String(liveRunKey || root?.dataset.liveRunKey || "").trim();
  const addedIn = String(
    item?.added_live_run_key ?? card?.added_live_run_key ?? ""
  ).trim();
  return Boolean(runKey) && addedIn === runKey && status === "inactive";
}

/**
 * Render every question associated with the current stage as a vertical card.
 */
function paintLiveQuestionCards() {
  const host = $("live-question-list");
  if (!host) return;
  const lifecycleById = new Map(
    lastLiveItems.map((row) => [Number(row.id), row])
  );
  const lifecycleByItemId = new Map();
  for (const row of lastLiveItems) {
    const token = String(row?.item_id || "").trim();
    if (!token) continue;
    lifecycleByItemId.set(token, row);
    lifecycleByItemId.set(liveItemAlias(token), row);
  }
  const activeByItem = new Map(
    lastActiveQuestions.map((row) => [
      String(row?.payload?.item_id || ""),
      row,
    ])
  );
  const cards = currentPageQuestionRows().map((card) => {
      const questionToken = String(card.item_id || card.id || "");
      const lifecycle =
        lifecycleById.get(Number(card.live_item_id)) ||
        lifecycleByItemId.get(questionToken) ||
        lifecycleByItemId.get(liveItemAlias(questionToken));
      const prompt = activeByItem.get(String(card.id || card.item_id || ""));
      const pageNumber = card.page_number;
      const stage = card.stage;
      const questionId = String(card.item_id || card.id || "");
      const merged = {
        ...card,
        ...(lifecycle || {}),
        id: questionId,
        item_id: questionId || String(lifecycle?.item_id || ""),
        item: card.item || lifecycle?.item || card,
        text: card.text || card.item?.text || lifecycle?.item?.text,
        page_number: pageNumber ?? lifecycle?.page_number,
        stage: stage || lifecycle?.stage,
        live_item_id: card.live_item_id || lifecycle?.id || null,
        prompt_id: Number(prompt?.id || lifecycle?.prompt_id || card.prompt_id) || 0,
      };
      return merged;
    });
  if (!cards.length) {
    const deckTotal = deckQuestionRows().length;
    host.innerHTML =
      deckTotal > 0
        ? `<p class="hint compact">No questions on this page yet. Use Add New or Import from bank to add one here.</p>`
        : `<p class="hint compact">No questions yet. Add one from the bank.</p>`;
    return;
  }
  const cardHtml = (card, index) => {
      const item = card.item || card;
      const isRankCard = liveQuestionIsRank(item, card);
      const optionLabels = isRankCard ? rankAuthoredOptionLabels(item) : [];
      const options = Array.isArray(item.options)
        ? item.options
        : Array.isArray(card.options)
          ? card.options
          : [];
      const optionImages = Array.isArray(item.options_image_urls)
        ? item.options_image_urls
        : Array.isArray(card.options_image_urls)
          ? card.options_image_urls
          : [];
      const mcCard = !isRankCard && liveQuestionIsMultipleChoice(item, card);
      const imageTiles = optionImages.some((row) => String(row || "").trim())
        ? voteOptionTilesHtml({
            images: optionImages,
            labels: options,
            thumbnail: true,
            interactive: false,
          })
        : "";
      const optionHtml = isRankCard
        ? optionLabels.length
          ? `<ol class="rank-authored-list">${optionLabels
              .map((option) => `<li>${escapeHtml(option)}</li>`)
              .join("")}</ol>`
          : ""
        : mcCard
          ? ""
          : options.length
          ? `<ol class="live-question-card-options" type="A">${options
              .map((option, optIndex) => `<li>${questionFieldHtml(item, "option", optIndex) || formatQuestionHtml(option)}</li>`)
              .join("")}</ol>`
          : "";
      const answerKey = item.correct_answer ?? card.correct_answer;
      const hasAnswerKey = liveQuestionHasSingularKey(card);
      const promptId = Number(card.prompt_id) || 0;
      const liveItemId = Number(card.live_item_id || card.id) || 0;
      // MCK-261: this render map is its own function. The merge map's
      // lifecycle const is not in scope here (that threw and blanked the deck).
      const token = String(card.id || card.item_id || "").trim();
      // MCK-514: status comes from the same lifecycle row the Close and
      // Publish buttons post to. Two rows can share a question id (a
      // moved or re-added question); reading the other row's status
      // showed Close on a row that was not active.
      const lifecycle =
        (liveItemId && lifecycleById.get(liveItemId)) ||
        lifecycleByItemId.get(token) ||
        lifecycleByItemId.get(liveItemAlias(token));
      const status = String(
        lifecycle?.status || card.status || "inactive"
      ).toLowerCase();
      const start = bankLiveStart(item, { ...card, status }, {
        modeHeld: teacherSettingHold.has(`${liveItemId}:response_mode`),
        showHeld: teacherSettingHold.has(`${liveItemId}:show_live_results`),
      });
      card.response_mode = start.response_mode;
      card.publish_mode = start.publish_mode;
      card.show_live_results = start.show_live_results;
      const active = status === "active";
      const closed = status === "closed";
      const publishModes = Array.isArray(item.publish_modes)
        ? item.publish_modes
        : Array.isArray(item.capabilities?.publish_modes)
          ? item.capabilities.publish_modes
          : ["individual"];
      const openEnded = liveQuestionIsOpenEnded(item, card);
      const isRank = liveQuestionIsRank(item, card);
      const drawQuestion = String(item.type || card.type || "") === "team_draw";
      const multipleChoice = liveQuestionIsMultipleChoice(item, card) || isRank;
      // MCK-112: the type decides the group style; the teacher only picks.
      const groupStyle = groupStyleFor(item, card);
      const groupPick = groupStyle
        ? questionGroupPick(liveItemId, card, status, groupStyle)
        : "individual";
      const groupChrome =
        multipleChoice &&
        (card.response_mode === "group_submit" ||
          (status !== "active" &&
            status !== "closed" &&
            groupStyle === "submit" &&
            groupPick === "group"));
      const result = lifecycleResultsForRow(liveItemId, card, lifecycle);
      const drawResult =
        result ||
        (drawQuestion
          ? { draw: true, response_mode: card.response_mode, status_board: [] }
          : null);
      const answerWith = String(item.answer_with || card.answer_with || "");
      const boardQuestion = answerWith === "board" || answerWith === "both";
      const boardDash =
        boardQuestion && promptId && (active || closed)
          ? `<div class="qboard-dash" data-qboard-dash="${promptId}"${
              liveQuestionIsFormative(item, card) ? ' data-qboard-formative="1"' : ""
            }></div>`
          : "";
      const resultHtml =
        boardDash
          ? boardDash
          : card.response_mode === "team_draw" || drawQuestion
          ? groupSubmitTeacherHtml(drawResult, closed, liveItemId)
          : groupChrome
        ? groupSubmitTeacherHtml(result, closed, liveItemId)
        : card.response_mode === "group_consensus"
          ? groupConsensusResultsHtml(result, closed, liveItemId)
          : result?.tally?.kind === "rank"
            ? rankCollateHtml(
                {
                  ...result.tally,
                  unit: "student",
                  present: Number(result?.eligible_count ?? result.tally.present) || 0,
                },
                liveItemId
              )
            : individualLifecycleResultsHtml(
                tallyHasResponses(result?.tally) ? result.tally : null,
                mcGraphItemKey(liveItemId, card),
                {
                correctValue: answerKey,
                tolerance: item.tolerance ?? card.tolerance,
                toleranceKind: item.tolerance_kind ?? card.tolerance_kind,
              });
      const tally = lastMcTally;
      const cardRef = String(card.id || card.item_id || "").replace(/_/g, "-");
      const tallyRef = String(tally?.item_id || tally?.prompt_ref || "").replace(/_/g, "-");
      const tallyCount =
        tallyRef && cardRef && tallyRef === cardRef
          ? Number(tally?.response_count ?? tally?.responded ?? 0)
          : 0;
      const choiceLabels = options.map(mcOptionLabel);
      const stemShown = stripDuplicateOptionTable(
        questionFieldHtml(item, "text") || plainPromptHtml(item.title || item.text || item.prompt || card.text || ""),
        choiceLabels
      );
      const graphKey = mcGraphItemKey(liveItemId, card);
      const graphPref = mcGraphPref(graphKey);
      const cardPrompt = Number(card.prompt_id || card.prompt?.id) || 0;
      const tallyPrompt = Number(tally?.prompt_id) || 0;
      const samePrompt = !cardPrompt || (tallyPrompt > 0 && tallyPrompt === cardPrompt);
      const sameCard = Boolean(tallyRef && cardRef && tallyRef === cardRef && samePrompt);
      const matchedTally =
        sameCard &&
        tallyHasResponses(tally) &&
        Array.isArray(tally?.choices) &&
        tally.choices.length &&
        String(tally?.kind || "") !== "numeric" &&
        String(tally?.kind || "") !== "rank"
          ? tally
          : null;
      const fallbackTally = matchedTally || tallyFromChoiceLabels(options, result, answerKey);
      const numericCard =
        !isRankCard &&
        !mcCard &&
        String(item.type || card.type || "").toLowerCase() === "numeric";
      const numericTally =
        sameCard && tallyHasResponses(tally) && String(tally?.kind || "") === "numeric"
          ? tally
          : null;
      const numericOpts = {
        order: graphPref.order,
        showKey: graphPref.showKey,
        markKey: true,
        controls: true,
        itemKey: graphKey,
        correctValue: answerKey,
        tolerance: item.tolerance ?? card.tolerance,
        toleranceKind: item.tolerance_kind ?? card.tolerance_kind,
      };
      let extraGraph = mcCard
        ? mcGraphSlot(
            resultHtml,
            mcResultsGraphHtml(fallbackTally, {
              order: graphPref.order,
              showKey: graphPref.showKey,
              markKey: true,
              controls: true,
              itemKey: graphKey,
            })
          )
        : numericCard
          ? mcGraphSlot(
              resultHtml,
              tallyHasResponses(numericTally)
                ? numericResultsGraphHtml(numericTally, numericOpts)
                : ""
            )
          : "";
      const hasGraph =
        String(resultHtml).includes("mc-results-graph") ||
        String(extraGraph).includes("mc-results-graph");
      if (!hasGraph && !groupChrome && (mcCard || numericCard) && (active || closed)) {
        extraGraph = noResponsesYetHtml();
      }
      const answered = Number(
        result?.response_count ??
          result?.tally?.responded ??
          tallyCount ??
          card.response_count ??
          0
      );
      const eligible = Number(result?.eligible_count ?? result?.tally?.present ?? 0);
      const onStage = String(card.stage || "") === String(teacherState.stage || "");
      const groupBoard = Array.isArray(result?.status_board) ? result.status_board : [];
      const groupDone = groupBoard.filter((row) => row.submitted).length;
      // MCK-154 S1: rank cards print their count once, in the stack.
      const rankResults = Boolean(result?.rank || result?.tally?.kind === "rank");
      const progress =
        rankResults
          ? ""
          : onStage && groupChrome && (active || closed)
          ? `<p class="live-question-progress">${groupDone} / ${groupBoard.length} groups</p>`
          : onStage && (active || closed)
            ? `<p class="live-question-progress">${answered} / ${Math.max(
                eligible,
                answered
              )} ${
                card.response_mode === "group_consensus" ? "responded" : "answered"
              }</p>`
            : "";
      const teamsReady = Boolean(teacherState.groups_configured);
      const groupKey = `q:${liveItemId}`;
      // MCK-155 / MCK-281: MC = pick, then agree; rank = Take turns.
      const groupVariant = groupStyle === "submit" ? groupSubmitVariant(item, card) : "";
      // MCK-171: Team challenge (optimistic while the PATCH lands).
      const raceSettings = { ...rankRaceSettings(item, card), ...(rankRaceIntent.get(liveItemId) || {}) };
      const groupSetup = liveItemId
        ? groupSetupHtml({
            key: groupKey,
            style: groupStyle,
            status,
            mode: groupPick,
            teamsReady,
            variant: groupVariant,
            challenge: isRank && raceSettings.available && raceSettings.on,
          })
        : "";
      const groupOpts = liveItemId
        ? groupSetupOptionsHtml({
            key: groupKey,
            style: groupStyle,
            status,
            mode: groupPick,
            teamsReady,
            teamNames: groupTeamNames(),
            variant: groupVariant,
            race: isRank ? raceSettings : null,
          })
        : "";
      const publishToken = groupPublishToken(groupStyle, groupPick, teamsReady);
      const publish = !liveItemId || !onStage
        ? ""
        : `<div class="live-publish-split${groupSetup ? " has-modes" : ""}">
            <input type="hidden" data-publish-live-mode="${liveItemId}" value="${escapeHtml(publishToken)}">
            ${groupPublishButtonHtml(liveItemId)}
          </div>`;
      const startVoteButton =
        liveVotablePill(item, card) && answered > 0 && liveItemId
          ? `<button type="button" class="secondary live-q-btn" data-start-vote="${liveItemId}">Start a vote</button>`
          : "";
      const pointsButton =
        (card.response_mode === "group_consensus" || groupChrome) &&
        !liveGroupMcKeepsResponsePoints(item, card, hasAnswerKey)
          ? ""
          : `<button type="button" class="secondary live-q-btn" data-view-responses="${promptId}" data-question-title="${escapeHtml(
              item.title || item.text || card.text
            )}" data-question-type="${escapeHtml(item.type || card.type || "poll")}" data-has-answer-key="${
              hasAnswerKey ? "1" : ""
            }" data-live-points="${escapeHtml(
              start.live_points == null ? "" : start.live_points
            )}" ${
              promptId ? "" : "disabled"
            }>Responses &amp; points</button>`;
      const playlistItemId = resolvePlaylistItemId(card, item);
      const questionLabel = String(
        item.title || item.text || item.prompt || card.text || "This question"
      ).trim();
      const relocateButton = playlistItemId
        ? `<button type="button" class="secondary live-q-btn live-question-relocate-btn" data-open-relocate-dialog="${escapeHtml(
            playlistItemId
          )}" aria-label="Move or remove question">(Re)move</button>`
        : "";
      const moveOnHtml =
        active && groupChrome && result?.any_picking
          ? `<button type="button" class="secondary live-q-btn" data-end-voting="${liveItemId}">${PICKS_COPY.moveOn}</button>`
          : "";
      const groupMcFooter = groupChrome && liveGroupMcUsesIndividualFooter(item, card);
      const mcCloseMinimizeFooter = !groupChrome || groupMcFooter;
      // MCK-274: projector lanes are not the open card, so the strip
      // Reveal stays. It closes the item; Score teams follows (MCK-185).
      const raceLanesShowing = false;
      const revealHtml =
        active && groupChrome && !groupMcFooter
          ? raceLanesShowing
            ? moveOnHtml
            : `${moveOnHtml}<button type="button" class="secondary live-q-btn" data-close-live-item="${liveItemId}">Reveal</button>`
          : active && card.response_mode === "group_consensus"
            ? `<button type="button" class="secondary live-q-btn" data-end-voting="${liveItemId}">Reveal answers</button>`
            : "";
      const minimizeHtml =
        closed && liveItemId && mcCloseMinimizeFooter
          ? studentMinimizeButtonHtml(liveItemId, card.students_minimized)
          : "";
      const closeHtml =
        active && liveItemId && mcCloseMinimizeFooter
          ? `<button type="button" class="secondary live-q-btn" data-close-live-item="${liveItemId}">Close</button>`
          : "";
      const resultGraph = splitMcResultsControls(resultHtml);
      const extraGraphParts = splitMcResultsControls(extraGraph);
      const controlStrip = onStage
        ? liveQuestionControlStrip({
            liveItemId,
            card,
            status,
            groupSetupHtml: groupSetup,
            groupOptsHtml: groupOpts,
            publishHtml: publish,
            revealHtml,
            pointsHtml: `${startVoteButton}${pointsButton}`,
            minimizeHtml,
            closeHtml,
            relocateHtml: relocateButton,
            graphControlsHtml: resultGraph.controls || extraGraphParts.controls,
            closedCopy: `<span class="live-closed-copy">Final results</span>`,
          })
        : "";
      const typeLabel = liveQuestionTypeLabel(item, card);
      const showYourWorkRow = typeLabel === "Show Your Work" || typeLabel === "Formative";
      const thumb = showYourWorkRow
        ? ""
        : questionImageHtml(
            {
              image_urls: item.image_urls || card.image_urls,
              image_url: item.image_url || card.image_url,
            },
            { variant: "thumb" }
          );
      return `<article class="live-question-card is-${status}" data-question-id="${escapeHtml(
        item.id || card.item_id || card.id
      )}" data-live-item-id="${liveItemId}">
        <div class="live-question-card-main">
          <div class="live-question-card-text">
            <span class="live-question-order">${index + 1}</span>
            ${
              typeLabel
                ? `<span class="live-question-type-sep" aria-hidden="true">·</span>
            <span class="live-question-type">${escapeHtml(typeLabel)}</span>
            <span class="live-question-type-sep" aria-hidden="true">·</span>`
                : `<span class="live-question-type-sep" aria-hidden="true">·</span>`
            }
            <span class="live-question-stem">${stemShown}</span>
            ${liveVotablePill(item, card)}
          </div>
          ${thumb}
          ${liveQuestionEquationHtml(item, card)}
          ${imageTiles}
          ${result?.rank || result?.tally?.kind === "rank" ? "" : optionHtml}
          ${extraGraphParts.graph}
          ${resultGraph.graph}
          ${progress}
        </div>
        <div class="live-question-card-actions">
          ${controlStrip}
        </div>
      </article>`;
  };
  writeQuestionCardsKeepingConfirms(
    host,
    cards.map((card, index) => cardHtml(card, index)).join("")
  );
  paintGroupResultsInPlace();
  void renderLiveQuestionMath(host);
  mountTeacherQuestionBoards(liveSessionId || readLiveSessionId());
}

/**
 * Focused confirm button, as ``[attr, key]``, so a repaint can put focus
 * back if it falls to the page body.
 * @returns {[string, string]|null}
 */
function focusedGroupConfirmButton() {
  const active = document.activeElement;
  if (!(active instanceof HTMLElement)) return null;
  for (const attr of ["data-group-confirm-yes", "data-group-confirm-cancel"]) {
    const key = active.getAttribute(attr);
    if (key) return [attr, key];
  }
  return null;
}

/**
 * Put focus back on a confirm button when a repaint dropped it.
 * @param {[string, string]|null} focused
 */
function restoreGroupConfirmFocus(focused) {
  if (!focused) return;
  const active = document.activeElement;
  if (active && active !== document.body && active !== document.documentElement) {
    if (active instanceof HTMLElement && active.isConnected) return;
  }
  const [attr, key] = focused;
  const escaped = CSS.escape ? CSS.escape(key) : key;
  const button = document.querySelector(`[${attr}="${escaped}"]`);
  if (button instanceof HTMLElement) button.focus();
}

/**
 * Hidden holder so a question-list paint can keep a graph and a gallery
 * connected to the document.
 *
 * A canvas that leaves the document blinks when it is put back. The park
 * stays in the page, hidden, for that one paint.
 * @returns {HTMLElement|null}
 */
function liveSurfacePark() {
  if (typeof document === "undefined" || !document.body) return null;
  const existing = document.getElementById("lloves-live-park");
  if (existing instanceof HTMLElement) return existing;
  const park = document.createElement("div");
  park.id = "lloves-live-park";
  park.hidden = true;
  park.setAttribute("aria-hidden", "true");
  document.body.appendChild(park);
  return park;
}

/**
 * Move results graphs and whiteboard galleries off cards this paint will
 * replace. A card with an open publish confirm is left alone.
 *
 * @param {HTMLElement} host
 * @param {Map<string, Element>} pinnedCards Live item id to the card that stays.
 * @returns {{graphs: Map<string, Element>, boards: Map<string, Element>}}
 */
function parkLiveSurfaces(host, pinnedCards) {
  /** @type {Map<string, Element>} */
  const graphs = new Map();
  /** @type {Map<string, Element>} */
  const boards = new Map();
  const park = liveSurfacePark();
  if (!park) return { graphs, boards };
  for (const card of host.querySelectorAll(".live-question-card")) {
    const id = card.getAttribute("data-live-item-id") || "";
    if (id && pinnedCards.has(id)) continue;
    const graph = card.querySelector(".mc-results-graph");
    if (id && graph) {
      park.appendChild(graph);
      graphs.set(id, graph);
    }
    const dash = card.querySelector("[data-qboard-dash]");
    const live = dash?.querySelector(".wb-live");
    const prompt = dash?.getAttribute("data-qboard-dash") || "";
    if (prompt && live) {
      park.appendChild(live);
      boards.set(prompt, live);
    }
  }
  return { graphs, boards };
}

/**
 * Put parked graphs and galleries back on the cards this paint just built.
 *
 * A graph is kept only when it still lists the same choices. Its widths
 * are then updated in place. A gallery is the same section the poll
 * already mounted, so its thumbnails are not remounted.
 *
 * @param {HTMLElement} host
 * @param {{graphs: Map<string, Element>, boards: Map<string, Element>}} parked
 */
function restoreParkedLiveSurfaces(host, parked) {
  for (const card of host.querySelectorAll(".live-question-card")) {
    const id = card.getAttribute("data-live-item-id") || "";
    const graph = parked.graphs.get(id);
    if (graph) {
      parked.graphs.delete(id);
      const liveItemId = Number(id) || 0;
      const tally = lifecycleResultsForLiveItemId(liveItemId)?.tally;
      const fresh = card.querySelector(".mc-results-graph");
      const opts = mcLiveBarOpts(liveItemId);
      if (fresh && tally && mcResultsBarsMatch(graph, tally, opts)) {
        fresh.replaceWith(graph);
        paintLifecycleBarsInPlace(liveItemId);
      } else {
        graph.remove();
      }
    }
    const dash = card.querySelector("[data-qboard-dash]");
    const prompt = dash?.getAttribute("data-qboard-dash") || "";
    const live = prompt ? parked.boards.get(prompt) : null;
    if (!live) continue;
    parked.boards.delete(prompt);
    if (!dash) {
      live.remove();
      continue;
    }
    const freshLive = dash.querySelector(".wb-live");
    if (freshLive && freshLive !== live) freshLive.replaceWith(live);
    else if (!freshLive) dash.appendChild(live);
  }
  for (const graph of parked.graphs.values()) graph.remove();
  for (const live of parked.boards.values()) live.remove();
  parked.graphs.clear();
  parked.boards.clear();
}

/**
 * MCK-112 S1: write the question list without repainting a card whose
 * in-place "Show teams and publish" confirm is open. Live repaints (every
 * student join/answer) used to replace that card, which dropped focus to
 * the page body and broke Esc-to-cancel. The open card stays the same DOM
 * node; every other card is replaced around it. Result graphs and
 * whiteboard galleries move onto the new cards instead of being rebuilt.
 * @param {HTMLElement} host
 * @param {string} html
 */
function writeQuestionCardsKeepingConfirms(host, html) {
  const focused = focusedGroupConfirmButton();
  /** @type {Map<string, Element>} */
  const pinned = new Map();
  for (const key of groupPublishConfirms.keys()) {
    if (!key.startsWith("q:")) continue;
    const id = key.slice(2);
    const escaped = CSS.escape ? CSS.escape(key) : key;
    const confirm = host.querySelector(`[data-group-confirm="${escaped}"]`);
    const card = confirm?.closest(".live-question-card");
    if (card && card.parentElement === host && card.getAttribute("data-live-item-id") === id) {
      pinned.set(id, card);
    }
  }
  const parked = parkLiveSurfaces(host, pinned);
  if (!pinned.size) {
    host.innerHTML = html;
    restoreParkedLiveSurfaces(host, parked);
    restoreGroupConfirmFocus(focused);
    return;
  }
  const template = document.createElement("template");
  template.innerHTML = html;
  const fresh = [...template.content.children];
  const freshIds = new Set(fresh.map((el) => el.getAttribute("data-live-item-id") || ""));
  for (const [id] of [...pinned]) {
    if (!freshIds.has(id)) {
      // The card left this page: its confirm can't be answered any more.
      pinned.delete(id);
      settleGroupPublishConfirm(`q:${id}`, false);
    }
  }
  if (!pinned.size) {
    host.innerHTML = html;
    restoreParkedLiveSurfaces(host, parked);
    restoreGroupConfirmFocus(focused);
    return;
  }
  const keep = new Set(pinned.values());
  for (const node of [...host.childNodes]) {
    if (!keep.has(node)) node.remove();
  }
  let prev = null;
  for (const el of fresh) {
    const node = pinned.get(el.getAttribute("data-live-item-id") || "") || el;
    const at = prev ? prev.nextSibling : host.firstChild;
    if (node !== at) host.insertBefore(node, at);
    prev = node;
  }
  restoreParkedLiveSurfaces(host, parked);
  restoreGroupConfirmFocus(focused);
}

/**
 * Render a numeric histogram, or the shareable MC bar graph.
 *
 * Choice tallies used to repeat every option in a second grid under the
 * options list. That grid was the duplicated options table. MC and numeric
 * results are the bar graph instead. Eight or fewer distinct numbers are
 * one bar each; more become bins.
 *
 * @param {any} tally
 * @param {string} [itemKey] Toggle state for this question.
 * @param {{correctValue?: unknown, tolerance?: unknown, toleranceKind?: unknown}} [numeric]
 * @returns {string}
 */
function individualLifecycleResultsHtml(tally, itemKey, numeric = {}) {
  if (!tally || !Array.isArray(tally.choices)) return "";
  const kind = String(tally.kind || "");
  if (kind === "rank" || !tally.choices.length) return "";
  const pref = mcGraphPref(itemKey);
  const shared = {
    order: pref.order,
    showKey: pref.showKey,
    markKey: true,
    controls: true,
    itemKey: String(itemKey || ""),
  };
  if (kind === "numeric") {
    return numericResultsGraphHtml(tally, {
      ...shared,
      correctValue: numeric.correctValue,
      tolerance: numeric.tolerance,
      toleranceKind: numeric.toleranceKind,
    });
  }
  return mcResultsGraphHtml(tally, shared);
}

/**
 * Format a normalized group answer for compact result cards.
 * @param {any} answer
 * @returns {string}
 */
function groupAnswerLabel(answer) {
  if (!answer || typeof answer !== "object") return "—";
  return String(answer.value ?? "—");
}

/**
 * Expand anonymous member answers for a compact teacher team card.
 * @param {any} team
 * @returns {string[]}
 */
function groupMemberAnswerValues(team) {
  if (Array.isArray(team?.member_answers) && team.member_answers.length) {
    return team.member_answers.map((value) => String(value));
  }
  const expanded = [];
  for (const row of team?.vote_summary || []) {
    const label = groupAnswerLabel(row.answer);
    const count = Number(row.count) || 0;
    for (let index = 0; index < count; index += 1) {
      expanded.push(label);
    }
  }
  return expanded;
}

/**
 * Render compact per-team group-consensus cards for the teacher.
 * Waiting / check stays primary. Answers and member lists wait for Reveal.
 * @param {any} result
 * @param {boolean} [revealed]
 * @param {number} [liveItemId]
 * @returns {string}
 */
function groupConsensusResultsHtml(result, revealed, liveItemId) {
  const teams = Array.isArray(result?.teams) ? result.teams : [];
  const hostId = groupResultsHostId(result, liveItemId);
  const seq = escapeHtml(String(result?.group_response_seq || ""));
  if (!teams.length) {
    if (!hostId) return "";
    return `<div class="live-consensus-teams" data-group-results="${hostId}" data-group-seq="${seq}"></div>`;
  }
  const consensusItem = result?.item || {};
  const keyedMc = liveGroupMcKeepsResponsePoints(
    consensusItem.item || consensusItem,
    consensusItem,
    liveQuestionHasSingularKey(consensusItem)
  );
  const showAnswers = Boolean(revealed) || Boolean(result?.answers_revealed);
  const mask = questionsMaskStudentDetail();
  return `<div class="live-consensus-teams" data-group-results="${hostId}" data-group-seq="${seq}">${teams
    .map((team, index) => {
      const status = String(team.status || "collecting_votes");
      const submitted = status === "finalized" || status === "submitted";
      const responded = Number(team.vote_count) || 0;
      const eligible = Math.max(Number(team.eligible_count) || 0, responded);
      const mark = submitted ? "✓" : "Waiting";
      const line = mask ? "" : groupSubmitterLine(team);
      const answers = !mask && showAnswers ? groupMemberAnswerValues(team) : [];
      const answerList = answers.map((value) => `<li>${escapeHtml(value)}</li>`).join("");
      const inspect =
        !mask && showAnswers && answers.length
          ? `<details class="live-consensus-inspect">
        <summary>Member answers</summary>
        <ul>${answerList}</ul>
      </details>`
          : "";
      const answer =
        !mask && showAnswers && team.final_answer
          ? `<p class="live-consensus-team-answer">${escapeHtml(
              groupAnswerLabel(team.final_answer)
            )}</p>`
          : "";
      const award =
        submitted && !keyedMc
          ? `<button type="button" data-award-consensus="${Number(
              result?.item?.id || hostId
            )}" data-team-id="${Number(team.team_id)}">+1 team</button>`
          : "";
      const quietStrip = quietMemberStripHtml(team.quiet_dots);
      const teamLabel = maskedGroupLabel(index, team.team_name);
      return `<article class="live-consensus-team is-${escapeHtml(status)}">
        <p class="live-consensus-team-name">${escapeHtml(teamLabel)}</p>
        <p class="live-consensus-team-count"><span class="group-status-mark">${mark}</span> ${responded}/${eligible}</p>
        ${
          line
            ? `<p class="group-submitter-log">${escapeHtml(line)}</p>`
            : ""
        }
        ${quietStrip}
        ${questionWaitHtml(team.question_waits, liveItemId, team.team_id)}
        ${answer}
        ${award}
        ${inspect}
      </article>`;
    })
    .join("")}</div>`;
}

/**
 * Replace one cached lifecycle row from an item-mutation response.
 * @param {any} item
 */
function adoptLiveItem(item) {
  if (!item || !Number(item.id)) return;
  const index = lastLiveItems.findIndex((row) => Number(row.id) === Number(item.id));
  if (index >= 0) lastLiveItems[index] = item;
  else lastLiveItems.push(item);
  // MCK-163 LOW-1: stamp Publish onto the cached card so New drops now.
  const token = String(item.item_id || "").trim();
  if (!token || !Array.isArray(lastQuestionCards)) return;
  const alias = liveItemAlias(token);
  const nextStatus = String(item.status || "").trim();
  if (!nextStatus) return;
  lastQuestionCards = lastQuestionCards.map((card) => {
    const cardToken = String(card?.item_id || card?.id || "").trim();
    if (cardToken !== token && liveItemAlias(cardToken) !== alias) return card;
    return { ...card, status: nextStatus, live_item_id: item.id };
  });
}

/**
 * Fold spaces and hyphens so Group submission matches ``group_submit``.
 * A bare ``group`` stays bare for the numeric consensus alias.
 * @param {unknown} raw
 * @returns {string}
 */
function canonicalPublishMode(raw) {
  const token = String(raw || "individual")
    .trim()
    .toLowerCase()
    .replace(/[-_]+/g, " ")
    .replace(/\s+/g, " ");
  if (token === "group submit" || token === "group submission") return "group_submit";
  if (token === "group consensus") return "group_consensus";
  if (token === "group shared") return "group_shared";
  if (token === "individual in group") return "individual_in_group";
  return token.replace(/ /g, "_");
}

/**
 * Read the publish token for one card from its "Students work" control.
 * The checked radio wins (so a fast Group → Publish never races the
 * settings PATCH); the hidden input carries the token otherwise.
 * @param {number} liveItemId
 * @returns {string}
 */
function selectedPublishMode(liveItemId) {
  const card = document.querySelector(
    `.live-question-card[data-live-item-id="${liveItemId}"]`
  );
  const root = card instanceof HTMLElement ? card : document;
  const checked = root.querySelector(
    `input[data-group-setup="q:${Number(liveItemId)}"]:checked`
  );
  if (checked instanceof HTMLInputElement) {
    if (checked.value !== "group") return "individual";
    const fieldset = checked.closest("[data-group-token]");
    return canonicalPublishMode(fieldset?.getAttribute("data-group-token") || "individual");
  }
  const control = root.querySelector(`[data-publish-live-mode="${liveItemId}"]`);
  const raw =
    control instanceof HTMLSelectElement || control instanceof HTMLInputElement
      ? control.value
      : "individual";
  return canonicalPublishMode(raw);
}

/**
 * Ask in place (the card's Publish button becomes the confirm) whether
 * to show teams to students and publish. Cancel changes nothing.
 * @param {string} key ``q:<liveItemId>``.
 * @returns {Promise<boolean>}
 */
function confirmGroupPublish(key) {
  const previous = groupPublishConfirms.get(key);
  if (previous) previous(false);
  return new Promise((resolve) => {
    groupPublishConfirms.set(key, (ok) => {
      groupPublishConfirms.delete(key);
      resolve(Boolean(ok));
      paintLiveQuestionCards();
      paintGroupSetupSurfaces();
    });
    paintLiveQuestionCards();
    paintGroupSetupSurfaces();
    const yes = document.querySelector(
      `[data-group-confirm-yes="${CSS.escape ? CSS.escape(key) : key}"]`
    );
    if (yes instanceof HTMLButtonElement) yes.focus();
  });
}

/**
 * The card's publish mode right now: the teacher's latest pick first (it
 * wins before the settings PATCH lands), then the painted control.
 * @param {number} liveItemId
 * @returns {string}
 */
function questionPublishModeNow(liveItemId) {
  const id = Number(liveItemId) || 0;
  if (groupModeIntent.get(`q:${id}`) === "individual") return "individual";
  return selectedPublishMode(id);
}

/**
 * Settle one pending confirm.
 * @param {string} key
 * @param {boolean} ok
 */
function settleGroupPublishConfirm(key, ok) {
  const resolve = groupPublishConfirms.get(key);
  if (resolve) resolve(ok);
}

/**
 * Publish button for one card, or the in-place confirm while pending.
 * @param {number} liveItemId
 * @returns {string}
 */
function groupPublishButtonHtml(liveItemId) {
  const key = `q:${Number(liveItemId)}`;
  if (!groupPublishConfirms.has(key)) {
    return `<button type="button" class="live-q-btn" data-publish-live-item="${liveItemId}">Publish</button>`;
  }
  return groupPublishConfirmHtml(key);
}

document.addEventListener("click", (event) => {
  const target = event.target instanceof Element ? event.target : null;
  const yes = target?.closest("button[data-group-confirm-yes]");
  if (yes instanceof HTMLButtonElement) {
    settleGroupPublishConfirm(yes.getAttribute("data-group-confirm-yes") || "", true);
    return;
  }
  const no = target?.closest("button[data-group-confirm-cancel]");
  if (no instanceof HTMLButtonElement) {
    settleGroupPublishConfirm(no.getAttribute("data-group-confirm-cancel") || "", false);
  }
  const galleryBtn = target?.closest("button[data-team-draw-gallery]");
  if (galleryBtn instanceof HTMLButtonElement) {
    void openTeamDrawGallery(Number(galleryBtn.getAttribute("data-team-draw-gallery")) || 0);
    return;
  }
  const clearBtn = target?.closest("button[data-team-draw-clear]");
  if (clearBtn instanceof HTMLButtonElement) {
    void clearTeamDrawBoards(Number(clearBtn.getAttribute("data-team-draw-clear")) || 0);
  }
});

/**
 * Load and paint the Team Draw gallery modal for one lifecycle item.
 * @param {number} liveItemId
 */
async function openTeamDrawGallery(liveItemId) {
  const sessionId = liveSessionId || readLiveSessionId();
  if (!sessionId || !liveItemId) return;
  const host = document.querySelector(`[data-team-draw-gallery-host="${liveItemId}"]`);
  const res = await api(
    `/api/live-sessions/${sessionId}/items/${liveItemId}/team-draw/gallery`
  );
  const gallery = Array.isArray(res?.gallery) ? res.gallery : [];
  const tiles = gallery
    .map(
      (row) => `<figure class="team-draw-gallery-tile">
        <img src="${escapeHtml(String(row.image_url || ""))}" alt="" loading="lazy" />
        <figcaption>${escapeHtml(String(row.title || row.team_name || "Team"))}</figcaption>
      </figure>`
    )
    .join("");
  if (host instanceof HTMLElement) {
    host.hidden = false;
    host.innerHTML = `<div class="team-draw-gallery-grid">${tiles || "<p class=hint>No submissions yet.</p>"}</div>`;
  }
}

/**
 * Purge Team Draw boards and gallery blobs for one item.
 * @param {number} liveItemId
 */
async function clearTeamDrawBoards(liveItemId) {
  const sessionId = liveSessionId || readLiveSessionId();
  if (!sessionId || !liveItemId) return;
  const res = await api(
    `/api/live-sessions/${sessionId}/items/${liveItemId}/team-draw/clear`,
    { method: "POST", body: "{}" }
  );
  if (res?.team_draw) {
    lifecycleResultsStore(
      liveItemId,
      { ...res.team_draw, live_item_id: liveItemId },
      lastLiveItems.find((item) => Number(item?.id) === liveItemId)
    );
    paintGroupResultsInPlace(true);
  }
}

document.addEventListener("keydown", (event) => {
  if (event.key !== "Escape" || !groupPublishConfirms.size) return;
  const target = event.target instanceof Element ? event.target : null;
  const host = target?.closest("[data-group-confirm]");
  if (host) {
    event.preventDefault();
    settleGroupPublishConfirm(host.getAttribute("data-group-confirm") || "", false);
    return;
  }
  // Esc still cancels when focus fell to the page (a repaint) or sits on
  // the same card. Other dialogs keep their own Esc.
  const active = document.activeElement;
  const lost = !active || active === document.body || active === document.documentElement;
  const card = target?.closest(".live-question-card, [data-surface-controls]");
  if (lost || card?.querySelector("[data-group-confirm]")) {
    event.preventDefault();
    for (const key of [...groupPublishConfirms.keys()]) {
      settleGroupPublishConfirm(key, false);
    }
  }
});

/**
 * Active-question rows to paint right after Publish.
 *
 * A body that includes ``active_questions`` replaces the cache. A body
 * that omits the list still carries the published item, so that item is
 * upserted and the previous cache is not painted as if Publish never ran.
 *
 * @param {any[]} previous
 * @param {any} result
 * @returns {any[]}
 */
function activeQuestionsAfterPublish(previous, result) {
  if (Array.isArray(result?.active_questions)) return result.active_questions;
  const prev = Array.isArray(previous) ? previous : [];
  const item = result?.item;
  const id = Number(item?.id) || 0;
  if (!id) return prev.slice();
  const itemKey = String(item.item_id || item?.item?.id || "").trim();
  const kept = prev.filter((row) => {
    if (Number(row?.id) === id) return false;
    const key = String(row?.payload?.item_id || row?.item_id || "").trim();
    return !(itemKey && key === itemKey);
  });
  return [
    ...kept,
    {
      ...item,
      payload: {
        ...(item.payload && typeof item.payload === "object" ? item.payload : {}),
        ...(itemKey ? { item_id: itemKey } : {}),
      },
    },
  ];
}

/**
 * Publish one inactive question using its selected supported mode.
 * @param {number} liveItemId
 */
async function publishLifecycleItem(liveItemId) {
  const sessionId = liveSessionId || readLiveSessionId();
  if (!sessionId || !liveItemId) return;
  let publishMode = selectedPublishMode(liveItemId);
  if (
    groupTokenNeedsTeamsShown(publishMode) &&
    teacherState.groups_configured &&
    !teacherState.run_as_group
  ) {
    // MCK-112 S1: never a silent class-wide flip. Ask in place; only
    // "Show teams and publish" turns Run as Group on, right before Publish.
    const confirmed = await confirmGroupPublish(`q:${Number(liveItemId)}`);
    if (!confirmed) return;
    // Re-read the card's mode now: the teacher may have switched it back
    // to Individual while the confirm was open.
    publishMode = questionPublishModeNow(liveItemId);
    if (groupTokenNeedsTeamsShown(publishMode) && !teacherState.run_as_group) {
      teacherState.run_as_group = true;
      teacherState.teams_mode = "teams";
      await patchTeacherState({ run_as_group: true }, { silent: true });
    }
  }
  const result = await api(
    `/api/live-sessions/${sessionId}/items/${liveItemId}/publish`,
    {
      method: "POST",
      body: JSON.stringify({ publish_mode: publishMode }),
    }
  );
  adoptLiveItem(result?.item);
  lastActiveQuestions = activeQuestionsAfterPublish(lastActiveQuestions, result);
  // The publish body already has the item. Paint before /results so a
  // simple MC push is not stuck behind every other question on the stage.
  paintLiveQuestionCards();
  await refreshLifecycleResults();
}

/** Server reply when Close reaches a question that is no longer active. */
const CLOSE_NOT_ACTIVE_RE = /only an active item can be closed/i;

/**
 * Close one active question and freeze its final results.
 *
 * MCK-514: when the question is already closed on the server (another
 * tab, the 0:00 timer, or a card painted from an older /state), the
 * card is repainted from a fresh /state instead of showing an error.
 * The server guard is unchanged and nothing is written.
 * @param {number} liveItemId
 */
async function closeLifecycleItem(liveItemId) {
  const sessionId = liveSessionId || readLiveSessionId();
  if (!sessionId || !liveItemId) return;
  let result;
  try {
    result = await api(
      `/api/live-sessions/${sessionId}/items/${liveItemId}/close`,
      { method: "POST", body: "{}" }
    );
  } catch (err) {
    if (!CLOSE_NOT_ACTIVE_RE.test(String(err?.message || ""))) throw err;
    await pollLiveSessionAttendees({ full: true, force: true, quiet: true });
    paintLiveQuestionCards();
    return;
  }
  closedHereAt.set(Number(liveItemId), Date.now());
  adoptLiveItem(result?.item);
  if (result?.results) {
    const row = lastLiveItems.find((item) => Number(item?.id) === liveItemId);
    lifecycleResultsStore(liveItemId, result.results, row);
    skipTeacherRaceRevealFor(liveItemId, result.results);
  }
  paintLiveQuestionCards();
}

/**
 * Advance every unfinished team from private voting to discussion.
 * @param {number} liveItemId
 */
async function endLifecycleVoting(liveItemId) {
  const sessionId = liveSessionId || readLiveSessionId();
  if (!sessionId || !liveItemId) return;
  const result = await api(
    `/api/live-sessions/${sessionId}/items/${liveItemId}/end-voting`,
    { method: "POST", body: "{}" }
  );
  if (result?.group_submit) {
    // MCK-155 PR C option B: Start group step returns the staff group view.
    lifecycleResultsStore(
      liveItemId,
      { ...result.group_submit, live_item_id: liveItemId },
      lastLiveItems.find((item) => Number(item?.id) === liveItemId)
    );
    paintLiveQuestionCards();
    return;
  }
  lifecycleResultsStore(
    liveItemId,
    {
      ...(result && typeof result === "object" ? result : {}),
      live_item_id: liveItemId,
      answers_revealed: true,
    },
    lastLiveItems.find((item) => Number(item?.id) === liveItemId)
  );
  paintLiveQuestionCards();
}

/**
 * MCK-155 PR C: teacher Skip on one take-turns group.
 * @param {number} liveItemId
 * @param {number} teamId
 */
/**
 * MCK-467: skip one waiting student for this question. Does not change the group.
 * @param {number} liveItemId
 * @param {number} studentId
 */
async function skipQuestionForStudent(liveItemId, studentId) {
  const sessionId = liveSessionId || readLiveSessionId();
  if (!sessionId || !liveItemId || !studentId) return;
  const result = await api(
    `/api/live-sessions/${sessionId}/items/${liveItemId}/question-skip`,
    { method: "POST", body: JSON.stringify({ student_id: studentId }) }
  );
  if (result?.view) {
    lifecycleResultsStore(
      liveItemId,
      { ...result.view, live_item_id: liveItemId },
      lastLiveItems.find((item) => Number(item?.id) === liveItemId)
    );
  }
  paintLiveQuestionCards();
}

async function skipRankTurn(liveItemId, teamId) {
  const sessionId = liveSessionId || readLiveSessionId();
  if (!sessionId || !liveItemId || !teamId) return;
  const result = await api(
    `/api/live-sessions/${sessionId}/items/${liveItemId}/rank-turn/skip`,
    { method: "POST", body: JSON.stringify({ team_id: teamId }) }
  );
  if (result?.view) {
    lifecycleResultsStore(
      liveItemId,
      { ...result.view, live_item_id: liveItemId },
      lastLiveItems.find((item) => Number(item?.id) === liveItemId)
    );
  }
  // Gate LOW-1: say who was skipped, on that group's row.
  const who = skipNameList(result?.skipped);
  if (who) {
    const row = (Array.isArray(result?.view?.turns) ? result.view.turns : []).find(
      (r) => Number(r.team_id) === Number(teamId)
    );
    turnSkipNotes.set(`${liveItemId}:${teamId}`, {
      placed: Number(row?.placed) || 0,
      text: TURNS_COPY.skipped.replace("{names}", who),
    });
  }
  paintLiveQuestionCards();
}

/**
 * MCK-171: save the "Team challenge" toggle on the rank item.
 * @param {number} liveItemId
 * @param {boolean} on
 */
async function persistRankRace(liveItemId, on) {
  const sessionId = liveSessionId || readLiveSessionId();
  if (!sessionId || !liveItemId) return;
  rankRaceIntent.set(liveItemId, { on });
  paintLiveQuestionCards();
  try {
    const result = await api(`/api/live-sessions/${sessionId}/items/${liveItemId}/settings`, {
      method: "PATCH",
      body: JSON.stringify({ group_rank_race: on }),
    });
    adoptLiveItem(result?.item);
  } catch (_err) {
    showError("#ap-overlay-error", new Error(GROUP_SETUP_COPY.saveFailed));
  }
  rankRaceIntent.delete(liveItemId);
  paintLiveQuestionCards();
}

/**
 * Award one point to every current member of a finalized team.
 * @param {number} liveItemId
 * @param {number} teamId
 */
async function awardLifecycleTeam(liveItemId, teamId) {
  const sessionId = liveSessionId || readLiveSessionId();
  if (!sessionId || !liveItemId || !teamId) return;
  await api(`/api/live-sessions/${sessionId}/items/${liveItemId}/points`, {
    method: "POST",
    body: JSON.stringify({ team_id: teamId, amount: 1 }),
  });
  await refreshLifecycleResults();
  renderAttendanceList();
}

/**
 * Refresh result summaries for current-stage active and closed questions.
 */
async function refreshLifecycleResults() {
  const sessionId = liveSessionId || readLiveSessionId();
  if (!sessionId) return;
  const ids = lastLiveItems
    .filter((row) => {
      const type = String(
        row?.item?.item_type || row?.item?.type || row?.kind || ""
      ).toLowerCase();
      const mode = String(row?.response_mode || "");
      return (
        (mode === "team_draw" ||
          mode === "group_consensus" ||
          ["question", "poll", "mc", "numeric", "text", "open", "share", "rank"].includes(
            type
          )) &&
        String(row.stage || "") === String(teacherState.stage || "") &&
        ["active", "closed"].includes(String(row.status || ""))
      );
    })
    .map((row) => Number(row.id))
    .filter(Boolean);
  await Promise.all(
    ids.map(async (id) => {
      try {
        const payload = await api(
          `/api/live-sessions/${sessionId}/items/${id}/results`
        );
        if (payload?.results) {
          const row = lastLiveItems.find((item) => Number(item?.id) === id);
          lifecycleResultsStore(id, payload.results, row);
          skipTeacherRaceRevealFor(id, payload.results);
        }
      } catch (_) {
        /* next state poll retries */
      }
    })
  );
  paintLiveQuestionCards();
  paintGroupResultsInPlace(true);
}

/**
 * Check response rows to match a teacher selection helper.
 * @param {"answered"|"correct"|"manual"} mode
 */
function applyQuestionResponseSelection(mode) {
  const token = String(mode || "");
  document.querySelectorAll("#live-responses-list [data-response-student]").forEach((input) => {
    if (!(input instanceof HTMLInputElement)) return;
    if (token === "manual") return;
    const mark =
      input.closest(".live-response-row")?.querySelector(".live-response-mark")
        ?.textContent || "";
    input.checked = token === "answered" || (token === "correct" && mark === "Correct");
  });
}

/**
 * Name shown for one response row. With Hide names on, rows are numbered
 * in list order ("Student 3", "Guest 1") so the list is safe to project.
 * @param {any} row
 * @param {number} ordinal 1-based position among rows of the same kind
 * @param {boolean} hidden
 * @returns {string}
 */
function responseRowLabel(row, ordinal, hidden) {
  if (!hidden) return String(row?.name || "");
  return `${row?.student_id == null ? "Guest" : "Student"} ${ordinal}`;
}

/**
 * 32-bit FNV-1a of ``seed:id`` with a murmur3 ``fmix32`` finalizer.
 * Orders new students for numbering. Plain FNV-1a left neighbouring ids
 * (Class List neighbours) with neighbouring hashes, so adjacent students
 * often got adjacent labels; the finalizer spreads every input bit.
 * @param {string} seed
 * @param {number} id
 * @returns {number}
 */
function hiddenLabelHash(seed, id) {
  let hash = 0x811c9dc5;
  const text = `${seed}:${id}`;
  for (let index = 0; index < text.length; index += 1) {
    hash ^= text.charCodeAt(index);
    hash = Math.imul(hash, 0x01000193) >>> 0;
  }
  hash ^= hash >>> 16;
  hash = Math.imul(hash, 0x85ebca6b);
  hash ^= hash >>> 13;
  hash = Math.imul(hash, 0xc2b2ae35);
  hash ^= hash >>> 16;
  return hash >>> 0;
}

/**
 * Empty label book for one run.
 * @param {string} run
 * @param {string} [seed]
 * @returns {{run: string, seed: string, next: number, byStudent: Record<string, number>}}
 */
function newHiddenLabelBook(run, seed) {
  const fresh =
    seed ||
    (globalThis.crypto?.getRandomValues
      ? String(globalThis.crypto.getRandomValues(new Uint32Array(1))[0])
      : String(Math.floor(Math.random() * 2 ** 32)));
  return { run: String(run || ""), seed: fresh, next: 1, byStudent: {} };
}

/**
 * Give each student without a label the next number.
 *
 * A label never changes for the run, so "Student 4" stays one student
 * across reopens and late joins. New students in one batch are numbered
 * in a seeded shuffle, not A-Z, so the labels cannot be read off the
 * Class List order.
 * @param {{seed: string, next: number, byStudent: Record<string, number>}} book
 * @param {number[]} studentIds
 * @returns {boolean} True when a label was added.
 */
function assignHiddenLabels(book, studentIds) {
  const fresh = [...new Set(studentIds.map(Number))].filter(
    (id) => Number.isFinite(id) && book.byStudent[String(id)] == null
  );
  if (!fresh.length) return false;
  fresh.sort(
    (a, b) => hiddenLabelHash(book.seed, a) - hiddenLabelHash(book.seed, b) || a - b
  );
  for (const id of fresh) {
    book.byStudent[String(id)] = book.next;
    book.next += 1;
  }
  return true;
}

/**
 * Label book for this run from localStorage, or a new one.
 * @param {string} run ``run_key`` from the responses reply.
 */
function loadHiddenLabelBook(run) {
  try {
    const saved = JSON.parse(localStorage.getItem(HIDE_LABELS_KEY) || "null");
    if (
      saved &&
      saved.run === String(run || "") &&
      saved.byStudent &&
      typeof saved.byStudent === "object"
    ) {
      return saved;
    }
  } catch (_) {
    /* a bad blob starts a new book */
  }
  return newHiddenLabelBook(run);
}

/**
 * Keep the labels for reloads and other tabs.
 * @param {any} book
 */
function saveHiddenLabelBook(book) {
  try {
    localStorage.setItem(HIDE_LABELS_KEY, JSON.stringify(book));
  } catch (_) {
    /* private mode: labels last for this page only */
  }
}

/**
 * Checkbox state in the list now, so a repaint keeps unsaved ticks.
 * @param {Element} host
 * @returns {Map<number, boolean>}
 */
function currentResponseTicks(host) {
  const ticks = new Map();
  host.querySelectorAll("[data-response-student]").forEach((input) => {
    ticks.set(Number(input.getAttribute("data-response-student")), Boolean(input.checked));
  });
  return ticks;
}

/**
 * Blur the Class List behind the dialog while names are hidden.
 */
function syncHiddenNamesBackdrop() {
  const dialog = $("live-responses-dialog");
  const open = Boolean(dialog && dialog.open);
  document.body?.classList.toggle("is-response-names-hidden", hideResponseNames && open);
}

/**
 * Render response rows in the same alphabetical/team order as Class list.
 *
 * With Hide names on, each student keeps one label for the run and rows
 * sort by label inside each team, so row order does not follow A-Z.
 * @param {any[]} responses
 * @param {boolean} [keepTicks] Keep the checkboxes as they are now.
 */
function paintQuestionResponses(responses, keepTicks) {
  const host = $("live-responses-list");
  if (!host) return;
  const rows = Array.isArray(responses) ? responses : [];
  lastResponseRows = rows;
  const hidden = hideResponseNames;
  // MCK-155 gate MED-1: with Hide key on, no Correct/Incorrect per row.
  const keyHidden = hideKeyOn();
  host.classList.toggle("is-names-hidden", hidden);
  const ticks = keepTicks ? currentResponseTicks(host) : null;
  const book = hidden ? responseLabelBook || newHiddenLabelBook("") : null;
  if (book) {
    responseLabelBook = book;
    const ids = rows
      .filter((row) => row.student_id != null)
      .map((row) => Number(row.student_id));
    if (assignHiddenLabels(book, ids)) saveHiddenLabelBook(book);
  }
  const labelOf = (row) => Number(book?.byStudent[String(Number(row.student_id))] || 0);
  const isTicked = (row) => {
    const id = Number(row.student_id);
    if (ticks && ticks.has(id)) return ticks.get(id);
    return Boolean(Number(row.awarded_points || 0));
  };
  let guestOrdinal = 0;
  const byStudent = new Map(
    rows
      .filter((row) => row.student_id != null)
      .map((row) => [Number(row.student_id), row])
  );
  const groups = classListRosterOrder(projectedClassListStudents());
  const chunks = [];
  for (const group of groups) {
    const groupRows = group.students
      .map((student) => byStudent.get(Number(student.id)))
      .filter(Boolean);
    if (hidden) groupRows.sort((a, b) => labelOf(a) - labelOf(b));
    if (!groupRows.length) continue;
    if (group.name) {
      chunks.push(
        `<h3 class="live-response-team" style="--team:${escapeHtml(group.color || "#64748b")}">${escapeHtml(group.name)}</h3>`
      );
    }
    chunks.push(
      ...groupRows.map(
        // Gate N-1: ticks and "+1" given before Hide key sit on exactly
        // the right rows, so with Hide key on they are not shown (the tick
        // state is kept for when the key comes back).
        (row) => `<label class="live-response-row">
          <input type="checkbox" data-response-student="${Number(row.student_id)}"${
            isTicked(row) ? " checked" : ""
          }${keyHidden ? ' class="is-key-tick" tabindex="-1" aria-hidden="true"' : ""}>
          <span class="live-response-name">${escapeHtml(responseRowLabel(row, labelOf(row), hidden))}</span>
          <span class="live-response-answer">${escapeHtml(row.answer || "—")}</span>
          <span class="live-response-mark">${
            keyHidden ? "Answered" : row.correct === true ? "Correct" : row.correct === false ? "Incorrect" : "Answered"
          }</span>
          <span class="live-response-points">${
            !keyHidden && row.awarded_points ? `+${escapeHtml(row.awarded_points)}` : ""
          }</span>
        </label>`
      )
    );
  }
  for (const row of rows.filter((item) => item.student_id == null)) {
    chunks.push(
      `<div class="live-response-row"><span></span><span class="live-response-name">${escapeHtml(responseRowLabel(row, ++guestOrdinal, hidden))}</span><span class="live-response-answer">${escapeHtml(row.answer || "—")}</span><span class="live-response-mark">Guest</span><span></span></div>`
    );
  }
  host.innerHTML =
    chunks.join("") || `<p class="hint compact">No responses yet.</p>`;
}

/**
 * Keyed group multiple choice still uses Responses and points.
 *
 * Group submit and group consensus hide that control. A multiple-choice
 * card with one answer key is the exception, on every course: after Close
 * or Reveal the teacher uses the same award dialog as an individual question.
 *
 * @param {any} item
 * @param {any} card
 * @param {boolean} hasAnswerKey
 * @returns {boolean}
 */
function liveGroupMcKeepsResponsePoints(item, card, hasAnswerKey) {
  return Boolean(hasAnswerKey) && liveQuestionIsMultipleChoice(item, card);
}

/**
 * Group MC reuses the individual Close / Minimize footer. Group rank and
 * consensus keep their own reveal controls.
 *
 * @param {any} item
 * @param {any} card
 * @returns {boolean}
 */
function liveGroupMcUsesIndividualFooter(item, card) {
  return liveQuestionIsMultipleChoice(item, card) && !liveQuestionIsRank(item, card);
}

/**
 * True when a teacher card has exactly one authored answer key.
 * Keyed MC and keyed numeric qualify; polls and keyless numeric do not.
 * @param {any} card
 * @returns {boolean}
 */
function liveQuestionHasSingularKey(card) {
  const item = card && typeof card === "object" ? card.item || card : {};
  const raw =
    item.correct_answer ??
    card?.correct_answer ??
    item.key ??
    card?.key;
  if (Array.isArray(raw)) {
    return raw.filter((value) => String(value ?? "").trim() !== "").length === 1;
  }
  return raw != null && String(raw).trim() !== "";
}

/**
 * Label the award buttons with a question's live points, or +1.
 * @param {number} amount
 */
function paintAwardButtonLabels(amount) {
  const dialog = $("live-responses-dialog");
  if (!(dialog instanceof HTMLElement)) return;
  const points = Number.isFinite(amount) && amount !== 0 ? amount : 1;
  const token = Number.isInteger(points) ? String(points) : String(points);
  const labels = {
    answered: `+${token} Everyone who answered`,
    correct: `+${token} Everyone correct`,
    manual: `+${token} Selected`,
  };
  for (const [key, label] of Object.entries(labels)) {
    const button = dialog.querySelector(`[data-response-select="${key}"]`);
    if (button instanceof HTMLButtonElement) button.textContent = label;
  }
  const commit = dialog.querySelector("[data-response-commit]");
  if (commit instanceof HTMLButtonElement) {
    commit.textContent = points === 1 ? "Award Points" : `Award +${token}`;
  }
}

/**
 * Fetch and open the ephemeral response viewer for one prompt.
 * @param {number} promptId
 * @param {string} title
 * @param {string} questionType
 * @param {boolean} [hasAnswerKey]
 */
async function openQuestionResponses(promptId, title, questionType, hasAnswerKey) {
  const sessionId = liveSessionId || readLiveSessionId();
  if (!sessionId || !promptId) return;
  const result = await api(responsesUrl(sessionId, promptId, hideResponseNames));
  openResponsePromptId = promptId;
  responseLabelBook = loadHiddenLabelBook(result.run_key || `session-${sessionId}`);
  const heading = $("live-responses-title");
  if (heading) heading.textContent = title || "Responses";
  paintAwardButtonLabels(openAwardAmount);
  paintQuestionResponses(result.responses);
  const dialog = $("live-responses-dialog");
  const correct = dialog?.querySelector('[data-response-select="correct"]');
  const keyed =
    questionType === "mc" ||
    Boolean(hasAnswerKey) ||
    (Array.isArray(result.responses) &&
      result.responses.some((row) => row && row.correct != null));
  if (correct instanceof HTMLButtonElement) {
    correct.disabled = !keyed;
    correct.title = keyed
      ? ""
      : "Polls and numeric questions have no answer key.";
    correct.hidden = hideKeyOn();
  }
  dialog?.classList.toggle("is-key-hidden", hideKeyOn());
  if (dialog instanceof HTMLDialogElement && !dialog.open) dialog.showModal();
  syncHiddenNamesBackdrop();
}

/**
 * Responses URL. ``hide_names=1`` asks the server to leave names out.
 * @param {number} sessionId
 * @param {number} promptId
 * @param {boolean} hidden
 * @returns {string}
 */
function responsesUrl(sessionId, promptId, hidden) {
  const base = `/api/live-sessions/${sessionId}/questions/${promptId}/responses`;
  return hidden ? `${base}?hide_names=1` : base;
}

/**
 * Turn Hide names on or off and repaint the open list, keeping ticks.
 *
 * Turning it off refetches, because the hidden reply has no names.
 * @param {boolean} on
 * @param {{store?: boolean}} [options] ``store`` writes localStorage.
 */
async function setHideResponseNames(on, options = {}) {
  hideResponseNames = Boolean(on);
  const toggle = $("live-hide-names");
  if (toggle instanceof HTMLInputElement) toggle.checked = hideResponseNames;
  if (options.store) {
    localStorage.setItem(HIDE_NAMES_KEY, hideResponseNames ? "1" : "0");
  }
  syncQuietStripSuppressed();
  syncHiddenNamesBackdrop();
  const dialog = $("live-responses-dialog");
  const sessionId = liveSessionId || readLiveSessionId();
  if (!hideResponseNames && dialog?.open && openResponsePromptId && sessionId) {
    try {
      const result = await api(responsesUrl(sessionId, openResponsePromptId, false));
      paintQuestionResponses(result.responses, true);
      return;
    } catch (_) {
      /* keep the painted rows; names come back on the next open */
    }
  }
  paintQuestionResponses(
    hideResponseNames
      ? lastResponseRows.map((row) => ({ ...row, name: "", character: null }))
      : lastResponseRows,
    true
  );
}

/**
 * Refresh the Questions pane: slot chips, lifecycle cards, minted Artifact, then hide relics.
 * Leftover Meet/Join/cons stems and 0/0 bars belong on cards, not this pane.
 * @param {any} [media]
 */
function paintQuestionArtifact(media) {
  if (media && typeof media === "object") {
    lastActiveMedia = media;
    paintGroupSetupSurfaces();
  }
  paintLiveSlotPicks();
  paintLiveQuestionCards();
  isBlankOverlayLivePage();
  hideLiveQuestionBody();
  hideTeamsSparkCard();
  paintMeetChainChrome();
  const status = $("question-artifact-status");
  const flag = $("question-artifact-flag");
  if (status) {
    status.hidden = true;
    status.textContent = "";
  }
  if (flag) {
    flag.hidden = true;
    flag.textContent = "";
  }
}

/**
 * Hide leftover Meet chain chrome. The teammate poll is an individual card.
 */
function paintMeetChainChrome() {
  const chrome = $("meet-chain-chrome");
  if (chrome) chrome.hidden = true;
  const host = $("meet-poll-totals");
  if (host) host.hidden = true;
  const dots = $("meet-chain-dots");
  if (dots) dots.innerHTML = "";
  const classEl = $("meet-poll-class");
  if (classEl) classEl.innerHTML = "";
  const teamsEl = $("meet-poll-teams");
  if (teamsEl) teamsEl.innerHTML = "";
}

/**
 * Compact poll bars from a label→count map (no soft-count line).
 * @param {Record<string, number>} counts
 * @returns {string}
 */
function countsToBarHtml(counts) {
  const keys = Object.keys(counts || {});
  const total = keys.reduce((sum, key) => sum + Number((counts || {})[key] || 0), 0);
  if (!keys.length) return `<span class="mc-reveal-meta">waiting</span>`;
  return keys
    .map((label) => {
      const count = Number((counts || {})[label] || 0);
      const pct = total ? Math.round((100 * count) / total) : 0;
      const safe = String(label || "").replace(/</g, "&lt;");
      return `<div class="mc-reveal-row"><p class="mc-reveal-label">${safe}</p><span class="mc-reveal-meta">${pct}%</span><span class="mc-reveal-track"><span class="mc-reveal-fill" style="width:${pct}%"></span></span></div>`;
    })
    .join("");
}

/**
 * Live Meet totals: whole-class plus each renamed team.
 * @param {string} step
 * @param {Record<string, string>} bag
 * @param {Record<string, number>} classCounts
 */
function paintMeetPollTotals(step, bag, classCounts) {
  paintMeetChainChrome();
  return;
  const host = $("meet-poll-totals");
  const classEl = $("meet-poll-class");
  const teamsEl = $("meet-poll-teams");
  if (!host) return;
  if (step === "C") {
    host.hidden = true;
    return;
  }
  host.hidden = false;
  if (classEl) {
    classEl.innerHTML = `<span class="meet-poll-kicker">Class-wide</span>${countsToBarHtml(
      classCounts
    )}`;
  }
  if (!teamsEl) return;
  const teams = assignedRosterTeams();
  if (!teams.length) {
    teamsEl.innerHTML = "";
    return;
  }
  teamsEl.innerHTML = teams
    .map((team) => {
      const memberIds = new Set((team.members || []).map((row) => Number(row.id)));
      const counts = {};
      Object.entries(bag || {}).forEach(([key, choice]) => {
        const sid = Number(String(key).replace(/^student:/, ""));
        if (!memberIds.has(sid)) return;
        const label = String(choice || "").trim();
        if (!label) return;
        counts[label] = (counts[label] || 0) + 1;
      });
      const name = String(team.name || "Team").trim() || "Team";
      return `<p class="meet-poll-team"><span class="meet-poll-kicker">Team · ${escapeHtml(
        name
      )}</span>${countsToBarHtml(counts)}</p>`;
    })
    .join("");
}

/**
 * Flag the current stage; left panes stay mounted. Advance never collapses left.
 * @param {string} name
 * @param {{scroll?: boolean, forceScroll?: boolean, scrollTarget?: HTMLElement|null, scrollBlock?: ScrollLogicalPosition}} [opts]
 */
function showPanel(name, opts = {}) {
  const prevStep = currentStep;
  currentStep = name === "live" ? "score" : name;
  const locked = isScoringLive();
  scoringLocked = locked;
  hideError("#ap-overlay-error");
  lockClassListPane();
  syncTeamFlowVisibility();

  document.querySelectorAll(".ap-panel[data-step]").forEach((el) => {
    const step = el.dataset.step || "";
    const isCurrent = step === currentStep || (currentStep === "score" && step === "score");
    const isValidate = step === "validate";
    el.classList.toggle("is-current", isCurrent);
    el.classList.toggle("is-locked", locked && step !== "score" && step !== "validate");
    if (isValidate) {
      const hide = currentStep !== "validate";
      el.hidden = hide;
      el.classList.toggle("hidden", hide);
    } else {
      el.hidden = false;
      el.classList.remove("hidden", "is-collapsed");
    }
  });

  if (name === "gamify" && !trackMode) {
    selectTrackMode("individual");
  }
  paintTeacherShell();
  paintHeaderDate();
  paintQuestionArtifact();
  updateStepSummaries();

  const shouldScroll =
    opts.scroll !== false &&
    (Boolean(opts.forceScroll) || prevStep !== currentStep);
  if (shouldScroll) {
    scrollActiveTrackStepIntoView(opts.scrollTarget || null, opts.scrollBlock || "start");
  }
}

/**
 * Enable Assign / Track / Rename from team count (min 1 = no teams).
 */
function syncTeamFlowVisibility() {
  const team = currentTeamCount() > 1;
  trackMode = team ? "team" : "individual";
  const rounds = $("ap-panel-rounds");
  if (rounds) {
    rounds.hidden = false;
    rounds.removeAttribute("hidden");
  }
  paintTeamsStripEnabled();
  syncScoreboardPreview();
  renderTeamsPanel();
}

/**
 * Refresh collapsed-step summary labels.
 */
function updateStepSummaries() {
  const att = $("ap-att-summary");
  if (att) {
    const n = selectedPresent().length;
    const late = sessionLateIds.size;
    att.textContent = n
      ? `${n} present${late ? ` · ${late} late` : ""}`
      : "";
  }
  const gamify = $("ap-gamify-summary");
  if (gamify) {
    gamify.textContent =
      trackMode === "team" ? "Team" : trackMode === "individual" ? "Individual" : "";
  }
  const teams = $("ap-teams-summary");
  if (teams) {
    const n = (overlayState?.teams || []).filter((t) => t.name !== "Class").length;
    teams.textContent = n ? `${n} teams · ${lastAssignMode || ""}` : "";
  }
  const names = $("ap-names-summary");
  if (names) {
    const list = (overlayState?.teams || []).map((t) => t.name).filter(Boolean);
    names.textContent = list.length ? list.join(", ") : "";
  }
  const rounds = $("ap-rounds-summary");
  if (rounds) {
    const label =
      ROUND_KIND_OPTIONS.find((option) => option.kind === draftRound.kind)?.label ||
      draftRound.kind;
    rounds.textContent = `Round ${setupRoundNumber} · ${label}`;
  }
  const score = $("ap-score-summary");
  if (score && isScoringLive()) {
    const game = overlayState?.game || {};
    score.textContent = game.round_title
      ? `Round ${game.round || 1} · ${game.round_title}`
      : "Live";
  }
}

/**
 * Navigate away from Track Live Class after quit/end.
 */
function closeOverlay() {
  pendingAction = null;
  pendingTeam = null;
  liveStamp = "";
  stopLiveSessionPolling();
}

/**
 * Discard open setup/live game, end the live-class session, and leave the tab.
 */
async function cancelOverlay() {
  try {
    await api(`/api/classes/${classId}/game/cancel`, { method: "POST", body: "{}" });
  } catch (_) {
    /* still leave */
  }
  resetGamePointsVer();
  stopLiveSessionPolling();
  liveSessionId = 0;
  liveRunKey = "";
  if (root) root.dataset.liveRunKey = "";
  sessionPresentIds = new Set();
  sessionLateIds = new Set();
  closeOverlay();
  location.href = `/staff/class/${classId}?tab=ap&view=attendance`;
}

/**
 * Resolve live_session_id from the page URL or ap-root dataset.
 * @returns {number}
 */
function readLiveSessionId() {
  const fromData = Number(root?.dataset.liveSessionId || 0);
  if (Number.isFinite(fromData) && fromData > 0) return fromData;
  const fromQuery = Number(new URLSearchParams(location.search).get("live_session_id") || 0);
  return Number.isFinite(fromQuery) && fromQuery > 0 ? fromQuery : 0;
}

/**
 * Drop a live-tab session id that is not the active class.
 *
 * The course page stamps the latest session onto ``data-live-session-id``,
 * including an ended one. Resume treated that id, plus a leftover game
 * status or ``class_set``, as an in-progress class: the overlay opened and
 * the rail landed on page one before the teacher could use the calendar
 * or settings. An active class always has a join code. Without one, Start
 * must mint a new session.
 */
function releaseInactiveLiveSession() {
  if (String(root?.dataset.liveCode || "").trim()) return;
  liveSessionId = 0;
  if (root) root.dataset.liveSessionId = "";
}

/**
 * Remember the minted live run key for the New chip.
 * A blank value is ignored so a light poll cannot clear a known run.
 * @param {unknown} raw
 */
function noteLiveRunKey(raw) {
  const key = String(raw || "").trim();
  if (!key) return;
  liveRunKey = key;
  if (root) root.dataset.liveRunKey = key;
}

/**
 * Open the narrow Zoom-share live overlay for the current session.
 * @param {Window|null} [reservedWin]
 * @returns {Window|null}
 */
function ensureLiveSessionOverlay(reservedWin = null) {
  const id = liveSessionId || readLiveSessionId();
  if (!id) return null;
  liveSessionId = id;
  const win = openLiveSessionOverlay(id, reservedWin || null, { classId });
  setJoinStripVisible(!win);
  return win;
}

/**
 * Open the join strip from the banner code chip (the only open affordance).
 * @param {MouseEvent|Event} [event]
 * @returns {Window|null}
 */
function openJoinStrip(event) {
  if (event) event.preventDefault();
  const reservedWin = reserveLiveSessionOverlay();
  return ensureLiveSessionOverlay(reservedWin);
}

/**
 * Show or hide the Attendance soft-reopen link when the overlay popup was blocked.
 * @param {boolean} show
 */
function setJoinStripVisible(show) {
  const strip = $("ap-join-strip");
  if (strip) strip.hidden = !show;
}

/**
 * Normalize a live join code for display and clipboard copy.
 * @param {unknown} code
 * @returns {string}
 */
function copyableJoinCode(code) {
  return String(code || "").trim().toUpperCase().replace(/\s+/g, "");
}

/**
 * Pull a session join code from a live-session API payload.
 * @param {any} payload
 * @returns {string}
 */
function joinCodeFromPayload(payload) {
  return copyableJoinCode(
    payload?.code ||
      payload?.session?.session_code ||
      payload?.live_session?.session_code ||
      ""
  );
}

/**
 * Show or hide the in-tab join-code billboard while a session is active.
 * @param {unknown} code
 * @param {{ ended?: boolean }} [opts]
 */

/**
 * Build the course + lesson token shown beside the join code (e.g. MCF3M M1C3).
 * @returns {string}
 */
function liveLessonBadgeText() {
  const course = String(root?.dataset.ontarioCode || "").trim().toUpperCase();
  const module = String(
    teacherState.live_module || $("live-module-select")?.value || "M1"
  ).toUpperCase();
  const slot = String(
    teacherState.live_slot || $("live-class-select")?.value || "C1"
  ).toUpperCase();
  const lesson = `${module}${slot}`;
  return course ? `${course} ${lesson}` : lesson;
}

/**
 * Paint the course/lesson chip in the live header join area.
 */
function paintLiveLessonBadge() {
  const el = $("live-lesson-badge");
  if (!(el instanceof HTMLElement)) return;
  el.textContent = liveLessonBadgeText();
}

function paintJoinBillboard(code, opts = {}) {
  paintLiveLessonBadge();
  const board = $("ap-join-billboard");
  const codeEl = $("ap-join-billboard-code");
  const raw = opts.ended ? "" : copyableJoinCode(code);
  const show = Boolean(raw) && !opts.ended;
  if (codeEl) codeEl.textContent = show ? raw : "····";
  if (board) board.hidden = !show;
  if (root && show) root.dataset.liveCode = raw;
  else if (root && !show) delete root.dataset.liveCode;
  if (!show) {
    const copied = $("ap-join-billboard-copied");
    if (copied) copied.hidden = true;
  }
}

/**
 * Copy the in-tab join code and flash brief confirmation.
 * @returns {Promise<void>}
 */
async function copyJoinBillboardCode() {
  const code = copyableJoinCode($("ap-join-billboard-code")?.textContent || "");
  if (!code || code === "····" || code === "—") return;
  try {
    await navigator.clipboard.writeText(code);
  } catch {
    const area = document.createElement("textarea");
    area.value = code;
    area.setAttribute("readonly", "");
    area.style.position = "fixed";
    area.style.left = "-9999px";
    document.body.appendChild(area);
    area.select();
    try {
      document.execCommand("copy");
    } finally {
      area.remove();
    }
  }
  const copied = $("ap-join-billboard-copied");
  const btn = $("ap-join-billboard-copy");
  if (copied) copied.hidden = false;
  if (btn) btn.textContent = "Copied";
  if (joinBillboardCopyTimer) window.clearTimeout(joinBillboardCopyTimer);
  joinBillboardCopyTimer = window.setTimeout(() => {
    if (copied) copied.hidden = true;
    if (btn) btn.textContent = "Copy";
  }, 1600);
}

/**
 * Stop polling live-session attendees.
 * A late poll ``finally`` must not start the loop again.
 */
function stopLiveSessionPolling() {
  sessionPollStopped = true;
  if (sessionPollTimer) {
    window.clearTimeout(sessionPollTimer);
    sessionPollTimer = null;
  }
  sessionPollMs = 0;
  clearReconnectFeelTimers();
  if (staffNewsWire) {
    staffNewsWire.stop();
    staffNewsWire = null;
  }
}

/**
 * Schedule the next staff /state. Busy delays use backoff, never 0.
 */
function scheduleLiveSessionPoll() {
  if (sessionPollStopped) return;
  if (!liveSessionId && !readLiveSessionId()) return;
  if (sessionPollTimer) window.clearTimeout(sessionPollTimer);
  const ms = scheduledPollDelayMs(pollBackoffMs, desiredSessionPollMs());
  sessionPollMs = ms;
  sessionPollTimer = window.setTimeout(() => {
    sessionPollTimer = null;
    void pollLiveSessionAttendees();
  }, ms);
}

/**
 * Slow fallback while LiveNewsWire is the tap. Not a 1–2s stampede.
 * A staff tab without an open stream (shed at the stream cap, or
 * reconnecting) hears no join or answer postcard, so it polls faster.
 * @returns {number}
 */
function desiredSessionPollMs() {
  return fallbackPollMs(staffNewsWire);
}

/**
 * Start the session poll when nothing is waiting.
 * Does not pull a pending backoff timer forward to 0.
 */
function syncLiveSessionPolling() {
  if (sessionPollStopped) return;
  if (!liveSessionId && !readLiveSessionId()) return;
  if (sessionPollTimer || sessionPollInFlight) return;
  scheduleLiveSessionPoll();
}

/**
 * Sync ClassList to students currently in the live session (join and leave).
 * Same presence channel updates TEAMS max (= presentCount) and the
 * division-strength meter on JOIN and TEAMS. No second poll.
 * After scoring starts, refresh game state so late joiners appear on teams.
 * @param {Iterable<number>} ids
 * @param {Array<{student_id?:number,mood?:string}>} [attendees]
 */
async function applySessionPresentTicks(ids, attendees) {
  const next = new Set([...ids].map(Number).filter((n) => Number.isFinite(n) && n > 0));
  const prevSize = sessionPresentIds.size;
  sessionPresentIds = next;
  if (Array.isArray(attendees) && overlayState?.students) {
    const moodById = new Map(
      attendees
        .map((row) => [Number(row.student_id), row.mood || null])
        .filter(([sid]) => Number.isFinite(sid) && sid > 0)
    );
    for (const student of overlayState.students) {
      const sid = Number(student.id);
      if (moodById.has(sid)) student.mood = moodById.get(sid);
      const key = String(sid);
      if (Object.prototype.hasOwnProperty.call(sessionGamePoints, key)) {
        student.game_points = sessionGamePoints[key];
        student.session_points = sessionGamePoints[key];
      }
      if (Object.prototype.hasOwnProperty.call(sessionCareerTotals, key)) {
        student.career_total = sessionCareerTotals[key];
      }
    }
  }
  renderAttendanceList();
  updateStepSummaries();
  setNTeams(currentTeamCount());

  if (isScoringLive() && next.size > prevSize) {
    try {
      overlayState = await api(`/api/classes/${classId}/game`);
      liveStamp = "";
      openLiveScoring(overlayState, { stayOnScore: true });
      notifyAttendanceRefresh();
    } catch (_) {
      /* keep polling */
    }
  }
}

/**
 * Apply a teacher-state patch locally before the POST returns.
 * @param {Record<string, unknown>} body
 * @returns {typeof teacherState}
 */
function optimisticTeacherState(body) {
  if (body.advance) {
    const delta = body.advance === "next" ? 1 : -1;
    const idx = TEACHER_STAGES.indexOf(teacherState.stage);
    const next =
      TEACHER_STAGES[
        Math.max(0, Math.min(TEACHER_STAGES.length - 1, idx + delta))
      ];
    return { ...teacherState, stage: next };
  }
  return { ...teacherState, ...body };
}

/**
 * Show or hide one Retry control. Author ``button`` CSS overrides the
 * ``hidden`` attribute, so the ``hidden`` class is required too.
 * @param {HTMLElement | null} retry
 * @param {boolean} visible
 */
function setRetryControlVisible(retry, visible) {
  if (!(retry instanceof HTMLElement)) return;
  retry.hidden = !visible;
  retry.classList.toggle("hidden", !visible);
}

/**
 * True for a short window after the tab wakes or returns from bfcache.
 * @returns {boolean}
 */
function staffVisibilityResumedRecently() {
  return staffResumedAt > 0 && Date.now() - staffResumedAt < STAFF_VISIBILITY_RESUME_MS;
}

/**
 * Allowlisted reason for the strip that is about to paint.
 * Error text is not copied onto the episode.
 * @param {unknown} err
 * @param {{timeout?: boolean, busy?: boolean, slowPoll?: boolean}} [extra]
 * @returns {string}
 */
function staffReconnectCause(err, extra) {
  const hint = extra && typeof extra === "object" ? extra : {};
  return classifyStaffReconnectCause(err, {
    timeout: Boolean(hint.timeout),
    busy: Boolean(hint.busy),
    slowPoll: Boolean(hint.slowPoll),
    streamClosed: staffStreamClosedHint,
    visibilityResume: staffVisibilityResumedRecently(),
  });
}

/**
 * Paint the one soft strip. Does not touch the question stack or reload.
 * A visible strip opens one Sentry episode. Hiding it logs that episode.
 * @param {"ok"|"pending"|"busy"|"stuck"} mode
 * @param {string} message
 * @param {boolean} showRetry
 */
function paintStaffReconnect(mode, message, showRetry) {
  const el = $("live-reconnect");
  const copy = el?.querySelector(".live-reconnect-copy");
  const retry = $("live-reconnect-retry");
  if (mode === "ok") {
    if (el instanceof HTMLElement) el.hidden = true;
    if (copy) copy.textContent = "Reconnecting…";
    setRetryControlVisible(retry, false);
    if (el instanceof HTMLElement) staffReconnectLog.hidden();
    staffReconnectNextCause = "";
    return;
  }
  if (el instanceof HTMLElement) el.hidden = false;
  if (copy) copy.textContent = message;
  setRetryControlVisible(retry, showRetry);
  if (!(el instanceof HTMLElement)) {
    staffReconnectNextCause = "";
    return;
  }
  if (!staffReconnectNextCause && mode === "pending") {
    staffReconnectNextCause = staffReconnectCause(null, { slowPoll: true });
  }
  const cause = staffReconnectNextCause;
  staffReconnectNextCause = "";
  staffReconnectLog.shown(cause, classId);
}

/**
 * Clear pending/stuck timers. Does not hide a line that is already showing.
 */
function clearReconnectFeelTimers() {
  if (reconnectPendingTimer) window.clearTimeout(reconnectPendingTimer);
  if (reconnectStuckTimer) window.clearTimeout(reconnectStuckTimer);
  reconnectPendingTimer = 0;
  reconnectStuckTimer = 0;
}

/**
 * After 4s without a good frame, swap the line for user-tap Retry.
 */
function armStaffStuckTimer() {
  if (reconnectStuckTimer) window.clearTimeout(reconnectStuckTimer);
  if (!staffOutageStartedAt) return;
  const wait = Math.max(0, RECONNECT_STUCK_MS - (Date.now() - staffOutageStartedAt));
  reconnectStuckTimer = window.setTimeout(() => {
    reconnectStuckTimer = 0;
    if (!staffOutageStartedAt) return;
    paintStaffReconnect("stuck", reconnectCopy("stuck"), true);
  }, wait);
}

/**
 * Hide the strip and return the automatic poll to the healthy interval.
 */
/**
 * Clear staff reconnect chrome (MCK-596 backoff resets only after two fast polls).
 * @param {{resetBackoff?: boolean}} [opts]
 */
function clearStaffOutage(opts = {}) {
  staffOutageStartedAt = 0;
  if (opts.resetBackoff) {
    pollBackoffMs = 0;
    staffPollFastStreak = 0;
  }
  if (staffDelayNoteTimer) window.clearTimeout(staffDelayNoteTimer);
  staffDelayNoteTimer = 0;
  clearReconnectFeelTimers();
  paintStaffReconnect("ok", "", false);
  syncStaffDataDelayNote();
  paintGroupPollFeel("ok");
}

/**
 * Muted delay note for the teacher shell (not the projector overlay).
 * @param {boolean} visible
 */
/**
 * Paint the muted teacher delay note (not on the projector overlay).
 * @param {boolean} visible
 * @param {number} [now]
 */
function paintStaffDataDelayNote(visible, now = Date.now()) {
  const el = $("live-data-delay");
  if (!(el instanceof HTMLElement)) return;
  if (!visible) {
    el.hidden = true;
    return;
  }
  const busy = $("live-reconnect");
  if (busy instanceof HTMLElement && !busy.hidden) {
    el.hidden = true;
    return;
  }
  el.hidden = false;
  const copy = el.querySelector(".live-data-delay-copy");
  if (copy) copy.textContent = teacherDelayNoteCopy(staffStaleSince, now);
}

/**
 * Mark staff counts as stale (busy / error / missed frame).
 * @param {number} [now]
 */
function markStaffLiveDataStale(now = Date.now()) {
  staffStaleSince = markLiveDataStale(staffStaleSince, now);
  syncStaffDataDelayNote(now);
}

/**
 * Fresh staff ``/state`` applied — hide delay note (respect ~2s min visible).
 * @param {number} [now]
 */
function markStaffLiveFrameFresh(now = Date.now()) {
  staffLastFreshFrameAt = now;
  if (!staffStaleSince) return;
  const plan = staleIndicatorHidePlan(staffDelayNoteShownAt, now);
  const clearStale = () => {
    if (staffStaleHideTimer) window.clearTimeout(staffStaleHideTimer);
    staffStaleHideTimer = 0;
    staffStaleSince = 0;
    staffDelayNoteShownAt = 0;
    syncStaffDataDelayNote(now);
  };
  if (plan.hideNow) clearStale();
  else staffStaleHideTimer = window.setTimeout(clearStale, plan.deferMs);
}

/**
 * Arm or hide the teacher delay note after ``TEACHER_DELAY_NOTE_MS``.
 */
function syncStaffDataDelayNote(now = Date.now()) {
  if (staffDelayNoteTimer) window.clearTimeout(staffDelayNoteTimer);
  staffDelayNoteTimer = 0;
  if (!staffStaleSince) {
    paintStaffDataDelayNote(false, now);
    return;
  }
  const show = staleIndicatorShouldShow(
    staffStaleSince,
    now,
    TEACHER_DELAY_NOTE_MS,
  );
  if (!show) {
    paintStaffDataDelayNote(false, now);
    return;
  }
  if (!staffDelayNoteShownAt) staffDelayNoteShownAt = now;
  paintStaffDataDelayNote(true, now);
}

/**
 * Record a successful staff /state RTT (MCK-596).
 * @param {number} rttMs
 */
function noteStaffPollRtt(rttMs) {
  const health = applyPollRtt(pollBackoffMs, staffPollFastStreak, rttMs);
  pollBackoffMs = health.backoffMs;
  staffPollFastStreak = health.fastStreak;
  clearStaffOutage({ resetBackoff: health.resetBackoff });
  if (health.slowStep || pollBackoffMs > 0) scheduleLiveSessionPoll();
}

/**
 * Show or hide the live-state strip without touching the deck.
 * A non-busy fault (ended Meet) is one calm line and does not offer Retry.
 * Busy / shed JSON uses the soft strip. This never reloads the page.
 * @param {boolean} visible
 * @param {string} [message]
 */
function setLiveReconnectBanner(visible, message) {
  if (!visible) {
    clearStaffOutage();
    return;
  }
  const text = String(message || "").trim();
  const alreadyShowing = $("live-reconnect") instanceof HTMLElement && !$("live-reconnect").hidden;
  if (!staffReconnectNextCause && !alreadyShowing) {
    staffReconnectNextCause = staffReconnectCause(null, {
      slowPoll: text === reconnectCopy("pending"),
      busy: text !== reconnectCopy("pending"),
    });
  }
  const soft = new Set([
    "",
    reconnectCopy("pending"),
    reconnectCopy("busy"),
    reconnectCopy("stuck"),
    "Reconnecting…",
  ]);
  if (text && !soft.has(text)) {
    paintStaffReconnect("busy", text, false);
    return;
  }
  if (!staffOutageStartedAt) staffOutageStartedAt = Date.now();
  const kind = text === reconnectCopy("pending") ? "inflight" : "busy";
  const mode = reconnectMode(staffOutageStartedAt, Date.now(), kind);
  paintStaffReconnect(mode, reconnectCopy(mode) || "Reconnecting…", mode === "stuck");
  armStaffStuckTimer();
}

/**
 * Lengthen the next automatic /state after busy/503. Never schedules at 0.
 */
/**
 * Lengthen staff poll backoff after busy/503 (MCK-596).
 * @param {number} [retryAfterMs]
 */
function noteStaffPollBusy(retryAfterMs = 0) {
  pollBackoffMs = notePollBusyBackoff(pollBackoffMs, retryAfterMs);
  markStaffLiveDataStale();
  staffPollFastStreak = 0;
  paintStaffDataDelayNote(false);
  setLiveReconnectBanner(true);
  scheduleLiveSessionPoll();
}

/**
 * True when a staff /state that is still waiting on the network should
 * raise the yellow strip. Painting and /results after the response are
 * not a reconnect. ``outageStartedAt`` means the strip is already up.
 * @param {boolean} inFlight
 * @param {boolean} awaitingNetwork
 * @param {number} outageStartedAt
 * @returns {boolean}
 */
function shouldShowStaffReconnectPending(inFlight, awaitingNetwork, outageStartedAt) {
  return Boolean(inFlight) && Boolean(awaitingNetwork) && !outageStartedAt;
}

/**
 * The /state fetch settled. Drawing the snapshot is not a reconnect.
 * A strip that is already up stays up until a calm frame clears it.
 */
function settleStaffPollNetwork() {
  staffPollAwaitingNetwork = false;
  if (reconnectPendingTimer && !staffOutageStartedAt) {
    window.clearTimeout(reconnectPendingTimer);
    reconnectPendingTimer = 0;
  }
}

/**
 * Arm "Reconnecting…" only if this poll is still out and the news stream is down.
 * A slow poll while the stream is open stays quiet. Does not clear a busy line.
 */
function armStaffPendingFeel() {
  if (reconnectPendingTimer) window.clearTimeout(reconnectPendingTimer);
  if (staffOutageStartedAt) {
    armStaffStuckTimer();
    return;
  }
  reconnectPendingTimer = window.setTimeout(() => {
    reconnectPendingTimer = 0;
    if (
      !shouldShowStaffReconnectPending(
        sessionPollInFlight,
        staffPollAwaitingNetwork,
        staffOutageStartedAt
      )
    ) {
      return;
    }
    const wireOpen =
      typeof staffNewsWire !== "undefined" && newsStreamOpen(staffNewsWire);
    if (wireOpen) return;
    staffOutageStartedAt = Date.now() - RECONNECT_PENDING_MS;
    const pendingCopy = staffNewsFetch ? CATCHING_UP_COPY : reconnectCopy("pending");
    paintStaffReconnect("pending", pendingCopy, false);
    armStaffStuckTimer();
  }, RECONNECT_PENDING_MS);
}

/**
 * User Retry: one /state if none is in flight. Does not reload or zero the delay.
 */
function reissueLiveStateOnce() {
  if (sessionPollInFlight) {
    // MCK-192 (b): Retry while a /state hangs cuts it and asks again at once.
    if (sessionPollAbort) {
      sessionPollQueued = { full: Boolean(sessionPollQueued?.full), retryGesture: true };
      staffPollAbortReason = "retry";
      sessionPollAbort.abort();
    }
    return;
  }
  void pollLiveSessionAttendees({ retryGesture: true });
}

/**
 * Clear the slow-poll timers on the consensus strip.
 */
function clearGroupPollFeelTimers() {
  if (groupPollPendingTimer) window.clearTimeout(groupPollPendingTimer);
  if (groupPollFailTimer) window.clearTimeout(groupPollFailTimer);
  groupPollPendingTimer = 0;
  groupPollFailTimer = 0;
}

/**
 * Show one soft pending or fail line above the question list.
 * Pending is armed once per slow poll. Fail keeps a Retry control.
 * @param {"ok"|"pending"|"fail"} mode
 */
function paintGroupPollFeel(mode) {
  const el = $("live-group-poll-feel");
  if (!(el instanceof HTMLElement)) return;
  const copy = el.querySelector(".live-group-poll-feel-copy");
  const retry = $("live-group-poll-retry");
  if (mode === "ok") {
    el.hidden = true;
    el.dataset.state = "ok";
    setRetryControlVisible(retry, false);
    groupPollFeelShown = false;
    return;
  }
  if (mode === "pending") {
    if (groupPollFeelShown) return;
    groupPollFeelShown = true;
    el.hidden = false;
    el.dataset.state = "pending";
    if (copy) copy.textContent = "Updating group status…";
    setRetryControlVisible(retry, false);
    return;
  }
  el.hidden = false;
  el.dataset.state = "fail";
  if (copy) copy.textContent = "Group status did not update.";
  setRetryControlVisible(retry, true);
}

/**
 * Arm pending at 800ms and fail at 4s for the in-flight staff poll.
 */
function armGroupPollFeel() {
  clearGroupPollFeelTimers();
  paintGroupPollFeel("ok");
  groupPollPendingTimer = window.setTimeout(
    () => paintGroupPollFeel("pending"),
    GROUP_POLL_PENDING_MS
  );
  groupPollFailTimer = window.setTimeout(
    () => paintGroupPollFeel("fail"),
    GROUP_POLL_FAIL_MS
  );
}

/**
 * Fetch staff ``/state`` with RTT and ``Retry-After`` for poll backoff (MCK-596).
 * @param {string} path
 * @param {RequestInit} [fetchOpts]
 * @returns {Promise<{data: any, retryAfterMs: number, rttMs: number}>}
 */
async function fetchStaffLiveState(path, fetchOpts = {}) {
  const sent = Date.now();
  const res = await fetch(path, {
    credentials: "same-origin",
    headers: { Accept: "application/json" },
    ...fetchOpts,
  });
  const received = Date.now();
  const retryAfterMs = retryAfterMsFromResponse(res, received);
  const rttMs = received - sent;
  const text = await res.text();
  let data = {};
  if (text) {
    try {
      data = JSON.parse(text);
    } catch {
      throw Object.assign(new Error(text || `HTTP ${res.status}`), {
        retryAfterMs,
        rttMs,
      });
    }
  }
  if (!res.ok || data.ok === false) {
    throw Object.assign(new Error(data.error || `HTTP ${res.status}`), {
      retryAfterMs,
      rttMs,
    });
  }
  return { data, retryAfterMs, rttMs };
}

/**
 * Fetch live-session state and auto-mark present attendees on the roster.
 * One staff /state poll is in flight; a forced tick coalesces behind it.
 * Light polls omit cards and scoreboard until ``state_seq`` moves, and
 * they patch group cards in place. Full ``refreshLifecycleResults`` runs
 * on a full snapshot (publish, close, reveal, or a state_seq that needs
 * the item set). A failed full snapshot retries once with ``?light=1``.
 * @param {{full?: boolean, force?: boolean, quiet?: boolean}} [opts]
 * ``quiet`` is a poll the teacher's own click started. It does not arm
 * the pending Reconnecting strip. Interval and news polls still do.
 */
async function pollLiveSessionAttendees(opts = {}) {
  const id = liveSessionId || readLiveSessionId();
  if (!id) return;
  if (sessionPollInFlight) {
    // A Retry tap does not queue a second /state. News coalesces to one
    // light follow-up. A full snapshot is only when state_seq moved.
    // Interval and news still arm the strip so a quiet poll cannot hide
    // a down server until the 15s abort.
    if (staffPollCoalesceArmsStrip(opts)) armStaffPendingFeel();
    if (opts.fromNews) {
      sessionPollQueued = {
        full: Boolean(sessionPollQueued?.full),
        force: true,
        fromNews: true,
        board: Boolean(opts.board) || Boolean(sessionPollQueued?.board),
        quiet: false,
      };
    } else if (!opts.retryGesture && (opts.force || opts.full)) {
      sessionPollQueued = {
        full: Boolean(opts.full) || Boolean(sessionPollQueued?.full),
        force: true,
        quiet: staffPollQueueIsQuiet(opts, sessionPollQueued),
      };
    }
    return;
  }
  liveSessionId = id;
  sessionPollInFlight = true;
  if (opts.fromNews) staffNewsFetch = true;
  const wantFull = Boolean(opts.full) || staffStateNeedsFull;
  const prevSeq = Number(teacherState.state_seq) || lastGoodStateSeq;
  const deckEpochAtFetch = teacherDeckEpoch;
  staffPollAwaitingNetwork = true;
  if (staffPollShowsPendingStrip(opts)) armStaffPendingFeel();
  // MCK-183: a throw after /state answered is a paint bug. Report it.
  let statePainting = false;
  const pollAbort = typeof AbortController === "function" ? new AbortController() : null;
  sessionPollAbort = pollAbort;
  const pollTimeout = pollAbort
    ? window.setTimeout(() => {
        staffPollAbortReason = "timeout";
        pollAbort.abort();
      }, STAFF_STATE_TIMEOUT_MS)
    : 0;
  const fetchOpts = pollAbort ? { signal: pollAbort.signal } : {};
  let pollRttMs = 0;
  let lastRetryAfterMs = 0;
  try {
    const qs = wantFull ? "" : "?light=1";
    let payload;
    try {
      const first = await fetchStaffLiveState(
        `/api/live-sessions/${id}/state${qs}`,
        fetchOpts
      );
      payload = first.data;
      pollRttMs = first.rttMs;
      lastRetryAfterMs = first.retryAfterMs;
    } catch (err) {
      if (err && typeof err === "object") {
        pollRttMs = Number(err.rttMs) || pollRttMs;
        lastRetryAfterMs = Number(err.retryAfterMs) || lastRetryAfterMs;
      }
      if (!wantFull || pollAbort?.signal.aborted) throw err;
      const message = String(err?.message || err || "");
      if (/busy|503|unavailable|overloaded|locked/i.test(message)) throw err;
      const light = await fetchStaffLiveState(
        `/api/live-sessions/${id}/state?light=1`,
        fetchOpts
      );
      payload = light.data;
      pollRttMs = light.rttMs;
      lastRetryAfterMs = light.retryAfterMs;
    }
    settleStaffPollNetwork();
    statePainting = true;
    // Shed / busy / 503 stays on this document. Do not reload.
    if (payload?.phase === "ended" || payload?.session?.status === "ended") {
      const fault = String(payload?.fault || "").trim();
      clearGroupPollFeelTimers();
      paintGroupPollFeel("ok");
      sessionPollQueued = null;
      if (fault) staffReconnectNextCause = staffReconnectCause(null, { busy: true });
      setLiveReconnectBanner(Boolean(fault), fault);
      paintJoinBillboard("", { ended: true });
      stopLiveSessionPolling();
      return;
    }
    if (
      payload?.error === "state unavailable" ||
      isLiveStateBusy(payload) ||
      String(payload?.fault || "").trim()
    ) {
      clearGroupPollFeelTimers();
      paintGroupPollFeel("ok");
      staffReconnectNextCause = staffReconnectCause(null, { busy: true });
      setLiveReconnectBanner(true);
      noteStaffPollBusy(lastRetryAfterMs);
      return;
    }
    if (!shouldApplyLiveSnapshot(payload, lastGoodStateSeq)) {
      noteStaffPollRtt(pollRttMs);
      markStaffLiveFrameFresh();
      clearStaffOutage();
      return;
    }
    paintJoinBillboard(joinCodeFromPayload(payload));
    noteLiveRunKey(payload?.session?.run_key);
    if (payload?.teacher_state) adoptTeacherState(payload.teacher_state);
    if (payload?.canvas_sync) paintTeacherCanvas(payload.canvas_sync, { source: "poll" });
    if (Array.isArray(payload?.class_list)) adoptClassListRows(payload.class_list);
    if (Array.isArray(payload?.groups)) lastGroups = payload.groups;
    if (Object.prototype.hasOwnProperty.call(payload || {}, "scoreboard")) {
      lastScoreboard = payload.scoreboard || null;
      if (overlayState && typeof overlayState === "object") {
        overlayState.scoreboard = lastScoreboard;
      }
    }
    const applyDeck = staffPollMayApplyDeck(deckEpochAtFetch, teacherDeckEpoch);
    if (applyDeck && Array.isArray(payload?.live_items)) {
      adoptLiveItemsSnapshot(payload.live_items);
    }
    if (applyDeck && Array.isArray(payload?.active_questions)) {
      lastActiveQuestions = payload.active_questions;
    }
    if (payload?.teams_spark !== undefined) {
      lastTeamsSpark = payload.teams_spark || null;
    }
    if (payload?.join_prompt !== undefined) {
      lastJoinPrompt = payload.join_prompt || null;
    }
    if (payload?.active_prompt !== undefined) {
      lastActivePrompt = payload.active_prompt || null;
    }
    if (applyDeck && payload?.live_metadata) lastLiveMetadata = payload.live_metadata;
    if (applyDeck && Array.isArray(payload?.question_cards)) {
      lastQuestionCards = questionCardsFromMetadata(payload.question_cards);
    }
    paintStageRail();
    const rows = Array.isArray(payload?.attendees) ? payload.attendees : [];
    if (Array.isArray(payload?.attendees)) {
      // MCK-119: light /state omits class_list, so the cached rows keep the
      // present flag from the last full snapshot. A join tap (or any light
      // poll) must tick the joiner and untick a leaver from attendees.
      lastClassListFull = overlayClassListPresence(lastClassListFull, rows);
      lastClassList = lastClassListFull;
    }
    const present = rows.filter((row) => !row?.left_at);
    const guests = present.filter((row) => Boolean(row.unmatched) || row.student_id == null);
    sessionGuests = guests.map((row) => ({
      participant_uuid: String(row.participant_uuid || ""),
      codename: String(row.codename || "Guest").trim() || "Guest",
      unmatched: true,
    }));
    syncAllowGuestsCheckbox(
      payload?.allow_unmatched_guests ?? payload?.session?.allow_unmatched_guests
    );
    // An explicit null version means no open game (Quit): forget the old one.
    if (Object.prototype.hasOwnProperty.call(payload || {}, "game_points_ver") && !payload.game_points_ver) {
      resetGamePointsVer();
    }
    const pointsFresh = adoptGamePointsVer(payload?.game_points_ver);
    if (pointsFresh && payload?.game_points && typeof payload.game_points === "object") {
      sessionGamePoints = payload.game_points;
    }
    if (pointsFresh && payload?.career_totals && typeof payload.career_totals === "object") {
      sessionCareerTotals = payload.career_totals;
    }
    await applySessionPresentTicks(
      present.map((row) => Number(row.student_id)),
      present
    );
    if (payload && Object.prototype.hasOwnProperty.call(payload, "google_slides")) {
      adoptPolledGoogleSlides(payload.google_slides);
    }
    paintSlidesMetadata();
    paintStageRail();
    if (wantFull) paintLiveQuestionCards();
    if (payload?.active_media || payload?.session?.active_media) {
      const media = payload?.active_media || payload?.session?.active_media;
      paintActiveMediaStatus(media);
      paintQuestionArtifact(media);
    } else if (
      wantFull &&
      Object.prototype.hasOwnProperty.call(payload || {}, "active_media")
    ) {
      if (liveClassSeedMedia()) paintActiveMediaStatus(null);
      else paintQuestionArtifact(null);
    }
    adoptLifecycleResponseCounts(
      payload?.lifecycle_response_counts,
      payload?.lifecycle_rank_revs,
      payload?.lifecycle_choice_tallies
    );
    applyMcTally(payload?.mc_tally);
    if (!wantFull) adoptLightGroupResults(payload?.group_results);
    if (wantFull) {
      await refreshLifecycleResults();
      ensureC1MediaSeeded();
    }
    const nextSeq = Number(
      payload?.state_seq ?? payload?.teacher_state?.state_seq
    );
    if (Number.isFinite(nextSeq) && nextSeq >= lastGoodStateSeq) {
      lastGoodStateSeq = nextSeq;
      staffNewsWire?.noteSeq(lastGoodStateSeq);
    }
    staffStateNeedsFull = false;
    clearGroupPollFeelTimers();
    paintGroupPollFeel("ok");
    noteStaffPollRtt(pollRttMs);
    markStaffLiveFrameFresh();
    setLiveReconnectBanner(false);
    if (!wantFull && Number.isFinite(nextSeq) && nextSeq !== prevSeq) {
      sessionPollQueued = {
        full: true,
        force: true,
        quiet: staffPollQueueIsQuiet(opts, sessionPollQueued),
      };
    }
  } catch (err) {
    if (statePainting) window.llovesSentryReport?.(err, "staff-state-paint");
    clearGroupPollFeelTimers();
    paintGroupPollFeel("ok");
    if (staffPollAbortReason !== "retry") {
      staffReconnectNextCause = staffReconnectCause(err, {
        timeout: staffPollAbortReason === "timeout",
      });
    }
    setLiveReconnectBanner(true);
    const retryAfterMs =
      err && typeof err === "object" && err.retryAfterMs != null
        ? Number(err.retryAfterMs) || 0
        : lastRetryAfterMs;
    noteStaffPollBusy(retryAfterMs);
  } finally {
    settleStaffPollNetwork();
    if (pollTimeout) window.clearTimeout(pollTimeout);
    if (sessionPollAbort === pollAbort) sessionPollAbort = null;
    sessionPollInFlight = false;
    staffNewsFetch = false;
    const queued = sessionPollQueued;
    sessionPollQueued = null;
    if (queued) return pollLiveSessionAttendees(queued);
    if (!sessionPollStopped && !sessionPollTimer) scheduleLiveSessionPoll();
  }
}

/**
 * Begin polling session joins until End Game / cancel.
 */
/** True after this tab has received a live-stream frame. */
let staffStreamWasOpen = false;
/** Clears ``staffStreamClosedHint`` once the drop is no longer recent. */
let staffStreamHintTimer = 0;
/** How long a stream drop still explains the strip. */
const STAFF_STREAM_CLOSED_MS = 15000;

/**
 * A live-stream frame arrived, so a previous drop no longer explains the strip.
 */
function noteStaffStreamOpen() {
  staffStreamWasOpen = true;
  staffStreamClosedHint = false;
  if (staffStreamHintTimer) {
    window.clearTimeout(staffStreamHintTimer);
    staffStreamHintTimer = 0;
  }
}

/**
 * The EventSource dropped after it had been open.
 * A stream that never opened does not count as closed.
 */
function noteStaffStreamDown() {
  if (!staffStreamWasOpen) return;
  staffStreamWasOpen = false;
  staffStreamClosedHint = true;
  if (staffStreamHintTimer) window.clearTimeout(staffStreamHintTimer);
  staffStreamHintTimer = window.setTimeout(() => {
    staffStreamHintTimer = 0;
    staffStreamClosedHint = false;
  }, STAFF_STREAM_CLOSED_MS);
}

/**
 * Open the session SSE tap. Events light-fetch; they do not reload.
 * @param {number} sessionId
 */
function startStaffNewsWire(sessionId) {
  const sid = Number(sessionId) || 0;
  if (!sid) return;
  if (staffNewsWire && staffNewsWire.sessionId === sid) return;
  if (staffNewsWire) staffNewsWire.stop();
  staffNewsWire = connectLiveNewsWire(sid, {
    onNews(event) {
      noteStaffStreamOpen();
      if (event && event.type === "google_slide") return;
      if (event && event.type === "board_ink") {
        if (teacherBoardPoll && typeof teacherBoardPoll.kick === "function") {
          teacherBoardPoll.kick();
        }
        return;
      }
      if (event && event.type === "board_show") return;
      if (event && event.type === "engagement_self") return;
      if (event && event.type === "surface_show") return;
      if (event && event.type === "results_view") return;
      staffNewsFetch = true;
      const board = newsPaintsBoardInPlace(event);
      void pollLiveSessionAttendees({ fromNews: true, board: board });
    },
    onBusy() {
      // Soft strip only. A wire shed must not white-wipe or reload.
      staffReconnectNextCause = staffReconnectCause(null, { busy: true });
      setLiveReconnectBanner(true);
    },
    onUp() {
      noteStaffStreamOpen();
    },
    onDown() {
      noteStaffStreamDown();
    },
  });
}

function startLiveSessionPolling() {
  stopLiveSessionPolling();
  sessionPollStopped = false;
  pollBackoffMs = 0;
  staffOutageStartedAt = 0;
  startStaffNewsWire(liveSessionId || readLiveSessionId());
  void pollLiveSessionAttendees();
}

$("live-reconnect-retry")?.addEventListener("click", () => {
  reissueLiveStateOnce();
});

$("live-group-poll-retry")?.addEventListener("click", () => {
  paintGroupPollFeel("ok");
  reissueLiveStateOnce();
});

/**
 * postMessage body for the teacher Real-slice iframe (peel X updates both).
 * @param {any} media
 * @param {any} [params]
 */
function staffLiveMediaState(media, params) {
  const row = media || {};
  return {
    source: "lloves-staff-live",
    type: "live-media-state",
    student_controls_unlocked: Boolean(row.student_controls_unlocked),
    param_push: row.param_push || { a: false, b: false, c: false },
    param_frozen: row.param_frozen || { a: true, b: true, c: true },
    reveal_axes: Boolean(row.reveal_axes),
    reveal_lateral: Boolean(row.reveal_lateral),
    allow_3d_limited: Boolean(row.allow_3d_limited),
    show_z_axis: Boolean(row.show_z_axis),
    student_zoom: Number(row.student_zoom ?? 0),
    freeze_zoom: Boolean(row.freeze_zoom),
    surface_transparency: Number(row.surface_transparency ?? 0.75),
    freeze_surface: Boolean(row.freeze_surface),
    student_yaw_range: Number(row.student_yaw_range ?? 0),
    freeze_yaw: Boolean(row.freeze_yaw),
    frozen: Boolean(row.frozen),
    unlock_flags: row.unlock_flags || {},
    params: params || row.params || { a: 1, b: 0, c: 0 },
    artifact: teacherFrameArtifact(row.artifact),
    stem: row.stem || SEED_MEDIA_STEM,
    entry_chip: row.entry_chip || "",
    artifact_kind: row.artifact_kind || "",
    fill_id: row.fill_id || "",
    state_event: row.state_event || "",
    class_size: row.class_size ?? null,
    g: row.g ?? null,
    n: row.n ?? null,
    centre: row.centre ?? null,
    reveal_armed: Boolean(row.reveal_armed),
    prediction_hold: Boolean(row.prediction_hold),
    prediction_opened_at: row.prediction_opened_at || "",
    wonder_cue: row.wonder_cue || "",
    layout: row.layout || "",
  };
}

/**
 * Teacher preview iframe for the C1 Real-slice. Controls live in the frame.
 * @param {any} media
 */
/**
 * True when the session media URL is this slot's seed URL.
 * @param {any} row
 * @param {{url?: string} | null} seed
 * @returns {boolean}
 */
function activeMediaUrlMatchesSeed(row, seed) {
  const rowUrl = String(row?.url || "").trim();
  const seedUrl = String(seed?.url || "").trim();
  return Boolean(rowUrl && seedUrl && rowUrl === seedUrl);
}

/**
 * Fill the staff student-copy editor from this slot's overlay/seed, not a
 * leftover stem from a previous URL.
 * @param {any} media
 */
function paintActiveMediaCopyEditor(media) {
  const editor = $("ap-media-copy-editor");
  const stemInput = $("ap-media-stem");
  const captionInput = $("ap-media-caption");
  const seed = liveClassSeedMedia();
  const row = media && typeof media === "object" ? media : {};
  const hasMedia = Boolean(String(seed?.url || row.url || "").trim());
  if (editor instanceof HTMLElement) {
    editor.hidden = !hasMedia;
  }
  if (!(stemInput instanceof HTMLInputElement)) return;
  const urlMatches = activeMediaUrlMatchesSeed(row, seed);
  const nextStem = String(
    (urlMatches ? row.stem : "") ||
      seed?.stem ||
      (urlMatches ? row.title : "") ||
      seed?.title ||
      ""
  ).trim();
  const nextCaption = String(
    (urlMatches ? row.caption : "") || seed?.caption || ""
  ).trim();
  if (document.activeElement !== stemInput) {
    stemInput.value = nextStem;
  }
  if (captionInput instanceof HTMLInputElement && document.activeElement !== captionInput) {
    captionInput.value = nextCaption;
  }
}

let jigsawableHoldTimer = 0;

/**
 * True when this blob is the jigsawable class-size state-machine fill.
 * @param {any} media
 * @returns {boolean}
 */
function isJigsawableMedia(media) {
  const fill = String(media?.fill_id || "");
  const url = String(media?.url || "");
  return fill === JIGSAWABLE_FILL_ID || url.includes("jigsawable-class-size.html");
}

/**
 * Teacher StateEventBar. Reveal is not fired by the prediction countdown.
 * @param {any} media
 */
function paintStateEventBar(media) {
  const bar = $("state-event-bar");
  const host = $("state-event-buttons");
  const hold = $("state-event-hold");
  const arm = $("state-event-arm");
  const ask = $("state-event-ask");
  const askNumeric = $("state-event-ask-numeric");
  if (!(bar instanceof HTMLElement) || !(host instanceof HTMLElement)) return;
  const row = media && typeof media === "object" ? media : null;
  if (!row || !isJigsawableMedia(row)) {
    bar.hidden = true;
    window.clearInterval(jigsawableHoldTimer);
    return;
  }
  bar.hidden = false;
  const current = String(row.state_event || "");
  const order = JIGSAWABLE_EVENTS.filter((id) => id !== "clear");
  const nextIndex = current ? order.indexOf(current) + 1 : 0;
  const next = nextIndex >= 0 && nextIndex < order.length ? order[nextIndex] : "";
  host.replaceChildren();
  JIGSAWABLE_EVENTS.forEach((id) => {
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = JIGSAWABLE_EVENT_LABELS[id] || id;
    const canClear = id === "clear" && Boolean(current);
    const isNext = id === next;
    const revealBlocked = id === "reveal_5x3" && !row.reveal_armed;
    button.disabled = !(canClear || isNext) || revealBlocked;
    button.classList.toggle("is-current", id === current);
    button.addEventListener("click", () => {
      void postJigsawableEvent(id);
    });
    host.appendChild(button);
  });
  const onPriya = current === "priya_leaves_pause_15";
  if (arm instanceof HTMLButtonElement) {
    arm.hidden = !onPriya;
    arm.disabled = Boolean(row.reveal_armed);
    arm.textContent = row.reveal_armed ? "Reveal armed" : "Arm reveal";
  }
  paintJigsawableHold(row, hold instanceof HTMLElement ? hold : null);
  const linked = row.linked_prompt && typeof row.linked_prompt === "object"
    ? row.linked_prompt
    : null;
  if (ask instanceof HTMLButtonElement) {
    ask.hidden = !linked;
    ask.textContent = linked && linked.run_as === "group" ? "Arm group share" : "Arm stage ask";
  }
  if (askNumeric instanceof HTMLButtonElement) {
    askNumeric.hidden = !(linked && linked.alt_kind === "numeric");
  }
}

/**
 * Placeholder 20–30s line after Priya leaves. Does not post a peel.
 * @param {any} media
 * @param {HTMLElement | null} hold
 */
function paintJigsawableHold(media, hold) {
  window.clearInterval(jigsawableHoldTimer);
  if (!(hold instanceof HTMLElement)) return;
  if (String(media?.state_event || "") !== "priya_leaves_pause_15") {
    hold.hidden = true;
    hold.textContent = "";
    return;
  }
  hold.hidden = false;
  const opened = Date.parse(String(media.prediction_opened_at || ""));
  const windowMs = Number(media.prediction_window_seconds || 25) * 1000;
  const tick = () => {
    const remain = Number.isFinite(opened)
      ? Math.max(0, opened + windowMs - Date.now())
      : windowMs;
    const seconds = Math.ceil(remain / 1000);
    const armed = Boolean(media.reveal_armed);
    hold.textContent = seconds > 0
      ? `Prediction window ${seconds}s. Reveal stays held${armed ? " (armed)" : ""}.`
      : `Prediction window closed. ${armed ? "Play 5×3 when you are ready." : "Arm reveal, then play 5×3."}`;
    if (seconds <= 0) window.clearInterval(jigsawableHoldTimer);
  };
  tick();
  jigsawableHoldTimer = window.setInterval(tick, 1000);
}

/**
 * Advance one jigsawable peel. ``clear`` unmounts active media.
 * @param {string} eventId
 */
async function postJigsawableEvent(eventId) {
  await postActiveMedia(
    eventId === "clear" ? { state_event: "clear" } : { state_event: eventId }
  );
}

/**
 * Release the prediction hold. Does not play ``reveal_5x3``.
 */
async function armJigsawableReveal() {
  await postActiveMedia({ arm_reveal: true });
}

/**
 * Arm the beat's live-packet ask on the existing prompt channel.
 * @param {"share" | "numeric"} kind
 */
async function armJigsawableAsk(kind) {
  const linked = (lastActiveMedia && lastActiveMedia.linked_prompt) || {};
  const useNumeric = kind === "numeric";
  const prompt = String(
    useNumeric ? linked.numeric_prompt || linked.prompt || "" : linked.prompt || ""
  ).trim();
  if (!prompt) return;
  const sessionId = liveSessionId || readLiveSessionId();
  if (!sessionId) return;
  const runAs = String(linked.run_as || "individual");
  await patchTeacherState(
    {
      run_as_group: runAs === "group",
      student_view: { questions: "student" },
    },
    { silent: true }
  );
  await api(`/api/live-sessions/${sessionId}/prompts`, {
    method: "POST",
    body: JSON.stringify({
      slide_index: Number(linked.slide_index || 940),
      kind: useNumeric ? "numeric" : "share",
      payload: {
        prompt,
        text: prompt,
        item_id: "jigsawable-stage-ask",
        run_as: runAs,
        integer_only: useNumeric,
        placeholder: useNumeric ? "Enter an integer" : "Share a short answer",
      },
    }),
  });
  const askStatus = $("state-event-ask-status");
  if (askStatus instanceof HTMLElement) {
    askStatus.hidden = false;
    askStatus.textContent = `Stage ask armed: ${prompt}`;
  }
  paintLiveQuestionBody(prompt, []);
}

function paintActiveMediaStatus(media) {
  lastActiveMedia = media && typeof media === "object" ? media : null;
  paintGroupSetupSurfaces();
  paintStateEventBar(isJigsawableMedia(media) ? media : null);
  const preview = $("ap-media-preview");
  if (!preview) return;
  const rawUrl = String((media && media.url) || "").trim();
  const realSlice = rawUrl.includes("m1c1-c1-real-slice.html");
  const seed = liveClassSeedMedia();
  const mediaUrl = seed
    ? seed.url
    : realSlice
      ? ""
      : rawUrl;
  const row = media && typeof media === "object" ? media : {};
  const copySource =
    seed && !activeMediaUrlMatchesSeed(row, seed) ? seed : media || seed;
  paintActiveMediaCopyEditor(mediaUrl ? copySource : null);
  const mountKey = mediaUrl
    ? mediaMountKey(
        {
          url: mediaUrl,
          ref: mediaUrl,
          media_version: media && media.media_version,
        },
        "teacher"
      )
    : "";
  const action = artifactMountAction(lastTeacherMountKey, mountKey, !mountKey);
  if (action === "clear") {
    preview.hidden = true;
    preview.removeAttribute("src");
    lastTeacherMediaSrc = "";
    lastTeacherMountKey = "";
    paintQuestionArtifact(media);
    return;
  }
  const teacherSrc = mediaUrl.includes("?")
    ? `${mediaUrl}&role=teacher`
    : `${mediaUrl}?role=teacher`;
  if (action === "mount") {
    lastTeacherMountKey = mountKey;
    lastTeacherMediaSrc = teacherSrc;
    preview.src = teacherSrc;
  }
  preview.hidden = false;
  preview.removeAttribute("hidden");
  if (media && media.url) {
    teacherState.active_media_ref = media.url;
  }
  paintQuestionArtifact(media);
  const params = (media && media.params) || { a: 1, b: 0, c: 0 };
  try {
    preview.contentWindow?.postMessage(
      staffLiveMediaState(media, params),
      window.location.origin
    );
  } catch (_) {
    /* preview may still be loading */
  }
}

/**
 * True when this course/module/slot is the MCF3M M1C1 parabola ride.
 * @returns {boolean}
 */
function usesC1RealSlice() {
  const ontario = String(root?.dataset.ontarioCode || "").toUpperCase();
  const module = String(teacherState.live_module || "M1").toUpperCase();
  const slot = String(teacherState.live_slot || "C1").toUpperCase();
  return ontario === "MCF3M" && module === "M1" && slot === "C1";
}

/**
 * True when this live slot should seed the C2 Transformations Artifact.
 * Non-MCR3U C2 slots seed that iframe. MCF3M M1 C3 reuses it.
 * MCR3U uses the playlist media file (exploratory parents on M1 C2, the
 * questions Artifact on M1 C3, multi-parent media on M1 C4).
 * @returns {boolean}
 */
function usesC2Transforms() {
  const ontario = String(root?.dataset.ontarioCode || "").toUpperCase();
  const module = String(teacherState.live_module || "M1").toUpperCase();
  const slot = String(teacherState.live_slot || textRideSlot || "C1").toUpperCase();
  if (ontario === "MCR3U") return false;
  if (slot === "C2") return true;
  return ontario === "MCF3M" && module === "M1" && slot === "C3";
}

/**
 * True when MCR3U M1C1 should mount the nested square-root graph.
 * @returns {boolean}
 */
function usesMcr3uM1C1Media() {
  const ontario = String(root?.dataset.ontarioCode || "").toUpperCase();
  const module = String(teacherState.live_module || "M1").toUpperCase();
  const slot = String(teacherState.live_slot || "C1").toUpperCase();
  return ontario === "MCR3U" && module === "M1" && slot === "C1";
}

/**
 * True when this C3 slot has no authored playlist media.
 * C2 always seeds Transformations (Artifact). MCF3M M1 C3 reuses that
 * iframe. Other C3 slots stay text-only unless playlist media is authored.
 * @param {string} [slot]
 * @returns {boolean}
 */
function isTextOnlyLiveSlot(slot) {
  const token = String(slot || teacherState.live_slot || "C1").toUpperCase();
  if (token === "C2") return false;
  if (liveClassSeedMedia()) return false;
  if (token !== "C3") return false;
  const metaSlot = String(lastLiveMetadata?.live_class || "").toUpperCase();
  if (metaSlot && metaSlot !== token) return true;
  return true;
}

/**
 * Course-specific Join/Play seed media, or null when this slot is text-only.
 * @returns {{url: string, title: string, stem: string} | null}
 */
function liveClassSeedMedia() {
  if (usesC2Transforms()) {
    return {
      url: C2_TRANSFORM_MEDIA_URL,
      title: C2_TRANSFORM_MEDIA_TITLE,
      stem: C2_TRANSFORM_MEDIA_TITLE,
    };
  }
  const configured = lastLiveMetadata?.media;
  const configuredUrl = String(configured?.file || "").trim();
  if (configuredUrl) {
    if (configuredUrl === SEED_MEDIA_URL) {
      return { url: SEED_MEDIA_URL, title: SEED_MEDIA_TITLE, stem: SEED_MEDIA_STEM };
    }
    if (configuredUrl === MCR3U_M1C1_MEDIA_URL) {
      return {
        url: MCR3U_M1C1_MEDIA_URL,
        title: MCR3U_M1C1_MEDIA_TITLE,
        stem: MCR3U_M1C1_MEDIA_STEM,
      };
    }
    const title = String(configured.title || configured.stem || "Live class media").trim();
    return {
      url: configuredUrl,
      title,
      stem: String(configured.stem || title).trim(),
      caption: String(configured.caption || "").trim(),
    };
  }
  if (usesC1RealSlice()) {
    return { url: SEED_MEDIA_URL, title: SEED_MEDIA_TITLE, stem: SEED_MEDIA_STEM };
  }
  if (usesMcr3uM1C1Media()) {
    return {
      url: MCR3U_M1C1_MEDIA_URL,
      title: MCR3U_M1C1_MEDIA_TITLE,
      stem: MCR3U_M1C1_MEDIA_STEM,
    };
  }
  return null;
}

/**
 * Seed the current slot's media after teacher state is restored.
 *
 * Must not run on first paint: default ``live_slot`` is C1, and posting
 * ``challenge=C1`` would overwrite a persisted C2/C3 session on refresh.
 */
async function ensureC1MediaSeeded() {
  if (!featureOn("media")) return;
  const seed = liveClassSeedMedia();
  if (!seed) {
    const sessionId = liveSessionId || readLiveSessionId();
    if (sessionId && !mediaSeedInFlight) {
      mediaSeedInFlight = true;
      try {
        const res = await api(`/api/live-sessions/${sessionId}/active-media`);
        const url = String(res.active_media?.url || "");
        if (url.includes("m1c1-c1-real-slice.html")) {
          await postActiveMedia({ clear: true });
        } else {
          paintActiveMediaStatus(res.active_media || null);
        }
      } catch (_) {
        paintActiveMediaStatus(null);
      } finally {
        mediaSeedInFlight = false;
      }
    }
    return;
  }
  const sessionId = liveSessionId || readLiveSessionId();
  if (!sessionId || mediaSeedInFlight || isTextOnlyLiveSlot()) return;
  mediaSeedInFlight = true;
  try {
    const res = await api(`/api/live-sessions/${sessionId}/active-media`);
    const currentUrl = String(res.active_media?.url || "");
    if (currentUrl === seed.url) {
      paintActiveMediaStatus(res.active_media);
      return;
    }
    paintActiveMediaCopyEditor(seed);
    const body = {
      url: seed.url,
      title: seed.title,
      entry_chip: "",
      student_controls_unlocked: false,
      frozen: false,
      cons_item: "",
      toast: "",
      toast_key: "",
      answers: [],
    };
    if (usesC1RealSlice()) {
      body.param_push = { a: false, b: false, c: false };
      body.param_frozen = { a: true, b: true, c: true };
      body.reveal_axes = false;
      body.reveal_lateral = false;
      body.allow_3d_limited = false;
      body.challenge = "C1";
      body.unlock_flags = { L0: true, L1: false, L2: false, L3: false, L4: false };
      body.params = { a: 1, b: 0, c: 0 };
      body.show_z_axis = false;
      body.surface_transparency = 0.75;
    }
    await postActiveMedia(body);
  } catch (_err) {
    paintActiveMediaStatus(null);
  } finally {
    mediaSeedInFlight = false;
  }
}

/**
 * POST set/swap/clear/patch for the current live session's media.
 * @param {Record<string, unknown>} body
 */
async function postActiveMedia(body) {
  if (!featureOn("media")) return lastActiveMedia;
  if (mediaPushInFlight) {
    mediaPushQueued = body;
    return lastActiveMedia;
  }
  const id = liveSessionId || readLiveSessionId();
  if (!id) {
    await ensureLiveSessionMinted();
  }
  const sessionId = liveSessionId || readLiveSessionId();
  if (!sessionId) {
    throw new Error("Start the live class before pushing media.");
  }
  mediaPushInFlight = true;
  const generation = armTeacherMutationFeel("push", () => {
    void postActiveMedia(body);
  });
  try {
    const res = await api(`/api/live-sessions/${sessionId}/active-media`, {
      method: "POST",
      body: JSON.stringify(body),
    });
    paintActiveMediaStatus(res.active_media);
    if (
      res?.teacher_state &&
      shouldApplyLiveSnapshot(
        res.teacher_state,
        Number(teacherState.state_seq) || lastGoodStateSeq
      )
    ) {
      adoptTeacherState(res.teacher_state);
    }
    settleTeacherMutationFeel(generation, true);
    return res.active_media;
  } catch (err) {
    settleTeacherMutationFeel(generation, false);
    throw err;
  } finally {
    mediaPushInFlight = false;
    const queued = mediaPushQueued;
    mediaPushQueued = null;
    if (queued) void postActiveMedia(queued).catch(() => {});
  }
}

let mintToastTimer = 0;

/**
 * Staff-only first-mint line. Never writes ``active_media.toast``.
 * @param {string} line
 */
function showStaffMintToast(line) {
  const el = $("live-mint-toast");
  if (!(el instanceof HTMLElement)) return;
  const text = String(line || "").trim();
  if (!text) return;
  el.textContent = text;
  el.hidden = false;
  window.clearTimeout(mintToastTimer);
  mintToastTimer = window.setTimeout(() => {
    el.hidden = true;
    el.textContent = "";
  }, 2800);
}

/**
 * Mint an Artifact question from an in-media button.
 * @param {Record<string, unknown>} data
 */
async function mintArtifactFromMedia(data) {
  if (artifactMintInFlight) return null;
  const sessionId = liveSessionId || readLiveSessionId();
  if (!sessionId) {
    await ensureLiveSessionMinted();
  }
  const id = liveSessionId || readLiveSessionId();
  if (!id) throw new Error("Start the live class before minting an Artifact.");
  artifactMintInFlight = true;
  const generation = armTeacherMutationFeel("artifact", () => {
    artifactMintInFlight = false;
    void mintArtifactFromMedia(data);
  });
  try {
    const res = await api(`/api/live-sessions/${id}/artifacts`, {
      method: "POST",
      body: JSON.stringify({
        artifact_id: data.artifact_id,
        snapshot: data.snapshot,
        target_mode: data.target_mode || "graph",
        parent: data.parent || null,
        page_number: currentLivePageNumber(),
        slide_index: currentLivePageNumber(),
        hot_cold_visible: Boolean(data.hot_cold_visible),
        // MCK-112 follow-up: a re-mint keeps the teacher's Group Q (the
        // live artifact's setting, not a possibly stale iframe box).
        group_q: mintGroupQ({
          mediaView: currentStudentView().media,
          storedGroupQ: lastActiveMedia?.artifact?.group_q,
          frameGroupQ: data.group_q,
        }),
        accuracy_margin: data.accuracy_margin,
      }),
    });
    paintActiveMediaStatus(res.active_media);
    if (
      res?.teacher_state &&
      shouldApplyLiveSnapshot(
        res.teacher_state,
        Number(teacherState.state_seq) || lastGoodStateSeq
      )
    ) {
      adoptTeacherState(res.teacher_state);
    }
    if (Array.isArray(res?.live_items)) {
      adoptLiveItemsSnapshot(res.live_items);
    }
    if (Array.isArray(res?.question_cards)) {
      lastQuestionCards = questionCardsFromMetadata(res.question_cards);
    }
    applyLiveMcImportPayload(res);
    paintLiveQuestionCards();
    paintQuestionArtifact(res.active_media);
    if (!res?.live_items && !res?.question_cards && !res?.live_metadata) {
      scheduleQuietTeacherPoll();
    }
    if (res?.first_mint && res?.toast) {
      showStaffMintToast(String(res.toast));
    }
    settleTeacherMutationFeel(generation, true);
    return res;
  } catch (err) {
    settleTeacherMutationFeel(generation, false);
    throw err;
  } finally {
    artifactMintInFlight = false;
  }
}

/**
 * Merge Show hot/cold, Group Q, and accuracy onto the Artifact media blob.
 * @param {Record<string, unknown>} data
 */
async function patchArtifactTeacherFlags(data) {
  const id = liveSessionId || readLiveSessionId();
  if (!id) return;
  const artifact = {
    ...((lastActiveMedia && lastActiveMedia.artifact) || {}),
    hot_cold_visible: Boolean(data.hot_cold_visible),
    group_q: Boolean(data.group_q),
    accuracy_margin: data.accuracy_margin,
  };
  return postActiveMedia({ artifact });
}

/**
 * Turn "Wait until teammates match" off on the Artifact media (and its
 * prompt). Used when artifact Media runs Individual.
 * @returns {Promise<void>}
 */
async function clearArtifactGroupQ() {
  heldArtifactGroupQ = null;
  const artifact = lastActiveMedia && lastActiveMedia.artifact;
  if (!artifact || typeof artifact !== "object" || !artifact.group_q) return;
  await patchArtifactTeacherFlags({
    hot_cold_visible: Boolean(artifact.hot_cold_visible),
    group_q: false,
    accuracy_margin: artifact.accuracy_margin,
  });
}

/**
 * MCK-112: switch live artifact Media between Individual and Group in place
 * (the normal order is publish the media, then mint). Group asks first
 * when teams are hidden, exactly like Publish. Individual also turns
 * Group Q off so students are never told to match teammates alone.
 * @param {"individual"|"group"} pick
 * @returns {Promise<boolean>} False when the teacher cancelled.
 */
async function applyLiveArtifactMediaPick(pick) {
  if (pick === "group") {
    if (!teacherState.groups_configured) return false;
    if (!teacherState.run_as_group) {
      const confirmed = await confirmGroupPublish("s:media");
      if (!confirmed) return false;
      if (!teacherState.run_as_group) {
        teacherState.run_as_group = true;
        teacherState.teams_mode = "teams";
        await patchTeacherState({ run_as_group: true }, { silent: true });
      }
    }
  }
  // Back to Individual: clear match-teammates first, the mirror of the
  // Group path (Group, then Group Q), so students never see Individual
  // with Group Q still on (#215 gate LOW-1).
  if (pick !== "group") await clearArtifactGroupQ();
  const next = {
    ...(teacherState.student_view || {}),
    media: pick === "group" ? "team" : "student",
  };
  teacherState.student_view = next;
  await patchTeacherState({ student_view: next });
  await persistMediaRowMode(pick);
  paintGroupSetupSurfaces();
  return true;
}

/**
 * MCK-112 follow-up: record a live Students work switch on the active
 * Media row (``group_shared`` / ``individual``) so the row says the mode
 * Media is running in. Only the label: students already follow
 * ``student_view.media``, so a failed write is logged, not surfaced.
 * @param {"individual"|"group"} pick
 * @returns {Promise<void>}
 */
async function persistMediaRowMode(pick) {
  const item = lifecycleItemForSurface("media");
  const id = Number(item?.id) || 0;
  const sessionId = liveSessionId || readLiveSessionId();
  if (!id || !sessionId || String(item?.status || "") !== "active") return;
  const publishMode = mediaRowPublishMode(pick);
  if (String(item?.publish_mode || "") === publishMode) return;
  try {
    const result = await api(`/api/live-sessions/${sessionId}/items/${id}/settings`, {
      method: "PATCH",
      body: JSON.stringify({ publish_mode: publishMode }),
    });
    adoptLiveItem(result?.item);
  } catch (err) {
    console.warn("Media row mode not saved", err);
  }
}

/**
 * Artifact for the teacher iframe's mirror boxes: the stored artifact,
 * with a held (not yet published) Group Q shown as ticked.
 * @param {any} artifact
 * @returns {any}
 */
function teacherFrameArtifact(artifact) {
  const row = artifact && typeof artifact === "object" ? artifact : null;
  if (!row) return null;
  // Keep the box ticked while its confirm is open or it is held for Publish.
  if (artifactGroupQPending) return { ...row, group_q: true };
  if (heldArtifactGroupQ == null) return row;
  return { ...row, group_q: Boolean(heldArtifactGroupQ) };
}

/**
 * Re-send the stored media state to the teacher iframe so its Group Q box
 * mirrors what students really have (after a Cancel, Esc or refusal).
 */
function syncTeacherMediaFrame() {
  const preview = $("ap-media-preview");
  if (!preview || !lastActiveMedia) return;
  try {
    preview.contentWindow?.postMessage(
      staffLiveMediaState(lastActiveMedia, lastActiveMedia.params),
      window.location.origin
    );
  } catch (_) {
    /* preview may still be loading */
  }
}

/**
 * MCK-112 follow-up: one gate for "Wait until teammates match", from the
 * iframe box and the Media options row alike. Nothing students see
 * changes until Group is really live: with teams hidden the tick waits on
 * "Show teams and publish", and Cancel or Esc writes nothing at all.
 * Hot/cold and accuracy from the same iframe message still save at once.
 * @param {{hot_cold_visible?: unknown, group_q?: unknown, accuracy_margin?: unknown}} flags
 * @returns {Promise<void>}
 */
async function requestArtifactGroupQ(flags) {
  const stored = (lastActiveMedia && lastActiveMedia.artifact) || {};
  const on = Boolean(flags.group_q);
  const storedOn = Boolean(stored.group_q);
  const plan = artifactGroupQPlan({
    on,
    mediaView: currentStudentView().media,
    mediaStatus: surfaceStatus("media"),
    teamsReady: Boolean(teacherState.groups_configured),
  });
  const othersChanged =
    (flags.hot_cold_visible !== undefined &&
      Boolean(flags.hot_cold_visible) !== Boolean(stored.hot_cold_visible)) ||
    (flags.accuracy_margin != null &&
      Number(flags.accuracy_margin) !== Number(stored.accuracy_margin));
  if (plan === "patch") {
    if (!on) {
      // Unticking cancels a pending tick's confirm and drops a held tick.
      if (artifactGroupQPending) settleGroupPublishConfirm("s:media", false);
      const wasHeld = heldArtifactGroupQ != null;
      heldArtifactGroupQ = null;
      if (!storedOn && !othersChanged) {
        if (wasHeld) paintGroupSetupSurfaces();
        return;
      }
    }
    await patchArtifactTeacherFlags(flags);
    return;
  }
  // Group Q stays as students have it; other flags in the message save now.
  const keepStored = () =>
    othersChanged
      ? patchArtifactTeacherFlags({ ...flags, group_q: storedOn })
      : Promise.resolve();
  if (plan === "refuse") {
    await keepStored();
    syncTeacherMediaFrame();
    paintGroupSetupSurfaces();
    return;
  }
  if (plan === "hold") {
    await keepStored();
    heldArtifactGroupQ = true;
    groupModeIntent.set("s:media", "group");
    saveSurfaceModeIntent();
    paintGroupSetupSurfaces();
    return;
  }
  // plan === "switch": Group first (confirm when teams are hidden), then Group Q.
  if (artifactGroupQPending) return;
  artifactGroupQPending = true;
  let ok = false;
  try {
    await keepStored();
    ok = await applyLiveArtifactMediaPick("group");
  } catch (err) {
    artifactGroupQPending = false;
    syncTeacherMediaFrame();
    paintGroupSetupSurfaces();
    throw err;
  } finally {
    artifactGroupQPending = false;
  }
  if (!ok) {
    syncTeacherMediaFrame();
    paintGroupSetupSurfaces();
    return;
  }
  await patchArtifactTeacherFlags({ ...flags, group_q: true });
}

/**
 * After Publish: write a held Group Q once Media went out as Group, or
 * drop it when Media went out Individual.
 * @param {boolean} asGroup
 * @returns {Promise<void>}
 */
async function applyHeldArtifactGroupQ(asGroup) {
  const held = heldArtifactGroupQ;
  heldArtifactGroupQ = null;
  if (!held || !asGroup) return;
  const artifact = (lastActiveMedia && lastActiveMedia.artifact) || {};
  // Publish can drop the artifact (C2 parent deck): never write a stub.
  if (!artifact.artifact_id || artifact.group_q) return;
  await patchArtifactTeacherFlags({
    hot_cold_visible: Boolean(artifact.hot_cold_visible),
    group_q: true,
    accuracy_margin: artifact.accuracy_margin,
  });
}

/**
 * Bind iframe → session patches. Artifact mint and C1 peel tools live in-frame.
 */
function bindActiveMediaControls() {
  paintActiveMediaStatus(null);
  if (!featureOn("media")) return;
  window.addEventListener("message", (event) => {
    if (event.origin !== window.location.origin) return;
    const data = event.data;
    if (
      data &&
      data.type === "artifact-mint" &&
      (data.source === "lloves-m1c2-transforms" ||
        data.source === "lloves-mcr3u-m1c3-parents")
    ) {
      mintArtifactFromMedia(data).catch((err) => showError("#ap-overlay-error", err));
      return;
    }
    if (
      data &&
      data.type === "artifact-teacher-flags" &&
      (data.source === "lloves-m1c2-transforms" ||
        data.source === "lloves-mcr3u-m1c3-parents")
    ) {
      requestArtifactGroupQ(data).catch((err) => showError("#ap-overlay-error", err));
      return;
    }
    if (!data || data.source !== "lloves-m1c1-c1" || data.type !== "params") return;
    const body = { params: data.params || {} };
    if (data.param_push && typeof data.param_push === "object") {
      body.param_push = data.param_push;
    }
    if (data.param_frozen && typeof data.param_frozen === "object") {
      body.param_frozen = data.param_frozen;
    }
    if (typeof data.reveal_axes === "boolean") body.reveal_axes = data.reveal_axes;
    if (typeof data.reveal_lateral === "boolean") body.reveal_lateral = data.reveal_lateral;
    if (typeof data.student_controls_unlocked === "boolean") {
      body.student_controls_unlocked = data.student_controls_unlocked;
    }
    if (typeof data.allow_3d_limited === "boolean") {
      body.allow_3d_limited = data.allow_3d_limited;
    }
    if (typeof data.show_z_axis === "boolean") body.show_z_axis = data.show_z_axis;
    if (Number.isFinite(Number(data.surface_transparency))) {
      body.surface_transparency = Number(data.surface_transparency);
    }
    window.clearTimeout(mediaPushTimer);
    mediaPushTimer = window.setTimeout(() => {
      postActiveMedia(body).catch((err) => showError("#ap-overlay-error", err));
    }, 350);
  });
}

/**
 * Keep the Allow guests checkbox in sync with the live session row.
 * @param {unknown} raw
 */
function syncAllowGuestsCheckbox(raw) {
  const box = $("ap-allow-guests");
  const chip = $("ap-guest-on-chip");
  const on = raw === true || raw === 1 || raw === "1" || String(raw).toLowerCase() === "true";
  if (box) box.checked = on;
  if (chip) chip.hidden = !on;
}

/**
 * Persist the picker date on the open setup game before saving attendance.
 * @param {string} iso
 */
async function ensureMeetingDate(iso) {
  if (!iso) return;
  overlayState = await api(`/api/classes/${classId}/game/meeting`, {
    method: "POST",
    body: JSON.stringify({ meeting_date: iso }),
  });
}

/**
 * Re-read days the attendance grid still treats as logged.
 *
 * Page load keeps ``logContext.logged_dates``. Deleting a Lesson Slides
 * class does not clear that list, and a cached calendar response would
 * bring the old day back. ``cache: "no-store"`` skips that response.
 *
 * @returns {Promise<string[]>}
 */
async function reloadLoggedDates() {
  const fresh = await api(`/api/classes/${classId}/log-context`, { cache: "no-store" });
  const dates = Array.isArray(fresh?.logged_dates) ? fresh.logged_dates : [];
  if (logContext) logContext.logged_dates = dates;
  return dates;
}

/**
 * Fetch whether attendance is logged for a date.
 *
 * Uses the list from the last calendar load. Start calls
 * ``reloadLoggedDates`` first so a delete on this page is visible.
 *
 * @param {string} iso
 * @returns {Promise<boolean>}
 */
async function isDateLogged(iso) {
  if (!iso) return false;
  if (Array.isArray(logContext?.logged_dates)) {
    return logContext.logged_dates.includes(iso);
  }
  const dates = await reloadLoggedDates();
  return dates.includes(iso);
}

/**
 * Confirm before overriding an already-logged school day.
 *
 * The question is an in-page dialog, same family as the saved-slot
 * start dialog. Cancel and Escape leave the class unstarted.
 *
 * @param {string} iso
 * @returns {Promise<boolean>}
 */
async function confirmOverrideIfLogged(iso) {
  if (!iso) return true;
  const dates = await reloadLoggedDates();
  if (!dates.includes(iso)) return true;
  const dialog = $("set-class-override-dialog");
  if (!(dialog instanceof HTMLDialogElement)) return false;
  const body = $("set-class-override-body");
  if (body) {
    body.textContent = `Stored attendance and participation for ${iso} will be overridden. Continue?`;
  }
  dialog.returnValue = "";
  const choice = await new Promise((resolve) => {
    dialog.addEventListener("close", () => resolve(dialog.returnValue), { once: true });
    dialog.showModal();
  });
  return choice === "continue";
}

/**
 * Paint the semester day-grid on the validate step.
 * @param {string} [selected]
 */
/**
 * Live is the real class. Test is a rehearsal that can run any school day.
 * @returns {"live"|"test"}
 */
function selectedRunKind() {
  const testBtn = $("set-class-run-kind-test");
  return testBtn instanceof HTMLButtonElement && testBtn.classList.contains("is-on") ? "test" : "live";
}

/**
 * Switch Set Class between a live run and a test rehearsal.
 * @param {"live"|"test"} kind
 */
function chooseSetClassRunKind(kind) {
  const testBtn = $("set-class-run-kind-test");
  const test = kind === "test";
  testBtn?.classList.toggle("is-on", test);
  testBtn?.setAttribute("aria-pressed", test ? "true" : "false");
  if (test && setClassKind === "office") {
    chooseSetClassKind("live");
    return;
  }
  syncSetClassRunKindUi();
}

/**
 * Paint the one start control: live, test, or open office.
 * Test keeps the same deck prompt as a live class. Office hides that step.
 */
function syncSetClassRunKindUi() {
  const test = selectedRunKind() === "test";
  const onOffice = setClassKind === "office";
  const liveBtn = $("set-class-kind-live");
  const testBtn = $("set-class-run-kind-test");
  const officeBtn = $("set-class-kind-office");
  const kindWrap = $("set-class-kind");
  const deckSeed = $("live-deck-seed");
  const startBtn = $("set-class-start");
  const testDeckNote = $("set-class-test-deck-note");
  const showDeck = setClassPromptsForDeck(test ? "test" : onOffice ? "office" : "live");
  if (test && onOffice) {
    chooseSetClassKind("live");
    return;
  }
  const paintBtn = (btn, on) => {
    btn?.classList.toggle("is-on", on);
    btn?.setAttribute("aria-pressed", on ? "true" : "false");
  };
  paintBtn(liveBtn, !test && !onOffice);
  paintBtn(testBtn, test);
  paintBtn(officeBtn, onOffice);
  if (officeBtn instanceof HTMLButtonElement) {
    officeBtn.hidden = false;
    officeBtn.disabled = false;
  }
  if (startBtn) {
    startBtn.classList.toggle("is-test", test);
    startBtn.textContent = test
      ? "Start test class"
      : onOffice
        ? "Start open office"
        : "Start live class";
  }
  if (kindWrap instanceof HTMLElement) {
    kindWrap.classList.toggle("is-test-run", test);
  }
  if (deckSeed instanceof HTMLElement) {
    if (showDeck) deckSeed.removeAttribute("hidden");
    else deckSeed.setAttribute("hidden", "");
  }
  if (showDeck) {
    paintDeckSeedPicker();
  } else {
    $("live-deck-copy-from-field")?.setAttribute("hidden", "");
    $("live-deck-seed-picker")?.setAttribute("hidden", "");
  }
  if (testDeckNote instanceof HTMLElement) {
    if (test) testDeckNote.removeAttribute("hidden");
    else testDeckNote.setAttribute("hidden", "");
  }
  void refreshSetClassSlides();
  if (test) {
    showValidateGrid(gridSelectedIso($("ap-day-grid")) || String($("ap-valid-date")?.value || ""));
  }
  if (setupPhase) holdSetClassForwardActions();
}

/**
 * Test runs use every school day, not only the course's live-class days.
 * @returns {object|null}
 */
function validateLogContext() {
  if (!logContext || selectedRunKind() !== "test") return logContext;
  const school = logContext.valid_school_dates || logContext.valid_dates;
  return { ...logContext, valid_dates: school, only_live_class_days: false };
}

function showValidateGrid(selected) {
  const box = $("ap-day-grid");
  const ctx = validateLogContext();
  if (!box || !ctx) return;
  const logged = new Set(
    Array.isArray(ctx.logged_dates) ? ctx.logged_dates : []
  );
  const iso = renderSemesterDayGrid(box, ctx, {
    selected: selected || suggestedLogDay(ctx),
    minIso: String(ctx.today || ""),
    loggedDates: logged,
    onSelect: (value) => {
      const hidden = $("ap-valid-date");
      if (hidden) hidden.value = value;
    },
  });
  const hidden = $("ap-valid-date");
  if (hidden) hidden.value = iso;
  return iso;
}

/**
 * Mint a live join session (if needed) and open the Zoom-share overlay once.
 * @param {{ reservedWin?: Window|null }} [opts]
 * @returns {Promise<number>}
 */
async function ensureLiveSessionMinted(opts = {}) {
  if (startValidatePostsBlocked()) {
    throw new Error("Finish the confirm dialog first.");
  }
  const reservedWin = opts.reservedWin || null;
  liveSessionId = readLiveSessionId() || liveSessionId;
  if (!liveSessionId) {
    /** @type {Record<string, unknown>} */
    const startBody = {
      live_module: $("live-module-select")?.value || teacherState.live_module || "M1",
      live_slot: $("live-class-select")?.value || teacherState.live_slot || "C1",
    };
    const sentReplace = attachPendingReplaceSaved(startBody);
    const res = await api(`/api/classes/${classId}/live-session/start`, {
      method: "POST",
      body: JSON.stringify(startBody),
    });
    if (sentReplace) pendingReplaceSaved = false;
    liveSessionId = Number(res.live_session_id || res.live_session?.id || 0);
    noteLiveRunKey(res.live_session?.run_key);
    if (root && liveSessionId) {
      root.dataset.liveSessionId = String(liveSessionId);
    }
    const mintedCode = joinCodeFromPayload(res);
    if (mintedCode) paintJoinBillboard(mintedCode);
    if (liveSessionId) {
      const url = new URL(window.location.href);
      url.searchParams.set("tab", "live");
      url.searchParams.set("live_session_id", String(liveSessionId));
      window.history.replaceState({}, "", url.toString());
    }
  } else {
    await flushPendingReplaceSavedToSession();
  }
  if (liveSessionId) {
    ensureLiveSessionOverlay(reservedWin);
    startLiveSessionPolling();
  } else if (reservedWin && !reservedWin.closed) {
    try {
      reservedWin.close();
    } catch (_) {
      /* ignore */
    }
  }
  return liveSessionId;
}

/**
 * Apply the validate-step date and continue the deferred flow.
 * @param {{ reservedWin?: Window|null }} [opts]
 * @returns {Promise<void>}
 */
async function applyValidateDateChoice(opts = {}) {
  if (startValidatePostsBlocked()) return;
  // MCK-132: a clicked Course deck that would replace a deck holds Next
  // until Replace deck or Keep current. Nothing (no /begin) is sent.
  if (holdSetClassNextForDeckCopy(opts)) return;
  if (!(await confirmDeckReplaceDialogIfNeeded())) {
    closeReservedLiveWindow(opts.reservedWin);
    return;
  }
  const gridIso = gridSelectedIso($("ap-day-grid"));
  const hiddenIso = String($("ap-valid-date")?.value || "").trim();
  const iso = gridIso || pickerValue($("ap-valid-date"), logContext) || hiddenIso;
  if (!iso) {
    showError(
      "#ap-overlay-error",
      new Error("Pick a valid school day from the calendar, then try again.")
    );
    if (opts.reservedWin && !opts.reservedWin.closed) {
      try {
        opts.reservedWin.close();
      } catch (_) {
        /* ignore */
      }
    }
    return;
  }
  const priorIso =
    String($("ap-meeting-date")?.value || "").trim() ||
    overlayState?.session?.meeting_date ||
    "";
  try {
    if (selectedRunKind() !== "test" && !(await confirmOverrideIfLogged(iso))) {
      // Cancel: keep prior date selection; do not begin/clobber.
      if (priorIso) {
        syncOverlayPickers(logContext, priorIso);
        showValidateGrid(priorIso);
      }
      closeReservedLiveWindow(opts.reservedWin);
      return;
    }
  } catch (err) {
    closeReservedLiveWindow(opts.reservedWin);
    throw err;
  }
  hideError("#ap-overlay-error");
  syncOverlayPickers(logContext, iso);
  const attDate = $("ap-meeting-date");
  if (attDate) attDate.value = iso;
  const fn = pendingAction;
  pendingAction = null;
  if (fn) {
    await fn(iso, opts);
    return;
  }
  if (root?.dataset.apView === "live") {
    await continueRunLiveAfterPrompt(iso, opts);
    return;
  }
  showPanel("gamify");
}

/**
 * Close a scoreboard window reserved before Set Class continues.
 * @param {Window|null|undefined} reservedWin
 */
function closeReservedLiveWindow(reservedWin) {
  if (reservedWin && !reservedWin.closed) {
    try {
      reservedWin.close();
    } catch (_err) {
      /* ignore */
    }
  }
}

/**
 * Prompt when Set Class would start a module after the open one.
 * @returns {Promise<{action: "cancel"|"start"|"finish", module: string}>}
 */
/**
 * Ask before starting a later module, then begin Run Live Class.
 * Cancel stays on Set Class. Finish logs the open module, then begins.
 * @param {string} iso Meeting date already validated.
 * @param {{ reservedWin?: Window|null }} [opts]
 * @returns {Promise<void>}
 */
async function continueRunLiveAfterPrompt(iso, opts = {}) {
  if (selectedRunKind() === "test") {
    await proceedRunLiveBegin(iso, { reservedWin: opts.reservedWin || null });
    return;
  }
  let choice;
  try {
    choice = await unfinishedModuleChoice();
  } catch (err) {
    closeReservedLiveWindow(opts.reservedWin);
    throw err;
  }
  if (choice.action === "cancel") {
    closeReservedLiveWindow(opts.reservedWin);
    return;
  }
  if (choice.action === "finish" && choice.module) {
    await api(
      `/api/classes/${classId}/participation/modules/${encodeURIComponent(choice.module)}/finish`,
      { method: "POST", body: JSON.stringify({ sort: "az" }) }
    );
  }
  if (setClassKind !== "office") {
    let beginChoice;
    try {
      beginChoice = await maybeBeginNewModule();
    } catch (err) {
      closeReservedLiveWindow(opts.reservedWin);
      throw err;
    }
    if (beginChoice === "cancel") {
      closeReservedLiveWindow(opts.reservedWin);
      return;
    }
  }
  await proceedRunLiveBegin(iso, { reservedWin: opts.reservedWin || null });
}

/**
 * Offer Begin Module when this real class is the next planned module
 * and that module has no saved runs. Test and Open Office skip it.
 * Confirm wraps up before the live session is minted.
 * @returns {Promise<"begin"|"skip"|"cancel">}
 */
async function maybeBeginNewModule() {
  if (selectedRunKind() === "test" || setClassKind === "office") return "skip";
  const module = $("live-module-select")?.value || teacherState.live_module || "M1";
  const slot = $("live-class-select")?.value || teacherState.live_slot || "C1";
  const payload = await api(
    `/api/classes/${classId}/live-session/begin-module-prompt?module=${encodeURIComponent(module)}&slot=${encodeURIComponent(slot)}&is_test=0`
  );
  const prompt = payload?.prompt;
  if (!prompt || !prompt.title) return "skip";
  const choice = await openBeginLiveModuleDialog(prompt);
  if (choice !== "begin") return choice;
  /** @type {Record<string, unknown>} */
  const beginBody = {
    live_module: module,
    live_slot: slot,
    begin_module: true,
    is_test: false,
    is_office: false,
  };
  const sentReplace = attachPendingReplaceSaved(beginBody);
  const res = await api(`/api/classes/${classId}/live-session/start`, {
    method: "POST",
    body: JSON.stringify(beginBody),
  });
  if (sentReplace) pendingReplaceSaved = false;
  liveSessionId = Number(res.live_session_id || res.live_session?.id || 0);
  noteLiveRunKey(res.live_session?.run_key);
  if (root && liveSessionId) root.dataset.liveSessionId = String(liveSessionId);
  const mintedCode = joinCodeFromPayload(res);
  if (mintedCode) paintJoinBillboard(mintedCode);
  if (liveSessionId) {
    const url = new URL(window.location.href);
    url.searchParams.set("tab", "live");
    url.searchParams.set("live_session_id", String(liveSessionId));
    window.history.replaceState({}, "", url.toString());
  }
  return "begin";
}

/**
 * In-page Begin Module dialog. Escape stays on Set Class.
 * @param {{title?: string, body?: string, confirm?: string, skip?: string}} prompt
 * @returns {Promise<"begin"|"skip"|"cancel">}
 */
function openBeginLiveModuleDialog(prompt) {
  const dialog = $("begin-live-module-dialog");
  const title = $("begin-live-module-title");
  const body = $("begin-live-module-body");
  const confirmButton = $("begin-live-module-confirm");
  const skipButton = $("begin-live-module-skip");
  if (!(dialog instanceof HTMLDialogElement)) return Promise.resolve("skip");
  if (title) title.textContent = String(prompt.title || "");
  if (body) body.textContent = String(prompt.body || "");
  if (confirmButton) confirmButton.textContent = String(prompt.confirm || "Begin Module");
  if (skipButton) skipButton.textContent = String(prompt.skip || "Not yet, just run class");
  dialog.returnValue = "";
  return new Promise((resolve) => {
    const onClose = () => {
      dialog.removeEventListener("close", onClose);
      const value = String(dialog.returnValue || "");
      if (value === "begin" || value === "skip") resolve(value);
      else resolve("cancel");
    };
    dialog.addEventListener("close", onClose);
    dialog.showModal();
  });
}

async function unfinishedModuleChoice() {
  const pack = selectedSetClassPack();
  const payload = await api(
    `/api/classes/${classId}/participation/start-check?module=${encodeURIComponent(pack.module)}`
  );
  const prompt = payload?.prompt;
  if (!prompt || !prompt.module) return { action: "start", module: "" };
  const action = await openFinishModuleDialog(prompt);
  return { action, module: String(prompt.module || "") };
}

/**
 * Show the approved finish-module dialog and resolve the button the teacher picked.
 * @param {{title?: string, body?: string, finish_label?: string}} prompt
 * @returns {Promise<"cancel"|"start"|"finish">}
 */
function openFinishModuleDialog(prompt) {
  const dialog = $("finish-module-dialog");
  const title = $("finish-module-title");
  const body = $("finish-module-body");
  const go = $("finish-module-go");
  if (!(dialog instanceof HTMLDialogElement)) return Promise.resolve("start");
  if (title) title.textContent = String(prompt.title || "");
  if (body) body.textContent = String(prompt.body || "");
  if (go) go.textContent = String(prompt.finish_label || "Finish and start");
  return new Promise((resolve) => {
    const onClose = () => {
      dialog.removeEventListener("close", onClose);
      const value = String(dialog.returnValue || "cancel");
      resolve(value === "finish" || value === "start" ? value : "cancel");
    };
    dialog.addEventListener("close", onClose);
    dialog.showModal();
  });
}

/**
 * Keep Set Class open when the deck seed is refused.
 * @param {unknown} err
 * @param {{ reservedWin?: Window|null }} [opts]
 * @returns {Promise<void>}
 */
async function stayOnSetClassAfterSeedError(err, opts = {}) {
  teacherState.class_set = false;
  setupPhase = true;
  try {
    await patchTeacherState({ class_set: false }, { silent: true });
  } catch (_) {
    /* the session may not be minted yet */
  }
  enterSetClassPhase();
  showPanel("validate");
  showError("#ap-overlay-error", err);
  if (opts.reservedWin && !opts.reservedWin.closed) {
    try {
      opts.reservedWin.close();
    } catch (_) {
      /* ignore */
    }
  }
}

/**
 * Begin Run Live Class for a resolved meeting date, then mint the join code.
 * @param {string} iso
 * @param {{ reservedWin?: Window|null }} [opts]
 */
/**
 * Stamp Test or Live, then open the game. Kind is saved before begin so a
 * test run does not move the real class pointer.
 * @returns {Promise<void>}
 */
async function commitLiveRunKind() {
  const isTest = selectedRunKind() === "test";
  const res = await api(`/api/classes/${classId}/live-session/kind`, {
    method: "POST",
    body: JSON.stringify({ is_test: isTest }),
  });
  const sid = Number(res.live_session_id || 0);
  if (sid) {
    liveSessionId = sid;
    if (root) root.dataset.liveSessionId = String(sid);
  }
}

async function proceedRunLiveBegin(iso, opts = {}) {
  if (startValidatePostsBlocked()) return;
  await commitLiveRunKind();
  syncOverlayPickers(logContext, iso);
  const meetingInput = $("ap-meeting-date");
  if (meetingInput) meetingInput.value = iso;
  overlayState = await api(`/api/classes/${classId}/begin`, {
    method: "POST",
    body: JSON.stringify({ meeting_date: iso }),
  });
  // Gate LOW-3: a new game's totals start fresh (its id may be re-used).
  resetGamePointsVer();
  adoptGamePointsVer(overlayState?.game);
  const pack = selectedSetClassPack();
  if (overlayState.game?.status === "live") {
    await ensureLiveSessionMinted(opts);
    await markClassSetComplete();
    try {
      await applyDeckSeedChoice();
    } catch (err) {
      await stayOnSetClassAfterSeedError(err, opts);
      return;
    }
    exitSetClassPhase();
    await loadSavedLiveLesson(pack.module, pack.slot);
    openLiveScoring(overlayState);
    return;
  }
  if (liveSessionId) sessionPresentIds = new Set();
  scoringLocked = false;
  trackMode = null;
  await ensureLiveSessionMinted(opts);
  await markClassSetComplete();
  try {
    await applyDeckSeedChoice();
  } catch (err) {
    await stayOnSetClassAfterSeedError(err, opts);
    return;
  }
  exitSetClassPhase();
  await loadSavedLiveLesson(pack.module, pack.slot);
  renderAttendanceList();
  showPanel("att");
}

/**
 * Open Run Live Class on Set Class until date + module + slot are chosen.
 */
export async function openRunLiveClass() {
  hideError("#ap-overlay-error");
  try {
    liveSessionId = readLiveSessionId() || liveSessionId;
    await loadContext();

    if (
      overlayState?.game?.status === "live" &&
      classSetIsComplete("live") &&
      !wantsFreshSetClass()
    ) {
      exitSetClassPhase();
      openLiveScoring(overlayState);
      if (liveSessionId) {
        ensureLiveSessionOverlay(null);
        startLiveSessionPolling();
        staffStateNeedsFull = true;
        void pollLiveSessionAttendees({ full: true, force: true });
      }
      return;
    }

    const today = String(logContext.today || "").trim();
    const todayLogged = await isDateLogged(today);
    const decision = resolveLogDate(logContext, { todayLogged }, { flow: "run_live" });

    pendingAction = async (pickedIso, actionOpts = {}) => {
      const iso =
        pickedIso ||
        gridSelectedIso($("ap-day-grid")) ||
        $("ap-valid-date")?.value ||
        decision.iso;
      await continueRunLiveAfterPrompt(iso, {
        reservedWin: actionOpts.reservedWin || null,
      });
    };
    fillValidateHint();
    showValidateGrid(decision.iso || today);
    enterSetClassPhase();
    showPanel("validate");
  } catch (err) {
    showError("#ap-overlay-error", err);
  }
}

/**
 * @deprecated Use openRunLiveClass on tab=live; inline take uses staff_attendance_take.js.
 */
export async function openTakeAttendance() {
  return openRunLiveClass();
}

/**
 * Local calendar day as YYYY-MM-DD.
 * @returns {string}
 */
function todayISO() {
  const now = new Date();
  return `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, "0")}-${String(now.getDate()).padStart(2, "0")}`;
}

/**
 * Roster label is the Codename only.
 * @param {any} student
 * @returns {string}
 */
function displayName(student) {
  return displayNameFn(student, nameSort);
}

/**
 * Load schedule + Admin live-day gate.
 * @returns {Promise<any>}
 */
async function loadContext() {
  logContext = await api(`/api/classes/${classId}/log-context`);
  bindAllPickers();
  return logContext;
}

/**
 * Wire semester school-day pickers after log context loads.
 * Preserves an already-chosen class date on hidden inputs unless forced.
 * @param {string} [preferred]
 * @param {{forceValue?: boolean}} [opts]
 */
function bindAllPickers(preferred, opts = {}) {
  const onInvalid = (msg) => showError("#ap-overlay-error", new Error(msg));
  for (const id of ["ap-valid-date", "ap-meeting-date"]) {
    const el = $(id);
    if (!el || el.type === "hidden") {
      if (el && el.type === "hidden") {
        const existing = String(el.value || "").trim();
        if (opts.forceValue || !existing) {
          el.value = preferred || defaultSchoolDay(logContext) || existing;
        }
      }
      continue;
    }
    const keep = pickerValue(el, logContext);
    const iso = opts.forceValue
      ? preferred || defaultSchoolDay(logContext)
      : keep || preferred || defaultSchoolDay(logContext);
    bindSchoolDayPicker(el, logContext, {
      onInvalid,
      value: iso,
      forceValue: Boolean(opts.forceValue),
    });
  }
}

/**
 * Whether the chosen ISO date needs the live-day picker.
 * @param {string} iso
 * @returns {boolean}
 */
function dateIsAllowed(iso) {
  if (!logContext) return true;
  const allowed = new Set((logContext.valid_dates || []).map((d) => d.iso));
  return allowed.has(iso);
}

/**
 * Update validate hint from log context.
 */
function fillValidateHint() {
  const hint = $("ap-validate-hint");
  if (!hint) return;
  const sched = logContext?.days || "this course's live-class days";
  hint.textContent = logContext?.only_live_class_days
    ? `This is not a live class day (${sched}). Pick a valid date to continue.`
    : "This date is not a secondary school day. Pick a date in the semester.";
}

/**
 * Ensure meeting_date is allowed, prompting if needed.
 * @param {string} iso
 * @param {() => Promise<void>} proceed
 */
async function withValidatedDate(iso, proceed) {
  pendingAction = null;
  await loadContext();
  const chosen = iso || sessionIso();
  if (dateIsAllowed(chosen)) {
    await proceed(chosen);
    return;
  }
  pendingAction = async () => {
    const picked =
      gridSelectedIso($("ap-day-grid")) ||
      pickerValue($("ap-valid-date"), logContext) ||
      chosen;
    await proceed(picked);
  };
  fillValidateHint();
  showValidateGrid(chosen);
  showPanel("validate");
}

/**
 * Apply meeting date from a picker to the open game.
 * @param {HTMLInputElement|null} input
 */
async function applyMeetingFromPicker(input) {
  const iso = pickerValue(input, logContext) || input?.value;
  if (!iso) return;
  overlayState = await api(`/api/classes/${classId}/game/meeting`, {
    method: "POST",
    body: JSON.stringify({ meeting_date: iso }),
  });
}

/**
 * Present ids for the session date: join set, then attendance grid, then state.
 * @param {string} iso
 * @returns {Promise<number[]>}
 */
async function resolvePresentIds(iso) {
  if (sessionPresentIds.size) return [...sessionPresentIds];
  const day = await api(
    `/api/classes/${classId}/attendance-day?date=${encodeURIComponent(iso)}`
  );
  if (day.logged && day.present_ids?.length) {
    return day.present_ids.map(Number);
  }
  const fromUi = selectedPresent();
  if (fromUi.length) return fromUi;
  if (overlayState?.present_ids?.length) {
    return overlayState.present_ids.map(Number);
  }
  throw new Error(
    "No students have joined yet. Share the live session code, then continue when someone is present."
  );
}

/**
 * Present student ids from join-only roster (and late set).
 * @returns {number[]}
 */
function selectedPresent() {
  if (sessionPresentIds.size) return [...sessionPresentIds];
  return [...document.querySelectorAll("#ap-att-list .ap-att-row.is-present")].map((el) =>
    Number(el.dataset.studentId)
  );
}

/**
 * Team color for a roster id when count > 1.
 * Uses assigned teams when present; otherwise a balanced preview.
 * @param {number} studentId
 * @returns {string|""}
 */
/**
 * Assigned team label when teams > 1, else empty.
 * @param {number|string} studentId
 * @returns {string}
 */
function studentTeamLabel(studentId) {
  for (const team of previewRosterTeams()) {
    if ((team.members || []).some((member) => Number(member.id) === Number(studentId))) {
      return String(team.name || "").trim();
    }
  }
  if (!teacherState.run_as_group) return "";
  const projected = lastClassList.find(
    (row) => Number(row.student_id) === Number(studentId)
  );
  if (projected?.team?.name) return String(projected.team.name);
  for (const team of assignedRosterTeams()) {
    for (const member of team.members || []) {
      if (Number(member.id) === Number(studentId)) {
        return String(team.name || "").trim();
      }
    }
  }
  return "";
}

/**
 * Compact number for ClassList Course / Game columns.
 * @param {unknown} value
 * @returns {string}
 */
function classListPts(value) {
  const n = Number(value);
  if (!Number.isFinite(n) || n === 0) return "0";
  return Number.isInteger(n) ? String(n) : String(Math.round(n * 10) / 10);
}

/**
 * Team color for a roster id from preview assignment or committed teams.
 * @param {number} studentId
 * @returns {string}
 */
function studentTeamColor(studentId) {
  for (const team of previewRosterTeams()) {
    if ((team.members || []).some((member) => Number(member.id) === Number(studentId))) {
      return team.color || teamColorByIndex(Number(team.sort_order) || 0);
    }
  }
  const nTeams = currentTeamCount();
  if (!teacherState.run_as_group || nTeams < 2) return "";
  const projected = lastClassList.find(
    (row) => Number(row.student_id) === Number(studentId)
  );
  if (projected?.team?.color) return String(projected.team.color);
  const assigned = assignedRosterTeams();
  if (assigned.length) {
    for (const team of assigned) {
      for (const member of team.members || []) {
        if (Number(member.id) === Number(studentId)) {
          return team.color || teamColorByIndex(Number(team.sort_order) || 0);
        }
      }
    }
  }
  const presentIds = overlayState?.present_ids || [];
  const present = new Set(presentIds.length ? presentIds : selectedPresent());
  const pool = (overlayState?.students || []).filter((row) =>
    present.size ? present.has(row.id) : true
  );
  if (present.size && !present.has(Number(studentId)) && !present.has(studentId)) return "";
  const students = sortStudents(pool, nameSort);
  const ranked = [...students].sort(
    (a, b) => (Number(b.career_total) || 0) - (Number(a.career_total) || 0)
  );
  const scores = Array.from({ length: nTeams }, () => 0);
  const sizes = Array.from({ length: nTeams }, () => 0);
  const colors = new Map();
  for (const row of ranked) {
    let best = 0;
    for (let i = 1; i < nTeams; i += 1) {
      if (scores[i] < scores[best] || (scores[i] === scores[best] && sizes[i] < sizes[best])) {
        best = i;
      }
    }
    scores[best] += Number(row.career_total) || 0;
    sizes[best] += 1;
    colors.set(Number(row.id), teamColorByIndex(best));
  }
  return colors.get(Number(studentId)) || "";
}

/**
 * Students used for a tentative Balanced / Random / Manual class-list preview.
 * Prefers students who have already joined; otherwise the visible roster.
 * @returns {any[]}
 */
function previewRosterPool() {
  const visible = classListVisibleStudents(projectedClassListStudents());
  const presentIds = new Set(selectedPresent());
  if (presentIds.size) {
    const joined = visible.filter((row) => presentIds.has(Number(row.id)));
    if (joined.length) return joined;
  }
  return visible;
}

/**
 * Preview team buckets for the selected assign mode without committing.
 * @returns {any[]}
 */
function previewRosterTeams() {
  if (teacherState.groups_configured && assignedRosterTeamsCommitted().length) {
    return [];
  }
  if (!lastAssignMode || currentTeamCount() < 2) return [];
  const nTeams = currentTeamCount();
  const students = previewRosterPool();
  const buckets = Array.from({ length: nTeams }, (_, index) => ({
    id: -(index + 1),
    name: `Team ${index + 1}`,
    color: teamColorByIndex(index),
    sort_order: index,
    members: [],
  }));
  if (lastAssignMode === "manual") {
    const steps = [...document.querySelectorAll("#ap-manual-list .team-step")];
    if (steps.length) {
      for (const el of steps) {
        const sid = Number(el.dataset.studentId);
        const idx = Math.max(0, Math.min(nTeams - 1, Number(el.dataset.teamIndex) || 0));
        const student = students.find((row) => Number(row.id) === sid);
        if (student) buckets[idx].members.push(student);
      }
      return buckets;
    }
  }
  const ordered = students.slice().sort((a, b) => {
    const score = (Number(b.career_total) || 0) - (Number(a.career_total) || 0);
    if (score) return score;
    return String(a.codename || "").localeCompare(String(b.codename || ""));
  });
  if (lastAssignMode === "random") {
    const same = lastRandomPreviewIds.length === ordered.length &&
      ordered.every((row) => lastRandomPreviewIds.includes(Number(row.id)));
    if (same) {
      ordered.sort(
        (a, b) => lastRandomPreviewIds.indexOf(Number(a.id)) - lastRandomPreviewIds.indexOf(Number(b.id))
      );
    } else {
      for (let i = ordered.length - 1; i > 0; i -= 1) {
        const j = Math.floor(Math.random() * (i + 1));
        [ordered[i], ordered[j]] = [ordered[j], ordered[i]];
      }
      lastRandomPreviewIds = ordered.map((row) => Number(row.id));
    }
  } else {
    lastRandomPreviewIds = [];
  }
  ordered.forEach((student, index) => {
    const snake = Math.floor(index / nTeams) % 2 === 1;
    const slot = index % nTeams;
    const teamIndex = lastAssignMode === "balanced" && snake ? nTeams - 1 - slot : slot;
    buckets[teamIndex].members.push(student);
  });
  return buckets;
}

function assignedRosterTeamsCommitted() {
  const source = lastGroups.length ? lastGroups : overlayState?.teams || [];
  return source
    .filter((team) => team && team.name !== "Class")
    .slice()
    .sort((a, b) => (Number(a.sort_order) || 0) - (Number(b.sort_order) || 0));
}

function assignedRosterTeams() {
  const source = lastGroups.length ? lastGroups : overlayState?.teams || [];
  return source
    .filter((team) => team && team.name !== "Class")
    .slice()
    .sort((a, b) => (Number(a.sort_order) || 0) - (Number(b.sort_order) || 0));
}

/**
 * True when ClassList regroups by team with name separators.
 * Count 1 stays flat; grouping needs an assign commit (teams > 1).
 * @returns {boolean}
 */
function classListGroupsByTeam() {
  if (previewRosterTeams().length >= 1) return true;
  return Boolean(teacherState.run_as_group) && assignedRosterTeams().length >= 1;
}

/**
 * Class List rows. Hide Absent filters locally so the checkbox does not
 * wait for a full `/state` rebuild.
 * @param {any[]} students
 * @returns {any[]}
 */
function classListVisibleStudents(students) {
  const roster = Array.isArray(students) ? students : [];
  if (!teacherState.hide_absent) return roster;
  return roster.filter((row) => {
    if (typeof row.present === "boolean") return row.present;
    return sessionPresentIds.has(Number(row.id ?? row.student_id));
  });
}

/**
 * Merge a class_list snapshot into the durable full-roster cache.
 * @param {any[]} rows
 */
function adoptClassListRows(rows) {
  const incoming = Array.isArray(rows) ? rows : [];
  if (!incoming.length) return;
  const byId = new Map(
    lastClassListFull.map((row) => [Number(row.student_id ?? row.id), row])
  );
  for (const row of incoming) {
    const id = Number(row.student_id ?? row.id);
    if (!id) continue;
    byId.set(id, { ...(byId.get(id) || {}), ...row, id, student_id: id });
  }
  lastClassListFull = [...byId.values()];
  lastClassList = lastClassListFull;
  studentView?.refresh();
}

/**
 * Normalize the server class_list projection for existing roster renderers.
 * @returns {any[]}
 */
function projectedClassListStudents() {
  const source = lastClassListFull.length ? lastClassListFull : lastClassList;
  if (!source.length) return overlayState?.students || [];
  const existing = new Map(
    (overlayState?.students || []).map((row) => [Number(row.id), row])
  );
  return source.map((row) => {
    const id = Number(row.student_id ?? row.id);
    return {
      ...(existing.get(id) || {}),
      ...row,
      id,
      codename: row.codename || existing.get(id)?.codename || "",
    };
  });
}

/**
 * Roster order for ClassList: team groups after assign, else one flat list.
 * @param {any[]} students
 * @returns {{key: string, name: string, color: string, students: any[]}[]}
 */
function classListRosterOrder(students) {
  const roster = sortStudents(students || [], nameSort);
  if (!classListGroupsByTeam()) {
    return [{ key: "flat", name: "", color: "", students: roster }];
  }
  const seen = new Set();
  const groups = [];
  for (const team of previewRosterTeams().length ? previewRosterTeams() : assignedRosterTeams()) {
    const memberIds = new Set((team.members || []).map((row) => Number(row.id)));
    const members = roster.filter((row) => memberIds.has(Number(row.id)));
    for (const row of members) seen.add(Number(row.id));
    if (!members.length) continue;
    const sortOrder = Number(team.sort_order) || 0;
    groups.push({
      key: String(team.id || sortOrder),
      name: String(team.name || `Team ${sortOrder + 1}`).trim() || `Team ${sortOrder + 1}`,
      color: team.color || teamColorByIndex(sortOrder),
      students: members,
    });
  }
  const leftover = roster.filter((row) => !seen.has(Number(row.id)));
  if (leftover.length) {
    groups.push({ key: "unassigned", name: "", color: "", students: leftover });
  }
  return groups;
}

/**
 * Append one join-only attendance row (display-only; no click toggles).
 * @param {HTMLElement} list
 * @param {any} student
 * @param {Set<any>} checked
 */
function appendAttendanceStudentRow(list, student, checked) {
  const present =
    typeof student.present === "boolean"
      ? student.present
      : checked.has(student.id);
  const late = sessionLateIds.has(student.id) || Boolean(student.late);
  const row = document.createElement("div");
  row.className = `ap-att-row${present ? " is-present" : ""}${late ? " is-late" : ""}`;
  row.dataset.studentId = String(student.id);
  row.setAttribute("aria-pressed", present ? "true" : "false");
  const mark = late ? "L" : present ? "✓" : "";
  const teamColor = studentTeamColor(student.id);
  if (teamColor) {
    row.classList.add("has-team-color");
    row.style.setProperty("--team", teamColor);
  }
  const course = classListPts(
    student.career_total ?? sessionCareerTotals[String(student.id)] ?? 0
  );
  const game = classListPts(
    student.game_points ??
      student.session_points ??
      sessionGamePoints[String(student.id)] ??
      0
  );
  const who = displayName(student);
  row.innerHTML = `<span class="ap-att-check" aria-hidden="true">${mark}</span><span class="ap-att-name">${escapeHtml(who)}</span><span class="ap-att-course" title="Course">${escapeHtml(course)}</span><span class="ap-att-game" title="Game">${escapeHtml(game)}</span><button type="button" class="ap-att-plus" data-kind="student" data-id="${Number(student.id)}" data-amount="1" data-pop-name="${escapeHtml(who)}" ${present ? "" : "disabled"} aria-label="Add one point">+1</button>`;
  list.appendChild(row);
}

/**
 * Draw join-only attendance rows (display-only; no click toggles).
 * After TEAMS assign with count > 1, rows regroup under team-name separators.
 * Beat 22b: TEAMS hides absent / not-yet-joined roster names.
 */
function renderAttendanceList() {
  const checked = new Set(
    sessionPresentIds.size
      ? [...sessionPresentIds]
      : (overlayState?.present_ids && overlayState.present_ids.length
          ? overlayState.present_ids
          : []) || []
  );
  const list = $("ap-att-list");
  if (!list) return;
  list.innerHTML = "";
  const grouped = classListGroupsByTeam();
  const teamsPresentOnly = Boolean(teacherState.hide_absent);
  list.dataset.grouped = grouped ? "1" : "0";
  list.dataset.presentOnly = teamsPresentOnly ? "1" : "0";
  list.dataset.showTeam = "0";
  const cols = $("ap-att-cols");
  if (cols) {
    cols.hidden = false;
    cols.dataset.showTeam = "0";
  }
  for (const group of classListRosterOrder(classListVisibleStudents(projectedClassListStudents()))) {
    if (grouped && group.name) {
      const sep = document.createElement("div");
      sep.className = "ap-att-team-sep";
      sep.setAttribute("role", "separator");
      sep.dataset.teamKey = group.key;
      if (group.color) sep.style.setProperty("--team", group.color);
      const presentTeam = group.students.some((stu) => checked.has(stu.id));
      const teamId = Number(group.key);
      sep.innerHTML = `<span class="ap-att-team-sep-name">${escapeHtml(group.name)}</span><button type="button" class="ap-att-plus" data-kind="team" data-id="${teamId}" data-amount="1" data-rule="each_member" data-pop-name="${escapeHtml(group.name)}" ${presentTeam && Number.isFinite(teamId) && teamId > 0 ? "" : "disabled"} aria-label="Add one point to ${escapeHtml(group.name)}">+1</button>`;
      list.appendChild(sep);
    }
    for (const student of group.students) {
      appendAttendanceStudentRow(list, student, checked);
    }
  }
  for (const guest of sessionGuests) {
    const row = document.createElement("div");
    row.className = "ap-att-row is-present is-guest";
    row.dataset.participantUuid = guest.participant_uuid;
    row.setAttribute("aria-pressed", "true");
    row.innerHTML = `<span class="ap-att-check" aria-hidden="true">✓</span><span class="ap-att-name">${escapeHtml(guest.codename)} <span class="ap-guest-flag">guest</span></span>`;
    list.appendChild(row);
  }
  updateAttCount();
  paintDivisionMeter();
  paintScoreboardPreviewTotals();
}

/**
 * MCK-185: the Options-strip scoreboard shows each team's live game total,
 * summed from the same numbers as the Class list GAME column, so it moves
 * with every award (Score teams, +1 chips) instead of sitting at 0.
 */
function paintScoreboardPreviewTotals() {
  const slots = document.querySelectorAll("#ap-scoreboard-preview-wrap .sb-preview-team");
  if (!slots.length) return;
  const teams = classListGroupsByTeam()
    ? classListRosterOrder(projectedClassListStudents()).filter((group) => group.name)
    : [];
  slots.forEach((slot, index) => {
    const group = teams[index];
    const nameEl = slot.querySelector(".sb-preview-name");
    const scoreEl = slot.querySelector(".sb-preview-score");
    let total = 0;
    for (const student of group?.students || []) {
      const pts = Number(
        student.game_points ??
          student.session_points ??
          sessionGamePoints[String(student.id)] ??
          0
      );
      if (Number.isFinite(pts)) total += pts;
    }
    if (nameEl) nameEl.textContent = group ? group.name.toUpperCase() : `TEAM ${index + 1}`;
    if (scoreEl) scoreEl.textContent = classListPts(total);
    if (group?.color) slot.style.borderLeftColor = group.color;
    else slot.style.removeProperty("border-left-color");
  });
}

/**
 * True when the teacher has the class list open.
 * @returns {boolean}
 */
function classListIsOpen() {
  return document.body.classList.contains("class-list-open");
}

/**
 * Pin the drawer top edge under the live header bar.
 */
function syncClassListDrawerTop() {
  const header = $("live-header");
  const root = $("ap-root");
  if (!(header instanceof HTMLElement) || !(root instanceof HTMLElement)) return;
  const bottom = header.getBoundingClientRect().bottom;
  root.style.setProperty("--class-list-drawer-top", `${Math.round(bottom)}px`);
}

/**
 * Label and tooltip for the class-list header control. Does not change open/closed.
 */
function paintClassListToggle() {
  const btn = $("class-list-toggle");
  if (!(btn instanceof HTMLButtonElement)) return;
  const open = classListIsOpen();
  const n = selectedPresent().length + sessionGuests.length;
  btn.textContent = classListToggleLabel(open, n);
  const tip = classListToggleTitle(open);
  const aria = classListToggleAriaLabel(open);
  btn.title = tip;
  btn.setAttribute("aria-label", aria);
  btn.setAttribute("aria-expanded", open ? "true" : "false");
  const scrim = $("class-list-scrim");
  if (scrim instanceof HTMLElement) {
    scrim.hidden = !open;
  }
  syncClassListDrawerTop();
}

/**
 * Open or close the class list and remember it for this teacher.
 * @param {boolean} open
 */
function setClassListOpen(open) {
  const shown = Boolean(open);
  document.body.classList.toggle("class-list-open", shown);
  document.body.classList.toggle("class-list-collapsed", !shown);
  const pane = $("class-list-pane");
  if (pane instanceof HTMLElement) pane.hidden = !shown;
  const teacherId = document.body?.dataset?.userId || "";
  try {
    localStorage.setItem(classListStorageKey(teacherId), shown ? "open" : "closed");
  } catch (_err) {
    /* Private mode keeps the choice for this page only. */
  }
  paintClassListToggle();
}

/**
 * One click opens or closes the class list. Slide changes do not call this.
 */
function bindClassListToggle() {
  const btn = $("class-list-toggle");
  if (!(btn instanceof HTMLButtonElement) || btn.dataset.bound === "1") return;
  btn.dataset.bound = "1";
  btn.addEventListener("click", () => setClassListOpen(!classListIsOpen()));
  if (classListEscBound !== "1") {
    classListEscBound = "1";
    document.addEventListener("keydown", (event) => {
      if (event.key !== "Escape" || !classListIsOpen()) return;
      if (document.querySelector("dialog[open]") instanceof HTMLDialogElement) return;
      setClassListOpen(false);
      event.preventDefault();
    });
  }
  paintClassListToggle();
  syncClassListDrawerTop();
  if (classListLayoutBound !== "1") {
    classListLayoutBound = "1";
    window.addEventListener("resize", syncClassListDrawerTop, { passive: true });
  }
}

/** @type {"0"|"1"} */
let classListEscBound = "0";
/** @type {"0"|"1"} */
let classListLayoutBound = "0";

/**
 * Live present count in the header and class-list pane.
 */
function updateAttCount() {
  const n = selectedPresent().length + sessionGuests.length;
  const el = $("ap-att-count");
  if (el) el.textContent = `Attendance: ${n}`;
  const summary = $("ap-att-summary");
  if (summary) {
    summary.textContent = `(${projectedClassListStudents().length + sessionGuests.length})`;
  }
  const present = $("live-header-present");
  if (present) present.textContent = `Present ${n}`;
  if (typeof paintClassListToggle === "function") paintClassListToggle();
}

bindClassListToggle();

/**
 * True when a supplied round, or the active live round, is a break.
 * @param {{kind?: string}|null} [round]
 * @returns {boolean}
 */
function isBreakRound(round = null) {
  if (round?.kind) return String(round.kind) === "break";
  const game = overlayState?.game || {};
  if (game.round_kind) return String(game.round_kind) === "break";
  const rounds = game.rounds || [];
  const n = Number(game.round) || 1;
  return String(rounds[n - 1]?.kind || "") === "break";
}

/**
 * True when the active live round is Open Question.
 * @returns {boolean}
 */
function isOpenQuestionRound() {
  if (isBreakRound()) return false;
  const game = overlayState?.game || {};
  if (game.round_kind) return String(game.round_kind) === "open";
  const rounds = game.rounds || [];
  const n = Number(game.round) || 1;
  const row = rounds[n - 1];
  if (row?.kind) return row.kind === "open";
  const title = String(game.round_title || "").toLowerCase();
  return title.includes("open question") || title === "";
}

/**
 * True when current round kind is Team Challenge.
 * @returns {boolean}
 */
function isChallengeRound() {
  if (isBreakRound()) return false;
  const game = overlayState?.game || {};
  if (game.round_kind) return String(game.round_kind) === "challenge";
  const rounds = game.rounds || [];
  const n = Number(game.round) || 1;
  const row = rounds[n - 1];
  if (row?.kind) return row.kind === "challenge";
  const title = String(game.round_title || "").toLowerCase();
  return title.includes("team challenge") || title.includes("challenge");
}

/**
 * True when scoring uses a profile matrix (Open Question or Team Challenge).
 * @returns {boolean}
 */
function isProfileMatrixRound() {
  return isOpenQuestionRound() || isChallengeRound();
}

/**
 * Paint locked summaries for every completed round before the active round.
 * @param {any} state
 */
function renderPastRounds(state) {
  const box = $("ap-score-past-rounds");
  if (!box) return;
  const game = state?.game || {};
  const currentRound = Number(game.round) || 1;
  const pastRounds = (game.rounds || []).slice(0, Math.max(0, currentRound - 1));
  box.hidden = pastRounds.length === 0;
  box.innerHTML = pastRounds
    .map((round, index) => {
      const kindLabel =
        ROUND_KIND_OPTIONS.find((option) => option.kind === round.kind)?.label ||
        round.kind ||
        `Round ${index + 1}`;
      const title = round.title || round.round_title || kindLabel;
      const minutes =
        Number(round.minutes) || Number(round.duration_sec) / 60;
      return `<div class="ap-past-round">
        <span>Round ${index + 1} · ${escapeHtml(title)}${minutes > 0 ? ` · ${minutes} min` : ""}</span>
        <span class="ap-past-round-lock">Locked</span>
      </div>`;
    })
    .join("");
}

/**
 * Update round labels, timer, history, and break-only scoring visibility.
 * @param {any} state
 * @returns {boolean} Whether the active round is a break.
 */
function renderScoringRoundChrome(state) {
  const game = state?.game || {};
  const n = Number(game.round) || 1;
  const currentRound = (game.rounds || [])[n - 1] || null;
  const kindLabel =
    ROUND_KIND_OPTIONS.find(
      (option) => option.kind === (game.round_kind || currentRound?.kind)
    )?.label || "";
  const title = game.round_title || currentRound?.title || kindLabel || `Round ${n}`;
  const label = $("ap-round-label");
  if (label) label.textContent = `Round ${n} · ${title}`;
  roundEndsAtMs = lockRoundDeadline(roundEndsAtMs, game.round_ends_at_ms);
  paintLiveClock();
  renderPastRounds(state);

  const breakRound = isBreakRound();
  const breakBanner = $("ap-break-banner");
  if (breakBanner) {
    breakBanner.hidden = !breakRound;
    breakBanner.textContent = breakRound
      ? `Break in progress · ${title}. Scoring is paused.`
      : "";
  }
  const scoreBody = document.querySelector("#ap-panel-score .ap-score-body");
  if (scoreBody instanceof HTMLElement) scoreBody.hidden = breakRound;
  const meta = $("ap-live-meta");
  if (meta) meta.hidden = breakRound;
  const tabs = $("ap-score-team-tabs");
  if (tabs && breakRound) {
    tabs.hidden = true;
    tabs.innerHTML = "";
  }
  window.dispatchEvent(
    new CustomEvent("lloves-score-round", {
      detail: {
        roundKind: game.round_kind || currentRound?.kind || "",
        liveSessionId: liveSessionId || Number(root?.dataset.liveSessionId || 0),
        classId,
        overlayState: state,
        breakRound,
      },
    })
  );
  return breakRound;
}

/**
 * Route to the scoring accordion step after begin/rename/start.
 * @param {any} state
 * @param {{stayOnScore?: boolean}} [opts]
 */
async function openLiveScoring(state, opts = {}) {
  overlayState = state;
  scoringLocked = true;
  await ensureOpenProfilesLoaded();
  const teams = state.teams || [];
  const isIndividual = teams.length === 1 && teams[0]?.name === "Class";
  trackMode = isIndividual ? "individual" : "team";
  for (const s of state.students || []) {
    if (s.late) sessionLateIds.add(Number(s.id));
  }
  for (const t of teams) {
    for (const m of t.members || []) {
      if (m.late) sessionLateIds.add(Number(m.id));
    }
  }
  const breakRound = renderScoringRoundChrome(state);
  const scoreEnd = $("ap-score-end");
  const scoreCancel = $("ap-score-cancel");
  if (breakRound) {
    pendingTeam = null;
    liveStamp = "";
    $("ap-score-list") && ($("ap-score-list").innerHTML = "");
    $("ap-live-teams") && ($("ap-live-teams").innerHTML = "");
    renderOpenProfileBar();
  } else if (isIndividual) {
    $("ap-live-teams") && ($("ap-live-teams").innerHTML = "");
    renderScoreList();
  } else {
    $("ap-score-list") && ($("ap-score-list").innerHTML = "");
    renderLiveTeams(state);
  }
  if (scoreEnd) scoreEnd.hidden = false;
  if (scoreCancel) scoreCancel.hidden = false;
  showPanel("score");
  renderAttendanceList();
}

/**
 * Canonical class date: open session first, then picker, then default.
 * Preferring session prevents loadContext/bindAllPickers from clobbering
 * the teacher-chosen day into “today” before attendance / end-game writes.
 * @returns {string}
 */
function sessionIso() {
  const fromSession = String(overlayState?.session?.meeting_date || "").trim();
  if (fromSession) return fromSession;
  const fromAtt =
    $("ap-meeting-date")?.value || pickerValue($("ap-meeting-date"), logContext);
  if (fromAtt) return fromAtt;
  return defaultSchoolDay(logContext) || todayISO();
}

/**
 * Save attendance and open the tracking choice.
 * @param {string} [iso]
 */
async function submitLogParticipation(iso) {
  const sessionMeeting = overlayState?.session?.meeting_date || null;
  const meeting =
    iso ||
    sessionMeeting ||
    $("ap-meeting-date")?.value ||
    sessionIso();
  syncOverlayPickers(logContext, meeting);
  await ensureMeetingDate(meeting);
  overlayState = await api(`/api/classes/${classId}/game/attendance`, {
    method: "POST",
    body: JSON.stringify({ present_ids: selectedPresent(), meeting_date: meeting }),
  });
  syncOverlayPickers(logContext, meeting);
  notifyAttendanceRefresh();
  showPanel("gamify");
}

/**
 * Set individual vs team from count (no Individual/Teams toggle).
 * @param {"individual"|"team"} mode
 */
function selectTrackMode(mode) {
  trackMode = mode;
  if (mode === "individual" && draftRound.kind !== "open") {
    draftRound = { kind: "open", minutes: 20, title: "" };
  }
  if (mode === "individual" && nextDraftRound.kind !== "open") {
    nextDraftRound = { kind: "open", minutes: 10, title: "" };
  }
  paintTeamsStripEnabled();
  syncScoreboardPreview();
  if (currentStep === "rounds") renderRoundsPanel();
  updateStepSummaries();
  const nextMode = mode === "team" ? "teams" : "individual";
  if (teacherState.groups_configured && teacherState.teams_mode !== nextMode) {
    teacherState.teams_mode = nextMode;
    patchTeacherState({ teams_mode: nextMode }, { silent: true });
  }
  renderAttendanceList();
}

const QUIT_RETRY = "Still finishing — Retry";

/**
 * The Quit confirm dialog, when the course page has one.
 * @returns {HTMLDialogElement|null}
 */
function quitDialog() {
  const dialog = document.getElementById("quit-live-dialog");
  return dialog instanceof HTMLDialogElement ? dialog : null;
}

/**
 * Write the dialog status line, or clear it.
 * @param {string} text
 */
function setQuitStatus(text) {
  const status = document.getElementById("quit-live-status");
  if (!(status instanceof HTMLElement)) return;
  status.textContent = text || "";
  status.hidden = !text;
}

/**
 * Show or hide the Quit spinner and lock the dialog buttons.
 * @param {HTMLFormElement} form
 * @param {boolean} busy
 */
function setQuitBusy(form, busy) {
  const dialog = quitDialog();
  if (dialog) dialog.setAttribute("aria-busy", busy ? "true" : "false");
  form.setAttribute("aria-busy", busy ? "true" : "false");
  const button = document.getElementById("quit-live-confirm");
  if (button instanceof HTMLButtonElement) {
    button.disabled = busy;
    button.textContent = busy ? "Quitting…" : "Quit and delete";
  }
  const back = form.querySelector("[data-close-quit-live]");
  if (back instanceof HTMLButtonElement) back.disabled = busy;
}

/**
 * POST Quit and keep the confirm dialog open until the wipe finishes.
 * A 409 or a dropped connection stays in the dialog with a retry.
 * The overlay closes only after the server says the wipe finished.
 * @param {HTMLFormElement} form
 */
async function submitQuitLive(form) {
  if (form.getAttribute("aria-busy") === "true") return;
  setQuitStatus("");
  setQuitBusy(form, true);
  try {
    const response = await fetch(form.action, {
      method: "POST",
      headers: { Accept: "application/json" },
      credentials: "same-origin",
    });
    let payload = {};
    try {
      payload = await response.json();
    } catch (_err) {
      payload = {};
    }
    if (!response.ok) {
      setQuitStatus(QUIT_RETRY);
      setQuitBusy(form, false);
      return;
    }
    closeLiveSessionOverlay();
    const next = typeof payload.redirect === "string" ? payload.redirect : form.action;
    window.location.assign(next);
  } catch (_err) {
    setQuitStatus(QUIT_RETRY);
    setQuitBusy(form, false);
  }
}

/**
 * Open the Quit confirm dialog, or send the wipe once it is already open.
 * The dialog stays up while the request is in flight.
 * @param {HTMLFormElement|null|undefined} form
 * @returns {boolean} false so a form POST never navigates away
 */
function confirmQuitAndCloseOverlay(form) {
  if (!(form instanceof HTMLFormElement)) return false;
  const dialog = quitDialog();
  if (dialog && !dialog.open) {
    setQuitStatus("");
    dialog.showModal();
    return false;
  }
  void submitQuitLive(form);
  return false;
}

/**
 * Show the Quit dialog. Nothing is deleted until Quit and delete is pressed.
 */
function openQuitDialog() {
  const dialog = quitDialog();
  if (!dialog) return;
  setQuitStatus("");
  dialog.showModal();
}

$("live-quit-class")?.addEventListener("click", () => {
  openQuitDialog();
});

document.querySelector("[data-close-quit-live]")?.addEventListener("click", () => {
  const form = $("live-quit-class-form");
  if (form instanceof HTMLFormElement && form.getAttribute("aria-busy") === "true") return;
  const dialog = quitDialog();
  if (dialog) dialog.close();
});

quitDialog()?.addEventListener("cancel", (event) => {
  const form = $("live-quit-class-form");
  if (form instanceof HTMLFormElement && form.getAttribute("aria-busy") === "true") {
    event.preventDefault();
  }
});

$("live-quit-class-form")?.addEventListener("submit", (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  if (!(form instanceof HTMLFormElement)) return;
  const dialog = quitDialog();
  if (dialog && !dialog.open) {
    setQuitStatus("");
    dialog.showModal();
    return;
  }
  void submitQuitLive(form);
});

for (const id of ["ap-validate-cancel", "ap-score-cancel"]) {
  $(id)?.addEventListener("click", () => {
    const form = $("live-quit-class-form");
    if (form instanceof HTMLFormElement) {
      confirmQuitAndCloseOverlay(form);
      return;
    }
    if (id === "ap-score-cancel") {
      // MCK-192 (c): Quit discards this game's points.
      if (!window.confirm("Quit scoring? This game's points won't be saved.")) return;
    }
    cancelOverlay();
  });
}

document.querySelectorAll("[data-track-nav='quit']").forEach((btn) => {
  if (btn.id === "ap-score-cancel" || btn.id === "ap-validate-cancel") return;
  btn.addEventListener("click", () => {
    const form = $("live-quit-class-form");
    if (form instanceof HTMLFormElement) {
      confirmQuitAndCloseOverlay(form);
      return;
    }
    cancelOverlay();
  });
});

$("ap-allow-guests")?.addEventListener("change", async (event) => {
  const box = event.currentTarget;
  const id = liveSessionId || readLiveSessionId();
  if (!id) return;
  const allowed = Boolean(box?.checked);
  try {
    const payload = await api(`/api/live-sessions/${id}/guests`, {
      method: "POST",
      body: JSON.stringify({ allow_unmatched_guests: allowed }),
    });
    syncAllowGuestsCheckbox(payload?.allow_unmatched_guests);
  } catch (err) {
    if (box) box.checked = !allowed;
    showError("#ap-overlay-error", err);
  }
});

$("ap-att-log")?.addEventListener("click", async () => {
  try {
    await withValidatedDate(sessionIso(), (d) => submitLogParticipation(d));
  } catch (err) {
    showError("#ap-overlay-error", err);
  }
});

$("ap-gamify-next")?.addEventListener("click", async () => {
  try {
    if (trackMode === "team") {
      await withValidatedDate(sessionIso(), async (meeting) => {
        const ids = selectedPresent();
        if (!ids.length) {
          throw new Error(
            "No students have joined yet. Share the live session code, then continue when someone is present."
          );
        }
        // Persist present flags and advance game status to ``teams`` before assign.
        overlayState = await api(`/api/classes/${classId}/game/attendance`, {
          method: "POST",
          body: JSON.stringify({ present_ids: ids, meeting_date: meeting }),
        });
        renderTeamsPanel();
        showPanel("teams");
      });
      return;
    }
    await withValidatedDate(sessionIso(), async (meeting) => {
      const ids = selectedPresent();
      // Park on rounds (Class team) so Start Round uses the same start-rounds path.
      overlayState = await api(`/api/classes/${classId}/game/ungamified`, {
        method: "POST",
        body: JSON.stringify({
          present_ids: ids,
          meeting_date: meeting,
          go_live: false,
        }),
      });
      draftRound = { kind: "open", minutes: 20, title: "" };
      nextDraftRound = { kind: "open", minutes: 10, title: "" };
      setupRoundNumber = 1;
      pendingScoreboard = false;
      renderRoundsPanel();
      showPanel("rounds");
    });
  } catch (err) {
    showError("#ap-overlay-error", err);
  }
});

$("ap-validate-apply")?.addEventListener("click", async () => {
  if (!(await confirmReplaceSaved())) return;
  const reservedWin = reserveLiveSessionOverlay();
  applyValidateDateChoice({ reservedWin }).catch((err) => showError("#ap-overlay-error", err));
});

$("ap-join-billboard-copy")?.addEventListener("click", (event) => {
  event.preventDefault();
  copyJoinBillboardCode();
});

$("ap-join-billboard-code")?.addEventListener("click", openJoinStrip);

const TEAM_COLORS = [
  "#c8102e",
  "#0b3d91",
  "#ffb81c",
  "#00843d",
  "#7b2d8e",
  "#e87722",
  "#00a3e0",
  "#5c3317",
];

/**
 * ESPN-bar color for a 0-based team index.
 * @param {number} sortOrder
 * @returns {string}
 */
function teamColorByIndex(sortOrder) {
  return TEAM_COLORS[Math.max(0, Number(sortOrder) || 0) % TEAM_COLORS.length];
}

/**
 * Current stepper value (1 = no teams).
 * @returns {number}
 */
function currentTeamCount() {
  if (teacherState.groups_configured && lastGroups.length) {
    return Math.max(2, lastGroups.length);
  }
  const raw = Number($("ap-n-teams")?.value);
  if (!Number.isFinite(raw)) return 2;
  return Math.max(2, Math.round(raw));
}

/**
 * Present-student count for the TEAMS stepper and division meter.
 * Prefers the live ClassList selection; empty overlay ``present_ids``
 * must not pin the max at a low hard-cap.
 * @returns {number}
 */
function presentCountForTeams() {
  const selected = selectedPresent().length;
  if (selected) return selected;
  const overlay = overlayState?.present_ids;
  return Array.isArray(overlay) ? overlay.length : 0;
}

/**
 * Team-count bounds from present students. Min 1 = no teams.
 * Max is the present count (not a low hard-cap).
 * @returns {{min:number, max:number}}
 */
function nTeamsBounds() {
  const present = presentCountForTeams();
  return { min: 2, max: Math.max(2, present) };
}

/**
 * Even-split division band for N present students on K teams.
 * Count 1 is individuals. Mirrors ``teams.division_strength``.
 * @param {number} presentCount
 * @param {number} teamCount
 * @returns {"individuals"|"optimal"|"okay"|"not_recommended"}
 */
function divisionStrength(presentCount, teamCount) {
  const n = Math.max(0, Math.round(Number(presentCount) || 0));
  const k = Math.round(Number(teamCount) || 0);
  if (k <= 1) return "individuals";
  if (n < 1 || k > n) return "not_recommended";
  const low = Math.floor(n / k);
  const remainder = n % k;
  if (low < 2) return "not_recommended";
  if (n >= 4 && remainder <= 1) return "optimal";
  return "okay";
}

/**
 * Paint the compact division-strength meter beside +/- .
 * Hidden at count 1 (individuals). Updates live with the stepper.
 */
function paintDivisionMeter() {
  const meter = $("ap-division-meter");
  if (!(meter instanceof HTMLElement)) return;
  const teamCount = currentTeamCount();
  const present = presentCountForTeams();
  const band = divisionStrength(present, teamCount);
  const labelEl = $("ap-division-meter-label");
  if (band === "individuals" || teacherState.groups_configured) {
    meter.hidden = true;
    meter.removeAttribute("data-band");
    meter.removeAttribute("aria-valuenow");
    meter.removeAttribute("aria-valuetext");
    meter.removeAttribute("title");
    if (labelEl) labelEl.textContent = "";
    return;
  }
  const labels = {
    optimal: { short: "Optimal", title: "Optimal — even split, teams of 2+" },
    okay: { short: "Okay", title: "Okay — usable even-split leftover" },
    not_recommended: {
      short: "Not recommended",
      title: "Not recommended — uneven or singleton teams",
    },
  };
  const copy = labels[band];
  const valueNow = band === "optimal" ? 2 : band === "okay" ? 1 : 0;
  meter.hidden = false;
  meter.dataset.band = band;
  meter.setAttribute("aria-valuenow", String(valueNow));
  meter.setAttribute("aria-valuetext", copy.short);
  meter.title = copy.title;
  if (labelEl) labelEl.textContent = copy.short;
}

/**
 * Show Assign / Track / Rename only when count > 1.
 */
function paintTeamsStripEnabled() {
  const team = currentTeamCount() > 1;
  const configured = Boolean(teacherState.groups_configured);
  const assign = $("live-teams-assign");
  if (assign) {
    assign.hidden = configured;
    assign.setAttribute("aria-disabled", !configured && team ? "false" : "true");
  }
  const opts = $("ap-track-game-opts");
  if (opts) {
    opts.hidden = false;
    opts.setAttribute("aria-disabled", team ? "false" : "true");
    opts.querySelectorAll("input").forEach((box) => {
      if (box instanceof HTMLInputElement) box.disabled = !team;
    });
  }
  const rename = $("ap-teams-rename");
  if (rename instanceof HTMLButtonElement) {
    rename.hidden = !configured;
    rename.disabled = !configured;
    rename.setAttribute("aria-disabled", configured ? "false" : "true");
  }
  if (!team || configured) closeTeamsPops({ keepRename: true });
  paintDivisionMeter();
  paintRoundStrip();
}

/**
 * Paint leftover ROUND chrome when those nodes still exist.
 * Page-4+ no longer ships the type dropdown or SET button.
 */
function paintRoundStrip() {
  const picks = $("live-round-picks");
  if (picks) {
    picks.hidden = false;
    picks.removeAttribute("hidden");
  }
  const select = $("live-round-type");
  if (select instanceof HTMLSelectElement && document.activeElement !== select) {
    select.value = readRoundTypeFromState();
  }
}

/**
 * Selected pedagogical round from persisted flags (one type).
 * @returns {"minds_on"|"action"|"consolidation"}
 */
function readRoundTypeFromState() {
  const flags = teacherState.round_flags || {};
  if (flags.consolidation) return "consolidation";
  if (flags.action) return "action";
  return "minds_on";
}

/**
 * Read the ROUND type dropdown for a SET commit.
 * @returns {{minds_on: boolean, action: boolean, consolidation: boolean}}
 */
function readRoundFlags() {
  const flags = { minds_on: false, action: false, consolidation: false };
  const select = $("live-round-type");
  const value =
    select instanceof HTMLSelectElement ? select.value : readRoundTypeFromState();
  if (value in flags) flags[value] = true;
  else flags.minds_on = true;
  return flags;
}

/**
 * Rename dialog element, or null when the live tab is not mounted.
 * @returns {HTMLDialogElement|null}
 */
function teamsRenameDialog() {
  const el = $("ap-teams-rename-dialog");
  return el instanceof HTMLDialogElement ? el : null;
}

/**
 * Portal the rename dialog onto ``document.body`` so OptionsStrip overflow cannot clip it.
 * @returns {HTMLDialogElement|null}
 */
function mountTeamsRenameDialog() {
  const dialog = teamsRenameDialog();
  if (!dialog) return null;
  if (dialog.parentElement !== document.body) {
    document.body.appendChild(dialog);
  }
  if (dialog.dataset.wired !== "1") {
    dialog.dataset.wired = "1";
    dialog.addEventListener("cancel", () => {
      // Escape: native dialog closes; discard unsaved names.
    });
    dialog.addEventListener("click", (event) => {
      if (event.target === event.currentTarget) {
        event.currentTarget.close();
      }
    });
    dialog.addEventListener("close", () => {
      restoreTeamsRenameFocus();
    });
  }
  return dialog;
}

/**
 * Return focus to the Rename control (or the opener) after the dialog closes.
 */
function restoreTeamsRenameFocus() {
  const back = teamsRenameFocusEl;
  teamsRenameFocusEl = null;
  const target =
    back instanceof HTMLElement && document.contains(back) ? back : $("ap-teams-rename");
  if (target instanceof HTMLElement) target.focus();
}

/**
 * Open the portaled rename modal and move focus into the first name field.
 */
function openTeamsRenameModal() {
  const dialog = mountTeamsRenameDialog();
  if (!dialog || typeof dialog.showModal !== "function") return;
  closeTeamsPops({ keepRename: true });
  const active = document.activeElement;
  teamsRenameFocusEl = active instanceof HTMLElement ? active : $("ap-teams-rename");
  if (!dialog.open) dialog.showModal();
  const first = dialog.querySelector("#ap-name-list input");
  if (first instanceof HTMLElement) first.focus();
}

/**
 * Close the rename modal. Done saves first; Escape / backdrop discard.
 * @param {{save?: boolean}} [opts]
 * @returns {Promise<void>}
 */
async function closeTeamsRenameModal(opts = {}) {
  if (opts.save) {
    await saveTeamNamesFromPop();
  }
  const dialog = teamsRenameDialog();
  if (dialog?.open) dialog.close();
}

/**
 * Open the Manual assign popup. Rename uses ``openTeamsRenameModal`` instead.
 * @param {string} id
 */
function openTeamsPop(id) {
  if (id === "ap-panel-names") {
    openTeamsRenameModal();
    return;
  }
  const dialog = teamsRenameDialog();
  if (dialog?.open) dialog.close();
  const pane = $("team-assign-pane");
  const anchor = $("ap-assign-manual") || $("live-option-card");
  if (pane) {
    if (anchor) {
      const box = anchor.getBoundingClientRect();
      const width = Math.min(320, window.innerWidth - 24);
      let left = Math.round(box.right - width);
      if (left < 12) left = 12;
      if (left + width > window.innerWidth - 12) {
        left = Math.max(12, window.innerWidth - width - 12);
      }
      pane.style.top = `${Math.round(box.bottom + 8)}px`;
      pane.style.left = `${left}px`;
      pane.style.right = "auto";
      pane.style.width = `${width}px`;
    }
    pane.hidden = false;
    pane.removeAttribute("hidden");
  }
  const el = $("ap-manual-assign");
  if (el instanceof HTMLElement) {
    el.hidden = false;
    el.removeAttribute("hidden");
  }
}

/**
 * Hide the Manual popup and discard an open rename modal.
 * @param {{keepRename?: boolean}} [opts]
 */
function closeTeamsPops(opts = {}) {
  const el = $("ap-manual-assign");
  if (el) el.hidden = true;
  const pane = $("team-assign-pane");
  if (pane) pane.hidden = true;
  if (!opts.keepRename) {
    const dialog = teamsRenameDialog();
    if (dialog?.open) dialog.close();
  }
}

/**
 * Clamp team count in the overlay stepper. Count 1 = individual / no teams.
 * @param {number} value
 */
function setNTeams(value) {
  const { min, max } = nTeamsBounds();
  const n = Math.min(max, Math.max(min, Number(value) || min));
  const el = $("ap-n-teams");
  if (el) {
    el.value = String(n);
    el.min = String(min);
    el.max = String(max);
  }
  if (teacherState.groups_configured) {
    paintTeamsStripEnabled();
    paintStudentViewControls();
    renderAttendanceList();
    return;
  }
  if (n > 1) {
    selectTrackMode("team");
    if (lastAssignMode) selectAssignMode(lastAssignMode);
    else syncSetupEnabled();
  } else {
    selectTrackMode("individual");
    syncSetupEnabled();
  }
  paintTeamsStripEnabled();
  paintStudentViewControls();
  renderAttendanceList();
}

/**
 * Refresh the teams overlay from game state (scoreboard/rank live on Tracking mode).
 */
function renderTeamsPanel() {
  syncScoreboardPreview();
  setNTeams(Number($("ap-n-teams")?.value) || 1);
  syncSetupEnabled();
  if (lastAssignMode) {
    selectAssignMode(lastAssignMode);
  } else {
    renderAttendanceList();
  }
}

/**
 * Show the Options-strip scoreboard preview whenever the toggle is on.
 */
function syncScoreboardPreview() {
  const wrap = $("ap-scoreboard-preview-wrap");
  if (wrap) wrap.hidden = !Boolean(teacherState.scoreboard_visible);
  syncQuietStripSuppressed();
}

/**
 * Highlight Assign Balanced / Random / Manual choice.
 * @param {"random"|"balanced"|"manual"} mode
 */
function selectAssignMode(mode) {
  lastAssignMode = mode;
  for (const [id, key] of [
    ["ap-assign-balanced", "balanced"],
    ["ap-assign-random", "random"],
    ["ap-assign-manual", "manual"],
  ]) {
    const btn = $(id);
    if (!(btn instanceof HTMLElement)) continue;
    const on = key === mode;
    btn.classList.toggle("is-selected", on);
    btn.classList.toggle("is-active", on);
    btn.setAttribute("aria-pressed", on ? "true" : "false");
  }
  syncSetupEnabled();
  renderAttendanceList();
}

/**
 * Set Up stays disabled until Balanced / Random / Manual is chosen.
 */
function syncSetupEnabled() {
  const btn = $("live-teams-start");
  if (!(btn instanceof HTMLButtonElement)) return;
  btn.disabled = !lastAssignMode || currentTeamCount() < 2;
}

$("ap-n-teams-down")?.addEventListener("click", () => setNTeams(Number($("ap-n-teams").value) - 1));
$("ap-n-teams-up")?.addEventListener("click", () => setNTeams(Number($("ap-n-teams").value) + 1));
$("ap-n-teams")?.addEventListener("change", () => setNTeams(Number($("ap-n-teams").value)));
/**
 * Assign teams, open Meet Your Team, and start the overlay meet timer.
 * @param {"random"|"balanced"|"manual"} mode
 */
async function assign(mode) {
  lastAssignMode = mode;
  const meeting = sessionIso();
  const ids = selectedPresent();
  if (!ids.length) {
    throw new Error(
      "No students have joined yet. Share the live session code, then continue when someone is present."
    );
  }
  // Ensure present flags + ``teams`` status even if Attendance Next was skipped.
  overlayState = await api(`/api/classes/${classId}/game/attendance`, {
    method: "POST",
    body: JSON.stringify({ present_ids: ids, meeting_date: meeting }),
  });
  const payload = {
    n_teams: Number($("ap-n-teams").value),
    mode,
    scoreboard_visible: Boolean(teacherState.scoreboard_visible),
  };
  if (mode === "manual") {
    payload.assignments = [...document.querySelectorAll("#ap-manual-list .team-step")].map((el) => ({
      student_id: Number(el.dataset.studentId),
      team_index: Number(el.dataset.teamIndex),
    }));
  }
  overlayState = await api(`/api/classes/${classId}/game/assign`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
  closeTeamsPops();
  renderAttendanceList();
  updateStepSummaries();
}

/**
 * Default session-timer minutes for the current pedagogical stage.
 * Meet stays 3; Play uses 5. Other stages keep the Meet default.
 * @param {string} [stage]
 * @returns {number}
 */
function sessionTimerDefaultMinutes(stage = teacherState.stage) {
  return stage === "play" ? 5 : 3;
}

/**
 * Read session timer minutes from the stepper.
 * @returns {number}
 */
function sessionTimerMinutes() {
  const raw = Number($("ap-meet-minutes")?.value);
  if (!Number.isFinite(raw)) return sessionTimerDefaultMinutes();
  return Math.max(1, Math.min(30, Math.round(raw)));
}

/**
 * Clamp the session timer stepper and idle clock.
 * @param {number} value
 */
function setSessionTimerMinutes(value) {
  const fallback = sessionTimerDefaultMinutes();
  const n = Math.max(1, Math.min(30, Number(value) || fallback));
  const el = $("ap-meet-minutes");
  if (el) el.value = String(n);
  const clock = $("ap-meet-live-clock");
  const btn = $("ap-meet-start");
  const state = btn?.dataset.meetState || "idle";
  if (clock && (state === "idle" || state === "paused")) {
    clock.textContent = formatCountdown(n * 60);
  }
  if (state === "paused") {
    persistPausedTimerMinutes(n);
  }
}

/**
 * Persist remaining session/Meet countdown as N integer minutes while paused.
 * @param {number} minutes
 * @returns {Promise<void>}
 */
async function persistPausedTimerMinutes(minutes) {
  const n = Math.max(1, Math.min(30, Math.round(Number(minutes) || 1)));
  try {
    overlayState = await api(`/api/classes/${classId}/game/timer/remaining`, {
      method: "POST",
      body: JSON.stringify({ minutes: n }),
    });
    applySessionTimerUi(overlayState);
  } catch (err) {
    showError("#ap-overlay-error", err);
  }
}

let lastSessionTimerStage = "";

/**
 * Apply Meet (3) / Play (5) defaults when the idle timer changes stage.
 */
function applySessionTimerStageDefaults() {
  const stage = teacherState.stage || "join";
  if (stage === lastSessionTimerStage) return;
  lastSessionTimerStage = stage;
  const btn = $("ap-meet-start");
  if ((btn?.dataset.meetState || "idle") !== "idle") return;
  setSessionTimerMinutes(sessionTimerDefaultMinutes(stage));
}

/**
 * Start the stage-independent session countdown.
 * @returns {Promise<void>}
 */
async function startSessionTimer() {
  const minutes = sessionTimerMinutes();
  overlayState = await api(`/api/classes/${classId}/game/timer/start`, {
    method: "POST",
    body: JSON.stringify({ minutes }),
  });
  applySessionTimerUi(overlayState);
}

/**
 * Paint SessionTimer Start/Pause/Resume above ClassList.
 * Updates label and clock text in place. Never hides the stepper,
 * never remounts Left|Right chrome, never swaps layout mode.
 * @param {any} [state]
 */
function applySessionTimerUi(state = overlayState) {
  lockClassListPane();
  const game = state?.game || {};
  const stepper = $("ap-meet-stepper");
  const clock = $("ap-meet-live-clock");
  const btn = $("ap-meet-start");
  const restart = $("ap-meet-restart");
  const stop = $("ap-meet-stop");
  const endsAt = Number(game.round_ends_at_ms) || 0;
  const expired =
    Boolean(game.round_ends_at_ms) &&
    !game.timer_paused &&
    remainingUntilMs(endsAt) <= 0;
  const running = Boolean(game.round_ends_at_ms) && !game.timer_paused && !expired;
  const paused = Boolean(game.timer_paused);
  if (stepper) {
    stepper.hidden = false;
    stepper.removeAttribute("hidden");
    const freeze = running;
    stepper.setAttribute("aria-disabled", freeze ? "true" : "false");
    for (const el of stepper.querySelectorAll("button, input")) {
      if (el instanceof HTMLButtonElement || el instanceof HTMLInputElement) {
        el.disabled = freeze;
      }
    }
  }
  if (clock) {
    clock.hidden = false;
    clock.removeAttribute("hidden");
    if (running) {
      sessionEndsAtMs = endsAt;
      clock.textContent = formatCountdown(remainingUntilMs(sessionEndsAtMs));
    } else if (paused) {
      sessionEndsAtMs = 0;
      clock.textContent = formatCountdown(Number(game.round_remaining_sec) || 0);
    } else if (expired) {
      sessionEndsAtMs = endsAt;
      clock.textContent = formatCountdown(0);
    } else {
      sessionEndsAtMs = 0;
      clock.textContent = formatCountdown(sessionTimerMinutes() * 60);
    }
  }
  if (btn) {
    if (running) {
      btn.textContent = "Pause";
      btn.dataset.meetState = "running";
    } else if (paused) {
      btn.textContent = "Resume";
      btn.dataset.meetState = "paused";
    } else if (expired) {
      btn.textContent = "Start";
      btn.dataset.meetState = "expired";
    } else {
      btn.textContent = "Start";
      btn.dataset.meetState = "idle";
    }
  }
  if (restart) {
    const showRestart = paused || running || expired;
    restart.hidden = !showRestart;
    if (showRestart) restart.removeAttribute("hidden");
    else restart.setAttribute("hidden", "");
  }
  if (stop) {
    const showStop = paused || running || expired;
    stop.hidden = !showStop;
    if (showStop) stop.removeAttribute("hidden");
    else stop.setAttribute("hidden", "");
  }
}

/** Session countdown deadline (epoch ms), or 0 when idle/paused. */
let sessionEndsAtMs = 0;

/**
 * Tick the session countdown when running.
 * Clock text only — never toggles hidden or remounts chrome.
 */
function paintSessionClock() {
  const clock = $("ap-meet-live-clock");
  const btn = $("ap-meet-start");
  if (!clock) return;
  if (btn?.dataset.meetState !== "running" && btn?.dataset.meetState !== "expired") return;
  if (!sessionEndsAtMs) return;
  const left = remainingUntilMs(sessionEndsAtMs);
  clock.textContent = formatCountdown(left);
  if (left <= 0) {
    if (btn && btn.dataset.meetState === "running") {
      btn.textContent = "Start";
      btn.dataset.meetState = "expired";
      const restart = $("ap-meet-restart");
      if (restart) {
        restart.hidden = false;
        restart.removeAttribute("hidden");
      }
      const stop = $("ap-meet-stop");
      if (stop) {
        stop.hidden = false;
        stop.removeAttribute("hidden");
      }
      const stepper = $("ap-meet-stepper");
      if (stepper) {
        stepper.setAttribute("aria-disabled", "false");
        for (const el of stepper.querySelectorAll("button, input")) {
          if (el instanceof HTMLButtonElement || el instanceof HTMLInputElement) {
            el.disabled = false;
          }
        }
      }
    }
    void closeAnswersAtZero(sessionEndsAtMs);
  }
}

/** Deadline (epoch ms) already sent to ``timer-expired``. */
let timerCloseSentFor = 0;
/** Calls made for ``timerCloseSentFor``; a safety cap so 0:00 never spams. */
let timerCloseTries = 0;
const TIMER_CLOSE_MAX_TRIES = 12;
let timerCloseInFlight = false;
let timerCloseDone = false;
/** ``Date.now()`` before which clock ticks do not call again. */
let timerCloseNextAt = 0;

/**
 * Opt-in "Close answers at 0:00" (MCK-27). Ask the server to close open
 * questions once per deadline. The server re-checks its own clock and the
 * flag, so an early tick closes nothing. When nothing closed, the server's
 * ``due_in_ms`` says when to ask again, so a fast or slow teacher clock
 * still lands the close (M2). The server also closes on its own from the
 * state polls; this call just makes the teacher board flip at once.
 * @param {number} deadlineMs
 */
async function closeAnswersAtZero(deadlineMs) {
  if (!teacherState.timer_closes_answers || !deadlineMs) return;
  if (timerCloseSentFor !== deadlineMs) {
    timerCloseSentFor = deadlineMs;
    timerCloseTries = 0;
    timerCloseDone = false;
    timerCloseNextAt = 0;
  } else if (timerCloseInFlight || timerCloseDone) {
    return;
  }
  if (Date.now() < timerCloseNextAt) return;
  if (timerCloseTries >= TIMER_CLOSE_MAX_TRIES) return;
  const sessionId = liveSessionId || readLiveSessionId();
  if (!sessionId) return;
  timerCloseTries += 1;
  timerCloseInFlight = true;
  try {
    const result = await api(`/api/live-sessions/${sessionId}/timer-expired`, {
      method: "POST",
      body: "{}",
    });
    const due = Number(result?.due_in_ms);
    if (Array.isArray(result?.closed) && result.closed.length) {
      timerCloseDone = true;
      await refreshLiveQuestionCards();
      await refreshLifecycleResults();
    } else if (result?.due_in_ms != null && Number.isFinite(due) && due > 0) {
      // The server's 0:00 is still ahead (teacher clock runs fast).
      timerCloseNextAt = Date.now() + Math.min(due, 60000) + 250;
    } else {
      // Past 0:00 on the server with nothing left (a poll may have closed
      // it already), or the switch is off or the clock paused. Stop and
      // repaint so the board matches the server.
      timerCloseDone = true;
      await refreshLiveQuestionCards();
    }
  } catch (_) {
    timerCloseNextAt = Date.now() + 2000;
  } finally {
    timerCloseInFlight = false;
  }
}

$("ap-assign-random")?.addEventListener("click", () => {
  if (currentTeamCount() < 2) return;
  selectAssignMode("random");
  closeTeamsPops();
});
$("ap-assign-balanced")?.addEventListener("click", () => {
  if (currentTeamCount() < 2) return;
  selectAssignMode("balanced");
  closeTeamsPops();
});
$("ap-assign-manual")?.addEventListener("click", () => {
  if (currentTeamCount() < 2) return;
  selectAssignMode("manual");
  const nTeams = Number($("ap-n-teams").value);
  const present = new Set(overlayState?.present_ids || selectedPresent());
  const students = sortStudents(
    (overlayState?.students || []).filter((s) => present.has(s.id)),
    nameSort
  );
  const list = $("ap-manual-list");
  if (!list) return;
  list.innerHTML = students
    .map((student, index) => {
      const teamIndex = index % Math.max(1, nTeams);
      return `<div class="manual-row">
        <span>${escapeHtml(displayName(student))}</span>
        <div class="team-step" data-student-id="${student.id}" data-team-index="${teamIndex}">
          <button type="button" data-step="-1">−</button>
          <span class="team-n">Team ${teamIndex + 1}</span>
          <button type="button" data-step="1">+</button>
        </div>
      </div>`;
    })
    .join("");
  openTeamsPop("ap-manual-assign");
});
$("ap-manual-done")?.addEventListener("click", () => closeTeamsPops());
/**
 * True when manual team picker sizes differ by at most one student.
 * @returns {boolean}
 */
function manualTeamsBalanced() {
  const nTeams = Math.max(2, Number($("ap-n-teams")?.value) || 2);
  const counts = Array.from({ length: nTeams }, () => 0);
  for (const el of document.querySelectorAll("#ap-manual-list .team-step")) {
    const idx = Number(el.dataset.teamIndex);
    if (idx >= 0 && idx < nTeams) counts[idx] += 1;
  }
  if (!counts.some((n) => n > 0)) return false;
  const min = Math.min(...counts);
  const max = Math.max(...counts);
  return max - min <= 1;
}

/**
 * Show an assign failure inside the TEAMS OptionsStrip.
 * Never writes ``#ap-overlay-error`` or remounts Active Content.
 * @param {unknown} err
 */
function showTeamsAssignError(err) {
  hideError("#ap-overlay-error");
  showError("#live-teams-assign-error", err);
}

/**
 * Hide the TEAMS OptionsStrip assign error.
 */
function hideTeamsAssignError() {
  hideError("#live-teams-assign-error");
}

/**
 * TEAMS → MEET Next: commit Generate/assign then ``stage=meet`` in one write.
 * Count 1 skips team buckets (individual-safe). Failures stay on TEAMS.
 * @returns {Promise<void>}
 */
async function advanceTeamsToMeet() {
  hideTeamsAssignError();
  const ids = selectedPresent();
  if (!ids.length) {
    showTeamsAssignError(
      new Error(
        "No students have joined yet. Share the live session code, then continue when someone is present."
      )
    );
    return;
  }
  const nTeams = currentTeamCount();
  const body = { advance: "next" };
  if (nTeams >= 2) {
    const mode = lastAssignMode;
    if (!mode) {
      showTeamsAssignError(new Error("Choose Balanced, Random, or Manual first."));
      return;
    }
    if (mode === "manual") {
      const open = $("ap-manual-assign");
      if (!open || open.hidden) {
        showTeamsAssignError(
          new Error("Choose Assign Manually and set each student's team, then Next.")
        );
        return;
      }
      if (!manualTeamsBalanced()) {
        showTeamsAssignError(
          new Error(
            "Balance teams so sizes are equal or off by one, or pick Assign Balanced / Assign Randomly."
          )
        );
        return;
      }
    }
    body.teams_mode = "teams";
    body.assign = {
      n_teams: nTeams,
      mode,
      present_ids: ids,
    };
    if (mode === "manual") {
      body.assign.assignments = [...document.querySelectorAll("#ap-manual-list .team-step")].map(
        (el) => ({
          student_id: Number(el.dataset.studentId),
          team_index: Number(el.dataset.teamIndex),
        })
      );
    }
  } else {
    body.teams_mode = "individual";
  }
  const beforeStage = teacherState.stage;
  await patchTeacherState(body, { errorSelector: "#live-teams-assign-error" });
  if (teacherState.stage === beforeStage && beforeStage === "teams") {
    return;
  }
  hideTeamsAssignError();
  closeTeamsPops();
  renderAttendanceList();
  pendingScoreboard = false;
}

/**
 * Start team grouping without changing the current pedagogical stage.
 * @returns {Promise<void>}
 */
async function startTeamsForCurrentStage() {
  hideTeamsAssignError();
  const ids = selectedPresent();
  if (!ids.length) {
    showTeamsAssignError(
      new Error("No students have joined yet. Share the live session code first.")
    );
    return;
  }
  const nTeams = currentTeamCount();
  if (nTeams < 2) {
    await patchTeacherState({ teams_mode: "individual" });
    return;
  }
  const mode = lastAssignMode;
  if (!mode) {
    showTeamsAssignError(new Error("Choose Balanced, Random, or Manual first."));
    return;
  }
  if (mode === "manual" && !manualTeamsBalanced()) {
    showTeamsAssignError(
      new Error("Set each student's team, then start Teams again.")
    );
    return;
  }
  const scoreboardOn = Boolean(teacherState.scoreboard_visible);
  const assign = { n_teams: nTeams, mode, present_ids: ids, scoreboard_visible: scoreboardOn };
  if (mode === "manual") {
    assign.assignments = [
      ...document.querySelectorAll("#ap-manual-list .team-step"),
    ].map((el) => ({
      student_id: Number(el.dataset.studentId),
      team_index: Number(el.dataset.teamIndex),
    }));
  }
  await patchTeacherState({
    teams_mode: "teams",
    assign,
    scoreboard_visible: scoreboardOn,
  });
  await pollLiveSessionAttendees({ quiet: true });
  renderAttendanceList();
}

$("ap-teams-next")?.addEventListener("click", () => {
  advanceTeamsToMeet();
});
$("ap-manual-list")?.addEventListener("click", (event) => {
  const btn = event.target.closest("[data-step]");
  if (!btn) return;
  const row = btn.closest(".team-step");
  const nTeams = Math.max(2, Number($("ap-n-teams").value) || 2);
  const next = Math.min(nTeams - 1, Math.max(0, Number(row.dataset.teamIndex) + Number(btn.dataset.step)));
  row.dataset.teamIndex = String(next);
  row.querySelector(".team-n").textContent = `Team ${next + 1}`;
});

/**
 * Paint team rename fields plus roster preview with career totals.
 */
function renderNamesPanel() {
  const hint = $("ap-names-hint");
  if (hint) {
    hint.textContent = "Optional: Update team names below";
  }
  const box = $("ap-name-list");
  if (!box) return;
  box.innerHTML = "";
  for (const team of assignedRosterTeams()) {
    const members = sortStudents(team.members || [], nameSort);
    const strength = members.reduce((sum, row) => sum + (Number(row.career_total) || 0), 0);
    const wrap = document.createElement("div");
    wrap.className = "team-preview";
    wrap.innerHTML = `<label class="field">Team ${team.sort_order + 1}<input type="text" data-team-id="${team.id}" value="${escapeHtml(team.name)}"></label>
      <p class="hint">Strength ${escapeHtml(formatPoints(strength))} · ${members.length} students</p>
      <ul class="preview-roster">${members
        .map(
          (row) =>
            `<li><span class="prior">${escapeHtml(formatPoints(row.career_total))}</span> <span class="sv-name">${escapeHtml(displayName(row))}</span></li>`
        )
        .join("")}</ul>`;
    box.appendChild(wrap);
    const input = wrap.querySelector("input[data-team-id]");
    if (input instanceof HTMLInputElement) {
      wireDefaultTeamNameClear(input);
    }
  }
  updateStepSummaries();
}

/**
 * Clear default ``Team N`` placeholder text when the teacher focuses to rename.
 * @param {HTMLInputElement} input
 */
function wireDefaultTeamNameClear(input) {
  input.addEventListener("focus", () => {
    if (/^Team\s+\d+$/i.test(String(input.value || "").trim())) {
      input.value = "";
    }
  });
}

/**
 * Persist rename fields and refresh team labels without remounting shell chrome.
 * @returns {Promise<void>}
 */
async function saveTeamNamesFromPop() {
  const teams = [...document.querySelectorAll("#ap-name-list input")]
    .map((el) => {
      const typed = String(el.value || "").trim();
      const fallback = String(el.defaultValue || "").trim();
      return {
        id: Number(el.dataset.teamId),
        name: typed || fallback,
      };
    })
    .filter((row) => Number.isFinite(row.id) && row.id > 0);
  if (!teams.length) return;
  if (teams.some((row) => !String(row.name || "").trim())) {
    throw new Error("Team name cannot be empty");
  }
  overlayState = await api(`/api/classes/${classId}/game/rename`, {
    method: "POST",
    body: JSON.stringify({ teams, go_live: false }),
  });
  renderAttendanceList();
  updateStepSummaries();
}

/**
 * Draft Team 1..N fields when assign has not run yet.
 */
function renderDraftNamesPanel() {
  const box = $("ap-name-list");
  if (!box) return;
  const n = currentTeamCount();
  box.innerHTML = "";
  for (let i = 0; i < n; i += 1) {
    const wrap = document.createElement("div");
    wrap.className = "team-preview";
    wrap.innerHTML = `<label class="field">Team ${i + 1}<input type="text" data-team-index="${i}" value="Team ${i + 1}"></label>`;
    box.appendChild(wrap);
    const input = wrap.querySelector("input");
    if (input instanceof HTMLInputElement) wireDefaultTeamNameClear(input);
  }
}

$("ap-teams-rename")?.addEventListener("click", async () => {
  if (!teacherState.groups_configured) return;
  try {
    const assigned = assignedRosterTeams();
    if (assigned.length >= 2) {
      renderNamesPanel();
    } else {
      renderDraftNamesPanel();
    }
    openTeamsRenameModal();
  } catch (err) {
    showError("#ap-overlay-error", err);
  }
});

$("ap-teams-rename-done")?.addEventListener("click", () => {
  closeTeamsRenameModal({ save: true }).catch((err) => showError("#ap-teams-rename-error", err));
});

$("ap-start-game")?.addEventListener("click", async () => {
  pendingScoreboard = Boolean(teacherState.scoreboard_visible);
  const teams = [...document.querySelectorAll("#ap-name-list input")].map((el) => ({
    id: Number(el.dataset.teamId),
    name: el.value,
  }));
  try {
    overlayState = await api(`/api/classes/${classId}/game/rename`, {
      method: "POST",
      body: JSON.stringify({ teams, go_live: false }),
    });
    draftRound = { kind: "open", minutes: 20, title: "" };
    nextDraftRound = { kind: "open", minutes: 10, title: "" };
    setupRoundNumber = 1;
    renderRoundsPanel();
    showPanel("rounds");
  } catch (err) {
    showError("#ap-overlay-error", err);
  }
});

$("ap-meet-minutes-down")?.addEventListener("click", () => {
  setSessionTimerMinutes(sessionTimerMinutes() - 1);
});
$("ap-meet-minutes-up")?.addEventListener("click", () => {
  setSessionTimerMinutes(sessionTimerMinutes() + 1);
});
$("ap-meet-minutes")?.addEventListener("change", () => {
  setSessionTimerMinutes(sessionTimerMinutes());
});
$("ap-meet-start")?.addEventListener("click", async () => {
  try {
    hideError("#ap-overlay-error");
    const btn = $("ap-meet-start");
    const state = btn?.dataset.meetState || "idle";
    if (state === "running") {
      overlayState = await api(`/api/classes/${classId}/game/timer/pause`, {
        method: "POST",
        body: "{}",
      });
      applySessionTimerUi(overlayState);
      return;
    }
    if (state === "paused") {
      overlayState = await api(`/api/classes/${classId}/game/timer/resume`, {
        method: "POST",
        body: "{}",
      });
      applySessionTimerUi(overlayState);
      return;
    }
    await startSessionTimer();
  } catch (err) {
    showError("#ap-overlay-error", err);
  }
});

$("ap-meet-restart")?.addEventListener("click", async () => {
  try {
    hideError("#ap-overlay-error");
    await startSessionTimer();
  } catch (err) {
    showError("#ap-overlay-error", err);
  }
});

$("ap-meet-stop")?.addEventListener("click", async () => {
  try {
    hideError("#ap-overlay-error");
    overlayState = await api(`/api/classes/${classId}/game/timer/stop`, {
      method: "POST",
      body: "{}",
    });
    applySessionTimerUi(overlayState);
  } catch (err) {
    showError("#ap-overlay-error", err);
  }
});

$("live-timer-toggle")?.addEventListener("change", () => paintOptionCard());
$("live-teams-start")?.addEventListener("click", async () => {
  try {
    await startTeamsForCurrentStage();
  } catch (err) {
    showTeamsAssignError(err);
  }
});
$("live-redo-groups")?.addEventListener("click", async () => {
  try {
    await redoLiveGroups();
  } catch (err) {
    showTeamsAssignError(err);
  }
});
$("live-timer-closes")?.addEventListener("change", (event) => {
  const input = event.currentTarget;
  if (!(input instanceof HTMLInputElement)) return;
  teacherState.timer_closes_answers = input.checked;
  timerCloseSentFor = 0;
  timerCloseDone = false;
  patchTeacherState({ timer_closes_answers: input.checked }, { silent: true });
});
$("live-hide-absent")?.addEventListener("change", (event) => {
  const input = event.currentTarget;
  if (!(input instanceof HTMLInputElement)) return;
  teacherState.hide_absent = input.checked;
  renderAttendanceList();
  patchTeacherState({ hide_absent: input.checked }, { silent: true });
});

/**
 * Round kinds available for the current tracking mode.
 * Individual tracking is Open Question only; team mode keeps all kinds.
 * @returns {typeof ROUND_KIND_OPTIONS}
 */
function availableRoundKinds() {
  if (trackMode === "individual") {
    return ROUND_KIND_OPTIONS.filter(
      (option) => option.kind === "open" || option.kind === "challenge"
    );
  }
  return ROUND_KIND_OPTIONS;
}

/**
 * Build one round editor row for the sequential setup flow.
 * @param {{kind: string, minutes: number, title: string}} round
 * @param {number} roundNumber
 * @returns {string}
 */
function roundEditorMarkup(round, roundNumber) {
  const kinds = availableRoundKinds();
  const selectedKind = kinds.some((option) => option.kind === round.kind)
    ? round.kind
    : "open";
  const options = kinds
    .map(
      (option) =>
        `<option value="${option.kind}" ${option.kind === selectedKind ? "selected" : ""}>${escapeHtml(option.label)}</option>`
    )
    .join("");
  const kindLocked = false;
  const breakTitle = isBreakRound({ ...round, kind: selectedKind })
    ? `<label class="field ap-round-title">Break title (optional)
        <input type="text" maxlength="80" value="${escapeHtml(round.title || "")}" placeholder="Break" data-round-title>
      </label>`
    : "";
  return `<div class="ap-round-row${isBreakRound({ ...round, kind: selectedKind }) ? " has-title" : ""}">
    <label class="field ap-round-type">Round ${roundNumber}
      <select data-round-kind${kindLocked ? " disabled" : ""}>${options}</select>
    </label>
    <label class="field ap-round-len">Length (min)
      <input type="number" min="1" max="180" value="${Number(round.minutes) || 10}" data-round-minutes>
    </label>
    ${breakTitle}
  </div>`;
}

/**
 * Return a validated API body for one sequential round.
 * @param {{kind: string, minutes: number, title: string}} round
 * @returns {{kind: string, minutes: number, title?: string}}
 */
function roundRequestBody(round) {
  const kind = round.kind;
  const body = {
    kind,
    minutes: Math.max(1, Math.min(180, Number(round.minutes) || 1)),
  };
  if (isBreakRound({ ...round, kind })) {
    const title = String(round.title || "").trim();
    if (title) body.title = title;
  }
  return body;
}

/**
 * Build the single Round N setup editor.
 */
function renderRoundsPanel() {
  const box = $("ap-rounds-list");
  if (!box) return;
  if (trackMode === "individual" && !["open", "challenge"].includes(draftRound.kind)) {
    draftRound = { kind: "open", minutes: draftRound.minutes || 20, title: "" };
  }
  box.innerHTML = roundEditorMarkup(draftRound, setupRoundNumber);
  const title = $("ap-rounds-title");
  if (title) title.textContent = `Scoring ${setupRoundNumber}`;
  const start = $("ap-rounds-start");
  if (start) start.textContent = "Start scoring";
  const hint = $("ap-rounds-hint");
  if (hint) {
    hint.textContent =
      trackMode === "individual"
        ? "Individual tracking uses Open Question or Team Challenge. Formative and Break stay team-only."
        : "Set up one round at a time. Open Question and Team Challenge use action chips when scoring.";
  }
  updateStepSummaries();
}

$("ap-rounds-list")?.addEventListener("change", (event) => {
  const target = event.target;
  if (!(target instanceof HTMLElement)) return;
  if (target.matches("[data-round-kind]") && target instanceof HTMLSelectElement) {
    draftRound.kind = target.value;
    const meta = ROUND_KIND_OPTIONS.find((option) => option.kind === target.value);
    if (meta) draftRound.minutes = meta.defaultMin;
    if (!isBreakRound(draftRound)) draftRound.title = "";
    renderRoundsPanel();
    return;
  }
  if (target.matches("[data-round-minutes]") && target instanceof HTMLInputElement) {
    draftRound.minutes = Math.max(1, Math.min(180, Number(target.value) || 1));
  }
});

$("ap-rounds-list")?.addEventListener("input", (event) => {
  const target = event.target;
  if (target instanceof HTMLInputElement && target.matches("[data-round-title]")) {
    draftRound.title = target.value;
  }
});

$("ap-rounds-start")?.addEventListener("click", async () => {
  const hasLiveOverlay = Boolean(liveSessionId || readLiveSessionId());
  try {
    if (trackMode === "individual" && !["open", "challenge"].includes(draftRound.kind)) {
      draftRound = { ...draftRound, kind: "open" };
    }
    if (String(overlayState?.game?.status || "") === "live") {
      await openLiveScoring(overlayState);
      startLiveSessionPolling();
      return;
    }
    const rounds = [roundRequestBody(draftRound)];
    overlayState = await api(`/api/classes/${classId}/game/start-rounds`, {
      method: "POST",
      body: JSON.stringify({ rounds }),
    });
    if (hasLiveOverlay) ensureLiveSessionOverlay();
    pendingScoreboard = false;
    openLiveScoring(overlayState);
    startLiveSessionPolling();
  } catch (err) {
    showError("#ap-overlay-error", err);
  }
});

/**
 * Paint the inline editor for the next live round.
 */
function renderNextRoundPanel() {
  if (trackMode === "individual" && !["open", "challenge"].includes(nextDraftRound.kind)) {
    nextDraftRound = { kind: "open", minutes: nextDraftRound.minutes || 10, title: "" };
  }
  const fields = $("ap-next-round-fields");
  if (fields) fields.innerHTML = roundEditorMarkup(nextDraftRound, setupRoundNumber);
  const title = $("ap-next-round-title");
  if (title) title.textContent = `Scoring ${setupRoundNumber}`;
  const start = $("ap-next-round-start");
  if (start) start.textContent = "Start scoring";
}

$("ap-add-round-btn")?.addEventListener("click", () => {
  setupRoundNumber = (Number(overlayState?.game?.round) || 1) + 1;
  nextDraftRound = { kind: "open", minutes: 10, title: "" };
  renderNextRoundPanel();
  const form = $("ap-add-next-round");
  if (form) form.hidden = false;
  const add = $("ap-add-round-btn");
  if (add) add.hidden = true;
  // Bring the new round controls to the top of the viewport for editing.
  scrollActiveTrackStepIntoView(form, "start");
});

$("ap-next-round-cancel")?.addEventListener("click", () => {
  const form = $("ap-add-next-round");
  if (form) form.hidden = true;
  const add = $("ap-add-round-btn");
  if (add) add.hidden = false;
});

$("ap-next-round-fields")?.addEventListener("change", (event) => {
  const target = event.target;
  if (!(target instanceof HTMLElement)) return;
  if (target.matches("[data-round-kind]") && target instanceof HTMLSelectElement) {
    nextDraftRound.kind = target.value;
    const meta = ROUND_KIND_OPTIONS.find((option) => option.kind === target.value);
    if (meta) nextDraftRound.minutes = meta.defaultMin;
    if (!isBreakRound(nextDraftRound)) nextDraftRound.title = "";
    renderNextRoundPanel();
    return;
  }
  if (target.matches("[data-round-minutes]") && target instanceof HTMLInputElement) {
    nextDraftRound.minutes = Math.max(
      1,
      Math.min(180, Number(target.value) || 1)
    );
  }
});

$("ap-next-round-fields")?.addEventListener("input", (event) => {
  const target = event.target;
  if (target instanceof HTMLInputElement && target.matches("[data-round-title]")) {
    nextDraftRound.title = target.value;
  }
});

$("ap-next-round-start")?.addEventListener("click", async () => {
  try {
    if (trackMode === "individual" && !["open", "challenge"].includes(nextDraftRound.kind)) {
      nextDraftRound = { ...nextDraftRound, kind: "open" };
    }
    const round = roundRequestBody(nextDraftRound);
    overlayState = await api(`/api/classes/${classId}/game/append-round`, {
      method: "POST",
      body: JSON.stringify(round),
    });
    const form = $("ap-add-next-round");
    if (form) form.hidden = true;
    const add = $("ap-add-round-btn");
    if (add) add.hidden = false;
    liveStamp = "";
    openLiveScoring(overlayState, { stayOnScore: true });
  } catch (err) {
    showError("#ap-overlay-error", err);
  }
});

/**
 * Split look-for labels such as noticed/generalized onto two lines.
 * @param {string} label
 * @returns {string}
 */
function stackedSlashLabel(label) {
  const parts = String(label || "")
    .split("/")
    .map((part) => part.trim())
    .filter(Boolean);
  if (parts.length < 2) return escapeHtml(label);
  return parts.map((part) => escapeHtml(part)).join("<br>");
}

/**
 * Compact student point chips, or Open Question matrix cell buttons.
 * @param {number} id
 * @returns {string}
 */
function studentButtons(id) {
  if (isProfileMatrixRound()) {
    return getActiveMatrixActions()
      .map(
        (action) =>
          `<button type="button" class="ap-action-chip" data-kind="student" data-id="${id}" data-amount="${action.amount}" data-label="${escapeHtml(action.label)}" data-lookfor="${escapeHtml(action.lookfor_key || action.id || "")}" title="+${action.amount}">${stackedSlashLabel(action.label)}</button>`
      )
      .join("");
  }
  return STUDENT_AMOUNTS.map(
    (n) =>
      `<button type="button" class="ap-score-chip" data-kind="student" data-id="${id}" data-amount="${n}">${n > 0 ? "+" : ""}${n}</button>`
  ).join("");
}

/**
 * Builtin profiles document matching historical Open Question chips.
 * @returns {{open: {active_id: string, profiles: object[]}}}
 */
function builtinOpenProfilesDoc() {
  return {
    open: {
      active_id: "default",
      profiles: [{ id: "default", name: "Default", actions: OPEN_QUESTION_ACTIONS.map((a) => ({ ...a })) }],
    },
    challenge: {
      active_id: "team_challenge",
      profiles: [{ id: "team_challenge", name: "Team Challenge", actions: TEAM_CHALLENGE_ACTIONS.map((a) => ({ ...a })) }],
    },
  };
}

/**
 * Actions for the active Open Question profile.
 * @returns {Array<{id: string, label: string, amount: number, lookfor_key?: string}>}
 */
function getActiveOpenActions() {
  const doc = openProfilesDoc || builtinOpenProfilesDoc();
  const section = doc.open || {};
  const profiles = Array.isArray(section.profiles) ? section.profiles : [];
  const activeId = String(section.active_id || "");
  const active = profiles.find((p) => p.id === activeId) || profiles[0];
  const actions = active && Array.isArray(active.actions) ? active.actions : OPEN_QUESTION_ACTIONS;
  return actions.length ? actions : OPEN_QUESTION_ACTIONS;
}

/**
 * Actions for the active Team Challenge profile.
 * @returns {Array<{id: string, label: string, amount: number, lookfor_key?: string}>}
 */
function getActiveChallengeActions() {
  const doc = openProfilesDoc || builtinOpenProfilesDoc();
  const section = doc.challenge || {};
  const profiles = Array.isArray(section.profiles) ? section.profiles : [];
  const activeId = String(section.active_id || "");
  const active = profiles.find((p) => p.id === activeId) || profiles[0];
  const actions = active && Array.isArray(active.actions) ? active.actions : TEAM_CHALLENGE_ACTIONS;
  return actions.length ? actions : TEAM_CHALLENGE_ACTIONS;
}

/**
 * Matrix actions for the current round kind.
 * @returns {Array<{id: string, label: string, amount: number, lookfor_key?: string}>}
 */
function getActiveMatrixActions() {
  return isChallengeRound() ? getActiveChallengeActions() : getActiveOpenActions();
}

/**
 * Load offering Open Question profiles (once per page; refreshable).
 * @param {{force?: boolean}} [opts]
 * @returns {Promise<void>}
 */
async function ensureOpenProfilesLoaded(opts = {}) {
  if (!opts.force && openProfilesDoc) return;
  if (!opts.force && openProfilesLoadPromise) {
    await openProfilesLoadPromise;
    return;
  }
  openProfilesLoadPromise = (async () => {
    try {
      const data = await api(`/api/classes/${classId}/ap-round-profiles`);
      if (data && data.document && data.document.open) {
        openProfilesDoc = data.document;
        if (!openProfilesDoc.challenge) {
          openProfilesDoc.challenge = builtinOpenProfilesDoc().challenge;
        }
      } else {
        openProfilesDoc = builtinOpenProfilesDoc();
      }
    } catch (_err) {
      openProfilesDoc = builtinOpenProfilesDoc();
    } finally {
      openProfilesLoadPromise = null;
    }
  })();
  await openProfilesLoadPromise;
}

/**
 * Show/hide and populate the Scoring profile dropdown for Open Question.
 */
function renderOpenProfileBar() {
  const bar = $("ap-oq-profile-bar");
  const select = $("ap-oq-profile-select");
  if (!bar || !select) return;
  const show = isProfileMatrixRound() && !isBreakRound();
  bar.hidden = !show;
  if (!show) return;
  const doc = openProfilesDoc || builtinOpenProfilesDoc();
  const section = isChallengeRound() ? doc.challenge || {} : doc.open || {};
  const profiles = Array.isArray(section.profiles) ? section.profiles : [];
  const activeId = String(section.active_id || profiles[0]?.id || "default");
  select.innerHTML = profiles
    .map(
      (profile) =>
        `<option value="${escapeHtml(profile.id)}"${profile.id === activeId ? " selected" : ""}>${escapeHtml(profile.name)}</option>`
    )
    .join("");
}

/**
 * Build a student × action scoring matrix for Open Question.
 * @param {any[]} rows
 * @returns {string}
 */
function openActionMatrixHtml(rows) {
  const actions = getActiveMatrixActions();
  if (!actions.length) {
    return `<p class="hint compact">No actions in this profile. <a href="/staff/class/${classId}?tab=profiles" target="_blank" rel="noopener">Edit Profiles</a></p>`;
  }
  const head = actions
    .map(
      (action) =>
        `<th scope="col" class="ap-oq-col" title="+${escapeHtml(String(action.amount))}">
          <span class="ap-oq-col-label">${stackedSlashLabel(action.label)}</span>
          <span class="ap-oq-col-pts">+${escapeHtml(String(action.amount))}</span>
        </th>`
    )
    .join("");
  const body = rows
    .map((row) => {
      const late = sessionLateIds.has(row.id) || Boolean(row.late);
      const cells = actions
        .map(
          (action) =>
            `<td><button type="button" class="ap-oq-cell" data-kind="student" data-id="${row.id}" data-amount="${action.amount}" data-label="${escapeHtml(action.label)}" data-lookfor="${escapeHtml(action.lookfor_key || action.id || "")}" title="${escapeHtml(action.label)} (+${action.amount})">+${escapeHtml(String(action.amount))}</button></td>`
        )
        .join("");
      return `<tr>
        <th scope="row" class="ap-oq-who">
          <span class="ap-oq-name">${nameWithMood(displayName(row), row.mood)}${late ? ' <span class="ap-late-tag">L</span>' : ""}</span>
          <span class="ap-oq-pts">${escapeHtml(formatPoints(row.session_points || 0))}</span>
        </th>
        ${cells}
      </tr>`;
    })
    .join("");
  return `<div class="ap-oq-matrix-wrap">
    <table class="ap-oq-matrix">
      <thead><tr><th scope="col" class="ap-oq-corner">Student</th>${head}</tr></thead>
      <tbody>${body}</tbody>
    </table>
  </div>`;
}

/**
 * Dense individual scoring list (Class / ungamified).
 */
function renderScoreList() {
  const box = $("ap-score-list");
  if (!box) return;
  renderOpenProfileBar();
  const teams = overlayState.teams || [];
  const members = teams.flatMap((t) => t.members || []);
  const rows = sortStudents(members.length ? members : overlayState.students || [], nameSort);
  if (isProfileMatrixRound()) {
    box.innerHTML = openActionMatrixHtml(rows);
  } else {
    box.innerHTML = rows
      .map((row) => {
        const late = sessionLateIds.has(row.id) || Boolean(row.late);
        return `<div class="ap-score-row">
          <span class="ap-score-who">${nameWithMood(displayName(row), row.mood)}${late ? ' <span class="ap-late-tag">L</span>' : ""}</span>
          <span class="ap-score-pts">${escapeHtml(formatPoints(row.session_points || 0))}</span>
          <span class="pm">${studentButtons(row.id)}</span>
        </div>`;
      })
      .join("");
  }
  updateStepSummaries();
  paintResultsStrip();
}

/**
 * +/- buttons for team scoring.
 * @param {number} teamId
 */
function teamControls(teamId) {
  if (pendingTeam && pendingTeam.id === teamId) {
    const amount = pendingTeam.amount;
    const choices = TEAM_RULES.map(
      (rule) =>
        `<button type="button" class="ap-score-chip rule-pick-btn" data-kind="team" data-id="${teamId}" data-amount="${amount}" data-rule="${rule.id}">${escapeHtml(rule.label)}</button>`
    ).join("");
    return `<div class="rule-pick">
      <p class="rule-pick-label">Apply +${amount} as</p>
      <div class="rule-pick-actions">
        ${choices}
        <button type="button" class="secondary rule-pick-cancel" data-cancel-rule="1">Cancel</button>
      </div>
    </div>`;
  }
  return `<div class="pm">${TEAM_AMOUNTS.map(
    (n) =>
      `<button type="button" class="ap-score-chip team-amt" data-team-amt="1" data-id="${teamId}" data-amount="${n}">+${n}</button>`
  ).join("")}<button type="button" class="ap-score-chip" data-kind="team" data-id="${teamId}" data-amount="-5" data-rule="team_only">−5</button></div>`;
}

/**
 * Paint dense team live scoring.
 * @param {any} state
 */
function renderLiveTeams(state) {
  overlayState = state;
  const meta = $("ap-live-meta");
  if (meta) {
    meta.textContent = "Note: Team points not passed in gradebook";
  }
  renderOpenProfileBar();
  const game = state.game || {};
  const stamp = JSON.stringify({
    pending: pendingTeam,
    round: game.round,
    open: isProfileMatrixRound(),
    profile: isChallengeRound()
      ? openProfilesDoc?.challenge?.active_id || ""
      : openProfilesDoc?.open?.active_id || "",
    activeTeam: $("ap-score-team-tabs")?.dataset.activeTeam || "",
    teams: (state.teams || []).map((t) => [
      t.id,
      t.score,
      t.members?.map((m) => [m.id, m.session_points]),
    ]),
  });
  if (stamp === liveStamp) return;
  liveStamp = stamp;
  const tabs = $("ap-score-team-tabs");
  const rootEl = $("ap-live-teams");
  if (!rootEl) return;
  const teams = state.teams || [];
  if (isBreakRound()) {
    if (tabs) {
      tabs.hidden = true;
      tabs.innerHTML = "";
    }
    rootEl.innerHTML = "";
    updateStepSummaries();
    return;
  }
  if (tabs) {
    tabs.hidden = teams.length < 2;
    if (!tabs.dataset.activeTeam && teams[0]) {
      tabs.dataset.activeTeam = String(teams[0].id);
    }
    const activeId = Number(tabs.dataset.activeTeam || teams[0]?.id || 0);
    tabs.innerHTML = teams
      .map((team) => {
        const on = Number(team.id) === activeId;
        return `<button type="button" class="ap-score-team-tab${on ? " is-on" : ""}" data-team-tab="${team.id}" style="--team:${escapeHtml(team.color)}">${escapeHtml(team.name)}</button>`;
      })
      .join("");
  }
  const activeId = Number(tabs?.dataset.activeTeam || teams[0]?.id || 0);
  const visible = teams.filter((t) => Number(t.id) === activeId);
  const paintTeams = visible.length ? visible : teams;
  rootEl.innerHTML = paintTeams
    .map((team) => {
      const members = sortStudents(team.members || [], nameSort);
      const playerBlocks = isProfileMatrixRound()
        ? openActionMatrixHtml(members)
        : members
            .map((s) => {
              const late = sessionLateIds.has(s.id) || Boolean(s.late);
              return `<div class="ap-live-player">
            <div class="ap-live-row">
              <span class="who">${nameWithMood(displayName(s), s.mood)}${late ? ' <span class="ap-late-tag">L</span>' : ""}</span>
              <span class="now">${escapeHtml(formatPoints(s.session_points || 0))}</span>
            </div>
            <div class="pm">${studentButtons(s.id)}</div>
          </div>`;
            })
            .join("");
      return `<section class="ap-live-team" style="--team:${escapeHtml(team.color)}">
        <div class="ap-live-row team-head">
          <span class="who">${escapeHtml(team.name)}</span>
          <span class="now">${escapeHtml(formatPoints(team.score))}</span>
        </div>
        ${isChallengeRound() ? "" : teamControls(team.id)}
        ${playerBlocks}
      </section>`;
    })
    .join("");
  updateStepSummaries();
}

/**
 * Update round countdown in the live overlay.
 */
function paintLiveClock() {
  const clock = $("ap-round-clock");
  if (clock) clock.textContent = formatCountdown(remainingUntilMs(roundEndsAtMs));
  paintSessionClock();
}

setInterval(paintLiveClock, 1000);

/**
 * POST a score mutation (supports Open Question ``label``).
 * @param {HTMLElement} btn
 */
async function postScoreFromButton(btn) {
  const payload = {
    kind: btn.dataset.kind,
    id: Number(btn.dataset.id),
    amount: Number(btn.dataset.amount),
  };
  if (btn.dataset.rule) payload.team_rule = btn.dataset.rule;
  if (btn.dataset.label) payload.label = btn.dataset.label;
  if (isChallengeRound() && btn.dataset.lookfor) {
    payload.lookfor_id = btn.dataset.lookfor;
  }
  overlayState = await api(`/api/classes/${classId}/game/score`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
  adoptGamePointsVer(overlayState?.game);
  spawnScorePop(btn.dataset.popName || (payload.kind === "team" ? "Team" : "Student"));
  const nextPoints = { ...sessionGamePoints };
  for (const student of overlayState.students || []) {
    if (student.id == null) continue;
    const pts = Number(student.session_points ?? student.points ?? student.game_points);
    if (Number.isFinite(pts)) nextPoints[String(student.id)] = pts;
  }
  sessionGamePoints = nextPoints;
  pendingTeam = null;
  liveStamp = "";
  openLiveScoring(overlayState, { stayOnScore: true });
}

$("ap-att-list")?.addEventListener("click", async (event) => {
  const btn = event.target.closest("button.ap-att-plus[data-kind]");
  if (!btn) return;
  try {
    await postScoreFromButton(btn);
    renderAttendanceList();
  } catch (err) {
    showError("#ap-overlay-error", err);
  }
});

$("ap-live-teams")?.addEventListener("click", async (event) => {
  const cancel = event.target.closest("[data-cancel-rule]");
  if (cancel) {
    pendingTeam = null;
    liveStamp = "";
    renderLiveTeams(overlayState);
    return;
  }
  const amtBtn = event.target.closest("[data-team-amt]");
  if (amtBtn) {
    pendingTeam = { id: Number(amtBtn.dataset.id), amount: Number(amtBtn.dataset.amount) };
    liveStamp = "";
    renderLiveTeams(overlayState);
    return;
  }
  const btn = event.target.closest("button[data-kind]");
  if (!btn) return;
  try {
    await postScoreFromButton(btn);
  } catch (err) {
    showError("#ap-overlay-error", err);
  }
});

$("ap-score-list")?.addEventListener("click", async (event) => {
  const btn = event.target.closest("[data-kind]");
  if (!btn) return;
  try {
    await postScoreFromButton(btn);
  } catch (err) {
    showError("#ap-overlay-error", err);
  }
});

$("ap-oq-profile-select")?.addEventListener("change", async (event) => {
  const select = event.target;
  if (!(select instanceof HTMLSelectElement)) return;
  const nextId = select.value;
  const doc = openProfilesDoc || builtinOpenProfilesDoc();
  if (isChallengeRound()) {
    if (!doc.challenge) return;
    doc.challenge.active_id = nextId;
  } else {
    if (!doc.open) return;
    doc.open.active_id = nextId;
  }
  openProfilesDoc = doc;
  try {
    const saved = await api(`/api/classes/${classId}/ap-round-profiles`, {
      method: "PUT",
      body: JSON.stringify({ document: doc }),
    });
    if (saved?.document) openProfilesDoc = saved.document;
  } catch (err) {
    showError("#ap-overlay-error", err);
  }
  liveStamp = "";
  if (overlayState) {
    await openLiveScoring(overlayState, { stayOnScore: true });
  }
});

async function endGame() {
  const meeting = sessionIso();
  const baseBody = meeting ? { meeting_date: meeting } : {};
  const postEnd = async (extra = {}) => {
    await api(`/api/classes/${classId}/game/end`, {
      method: "POST",
      body: JSON.stringify({ ...baseBody, ...extra }),
    });
  };
  try {
    await postEnd(
      pendingReplaceSaved ? { replace_saved: true } : {}
    );
  } catch (err) {
    const needsReplace = Boolean(err && err.needsConfirm);
    if (needsReplace && (await confirmReplaceSaved())) {
      try {
        await postEnd({ replace_saved: true });
      } catch (retryErr) {
        showError("#ap-overlay-error", friendlyFetchError(retryErr));
        return;
      }
    } else {
      showError("#ap-overlay-error", friendlyFetchError(err));
      return;
    }
  }
  resetGamePointsVer();
  stopLiveSessionPolling();
  liveSessionId = 0;
  liveRunKey = "";
  if (root) root.dataset.liveRunKey = "";
  sessionPresentIds = new Set();
  sessionLateIds = new Set();
  closeOverlay();
  location.href = `/staff/class/${classId}?tab=ap&view=participation`;
}

$("ap-score-team-tabs")?.addEventListener("click", (event) => {
  const btn = event.target.closest("[data-team-tab]");
  if (!btn) return;
  const tabs = $("ap-score-team-tabs");
  if (tabs) tabs.dataset.activeTeam = String(btn.getAttribute("data-team-tab") || "");
  liveStamp = "";
  if (overlayState) renderLiveTeams(overlayState);
});

$("ap-score-end")?.addEventListener("click", endGame);

/**
 * Paint rename fields and leave a stuck names step without opening the modal.
 * When teams already exist, the same Done write (go_live false) advances
 * the game to rounds. Rename still opens only from the Rename control.
 * @param {any} state
 * @returns {Promise<void>}
 */
async function quietAdvanceNamesResume(state) {
  renderNamesPanel();
  const dialog = teamsRenameDialog();
  if (dialog?.open) dialog.close();
  const named = (state?.teams || []).filter((team) => team && team.name !== "Class");
  if (named.length < 2) return;
  try {
    await saveTeamNamesFromPop();
  } catch (_) {
    /* Stay on names. The dialog stays closed until Rename is clicked. */
  }
}

/**
 * Resume an in-progress live class when returning to tab=live with a session id.
 * Fresh Run Live Class (`?run=1`) stays on Set Class until the teacher
 * presses Start. A leftover ended session must not open the overlay.
 * Uses the open game's meeting_date; does not re-begin with “today” and discard
 * a picker-chosen setup column.
 * @returns {Promise<boolean>}
 */
async function resumeLiveClassIfNeeded() {
  if (wantsFreshSetClass()) return false;
  liveSessionId = readLiveSessionId() || liveSessionId;
  if (!liveSessionId) return false;
  try {
    await loadContext();
    let state = null;
    try {
      state = await api(`/api/classes/${classId}/game`);
    } catch (_) {
      state = null;
    }
    const status = String(state?.game?.status || "");
    let teacher = teacherState;
    try {
      const payload = await api(`/api/live-sessions/${liveSessionId}/teacher-state`);
      if (payload?.teacher_state) {
        teacher = payload.teacher_state;
        adoptTeacherState(teacher);
      }
    } catch (_) {
      /* keep local defaults */
    }
    if (!classSetIsComplete(status, teacher)) return false;
    const openStatuses = new Set(["attendance", "teams", "names", "rounds", "live"]);
    overlayState = state || overlayState;
    const meeting =
      state?.session?.meeting_date || defaultSchoolDay(logContext) || todayISO();
    syncOverlayPickers(logContext, meeting);
    const meetingInput = $("ap-meeting-date");
    if (meetingInput) meetingInput.value = meeting;
    exitSetClassPhase();
    paintTeacherShell();
    if (status === "live" && state?.game) {
      openLiveScoring(overlayState);
      ensureLiveSessionOverlay();
    } else if (state?.game && openStatuses.has(status)) {
      renderAttendanceList();
      if (status === "teams" || status === "names") {
        const nAssigned = (state.teams || []).filter((team) => team.name !== "Class").length;
        if (nAssigned >= 2) setNTeams(nAssigned);
        else selectTrackMode("team");
        renderTeamsPanel();
        if (status === "names") {
          await quietAdvanceNamesResume(state);
        }
      }
    } else {
      renderAttendanceList();
    }
    await ensureLiveSessionMinted();
    startLiveSessionPolling();
    staffStateNeedsFull = true;
    await pollLiveSessionAttendees({ full: true, force: true });
    await loadSavedLiveLesson(
      teacherState.live_module || "M1",
      teacherState.live_slot || "C1"
    );
    paintTeacherShell();
    paintQuestionArtifact();
    await ensureC1MediaSeeded();
    return true;
  } catch (_) {
    return false;
  }
}

/**
 * Log Participation shortcut (skip Mark Attendance when possible).
 */
export async function openLogParticipation() {
  hideError("#error");
  hideError("#ap-overlay-error");
  try {
    liveSessionId = readLiveSessionId() || liveSessionId;
    await loadContext();
    const meeting = defaultSchoolDay(logContext);
    syncOverlayPickers(logContext, meeting);
    const meetingInput = $("ap-meeting-date");
    if (meetingInput) meetingInput.value = meeting;
    overlayState = await api(`/api/classes/${classId}/begin`, {
      method: "POST",
      body: JSON.stringify({ meeting_date: meeting }),
    });
    resetGamePointsVer();
    adoptGamePointsVer(overlayState?.game);
    if (overlayState.game?.status === "live") {
      openLiveScoring(overlayState);
      if (liveSessionId) {
        ensureLiveSessionOverlay();
        startLiveSessionPolling();
      }
      return;
    }
    await ensureMeetingDate(meeting);
    syncOverlayPickers(logContext, meeting);
    const go = async () => {
      showPanel("gamify");
    };
    await withValidatedDate(sessionIso(), go);
  } catch (err) {
    showError("#ap-overlay-error", err);
  }
}

document.querySelectorAll("[data-track-nav='prev']").forEach((btn) => {
  btn.addEventListener("click", () => {
    if (btn.hasAttribute("disabled") || isScoringLive()) return;
    const current = btn.closest(".ap-panel")?.getAttribute("data-step");
    const back = {
      gamify: "att",
      teams: "att",
      names: "teams",
      rounds: trackMode === "team" ? "names" : "att",
    };
    const target = back[current || ""];
    if (target) showPanel(target);
  });
});

/**
 * Click an existing next-control so Advance does not add a new channel.
 * @param {string} id
 */
function clickExistingNext(id) {
  const btn = $(id);
  if (btn instanceof HTMLButtonElement && !btn.disabled) btn.click();
}

$("live-advance")?.addEventListener("click", () => {
  if (currentStep === "validate") {
    clickExistingNext("ap-validate-apply");
    return;
  }
  if (currentStep === "att" || currentStep === "gamify") {
    clickExistingNext("ap-gamify-next");
    return;
  }
  if (currentStep === "teams") {
    clickExistingNext("ap-teams-next");
    return;
  }
  if (currentStep === "names") {
    clickExistingNext("ap-start-game");
    return;
  }
  if (currentStep === "rounds") {
    clickExistingNext("ap-rounds-start");
  }
});

$("live-start")?.addEventListener("click", () => {
  if (currentStep === "names") {
    clickExistingNext("ap-start-game");
    return;
  }
  clickExistingNext("ap-rounds-start");
});

/**
 * POST a thin LiveTeacherState patch. Prev/Next only send ``advance``.
 * Stage pills are display-only and never write state.
 * @param {Record<string, unknown>} body
 * @param {{silent?: boolean}} [opts]
 */
/**
 * True when a teacher-state write changes the page, pack, or question set.
 * Hide Absent and other chrome toggles stay on the light poll path.
 * @param {Record<string, unknown>} body
 * @returns {boolean}
 */
function teacherStateNeedsQuestionRefresh(body) {
  if (!body || typeof body !== "object") return false;
  return Boolean(
    body.advance ||
      body.stage ||
      body.page_number ||
      body.live_slot ||
      body.live_module ||
      body.round ||
      body.round_flags ||
      body.meet_action
  );
}

async function patchTeacherState(body, opts = {}) {
  const sessionId = liveSessionId || readLiveSessionId();
  if (!sessionId) {
    adoptTeacherState(
      body.advance
        ? {
            ...teacherState,
            stage: TEACHER_STAGES[
              Math.max(
                0,
                Math.min(
                  TEACHER_STAGES.length - 1,
                  TEACHER_STAGES.indexOf(teacherState.stage) +
                    (body.advance === "next" ? 1 : -1)
                )
              )
            ],
          }
        : { ...teacherState, ...body }
    );
    return teacherState;
  }
  if (teacherPatchIsSurfaceToggle(body) && teacherStateInFlight) {
    surfaceTogglePending = body;
    return teacherState;
  }
  if (teacherStateInFlight && opts.silent) return teacherState;
  if (teacherStateInFlight && opts.flip) {
    throw new Error("page flip already in flight");
  }
  // A flip keeps the last calm page until ACK. Other patches still paint locally.
  if (!body.assign && !opts.flip) {
    adoptTeacherState(optimisticTeacherState(body));
    renderAttendanceList();
  }
  teacherStateInFlight = true;
  try {
    const res = await api(`/api/live-sessions/${sessionId}/teacher-state`, {
      method: "POST",
      body: JSON.stringify(body),
    });
    if (
      res?.teacher_state &&
      shouldApplyLiveSnapshot(
        res.teacher_state,
        Number(teacherState.state_seq) || lastGoodStateSeq
      )
    ) {
      adoptTeacherState(res.teacher_state);
    }
    if (res?.game) {
      overlayState = res.game;
      applySessionTimerUi(overlayState);
      renderAttendanceList();
    }
    if (teacherStateNeedsQuestionRefresh(body)) {
      scheduleQuietTeacherPoll();
    }
    return teacherState;
  } catch (err) {
    if (!opts.silent && !opts.flip) {
      showError(opts.errorSelector || "#ap-overlay-error", err);
    }
    if (opts.flip) throw err;
    return teacherState;
  } finally {
    teacherStateInFlight = false;
    if (surfaceTogglePending) {
      const queued = surfaceTogglePending;
      surfaceTogglePending = null;
      void patchTeacherState(queued, opts);
    }
  }
}

/**
 * True when the patch only shows or hides a student surface.
 * Repeated taps collapse onto the latest body.
 * @param {Record<string, unknown>} body
 * @returns {boolean}
 */
function teacherPatchIsSurfaceToggle(body) {
  if (!body || typeof body !== "object") return false;
  const keys = Object.keys(body);
  return keys.length === 1 && keys[0] === "student_view";
}

/** Latest surface toggle waiting for the in-flight teacher-state write. */
let surfaceTogglePending = null;

/**
 * Paint the header Eyes up toggle from ``teacherState.eyes_up`` (MCK-26).
 */
function paintEyesUpToggle() {
  const btn = $("live-eyes-up");
  if (!(btn instanceof HTMLButtonElement)) return;
  const on = Boolean(teacherState.eyes_up);
  const hasSession = Boolean(liveSessionId || readLiveSessionId());
  btn.setAttribute("aria-pressed", on ? "true" : "false");
  btn.classList.toggle("is-on", on);
  btn.textContent = on ? EYES_UP_RESUME_LABEL : EYES_UP_LABEL;
  btn.title = on ? EYES_UP_ON_TITLE : EYES_UP_OFF_TITLE;
  btn.disabled = eyesUpBusy || !hasSession;
}

/**
 * Flip Eyes up for the whole session. Only the server reply (or a newer
 * poll) changes the painted state, so a failed write never shows a pause
 * the students do not have.
 * @returns {Promise<void>}
 */
async function toggleEyesUp() {
  const sessionId = liveSessionId || readLiveSessionId();
  if (!sessionId || eyesUpBusy) return;
  const want = !Boolean(teacherState.eyes_up);
  eyesUpBusy = true;
  paintEyesUpToggle();
  try {
    const res = await api(`/api/live-sessions/${sessionId}/teacher-state`, {
      method: "POST",
      body: JSON.stringify({ eyes_up: want }),
    });
    if (res?.ended) {
      // Release after End/Quit: the server cleared it (or the row is gone).
      teacherState.eyes_up = false;
    } else if (
      res?.teacher_state &&
      shouldApplyLiveSnapshot(
        res.teacher_state,
        Number(teacherState.state_seq) || lastGoodStateSeq
      )
    ) {
      adoptTeacherState(res.teacher_state);
    }
  } catch (err) {
    if (!want && String(err?.message || "") === "Session not found") {
      // MCK-159: Release after Quit (row gone) is a 404; nobody is paused.
      teacherState.eyes_up = false;
    } else {
      showError("#ap-overlay-error", err);
    }
  } finally {
    eyesUpBusy = false;
    paintEyesUpToggle();
  }
}

$("live-eyes-up")?.addEventListener("click", () => {
  void toggleEyesUp();
});
paintEyesUpToggle();
// MCK-199: teacher-only Student view (client-side mask for screen sharing).
studentView = mountStudentView({
  button: $("live-student-view"),
  roster: () => lastClassListFull,
  classId,
  onChange: () => {
    syncQuietStripSuppressed();
    paintGroupResultsInPlace(true);
    paintLiveQuestionCards();
  },
});

$("mc-reveal-btn")?.addEventListener("click", () => {
  patchMcReveal(true);
});
$("mc-hide-reveal-btn")?.addEventListener("click", () => {
  patchMcReveal(false);
});
$("teams-spark-reveal")?.addEventListener("click", () => {
  if (lastTeamsSpark && typeof lastTeamsSpark === "object") {
    lastTeamsSpark = { ...lastTeamsSpark, reveal: true };
  }
  patchMcReveal(true);
  paintTeamsSparkCard(lastTeamsSpark);
});

$("live-stage-prev")?.addEventListener("click", () => {
  advanceLivePage(-1);
});
$("live-stage-next")?.addEventListener("click", async () => {
  if (setupPhase) {
    if (!(await confirmReplaceSaved())) return;
    applyValidateDateChoice().catch((err) => showError("#ap-overlay-error", err));
    return;
  }
  advanceLivePage(1);
});
$("live-add-page")?.addEventListener("click", () => {
  addLiveLessonPage().catch((err) => showError("#ap-overlay-error", err));
});
$("live-delete-page")?.addEventListener("click", () => {
  deleteLiveLessonPage().catch((err) => showError("#ap-overlay-error", err));
});
document.querySelectorAll('input[name="live-add-page-kind"]').forEach((radio) => {
  radio.addEventListener("change", () => syncAddLivePageKindFields());
});
$("live-add-page-form")?.addEventListener("submit", (event) => {
  event.preventDefault();
  const input = $("live-add-page-name");
  const err = $("live-add-page-error");
  const selected = document.querySelector('input[name="live-add-page-kind"]:checked');
  const kind = selected instanceof HTMLInputElement ? selected.value : "blank";
  const title = input instanceof HTMLInputElement ? input.value : "";
  submitAddLiveLessonPage(title, kind)
    .then(() => closeAddLivePageDialog())
    .catch((error) => {
      if (err instanceof HTMLElement) {
        err.hidden = false;
        err.textContent = String(error?.message || error);
      } else {
        showError("#ap-overlay-error", error);
      }
    });
});
document.querySelectorAll("[data-live-add-page-close]").forEach((btn) => {
  btn.addEventListener("click", () => closeAddLivePageDialog());
});
$("live-add-page-dialog")?.addEventListener("click", (event) => {
  if (event.target === event.currentTarget) closeAddLivePageDialog();
});
$("live-delete-page-confirm")?.addEventListener("click", () => {
  const err = $("live-delete-page-error");
  confirmDeleteLiveLessonPage()
    .then(() => closeDeleteLivePageDialog())
    .catch((error) => {
      if (err instanceof HTMLElement) {
        err.hidden = false;
        err.textContent = String(error?.message || error);
      } else {
        showError("#ap-overlay-error", error);
      }
    });
});
document.querySelectorAll("[data-live-delete-page-close]").forEach((btn) => {
  btn.addEventListener("click", () => closeDeleteLivePageDialog());
});
$("live-delete-page-dialog")?.addEventListener("click", (event) => {
  if (event.target === event.currentTarget) closeDeleteLivePageDialog();
});
$("meet-chain-next")?.addEventListener("click", () => {
  patchTeacherState({ meet_action: "next" });
});

document.querySelectorAll("#live-content-tabs [data-tab]").forEach((btn) => {
  btn.addEventListener("click", () => {
    const tab = btn.getAttribute("data-tab") || "media";
    const content = teacherPaneContent(tab);
    const body = {
      active_tab: tab,
      frames: { A: content },
    };
    const preset = teacherPanePreset(content);
    if (preset) body.layout_preset = preset;
    patchTeacherState(body);
    if (content === "media") ensureC1MediaSeeded();
  });
});

$("live-edit-layout")?.addEventListener("click", () => {
  const panel = $("live-layout-presets");
  const host = $("live-frames");
  const open = Boolean(panel && panel.hidden);
  if (panel) panel.hidden = !open;
  const btn = $("live-edit-layout");
  if (btn) btn.setAttribute("aria-expanded", open ? "true" : "false");
  if (host) host.classList.toggle("is-editing", open);
});

document.querySelectorAll("#live-preset-row [data-preset]").forEach((btn) => {
  btn.addEventListener("click", () => {
    const preset = btn.getAttribute("data-preset") || "media_full";
    const tab =
      preset === "questions_full"
        ? "questions"
        : preset === "canvas_full"
          ? "canvas"
          : preset === "slides_full"
            ? "slides"
            : "media";
    const content = teacherPaneContent(tab);
    const body = { active_tab: tab, frames: { A: content } };
    const nextPreset = teacherPanePreset(content);
    if (nextPreset) body.layout_preset = nextPreset;
    patchTeacherState(body);
    if (content === "media") ensureC1MediaSeeded();
  });
});

/**
 * Persist the ROUND type dropdown so the choice does not snap back.
 */
function commitRoundType() {
  const flags = readRoundFlags();
  const selected = Object.keys(flags).find((key) => flags[key]) || "minds_on";
  teacherState.round = selected;
  teacherState.round_flags = flags;
  const select = $("live-round-type");
  if (select instanceof HTMLSelectElement) select.value = selected;
  patchTeacherState({ round: selected, round_flags: flags });
}

$("live-round-type")?.addEventListener("change", () => {
  commitRoundType();
});
$("live-round-set")?.addEventListener("click", () => {
  commitRoundType();
});

/**
 * Persist Module + Live class and remount the waiting-room pack.
 * @param {string} moduleId
 * @param {string} slot
 */
/**
 * Turn network errors into a short teacher-facing message.
 * @param {unknown} err
 * @returns {Error}
 */
function friendlyFetchError(err) {
  const raw = err instanceof Error ? err.message : String(err || "");
  if (/failed to fetch/i.test(raw) || /networkerror/i.test(raw)) {
    return new Error("Could not reach the server. Check your connection and try again.");
  }
  return err instanceof Error ? err : new Error(raw || "Something went wrong");
}

async function applyLivePackChoice(moduleId, slot) {
  const module = String(moduleId || "M1").toUpperCase();
  const liveSlot = String(slot || "C1").toUpperCase();
  const priorModule = String(teacherState.live_module || "M1").toUpperCase();
  const priorSlot = String(teacherState.live_slot || "C1").toUpperCase();
  const classSelect = $("live-class-select");
  const moduleSelect = $("live-module-select");
  const packChanged = module !== priorModule || liveSlot !== priorSlot;
  if (!liveSlot.startsWith("C")) {
    await applyLivePackChoiceNow(module, liveSlot, { replaceSaved: false });
    return;
  }
  if (setupPhase || (teacherLiveControlsActive() && packChanged)) {
    try {
      await refreshSavedSlotsFromServer();
    } catch (err) {
      showError("#ap-overlay-error", friendlyFetchError(err));
      if (classSelect && setupPhase) classSelect.value = priorSlot;
      if (moduleSelect && setupPhase) moduleSelect.value = priorModule;
      return;
    }
    const conflict = savedSlotConflict(savedSlotsMap(), savedSlotsMeta, {
      mode: "live",
      module,
      slot: liveSlot,
    });
    const key = `${module}${liveSlot}`;
    if (setupPhase && conflict) {
      const ok = await confirmReplaceSaved({ mode: "live", module, slot: liveSlot });
      if (!ok) {
        if (classSelect) classSelect.value = priorSlot;
        if (moduleSelect) moduleSelect.value = priorModule;
        return;
      }
      await applyLivePackChoiceNow(module, liveSlot, { replaceSaved: true });
      return;
    }
    if (teacherLiveControlsActive() && conflict && !liveSlotSwitchConfirmed.has(key)) {
      const ok = await confirmLiveSlotSwitchPopover({
        conflict,
        prior: { module: priorModule, slot: priorSlot },
      });
      if (!ok) {
        if (classSelect) classSelect.value = priorSlot;
        if (moduleSelect) moduleSelect.value = priorModule;
        return;
      }
      liveSlotSwitchConfirmed.add(key);
      await applyLivePackChoiceNow(module, liveSlot, { replaceSaved: true });
      return;
    }
  }
  await applyLivePackChoiceNow(module, liveSlot, { replaceSaved: false });
}

/**
 * Write module/slot to teacher state and reload the pack (after any confirm).
 * @param {string} module
 * @param {string} liveSlot
 * @param {{replaceSaved?: boolean}} [opts]
 * @returns {Promise<void>}
 */
async function applyLivePackChoiceNow(module, liveSlot, opts = {}) {
  teacherState.live_module = module;
  teacherState.live_slot = liveSlot;
  textRideSlot = liveSlot === "C2" || liveSlot === "C3" ? liveSlot : "";
  textOnlyChallenge = isTextOnlyLiveSlot(liveSlot) ? liveSlot : "";
  const sessionId = liveSessionId || readLiveSessionId();
  const patchBody = { live_module: module, live_slot: liveSlot };
  if (opts.replaceSaved) patchBody.replace_saved = true;
  if (teacherState.stage === "meet" && sessionId) {
    if (liveSlot === "C1") patchBody.meet_action = "reset_a";
    try {
      await patchTeacherState(patchBody);
      await loadSavedLiveLesson(module, liveSlot);
      paintLiveSlotPicks();
    } catch (err) {
      showError("#ap-overlay-error", err);
    }
    return;
  }
  try {
    if (sessionId) {
      await patchTeacherState(patchBody);
      await postActiveMedia({ challenge: liveSlot });
    }
    await loadSavedLiveLesson(module, liveSlot);
    paintLiveLessonBadge();
    if (sessionId && liveClassSeedMedia()) await ensureC1MediaSeeded();
    else if (liveClassSeedMedia()) paintActiveMediaStatus(null);
    paintLiveSlotPicks();
  } catch (err) {
    showError("#ap-overlay-error", err);
  }
}

/**
 * Load a previously saved live-lesson file for this course and slot.
 * @param {string} moduleId
 * @param {string} slot
 * @returns {Promise<void>}
 */
async function loadSavedLiveLesson(moduleId, slot) {
  if (!classId) return;
  const module = String(moduleId || "M1").toUpperCase();
  const liveSlot = String(slot || "C1").toUpperCase();
  try {
    const payload = await api(
      `/api/staff/class/${classId}/live-lessons/${module}/${liveSlot}/deck?fresh=1`
    );
    if (payload?.live_metadata) {
      lastLiveMetadata = payload.live_metadata;
      paintStageRail();
      paintLiveQuestionCards();
      staffStateNeedsFull = true;
      paintSlidesMetadata();
    }
    if (liveSessionId || readLiveSessionId()) {
      await pollLiveSessionAttendees();
    }
  } catch (_) {
    /* keep current pack */
  }
}

/**
 * Persist the current live-lesson file under a new module/class code.
 * @returns {Promise<void>}
 */
async function saveLiveLessonAs() {
  const current = `${teacherState.live_module || "M1"}${teacherState.live_slot || "C1"}`;
  const raw = window.prompt("Save as (e.g. M2C3)", current);
  if (!raw) return;
  const payload = await api(`/api/classes/${classId}/live-lessons`, {
    method: "POST",
    body: JSON.stringify({
      code: raw,
      source_module: teacherState.live_module || "M1",
      source_slot: teacherState.live_slot || "C1",
    }),
  });
  if (payload?.module && payload?.live_class) {
    rememberSavedLiveLesson(payload.module, payload.live_class);
    applyLivePackChoice(payload.module, payload.live_class);
  }
}

/**
 * Keep Set Class dropdowns in sync after Save As.
 * @param {string} moduleId
 * @param {string} slot
 */
function rememberSavedLiveLesson(moduleId, slot) {
  const module = String(moduleId || "M1").toUpperCase();
  const liveSlot = String(slot || "C1").toUpperCase();
  const host = $("live-pack-strip");
  const map = slotsByModule();
  if (!Array.isArray(map[module])) map[module] = [];
  if (!map[module].includes(liveSlot)) map[module].push(liveSlot);
  if (host) host.setAttribute("data-slots-by-module", JSON.stringify(map));
  const moduleSelect = $("live-module-select");
  if (moduleSelect && ![...moduleSelect.options].some((opt) => opt.value === module)) {
    moduleSelect.append(new Option(module, module));
  }
}

document.querySelectorAll("#live-slot-picks [data-live-slot]").forEach((btn) => {
  btn.addEventListener("click", () => {
    const slot = btn.getAttribute("data-live-slot") || "C1";
    applyLivePackChoice(teacherState.live_module || "M1", slot);
  });
});

$("live-module-select")?.addEventListener("change", () => {
  const module = $("live-module-select")?.value || "M1";
  if (setClassKind === "office") {
    teacherState.live_slot = String(openOfficeNextMap()[module] || "O1").toUpperCase();
  }
  paintLiveClassOptions(module);
  const slot = $("live-class-select")?.value || "C1";
  if (setupPhase) refreshDeckSeedOptions();
  applyLivePackChoice(module, slot);
  paintSetClassSlides();
  void refreshSetClassSlides();
});

$("live-class-select")?.addEventListener("change", () => {
  if (setupPhase) refreshDeckSeedOptions();
  applyLivePackChoice(
    $("live-module-select")?.value || teacherState.live_module || "M1",
    $("live-class-select")?.value || "C1"
  );
  paintSetClassSlides();
  void refreshSetClassSlides();
});

$("set-class-kind-live")?.addEventListener("click", () => {
  chooseSetClassStart("live");
});
$("set-class-kind-office")?.addEventListener("click", () => {
  chooseSetClassStart("office");
});
$("set-class-start")?.addEventListener("click", async () => {
  if (!(await confirmReplaceSaved())) return;
  const reservedWin = reserveLiveSessionOverlay();
  applyValidateDateChoice({ reservedWin }).catch((err) => showError("#ap-overlay-error", err));
});
$("set-class-run-kind-test")?.addEventListener("click", () => {
  chooseSetClassStart("test");
});
syncSetClassRunKindUi();
savedSlotsMeta = readSavedSlotsMeta();
bindStaffInfoPopovers();
loadSetClassSlides().catch(() => {});

/**
 * Lifecycle status for one surface, with the projection-map fallback.
 * @param {"media"|"canvas"|"slides"} surface
 * @returns {string}
 */
function surfaceStatus(surface) {
  const item = lifecycleItemForSurface(surface);
  const fallbackActive = currentStudentView()[surface] !== "none";
  return String(item?.status || (fallbackActive ? "active" : "inactive")).toLowerCase();
}

/**
 * Team names for the Group options row (committed teams only).
 * @returns {string[]}
 */
function groupTeamNames() {
  // Wonder v1: "{Team 1 · name}, {Team 2 · name}"; skip the name when
  // it is just the default "Team N".
  return assignedRosterTeamsCommitted().map((team, index) => {
    const label = `Team ${index + 1}`;
    const name = String(team?.name || "").trim();
    return name && name !== label ? `${label} · ${name}` : label;
  });
}

/**
 * MCK-112 S3: paint "Students work" into the Whiteboard and Media
 * Publish rows (replaces the pane-head Publish mode selects). Media only
 * gets it with an artifact (Group Q); plain media and Slides get nothing.
 */
function paintGroupSetupSurfaces() {
  const teamsReady = Boolean(teacherState.groups_configured);
  const artifact = lastActiveMedia && lastActiveMedia.artifact;
  for (const surface of ["canvas", "media"]) {
    const host = document.querySelector(`[data-group-setup-host="${surface}"]`);
    const optsHost = document.querySelector(`[data-group-setup-opts-host="${surface}"]`);
    if (!(host instanceof HTMLElement)) continue;
    const key = `s:${surface}`;
    const style = groupStyleFor({ surface, artifact: surface === "media" && Boolean(artifact) });
    const status = surfaceStatus(surface);
    const mode = surfacePublishSelection(surface) === "team" ? "group" : "individual";
    const confirming = groupPublishConfirms.has(key);
    const liveSwitch = surface === "media" && Boolean(artifact) && status === "active";
    const html = confirming
      ? groupPublishConfirmHtml(key)
      : groupSetupHtml({ key, style, status, mode, teamsReady, surface, liveSwitch });
    const opts = confirming
      ? ""
      : groupSetupOptionsHtml({
          key,
          style,
          status,
          mode,
          teamsReady,
          surface,
          teamNames: groupTeamNames(),
          groupQ:
            surface === "media" && artifact && typeof artifact === "object"
              ? Boolean(heldArtifactGroupQ ?? artifact.group_q)
              : null,
        });
    const signature = `${html}\u0000${opts}`;
    if (groupSetupSurfacePainted.get(surface) !== signature) {
      groupSetupSurfacePainted.set(surface, signature);
      host.innerHTML = html;
      if (optsHost instanceof HTMLElement) {
        optsHost.innerHTML = opts;
        optsHost.hidden = !opts;
      }
    }
    const publish = document.querySelector(`[data-surface-publish="${surface}"]`);
    if (publish instanceof HTMLElement) publish.hidden = confirming;
  }
}

/**
 * Remember one surface's Students work pick on its lifecycle row.
 * Shared within Group is ``group_shared``. An active whiteboard also turns
 * the collab projection on so teammates share strokes.
 * @param {"media"|"canvas"|"slides"} surface
 * @param {"student"|"team"} picked
 * @returns {Promise<void>}
 */
async function persistSurfacePublishMode(surface, picked) {
  const viewMode = picked === "team" ? "team" : "student";
  const publishMode = viewMode === "team" ? "group_shared" : "individual";
  const item = lifecycleItemForSurface(surface);
  const id = Number(item?.id) || 0;
  groupModeIntent.set(`s:${surface}`, viewMode === "team" ? "group" : "individual");
  saveSurfaceModeIntent();
  if (!id || surface !== "canvas") {
    // MCK-112: no lifecycle row yet (or artifact media, whose row may not
    // allow group_shared). Hold the choice until Publish; writing the
    // projection map here changed students' screens early.
    paintGroupSetupSurfaces();
    return;
  }
  const index = lastLiveItems.findIndex((row) => Number(row.id) === id);
  const previous = index >= 0 ? lastLiveItems[index] : null;
  teacherSettingHold.set(`${id}:publish_mode`, publishMode);
  if (index >= 0) {
    lastLiveItems[index] = { ...lastLiveItems[index], publish_mode: publishMode };
  }
  paintStudentViewControls();
  const sessionId = liveSessionId || readLiveSessionId();
  if (!sessionId) return;
  try {
    const result = await api(
      `/api/live-sessions/${sessionId}/items/${id}/settings`,
      {
        method: "PATCH",
        body: JSON.stringify({ publish_mode: publishMode }),
      }
    );
    adoptLiveItem(result?.item);
    if (result?.teacher_state) adoptTeacherState(result.teacher_state);
  } catch (err) {
    teacherSettingHold.delete(`${id}:publish_mode`);
    if (previous && index >= 0) lastLiveItems[index] = previous;
    throw err;
  } finally {
    paintStudentViewControls();
    paintSurfacePublishing();
  }
}

/**
 * Store Individual / Group on the question before Publish.
 * @param {number} liveItemId
 * @param {string} rawMode
 * @returns {Promise<void>}
 */
async function persistQuestionMode(liveItemId, rawMode) {
  const id = Number(liveItemId) || 0;
  const sessionId = liveSessionId || readLiveSessionId();
  if (!sessionId || !id) return;
  const canonical = canonicalPublishMode(rawMode);
  const mode =
    canonical === "group_consensus" || canonical === "individual_in_group"
      ? "group_consensus"
      : canonical === "group_submit"
        ? "group_submit"
        : "individual";
  const index = lastLiveItems.findIndex((row) => Number(row.id) === id);
  const previous = index >= 0 ? lastLiveItems[index] : null;
  teacherSettingHold.set(`${id}:publish_mode`, mode);
  teacherSettingHold.set(`${id}:response_mode`, mode);
  if (index >= 0) {
    lastLiveItems[index] = {
      ...lastLiveItems[index],
      publish_mode: mode,
      response_mode: mode,
    };
  }
  try {
    const result = await api(
      `/api/live-sessions/${sessionId}/items/${id}/settings`,
      {
        method: "PATCH",
        body: JSON.stringify({ publish_mode: mode, response_mode: mode }),
      }
    );
    adoptLiveItem(result?.item);
  } catch (err) {
    teacherSettingHold.delete(`${id}:publish_mode`);
    teacherSettingHold.delete(`${id}:response_mode`);
    if (previous && index >= 0) lastLiveItems[index] = previous;
    throw err;
  }
}

/**
 * MCK-112: one delegated handler for every "Students work" control,
 * question cards and surfaces alike. Picking changes nothing for
 * students and never touches Run as Group; it only stores the choice on
 * the inactive item (or holds it client-side until Publish).
 * @param {Event} event
 */
async function onGroupSetupChange(event) {
  const target = event.target instanceof Element ? event.target : null;
  const groupQ = target?.closest("input[data-group-setup-groupq]");
  if (groupQ instanceof HTMLInputElement) {
    const artifact = (lastActiveMedia && lastActiveMedia.artifact) || {};
    try {
      await requestArtifactGroupQ({
        hot_cold_visible: Boolean(artifact.hot_cold_visible),
        group_q: groupQ.checked,
        accuracy_margin: artifact.accuracy_margin,
      });
    } catch (_err) {
      groupQ.checked = !groupQ.checked;
      showError("#ap-overlay-error", new Error(GROUP_SETUP_COPY.saveFailed));
    }
    return;
  }
  // MCK-171: Team challenge checkbox.
  const raceBox = target?.closest("input[data-group-rank-race]");
  if (raceBox instanceof HTMLInputElement) {
    const [, raceId] = String(raceBox.getAttribute("data-group-rank-race") || "").split(":");
    await persistRankRace(Number(raceId) || 0, raceBox.checked);
    return;
  }
  const radio = target?.closest("input[data-group-setup]");
  if (!(radio instanceof HTMLInputElement) || !radio.checked) return;
  const key = radio.getAttribute("data-group-setup") || "";
  const pick = radio.value === "group" ? "group" : "individual";
  // A mode change closes an open "Show teams and publish" confirm.
  settleGroupPublishConfirm(key, false);
  const previous = groupModeIntent.get(key);
  groupModeIntent.set(key, pick);
  const [scope, id] = key.split(":");
  try {
    if (scope === "s" && id === "media" && radio.closest("[data-group-setup-live]")) {
      groupModeIntent.delete(key);
      saveSurfaceModeIntent();
      await applyLiveArtifactMediaPick(pick);
    } else if (scope === "s") {
      await persistSurfacePublishMode(id, pick === "group" ? "team" : "student");
      if (id === "media" && pick !== "group") await clearArtifactGroupQ();
    } else {
      const token =
        pick === "group"
          ? radio.closest("[data-group-token]")?.getAttribute("data-group-token") || "individual"
          : "individual";
      paintLiveQuestionCards();
      await persistQuestionMode(Number(id) || 0, token);
    }
  } catch (_err) {
    if (previous) groupModeIntent.set(key, previous);
    else groupModeIntent.delete(key);
    showError("#ap-overlay-error", new Error(GROUP_SETUP_COPY.saveFailed));
  }
  if (scope === "s") paintGroupSetupSurfaces();
  else paintLiveQuestionCards();
}

/**
 * "Set up teams": move focus to the Teams setup stepper. No stage change.
 */
function focusTeamSetup() {
  const strip = $("teams-option-card");
  if (strip instanceof HTMLElement && !strip.hidden) {
    strip.scrollIntoView?.({ block: "nearest" });
  }
  const stepper = $("ap-n-teams");
  if (stepper instanceof HTMLElement) stepper.focus();
}

for (const hostId of ["live-question-list", "live-frames"]) {
  $(hostId)?.addEventListener("change", (event) => {
    void onGroupSetupChange(event);
  });
  $(hostId)?.addEventListener("click", (event) => {
    const target = event.target instanceof Element ? event.target : null;
    const teams = target?.closest("button[data-group-setup-teams]");
    if (teams instanceof HTMLButtonElement) focusTeamSetup();
  });
}

document.querySelectorAll("[data-surface-publish]").forEach((button) => {
  button.addEventListener("click", () => {
    publishSurface(button.getAttribute("data-surface-publish"))
      .catch((err) => showError("#ap-overlay-error", err));
  });
});
document.querySelectorAll("[data-surface-close]").forEach((button) => {
  button.addEventListener("click", () => {
    closeSurface(button.getAttribute("data-surface-close"))
      .catch((err) => showError("#ap-overlay-error", err));
  });
});
$("live-slides-unpublish")?.addEventListener("click", () => {
  unpublishCurrentSlide().catch((err) => showError("#ap-overlay-error", err));
});
$("set-class-slides-form")?.addEventListener("submit", (event) => {
  addSetClassSlides(event).catch((err) => showError("#ap-overlay-error", err));
});

/**
 * Re-pull a PowerPoint onto this live class.
 *
 * A different slide count opens the confirm dialog. Cancel leaves the
 * current deck and its page numbers in place.
 *
 * @param {Event} event
 * @returns {Promise<void>}
 */
async function replaceLiveSlides(event) {
  event.preventDefault();
  const error = $("live-slides-replace-error");
  const fileInput = $("live-slides-replace-file");
  const file = fileInput instanceof HTMLInputElement ? fileInput.files?.[0] : null;
  const module = String(
    (!setupPhase && teacherState.live_module) ||
      $("live-module-select")?.value ||
      teacherState.live_module ||
      "M1"
  ).toUpperCase();
  const slot = String(
    (!setupPhase && teacherState.live_slot) ||
      $("live-class-select")?.value ||
      teacherState.live_slot ||
      "C1"
  ).toUpperCase();
  if (error instanceof HTMLElement) {
    error.hidden = true;
    error.textContent = "";
  }
  if (!file) {
    if (error instanceof HTMLElement) {
      error.hidden = false;
      error.textContent = "Choose a PowerPoint.";
    }
    return;
  }
  let confirmPageLoss = false;
  const postDeck = async () => {
    /** @type {Record<string, string>} */
    const fields = { module, slot };
    if (confirmPageLoss) fields.confirm_page_loss = "1";
    return postSlideUpload(`/api/classes/${classId}/slide-deck`, file, fields);
  };
  try {
    let started;
    try {
      started = await postDeck();
    } catch (err) {
      if (!(err && err.needsPageCountConfirm) || confirmPageLoss) throw err;
      const accepted = await confirmSlideCountChange(
        err instanceof Error ? err.message : String(err || "")
      );
      if (!accepted) return;
      confirmPageLoss = true;
      started = await postDeck();
    }
    let data;
    try {
      data = await finishSlideImport(started);
    } catch (err) {
      if (!(err && err.needsPageCountConfirm) || confirmPageLoss) throw err;
      const accepted = await confirmSlideCountChange(
        err instanceof Error ? err.message : String(err || "")
      );
      if (!accepted) return;
      confirmPageLoss = true;
      data = await finishSlideImport(await postDeck());
    }
    if (data?.google_slides) lastGoogleSlides = data.google_slides;
    if (fileInput instanceof HTMLInputElement) fileInput.value = "";
    paintSlidesMetadata();
    paintGoogleSlidesChrome();
  } catch (err) {
    if (error instanceof HTMLElement) {
      error.hidden = false;
      error.textContent = err instanceof Error ? err.message : "Could not replace that deck.";
    }
  }
}

$("live-slides-replace-form")?.addEventListener("submit", (event) => {
  replaceLiveSlides(event).catch((err) => showError("#live-slides-replace-error", err));
});
$("set-class-slides-remove")?.addEventListener("click", () => {
  removeSetClassSlides().catch((err) => showError("#ap-overlay-error", err));
});
// MCK-174: Reopen board opens a two-choice popover (Last board / Fresh board).
document.querySelector('[data-surface-reopen="canvas"]')?.addEventListener("click", () => {
  const pop = $("live-reopen-pop");
  if (pop instanceof HTMLElement && !pop.hidden) {
    closeWhiteboardReopenPopover({ focus: true });
    return;
  }
  openWhiteboardReopenPopover();
});
$("live-reopen-pop")?.addEventListener("click", (event) => {
  const target = event.target instanceof Element ? event.target : null;
  const opt = target?.closest("[data-reopen-start]");
  if (!(opt instanceof HTMLElement)) return;
  const start = opt.getAttribute("data-reopen-start") === "fresh" ? "fresh" : "last";
  reopenWhiteboard(start).catch((err) => showError("#ap-overlay-error", err));
});
$("live-reopen-pop")?.addEventListener("keydown", (event) => {
  const pop = event.currentTarget;
  if (!(pop instanceof HTMLElement)) return;
  if (event.key === "Escape") {
    event.preventDefault();
    closeWhiteboardReopenPopover({ focus: true });
    return;
  }
  if (event.key !== "ArrowDown" && event.key !== "ArrowUp") return;
  const rows = [...pop.querySelectorAll("[data-reopen-start]")];
  if (!rows.length) return;
  event.preventDefault();
  const at = rows.indexOf(document.activeElement);
  const step = event.key === "ArrowDown" ? 1 : -1;
  const next = rows[(at + step + rows.length) % rows.length];
  if (next instanceof HTMLElement) next.focus();
});
document.addEventListener("pointerdown", (event) => {
  const wrap = document.querySelector('[data-surface-reopen-wrap="canvas"]');
  const target = event.target instanceof Node ? event.target : null;
  if (!(wrap instanceof HTMLElement) || (target && wrap.contains(target))) return;
  closeWhiteboardReopenPopover({ focus: false });
});

$("text-ride-freeze")?.addEventListener("click", () => {
  if (!textRideSlot) return;
  const frozen = !Boolean((teacherState.text_ride || {}).frozen);
  postActiveMedia({ frozen })
    .then(() => paintLiveSlotPicks())
    .catch((err) => showError("#ap-overlay-error", err));
});

document.querySelectorAll("#text-ride-cons [data-cons-item]").forEach((btn) => {
  btn.addEventListener("click", () => {
    if (!textRideSlot) return;
    const item = btn.getAttribute("data-cons-item") || "";
    postActiveMedia({ cons_item: `${textRideSlot}-${item}` })
      .then(() => paintLiveSlotPicks())
      .catch((err) => showError("#ap-overlay-error", err));
  });
});

/**
 * Clicks on teacher question cards (main list and minimize dock).
 *
 * @param {MouseEvent} event
 */
async function handleLiveQuestionCardClick(event) {
  const graphControl = event.target.closest("[data-mc-order], [data-mc-key]");
  if (graphControl instanceof HTMLButtonElement) {
    event.preventDefault();
    const itemKey = graphControl.getAttribute("data-mc-item") || "";
    const prev = mcGraphPref(itemKey);
    const next = graphControl.hasAttribute("data-mc-order")
      ? {
          ...prev,
          order: graphControl.getAttribute("data-mc-order") === "ranked" ? "ranked" : "default",
        }
      : { ...prev, showKey: !prev.showKey };
    mcGraphPrefs.set(itemKey, next);
    paintLiveQuestionCards();
    const graphItemId = liveItemIdFromGraphKey(itemKey);
    if (graphItemId) {
      try {
        await persistMcGraphPref(graphItemId, next);
      } catch (err) {
        mcGraphPrefs.set(itemKey, prev);
        paintLiveQuestionCards();
        showError("#ap-overlay-error", err);
      }
    }
    return;
  }
  const publish = event.target.closest("button[data-publish-live-item]");
  const minimizeStudents = event.target.closest("button[data-minimize-live-item]");
  const close = event.target.closest("button[data-close-live-item]");
  const endVoting = event.target.closest("button[data-end-voting]");
  const questionSkip = event.target.closest("button[data-question-skip]");
  const turnSkip = event.target.closest("button[data-rank-turn-skip]");
  const raceLock = event.target.closest("button[data-race-lock]");
  const raceSkip = event.target.closest("button[data-race-skip]");
  const raceToggle = event.target.closest("button[data-race-view-toggle]");
  const raceNext = event.target.closest("button[data-race-next]");
  const raceDone = event.target.closest("button[data-race-done]");
  const award = event.target.closest("button[data-award-consensus]");
  const openRelocate = event.target.closest("button[data-open-relocate-dialog]");
  const button = event.target.closest("button[data-view-responses]");
  try {
    if (openRelocate instanceof HTMLButtonElement) {
      const card = openRelocate.closest(".live-question-card");
      const itemId = String(
        card?.dataset?.questionId || openRelocate.dataset.openRelocateDialog || ""
      ).trim();
      const labelEl = card?.querySelector(".live-question-card-text");
      const label = String(labelEl?.textContent || "This question")
        .replace(/^\s*\d+\s*/, "")
        .trim();
      openRelocateDialog(itemId, label || "This question");
      return;
    }
    if (publish instanceof HTMLButtonElement) {
      await publishLifecycleItem(Number(publish.dataset.publishLiveItem) || 0);
      return;
    }
    if (minimizeStudents instanceof HTMLButtonElement) {
      await setStudentsMinimized(
        Number(minimizeStudents.dataset.minimizeLiveItem) || 0,
        minimizeStudents.getAttribute("aria-pressed") !== "true"
      );
      return;
    }
    if (close instanceof HTMLButtonElement) {
      await closeLifecycleItem(Number(close.dataset.closeLiveItem) || 0);
      return;
    }
    if (endVoting instanceof HTMLButtonElement) {
      await endLifecycleVoting(Number(endVoting.dataset.endVoting) || 0);
      return;
    }
    if (raceToggle instanceof HTMLButtonElement) {
      const itemId = Number(raceToggle.dataset.raceViewToggle) || 0;
      if (raceViewOff.has(itemId)) raceViewOff.delete(itemId);
      else raceViewOff.add(itemId);
      paintLiveQuestionCards();
      return;
    }
    if (raceNext instanceof HTMLButtonElement) {
      const itemId = Number(raceNext.dataset.raceNext) || 0;
      const results = lifecycleResultsForLiveItemId(itemId)?.race?.results;
      if (raceStepInFlight.has(itemId)) return;
      const next = raceStepFor(itemId, results) + 1;
      void postRankRaceStep(itemId, next);
      return;
    }
    // MCK-185: "Score teams" opens the pop-up (never auto-opened).
    const scoreOpen = event.target.closest("[data-rank-score-open]");
    if (scoreOpen instanceof HTMLButtonElement) {
      openRankScoreDialog(Number(scoreOpen.dataset.rankScoreOpen) || 0);
      return;
    }
    if (raceDone instanceof HTMLButtonElement) {
      // Back to question: the normal (now revealed) rank card.
      raceViewOff.add(Number(raceDone.dataset.raceDone) || 0);
      paintLiveQuestionCards();
      return;
    }
    if (raceLock instanceof HTMLButtonElement) {
      const team = String(raceLock.dataset.teamName || "");
      if (!window.confirm(raceFill(RACE_COPY.lockForConfirm, { team }))) return;
      raceLock.disabled = true;
      await lockRankRaceTeam(Number(raceLock.dataset.raceLock) || 0, Number(raceLock.dataset.teamId) || 0);
      return;
    }
    if (raceSkip instanceof HTMLButtonElement) {
      // The race view names the team, never the student (IA §2.6).
      const team = String(raceSkip.dataset.teamName || "");
      if (!window.confirm(raceFill(RACE_COPY.skipConfirm, { team }))) return;
      raceSkip.disabled = true;
      await skipRankTurn(Number(raceSkip.dataset.raceSkip) || 0, Number(raceSkip.dataset.teamId) || 0);
      return;
    }
    if (questionSkip instanceof HTMLButtonElement) {
      questionSkip.disabled = true;
      await skipQuestionForStudent(
        Number(questionSkip.dataset.questionSkip) || 0,
        Number(questionSkip.dataset.studentId) || 0
      );
      return;
    }
    if (turnSkip instanceof HTMLButtonElement) {
      // Gate LOW-1: one click passes everyone being waited on, so confirm
      // by name when that is more than one student.
      const who = String(turnSkip.dataset.skipNames || "");
      if (
        Number(turnSkip.dataset.skipCount) > 1 &&
        !window.confirm(TURNS_COPY.skipConfirm.replace("{names}", who))
      ) {
        return;
      }
      turnSkip.disabled = true;
      await skipRankTurn(Number(turnSkip.dataset.rankTurnSkip) || 0, Number(turnSkip.dataset.teamId) || 0);
      return;
    }
    if (award instanceof HTMLButtonElement) {
      await awardLifecycleTeam(
        Number(award.dataset.awardConsensus) || 0,
        Number(award.dataset.teamId) || 0
      );
      return;
    }
    if (!(button instanceof HTMLButtonElement)) return;
    const livePoints = Number(button.dataset.livePoints);
    openAwardAmount = Number.isFinite(livePoints) && livePoints !== 0 ? livePoints : 1;
    await openQuestionResponses(
      Number(button.dataset.viewResponses) || 0,
      button.dataset.questionTitle || "Responses",
      button.dataset.questionType || "poll",
      button.dataset.hasAnswerKey === "1"
    );
  } catch (err) {
    showError("#ap-overlay-error", err);
  }
}

const liveQuestionsLayout = $("live-questions-layout");
if (liveQuestionsLayout instanceof HTMLElement) {
  liveQuestionsLayout.addEventListener("click", (event) => {
    void handleLiveQuestionCardClick(event);
  });
} else {
  $("live-question-list")?.addEventListener("click", (event) => {
    void handleLiveQuestionCardClick(event);
  });
}

{
  $("live-responses-dialog")?.addEventListener("close", () => {
    syncHiddenNamesBackdrop();
  });
}

$("live-responses-dialog")?.addEventListener("click", async (event) => {
  const select = event.target.closest("button[data-response-select]");
  if (select instanceof HTMLButtonElement) {
    applyQuestionResponseSelection(select.dataset.responseSelect || "");
    return;
  }
  const commit = event.target.closest("button[data-response-commit]");
  if (!(commit instanceof HTMLButtonElement) || !openResponsePromptId) return;
  const studentIds = [
    ...document.querySelectorAll(
      "#live-responses-list [data-response-student]:checked"
    ),
  ].map((input) => Number(input.dataset.responseStudent));
  const sessionId = liveSessionId || readLiveSessionId();
  try {
    const result = await api(
      `/api/live-sessions/${sessionId}/questions/${openResponsePromptId}/responses`,
      {
        method: "POST",
        body: JSON.stringify({
          mode: "manual",
          student_ids: studentIds,
          amount: openAwardAmount,
          replace: true,
          hide_names: hideResponseNames,
        }),
      }
    );
    if (result?.game) overlayState = result.game;
    paintQuestionResponses(result?.responses || []);
    renderAttendanceList();
    const dialog = $("live-responses-dialog");
    if (dialog instanceof HTMLDialogElement && dialog.open) dialog.close();
  } catch (err) {
    showError("#ap-overlay-error", err);
  }
});

document.querySelectorAll("input[name='live-team-keep']").forEach((input) => {
  input.addEventListener("change", () => {
    if (!(input instanceof HTMLInputElement) || !input.checked) return;
    const teamPane = $("team-assign-pane");
    if (!teamPane) return;
    if (input.value === "reassign") {
      teamPane.hidden = false;
      teamPane.removeAttribute("hidden");
    } else if (teacherState.stage !== "teams") {
      teamPane.hidden = true;
    }
  });
});

document.querySelectorAll("#live-content-palette [data-content-id]").forEach((chip) => {
  chip.addEventListener("dragstart", (event) => {
    const id = chip.getAttribute("data-content-id") || "";
    event.dataTransfer?.setData("text/plain", id);
    event.dataTransfer?.setData("application/x-lloves-content-id", id);
  });
});

document.querySelectorAll("#live-frames [data-drop-frame]").forEach((slot) => {
  slot.addEventListener("dragover", (event) => {
    event.preventDefault();
  });
  slot.addEventListener("drop", (event) => {
    event.preventDefault();
    const frame = slot.getAttribute("data-drop-frame") || "";
    const contentId =
      event.dataTransfer?.getData("application/x-lloves-content-id") ||
      event.dataTransfer?.getData("text/plain") ||
      "";
    if (!frame || !contentId) return;
    const frames = { ...(teacherState.frames || {}) };
    frames[frame] = contentId;
    patchTeacherState({ frames });
  });
});

/** @type {ReturnType<typeof bindWhiteboard> | null} */
let teacherBoard = null;

/**
 * True once the teacher board is showing a calm frame. Later polls must
 * not replace that frame when all-groups fan-in is stopped.
 */
let teacherCalmFrameHeld = false;

/**
 * True when the published whiteboard is the shared group board.
 * @returns {boolean}
 */
function whiteboardCollabOn() {
  if (String(teacherState.canvas_align || "") === "team") return true;
  const item = lifecycleItemForSurface("canvas");
  return item?.status === "active" && item?.publish_mode === "group_shared";
}

/**
 * Drop other groups' strokes before the teacher shell paints.
 *
 * Group collaboration stays on the student boards. The teacher shell
 * keeps its own strokes so a shared publish still shows what was sent.
 * @param {any} view
 * @returns {any}
 */
function teacherCanvasWithoutGroupBoards(view) {
  if (!view || typeof view !== "object") return view;
  const strokes = Array.isArray(view.strokes)
    ? view.strokes.filter((stroke) => String(stroke?.owner || "teacher") === "teacher")
    : [];
  const cursors = Array.isArray(view.cursors)
    ? view.cursors.filter((row) => String(row?.owner || "") === "teacher")
    : [];
  const texts = Array.isArray(view.texts)
    ? view.texts.filter(
        (row) => String(row?.owner || "teacher") === "teacher" || Boolean(row?.mine)
      )
    : view.texts;
  return { ...view, strokes, cursors, texts };
}

/**
 * True when a teacher-only echo still has a board to show.
 * @param {any} view
 * @returns {boolean}
 */
function teacherSnapshotHasInk(view) {
  const strokes = Array.isArray(view?.strokes) ? view.strokes : [];
  const texts = Array.isArray(view?.texts) ? view.texts : [];
  return strokes.length > 0 || texts.length > 0;
}

/**
 * Match the board's collab flag to publish state without repainting.
 * Cursor posts stay available. Strokes are left on the last calm frame.
 */
function syncTeacherBoardCollab() {
  if (!teacherBoard || typeof teacherBoard.setCollab !== "function") return;
  teacherBoard.setCollab(whiteboardCollabOn());
  syncWhiteboardFormativeToggles();
}

/**
 * Show formative name toggles during group whiteboard collab and mirror server state.
 */
function syncWhiteboardFormativeToggles() {
  const host = $("live-whiteboard-formative-toggles");
  const always = $("live-whiteboard-always-names");
  const projector = $("live-whiteboard-projector-names");
  const projectorWrap = $("live-whiteboard-projector-wrap");
  if (!(host instanceof HTMLElement)) return;
  const collab = whiteboardCollabOn();
  host.hidden = !collab;
  if (projectorWrap instanceof HTMLElement) {
    projectorWrap.hidden = collab;
  }
  if (always instanceof HTMLInputElement) {
    always.checked = Boolean(teacherState.whiteboard_always_show_names);
  }
  if (projector instanceof HTMLInputElement) {
    projector.checked = Boolean(teacherState.whiteboard_projector_names);
  }
}

/**
 * Paint the session board.
 *
 * After Shared within Group, polls must not hydrate every group's
 * strokes. An empty echo must not white-wipe the last calm frame. A
 * non-empty teacher snapshot is applied once when the board is still
 * empty (reload). Local drawing holds that frame.
 * @param {any} view
 * @param {{source?: string}} [options]
 */
function paintTeacherCanvas(view, options = {}) {
  if (!teacherBoard || !view) return;
  const collab = whiteboardCollabOn();
  syncTeacherBoardCollab();
  const shell = teacherCanvasWithoutGroupBoards(view);
  if (collab) {
    if (teacherCalmFrameHeld || !teacherSnapshotHasInk(shell)) return;
    teacherBoard.importRemote(shell, { collab: true });
    teacherCalmFrameHeld = true;
    return;
  }
  teacherBoard.importRemote(shell, { collab: false });
  if (options.source === "poll" && teacherSnapshotHasInk(shell)) {
    teacherCalmFrameHeld = true;
  }
}

/** @type {ReturnType<typeof createPresenceQueue> | null} */
let teacherPresence = null;

/** Last applied sequence on the teacher board. */
let teacherBoardSince = 0;

/** Run key of the live class this staff tab is drawing in. */
const teacherBoardRun = { key: "" };

/** @type {Promise<void> | null} */
let teacherBoardRefresh = null;

/** @type {ReturnType<typeof createBoardDeltaPoll> | null} */
let teacherBoardPoll = null;

/**
 * One presence POST at a time for this teacher tab.
 * The live session id is read when the request is sent.
 * @returns {ReturnType<typeof createPresenceQueue>}
 */

/**
 * Drop queued teacher ink and load the run the server is on.
 *
 * The pending batch is not posted again. Fetch failures stay quiet.
 */
function refreshTeacherBoard() {
  if (teacherBoardRefresh) return teacherBoardRefresh;
  teacherBoardRefresh = (async () => {
    const empty = { strokes: [], texts: [], cursors: [] };
    const sessionId = liveSessionId || readLiveSessionId();
    teacherPresenceQueue().drop();
    teacherBoardSince = 0;
    teacherCalmFrameHeld = false;
    // End the open stroke before the refetch so later flushes cannot re-post it.
    if (teacherBoard && typeof teacherBoard.resetRun === "function") {
      teacherBoard.resetRun(empty);
    }
    if (!sessionId) return;
    let data = null;
    try {
      const res = await fetch(
        `/api/live-sessions/${sessionId}/board/teacher?since=0`,
        { credentials: "same-origin", headers: { Accept: "application/json" } }
      );
      data = await res.json();
    } catch (_err) {
      data = null;
    }
    // A flush that landed in the queue during the refetch is still the old run.
    teacherPresenceQueue().drop();
    const canvas = $("live-canvas-stub");
    if (!data || data.ended) {
      if (data && data.ended && teacherBoard && typeof teacherBoard.resetRun === "function") {
        teacherBoard.resetRun(empty);
      }
      if (canvas instanceof HTMLCanvasElement && !teacherBoardQuietRefresh) {
        showBoardRefreshCue(canvas);
      }
      return;
    }
    noteBoardRun(teacherBoardRun, data.run_key);
    if (teacherBoard && typeof teacherBoard.resetRun === "function") {
      if (data.snapshot && data.canvas_view) {
        teacherBoard.resetRun(data.canvas_view);
      } else {
        teacherBoard.resetRun({ strokes: [], texts: [], cursors: [] });
        if (typeof teacherBoard.applyDelta === "function") {
          teacherBoard.applyDelta({ ops: data.ops || [] });
        }
      }
    }
    teacherBoardSince = Number(data.board_seq) || 0;
    applyTeacherBoardFormative(data.formative);
    if (canvas instanceof HTMLCanvasElement && !teacherBoardQuietRefresh) {
      // A run change onto a ~g<n> key is a Fresh board mid-class, not a
      // new class (MCK-174 follow-up: stale teacher tab).
      if (!isQuestionBoardRunKey(data.run_key)) {
        showBoardRefreshCue(
          canvas,
          isFreshBoardRunKey(data.run_key) ? WB_REOPEN_COPY.toastFresh : undefined
        );
      }
    }
  })().finally(() => {
    teacherBoardRefresh = null;
  });
  return teacherBoardRefresh;
}

/**
 * Poll the teacher board so a restarted class changes ``run_key`` here
 * even when this tab is not drawing.
 */
function ensureTeacherBoardPoll() {
  if (teacherBoardPoll) return;
  teacherBoardPoll = createBoardDeltaPoll({
    isShown() {
      const canvas = $("live-canvas-stub");
      return canvas instanceof HTMLCanvasElement && !canvas.hidden;
    },
    poll() {
      const sessionId = liveSessionId || readLiveSessionId();
      if (!sessionId) return Promise.resolve({ ended: true });
      return fetch(
        `/api/live-sessions/${sessionId}/board/teacher?since=${teacherBoardSince}`,
        { credentials: "same-origin", headers: { Accept: "application/json" } }
      ).then(async (res) => {
        if (res.status === 429 || res.status === 503 || res.status >= 500) {
          return { status: res.status, busy: true };
        }
        let data = null;
        try {
          data = await res.json();
        } catch (_err) {
          data = null;
        }
        if (!res.ok) return { status: res.status, busy: res.status >= 500 };
        return { ...(data || {}), status: res.status };
      });
    },
    onDelta(data) {
      if (data && data.ended) {
        refreshTeacherBoard();
        return;
      }
      if (noteBoardRun(teacherBoardRun, data && data.run_key) === "changed") {
        refreshTeacherBoard();
        return;
      }
      if (data.snapshot && data.canvas_view && teacherBoard && typeof teacherBoard.applyDelta === "function") {
        if (typeof data.board_seq === "number" && data.board_seq >= teacherBoardSince) {
          teacherBoardSince = data.board_seq;
        }
        teacherBoard.applyDelta(data);
        applyTeacherBoardFormative(data.formative);
        return;
      }
      const fresh = opsAboveCursor(data.ops || data.ops_since, teacherBoardSince);
      teacherBoardSince = cursorAfterOps(teacherBoardSince, fresh);
      if (fresh.length && teacherBoard && typeof teacherBoard.applyDelta === "function") {
        teacherBoard.applyDelta({ ops_since: fresh });
      }
      applyTeacherBoardFormative(data.formative);
    },
  });
}

function teacherPresenceQueue() {
  if (teacherPresence) return teacherPresence;
  teacherPresence = createPresenceQueue({
    /**
     * @param {Record<string, any>} body
     * @returns {Promise<any>}
     */
    send(body) {
      const sessionId = liveSessionId || readLiveSessionId();
      if (!sessionId) return Promise.resolve(null);
      const payload = {
        ...body,
        since: teacherBoardSince,
        run_key: teacherBoardRun.key || "",
      };
      if (!payload.client_batch_id) {
        payload.client_batch_id = `b-${Date.now().toString(16)}-${Math.random().toString(16).slice(2, 10)}`;
      }
      return fetch(`/api/live-sessions/${sessionId}/canvas-presence`, {
        method: "POST",
        credentials: "same-origin",
        headers: {
          Accept: "application/json",
          "Content-Type": "application/json",
        },
        body: JSON.stringify(payload),
      }).then(async (res) => {
        let data = null;
        try {
          data = await res.json();
        } catch (_err) {
          data = null;
        }
        if (boardWriteRejected(res.status, data)) {
          await refreshTeacherBoard();
          return null;
        }
        if (!res.ok) return null;
        if (noteBoardRun(teacherBoardRun, data && data.run_key) === "changed") {
          await refreshTeacherBoard();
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
      if (data.snapshot && data.canvas_view) {
        if (typeof data.board_seq === "number" && data.board_seq >= teacherBoardSince) {
          teacherBoardSince = data.board_seq;
        }
        paintTeacherCanvas(data.canvas_view, { source: "presence" });
        return;
      }
      const fresh = opsAboveCursor(data.ops_since, teacherBoardSince);
      teacherBoardSince = cursorAfterOps(teacherBoardSince, fresh);
      if (fresh.length && teacherBoard && typeof teacherBoard.applyDelta === "function") {
        teacherBoard.applyDelta({ ops_since: fresh });
        return;
      }
      if (data.canvas_view) paintTeacherCanvas(data.canvas_view, { source: "presence" });
    },
  });
  return teacherPresence;
}

/**
 * Queue a teacher stroke batch or text label.
 *
 * Hover cursors are not posted. A cursor rides on the drawing batch.
 * One request is in flight; further points wait for the next batch.
 * @param {HTMLCanvasElement} canvas
 * @param {{x: number, y: number} | {x: number, y: number}[]} p
 * @param {{ended?: boolean, strokeId?: string, text?: {id: string, text: string}, cursorOnly?: boolean}} [extra]
 */
function postTeacherCanvas(canvas, p, extra = {}) {
  const sessionId = liveSessionId || readLiveSessionId();
  if (!sessionId) return;
  const collab = whiteboardCollabOn();
  const align = String(teacherState.canvas_align || "student");
  const text = extra.text;
  if (extra.cursorOnly) return;
  if (text) {
    teacherPresenceQueue().push({
      text_id: text.id,
      text: text.text,
      x: text.x,
      y: text.y,
    });
    return;
  }
  if (!collab && align === "student") return;
  const samples = Array.isArray(p) ? p : [p];
  const points = [];
  for (const sample of samples) {
    const norm = normalizeBoardPoint(canvas, sample);
    if (norm) points.push([norm.x, norm.y]);
  }
  if (!points.length) return;
  const tail = points[points.length - 1];
  teacherPresenceQueue().push({
    x: tail[0],
    y: tail[1],
    points,
    stroke_id: extra.strokeId || undefined,
    ended: Boolean(extra.ended),
  });
}

/**
 * Whiteboard drawing, text, and group collab (strokes + named cursors).
 */

/**
 * Push formative roster metadata from a teacher board poll.
 * @param {any} meta
 */
function applyTeacherBoardFormative(meta) {
  if (!meta || !teacherBoard || typeof teacherBoard.setFormative !== "function") return;
  teacherBoard.setFormative({
    members: meta.members || [],
    alwaysShowNames: true,
    projectorShowNames: false,
  });
  teacherBoard.refreshFormative?.();
}

function bindEphemeralCanvas() {
  const canvas = $("live-canvas-stub");
  if (!(canvas instanceof HTMLCanvasElement)) return;
  teacherBoard = bindWhiteboard(canvas, {
    undoBtn: $("live-canvas-undo"),
    redoBtn: $("live-canvas-redo"),
    eraseBtn: $("live-canvas-erase"),
    textBtn: $("live-canvas-text"),
    cursorLayer: $("live-canvas-cursors"),
    formative: {
      enabled: false,
      members: [],
      isTeacher: true,
      isPhone: false,
      alwaysShowNames: false,
      projectorShowNames: false,
    },
    owner: () => "teacher",
    onText: (label) => {
      teacherCalmFrameHeld = true;
      postTeacherCanvas(canvas, label, { text: label });
    },
    onPoints: (points, ended, strokeId) => {
      teacherCalmFrameHeld = true;
      postTeacherCanvas(canvas, points, { ended, strokeId });
    },
    onUndo: (stroke) => {
      teacherCalmFrameHeld = true;
      teacherPresenceQueue().push({
        op: "stroke_remove",
        stroke_id: stroke.id,
      });
    },
    onClear: (gone) => {
      teacherCalmFrameHeld = true;
      for (const stroke of gone || []) {
        if (!stroke || !stroke.mine || !stroke.id) continue;
        teacherPresenceQueue().push({
          op: "stroke_remove",
          stroke_id: stroke.id,
        });
      }
    },
    onRedo: (stroke) => {
      teacherCalmFrameHeld = true;
      postTeacherCanvas(canvas, stroke.points, { ended: true, strokeId: stroke.id });
    },
  });
  ensureTeacherBoardPoll();
  const alwaysNames = $("live-whiteboard-always-names");
  const projectorNames = $("live-whiteboard-projector-names");
  if (alwaysNames instanceof HTMLInputElement) {
    alwaysNames.addEventListener("change", () => {
      patchTeacherState({ whiteboard_always_show_names: alwaysNames.checked });
    });
  }
  if (projectorNames instanceof HTMLInputElement) {
    projectorNames.addEventListener("change", () => {
      patchTeacherState({ whiteboard_projector_names: projectorNames.checked });
    });
  }
  syncWhiteboardFormativeToggles();
}

selectTrackMode("individual");
setSessionTimerMinutes(3);

window.addEventListener("pageshow", (event) => {
  if (event.persisted) staffResumedAt = Date.now();
  window.setTimeout(() => {
    if (event.persisted) paintGroupResultsInPlace(true);
    refetchLiveClassSnapshotAfterNavigation();
  }, 0);
});

document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "hidden") {
    staffHiddenAt = Date.now();
    return;
  }
  if (staffHiddenAt) staffResumedAt = Date.now();
  if (sessionPollInFlight) return;
  if (pollBackoffMs > 0 || staffStaleSince) {
    void pollLiveSessionAttendees({ force: true, quiet: true });
  }
});

if (root?.dataset.apView === "live") {
  releaseInactiveLiveSession();
  mountTeamsRenameDialog();
  bindActiveMediaControls();
  bindEphemeralCanvas();
  const preferResume = Boolean(readLiveSessionId() || liveSessionId) && !wantsFreshSetClass();
  if (!preferResume) enterSetClassPhase();
  paintTeacherShell();
  paintJoinBillboard(root.dataset.liveCode || "");
  (async () => {
    const resumed = await resumeLiveClassIfNeeded();
    if (!resumed) {
      await openRunLiveClass();
    }
    if (setupPhase) return;
    const sessionId = liveSessionId || readLiveSessionId();
    if (!sessionId) return;
    try {
      const res = await api(`/api/live-sessions/${sessionId}/teacher-state`);
      if (res?.teacher_state) adoptTeacherState(res.teacher_state);
    } catch (_) {
      /* first paint uses the local default */
    }
    await ensureC1MediaSeeded();
  })().catch((err) => showError("#ap-overlay-error", err));
}

/**
 * Bounce a student or team name off the live scoreboard, then fade it.
 * @param {string} name
 */
function spawnScorePop(name) {
  const layer = document.getElementById("score-pop-layer");
  if (!(layer instanceof HTMLElement)) return;
  const label = String(name || "").trim() || "Point";
  const chip = document.createElement("p");
  chip.className = "score-pop-chip";
  chip.textContent = `+1 ${label}`;
  layer.appendChild(chip);
  window.setTimeout(() => chip.remove(), 5000);
}

if (
  liveSessionId
  && new URLSearchParams(window.location.search).get("tab") === "live"
) {
  startLiveSessionPolling();
}

/**
 * Show one inline error inside the relocate dialog.
 * @param {unknown} err
 */
function showRelocateDialogError(err) {
  const el = $("live-relocate-error");
  if (!(el instanceof HTMLElement)) return;
  el.hidden = false;
  el.textContent = err instanceof Error ? err.message : String(err || "Request failed");
}

$("live-relocate-remove")?.addEventListener("click", async (event) => {
  const btn = event.currentTarget;
  const itemId = String(pendingRelocate.itemId || "").trim();
  if (!itemId || !(btn instanceof HTMLButtonElement)) return;
  btn.disabled = true;
  try {
    await relocatePlaylistItem(itemId, { action: "remove" });
    closeRelocateDialog();
  } catch (err) {
    showRelocateDialogError(err);
  } finally {
    btn.disabled = false;
  }
});

$("live-relocate-move")?.addEventListener("click", async (event) => {
  const btn = event.currentTarget;
  const itemId = String(pendingRelocate.itemId || "").trim();
  const select = $("live-relocate-page");
  const targetPageIndex = Number(
    select instanceof HTMLSelectElement ? select.value : 0
  );
  if (!itemId || targetPageIndex <= 0 || !(btn instanceof HTMLButtonElement)) return;
  if (targetPageIndex === currentLivePageIndex() + 1) {
    closeRelocateDialog();
    return;
  }
  btn.disabled = true;
  try {
    await relocatePlaylistItem(itemId, { targetPageIndex });
    closeRelocateDialog();
  } catch (err) {
    showRelocateDialogError(err);
  } finally {
    btn.disabled = false;
  }
});

$("live-relocate-dialog")?.addEventListener("click", (event) => {
  if (
    event.target instanceof HTMLElement &&
    event.target.matches("[data-live-relocate-close]")
  ) {
    closeRelocateDialog();
  }
});

$("live-relocate-dialog")?.addEventListener("cancel", () => {
  closeRelocateDialog();
});

$("live-import-mc-btn")?.addEventListener("click", () => openLiveMcImportPicker());

/**
 * Persist staff-edited student media stem/caption to the class overlay.
 * @param {{silent?: boolean}} [opts]
 */
async function persistActiveMediaCopy(opts = {}) {
  const stemInput = $("ap-media-stem");
  const captionInput = $("ap-media-caption");
  const status = $("ap-media-copy-status");
  const stem = stemInput instanceof HTMLInputElement ? stemInput.value.trim() : "";
  const caption = captionInput instanceof HTMLInputElement ? captionInput.value.trim() : "";
  try {
    await postActiveMedia({ stem, caption });
    if (status instanceof HTMLElement) {
      status.hidden = false;
      status.textContent = opts.silent ? "Autosaved." : "Saved for students.";
    }
  } catch (err) {
    if (status instanceof HTMLElement) {
      status.hidden = false;
      status.textContent = err instanceof Error ? err.message : String(err);
    }
    throw err;
  }
}

/**
 * Save staff-edited student media stem/caption onto the live session.
 * @param {SubmitEvent} event
 */
async function saveActiveMediaCopy(event) {
  event.preventDefault();
  window.clearTimeout(mediaCopySaveTimer);
  await persistActiveMediaCopy();
}

let mediaCopySaveTimer = 0;

/**
 * Debounce stem/caption edits onto the class overlay (next open uses this).
 */
function scheduleActiveMediaCopyAutosave() {
  window.clearTimeout(mediaCopySaveTimer);
  mediaCopySaveTimer = window.setTimeout(() => {
    persistActiveMediaCopy({ silent: true }).catch((err) =>
      showError("#ap-overlay-error", err)
    );
  }, 400);
}

$("state-event-arm")?.addEventListener("click", () => {
  void armJigsawableReveal();
});
$("state-event-ask")?.addEventListener("click", () => {
  void armJigsawableAsk("share");
});
$("state-event-ask-numeric")?.addEventListener("click", () => {
  void armJigsawableAsk("numeric");
});
window.addEventListener("message", (event) => {
  if (event.origin !== window.location.origin) return;
  const data = event.data;
  if (!data || data.type !== "artifact-ready" || data.source !== "lloves-jigsawable") return;
  const preview = $("ap-media-preview");
  if (!preview || !lastActiveMedia) return;
  try {
    preview.contentWindow?.postMessage(
      staffLiveMediaState(lastActiveMedia, lastActiveMedia.params),
      window.location.origin
    );
  } catch (_) {
    /* preview may still be loading */
  }
});

$("ap-media-copy-editor")?.addEventListener("submit", (event) => {
  saveActiveMediaCopy(event).catch((err) => showError("#ap-overlay-error", err));
});
$("ap-media-stem")?.addEventListener("input", () => scheduleActiveMediaCopyAutosave());
$("ap-media-caption")?.addEventListener("input", () => scheduleActiveMediaCopyAutosave());
$("ap-media-stem")?.addEventListener("blur", () => {
  window.clearTimeout(mediaCopySaveTimer);
  persistActiveMediaCopy({ silent: true }).catch((err) =>
    showError("#ap-overlay-error", err)
  );
});
$("ap-media-caption")?.addEventListener("blur", () => {
  window.clearTimeout(mediaCopySaveTimer);
  persistActiveMediaCopy({ silent: true }).catch((err) =>
    showError("#ap-overlay-error", err)
  );
});

/**
 * Open Add New through the shared question editor.
 * The type menu comes first. A new question is written with 1 point and results shown.
 * Save to bank writes the course library, including when no pack is attached.
 */
configureVotePicker({
  classId: () => classId,
  api,
  escapeHtml,
  onBuilt: (payload) => {
    applyLiveMcImportPayload(payload);
    paintLiveQuestionCards();
    paintQuestionArtifact();
    if (!payload?.live_metadata) scheduleQuietTeacherPoll();
  },
});

configureQuestionEditor({
  classId: () => classId,
  submitAdd: async (body) => {
    const module = String(teacherState.live_module || "M1").toUpperCase();
    const slot = String(teacherState.live_slot || "C1").toUpperCase();
    if (!classId) throw new Error("Class is not loaded.");
    const payload = await api(
      `/api/staff/class/${classId}/live-lessons/${module}/${slot}/add-question`,
      {
        method: "POST",
        body: JSON.stringify({
          ...body,
          page_number: currentLivePageNumber(),
          stage: String(teacherState.stage || "round"),
          bank_kind: body.bank_kind ?? "",
        }),
      }
    );
    applyLiveMcImportPayload(payload);
    paintLiveQuestionCards();
    paintQuestionArtifact();
    if (!payload?.live_metadata) scheduleQuietTeacherPoll();
  },
});

$("live-add-question-btn")?.addEventListener("click", (event) => {
  const anchor = event.currentTarget;
  if (!(anchor instanceof HTMLElement)) return;
  showTypeMenu(anchor, (type) => {
    const currentModule = String(teacherState.live_module || "").trim().toUpperCase();
    openQuestionEditor({
      mode: "add",
      type,
      scope: /^M[0-8]$/.test(currentModule) ? currentModule : "M1",
      scopeKnown: /^M[0-8]$/.test(currentModule),
      pageNumber: currentLivePageNumber(),
    });
  });
});
