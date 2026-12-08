/**
 * 手動掃描的前端狀態（V3.1-T8／#425；V3.2 #444）。
 *
 * - 進頁只讀一次 `GET /api/opportunity/scan`（只讀資料庫，0 次上游請求）。
 * - 「刷新全部」／「繼續上次掃描」＝使用者手動按：依回應一批一批往下做（沿用「更新分析師資料」
 *   的既有續跑模式），直到發布、中斷或錯誤。**沒有計時器自動重跑、沒有自動恢復**：中斷後只由使用者
 *   手動繼續；關閉或離開頁面就停止送請求（伺服器看到進度停了，把掃描標為中斷、進度保留）。
 * - 只有「別的分頁／裝置正在跑」（進頁時看到 `running` 卻不是這個前端在驅動）才輪詢狀態——
 *   輪詢只讀資料庫，不打上游；沒有別人在跑就不輪詢。
 * - V3.2（#443／#444）：成果逐檔發布，所以每一批回應之後、只要「已發布成果」變了就通知頁面重讀排行榜
 *   （`onUpdate`；只讀資料庫，不觸發任何行情請求），不必等整輪走完。別的分頁／裝置在跑時，輪詢到
 *   已發布成果變了也一樣由頁面重讀。
 */
import { useCallback, useEffect, useRef, useState } from "react";

import {
  abandonScan,
  continueScan,
  getScanState,
  startScan,
  type ScanBatchResponse,
  type ScanStateResponse,
  type ScanView,
} from "./api";
import { NO_PROGRESS_LIMIT, progressSignature, shownSignature } from "./scanUi";
import { statusLabel } from "./statusCatalogue";

const POLL_MS = 5000;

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
  start: (scope: "all" | "watch") => void;
  resume: () => void;
  abandonAndRestart: (scope: "all" | "watch") => void;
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

  // 別的分頁／裝置正在跑：只輪詢狀態（只讀資料庫）；沒有人在跑就不輪詢。
  const foreignRunning = load.state === "ok" && load.data.scan?.status === "running" && !driving;
  useEffect(() => {
    if (!enabled || !foreignRunning) return;
    const id = window.setInterval(() => void reload(), POLL_MS);
    return () => window.clearInterval(id);
  }, [enabled, foreignRunning, reload]);

  // 別的分頁／裝置的進度讓「已發布成果」變了：通知頁面重讀排行榜（自己驅動時由 `apply` 通知）。
  const polledSignature = load.state === "ok"
    ? shownSignature(load.data.scan, load.data.last_published) : "";
  lastView.current = load.state === "ok" ? load.data.last_published : lastView.current;
  useEffect(() => {
    if (!enabled || driving || load.state !== "ok") return;
    if (polledSignature !== lastPublished.current) {
      const first = lastPublished.current === "";
      lastPublished.current = polledSignature;
      if (!first) updated.current?.();
    }
  }, [enabled, driving, load.state, polledSignature]);

  /** 套用一批的回應；回傳這一批是否已通知頁面重讀排行榜（已發布成果有變）。 */
  const apply = useCallback((resp: ScanBatchResponse): boolean => {
    if (!alive.current) return false;
    setReceivedAt(Date.now());
    const sig = shownSignature(resp.scan, lastView.current);
    const changed = sig !== lastPublished.current;
    if (changed) {
      lastPublished.current = sig;
      updated.current?.();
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
  }, []);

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
      while (alive.current && !c.signal.aborted && !resp.done && !resp.stopped_reason
             && resp.scan !== null && resp.scan.status === "running") {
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
  }, [apply, reload]);

  const start = useCallback((scope: "all" | "watch") => {
    void drive((signal) => startScan(scope, undefined, signal));
  }, [drive]);

  const resume = useCallback(() => {
    if (load.state !== "ok" || load.data.scan === null) return;
    const id = load.data.scan.scan_id;
    void drive((signal) => continueScan(id, signal));
  }, [drive, load]);

  const abandonAndRestart = useCallback((scope: "all" | "watch") => {
    if (load.state !== "ok" || load.data.scan === null) return;
    const id = load.data.scan.scan_id;
    void drive((signal) => startScan(scope, id, signal));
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

  return { load, driving, notice, receivedAt, start, resume, abandonAndRestart, abandon };
}
