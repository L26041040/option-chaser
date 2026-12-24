/**
 * 手動掃描的前端狀態（V3.1-T8／#425；V3.2 #444）。
 *
 * - 進頁只讀一次 `GET /api/opportunity/scan`（只讀資料庫，0 次上游請求）。
 * - V3.4-A（#452）：「刷新行情」／「繼續上次掃描」＝使用者手動**啟動**；之後由後端的背景任務持續推進
 *   （離開頁面、關閉瀏覽器都繼續；額度恢復、限流解除後自動續跑）。**前端不再負責維持掃描運作**，只負責
 *   啟動、暫停、繼續、放棄與顯示進度。回應的 `scan.driver === "background"` 時，按下之後就只輪詢狀態。
 * - 沒有可用的 Queue 時後端回 `driver: "client"`：退回 V3.3 的做法——依回應一批一批往下做，離開頁面就
 *   停止（伺服器看到進度停了，把掃描標為中斷、進度保留），中斷後由使用者手動繼續。
 * - 背景任務在推進時（或別的分頁／裝置在驅動時）輪詢狀態——只讀資料庫、0 上游；頁面隱藏時不輪詢，
 *   回到前景立刻讀一次；沒有人在推進（暫停、異常中斷、完成）就不輪詢。
 * - V3.2（#443／#444）：成果逐檔發布，所以每一批回應之後、只要「已發布成果」變了就通知頁面重讀排行榜
 *   （`onUpdate`；只讀資料庫，不觸發任何行情請求），不必等整輪走完。別的分頁／裝置在跑時，輪詢到
 *   已發布成果變了也一樣由頁面重讀。
 * - DB-02（#470）：排行榜每重讀一次要從資料庫讀回數 MB，所以「成果有變」的通知**最多每 60 秒一次**
 *   （`useThrottledNotify`：前緣＋後緣，不遺漏最後一批）；掃描進度仍每 10 秒更新；掃描走完／停止時
 *   立即通知；沒有新成果不通知。
 */
import { useCallback, useEffect, useRef, useState } from "react";

import {
  abandonScan,
  continueScan,
  getScanState,
  pauseScan,
  startScan,
  type ScanMode,
  type ScanBatchResponse,
  type ScanStateResponse,
  type ScanView,
} from "./api";
import {
  NO_PROGRESS_LIMIT, isAutonomous, progressSignature, scanPhase, shownSignature,
} from "./scanUi";
import { statusLabel } from "./statusCatalogue";
import { useThrottledNotify } from "./useThrottledNotify";

/** 輪詢背景任務的間隔（只讀資料庫）：進行中 10 秒；等待額度／限流時不會有變化，放慢到 60 秒。 */
const POLL_MS = 10_000;
const WAIT_POLL_MS = 60_000;

function errorMessage(e: unknown): string {
  return e instanceof Error ? e.message : "載入失敗，請稍後再試";
}

export type ScanLoad =
  | { state: "loading" }
  | { state: "error"; message: string }
  | { state: "ok"; data: ScanStateResponse };

export interface UseScan {
  load: ScanLoad;
  /** 這個前端正在驅動掃描（逐批送請求）。 */
  driving: boolean;
  /** 最近一次停止／錯誤的說明（中斷原因、伺服器訊息）。 */
  notice: string | null;
  /** 收到最後一批回應的時間（`Date.now()`），用來讓經過時間在批與批之間持續走。 */
  receivedAt: number | null;
  start: (scope: "all" | "watch", mode?: ScanMode) => void;
  resume: () => void;
  /** V3.4-A：手動暫停背景任務（進度與已發布成果都保留）。 */
  pause: () => void;
  abandonAndRestart: (scope: "all" | "watch", mode?: ScanMode) => void;
  abandon: () => void;
}

export function useScan({ enabled, onPublished, onUpdate }: {
  enabled: boolean;
  /** 掃描走完並發布之後呼叫。 */
  onPublished: () => void;
  /** 已發布成果有變化時呼叫（每檔逐一發布）：頁面據此重讀排行榜。 */
  onUpdate?: () => void;
}): UseScan {
  const [load, setLoad] = useState<ScanLoad>({ state: "loading" });
  const [driving, setDriving] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const [receivedAt, setReceivedAt] = useState<number | null>(null);
  const alive = useRef(true);
  const controller = useRef<AbortController | null>(null);
  const drivingRef = useRef(false);
  const published = useRef(onPublished);
  published.current = onPublished;
  const updated = useRef(onUpdate);
  updated.current = onUpdate;
  const lastPublished = useRef("");
  const lastView = useRef<ScanView | null>(null);          // 上次發布完成的那份（簽章的後備）
  const throttle = useThrottledNotify(() => updated.current?.());   // 排行榜重讀的節流（DB-02）

  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
      controller.current?.abort();          // 離開頁面：不再送任何請求
    };
  }, []);

  const reload = useCallback(async (signal?: AbortSignal) => {
    try {
      const data = await getScanState(signal);
      if (alive.current) setLoad({ state: "ok", data });
    } catch (e) {
      if (alive.current && !signal?.aborted) setLoad({ state: "error", message: errorMessage(e) });
    }
  }, []);

  useEffect(() => {
    if (!enabled) return;
    const c = new AbortController();
    void reload(c.signal);
    return () => c.abort();
  }, [enabled, reload]);

  // 背景任務（或別的分頁／裝置）正在推進：只輪詢狀態（只讀資料庫）；沒有人在推進就不輪詢。
  const open = load.state === "ok" ? load.data.scan : null;
  const phase = open !== null ? scanPhase(open) : null;
  const watching = open !== null && !driving
    && ((phase !== null && isAutonomous(phase)) || open.status === "running");
  const pollMs = phase === "waiting_budget" || phase === "waiting_rate_limit" ? WAIT_POLL_MS : POLL_MS;
  useEffect(() => {
    if (!enabled || !watching) return;
    const tick = () => { if (document.visibilityState !== "hidden") void reload(); };
    const onVisible = () => { if (document.visibilityState === "visible") void reload(); };
    const id = window.setInterval(tick, pollMs);
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      window.clearInterval(id);
      document.removeEventListener("visibilitychange", onVisible);
    };
  }, [enabled, watching, pollMs, reload]);

  // 別的分頁／裝置的進度讓「已發布成果」變了：通知頁面重讀排行榜（自己驅動時由 `apply` 通知）。
  const polledSignature = load.state === "ok"
    ? shownSignature(load.data.scan, load.data.last_published) : "";
  lastView.current = load.state === "ok" ? load.data.last_published : lastView.current;
  useEffect(() => {
    if (!enabled || driving || load.state !== "ok") return;
    if (polledSignature !== lastPublished.current) {
      const first = lastPublished.current === "";
      lastPublished.current = polledSignature;
      if (!first) throttle.notify();
    }
  }, [enabled, driving, load.state, polledSignature, throttle]);

  // 沒有人在推進了（掃描走完、暫停、放棄、前端驅動結束）：待處理的重讀立即送出，使用者馬上看到最新結果。
  const live = driving || watching;
  useEffect(() => {
    if (!live) throttle.flush();
  }, [live, throttle]);

  /** 套用一批的回應；回傳這一批是否已通知頁面重讀排行榜（已發布成果有變）。 */
  const apply = useCallback((resp: ScanBatchResponse): boolean => {
    if (!alive.current) return false;
    setReceivedAt(Date.now());
    const sig = shownSignature(resp.scan, lastView.current);
    const changed = sig !== lastPublished.current;
    if (changed) {
      lastPublished.current = sig;
      throttle.notify();
      // 這一批讓掃描走完或停下來：不等節流視窗，立刻讓頁面重讀。
      if (resp.done || resp.stopped_reason || resp.scan === null || resp.scan.status !== "running") throttle.flush();
    }
    setLoad((prev) => {
      const base: ScanStateResponse = prev.state === "ok" ? prev.data : {
        scan: null, last_published: null, budget: resp.budget, market_open: resp.market_open,
        can_start: true, source: { configured: true, name: null, is_fixture: false },
      };
      const open = resp.scan !== null && resp.scan.can_continue;
      return { state: "ok", data: {
        ...base,
        scan: open ? resp.scan : null,
        last_published: resp.scan && resp.scan.published_at ? resp.scan : base.last_published,
        budget: resp.budget, market_open: resp.market_open,
        can_start: !open,
      } };
    });
    return changed;
  }, [throttle]);

  const drive = useCallback(async (first: (signal: AbortSignal) => Promise<ScanBatchResponse>) => {
    if (drivingRef.current) return;
    drivingRef.current = true;
    const c = new AbortController();
    controller.current = c;
    setDriving(true);
    setNotice(null);
    try {
      let resp = await first(c.signal);
      let notified = apply(resp);
      let same = 0;
      let signature = resp.scan ? progressSignature(resp.scan) : "";
      // 背景任務接手之後（`driver === "background"`）這裡就不再逐批送請求：伺服器自己往下做，頁面只輪詢狀態。
      while (alive.current && !c.signal.aborted && !resp.done && !resp.stopped_reason
             && resp.scan !== null && resp.scan.status === "running"
             && resp.scan.driver !== "background") {
        resp = await continueScan(resp.scan.scan_id, c.signal);
        notified = apply(resp);
        const next = resp.scan ? progressSignature(resp.scan) : "";
        same = next === signature ? same + 1 : 0;
        signature = next;
        if (same >= NO_PROGRESS_LIMIT) {
          setNotice("連續幾批都沒有進展，已先停下來；請稍後再按「繼續上次掃描」。");
          void reload();
          return;
        }
      }
      // 中斷的說明（步驟、原因、可恢復時間）由面板依掃描狀態顯示，這裡不重複；其他伺服器訊息照實顯示。
      if (resp.message && resp.scan?.status !== "interrupted") setNotice(resp.message);
      // 完成那一批若已經因為簽章變化通知過頁面，就不再重複通知（避免多讀一次排行榜）。
      if (resp.done && resp.scan !== null && resp.scan.published_at !== null && !notified) {
        throttle.cancel();                  // 這裡自己立即重讀，不再讓先前排隊的通知重複一次
        published.current();
      }
    } catch (e) {
      if (alive.current && !c.signal.aborted) {
        setNotice(errorMessage(e));
        await reload();                     // 以伺服器上的實際狀態為準（例如 409 已有未完成掃描）
      }
    } finally {
      drivingRef.current = false;
      if (alive.current) setDriving(false);
    }
  }, [apply, reload, throttle]);

  const start = useCallback((scope: "all" | "watch", mode: ScanMode = "quotes") => {
    void drive((signal) => startScan(scope, undefined, signal, mode));
  }, [drive]);

  const resume = useCallback(() => {
    if (load.state !== "ok" || load.data.scan === null) return;
    const id = load.data.scan.scan_id;
    void drive((signal) => continueScan(id, signal));
  }, [drive, load]);

  const pause = useCallback(() => {
    if (load.state !== "ok" || load.data.scan === null) return;
    const id = load.data.scan.scan_id;
    setNotice(null);
    controller.current?.abort();            // 前端驅動模式：停止送請求；背景模式：沒有進行中的請求
    void pauseScan(id).then(async () => {
      await reload();
      if (alive.current) setNotice("已手動暫停：已完成的結果都保留，按「繼續上次掃描」接續。");
    }).catch((e) => {
      if (alive.current) setNotice(errorMessage(e));
    });
  }, [load, reload]);

  const abandonAndRestart = useCallback((scope: "all" | "watch", mode: ScanMode = "quotes") => {
    if (load.state !== "ok" || load.data.scan === null) return;
    const id = load.data.scan.scan_id;
    void drive((signal) => startScan(scope, id, signal, mode));
  }, [drive, load]);

  const abandon = useCallback(() => {
    if (load.state !== "ok" || load.data.scan === null) return;
    const id = load.data.scan.scan_id;
    setNotice(null);
    void abandonScan(id).then(async () => {
      await reload();
      if (alive.current) {
        setNotice(`${statusLabel("scan_abandoned")}：已停止剩餘工作，已發布的共識與策略都保留。`);
      }
    }).catch((e) => {
      if (alive.current) setNotice(errorMessage(e));
    });
  }, [load, reload]);

  return { load, driving, notice, receivedAt, start, resume, pause, abandonAndRestart, abandon };
}
