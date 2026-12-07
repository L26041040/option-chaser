/**
 * V3.1-T17（#438）：驗算明細只顯示後端數字（不重算）；最後成交只出現在「最後成交」欄。
 */
import { render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import type { YieldVerify as Verify } from "./api";
import YieldVerify from "./YieldVerify";

// 刻意給一組「前端若自己重算就會對不上」的數字：顯示必須逐字等於後端值。
const VERIFY: Verify = {
  multiplier: 100,
  legs: [
    { contract_symbol: "CFG271119C00065000", side: "buy", option_type: "call", strike: 65,
      expiry: "2027-11-19", bid: 4.1, ask: 4.6, premium: 4.6, quantity: 1,
      last_trade_time: "2026-11-30T20:59:00Z" },
    { contract_symbol: "CFG271119C00080000", side: "sell", option_type: "call", strike: 80,
      expiry: "2027-11-19", bid: 1.0, ask: 1.4, premium: 1.0, quantity: 1,
      last_trade_time: null },
  ],
  quote_check: "passed",
  quality_flags: ["wide_spread"],
  cost_per_share: 3.6, cost_per_contract: 360, breakeven: 68.6, target_price: 75.42,
  value_per_share: 10.42, value_per_contract: 1042, pnl_per_share: 6.82,
  pnl_per_contract: 682, return: 1.8944, note: "條件收益率＝股價到期時剛好等於平均目標價的情況",
};

describe("YieldVerify", () => {
  it("各腿一列：合約代碼、方向、Bid、Ask、採用的權利金、最後成交", () => {
    render(<YieldVerify verify={VERIFY} />);
    const box = screen.getByRole("group", { name: "收益率驗算明細" });
    const rows = within(box).getAllByRole("row");
    expect(rows).toHaveLength(3);                          // 表頭＋兩腿
    expect(rows[1]).toHaveTextContent("CFG271119C00065000");
    expect(rows[1]).toHaveTextContent("買進");
    expect(rows[1]).toHaveTextContent("$4.10$4.60$4.60");
    expect(rows[2]).toHaveTextContent("賣出");
    expect(rows[2]).toHaveTextContent("$1.00$1.40$1.00");
    expect(rows[2]).toHaveTextContent("—");                // 沒有最後成交時間照實寫 —
    expect(within(box).getByRole("columnheader", { name: "最後成交" })).toBeInTheDocument();
    expect(box.textContent).not.toMatch(/報價時間/);        // 最後成交不冒充報價時間
  });

  it("策略合計逐字等於後端值（乘數、成本、損益兩平、目標價、達標價值、淨獲利、收益率）", () => {
    render(<YieldVerify verify={VERIFY} />);
    const box = screen.getByRole("group", { name: "收益率驗算明細" });
    expect(box).toHaveTextContent("合約乘數100 股／口");
    expect(box).toHaveTextContent("每口投入成本$360.00（每股 $3.60）");
    expect(box).toHaveTextContent("損益兩平價$68.60");
    expect(box).toHaveTextContent("實際使用的目標價$75.42");
    expect(box).toHaveTextContent("到期達標時每口價值$1042.00（每股 $10.42）");
    expect(box).toHaveTextContent("每口淨獲利$682.00（每股 $6.82）");
    expect(box).toHaveTextContent("條件收益率189.4%");
    expect(box).toHaveTextContent("通過報價健全性檢查；買賣價差偏寬（只標示）");
    expect(box).toHaveTextContent("條件收益率＝股價到期時剛好等於平均目標價的情況");
  });

  it("舊結果沒有驗算明細時照實說", () => {
    render(<YieldVerify verify={undefined} />);
    expect(screen.getByText("舊結果沒有驗算明細；重新分析後才會有。")).toBeInTheDocument();
  });
});
