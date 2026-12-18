import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { ScanStateResponse, ScanView } from "./api";
import { scanV2 } from "./scanTestKit";

vi.mock("./api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("./api")>()),
  getScanState: vi.fn(),
  startScan: vi.fn(),
  continueScan: vi.fn(),
  pauseScan: vi.fn(),
  abandonScan: vi.fn(),
}));

import * as api from "./api";
import { useScan } from "./useScan";

/**
 * DB-02（#470）：掃描期間排行榜的重讀節流——掃描進度維持每 10 秒更新，「已發布成果有變」的通知最多每 60 秒一次，
 * 沒有新成果不通知，掃描走完立即通知，卸載之後什麼都不做。
 */

const BUDGET = { used: 1, budget: 300, over_budget: false, budget_day: "2026-12-17", resume_at: null, label: "" };

function running(n: number, over: Partial<ScanView> = {}): ScanView {
  return scanV2({
    status: "running", phase: "background_running", driver: "background", scan_id: "s1",
    published: { consensus: n, strategies: Math.floor(n / 2) }, ...over,
  });
}

function state(scan: ScanView | null, last: ScanView | null = null): ScanStateResponse {
  return { scan, last_published: last, budget: BUDGET, market_open: true, can_start: scan === null,
           source: { configured: true, name: "yahoo", is_fixture: false } };
}

const getScanState = vi.mocked(api.getScanState);
let visibility: "visible" | "hidden" = "visible";

beforeEach(() => {
  vi.useFakeTimers();
  vi.setSystemTime(new Date("2026-12-17T10:00:00Z"));
  visibility = "visible";
  Object.defineProperty(document, "visibilityState", { configurable: true, get: () => visibility });
  for (const fn of [getScanState, api.startScan, api.continueScan, api.pauseScan, api.abandonScan]) vi.mocked(fn).mockReset();
});

afterEach(() => {
  vi.useRealTimers();
});

const tick = async (ms: number) => { await act(async () => { await vi.advanceTimersByTimeAsync(ms); }); };

async function mount(first: ScanStateResponse) {
  getScanState.mockResolvedValue(first);
  const onUpdate = vi.fn();
  const onPublished = vi.fn();
  const hook = renderHook(() => useScan({ enabled: true, onPublished, onUpdate }));
  await tick(0);                                                  // 進頁讀一次狀態
  expect(hook.result.current.load.state).toBe("ok");
  return { ...hook, onUpdate, onPublished };
}

describe("掃描期間排行榜重讀節流（DB-02）", () => {
  it("10 分鐘的背景掃描、每 10 秒都有新成果：進度照樣每 10 秒更新（60 次輪詢），排行榜只重讀 ≤ 11 次，完成時立即重讀", async () => {
    let n = 3;
    const { onUpdate, result } = await mount(state(running(n)));
    const callsAtStart = getScanState.mock.calls.length;
    for (let i = 0; i < 59; i += 1) {
      n += 1;
      getScanState.mockResolvedValue(state(running(n)));
      await tick(10_000);
    }
    expect(getScanState.mock.calls.length - callsAtStart).toBe(59);          // 進度仍每 10 秒讀一次
    expect(result.current.load.state === "ok" && result.current.load.data.scan?.published?.consensus).toBe(n);
    const duringScan = onUpdate.mock.calls.length;
    expect(duringScan).toBeLessThanOrEqual(10);                               // 改善前：每次輪詢都重讀＝59 次
    expect(duringScan).toBeGreaterThanOrEqual(8);

    // 掃描走完：下一次輪詢就看到完成——立即通知，不等 60 秒視窗。
    const done = running(n, { status: "complete", phase: undefined, driver: undefined, can_continue: false,
                              published_at: "2026-12-17T10:10:00Z", finished_at: "2026-12-17T10:10:00Z" });
    getScanState.mockResolvedValue(state(null, done));
    await tick(10_000);
    expect(onUpdate.mock.calls.length).toBe(duringScan + 1);
    expect(onUpdate.mock.calls.length).toBeLessThanOrEqual(11);
    await tick(300_000);
    expect(onUpdate.mock.calls.length).toBe(duringScan + 1);                  // 之後不再重讀
  });

  it("沒有新成果就不重讀排行榜：連續 30 次輪詢、簽章不變 → 0 次通知", async () => {
    const { onUpdate } = await mount(state(running(12)));
    for (let i = 0; i < 30; i += 1) await tick(10_000);
    expect(getScanState.mock.calls.length).toBeGreaterThanOrEqual(30);
    expect(onUpdate).not.toHaveBeenCalled();
  });

  it("不遺漏最後一批：成果在視窗內才出現、掃描仍在等待額度——最晚一個視窗之後被通知", async () => {
    const { onUpdate } = await mount(state(running(5)));
    getScanState.mockResolvedValue(state(running(6)));
    await tick(10_000);                                                       // 前緣：立刻通知
    expect(onUpdate).toHaveBeenCalledTimes(1);
    getScanState.mockResolvedValue(state(running(7, { phase: "waiting_budget" })));
    await tick(10_000);                                                       // 視窗內：最後一批成果出現，之後掃描停在等待額度
    expect(onUpdate).toHaveBeenCalledTimes(1);
    await tick(60_000);                                                       // 後緣
    expect(onUpdate).toHaveBeenCalledTimes(2);
    await tick(600_000);
    expect(onUpdate).toHaveBeenCalledTimes(2);
  });

  it("手動暫停（掃描不再推進）時，待處理的重讀立即送出，不等 60 秒視窗", async () => {
    const { onUpdate, result } = await mount(state(running(5)));
    getScanState.mockResolvedValue(state(running(6)));
    await tick(10_000);                                                       // 前緣：1 次
    getScanState.mockResolvedValue(state(running(7)));
    await tick(10_000);                                                       // 視窗內：排隊中
    expect(onUpdate).toHaveBeenCalledTimes(1);
    vi.mocked(api.pauseScan).mockResolvedValue(undefined as never);
    getScanState.mockResolvedValue(state(running(7, { status: "interrupted", phase: "paused" })));
    await act(async () => { result.current.pause(); await vi.advanceTimersByTimeAsync(0); });
    expect(onUpdate).toHaveBeenCalledTimes(2);                                // 暫停＝沒有人在推進 → 立即補上
    await tick(300_000);
    expect(onUpdate).toHaveBeenCalledTimes(2);
  });

  it("前端驅動的舊版路徑（driver: client）：連續 20 批、每批都有新成果 → 只重讀一次，走完那一批立即補上最後一次", async () => {
    const client = (n: number, over: Partial<ScanView> = {}) => running(n, { driver: "client", phase: "client_running", ...over });
    const batch = (scan: ScanView | null, done = false) => ({
      scan, budget: BUDGET, market_open: true, stopped_reason: null, message: null, done });
    const { onUpdate, onPublished, result } = await mount(state(null));
    vi.mocked(api.startScan).mockResolvedValue(batch(client(1)));
    let n = 1;
    vi.mocked(api.continueScan).mockImplementation(async () => {
      n += 1;
      if (n <= 20) return batch(client(n));
      return batch(client(n, { status: "complete", can_continue: false, published_at: "2026-12-17T10:00:30Z" }), true);
    });
    await act(async () => { result.current.start("all"); await vi.advanceTimersByTimeAsync(0); });
    await tick(0);
    expect(vi.mocked(api.continueScan).mock.calls.length).toBe(20);            // 每批仍然照常送（掃描本身不受節流影響）
    expect(onUpdate.mock.calls.length).toBe(2);                                 // 改善前：21 次；前緣 1 次＋走完立即 1 次
    expect(onPublished).not.toHaveBeenCalled();                                 // 走完那批已經通知過，不重複
  });

  it("頁面隱藏期間 0 次重讀；回到前景立即補一次", async () => {
    const { onUpdate } = await mount(state(running(5)));
    getScanState.mockResolvedValue(state(running(6)));
    await tick(10_000);
    expect(onUpdate).toHaveBeenCalledTimes(1);
    act(() => { visibility = "hidden"; document.dispatchEvent(new Event("visibilitychange")); });
    getScanState.mockResolvedValue(state(running(9)));
    await tick(300_000);                                                      // 隱藏 5 分鐘：輪詢本來就停了
    expect(onUpdate).toHaveBeenCalledTimes(1);
    act(() => { visibility = "visible"; document.dispatchEvent(new Event("visibilitychange")); });
    await tick(0);                                                            // 回前景：讀一次狀態，看到新成果
    expect(onUpdate).toHaveBeenCalledTimes(2);
  });

  it("卸載頁面：沒有殘留計時器、之後不再送任何請求或通知（背景掃描在伺服器上繼續，不受影響）", async () => {
    const { onUpdate, unmount } = await mount(state(running(5)));
    getScanState.mockResolvedValue(state(running(6)));
    await tick(10_000);
    getScanState.mockResolvedValue(state(running(7)));
    await tick(10_000);                                                       // 排隊中
    const callsBefore = getScanState.mock.calls.length;
    const updatesBefore = onUpdate.mock.calls.length;
    unmount();
    await tick(600_000);
    expect(getScanState.mock.calls.length).toBe(callsBefore);
    expect(onUpdate.mock.calls.length).toBe(updatesBefore);
    expect(vi.getTimerCount()).toBe(0);
    for (const fn of [api.startScan, api.continueScan, api.pauseScan, api.abandonScan]) {
      expect(fn).not.toHaveBeenCalled();                                      // 卸載不會暫停、放棄或啟動任何掃描
    }
  });
});
