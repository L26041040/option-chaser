/** 掃描 UI 測試共用的固定資料（只給測試用，產品程式不匯入）。 */
import type { ScanView } from "./api";

export function scanView(over: Partial<ScanView> = {}): ScanView {
  return {
    scan_id: "s1", scope: "all", status: "running", step: "analyst", step_number: 1,
    steps_total: 5, step_label: "更新分析師資料",
    started_at: "2026-09-28T01:00:00Z", updated_at: "2026-09-28T01:00:30Z",
    published_at: null, finished_at: null, elapsed_seconds: 30, interrupt: null,
    metrics: {
      analyst: { total: 5, done: 2, failed: 1, rate: 0.4 },
      options: { population: 3, valid: 1, rate: 0.3333, provisional: true,
                 items_total: 4, items_done: 2, pending: 2, by_state: {} },
      analyst_incomplete: true,
    },
    cooling: { count: 0, earliest: null }, can_continue: true, banner: null, ...over,
  };
}

