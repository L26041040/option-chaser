/**
 * 機會頁共用的文案與型別（V3-05／#414 起；V3.2 #444 抽成獨立模組，避免排行榜列與展開明細互相 import）。
 * 純函式、不碰網路。狀態名稱取自統一狀態目錄（`statusCatalogue.ts`），不另寫字串。
 */
import {
  formatLegs,
  type AnalysisStatus,
  type DirectionInfo,
  type FamilyStatusCode,
  type LeaderboardEntry,
  type OpportunityRow,
} from "./api";
import { strategyLabel } from "./detail";
import { costAndMaxLoss } from "./contractUnits";
import { formatReturn, money } from "./scenarios";
import { statusLabel } from "./statusCatalogue";
import { upsideText } from "./targetUpside";

/** 策略類型的白話名稱（#413／#414：Call / Put、Spread、Butterfly）。 */
export const BOARD_LABELS: Record<string, string> = {
  "single-leg": "Call / Put",
  "vertical-spread": "Spread",
  "butterfly": "Butterfly",
};

// 狀態名稱一律取自統一狀態目錄（`statusCatalogue.ts`，V3.1-T9／#428），不在這裡另寫字串。
export const STATUS_LABELS: Record<AnalysisStatus, string> = {
  done: statusLabel("done"),
  queued: statusLabel("queued"),
  pending: statusLabel("pending"),
  failed: statusLabel("failed"),
  needs_reanalysis: statusLabel("needs_reanalysis"),
  quote_insufficient: statusLabel("quote_insufficient"),
  no_candidates: statusLabel("no_candidates"),
  unavailable: statusLabel("unavailable"),
  partial: statusLabel("partial"),
};

/**
 * 沒有最佳策略的四種獨立原因（V3.1-T3／#424）。文案前端自己一份（後端 `FAMILY_STATUS_
 * LABELS` 同一組字，有測試守著兩邊一致）：到期日不足、無正報酬、方向不明確、真正沒有
 * 合格策略各說各的，不混成同一句。
 */
export const FAMILY_STATUS_TEXT: Record<FamilyStatusCode, { label: string; sentence: string }> = {
  expiry_insufficient: {
    label: statusLabel("expiry_insufficient"),
    sentence: "選擇權到期日不足：可用的到期日都早於目標月份，不能當 12 個月目標的策略",
  },
  no_profitable_strategy: {
    label: statusLabel("no_profitable_strategy"),
    sentence: "目標價成立仍無獲利策略：最佳策略在股價達到平均目標價時報酬不大於 0，不列入推薦",
  },
  direction_unclear: {
    label: statusLabel("direction_unclear"),
    sentence: "方向不明確：目標價等於現價，看不出 Call 或 Put；不是沒有可用策略",
  },
  no_candidates: {
    label: statusLabel("no_candidates"),
    sentence: "這個策略類型沒有合格策略",
  },
  // V3.1-T9（#428）：引擎超過安全上限，這個策略類型本輪沒算完——不是沒有合格策略。
  timed_out: {
    label: statusLabel("timed_out"),
    sentence: "計算逾時：分析耗時超過安全上限，這個策略類型本輪沒有算完；不是沒有合格策略，請手動重新分析",
  },
};

const DIRECTION_TEXT: Record<string, string> = {
  bullish: "看漲（Call 方向）", bearish: "看跌（Put 方向）", flat: "不明確（目標價＝現價）",
};

/** 方向依據一句話：現價、平均目標價、方向、目標漲跌幅。 */
export function directionLine(d: DirectionInfo): string {
  const move = d.target_move === null || d.target_move === undefined
    ? "—" : `${d.target_move >= 0 ? "+" : ""}${(d.target_move * 100).toFixed(2)}%`;
  const price = (x: number | null) => (x === null || x === undefined ? "—" : money(x));
  return `現價 ${price(d.spot)} → 平均目標價 ${price(d.target_price)}（${move}）· `
    + `${(d.direction && DIRECTION_TEXT[d.direction]) ?? "—"}`;
}

/** V3.1-T11（#432）：實際到期日與 12 個月錨點的距離（後端算好的天數）；舊結果沒有就不顯示。 */
export function expiryGapText(row: { gap_days?: number | null }): string {
  const gap = row.gap_days;
  if (gap === undefined || gap === null) return "";
  if (gap === 0) return "（正好在 12 個月錨點）";
  return gap < 0 ? `（比 12 個月錨點早 ${-gap} 天）` : `（比 12 個月錨點晚 ${gap} 天）`;
}

/** 列上的簡短距離：「錨點 ±0 天」「錨點 +35 天」。 */
export function anchorGapShort(row: { gap_days?: number | null }): string {
  const gap = row.gap_days;
  if (gap === undefined || gap === null) return "";
  if (gap === 0) return "錨點 ±0 天";
  return `錨點 ${gap > 0 ? "+" : "−"}${Math.abs(gap)} 天`;
}

/** 沒有最佳策略時，那一檔狀態行的一句話。 */
export function statusSentence(e: LeaderboardEntry): string {
  if (e.not_computed && (e.status === "done" || e.status === "no_candidates")) {
    return "這個策略類型尚未計算：下次分析後才會有";
  }
  if (e.family_status && (e.status === "done" || e.status === "no_candidates")) {
    return FAMILY_STATUS_TEXT[e.family_status.code]?.sentence ?? e.family_status.message;
  }
  switch (e.status) {
    case "queued":
      return "尚未分析：選擇權分析完成後直接顯示在這裡";
    case "pending":
      return "待計算：只符合你的個人條件，還沒有結果，更新後才會出現";
    case "failed":
      return `${statusLabel("failed")}${e.error ? `：${e.error}` : ""}；沒有自動重試，請稍後手動更新`;
    case "quote_insufficient":
      return `選擇權報價不足，這次沒有分析（不是沒有策略）${e.error ? `：${e.error}` : ""}`;
    case "no_candidates":
      return "這個策略類型沒有合格策略";
    case "unavailable":
      return "沒有平均目標價，無法計算";
    case "needs_reanalysis":
      return "待重新分析：目標價、目標月份或啟用的策略類型已變，需手動更新";
    case "partial": {
      // V3.1-T13（#434）：已算完的部分只供查看，不進排名；完整分析成功後才排名。
      const p = e.partial_best;
      const peek = p ? `（已算完：${strategyLabel(p.subtype)} ${formatLegs(p.legs)} ${formatReturn(p.target_return)}，不排名）` : "";
      return `部分完成：${e.error ?? "有策略類型計算逾時"}${peek}`;
    }
    default:
      return "這個策略類型沒有合格策略";
  }
}

export function unpublishedText(asOf: string): string {
  return `分析師資料（${asOf}）尚未發布：完成下一次「刷新行情」後才會出現`;
}

/** 原計算目標價（策略實際依據的目標價）；結果沒保存就照實說未記錄，不以目前共識補上。 */
export function originalTargetText(e: { strategy_target_price?: number | null }): string {
  return e.strategy_target_price === null || e.strategy_target_price === undefined
    ? "原計算目標價未記錄" : `原計算目標價 ${money(e.strategy_target_price)}`;
}

export function priceLine(e: { consensus: LeaderboardEntry["consensus"] }): string {
  const c = e.consensus;
  if (!c) return "—";
  const price = c.price === null || c.price === undefined ? "—" : money(c.price);
  const mean = c.mean === null || c.mean === undefined ? "—" : money(c.mean);
  return `${price} → ${mean}（${upsideText(c)}）`;
}

/** 使用者看到的那一份機會結果的版本識別（展開明細回的 `computed_at`／`strategy_snapshot_id`）。 */
export interface SaveVersion {
  computed_at: string | null;
  consensus_snapshot_id: string | null;
}

export interface RowActions {
  /** 這一列存成劇本；回傳劇本 id（存好後原地顯示「看劇本」）。`version`＝使用者看到的那一份結果的版本識別
   *  （V3.3-B／#448）：後端發現已經不是現在發布的那一份就回 409，不默默存成另一份。 */
  onSave: (row: OpportunityRow, version?: SaveVersion) => Promise<string>;
  /** 存成劇本被 409 擋下（資料已更新）：頁面重讀排行榜。 */
  onStale?: () => void;
  /** 系統推薦：加入／移出我的關注。我的關注：移除。 */
  watched?: (symbol: string) => boolean;
  onToggleWatch?: (symbol: string) => void;
}

/**
 * 手機收合卡片第一列的「策略數值」（UX-02／#475）：跟著掃描設定的排序方式走，放在代號旁、不另開資訊區塊——
 * 股價達標時的策略報酬 →「收益率 270.4%」；投入成本 →「每口 $81.00」；最大損失 →「最大損失 $81.00」。
 * 數值全是後端原值換單位（`contractUnits.ts`），這裡只選用哪一個、怎麼寫。
 */
export function sortMetric(
  sort: string, best: OpportunityRow,
): { label: string; short: string; text: string; positive: boolean } {
  const u = costAndMaxLoss(best);
  // `short`＝窄螢幕（容器寬 < 320 px）時的標籤；只有「最大損失」比較長，其餘不變。
  if (sort === "cost") return { label: "每口", short: "每口", text: money(u.cost.perContract), positive: false };
  if (sort === "max_loss") return { label: "最大損失", short: "損失", text: money(u.maxLoss.perContract), positive: false };
  return { label: "收益率", short: "收益率", text: formatReturn(best.target_return), positive: true };
}

/**
 * 沒有最佳策略時，收合卡片第一列用的簡短文字（UX-02／#475，取代「—」；放在同一個位置、同字級，不增加列高）。
 * 完整原因（`statusSentence()`）寫在展開區的最佳策略區塊。對照表見 `analysts-ux.md` §3.2。
 */
export function noStrategyShort(e: LeaderboardEntry): string {
  if (e.consensus?.unpublished_as_of) return "尚未發布";
  if (e.state === "stale_strategy") return "待重新分析";
  if (e.not_computed && (e.status === "done" || e.status === "no_candidates")) return "尚未計算";
  if (e.family_status && (e.status === "done" || e.status === "no_candidates")) {
    switch (e.family_status.code) {
      case "direction_unclear": return "方向不明";
      case "timed_out": return "計算逾時";
      default: return "無合格策略";          // expiry_insufficient／no_profitable_strategy／no_candidates
    }
  }
  switch (e.status) {
    case "queued":
    case "pending": return "待分析";
    case "failed": return "計算失敗";
    case "quote_insufficient": return "報價不足";
    case "no_candidates": return "無合格策略";
    case "unavailable": return "無目標價";
    case "needs_reanalysis": return "待重新分析";
    case "partial": return "部分完成";
    default: return "無合格策略";
  }
}
