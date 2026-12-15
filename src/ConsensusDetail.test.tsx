/**
 * LIVE-T2（#399）：個股共識詳細資料。回應直接載入 `contracts/` 的後端樣本
 * （真實 NVDA 樣本、評估日 2026-11-21，與後端測試同一份），只在測試在意的
 * 情境覆寫欄位。
 *
 * 守的事：按下才打詳細資料端點（只打一次、收起再開不重打）；顯示每位券商
 * 的原始目標價、發布日、分割換算後的值；平均／標準差／分析師分歧率／分歧度
 * 歷史排序（PR，V2-03／#405）與每月序列、合格點數；不符合條件時哪一道門檻
 * 沒過、資料不足的原因；明細尚未就緒、錯誤、來源未設定都照實說。
 */
import { render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import detailSample from "../contracts/opportunity_detail_sample.json";
import { ConsensusFirstLevel } from "./ConsensusDetail";
import type { OpportunityConsensusDetail } from "./api";

const DETAIL = detailSample as unknown as OpportunityConsensusDetail;

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

/** V3.1-T16（#437）：第一層直接顯示（沒有開關、不打第二個端點）——資料隨排行榜展開明細送來。 */
async function open(body: OpportunityConsensusDetail = DETAIL, symbol = "NVDA") {
  render(
    <section aria-label={`${symbol} 共識明細`}>
      <ConsensusFirstLevel data={body} />
    </section>);
  const panel = screen.getByRole("region", { name: `${symbol} 共識明細` });
  return { panel };
}

describe("ConsensusDetail：第一層直接顯示", () => {
  it("不需要點開、不打任何端點（資料隨展開明細同一個回應送來）", async () => {
    const spy = vi.fn();
    vi.stubGlobal("fetch", spy);
    const { panel } = await open();
    expect(within(panel).getByText("Bernstein")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /詳細資料|完整共識資料/ })).not.toBeInTheDocument();
    expect(spy).not.toHaveBeenCalled();
  });
});

describe("ConsensusDetail：共識怎麼算出來的", () => {
  it("平均、標準差、分析師分歧率、歷史共識排名（PR）、合格歷史點數、有效券商數", async () => {
    const { panel } = await open();
    const facts = await within(panel).findByRole("list", { name: "共識數值" });
    expect(facts).toHaveTextContent("平均目標價$252.86");
    expect(facts).toHaveTextContent("標準差$71.84");
    expect(facts).toHaveTextContent("分析師分歧率（標準差 ÷ 平均）28.4%");
    // 原百分位 96.7% → PR 3.3 → 向下取整 PR3；白話寫出比較對象（#437 E2）。
    expect(facts).toHaveTextContent("歷史共識排名PR3");
    expect(panel).toHaveTextContent("目前共識比自身歷史約3%的有效月份更集中。");
    // PR3 只講「比約 3% 更集中」；繞口的「前 97%」不補（PR ≥ 50 才補「約位於前 N%」，#465）。
    expect(panel.textContent).not.toContain("前 97%");
    expect(facts).toHaveTextContent("合格歷史點60 / 60 個月");
    expect(facts).toHaveTextContent("有效券商數35");
    expect(facts).toHaveTextContent("資料日期2026-11-21");
    // 歷史比較的口徑：60 個月、每月最後一個平日、至少 24 個有效月份。
    expect(panel).toHaveTextContent(/過去 60 個月.*每月最後一個平日.*24 個有效月份/);
  });

  it("目前股價帶報價日期、目標漲跌幅（V2-05／#407）", async () => {
    const { panel } = await open();
    const facts = await within(panel).findByRole("list", { name: "共識數值" });
    // 真實 NVDA 樣本：股價 125.53（2026-11-20 收盤）、平均目標價 252.857… → +101.4%
    expect(facts).toHaveTextContent("目前股價$125.53（2026-11-20 收盤）");
    expect(facts).toHaveTextContent("目標漲跌幅+101.4%");
  });

  it("目標漲跌幅不能算時顯示 — 與原因", async () => {
    const { panel } = await open({ ...DETAIL, item: { ...DETAIL.item!, target_upside_pct: null,
                                          target_upside_reason: "price_stale" } } as OpportunityConsensusDetail);
    const facts = await within(panel).findByRole("list", { name: "共識數值" });
    expect(facts).toHaveTextContent("目前股價$125.53（2026-11-20 收盤）");
    expect(facts).toHaveTextContent("目標漲跌幅— · 股價過舊（超過 3 個交易日）");
  });

  it("不符合條件：寫出哪一道門檻沒過（以 PR 與分歧率上限說明）", async () => {
    const { panel } = await open();
    const why = await within(panel).findByRole("list", { name: "不符合條件的原因" });
    expect(within(why).getAllByRole("listitem").map((li) => li.textContent)).toEqual([
      "歷史共識排名 PR3，未達門檻 PR ≥ 80",
      "分析師分歧率 28.4%，高於上限 10%",
    ]);
  });

  it("每位券商一列：券商、目標價、發布日；同券商只列最新一筆", async () => {
    const { panel } = await open();
    const list = await within(panel).findByRole("list", { name: "有效目標價（35 位）" });
    expect(within(list).getAllByRole("listitem")).toHaveLength(35);
    const bernstein = within(list).getByRole("listitem", { name: "Bernstein" });
    expect(bernstein).toHaveTextContent("$200.00");
    expect(bernstein).toHaveTextContent("2026-11-12");
    expect(bernstein).toHaveTextContent("前次目標價 $400.00");
    expect(within(list).getAllByRole("listitem", { name: "Morgan Stanley" })).toHaveLength(1);
  });

  it("分割換算過的目標價同時顯示原始值與換算後的值", async () => {
    const effective = DETAIL.effective.map((e) => e.firm === "Bernstein"
      ? { ...e, target_price: 800, adjusted_price: 200 } : e);
    const { panel } = await open({ ...DETAIL, effective } as OpportunityConsensusDetail);
    const row = await within(panel).findByRole("listitem", { name: "Bernstein" });
    expect(row).toHaveTextContent("$800.00");
    expect(row).toHaveTextContent("分割換算後 $200.00");
    const other = within(panel).getByRole("listitem", { name: "Morgan Stanley" });
    expect(other).not.toHaveTextContent("分割換算後");
  });

  it("60 個月 Trend Chart 取代逐月清單：不合格月份斷線、顯示有效月份數、圖上沒有任何門檻線（#437 E4；#466）", async () => {
    const series = DETAIL.series.map((p, i) => i === DETAIL.series.length - 1
      ? { ...p, qualified: false, reason: "split_unresolved" } : p);
    const { panel } = await open({ ...DETAIL, series, qualified_points: 59 } as OpportunityConsensusDetail);
    expect(await within(panel).findByRole("img", { name: /60 個月分析師分歧率走勢/ }))
      .toBeInTheDocument();
    expect(within(panel).queryByRole("list", { name: "每月分析師分歧率" })).not.toBeInTheDocument();
    expect(panel).toHaveTextContent("有效月份 59 / 60 個月；缺資料或不合格的月份留白、不連線。");
    const legend = within(panel).getByRole("list", { name: "走勢圖圖例" });
    // FINAL-C3（#466）：入選門檻只用來篩選，不畫在圖上，圖例也不再提它們。
    expect(legend).not.toHaveTextContent("門檻");
    expect(within(panel).getByRole("img", { name: /60 個月分析師分歧率走勢/ }).querySelector(".dt-threshold")).toBeNull();
    expect(legend).toHaveTextContent("目前 28.4%（2026-11-21）");
  });

  it("第一層：最低／平均／最高、近 90 天更新、Yahoo 自家共識對照（#437 E3）", async () => {
    const { panel } = await open();
    const range = await within(panel).findByRole("list", { name: "目標價範圍與近期更新" });
    expect(range).toHaveTextContent("最低目標價$174.00");
    expect(range).toHaveTextContent("平均目標價$252.86");
    expect(range).toHaveTextContent("最高目標價$515.00");
    expect(range).toHaveTextContent("近 90 天更新32 / 35 家（91%）");
    const cross = within(panel).getByRole("list", { name: "Yahoo 自家共識對照" });
    expect(cross).toHaveTextContent("本系統（逐券商平均）$252.86 · 35 家");
    expect(cross).toHaveTextContent("Yahoo 公布$244.18 · 56 位分析師");
    expect(cross).toHaveTextContent("差異（本系統 − Yahoo）+$8.67（+3.55%）");
    expect(panel).toHaveTextContent("Yahoo 自家公布的共識，非獨立第三方驗證");
  });
});

describe("ConsensusDetail：資料不足與異常", () => {
  it("資料不足：寫出具體原因，並說明無法判斷是否符合條件", async () => {
    const item = { ...DETAIL.item!, status: "insufficient_analysts" as const,
                   reasons: ["insufficient_analysts: 有效券商數 1 < N_min 5",
                             "stale: 近 90 天更新比例 0.0000 < 0.5"],
                   gate: { first: false, second: false, selected: false, reasons: [] } };
    const { panel } = await open({ ...DETAIL, item } as OpportunityConsensusDetail);
    const why = await within(panel).findByRole("list", { name: "資料不足的原因" });
    expect(within(panel).getByText(/分析師人數不足/)).toBeInTheDocument();
    expect(why).toHaveTextContent("有效券商數 1 < N_min 5");
    expect(why).toHaveTextContent("近 90 天更新比例 0.0000 < 0.5");
    expect(panel).toHaveTextContent("資料不足，無法判斷是否符合條件");
  });

  it("明細尚未就緒：照實說，摘要數字照常", async () => {
    const { panel } = await open({ ...DETAIL, effective: [], series: [], qualified_points: 0,
                      detail_available: false } as OpportunityConsensusDetail);
    expect(await within(panel).findByText(/明細尚未產生/)).toBeInTheDocument();
    expect(within(panel).getByRole("list", { name: "共識數值" }))
      .toHaveTextContent("平均目標價$252.86");
  });

  it("來源未設定：顯示後端訊息", async () => {
    const { panel } = await open({ ...DETAIL, item: null, effective: [], series: [],
                      qualified_points: 0, detail_available: false,
                      source: { configured: false, name: null, is_fixture: false },
                      message: "尚未設定分析師資料來源" } as OpportunityConsensusDetail);
    expect(await within(panel).findByText("尚未設定分析師資料來源")).toBeInTheDocument();
  });
});
