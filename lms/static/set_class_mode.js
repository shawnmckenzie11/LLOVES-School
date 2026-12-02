/**
 * Set Class start choice mapped onto the requests the page already sends.
 *
 * The segmented control is UI only. Live, test, and open office still post
 * the same kind, run, and deck fields as the old Session type and Run as
 * toggles.
 */

/**
 * Whether Set Class asks which slide deck.
 *
 * Live class and test class use the same deck prompt. Open office hides it.
 *
 * @param {"live"|"test"|"office"|string} mode
 * @returns {boolean}
 */
export function setClassPromptsForDeck(mode) {
  return mode === "live" || mode === "test";
}

/**
 * Start choices Run Live Class offers (MCK-447 removed Test class).
 * @type {readonly ("live"|"office")[]}
 */
export const SET_CLASS_START_MODES = Object.freeze(["live", "office"]);

/**
 * Map one start choice onto the existing kind and run flags.
 *
 * Live is a live class run live. Test is a live class run as a test
 * (``is_test`` true, deck mode ``test_copy``). Office is the next
 * open-office slot run live (``is_test`` false, deck chips unchanged).
 *
 * @param {"live"|"test"|"office"} mode
 * @returns {{kind: "live"|"office", run: "live"|"test", is_test: boolean, deck: "chip"|"test_copy"}}
 */
export function setClassStartFields(mode) {
  // MCK-447: Run Live Class no longer offers Test class. A stray "test"
  // starts a live class; past test runs can still be deleted server-side.
  if (mode === "test" || !SET_CLASS_START_MODES.includes(mode)) {
    return { kind: "live", run: "live", is_test: false, deck: "chip" };
  }
  if (mode === "office") {
    return { kind: "office", run: "live", is_test: false, deck: "chip" };
  }
  return { kind: "live", run: "live", is_test: false, deck: "chip" };
}

/**
 * Normalize module and live-class slot tokens for display.
 *
 * @param {string} module
 * @param {string} slot
 * @returns {{module: string, slot: string, modNum: string, classNum: string, short: string}}
 */
export function formatModuleClass(module, slot) {
  const mod = String(module || "").trim().toUpperCase();
  const cls = String(slot || "").trim().toUpperCase();
  const modNum = mod.replace(/^M/, "") || mod;
  const classNum = cls.replace(/^C/, "") || cls;
  const officeNum = cls.replace(/^O/, "") || cls;
  const short =
    cls.startsWith("O") ? `${mod} · Open office ${officeNum}` : `${mod} · Class ${classNum}`;
  return { module: mod, slot: cls, modNum, classNum, short };
}

/**
 * Saved metadata for one slot key (``M4C1``).
 *
 * @param {Record<string, string>|null|undefined} saved
 * @param {Record<string, {when?: string, response_count?: number}>|null|undefined} savedMeta
 * @param {string} key
 * @returns {{when: string, response_count: number|null}}
 */
export function savedSlotMetaForKey(saved, savedMeta, key) {
  const meta = savedMeta && typeof savedMeta === "object" ? savedMeta[key] : null;
  const when = String(meta?.when || (saved && saved[key]) || "").trim();
  const countRaw = meta?.response_count;
  const response_count =
    countRaw == null || Number.isNaN(Number(countRaw)) ? null : Math.max(0, Number(countRaw));
  return { when, response_count };
}

/**
 * The saved class a live start would replace, or ``null``.
 *
 * End keeps one Lesson Slides row and one catch-up link per module and
 * class, so starting a slot that already has a saved real class replaces
 * it. Open office always takes the next unused number, so it never asks.
 *
 * @param {Record<string, string>|null|undefined} saved ``M4C1`` → Toronto time label.
 * @param {Record<string, {when?: string, response_count?: number}>|null|undefined} [savedMeta]
 * @param {{mode?: string, module?: string, slot?: string}} pick
 * @returns {{module: string, slot: string, when: string, response_count: number|null}|null}
 */
export function savedSlotConflict(saved, savedMeta, pick) {
  if (pick?.mode === "office") return null;
  const module = String(pick?.module || "").trim().toUpperCase();
  const slot = String(pick?.slot || "").trim().toUpperCase();
  if (!module || !slot.startsWith("C") || !saved || typeof saved !== "object") return null;
  const key = `${module}${slot}`;
  if (!Object.prototype.hasOwnProperty.call(saved, key)) return null;
  const detail = savedSlotMetaForKey(saved, savedMeta, key);
  return { module, slot, when: detail.when, response_count: detail.response_count };
}

/** Saved date + response count line for dialogs. */
function savedWhenCountLine(when, response_count) {
  const bits = [];
  if (when) bits.push(`Saved ${when}`);
  if (response_count != null) {
    const noun = response_count === 1 ? "response" : "responses";
    bits.push(`${response_count} ${noun}`);
  }
  return bits.join(" · ");
}

/**
 * Start Set Class copy when a saved real class would be replaced.
 *
 * @param {{module: string, slot: string, when: string, response_count: number|null}} conflict
 * @returns {{title: string, body: string, change: string, replace: string}}
 */
export function savedSlotPrompt(conflict) {
  const head = formatModuleClass(conflict.module, conflict.slot);
  return {
    title: head.short,
    body: savedWhenCountLine(conflict.when, conflict.response_count),
    change: "Change class number",
    replace: "Replace saved class",
  };
}

/**
 * In-class slot switch popover when moving onto a saved real class.
 *
 * @param {{module: string, slot: string, when: string, response_count: number|null}} target Saved target slot.
 * @param {{module: string, slot: string}} current Teacher's current slot.
 * @returns {{title: string, body: string, stay: string, replace: string}}
 */
export function liveSlotSwitchPrompt(target, current) {
  const to = formatModuleClass(target.module, target.slot);
  const detail = savedWhenCountLine(target.when, target.response_count);
  const body = detail
    ? `Lesson Slides already has saved work for this class (${detail}). Switching replaces that saved class and its catch-up link when you end.`
    : "Lesson Slides already has saved work for this class. Switching replaces that saved class and its catch-up link when you end.";
  return {
    title: `Switch to ${to.short}?`,
    body,
    stay: liveSlotStayLabel(current.module, current.slot),
    replace: "Switch and replace",
  };
}

/**
 * Fix the Stay button label to match spec ``Stay on Class 3`` style.
 *
 * @param {string} module
 * @param {string} slot
 * @returns {string}
 */
export function liveSlotStayLabel(module, slot) {
  const num = String(slot || "").trim().toUpperCase().replace(/^C/, "") || slot;
  return `Stay on Class ${num}`;
}

/**
 * Deck replace dialog for Previous / blank on Set Class (MCK-586).
 *
 * @param {{module: string, slot: string, fromLine: string, toLine: string}} parts
 * @returns {{title: string, route: string, keep: string, replace: string}}
 */
export function deckReplaceDialogCopy(parts) {
  const head = formatModuleClass(parts.module, parts.slot);
  const route =
    String(parts.route || "").trim() ||
    `${String(parts.fromLine || "").trim()} → ${String(parts.toLine || "").trim()}`.trim();
  return {
    title: `Replace the deck for ${head.short}?`,
    route,
    keep: "Keep current deck",
    replace: "Replace deck",
  };
}

/**
 * Whether a clicked Previous or blank seed would replace an existing deck.
 *
 * @param {{mode?: string, chosen?: boolean, currentAvailable?: boolean}} state
 * @returns {boolean}
 */
export function deckSeedReplaceWouldBlock(state = {}) {
  if (!state.chosen) return false;
  const mode = String(state.mode || "current");
  if (mode !== "previous" && mode !== "blank") return false;
  return Boolean(state.currentAvailable);
}

/**
 * Footer line for the Set Class card.
 *
 * Live and test name the course, module, and class. Office names the next
 * open office. Deck chips are omitted from this summary (MCK-586).
 *
 * @param {{mode?: string, course?: string, module?: string, slot?: string, deck?: string, slides?: string}} parts
 * @returns {string}
 */
export function setClassSummaryLine(parts) {
  const mode = parts?.mode === "office" ? "office" : "live";
  const course = String(parts?.course || "").trim().toUpperCase() || "MCF3M";
  const module = String(parts?.module || "M1").trim().toUpperCase();
  const slot = String(parts?.slot || "C1").trim().toUpperCase();
  const head = formatModuleClass(module, slot);
  if (mode === "office") {
    return `Starting Open office · ${course} · ${head.short}`;
  }
  return `Starting Live class · ${course} · ${head.short}`;
}