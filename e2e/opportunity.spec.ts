/**
 * 機會頁 e2e（V3-05／#414，取代 OS-05／#394 的搜尋頁流程）。手機（iPhone）與
 * 桌面（Desktop）兩個 project 都跑這一份（`playwright.config.ts`）。API 全部以
 * route 攔截回 `contracts/` 的後端樣本——不打任何真實後端。
 *
 * 主流程：從導覽進頁 → 我的關注在上、系統推薦在下 → 每個策略類型一張排行榜 →
 * 展開看引擎保留的合格策略與共識明細 → 存成劇本 → 看劇本；另測取消勾選、星號
 * 加入關注、緊急關閉、後端 403、Normal 直接打網址、分析師資料（進階）的更新
 * 流程，以及兩種寬度都沒有水平捲動。頁面上沒有任何「搜尋選擇權」按鈕。
 */
import { expect, test, type Locator, type Page } from "@playwright/test";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

function contract(name: string): any {
  return JSON.parse(readFileSync(
    fileURLToPath(new URL(`../contracts/${name}`, import.meta.url)), "utf-8"));
}

const consensus = contract("opportunity_consensus_sample.json");
const board = contract("opportunity_leaderboard_sample.json");
const boardDetail = contract("opportunity_leaderboard_detail_sample.json");
const sampleRow = contract("scenario_row_sample.json");
const refreshStatus = contract("opportunity_consensus_status_sample.json");
const refreshUpdate = contract("opportunity_consensus_update_sample.json");
// V3.1（#421）：Butterfly 全站停用，排行榜只剩全域政策啟用的兩個類型。
const ALL = ["single-leg", "vertical-spread"];

const isDesktop = () => test.info().project.name === "Desktop";

async function noHorizontalScroll(page: Page) {
  expect(await page.evaluate(
    () => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
}

/** 排行榜只回勾選的類型（後端同一行為）。 */
function boardFor(url: string, base = board) {
  const fam = new URL(url).searchParams.get("families")?.split(",") ?? ALL;
  const pick = (boards: Record<string, unknown>) =>
    Object.fromEntries(fam.map((f) => [f, boards[f]]));
  return { ...base, families: fam,
           watch: { ...base.watch, boards: pick(base.watch.boards) },
           picks: { ...base.picks, boards: pick(base.picks.boards) } };
}

interface Hits { search: number; leaderboard: string[]; settingsPut: unknown[];
                 watchPost: unknown[]; consensus: number }

async function routeBase(page: Page, role: "normal" | "superuser" | "superadmin",
                         base = board): Promise<Hits> {
  const hits: Hits = { search: 0, leaderboard: [], settingsPut: [], watchPost: [], consensus: 0 };
  await page.route("**/api/scenarios", (route) => route.fulfill({ json: [] }));
  await page.route("**/api/scenarios/refresh-run", (route) =>
    route.fulfill({ json: { results: [], remaining: [] } }));
  await page.route("**/api/me/usage-summary", (route) =>
    route.fulfill({ json: {
      active_scenarios: 0, max_active_scenarios: 10, quota_exempt: role !== "normal",
      last_activity_at: null, best_return: null, best_return_symbol: null,
      best_return_strategy: null, best_return_target_month: null,
    } }));
  await page.route("**/api/auth/status", (route) => route.fulfill({ json: { role } }));
  await page.route("**/api/settings", (route) => {
    const put = route.request().method() === "PUT";
    const body = put ? route.request().postDataJSON() : null;
    if (put) hits.settingsPut.push(body);
    return route.fulfill({ json: {
      market_data: { mode: "default", provider: null },
      historical_iv: { mode: "default", provider: null },
      opportunity_search: { strategies: body?.opportunity_search?.strategies ?? ALL,
                            sort: body?.opportunity_search?.sort ?? "return" } } });
  });
  await page.route("**/api/opportunity/search", (route) => {
    hits.search += 1;
    return route.fulfill({ status: 500, json: { detail: "不該被呼叫" } });
  });
  await page.route("**/api/opportunity/leaderboard?*", (route) => {
    hits.leaderboard.push(route.request().url());
    return route.fulfill({ json: boardFor(route.request().url(), base) });
  });
  await page.route("**/api/opportunity/leaderboard/*", (route) =>
    route.fulfill({ json: boardDetail }));
  await page.route("**/api/opportunity/watchlist", (route) => {
    if (route.request().method() === "POST") hits.watchPost.push(route.request().postDataJSON());
    return route.fulfill({ status: route.request().method() === "POST" ? 201 : 200, json: {
      items: base.watch.symbols.map((s: string) => ({ symbol: s, added_at: null, name: null,
                                                      in_sp500: false, in_refresh_scope: true,
                                                      consensus: null })),
      limit: 30, source: base.source } });
  });
  await page.route("**/api/opportunity/consensus", (route) => {
    hits.consensus += 1;
    return route.fulfill({ json: consensus });
  });
  await page.route("**/api/opportunity/consensus/status", (route) =>
    route.fulfill({ json: refreshStatus }));
  return hits;
}

async function openFromNav(page: Page) {
  await page.goto("/");
  const nav = isDesktop()
    ? page.getByRole("navigation", { name: "主導覽" })
    : page.getByRole("navigation", { name: "主要導覽" });
  await nav.getByRole("link", { name: /機會/ }).click();
  await expect(page).toHaveURL(/#\/opportunity$/);
  await expect(page.getByRole("heading", { name: "機會", exact: true })).toBeVisible();
}

test("SU：導覽進頁 → 關注在上、推薦在下 → 每類型一張排行榜 → 展開 → 存成劇本 → 看劇本", async ({ page }) => {
  const hits = await routeBase(page, "superuser");
  const created = { ...sampleRow, id: "opp-new", symbol: "AAA", target_price: 120,
                    target_month: "2027-09", latest_analyzed_at: null, best_return: null };
  const posted: unknown[] = [];
  await page.route("**/api/scenarios", (route) => {
    if (route.request().method() === "POST") {
      posted.push(route.request().postDataJSON());
      return route.fulfill({ status: 201, json: created });
    }
    return route.fulfill({ json: posted.length ? [created] : [] });
  });
  await page.route("**/api/scenarios/opp-new", (route) =>
    route.fulfill({ json: { ...created, latest_result: null } }));

  await openFromNav(page);
  await expect(page.getByRole("banner", { name: "機會頁首" })
    .getByText("測試資料，非真實市場資料")).toBeVisible();
  await expect(page.getByRole("button", { name: /搜尋選擇權/ })).toHaveCount(0);

  const watch = page.getByRole("region", { name: "我的關注", exact: true });
  const picks = page.getByRole("region", { name: "系統推薦", exact: true });
  await expect(picks).toBeVisible();
  const wBox = (await watch.boundingBox())!;
  const pBox = (await picks.boundingBox())!;
  expect(wBox.y + wBox.height).toBeLessThanOrEqual(pBox.y + 1);
  for (const name of ["Call / Put", "Spread"]) {
    await expect(picks.getByRole("region", { name: `系統推薦：${name}` })).toBeVisible();
    await expect(watch.getByRole("region", { name: `我的關注：${name}` })).toBeVisible();
  }

  const fly = picks.getByRole("region", { name: "系統推薦：Spread" });
  const aaa = fly.locator('li[data-symbol="AAA"]');
  await expect(aaa.getByLabel("成本")).toContainText("$81.00／口");
  await expect(aaa.getByLabel("最大損失")).toContainText("／口");
  await expect(aaa).not.toContainText("分歧");
  await expect(fly.locator('li[data-symbol="EEE"]')).toContainText("失敗");
  await noHorizontalScroll(page);

  // 手機：一列收成緊湊的三行，不是大卡片。
  if (!isDesktop()) {
    const h = (await aaa.locator(".lb-main").boundingBox())!.height;
    expect(h).toBeLessThan(180);
  }

  await aaa.getByRole("button", { name: /展開 AAA/ }).click();
  await expect(fly.getByText(/引擎已分析的合格策略（顯示 \d+／保留 \d+）/)).toBeVisible();
  await expect(fly.getByText("分析師分歧率")).toBeVisible();
  await noHorizontalScroll(page);

  await aaa.getByRole("button", { name: /^把 AAA .* 存成劇本$/ }).first().click();
  const link = aaa.getByRole("link", { name: "看劇本" });
  await expect(link).toBeVisible();
  expect(posted).toEqual([board.picks.boards["vertical-spread"].entries[0].best.scenario]);
  await link.click();
  await expect(page).toHaveURL(/#\/s\/opp-new$/);
  expect(hits.search).toBe(0);
});

test("取消勾選一個策略類型：那張排行榜消失、只要其他類型、存回設定", async ({ page }) => {
  const hits = await routeBase(page, "superuser");
  await page.goto("/#/opportunity");
  const picks = page.getByRole("region", { name: "系統推薦", exact: true });
  await expect(picks.getByRole("region", { name: "系統推薦：Spread" })).toBeVisible();
  await expect(page.getByRole("checkbox", { name: "Butterfly" })).toHaveCount(0);   // 全站停用
  await page.getByRole("checkbox", { name: "Spread" }).click();
  await expect(picks.getByRole("region", { name: "系統推薦：Spread" })).toHaveCount(0);
  await expect(picks.getByRole("region", { name: "系統推薦：Call / Put" })).toBeVisible();
  expect(hits.leaderboard.at(-1)).toContain("families=single-leg");
  expect(hits.leaderboard.at(-1)).not.toContain("vertical-spread");
  await expect.poll(() => hits.settingsPut.length).toBe(1);
  expect((hits.settingsPut[0] as any).opportunity_search)
    .toEqual({ strategies: ["single-leg"] });
  await noHorizontalScroll(page);
});

test("系統推薦的星號：加入我的關注、重讀排行榜", async ({ page }) => {
  const hits = await routeBase(page, "superuser");
  await page.goto("/#/opportunity");
  const fly = page.getByRole("region", { name: "系統推薦：Spread" });
  const before = hits.leaderboard.length;
  await fly.getByRole("button", { name: "把 EEE 加入我的關注" }).click();
  await expect.poll(() => hits.watchPost).toEqual([{ symbol: "EEE" }]);
  await expect.poll(() => hits.leaderboard.length).toBeGreaterThan(before);
});

test("緊急關閉：說明分析師資料來源已關閉，不顯示系統推薦", async ({ page }) => {
  const off = { ...board, source: { configured: false, name: null, is_fixture: false } };
  const hits = await routeBase(page, "superadmin", off);
  await page.goto("/#/opportunity");
  await expect(page.getByRole("heading", { name: "分析師資料來源已關閉" })).toBeVisible();
  await expect(page.getByText(/緊急關閉開關生效中/)).toBeVisible();
  await expect(page.getByRole("region", { name: "系統推薦", exact: true })).toHaveCount(0);
  await expect(page.getByText("測試資料，非真實市場資料")).toHaveCount(0);
  await noHorizontalScroll(page);
  expect(hits.search).toBe(0);
});

test("後端拒絕（403）：照實顯示後端訊息，沒有排行榜", async ({ page }) => {
  await routeBase(page, "superuser");
  await page.route("**/api/opportunity/leaderboard?*", (route) => route.fulfill({
    status: 403, json: { detail: "機會頁目前只開放 Super User／Super Admin" } }));
  await page.goto("/#/opportunity");
  await expect(page.getByRole("alert").first())
    .toContainText("機會頁目前只開放 Super User／Super Admin");
  await expect(page.getByRole("region", { name: "系統推薦", exact: true })).toHaveCount(0);
});

test("Normal：導覽沒有機會入口；直接打網址導回首頁、不打機會端點", async ({ page }) => {
  await routeBase(page, "normal");
  let hit = 0;
  await page.route("**/api/opportunity/**", (route) => {
    hit += 1;
    return route.fulfill({ status: 403, json: { detail: "forbidden" } });
  });
  await page.goto("/#/opportunity");
  await expect(page).toHaveURL(/#\/$/);
  const nav = isDesktop()
    ? page.getByRole("navigation", { name: "主導覽" })
    : page.getByRole("navigation", { name: "主要導覽" });
  await expect(nav.getByRole("link", { name: "劇本庫" })).toBeVisible();
  await expect(nav.getByRole("link", { name: /機會/ })).toHaveCount(0);
  await expect(page.getByRole("heading", { name: "機會", exact: true })).toHaveCount(0);
  expect(hit).toBe(0);
});

// ---------- 分析師資料（進階）：既有的更新與重試流程（LIVE-T3／#398）收在頁尾 ----------

test("分析師資料（進階）：預設收起不讀共識；打開後更新依 remaining 自動續跑到完", async ({ page }) => {
  const hits = await routeBase(page, "superuser");
  const bodies: unknown[] = [];
  await page.route("**/api/opportunity/consensus/update", (route) => {
    bodies.push(route.request().postDataJSON());
    return route.fulfill({ json: bodies.length === 1
      ? refreshUpdate
      : { ...refreshUpdate, remaining: [],
          progress: { ...refreshUpdate.progress, done: 56, failed: 1, pending: 0 } } });
  });
  await page.goto("/#/opportunity");
  await expect(page.getByRole("region", { name: "系統推薦", exact: true })).toBeVisible();
  expect(hits.consensus).toBe(0);

  await page.getByText("分析師資料（進階）").click();
  const panel = page.getByRole("region", { name: "分析師資料" });
  await expect(panel.getByRole("list", { name: "資料狀態" })
    .getByRole("listitem", { name: "今日更新" })).toContainText("已完成 24／57 檔、失敗 1 檔");
  await panel.getByRole("button", { name: "更新分析師資料" }).click();
  await expect(panel.getByText("更新完成：已完成 56／57 檔、失敗 1 檔")).toBeVisible();
  // 第二次（續跑）帶回第一次回應的 `run_since`（V3.1-T0／#430：同一輪手動「全部」）。
  expect(bodies).toEqual([{}, { since: refreshUpdate.run_since }]);
  await noHorizontalScroll(page);
});

// ---------- 指標說明 ⓘ（V2-04／#406）：新版頁面上的說明不被裁切 ----------

async function tooltipOf(page: Page, button: Locator) {
  await expect(button).toHaveAttribute("aria-expanded", "true");
  await expect(button).toHaveAttribute("aria-describedby", /.+/);
  const id = await button.getAttribute("aria-describedby");
  return page.locator(`[id="${id}"]`);
}

async function expectInsideViewport(page: Page, tip: Locator) {
  await expect(tip).toBeVisible();
  const box = (await tip.boundingBox())!;
  const { vw, vh } = await page.evaluate(() => ({
    vw: document.documentElement.clientWidth, vh: window.innerHeight }));
  expect(box.x).toBeGreaterThanOrEqual(0);
  expect(box.x + box.width).toBeLessThanOrEqual(vw);
  expect(box.y).toBeGreaterThanOrEqual(0);
  expect(box.y + box.height).toBeLessThanOrEqual(vh);
  await noHorizontalScroll(page);
}

async function openByPointer(button: Locator) {
  if (isDesktop()) await button.hover();
  else await button.tap();
}

async function closeByPointer(page: Page, button: Locator) {
  if (isDesktop()) await page.mouse.move(1, 1);
  else await button.tap();
  await expect(page.getByRole("tooltip")).toHaveCount(0);
}

test("指標說明：怎麼看那一列與展開區的 ⓘ 都打得開、在視窗內", async ({ page }) => {
  await routeBase(page, "superuser");
  await page.goto("/#/opportunity");
  const picks = page.getByRole("region", { name: "系統推薦", exact: true });
  for (const name of ["股價達標時的策略報酬說明", "成本、最大損失說明", "目標漲跌幅說明"]) {
    const b = picks.getByRole("button", { name });
    await b.scrollIntoViewIfNeeded();
    await openByPointer(b);
    await expectInsideViewport(page, await tooltipOf(page, b));
    await closeByPointer(page, b);
  }
  const fly = picks.getByRole("region", { name: "系統推薦：Spread" });
  await fly.getByRole("button", { name: /展開 AAA/ }).click();
  const pr = fly.getByRole("button", { name: "分歧度歷史排序（PR）說明" });
  await pr.scrollIntoViewIfNeeded();
  await openByPointer(pr);
  await expectInsideViewport(page, await tooltipOf(page, pr));
});

test("指標說明：鍵盤可聚焦，Enter 開、Esc 關且焦點留在圖示", async ({ page }) => {
  await routeBase(page, "superuser");
  await page.goto("/#/opportunity");
  const icon = page.getByRole("region", { name: "系統推薦", exact: true })
    .getByRole("button", { name: "成本、最大損失說明" });
  await expect(icon).toHaveAccessibleDescription(/1 口 = 100 股/);
  await icon.focus();
  const tip = await tooltipOf(page, icon);
  await expect(tip).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(page.getByRole("tooltip")).toHaveCount(0);
  await expect(icon).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(page.getByRole("tooltip")).toHaveCount(1);
});
