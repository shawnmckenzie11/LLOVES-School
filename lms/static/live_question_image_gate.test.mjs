function fail(message) {
  console.error(message);
  process.exit(1);
}

class Element {}
class HTMLElement extends Element {
  constructor() {
    super();
    this.dataset = {};
  }
  setAttribute(name, value) {
    if (name === "disabled") this.disabled = value !== null && value !== "false";
  }
}
class HTMLImageElement extends HTMLElement {
  constructor() {
    super();
    this.complete = false;
    this._src = "";
    this._listeners = [];
    this.classList = { add: () => {} };
  }
  getAttribute(name) {
    return name === "src" ? this._src : "";
  }
  addEventListener(event, fn) {
    if (event === "load") this._listeners.push(fn);
  }
  fireLoad() {
    this.complete = true;
    for (const fn of this._listeners) fn();
  }
}
class HTMLButtonElement extends HTMLElement {
  constructor() {
    super();
    this.disabled = false;
    this.dataset = {};
  }
}

globalThis.Element = Element;
globalThis.HTMLElement = HTMLElement;
globalThis.HTMLImageElement = HTMLImageElement;
globalThis.HTMLButtonElement = HTMLButtonElement;

const timeoutQueue = [];
globalThis.setTimeout = (fn) => {
  timeoutQueue.push(fn);
  return 0;
};

const { bindQuestionImageSubmitGate, registerLiveSubmitRefreshAfterImageGate } = await import(
  "./live_question_image_gate.js"
);
const { paintSubmitDisabled, submitReadyWithImages } = await import("./live_submit_readiness.js");

let syncCalls = 0;
registerLiveSubmitRefreshAfterImageGate((card) => {
  syncCalls += 1;
  const submit = card.querySelector("[data-live-submit]");
  const selected = card.querySelector("[data-live-choice].is-selected");
  paintSubmitDisabled(submit, submitReadyWithImages(card, Boolean(selected)));
});

function makeMcCard({ selected = false, imgComplete = false } = {}) {
  const card = new HTMLElement();
  const img = new HTMLImageElement();
  img._src = "/api/classes/1/live-question-images/deadbeef.png";
  img.complete = imgComplete;
  const submit = new HTMLButtonElement();
  const choice = selected ? new HTMLButtonElement() : null;
  if (choice) choice.className = "is-selected";
  card.querySelector = (sel) => {
    if (sel === "[data-live-submit]") return submit;
    if (sel === "[data-live-choice].is-selected") return choice;
    return null;
  };
  card.querySelectorAll = (sel) => (sel.includes("img") ? [img] : []);
  return { card, img, submit };
}

const painted = makeMcCard({ selected: true, imgComplete: true });
syncCalls = 0;
bindQuestionImageSubmitGate(painted.card);
if (painted.card.dataset.imageGateHold) fail("no hold when image already complete");
if (syncCalls !== 0) fail("no portal sync when image already complete");

const pending = makeMcCard({ selected: true });
bindQuestionImageSubmitGate(pending.card);
if (pending.card.dataset.imageGateHold !== "1") fail("hold while image loads");
if (!pending.submit.disabled) fail("portal keeps submit off during hold");
pending.img.fireLoad();
for (const fn of timeoutQueue) fn();
if (pending.submit.disabled) fail("MC enables after release when choice selected");

console.log("ok");
