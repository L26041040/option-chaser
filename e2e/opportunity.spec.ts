/**
 * 機會頁 e2e（V3-05／#414；V3.2 #444；V3.3 #449 依 Owner 裁決精簡）。手機（iPhone）與桌面（Desktop）兩個 project
 * 都跑這一份（`playwright.config.ts`）。API 全部以 route 攔截回 `contracts/` 的後端樣本——不打任何真實後端。
 *
 * 釘住：一張排行榜卡（我的關注在上、系統推薦在下、桌面一組表頭）；排序在排行榜上（#495：兩類策略任選一類，
 * 預設 Call / Put 報酬由高到低，只記本機、只重讀排行榜）；一列回答
 * 股價／共識／策略三個問題、列上直接有 60 個月 Trend Chart、加入關注與存成劇本（不展開就有、操作不會誤觸展開）、
 * 沒有最大損失；手機上下排列、桌面左右並排且互不重疊；第一層展開以券商資料為主，其他策略、資料品質預設收合、
 * 整條可點；機會頁沒有各腿驗算表與五步算式；逐檔發布時已發布成果有變才重讀排行榜、展開中的列不被收掉；
 * 中斷依工作分開說明；兩種寬度都沒有水平捲動。
 */
import { devices, expect, test, type Page } from "@playwright/test";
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
// V3.1（#421）：Butterfly 全站停用，排行榜只剩全域政策啟用的兩個類型。
const ALL = ["single-leg", "vertical-spread"];

const isDesktop = () => test.info().project.name === "Desktop";

async function noHorizontalScroll(page: Page) {
  expect(await page.evaluate(
    () => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
}

/** 排行榜只回勾選的類型（後端同一行為）。 */
function boardFor(url: string, base = board) {
  const q = new URL(url).searchParams;
  const fam = q.get("families")?.split(",") ?? ALL;
  const pick = (boards: Record<string, unknown>) =>
    Object.fromEntries(fam.map((f) => [f, boards[f]]));
  return { ...base, families: fam, sort: q.get("sort") ?? "return", direction: q.get("direction") ?? "desc",
           watch: { ...base.watch, boards: pick(base.watch.boards) },
           picks: { ...base.picks, boards: pick(base.picks.boards) } };
}

interface Hits { search: number; leaderboard: string[]; settingsPut: unknown[];
                 watchPost: unknown[]; consensus: number; scanGets: number;
                 scanPosts: unknown[] }

// V3.1-T8（#425）：掃描狀態預設＝沒有未完成的掃描、預算還有、市場開著。
const BUDGET = { used: 12, budget: 300, over_budget: false, budget_day: "2026-09-28",
                 resume_at: null, label: "" };
const IDLE_SCAN = { scan: null, last_published: null, budget: BUDGET, market_open: true,
                    can_start: true, source: board.source };
function scanView(over: Record<string, unknown> = {}) {
  return {
    scan_id: "s1", scope: "all", status: "running", step: "options", step_number: 3,
    steps_total: 5, step_label: "取得選擇權資料並計算策略", started_at: "2026-09-28T01:00:00Z",
    updated_at: "2026-09-28T01:00:30Z", published_at: null, finished_at: null,
    elapsed_seconds: 30, interrupt: null, v2: true, legacy: false,
    metrics: { analyst: { total: 20, done: 8, failed: 0, rate: 0.4 },
               options: { population: 3, valid: 3, rate: 1, provisional: true, items_total: 5,
                          items_done: 3, pending: 2, by_state: {} },
               analyst_incomplete: true },
    work: {
      analyst: { total: 20, done: 8, failed: 0, remaining: 12, finished: false, block: null },
      options: { selected: 5, filtered: 3, done: 3, valid: 3, pending: 2, cooling: 0, block: null },
    },
    published: { consensus: 8, strategies: 3 }, pending: 14,
    cooling: { count: 0, earliest: null }, can_continue: true, banner: null, ...over,
  };
}
const batch = (scan: unknown, over: Record<string, unknown> = {}) =>
  ({ scan, budget: BUDGET, market_open: true, stopped_reason: null, message: null,
     done: false, ...over });

async function routeBase(page: Page, role: "normal" | "superuser" | "superadmin",
                         base = board,
                         /** 這台裝置存過的排序類型；`null`＝第一次使用（沒有任何偏好）。 */
                         seedFamily: string | null = "vertical-spread"): Promise<Hits> {
  const hits: Hits = { search: 0, leaderboard: [], settingsPut: [], watchPost: [], consensus: 0,
                       scanGets: 0, scanPosts: [] };
  if (seedFamily) {
    await page.addInitScript((family) => {
      if (window.localStorage.getItem("oc_sort_v1:main:analysts") !== null) return;
      window.localStorage.setItem("oc_sort_account", "main");
      window.localStorage.setItem("oc_sort_v1:main:analysts",
        JSON.stringify({ family, metric: "return", direction: "desc" }));
    }, seedFamily);
  }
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
    const opp = { universe_id: "sp500", custom_symbols: [] as string[], percentile_max: 20,
                  dispersion_max: 10, ...(body?.opportunity_search ?? {}) };
    return route.fulfill({ json: {
      market_data: { mode: "default", provider: null, default_label: "Cboe" },
      historical_iv: { mode: "default", provider: null, default_label: "無" },
      opportunity_search: { ...opp, strategies: body?.opportunity_search?.strategies ?? ALL,
                            sort: body?.opportunity_search?.sort ?? "return" },
      opportunity_search_options: {
        universes: [{ id: "sp500", label: "S&P 500 成分股", provisional: false, symbol_count: 503,
                      version_date: "2026-11-08" },
                    { id: "custom", label: "自訂清單", provisional: false, symbol_count: null,
                      version_date: null }],
        strategies: ALL, sorts: base.sort_options, custom_symbols_max: 50,
        defaults: { universe_id: "sp500", custom_symbols: [], percentile_max: 20, dispersion_max: 10,
                    strategies: ALL, sort: "return" } },
      updated_at: null } });
  });
  await page.route("**/api/opportunity/search", (route) => {
    hits.search += 1;
    return route.fulfill({ status: 500, json: { detail: "不該被呼叫" } });
  });
  await page.route("**/api/opportunity/scan", (route) => {
    if (route.request().method() === "POST") {
      hits.scanPosts.push(route.request().postDataJSON());
      return route.fulfill({ status: 500, json: { detail: "不該被呼叫" } });
    }
    hits.scanGets += 1;
    return route.fulfill({ json: IDLE_SCAN });
  });
  await page.route("**/api/opportunity/leaderboard?*", (route) => {
    hits.leaderboard.push(route.request().url());
    return route.fulfill({ json: boardFor(route.request().url(), base) });
  });
  await page.route("**/api/opportunity/leaderboard/*", (route) => {
    // 後端回的是被請求的那一類（連同它自己的候選列）。
    const family = new URL(route.request().url()).searchParams.get("family") ?? "vertical-spread";
    return route.fulfill({ json: { ...boardDetail, ...(boardDetail.by_family?.[family] ?? {}), family } });
  });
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
  await nav.getByRole("link", { name: /分析師/ }).click();
  await expect(page).toHaveURL(/#\/opportunity$/);
  await expect(page.getByRole("heading", { name: "分析師", exact: true })).toBeVisible();
}


/** 每一列（所有群組、所有列）的儲存格互不重疊、不超出視窗寬度——手機與桌面同一個檢查。 */
async function expectNoCellOverlap(page: Page) {
  const bad = await page.evaluate(() => {
    const cells = [".lb-c-rank", ".lb-c-stock", ".lb-c-return", ".lb-c-spot", ".lb-c-target",
                   ".lb-c-upside", ".lb-c-disp", ".lb-c-pr", ".lb-c-n", ".lb-c-strat",
                   ".lb-c-expiry", ".lb-c-cost", ".lb-c-trend", ".lb-c-actions", ".lb-c-note"];
    const vw = document.documentElement.clientWidth;
    const out: string[] = [];
    document.querySelectorAll<HTMLElement>(".lb-head").forEach((head) => {
      const sym = head.closest("li")?.getAttribute("data-symbol");
      const rects = cells.flatMap((sel) => Array.from(head.querySelectorAll<HTMLElement>(sel)).map((el) => ({
        sel, r: el.getBoundingClientRect(), text: (el.textContent ?? "").trim() })))
        .filter((x) => x.r.width > 0 && x.r.height > 0 && x.text !== "");
      for (const x of rects) if (x.r.right > vw + 1) out.push(`${sym} ${x.sel} 超出視窗`);
      // 文字畫出自己的儲存格（儲存格方塊不變、文字溢出去壓到隔壁）。策略欄與狀態行刻意用省略號／折行，
      // 完整內容在展開明細裡，不在這個檢查內。
      for (const sel of [".lb-c-spot", ".lb-c-target", ".lb-c-upside", ".lb-c-disp", ".lb-c-pr",
                         ".lb-c-n", ".lb-c-expiry", ".lb-c-cost", ".lb-c-return", ".lb-c-rank"]) {
        head.querySelectorAll<HTMLElement>(sel).forEach((el) => {
          if (el.scrollWidth > el.clientWidth + 1) out.push(`${sym} ${sel} 文字超出儲存格 (${el.scrollWidth}>${el.clientWidth}, ${getComputedStyle(el).display})`);
        });
      }
      for (let i = 0; i < rects.length; i++) {
        for (let j = i + 1; j < rects.length; j++) {
          const a = rects[i].r, b = rects[j].r;
          const w = Math.min(a.right, b.right) - Math.max(a.left, b.left);
          const h = Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top);
          if (w > 1 && h > 1) out.push(`${sym} ${rects[i].sel} 與 ${rects[j].sel} 重疊`);
        }
      }
    });
    return out;
  });
  expect(bad).toEqual([]);
}

/** 展開／收合一列：點展開按鈕左上角（圖與操作按鈕蓋在按鈕上面，按鈕正中央可能是圖——那裡點了本來就不會展開）。 */
async function toggleRow(row: ReturnType<Page["locator"]>, symbol: string) {
  await row.getByRole("button", { name: new RegExp(`(展開|收合) ${symbol}`) })
    .click({ position: { x: 14, y: 10 } });
}

/** 開「掃描設定」面板（預設收合；頁首同一顆按鈕開關），回傳面板。 */
async function openScanSettings(page: Page) {
  const btn = page.getByRole("button", { name: /掃描設定/ });
  if ((await btn.getAttribute("aria-expanded")) !== "true") await btn.click();
  const panel = page.getByRole("region", { name: "掃描設定" });
  await expect(panel).toBeVisible();
  return panel;
}

const card = (page: Page) => page.getByRole("region", { name: "分析師排行榜" });
const sortBy = (page: Page) => page.getByRole("group", { name: "排序依據的策略類型" });
const picksOf = (page: Page) => page.getByRole("region", { name: "系統推薦：Spread" });
const watchOf = (page: Page) => page.getByRole("region", { name: "我的關注：Spread" });

/** 兩個方塊有沒有重疊（面積大於 1px²）。 */
function overlap(a: { x: number; y: number; width: number; height: number },
                 b: { x: number; y: number; width: number; height: number }) {
  const w = Math.min(a.x + a.width, b.x + b.width) - Math.max(a.x, b.x);
  const h = Math.min(a.y + a.height, b.y + b.height) - Math.max(a.y, b.y);
  return w > 1 && h > 1;
}

test("SU：導覽進頁 → 一張排行榜卡 → 列上有圖與操作 → 展開以券商資料為主 → 列上存成劇本 → 看劇本", async ({ page }) => {
  const hits = await routeBase(page, "superuser");
  const created = { ...sampleRow, id: "opp-new", symbol: "AAA", target_price: 120,
                    target_month: "2027-09", latest_analyzed_at: null, best_return: null };
  const posted: unknown[] = [];
  const legacyPosts: unknown[] = [];
  await page.route("**/api/scenarios", (route) => {
    if (route.request().method() === "POST") legacyPosts.push(route.request().postDataJSON());
    return route.fulfill({ json: posted.length ? [created] : [] });
  });
  // V3.1-T12（#433）：存成劇本走專用端點，只指名哪一列（0 次上游、0 次重算、不自動補齊）；
  // V3.3-B（#448）：連同使用者看到的那一份結果的版本識別。
  await page.route("**/api/opportunity/save-as-scenario", (route) => {
    posted.push(route.request().postDataJSON());
    return route.fulfill({ status: 201, json: { ...created, origin: null } });
  });
  await page.route("**/api/scenarios/opp-new", (route) =>
    route.fulfill({ json: { ...created, latest_result: null } }));

  await openFromNav(page);
  await expect(page.getByRole("banner", { name: "分析師頁首" })
    .getByText("測試資料，非真實市場資料")).toBeVisible();
  await expect(page.getByRole("button", { name: /搜尋選擇權/ })).toHaveCount(0);

  // 一張卡、兩個群組（關注在上、推薦在下）、同一組表頭（桌面才看得到）。
  await expect(card(page)).toBeVisible();
  const watch = watchOf(page);
  const picks = picksOf(page);
  const wBox = (await watch.boundingBox())!;
  const pBox = (await picks.boundingBox())!;
  expect(wBox.y + wBox.height).toBeLessThanOrEqual(pBox.y + 1);
  if (isDesktop()) {
    await expect(card(page).locator(".lb-colhead")).toBeVisible();
    await expect(card(page).locator(".lb-colhead > span")).toHaveText(
      ["#", "股票", "現價 → 平均目標價 · 漲跌", "分歧率 · PR · 券商", "最佳策略（Spread）· 到期日",
       "共識趨勢（60 個月）", "操作"]);
    // 兩類各一欄，欄位標題就是排序鈕。
    await expect(sortBy(page)).toHaveText(/Call \/ Put\s*Spread ▼/);
  } else {
    await expect(card(page).locator(".lb-colhead")).toHaveCount(0);      // 表頭只在桌面表格版面
  }

  // 排序控制在排行榜上（不在掃描設定裡）：依這台裝置存的 Spread，只有一張清單。
  await expect(page.getByRole("button", { name: /掃描設定/ })).toHaveAttribute("aria-expanded", "false");
  await expect(sortBy(page).getByRole("button", { name: /Spread/ })).toHaveAttribute("aria-pressed", "true");
  await expect(page.getByRole("region", { name: "系統推薦：Call / Put" })).toHaveCount(0);
  expect(hits.leaderboard.at(-1)).toContain("families=vertical-spread");

  // 桌面（表格列）：一列回答三個問題；沒有最大損失；列上直接有 Trend Chart、加入關注、存成劇本（不必展開）。
  // 手機（UX-02／#475 方案 C 漸進式揭露）：收合卡片只有名次、代號、策略數值、PR、現價→目標價、漲跌幅、分歧率與迷你走勢圖；
  // 關注、存成劇本、到期日、策略描述、成本、備註都在展開區。
  const aaa = picks.locator('li[data-symbol="AAA"]');
  const chart = aaa.getByRole("img", { name: /60 個月分析師分歧率走勢/ });
  await expect(chart).toBeVisible();
  await expect(chart.locator(".dt-threshold, .dt-threshold-abs, .dt-threshold-pr")).toHaveCount(0);
  await expect(aaa).not.toContainText("最大損失");
  await expect(aaa).not.toContainText(/前 \d+%/);
  if (isDesktop()) {
    await expect(aaa.locator(".lb-c-return")).toContainText("%");
    await expect(aaa.locator(".lb-c-spot")).toContainText("$100.00");
    await expect(aaa.locator(".lb-c-price .lb-c-target")).toContainText("$120.00");
    await expect(aaa.locator(".lb-c-cons .lb-c-disp")).toContainText(/分歧 \d+\.\d%/);
    await expect(aaa.locator(".lb-c-cons .lb-c-pr")).toContainText(/PR \d+/);
    await expect(aaa.locator(".lb-c-cons .lb-c-n")).toContainText(/\d+ 家/);
    await expect(aaa.locator(".lb-c-strat")).toContainText("Bull Call Spread");
    await expect(aaa.locator(".lb-c-expiry")).toContainText("2027-09-17");
    await expect(aaa.locator(".lb-c-cost")).toContainText(/每口 \$/);
    await expect(aaa.getByRole("group", { name: "走勢圖圖例" })).not.toContainText("門檻");   // FINAL-C3（#466）：沒有任何入選門檻線
    await expect(aaa.getByRole("button", { name: /^把 AAA .* 存成劇本$/ })).toBeVisible();
    await expect(aaa.getByRole("button", { name: /把 AAA (加入|移出)我的關注/ })).toBeVisible();
    await expect(picks.locator('li[data-symbol="EEE"]')).toContainText("失敗");
    await expect(picks.locator('li[data-symbol="EEE"] .lb-c-rank')).toHaveText("–");
    await expectNoCellOverlap(page);                       // 含股價過舊、沒有最佳策略的列
  } else {
    await expect(aaa.locator(".lbc-rank")).toHaveText("1");
    await expect(aaa.locator(".lbc-symbol")).toHaveText("AAA");
    await expect(aaa.locator(".lbc-metric")).toContainText(/Call \/ Put\s*[\d.]+%\s*Spread\s*[\d.]+%/);
    await expect(aaa.locator(".lbc-pr")).toContainText(/PR\d+/);
    await expect(aaa.locator(".lbc-price")).toContainText("$100.00");
    await expect(aaa.locator(".lbc-price")).toContainText("$120.00");
    await expect(aaa.locator(".lbc-price")).toContainText("+20.0%");
    await expect(aaa.locator(".lbc-disp")).toContainText(/分歧率\s*\d+\.\d%/);
    await expect(aaa.locator(".lb-mini-trend .dt-mini, .dt-legend")).toHaveCount(0);        // 迷你走勢沒有圖例列
    // 收合卡片上沒有：關注／存成劇本、到期日與錨點、策略描述、成本、券商數、備註與狀態。
    for (const name of [/存成劇本/, /我的關注/]) await expect(aaa.getByRole("button", { name })).toHaveCount(0);
    for (const gone of ["2027-09-17", "錨點", "Bull Call Spread", "每口", "7 家"]) {
      await expect(aaa.locator(".lb-head")).not.toContainText(gone);
    }
    const eee = picks.locator('li[data-symbol="EEE"]');
    await expect(eee.locator(".lbc-metric")).toHaveText("計算失敗");                        // 簡短文字取代「—」
    await expect(eee.locator(".lbc-rank")).toHaveText("–");
    await expect(eee.locator(".lb-head")).not.toContainText("沒有自動重試");                // 完整原因在展開區
  }
  await noHorizontalScroll(page);

  // 版面：手機上下排列（圖在共識之下、策略之上，圖有足夠寬度）；桌面左右並排（資訊在左、圖與操作在右），不是放大的卡片。
  const vw = page.viewportSize()!.width;
  if (isDesktop()) {
    const box = async (sel: string) => (await aaa.locator(`.lb-head > ${sel}`).boundingBox())!;
    const [cons, trend, strat, acts] = [await box(".lb-c-cons"), await box(".lb-c-trend"),
                                        await box(".lb-c-strat"), await box(".lb-c-actions")];
    void cons;
    expect(trend.x).toBeGreaterThan(strat.x + strat.width - 1);        // 圖在策略資訊右邊
    expect(acts.x).toBeGreaterThanOrEqual(trend.x + trend.width - 1);  // 操作在圖右邊
    const rowH = (await aaa.locator(".lb-head").boundingBox())!.height;
    expect(rowH).toBeLessThan(125);                                     // 高資訊密度，不是巨型卡片
    expect(trend.width).toBeGreaterThan(150);
  } else {
    // 手機收合卡片：第一列 → 第二列 → 迷你走勢圖（由上到下），彼此不重疊、不超出視窗寬度；圖佔滿一列寬度。
    const part = async (sel: string) => (await aaa.locator(`.lb-head ${sel}`).first().boundingBox())!;
    const [r1, r2, ch] = [await part(".lbc-row1"), await part(".lbc-row2"), await part(".lbc-chart")];
    expect(r2.y).toBeGreaterThanOrEqual(r1.y + r1.height - 1);
    expect(ch.y).toBeGreaterThanOrEqual(r2.y + r2.height - 1);
    const headW = (await aaa.locator(".lb-head").boundingBox())!.width;
    expect(ch.width).toBeGreaterThanOrEqual(headW - 28 - 1);
    expect(Math.round(ch.height)).toBe(64);
    for (const sel of [".lbc-rank", ".lbc-symbol", ".lbc-metric", ".lbc-pr", ".lbc-price", ".lbc-disp"]) {
      const b = await part(sel);
      expect(b.x + b.width, sel).toBeLessThanOrEqual(vw + 1);
    }
    const [rank, sym, metric, pr] = [await part(".lbc-rank"), await part(".lbc-symbol"), await part(".lbc-metric"), await part(".lbc-pr")];
    for (const [a, b] of [[rank, sym], [sym, metric], [metric, pr]] as const) expect(overlap(a, b)).toBe(false);
    const [price, disp] = [await part(".lbc-price"), await part(".lbc-disp")];
    expect(overlap(price, disp)).toBe(false);
  }

  // 在圖上點擊看月份讀數；不會展開這一列。
  const cbox = (await chart.boundingBox())!;
  await chart.click({ position: { x: cbox.width * 0.5, y: cbox.height * 0.5 } });
  await expect(chart.locator(".chart-tooltip")).toBeVisible();
  if (isDesktop()) {
    await expect(chart.locator(".chart-tooltip")).toContainText(/\d{4}\/\d{2}/);       // 月份寫法 YYYY/MM
  } else {
    await expect(aaa.locator(".lbc-disp")).toContainText(/^\d{4}\/\d{2}/);            // 讀數在第二列右側，不是圖內浮框
    await expect(chart.locator(".dt-bubble")).toHaveCount(0);
  }
  await expect(aaa).not.toHaveClass(/is-open/);
  await expect(picks.getByRole("region", { name: "AAA 展開明細" })).toHaveCount(0);

  // 展開：整列（圖與操作以外的地方）可點。第一層以券商資料為主；其他策略、資料品質預設收合、整條可點。
  await toggleRow(aaa, "AAA");
  const detail = picks.getByRole("region", { name: "AAA 展開明細" });
  await expect(detail).toBeVisible();
  if (!isDesktop()) {
    // 手機展開區最上面是「最佳策略」：策略、到期日與錨點、條件收益率、每口成本、兩顆 ≥ 44 px 的按鈕；其後才是券商資料。
    const bestSec = aaa.getByRole("region", { name: "AAA 最佳策略" });
    await expect(bestSec).toBeVisible();
    for (const t of ["Bull Call Spread", "2027-09-17", "錨點 ±0 天", "條件收益率", "每口成本"]) await expect(bestSec).toContainText(t);
    // 兩類各一段、各自的〔存成劇本〕；加上一顆關注鈕——熱區都 ≥ 44 px。
    for (const fam of ["Call / Put", "Spread"]) {
      const block = bestSec.getByRole("region", { name: `AAA 最佳 ${fam} 策略` });
      expect((await block.getByRole("button", { name: /存成劇本/ }).boundingBox())!.height).toBeGreaterThanOrEqual(44);
    }
    expect((await bestSec.getByRole("button", { name: /把 AAA (加入|移出)我的關注/ }).boundingBox())!.height)
      .toBeGreaterThanOrEqual(44);
    const [bsBox, dBox] = [(await bestSec.boundingBox())!, (await detail.boundingBox())!];
    expect(bsBox.y + bsBox.height).toBeLessThanOrEqual(dBox.y + 1);
  }
  const firmsBox = (await detail.getByRole("region", { name: "個別券商目標價" }).boundingBox())!;
  const othersBar = detail.getByRole("button", { name: /其他合格策略/ });
  const qualityBar = detail.getByRole("button", { name: /資料品質與詳細時間/ });
  const [o, q] = [(await othersBar.boundingBox())!, (await qualityBar.boundingBox())!];
  expect(firmsBox.y + firmsBox.height).toBeLessThanOrEqual(o.y + 1);   // 順序：券商資料 → 其他策略 → 資料品質
  if (isDesktop()) expect(o.x).toBeLessThan(q.x); else expect(o.y + o.height).toBeLessThanOrEqual(q.y + 1);
  // 手機：圖在列上、展開區沒有圖（維持原本資訊量）；桌面（FINAL-C3／#466）：券商資料之後有完整 Trend Chart 面板。
  await expect(detail.getByRole("region", { name: "共識趨勢" })).toHaveCount(isDesktop() ? 1 : 0);
  if (isDesktop()) {
    const trendBox = (await detail.getByRole("region", { name: "共識趨勢" }).boundingBox())!;
    expect(firmsBox.y + firmsBox.height).toBeLessThanOrEqual(trendBox.y + 1);              // 券商資料仍在最前面
    expect(trendBox.y + trendBox.height).toBeLessThanOrEqual(o.y + 1);                      // 面板在其他策略之前
  }
  await expect(detail.getByRole("table", { name: "各腿報價" })).toHaveCount(0);            // C4：沒有各腿驗算表
  await expect(detail.getByRole("list", { name: "收益率驗算步驟" })).toHaveCount(0);       // 沒有五步算式
  // 券商資料：完整個別券商表（每一家都在）、最低／平均／最高。
  const firms = detail.getByRole("table", { name: "個別券商目標價明細" });
  await expect(firms.getByRole("row")).toHaveCount(1 + boardDetail.consensus_detail.effective.length);
  await expect(detail.getByLabel("目標價範圍")).toContainText("最低");
  // 兩個收合區：預設收合、整條可點（有背景與展開箭頭），點開才有內容。
  await expect(othersBar).toHaveAttribute("aria-expanded", "false");
  await expect(qualityBar).toHaveAttribute("aria-expanded", "false");
  await expect(othersBar.locator(".lb-fold-arrow")).toBeVisible();
  expect(o.height).toBeGreaterThanOrEqual(44);                         // 夠大的點擊區
  expect(o.width).toBeGreaterThan(200);
  await expect(detail.getByRole("table", { name: "其他合格策略" })).toHaveCount(0);
  await expect(detail.locator(".lb-quality")).toHaveCount(0);
  await othersBar.click();
  await expect(detail.getByRole("table", { name: "其他合格策略" })).toBeVisible();
  // 策略名稱欄不能被其他欄擠成一字一行（手機改成兩行式、桌面才用四欄）。
  const nameBox = (await detail.locator(".lb-other-name").first().boundingBox())!;
  expect(nameBox.width).toBeGreaterThan(150);
  await expect(detail.locator(".lb-other-save").first()).toBeVisible();
  await qualityBar.click();
  await expect(detail.locator(".lb-quality")).toContainText("共識版本");
  await expect(detail.locator(".lb-quality")).toContainText("共識趨勢口徑");
  await noHorizontalScroll(page);

  // 存成劇本在列上（不必展開），只指名被點的那一列＋使用者看到的版本識別。
  const actions = isDesktop() ? aaa.locator(".lb-c-actions")
    : aaa.getByRole("region", { name: "AAA 最佳 Spread 策略" });
  await actions.getByRole("button", { name: /^把 AAA .* 存成劇本$/ }).click();
  const link = actions.getByRole("link", { name: "看劇本" });
  await expect(link).toBeVisible();
  const entry = board.picks.boards["vertical-spread"].entries[0];
  const best = entry.best;
  expect(posted).toEqual([{ symbol: best.symbol, family: best.family,
                            candidate_key: best.candidate_key, computed_at: entry.computed_at,
                            consensus_snapshot_id: entry.strategy_snapshot_id }]);
  expect(legacyPosts).toEqual([]);
  await link.click();
  await expect(page).toHaveURL(/#\/s\/opp-new$/);
  expect(hits.search).toBe(0);
});

test("排序（#495）：第一次使用是 Call / Put 由高到低；點另一類改排序、再點切換升降冪；只重讀排行榜", async ({ page }) => {
  const hits = await routeBase(page, "superuser", board, null);
  await page.goto("/#/opportunity");
  await expect(page.getByRole("region", { name: "系統推薦：Call / Put" })).toBeVisible();
  const last = () => new URL(hits.leaderboard.at(-1)!).searchParams;
  expect([last().get("families"), last().get("sort"), last().get("direction")])
    .toEqual(["single-leg", "return", "desc"]);
  await expect(card(page).locator(".lb-summary")).toHaveText("依 Call / Put 的達標報酬由高到低排序");

  await sortBy(page).getByRole("button", { name: /Spread/ }).click();
  await expect(picksOf(page)).toBeVisible();
  await expect.poll(() => last().get("families")).toBe("vertical-spread");
  await sortBy(page).getByRole("button", { name: /Spread/ }).click();
  await expect.poll(() => last().get("direction")).toBe("asc");
  await card(page).getByRole("combobox", { name: "排序指標" }).selectOption("cost");
  await expect.poll(() => [last().get("sort"), last().get("direction")].join()).toBe("cost,asc");
  await expect(card(page).locator(".lb-summary")).toHaveText("依 Spread 的每口成本由低到高排序 · 各策略報酬下方金額為每口成本");

  // 解耦：0 次掃描、0 次設定寫入、0 次上游類請求。
  expect(hits.scanPosts).toHaveLength(0);
  expect(hits.settingsPut).toHaveLength(0);
  expect(hits.search).toBe(0);
  expect(hits.consensus).toBe(0);
  // 排序控制的熱區 ≥ 44px。
  for (const el of await sortBy(page).getByRole("button").all()) {
    expect((await el.boundingBox())!.height).toBeGreaterThanOrEqual(44);
  }
  // 重新整理：沿用本機偏好，第一個請求就是它。
  const before = hits.leaderboard.length;
  await page.reload();
  await expect(picksOf(page)).toBeVisible();
  expect(new URL(hits.leaderboard[before]).search)
    .toContain("families=vertical-spread&sort=cost&direction=asc");
  await noHorizontalScroll(page);
});

test("掃描設定面板（UX-02／#475）：頁首只有兩顆主要操作；展開、恢復預設真的送出、版面不橫向捲動、不啟動掃描",
     async ({ page }) => {
  const hits = await routeBase(page, "superuser");
  await page.goto("/#/opportunity");
  await expect(picksOf(page)).toBeVisible();
  const head = page.getByRole("banner", { name: "分析師頁首" });
  expect(await head.getByRole("button").allTextContents()).toEqual(["掃描設定", "刷新行情"]);
  await expect(head.getByRole("combobox")).toHaveCount(0);                          // 排序不在頁首
  // 兩顆主要操作的點擊範圍 ≥ 44×44。
  for (const name of ["掃描設定", "刷新行情"]) {
    const box = (await head.getByRole("button", { name: new RegExp(name) }).boundingBox())!;
    expect(box.width).toBeGreaterThanOrEqual(44);
    expect(box.height).toBeGreaterThanOrEqual(44);
  }
  const settings = await openScanSettings(page);
  const percentile = settings.getByLabel("歷史共識排名門檻：PR ≥");
  await percentile.fill("65");
  await settings.getByRole("button", { name: "恢復預設" }).first().click();
  await expect(settings.getByRole("status")).toHaveText("已恢復預設（PR ≥ 80）");
  await expect(percentile).toHaveValue("80");
  expect(hits.settingsPut.map((b: any) => b.opportunity_search)).toEqual([{ percentile_max: 20 }]);
  expect(hits.scanPosts).toHaveLength(0);                                           // 設定變更不啟動掃描
  expect(hits.search).toBe(0);
  await noHorizontalScroll(page);
  // 同一顆按鈕收合。
  await page.getByRole("button", { name: /掃描設定/ }).click();
  await expect(page.getByRole("region", { name: "掃描設定" })).toHaveCount(0);
});

test("舊設定連結 #/settings/opportunity 進分析師頁並自動展開掃描設定（D3）", async ({ page }) => {
  await routeBase(page, "superuser");
  await page.goto("/#/settings/opportunity");
  await expect(picksOf(page)).toBeVisible();
  await expect(page.getByRole("button", { name: /掃描設定/ })).toHaveAttribute("aria-expanded", "true");
  await expect(page.getByRole("region", { name: "掃描設定" })).toBeVisible();
  await expect(page).toHaveURL(/#\/opportunity$/);
});

test("名詞說明：按 ⓘ 展開、在視窗內、再按收起", async ({ page }) => {
  await routeBase(page, "superuser");
  await page.goto("/#/opportunity");
  const btn = page.getByRole("button", { name: "名詞說明" });
  await expect(picksOf(page)).toBeVisible();
  await expect(page.getByRole("note", { name: "名詞說明" })).toHaveCount(0);
  await btn.click();
  const note = page.getByRole("note", { name: "名詞說明" });
  await expect(note).toBeVisible();
  await expect(note).toContainText("PR90＝目前共識集中程度約位於自身有效歷史月份的前 10%（比約 90% 的有效月份更集中）");
  await expect(note).toContainText("12 個月錨點");
  const nb = (await note.boundingBox())!;
  expect(nb.x).toBeGreaterThanOrEqual(0);
  expect(nb.x + nb.width).toBeLessThanOrEqual(page.viewportSize()!.width);
  await noHorizontalScroll(page);
  await btn.click();
  await expect(note).toHaveCount(0);
});

test("加入我的關注：桌面在列上（不必展開）、手機在展開區的最佳策略裡；重讀排行榜，展開中的 AAA 沒有被收掉", async ({ page }) => {
  const hits = await routeBase(page, "superuser");
  await page.goto("/#/opportunity");
  const picks = picksOf(page);
  await toggleRow(picks.locator('li[data-symbol="AAA"]'), "AAA");
  await expect(picks.getByRole("region", { name: "AAA 展開明細" })).toBeVisible();
  const before = hits.leaderboard.length;
  if (isDesktop()) {
    await picks.getByRole("button", { name: "把 EEE 加入我的關注" }).click();
    await expect(picks.locator('li[data-symbol="EEE"]')).not.toHaveClass(/is-open/);   // 按星號不會展開那一列
  } else {
    await expect(picks.locator('li[data-symbol="EEE"]').getByRole("button", { name: /我的關注/ })).toHaveCount(0);   // 收合時沒有
    await toggleRow(picks.locator('li[data-symbol="EEE"]'), "EEE");
    await picks.getByRole("region", { name: "EEE 最佳策略" }).getByRole("button", { name: "把 EEE 加入我的關注" }).click();
  }
  await expect.poll(() => hits.watchPost).toEqual([{ symbol: "EEE" }]);
  await expect.poll(() => hits.leaderboard.length).toBeGreaterThan(before);
  await expect(picks.locator('li[data-symbol="AAA"]')).toHaveClass(/is-open/);     // 重讀後仍展開
  await expect(picks.getByRole("region", { name: "AAA 展開明細" })).toBeVisible();
});

test("緊急關閉：說明分析師資料來源已關閉，不顯示排行榜", async ({ page }) => {
  const off = { ...board, source: { configured: false, name: null, is_fixture: false } };
  const hits = await routeBase(page, "superadmin", off);
  await page.goto("/#/opportunity");
  await expect(page.getByRole("heading", { name: "分析師資料來源已關閉" })).toBeVisible();
  await expect(page.getByText(/緊急關閉開關生效中/)).toBeVisible();
  await expect(card(page)).toHaveCount(0);
  await expect(page.getByText("測試資料，非真實市場資料")).toHaveCount(0);
  await noHorizontalScroll(page);
  expect(hits.search).toBe(0);
});

test("後端拒絕（403）：照實顯示後端訊息，沒有排行榜", async ({ page }) => {
  await routeBase(page, "superuser");
  await page.route("**/api/opportunity/leaderboard?*", (route) => route.fulfill({
    status: 403, json: { detail: "分析師頁目前只開放 Super User／Super Admin" } }));
  await page.goto("/#/opportunity");
  await expect(page.getByRole("alert").first())
    .toContainText("分析師頁目前只開放 Super User／Super Admin");
  await expect(card(page)).toHaveCount(0);
});

test("Normal：導覽沒有分析師入口；直接打網址導回首頁、不打分析師端點", async ({ page }) => {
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
  await expect(nav.getByRole("link", { name: /分析師/ })).toHaveCount(0);
  await expect(page.getByRole("heading", { name: "分析師", exact: true })).toHaveCount(0);
  expect(hit).toBe(0);
});

// ---------- 分析師資料（進階）：既有的更新與重試流程（LIVE-T3／#398）收在頁尾 ----------

test("分析師資料更新在掃描設定內（V3.5 #481 D7）：頁尾沒有進階區塊；打開面板才讀共識；按更新＝啟動 analyst 掃描", async ({ page }) => {
  const hits = await routeBase(page, "superuser");
  await page.goto("/#/opportunity");
  await expect(card(page)).toBeVisible();
  expect(hits.consensus).toBe(0);
  await expect(page.getByText("分析師資料（進階）")).toHaveCount(0);           // 頁尾區塊已移除

  await page.getByRole("button", { name: /掃描設定/ }).click();
  const panel = page.getByRole("region", { name: "分析師資料" });
  await expect(panel.getByRole("list", { name: "資料狀態" })
    .getByRole("listitem", { name: "今日更新" })).toContainText("已完成 24／57 檔、失敗 1 檔");
  expect(hits.consensus).toBeGreaterThan(0);
  const before = hits.scanPosts.length;
  await panel.getByRole("button", { name: "更新分析師資料" }).click();
  await expect.poll(() => hits.scanPosts.length).toBe(before + 1);
  expect(hits.scanPosts.at(-1)).toEqual({ scope: "all", mode: "analyst" });  // 全頁唯一的更新入口：開 analyst 掃描
  await noHorizontalScroll(page);
});

// ---- 手動全量掃描（V3.1-T8／#425；V3.2 #443 逐檔發布）----

test("刷新行情：進頁 0 次掃描 POST；已發布成果有變才重讀排行榜、展開中的列不被收掉", async ({ page }) => {
  const hits = await routeBase(page, "superuser");
  const done = scanView({
    status: "complete", step: "done", step_number: 5, step_label: "已發布", can_continue: false,
    published_at: "2026-09-28T01:05:00Z", finished_at: "2026-09-28T01:05:00Z",
    published: { consensus: 20, strategies: 5 }, pending: 0,
    banner: { kind: "complete", label: "全部完成" },
  });
  const posts: unknown[] = [];
  let releaseLast: () => void = () => undefined;
  const gate = new Promise<void>((resolve) => { releaseLast = resolve; });
  const responses = [
    batch(scanView({ published: { consensus: 2, strategies: 0 } })),
    batch(scanView({ published: { consensus: 2, strategies: 0 } })),                 // 沒有新成果
    batch(scanView({ published: { consensus: 8, strategies: 3 } })),
    batch(done, { done: true }),
  ];
  await page.route("**/api/opportunity/scan", async (route) => {
    if (route.request().method() !== "POST") return route.fulfill({ json: IDLE_SCAN });
    posts.push(route.request().postDataJSON());
    if (posts.length === 4) await gate;                              // 最後一批卡住，期間檢查畫面
    return route.fulfill({ json: responses[posts.length - 1] });
  });

  await page.goto("/#/opportunity");
  await expect(picksOf(page)).toBeVisible();
  await page.waitForTimeout(300);
  expect(posts).toHaveLength(0);                                     // 進頁 0 次掃描 POST
  expect(hits.leaderboard).toHaveLength(1);
  // 使用者正在看 AAA 的明細。
  await toggleRow(picksOf(page).locator('li[data-symbol="AAA"]'), "AAA");
  await expect(picksOf(page).getByRole("region", { name: "AAA 展開明細" })).toBeVisible();

  await page.getByRole("button", { name: "刷新行情", exact: true }).click();
  await expect.poll(() => posts.length).toBe(4);
  // 進度區：兩條進度、三個數字。
  const panel = page.getByRole("region", { name: "掃描進度" });
  await expect(panel.getByRole("progressbar", { name: "分析師資料進度" })).toBeVisible();
  await expect(panel.getByRole("progressbar", { name: "選擇權分析進度" })).toBeVisible();
  await expect(panel.getByLabel("掃描成果")).toContainText("已發布成果");
  // DB-02（#470）：第 1 批有第一個成果 → 立即重讀（前緣）；第 2 批沒有新成果＝不重讀；第 3 批的新成果落在 60 秒節流視窗內
  // → 先不重讀（合併，等視窗結束或掃描走完）。改善前這裡是 3 次。
  await expect.poll(() => hits.leaderboard.length).toBe(2);
  await page.waitForTimeout(500);
  expect(hits.leaderboard).toHaveLength(2);                          // 視窗內沒有第二次自動重讀
  await expect(picksOf(page).locator('li[data-symbol="AAA"]')).toHaveClass(/is-open/);
  await noHorizontalScroll(page);

  releaseLast();
  await expect.poll(() => hits.leaderboard.length).toBe(3);          // 掃描走完：立即重讀一次，把合併的成果一起帶上
  await expect(panel).toContainText("掃描完成");
  await expect(picksOf(page).locator('li[data-symbol="AAA"]')).toHaveClass(/is-open/);
  expect(posts).toEqual([{ scope: "all", mode: "quotes" }, { scan_id: "s1" }, { scan_id: "s1" }, { scan_id: "s1" }]);
  await noHorizontalScroll(page);
});

test("中斷：依工作分開說明原因與可恢復時間，不自動繼續；手動「繼續上次掃描」只帶 scan_id", async ({ page }) => {
  await routeBase(page, "superuser");
  const interrupted = scanView({
    status: "interrupted",
    interrupt: { reason: "upstream_cap", label: "分析師資料今日上游上限已用完",
                 resume_at: "2026-09-28T16:00:00Z" },
    work: {
      analyst: { total: 20, done: 8, failed: 0, remaining: 12, finished: false,
                 block: { reason: "upstream_cap", label: "分析師資料今日上游上限已用完",
                          resume_at: "2026-09-28T16:00:00Z", message: null } },
      options: { selected: 5, filtered: 3, done: 3, valid: 3, pending: 2, cooling: 0, block: null },
    },
  });
  const posts: unknown[] = [];
  await page.route("**/api/opportunity/scan", (route) => {
    if (route.request().method() === "POST") {
      posts.push(route.request().postDataJSON());
      return route.fulfill({ json: batch(interrupted, { stopped_reason: "upstream_cap" }) });
    }
    return route.fulfill({ json: { ...IDLE_SCAN, scan: interrupted, can_start: false } });
  });
  await page.goto("/#/opportunity");
  const panel = page.getByRole("region", { name: "掃描進度" });
  await expect(panel).toContainText("掃描已中斷");
  await expect(panel).toContainText("已中斷：分析師資料今日上游上限已用完");
  await expect(panel).toContainText("分析師資料：分析師資料今日上游上限已用完，台灣時間 9/29 00:00 後可繼續");
  await expect(panel).toContainText("已發布的成果都保留，已完成的不重抓");
  await expect(panel).toContainText("程式內量測，非 Vercel 計費用量");
  // UX-02（#475）：「刷新行情」在頁首（全頁唯一），有未完成的掃描時停用並寫出原因；進度卡內沒有。
  await expect(panel.getByRole("button", { name: "刷新行情", exact: true })).toHaveCount(0);
  const refreshAll = page.getByRole("button", { name: "刷新行情", exact: true });
  await expect(refreshAll).toBeDisabled();
  await expect(page.locator(".opp-refresh-why")).toContainText("有未完成的掃描");
  await page.waitForTimeout(600);
  expect(posts).toHaveLength(0);                                     // 沒有自動繼續
  await noHorizontalScroll(page);

  await panel.getByRole("button", { name: /^繼續上次掃描/ }).click();
  await expect.poll(() => posts.length).toBe(1);
  expect(posts).toEqual([{ scan_id: "s1" }]);
  await page.waitForTimeout(400);
  expect(posts).toHaveLength(1);                                     // 又被擋下：不再送
});

test("休市：「刷新行情」先提醒；先不要＝0 次 POST，仍要開始才送出", async ({ page }) => {
  await routeBase(page, "superuser");
  const posts: unknown[] = [];
  await page.route("**/api/opportunity/scan", (route) => {
    if (route.request().method() === "POST") {
      posts.push(route.request().postDataJSON());
      return route.fulfill({ json: batch(null, { done: true, market_open: false }) });
    }
    return route.fulfill({ json: { ...IDLE_SCAN, market_open: false } });
  });
  await page.goto("/#/opportunity");
  await page.getByRole("button", { name: "刷新行情", exact: true }).click();
  const dialog = page.getByRole("alertdialog", { name: "休市提醒" });
  await expect(dialog).toContainText("美股目前休市");
  await noHorizontalScroll(page);
  await dialog.getByRole("button", { name: "先不要" }).click();
  await page.waitForTimeout(300);
  expect(posts).toHaveLength(0);
  await page.getByRole("button", { name: "刷新行情", exact: true }).click();
  await page.getByRole("alertdialog", { name: "休市提醒" })
    .getByRole("button", { name: "仍要開始" }).click();
  await expect.poll(() => posts.length).toBe(1);
  expect(posts).toEqual([{ scope: "all", mode: "quotes" }]);
});

// V3.5／FINAL-C1（#464）：手機排行榜列有明確可辨識的展開／收合箭頭——可見、點得到、不干擾列上操作、不撐高列。
test("手機：每一列都有展開／收合箭頭；箭頭位置點得到展開按鈕、不被圖與操作蓋住；展開後箭頭轉向；不撐高列", async ({ page }) => {
  test.skip(isDesktop(), "手機專屬（桌面箭頭在最左欄，另有桌面測試）");
  await routeBase(page, "superuser");
  await openFromNav(page);
  const row = picksOf(page).locator(".lb-row").first();
  const head = row.locator(".lb-head");
  const toggle = row.locator(".lb-toggle");
  const chev = toggle.locator(".lb-chev");
  await row.scrollIntoViewIfNeeded();
  console.log(`FINAL-C1 mobile row head height = ${(await head.boundingBox())!.height}px`);
  await expect(chev).toBeVisible();
  const [tb, cb, hb] = [await toggle.boundingBox(), await chev.boundingBox(), await head.boundingBox()];
  // 展開按鈕（箭頭所在的實際點擊區域）≥ 44×44，且箭頭完整落在其中。
  expect(tb!.width).toBeGreaterThanOrEqual(44); expect(tb!.height).toBeGreaterThanOrEqual(44);
  expect(cb!.x).toBeGreaterThanOrEqual(tb!.x); expect(cb!.y).toBeGreaterThanOrEqual(tb!.y);
  expect(cb!.x + cb!.width).toBeLessThanOrEqual(tb!.x + tb!.width);
  expect(cb!.y + cb!.height).toBeLessThanOrEqual(tb!.y + tb!.height);
  // 箭頭中心點最上層的元素就是展開按鈕（沒有被 Trend Chart、操作按鈕或文字蓋住）。
  const top = await page.evaluate(([x, y]) => {
    const el = document.elementFromPoint(x, y);
    return el?.closest(".lb-toggle") ? "toggle" : (el?.className?.toString?.() ?? String(el));
  }, [cb!.x + cb!.width / 2, cb!.y + cb!.height / 2]);
  expect(top).toBe("toggle");
  // 箭頭不與 Trend Chart、操作按鈕重疊。
  for (const sel of [".lbc-chart", ".lbc-pr", ".lbc-metric"]) {
    const b = await head.locator(sel).first().boundingBox();
    if (b) expect(overlap(cb!, b), sel).toBe(false);
  }
  // 點箭頭：展開、aria-expanded 與箭頭方向改變；再點收合。
  const before = hb!.height;
  await page.mouse.click(cb!.x + cb!.width / 2, cb!.y + cb!.height / 2);
  await expect(toggle).toHaveAttribute("aria-expanded", "true");
  await expect(row).toHaveClass(/is-open/);
  const rotated = await chev.evaluate((el) => getComputedStyle(el).transform);
  expect(rotated).not.toBe("none");
  expect((await head.boundingBox())!.height).toBeCloseTo(before, 0);            // 展開不改變列頭高度
  await page.mouse.click(cb!.x + cb!.width / 2, cb!.y + cb!.height / 2);
  await expect(toggle).toHaveAttribute("aria-expanded", "false");
  console.log(`FINAL-C1 mobile head height = ${before}px; toggle = ${tb!.width}x${tb!.height}; chevron = ${cb!.width}x${cb!.height}`);
});

// ---- FINAL-C3（#466）：Trend Chart 改版驗收 ----
// 桌面表格列（≥ 1240px）維持改版前量到的尺寸（FINAL-C1 實測）；手機收合卡片改成方案 C（UX-02／#475）：151 px（±4）。
const BASE = {
  Desktop: { row: 121.4375, head: 120.4375, trend: [208, 84.4375], svg: 55.4375, mini: 13 },
} as const;

test("Trend Chart 改版後，桌面表格列高度與走勢格尺寸與改版前相同；手機收合卡片是方案 C 的 151 px（±4）、迷你圖 64 px", async ({ page }) => {
  await routeBase(page, "superuser");
  await openFromNav(page);
  const row = picksOf(page).locator(".lb-row").first();
  await row.scrollIntoViewIfNeeded();
  const box = async (sel: string) => (await row.locator(sel).first().boundingBox())!;
  if (isDesktop()) {
    const base = BASE.Desktop;
    expect((await row.boundingBox())!.height).toBeCloseTo(base.row, 0);
    expect((await box(".lb-head")).height).toBeCloseTo(base.head, 0);
    const trend = await box(".lb-c-trend");
    expect([trend.width, trend.height]).toEqual([expect.closeTo(base.trend[0], 0), expect.closeTo(base.trend[1], 0)]);
    expect((await box(".dispersion-trend-chart")).height).toBeCloseTo(base.svg, 0);
    expect((await box(".dt-mini")).height).toBeCloseTo(base.mini, 0);
  } else {
    expect(Math.abs((await row.boundingBox())!.height - 151)).toBeLessThanOrEqual(4);
    expect((await box(".dispersion-trend-chart")).height).toBeCloseTo(64, 0);
    await expect(row.locator(".dt-mini, .dt-legend, .dt-mini-note")).toHaveCount(0);
  }
  await noHorizontalScroll(page);
});

test("手機：按住並拖曳列上的走勢圖，讀數顯示在第二列右側（YYYY/MM 與當月實際數值）、圖內沒有浮框；放開後恢復；沒有任何門檻線", async ({ page }) => {
  test.skip(isDesktop(), "手機專屬");
  await routeBase(page, "superuser");
  await openFromNav(page);
  const card0 = picksOf(page).locator(".lb-row").first();
  const svg = card0.locator(".dispersion-trend-chart");
  const disp = card0.locator(".lbc-disp");
  await svg.scrollIntoViewIfNeeded();
  const b = (await svg.boundingBox())!;
  const fire = (type: string, fx: number) => svg.evaluate((el, [t, x, y]) => {
    el.dispatchEvent(new PointerEvent(t as string, { clientX: x as number, clientY: y as number, pointerId: 1,
                                                       pointerType: "touch", bubbles: true }));
  }, [type, b.x + b.width * fx, b.y + b.height / 2]);
  await expect(disp).toContainText("分歧率");
  await fire("pointerdown", 0.5);
  await expect(svg.locator(".chart-tooltip")).toHaveCount(1);                 // 掃描線與圓點
  await expect(svg.locator(".dt-bubble")).toHaveCount(0);                     // 沒有遮折線的浮框
  await expect(disp).not.toContainText("分歧率");
  const first = await disp.textContent();
  await fire("pointermove", 0.8);
  const second = await disp.textContent();
  expect(second).not.toBe(first);
  expect(first).toMatch(/^\d{4}\/\d{2}/);                                    // 月份寫法 YYYY/MM
  expect(first).toMatch(/\d+\.\d%|無有效資料/);
  await fire("pointerout", 0.8);                                   // 手指離開圖面（React 的 onPointerLeave 由 pointerout 換算）
  await expect(svg.locator(".chart-tooltip")).toHaveCount(0);
  await expect(disp).toContainText("分歧率");                                  // 放開後恢復
  await expect(svg.locator(".dt-threshold, .dt-threshold-abs, .dt-threshold-pr")).toHaveCount(0);
  await expect(svg.locator(".dt-current")).toHaveCount(1);                  // 目前點（帶光暈）；數字在圖例
});

test("桌面：展開後有完整 Trend Chart 面板——預設五年、1／3／5 年切換、最高／最低／平均隨區間、PR 固定、滑過看每月數值", async ({ page }) => {
  test.skip(!isDesktop(), "桌面專屬（手機不顯示面板，維持原本資訊量）");
  await routeBase(page, "superuser");
  await openFromNav(page);
  const row = picksOf(page).locator(".lb-row").first();
  await row.locator(".lb-toggle").click();
  const panel = row.getByRole("region", { name: "共識趨勢" });
  await expect(panel).toBeVisible();
  const group = panel.getByRole("group", { name: "圖表區間" });
  await expect(group.getByRole("button", { name: "5 年" })).toHaveAttribute("aria-pressed", "true");
  for (const name of ["1 年", "3 年", "5 年"]) {                            // 觸控／點擊目標 ≥ 44 px 高
    expect((await group.getByRole("button", { name }).boundingBox())!.height).toBeGreaterThanOrEqual(44);
  }
  const svg = panel.locator(".dispersion-trend-chart");
  await expect(svg.locator(".dt-threshold, .dt-threshold-abs, .dt-threshold-pr")).toHaveCount(0);
  const pr = panel.getByText("歷史共識排名（PR）").locator("..");
  const prBefore = await pr.textContent();
  const statsBefore = await panel.getByLabel(/的歷史$/).textContent();
  const linesBefore = await svg.locator("polyline.dt-line").evaluateAll((els) => els.map((e) => e.getAttribute("points")));
  await group.getByRole("button", { name: "1 年" }).click();
  await expect(group.getByRole("button", { name: "1 年" })).toHaveAttribute("aria-pressed", "true");
  await expect(panel.getByLabel(/的歷史$/)).not.toHaveText(statsBefore!);          // 最高／最低／平均隨區間改變
  await expect(panel.getByLabel(/的歷史$/)).toContainText("近 1 年的歷史");
  const linesAfter = await svg.locator("polyline.dt-line").evaluateAll((els) => els.map((e) => e.getAttribute("points")));
  expect(linesAfter).not.toEqual(linesBefore);
  expect(await pr.textContent()).toBe(prBefore);                                    // PR 固定，不隨區間改變
  const b = (await svg.boundingBox())!;                                             // 滑過圖面看每月數值
  await page.mouse.move(b.x + b.width * 0.5, b.y + b.height * 0.5);
  await expect(svg.locator(".chart-tooltip")).toHaveCount(1);
  expect(await svg.locator(".chart-tooltip").textContent()).toMatch(/\d+\.\d%|無有效資料/);
  await noHorizontalScroll(page);
});

/** 驗收截圖用的示意資料：固定種子的 60 個月隨機漫步（缺 3 個月＝斷點），尾端接近各檔的目前分歧率。非真實股票。 */
function demoSeries(seed: number, endPct: number) {
  let st = seed;
  const rnd = () => (st = (st * 16807) % 2147483647) / 2147483647;
  const walk: number[] = [];
  let v = endPct + 5;
  for (let i = 0; i < 60; i += 1) {
    v += (rnd() - 0.5) * 2.6 + (endPct + 3 - v) * 0.05;
    walk.push(Math.max(3, Math.min(24, v)));
  }
  const lift = endPct + 0.5 - walk[59];
  return walk.map((x, i) => {
    const idx = 2021 * 12 + 8 + i;                                   // 2021-09 … 2026-08
    const on = `${Math.floor(idx / 12)}-${String((idx % 12) + 1).padStart(2, "0")}-28`;
    const gap = [14, 15, 41].includes(i);
    const d = Math.max(2.5, x + lift * (i / 59) ** 2) / 100;
    return { on, n_analysts: 8, mean: 100, stdev: gap ? null : d * 100, dispersion: gap ? null : d,
             qualified: !gap, reason: gap ? "insufficient_analysts" : null };
  });
}

async function routeDemoData(page: Page) {
  const b = structuredClone(board) as any;
  let seed = 11;
  for (const sym of Object.keys(b.trends)) {
    b.trends[sym].series = demoSeries((seed += 7), b.trends[sym].current.dispersion * 100);
  }
  const d = structuredClone(boardDetail) as any;
  d.consensus_detail.series = b.trends.AAA.series;
  await page.route("**/api/opportunity/leaderboard?*", (route) =>
    route.fulfill({ json: boardFor(route.request().url(), b) }));
  await page.route("**/api/opportunity/leaderboard/*", (route) => route.fulfill({ json: d }));
}

// ---- FINAL-C3（#466）：Owner 視覺驗收用截圖（只在設定 TREND_SHOTS_DIR 時才跑；平常 CI 不產生任何截圖）----
test("截圖：Trend Chart 手機與桌面實際渲染（Owner 視覺驗收）", async ({ page, browser }) => {
  const dir = process.env.TREND_SHOTS_DIR;
  test.skip(!dir, "只在要產生驗收截圖時設定 TREND_SHOTS_DIR");
  if (!isDesktop()) {
    await routeBase(page, "superuser");
    await routeDemoData(page);
    await openFromNav(page);
    const row = picksOf(page).locator(".lb-row").first();
    await row.scrollIntoViewIfNeeded();
    await row.screenshot({ path: `${dir}/mobile-row.png` });
    const svg = row.locator(".dispersion-trend-chart");
    const b = (await svg.boundingBox())!;
    await svg.evaluate((el, [x, y]) => el.dispatchEvent(new PointerEvent("pointerdown", {
      clientX: x as number, clientY: y as number, pointerId: 1, pointerType: "touch", bubbles: true })),
      [b.x + b.width * 0.62, b.y + b.height / 2]);
    await expect(svg.locator(".chart-tooltip")).toHaveCount(1);
    await row.screenshot({ path: `${dir}/mobile-row-scrub.png` });
    return;
  }
  const ctx = await browser.newContext({ viewport: { width: 1280, height: 900 }, deviceScaleFactor: 2 });
  const p2 = await ctx.newPage();
  await routeBase(p2, "superuser");
  await routeDemoData(p2);
  await openFromNav(p2);
  const picks = picksOf(p2);
  await picks.scrollIntoViewIfNeeded();
  await picks.screenshot({ path: `${dir}/desktop-table.png` });
  const row = picks.locator(".lb-row").first();
  await row.locator(".lb-toggle").click();
  const panel = row.getByRole("region", { name: "共識趨勢" });
  await expect(panel).toBeVisible();
  await panel.screenshot({ path: `${dir}/desktop-panel-5y.png` });
  await panel.getByRole("button", { name: "1 年" }).click();
  const svg = panel.locator(".dispersion-trend-chart");
  const b = (await svg.boundingBox())!;
  await p2.mouse.move(b.x + b.width * 0.55, b.y + b.height * 0.5);
  await expect(svg.locator(".chart-tooltip")).toHaveCount(1);
  await panel.screenshot({ path: `${dir}/desktop-panel-1y-hover.png` });
  await row.screenshot({ path: `${dir}/desktop-row-expanded.png` });
  await ctx.close();
});

// ---------- UX-02（#475）：手機方案 C 的實測（卡片高度、可見檔數、極端數值不溢出）與 PR 六級配色 ----------

const SYMS = ["AAA", "BBB", "CCC", "DDD", "EEE", "FFF", "GGG", "HHH", "JJJ", "KKK"];

/** 系統推薦兩個類型各 n 檔（複製 AAA 那一列；可逐檔調整），走勢資料帶示意的 60 個月序列（非真實股票）。 */
function manyBoard(n: number, mutate?: (e: any, i: number) => void) {
  const b = structuredClone(board) as any;
  let seed = 11;
  for (const fam of Object.keys(b.picks.boards)) {
    const base = b.picks.boards[fam].entries[0];
    b.picks.boards[fam].entries = Array.from({ length: n }, (_, i) => {
      const e = structuredClone(base);
      e.symbol = SYMS[i];
      if (e.best) e.best.symbol = SYMS[i];
      mutate?.(e, i);
      return e;
    });
    b.picks.boards[fam].total = n;
  }
  b.picks.symbols = SYMS.slice(0, n);
  for (let i = 0; i < n; i += 1) {
    const e = b.picks.boards["vertical-spread"].entries[i];
    b.trends[SYMS[i]] = { snapshot_id: e.published_snapshot_id, as_of: e.consensus.as_of,
      current: { dispersion: e.consensus.dispersion, as_of: e.consensus.as_of },
      series: demoSeries((seed += 7), (e.consensus.dispersion ?? 0.09) * 100) };
  }
  return b;
}

const visibleRowsAboveNav = async (page: Page, rows: ReturnType<Page["locator"]>) => {
  const nav = (await page.locator(".mtabs").boundingBox())!;
  const n = await rows.count();
  let complete = 0;
  for (let i = 0; i < n; i += 1) {
    const b = (await rows.nth(i).boundingBox())!;
    if (b.y >= -1 && b.y + b.height <= nav.y + 1) complete += 1;
  }
  return complete;
};

/** 直接進分析師頁（不經劇本庫首頁：首頁的手機頂欄在 SU 角色、≤ 375 px 時本來就會橫向溢出，不是這頁要量的東西）。 */
async function openDirect(page: Page) {
  await page.goto("/#/opportunity");
  await expect(picksOf(page)).toBeVisible();
}

// ---------- #495／D4：「其他合格策略」自己的 Call / Put｜Spread 切換 ----------

/** 切換只換那張表：不發任何請求、不寫本機偏好、不動排序與名次、不收別檔、不改最佳策略；存成劇本帶切到的那一類。 */
async function checkOthersToggle(page: Page) {
  const hits = await routeBase(page, "superuser");
  const posted: any[] = [];
  await page.route("**/api/opportunity/save-as-scenario", (route) => {
    posted.push(route.request().postDataJSON());
    return route.fulfill({ status: 201, json: { ...sampleRow, id: "opp-new", origin: null } });
  });
  await openDirect(page);
  // 頁尾說明是一段文字，不是列內的狀態小註記：不帶那顆前置圓點（長段落會把圓點壓成黑色橢圓）。
  expect(await page.getByText("不是預期報酬").evaluate((el) => getComputedStyle(el, "::before").content))
    .toBe("none");
  const picks = picksOf(page);
  const aaa = picks.locator('li[data-symbol="AAA"]');
  const eee = picks.locator('li[data-symbol="EEE"]');
  await toggleRow(eee, "EEE");
  await toggleRow(aaa, "AAA");
  // 最佳策略欄要看得到履約價：名稱放不下就換行，不可用「…」吃掉數字（手機收合卡沒有這一欄，寬度 0）。
  expect(await page.locator(".lb-c-strat").evaluateAll((els) =>
    els.filter((el) => el.scrollWidth > el.clientWidth + 0.5).map((el) => el.textContent))).toEqual([]);
  await aaa.getByRole("button", { name: /其他合格策略/ }).click();
  const group = aaa.getByRole("group", { name: "其他合格策略的策略類型" });
  const table = aaa.getByRole("table", { name: "其他合格策略" });
  const spread = group.getByRole("button", { name: "Spread" });
  const calls = group.getByRole("button", { name: "Call / Put" });
  await expect(spread).toHaveAttribute("aria-pressed", "true");
  await expect(table).toContainText("Bull Call Spread");
  for (const b of [spread, calls]) expect((await b.boundingBox())!.height).toBeGreaterThanOrEqual(44);

  const order = () => picks.locator("li[data-symbol]")
    .evaluateAll((els) => els.map((e) => e.getAttribute("data-symbol")));
  const state = async () => ({
    order: await order(),
    best: await aaa.getByRole("region", { name: "AAA 最佳策略" }).innerText(),
    sorted: await page.evaluate(() => window.localStorage.getItem("oc_sort_v1:main:analysts")),
    boards: hits.leaderboard.length, puts: hits.settingsPut.length, scans: hits.scanPosts.length,
  });
  const before = await state();
  const requests: string[] = [];
  page.on("request", (r) => { if (r.url().includes("/api/")) requests.push(r.url()); });

  await calls.click();
  await expect(calls).toHaveAttribute("aria-pressed", "true");
  await expect(table).not.toContainText("Spread");
  expect(await state()).toEqual(before);
  expect(requests).toEqual([]);
  // 別檔的展開狀態不變（列上的按鈕在前、底部收合箭頭在後，兩顆同名）。
  await expect(eee.getByRole("button", { name: /收合 EEE/ }).first()).toHaveAttribute("aria-expanded", "true");
  await noHorizontalScroll(page);
  const clipped = await table.locator(".lb-other > *").evaluateAll((els) =>
    (els as HTMLElement[]).filter((e) => e.offsetParent && e.scrollWidth - e.clientWidth > 0).length);
  expect(clipped, "其他合格策略表格有欄位被截斷").toBe(0);
  const shots = process.env.V35_SHOTS_DIR;                  // 只在要產生驗收截圖時設定
  if (shots) await aaa.screenshot({ path: `${shots}/analyst-${page.viewportSize()!.width}-others-calls.png` });

  await table.getByRole("button", { name: /存成劇本/ }).first().click();
  await expect.poll(() => posted.length).toBe(1);
  expect(posted[0]).toMatchObject({
    symbol: "AAA", family: "single-leg",
    candidate_key: boardDetail.by_family["single-leg"].rows[1].candidate_key,
    computed_at: boardDetail.computed_at, consensus_snapshot_id: boardDetail.strategy_snapshot_id });
}

test.describe("桌機 1280（#495／D4）", () => {
  test.use(process.env.V35_SHOTS_DIR ? { deviceScaleFactor: 2 } : {});   // 給人看的截圖用 2 倍

  test("其他合格策略切換類型只換那張表（0 請求、排序／名次／別檔展開不變）", async ({ page }) => {
    test.skip(!isDesktop(), "手機三種寬度在下面各自量");
    await checkOthersToggle(page);
  });
});

// 手機三種寬度要用「真的那個寬度的 layout viewport」：mobile 模擬下 `page.setViewportSize()` 不會改 `innerWidth`，
// 所以每個寬度各開一組測試、用 `test.use({ viewport })` 建立 context。
for (const width of [360, 375, 390]) {
  test.describe(`手機 ${width}px（UX-02／#475 方案 C 實測）`, () => {
    test.use({ viewport: { width, height: 844 } });

    test("其他合格策略切換類型只換那張表（0 請求、排序／名次／別檔展開不變）", async ({ page }) => {
      test.skip(isDesktop(), "手機專屬");
      await checkOthersToggle(page);
    });

    test("收合卡片 151 px（±4）、迷你圖 64 px、不橫向捲動、畫面完整可見檔數", async ({ page }) => {
      test.skip(isDesktop(), "手機專屬");
      await routeBase(page, "superuser", manyBoard(8));
      await openDirect(page);
      expect(await page.evaluate(() => window.innerWidth)).toBe(width);
      const rows = picksOf(page).locator(".lb-row");
      await expect(rows).toHaveCount(8);
      const heights = await rows.evaluateAll((els) => els.map((e) => e.getBoundingClientRect().height));
      for (const h of heights) expect(Math.abs(h - 151), `卡片高度 ${h}`).toBeLessThanOrEqual(4);
      expect(Math.max(...heights) - Math.min(...heights)).toBeLessThanOrEqual(1);          // 每張一樣高
      for (const svg of await rows.locator(".dispersion-trend-chart").all()) {
        expect(Math.round((await svg.boundingBox())!.height)).toBe(64);
      }
      await noHorizontalScroll(page);
      // 把第一檔推薦卡片捲到畫面最上面，數完整看得到幾檔（扣掉底部導覽）。
      await rows.first().evaluate((el) => window.scrollTo(0, el.getBoundingClientRect().top + window.scrollY));
      const complete = await visibleRowsAboveNav(page, rows);
      console.log(`UX-02 ${width}x844 collapsed card = ${heights[0]}px, complete cards on screen = ${complete}`);
      expect(complete).toBeGreaterThanOrEqual(4);
    });

    test("四位數股價與極端策略數值不溢出、不換行增高（三種排序都量）", async ({ page }) => {
      test.skip(isDesktop(), "手機專屬");
      const b = manyBoard(3, (e, i) => {
        if (i !== 0) return;
        e.symbol = "GOOGL";
        if (e.best) {
          e.best.symbol = "GOOGL";
          e.best.entry_cost = 123.4567;                       // 每口 $12,345.67
          e.best.max_loss_per_contract = 12345.67;
          e.best.target_return = 12.3456;                     // 1234.6%
        }
        // 兩類都是極端值（V3.5／#495 兩類並陳）。
        const other = e.by_family?.["single-leg"]?.best;
        if (other) Object.assign(other, { entry_cost: 123.4567, max_loss_per_contract: 12345.67, target_return: 12.3456 });
        Object.assign(e.consensus, { price: 1234.56, mean: 1480, target_upside_pct: 19.9, dispersion: 0.125,
                                     percentile: 0 });        // PR100
      });
      await routeBase(page, "superuser", b);
      await openDirect(page);
      const row = picksOf(page).locator('li[data-symbol="GOOGL"]');
      await expect(row).toBeVisible();
      const check = async (label: string) => {
        const r = await row.evaluate((el) => {
          const out: Record<string, unknown> = { height: el.getBoundingClientRect().height };
          for (const sel of [".lbc-row1", ".lbc-row2"]) {
            const box = el.querySelector(sel) as HTMLElement;
            const pr = box.getBoundingClientRect();
            out[sel] = { scrollOver: box.scrollWidth - box.clientWidth,
                         childOver: Math.max(...Array.from(box.children).map((c) => (c as HTMLElement).getBoundingClientRect().right - pr.right)) };
          }
          for (const sel of [".lbc-metric", ".lbc-metric-v", ".lbc-amt", ".lbc-cell", ".lbc-price"]) {
            out[sel] = Math.max(0, ...Array.from(el.querySelectorAll<HTMLElement>(sel))
              .map((c) => c.scrollWidth - c.clientWidth));      // > 0 ＝ 文字被截斷或溢出
          }
          return out;
        });
        console.log(`UX-02 ${width} ${label}:`, JSON.stringify(r));
        // 依成本／最大損失排序時兩類各多一行金額：卡片高 13 px。
        expect(Math.abs((r.height as number) - (label === "收益率" ? 151 : 164)), label).toBeLessThanOrEqual(4);
        for (const sel of [".lbc-row1", ".lbc-row2"]) {
          const o = r[sel] as { scrollOver: number; childOver: number };
          expect(o.scrollOver, `${label} ${sel} 橫向溢出`).toBeLessThanOrEqual(0);
          expect(o.childOver, `${label} ${sel} 子元素超出`).toBeLessThanOrEqual(0.5);
        }
        for (const sel of [".lbc-metric", ".lbc-metric-v", ".lbc-amt", ".lbc-cell", ".lbc-price"]) {
          expect(r[sel] as number, `${label} ${sel} 文字被截斷`).toBeLessThanOrEqual(0);
        }
        await noHorizontalScroll(page);
      };
      await check("收益率");
      for (const [id, label] of [["cost", "投入成本"], ["max_loss", "最大損失"]] as const) {
        await card(page).getByRole("combobox", { name: "排序指標" }).selectOption(id);
        await expect(row.locator(".lbc-metric")).toContainText(id === "cost" ? "每口" : "最大損失");
        await check(label);
      }
      await expect(row.locator(".lbc-price")).toContainText("$1234.56");        // `money()` 沒有千分位逗號
      await expect(row.locator(".lbc-pr")).toContainText("PR100");
    });

    test("掃描設定面板展開：頁面不橫向溢出，面板內每個控制項與頁首兩顆按鈕都在視窗內", async ({ page }) => {
      test.skip(isDesktop(), "手機專屬");
      await routeBase(page, "superuser");
      await openDirect(page);
      await openScanSettings(page);
      await noHorizontalScroll(page);
      const out = await page.evaluate(() => {
        const w = window.innerWidth;
        const over: string[] = [];
        const sels = [".opp-head-actions button", ".scan-settings", ".scan-settings button", ".scan-settings select",
                      ".scan-settings input", ".scan-settings .lb-seg", ".scan-settings .caption"];
        for (const sel of sels) {
          for (const el of Array.from(document.querySelectorAll(sel))) {
            const r = (el as HTMLElement).getBoundingClientRect();
            if (r.width > 0 && (r.right > w + 0.5 || r.left < -0.5)) over.push(`${sel} ${Math.round(r.left)}..${Math.round(r.right)} > ${w}`);
          }
        }
        return over;
      });
      expect(out, `溢出的元素：${out.join("；")}`).toEqual([]);
    });
  });
}

// 桌面表格：四位數股價「$1234.56 $1480.00 +19.9%」放得進價格欄、不壓到隔壁的分歧率欄（1240 與 1280 都量）。
test("桌面：四位數股價不溢出價格欄、不壓到隔壁欄位（1240／1280 px）", async ({ page }) => {
  test.skip(!isDesktop(), "桌面專屬");
  const b = manyBoard(3, (e, i) => {
    if (i !== 0) return;
    Object.assign(e.consensus, { price: 1234.56, mean: 1480, target_upside_pct: 19.9 });
  });
  await routeBase(page, "superuser", b);
  for (const width of [1240, 1280]) {
    await page.setViewportSize({ width, height: 800 });
    await openDirect(page);
    const rows = picksOf(page).locator(".lb-row");
    await expect(rows).toHaveCount(3);
    const r = await rows.evaluateAll((els) => els.map((el) => {
      const price = el.querySelector(".lb-c-price") as HTMLElement;
      const cons = el.querySelector(".lb-c-cons") as HTMLElement;
      const last = Array.from(price.children).at(-1) as HTMLElement;
      return { over: price.scrollWidth - price.clientWidth,
               gap: cons.getBoundingClientRect().left - last.getBoundingClientRect().right };
    }));
    for (const o of r) {
      expect(o.over, `${width}px 價格欄文字溢出`).toBeLessThanOrEqual(0);
      expect(o.gap, `${width}px 價格與分歧率之間的空隙`).toBeGreaterThanOrEqual(4);
    }
    await noHorizontalScroll(page);
  }
});

test("桌面：走勢面板橫軸文字互不重疊（含最右邊的「目前」）；月份寫成 YYYY/MM", async ({ page }) => {
  test.skip(!isDesktop(), "桌面專屬");
  await routeBase(page, "superuser");
  await openFromNav(page);
  const row = picksOf(page).locator(".lb-row").first();
  await row.locator(".lb-toggle").click();
  const panel = row.getByRole("region", { name: "共識趨勢" });
  await expect(panel).toBeVisible();
  for (const name of ["5 年", "3 年", "1 年"]) {
    await panel.getByRole("group", { name: "圖表區間" }).getByRole("button", { name }).click();
    const boxes = await panel.locator(".dispersion-trend-chart .dt-axis-label").evaluateAll((els) =>
      els.map((e) => { const r = e.getBoundingClientRect(); return { t: e.textContent ?? "", l: r.left, r: r.right }; })
         .filter((b) => /^\d{4}\/\d{2}$|^目前$/.test(b.t)).sort((a, b) => a.l - b.l));
    expect(boxes.length, `${name} 橫軸文字`).toBeGreaterThanOrEqual(2);
    expect(boxes.at(-1)!.t).toBe("目前");
    for (let i = 1; i < boxes.length; i++) {
      expect(boxes[i].l - boxes[i - 1].r, `${name} 「${boxes[i - 1].t}」與「${boxes[i].t}」`).toBeGreaterThanOrEqual(2);
    }
  }
});

// PR 六級配色：只有數字有顏色（computed style 與 token 一致），沒有背景、外框；手機與桌面同一套。
const PR_RGB: Record<string, string> = {
  g90: "rgb(18, 130, 59)", g80: "rgb(11, 127, 117)", g60: "rgb(50, 110, 209)",
  g40: "rgb(104, 114, 129)", g20: "rgb(171, 94, 5)", g0: "rgb(220, 38, 38)", none: "rgb(104, 114, 129)",
};

test("PR 六級配色：每個區間邊界的顏色正確；只有數字變色，沒有背景色塊或外框（手機與桌面）", async ({ page }) => {
  // percentile → 顯示的 PR：0.10→90、0.1001→89、0.20→80、0.2001→79、0.40→60、0.4001→59、0.60→40、0.6001→39、0.80→20、0.8001→19、1→0
  const CASES: [number | null, string, string][] = [
    [0, "100", "g90"], [0.1, "90", "g90"], [0.1001, "89", "g80"], [0.2, "80", "g80"], [0.2001, "79", "g60"],
    [0.4, "60", "g60"], [0.4001, "59", "g40"], [0.6, "40", "g40"], [0.6001, "39", "g20"], [0.8, "20", "g20"],
    [0.8001, "19", "g0"], [1, "0", "g0"], [null, "—", "none"],
  ];
  const b = manyBoard(CASES.length, (e, i) => {
    const [p] = CASES[i];
    if (p === null) Object.assign(e.consensus, { status: "insufficient_history", percentile: null });
    else e.consensus.percentile = p;
  });
  await routeBase(page, "superuser", b);
  await openDirect(page);
  const rows = picksOf(page).locator(".lb-row");
  await expect(rows).toHaveCount(CASES.length);
  for (let i = 0; i < CASES.length; i += 1) {
    const [, shown, grade] = CASES[i];
    const num = rows.nth(i).locator(".pr-num").first();
    await expect(num).toHaveText(shown);
    await expect(num).toHaveAttribute("data-pr-grade", grade);
    const st = await num.evaluate((el) => {
      const c = getComputedStyle(el);
      return { color: c.color, bg: c.backgroundColor, borderTop: c.borderTopWidth, borderLeft: c.borderLeftWidth,
               outline: c.outlineStyle, shadow: c.boxShadow, deco: c.textDecorationLine };
    });
    expect(st.color, `PR ${shown}`).toBe(PR_RGB[grade]);
    expect(st.bg).toBe("rgba(0, 0, 0, 0)");
    expect([st.borderTop, st.borderLeft]).toEqual(["0px", "0px"]);
    expect(st.shadow).toBe("none");
    // 「PR」兩個字本身維持原本的文字色，不上分級色。
    const wrapColor = await rows.nth(i).locator(".lbc-pr, .lb-c-pr").first()
      .evaluate((el) => getComputedStyle(el).color);
    expect(wrapColor).not.toBe(PR_RGB[grade]);
  }
  await noHorizontalScroll(page);
});

test("手機：PR 上色不增加卡片高度（六級都是 151 px ±4）", async ({ page }) => {
  test.skip(isDesktop(), "手機專屬");
  const b = manyBoard(6, (e, i) => { e.consensus.percentile = [0.05, 0.15, 0.3, 0.5, 0.7, 0.9][i]; });
  await routeBase(page, "superuser", b);
  await openDirect(page);
  const hs = await picksOf(page).locator(".lb-row").evaluateAll((els) => els.map((e) => e.getBoundingClientRect().height));
  for (const h of hs) expect(Math.abs(h - 151)).toBeLessThanOrEqual(4);
});

// ---- UX-02（#475）：Owner 視覺驗收用截圖（只在設定 ANALYST_SHOTS_DIR 時才跑；平常 CI 不產生任何截圖）----
test("截圖：分析師頁手機與桌面實際渲染（Owner 視覺驗收）", async ({ browser }) => {
  const dir = process.env.ANALYST_SHOTS_DIR;
  test.skip(!dir, "只在要產生驗收截圖時設定 ANALYST_SHOTS_DIR");
  const demo = manyBoard(6, (e, i) => {
    e.consensus.percentile = [0.05, 0.15, 0.3, 0.5, 0.7, 0.9][i];
    if (i === 1) { e.consensus.price = 1234.56; e.consensus.mean = 1480; e.consensus.target_upside_pct = 19.9; }
    if (i === 4) { e.best = null; e.status = "no_candidates"; e.family_status = { code: "no_candidates", label: "沒有合格策略", message: "這個策略類型沒有合格策略" }; }
  });
  const d = structuredClone(boardDetail) as any;
  d.consensus_detail.series = demo.trends.AAA.series;
  const setup = async (p: Page) => {
    await routeBase(p, "superuser", demo);
    await p.route("**/api/opportunity/leaderboard/*", (route) => route.fulfill({ json: d }));
    await openDirect(p);
  };
  if (!isDesktop()) {
    // 每個寬度各開一個新的 iPhone 情境（真的那個寬度的 layout viewport）：手機模擬下反覆 `setViewportSize()`
    // 會讓視覺視窗錯位（頁面右邊被切、起點偏移），截圖就不是使用者真的會看到的畫面。
    const { defaultBrowserType: _ignored, ...iphone } = devices["iPhone 13"];
    const openAt = async (width: number) => {
      const ctx = await browser.newContext({ ...iphone, viewport: { width, height: 844 }, deviceScaleFactor: 2 });
      const m = await ctx.newPage();
      await setup(m);
      return { ctx, m };
    };
    for (const width of [360, 375]) {
      const { ctx, m } = await openAt(width);
      await picksOf(m).locator(".lb-row").first().evaluate((el) => window.scrollTo(0, el.getBoundingClientRect().top + window.scrollY - 70));
      await m.screenshot({ path: `${dir}/mobile-${width}-collapsed.png` });
      await ctx.close();
    }
    const { ctx: ctx390, m: page } = await openAt(390);
    await page.screenshot({ path: `${dir}/mobile-390-top.png` });
    await page.screenshot({ path: `${dir}/mobile-390-full.png`, fullPage: true });
    const picks = picksOf(page);
    await picks.locator(".lb-row").first().evaluate((el) => window.scrollTo(0, el.getBoundingClientRect().top + window.scrollY - 70));
    await page.screenshot({ path: `${dir}/mobile-390-collapsed.png` });
    const first = picks.locator(".lb-row").first();
    await first.scrollIntoViewIfNeeded();
    const svg = first.locator(".dispersion-trend-chart");
    const bb = (await svg.boundingBox())!;
    await svg.evaluate((el, [x, y]) => el.dispatchEvent(new PointerEvent("pointerdown", {
      clientX: x as number, clientY: y as number, pointerId: 1, pointerType: "touch", bubbles: true })),
      [bb.x + bb.width * 0.62, bb.y + bb.height / 2]);
    await expect(first.locator(".lbc-disp")).toContainText(/^\d{4}\/\d{2}/);
    await first.screenshot({ path: `${dir}/mobile-390-card-scrub.png` });
    await svg.evaluate((el) => el.dispatchEvent(new PointerEvent("pointerout", { pointerId: 1, pointerType: "touch", bubbles: true })));
    await first.screenshot({ path: `${dir}/mobile-390-card-collapsed.png` });
    await picks.locator(".lb-row").nth(1).screenshot({ path: `${dir}/mobile-390-card-extreme.png` });
    await picks.locator(".lb-row").nth(4).screenshot({ path: `${dir}/mobile-390-card-no-strategy.png` });
    await toggleRow(first, "AAA");
    await expect(first.getByRole("region", { name: "AAA 展開明細" })).toBeVisible();
    await first.scrollIntoViewIfNeeded();
    await first.screenshot({ path: `${dir}/mobile-390-card-expanded.png` });
    await first.getByRole("button", { name: /資料品質與詳細時間/ }).click();
    await first.getByRole("button", { name: /其他合格策略/ }).click();
    await first.screenshot({ path: `${dir}/mobile-390-card-expanded-folds.png` });
    await toggleRow(first, "AAA");
    await page.evaluate(() => window.scrollTo(0, 0));
    await page.getByRole("button", { name: /掃描設定/ }).click();
    await expect(page.getByRole("region", { name: "掃描設定" })).toBeVisible();
    await page.screenshot({ path: `${dir}/mobile-390-settings-open.png`, fullPage: false });
    await page.screenshot({ path: `${dir}/mobile-390-settings-open-full.png`, fullPage: true });
    await ctx390.close();
    return;
  }
  const ctx = await browser.newContext({ viewport: { width: 1280, height: 900 }, deviceScaleFactor: 2 });
  const p2 = await ctx.newPage();
  await setup(p2);
  await p2.screenshot({ path: `${dir}/desktop-1280-top.png` });
  const picks = picksOf(p2);
  await picks.scrollIntoViewIfNeeded();
  await picks.screenshot({ path: `${dir}/desktop-1280-table.png` });
  const row = picks.locator(".lb-row").first();
  await row.locator(".lb-toggle").click();
  await expect(row.getByRole("region", { name: "共識趨勢" })).toBeVisible();
  await row.screenshot({ path: `${dir}/desktop-1280-row-expanded.png` });
  await row.locator(".lb-toggle").click();
  await p2.evaluate(() => window.scrollTo(0, 0));
  await p2.getByRole("button", { name: /掃描設定/ }).click();
  await expect(p2.getByRole("region", { name: "掃描設定" })).toBeVisible();
  await p2.screenshot({ path: `${dir}/desktop-1280-settings-open.png` });
  await ctx.close();
});



// V3.5-UX-01（#482）：展開內容最底部的收合箭頭——真瀏覽器操作（手機 iPhone 與桌面各跑一次）。
// 證據截圖（需要時）：EVIDENCE_DIR=docs/research/evidence/v35/ux-01 npx playwright test e2e/opportunity.spec.ts -g 底部收合
test("底部收合箭頭：展開後捲到底、按箭頭 → 收合這一檔並定位回它的列首，不被頂欄遮住、不跳到別檔", async ({ page }, testInfo) => {
  await routeBase(page, "superuser");
  await page.goto("/#/opportunity");
  const picks = picksOf(page);
  await expect(picks).toBeVisible();
  const rows = picks.locator(".lb-row");
  const symbols = await rows.evaluateAll((els) => els.map((e) => (e as HTMLElement).dataset.symbol!));
  const symbol = symbols[symbols.length - 1];                           // 最後一檔：上面還有別檔，才看得出有沒有跳錯
  const row = picks.locator(`.lb-row[data-symbol="${symbol}"]`);
  const shot = async (name: string) => {
    const dir = process.env.EVIDENCE_DIR;
    if (dir) await page.screenshot({ path: `${dir}/${testInfo.project.name}-${name}.png`, fullPage: false });
  };

  const collapsedH = (await row.locator(".lb-head").boundingBox())!.height;
  await toggleRow(row, symbol);
  const bottom = row.locator(".lb-collapse-btn");
  await expect(bottom).toBeVisible();
  await expect(bottom).toHaveAccessibleName(new RegExp(`^收合 ${symbol} .*（回到這一檔）$`));
  expect(await bottom.textContent()).toBe("");                          // 沒有可見說明文字
  const hit = (await bottom.boundingBox())!;
  expect(hit.width).toBeGreaterThanOrEqual(44);
  expect(hit.height).toBeGreaterThanOrEqual(44);
  await bottom.scrollIntoViewIfNeeded();
  await shot("1-expanded-bottom-arrow");
  const before = await page.evaluate(() => window.scrollY);
  expect(before).toBeGreaterThan(0);                                    // 確實是捲到下面才按的

  await bottom.click();
  await expect(row.locator(".lb-toggle")).toHaveAttribute("aria-expanded", "false");
  await expect(row.locator(".lb-collapse-btn")).toHaveCount(0);
  // 視窗定位回「這一檔」：列首在頂欄下方、整列在視窗內；沒有跳回排行榜頂部或別檔
  // 固定頂欄：桌面是 `.topbar`（68 px，sticky）；手機的分析師頁沒有固定頂欄（頁首跟著頁面捲動）＝0。
  const barLoc = page.locator(".topbar:visible");
  const bar = (await barLoc.count()) > 0 ? await barLoc.first().boundingBox() : null;
  const barBottom = bar ? bar.y + bar.height : 0;
  await expect.poll(async () => (await row.boundingBox())!.y, { timeout: 3000 })
    .toBeGreaterThanOrEqual(barBottom - 1);
  const box = (await row.boundingBox())!;
  const vh = page.viewportSize()!.height;
  expect(box.y + box.height).toBeLessThanOrEqual(vh);                  // 整列在視窗內（最後一檔下面沒有更多內容時，
                                                                         // 瀏覽器無法再往上捲，所以不要求貼在視窗最上緣）
  expect(await page.evaluate(() => window.scrollY)).toBeGreaterThan(0); // 沒有跳回頁面頂端
  await expect(row.locator(".lb-toggle")).toBeFocused();
  expect((await row.locator(".lb-head").boundingBox())!.height).toBeCloseTo(collapsedH, 0); // 收合卡片高度不變
  await shot("2-collapsed-positioned");
  await noHorizontalScroll(page);
});

/* ---------- #496：「＋ 新增」一次點擊就能加關注 ---------- */

/** 排行榜樣本換成指定的關注清單（每檔借樣本的第一列當內容）。 */
function withWatch(symbols: string[]) {
  const boards = Object.fromEntries(ALL.map((f) => {
    const sampleEntry = board.picks.boards[f].entries[0];
    const entries = symbols.map((s) => ({ ...sampleEntry, symbol: s, name: s }));
    return [f, { entries, total: entries.length }];
  }));
  return { ...board, watch: { symbols, boards } };
}

async function routeWatch(page: Page, role: "superuser" | "superadmin") {
  await routeBase(page, role);
  const state = { symbols: [] as string[] };
  const posts: string[] = [];
  const listJson = () => ({
    items: state.symbols.map((s) => ({ symbol: s, added_at: null, name: null, in_sp500: false,
                                       in_refresh_scope: true, consensus: null })),
    limit: 30, source: board.source });
  // 後註冊的 route 優先：以下蓋過 `routeBase` 的靜態版本。
  await page.route("**/api/opportunity/leaderboard?*", (route) =>
    route.fulfill({ json: boardFor(route.request().url(), withWatch(state.symbols)) }));
  await page.route("**/api/opportunity/watchlist", (route) => {
    if (route.request().method() === "POST") {
      const symbol = String(route.request().postDataJSON().symbol).toUpperCase();
      posts.push(symbol);
      state.symbols.push(symbol);
      return route.fulfill({ status: 201, json: listJson() });
    }
    return route.fulfill({ json: listJson() });
  });
  await page.route("**/api/opportunity/watchlist/*", (route) => {
    const symbol = decodeURIComponent(new URL(route.request().url()).pathname.split("/").pop()!);
    state.symbols = state.symbols.filter((s) => s !== symbol);
    return route.fulfill({ json: listJson() });
  });
  await page.route("**/api/opportunity/watchlist/suggest?*", (route) =>
    route.fulfill({ json: { items: [{ symbol: "NVDA", name: "NVIDIA Corporation" }] } }));
  return { posts, state };
}

for (const role of ["superuser", "superadmin"] as const) {
  test(`#496 ${role}：零關注一次點擊開始輸入 → 搜尋加入 → 手動加入 → 移除；入口 ≥ 44×44、不橫向溢出`,
    async ({ page }) => {
      const { posts } = await routeWatch(page, role);
      const widths = isDesktop() ? [1280] : [360, 375, 390];
      await page.goto("/#/opportunity");
      const watch = watchOf(page);
      await expect(watch.getByText("尚未加入任何股票")).toBeVisible();
      const entry = watch.getByRole("button", { name: "＋ 新增" });
      for (const width of widths) {
        await page.setViewportSize({ width, height: 844 });
        await expect(entry).toBeVisible();
        const box = (await entry.boundingBox())!;
        expect(box.width).toBeGreaterThanOrEqual(44);
        expect(box.height).toBeGreaterThanOrEqual(44);
        await noHorizontalScroll(page);
      }

      await entry.click();
      const input = watch.getByLabel("股票代碼或公司名稱");
      await expect(input).toBeFocused();
      await input.fill("nv");
      await watch.getByRole("button", { name: /NVDA/ }).first().click();
      await expect(watch.getByRole("button", { name: "把 NVDA 移出我的關注" }).first()).toBeVisible();
      await expect(watch.locator('li[data-symbol="NVDA"]')).toBeVisible();

      // S&P 500 以外的代號：直接輸入、按「加入」。
      await input.fill("shop");
      await watch.getByRole("button", { name: "加入", exact: true }).click();
      await expect(watch.locator('li[data-symbol="SHOP"]')).toBeVisible();
      expect(posts).toEqual(["NVDA", "SHOP"]);
      for (const width of widths) {
        await page.setViewportSize({ width, height: 844 });
        await noHorizontalScroll(page);
      }

      await watch.locator(".watch-chip", { hasText: "NVDA" }).click();
      await expect(watch.locator('li[data-symbol="NVDA"]')).toHaveCount(0);
      await expect(watch.locator('li[data-symbol="SHOP"]')).toBeVisible();

      // 整條流程的熱區都 ≥ 44px：移除晶片與「加入」。
      for (const target of [watch.locator(".watch-chip").first(),
                            watch.getByRole("button", { name: "加入", exact: true })]) {
        expect((await target.boundingBox())!.height).toBeGreaterThanOrEqual(44);
      }

      // 已有關注時，收起再開一樣是一次點擊。
      await entry.click();
      await expect(input).toHaveCount(0);
      await entry.click();
      await expect(input).toBeFocused();
    });
}

// ---- #495：桌機兩類並陳的版面（比位置，不只比文字） ----
test("桌機 1240／1280：兩類報酬各在自己的欄位標題下面、分歧率欄不壓到策略欄、整列不凸出", async ({ page }) => {
  test.skip(!isDesktop(), "桌機表格版面");
  const b = manyBoard(2, (e, i) => {
    if (i !== 0) return;
    Object.assign(e.consensus, { price: 1234.56, mean: 1480, dispersion: 0.125, percentile: 0 });   // PR100
    for (const f of ["single-leg", "vertical-spread"]) {
      const best = e.by_family?.[f]?.best;
      if (best) Object.assign(best, { entry_cost: 123.4567, max_loss_per_contract: 12345.67, target_return: 12.3456 });
    }
  });
  await routeBase(page, "superuser", b);
  await openDirect(page);
  for (const width of [1240, 1280]) {
    await page.setViewportSize({ width, height: 800 });
    for (const metric of ["return", "cost"]) {
      await card(page).getByRole("combobox", { name: "排序指標" }).selectOption(metric);
      const row = picksOf(page).locator(".lb-row").first();
      await expect(row.locator(".lb-c-amt")).toHaveCount(metric === "cost" ? 2 : 0);
      for (const [family, name] of [["single-leg", /Call \/ Put/], ["vertical-spread", /Spread/]] as const) {
        const head = (await sortBy(page).getByRole("button", { name }).boundingBox())!;
        const cell = (await row.locator(`.lb-c-ret[data-family="${family}"]`).boundingBox())!;
        expect(Math.abs(cell.x + cell.width - (head.x + head.width)), `${width} ${metric} ${family} 右緣對齊標題`)
          .toBeLessThanOrEqual(2);
      }
      const r = await row.locator(".lb-head").evaluate((el) => {
        const box = (s: string) => el.querySelector(s)!.getBoundingClientRect();
        const cons = el.querySelector(".lb-c-cons") as HTMLElement;
        return {
          overflow: box(".lb-c-actions").right - (el.getBoundingClientRect().right - 16),
          cons: cons.scrollWidth - cons.clientWidth,
          clipped: Array.from(el.querySelectorAll<HTMLElement>(".lb-c-ret,.lb-c-ret strong,.lb-c-amt"))
            .filter((c) => c.scrollWidth - c.clientWidth > 0).length,
        };
      });
      expect(r.overflow, `${width} ${metric} 操作欄凸出列外`).toBeLessThanOrEqual(0.5);
      expect(r.cons, `${width} ${metric} 分歧率欄溢出`).toBeLessThanOrEqual(0);
      expect(r.clipped, `${width} ${metric} 報酬欄截斷`).toBe(0);
    }
  }
});
