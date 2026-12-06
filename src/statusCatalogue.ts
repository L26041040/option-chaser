/**
 * 統一狀態目錄的前端文案表（V3.1-T9／#428）。
 *
 * 後端 `api_app/status_catalogue.py` 是代碼、分組與「是否算有效完成」的唯一來源；這裡是對應的
 * 文案表。兩邊靠 `contracts/status_catalogue.json` 逐欄對齊（`statusCatalogue.test.ts`）：代碼
 * 集合相同、文案相同、文案互不重複。畫面上凡是顯示某個狀態名稱的地方（排行榜狀態標籤、掃描狀態、
 * 發布標示、補齊說明、策略已停用、選擇權報價時間未知）都從這裡取，不再各自寫字串。
 */
export type StatusCode =
  // 資料面
  | "no_data" | "filling" | "fill_failed" | "needs_reanalysis"
  // 計算面
  | "done" | "queued" | "pending" | "failed" | "timed_out" | "quote_insufficient" | "unavailable"
  | "partial"
  // 明確結果
  | "no_candidates" | "expiry_insufficient" | "no_profitable_strategy" | "direction_unclear"
  | "strategy_disabled"
  // 掃描面
  | "scan_running" | "scan_interrupted" | "scan_abandoned"
  // 發布面
  | "publish_complete" | "publish_partial" | "publish_incomplete"
  // 時間面
  | "option_quote_time_unknown";

export const STATUS_LABEL: Record<StatusCode, string> = {
  no_data: "尚無資料",
  filling: "補齊中",
  fill_failed: "補齊失敗",
  needs_reanalysis: "待重新分析",
  done: "已完成",
  queued: "計算中",
  pending: "待計算",
  failed: "計算失敗",
  timed_out: "計算逾時",
  quote_insufficient: "報價不足",
  unavailable: "無法計算",
  partial: "部分完成",
  no_candidates: "沒有合格策略",
  expiry_insufficient: "選擇權到期日不足",
  no_profitable_strategy: "目標價成立仍無獲利策略",
  direction_unclear: "方向不明確",
  strategy_disabled: "策略已停用，僅保留歷史結果",
  scan_running: "掃描中",
  scan_interrupted: "掃描中斷（可繼續）",
  scan_abandoned: "已放棄",
  publish_complete: "完整結果",
  publish_partial: "部分結果",
  publish_incomplete: "不完整",
  option_quote_time_unknown: "選擇權報價時間未知",
};

export function statusLabel(code: StatusCode): string {
  return STATUS_LABEL[code];
}
