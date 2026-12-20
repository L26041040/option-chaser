/**
 * V3.1-T12（#433）：從機會存成的劇本，詳細頁顯示「機會原始推薦（保存當時）」。
 *
 * 所有數字都是保存當時機會結果的原值（後端從已發布的結果原樣複製，0 次上游請求、0 次重新計算），
 * 這裡只負責顯示，不算任何金融數字。原始推薦永久獨立保存：重新分析或修改劇本都不覆蓋它。
 * 機會只存精簡結果（唯一基準到期日），缺少的完整計算機分析照實寫「尚未產生」，不偽造。
 */
import { formatLegs, type ScenarioOrigin } from "./api";
import { costAndMaxLoss } from "./contractUnits";
import { formatInstant, timeRows } from "./dataTimes";
import { strategyLabel } from "./detail";
import { formatReturn, money } from "./scenarios";

export const ORIGIN_TITLE = "分析師原始推薦（保存當時）";
export const ORIGIN_MODIFIED = "劇本條件已修改";
/** 劇本庫卡片上的短標。 */
export const ORIGIN_TAG = "來自分析師";
export const FULL_ANALYSIS_PENDING =
  "完整分析尚未產生，按「重新整理」執行完整計算機分析";

/** 「比錨點早／晚 N 天」（天數差由後端算好）。 */
function gapText(gap: number | null | undefined): string {
  if (gap === null || gap === undefined) return "";
  if (gap === 0) return "（與 12 個月錨點同日）";
  return gap < 0 ? `（比 12 個月錨點早 ${-gap} 天）` : `（比 12 個月錨點晚 ${gap} 天）`;
}

export default function OriginRecommendation({
  origin, modified, hasFullAnalysis,
}: {
  origin: ScenarioOrigin;
  modified: boolean;
  hasFullAnalysis: boolean;
}) {
  const rec = origin.recommendation;
  const units = costAndMaxLoss(rec);
  const rows: { label: string; value: string }[] = [
    { label: "策略", value: `${strategyLabel(rec.subtype)} ${formatLegs(rec.legs)}` },
    { label: "基準到期日", value: `${rec.expiry}${gapText(rec.gap_days)}` },
    { label: "目標價成立時報酬", value: formatReturn(rec.target_return) },
    { label: "成本", value: `${money(units.cost.perContract)}／口（${money(units.cost.perShare)}／股）` },
    { label: "最大損失",
      value: `${money(units.maxLoss.perContract)}／口（${money(units.maxLoss.perShare)}／股）` },
    { label: "損益兩平", value: rec.breakeven === null ? "—" : money(rec.breakeven) },
    { label: "當時劇本條件",
      value: `目標 ${money(origin.scenario.target_price)} · ${origin.scenario.target_month}` },
    { label: "分析師共識",
      value: `平均 ${money(rec.consensus.mean)} · ${rec.consensus.n_analysts} 家（共識日 ${rec.consensus.as_of}）` },
    { label: "共識版本", value: origin.consensus_snapshot_id ?? "未知（舊資料）" },
    ...timeRows({
      target_published_latest: origin.times.target_published_latest ?? null,
      target_published_median: origin.times.target_published_median ?? null,
      spot_time: origin.times.spot_time ?? null,
      option_quote_time: origin.times.option_quote_time ?? null,
      fetched_at: origin.times.fetched_at ?? null,
      computed_at: origin.times.computed_at ?? null,
    }),
    { label: "保存時間", value: formatInstant(origin.saved_at) },
  ];
  return (
    <section className="card origin-recommendation" aria-label={ORIGIN_TITLE}>
      <h2 className="caption">{ORIGIN_TITLE}</h2>
      <p className="origin-scope">
        <span className="tag">{origin.scope_label}</span>
        {modified && <span className="tag warn">{ORIGIN_MODIFIED}</span>}
      </p>
      {modified && (
        <p className="caption">
          下方是保存當時的原始推薦，不會因修改劇本或重新分析而被覆蓋；目前條件的結果請按「重新整理」。
        </p>
      )}
      <dl className="origin-rows">
        {rows.map((r) => (
          <div key={r.label} className="origin-row">
            <dt>{r.label}</dt>
            <dd>{r.value}</dd>
          </div>
        ))}
      </dl>
      {!hasFullAnalysis && (
        <p className="caption origin-pending">
          {FULL_ANALYSIS_PENDING}。
        </p>
      )}
    </section>
  );
}
