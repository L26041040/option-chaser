import { expect, test, type Page } from "@playwright/test";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

// Playwright 的 ESM 載入器要求 JSON import attribute；直接讀檔避免版本差異。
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

/** T16（#232，Initial V2）：Butterfly 契約樣本（T15／#230 產出）——真實
 *  broken-wing 候選（買 100／賣 2×106／買 115，兩個損益兩平點、獲利
 *  區間，`max_loss_per_contract` 超過 `capital_per_contract`），不是
 *  手造合成資料。 */
/** 單腿（Long Call）契約樣本——2026-09-09 Owner 裁示後「IV 相對位置」
 *  只服務單腿候選，Historical IV 這組 e2e 因此改用它當詳細頁的
 *  `latest_result`（原本用的 `analysis_sample.json` 是兩腿 Vertical
 *  Spread，那個 champion 現在結構上不會渲染這塊）。 */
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

type SampleCandidate = {
  candidate_key: string;
  baseline_return: number;
  natural_cost: number;
  // T11（#229，Initial V2）：`side` 補進型別——`multiFamilyView()` 要靠
  // 它找出買腿，補上這個欄位就不必再對 `champ` 打 `as any` 繞過型別。
  legs: { strike: number; ask: number; bid: number; side: string }[];
};

const view = sample as unknown as {
  meta: { spot: number; source: string; target_move: number };
  params: { target_price: number; target_month: string };
  baseline_expiry: string;
  // T09（#191）：完整候選內容集中在這裡，`expiry_top10` 等容器只留
  // `candidate_key`／`candidate_keys` 引用。
  candidate_pool: Record<string, SampleCandidate>;
  results: {
    status: string;
    expiry_top10?: {
      expiry: string;
      candidate_keys: string[];
    }[];
  }[];
};

/** 依 key 查回完整候選內容——e2e 手造 fixture 走跟正式程式碼一樣的
 *  查表路徑，不直接內嵌完整候選字典。 */
function candOf(v: typeof view, key: string): SampleCandidate {
  return v.candidate_pool[key];
}

test.beforeEach(async ({ page }) => {
  // V3 起開站就打劇本清單。E2E 沒有後端，預設回空清單；需要劇本的
  // 測試自己覆寫這條路由。
  await page.route("**/api/scenarios", (route) => route.fulfill({ json: [] }));
  // 開站與頂部刷新鈕打的是批次端點（Refresh Run，T08／#196）——預設
  // 給一個空成功回應（不改動任何劇本），不必為了不讓開站那輪報錯，
  // 每條測試都各自覆寫一次。真的要驗證刷新結果的測試（例如整輪刷新／
  // Continuation）會在自己的測試本體裡覆寫這條路由（Playwright 後
  // 註冊的路由優先），拿到有意義的回應。
  await page.route("**/api/scenarios/refresh-run", (route) =>
    route.fulfill({ json: { results: [], remaining: [] } }));
  // SW-04（#333）：手機首頁新增的 `MobileStatsStrip` 掛載即打這條——
  // 同上一條的既有理由，先給一個安全的預設回應，不必讓每一條原本不
  // 關心這個 stat 條的既有測試都各自覆寫一次；真的要驗證用量數字的
  // 測試（`MobileStatsStrip.test.tsx` 走 Vitest 元件層）自己會覆寫。
  await page.route("**/api/me/usage-summary", (route) =>
    route.fulfill({ json: {
      active_scenarios: 0, max_active_scenarios: 10, quota_exempt: false,
      last_activity_at: null,
      best_return: null, best_return_symbol: null,
      best_return_strategy: null, best_return_target_month: null,
    } }));
});

/** 劇本清單列：形狀取自前後端共用的契約樣本，只覆寫測試在意的欄位。 */
function libraryRow(overrides: Record<string, unknown> = {}) {
  return {
    ...sampleRow,
    id: "s1", symbol: "XYZ",
    target_price: view.params.target_price,
    target_month: view.params.target_month,
    latest_analyzed_at: "2026-08-04T09:30:00+00:00", best_return: 5.67,
    target_anchor: "2026-09-18", days_to_anchor: 45,
    ...overrides,
  };
}

/** V8（#56）：原始資料查看區的假回應——不必跟 `sample` 的候選欄位對齊，
 *  只要形狀正確（`store.raw_snapshot_json` 的既有結構）即可渲染。 */
const RAW_DATA = {
  meta: { symbol: "XYZ", spot: view.meta.spot, fetched_at: "2026-08-04T09:30:00-04:00",
         source: "cboe", contract_count: 1 },
  contracts: [{ contract_symbol: "XYZ261016C00110000", option_type: "call",
               strike: 110.0, expiry: "2026-10-16", bid: 3.0, ask: 3.25,
               last: 3.1, volume: 152, open_interest: 830,
               implied_volatility: 0.38 }],
};

/** 詳細頁測試共用的路由：清單、單一劇本、刷新、原始資料。SW-12（#342）：
 *  原本這裡還有 Spread 淨成本走勢的 `/history*` 路由與假歷史 fixture，
 *  隨該功能整個退休一併移除——前端已不再打這個端點。 */
async function routeLibrary(page: import("@playwright/test").Page, row: unknown,
                            detailView: unknown = sample) {
  await page.route("**/api/scenarios", (route) => route.fulfill({ json: [row] }));
  await page.route("**/api/scenarios/s1", (route) =>
    route.fulfill({ json: { ...(row as object), latest_result: detailView } }));
  // 開站與頂部刷新鈕打的是批次端點（Refresh Run，T08／#196）——
  // `"/refresh-run"` 不會被下面那條 `**/api/scenarios/*/refresh`
  // 比對到（Playwright 的 `*` 只吃一個路徑區段，`refresh-run` 沒有
  // `/refresh` 這個子路徑），得另外給一條路由，否則開站那輪會撲空。
  await page.route("**/api/scenarios/refresh-run", (route) =>
    route.fulfill({ json: {
      results: [{ scenario_id: (row as { id: string }).id, ok: true, row }],
      remaining: [],
    } }));
  // 卡片重試／詳細頁手動刷新走的是單一劇本端點，維持原樣。
  await page.route("**/api/scenarios/*/refresh", (route) =>
    route.fulfill({ json: row }));
  await page.route("**/api/scenarios/*/raw-data", (route) =>
    route.fulfill({ json: RAW_DATA }));
}


/** 維護票 #416：開站只讀、不刷新。測「整輪刷新」行為的案例改成進頁後由
 *  真人按頂部「重新整理」觸發（唯一保留的「刷新全部」來源）。 */
async function gotoThenRefreshAll(page: Page, url = "/") {
  await page.goto(url);
  const button = page.getByRole("button", { name: "重新整理" });
  await expect(button).toBeEnabled();
  await button.click();
}

test("清單 → 詳細頁：頭條 Hero 卡、進場面板、主圖、候選策略（MVP V3／#103" +
     "資訊階層重整；SW-10／#340 起 `ScenarioContext`／`Summary` 兩張卡" +
     "整段刪除，由頭條 Hero 卡承接兩者僅有的獨有欄位）",
   async ({ page }) => {
  const row = libraryRow();
  await routeLibrary(page, row);

  await page.goto("/");
  await page.getByRole("link", { name: /XYZ/ }).click();

  // 頭條 Hero 卡：現價與目標（含所需漲幅）、劇本報酬、資料來源——最後
  // 這行就是雲端對 Cboe 可達性的驗證方式。SW-10 起這是頁面上顯示這些
  // 數字的唯一位置，不必再刻意縮小範圍避免跟其他卡片撞出「找到多個」
  // 的假失敗。
  const hero = page.getByRole("region", { name: "劇本頭條" });
  await expect(hero.getByText(`$${view.meta.spot.toFixed(2)}`)).toBeVisible();
  await expect(hero.getByText("+30.0%", { exact: false })).toBeVisible();
  await expect(hero.getByText(view.meta.source, { exact: true })).toBeVisible();

  const topKey = view.results.find((r) => r.status === "ok" && r.expiry_top10)!
    .expiry_top10!.find((g) => g.expiry === view.baseline_expiry)!.candidate_keys[0];
  const top = candOf(view, topKey);
  const [buy, sell] = top.legs;
  await expect(hero).toContainText(`${(top.baseline_return * 100).toFixed(1)}%`);

  // 進場面板：逐腿最差成交價＋淨成本。SW-10 起「買腿 Ask」／「賣腿
  // Bid」這兩句 `Summary` 專屬標籤已經不存在——沿用既有 `EntryPanel`
  // 逐腿列格式（履約價本身當列標籤），跟到期日排名表每一列同一口徑。
  const entryPanel = page.locator("section")
    .filter({ hasText: "進場 · 以最差成交價計算" }).first();
  await expect(entryPanel).toContainText(`買 ${buy.strike}`);
  await expect(entryPanel).toContainText(`賣 ${sell.strike}`);
  await expect(entryPanel).toContainText("淨成本 / 股");
  await expect(entryPanel).toContainText(`$${top.natural_cost.toFixed(2)}`);
  // 真的整段刪除——`劇本設定`／`劇本摘要` 兩張獨立卡片，以及更早
  // 一版就已經合併掉的「基準候選」／「進場成本」兩個標題，都不存在了。
  await expect(page.getByRole("region", { name: "劇本設定" })).toHaveCount(0);
  await expect(page.getByRole("region", { name: "劇本摘要" })).toHaveCount(0);
  await expect(page.getByRole("heading", { name: "基準候選" })).toHaveCount(0);
  await expect(page.getByRole("heading", { name: "進場成本" })).toHaveCount(0);

  // 主圖：只剩 Heatmap 本身——候選身分與報酬已搬到頭條 Hero 卡。
  // V6 起頁面上有很多張 Heatmap（到期日結構裡每個候選收合著一張），
  // 所以主圖的斷言鎖定主圖那一區。
  const mainChart = page.locator("section").filter({ hasText: "劇本主圖" }).first();
  await expect(mainChart.locator("table.heatmap-table")).toBeVisible();
  // 「現價」在摘要與 Heatmap 錨點列各有一個，這裡要驗的是圖上那個。
  // `exact` 是必要的：QA-FIX-1 之後表頭多了一欄「vs 現價」，非精確
  // 比對會同時命中欄標題與錨點標籤。
  await expect(mainChart.locator("table.heatmap-table")
    .getByText("現價", { exact: true })).toBeVisible();

  // 舊「Long Call 追平價格」獨立卡片已依 spec 決策 E 移除（#103）。
  await expect(page.getByText(/Long Call 追平價格/)).toHaveCount(0);
  await expect(page.getByText(/即勝過此 Spread/)).toHaveCount(0);

  // 候選池診斷跟著搬進詳細頁（FB4-01／#60）
  await expect(page.getByText("候選策略")).toBeVisible();
  await expect(page.getByRole("status")).toContainText("參考價值有限");

  // FB5-04（#65，spec #61）：C 類品質標示——契約樣本本身帶著一筆「買賣
  // 價差偏大」，整條流程（後端契約 → API → 詳細頁）走一次就看得到。
  // 鎖定候選池那張卡以求穩定，不依賴全頁只有一個元素帶這段文字。
  const candidatePool = page.locator(".card").filter({ hasText: "候選策略" }).first();
  await expect(candidatePool.getByText("品質標示（不影響入選）")).toBeVisible();
  await expect(candidatePool.getByText("買賣價差偏大")).toBeVisible();

  // 返回劇本庫
  await page.getByRole("link", { name: "‹ 劇本庫" }).click();
  await expect(page.getByRole("heading", { name: "劇本庫" })).toBeVisible();
});

test("SW-10（#340，Owner 真機驗收）：手機頭條 Hero 卡呈現使用者原本建立" +
     "的劇本 context（標的／目標價／目標年月／方向／啟用的策略）——" +
     "`ScenarioContext`（劇本設定卡）／`Summary`（劇本摘要卡）已整段" +
     "刪除（OPTION-CHASER-CLOSEOUT-001 原始 AC 的「排在前面」訴求，隨" +
     "兩張卡本身一起被『同一張卡、不再重複』取代）", async ({ page }) => {
  const row = libraryRow({ strategies: ["vertical-spread"] });
  await routeLibrary(page, row);

  await page.goto("/#/s/s1");

  const hero = page.getByRole("region", { name: "劇本頭條" });
  await expect(hero).toContainText("XYZ");
  await expect(hero.getByText(new RegExp(
    `目標 \\$${view.params.target_price.toFixed(2)} · ${view.params.target_month}`)))
    .toBeVisible();
  // 契約樣本 target 高於 spot，方向為看漲。
  await expect(hero).toContainText("看漲");
  await expect(hero).toContainText("啟用的策略類型：Vertical Spread");

  await expect(page.getByRole("region", { name: "劇本設定" })).toHaveCount(0);
  await expect(page.getByRole("region", { name: "劇本摘要" })).toHaveCount(0);
});

test("進階區：分析報告與原始資料展開才載入（V8／#56，MVP V3／#105 四區塊）",
   async ({ page }) => {
  await routeLibrary(page, libraryRow());
  await page.goto("/#/s/s1");

  // 分析報告：預設收合，展開才看得到內容（不需要額外打 API，資料已在
  // 詳細頁的 view 裡）。四區塊固定：Risk / Payoff → Position
  // Sensitivity → Execution → Model & Assumptions（本身也預設收合）。
  const report = page.locator(".card").filter({ hasText: "📄 分析報告" }).first();
  await expect(report.getByText("Risk / Payoff")).not.toBeVisible();
  await report.getByText("📄 分析報告").click();
  await expect(report.getByText("Risk / Payoff")).toBeVisible();
  await expect(report.getByText("Position Sensitivity")).toBeVisible();
  // 精確比對區塊標題本身（T04／#220 起 friction 已退場，不再有
  // 「Execution Friction」列標籤這個子字串疑慮，但精確比對仍是好習慣）。
  await expect(report.getByText("Execution", { exact: true })).toBeVisible();
  await expect(report.getByText("Model & Assumptions")).toBeVisible();
  // Model & Assumptions 是巢狀收合區，外層展開不代表它也展開。
  await expect(report.getByText("Rate used")).not.toBeVisible();
  await report.getByText("Model & Assumptions").click();
  // MVP V3（#112，決策 H）：利率四項——實際數值，不是只說「用了曲線」。
  await expect(report.getByText("Rate used")).toBeVisible();
  await expect(report.getByText("Tenor")).toBeVisible();
  // `exact` 是必要的：同一區塊裡還有「Dividend source」，非精確比對會
  // 同時命中兩個元素而觸發 strict mode violation。
  await expect(report.getByText("Source", { exact: true })).toBeVisible();
  await expect(report.getByText("Curve date")).toBeVisible();
  // 免責聲明獨立、不折疊——展開整個進階區就看得到，不必再點一層。
  await expect(report.getByText(/選擇權交易涉及重大風險/)).toBeVisible();

  // 原始資料：展開才打 `/raw-data`，二層收合（MVP V3／#107 決策 J）——
  // 第一層只有摘要＋CSV 連結，逐筆合約表格要再展開第二層才看得到。
  const rawData = page.locator(".card")
    .filter({ hasText: "原始資料（當次快照）" }).first();
  await rawData.getByText("原始資料（當次快照）").click();
  await expect(rawData.getByText("cboe")).toBeVisible();
  await expect(rawData.getByText("1 筆")).toBeVisible();
  await expect(rawData.getByText("XYZ261016C00110000")).not.toBeVisible();
  const downloadLink = rawData.getByRole("link", { name: "下載 CSV" });
  // #69：網址帶著這次分析的時間戳當快取破壞參數，換一輪分析換一個
  // URL，瀏覽器快取不會拿舊 CSV 原樣吐回來。
  await expect(downloadLink).toHaveAttribute(
    "href", `/api/scenarios/s1/raw-data.csv?t=${
      encodeURIComponent("2026-08-04T09:30:00+00:00")}`);
  await expect(downloadLink).toHaveAttribute("download", "");

  await rawData.getByText("查看逐筆合約資料").click();
  await expect(rawData.getByText("XYZ261016C00110000")).toBeVisible();
});

test("到期日結構：切換到期日 → 就地展開候選（V6／#54）", async ({ page }) => {
  await routeLibrary(page, libraryRow());
  await page.goto("/#/s/s1");

  const chips = page.locator(".chip-strip button");
  await expect(chips).toHaveCount(view.results[0].expiry_top10!.length);

  // 預設選中 baseline 期，按鈕上帶著該期最高收益
  await expect(page.getByRole("button", { pressed: true }))
    .toContainText(view.baseline_expiry);

  // 切到另一期：清單換成那一期的候選
  const other = view.results[0].expiry_top10!
    .find((g) => g.expiry !== view.baseline_expiry)!;
  await page.getByRole("button", { name: new RegExp(other.expiry) }).click();
  await expect(page.getByRole("button", { pressed: true })).toContainText(other.expiry);

  // SW-10（#340）起劇本主圖排在候選列表之前（見同檔案「手機詳細頁
  // 整頁順序」測試），主圖內部的 `PriceLadder` 也是 `<li>` 結構——
  // 全頁 `getByRole("listitem").first()` 現在會先撈到那裡，改用
  // `.candidate-list` scope 回真正要驗的候選列表本身。
  const row = page.locator(".candidate-list").getByRole("listitem").first();
  // 三個價格在收合狀態就看得到
  await expect(row).toContainText("淨成本");
  await expect(row).toContainText("買 $");
  await expect(row).toContainText("賣 $");

  // 就地展開該候選的 Heatmap：主圖不受影響、頁面不跳動
  const mainChart = page.locator("section").filter({ hasText: "劇本主圖" }).first();
  const before = await mainChart.locator("table").innerText();

  // 先把那一列捲進視野內再量。少了這一步，Playwright 點擊前的自動捲動
  // 本身就會改變 scrollY，量到的兩個值必然相等——那條斷言就永遠是綠的。
  await row.locator("summary").scrollIntoViewIfNeeded();
  const scrollBefore = await page.evaluate(() => window.scrollY);
  expect(scrollBefore).toBeGreaterThan(0);

  await expect(row.locator("table")).toBeHidden();
  await row.locator("summary").click();
  await expect(row.locator("table")).toBeVisible();

  expect(await mainChart.locator("table").innerText()).toBe(before);
  expect(await page.evaluate(() => window.scrollY)).toBe(scrollBefore);
});

test("到期日按鈕真的橫向並排可滑動，不是換行成好幾列（V6／#54）", async ({ page }) => {
  // 契約樣本只有三期，在手機寬度下塞得下——塞得下就證明不了「可滑動」。
  // 這裡把分組複製成十二期，逼出真正的橫向捲動。
  const group = sample.results[0].expiry_top10[0];
  const many = Array.from({ length: 12 }, (_, i) => ({
    ...group,
    expiry: `2027-${String(i + 1).padStart(2, "0")}-15`,
  }));
  const wide = {
    ...sample,
    baseline_expiry: many[0].expiry,
    results: [{ ...sample.results[0], expiry_top10: many,
                expiry_counts: many.map((g) => [g.expiry, 25]) }],
  };
  const row = libraryRow();
  await page.route("**/api/scenarios", (route) => route.fulfill({ json: [row] }));
  await page.route("**/api/scenarios/s1", (route) =>
    route.fulfill({ json: { ...row, latest_result: wide } }));

  await page.goto("/#/s/s1");
  await expect(page.getByRole("button", { pressed: true })).toBeVisible();

  const strip = page.locator(".chip-strip");
  const box = await strip.evaluate((el) => ({
    scrollWidth: el.scrollWidth, clientWidth: el.clientWidth,
    height: el.getBoundingClientRect().height,
    chip: (el.firstElementChild as HTMLElement).getBoundingClientRect().height,
  }));
  // 內容比容器寬＝真的要捲；而且整條的高度就是一顆按鈕的高度＝沒有換行
  expect(box.scrollWidth).toBeGreaterThan(box.clientWidth);
  expect(box.height).toBeLessThan(box.chip * 1.6);
  // 頁面本身仍然不橫向捲動
  expect(await page.evaluate(
    () => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
});

test("詳細頁的 Heatmap 可橫向滑動（手機塞不下七欄）", async ({ page }) => {
  await routeLibrary(page, libraryRow());

  await page.goto("/#/s/s1");
  const mainChart = page.locator("section").filter({ hasText: "劇本主圖" }).first();
  await expect(mainChart.locator("table.heatmap-table")).toBeVisible();

  // 內容真的比容器寬（否則「可捲動」是空話），而且頁面本身沒有橫向捲動
  const box = await mainChart.locator(".heatmap-scroll").evaluate((el) => ({
    scrollWidth: el.scrollWidth, clientWidth: el.clientWidth,
  }));
  expect(box.scrollWidth).toBeGreaterThan(box.clientWidth);
  expect(await page.evaluate(
    () => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);

  // QA-FIX-1 sticky 兩端：手機視窗一定捲得動（上面剛驗過），捲到最右
  // 之後左側價格與最右 ±% 都必須還在可視範圍內。
  await mainChart.locator(".heatmap-scroll")
    .evaluate((el) => { el.scrollLeft = el.scrollWidth; });
  const viewport = (await mainChart.locator(".heatmap-scroll").boundingBox())!;
  const firstRow = mainChart.locator("table.heatmap-table tbody tr").first();
  const priceBox = (await firstRow.locator("th.heatmap-price").boundingBox())!;
  const moveBox = (await firstRow.locator("td.heatmap-move-pct").boundingBox())!;
  expect(priceBox.x).toBeGreaterThanOrEqual(viewport.x - 1);
  expect(moveBox.x + moveBox.width)
    .toBeLessThanOrEqual(viewport.x + viewport.width + 1);
});

test("Heatmap 價格列右側 ±% 標註：手機 viewport 不需額外互動就看得到" +
     "（短格式，決策 M／#109）", async ({ page }) => {
  await routeLibrary(page, libraryRow());

  await page.goto("/#/s/s1");
  const mainChart = page.locator("section").filter({ hasText: "劇本主圖" }).first();
  const table = mainChart.locator("table.heatmap-table");
  await expect(table).toBeVisible();

  // 不點、不長按——AC 明文手機 viewport 下這個資訊「不需額外互動」
  // 就看得到；手機優先預設顯示短格式（CSS 媒體查詢切換，見
  // `styles.css` 的 `.heatmap-move-pct-short`），數字取自契約樣本
  // baseline 候選的 `matrix.prices`（spot=100、target=130 → +30%）。
  // 完整／短格式兩個 span 都在 DOM 裡（CSS 切換顯示），所以斷言要指名
  // 看得見的那一個——對整個 `<td>` 下 toHaveText 會拿到兩者相連的
  // textContent。
  const moveCellOf = (tag: string) =>
    table.locator("tr").filter({ hasText: tag }).locator("td.heatmap-move-pct");
  const shortOf = (tag: string) =>
    moveCellOf(tag).locator(".heatmap-move-pct-short");
  await expect(shortOf("目標")).toHaveText("+30%");
  await expect(shortOf("目標")).toBeVisible();
  await expect(shortOf("現價")).toHaveText("+0%");
  // 完整格式（桌面版才顯示）此時不可見，證明真的是短格式在生效，
  // 不是兩種格式一起攤開來看。
  await expect(moveCellOf("目標").locator(".heatmap-move-pct-full"))
    .not.toBeVisible();

  // QA-FIX-1：手機版同樣是「價格 → 日期格 → ±%」，±% 在最右邊，
  // 不是塞在左側價格欄裡。
  const firstRow = table.locator("tbody tr").first();
  const priceBox = (await firstRow.locator("th.heatmap-price").boundingBox())!;
  const moveBox = (await firstRow.locator("td.heatmap-move-pct").boundingBox())!;
  expect(moveBox.x).toBeGreaterThan(priceBox.x);
});

test("Crossover Boundary（#116；SW-12／#342 起主畫面精簡）：手機 viewport 一句話" +
     "＋格子邊界標示不需互動即可見，comparator 身分／成本／兩側較優細節收進 ⓘ，" +
     "既有橫向捲動不受影響", async ({ page }) => {
  await routeLibrary(page, libraryRow());

  await page.goto("/#/s/s1");
  const mainChart = page.locator("section").filter({ hasText: "劇本主圖" }).first();
  const table = mainChart.locator("table.heatmap-table");
  await expect(table).toBeVisible();

  // 不點、不長按——契約樣本 baseline 候選是 Spread，`comparator` 非 null，
  // 主畫面一句話與格子邊界標示直接渲染，不需要任何互動觸發。
  await expect(mainChart.getByText(/琥珀線為 Spread 與 (Long Call|Long Put) 報酬相同的分界/))
    .toBeVisible();
  await expect(table.locator("td.heatmap-crossover-cell").first()).toBeVisible();

  // SW-12（#342）：comparator 身分／成本／兩側各自較優的完整說明收進
  // ⓘ——預設不可見，focus 到 `InfoTooltip` 按鈕才看得到，不是常駐 UI。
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

  // 疊加邊界標示不能破壞既有的橫向捲動與兩端 sticky 欄位行為
  // （同上一個測試「詳細頁的 Heatmap 可橫向滑動」）。
  const box = await mainChart.locator(".heatmap-scroll").evaluate((el) => ({
    scrollWidth: el.scrollWidth, clientWidth: el.clientWidth,
  }));
  expect(box.scrollWidth).toBeGreaterThan(box.clientWidth);
  expect(await page.evaluate(
    () => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
});

test("劇本庫：建立 → 出現在清單 → 封存後消失（V3／#51）", async ({ page }) => {
  const created = {
    ...sampleRow,
    id: "s1", symbol: "TLT", target_price: 120, target_month: "2028-05",
    latest_analyzed_at: null, best_return: null,
    target_anchor: "2028-05-19", days_to_anchor: 653,
  };
  // 這條路由要蓋掉 beforeEach 的空清單版本，因此得處理 GET 與 POST 兩種。
  await page.route("**/api/scenarios", (route) =>
    route.request().method() === "POST"
      ? route.fulfill({ status: 201, json: created })
      : route.fulfill({ json: [] }),
  );
  await page.route("**/api/scenarios/*/archive", (route) =>
    route.fulfill({ json: { archived: true } }),
  );
  // 建立後會自動刷新（V4／#52 的三種時機之二）；這裡回同一列（尚未分析）
  await page.route("**/api/scenarios/*/refresh", (route) =>
    route.fulfill({ json: created }),
  );

  await page.goto("/");
  await expect(page.getByRole("heading", { name: "劇本庫" })).toBeVisible();
  await expect(page.getByText(/還沒有劇本/)).toBeVisible();

  // 手機版（MVP-v2／#77、#81；SW-04／#333 起入口搬到標題列）：建立
  // 劇本入口是畫面上唯一一顆，預設收合。
  await page.getByRole("button", { name: "＋ 建立劇本" }).click();
  await page.getByLabel("標的代號").fill("tlt");
  await page.getByLabel("目標價位").fill("120");
  // 年月選擇器（#71）不是原生 input：點欄位就地展開，輸入四碼年份，
  // 點月份鈕選定並收合。
  await page.getByLabel("目標年月").click();
  await page.getByLabel("年份").fill("2028");
  await page.getByRole("button", { name: "5 月" }).click();
  // T10（#227，Initial V2）：至少要勾選一個 Strategy Family 才能送出。
  await page.getByRole("checkbox", { name: "Call / Put" }).check();
  // `exact: true`——Playwright 預設子字串比對，"收合建立表單"（頂部
  // 入口的收合態文字，#75）也含「建立」兩字，會撞名。
  await page.getByRole("button", { name: "建立", exact: true }).click();

  // 頁面下方的 V1 遺留區塊也有 "TLT" 字樣，因此鎖定清單裡那一張卡。
  const card = page.getByRole("listitem").filter({ hasText: "2028-05" });
  await expect(card.getByText("TLT", { exact: true })).toBeVisible();
  await expect(page.getByText("653 天")).toBeVisible();
  // 還沒分析過：收益率是「—」、資料時間說尚未分析，而不是假的 0%
  await expect(page.getByText("尚未分析")).toBeVisible();

  await page.getByRole("button", { name: "封存 TLT 2028-05" }).click();
  await expect(page.getByRole("listitem")).toHaveCount(0);
  await expect(page.getByText(/還沒有劇本/)).toBeVisible();
});

test("Phase A2：建立成功後表單自動收合、新卡片被捲入視窗並取得焦點（手機版）",
     async ({ page }) => {
  const created = {
    ...sampleRow,
    id: "s1", symbol: "TLT", target_price: 120, target_month: "2028-05",
    latest_analyzed_at: null, best_return: null,
    target_anchor: "2028-05-19", days_to_anchor: 653,
  };
  await page.route("**/api/scenarios", (route) =>
    route.request().method() === "POST"
      ? route.fulfill({ status: 201, json: created })
      : route.fulfill({ json: [] }),
  );

  await page.goto("/");
  await expect(page.getByText(/還沒有劇本/)).toBeVisible();

  await page.getByRole("button", { name: "＋ 建立劇本" }).click();
  await page.getByLabel("標的代號").fill("tlt");
  await page.getByLabel("目標價位").fill("120");
  await page.getByLabel("目標年月").click();
  await page.getByLabel("年份").fill("2028");
  await page.getByRole("button", { name: "5 月" }).click();
  await page.getByRole("checkbox", { name: "Call / Put" }).check();
  await page.getByRole("button", { name: "建立", exact: true }).click();

  // 收合：入口按鈕字樣變回收合態、欄位不再看得到（不是第四種刷新
  // 時機，只是「建立成功」這個既有時機順便多做的畫面收尾）。
  await expect(page.getByRole("button", { name: "＋ 建立劇本" })).toBeVisible();
  await expect(page.getByLabel("標的代號")).toBeHidden();

  // 捲動＋聚焦：新卡片真的收到焦點（不只是視覺上出現在畫面上），
  // 使用者不必自己往下找就能看到它已經進入更新中狀態。
  const newCardLink = page.getByRole("link", { name: /TLT 2028-05/ });
  await expect(newCardLink).toBeInViewport();
  await expect(newCardLink).toBeFocused();
});

test("批次選取移入垃圾桶：勾兩個、確認後兩者都消失（TR6／#91）", async ({ page }) => {
  const rowA = libraryRow({ id: "s1", symbol: "TLT" });
  const rowB = libraryRow({ id: "s2", symbol: "SPY" });
  await page.route("**/api/scenarios", (route) =>
    route.fulfill({ json: [rowA, rowB] }));
  await page.route("**/api/scenarios/s1/refresh", (route) =>
    route.fulfill({ json: rowA }));
  await page.route("**/api/scenarios/s2/refresh", (route) =>
    route.fulfill({ json: rowB }));
  await page.route("**/api/scenarios/*/archive", (route) =>
    route.fulfill({ json: { archived: true } }));

  await page.goto("/");
  await expect(page.getByText("TLT", { exact: true })).toBeVisible();
  await expect(page.getByText("SPY", { exact: true })).toBeVisible();

  await page.getByRole("button", { name: "選取要移入垃圾桶的劇本" }).click();
  await page.getByRole("link", { name: /TLT/ }).click();
  await page.getByRole("link", { name: /SPY/ }).click();
  await expect(page.getByText("已選 2 個")).toBeVisible();
  await page.getByRole("button", { name: "移入垃圾桶" }).click();

  await expect(page.getByRole("listitem")).toHaveCount(0);
});

test("垃圾桶入口可以點進去，返回鍵回到劇本庫（TR6／#91）", async ({ page }) => {
  const rowA = libraryRow({ id: "s1", symbol: "TLT" });
  await page.route("**/api/scenarios", (route) =>
    route.fulfill({ json: [rowA] }));
  await page.route("**/api/scenarios/s1/refresh", (route) =>
    route.fulfill({ json: rowA }));
  await page.route("**/api/scenarios?include_archived=true", (route) =>
    route.fulfill({ json: [] }));

  await page.goto("/");
  await expect(page.getByText("TLT", { exact: true })).toBeVisible();

  // UX-01（#474）：垃圾桶不在導覽列，入口是劇本庫頁標題列的文字連結（寫出文字、點擊範圍 ≥ 44×44）。
  const bottomNav = page.getByRole("navigation", { name: "主要導覽" });
  await expect(bottomNav.getByRole("link", { name: /垃圾桶/ })).toHaveCount(0);
  const trashLink = page.getByRole("link", { name: "垃圾桶", exact: true });
  const box = (await trashLink.boundingBox())!;
  expect(box.width).toBeGreaterThanOrEqual(44);
  expect(box.height).toBeGreaterThanOrEqual(44);
  await trashLink.click();
  await expect(page.getByRole("heading", { name: "垃圾桶" })).toBeVisible();
  await expect(page.getByText("垃圾桶是空的。")).toBeVisible();
  // 停在垃圾桶頁時，導覽列標示「劇本庫」為目前所在。
  await expect(bottomNav.getByRole("link", { name: "劇本庫" })).toHaveAttribute("aria-current", "page");

  await page.getByText("‹ 劇本庫").click();
  await expect(page.getByText("TLT", { exact: true })).toBeVisible();
});

test("垃圾桶：還原一個、永久刪除另一個（TR4／#92）", async ({ page }) => {
  const trashedA = libraryRow({
    id: "s1", symbol: "TLT", target_month: "2028-05",
    archived_at: "2026-08-05T00:00:00+00:00" });
  const trashedB = libraryRow({
    id: "s2", symbol: "SPY", target_month: "2028-06",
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
  await expect(page.getByText("TLT", { exact: true })).toBeVisible();
  await expect(page.getByText("SPY", { exact: true })).toBeVisible();

  // 還原 TLT：從垃圾桶消失，回到劇本庫能看到它
  await page.getByRole("button", { name: "還原 TLT 2028-05" }).click();
  await expect(page.getByText("TLT", { exact: true })).not.toBeVisible();
  await page.getByText("‹ 劇本庫").click();
  await expect(page.getByText("TLT", { exact: true })).toBeVisible();

  // 永久刪除 SPY：需要二次確認，確認畫面列出具體 ticker 與 target month
  await page.getByRole("link", { name: "垃圾桶", exact: true }).click();
  await expect(page.getByText("SPY", { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "永久刪除 SPY 2028-06" }).click();
  const sheet = page.getByRole("alertdialog");
  await expect(sheet).toContainText("SPY");
  await expect(sheet).toContainText("2028-06");
  await sheet.getByRole("button", { name: "永久刪除" }).click();

  await expect(page.getByText("SPY", { exact: true })).not.toBeVisible();
  await expect(page.getByText("垃圾桶是空的。")).toBeVisible();
});

test("垃圾桶批次操作：全選後批次永久刪除，確認畫面列出全部待刪清單與數量（TR5／#93）",
   async ({ page }) => {
  const trashedA = libraryRow({
    id: "s1", symbol: "TLT", target_month: "2028-05",
    archived_at: "2026-08-05T00:00:00+00:00" });
  const trashedB = libraryRow({
    id: "s2", symbol: "SPY", target_month: "2028-06",
    archived_at: "2026-08-04T00:00:00+00:00" });
  let archived = [trashedA, trashedB];

  await page.route("**/api/scenarios", (route) =>
    route.fulfill({ json: [] }));
  await page.route("**/api/scenarios?include_archived=true", (route) =>
    route.fulfill({ json: archived }));
  await page.route("**/api/scenarios/s1", (route) => {
    archived = archived.filter((r) => r.id !== "s1");
    return route.fulfill({ status: 204, body: "" });
  });
  await page.route("**/api/scenarios/s2", (route) => {
    archived = archived.filter((r) => r.id !== "s2");
    return route.fulfill({ status: 204, body: "" });
  });

  await page.goto("/");
  await page.getByRole("link", { name: "垃圾桶", exact: true }).click();
  await expect(page.getByText("TLT", { exact: true })).toBeVisible();
  await expect(page.getByText("SPY", { exact: true })).toBeVisible();

  await page.getByRole("button", { name: "全選" }).click();
  await expect(page.getByText("已選 2 個")).toBeVisible();
  await page.getByRole("button", { name: "永久刪除已選" }).click();

  const sheet = page.getByRole("alertdialog");
  await expect(sheet).toContainText("2 個劇本");
  await expect(sheet).toContainText("TLT");
  await expect(sheet).toContainText("2028-05");
  await expect(sheet).toContainText("SPY");
  await expect(sheet).toContainText("2028-06");

  await sheet.getByRole("button", { name: "永久刪除" }).click();
  await expect(page.getByText("垃圾桶是空的。")).toBeVisible();
});

test("垃圾桶批次操作：全選後批次還原，兩者都回到劇本庫（TR5／#93）",
   async ({ page }) => {
  const trashedA = libraryRow({
    id: "s1", symbol: "TLT", target_month: "2028-05",
    archived_at: "2026-08-05T00:00:00+00:00" });
  const trashedB = libraryRow({
    id: "s2", symbol: "SPY", target_month: "2028-06",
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
  await expect(page.getByText("TLT", { exact: true })).toBeVisible();
  await expect(page.getByText("SPY", { exact: true })).toBeVisible();

  await page.getByRole("button", { name: "全選" }).click();
  await expect(page.getByText("已選 2 個")).toBeVisible();
  await page.getByRole("button", { name: "還原已選" }).click();

  await expect(page.getByText("垃圾桶是空的。")).toBeVisible();
  await page.getByText("‹ 劇本庫").click();
  await expect(page.getByText("TLT", { exact: true })).toBeVisible();
  await expect(page.getByText("SPY", { exact: true })).toBeVisible();
});

test("功能列捲動時仍釘在頂部、而且按得到（V3／#51 驗收第 1 項）", async ({ page }) => {
  // 「可點」在 V3 驗不了——當時功能列上唯一的控制項是 disabled 佔位鈕。
  // V4（#52）把刷新接上之後才補得起來，所以這條測試在這一票才完整。
  // 頁面要夠長才捲得動——V5 移除頁面下方的 V1 遺留區塊後，空清單的
  // 劇本庫只有一屏高，捲不動就測不到「釘住」。
  const rows = Array.from({ length: 8 }, (_, i) =>
    libraryRow({ id: `s${i}`, symbol: `SYM${i}`,
                 latest_analyzed_at: null, best_return: null }));
  let listCalls = 0;
  await page.route("**/api/scenarios", (route) => {
    listCalls += 1;
    return route.fulfill({ json: rows });
  });
  await page.route("**/api/scenarios/*/refresh", (route, req) =>
    route.fulfill({ json: rows.find((r) => req.url().includes(`/${r.id}/`)) }));
  // 開站觸發的是批次端點（T08／#196）——沒有它，開站那輪
  // `updatingIds` 永遠清不掉，後面點「重新整理」的按鈕會卡在
  // disabled。回傳全部成功，等同單一劇本端點的邏輯。
  await page.route("**/api/scenarios/refresh-run", (route, req) => {
    const body = req.postDataJSON() as { scenario_ids: string[] | null };
    const ids = body.scenario_ids ?? rows.map((r) => r.id);
    return route.fulfill({ json: {
      results: ids.map((id) => ({ scenario_id: id, ok: true,
        row: rows.find((r) => r.id === id) })),
      remaining: [],
    } });
  });

  await page.goto("/");
  // OG-09（#319）：手機頂欄從 `<header class="toolbar">`（iOS Large
  // Title 版式）換成 `.mnav`（52px、`position: sticky`）——量釘住的
  // 元素本身改成它。
  const mnav = page.locator(".mnav");
  await expect(mnav).toBeVisible();
  // 等清單真的渲染完頁面才夠長——UNIFIED-IDENTITY-001 起每個分頁的第一個
  // 請求要先讀完本機憑證（IndexedDB），清單會晚一點點才出現；只等功能列
  // 出現就捲，偶爾會捲在一張還很短的頁面上。
  await expect(page.locator(".compact-card")).toHaveCount(rows.length);

  await page.evaluate(() => window.scrollTo(0, document.body.scrollHeight));

  // 先確認頁面真的捲動了——頁面短到不需要捲時，`toBeInViewport()` 恆真，
  // 這條測試就會在功能列根本沒釘住的情況下照樣綠。
  expect(await page.evaluate(() => window.scrollY)).toBeGreaterThan(0);
  const box = (await mnav.boundingBox())!;
  expect(box.y).toBeLessThan(2);
  await expect(mnav).toBeInViewport();

  // 釘住還不夠——捲到底時按下去要真的送出請求，功能列才算能用。
  // 手機版（MVP-v2／#77、#81）工具列上只剩刷新這一個入口——建立劇本
  // 移到 Dashboard 下方、不隨工具列釘住，因此不在這條測試斷言範圍內
  // （#75 的「同一個固定操作列兩個入口」自此是桌面版現狀，見
  // `desktop.spec.ts`／`App.test.tsx` 對應案例）。
  const before = listCalls;
  await page.getByRole("button", { name: "重新整理" }).click();
  await expect.poll(() => listCalls).toBeGreaterThan(before);
});

/* ---------- V4（#52）：刷新、進度、失敗指引 ---------- */

const pendingRow = {
  ...sampleRow,
  id: "s1", symbol: "TLT", target_price: 120, target_month: "2028-05",
  latest_analyzed_at: null, best_return: null,
  target_anchor: "2028-05-19", days_to_anchor: 653,
};

/** 刷新成功後的同一列：有收益率、資料時間是剛剛。 */
function refreshedRow() {
  return { ...pendingRow, best_return: 2.5,
           latest_analyzed_at: new Date().toISOString() };
}

test("按「重新整理」（刷新全部）：進度 → 卡片換成新數字（V4／#52，T08／#196，#416）", async ({ page }) => {
  await page.route("**/api/scenarios", (route) =>
    route.fulfill({ json: [pendingRow] }));
  await page.route("**/api/scenarios/refresh-run", async (route) => {
    // 刻意延遲，讓「更新中」的狀態真的看得到——秒回的話這條測試會在
    // 狀態根本沒渲染的情況下照樣綠。
    await new Promise((resolve) => setTimeout(resolve, 600));
    await route.fulfill({ json: { results: [{ scenario_id: "s1", ok: true,
      row: refreshedRow() }], remaining: [] } });
  });

  await gotoThenRefreshAll(page);

  // T08／#196：整輪刷新不再是「N/M」逐一進度，是單一「更新中……」狀態。
  // PC-05（#202）起，正在更新的劇本列項本身反灰、點擊不導向詳細頁——
  // 見下方「鎖定卡片點下去路由不變」專屬測試。
  await expect(page.getByRole("status")).toHaveText("更新中……");
  await expect(page.getByRole("button", { name: "刷新中……" })).toBeDisabled();

  await expect(page.getByText("250.0%")).toBeVisible();
  await expect(page.getByRole("button", { name: "重新整理" })).toBeEnabled();
  await expect(page.getByRole("status")).toHaveText("1 成功");
  // SW-10（#340，Owner 真機驗收）：「收益率以最差成交價計算」這句
  // 口徑說明已從主流程移除、整段搬進設定→免責聲明——首頁不再印這句話
  // 是刻意的裁示，不是回歸。
  await expect(page.getByText(/最差成交價/)).toHaveCount(0);
});

test("PC-05（#202）：鎖定卡片點下去路由不變——手機版", async ({ page }) => {
  await page.route("**/api/scenarios", (route) =>
    route.fulfill({ json: [pendingRow] }));
  await page.route("**/api/scenarios/refresh-run", async (route) => {
    // 刻意延遲，讓「更新中」＋反灰的狀態真的看得到，才點得下去測試。
    await new Promise((resolve) => setTimeout(resolve, 600));
    await route.fulfill({ json: { results: [{ scenario_id: "s1", ok: true,
      row: refreshedRow() }], remaining: [] } });
  });

  await gotoThenRefreshAll(page);
  await expect(page.getByRole("status")).toHaveText("更新中……");

  const card = page.locator(".compact-card").filter({ hasText: "TLT" });
  await expect(card).toHaveClass(/locked/);
  const link = page.getByRole("link", { name: /TLT/ });
  const before = page.url();
  await link.click();

  // 沒有導向詳細頁：網址沒變，也看不到詳細頁專屬的返回連結。
  expect(page.url()).toBe(before);
  await expect(page.getByRole("link", { name: "‹ 劇本庫" })).not.toBeVisible();

  // 這一輪跑完後解鎖、正常可點——確認上面攔截到的是真的鎖定，不是
  // 這個候選本身結構上就到不了詳細頁。
  await expect(page.getByText("250.0%")).toBeVisible();
  await expect(card).not.toHaveClass(/locked/);
  await link.click();
  await expect(page.getByRole("link", { name: "‹ 劇本庫" })).toBeVisible();
});

test("2026-08-26 真機驗收：Refresh Run 逐張完成、逐張立即可用——手機版",
  async ({ page }) => {
  const rowFor = (id: string, symbol: string) => ({
    ...sampleRow, id, symbol, target_price: 120, target_month: "2028-05",
    target_anchor: "2028-05-19", days_to_anchor: 653,
    latest_analyzed_at: null, best_return: null,
  });
  const rows = [rowFor("a", "AAA"), rowFor("b", "BBB"), rowFor("c", "CCC")];

  await page.route("**/api/scenarios", (route) =>
    route.fulfill({ json: rows }));
  // 對齊真實後端的 Refresh Run Group Limit（預設 1）：三個不同 symbol
  // 分屬三個分組，每次回應只完成一組——依這次請求帶了幾個 `scenario_
  // ids` 判斷是第幾輪，刻意各自延遲讓中間的鎖定狀態真的看得到，而不是
  // 秒回讓測試在畫面根本沒渲染出中間狀態的情況下照樣綠。
  await page.route("**/api/scenarios/refresh-run", async (route, req) => {
    const body = req.postDataJSON() as { scenario_ids: string[] };
    const ids = body.scenario_ids;
    await new Promise((resolve) => setTimeout(resolve, 300));
    if (ids.length === 3) {
      return route.fulfill({ json: {
        results: [{ scenario_id: "a", ok: true,
          row: { ...rows[0], best_return: 1,
                 latest_analyzed_at: new Date().toISOString() } }],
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
        row: { ...rows[2], best_return: 0.25,
               latest_analyzed_at: new Date().toISOString() } }],
      remaining: [],
    } });
  });

  await gotoThenRefreshAll(page);

  const aCard = page.locator(".compact-card").filter({ hasText: "AAA" });
  const bCard = page.locator(".compact-card").filter({ hasText: "BBB" });
  const cCard = page.locator(".compact-card").filter({ hasText: "CCC" });

  // 第一輪：A 落地解鎖，B／C 這時都還鎖著、不必等它們。
  await expect(page.getByText("100.0%")).toBeVisible();
  await expect(aCard).not.toHaveClass(/locked/);
  await expect(bCard).toHaveClass(/locked/);
  await expect(cCard).toHaveClass(/locked/);

  // 第二輪：B 完成（刻意失敗）並立刻解鎖，不必等 C；C 仍維持鎖定，
  // A 的狀態完全不受 B 這輪影響。
  await expect(page.getByText("抓不到 BBB 的報價")).toBeVisible();
  await expect(bCard).not.toHaveClass(/locked/);
  await expect(cCard).toHaveClass(/locked/);
  await expect(aCard).not.toHaveClass(/locked/);

  // 第三輪：C 完成解鎖，三張全部就緒。
  await expect(page.getByText("25.0%")).toBeVisible();
  await expect(cCard).not.toHaveClass(/locked/);
});

test("REPAIR-04／#241：批次呼叫本身整個失敗（504）時只有真的失敗的那個" +
  "劇本被標記，其餘不受連坐、正常落地——手機版", async ({ page }) => {
  const rowFor = (id: string, symbol: string) => ({
    ...sampleRow, id, symbol, target_price: 120, target_month: "2028-05",
    target_anchor: "2028-05-19", days_to_anchor: 653,
    latest_analyzed_at: null, best_return: null,
  });
  const rows = [rowFor("a", "AAA"), rowFor("b", "BBB"), rowFor("c", "CCC")];

  await page.route("**/api/scenarios", (route) =>
    route.fulfill({ json: rows }));
  // 第一輪（3 個 id）：A 成功，remaining=[b,c]（比照上一條群組上限測試）。
  // 第二輪（2 個 id）：這次不是逐一劇本各自回應失敗——是整趟批次請求
  // 本身失敗（504），修法前這會把 b／c 兩個都標記失敗；修法後改逐一
  // 打單一劇本端點（`**/api/scenarios/*/refresh`），b 那次真的失敗、
  // c 那次成功，兩者不再因為批次呼叫本身失敗而連坐。
  await page.route("**/api/scenarios/refresh-run", async (route, req) => {
    const body = req.postDataJSON() as { scenario_ids: string[] };
    if (body.scenario_ids.length === 3) {
      return route.fulfill({ json: {
        results: [{ scenario_id: "a", ok: true,
          row: { ...rows[0], best_return: 1,
                 latest_analyzed_at: new Date().toISOString() } }],
        remaining: ["b", "c"],
      } });
    }
    return route.fulfill({ status: 504, json: { detail: "Gateway Timeout" } });
  });
  await page.route("**/api/scenarios/b/refresh*", (route) =>
    route.fulfill({ status: 502, json: { detail: {
      stage: "fetch", message: "抓不到 BBB 的報價" } } }));
  await page.route("**/api/scenarios/c/refresh*", (route) =>
    route.fulfill({ json: { ...rows[2], best_return: 0.25,
      latest_analyzed_at: new Date().toISOString() } }));

  await gotoThenRefreshAll(page);

  const aCard = page.locator(".compact-card").filter({ hasText: "AAA" });
  const bCard = page.locator(".compact-card").filter({ hasText: "BBB" });
  const cCard = page.locator(".compact-card").filter({ hasText: "CCC" });

  // A 正常落地；c 雖然身處「整批失敗」的那一輪，最終仍透過逐一
  // fallback 成功；b 才是真正失敗的那一個——不是整批一起倒。
  await expect(page.getByText("100.0%")).toBeVisible();
  await expect(page.getByText("25.0%")).toBeVisible();
  await expect(page.getByText("抓不到 BBB 的報價")).toBeVisible();

  // 三張卡片全部脫離更新中鎖定，沒有任何一張永久卡住。
  await expect(aCard).not.toHaveClass(/locked/);
  await expect(bCard).not.toHaveClass(/locked/);
  await expect(cCard).not.toHaveClass(/locked/);
});

test("刷新失敗說明是哪一段，重試就地重來（V4／#52）", async ({ page }) => {
  await page.route("**/api/scenarios", (route) =>
    route.fulfill({ json: [pendingRow] }));
  // 開站那一輪走批次端點（T08／#196），失敗以 `ok:false` 表達；重試
  // 走單一劇本端點（`refreshOne`），與批次端點各自獨立成功/失敗。
  await page.route("**/api/scenarios/refresh-run", (route) =>
    route.fulfill({ json: { results: [{ scenario_id: "s1", ok: false,
      stage: "fetch", message: "抓不到 TLT 的報價：來源無回應" }],
      remaining: [] } }));
  // PB-08（#300）在真人主動點擊重試（`manual=true`）時，`refreshScenario()`
  // 會在網址加上 `?manual=true`（`src/api.ts:906`）；這條路由字尾沒有 `*`
  // 因此接不住那段查詢字串，Playwright 的 glob 比對整個不算「符合」，
  // 這次請求會直接落到真實網路、拿到 dev server 的 404——跟本檔案其餘
  // 幾處既有的「路由字尾缺 `*`」陷阱（`iv-history*`／`diagnostics*`）是
  // 同一個成因（OPTION-PUBLIC-BETA-CI-REPAIR-010 診斷，PR #306）。
  await page.route("**/api/scenarios/*/refresh*", (route) =>
    route.fulfill({ json: refreshedRow() }));

  await gotoThenRefreshAll(page);

  // 黃燈不再只是一顆燈：哪一段失敗、為什麼、按哪裡重試，都在卡片上
  await expect(page.getByText("抓不到報價（可稍後重試）")).toBeVisible();
  await expect(page.getByText("來源無回應")).toBeVisible();

  await page.getByRole("button", { name: "重試 TLT 2028-05" }).click();

  await expect(page.getByText("250.0%")).toBeVisible();
  await expect(page.getByText("抓不到報價（可稍後重試）")).toBeHidden();
});

test("限流失敗顯示結構化倒數與 Cboe 專屬文案，視窗內重試鈕停用" +
  "（SCALE-05／#260）——手機版", async ({ page }) => {
  await page.route("**/api/scenarios", (route) =>
    route.fulfill({ json: [pendingRow] }));
  // `blocked_until` 設在足夠遠的未來（+120s），確保整個測試執行期間
  // 倒數維持正值，不必操弄真實時鐘也能穩定斷言。
  const blockedUntil = new Date(Date.now() + 120_000).toISOString();
  await page.route("**/api/scenarios/refresh-run", (route) =>
    route.fulfill({ json: { results: [{ scenario_id: "s1", ok: false,
      stage: "rate_limited", message: "TLT 的報價來源目前受限流",
      blocked_until: blockedUntil, retry_after_seconds: 120,
      remaining_seconds: 120, last_success_at: null, incident: false }],
      remaining: [] } }));

  await gotoThenRefreshAll(page);

  // AC-2：講的是結構化的「誰、還要等多久」，不是把 message 原文吐出來。
  await expect(page.getByText("Cboe 資料來源目前限流中")).toBeVisible();
  await expect(page.getByText(/還要等約 1(1[0-9]|20) 秒才能重試/)).toBeVisible();
  await expect(page.getByText("TLT 的報價來源目前受限流")).toBeHidden();

  // Regression Red Line：backoff 視窗內不允許 retry storm。
  await expect(page.getByRole("button", { name: "重試 TLT 2028-05" }))
    .toBeDisabled();
});

test("REPAIR-05／#242 A：曾成功過的劇本刷新失敗——卡片反灰、明講顯示的" +
  "是舊結果、仍可點入詳細頁看到最後一次成功結果——手機版", async ({ page }) => {
  const row = refreshedRow();   // best_return 已有值＝曾經至少成功過一次
  await page.route("**/api/scenarios", (route) => route.fulfill({ json: [row] }));
  await page.route("**/api/scenarios/s1", (route) =>
    route.fulfill({ json: { ...row, latest_result: sample } }));
  await page.route("**/api/scenarios/refresh-run", (route) =>
    route.fulfill({ json: { results: [{ scenario_id: "s1", ok: false,
      stage: "fetch", message: "抓不到 TLT 的報價：來源無回應" }],
      remaining: [] } }));

  await gotoThenRefreshAll(page);

  const card = page.locator(".compact-card").filter({ hasText: "TLT" });
  await expect(card).toHaveClass(/failed/);
  await expect(card).not.toHaveClass(/locked/);
  await expect(page.getByText("更新失敗，目前顯示上一次成功結果")).toBeVisible();
  // 舊結果本身還在，不會因為這次失敗就消失或變成「—」。
  await expect(page.getByText("250.0%")).toBeVisible();
  await expect(page.getByRole("button", { name: /重試/ })).toBeVisible();

  // 仍是完全可點的連結，點進去看得到最後一次成功的結果，不是空白或錯誤。
  await page.getByRole("link", { name: /TLT/ }).click();
  await expect(page).toHaveURL(/#\/s\/s1/);
  await expect(page.getByRole("heading", { name: "劇本主圖" })).toBeVisible();
});

test("REPAIR-05／#242 B：從未成功過的劇本刷新失敗——卡片反灰、明講尚無" +
  "可用分析結果、仍可點入詳細頁看到既有的「尚未分析」空狀態——手機版",
  async ({ page }) => {
  const row = pendingRow;   // best_return 為 null＝從未成功分析過
  await page.route("**/api/scenarios", (route) => route.fulfill({ json: [row] }));
  await page.route("**/api/scenarios/s1", (route) =>
    route.fulfill({ json: { ...row, latest_result: null } }));
  await page.route("**/api/scenarios/refresh-run", (route) =>
    route.fulfill({ json: { results: [{ scenario_id: "s1", ok: false,
      stage: "fetch", message: "抓不到 TLT 的報價：來源無回應" }],
      remaining: [] } }));

  await gotoThenRefreshAll(page);

  const card = page.locator(".compact-card").filter({ hasText: "TLT" });
  await expect(card).toHaveClass(/failed/);
  await expect(page.getByText("尚無可用分析結果")).toBeVisible();
  await expect(page.getByRole("button", { name: /重試/ })).toBeVisible();

  // 點進去不是死路、不是空白錯誤畫面——落到詳細頁既有的「尚未分析」
  // 空狀態說明（`ScenarioDetail.tsx` 對 `latest_result === null` 既有
  // 的優雅呈現，不是本票新增）。
  await page.getByRole("link", { name: /TLT/ }).click();
  await expect(page).toHaveURL(/#\/s\/s1/);
  await expect(page.getByText("尚未分析")).toBeVisible();
});

test("Compact row 刷新失敗時，封存鈕不會疊在重試鈕上（code review 跟進，MVP-v2／#77、#82）",
  async ({ page }) => {
    // 回歸防護：封存鈕原本相對整張卡片定位，`.compact-notice`（失敗
    // 說明＋重試）撐高卡片後，封存鈕會飄到 notice 的右下角、疊在
    // 「重試」上，使用者想點重試卻可能誤觸封存。這裡直接量兩顆按鈕
    // 的真實 bounding box，斷言不重疊——這是唯一能真正抓到這類幾何
    // 回歸的測法，jsdom 不會算真實版面。
    await page.route("**/api/scenarios", (route) =>
      route.fulfill({ json: [pendingRow] }));
    await page.route("**/api/scenarios/refresh-run", (route) =>
      route.fulfill({ json: { results: [{ scenario_id: "s1", ok: false,
        stage: "fetch", message: "抓不到 TLT 的報價：來源無回應" }],
        remaining: [] } }));
    await page.route("**/api/scenarios/*/refresh", (route) =>
      route.fulfill({ status: 502, json: { detail: {
        stage: "fetch", message: "抓不到 TLT 的報價：來源無回應" } } }));

    await gotoThenRefreshAll(page);
    const retry = page.getByRole("button", { name: "重試 TLT 2028-05" });
    const archive = page.getByRole("button", { name: "封存 TLT 2028-05" });
    await expect(retry).toBeVisible();
    await expect(archive).toBeVisible();

    const retryBox = (await retry.boundingBox())!;
    const archiveBox = (await archive.boundingBox())!;
    const overlaps = !(
      retryBox.x + retryBox.width <= archiveBox.x ||
      archiveBox.x + archiveBox.width <= retryBox.x ||
      retryBox.y + retryBox.height <= archiveBox.y ||
      archiveBox.y + archiveBox.height <= retryBox.y
    );
    expect(overlaps).toBe(false);
  });

test("久未刷新的資料標成舊資料（V4／#52）", async ({ page }) => {
  const old = new Date(Date.now() - 3 * 24 * 3600 * 1000).toISOString();
  await page.route("**/api/scenarios", (route) =>
    route.fulfill({ json: [{ ...pendingRow, best_return: 1.0,
                             latest_analyzed_at: old }] }));
  // 刷新一直失敗，所以卡片上留著的就是那份三天前的數字
  await page.route("**/api/scenarios/refresh-run", (route) =>
    route.fulfill({ json: { results: [{ scenario_id: "s1", ok: false,
      stage: "fetch", message: "抓不到 TLT 的報價：來源無回應" }],
      remaining: [] } }));
  await page.route("**/api/scenarios/*/refresh", (route) =>
    route.fulfill({ status: 502, json: { detail: {
      stage: "fetch", message: "抓不到 TLT 的報價：來源無回應" } } }));

  await page.goto("/");

  await expect(page.getByText("100.0%")).toBeVisible();
  // PC-05（#202）起，更新中的列項有一段 sr-only 文字（「更新中；查看…
  // 顯示上一輪的舊資料」）也含有「舊資料」這個子字串——開站那輪刷新
  // 進行中的短暫窗口裡，`getByText("舊資料")` 因此可能撞到兩個元素
  // （既有的舊資料徽章＋這段 sr-only 文字），是既有的、非本票引入的
  // 潛在 race（sr-only 文字本身早於 PC-05 就存在），本票施工中偶然
  // 撞見。改成 scope 到真正的舊資料徽章本身，不受這個巧合字串重疊
  // 影響。
  await expect(page.locator(".tag.warn", { hasText: "舊資料" })).toBeVisible();
});

test("手機首頁版面順序：標題列（唯一建立入口）→ 劇本庫（SW-04／#333，" +
     "取代已移除的 Dashboard 佔位——MVP-v2／#77、#81 的版位裁示本輪由" +
     "標題列取代）", async ({ page }) => {
    await routeLibrary(page, libraryRow());

    await page.goto("/");
    await expect(page.getByRole("listitem")).toBeVisible();

    // Dashboard 佔位整個移除，不是換了個名字——找不到才是正確狀態。
    await expect(page.getByLabel("Dashboard")).toHaveCount(0);

    const heading = page.getByRole("heading", { name: "劇本庫" });
    const createToggle = page.getByRole("button", { name: "＋ 建立劇本" });
    // 手機版清單用 compact 版式的容器（`.compact-list`，MVP-v2／#77、
    // #82）。#108 起桌面版 `ScenarioList.tsx` 也沿用同一組 class，但
    // 這個測試檔固定跑在手機 viewport 專案（見 `playwright.config.ts`
    // 的 `testIgnore: /desktop\.spec\.ts$/`），不會抓到桌面版那份。
    const list = page.locator("ul.compact-list");

    await expect(heading).toBeVisible();
    await expect(createToggle).toBeVisible();
    await expect(list).toBeVisible();

    // 標題列（標題＋唯一建立入口）在劇本庫清單之前——順序本身是規格
    // 的一部分，不是同時存在就好。
    expect(await heading.evaluate((el, other) =>
      !!(el.compareDocumentPosition(other as Node) &
         Node.DOCUMENT_POSITION_FOLLOWING),
      await list.elementHandle())).toBe(true);
    expect(await createToggle.evaluate((el, other) =>
      !!(el.compareDocumentPosition(other as Node) &
         Node.DOCUMENT_POSITION_FOLLOWING),
      await list.elementHandle())).toBe(true);
  });

test("建立劇本：點擊就地展開，不換頁、不彈出 modal（MVP-v2／#77、#81；" +
     "SW-04／#333 起入口在標題列，不再是 Dashboard 下方）",
  async ({ page }) => {
    await page.route("**/api/scenarios", (route) => route.fulfill({ json: [] }));

    await page.goto("/");
    const urlBefore = page.url();

    await expect(page.getByLabel("標的代號")).not.toBeVisible();
    await page.getByRole("button", { name: "＋ 建立劇本" }).click();
    await expect(page.getByLabel("標的代號")).toBeVisible();

    // 就地展開：網址沒變、標題與工具列仍在同一頁上。
    expect(page.url()).toBe(urlBefore);
    await expect(page.getByRole("heading", { name: "劇本庫" })).toBeVisible();

    // 收合再展開，內容還在（沿用 #75 的既有教訓：面板一律掛著只切換
    // 可見度，不是條件渲染整個卸載重掛）。
    await page.getByLabel("標的代號").fill("tlt");
    await page.getByRole("button", { name: "收合建立表單" }).click();
    await expect(page.getByLabel("標的代號")).not.toBeVisible();
    await page.getByRole("button", { name: "＋ 建立劇本" }).click();
    await expect(page.getByLabel("標的代號")).toHaveValue("tlt");
  });

test("Compact row 的密度：一個手機視窗至少看得到 4 個劇本，不必先捲動（MVP-v2／#77、#82）",
  async ({ page }) => {
    // 只驗結構性密度（能不能在一屏塞進足夠多列），不驗任何像素間距數值
    // ——那種驗法會把設計凍結在這一輪（spec #77〈Testing Decisions〉
    // 明確不做的測試）。舊的大卡片版式一屏通常只放得下 2～3 張。
    const rows = Array.from({ length: 8 }, (_, i) =>
      libraryRow({ id: `s${i}`, symbol: `SYM${i}`,
                   latest_analyzed_at: null, best_return: null }));
    await page.route("**/api/scenarios", (route) => route.fulfill({ json: rows }));
    await page.route("**/api/scenarios/*/refresh", (route, req) =>
      route.fulfill({ json: rows.find((r) => req.url().includes(`/${r.id}/`)) }));

    await page.goto("/");
    await expect(page.getByRole("listitem").first()).toBeVisible();

    const viewportHeight = page.viewportSize()!.height;
    const cards = await page.locator("li.compact-card").all();
    let visibleWithoutScrolling = 0;
    for (const card of cards) {
      const box = await card.boundingBox();
      if (box && box.y >= 0 && box.y + box.height <= viewportHeight) {
        visibleWithoutScrolling += 1;
      }
    }

    // UI-IMPL-002（#092）：新增的常駐底部導覽列（BottomNav，約 56px＋
    // safe-area）是核准設計的一部分，會固定吃掉一部分原本給卡片用的
    // 垂直空間——這是刻意的設計取捨，不是密度退化，門檻因此從 4 降到
    // 3（仍然遠優於舊版大卡片版式一屏通常只放得下 2～3 張）。
    expect(visibleWithoutScrolling).toBeGreaterThanOrEqual(3);
  });

test("V3.4-B（#453）手機：編輯、封存按鈕的實際點擊範圍 ≥ 44×44、不重疊、間距足夠、點按不會打開劇本",
  async ({ page }) => {
    const rows = [libraryRow({ id: "s1", symbol: "AAA" }), libraryRow({ id: "s2", symbol: "BBB" })];
    await page.route("**/api/scenarios", (route) => route.fulfill({ json: rows }));
    await page.goto("/");
    const card = page.locator("li.compact-card").first();
    const edit = card.getByRole("button", { name: /^編輯 / });
    const archive = card.getByRole("button", { name: /^封存 / });
    await expect(edit).toBeVisible();
    const cardBox = (await card.boundingBox())!;
    const e = (await edit.boundingBox())!;
    const a = (await archive.boundingBox())!;

    // 量的是按鈕本身的方框（實際可點範圍），不是圖示的視覺大小
    for (const box of [e, a]) {
      expect(box.width).toBeGreaterThanOrEqual(44);
      expect(box.height).toBeGreaterThanOrEqual(44);
    }
    // 圖示 20～24px
    const icon = (await edit.locator("svg").boundingBox())!;
    expect(icon.width).toBeGreaterThanOrEqual(20);
    expect(icon.width).toBeLessThanOrEqual(24);
    // 兩鈕不重疊、間距 ≥ 8px（編輯在上、封存在下），而且都在卡片範圍內
    const gap = a.y - (e.y + e.height);
    expect(gap).toBeGreaterThanOrEqual(8);
    expect(e.y).toBeGreaterThanOrEqual(cardBox.y);
    expect(a.y + a.height).toBeLessThanOrEqual(cardBox.y + cardBox.height + 0.5);
    // 卡片的文字讓出右欄：最後一列文字的右緣不超過按鈕的左緣
    const tier3 = (await card.locator(".compact-tier3").boundingBox())!;
    expect(tier3.x + tier3.width).toBeLessThanOrEqual(e.x + 1);

    // 點在兩鈕之間的空隙：不會穿透去打開劇本，頁面還在劇本庫
    const hashBefore = new URL(page.url()).hash;
    await page.touchscreen.tap(e.x + e.width / 2, e.y + e.height + gap / 2);
    expect(new URL(page.url()).hash).toBe(hashBefore);
    await expect(page.getByRole("heading", { name: "劇本庫" })).toBeVisible();

    // 點編輯＝打開編輯表單，不是打開劇本；兩鈕的行為（封存、編輯）與放大前相同
    await edit.tap();
    await expect(page.getByRole("button", { name: "儲存變更" })).toBeVisible();
    expect(new URL(page.url()).hash).toBe(hashBefore);
  });

test("劇本庫卡片有概覽用的價格欄位：現價／最高／最低（QA 修正）",
   async ({ page }) => {
  // 有填區間的劇本：現價與最高／最低都要在卡片上讀得到，不必點進去
  await page.route("**/api/scenarios", (route) => route.fulfill({
    json: [libraryRow({ spot: 82.11, best_price: 120, worst_price: 100 })] }));
  await page.goto("/");

  const card = page.getByRole("listitem").first();
  await expect(card.locator(".compact-spot")).toHaveText("$82.11");
  await expect(card.locator(".compact-range")).toContainText("最低 $100.00");
  await expect(card.locator(".compact-range")).toContainText("最高 $120.00");
});

test("沒填區間的劇本不會多出一列空的區間行（密度不被空資料吃掉）",
   async ({ page }) => {
  await page.route("**/api/scenarios", (route) => route.fulfill({
    json: [libraryRow({ spot: 82.11, best_price: null, worst_price: null })] }));
  await page.goto("/");

  const card = page.getByRole("listitem").first();
  await expect(card.locator(".compact-spot")).toHaveText("$82.11");
  await expect(card.locator(".compact-range")).toHaveCount(0);
});

test("Compact row 逐項齊全：spec §5 必要欄位一個都沒少（MVP-v2／#77、#82）",
  async ({ page }) => {
    await routeLibrary(page, libraryRow());

    await page.goto("/");
    const card = page.getByRole("listitem").first();
    await expect(card).toBeVisible();

    // 標的／目標價／目標年月／燈號
    await expect(card).toContainText("XYZ");
    // SW-11（#341，Owner 真機驗收）：`libraryRow()` 預設是正常成功狀態
    // （非過期、無刷新失敗）——這個狀態不再畫 `.signal-dot`，見
    // `CompactScenarioList.tsx` 與其單元測試「只在真正需要注意的狀態
    // 顯示」；「燈號」這個欄位本身沒有消失，只是正常態不需要額外 icon，
    // 黃／紅燈仍會畫（`CompactScenarioList.test.tsx` 已覆蓋）。
    await expect(card.locator(".signal-dot")).not.toBeAttached();
    // 報酬率／策略／買賣履約價
    await expect(card).toContainText("567.0%");
    // 實際到期日／距到期天數／最後更新時間
    await expect(card).toContainText("Exp");
    await expect(card).toContainText("45 天");
    // 封存入口仍在，不因為 compact 而消失。
    await expect(card.getByRole("button", { name: /封存/ })).toBeAttached();
  });

test("返回劇本庫時停在原本捲動的位置，不必重新往下找（MVP-v2／#77、#83）",
  async ({ page }) => {
    const rows = Array.from({ length: 10 }, (_, i) =>
      libraryRow({ id: `s${i}`, symbol: `SYM${i}`,
                   latest_analyzed_at: null, best_return: null }));
    await page.route("**/api/scenarios", (route) => route.fulfill({ json: rows }));
    await page.route("**/api/scenarios/*/refresh", (route, req) =>
      route.fulfill({ json: rows.find((r) => req.url().includes(`/${r.id}/`)) }));
    // 開站那輪打的是批次端點（T08／#196）——`test.beforeEach` 的預設
    // 回應是空氣（`results: []`），PC-05（#202）起更新中的卡片點下去
    // 不會導向詳細頁，若沒有這條明確覆寫，全部 10 個劇本會因為批次
    // 回應裡找不到自己對應的 result 而永遠卡在「更新中」、永遠鎖著，
    // 點不進下面要測的詳細頁（本輪施工中發現：這條測試原本純屬僥倖
    // ——鎖定restored 之前，更新中的卡片本來就點得進去，沒暴露過
    // 這個路由缺口）。
    await page.route("**/api/scenarios/refresh-run", (route) =>
      route.fulfill({ json: {
        results: rows.map((r) => ({ scenario_id: r.id, ok: true, row: r })),
        remaining: [],
      } }));
    // 詳細頁路由：任一劇本 id 都指回同一份形狀，測試只在乎「回得去、
    // 回去後畫面上是原本那份清單」，不在乎詳細頁內容本身。
    await page.route("**/api/scenarios/s*", (route, req) => {
      const id = req.url().split("/").pop();
      const found = rows.find((r) => r.id === id);
      return route.fulfill({ json: { ...found, latest_result: null } });
    });

    await page.goto("/");
    await expect(page.getByRole("listitem").first()).toBeVisible();

    // 捲到清單中段，記住這個位置。
    await page.evaluate(() => window.scrollTo(0, 400));
    const scrollBefore = await page.evaluate(() => window.scrollY);
    expect(scrollBefore).toBeGreaterThan(0);

    // 點一張捲動範圍內才看得到的卡片進詳細頁，再用返回入口回劇本庫
    // ——不是重新整理，是同一個 App 內的 hash 導覽（#72 既有機制）。
    await page.getByRole("link", { name: /SYM5/ }).click();
    await expect(page.getByRole("link", { name: "‹ 劇本庫" })).toBeVisible();
    await page.getByRole("link", { name: "‹ 劇本庫" }).click();

    await expect(page.getByRole("listitem").first()).toBeVisible();
    // 允許些微誤差（不同時機的 layout 抖動），但必須明顯不是又跳回頂端
    // ——那正是這張票要修的舊行為。
    await expect.poll(() => page.evaluate(() => window.scrollY))
      .toBeGreaterThan(scrollBefore - 20);
  });

test("手機詳細頁不受桌面密度壓縮影響（QA-FIX-3／QA-01 的 Mobile 護欄）",
   async ({ page }) => {
  await routeLibrary(page, libraryRow());
  await page.goto("/#/s/s1");
  await expect(page.locator(".card").first()).toBeVisible();

  // QA-FIX-3 的規則全部掛在 `.detail-pane` 底下，而那是桌面專屬 DOM
  // （`App.tsx` 手機分支在 `<div className="workspace">` 之前就 return）。
  // 這條測試把「手機拿不到那個作用域」釘死：手機版根本沒有 detail-pane，
  // 一般卡片內距維持原本的 16px，不是桌面壓縮後的 12px。
  await expect(page.locator(".detail-pane")).toHaveCount(0);
  await expect(page.locator(".card").first()).toHaveCSS("padding", "16px");

  // SW-10（#340，Owner 真機驗收）起「劇本設定」／「劇本摘要」兩張
  // `.summary-card` 密度卡已整段刪除——那份 12px 特別內距是那兩張卡
  // 專屬的規則，跟著一起移除，`MobileHero`（頭條 Hero 卡）用的是一般
  // `.card` 16px，沒有另外壓縮。這裡改成驗證頭條卡自己既有的
  // `.mobile-hero-stats` 兩欄格線在手機上真的換行（跟舊版「手機只有
  // 兩欄，不是桌面的四欄」同一個關注點，只是換了驗證對象——
  // `.mobile-hero-stats` 從來就不是響應式格線，手機／桌面都固定兩欄，
  // 因為它本來就只在手機分支渲染）。
  const hero = page.getByRole("region", { name: "劇本頭條" });
  const stats = hero.locator(".mobile-hero-stats .stat");
  const a = (await stats.nth(0).boundingBox())!;
  const b = (await stats.nth(1).boundingBox())!;
  expect(Math.abs(a.y - b.y)).toBeLessThan(2);
  expect(b.x).toBeGreaterThan(a.x);
  // 第三格要換行到下一列去，不是硬塞進同一列。
  const c = (await stats.nth(2).boundingBox())!;
  expect(c.y).toBeGreaterThan(a.y + 1);
});

test("手機垃圾桶：全選後批次動作立刻在視窗內可操作（QA-FIX-4／QA-01）",
   async ({ page }) => {
  const trashed = Array.from({ length: 8 }, (_, i) => libraryRow({
    id: `s${i}`, symbol: `SYM${i}`, target_month: "2028-05",
    archived_at: "2026-08-05T00:00:00+00:00" }));
  await page.route("**/api/scenarios", (route) => route.fulfill({ json: [] }));
  await page.route("**/api/scenarios?include_archived=true", (route) =>
    route.fulfill({ json: trashed }));

  await page.goto("/#/trash");
  await page.getByRole("button", { name: "全選" }).click();
  await expect(page.getByText("已選 8 個")).toBeVisible();

  // 用 boundingBox 對照 viewport，不用 isVisible()——後者對捲到畫面外
  // 的元素照樣回報 true（QA-01 第 5 項就是被這一點掩蓋住的）。
  const bar = page.locator(".batch-action-bar");
  const vh = page.viewportSize()!.height;
  const box = (await bar.boundingBox())!;
  expect(box.y).toBeGreaterThanOrEqual(0);
  expect(box.y + box.height).toBeLessThanOrEqual(vh + 1);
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

const SETTINGS_VIEW = {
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

const SETTINGS_SAVED = {
  ...SETTINGS_VIEW,
  historical_iv: {
    mode: "custom", provider: "marketdata-app", default_label: "無",
  },
  credentials: {
    "marketdata-app": {
      configured: true, masked: "••••••••abcd",
      updated_at: "2026-08-12T00:00:00+00:00",
      status: "unverified", reason: null, checked_at: null,
    },
  },
};

async function routeSettingsMobile(page: import("@playwright/test").Page) {
  // AUTH-06（#313）：credential 讀寫路徑掛在 Super Admin 閘門後——這裡
  // 既有測試檔測的是設定頁本身的資料流，不是登入流程本身，所以直接
  // 模擬「已登入 Super Admin」讓既有斷言照舊成立；登入流程自己的
  // 行為由 `Settings.test.tsx`（Vitest 元件層）專屬覆蓋。持久登入靠
  // `HttpOnly` cookie，前端不再需要（也不能）自己往 sessionStorage
  // 塞任何東西。
  await page.route("**/api/auth/status",
    (route) => route.fulfill({ json: { role: "superadmin" } }));
  await page.route("**/api/scenarios", (route) => route.fulfill({ json: [] }));
  let saved = false;
  await page.route("**/api/settings", (route) => {
    if (route.request().method() === "PUT") saved = true;
    return route.fulfill({ json: saved ? SETTINGS_SAVED : SETTINGS_VIEW });
  });
  await page.route("**/api/settings/credentials/**", (route) => {
    saved = true;
    return route.fulfill({ json: SETTINGS_SAVED });
  });
  // Settings 現在也掛著 Diagnostics 區塊（DG-06／#149），它自己會打
  // `/api/diagnostics`——這裡預設回空清單，個別測試需要非空清單時
  // 自己再覆蓋這個 route。
  await page.route("**/api/diagnostics*", (route) => route.fulfill({ json: [] }));
  // OG-11（#322）：role 固定模擬 Super Admin，`<SuperUserAdmin />` 與
  // 它掛著的 `OpsStats`／owners 清單一律會掛載並發請求。
  await page.route("**/api/superuser/owners*", (route) => route.fulfill({ json: [] }));
  await page.route("**/api/superuser/audit-log*", (route) => route.fulfill({ json: [] }));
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

test("手機版：底部導覽的「設定」進得去設定，返回回得來（Settings／#124；" +
     "OG-09／#319 起入口從頂欄齒輪改到底部導覽，原本工作區右上角的齒輪" +
     "已隨 `Toolbar` 退場，`BottomNav` 這個入口本來就在、不是新功能）",
     async ({ page }) => {
  await routeSettingsMobile(page);
  await page.goto("/");

  const settingsTab = page.getByRole("link", { name: "設定", exact: true });
  await expect(settingsTab).toBeVisible();

  // 底部導覽：連結落在視窗下半部（取代原本「右上角」的齒輪位置斷言）。
  const box = (await settingsTab.boundingBox())!;
  const viewport = page.viewportSize()!;
  expect(box.y).toBeGreaterThan(viewport.height / 2);

  await settingsTab.click();
  await expect(page.getByText("Data / API")).toBeVisible();
  // 設定是整頁替換：劇本庫的功能列此時不在畫面上
  await expect(page.getByRole("button", { name: "重新整理" })).toHaveCount(0);

  await page.getByRole("link", { name: "‹ 劇本庫" }).click();
  await expect(page.getByRole("button", { name: "重新整理" })).toBeVisible();
});

test("手機版：Historical IV 切自訂、存 token，只看得到遮罩（Settings／#124）", async ({ page }) => {
  await routeSettingsMobile(page);
  await page.goto("/#/settings");

  const iv = page.getByRole("region", { name: "Historical IV" });
  // 預設是「無」——這正是 #126 讓整個 IV 模組不出現的那個狀態
  await expect(iv.getByText("預設：無")).toBeVisible();

  await iv.getByRole("radio", { name: "自訂" }).click();
  await expect(iv.getByText("目前支援：Market Data App")).toBeVisible();
  await expect(iv.getByText("需自行申請 API Token")).toBeVisible();
  // 文案裁示：不出現「推薦」
  await expect(page.locator("body")).not.toContainText("推薦");

  await iv.getByLabel("API Token").fill("tok-secret-abcd");
  await iv.getByRole("button", { name: "儲存" }).click();

  await expect(iv.getByText("已儲存 ••••••••abcd")).toBeVisible();
  await expect(page.locator("body")).not.toContainText("tok-secret-abcd");
});

test("手機版：未登入的設定頁只有意見回饋、刪除我的資料、免責聲明、底部登入與版本資訊" +
     "（CLAUDE-SETTINGS-ROLE-IA-001）", async ({ page }) => {
  // 刻意不用 `routeSettingsMobile`——那個 helper 為了讓其餘既有測試
  // 繼續測「設定頁資料流」而非登入流程，預設模擬已登入 Super Admin；
  // 這裡就是要驗證真正的預設（未登入）狀態，在真實瀏覽器層級而非只
  // 在 Vitest jsdom 層。
  await page.route("**/api/scenarios", (route) => route.fulfill({ json: [] }));
  await page.route("**/api/settings",
    (route) => route.fulfill({ json: SETTINGS_VIEW }));
  await page.route("**/api/auth/status",
    (route) => route.fulfill({ json: { role: "normal" } }));
  await page.route("**/api/diagnostics*", (route) => route.fulfill({ json: [] }));

  await page.goto("/#/settings");

  await expect(page.getByLabel("密碼")).toBeVisible();
  const regions = await page.getByRole("region")
    .evaluateAll((els) => els.map((e) => e.getAttribute("aria-label")));
  // 版本資訊在整頁最底部（登入區之下；VERSION-DISPLAY-HOTFIX-001 起）。
  expect(regions).toEqual(["意見回饋", "刪除我的資料", "免責聲明", "登入", "版本資訊"]);
  await expect(page.getByText("Data / API")).toHaveCount(0);
  await expect(page.getByRole("region", { name: "Diagnostics" })).toHaveCount(0);
  await expect(page.getByRole("link", { name: /進入管理中心/ })).toHaveCount(0);
  await expect(page.getByRole("region", { name: "機會搜尋" })).toHaveCount(0);
});

test("手機版：Normal User 送出意見回饋——只有稱呼與內容，成功後清空內容" +
     "（CLAUDE-BETA-LAUNCH-FINAL-001）", async ({ page }) => {
  await page.route("**/api/scenarios", (route) => route.fulfill({ json: [] }));
  await page.route("**/api/auth/status",
    (route) => route.fulfill({ json: { role: "normal" } }));
  const posted: unknown[] = [];
  await page.route("**/api/feedback", (route) => {
    posted.push(route.request().postDataJSON());
    return route.fulfill({ status: 201, json: { ok: true } });
  });

  await page.goto("/#/settings");
  const section = page.getByRole("region", { name: "意見回饋" });
  await section.getByLabel("稱呼").fill("小明");
  await section.getByLabel("反饋內容").fill("希望多支援幾檔 ETF");
  await section.getByRole("button", { name: "送出" }).click();

  await expect(section.getByText("收到，謝謝你的回饋。")).toBeVisible();
  await expect(section.getByLabel("反饋內容")).toHaveValue("");
  expect(posted).toEqual([{ display_name: "小明", content: "希望多支援幾檔 ETF" }]);
});

/* ---------- 三層角色持久登入（AUTH-06／#313） ---------- */

const ROLE_SUPERUSER_PASSWORD = "correct-superuser-secret";
const ROLE_SUPERADMIN_PASSWORD = "correct-superadmin-secret";

/** 詳細頁（含 Historical IV）與設定頁（含登入表單／跨 owner 管理面板）
 *  共用同一份角色狀態——`role` 活在這個函式的 closure 裡，
 *  `/api/auth/login`／`/api/auth/reset-role`／`/api/auth/status` 三個端點
 *  共讀共寫同一份，才測得出「在設定頁登入一次，詳細頁也立刻看得到
 *  效果」這種跨頁面的持久性，而不是三個各自獨立、永遠對不上的假回應。
 *  `historical_iv_enabled` 固定 `true`——這裡只在乎角色這一道閘門，
 *  「是否啟用」那道既有閘門（#126）已經有專屬測試覆蓋，不需要在這裡
 *  重複驗證。 */
async function routeRoleJourney(page: import("@playwright/test").Page) {
  let role: "normal" | "superuser" | "superadmin" = "normal";

  await routeLibrary(page, libraryRow(), sampleLongCall);
  await page.route("**/api/settings", (route) =>
    route.fulfill({ json: { ...SETTINGS_VIEW, historical_iv_enabled: true } }));
  await page.route("**/api/scenarios/*/iv-history*", (route) =>
    route.fulfill({ json: fullIvResponse() }));
  await page.route("**/api/superuser/owners*", (route) => route.fulfill({ json: [] }));
  await page.route("**/api/superuser/audit-log*", (route) => route.fulfill({ json: [] }));
  await page.route("**/api/diagnostics*", (route) => route.fulfill({ json: [] }));
  // OG-11（#322）：`<SuperUserAdmin />` 掛載時連帶掛的 `OpsStats` 一律
  // 打這個端點——手機版沒有桌面 subnav 的分頁守門，Super Admin 一登入
  // 就立刻掛載，不攔截這條路由這個測試會掛在未攔截請求上。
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

test("手機版：持久登入——登入後重新整理仍維持身分，不必重打密碼；重設權限後" +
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

test("手機版：角色可見度矩陣——Normal／Super User／Super Admin 三態下" +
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
  // CLAUDE-SETTINGS-ROLE-IA-001：管理面板不再掛在設定頁裡，設定頁只多
  // 一個入口，點進去才是獨立的管理中心（`#/admin`）。
  await page.goto("/#/settings");
  await clickAndAwaitAccountSwitchReload(page, page.getByRole("button", { name: "重設為 Normal User" }));
  await page.getByLabel("密碼").fill(ROLE_SUPERADMIN_PASSWORD);
  await clickAndAwaitAccountSwitchReload(page, page.getByRole("button", { name: "登入" }));
  await expect(page.getByText(/目前身分：Super Admin/)).toBeVisible();
  await expect(
    page.getByRole("region", { name: "Super User 管理面板" }),
  ).toHaveCount(0);
  await page.getByRole("link", { name: /進入管理中心/ }).click();
  await expect(page).toHaveURL(/#\/admin$/);
  await expect(page.getByRole("heading", { name: "管理中心" })).toBeVisible();
  await expect(
    page.getByRole("region", { name: "Super User 管理面板" }),
  ).toBeVisible();
  await page.goto("/#/s/s1");
  await expect(page.locator(".iv-history")).toBeVisible();

  // 重設權限：兩者都不再可見，直接打 #/admin 也會被導回設定頁
  await page.goto("/#/settings");
  await clickAndAwaitAccountSwitchReload(page, page.getByRole("button", { name: "重設為 Normal User" }));
  await expect(page.getByLabel("密碼")).toBeVisible();
  await page.goto("/#/admin");
  await expect(page).toHaveURL(/#\/settings$/);
  await expect(
    page.getByRole("region", { name: "Super User 管理面板" }),
  ).toHaveCount(0);
  await page.goto("/#/s/s1");
  await expect(page.locator(".iv-history")).toHaveCount(0);
});

/* ---------- Diagnostics / 報錯紀錄（DG-06／#149） ---------- */

const DIAG_EVENT_E2E = {
  event_id: "evt-e2e-1", correlation_id: "cid-e2e-1",
  ts: "2026-08-15T00:00:00+00:00", subsystem: "historical_iv",
  stage: "payload_parse", severity: "warning",
  // PC-03（#201）：`user_facing` 鏡射 severity（warning→true）——這個
  // 常數同時餵進 Settings 頁（不讀這個欄位）與 iv-history 回應的
  // `notableEvents` 過濾（讀這個欄位），後者若缺這個欄位會讓「200 但帶
  // warning events」那類 e2e 測試失去觸發條件。
  user_facing: true,
  message: "raw_rows > 0 but parsed rows are 0",
  context: { raw_rows: 5, parsed_call_rows: 0 },
};

test("手機版：Settings 的 Diagnostics 區塊可讀可操作（DG-06／#149）",
   async ({ page }) => {
  await routeSettingsMobile(page);
  let events: unknown[] = [DIAG_EVENT_E2E];
  await page.route("**/api/diagnostics*", (route) => {
    if (route.request().method() === "DELETE") {
      events = [];
      return route.fulfill({ json: { cleared: 1 } });
    }
    return route.fulfill({ json: events });
  });

  await page.goto("/#/settings");

  const section = page.getByRole("region", { name: "Diagnostics" });
  await expect(section).toBeVisible();
  // 可讀：清單欄位看得到
  await expect(section.getByText("payload_parse")).toBeVisible();
  await expect(section.getByText("警告")).toBeVisible();
  await expect(section.getByText("raw_rows > 0 but parsed rows are 0"))
    .toBeVisible();

  // 可操作：點一筆展開完整 details
  await section.getByText("raw_rows > 0 but parsed rows are 0").click();
  await expect(section.getByText("事件 ID")).toBeVisible();
  await expect(section.getByText("evt-e2e-1")).toBeVisible();
  await expect(section.getByText("cid-e2e-1")).toBeVisible();

  // 可操作：Clear diagnostics 兩段式確認
  await section.getByRole("button", { name: "Clear diagnostics" }).click();
  await section.getByRole("button", { name: "確定清除" }).click();
  await expect(section.getByText("目前沒有紀錄")).toBeVisible();
});

/* ---------- 自助刪除（PB-04／#296，Anonymous Public Beta） ---------- */

test("手機版：設定頁「刪除我的所有資料」需二次確認，確認後回到空的劇本庫（PB-04／#296）",
   async ({ page }) => {
  await routeSettingsMobile(page);
  let deleted = false;
  await page.route("**/api/me", (route) => {
    if (route.request().method() === "DELETE") {
      deleted = true;
      return route.fulfill({ status: 204, body: "" });
    }
    return route.continue();
  });
  await page.goto("/#/settings");

  const section = page.getByRole("region", { name: "刪除我的資料" });
  await expect(section).toBeVisible();

  // 點下去只出現確認畫面，還沒真的呼叫 API
  await section.getByRole("button", { name: "立刻刪除我的所有資料" }).click();
  const dialog = page.getByRole("alertdialog");
  await expect(dialog).toBeVisible();
  await expect(dialog.getByText("無法復原")).toBeVisible();
  expect(deleted).toBe(false);

  // 取消不會呼叫 API、對話框消失
  await dialog.getByRole("button", { name: "取消" }).click();
  await expect(dialog).toHaveCount(0);
  expect(deleted).toBe(false);

  // 重新點開、這次真的確認
  await section.getByRole("button", { name: "立刻刪除我的所有資料" }).click();
  await page.getByRole("alertdialog").getByRole("button", { name: "確定刪除" }).click();

  await expect(page).toHaveURL(/#\/$/);
  expect(deleted).toBe(true);
});

/* ---------- Historical IV Position 與閘門（#114／#126／一年走勢圖＋
   Δ4w：#140，缺資料狀態全景 E2E：#141；exact-contract 逐腿卡片：
   HIVT-02–05／#153–156，spec #151） ----------
 *
 * **Long Call 模式的範圍說明**：這份 E2E 走的是真實前端＋route 攔截，
 * 頁面用哪個候選是 `baselineTopCandidate(view)` 決定的（`src/api.ts`），
 * 而它只認 `expiry_top10`——單腳策略（Long Call）恆為空（T9 附錄A7）。
 * 這正是 #139 施工中發現的同一個上層限制的另一面：不只後端
 * `find_candidate` 曾經找不到單腳候選，連前端「這頁該顯示哪個候選」
 * 的邏輯也是同一套 Spread-only 假設。往上一層看，Scenario 流程本身
 * （`_MVP_STRATEGIES = ("bull-call-spread",)`）從來不會為 Scenario 跑
 * long-call 分析，所以無論怎麼調整候選判別，真實 App 導覽路徑今天都
 * 走不到 Long Call 模式——不是本輪任何一張票能單獨解開的範圍。Long
 * Call 版型的渲染邏輯已在 Vitest 元件測試（`IvHistory.test.tsx`／
 * `IvTrend.test.tsx` 直接餵單腳 `legs` prop）驗證過，那是目前唯一構造
 * 得出這個狀態的層級；E2E 這裡只驗證真實 App 導覽路徑實際會走到的
 * Spread 模式（買／賣腿都在）。
 *
 * **回應形狀（HIVT-04／05 之後）**：不再有共用的 `points`／
 * `metrics.{buy,sell,atm}_iv`——Normalized Skew 家族只剩
 * `normalized_skew_points`／`metrics.normalized_skew`；買／賣腿改成
 * `legs.buy`／`legs.sell` 兩份各自獨立的 exact-contract 序列
 * （`src/IvTrend.tsx`），每一份自己的 `points`／`moving_average`／
 * `bollinger_upper`／`bollinger_lower`／`current_percentile`／
 * `current_zscore`／`delta_4w`／`observation_count`／`history_span_days`／
 * `status`／`note`。兩個家族的假資料因此分開建構，不再共用同一組
 * `points`。
 */

/** 貼近真實密度（引擎 `sampling_schedule` 全年約 55–75 點），不是隨便
 *  湊一個「夠多」的數字——250 點塞進一張手機寬度的走勢圖，相鄰資料點
 *  的可點擊圓圈會嚴重疊在一起，連自動化都點不準特定的那一個，這不是
 *  測試技巧問題，是真實使用者在窄螢幕上也會遇到的密度問題。日期用
 *  單調遞增、彼此不重複的序列（真實觀測本來就是逐日累積，不會重複）。 */
function ivDates() {
  const start = new Date("2025-08-15T00:00:00Z");
  return Array.from({ length: 66 }, (_, i) => {
    const d = new Date(start);
    d.setUTCDate(d.getUTCDate() + Math.round(i * 365 / 65));
    return d.toISOString().slice(0, 10);
  });
}

/** Normalized Skew 家族自己的一年走勢圖資料（(tenor,delta) 逐日重錨定，
 *  `IvHistory.tsx` 頭條）。 */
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

/** 一隻腳（買腿或賣腿）的完整 exact-contract 歷史 IV（`legs.buy`／
 *  `legs.sell`，HIVT-02／03／#153／#154）。預設值對齊舊版 `buy_iv` 那組
 *  假資料（percentile 0.41、Δ4w -0.012），呼叫端只需要覆寫 `contract`
 *  跟少數幾個要驗證的欄位。 */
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

/** 完全沒有歷史觀測的那隻腳——`points` 等序列全空、統計量全 `null`，
 *  誠實對應「沒有可比較觀測」這個狀態（不是把 `legHistoricalIv()` 的
 *  假資料留著只清掉統計量，那樣走勢圖還是畫得出來，測不到真正的
 *  「沒有東西可畫」）。 */
function emptyLegHistoricalIv(overrides: Record<string, unknown> = {}) {
  return legHistoricalIv({
    points: [], moving_average: [], bollinger_upper: [], bollinger_lower: [],
    current_percentile: null, current_zscore: null, delta_4w: null,
    observation_count: 0, history_span_days: 0,
    ...overrides,
  });
}

/** 一份「一切正常」的完整 Historical IV 回應。2026-09-09 Owner 裁示
 *  （Vertical「貴不貴」整塊退場）後這塊卡片只服務單腿候選，因此預設
 *  只有買腿；`normalized_skew_points`／`metrics` 是後端契約仍然回傳的
 *  欄位（後端本輪未動），保留在這裡正好可以驗「就算回應帶了它，畫面
 *  也不該冒出 Normalized Skew」。個別測試需要 diagnostics events／
 *  partial 資料時，直接展開這個物件覆寫要驗的欄位即可。 */
function fullIvResponse(overrides: Record<string, unknown> = {}) {
  const skewPoints = normalizedSkewPoints();
  return {
    candidate_key: "k", status: "ok",
    normalized_skew_points: skewPoints,
    metrics: { normalized_skew: normalizedSkewMetric(skewPoints) },
    observations: skewPoints.length, note: null,
    diagnostics: { correlation_id: "cid-e2e", events: [] },
    legs: { buy: legHistoricalIv() },
    // T11（#194，兩段式補建 P3-a）：既有測試絕大多數不關心這個欄位，
    // 預設「今天已經補過」——不會意外觸發本輪新增的補建 POST。
    backfill_pending: false,
    ...overrides,
  };
}

async function routeDetailWithIv(page: import("@playwright/test").Page,
                                 enabled: boolean,
                                 role: "normal" | "superuser" | "superadmin" = "superuser") {
  await routeLibrary(page, libraryRow(), sampleLongCall);
  // AUTH-06（#313）：`IvHistory.tsx` 現在疊了第三道角色閘門（#298／
  // #311），在既有的 `enabled`／`legs.length` 兩道之上——這裡預設
  // `superuser`，讓既有那批只測 #126 兩道閘門的測試維持原本行為，不
  // 需要逐一改動；本輪新增的角色可見度測試才會顯式傳 `"normal"`。
  await page.route("**/api/auth/status",
    (route) => route.fulfill({ json: { role } }));
  const ivCalls: string[] = [];
  await page.route("**/api/settings", (route) =>
    route.fulfill({ json: { historical_iv_enabled: enabled } }));
  await page.route("**/api/scenarios/*/iv-history*", (route) => {
    ivCalls.push(route.request().url());
    return route.fulfill({ json: fullIvResponse() });
  });
  return ivCalls;
}

/** 點開 Advanced／Diagnostics 收合區（SIG-02／#173）——z-score 文字、
 *  Normalized Skew 整組、inline diagnostics 都收在裡面，預設收合時對
 *  Playwright 是真正的 `display: none`（不像 jsdom 那樣忽略），既有
 *  測試裡驗這些內容可見，都得先點開才看得到。 */
async function openAdvanced(block: import("@playwright/test").Locator) {
  await block.getByText("Advanced／Diagnostics").click();
}

/** 一隻掛牌不滿一年的腿——`spanDays` 天前才有第一筆觀測，日期陣列本身
 *  真的只跨那麼長（不是掛著一個大陣列只改 `history_span_days` 這個
 *  數字充數）。`history_span_days` 直接從產生出來的日期陣列頭尾反推，
 *  跟 `observation_count` 一樣是「這批假資料自己量出來的」，不是另外
 *  手動湊的常數——HIVT-07／#158 明文要求這裡不能只換 caption 文字（見
 *  票上 Scope 第 2 點）。觀測數固定在 5～20 筆之間：太少會落進
 *  `IV_TREND_MIN_OBSERVATIONS_FOR_BANDS` 門檻讓 MA／帶整段 unavailable
 *  （這不是本測試要驗的東西），太多則跟真實密度脫節。 */
function partialHistoryLeg(spanDays: number,
                           overrides: Record<string, unknown> = {}) {
  const end = new Date("2026-08-16T00:00:00Z");
  const count = Math.max(5, Math.min(20, Math.round(spanDays / 7) + 1));
  const dates = Array.from({ length: count }, (_, i) => {
    const d = new Date(end);
    d.setUTCDate(d.getUTCDate() - spanDays + Math.round(i * spanDays / (count - 1)));
    return d.toISOString().slice(0, 10);
  });
  const actualSpanDays = Math.round(
    (new Date(dates[dates.length - 1]).getTime() - new Date(dates[0]).getTime())
    / 86_400_000);
  const points = dates.map((date, i) => ({ date, iv: 0.20 + (i % 5) * 0.005 }));
  return legHistoricalIv({
    points,
    moving_average: statSeries(dates, 0.205),
    bollinger_upper: statSeries(dates, 0.23),
    bollinger_lower: statSeries(dates, 0.18),
    observation_count: points.length,
    history_span_days: actualSpanDays,
    ...overrides,
  });
}

/** 只給單腳（買腿）掛部分歷史的分析頁 route——涵蓋時間／觀測筆數這幾張
 *  測試只在乎買腿卡片本身的呈現，賣腿沿用一般完整歷史即可，不需要每個
 *  案例都重新建構整份 spread 回應。 */
async function routePartialHistory(
  page: import("@playwright/test").Page,
  buyLeg: ReturnType<typeof legHistoricalIv>,
) {
  await routeLibrary(page, libraryRow(), sampleLongCall);
  await page.route("**/api/auth/status",
    (route) => route.fulfill({ json: { role: "superuser" } }));
  await page.route("**/api/settings", (route) =>
    route.fulfill({ json: { historical_iv_enabled: true } }));
  await page.route("**/api/scenarios/*/iv-history*", (route) =>
    route.fulfill({ json: fullIvResponse({ legs: { buy: buyLeg } }) }));
}

test("Historical IV 未解鎖：分析頁完全沒有這個模組，也不發任何 IV 請求（#126）",
   async ({ page }) => {
  const ivCalls = await routeDetailWithIv(page, false);
  await page.goto("/#/s/s1");

  // 頁面其餘部分照常渲染——閘門只擋這一塊
  await expect(page.getByText("劇本主圖")).toBeVisible();
  // 這一塊連節點都沒有：不是空卡片、不是「尚未啟用」提示
  await expect(page.getByText("IV 相對位置")).toHaveCount(0);
  await expect(page.getByText("Normalized Skew")).toHaveCount(0);
  expect(ivCalls).toEqual([]);
});

test("Historical IV 解鎖：單腿候選一張逐腿卡為主要內容；Normalized Skew 已隨" +
     "2026-09-09 Owner 裁示整塊退場，連 Advanced 裡都不再出現（#114／HIVT-05／" +
     "SIG-02／#173）",
   async ({ page }) => {
  await routeDetailWithIv(page, true);
  await page.goto("/#/s/s1");

  const block = page.locator(".iv-history");
  await expect(block).toBeVisible();
  // 單腿候選只有一張逐腿卡（無「買腿」／「賣腿」標籤），是主要內容，
  // 不必展開任何東西就看得到。
  await expect(block.locator(".iv-trend-card")).toHaveCount(1);
  await expect(block.getByText(/第 41 百分位/)).toBeVisible();

  // Normalized Skew／Spread IV Gap 整組已退場——展開 Advanced 之後同樣
  // 一個字都不該出現（裁示明文不接受「用 Advanced 降級留下半套指標」）。
  await openAdvanced(block);
  await expect(block).not.toContainText(/Normalized Skew|Spread IV Gap|偏斜/);

  // 現值一律用 `.iv-value-primary`——單腿候選只剩這一個。
  const primarySizes = await block.locator(".iv-value-primary").evaluateAll(
    (els) => els.map((el) => parseFloat(getComputedStyle(el).fontSize)));
  expect(primarySizes).toHaveLength(1);

  // #135 曾要求這一區「壓到合理最低」（門檻曾是 60% 視窗高）；本輪
  // （spec #137／#140）需求方明確改裁示「走勢圖為主體」，三張真正的
  // 走勢圖取代 18px sparkline，這個區塊因此**理應**比 #135 那版更高
  // ——這不是需要修的迴歸，是新裁示要的樣子（#140 施工中確認：門檻
  // 放寬到接近整頁高度）。這裡只守一個很寬鬆的上限，抓的是「SVG 沒有
  // 隨容器縮放、整張圖用原始 viewBox 像素數硬畫」這種真正的破版，不是
  // 卡住這次刻意做大的正常尺寸。
  //
  // 門檻本身在 HIVT-05（#156）後又往上調過一次：買／賣腿卡片
  // （`.iv-trend-card`）比舊版的次層 `.iv-metric` 內容更豐富——現值→
  // 走勢圖→百分位／Z-score／Δ4w／涵蓋時間共四行 caption，兩張腿卡疊
  // 起來比舊版「兩腿共用一份 reanchored 資料、擠在雙欄 grid 裡各一行
  // 摘要」明顯高上不少（實測約 1.85 倍視窗高），這同樣是新設計刻意
  // 的結果（每隻腳都是獨立完整呈現，不是頭條的縮寫附屬），不是需要
  // 修的迴歸，因此把上限一併放寬，留給真正的破版足夠的容錯空間。
  const box = (await block.boundingBox())!;
  expect(box.height).toBeLessThan(page.viewportSize()!.height * 2.5);
});

test("Historical IV：一年走勢圖在手機 viewport 完整可讀、寬度貼齊卡片（#140／#141）",
   async ({ page }) => {
  await routeDetailWithIv(page, true);
  await page.goto("/#/s/s1");

  const block = page.locator(".iv-history");
  await expect(block).toBeVisible();

  // 幾何驗證，不是文字存在性或 isVisible()（QA-FIX-1／QA-FIX-4 教訓）：
  // 走勢圖要真的畫在卡片內、寬度貼近卡片寬度——不是被裁切、也不是縮成
  // 一個看不出路徑的小點。
  const chart = block.locator(".iv-trend-chart").first();
  await expect(chart).toBeVisible();
  const chartBox = (await chart.boundingBox())!;
  const cardBox = (await block.boundingBox())!;
  expect(chartBox.width).toBeGreaterThan(cardBox.width * 0.8);
  expect(chartBox.x).toBeGreaterThanOrEqual(cardBox.x - 1);
  expect(chartBox.x + chartBox.width).toBeLessThanOrEqual(cardBox.x + cardBox.width + 1);
  // 有實際高度可畫路徑——不是塌成一條線（走勢圖為主體的核心驗收）。
  expect(chartBox.height).toBeGreaterThan(30);

  // 2026-09-09 Owner 裁示：Vertical Spread 的「IV 相對位置」整塊退場，這塊卡片只服務單腿候選，
  // 因此整塊只剩逐腿卡片自己那一張走勢圖（原本是 Normalized Skew ＋
  // 買／賣腿共三張）。
  await expect(block.locator(".iv-trend-chart")).toHaveCount(1);
});

test("Historical IV：Δ4w 帶正負號與單位，跟 percentile／涵蓋時間同一套事實敘述（#140／HIVT-05）",
   async ({ page }) => {
  await routeDetailWithIv(page, true);
  await page.goto("/#/s/s1");

  const block = page.locator(".iv-history");
  // 逐腿卡片：delta_4w = -0.012 → 「-1.2 pts」（主要區塊，不必展開 Advanced）
  await expect(block.getByText(/4週 -1\.2 pts/)).toBeVisible();
  // Normalized Skew 的無因次 Δ4w（「+0.01」）已隨它整組退場，展開
  // Advanced 之後也不該出現。
  await openAdvanced(block);
  await expect(block.getByText(/4週 \+0\.01/)).toHaveCount(0);
});

test("Historical IV：手機點按圖表任意位置顯示 tooltip，位置落在走勢圖範圍內" +
     "（#140／#141；整張圖是單一 scrubber 介面，需求方 2026-08-22 反饋——" +
     "不再要求使用者精準點中某顆逐點命中圓點）",
   async ({ page }) => {
  await routeDetailWithIv(page, true);
  await page.goto("/#/s/s1");

  const chart = page.locator(".iv-history .iv-trend-chart").first();
  await expect(chart).toBeVisible();
  await expect(chart.getByRole("button")).toHaveCount(0);

  // 點在圖表任意位置（預設中心點）就該找到最近的資料點，不必點準
  // 哪一顆隱形圓點。
  await chart.click();
  const tooltip = chart.locator(".chart-tooltip");
  await expect(tooltip).toBeVisible();

  // 幾何驗證：tooltip 落在走勢圖的座標範圍內，不是飄到卡片外面。
  const tooltipBox = (await tooltip.boundingBox())!;
  const chartBox = (await chart.boundingBox())!;
  expect(tooltipBox.x).toBeGreaterThanOrEqual(chartBox.x - 1);
  expect(tooltipBox.x + tooltipBox.width)
    .toBeLessThanOrEqual(chartBox.x + chartBox.width + 1);
});

test("Historical IV 今日額度用完：percentile／Δ4w 照樣顯示，只多一行附加說明（#133／#140）",
   async ({ page }) => {
  // 需求方 2026-08-12 二次修正：backfill 狀態（今天補不補得動）跟資料
  // 能不能看是兩件事——quota 不再讓整塊變成「不畫百分位」的短訊息卡，
  // 已快取的觀測算出的 percentile／Δ4w 照常顯示。2026-09-09 Owner 裁示
  // 之後 Normalized Skew 家族整組退場，這條斷言因此改掛在逐腿
  // exact-contract 家族自己的 `status` 上——同一個產品保證，換成它現在
  // 唯一還在畫面上的載體。
  await routeLibrary(page, libraryRow(), sampleLongCall);
  // AUTH-06（#313）：`IvHistory.tsx` 疊了角色閘門，這裡模擬已登入
  // Super User——這批既有測試驗的是 IV 卡片本身的呈現，不是登入
  // 流程，角色只要 >= superuser 即可。
  await page.route("**/api/auth/status",
    (route) => route.fulfill({ json: { role: "superuser" } }));
  await page.route("**/api/settings", (route) =>
    route.fulfill({ json: { historical_iv_enabled: true } }));
  await page.route("**/api/scenarios/*/iv-history*", (route) =>
    route.fulfill({ json: fullIvResponse({
      legs: { buy: legHistoricalIv({
        status: "quota", note: "Market Data App 今日額度已用完" }) },
    }) }));

  await page.goto("/#/s/s1");

  const block = page.locator(".iv-history");
  await expect(block).toBeVisible();
  await expect(block.getByText(/今日 API 額度已用完/)).toBeVisible();

  // percentile 沒有被藏起來。
  await expect(block.getByText(/第 41 百分位/)).toBeVisible();
  // Δ4w 同樣不受 backfill 狀態影響。
  await expect(block.getByText(/4週 -1\.2 pts/)).toBeVisible();
  // 走勢圖也照樣畫得出來，不是空白。
  await expect(block.locator(".iv-trend-chart")).toHaveCount(1);

  // 主分析頁其餘部分照常
  await expect(page.getByText("劇本主圖")).toBeVisible();
});

test("Historical IV 兩段式補建（T11／#194，P3-a）：backfill_pending 觸發" +
     "補建端點，完成後自動重抓補全，卡片期間標「歷史資料補建中」",
   async ({ page }) => {
  await routeLibrary(page, libraryRow(), sampleLongCall);
  // AUTH-06（#313）：`IvHistory.tsx` 疊了角色閘門，這裡模擬已登入
  // Super User——這批既有測試驗的是 IV 卡片本身的呈現，不是登入
  // 流程，角色只要 >= superuser 即可。
  await page.route("**/api/auth/status",
    (route) => route.fulfill({ json: { role: "superuser" } }));
  await page.route("**/api/settings", (route) =>
    route.fulfill({ json: { historical_iv_enabled: true } }));

  // 第一次 GET 帶著上一輪的舊資料＋`backfill_pending: true`；補建完成
  // 後前端會重抓一次，這次回應換成補全後的新資料（逐腿百分位 41→66，
  // 驗證畫面真的換新，不是原地不動——原本用的 `observations` 屬於已經
  // 退場的 Normalized Skew 家族，畫面上讀不到了）。
  let ivCallCount = 0;
  await page.route("**/api/scenarios/*/iv-history*", (route) => {
    ivCallCount += 1;
    return route.fulfill({ json: fullIvResponse({
      backfill_pending: ivCallCount === 1,
      legs: { buy: legHistoricalIv(
        { current_percentile: ivCallCount === 1 ? 0.41 : 0.66 }) },
    }) });
  });

  // 更具體的路徑（含 `/backfill` 這個額外路徑段）晚註冊、優先匹配
  // ——Playwright glob 的 `*` 不吃路徑分隔符，上面 `iv-history*` 這條
  // 本來就匹配不到 `/iv-history/backfill`（既有教訓，見本檔多處
  // `*` 尾綴慣例），這裡明確再獨立掛一條，不依賴匹配順序僥倖成立。
  const backfillCalls: string[] = [];
  await page.route("**/api/scenarios/*/iv-history/backfill*", async (route) => {
    expect(route.request().method()).toBe("POST");
    backfillCalls.push(route.request().url());
    // 刻意延遲：真實 backfill 會真的花時間打 vendor，這裡給一個短暫
    // 延遲，讓「補建中」這個中間狀態有機會被斷言到，不是瞬間完成、
    // 從沒真正可觀察過。
    await new Promise((r) => setTimeout(r, 400));
    return route.fulfill({ json: {
      outcome: "ok", note: null,
      diagnostics: { correlation_id: "cid-e2e-backfill", events: [] },
    } });
  });

  await page.goto("/#/s/s1");

  const block = page.locator(".iv-history");
  await expect(block).toBeVisible();
  // 補建進行中：卡片上有一句話說明，且舊資料仍然完整可看——不是整塊
  // 清空等新資料。
  await expect(block.getByText("歷史資料補建中……")).toBeVisible();
  await expect(block.getByText(/第 41 百分位/)).toBeVisible();

  // 補建結束後自動重抓：說明文字消失，畫面換成新一輪回應的數字。
  await expect(block.getByText("歷史資料補建中……")).toHaveCount(0);
  await expect(block.getByText(/第 66 百分位/)).toBeVisible();
  expect(backfillCalls).toHaveLength(1);
  expect(backfillCalls[0]).toContain("/iv-history/backfill");
});

test("Historical IV 完全沒有可比較觀測：誠實顯示沒有歷史資料，不硬湊（#133／#140／HIVT-05）",
   async ({ page }) => {
  // 2026-09-09 Owner 裁示後畫面上只剩逐腿 exact-contract 家族，「完全
  // 沒有觀測」因此就是這隻腳沒有觀測。
  await routeLibrary(page, libraryRow(), sampleLongCall);
  // AUTH-06（#313）：`IvHistory.tsx` 疊了角色閘門，這裡模擬已登入
  // Super User——這批既有測試驗的是 IV 卡片本身的呈現，不是登入
  // 流程，角色只要 >= superuser 即可。
  await page.route("**/api/auth/status",
    (route) => route.fulfill({ json: { role: "superuser" } }));
  await page.route("**/api/settings", (route) =>
    route.fulfill({ json: { historical_iv_enabled: true } }));
  await page.route("**/api/scenarios/*/iv-history*", (route) =>
    route.fulfill({ json: fullIvResponse({
      legs: { buy: emptyLegHistoricalIv() } }) }));

  await page.goto("/#/s/s1");

  const block = page.locator(".iv-history");
  await expect(block).toBeVisible();
  await expect(block.getByText("沒有歷史資料").first()).toBeVisible();
  // 沒有觀測就沒有東西可畫——走勢圖不畫，不是空白外框。
  await expect(block.locator(".iv-trend-chart")).toHaveCount(0);
  // 逐腿卡片是 HIVT-03（#154）明文要求的逐項 graceful
  // degradation——`IvTrend.tsx` 每一項（百分位／Z-score／Δ4w）各自
  // 印出「百分位：沒有歷史資料」「Z-score：觀測數不足」「4週 —」，
  // 字面上本來就會出現「百分位」「Z-score」「4週」這些詞——這不是舊版
  // 「整塊被沒有資料取代掉」的邏輯，是新版刻意的逐項誠實呈現，所以
  // 這裡改成鎖定「有沒有捏造出帶正負號或具體百分位數字的假讀數」，
  // 而不是鎖定這些欄位名稱字面本身是否出現。
  await expect(block).not.toContainText(/第 \d+ 百分位/);
  await expect(block).not.toContainText(/Z-score [+\-]/);
  await expect(block).not.toContainText(/4週 [+\-]\d/);
  await expect(page.getByText("劇本主圖")).toBeVisible();
});

/* ---------- HIVT-07（#158）全面回歸／E2E 最終驗收：補齊 spec #151
   34 項 User Stories／Implementation Decisions 裡，既有 75 條 E2E 尚未
   逐一肉眼可見驗證到的幾個缺口。 ---------- */

test("Historical IV：掛牌僅約 3 週的合約，涵蓋時間如實顯示「近 3 週」，不是" +
     "「近 1 個月」也不是「近 1 年」（HIVT-07／#158，story #5／#6）",
   async ({ page }) => {
  const leg = partialHistoryLeg(21);
  await routePartialHistory(page, leg);
  await page.goto("/#/s/s1");

  const block = page.locator(".iv-history");
  const buyCard = block.locator(".iv-trend-card");
  await expect(buyCard.getByText(
    new RegExp(`近 3 週・${leg.observation_count} 個觀測`))).toBeVisible();
  await expect(buyCard.getByText(/近 1 個月/)).toHaveCount(0);
  await expect(buyCard.getByText(/近 1 年/)).toHaveCount(0);
});

test("Historical IV：掛牌約 5 個月的合約，涵蓋時間如實顯示「近 5 個月」" +
     "（HIVT-07／#158，story #5／#6）",
   async ({ page }) => {
  const leg = partialHistoryLeg(150);
  await routePartialHistory(page, leg);
  await page.goto("/#/s/s1");

  const block = page.locator(".iv-history");
  const buyCard = block.locator(".iv-trend-card");
  await expect(buyCard.getByText(
    new RegExp(`近 5 個月・${leg.observation_count} 個觀測`))).toBeVisible();
  await expect(buyCard.getByText(/近 1 年/)).toHaveCount(0);
});

test("Historical IV：掛牌約 11 個月的合約，涵蓋時間如實顯示「近 11 個月」，" +
     "不會被籠統講成「近 1 年」——這正是需求方在票上點名的驗收陷阱" +
     "（HIVT-07／#158，story #5／#6）",
   async ({ page }) => {
  const leg = partialHistoryLeg(330);
  await routePartialHistory(page, leg);
  await page.goto("/#/s/s1");

  const block = page.locator(".iv-history");
  const buyCard = block.locator(".iv-trend-card");
  await expect(buyCard.getByText(
    new RegExp(`近 11 個月・${leg.observation_count} 個觀測`))).toBeVisible();
  // 修正前的 bug：`spanLabel()` 對 >=300 天一律回「近 1 年」，330 天
  // （11 個月，仍在 `IV_TREND_MAX_HISTORY_DAYS=365` 之內）會被錯誤地
  // 併入這個分支——這裡鎖死絕不能再回來。
  await expect(buyCard.getByText(/近 1 年/)).toHaveCount(0);
});

test("Historical IV：z-score／moving average／Bollinger 帶三項統計量在頁面上" +
     "真的可見（geometry／caption 斷言），不只 Vitest 元件測試覆蓋過" +
     "（HIVT-07／#158，story #8／#9／#10／#11／#12）",
   async ({ page }) => {
  await routeLibrary(page, libraryRow(), sampleLongCall);
  // AUTH-06（#313）：`IvHistory.tsx` 疊了角色閘門，這裡模擬已登入
  // Super User——這批既有測試驗的是 IV 卡片本身的呈現，不是登入
  // 流程，角色只要 >= superuser 即可。
  await page.route("**/api/auth/status",
    (route) => route.fulfill({ json: { role: "superuser" } }));
  await page.route("**/api/settings", (route) =>
    route.fulfill({ json: { historical_iv_enabled: true } }));
  const dates = ivDates();
  // 刻意用有斜率的序列，不是固定常數——固定值的移動平均線在圖上是一條
  // 完全水平的折線，bounding box 高度天生是 0，Playwright 的
  // `toBeVisible()` 對零面積元素判定不穩定，跟這條線「有沒有真的畫出來」
  // 是兩件事。有斜率才是這裡真正要驗的：線段確實佔有實際的寬與高。
  const slopedMa = dates.map((date, i) => ({ date, value: 0.19 + (i % 10) * 0.003 }));
  const slopedUpper = dates.map((date, i) => ({ date, value: 0.23 + (i % 10) * 0.003 }));
  const slopedLower = dates.map((date, i) => ({ date, value: 0.15 + (i % 10) * 0.003 }));
  await page.route("**/api/scenarios/*/iv-history*", (route) =>
    route.fulfill({ json: fullIvResponse({
      legs: {
        buy: legHistoricalIv({ moving_average: slopedMa,
          bollinger_upper: slopedUpper, bollinger_lower: slopedLower }),
      },
    }) }));

  await page.goto("/#/s/s1");

  const block = page.locator(".iv-history");
  await expect(block).toBeVisible();
  // z-score caption：逐腿卡片預設 current_zscore 是 0.3 → "+0.30"——
  // SIG-02（#173）後這一項搬進 Advanced，先展開才看得到。
  await openAdvanced(block);
  await expect(block.getByText(/Z-score \+0\.30/).first()).toBeVisible();

  // moving average／Bollinger band 是各自獨立的 SVG 元素，不是只靠
  // `.iv-trend-chart` 存在就能證明這兩條疊加序列真的畫出來了——各自量
  // 出實際佔用的寬／高都大於 0。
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

/* ---------- Inline diagnostics（DG-05／#148） ---------- */

test("Historical IV 請求失敗：頁面不 crash，精簡狀態列可見，可展開可收起（DG-05／#148）",
   async ({ page }) => {
  await routeLibrary(page, libraryRow(), sampleLongCall);
  // AUTH-06（#313）：`IvHistory.tsx` 疊了角色閘門，這裡模擬已登入
  // Super User——這批既有測試驗的是 IV 卡片本身的呈現，不是登入
  // 流程，角色只要 >= superuser 即可。
  await page.route("**/api/auth/status",
    (route) => route.fulfill({ json: { role: "superuser" } }));
  await page.route("**/api/settings", (route) =>
    route.fulfill({ json: { historical_iv_enabled: true } }));
  await page.route("**/api/scenarios/*/iv-history*", (route) =>
    route.fulfill({
      status: 502,
      headers: { "X-Correlation-Id": "cid-e2e-fail" },
      json: { detail: "額度用盡" },
    }));

  await page.goto("/#/s/s1");

  // 卡片本身仍在，頁面其餘部分照常——一個 enrichment 區塊的故障不
  // 拖垮整頁。
  await expect(page.getByText("劇本主圖")).toBeVisible();
  const block = page.locator(".iv-history");
  await expect(block).toBeVisible();

  const summary = block.getByText("Historical IV 資料取得失敗 · 查看詳情");
  await expect(summary).toBeVisible();

  const details = block.locator(".iv-diagnostics");
  const isOpen = () => details.evaluate(
    (el) => (el as HTMLDetailsElement).open);
  expect(await isOpen()).toBe(false);

  await summary.click();
  expect(await isOpen()).toBe(true);
  await expect(block.getByText(/cid-e2e-fail/)).toBeVisible();

  await summary.click();
  expect(await isOpen()).toBe(false);
});

test("Historical IV 200 但帶 warning events：一樣觸發診斷區塊，資料照常渲染（DG-05／#148）",
   async ({ page }) => {
  await routeLibrary(page, libraryRow(), sampleLongCall);
  // AUTH-06（#313）：`IvHistory.tsx` 疊了角色閘門，這裡模擬已登入
  // Super User——這批既有測試驗的是 IV 卡片本身的呈現，不是登入
  // 流程，角色只要 >= superuser 即可。
  await page.route("**/api/auth/status",
    (route) => route.fulfill({ json: { role: "superuser" } }));
  await page.route("**/api/settings", (route) =>
    route.fulfill({ json: { historical_iv_enabled: true } }));
  await page.route("**/api/scenarios/*/iv-history*", (route) =>
    route.fulfill({ json: fullIvResponse({
      diagnostics: { correlation_id: "cid-e2e-warn", events: [DIAG_EVENT_E2E] },
    }) }));

  await page.goto("/#/s/s1");

  const block = page.locator(".iv-history");
  await expect(block).toBeVisible();
  // 主要區塊（逐腿卡片）不必展開任何東西就照常渲染——診斷區塊是
  // additive，不是取代掉資料本身。
  await expect(block.locator(".iv-trend-card")).toHaveCount(1);
  // inline diagnostics 展開內容搬進 Advanced（SIG-02／#173），先展開
  // 才看得到。
  await openAdvanced(block);
  await expect(block.getByText("Historical IV 診斷資訊 · 查看詳情"))
    .toBeVisible();
  // 主資料已成功（逐腿卡片照常渲染）——不能出現誤導使用者以為主圖
  // 壞掉的「資料取得失敗」（需求方 2026-08-22 反饋）。
  await expect(block.getByText("Historical IV 資料取得失敗")).toHaveCount(0);
});

/* ---------- 固定版位＋Inline Diagnostics Copy 按鈕（QA 反饋，2026-08-16） ---------- */

test("手機版：Historical IV 卡片一開始就在，loading 時原位顯示骨架，資料回來後原位換成走勢圖" +
     "（不因 request 完成才決定要不要出現）", async ({ page }) => {
  await routeLibrary(page, libraryRow(), sampleLongCall);
  // AUTH-06（#313）：`IvHistory.tsx` 疊了角色閘門，這裡模擬已登入
  // Super User——這批既有測試驗的是 IV 卡片本身的呈現，不是登入
  // 流程，角色只要 >= superuser 即可。
  await page.route("**/api/auth/status",
    (route) => route.fulfill({ json: { role: "superuser" } }));
  await page.route("**/api/settings", (route) =>
    route.fulfill({ json: { historical_iv_enabled: true } }));

  // 卡在 pending，直到測試自己放行——這是唯一能穩定觀察到 loading
  // 這個瞬間狀態的辦法（沿用 Vitest 元件測試同一種手法）。
  let releaseIv!: () => void;
  const ivGate = new Promise<void>((resolve) => { releaseIv = resolve; });
  await page.route("**/api/scenarios/*/iv-history*", async (route) => {
    await ivGate;
    return route.fulfill({ json: fullIvResponse() });
  });

  await page.goto("/#/s/s1");

  // 卡片版位一開始就在，裡面是骨架，不是空白、也不是整塊還沒出現。
  const block = page.locator(".iv-history");
  await expect(block).toBeVisible();
  await expect(block.getByText("IV 相對位置")).toBeVisible();
  await expect(block.locator(".iv-skeleton")).toBeVisible();
  const cardCountDuringLoading = await page.locator(".card").count();

  releaseIv();
  // 骨架換成真正的主要內容（逐腿卡片，不必展開 Advanced 就看得到）。
  await expect(block.locator(".iv-trend-card")).toHaveCount(1);
  await expect(block.locator(".iv-skeleton")).toHaveCount(0);
  // 換成有資料的內容後，卡片總數沒有變化——不是骨架消失後又多長出一張。
  await expect(page.locator(".card")).toHaveCount(cardCountDuringLoading);
});

test("手機版：Inline Diagnostics 的 Copy 按鈕——版面順序、複製內容、收合展開行為" +
     "（DG-05／#148 延伸，QA 反饋 2026-08-16）", async ({ page }) => {
  await page.context().grantPermissions(["clipboard-read", "clipboard-write"]);
  await routeLibrary(page, libraryRow(), sampleLongCall);
  // AUTH-06（#313）：`IvHistory.tsx` 疊了角色閘門，這裡模擬已登入
  // Super User——這批既有測試驗的是 IV 卡片本身的呈現，不是登入
  // 流程，角色只要 >= superuser 即可。
  await page.route("**/api/auth/status",
    (route) => route.fulfill({ json: { role: "superuser" } }));
  await page.route("**/api/settings", (route) =>
    route.fulfill({ json: { historical_iv_enabled: true } }));
  await page.route("**/api/scenarios/*/iv-history*", (route) =>
    route.fulfill({ json: fullIvResponse({
      diagnostics: { correlation_id: "cid-e2e-copy", events: [DIAG_EVENT_E2E] },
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

  // 版面順序：Copy 按鈕在完整 diagnostic details 之前（需求方裁示
  // 「錯誤摘要 → Copy diagnostics 按鈕 → 下方完整 diagnostic details」）。
  const copyBox = (await copyButton.boundingBox())!;
  const fieldBox = (await fieldLabel.boundingBox())!;
  expect(copyBox.y).toBeLessThan(fieldBox.y);

  await copyButton.click();
  await expect(block.getByRole("button", { name: "已複製" })).toBeVisible();
  const copied = await page.evaluate(() => navigator.clipboard.readText());
  const parsed = JSON.parse(copied);
  expect(parsed.correlation_id).toBe("cid-e2e-copy");
  expect(parsed.events[0].event_id).toBe("evt-e2e-1");

  // 收合／展開行為保留。
  const details = block.locator(".iv-diagnostics");
  const isOpen = () => details.evaluate((el) => (el as HTMLDetailsElement).open);
  expect(await isOpen()).toBe(true);
  await summary.click();
  expect(await isOpen()).toBe(false);
});

/* ---------- 編輯劇本（#132） ---------- */

async function routeEditable(page: import("@playwright/test").Page) {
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
  return patched;
}

test("手機版：編輯劇本沿用同一張表單，標的反灰不可改（#132）", async ({ page }) => {
  await routeEditable(page);
  await page.goto("/");

  await page.getByRole("button", { name: /編輯 TLT/ }).click();
  await expect(page.getByText("編輯劇本")).toBeVisible();
  await expect(page.getByLabel("標的代號")).toHaveValue("TLT");
  await expect(page.getByLabel("標的代號")).toBeDisabled();
  await expect(page.getByLabel("目標價位")).toHaveValue("105");
});

test("手機版：編輯 → 儲存變更，卡片換成新目標價（#132）", async ({ page }) => {
  const patched = await routeEditable(page);
  await page.goto("/");

  await page.getByRole("button", { name: /編輯 TLT/ }).click();
  await page.getByLabel("目標價位").fill("120");
  await page.getByRole("button", { name: "儲存變更" }).click();

  await expect(page.getByText("編輯劇本")).toHaveCount(0);
  await expect(page.getByRole("listitem").first()).toContainText("120");
  // 走 PATCH，而且不帶 symbol
  expect(patched).toHaveLength(1);
  expect(patched[0]).not.toHaveProperty("symbol");
});

test("手機版：編輯 → 取消，原劇本完全不變、不寫入任何東西（#132）",
   async ({ page }) => {
  const patched = await routeEditable(page);
  await page.goto("/");

  await page.getByRole("button", { name: /編輯 TLT/ }).click();
  await page.getByLabel("目標價位").fill("999");
  await page.getByRole("button", { name: "取消" }).click();

  await expect(page.getByText("編輯劇本")).toHaveCount(0);
  await expect(page.getByRole("listitem").first()).toContainText("105");
  expect(patched).toEqual([]);
});

test("手機版：舊（pre-V2）劇本開編輯表單，checkbox 正確顯示已勾選、" +
   "不改動任何 checkbox 直接送出就能成功（REPAIR-02／#239 round trip " +
   "的前端半段）", async ({ page }) => {
  // Playwright 走的是 mock HTTP、不執行真正的 Python `_scenario_json()`
  // ——round trip 的後端半段（GET／refresh／refresh-run 對 legacy
  // 劇本正確正規化）由 `tests/test_strategy_family.py` 直接呼叫真正
  // 的後端證明。本測試假設後端已正規化（`GET /api/scenarios` 回傳的
  // `strategies` 一律是 family 代碼，見 mock 資料），驗證前端拿到這個
  // 值後的完整流程：checkbox 正確顯示已勾選 → 不改動任何東西直接按
  // 儲存 → PATCH 成功、表單關閉。
  const patched = await routeEditable(page);
  await page.goto("/");

  await page.getByRole("button", { name: /編輯 TLT/ }).click();
  await expect(page.getByText("編輯劇本")).toBeVisible();
  await expect(page.getByRole("checkbox", { name: "Vertical Spread" }))
    .toBeChecked();

  await page.getByRole("button", { name: "儲存變更" }).click();

  await expect(page.getByText("編輯劇本")).toHaveCount(0);
  expect(patched).toHaveLength(1);
  expect(patched[0].strategies).toEqual(["vertical-spread"]);
});

/* ---------- Strategy Family 勾選與 eligibility（T10／#227） ---------- */

test("手機版：建立劇本一個 family 都沒勾就送出，擋在前端並說明原因（T10／#227）",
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
  // V3.5（#483）：新建劇本預設全選——兩個 family 都看得到、都已勾選；使用者取消全選後才會擋下送出。
  await expect(page.getByRole("checkbox", { name: "Call / Put" })).toBeChecked();
  await expect(page.getByRole("checkbox", { name: "Vertical Spread" })).toBeChecked();
  await page.getByRole("button", { name: "取消全選" }).click();
  // V3.1（#421）：Butterfly 全站停用，建立表單沒有它。
  await expect(page.getByRole("checkbox", { name: "Butterfly" })).toHaveCount(0);

  await page.getByRole("button", { name: "建立", exact: true }).click();
  await expect(page.getByRole("alert")).toContainText("請至少勾選一個策略類型");
  // 仍在建立表單，沒有真的送出去。
  await expect(page.getByText(/還沒有劇本/)).toBeVisible();
  expect(postCount).toBe(0);
});

test("手機版：編輯表單顯示不可選的 family 與原因，checkbox 仍可勾選——" +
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

  // 目前勾選狀態預填正確。
  await expect(page.getByRole("checkbox", { name: "Vertical Spread" }))
    .toBeChecked();
  await expect(page.getByRole("checkbox", { name: "Call / Put" }))
    .not.toBeChecked();

  // 不可選的 family 有原因文字，checkbox 本身仍可互動（不是 disabled）。
  await expect(page.getByText(
    "這個策略家族目前還沒有任何已啟用的具體結構。")).toBeVisible();
  // 不可選只是說明，checkbox 仍可勾選（不做推薦／不推薦）；Butterfly 全站停用，沒有它。
  const singleBox = page.getByRole("checkbox", { name: /Call \/ Put/ });
  await expect(singleBox).toBeEnabled();
  await singleBox.check();
  await expect(singleBox).toBeChecked();
  await expect(page.getByRole("checkbox", { name: /Butterfly/ })).toHaveCount(0);

  // 只有事實陳述，沒有評語（AC 明文列出的禁詞）。
  for (const banned of ["推薦", "較適合", "Weak Fit"]) {
    await expect(page.getByText(banned)).toHaveCount(0);
  }
});

test("手機版：編輯可以增減 family，儲存後送出目前完整的勾選集合（T10／#227）",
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

test("手機版：全選一次勾起全部啟用的 family，已全選時再點同一顆按鈕即取消" +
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
  // V3.5（#483）：開啟時就是全選——按鈕文案是「取消全選」、兩個 checkbox 都已勾起。
  // `exact: true`：Playwright 對按鈕名稱是子字串比對，「全選」是
  // 「取消全選」的子字串，不指定 exact 會連後者一起比對到。
  await expect(page.getByRole("button", { name: "取消全選" })).toBeVisible();
  for (const label of ["Call / Put", "Vertical Spread"]) {
    await expect(page.getByRole("checkbox", { name: label })).toBeChecked();
  }

  // 已全選狀態下按鈕文案變成「取消全選」——同一顆按鈕、不是新增了一顆。
  await expect(page.getByRole("button", { name: "全選", exact: true }))
    .toHaveCount(0);
  await page.getByRole("button", { name: "取消全選" }).click();
  for (const label of ["Call / Put", "Vertical Spread"]) {
    await expect(page.getByRole("checkbox", { name: label })).not.toBeChecked();
  }

  // 全選後正常送出，後端收到全部啟用的 family 代碼。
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

/* ---------- T11（#229）：Strategy Family 分頁 ---------- */

/**
 * 手造一份包含兩個 family 的 view——真實契約樣本恆為單一策略，測不出
 * 分頁列與切換行為。champion（Vertical Spread）沿用契約樣本的完整
 * 候選（矩陣／腿位皆真實），Call / Put 那組另外拼一份較低報酬的單腿
 * 候選，確保冠軍固定停在 Vertical Spread（AC：卡片頭條＝跨 family
 * 冠軍，切換分頁不影響它）。
 */
function multiFamilyView() {
  const champKey = view.results[0].expiry_top10![0].candidate_keys[0];
  const champ = candOf(view, champKey);
  const buyLeg = champ.legs.find((l) => l.side === "buy");
  const lc = {
    ...champ, candidate_key: "lc-key", strategy: "long-call",
    baseline_return: 0.2, comparator: null, legs: [buyLeg],
  };
  return {
    ...view,
    results: [
      { strategy: "bear-put-spread", status: "skipped_direction", message: "跳過",
       n_qualified: 0, filter_report: null, filter_stages: [], quality_flags: [],
       pair_report: null, expiry_counts: [], expiry_top10: [], disclaimer_text: "" },
      ...view.results,
      { strategy: "long-call", status: "ok", message: "", n_qualified: 1,
       filter_report: { total: 1, passed: 1 }, filter_stages: [], quality_flags: [],
       pair_report: null,
       expiry_counts: [[view.baseline_expiry, 1]],
       expiry_top10: [{ expiry: view.baseline_expiry, candidate_keys: ["lc-key"] }],
       disclaimer_text: "" },
    ],
    candidate_pool: { ...view.candidate_pool, "lc-key": lc },
    family_eligibility: {
      "single-leg": { family: "single-leg", eligible: true, reason: null },
      "vertical-spread": { family: "vertical-spread", eligible: true, reason: null },
      "butterfly": { family: "butterfly", eligible: false,
                    reason: "這個策略家族目前還沒有任何已啟用的具體結構。" },
    },
  };
}

test("手機版：多 family 並存——分頁列出、預設打開冠軍所屬 family、切換分頁"
     + "只換排名內容不影響頭條（T11／#229，Call/Put 端到端可用）",
   async ({ page }) => {
  const row = { ...libraryRow(), strategies: ["single-leg", "vertical-spread"] };
  const multi = multiFamilyView();
  await routeLibrary(page, row);
  await page.route("**/api/scenarios/s1", (route) =>
    route.fulfill({ json: { ...row, latest_result: multi } }));

  await page.goto("/");
  await page.getByRole("link", { name: /XYZ/ }).click();
  await expect(page.getByText(/劇本主圖/)).toBeVisible();

  const tabs = page.getByRole("group", { name: "策略家族" });
  await expect(tabs.getByRole("button")).toHaveCount(2);
  await expect(tabs.getByRole("button", { name: "Vertical Spread" }))
    .toHaveAttribute("aria-pressed", "true");

  // 頭條（Hero 卡）固定顯示冠軍所屬 family——Vertical Spread（SW-10
  // 起 `Summary` 摘要卡已刪除，頭條顯示 family 層級，不是確切策略
  // 子類；確切子類「Bull Call Spread」仍在下面到期日排名表）。
  const hero = page.getByRole("region", { name: "劇本頭條" });
  await expect(hero.getByText(/劇本報酬 · Vertical Spread/)).toBeVisible();

  await tabs.getByRole("button", { name: "Call / Put" }).click();
  await expect(tabs.getByRole("button", { name: "Call / Put" }))
    .toHaveAttribute("aria-pressed", "true");
  // Long Call 到期日分組真的可看——這正是 AC「Call/Put 端到端可用」。
  await expect(page.getByText("Long Call").first()).toBeVisible();

  // 分頁切走了，頭條依然是冠軍，不隨分頁切換而改變。
  await expect(hero.getByText(/劇本報酬 · Vertical Spread/)).toBeVisible();
});

test("SW-10（#340，Owner 真機驗收）：手機詳細頁整頁順序——劇本主圖" +
     "（Heatmap）在 Family tabs／排名表之前，三價位階梯／進場面板緊接" +
     "在排名表之後，Historical IV 在進場面板之後；進場面板固定顯示冠軍，" +
     "切換 family 分頁零額外請求、頭條與進場面板都不變。OG-10（#327）" +
     "當時把 Family tabs 排在劇本主圖之前——查證後那次排序依據的是已" +
     "退休的 Obsidian Gold artifact，不是 Seed Warm Direction A——" +
     "Owner 真機驗收明文指出「第二區原本應該有最佳劇本熱力圖，目前" +
     "不見，這是內容缺失」，這裡把 Heatmap 排回第二眼就看得到的位置", async ({ page }) => {
  const row = { ...libraryRow(), strategies: ["single-leg", "vertical-spread"] };
  const multi = multiFamilyView();
  await routeLibrary(page, row);
  await page.route("**/api/scenarios/s1", (route) =>
    route.fulfill({ json: { ...row, latest_result: multi } }));
  await page.route("**/api/auth/status",
    (route) => route.fulfill({ json: { role: "superuser" } }));
  await page.route("**/api/settings", (route) =>
    route.fulfill({ json: { historical_iv_enabled: true } }));
  const ivCalls: string[] = [];
  await page.route("**/api/scenarios/*/iv-history*", (route) => {
    ivCalls.push(route.request().url());
    return route.fulfill({ json: { candidate_key: "none" } });
  });

  await page.goto("/");
  await page.getByRole("link", { name: /XYZ/ }).click();
  await expect(page.getByText(/劇本主圖/)).toBeVisible();

  // 區塊順序：劇本主圖（Heatmap）在 Family tabs（排名表所在）之前，
  // 進場面板緊接在排名表之後——冠軍是 Vertical Spread（兩腿），
  // Historical IV 因此不渲染（既有單腿限定守門，跟本票的位置重排是
  // 兩件事），順序驗證改用「原始資料（當次快照）」這張最後一張卡確認
  // 排在進場面板之後即可（原本這裡用的「Spread 淨成本走勢」隨該功能
  // 整個退休移除）。
  const chartY = (await page.getByText("劇本主圖").boundingBox())!.y;
  const tabsY = (await page.getByRole("group", { name: "策略家族" })
    .boundingBox())!.y;
  const entryPanelY = (await page.getByText("進場 · 以最差成交價計算")
    .boundingBox())!.y;
  const rawDataRowY = (await page.getByText("原始資料（當次快照）")
    .boundingBox())!.y;
  expect(chartY).toBeLessThan(tabsY);
  expect(tabsY).toBeLessThan(entryPanelY);
  expect(entryPanelY).toBeLessThan(rawDataRowY);

  // 進場面板固定顯示冠軍（真實契約樣本的 baseline 第 1 名候選，這裡
  // 動態取它的賣腿履約價，不手造假設值）——切到 Call / Put 分頁（Long
  // Call 單腿候選）後，進場面板逐字不變，跟頭條摘要卡同一條 QA1-06
  // 既有原則延伸到這個新面板；且分頁切換本身不打任何新請求（純記憶體
  // 內的既有候選池切換）。
  const champKey = view.results[0].expiry_top10![0].candidate_keys[0];
  const sellStrike = candOf(view, champKey).legs.find((l) => l.side === "sell")!.strike;
  const entryPanel = page.getByRole("heading", { name: "進場 · 以最差成交價計算" })
    .locator("xpath=..");
  await expect(entryPanel.getByText(new RegExp(`賣.*${sellStrike}`))).toBeVisible();

  const requestUrls: string[] = [];
  page.on("request", (req) => requestUrls.push(req.url()));
  await page.waitForLoadState("networkidle");
  requestUrls.length = 0;
  await page.getByRole("button", { name: "Call / Put" }).click();
  expect(requestUrls).toEqual([]);
  await expect(entryPanel.getByText(new RegExp(`賣.*${sellStrike}`))).toBeVisible();
  expect(ivCalls).toEqual([]);
});

test("手機版：不可選的 family 有分頁、點得進去看得到原因（T11／#229，facts-only）",
   async ({ page }) => {
  const row = { ...libraryRow(),
               strategies: ["single-leg", "vertical-spread", "butterfly"] };
  const multi = multiFamilyView();
  await routeLibrary(page, row);
  await page.route("**/api/scenarios/s1", (route) =>
    route.fulfill({ json: { ...row, latest_result: multi } }));

  await page.goto("/");
  await page.getByRole("link", { name: /XYZ/ }).click();
  await expect(page.getByText(/劇本主圖/)).toBeVisible();

  await page.getByRole("group", { name: "策略家族" })
    .getByRole("button", { name: "Butterfly" }).click();

  await expect(page.getByText("這個策略家族目前還沒有任何已啟用的具體結構。"))
    .toBeVisible();
});

/* ---------- T16（#232，Initial V2）：Butterfly 前端呈現，端到端 ---------- */

const butterflyKey = sampleCallFly.results[0].candidates[0];
const butterflyCand = sampleCallFly.candidate_pool[butterflyKey];

const rowCallFly = {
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
    baseline_return: butterflyCand.baseline_return,
    expiry: butterflyCand.legs[0].expiry,
    legs: butterflyCand.legs.map((l: any) =>
      ({ option_type: l.option_type, side: l.side, strike: l.strike,
        quantity: l.quantity })),
    strategy: "call-fly",
  },
};

async function routeButterflyDetail(page: import("@playwright/test").Page) {
  await page.route("**/api/scenarios", (route) => route.fulfill({ json: [rowCallFly] }));
  await page.route("**/api/scenarios/s1", (route) =>
    route.fulfill({ json: { ...rowCallFly, latest_result: sampleCallFly } }));
  await page.route("**/api/scenarios/refresh-run", (route) =>
    route.fulfill({ json: {
      results: [{ scenario_id: "s1", ok: true, row: rowCallFly }], remaining: [],
    } }));
  await page.route("**/api/scenarios/*/refresh", (route) =>
    route.fulfill({ json: rowCallFly }));
  // Historical IV **明確解鎖**（不是靠設定讀取失敗才鎖著）——這裡要
  // 證明的是「三腿候選結構上不支援，即使解鎖也不出現」，不是「反正
  // 沒設定所以看不到」那種偽陽性。角色也明確解鎖到 Super User——
  // `supportsIvHistory`（腿數）本來就獨立於角色閘門擋下這個案例，
  // 這裡補上純粹是避免測試對一個未攔截的路由發出真實網路請求。
  const ivCalls: string[] = [];
  await page.route("**/api/auth/status",
    (route) => route.fulfill({ json: { role: "superuser" } }));
  await page.route("**/api/settings", (route) =>
    route.fulfill({ json: { historical_iv_enabled: true } }));
  await page.route("**/api/scenarios/*/iv-history*", (route) => {
    ivCalls.push(route.request().url());
    return route.fulfill({ json: { candidate_key: butterflyKey } });
  });
  return ivCalls;
}

test("T16（#232）：Butterfly 三隻腿完整顯示，中腿口數看得出來——" +
     "候選標題與收合狀態的價格摘要都不漏任何一隻腿", async ({ page }) => {
  await routeButterflyDetail(page);
  await page.goto("/#/s/s1");

  await expect(page.getByText("買 100 / 賣 2×106 / 買 115").first()).toBeVisible();

  // 到期日結構的候選窄列：收合狀態下逐腿價格都看得到（不是只有兩腿）。
  const row = page.locator(".candidate").first();
  await expect(row).toContainText("買 $");
  await expect(row).toContainText("賣 2× $");
  await expect(row).toContainText("淨成本");
});

test("T16（#232）：Butterfly 兩個損益兩平點與獲利區間都在分析報告裡", async ({ page }) => {
  await routeButterflyDetail(page);
  await page.goto("/#/s/s1");

  await page.getByText("📄 分析報告").click();
  // OG-10（#327）起手機版新增的「進場」面板固定顯示同一組冠軍候選，
  // 也重用同一份 `RiskPayoff`（跟這裡的分析報告卡是同一份純函式、同一
  // 組候選，逐字印出同樣的 Breakeven／獲利區間／Max Loss 文字）——
  // 不縮小範圍的 `page.getByText` 會連帶命中那張卡，變成「找到多個」
  // 的假失敗。這裡縮小到「📄 分析報告」這張卡本身，跟桌面版既有測試
  // （`rightPanel.getByText`／`bottomTabs.getByText` 等）同一套「先
  // scope 到卡片再查」慣例，不是弱化斷言範圍。
  const reportCard = page.locator(".card").filter({ hasText: "📄 分析報告" }).first();
  const breakevenRow = reportCard.getByText("Breakeven", { exact: true }).locator("xpath=..");
  await expect(breakevenRow).toContainText(
    `$${butterflyCand.breakeven_points[0].toFixed(2)}`);
  await expect(breakevenRow).toContainText(
    `$${butterflyCand.breakeven_points[1].toFixed(2)}`);
  const regionRow = reportCard.getByText("獲利區間", { exact: true }).locator("xpath=..");
  await expect(regionRow).toContainText(
    `$${butterflyCand.profit_region[0].toFixed(2)}`);
  await expect(regionRow).toContainText(
    `$${butterflyCand.profit_region[1].toFixed(2)}`);

  // AC 明文性質：broken-wing 的 Max Loss 超過已付權利金，兩者不相等。
  const maxLossRow = reportCard.getByText("Max Loss / 股", { exact: true }).locator("xpath=..");
  await expect(maxLossRow).toContainText(
    `$${(butterflyCand.max_loss_per_contract / 100).toFixed(2)}`);
  await expect(maxLossRow).not.toContainText(
    `$${butterflyCand.natural_cost.toFixed(2)}`);
});

/* CLOSEOUT-004（PR #250 review Finding 1）：broken-wing Butterfly 的
   獲利區間單側無界。`profit_region`／`breakeven_points` 兩個欄位的值
   取自**同一份契約樣本裡真的存在**的那種候選（`call-fly|100|106|109`：
   左翼 6 寬、右翼 3 寬，K3 之外 payoff 恆為 3.00 而成本只有 1.74——
   漲多高到期時都還是賺），不是手捏的數字；套在既有那個已經跑得通的
   Butterfly 詳細頁 fixture 上，只換受測的這兩個欄位，其餘結構完全不
   動，把驗證範圍收斂到「這兩個值進到畫面會被講成什麼話」。 */
const UNBOUNDED_REGION = (() => {
  const real = sampleCallFly.candidate_pool["call-fly|100|106|109|2026-09-18"];
  return { profit_region: real.profit_region,
          breakeven_points: real.breakeven_points };
})();

test("CLOSEOUT-004（Finding 1）：獲利區間在上方沒有界的 Butterfly，分析報告" +
    "顯示「$X 以上」，不得出現不存在的上界、也不得說區間外無法獲利",
   async ({ page }) => {
  // 前提斷言：取來的真的是單側無界那種，否則下面驗的是別的東西。
  expect(UNBOUNDED_REGION.profit_region[1]).toBeNull();
  expect(UNBOUNDED_REGION.breakeven_points).toHaveLength(1);

  const view = {
    ...sampleCallFly,
    candidate_pool: {
      ...sampleCallFly.candidate_pool,
      [butterflyKey]: { ...butterflyCand, ...UNBOUNDED_REGION },
    },
  };
  await routeButterflyDetail(page);
  await page.route("**/api/scenarios/s1", (route) =>
    route.fulfill({ json: { ...rowCallFly, latest_result: view } }));
  await page.goto("/#/s/s1");

  await page.getByText("📄 分析報告").click();
  // OG-10（#327）：同一個理由，縮小到「📄 分析報告」卡本身，避開手機版
  // 新增「進場」面板也重用同一份 `RiskPayoff` 造成的文字重複（見上一條
  // 測試同樣的註解）。
  const reportCard = page.locator(".card").filter({ hasText: "📄 分析報告" }).first();
  const regionRow = reportCard.getByText("獲利區間", { exact: true }).locator("xpath=..");
  await expect(regionRow).toContainText(
    `$${UNBOUNDED_REGION.profit_region[0]!.toFixed(2)} 以上`);
  await expect(regionRow).toContainText("更高的標的價到期時一樣獲利");
  // 修正前這裡會是「$101.74 ~ $109.00（標的落在這個範圍內……）」——
  // 一個不存在的上界，加上一句對使用者的假話。
  await expect(regionRow).not.toContainText("~");
  await expect(regionRow).not.toContainText("落在這個範圍內");
});

test("T16（#232）：展開 Butterfly 候選看得到 Heatmap，且不觸發任何額外網路請求",
   async ({ page }) => {
  const requestUrls: string[] = [];
  page.on("request", (req) => requestUrls.push(req.url()));
  await routeButterflyDetail(page);
  await page.goto("/#/s/s1");
  await expect(page.getByRole("heading", { name: "到期日" })).toBeVisible();
  // Dev server（React StrictMode）會把初次掛載的 effect 重複觸發一次
  // ——`/api/settings` 等頁面載入本身就會發的請求可能還沒真的落定。
  // 等網路真的靜下來才歸零計數器，這樣「展開」這個動作本身有沒有多發
  // 請求的量測才不會被頁面載入尾聲的既有請求汙染成偽陽性。
  await page.waitForLoadState("networkidle");

  requestUrls.length = 0;   // 只在乎展開這個動作本身有沒有多發請求
  await page.locator(".candidate summary").first().click();

  await expect(page.locator(".candidate").first().locator("table")).toBeVisible();
  expect(requestUrls).toEqual([]);
});

test("T16（#232）：Butterfly 詳細頁不出現「IV 相對位置」——即使已解鎖，" +
     "這塊功能結構上只認得單腿與兩腿，一個 IV 請求都不發", async ({ page }) => {
  const ivCalls = await routeButterflyDetail(page);
  await page.goto("/#/s/s1");

  await expect(page.getByText("劇本主圖")).toBeVisible();   // 頁面其餘部分照常
  await expect(page.getByText("IV 相對位置")).toHaveCount(0);
  expect(ivCalls).toEqual([]);
});

test("OPTION-CHASER-CLOSEOUT-001：劇本庫卡片上 Butterfly champion 三腿" +
     "完整顯示，不會被壓成看起來像舊的兩腿 Vertical Spread", async ({ page }) => {
  await routeButterflyDetail(page);
  await page.goto("/#/");

  const card = page.getByRole("listitem").filter({ hasText: "XYZ" });
  // OPTION-CHASER-CLOSEOUT-002：卡片改用緊湊格式（見下一條測試），
  // 這裡改驗證「三腿的履約價都在」而不是逐字比對舊的完整格式字串
  // ——三腿沒被靜默丟掉，這條測試原本要守的事依然成立。
  await expect(card).toContainText("100");
  await expect(card).toContainText("106");
  await expect(card).toContainText("115");
});

test("OPTION-CHASER-CLOSEOUT-002：劇本庫卡片上 Butterfly champion 顯示緊湊格式" +
     "「Butterfly 100 / 106 / 115」，不出現完整格式的買賣方向與口數",
   async ({ page }) => {
  await routeButterflyDetail(page);
  await page.goto("/#/");

  const card = page.getByRole("listitem").filter({ hasText: "XYZ" });
  await expect(card).toContainText("Butterfly 100 / 106 / 115");
  await expect(card).not.toContainText("Call Butterfly");
  await expect(card).not.toContainText("2×106");

  // 不換行、不增加卡片高度：這件事本身由既有 CSS
  // （`.compact-strategy` 的 `white-space: nowrap` + `overflow:
  // hidden` + `text-overflow: ellipsis`，本票未觸碰）結構性保證，
  // 不隨這裡放的文字內容而改變——真正要驗證的是文字內容本身換成了
  // 緊湊格式，上面兩條 `toContainText`／`not.toContainText` 已經做到。
  // 手機卡片寬度足夠讓緊湊格式完整放下，這裡量卡片高度沒有被撐大，
  // 對照展開一個一般 Vertical Spread 候選的既有卡片高度基準
  // （#82／#108 既有測試已建立的密度規則）。
  const cardBox = (await card.boundingBox())!;
  expect(cardBox.height).toBeLessThan(120);
});

/* ---------- T17（#234，Initial V2）：持平劇本（target_price == spot），
   端到端 ---------- */

/** 目前劇本方向為「持平」時的真實後端訊息（`option_chaser.models.
 *  family_eligibility()`／`service._skip_message()` 逐字複製，非湊字）。 */
const FLAT_SKIP_MESSAGE =
  "目前劇本方向為「持平」，因此未執行 Long Call、Long Put、Bull Call " +
  "Spread、Bear Put Spread。可改選 Call Butterfly、Put Butterfly。";
const FLAT_INELIGIBLE_REASON =
  "目前劇本方向為「持平」，這個策略家族底下已啟用的策略都不適用這個方向。";

function flatSkippedResult(strategy: string) {
  return {
    strategy, status: "skipped_direction", message: FLAT_SKIP_MESSAGE,
    n_qualified: 0, filter_report: null, filter_stages: [], quality_flags: [],
    pair_report: null, expiry_counts: [], expiry_top10: [], disclaimer_text: "",
  };
}

/** 持平劇本（`target_price === spot`）的詳細頁回應——沿用 T16 既有的
 *  真實 Butterfly 契約樣本（`sampleCallFly`），只補上另外四個 subtype
 *  被方向閘門擋下的 `skipped_direction` 結果與對應的 `family_
 *  eligibility`，不手造假的候選內容。 */
function flatMultiFamilyView() {
  return {
    ...sampleCallFly,
    params: { ...sampleCallFly.params, target_price: sampleCallFly.meta.spot },
    results: [
      flatSkippedResult("long-call"), flatSkippedResult("long-put"),
      flatSkippedResult("bull-call-spread"), flatSkippedResult("bear-put-spread"),
      ...sampleCallFly.results,
    ],
    family_eligibility: {
      "single-leg": { family: "single-leg", eligible: false,
                     reason: FLAT_INELIGIBLE_REASON },
      "vertical-spread": { family: "vertical-spread", eligible: false,
                          reason: FLAT_INELIGIBLE_REASON },
      "butterfly": { family: "butterfly", eligible: true, reason: null },
    },
  };
}

test("T17（#234）：建立持平劇本（目標價＝現價）全程不被拒絕；舊結果裡的 " +
     "Butterfly 候選仍可讀，Call/Put 與 Vertical Spread 顯示不可選並說明原因",
   async ({ page }) => {
  const flatSpot = sampleCallFly.meta.spot;   // 100.0
  const flatView = flatMultiFamilyView();
  const created = {
    ...sampleRow, id: "s1", symbol: "XYZ",
    target_price: flatSpot, target_month: "2026-10",
    strategies: ["single-leg", "vertical-spread", "butterfly"],
    latest_analyzed_at: null, best_return: null,
  };

  await page.route("**/api/scenarios", (route) =>
    route.request().method() === "POST"
      ? route.fulfill({ status: 201, json: created })
      : route.fulfill({ json: [] }));
  // 建立劇本只刷新該新劇本（P4-b，既有規則）——批次端點回這一筆真的
  // 分析完成的結果，不是留白。
  await page.route("**/api/scenarios/refresh-run", (route) =>
    route.fulfill({ json: {
      results: [{ scenario_id: "s1", ok: true, row: {
        ...created, latest_analyzed_at: "2026-10-16T21:30:00-04:00",
        best_return: butterflyCand.baseline_return,
      } }],
      remaining: [],
    } }));
  await page.route("**/api/scenarios/s1", (route) =>
    route.fulfill({ json: { ...created, latest_result: flatView } }));

  await page.goto("/");
  await page.getByRole("button", { name: "＋ 建立劇本" }).click();
  await page.getByLabel("標的代號").fill("xyz");
  // AC 明文：不為持平劇本新增任何使用者輸入欄位——目標價位就是
  // 現價本身，走既有的純數字輸入欄位，沒有任何專屬互動。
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

  // 建立没被拒絕——劇本卡片真的出現在清單上。
  const card = page.getByRole("listitem").filter({ hasText: "2026-10" });
  await expect(card.getByText("XYZ", { exact: true })).toBeVisible();

  await page.getByRole("link", { name: /XYZ/ }).click();
  await expect(page.getByText(/劇本主圖/)).toBeVisible();
  // 頭條（唯一產生候選的 family）就是 Butterfly 冠軍——三隻腿完整顯示。
  await expect(page.getByText("買 100 / 賣 2×106 / 買 115").first())
    .toBeVisible();

  const tabs = page.getByRole("group", { name: "策略家族" });
  await expect(tabs.getByRole("button")).toHaveCount(3);
  await expect(tabs.getByRole("button", { name: "Butterfly" }))
    .toHaveAttribute("aria-pressed", "true");   // 預設打開冠軍所屬 family

  // FamilyTabs 的既有優先序（T11／#229）：這個 family 底下有 result
  // 條目（雖然全是 skipped_direction）時，顯示的是該筆結果自己的
  // `message`（`FLAT_SKIP_MESSAGE`），不是 `family_eligibility.reason`
  // （後者只在這個 family 完全沒有任何 result 條目時才顯示）——兩種
  // 訊息都提到「持平」，這裡只驗證原因確實可見、確實提到方向，不綁死
  // 是哪一種訊息路徑（那是既有 FamilyTabs 自己的既有裁示，不是本票
  // 要驗證的行為）。
  await tabs.getByRole("button", { name: "Call / Put" }).click();
  await expect(page.getByText(/持平/)).toBeVisible();
  await tabs.getByRole("button", { name: "Vertical Spread" }).click();
  await expect(page.getByText(/持平/)).toBeVisible();
  // 兩個不可選分頁都不渲染排名內容（facts-only，既有裁示）。
  await expect(page.getByRole("heading", { name: "候選策略" })).toHaveCount(0);
});

/* ---------- T18（#235，Initial V2）：最終回歸與驗收 ---------- */

test("T18（#235）紅線 12：展開一般 Vertical Spread 候選（非 Butterfly）" +
     "看得到 Heatmap，且不觸發任何額外網路請求——T16／#232 已驗過 Butterfly，" +
     "spec #217 這條紅線字面寫的是「任一前十名候選」，本條補上非 Butterfly " +
     "的代表案例，證明結構性保證（Heatmap.tsx 全檔零 fetch／useEffect，" +
     "展開走原生 <details>）不是只在 Butterfly 這一個 family 上成立",
   async ({ page }) => {
  const requestUrls: string[] = [];
  page.on("request", (req) => requestUrls.push(req.url()));
  await routeLibrary(page, libraryRow());
  await page.goto("/#/s/s1");
  await expect(page.getByText("劇本主圖")).toBeVisible();
  // Dev server（React StrictMode）會把初次掛載的 effect 重複觸發一次
  // ——`/api/settings` 等頁面載入本身就會發的請求可能還沒真的落定。
  // 等網路真的靜下來才歸零計數器，這樣「展開」這個動作本身有沒有多發
  // 請求的量測才不會被頁面載入尾聲的既有請求汙染成偽陽性（同一份
  // 教訓，T16／#232 的 Butterfly 版本測試已示範過一次，見上方）。
  await page.waitForLoadState("networkidle");

  requestUrls.length = 0;
  await page.locator(".candidate summary").first().click();

  await expect(page.locator(".candidate").first().locator("table")).toBeVisible();
  expect(requestUrls).toEqual([]);
});

/* ---------- SW-10（#340）／PB-12（#302，Anonymous Public Beta）：首頁
   常駐頁尾＋隱私頁；Beta／cookie 說明已從首頁移入設定→免責聲明 ---------- */

test("手機版：首頁不再常駐 Beta 說明，頁尾在每個畫面都在，隱私頁與" +
     "設定→免責聲明皆可達",
   async ({ page }) => {
  await page.route("**/api/scenarios", (route) =>
    route.fulfill({ json: [] }));
  await page.goto("/");

  // SW-10（#340）：首頁不再有這個常駐區塊——完整說法收進設定頁。
  await expect(page.locator(".beta-notice")).toHaveCount(0);

  // 頁尾常駐，且看得到兩個連結。
  const footer = page.locator("footer.site-footer");
  await expect(footer).toBeVisible();
  await expect(footer).toContainText("非投資建議");
  await expect(footer.getByRole("link", { name: "隱私與資料政策" }))
    .toBeVisible();
  await expect(footer.getByRole("link", { name: "回報問題" }))
    .toHaveAttribute("target", "_blank");

  // 點進隱私頁，六項內容齊全，頁尾在這裡也還在。
  await footer.getByRole("link", { name: "隱私與資料政策" }).click();
  await expect(page).toHaveURL(/#\/privacy$/);
  await expect(page.getByRole("heading", { name: "隱私與資料政策" }))
    .toBeVisible();
  for (const title of ["存了什麼", "留多久", "怎麼刪",
                        "清除瀏覽器資料的後果", "不是投資建議",
                        "Beta 狀態"]) {
    await expect(page.getByRole("heading", { name: title })).toBeVisible();
  }
  await expect(page.locator("footer.site-footer")).toBeVisible();

  // 「怎麼刪」的連結真的可以點到設定頁（PB-04 自助刪除入口所在）。
  await page.getByRole("link", { name: "設定頁" }).click();
  await expect(page).toHaveURL(/#\/settings$/);

  // SW-10（#340）：原本首頁常駐的四項事實搬進這裡——手機版設定頁是
  // 單欄堆疊，往下捲就看得到，不需要額外點分頁切換。
  await expect(page.getByRole("heading", { name: "免責聲明" })).toBeVisible();
  const disclaimer = page.getByRole("region", { name: "免責聲明" });
  await expect(disclaimer).toContainText("Beta");
  await expect(disclaimer).toContainText("cookie");
  await expect(disclaimer).toContainText("180");
  await expect(disclaimer).toContainText("7");
  await expect(disclaimer).toContainText("非投資建議");
});

/* ---------- OG-12（#328）：375px 整頁不橫捲（page-level 一般性守門，
   不只是既有 Heatmap／到期日 chip 這些個別功能各自的橫捲測試） ---------- */

test("OG-12（#328）：375px（比既有 iPhone 專案預設 390px 更窄的手機寬度）" +
     "下，劇本庫與詳細頁整頁都不出現水平捲軸——既有 Heatmap／到期日 chip" +
     "橫捲測試各自只驗自己那個功能的水平捲動容器，這裡額外驗證整個" +
     "`<html>` 本身在更窄的寬度下也不會被撐寬", async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 812 });
  const row = libraryRow({ id: "s1", symbol: "NVDA" });
  await routeLibrary(page, row, sampleCallFly);

  await page.goto("/");
  await expect(page.getByRole("heading", { name: "劇本庫" })).toBeVisible();
  const libraryOverflowX = await page.evaluate(
    () => document.documentElement.scrollWidth > window.innerWidth);
  expect(libraryOverflowX).toBe(false);

  await page.getByRole("link", { name: /NVDA/ }).click();
  await expect(page.getByText(/劇本主圖/)).toBeVisible();
  const detailOverflowX = await page.evaluate(
    () => document.documentElement.scrollWidth > window.innerWidth);
  expect(detailOverflowX).toBe(false);
});

test("SW-07（#336）：手機設定頁／隱私頁在 375px 無水平捲動", async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 812 });
  await routeSettingsMobile(page);

  await page.goto("/#/settings");
  await expect(page.getByText("Data / API")).toBeVisible();
  const settingsOverflowX = await page.evaluate(
    () => document.documentElement.scrollWidth > window.innerWidth);
  expect(settingsOverflowX).toBe(false);

  await page.goto("/#/privacy");
  await expect(page.getByRole("heading", { name: "隱私與資料政策" })).toBeVisible();
  const privacyOverflowX = await page.evaluate(
    () => document.documentElement.scrollWidth > window.innerWidth);
  expect(privacyOverflowX).toBe(false);
});

test("SW-09（#339）：手機垃圾桶在 375px 無水平捲動（之前四個一般畫面裡" +
     "唯一沒測過水平捲動的一個）", async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 812 });
  const trashed = Array.from({ length: 6 }, (_, i) => libraryRow({
    id: `s${i}`, symbol: `SYM${i}`, target_month: "2028-05",
    archived_at: "2026-08-05T00:00:00+00:00" }));
  await page.route("**/api/scenarios", (route) => route.fulfill({ json: [] }));
  await page.route("**/api/scenarios?include_archived=true", (route) =>
    route.fulfill({ json: trashed }));

  await page.goto("/#/trash");
  await expect(page.getByRole("heading", { name: "垃圾桶" })).toBeVisible();
  await expect(page.getByText("SYM0")).toBeVisible();
  const trashOverflowX = await page.evaluate(
    () => document.documentElement.scrollWidth > window.innerWidth);
  expect(trashOverflowX).toBe(false);
});

/* ---------- CLAUDE-MOBILE-CARD-OVERLAP-001：手機卡片策略 pill 不壓到 Exp 列 ---------- */

for (const width of [390, 375]) {
  test(`手機版 ${width}px：策略 pill 自己一列，不與 Exp 列重疊（CLAUDE-MOBILE-CARD-OVERLAP-001）`,
       async ({ page }) => {
    await page.setViewportSize({ width, height: 844 });
    const row = libraryRow({
      symbol: "TSLA", best_return: 312.4, days_to_anchor: 806,
      target_anchor: "2028-12-15", best_price: null, worst_price: null,
      representative_candidate: {
        strategy: "long-call", candidate_key: "long-call|900|2028-12-15",
        legs: [{ option_type: "call", side: "buy", strike: 900, quantity: 1 }],
        expiry: "2028-12-15", baseline_return: 312.4,
      },
    });
    await routeLibrary(page, row);
    await page.goto("/#/");

    const card = page.getByRole("listitem").filter({ hasText: "TSLA" });
    const pill = card.locator(".compact-strategy-pill");
    const exp = card.locator(".compact-tier3");
    await expect(pill).toContainText("Long Call");
    await expect(exp).toContainText("Exp 2028-12-15");

    const main = (await card.locator(".compact-main-row").boundingBox())!;
    const p = (await pill.boundingBox())!;
    const e = (await exp.boundingBox())!;
    // pill 整顆在主列之下、Exp 列之上，而且跟 Exp 列之間留有明確間距
    // （舊結構只有父層 1px gap，Chromium 也只量得到 1px；這裡要求 ≥3px）。
    expect(p.y).toBeGreaterThanOrEqual(main.y + main.height - 0.5);
    expect(e.y - (p.y + p.height)).toBeGreaterThanOrEqual(3);
    // Exp 列沒有被截斷成刪節號（文字完整可讀）。
    const clipped = await exp.evaluate((el) => el.scrollWidth > el.clientWidth);
    expect(clipped).toBe(false);
  });
}

/* ---------- CLAUDE-MOBILE-CARD-VERTICAL-ROWS-001：手機卡片資訊一人一排 ---------- */

/** 主列下方依序的資訊列（`.compact-range` 只在有填區間時出現，這裡不含）。 */
const VERTICAL_ROWS = [
  ".compact-main-row", ".compact-price-row", ".compact-target-time-row",
  ".compact-strategy-row", ".compact-tier3",
] as const;

/** 跟 Owner 截圖同型的兩個真實案例：長 Long Call（TSLA）與 Bull Call Spread（TLT）。 */
const VERTICAL_CASES = [
  {
    name: "Long Call（TSLA $355 → $1500）",
    row: {
      id: "s1", symbol: "TSLA", spot: 355, target_price: 1500, target_month: "2028-12",
      best_return: 3.124, days_to_anchor: 806, target_anchor: "2028-12-15",
      best_price: null, worst_price: null,
      representative_candidate: {
        strategy: "long-call", candidate_key: "long-call|900|2028-12-15",
        legs: [{ option_type: "call", side: "buy", strike: 900, quantity: 1 }],
        expiry: "2028-12-15", baseline_return: 3.124,
      },
    },
    price: "$355.00 → $1500.00", strategy: "Long Call　買 900",
  },
  {
    name: "Bull Call Spread（TLT $77.78 → $105.00）",
    row: {
      id: "s1", symbol: "TLT", spot: 77.78, target_price: 105, target_month: "2028-12",
      best_return: 7.257, days_to_anchor: 806, target_anchor: "2028-12-15",
      best_price: null, worst_price: null,
      representative_candidate: {
        strategy: "bull-call-spread", candidate_key: "bull-call-spread|80|95|2028-12-15",
        legs: [{ option_type: "call", side: "buy", strike: 80, quantity: 1 },
               { option_type: "call", side: "sell", strike: 95, quantity: 1 }],
        expiry: "2028-12-15", baseline_return: 7.257,
      },
    },
    price: "$77.78 → $105.00", strategy: "Bull Call Spread　買 80 / 賣 95",
  },
];

for (const width of [375, 390]) {
  for (const c of VERTICAL_CASES) {
    test(`手機版 ${width}px ${c.name}：資訊一人一排、不重疊、原字級、不 ellipsis（CLAUDE-MOBILE-CARD-VERTICAL-ROWS-001）`,
         async ({ page }) => {
      await page.setViewportSize({ width, height: 844 });
      await routeLibrary(page, libraryRow(c.row));
      await page.goto("/#/");

      const card = page.getByRole("listitem").filter({ hasText: c.row.symbol });
      await expect(card.locator(".compact-price-row")).toHaveText(c.price);
      await expect(card.locator(".compact-target-time-row")).toContainText("2028-12 · 還需 ");
      await expect(card.locator(".compact-strategy-pill")).toHaveText(c.strategy);
      await expect(card.locator(".compact-tier3")).toContainText("Exp 2028-12-15 · 806 天");

      const rows = await card.evaluate((el, sels) => sels.map((sel) => {
        const node = el.querySelector(sel) as HTMLElement;
        const box = node.getBoundingClientRect();
        // 單行文字元素：實際字級、文字是否被裁掉（ellipsis）。
        const text = node.matches(".compact-strategy-row")
          ? node.querySelector(".compact-strategy-pill") as HTMLElement : node;
        return {
          sel, top: box.top, bottom: box.bottom,
          fontSize: getComputedStyle(text).fontSize,
          clipped: text.scrollWidth > text.clientWidth,
          inlineStyle: text.getAttribute("style"),
        };
      }), [...VERTICAL_ROWS]);

      // 1. 由上而下依序排列、彼此不重疊。
      for (let i = 1; i < rows.length; i++) {
        expect(rows[i].top, `${rows[i].sel} 在 ${rows[i - 1].sel} 下方`)
          .toBeGreaterThanOrEqual(rows[i - 1].bottom - 0.5);
      }
      // 2. 一般資料完整顯示：價格、目標時間、策略、Exp 都沒有被 ellipsis 裁掉。
      for (const r of rows.slice(1)) expect(r.clipped, `${r.sel} 沒有被裁掉`).toBe(false);
      // 3. 原字級、沒有任何動態縮字留下的 inline font-size。
      const bySel = Object.fromEntries(rows.map((r) => [r.sel, r]));
      expect(bySel[".compact-price-row"].fontSize).toBe("12px");
      expect(bySel[".compact-target-time-row"].fontSize).toBe("12px");
      expect(bySel[".compact-strategy-row"].fontSize).toBe("11px");
      expect(bySel[".compact-tier3"].fontSize).toBe("12px");
      for (const r of rows.slice(1)) expect(r.inlineStyle).toBeNull();

      // 4. 編輯／刪除鈕留在卡片內、不蓋到任何一排的文字。
      const overlaps = await card.evaluate((el, sels) => {
        const icons = Array.from(el.querySelectorAll<HTMLElement>(".compact-actions .icon-button"))
          .map((b) => b.getBoundingClientRect());
        const cardBox = el.getBoundingClientRect();
        const inside = icons.every((i) => i.left >= cardBox.left && i.right <= cardBox.right
          && i.top >= cardBox.top && i.bottom <= cardBox.bottom);
        const hits: string[] = [];
        for (const sel of sels) {
          const range = document.createRange();
          range.selectNodeContents(el.querySelector(sel)!);
          for (const t of Array.from(range.getClientRects())) {
            if (icons.some((i) => t.left < i.right && t.right > i.left
                                  && t.top < i.bottom && t.bottom > i.top)) hits.push(sel);
          }
        }
        return { iconCount: icons.length, inside, hits };
      }, [...VERTICAL_ROWS]);
      expect(overlaps.iconCount).toBe(2);
      expect(overlaps.inside).toBe(true);
      expect(overlaps.hits).toEqual([]);
    });
  }

  test(`手機版 ${width}px：多張卡片上下排列不互相重疊（CLAUDE-MOBILE-CARD-VERTICAL-ROWS-001）`,
       async ({ page }) => {
    await page.setViewportSize({ width, height: 844 });
    const rows = VERTICAL_CASES.map((c, i) => libraryRow({ ...c.row, id: `s${i}` }));
    await page.route("**/api/scenarios", (route) => route.fulfill({ json: rows }));
    await page.route("**/api/scenarios/refresh-run", (route) => route.fulfill({ json: {
      results: rows.map((r) => ({ scenario_id: r.id, ok: true, row: r })), remaining: [] } }));
    await page.goto("/#/");

    const cards = page.locator("li.compact-card");
    await expect(cards).toHaveCount(2);
    const a = (await cards.nth(0).boundingBox())!;
    const b = (await cards.nth(1).boundingBox())!;
    expect(b.y).toBeGreaterThanOrEqual(a.y + a.height - 0.5);
  });
}

for (const width of [375, 390]) {
  test(`手機版 ${width}px：異常長的策略名稱才 ellipsis，仍是單行、不蓋到編輯鈕、卡片不無限長高（CLAUDE-MOBILE-CARD-VERTICAL-ROWS-001）`,
       async ({ page }) => {
    await page.setViewportSize({ width, height: 844 });
    const normal = VERTICAL_CASES[1].row;
    await routeLibrary(page, libraryRow({
      ...normal,
      representative_candidate: {
        ...normal.representative_candidate,
        strategy: "Extremely Long Hypothetical Strategy Name For Overflow",
        legs: [{ option_type: "call", side: "buy", strike: 80, quantity: 1 },
               { option_type: "call", side: "sell", strike: 95, quantity: 1 },
               { option_type: "put", side: "sell", strike: 70, quantity: 1 },
               { option_type: "put", side: "buy", strike: 60, quantity: 1 }],
      },
    }));
    await page.goto("/#/");

    const card = page.getByRole("listitem").filter({ hasText: "TLT" });
    const pill = card.locator(".compact-strategy-pill");
    await expect(pill).toContainText("Extremely Long");
    const m = await card.evaluate((el) => {
      const pillEl = el.querySelector(".compact-strategy-pill") as HTMLElement;
      const p = pillEl.getBoundingClientRect();
      const edit = el.querySelector(".compact-actions .icon-button")!.getBoundingClientRect();
      return {
        clipped: pillEl.scrollWidth > pillEl.clientWidth,
        pillHeight: p.height,
        hitsEdit: p.left < edit.right && p.right > edit.left && p.top < edit.bottom && p.bottom > edit.top,
        gapToEdit: edit.left - p.right,
        cardHeight: el.getBoundingClientRect().height,
      };
    });
    expect(m.clipped).toBe(true);           // 最後手段：真的放不下才 ellipsis
    expect(m.pillHeight).toBeLessThan(22);  // 仍是單行，不換行撐高
    expect(m.hitsEdit).toBe(false);
    expect(m.cardHeight).toBeLessThan(130); // 跟一般卡片（約 115px）同一個量級
  });
}

test("#416：開站、重新整理頁面、離開再返回都不打刷新端點；已保存的結果照常顯示", async ({ page }) => {
  const saved = { ...pendingRow, best_return: 1.5,
                  latest_analyzed_at: "2026-08-04T09:30:00+00:00" };
  await page.route("**/api/scenarios", (route) => route.fulfill({ json: [saved] }));
  const refreshes: string[] = [];
  await page.route(/\/api\/scenarios\/(refresh-run|[^/]+\/refresh)/, (route) => {
    refreshes.push(route.request().url());
    return route.fulfill({ json: { results: [], remaining: [] } });
  });

  await page.goto("/");
  await expect(page.getByText("150.0%")).toBeVisible();
  await page.reload();
  await expect(page.getByText("150.0%")).toBeVisible();
  await page.goto("/#/settings");
  await page.goto("/#/");
  await expect(page.getByText("150.0%")).toBeVisible();
  await expect(page.getByRole("button", { name: "重新整理" })).toBeEnabled();
  expect(refreshes).toEqual([]);

  // 手動「刷新全部」照常打批次端點。
  await page.getByRole("button", { name: "重新整理" }).click();
  await expect.poll(() => refreshes.length).toBe(1);
  expect(refreshes[0]).toContain("/api/scenarios/refresh-run");
});

test("V3.1-T0（#430）：編輯劇本儲存後不發任何刷新請求，列標成「參數已修改，待重新分析」、" +
     "舊 headline 不再當目前結果（手機版）", async ({ page }) => {
  let current: any = { ...libraryRow({ id: "s1", symbol: "TLT" }),
                       strategies: ["vertical-spread"], best_return: 1.5,
                       analysis_state: "current" };
  const refreshCalls: string[] = [];
  await page.route("**/api/scenarios", (route) => route.fulfill({ json: [current] }));
  await page.route("**/api/scenarios/s1", (route) => {
    if (route.request().method() === "PATCH") {
      // 後端只存設定：結果保留，但標成 stale_params、headline 清空。
      current = { ...current, ...route.request().postDataJSON(), best_return: null,
                  representative_candidate: null, analysis_state: "stale_params",
                  previous_result: { best_return: 1.5, representative_candidate: null,
                                     inputs: null } };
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
  await expect(page.getByText("參數已修改，待重新分析")).toBeVisible();
  await expect(page.getByText("150.0%")).toHaveCount(0);       // 舊 headline 不當目前結果
  await page.waitForTimeout(500);
  expect(refreshCalls).toEqual([]);                            // 0 次刷新請求
});

/* ---------- 劇本庫手機頂欄不溢出（FIX-01／#476） ---------- */

// 修復前：Super User 在 360／375 px 把頁面撐寬、在 390 px 讓「重新整理」跑出白色頂欄；Super Admin 在三個寬度都撐寬頁面
// （品牌 142＋徽章 98／108＋按鈕 86＋間距 30 比頂欄可用寬度 296／311／326 px 寬）。手機模擬下 `setViewportSize()` 不會改
// `innerWidth`，所以每個寬度各開一組測試、用 `test.use({ viewport })`。
for (const width of [360, 375, 390, 414, 430, 768]) {
  test.describe(`劇本庫手機頂欄 ${width}px`, () => {
    test.use({ viewport: { width, height: 800 } });
    for (const role of ["normal", "superuser", "superadmin"] as const) {
      test(`${role}：頁面不橫向溢出、頂欄每個元素都在白色頂欄內、品牌字不被截斷、操作都在`, async ({ page }) => {
        test.skip(test.info().project.name !== "iPhone", "手機專屬");
        await routeLibrary(page, libraryRow(), sampleLongCall);
        await page.route("**/api/auth/status", (r) => r.fulfill({ json: { role } }));
        await page.goto("/");
        const nav = page.locator(".mnav");
        await expect(nav).toBeVisible();
        if (role !== "normal") await expect(nav.locator(".role")).toBeVisible();
        const m = await page.evaluate(() => {
          const el = document.querySelector(".mnav") as HTMLElement;
          const box = el.getBoundingClientRect();
          const cs = getComputedStyle(el);
          const innerL = box.left + parseFloat(cs.paddingLeft), innerR = box.right - parseFloat(cs.paddingRight);
          const outside: string[] = [];
          for (const c of [el, ...Array.from(el.querySelectorAll("*"))]) {
            const r = (c as HTMLElement).getBoundingClientRect();
            if (r.width === 0 || r.height <= 1 || c === el) continue;            // sr-only 的 1 px 元素不算
            if (r.left < innerL - 0.5 || r.right > innerR + 0.5)
              outside.push(`${(c as HTMLElement).className || c.tagName} ${Math.round(r.left)}..${Math.round(r.right)} (內側 ${Math.round(innerL)}..${Math.round(innerR)})`);
          }
          const status = document.querySelector(".mnav-status-row") as HTMLElement;
          const sb = status.getBoundingClientRect();
          const statusOut = Array.from(status.children).filter((c) => (c as HTMLElement).getBoundingClientRect().right > sb.right + 0.5).length;
          const name = (el.querySelector(".brand-name") ?? el.querySelector(".brand")) as HTMLElement;   // 舊標記沒有 .brand-name
          const refresh = el.querySelector(".mnav-refresh") as HTMLElement;
          const rr = refresh.getBoundingClientRect();
          return { iw: window.innerWidth, sw: document.documentElement.scrollWidth, outside, statusOut,
                   nameCut: name.scrollWidth - name.clientWidth, refreshW: rr.width, refreshH: rr.height,
                   fullShown: (() => { const lab = el.querySelector(".role-label") ?? el.querySelector(".role");
                                       return !!lab && getComputedStyle(lab).position !== "absolute"; })(),
                   hasChip: !!el.querySelector(".role") };
        });
        expect(m.iw).toBe(width);
        expect(m.sw, "頁面橫向溢出").toBeLessThanOrEqual(m.iw);
        expect(m.outside, `超出頂欄的元素：${m.outside.join("；")}`).toEqual([]);
        expect(m.statusOut, "狀態列元素超出").toBe(0);
        expect(m.nameCut, "品牌字被截斷（省略號）").toBeLessThanOrEqual(0);
        // 操作與資訊都在、尺寸沒有縮小（修復前 86×30）。
        await expect(nav.getByRole("button", { name: /重新整理/ })).toBeEnabled();
        expect(m.refreshW).toBeGreaterThanOrEqual(86);
        expect(m.refreshH).toBeGreaterThanOrEqual(30);
        if (role === "normal") {
          expect(m.hasChip).toBe(false);
        } else {
          // 完整名稱一直在 DOM 裡（讀屏器唸得到）；寬度夠（≥ 430）顯示完整名稱，窄手機顯示 SU／SA。
          await expect(nav.getByText(role === "superuser" ? "Super User" : "Super Admin", { exact: true })).toHaveCount(1);
          expect(m.fullShown).toBe(width >= 430);
        }
      });
    }
  });
}
