import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { LEADERBOARD_REFRESH_WINDOW_MS, useThrottledNotify } from "./useThrottledNotify";

/** DB-02（#470）：排行榜重讀通知的節流——前緣＋後緣、不遺漏最後一批、隱藏時不送、卸載清乾淨。 */

let visibility: "visible" | "hidden" = "visible";

function setVisibility(value: "visible" | "hidden") {
  visibility = value;
  document.dispatchEvent(new Event("visibilitychange"));
}

beforeEach(() => {
  vi.useFakeTimers();
  vi.setSystemTime(new Date("2026-12-17T10:00:00Z"));
  visibility = "visible";
  Object.defineProperty(document, "visibilityState", { configurable: true, get: () => visibility });
});

afterEach(() => {
  vi.useRealTimers();
});

const sec = (n: number) => act(() => { vi.advanceTimersByTime(n * 1000); });

describe("useThrottledNotify", () => {
  it("第一次變更立刻通知（前緣）；視窗內的後續變更合併成一次，視窗結束時補一次（後緣）", () => {
    const fire = vi.fn();
    const { result } = renderHook(() => useThrottledNotify(fire));
    act(() => result.current.notify());
    expect(fire).toHaveBeenCalledTimes(1);
    sec(10); act(() => result.current.notify());
    sec(10); act(() => result.current.notify());
    sec(10); act(() => result.current.notify());
    expect(fire).toHaveBeenCalledTimes(1);                       // 視窗內不通知
    sec(29);
    expect(fire).toHaveBeenCalledTimes(1);
    sec(1);                                                      // 距離上次通知滿 60 秒
    expect(fire).toHaveBeenCalledTimes(2);                       // 合併的三次變更只補一次
    sec(120);
    expect(fire).toHaveBeenCalledTimes(2);                       // 沒有新變更就不再通知
  });

  it("模擬一場 10 分鐘的掃描：每 10 秒都有新成果，通知 ≤ 11 次（沒節流是 60 次），而且最後一批一定被通知到", () => {
    const fire = vi.fn();
    const { result } = renderHook(() => useThrottledNotify(fire));
    let changes = 0;
    for (let t = 0; t < 600; t += 10) {
      act(() => result.current.notify());
      changes += 1;
      sec(10);
    }
    expect(changes).toBe(60);
    expect(fire.mock.calls.length).toBeLessThanOrEqual(11);
    expect(fire.mock.calls.length).toBeGreaterThanOrEqual(10);
    // 最後一次變更之後最多再過一個視窗，待處理的一定送出（沒有任何東西卡在計時器裡）。
    sec(LEADERBOARD_REFRESH_WINDOW_MS / 1000);
    const total = fire.mock.calls.length;
    sec(600);
    expect(fire.mock.calls.length).toBe(total);
  });

  it("flush：待處理的立刻送出，不等視窗；沒有待處理就什麼都不做", () => {
    const fire = vi.fn();
    const { result } = renderHook(() => useThrottledNotify(fire));
    act(() => result.current.flush());
    expect(fire).not.toHaveBeenCalled();
    act(() => result.current.notify());                          // 前緣：1 次
    sec(5); act(() => result.current.notify());                  // 排進視窗
    expect(fire).toHaveBeenCalledTimes(1);
    act(() => result.current.flush());                           // 掃描走完：立刻送出
    expect(fire).toHaveBeenCalledTimes(2);
    sec(120);
    expect(fire).toHaveBeenCalledTimes(2);                       // 計時器已清掉，沒有重複
  });

  it("cancel：丟掉待處理的通知（呼叫端已自己立即重讀）", () => {
    const fire = vi.fn();
    const { result } = renderHook(() => useThrottledNotify(fire));
    act(() => result.current.notify());
    sec(5); act(() => result.current.notify());
    act(() => result.current.cancel());
    sec(120);
    expect(fire).toHaveBeenCalledTimes(1);
  });

  it("頁面隱藏時不通知；回到可見時若有待處理，立即補一次", () => {
    const fire = vi.fn();
    const { result } = renderHook(() => useThrottledNotify(fire));
    act(() => setVisibility("hidden"));
    act(() => result.current.notify());
    sec(300);
    expect(fire).not.toHaveBeenCalled();                         // 隱藏 5 分鐘：0 次
    act(() => result.current.flush());
    expect(fire).not.toHaveBeenCalled();                         // flush 也不在隱藏時送
    act(() => setVisibility("visible"));
    expect(fire).toHaveBeenCalledTimes(1);                       // 回到前景：補一次
    act(() => setVisibility("hidden"));
    act(() => setVisibility("visible"));
    expect(fire).toHaveBeenCalledTimes(1);                       // 沒有待處理就不重複
  });

  it("排在視窗內的通知，到期時頁面剛好隱藏：不送、留到回到可見", () => {
    const fire = vi.fn();
    const { result } = renderHook(() => useThrottledNotify(fire));
    act(() => result.current.notify());
    sec(5); act(() => result.current.notify());
    act(() => setVisibility("hidden"));
    sec(120);
    expect(fire).toHaveBeenCalledTimes(1);
    act(() => setVisibility("visible"));
    expect(fire).toHaveBeenCalledTimes(2);
  });

  it("卸載：清掉計時器、之後不再有任何通知", () => {
    const fire = vi.fn();
    const { result, unmount } = renderHook(() => useThrottledNotify(fire));
    act(() => result.current.notify());
    sec(5); act(() => result.current.notify());
    unmount();
    sec(300);
    act(() => setVisibility("hidden"));
    act(() => setVisibility("visible"));
    expect(fire).toHaveBeenCalledTimes(1);
    expect(vi.getTimerCount()).toBe(0);
  });
});
