import { expect, test, type Page } from "@playwright/test";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

/**
 * 桌面版真正的 master/detail（#72）：左側劇本庫常駐、右側工作區顯示
 * 詳細內容，約 20/80。只在這個檔案跑（見 `playwright.config.ts` 的
 * `Desktop` 專案），驗證的是寬螢幕特有的行為——手機版整頁替換的既有
 * 假設仍由 `smoke.spec.ts`／`iPhone` 專案負責，兩邊不共用案例。
 */
const sample: any = JSON.parse(
  readFileSync(
    fileURLToPath(new URL("../contracts/analysis_sample.json", import.meta.url)),
    "utf-8",
  ),
);

const sampleRow = JSON.parse(
  readFileSync(
    fileURLToPath(
      new URL("../contracts/scenario_row_sample.json", import.meta.url)),
    "utf-8",
  ),
);

function libraryRow(overrides: Record<string, unknown> = {}) {
  return withReturns({
    ...sampleRow,
    latest_analyzed_at: "2026-08-04T09:30:00+00:00", best_return: 5.67,
    target_anchor: "2026-09-18", days_to_anchor: 45,
    ...overrides,
  });
}

const rowA = libraryRow({ id: "s1", symbol: "XYZ" });
const rowB = libraryRow({ id: "s2", symbol: "ABC", best_return: 1.23 });

/** T16（#232，Initial V2）：Butterfly 契約樣本（T15／#230 產出）——真實
 *  broken-wing 候選，同一份 smoke.spec.ts 也在用。 */
/** 單腿（Long Call）契約樣本——2026-09-09 Owner 裁示後「IV 相對位置」
 *  只服務單腿候選，Historical IV 這組 e2e 因此改用它當詳細頁的
 *  `latest_result`。 */
const sampleLongCall: any = JSON.parse(
  readFileSync(
    fileURLToPath(
      new URL("../contracts/analysis_sample_long_call.json", import.meta.url)),
    "utf-8"));

const sampleCallFly: any = JSON.parse(
  readFileSync(
    fileURLToPath(
      new URL("../contracts/analysis_sample_call_fly.json", import.meta.url)),
    "utf-8",
  ),
);

async function routeTwoScenarios(page: import("@playwright/test").Page,
                                 detailView: unknown = sample) {
  await page.route("**/api/scenarios", (route) =>
    route.fulfill({ json: [rowA, rowB] }));
  await page.route("**/api/scenarios/s1", (route) =>
    route.fulfill({ json: { ...rowA, latest_result: detailView } }));
  await page.route("**/api/scenarios/s2", (route) =>
    route.fulfill({ json: { ...rowB, latest_result: detailView } }));
  // 開站的批次刷新（時機一，T08／#196）打的是 Refresh Run，一次帶兩個
  // id、一次回應涵蓋兩筆——不是各自打一次 `/refresh`。
  await page.route("**/api/scenarios/refresh-run", (route) =>
    route.fulfill({ json: {
      results: [{ scenario_id: "s1", ok: true, row: rowA },
               { scenario_id: "s2", ok: true, row: rowB }],
      remaining: [],
    } }));
  // 卡片重試／詳細頁手動刷新走的是單一劇本端點，維持原樣。
  await page.route("**/api/scenarios/s1/refresh", (route) =>
    route.fulfill({ json: rowA }));
  await page.route("**/api/scenarios/s2/refresh", (route) =>
    route.fulfill({ json: rowB }));
}

/** OG-02（#318）：桌面版常駐頂欄的導覽 `<nav>`——多處測試都要 scope
 *  回它，因為 `getByRole("link", { name: "劇本庫" })` 這類子字串查詢
 *  會跟 `ScenarioDetail.tsx`／`TrashView.tsx`／`Settings.tsx` 各自
 *  的「‹ 劇本庫」返回連結撞名。 */
function topbarNav(page: import("@playwright/test").Page) {
  return page.locator(".topbar").locator("nav");
}


/** 維護票 #416：開站只讀、不刷新。測「整輪刷新」行為的案例改成進頁後由
 *  真人按頂部「重新整理」觸發（唯一保留的「刷新全部」來源）。 */
async function gotoThenRefreshAll(page: Page, url = "/") {
  await page.goto(url);
  const button = page.getByRole("button", { name: "重新整理" });
  await expect(button).toBeEnabled();
  await button.click();
}

/**
 * V3.5（#483）：清單上的數字取自 `family_returns`（真後端一定與 `best_return` 一致）。覆寫
 * `best_return` 的假資料在這裡同步放進 Call / Put 欄。
 */
function withReturns<T extends Record<string, unknown>>(row: T) {
  const best = row.best_return as number | null | undefined;
  return {
    ...row,
    family_returns: {
      "single-leg": best === null || best === undefined
        ? { state: "not_calculated", return: null, strategy: null }
        : { state: "ok", return: best, strategy: "long-call" },
      "vertical-spread": { state: "not_selected", return: null, strategy: null },
    },
  };
}

test("OG-02（#318）：點劇本進全寬詳細頁，劇本庫清單不再同時顯示——" +
     "建立劇本改走常駐頂欄，任何頁面都按得到", async ({ page }) => {
  await routeTwoScenarios(page);
  await page.goto("/#/s/s1");

  // 詳細頁的內容
  // QA 修正後劇本庫卡片也印現價，同一個數字在左欄每張卡上都有一份
  // ——要驗的是詳細頁那個，locator 必須 scope 回 detail-page。
  await expect(page.locator(".detail-page")
    .getByText(`$${sample.meta.spot.toFixed(2)}`).first()).toBeVisible();
  // OG-02：側欄退場，另一個劇本的卡片不再與詳細頁同時掛載——這正是
  // 要退場的既有行為，不是回歸。
  await expect(page.getByRole("link", { name: /ABC/ })).not.toBeVisible();
  // 建立劇本改在常駐頂欄，詳細頁看著時也按得到。
  await page.getByRole("button", { name: "＋ 建立劇本" }).click();
  await expect(page.getByLabel("標的代號")).toBeVisible();
});

test("SW-10（#340，Owner 真機驗收）：桌面版身分列呈現使用者原本建立的" +
     "劇本 context（標的／目標價／目標年月／方向／啟用的策略）——" +
     "`ScenarioContext`（劇本設定卡）／`Summary`（劇本摘要卡）已整段" +
     "刪除，這些欄位跟身分列其餘欄位（現價／還需／距目標／來源）合併" +
     "成同一個 `.toolbar` 身分列，不再是排在前面的兩張獨立卡片" +
     "（OPTION-CHASER-CLOSEOUT-001 原始 AC 的「先後順序」訴求，隨兩張" +
     "卡本身一起被『同一個位置、不再重複』取代）", async ({ page }) => {
  await routeTwoScenarios(page);
  await page.goto("/#/s/s1");

  const header = page.locator(".detail-page .toolbar");
  await expect(header).toContainText("XYZ");
  await expect(header.getByText(new RegExp(
    `目標 \\$${sample.params.target_price.toFixed(2)} · ${sample.params.target_month}`)))
    .toBeVisible();
  await expect(header).toContainText("看漲");
  await expect(header).toContainText("啟用的策略類型：Vertical Spread");

  await expect(page.getByRole("region", { name: "劇本設定" })).toHaveCount(0);
  await expect(page.getByRole("region", { name: "劇本摘要" })).toHaveCount(0);
});

/* ---------- Historical IV 一年走勢圖：桌面版（#140／#141；exact-contract
   逐腿卡片：HIVT-02–05／#153–156，spec #151） ---------- */

/** 貼近真實密度（引擎 `sampling_schedule` 全年約 55–75 點）——見
 *  `smoke.spec.ts` 同名函式的說明：250 點塞進走勢圖會讓相鄰資料點的
 *  可點擊圓圈嚴重疊在一起，連自動化都點不準。
 *
 *  **回應形狀（HIVT-04／05 之後）**：不再有共用的 `points`／
 *  `metrics.{buy,sell,atm}_iv`——Normalized Skew 家族只剩
 *  `normalized_skew_points`／`metrics.normalized_skew`；買／賣腿改成
 *  `legs.buy`／`legs.sell` 兩份各自獨立的 exact-contract 序列
 *  （`src/IvTrend.tsx`）。跟 `smoke.spec.ts` 同一套建構函式，各自維護
 *  一份是因為兩個檔案本來就不共用 fixture（見各自檔頭說明）。 */
function ivDates() {
  const start = new Date("2025-08-15T00:00:00Z");
  return Array.from({ length: 66 }, (_, i) => {
    const d = new Date(start);
    d.setUTCDate(d.getUTCDate() + Math.round(i * 365 / 65));
    return d.toISOString().slice(0, 10);
  });
}

function normalizedSkewPoints() {
  return ivDates().map((date, i) => ({ date, normalized_skew: 0.08 + i * 0.0001 }));
}

function normalizedSkewMetric(points: ReturnType<typeof normalizedSkewPoints>) {
  const last = points[points.length - 1];
  return { value: last ? last.normalized_skew : null, percentile: 0.62, count: 45,
          trend_4w: 0.006, trend_base_count: 6 };
}

function statSeries(dates: string[], value: number) {
  return dates.map((date) => ({ date, value }));
}

/** 一隻腳（買腿或賣腿）的完整 exact-contract 歷史 IV。預設值對齊舊版
 *  `buy_iv` 那組假資料（percentile 0.41、Δ4w -0.012）。 */
function legHistoricalIv(overrides: Record<string, unknown> = {}) {
  const dates = ivDates();
  const points = dates.map((date, i) => ({ date, iv: 0.2 + (i % 20) * 0.001 }));
  return {
    contract: { underlying: "XYZ", expiration: "2026-09-18", strike: 118,
               option_type: "call", contract_symbol: "XYZ260918C00118000" },
    points,
    moving_average: statSeries(dates, 0.21),
    bollinger_upper: statSeries(dates, 0.25),
    bollinger_lower: statSeries(dates, 0.17),
    current_percentile: 0.41,
    current_zscore: 0.3,
    delta_4w: -0.012,
    observation_count: points.length,
    history_span_days: 365,
    lookback_days_config: 30,
    status: "ok",
    note: null,
    ...overrides,
  };
}

const SELL_CONTRACT = { underlying: "XYZ", expiration: "2026-09-18", strike: 125,
                        option_type: "call", contract_symbol: "XYZ260918C00125000" };

/** 一份「一切正常」的完整 Historical IV 回應。2026-09-09 Owner 裁示
 *  （Vertical「貴不貴」整塊退場）後這塊卡片只服務單腿候選，因此預設
 *  只有買腿。 */
function fullIvResponse(overrides: Record<string, unknown> = {}) {
  const skewPoints = normalizedSkewPoints();
  return {
    candidate_key: "k", status: "ok",
    normalized_skew_points: skewPoints,
    metrics: { normalized_skew: normalizedSkewMetric(skewPoints) },
    observations: skewPoints.length, note: null,
    diagnostics: { correlation_id: "cid-e2e", events: [] },
    legs: { buy: legHistoricalIv() },
    ...overrides,
  };
}

/** 點開 Advanced／Diagnostics 收合區（SIG-02／#173）——z-score 文字、
 *  Normalized Skew 整組、inline diagnostics 都收在裡面，預設收合時
 *  Playwright 判定為真正的 `display: none`，既有測試裡驗這些內容可見，
 *  都得先點開才看得到。 */
async function openAdvanced(block: import("@playwright/test").Locator) {
  await block.getByText("Advanced／Diagnostics").click();
}

test("Historical IV 一年走勢圖：桌面滑鼠移動時顯示 tooltip（#140；整張圖是單一" +
     "scrubber 介面，需求方 2026-08-22 反饋——不再靠逐點命中）", async ({ page }) => {
  await routeTwoScenarios(page, sampleLongCall);
  // AUTH-06（#313）：`IvHistory.tsx` 疊了角色閘門，這裡模擬已登入
  // Super User——這批既有測試驗的是 IV 卡片本身的呈現，不是登入
  // 流程，角色只要 >= superuser 即可。
  await page.route("**/api/auth/status",
    (route) => route.fulfill({ json: { role: "superuser" } }));
  await page.route("**/api/settings", (route) =>
    route.fulfill({ json: { historical_iv_enabled: true } }));
  await page.route("**/api/scenarios/*/iv-history*", (route) =>
    route.fulfill({ json: fullIvResponse() }));

  await page.goto("/#/s/s1");
  const block = page.locator(".iv-history");
  await expect(block).toBeVisible();
  const chart = block.locator(".iv-trend-chart").first();
  await expect(chart).toBeVisible();
  // 不再有逐點命中圓點——整張 SVG 是互動介面，滑鼠移到圖上任何位置都該
  // 找到最近的資料點。
  await expect(chart.getByRole("button")).toHaveCount(0);

  await expect(chart.locator(".chart-tooltip")).toHaveCount(0);
  await chart.hover();
  await expect(chart.locator(".chart-tooltip")).toBeVisible();

  await page.mouse.move(0, 0);
  await expect(chart.locator(".chart-tooltip")).toHaveCount(0);
});

/* ---------- 固定版位＋Inline Diagnostics Copy 按鈕（QA 反饋，2026-08-16） ---------- */

test("桌面版：Historical IV 卡片一開始就在，loading 時原位顯示骨架，資料回來後原位換成走勢圖" +
     "（不因 request 完成才決定要不要出現）", async ({ page }) => {
  await routeTwoScenarios(page, sampleLongCall);
  // AUTH-06（#313）：`IvHistory.tsx` 疊了角色閘門，這裡模擬已登入
  // Super User——這批既有測試驗的是 IV 卡片本身的呈現，不是登入
  // 流程，角色只要 >= superuser 即可。
  await page.route("**/api/auth/status",
    (route) => route.fulfill({ json: { role: "superuser" } }));
  await page.route("**/api/settings", (route) =>
    route.fulfill({ json: { historical_iv_enabled: true } }));

  let releaseIv!: () => void;
  const ivGate = new Promise<void>((resolve) => { releaseIv = resolve; });
  await page.route("**/api/scenarios/*/iv-history*", async (route) => {
    await ivGate;
    return route.fulfill({ json: fullIvResponse() });
  });

  await page.goto("/#/s/s1");

  const block = page.locator(".iv-history");
  await expect(block).toBeVisible();
  await expect(block.getByText("IV 相對位置")).toBeVisible();
  await expect(block.locator(".iv-skeleton")).toBeVisible();

  releaseIv();
  // 骨架換成真正的主要內容（逐腿卡片，不必展開 Advanced 就看得到）。
  await expect(block.locator(".iv-trend-card")).toHaveCount(1);
  await expect(block.locator(".iv-skeleton")).toHaveCount(0);
});

test("桌面版：Inline Diagnostics 的 Copy 按鈕——版面順序、複製內容、收合展開行為" +
     "（DG-05／#148 延伸，QA 反饋 2026-08-16）", async ({ page }) => {
  await page.context().grantPermissions(["clipboard-read", "clipboard-write"]);
  await routeTwoScenarios(page, sampleLongCall);
  // AUTH-06（#313）：`IvHistory.tsx` 疊了角色閘門，這裡模擬已登入
  // Super User——這批既有測試驗的是 IV 卡片本身的呈現，不是登入
  // 流程，角色只要 >= superuser 即可。
  await page.route("**/api/auth/status",
    (route) => route.fulfill({ json: { role: "superuser" } }));
  await page.route("**/api/settings", (route) =>
    route.fulfill({ json: { historical_iv_enabled: true } }));
  const diagEvent = {
    event_id: "evt-e2e-1", correlation_id: "cid-e2e-1",
    ts: "2026-08-15T00:00:00+00:00", subsystem: "historical_iv",
    stage: "payload_parse", severity: "warning",
    // PC-03（#201）：`user_facing` 鏡射 severity——這是餵進
    // `IvHistory` 的 `notableEvents` 過濾，缺這個欄位會讓 Inline
    // Diagnostics 面板失去觸發條件。
    user_facing: true,
    message: "raw_rows > 0 but parsed rows are 0",
    context: { raw_rows: 5, parsed_call_rows: 0 },
  };
  await page.route("**/api/scenarios/*/iv-history*", (route) =>
    route.fulfill({ json: fullIvResponse({
      diagnostics: { correlation_id: "cid-e2e-copy", events: [diagEvent] },
    }) }));

  await page.goto("/#/s/s1");

  const block = page.locator(".iv-history");
  // inline diagnostics 展開內容搬進 Advanced（SIG-02／#173），先展開
  // 才看得到 summary。
  await openAdvanced(block);
  const summary = block.getByText("Historical IV 診斷資訊 · 查看詳情");
  await expect(summary).toBeVisible();
  await summary.click();

  const copyButton = block.getByRole("button", { name: "Copy diagnostics" });
  await expect(copyButton).toBeVisible();
  const fieldLabel = block.getByText("事件 ID");
  await expect(fieldLabel).toBeVisible();

  const copyBox = (await copyButton.boundingBox())!;
  const fieldBox = (await fieldLabel.boundingBox())!;
  expect(copyBox.y).toBeLessThan(fieldBox.y);

  await copyButton.click();
  await expect(block.getByRole("button", { name: "已複製" })).toBeVisible();
  const copied = await page.evaluate(() => navigator.clipboard.readText());
  const parsed = JSON.parse(copied);
  expect(parsed.correlation_id).toBe("cid-e2e-copy");
  expect(parsed.events[0].event_id).toBe("evt-e2e-1");

  const details = block.locator(".iv-diagnostics");
  const isOpen = () => details.evaluate((el) => (el as HTMLDetailsElement).open);
  expect(await isOpen()).toBe(true);
  await summary.click();
  expect(await isOpen()).toBe(false);
});

/* ---------- HIVT-07（#158）桌面 viewport 對等補齊：smoke.spec.ts 已有
   對應的手機版斷言，這裡補桌面版，兩邊各自獨立驗證同一批事實。 ---------- */

test("桌面版 Historical IV：單腿走勢圖真的畫在卡片內、寬度貼齊卡片" +
  "（OPTION-CURRENT-CLOSEOUT-003：Vertical 退場刪掉的兩腿並排測試，" +
  "其『圖落在卡片邊界內』那一半在桌面沒有單腿接班人；手機版 " +
  "smoke.spec.ts 的對應測試一直都在，這裡把桌面補齊）",
  async ({ page }) => {
  // 單腿候選＋開啟 Historical IV，與同檔既有 IV 測試同一套設定——
  // 兩腿候選結構上不渲染這塊，用錯樣本會變成在測「卡片不存在」。
  await routeTwoScenarios(page, sampleLongCall);
  // AUTH-06（#313）：`IvHistory.tsx` 疊了角色閘門，這裡模擬已登入
  // Super User——這批既有測試驗的是 IV 卡片本身的呈現，不是登入
  // 流程，角色只要 >= superuser 即可。
  await page.route("**/api/auth/status",
    (route) => route.fulfill({ json: { role: "superuser" } }));
  await page.route("**/api/settings", (route) =>
    route.fulfill({ json: { historical_iv_enabled: true } }));
  await page.route("**/api/scenarios/*/iv-history*", (route) =>
    route.fulfill({ json: fullIvResponse() }));
  await page.goto("/#/s/s1");

  const block = page.locator(".iv-history");
  await expect(block).toBeVisible();

  // 幾何驗證，不是文字存在性或 isVisible()（QA-FIX-1／QA-FIX-4 教訓）。
  const chart = block.locator(".iv-trend-chart").first();
  await expect(chart).toBeVisible();
  const chartBox = (await chart.boundingBox())!;
  const cardBox = (await block.boundingBox())!;
  expect(chartBox.width).toBeGreaterThan(cardBox.width * 0.8);
  expect(chartBox.x).toBeGreaterThanOrEqual(cardBox.x - 1);
  expect(chartBox.x + chartBox.width).toBeLessThanOrEqual(cardBox.x + cardBox.width + 1);
  // 有實際高度可畫路徑——不是塌成一條線。
  expect(chartBox.height).toBeGreaterThan(30);

  // 2026-09-09 Owner 裁示：兩腿以上候選整塊不渲染，所以只會有一張圖。
  await expect(block.locator(".iv-trend-chart")).toHaveCount(1);
});

test("桌面版 Historical IV：z-score／moving average／Bollinger 帶三項統計量在頁面上" +
     "真的可見（geometry／caption 斷言），寬版面下線段一樣量得出實際寬高" +
     "（HIVT-07／#158，story #8／#9／#10／#11／#12）",
   async ({ page }) => {
  await routeTwoScenarios(page, sampleLongCall);
  // AUTH-06（#313）：`IvHistory.tsx` 疊了角色閘門，這裡模擬已登入
  // Super User——這批既有測試驗的是 IV 卡片本身的呈現，不是登入
  // 流程，角色只要 >= superuser 即可。
  await page.route("**/api/auth/status",
    (route) => route.fulfill({ json: { role: "superuser" } }));
  await page.route("**/api/settings", (route) =>
    route.fulfill({ json: { historical_iv_enabled: true } }));
  const dates = ivDates();
  // 跟 smoke.spec.ts 同理：用有斜率的序列，避免固定值移動平均線在圖上
  // 塌成零高度的水平線，讓幾何斷言不穩定。
  const slopedMa = dates.map((date, i) => ({ date, value: 0.19 + (i % 10) * 0.003 }));
  const slopedUpper = dates.map((date, i) => ({ date, value: 0.23 + (i % 10) * 0.003 }));
  const slopedLower = dates.map((date, i) => ({ date, value: 0.15 + (i % 10) * 0.003 }));
  await page.route("**/api/scenarios/*/iv-history*", (route) =>
    route.fulfill({ json: fullIvResponse({
      legs: {
        buy: legHistoricalIv({ moving_average: slopedMa,
          bollinger_upper: slopedUpper, bollinger_lower: slopedLower }),
        sell: legHistoricalIv({ contract: SELL_CONTRACT,
          moving_average: slopedMa, bollinger_upper: slopedUpper,
          bollinger_lower: slopedLower,
          current_percentile: 0.55, delta_4w: -0.004 }),
      },
    }) }));

  await page.goto("/#/s/s1");

  const block = page.locator(".iv-history");
  await expect(block).toBeVisible();
  // z-score 文字搬進 Advanced（SIG-02／#173），先展開才看得到。
  await openAdvanced(block);
  await expect(block.getByText(/Z-score \+0\.30/).first()).toBeVisible();

  const maLine = block.locator(".iv-trend-ma-line").first();
  await expect(maLine).toBeVisible();
  const maBox = (await maLine.boundingBox())!;
  expect(maBox.width).toBeGreaterThan(0);
  expect(maBox.height).toBeGreaterThan(0);

  const band = block.locator(".iv-trend-band").first();
  await expect(band).toBeVisible();
  const bandBox = (await band.boundingBox())!;
  expect(bandBox.width).toBeGreaterThan(0);
  expect(bandBox.height).toBeGreaterThan(0);

  expect(await block.locator(".iv-trend-ma-line").count()).toBeGreaterThan(0);
  expect(await block.locator(".iv-trend-band").count()).toBeGreaterThan(0);
});

test("Heatmap ±% 在最右欄：桌面 viewport 每一列都看得到完整格式" +
     "（決策 M／#109，位置修正 QA-FIX-1／QA-01）", async ({ page }) => {
  await routeTwoScenarios(page);
  await page.goto("/#/s/s1");

  const mainChart = page.locator("section").filter({ hasText: "劇本主圖" }).first();
  const table = mainChart.locator("table.heatmap-table");
  await expect(table).toBeVisible();

  // QA-FIX-1：欄順序＝價格 → 日期格 → ±%。用實際的幾何位置驗證，
  // 不是只看文字存在——這正是原本漏掉、讓 ±% 誤掛在左側價格欄裡
  // 也能通過的那一種斷言。
  const firstRow = table.locator("tbody tr").first();
  const priceBox = (await firstRow.locator("th.heatmap-price").boundingBox())!;
  const moveBox = (await firstRow.locator("td.heatmap-move-pct").boundingBox())!;
  const lastCellBox = (await firstRow.locator("td:not(.heatmap-move-pct)")
    .last().boundingBox())!;
  expect(moveBox.x).toBeGreaterThan(priceBox.x);
  expect(moveBox.x).toBeGreaterThan(lastCellBox.x);
  // 欄標題也要在，否則語意表格的欄數對不上
  await expect(table.locator("th.heatmap-move-head")).toHaveText("vs 現價");

  // 數字取自契約樣本 baseline 候選的 `matrix.prices`（spot=100、
  // target=130 → +30.0%／+0.0%）。QA 修正拿掉了「深跌」那個標記，
  // 最低那一列改用「最後一列」定位，不再靠標記字串找列。
  // 完整／短格式兩個 span 都在 DOM 裡（CSS 切換顯示），所以斷言要指名
  // 看得見的那一個——對整個 `<td>` 下 toHaveText 會拿到兩者相連的
  // textContent（"+30.0%+30%"）。
  const moveCellOf = (tag: string) =>
    table.locator("tr").filter({ hasText: tag }).locator("td.heatmap-move-pct");
  const fullOf = (tag: string) =>
    moveCellOf(tag).locator(".heatmap-move-pct-full");
  await expect(fullOf("目標")).toHaveText("+30.0%");
  await expect(fullOf("目標")).toBeVisible();
  await expect(fullOf("現價")).toHaveText("+0.0%");
  await expect(table.locator("tbody tr").last()
    .locator("td.heatmap-move-pct .heatmap-move-pct-full"))
    .toHaveText("-10.0%");
  // 「超標」「深跌」兩個標記已從引擎移除，整張表不該再出現
  await expect(table.getByText("超標")).toHaveCount(0);
  await expect(table.getByText("深跌")).toHaveCount(0);
  // 短格式（Mobile 才用）此時不可見，證明桌面版真的換成完整格式。
  await expect(moveCellOf("目標").locator(".heatmap-move-pct-short"))
    .not.toBeVisible();

  // 不只錨點列——每一列（含沒有特殊標記的內插列）都有自己的 ±% 欄。
  const rows = await table.locator("tbody tr").all();
  expect(rows.length).toBeGreaterThan(4);
  for (const row of rows) {
    await expect(row.locator("td.heatmap-move-pct")).toBeVisible();
  }
});

test("Crossover Boundary（#116；SW-12／#342 起主畫面精簡）：桌面 viewport 一句話" +
     "＋邊界標示可見，comparator 細節收進 ⓘ，既有 ±% 欄與橫向捲動不受影響",
     async ({ page }) => {
  await routeTwoScenarios(page);
  await page.goto("/#/s/s1");

  const mainChart = page.locator("section").filter({ hasText: "劇本主圖" }).first();
  const table = mainChart.locator("table.heatmap-table");
  await expect(table).toBeVisible();

  // 主畫面一句話：格子仍是 Spread 報酬、邊界是兩者相等處——不需互動。
  await expect(mainChart.getByText(/琥珀線為 Spread 與 (Long Call|Long Put) 報酬相同的分界/))
    .toBeVisible();

  // 邊界確實畫在網格上（契約樣本的 baseline 候選有真實交叉）——不是
  // 每次都落在「網格外」那個分支。
  const marked = table.locator("td.heatmap-crossover-cell");
  await expect(marked.first()).toBeVisible();

  // SW-12（#342）：comparator 身分／成本／兩側各自較優的完整說明收進
  // ⓘ——預設不可見，focus 到 `InfoTooltip` 按鈕才看得到。
  const infoButton = mainChart.getByRole("button", { name: "分界怎麼算" });
  await expect(page.getByText(/報酬相等的分界/)).not.toBeVisible();
  await infoButton.focus();
  // V2-04（#406）：說明卡 portal 到 body（不被捲動容器裁切），用
  // `aria-describedby` 找到它。
  const tip = page.locator(`[id="${await infoButton.getAttribute("aria-describedby")}"]`);
  await expect(tip.getByText(/格子是 Spread 報酬率/)).toBeVisible();
  await expect(tip.getByText(/報酬相等的分界/)).toBeVisible();
  await expect(tip.getByText(/Long Call|Long Put/).first()).toBeVisible();
  // QA 修正：兩側各是誰較高必須明講，而且方向由實際矩陣算出來
  // ——所以只鎖「X 較高，Y 較高」這個句型，不寫死是哪一端。
  await expect(tip.locator(".crossover-sides")).toBeVisible();
  await expect(tip.locator(".crossover-sides"))
    .toHaveText(/Spread 較高，.*(Long Call|Long Put) 較高/);

  // #109／QA-FIX-1 的 ±% 欄仍在、仍是每列最右邊——overlay 沒有蓋掉它。
  await expect(table.locator("th.heatmap-move-head")).toHaveText("vs 現價");
  const firstRow = table.locator("tbody tr").first();
  const moveBox = (await firstRow.locator("td.heatmap-move-pct").boundingBox())!;
  const lastCellBox = (await firstRow.locator("td:not(.heatmap-move-pct)")
    .last().boundingBox())!;
  expect(moveBox.x).toBeGreaterThan(lastCellBox.x);

  // 格子文字（報酬率數字）沒有被 overlay 蓋掉或改寫。
  await expect(firstRow.locator("td:not(.heatmap-move-pct)").first())
    .toHaveText(/^-?\d+$/);
});

test("Heatmap 密度（#121）：去掉 +／% 縮小 padding 後，固定容器寬度下" +
     "看得到的日期欄數真的變多", async ({ page }) => {
  // 實測基準（本票施工時量到，git stash 對照修正前後）：容器
  // clientWidth 876px 不變，平均欄寬 60.92px→45.65px，可見欄數
  // 14→19。門檻原訂 17（介於兩者之間留餘裕，避免慢速機器像素微差
  // 誤判），能通過就代表密度確實提升，不是感覺上變窄。
  //
  // OG-06（#321）跟進：劇本主圖搬進桌面三欄 trade 版面的中央欄
  // （`DesktopDetail.tsx`），在固定 1280px 桌面 viewport 下，中央欄
  // 天生比改版前的單欄版面窄（876px → 614px 實測，git stash 對照
  // 修正前後）——這是三欄外殼本身的直接幾何後果，不是這裡的密度
  // 修正失效。門檻依同一套「量出來取中間值」方法論在新容器寬度下
  // 重新校準：614px 容器下實測可見欄數 15，門檻改抓 13（留餘裕）。
  await routeTwoScenarios(page);
  await page.goto("/#/s/s1");

  const mainChart = page.locator("section").filter({ hasText: "劇本主圖" }).first();
  const table = mainChart.locator("table.heatmap-table");
  await expect(table).toBeVisible();

  const firstRow = table.locator("tbody tr").first();
  const dateCells = firstRow.locator("td:not(.heatmap-move-pct)");
  const n = await dateCells.count();
  const firstBox = (await dateCells.first().boundingBox())!;
  const lastBox = (await dateCells.nth(n - 1).boundingBox())!;
  const avgCellWidth = (lastBox.x + lastBox.width - firstBox.x) / n;
  const containerWidth = await mainChart.locator(".heatmap-scroll")
    .evaluate((el) => (el as HTMLElement).clientWidth);

  const columnsVisible = Math.floor(containerWidth / avgCellWidth);
  expect(columnsVisible).toBeGreaterThanOrEqual(13);

  // 每一格文字本身確實不再帶 +／%（否認式：格式沒改回去，密度提升
  // 不是靠別的手法湊出來的）。
  const cellText = (await dateCells.first().textContent())!;
  expect(cellText).not.toMatch(/[+%]/);
});

test("Heatmap 橫向捲到底時，左側價格與最右 ±% 都還釘在畫面上" +
     "（QA-FIX-1 sticky 兩端）", async ({ page }) => {
  await routeTwoScenarios(page);
  await page.goto("/#/s/s1");

  const mainChart = page.locator("section").filter({ hasText: "劇本主圖" }).first();
  const scroll = mainChart.locator(".heatmap-scroll");
  const table = mainChart.locator("table.heatmap-table");
  await expect(table).toBeVisible();

  const box = await scroll.evaluate((el) => ({
    scrollWidth: el.scrollWidth, clientWidth: el.clientWidth }));
  // 內容比容器寬才談得上「捲動後還看不看得到」——不夠寬就跳過，
  // 不假裝驗過（桌面 detail-pane 較寬，欄少時可能塞得下）。
  if (box.scrollWidth > box.clientWidth) {
    await scroll.evaluate((el) => { el.scrollLeft = el.scrollWidth; });
    const firstRow = table.locator("tbody tr").first();
    const viewport = (await scroll.boundingBox())!;
    const priceBox = (await firstRow.locator("th.heatmap-price").boundingBox())!;
    const moveBox = (await firstRow.locator("td.heatmap-move-pct").boundingBox())!;
    // 兩端都仍落在可視容器範圍內
    expect(priceBox.x).toBeGreaterThanOrEqual(viewport.x - 1);
    expect(moveBox.x + moveBox.width).toBeLessThanOrEqual(
      viewport.x + viewport.width + 1);
  }
});

// OG-02（#318）：以下三條既有測試的前提是「側欄劇本庫常駐＋右側詳細頁
// 同時可見」（#72 master/detail），該版面已明確退場、不是本輪弱化——
// 「目前選中的劇本在左側清單有明確的選中狀態」（`aria-current`／
// `.selected` 隨 `selectedId` prop 一併從 `ScenarioList.tsx` 移除，見
// 該檔案 code review 說明）、「未選任何劇本時右側顯示空狀態」（劇本庫
// 頁面本身就是這個裝置寬度下唯一對應「未選中」的畫面，不再需要一個
// 額外的 placeholder 文案）、「可以直接點另一個劇本切換不必先返回」
// （沒有同時顯示的清單可點，這個 UX 特性本身就是 ticket 裁定要退場的
// 東西）三者在新架構下結構上不可能發生，故無等價替代——瀏覽器上一頁／
// 下一頁的等價覆蓋見下方「瀏覽器上一頁／下一頁在桌面版仍然正確切換
// 劇本」與 `src/App.test.tsx` 同名 describe block。

test("PC-05（#202）：鎖定卡片點下去路由不變——桌面版", async ({ page }) => {
  await page.route("**/api/scenarios", (route) =>
    route.fulfill({ json: [rowA, rowB] }));
  await page.route("**/api/scenarios/s1", (route) =>
    route.fulfill({ json: { ...rowA, latest_result: sample } }));
  await page.route("**/api/scenarios/s2", (route) =>
    route.fulfill({ json: { ...rowB, latest_result: sample } }));
  await page.route("**/api/scenarios/refresh-run", async (route) => {
    // 刻意延遲，讓「更新中」＋反灰的狀態真的看得到，才點得下去測試。
    await new Promise((resolve) => setTimeout(resolve, 600));
    await route.fulfill({ json: {
      results: [{ scenario_id: "s1", ok: true, row: rowA },
               { scenario_id: "s2", ok: true, row: rowB }],
      remaining: [],
    } });
  });

  await gotoThenRefreshAll(page);

  const abcLink = page.getByRole("link", { name: /ABC/ });
  await expect(abcLink).toBeVisible();
  const abcCard = page.locator(".compact-card").filter({ hasText: "ABC" });
  await expect(abcCard).toHaveClass(/locked/);

  const before = page.url();
  await abcLink.click();

  // 沒有導向詳細頁：網址沒變，仍在劇本庫頁面（清單本身還在）。
  expect(page.url()).toBe(before);
  await expect(page.getByRole("link", { name: /XYZ/ })).toBeVisible();

  // 這一輪跑完後解鎖、正常可點——確認上面攔截到的是真的鎖定，不是這個
  // 候選本身結構上就到不了詳細頁。
  await expect(abcCard).not.toHaveClass(/locked/);
  await abcLink.click();
  await expect(page).toHaveURL(/#\/s\/s2$/);
});

test("2026-08-26 真機驗收：Refresh Run 逐張完成、逐張立即可用——桌面版",
  async ({ page }) => {
  const rowFor = (id: string, symbol: string) => libraryRow({
    id, symbol, latest_analyzed_at: null, best_return: null,
  });
  const rows = [rowFor("a", "AAA"), rowFor("b", "BBB"), rowFor("c", "CCC")];

  await page.route("**/api/scenarios", (route) =>
    route.fulfill({ json: rows }));
  // 對齊真實後端的 Refresh Run Group Limit（預設 1）——同一套三階段
  // 劇本，桌面版驗一次確認不是只有手機版才有這個行為。
  await page.route("**/api/scenarios/refresh-run", async (route, req) => {
    const body = req.postDataJSON() as { scenario_ids: string[] };
    const ids = body.scenario_ids;
    await new Promise((resolve) => setTimeout(resolve, 300));
    if (ids.length === 3) {
      return route.fulfill({ json: {
        results: [{ scenario_id: "a", ok: true,
          row: withReturns({ ...rows[0], best_return: 1,
                 latest_analyzed_at: new Date().toISOString() }) }],
        remaining: ["b", "c"],
      } });
    }
    if (ids.length === 2) {
      return route.fulfill({ json: {
        results: [{ scenario_id: "b", ok: false,
          stage: "fetch", message: "抓不到 BBB 的報價" }],
        remaining: ["c"],
      } });
    }
    return route.fulfill({ json: {
      results: [{ scenario_id: "c", ok: true,
        row: withReturns({ ...rows[2], best_return: 0.25,
               latest_analyzed_at: new Date().toISOString() }) }],
      remaining: [],
    } });
  });

  await gotoThenRefreshAll(page);

  const aCard = page.locator(".compact-card").filter({ hasText: "AAA" });
  const bCard = page.locator(".compact-card").filter({ hasText: "BBB" });
  const cCard = page.locator(".compact-card").filter({ hasText: "CCC" });

  await expect(page.getByText("100.0%")).toBeVisible();
  await expect(aCard).not.toHaveClass(/locked/);
  await expect(bCard).toHaveClass(/locked/);
  await expect(cCard).toHaveClass(/locked/);

  await expect(page.getByText("抓不到 BBB 的報價")).toBeVisible();
  await expect(bCard).not.toHaveClass(/locked/);
  await expect(cCard).toHaveClass(/locked/);
  await expect(aCard).not.toHaveClass(/locked/);

  await expect(page.getByText("25.0%")).toBeVisible();
  await expect(cCard).not.toHaveClass(/locked/);
});

test("REPAIR-04／#241：批次呼叫本身整個失敗（504）時只有真的失敗的那個" +
  "劇本被標記，其餘不受連坐、正常落地——桌面版", async ({ page }) => {
  const rowFor = (id: string, symbol: string) => libraryRow({
    id, symbol, latest_analyzed_at: null, best_return: null,
  });
  const rows = [rowFor("a", "AAA"), rowFor("b", "BBB"), rowFor("c", "CCC")];

  await page.route("**/api/scenarios", (route) =>
    route.fulfill({ json: rows }));
  // 第一輪（3 個 id）：A 成功，remaining=[b,c]。第二輪（2 個 id）：整趟
  // 批次請求本身失敗（504，不是逐一劇本各自回應）——修法前這會把 b／c
  // 兩個都標記失敗；修法後改逐一打單一劇本端點，b 那次真的失敗、c 那次
  // 成功，兩者不再因為批次呼叫本身失敗而連坐。桌面版驗一次確認同一套
  // 行為不只在手機版成立。
  await page.route("**/api/scenarios/refresh-run", async (route, req) => {
    const body = req.postDataJSON() as { scenario_ids: string[] };
    if (body.scenario_ids.length === 3) {
      return route.fulfill({ json: {
        results: [{ scenario_id: "a", ok: true,
          row: withReturns({ ...rows[0], best_return: 1,
                 latest_analyzed_at: new Date().toISOString() }) }],
        remaining: ["b", "c"],
      } });
    }
    return route.fulfill({ status: 504, json: { detail: "Gateway Timeout" } });
  });
  await page.route("**/api/scenarios/b/refresh*", (route) =>
    route.fulfill({ status: 502, json: { detail: {
      stage: "fetch", message: "抓不到 BBB 的報價" } } }));
  await page.route("**/api/scenarios/c/refresh*", (route) =>
    route.fulfill({ json: withReturns({ ...rows[2], best_return: 0.25,
      latest_analyzed_at: new Date().toISOString() }) }));

  await gotoThenRefreshAll(page);

  const aCard = page.locator(".compact-card").filter({ hasText: "AAA" });
  const bCard = page.locator(".compact-card").filter({ hasText: "BBB" });
  const cCard = page.locator(".compact-card").filter({ hasText: "CCC" });

  await expect(page.getByText("100.0%")).toBeVisible();
  await expect(page.getByText("25.0%")).toBeVisible();
  await expect(page.getByText("抓不到 BBB 的報價")).toBeVisible();

  await expect(aCard).not.toHaveClass(/locked/);
  await expect(bCard).not.toHaveClass(/locked/);
  await expect(cCard).not.toHaveClass(/locked/);
});

test("REPAIR-05／#242 A：曾成功過的劇本刷新失敗——卡片反灰、明講顯示的" +
  "是舊結果、仍可點入詳細頁看到最後一次成功結果——桌面版", async ({ page }) => {
  const row = libraryRow({ id: "s1", symbol: "XYZ" });   // best_return 已有值
  await page.route("**/api/scenarios", (route) => route.fulfill({ json: [row] }));
  await page.route("**/api/scenarios/s1", (route) =>
    route.fulfill({ json: { ...row, latest_result: sample } }));
  await page.route("**/api/scenarios/refresh-run", (route) =>
    route.fulfill({ json: { results: [{ scenario_id: "s1", ok: false,
      stage: "fetch", message: "抓不到 XYZ 的報價：來源無回應" }],
      remaining: [] } }));

  await gotoThenRefreshAll(page);

  const card = page.locator(".compact-card").filter({ hasText: "XYZ" });
  await expect(card).toHaveClass(/failed/);
  await expect(card).not.toHaveClass(/locked/);
  await expect(page.getByText("更新失敗，目前顯示上一次成功結果")).toBeVisible();
  await expect(page.getByText("567.0%")).toBeVisible();
  await expect(page.getByRole("button", { name: /重試/ })).toBeVisible();

  await page.getByRole("link", { name: /XYZ/ }).click();
  await expect(page).toHaveURL(/#\/s\/s1/);
  await expect(page.getByRole("heading", { name: "劇本主圖" })).toBeVisible();
});

test("REPAIR-05／#242 B：從未成功過的劇本刷新失敗——卡片反灰、明講尚無" +
  "可用分析結果、仍可點入詳細頁看到既有的「尚未分析」空狀態——桌面版",
  async ({ page }) => {
  const row = libraryRow({ id: "s1", symbol: "XYZ",
    best_return: null, latest_analyzed_at: null });
  await page.route("**/api/scenarios", (route) => route.fulfill({ json: [row] }));
  await page.route("**/api/scenarios/s1", (route) =>
    route.fulfill({ json: { ...row, latest_result: null } }));
  await page.route("**/api/scenarios/refresh-run", (route) =>
    route.fulfill({ json: { results: [{ scenario_id: "s1", ok: false,
      stage: "fetch", message: "抓不到 XYZ 的報價：來源無回應" }],
      remaining: [] } }));

  await gotoThenRefreshAll(page);

  const card = page.locator(".compact-card").filter({ hasText: "XYZ" });
  await expect(card).toHaveClass(/failed/);
  await expect(page.getByText("尚無可用分析結果")).toBeVisible();
  await expect(page.getByRole("button", { name: /重試/ })).toBeVisible();

  await page.getByRole("link", { name: /XYZ/ }).click();
  await expect(page).toHaveURL(/#\/s\/s1/);
  // 桌面 master/detail：左側卡片自己的「尚未分析」（第三層資料時間）
  // 與右側詳細頁的空狀態文字會同時出現同一個字串，scope 回右側面板。
  await expect(page.locator(".detail-page").getByText("尚未分析")).toBeVisible();
});

test("限流失敗顯示結構化倒數與 Cboe 專屬文案，視窗內重試鈕停用" +
  "（SCALE-05／#260）——桌面版", async ({ page }) => {
  const row = libraryRow({ id: "s1", symbol: "XYZ" });
  await page.route("**/api/scenarios", (route) => route.fulfill({ json: [row] }));
  await page.route("**/api/scenarios/s1", (route) =>
    route.fulfill({ json: { ...row, latest_result: sample } }));
  // `blocked_until` 設在足夠遠的未來（+120s），確保整個測試執行期間
  // 倒數維持正值。
  const blockedUntil = new Date(Date.now() + 120_000).toISOString();
  await page.route("**/api/scenarios/refresh-run", (route) =>
    route.fulfill({ json: { results: [{ scenario_id: "s1", ok: false,
      stage: "rate_limited", message: "XYZ 的報價來源目前受限流",
      blocked_until: blockedUntil, retry_after_seconds: 120,
      remaining_seconds: 120, last_success_at: null, incident: false }],
      remaining: [] } }));

  await gotoThenRefreshAll(page);

  const card = page.locator(".compact-card").filter({ hasText: "XYZ" });
  await expect(card).toHaveClass(/failed/);
  // AC-2：講的是結構化的「誰、還要等多久」，不是把 message 原文吐出來。
  await expect(page.getByText("Cboe 資料來源目前限流中")).toBeVisible();
  await expect(page.getByText(/還要等約 1(1[0-9]|20) 秒才能重試/)).toBeVisible();
  await expect(page.getByText("XYZ 的報價來源目前受限流")).toBeHidden();

  // Regression Red Line：backoff 視窗內不允許 retry storm。
  await expect(page.getByRole("button", { name: /重試/ })).toBeDisabled();
});

// OG-02（#318）：「左右比例約 20/80」原本驗證的是已退場的 #72 側欄
// 版面本身（`.library-pane`／`.detail-page` 兩欄並存的寬度比例）——
// 頁面級導覽下畫面上永遠只有一個全寬頁面，這個比例不再有意義，無等價
// 替代。

test("瀏覽器上一頁／下一頁在劇本庫↔詳細頁之間正常切換（OG-02／#318）",
   async ({ page }) => {
  await routeTwoScenarios(page);
  await page.goto("/");
  await expect(page.getByRole("link", { name: /XYZ/ })).toBeVisible();

  await page.getByRole("link", { name: /XYZ/ }).click();
  await expect(page).toHaveURL(/#\/s\/s1$/);
  // OG-02：側欄退場後劇本庫清單不再與詳細頁同時掛載，得先返回劇本庫
  // 才點得到 ABC 的連結——這正是 AC 要求的「桌面瀏覽器上一頁／下一頁
  // 在劇本庫↔詳細頁之間正常」，不是「兩個詳細頁之間直接互跳」。
  //
  // 歷史序列刻意線性推進，不在 `goBack()` 之後又導航到新網址——那會
  // 截斷瀏覽器的 forward history，讓後面的 `goForward()` 斷言失真，
  // 不是這條測試要驗的東西。
  await page.goBack();
  await expect(page).not.toHaveURL(/#\/s\//);
  await expect(page.getByRole("link", { name: /XYZ/ })).toBeVisible();

  await page.goForward();
  await expect(page).toHaveURL(/#\/s\/s1$/);
  // QA 修正後劇本庫卡片也印現價，同一個數字在左欄每張卡上都有一份
  // ——要驗的是詳細頁那個，locator 必須 scope 回 detail-page。
  await expect(page.locator(".detail-page")
    .getByText(`$${sample.meta.spot.toFixed(2)}`).first()).toBeVisible();

  // 再驗一組不同劇本：回劇本庫→點 ABC→上一頁回劇本庫→下一頁回 ABC。
  await page.goBack();
  await expect(page.getByRole("link", { name: /ABC/ })).toBeVisible();
  await page.getByRole("link", { name: /ABC/ }).click();
  await expect(page).toHaveURL(/#\/s\/s2$/);

  await page.goBack();
  await expect(page).not.toHaveURL(/#\/s\//);
  await expect(page.getByRole("link", { name: /ABC/ })).toBeVisible();

  await page.goForward();
  await expect(page).toHaveURL(/#\/s\/s2$/);
});

test("OG-02（#318）：建立劇本／垃圾桶／設定入口在常駐頂欄，劇本庫頁面" +
     "自己的頁首不重複顯示——OG-03（#320）起這個頁首本身併入" +
     "`ScenarioList.tsx`（`.lib-header`），除了既有的「重新整理」" +
     "外新增批次選取入口與篩選 chip，但仍不重複「建立劇本」／" +
     "「垃圾桶」這兩個已經在頂欄的動作", async ({ page }) => {
  await routeTwoScenarios(page);
  await page.goto("/");
  // 等開站那輪批次刷新跑完，避免撞上「刷新中……」互斥文字的瞬間。
  await expect(page.getByRole("link", { name: /XYZ/ })).toBeVisible();
  await expect(page.getByRole("button", { name: /重新整理|刷新中/ }))
    .toHaveText("重新整理");

  // 常駐頂欄：劇本庫 → 設定（導覽順序；UX-01／#474 起垃圾桶不在導覽列，入口在劇本庫標題列），
  // 角色 chip（Normal User 不顯示，見 `TopBar.tsx`）＋「建立劇本」primary 按鈕殿後。
  const nav = topbarNav(page);
  const navLinks = await nav.getByRole("link").allTextContents();
  expect(navLinks).toEqual(["劇本庫", "設定"]);
  await expect(page.getByRole("button", { name: "＋ 建立劇本" }))
    .toBeVisible();

  // 劇本庫頁面自己的頁首（`ScenarioList.tsx` 的 `.lib-header`）不重複
  // 顯示建立劇本；UX-01（#474）起它放垃圾桶入口（寫出文字的連結，連到 `#/trash`、點擊範圍 ≥ 44×44），
  // 跟批次選取入口（圖示鈕，aria-label「選取要移入垃圾桶的劇本」：在劇本庫原地進入批次選取模式）
  // 是不同的兩件事；找不到任何一顆名稱是「＋ 建立劇本」或精確等於「垃圾桶」的**按鈕**。
  const header = page.locator(".lib-header");
  await expect(header.getByRole("button", { name: "重新整理" })).toBeVisible();
  await expect(header.getByRole("button",
    { name: "選取要移入垃圾桶的劇本" })).toBeVisible();
  await expect(header.getByRole("button", { name: "＋ 建立劇本" }))
    .toHaveCount(0);
  await expect(header.getByRole("button", { name: "垃圾桶", exact: true }))
    .toHaveCount(0);
  const trashLink = header.getByRole("link", { name: "垃圾桶", exact: true });
  await expect(trashLink).toHaveAttribute("href", "#/trash");
  const box = (await trashLink.boundingBox())!;
  expect(box.width).toBeGreaterThanOrEqual(44);
  expect(box.height).toBeGreaterThanOrEqual(44);
});

/* ---------- OG-03（#320）：桌面劇本庫 Markets 式資料表 ---------- */

test("V3.5（#483）：桌面表格欄位為 標的／現價 → 目標價／Call / Put 報酬／Spread 報酬／操作，" +
     "欄位對齊、列高 58px、每一列仍是可點進詳細頁的完整連結", async ({ page }) => {
  await routeTwoScenarios(page);
  await page.goto("/");

  const head = page.locator(".lib-thead");
  await expect(head.getByRole("columnheader")).toHaveText(
    ["標的", "現價 → 目標價", /^Call \/ Put 報酬/, /^Spread 報酬/, "操作"]);
  await expect(head).not.toContainText("冠軍策略");
  await expect(head.getByRole("columnheader", { name: /Call \/ Put 報酬/ }))
    .toHaveAttribute("aria-sort", "descending");

  // 表頭的報酬欄與資料格右緣對齊；整頁不橫向溢出。
  const row = page.locator("li.lib-row").first();
  for (const [family, label] of [["single-leg", /Call \/ Put 報酬/], ["vertical-spread", /Spread 報酬/]] as const) {
    const h = (await head.getByRole("columnheader", { name: label }).boundingBox())!;
    const c = (await row.locator(`.lib-cell[data-family="${family}"]`).boundingBox())!;
    expect(Math.abs(h.x + h.width - (c.x + c.width))).toBeLessThanOrEqual(2);
  }
  expect((await row.boundingBox())!.height).toBeLessThanOrEqual(62);
  expect(await page.evaluate(() =>
    document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBe(0);

  const xyzRow = page.locator(".compact-card").filter({ hasText: "XYZ" });
  await expect(xyzRow.getByRole("link", { name: /XYZ/ })).toHaveAttribute(
    "href", "#/s/s1");
});

test("OG-05（#324）：劇本庫頁首 stats strip 顯示唯讀使用量摘要，Normal" +
     "User 看不到 Super Admin 專屬方塊也不打 ops metrics 請求；SW-10" +
     "（#340，Owner 真機驗收）起「最近活動」／「刷新節流間隔」兩格" +
     "已整段移除，改為「進行中劇本」／「最佳劇本報酬」兩格",
   async ({ page }) => {
  const opsCalls: string[] = [];
  await routeTwoScenarios(page);
  await page.route("**/api/me/usage-summary", (route) =>
    route.fulfill({ json: {
      active_scenarios: 2, max_active_scenarios: 10,
      quota_exempt: false, last_activity_at: "2026-08-04T09:30:00+00:00",
      best_return: 0.855, best_return_symbol: "XYZ",
      best_return_strategy: "bull-call-spread", best_return_target_month: "2026-09",
    } }));
  await page.route("**/api/ops/metrics", (route) => {
    opsCalls.push(route.request().url());
    return route.fulfill({ json: {
      vendor_fuse: { used: 5, budget: 2000 }, alerts: [] } });
  });
  await page.goto("/");

  const strip = page.locator(".lib-stats-strip");
  await expect(strip.getByText("2 / 10")).toBeVisible();
  await expect(strip.getByText("進行中劇本")).toBeVisible();
  await expect(strip.getByText("最佳劇本報酬")).toBeVisible();
  await expect(strip.getByText("85.5%")).toBeVisible();
  await expect(strip.getByText("最近活動")).toHaveCount(0);
  await expect(strip.getByText("刷新節流間隔")).toHaveCount(0);
  // Normal User（既有 mock 角色，未特別解鎖）：看不到 Super Admin 兩格，
  // 也真的沒發出 `/api/ops/metrics` 請求（AC 明文）。
  await expect(strip.getByText("Vendor 每日預算")).toHaveCount(0);
  expect(opsCalls).toEqual([]);
});

test("OG-03（#320）：方向與狀態篩選 chip 純前端過濾，不打任何新請求" +
     "（AC：篩選純前端、不改後端）", async ({ page }) => {
  const bearish = libraryRow({ id: "s3", symbol: "DEF", target_price: 80 });
  await page.route("**/api/scenarios", (route) =>
    route.fulfill({ json: [rowA, rowB, bearish] }));
  await page.route("**/api/scenarios/refresh-run", (route) =>
    route.fulfill({ json: {
      results: [
        { scenario_id: "s1", ok: true, row: rowA },
        { scenario_id: "s2", ok: true, row: rowB },
        { scenario_id: "s3", ok: true, row: bearish },
      ],
      remaining: [],
    } }));

  // 只追蹤打向後端的請求——篩選收合／展開某一列會讓它的 `<img>`
  // Logo.dev 標的圖示跟著卸載／重新掛載，重新觸發圖片請求是瀏覽器
  // 正常的渲染副作用，不是這條 AC 要擋的東西；AC 字面「不改後端」
  // 真正要驗證的是 `/api/*` 這一半。
  const apiRequestUrls: string[] = [];
  page.on("request", (req) => {
    if (req.url().includes("/api/")) apiRequestUrls.push(req.url());
  });
  await page.goto("/");
  await expect(page.getByRole("link", { name: /DEF/ })).toBeVisible();
  // 同一套「等網路真的靜下來才歸零計數器」教訓，見上方 T18 紅線 12。
  await page.waitForLoadState("networkidle");
  apiRequestUrls.length = 0;

  // rowA／rowB 承接 `sampleRow` 預設的 spot=100／target=130，是看漲；
  // 額外建的 `bearish` 是看跌。
  await page.getByRole("group", { name: "依方向篩選" })
    .getByRole("button", { name: "看跌" }).click();

  await expect(page.getByRole("link", { name: /DEF/ })).toBeVisible();
  await expect(page.getByRole("link", { name: /XYZ/ })).not.toBeVisible();
  await expect(page.getByRole("link", { name: /ABC/ })).not.toBeVisible();
  expect(apiRequestUrls).toEqual([]);

  await page.getByRole("group", { name: "依方向篩選" })
    .getByRole("button", { name: "全部" }).click();
  await expect(page.getByRole("link", { name: /XYZ/ })).toBeVisible();
  expect(apiRequestUrls).toEqual([]);
});

test("OG-02（#318）：垃圾桶是獨立全寬頁面，不再是側欄切換右側工作區" +
     "（取代 TR6／#91 原本「左側面板整個換成垃圾桶清單」的描述）",
   async ({ page }) => {
  await routeTwoScenarios(page);
  await page.route("**/api/scenarios?include_archived=true", (route) =>
    route.fulfill({ json: [] }));
  await page.goto("/");
  await expect(page.getByRole("link", { name: /XYZ/ })).toBeVisible();

  await page.getByRole("link", { name: "垃圾桶", exact: true }).click();

  // 整頁換成垃圾桶——不是彈出新視窗或新分頁，也不是切換右側工作區
  // （側欄已退場）；劇本庫清單同時不再顯示。
  await expect(page.getByRole("heading", { name: "垃圾桶" })).toBeVisible();
  await expect(page.getByRole("link", { name: /XYZ/ })).not.toBeVisible();
  // UX-01（#474）：導覽列沒有垃圾桶項目；停在垃圾桶頁時，頂欄標示「劇本庫」為目前所在
  // （aria-current="page"；SW-02／#332 起 pill 導覽淺填色靠這個屬性驅動，不是 class）。
  const nav = topbarNav(page);
  await expect(nav.getByRole("link", { name: "垃圾桶", exact: true })).toHaveCount(0);
  await expect(nav.getByRole("link", { name: "劇本庫", exact: true }))
    .toHaveAttribute("aria-current", "page");

  await page.getByText("‹ 劇本庫").click();
  await expect(page.getByRole("link", { name: /XYZ/ })).toBeVisible();
});

test("桌面版批次選取移入垃圾桶：勾兩個、確認後兩者都消失（TR6／#91）",
   async ({ page }) => {
  await routeTwoScenarios(page);
  await page.route("**/api/scenarios/*/archive", (route) =>
    route.fulfill({ json: { archived: true } }));

  await page.goto("/");
  await expect(page.getByRole("link", { name: /XYZ/ })).toBeVisible();
  await expect(page.getByRole("link", { name: /ABC/ })).toBeVisible();

  await page.getByRole("button", { name: "選取要移入垃圾桶的劇本" }).click();
  await page.getByRole("link", { name: /XYZ/ }).click();
  await page.getByRole("link", { name: /ABC/ }).click();
  await expect(page.getByText("已選 2 個")).toBeVisible();
  await page.getByRole("button", { name: "移入垃圾桶" }).click();

  await expect(page.getByRole("listitem")).toHaveCount(0);
});

test("桌面版垃圾桶：還原一個、永久刪除另一個（TR4／#92）", async ({ page }) => {
  const trashedA = libraryRow({
    id: "s1", symbol: "XYZ", target_month: "2028-05",
    archived_at: "2026-08-05T00:00:00+00:00" });
  const trashedB = libraryRow({
    id: "s2", symbol: "ABC", target_month: "2028-06",
    archived_at: "2026-08-04T00:00:00+00:00" });
  let archived = [trashedA, trashedB];

  await page.route("**/api/scenarios", (route) =>
    route.fulfill({ json: [] }));
  await page.route("**/api/scenarios?include_archived=true", (route) =>
    route.fulfill({ json: archived }));
  await page.route("**/api/scenarios/s1/restore", (route) => {
    archived = archived.filter((r) => r.id !== "s1");
    return route.fulfill({ json: { restored: true } });
  });
  await page.route("**/api/scenarios/s2", (route) => {
    archived = archived.filter((r) => r.id !== "s2");
    return route.fulfill({ status: 204, body: "" });
  });

  await page.goto("/");
  await expect(page.getByText(/還沒有劇本/)).toBeVisible();
  await page.getByRole("link", { name: "垃圾桶", exact: true }).click();
  // OG-02（#318）：垃圾桶是獨立全寬頁面，不再是側欄裡的「左側面板」
  // ——`page` 本身即可，不需要額外 scope 消歧義。
  const trash = page;
  await expect(trash.getByText("XYZ", { exact: true })).toBeVisible();
  await expect(trash.getByText("ABC", { exact: true })).toBeVisible();

  await page.getByRole("button", { name: "還原 XYZ 2028-05" }).click();
  await expect(trash.getByText("XYZ", { exact: true })).not.toBeVisible();
  await page.getByText("‹ 劇本庫").click();
  await expect(page.getByRole("link", { name: /XYZ/ })).toBeVisible();

  await page.getByRole("link", { name: "垃圾桶", exact: true }).click();
  await page.getByRole("button", { name: "永久刪除 ABC 2028-06" }).click();
  const sheet = page.getByRole("alertdialog");
  await expect(sheet).toContainText("ABC");
  await expect(sheet).toContainText("2028-06");
  await sheet.getByRole("button", { name: "永久刪除" }).click();

  await expect(trash.getByText("垃圾桶是空的。")).toBeVisible();
});

test("桌面版垃圾桶批次操作：全選後批次還原（TR5／#93）", async ({ page }) => {
  const trashedA = libraryRow({
    id: "s1", symbol: "XYZ", target_month: "2028-05",
    archived_at: "2026-08-05T00:00:00+00:00" });
  const trashedB = libraryRow({
    id: "s2", symbol: "ABC", target_month: "2028-06",
    archived_at: "2026-08-04T00:00:00+00:00" });
  let archived = [trashedA, trashedB];

  await page.route("**/api/scenarios", (route) =>
    route.fulfill({ json: [] }));
  await page.route("**/api/scenarios?include_archived=true", (route) =>
    route.fulfill({ json: archived }));
  await page.route("**/api/scenarios/s1/restore", (route) => {
    archived = archived.filter((r) => r.id !== "s1");
    return route.fulfill({ json: { restored: true } });
  });
  await page.route("**/api/scenarios/s2/restore", (route) => {
    archived = archived.filter((r) => r.id !== "s2");
    return route.fulfill({ json: { restored: true } });
  });

  await page.goto("/");
  await page.getByRole("link", { name: "垃圾桶", exact: true }).click();
  // OG-02（#318）：垃圾桶是獨立全寬頁面，`page` 本身即可，不需要額外
  // scope 消歧義。
  const trash = page;
  await expect(trash.getByText("XYZ", { exact: true })).toBeVisible();
  await expect(trash.getByText("ABC", { exact: true })).toBeVisible();

  await page.getByRole("button", { name: "全選" }).click();
  await expect(page.getByText("已選 2 個")).toBeVisible();
  await page.getByRole("button", { name: "還原已選" }).click();

  await expect(trash.getByText("垃圾桶是空的。")).toBeVisible();
  await page.getByText("‹ 劇本庫").click();
  await expect(page.getByRole("link", { name: /XYZ/ })).toBeVisible();
  await expect(page.getByRole("link", { name: /ABC/ })).toBeVisible();
});

test("劇本庫卡片瘦身：固定視窗高度一次看到的劇本數比舊版大卡片多" +
     "（決策 K／#108，OG-02／#318 起量測基準從側欄改成整個 viewport）",
   async ({ page }) => {
  // 只驗結構性密度（打開頁面、不捲動能塞進幾列），不驗任何像素間距
  // 數值——跟手機版 smoke.spec.ts「Compact row 的密度」那條案例同一套
  // 測試哲學（spec #77〈Testing Decisions〉）。舊版 `.card`（padding
  // 16px、六列各自 12px 分隔線）一屏通常只放得下 2～3 張；決策 K 改用
  // 跟手機版一樣的三層 compact row 後應該明顯更多，門檻取一個舊版無論
  // 如何都到不了、但留有安全餘裕的數字。
  const rows = Array.from({ length: 12 }, (_, i) =>
    libraryRow({ id: `s${i}`, symbol: `SYM${i}`,
                 latest_analyzed_at: null, best_return: null }));
  await page.route("**/api/scenarios", (route) => route.fulfill({ json: rows }));
  await page.route("**/api/scenarios/refresh-run", (route) =>
    route.fulfill({ json: {
      results: rows.map((r) => ({ scenario_id: (r as { id: string }).id, ok: true, row: r })),
      remaining: [],
    } }));
  await page.route("**/api/scenarios/*/refresh", (route, req) =>
    route.fulfill({ json: rows.find((r) => req.url().includes(`/${r.id}/`)) }));

  await page.goto("/");
  await expect(page.getByRole("listitem").first()).toBeVisible();

  // OG-02：劇本庫不再受限於側欄寬度／高度，是整個全寬頁面（頂欄常駐
  // ＋頁面本身自然捲動）——`boundingBox()` 是 viewport 相對座標，初始
  // 捲動位置（scrollY=0）下直接跟 viewport 高度比較，就是「打開頁面
  // 當下不捲動看得到幾張卡」。
  const viewportHeight = page.viewportSize()!.height;
  const cards = await page.locator("li.compact-card").all();
  let visibleWithoutScrolling = 0;
  for (const card of cards) {
    const box = await card.boundingBox();
    if (box && box.y >= 0 && box.y + box.height <= viewportHeight) {
      visibleWithoutScrolling += 1;
    }
  }

  // 門檻沿用既有數字（先前為常駐頂欄扣掉可用高度所降到的 4）——全寬
  // 頁面理論上只會更寬鬆，不刻意調高冒進，這條測試的目的是防止密度
  // 被無聲吃回去，不是逐像素校準版面。
  expect(visibleWithoutScrolling).toBeGreaterThanOrEqual(4);
});

test("詳細頁密度：桌面一屏能看到的比例明顯提高（QA-FIX-3／QA-01）",
     async ({ page }) => {
  await routeTwoScenarios(page);
  await page.goto("/#/s/s1");
  await expect(page.locator(".detail-page .card").first()).toBeVisible();

  // 只驗結構性密度，不驗任何像素間距數值——跟 #108 劇本庫瘦身、
  // #82 手機 compact row 同一套測試哲學。
  // QA-01 量測基準：同一份契約樣本下 scrollHeight 2668px ÷ 800px
  // 視窗 ＝ 3.33 螢幕，該輪壓到 3.00。QA 修正把頂部三卡合一之後實測
  // 2402px→1989px ＝ 2.49 螢幕，門檻跟著收到 2.70（介於兩者之間留
  // 餘裕），把這一輪的改善釘住、不讓它日後被無聲吃回去。
  const vh = page.viewportSize()!.height;
  const total = await page.locator(".detail-page .screen")
    .evaluate((el) => el.scrollHeight);
  expect(total / vh).toBeLessThan(2.70);

  // 資訊一項不減少：SW-10（#340，Owner 真機驗收）起「劇本設定」／
  // 「劇本摘要」兩張卡已整段刪除（逐項比對後跟身分列／進場面板全部
  // 重複），這裡改成驗證這些欄位確實還在新的位置，不是隨兩張卡一起
  // 無聲消失。
  const header = page.locator(".detail-page .toolbar");
  for (const label of ["現價", "還需", "距目標"]) {
    await expect(header.getByText(new RegExp(label))).toBeVisible();
  }

  const entryPanel = page.locator(".detail-page .candidate-panel-body");
  await expect(entryPanel.getByText("淨成本 / 股")).toBeVisible();
  await expect(entryPanel.locator("th", { hasText: "Bid" })).toBeVisible();
  await expect(entryPanel.locator("th", { hasText: "Ask" })).toBeVisible();

  await expect(page.locator(".detail-page .detail-rank-list").getByText("#1"))
    .toBeVisible();

  await expect(page.getByRole("region", { name: "劇本設定" })).toHaveCount(0);
  await expect(page.getByRole("region", { name: "劇本摘要" })).toHaveCount(0);

  // Heatmap 格子字級：QA 修正明文要求「格子再縮小、降低 padding」，
  // 13px→12px 是那一輪刻意調的值，不是被密度壓縮波及的副作用。12px
  // 同時是這張表的可讀性下限——再小就不該無聲往下調。
  await expect(page.locator(".detail-page .heatmap-table td").first())
    .toHaveCSS("font-size", "12px");
});

/**
 * QA-FIX-4（QA-01）：批次操作列在桌面必須吸底。
 *
 * 刻意用 boundingBox 對照 viewport 幾何，**不用** `isVisible()`——
 * 後者只代表「有版面框、非 display:none」，元素捲到畫面外一千像素
 * 它照樣回報 true，這正是原本 e2e 沒抓到這個問題的原因。
 */
async function expectBatchBarInViewport(page: import("@playwright/test").Page) {
  const bar = page.locator(".batch-action-bar");
  await expect(bar).toBeVisible();
  const vh = page.viewportSize()!.height;
  const box = (await bar.boundingBox())!;
  expect(box.y).toBeGreaterThanOrEqual(0);
  expect(box.y + box.height).toBeLessThanOrEqual(vh + 1);
}

test("桌面垃圾桶：全選後批次動作立刻在視窗內可操作（QA-FIX-4／QA-01）",
   async ({ page }) => {
  // 夠多筆才會把批次列推到一屏之外——這正是回報的情境。
  const trashed = Array.from({ length: 8 }, (_, i) => libraryRow({
    id: `s${i}`, symbol: `SYM${i}`, target_month: "2028-05",
    archived_at: "2026-08-05T00:00:00+00:00" }));
  await page.route("**/api/scenarios", (route) => route.fulfill({ json: [] }));
  await page.route("**/api/scenarios?include_archived=true", (route) =>
    route.fulfill({ json: trashed }));

  await page.goto("/#/trash");
  await page.getByRole("button", { name: "全選" }).click();
  await expect(page.getByText("已選 8 個")).toBeVisible();

  await expectBatchBarInViewport(page);
  // 兩顆動作鈕本身也要在視窗內，不是只有那條列勉強露出來
  const vh = page.viewportSize()!.height;
  for (const name of ["還原已選", "永久刪除已選"]) {
    const btn = (await page.getByRole("button", { name }).boundingBox())!;
    expect(btn.y + btn.height).toBeLessThanOrEqual(vh + 1);
  }
});

test("桌面主劇本庫：批次選取後動作列同樣吸底（QA-FIX-4／QA-01）",
   async ({ page }) => {
  const rows = Array.from({ length: 10 }, (_, i) =>
    libraryRow({ id: `s${i}`, symbol: `SYM${i}`,
                 latest_analyzed_at: null, best_return: null }));
  await page.route("**/api/scenarios", (route) => route.fulfill({ json: rows }));
  await page.route("**/api/scenarios/refresh-run", (route) =>
    route.fulfill({ json: {
      results: rows.map((r) => ({ scenario_id: (r as { id: string }).id, ok: true, row: r })),
      remaining: [],
    } }));
  await page.route("**/api/scenarios/*/refresh", (route, req) =>
    route.fulfill({ json: rows.find((r) => req.url().includes(`/${r.id}/`)) }));

  await page.goto("/");
  await expect(page.getByRole("listitem").first()).toBeVisible();
  await page.getByRole("button", { name: "選取要移入垃圾桶的劇本" }).click();
  await page.getByRole("link", { name: /SYM0/ }).click();
  await expect(page.getByText("已選 1 個")).toBeVisible();

  await expectBatchBarInViewport(page);
});

/* ---------- 設定頁（Settings／#124） ---------- */

const OPPORTUNITY_SEARCH_DEFAULTS = {
  universe_id: "sp500",
  custom_symbols: [] as string[],
  percentile_max: 20,
  dispersion_max: 10,
  strategies: ["single-leg", "vertical-spread", "butterfly"],
  sort: "return",
};

const settingsView = {
  supported_providers: [{ id: "marketdata-app", label: "Market Data App" }],
  market_data: { mode: "default", provider: null, default_label: "Cboe" },
  historical_iv: { mode: "default", provider: null, default_label: "無" },
  credentials: {
    "marketdata-app": {
      configured: false, masked: null, updated_at: null,
      status: "unset", reason: null, checked_at: null,
    },
  },
  market_data_effective: { source: "Cboe", fallback: false, reason: null },
  historical_iv_enabled: false,
  // OS-02（#391）：機會搜尋設定（後端沒存過時回的預設值）與其選項。
  opportunity_search: OPPORTUNITY_SEARCH_DEFAULTS,
  opportunity_search_options: {
    universes: [
      { id: "sp500", label: "S&P 500 成分股", provisional: false, symbol_count: 503,
        version_date: "2026-11-08" },
      { id: "custom", label: "自訂清單", provisional: false, symbol_count: null,
        version_date: null },
    ],
    strategies: ["single-leg", "vertical-spread", "butterfly"],
    sorts: [{ id: "return", label: "股價達標時的策略報酬（高→低）" },
              { id: "cost", label: "投入成本（低→高）" },
              { id: "max_loss", label: "最大損失（低→高）" }],
    custom_symbols_max: 50,
    defaults: OPPORTUNITY_SEARCH_DEFAULTS,
  },
  updated_at: null,
};

const settingsSaved = {
  ...settingsView,
  market_data: { mode: "custom", provider: "marketdata-app", default_label: "Cboe" },
  credentials: {
    "marketdata-app": {
      configured: true, masked: "••••••••abcd",
      updated_at: "2026-08-12T00:00:00+00:00",
      status: "unverified", reason: null, checked_at: null,
    },
  },
};

async function routeSettings(page: import("@playwright/test").Page) {
  // AUTH-06（#313）：同 `smoke.spec.ts::routeSettingsMobile` 的理由——
  // 模擬「已登入 Super Admin」讓這些既有測試繼續測它們本來要測的東西
  // （設定頁資料流），不是登入流程本身。持久登入靠 `HttpOnly` cookie，
  // 前端不再需要（也不能）自己往 sessionStorage 塞任何東西。
  await page.route("**/api/auth/status",
    (route) => route.fulfill({ json: { role: "superadmin" } }));
  await routeTwoScenarios(page);
  let saved = false;
  await page.route("**/api/settings", (route) => {
    if (route.request().method() === "PUT") saved = true;
    return route.fulfill({ json: saved ? settingsSaved : settingsView });
  });
  await page.route("**/api/settings/credentials/**", (route) => {
    saved = true;
    return route.fulfill({ json: settingsSaved });
  });
  // Settings 現在也掛著 Diagnostics 區塊（DG-06／#149）——預設回空
  // 清單，需要非空清單的測試自己再覆蓋這個 route。
  await page.route("**/api/diagnostics*", (route) => route.fulfill({ json: [] }));
  // OG-11（#322）：`<SuperUserAdmin />`（管理後台分頁）掛載時打
  // `/api/superuser/owners`／`/api/ops/metrics`——這裡的既有測試多數
  // 不關心管理後台本身（那由角色可見度矩陣測試與
  // `SuperUserAdmin.test.tsx` 專屬覆蓋），預設回空清單／最小假體，
  // 讓切到「管理後台」分頁不會因為這兩個新請求沒攔截而掛掉。
  await page.route("**/api/superuser/owners*",
    (route) => route.fulfill({ json: [] }));
  await page.route("**/api/superuser/audit-log",
    (route) => route.fulfill({ json: [] }));
  await page.route("**/api/ops/metrics", (route) => route.fulfill({ json: {
    chain_fetch_count: [], chain_429_count: [], stale_serve_count: [],
    cold_miss_count: [], refresh_duration_ms: [],
    abandoned_owner_cleanup_count: [],
    table_size: {},
    anonymous_owners: { active: 0, abandoned: 0, eligible_for_hard_delete: 0,
                       protected: 0, total: 0 },
    scenarios: { total: 0, average_per_owner: 0 },
    alerts: [],
    vendor_fuse: { used: 0, budget: null },
  } }));
}

/** OG-11（#322）：桌面設定頁左側 subnav 切分頁——內容收進分頁後，既有
 *  測試得先點對應分頁才看得到自己要測的區塊（改版前是單欄堆疊，一次
 *  全部可見）。 */
async function openSettingsTab(
  page: import("@playwright/test").Page, label: string,
) {
  await page.getByRole("tab", { name: label }).click();
}

test("OG-02（#318）：設定入口在常駐頂欄導覽，任何頁面都按得到；內容" +
     "是獨立全寬頁面（取代 #124「固定在 sidebar 最下方」已退場的側欄" +
     "版本）", async ({ page }) => {
  await routeSettings(page);
  await page.goto("/");

  // Settings 頁面自己也有一個「‹ 劇本庫」返回連結（子字串會跟頂欄的
  // 「劇本庫」撞名），這裡明確 scope 回頂欄導覽。
  const nav = topbarNav(page);
  const entry = nav.getByRole("link", { name: "設定" });
  await expect(entry).toBeVisible();
  await entry.click();
  // OG-11（#322）：「Data / API」收進「資料來源」分頁，不是預設分頁
  // （預設「一般」）。
  await openSettingsTab(page, "資料來源");
  await expect(page.getByText("Data / API")).toBeVisible();
  // 全寬頁面：劇本庫清單不再同時顯示。
  await expect(page.getByRole("link", { name: /ABC/ })).not.toBeVisible();

  // 常駐：從設定頁本身也看得到、按得到頂欄「劇本庫」連結。
  await nav.getByRole("link", { name: "劇本庫", exact: true }).click();
  await expect(page.getByRole("link", { name: /ABC/ })).toBeVisible();
});

test("桌面版：切到自訂、存 token，畫面只顯示遮罩", async ({ page }) => {
  await routeSettings(page);
  await page.goto("/#/settings");
  await openSettingsTab(page, "資料來源");

  const md = page.getByRole("region", { name: "Market Data" });
  await expect(md.getByText("預設：Cboe")).toBeVisible();
  await md.getByRole("radio", { name: "自訂" }).click();

  await expect(md.getByText("目前支援：Market Data App")).toBeVisible();
  await expect(md.getByText("需自行申請 API Token")).toBeVisible();

  await md.getByLabel("API Token").fill("tok-secret-abcd");
  await md.getByRole("button", { name: "儲存" }).click();

  await expect(md.getByText("已儲存 ••••••••abcd")).toBeVisible();
  // 完整 token 不得留在畫面上
  await expect(page.locator("body")).not.toContainText("tok-secret-abcd");
});

test("桌面版：測試連線走完未設定 → 尚未驗證 → 已連線（Settings／#125）",
   async ({ page }) => {
  // AUTH-06（#313）：同 `routeSettings` 的理由——這條測的是三段式驗證
  // 狀態機，不是登入流程，先模擬已登入 Super Admin。
  await page.route("**/api/auth/status",
    (route) => route.fulfill({ json: { role: "superadmin" } }));
  await routeTwoScenarios(page);
  const base = {
    supported_providers: [{ id: "marketdata-app", label: "Market Data App" }],
    market_data: {
      mode: "custom", provider: "marketdata-app", default_label: "Cboe",
    },
    historical_iv: { mode: "default", provider: null, default_label: "無" },
    updated_at: null,
  };
  const unset = {
    ...base,
    credentials: {
      "marketdata-app": {
        configured: false, masked: null, updated_at: null,
        status: "unset", reason: null, checked_at: null,
      },
    },
    market_data_effective: {
      source: "Cboe", fallback: true,
      reason: "Market Data App 尚未設定 token，改用預設來源",
    },
  };
  const unverified = {
    ...base,
    credentials: {
      "marketdata-app": {
        configured: true, masked: "••••••••abcd",
        updated_at: "2026-08-12T00:00:00+00:00",
        status: "unverified", reason: null, checked_at: null,
      },
    },
    market_data_effective: {
      source: "Cboe", fallback: true,
      reason: "Market Data App 尚未測試連線，改用預設來源",
    },
  };
  const connected = {
    ...base,
    credentials: {
      "marketdata-app": {
        configured: true, masked: "••••••••abcd",
        updated_at: "2026-08-12T00:00:00+00:00",
        status: "ok", reason: null,
        checked_at: "2026-08-12T01:00:00+00:00",
      },
    },
    market_data_effective: {
      source: "Market Data App", fallback: false, reason: null,
    },
  };

  // 三個階段的形狀相同、欄位值不同；`any` 沿用本檔案既有慣例
  // （見檔頭的 `const sample: any`），不讓 TS 從第一個字面值
  // 推出過窄的型別。
  let stage: any = unset;
  await page.route("**/api/settings", (route) =>
    route.fulfill({ json: stage }));
  await page.route("**/api/settings/credentials/*/test", (route) => {
    stage = connected;
    return route.fulfill({ json: connected });
  });
  await page.route("**/api/settings/credentials/marketdata-app", (route) => {
    stage = unverified;
    return route.fulfill({ json: unverified });
  });
  await page.route("**/api/diagnostics*", (route) => route.fulfill({ json: [] }));

  await page.goto("/#/settings");
  await openSettingsTab(page, "資料來源");
  const md = page.getByRole("region", { name: "Market Data" });

  // 狀態列鎖定 `.settings-status`：fallback 提示裡也有「尚未設定 token」
  // 字樣，用純文字比對會同時命中兩處。
  const status = md.locator(".settings-status");

  // 未設定：測試連線按不下去，而且已經誠實說明現在其實用的是 Cboe
  await expect(status).toContainText("未設定");
  await expect(md.getByRole("button", { name: "測試連線" })).toBeDisabled();
  await expect(md.getByText(/目前使用 Cboe/)).toBeVisible();

  // 存了 token → 尚未驗證（不是「已連線」）
  await md.getByLabel("API Token").fill("tok-secret-abcd");
  await md.getByRole("button", { name: "儲存" }).click();
  await expect(status).toContainText("尚未驗證");

  // 測試連線 → 已連線，fallback 提示消失
  await md.getByRole("button", { name: "測試連線" }).click();
  await expect(status).toContainText("已連線");
  await expect(md.getByText(/目前使用 Cboe/)).toHaveCount(0);
});

test("桌面版：Settings 的 Diagnostics 區塊可讀可操作（DG-06／#149）",
   async ({ page }) => {
  await routeSettings(page);
  let events: unknown[] = [{
    event_id: "evt-e2e-desktop", correlation_id: "cid-e2e-desktop",
    ts: "2026-08-15T00:00:00+00:00", subsystem: "historical_iv",
    stage: "vendor_fetch", severity: "error", user_facing: true,
    message: "vendor 連線失敗", context: { http_status: 429 },
  }];
  await page.route("**/api/diagnostics*", (route) => {
    if (route.request().method() === "DELETE") {
      events = [];
      return route.fulfill({ json: { cleared: 1 } });
    }
    return route.fulfill({ json: events });
  });

  await page.goto("/#/settings");
  await openSettingsTab(page, "診斷");

  const section = page.getByRole("region", { name: "Diagnostics" });
  await expect(section).toBeVisible();
  await expect(section.getByText("vendor_fetch")).toBeVisible();
  await expect(section.getByText("錯誤")).toBeVisible();
  await expect(section.getByText("vendor 連線失敗")).toBeVisible();

  await section.getByText("vendor 連線失敗").click();
  await expect(section.getByText("evt-e2e-desktop")).toBeVisible();
  await expect(section.getByText("http_status")).toBeVisible();

  await section.getByRole("button", { name: "Clear diagnostics" }).click();
  await section.getByRole("button", { name: "確定清除" }).click();
  await expect(section.getByText("目前沒有紀錄")).toBeVisible();
});

test("桌面版：設定頁「刪除我的所有資料」需二次確認，確認後回到空的劇本庫（PB-04／#296）",
   async ({ page }) => {
  await routeSettings(page);
  let deleted = false;
  await page.route("**/api/me", (route) => {
    if (route.request().method() === "DELETE") {
      deleted = true;
      return route.fulfill({ status: 204, body: "" });
    }
    return route.continue();
  });
  await page.goto("/#/settings");
  await openSettingsTab(page, "刪除我的資料");

  const section = page.getByRole("region", { name: "刪除我的資料" });
  await expect(section).toBeVisible();

  await section.getByRole("button", { name: "立刻刪除我的所有資料" }).click();
  const dialog = page.getByRole("alertdialog");
  await expect(dialog).toBeVisible();
  expect(deleted).toBe(false);

  await dialog.getByRole("button", { name: "取消" }).click();
  await expect(dialog).toHaveCount(0);
  expect(deleted).toBe(false);

  await section.getByRole("button", { name: "立刻刪除我的所有資料" }).click();
  await page.getByRole("alertdialog").getByRole("button", { name: "確定刪除" }).click();

  await expect(page).toHaveURL(/#\/$/);
  expect(deleted).toBe(true);
});

/* ---------- 三層角色持久登入（AUTH-06／#313） ---------- */

const ROLE_SUPERUSER_PASSWORD = "correct-superuser-secret";
const ROLE_SUPERADMIN_PASSWORD = "correct-superadmin-secret";

/** 桌面版對應 `smoke.spec.ts::routeRoleJourney`——詳細頁（Historical
 *  IV）與設定頁（登入表單／跨 owner 管理面板）共用同一份角色狀態，
 *  才測得出「在設定頁登入一次，詳細頁也立刻看得到效果」這種跨頁面的
 *  持久性。`historical_iv_enabled` 固定 `true`，這裡只在乎角色這一道
 *  閘門，「是否啟用」那道既有閘門有專屬測試覆蓋，不重複驗證。 */
async function routeRoleJourney(page: import("@playwright/test").Page) {
  let role: "normal" | "superuser" | "superadmin" = "normal";

  await routeTwoScenarios(page, sampleLongCall);
  await page.route("**/api/settings", (route) =>
    route.fulfill({ json: { ...settingsView, historical_iv_enabled: true } }));
  await page.route("**/api/scenarios/*/iv-history*", (route) =>
    route.fulfill({ json: fullIvResponse() }));
  await page.route("**/api/superuser/owners*", (route) => route.fulfill({ json: [] }));
  await page.route("**/api/superuser/audit-log*", (route) => route.fulfill({ json: [] }));
  await page.route("**/api/diagnostics*", (route) => route.fulfill({ json: [] }));
  // OG-11（#322）：「管理後台」分頁掛載 `<SuperUserAdmin />` 時連帶
  // 掛的 `OpsStats` 一律打這個端點。
  await page.route("**/api/ops/metrics", (route) => route.fulfill({ json: {
    chain_fetch_count: [], chain_429_count: [], stale_serve_count: [],
    cold_miss_count: [], refresh_duration_ms: [],
    abandoned_owner_cleanup_count: [],
    table_size: {},
    anonymous_owners: { active: 0, abandoned: 0, eligible_for_hard_delete: 0,
                       protected: 0, total: 0 },
    scenarios: { total: 0, average_per_owner: 0 },
    alerts: [],
    vendor_fuse: { used: 0, budget: null },
  } }));

  await page.route("**/api/auth/login", async (route) => {
    const body = JSON.parse(route.request().postData() ?? "{}") as
      { password?: string };
    if (body.password === ROLE_SUPERADMIN_PASSWORD) role = "superadmin";
    else if (body.password === ROLE_SUPERUSER_PASSWORD) role = "superuser";
    else {
      await route.fulfill({ status: 401, json: { detail: "密碼錯誤" } });
      return;
    }
    await route.fulfill({ json: { role } });
  });
  await page.route("**/api/auth/reset-role", async (route) => {
    role = "normal";
    await route.fulfill({ json: { role } });
  });
  await page.route("**/api/auth/status", (route) =>
    route.fulfill({ json: { role } }));
}

/**
 * 登入／重設權限**成功**之後，正式程式會自己整頁重新載入一次（`reloadAfterAccountSwitch()`；OPTION-CHASER-CROSS-DEVICE-
 * ACCOUNT-001：換了身分就不留上一個身分的任何快取）。那次載入是在登入請求回來之後才發出，Playwright 的 `click()` 不會等它：
 * 畫面一更新（「目前身分：…」）測試就接著 `page.reload()`／`page.goto()`，兩次導覽互相打斷，間歇出現
 * `page.reload: net::ERR_ABORTED; maybe frame was detached?`（FIX-02／#477：基準 iPhone 3/30、桌面 1/30）。
 * 正式程式的行為是刻意的、沒有競態；競態在測試。所以：按下去的同時就開始等那次載入，等它完成再往下。
 * 密碼錯誤（不會重新載入）不要用這個。
 */
async function clickAndAwaitAccountSwitchReload(
  page: import("@playwright/test").Page, button: import("@playwright/test").Locator,
) {
  const reloaded = page.waitForEvent("load");
  await button.click();
  await reloaded;
}

test("桌面版：持久登入——登入後重新整理仍維持身分，不必重打密碼；重設權限後" +
     "回到 Normal User（AUTH-06／#313）", async ({ page }) => {
  await routeRoleJourney(page);
  await page.goto("/#/settings");

  const login = page.getByRole("region", { name: "登入" });
  await expect(login.getByLabel("密碼")).toBeVisible();

  // 密碼錯誤：顯示錯誤，仍是 Normal User（表單仍在）
  await login.getByLabel("密碼").fill("wrong-password");
  await login.getByRole("button", { name: "登入" }).click();
  await expect(login.getByRole("alert")).toBeVisible();
  await expect(login.getByLabel("密碼")).toBeVisible();

  // 正確密碼登入 Super User
  await login.getByLabel("密碼").fill(ROLE_SUPERUSER_PASSWORD);
  await clickAndAwaitAccountSwitchReload(page, login.getByRole("button", { name: "登入" }));
  await expect(login.getByText(/目前身分：Super User/)).toBeVisible();

  // 模擬瀏覽器重啟：整頁重新整理讓前端全部 JS 狀態（含 fetchCache）
  // 歸零；角色真相只可能來自伺服器（這裡的 mock 把它活在
  // `page.route()` closure 裡，模擬真正的 `HttpOnly` cookie），重整後
  // 不必重打密碼就該維持登入。
  await page.reload();
  await expect(page.getByRole("region", { name: "登入" })
    .getByText(/目前身分：Super User/)).toBeVisible();
  await expect(page.getByLabel("密碼")).toHaveCount(0);

  // 重設權限：立刻回到 Normal User，密碼輸入框重新出現
  await clickAndAwaitAccountSwitchReload(page, page.getByRole("button", { name: "重設為 Normal User" }));
  await expect(page.getByLabel("密碼")).toBeVisible();
  await expect(page.getByText(/目前身分：/)).toHaveCount(0);

  // 重設權限後再重新整理依然是 Normal User——不是「重設只在這次分頁生效」
  await page.reload();
  await expect(page.getByLabel("密碼")).toBeVisible();
  await expect(page.getByText(/目前身分：/)).toHaveCount(0);
});

test("桌面版：角色可見度矩陣——Normal／Super User／Super Admin 三態下" +
     "Historical IV 卡片與管理面板各自的可見度不同（AUTH-06／#313）",
   async ({ page }) => {
  await routeRoleJourney(page);

  // Normal User：詳細頁看不到 Historical IV，設定頁看不到管理面板
  await page.goto("/#/s/s1");
  await expect(page.locator(".iv-history")).toHaveCount(0);
  await page.goto("/#/settings");
  await expect(
    page.getByRole("region", { name: "Super User 管理面板" }),
  ).toHaveCount(0);

  // 登入 Super User：Historical IV 可見，管理面板仍不可見
  await page.getByLabel("密碼").fill(ROLE_SUPERUSER_PASSWORD);
  await clickAndAwaitAccountSwitchReload(page, page.getByRole("button", { name: "登入" }));
  await expect(page.getByText(/目前身分：Super User/)).toBeVisible();
  await expect(
    page.getByRole("region", { name: "Super User 管理面板" }),
  ).toHaveCount(0);
  await page.goto("/#/s/s1");
  await expect(page.locator(".iv-history")).toBeVisible();

  // 換成 Super Admin：得先重設權限（單一 cookie 一次只代表一個角色，不是
  // 「已登入時再打一次不同密碼」）——Historical IV 依然可見。
  // CLAUDE-SETTINGS-ROLE-IA-001：subnav 不再有「管理後台」分頁，旁邊一個
  // 入口連到獨立的管理中心頁（`#/admin`）。
  await page.goto("/#/settings");
  await clickAndAwaitAccountSwitchReload(page, page.getByRole("button", { name: "重設為 Normal User" }));
  await page.getByLabel("密碼").fill(ROLE_SUPERADMIN_PASSWORD);
  await clickAndAwaitAccountSwitchReload(page, page.getByRole("button", { name: "登入" }));
  await expect(page.getByText(/目前身分：Super Admin/)).toBeVisible();
  await expect(page.getByRole("tab", { name: "管理後台" })).toHaveCount(0);
  await page.getByRole("link", { name: /進入管理中心/ }).click();
  await expect(page).toHaveURL(/#\/admin$/);
  await expect(page.getByRole("heading", { name: "管理中心" })).toBeVisible();
  await expect(
    page.getByRole("region", { name: "Super User 管理面板" }),
  ).toBeVisible();
  await page.goto("/#/s/s1");
  await expect(page.locator(".iv-history")).toBeVisible();

  // 重設權限：兩者都不再可見
  await page.goto("/#/settings");
  await clickAndAwaitAccountSwitchReload(page, page.getByRole("button", { name: "重設為 Normal User" }));
  // 明確等到畫面真的换回登入表單（Normal User 狀態已經真的落地），
  // 才離開設定頁——避免詳細頁在 `getAuthStatusCached()` 的快取值真正
  // 換成 "normal" 之前就搶先掛載、讀到還沒更新完的舊角色（光靠「管理
  // 面板消失」這個斷言不足以保證快取已經寫定）。
  await expect(page.getByLabel("密碼")).toBeVisible();
  await page.goto("/#/admin");
  await expect(page).toHaveURL(/#\/settings$/);
  await expect(
    page.getByRole("region", { name: "Super User 管理面板" }),
  ).toHaveCount(0);
  await page.goto("/#/s/s1");
  await expect(page.locator(".iv-history")).toHaveCount(0);
});

test("桌面版：編輯劇本沿用工作區上方的既有表單，取消隨時可按（#132）",
   async ({ page }) => {
  let current: any = libraryRow({ id: "s1", symbol: "TLT", target_price: 105,
                                  target_month: "2028-06" });
  const patched: any[] = [];
  await page.route("**/api/scenarios", (route) =>
    route.fulfill({ json: [current] }));
  await page.route("**/api/scenarios/s1", (route) => {
    if (route.request().method() === "PATCH") {
      const body = route.request().postDataJSON();
      patched.push(body);
      current = { ...current, ...body };
      return route.fulfill({ json: current });
    }
    return route.fulfill({ json: current });
  });
  await page.route("**/api/scenarios/s1/refresh", (route) =>
    route.fulfill({ json: current }));
  // 開站那一輪走批次端點（T08／#196）。
  await page.route("**/api/scenarios/refresh-run", (route) =>
    route.fulfill({ json: { results: [{ scenario_id: "s1", ok: true,
      row: current }], remaining: [] } }));

  await page.goto("/");
  await page.getByRole("button", { name: /編輯 TLT/ }).click();
  await expect(page.getByText("編輯劇本")).toBeVisible();
  await expect(page.getByLabel("標的代號")).toBeDisabled();

  // 打到一半、內容不合法時仍然可以取消
  await page.getByLabel("目標價位").fill("abc");
  await page.getByRole("button", { name: "取消" }).click();
  await expect(page.getByText("編輯劇本")).toHaveCount(0);
  expect(patched).toEqual([]);

  // 再進去改一次並存檔
  await page.getByRole("button", { name: /編輯 TLT/ }).click();
  await page.getByLabel("目標價位").fill("120");
  await page.getByRole("button", { name: "儲存變更" }).click();
  await expect(page.getByText("編輯劇本")).toHaveCount(0);
  expect(patched).toHaveLength(1);
});

/* ---------- Strategy Family 勾選與 eligibility（T10／#227） ---------- */

test("桌面版：建立劇本一個 family 都沒勾就送出，擋在前端並說明原因（T10／#227）",
   async ({ page }) => {
  let postCount = 0;
  await page.route("**/api/scenarios", (route) => {
    if (route.request().method() === "POST") {
      postCount += 1;
      return route.fulfill({ status: 422, json: { detail: "不該送到這裡" } });
    }
    return route.fulfill({ json: [] });
  });
  await page.goto("/");
  await expect(page.getByText(/還沒有劇本/)).toBeVisible();

  await page.getByRole("button", { name: "＋ 建立劇本" }).click();
  await page.getByLabel("標的代號").fill("tlt");
  await page.getByLabel("目標價位").fill("120");
  await page.getByLabel("目標年月").click();
  await page.getByLabel("年份").fill("2028");
  await page.getByRole("button", { name: "5 月" }).click();
  // V3.5（#483）：新建劇本預設全選；取消全選後才會擋下送出。
  await expect(page.getByRole("checkbox", { name: "Call / Put" })).toBeChecked();
  await expect(page.getByRole("checkbox", { name: "Vertical Spread" })).toBeChecked();
  await page.getByRole("button", { name: "取消全選" }).click();
  // V3.1（#421）：Butterfly 全站停用，建立表單沒有它。
  await expect(page.getByRole("checkbox", { name: "Butterfly" })).toHaveCount(0);

  await page.getByRole("button", { name: "建立", exact: true }).click();
  await expect(page.getByRole("alert")).toContainText("請至少勾選一個策略類型");
  await expect(page.getByText(/還沒有劇本/)).toBeVisible();
  expect(postCount).toBe(0);
});

test("桌面版：編輯表單顯示不可選的 family 與原因，checkbox 仍可勾選——" +
   "不做推薦／不推薦（T10／#227）", async ({ page }) => {
  const row = {
    ...libraryRow({ id: "s1", symbol: "TLT" }),
    strategies: ["vertical-spread"],
    family_eligibility: {
      "single-leg": { family: "single-leg", eligible: false,
                     reason: "這個策略家族目前還沒有任何已啟用的具體結構。" },
      "vertical-spread": { family: "vertical-spread", eligible: true,
                          reason: null },
    },
  };
  await page.route("**/api/scenarios", (route) =>
    route.fulfill({ json: [row] }));
  await page.route("**/api/scenarios/s1", (route) => route.fulfill({ json: row }));
  await page.route("**/api/scenarios/s1/refresh", (route) =>
    route.fulfill({ json: row }));
  await page.goto("/");

  await page.getByRole("button", { name: /編輯 TLT/ }).click();
  await expect(page.getByText("編輯劇本")).toBeVisible();

  await expect(page.getByRole("checkbox", { name: "Vertical Spread" }))
    .toBeChecked();
  await expect(page.getByRole("checkbox", { name: "Call / Put" }))
    .not.toBeChecked();

  await expect(page.getByText(
    "這個策略家族目前還沒有任何已啟用的具體結構。")).toBeVisible();
  // 不可選只是說明，checkbox 仍可勾選（不做推薦／不推薦）；Butterfly 全站停用，沒有它。
  const singleBox = page.getByRole("checkbox", { name: /Call \/ Put/ });
  await expect(singleBox).toBeEnabled();
  await singleBox.check();
  await expect(singleBox).toBeChecked();
  await expect(page.getByRole("checkbox", { name: /Butterfly/ })).toHaveCount(0);

  for (const banned of ["推薦", "較適合", "Weak Fit"]) {
    await expect(page.getByText(banned)).toHaveCount(0);
  }
});

test("桌面版：編輯可以增減 family，儲存後送出目前完整的勾選集合（T10／#227）",
   async ({ page }) => {
  let current: any = { ...libraryRow({ id: "s1", symbol: "TLT" }),
                       strategies: ["vertical-spread"] };
  const patched: any[] = [];
  await page.route("**/api/scenarios", (route) =>
    route.fulfill({ json: [current] }));
  await page.route("**/api/scenarios/s1", (route) => {
    if (route.request().method() === "PATCH") {
      const body = route.request().postDataJSON();
      patched.push(body);
      current = { ...current, ...body };
      return route.fulfill({ json: current });
    }
    return route.fulfill({ json: current });
  });
  await page.route("**/api/scenarios/s1/refresh", (route) =>
    route.fulfill({ json: current }));
  await page.goto("/");

  await page.getByRole("button", { name: /編輯 TLT/ }).click();
  await page.getByRole("checkbox", { name: "Call / Put" }).check();
  await page.getByRole("button", { name: "儲存變更" }).click();

  await expect(page.getByText("編輯劇本")).toHaveCount(0);
  expect(patched).toHaveLength(1);
  expect(patched[0].strategies).toEqual(["vertical-spread", "single-leg"]);
});

test("桌面版：全選一次勾起全部啟用的 family，已全選時再點同一顆按鈕即取消" +
  "全選，全選後可正常送出（REPAIR-06／#243）", async ({ page }) => {
  const created = { ...libraryRow({ id: "s2", symbol: "SPY" }),
                    strategies: ["single-leg", "vertical-spread"] };
  let postedBody: any = null;
  await page.route("**/api/scenarios", (route) => {
    if (route.request().method() === "POST") {
      postedBody = route.request().postDataJSON();
      return route.fulfill({ status: 201, json: created });
    }
    return route.fulfill({ json: [] });
  });
  await page.route("**/api/scenarios/refresh-run", (route) =>
    route.fulfill({ json: { results: [], remaining: [] } }));
  await page.goto("/");

  await page.getByRole("button", { name: "＋ 建立劇本" }).click();
  // `exact: true`：Playwright 對按鈕名稱是子字串比對，「全選」是
  // 「取消全選」的子字串，不指定 exact 會連後者一起比對到。
  // V3.5（#483）：開啟時就是全選——按鈕文案是「取消全選」、兩個 checkbox 都已勾起。
  await expect(page.getByRole("button", { name: "取消全選" })).toBeVisible();
  for (const label of ["Call / Put", "Vertical Spread"]) {
    await expect(page.getByRole("checkbox", { name: label })).toBeChecked();
  }

  await expect(page.getByRole("button", { name: "全選", exact: true }))
    .toHaveCount(0);
  await page.getByRole("button", { name: "取消全選" }).click();
  for (const label of ["Call / Put", "Vertical Spread"]) {
    await expect(page.getByRole("checkbox", { name: label })).not.toBeChecked();
  }

  await page.getByLabel("標的代號").fill("spy");
  await page.getByLabel("目標價位").fill("700");
  await page.getByLabel("目標年月").click();
  await page.getByLabel("年份").fill("2028");
  await page.getByRole("button", { name: "5 月" }).click();
  await page.getByRole("button", { name: "全選", exact: true }).click();
  await page.getByRole("button", { name: "建立", exact: true }).click();

  await expect(page.getByRole("link", { name: /SPY/ })).toBeVisible();
  expect(postedBody.strategies).toEqual(
    ["single-leg", "vertical-spread"]);
});

test("Phase A2：建立成功後表單自動收合、新卡片被捲入視窗並取得焦點（桌面版）",
     async ({ page }) => {
  const created = withReturns({
    ...sampleRow,
    id: "s1", symbol: "TLT", target_price: 120, target_month: "2028-05",
    latest_analyzed_at: null, best_return: null,
    target_anchor: "2028-05-19", days_to_anchor: 653,
  });
  await page.route("**/api/scenarios", (route) =>
    route.request().method() === "POST"
      ? route.fulfill({ status: 201, json: created })
      : route.fulfill({ json: [] }),
  );
  await page.route("**/api/scenarios/refresh-run", (route) =>
    route.fulfill({ json: { results: [], remaining: [] } }));
  await page.goto("/");

  await page.getByRole("button", { name: "＋ 建立劇本" }).click();
  await page.getByLabel("標的代號").fill("tlt");
  await page.getByLabel("目標價位").fill("120");
  await page.getByLabel("目標年月").click();
  await page.getByLabel("年份").fill("2028");
  await page.getByRole("button", { name: "5 月" }).click();
  await page.getByRole("checkbox", { name: "Call / Put" }).check();
  await page.getByRole("button", { name: "建立", exact: true }).click();

  // 收合：頂部入口字樣變回收合態、欄位不再看得到——桌面版沿用工具列
  // 那顆膠囊鈕，與手機版 `CreateEntry` 各自的入口一樣，成功後都收合。
  await expect(page.getByRole("button", { name: "＋ 建立劇本" })).toBeVisible();
  await expect(page.getByLabel("標的代號")).toBeHidden();

  // 捲動＋聚焦：OG-02（#318）起桌面版清單跟著整頁（body）一起自然
  // 捲動（不再是側欄自己的 `.library-scroll` 內部容器），
  // `Element.scrollIntoView()` 對整頁捲動與巢狀捲動容器一樣有效，
  // 不必分平台各寫一套邏輯。
  const newCardLink = page.getByRole("link", { name: /TLT 2028-05/ });
  await expect(newCardLink).toBeInViewport();
  await expect(newCardLink).toBeFocused();
});

/* ---------- T11（#229）：Strategy Family 分頁 ---------- */

/** 手造一份包含兩個 family 的 view——見 `smoke.spec.ts` 同名函式的
 *  說明，這裡是桌面版對照組，`results[0]` 同樣刻意是被方向閘門擋掉的
 *  那筆（真實回歸情境）。 */
function multiFamilyView() {
  const champKey = sample.results[0].expiry_top10[0].candidate_keys[0];
  const champ = sample.candidate_pool[champKey];
  const buyLeg = champ.legs.find((l: any) => l.side === "buy");
  const lc = {
    ...champ, candidate_key: "lc-key", strategy: "long-call",
    baseline_return: 0.2, comparator: null, legs: [buyLeg],
  };
  return {
    ...sample,
    results: [
      { strategy: "bear-put-spread", status: "skipped_direction", message: "跳過",
       n_qualified: 0, filter_report: null, filter_stages: [], quality_flags: [],
       pair_report: null, expiry_counts: [], expiry_top10: [], disclaimer_text: "" },
      ...sample.results,
      { strategy: "long-call", status: "ok", message: "", n_qualified: 1,
       filter_report: { total: 1, passed: 1 }, filter_stages: [], quality_flags: [],
       pair_report: null,
       expiry_counts: [[sample.baseline_expiry, 1]],
       expiry_top10: [{ expiry: sample.baseline_expiry, candidate_keys: ["lc-key"] }],
       disclaimer_text: "" },
    ],
    candidate_pool: { ...sample.candidate_pool, "lc-key": lc },
    family_eligibility: {
      "single-leg": { family: "single-leg", eligible: true, reason: null },
      "vertical-spread": { family: "vertical-spread", eligible: true, reason: null },
      "butterfly": { family: "butterfly", eligible: false,
                    reason: "這個策略家族目前還沒有任何已啟用的具體結構。" },
    },
  };
}

test("桌面版：多 family 並存——分頁列出、預設打開冠軍所屬 family、切換分頁"
     + "只換排名內容不影響頭條（T11／#229，Call/Put 端到端可用）",
   async ({ page }) => {
  const row = { ...libraryRow({ id: "s1", symbol: "XYZ" }),
               strategies: ["single-leg", "vertical-spread"] };
  const multi = multiFamilyView();
  await page.route("**/api/scenarios", (route) => route.fulfill({ json: [row] }));
  await page.route("**/api/scenarios/s1", (route) =>
    route.fulfill({ json: { ...row, latest_result: multi } }));
  await page.route("**/api/scenarios/refresh-run", (route) =>
    route.fulfill({ json: { results: [{ scenario_id: "s1", ok: true, row }],
                            remaining: [] } }));
  await page.goto("/#/s/s1");

  const detail = page.locator(".detail-page");
  await expect(detail.getByText(/劇本主圖/)).toBeVisible();

  const tabs = detail.getByRole("group", { name: "策略家族" });
  await expect(tabs.getByRole("button")).toHaveCount(2);
  await expect(tabs.getByRole("button", { name: "Vertical Spread" }))
    .toHaveAttribute("aria-pressed", "true");

  // SW-10（#340）起頭條在身分列（`Summary` 摘要卡已整段刪除），顯示的
  // 是冠軍所屬 family（「Vertical Spread」），不是確切策略子類——那個
  // 仍在左欄排名表裡（下面切分頁後另外驗證）。
  const header = detail.locator(".toolbar");
  await expect(header.getByText(/劇本報酬 · Vertical Spread/)).toBeVisible();

  await tabs.getByRole("button", { name: "Call / Put" }).click();
  await expect(tabs.getByRole("button", { name: "Call / Put" }))
    .toHaveAttribute("aria-pressed", "true");
  await expect(detail.getByText("Long Call").first()).toBeVisible();

  // 分頁切走了，頭條依然是冠軍，不隨分頁切換而改變。
  await expect(header.getByText(/劇本報酬 · Vertical Spread/)).toBeVisible();
});

test("OG-06／OG-07（#321／#325）：桌面詳細頁三欄外殼與身分列——左欄 family" +
     " tabs／到期日chip／排名表、中央欄 Heatmap＋三價位階梯、右欄候選面板" +
     "（進場／Payoff／Greeks／報告）＋底部四個 tab；身分列有方向 tag" +
     "與編輯入口", async ({ page }) => {
  const row = { ...libraryRow({ id: "s1", symbol: "XYZ" }),
               strategies: ["single-leg", "vertical-spread"] };
  const multi = multiFamilyView();
  await page.route("**/api/scenarios", (route) => route.fulfill({ json: [row] }));
  await page.route("**/api/scenarios/s1", (route) =>
    route.fulfill({ json: { ...row, latest_result: multi } }));
  await page.route("**/api/scenarios/refresh-run", (route) =>
    route.fulfill({ json: { results: [{ scenario_id: "s1", ok: true, row }],
                            remaining: [] } }));
  await page.goto("/#/s/s1");

  const detail = page.locator(".detail-page");
  await expect(detail.getByText(/劇本主圖/)).toBeVisible();

  // 三欄外殼：左／中／右三個容器都在，右欄（OG-07／#325）是候選面板
  // ——預設「進場」tab，跟著左欄排名表目前選取的那一列（預設＝冠軍）。
  const shell = detail.locator(".detail-shell");
  await expect(shell.locator(".detail-col-left")).toBeVisible();
  await expect(shell.locator(".detail-col-center")).toBeVisible();
  const rightPanel = shell.locator(".detail-col-right");
  await expect(rightPanel).toBeVisible();
  await expect(rightPanel.getByRole("tab", { name: "進場" }))
    .toHaveAttribute("aria-selected", "true");
  await expect(rightPanel.getByText("淨成本 / 股")).toBeVisible();

  // 底部三個 tab（候選策略／分析報告／原始資料），預設停在「候選
  // 策略」——SW-12（#342）：原本第一個「淨成本走勢」tab 隨該功能
  // 整個退休移除，「候選策略」變成預設分頁。
  const bottomTabs = detail.locator(".detail-bottom-tabs");
  await expect(bottomTabs.getByRole("tab", { name: "候選策略" }))
    .toHaveAttribute("aria-selected", "true");
  await expect(bottomTabs.getByRole("heading", { name: "候選策略" }))
    .toBeVisible();

  // 左欄：family tabs（已由上一條測試驗過切換行為，這裡只驗結構齊全）
  // ／到期日 chip／排名表。
  await expect(shell.locator(".detail-col-left")
    .getByRole("group", { name: "策略家族" })).toBeVisible();
  await expect(shell.locator(".detail-col-left")
    .getByRole("group", { name: "到期日" })).toBeVisible();
  await expect(shell.locator(".detail-rank-row").first()).toBeVisible();

  // 中央欄：常駐 Heatmap（不用先展開，本票取代手機版的逐列 <details>）。
  await expect(shell.locator(".detail-col-center table.heatmap-table"))
    .toBeVisible();

  // 身分列：方向 tag（真實契約樣本 target_price > spot，衍生看漲）與
  // 編輯入口都在頂部工具列，不是摘要卡那份「方向」Stat 的重複。
  const header = page.locator("header.toolbar");
  await expect(header.getByText("看漲")).toBeVisible();
  await expect(header.getByRole("button", { name: "編輯" })).toBeVisible();
  // `/code-review` Spec 軸跟進（OG-06）＋ SW-05（#337）收成跟手機版
  // `MobileHero` 同一組四格：身分列票面明文要求的現價／目標價（含所需
  // 漲跌幅）／目標年月／資料時間／資料來源都要在這一列，不能只留在
  // 下方的劇本摘要卡（真實契約樣本：spot 100、target_price 130、
  // days_to_anchor 45），SW-05 起額外要求冠軍報酬大字＋family 副標
  // （契約樣本冠軍：Bull Call Spread／300.0%／family Vertical Spread）。
  await expect(header.getByText(/目標 \$130\.00 · 2026-09/)).toBeVisible();
  await expect(header.getByText("300.0%")).toBeVisible();
  await expect(header.getByText(/劇本報酬 · Vertical Spread/)).toBeVisible();
  await expect(header.getByText(/現價 \$100\.00/)).toBeVisible();
  await expect(header.getByText(/還需 \+30\.0%/)).toBeVisible();
  await expect(header.getByText("距目標 45 天")).toBeVisible();
  await expect(header.getByText(/test/)).toBeVisible();
});

/* ---------- OG-08（#326）：右欄 Historical IV 面板版位 ---------- */

test("OG-08（#326）：桌面單腿詳細頁，角色 ≥ Super User 且已解鎖時，右欄" +
     "整個是 Historical IV 面板（跟 artifact「Desktop TSLA Long Call＋" +
     "Historical IV」板一致的版位），不再是進場／Payoff／Greeks／報告那組" +
     "候選面板 tab；左欄排名表／中央 Heatmap 不受影響", async ({ page }) => {
  await routeTwoScenarios(page, sampleLongCall);
  await page.route("**/api/auth/status",
    (route) => route.fulfill({ json: { role: "superuser" } }));
  await page.route("**/api/settings", (route) =>
    route.fulfill({ json: { historical_iv_enabled: true } }));
  await page.route("**/api/scenarios/*/iv-history*", (route) =>
    route.fulfill({ json: fullIvResponse() }));

  await page.goto("/#/s/s1");

  const shell = page.locator(".detail-shell");
  const rightPanel = shell.locator(".detail-col-right");
  await expect(rightPanel.locator(".iv-history")).toBeVisible();
  await expect(rightPanel.getByRole("tab", { name: "進場" })).toHaveCount(0);
  await expect(rightPanel.getByRole("tab", { name: "Payoff" })).toHaveCount(0);
  await expect(rightPanel.getByRole("tab", { name: "Greeks" })).toHaveCount(0);

  // 左欄／中央欄是既有 OG-06 版面，不受右欄換皮影響——`rowA.strategies`
  // 沿用泛用的 `sampleRow`（既有跨測試共用假體，不是 Long Call 專屬），
  // 跟 `sampleLongCall` 這份 `latest_result` 的 family 對不上是既有的
  // fixture 落差（其餘既有測試也用同一組組合，只是從沒斷言過左欄内容），
  // 不是本票要修的東西；這裡只確認左／中欄容器仍在、劇本主圖標題仍照舊
  // 渲染，不對排名列內容做斷言。
  await expect(shell.locator(".detail-col-left")).toBeVisible();
  await expect(shell.locator(".detail-col-center").getByText("劇本主圖"))
    .toBeVisible();
});

test("OG-08（#326）：同一個單腿劇本，Normal User 看不到 Historical IV，" +
     "右欄仍是既有候選面板（進場 tab 預設可見）——換皮只影響 Super User" +
     "以上才看得到的那個分支", async ({ page }) => {
  await routeTwoScenarios(page, sampleLongCall);
  await page.route("**/api/auth/status",
    (route) => route.fulfill({ json: { role: "normal" } }));
  await page.route("**/api/settings", (route) =>
    route.fulfill({ json: { historical_iv_enabled: true } }));
  const ivCalls: string[] = [];
  await page.route("**/api/scenarios/*/iv-history*", (route) => {
    ivCalls.push(route.request().url());
    return route.fulfill({ json: fullIvResponse() });
  });

  await page.goto("/#/s/s1");

  const rightPanel = page.locator(".detail-shell").locator(".detail-col-right");
  await expect(rightPanel.getByRole("tab", { name: "進場" })).toHaveAttribute(
    "aria-selected", "true");
  await expect(rightPanel.locator(".iv-history")).toHaveCount(0);
  expect(ivCalls).toEqual([]);
});

/* ---------- T16（#232，Initial V2）：Butterfly 前端呈現，桌面 viewport ---------- */

const butterflyKeyDesktop = sampleCallFly.results[0].candidates[0];
const butterflyCandDesktop = sampleCallFly.candidate_pool[butterflyKeyDesktop];

const rowCallFlyDesktop = {
  ...sampleRow,
  id: "s1", symbol: "XYZ",
  target_price: sampleCallFly.params.target_price,
  target_month: sampleCallFly.params.target_month,
  strategies: ["butterfly"],
  family_eligibility: {
    "single-leg": { family: "single-leg", eligible: false,
                   reason: "這個策略家族目前還沒有任何已啟用的具體結構。" },
    "vertical-spread": { family: "vertical-spread", eligible: false,
                         reason: "這個策略家族目前還沒有任何已啟用的具體結構。" },
    "butterfly": { family: "butterfly", eligible: true, reason: null },
  },
  representative_candidate: {
    baseline_return: butterflyCandDesktop.baseline_return,
    expiry: butterflyCandDesktop.legs[0].expiry,
    legs: butterflyCandDesktop.legs.map((l: any) =>
      ({ option_type: l.option_type, side: l.side, strike: l.strike,
        quantity: l.quantity })),
    strategy: "call-fly",
  },
};

async function routeButterflyDetailDesktop(page: import("@playwright/test").Page) {
  await page.route("**/api/scenarios", (route) =>
    route.fulfill({ json: [rowCallFlyDesktop] }));
  await page.route("**/api/scenarios/s1", (route) =>
    route.fulfill({ json: { ...rowCallFlyDesktop, latest_result: sampleCallFly } }));
  await page.route("**/api/scenarios/refresh-run", (route) =>
    route.fulfill({ json: {
      results: [{ scenario_id: "s1", ok: true, row: rowCallFlyDesktop }], remaining: [],
    } }));
  await page.route("**/api/scenarios/s1/refresh", (route) =>
    route.fulfill({ json: rowCallFlyDesktop }));
  const ivCalls: string[] = [];
  // 明確解鎖——證明的是「三腿候選結構上不支援」，不是「反正沒設定所以
  // 看不到」那種偽陽性（跟 smoke.spec.ts 同一個理由）。角色也明確解鎖
  // 到 Super User，避免對未攔截的路由發出真實網路請求（AUTH-06／#313）。
  await page.route("**/api/auth/status",
    (route) => route.fulfill({ json: { role: "superuser" } }));
  await page.route("**/api/settings", (route) =>
    route.fulfill({ json: { historical_iv_enabled: true } }));
  await page.route("**/api/scenarios/*/iv-history*", (route) => {
    ivCalls.push(route.request().url());
    return route.fulfill({ json: { candidate_key: butterflyKeyDesktop } });
  });
  return ivCalls;
}

test("T16（#232）：桌面版 Butterfly 三隻腿完整顯示、兩個損益兩平點、" +
     "展開零額外請求、不出現「IV 相對位置」——與手機版同一套邏輯", async ({ page }) => {
  const requestUrls: string[] = [];
  page.on("request", (req) => requestUrls.push(req.url()));
  const ivCalls = await routeButterflyDetailDesktop(page);
  await page.goto("/#/s/s1");

  const detail = page.locator(".detail-page");
  await expect(detail.getByText("買 100 / 賣 2×106 / 買 115").first()).toBeVisible();

  // OG-07（#325）：`AnalysisReport` 搬進底部「分析報告」tab，先切分頁
  // 才看得到它自己的 `<details>`（元件本身的收合行為沒變，只是掛載
  // 位置跟可見度多了一層 tab 閘門）。
  await detail.getByRole("tab", { name: "分析報告" }).click();
  await detail.getByText("📄 分析報告").click();
  const breakevenRow = detail.getByText("Breakeven", { exact: true }).locator("xpath=..");
  await expect(breakevenRow).toContainText(
    `$${butterflyCandDesktop.breakeven_points[0].toFixed(2)}`);
  await expect(breakevenRow).toContainText(
    `$${butterflyCandDesktop.breakeven_points[1].toFixed(2)}`);
  const regionRow = detail.getByText("獲利區間", { exact: true }).locator("xpath=..");
  await expect(regionRow).toContainText(
    `$${butterflyCandDesktop.profit_region[0].toFixed(2)}`);

  // OG-06（#321）：桌面版把「每一列各自展開自己的 Heatmap」換成中央
  // 常駐一張 Heatmap、跟著排名表目前選取的那一列（`DesktopDetail.tsx`）
  // ——不用像手機版 `<details>` 先展開才看得到，預設就已經顯示冠軍
  // 候選（這裡整個劇本只有一個 family、一組候選，冠軍＝排名表唯一
  // 一列）。Dev server（React StrictMode）會把初次掛載的 effect 重複
  // 觸發一次——`/api/settings` 等頁面載入本身就會發的請求可能還沒真的
  // 落定，等網路真的靜下來才歸零計數器（同 smoke.spec.ts 同一條測試的
  // 既有教訓），避免「切換排名列選取」這個動作本身有沒有多發請求的
  // 量測被頁面載入尾聲的既有請求汙染成偽陽性。
  await expect(detail.locator(".heatmap-panel table.heatmap-table")).toBeVisible();
  await page.waitForLoadState("networkidle");
  requestUrls.length = 0;
  await detail.locator(".detail-rank-row").first().click();
  expect(requestUrls).toEqual([]);

  await expect(detail.getByText("IV 相對位置")).toHaveCount(0);
  expect(ivCalls).toEqual([]);
});

test("V3.5（#483）：桌面版劇本庫列不畫冠軍策略與履約價，那些在詳細頁", async ({ page }) => {
  await routeButterflyDetailDesktop(page);
  await page.goto("/#/");

  const card = page.getByRole("link", { name: /XYZ/ });
  await expect(card).toBeVisible();
  await expect(card).not.toContainText("Butterfly");
  await expect(card).not.toContainText("115");
});

/* ---------- T17（#234，Initial V2）：持平劇本，桌面 viewport ---------- */

const FLAT_SKIP_MESSAGE_DESKTOP =
  "目前劇本方向為「持平」，因此未執行 Long Call、Long Put、Bull Call " +
  "Spread、Bear Put Spread。可改選 Call Butterfly、Put Butterfly。";
const FLAT_INELIGIBLE_REASON_DESKTOP =
  "目前劇本方向為「持平」，這個策略家族底下已啟用的策略都不適用這個方向。";

function flatSkippedResultDesktop(strategy: string) {
  return {
    strategy, status: "skipped_direction", message: FLAT_SKIP_MESSAGE_DESKTOP,
    n_qualified: 0, filter_report: null, filter_stages: [], quality_flags: [],
    pair_report: null, expiry_counts: [], expiry_top10: [], disclaimer_text: "",
  };
}

function flatMultiFamilyViewDesktop() {
  return {
    ...sampleCallFly,
    params: { ...sampleCallFly.params, target_price: sampleCallFly.meta.spot },
    results: [
      flatSkippedResultDesktop("long-call"), flatSkippedResultDesktop("long-put"),
      flatSkippedResultDesktop("bull-call-spread"),
      flatSkippedResultDesktop("bear-put-spread"),
      ...sampleCallFly.results,
    ],
    family_eligibility: {
      "single-leg": { family: "single-leg", eligible: false,
                     reason: FLAT_INELIGIBLE_REASON_DESKTOP },
      "vertical-spread": { family: "vertical-spread", eligible: false,
                          reason: FLAT_INELIGIBLE_REASON_DESKTOP },
      "butterfly": { family: "butterfly", eligible: true, reason: null },
    },
  };
}

test("T17（#234）：桌面版建立持平劇本（目標價＝現價）全程不被拒絕，" +
     "舊結果裡的 Butterfly 候選仍可讀；Call/Put 與 Vertical Spread 顯示不可選並說明原因",
   async ({ page }) => {
  const flatSpot = sampleCallFly.meta.spot;
  const flatView = flatMultiFamilyViewDesktop();
  const created = withReturns({
    ...sampleRow, id: "s1", symbol: "XYZ",
    target_price: flatSpot, target_month: "2026-10",
    strategies: ["single-leg", "vertical-spread", "butterfly"],
    latest_analyzed_at: null, best_return: null,
  });

  await page.route("**/api/scenarios", (route) =>
    route.request().method() === "POST"
      ? route.fulfill({ status: 201, json: created })
      : route.fulfill({ json: [] }));
  await page.route("**/api/scenarios/refresh-run", (route) =>
    route.fulfill({ json: {
      results: [{ scenario_id: "s1", ok: true, row: withReturns({
        ...created, latest_analyzed_at: "2026-10-16T21:30:00-04:00",
        best_return: butterflyCandDesktop.baseline_return,
      }) }],
      remaining: [],
    } }));
  await page.route("**/api/scenarios/s1", (route) =>
    route.fulfill({ json: { ...created, latest_result: flatView } }));

  await page.goto("/");
  await page.getByRole("button", { name: "＋ 建立劇本" }).click();
  await page.getByLabel("標的代號").fill("xyz");
  await page.getByLabel("目標價位").fill(String(flatSpot));
  await page.getByLabel("目標年月").click();
  await page.getByLabel("年份").fill("2026");
  await page.getByRole("button", { name: "10 月" }).click();
  await page.getByRole("checkbox", { name: "Call / Put" }).check();
  await page.getByRole("checkbox", { name: "Vertical Spread" }).check();
  // V3.1（#421）：建立表單已沒有 Butterfly；下面詳細頁回的是「舊資料」（建立當時的
  // 結果含 Butterfly 候選，歷史結果一律保留可讀）。
  await expect(page.getByRole("checkbox", { name: "Butterfly" })).toHaveCount(0);
  await page.getByRole("button", { name: "建立", exact: true }).click();

  // 桌面版建立後不自動選中——跟其他既有桌面建立流程一樣，點左側清單
  // 那張新卡片才會在右側工作區打開詳細頁。
  await page.getByRole("link", { name: /XYZ/ }).click();

  const detail = page.locator(".detail-page");
  await expect(detail.getByText(/劇本主圖/)).toBeVisible();
  await expect(detail.getByText("買 100 / 賣 2×106 / 買 115").first())
    .toBeVisible();

  const tabs = detail.getByRole("group", { name: "策略家族" });
  await expect(tabs.getByRole("button")).toHaveCount(3);
  await expect(tabs.getByRole("button", { name: "Butterfly" }))
    .toHaveAttribute("aria-pressed", "true");

  await tabs.getByRole("button", { name: "Call / Put" }).click();
  await expect(detail.getByText(/持平/)).toBeVisible();
  await tabs.getByRole("button", { name: "Vertical Spread" }).click();
  await expect(detail.getByText(/持平/)).toBeVisible();
  await expect(detail.getByRole("heading", { name: "候選策略" })).toHaveCount(0);
});

/* ---------- T18（#235，Initial V2）：最終回歸與驗收，桌面 viewport ---------- */

test("T18（#235）紅線 12：桌面版展開一般 Vertical Spread 候選（非 Butterfly）" +
     "看得到 Heatmap，且不觸發任何額外網路請求——與手機版 smoke.spec.ts 同一條" +
     "補件，證明零額外請求不是只在 Butterfly 這一個 family 上成立",
   async ({ page }) => {
  const requestUrls: string[] = [];
  page.on("request", (req) => requestUrls.push(req.url()));
  await routeTwoScenarios(page);
  await page.goto("/#/s/s1");

  const detail = page.locator(".detail-page");
  await expect(detail.getByText("劇本主圖")).toBeVisible();
  // OG-06（#321）：桌面版把「每一列各自展開自己的 Heatmap」換成中央
  // 常駐一張 Heatmap、跟著排名表目前選取的那一列（`DesktopDetail.tsx`）
  // ——預設就已經顯示，不用先「展開」；這裡改成驗證「切換排名表選取」
  // 這個新的桌面互動本身零額外請求，語意與手機版的「展開零請求」等價
  // （都是操作已經在記憶體裡的候選池，不重新抓取任何資料）。Dev
  // server（React StrictMode）會把初次掛載的 effect 重複觸發一次
  // ——`/api/settings` 等頁面載入本身就會發的請求可能還沒真的落定。
  // 等網路真的靜下來才歸零計數器，這樣量測才不會被頁面載入尾聲的既有
  // 請求汙染成偽陽性（同一份教訓，T16／#232 的桌面版 Butterfly 測試
  // 已示範過一次）。
  await expect(detail.locator(".heatmap-panel table.heatmap-table")).toBeVisible();
  await page.waitForLoadState("networkidle");

  requestUrls.length = 0;
  await detail.locator(".detail-rank-row").last().click();
  await expect(detail.locator(".heatmap-panel table.heatmap-table")).toBeVisible();
  expect(requestUrls).toEqual([]);
});

/* ---------- SW-10（#340）／PB-12（#302，Anonymous Public Beta）：首頁
   常駐頁尾＋隱私頁，桌面 viewport；Beta／cookie 說明已從首頁移入
   設定→免責聲明 ---------- */

test("桌面版：首頁不再常駐 Beta 說明，頁尾在整個 desktop-shell 之下，" +
     "隱私頁與設定→免責聲明皆可達（與手機版 smoke.spec.ts 同一條首次" +
     "進站流程，OG-02／#318 起側欄退場，改為單一全寬頁面）",
   async ({ page }) => {
  await page.route("**/api/scenarios", (route) =>
    route.fulfill({ json: [] }));
  await page.goto("/");

  // SW-10（#340）：首頁不再有這個常駐區塊——完整說法收進設定頁。
  await expect(page.locator(".beta-notice")).toHaveCount(0);

  const footer = page.locator("footer.site-footer");
  await expect(footer).toBeVisible();
  await expect(footer).toContainText("非投資建議");

  await footer.getByRole("link", { name: "隱私與資料政策" }).click();
  await expect(page).toHaveURL(/#\/privacy$/);
  for (const title of ["存了什麼", "留多久", "怎麼刪",
                        "清除瀏覽器資料的後果", "不是投資建議",
                        "Beta 狀態"]) {
    await expect(page.getByRole("heading", { name: title })).toBeVisible();
  }
  await expect(page.locator("footer.site-footer")).toBeVisible();

  await page.getByRole("link", { name: "設定頁" }).click();
  await expect(page).toHaveURL(/#\/settings$/);

  // CLAUDE-SETTINGS-ROLE-IA-001：Normal User 的桌面設定頁沒有 subnav，
  // 三塊內容直接單欄呈現，免責聲明不必切分頁就看得到。
  await expect(page.getByRole("tablist")).toHaveCount(0);
  const disclaimer = page.getByRole("region", { name: "免責聲明" });
  await expect(disclaimer).toContainText("Beta");
  await expect(disclaimer).toContainText("cookie");
  await expect(disclaimer).toContainText("非投資建議");
});

/* ---------- OG-12（#328）：1100px 斷點與中間寬度 ---------- */

test("OG-12（#328）：1100px 斷點兩側切換乾淨——寬度未達 1100px 是手機" +
     "底部導覽，達到 1100px 是桌面頂欄，兩者不會同時出現", async ({ page }) => {
  await routeTwoScenarios(page);
  // 斷點以下一格：跟 `useIsDesktop()`／`styles.css` 共用的
  // `(min-width: 1100px)` 媒體查詢字面一致，1099px 必須落在「未達」
  // 那一側。
  await page.setViewportSize({ width: 1099, height: 800 });
  await page.goto("/");

  await expect(page.locator(".mtabs")).toBeVisible();
  await expect(page.locator(".topbar")).toHaveCount(0);

  // `useIsDesktop()` 用 `matchMedia` 的 `change` 事件即時反應，不必
  // 重新整理頁面——這裡直接動態調整視窗，驗證的是同一份 React state
  // 真的會跟著斷點即時切換，不是只有整頁重新載入才生效。
  await page.setViewportSize({ width: 1100, height: 800 });
  await expect(page.locator(".topbar")).toBeVisible();
  await expect(page.locator(".mtabs")).toHaveCount(0);

  // 切回手機寬度，兩種 chrome 仍然乾淨互斥（不是單向轉換）。
  await page.setViewportSize({ width: 1099, height: 800 });
  await expect(page.locator(".mtabs")).toBeVisible();
  await expect(page.locator(".topbar")).toHaveCount(0);
});

test("SW-02（#332）：桌面頂欄在 1440px 是 68px 高、暖米色頂列，且整頁不" +
     "橫向捲動", async ({ page }) => {
  await routeTwoScenarios(page);
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto("/");
  await page.waitForSelector(".topbar");

  const box = await page.locator(".topbar").boundingBox();
  expect(box?.height).toBe(68);

  const hasHorizontalScroll = await page.evaluate(
    () => document.documentElement.scrollWidth > document.documentElement.clientWidth,
  );
  expect(hasHorizontalScroll).toBe(false);
});

test("OG-12（#328）：1100–1280px 中間寬度——劇本庫表格與詳細頁三欄外殼" +
     "都不溢出，整頁不橫向捲動", async ({ page }) => {
  await routeTwoScenarios(page, sampleLongCall);
  // 斷點剛過、比既有 Desktop 專案固定的 1280px 更窄的中間寬度——三欄
  // 外殼 `grid-template-columns: minmax(260px,.9fr) minmax(420px,1.6fr)
  // minmax(220px,.7fr)` 三個下限加兩道 12px gap 共 924px，在 1150px
  // 這個寬度下仍應該放得下，不必等到 1280px 那個既有 Desktop 專案
  // 固定寬度才驗得到。
  await page.setViewportSize({ width: 1150, height: 800 });

  await page.goto("/");
  await expect(page.locator(".topbar")).toBeVisible();
  const libraryOverflowX = await page.evaluate(
    () => document.documentElement.scrollWidth > window.innerWidth);
  expect(libraryOverflowX).toBe(false);
  await expect(page.locator(".lib-thead")).toBeVisible();

  await page.goto("/#/s/s1");
  const shell = page.locator(".detail-shell");
  await expect(shell.locator(".detail-col-left")).toBeVisible();
  await expect(shell.locator(".detail-col-center")).toBeVisible();
  await expect(shell.locator(".detail-col-right")).toBeVisible();
  const detailOverflowX = await page.evaluate(
    () => document.documentElement.scrollWidth > window.innerWidth);
  expect(detailOverflowX).toBe(false);
});

test("SW-05（#337）：桌面詳細頁三欄外殼在 1440px 無水平捲動，分頁切換可見",
   async ({ page }) => {
  await routeTwoScenarios(page);
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto("/#/s/s1");

  const shell = page.locator(".detail-shell");
  await expect(shell.locator(".detail-col-left")).toBeVisible();
  await expect(shell.locator(".detail-col-center")).toBeVisible();
  await expect(shell.locator(".detail-col-right")).toBeVisible();
  const detailOverflowX = await page.evaluate(
    () => document.documentElement.scrollWidth > window.innerWidth);
  expect(detailOverflowX).toBe(false);

  // AC「分頁切換可見」：底部四分頁切換後內容真的看得到（不是切了但
  // 還藏在 hidden 裡）。
  const bottomTabs = page.locator(".detail-bottom-tabs");
  await bottomTabs.getByRole("tab", { name: "候選策略" }).click();
  await expect(bottomTabs.getByRole("tab", { name: "候選策略" }))
    .toHaveAttribute("aria-selected", "true");
  // scope 到分頁本體（不是分頁按鈕列）——`CandidatePool.tsx` 的標題
  // 跟 tab 按鈕本身字面上同一句「候選策略」，避免撞出「找到多個」。
  await expect(bottomTabs.locator(".detail-bottom-tab-body")
    .getByText("候選策略")).toBeVisible();
});

test("SW-07（#336）：桌面設定頁／隱私頁在 1440px 無水平捲動", async ({ page }) => {
  await routeSettings(page);
  await page.setViewportSize({ width: 1440, height: 900 });

  await page.goto("/#/settings");
  await expect(page.getByRole("heading", { name: "設定" })).toBeVisible();
  const settingsOverflowX = await page.evaluate(
    () => document.documentElement.scrollWidth > window.innerWidth);
  expect(settingsOverflowX).toBe(false);

  await page.goto("/#/privacy");
  await expect(page.getByRole("heading", { name: "隱私與資料政策" })).toBeVisible();
  const privacyOverflowX = await page.evaluate(
    () => document.documentElement.scrollWidth > window.innerWidth);
  expect(privacyOverflowX).toBe(false);
});

/* ---------- SW-09（#339）：四寬度 responsive 缺口補齊——垃圾桶之前
   從未在任何寬度測過水平捲動，設定／隱私也只測過 1440px 一個桌面
   寬度，這裡補齊 1100px 斷點／1100–1280px 中間寬度兩格。 ---------- */

test("SW-09（#339）：桌面垃圾桶在 1100px／1150px／1440px 三個寬度下皆無" +
     "水平捲動", async ({ page }) => {
  const trashed = Array.from({ length: 6 }, (_, i) => libraryRow({
    id: `s${i}`, symbol: `SYM${i}`, target_month: "2028-05",
    archived_at: "2026-08-05T00:00:00+00:00" }));
  await page.route("**/api/scenarios", (route) => route.fulfill({ json: [] }));
  await page.route("**/api/scenarios?include_archived=true", (route) =>
    route.fulfill({ json: trashed }));

  for (const width of [1100, 1150, 1440]) {
    await page.setViewportSize({ width, height: 900 });
    await page.goto("/#/trash");
    await expect(page.getByRole("heading", { name: "垃圾桶" })).toBeVisible();
    await expect(page.getByText("SYM0")).toBeVisible();
    const overflowX = await page.evaluate(
      () => document.documentElement.scrollWidth > window.innerWidth);
    expect(overflowX).toBe(false);
  }
});

test("SW-09（#339）：桌面設定頁／隱私頁在 1100px 斷點與 1100–1280px 中間" +
     "寬度也無水平捲動（1440px 已由 SW-07 既有測試覆蓋）", async ({ page }) => {
  await routeSettings(page);

  for (const width of [1100, 1150]) {
    await page.setViewportSize({ width, height: 900 });

    await page.goto("/#/settings");
    await expect(page.getByRole("heading", { name: "設定" })).toBeVisible();
    const settingsOverflowX = await page.evaluate(
      () => document.documentElement.scrollWidth > window.innerWidth);
    expect(settingsOverflowX).toBe(false);

    await page.goto("/#/privacy");
    await expect(page.getByRole("heading", { name: "隱私與資料政策" })).toBeVisible();
    const privacyOverflowX = await page.evaluate(
      () => document.documentElement.scrollWidth > window.innerWidth);
    expect(privacyOverflowX).toBe(false);
  }
});

test("V3.1-T0（#430）：編輯劇本儲存後不發任何刷新請求，列標成「參數已修改，待重新分析」、" +
     "舊 headline 不再當目前結果（桌面版）", async ({ page }) => {
  let current: any = withReturns({ ...libraryRow({ id: "s1", symbol: "TLT" }),
                       strategies: ["vertical-spread"], best_return: 1.5,
                       analysis_state: "current" });
  const refreshCalls: string[] = [];
  await page.route("**/api/scenarios", (route) => route.fulfill({ json: [current] }));
  await page.route("**/api/scenarios/s1", (route) => {
    if (route.request().method() === "PATCH") {
      // 後端只存設定：結果保留，但標成 stale_params、headline 清空。
      current = withReturns({ ...current, ...route.request().postDataJSON(), best_return: null,
                  representative_candidate: null, analysis_state: "stale_params",
                  previous_result: { best_return: 1.5, representative_candidate: null,
                                     inputs: null } });
    }
    return route.fulfill({ json: current });
  });
  await page.route(/\/api\/scenarios\/(s1\/refresh|refresh-run)/, (route) => {
    refreshCalls.push(route.request().url());
    return route.fulfill({ json: { results: [], remaining: [] } });
  });
  await page.goto("/");

  await page.getByRole("button", { name: /編輯 TLT/ }).click();
  await page.getByLabel("目標價位").fill("140");
  await page.getByRole("button", { name: "儲存變更" }).click();

  await expect(page.getByText("編輯劇本")).toHaveCount(0);
  await expect(page.getByText("待重算")).toBeVisible();
  await expect(page.getByText("150.0%")).toHaveCount(0);       // 舊 headline 不當目前結果
  await page.waitForTimeout(500);
  expect(refreshCalls).toEqual([]);                            // 0 次刷新請求
});
