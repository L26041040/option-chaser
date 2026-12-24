// V3.5-UX-02（#483）配置稿的「舊版」基準：用真的 app 畫現行劇本庫（電腦與手機），量手機卡片高度與每屏可見劇本數。
// 只用 mock API（零上游）。用法：
//   PLAYWRIGHT_CHROMIUM_PATH=/opt/pw-browsers/chromium node scripts/v35_library_old_layout.mjs docs/research/evidence/v35/ux-02
import { chromium, devices } from "playwright";
import fs from "node:fs";

const out = process.argv[2];
const sample = JSON.parse(fs.readFileSync("contracts/scenario_row_sample.json", "utf8"));
const SYMS = [["AAPL", 180, 12.4, 5.1], ["MSFT", 520, 8.0, null], ["NVDA", 210, null, 3.3], ["GOOG", 400, 4.2, 4.6],
              ["AMZN", 260, 9.9, 7.5], ["META", 900, null, null], ["COST", 1100, 2.2, 1.1], ["JPM", 330, 6.1, 6.0]];
const rows = SYMS.map(([symbol, target, call, spread], i) => ({
  ...sample, id: `s${i}`, symbol, target_price: target, target_month: "2027-09",
  latest_analyzed_at: "2026-12-18T14:30:00+00:00", best_return: Math.max(call ?? -1, spread ?? -1) > 0 ? Math.max(call ?? 0, spread ?? 0) : null,
  spot: target * 0.86, target_anchor: "2027-09-17", days_to_anchor: 270,
  analysis_state: "current", previous_result: null,
  family_returns: {
    "single-leg": call === null ? { state: "no_qualifying", return: null, strategy: null } : { state: "ok", return: call, strategy: "long-call" },
    "vertical-spread": spread === null ? { state: "no_qualifying", return: null, strategy: null } : { state: "ok", return: spread, strategy: "bull-call-spread" },
  },
}));

async function route(page) {
  await page.route("**/api/**", (r) => {
    const u = new URL(r.request().url()).pathname;
    if (u === "/api/auth/status") return r.fulfill({ json: { role: "superuser", logged_in: true } });
    if (u === "/api/scenarios") return r.fulfill({ json: rows });
    if (u.endsWith("/refresh-run")) return r.fulfill({ json: { results: [], remaining: [] } });
    return r.fulfill({ status: 200, json: {} });
  });
}

const browser = await chromium.launch({ executablePath: process.env.PLAYWRIGHT_CHROMIUM_PATH });
const result = {};
for (const [name, ctxOpts] of [
  ["mobile390", { ...devices["iPhone 13"], viewport: { width: 390, height: 844 }, deviceScaleFactor: 2 }],
  ["desktop1280", { viewport: { width: 1280, height: 800 }, deviceScaleFactor: 1 }],
]) {
  const ctx = await browser.newContext(ctxOpts);
  const page = await ctx.newPage();
  await route(page);
  await page.goto("http://localhost:4173/#/");
  await page.waitForSelector(".compact-card, .lib-row, .lib-table, [class*='scenario']", { timeout: 15000 }).catch(() => {});
  await page.waitForTimeout(600);
  const m = await page.evaluate(() => {
    const cards = [...document.querySelectorAll(".compact-card, .lib-row")];
    const hs = cards.map((c) => Math.round(c.getBoundingClientRect().height));
    return { n: cards.length, heights: hs, vh: window.innerHeight };
  });
  result[name] = m;
  await page.screenshot({ path: `${out}/old-${name}.png` });
  await ctx.close();
}
await browser.close();
fs.writeFileSync(`${out}/old-measure.json`, JSON.stringify(result, null, 1));
console.log(JSON.stringify(result));
