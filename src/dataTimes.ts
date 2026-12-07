/**
 * 五種時間的顯示文案（V3.1-T2／#423）——純函式，不碰網路、不算任何損益。
 *
 * 五種時間各自標示自己的名稱、不互相冒充：
 *   分析師目標價發布時間、股票現價時間、選擇權報價時間、資料抓取時間、分析完成時間。
 * 選擇權上游沒有可靠的 bid／ask 報價時間（目前多半如此）時，顯示「選擇權報價時間未知」，
 * 仍顯示抓取時間；不得用股票現價時間、最後成交時間或抓取時間填入。
 *
 * 新舊標示（`Recency`）只依選擇權報價時間：報價時間未知時不宣稱最新、也不宣稱屬於最近時段。
 */
import type { DataTimes, LastAttempt, Recency } from "./api";
import { statusLabel } from "./statusCatalogue";

export const OPTION_QUOTE_UNKNOWN = statusLabel("option_quote_time_unknown");

/** 台灣時間的「月/日 時:分」；日期型字串（YYYY-MM-DD）原樣顯示；看不懂的字串原樣顯示。 */
export function formatInstant(iso: string | null | undefined): string {
  if (!iso) return "—";
  if (/^\d{4}-\d{2}-\d{2}$/.test(iso)) return iso;
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  // ICU 在日期與時間之間可能放不換行空白（U+00A0／U+202F）；統一成一般空白，文案才穩定。
  return d.toLocaleString("zh-TW", {
    timeZone: "Asia/Taipei", hourCycle: "h23", month: "numeric", day: "numeric",
    hour: "2-digit", minute: "2-digit",
  }).replace(/\s+/g, " ");
}

/** 列上的簡短標籤：抓取時間＋（選擇權報價時間或「選擇權報價時間未知」）。
 *  股票現價時間不放在這裡——它只標在股價旁（`spotTitle`）。 */
export function rowTimeLabel(t: DataTimes): string | null {
  if (!t.fetched_at) return null;
  const option = t.option_quote_time
    ? `選擇權報價 ${formatInstant(t.option_quote_time)}`
    : OPTION_QUOTE_UNKNOWN;
  return `抓取 ${formatInstant(t.fetched_at)}／${option}`;
}

/** 股價旁的標註（只給股票現價時間；沒有就不標，也不拿別的時間頂替）。 */
export function spotTitle(t: DataTimes): string | undefined {
  return t.spot_time ? `股票現價時間 ${formatInstant(t.spot_time)}` : undefined;
}

/** 結果的新舊標示。最新（市場開著、報價屬目前時段）不加註；其餘各說各的。 */
export function recencyLabel(recency: Recency, t: DataTimes): string | null {
  switch (recency) {
    case "latest_session":
      return null;
    case "last_valid":
      return `上次有效結果（選擇權報價時間 ${formatInstant(t.option_quote_time)}）`;
    case "older":
      return `資料時間較舊（選擇權報價時間 ${formatInstant(t.option_quote_time)}）`;
    default:
      return t.fetched_at
        ? `上次抓取結果（${OPTION_QUOTE_UNKNOWN}）· 抓取 ${formatInstant(t.fetched_at)}`
        : null;
  }
}

/** 最近一次沒有成功的嘗試：「最近嘗試失敗於…」；報價不足另外說明可再試的時間。 */
export function lastAttemptText(a: LastAttempt | null): string | null {
  if (!a) return null;
  if (a.status === "quote_insufficient") {
    return `最近嘗試於 ${formatInstant(a.at)} 因選擇權報價不足沒有更新（沿用上次結果）`
      + (a.next_retry_at ? `，${formatInstant(a.next_retry_at)} 之後可再試` : "");
  }
  if (a.status === "timed_out") {
    // V3.1-T13（#434）：error 已寫明哪些策略類型沒算完。
    return `最近嘗試於 ${formatInstant(a.at)} 計算逾時${a.error ? `：${a.error}` : "，沿用上一份完整結果"}`;
  }
  return `最近嘗試失敗於 ${formatInstant(a.at)}${a.error ? `：${a.error}` : ""}（沿用上次結果）`;
}

/** 展開區的五種時間，各自標示名稱。 */
export function timeRows(t: DataTimes): { label: string; value: string }[] {
  const published = t.target_published_latest || t.target_published_median
    ? `最新 ${formatInstant(t.target_published_latest)}／中位數 ${formatInstant(t.target_published_median)}`
    : "—";
  return [
    { label: "分析師目標價發布時間", value: published },
    { label: "股票現價時間", value: t.spot_time ? formatInstant(t.spot_time) : "—" },
    { label: "選擇權報價時間",
      value: t.option_quote_time ? formatInstant(t.option_quote_time) : OPTION_QUOTE_UNKNOWN },
    { label: "資料抓取時間", value: formatInstant(t.fetched_at) },
    { label: "分析完成時間", value: formatInstant(t.computed_at) },
  ];
}
