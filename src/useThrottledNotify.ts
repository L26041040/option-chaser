/**
 * 「已發布成果有變，請頁面重讀排行榜」的通知節流（DB-02／#470，PRE-RELEASE-DB-FIX）。
 *
 * 為什麼：掃描逐檔發布，狀態輪詢每 10 秒一次，幾乎每次都看到新發布；排行榜每重讀一次要從 Neon 讀回數 MB
 * （Neon 免費方案每月 5 GB 網路流量，用完整個資料庫停機）。回報#188 實測：頁面開著看掃描 1 小時＝360 次重讀。
 *
 * 規則（Owner 2026-12-16 採認）：
 * - **掃描進度**維持原本的輪詢頻率，不經過這裡；這裡只管「要不要叫頁面重讀排行榜」。
 * - 有新成果時最多每 `windowMs`（60 秒）通知一次：視窗已過 → 立刻通知（前緣）；視窗內的後續變更合併成一次，
 *   視窗結束時補一次（後緣）——**最後一批成果一定會被通知到，不會被吞掉**。
 * - 沒有新成果就不通知（呼叫端只在簽章變化時呼叫 `notify`）。
 * - `flush()`：把待處理的立刻送出（掃描走完／停止時，使用者要立即看到完整最新結果）。
 * - 頁面隱藏時不通知（不為看不到的畫面花流量）；回到可見時若有待處理，立即補一次。
 * - 卸載只清計時器，不送任何請求（這個檔案不呼叫任何 API；通知後做什麼由呼叫端決定）。
 */
import { useCallback, useEffect, useMemo, useRef } from "react";

/** 排行榜在掃描期間因「已發布成果有變」而自動重讀的最短間隔。 */
export const LEADERBOARD_REFRESH_WINDOW_MS = 60_000;

function hidden(): boolean {
  return typeof document !== "undefined" && document.visibilityState === "hidden";
}

export interface ThrottledNotify {
  /** 有新成果：視窗已過就立刻通知，否則合併到視窗結束時通知一次。 */
  notify: () => void;
  /** 把待處理的通知立刻送出（頁面隱藏時留到回到可見）。沒有待處理就什麼都不做。 */
  flush: () => void;
  /** 丟掉待處理的通知（呼叫端已經自己立即重讀過了）。 */
  cancel: () => void;
}

export function useThrottledNotify(fire: () => void, windowMs: number = LEADERBOARD_REFRESH_WINDOW_MS): ThrottledNotify {
  const fireRef = useRef(fire);
  fireRef.current = fire;
  const lastAt = useRef<number | null>(null);          // 上一次通知的時刻
  const pending = useRef(false);
  const timer = useRef<number | null>(null);

  const clearTimer = useCallback(() => {
    if (timer.current !== null) {
      window.clearTimeout(timer.current);
      timer.current = null;
    }
  }, []);

  const send = useCallback(() => {
    clearTimer();
    pending.current = false;
    lastAt.current = Date.now();
    fireRef.current();
  }, [clearTimer]);

  const notify = useCallback(() => {
    pending.current = true;
    if (hidden()) return;                              // 回到可見時補（見下面的 visibilitychange）
    const wait = lastAt.current === null ? 0 : lastAt.current + windowMs - Date.now();
    if (wait <= 0) {
      send();
      return;
    }
    if (timer.current === null) {                      // 視窗內：只排一個後緣計時器，其餘變更合併進去
      timer.current = window.setTimeout(() => {
        timer.current = null;
        if (pending.current && !hidden()) send();
      }, wait);
    }
  }, [send, windowMs]);

  const flush = useCallback(() => {
    if (pending.current && !hidden()) send();
  }, [send]);

  const cancel = useCallback(() => {
    pending.current = false;
    clearTimer();
  }, [clearTimer]);

  useEffect(() => {
    const onVisible = () => {
      if (document.visibilityState === "visible" && pending.current) send();
    };
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      document.removeEventListener("visibilitychange", onVisible);
      pending.current = false;
      clearTimer();                                    // 卸載：不再有任何通知
    };
  }, [send, clearTimer]);

  return useMemo(() => ({ notify, flush, cancel }), [notify, flush, cancel]);
}
