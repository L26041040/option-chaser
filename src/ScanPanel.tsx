/**
 * 掃描進度區（V3.1-T8／#425；V3.2 #444 依已採認設計稿重排）：機會排行榜唯一的資料更新入口。
 *
 * 一次手動操作逐檔推進：每一檔「更新分析師資料 → 發布共識 → 篩選 → 取得選擇權資料並計算 → 發布策略」，
 * 已發布的成果立即顯示在排行榜上，不必等整輪走完。這裡只呈現使用者需要的：兩條進度（分析師資料、選擇權
 * 分析）、三個數字（已發布成果、尚待處理、今日額度）、中斷原因與可繼續時間（兩種工作各自）、一顆主按鈕。
 *
 * 兩個動作不同：「刷新行情」開新掃描（可能重抓一切）；「繼續上次掃描」只處理剩下的，已完成的股票
 * 0 次重抓。放棄未完成的掃描要二次確認（只停止剩餘工作，已發布的成果保留）。
 *
 * UX-02（#475）：「刷新行情」搬到頁首（全頁只有一顆，見 `RefreshAllButton`／`ClosedMarketConfirm`）；這裡只留進度、
 * 狀態與掃描中才出現的暫停／繼續／放棄。
 *
 * V3.4-A（#452）：**手動啟動，不代表手動維持。** 開始後由後端背景任務持續進行（離開頁面、關閉瀏覽器都繼續），
 * 這裡只負責啟動、暫停、繼續、放棄與顯示六種狀態：背景掃描中／等待每日額度恢復／等待上游限流解除／手動暫停／
 * 異常中斷／掃描完成。系統仍不會自己開新掃描。
 */
import { useEffect, useState } from "react";

import { formatInstant } from "./dataTimes";
import {
  ABANDON_REMINDER,
  BANNER_TITLES,
  CLOSED_MARKET_REMINDER,
  budgetExhaustedText,
  budgetText,
  continueLabel,
  coolingText,
  finishedStats,
  formatElapsed,
  interruptAlert,
  blockText,
  isAutonomous,
  needsPerson,
  phaseView,
  progressText,
  ratesText,
  refreshAllBlockReason,
  scanPhase,
  scanTitle,
} from "./scanUi";
import type { UseScan } from "./useScan";

type Confirm = null | "abandon";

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

const pct = (done: number, total: number) =>
  total > 0 ? `${Math.min(100, Math.round((done / total) * 1000) / 10)}%` : "0%";

function Bar({ label, done, total, text, tone }: {
  label: string; done: number; total: number; text: string; tone: "analyst" | "options";
}) {
  return (
    <div className="scan-bar">
      <div className="scan-bar-head"><span>{label}</span><span className="scan-bar-text">{text}</span></div>
      <div className="scan-bar-track" role="progressbar" aria-label={`${label}進度`}
           aria-valuemin={0} aria-valuemax={total} aria-valuenow={Math.min(done, total)}>
        <div className={`scan-bar-fill scan-bar-${tone}`} style={{ width: pct(done, total) }} />
      </div>
    </div>
  );
}

function Stat({ value, label }: { value: string; label: string }) {
  return <div className="scan-stat"><strong>{value}</strong><span>{label}</span></div>;
}

export default function ScanPanel({ scan }: { scan: UseScan }) {
  const [confirm, setConfirm] = useState<Confirm>(null);
  const { load, driving, notice, receivedAt } = scan;
  const now = useTick(driving);

  if (load.state === "loading") {
    return <section className="card scan-panel" aria-label="掃描進度"><p className="caption">載入中……</p></section>;
  }
  if (load.state === "error") {
    return (
      <section className="card scan-panel" aria-label="掃描進度">
        <div className="notice error" role="alert">{load.message}</div>
      </section>
    );
  }

  const { data } = load;
  const open = data.scan;                       // 未完成（running／interrupted）的掃描
  const last = data.last_published;
  const running = open !== null && open.status === "running";
  const phase = open !== null ? scanPhase(open) : null;
  const autonomous = phase !== null && isAutonomous(phase);          // 背景任務自己在往前走
  const stopped = phase !== null && needsPerson(phase);              // 等人按「繼續」
  const view = open !== null ? phaseView(open) : null;
  const exhausted = budgetExhaustedText(data.budget, autonomous);
  const blocked = driving || data.budget.over_budget || !data.source.configured;
  const elapsed = open !== null
    ? open.elapsed_seconds + (driving && receivedAt !== null ? (now - receivedAt) / 1000 : 0)
    : 0;
  const w = open?.work;
  // 背景任務在等額度／限流：把兩種工作各自的原因與「自動續跑」時間列出來；其餘（前端驅動／舊版中斷）沿用中斷提示。
  const waitLines = open !== null && autonomous
    ? [
      ...(open.work?.analyst.block ? [blockText("analyst", open.work.analyst.block, true)] : []),
      ...(open.work?.options.block ? [blockText("options", open.work.options.block, true)] : []),
    ] : [];
  const alert = open !== null && !autonomous ? interruptAlert(open) : null;
  const legacy = open !== null && open.legacy === true && open.v2 !== true;

  // 兩條進度與三個數字：進行中／中斷看這次掃描；沒有未完成的掃描看上次完成的那一次。
  const shown = open ?? last;
  const m = shown?.metrics;
  const analystDone = w?.analyst.done ?? m?.analyst.done ?? 0;
  const analystTotal = w?.analyst.total ?? m?.analyst.total ?? 0;
  const optDone = w?.options.valid ?? m?.options.valid ?? 0;
  const optTotal = w?.options.selected ?? m?.options.items_total ?? 0;
  const stats = open !== null
    ? [
      { value: String(open.published?.strategies ?? 0), label: "已發布成果（檔）" },
      { value: String(open.pending ?? 0), label: "尚待處理（檔）" },
      { value: `${Math.round(data.budget.used)} / ${Math.round(data.budget.budget)}`, label: "今日額度（秒）" },
    ]
    : (m !== undefined && last !== null
      ? (() => {
        const f = finishedStats(m);
        return [
          { value: String(f.valid), label: "有效成果（檔）" },
          { value: String(f.none), label: "無合格策略" },
          { value: String(f.failed), label: "更新失敗（保留舊）" },
        ];
      })()
      : []);

  const note = open === null
    ? (last !== null ? "要再更新行情請按「刷新行情」；行情不會自動更新。" : null)
    : open.trigger === "auto"
      ? "系統依排程更新分析師資料中；按「刷新行情」會先停止這次更新。"
    : legacy
      ? "這是先前版本留下的掃描：按「繼續」會一次轉換，已完成的不重抓，之後改由背景接續。"
      : open.converted_from
        ? "已接續上次進度，先前完成的檔數不重抓。"
        : phase === "background_running" ? "完成一檔就先顯示一檔。"
          : phase === "client_running" ? "完成一檔就先顯示一檔；請保持此頁開啟。" : null;

  return (
    <section className="card scan-panel" aria-label="掃描進度">
      <div className="scan-head">
        <span className={`scan-dot scan-dot-${open === null ? "done"
          : view?.tone === "stop" ? "stop" : view?.tone === "wait" ? "wait" : "run"}`}
              aria-hidden="true" />
        <strong className="scan-title">{scanTitle(open, last !== null)}</strong>
        <span className="caption scan-sub">
          {open !== null
            ? `${formatInstant(open.started_at)} 開始${running ? `・已經過 ${formatElapsed(elapsed)}` : ""}`
            : (last?.published_at ? `${formatInstant(last.published_at)} 完成` : "")}
          {running && !driving && phase === "client_running" ? "・另一個分頁或裝置正在進行" : ""}
        </span>
      </div>

      {shown !== null && shown !== undefined && (
        <div className="scan-bars">
          <Bar label="分析師資料" tone="analyst" done={analystDone} total={analystTotal}
               text={`${analystDone} / ${analystTotal} 檔`} />
          <Bar label="選擇權分析" tone="options" done={optDone} total={optTotal}
               text={`${optDone} / ${optTotal} 檔入選`} />
        </div>
      )}
      {stats.length > 0 && (
        <div className="scan-stats" aria-label="掃描成果">
          {stats.map((s) => <Stat key={s.label} {...s} />)}
        </div>
      )}

      {legacy && open !== null && <p className="scan-line">{progressText(open)}</p>}
      {open !== null && view?.detail && (
        <div className={`notice scan-phase ${stopped ? "warn" : ""}`} role="status">
          <strong>{view.title}</strong>
          <span>{view.detail}</span>
          {waitLines.map((line) => <span key={line} className="scan-wait-line">{line}</span>)}
        </div>
      )}
      {alert !== null && (
        <div className="notice warn scan-alert" role="status">
          <strong>{alert.title}</strong>
          <span>{alert.detail}</span>
        </div>
      )}
      {open !== null && coolingText(open) && <p className="caption">{coolingText(open)}</p>}
      {exhausted && <p className="caption scan-exhausted" role="note">{exhausted}</p>}
      {!data.source.configured && (
        <p className="caption" role="note">尚未設定分析師資料來源，無法掃描。</p>
      )}
      {notice && <div className="notice warn" role="status">{notice}</div>}
      {note && <p className="caption scan-note">{note}</p>}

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
          {open !== null && !driving && autonomous && (
            <>
              <button type="button" className="pbtn line" onClick={() => scan.pause()}>暫停</button>
              <button type="button" className="pbtn line"
                      onClick={() => setConfirm("abandon")}>放棄這次掃描</button>
            </>
          )}
          {open !== null && !driving && !autonomous && (
            <>
              <button type="button" className="pbtn" disabled={blocked}
                      onClick={() => scan.resume()}>{continueLabel(open)}</button>
              <button type="button" className="pbtn line" disabled={driving}
                      onClick={() => setConfirm("abandon")}>放棄這次掃描</button>
            </>
          )}
          {driving && (
            <>
              <button type="button" className="pbtn" disabled>掃描進行中……</button>
              <button type="button" className="pbtn line" onClick={() => scan.pause()}>暫停</button>
            </>
          )}
        </div>
      )}

      <p className="caption scan-budget">{budgetText(data.budget)}</p>
      {open === null && last && (
        <p className="caption scan-last">
          上次完成：{formatInstant(last.published_at)}
          （{last.banner ? BANNER_TITLES[last.banner.kind] : "—"}）
          <br />{ratesText(last.metrics)}
        </p>
      )}
    </section>
  );
}

/**
 * 頁首的「刷新行情」（UX-02／#475；全頁只有這一顆）。停用時把原因寫在按鈕下面（`aria-describedby`）。
 * 休市先提醒（只提醒，仍可繼續）：`onClosedMarket` 通知頁面顯示 `ClosedMarketConfirm`；`market_open`
 * 看不出來時不打擾。
 */
export function RefreshAllButton({ scan, onClosedMarket, describedBy }: {
  scan: UseScan; onClosedMarket: () => void; describedBy?: string;
}) {
  const { load, driving } = scan;
  const data = load.state === "ok" ? load.data : null;
  const reason = data !== null ? refreshAllBlockReason(data, driving) : null;
  const disabled = data === null || reason !== null;
  return (
    <button type="button" className="pbtn opp-refresh-all" disabled={disabled}
            aria-describedby={reason !== null ? describedBy : undefined}
            onClick={() => {
              if (data === null) return;
              if (data.market_open === false) onClosedMarket();
              else scan.start("all");
            }}>刷新行情</button>
  );
}

/** 「刷新行情」停用的原因（沒有停用就不顯示）。 */
export function RefreshAllReason({ scan, id }: { scan: UseScan; id: string }) {
  const { load, driving } = scan;
  const reason = load.state === "ok" ? refreshAllBlockReason(load.data, driving) : null;
  if (reason === null) return null;
  return <p id={id} className="caption opp-refresh-why" role="note">{reason}</p>;
}

/** 休市提醒：只提醒，仍可繼續（從頁首「刷新行情」開始時）。 */
export function ClosedMarketConfirm({ onStart, onCancel }: { onStart: () => void; onCancel: () => void }) {
  return (
    <div className="notice warn scan-confirm" role="alertdialog" aria-label="休市提醒">
      <p>{CLOSED_MARKET_REMINDER}</p>
      <div className="scan-actions">
        <button type="button" className="pbtn sm" onClick={onStart}>仍要開始</button>
        <button type="button" className="pbtn sm line" onClick={onCancel}>先不要</button>
      </div>
    </div>
  );
}

/** 「我的關注」群組標題右側的小按鈕：只掃我的關注（scope = watch）；掃描進行中或已有未完成掃描時停用。 */
export function WatchScanButton({ scan }: { scan: UseScan }) {
  const { load, driving } = scan;
  if (load.state !== "ok" || !load.data.source.configured) return null;
  const blocking = load.data.scan !== null && load.data.scan.trigger !== "auto";   // 自動更新會讓路
  const disabled = driving || blocking || load.data.budget.over_budget;
  return (
    <button type="button" className="pbtn sm line"
            title={blocking ? "已有未完成的掃描，請先繼續或放棄" : undefined}
            disabled={disabled} onClick={() => scan.start("watch")}>刷新關注行情</button>
  );
}
