/**
 * MCK-569: image paint tracking and submit gate (headless).
 */

function fail(message) {
  console.error(message);
  process.exit(1);
}

class Element {}
class HTMLElement extends Element {}
class HTMLImageElement extends HTMLElement {
  constructor() {
    super();
    this.complete = false;
    this.className = "";
    this.classList = {
      add: (name) => {
        this.className = this.className ? `${this.className} ${name}` : name;
      },
    };
    this.dataset = {};
    this._src = "";
    this._listeners = {};
  }
  getAttribute(name) {
    return name === "src" ? this._src : "";
  }
  addEventListener(type, fn) {
    this._listeners[type] = fn;
  }
}
class HTMLButtonElement extends HTMLElement {
  constructor() {
    super();
    this.disabled = false;
    this.dataset = {};
  }
  setAttribute() {}
}

globalThis.Element = Element;
globalThis.HTMLElement = HTMLElement;
globalThis.HTMLImageElement = HTMLImageElement;
globalThis.HTMLButtonElement = HTMLButtonElement;

const { bindQuestionImageSubmitGate, syncQuestionImagePaint } = await import(
  "./live_question_image_gate.js"
);

function makeCard({ withRank = false, withSubmit = true } = {}) {
  const card = new HTMLElement();
  card.className = withRank ? "student-live-card is-compact" : "student-live-card catchup-card";
  const img = new HTMLImageElement();
  img._src = "/api/classes/1/live-question-images/deadbeef.png";
  img.complete = true;
  const submit = withSubmit ? new HTMLButtonElement() : null;
  if (submit) submit.disabled = true;
  const rankInput = withRank ? new HTMLElement() : null;
  if (rankInput) rankInput.dataset = { rankN: "2" };
  card.querySelector = (sel) => {
    if (sel === "[data-live-submit]") return submit;
    if (sel === "[data-rank-input]") return rankInput;
    if (sel === "[data-live-choice].is-selected") return null;
    if (sel === "[data-live-value]") return null;
    return null;
  };
  card.querySelectorAll = (sel) => {
    if (sel.includes("img") || sel.includes("live-question-image")) return [img];
    if (sel === "[data-rank-id]") return [];
    return [];
  };
  return { card, img, submit, rankInput };
}

const closed = makeCard();
const closedRoot = { querySelectorAll: (sel) => (sel.includes("live-question-image") ? [closed.img] : []) };
syncQuestionImagePaint(closedRoot);
if (!closed.img.className.includes("is-painted")) fail("closed card image should paint without submit gate");

const catchup = makeCard({ withSubmit: true, withRank: false });
const catchupRoot = { querySelectorAll: (sel) => (sel.includes("live-question-image") ? [catchup.img] : []) };
syncQuestionImagePaint(catchupRoot);
if (!catchup.img.className.includes("is-painted")) fail("catch-up page image should paint");

globalThis.setTimeout = (fn) => {
  fn();
  return 0;
};
const rank = makeCard({ withRank: true });
bindQuestionImageSubmitGate(rank.card);
if (rank.submit.disabled !== true) fail("rank submit stays disabled with empty order after image gate release");

console.log("ok");
