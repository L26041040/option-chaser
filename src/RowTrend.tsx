/**
 * 排行榜列上的精簡 Trend Chart 與列操作（V3.3-C／#449）。
 *
 * - `RowTrendChart`：沿用既有 `DispersionTrend`（精簡模式）——X 軸月份、Y 軸分歧率、歷史曲線、目前分歧率、缺月斷線、
 *   互動讀數；**沒有任何入選門檻線**（FINAL-C3／#466）；數值一律來自後端（隨排行榜同一次回應批次帶回），前端只畫。
 *   **版本一致**：這一列的圖只在圖的版本（`snapshot_id`）與這一列已發布的共識是同一個版本時才畫；不一致寧可說
 *   「走勢圖更新中」，不拿舊版圖配新版數字。
 * - `WatchStar`：加入／移出我的關注。放在列上、但**不在展開按鈕裡面**；在圖上點擊、滑動、按鍵或按操作都不會展開這一列。
 */
import { useEffect, useRef, useState } from "react";

import type { LeaderboardEntry, RowTrend } from "./api";
import DispersionTrend, { TREND_MINI_SIZE, type TrendReadout } from "./DispersionTrend";
import type { RowActions } from "./opportunityText";

/** 桌面表格版面（≥ 1240px）用較窄的圖；手機與較窄的桌面用整列寬。 */
export const WIDE_QUERY = "(min-width: 1240px)";
const SIZE_NARROW = { width: 320, height: 112 };
const SIZE_WIDE = { width: 200, height: 56 };

export function useWide(): boolean {
  const query = () => typeof window !== "undefined" && typeof window.matchMedia === "function"
    && window.matchMedia(WIDE_QUERY).matches;
  const [wide, setWide] = useState(query);
  useEffect(() => {
    if (typeof window === "undefined" || typeof window.matchMedia !== "function") return;
    const mq = window.matchMedia(WIDE_QUERY);
    const on = () => setWide(mq.matches);
    on();
    mq.addEventListener?.("change", on);
    return () => mq.removeEventListener?.("change", on);
  }, []);
  return wide;
}

/** 量容器的實際寬度（像素）：迷你走勢的 viewBox 寬度＝容器寬度，文字大小與高度（64 px）不隨手機寬度縮放。 */
function useWidth(fallback: number) {
  const ref = useRef<HTMLDivElement>(null);
  const [w, setW] = useState(fallback);
  useEffect(() => {
    const el = ref.current;
    if (el === null) return;
    const read = () => {
      const width = Math.round(el.getBoundingClientRect().width);
      if (width > 0) setW(width);
    };
    read();
    if (typeof ResizeObserver === "undefined") return;
    const ro = new ResizeObserver(read);
    ro.observe(el);
    return () => ro.disconnect();
  }, []);
  return [ref, w] as const;
}

/** 這一列已發布共識的版本識別（圖要與它同一版）。 */
export function entryConsensusVersion(entry: LeaderboardEntry): string | null {
  return entry.published_snapshot_id ?? entry.consensus?.snapshot_id ?? null;
}

/** 手機收合卡片的迷你走勢（UX-02／#475）：整列寬 × 64 px，沒有外框、圖例與說明列；觸控讀數交給卡片第二列右側。 */
export function MiniTrendChart({ entry, trend, onReadout }: {
  entry: LeaderboardEntry;
  trend: RowTrend | undefined;
  onReadout?: (r: TrendReadout | null) => void;
}) {
  const [ref, width] = useWidth(TREND_MINI_SIZE.width);
  const version = entryConsensusVersion(entry);
  let body: React.ReactNode;
  if (version === null || entry.consensus?.unpublished_as_of) {
    body = <p className="lb-trend-empty">尚未發布共識</p>;
  } else if (trend === undefined) {
    body = <p className="lb-trend-empty">走勢圖尚未產生</p>;
  } else if (trend.snapshot_id !== version) {
    body = <p className="lb-trend-empty" role="status">走勢圖更新中</p>;
  } else {
    body = (
      <DispersionTrend compact mini size={{ width, height: TREND_MINI_SIZE.height }}
                       series={trend.series} current={trend.current} onReadout={onReadout} />
    );
  }
  return <div ref={ref} className="lb-mini-trend">{body}</div>;
}

export function RowTrendChart({ entry, trend }: {
  entry: LeaderboardEntry;
  trend: RowTrend | undefined;
}) {
  const wide = useWide();
  const version = entryConsensusVersion(entry);
  if (version === null || entry.consensus?.unpublished_as_of) {
    return <p className="lb-trend-empty">尚未發布共識</p>;
  }
  if (trend === undefined) {
    return <p className="lb-trend-empty">走勢圖尚未產生</p>;
  }
  if (trend.snapshot_id !== version) {
    return <p className="lb-trend-empty" role="status">走勢圖更新中</p>;
  }
  return (
    <DispersionTrend
      compact
      size={wide ? SIZE_WIDE : SIZE_NARROW}
      series={trend.series}
      current={trend.current} />
  );
}

export function WatchStar({ symbol, actions }: { symbol: string; actions: RowActions }) {
  if (!actions.onToggleWatch) return null;
  const watched = actions.watched?.(symbol) ?? false;
  return (
    <button type="button" className="pbtn sm line lb-star" aria-pressed={watched}
            aria-label={watched ? `把 ${symbol} 移出我的關注` : `把 ${symbol} 加入我的關注`}
            onClick={() => actions.onToggleWatch!(symbol)}>
      {watched ? "★ 已關注" : "☆ 加入關注"}
    </button>
  );
}
