/**
 * 個股共識詳細資料（LIVE-T2／#399 起）。V3.1-T16（#437）起直接放在機會頁排行榜展開的**第一層**
 * （`ConsensusFirstLevel`），取消原本「完整共識資料」那一次額外點擊與第二個端點呼叫：資料隨
 * 排行榜展開明細同一個回應送來（同一個已發布版本、同一次一致性讀取）。
 *
 * 讓使用者看到共識是怎麼算出來的——目前有效的個別券商目標價（原始值、發布日、分割換算後的值、
 * 前次目標價）、平均／標準差／分析師分歧率／分歧度歷史排序（PR 簡稱＋白話）、最低／平均／最高、
 * 近 90 天更新、Yahoo 自家共識對照、60 個月分歧率 Trend Chart、資料不足或不符合條件的具體原因。
 * 數字全是後端原值，這裡只格式化。全部用直排清單（不用寬表格），手機寬度下不出現水平捲動。
 */
import {
  type ConsensusEffectiveTarget,
  type ConsensusItem,
  type OpportunityConsensusDetail,
} from "./api";
import DispersionTrend from "./DispersionTrend";
import { PR_HISTORY_EXPLAINER, prInputFromPercentileMax, prLabel, prSentence } from "./dispersionRank";
import MetricInfo from "./MetricInfo";
import type { MetricHelpKey } from "./metricHelp";
import { gateFailureReasons, ratioPct, reasonText, STATUS_LABELS } from "./opportunity";
import { money } from "./scenarios";
import { priceText, upsideText } from "./targetUpside";

/**
 * V3.1-T16（#437）：機會頁展開第一層（不再收在「完整共識資料」第二層）——共識數值與 PR 白話、
 * 最低／平均／最高、近 90 天更新、Yahoo 自家共識對照、個別券商目標價、60 個月 Trend Chart。
 * 全部是後端同一個已發布版本的原值，這裡只格式化（前端不另算）。
 */
export function ConsensusFirstLevel({ data }: { data: OpportunityConsensusDetail }) {
  const item = data.item;
  if (item === null) {
    return <p className="caption">{data.message ?? "沒有這一檔的共識資料"}</p>;
  }
  return (
    <>
      <Facts item={item} data={data} />
      <p className="caption opp-pr-sentence">{prSentence(item.percentile, item.status)}</p>
      <FactsNote />
      <Why item={item} thresholds={data.thresholds} />
      <RangeAndFresh data={data} />
      <CrossCheck data={data} />
      {data.detail_available ? (
        <>
          <Effective rows={data.effective} />
          <div className="opp-detail-block">
            <h3 className="opp-detail-title">60 個月分析師分歧率</h3>
            <DispersionTrend
              series={data.series}
              current={{ dispersion: item.dispersion, as_of: item.as_of }}
              dispersionMaxPct={data.thresholds.dispersion_max}
              prThreshold={data.pr_threshold ?? null}
              prMin={prInputFromPercentileMax(data.thresholds.percentile_max)} />
          </div>
        </>
      ) : (
        <p className="caption">明細尚未產生：下一次共識更新後才有個別券商與每月序列。</p>
      )}
    </>
  );
}

function RangeAndFresh({ data }: { data: OpportunityConsensusDetail }) {
  const r = data.range;
  const f = data.fresh;
  if (!r && !f) return null;
  return (
    <ul className="opp-detail-facts" aria-label="目標價範圍與近期更新">
      {r && <Fact label="最低目標價" value={moneyOrDash(r.low)} />}
      {r && <Fact label="平均目標價" value={moneyOrDash(r.mean)} />}
      {r && <Fact label="最高目標價" value={moneyOrDash(r.high)} />}
      {f && (
        <Fact label={`近 ${f.days} 天更新`}
              value={f.count === null || f.share === null ? "—"
                : `${f.count} / ${f.total} 家（${Math.round(f.share * 100)}%）`} />
      )}
    </ul>
  );
}

function CrossCheck({ data }: { data: OpportunityConsensusDetail }) {
  const c = data.cross_check;
  if (c === undefined) return null;
  return (
    <div className="opp-detail-block opp-cross-check">
      <h3 className="opp-detail-title">Yahoo 自家共識對照</h3>
      {c === null ? (
        <p className="caption">這一版資料沒有 Yahoo 公布的共識數字。</p>
      ) : (
        <>
          <ul className="opp-detail-facts" aria-label="Yahoo 自家共識對照">
            <Fact label="本系統（逐券商平均）"
                  value={`${moneyOrDash(c.ours_mean)} · ${c.ours_n} 家`} />
            <Fact label="Yahoo 公布"
                  value={`${moneyOrDash(c.yahoo_mean)} · ${c.yahoo_n ?? "—"} 位分析師`} />
            <Fact label="差異（本系統 − Yahoo）"
                  value={c.diff === null ? "—"
                    : `${c.diff >= 0 ? "+" : "−"}${money(Math.abs(c.diff))}`
                      + (c.diff_pct === null ? "" : `（${c.diff_pct >= 0 ? "+" : ""}${c.diff_pct.toFixed(2)}%）`)} />
          </ul>
          <p className="caption">{c.note}</p>
        </>
      )}
    </div>
  );
}

function Fact({ label, value, help }: { label: string; value: string; help?: MetricHelpKey }) {
  return (
    <li>
      <span className="opp-detail-label-row">
        <span className="opp-detail-label">{label}</span>
        {help && <MetricInfo metric={help} />}
      </span>
      <strong className="num">{value}</strong>
    </li>
  );
}

const moneyOrDash = (x: number | null) => (x === null ? "—" : money(x));

function Facts({ item, data }: { item: ConsensusItem; data: OpportunityConsensusDetail }) {
  const months = data.detail_available ? data.series.length : null;
  return (
    <ul className="opp-detail-facts" aria-label="共識數值">
      <Fact label="平均目標價" value={moneyOrDash(item.mean)} help="meanTarget" />
      <Fact label="目前股價" value={priceText(item)} help="currentPrice" />
      <Fact label="目標漲跌幅" value={upsideText(item)} help="targetUpside" />
      <Fact label="標準差" value={moneyOrDash(item.stdev)} />
      <Fact label="分析師分歧率（標準差 ÷ 平均）" value={ratioPct(item.dispersion)}
            help="dispersionRate" />
      <Fact label="分歧度歷史排序" value={prLabel(item.percentile)} help="dispersionRank" />
      <Fact
        label="合格歷史點"
        value={months === null ? `${item.history_points}` : `${item.history_points} / ${months} 個月`}
      />
      <Fact label="有效券商數" value={`${item.n_analysts}`} help="validBrokerCount" />
      <Fact label="資料日期" value={item.as_of ?? "—"} help="dataDate" />
    </ul>
  );
}

function FactsNote() {
  return <p className="caption">{PR_HISTORY_EXPLAINER}</p>;
}

function Why({
  item, thresholds,
}: {
  item: ConsensusItem;
  thresholds: OpportunityConsensusDetail["thresholds"];
}) {
  if (item.gate.selected) return null;
  if (item.status !== "ok") {
    return (
      <div className="opp-detail-why">
        <p className="caption">
          {item.no_coverage
            ? `${STATUS_LABELS.no_coverage}：這檔股票沒有任何分析師資料，無法判斷是否符合條件（不是更新失敗，不會重試）。`
            : `${STATUS_LABELS[item.status] ?? item.status}：資料不足，無法判斷是否符合條件。`}
        </p>
        <ul className="opp-reasons" aria-label="資料不足的原因">
          {item.reasons.map((r, i) => <li key={i}>{reasonText(r)}</li>)}
        </ul>
      </div>
    );
  }
  return (
    <div className="opp-detail-why">
      <p className="caption">不符合條件：</p>
      <ul className="opp-reasons" aria-label="不符合條件的原因">
        {gateFailureReasons(item, thresholds).map((r, i) => <li key={i}>{r}</li>)}
      </ul>
    </div>
  );
}

const sameValue = (a: number, b: number) => Math.abs(a - b) < 1e-9;

function Effective({ rows }: { rows: ConsensusEffectiveTarget[] }) {
  return (
    <div className="opp-detail-block">
      <h3 className="opp-detail-title">有效目標價（{rows.length} 位）</h3>
      <ul className="opp-detail-targets" aria-label={`有效目標價（${rows.length} 位）`}>
        {rows.map((e) => (
          <li key={e.analyst_key} aria-label={e.firm}>
            <span className="opp-detail-firm">{e.firm}</span>
            <strong className="num">{money(e.target_price)}</strong>
            {!sameValue(e.target_price, e.adjusted_price) && (
              <span className="num">分割換算後 {money(e.adjusted_price)}</span>
            )}
            <span className="row-note">
              {e.published_on}
              {e.action ? ` · ${e.action}` : ""}
              {e.prior_target !== null ? ` · 前次目標價 ${money(e.prior_target)}` : ""}
            </span>
          </li>
        ))}
      </ul>
    </div>
  );
}
