/**
 * 機會頁「我的關注」（V3-02／#411）：搜尋、新增、移除自己關注的股票。
 *
 * 與「掃描股票範圍」的自訂清單是兩個不同功能——這裡加的股票不改自訂清單，
 * 也不受共識門檻限制。加入後這檔進分析師資料的每日更新範圍，從沒抓過的
 * 下一次更新優先處理；畫面照實顯示每檔目前的資料狀態。
 */
import { useEffect, useId, useRef, useState } from "react";

import { describeAutoFill } from "./autoFill";
import { statusLabel } from "./statusCatalogue";

import {
  addToWatchlist,
  getWatchlist,
  removeFromWatchlist,
  suggestWatchSymbols,
  type WatchlistItem,
  type WatchlistResponse,
  type WatchSuggestion,
} from "./api";

/** 一檔關注股票的資料狀態（白話）。`tone` 給樣式用。 */
export function watchStatus(
  item: WatchlistItem, sourceConfigured: boolean,
): { text: string; tone: "ok" | "pending" | "error" } {
  if (!sourceConfigured) return { text: "尚未設定分析師資料來源", tone: "pending" };
  const c = item.consensus;
  if (!c || c.status === "no_data") {
    return item.in_refresh_scope
      ? { text: `${statusLabel("no_data")}：請按「刷新我的關注」更新`, tone: "pending" }
      : { text: "不在每日更新範圍", tone: "error" };
  }
  if (c.status === "source_error") {
    const reason = c.reasons[0]?.replace(/^source_error:\s*/, "") ?? "上游沒有資料";
    return { text: `無法處理：${reason}`, tone: "error" };
  }
  return { text: `分析師資料 ${c.as_of ?? "—"}`, tone: "ok" };
}

type Load =
  | { state: "loading" }
  | { state: "error"; message: string }
  | { state: "ready"; data: WatchlistResponse };

function messageOf(e: unknown): string {
  return e instanceof Error ? e.message : "操作失敗，請稍後再試";
}

export default function WatchlistPanel({
  onChange, compact = false, version = 0,
}: {
  /** 清單改變後通知上層（之後的排行榜要重抓）。 */
  onChange?: (data: WatchlistResponse) => void;
  /** 機會頁（V3-05／#414）：每檔的策略與狀態由排行榜顯示，這裡只留新增表單
   *  （按「＋ 新增股票」才展開）與代號標籤（可移除）。 */
  compact?: boolean;
  /** 外部改了清單（例如在系統推薦按星號）時加一，重讀清單。 */
  version?: number;
} = {}) {
  const [adding, setAdding] = useState(!compact);
  const [load, setLoad] = useState<Load>({ state: "loading" });
  const [query, setQuery] = useState("");
  const [suggestions, setSuggestions] = useState<WatchSuggestion[]>([]);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const inputId = useId();
  const onChangeRef = useRef(onChange);
  onChangeRef.current = onChange;

  useEffect(() => {
    const controller = new AbortController();
    getWatchlist(controller.signal)
      .then((data) => setLoad({ state: "ready", data }))
      .catch((e) => {
        if (!controller.signal.aborted) setLoad({ state: "error", message: messageOf(e) });
      });
    return () => controller.abort();
  }, [version]);

  useEffect(() => {
    const q = query.trim();
    if (!q) {
      setSuggestions([]);
      return;
    }
    const controller = new AbortController();
    const timer = window.setTimeout(() => {
      suggestWatchSymbols(q, controller.signal)
        .then((r) => setSuggestions(r.items))
        .catch(() => undefined);
    }, 150);
    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [query]);

  const apply = (data: WatchlistResponse) => {
    setLoad({ state: "ready", data });
    onChangeRef.current?.(data);
  };

  const add = async (symbol: string) => {
    const s = symbol.trim();
    if (!s || busy) return;
    setBusy(s);
    setError(null);
    setNote(null);
    try {
      const added = await addToWatchlist(s);
      apply(added);
      // 加入已成功；補齊沒做完（失敗／冷卻／預算用完）要照實說，沒有背景重試。
      setNote(describeAutoFill(added.auto_fill));
      setQuery("");
      setSuggestions([]);
    } catch (e) {
      setError(messageOf(e));
    } finally {
      setBusy(null);
    }
  };

  const remove = async (symbol: string) => {
    if (busy) return;
    setBusy(symbol);
    setError(null);
    try {
      apply(await removeFromWatchlist(symbol));
    } catch (e) {
      setError(messageOf(e));
    } finally {
      setBusy(null);
    }
  };

  const data = load.state === "ready" ? load.data : null;
  const full = data ? data.items.length >= data.limit : false;

  return (
    <section className={compact ? "watch-panel" : "card watch-panel"}
             aria-label={compact ? "管理我的關注" : "我的關注"}>
      <div className="watch-head">
        <h2 className="section-title">我的關注</h2>
        {data && (
          <span className="caption">
            {data.items.length}／{data.limit} 檔 · 你自己加的，不受推薦條件限制
          </span>
        )}
        {compact && (
          <button type="button" className="pbtn sm line watch-toggle" aria-expanded={adding}
                  onClick={() => setAdding((v) => !v)}>
            {adding ? "收合" : "＋ 新增股票"}
          </button>
        )}
      </div>

      {adding && <form
        className="watch-add"
        onSubmit={(e) => {
          e.preventDefault();
          void add(query);
        }}
      >
        <label htmlFor={inputId} className="watch-label">股票代碼或公司名稱</label>
        <div className="watch-add-row">
          <input
            id={inputId}
            className="watch-input"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="例如 NVDA 或 Apple"
            autoComplete="off"
            disabled={full}
          />
          <button type="submit" className="pbtn" disabled={!query.trim() || !!busy || full}>
            加入
          </button>
        </div>
        {full && <p className="caption">已達上限，先移除一些再加入。</p>}
        {suggestions.length > 0 && (
          <ul className="watch-suggest" aria-label="建議">
            {suggestions.map((s) => (
              <li key={s.symbol}>
                <button type="button" className="watch-suggest-item"
                        onClick={() => void add(s.symbol)} disabled={!!busy || full}>
                  <strong>{s.symbol}</strong> <span className="caption">{s.name}</span>
                </button>
              </li>
            ))}
          </ul>
        )}
        <p className="caption">S&amp;P 500 以外的美股，直接輸入代碼加入。加入時會算一次選擇權策略；之後要更新，按「刷新我的關注」或「刷新全部」。</p>
      </form>}

      {error && <div className="notice error" role="alert">{error}</div>}
      {note && <div className="notice warn" role="status">{note}</div>}
      {load.state === "loading" && <p className="caption">載入中……</p>}
      {load.state === "error" && <div className="notice error" role="alert">{load.message}</div>}
      {data && data.items.length === 0 && (
        <p className="caption">加入你想追的股票，加入時會算一次它們的選擇權策略；之後要更新請手動刷新。</p>
      )}
      {compact && data && data.items.length > 0 && (
        <ul className="watch-chips" aria-label="關注的股票">
          {data.items.map((item) => (
            <li key={item.symbol}>
              <button type="button" className="watch-chip"
                      aria-label={`把 ${item.symbol} 移出我的關注`}
                      onClick={() => void remove(item.symbol)}
                      disabled={busy === item.symbol}>
                {item.symbol} <span aria-hidden="true">×</span>
              </button>
            </li>
          ))}
        </ul>
      )}
      {!compact && data && data.items.length > 0 && (
        <ul className="watch-list">
          {data.items.map((item) => {
            const status = watchStatus(item, data.source.configured);
            return (
              <li key={item.symbol} className="watch-row">
                <div className="watch-name">
                  <strong>{item.symbol}</strong>
                  {item.name && <span className="caption">{item.name}</span>}
                </div>
                <span className={`watch-status watch-status-${status.tone}`}>{status.text}</span>
                <button type="button" className="pbtn sm line"
                        aria-label={`把 ${item.symbol} 移出我的關注`}
                        onClick={() => void remove(item.symbol)}
                        disabled={busy === item.symbol}>
                  移除
                </button>
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}
