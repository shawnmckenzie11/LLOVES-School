// MCK-199: node harness for the Student view mask (tiny fake DOM).
import {
  GuestBook, MASK, PLUS_MUTED_CLASS, STUDENT_VIEW_COPY, STUDENT_VIEW_KEY, applyMask, maskName,
  mutePlusChips, nameMasks, restoreMask, storeStudentView, studentNumbers, studentViewOn,
} from "./student_view.js";

const fail = (msg) => { console.error(`FAIL: ${msg}`); process.exit(1); };

// ---- minimal DOM -------------------------------------------------------
class Text {
  constructor(v) { this.nodeType = 3; this.nodeValue = v; this.parentNode = null; }
  get textContent() { return this.nodeValue; }
}
class El {
  constructor(tag, attrs = {}, kids = []) {
    this.nodeType = 1; this.tagName = tag.toUpperCase(); this.attrs = { ...attrs };
    this.childNodes = []; this.parentNode = null;
    for (const k of kids) this.append(typeof k === "string" ? new Text(k) : k);
  }
  append(n) { n.parentNode = this; this.childNodes.push(n); return this; }
  get children() { return this.childNodes.filter((n) => n.nodeType === 1); }
  get parentElement() { return this.parentNode && this.parentNode.nodeType === 1 ? this.parentNode : null; }
  get textContent() { return this.childNodes.map((n) => n.textContent).join(""); }
  set textContent(v) { this.childNodes = []; this.append(new Text(v)); }
  getAttribute(k) { return k in this.attrs ? this.attrs[k] : null; }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  hasAttribute(k) { return k in this.attrs; }
  get classes() { return String(this.attrs.class || "").split(/\s+/).filter(Boolean); }
  matchCompound(c) {
    const m = c.match(/^([a-z]*)((?:\.[\w-]+|\[[^\]]+\]|:first-child)*)$/i);
    if (!m) return false;
    if (m[1] && this.tagName !== m[1].toUpperCase()) return false;
    for (const part of m[2].match(/\.[\w-]+|\[[^\]]+\]|:first-child/g) || []) {
      if (part[0] === ".") { if (!this.classes.includes(part.slice(1))) return false; }
      else if (part === ":first-child") { if (!this.parentElement || this.parentElement.children[0] !== this) return false; }
      else {
        const [k, v] = part.slice(1, -1).split("=");
        if (!this.hasAttribute(k)) return false;
        if (v != null && this.getAttribute(k) !== v.replace(/"/g, "")) return false;
      }
    }
    return true;
  }
  matchOne(sel) {
    const toks = sel.trim().replace(/\s*>\s*/g, " > ").split(/\s+/);
    const test = (el, i) => {
      if (!el || !el.matchCompound(toks[i])) return false;
      if (i === 0) return true;
      if (toks[i - 1] === ">") return test(el.parentElement, i - 2);
      for (let up = el.parentElement; up; up = up.parentElement) if (test(up, i - 1)) return true;
      return false;
    };
    return test(this, toks.length - 1);
  }
  matches(sel) { return sel.split(",").some((s) => this.matchOne(s)); }
  closest(sel) { for (let e = this; e; e = e.parentElement) if (e.matches(sel)) return e; return null; }
  querySelectorAll(sel) {
    const out = [];
    const walk = (n) => { for (const c of n.children) { if (c.matches(sel)) out.push(c); walk(c); } };
    walk(this);
    return out;
  }
}
const h = (tag, attrs, ...kids) => new El(tag, attrs || {}, kids);

// ---- stable numbering --------------------------------------------------
const roster = [
  { student_id: 42, first_name: "Zoe", last_name: "Park", codename: "Maple" },
  { id: 7, first_name: "Ava", last_name: "Li" },
  { student_id: 19, first_name: "Ben", last_name: "Ong", codename: "Birch" },
];
const a = studentNumbers(roster);
const b = studentNumbers([...roster].reverse());
if (a.get(7) !== 1 || a.get(19) !== 2 || a.get(42) !== 3) fail(`numbers ${[...a]}`);
if (JSON.stringify([...a]) !== JSON.stringify([...b])) fail("order must not matter");

// ---- storage -----------------------------------------------------------
const mem = new Map();
const store = {
  getItem: (k) => (mem.has(k) ? mem.get(k) : null),
  setItem: (k, v) => mem.set(k, String(v)),
  removeItem: (k) => mem.delete(k),
};
if (studentViewOn(store)) fail("off by default");
storeStudentView(true, store);
if (!studentViewOn(store) || mem.get(STUDENT_VIEW_KEY) !== "1") fail("stored on");
storeStudentView(false, store);
if (studentViewOn(store)) fail("stored off");

const pairs = nameMasks(roster);
const guests = new GuestBook(store, 5);
if (maskName("😀 Ava", pairs, guests) !== "😀 Student 1") fail("mood prefix kept");
if (maskName("+1 Maple", pairs, guests) !== "+1 Student 3") fail("score pop");

// ---- before the roster loads: "—", nothing booked; re-masked after -----
{
  const early = h("body", {},
    h("div", { class: "ap-live-player" }, h("span", { class: "who" }, "Ava")),
    h("span", { class: "ap-att-name", title: "Ava" }, "Ava"));
  const book = new GuestBook(store, 99);
  applyMask(early, new Map(), null);
  if (early.querySelectorAll(".who")[0].textContent !== MASK) fail("pre-roster name is —");
  if (Object.keys(book.byName).length || mem.has(`${STUDENT_VIEW_KEY}-guests-99`)) fail("no guest booked pre-roster");
  applyMask(early, pairs, book);
  if (early.querySelectorAll(".who")[0].textContent !== "Student 1") fail("re-masked once roster arrives");
  if (early.querySelectorAll(".ap-att-name")[0].getAttribute("title") !== "Student 1") fail("attr re-masked");
  if (Object.keys(book.byName).length) fail("rostered name never a guest");
  restoreMask();
  if (early.querySelectorAll(".who")[0].textContent !== "Ava") fail("restore after re-mask");
}

// ---- page: Class List (COURSE/PARTICIPATION/SCORE), guest, popup, question text -------
const page = h("body", {},
  h("div", { class: "ap-att-row" },
    h("span", { class: "ap-att-name", title: "Ava" }, "Ava"),
    h("span", { class: "ap-att-q is-right", title: "Q1" }, "✓"),
    h("span", { class: "ap-att-q is-wrong", title: "Q2" }, "✗"),
    h("span", { class: "ap-att-q is-in", title: "Q3" }, "•"),
    h("span", { class: "ap-att-q is-missed", title: "Q4" }, "–"),
    h("span", { class: "ap-att-course", title: "Course" }, "4"),
    h("span", { class: "ap-att-part", title: "Participation" }, "2/3"),
    h("span", { class: "ap-att-score", title: "Score" }, "1/2"),
    h("button", { class: "ap-att-plus", "data-kind": "student", "data-pop-name": "Ava", "aria-label": "Add one point" }, "+1")),
  h("div", { class: "ap-att-row is-guest" },
    h("span", { class: "ap-att-name" }, "Zephyrine ", h("span", { class: "ap-guest-flag" }, "guest"))),
  h("div", { class: "ap-att-team-sep" },
    h("span", { class: "ap-att-team-sep-name" }, "Red Foxes"),
    h("button", { class: "ap-att-plus", "data-kind": "team", "data-pop-name": "Red Foxes" }, "+1")),
  h("div", { class: "live-response-row" },
    h("span", { class: "live-response-name" }, "Birch"),
    h("span", { class: "live-response-answer" }, "Ava said Maple"),
    h("span", { class: "live-response-points" }, "+1")),
  h("div", { class: "live-response-row" },
    h("span", { class: "live-response-name" }, "Zephyrine"),
    h("span", { class: "live-response-answer" }, "42")),
  h("section", { class: "ap-live-team" },
    h("div", { class: "ap-live-row team-head" },
      h("span", { class: "who" }, "Red Foxes"), h("span", { class: "now" }, "12")),
    h("div", { class: "ap-live-player" },
      h("div", { class: "ap-live-row" },
        h("span", { class: "who" }, "Ben"), h("span", { class: "now" }, "3")))),
  h("div", { id: "score-pop-layer" },
    h("p", { class: "score-pop-chip" }, "+1 Red Foxes"),
    h("p", { class: "score-pop-chip" }, "+1 Zoe")),
  h("p", { class: "live-question" }, "Why did Ava plant a Maple?"),
  h("p", { class: "hint" }, "3 answers"));
applyMask(page, pairs, guests);
const q = (sel) => page.querySelectorAll(sel);
const marks = q(".ap-att-q");
if (marks[0].textContent !== "•" || !marks[0].classes.includes("is-in") || marks[0].classes.includes("is-right")) fail("right mark is a neutral dot");
if (marks[1].textContent !== "•" || !marks[1].classes.includes("is-in") || marks[1].classes.includes("is-wrong")) fail("wrong mark is a neutral dot");
if (marks[2].textContent !== "•" || !marks[2].classes.includes("is-in")) fail("already-in mark stays a dot");
if (marks[3].textContent !== "–" || !marks[3].classes.includes("is-missed")) fail("missed mark stays missed");
if (q(".ap-att-course")[0].textContent !== MASK) fail("COURSE masked");
if (q(".ap-att-part")[0].textContent !== MASK) fail("PARTICIPATION masked");
if (q(".ap-att-score")[0].textContent !== MASK) fail("SCORE masked");
if (q(".live-response-points")[0].textContent !== MASK) fail("popup points masked");
if (q(".ap-att-name")[0].textContent !== "Student 1") fail("class list name");
if (q(".ap-att-name")[0].getAttribute("title") !== "Student 1") fail("title masked");
const plus = q(".ap-att-plus");
if (plus[0].getAttribute("data-pop-name") !== "Student 1") fail("student pop name masked");
if (plus[0].getAttribute("aria-label") !== "Add one point") fail("generic aria-label kept");
if (plus[1].getAttribute("data-pop-name") !== "Red Foxes") fail("team pop name kept");
if (!plus[0].classes.includes(PLUS_MUTED_CLASS)) fail("student +1 muted");
if (!plus[1].classes.includes(PLUS_MUTED_CLASS)) fail("team +1 muted");
if (plus[0].hasAttribute("disabled")) fail("student +1 still clickable");
if ((plus[0].getAttribute("class") || "").split(PLUS_MUTED_CLASS).length !== 2) fail("muted class once");
if (q(".ap-att-name")[1].textContent !== "Guest 1 guest") fail(`guest list: ${q(".ap-att-name")[1].textContent}`);
if (q(".live-response-name")[1].textContent !== "Guest 1") fail("guest in popup, same number");
if (q(".live-response-name")[0].textContent !== "Student 2") fail("popup name");
if (q(".live-response-answer")[0].textContent !== "Ava said Maple") fail("answer text unchanged");
if (q(".live-response-answer")[1].textContent !== "42") fail("answer numbers unchanged");
if (q(".live-question")[0].textContent !== "Why did Ava plant a Maple?") fail("question unchanged");
if (q(".hint")[0].textContent !== "3 answers") fail("answer counts stay");
if (q(".ap-att-team-sep-name")[0].textContent !== "Red Foxes") fail("team names stay");
const who = q(".who");
if (who[0].textContent !== "Red Foxes") fail(`team head: ${who[0].textContent}`);
if (who[1].textContent !== "Student 2") fail("player row masked");
if (q(".now")[0].textContent !== MASK || q(".now")[1].textContent !== MASK) fail("scoreboard numbers masked");
const chips = q(".score-pop-chip");
if (chips[0].textContent !== "+1 Red Foxes") fail("team pop kept");
if (chips[1].textContent !== "+1 Student 3") fail("student pop masked");
if (Object.keys(guests.byName).join() !== "zephyrine") fail(`team used a guest number: ${Object.keys(guests.byName)}`);
if (new GuestBook(store, 5).label("zephyrine") !== "Guest 1") fail("guest number persists per class");
if (new GuestBook(store, 6).label("someone") !== "Guest 1") fail("other class starts at Guest 1");
if (!mem.has(`${STUDENT_VIEW_KEY}-guests-5`) || mem.has(`${STUDENT_VIEW_KEY}-guests`)) fail("keyed by class id");

restoreMask();
if (q(".ap-att-course")[0].textContent !== "4" || q(".ap-att-name")[0].textContent !== "Ava") fail("restore");
if (marks[0].textContent !== "✓" || !marks[0].classes.includes("is-right")) fail("restore right mark");
if (marks[1].textContent !== "✗" || !marks[1].classes.includes("is-wrong")) fail("restore wrong mark");
if (marks[2].textContent !== "•" || !marks[2].classes.includes("is-in")) fail("restore in mark");
if (marks[3].textContent !== "–" || !marks[3].classes.includes("is-missed")) fail("restore missed mark");
if (q(".ap-att-name")[0].getAttribute("title") !== "Ava") fail("restore attr");
if (plus[0].classes.includes(PLUS_MUTED_CLASS) || plus[1].classes.includes(PLUS_MUTED_CLASS)) fail("+1 chips restored");
if (plus[0].getAttribute("class") !== "ap-att-plus") fail(`student +1 class: ${plus[0].getAttribute("class")}`);

// Absent +1 stays disabled; a second mute does not stack the class.
{
  const row = h("div", {},
    h("button", { class: "ap-att-plus", disabled: "disabled" }, "+1"));
  const btn = row.querySelectorAll(".ap-att-plus")[0];
  mutePlusChips(row, true);
  mutePlusChips(row, true);
  if (btn.getAttribute("class") !== `ap-att-plus ${PLUS_MUTED_CLASS}`) fail(`muted once: ${btn.getAttribute("class")}`);
  if (!btn.hasAttribute("disabled")) fail("absent +1 stays disabled");
  mutePlusChips(row, false);
  if (btn.getAttribute("class") !== "ap-att-plus") fail("absent +1 unmuted");
  if (!btn.hasAttribute("disabled")) fail("disabled kept after restore");
}

// ---- Class List: numbers are unique across the whole class, not per team ----
{
  const classRoster = [
    { student_id: 7, first_name: "Ava", last_name: "Li" },
    { student_id: 19, first_name: "Ben", last_name: "Ong", codename: "Birch" },
    { student_id: 50, name: "Student 1", codename: "Student 1" },
    { student_id: 60, name: "Dana", codename: "Dana", source: "catchup" },
  ];
  const classPairs = nameMasks(classRoster);
  if (maskName("Ava", classPairs, null) !== "Student 1") fail("first id is Student 1");
  if (maskName("Birch", classPairs, null) !== "Student 2") fail("second id is Student 2");
  if (maskName("Student 1", classPairs, null) !== "Student 3") fail("rostered Student 1 keeps a unique class-wide number");
  if (maskName("Dana", classPairs, null) !== "Student 4") fail("catch-up student uses the same class-wide sequence");
  if (maskName("Student 3", classPairs, null) !== "Student 3") fail("already-correct mask stays");
  const grouped = h("body", {},
    h("div", { class: "ap-att-team-sep" }, h("span", { class: "ap-att-team-sep-name" }, "Team 1")),
    h("div", { class: "ap-att-row" }, h("span", { class: "ap-att-name", title: "Ava" }, "Ava")),
    h("div", { class: "ap-att-team-sep" }, h("span", { class: "ap-att-team-sep-name" }, "Team 2")),
    h("div", { class: "ap-att-row" }, h("span", { class: "ap-att-name", title: "Student 1" }, "Student 1")),
    h("div", { class: "ap-att-row" }, h("span", { class: "ap-att-name", title: "Birch" }, "Birch")),
    h("div", { class: "ap-att-team-sep" }, h("span", { class: "ap-att-team-sep-name" }, "Catch-up")),
    h("div", { class: "ap-att-row" }, h("span", { class: "ap-att-name", title: "Dana" }, "Dana")));
  applyMask(grouped, classPairs, null);
  const labels = grouped.querySelectorAll(".ap-att-name").map((el) => el.textContent);
  if (labels.join() !== "Student 1,Student 3,Student 2,Student 4") fail(`class-wide labels: ${labels}`);
  if (new Set(labels).size !== labels.length) fail("Class List student-view labels must be unique across teams and catch-up");
  restoreMask();
  if (grouped.querySelectorAll(".ap-att-name").map((el) => el.textContent).join() !== "Ava,Student 1,Birch,Dana") fail("restore class-wide names");
}

if (STUDENT_VIEW_COPY.banner !== "Student view · names and points hidden") fail("banner copy");
if (STUDENT_VIEW_COPY.title !== "Hide names and points so you can share your screen") fail("tooltip copy");
console.log("ok");
