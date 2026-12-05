/**
 * Shared Add New / Edit question dialog for Run Live Class and Question banks.
 *
 * Live Add New posts through the page's submit hook. Question banks lock
 * Save to bank and either POST a new bank row or PATCH with from_editor.
 */
import { api, escapeHtml, renderLiveQuestionMath } from "/static/common.js";
import { messageForFailedSave, messageForFailedRemove } from "/static/question_editor_errors.js";

const EQ_RENDER_ERROR = "Couldn't render this equation — check the TeX.";

/** @type {{classId: () => number, submitAdd: ((body: Record<string, unknown>) => Promise<void>) | null, submitBankAdd: ((body: Record<string, unknown>) => Promise<void>) | null, onSaved: (() => void) | null, onRemoved: (() => void) | null}} */
let hooks = {
  classId: () => 0,
  submitAdd: null,
  submitBankAdd: null,
  onSaved: null,
  onRemoved: null,
};

/** @type {"add" | "edit"} */
let mode = "add";
let lockSave = false;
let scopeKnown = true;
/** True once the teacher edits the form, so Cancel can ask before discarding. */
let formTouched = false;
let scopeDirty = false;
let initialScope = "M1";
/** Live page number for the "Adds to page N" note, or 0 when unknown. */
let pageNumber = 0;
/** @type {string} */
let keptImageUrl = "";
/** @type {Record<string, unknown> | null} */
let currentQuestion = null;
/** @type {Record<string, unknown>[]} */
let navItems = [];
let navIndex = 0;
/** MCK-172: Answer order as rank row numbers (0–5), right order first. */
let rankKeyRows = [];
/** Stored poll answer mode on load so legacy ``both`` is not rewritten on save. */
let initialAnswerWith = "text";
/** MCK-551: Poll and Show Your Work can be marked for a later vote. */
let votableOn = false;
/** Loaded votable value. An edit omits the key until the teacher changes it. */
let initialVotable = false;
/** Loaded vote / win bonuses. An edit omits the keys until they change. */
let voteBonus = 0.25;
let winBonus = 0.25;
let initialVoteBonus = 0.25;
let initialWinBonus = 0.25;
let questionHasAnswers = false;

const VOTE_BONUS_COPY =
  "These add to participation. Every student who votes gets the voting bonus once. The student whose answer wins gets the winning bonus. If answers tie, each one counts as a win.";
const COPY_NOTE =
  "Students have already answered. Saving this change makes a copy, and those answers stay on the original.";

/** Points every new question is written with (the Points field is gone). */
const NEW_QUESTION_POINTS = 1;
const SHOW_YOUR_WORK_PICKER = "show_your_work";
/** MCK-618: a Show Your Work board with set points and approved feedback. */
const FORMATIVE_PICKER = "formative";
/** Points the Formative segmented control starts on. */
let formativePoints = 1;
let initialFormativePoints = 1;
const SHOW_YOUR_WORK_STUDENT_PROMPT = "Show your work on the board.";

/** Add New types, in menu order. Labels match the teacher panel. */
const TYPE_LABELS = {
  mc: "MC",
  numeric: "Numeric",
  poll: "Poll",
  show_your_work: "Show Your Work",
  formative: "Formative",
  rank: "Ranking",
};

/** Wonder-approved validation copy. */
const MSG = {
  text: "Add the question text.",
  choices: "Fill in all four choices.",
  key: "Pick the correct answer.",
  number: "Enter a number.",
  margin: "Margin must be 0 or more.",
  rank: "Fill in at least 3 options.",
  order: "Finish the answer order.",
  save: "Couldn't save. Try again.",
};

/**
 * Selected picker token, including Show Your Work.
 * @returns {string}
 */
function selectedPickerType() {
  const field = document.getElementById("live-add-q-type");
  const value = String(field instanceof HTMLInputElement ? field.value : "mc").toLowerCase();
  return value in TYPE_LABELS ? value : "mc";
}

/**
 * Store the picked type and repaint the pill and the per-type fields.
 * @param {string} type A key of ``TYPE_LABELS``.
 */
function setPickerType(type) {
  const field = document.getElementById("live-add-q-type");
  if (field instanceof HTMLInputElement) field.value = type in TYPE_LABELS ? type : "mc";
  syncTypeFields();
  paintTypePill();
}

/**
 * Paint the header pill. It is static (no caret) while editing.
 */
function paintTypePill() {
  const label = document.getElementById("live-add-q-type-label");
  if (label) label.textContent = TYPE_LABELS[selectedPickerType()];
  const pill = document.getElementById("live-add-q-type-pill");
  const caret = pill?.querySelector(".live-add-q-type-caret");
  const locked = mode === "edit";
  if (pill instanceof HTMLButtonElement) pill.disabled = locked;
  if (caret instanceof HTMLElement) caret.hidden = locked;
}

/**
 * Clear the fields that belong to one type. Text, equation and image stay.
 */
function resetTypeFields() {
  for (let index = 0; index < 4; index += 1) {
    const field = $(`live-add-q-opt-${index}`);
    if (field instanceof HTMLInputElement) field.value = "";
  }
  const first = document.querySelector('input[name="live-add-q-key"][value="0"]');
  if (first instanceof HTMLInputElement) first.checked = true;
  const answer = $("live-add-q-numeric-answer");
  if (answer instanceof HTMLInputElement) answer.value = "";
  const tolerance = $("live-add-q-tolerance");
  if (tolerance instanceof HTMLInputElement) tolerance.value = "0";
  const toleranceKind = $("live-add-q-tolerance-kind");
  if (toleranceKind instanceof HTMLSelectElement) toleranceKind.value = "absolute";
  fillRank({}, []);
  const text = $("live-add-q-text");
  if (
    text instanceof HTMLTextAreaElement &&
    text.value.trim() === SHOW_YOUR_WORK_STUDENT_PROMPT &&
    !pickerIsShowYourWork()
  ) {
    text.value = "";
  }
}

/**
 * Open the "Choose a type" menu under ``anchor``. Picking a row calls ``onPick``.
 *
 * The menu is a manual popover. It moves into the open dialog, if any, so it stays clickable.
 * Esc and a click outside close it, and focus goes back to ``anchor``.
 *
 * @param {HTMLElement} anchor Button that opened the menu.
 * @param {(type: string) => void} onPick
 */
export function showTypeMenu(anchor, onPick) {
  const menu = $("live-add-type-menu");
  if (!(menu instanceof HTMLElement) || typeof menu.showPopover !== "function") return;
  const items = [...menu.querySelectorAll("[data-add-type]")].filter(
    (item) => item instanceof HTMLElement
  );
  const close = () => {
    menu.removeEventListener("click", onClick);
    menu.removeEventListener("keydown", onKey, true);
    document.removeEventListener("pointerdown", onOutside, true);
    if (menu.matches(":popover-open")) menu.hidePopover();
    anchor.setAttribute("aria-expanded", "false");
  };
  const onClick = (event) => {
    const item = event.target instanceof Element ? event.target.closest("[data-add-type]") : null;
    if (!(item instanceof HTMLElement)) return;
    close();
    onPick(String(item.dataset.addType || "mc"));
  };
  const onKey = (event) => {
    const at = items.indexOf(document.activeElement);
    if (event.key === "Escape") {
      event.preventDefault();
      event.stopPropagation();
      close();
      anchor.focus();
    } else if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      const step = event.key === "ArrowDown" ? 1 : -1;
      items[(at + step + items.length) % items.length]?.focus();
    }
  };
  const onOutside = (event) => {
    if (event.target instanceof Node && !menu.contains(event.target) && !anchor.contains(event.target)) close();
  };
  if (menu.matches(":popover-open")) menu.hidePopover();
  // An open modal dialog makes everything outside it inert, so the menu moves in.
  const host = anchor.closest("dialog") || document.body;
  if (menu.parentElement !== host) host.appendChild(menu);
  const box = anchor.getBoundingClientRect();
  menu.style.top = `${Math.round(box.bottom + 6)}px`;
  menu.style.left = `${Math.round(Math.max(8, Math.min(box.left, window.innerWidth - 300)))}px`;
  menu.showPopover();
  anchor.setAttribute("aria-expanded", "true");
  menu.addEventListener("click", onClick);
  menu.addEventListener("keydown", onKey, true);
  document.addEventListener("pointerdown", onOutside, true);
  const current = items.find((item) => item.dataset.addType === selectedPickerType());
  (current || items[0])?.focus();
}

/**
 * True when the picker chose Show Your Work (stored as a board poll).
 * @param {string} [kind]
 * @returns {boolean}
 */
function pickerIsShowYourWork(kind = selectedPickerType()) {
  const token = String(kind).toLowerCase();
  return token === SHOW_YOUR_WORK_PICKER || token === FORMATIVE_PICKER;
}

/**
 * True when the picker chose Formative (MCK-618).
 * @param {string} [kind]
 * @returns {boolean}
 */
function pickerIsFormative(kind = selectedPickerType()) {
  return String(kind).toLowerCase() === FORMATIVE_PICKER;
}

/**
 * Show the Formative row and paint the 1-5 points control.
 * Points lock once students have answered.
 */
function paintFormativeFields() {
  const on = pickerIsFormative();
  const row = $("live-add-q-formative-fields");
  if (row instanceof HTMLElement) row.hidden = !on;
  const locked = mode === "edit" && questionHasAnswers;
  document.querySelectorAll("[data-formative-points]").forEach((button) => {
    if (!(button instanceof HTMLButtonElement)) return;
    const value = Number(button.dataset.formativePoints);
    button.setAttribute("aria-checked", value === formativePoints ? "true" : "false");
    button.disabled = locked;
  });
  const hint = $("live-add-q-points-locked");
  if (hint instanceof HTMLElement) hint.hidden = !(on && locked);
}

const $ = (id) => document.getElementById(id);

/**
 * Register the page that hosts the dialog.
 *
 * The live page supplies ``submitAdd``. The bank page supplies
 * ``submitBankAdd`` for a locked Save to bank.
 *
 * @param {Partial<typeof hooks>} next
 */
export function configureQuestionEditor(next) {
  hooks = { ...hooks, ...next };
}

/**
 * Strip wrapping dollar signs so stored TeX matches the KaTeX span helper.
 * @param {unknown} raw
 * @returns {string}
 */
function stripEquationLatex(raw) {
  return String(raw || "")
    .trim()
    .replace(/^\$+|\$+$/g, "")
    .trim();
}

/**
 * Render optional LaTeX in the equation preview.
 * @param {string} latex
 * @returns {string}
 */
function equationPreviewHtml(latex) {
  const raw = stripEquationLatex(latex);
  if (!raw) return "";
  return `<p class="live-question-equation"><span class="math-latex" data-latex="${escapeHtml(raw)}"></span></p>`;
}

/**
 * Show MC, numeric, or rank fields for the selected type.
 */
/**
 * Poll and Show Your Work are the only types that can be marked votable.
 * @param {string} [kind]
 * @returns {boolean}
 */
function pickerAllowsVotable(kind = selectedPickerType()) {
  const token = String(kind || "").toLowerCase();
  return token === "poll" || token === SHOW_YOUR_WORK_PICKER;
}

/**
 * Show the votable control, and paint Make it votable / Votable ✓.
 */
function readBonusField(id, fallback = 0.25) {
  const field = $(id);
  if (!(field instanceof HTMLInputElement)) return fallback;
  const value = Number(field.value);
  if (!Number.isFinite(value)) return fallback;
  return value;
}

function writeBonusFields() {
  const vote = $("live-add-q-vote-bonus-vote");
  const win = $("live-add-q-vote-bonus-win");
  if (vote instanceof HTMLInputElement) vote.value = String(voteBonus);
  if (win instanceof HTMLInputElement) win.value = String(winBonus);
}

function bonusesDirty() {
  return voteBonus !== initialVoteBonus || winBonus !== initialWinBonus;
}

function paintCopyNote() {
  const note = $("live-add-q-copy-note");
  if (!(note instanceof HTMLElement)) return;
  const dirty = votableOn !== initialVotable || bonusesDirty();
  const show = mode === "edit" && questionHasAnswers && dirty;
  note.hidden = !show;
  if (show) note.textContent = COPY_NOTE;
}

function paintVotable() {
  const show = pickerAllowsVotable();
  const box = $("live-add-q-votable");
  const button = $("live-add-q-votable-btn");
  const bonus = $("live-add-q-vote-bonus");
  if (box instanceof HTMLElement) box.hidden = !show;
  if (button instanceof HTMLButtonElement) {
    const on = show && votableOn;
    button.setAttribute("aria-pressed", on ? "true" : "false");
    button.textContent = on ? "Votable ✓" : "Make it votable";
  }
  if (bonus instanceof HTMLElement) bonus.hidden = !(show && votableOn);
  writeBonusFields();
  paintCopyNote();
}

function syncTypeFields() {
  const kind = selectedPickerType();
  const mc = $("live-add-q-mc-fields");
  const numeric = $("live-add-q-numeric-fields");
  const rank = $("live-add-q-rank-fields");
  if (mc instanceof HTMLElement) mc.hidden = kind !== "mc";
  if (numeric instanceof HTMLElement) numeric.hidden = kind !== "numeric";
  if (rank instanceof HTMLElement) rank.hidden = kind !== "rank";
  const pollHint = $("live-add-q-poll-hint");
  if (pollHint instanceof HTMLElement) pollHint.hidden = kind !== "poll";
  if (!pickerAllowsVotable(kind)) votableOn = false;
  syncBoardImageFields();
  syncRankOptionRows();
  paintVotable();
  paintFormativeFields();
}

/**
 * Show the board image checkbox and pre-fill the prompt for Show Your Work.
 */
function syncBoardImageFields() {
  const board = pickerIsShowYourWork();
  const image = $("live-add-q-image");
  const hasImage =
    (image instanceof HTMLInputElement && Boolean(image.files && image.files.length)) ||
    Boolean(keptImageUrl);
  const bg = $("live-add-q-image-bg");
  if (bg instanceof HTMLElement) bg.hidden = !(board && hasImage);
  if (board) {
    const text = $("live-add-q-text");
    if (text instanceof HTMLTextAreaElement && !String(text.value || "").trim()) {
      text.value = SHOW_YOUR_WORK_STUDENT_PROMPT;
    }
  }
}

/**
 * Show the first three rank rows and keep remove disabled at the minimum.
 */
function syncRankOptionRows() {
  const rows = [...document.querySelectorAll("#live-add-q-rank-list .live-add-rank-row")];
  const visible = rows.filter((row) => row instanceof HTMLElement && !row.hidden);
  rows.forEach((row) => {
    const button = row.querySelector("[data-rank-remove]");
    if (button instanceof HTMLButtonElement) button.disabled = visible.length <= 3;
  });
  const add = $("live-add-q-rank-add");
  if (add instanceof HTMLButtonElement) add.disabled = visible.length >= 6;
  syncRankKeyList();
}

/**
 * Rank rows that are shown and filled, in authored order.
 * @returns {number[]}
 */
function filledRankRows() {
  return [...document.querySelectorAll("#live-add-q-rank-list .live-add-rank-row")]
    .map((row, index) => ({ row, index }))
    .filter(
      ({ row }) =>
        row instanceof HTMLElement &&
        !row.hidden &&
        String(row.querySelector("input")?.value || "").trim()
    )
    .map(({ index }) => index);
}

/**
 * Keep the Answer order list in step with the options.
 */
function syncRankKeyList() {
  const on = $("live-add-q-rank-key-on");
  const box = $("live-add-q-rank-key");
  const list = $("live-add-q-rank-key-list");
  const enabled = on instanceof HTMLInputElement && on.checked;
  if (box instanceof HTMLElement) box.hidden = !enabled;
  const filled = filledRankRows();
  rankKeyRows = [
    ...rankKeyRows.filter((row) => filled.includes(row)),
    ...filled.filter((row) => !rankKeyRows.includes(row)),
  ];
  if (!(list instanceof HTMLElement) || !enabled) return;
  list.innerHTML = rankKeyRows
    .map((row) => {
      const label = String($(`live-add-q-rank-${row}`)?.value || "").trim();
      return `<li draggable="true" tabindex="0" data-rank-key-row="${row}" aria-keyshortcuts="Alt+ArrowUp Alt+ArrowDown">${escapeHtml(label)}</li>`;
    })
    .join("");
}

/**
 * Move one Answer order row and repaint.
 * @param {number} row Rank row number being moved.
 * @param {number} to Target position in the list.
 */
function moveRankKeyRow(row, to) {
  const from = rankKeyRows.indexOf(row);
  if (from < 0) return;
  const next = rankKeyRows.filter((item) => item !== row);
  next.splice(Math.max(0, Math.min(next.length, to)), 0, row);
  rankKeyRows = next;
  syncRankKeyList();
  const moved = document.querySelector(`#live-add-q-rank-key-list [data-rank-key-row="${row}"]`);
  if (moved instanceof HTMLElement) moved.focus();
}

/**
 * Answer order as option indices, or null when unset.
 * @param {string[]} options
 * @returns {number[] | null}
 */
function rankKeyForSubmit(options) {
  const on = $("live-add-q-rank-key-on");
  if (!(on instanceof HTMLInputElement) || !on.checked) return null;
  const filled = filledRankRows();
  if (filled.length !== options.length) return null;
  return rankKeyRows.map((row) => filled.indexOf(row));
}

/**
 * Insert a LaTeX snippet into the equation field.
 * @param {string} snippet
 */
function insertLatex(snippet) {
  const field = $("live-add-q-equation");
  if (!(field instanceof HTMLTextAreaElement)) return;
  const start = field.selectionStart ?? field.value.length;
  const end = field.selectionEnd ?? field.value.length;
  const token = String(snippet || "");
  field.value = `${field.value.slice(0, start)}${token}${field.value.slice(end)}`;
  const cursor = start + token.length;
  field.focus();
  field.setSelectionRange(cursor, cursor);
  paintEquationPreview();
}

/**
 * Typeset the equation preview with the same KaTeX helper as live cards.
 * @returns {Promise<void>}
 */
async function paintEquationPreview() {
  const field = $("live-add-q-equation");
  const preview = $("live-add-q-equation-preview");
  if (!(preview instanceof HTMLElement)) return;
  const latex = stripEquationLatex(field instanceof HTMLTextAreaElement ? field.value : "");
  if (!latex) {
    preview.innerHTML = `<p class="hint compact">No equation yet.</p>`;
    return;
  }
  preview.innerHTML = equationPreviewHtml(latex);
  await renderLiveQuestionMath(preview);
  if (preview.querySelector(".katex-error")) {
    preview.innerHTML = `<p class="error compact">${EQ_RENDER_ERROR}</p>`;
  }
}

/**
 * Show Bank scope while Save to bank is on, or whenever the bank page locks it.
 */
function syncBankFields() {
  const save = $("live-add-q-save-bank");
  const scope = $("live-add-q-bank-scope");
  const select = $("live-add-q-bank-scope-select");
  const hint = $("live-add-q-bank-scope-hint");
  const enabled = lockSave || mode === "edit" || (save instanceof HTMLInputElement && save.checked);
  const kindLabel = $("live-add-q-bank-kind-label");
  if (scope instanceof HTMLElement) scope.hidden = !enabled;
  if (kindLabel instanceof HTMLElement) kindLabel.hidden = !enabled;
  if (select instanceof HTMLSelectElement) select.disabled = !enabled;
  if (hint instanceof HTMLElement) hint.hidden = !enabled || scopeKnown || mode === "edit";
}

/**
 * Apply add or edit chrome. Prev/Next stay hidden while adding.
 */
function paintChrome() {
  const title = $("live-add-question-title");
  const note = $("live-add-question-note");
  const submit = $("live-add-q-submit");
  const remove = $("live-add-q-remove");
  const hint = $("live-add-q-save-hint");
  const save = $("live-add-q-save-bank");
  const editing = mode === "edit";
  if (title) {
    const label = editing ? "Edit question" : "Add New";
    title.childNodes[0].textContent = `${label} `;
  }
  if (note instanceof HTMLElement) note.hidden = !editing;
  if (submit instanceof HTMLButtonElement) {
    submit.textContent = editing || lockSave ? "Save to bank" : "Add to this page";
  }
  if (remove instanceof HTMLElement) remove.hidden = !editing;
  if (hint instanceof HTMLElement) {
    hint.textContent =
      editing || lockSave
        ? "Saves to this course’s copy"
        : pageNumber
          ? `Adds to page ${pageNumber}`
          : "";
    hint.hidden = !hint.textContent;
  }
  document.querySelectorAll("[data-question-editor-prev], [data-question-editor-next]").forEach((button) => {
    if (button instanceof HTMLElement) button.hidden = !editing;
  });
  if (save instanceof HTMLInputElement) {
    if (editing || lockSave) {
      save.checked = true;
      save.disabled = true;
    } else {
      save.disabled = false;
    }
  }
  syncBankFields();
  paintTypePill();
}

/**
 * Fill the form from a bank question. Stored live defaults are left alone.
 * @param {Record<string, unknown>} question
 */
function fillQuestion(question) {
  currentQuestion = question;
  const payload =
    question.payload && typeof question.payload === "object" ? question.payload : {};
  const kind = String(question.type || question.question_type || payload.type || "mc").toLowerCase();
  const storedWith = String(question.answer_with || payload.answer_with || "text").toLowerCase();
  initialAnswerWith = storedWith === "board" || storedWith === "both" ? storedWith : "text";
  let typeValue = ["mc", "numeric", "rank"].includes(kind) ? kind : "mc";
  if (kind === "poll") {
    typeValue = storedWith === "board" || storedWith === "both" ? SHOW_YOUR_WORK_PICKER : "poll";
    if (typeValue === SHOW_YOUR_WORK_PICKER && (question.formative_item || payload.formative_item)) {
      typeValue = FORMATIVE_PICKER;
    }
  }
  const storedPoints = Math.round(Number(question.live_points ?? payload.live_points ?? 1));
  formativePoints = storedPoints >= 1 && storedPoints <= 5 ? storedPoints : 1;
  initialFormativePoints = formativePoints;
  votableOn = Boolean(question.votable || payload.votable);
  initialVotable = votableOn;
  const storedVote = question.vote_bonus ?? payload.vote_bonus;
  const storedWin = question.win_bonus ?? payload.win_bonus;
  voteBonus = storedVote == null || storedVote === "" ? 0.25 : Number(storedVote);
  winBonus = storedWin == null || storedWin === "" ? 0.25 : Number(storedWin);
  if (!Number.isFinite(voteBonus)) voteBonus = 0.25;
  if (!Number.isFinite(winBonus)) winBonus = 0.25;
  initialVoteBonus = voteBonus;
  initialWinBonus = winBonus;
  questionHasAnswers = Boolean(question.has_answers);
  const typeField = $("live-add-q-type");
  if (typeField instanceof HTMLInputElement) typeField.value = typeValue;
  const text = $("live-add-q-text");
  if (text instanceof HTMLTextAreaElement) {
    text.value = String(question.text || question.prompt || question.stem_plain || "");
  }
  const equation = $("live-add-q-equation");
  if (equation instanceof HTMLTextAreaElement) {
    equation.value = stripEquationLatex(question.equation_latex || question.equation || "");
    const details = $("live-add-q-equation-details");
    if (details instanceof HTMLDetailsElement) details.open = Boolean(equation.value);
  }
  const bankKind = $("live-add-q-bank-kind");
  if (bankKind instanceof HTMLSelectElement) {
    const stored = String(question.bank_kind || question.kind || "");
    bankKind.value = ["standard", "contest", "warmup"].includes(stored) ? stored : "";
  }
  const options = Array.isArray(question.options) ? question.options.map((opt) => String(opt ?? "")) : [];
  for (let index = 0; index < 4; index += 1) {
    const field = $(`live-add-q-opt-${index}`);
    if (field instanceof HTMLInputElement) field.value = typeValue === "mc" ? options[index] || "" : "";
  }
  const keyLetter = String(question.key || question.correct_answer || "A").trim().toUpperCase();
  const keyIndex = Math.max(0, Math.min(3, keyLetter.charCodeAt(0) - 65));
  const keyRadio = document.querySelector(`input[name="live-add-q-key"][value="${keyIndex}"]`);
  if (keyRadio instanceof HTMLInputElement) keyRadio.checked = true;
  const numeric = $("live-add-q-numeric-answer");
  if (numeric instanceof HTMLInputElement) {
    numeric.value = typeValue === "numeric" ? String(question.correct_answer || question.key || "") : "";
  }
  const tolerance = $("live-add-q-tolerance");
  if (tolerance instanceof HTMLInputElement) {
    tolerance.value = question.tolerance == null ? "0" : String(question.tolerance);
  }
  const toleranceKind = $("live-add-q-tolerance-kind");
  if (toleranceKind instanceof HTMLSelectElement) {
    toleranceKind.value = String(question.tolerance_kind || "absolute") === "percent" ? "percent" : "absolute";
  }
  fillRank(question, typeValue === "rank" ? options : []);
  keptImageUrl = String(question.image_url || payload.image_url || "");
  const image = $("live-add-q-image");
  if (image instanceof HTMLInputElement) image.value = "";
  const bg = $("live-add-q-image-bg-check");
  const storedBg = question.image_as_board_background ?? payload.image_as_board_background;
  if (bg instanceof HTMLInputElement) {
    bg.checked = storedBg == null ? true : Boolean(storedBg);
  }
  const select = $("live-add-q-bank-scope-select");
  const storedScope = String(question.bank_scope || "");
  if (select instanceof HTMLSelectElement) {
    select.value = /^M[0-8]$/.test(storedScope) || storedScope === "course" ? storedScope : initialScope;
    initialScope = select.value;
  }
  scopeDirty = false;
  formTouched = false;
  clearFieldErrors();
  syncTypeFields();
  paintEquationPreview();
}

/**
 * Load rank rows, keeping existing option ids on the inputs.
 * @param {Record<string, unknown>} question
 * @param {string[]} options
 */
function fillRank(question, options) {
  const rows = [...document.querySelectorAll("#live-add-q-rank-list .live-add-rank-row")];
  const rankOptions = Array.isArray(question.rank_options) ? question.rank_options : [];
  rows.forEach((row, index) => {
    if (!(row instanceof HTMLElement)) return;
    const input = row.querySelector("input");
    const source = rankOptions[index] || options[index] || "";
    const label = typeof source === "object" && source ? String(source.label || source.text || "") : String(source || "");
    const id = typeof source === "object" && source ? String(source.id || "") : "";
    if (input instanceof HTMLInputElement) {
      input.value = label;
      input.dataset.rankId = id;
    }
    row.hidden = index >= Math.max(3, options.length || rankOptions.length);
  });
  const on = $("live-add-q-rank-key-on");
  const key = Array.isArray(question.rank_key) ? question.rank_key.map((id) => String(id)) : [];
  if (on instanceof HTMLInputElement) on.checked = key.length > 0;
  rankKeyRows = [];
  if (key.length) {
    const idToRow = new Map();
    rows.forEach((row, index) => {
      const input = row.querySelector("input");
      const id = input instanceof HTMLInputElement ? String(input.dataset.rankId || "") : "";
      if (id) idToRow.set(id, index);
    });
    rankKeyRows = key.map((id) => idToRow.get(id)).filter((index) => index != null);
  }
  syncRankOptionRows();
}

/**
 * Reset to a blank Add New question.
 * @param {string} scope
 * @param {string} [type] Picked type token.
 */
function fillBlank(scope, type = "mc") {
  currentQuestion = null;
  keptImageUrl = "";
  initialAnswerWith = "text";
  votableOn = false;
  initialVotable = false;
  voteBonus = 0.25;
  winBonus = 0.25;
  initialVoteBonus = 0.25;
  initialWinBonus = 0.25;
  questionHasAnswers = false;
  formativePoints = 1;
  initialFormativePoints = 1;
  const form = $("live-add-question-form");
  if (form instanceof HTMLFormElement) form.reset();
  rankKeyRows = [];
  const typeField = $("live-add-q-type");
  if (typeField instanceof HTMLInputElement) typeField.value = type in TYPE_LABELS ? type : "mc";
  const details = $("live-add-q-equation-details");
  if (details instanceof HTMLDetailsElement) details.open = false;
  fillRank({}, []);
  const select = $("live-add-q-bank-scope-select");
  const token = /^M[0-8]$/.test(scope) || scope === "course" ? scope : "M1";
  if (select instanceof HTMLSelectElement) {
    select.value = token;
    initialScope = token;
  }
  scopeDirty = false;
  formTouched = false;
  clearFieldErrors();
  syncTypeFields();
  paintChrome();
  paintEquationPreview();
}

/**
 * Open the shared editor.
 *
 * Add mode hides Prev/Next so Run Live Class still closes from the header.
 * Edit mode locks Save to bank and walks ``questions`` with the arrows and J/K.
 *
 * @param {{mode?: "add" | "edit", type?: string, question?: Record<string, unknown> | null, questions?: Record<string, unknown>[], index?: number, scope?: string, scopeKnown?: boolean, lockSave?: boolean, pageNumber?: number}} opts
 */
export function openQuestionEditor(opts = {}) {
  mode = opts.mode === "edit" ? "edit" : "add";
  lockSave = Boolean(opts.lockSave) || mode === "edit";
  scopeKnown = opts.scopeKnown !== false;
  navItems = Array.isArray(opts.questions) ? opts.questions : [];
  navIndex = Math.max(0, Number(opts.index) || 0);
  pageNumber = Math.max(0, Number(opts.pageNumber) || 0);
  const err = $("live-add-q-error");
  if (err instanceof HTMLElement) {
    err.hidden = true;
    err.textContent = "";
  }
  const scope = String(opts.scope || "M1");
  if (mode === "edit" && opts.question) {
    initialScope = /^M[0-8]$/.test(scope) || scope === "course" ? scope : "M1";
    fillQuestion(opts.question);
    paintChrome();
  } else {
    fillBlank(scope, String(opts.type || "mc"));
  }
  const dialog = $("live-add-question-dialog");
  if (dialog instanceof HTMLDialogElement && !dialog.open) dialog.showModal();
}

/**
 * Close the editor without clearing the last fill.
 */
export function closeQuestionEditor() {
  const dialog = $("live-add-question-dialog");
  if (dialog instanceof HTMLDialogElement && dialog.open) dialog.close();
}

/**
 * Step to another question while the editor stays open.
 * @param {number} delta
 */
function stepQuestion(delta) {
  if (mode !== "edit" || navItems.length < 2) return;
  navIndex = Math.max(0, Math.min(navItems.length - 1, navIndex + delta));
  fillQuestion(navItems[navIndex] || {});
  paintChrome();
}

/** Remove every inline field error. */
function clearFieldErrors() {
  document.querySelectorAll("#live-add-question-form .live-add-q-field-error").forEach((node) => node.remove());
}

/**
 * Show one inline error under ``anchor`` and focus ``focus``.
 * @param {Element | null} anchor
 * @param {HTMLElement | null} focus
 * @param {string} message
 * @returns {string} The message, so callers can throw it.
 */
function showFieldError(anchor, focus, message) {
  clearFieldErrors();
  const note = document.createElement("p");
  note.className = "error compact live-add-q-field-error";
  note.setAttribute("role", "alert");
  note.textContent = message;
  anchor?.insertAdjacentElement("afterend", note);
  focus?.focus();
  return message;
}

/**
 * Check the form for the picked type. Shows the first problem under its field.
 * @returns {string} The error message, or "" when the form is ready to save.
 */
function validateForm() {
  const kind = selectedPickerType();
  const text = $("live-add-q-text");
  if (!String(text?.value || "").trim()) return showFieldError(text, text, MSG.text);
  if (kind === "mc") {
    const fields = [0, 1, 2, 3].map((index) => $(`live-add-q-opt-${index}`));
    const empty = fields.find((field) => !String(field?.value || "").trim());
    if (empty) return showFieldError($("live-add-q-mc-fields"), empty, MSG.choices);
    const key = document.querySelector('input[name="live-add-q-key"]:checked');
    if (!key) return showFieldError($("live-add-q-mc-fields"), null, MSG.key);
  }
  if (kind === "numeric") {
    const answer = $("live-add-q-numeric-answer");
    const margin = $("live-add-q-tolerance");
    const num = (value) => String(value || "").trim() !== "" && Number.isFinite(Number(String(value).trim()));
    if (!num(answer?.value)) return showFieldError(answer, answer, MSG.number);
    if (!num(margin?.value) || Number(String(margin.value).trim()) < 0) {
      return showFieldError($("live-add-q-numeric-fields"), margin, MSG.margin);
    }
  }
  if (kind === "rank") {
    const filled = filledRankRows();
    if (filled.length < 3) return showFieldError($("live-add-q-rank-fields"), null, MSG.rank);
    const on = $("live-add-q-rank-key-on");
    if (on instanceof HTMLInputElement && on.checked && rankKeyRows.length !== filled.length) {
      return showFieldError($("live-add-q-rank-key"), null, MSG.order);
    }
  }
  return "";
}

/**
 * Close from Cancel, the × button or Esc. A touched form asks first.
 * @returns {Promise<void>}
 */
async function requestClose() {
  const confirm = $("live-add-q-discard-dialog");
  if (formTouched && confirm instanceof HTMLDialogElement) {
    const discard = await new Promise((resolve) => {
      const onClose = () => {
        confirm.removeEventListener("close", onClose);
        resolve(confirm.returnValue === "discard");
      };
      confirm.addEventListener("close", onClose);
      // Esc reuses the last returnValue unless it is cleared before open.
      confirm.returnValue = "";
      confirm.showModal();
    });
    if (!discard) return;
  }
  closeQuestionEditor();
}

/**
 * Build the write body. An unchanged scope is omitted.
 *
 * Live defaults have no controls any more. A new question is written with
 * 1 point and results shown (a board never shows results). An edit leaves
 * the stored values alone, so existing bank questions keep theirs.
 * @returns {Promise<Record<string, unknown>>}
 */
async function collectBody() {
  const picker = selectedPickerType();
  const kind = pickerIsShowYourWork(picker) ? "poll" : picker;
  const text = String($("live-add-q-text")?.value || "").trim();
  const equation = stripEquationLatex($("live-add-q-equation")?.value || "");
  const imageInput = $("live-add-q-image");
  const imageFile = imageInput instanceof HTMLInputElement && imageInput.files?.[0] ? imageInput.files[0] : null;
  const imageUrl = imageFile ? await uploadImage(imageFile) : keptImageUrl;
  const saveBank = $("live-add-q-save-bank");
  const scope = $("live-add-q-bank-scope-select");
  const bankKind = $("live-add-q-bank-kind");
  /** @type {Record<string, unknown>} */
  const body = {
    type: kind,
    text,
    stem_text: text,
    equation,
    image_url: imageUrl,
    bank_kind: bankKind instanceof HTMLSelectElement ? String(bankKind.value || "") : "",
    save_to_bank: Boolean(lockSave || mode === "edit" || (saveBank instanceof HTMLInputElement && saveBank.checked)),
  };
  if (mode === "add" || scopeDirty) {
    body.bank_scope = String(scope instanceof HTMLSelectElement && scope.value ? scope.value : initialScope || "M1");
  }
  if (kind === "poll") {
    if (pickerIsShowYourWork(picker)) {
      body.answer_with = initialAnswerWith === "both" ? "both" : "board";
      const bg = $("live-add-q-image-bg-check");
      body.image_as_board_background = Boolean(bg instanceof HTMLInputElement && bg.checked);
    } else {
      body.answer_with = "text";
    }
    if (pickerIsFormative(picker)) {
      body.formative_item = true;
      if (mode === "edit" && formativePoints !== initialFormativePoints) {
        body.live_points = formativePoints;
      }
    } else if (mode !== "edit" || votableOn !== initialVotable) {
      body.votable = votableOn;
    }
    if (votableOn && (mode !== "edit" || votableOn !== initialVotable || bonusesDirty())) {
      body.vote_bonus = voteBonus;
      body.win_bonus = winBonus;
    }
  }
  if (mode === "add") {
    body.live_points = pickerIsFormative(picker) ? formativePoints : NEW_QUESTION_POINTS;
    body.live_show_results = !(kind === "poll" && pickerIsShowYourWork(picker));
  }
  if (kind === "mc") {
    body.options = [0, 1, 2, 3].map((index) => String($(`live-add-q-opt-${index}`)?.value || "").trim());
    const key = document.querySelector('input[name="live-add-q-key"]:checked');
    body.correct_index = Number(key?.value || 0);
    body.correct_answer = String.fromCharCode(65 + Number(body.correct_index));
  }
  if (kind === "numeric") {
    body.correct_answer = String($("live-add-q-numeric-answer")?.value || "").trim();
    body.tolerance = String($("live-add-q-tolerance")?.value || "0").trim();
    body.tolerance_kind = String($("live-add-q-tolerance-kind")?.value || "absolute");
  }
  if (kind === "rank") {
    const rows = [...document.querySelectorAll("#live-add-q-rank-list .live-add-rank-row")].filter(
      (row) => row instanceof HTMLElement && !row.hidden
    );
    body.options = rows
      .map((row) => String(row.querySelector("input")?.value || "").trim())
      .filter(Boolean);
    body.rank_options = rows
      .map((row) => {
        const input = row.querySelector("input");
        const label = String(input?.value || "").trim();
        const id = input instanceof HTMLInputElement ? String(input.dataset.rankId || "") : "";
        return label ? { id, label } : null;
      })
      .filter(Boolean);
    const rankKey = rankKeyForSubmit(body.options);
    body.rank_key = rankKey;
  }
  return body;
}

/**
 * Upload an optional question image and return its public URL.
 * @param {File} file
 * @returns {Promise<string>}
 */
async function uploadImage(file) {
  const classId = Number(hooks.classId?.() || 0);
  if (!classId || !(file instanceof File) || !file.size) return keptImageUrl;
  const form = new FormData();
  form.append("image", file);
  const response = await fetch(`/api/staff/class/${classId}/live-question-image`, {
    method: "POST",
    credentials: "same-origin",
    headers: { Accept: "application/json" },
    body: form,
  });
  const payload = await response.json().catch(() => ({}));
  if (!response.ok || payload.ok === false) {
    throw new Error(payload.error || `HTTP ${response.status}`);
  }
  return String(payload?.image_url || "").trim();
}

/**
 * Save the open question through the host page.
 * @returns {Promise<void>}
 */
async function submitEditor() {
  const body = await collectBody();
  if (mode === "edit") {
    const bankId = Number(currentQuestion?.bank_id || currentQuestion?.source_bank_id || 0);
    const questionId = Number(currentQuestion?.question_id || currentQuestion?.id || 0);
    if (!bankId || !questionId) throw new Error("Question is not in a bank.");
    await api(`/api/staff/class/${Number(hooks.classId?.() || 0)}/question-bank/${bankId}/questions/${questionId}`, {
      method: "PATCH",
      body: JSON.stringify({ ...body, from_editor: true }),
    });
    hooks.onSaved?.();
    return;
  }
  if (lockSave) {
    if (!hooks.submitBankAdd) throw new Error("Save to bank is not available.");
    await hooks.submitBankAdd(body);
    hooks.onSaved?.();
    return;
  }
  if (!hooks.submitAdd) throw new Error("Add question is not available.");
  await hooks.submitAdd(body);
}

/**
 * Ask with the bank remove dialog, then delete the open question.
 * @returns {Promise<void>}
 */
async function removeCurrent() {
  const editor = $("live-add-question-dialog");
  const dialog = $("bank-remove-dialog");
  if (!(dialog instanceof HTMLDialogElement)) return;
  if (editor instanceof HTMLDialogElement && editor.open) editor.close();
  const ok = await new Promise((resolve) => {
    const onClose = () => {
      dialog.removeEventListener("close", onClose);
      resolve(dialog.returnValue === "ok");
    };
    dialog.addEventListener("close", onClose);
    // Esc reuses the last returnValue unless it is cleared before open.
    dialog.returnValue = "";
    dialog.showModal();
  });
  if (!ok) {
    if (editor instanceof HTMLDialogElement) editor.showModal();
    return;
  }
  const bankId = Number(currentQuestion?.bank_id || currentQuestion?.source_bank_id || 0);
  const questionId = Number(currentQuestion?.question_id || currentQuestion?.id || 0);
  await api(
    `/api/staff/class/${Number(hooks.classId?.() || 0)}/question-bank/${bankId}/questions/${questionId}`,
    { method: "DELETE" }
  );
  hooks.onRemoved?.();
}

/**
 * Bind the dialog once. Both host pages import this module.
 */
function bindEditor() {
  const dialog = $("live-add-question-dialog");
  if (!(dialog instanceof HTMLDialogElement) || dialog.dataset.editorBound === "1") return;
  dialog.dataset.editorBound = "1";
  const pill = $("live-add-q-type-pill");
  pill?.addEventListener("click", () => {
    if (mode === "edit" || !(pill instanceof HTMLElement)) return;
    showTypeMenu(pill, (type) => {
      if (type === selectedPickerType()) return;
      resetTypeFields();
      setPickerType(type);
      clearFieldErrors();
      formTouched = true;
      pill.focus();
    });
  });
  document.querySelectorAll("[data-formative-points]").forEach((button) => {
    button.addEventListener("click", () => {
      if (!(button instanceof HTMLButtonElement) || button.disabled) return;
      formativePoints = Number(button.dataset.formativePoints) || 1;
      paintFormativeFields();
    });
  });
  $("live-add-q-votable-btn")?.addEventListener("click", () => {
    if (!pickerAllowsVotable()) return;
    votableOn = !votableOn;
    paintVotable();
  });
  const onBonus = (event) => {
    const field = event.currentTarget;
    if (!(field instanceof HTMLInputElement)) return;
    let value = Number(field.value);
    if (!Number.isFinite(value)) value = 0.25;
    value = Math.min(3, Math.max(0, Math.round(value / 0.05) * 0.05));
    value = Number(value.toFixed(2));
    field.value = String(value);
    if (field.id === "live-add-q-vote-bonus-win") winBonus = value;
    else voteBonus = value;
    paintCopyNote();
  };
  $("live-add-q-vote-bonus-vote")?.addEventListener("change", onBonus);
  $("live-add-q-vote-bonus-win")?.addEventListener("change", onBonus);
  $("live-add-q-image")?.addEventListener("change", () => syncBoardImageFields());
  $("live-add-q-rank-add")?.addEventListener("click", () => {
    const hidden = document.querySelector("#live-add-q-rank-list .live-add-rank-row[hidden]");
    if (hidden instanceof HTMLElement) hidden.hidden = false;
    syncRankOptionRows();
  });
  document.querySelectorAll("#live-add-q-rank-list [data-rank-remove]").forEach((button) => {
    button.addEventListener("click", () => {
      const rows = [...document.querySelectorAll("#live-add-q-rank-list .live-add-rank-row")].filter(
        (row) => row instanceof HTMLElement && !row.hidden
      );
      if (rows.length <= 3) return;
      const row = button.closest(".live-add-rank-row");
      if (!(row instanceof HTMLElement)) return;
      const input = row.querySelector("input");
      if (input instanceof HTMLInputElement) input.value = "";
      row.hidden = true;
      syncRankOptionRows();
    });
  });
  document.querySelectorAll("#live-add-q-rank-list input").forEach((input) => {
    input.addEventListener("input", () => syncRankKeyList());
  });
  $("live-add-q-rank-key-on")?.addEventListener("change", () => syncRankKeyList());
  const keyList = $("live-add-q-rank-key-list");
  let dragRow = -1;
  const rowOf = (node) =>
    Number(
      (node instanceof Element ? node.closest("[data-rank-key-row]") : null)?.getAttribute("data-rank-key-row") ?? -1
    );
  keyList?.addEventListener("dragstart", (event) => {
    dragRow = rowOf(event.target);
    if (event.target instanceof HTMLElement) event.target.classList.add("is-dragging");
    if (event.dataTransfer) event.dataTransfer.effectAllowed = "move";
  });
  keyList?.addEventListener("dragover", (event) => {
    if (dragRow >= 0) event.preventDefault();
  });
  keyList?.addEventListener("drop", (event) => {
    event.preventDefault();
    const target = rowOf(event.target);
    if (dragRow < 0) return;
    const to = target >= 0 ? rankKeyRows.indexOf(target) : rankKeyRows.length - 1;
    moveRankKeyRow(dragRow, to);
    dragRow = -1;
  });
  keyList?.addEventListener("dragend", () => {
    dragRow = -1;
    syncRankKeyList();
  });
  keyList?.addEventListener("keydown", (event) => {
    if (!event.altKey || (event.key !== "ArrowUp" && event.key !== "ArrowDown")) return;
    const row = rowOf(event.target);
    if (row < 0) return;
    event.preventDefault();
    const at = rankKeyRows.indexOf(row);
    moveRankKeyRow(row, event.key === "ArrowUp" ? at - 1 : at + 1);
  });
  document.querySelectorAll("[data-eq-insert]").forEach((button) => {
    button.addEventListener("click", () => {
      insertLatex(String(button.getAttribute("data-eq-insert") || ""));
    });
  });
  $("live-add-q-equation")?.addEventListener("input", () => {
    paintEquationPreview();
  });
  $("live-add-q-save-bank")?.addEventListener("change", () => syncBankFields());
  $("live-add-q-bank-scope-select")?.addEventListener("change", () => {
    const select = $("live-add-q-bank-scope-select");
    scopeDirty = select instanceof HTMLSelectElement && select.value !== initialScope;
  });
  const form = $("live-add-question-form");
  form?.addEventListener("input", () => {
    formTouched = true;
    clearFieldErrors();
  });
  form?.addEventListener("change", () => {
    formTouched = true;
  });
  $("live-add-question-form")?.addEventListener("submit", async (event) => {
    event.preventDefault();
    const err = $("live-add-q-error");
    if (err instanceof HTMLElement) {
      err.hidden = true;
      err.textContent = "";
    }
    if (validateForm()) return;
    const btn = $("live-add-q-submit");
    if (btn instanceof HTMLButtonElement) btn.disabled = true;
    try {
      await submitEditor();
      closeQuestionEditor();
    } catch (error) {
      if (err instanceof HTMLElement) {
        err.hidden = false;
        err.textContent = messageForFailedSave(error);
      }
    } finally {
      if (btn instanceof HTMLButtonElement) btn.disabled = false;
    }
  });
  dialog.addEventListener("click", (event) => {
    const target = event.target;
    if (!(target instanceof HTMLElement)) return;
    if (target.closest("[data-live-add-question-close]")) requestClose();
    if (target.closest("[data-question-editor-prev]")) stepQuestion(-1);
    if (target.closest("[data-question-editor-next]")) stepQuestion(1);
  });
  dialog.addEventListener("cancel", (event) => {
    event.preventDefault();
    requestClose();
  });
  $("live-add-q-remove")?.addEventListener("click", () => {
    removeCurrent().catch((error) => {
      const err = $("live-add-q-error");
      if (err instanceof HTMLElement) {
        err.hidden = false;
        err.textContent = messageForFailedRemove(error);
      }
      if (dialog instanceof HTMLDialogElement && !dialog.open) dialog.showModal();
    });
  });
  document.addEventListener("keydown", (event) => {
    if (!dialog.open || mode !== "edit") return;
    if (event.metaKey || event.ctrlKey || event.altKey) return;
    const key = event.key.toLowerCase();
    if (key !== "j" && key !== "k") return;
    const tag = document.activeElement?.tagName || "";
    if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return;
    event.preventDefault();
    stepQuestion(key === "j" ? 1 : -1);
  });
}

bindEditor();
