/**
 * 機會頁（V3-05／#414；V3.2 #444 依已採認設計稿重構）：打開就是選擇權機會排行榜。
 *
 * 釘住（#414 票面、#159／#175 設計與 Owner/GPT 裁決）：
 * - 沒有任何需要先按才會計算的按鈕；一張排行榜卡，「我的關注」在上、「系統推薦」在下，共用一組表頭；
 * - 策略類型**單選**（Call / Put｜Spread），首次預設 Spread、記住上次的選擇並存回設定；只請求選到的那一種；
 * - 列上一眼看到三個問題的答案、60 個月 Trend Chart、加入關注與存成劇本（細節見 Leaderboard.test.tsx）；
 * - 六種狀態各有清楚的畫面；資料時間與新舊標示在展開後的「資料品質與詳細時間」，重要異常收合列有提示；
 * - 沒有輪詢、沒有自動更新行情；重讀排行榜不收掉使用者正在看的列；
 * - Normal 導回首頁。
 */
import { resetStrategyPolicyForTest } from "./strategyPolicy";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import boardSample from "../contracts/opportunity_leaderboard_sample.json";
import detailSample from "../contracts/opportunity_leaderboard_detail_sample.json";
import OpportunityPage, { initialFamily } from "./OpportunityPage";
import type { LeaderboardDetail, LeaderboardResponse } from "./api";
import type { Role } from "./superuser";

const BOARD = boardSample as unknown as LeaderboardResponse;
const DETAIL = detailSample as unknown as LeaderboardDetail;
const ALL = ["single-leg", "vertical-spread"];
const BOARD_ENTRIES = [...Object.values(BOARD.watch.boards), ...Object.values(BOARD.picks.boards)]
  .flatMap((b) => b.entries);

function res(status: number, body: unknown): Response {
  return { ok: status < 400, status, headers: new Headers(),
           json: async () => body } as Response;
}

// V3.1-T1（#421）：類型選項來自 `/api/strategy-policy`；排行榜契約樣本只含兩個啟用類型（Butterfly 全站停用）。
// `stored`：設定裡存的 `opportunity_search.strategies`（預設＝政策的兩個＝首次使用，沒存過單一類型）。
function mockApi({ role = "superuser" as Role, board = BOARD, policy = ALL, stored = ALL,
                   detail = DETAIL as unknown as Record<string, unknown> } = {}) {
  const spy = vi.fn(async (url: string, init?: RequestInit) => {
    const u = String(url);
    if (u.startsWith("/api/auth/status")) return res(200, { role });
    if (u.startsWith("/api/strategy-policy")) {
      return res(200, { catalog: [], enabled: policy, default: policy, updated_at: null });
    }
    if (u.startsWith("/api/settings")) {
      const body = init?.method === "PUT" ? JSON.parse(String(init.body)) : null;
      return res(200, { market_data: { mode: "default", provider: null },
                        historical_iv: { mode: "default", provider: null },
                        opportunity_search: { strategies: body?.opportunity_search?.strategies ?? stored,
                                              sort: body?.opportunity_search?.sort ?? "return" } });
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

const picks = () => screen.getByRole("region", { name: "系統推薦：Spread" });
const rowsOf = (region: HTMLElement) =>
  Array.from(region.querySelectorAll<HTMLElement>("ol.lb-list > li.lb-row"));

beforeEach(() => {
  resetStrategyPolicyForTest();
  window.location.hash = "#/opportunity";
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  window.location.hash = "";
});

describe("機會頁：打開就是排行榜", () => {
  it("沒有搜尋按鈕；一張排行榜卡、一組表頭，我的關注在上、系統推薦在下", async () => {
    const { spy } = await renderReady();
    expect(screen.queryByRole("button", { name: /搜尋選擇權/ })).not.toBeInTheDocument();
    const card = screen.getByRole("region", { name: "分析師排行榜" });
    const watch = within(card).getByRole("region", { name: "我的關注：Spread" });
    const pick = within(card).getByRole("region", { name: "系統推薦：Spread" });
    expect(watch.compareDocumentPosition(pick) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(card.querySelectorAll(".lb-colhead")).toHaveLength(1);
    expect(Array.from(card.querySelectorAll(".lb-colhead > span")).map((s) => s.textContent)).toEqual(
      ["#", "股票", "現價 → 平均目標價 · 漲跌", "分歧率 · PR · 券商", "最佳策略 · 到期日",
       "收益率 · 每口成本", "共識趨勢（60 個月）", "操作"]);
    expect(calls(spy, "/api/opportunity/search", "POST")).toHaveLength(0);
  });

  it("策略類型單選：首次預設 Spread，只請求那一種，列表只有一張", async () => {
    const { spy } = await renderReady();
    const seg = screen.getByRole("group", { name: "策略類型" });
    expect(within(seg).getByRole("button", { name: "Spread" })).toHaveAttribute("aria-pressed", "true");
    expect(within(seg).getByRole("button", { name: "Call / Put" })).toHaveAttribute("aria-pressed", "false");
    expect(within(seg).queryByRole("checkbox")).toBeNull();
    expect(screen.queryByRole("region", { name: "系統推薦：Call / Put" })).not.toBeInTheDocument();
    const last = String(calls(spy, "/api/opportunity/leaderboard?").at(-1)![0]);
    expect(last).toContain("families=vertical-spread");
    expect(last).not.toContain("single-leg");
  });

  it("切換類型：只重讀排行榜、整頁換成另一種，並把單一選擇存回設定", async () => {
    const { spy } = await renderReady();
    await userEvent.click(screen.getByRole("button", { name: "Call / Put" }));
    await screen.findByRole("region", { name: "系統推薦：Call / Put" });
    expect(screen.queryByRole("region", { name: "系統推薦：Spread" })).not.toBeInTheDocument();
    const last = String(calls(spy, "/api/opportunity/leaderboard?").at(-1)![0]);
    expect(last).toContain("families=single-leg");
    const saved = calls(spy, "/api/settings", "PUT").at(-1)!;
    expect(JSON.parse(String(saved[1]!.body)).opportunity_search).toEqual({ strategies: ["single-leg"] });
    expect(screen.getByRole("button", { name: "Call / Put" })).toHaveAttribute("aria-pressed", "true");
  });

  it("記住上次的單一選擇；存過的類型被政策停用就退回 Spread（initialFamily）", async () => {
    const { spy } = await renderReady({ stored: ["single-leg"] });
    expect(String(calls(spy, "/api/opportunity/leaderboard?").at(-1)![0])).toContain("families=single-leg");
    expect(initialFamily(["single-leg"], ALL)).toBe("single-leg");
    expect(initialFamily(["single-leg", "vertical-spread"], ALL)).toBe("vertical-spread");   // 舊的複選＝首次
    expect(initialFamily([], ALL)).toBe("vertical-spread");
    expect(initialFamily(["butterfly"], ALL)).toBe("vertical-spread");
    expect(initialFamily([], ["single-leg"])).toBe("single-leg");
  });

  it("只列全域政策啟用的類型：沒有 Butterfly，也不請求它", async () => {
    const { spy } = await renderReady({ policy: ["single-leg", "vertical-spread"] });
    const seg = screen.getByRole("group", { name: "策略類型" });
    expect(within(seg).getAllByRole("button").map((b) => b.textContent)).toEqual(["Call / Put", "Spread"]);
    for (const [u] of calls(spy, "/api/opportunity/leaderboard")) {
      expect(String(u)).not.toContain("butterfly");
    }
  });

  it("排序：換了就重讀並存回設定", async () => {
    const { spy } = await renderReady();
    await userEvent.selectOptions(screen.getByRole("combobox", { name: "排序方式" }),
      BOARD.sort_options[1].id);
    await waitFor(() => expect(String(calls(spy, "/api/opportunity/leaderboard?").at(-1)![0]))
      .toContain(`sort=${BOARD.sort_options[1].id}`));
    const saved = calls(spy, "/api/settings", "PUT").at(-1)!;
    expect(JSON.parse(String(saved[1]!.body)).opportunity_search).toEqual({ sort: BOARD.sort_options[1].id });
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

  it("列上的星號：不必展開，加入我的關注後重讀排行榜，而且正在看的那一列沒有被收掉", async () => {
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

  it("新增股票：按「管理」再按「＋ 新增股票」才出現表單", async () => {
    await renderReady();
    const watch = screen.getByRole("region", { name: "我的關注：Spread" });
    expect(within(watch).queryByLabelText("股票代碼或公司名稱")).not.toBeInTheDocument();
    await userEvent.click(within(watch).getByRole("button", { name: "管理" }));
    await userEvent.click(await within(watch).findByRole("button", { name: "＋ 新增股票" }));
    expect(within(watch).getByLabelText("股票代碼或公司名稱")).toBeInTheDocument();
  });

  it("顯示更多：要下一頁的系統推薦", async () => {
    const board = { ...BOARD, picks: { ...BOARD.picks, boards: Object.fromEntries(
      Object.entries(BOARD.picks.boards).map(([f, b]) => [f, { ...b, total: 15 }])) } };
    const { spy } = await renderReady({ board });
    await userEvent.click(within(picks()).getByRole("button", { name: /顯示更多/ }));
    await waitFor(() => expect(String(calls(spy, "/api/opportunity/leaderboard?").at(-1)![0]))
      .toContain("limit=20"));
  });

  it("分析師資料（進階）收在頁尾，預設不展開、不讀共識清單", async () => {
    const { spy } = await renderReady();
    expect(screen.getByText("分析師資料（進階）")).toBeInTheDocument();
    expect(calls(spy, "/api/opportunity/consensus")).toHaveLength(0);
  });

  it("Normal：導回首頁、不讀排行榜", async () => {
    const spy = mockApi({ role: "normal" });
    render(<OpportunityPage onSaveAsScenario={vi.fn()} />);
    await waitFor(() => expect(window.location.hash).toBe("#/"));
    expect(calls(spy, "/api/opportunity/leaderboard")).toHaveLength(0);
  });
});
