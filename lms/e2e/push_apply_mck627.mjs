/**
 * MCK-627: phones paint a teacher or teammate change from the push.
 *
 * Two teammate phones (390px) on a real local server. Reports, per phase,
 * the student /state calls each phone made, the time from the change to
 * the new screen, and a digest of every live card next to the digest of
 * a fresh page load (the /state path). The config path is local and is
 * not printed. Synthetic roster labels only.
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
const errors = [];
const report = { errors, phases: {} };
if (cfg.shotDir) mkdirSync(cfg.shotDir, { recursive: true });

const STATE = /\/api\/student\/state(\?|$)/;
const EVENTS = /\/api\/live\/session\/\d+\/events/;

/** One phone: its own cookies, page, and /state counter. */
async function phone(name) {
  const context = await browser.newContext({ viewport: { width: 390, height: 844 }, hasTouch: true });
  await context.addCookies(
    Object.entries(cfg.phones[name].cookies).map(([key, value]) => ({ name: key, value, url: cfg.base }))
  );
  const page = await context.newPage();
  const seat = { name, context, page, state: 0 };
  page.on("pageerror", (err) => {
    if (!/Content Security Policy/.test(String(err))) errors.push(`${name}: ${String(err).slice(0, 180)}`);
  });
  page.on("request", (req) => {
    if (req.method() === "GET" && STATE.test(req.url())) seat.state += 1;
  });
  seat.lastState = [];
  page.on("response", async (res) => {
    if (!STATE.test(res.url())) return;
    try {
      const body = await res.json();
      seat.lastState.push({
        url: res.url().replace(/^[^?]*/, ""),
        unchanged: Boolean(body.unchanged),
        turns: (body.active_questions || []).map((row) => row.group_submit?.turns?.can_place ?? null),
      });
    } catch {}
  });
  const stream = page.waitForResponse((res) => EVENTS.test(res.url()), { timeout: 30000 });
  await page.goto(`${cfg.base}${cfg.phones[name].path}`, { waitUntil: "domcontentloaded" });
  await page.locator(".student-live-card").first().waitFor({ timeout: 15000 });
  await page.evaluate(() => document.querySelectorAll("dialog[open]").forEach((d) => d.close()));
  await stream;
  return seat;
}

/** Cards as the student sees them: text, status, and which buttons answer. */
function digest(page) {
  return page.evaluate(() => {
    const stack = document.getElementById("me-answered-stack");
    const cards = [...document.querySelectorAll(".student-live-card")]
      .filter((card) => card.getClientRects().length > 0)
      .map((card) => ({
        id: card.dataset.liveCardId || "",
        status: card.dataset.liveCardStatus || "",
        locked: card.dataset.liveInputsLocked || "",
        text: card.innerText.replace(/\s+/g, " ").trim(),
        buttons: [...card.querySelectorAll("button")]
          .filter((b) => b.getClientRects().length > 0)
          .map((b) => [b.textContent.replace(/\s+/g, " ").trim(), Boolean(b.disabled) || b.getAttribute("aria-disabled") === "true"]),
      }))
      .sort((a, b) => a.id.localeCompare(b.id));
    if (stack && stack.getClientRects().length) {
      cards.push({ id: "answered-stack", text: stack.innerText.replace(/\s+/g, " ").trim() });
    }
    return cards;
  });
}

/**
 * The same open pages after each takes a full /state: the teacher makes
 * one class-wide write (same stage), every phone rebuilds in its bucket.
 */
async function rebuiltDigest(...seats) {
  const before = seats.map((seat) => seat.state);
  await teacher(cfg.teacherStatePath, { stage: "round" });
  for (let i = 0; i < seats.length; i += 1) {
    const t0 = Date.now();
    while (seats[i].state <= before[i] && Date.now() - t0 < 10000) await seats[i].page.waitForTimeout(100);
  }
  await seats[0].page.waitForTimeout(1200);
  const out = {};
  for (const seat of seats) out[seat === a ? "a" : "b"] = await digest(seat.page);
  return out;
}

/** The same student's screen from a fresh load (one /state, no pushes). */
async function freshDigest(seat) {
  const page = await seat.context.newPage();
  await page.goto(`${cfg.base}${cfg.phones[seat.name].path}`, { waitUntil: "domcontentloaded" });
  await page.waitForTimeout(1500);
  await page.evaluate(() => document.querySelectorAll("dialog[open]").forEach((d) => d.close()));
  const out = await digest(page);
  await page.close();
  return out;
}

async function teacher(path, body = {}, method = "POST") {
  const res = await fetch(`${cfg.base}${path}`, {
    method,
    headers: { Cookie: cfg.teacherCookie, "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  return res.status;
}

async function shot(seat, name) {
  if (!cfg.shotDir) return;
  await seat.page.evaluate(() => {
    // Synthetic labels only; still blank the header name for the shot.
    document.querySelectorAll(".student-name, [data-student-name]").forEach((n) => (n.textContent = "Student"));
  });
  await seat.page.screenshot({ path: `${cfg.shotDir}/${name}.png` });
}

/**
 * Poll ``test`` with ``page.evaluate`` (a function, not a string). Playwright's
 * waitForFunction stringifies the predicate and evals it, which CSP
 * ``script-src 'self'`` (no unsafe-eval) blocks.
 */
async function until(page, test, arg, timeout, polling) {
  const deadline = Date.now() + timeout;
  while (Date.now() < deadline) {
    if (await page.evaluate(test, arg)) return;
    await page.waitForTimeout(polling);
  }
  throw new Error("timed out waiting for the screen to change");
}

/** Wait until ``test`` is true in the page; return ms from ``t0``. */
async function changeMs(seat, t0, test, arg) {
  await until(seat.page, test, arg, 10000, 16);
  return Date.now() - t0;
}

/** Wait until a phone has no refetch pending and its stream is continuous. */
async function settle(...seats) {
  const ready = () => {
    const snap = window.__llovesStampChain?.snapshot?.();
    return Boolean(snap && snap.continuous && !snap.refetchPending);
  };
  for (const seat of seats) {
    await until(seat.page, ready, null, 15000, 100).catch(() => {});
  }
}

/** Wait until no phone has called /state for 3.5 s. */
async function quiet(...seats) {
  let last = seats.map((seat) => seat.state);
  let since = Date.now();
  const t0 = Date.now();
  while (Date.now() - since < 3500 && Date.now() - t0 < 20000) {
    await seats[0].page.waitForTimeout(250);
    const now = seats.map((seat) => seat.state);
    if (now.some((n, i) => n !== last[i])) {
      last = now;
      since = Date.now();
    }
  }
}

// Longest gap between a streaming phone's safety /state polls: the 60 s
// quiet-backoff cap (QUIET_POLL_CAP_STREAM_MS) plus up to 20% jitter.
const SAFETY_POLL_WAIT_MS = 75000;

/**
 * MCK-659: wait until each phone has just made its periodic safety /state
 * poll, so the next one is a full poll interval away and cannot land inside
 * the turns window below (it did on #620 shard 3: mover 1, unchanged reply).
 * With the stream open the safety poll runs every 20-24 s, stretched by the
 * quiet backoff up to 60 s plus jitter; without a stream it is about 4 s.
 * Throws if a phone makes no /state call within SAFETY_POLL_WAIT_MS.
 */
async function afterSafetyPoll(...seats) {
  const start = seats.map((seat) => seat.state);
  const t0 = Date.now();
  while (seats.some((seat, i) => seat.state === start[i])) {
    if (Date.now() - t0 >= SAFETY_POLL_WAIT_MS) {
      const missing = seats.filter((seat, i) => seat.state === start[i]).map((seat) => seat.name);
      throw new Error(`no safety /state poll from ${missing.join(", ")} within ${SAFETY_POLL_WAIT_MS / 1000} s`);
    }
    await seats[0].page.waitForTimeout(50);
  }
}

/** Run one phase; a failure is recorded with both phones' cards. */
async function phase(name, fn) {
  try {
    await fn();
  } catch (err) {
    errors.push(`${name}: ${String(err && err.message ? err.message : err).split("\n")[0].slice(0, 200)}`);
    const chain = (seat) => seat.page.evaluate(() => window.__llovesStampChain?.snapshot?.() || null).catch(() => null);
    report.phases[`${name}_debug`] = {
      a: await digest(a.page).catch(() => null),
      b: await digest(b.page).catch(() => null),
      chainA: await chain(a),
      chainB: await chain(b),
    };
  }
}

const a = await phone("S1");
const b = await phone("S2");
// Whose turn it is follows who is here; the first load ran before the
// teammate arrived, so load both once more now that both are present.
for (const seat of [a, b]) {
  const stream = seat.page.waitForResponse((res) => EVENTS.test(res.url()), { timeout: 30000 });
  await seat.page.reload({ waitUntil: "domcontentloaded" });
  await seat.page.locator(".student-live-card").first().waitFor({ timeout: 15000 });
  await stream;
}
await a.page.waitForTimeout(2500);

// Phase A: Take-turns rank. Whoever's turn it is places one spot.
await phase("turns", async () => {
  const [mover, watcher] = [a, b];
  await settle(a, b);
  // A fresh stream's replayed publish postcard used to repaint a bare
  // card over /state (greyed turn buttons). It is skipped now.
  report.turnButtonsLive = await mover.page.locator("[data-rank-turn]:not([disabled])").count();
  const spotsBefore = await watcher.page.locator("[data-rank-turns] li, [data-rank-turns] [data-spot]").allInnerTexts();
  await afterSafetyPoll(a, b);
  report.turnButtonsLiveAfterPoll = await mover.page.locator("[data-rank-turn]:not([disabled])").count();
  const before = { [a.name]: a.state, [b.name]: b.state };
  // MCK-659: read the watcher's text before the tap. The push can paint
  // within 60-80 ms, so a read after the tap can already be the new text.
  const turnsBefore = (await watcher.page.locator("[data-rank-turns]").first().innerText()).replace(/\s+/g, " ");
  const t0 = Date.now();
  await mover.page.locator("[data-rank-turn]").first().tap();
  const ms = await changeMs(
    watcher,
    t0,
    (prev) => {
      const block = document.querySelector("[data-rank-turns]");
      return block && block.innerText.replace(/\s+/g, " ") !== prev;
    },
    turnsBefore
  );
  await watcher.page.waitForTimeout(1200);
  const pushed = { watcher: await digest(watcher.page), mover: await digest(mover.page) };
  const stateCalls = { watcher: watcher.state - before[watcher.name], mover: mover.state - before[mover.name] };
  await shot(watcher, "mck627-group-turn-push-390");
  report.phases.turns = {
    ms,
    stateCalls,
    spotsBefore: spotsBefore.length,
    pushed,
    fresh: { watcher: await freshDigest(watcher), mover: await freshDigest(mover) },
    counts: await watcher.page.evaluate(() => window.__llovesPushCounts?.snapshot?.() || null),
  };
  await teacher(cfg.rankClosePath);
  await a.page.waitForTimeout(1500);
});

// Phase B: individual MC. S1 answers, S2 does not. Close, then reveal.
await phase("mc", async () => {
  await teacher(cfg.mcPublishPath, { publish_mode: "individual" });
  await a.page.locator("[data-live-choice]").first().waitFor({ timeout: 10000 });
  await b.page.locator("[data-live-choice]").first().waitFor({ timeout: 10000 });
  await a.page.locator("[data-live-choice]").first().tap();
  const submit = a.page.locator('.student-live-card [data-live-submit]:not([disabled])');
  if (await submit.count()) await submit.first().tap();
  await a.page.waitForTimeout(1500);
  await settle(a, b);
  const before = { a: a.state, b: b.state };
  const t0 = Date.now();
  const closeStatus = await teacher(cfg.mcClosePath);
  // Locked: no card for this item still takes input (an answered card
  // may sit in the hidden answered stack instead of the main panel).
  const locked = (seat) =>
    changeMs(
      seat,
      t0,
      (id) =>
        [...document.querySelectorAll(`[data-live-card-id="${id}"]`)].every(
          (c) => c.dataset.liveInputsLocked === "1" || c.dataset.liveCardStatus === "closed"
        ) && !document.querySelector(`[data-live-card-id="${id}"] [data-live-choice]:not([disabled])`),
      cfg.mcId
    );
  const closeMs = { a: await locked(a), b: await locked(b) };
  const afterClose = { a: a.state - before.a, b: b.state - before.b };
  // Reveal. The answered phone must never show the class answer before its
  // own result: sample its card until the jittered /state lands.
  const t1 = Date.now();
  const samples = [];
  const sampler = (async () => {
    for (let i = 0; i < 120; i += 1) {
      samples.push(await digest(a.page));
      await a.page.waitForTimeout(50);
    }
  })();
  const cardText = (id) => document.querySelector(`[data-live-card-id="${id}"]`)?.innerText || "";
  const bBefore = await b.page.evaluate(cardText, cfg.mcId);
  const revealStatus = await teacher(cfg.mcSettingsPath, { show_answer: true }, "PATCH");
  const revealMs = {
    b: await changeMs(b, t1, ([id, prev]) => (document.querySelector(`[data-live-card-id="${id}"]`)?.innerText || "") !== prev, [cfg.mcId, bBefore]).catch(() => null),
  };
  await sampler;
  await b.page.waitForTimeout(800);
  const pushed = { a: await digest(a.page), b: await digest(b.page) };
  const stateCalls = { a: a.state - before.a, b: b.state - before.b };
  await shot(b, "mck627-mc-close-reveal-push-390");
  await shot(a, "mck627-mc-reveal-own-score-390");
  report.phases.mc = {
    closeStatus,
    revealStatus,
    closeMs,
    revealMs,
    afterClose,
    stateCalls,
    samples: samples.map((s) => s.map((c) => c.text)),
    pushed,
    rebuilt: await rebuiltDigest(a, b),
  };
  // Minimize carries the class part: both phones paint it, no /state, and
  // their screens match a rebuild.
  await quiet(a, b);
  await settle(a, b);
  const mBefore = { a: a.state, b: b.state };
  const tm = Date.now();
  const prev = await b.page.evaluate(() => document.body.innerText);
  const minStatus = await teacher(cfg.mcSettingsPath, { students_minimized: true }, "PATCH");
  const minMs = await changeMs(b, tm, (old) => document.body.innerText !== old, prev).catch(() => null);
  await b.page.waitForTimeout(1500);
  report.phases.minimize = {
    status: minStatus,
    ms: minMs,
    stateCalls: { a: a.state - mBefore.a, b: b.state - mBefore.b },
    pushed: { a: await digest(a.page), b: await digest(b.page) },
    chain: await b.page.evaluate(() => window.__llovesStampChain?.snapshot?.() || null),
    rebuilt: await rebuiltDigest(a, b),
  };
});

// Phase C: the teacher hides questions, then shows them again.
await phase("hide", async () => {
  await teacher(cfg.numPublishPath, { publish_mode: "individual" });
  await b.page.locator('.student-live-card input[type="number"]').first().waitFor({ timeout: 10000 });
  const screen = () => document.body.innerText;
  const counts = (seat) => seat.page.evaluate(() => window.__llovesPushCounts?.snapshot?.() || null);
  const step = async (mode) => {
    await quiet(a, b);
    await settle(a, b);
    const before = { a: a.state, b: b.state };
    const prev = await b.page.evaluate(screen);
    const t0 = Date.now();
    await teacher(cfg.teacherStatePath, { student_view: { questions: mode } });
    const ms = await changeMs(b, t0, (old) => document.body.innerText !== old, prev).catch(() => null);
    await b.page.waitForTimeout(1500);
    return {
      ms,
      stateCalls: { a: a.state - before.a, b: b.state - before.b },
      pushed: { a: await digest(a.page), b: await digest(b.page) },
      counts: await counts(b),
      rebuilt: await rebuiltDigest(a, b),
    };
  };
  report.phases.hide = { hide: await step("none"), show: await step("student") };
});

// Phase D: a numeric answer is half typed when this phone's stream drops
// and the tape moves past it. The reconnect asks for one full /state, the
// muted "Updating…" shows after ~2 s, and the typed value and focus stay.
await phase("resync", async () => {
  await quiet(a, b);
  const field = b.page.locator('.student-live-card input[type="number"]').first();
  await field.waitFor({ timeout: 10000 });
  await field.tap();
  await field.fill("42");
  const typed = await b.page.evaluate(() => ({
    value: document.querySelector('.student-live-card input[type="number"]')?.value || "",
    focused: document.activeElement?.matches?.('.student-live-card input[type="number"]') || false,
  }));
  let aborted = 0;
  await b.page.route(EVENTS, (route) => {
    aborted += 1;
    return route.abort();
  });
  // Wait for the held stream to end (25 s hold) and the retry to fail.
  const t0 = Date.now();
  while (!aborted && Date.now() - t0 < 40000) await b.page.waitForTimeout(250);
  // The test runner appends staff-only postcards past the ring while
  // this phone's stream is down, so nothing on its screen changes.
  console.log("BURST");
  await new Promise((resolve) => process.stdin.once("data", resolve));
  await b.page.route(STATE, async (route) => {
    await new Promise((r) => setTimeout(r, 3500));
    return route.continue();
  });
  await b.page.unroute(EVENTS);
  const shown = await b.page
    .locator("#student-updating")
    .waitFor({ state: "visible", timeout: 30000 })
    .then(() => true)
    .catch(() => false);
  await shot(b, "mck627-mid-resync-390");
  const mid = await b.page.evaluate(() => ({
    value: document.querySelector('.student-live-card input[type="number"]')?.value || "",
    focused: document.activeElement?.matches?.('.student-live-card input[type="number"]') || false,
  }));
  await b.page.unroute(STATE);
  const gone = await b.page
    .locator("#student-updating")
    .waitFor({ state: "hidden", timeout: 15000 })
    .then(() => true)
    .catch(() => false);
  const after = await b.page.evaluate(() => ({
    value: document.querySelector('.student-live-card input[type="number"]')?.value || "",
    focused: document.activeElement?.matches?.('.student-live-card input[type="number"]') || false,
    counts: window.__llovesPushCounts?.snapshot?.() || null,
  }));
  report.phases.resync = { typed, aborted, shown, gone, mid, after };
});

await browser.close();
console.log(JSON.stringify(report));
process.exit(0);
