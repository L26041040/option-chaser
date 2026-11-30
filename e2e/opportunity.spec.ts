/**
 * OS-05（#394）：機會搜尋頁 e2e。手機（iPhone）與桌面（Desktop）兩個
 * project 都跑這一份（`playwright.config.ts`）。API 全部以 route 攔截回
 * `contracts/` 的後端樣本——不打任何真實後端。
 *
 * 主流程：從導覽進頁 → 看到符合條件的股票 → 搜尋 → 結果逐檔出現（第二檔是
 * 續跑回來的）→ 切換排序 → 存成劇本 → 進詳細頁；另測來源未設定、
 * 後端 403、Normal 直接打網址，以及兩種寬度都沒有水平捲動。
 */
import { expect, test, type Locator, type Page } from "@playwright/test";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

function contract(name: string): any {
  return JSON.parse(readFileSync(
    fileURLToPath(new URL(`../contracts/${name}`, import.meta.url)), "utf-8"));
}

const consensus = contract("opportunity_consensus_sample.json");
const search = contract("opportunity_search_sample.json");
const detail = contract("opportunity_detail_sample.json");
const sampleRow = contract("scenario_row_sample.json");
const refreshStatus = contract("opportunity_consensus_status_sample.json");
const refreshUpdate = contract("opportunity_consensus_update_sample.json");

const isDesktop = () => test.info().project.name === "Desktop";

async function noHorizontalScroll(page: Page) {
  expect(await page.evaluate(
    () => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
}

async function routeBase(page: Page, role: "normal" | "superuser" | "superadmin") {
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
  // LIVE-T3（#398）分析師資料區塊的狀態（更新流程另有專門的測試）。
  await page.route("**/api/opportunity/consensus/status", (route) =>
    route.fulfill({ json: refreshStatus }));
  // V3-02（#411）「我的關注」（加入／移除流程另有專門的測試）。
  await page.route("**/api/opportunity/watchlist", (route) =>
    route.fulfill({ json: { items: [], limit: 30,
                            source: { configured: true, name: "x", is_fixture: false } } }));
}

/** 首次搜尋回 AAA（三個家族各一列）並把 EEE 留在 `remaining`；續跑回 EEE 的抓鏈失敗。 */
async function routeSearch(page: Page) {
  const bodies: unknown[] = [];
  await page.route("**/api/opportunity/search", (route) => {
    const body = route.request().postDataJSON();
    bodies.push(body);
    const first = bodies.length === 1;
    return route.fulfill({ json: first
      ? { ...search, failures: [], processed: ["AAA"], remaining: ["EEE"], fetches_used: 1 }
      : { ...search, rows: [], processed: ["EEE"], remaining: [], fetches_used: 1 } });
  });
  return bodies;
}

async function openFromNav(page: Page) {
  await page.goto("/");
  if (isDesktop()) {
    await page.getByRole("navigation", { name: "主導覽" })
      .getByRole("link", { name: "機會搜尋" }).click();
  } else {
    await page.getByRole("navigation", { name: "主要導覽" })
      .getByRole("link", { name: /機會/ }).click();
  }
  await expect(page).toHaveURL(/#\/opportunity$/);
  await expect(page.getByRole("heading", { name: "機會搜尋" })).toBeVisible();
}

test("SU：導覽進頁 → 符合條件的股票 → 搜尋（續跑）→ 切換排序 → 存成劇本 → 詳細頁", async ({ page }) => {
  await routeBase(page, "superuser");
  await page.route("**/api/opportunity/consensus", (route) => route.fulfill({ json: consensus }));
  const bodies = await routeSearch(page);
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

  // 測試資料標示常駐頁首。
  await expect(page.getByRole("banner", { name: "機會搜尋頁首" })
    .getByText("測試資料，非真實市場資料")).toBeVisible();
  const selected = page.getByRole("region", { name: "符合條件的股票" });
  await expect(selected.getByRole("listitem", { name: "AAA" })).toBeVisible();
  await expect(selected.getByRole("listitem", { name: "EEE" })).toBeVisible();
  await expect(page.getByRole("region", { name: "不符合條件" })
    .getByRole("listitem", { name: "BBB" })).toBeVisible();
  await expect(page.getByRole("region", { name: "資料不足" })
    .getByRole("listitem", { name: "DDD" })).toBeVisible();
  // V2-05（#407）：目前股價帶報價日期、目標漲跌幅；不能算時寫原因。
  await expect(selected.getByRole("listitem", { name: "AAA" }))
    .toContainText("目前股價 $100.00（2026-09-25 收盤）");
  await expect(selected.getByRole("listitem", { name: "AAA" }))
    .toContainText("目標漲跌幅 +20.0%");
  await expect(selected.getByRole("listitem", { name: "EEE" }))
    .toContainText("分割基準不一致，暫不計算");
  await noHorizontalScroll(page);

  await page.getByRole("button", { name: "搜尋選擇權" }).click();
  const results = page.getByRole("region", { name: "搜尋結果" });
  await expect(results.getByRole("row", { name: /^AAA / })).toHaveCount(3);
  await expect(page.getByText("已搜尋 2 / 2 檔")).toBeVisible();
  await expect(page.getByRole("region", { name: "搜尋失敗" })
    .getByRole("listitem", { name: "EEE" })).toContainText("抓不到報價");
  expect(bodies).toEqual([{}, { symbols: ["EEE"] }]);
  await expect(page.getByText(
    "此報酬是『股價在目標月份達到分析師平均目標價時』的策略報酬，不是期望值或勝率")).toBeVisible();

  const families = () => results.locator("tbody tr").evaluateAll(
    (rows) => rows.map((r) => r.getAttribute("data-family")));
  expect(await families()).toEqual(["vertical-spread", "single-leg", "butterfly"]);
  await results.getByRole("combobox", { name: "排序" }).selectOption("max_loss");
  expect(await families()).toEqual(["vertical-spread", "butterfly", "single-leg"]);
  expect(bodies).toHaveLength(2);
  await noHorizontalScroll(page);

  const longCall = results.getByRole("row", { name: /^AAA Long Call/ });
  await expect(longCall.locator('td[data-label="標的"]'))
    .toContainText("目前股價 $100.00");
  await expect(longCall.locator('td[data-label="標的"]')).toContainText("2026-09-25 收盤");
  await expect(longCall.locator('td[data-label="標的"]')).toContainText("目標漲跌幅 +20.0%");
  // V2-06（#408）：成本與最大損失每股、每口都顯示（手機卡片也不少）；
  // 成本每口＝entry_cost × 100，最大損失每口＝後端每口原值 560。
  const units = (label: string) =>
    longCall.locator(`td[data-label="${label}"] .opp-unit`).allInnerTexts();
  expect(await units("成本（每股／每口）")).toEqual(["$5.60 / 股", "$560.00 / 口"]);
  expect(await units("最大損失（每股／每口）")).toEqual(["$5.60 / 股", "$560.00 / 口"]);
  for (const label of ["成本（每股／每口）", "最大損失（每股／每口）"]) {
    for (const unit of await longCall.locator(`td[data-label="${label}"] .opp-unit`).all()) {
      await expect(unit).toBeVisible();
    }
  }
  // 股票目標漲跌幅（標的格）與策略報酬（自己一格）分開，各自的 ⓘ 看得到。
  await expect(longCall.locator('td[data-label="股價達標時的策略報酬"]')).toHaveText("150.0%");
  await expect(longCall.locator('td[data-label="股價達標時的策略報酬"]'))
    .not.toContainText("目標漲跌幅");
  await expect(results.getByRole("button", { name: "目標漲跌幅說明" })).toBeVisible();
  await expect(results.getByRole("button", { name: "股價達標時的策略報酬說明" })).toBeVisible();
  if (isDesktop()) {
    // 表頭各欄的 ⓘ 看得到，但只給滑鼠（aria-hidden）：欄位名稱不混進「…說明」，
    // 鍵盤與螢幕報讀器用上面那一列。
    const stockHead = results.getByRole("columnheader", { name: /^標的/ });
    const returnHead = results.getByRole("columnheader", { name: /^股價達標時的策略報酬/ });
    await expect(stockHead.locator('button[aria-label="目標漲跌幅說明"]')).toBeVisible();
    await expect(returnHead.locator('button[aria-label="股價達標時的策略報酬說明"]'))
      .toBeVisible();
    await expect(stockHead).not.toHaveAccessibleName(/說明/);
    await expect(returnHead).not.toHaveAccessibleName(/說明/);
  } else {
    // 手機卡片：股票層級整寬放在最上面，策略數字在它下面。
    const stock = await longCall.locator('td[data-label="標的"]').boundingBox();
    const ret = await longCall.locator('td[data-label="股價達標時的策略報酬"]').boundingBox();
    expect(stock!.y + stock!.height).toBeLessThanOrEqual(ret!.y);
    const card = await longCall.boundingBox();
    expect(stock!.width).toBeGreaterThan(card!.width * 0.9);
  }
  await noHorizontalScroll(page);
  await longCall.getByRole("button", { name: "存成劇本" }).click();

  await expect(page).toHaveURL(/#\/s\/opp-new$/);
  expect(posted).toEqual([search.rows[1].scenario]);
  await expect(page.getByRole("heading", { name: "機會搜尋" })).toHaveCount(0);
});

test("超過單次上限：顯示尚有幾檔未搜尋，按鈕對那些檔發起新的一次搜尋", async ({ page }) => {
  await routeBase(page, "superuser");
  await page.route("**/api/opportunity/consensus", (route) => route.fulfill({ json: consensus }));
  const bodies: unknown[] = [];
  await page.route("**/api/opportunity/search", (route) => {
    bodies.push(route.request().postDataJSON());
    return route.fulfill({ json: bodies.length === 1
      ? { ...search, failures: [], processed: ["AAA"], remaining: [], fetches_used: 1,
          fetch_cap: 1, truncated: true, deferred: ["EEE"] }
      : { ...search, rows: [], processed: ["EEE"], remaining: [], fetches_used: 1 } });
  });

  await page.goto("/#/opportunity");
  await page.getByRole("button", { name: "搜尋選擇權" }).click();
  await expect(page.getByText("超過單次上限，尚有 1 檔未搜尋")).toBeVisible();
  await expect(page.getByRole("region", { name: "搜尋結果" })
    .getByRole("row", { name: /^AAA / })).toHaveCount(3);
  expect(bodies).toEqual([{}]);
  await noHorizontalScroll(page);

  await page.getByRole("button", { name: "搜尋未搜尋的 1 檔" }).click();
  await expect(page.getByRole("region", { name: "搜尋失敗" })
    .getByRole("listitem", { name: "EEE" })).toBeVisible();
  expect(bodies).toEqual([{}, { symbols: ["EEE"] }]);
  await expect(page.getByText(/超過單次上限/)).toHaveCount(0);
  await expect(page.getByText("已搜尋 2 / 2 檔")).toBeVisible();
});

test("個股詳細資料（#399）：符合條件與資料不足的列都能打開，有效目標價與每月序列，無水平捲動", async ({ page }) => {
  await routeBase(page, "superuser");
  await page.route("**/api/opportunity/consensus", (route) => route.fulfill({ json: consensus }));
  const asked: string[] = [];
  await page.route("**/api/opportunity/consensus-detail/*", (route) => {
    const symbol = decodeURIComponent(new URL(route.request().url()).pathname.split("/").pop()!);
    asked.push(symbol);
    return route.fulfill({ json: { ...detail, symbol, item: { ...detail.item, symbol } } });
  });

  await page.goto("/#/opportunity");
  const selected = page.getByRole("region", { name: "符合條件的股票" });
  await selected.getByRole("button", { name: "AAA 詳細資料" }).click();
  const panel = selected.getByRole("region", { name: "AAA 共識明細" });
  await expect(panel.getByRole("list", { name: "共識數值" })).toContainText("平均目標價$252.86");
  const targets = panel.getByRole("list", { name: /^有效目標價/ });
  await expect(targets.getByRole("listitem")).toHaveCount(detail.effective.length);
  await expect(targets.getByRole("listitem", { name: "Bernstein" })).toContainText("$200.00");
  await expect(panel.getByRole("list", { name: "每月分析師分歧率" }).getByRole("listitem"))
    .toHaveCount(detail.series.length);
  await expect(panel.getByText(`每月分析師分歧率（合格 ${detail.qualified_points} / ${detail.series.length} 個月）`))
    .toBeVisible();
  await noHorizontalScroll(page);

  const thin = page.getByRole("region", { name: "資料不足" });
  await thin.getByRole("button", { name: "DDD 詳細資料" }).click();
  await expect(thin.getByRole("region", { name: "DDD 共識明細" })
    .getByRole("list", { name: "共識數值" })).toBeVisible();
  await noHorizontalScroll(page);
  expect(asked).toEqual(["AAA", "DDD"]);

  await selected.getByRole("button", { name: "AAA 詳細資料" }).click();
  await expect(panel).toHaveCount(0);
});

test("緊急關閉：說明分析師資料來源已關閉，沒有任何按鈕，不打搜尋或狀態端點", async ({ page }) => {
  await routeBase(page, "superadmin");
  await page.route("**/api/opportunity/consensus", (route) => route.fulfill({ json: {
    ...consensus,
    source: { configured: false, name: null, is_fixture: false },
    universe: { ...consensus.universe, with_data: 0, insufficient: 0, not_built: 0,
                coverage: { complete: 0, partial: 0, unknown: 0 }, as_of: null },
    items: [],
    message: "尚未設定分析師資料來源",
  } }));
  let searched = 0;
  let statusHits = 0;
  await page.route("**/api/opportunity/search", (route) => {
    searched += 1;
    return route.fulfill({ status: 409, json: { detail: "尚未設定分析師資料來源" } });
  });
  await page.route("**/api/opportunity/consensus/status", (route) => {
    statusHits += 1;
    return route.fulfill({ json: refreshStatus });
  });

  await page.goto("/#/opportunity");
  await expect(page.getByRole("heading", { name: "分析師資料來源已關閉" })).toBeVisible();
  await expect(page.getByText(/緊急關閉開關生效中/)).toBeVisible();
  await expect(page.getByText(/尚未設定/)).toHaveCount(0);
  // 「我的關注」的加入不打上游，緊急關閉時照常可用（V3-02／#411）。
  await expect(page.locator(".opp-page").getByRole("button", { name: /更新|重試|搜尋/ }))
    .toHaveCount(0);
  await expect(page.getByText("測試資料，非真實市場資料")).toHaveCount(0);
  await noHorizontalScroll(page);
  expect(searched).toBe(0);
  expect(statusHits).toBe(0);
});

test("後端拒絕（403）：照實顯示後端訊息，沒有清單也沒有搜尋按鈕", async ({ page }) => {
  await routeBase(page, "superuser");
  await page.route("**/api/opportunity/consensus", (route) => route.fulfill({
    status: 403, json: { detail: "機會搜尋目前只開放 Super User／Super Admin" } }));

  await page.goto("/#/opportunity");
  await expect(page.getByRole("alert"))
    .toContainText("機會搜尋目前只開放 Super User／Super Admin");
  await expect(page.getByRole("region", { name: "符合條件的股票" })).toHaveCount(0);
  await expect(page.getByRole("button", { name: "搜尋選擇權" })).toHaveCount(0);
});

test("Normal：導覽沒有機會搜尋入口；直接打網址導回首頁、不打機會搜尋端點", async ({ page }) => {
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
  await expect(page.getByRole("heading", { name: "機會搜尋" })).toHaveCount(0);
  await expect(page.getByRole("button", { name: "更新分析師資料" })).toHaveCount(0);
  await expect(page.getByRole("button", { name: /重試/ })).toHaveCount(0);
  expect(hit).toBe(0);
});

// ---------- LIVE-T3（#398）：更新分析師資料與重試 ----------

test("SU：更新分析師資料依 remaining 自動續跑到完；冷卻中的重試停用、時間到按下真的重試", async ({ page }) => {
  // GGG 在樣本裡 12:53:20 失敗、13:08:20 才能重試。
  await page.clock.install({ time: new Date("2026-09-28T13:00:00Z") });
  await routeBase(page, "superuser");
  let consensusLoads = 0;
  await page.route("**/api/opportunity/consensus", (route) => {
    consensusLoads += 1;
    return route.fulfill({ json: consensus });
  });
  const bodies: unknown[] = [];
  await page.route("**/api/opportunity/consensus/update", (route) => {
    bodies.push(route.request().postDataJSON());
    const n = bodies.length;
    return route.fulfill({ json: n === 1
      ? refreshUpdate
      : { ...refreshUpdate, remaining: [],
          progress: { ...refreshUpdate.progress, done: 56, failed: 1, pending: 0 } } });
  });

  await page.goto("/#/opportunity");
  const panel = page.getByRole("region", { name: "分析師資料" });
  const facts = panel.getByRole("list", { name: "資料狀態" });
  await expect(facts.getByRole("listitem", { name: "今日更新" }))
    .toContainText("已完成 24／57 檔、失敗 1 檔");
  await expect(facts.getByRole("listitem", { name: "資料日期" })).toContainText("2026-09-28");
  // 沒有任何授權成功的排程執行：照實說排程尚未執行（V2-02／#403）。
  await expect(facts.getByRole("listitem", { name: "排程" }))
    .toContainText("排程尚未執行（近 30 天沒有紀錄）");
  await noHorizontalScroll(page);

  await panel.getByRole("button", { name: "更新分析師資料" }).click();
  await expect(panel.getByText("更新完成：已完成 56／57 檔、失敗 1 檔")).toBeVisible();
  expect(bodies).toEqual([{}, {}]);
  await expect.poll(() => consensusLoads).toBe(2);   // 完成後重讀共識清單

  const ggg = panel.getByRole("listitem", { name: "GGG" });
  const retry = ggg.getByRole("button", { name: "重試 GGG" });
  await expect(retry).toBeDisabled();
  await expect(ggg).toContainText("上次失敗，冷卻中，還要約 8 分 20 秒才能重試");
  await noHorizontalScroll(page);

  await page.clock.fastForward("08:21");
  await expect(retry).toBeEnabled();
  await retry.click();
  await expect.poll(() => bodies).toEqual([{}, {}, { symbols: ["GGG"] }]);
});

test("SU：每日上限時更新停下並說明原因；後端拒絕重試時在那一檔下照實顯示", async ({ page }) => {
  await routeBase(page, "superadmin");
  await page.route("**/api/opportunity/consensus", (route) => route.fulfill({ json: consensus }));
  const ready = { ...refreshStatus, symbols: refreshStatus.symbols.map((s: any) =>
    s.symbol === "GGG" ? { ...s, state: "retry_ready", next_retry_at: null,
                            retryable_now: true } : s) };
  await page.route("**/api/opportunity/consensus/status", (route) =>
    route.fulfill({ json: ready }));
  const message = "今日分析師資料的上游呼叫已達每日上限，下一個交易日自動恢復";
  await page.route("**/api/opportunity/consensus/update", (route) => {
    const body = route.request().postDataJSON();
    return body.symbols
      ? route.fulfill({ status: 429, json: { detail: { stage: "consensus_daily_cap", message } } })
      : route.fulfill({ json: { ...refreshUpdate, stopped_reason: "daily_cap", message } });
  });

  await page.goto("/#/opportunity");
  const panel = page.getByRole("region", { name: "分析師資料" });
  await panel.getByRole("button", { name: "更新分析師資料" }).click();
  await expect(panel.getByRole("alert")).toContainText(`已停止（已完成 24／57 檔、失敗 1 檔）：${message}`);

  const ggg = panel.getByRole("listitem", { name: "GGG" });
  await ggg.getByRole("button", { name: "重試 GGG" }).click();
  await expect(ggg.getByRole("alert")).toContainText(message);
  await noHorizontalScroll(page);
});

// ---------- LIVE-T5（#401）：資料狀態、建立中進度、比較、詳細資料、存成劇本 ----------

const REAL = { ...consensus, source: { configured: true, name: "yahoo-udh", is_fixture: false } };

/** 掃描範圍中 `symbols` 這幾檔還沒建立（後端 `not_built` 的同一判準）。 */
function building(base: any, symbols: string[]) {
  return {
    ...base,
    universe: { ...base.universe, not_built: symbols.length },
    items: base.items.map((i: any) => symbols.includes(i.symbol)
      ? { ...i, status: "no_data", mean: null, dispersion: null, percentile: null,
          n_analysts: 0, history_points: 0, as_of: null, reasons: ["no_data: 尚未更新"],
          gate: { first: false, second: false, selected: false, reasons: [] } }
      : i),
  };
}

function refresh(progress: Record<string, number>, over: Record<string, unknown> = {}) {
  return { ...refreshStatus, symbols: [], upstream_calls_today: progress.done + progress.failed,
           progress: { total: 7, in_progress: 0, ...progress }, ...over };
}

test("SU（#401）：進頁看到資料狀態 → 繼續更新看到進度 → 就緒 → 搜尋 → 比較與排序 → 打開共識詳細 → 存成劇本", async ({ page }) => {
  await routeBase(page, "superuser");
  let built = false;
  await page.route("**/api/opportunity/consensus", (route) =>
    route.fulfill({ json: built ? REAL : building(REAL, ["AAA", "BBB", "CCC"]) }));
  await page.route("**/api/opportunity/consensus/status", (route) =>
    route.fulfill({ json: built ? refresh({ done: 6, failed: 1, pending: 0 })
                                : refresh({ done: 3, failed: 0, pending: 4 }) }));
  // 第二次更新先扣住，讓畫面停在「更新中」驗進度；放行後才算建好。
  let release!: () => void;
  const held = new Promise<void>((r) => { release = r; });
  const updates: unknown[] = [];
  await page.route("**/api/opportunity/consensus/update", async (route) => {
    updates.push(route.request().postDataJSON());
    if (updates.length === 1) {
      return route.fulfill({ json: { ...refreshUpdate, remaining: ["CCC"],
        progress: { total: 7, done: 5, failed: 0, pending: 2, in_progress: 0 } } });
    }
    await held;
    built = true;
    return route.fulfill({ json: { ...refreshUpdate, remaining: [],
      progress: { total: 7, done: 6, failed: 1, pending: 0, in_progress: 0 } } });
  });
  const bodies = await routeSearch(page);
  const asked: string[] = [];
  await page.route("**/api/opportunity/consensus-detail/*", (route) => {
    const symbol = decodeURIComponent(new URL(route.request().url()).pathname.split("/").pop()!);
    asked.push(symbol);
    return route.fulfill({ json: { ...detail, symbol, item: { ...detail.item, symbol } } });
  });
  const created = { ...sampleRow, id: "opp-401", symbol: "AAA", target_price: 120,
                    target_month: "2027-09", latest_analyzed_at: null, best_return: null };
  const posted: unknown[] = [];
  await page.route("**/api/scenarios", (route) => {
    if (route.request().method() === "POST") {
      posted.push(route.request().postDataJSON());
      return route.fulfill({ status: 201, json: created });
    }
    return route.fulfill({ json: posted.length ? [created] : [] });
  });
  await page.route("**/api/scenarios/opp-401", (route) =>
    route.fulfill({ json: { ...created, latest_result: null } }));

  await openFromNav(page);

  // 進頁就看得到資料狀態。
  const panel = page.getByRole("region", { name: "分析師資料" });
  const facts = panel.getByRole("list", { name: "資料狀態" });
  await expect(panel.getByRole("heading", { name: /^分析師資料/ })).toContainText("建立中");
  await expect(facts.getByRole("listitem", { name: "資料來源" })).toContainText("真實分析師資料");
  await expect(facts.getByRole("listitem", { name: "資料日期" })).toContainText("2026-09-28");
  await expect(facts.getByRole("listitem", { name: "已建立" })).toContainText("3／7 檔");
  await expect(facts.getByRole("listitem", { name: "符合條件" })).toContainText("1 檔");
  await expect(panel.getByRole("status")).toContainText("資料建立中：已建立 3／7 檔");
  await expect(page.getByText("測試資料，非真實市場資料")).toHaveCount(0);
  await noHorizontalScroll(page);

  // 建立中：「繼續更新」依 remaining 續跑，畫面顯示進度。
  await panel.getByRole("button", { name: "繼續更新" }).click();
  await expect(panel.getByText("已完成 5／7 檔、失敗 0 檔")).toBeVisible();
  await expect(panel.getByRole("button", { name: "更新中……" })).toBeDisabled();
  await noHorizontalScroll(page);
  release();
  await expect(panel.getByText("更新完成：已完成 6／7 檔、失敗 1 檔")).toBeVisible();
  expect(updates).toEqual([{}, {}]);

  // 建好：就緒，直接搜尋選擇權。
  await expect(panel.getByRole("heading", { name: /^分析師資料/ })).toContainText("就緒");
  await expect(facts.getByRole("listitem", { name: "已建立" })).toContainText("6／7 檔");
  await expect(facts.getByRole("listitem", { name: "符合條件" })).toContainText("2 檔");
  await expect(panel.getByRole("status"))
    .toContainText("資料已就緒，可以直接用下方的「搜尋選擇權」搜尋符合條件的股票。");
  await page.getByRole("button", { name: "搜尋選擇權" }).click();
  const results = page.getByRole("region", { name: "搜尋結果" });
  await expect(results.getByRole("row", { name: /^AAA / })).toHaveCount(3);
  await expect(page.getByText("已搜尋 2 / 2 檔")).toBeVisible();
  expect(bodies).toEqual([{}, { symbols: ["EEE"] }]);

  // 跨標的比較與排序（只在前端重排，不重新搜尋）。
  const families = () => results.locator("tbody tr[data-family]").evaluateAll(
    (rows) => rows.map((r) => r.getAttribute("data-family")));
  expect(await families()).toEqual(["vertical-spread", "single-leg", "butterfly"]);
  await results.getByRole("combobox", { name: "排序" }).selectOption("cost");
  await results.getByRole("combobox", { name: "排序" }).selectOption("max_loss");
  expect(await families()).toEqual(["vertical-spread", "butterfly", "single-leg"]);
  expect(bodies).toHaveLength(2);
  await noHorizontalScroll(page);

  // 每一列都能打開該股的共識詳細資料。
  const longCall = results.getByRole("row", { name: /^AAA Long Call/ });
  await longCall.getByRole("button", { name: "AAA 共識詳細資料" }).click();
  const detailPanel = results.getByRole("region", { name: "AAA 共識明細" });
  await expect(detailPanel.getByRole("list", { name: "共識數值" })).toContainText("平均目標價$252.86");
  await expect(detailPanel.getByRole("list", { name: "每月分析師分歧率" }).getByRole("listitem"))
    .toHaveCount(detail.series.length);
  await expect(detailPanel).toBeVisible();
  await noHorizontalScroll(page);
  expect(asked).toEqual(["AAA"]);

  // 存成劇本：原封不動送 scenario，導到詳細頁（真的建立，不是假成功訊息）。
  await longCall.getByRole("button", { name: "存成劇本" }).click();
  await expect(page).toHaveURL(/#\/s\/opp-401$/);
  expect(posted).toEqual([search.rows[1].scenario]);
});

test("失敗（#401）：冷卻中停用並倒數，時間到按下真的重試；已達今日上限時全部停用、說明明天自動更新", async ({ page }) => {
  await page.clock.install({ time: new Date("2026-09-28T13:00:00Z") });   // GGG 13:08:20 可重試
  await routeBase(page, "superuser");
  await page.route("**/api/opportunity/consensus", (route) => route.fulfill({ json: REAL }));
  let capped = false;
  await page.route("**/api/opportunity/consensus/status", (route) =>
    // 排程有授權成功的執行紀錄時才說「明天自動更新」（V2-02／#403）。
    route.fulfill({ json: capped ? { ...refreshStatus, upstream_calls_today: 400, daily_cap: 400,
                                     cron: { runs_today: 2, symbols_today: 56,
                                             last_run_day: "2026-09-28", lookback_days: 30 } }
                                 : refreshStatus }));
  const updates: unknown[] = [];
  await page.route("**/api/opportunity/consensus/update", (route) => {
    updates.push(route.request().postDataJSON());
    capped = true;   // 這次重試用掉了今天最後一次上游呼叫
    return route.fulfill({ json: { ...refreshUpdate, processed_symbols: ["GGG"], remaining: [],
                                   upstream_calls_today: 400, daily_cap: 400 } });
  });

  await page.goto("/#/opportunity");
  const panel = page.getByRole("region", { name: "分析師資料" });
  await expect(panel.getByRole("heading", { name: /^分析師資料/ })).toContainText("更新失敗");
  await expect(panel.getByRole("status")).toContainText("1 檔更新失敗");
  const ggg = panel.getByRole("listitem", { name: "GGG" });
  const retry = ggg.getByRole("button", { name: "重試 GGG" });
  await expect(ggg).toContainText("逾時（測試資料模擬上游失敗）");
  await expect(retry).toBeDisabled();
  await expect(ggg).toContainText("還要約 8 分 20 秒才能重試");
  await noHorizontalScroll(page);

  await page.clock.fastForward("08:21");
  await expect(retry).toBeEnabled();
  await retry.click();
  await expect.poll(() => updates).toEqual([{ symbols: ["GGG"] }]);

  // 重讀狀態：已達今日上限。
  await expect(panel.getByRole("heading", { name: /^分析師資料/ })).toContainText("已達今日上限");
  await expect(panel.getByRole("status")).toContainText(
    "今日上游呼叫已達每日上限（400／400 次），今天不能再更新或重試，明天自動更新。");
  await expect(panel.getByRole("button", { name: "更新分析師資料" })).toBeDisabled();
  await expect(retry).toBeDisabled();
  await expect(ggg).toContainText("今日上游呼叫已達每日上限，明天自動更新");
  // 已建立的資料照常可以搜尋。
  await expect(page.getByRole("button", { name: "搜尋選擇權" })).toBeEnabled();
  await noHorizontalScroll(page);
  expect(updates).toHaveLength(1);
});

// ---------- V2-04（#406）：指標說明 ⓘ ----------

/** ⓘ 的說明卡（展開時 `aria-describedby` 指向的 role=tooltip，展開時才存在；
 *  收起時 `aria-describedby` 指向常駐的 hidden 描述文字，所以先等展開）。 */
async function tooltipOf(page: Page, button: Locator) {
  await expect(button).toHaveAttribute("aria-expanded", "true");
  await expect(button).toHaveAttribute("aria-describedby", /.+/);
  const id = await button.getAttribute("aria-describedby");
  return page.locator(`[id="${id}"]`);
}

/** 說明卡整張在視窗內，沒有被裁切，也沒有撐出橫向捲動。 */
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

/** 桌面懸停開；手機點按開。 */
async function openByPointer(button: Locator) {
  if (isDesktop()) await button.hover();
  else await button.tap();
}

/** 桌面滑鼠移開；手機再點一次。 */
async function closeByPointer(page: Page, button: Locator) {
  if (isDesktop()) await page.mouse.move(1, 1);
  else await button.tap();
  await expect(page.getByRole("tooltip")).toHaveCount(0);
}

async function openOpportunityWithResults(page: Page) {
  await routeBase(page, "superuser");
  await page.route("**/api/opportunity/consensus", (route) => route.fulfill({ json: consensus }));
  await page.route("**/api/opportunity/consensus-detail/*", (route) => {
    const symbol = decodeURIComponent(new URL(route.request().url()).pathname.split("/").pop()!);
    return route.fulfill({ json: { ...detail, symbol, item: { ...detail.item, symbol } } });
  });
  await routeSearch(page);
  await page.goto("/#/opportunity");
  await expect(page.getByRole("region", { name: "符合條件的股票" })
    .getByRole("listitem", { name: "AAA" })).toBeVisible();
}

test("指標說明（#406）：桌面懸停／手機點按開關，說明有定義、方向、計算口徑，且不被裁切", async ({ page }) => {
  await openOpportunityWithResults(page);
  const selected = page.getByRole("region", { name: "符合條件的股票" });
  const icon = selected.getByRole("button", { name: "分析師分歧率說明" });
  await expect(icon).toBeVisible();
  await expect(page.getByRole("tooltip")).toHaveCount(0);

  await openByPointer(icon);
  const tip = await tooltipOf(page, icon);
  await expect(tip).toContainText("定義");
  await expect(tip).toContainText("方向越低，券商看法越一致");
  await expect(tip).toContainText("計算口徑");
  await expectInsideViewport(page, tip);
  await closeByPointer(page, icon);

  if (!isDesktop()) {
    // 手機：打開後點外面關閉。
    await icon.tap();
    await expect(page.getByRole("tooltip")).toHaveCount(1);
    await page.getByRole("heading", { name: "機會搜尋" }).tap();
    await expect(page.getByRole("tooltip")).toHaveCount(0);
  }

  // 清單上每一個說明都能打開、都在視窗內（含靠右邊的那幾顆）。
  for (const name of ["平均目標價說明", "有效券商數說明", "分歧度歷史排序（PR）說明",
                      "資料日期說明"]) {
    const b = selected.getByRole("button", { name });
    await openByPointer(b);
    await expectInsideViewport(page, await tooltipOf(page, b));
    await closeByPointer(page, b);
  }

  // 結果表裡（桌面表格／手機卡片）的共識明細：說明卡不被表格裁切。
  await page.getByRole("button", { name: "搜尋選擇權" }).click();
  const results = page.getByRole("region", { name: "搜尋結果" });
  const row = results.getByRole("row", { name: /^AAA Long Call/ });
  await row.getByRole("button", { name: "AAA 共識詳細資料" }).click();
  const pr = results.getByRole("list", { name: "共識數值" })
    .getByRole("button", { name: "分歧度歷史排序（PR）說明" });
  await openByPointer(pr);
  const prTip = await tooltipOf(page, pr);
  await expect(prTip).toContainText("PR88＝比過去 88% 的月份更集中（前 12%）");
  await expectInsideViewport(page, prTip);
  await closeByPointer(page, pr);

  const cost = results.getByRole("button", { name: "成本、最大損失說明" });
  await openByPointer(cost);
  const costTip = await tooltipOf(page, cost);
  await expect(costTip).toContainText("1 口 = 100 股");
  await expectInsideViewport(page, costTip);
});

test("指標說明（#406）：鍵盤可聚焦，Enter 開、Esc 關且焦點留在圖示，Tab 離開收起", async ({ page }) => {
  await openOpportunityWithResults(page);
  const icon = page.getByRole("region", { name: "掃描股票範圍" })
    .getByRole("button", { name: "掃描股票範圍說明" });
  // 聚焦之前（說明卡還沒渲染）就有無障礙描述：第一次聚焦就念得到。
  await expect(icon).toHaveAccessibleDescription(/計算口徑/);
  await icon.focus();
  await expect(icon).toBeFocused();
  const tip = await tooltipOf(page, icon);
  await expect(tip).toBeVisible();
  await expect(tip).toHaveAttribute("role", "tooltip");

  await page.keyboard.press("Escape");
  await expect(page.getByRole("tooltip")).toHaveCount(0);
  await expect(icon).toBeFocused();
  await expect(icon).toHaveAttribute("aria-expanded", "false");

  await page.keyboard.press("Enter");
  await expect(page.getByRole("tooltip")).toHaveCount(1);
  await expect(icon).toHaveAttribute("aria-expanded", "true");
  await expectInsideViewport(page, await tooltipOf(page, icon));

  await page.keyboard.press("Tab");
  await expect(page.getByRole("tooltip")).toHaveCount(0);
});
