/**
 * 分析師排行榜的排序控制（V3.5／#495）：排序指標（達標報酬／每口成本／最大損失）＋依哪一類策略排序
 * （Call / Put｜Spread，點目前這一類切換升降冪）。樣式與劇本庫的排序控制一致。只改本機偏好，不寫任何設定。
 */
import { BOARD_LABELS } from "./opportunityText";
import { useWide } from "./RowTrend";
import { SortArrow } from "./LibraryReturns";
import {
  defaultDirection, nextSort, type ReturnFamily, type SortMetric, type SortPreference,
} from "./sortPreference";

const METRICS: { id: SortMetric; label: string; short: string }[] = [
  { id: "return", label: "達標報酬", short: "報酬" },
  { id: "cost", label: "每口成本", short: "成本" },
  { id: "max_loss", label: "最大損失", short: "最大損失" },
];

/** 排序指標下拉（排行榜標題列右側）：換指標時方向回到該指標的預設。 */
export function SortMetricSelect({ pref, onChange }: {
  pref: SortPreference;
  onChange: (next: SortPreference) => void;
}) {
  return (
    <label className="lb-sort-metric">
      <span className="lb-sort-metric-lab">排序指標</span>
      <select className="settings-select" value={pref.metric}
              onChange={(e) => {
                const next = e.target.value as SortMetric;
                onChange({ family: pref.family, metric: next, direction: defaultDirection(next) });
              }}>
        {METRICS.map((m) => <option key={m.id} value={m.id}>{m.label}</option>)}
      </select>
    </label>
  );
}

/** 標題列下面：依哪一類策略排序（窄版面的兩顆鈕；桌面表格版面的鈕是欄位標題 `ColumnHeads`）＋一句目前的依據。 */
export default function LeaderboardSort({ pref, families, onChange }: {
  pref: SortPreference;
  /** 全域政策啟用的策略類型。 */
  families: readonly string[];
  onChange: (next: SortPreference) => void;
}) {
  const wide = useWide();
  const metric = METRICS.find((m) => m.id === pref.metric) ?? METRICS[0];
  const order = pref.direction === "desc" ? "由高到低" : "由低到高";
  return (
    <div className="lb-sort">
      {!wide && (
        <div className="seg" role="group" aria-label="排序依據的策略類型">
          {(families as ReturnFamily[]).map((f) => {
            const on = pref.family === f;
            return (
              <button key={f} type="button" className={on ? "on" : ""} aria-pressed={on}
                      data-direction={on ? pref.direction : undefined}
                      onClick={() => onChange(nextSort(pref, f))}>
                {BOARD_LABELS[f] ?? f} {metric.short}
                {on && <> <SortArrow direction={pref.direction} /></>}
              </button>
            );
          })}
        </div>
      )}
      <p className="caption lb-summary">
        依 {BOARD_LABELS[pref.family] ?? pref.family} 的{metric.label}{order}排序
        {pref.metric !== "return" && ` · 各策略報酬下方金額為${metric.label}`}
      </p>
    </div>
  );
}
