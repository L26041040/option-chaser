/**
 * V3.3（#449）機會頁畫面截圖：手機（iPhone 13 模擬）與桌面（1280×800）各幾張，供 Owner 驗收。
 * 用法：先 `npm run dev -- --host 127.0.0.1 --port 5173`，再
 *   env -u HTTPS_PROXY -u HTTP_PROXY NO_PROXY=127.0.0.1 PLAYWRIGHT_CHROMIUM_PATH=/opt/pw-browsers/chromium \
 *     node scripts/opportunity_v33_screens.mjs [輸出資料夾]
 * API 全部以 route 攔截回 `contracts/` 的後端樣本（不打任何真實後端、不用真密碼）。
 */
import { chromium, devices } from "@playwright/test";
import { mkdirSync, readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { resolve } from "node:path";

const out = resolve(process.argv[2] ?? "docs/research/evidence/v3.3/screens");
mkdirSync(out, { recursive: true });
const contract = (n) => JSON.parse(readFileSync(fileURLToPath(new URL(`../contracts/${n}`, import.meta.url)), "utf-8"));
const board = contract("opportunity_leaderboard_sample.json");
const detail = contract("opportunity_leaderboard_detail_sample.json");
const BUDGET = { used: 12, budget: 300, over_budget: false, budget_day: "2026-09-28", resume_at: null, label: "" };
const IDLE = { scan: null, last_published: null, budget: BUDGET, market_open: true, can_start: true, source: board.source };
const ALL = ["single-leg", "vertical-spread"];

const scanView = (over = {}) => ({
  scan_id: "s1", scope: "all", status: "running", step: "options", step_number: 3, steps_total: 5,
  step_label: "取得選擇權資料並計算策略", started_at: "2026-09-28T01:00:00Z", updated_at: "2026-09-28T01:00:30Z",
  published_at: null, finished_at: null, elapsed_seconds: 95, interrupt: null, v2: true, legacy: false,
  metrics: { analyst: { total: 503, done: 212, failed: 3, rate: 0.42 },
             options: { population: 9, valid: 7, rate: 0.78, provisional: true, items_total: 12, items_done: 9, pending: 3, by_state: {} },
             analyst_incomplete: true },
  work: { analyst: { total: 503, done: 212, failed: 3, remaining: 288, finished: false, block: null },
          options: { selected: 12, filtered: 200, done: 9, valid: 7, pending: 3, cooling: 0, block: null } },
  published: { consensus: 212, strategies: 7 }, pending: 291, cooling: { count: 0, earliest: null },
  can_continue: true, banner: null, ...over,
});

/** 各種單檔狀態並列的排行榜（系統推薦）。 */
function statesBoard() {
  const spread = board.picks.boards["vertical-spread"];
  const a = spread.entries[0];
  const clone = (symbol, name, patch) => ({ ...JSON.parse(JSON.stringify(a)), symbol, name, ...patch });
  const entries = [
    a,
    clone("BBB", "Bravo Corp", { state: "stale_strategy", rank_eligible: false, strategy_target_price: 118 }),
    clone("CCC", "Charlie Inc", { state: "update_failed", rank_eligible: true, computed_at: "2026-09-28T01:05:00Z" }),
    { ...spread.entries[1], symbol: "DDD", name: "Delta Ltd", state: "stale_strategy", rank_eligible: false, status: "queued", error: null, best: null },
    spread.entries[1],
  ];
  const boards = { ...board.picks.boards, "vertical-spread": { ...spread, entries, total: entries.length } };
  return { ...board, picks: { ...board.picks, boards } };
}

async function setup(page, { base = board, scan = IDLE } = {}) {
  await page.route("**/api/scenarios", (r) => r.fulfill({ json: [] }));
  await page.route("**/api/scenarios/refresh-run", (r) => r.fulfill({ json: { results: [], remaining: [] } }));
  await page.route("**/api/me/usage-summary", (r) => r.fulfill({ json: { active_scenarios: 0, max_active_scenarios: 10, quota_exempt: true,
    last_activity_at: null, best_return: null, best_return_symbol: null, best_return_strategy: null, best_return_target_month: null } }));
  await page.route("**/api/auth/status", (r) => r.fulfill({ json: { role: "superuser" } }));
  await page.route("**/api/strategy-policy", (r) => r.fulfill({ json: { catalog: [], enabled: ALL, default: ALL, updated_at: null } }));
  await page.route("**/api/settings", (r) => r.fulfill({ json: { market_data: { mode: "default", provider: null },
    historical_iv: { mode: "default", provider: null }, opportunity_search: { strategies: ALL, sort: "return" } } }));
  await page.route("**/api/opportunity/scan", (r) => r.fulfill({ json: scan }));
  await page.route("**/api/opportunity/leaderboard?*", (r) => {
    const fam = new URL(r.request().url()).searchParams.get("families")?.split(",") ?? ALL;
    const pick = (b) => Object.fromEntries(fam.map((f) => [f, b[f]]));
    r.fulfill({ json: { ...base, families: fam, watch: { ...base.watch, boards: pick(base.watch.boards) },
                        picks: { ...base.picks, boards: pick(base.picks.boards) } } });
  });
  await page.route("**/api/opportunity/leaderboard/*", (r) => r.fulfill({ json: detail }));
  await page.route("**/api/opportunity/watchlist", (r) => r.fulfill({ json: { items: base.watch.symbols.map((s) => ({
    symbol: s, added_at: null, name: null, in_sp500: false, in_refresh_scope: true, consensus: null })), limit: 30, source: base.source } }));
}

const browser = await chromium.launch({ executablePath: process.env.PLAYWRIGHT_CHROMIUM_PATH,
  args: ["--no-sandbox", "--disable-dev-shm-usage", "--no-proxy-server"] });

async function run(kind, contextOptions) {
  const ctx = await browser.newContext(contextOptions);
  const shot = async (page, name, full = true) => {
    await page.waitForTimeout(250);
    if (kind === "desktop") {
      const h = await page.evaluate(() => document.documentElement.scrollHeight);
      await page.screenshot({ path: `${out}/${kind}-${name}.png`,
        clip: { x: 0, y: 0, width: 1280, height: full ? Math.min(h, 3190) : 800 } });
    } else {
      await page.screenshot({ path: `${out}/${kind}-${name}.png`, fullPage: full });
    }
    console.log("saved", `${kind}-${name}.png`);
  };
  const open = async (page) => {
    await page.goto("http://127.0.0.1:5173/#/opportunity");
    await page.getByRole("region", { name: "系統推薦：Spread" }).waitFor();
  };
  const toggle = (page, sym) => page.locator(`li[data-symbol="${sym}"]`).first()
    .getByRole("button", { name: new RegExp(`(展開|收合) ${sym}`) }).click({ position: { x: 14, y: 10 } });

  // 1 列表：不展開就有 Trend Chart、最佳策略、加入關注與存成劇本
  let page = await ctx.newPage();
  await setup(page);
  await open(page);
  await shot(page, "1-list", kind === "desktop" ? false : true);
  // 2 第一層展開：券商資料為主，其他策略與資料品質收合（整條可點）
  await toggle(page, "AAA");
  await page.getByRole("region", { name: "AAA 展開明細" }).first().waitFor();
  await shot(page, "2-expanded");
  // 3 兩個收合區打開
  const detailEl = page.getByRole("region", { name: "AAA 展開明細" }).first();
  await detailEl.getByRole("button", { name: /其他合格策略/ }).click();
  await detailEl.getByRole("button", { name: /資料品質與詳細時間/ }).click();
  await shot(page, "3-folds-open");
  await page.close();

  // 4 圖上的互動讀數（不展開）
  page = await ctx.newPage();
  await setup(page);
  await open(page);
  const chart = page.locator('li[data-symbol="AAA"]').first().locator("svg.dispersion-trend-chart");
  const box = await chart.boundingBox();
  await chart.click({ position: { x: box.width * 0.6, y: box.height * 0.5 } });
  await shot(page, "4-chart-readout", false);
  await page.close();

  // 5 各種單檔狀態並列
  page = await ctx.newPage();
  await setup(page, { base: statesBoard() });
  await open(page);
  await page.getByRole("region", { name: "系統推薦：Spread" }).scrollIntoViewIfNeeded();
  await shot(page, "5-row-states", true);
  await page.close();
  await ctx.close();
}

const only = process.env.KIND;
if (!only || only === "mobile") await run("mobile", { ...devices["iPhone 13"] });
if (!only || only === "desktop") await run("desktop", { viewport: { width: 1280, height: 3200 }, deviceScaleFactor: 2 });
await browser.close();
