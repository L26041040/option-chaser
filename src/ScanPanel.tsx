/**
 * 「刷新全部」面板（V3.1-T8／#425）：機會排行榜唯一的資料更新入口。
 *
 * 一次手動操作依序完成：更新分析師資料 → 篩選 → 取得選擇權資料並計算策略 → 統一發布。
 * 掃描期間排行榜維持上一版，走完才一次換成新結果；中斷（每日預算、上游保護、限流、錯誤、關頁）
 * 時保留已完成的結果與待辦，顯示原因與可恢復時間，由使用者手動「繼續上次掃描」。
 *
 * 兩個動作不同：「刷新全部」開新掃描（可能重抓一切）；「繼續上次掃描」只處理剩下的，已完成的股票
 * 0 次重抓。放棄未完成的掃描要二次確認（暫存結果不會發布）。
 */
import { useEffect, useState } from "react";

import { formatInstant } from "./dataTimes";
import { statusLabel } from "./statusCatalogue";
import {
  ABANDON_REMINDER,
  BANNER_TITLES,
  CLOSED_MARKET_REMINDER,
  budgetExhaustedText,
  budgetText,
  continueLabel,
  coolingText,
  formatElapsed,
  interruptText,
  progressText,
  ratesText,
} from "./scanUi";
import type { UseScan } from "./useScan";

type Confirm = null | "closed" | "abandon";

/** 每秒重新讀一次時鐘（只在掃描進行中才開計時器）。 */
function useTick(active: boolean): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!active) return;
    setNow(Date.now());
    const id = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(id);
  }, [active]);
  return now;
}

export default function ScanPanel({ scan }: { scan: UseScan }) {
  const [confirm, setConfirm] = useState<Confirm>(null);
  const { load, driving, notice, receivedAt } = scan;
  const now = useTick(driving);

  if (load.state === "loading") {
    return <section className="card scan-panel" aria-label="刷新全部"><p className="caption">載入中……</p></section>;
  }
  if (load.state === "error") {
    return (
      <section className="card scan-panel" aria-label="刷新全部">
        <div className="notice error" role="alert">{load.message}</div>
      </section>
    );
  }

  const { data } = load;
  const open = data.scan;                       // 未完成（running／interrupted）的掃描
  const running = open !== null && open.status === "running";
  const interrupted = open !== null && open.status === "interrupted";
  const exhausted = budgetExhaustedText(data.budget);
  const blocked = driving || data.budget.over_budget || !data.source.configured;
  const elapsed = open !== null
    ? open.elapsed_seconds + (driving && receivedAt !== null ? (now - receivedAt) / 1000 : 0)
    : 0;

  const begin = () => {
    // 休市先提醒（只提醒，仍可繼續）。`market_open` 看不出來時不打擾。
    if (data.market_open === false) setConfirm("closed");
    else scan.start("all");
  };

  return (
    <section className="card scan-panel" aria-label="刷新全部">
      <div className="lb-section-head">
        <h2 className="section-title">刷新全部</h2>
        <span className="caption">手動更新、統一發布</span>
      </div>
      <p className="caption">
        依序更新分析師資料、篩選、取得選擇權資料並計算策略，完成後一次發布；掃描期間排行榜維持上一版。
        不會自動重跑，離開頁面後也不會繼續；中斷時進度保留，由你手動繼續。
      </p>
      <p className="caption scan-budget">{budgetText(data.budget)}</p>
      {exhausted && <p className="caption scan-exhausted" role="note">{exhausted}</p>}
      {!data.source.configured && (
        <p className="caption" role="note">尚未設定分析師資料來源，無法掃描。</p>
      )}

      {open !== null && (
        <div className="scan-progress" role="status" aria-live="polite">
          <p className="scan-line">{progressText(open)}</p>
          <p className="caption">
            <span className={`lb-chip lb-chip-${running ? "queued" : "failed"}`}>
              {statusLabel(running ? "scan_running" : "scan_interrupted")}
            </span>
            {running && !driving ? "　另一個分頁或裝置正在進行" : ""}　已經過 {formatElapsed(elapsed)}
          </p>
          {coolingText(open) && <p className="caption">{coolingText(open)}</p>}
        </div>
      )}

      {interrupted && open !== null && (
        <div className="notice warn" role="status">{interruptText(open)}</div>
      )}
      {notice && <div className="notice warn" role="status">{notice}</div>}

      {confirm === "closed" && (
        <div className="notice warn scan-confirm" role="alertdialog" aria-label="休市提醒">
          <p>{CLOSED_MARKET_REMINDER}</p>
          <div className="scan-actions">
            <button type="button" className="pbtn sm"
                    onClick={() => { setConfirm(null); scan.start("all"); }}>仍要開始</button>
            <button type="button" className="pbtn sm line"
                    onClick={() => setConfirm(null)}>先不要</button>
          </div>
        </div>
      )}
      {confirm === "abandon" && open !== null && (
        <div className="notice warn scan-confirm" role="alertdialog" aria-label="放棄掃描確認">
          <p>{ABANDON_REMINDER}</p>
          <div className="scan-actions">
            <button type="button" className="pbtn sm"
                    onClick={() => { setConfirm(null); scan.abandon(); }}>確定放棄</button>
            <button type="button" className="pbtn sm line"
                    onClick={() => setConfirm(null)}>取消</button>
          </div>
        </div>
      )}

      {confirm === null && (
        <div className="scan-actions">
          {open === null && (
            <button type="button" className="pbtn" disabled={blocked || !data.can_start}
                    onClick={begin}>刷新全部</button>
          )}
          {open !== null && !driving && (
            <>
              <button type="button" className="pbtn" disabled={blocked}
                      onClick={() => scan.resume()}>{continueLabel(open)}</button>
              <button type="button" className="pbtn line" disabled={driving}
                      onClick={() => setConfirm("abandon")}>放棄這次掃描</button>
            </>
          )}
          {driving && <button type="button" className="pbtn" disabled>掃描進行中……</button>}
        </div>
      )}

      {data.last_published && (
        <p className="caption scan-last">
          上次發布：{formatInstant(data.last_published.published_at)}
          （{data.last_published.banner ? BANNER_TITLES[data.last_published.banner.kind] : "—"}）
          <br />{ratesText(data.last_published.metrics)}
        </p>
      )}
    </section>
  );
}

/** 「我的關注」區塊的小按鈕：只掃我的關注（scope = watch）；掃描進行中或已有未完成掃描時停用。 */
export function WatchScanButton({ scan }: { scan: UseScan }) {
  const { load, driving } = scan;
  if (load.state !== "ok" || !load.data.source.configured) return null;
  const disabled = driving || load.data.scan !== null || load.data.budget.over_budget;
  return (
    <button type="button" className="pbtn sm line" disabled={disabled}
            title={load.data.scan !== null ? "已有未完成的掃描，請先繼續或放棄" : undefined}
            onClick={() => scan.start("watch")}>刷新我的關注</button>
  );
}
