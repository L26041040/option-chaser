import { useEffect, useSyncExternalStore } from "react";

import { getStrategyPolicy, type StrategyPolicy } from "./api";

/**
 * V3.1-T1（#421）：全域策略政策的前端來源——建立／編輯表單、機會頁類型選擇、
 * 機會設定的可選清單都讀這一份，不各自寫死 family 清單。
 *
 * - 還沒載到（或載入失敗）時用**安全預設**（單腿＋垂直價差，永遠不含被鎖定的
 *   Butterfly）：寧可少列一個選項，也不在不確定時讓使用者選到被停用的策略。
 *   後端是真正的守門者，這裡只是選項的來源。
 * - 模組層級單例：同一個工作階段只抓一次；切頁、展開、排序、改設定都不會多出
 *   請求。Super Admin 儲存政策後呼叫 `setStrategyPolicy()` 立即更新。
 * - 這是策略政策的讀取，不是市場資料請求，不打任何上游。
 */
export const FALLBACK_POLICY: StrategyPolicy = {
  catalog: [],
  enabled: ["single-leg", "vertical-spread"],
  default: ["single-leg", "vertical-spread"],
  updated_at: null,
};

let state: StrategyPolicy | null = null;
let inFlight: Promise<void> | null = null;
const listeners = new Set<() => void>();

function publish(next: StrategyPolicy): void {
  state = next;
  listeners.forEach((l) => l());
}

export function setStrategyPolicy(next: StrategyPolicy): void {
  publish(next);
}

/** 測試用：回到「還沒載過」。 */
export function resetStrategyPolicyForTest(): void {
  state = null;
  inFlight = null;
  listeners.clear();
}

function load(): void {
  if (state !== null || inFlight !== null) return;
  inFlight = getStrategyPolicy()
    .then((p) => {
      // 形狀不對（代理、舊後端）就當沒載到，維持安全預設。
      if (Array.isArray(p?.enabled) && Array.isArray(p?.catalog)) publish(p);
    })
    .catch(() => {
      /* 維持安全預設；下一次掛載再試 */
    })
    .finally(() => {
      inFlight = null;
    });
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

export function useStrategyPolicy(): StrategyPolicy {
  const current = useSyncExternalStore(subscribe, () => state, () => state);
  useEffect(() => {
    load();
  }, []);
  return current ?? FALLBACK_POLICY;
}

/** 目前啟用的 family（正規順序）。 */
export function useEnabledFamilies(): string[] {
  return useStrategyPolicy().enabled;
}
