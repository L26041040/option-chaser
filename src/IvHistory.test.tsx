/**
 * Historical IV 卡片模組（#114）與它的閘門（#126）。呈現規則見 #133
 * （需求方 2026-08-12 二次修正：不因 coverage／樣本數隱藏 percentile）。
 *
 * HIVT-04／05（#155／#156）之後，這個檔案只覆蓋：閘門、Normalized Skew
 * 頭條（唯一還留在 `IvHistory.tsx` 裡的 (tenor,delta) 家族顯示）、固定
 * 版位／skeleton、就地展開的診斷詳情、整體 facts-only 守門。逐腿
 * exact-contract 卡片（買腿／賣腿 Historical IV Trend）的專屬測試搬到
 * `IvTrend.test.tsx`——兩個家族現在是兩個檔案，測試邊界跟著元件邊界走。
 *
 * 紅線都在這裡守：鎖著時**零 DOM、零 IV 請求**；backfill 狀態
 * （quota／vendor）只是附加說明、**不隱藏**已經算出來的 percentile／
 * Δ4w；只有 count＝0（完全沒有可比較觀測）才不給 percentile；文案**只
 * 陳述事實**，出現任何評價或預測字眼就紅燈。
 */
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import IvHistory, { PAD_LEFT, PAD_RIGHT } from "./IvHistory";
import type { Candidate, ContractIdentity, DiagnosticEvent, IvFieldMetric,
             IvHistoryView, LegHistoricalIv, Leg, NormalizedSkewPoint } from "./api";
import type { Role } from "./superuser";

/** 單腿候選的身份鍵——`ivView()` 與 `longCallCandidate()` 共用，兩者
 *  對得上，`dataKey === key` 這條判斷式才會成立。 */
const KEY = "long-call|118|2026-09-18";
/** 兩腿候選的身份鍵——只服務 `verticalCandidate()`（退場驗證用）。 */
const VERTICAL_KEY = "bull-call-spread|118C|125C|2026-09-18";

function leg(overrides: Partial<Leg> = {}): Leg {
  return { strike: 118, option_type: "call", expiry: "2026-09-18",
          ask: 5, bid: 4.8, iv: 0.24, volume: 100, open_interest: 500,
          side: "buy", quantity: 1,
          ...overrides };
}

/** 兩腿候選（Vertical Spread）——2026-09-09 Owner 裁示後，這塊功能對它
 *  整塊退場，因此這個 fixture 只剩「證明它真的不出現、也不發請求」這
 *  一個用途。 */
function verticalCandidate(): Candidate {
  return { candidate_key: VERTICAL_KEY, legs: [leg(), leg({ strike: 125 })] } as
    unknown as Candidate;
}

function longCallCandidate(): Candidate {
  return { candidate_key: KEY, legs: [leg()] } as unknown as Candidate;
}

/** 另一個單腿候選——`dataKey` 隔離測試需要兩個**不同身份鍵**的候選才
 *  測得出「切換候選時不誤用上一個候選的資料」。 */
function longPutCandidate(): Candidate {
  return { candidate_key: "long-put|110|2026-09-18",
          legs: [leg({ strike: 110, option_type: "put" })] } as
    unknown as Candidate;
}

/** T16（#232，Initial V2）：三腿候選（Butterfly）——這塊功能結構上只
 *  認得單腿與兩腿，見 `IvHistory.tsx` 的 `supportsIvHistory` 註解。 */
function butterflyCandidate(): Candidate {
  return {
    candidate_key: "call-fly|100|106|115|2026-10-16",
    legs: [leg({ strike: 100 }),
          leg({ strike: 106, side: "sell", quantity: 2 }),
          leg({ strike: 115 })],
  } as unknown as Candidate;
}

function contract(overrides: Partial<ContractIdentity> = {}): ContractIdentity {
  return { underlying: "XYZ", expiration: "2026-09-18", strike: 118,
          option_type: "call", contract_symbol: "XYZ260918C00118000",
          ...overrides };
}

function statSeries(n: number, f: (i: number) => number | null) {
  return Array.from({ length: n }, (_, i) => ({
    date: `2026-01-${String((i % 28) + 1).padStart(2, "0")}`,
    value: f(i),
  }));
}

function legHistoricalIv(overrides: Partial<LegHistoricalIv> = {}): LegHistoricalIv {
  const points = Array.from({ length: 250 }, (_, i) => ({
    date: `2026-01-${String((i % 28) + 1).padStart(2, "0")}`,
    iv: 0.20 + (i % 20) * 0.001,
    low_confidence: false,
  }));
  return {
    contract: contract(),
    points,
    moving_average: statSeries(250, () => 0.21),
    bollinger_upper: statSeries(250, () => 0.25),
    bollinger_lower: statSeries(250, () => 0.17),
    current_percentile: 0.5,
    current_zscore: 0.3,
    delta_4w: 0.01,
    observation_count: 250,
    history_span_days: 365,
    lookback_days_config: 30,
    status: "ok",
    note: null,
    ...overrides,
  };
}

function normalizedSkewSeries(
  n: number, f: (i: number) => number | null,
): NormalizedSkewPoint[] {
  return Array.from({ length: n }, (_, i) => ({
    date: `2026-01-${String((i % 28) + 1).padStart(2, "0")}`,
    normalized_skew: f(i),
  }));
}

/** count＝0、完全沒有可比較觀測時的樣子。 */
function emptyMetrics(): { normalized_skew: IvFieldMetric } {
  return { normalized_skew: { value: null, percentile: null, count: 0,
                             trend_4w: null, trend_base_count: 0 } };
}

function metric(over: Partial<IvFieldMetric> = {}): IvFieldMetric {
  return { value: 0.20, percentile: 0.5, count: 45,
          trend_4w: null, trend_base_count: 0, ...over };
}

function ivView(over: Partial<IvHistoryView> = {}): IvHistoryView {
  const points = normalizedSkewSeries(250, (i) => 0.08 + i * 0.0001);
  const last = points[points.length - 1];
  return {
    candidate_key: KEY,
    status: "ok" as const,
    normalized_skew_points: points,
    metrics: {
      normalized_skew: metric({ value: last.normalized_skew, percentile: 0.62,
                               trend_4w: 0.06 }),
    },
    observations: points.length,
    note: null,
    diagnostics: { correlation_id: "cid-test", events: [] },
    legs: { buy: legHistoricalIv() },
    backfill_pending: false,
    ...over,
  };
}

/** 單腳候選對應的回應形狀——`legs.sell` 整個不存在，不是 `null`。
 *  2026-09-09 Owner 裁示（Vertical 整塊退場）後，`ivView()` 自己已經是
 *  單腿形狀，這裡只多換一個對得上 `longCallCandidate()` 的身份鍵。 */
function singleLegIvView(over: Partial<IvHistoryView> = {}): IvHistoryView {
  return ivView({ metrics: emptyMetrics(), ...over });
}

/** SIG-01（#172）`spread_gap` 區塊——後端契約本輪未動，兩腿候選的回應
 *  仍然帶著它；2026-09-09 Owner 裁示後前端不再有任何消費端，這份
 *  fixture 只剩下「就算回應帶了它，畫面上也不該冒出 Spread IV Gap」
 *  這個負向斷言用得到。 */
function spreadGapFixture(over: Partial<NonNullable<IvHistoryView["spread_gap"]>> = {}) {
  const points = Array.from({ length: 20 }, (_, i) => ({
    date: `2026-01-${String(i + 1).padStart(2, "0")}`, gap: 0.05 + i * 0.001,
  }));
  return {
    points, moving_average: [], bollinger_upper: [], bollinger_lower: [],
    current_percentile: 0.6, delta_4w: 0.02, delta_4w_ratio: 0.4,
    delta_4w_status: "ok" as const, observation_count: 20,
    shared_history_span_days: 19,
    ...over,
  };
}

function diagEvent(over: Partial<DiagnosticEvent> = {}): DiagnosticEvent {
  const severity = over.severity ?? "warning";
  return {
    event_id: "evt-1", correlation_id: "cid-test", ts: "2026-08-15T00:00:00+00:00",
    subsystem: "historical_iv", stage: "payload_parse", severity,
    // PC-03（#201）：省略時鏡射 `severity`（跟 `emit()` 同一套預設
    // 規則）——`diagEvent({ severity: "info" })` 這種既有呼叫因此自動
    // 得到 `user_facing: false`，跟舊版 severity-based 過濾器的行為
    // 一致，不必逐一改既有呼叫端。
    user_facing: severity === "warning" || severity === "error",
    message: "raw_rows > 0 but parsed rows are 0",
    context: { raw_rows: 5, parsed_call_rows: 0 },
    ...over,
  };
}

/** 記錄每一個被打到的 URL，讓「鎖著時零 IV 請求」變成可斷言的事實。
 *
 * `role`（AUTH-06／#313）：預設 `"superuser"`——這個檔案絕大多數測試
 * 關心的是既有 `enabled`／`supportsIvHistory` 兩道閘門本身，不是軸二
 * 角色守門（那批新測試獨立在檔案末尾專屬的 describe block）。 */
function mockApi({ enabled, iv, role = "superuser" }:
    { enabled: boolean; iv?: IvHistoryView; role?: Role }) {
  const urls: string[] = [];
  const spy = vi.fn(async (url: string) => {
    urls.push(url);
    if (url.startsWith("/api/auth/status")) {
      return { ok: true, status: 200, json: async () => ({ role }) } as Response;
    }
    if (url.startsWith("/api/settings")) {
      return { ok: true, status: 200,
               json: async () => ({ historical_iv_enabled: enabled }) } as Response;
    }
    return { ok: true, status: 200,
             json: async () => iv ?? ivView() } as Response;
  });
  vi.stubGlobal("fetch", spy);
  return urls;
}

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const ivCalls = (urls: string[]) => urls.filter((u) => u.includes("iv-history"));

/** 「卡片內容已經到位」的哨兵——逐腿卡片的百分位（`legHistoricalIv()`
 *  預設 `current_percentile: 0.5`）。2026-09-09 Owner 裁示前這裡用的是
 *  Normalized Skew 頭條，那塊已整塊退場，改用這塊卡片現在真正的主體。 */
const LEG_LOADED = /第 50 百分位/;

/**
 * Firstrade 風格整張圖 scrubber 測試工具（需求方 2026-08-22 反饋，
 * `./ivHistoryChart` 的 `nearestIndexForClientX`）：jsdom 沒有真正的
 * layout，`getBoundingClientRect()` 預設回全零——這裡假裝渲染寬度跟
 * viewBox 寬度一樣（1:1），`clientX` 因此可以直接對應 viewBox 內部
 * 座標，不必另外換算縮放比例。也沒有原生 `PointerEvent` 建構子
 * （`'PointerEvent' in window` 是 false），改用 `MouseEvent` 但把
 * `type` 指定成 `pointermove`／`pointerdown`——React 的合成事件系統
 * 依事件名稱字串分派，不要求真的是 `PointerEvent` 的實例，`clientX`
 * 照樣讀得到。 */
function stubChartWidth(svg: Element, width = 300) {
  vi.spyOn(svg, "getBoundingClientRect").mockReturnValue({
    left: 0, width, top: 0, height: 0, right: width, bottom: 0, x: 0, y: 0,
    toJSON() { return {}; },
  } as DOMRect);
}

function clientXForPoint(index: number, count: number, width = 300) {
  const plotWidth = width - PAD_LEFT - PAD_RIGHT;
  const frac = count <= 1 ? 0.5 : index / (count - 1);
  return PAD_LEFT + frac * plotWidth;
}

function firePointerEvent(svg: Element, type: string, clientX: number) {
  // 用 `MouseEvent` 建構子但指定 `type` 為 pointer 事件名稱——上面說明
  // 過原生 `PointerEvent` 建構子在這個 jsdom 版本不存在，`fireEvent.
  // pointerMove(el, {clientX})` 這種便利寫法會悄悄退回成不帶 `clientX`
  // 的陽春 `Event`，讓 handler 讀不到座標。
  fireEvent(svg, new MouseEvent(type, { clientX, bubbles: true }));
}

function firePointerMove(svg: Element, clientX: number) {
  firePointerEvent(svg, "pointermove", clientX);
}

describe("閘門（#126）", () => {
  it("未解鎖時不輸出任何 DOM 節點", async () => {
    mockApi({ enabled: false });
    const { container } = render(
      <IvHistory scenarioId="s1" candidate={longCallCandidate()} />);
    await waitFor(() => expect(container).toBeEmptyDOMElement());
  });

  it("未解鎖時一個 IV 請求都不發", async () => {
    const urls = mockApi({ enabled: false });
    render(<IvHistory scenarioId="s1" candidate={longCallCandidate()} />);
    await waitFor(() => expect(urls.some((u) => u.includes("/api/settings")))
      .toBe(true));
    expect(ivCalls(urls)).toEqual([]);
  });

  it("設定讀不到時當成鎖著，不對 vendor 試手氣", async () => {
    const urls: string[] = [];
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      urls.push(url);
      return { ok: false, status: 500,
               json: async () => ({ detail: "掛了" }) } as Response;
    }));
    const { container } = render(
      <IvHistory scenarioId="s1" candidate={longCallCandidate()} />);
    await waitFor(() => expect(container).toBeEmptyDOMElement());
    expect(ivCalls(urls)).toEqual([]);
  });

  it("解鎖後才發 IV 請求，且帶著候選的身份鍵", async () => {
    const urls = mockApi({ enabled: true });
    render(<IvHistory scenarioId="s1" candidate={longCallCandidate()} />);
    await waitFor(() => expect(ivCalls(urls)).toHaveLength(1));
    expect(ivCalls(urls)[0]).toContain(encodeURIComponent(KEY));
  });

  it("沒有候選時不發請求也不渲染", async () => {
    const urls = mockApi({ enabled: true });
    const { container } = render(<IvHistory scenarioId="s1" candidate={null} />);
    await waitFor(() => expect(container).toBeEmptyDOMElement());
    expect(ivCalls(urls)).toEqual([]);
  });

  it("T03（#187）：兩張卡片同時掛載，settings 只真的問一次", async () => {
    const urls = mockApi({ enabled: true });
    render(<IvHistory scenarioId="s1" candidate={longCallCandidate()} />);
    render(<IvHistory scenarioId="s2" candidate={longCallCandidate()} />);
    await waitFor(() => expect(ivCalls(urls)).toHaveLength(2));

    const settingsCalls = urls.filter((u) => u.startsWith("/api/settings"));
    expect(settingsCalls).toHaveLength(1);
  });
});

describe("第三道閘門：角色（AUTH-06／#313）——疊加在 #126 既有兩道之上", () => {
  it("Normal User 即使 historical_iv_enabled 為真，也不輸出任何 DOM 節點", async () => {
    const urls = mockApi({ enabled: true, role: "normal" });
    const { container } = render(
      <IvHistory scenarioId="s1" candidate={longCallCandidate()} />);
    await waitFor(() => expect(urls.some((u) => u.startsWith("/api/auth/status")))
      .toBe(true));
    expect(container).toBeEmptyDOMElement();
  });

  it("Normal User 一個 IV 請求都不發", async () => {
    const urls = mockApi({ enabled: true, role: "normal" });
    render(<IvHistory scenarioId="s1" candidate={longCallCandidate()} />);
    await waitFor(() => expect(urls.some((u) => u.startsWith("/api/auth/status")))
      .toBe(true));
    expect(ivCalls(urls)).toEqual([]);
  });

  it("Super User 角色可以看到卡片並發出 IV 請求", async () => {
    const urls = mockApi({ enabled: true, role: "superuser" });
    render(<IvHistory scenarioId="s1" candidate={longCallCandidate()} />);
    await waitFor(() => expect(ivCalls(urls)).toHaveLength(1));
  });

  it("Super Admin 角色（完整超集合）同樣可以看到卡片並發出 IV 請求", async () => {
    const urls = mockApi({ enabled: true, role: "superadmin" });
    render(<IvHistory scenarioId="s1" candidate={longCallCandidate()} />);
    await waitFor(() => expect(ivCalls(urls)).toHaveLength(1));
  });

  it("角色查詢失敗時當成鎖著，不對 vendor 試手氣——跟 enabled 讀不到同一種保守預設", async () => {
    const urls: string[] = [];
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      urls.push(url);
      if (url.startsWith("/api/auth/status")) {
        return { ok: false, status: 500,
                 json: async () => ({ detail: "掛了" }) } as Response;
      }
      return { ok: true, status: 200,
               json: async () => ({ historical_iv_enabled: true }) } as Response;
    }));
    const { container } = render(
      <IvHistory scenarioId="s1" candidate={longCallCandidate()} />);
    await waitFor(() => expect(container).toBeEmptyDOMElement());
    expect(ivCalls(urls)).toEqual([]);
  });

  it("兩張卡片同時掛載，auth status 只真的問一次——跟 settings 同一套快取模式", async () => {
    const urls = mockApi({ enabled: true, role: "superuser" });
    render(<IvHistory scenarioId="s1" candidate={longCallCandidate()} />);
    render(<IvHistory scenarioId="s2" candidate={longCallCandidate()} />);
    await waitFor(() => expect(ivCalls(urls)).toHaveLength(2));

    const authCalls = urls.filter((u) => u.startsWith("/api/auth/status"));
    expect(authCalls).toHaveLength(1);
  });
});

describe("第二個閘門：只服務單腿候選（Butterfly＝T16／#232 結構上不支援；" +
        "Vertical Spread＝2026-09-09 Owner 裁示整塊退場）", () => {
  it("即使已解鎖，三腿候選也不輸出任何 DOM 節點", async () => {
    const urls = mockApi({ enabled: true });
    const { container } = render(
      <IvHistory scenarioId="s1" candidate={butterflyCandidate()} />);
    await waitFor(() => expect(urls.some((u) => u.startsWith("/api/settings")))
      .toBe(true));
    expect(container).toBeEmptyDOMElement();
  });

  it("即使已解鎖，三腿候選也一個 IV 請求都不發——settings 仍照常查一次" +
     "（不受候選腿數影響），但不會有任何 iv-history 呼叫", async () => {
    const urls = mockApi({ enabled: true });
    render(<IvHistory scenarioId="s1" candidate={butterflyCandidate()} />);
    await waitFor(() => expect(urls.some((u) => u.startsWith("/api/settings")))
      .toBe(true));
    expect(ivCalls(urls)).toEqual([]);
  });

  it("兩腿候選（Vertical Spread）也不輸出任何 DOM 節點——Owner 裁示整塊" +
     "退場，不是搬進 Advanced 降級顯示", async () => {
    const urls = mockApi({ enabled: true });
    const { container } = render(
      <IvHistory scenarioId="s1" candidate={verticalCandidate()} />);
    await waitFor(() => expect(urls.some((u) => u.startsWith("/api/settings")))
      .toBe(true));
    expect(container).toBeEmptyDOMElement();
  });

  it("兩腿候選一個 IV 請求都不發——退場是在請求層擋下，不是抓回來再藏起來",
     async () => {
    const urls = mockApi({ enabled: true });
    render(<IvHistory scenarioId="s1" candidate={verticalCandidate()} />);
    await waitFor(() => expect(urls.some((u) => u.startsWith("/api/settings")))
      .toBe(true));
    expect(ivCalls(urls)).toEqual([]);
  });

  it("兩腿候選畫面上不出現 Spread IV Gap／Normalized Skew 任何殘留" +
     "（含 Advanced 收合區裡）", async () => {
    const urls = mockApi({ enabled: true,
                          iv: ivView({ spread_gap: spreadGapFixture() }) });
    const { container } = render(
      <IvHistory scenarioId="s1" candidate={verticalCandidate()} />);
    await waitFor(() => expect(urls.some((u) => u.startsWith("/api/settings")))
      .toBe(true));
    expect(container.textContent ?? "").not.toMatch(
      /Spread IV Gap|Normalized Skew|偏斜|IV 相對位置/);
  });

  it("換成單腿候選就恢復正常請求——閘門只針對非單腿，不是永久壞掉", async () => {
    const urls = mockApi({ enabled: true });
    const { rerender } = render(
      <IvHistory scenarioId="s1" candidate={butterflyCandidate()} />);
    await waitFor(() => expect(urls.some((u) => u.startsWith("/api/settings")))
      .toBe(true));
    expect(ivCalls(urls)).toEqual([]);

    rerender(<IvHistory scenarioId="s1" candidate={longCallCandidate()} />);
    await waitFor(() => expect(ivCalls(urls)).toHaveLength(1));
  });
});

describe("vendor 失敗", () => {
  it("說明原因，而且不拖垮頁面其餘部分", async () => {
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      if (url.startsWith("/api/auth/status")) {
        return { ok: true, status: 200,
                 json: async () => ({ role: "superuser" }) } as Response;
      }
      if (url.startsWith("/api/settings")) {
        return { ok: true, status: 200,
                 json: async () => ({ historical_iv_enabled: true }) } as Response;
      }
      return { ok: false, status: 502,
               json: async () => ({ detail: "額度用盡" }) } as Response;
    }));
    render(<IvHistory scenarioId="s1" candidate={longCallCandidate()} />);
    await waitFor(() =>
      expect(screen.getByText(/額度用盡/)).toBeInTheDocument());
  });

});

describe("已有可用 cache 時，重新嘗試失敗只降級成非阻斷警示（需求方 2026-08-21 反饋：" +
        "「明明有圖還顯示錯誤」）", () => {
  it("同一個候選第一次成功、新分析後 refetch 失敗：圖表照常在，只多一行警示，" +
     "不是整塊阻斷錯誤", async () => {
    let call = 0;
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      if (url.startsWith("/api/auth/status")) {
        return { ok: true, status: 200,
                 json: async () => ({ role: "superuser" }) } as Response;
      }
      if (url.startsWith("/api/settings")) {
        return { ok: true, status: 200,
                 json: async () => ({ historical_iv_enabled: true }) } as Response;
      }
      call += 1;
      if (call === 1) {
        return { ok: true, status: 200, json: async () => ivView() } as Response;
      }
      return { ok: false, status: 404,
               json: async () => ({ detail: "候選暫時找不到" }) } as Response;
    }));
    const { container, rerender } = render(
      <IvHistory scenarioId="s1" candidate={longCallCandidate()} analyzedAt="t1" />);
    await waitFor(() =>
      expect(screen.getByText(LEG_LOADED)).toBeInTheDocument());

    rerender(
      <IvHistory scenarioId="s1" candidate={longCallCandidate()} analyzedAt="t2" />);
    await waitFor(() =>
      expect(screen.getByText(/候選暫時找不到/)).toBeInTheDocument());

    // 圖表沒有消失——走勢圖與買／賣腿內容照常在。
    expect(container.querySelectorAll(".iv-trend-chart").length).toBeGreaterThan(0);
    expect(screen.getByText(LEG_LOADED)).toBeInTheDocument();
    // 不是整塊阻斷錯誤那句話——那句只留給「這個候選完全沒有資料可退回」。
    expect(screen.queryByText(/取不到歷史 IV/)).not.toBeInTheDocument();
  });

  it("這個候選從未成功取得任何資料時，失敗仍然是整塊阻斷錯誤（沒有 cache 可退回，" +
     "維持既有行為）", async () => {
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      if (url.startsWith("/api/auth/status")) {
        return { ok: true, status: 200,
                 json: async () => ({ role: "superuser" }) } as Response;
      }
      if (url.startsWith("/api/settings")) {
        return { ok: true, status: 200,
                 json: async () => ({ historical_iv_enabled: true }) } as Response;
      }
      return { ok: false, status: 404,
               json: async () => ({ detail: "找不到候選" }) } as Response;
    }));
    render(<IvHistory scenarioId="s1" candidate={longCallCandidate()} />);
    await waitFor(() =>
      expect(screen.getByText(/取不到歷史 IV：找不到候選/)).toBeInTheDocument());
    expect(screen.queryByText("Normalized Skew")).not.toBeInTheDocument();
  });
});

describe("切換候選時不會誤用上一個候選的資料（dataKey 隔離）", () => {
  it("候選 A 成功後切到候選 B，B 的 fetch 還沒回來前顯示骨架，不是 A 的舊資料",
     async () => {
    let resolveSecond!: (r: Response) => void;
    const secondPromise = new Promise<Response>((resolve) => {
      resolveSecond = resolve;
    });
    let call = 0;
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      if (url.startsWith("/api/auth/status")) {
        return { ok: true, status: 200,
                 json: async () => ({ role: "superuser" }) } as Response;
      }
      if (url.startsWith("/api/settings")) {
        return { ok: true, status: 200,
                 json: async () => ({ historical_iv_enabled: true }) } as Response;
      }
      call += 1;
      if (call === 1) {
        return { ok: true, status: 200, json: async () => ivView() } as Response;
      }
      return secondPromise;
    }));
    const { container, rerender } = render(
      <IvHistory scenarioId="s1" candidate={longCallCandidate()} />);
    await waitFor(() =>
      expect(screen.getByText(LEG_LOADED)).toBeInTheDocument());

    rerender(<IvHistory scenarioId="s1" candidate={longPutCandidate()} />);
    await waitFor(() =>
      expect(container.querySelector(".iv-skeleton")).toBeInTheDocument());
    expect(screen.queryByText(LEG_LOADED)).not.toBeInTheDocument();

    resolveSecond({ ok: true, status: 200,
                   json: async () => singleLegIvView(
                     { candidate_key: "long-put|110|2026-09-18" }) } as Response);
    await waitFor(() =>
      expect(container.querySelector(".iv-skeleton")).not.toBeInTheDocument());
    expect(container.querySelectorAll(".iv-trend-card")).toHaveLength(1);
  });
});

describe("legacy normalized_skew 失敗不污染 exact-contract 逐腿卡片（C.3）", () => {
  it("頂層 status 為 vendor（legacy backfill 沒補上）時，逐腿卡片照常渲染" +
     "成功——2026-09-09 Owner 裁示後 legacy 家族連 Advanced 裡都不再顯示，" +
     "它的失敗因此對畫面完全沒有影響", async () => {
    mockApi({ enabled: true, iv: ivView({ status: "vendor",
                                         note: "legacy backfill 失敗",
                                         spread_gap: spreadGapFixture() }) });
    const { container } = render(
      <IvHistory scenarioId="s1" candidate={longCallCandidate()} />);
    await waitFor(() =>
      expect(screen.getByText(LEG_LOADED)).toBeInTheDocument());
    expect(container.querySelectorAll(".iv-trend-card")).toHaveLength(1);
    // 沒有整塊阻斷錯誤那句話。
    expect(screen.queryByText(/取不到歷史 IV/)).not.toBeInTheDocument();

    // legacy 家族自己的說明（頂層 status／note／spread_gap）一個字都不
    // 該冒出來——包含展開 Advanced 之後。
    const summary = await screen.findByText("Advanced／Diagnostics");
    await userEvent.click(summary);
    expect(container.textContent ?? "")
      .not.toMatch(/資料源暫時無法連線|Spread IV Gap|Normalized Skew/);
  });
});

describe("只陳述事實（紅線，由測試守門而非自律）", () => {
  it("不出現任何評價字眼——涵蓋 Normalized Skew 與逐腿卡片全部文字", async () => {
    mockApi({ enabled: true });
    const { container } = render(
      <IvHistory scenarioId="s1" candidate={longCallCandidate()} />);
    await waitFor(() =>
      expect(screen.getByText(LEG_LOADED)).toBeInTheDocument());
    expect(container.textContent).not.toMatch(
      /便宜|貴|划算|超值|好進場|進場點|推薦|建議|值得|機會|偏低|偏高|過高|過低/);
  });

  it("不出現任何預測語句——Δ4w 是事實不是預言", async () => {
    mockApi({ enabled: true });
    const { container } = render(
      <IvHistory scenarioId="s1" candidate={longCallCandidate()} />);
    await waitFor(() =>
      expect(screen.getByText(LEG_LOADED)).toBeInTheDocument());
    expect(container.textContent).not.toMatch(
      /預期|預測|將會|可能觸底|即將|會再|會繼續|會回升|會下跌|趨勢將/);
  });

  it("backfill 說明同樣不帶評價", async () => {
    mockApi({ enabled: true, iv: ivView({
      legs: { buy: legHistoricalIv({ status: "quota" }) } }) });
    const { container } = render(
      <IvHistory scenarioId="s1" candidate={longCallCandidate()} />);
    await waitFor(() =>
      expect(screen.getByText(/今日 API 額度已用完/)).toBeInTheDocument());
    expect(container.textContent).not.toMatch(/便宜|貴|推薦|建議|值得/);
  });
});

/* ---------- backfill 狀態只是附加說明，不隱藏 percentile／Δ4w（#133） ---------- */

describe("走勢圖：Y 軸與 X 軸刻度", () => {
  it("走勢圖有 Y 軸刻度與 X 軸日期刻度", async () => {
    mockApi({ enabled: true });
    const { container } = render(
      <IvHistory scenarioId="s1" candidate={longCallCandidate()} />);
    await waitFor(() =>
      expect(container.querySelector(".iv-trend-chart")).toBeInTheDocument());
    const chart = container.querySelector(".iv-trend-chart")!;
    expect(chart.querySelectorAll(".chart-tick-label").length).toBeGreaterThan(0);
  });
});

describe("走勢圖：scrubber tooltip（整張圖是單一 pointer 互動介面，" +
        "需求方 2026-08-22 反饋——不再靠逐點命中）", () => {
  it("桌面滑鼠在圖上移動時顯示 tooltip，移出圖表後消失", async () => {
    const smallSeries = normalizedSkewSeries(3, (i) => 0.20 + i * 0.01);
    mockApi({ enabled: true, iv: ivView({ normalized_skew_points: smallSeries }) });
    const { container } = render(
      <IvHistory scenarioId="s1" candidate={longCallCandidate()} />);
    await waitFor(() =>
      expect(container.querySelector(".iv-trend-chart")).toBeInTheDocument());
    const chart = container.querySelectorAll(".iv-trend-chart")[0];
    stubChartWidth(chart);

    firePointerMove(chart, clientXForPoint(1, 3));
    expect(chart.querySelectorAll(".chart-tooltip").length).toBeGreaterThan(0);

    fireEvent.pointerLeave(chart);
    expect(chart.querySelectorAll(".chart-tooltip")).toHaveLength(0);
  });

  it("手機觸控在圖上拖曳時顯示同樣的 tooltip，依 X 座標找最近的資料點", async () => {
    const smallSeries = normalizedSkewSeries(3, (i) => 0.20 + i * 0.01);
    mockApi({ enabled: true, iv: ivView({ normalized_skew_points: smallSeries }) });
    const { container } = render(
      <IvHistory scenarioId="s1" candidate={longCallCandidate()} />);
    await waitFor(() =>
      expect(container.querySelector(".iv-trend-chart")).toBeInTheDocument());
    const chart = container.querySelectorAll(".iv-trend-chart")[0];
    stubChartWidth(chart);

    firePointerEvent(chart, "pointerdown", clientXForPoint(0, 3));
    expect(chart.querySelectorAll(".chart-tooltip").length).toBeGreaterThan(0);
  });

  it("不再依賴任何 tabIndex=0／role=button 的隱形逐點命中圓點", async () => {
    // 一年走勢圖動輒兩三百個觀測——舊版每個 observation 各自一顆隱形
    // 焦點停駐點，這裡直接鎖住「一個都不該有」。
    const bigSeries = normalizedSkewSeries(250, (i) => 0.20 + (i % 20) * 0.001);
    mockApi({ enabled: true, iv: ivView({ normalized_skew_points: bigSeries }) });
    const { container } = render(
      <IvHistory scenarioId="s1" candidate={longCallCandidate()} />);
    await waitFor(() =>
      expect(container.querySelector(".iv-trend-chart")).toBeInTheDocument());
    expect(container.querySelectorAll("[role='button']")).toHaveLength(0);
    // 唯一的 tab stop 是每張圖的 SVG 本身，一張圖一個，不是逐點命中圓點
    // 那種兩三百個。
    expect(container.querySelectorAll("[tabindex='0']"))
      .toHaveLength(container.querySelectorAll(".iv-trend-chart").length);
  });
});

describe("就地展開的診斷詳情（DG-05／#148）", () => {
  it("請求失敗時卡片本身仍在，多一條精簡狀態列，預設收合", async () => {
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      if (url.startsWith("/api/auth/status")) {
        return { ok: true, status: 200,
                 json: async () => ({ role: "superuser" }) } as Response;
      }
      if (url.startsWith("/api/settings")) {
        return { ok: true, status: 200,
                 json: async () => ({ historical_iv_enabled: true }) } as Response;
      }
      return { ok: false, status: 502,
               headers: new Headers({ "X-Correlation-Id": "cid-fail" }),
               json: async () => ({ detail: "額度用盡" }) } as Response;
    }));
    const { container } = render(
      <IvHistory scenarioId="s1" candidate={longCallCandidate()} />);
    await waitFor(() =>
      expect(screen.getByText("IV 相對位置")).toBeInTheDocument());
    // 卡片本身仍在（不是整段被錯誤訊息取代掉）——這個標題無論載入中／
    // 失敗都在，不是這條測試真正要等的狀態轉移，故上面的 waitFor 不夠。
    expect(container.querySelectorAll(".card")).toHaveLength(1);

    // 真正要等的狀態轉移：元件內部是兩層 useEffect 串接（settings
    // fetch 定案 enabled → 再觸發 iv-history fetch），至少兩趟真實
    // async round-trip 才會落到失敗文案。用 findByText（內部即
    // waitFor 輪詢）等它真的出現，而不是同步 getByText 賭它已經到位
    // ——舊寫法在 CI 上量到過提前於狀態轉移完成前斷言而紅燈（PR #306，
    // OPTION-PUBLIC-BETA-CI-REPAIR-010），緊接著下一條測試本來就用
    // findByText 從未紅過，此處改成同一種寫法。
    const summary = await screen.findByText(
      "Historical IV 資料取得失敗 · 查看詳情");
    expect(summary).toBeInTheDocument();
    const details = container.querySelector(".iv-diagnostics") as HTMLDetailsElement;
    expect(details.open).toBe(false);
  });

  it("點「查看詳情」展開，看得到 correlation ID；再點一次收起", async () => {
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      if (url.startsWith("/api/auth/status")) {
        return { ok: true, status: 200,
                 json: async () => ({ role: "superuser" }) } as Response;
      }
      if (url.startsWith("/api/settings")) {
        return { ok: true, status: 200,
                 json: async () => ({ historical_iv_enabled: true }) } as Response;
      }
      return { ok: false, status: 502,
               headers: new Headers({ "X-Correlation-Id": "cid-fail-2" }),
               json: async () => ({ detail: "額度用盡" }) } as Response;
    }));
    const { container } = render(
      <IvHistory scenarioId="s1" candidate={longCallCandidate()} />);
    const summary = await screen.findByText(
      "Historical IV 資料取得失敗 · 查看詳情");

    await userEvent.click(summary);
    expect((container.querySelector(".iv-diagnostics") as HTMLDetailsElement).open)
      .toBe(true);
    expect(screen.getByText(/cid-fail-2/)).toBeInTheDocument();

    await userEvent.click(summary);
    expect((container.querySelector(".iv-diagnostics") as HTMLDetailsElement).open)
      .toBe(false);
  });

  it("200 但帶有 warning／error events 時也觸發診斷區塊——這是「資料是空的」" +
     "最常見的症狀，光看 HTTP 狀態碼看不出來（但主資料已成功，摘要文案是" +
     "中性的「診斷資訊」，不是「資料取得失敗」——需求方 2026-08-22 反饋：" +
     "那句話該留給真正沒有資料可顯示的情境）", async () => {
    mockApi({ enabled: true, iv: ivView({
      diagnostics: { correlation_id: "cid-warn",
                    events: [diagEvent()] },
    }) });
    render(<IvHistory scenarioId="s1" candidate={longCallCandidate()} />);
    await waitFor(() => expect(
      screen.getByText("Historical IV 診斷資訊 · 查看詳情"),
    ).toBeInTheDocument());
    // 這是 additive 的一塊，資料本身（走勢圖／百分位）照常渲染。
    expect(screen.getByText(LEG_LOADED)).toBeInTheDocument();
    // 主資料已經成功——不能出現誤導使用者以為主圖壞掉的「資料取得失敗」。
    expect(screen.queryByText(/Historical IV 資料取得失敗/)).not.toBeInTheDocument();
  });

  it("只有 info severity 的 events 時不觸發診斷區塊", async () => {
    mockApi({ enabled: true, iv: ivView({
      diagnostics: { correlation_id: "cid-info",
                    events: [diagEvent({ severity: "info" })] },
    }) });
    render(<IvHistory scenarioId="s1" candidate={longCallCandidate()} />);
    await waitFor(() =>
      expect(screen.getByText(LEG_LOADED)).toBeInTheDocument());
    expect(screen.queryByText("Historical IV 資料取得失敗 · 查看詳情"))
      .not.toBeInTheDocument();
    expect(screen.queryByText("Historical IV 診斷資訊 · 查看詳情"))
      .not.toBeInTheDocument();
  });

  it("PC-04（#204）：severity 是 warning 但 user_facing 為 false（後端四項" +
     "良性覆寫的形狀）時不觸發診斷區塊——過濾條件真的讀 user_facing，" +
     "不是碰巧鏡射 severity 才通過", async () => {
    mockApi({ enabled: true, iv: ivView({
      diagnostics: { correlation_id: "cid-benign",
                    events: [diagEvent({ severity: "warning", user_facing: false })] },
    }) });
    render(<IvHistory scenarioId="s1" candidate={longCallCandidate()} />);
    await waitFor(() =>
      expect(screen.getByText(LEG_LOADED)).toBeInTheDocument());
    expect(screen.queryByText("Historical IV 資料取得失敗 · 查看詳情"))
      .not.toBeInTheDocument();
    expect(screen.queryByText("Historical IV 診斷資訊 · 查看詳情"))
      .not.toBeInTheDocument();
  });

  it("PC-04（#204）：user_facing 為 true 時觸發診斷區塊，即使 severity 是" +
     "info——反向證明過濾條件是獨立軸，不是 severity 的別名", async () => {
    mockApi({ enabled: true, iv: ivView({
      diagnostics: { correlation_id: "cid-forced",
                    events: [diagEvent({ severity: "info", user_facing: true })] },
    }) });
    render(<IvHistory scenarioId="s1" candidate={longCallCandidate()} />);
    await waitFor(() => expect(
      screen.getByText("Historical IV 診斷資訊 · 查看詳情"),
    ).toBeInTheDocument());
  });

  it("展開後看得到事件欄位：timestamp／stage／severity／context", async () => {
    mockApi({ enabled: true, iv: ivView({
      diagnostics: { correlation_id: "cid-fields",
                    events: [diagEvent({
                      context: { raw_rows: 5, parsed_call_rows: 0,
                                vendor_status: "ok" },
                    })] },
    }) });
    const { container } = render(
      <IvHistory scenarioId="s1" candidate={longCallCandidate()} />);
    const summary = await screen.findByText(
      "Historical IV 診斷資訊 · 查看詳情");
    await userEvent.click(summary);

    expect(screen.getByText("payload_parse")).toBeInTheDocument();
    expect(screen.getByText("警告")).toBeInTheDocument();
    expect(screen.getByText("2026-08-15T00:00:00+00:00")).toBeInTheDocument();
    expect(screen.getByText("raw_rows")).toBeInTheDocument();
    expect(screen.getByText("5")).toBeInTheDocument();
    expect(screen.getByText("vendor_status")).toBeInTheDocument();
    void container;
  });

  it("只顯示實際存在的欄位——context 沒帶的 key 不會憑空冒出一列", async () => {
    mockApi({ enabled: true, iv: ivView({
      diagnostics: { correlation_id: "cid-sparse",
                    events: [diagEvent({ context: { raw_rows: 5 } })] },
    }) });
    render(<IvHistory scenarioId="s1" candidate={longCallCandidate()} />);
    const summary = await screen.findByText(
      "Historical IV 診斷資訊 · 查看詳情");
    await userEvent.click(summary);

    expect(screen.getByText("raw_rows")).toBeInTheDocument();
    expect(screen.queryByText("http_status")).not.toBeInTheDocument();
    expect(screen.queryByText("vendor_errmsg")).not.toBeInTheDocument();
  });

  it("多筆 events 各自完整呈現，不是只顯示第一筆", async () => {
    mockApi({ enabled: true, iv: ivView({
      diagnostics: { correlation_id: "cid-multi",
                    events: [
                      diagEvent({ event_id: "evt-a", stage: "vendor_fetch",
                                context: { http_status: 429 } }),
                      diagEvent({ event_id: "evt-b", stage: "payload_parse",
                                context: { raw_rows: 5 } }),
                    ] },
    }) });
    render(<IvHistory scenarioId="s1" candidate={longCallCandidate()} />);
    const summary = await screen.findByText(
      "Historical IV 診斷資訊 · 查看詳情");
    await userEvent.click(summary);

    expect(screen.getByText("vendor_fetch")).toBeInTheDocument();
    expect(screen.getByText("payload_parse")).toBeInTheDocument();
    expect(screen.getByText("429")).toBeInTheDocument();
  });
});

describe("固定版位，不因 request 完成才決定要不要出現（QA 反饋，2026-08-16）", () => {
  /** 建一個永遠不會自己 resolve 的 IV 請求，讓測試自己控制什麼時候
   *  「回應到了」——這是唯一能穩定觀察到 loading 這個瞬間狀態的方法。 */
  function pendingIvFetch() {
    let resolveIv!: (r: Response) => void;
    const ivPromise = new Promise<Response>((resolve) => { resolveIv = resolve; });
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      if (url.startsWith("/api/auth/status")) {
        return { ok: true, status: 200,
                 json: async () => ({ role: "superuser" }) } as Response;
      }
      if (url.startsWith("/api/settings")) {
        return { ok: true, status: 200,
                 json: async () => ({ historical_iv_enabled: true }) } as Response;
      }
      return ivPromise;
    }));
    return (result: IvHistoryView) =>
      resolveIv({ ok: true, status: 200, json: async () => result } as Response);
  }

  it("解鎖後、資料回來前，卡片已經在原位顯示骨架，不是空白", async () => {
    const resolve = pendingIvFetch();
    const { container } = render(
      <IvHistory scenarioId="s1" candidate={longCallCandidate()} />);

    await waitFor(() =>
      expect(container.querySelector(".iv-skeleton")).toBeInTheDocument());
    expect(screen.getByText("IV 相對位置")).toBeInTheDocument();
    expect(container.querySelectorAll(".card")).toHaveLength(1);

    resolve(ivView());
    await waitFor(() =>
      expect(screen.getByText(LEG_LOADED)).toBeInTheDocument());
    // 換成有資料的內容後骨架消失，但卡片本身自始至終只有這一個版位。
    expect(container.querySelector(".iv-skeleton")).not.toBeInTheDocument();
    expect(container.querySelectorAll(".card")).toHaveLength(1);
  });

  it("骨架固定是單腳形狀：一個次層方塊、沒有 Normalized Skew 頭條方塊" +
     "（2026-09-09 Owner 裁示後這塊卡片只服務單腿候選）", async () => {
    const resolveSingle = pendingIvFetch();
    const { container: singleContainer } = render(
      <IvHistory scenarioId="s1" candidate={longCallCandidate()} />);
    await waitFor(() =>
      expect(singleContainer.querySelector(".iv-skeleton")).toBeInTheDocument());
    expect(singleContainer.querySelectorAll(".iv-skeleton-secondary"))
      .toHaveLength(1);
    expect(singleContainer.querySelectorAll(".iv-skeleton-primary"))
      .toHaveLength(0);
    resolveSingle(singleLegIvView());
    await waitFor(() =>
      expect(singleContainer.querySelector(".iv-skeleton")).not.toBeInTheDocument());
  });

  it("error 狀態沿用同一個版位——卡片沒有先消失再重新出現", async () => {
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      if (url.startsWith("/api/auth/status")) {
        return { ok: true, status: 200,
                 json: async () => ({ role: "superuser" }) } as Response;
      }
      if (url.startsWith("/api/settings")) {
        return { ok: true, status: 200,
                 json: async () => ({ historical_iv_enabled: true }) } as Response;
      }
      return { ok: false, status: 502,
               headers: new Headers({ "X-Correlation-Id": "cid-fail" }),
               json: async () => ({ detail: "額度用盡" }) } as Response;
    }));
    const { container } = render(
      <IvHistory scenarioId="s1" candidate={longCallCandidate()} />);
    await waitFor(() =>
      expect(container.querySelectorAll(".card")).toHaveLength(1));
    await waitFor(() =>
      expect(screen.getByText(/取不到歷史 IV/)).toBeInTheDocument());
    expect(container.querySelectorAll(".card")).toHaveLength(1);
  });

  it("逐腿卡片無資料（percentile 為 null）時卡片照常在，顯示「沒有歷史資料」" +
     "而不是整塊消失", async () => {
    mockApi({ enabled: true, iv: ivView({
      legs: { buy: legHistoricalIv({ current_percentile: null }) } }) });
    const { container } = render(
      <IvHistory scenarioId="s1" candidate={longCallCandidate()} />);
    await waitFor(() =>
      expect(screen.getAllByText(/沒有歷史資料/).length).toBeGreaterThan(0));
    expect(container.querySelectorAll(".card")).toHaveLength(1);
  });
});

describe("Inline Diagnostics 的 Copy 按鈕（QA 反饋，2026-08-16）", () => {
  it("版面順序：Copy 按鈕在完整 diagnostic details 之前", async () => {
    mockApi({ enabled: true, iv: ivView({
      diagnostics: { correlation_id: "cid-copy", events: [diagEvent()] },
    }) });
    render(<IvHistory scenarioId="s1" candidate={longCallCandidate()} />);
    const summary = await screen.findByText(
      "Historical IV 診斷資訊 · 查看詳情");
    await userEvent.click(summary);

    const copyButton = screen.getByRole("button", { name: "Copy diagnostics" });
    const eventIdLabel = screen.getByText("事件 ID");
    const position = copyButton.compareDocumentPosition(eventIdLabel);
    expect(position & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it("點 Copy 呼叫 clipboard，內容含 correlation ID 與完整事件清單", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.assign(navigator, { clipboard: { writeText } });
    mockApi({ enabled: true, iv: ivView({
      diagnostics: { correlation_id: "cid-copy", events: [diagEvent()] },
    }) });
    render(<IvHistory scenarioId="s1" candidate={longCallCandidate()} />);
    const summary = await screen.findByText(
      "Historical IV 診斷資訊 · 查看詳情");
    await userEvent.click(summary);
    await userEvent.click(screen.getByRole("button", { name: "Copy diagnostics" }));

    await waitFor(() => expect(writeText).toHaveBeenCalledTimes(1));
    const copied = JSON.parse(writeText.mock.calls[0][0] as string);
    expect(copied.correlation_id).toBe("cid-copy");
    expect(copied.events).toHaveLength(1);
    expect(copied.events[0].event_id).toBe("evt-1");
  });

  it("請求本身失敗時 Copy 內容也帶著這次的錯誤訊息", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.assign(navigator, { clipboard: { writeText } });
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      if (url.startsWith("/api/auth/status")) {
        return { ok: true, status: 200,
                 json: async () => ({ role: "superuser" }) } as Response;
      }
      if (url.startsWith("/api/settings")) {
        return { ok: true, status: 200,
                 json: async () => ({ historical_iv_enabled: true }) } as Response;
      }
      return { ok: false, status: 502,
               headers: new Headers({ "X-Correlation-Id": "cid-fail-copy" }),
               json: async () => ({ detail: "額度用盡" }) } as Response;
    }));
    render(<IvHistory scenarioId="s1" candidate={longCallCandidate()} />);
    const summary = await screen.findByText(
      "Historical IV 資料取得失敗 · 查看詳情");
    await userEvent.click(summary);
    await userEvent.click(screen.getByRole("button", { name: "Copy diagnostics" }));

    await waitFor(() => expect(writeText).toHaveBeenCalledTimes(1));
    const copied = JSON.parse(writeText.mock.calls[0][0] as string);
    expect(copied.correlation_id).toBe("cid-fail-copy");
    expect(copied.message).toContain("額度用盡");
  });

  it("clipboard 不可用時退回顯示可全選的文字區塊，不是靜默失敗", async () => {
    Object.assign(navigator, { clipboard: undefined });
    mockApi({ enabled: true, iv: ivView({
      diagnostics: { correlation_id: "cid-fallback", events: [diagEvent()] },
    }) });
    render(<IvHistory scenarioId="s1" candidate={longCallCandidate()} />);
    const summary = await screen.findByText(
      "Historical IV 診斷資訊 · 查看詳情");
    await userEvent.click(summary);
    await userEvent.click(screen.getByRole("button", { name: "Copy diagnostics" }));

    const fallback = await screen.findByLabelText("複製失敗，請手動全選複製");
    expect(fallback.tagName).toBe("TEXTAREA");
    const copied = JSON.parse((fallback as HTMLTextAreaElement).value);
    expect(copied.correlation_id).toBe("cid-fallback");
  });

  it("收合/展開行為保留——details 預設收合，點擊 summary 展開／收起", async () => {
    mockApi({ enabled: true, iv: ivView({
      diagnostics: { correlation_id: "cid-collapsed", events: [diagEvent()] },
    }) });
    const { container } = render(
      <IvHistory scenarioId="s1" candidate={longCallCandidate()} />);
    const summary = await screen.findByText(
      "Historical IV 診斷資訊 · 查看詳情");
    const details = container.querySelector(".iv-diagnostics") as HTMLDetailsElement;
    expect(details.open).toBe(false);

    await userEvent.click(summary);
    expect(details.open).toBe(true);
    expect(screen.getByRole("button", { name: "Copy diagnostics" }))
      .toBeInTheDocument();

    await userEvent.click(summary);
    expect(details.open).toBe(false);
  });
});

describe("Advanced／Diagnostics 收合區（SIG-02／#173）", () => {
  it("預設收合", async () => {
    mockApi({ enabled: true });
    const { container } = render(
      <IvHistory scenarioId="s1" candidate={longCallCandidate()} />);
    await waitFor(() =>
      expect(container.querySelector(".iv-advanced")).toBeInTheDocument());
    const advanced = container.querySelector(".iv-advanced") as HTMLDetailsElement;
    expect(advanced.open).toBe(false);
  });

  it("展開後看得到逐腿 z-score 文字；Normalized Skew 整組已隨 2026-09-09 " +
     "Owner 裁示退場，不在這裡降級顯示", async () => {
    mockApi({ enabled: true });
    const { container } = render(
      <IvHistory scenarioId="s1" candidate={longCallCandidate()} />);
    const summary = await screen.findByText("Advanced／Diagnostics");
    await userEvent.click(summary);

    expect((container.querySelector(".iv-advanced") as HTMLDetailsElement).open)
      .toBe(true);
    expect(screen.getByText(/^Z-score/)).toBeInTheDocument();
    expect(container.textContent ?? "")
      .not.toMatch(/Normalized Skew|偏斜|Spread IV Gap/);
  });

  it("單腳候選：Advanced 只有一行 z-score（無買／賣標籤），沒有 Normalized Skew",
     async () => {
    mockApi({ enabled: true, iv: singleLegIvView() });
    render(<IvHistory scenarioId="s1" candidate={longCallCandidate()} />);
    const summary = await screen.findByText("Advanced／Diagnostics");
    await userEvent.click(summary);

    expect(screen.getByText(/^Z-score/)).toBeInTheDocument();
    expect(screen.queryByText(/買腿 Z-score|賣腿 Z-score/)).not.toBeInTheDocument();
    expect(screen.queryByText("Normalized Skew")).not.toBeInTheDocument();
  });

  it("z-score 文字不在 Advanced 之外——瘦身後的主要區塊沒有 Z-score", async () => {
    mockApi({ enabled: true });
    const { container } = render(
      <IvHistory scenarioId="s1" candidate={longCallCandidate()} />);
    await waitFor(() =>
      expect(container.querySelector(".iv-advanced")).toBeInTheDocument());
    const advanced = container.querySelector(".iv-advanced")!;
    // 把 Advanced 整段子樹的文字從全文裡挖掉，剩下的就是「Advanced 之外」
    // 的文字——直接比對子孫節點會被祖先節點的 textContent（本來就會
    // 包含子孫的文字）誤判成「外面也有」，所以用挖除而非逐節點過濾。
    const outsideAdvanced = (container.textContent ?? "")
      .replace(advanced.textContent ?? "", "");
    expect(outsideAdvanced).not.toMatch(/Z-score/);
  });
});

describe("兩段式補建（T11／#194，P3-a）——Legacy 家族冷 backfill 不再同步夾在 GET 裡", () => {
  /** GET `/iv-history` 回傳可控（每次呼叫都問一次 `ivFor(callIndex)`），
   *  POST `/iv-history/backfill` 另外算一支 spy——區分兩種端點的呼叫
   *  次數與時機，這是這組測試唯一在乎的事。 */
  function mockApiTwoPhase(
    ivFor: (getCallIndex: number) => IvHistoryView,
    backfillOutcome: { outcome: string; note: string | null } =
      { outcome: "ok", note: null },
  ) {
    let getCalls = 0;
    const backfillCalls: string[] = [];
    let resolveBackfill!: () => void;
    const backfillGate = new Promise<void>((r) => { resolveBackfill = r; });
    vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
      if (url.startsWith("/api/auth/status")) {
        return { ok: true, status: 200,
                 json: async () => ({ role: "superuser" }) } as Response;
      }
      if (url.startsWith("/api/settings")) {
        return { ok: true, status: 200,
                 json: async () => ({ historical_iv_enabled: true }) } as Response;
      }
      if (url.includes("/iv-history/backfill")) {
        backfillCalls.push(url);
        void init?.method;   // 呼叫端一律用 POST，這裡不需要另外斷言
        await backfillGate;
        return { ok: true, status: 200, json: async () => (
          { outcome: backfillOutcome.outcome, note: backfillOutcome.note,
           diagnostics: { correlation_id: "cid-backfill", events: [] } }) } as Response;
      }
      const v = ivFor(getCalls);
      getCalls += 1;
      return { ok: true, status: 200, json: async () => v } as Response;
    }));
    return { backfillCalls, releaseBackfill: () => resolveBackfill() };
  }

  it("backfill_pending 為 true 時自動呼叫補建端點", async () => {
    const { backfillCalls, releaseBackfill } = mockApiTwoPhase(
      () => ivView({ backfill_pending: true }));
    render(<IvHistory scenarioId="s1" candidate={longCallCandidate()} />);
    await waitFor(() => expect(backfillCalls).toHaveLength(1));
    expect(backfillCalls[0]).toContain(encodeURIComponent(KEY));
    releaseBackfill();
    // 讓補建完成後的重抓與 state 更新在測試結束前跑完，不留未 flush 的
    // state 更新（否則會在下一條測試才悄悄觸發 act() 警告）。
    await waitFor(() =>
      expect(screen.queryByText("歷史資料補建中……")).not.toBeInTheDocument());
  });

  it("backfill_pending 為 false 時完全不呼叫補建端點", async () => {
    const { backfillCalls } = mockApiTwoPhase(
      () => ivView({ backfill_pending: false }));
    render(<IvHistory scenarioId="s1" candidate={longCallCandidate()} />);
    await waitFor(() =>
      expect(screen.getByText(LEG_LOADED)).toBeInTheDocument());
    expect(backfillCalls).toEqual([]);
  });

  it("補建進行中顯示「歷史資料補建中」，完成後自動重抓並消失", async () => {
    const { releaseBackfill } = mockApiTwoPhase(
      (i) => ivView({
        backfill_pending: i === 0,
        legs: { buy: legHistoricalIv(
          { current_percentile: i === 0 ? 0.5 : 0.66 }) },
      }));
    render(<IvHistory scenarioId="s1" candidate={longCallCandidate()} />);

    await screen.findByText("歷史資料補建中……");
    // 這時已經有舊資料可看（P1 精神延伸：補建中不擋內容），不是空白卡片。
    expect(screen.getByText(LEG_LOADED)).toBeInTheDocument();

    releaseBackfill();
    await waitFor(() =>
      expect(screen.queryByText("歷史資料補建中……")).not.toBeInTheDocument());
    // 補建完成後自動重抓：畫面換成新一輪回應（百分位從 50 變 66）的內容。
    await waitFor(() =>
      expect(screen.getByText(/第 66 百分位/)).toBeInTheDocument());
  });

  it("同一個候選只嘗試一次補建——即使重抓後 backfill_pending 依然是 true",
     async () => {
    // 這份假體回應永遠 `backfill_pending: true`（模擬「已經試過但今天
    // 仍未真的補完」的邊界情況）——這裡要驗證的正是 `backfillAttempted`
    // 這道守門本身，不是單純的 React 相依陣列沒變就不重跑 effect。
    const { backfillCalls, releaseBackfill } = mockApiTwoPhase(
      () => ivView({ backfill_pending: true }));
    const { rerender } = render(
      <IvHistory scenarioId="s1" candidate={longCallCandidate()} analyzedAt="t1" />);
    await waitFor(() => expect(backfillCalls).toHaveLength(1));
    releaseBackfill();
    await waitFor(() => expect(
      screen.queryByText("歷史資料補建中……")).not.toBeInTheDocument());

    // 換一個新的 `analyzedAt`——這會讓主要的 fetch effect 真的重新
    // 打一次 GET（等同「新分析完成後同一個候選再問一次 vendor」的既有
    // 語意），GET 依然回 `backfill_pending: true`；`backfillAttempted`
    // 這個 (scenarioId, candidate_key) 組合已經在這個掛載期間試過一次，
    // 不該因此又打第二次 POST。
    rerender(
      <IvHistory scenarioId="s1" candidate={longCallCandidate()} analyzedAt="t2" />);
    await waitFor(() =>
      expect(screen.getByText(LEG_LOADED)).toBeInTheDocument());
    expect(backfillCalls).toHaveLength(1);
  });

  it("補建端點本身失敗，仍然重抓一次讓畫面反映最新狀態，不會卡在補建中",
     async () => {
    let getCalls = 0;
    // 補建端點要等看到「補建中」之後才回應：秒回的假端點會讓這個中間畫面在機器忙時一閃就過。
    let releaseBackfill = () => {};
    const gate = new Promise<void>((resolve) => { releaseBackfill = resolve; });
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      if (url.startsWith("/api/auth/status")) {
        return { ok: true, status: 200,
                 json: async () => ({ role: "superuser" }) } as Response;
      }
      if (url.startsWith("/api/settings")) {
        return { ok: true, status: 200,
                 json: async () => ({ historical_iv_enabled: true }) } as Response;
      }
      if (url.includes("/iv-history/backfill")) {
        await gate;
        return { ok: false, status: 500,
                 json: async () => ({ detail: "backfill 掛了" }) } as Response;
      }
      const v = ivView({ backfill_pending: getCalls === 0 });
      getCalls += 1;
      return { ok: true, status: 200, json: async () => v } as Response;
    }));
    render(<IvHistory scenarioId="s1" candidate={longCallCandidate()} />);

    await screen.findByText("歷史資料補建中……");
    releaseBackfill();
    await waitFor(() =>
      expect(screen.queryByText("歷史資料補建中……")).not.toBeInTheDocument());
    expect(screen.getByText(LEG_LOADED)).toBeInTheDocument();
  });
});
