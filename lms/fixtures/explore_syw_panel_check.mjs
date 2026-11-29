// MCK-554: Explore SYW header/cell opens the shared review panel (run by test_question_board_mck468).
import { pathToFileURL } from "node:url";
const [domPath, explorePath, slidesPath] = process.argv.slice(2);
const { installDom } = await import(pathToFileURL(domPath).href);
const document = installDom();
const calls = [];
const data = {
  ok: true, run_key: "run-1",
  questions: [
    { question_key: "item:mc", number: 1, bucket: "mc", stem: "Q", editable: true, has_correct: true, counted: true, weight: 1, board_background: "" },
    { question_key: "item:syw", number: 2, bucket: "syw", stem: "Board", editable: false, has_correct: false, counted: true, weight: 1, board_background: "" },
    { question_key: "item:syw2", number: 3, bucket: "syw", stem: "Board two", editable: false, has_correct: false, counted: true, weight: 1, board_background: "" },
  ],
  students: [
    { student_id: 1, name: "A", participation: { n: 2, of: 3 }, score: { n: 1, of: 1 }, cells: [
      { question_key: "item:mc", participated: true, correct: true, auto_participated: true, changed: false, answer: "B", board_key: "" },
      { question_key: "item:syw", participated: true, correct: null, auto_participated: true, changed: false, answer: "", board_key: "run-1|solo:1" },
      { question_key: "item:syw2", participated: false, correct: null, auto_participated: false, changed: false, answer: "", board_key: "" } ] },
    { student_id: 2, name: "B", participation: { n: 1, of: 3 }, score: { n: 0, of: 1 }, cells: [
      { question_key: "item:mc", participated: false, correct: false, auto_participated: false, changed: false, answer: "", board_key: "" },
      { question_key: "item:syw", participated: true, correct: null, auto_participated: true, changed: false, answer: "", board_key: "run-1|solo:2" },
      { question_key: "item:syw2", participated: true, correct: null, auto_participated: true, changed: false, answer: "", board_key: "run-1|solo:2b" } ] },
  ],
};
globalThis.fetch = async (url, init = {}) => {
  calls.push([String(url), init.method || "GET", init.body || ""]);
  const body = String(url).includes("/explore?") ? data : { ok: true, canvas_view: { strokes: [{ id: "s1" }] }, feedback: "Old note" };
  return { ok: true, json: async () => body };
};
const { openExplore } = await import(pathToFileURL(explorePath).href);
await openExplore("7", { run_key: "run-1", label: "M1C1" });
for (let i = 0; i < 20; i++) await new Promise((r) => setTimeout(r, 5));
const fail = (m) => { console.error(m); process.exit(1); };
const explore = document.getElementById("ls-explore-dialog");
if (!explore || !explore.open) fail("explore did not open");
const headers = explore.all((e) => e.classList && e.classList.contains("ls-q-head-btn"));
if (headers.length !== 2) fail("expected two clickable SYW headers, got " + headers.length);
if (headers[0].title !== "Review each student's board") fail("header tooltip is wrong: " + headers[0].title);
headers[0].click();
for (let i = 0; i < 20; i++) await new Promise((r) => setTimeout(r, 5));
const dialog = document.getElementById("ls-review-dialog");
if (!dialog || !dialog.open) fail("panel did not open from the header");
const chips = dialog.all((e) => e.classList.contains("ls-chip"));
if (chips.length < 2) fail("chips should include both Show Your Work questions: " + chips.map((c) => c.textContent).join(","));
const current = dialog.all((e) => e.getAttribute("aria-current") === "true");
if (current.length !== 1 || !current[0].textContent.startsWith("A")) fail("header should open on the first student in the grid");
if (!calls.some(([u]) => u.includes("/lesson-slides/boards/run-1") && u.includes("solo"))) fail("board not read " + JSON.stringify(calls));
const back = dialog.all((e) => e.classList.contains("ls-review-back"))[0];
if (!back || back.textContent !== "Back to Explore") fail("Back to Explore button missing");
back.click();
for (let i = 0; i < 10; i++) await new Promise((r) => setTimeout(r, 5));
if (dialog.open) fail("Back to Explore did not close the panel");
if (!explore.open) fail("Explore should stay open after Back to Explore");

const boardCells = explore.all((e) => e.classList && e.classList.contains("ls-cell-board"));
if (!boardCells.length) fail("no SYW cells");
boardCells[boardCells.length - 1].click();
for (let i = 0; i < 20; i++) await new Promise((r) => setTimeout(r, 5));
const again = document.getElementById("ls-review-dialog");
if (!again || !again.open) fail("panel did not open from a SYW cell");
const who = again.all((e) => e.getAttribute("aria-current") === "true");
if (who.length !== 1 || !who[0].textContent.startsWith("B")) fail("cell click should open on that student");

const slides = (await import("node:fs")).readFileSync(slidesPath, "utf8");
if (slides.includes("ls-submissions") || slides.includes("openSubmissionDialog") || slides.includes("openSubmissions")) {
  fail("Submissions wiring is still in staff_lesson_slides.js");
}
console.log("ok", JSON.stringify(calls.map((c) => c[0])));
