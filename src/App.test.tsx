/**
 * 劇本庫畫面的元件測試。
 *
 * mock 用的劇本列直接載入 `contracts/scenario_row_sample.json`——與後端
 * fixture **同一份**契約樣本（spec #47 裁示），任一邊改動契約而沒同步，
 * 後端的 `test_scenario_row_sample_matches_the_live_list_response` 會先爆。
 *
 * 只測外部行為（畫面呈現什麼、失敗時說什麼），不測實作細節。
 * 詳細頁本身的測試在 `ScenarioDetail.test.tsx`。
 */
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import App from "./App";
import sampleRow from "../contracts/scenario_row_sample.json";
import consensusSample from "../contracts/opportunity_consensus_sample.json";
import searchSample from "../contracts/opportunity_search_sample.json";
import leaderboardSample from "../contracts/opportunity_leaderboard_sample.json";
import leaderboardDetailSample from "../contracts/opportunity_leaderboard_detail_sample.json";
import { fakeMediaQueryList } from "./test-setup";
import { setAuthStatusCache } from "./fetchCache";

/**
 * 建立表單的年月選擇器（#71）不是原生 input，不能再用
 * `userEvent.type(getByLabelText("目標年月"), "YYYY-MM")` 直接打字——
 * 走完整個互動：展開 → 直接輸入四碼年份 → 點月份鈕（收合）。
 */
async function pickMonth(year: number, month: number) {
  await userEvent.click(screen.getByLabelText("目標年月"));
  const yearInput = screen.getByLabelText("年份");
  await userEvent.clear(yearInput);
  await userEvent.type(yearInput, String(year));
  await userEvent.click(screen.getByRole("button", { name: `${month} 月` }));
}

/**
 * 建立劇本表單預設收合，得先展開入口才看得到欄位。入口位置依裝置寬度
 * 而不同（MVP-v2／#77、#81）：桌面（#75 現狀）在工具列的「＋ 建立劇本」，
 * 手機在標題列的「＋ 建立劇本」（SW-04／#333 起，唯一入口）——這裡不管
 * 呼叫端跑在哪個視窗寬度，找得到哪個按鈕就點哪個。真的要測特定入口的
 * 精確文字與位置時，各自的測試會直接斷言，不靠這個共用小工具。
 *
 * `findByRole` 而不是 `getByRole`：開站那輪批次刷新完成前，工具列的
 * 「重新整理」／「刷新中……」互斥渲染有可能讓查詢撞上一個瞬間的重繪。
 */
async function openCreateForm() {
  await userEvent.click(
    await screen.findByRole("button", { name: /＋ (建立劇本|新增劇本)/ }));
}

/**
 * V3 起 App 開站就會打 `/api/scenarios`，所以 mock 必須依 URL 分流——
 * 一個「不管問什麼都回同一份分析結果」的 stub 會讓劇本清單收到一份
 * 不是陣列的東西，測出來的東西也就不代表真實行為。
 */
/** 依 URL 從路由表找最長前綴比對的回應；找不到就丟錯，跟 `mockRoutes`
 *  本體同一套邏輯，抽出來給批次刷新的橋接邏輯共用。 */
function _matchRoute(
  routes: Record<string, Partial<Response> & { json: () => Promise<unknown> }>,
  url: string,
) {
  const key = Object.keys(routes)
    .sort((a, b) => b.length - a.length)
    .find((k) => url.startsWith(k));
  if (key === undefined) throw new Error(`測試沒有為 ${url} 準備回應`);
  return { ok: true, status: 200, ...routes[key] };
}

function mockRoutes(
  routes: Record<string, Partial<Response> & { json: () => Promise<unknown> }>,
) {
  const spy = vi.fn(async (url: string, init?: RequestInit) => {
    // T08／#196：開站與頂部刷新鈕改打這個批次端點。既有測試的路由表
    // 多半是為了舊版逐一 `/refresh` 寫的（`"/api/scenarios/": {...}`
    // 這種前綴、或明確的 `/api/scenarios/{id}/refresh`）——這裡把批次
    // 請求拆回逐一查同一份路由表，沿用既有定義，不必為了這一票改寫
    // 每一條既有測試的路由表。
    if (url === "/api/scenarios/refresh-run" && init?.method === "POST") {
      const body = JSON.parse(String(init.body ?? "{}")) as
        { scenario_ids?: string[] | null };
      const ids = body.scenario_ids ?? [];
      const results = await Promise.all(ids.map(async (id) => {
        const resp = _matchRoute(routes, `/api/scenarios/${id}/refresh`);
        if (resp.ok === false) {
          const body = await resp.json() as
            { detail?: { stage?: string; message?: string } };
          return { scenario_id: id, ok: false,
                   stage: body.detail?.stage ?? null,
                   message: body.detail?.message ?? "刷新失敗" };
        }
        return { scenario_id: id, ok: true, row: await resp.json() };
      }));
      return { ok: true, status: 200, json: async () => ({ results, remaining: [] }) };
    }
    // 最長前綴優先：`/api/scenarios/s1/refresh` 也以 `/api/scenarios`
    // 開頭，先比對長的才不會被清單那條路由吃掉（V4／#52 起有子路徑）。
    return _matchRoute(routes, url);
  });
  vi.stubGlobal("fetch", spy);
  return spy;
}

/**
 * 讓自訂 fetch handler 也吃得懂批次刷新端點（T08／#196）——把
 * `POST /api/scenarios/refresh-run` 拆回逐一呼叫 `handler` 查
 * `/api/scenarios/{id}/refresh`，其餘 URL 原樣轉給 `handler`。既有
 * 測試的 handler 多半是為了舊版逐一 `/refresh` 寫的，套上這層薄殼就能
 * 繼續沿用，不必為了這一票重寫每一條測試的路由邏輯。
 */
type MockResponse = { ok: boolean; status: number; json: () => Promise<unknown> };

function withRefreshRunBridge(
  handler: (url: string, init?: RequestInit) => Promise<MockResponse>,
): (url: string, init?: RequestInit) => Promise<MockResponse> {
  return async (url: string, init?: RequestInit) => {
    if (url === "/api/scenarios/refresh-run" && init?.method === "POST") {
      const body = JSON.parse(String(init.body ?? "{}")) as
        { scenario_ids?: string[] | null };
      const ids = body.scenario_ids ?? [];
      const results = await Promise.all(ids.map(async (id) => {
        const resp = await handler(`/api/scenarios/${id}/refresh`);
        if (resp.ok === false) {
          const body = await resp.json() as
            { detail?: { stage?: string; message?: string } };
          return { scenario_id: id, ok: false,
                   stage: body.detail?.stage ?? null,
                   message: body.detail?.message ?? "刷新失敗" };
        }
        return { scenario_id: id, ok: true, row: await resp.json() };
      }));
      return { ok: true, status: 200, json: async () => ({ results, remaining: [] }) };
    }
    return handler(url, init);
  };
}

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

/**
 * V3.5（#483）：清單上的數字取自 `family_returns`。這些 fixture 只描述「這個劇本現在的報酬」
 * （`best_return`），這裡把同一個數字放進 Call / Put 欄、Spread 欄標未選擇，斷言讀到的仍是同一個值。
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

describe("劇本庫（V3／#51）", () => {
  const row = withReturns({
    ...(sampleRow as unknown as Record<string, unknown>),
    id: "s1", symbol: "TLT", target_price: 120, target_month: "2028-05",
    latest_analyzed_at: "2026-08-04T09:30:00+00:00", best_return: 1.5,
    target_anchor: "2028-05-19", days_to_anchor: 653,
  });

  it("開站就載入劇本清單並畫成卡片", async () => {
    mockRoutes({
      "/api/scenarios": { json: async () => [row] },
      "/api/scenarios/": { json: async () => row },   // 開站的刷新（V4）
    });
    render(<App />);

    expect(await screen.findByText("TLT")).toBeInTheDocument();
    expect(screen.getByText("150.0%")).toBeInTheDocument();
    // UI-IMPL-002（#092）：`BottomNav`／`TopBar` 新增的導覽也用「劇本庫」
    // 這個字，純文字查詢因此不再唯一——改鎖定既有頁面標題本身
    // （`<h1 className="toolbar-title">`），跟下面既有的
    // `findByRole("heading", ...)` 用法一致。
    expect(screen.getByRole("heading", { name: "劇本庫" })).toBeInTheDocument();
  });

  it("清單載不動時說明原因，不是空白的「還沒有劇本」", async () => {
    mockRoutes({
      "/api/scenarios": {
        ok: false, status: 500, json: async () => ({ detail: "資料庫連不上" }),
      },
    });
    render(<App />);

    expect(await screen.findByRole("alert")).toHaveTextContent("資料庫連不上");
  });

  it("建立後新劇本立刻出現在清單上", async () => {
    const created = withReturns({ ...row, id: "s2", symbol: "SPY",
                      latest_analyzed_at: null, best_return: null });
    const spy = mockRoutes({
      "/api/scenarios": { json: async () => [] },
    });
    spy.mockImplementation(withRefreshRunBridge(async (url, init) => {
      if (url === "/api/scenarios" && init?.method === "POST") {
        return { ok: true, status: 201, json: async () => created };
      }
      if (url.endsWith("/refresh")) {
        // 建立後的刷新（P4：只刷新新建立的這一個）：這個標的目前抓不到
        // 報價，因此卡片上的報酬格仍是「尚未計算」——本測試要驗的正是那個。
        return { ok: false, status: 502,
                 json: async () => ({ detail: { stage: "fetch",
                                                message: "抓不到報價" } }) };
      }
      return { ok: true, status: 200, json: async () => [] };
    }));
    render(<App />);

    await openCreateForm();
    await userEvent.type(screen.getByLabelText("標的代號"), "spy");
    await userEvent.type(screen.getByLabelText("目標價位"), "700");
    await pickMonth(2028, 5);
    await userEvent.click(screen.getByRole("checkbox", { name: "Call / Put" }));
    await userEvent.click(screen.getByRole("button", { name: "建立" }));

    expect(await screen.findByText("SPY")).toBeInTheDocument();
    // 還沒分析過 → 報酬格是「尚未計算」，不是 0%（V3.5／#483）
    expect(screen.getByText("尚未計算")).toBeInTheDocument();
    expect(screen.queryByText("0.0%")).not.toBeInTheDocument();
  });

  it("封存後卡片從清單消失", async () => {
    const spy = mockRoutes({ "/api/scenarios": { json: async () => [row] } });
    spy.mockImplementation(withRefreshRunBridge(async (url) => {
      if (url.endsWith("/archive")) {
        return { ok: true, status: 200, json: async () => ({ archived: true }) };
      }
      if (url.endsWith("/refresh")) {
        return { ok: true, status: 200, json: async () => row };
      }
      return { ok: true, status: 200, json: async () => [row] };
    }));
    render(<App />);

    // 開站那輪批次刷新跑完再操作——否則背景那輪還在跑時測試就結束，
    // 殘留的非同步鏈會在下一個測試案例執行期間才 resolve（V4 跟進票／
    // #136 加了鎖定狀態的額外一次 setState，讓這個既有的競態變得可見）。
    await screen.findByRole("button", { name: "重新整理" });

    await userEvent.click(
      await screen.findByRole("button", { name: "封存 TLT 2028-05" }));

    expect(screen.queryByText("TLT")).not.toBeInTheDocument();
  });

  it("封存失敗時卡片回到清單上，並說明原因", async () => {
    const spy = mockRoutes({ "/api/scenarios": { json: async () => [row] } });
    spy.mockImplementation(withRefreshRunBridge(async (url) => {
      if (url.endsWith("/archive")) {
        return { ok: false, status: 404,
                 json: async () => ({ detail: "劇本不存在" }) };
      }
      if (url.endsWith("/refresh")) {
        return { ok: true, status: 200, json: async () => row };
      }
      return { ok: true, status: 200, json: async () => [row] };
    }));
    render(<App />);

    // 開站那輪批次刷新跑完再操作，理由同上一個測試案例。
    await screen.findByRole("button", { name: "重新整理" });

    await userEvent.click(
      await screen.findByRole("button", { name: "封存 TLT 2028-05" }));

    // 樂觀移除必須可回復——否則畫面會宣稱一件沒發生的事
    expect(await screen.findByRole("alert")).toHaveTextContent("劇本不存在");
    expect(screen.getByText("TLT")).toBeInTheDocument();
  });
});

describe("垃圾桶（TR6／#91）", () => {
  const rowA = withReturns({
    ...(sampleRow as unknown as Record<string, unknown>),
    id: "s1", symbol: "TLT", target_price: 120, target_month: "2028-05",
    latest_analyzed_at: "2026-08-04T09:30:00+00:00", best_return: 1.5,
    target_anchor: "2028-05-19", days_to_anchor: 653,
  });
  const rowB = { ...rowA, id: "s2", symbol: "SPY" };

  function mockLibraryAndArchive(
    rows: Record<string, unknown>[],
    archiveOutcomes: Record<string, "ok" | "fail"> = {},
  ) {
    return mockRoutes({
      "/api/scenarios": { json: async () => rows },
      "/api/scenarios?include_archived=true": { json: async () => [] },
    }).mockImplementation(withRefreshRunBridge(async (url) => {
      if (url.endsWith("/refresh")) {
        const id = url.split("/").at(-2);
        return { ok: true, status: 200,
                 json: async () => rows.find((r) => r.id === id) };
      }
      if (url.includes("/archive")) {
        const id = url.split("/").at(-2);
        if (archiveOutcomes[id!] === "fail") {
          return { ok: false, status: 404,
                   json: async () => ({ detail: "劇本不存在" }) };
        }
        return { ok: true, status: 200, json: async () => ({ archived: true }) };
      }
      if (url.startsWith("/api/scenarios?include_archived=true")) {
        return { ok: true, status: 200, json: async () => [] };
      }
      return { ok: true, status: 200, json: async () => rows };
    }));
  }

  it("點垃圾桶入口進到垃圾桶畫面，返回鍵回到劇本庫", async () => {
    mockLibraryAndArchive([rowA]);
    render(<App />);
    await screen.findByText("TLT");

    // UX-01（#474）：垃圾桶不在導覽列，入口是劇本庫頁標題列的文字連結（`TrashLink`）。
    await userEvent.click(await screen.findByRole("link", { name: "垃圾桶" }));

    expect(await screen.findByRole("heading", { name: "垃圾桶" }))
      .toBeInTheDocument();

    await userEvent.click(screen.getByText("‹ 劇本庫"));
    // UI-IMPL-002（#092）：同上，改鎖頁面標題本身，不受 `BottomNav` 也用
    // 「劇本庫」這個字影響。
    expect(await screen.findByRole("heading", { name: "劇本庫" }))
      .toBeInTheDocument();
  });

  it("垃圾桶還原後回到劇本庫，那個劇本重新出現在主清單（TR4／#92）", async () => {
    const archivedRow = { ...rowB, archived_at: "2026-08-05T00:00:00+00:00" };
    mockRoutes({}).mockImplementation(withRefreshRunBridge(async (url) => {
      if (url === "/api/scenarios?include_archived=true") {
        return { ok: true, status: 200, json: async () => [archivedRow] };
      }
      if (url.endsWith("/restore")) {
        return { ok: true, status: 200, json: async () => ({ restored: true }) };
      }
      if (url.endsWith("/refresh")) {
        return { ok: true, status: 200, json: async () => rowA };
      }
      if (url === "/api/scenarios") {
        return { ok: true, status: 200, json: async () => [rowA] };
      }
      return { ok: true, status: 200, json: async () => [rowA] };
    }));
    render(<App />);
    await screen.findByText("TLT");

    await userEvent.click(
      await screen.findByRole("link", { name: "垃圾桶" }));
    await screen.findByText("SPY");

    await userEvent.click(
      screen.getByRole("button", { name: "還原 SPY 2028-05" }));
    await waitFor(() => {
      expect(screen.queryByText("SPY")).not.toBeInTheDocument();
    });

    await userEvent.click(screen.getByText("‹ 劇本庫"));

    // 還原成功的劇本重新出現在主清單，不必等下一次整頁重新整理
    expect(await screen.findByText("SPY")).toBeInTheDocument();
    expect(screen.getByText("TLT")).toBeInTheDocument();
  });

  it("批次選取模式：勾選兩個、確認後兩者都移入垃圾桶", async () => {
    mockLibraryAndArchive([rowA, rowB]);
    render(<App />);
    await screen.findByText("TLT");
    await screen.findByText("SPY");

    await userEvent.click(
      screen.getByRole("button", { name: "選取要移入垃圾桶的劇本" }));
    await userEvent.click(screen.getByRole("link", { name: /TLT/ }));
    await userEvent.click(screen.getByRole("link", { name: /SPY/ }));
    await userEvent.click(screen.getByRole("button", { name: "移入垃圾桶" }));

    await waitFor(() => {
      expect(screen.queryByText("TLT")).not.toBeInTheDocument();
      expect(screen.queryByText("SPY")).not.toBeInTheDocument();
    });
  });

  it("批次選取模式下點卡片是選取，不是導去詳細頁", async () => {
    mockLibraryAndArchive([rowA]);
    render(<App />);
    await screen.findByText("TLT");

    await userEvent.click(
      screen.getByRole("button", { name: "選取要移入垃圾桶的劇本" }));
    await userEvent.click(screen.getByRole("link", { name: /TLT/ }));

    // 還在劇本庫（選取狀態），不是被導去詳細頁
    expect(screen.getByText("已選 1 個")).toBeInTheDocument();
  });

  it("批次移入垃圾桶部分失敗時，失敗的留著並說明原因，成功的照樣消失",
     async () => {
    mockLibraryAndArchive([rowA, rowB], { s1: "fail" });
    render(<App />);
    await screen.findByText("TLT");
    await screen.findByText("SPY");

    await userEvent.click(
      screen.getByRole("button", { name: "選取要移入垃圾桶的劇本" }));
    await userEvent.click(screen.getByRole("link", { name: /TLT/ }));
    await userEvent.click(screen.getByRole("link", { name: /SPY/ }));
    await userEvent.click(screen.getByRole("button", { name: "移入垃圾桶" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("劇本不存在");
    expect(screen.getByText("TLT")).toBeInTheDocument();   // 失敗的留著
    expect(screen.queryByText("SPY")).not.toBeInTheDocument(); // 成功的消失
  });

  it("取消批次選取後恢復正常清單，卡片可以正常點進詳細頁", async () => {
    mockLibraryAndArchive([rowA]);
    render(<App />);
    await screen.findByText("TLT");

    await userEvent.click(
      screen.getByRole("button", { name: "選取要移入垃圾桶的劇本" }));
    await userEvent.click(screen.getByRole("button", { name: "取消" }));

    expect(screen.queryByText("已選")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "封存 TLT 2028-05" }))
      .toBeInTheDocument();
  });
});

describe("樂觀封存的併發（V3／#51 檢視回饋）", () => {
  const row = withReturns({
    ...(sampleRow as unknown as Record<string, unknown>),
    id: "s1", symbol: "TLT", target_price: 120, target_month: "2028-05",
    latest_analyzed_at: null, best_return: null,
    target_anchor: "2028-05-19", days_to_anchor: 653,
  });

  it("A 封存失敗回滾時，不會讓已成功封存的 B 復活", async () => {
    const rowB = { ...row, id: "s2", symbol: "SPY" };
    let failA: (() => void) | null = null;
    const spy = vi.fn(withRefreshRunBridge(async (url: string) => {
      if (url.includes("/s1/archive")) {
        // A 停在半空中，讓 B 先完成——回滾若存整份陣列就會蓋回 B
        await new Promise<void>((resolve) => { failA = resolve; });
        return { ok: false, status: 404, json: async () => ({ detail: "劇本不存在" }) };
      }
      if (url.includes("/s2/archive")) {
        return { ok: true, status: 200, json: async () => ({ archived: true }) };
      }
      if (url.endsWith("/refresh")) {
        const id = url.split("/").at(-2);
        return { ok: true, status: 200,
                 json: async () => (id === "s1" ? row : rowB) };
      }
      return { ok: true, status: 200, json: async () => [row, rowB] };
    }));
    vi.stubGlobal("fetch", spy);
    render(<App />);

    // 開站那輪批次刷新跑完再操作，理由同上面幾個測試案例。
    await screen.findByRole("button", { name: "重新整理" });

    await userEvent.click(
      await screen.findByRole("button", { name: "封存 TLT 2028-05" }));
    await userEvent.click(
      screen.getByRole("button", { name: "封存 SPY 2028-05" }));
    expect(screen.queryByText("SPY")).not.toBeInTheDocument();

    failA!();

    expect(await screen.findByRole("alert")).toHaveTextContent("劇本不存在");
    expect(screen.getByText("TLT")).toBeInTheDocument();   // A 回來了
    expect(screen.queryByText("SPY")).not.toBeInTheDocument();  // B 沒被復活
  });
});

/**
 * 維護票 #416：開站只讀、不刷新。測「整輪刷新」行為的案例改成開站後由
 * 真人按頂部「重新整理」觸發——刷新本身（批次、續跑、失敗隔離、進度）
 * 的行為與以前開站那輪完全相同，只是來源換成唯一保留的「刷新全部」。
 */
async function renderThenRefreshAll() {
  render(<App />);
  const button = await screen.findByRole("button", { name: "重新整理" });
  await waitFor(() => expect(button).toBeEnabled());
  await userEvent.click(button);
}

describe("刷新與進度（T08／#196，接上 Refresh Run）", () => {
  const base = sampleRow as unknown as Record<string, unknown>;
  const card = (id: string, symbol: string, extra: Record<string, unknown> = {}) => (withReturns({
    ...base, id, symbol, target_price: 120, target_month: "2028-05",
    target_anchor: "2028-05-19", days_to_anchor: 653,
    latest_analyzed_at: null, best_return: null, ...extra,
  }));

  /**
   * 劇本庫的路由：GET 清單、POST 批次刷新（Refresh Run）。`refresh` 由
   * 各測試決定每個送進去的 id 得到什麼結果（成功／失敗／停在半空中）
   * ——這裡把 `scenario_ids` 逐一丟給它、組回 `{results, remaining}`
   * 這份契約形狀，測試本身不必自己組裝。`remaining` 固定回空陣列
   * （單次呼叫處理完，Continuation 相關行為由下面獨立測試涵蓋）。
   */
  function mockLibrary(
    rows: Record<string, unknown>[],
    refresh: (id: string) => Promise<
      { ok: true; row: Record<string, unknown> } |
      { ok: false; stage: string; message: string }>,
  ) {
    const spy = vi.fn(async (url: string, init?: RequestInit) => {
      if (url === "/api/scenarios/refresh-run" && init?.method === "POST") {
        const body = JSON.parse(String(init.body ?? "{}")) as
          { scenario_ids?: string[] | null };
        const ids = body.scenario_ids ?? [];
        const results = await Promise.all(ids.map(async (id) => {
          const outcome = await refresh(id);
          return { scenario_id: id, ...outcome };
        }));
        return { ok: true, status: 200,
                 json: async () => ({ results, remaining: [] }) };
      }
      if (url === "/api/scenarios") {
        return { ok: true, status: 200, json: async () => rows };
      }
      throw new Error(`測試沒有為 ${url} 準備回應`);
    });
    vi.stubGlobal("fetch", spy);
    return spy;
  }

  const ok = (row: Record<string, unknown>) => ({ ok: true as const, row });
  const fail = (stage: string, message: string) =>
    ({ ok: false as const, stage, message });

  /** 每次 Refresh Run 呼叫送出的 `scenario_ids`，攤平成逐一 id 的清單
   *  ——跟舊版「逐一 `/refresh` 呼叫」的斷言風格對齊，方便比對。 */
  function refreshedIds(spy: ReturnType<typeof vi.fn>) {
    return spy.mock.calls
      .filter(([url, init]) =>
        url === "/api/scenarios/refresh-run" && (init as RequestInit)?.method === "POST")
      .flatMap(([, init]) =>
        (JSON.parse(String((init as RequestInit).body ?? "{}")).scenario_ids ?? []) as string[]);
  }

  function runCallCount(spy: ReturnType<typeof vi.fn>) {
    return spy.mock.calls.filter(([url, init]) =>
      url === "/api/scenarios/refresh-run" && (init as RequestInit)?.method === "POST").length;
  }

  it("開站後批次刷新，卡片換成刷新後的數字，一次請求處理完不是逐一各打一次",
     async () => {
    const spy = mockLibrary(
      [card("s1", "TLT"), card("s2", "SPY")],
      async (id) => ok(card(id, id === "s1" ? "TLT" : "SPY", {
        latest_analyzed_at: new Date().toISOString(),
        best_return: id === "s1" ? 2.5 : 0.5,
      })),
    );
    await renderThenRefreshAll();

    expect(await screen.findByText("250.0%")).toBeInTheDocument();
    expect(await screen.findByText("50.0%")).toBeInTheDocument();
    expect(refreshedIds(spy).sort()).toEqual(["s1", "s2"]);
    expect(runCallCount(spy)).toBe(1);
  });

  it("刷新中顯示「更新中……」，完成後顯示「N 成功」摘要", async () => {
    // 兩個 id 各自呼叫一次 `refresh`，各自要有自己的 resolver——共用
    // 同一個變數會被後呼叫的那個覆蓋掉，`releaseAll` 收集全部再一次放行。
    const releasers: (() => void)[] = [];
    mockLibrary(
      [card("s1", "TLT"), card("s2", "SPY")],
      async (id) => {
        await new Promise<void>((resolve) => { releasers.push(resolve); });
        return ok(card(id, "X", { best_return: 1,
                                  latest_analyzed_at: "2026-08-04T09:30:00+00:00" }));
      },
    );
    await renderThenRefreshAll();

    expect(await screen.findByRole("status")).toHaveTextContent("更新中");
    await waitFor(() => expect(releasers).toHaveLength(2));

    releasers.forEach((release) => release());

    expect(await screen.findByText("重新整理")).toBeEnabled();
    expect(await screen.findByRole("status")).toHaveTextContent("2 成功");
  });

  it("刷新進行中不能再按一次刷新", async () => {
    let release: (() => void) | null = null;
    mockLibrary([card("s1", "TLT")], async (id) => {
      await new Promise<void>((resolve) => { release = resolve; });
      return ok(card(id, "TLT", { best_return: 1 }));
    });
    await renderThenRefreshAll();

    expect(await screen.findByText("刷新中……")).toBeDisabled();
    release!();
    expect(await screen.findByText("重新整理")).toBeEnabled();
  });

  it("開站不打批次端點；按功能列刷新鈕才跑一輪，每按一次跑一輪（#416）", async () => {
    const spy = mockLibrary([card("s1", "TLT")], async (id) =>
      ok(card(id, "TLT", { best_return: 1 })));
    render(<App />);
    const button = await screen.findByRole("button", { name: "重新整理" });
    await waitFor(() => expect(button).toBeEnabled());
    expect(runCallCount(spy)).toBe(0);

    await userEvent.click(button);
    await screen.findByText("100.0%");
    expect(runCallCount(spy)).toBe(1);

    await waitFor(() => expect(button).toBeEnabled());
    await userEvent.click(button);
    await waitFor(() => expect(runCallCount(spy)).toBe(2));
    expect(refreshedIds(spy)).toEqual(["s1", "s1"]);
  });

  it("一個劇本失敗不會中斷其他劇本的刷新——同一次批次請求裡的部分成功", async () => {
    const spy = mockLibrary(
      [card("s1", "TLT"), card("s2", "SPY")],
      async (id) => id === "s1"
        ? fail("fetch", "抓不到 TLT 的報價：來源無回應")
        : ok(card(id, "SPY", { best_return: 0.8,
                               latest_analyzed_at: "2026-08-04T09:30:00+00:00" })),
    );
    await renderThenRefreshAll();

    expect(await screen.findByText("80.0%")).toBeInTheDocument();
    expect(refreshedIds(spy).sort()).toEqual(["s1", "s2"]);
    expect(runCallCount(spy)).toBe(1);   // 兩個劇本同一次批次請求
    expect(screen.getByText(/抓不到報價/)).toBeInTheDocument();
    expect(screen.getByText(/來源無回應/)).toBeInTheDocument();
  });

  it("分析失敗與抓不到報價分屬不同訊息", async () => {
    mockLibrary([card("s1", "TLT")], async () =>
      fail("analyze", "分析失敗：boom"));
    await renderThenRefreshAll();

    expect(await screen.findByText(/分析沒跑完/)).toBeInTheDocument();
    expect(screen.queryByText(/抓不到報價/)).not.toBeInTheDocument();
  });

  it("重試走既有的單一劇本刷新端點，不是 Refresh Run；成功後失敗訊息消失",
     async () => {
    const spy = vi.fn(async (url: string, init?: RequestInit) => {
      if (url === "/api/scenarios") {
        return { ok: true, status: 200,
                 json: async () => [card("s1", "TLT"), card("s2", "SPY")] };
      }
      if (url === "/api/scenarios/refresh-run" && init?.method === "POST") {
        return { ok: true, status: 200, json: async () => ({
          results: [
            { scenario_id: "s1", ok: false, stage: "fetch",
             message: "抓不到 TLT 的報價：來源無回應" },
            { scenario_id: "s2", ok: true,
             row: card("s2", "SPY", { best_return: 0.8,
                                      latest_analyzed_at: "2026-08-04T09:30:00+00:00" }) },
          ],
          remaining: [],
        }) };
      }
      // 卡片重試是真人明確操作（PB-08／#300），帶 `?manual=true`。
      if (url.startsWith("/api/scenarios/s1/refresh")) {
        return { ok: true, status: 200,
                 json: async () => card("s1", "TLT", { best_return: 1.1,
                   latest_analyzed_at: "2026-08-04T09:30:00+00:00" }) };
      }
      throw new Error(`測試沒有為 ${url} 準備回應`);
    });
    vi.stubGlobal("fetch", spy);
    await renderThenRefreshAll();
    await screen.findByText(/抓不到報價/);

    await userEvent.click(
      screen.getByRole("button", { name: "重試 TLT 2028-05" }));

    expect(await screen.findByText("110.0%")).toBeInTheDocument();
    expect(screen.queryByText(/抓不到報價/)).not.toBeInTheDocument();
    // 重試打的是單一劇本端點，不是又發一次批次請求
    const retryCalls = spy.mock.calls.filter(
      ([u]) => u.startsWith("/api/scenarios/s1/refresh"));
    expect(retryCalls).toHaveLength(1);
    expect(retryCalls[0][0]).toBe("/api/scenarios/s1/refresh?manual=true");
    const runCalls = spy.mock.calls.filter(([u, i]) =>
      u === "/api/scenarios/refresh-run" && (i as RequestInit)?.method === "POST");
    expect(runCalls).toHaveLength(1);   // 只有開站那一次，重試沒有另外打批次端點
  });

  it("卡片上沒有第四種刷新管道——只有失敗時的重試", async () => {
    mockLibrary([card("s1", "TLT")], async (id) =>
      ok(card(id, "TLT", { best_return: 1,
                           latest_analyzed_at: "2026-08-04T09:30:00+00:00" })));
    await renderThenRefreshAll();
    await screen.findByText("100.0%");

    // TR6（#91）：封存鈕改成圖示，可及名稱（`aria-label`）才是穩定的
    // 斷言依據——視覺內容從文字換成圖示不該讓這條「沒有第四種管道」的
    // 迴歸測試跟著誤判。
    // #132：卡片多了編輯入口。這條測試要守的是「卡片上沒有刷新／分析
    // 管道」，不是「卡片上只能有一顆鈕」——所以逐一列出允許的入口，
    // 任何新增的動作都會在這裡現形、由人決定它該不該在。
    const buttons = within(screen.getByRole("listitem"))
      .getAllByRole("button").map((b) => b.getAttribute("aria-label"));
    expect(buttons).toEqual(["編輯 TLT 2028-05", "封存 TLT 2028-05"]);
  });

  it("沒有任何劇本時不跑刷新，也不顯示進度", async () => {
    const spy = mockLibrary([], async () => ok({}));
    render(<App />);
    await screen.findByText(/還沒有劇本/);

    expect(runCallCount(spy)).toBe(0);
    expect(screen.queryByRole("status")).not.toBeInTheDocument();
  });

  describe("更新中徽章與逐批落地（P1／P2 首次引入；PC-05／#202 恢復反灰＋" +
          "不可點入）", () => {
    it("更新中的卡片反灰、href 仍在；結果透過 Continuation 逐批落地，不必等" +
       "全部完成", async () => {
      // 第一次呼叫（scenario_ids=[s1,s2]）回 s1 成功＋remaining=[s2]；
      // 第二次呼叫（scenario_ids=[s2]，App 收到 remaining 後自動接續）
      // 卡住，讓測試能精確控制「s1 已落地、s2 還在更新中」這個中間狀態。
      let releaseSecondCall: (() => void) | null = null;
      const spy = vi.fn(async (url: string, init?: RequestInit) => {
        if (url === "/api/scenarios") {
          return { ok: true, status: 200,
                   json: async () => [card("s1", "TLT"), card("s2", "SPY")] };
        }
        if (url === "/api/scenarios/refresh-run" && init?.method === "POST") {
          const body = JSON.parse(String(init.body ?? "{}")) as { scenario_ids?: string[] };
          const ids = body.scenario_ids ?? [];
          if (ids.length === 2) {
            return { ok: true, status: 200, json: async () => ({
              results: [{ scenario_id: "s1", ok: true,
                         row: card("s1", "TLT", { best_return: 1,
                           latest_analyzed_at: "2026-08-04T09:30:00+00:00" }) }],
              remaining: ["s2"],
            }) };
          }
          await new Promise<void>((resolve) => { releaseSecondCall = resolve; });
          return { ok: true, status: 200, json: async () => ({
            results: [{ scenario_id: "s2", ok: true,
                       row: card("s2", "SPY", { best_return: 0.5,
                         latest_analyzed_at: "2026-08-04T09:30:00+00:00" }) }],
            remaining: [],
          }) };
        }
        throw new Error(`測試沒有為 ${url} 準備回應`);
      });
      vi.stubGlobal("fetch", spy);
      await renderThenRefreshAll();

      // s1 已經逐批落地（不必等 s2 的 Continuation 呼叫也回來）；s1 的
      // href 正常保留，s2（還在更新中）反灰＋鎖定。
      expect(await screen.findByText("100.0%")).toBeInTheDocument();
      expect(screen.getByRole("link", { name: /TLT/ })).toBeInTheDocument();
      const spyLink = screen.getByRole("link", { name: /SPY/ });
      expect(spyLink).toBeInTheDocument();
      expect(spyLink.closest(".compact-card")).toHaveClass("locked");
      expect(screen.getByText("更新中")).toBeInTheDocument();   // 只有 s2

      releaseSecondCall!();

      expect(await screen.findByText("50.0%")).toBeInTheDocument();
      expect(screen.queryByText("更新中")).not.toBeInTheDocument();
      expect(spyLink.closest(".compact-card")).not.toHaveClass("locked");
    });

    it("2026-08-26 真機驗收：A／B／C 三張同時更新，逐張完成、逐張立即" +
       "可用，不必等最後一張；中間那張失敗只影響它自己", async () => {
      // 對齊真實後端的 Refresh Run Group Limit（預設 1）：三個不同
      // symbol 分屬三個分組，每次回應只完成一組——第一次呼叫帶三個
      // id 回 A 的結果＋remaining=[B,C]；第二次呼叫帶 [B,C] 回 B 的
      // 結果（刻意失敗）＋remaining=[C]；第三次呼叫帶 [C] 回 C 的結果。
      // 第二、三次呼叫各自卡住，讓測試能精確控制每個中間狀態。
      let releaseSecondCall: (() => void) | null = null;
      let releaseThirdCall: (() => void) | null = null;
      const spy = vi.fn(async (url: string, init?: RequestInit) => {
        if (url === "/api/scenarios") {
          return { ok: true, status: 200,
                   json: async () => [card("a", "AAA"), card("b", "BBB"),
                                       card("c", "CCC")] };
        }
        if (url === "/api/scenarios/refresh-run" && init?.method === "POST") {
          const body = JSON.parse(String(init.body ?? "{}")) as { scenario_ids?: string[] };
          const ids = body.scenario_ids ?? [];
          if (ids.length === 3) {
            return { ok: true, status: 200, json: async () => ({
              results: [{ scenario_id: "a", ok: true,
                         row: card("a", "AAA", { best_return: 1,
                           latest_analyzed_at: "2026-08-26T09:30:00+00:00" }) }],
              remaining: ["b", "c"],
            }) };
          }
          if (ids.length === 2) {
            await new Promise<void>((resolve) => { releaseSecondCall = resolve; });
            return { ok: true, status: 200, json: async () => ({
              results: [{ scenario_id: "b", ok: false,
                         stage: "fetch", message: "抓不到 BBB 的報價" }],
              remaining: ["c"],
            }) };
          }
          await new Promise<void>((resolve) => { releaseThirdCall = resolve; });
          return { ok: true, status: 200, json: async () => ({
            results: [{ scenario_id: "c", ok: true,
                       row: card("c", "CCC", { best_return: 0.25,
                         latest_analyzed_at: "2026-08-26T09:30:00+00:00" }) }],
            remaining: [],
          }) };
        }
        throw new Error(`測試沒有為 ${url} 準備回應`);
      });
      vi.stubGlobal("fetch", spy);
      await renderThenRefreshAll();

      // 第一輪回應到位：A 立刻落地解鎖，B／C 這時都還鎖著、都還沒有
      // 各自的結果——不是「A 完成、B 也順便跟著做了一半」。
      expect(await screen.findByText("100.0%")).toBeInTheDocument();
      const aLink = screen.getByRole("link", { name: /AAA/ });
      expect(aLink.closest(".compact-card")).not.toHaveClass("locked");
      const bLink = screen.getByRole("link", { name: /BBB/ });
      const cLink = screen.getByRole("link", { name: /CCC/ });
      expect(bLink.closest(".compact-card")).toHaveClass("locked");
      expect(cLink.closest(".compact-card")).toHaveClass("locked");

      releaseSecondCall!();

      // 第二輪回應到位：B 解鎖，但這次是失敗——失敗一樣要立刻解鎖、
      // 顯示原因，不會因為在等 C 而卡住；C 不必等 B 這輪結束，此時仍
      // 單純維持鎖定，不受 B 失敗影響。
      await screen.findByText(/抓不到 BBB 的報價/);
      expect(bLink.closest(".compact-card")).not.toHaveClass("locked");
      expect(cLink.closest(".compact-card")).toHaveClass("locked");
      // A 的資料與解鎖狀態完全不受 B 這輪影響。
      expect(screen.getByText("100.0%")).toBeInTheDocument();
      expect(aLink.closest(".compact-card")).not.toHaveClass("locked");

      releaseThirdCall!();

      // 第三輪回應到位：C 也立刻解鎖顯示新資料，三張全部完成。
      expect(await screen.findByText("25.0%")).toBeInTheDocument();
      expect(cLink.closest(".compact-card")).not.toHaveClass("locked");
      expect(screen.queryByText("更新中")).not.toBeInTheDocument();
    });

    it("失敗的那個也會脫離更新中、立刻解鎖，不會永久卡住——沿用既有黃燈語意",
       async () => {
      mockLibrary(
        [card("s1", "TLT")],
        async () => fail("fetch", "抓不到報價"),
      );
      await renderThenRefreshAll();

      // 失敗結束後：不是「更新中」，也不是「已過期」——是既有的刷新
      // 失敗分層指引與重試入口，卡片解鎖、恢復可點。
      await screen.findByText(/抓不到報價/);
      expect(screen.queryByText("更新中")).not.toBeInTheDocument();
      const link = screen.getByRole("link", { name: /TLT/ });
      expect(link).toBeInTheDocument();
      expect(link.closest(".compact-card")).not.toHaveClass("locked");
    });

    it("批次呼叫本身整個失敗（504／transport failure）時改逐一走單一劇本" +
       "端點——只有真的失敗的那個劇本被標記失敗，其餘不受連坐、正常落地" +
       "（REPAIR-04／#241，取代舊版整批連坐）", async () => {
      // 第一輪：三個 id 一起送出，A 成功落地，remaining=[B,C]——鋪陳跟
      // 上一條 A／B／C 測試同一種 Continuation 情境。
      // 第二輪：B／C 那一次的批次請求本身整個失敗（504，不是逐一劇本
      // 各自在 `results[]` 裡回 `ok:false`）——修法前這裡會把 B／C
      // 兩個都標記失敗；修法後改逐一呼叫單一劇本端點，B 那次呼叫真的
      // 失敗、C 那次呼叫成功，兩者各自獨立判定，不再因為批次呼叫本身
      // 失敗而連坐。
      const spy = vi.fn(async (url: string, init?: RequestInit) => {
        if (url === "/api/scenarios") {
          return { ok: true, status: 200,
                   json: async () => [card("a", "AAA"), card("b", "BBB"),
                                       card("c", "CCC")] };
        }
        if (url === "/api/scenarios/refresh-run" && init?.method === "POST") {
          const body = JSON.parse(String(init.body ?? "{}")) as { scenario_ids?: string[] };
          const ids = body.scenario_ids ?? [];
          if (ids.length === 3) {
            return { ok: true, status: 200, json: async () => ({
              results: [{ scenario_id: "a", ok: true,
                         row: card("a", "AAA", { best_return: 1,
                           latest_analyzed_at: "2026-08-31T09:30:00+00:00" }) }],
              remaining: ["b", "c"],
            }) };
          }
          // B／C 那一輪：整趟批次請求本身失敗，不是逐一劇本各自回應。
          return { ok: false, status: 504,
                   json: async () => ({ detail: "Gateway Timeout" }) };
        }
        if (url.startsWith("/api/scenarios/b/refresh")) {  // 手動那輪帶 ?manual=true
          return { ok: false, status: 502,
                   json: async () => ({ detail: { stage: "fetch",
                                                  message: "抓不到 BBB 的報價" } }) };
        }
        if (url.startsWith("/api/scenarios/c/refresh")) {  // 手動那輪帶 ?manual=true
          return { ok: true, status: 200,
                   json: async () => card("c", "CCC", { best_return: 0.25,
                     latest_analyzed_at: "2026-08-31T09:30:00+00:00" }) };
        }
        throw new Error(`測試沒有為 ${url} 準備回應`);
      });
      vi.stubGlobal("fetch", spy);
      await renderThenRefreshAll();

      // A 正常落地；C 雖然身處「整批失敗」的那一輪，最終仍透過逐一
      // fallback 成功；B 才是真正失敗的那一個——不是整批一起倒。
      expect(await screen.findByText("100.0%")).toBeInTheDocument();
      expect(await screen.findByText("25.0%")).toBeInTheDocument();
      expect(await screen.findByText(/抓不到 BBB 的報價/)).toBeInTheDocument();

      // 三張卡片全部脫離「更新中」，沒有任何一張永久卡住（AC 2）。
      expect(screen.queryByText("更新中")).not.toBeInTheDocument();
      expect(screen.getByRole("link", { name: /AAA/ }).closest(".compact-card"))
        .not.toHaveClass("locked");
      expect(screen.getByRole("link", { name: /BBB/ }).closest(".compact-card"))
        .not.toHaveClass("locked");
      expect(screen.getByRole("link", { name: /CCC/ }).closest(".compact-card"))
        .not.toHaveClass("locked");

      // fallback 真的個別打了 B／C 各自的單一劇本端點——不是巧合綠燈。
      const bCalls = spy.mock.calls.filter(([u]) => String(u).startsWith("/api/scenarios/b/refresh"));
      const cCalls = spy.mock.calls.filter(([u]) => String(u).startsWith("/api/scenarios/c/refresh"));
      expect(bCalls).toHaveLength(1);
      expect(cCalls).toHaveLength(1);
    });
  });
});

describe("過期劇本不再進入批次刷新（#68）", () => {
  const base = sampleRow as unknown as Record<string, unknown>;
  const card = (id: string, symbol: string, extra: Record<string, unknown> = {}) => (withReturns({
    ...base, id, symbol, target_price: 120, target_month: "2020-01",
    target_anchor: "2020-01-17", days_to_anchor: -2000,
    latest_analyzed_at: null, best_return: null, ...extra,
  }));

  function mockLibrary(
    rows: Record<string, unknown>[],
    refresh: (id: string) => Promise<
      { ok: true; row: Record<string, unknown> } |
      { ok: false; stage: string; message: string }>,
  ) {
    const spy = vi.fn(async (url: string, init?: RequestInit) => {
      if (url === "/api/scenarios/refresh-run" && init?.method === "POST") {
        const body = JSON.parse(String(init.body ?? "{}")) as
          { scenario_ids?: string[] | null };
        const ids = body.scenario_ids ?? [];
        const results = await Promise.all(ids.map(async (id) => {
          const outcome = await refresh(id);
          return { scenario_id: id, ...outcome };
        }));
        return { ok: true, status: 200,
                 json: async () => ({ results, remaining: [] }) };
      }
      if (url === "/api/scenarios") {
        return { ok: true, status: 200, json: async () => rows };
      }
      throw new Error(`測試沒有為 ${url} 準備回應`);
    });
    vi.stubGlobal("fetch", spy);
    return spy;
  }

  const ok = (row: Record<string, unknown>) => ({ ok: true as const, row });

  function refreshedIds(spy: ReturnType<typeof vi.fn>) {
    return spy.mock.calls
      .filter(([url, init]) =>
        url === "/api/scenarios/refresh-run" && (init as RequestInit)?.method === "POST")
      .flatMap(([, init]) =>
        (JSON.parse(String((init as RequestInit).body ?? "{}")).scenario_ids ?? []) as string[]);
  }

  it("開站批次刷新跳過已過期的劇本，範圍從一開始就不含它", async () => {
    const spy = mockLibrary(
      [card("s1", "OLD", { expired: true }), card("s2", "SPY", {
        target_month: "2028-05", expired: false })],
      async (id) => ok(card(id, "SPY", {
        target_month: "2028-05", expired: false,
        best_return: 0.5, latest_analyzed_at: new Date().toISOString() })),
    );
    await renderThenRefreshAll();

    expect(await screen.findByText("50.0%")).toBeInTheDocument();
    // 過期的那個從沒被排進去——批次請求只帶 s2
    expect(refreshedIds(spy)).toEqual(["s2"]);
  });

  it("已過期的劇本顯示標記，且不落在「尚未分析」的樣子上", async () => {
    mockLibrary([card("s1", "OLD", { expired: true })], async () =>
      ok({}) as never);
    render(<App />);

    // V3.5（#483）：清單上是短標籤「已過期」，完整說明在 title。
    expect(await screen.findByText("已過期")).toHaveAttribute("title", "已過期，不再刷新");
    expect(screen.getByText("尚未計算")).toBeInTheDocument();  // 沒分析過，兩件事並存
  });

  it("建立劇本後刷新只帶新建立的那一個（P4），既有的過期劇本不會被排進去",
     async () => {
    const created = card("s2", "SPY", { target_month: "2028-05", expired: false,
                                        latest_analyzed_at: null, best_return: null });
    const spy = vi.fn(async (url: string, init?: RequestInit) => {
      if (url === "/api/scenarios" && init?.method === "POST") {
        return { ok: true, status: 201, json: async () => created };
      }
      if (url === "/api/scenarios") {
        return { ok: true, status: 200, json: async () => [card("s1", "OLD", { expired: true })] };
      }
      if (url === "/api/scenarios/refresh-run" && init?.method === "POST") {
        const body = JSON.parse(String(init.body ?? "{}")) as { scenario_ids?: string[] };
        const ids = body.scenario_ids ?? [];
        if (ids.includes("s1")) throw new Error("過期劇本不該被排進批次刷新");
        return { ok: true, status: 200, json: async () => ({
          results: ids.map((id) => ({ scenario_id: id, ok: true, row: created })),
          remaining: [],
        }) };
      }
      throw new Error(`測試沒有為 ${url} 準備回應`);
    });
    vi.stubGlobal("fetch", spy);
    render(<App />);

    await openCreateForm();
    await userEvent.type(screen.getByLabelText("標的代號"), "spy");
    await userEvent.type(screen.getByLabelText("目標價位"), "700");
    await pickMonth(2028, 5);
    await userEvent.click(screen.getByRole("checkbox", { name: "Call / Put" }));
    await userEvent.click(screen.getByRole("button", { name: "建立" }));

    expect(await screen.findByText("SPY")).toBeInTheDocument();
    const createRunCall = spy.mock.calls.find(([u, i]) =>
      u === "/api/scenarios/refresh-run" && (i as RequestInit)?.method === "POST"
      && JSON.parse(String((i as RequestInit).body ?? "{}")).scenario_ids?.includes("s2"));
    expect(createRunCall).toBeDefined();
    const ids = JSON.parse(String((createRunCall![1] as RequestInit).body ?? "{}")).scenario_ids;
    expect(ids).toEqual(["s2"]);   // 只有新建立的這個，不含既有的過期劇本
  });
});

describe("建立與刷新同時發生（V4／#52 檢視回饋）", () => {
  const base = sampleRow as unknown as Record<string, unknown>;
  const card = (id: string, symbol: string, extra: Record<string, unknown> = {}) => (withReturns({
    ...base, id, symbol, target_price: 120, target_month: "2028-05",
    target_anchor: "2028-05-19", days_to_anchor: 653,
    latest_analyzed_at: null, best_return: null, ...extra,
  }));

  it("建立劇本不會把建立期間刷新好的卡片打回未分析", async () => {
    // 建立的請求飛在半空中時，「刷新全部」那一輪（Refresh Run 只帶 s1）剛好把
    // s1 刷新完。若建立完成後用「送出前那份 rows」蓋回去，s1 就會退回
    // 未分析的樣子——使用者看到的是一個剛剛才有過的數字憑空消失。P4
    // 之下建立劇本自己的 Refresh Run 只帶新建的 s2，兩個批次請求彼此
    // 獨立、範圍不重疊，這條測試驗的正是兩者不會互相打架。
    let releaseS1Run: (() => void) | null = null;
    let releaseCreate: (() => void) | null = null;

    const spy = vi.fn(async (url: string, init?: RequestInit) => {
      if (url === "/api/scenarios" && init?.method === "POST") {
        await new Promise<void>((resolve) => { releaseCreate = resolve; });
        return { ok: true, status: 201, json: async () => card("s2", "SPY") };
      }
      if (url === "/api/scenarios") {
        return { ok: true, status: 200, json: async () => [card("s1", "TLT")] };
      }
      if (url === "/api/scenarios/refresh-run" && init?.method === "POST") {
        const body = JSON.parse(String(init.body ?? "{}")) as { scenario_ids?: string[] };
        const ids = body.scenario_ids ?? [];
        if (ids.includes("s1")) {
          await new Promise<void>((resolve) => { releaseS1Run = resolve; });
          return { ok: true, status: 200, json: async () => ({
            results: [{ scenario_id: "s1", ok: true,
                       row: card("s1", "TLT", { best_return: 2.0,
                         latest_analyzed_at: "2026-08-04T09:30:00+00:00" }) }],
            remaining: [],
          }) };
        }
        return { ok: true, status: 200, json: async () => ({
          results: ids.map((id) => ({ scenario_id: id, ok: true,
            row: card(id, "SPY", { best_return: 0.3,
              latest_analyzed_at: "2026-08-04T09:30:00+00:00" }) })),
          remaining: [],
        }) };
      }
      throw new Error(`測試沒有為 ${url} 準備回應`);
    });
    vi.stubGlobal("fetch", spy);
    await renderThenRefreshAll();   // 「刷新全部」那一輪（只帶 s1）卡在半路

    await openCreateForm();
    await userEvent.type(screen.getByLabelText("標的代號"), "spy");
    await userEvent.type(screen.getByLabelText("目標價位"), "700");
    await pickMonth(2028, 5);
    await userEvent.click(screen.getByRole("checkbox", { name: "Call / Put" }));
    await userEvent.click(screen.getByRole("button", { name: "建立" }));

    releaseS1Run!();                       // 建立還沒回來，s1 先刷新完
    expect(await screen.findByText("200.0%")).toBeInTheDocument();

    releaseCreate!();

    expect(await screen.findByText("30.0%")).toBeInTheDocument();
    expect(screen.getByText("200.0%")).toBeInTheDocument();
  });
});

describe("Phase A2：建立成功後自動收合表單、捲動並聚焦到新卡片", () => {
  const row = withReturns({
    ...(sampleRow as unknown as Record<string, unknown>),
    id: "s1", symbol: "TLT", target_price: 120, target_month: "2028-05",
    latest_analyzed_at: "2026-08-04T09:30:00+00:00", best_return: 1.5,
    target_anchor: "2028-05-19", days_to_anchor: 653,
  });
  const created = {
    ...row, id: "s2", symbol: "SPY", target_price: 700, target_month: "2028-05",
    latest_analyzed_at: null, best_return: null,
  };

  afterEach(() => { window.location.hash = ""; });

  async function fillAndSubmit() {
    await openCreateForm();
    await userEvent.type(screen.getByLabelText("標的代號"), "spy");
    await userEvent.type(screen.getByLabelText("目標價位"), "700");
    await pickMonth(2028, 5);
    await userEvent.click(screen.getByRole("checkbox", { name: "Call / Put" }));
    await userEvent.click(screen.getByRole("button", { name: "建立" }));
  }

  it("手機版：建立成功後表單自動收合、新卡片被捲動並聚焦", async () => {
    // jsdom 沒有真正的版面引擎，`scrollIntoView` 預設是無害的 no-op——
    // 這裡改成可觀察的 spy，只驗證「有沒有被呼叫」，不驗證真實捲動量。
    const scrollSpy = vi.spyOn(Element.prototype, "scrollIntoView")
      .mockImplementation(() => {});
    const spy = mockRoutes({ "/api/scenarios": { json: async () => [row] } });
    spy.mockImplementation(withRefreshRunBridge(async (url, init) => {
      if (url === "/api/scenarios" && init?.method === "POST") {
        return { ok: true, status: 201, json: async () => created };
      }
      if (url.endsWith("/refresh")) {
        return { ok: true, status: 200, json: async () => row };
      }
      return { ok: true, status: 200, json: async () => [row] };
    }));
    render(<App />);

    await fillAndSubmit();

    // 收合：入口按鈕字樣變回收合態，欄位不再看得到（不是清空 draft，
    // 是送出成功後表單本來就會清空，見 `CreateForm.tsx` 的 `submit()`）。
    expect(await screen.findByRole("button", { name: "＋ 建立劇本" })).toBeInTheDocument();
    expect(screen.queryByLabelText("標的代號")).not.toBeVisible();

    // 捲動＋聚焦：新卡片是一個真正的 `<a>`，聚焦它才會讓螢幕閱讀器唸出
    // 它現在的狀態（更新中／已解鎖），不只是視覺上看得到。
    const newCardLink = await screen.findByRole("link", { name: /SPY 2028-05/ });
    await waitFor(() => expect(scrollSpy).toHaveBeenCalled());
    expect(document.activeElement).toBe(newCardLink);
  });

  it("桌面版：建立成功後表單自動收合、新卡片被捲動並聚焦", async () => {
    stubDesktopViewport();
    const scrollSpy = vi.spyOn(Element.prototype, "scrollIntoView")
      .mockImplementation(() => {});
    const spy = mockRoutes({ "/api/scenarios": { json: async () => [row] } });
    spy.mockImplementation(withRefreshRunBridge(async (url, init) => {
      if (url === "/api/scenarios" && init?.method === "POST") {
        return { ok: true, status: 201, json: async () => created };
      }
      if (url.endsWith("/refresh")) {
        return { ok: true, status: 200, json: async () => row };
      }
      return { ok: true, status: 200, json: async () => [row] };
    }));
    render(<App />);

    await fillAndSubmit();

    expect(await screen.findByRole("button", { name: "＋ 建立劇本" })).toBeInTheDocument();
    expect(screen.queryByLabelText("標的代號")).not.toBeVisible();

    const newCardLink = await screen.findByRole("link", { name: /SPY 2028-05/ });
    await waitFor(() => expect(scrollSpy).toHaveBeenCalled());
    expect(document.activeElement).toBe(newCardLink);
  });

  it("建立失敗時表單不收合，draft 保留（draft-preservation 不因本輪退化）", async () => {
    const scrollSpy = vi.spyOn(Element.prototype, "scrollIntoView")
      .mockImplementation(() => {});
    const spy = mockRoutes({ "/api/scenarios": { json: async () => [row] } });
    spy.mockImplementation(withRefreshRunBridge(async (url, init) => {
      if (url === "/api/scenarios" && init?.method === "POST") {
        return { ok: false, status: 500, json: async () => ({ detail: "建立失敗" }) };
      }
      if (url.endsWith("/refresh")) {
        return { ok: true, status: 200, json: async () => row };
      }
      return { ok: true, status: 200, json: async () => [row] };
    }));
    render(<App />);

    await fillAndSubmit();

    expect(await screen.findByRole("alert")).toHaveTextContent("建立失敗");
    // 表單仍展開、剛打的內容還在——失敗不是「第四種刷新」，也不該連帶
    // 觸發本票新增的收合／捲動／聚焦。
    expect(screen.getByLabelText("標的代號")).toBeVisible();
    expect(screen.getByLabelText("標的代號")).toHaveValue("spy");
    expect(scrollSpy).not.toHaveBeenCalled();
  });
});

describe("詳細頁刷新入口與劇本庫共用同一條佇列（#70）", () => {
  const row = withReturns({
    ...(sampleRow as unknown as Record<string, unknown>),
    id: "s1", symbol: "TLT", target_price: 120, target_month: "2028-05",
    latest_analyzed_at: "2026-08-04T09:30:00+00:00", best_return: 1.5,
    target_anchor: "2028-05-19", days_to_anchor: 653, expired: false,
  });

  afterEach(() => { window.location.hash = ""; });

  it("在詳細頁按刷新，打的是同一個劇本的 refresh 端點", async () => {
    // 開站本身會打批次端點（Refresh Run，T08／#196），跟詳細頁按鈕走的
    // 單一劇本刷新端點是不同呼叫——先等開站那輪跑完，只計數按鈕點擊後
    // 觸發的那一次，不會被開站那輪混進來。

    window.location.hash = "#/s/s1";
    const refreshCalls: string[] = [];
    const spy = vi.fn(async (url: string, init?: RequestInit) => {
      if (url === "/api/scenarios") {
        return { ok: true, status: 200, json: async () => [row] };
      }
      if (url === "/api/scenarios/s1") {
        return { ok: true, status: 200, json: async () => ({ ...row, latest_result: null }) };
      }
      // 開站觸發的是批次端點（T08／#196），跟這條測試要驗的「點按鈕
      // 本身」是不同的呼叫——給它一個成功結果讓開站那輪順利跑完（每個
      // 送出去的 id 都要在 results 裡有對應項，否則會永遠卡在更新中），
      // 不必涉入這條測試的斷言。
      if (url === "/api/scenarios/refresh-run" && init?.method === "POST") {
        return { ok: true, status: 200,
                 json: async () => ({ results: [{ scenario_id: "s1", ok: true, row }],
                                      remaining: [] }) };
      }
      // 詳細頁按鈕是真人明確操作（PB-08／#300），帶 `?manual=true`。
      if (url.includes("/s1/refresh")) {
        refreshCalls.push(url);
        return { ok: true, status: 200, json: async () => ({
          ...row, best_return: 9.9, latest_analyzed_at: "2026-08-04T10:00:00+00:00" }) };
      }
      throw new Error(`測試沒有為 ${url} 準備回應`);
    });
    vi.stubGlobal("fetch", spy);
    render(<App />);

    // 開站那輪跑完＝按鈕從「刷新中……」變回可按
    await screen.findByRole("button", { name: "重新整理" });
    const before = refreshCalls.length;

    await userEvent.click(screen.getByRole("button", { name: "重新整理" }));

    await waitFor(() => expect(refreshCalls.length).toBe(before + 1));
  });

  it("批次刷新進行中，詳細頁的刷新按鈕也停用——同一條忙碌狀態", async () => {
    window.location.hash = "#/s/s1";
    let releaseRefresh: (() => void) | null = null;
    const spy = vi.fn(async (url: string, init?: RequestInit) => {
      if (url === "/api/scenarios") {
        return { ok: true, status: 200, json: async () => [row] };
      }
      if (url === "/api/scenarios/s1") {
        return { ok: true, status: 200, json: async () => ({ ...row, latest_result: null }) };
      }
      // 開站觸發的批次端點卡住不回應——`updatingIds` 因此持續含 s1，
      // 詳細頁自己的 `busy` prop（`refreshBusy`）沿用同一個判準。
      if (url === "/api/scenarios/refresh-run" && init?.method === "POST") {
        await new Promise<void>((resolve) => { releaseRefresh = resolve; });
        return { ok: true, status: 200,
                 json: async () => ({ results: [{ scenario_id: "s1", ok: true, row }],
                                      remaining: [] }) };
      }
      throw new Error(`測試沒有為 ${url} 準備回應`);
    });
    vi.stubGlobal("fetch", spy);
    // #416：開站不刷新——先在劇本庫按「刷新全部」，讓那一輪卡在半路，
    // 再進詳細頁。
    window.location.hash = "";
    await renderThenRefreshAll();
    window.location.hash = "#/s/s1";

    // 「刷新全部」那輪正在跑（s1 是清單裡唯一的劇本，Refresh Run 卡在半路）
    expect(await screen.findByRole("button", { name: "刷新中……" })).toBeDisabled();

    releaseRefresh!();
    // 讓那一趟真的跑完再結束測試，不留一個未 act 包裹的狀態更新在後頭
    expect(await screen.findByRole("button", { name: "重新整理" })).toBeEnabled();
  });
});

/**
 * PB-08（#300）：`manual` 旗標決定這次刷新算不算「真人明確操作」，
 * 直接影響 `last_activity_at` 要不要往前推——票面自己點名這是整張票
 * 最容易做錯的地方（誤把自動觸發的刷新算成活動），因此獨立成一組
 * 測試，涵蓋入口：開站（#416 起不刷新）／頂部按鈕／建立後自動／單卡重試與
 * 詳細頁按鈕（後兩者已在各自既有的 describe block 裡斷言過
 * `?manual=true`，這裡不重複）。
 */
describe("PB-08（#300）：manual 旗標——真人操作與自動觸發分流", () => {
  const base = sampleRow as unknown as Record<string, unknown>;
  const card = (id: string, symbol: string, extra: Record<string, unknown> = {}) => (withReturns({
    ...base, id, symbol, target_price: 120, target_month: "2028-05",
    target_anchor: "2028-05-19", days_to_anchor: 653,
    latest_analyzed_at: null, best_return: null, ...extra,
  }));

  function runManualFlags(spy: ReturnType<typeof vi.fn>): boolean[] {
    return spy.mock.calls
      .filter(([url, init]) =>
        url === "/api/scenarios/refresh-run" && (init as RequestInit)?.method === "POST")
      .map(([, init]) =>
        JSON.parse(String((init as RequestInit).body ?? "{}")).manual as boolean);
  }

  it("開站不觸發任何整輪刷新（#416：開站只讀已保存的資料）", async () => {
    const spy = vi.fn(async (url: string, init?: RequestInit) => {
      if (url === "/api/scenarios") {
        return { ok: true, status: 200, json: async () => [card("s1", "TLT")] };
      }
      if (url === "/api/scenarios/refresh-run" && init?.method === "POST") {
        return { ok: true, status: 200, json: async () => ({
          results: [{ scenario_id: "s1", ok: true,
                     row: card("s1", "TLT", { best_return: 1.0,
                       latest_analyzed_at: new Date().toISOString() }) }],
          remaining: [],
        }) };
      }
      throw new Error(`測試沒有為 ${url} 準備回應`);
    });
    vi.stubGlobal("fetch", spy);
    render(<App />);

    const button = await screen.findByRole("button", { name: "重新整理" });
    await waitFor(() => expect(button).toBeEnabled());
    expect(screen.getByText("TLT")).toBeInTheDocument();
    expect(runManualFlags(spy)).toEqual([]);
  });

  it("點頂部「重新整理」，manual 為 true——這是唯一會把整輪刷新標成" +
     "真人操作的入口", async () => {
    const spy = vi.fn(async (url: string, init?: RequestInit) => {
      if (url === "/api/scenarios") {
        return { ok: true, status: 200, json: async () => [card("s1", "TLT")] };
      }
      if (url === "/api/scenarios/refresh-run" && init?.method === "POST") {
        return { ok: true, status: 200, json: async () => ({
          results: [{ scenario_id: "s1", ok: true,
                     row: card("s1", "TLT", { best_return: 1.0,
                       latest_analyzed_at: new Date().toISOString() }) }],
          remaining: [],
        }) };
      }
      throw new Error(`測試沒有為 ${url} 準備回應`);
    });
    vi.stubGlobal("fetch", spy);
    render(<App />);

    await screen.findByRole("button", { name: "重新整理" });
    await userEvent.click(screen.getByRole("button", { name: "重新整理" }));

    await waitFor(() => expect(runManualFlags(spy)).toEqual([true]));
  });

  it("建立劇本後自動觸發的那一輪刷新，manual 為 false——建立本身已經" +
     "在後端算過一次活動，不是第二次真人操作", async () => {
    const created = card("s2", "SPY", { latest_analyzed_at: null, best_return: null });
    const spy = vi.fn(async (url: string, init?: RequestInit) => {
      if (url === "/api/scenarios" && init?.method === "POST") {
        return { ok: true, status: 201, json: async () => created };
      }
      if (url === "/api/scenarios") {
        return { ok: true, status: 200, json: async () => [] };
      }
      if (url === "/api/scenarios/refresh-run" && init?.method === "POST") {
        const body = JSON.parse(String(init.body ?? "{}")) as { scenario_ids?: string[] };
        const ids = body.scenario_ids ?? [];
        return { ok: true, status: 200, json: async () => ({
          results: ids.map((id) => ({ scenario_id: id, ok: true, row: created })),
          remaining: [],
        }) };
      }
      throw new Error(`測試沒有為 ${url} 準備回應`);
    });
    vi.stubGlobal("fetch", spy);
    render(<App />);

    await openCreateForm();
    await userEvent.type(screen.getByLabelText("標的代號"), "spy");
    await userEvent.type(screen.getByLabelText("目標價位"), "700");
    await pickMonth(2028, 5);
    await userEvent.click(screen.getByRole("checkbox", { name: "Call / Put" }));
    await userEvent.click(screen.getByRole("button", { name: "建立" }));

    expect(await screen.findByText("SPY")).toBeInTheDocument();
    // 開站那輪清單是空的，沒有劇本可刷新、不會打 refresh-run（既有
    // 「沒有任何劇本時不跑刷新」規則）——因此只有建立後那一輪，且
    // manual 為 false：建立本身已經在後端算過一次活動，不是真人在
    // 既有劇本上主動點刷新。
    expect(runManualFlags(spy)).toEqual([false]);
  });

  // ---------- V3.4-C（#454）：編輯計算參數後自動重新分析一次（取代 #430「編輯不分析」） ----------

  const FAMILY_ELIG = {
    "single-leg": { eligible: true, reason: null },
    "vertical-spread": { eligible: true, reason: null },
  };

  /** 一個有結果的 TLT 劇本；PATCH／刷新各自的回應由測試決定。 */
  function editEnv(patchBody: Record<string, unknown>, onRefresh: () => Promise<unknown>) {
    const original = card("s1", "TLT", { latest_analyzed_at: "2026-08-04T09:30:00+00:00",
                                          best_return: 1.5, strategies: ["vertical-spread"],
                                          family_eligibility: FAMILY_ELIG });
    const refreshCalls: string[] = [];
    let active = 0;
    let maxActive = 0;
    const spy = vi.fn(async (url: string, init?: RequestInit) => {
      if (url === "/api/scenarios") {
        return { ok: true, status: 200, json: async () => [original] };
      }
      if (url === "/api/scenarios/s1" && init?.method === "PATCH") {
        return { ok: true, status: 200, json: async () => ({ ...original, ...patchBody }) };
      }
      if (url.startsWith("/api/scenarios/s1/refresh")) {
        refreshCalls.push(url);
        active += 1;
        maxActive = Math.max(maxActive, active);
        try {
          return await onRefresh();
        } finally {
          active -= 1;
        }
      }
      throw new Error(`測試沒有為 ${url} 準備回應`);
    });
    vi.stubGlobal("fetch", spy);
    return { original, refreshCalls, maxActive: () => maxActive };
  }

  const STALE = {
    best_price: 130, best_return: null, representative_candidate: null,
    analysis_state: "stale_params",
    previous_result: { best_return: 1.5, representative_candidate: null, inputs: null },
    // 後端在 stale_params 時每類都回「尚未計算」（`_family_returns`），不帶舊數字。
    family_returns: {
      "single-leg": { state: "not_calculated", return: null, strategy: null },
      "vertical-spread": { state: "not_calculated", return: null, strategy: null },
    },
  };
  const ok = (body: unknown) => ({ ok: true, status: 200, json: async () => body });
  const tick = () => act(async () => { await new Promise((r) => setTimeout(r, 30)); });

  async function saveFirstEdit() {
    await screen.findByText("TLT");
    await userEvent.click(screen.getByRole("button", { name: "編輯 TLT 2028-05" }));
    await userEvent.click(screen.getByRole("button", { name: "儲存變更" }));
  }

  it("編輯計算參數並成功儲存 → 自動單筆重新分析一次，完成後卡片換成新結果（V3.4-C／#454）", async () => {
    const { refreshCalls } = editEnv(
      { ...STALE, reanalysis: { needed: true, reason: "params_changed" } },
      async () => ok(card("s1", "TLT", { best_price: 130, best_return: 3.2,
                                          family_eligibility: FAMILY_ELIG })));
    render(<App />);
    await saveFirstEdit();
    expect(await screen.findByText("320.0%")).toBeInTheDocument();           // 新結果自動換上
    expect(refreshCalls).toEqual(["/api/scenarios/s1/refresh"]);             // 恰好一次（不是 manual、不是補齊）
    expect(screen.queryByText("待重算")).not.toBeInTheDocument();
  });

  it("儲存後、分析完成前：卡片標「更新中」、不顯示舊 headline，舊結果不冒充新參數的結果", async () => {
    let release: (v: unknown) => void = () => undefined;
    const gate = new Promise((r) => { release = r; });
    const { refreshCalls } = editEnv(
      { ...STALE, reanalysis: { needed: true, reason: "params_changed" } },
      async () => { await gate; return ok(card("s1", "TLT", { best_return: 3.2, family_eligibility: FAMILY_ELIG })); });
    render(<App />);
    await saveFirstEdit();
    await waitFor(() => expect(refreshCalls).toHaveLength(1));
    expect(screen.queryByText("150.0%")).not.toBeInTheDocument();           // 舊 headline 不當目前結果
    expect(screen.getAllByText(/更新中/).length).toBeGreaterThan(0);
    release(undefined);
    expect(await screen.findByText("320.0%")).toBeInTheDocument();
  });

  it("只改備註（reanalysis.needed=false）或後端沒說要重新分析 → 0 次刷新請求", async () => {
    const { refreshCalls } = editEnv(
      { analysis_state: "current", reanalysis: { needed: false, reason: "notes_only" } },
      async () => ok({}));
    render(<App />);
    await saveFirstEdit();
    await tick();
    expect(refreshCalls).toEqual([]);
  });

  it("後端沒有 reanalysis 欄位（舊後端）→ 不自動重新分析，列仍標「參數已修改，待重新分析」", async () => {
    const { refreshCalls } = editEnv({ ...STALE }, async () => ok({}));
    render(<App />);
    await saveFirstEdit();
    expect(await screen.findByText("待重算")).toHaveAttribute("title", "參數已修改，待重新分析");
    expect(refreshCalls).toEqual([]);
  });

  it("連續修改：分析進行中又儲存 → 舊參數的結果被丟棄（409 superseded，不算失敗），再依最新參數分析一次，" +
     "任何時刻只有一個分析在跑", async () => {
    let calls = 0;
    let release: (v: unknown) => void = () => undefined;
    const gate = new Promise((r) => { release = r; });
    const { refreshCalls, maxActive } = editEnv(
      { ...STALE, reanalysis: { needed: true, reason: "params_changed" } },
      async () => {
        calls += 1;
        if (calls === 1) {
          await gate;                                                       // 第一次分析（舊參數）卡住
          return { ok: false, status: 409, json: async () => ({ detail: {
            stage: "superseded", message: "分析進行中參數又被修改" } }) };
        }
        return ok(card("s1", "TLT", { best_return: 4.4, family_eligibility: FAMILY_ELIG }));
      });
    render(<App />);
    await saveFirstEdit();                                                  // 第一次修改
    await waitFor(() => expect(refreshCalls).toHaveLength(1));
    await userEvent.click(screen.getByRole("button", { name: "編輯 TLT 2028-05" }));
    await userEvent.click(screen.getByRole("button", { name: "儲存變更" })); // 第二次修改（分析還沒完）
    expect(refreshCalls).toHaveLength(1);                                   // 不會同時再開一個
    release(undefined);                                                     // 舊參數那一次被後端丟棄
    expect(await screen.findByText("440.0%")).toBeInTheDocument();         // 最後畫面是最新參數的結果
    expect(refreshCalls).toHaveLength(2);                                   // 舊的＋最新的，不多不少
    expect(maxActive()).toBe(1);
    expect(screen.queryByText(/這次依舊參數的結果已丟棄/)).not.toBeInTheDocument();   // 不當成失敗亮在卡片上
  });

  it("無法立即分析（今日預算用盡）：卡片照實顯示原因與重試鈕，舊結果不冒充已更新，不反覆重試", async () => {
    const { refreshCalls } = editEnv(
      { ...STALE, reanalysis: { needed: true, reason: "params_changed" } },
      async () => ({ ok: false, status: 429, json: async () => ({ detail: {
        stage: "daily_cpu_budget", message: "今日程式測得 CPU 已用完", resume_at: "2026-09-29T00:00:00Z" } }) }));
    render(<App />);
    await saveFirstEdit();
    expect(await screen.findByText(/今日程式測得 CPU 預算已用完/)).toBeInTheDocument();
    expect(screen.getByText("待重算")).toBeInTheDocument();     // 仍是待重新分析
    expect(screen.queryByText("150.0%")).not.toBeInTheDocument();
    await tick();
    expect(refreshCalls).toHaveLength(1);                                   // 沒有在背後反覆重試
  });
});

describe("清單 → 詳細頁（V5／#53）", () => {
  const row = withReturns({
    ...(sampleRow as unknown as Record<string, unknown>),
    id: "s1", symbol: "TLT", target_price: 120, target_month: "2028-05",
    latest_analyzed_at: "2026-08-04T09:30:00+00:00", best_return: 1.5,
    target_anchor: "2028-05-19", days_to_anchor: 653,
  });

  afterEach(() => {
    window.location.hash = "";
  });

  it("卡片本身就是進詳細頁的連結，帶著那個劇本的身分", async () => {
    mockRoutes({
      "/api/scenarios": { json: async () => [row] },
      "/api/scenarios/": { json: async () => row },
    });
    render(<App />);

    const link = await screen.findByRole("link", { name: /TLT 2028-05/ });
    expect(link).toHaveAttribute("href", "#/s/s1");
  });

  it("網址指向某個劇本時直接顯示詳細頁，不是劇本庫", async () => {
    window.location.hash = "#/s/s1";
    mockRoutes({
      "/api/scenarios": { json: async () => [row] },
      "/api/scenarios/s1": { json: async () => ({ ...row, latest_result: null }) },
    });
    render(<App />);

    // 詳細頁在畫面上（返回入口＋該劇本的標的），建立表單不在
    expect(await screen.findByRole("link", { name: "‹ 劇本庫" })).toBeInTheDocument();
    expect(screen.queryByLabelText("標的代號")).not.toBeInTheDocument();
  });

  it("hash 變回劇本庫就回到清單——返回鍵要能用", async () => {
    window.location.hash = "#/s/s1";
    mockRoutes({
      "/api/scenarios": { json: async () => [row] },
      "/api/scenarios/s1": { json: async () => ({ ...row, latest_result: null }) },
    });
    render(<App />);
    await screen.findByRole("link", { name: "‹ 劇本庫" });

    window.location.hash = "#/";
    // jsdom 的 hashchange 是非同步派送的，等畫面自己跟上
    expect(await screen.findByRole("heading", { name: "劇本庫" }))
      .toBeInTheDocument();
  });
});

describe("手機返回劇本庫還原捲動位置（MVP-v2／#77、#83）", () => {
  const row = withReturns({
    ...(sampleRow as unknown as Record<string, unknown>),
    id: "s1", symbol: "TLT", target_price: 120, target_month: "2028-05",
    latest_analyzed_at: "2026-08-04T09:30:00+00:00", best_return: 1.5,
    target_anchor: "2028-05-19", days_to_anchor: 653,
  });

  afterEach(() => {
    window.location.hash = "";
  });

  it("進詳細頁前記住捲動位置，返回後呼叫 scrollTo 還原到同一個位置", async () => {
    mockRoutes({
      "/api/scenarios": { json: async () => [row] },
      "/api/scenarios/s1": { json: async () => ({ ...row, latest_result: null }) },
    });
    const scrollToSpy = vi.spyOn(window, "scrollTo");
    render(<App />);
    await screen.findByText("TLT");

    // 模擬使用者往下捲動——手機版劇本庫掛著一個 `scroll` 監聽器持續
    // 記錄最新位置（App.tsx 的既有寫法），這裡直接發事件觸發它。
    Object.defineProperty(window, "scrollY", { value: 480, configurable: true });
    window.dispatchEvent(new Event("scroll"));

    window.location.hash = "#/s/s1";
    await screen.findByRole("link", { name: "‹ 劇本庫" });

    scrollToSpy.mockClear();
    window.location.hash = "";
    await screen.findByText("TLT");

    // `useLayoutEffect` 在回到劇本庫的那一刻同步呼叫，把離開前記住的
    // 480 還原回去——不是隨機值、也不是恆為 0（那樣等於沒還原）。
    expect(scrollToSpy).toHaveBeenCalledWith(0, 480);
  });

  it("桌面版不需要這段——左右兩欄本來就常駐，詳細頁切換不會卸載劇本庫",
    async () => {
      stubDesktopViewport();
      mockRoutes({
        "/api/scenarios": { json: async () => [row] },
        "/api/scenarios/s1": { json: async () => ({ ...row, latest_result: null }) },
      });
      const scrollToSpy = vi.spyOn(window, "scrollTo");
      render(<App />);
      await screen.findByText("TLT");

      Object.defineProperty(window, "scrollY", { value: 480, configurable: true });
      window.dispatchEvent(new Event("scroll"));

      window.location.hash = "#/s/s1";
      await screen.findByRole("link", { name: "‹ 劇本庫" });
      window.location.hash = "";
      await screen.findByText("TLT");

      expect(scrollToSpy).not.toHaveBeenCalled();
    });

  it("新增表單開合狀態在返回後維持——App 本身不會因為導覽而重新掛載", async () => {
    mockRoutes({
      "/api/scenarios": { json: async () => [row] },
      "/api/scenarios/s1": { json: async () => ({ ...row, latest_result: null }) },
    });
    render(<App />);
    await openCreateForm();
    expect(screen.getByLabelText("標的代號")).toBeVisible();

    window.location.hash = "#/s/s1";
    await screen.findByRole("link", { name: "‹ 劇本庫" });
    window.location.hash = "";
    await screen.findByText("TLT");

    expect(screen.getByLabelText("標的代號")).toBeVisible();
  });
});

/** 桌面寬度：`window.matchMedia` 回真，模擬寬螢幕（#72）。 */
function stubDesktopViewport() {
  vi.stubGlobal("matchMedia", (query: string) => fakeMediaQueryList(true, query));
}

describe("桌面版頁面級導覽（OG-02／#318，取代 #72／#75 側欄常駐 " +
         "master/detail）", () => {
  const rowA = withReturns({
    ...(sampleRow as unknown as Record<string, unknown>),
    id: "s1", symbol: "TLT", target_price: 120, target_month: "2028-05",
    latest_analyzed_at: "2026-08-04T09:30:00+00:00", best_return: 1.5,
    target_anchor: "2028-05-19", days_to_anchor: 653,
  });
  const rowB = withReturns({
    ...(sampleRow as unknown as Record<string, unknown>),
    id: "s2", symbol: "SPY", target_price: 500, target_month: "2027-01",
    latest_analyzed_at: "2026-08-04T09:30:00+00:00", best_return: 2.5,
    target_anchor: "2027-01-15", days_to_anchor: 200,
  });

  afterEach(() => {
    window.location.hash = "";
  });

  it("點劇本進全寬詳細頁：劇本庫（含建立入口）不再同時顯示，返回連結" +
     "可用", async () => {
    stubDesktopViewport();
    window.location.hash = "#/s/s1";
    mockRoutes({
      "/api/scenarios": { json: async () => [rowA] },
      "/api/scenarios/s1": { json: async () => ({ ...rowA, latest_result: null }) },
    });
    render(<App />);

    // 詳細頁內容（返回入口＋標的名）在畫面上。
    expect(await screen.findByRole("link", { name: "‹ 劇本庫" })).toBeInTheDocument();
    expect(await screen.findByText("尚未分析")).toBeInTheDocument();
    // OG-02：側欄退場，劇本庫清單卡片與建立劇本膠囊鈕不再與詳細頁
    // 同時掛載——這正是要退場的既有行為，不是回歸。
    expect(screen.queryByRole("link", { name: /TLT 2028-05/ })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "＋ 建立劇本" }))
      .toBeInTheDocument(); // 建立劇本改在常駐頂欄，任何頁面都在。
  });

  it("從詳細頁點『‹ 劇本庫』返回連結，回到劇本庫頁面看得到清單",
    async () => {
    stubDesktopViewport();
    window.location.hash = "#/s/s1";
    mockRoutes({
      "/api/scenarios": { json: async () => [rowA] },
      "/api/scenarios/s1": { json: async () => ({ ...rowA, latest_result: null }) },
      "/api/scenarios/": { json: async () => rowA },
    });
    render(<App />);

    await userEvent.click(await screen.findByRole("link", { name: "‹ 劇本庫" }));
    expect(window.location.hash).toBe("#/");
    expect(await screen.findByRole("link", { name: /TLT 2028-05/ })).toBeInTheDocument();
    // 回到劇本庫頁面後，詳細頁內容不再掛載。
    expect(screen.queryByText("尚未分析")).not.toBeInTheDocument();
  });

  it("瀏覽器上一頁／下一頁在劇本庫↔詳細頁之間正常切換（AC，jsdom 無" +
     "真的歷史紀錄，直接改 hash 模擬返回鍵按下去之後瀏覽器會做的事）",
    async () => {
    stubDesktopViewport();
    window.location.hash = "#/s/s1";
    mockRoutes({
      "/api/scenarios": { json: async () => [rowA, rowB] },
      "/api/scenarios/s1": { json: async () => ({ ...rowA, latest_result: null }) },
      "/api/scenarios/s2": { json: async () => ({ ...rowB, latest_result: null }) },
      "/api/scenarios/": { json: async () => rowA },
    });
    render(<App />);
    expect(await screen.findByText("尚未分析")).toBeInTheDocument();

    // 上一頁：回劇本庫。
    window.location.hash = "#/";
    expect(await screen.findByRole("link", { name: /TLT 2028-05/ })).toBeInTheDocument();

    // 下一頁：回到 s1 詳細頁。
    window.location.hash = "#/s/s1";
    expect(await screen.findByText("尚未分析")).toBeInTheDocument();

    // 再上一頁到另一個劇本（s2）也正確切換內容。
    window.location.hash = "#/s/s2";
    await waitFor(() => expect(window.location.hash).toBe("#/s/s2"));
  });
});

describe("桌面版：主要操作入口收攏到工作區上方（#75，MVP-v2／#77 起僅桌面）", () => {
  // #75 原本涵蓋所有寬度；MVP-v2（#77、#81）裁示手機改走標題列的獨立
  // 入口（SW-04／#333 起見 `App.tsx` 手機首頁分支），#75 的工具列頂部
  // 入口自此縮限成桌面現狀——這裡的每個案例都先切到桌面寬度，斷言才
  // 對得上現在實際覆蓋的範圍。
  const row = withReturns({
    ...(sampleRow as unknown as Record<string, unknown>),
    id: "s1", symbol: "TLT", target_price: 120, target_month: "2028-05",
    latest_analyzed_at: "2026-08-04T09:30:00+00:00", best_return: 1.5,
    target_anchor: "2028-05-19", days_to_anchor: 653,
  });

  it("建立劇本表單預設收合，工具列上有明確的頂部入口，按下去才展開", async () => {
    stubDesktopViewport();
    mockRoutes({
      "/api/scenarios": { json: async () => [row] },
      "/api/scenarios/": { json: async () => row },
    });
    render(<App />);

    await screen.findByText("TLT");
    // 不必先展開表單就看得到入口；也不該一開站就把表單畫在螢幕上
    // ——原本的臭蟲正是「永遠展開」。表單本身一律掛著（`hidden` 屬性
    // 切換可見度，見 `App.tsx` 的 code review 跟進），所以這裡驗的是
    // 「看不看得到」而不是「在不在 DOM 裡」。
    expect(screen.getByRole("button", { name: "＋ 建立劇本" })).toBeInTheDocument();
    expect(screen.getByLabelText("標的代號")).not.toBeVisible();

    await openCreateForm();
    expect(screen.getByLabelText("標的代號")).toBeVisible();
  });

  it("關閉建立表單抽屜不會清空使用者已經打的內容（OG-02／#318 起改用" +
     "抽屜自己的關閉鈕，不再是同一顆按鈕的 toggle 文字）", async () => {
    // code review 跟進：面板原本用條件渲染整個卸載重掛，使用者打到
    // 一半手滑點到關閉鈕，剛打的字就白打了——改用 `hidden` 屬性切換
    // 可見度後，這裡直接驗證關閉再展開，內容還在。
    stubDesktopViewport();
    mockRoutes({
      "/api/scenarios": { json: async () => [row] },
      "/api/scenarios/": { json: async () => row },
    });
    render(<App />);
    await openCreateForm();
    await userEvent.type(screen.getByLabelText("標的代號"), "spy");

    await userEvent.click(
      screen.getByRole("button", { name: "關閉建立表單抽屜" }));
    expect(screen.getByLabelText("標的代號")).not.toBeVisible();

    await userEvent.click(screen.getByRole("button", { name: "＋ 建立劇本" }));
    expect(screen.getByLabelText("標的代號")).toHaveValue("spy");
  });

  it("建立劇本入口在常駐頂欄、刷新入口在劇本庫頁面自己的頁首——OG-02" +
     "（#318）起兩者分屬不同的常駐 chrome，不再是同一個工具列裡的兩顆" +
     "按鈕；OG-03（#320）起頁首本身已從獨立的 Toolbar.tsx（帶 header " +
     "banner landmark）併入 ScenarioList.tsx 的 .lib-header（純 div，" +
     "本身不是地標元素）", async () => {
    stubDesktopViewport();
    mockRoutes({
      "/api/scenarios": { json: async () => [row] },
      "/api/scenarios/": { json: async () => row },
    });
    render(<App />);

    // `TopBar` 本身是 `<div>` 不是 `<header>`（見該檔案檔頭說明）——
    // 建立劇本按鈕因此直接全域查找即可，畫面上只會有這一顆。
    const createButton = await screen.findByRole(
      "button", { name: "＋ 建立劇本" });
    expect(createButton).toBeInTheDocument();

    // 劇本庫頁面自己的頁首（`ScenarioList.tsx` 的 `.lib-header`，
    // OG-03 併入 `Toolbar.tsx` 原本的職責）用它自己的 `<h1>劇本庫</h1>`
    // 當唯一錨點找回整個頁首容器——OG-02 起只剩「重新整理」，建立劇本
    // ／垃圾桶已搬進頂欄導覽，不再重複顯示。
    const heading = await screen.findByRole("heading", { name: "劇本庫" });
    const header = heading.closest(".lib-header") as HTMLElement;
    expect(within(header).getByRole("button", { name: /重新整理|刷新中/ }))
      .toBeInTheDocument();
    expect(within(header).queryByRole("button", { name: "＋ 建立劇本" }))
      .not.toBeInTheDocument();
    expect(within(header).queryByRole("button", { name: "垃圾桶" }))
      .not.toBeInTheDocument();
    // UX-01（#474）：垃圾桶入口在劇本庫標題列，是寫出文字的連結（不是導覽項目、也不是圖示鈕）。
    expect(within(header).getByRole("link", { name: "垃圾桶" }))
      .toHaveAttribute("href", "#/trash");

    // code review 跟進：展開鈕要有 `aria-controls` 指向它控制的面板，
    // 不是只有 `aria-expanded`——跟 `CreateForm.tsx` 裡 `MonthPicker`
    // 展開鈕同一套寫法（該檔案既有慣例），螢幕閱讀器才找得到面板在哪。
    const panelId = createButton.getAttribute("aria-controls");
    expect(panelId).toBeTruthy();
    expect(document.getElementById(panelId!)).toContainElement(
      screen.getByLabelText("標的代號"));
  });

  it("常駐頂欄導覽：劇本庫／設定兩個入口（Normal；垃圾桶入口在劇本庫標題列，" +
     "UX-01／#474），當前頁有明確" +
     "指示（OG-02／#318；SW-02／#332 起用 aria-current=page，不是 " +
     "class）", async () => {
    stubDesktopViewport();
    mockRoutes({
      "/api/scenarios": { json: async () => [row] },
      "/api/scenarios/": { json: async () => row },
    });
    render(<App />);

    await screen.findByText("TLT");
    const nav = screen.getByRole("link", { name: "劇本庫" })
      .closest("nav")!;
    const names = within(nav).getAllByRole("link").map((a) => a.textContent);
    expect(names).toEqual(["劇本庫", "設定"]);
    expect(within(nav).getByRole("link", { name: "劇本庫" }))
      .toHaveAttribute("aria-current", "page");
    expect(within(nav).queryByRole("link", { name: "垃圾桶" })).not.toBeInTheDocument();
  });

  it("劇本清單下方已無任何主要操作——建立入口在工作區最上方", async () => {
    stubDesktopViewport();
    mockRoutes({
      "/api/scenarios": { json: async () => [row] },
      "/api/scenarios/": { json: async () => row },
    });
    const { container } = render(<App />);

    await screen.findByText("TLT");
    // OG-03（#320）：`Toolbar.tsx`（`header.toolbar`）已刪除，頁首
    // 併入 `ScenarioList.tsx` 的 `.lib-header`（純 `<div>`）。
    const header = container.querySelector(".lib-header")!;
    // #108：桌面版劇本庫卡片瘦身後改沿用 `.compact-list`（原本只有
    // 手機版在用），不再是 `ul.list`。
    const list = container.querySelector("ul.compact-list")!;
    // `DOCUMENT_POSITION_FOLLOWING`：頁首出現在清單之前，不是掛在
    // 清單卡片全部跑完之後才看得到的東西。展開表單前後都要成立
    // ——面板一律掛著（`hidden` 屬性切換可見度），不會因為展開就被
    // 插到清單後面。
    expect(header.compareDocumentPosition(list))
      .toBe(Node.DOCUMENT_POSITION_FOLLOWING);

    await openCreateForm();
    expect(header.compareDocumentPosition(list))
      .toBe(Node.DOCUMENT_POSITION_FOLLOWING);
  });
});

describe("手機版頂欄（OG-09／#319，取代 iOS Large Title 版式的 " +
        "`Toolbar`）：不重複顯示垃圾桶／設定入口——兩者已經在下方的 " +
        "`BottomNav` 各有一份", () => {
  const row = withReturns({
    ...(sampleRow as unknown as Record<string, unknown>),
    id: "s1", symbol: "TLT", target_price: 120, target_month: "2028-05",
    latest_analyzed_at: "2026-08-04T09:30:00+00:00", best_return: 1.5,
    target_anchor: "2028-05-19", days_to_anchor: 653,
  });

  it("頂欄只有品牌、（角色，若非 Normal User）、重新整理——沒有垃圾桶／" +
     "設定按鈕；底部導覽三個分頁都在，且能各自導向正確 hash（SW-04／" +
     "#333 起無建立分頁）", async () => {
    mockRoutes({
      "/api/scenarios": { json: async () => [row] },
      "/api/scenarios/": { json: async () => row },
    });
    render(<App />);
    await screen.findByText("TLT");

    const mnav = document.querySelector(".mnav")!;
    expect(within(mnav as HTMLElement).getByText("Option Chaser"))
      .toBeInTheDocument();
    expect(within(mnav as HTMLElement)
      .getByRole("button", { name: /重新整理|刷新中/ })).toBeInTheDocument();
    expect(within(mnav as HTMLElement).queryByRole("link", { name: "垃圾桶" }))
      .not.toBeInTheDocument();
    expect(within(mnav as HTMLElement).queryByRole("button", { name: "設定" }))
      .not.toBeInTheDocument();

    // 底部導覽（UX-01／#474）：劇本庫／設定（Normal），各自的 hash；垃圾桶不在導覽列，
    // 入口是劇本庫頁標題列的文字連結。
    const bottomNav = screen.getByRole("navigation", { name: "主要導覽" });
    expect(within(bottomNav).queryByRole("link", { name: /垃圾桶/ })).not.toBeInTheDocument();
    expect(within(bottomNav).getByRole("link", { name: /設定/ }))
      .toHaveAttribute("href", "#/settings");
    expect(screen.getByRole("link", { name: "垃圾桶" })).toHaveAttribute("href", "#/trash");
  });
});

describe("SW-04（#333，Seed Warm）：手機首頁只有一個建立入口，Dashboard 佔位整個移除", () => {
  const row = withReturns({
    ...(sampleRow as unknown as Record<string, unknown>),
    id: "s1", symbol: "TLT", target_price: 120, target_month: "2028-05",
    latest_analyzed_at: "2026-08-04T09:30:00+00:00", best_return: 1.5,
    target_anchor: "2028-05-19", days_to_anchor: 653,
  });

  it("整個手機首頁只有一顆「建立劇本」按鈕，標題列與底部導覽都不重複", async () => {
    mockRoutes({
      "/api/scenarios": { json: async () => [row] },
      "/api/scenarios/": { json: async () => row },
      "/api/me/usage-summary": { json: async () => ({
        active_scenarios: 1, max_active_scenarios: 10, quota_exempt: false,
        last_activity_at: null,
        best_return: null, best_return_symbol: null,
        best_return_strategy: null, best_return_target_month: null,
      }) },
    });
    render(<App />);
    await screen.findByText("TLT");

    expect(screen.getAllByRole("button", { name: /建立劇本/ })).toHaveLength(1);
    expect(screen.queryByLabelText("Dashboard")).not.toBeInTheDocument();
    expect(screen.queryByText(/跨劇本指標規劃中/)).not.toBeInTheDocument();

    // 底部導覽（Normal）兩格（劇本庫、設定；UX-01／#474 起無垃圾桶），沒有第二個建立入口。
    const bottomNav = screen.getByRole("navigation", { name: "主要導覽" });
    expect(within(bottomNav).getAllByRole("link")).toHaveLength(2);
    expect(within(bottomNav).queryByRole("link", { name: /建立/ }))
      .not.toBeInTheDocument();
  });

  it("標題列的建立入口點下去，原位展開既有建立表單（不換頁）", async () => {
    mockRoutes({
      "/api/scenarios": { json: async () => [row] },
      "/api/scenarios/": { json: async () => row },
    });
    render(<App />);
    await screen.findByText("TLT");

    expect(screen.queryByLabelText("標的代號")).not.toBeVisible();
    await userEvent.click(screen.getByRole("button", { name: "＋ 建立劇本" }));
    expect(screen.getByLabelText("標的代號")).toBeVisible();
    expect(screen.getByRole("button", { name: "收合建立表單" }))
      .toHaveAttribute("aria-expanded", "true");
  });
});

describe("SW-10（#340）／PB-12（#302）：全站常駐頁尾；首頁 Beta 說明已移入" +
         "設定→免責聲明，不再常駐主流程", () => {
  const row = withReturns({
    ...(sampleRow as unknown as Record<string, unknown>),
    id: "s1", symbol: "TLT", target_price: 120, target_month: "2028-05",
    latest_analyzed_at: "2026-08-04T09:30:00+00:00", best_return: 1.5,
    target_anchor: "2028-05-19", days_to_anchor: 653,
  });

  afterEach(() => { window.location.hash = ""; });

  it("手機首頁：頁尾常駐可見，`.beta-notice` 常駐區塊已不存在", async () => {
    mockRoutes({
      "/api/scenarios": { json: async () => [row] },
      "/api/scenarios/": { json: async () => row },
    });
    const { container } = render(<App />);

    await screen.findByText("TLT");
    expect(container.querySelector(".beta-notice")).not.toBeInTheDocument();
    const footer = container.querySelector("footer.site-footer");
    expect(footer).toBeInTheDocument();
    expect(footer).toHaveTextContent(/非投資建議/);
  });

  it("桌面首頁：頁尾在整個 desktop-shell 之下常駐（OG-02／#318 起側欄退場，" +
     "改為單一全寬頁面），`.beta-notice` 常駐區塊已不存在", async () => {
    stubDesktopViewport();
    mockRoutes({
      "/api/scenarios": { json: async () => [row] },
      "/api/scenarios/": { json: async () => row },
    });
    const { container } = render(<App />);

    await screen.findByText("TLT");
    expect(container.querySelector(".beta-notice")).not.toBeInTheDocument();
    expect(container.querySelector("footer.site-footer")).toBeInTheDocument();
  });

  it("桌面版切到垃圾桶頁面，頁尾依然常駐，`.beta-notice` 兩個頁面都不存在" +
     "（不是「只在首頁顯示」，是整個常駐區塊已經整組移除）", async () => {
    stubDesktopViewport();
    mockRoutes({
      "/api/scenarios": { json: async () => [row] },
      "/api/scenarios?include_archived=true": { json: async () => [] },
      "/api/scenarios/": { json: async () => row },
    });
    const { container } = render(<App />);
    await screen.findByText("TLT");
    expect(container.querySelector(".beta-notice")).not.toBeInTheDocument();

    window.location.hash = "#/trash";
    await screen.findByRole("heading", { name: "垃圾桶" });
    expect(container.querySelector(".beta-notice")).not.toBeInTheDocument();
    expect(container.querySelector("footer.site-footer")).toBeInTheDocument();
  });

  it("手機版垃圾桶畫面也看得到頁尾", async () => {
    mockRoutes({
      "/api/scenarios": { json: async () => [row] },
      "/api/scenarios?include_archived=true": { json: async () => [] },
      "/api/scenarios/": { json: async () => row },
    });
    const { container } = render(<App />);
    await screen.findByText("TLT");

    // UX-01（#474）：見上方「點垃圾桶入口進到垃圾桶畫面」測試的同一句
    // 說明——垃圾桶入口在手機版是劇本庫標題列的文字連結。
    await userEvent.click(await screen.findByRole("link", { name: "垃圾桶" }));
    await screen.findByRole("heading", { name: "垃圾桶" });

    expect(container.querySelector("footer.site-footer")).toBeInTheDocument();
  });

  it("手機版詳細頁也看得到頁尾", async () => {
    mockRoutes({
      "/api/scenarios": { json: async () => [row] },
      "/api/scenarios/": { json: async () => row },
    });
    const { container } = render(<App />);
    await userEvent.click(await screen.findByText("TLT"));

    expect(container.querySelector("footer.site-footer")).toBeInTheDocument();
  });

  it("設定畫面（手機／桌面皆是）也看得到頁尾，隱私頁連結指向真的路由",
    async () => {
    // Settings 掛載時會另外打幾個既有端點——依 URL 分流成最小可行回應，
    // 這裡只關心「頁尾有沒有渲染」，不重新測 Settings 本身的業務邏輯
    // （那由 `Settings.test.tsx` 專屬覆蓋）。
    const spy = vi.fn(async (url: string) => {
      if (String(url).startsWith("/api/diagnostics")) {
        return { ok: true, status: 200, json: async () => [] };
      }
      if (String(url).startsWith("/api/auth/status")) {
        return { ok: true, status: 200, json: async () => ({ role: "normal" }) };
      }
      if (String(url).startsWith("/api/superuser/")) {
        return { ok: true, status: 200, json: async () => [] };
      }
      if (String(url).startsWith("/api/settings")) {
        return {
          ok: true, status: 200,
          json: async () => ({
            supported_providers: [],
            market_data: { mode: "default", provider: null, default_label: "Cboe" },
            historical_iv: { mode: "default", provider: null, default_label: "無" },
            credentials: {},
            market_data_effective: { source: "Cboe", fallback: false, reason: null },
            historical_iv_enabled: false,
            updated_at: null,
          }),
        };
      }
      if (url === "/api/scenarios/refresh-run") {
        return { ok: true, status: 200,
                 json: async () => ({ results: [], remaining: [] }) };
      }
      // 手機／桌面 master-detail 都需要一份劇本清單才能渲染出設定
      // 入口，但這裡不需要真的有劇本——空清單就不會觸發任何刷新。
      return { ok: true, status: 200, json: async () => [] };
    });
    vi.stubGlobal("fetch", spy);
    window.location.hash = "#/settings";
    const { container } = render(<App />);

    // CLAUDE-SETTINGS-ROLE-IA-001：Normal User 的設定頁沒有 Data / API，
    // 改等 Normal 版面必有的登入表單。
    await screen.findByLabelText("密碼");
    expect(container.querySelector("footer.site-footer")).toBeInTheDocument();
    expect(container.querySelector(`a[href="${"#/privacy"}"]`)).toBeInTheDocument();
  });

  it("CLAUDE-SETTINGS-ROLE-IA-001：Super Admin 從設定頁的入口進到獨立管理中心，" +
     "重設權限後管理中心不再可用", async () => {
    let role = "superadmin";
    const OPP_DEFAULTS = {
      universe_id: "sp500", custom_symbols: [], percentile_max: 20,
      dispersion_max: 10, strategies: ["single-leg"], sort: "return",
    };
    const spy = vi.fn(async (url: string) => {
      const u = String(url);
      if (u.startsWith("/api/auth/status")) {
        return { ok: true, status: 200, json: async () => ({ role }) };
      }
      if (u === "/api/auth/reset-role") {
        role = "normal";
        return { ok: true, status: 200, json: async () => ({ role }) };
      }
      if (u.startsWith("/api/ops/metrics")) {
        return { ok: true, status: 200, json: async () => ({
          chain_fetch_count: [], chain_429_count: [], stale_serve_count: [],
          cold_miss_count: [], refresh_duration_ms: [],
          abandoned_owner_cleanup_count: [], table_size: {},
          anonymous_owners: { active: 0, abandoned: 0, eligible_for_hard_delete: 0,
                             protected: 0, total: 0 },
          scenarios: { total: 0, average_per_owner: 0 }, alerts: [],
          vendor_fuse: { used: 0, budget: null },
        }) };
      }
      if (u.startsWith("/api/settings")) {
        return { ok: true, status: 200, json: async () => ({
          supported_providers: [],
          market_data: { mode: "default", provider: null, default_label: "Cboe" },
          historical_iv: { mode: "default", provider: null, default_label: "無" },
          credentials: {},
          market_data_effective: { source: "Cboe", fallback: false, reason: null },
          historical_iv_enabled: false, updated_at: null,
          // OS-02（#391）：Super Admin 的設定頁也掛著機會搜尋區塊。
          opportunity_search: OPP_DEFAULTS,
          opportunity_search_options: {
            universes: [], strategies: [], sorts: [{ id: "return", label: "股價達標時的策略報酬（高→低）" }],
            custom_symbols_max: 50, defaults: OPP_DEFAULTS,
          },
        }) };
      }
      if (u === "/api/scenarios/refresh-run") {
        return { ok: true, status: 200, json: async () => ({ results: [], remaining: [] }) };
      }
      return { ok: true, status: 200, json: async () => [] };
    });
    vi.stubGlobal("fetch", spy);
    window.location.hash = "#/settings";
    render(<App />);

    await userEvent.click(await screen.findByRole("link", { name: /進入管理中心/ }));
    expect(await screen.findByRole("heading", { name: "管理中心" })).toBeInTheDocument();
    expect(await screen.findByRole("region", { name: "Super User 管理面板" }))
      .toBeInTheDocument();

    // 回設定頁重設權限，再直接打 #/admin：不再掛載管理面板，被導回設定頁。
    await userEvent.click(screen.getByRole("link", { name: "← 設定" }));
    await userEvent.click(await screen.findByRole("button", { name: "重設為 Normal User" }));
    await screen.findByLabelText("密碼");
    act(() => { window.location.hash = "#/admin"; });
    await waitFor(() => expect(window.location.hash).toBe("#/settings"));
    expect(screen.queryByRole("region", { name: "Super User 管理面板" }))
      .not.toBeInTheDocument();
  });

  it("隱私頁路由可達，內容齊全，頁尾也在——不分裝置寬度", async () => {
    mockRoutes({ "/api/scenarios": { json: async () => [] } });
    window.location.hash = "#/privacy";
    const { container } = render(<App />);

    expect(await screen.findByRole("heading", { name: "隱私與資料政策" }))
      .toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "怎麼刪" })).toBeInTheDocument();
    // 「怎麼刪」連到真的可用的自助刪除入口（設定頁的 `DeleteMyData`）。
    expect(container.querySelector(`a[href="${"#/settings"}"]`))
      .toBeInTheDocument();
    expect(container.querySelector("footer.site-footer")).toBeInTheDocument();
  });

  it("空清單顯示引導文字，不自動建立示範劇本", async () => {
    const spy = mockRoutes({ "/api/scenarios": { json: async () => [] } });
    render(<App />);

    expect(await screen.findByText(/還沒有劇本/)).toBeInTheDocument();
    // 開站流程只呼叫 `GET /api/scenarios`（空清單就沒有劇本可刷新）——
    // 沒有任何一次呼叫是建立劇本的 `POST /api/scenarios`。
    const posted = spy.mock.calls.some(
      ([, init]) => (init as RequestInit | undefined)?.method === "POST");
    expect(posted).toBe(false);
  });
});

describe("SW-13（PR #344 P2）：首頁 usage summary 在操作成功後即時同步，" +
         "無關互動不多打請求", () => {
  const baseRow = withReturns({
    ...(sampleRow as unknown as Record<string, unknown>),
    id: "s1", symbol: "TLT", target_price: 120, target_month: "2028-05",
    latest_analyzed_at: "2026-08-04T09:30:00+00:00", best_return: 1.5,
    target_anchor: "2028-05-19", days_to_anchor: 653,
  });
  const secondRow = { ...baseRow, id: "s2", symbol: "SPY" };

  afterEach(() => {
    window.location.hash = "";
  });

  /**
   * 一個最小的假後端：`active`／`archived` 兩份清單＋目前的最佳報酬，
   * `/api/me/usage-summary` 每次都照「現在」的狀態算——跟真後端一樣
   * 是後端真相，前端要看到新數字就只能真的重抓。`refreshBest` 是下一次
   * 刷新成功後後端會算出的最佳報酬（測試中途改它，模擬行情變了）。
   */
  function fakeBackend(initial: { active: Record<string, unknown>[];
                                  archived?: Record<string, unknown>[] }) {
    const state = {
      active: [...initial.active],
      archived: [...(initial.archived ?? [])],
      best: 1.5 as number | null,
      refreshBest: 1.5,
      archiveFails: false,
      refreshFails: false,
    };
    const ok = (json: unknown, status = 200) =>
      ({ ok: true, status, json: async () => json });
    const spy = vi.fn(withRefreshRunBridge(async (url, init) => {
      if (url === "/api/me/usage-summary") {
        return ok({
          active_scenarios: state.active.length, max_active_scenarios: 10,
          quota_exempt: false, last_activity_at: null,
          best_return: state.best,
          best_return_symbol: state.best === null ? null : "TLT",
          best_return_strategy: null, best_return_target_month: null,
        });
      }
      if (url === "/api/scenarios" && init?.method === "POST") {
        const created = { ...baseRow, id: "s-new", symbol: "SPY",
                          latest_analyzed_at: null, best_return: null };
        state.active.push(created);
        return ok(created, 201);
      }
      if (url === "/api/scenarios") return ok(state.active);
      if (url === "/api/scenarios?include_archived=true") {
        return ok([...state.active,
                   ...state.archived.map((r) => ({ ...r, archived_at: "2026-08-05T00:00:00+00:00" }))]);
      }
      const id = decodeURIComponent(url.split("/")[3] ?? "");
      if (url.endsWith("/archive")) {
        if (state.archiveFails) {
          return { ok: false, status: 500, json: async () => ({ detail: "封存失敗" }) };
        }
        const row = state.active.find((r) => r.id === id)!;
        state.active = state.active.filter((r) => r.id !== id);
        state.archived.push(row);
        return ok({ archived: true });
      }
      if (url.endsWith("/restore")) {
        const row = state.archived.find((r) => r.id === id)!;
        state.archived = state.archived.filter((r) => r.id !== id);
        state.active.push(row);
        return ok({ restored: true });
      }
      if (url.endsWith("/refresh")) {
        if (state.refreshFails) {
          return { ok: false, status: 502,
                   json: async () => ({ detail: { stage: "fetch", message: "抓不到報價" } }) };
        }
        state.best = state.refreshBest;
        const row = state.active.find((r) => r.id === id) ?? baseRow;
        return ok(withReturns({ ...row, best_return: state.refreshBest }));
      }
      if (url.startsWith("/api/scenarios/")) {
        return ok(state.active.find((r) => r.id === id) ?? baseRow);
      }
      if (url === "/api/auth/status") return ok({ role: "normal" });
      return ok({});
    }));
    vi.stubGlobal("fetch", spy);
    const usageCalls = () =>
      spy.mock.calls.filter(([u]) => u === "/api/me/usage-summary").length;
    return { state, usageCalls };
  }

  /** 等開站落地：掛載時抓一次摘要。#416 起開站只讀、不刷新，所以不會
   *  再有「開站刷新成功後失效重抓」那一次。 */
  async function settleStartup(usageCalls: () => number, strip: () => HTMLElement,
                               text: string) {
    await screen.findByRole("button", { name: "重新整理" });
    await waitFor(() => expect(usageCalls()).toBe(1));
    await waitFor(() => expect(within(strip()).getByText(text)).toBeInTheDocument());
  }

  const mobileStrip = () =>
    document.querySelector(".mobile-stats-grid") as HTMLElement;
  const desktopStrip = () =>
    document.querySelector(".lib-stats-strip") as HTMLElement;
  /** 換頁回來後 strip 重新掛載，等它出現在 DOM 上。 */
  const mounted = (strip: () => HTMLElement | null) => waitFor(() => {
    const el = strip();
    expect(el).not.toBeNull();
    return el as HTMLElement;
  });

  it("開站只讀已保存的最佳報酬，不刷新（#416）", async () => {
    const { state, usageCalls } = fakeBackend({ active: [baseRow] });
    state.refreshBest = 1.8;    // 要是開站刷新了，就會變成這個值
    render(<App />);

    await settleStartup(usageCalls, mobileStrip, "150.0%");
    expect(within(mobileStrip()).queryByText("180.0%")).not.toBeInTheDocument();
  });

  it("手機：建立成功後「進行中劇本」立即 +1", async () => {
    const { usageCalls } = fakeBackend({ active: [baseRow] });
    render(<App />);
    await settleStartup(usageCalls, mobileStrip, "1 / 10");

    await openCreateForm();
    await userEvent.type(screen.getByLabelText("標的代號"), "spy");
    await userEvent.type(screen.getByLabelText("目標價位"), "700");
    await pickMonth(2028, 5);
    await userEvent.click(screen.getByRole("checkbox", { name: "Call / Put" }));
    await userEvent.click(screen.getByRole("button", { name: "建立" }));

    expect(await within(mobileStrip()).findByText("2 / 10")).toBeInTheDocument();
  });

  it("桌面：封存成功後「進行中劇本」立即 -1", async () => {
    stubDesktopViewport();
    const { usageCalls } = fakeBackend({ active: [baseRow, secondRow] });
    render(<App />);
    await settleStartup(usageCalls, desktopStrip, "2 / 10");

    await userEvent.click(screen.getByRole("button", { name: "封存 TLT 2028-05" }));

    expect(await within(desktopStrip()).findByText("1 / 10")).toBeInTheDocument();
  });

  it("封存失敗：摘要不重抓、數字不變（不顯示不存在的新狀態）", async () => {
    const { state, usageCalls } = fakeBackend({ active: [baseRow, secondRow] });
    render(<App />);
    await settleStartup(usageCalls, mobileStrip, "2 / 10");
    state.archiveFails = true;

    await userEvent.click(screen.getByRole("button", { name: "封存 TLT 2028-05" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("封存失敗");
    expect(usageCalls()).toBe(1);
    expect(within(mobileStrip()).getByText("2 / 10")).toBeInTheDocument();
  });

  it("桌面：垃圾桶還原成功後，回到劇本庫「進行中劇本」已 +1；人在垃圾桶頁時不打摘要", async () => {
    stubDesktopViewport();
    const { usageCalls } = fakeBackend({ active: [baseRow], archived: [secondRow] });
    render(<App />);
    await settleStartup(usageCalls, desktopStrip, "1 / 10");

    window.location.hash = "#/trash";
    await userEvent.click(
      await screen.findByRole("button", { name: "還原 SPY 2028-05" }));
    await waitFor(() =>
      expect(screen.queryByRole("button", { name: "還原 SPY 2028-05" }))
        .not.toBeInTheDocument());
    expect(usageCalls()).toBe(1);

    window.location.hash = "";
    expect(await within(await mounted(desktopStrip)).findByText("2 / 10"))
      .toBeInTheDocument();
    expect(usageCalls()).toBe(2);
  });

  it("手機：手動重新整理成功後，最佳報酬更新", async () => {
    const { state, usageCalls } = fakeBackend({ active: [baseRow] });
    render(<App />);
    await settleStartup(usageCalls, mobileStrip, "150.0%");
    state.refreshBest = 2.2;

    await userEvent.click(screen.getByRole("button", { name: "重新整理" }));

    expect(await within(mobileStrip()).findByText("220.0%")).toBeInTheDocument();
  });

  it("手動重新整理全部失敗：摘要不重抓、最佳報酬不變", async () => {
    const { state, usageCalls } = fakeBackend({ active: [baseRow] });
    render(<App />);
    await settleStartup(usageCalls, mobileStrip, "150.0%");
    state.refreshFails = true;
    state.refreshBest = 9.9;   // 就算後端「本來會」算出新值，失敗的刷新也不能讓它出現

    await userEvent.click(screen.getByRole("button", { name: "重新整理" }));
    expect(await screen.findByText("0 成功／1 失敗")).toBeInTheDocument();

    expect(usageCalls()).toBe(1);
    expect(within(mobileStrip()).getByText("150.0%")).toBeInTheDocument();
  });

  it("手機：進詳細頁再返回劇本庫，不新增任何 usage-summary 請求", async () => {
    const { usageCalls } = fakeBackend({ active: [baseRow] });
    render(<App />);
    await settleStartup(usageCalls, mobileStrip, "1 / 10");

    // 「TLT」同時出現在卡片與 stats strip 的最佳報酬標的上，直接點卡片本身。
    await userEvent.click(
      document.querySelector<HTMLAnchorElement>(".compact-card-tap")!);
    await screen.findByRole("link", { name: "‹ 劇本庫" });
    window.location.hash = "";
    expect(await within(await mounted(mobileStrip)).findByText("1 / 10"))
      .toBeInTheDocument();

    expect(usageCalls()).toBe(1);
  });

  it("桌面：切換篩選不新增任何 usage-summary 請求", async () => {
    stubDesktopViewport();
    const { usageCalls } = fakeBackend({ active: [baseRow, secondRow] });
    render(<App />);
    await settleStartup(usageCalls, desktopStrip, "2 / 10");

    const direction = screen.getByRole("group", { name: "依方向篩選" });
    for (const button of within(direction).getAllByRole("button")) {
      await userEvent.click(button);
    }
    const status = screen.getByRole("group", { name: "依狀態篩選" });
    for (const button of within(status).getAllByRole("button")) {
      await userEvent.click(button);
    }

    expect(usageCalls()).toBe(1);
  });
});

describe("分析師頁（OS-05／#394；UX-01／#474 改名）：路由、導覽與存成劇本", () => {
  const consensus = consensusSample as unknown as Record<string, unknown>;
  const search = { ...(searchSample as unknown as Record<string, unknown>), remaining: [] };

  function opportunityBackend(role: "normal" | "superuser" | "superadmin") {
    const created = withReturns({
      ...(sampleRow as unknown as Record<string, unknown>),
      id: "opp-new", symbol: "AAA", target_price: 120, target_month: "2027-09",
      latest_analyzed_at: null, best_return: null,
    });
    const ok = (body: unknown) => ({ ok: true, status: 200, json: async () => body });
    const spy = vi.fn(withRefreshRunBridge(async (url: string, init?: RequestInit) => {
      if (url === "/api/auth/status") return ok({ role });
      if (url === "/api/opportunity/consensus") return ok(consensus);
      if (url === "/api/opportunity/search") return ok(search);
      // V3-05（#414）：新版機會頁讀排行榜、設定與我的關注。
      if (url.startsWith("/api/opportunity/leaderboard/")) return ok(leaderboardDetailSample);
      if (url.startsWith("/api/opportunity/leaderboard")) return ok(leaderboardSample);
      if (url.startsWith("/api/opportunity/watchlist")) {
        return ok({ items: [], limit: 30, source: leaderboardSample.source });
      }
      if (url === "/api/settings") {
        return ok({ market_data: { mode: "default", provider: null },
                    historical_iv: { mode: "default", provider: null },
                    opportunity_search: { strategies: ["single-leg", "vertical-spread"],
                                          sort: "return" } });
      }
      if (url === "/api/scenarios" && init?.method === "POST") return ok(created);
      if (url === "/api/opportunity/save-as-scenario" && init?.method === "POST") return ok(created);
      if (url === "/api/scenarios") return ok([]);
      if (url === "/api/scenarios/opp-new/refresh") return ok(created);
      if (url.startsWith("/api/scenarios/opp-new")) return ok({ ...created, latest_result: null });
      if (url === "/api/me/usage-summary") {
        return ok({ active_scenarios: 0, max_active_scenarios: 10, quota_exempt: true,
                    last_activity_at: null, best_return: null, best_return_symbol: null,
                    best_return_strategy: null, best_return_target_month: null });
      }
      return { ok: false, status: 404, json: async () => ({ detail: `not mocked: ${url}` }) };
    }));
    vi.stubGlobal("fetch", spy);
    return spy;
  }

  afterEach(() => {
    window.location.hash = "";
  });

  it("手機 SU：底部導覽多一格「分析師」且為目前頁；存成劇本只指名該列、" +
     "不自動刷新（#433），原地顯示「看劇本」連結", async () => {
    window.location.hash = "#/opportunity";
    const spy = opportunityBackend("superuser");
    render(<App />);

    expect(await screen.findByRole("heading", { name: "分析師" })).toBeInTheDocument();
    const nav = screen.getByRole("navigation", { name: "主要導覽" });
    const tab = await within(nav).findByRole("link", { name: /分析師/ });
    expect(tab).toHaveAttribute("href", "#/opportunity");
    expect(tab).toHaveAttribute("aria-current", "page");

    const board = await screen.findByRole("region", { name: "系統推薦：Call / Put" });
    // UX-02（#475）：手機收合卡片上沒有存成劇本；展開後在「最佳策略」區塊裡（桌面表格版面才在列上）。
    const aaa = within(board).getAllByRole("listitem").find((r) => r.getAttribute("data-symbol") === "AAA")!;
    expect(within(aaa).queryByRole("button", { name: /存成劇本$/ })).toBeNull();
    await userEvent.click(within(aaa).getByRole("button", { name: /展開 AAA/ }));
    await userEvent.click(within(within(aaa).getByRole("region", { name: "AAA 最佳 Call / Put 策略" }))
      .getByRole("button", { name: /存成劇本$/ }));

    // V3.1-T12（#433）：走專用端點，只指名哪一列（數字由後端從已發布結果原樣保存）；
    // 不走一般建立端點、存完**不**自動補齊（refresh-run 0 次）。
    const saveCall = () => spy.mock.calls.filter(
      ([u, init]) => u === "/api/opportunity/save-as-scenario" && init?.method === "POST");
    await waitFor(() => expect(saveCall()).toHaveLength(1));
    const best = (leaderboardSample as { picks: { boards: Record<string, {
      entries: { best: { symbol: string; family: string; candidate_key: string } | null }[] }> } })
      .picks.boards["single-leg"].entries[0].best!;
    // V3.3-B（#448）：連同使用者看到的那一份結果的版本識別一起送（展開明細回的 computed_at／strategy_snapshot_id）。
    const saved = JSON.parse(String(saveCall()[0][1]?.body));
    expect(saved).toMatchObject({
      symbol: best.symbol, family: best.family, candidate_key: best.candidate_key });
    expect(Object.keys(saved).sort()).toEqual(
      ["candidate_key", "computed_at", "consensus_snapshot_id", "family", "symbol"]);
    expect(spy.mock.calls.filter(([u, init]) => u === "/api/scenarios" && init?.method === "POST"))
      .toHaveLength(0);
    expect(await within(board).findByRole("link", { name: "看劇本" }))
      .toHaveAttribute("href", "#/s/opp-new");
    expect(spy.mock.calls.some(([u]) => String(u).startsWith("/api/scenarios/refresh-run")))
      .toBe(false);
  });

  it("手機 Normal：沒有「分析師」分頁；直接打網址導回首頁", async () => {
    window.location.hash = "#/opportunity";
    const spy = opportunityBackend("normal");
    render(<App />);

    await waitFor(() => expect(window.location.hash).toBe("#/"));
    const nav = await screen.findByRole("navigation", { name: "主要導覽" });
    expect(within(nav).queryByRole("link", { name: /分析師/ })).not.toBeInTheDocument();
    expect(spy.mock.calls.filter(([u]) => String(u).startsWith("/api/opportunity")))
      .toEqual([]);
  });

  it("桌面 SA：頂欄有「分析師」且為目前頁", async () => {
    stubDesktopViewport();
    window.location.hash = "#/opportunity";
    opportunityBackend("superadmin");
    render(<App />);
    expect(await screen.findByRole("heading", { name: "分析師" })).toBeInTheDocument();
    const top = screen.getByRole("navigation", { name: "主導覽" });
    const link = await within(top).findByRole("link", { name: "分析師" });
    expect(link).toHaveAttribute("href", "#/opportunity");
    expect(link).toHaveAttribute("aria-current", "page");
  });

  it("桌面 Normal：頂欄沒有分析師入口", async () => {
    stubDesktopViewport();
    opportunityBackend("normal");
    render(<App />);
    const top = await screen.findByRole("navigation", { name: "主導覽" });
    await screen.findByRole("button", { name: "重新整理" });
    expect(within(top).queryByRole("link", { name: /分析師/ })).not.toBeInTheDocument();
  });
});

/**
 * 維護票 #416（舊版選擇權自訂清單：取消登入與進頁自動刷新）。
 *
 * 「上游刷新」在前端的唯一出口是兩支端點：批次 `POST /api/scenarios/
 * refresh-run` 與單一 `/api/scenarios/{id}/refresh`——後端只有這兩支會
 * 重新抓報價、重跑引擎；`GET /api/scenarios`、`GET /api/scenarios/{id}`
 * 只讀已保存的資料。這裡逐一計數，證明 Owner 指定的只有兩種刷新來源。
 */
describe("#416：只有「首次新增」與「刷新全部」會刷新", () => {
  const saved = withReturns({
    ...(sampleRow as unknown as Record<string, unknown>),
    id: "s1", symbol: "TLT", target_price: 120, target_month: "2028-05",
    latest_analyzed_at: "2026-08-04T09:30:00+00:00", best_return: 1.5,
    target_anchor: "2028-05-19", days_to_anchor: 653, expired: false,
  });
  const second = withReturns({ ...saved, id: "s2", symbol: "SPY", best_return: 0.4 });
  const expired = withReturns({ ...saved, id: "s0", symbol: "IWM", expired: true, best_return: 0.1 });

  afterEach(() => { window.location.hash = ""; });

  function backend() {
    const rows: Record<string, unknown>[] = [saved, second, expired];
    const spy = vi.fn(async (url: string, init?: RequestInit) => {
      const ok = (json: unknown, status = 200) => ({ ok: true, status, json: async () => json });
      if (url === "/api/scenarios" && init?.method === "POST") {
        const created = withReturns({ ...saved, id: "s9", symbol: "QQQ", latest_analyzed_at: null,
                          best_return: null });
        rows.push(created);
        return ok(created, 201);
      }
      if (url === "/api/scenarios/refresh-run" && init?.method === "POST") {
        const ids = (JSON.parse(String(init.body)) as { scenario_ids: string[] }).scenario_ids;
        return ok({ results: ids.map((id) => ({ scenario_id: id, ok: true,
                                                row: rows.find((r) => r.id === id) })),
                    remaining: [] });
      }
      if (url.includes("/refresh")) return ok(saved);
      if (url === "/api/scenarios") return ok(rows);
      if (url.startsWith("/api/scenarios/")) return ok({ ...saved, latest_result: null });
      if (url === "/api/auth/status") return ok({ role: "normal" });
      return ok({});
    });
    vi.stubGlobal("fetch", spy);
    const upstream = () => spy.mock.calls.filter(([u, i]) =>
      (u === "/api/scenarios/refresh-run" && (i as RequestInit)?.method === "POST")
      || String(u).includes("/refresh?") || String(u).endsWith("/refresh"));
    const runBodies = () => upstream()
      .filter(([u]) => u === "/api/scenarios/refresh-run")
      .map(([, i]) => JSON.parse(String((i as RequestInit).body)) as
        { scenario_ids: string[]; manual: boolean; auto_fill: boolean });
    return { spy, upstream, runBodies };
  }

  async function settled() {
    const button = await screen.findByRole("button", { name: "重新整理" });
    await waitFor(() => expect(button).toBeEnabled());
    await screen.findByText("150.0%");   // 已保存的結果照常顯示
    return button;
  }

  it("開站、重新整理（重新掛載）、離開再返回、切換頁籤、登入：上游刷新 0 次，" +
     "已保存的結果照常顯示", async () => {
    const { upstream } = backend();
    const first = render(<App />);
    await settled();
    expect(screen.getByText("40.0%")).toBeInTheDocument();
    expect(upstream()).toHaveLength(0);

    // 重新整理瀏覽器＝整個 App 重新掛載。
    first.unmount();
    render(<App />);
    await settled();
    expect(upstream()).toHaveLength(0);

    // 離開再返回：設定頁、詳細頁，再回劇本庫。
    window.location.hash = "#/settings";
    await screen.findByRole("link", { name: "‹ 劇本庫" });
    window.location.hash = "#/s/s1";
    await screen.findByRole("link", { name: "‹ 劇本庫" });
    window.location.hash = "";
    await settled();
    expect(upstream()).toHaveLength(0);

    // 切換頁籤：分頁隱藏又顯示、視窗失焦又聚焦。
    act(() => {
      document.dispatchEvent(new Event("visibilitychange"));
      window.dispatchEvent(new Event("blur"));
      window.dispatchEvent(new Event("focus"));
      window.dispatchEvent(new Event("pageshow"));
    });
    // 登入（升級成 Super User）：角色廣播給常駐元件，但不觸發刷新。
    act(() => setAuthStatusCache({ role: "superuser" }));
    await settled();
    expect(upstream()).toHaveLength(0);
  });

  it("首次新增：只刷新新的那一筆一次，不順便刷新整份舊清單", async () => {
    const { upstream, runBodies } = backend();
    render(<App />);
    await settled();

    await openCreateForm();
    await userEvent.type(screen.getByLabelText("標的代號"), "qqq");
    await userEvent.type(screen.getByLabelText("目標價位"), "700");
    await pickMonth(2028, 5);
    await userEvent.click(screen.getByRole("checkbox", { name: "Call / Put" }));
    await userEvent.click(screen.getByRole("button", { name: "建立" }));

    await waitFor(() => expect(upstream()).toHaveLength(1));
    // V3.1-T0（#430）：建立後的補齊帶 `auto_fill`——後端對已有結果的劇本 no-op。
    expect(runBodies()).toEqual([{ scenario_ids: ["s9"], manual: false, auto_fill: true }]);
    // 舊資料完整保留。
    expect(screen.getByText("150.0%")).toBeInTheDocument();
    expect(screen.getByText("40.0%")).toBeInTheDocument();
  });

  it("刷新全部遇到今日 CPU 預算用完：停止續跑、顯示恢復時間、待辦保留，不無限重試" +
     "（V3.1-T0／#430）", async () => {
    const { spy, upstream } = backend();
    const base = spy.getMockImplementation()!;
    spy.mockImplementation(async (url: string, init?: RequestInit) => {
      if (url === "/api/scenarios/refresh-run" && init?.method === "POST") {
        return { ok: true, status: 200, json: async () => ({
          results: [], remaining: ["s1", "s2"], stopped_reason: "daily_cpu_budget",
          budget: { reason: "daily_cpu_budget", used: 300.4, budget: 300,
                    over_budget: 0.4, budget_day: "2026-09-28",
                    resume_at: "2026-09-29T04:00:00Z" } }) };
      }
      return base(url, init);
    });
    render(<App />);
    const button = await settled();

    await userEvent.click(button);

    await screen.findByText(/今日程式測得 CPU 已用 300\.4／300 秒，已停止/);
    expect(screen.getByText(/待辦都保留，屆時請手動繼續/)).toBeInTheDocument();
    expect(upstream()).toHaveLength(1);              // 只打了一次，沒有續跑迴圈
    await new Promise((r) => setTimeout(r, 50));
    expect(upstream()).toHaveLength(1);
    expect(screen.getByText("150.0%")).toBeInTheDocument();   // 已保存的結果沒有遺失
    await waitFor(() => expect(button).toBeEnabled());        // 卡片解除「更新中」
  });

  it("刷新全部遇到報價來源限流：停止續跑、不逐檔重試轟炸，待辦與已存結果都保留" +
     "（V3.1-T6／#426）", async () => {
    const { spy, upstream } = backend();
    const base = spy.getMockImplementation()!;
    spy.mockImplementation(async (url: string, init?: RequestInit) => {
      if (url === "/api/scenarios/refresh-run" && init?.method === "POST") {
        return { ok: true, status: 200, json: async () => ({
          results: [], remaining: ["s1", "s2"], stopped_reason: "rate_limited",
          message: "報價來源目前限流，已暫停；稍後可再按「刷新全部」繼續，已完成的結果都保留。" }) };
      }
      return base(url, init);
    });
    render(<App />);
    const button = await settled();

    await userEvent.click(button);

    await screen.findByText(/報價來源目前限流，已暫停/);
    expect(upstream()).toHaveLength(1);              // 只打了一次，沒有續跑迴圈
    await new Promise((r) => setTimeout(r, 50));
    expect(upstream()).toHaveLength(1);
    expect(screen.getByText("150.0%")).toBeInTheDocument();   // 已保存的結果沒有遺失
    await waitFor(() => expect(button).toBeEnabled());        // 卡片解除「更新中」
  });

  it("手動「刷新全部」：照常整批刷新全部未過期劇本，算真人操作", async () => {
    const { upstream, runBodies } = backend();
    render(<App />);
    const button = await settled();
    expect(upstream()).toHaveLength(0);

    await userEvent.click(button);

    await waitFor(() => expect(runBodies()).toEqual(
      [{ scenario_ids: ["s1", "s2"], manual: true, auto_fill: false }]));
    expect(upstream()).toHaveLength(1);
  });
});
