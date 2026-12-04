/**
 * 手動全量掃描面板（V3.1-T8／#425），整合在機會頁。釘住：
 * - 進頁只讀一次掃描狀態（0 POST）；沒有計時器自動開始、自動繼續；
 * - 「刷新全部」逐批續跑到發布；發布前排行榜不重讀（掃描期間 DOM 不動），發布後才重讀並顯示標示；
 * - 「繼續上次掃描」只帶 scan_id（不是新掃描）；放棄要二次確認；
 * - 中斷：顯示步驟、原因、可恢復時間，停止送請求，不自動繼續；
 * - 預算用盡：按鈕停用並說明；休市：開始前提醒、可選擇仍要開始；
 * - 離開頁面就不再送請求。
 */
import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import boardSample from "../contracts/opportunity_leaderboard_sample.json";
import OpportunityPage from "./OpportunityPage";
import type { LeaderboardResponse, ScanBudget, ScanView } from "./api";
import { scanView } from "./scanTestKit";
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
  const log = { scanPosts: [] as unknown[], abandons: [] as unknown[],
                leaderboardAtPost: [] as number[], leaderboard: 0, scanGets: 0 };
  const spy = vi.fn(async (url: string, req?: RequestInit) => {
    const u = String(url);
    const method = req?.method ?? "GET";
    if (u.startsWith("/api/auth/status")) return res(200, { role: "superuser" });
    if (u.startsWith("/api/strategy-policy")) {
      return res(200, { catalog: [], enabled: ALL, default: ALL, updated_at: null });
    }
    if (u.startsWith("/api/settings")) {
      return res(200, { market_data: { mode: "default", provider: null },
                        historical_iv: { mode: "default", provider: null },
                        opportunity_search: { strategies: ALL, sort: "return" } });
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
                        market_open: fake.marketOpen, can_start: fake.open === null,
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
  await screen.findByRole("region", { name: "系統推薦" });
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
    expect(screen.getByRole("button", { name: "刷新全部" })).toBeEnabled();
    expect(screen.getByText("今日程式測得 CPU 已用 12／300 秒（程式內量測，非 Vercel 計費用量）"))
      .toBeInTheDocument();
  });

  it("改類型、排序只重讀排行榜，不碰掃描（0 次掃描 POST、掃描狀態不再重讀）", async () => {
    const { log } = await renderReady();
    await userEvent.click(screen.getByRole("checkbox", { name: "Spread" }));
    await tick();
    expect(log.scanPosts).toHaveLength(0);
    expect(log.scanGets).toBe(1);
  });
});

describe("刷新全部：逐批續跑到發布", () => {
  it("發布前排行榜不重讀（DOM 不動），發布後才重讀並顯示完整度標示", async () => {
    const running1 = scanView();
    const running2 = scanView({ step: "options", step_number: 3,
      step_label: "取得選擇權資料並計算策略",
      metrics: { ...scanView().metrics, analyst: { total: 5, done: 5, failed: 0, rate: 1 },
                 analyst_incomplete: false } });
    const { log, fake } = await renderReady({
      posts: [batch(running1), batch(running2), batch(PUBLISHED, { done: true })],
    });
    fake.boardScan = PUBLISHED;
    await userEvent.click(screen.getByRole("button", { name: "刷新全部" }));
    await waitFor(() => expect(log.scanPosts).toHaveLength(3));
    expect(log.scanPosts).toEqual([{ scope: "all" }, { scan_id: "s1" }, { scan_id: "s1" }]);
    // 三次 POST 發生時，排行榜都還只讀過進頁那一次
    expect(log.leaderboardAtPost).toEqual([1, 1, 1]);
    await waitFor(() => expect(log.leaderboard).toBe(2));        // 發布後才重讀
    const banner = await screen.findByRole("status", { name: "排行榜結果完整度" });
    expect(banner).toHaveTextContent("部分結果");
    expect(banner).toHaveTextContent("3 檔已更新、2 檔沿用上次結果");
  });

  it("休市：開始前提醒；「先不要」不送請求，「仍要開始」才開始", async () => {
    const { log } = await renderReady({
      marketOpen: false, posts: [batch(PUBLISHED, { done: true })],
    });
    await userEvent.click(screen.getByRole("button", { name: "刷新全部" }));
    const dialog = screen.getByRole("alertdialog", { name: "休市提醒" });
    expect(dialog).toHaveTextContent("美股目前休市");
    await userEvent.click(screen.getByRole("button", { name: "先不要" }));
    await tick();
    expect(log.scanPosts).toHaveLength(0);
    await userEvent.click(screen.getByRole("button", { name: "刷新全部" }));
    await userEvent.click(screen.getByRole("button", { name: "仍要開始" }));
    await waitFor(() => expect(log.scanPosts).toEqual([{ scope: "all" }]));
  });

  it("「刷新我的關注」＝scope watch", async () => {
    const { log } = await renderReady({ posts: [batch(PUBLISHED, { done: true })] });
    await userEvent.click(screen.getByRole("button", { name: "刷新我的關注" }));
    await waitFor(() => expect(log.scanPosts).toEqual([{ scope: "watch" }]));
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
    await userEvent.click(screen.getByRole("button", { name: "刷新全部" }));
    await waitFor(() => expect(log.scanPosts).toHaveLength(2));
    await tick();
    await tick();
    expect(log.scanPosts).toHaveLength(2);                         // 沒有第三次
    expect(log.leaderboard).toBe(1);
    expect(screen.getAllByText(/掃描中斷於步驟 1\/5「更新分析師資料」/).length).toBeGreaterThan(0);
    expect(screen.getAllByText(/台灣時間 9\/29 00:00 後可繼續/).length).toBeGreaterThan(0);
    expect(screen.getByRole("button", { name: "繼續上次掃描（已完成 2／5）" })).toBeEnabled();
  });

  it("連續多批沒有進展就停下並說明（不空轉）", async () => {
    const same = batch(scanView());
    const { log } = await renderReady({ posts: [same, same, same, same, same, same] });
    await userEvent.click(screen.getByRole("button", { name: "刷新全部" }));
    await waitFor(() => expect(screen.getByText(/連續幾批都沒有進展/)).toBeInTheDocument());
    expect(log.scanPosts.length).toBeLessThanOrEqual(5);
  });

  it("已經有未完成掃描時（409）以伺服器狀態為準：改顯示「繼續上次掃描」", async () => {
    const open = scanView({ status: "interrupted",
      interrupt: { reason: "page_closed", label: "頁面關閉或離開，掃描中斷", resume_at: null } });
    const { fake } = await renderReady({
      posts: [{ status: 409, body: { detail: { stage: "scan_open",
        message: "已經有一個未完成的掃描：請繼續它，或放棄後重新刷新全部", scan: open } } }],
    });
    fake.open = open;                                    // 別人剛開了一個
    await userEvent.click(screen.getByRole("button", { name: "刷新全部" }));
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
    expect(screen.getAllByText(/報價來源限流暫停中/).length).toBeGreaterThan(0);
    expect(screen.queryByRole("button", { name: "刷新全部" })).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: /^繼續上次掃描/ }));
    await waitFor(() => expect(log.scanPosts).toEqual([{ scan_id: "s1" }]));
  });

  it("放棄要二次確認：取消不送請求；確定才呼叫 abandon，並回到可「刷新全部」", async () => {
    const { log } = await renderReady({ open: interrupted });
    await userEvent.click(screen.getByRole("button", { name: "放棄這次掃描" }));
    expect(screen.getByRole("alertdialog", { name: "放棄掃描確認" }))
      .toHaveTextContent("暫存結果不會發布");
    await userEvent.click(screen.getByRole("button", { name: "取消" }));
    await tick();
    expect(log.abandons).toHaveLength(0);
    await userEvent.click(screen.getByRole("button", { name: "放棄這次掃描" }));
    await userEvent.click(screen.getByRole("button", { name: "確定放棄" }));
    await waitFor(() => expect(log.abandons).toEqual([{ scan_id: "s1" }]));
    expect(await screen.findByRole("button", { name: "刷新全部" })).toBeEnabled();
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
    expect(screen.getByRole("button", { name: "刷新全部" })).toBeDisabled();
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
    await userEvent.click(screen.getByRole("button", { name: "刷新全部" }));
    view.unmount();
    release(undefined);
    await tick();
    await tick();
    expect(log.scanPosts).toHaveLength(1);               // 沒有第二批
  });
});
