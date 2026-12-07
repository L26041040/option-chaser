/**
 * V3.1-T17（#438，E5）：推薦策略的收益率可人工驗算明細。
 *
 * 每個數字都是共用計算機的值（後端 `opportunity_search.verify_detail()` 原樣投影 `store._candidate`），
 * 這裡**只格式化**，不寫任何成本、收益率或損益兩平公式——使用者拿表上的數字自己按計算機就能對出
 * 條件收益率（淨獲利 ÷ 成本），對不上就是資料有問題，而不是畫面另算了一份。
 *
 * 「最後成交」欄是合約最後一次成交的時間，**不是** Bid／Ask 的報價時間（選擇權報價時間另見資料時間）。
 */
import type { YieldVerify as Verify } from "./api";
import { formatInstant } from "./dataTimes";
import { formatReturn, money } from "./scenarios";

const SIDE = { buy: "買進", sell: "賣出" } as const;
const TYPE: Record<string, string> = { call: "Call", put: "Put" };
const FLAG_TEXT: Record<string, string> = {
  wide_spread: "買賣價差偏寬（只標示）",
  ask_monotonicity: "Ask 單調性異常（只標示）",
};
const m = (x: number | null | undefined) => (x === null || x === undefined ? "—" : money(x));

export default function YieldVerify({ verify }: { verify: Verify | undefined }) {
  if (!verify) {
    return <p className="caption">舊結果沒有驗算明細；重新分析後才會有。</p>;
  }
  const mult = verify.multiplier;
  return (
    <div className="yield-verify" role="group" aria-label="收益率驗算明細">
      <div className="yv-scroll">
      <table className="yv-legs">
        <caption className="caption">各腿報價（實際採用的權利金：買進用 Ask、賣出用 Bid）</caption>
        <thead>
          <tr>
            <th scope="col">合約</th><th scope="col">方向</th><th scope="col">Bid</th>
            <th scope="col">Ask</th><th scope="col">採用</th><th scope="col">最後成交</th>
          </tr>
        </thead>
        <tbody>
          {verify.legs.map((l) => (
            <tr key={l.contract_symbol}>
              <th scope="row">
                <span className="yv-symbol">{l.contract_symbol}</span>
                <span className="yv-sub">{TYPE[l.option_type] ?? l.option_type} {money(l.strike)} · {l.expiry}</span>
              </th>
              <td data-label="方向">{SIDE[l.side]}{l.quantity > 1 ? ` ×${l.quantity}` : ""}</td>
              <td data-label="Bid" className="num">{money(l.bid)}</td>
              <td data-label="Ask" className="num">{money(l.ask)}</td>
              <td data-label="採用" className="num">{m(l.premium)}</td>
              <td data-label="最後成交">
                <span className="yv-sub">{l.last_trade_time ? formatInstant(l.last_trade_time) : "—"}</span>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      </div>
      <dl className="yv-totals">
        <div><dt>報價檢查</dt><dd>
          通過報價健全性檢查
          {verify.quality_flags.length > 0 && `；${verify.quality_flags.map((f) => FLAG_TEXT[f] ?? f).join("、")}`}
        </dd></div>
        <div><dt>合約乘數</dt><dd>{mult === null ? "—" : `${mult} 股／口`}</dd></div>
        <div><dt>每口投入成本</dt><dd>{m(verify.cost_per_contract)}（每股 {m(verify.cost_per_share)}）</dd></div>
        <div><dt>損益兩平價</dt><dd>{m(verify.breakeven)}</dd></div>
        <div><dt>實際使用的目標價</dt><dd>{m(verify.target_price)}</dd></div>
        <div><dt>到期達標時每口價值</dt><dd>{m(verify.value_per_contract)}（每股 {m(verify.value_per_share)}）</dd></div>
        <div><dt>每口淨獲利</dt><dd>{m(verify.pnl_per_contract)}（每股 {m(verify.pnl_per_share)}）</dd></div>
        <div><dt>條件收益率</dt><dd><strong>{formatReturn(verify.return)}</strong></dd></div>
      </dl>
      <p className="caption">{verify.note}；淨獲利＝到期達標時價值 − 成本，收益率＝淨獲利 ÷ 成本。</p>
    </div>
  );
}
