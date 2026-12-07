/**
 * V3.1-T0（#430）：新增當下的補齊結果（`POST /api/opportunity/watchlist` 與
 * `PUT /api/settings` 回應的 `auto_fill`）。加入本身一定已成功——補齊失敗、冷卻
 * 中、或今日 CPU 預算用完，都只是「這一檔的資料還沒補上」，要照實說，且沒有任何
 * 背景重試：之後由使用者手動更新。
 */
export interface AutoFillStep {
  status: string;
  message?: string | null;
  next_retry_at?: string | null;
  resume_at?: string;
  symbols?: string[];
}

export interface AutoFillResult {
  analyst?: AutoFillStep;
  option?: AutoFillStep;
  custom_list?: AutoFillStep;
}

const OK = new Set(["done", "had", "skipped", "not_configured", "out_of_scope"]);

function taiwanTime(iso: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString("zh-TW", { timeZone: "Asia/Taipei", hourCycle: "h23",
                                      month: "numeric", day: "numeric",
                                      hour: "2-digit", minute: "2-digit" });
}

function stepText(label: string, step: AutoFillStep | undefined): string | null {
  if (!step || OK.has(step.status)) return null;
  switch (step.status) {
    case "failed":
      return `${label}補齊失敗，沒有自動重試；請稍後手動更新`;
    case "cooldown":
      return `${label}上次補齊失敗，冷卻中${step.next_retry_at
        ? `（${taiwanTime(step.next_retry_at)} 之後可再試）` : ""}；沒有自動重試`;
    case "daily_cpu_budget":
      return `今日程式測得 CPU 預算已用完，${label}還沒補齊${step.resume_at
        ? `；${taiwanTime(step.resume_at)}（台灣）額度恢復後請手動更新` : ""}`;
    case "unavailable":
      return step.message ?? `${label}無法計算（沒有平均目標價）`;
    case "quote_insufficient":
      // V3.1-T2（#423）：報價不足不是「沒有策略」——這次沒有分析，也沒有任何背景重試。
      return `${label}這次沒有分析：選擇權報價不足（休市或上游暫時沒有報價）${step.next_retry_at
        ? `，${taiwanTime(step.next_retry_at)} 之後可再手動更新` : "，稍後請手動更新"}`;
    case "rate_limited":
    case "daily_cap":
    case "another_run_active":
      return step.message ?? `${label}這次沒有補齊；稍後請手動更新`;
    default:
      return `${label}這次沒有補齊；稍後請手動更新`;
  }
}

/** 一句話說明補齊沒做完的原因；全部順利（或本來就有資料）回 `null`。 */
export function describeAutoFill(fill: AutoFillResult | undefined): string | null {
  if (!fill) return null;
  const parts = [
    stepText("分析師資料", fill.analyst),
    stepText("選擇權分析", fill.option),
    stepText("自訂清單新增代號的分析師資料", fill.custom_list),
  ].filter((t): t is string => t !== null);
  return parts.length > 0 ? parts.join("；") : null;
}
