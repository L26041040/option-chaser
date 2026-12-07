/**
 * V2-03（#405）：「分歧度歷史排序」的 PR 顯示與輸入換算——**純前端**。
 *
 * 後端的 midrank 百分位（0–1 比例，`ConsensusItem.percentile`）、第一道門檻
 * 的判斷、Settings 存的 `percentile_max`（原百分位 %，預設 20）與 API 欄位
 * 全都不變；這裡只把它們換成使用者看的 PR：
 *
 * - PR = 100 − 原百分位（%）。原百分位 12% → PR88。白話（V3.1-T16／#437，E2）：
 *   「目前共識比自身歷史約88%的有效月份更集中。」——PR 只當簡稱，比較對象一定寫出來，
 *   不再單獨顯示「前 12%」。
 * - 畫面上的 PR 一律**向下取整**，所以「畫面顯示 ≥ 門檻 ⇒ 後端實際通過」
 *   永遠成立（20.4% → PR 79.6 → 顯示 PR79，不入選）。篩選本身只看後端
 *   未取整的原值，前端不重判。
 * - 取整前加 1e-9（PR 單位）只吸收浮點誤差（0.12 × 100 ≠ 12）；後端的
 *   容差是 1e-9 比例＝1e-7 PR，比這個寬，上面那條性質不受影響。
 * - 設定頁以 PR 輸入門檻，存回 `percentile_max = 100 − PR`：舊值 20 ↔ PR ≥ 80，
 *   新舊前端讀寫同一個欄位、同一個單位。
 */

const FLOAT_SLACK = 1e-9;

/** 去掉 `100 − x` 的浮點雜訊（79.9 而不是 79.89999999999999）。 */
function clean(x: number): number {
  return Number(x.toFixed(10));
}

/** 原百分位（0–1 比例）→ 畫面上的整數 PR（向下取整）。 */
export function prDisplay(percentile: number): number {
  return Math.floor(100 - percentile * 100 + FLOAT_SLACK);
}

/** 簡稱「PR88」；沒有百分位（資料不足）時「—」。比較對象由 `prSentence()` 說明。 */
export function prLabel(percentile: number | null): string {
  if (percentile === null) return "—";
  return `PR${prDisplay(percentile)}`;
}

/** 有效月份不足（後端狀態 `insufficient_history`，少於 h_min 個有效月份）時的說法。 */
export const PR_NOT_RANKED = "有效月份不足，無法和自身歷史比較。";

/**
 * E2（#437）：PR 的白話——「目前共識比自身歷史約90%的有效月份更集中。」
 * 「約」涵蓋 midrank 對同值的半計與向下取整；數學定義不變。沒有百分位、或有效月份
 * 不足（`status === "insufficient_history"`，不排序）時照實說不足。
 */
export function prSentence(percentile: number | null | undefined,
                           status?: string | null): string {
  if (percentile === null || percentile === undefined || status === "insufficient_history") {
    return PR_NOT_RANKED;
  }
  return `目前共識比自身歷史約${prDisplay(percentile)}%的有效月份更集中。`;
}

/** 已存的門檻（原百分位 %）→ PR 門檻值（設定頁輸入框的值）。 */
export function prInputFromPercentileMax(percentileMax: number): number {
  return clean(100 - percentileMax);
}

/** 已存的門檻 → 「PR ≥ 80」。 */
export function prThresholdLabel(percentileMax: number): string {
  return `PR ≥ ${prInputFromPercentileMax(percentileMax)}`;
}

/** 設定頁的 PR 輸入 → 要存的 `percentile_max`。不是數字就原字串照送，
 *  讓後端回它的驗證訊息（與另一道門檻同一套作法）；超出 0–100 的 PR
 *  換算後同樣超出 0–100，也交給後端擋。 */
export function percentileMaxFromPrInput(text: string): number | string {
  const n = Number(text);
  return text.trim() !== "" && Number.isFinite(n) ? clean(100 - n) : text;
}

/** 設定頁 PR 輸入的整數檢查。畫面上的 PR 一律向下取整（`prDisplay()`），門檻
 *  若是小數（例如 79.9），「畫面顯示 ≥ 門檻 ⇔ 實際通過」就不再成立，所以門檻
 *  只收整數。是數字但不是整數時回錯誤訊息；整數（含超出 0–100）、空白與不是
 *  數字的回 `null`，照舊交給後端驗證。存的值仍是 `percentile_max = 100 − PR`。 */
export function prInputError(text: string): string | null {
  const n = Number(text);
  if (text.trim() === "" || !Number.isFinite(n) || Number.isInteger(n)) return null;
  return "分歧度歷史排序門檻：PR 門檻必須是整數（例如 80）";
}

/** 歷史比較的口徑（`lookback_points=60`、`h_min=24`、月底取樣；演算法不在
 *  這裡，只是說明文字）。 */
export const PR_HISTORY_EXPLAINER =
  "分歧度歷史排序（PR）：分析師分歧率是目前各家券商目標價的分散程度；PR 是目前分歧率在這檔股票自己過去 60 個月紀錄裡的位置（取每月最後一個平日，不含資料日期當天），至少要有 24 個有效月份才排序。PR 越高代表共識越集中；PR90＝目前共識比自身歷史約90%的有效月份更集中。";
