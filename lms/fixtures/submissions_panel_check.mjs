// MCK-549: the Submissions button opens the shared review panel (run by test_question_board_mck468).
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
  ],
  students: [
    { student_id: 1, name: "A", participation: { n: 1, of: 2 }, score: { n: 1, of: 1 }, cells: [
      { question_key: "item:mc", participated: true, correct: true, changed: false, answer: "B", board_key: "" },
      { question_key: "item:syw", participated: false, correct: null, changed: false, answer: "", board_key: "" } ] },
    { student_id: 2, name: "B", participation: { n: 1, of: 2 }, score: { n: 0, of: 1 }, cells: [
      { question_key: "item:mc", participated: false, correct: false, changed: false, answer: "", board_key: "" },
      { question_key: "item:syw", participated: true, correct: null, changed: false, answer: "", board_key: "run-1|solo:2" } ] },
  ],
};
globalThis.fetch = async (url, init = {}) => {
  calls.push([String(url), init.method || "GET", init.body || ""]);
  const body = String(url).includes("/explore?") ? data : { ok: true, canvas_view: { strokes: [] }, feedback: "Old note" };
  return { ok: true, json: async () => body };
};
const { openSubmissions } = await import(pathToFileURL(explorePath).href);
await openSubmissions("7", { run_key: "run-1", label: "M1C1" }, "item:syw");
for (let i = 0; i < 20; i++) await new Promise((r) => setTimeout(r, 5));
const dialog = document.getElementById("ls-review-dialog");
const fail = (m) => { console.error(m); process.exit(1); };
if (!dialog || !dialog.open) fail("panel did not open");
if (!calls.some(([u]) => u === "/api/classes/7/lesson-slides/explore?run_key=run-1")) fail("no explore read " + JSON.stringify(calls));
const chips = dialog.all((e) => e.classList.contains("ls-chip"));
if (chips.length !== 1 || !chips[0].textContent.includes("Q2")) fail("chips should be the Show Your Work question only");
const current = dialog.all((e) => e.getAttribute("aria-current") === "true");
if (current.length !== 1 || !current[0].textContent.startsWith("B")) fail("should open on the first student with a board");
if (!calls.some(([u]) => u === "/api/classes/7/lesson-slides/boards/run-1/solo%3A2" || u === "/api/classes/7/lesson-slides/boards/run-1%7Csolo%3A2")) fail("board not read " + JSON.stringify(calls));
const textarea = dialog.all((e) => e.tagName === "TEXTAREA")[0];
if (!textarea || textarea.value !== "Old note") fail("feedback box missing or not filled");
textarea.value = "Nice";
const send = dialog.all((e) => e.tagName === "BUTTON" && e.textContent === "Send feedback")[0];
send.click();
for (let i = 0; i < 5; i++) await new Promise((r) => setTimeout(r, 5));
const post = calls.find(([, m]) => m === "POST");
if (!post || !post[0].startsWith("/api/classes/7/lesson-slides/boards/") || JSON.parse(post[2]).text !== "Nice") fail("feedback post wrong " + JSON.stringify(post));
const slides = (await import("node:fs")).readFileSync(slidesPath, "utf8");
const handler = slides.match(/ls-submissions[\s\S]{0,400}?openSubmissionDialog\(row, sywQuestions\)/);
const opener = slides.match(/async function openSubmissionDialog[\s\S]{0,400}?import\("\.\/staff_lesson_explore\.js"\)[\s\S]{0,200}?openSubmissions\(/);
if (!handler || !opener) fail("Submissions button is not wired to openSubmissions");
console.log("ok", JSON.stringify(calls.map((c) => c[0])));
