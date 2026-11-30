/**
 * MCK-569: image paint tracking and submit gate (headless).
 */

function fail(message) {
  console.error(message);
  process.exit(1);
}

class Element {}
class HTMLElement extends Element {
  constructor() {
    super();
    this.className = "";
    this.classList = {
      add: (name) => {
        this.className = this.className ? `${this.className} ${name}` : name;
      },
    };
    this.dataset = {};
  }
  setAttribute(name, value) {
    if (name === "disabled") this.disabled = value !== null && value !== "false";
    if (name === "aria-disabled") this.dataset.ariaDisabled = value;
  }
  hasAttribute(name) {
    return name === "disabled" && this.disabled;
  }
  getAttribute(name) {
    if (name === "aria-disabled") return this.dataset.ariaDisabled || null;
    return "";
  }
  closest() {
    return null;
  }
}
class HTMLImageElement extends HTMLElement {
  constructor() {
    super();
    this.complete = false;
    this._src = "";
  }
  getAttribute(name) {
    return name === "src" ? this._src : "";
  }
  addEventListener() {}
}
class HTMLButtonElement extends HTMLElement {
  constructor() {
    super();
    this.disabled = false;
    this.className = "";
    this.dataset = {};
  }
}
class HTMLInputElement extends HTMLElement {
  constructor() {
    super();
    this.value = "";
    this.dataset = {};
  }
}
class HTMLTextAreaElement extends HTMLElement {
  constructor() {
    super();
    this.value = "";
  }
}

globalThis.Element = Element;
globalThis.HTMLElement = HTMLElement;
globalThis.HTMLImageElement = HTMLImageElement;
globalThis.HTMLButtonElement = HTMLButtonElement;
globalThis.HTMLInputElement = HTMLInputElement;
globalThis.HTMLTextAreaElement = HTMLTextAreaElement;

const {
  bindQuestionImageSubmitGate,
  syncQuestionImagePaint,
  registerLiveSubmitRefreshAfterImageGate,
} = await import("./live_question_image_gate.js");

globalThis.setTimeout = (fn) => {
  fn();
  return 0;
};

function portalSync(card) {
  if (card.querySelector("[data-rank-input]")) {
    const input = card.querySelector("[data-rank-input]");
    const n = Number(input.dataset.rankN) || 0;
    const order = [...card.querySelectorAll("[data-rank-id]")].filter(
      (row) => row.dataset.rankPlace && Number(row.dataset.rankPlace) > 0
    );
    const submit = card.querySelector("[data-live-submit]");
    const ready = order.length === n && n > 0;
    submit.disabled = !ready;
    submit.setAttribute("aria-disabled", ready ? "false" : "true");
    return;
  }
  if (card.querySelector('[data-live-submit="group"]')) {
    const submit = card.querySelector('[data-live-submit="group"]');
    const phase = card.dataset.groupPhase || "pick";
    submit.disabled = phase !== "ready";
    return;
  }
  const submit = card.querySelector("[data-live-submit]");
  if (card.querySelector(".qboard-slot")) {
    submit.disabled = true;
    return;
  }
  if (card.querySelector("textarea[data-live-text]")) {
    const textarea = card.querySelector("textarea[data-live-text]");
    const ready = textarea.value.trim() !== "";
    submit.disabled = !ready;
    return;
  }
  if (card.querySelector("[data-live-value]")) {
    const numeric = card.querySelector("[data-live-value]");
    const ready = numeric.value.trim() !== "";
    submit.disabled = !ready;
    return;
  }
  const selected = card.querySelector("[data-live-choice].is-selected");
  submit.disabled = !selected;
}

registerLiveSubmitRefreshAfterImageGate(portalSync);

function makeCard({
  withRank = false,
  rankPlaced = 0,
  rankN = 3,
  groupPhase = "",
  withMcSelected = false,
  withNumeric = false,
  numericValue = "",
  withText = false,
  textValue = "",
  withDraw = false,
  submitInitiallyDisabled = true,
} = {}) {
  const card = new HTMLElement();
  if (groupPhase) card.dataset.groupPhase = groupPhase;
  const img = new HTMLImageElement();
  img._src = "/api/classes/1/live-question-images/deadbeef.png";
  img.complete = true;
  const submit = new HTMLButtonElement();
  submit.disabled = submitInitiallyDisabled;
  submit.setAttribute("aria-disabled", submitInitiallyDisabled ? "true" : "false");

  const rankInput = withRank ? new HTMLElement() : null;
  if (rankInput) {
    rankInput.dataset = { rankN: String(rankN) };
    card._rankInput = rankInput;
    card._rankRows = [];
    for (let i = 0; i < rankPlaced; i += 1) {
      const row = new HTMLElement();
      row.dataset = { rankPlace: String(i + 1) };
      row.getAttribute = (name) => (name === "data-rank-id" ? `opt-${i}` : "");
      card._rankRows.push(row);
    }
  }
  if (withDraw) card._draw = new HTMLElement(), (card._draw.className = "qboard-slot");
  if (withText) {
    card._textarea = new HTMLTextAreaElement();
    card._textarea.value = textValue;
  }
  if (withNumeric) {
    card._numeric = new HTMLInputElement();
    card._numeric.value = numericValue;
  }
  if (withMcSelected) {
    card._choice = new HTMLButtonElement();
    card._choice.className = "is-selected";
  }
  if (groupPhase) {
    card._groupSubmit = new HTMLButtonElement();
    card._groupSubmit.dataset = {};
  }

  card.querySelector = (sel) => {
    if (sel === "[data-live-submit]" && !groupPhase) return submit;
    if (sel === '[data-live-submit="group"]') return card._groupSubmit || null;
    if (sel === "[data-rank-input]") return card._rankInput || null;
    if (sel === "[data-live-choice].is-selected") return card._choice || null;
    if (sel === "[data-live-value]") return card._numeric || null;
    if (sel === "textarea[data-live-text]") return card._textarea || null;
    if (sel === ".qboard-slot") return card._draw || null;
    return null;
  };
  card.querySelectorAll = (sel) => {
    if (sel.includes("img")) return [img];
    if (sel === "[data-rank-id]") return card._rankRows || [];
    return [];
  };
  return { card, img, submit };
}

syncQuestionImagePaint({
  querySelectorAll: (sel) =>
    sel.includes("live-question-image") ? [makeCard().img] : [],
});

const rank = makeCard({ withRank: true, rankPlaced: 1, rankN: 3 });
bindQuestionImageSubmitGate(rank.card);
if (!rank.submit.disabled) fail("rank incomplete stays disabled after gate release");

const group = makeCard({});
group.card.dataset.groupPhase = "pick";
group.submit.dataset.liveSubmit = "group";
group.card.querySelector = (sel) => {
  if (sel === "[data-live-submit]" || sel === '[data-live-submit="group"]') return group.submit;
  if (sel.includes("img")) return [group.img];
  return null;
};
bindQuestionImageSubmitGate(group.card);
if (!group.submit.disabled) fail("group not ready stays disabled after release");

const locked = makeCard({ submitInitiallyDisabled: true });
bindQuestionImageSubmitGate(locked.card);
if (!locked.submit.disabled) fail("locked submit remains disabled after gate");

const text = makeCard({ withText: true, textValue: "hello" });
bindQuestionImageSubmitGate(text.card);
if (text.submit.disabled) fail("short answer enables after release when text present");

const draw = makeCard({ withDraw: true });
bindQuestionImageSubmitGate(draw.card);
if (!draw.submit.disabled) fail("draw/board submit stays off after release");

const mc = makeCard({ withMcSelected: true });
bindQuestionImageSubmitGate(mc.card);
if (mc.submit.disabled) fail("individual MC enables after hold when choice selected");

console.log("ok");
