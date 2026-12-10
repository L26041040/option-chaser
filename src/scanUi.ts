/**
 * 手動掃描的顯示文案（V3.1-T8／#425；V3.2 逐檔發布 #443／#444）——純函式，不碰網路。
 *
 * V3.2：已取得的有效成果逐檔發布、立即顯示；進度分成兩條（分析師資料、選擇權分析），中斷以工作為單位。
 *
 * 規則（文案不得違反）：
 * - 沒有任何「自動」措辭：掃描由使用者手動開始，中斷後也只由使用者手動繼續。
 * - CPU 用量永遠標明是「程式內量測」，不是 Vercel 計費的 Active CPU。
 * - 「刷新全部」（開新掃描）與「繼續上次掃描」（接續、不重抓已完成）是兩個不同的動作，文案各自分開。
 * - 完成率分開顯示：分析師資料更新完成率、選擇權有效分析完成率；後者的分母不因失敗縮小。
 */
import type { ScanBlock, ScanBudget, ScanMetrics, ScanView } from "./api";
import { formatInstant } from "./dataTimes";
import { statusLabel } from "./statusCatalogue";

export function formatElapsed(seconds: number): string {
  const s = Math.max(0, Math.floor(seconds));
  if (s < 60) return `${s} 秒`;
  const m = Math.floor(s / 60);
  return `${m} 分 ${s % 60} 秒`;
}

export function formatPct(rate: number | null | undefined): string {
  return rate === null || rate === undefined ? "—" : `${Math.round(rate * 1000) / 10}%`;
}

/** 今日已用的程式測得 CPU。標明「程式內量測」：它不是 Vercel 計費用量。 */
export function budgetText(b: ScanBudget): string {
  return `今日程式測得 CPU 已用 ${Math.round(b.used)}／${Math.round(b.budget)} 秒`
    + "（程式內量測，非 Vercel 計費用量）";
}

/** 預算用盡時的說明（含可恢復時間）；還有預算回 `null`。 */
export function budgetExhaustedText(b: ScanBudget): string | null {
  if (!b.over_budget) return null;
  return "今日預算已用完：已完成的結果與未完成的工作都會保留"
    + (b.resume_at ? `，台灣時間 ${formatInstant(b.resume_at)} 後可恢復，` : "，")
    + "恢復後請手動繼續。";
}

/** 目前步驟的進度句：「步驟 1/5　更新分析師資料：已完成 120／503 檔」（V3.1 形狀的掃描）。 */
export function progressText(scan: ScanView): string {
  const head = scan.step_number !== null
    ? `步驟 ${scan.step_number}/${scan.steps_total}　${scan.step_label ?? ""}`
    : (scan.step_label ?? "");
  const m = scan.metrics;
  if (scan.step === "analyst") {
    const failed = m.analyst.failed > 0 ? `、失敗 ${m.analyst.failed} 檔` : "";
    return `${head}：已完成 ${m.analyst.done}／${m.analyst.total} 檔${failed}`;
  }
  if (scan.step === "options") {
    return `${head}：已處理 ${m.options.items_done}／${m.options.items_total} 檔`
      + `（有效分析 ${m.options.valid}／${m.options.population}）`;
  }
  return head;
}

/** 「繼續上次掃描（已完成 N／M）」——N／M 是本次掃描目前還在做的那種工作的已完成數。 */
export function continueLabel(scan: ScanView): string {
  const w = scan.work;
  const [done, total] = w !== undefined && w.analyst.finished
    ? [w.options.done, w.options.selected]
    : scan.step === "analyst"
      ? [scan.metrics.analyst.done, scan.metrics.analyst.total]
      : [scan.metrics.options.items_done, scan.metrics.options.items_total];
  return `繼續上次掃描（已完成 ${done}／${total}）`;
}

export const WORK_LABELS = { analyst: "分析師資料", options: "選擇權分析" } as const;

/** 某種工作被擋住時的一句話：原因與可恢復時間（V3.2：中斷以工作為單位）。 */
export function blockText(work: keyof typeof WORK_LABELS, block: ScanBlock): string {
  const reason = block.label ?? "暫停中";
  const resume = block.resume_at ? `，台灣時間 ${formatInstant(block.resume_at)} 後可繼續` : "";
  return `${WORK_LABELS[work]}：${reason}${resume}`;
}

/** 掃描進度區的狀態標題。 */
export function scanTitle(scan: ScanView | null, lastDone: boolean): string {
  if (scan === null) return lastDone ? "掃描完成" : "尚未掃描";
  return scan.status === "interrupted" ? "掃描已中斷" : "掃描進行中";
}

/** 中斷的外層提示（兩種工作各自的原因與可恢復時間）。沒有 `work` 的 V3.1 形狀掃描用舊文案。 */
export function interruptAlert(scan: ScanView): { title: string; detail: string } | null {
  if (scan.status !== "interrupted" || scan.interrupt === null) return null;
  const blocks: string[] = [];
  const w = scan.work;
  if (w?.analyst.block) blocks.push(blockText("analyst", w.analyst.block));
  if (w?.options.block) blocks.push(blockText("options", w.options.block));
  const reason = scan.interrupt.label ?? "掃描中斷";
  // V3.3-A（#447）：伺服器的補充說明（例如另一個更新正在執行、執行鎖最晚何時釋放）。不顯示捏造的恢復時間——
  // 只有伺服器確定的 `resume_at` 才會寫出時間。
  const extra = scan.interrupt.message ? `${scan.interrupt.message}` : "";
  const detail = blocks.length > 0
    ? `${blocks.join("；")}。已發布的成果都保留，已完成的不重抓。`
    : (scan.interrupt.resume_at
      ? `台灣時間 ${formatInstant(scan.interrupt.resume_at)} 後可繼續；已完成的不重抓。`
      : `${extra}${extra ? "" : "可以繼續；"}已完成的不重抓。`);
  return { title: `已中斷：${reason}`, detail };
}

/** 中斷說明：停在哪一步、原因、可恢復時間；明說不會自動繼續。 */
export function interruptText(scan: ScanView): string | null {
  if (scan.status !== "interrupted" || scan.interrupt === null) return null;
  const at = scan.step_number !== null
    ? `步驟 ${scan.step_number}/${scan.steps_total}「${scan.step_label ?? ""}」` : "掃描";
  const reason = scan.interrupt.label ?? "掃描中斷";
  const resume = scan.interrupt.resume_at
    ? `台灣時間 ${formatInstant(scan.interrupt.resume_at)} 後可繼續`
    : "可以繼續";
  return `掃描中斷於${at}：${reason}。已完成的結果與待辦都已保留，${resume}；`
    + "不會自動繼續，請手動按「繼續上次掃描」。";
}

export function coolingText(scan: ScanView): string | null {
  if (scan.cooling.count <= 0) return null;
  const when = scan.cooling.earliest
    ? `，最早台灣時間 ${formatInstant(scan.cooling.earliest)} 可再試` : "";
  return `${scan.cooling.count} 檔因近期報價不足正在冷卻中（這次不會重抓）${when}。`;
}

/** 完成率（分開列出）。選擇權有效分析完成率的分母是推薦母體全部；分析師資料沒更新完整時
 *  標「暫以現有資料計算」。 */
export function ratesText(m: ScanMetrics): string {
  const analyst = `分析師資料更新 ${formatPct(m.analyst.rate)}（${m.analyst.done}／${m.analyst.total}）`;
  const options = `選擇權有效分析 ${formatPct(m.options.rate)}`
    + `（${m.options.valid}／${m.options.population}）${m.options.provisional ? "，暫以現有資料計算" : ""}`;
  return `${analyst}　${options}`;
}

export const BANNER_TITLES: Record<"complete" | "partial" | "incomplete", string> = {
  complete: statusLabel("publish_complete"),
  partial: statusLabel("publish_partial"),
  incomplete: statusLabel("publish_incomplete"),
};

export const CLOSED_MARKET_REMINDER =
  "美股目前休市：選擇權報價可能不足，報價不足的股票會保留上次結果並說明原因，不會寫成「沒有策略」；"
  + "現在開始仍會消耗今日預算。仍要開始嗎？";

export const ABANDON_REMINDER =
  "放棄只會停止剩餘的工作：已經發布的共識與策略全部保留、不會撤回；之後要重新「刷新全部」。確定放棄嗎？";

/** 連續幾批沒有任何進展就停下（防止伺服器異常時前端空轉）。 */
export const NO_PROGRESS_LIMIT = 3;

/** 進度簽章：兩批之間簽章沒變＝這一批沒有任何進展。 */
export function progressSignature(scan: ScanView): string {
  const m = scan.metrics;
  return JSON.stringify([scan.step, m.analyst.done, m.analyst.failed,
                         m.options.items_done, m.options.by_state,
                         scan.published?.consensus ?? null, scan.published?.strategies ?? null,
                         scan.work?.options.selected ?? null]);
}


/** 已發布成果的簽章：它變了＝有新的共識或策略發布，排行榜該重讀（只讀資料庫，不觸發任何行情請求）。
 *  只看「已發布的內容」：掃描開始、中斷、繼續這類狀態變化不改變排行榜上的任何東西，所以不算；
 *  還沒有任何成果的掃描簽章為空字串（跟沒有掃描一樣）。 */
export function publishedSignature(scan: ScanView | null): string {
  if (scan === null) return "";
  const consensus = scan.published?.consensus ?? 0;
  const strategies = scan.published?.strategies ?? 0;
  if (consensus === 0 && strategies === 0 && scan.published_at === null) return "";
  return JSON.stringify([scan.scan_id, consensus, strategies, scan.published_at]);
}

/** 排行榜「目前依據」的簽章：進行中的掃描已有成果就看它；還沒有任何成果（剛開始）或沒有未完成的掃描，
 *  就看上次發布完成的那份——所以「開始／中斷／完成後從未完成清單消失」都不會被誤判成新成果。 */
export function shownSignature(scan: ScanView | null, last: ScanView | null): string {
  const own = publishedSignature(scan);
  return own !== "" ? own : publishedSignature(last);
}

/** 完成後三個數字（有效成果、無合格策略、更新失敗）——取自掃描結束時存下的指標。 */
export function finishedStats(m: ScanMetrics): { valid: number; none: number; failed: number } {
  const by = m.options.by_state ?? {};
  return {
    valid: m.options.valid,
    none: (by["no_candidates"] ?? 0) + (by["no_profitable_strategy"] ?? 0)
      + (by["direction_unclear"] ?? 0),
    failed: (by["failed"] ?? 0) + (by["quote_insufficient"] ?? 0) + (by["timed_out"] ?? 0),
  };
}
