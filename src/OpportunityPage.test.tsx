/**
 * 分析師頁（V3-05／#414；V3.2 #444 依已採認設計稿重構；UX-01／#474 改名、UX-02／#475 極簡頁首與掃描設定面板）：
 * 打開就是選擇權機會排行榜。
 *
 * 釘住（#414 票面、#159／#175 設計與 Owner/GPT 裁決）：
 * - 沒有任何需要先按才會計算的按鈕；一張排行榜卡，「我的關注」在上、「系統推薦」在下，共用一組表頭；
 * - 策略類型**單選**（Call / Put｜Spread，在「掃描設定」面板裡），首次預設 Spread、記住上次的選擇並存回設定；只請求選到的那一種；
 * - 列上一眼看到三個問題的答案、60 個月 Trend Chart、加入關注與存成劇本（細節見 Leaderboard.test.tsx）；
 * - 六種狀態各有清楚的畫面；資料時間與新舊標示在展開後的「資料品質與詳細時間」，重要異常收合列有提示；
 * - 沒有輪詢、沒有自動更新行情；重讀排行榜不收掉使用者正在看的列；
 * - Normal 導回首頁。
 */
import { resetStrategyPolicyForTest } from "./strategyPolicy";
import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import boardSample from "../contracts/opportunity_leaderboard_sample.json";
import detailSample from "../contracts/opportunity_leaderboard_detail_sample.json";
import OpportunityPage from "./OpportunityPage";
import type { LeaderboardDetail, LeaderboardResponse } from "./api";
import type { Role } from "./superuser";
import { fakeMediaQueryList } from "./test-setup";

const BOARD = boardSample as unknown as LeaderboardResponse;
const DETAIL = detailSample as unknown as LeaderboardDetail;
const ALL = ["single-leg", "vertical-spread"];
const OPP_DEFAULTS = { universe_id: "sp500", custom_symbols: [] as string[], percentile_max: 20,
                       dispersion_max: 10, strategies: ALL, sort: "return" };
const BOARD_ENTRIES = [...Object.values(BOARD.watch.boards), ...Object.values(BOARD.picks.boards)]
  .flatMap((b) => b.entries);

function res(status: number, body: unknown): Response {
  return { ok: status < 400, status, headers: new Headers(),
           json: async () => body } as Response;
}

// V3.1-T1（#421）：類型選項來自 `/api/strategy-policy`；排行榜契約樣本只含兩個啟用類型（Butterfly 全站停用）。
// `stored`／`storedSort`：帳號設定裡存的 `opportunity_search.strategies`／`sort`（後者只在本機沒有偏好時當初值）。
const SCAN_BUDGET = { used: 12.4, budget: 300, over_budget: false, budget_day: "2026-09-28",
                      resume_at: null, label: "" };
function mockApi({ role = "superuser" as Role, board = BOARD, policy = ALL, stored = ALL,
                   detail = DETAIL as unknown as Record<string, unknown>,
                   storedSort = "return", scanState = null as Record<string, unknown> | null } = {}) {
  let savedOpp: Record<string, unknown> = { ...OPP_DEFAULTS, strategies: stored, sort: storedSort };
  const spy = vi.fn(async (url: string, init?: RequestInit) => {
    const u = String(url);
    if (u.startsWith("/api/auth/status")) return res(200, { role });
    if (u.startsWith("/api/strategy-policy")) {
      return res(200, { catalog: [], enabled: policy, default: policy, updated_at: null });
    }
    if (u.startsWith("/api/settings")) {
      const body = init?.method === "PUT" ? JSON.parse(String(init.body)) : null;
      if (body?.opportunity_search) savedOpp = { ...savedOpp, ...body.opportunity_search };
      return res(200, { market_data: { mode: "default", provider: null, default_label: "Cboe" },
                        historical_iv: { mode: "default", provider: null, default_label: "無" },
                        opportunity_search: { ...savedOpp, strategies: savedOpp.strategies ?? stored },
                        opportunity_search_options: {
                          universes: [{ id: "sp500", label: "S&P 500 成分股", provisional: false,
                                        symbol_count: 503, version_date: "2026-11-08" },
                                      { id: "custom", label: "自訂清單", provisional: false,
                                        symbol_count: null, version_date: null }],
                          strategies: ALL, sorts: board.sort_options, custom_symbols_max: 50,
                          defaults: OPP_DEFAULTS },
                        updated_at: null });
    }
    if (u.startsWith("/api/opportunity/leaderboard/")) {
      // 明細一定是被點的那一檔、那個策略類型（V3.3-B／#448：不是這一檔的明細會被丟掉）；版本識別取自排行榜那一列。
      const m = u.match(/leaderboard\/([^?]+)\?family=(.+)$/);
      const symbol = m ? decodeURIComponent(m[1]) : (detail as { symbol: string }).symbol;
      const row = BOARD_ENTRIES.find((e) => e.symbol === symbol);
      return res(200, { ...detail, symbol, ...(m ? { family: decodeURIComponent(m[2]) } : {}),
        ...(row ? { computed_at: row.computed_at, strategy_snapshot_id: row.strategy_snapshot_id } : {}) });
    }
    if (u.startsWith("/api/opportunity/leaderboard")) {
      const fam = new URL(u, "http://x").searchParams.get("families")?.split(",") ?? policy;
      return res(200, { ...board, families: fam,
                        watch: { ...board.watch, boards: Object.fromEntries(
                          fam.map((f) => [f, board.watch.boards[f]])) },
                        picks: { ...board.picks, boards: Object.fromEntries(
                          fam.map((f) => [f, board.picks.boards[f]])) } });
    }
    if (u.startsWith("/api/opportunity/scan") && (init?.method ?? "GET") === "GET") {
      return res(200, { scan: null, last_published: null, budget: SCAN_BUDGET, market_open: true,
                        can_start: true, source: board.source, ...(scanState ?? {}) });
    }
    if (u.startsWith("/api/opportunity/watchlist")) {
      return res(init?.method === "POST" ? 201 : 200, {
        items: board.watch.symbols.map((s) => ({ symbol: s, added_at: null, name: null,
                                                  in_sp500: false, in_refresh_scope: true,
                                                  consensus: null })),
        limit: 30, source: board.source });
    }
    return res(404, { detail: "not mocked" });
  });
  vi.stubGlobal("fetch", spy);
  return spy;
}

const calls = (spy: ReturnType<typeof mockApi>, prefix: string, method = "GET") =>
  spy.mock.calls.filter(([u, i]) => String(u).startsWith(prefix)
    && (i?.method ?? "GET") === method);

async function renderReady(opts: Parameters<typeof mockApi>[0] = {}, onSave = vi.fn()) {
  const spy = mockApi(opts);
  render(<OpportunityPage onSaveAsScenario={onSave} />);
  await screen.findByRole("region", { name: /^系統推薦：/ });
  return { spy, onSave };
}

/** 桌面表格版面（≥ 1240px）：列上有全部資訊與操作；預設（測試環境）是窄版＝手機收合卡片（方案 C）。 */
const stubWide = () => vi.stubGlobal("matchMedia", (q: string) => fakeMediaQueryList(true, q));

/** 開「掃描設定」面板（預設收合；頁首同一顆按鈕開關）並回傳面板內的查詢。 */
async function openSettings() {
  const btn = screen.getByRole("button", { name: /掃描設定/ });
  if (btn.getAttribute("aria-expanded") !== "true") await userEvent.click(btn);
  return within(screen.getByRole("region", { name: "掃描設定" }));
}

const picks = () => screen.getByRole("region", { name: "系統推薦：Spread" });
const rowsOf = (region: HTMLElement) =>
  Array.from(region.querySelectorAll<HTMLElement>("ol.lb-list > li.lb-row"));

/** 本機排序偏好（#495／D1）。多數既有案例看的是 Spread 那一類，所以先放一份 Spread 偏好；
 *  測預設值與相容初值的案例自己清掉。 */
const PREF_KEY = "oc_sort_v1:main:analysts";
const storePref = (family: string, metric = "return", direction = "desc") => {
  window.localStorage.setItem("oc_sort_account", "main");
  window.localStorage.setItem(PREF_KEY, JSON.stringify({ family, metric, direction }));
};

beforeEach(() => {
  resetStrategyPolicyForTest();
  window.location.hash = "#/opportunity";
  window.localStorage.clear();
  storePref("vertical-spread");
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  window.location.hash = "";
});

describe("機會頁：打開就是排行榜", () => {
  it("沒有搜尋按鈕；一張排行榜卡、一組表頭，我的關注在上、系統推薦在下", async () => {
    stubWide();                                                              // 表頭只在桌面表格版面
    const { spy } = await renderReady();
    expect(screen.queryByRole("button", { name: /搜尋選擇權/ })).not.toBeInTheDocument();
    const card = screen.getByRole("region", { name: "分析師排行榜" });
    const watch = within(card).getByRole("region", { name: "我的關注：Spread" });
    const pick = within(card).getByRole("region", { name: "系統推薦：Spread" });
    expect(watch.compareDocumentPosition(pick) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(card.querySelectorAll(".lb-colhead")).toHaveLength(1);
    expect(Array.from(card.querySelectorAll(".lb-colhead > span")).map((s) => s.textContent)).toEqual(
      ["#", "股票", "現價 → 平均目標價 · 漲跌", "分歧率 · PR · 券商", "最佳策略（Spread）· 到期日",
       "共識趨勢（60 個月）", "操作"]);
    expect(within(card).getByRole("group", { name: "排序依據的策略類型" })).toHaveTextContent(/Call \/ PutSpread ▼/);
    expect(calls(spy, "/api/opportunity/search", "POST")).toHaveLength(0);
  });

  it("名詞說明：按 ⓘ 才展開，講 PR 與 12 個月錨點", async () => {
    await renderReady();
    expect(screen.queryByRole("note", { name: "名詞說明" })).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "名詞說明" }));
    const note = screen.getByRole("note", { name: "名詞說明" });
    expect(note).toHaveTextContent("12 個月錨點");
    expect(note).toHaveTextContent("PR90＝目前共識集中程度約位於自身有效歷史月份的前 10%（比約 90% 的有效月份更集中）");
  });

  it("失敗的股票照實顯示狀態與原因，不給名次，排在有結果的後面", async () => {
    stubWide();                                                              // 桌面表格版面：狀態行在列上
    await renderReady();
    const rows = rowsOf(picks());
    const eee = rows[rows.length - 1];
    expect(eee).toHaveTextContent("EEE");
    expect(eee).toHaveTextContent("失敗");
    expect(eee).toHaveTextContent("沒有自動重試");
    expect(eee.querySelector(".lb-c-rank")).toHaveTextContent("–");
    expect(rows[0].querySelector(".lb-c-rank")).toHaveTextContent("1");
  });

  it("其他狀態各有清楚的文字，且沒有「過期」或「會自動」的說法", async () => {
    const entry = BOARD.picks.boards["vertical-spread"].entries[1];
    const statuses = ["queued", "pending", "needs_reanalysis", "quote_insufficient",
                      "no_candidates", "unavailable"] as const;
    const board = { ...BOARD, picks: { ...BOARD.picks, boards: { ...BOARD.picks.boards,
      "vertical-spread": { ...BOARD.picks.boards["vertical-spread"], entries: statuses.map((status, i) => ({
        ...entry, symbol: `S${i}`, status, error: null, best: null })) } } } };
    stubWide();                                                              // 桌面表格版面：狀態行在列上
    await renderReady({ board });
    const rows = rowsOf(picks());
    expect(rows[0]).toHaveTextContent("尚未分析：選擇權分析完成後直接顯示在這裡");
    expect(rows[1]).toHaveTextContent("只符合你的個人條件，還沒有結果");
    expect(rows[2]).toHaveTextContent("目標價、目標月份或啟用的策略類型已變，需手動更新");
    expect(rows[3]).toHaveTextContent("選擇權報價不足，這次沒有分析（不是沒有策略）");
    expect(rows[4]).toHaveTextContent("這個策略類型沒有合格策略");
    expect(rows[5]).toHaveTextContent("沒有平均目標價");
    for (const r of rows) expect(r.textContent).not.toMatch(/過期|會自動/);
  });

  it("休市：頁首說明顯示的是上次抓取的結果、不會自動更新", async () => {
    await renderReady({ board: { ...BOARD, market_open: false } });
    expect(screen.getByText(/美股目前休市：顯示的是上次抓取的結果，不會自動更新/)).toBeInTheDocument();
    expect(screen.getByText(/不會寫成「沒有策略」/)).toBeInTheDocument();
  });
});

const card = () => screen.getByRole("region", { name: "分析師排行榜" });
const familyButtons = () => within(within(card()).getByRole("group", { name: "排序依據的策略類型" }));
/** 最後一次排行榜請求的查詢字串。 */
const lastQuery = (spy: ReturnType<typeof mockApi>) =>
  new URL(String(calls(spy, "/api/opportunity/leaderboard?").at(-1)![0]), "http://x").searchParams;
const lastSort = (spy: ReturnType<typeof mockApi>) =>
  [lastQuery(spy).get("families"), lastQuery(spy).get("sort"), lastQuery(spy).get("direction")];

describe("排行榜排序（#495）：排序是看資料的操作，不是掃描設定", () => {
  it("沒有偏好：預設 Call / Put 達標報酬由高到低；控制項在排行榜上，掃描設定裡沒有策略類型與排序", async () => {
    window.localStorage.clear();
    const { spy } = await renderReady();
    expect(lastSort(spy)).toEqual(["single-leg", "return", "desc"]);
    expect(familyButtons().getByRole("button", { name: /Call \/ Put/ }))
      .toHaveAttribute("aria-pressed", "true");
    expect(within(card()).getByRole("combobox", { name: "排序指標" })).toHaveValue("return");
    expect(card().querySelector(".lb-summary"))
      .toHaveTextContent("依 Call / Put 的達標報酬由高到低排序");
    const panel = await openSettings();
    expect(panel.queryByRole("radiogroup")).not.toBeInTheDocument();
    expect(panel.queryByLabelText("排序方式")).not.toBeInTheDocument();
  });

  it("點另一類改依它排序、點目前這一類切換升降冪；只重讀排行榜：0 次掃描、0 次設定寫入、0 次分析師資料", async () => {
    const { spy } = await renderReady();
    await userEvent.click(familyButtons().getByRole("button", { name: /Call \/ Put/ }));
    await screen.findByRole("region", { name: "系統推薦：Call / Put" });
    expect(lastSort(spy)).toEqual(["single-leg", "return", "desc"]);
    await userEvent.click(familyButtons().getByRole("button", { name: /Call \/ Put/ }));
    await waitFor(() => expect(lastSort(spy)).toEqual(["single-leg", "return", "asc"]));
    expect(card().querySelector(".lb-summary"))
      .toHaveTextContent("依 Call / Put 的達標報酬由低到高排序");
    expect(calls(spy, "/api/settings", "PUT")).toHaveLength(0);
    expect(calls(spy, "/api/opportunity/scan", "POST")).toHaveLength(0);
    expect(calls(spy, "/api/opportunity/consensus")).toHaveLength(0);
    expect(calls(spy, "/api/opportunity/search", "POST")).toHaveLength(0);
  });

  it("排序指標改每口成本／最大損失：類型不變、方向回到該指標預設；按鈕不寫成報酬", async () => {
    const { spy } = await renderReady();
    const metric = within(card()).getByRole("combobox", { name: "排序指標" });
    await userEvent.selectOptions(metric, "cost");
    await waitFor(() => expect(lastSort(spy)).toEqual(["vertical-spread", "cost", "asc"]));
    const spread = familyButtons().getByRole("button", { name: /Spread/ });
    expect(spread).toHaveTextContent("成本");
    expect(spread).not.toHaveTextContent("報酬");
    await userEvent.selectOptions(metric, "max_loss");
    await waitFor(() => expect(lastSort(spy)).toEqual(["vertical-spread", "max_loss", "asc"]));
    expect(spread).toHaveTextContent("最大損失");
    expect(calls(spy, "/api/settings", "PUT")).toHaveLength(0);
  });

  it("偏好記在本機：重新進頁沿用，第一個排行榜請求就是它", async () => {
    const first = await renderReady();
    await userEvent.selectOptions(within(card()).getByRole("combobox", { name: "排序指標" }), "cost");
    await waitFor(() => expect(lastSort(first.spy)).toEqual(["vertical-spread", "cost", "asc"]));
    cleanup();
    const second = await renderReady();
    const urls = calls(second.spy, "/api/opportunity/leaderboard?").map(([u]) => String(u));
    expect(urls).toHaveLength(1);
    expect(urls[0]).toContain("families=vertical-spread&sort=cost&direction=asc");
  });

  it("帳號上存過的排序指標：只在本機沒有偏好時當初值", async () => {
    window.localStorage.clear();
    const first = await renderReady({ storedSort: "cost" });
    expect(lastSort(first.spy)).toEqual(["single-leg", "cost", "asc"]);
    cleanup();
    storePref("vertical-spread", "return", "desc");
    const second = await renderReady({ storedSort: "cost" });
    expect(lastSort(second.spy)).toEqual(["vertical-spread", "return", "desc"]);
  });

  it("政策只啟用一類：只有那一顆按鈕，存著另一類的偏好就用啟用的那一類", async () => {
    const { spy } = await renderReady({ policy: ["single-leg"] });
    await waitFor(() => expect(lastQuery(spy).get("families")).toBe("single-leg"));
    expect(familyButtons().getAllByRole("button")).toHaveLength(1);
  });

  it("切換排序不收掉展開中的列，也不重讀它的明細", async () => {
    const { spy } = await renderReady();
    const toggle = () => screen.getByRole("region", { name: /^系統推薦：/ })
      .querySelector('li[data-symbol="AAA"] .lb-toggle') as HTMLElement;
    await userEvent.click(toggle());
    await screen.findByRole("region", { name: "AAA 展開明細" });
    const detailReads = calls(spy, "/api/opportunity/leaderboard/").length;
    await userEvent.click(familyButtons().getByRole("button", { name: /Call \/ Put/ }));
    await screen.findByRole("region", { name: "系統推薦：Call / Put" });
    expect(toggle()).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByRole("region", { name: "AAA 展開明細" })).toBeInTheDocument();
    expect(calls(spy, "/api/opportunity/leaderboard/")).toHaveLength(detailReads);
  });
});

describe("極簡頁首與掃描設定面板（UX-02／#475）", () => {
  const head = () => screen.getByRole("banner", { name: "分析師頁首" });

  it("頁首主要操作只有「掃描設定」「刷新行情」；頁首沒有排序控制（它在排行榜上）", async () => {
    await renderReady();
    expect(within(head()).getAllByRole("button").map((b) => b.textContent))
      .toEqual(["掃描設定", "刷新行情"]);
    expect(within(head()).queryByRole("combobox")).not.toBeInTheDocument();
    expect(screen.getAllByRole("button", { name: "刷新行情" })).toHaveLength(1);
  });

  it("面板預設收合；同一顆按鈕開關（aria-expanded），展開時只有範圍與門檻", async () => {
    await renderReady();
    const btn = screen.getByRole("button", { name: /掃描設定/ });
    expect(btn).toHaveAttribute("aria-expanded", "false");
    expect(btn).toHaveAttribute("aria-controls", "scan-settings");
    expect(document.getElementById("scan-settings")).toHaveAttribute("hidden");
    await userEvent.click(btn);
    expect(btn).toHaveAttribute("aria-expanded", "true");
    const panel = within(screen.getByRole("region", { name: "掃描設定" }));
    expect(panel.queryByRole("radiogroup", { name: "策略類型（單選）" })).not.toBeInTheDocument();
    expect(panel.queryByLabelText("排序方式")).not.toBeInTheDocument();
    for (const label of ["歷史共識排名門檻：PR ≥", "分析師分歧率上限（%）"]) {
      expect(panel.getByLabelText(label)).toBeInTheDocument();
    }
    expect(panel.getByRole("group", { name: "掃描股票範圍" })).toBeInTheDocument();
    await userEvent.click(btn);
    expect(btn).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByRole("region", { name: "掃描設定" })).not.toBeInTheDocument();
  });

  it("展開再收合不會丟掉打到一半的草稿（面板一直掛著）", async () => {
    await renderReady();
    const panel = await openSettings();
    const pr = panel.getByLabelText("歷史共識排名門檻：PR ≥");
    await userEvent.clear(pr);
    await userEvent.type(pr, "91");
    await userEvent.click(screen.getByRole("button", { name: /掃描設定/ }));
    await userEvent.click(screen.getByRole("button", { name: /掃描設定/ }));
    expect(within(screen.getByRole("region", { name: "掃描設定" }))
      .getByLabelText("歷史共識排名門檻：PR ≥")).toHaveValue(91);
  });

  it("存門檻：只送四項、不啟動掃描，只多重讀一次排行榜（唯讀）", async () => {
    const { spy } = await renderReady();
    const panel = await openSettings();
    const before = calls(spy, "/api/opportunity/leaderboard?").length;
    const pr = panel.getByLabelText("歷史共識排名門檻：PR ≥");
    await userEvent.clear(pr);
    await userEvent.type(pr, "85");
    await userEvent.click(panel.getByRole("button", { name: "儲存" }));
    await waitFor(() => expect(calls(spy, "/api/opportunity/leaderboard?").length).toBe(before + 1));
    const put = calls(spy, "/api/settings", "PUT").at(-1)!;
    expect(JSON.parse(String(put[1]!.body)).opportunity_search).toEqual({
      universe_id: "sp500", custom_symbols: [], percentile_max: 15, dispersion_max: 10 });
    expect(calls(spy, "/api/opportunity/scan", "POST")).toHaveLength(0);
    expect(calls(spy, "/api/opportunity/search", "POST")).toHaveLength(0);
  });

  it("名詞說明在排行榜標題列（不在頁首、不在面板）；摘要一句話寫明目前的排序依據", async () => {
    await renderReady();
    const card = screen.getByRole("region", { name: "分析師排行榜" });
    expect(within(card).getByRole("heading", { name: "排行榜" })).toBeInTheDocument();
    expect(within(card).getByRole("button", { name: "名詞說明" })).toBeInTheDocument();
    expect(within(head()).queryByRole("button", { name: "名詞說明" })).not.toBeInTheDocument();
    const summary = card.querySelector(".lb-summary") as HTMLElement;
    expect(summary).toHaveTextContent("依 Spread 的達標報酬由高到低排序");
    expect(summary.querySelector("button, select, input")).toBeNull();
  });

  it("「刷新行情」只有掃描狀態允許才能按；停用時把原因寫出來", async () => {
    await renderReady();
    expect(await screen.findByRole("button", { name: "刷新行情" })).toBeEnabled();
    expect(document.querySelector(".opp-refresh-why")).toBeNull();
  });

  it("D3：舊設定連結 #/settings/opportunity 進分析師頁，掃描設定面板自動展開", async () => {
    window.location.hash = "#/settings/opportunity";
    await renderReady();
    expect(screen.getByRole("button", { name: /掃描設定/ })).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByRole("region", { name: "掃描設定" })).toBeInTheDocument();
    // 網址改成分析師頁本身，重新整理或回上一頁不會一直重開面板。
    expect(window.location.hash).toBe("#/opportunity");
  });

  it("Normal 仍導回首頁：不讀排行榜、不讀設定", async () => {
    const spy = mockApi({ role: "normal" });
    render(<OpportunityPage onSaveAsScenario={vi.fn()} />);
    await waitFor(() => expect(window.location.hash).toBe("#/"));
    expect(calls(spy, "/api/opportunity")).toHaveLength(0);
    expect(calls(spy, "/api/settings")).toHaveLength(0);
  });
});

describe("展開：只讀資料庫的明細，順序與預設收合見 Leaderboard.test.tsx", () => {
  it("點整列展開：讀這一檔的明細（帶策略類型）；沒有「全部策略」、沒有另打共識明細端點", async () => {
    const { spy } = await renderReady();
    await userEvent.click(within(picks()).getByRole("button", { name: /展開 AAA/ }));
    const body = await within(picks()).findByRole("region", { name: "AAA 展開明細" });
    const detailCalls = calls(spy, "/api/opportunity/leaderboard/");
    expect(detailCalls).toHaveLength(1);
    expect(String(detailCalls[0][0])).toContain("/api/opportunity/leaderboard/AAA");
    expect(String(detailCalls[0][0])).toContain("family=vertical-spread");
    expect(calls(spy, "/api/opportunity/consensus")).toHaveLength(0);
    expect(picks().textContent).not.toContain("全部策略");
    expect(within(body).queryByRole("button", { name: /完整共識資料/ })).not.toBeInTheDocument();
    expect(within(body).getByRole("button", { name: /其他合格策略/ })).toHaveTextContent("9 組");
  });

  it("列上的 60 個月 Trend Chart 隨排行榜同一次回應批次帶回：不展開就有、不是每檔各打一個請求、0 次上游", async () => {
    const { spy } = await renderReady();
    const charts = picks().querySelectorAll("svg.dispersion-trend-chart");
    expect(charts.length).toBeGreaterThan(0);
    // 只有排行榜 API（目前這一頁的列＋我的關注）；沒有任何以股票為單位的走勢請求，也沒有展開明細請求
    expect(calls(spy, "/api/opportunity/leaderboard/")).toHaveLength(0);
    expect(calls(spy, "/api/opportunity/consensus-detail")).toHaveLength(0);
    expect(calls(spy, "/api/opportunity/leaderboard?")).toHaveLength(1);
  });

  it("展開後的共識資料：PR 句子寫在資料品質區（口徑說明），券商資料在第一層", async () => {
    await renderReady();
    await userEvent.click(within(picks()).getByRole("button", { name: /展開 AAA/ }));
    const body = await within(picks()).findByRole("region", { name: "AAA 展開明細" });
    expect(within(body).getByRole("table", { name: "個別券商目標價明細" })).toBeInTheDocument();
    expect(within(body).queryByRole("region", { name: "共識趨勢" })).not.toBeInTheDocument();
    await userEvent.click(within(body).getByRole("button", { name: /資料品質與詳細時間/ }));
    const quality = body.querySelector(".lb-quality") as HTMLElement;
    expect(quality.textContent).toMatch(/目前共識比自身歷史約\d+%的有效月份更集中(（約位於自身有效歷史月份的前 \d+%）)?。|有效月份不足/);
  });

  describe("資料時間與新舊標示（V3.1-T2／#423）：在「資料品質與詳細時間」", () => {
    const TIMES = { target_published_latest: "2026-09-20", target_published_median: "2026-09-01",
                    spot_time: "2026-09-28T14:58:30+00:00", option_quote_time: null as string | null,
                    fetched_at: "2026-09-28T14:59:00+00:00", computed_at: "2026-09-28T15:00:00Z" };
    async function openQuality(detail: Record<string, unknown>) {
      const { spy } = await renderReady({ detail: { ...DETAIL, ...detail } as unknown as Record<string, unknown> });
      await userEvent.click(within(picks()).getByRole("button", { name: /展開 AAA/ }));
      const body = await within(picks()).findByRole("region", { name: "AAA 展開明細" });
      const head = within(body).getByRole("button", { name: /資料品質與詳細時間/ });
      return { spy, body, head };
    }

    it("五種時間各自標示名稱，選擇權報價時間未知照實說；沒有「報價日期」", async () => {
      const { body, head } = await openQuality({ times: TIMES, recency: "unknown" });
      await userEvent.click(head);
      const dl = body.querySelector(".lb-quality") as HTMLElement;
      for (const label of ["分析師目標價發布時間", "股票現價時間", "選擇權報價時間",
                           "資料抓取時間", "分析完成時間"]) {
        expect(within(dl).getByText(label)).toBeInTheDocument();
      }
      expect(dl).toHaveTextContent("選擇權報價時間未知");
      expect(body.textContent).not.toContain("報價日期");
    });

    it("報價時間未知：收合列右側就有一句「上次抓取結果（選擇權報價時間未知）」", async () => {
      const { head } = await openQuality({ times: TIMES, recency: "unknown" });
      expect(head).toHaveTextContent(/上次抓取結果（選擇權報價時間未知）/);
    });

    it("上次有效結果／資料時間較舊只是標籤，沒有任何刷新動作", async () => {
      const known = { ...TIMES, option_quote_time: "2026-09-20T19:00:00+00:00" };
      const { spy, head } = await openQuality({ times: known, recency: "older" });
      expect(head).toHaveTextContent("資料時間較舊（選擇權報價時間");
      expect(calls(spy, "/api/opportunity/search", "POST")).toHaveLength(0);
    });

    it("最新時段的結果不加新舊註記", async () => {
      const known = { ...TIMES, option_quote_time: "2026-09-28T14:45:00+00:00" };
      const { head } = await openQuality({ times: known, recency: "latest_session", last_attempt: null });
      expect(head).not.toHaveTextContent(/上次|較舊|失敗/);
    });

    it("更新失敗／報價不足：收合列提示「最近一次更新失敗」，打開後說明沿用上次結果", async () => {
      const { body, head } = await openQuality({
        times: TIMES, recency: "unknown",
        last_attempt: { at: "2026-09-28T16:00:00Z", status: "quote_insufficient",
                        error: "報價不足", next_retry_at: "2026-09-28T16:15:00Z" } });
      expect(head).toHaveTextContent("最近一次更新失敗");
      await userEvent.click(head);
      const dl = body.querySelector(".lb-quality") as HTMLElement;
      expect(dl).toHaveTextContent("最近嘗試於");
      expect(dl).toHaveTextContent("因選擇權報價不足沒有更新（沿用上次結果）");
      expect(dl).toHaveTextContent("之後可再試");
    });

    it("更新失敗：標「最近嘗試失敗於…：原因」，同樣沿用舊結果", async () => {
      const { body, head } = await openQuality({
        times: TIMES, last_attempt: { at: "2026-09-28T16:00:00Z", status: "failed",
                                      error: "上游暫時失敗", next_retry_at: null } });
      await userEvent.click(head);
      const dl = body.querySelector(".lb-quality") as HTMLElement;
      expect(dl).toHaveTextContent("最近嘗試失敗於");
      expect(dl).toHaveTextContent("上游暫時失敗（沿用上次結果）");
    });
  });
});

describe("操作", () => {
  it("沒有任何輪詢：即使還有尚未分析的列，頁面開著 30 分鐘排行榜 API 也不會再被打（V3.1-T0／#430）", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      const entry = BOARD.picks.boards["vertical-spread"].entries[0];
      const board = { ...BOARD, picks: { ...BOARD.picks, boards: { ...BOARD.picks.boards,
        "vertical-spread": { ...BOARD.picks.boards["vertical-spread"],
                     entries: [{ ...entry, status: "queued" as const, best: null }] } } } };
      const { spy } = await renderReady({ board });
      const before = calls(spy, "/api/opportunity/leaderboard?").length;
      expect(before).toBe(1);                              // 進入頁面：至多一次
      await vi.advanceTimersByTimeAsync(30 * 60_000);
      expect(calls(spy, "/api/opportunity/leaderboard?").length).toBe(before);
      expect(calls(spy, "/api/opportunity/search", "POST")).toHaveLength(0);
    } finally {
      vi.useRealTimers();
    }
  });

  it("存成劇本：在列上（不必展開）；只指名被點的那一列（#433），原地顯示已存成劇本與連結", async () => {
    stubWide();                                                              // 桌面表格版面
    const onSave = vi.fn(async () => ({ id: "new-1" }));
    await renderReady({}, onSave);
    const row = within(picks()).getAllByRole("listitem").find((r) => r.getAttribute("data-symbol") === "AAA")!;
    expect(row).not.toHaveClass("is-open");
    await userEvent.click(within(row).getByRole("button", { name: /^把 AAA .* 存成劇本$/ }));
    // V3.1-T12（#433）：只指名哪一列；原始推薦由後端從已發布結果原樣保存。
    const entry = BOARD.picks.boards["vertical-spread"].entries[0];
    const best = entry.best!;
    expect(onSave).toHaveBeenCalledWith({
      symbol: best.symbol, family: best.family, candidate_key: best.candidate_key,
      // V3.3-B（#448）：連同使用者在列上看到的那一份結果的版本識別，後端發現已不是現在發布的那一份就回 409。
      computed_at: entry.computed_at, consensus_snapshot_id: entry.strategy_snapshot_id });
    expect(await within(row).findByText(/已存成劇本/)).toBeInTheDocument();
    expect(within(row).getByRole("link", { name: "看劇本" })).toHaveAttribute("href", "#/s/new-1");
    expect(row).not.toHaveClass("is-open");                                   // 存成劇本不會展開這一列
  });

  it("手機：存成劇本在展開區的「最佳策略」裡（收合卡片上沒有）；只指名被點的那一列，原地顯示已存成劇本與連結（UX-02／#475）", async () => {
    const onSave = vi.fn(async () => ({ id: "new-2" }));
    await renderReady({}, onSave);
    const row = within(picks()).getAllByRole("listitem").find((r) => r.getAttribute("data-symbol") === "AAA")!;
    expect(within(row).queryByRole("button", { name: /存成劇本$/ })).toBeNull();      // 收合時沒有
    await userEvent.click(within(row).getByRole("button", { name: /展開 AAA/ }));
    const best = within(row).getByRole("region", { name: "AAA 最佳 Spread 策略" });
    await userEvent.click(within(best).getByRole("button", { name: /^把 AAA .* 存成劇本$/ }));
    const entry = BOARD.picks.boards["vertical-spread"].entries[0];
    expect(onSave).toHaveBeenCalledWith({
      symbol: entry.best!.symbol, family: entry.best!.family, candidate_key: entry.best!.candidate_key,
      computed_at: entry.computed_at, consensus_snapshot_id: entry.strategy_snapshot_id });
    expect(await within(best).findByText(/已存成劇本/)).toBeInTheDocument();
    expect(within(best).getByRole("link", { name: "看劇本" })).toHaveAttribute("href", "#/s/new-2");
    expect(row).toHaveClass("is-open");                                         // 在展開區操作，這一列仍是展開的
  });

  it("手機：加入關注在展開區的「最佳策略」裡；加入後重讀排行榜，展開中的列沒有被收掉（UX-02／#475）", async () => {
    const { spy } = await renderReady();
    const row = () => rowsOf(picks()).find((r) => r.dataset.symbol === "EEE")!;
    expect(within(row()).queryByRole("button", { name: /我的關注/ })).toBeNull();        // 收合時沒有
    await userEvent.click(within(row()).getByRole("button", { name: /展開 EEE/ }));
    const best = within(row()).getByRole("region", { name: "EEE 最佳策略" });
    const before = calls(spy, "/api/opportunity/leaderboard?").length;
    await userEvent.click(within(best).getByRole("button", { name: "把 EEE 加入我的關注" }));
    await waitFor(() => expect(calls(spy, "/api/opportunity/watchlist", "POST")).toHaveLength(1));
    await waitFor(() => expect(calls(spy, "/api/opportunity/leaderboard?").length).toBeGreaterThan(before));
    expect(row()).toHaveClass("is-open");                                        // 重讀後仍展開
    expect(within(row()).getByRole("region", { name: "EEE 展開明細" })).toBeInTheDocument();
  });

  it("列上的星號：不必展開，加入我的關注後重讀排行榜，而且正在看的那一列沒有被收掉", async () => {
    stubWide();                                                              // 桌面表格版面
    const { spy } = await renderReady();
    await userEvent.click(within(picks()).getByRole("button", { name: /展開 AAA/ }));
    await within(picks()).findByRole("region", { name: "AAA 展開明細" });
    const before = calls(spy, "/api/opportunity/leaderboard?").length;
    await userEvent.click(await within(picks()).findByRole("button", { name: "把 EEE 加入我的關注" }));
    expect(rowsOf(picks()).find((r) => r.dataset.symbol === "EEE")).not.toHaveClass("is-open");   // 沒有誤觸展開
    await waitFor(() => expect(calls(spy, "/api/opportunity/watchlist", "POST")).toHaveLength(1));
    await waitFor(() => expect(calls(spy, "/api/opportunity/leaderboard?").length).toBeGreaterThan(before));
    const aaa = rowsOf(picks()).find((r) => r.dataset.symbol === "AAA")!;
    expect(aaa).toHaveClass("is-open");                                  // 重讀後仍展開
    expect(within(aaa).getByRole("region", { name: "AAA 展開明細" })).toBeInTheDocument();
    expect(within(picks()).getByRole("button", { name: "把 AAA 移出我的關注" }))
      .toHaveAttribute("aria-pressed", "true");
  });

  it("加入關注的補齊期間顯示「補齊中」（統一狀態目錄的資料面），補齊完成後消失", async () => {
    const { spy } = await renderReady();
    const original = spy.getMockImplementation()!;
    let release: () => void = () => undefined;
    const gate = new Promise<void>((resolve) => { release = resolve; });
    spy.mockImplementation(async (url: string, init?: RequestInit) => {
      if (String(url).startsWith("/api/opportunity/watchlist") && init?.method === "POST") {
        await gate;
      }
      return original(url, init);
    });
    await userEvent.click(within(picks()).getByRole("button", { name: /展開 EEE/ }));
    await userEvent.click(await within(picks()).findByRole("button", { name: "把 EEE 加入我的關注" }));
    expect(await screen.findByText(/補齊中：正在補齊 EEE 的資料/)).toBeInTheDocument();
    release();
    await waitFor(() => expect(screen.queryByText(/補齊中/)).not.toBeInTheDocument());
  });

  it("新增股票（#496）：標題列的「＋ 新增」一次點擊就能開始輸入，再按一次收起", async () => {
    await renderReady();
    const watch = screen.getByRole("region", { name: "我的關注：Spread" });
    expect(within(watch).queryByLabelText("股票代碼或公司名稱")).not.toBeInTheDocument();
    const entry = within(watch).getByRole("button", { name: "＋ 新增" });
    expect(entry).toHaveAttribute("aria-expanded", "false");
    await userEvent.click(entry);
    expect(within(watch).getByLabelText("股票代碼或公司名稱")).toHaveFocus();
    expect(entry).toHaveAttribute("aria-expanded", "true");
    // 不再需要第二次點擊，也沒有舊的兩層入口。
    expect(within(watch).queryByRole("button", { name: "管理" })).not.toBeInTheDocument();
    expect(within(watch).queryByRole("button", { name: "＋ 新增股票" })).not.toBeInTheDocument();
    await userEvent.click(entry);
    expect(within(watch).queryByLabelText("股票代碼或公司名稱")).not.toBeInTheDocument();
  });

  it("零關注（#496）：新增入口仍在，清單寫「尚未加入任何股票」", async () => {
    const empty = { ...BOARD, watch: { symbols: [], boards: Object.fromEntries(
      Object.keys(BOARD.watch.boards).map((f) => [f, { entries: [], total: 0 }])) } };
    await renderReady({ board: empty as unknown as LeaderboardResponse });
    const watch = screen.getByRole("region", { name: "我的關注：Spread" });
    expect(within(watch).getByRole("button", { name: "＋ 新增" })).toBeInTheDocument();
    expect(within(watch).getByText("尚未加入任何股票")).toBeInTheDocument();
  });

  it("顯示更多：要下一頁的系統推薦", async () => {
    const board = { ...BOARD, picks: { ...BOARD.picks, boards: Object.fromEntries(
      Object.entries(BOARD.picks.boards).map(([f, b]) => [f, { ...b, total: 15 }])) } };
    const { spy } = await renderReady({ board });
    await userEvent.click(within(picks()).getByRole("button", { name: /顯示更多/ }));
    await waitFor(() => expect(String(calls(spy, "/api/opportunity/leaderboard?").at(-1)![0]))
      .toContain("limit=20"));
  });

  it("分析師資料更新在掃描設定內：頁尾沒有「分析師資料（進階）」，面板收合時不讀共識清單", async () => {
    const { spy } = await renderReady();
    expect(screen.queryByText("分析師資料（進階）")).toBeNull();      // D7：頁尾區塊已移除
    expect(calls(spy, "/api/opportunity/consensus")).toHaveLength(0);
    await userEvent.click(screen.getByRole("button", { name: /掃描設定/ }));
    await waitFor(() => expect(calls(spy, "/api/opportunity/consensus").length).toBeGreaterThan(0));
  });

  it("Normal：導回首頁、不讀排行榜", async () => {
    const spy = mockApi({ role: "normal" });
    render(<OpportunityPage onSaveAsScenario={vi.fn()} />);
    await waitFor(() => expect(window.location.hash).toBe("#/"));
    expect(calls(spy, "/api/opportunity/leaderboard")).toHaveLength(0);
  });
});
