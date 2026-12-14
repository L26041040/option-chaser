/**
 * 機會頁共用的純文字工具（共識狀態、比例、不符合原因）。跨標的排序與續跑
 * 合併已隨 V3-05（#414）移到後端排行榜（`api_app/leaderboard.py`）。
 */
import type {
  ConsensusItem,
  OpportunityConsensusResponse,
} from "./api";
import { prLabel, prThresholdLabel } from "./dispersionRank";

/** 共識 status → 畫面文字（清單與個股詳細資料共用）。 */
export const STATUS_LABELS: Record<string, string> = {
  insufficient_analysts: "分析師人數不足",
  insufficient_history: "歷史資料不足",
  stale: "資料過舊",
  split_unresolved: "股票分割無法判定",
  no_data: "無資料",
  no_coverage: "無分析師覆蓋",
  source_error: "來源失敗",
};

/** 0–1 的比例 → 「9.0%」。 */
export function ratioPct(x: number | null): string {
  return x === null ? "—" : `${(x * 100).toFixed(1)}%`;
}

/** 後端原因字串是「代碼: 說明」——畫面只要說明那一半。 */
export function reasonText(reason: string): string {
  const at = reason.indexOf(": ");
  return at >= 0 ? reason.slice(at + 2) : reason;
}

/**
 * 資料足夠、但不符合條件的股票：哪一道門檻沒過（V2-03／#405）。是否通過
 * 只看後端的 `gate.first`／`gate.second`（未取整的原值判的），這裡只把
 * 數字照 #405 的用語寫出來；兩道都過卻沒入選的話（不該發生）退回後端原因。
 */
export function gateFailureReasons(
  item: ConsensusItem,
  t: OpportunityConsensusResponse["thresholds"],
): string[] {
  const out: string[] = [];
  if (!item.gate.first) {
    out.push(`分歧度歷史排序 ${prLabel(item.percentile)}，未達門檻 ${prThresholdLabel(t.percentile_max)}`);
  }
  if (!item.gate.second) {
    out.push(`分析師分歧率 ${ratioPct(item.dispersion)}，高於上限 ${t.dispersion_max}%`);
  }
  return out.length > 0 ? out : item.gate.reasons.map(reasonText);
}
