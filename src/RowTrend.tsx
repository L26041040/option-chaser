/**
 * 排行榜列上的精簡 Trend Chart 與列操作（V3.3-C／#449）。
 *
 * - `RowTrendChart`：沿用既有 `DispersionTrend`（精簡模式）——X 軸月份、Y 軸分歧率、歷史曲線、目前分歧率、絕對門檻線、
 *   PR 對應門檻線、缺月斷線、互動讀數；數值與門檻線一律來自後端（隨排行榜同一次回應批次帶回），前端只畫。
 *   **版本一致**：這一列的圖只在圖的版本（`snapshot_id`）與這一列已發布的共識是同一個版本時才畫；不一致寧可說
 *   「走勢圖更新中」，不拿舊版圖配新版數字。
 * - `WatchStar`：加入／移出我的關注。放在列上、但**不在展開按鈕裡面**；在圖上點擊、滑動、按鍵或按操作都不會展開這一列。
 */
import { useEffect, useState } from "react";

import type { LeaderboardEntry, RowTrend } from "./api";
import DispersionTrend from "./DispersionTrend";
import { prInputFromPercentileMax } from "./dispersionRank";
import type { RowActions } from "./opportunityText";

/** 桌面表格版面（≥ 1240px）用較窄的圖；手機與較窄的桌面用整列寬。 */
export const WIDE_QUERY = "(min-width: 1240px)";
const SIZE_NARROW = { width: 320, height: 112 };
const SIZE_WIDE = { width: 200, height: 56 };

function useWide(): boolean {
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

/** 這一列已發布共識的版本識別（圖要與它同一版）。 */
export function entryConsensusVersion(entry: LeaderboardEntry): string | null {
  return entry.published_snapshot_id ?? entry.consensus?.snapshot_id ?? null;
}

export function RowTrendChart({ entry, trend, thresholds }: {
  entry: LeaderboardEntry;
  trend: RowTrend | undefined;
  thresholds: { percentile_max: number; dispersion_max: number } | undefined;
}) {
  const wide = useWide();
  const version = entryConsensusVersion(entry);
  if (version === null || entry.consensus?.unpublished_as_of) {
    return <p className="lb-trend-empty">尚未發布共識</p>;
  }
  if (trend === undefined || thresholds === undefined) {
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
      current={trend.current}
      dispersionMaxPct={thresholds.dispersion_max}
      prThreshold={trend.pr_threshold}
      prMin={prInputFromPercentileMax(thresholds.percentile_max)} />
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
