/**
 * 掃描進度區（V3.1-T8／#425；V3.2 #443／#444 逐檔發布），整合在機會頁。釘住：
 * - 進頁只讀一次掃描狀態（0 POST）；沒有計時器自動開始、自動繼續；
 * - 「刷新行情」逐批續跑；**已發布成果有變就重讀排行榜**（只讀資料庫），沒有變就不重讀；
 * - 「繼續上次掃描」只帶 scan_id（不是新掃描）；放棄要二次確認，只停止剩餘工作；
 * - 中斷：兩種工作各自的原因與可恢復時間，停止送請求，不自動繼續；
 * - 預算用盡：按鈕停用並說明；休市：開始前提醒、可選擇仍要開始；
 * - 離開頁面就不再送請求；V3.2 的兩條進度、三個數字與設計稿一致。
 */
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import boardSample from "../contracts/opportunity_leaderboard_sample.json";
import OpportunityPage from "./OpportunityPage";
import type { LeaderboardResponse, ScanBudget, ScanView } from "./api";
import { scanV2, scanView } from "./scanTestKit";
import { resetStrategyPolicyForTest } from "./strategyPolicy";

const BOARD = boardSample as unknown as LeaderboardResponse;
const ALL = ["single-leg", "vertical-spread"];

function res(status: number, body: unknown): Response {
  return { ok: status < 400, status, headers: new Headers(),
           json: async () => body } as Response;
}

const budget = (over: Partial<ScanBudget> = {}): ScanBudget => ({
  used: 12.4, budget: 300, over_budget: false, budget_day: "2026-09-28",
  resume_at: null, label: "", ...over,
});

function batch(scan: ScanView | null, over: Record<string, unknown> = {}) {
  return { scan, budget: budget(), market_open: true, stopped_reason: null, message: null,
           done: false, ...over };
}

const PUBLISHED = scanView({
  status: "partial", step: "done", step_number: 5, step_label: "已發布", can_continue: false,
  published_at: "2026-09-28T01:05:00Z", finished_at: "2026-09-28T01:05:00Z",
  banner: { kind: "partial", label: "部分結果：3 檔已更新、2 檔沿用上次結果" },
});

interface Fake {
  open: ScanView | null;
  last: ScanView | null;
  budget: ScanBudget;
  marketOpen: boolean;
  /** 每次 POST /api/opportunity/scan 依序回的內容；物件帶 `status` 就是錯誤回應。 */
  posts: unknown[];
  /** 排行榜回應帶的「最近一次發布」（頂端標示用）。 */
  boardScan: ScanView | null;
}

function mockApi(init: Partial<Fake> = {}) {
  const fake: Fake = { open: null, last: null, budget: budget(), marketOpen: true,
                       posts: [], boardScan: null, ...init };
  const log = { scanPosts: [] as unknown[], abandons: [] as unknown[], pauses: [] as unknown[],
                leaderboardAtPost: [] as number[], leaderboard: 0, scanGets: 0 };
  const spy = vi.fn(async (url: string, req?: RequestInit) => {
    const u = String(url);
    const method = req?.method ?? "GET";
    if (u.startsWith("/api/auth/status")) return res(200, { role: "superuser" });
    if (u.startsWith("/api/strategy-policy")) {
      return res(200, { catalog: [], enabled: ALL, default: ALL, updated_at: null });
    }
    if (u.startsWith("/api/settings")) {
      const opp = { universe_id: "sp500", custom_symbols: [], percentile_max: 20, dispersion_max: 10,
                    strategies: ALL, sort: "return" };
      return res(200, { market_data: { mode: "default", provider: null, default_label: "Cboe" },
                        historical_iv: { mode: "default", provider: null, default_label: "無" },
                        opportunity_search: opp,
                        opportunity_search_options: {
                          universes: [{ id: "sp500", label: "S&P 500 成分股", provisional: false,
                                        symbol_count: 503, version_date: "2026-11-08" }],
                          strategies: ALL, sorts: BOARD.sort_options, custom_symbols_max: 50, defaults: opp },
                        updated_at: null });
    }
    if (u.startsWith("/api/opportunity/scan/pause")) {
      log.pauses.push(JSON.parse(String(req!.body)));
      fake.open = fake.open === null ? null : {
        ...fake.open, status: "interrupted", phase: "paused",
        interrupt: { reason: "paused", label: "已手動暫停", resume_at: null, auto_resume: false } };
      return res(200, batch(fake.open));
    }
    if (u.startsWith("/api/opportunity/scan/abandon")) {
      log.abandons.push(JSON.parse(String(req!.body)));
      fake.open = null;
      return res(200, { scan: null, last_published: fake.last });
    }
    if (u.startsWith("/api/opportunity/scan")) {
      if (method === "POST") {
        log.scanPosts.push(JSON.parse(String(req!.body)));
        log.leaderboardAtPost.push(log.leaderboard);
        const next = fake.posts.shift();
        if (next && typeof next === "object" && "status" in (next as object)) {
          const e = next as { status: number; body: unknown };
          return res(e.status, e.body);
        }
        return res(200, next);
      }
      log.scanGets += 1;
      return res(200, { scan: fake.open, last_published: fake.last, budget: fake.budget,
                        market_open: fake.marketOpen, can_start: fake.open === null || fake.open.trigger === "auto",
                        source: BOARD.source });
    }
    if (u.startsWith("/api/opportunity/leaderboard")) {
      log.leaderboard += 1;
      return res(200, { ...BOARD, scan: fake.boardScan });
    }
    if (u.startsWith("/api/opportunity/watchlist")) {
      return res(200, { items: [], limit: 30, source: BOARD.source });
    }
    return res(404, { detail: "not mocked" });
  });
  vi.stubGlobal("fetch", spy);
  return { fake, log, spy };
}

async function renderReady(init: Partial<Fake> = {}) {
  const api = mockApi(init);
  const view = render(<OpportunityPage onSaveAsScenario={vi.fn()} />);
  await screen.findByRole("region", { name: /系統推薦/ });
  await screen.findByText(/今日程式測得 CPU 已用/);
  return { ...api, view };
}

const tick = () => act(async () => { await new Promise((r) => setTimeout(r, 30)); });

beforeEach(() => {
  resetStrategyPolicyForTest();
  window.location.hash = "#/opportunity";
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  window.location.hash = "";
});

describe("掃描面板：進頁只讀、不自動開始", () => {
  it("進頁只讀一次掃描狀態，沒有任何掃描 POST；排行榜 API 只呼叫一次", async () => {
    const { log } = await renderReady();
    await tick();
    expect(log.scanGets).toBe(1);
    expect(log.scanPosts).toHaveLength(0);
    expect(log.leaderboard).toBe(1);
    expect(screen.getByRole("button", { name: "刷新行情" })).toBeEnabled();
    expect(screen.getByText("今日程式測得 CPU 已用 12／300 秒（程式內量測，非 Vercel 計費用量）"))
      .toBeInTheDocument();
  });

  it("改類型、排序只重讀排行榜，不碰掃描（0 次掃描 POST、掃描狀態不再重讀）", async () => {
    const { log } = await renderReady();
    // UX-02（#475）：策略類型單選在頁首「掃描設定」面板裡（預設收合，同一顆按鈕開關）。
    await userEvent.click(screen.getByRole("button", { name: /掃描設定/ }));
    const settings = within(screen.getByRole("region", { name: "掃描設定" }));
    await userEvent.click(settings.getByRole("radio", { name: "Call / Put" }));   // 單選切換
    await userEvent.selectOptions(settings.getByRole("combobox", { name: "排序方式" }),
                                  BOARD.sort_options[1].id);
    await tick();
    expect(log.scanPosts).toHaveLength(0);
    expect(log.scanGets).toBe(1);
  });
});

describe("刷新行情：逐批續跑到發布", () => {
  it("逐檔發布：已發布成果有變才重讀排行榜（只讀）；沒有變就不重讀；完成後顯示「掃描完成」", async () => {
    const v = (consensus: number, strategies: number, over: Partial<ScanView> = {}) =>
      scanV2({ published: { consensus, strategies }, ...over });
    const { log, fake } = await renderReady({
      posts: [batch(v(1, 0)), batch(v(1, 0)), batch(v(2, 1)),
              batch(PUBLISHED, { done: true })],
    });
    fake.boardScan = PUBLISHED;
    await userEvent.click(screen.getByRole("button", { name: "刷新行情" }));
    await waitFor(() => expect(log.scanPosts).toHaveLength(4));
    expect(log.scanPosts).toEqual([{ scope: "all", mode: "quotes" }, { scan_id: "s1" }, { scan_id: "s1" },
                                   { scan_id: "s1" }]);
    // DB-02（#470）：進頁 1 次；第一批有了第一個已發布成果 → 立即重讀 1 次（前緣）；第二批沒有變化＝不重讀；
    // 第三批又多發布，但在 60 秒節流視窗內 → 不另外重讀，合併進後面；完成那一批立即重讀 1 次（把合併的一起帶上，
    // 也不因「發布完成」再重複一次）。改善前是 4 次（第三批多一次）。
    await waitFor(() => expect(log.leaderboard).toBe(3));
    await tick();
    expect(log.leaderboard).toBe(3);
    expect(await screen.findByText("掃描完成")).toBeInTheDocument();
  });

  // #481：分析師資料更新不發布策略（沒有 `published_at`），完成時仍要立即重讀一次（共識可能變了），且只一次。
  it("分析師資料更新走完：立即重讀排行榜一次，之後不再多讀", async () => {
    const a = (consensus: number, over: Partial<ScanView> = {}) =>
      scanV2({ mode: "analyst", published: { consensus, strategies: 0 }, ...over });
    const { log } = await renderReady({
      posts: [batch(a(1)), batch(a(2)),
              batch(a(2, { status: "complete", step: "done", can_continue: false,
                           published_at: null, finished_at: "2026-09-28T01:05:00Z" }), { done: true })],
    });
    await userEvent.click(screen.getByRole("button", { name: "刷新行情" }));
    await waitFor(() => expect(log.scanPosts).toHaveLength(3));
    // 進頁 1 次＋第一批 1 次（前緣）＋完成那一批立即 1 次（把節流中的第二批一起帶上）。
    await waitFor(() => expect(log.leaderboard).toBe(3));
    await tick();
    expect(log.leaderboard).toBe(3);
  });

  it("休市：開始前提醒；「先不要」不送請求，「仍要開始」才開始", async () => {
    const { log } = await renderReady({
      marketOpen: false, posts: [batch(PUBLISHED, { done: true })],
    });
    await userEvent.click(screen.getByRole("button", { name: "刷新行情" }));
    const dialog = screen.getByRole("alertdialog", { name: "休市提醒" });
    expect(dialog).toHaveTextContent("美股目前休市");
    await userEvent.click(screen.getByRole("button", { name: "先不要" }));
    await tick();
    expect(log.scanPosts).toHaveLength(0);
    await userEvent.click(screen.getByRole("button", { name: "刷新行情" }));
    await userEvent.click(screen.getByRole("button", { name: "仍要開始" }));
    await waitFor(() => expect(log.scanPosts).toEqual([{ scope: "all", mode: "quotes" }]));
  });

  it("「刷新關注行情」＝scope watch", async () => {
    const { log } = await renderReady({ posts: [batch(PUBLISHED, { done: true })] });
    await userEvent.click(screen.getByRole("button", { name: "刷新關注行情" }));
    await waitFor(() => expect(log.scanPosts).toEqual([{ scope: "watch", mode: "quotes" }]));
  });

  it("中途中斷：停止送請求、顯示步驟／原因／可恢復時間、不自動繼續、排行榜不重讀", async () => {
    const interrupted = scanView({
      status: "interrupted",
      interrupt: { reason: "daily_cpu", label: "今日程式測得 CPU 預算已用完",
                   resume_at: "2026-09-28T16:00:00Z" },
    });
    const { log } = await renderReady({
      posts: [batch(scanView()), batch(interrupted, {
        stopped_reason: "daily_cpu", message: "今日預算用盡", done: false })],
    });
    await userEvent.click(screen.getByRole("button", { name: "刷新行情" }));
    await waitFor(() => expect(log.scanPosts).toHaveLength(2));
    await tick();
    await tick();
    expect(log.scanPosts).toHaveLength(2);                         // 沒有第三次
    expect(log.leaderboard).toBe(1);
    expect(screen.getAllByText(/已中斷：今日程式測得 CPU 預算已用完/).length).toBeGreaterThan(0);
    expect(screen.getAllByText(/台灣時間 9\/29 00:00 後可繼續/).length).toBeGreaterThan(0);
    expect(screen.getByRole("button", { name: "繼續上次掃描（已完成 2／5）" })).toBeEnabled();
  });

  it("連續多批沒有進展就停下並說明（不空轉）", async () => {
    const same = batch(scanView());
    const { log } = await renderReady({ posts: [same, same, same, same, same, same] });
    await userEvent.click(screen.getByRole("button", { name: "刷新行情" }));
    await waitFor(() => expect(screen.getByText(/連續幾批都沒有進展/)).toBeInTheDocument());
    expect(log.scanPosts.length).toBeLessThanOrEqual(5);
  });

  it("已經有未完成掃描時（409）以伺服器狀態為準：改顯示「繼續上次掃描」", async () => {
    const open = scanView({ status: "interrupted",
      interrupt: { reason: "page_closed", label: "頁面關閉或離開，掃描中斷", resume_at: null } });
    const { fake } = await renderReady({
      posts: [{ status: 409, body: { detail: { stage: "scan_open",
        message: "已經有一個未完成的掃描：請繼續它，或放棄後重新刷新行情", scan: open } } }],
    });
    fake.open = open;                                    // 別人剛開了一個
    await userEvent.click(screen.getByRole("button", { name: "刷新行情" }));
    expect(await screen.findByRole("button", { name: "繼續上次掃描（已完成 2／5）" })).toBeEnabled();
    expect(screen.getByText(/已經有一個未完成的掃描/)).toBeInTheDocument();
  });
});

describe("繼續上次掃描／放棄", () => {
  const interrupted = scanView({
    status: "interrupted",
    interrupt: { reason: "rate_limited", label: "報價來源限流暫停中",
                 resume_at: "2026-09-28T01:30:00Z" },
  });

  it("進頁看到中斷的掃描：顯示說明、0 次自動 POST；按「繼續上次掃描」只帶 scan_id", async () => {
    const { log } = await renderReady({
      open: interrupted, posts: [batch(PUBLISHED, { done: true })],
    });
    await tick();
    expect(log.scanPosts).toHaveLength(0);
    expect(screen.getAllByText(/已中斷：報價來源限流暫停中/).length).toBeGreaterThan(0);
    // UX-02（#475）：「刷新行情」在頁首、全頁唯一；有未完成的掃描時停用並寫出原因。
    expect(screen.getAllByRole("button", { name: "刷新行情" })).toHaveLength(1);
    expect(screen.getByRole("button", { name: "刷新行情" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "刷新行情" }))
      .toHaveAccessibleDescription(/有未完成的掃描：請先在下方「掃描進度」繼續或放棄/);
    await userEvent.click(screen.getByRole("button", { name: /^繼續上次掃描/ }));
    await waitFor(() => expect(log.scanPosts).toEqual([{ scan_id: "s1" }]));
  });

  it("V3.3-A：按繼續卻拿不到執行鎖——停下、寫明原因與「最晚」釋放時間、不捏造恢復時間，可以再按一次", async () => {
    const busy = scanView({
      status: "interrupted",
      interrupt: {
        reason: "another_run_active", label: "另一個更新正在執行，這次沒有開始", resume_at: null,
        message: "另一個分析師資料更新正在執行，這次沒有更新；請稍後再按「繼續更新」若對方已被中止，執行鎖最晚台灣時間 09:35 自動釋放。",
      },
    });
    const { log } = await renderReady({
      open: scanView({ status: "interrupted",
        interrupt: { reason: "page_closed", label: "頁面關閉或離開，掃描中斷", resume_at: null } }),
      posts: [
        batch(busy, { stopped_reason: "another_run_active", message: busy.interrupt!.message }),
        batch(PUBLISHED, { done: true }),
      ],
    });
    await userEvent.click(screen.getByRole("button", { name: /^繼續上次掃描/ }));
    await waitFor(() => expect(screen.getAllByText(/已中斷：另一個更新正在執行/).length).toBeGreaterThan(0));
    expect(log.scanPosts).toEqual([{ scan_id: "s1" }]);            // 沒有空轉：只送一次、停下
    expect(screen.getByText(/最晚台灣時間 09:35 自動釋放/)).toBeInTheDocument();
    expect(screen.queryByText(/後可繼續/)).not.toBeInTheDocument(); // 沒有捏造的「幾點後可繼續」
    // 沒有卡在「掃描進行中……」：按鈕回來了，可以再按
    const again = screen.getByRole("button", { name: /^繼續上次掃描/ });
    expect(again).toBeEnabled();
    await userEvent.click(again);
    await waitFor(() => expect(log.scanPosts).toEqual([{ scan_id: "s1" }, { scan_id: "s1" }]));
  });

  it("放棄要二次確認：取消不送請求；確定才呼叫 abandon，並回到可「刷新行情」", async () => {
    const { log } = await renderReady({ open: interrupted });
    await userEvent.click(screen.getByRole("button", { name: "放棄這次掃描" }));
    expect(screen.getByRole("alertdialog", { name: "放棄掃描確認" }))
      .toHaveTextContent("已經發布的共識與策略全部保留");
    await userEvent.click(screen.getByRole("button", { name: "取消" }));
    await tick();
    expect(log.abandons).toHaveLength(0);
    await userEvent.click(screen.getByRole("button", { name: "放棄這次掃描" }));
    await userEvent.click(screen.getByRole("button", { name: "確定放棄" }));
    await waitFor(() => expect(log.abandons).toEqual([{ scan_id: "s1" }]));
    expect(await screen.findByRole("button", { name: "刷新行情" })).toBeEnabled();
    expect(log.scanPosts).toHaveLength(0);
  });

  it("別的分頁／裝置正在跑：只顯示進度，不送掃描 POST", async () => {
    const { log } = await renderReady({ open: scanView() });
    expect(screen.getByText(/另一個分頁或裝置正在進行/)).toBeInTheDocument();
    await tick();
    expect(log.scanPosts).toHaveLength(0);
  });
});

describe("預算與離開頁面", () => {
  it("今日預算用盡：按鈕停用，說明保留結果、可恢復時間與手動繼續", async () => {
    const { log } = await renderReady({
      budget: budget({ used: 301, over_budget: true, resume_at: "2026-09-28T16:00:00Z" }),
    });
    expect(screen.getByRole("button", { name: "刷新行情" })).toBeDisabled();
    expect(screen.getByText(/今日預算已用完/)).toHaveTextContent("台灣時間 9/29 00:00 後可恢復");
    expect(screen.getByText(/今日預算已用完/)).toHaveTextContent("請手動繼續");
    expect(log.scanPosts).toHaveLength(0);
  });

  it("離開頁面：進行中的掃描不再送下一批請求", async () => {
    let release: (v: unknown) => void = () => undefined;
    const gate = new Promise((r) => { release = r; });
    const { log, spy, view } = await renderReady({ posts: [batch(scanView()), batch(scanView())] });
    const original = spy.getMockImplementation()!;
    let first = true;
    spy.mockImplementation(async (url: string, req?: RequestInit) => {
      if (first && String(url) === "/api/opportunity/scan" && req?.method === "POST") {
        first = false;
        await gate;                                      // 第一批卡住，期間離開頁面
      }
      return original(url, req);
    });
    await userEvent.click(screen.getByRole("button", { name: "刷新行情" }));
    view.unmount();
    release(undefined);
    await tick();
    await tick();
    expect(log.scanPosts).toHaveLength(1);               // 沒有第二批
  });
});


describe("V3.2 掃描進度區（設計稿）：兩條進度、三個數字、分工作的中斷", () => {
  it("進行中：分析師資料與選擇權分析兩條進度、已發布成果／尚待處理／今日額度三個數字", async () => {
    await renderReady({ open: scanV2({ published: { consensus: 8, strategies: 3 }, pending: 14 }) });
    const panel = screen.getByRole("region", { name: "掃描進度" });
    expect(within(panel).getAllByText("掃描進行中").length).toBeGreaterThan(0);
    expect(within(panel).getByRole("progressbar", { name: "分析師資料進度" })).toHaveAttribute("aria-valuenow", "8");
    expect(within(panel).getByRole("progressbar", { name: "選擇權分析進度" })).toHaveAttribute("aria-valuenow", "3");
    expect(within(panel).getByText("8 / 20 檔")).toBeInTheDocument();
    expect(within(panel).getByText("3 / 5 檔入選")).toBeInTheDocument();
    const stats = within(panel).getByLabelText("掃描成果");
    expect(stats).toHaveTextContent("3已發布成果（檔）");
    expect(stats).toHaveTextContent("14尚待處理（檔）");
    expect(stats).toHaveTextContent("12 / 300今日額度（秒）");
  });

  it("分析師資料上限用完、選擇權可繼續：外層提示分工作說明原因與可恢復時間，按鈕仍可繼續", async () => {
    const open = scanV2({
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
    const { log } = await renderReady({ open, posts: [batch(PUBLISHED, { done: true })] });
    const panel = screen.getByRole("region", { name: "掃描進度" });
    expect(within(panel).getByText("掃描已中斷")).toBeInTheDocument();
    expect(panel).toHaveTextContent("已中斷：分析師資料今日上游上限已用完");
    expect(panel).toHaveTextContent("分析師資料：分析師資料今日上游上限已用完，台灣時間 9/29 00:00 後可繼續");
    expect(panel).toHaveTextContent("已發布的成果都保留，已完成的不重抓");
    await userEvent.click(within(panel).getByRole("button", { name: /^繼續上次掃描/ }));
    await waitFor(() => expect(log.scanPosts).toEqual([{ scan_id: "s1" }]));
  });

  it("V3.1 形狀的未完成掃描：說明按「繼續」會一次轉換、已完成的不重抓", async () => {
    await renderReady({ open: scanView({ status: "interrupted", legacy: true, v2: false,
      interrupt: { reason: "page_closed", label: "頁面關閉或離開，掃描中斷", resume_at: null } }) });
    expect(screen.getByRole("region", { name: "掃描進度" }))
      .toHaveTextContent("先前版本留下的掃描：按「繼續」會一次轉換，已完成的不重抓");
  });

  it("沒有未完成的掃描：顯示上次完成的成果數字與「刷新行情」，並說明不會自動重跑", async () => {
    await renderReady({ last: scanV2({ status: "complete", step: "done", can_continue: false,
      published_at: "2026-09-28T01:05:00Z", finished_at: "2026-09-28T01:05:00Z",
      metrics: { ...scanView().metrics, options: { ...scanView().metrics.options, valid: 41,
        by_state: { no_candidates: 2, failed: 1 } } } }) });
    const panel = screen.getByRole("region", { name: "掃描進度" });
    expect(within(panel).getByText("掃描完成")).toBeInTheDocument();
    expect(within(panel).getByLabelText("掃描成果")).toHaveTextContent("41有效成果（檔）");
    expect(panel).toHaveTextContent("要再更新行情請按「刷新行情」；行情不會自動更新");
    // UX-02（#475）：「刷新行情」在頁首（不在進度卡內）。
    expect(within(panel).queryByRole("button", { name: "刷新行情" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "刷新行情" })).toBeEnabled();
  });
});

describe("分析師資料自動更新（#481）正在進行時", () => {
  const AUTO = scanV2({ status: "running", mode: "analyst", trigger: "auto", phase: "background_running",
                        driver: "background", can_continue: true });

  it("「刷新行情」仍可按（伺服器收到後讓自動更新讓路），並說明正在做什麼", async () => {
    const api = await renderReady({ open: AUTO });
    const panel = screen.getByRole("region", { name: "掃描進度" });
    expect(panel).toHaveTextContent("系統依排程更新分析師資料中；按「刷新行情」會先停止這次更新。");
    expect(screen.getByRole("button", { name: "刷新行情" })).toBeEnabled();
    expect(screen.getByRole("button", { name: "刷新關注行情" })).toBeEnabled();
    await userEvent.click(screen.getByRole("button", { name: "刷新行情" }));
    await waitFor(() => expect(api.log.scanPosts).toHaveLength(1));
    expect(api.log.scanPosts[0]).toEqual({ scope: "all", mode: "quotes" });
  });

  it("手動發起的未完成掃描照舊停用兩顆刷新鈕", async () => {
    await renderReady({ open: { ...AUTO, trigger: "manual" } });
    expect(screen.getByRole("button", { name: "刷新行情" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "刷新關注行情" })).toBeDisabled();
    expect(screen.getByRole("region", { name: "掃描進度" }))
      .not.toHaveTextContent("系統依排程更新分析師資料中");
  });
});

// ---------- V3.4-A（#452）：背景任務——前端只啟動、暫停、繼續、放棄與顯示；六種狀態 ----------

const bg = (over: Partial<ScanView> = {}): ScanView => scanV2({
  driver: "background", phase: "background_running",
  wake: { next_at: "2026-09-28T01:01:00Z", last_at: "2026-09-28T01:00:30Z", overdue: false,
          retry: { n: 0, max: 3, at: null } },
  ...over,
});

describe("V3.4-A 背景掃描：離開頁面照樣進行，前端只顯示狀態", () => {
  beforeEach(() => { vi.useFakeTimers({ toFake: ["setInterval", "clearInterval"] }); });
  afterEach(() => { vi.useRealTimers(); });

  const poll = (ms: number) => act(async () => { vi.advanceTimersByTime(ms); await Promise.resolve(); });

  it("開始掃描：後端回 driver=background 之後前端不再逐批送請求——只送 1 次 POST，之後只輪詢狀態", async () => {
    const { log, fake } = await renderReady({ posts: [batch(bg())] });
    await userEvent.setup({ advanceTimers: () => undefined }).click(screen.getByRole("button", { name: "刷新行情" }));
    fake.open = bg();
    await tick();
    expect(log.scanPosts).toEqual([{ scope: "all", mode: "quotes" }]);              // 沒有第二批
    const gets = log.scanGets;
    await poll(10_000);
    await tick();
    expect(log.scanGets).toBeGreaterThan(gets);                      // 只輪詢（GET，只讀資料庫）
    expect(log.scanPosts).toHaveLength(1);
    const panel = screen.getByRole("region", { name: "掃描進度" });
    expect(panel).toHaveTextContent("背景掃描中");
    expect(panel).toHaveTextContent("離開頁面、關閉瀏覽器都會繼續");
    expect(within(panel).getByRole("button", { name: "暫停" })).toBeEnabled();
    expect(within(panel).queryByRole("button", { name: /^繼續上次掃描/ })).not.toBeInTheDocument();
  });

  it("等待每日額度恢復：說明確定的自動續跑時間，不要求手動繼續、不停止輪詢", async () => {
    const open = bg({
      status: "interrupted", phase: "waiting_budget",
      interrupt: { reason: "daily_cpu", label: "今日程式測得 CPU 預算已用完",
                   resume_at: "2026-09-28T16:00:00Z", auto_resume: true },
      work: { analyst: { total: 20, done: 8, failed: 0, remaining: 12, finished: false, block: null },
              options: { selected: 5, filtered: 3, done: 3, valid: 3, pending: 2, cooling: 0,
                         block: { reason: "daily_cpu", label: "今日程式測得 CPU 預算已用完",
                                  resume_at: "2026-09-28T16:00:00Z", message: null } } },
    });
    const { log } = await renderReady({ open });
    const panel = screen.getByRole("region", { name: "掃描進度" });
    expect(panel).toHaveTextContent("等待每日額度恢復");
    expect(panel).toHaveTextContent("台灣時間 9/29 00:00 後自動續跑");
    expect(panel).toHaveTextContent("選擇權分析：今日程式測得 CPU 預算已用完，台灣時間 9/29 00:00 後自動續跑");
    expect(panel).not.toHaveTextContent("不會自動繼續");
    expect(within(panel).queryByRole("button", { name: /^繼續上次掃描/ })).not.toBeInTheDocument();
    expect(within(panel).getByRole("button", { name: "暫停" })).toBeEnabled();
    const gets = log.scanGets;
    await poll(60_000);
    await tick();
    expect(log.scanGets).toBeGreaterThan(gets);                      // 等待期間放慢輪詢，但仍會看到恢復
    expect(log.scanPosts).toHaveLength(0);
  });

  it("等待上游限流解除：寫明暫停期間不打上游、解除後自動續跑", async () => {
    await renderReady({ open: bg({ status: "interrupted", phase: "waiting_rate_limit",
      interrupt: { reason: "rate_limited", label: "報價來源限流暫停中",
                   resume_at: "2026-09-28T03:00:00Z", auto_resume: true } }) });
    const panel = screen.getByRole("region", { name: "掃描進度" });
    expect(panel).toHaveTextContent("等待上游限流解除");
    expect(panel).toHaveTextContent("暫停期間不會打上游");
    expect(panel).toHaveTextContent("後自動續跑");
  });

  it("手動暫停：顯示「已手動暫停」與「繼續上次掃描」，不再輪詢；按暫停只送 pause 請求", async () => {
    const { log, fake } = await renderReady({ open: bg() });
    await userEvent.setup({ advanceTimers: () => undefined }).click(screen.getByRole("button", { name: "暫停" }));
    await tick();
    expect(log.pauses).toEqual([{ scan_id: "s1" }]);
    expect(fake.open?.phase).toBe("paused");
    const panel = screen.getByRole("region", { name: "掃描進度" });
    expect(panel).toHaveTextContent("已手動暫停");
    expect(panel).toHaveTextContent("不會再消耗任何額度");
    expect(within(panel).getByRole("button", { name: /^繼續上次掃描/ })).toBeEnabled();
    const gets = log.scanGets;
    await poll(120_000);
    await tick();
    expect(log.scanGets).toBe(gets);                                 // 等人的狀態不輪詢
    expect(log.scanPosts).toHaveLength(0);
  });

  it("異常中斷：自動重試中顯示第幾次與時間（有上限）", async () => {
    await renderReady({ open: bg({ status: "interrupted", phase: "retrying",
      interrupt: { reason: "error", label: "發生錯誤，掃描中斷", resume_at: null, auto_resume: false },
      wake: { next_at: null, last_at: null, overdue: false,
              retry: { n: 1, max: 3, at: "2026-09-28T01:10:00Z" } } }) });
    const panel = screen.getByRole("region", { name: "掃描進度" });
    expect(panel).toHaveTextContent("異常中斷，將自動重試");
    expect(panel).toHaveTextContent("第 1／最多 3 次");
  });

  it("異常中斷（重試用完）：停止自動重試，等使用者按「繼續上次掃描」", async () => {
    await renderReady({ open: bg({ status: "interrupted", phase: "interrupted_error",
      interrupt: { reason: "error", label: "發生錯誤，掃描中斷", resume_at: null, auto_resume: false } }) });
    const panel = screen.getByRole("region", { name: "掃描進度" });
    expect(panel).toHaveTextContent("已停止自動重試");
    expect(within(panel).getByRole("button", { name: /^繼續上次掃描/ })).toBeEnabled();
  });

  it("沒有 Queue（driver=client）：維持 V3.3 的前端驅動，提醒保持此頁開啟", async () => {
    await renderReady({ open: scanV2({ driver: "client", phase: "client_running" }) });
    expect(screen.getByRole("region", { name: "掃描進度" })).toHaveTextContent("請保持此頁開啟");
  });
});
