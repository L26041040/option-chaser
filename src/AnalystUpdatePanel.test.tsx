/**
 * LIVE-T3（#398）：機會搜尋頁的「分析師資料」區塊。狀態與更新回應直接載入
 * `contracts/` 的後端樣本（與後端測試同一份），只覆寫情境需要的欄位。
 *
 * 守的事：「更新分析師資料」依 `remaining` 自動續跑、即時顯示進度、完成後
 * 重讀狀態與共識清單；每日上限停下並照實說；「重試」真的送出那一檔；冷卻中
 * 停用並顯示剩餘時間與原因、時間到可以按；後端拒絕照實顯示；Normal 看不到。
 */
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import consensusSample from "../contracts/opportunity_consensus_sample.json";
import statusSample from "../contracts/opportunity_consensus_status_sample.json";
import updateSample from "../contracts/opportunity_consensus_update_sample.json";
import searchSample from "../contracts/opportunity_search_sample.json";
import leaderboardSample from "../contracts/opportunity_leaderboard_sample.json";
import OpportunityPage from "./OpportunityPage";
import type {
  ConsensusRefreshStatusResponse,
  ConsensusUpdateResponse,
  OpportunityConsensusResponse,
} from "./api";
import type { Role } from "./superuser";

const CONSENSUS = consensusSample as unknown as OpportunityConsensusResponse;
const STATUS = statusSample as unknown as ConsensusRefreshStatusResponse;
const UPDATE = updateSample as unknown as ConsensusUpdateResponse;

type Reply = { status: number; body: unknown };

function res(status: number, body: unknown): Response {
  return { ok: status < 400, status, headers: new Headers(),
           json: async () => body } as Response;
}

/** `update`／`status`／`consensus` 依序回下一個（最後一個重複）。 */
function mockApi({
  role = "superuser" as Role,
  status = [{ status: 200, body: STATUS }] as Reply[],
  update = [{ status: 200, body: { ...UPDATE, remaining: [] } }] as Reply[],
  consensus = [CONSENSUS] as OpportunityConsensusResponse[],
  autoUpdate = [] as Reply[],
} = {}) {
  let u = 0;
  let s = 0;
  let c = 0;
  let a = 0;
  const spy = vi.fn(async (url: string, init?: RequestInit) => {
    const path = String(url);
    if (path.startsWith("/api/auth/status")) return res(200, { role });
    // V3-02（#411）：「我的關注」區塊——本檔不測它（見 WatchlistPanel.test.tsx）。
    // V3-05（#414）：排行榜與設定（本檔不測它們，見 OpportunityPage.test.tsx）。
    if (path.startsWith("/api/settings")) {
      return res(200, { market_data: { mode: "default", provider: null },
                        historical_iv: { mode: "default", provider: null },
                        opportunity_search: { strategies: ["single-leg", "vertical-spread", "butterfly"],
                                              sort: "return" } });
    }
    if (path.startsWith("/api/opportunity/leaderboard")) {
      return res(200, { ...leaderboardSample, source: consensus[0].source });
    }
    if (path.startsWith("/api/opportunity/watchlist")) {
      return res(200, { items: [], limit: 30,
                        source: { configured: true, name: "x", is_fixture: false } });
    }
    if (path.startsWith("/api/opportunity/analyst-auto-update")) {
      const r = autoUpdate[Math.min(a++, autoUpdate.length - 1)];
      return res(r.status, r.body);
    }
    if (path.startsWith("/api/opportunity/consensus/status")) {
      const r = status[Math.min(s++, status.length - 1)];
      return res(r.status, r.body);
    }
    if (path.startsWith("/api/opportunity/consensus/update")) {
      const r = update[Math.min(u++, update.length - 1)];
      return res(r.status, r.body);
    }
    if (path.startsWith("/api/opportunity/consensus")) {
      return res(200, consensus[Math.min(c++, consensus.length - 1)]);
    }
    if (path.startsWith("/api/opportunity/search")) {
      return res(200, { ...searchSample, remaining: [] });
    }
    if (path === "/api/opportunity/scan") {
      // 真的後端每批回應一定帶 `budget`／`market_open`（面板讀 `budget.over_budget`）。
      return init?.method === "POST"
        ? res(200, { scan: null, done: true, message: null, stopped_reason: null, market_open: true,
                     budget: { used: 0, budget: 300, over_budget: false, budget_day: "2026-09-28",
                               resume_at: null, label: "程式內量測" } })
        : res(404, { detail: "not mocked" });
    }
    return res(404, { detail: "not mocked" });
  });
  vi.stubGlobal("fetch", spy);
  return spy;
}

const callsTo = (spy: ReturnType<typeof mockApi>, path: string) =>
  spy.mock.calls.filter(([url]) => String(url) === path);
const updateBodies = (spy: ReturnType<typeof mockApi>) =>
  callsTo(spy, "/api/opportunity/consensus/update")
    .map(([, init]) => JSON.parse(String(init?.body)));

const noSave = () => Promise.reject(new Error("unused"));

/** V3.5（#481 D7）：分析師資料更新收在「掃描設定」面板裡（頁尾的「分析師資料（進階）」已移除），先打開。 */
async function renderOpened() {
  render(<OpportunityPage onSaveAsScenario={vi.fn(noSave)} />);
  await userEvent.click(await screen.findByRole("button", { name: /掃描設定/ }));
}

async function renderPanel(opts: Parameters<typeof mockApi>[0] = {}) {
  const spy = mockApi(opts);
  await renderOpened();
  const panel = await screen.findByRole("region", { name: "分析師資料" });
  await within(panel).findByRole("listitem", { name: "今日更新" });
  return { spy, panel };
}

function withSymbol(symbol: string, over: object): ConsensusRefreshStatusResponse {
  return { ...STATUS,
           symbols: STATUS.symbols.map((x) => (x.symbol === symbol ? { ...x, ...over } : x)) };
}

beforeEach(() => {
  window.location.hash = "#/opportunity";
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  window.location.hash = "";
});

describe("分析師資料：權限", () => {
  it("Normal：看不到更新／重試按鈕，也不打狀態或更新端點", async () => {
    const spy = mockApi({ role: "normal" });
    render(<OpportunityPage onSaveAsScenario={vi.fn(noSave)} />);
    await waitFor(() => expect(window.location.hash).toBe("#/"));
    expect(screen.queryByRole("button", { name: "更新分析師資料" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /重試/ })).not.toBeInTheDocument();
    expect(callsTo(spy, "/api/opportunity/consensus/status")).toEqual([]);
    expect(callsTo(spy, "/api/opportunity/consensus/update")).toEqual([]);
  });

  it.each(["superuser", "superadmin"] as const)("%s 看得到狀態與更新按鈕", async (role) => {
    const { panel } = await renderPanel({ role });
    const facts = within(panel).getByRole("list", { name: "資料狀態" });
    expect(within(facts).getByRole("listitem", { name: "資料日期" })).toHaveTextContent("2026-09-28");
    expect(within(facts).getByRole("listitem", { name: "今日更新" }))
      .toHaveTextContent("已完成 24／57 檔、失敗 1 檔");
    expect(within(facts).getByRole("listitem", { name: "今日上游呼叫" }))
      .toHaveTextContent("25／900 次");
    // V3.1-T0（#430）：沒有任何自動排程，畫面也不再有「排程」這一列。
    expect(within(facts).queryByRole("listitem", { name: "排程" })).not.toBeInTheDocument();
    expect(within(panel).getByRole("button", { name: "更新分析師資料" })).toBeEnabled();
  });
});

describe("分析師資料更新：單一入口（V3.5 #481 D7）", () => {
  it("按「更新分析師資料」＝啟動「分析師資料更新」掃描（mode=analyst），不再送舊的獨立更新請求", async () => {
    const { spy, panel } = await renderPanel();
    await userEvent.click(within(panel).getByRole("button", { name: "更新分析師資料" }));
    await waitFor(() => expect(callsTo(spy, "/api/opportunity/scan")
      .filter(([, init]) => init?.method === "POST")).toHaveLength(1));
    const post = callsTo(spy, "/api/opportunity/scan").find(([, init]) => init?.method === "POST")!;
    expect(JSON.parse(String(post[1]?.body))).toEqual({ scope: "all", mode: "analyst" });
    expect(updateBodies(spy)).toEqual([]);              // 舊的 /consensus/update 流程不再由這顆按鈕觸發
  });
});

describe("分析師資料：重試", () => {
  it("冷卻中停用並顯示剩餘時間與原因；時間到可以按，按下真的送出那一檔", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    vi.setSystemTime(new Date("2026-09-28T13:00:00Z"));   // GGG 13:08:20 才能重試
    const after = withSymbol("GGG", { state: "done", error: null, retries_today: 1,
                                      next_retry_at: null, as_of: "2026-09-28" });
    const { spy, panel } = await renderPanel({
      status: [{ status: 200, body: STATUS }, { status: 200, body: after }],
      update: [{ status: 200, body: { ...UPDATE, processed_symbols: ["GGG"],
                                      remaining: [] } }] });
    const item = within(panel).getByRole("listitem", { name: "GGG" });
    const button = within(item).getByRole("button", { name: "重試 GGG" });
    expect(button).toBeDisabled();
    expect(item).toHaveTextContent("逾時（測試資料模擬上游失敗）");
    expect(item).toHaveTextContent("上次失敗，冷卻中，還要約 8 分 20 秒才能重試");

    act(() => { vi.advanceTimersByTime(501_000); });
    await waitFor(() => expect(button).toBeEnabled());
    expect(item).not.toHaveTextContent("冷卻中");

    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    await user.click(button);
    await waitFor(() => expect(updateBodies(spy)).toEqual([{ symbols: ["GGG"] }]));
    await waitFor(() =>
      expect(within(panel).queryByRole("listitem", { name: "GGG" })).not.toBeInTheDocument());
  });

  it("後端拒絕重試（例如每日上限）：在那一檔下照實顯示", async () => {
    const ready = withSymbol("GGG", { state: "retry_ready", next_retry_at: null,
                                      retryable_now: true });
    const { panel } = await renderPanel({
      status: [{ status: 200, body: ready }],
      update: [{ status: 429, body: { detail: {
        stage: "consensus_daily_cap",
        message: "今日分析師資料的上游呼叫已達每日上限，下一個交易日可再手動更新" } } }] });
    await userEvent.click(within(panel).getByRole("button", { name: "重試 GGG" }));
    const item = within(panel).getByRole("listitem", { name: "GGG" });
    expect(await within(item).findByRole("alert"))
      .toHaveTextContent("今日分析師資料的上游呼叫已達每日上限");
  });

  it("重試用完：停用並說明明天可再手動更新（沒有自動更新）", async () => {
    const { panel } = await renderPanel({ status: [{ status: 200, body: withSymbol("GGG", {
      state: "exhausted", retries_today: 3,
      next_retry_at: "2026-09-29T04:00:00+00:00" }) }] });
    const item = within(panel).getByRole("listitem", { name: "GGG" });
    expect(within(item).getByRole("button", { name: "重試 GGG" })).toBeDisabled();
    expect(item).toHaveTextContent("今日已重試 3 次");
    expect(item).toHaveTextContent("今天的重試次數已用完，明天可再手動更新");   // 美東 9/28 是週一
    expect(item).not.toHaveTextContent("自動更新");
  });
});

// ---------- LIVE-T5（#401）：資料狀態與三種狀態的畫面與按鈕 ----------

/** 今天全部更新成功、沒有失敗的狀態。 */
const ALL_DONE: ConsensusRefreshStatusResponse = {
  ...STATUS, upstream_calls_today: 57,
  progress: { total: 57, done: 57, failed: 0, pending: 0, in_progress: 0 },
  symbols: STATUS.symbols.map((x) => ({ ...x, state: "done", error: null, next_retry_at: null,
                                        retryable_now: false, as_of: "2026-09-28" })),
};
const REAL: OpportunityConsensusResponse = {
  ...CONSENSUS, source: { configured: true, name: "yahoo-udh", is_fixture: false },
};
/** 掃描範圍 7 檔中 `symbols` 這幾檔還沒建立（後端 `not_built` 的同一判準）。 */
function building(base: OpportunityConsensusResponse, symbols: string[]): OpportunityConsensusResponse {
  const items = base.items.map((i) => symbols.includes(i.symbol)
    ? { ...i, status: "no_data" as const, mean: null, dispersion: null, percentile: null,
        n_analysts: 0, history_points: 0, as_of: null, reasons: ["no_data: 尚未更新"],
        gate: { first: false, second: false, selected: false, reasons: [] } }
    : i);
  return { ...base, items, universe: { ...base.universe, not_built: symbols.length } };
}
const phaseTag = (panel: HTMLElement) =>
  within(panel).getByRole("heading", { name: /^分析師資料/ });
const fact = (panel: HTMLElement, name: string) =>
  within(within(panel).getByRole("list", { name: "資料狀態" })).getByRole("listitem", { name });

describe("資料狀態（LIVE-T5／#401）", () => {
  it("就緒：顯示真實來源、資料日期、已建立／掃描範圍、符合條件檔數；沒有搜尋按鈕（排行榜自動計算）", async () => {
    const { spy, panel } = await renderPanel({ consensus: [REAL],
                                               status: [{ status: 200, body: ALL_DONE }] });
    expect(phaseTag(panel)).toHaveTextContent("就緒");
    expect(fact(panel, "資料來源")).toHaveTextContent("真實分析師資料");
    expect(fact(panel, "資料日期")).toHaveTextContent("2026-09-28");
    expect(fact(panel, "已建立")).toHaveTextContent("6／7 檔");   // GGG 抓取失敗不算
    expect(fact(panel, "符合條件")).toHaveTextContent("2 檔");
    expect(within(panel).getByRole("status"))
      .toHaveTextContent("資料已就緒。排行榜的選擇權策略要由你手動「刷新行情」才會計算。");
    expect(screen.queryByText("測試資料，非真實市場資料")).not.toBeInTheDocument();
    expect(within(panel).getByRole("button", { name: "更新分析師資料" })).toBeEnabled();

    // V3-05（#414）：沒有「搜尋選擇權」按鈕——排行榜由背景分析自動計算。
    expect(screen.queryByRole("button", { name: "搜尋選擇權" })).not.toBeInTheDocument();
    expect(callsTo(spy, "/api/opportunity/search")).toHaveLength(0);
  });

  it("測試資料：資料來源寫明測試資料，頁首常駐標示", async () => {
    const { panel } = await renderPanel({ status: [{ status: 200, body: ALL_DONE }] });
    expect(fact(panel, "資料來源")).toHaveTextContent("測試資料（非真實市場資料）");
    expect(screen.getByRole("banner", { name: "分析師頁首" }))
      .toHaveTextContent("測試資料，非真實市場資料");
  });

  it("建立中（一檔都沒建）：「開始建立」啟動分析師資料更新掃描", async () => {
    const empty = building(REAL, REAL.items.map((i) => i.symbol));
    const { spy, panel } = await renderPanel({
      consensus: [empty, REAL],
      status: [{ status: 200, body: { ...STATUS, symbols: [], progress:
        { total: 7, done: 0, failed: 0, pending: 7, in_progress: 0 }, upstream_calls_today: 0 } },
               { status: 200, body: ALL_DONE }] });
    expect(phaseTag(panel)).toHaveTextContent("建立中");
    expect(fact(panel, "已建立")).toHaveTextContent("0／7 檔");
    expect(within(panel).getByRole("status")).toHaveTextContent("掃描股票範圍內 7 檔都還沒建立");

    // V3.5（#481）：「開始建立」也走同一個入口＝啟動「分析師資料更新」掃描
    await userEvent.click(within(panel).getByRole("button", { name: "開始建立" }));
    await waitFor(() => expect(callsTo(spy, "/api/opportunity/scan")
      .filter(([, init]) => init?.method === "POST")).toHaveLength(1));
    expect(updateBodies(spy)).toEqual([]);
  });

  it("建立中（部分建立）：顯示進度與「繼續更新」", async () => {
    const partial = building(REAL, ["BBB", "CCC"]);
    const { panel } = await renderPanel({ consensus: [partial, REAL] });
    await within(panel).findByRole("listitem", { name: "今日更新" });
    expect(phaseTag(panel)).toHaveTextContent("建立中");
    expect(fact(panel, "已建立")).toHaveTextContent("4／7 檔");
    expect(within(panel).getByRole("status")).toHaveTextContent(
      "資料建立中：已建立 4／7 檔。按「繼續更新」接著建立；沒有自動更新，建好之後的選擇權策略由你手動計算。");
    expect(within(panel).getByRole("button", { name: "繼續更新" })).toBeEnabled();
  });

  it("失敗（冷卻中）：狀態說幾檔失敗，重試停用並顯示剩餘時間；更新鈕仍可按", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    vi.setSystemTime(new Date("2026-09-28T13:00:00Z"));
    const { panel } = await renderPanel({ consensus: [REAL] });
    expect(phaseTag(panel)).toHaveTextContent("更新失敗");
    expect(within(panel).getByRole("status"))
      .toHaveTextContent("1 檔更新失敗：原因與重試方式列在下方。其餘股票照常計算。");
    const item = within(panel).getByRole("listitem", { name: "GGG" });
    expect(item).toHaveTextContent("逾時（測試資料模擬上游失敗）");
    expect(within(item).getByRole("button", { name: "重試 GGG" })).toBeDisabled();
    expect(item).toHaveTextContent("還要約 8 分 20 秒才能重試");
    expect(within(panel).getByRole("button", { name: "更新分析師資料" })).toBeEnabled();
  });

  it("已達今日上限：更新與重試都停用，說明明天可再手動更新，不送任何更新請求", async () => {
    const capped = withSymbol("GGG", { state: "retry_ready", next_retry_at: null,
                                       retryable_now: true });
    const { spy, panel } = await renderPanel({ consensus: [REAL], status: [{ status: 200,
      body: { ...capped, upstream_calls_today: 400, daily_cap: 400 } }] });
    expect(phaseTag(panel)).toHaveTextContent("已達今日上限");
    expect(within(panel).getByRole("status")).toHaveTextContent(
      "今日上游呼叫已達每日上限（400／400 次），今天不能再更新或重試，明天可再手動更新。");
    expect(within(panel).getByRole("button", { name: "更新分析師資料" })).toBeDisabled();
    const item = within(panel).getByRole("listitem", { name: "GGG" });
    expect(within(item).getByRole("button", { name: "重試 GGG" })).toBeDisabled();
    expect(item).toHaveTextContent("今日上游呼叫已達每日上限，明天可再手動更新");
    expect(updateBodies(spy)).toEqual([]);
    // 已建立的資料照常可以用。
  });

  it("來源限流（429）暫停中：更新與重試都停用，說明還要等多久，不送更新請求", async () => {
    const paused = withSymbol("GGG", { state: "retry_ready", next_retry_at: null,
                                       retryable_now: true });
    const until = new Date(Date.now() + 20 * 60_000).toISOString();
    const { spy, panel } = await renderPanel({ consensus: [REAL], status: [{ status: 200,
      body: { ...paused, rate_limited_until: until } }] });
    expect(phaseTag(panel)).toHaveTextContent("來源限流中");
    expect(within(panel).getByRole("status")).toHaveTextContent("資料來源限流（429）");
    expect(within(panel).getByRole("button", { name: "更新分析師資料" })).toBeDisabled();
    const item = within(panel).getByRole("listitem", { name: "GGG" });
    expect(within(item).getByRole("button", { name: "重試 GGG" })).toBeDisabled();
    expect(updateBodies(spy)).toEqual([]);
  });

  it("超出每日更新範圍：一句話說明，已建立只算範圍內，不停在建立中", async () => {
    const outside = building(REAL, ["FFF"]);
    const consensus = { ...outside, universe: { ...outside.universe, not_built: 0,
                                                out_of_scope: 1, out_of_scope_symbols: ["FFF"] } };
    const { panel } = await renderPanel({ consensus: [consensus],
                                          status: [{ status: 200, body: ALL_DONE }] });
    expect(phaseTag(panel)).toHaveTextContent("就緒");
    expect(within(panel).getByText("1 檔超出每日更新範圍，不會更新")).toBeInTheDocument();
    expect(fact(panel, "已建立")).toHaveTextContent("5／6 檔");   // FFF 不在範圍、GGG 失敗
    expect(screen.queryByText(/資料建立中/)).not.toBeInTheDocument();
  });

  it("已達今日上限且當天是美東週五：說下週一可再手動更新", async () => {
    const { panel } = await renderPanel({ consensus: [REAL], status: [{ status: 200,
      body: { ...STATUS, today: "2026-09-25", upstream_calls_today: 400, daily_cap: 400,
              } }] });
    expect(within(panel).getByRole("status")).toHaveTextContent("下週一可再手動更新");
  });

  it("緊急關閉：說明來源已關閉，沒有任何更新、重試或搜尋按鈕，也不打狀態端點", async () => {
    const off: OpportunityConsensusResponse = {
      ...CONSENSUS, source: { configured: false, name: null, is_fixture: false }, items: [],
      universe: { ...CONSENSUS.universe, with_data: 0, insufficient: 0, not_built: 0, as_of: null },
      message: "尚未設定分析師資料來源" };
    const spy = mockApi({ consensus: [off] });
    render(<OpportunityPage onSaveAsScenario={vi.fn(noSave)} />);
    expect(await screen.findByRole("heading", { name: "分析師資料來源已關閉" })).toBeInTheDocument();
    expect(screen.getByText(/緊急關閉開關生效中/)).toBeInTheDocument();
    expect(screen.queryByText(/尚未設定/)).not.toBeInTheDocument();
    // V3-02（#411）：「我的關注」的加入／移除不打上游，緊急關閉時照常可用；
    // 這裡要確認的是沒有任何更新、重試或搜尋按鈕。
    expect(screen.queryByRole("button", { name: /更新|重試|搜尋/ })).not.toBeInTheDocument();
    expect(callsTo(spy, "/api/opportunity/consensus/status")).toEqual([]);
  });
});

// ---------- V2-01（#404）：資料狀態顯示目前使用的掃描股票範圍 ----------

describe("資料狀態：掃描股票範圍（V2-01／#404）", () => {
  it("自訂清單：顯示範圍名稱，沒有版本日期", async () => {
    const { panel } = await renderPanel();
    expect(fact(panel, "掃描股票範圍")).toHaveTextContent(/^掃描股票範圍自訂清單$/);
  });

  it("S&P 500 成分股：顯示名稱與清單版本日期", async () => {
    const sp500: OpportunityConsensusResponse = {
      ...CONSENSUS,
      universe: { ...CONSENSUS.universe, id: "sp500", label: "S&P 500 成分股",
                  version_date: "2026-11-08" },
    };
    const { panel } = await renderPanel({ consensus: [sp500] });
    expect(fact(panel, "掃描股票範圍"))
      .toHaveTextContent("S&P 500 成分股（版本 2026-11-08）");
  });
});

describe("自動更新排程（#481）", () => {
  const auto = (over: Partial<NonNullable<OpportunityConsensusResponse["auto_update"]>> = {}) => ({
    enabled: true, frequency: "monthly" as const, can_edit: false,
    options: [{ id: "weekly", label: "每週一次" }, { id: "monthly", label: "每月一次" },
              { id: "off", label: "關閉" }],
    last_success_at: "2026-09-01T00:00:00Z", next_due_at: "2026-10-01T00:00:00Z", ...over,
  });
  const withAuto = (over = {}) => [{ ...CONSENSUS, auto_update: auto(over) }];

  it("非 Super Admin 只能看：目前頻率、上次成功與下次預計", async () => {
    const { panel } = await renderPanel({ consensus: withAuto() });
    const block = within(panel).getByRole("group", { name: "自動更新" });
    expect(block).toHaveTextContent("每月一次");
    expect(block).toHaveTextContent(/上次成功更新/);
    expect(block).toHaveTextContent(/下次預計/);
    expect(within(block).queryByRole("combobox")).not.toBeInTheDocument();
  });

  it("此環境沒啟用排程時照實說，不顯示下次預計", async () => {
    const { panel } = await renderPanel({ consensus: withAuto({ enabled: false }) });
    const block = within(panel).getByRole("group", { name: "自動更新" });
    expect(block).toHaveTextContent("此環境尚未啟用自動更新");
    expect(block).not.toHaveTextContent(/下次預計/);
  });

  it("舊後端沒有這個欄位就不顯示", async () => {
    const { auto_update: _absent, ...old } = CONSENSUS;
    const { panel } = await renderPanel({ consensus: [old] });
    expect(within(panel).queryByRole("group", { name: "自動更新" })).not.toBeInTheDocument();
  });

  it("Super Admin 改頻率：送出、換成回應的值；被拒絕時照實顯示並還原", async () => {
    const { panel, spy } = await renderPanel({
      consensus: withAuto({ can_edit: true }),
      autoUpdate: [{ status: 200, body: auto({ can_edit: true, frequency: "weekly" }) },
                   { status: 401, body: { detail: "unauthorized" } }],
    });
    const block = within(panel).getByRole("group", { name: "自動更新" });
    const select = within(block).getByRole("combobox", { name: "更新頻率" });
    await userEvent.selectOptions(select, "weekly");
    await waitFor(() => expect(select).toHaveValue("weekly"));
    const put = spy.mock.calls.find(([u]) => String(u) === "/api/opportunity/analyst-auto-update");
    expect(put?.[1]?.method).toBe("PUT");
    expect(JSON.parse(String(put?.[1]?.body))).toEqual({ frequency: "weekly" });
    await userEvent.selectOptions(select, "off");
    await within(block).findByRole("alert");
    expect(select).toHaveValue("weekly");
  });
});
