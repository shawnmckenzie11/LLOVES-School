/**
 * MCK-615: a real results_view closed:1 push makes every live card input inert.
 * Opens the student page at 390px, closes the question through the teacher
 * route, then taps every control and reports what stayed live. The config
 * path is local and is not printed.
 */
import { createRequire } from "node:module";
import { mkdirSync, readFileSync } from "node:fs";

const require = createRequire(import.meta.url);
const { chromium } = require("playwright-core");

const cfg = JSON.parse(readFileSync(process.argv[2], "utf8"));
const browser = await chromium.launch({
  executablePath: cfg.chrome,
  headless: true,
  args: ["--no-sandbox", "--disable-dev-shm-usage"],
});
const context = await browser.newContext({ viewport: { width: 390, height: 844 }, hasTouch: true });
await context.addCookies(
  Object.entries(cfg.cookies).map(([name, value]) => ({ name, value, url: cfg.base }))
);
const page = await context.newPage();
const errors = [];
// A CSP EvalError comes from a third-party script on some runners, not from
// the card code under test, so it is not counted.
page.on("pageerror", (err) => {
  if (!/Content Security Policy/.test(String(err))) errors.push(String(err).slice(0, 180));
});
if (cfg.shotDir) mkdirSync(cfg.shotDir, { recursive: true });

/**
 * Save one phone screenshot when a shot directory is configured.
 * @param {string} name File stem.
 */
async function shot(name) {
  if (cfg.shotDir) await page.screenshot({ path: `${cfg.shotDir}/${name}.png` });
}

/**
 * Report whether every control on the card is dead to a tap.
 * @returns {Promise<object>} Counts of controls that still respond.
 */
async function liveControls() {
  return page.evaluate(() => {
    const card = document.querySelector(".student-live-card");
    if (!card) return { card: false };
    const live = (node) =>
      node.getClientRects().length > 0 &&
      getComputedStyle(node).visibility !== "hidden" &&
      !node.closest("[inert]") &&
      getComputedStyle(node).pointerEvents !== "none" &&
      node.getAttribute("aria-disabled") !== "true" &&
      !node.disabled;
    const rows = [...card.querySelectorAll("[data-rank-id]")];
    const choices = [...card.querySelectorAll("[data-live-choice]")];
    const fields = [...card.querySelectorAll("input, textarea, select")];
    const submit = card.querySelector("[data-live-submit]");
    const tools = [...card.querySelectorAll(".qboard-slot button, .qboard-slot canvas")];
    return {
      card: true,
      rows: rows.length,
      liveRows: rows.filter(live).length,
      tabbableRows: rows.filter((r) => r.getAttribute("tabindex") === "0" && !r.closest("[inert]")).length,
      choices: choices.length,
      liveChoices: choices.filter(live).length,
      liveFields: fields.filter(live).length,
      liveBoardTools: tools.filter(live).length,
      submit: submit ? { disabled: Boolean(submit.disabled) } : null,
      status: card.dataset.liveCardStatus || "",
      locked: card.dataset.liveInputsLocked || "",
    };
  });
}

// The push only reaches a phone whose news stream is open, which a slow
// runner can take seconds to do. Close only after it is.
const newsStream = page.waitForResponse((res) => /\/api\/live\/session\/\d+\/events/.test(res.url()), {
  timeout: 30000,
});
await page.goto(`${cfg.base}${cfg.path}`, { waitUntil: "domcontentloaded" });
await page.locator(".student-live-card").first().waitFor({ timeout: 15000 });
await page.evaluate(() => document.querySelectorAll("dialog[open]").forEach((d) => d.close()));
await page.waitForTimeout(800);
// A student mid-answer: every row tapped, Submit lit.
const preRows = page.locator(".student-live-card [data-rank-id]");
for (let i = 0; i < (await preRows.count()); i += 1) {
  await preRows.nth(i).tap();
  await page.waitForTimeout(150);
}
const preChoices = page.locator(".student-live-card [data-live-choice]");
for (let i = 0; i < (await preChoices.count()); i += 1) {
  await preChoices.nth(i).tap();
  await page.waitForTimeout(150);
}
await page.waitForTimeout(500);
const before = await liveControls();
await shot("before-close");

await newsStream;
await page.waitForTimeout(500);

// Only the push may lock the card: no /state poll can repair it.
let stateBlocked = 0;
await page.route("**/api/student/state*", (route) => {
  if (route.request().method() === "GET") {
    stateBlocked += 1;
    return route.abort();
  }
  return route.continue();
});

// Real teacher close: the server emits the results_view closed:1 postcard.
const closed = await fetch(`${cfg.base}${cfg.closePath}`, {
  method: "POST",
  headers: { Cookie: cfg.teacherCookie, "Content-Type": "application/json" },
  body: "{}",
});
const closeStatus = closed.status;

const afterPush = await page
  .waitForFunction(
    () => {
      const card = document.querySelector(".student-live-card");
      return card && card.dataset.liveInputsLocked === "1";
    },
    null,
    { timeout: 10000 }
  )
  .then(() => true)
  .catch(() => false);
const closedState = await liveControls();
await shot("after-close");

// Tap everything that used to answer, then let two polls and a repaint pass.
const rows = page.locator(".student-live-card [data-rank-id]");
const rowCount = await rows.count();
for (let i = 0; i < rowCount; i += 1) {
  await rows.nth(i).tap({ force: true, timeout: 1000 }).catch(() => {});
}
const choices = page.locator(".student-live-card [data-live-choice]");
for (let i = 0; i < (await choices.count()); i += 1) {
  await choices.nth(i).tap({ force: true, timeout: 1000 }).catch(() => {});
}
await page.waitForTimeout(500);
const tapped = await liveControls();
await page.unroute("**/api/student/state*");
await page.waitForTimeout(cfg.settleMs || 4500);
const settled = await liveControls();
await shot("after-taps-and-polls");
await browser.close();
console.log(JSON.stringify({ errors, closeStatus, stateBlocked, before, afterPush, closedState, tapped, settled }));
