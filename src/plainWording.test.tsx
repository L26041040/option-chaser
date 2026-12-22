/**
 * V2-03（#405）：介面白話化的守門——#405 的新舊名稱對照表是唯一依據。
 *
 * 把五個區域（搜尋、設定、共識詳細、資料狀態、結果表）實際渲染出來，
 * 打開共識詳細（符合條件、不符合條件、資料不足各一檔）與結果列明細，
 * 再掃整頁的文字與 aria-label／data-label：舊名稱一個都不能出現，新名稱
 * 都要出現。後端給的文字（不符合原因、排序選項）走 `contracts/` 樣本，
 * 與後端同一份，所以後端那邊的用語也一起鎖住。
 */
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import boardSample from "../contracts/opportunity_leaderboard_sample.json";
import boardDetailSample from "../contracts/opportunity_leaderboard_detail_sample.json";
import OpportunityPage from "./OpportunityPage";
import OpportunitySearchSettings from "./OpportunitySearchSettings";
import type { OpportunitySearchSettings as Opp, SettingsView } from "./api";

/** #405 對照表的「舊」欄（加上它們在畫面上的變體）。 */
const OLD_NAMES: Array<[string, RegExp]> = [
  ["搜尋母體／母體", /母體/],
  ["百分位", /百分位/],
  ["分歧度（單獨、分歧度 D、每月分歧度、分歧度門檻）", /分歧度(?!歷史排序)/],
  ["D 符號", /(^|[^A-Za-z])D [\d—]/],
  ["有效分析師", /有效分析師/],
  ["入選／入選股／未入選", /入選/],
  ["共識不夠", /共識不夠/],
  ["沒通過門檻", /沒通過門檻/],
  ["目標價情境報酬", /目標價情境報酬/],
  ["淨成本", /淨成本/],
  ["資料日（→ 資料日期）", /資料日(?!期)/],
];

/** 畫面上看得到或讀得到的文字：文字節點＋無障礙名稱＋手機卡片欄名。 */
function visibleText(root: HTMLElement): string {
  const attrs = [...root.querySelectorAll("[aria-label], [data-label], [title], [placeholder]")]
    .flatMap((el) => ["aria-label", "data-label", "title", "placeholder"]
      .map((a) => el.getAttribute(a) ?? ""));
  const options = [...root.querySelectorAll("option")].map((o) => o.textContent ?? "");
  return [root.textContent ?? "", ...attrs, ...options].join("\n");
}

function expectNoOldNames(text: string) {
  const hits = OLD_NAMES.filter(([, re]) => re.test(text))
    .map(([name, re]) => `${name}：…${text.match(re)?.input?.slice(
      Math.max(0, (text.match(re)?.index ?? 0) - 20), (text.match(re)?.index ?? 0) + 20)}…`);
  expect(hits).toEqual([]);
}

function res(status: number, body: unknown): Response {
  return { ok: status < 400, status, headers: new Headers(),
           json: async () => body } as Response;
}

/** V3-05（#414）：機會頁的排行榜、設定、我的關注。 */
function mockPage() {
  vi.stubGlobal("fetch", vi.fn(async (url: string) => {
    const u = String(url);
    if (u.startsWith("/api/auth/status")) return res(200, { role: "superuser" });
    if (u.startsWith("/api/settings")) {
      return res(200, { market_data: { mode: "default", provider: null },
                        historical_iv: { mode: "default", provider: null },
                        opportunity_search: { strategies: ["single-leg", "vertical-spread"],
                                              sort: "return" } });
    }
    if (u.startsWith("/api/opportunity/leaderboard/")) {
      // 後端回的是被請求的那一類（連同它自己的候選列）。
      const family = new URL(u, "http://x").searchParams.get("family")!;
      const block = (boardDetailSample.by_family as Record<string, object>)[family];
      return res(200, { ...boardDetailSample, ...block, family });
    }
    if (u.startsWith("/api/opportunity/leaderboard")) return res(200, boardSample);
    if (u.startsWith("/api/opportunity/watchlist")) {
      return res(200, { items: [], limit: 30, source: boardSample.source });
    }
    return res(404, { detail: "not mocked" });
  }));
}

beforeEach(() => {
  window.location.hash = "#/opportunity";
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  window.location.hash = "";
});

describe("機會頁（V3-05／#414）：只用定稿名稱", () => {
  it("排行榜與展開明細沒有任何舊名稱，新名稱都在", async () => {
    mockPage();
    const user = userEvent.setup();
    const { container } = render(<OpportunityPage onSaveAsScenario={vi.fn()} />);
    const board = await screen.findByRole("region", { name: "系統推薦：Call / Put" });
    await user.click(within(board).getByRole("button", { name: /展開 AAA/ }));
    const detail = await within(board).findByRole("region", { name: "AAA 展開明細" });
    // 資料品質與其他策略預設收合：把兩個收合區都打開，確認裡面也沒有舊名稱。
    await user.click(within(detail).getByRole("button", { name: /其他合格策略/ }));
    await user.click(within(detail).getByRole("button", { name: /資料品質與詳細時間/ }));

    const text = visibleText(container);
    expectNoOldNames(text);
    for (const name of ["我的關注", "系統推薦", "達標報酬", "條件收益率", "每口成本", "分歧率",
                        "PR", "個別券商目標價", "共識趨勢", "最佳策略"]) {
      expect(text).toContain(name);
    }
    // 名詞說明（使用者按了才展開）：名稱用定稿名稱；內文是 metricHelp.ts 既有的計算口徑說明
    //（「原百分位」是在解釋 PR 怎麼算，不屬於畫面標籤，所以不套舊名稱掃描）。
    await user.click(screen.getByRole("button", { name: "名詞說明" }));
    const glossary = screen.getByRole("note", { name: "名詞說明" });
    for (const name of ["歷史共識排名（PR）", "分析師分歧率", "有效券商數", "目標漲跌幅",
                        "股價達標時的策略報酬"]) {
      expect(glossary).toHaveTextContent(name);
    }
    expect(text).not.toContain("搜尋選擇權");
  });
});

const DEFAULTS: Opp = {
  universe_id: "sample-large-cap", custom_symbols: [], percentile_max: 20,
  dispersion_max: 10, strategies: ["single-leg", "vertical-spread"],
  sort: "return",
};

const SETTINGS: SettingsView = {
  supported_providers: [],
  market_data: { mode: "default", provider: null, default_label: "Cboe" },
  historical_iv: { mode: "default", provider: null, default_label: "無" },
  credentials: {},
  market_data_effective: { source: "Cboe", fallback: false, reason: null },
  historical_iv_enabled: false,
  opportunity_search: DEFAULTS,
  opportunity_search_options: {
    universes: [{ id: "custom", label: "自訂清單", provisional: false, symbol_count: null }],
    strategies: ["single-leg", "vertical-spread"],
    sorts: [{ id: "return", label: "股價達標時的策略報酬（高→低）" }],
    custom_symbols_max: 50,
    defaults: DEFAULTS,
  },
  updated_at: null,
};

describe("掃描設定面板：只用 #405 定稿名稱（UX-02／#475 起在分析師頁）", () => {
  it("沒有任何舊名稱，新名稱都在", () => {
    const { container } = render(
      <OpportunitySearchSettings view={SETTINGS} open onSaved={() => {}} />);
    const text = visibleText(container);
    expectNoOldNames(text);
    for (const name of ["掃描股票範圍", "歷史共識排名門檻", "PR ≥", "分析師分歧率上限（%）"]) {
      expect(text, name).toContain(name);
    }
  });
});
