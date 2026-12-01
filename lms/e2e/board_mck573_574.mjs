/**
 * MCK-573 / MCK-574 phone screenshots (390x844).
 */
import { createRequire } from "node:module";
import { readFileSync } from "node:fs";

const require = createRequire(import.meta.url);
const { chromium } = require("playwright-core");

const cfg = JSON.parse(readFileSync(process.argv[2], "utf8"));
const browser = await chromium.launch({
  executablePath: cfg.chrome,
  headless: true,
  args: ["--no-sandbox", "--disable-dev-shm-usage"],
});
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

const context = await browser.newContext({
  viewport: { width: 390, height: 844 },
  deviceScaleFactor: 2,
});
await context.addCookies(
  Object.entries(cfg.cookies).map(([name, value]) => ({
    name,
    value,
    url: cfg.base,
  })),
);
const page = await context.newPage();
await page.goto(`${cfg.base}${cfg.path}`, { waitUntil: "domcontentloaded" });
await page.locator(".qboard-slot canvas.student-canvas").first().waitFor({ timeout: 20000 });
await sleep(800);

const stage = page.locator(".qboard-phone .live-canvas-stage").first();
await stage.screenshot({ path: `${cfg.out}/toolbar-390.png` });

const hasPicture = await page.evaluate(() =>
  Boolean(document.querySelector('[data-tool="picture"]'))
);
const hasChange = await page.evaluate(() =>
  Boolean(document.querySelector(".qboard-change"))
);

console.log(
  JSON.stringify({
    hasPicture,
    hasChange,
    width: 390,
    height: 844,
  })
);

await context.close();
await browser.close();