/**
 * V2-04（#406）：易誤會指標旁的 ⓘ 有掛上，而且打開後的說明卡文字來自
 * `metricHelp.ts`（不是各畫面自己寫一份）。
 */
import { fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import boardSample from "../contracts/opportunity_leaderboard_sample.json";
import boardDetailSample from "../contracts/opportunity_leaderboard_detail_sample.json";
import { METRIC_HELP, metricHelpLabel, type MetricHelpKey } from "./metricHelp";
import OpportunityPage from "./OpportunityPage";
import OpportunitySearchSettings from "./OpportunitySearchSettings";
import type { OpportunitySearchSettings as Opp, SettingsView } from "./api";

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
    if (u.startsWith("/api/opportunity/leaderboard/")) return res(200, boardDetailSample);
    if (u.startsWith("/api/opportunity/leaderboard")) return res(200, boardSample);
    if (u.startsWith("/api/opportunity/watchlist")) {
      return res(200, { items: [], limit: 30, source: boardSample.source });
    }
    return res(404, { detail: "not mocked" });
  }));
}

/** 打開 scope 裡名為「X說明」的 ⓘ，回傳它的說明卡。 */
function openHelp(scope: HTMLElement, key: MetricHelpKey): HTMLElement {
  const button = within(scope).getByRole("button", { name: metricHelpLabel(key) });
  fireEvent.click(button, { detail: 0 });
  const id = button.getAttribute("aria-describedby");
  expect(id, key).toBeTruthy();
  return document.getElementById(id!)!;
}

function expectHelp(scope: HTMLElement, key: MetricHelpKey) {
  const tip = openHelp(scope, key);
  expect(tip).toHaveAttribute("role", "tooltip");
  expect(tip).toHaveTextContent(METRIC_HELP[key].basis);
  fireEvent.keyDown(document, { key: "Escape" });
  expect(document.getElementById(tip.id)).toBeNull();
}

beforeEach(() => {
  window.location.hash = "#/opportunity";
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  window.location.hash = "";
});

describe("機會頁的 ⓘ（V3-05／#414；V3.2 #444 收進控制列的「名詞說明」）", () => {
  it("名詞說明：列上與展開用到的指標各有定義、方向、計算口徑，文字取自 metricHelp.ts（唯一來源）", async () => {
    mockPage();
    const user = userEvent.setup();
    render(<OpportunityPage onSaveAsScenario={vi.fn()} />);
    await screen.findByRole("region", { name: /^系統推薦：/ });
    const button = screen.getByRole("button", { name: "名詞說明" });
    expect(button).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByRole("note", { name: "名詞說明" })).not.toBeInTheDocument();
    await user.click(button);
    expect(button).toHaveAttribute("aria-expanded", "true");
    const note = screen.getByRole("note", { name: "名詞說明" });
    for (const key of ["targetUpside", "dispersionRate", "dispersionRank", "validBrokerCount",
                       "scenarioReturn"] as const) {
      const entry = note.querySelector(`[data-metric="${key}"]`) as HTMLElement;
      expect(entry, key).not.toBeNull();
      expect(entry).toHaveTextContent(METRIC_HELP[key].name);
      expect(entry).toHaveTextContent(METRIC_HELP[key].definition);
      expect(entry).toHaveTextContent(METRIC_HELP[key].direction);
      expect(entry).toHaveTextContent(METRIC_HELP[key].basis);
    }
    // PR 的白話說明一定寫出比較對象。
    expect(note).toHaveTextContent("PR90＝目前共識集中程度約位於自身有效歷史月份的前 10%（比約 90% 的有效月份更集中）");
    // 再按一次收起。
    await user.click(button);
    expect(screen.queryByRole("note", { name: "名詞說明" })).not.toBeInTheDocument();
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

describe("掃描設定面板的 ⓘ（UX-02／#475 起在分析師頁；原設定頁區塊）", () => {
  it("兩道門檻與掃描股票範圍都有說明；輸入框與選項群組的名稱不含圖示名稱", () => {
    const { container } = render(
      <OpportunitySearchSettings view={SETTINGS} open onSaved={() => {}} family="vertical-spread"
        families={["single-leg", "vertical-spread"]} onFamily={() => {}} sort="return" onSort={() => {}} />);
    expectHelp(container, "dispersionRank");
    expectHelp(container, "dispersionRate");
    expectHelp(container, "scanUniverse");
    expect(screen.getByRole("spinbutton", { name: "歷史共識排名門檻：PR ≥" }))
      .toBeInTheDocument();
    expect(screen.getByRole("group", { name: "掃描股票範圍" })).toBeInTheDocument();
  });
});
