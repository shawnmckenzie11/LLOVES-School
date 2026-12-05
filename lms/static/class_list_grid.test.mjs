/** MCK-610: newest-first columns, earlier chip, failed fetch does not retry. */
import fs from "node:fs";
import vm from "node:vm";
import { fileURLToPath } from "node:url";
import path from "node:path";

const here = path.dirname(fileURLToPath(import.meta.url));
const js = fs.readFileSync(path.join(here, "staff_ap.js"), "utf8");

function functionSource(name) {
  let start = js.indexOf(`\nfunction ${name}(`);
  if (start < 0) start = js.indexOf(`\nasync function ${name}(`);
  if (start < 0) throw new Error(`missing ${name}`);
  start += 1;
  const open = js.indexOf("{", js.indexOf(")", start));
  let depth = 0;
  for (let i = open; i < js.length; i += 1) {
    const ch = js[i];
    if (ch === "{") depth += 1;
    else if (ch === "}") {
      depth -= 1;
      if (depth === 0) return js.slice(start, i + 1);
    }
  }
  throw new Error(`unclosed ${name}`);
}

function fail(msg) {
  console.error(`FAIL: ${msg}`);
  process.exit(1);
}

function eq(got, want, msg) {
  const a = JSON.stringify(got);
  const b = JSON.stringify(want);
  if (a !== b) fail(`${msg}: got ${a}, want ${b}`);
}

const helpers = [
  "classListQuestionOrder",
  "classListEarlierCount",
  "classListEarlierChipLabel",
  "classListEarlierChipAria",
  "classListChipOverlaysGrid",
  "classListVisibleQuestionCount",
  "classListGridSignature",
  "syncClassListGrid",
]
  .map((name) => functionSource(name))
  .join("\n");

const questions = [1, 2, 3, 4, 5, 6, 7, 8, 9].map((number) => ({ number }));
const order = vm.runInNewContext(
  `${functionSource("classListQuestionOrder")}\nclassListQuestionOrder(questions).map((q) => q.number)`,
  { questions }
);
eq(order, [9, 8, 7, 6, 5, 4, 3, 2, 1], "newest-first order");
eq(vm.runInNewContext(`${functionSource("classListEarlierCount")}\nclassListEarlierCount(9, 3)`, {}), 6, "chip count at fit 3");
eq(
  vm.runInNewContext(`${functionSource("classListEarlierChipLabel")}\nclassListEarlierChipLabel(6)`, {}),
  "+6 earlier",
  "chip label"
);
eq(
  vm.runInNewContext(`${functionSource("classListEarlierChipAria")}\nclassListEarlierChipAria(6)`, {}),
  "Show 6 earlier questions",
  "chip aria-label"
);
eq(
  vm.runInNewContext(`${functionSource("classListEarlierCount")}\nclassListEarlierCount(9, 3, 3)`, {}),
  3,
  "chip count after a window scroll"
);
{
  const src = [functionSource("classListChipOverlaysGrid"), functionSource("classListVisibleQuestionCount")].join("\n");
  const ctx = { CLASS_LIST_Q_STEP_PX: 64 };
  eq(vm.runInNewContext(`${src}\nclassListChipOverlaysGrid(275, 9, 72, 64)`, ctx), true, "chip overlays the grid when 3 columns still fit");
  eq(vm.runInNewContext(`${src}\nclassListVisibleQuestionCount(275, 9, 72, 64)`, ctx), 3, "three columns at the 540px mid band");
  eq(vm.runInNewContext(`${src}\nclassListChipOverlaysGrid(105, 9, 72, 64)`, ctx), false, "chip leaves the grid at a 390px mid band");
  eq(vm.runInNewContext(`${src}\nclassListVisibleQuestionCount(105, 9, 72, 64)`, ctx), 1, "one column stays visible at 390px");
}

const calls = [];
const ctx = {
  classListGrid: { sig: null, questions: [], byId: new Map() },
  classListGridBusy: false,
  classListGridAgain: false,
  lastLiveItems: [{ id: 11, status: "closed" }],
  liveSessionId: 9,
  readLiveSessionId: () => 9,
  classListIsOpen: () => true,
  renderAttendanceList() {},
  async api(url) {
    calls.push(url);
    const err = new Error("forbidden");
    err.status = 403;
    throw err;
  },
};
vm.createContext(ctx);
vm.runInContext(helpers, ctx);
await ctx.syncClassListGrid();
eq(calls.length, 1, "first failed fetch is attempted");
if (ctx.classListGrid.sig !== "11") fail(`sig after 403: ${ctx.classListGrid.sig}`);
await ctx.syncClassListGrid();
await ctx.syncClassListGrid();
eq(calls.length, 1, "failed 403 does not retry on later /state ticks");
await ctx.syncClassListGrid(true);
eq(calls.length, 2, "drawer open (force) refetches after a failure");
ctx.lastLiveItems = [
  { id: 11, status: "closed" },
  { id: 12, status: "closed" },
];
await ctx.syncClassListGrid();
eq(calls.length, 3, "a new closed question refetches after a failure");

console.log("ok");
